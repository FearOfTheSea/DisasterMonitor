"""Bounded provider-backed discovery for the Active Incidents surface."""

import asyncio
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from disaster_monitor.application.disaster import (
    DisasterQuery,
    ObservationKind,
    ProviderBatch,
    ProviderIssue,
    WorldwideDisasterQuery,
    worldwide_retrieval_time_bounds,
)
from disaster_monitor.application.evidence.event_resolution import (
    EventPolicyRegistry,
    default_event_policy_registry,
)
from disaster_monitor.application.evidence.source_evidence_policy import (
    validate_worldwide_event_evidence,
)
from disaster_monitor.application.incidents.country_association import (
    IncidentCountryResolver,
)
from disaster_monitor.application.incidents.models import (
    ActiveIncident,
    ActiveIncidentsQuery,
    DisasterIncidentCoverage,
    IncidentCoverageState,
    IncidentRetrievalResult,
    IncidentView,
)
from disaster_monitor.application.incidents.retrieval_projection import (
    country_incident,
    country_observation,
    incident,
    resolve_worldwide_incidents,
)
from disaster_monitor.application.ports.disaster_information import (
    DisasterEventProvider,
)
from disaster_monitor.application.ports.geographic_regions import (
    GeographicRegionCatalog,
)
from disaster_monitor.application.ports.geography import CountryCatalog
from disaster_monitor.application.ports.source_evidence import (
    SourceEvidencePolicyError,
)
from disaster_monitor.application.sources.provider_registry import (
    ProviderRegistration,
    ProviderRegistry,
    ProviderRole,
)
from disaster_monitor.domain.disaster import (
    Country,
    Disaster,
    DisasterEvent,
    IncidentWatch,
    SourceReference,
)
from disaster_monitor.domain.disaster_types import event_temporality_overlaps
from disaster_monitor.domain.operations import ProviderAttempt, ProviderAttemptOutcome


def _now_utc() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class _ProviderRetrievalResult:
    incidents: tuple[ActiveIncident, ...]
    observations: tuple[ActiveIncident, ...]
    warnings: tuple[str, ...]
    degraded: bool
    retryable: bool
    scan_complete: bool
    records_seen: int
    attempt: ProviderAttempt


