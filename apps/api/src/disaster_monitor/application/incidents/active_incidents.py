"""Bounded provider-backed discovery for the Active Incidents surface."""

import asyncio
import json
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from disaster_monitor.application.evidence.event_policies import (
    CompoundHazardCorrelationService,
)
from disaster_monitor.application.evidence.event_resolution import (
    EventPolicyRegistry,
)
from disaster_monitor.application.incidents.discovery_lookup import (
    DiscoveryIncidentLookup,
)
from disaster_monitor.application.incidents.identity_assignments import (
    IncidentIdentityAssignments,
)
from disaster_monitor.application.incidents.meaningful_change import (
    mark_meaningful_changes,
)
from disaster_monitor.application.incidents.models import (
    ActiveIncident,
    ActiveIncidentsQuery,
    ActiveIncidentsSnapshot,
    DisasterIncidentCoverage,
    IncidentCoverageState,
    IncidentView,
)
from disaster_monitor.application.incidents.news_projection import (
    coverage_with_news_candidates,
    historical_news_evidence,
    merge_news_candidates,
    retained_provider_incident,
)
from disaster_monitor.application.incidents.projection_codec import (
    projection_to_snapshot,
    snapshot_to_projection,
    version_snapshot,
)
from disaster_monitor.application.incidents.retained_reporting import (
    RetainedReportingPage,
    read_retained_reporting,
)
from disaster_monitor.application.incidents.retrieval import IncidentRetrieval
from disaster_monitor.application.incidents.snapshot_cache import (
    IncidentCursorExpiredError,
    IncidentSnapshotCache,
)
from disaster_monitor.application.incidents.snapshot_paging import (
    decode_incident_cursor,
    page_snapshot,
    snapshot_version,
)
from disaster_monitor.application.incidents.watch_observation import observe_watch
from disaster_monitor.application.ports.disaster_information import (
    DisasterEventProvider,
)
from disaster_monitor.application.ports.discovery import DiscoveryStore
from disaster_monitor.application.ports.geographic_regions import (
    GeographicRegionCatalog,
)
from disaster_monitor.application.ports.geography import CountryCatalog
from disaster_monitor.application.ports.incident_identity_store import (
    IncidentIdentityStore,
)
from disaster_monitor.application.ports.incident_projection import (
    IncidentProjectionStore,
)
from disaster_monitor.application.ports.mention_geography import MentionPlaceResolver
from disaster_monitor.application.ports.news import NewsCandidateStore
from disaster_monitor.application.ports.provider_status import ProviderAttemptWriter
from disaster_monitor.application.ports.reporting_captures import ReportingCaptureReader
from disaster_monitor.application.sources.provider_registry import (
    ProviderRegistry,
)
from disaster_monitor.domain.disaster import (
    Disaster,
    IncidentWatch,
    IncidentWatchObservation,
)
from disaster_monitor.domain.event_identifiers import (
    EventIdentifierRole,
    event_identifier_role,
)
from disaster_monitor.domain.hazards.news_classification import uses_occurrence_window
from disaster_monitor.domain.hazards.taxonomy import DEFAULT_HAZARD_TAXONOMY
from disaster_monitor.domain.news import IncidentCandidateStatus

_RETENTION = timedelta(days=1)


def _now_utc() -> datetime:
    return datetime.now(UTC)


