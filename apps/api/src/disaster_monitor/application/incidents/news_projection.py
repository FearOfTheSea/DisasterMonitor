"""Project and reconcile eligible news candidates into incident snapshots."""

import re
import unicodedata
from collections import Counter
from dataclasses import replace
from datetime import datetime

from disaster_monitor.application.incidents.models import (
    ActiveIncident,
    DisasterIncidentCoverage,
    IncidentCoverageState,
)
from disaster_monitor.domain.disaster import ProviderTier
from disaster_monitor.domain.disaster_types import ObservationKind
from disaster_monitor.domain.news import (
    IncidentCandidate,
    IncidentCandidateStatus,
    IncidentDetectionTimeline,
)


def retained_provider_incident(incident: ActiveIncident) -> ActiveIncident:
    """Remove previous news attachments before applying current revisions."""
    if incident.detection.news_break_at is None and not incident.news_candidate_id:
        return incident
    count = incident.provider_evidence_count
    if count is None:
        # Older projections mixed the sources. Keep directly attributed evidence.
        attributed = [incident.source]
        if incident.geometry:
            attributed.append(incident.geometry.source)
        attributed.extend(item.source for item in incident.measurements)
        sources = tuple(dict.fromkeys(attributed))
    else:
        sources = incident.evidence_sources[:count]
    return replace(
        incident,
        evidence_sources=sources,
        provider_evidence_count=None,
        news_candidate_id=None,
        detection=IncidentDetectionTimeline(),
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
        (item.disaster, item.news_candidate_id or item.event_id): item.detection
        for item in previous_incidents
        if item.news_candidate_id or item.is_news_candidate
    }
    pending = []
    for candidate in candidates:
        if candidate.status is IncidentCandidateStatus.REJECTED:
            continue
        # A location and time shared by multiple provider events cannot
        # identify which one the report corroborates.
        published = min(
            (
                value
                for s in candidate.sources
                if (value := s.known_publication) is not None
            ),
            default=None,
        )
        matches = [
            index
            for index, incident in enumerate(incidents)
            if published is not None
            and _candidate_matches_incident(candidate, incident)
        ]
        pending.append(
            (candidate, published, matches[0] if len(matches) == 1 else None)
        )

    # Each provider row carries one candidate ID and detection timeline.
    # Competing reports must not overwrite one another in iteration order.
    claims = Counter(index for _, _, index in pending if index is not None)
    for candidate, published, match_index in pending:
        if match_index is not None and claims[match_index] > 1:
            match_index = None
        previous = previous_by_id.get(
            (candidate.disaster, candidate.candidate_id), IncidentDetectionTimeline()
        )
        timeline = IncidentDetectionTimeline(
            news_break_at=published if published == candidate.news_break_at else None,
            first_observed_at=candidate.first_observed_at,
            # Revision creation orders the ledger. The timeline records when
            # this candidate first existed, even after new publisher edits.
            candidate_created_at=previous.candidate_created_at
            or candidate.candidate_created_at,
            verified_at=(
                previous.verified_at or candidate.verified_at or visible_at
                if match_index is not None
                else candidate.verified_at
            ),
            monitor_visible_at=previous.monitor_visible_at or visible_at,
            assistant_ready_at=previous.assistant_ready_at or visible_at,
        )
        if match_index is not None:
            incident = incidents[match_index]
            provider_sources = incident.evidence_sources
            evidence = {
                (item.source_id, item.canonical_url): item for item in candidate.sources
            }
            for source in provider_sources:
                evidence.pop((source.source_id, source.canonical_url), None)
            merged[match_index] = replace(
                incident,
                evidence_sources=provider_sources
                + tuple(evidence[key] for key in sorted(evidence)),
                provider_evidence_count=len(provider_sources),
                verification_status=IncidentCandidateStatus.SOURCE_BACKED,
                detection=timeline,
                news_candidate_id=candidate.candidate_id,
            )
            continue
        source = next(
            (s for s in candidate.sources if s.known_publication), candidate.sources[0]
        )
        merged.append(
            ActiveIncident(
                event_id=candidate.candidate_id,
                disaster=candidate.disaster,
                country=None,
                location=candidate.location,
                event_time=candidate.event_time,
                observation_kind=ObservationKind.PHYSICAL_EVENT
                if published is not None
                else ObservationKind.ACQUISITION,
                geometry=None,
                measurements=(),
                provider_ids=(),
                provider_tier=ProviderTier.SECONDARY,
                source_authority=source.authority,
                source=source,
                evidence_sources=candidate.sources,
                verification_status=candidate.status,
                detection=timeline,
                news_candidate_id=candidate.candidate_id,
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
            # News supplies rows but cannot repair a missing provider scan.
            state = item.state
            if state is IncidentCoverageState.UNAVAILABLE:
                state = IncidentCoverageState.DEGRADED
            elif state is IncidentCoverageState.NO_MATCHING_RECORDS:
                state = IncidentCoverageState.EVENTS_FOUND
            item = replace(
                item,
                state=state,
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
    # Shared administrative terms cannot resolve contradictory place names.
    # Allow a provider to add context around the complete reported place.
    short, long = sorted(
        (_place_words(candidate.location), _place_words(incident.location)), key=len
    )
    if len({word for word in short if len(word) >= 4}) < 2:
        return False
    return f" {' '.join(short)} " in f" {' '.join(long)} "


def _place_words(value: str) -> list[str]:
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFC", value.casefold()))