class IncidentRetrieval:
    def __init__(
        self,
        provider_registry: ProviderRegistry,
        *,
        country_catalog: CountryCatalog,
        clock: Callable[[], datetime] = _now_utc,
        country_event_provider: DisasterEventProvider | None = None,
        geographic_region_catalog: GeographicRegionCatalog | None = None,
        event_policies: EventPolicyRegistry | None = None,
    ) -> None:
        self._provider_registry = provider_registry
        self._clock = clock
        self._country_event_provider = country_event_provider
        self._country_catalog = country_catalog
        self._country_resolver = IncidentCountryResolver(
            country_catalog, geographic_region_catalog
        )
        self._event_policies = event_policies or default_event_policy_registry()

    async def country(
        self,
        watch: IncidentWatch,
        query: ActiveIncidentsQuery,
        *,
        now: datetime,
    ) -> IncidentRetrievalResult:
        if self._country_event_provider is None:
            return _unavailable_country_result(watch)
        country_code = watch.scope.country_code
        country = (
            self._country_catalog.get_by_alpha3(country_code)
            if country_code is not None
            else None
        )
        if country is None:
            return _unavailable_country_result(watch)
        provider_query = DisasterQuery(
            disaster=watch.disaster,
            country=country,
            time_intent="incident_watch",
            focus=("event_overview",),
            time_window_days=query.time_window_days,
        )
        selection = self._provider_registry.select(
            provider_query, ProviderRole.EVENT_DISCOVERY
        )
        if not selection.registrations:
            return _unavailable_country_result(
                watch, selection.unavailable_configuration
            )
        try:
            raw_batch = await self._country_event_provider.find_recent_events(
                provider_query, now=now
            )
            batch = (
                raw_batch
                if isinstance(raw_batch, ProviderBatch)
                else ProviderBatch(tuple(raw_batch))
            )
        except Exception:
            return _retrieval_result(
                watch.disaster,
                selection.registrations,
                (),
                (),
                warnings=("A configured event provider could not be queried.",),
                degraded=True,
                retryable=True,
                scan_complete=False,
            )
        policy = self._event_policies.for_disaster(watch.disaster)
        start = now - timedelta(days=query.time_window_days)
        physical_records = []
        observations = []
        malformed = False
        for record in batch.records:
            if not (
                isinstance(record, DisasterEvent)
                and isinstance(record.country, Country)
                and isinstance(record.source, SourceReference)
            ):
                malformed = True
                continue
            if (
                record.disaster is not watch.disaster
                or record.country.alpha3_code != country.alpha3_code
                or not event_temporality_overlaps(
                    record.event_time,
                    record.event_time_end,
                    record.event_time_precision,
                    start,
                    now,
                )
            ):
                continue
            if record.observation_kind is ObservationKind.PHYSICAL_EVENT:
                physical_records.append(record)
            else:
                observations.append(country_observation(record))
        identities = policy.identify(tuple(physical_records)).physical_events
        retained = _ordered(country_incident(identity) for identity in identities)[
            : query.limit_per_disaster
        ]
        material_issues, scan_complete, records_seen = _scan_diagnostics(batch)
        if malformed:
            material_issues += (
                ProviderIssue(
                    "Event discovery", "An invalid country event was excluded."
                ),
            )
        return _retrieval_result(
            watch.disaster,
            selection.registrations,
            retained,
            _ordered(observations),
            warnings=(issue.message for issue in material_issues),
            degraded=bool(material_issues),
            retryable=any(issue.retryable for issue in material_issues),
            scan_complete=scan_complete,
            records_seen=records_seen,
        )

    async def worldwide(
        self,
        disaster: Disaster,
        query: ActiveIncidentsQuery,
        *,
        now: datetime,
    ) -> IncidentRetrievalResult:
        provider_query = WorldwideDisasterQuery(
            disaster=disaster,
            time_window_days=(
                30
                if query.view
                in {
                    IncidentView.ONGOING,
                    IncidentView.RECENTLY_UPDATED,
                    IncidentView.HISTORICAL,
                }
                else query.time_window_days
            ),
            limit=query.acquisition_limit_per_disaster,
            occurrence_start=query.occurrence_start,
            occurrence_end=query.occurrence_end,
        )
        selection = self._provider_registry.select(
            provider_query, ProviderRole.EVENT_DISCOVERY
        )
        if not selection.registrations:
            unavailable = tuple(selection.unavailable_configuration)
            return IncidentRetrievalResult(
                incidents=(),
                coverage=DisasterIncidentCoverage(
                    disaster=disaster,
                    state=IncidentCoverageState.UNAVAILABLE,
                    incident_count=0,
                    providers=unavailable,
                    detail=(
                        "No configured worldwide event-discovery provider is "
                        "available for this disaster."
                    ),
                ),
                warnings=(),
                successful=False,
            )

        provider_results = await asyncio.gather(
            *(
                self._query_provider(registration, provider_query, now=now)
                for registration in selection.registrations
            )
        )
        resolved = resolve_worldwide_incidents(
            tuple(item for result in provider_results for item in result.incidents),
            country_catalog=self._country_catalog,
            event_policies=self._event_policies,
        )
        return _retrieval_result(
            disaster,
            selection.registrations,
            _ordered(resolved),
            _ordered(
                item for result in provider_results for item in result.observations
            ),
            warnings=(
                warning for result in provider_results for warning in result.warnings
            ),
            degraded=any(result.degraded for result in provider_results),
            retryable=any(result.retryable for result in provider_results),
            scan_complete=all(result.scan_complete for result in provider_results),
            records_seen=sum(result.records_seen for result in provider_results),
            attempts=tuple(result.attempt for result in provider_results),
        )

    async def _query_provider(
        self,
        registration: ProviderRegistration,
        query: WorldwideDisasterQuery,
        *,
        now: datetime,
    ) -> _ProviderRetrievalResult:
        provider = registration.worldwide_provider
        if (
            not registration.source_id
            or not registration.allowed_hosts
            or provider is None
        ):
            return _ProviderRetrievalResult(
                incidents=(),
                observations=(),
                warnings=(
                    f"Worldwide provider {registration.name} has incomplete "
                    "executable authority.",
                ),
                degraded=True,
                retryable=False,
                scan_complete=False,
                records_seen=0,
                attempt=ProviderAttempt(
                    source_id=registration.source_id or registration.name,
                    attempted_at=now,
                    outcome=ProviderAttemptOutcome.FAILED,
                    reason_code="configuration_rejected",
                    hazard=query.disaster.value,
                ),
            )
        try:
            raw_batch = await provider.find_worldwide_events(query, now=now)
            batch = (
                raw_batch
                if isinstance(raw_batch, ProviderBatch)
                else ProviderBatch(tuple(raw_batch))
            )
        except Exception as error:
            failure = getattr(error, "failure", None)
            reason_code = str(getattr(failure, "reason_code", "invalid_payload"))
            retryable = bool(getattr(failure, "retryable", True))
            http_status = getattr(failure, "http_status", None)
            return _ProviderRetrievalResult(
                incidents=(),
                observations=(),
                warnings=(
                    f"Worldwide provider {registration.name} could not be reached "
                    "or returned invalid data.",
                ),
                degraded=True,
                retryable=retryable,
                scan_complete=False,
                records_seen=0,
                attempt=ProviderAttempt(
                    source_id=registration.source_id,
                    attempted_at=now,
                    outcome=ProviderAttemptOutcome.FAILED,
                    reason_code=reason_code,
                    retryable=retryable,
                    http_status=(
                        int(http_status) if isinstance(http_status, int) else None
                    ),
                    parse_failure=reason_code in {"invalid_payload", "schema_changed"},
                    hazard=query.disaster.value,
                ),
            )

        accepted: list[ActiveIncident] = []
        observations: list[ActiveIncident] = []
        warnings: list[str] = []
        admission_failure = False
        publication_times: list[datetime] = []
        interval_start, interval_end = worldwide_retrieval_time_bounds(query, now=now)
        for record in batch.records:
            try:
                event = validate_worldwide_event_evidence(
                    record,
                    query,
                    source_id=registration.source_id,
                    allowed_hosts=registration.allowed_hosts,
                )
            except SourceEvidencePolicyError:
                warnings.append(
                    "A worldwide disaster record violated source policy and was "
                    "excluded."
                )
                admission_failure = True
                continue
            publication_times.extend(
                time
                for time in (event.source.updated_at, event.source.published_at)
                if time is not None
            )
            normalized = incident(event, registration.tier, self._country_resolver)
            if not event_temporality_overlaps(
                normalized.event_time,
                normalized.event_time_end,
                normalized.event_time_precision,
                interval_start,
                interval_end,
            ):
                continue
            if event.observation_kind is ObservationKind.PHYSICAL_EVENT:
                accepted.append(normalized)
            else:
                observations.append(normalized)
            if normalized.country is None:
                warnings.append(
                    "A worldwide event has no trusted country association and is "
                    "retained as a countryless incident."
                )
        material_issues, scan_complete, records_seen = _scan_diagnostics(batch)
        warnings.extend(issue.message for issue in material_issues)
        retryable = any(issue.retryable for issue in material_issues)
        if not batch.records and scan_complete:
            attempt_outcome = (
                ProviderAttemptOutcome.FAILED
                if material_issues
                else ProviderAttemptOutcome.EMPTY
            )
        elif not scan_complete or material_issues or admission_failure:
            attempt_outcome = ProviderAttemptOutcome.INCOMPLETE
        else:
            attempt_outcome = ProviderAttemptOutcome.SUCCESS
        attempt_issue = material_issues[0] if material_issues else None
        provider_attempt = ProviderAttempt(
            source_id=registration.source_id,
            attempted_at=now,
            outcome=attempt_outcome,
            reason_code=(
                str(attempt_issue.reason_code) if attempt_issue is not None else None
            ),
            retryable=retryable,
            http_status=(
                attempt_issue.http_status if attempt_issue is not None else None
            ),
            records_seen=records_seen,
            published_at=max(publication_times, default=None),
            parse_failure=any(
                issue.reason_code in {"invalid_payload", "schema_changed"}
                for issue in material_issues
            ),
            admission_failure=admission_failure,
            truncated=not scan_complete,
            hazard=query.disaster.value,
        )
        return _ProviderRetrievalResult(
            incidents=tuple(accepted),
            observations=tuple(observations),
            warnings=tuple(dict.fromkeys(warnings)),
            degraded=admission_failure or bool(material_issues),
            retryable=retryable,
            scan_complete=scan_complete,
            records_seen=provider_attempt.records_seen,
            attempt=provider_attempt,
        )


