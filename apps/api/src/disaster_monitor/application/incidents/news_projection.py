"""Project and reconcile eligible news candidates into incident snapshots."""

from collections import Counter
from dataclasses import replace
from datetime import datetime

from disaster_monitor.application.incidents.models import (
    ActiveIncident,
    DisasterIncidentCoverage,
    IncidentCoverageState,
)
from disaster_monitor.domain.disaster import ProviderTier
from disaster_monitor.domain.news import (
    IncidentCandidate,
    IncidentCandidateStatus,
    IncidentDetectionTimeline,
)


def merge_news_candidates(
    incidents: tuple[ActiveIncident, ...],
    candidates: tuple[IncidentCandidate, ...],
    *,
    visible_at: datetime,
    previous_incidents: tuple[ActiveIncident, ...] = (),
) -> tuple[ActiveIncident, ...]:
    merged = list(incidents)
    previous_by_id = {
        (item.disaster, item.event_id): item for item in previous_incidents
    }
    for candidate in candidates:
        if candidate.status is IncidentCandidateStatus.REJECTED:
            continue
        # A location and time shared by multiple provider events cannot
        # identify which one the report corroborates.
        matches = [
            index
            for index, incident in enumerate(incidents)
            if _candidate_matches_incident(candidate, incident)
        ]
        match_index = matches[0] if len(matches) == 1 else None
        previous = previous_by_id.get((candidate.disaster, candidate.candidate_id))
        if previous is None and match_index is not None:
            previous = previous_by_id.get(
                (candidate.disaster, incidents[match_index].event_id)
            )
        timeline = IncidentDetectionTimeline(
            news_break_at=candidate.news_break_at,
            first_observed_at=candidate.first_observed_at,
            candidate_created_at=candidate.candidate_created_at,
            verified_at=(
                (previous.detection.verified_at if previous is not None else None)
                or candidate.verified_at
                or visible_at
                if match_index is not None
                else candidate.verified_at
            ),
            monitor_visible_at=(
                previous.detection.monitor_visible_at if previous is not None else None
            )
            or visible_at,
            assistant_ready_at=(
                previous.detection.assistant_ready_at if previous is not None else None
            )
            or visible_at,
        )
        if match_index is not None:
            incident = merged[match_index]
            evidence = {
                (item.source_id, item.canonical_url): item
                for item in (*incident.evidence_sources, *candidate.sources)
            }
            merged[match_index] = replace(
                incident,
                evidence_sources=tuple(evidence[key] for key in sorted(evidence)),
                verification_status=IncidentCandidateStatus.SOURCE_BACKED,
                detection=timeline,
            )
            continue
        source = candidate.sources[0]
        merged.append(
            ActiveIncident(
                event_id=candidate.candidate_id,
                disaster=candidate.disaster,
                country=None,
                location=candidate.location,
                event_time=candidate.event_time,
                geometry=None,
                measurements=(),
                provider_ids=(),
                provider_tier=ProviderTier.SECONDARY,
                source_authority=source.authority,
                source=source,
                evidence_sources=candidate.sources,
                verification_status=candidate.status,
                detection=timeline,
            )
        )
    return tuple(
        sorted(
            merged,
            key=lambda item: (
                -item.event_time.timestamp(),
                item.disaster.value,
                item.event_id,
            ),
        )
    )


def coverage_with_news_candidates(
    coverage: tuple[DisasterIncidentCoverage, ...],
    projected_incidents: tuple[ActiveIncident, ...],
    retained: tuple[ActiveIncident, ...],
) -> tuple[DisasterIncidentCoverage, ...]:
    counts = Counter(item.disaster for item in projected_incidents)
    news = {item.disaster for item in projected_incidents if item.is_news_candidate}
    stale = {item.disaster for item in retained}
    result = []
    for item in coverage:
        item = replace(item, incident_count=counts[item.disaster])
        if item.disaster in stale:
            item = replace(
                item,
                detail=item.detail + " Retained the last successful incident rows."
                " Source retrieval times are unchanged.",
            )
        if item.disaster in news:
            item = replace(
                item,
                state=item.state
                if item.state is IncidentCoverageState.DEGRADED
                else IncidentCoverageState.EVENTS_FOUND,
                providers=tuple(dict.fromkeys((*item.providers, "Major-news sensing"))),
                detail=f"{item.detail} Includes source-attributed news candidates.",
            )
        result.append(item)
    return tuple(result)


def _candidate_matches_incident(
    candidate: IncidentCandidate, incident: ActiveIncident
) -> bool:
    if candidate.disaster is not incident.disaster:
        return False
    if abs((candidate.event_time - incident.event_time).total_seconds()) > 72 * 3600:
        return False
    return (
        len(_identity_tokens(candidate.location) & _identity_tokens(incident.location))
        >= 2
    )


def _identity_tokens(value: str) -> set[str]:
    return {
        token for token in value.casefold().replace(",", " ").split() if len(token) >= 4
    }