class ActiveIncidentsService:
    def __init__(
        self,
        provider_registry: ProviderRegistry,
        *,
        country_catalog: CountryCatalog,
        clock: Callable[[], datetime] = _now_utc,
        country_event_provider: DisasterEventProvider | None = None,
        geographic_region_catalog: GeographicRegionCatalog | None = None,
        event_policies: EventPolicyRegistry | None = None,
        correlation_service: CompoundHazardCorrelationService | None = None,
        projection_store: IncidentProjectionStore | None = None,
        read_from_projection: bool = False,
        provider_attempt_recorder: ProviderAttemptWriter | None = None,
        candidate_store: NewsCandidateStore | None = None,
        identity_store: IncidentIdentityStore | None = None,
        discovery_store: DiscoveryStore | None = None,
        discovery_place_resolver: MentionPlaceResolver | None = None,
        capture_reader: ReportingCaptureReader | None = None,
    ) -> None:
        self._clock = clock
        self._capture_reader = capture_reader
        self._discovery_lookup = (
            DiscoveryIncidentLookup(discovery_store, discovery_place_resolver)
            if discovery_store
            else None
        )
        self._retrieval = IncidentRetrieval(
            provider_registry,
            clock=clock,
            country_event_provider=country_event_provider,
            country_catalog=country_catalog,
            geographic_region_catalog=geographic_region_catalog,
            event_policies=event_policies,
        )
        self._correlation_service = (
            correlation_service or CompoundHazardCorrelationService()
        )
        self._projection_store = projection_store
        self._read_from_projection = read_from_projection
        self._provider_attempt_recorder = provider_attempt_recorder
        self._candidate_store = candidate_store
        self._snapshot_cache = IncidentSnapshotCache()
        self._acquisition_cache = IncidentSnapshotCache(
            maximum_bytes=32 * 1024**2, lifetime=_RETENTION
        )
        self._acquisitions: OrderedDict[str, str] = OrderedDict()
        self._inflight: dict[str, asyncio.Task[ActiveIncidentsSnapshot]] = {}
        self._latest_snapshot: ActiveIncidentsSnapshot | None = None
        self._identities = (
            IncidentIdentityAssignments(identity_store) if identity_store else None
        )

    async def execute(
        self, query: ActiveIncidentsQuery | None = None
    ) -> ActiveIncidentsSnapshot:
        bounded_query = query or ActiveIncidentsQuery()
        if bounded_query.cursor is not None:
            return self._page_cached_snapshot(bounded_query)
        if self._projection_store is not None and self._read_from_projection:
            return await self._read_projection(bounded_query)
        key = _acquisition_key(bounded_query)
        version = self._acquisitions.get(key)
        cached = (
            self._acquisition_cache.get(version, now=self._clock()) if version else None
        )
        if cached is not None:
            if self._clock() - cached.retrieved_at >= timedelta(minutes=5):
                self._start_refresh(bounded_query)
                return replace(
                    page_snapshot(cached, bounded_query),
                    is_stale=True,
                    refresh_state="refreshing",
                )
            return page_snapshot(cached, bounded_query)
        return await self.refresh(bounded_query)

    async def refresh(
        self, query: ActiveIncidentsQuery | None = None
    ) -> ActiveIncidentsSnapshot:
        bounded_query = query or ActiveIncidentsQuery()
        full = await asyncio.shield(self._start_refresh(bounded_query))
        return page_snapshot(full, bounded_query)

    def _start_refresh(
        self, query: ActiveIncidentsQuery
    ) -> asyncio.Task[ActiveIncidentsSnapshot]:
        key = _acquisition_key(query)
        running = self._inflight.get(key)
        if running is not None:
            return running
        acquisition_query = replace(
            query,
            country_code=None,
            search=None,
            page_size=None,
            cursor=None,
            hazard=query.hazard if _unsupported_hazard(query) else None,
        )

        async def acquire() -> ActiveIncidentsSnapshot:
            try:
                snapshot = await self._acquire(acquisition_query)
                if snapshot.snapshot_version:
                    self._acquisitions[key] = snapshot.snapshot_version
                    self._acquisitions.move_to_end(key)
                    while len(self._acquisitions) > 8:
                        self._acquisitions.popitem(last=False)
                if (
                    query.view is not IncidentView.HISTORICAL
                    and not _unsupported_hazard(query)
                ):
                    self._latest_snapshot = snapshot
                return snapshot
            finally:
                self._inflight.pop(key, None)

        task = asyncio.create_task(acquire())
        # Background refresh failures are observed; the previous snapshot stays usable.
        task.add_done_callback(
            lambda done: None if done.cancelled() else done.exception()
        )
        self._inflight[key] = task
        return task

    async def aclose(self) -> None:
        tasks = tuple(self._inflight.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def lookup(self, identifier: str) -> ActiveIncident:
        if self._discovery_lookup is not None and identifier.startswith("discovery:"):
            return await self._discovery_lookup.execute(identifier)
        snapshot = await self.execute()
        matches = tuple(
            item
            for item in snapshot.incidents
            if identifier
            in {
                item.event_id,
                item.physical_event_id,
                *(
                    alias
                    for alias in item.provider_ids
                    if event_identifier_role(alias)
                    is EventIdentifierRole.PHYSICAL_EVENT
                ),
            }
        )
        if len(matches) > 1:
            raise ValueError(
                "The incident identifier is ambiguous: it matches multiple "
                "physical events."
            )
        # A split can keep the old physical ID on one current row. The
        # retained assignment still has to reject that ambiguous link.
        retained = (
            self._identities.lookup(identifier, now=self._clock())
            if self._identities
            else None
        )
        if matches:
            return matches[0]
        if retained:
            return retained
        raise LookupError("Incident is unavailable in the retained source snapshots.")

    async def reporting_text(
        self, incident: ActiveIncident, capture_id: str, *, offset: int = 0
    ) -> RetainedReportingPage:
        reports = incident.discovery_event.reports if incident.discovery_event else ()
        return await read_retained_reporting(
            tuple(report.article for report in reports),
            capture_id,
            reader=self._capture_reader,
            offset=offset,
        )

    async def _acquire(self, query: ActiveIncidentsQuery) -> ActiveIncidentsSnapshot:
        """Acquire providers once, persist the complete result, and return a page."""
        bounded_query = query
        now = self._clock()
        previous = await self._previous_snapshot()
        live_projection = _acquisition_key(query) == _acquisition_key(
            ActiveIncidentsQuery()
        )
        results = await asyncio.gather(
            *(
                self._retrieval.worldwide(disaster, bounded_query, now=now)
                for disaster in (
                    (bounded_query.hazard,)
                    if bounded_query.hazard is not None
                    and _unsupported_hazard(bounded_query)
                    else Disaster
                )
            )
        )
        prior_version = self._acquisitions.get(_acquisition_key(query))
        prior = (
            self._acquisition_cache.get(prior_version, now=now)
            if prior_version
            else None
        )
        if (
            prior is None
            and live_projection
            and self._projection_store is not None
            and previous is not None
            and not previous.historical_limitations
            and timedelta(0) <= now - previous.retrieved_at < _RETENTION
        ):
            prior = previous
        # Wider views aren't persisted as the scheduled live projection.
        # Keep their detection and change clocks on refresh and history reads,
        # without using them as fallback provider rows during an outage.
        references = [previous] if previous and previous.retrieved_at <= now else []
        if not live_projection:
            for cached in (self._latest_snapshot, prior):
                if cached and timedelta(0) <= now - cached.retrieved_at < _RETENTION:
                    references.append(cached)
        previous_incidents = tuple(
            item
            for snapshot in sorted(references, key=lambda row: row.retrieved_at)
            for item in snapshot.incidents
        )
        failed_hazards = {
            result.coverage.disaster
            for result in results
            if not result.successful and not result.incidents
        }
        retained = (
            # Current news revisions are projected below. A provisional row is
            # never provider evidence, even after an acquisition failure.
            tuple(
                retained_provider_incident(item)
                for item in prior.incidents
                if item.disaster in failed_hazards
                and not item.is_news_candidate
                # Failed polls create new projections but never refresh evidence.
                and now - item.source.retrieved_at < _RETENTION
            )
            if prior
            else ()
        )
        if self._provider_attempt_recorder is not None:
            for result in results:
                for attempt in result.provider_attempts:
                    await self._provider_attempt_recorder.record_provider_attempt(
                        attempt
                    )
        provider_incidents = tuple(
            sorted(
                (
                    *retained,
                    *(incident for result in results for incident in result.incidents),
                ),
                key=lambda incident: (
                    -incident.event_time.timestamp(),
                    incident.disaster.value,
                    incident.event_id,
                    incident.source.source_id,
                ),
            )
        )
        # A history slice can start midway through a measured flood. Keep
        # earlier corroboration attached to the same provider occurrence.
        window_start = bounded_query.occurrence_start or now - timedelta(
            days=bounded_query.acquisition_days
        )
        news_start = window_start
        for incident in provider_incidents:
            if uses_occurrence_window(incident.disaster, incident.event_time_precision):
                news_start = min(news_start, incident.event_time)
        candidates = (
            await self._candidate_store.latest_incident_candidates(
                since=news_start, clock="event_time"
            )
            if self._candidate_store is not None
            else ()
        )
        incidents = merge_news_candidates(
            provider_incidents,
            candidates,
            visible_at=now,
            window_start=window_start,
            historical_end=(bounded_query.occurrence_end or now)
            if bounded_query.view is IncidentView.HISTORICAL
            else None,
            previous_incidents=previous_incidents,
        )
        if self._identities is None:
            incidents = mark_meaningful_changes(
                incidents, previous_incidents, observed_at=now
            )
        observations = tuple(
            sorted(
                (
                    observation
                    for result in results
                    for observation in result.observations
                ),
                key=lambda observation: (
                    -observation.event_time.timestamp(),
                    observation.disaster.value,
                    observation.event_id,
                    observation.source.source_id,
                ),
            )
        )
        warnings = dict.fromkeys(
            warning for result in results for warning in result.warnings
        )
        if any(
            item.verification_status
            is IncidentCandidateStatus.PROVISIONAL_NEWS_DETECTED
            for item in incidents
        ):
            warnings[
                "Provisional news-detected incidents are visible while "
                "authoritative corroboration is pending."
            ] = None
        full_snapshot = ActiveIncidentsSnapshot(
            retrieved_at=now,
            incidents=incidents,
            is_stale=bool(retained),
            refresh_state="stale" if retained else "fresh",
            coverage=coverage_with_news_candidates(
                tuple(result.coverage for result in results), incidents, retained
            ),
            warnings=tuple(warnings),
            observations=observations,
            snapshot_version=snapshot_version(now, incidents, observations),
            total_incident_count=len(incidents),
            historical_limitations=(
                (
                    "Historical results are bounded by each selected provider's "
                    "published retention, pagination, and availability; an empty "
                    "result is not proof that no event occurred.",
                )
                if bounded_query.occurrence_start is not None
                else ()
            ),
        )
        if self._identities is not None:
            full_snapshot = await self._identities.stabilize(
                full_snapshot, previous_incidents=previous_incidents
            )
        full_snapshot = replace(
            full_snapshot,
            correlations=self._correlation_service.correlate(full_snapshot.incidents),
        )
        full_snapshot = version_snapshot(full_snapshot, previous)
        projection = snapshot_to_projection(full_snapshot, created_at=now)
        # Only a full live acquisition can replace the scheduler's projection.
        if self._projection_store is not None and live_projection:
            await self._projection_store.append_incident_projection(projection)
        self._remember_snapshot(full_snapshot, projection.payload_json)
        return full_snapshot

    async def _read_projection(
        self, query: ActiveIncidentsQuery
    ) -> ActiveIncidentsSnapshot:
        assert self._projection_store is not None
        projection = await self._projection_store.latest_incident_projection()
        if projection is None:
            return _empty_projection_snapshot(
                self._clock(),
                "No durable worldwide incident projection is available yet; "
                "the scheduler has not completed an initial refresh.",
            )
        try:
            snapshot = projection_to_snapshot(projection)
        except ValueError:
            return _empty_projection_snapshot(
                projection.retrieved_at,
                "The latest durable worldwide incident projection is invalid; "
                "operator review is required before it can be served.",
            )
        self._remember_snapshot(snapshot, projection.payload_json)
        return self._retained_page(snapshot, query)

    def _with_freshness(
        self, snapshot: ActiveIncidentsSnapshot
    ) -> ActiveIncidentsSnapshot:
        if self._clock() - snapshot.retrieved_at >= timedelta(minutes=5):
            return replace(snapshot, is_stale=True, refresh_state="stale")
        return snapshot

    async def _previous_snapshot(self) -> ActiveIncidentsSnapshot | None:
        if self._projection_store is None:
            return self._latest_snapshot
        projection = await self._projection_store.latest_incident_projection()
        if projection is None:
            return None
        try:
            return projection_to_snapshot(projection)
        except ValueError:
            return None

    async def observe_watch(self, watch: IncidentWatch) -> IncidentWatchObservation:
        return await observe_watch(self._retrieval, watch, now=self._clock())

    def _remember_snapshot(
        self, snapshot: ActiveIncidentsSnapshot, payload: str
    ) -> None:
        size = len(payload.encode())
        now = self._clock()
        self._snapshot_cache.put(snapshot, now=now, size=size)
        self._acquisition_cache.put(snapshot, now=now, size=size)

    def _page_cached_snapshot(
        self, query: ActiveIncidentsQuery
    ) -> ActiveIncidentsSnapshot:
        cursor = decode_incident_cursor(query.cursor or "")
        snapshot = self._snapshot_cache.get(cursor.snapshot_version, now=self._clock())
        if snapshot is None:
            raise IncidentCursorExpiredError(
                "The incident snapshot cursor has expired. Refresh the list "
                "to continue."
            )
        if not cursor.matches_query(query):
            raise ValueError("The incident cursor does not match the query.")
        return self._retained_page(snapshot, query, offset=cursor.offset)

    def _retained_page(
        self,
        snapshot: ActiveIncidentsSnapshot,
        query: ActiveIncidentsQuery,
        *,
        offset: int = 0,
    ) -> ActiveIncidentsSnapshot:
        if self._read_from_projection and query.view is IncidentView.HISTORICAL:
            cutoff = query.occurrence_end or snapshot.retrieved_at
            snapshot = replace(
                snapshot,
                incidents=tuple(
                    historical_news_evidence(row, cutoff) for row in snapshot.incidents
                ),
            )
        page = page_snapshot(self._with_freshness(snapshot), query, offset=offset)
        if not self._read_from_projection:
            return page
        # Only the default live acquisition is published to the durable store.
        days = ActiveIncidentsQuery().time_window_days
        end = snapshot.retrieved_at
        if query.occurrence_start is not None:
            covered = (
                query.occurrence_start >= end - timedelta(days=days)
                and query.occurrence_end is not None
                and query.occurrence_end <= end
            )
        elif query.view is IncidentView.HISTORICAL:
            covered = query.time_window_days <= days
        else:
            covered = query.acquisition_days <= days
        if covered:
            return page
        notice = (
            f"The scheduled incident scan covers only the {days} days ending at "
            "retrieval. Events or updates outside this interval may be missing."
        )
        return replace(
            page,
            warnings=(*page.warnings, notice),
            coverage=tuple(
                row
                if row.state is IncidentCoverageState.UNAVAILABLE
                else replace(
                    row,
                    state=IncidentCoverageState.DEGRADED,
                    scan_complete=False,
                    truncated=True,
                    detail=f"{row.detail} {notice}"
                    if row.state is IncidentCoverageState.DEGRADED
                    else notice,
                )
                for row in page.coverage
            ),
        )


def _empty_projection_snapshot(
    retrieved_at: datetime, warning: str
) -> ActiveIncidentsSnapshot:
    return ActiveIncidentsSnapshot(
        retrieved_at=retrieved_at,
        incidents=(),
        observations=(),
        coverage=tuple(
            DisasterIncidentCoverage(
                disaster=disaster,
                state=IncidentCoverageState.UNAVAILABLE,
                incident_count=0,
                providers=(),
                detail="No durable worldwide projection is available.",
                scan_complete=False,
                truncated=True,
            )
            for disaster in Disaster
        ),
        warnings=(warning,),
        correlations=(),
        snapshot_version=None,
        total_incident_count=0,
    )


def _acquisition_key(query: ActiveIncidentsQuery) -> str:
    return json.dumps(
        {
            "days": query.acquisition_days,
            "limit": query.acquisition_limit_per_disaster,
            "historical": query.view is IncidentView.HISTORICAL,
            "start": query.occurrence_start.isoformat()
            if query.occurrence_start
            else None,
            "end": query.occurrence_end.isoformat() if query.occurrence_end else None,
            "unsupported_hazard": query.hazard.value
            if query.hazard is not None and _unsupported_hazard(query)
            else None,
        },
        sort_keys=True,
    )


__all__ = [
    "ActiveIncidentsQuery",
    "IncidentView",
    "IncidentCoverageState",
    "ActiveIncident",
    "DisasterIncidentCoverage",
    "ActiveIncidentsSnapshot",
    "ActiveIncidentsService",
]


def _unsupported_hazard(query: ActiveIncidentsQuery) -> bool:
    return (
        query.hazard is not None
        and not DEFAULT_HAZARD_TAXONOMY.require(
            query.hazard.value
        ).incident_discovery_supported
    )
