"""Adapt retained discovery events to the existing incident inspection contract."""

from collections import Counter
from dataclasses import replace
from datetime import datetime

from disaster_monitor.application.incidents.models import (
    ActiveIncident,
    ActiveIncidentsSnapshot,
    DisasterIncidentCoverage,
    IncidentCoverageState,
)
from disaster_monitor.application.ports.collection import ARTICLE_RETRIEVAL_PROVIDER
from disaster_monitor.domain.disaster_types import (
    Disaster,
    EventTimePrecision,
    ProviderTier,
)
from disaster_monitor.domain.discovery import DiscoveryEvent, DiscoveryRun
from disaster_monitor.domain.news import IncidentCandidateStatus


def discovery_incident(
    event: DiscoveryEvent,
    retrieved_at: datetime,
    *,
    scan_id: str,
    issues: tuple[str, ...] = (),
) -> ActiveIncident:
    if issues:
        event = replace(
            event,
            collection_notices=tuple(
                dict.fromkeys((*event.collection_notices, *issues))
            ),
        )
    sources = (
        *tuple(report.article.source for report in event.reports),
        *event.supplemental_sources,
    )
    mention = event.onset_mention
    onset = mention.time if mention else None
    return ActiveIncident(
        # Extraction identifiers are local to a retained assessment. This reference
        # selects its evidence version; it is not a global physical-event identity.
        event_id=f"discovery:{scan_id}:{event.event_id}",
        disaster=event.disaster,
        country=None,
        location=event.location,
        # Existing incident transport requires a sort/display clock. Its basis is
        # explicit; unknown onset must never be used for evidence or imagery targeting.
        event_time=event.event_time or sources[0].known_publication or retrieved_at,
        event_time_end=onset.end if onset and onset.precision == "range" else None,
        geometry=event.geometry,
        event_time_precision=EventTimePrecision(onset.precision)
        if onset and onset.precision in ("day", "range")
        else EventTimePrecision.EXACT,
        measurements=(),
        provider_ids=(),
        provider_tier=ProviderTier.SECONDARY,
        source_authority=sources[0].authority,
        source=sources[0],
        evidence_sources=sources,
        verification_status=IncidentCandidateStatus.PROVISIONAL_NEWS_DETECTED,
        discovery_event=event,
    )


def _no_search_coverage(run: DiscoveryRun) -> bool:
    progress = run.collection
    return (
        run.status == "incomplete"
        and progress is not None
        and progress.state == "partial"
        and not progress.can_continue
        and not progress.searches_pending
        and not progress.articles_pending
        and not progress.pages_acquired
        and not progress.leads_acquired
        and not run.reports
        and not run.events
    )


def _checked_providers(run: DiscoveryRun) -> list[str]:
    if run.collection is not None:
        return sorted(
            {
                provider
                for provider, requests in run.collection.provider_requests
                if requests > 0 and provider != ARTICLE_RETRIEVAL_PROVIDER
            }
        )
    return ["open-news"] if run.successful_operations or run.failed_operations else []


def discovery_snapshot(
    run: DiscoveryRun, *, selected: DiscoveryEvent | None = None
) -> ActiveIncidentsSnapshot:
    """Keep scan-wide coverage even when projecting just one saved event."""
    retrieved_at = run.finished_at or max(
        (report.article.source.retrieved_at for report in run.reports),
        default=run.interval.end,
    )
    incidents = tuple(
        discovery_incident(event, retrieved_at, scan_id=run.scan_id, issues=run.issues)
        for event in ((selected,) if selected is not None else run.events)
    )
    counts = Counter(e.disaster for e in run.events if not e.context_only)
    context = {e.disaster for e in run.events} - counts.keys()
    providers = _checked_providers(run)
    # A finished collection can retain alternate coverage after some requests
    # failed. Failures are scan-wide, with no reliable per-hazard attribution.
    complete = run.status == "completed" and not run.truncated
    no_coverage = _no_search_coverage(run)
    detail = (
        "No search pages were collected."
        if no_coverage
        else "Some acquisition requests failed. Retained reports remain unverified."
        if run.failed_operations
        else "Reports remain attributed and unverified."
    )
    records: Counter[Disaster] = Counter()
    for report in run.reports:
        hazards = {m.disaster for m in report.mentions}
        if report.disaster is not None:
            hazards.add(report.disaster)
        records.update(hazards)
    return ActiveIncidentsSnapshot(
        retrieved_at=retrieved_at,
        incidents=incidents,
        coverage=tuple(
            DisasterIncidentCoverage(
                disaster=disaster,
                state=IncidentCoverageState.UNAVAILABLE
                if run.status == "failed" or no_coverage
                else IncidentCoverageState.DEGRADED
                if not complete or run.failed_operations
                else IncidentCoverageState.EVENTS_FOUND
                if counts[disaster]
                else IncidentCoverageState.NO_MATCHING_RECORDS,
                incident_count=counts[disaster],
                providers=tuple(providers),
                detail=(
                    "Only context records were identified for this hazard. "
                    "No reported or ongoing occurrence was established."
                    if disaster in context
                    else detail
                ),
                scan_complete=complete,
                truncated=run.truncated,
                records_seen=records[disaster],
            )
            for disaster in Disaster
        ),
        warnings=run.issues,
        total_incident_count=counts.total(),
        snapshot_version=run.scan_id,
    )