def _valid_issue(issue: object) -> bool:
    return (
        isinstance(issue, ProviderIssue)
        and isinstance(issue.message, str)
        and bool(issue.message.strip())
        and isinstance(issue.reason_code, str)
        and bool(issue.reason_code.strip())
        and isinstance(issue.retryable, bool)
        and (
            issue.http_status is None
            or (type(issue.http_status) is int and 100 <= issue.http_status <= 599)
        )
    )


def _scan_diagnostics[T](
    batch: ProviderBatch[T],
) -> tuple[tuple[ProviderIssue, ...], bool, int]:
    raw = batch.issues if isinstance(batch.issues, (tuple, list)) else ()
    valid = tuple(issue for issue in raw if _valid_issue(issue))
    issues = tuple(issue for issue in valid if issue.reason_code != "empty_result")
    count = len(batch.records) if batch.records_seen is None else batch.records_seen
    malformed = (
        raw is not batch.issues
        or len(valid) != len(raw)
        or not isinstance(batch.scan_complete, bool)
    )
    if type(count) is not int or not len(batch.records) <= count <= 2**31 - 1:
        count = len(batch.records)
        malformed = True
    if malformed:
        issues += (
            ProviderIssue(
                "Event discovery", "The provider returned invalid scan metadata."
            ),
        )
    complete = (
        not malformed
        and batch.scan_complete
        and not any(
            issue.reason_code
            in {
                "pagination_limit_reached",
                "acquisition_limit_reached",
                "incomplete_scan",
            }
            for issue in issues
        )
    )
    if not complete and not issues:
        issues = (
            ProviderIssue(
                "Event discovery",
                "The provider scan did not finish. Matching records may be missing.",
                reason_code="incomplete_scan",
            ),
        )
    return issues, complete, count


def _ordered(items: Iterable[ActiveIncident]) -> tuple[ActiveIncident, ...]:
    return tuple(
        sorted(
            items,
            key=lambda item: (
                -item.event_time.timestamp(),
                item.event_id,
                item.source.source_id,
            ),
        )
    )


def _retrieval_result(
    disaster: Disaster,
    registrations: tuple[ProviderRegistration, ...],
    incidents: tuple[ActiveIncident, ...],
    observations: tuple[ActiveIncident, ...],
    *,
    warnings: Iterable[str],
    degraded: bool,
    retryable: bool,
    scan_complete: bool,
    records_seen: int = 0,
    attempts: tuple[ProviderAttempt, ...] = (),
) -> IncidentRetrievalResult:
    if degraded:
        state = IncidentCoverageState.DEGRADED
    elif incidents:
        state = IncidentCoverageState.EVENTS_FOUND
    else:
        state = IncidentCoverageState.NO_MATCHING_RECORDS
    return IncidentRetrievalResult(
        incidents=incidents,
        observations=observations,
        coverage=DisasterIncidentCoverage(
            disaster=disaster,
            state=state,
            incident_count=len(incidents),
            providers=tuple(item.name for item in registrations),
            detail=_coverage_detail(state, len(incidents)),
            scan_complete=scan_complete,
            records_seen=records_seen,
            truncated=not scan_complete,
        ),
        warnings=tuple(dict.fromkeys(warnings)),
        successful=bool(incidents) or not degraded,
        retryable=retryable,
        provider_source_ids=tuple(
            item.source_id for item in registrations if item.source_id
        ),
        provider_attempts=attempts,
    )


def _unavailable_country_result(
    watch: IncidentWatch, providers: tuple[str, ...] = ()
) -> IncidentRetrievalResult:
    return IncidentRetrievalResult(
        incidents=(),
        coverage=DisasterIncidentCoverage(
            disaster=watch.disaster,
            state=IncidentCoverageState.UNAVAILABLE,
            incident_count=0,
            providers=providers,
            detail=(
                "No configured country event-discovery provider is available for "
                "this watch."
            ),
        ),
        warnings=(),
        successful=False,
    )


def _coverage_detail(state: IncidentCoverageState, incident_count: int) -> str:
    if state is IncidentCoverageState.EVENTS_FOUND:
        return (
            f"{incident_count} usable event record(s) were returned from the "
            "configured provider set after source-backed identity resolution."
        )
    if state is IncidentCoverageState.NO_MATCHING_RECORDS:
        return (
            "Configured providers completed successfully but returned no usable "
            "matching records. This is not evidence that no disaster occurred."
        )
    return (
        "Coverage is partial. A provider scan was incomplete, failed, or returned "
        "evidence that could not be admitted."
    )
