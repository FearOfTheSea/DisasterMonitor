"""Project and reconcile eligible news candidates into incident snapshots."""

import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import datetime

from disaster_monitor.application.incidents.models import (
    ActiveIncident,
    DisasterIncidentCoverage,
    IncidentCoverageState,
)
from disaster_monitor.domain.disaster import (
    ProviderTier,
    SourceAuthority,
    SourceReference,
)
from disaster_monitor.domain.disaster_types import (
    ObservationKind,
)
from disaster_monitor.domain.events import EventGeometryKind
from disaster_monitor.domain.hazards.news_classification import (
    headline_location,
    regional_flood_place,
    uses_occurrence_window,
)
from disaster_monitor.domain.news import (
    IncidentCandidate,
    IncidentCandidateStatus,
    IncidentDetectionTimeline,
    earliest_publication,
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


def _published_through(
    sources: tuple[SourceReference, ...], cutoff: datetime
) -> tuple[SourceReference, ...]:
    return tuple(
        source
        for source in sources
        if source.known_publication is not None and source.known_publication <= cutoff
    )


def historical_news_evidence(
    incident: ActiveIncident, cutoff: datetime
) -> ActiveIncident:
    """Restrict news on a saved live row without changing provider evidence."""
    count = incident.provider_evidence_count
    if count is None:
        if not incident.is_news_candidate:
            return incident
        count = 0
    news = _published_through(incident.evidence_sources[count:], cutoff)
    if not news and not incident.is_news_candidate:
        return retained_provider_incident(incident)
    return replace(incident, evidence_sources=incident.evidence_sources[:count] + news)


def merge_news_candidates(
    incidents: tuple[ActiveIncident, ...],
    candidates: tuple[IncidentCandidate, ...],
    *,
    visible_at: datetime,
    window_start: datetime | None = None,
    historical_end: datetime | None = None,
    previous_incidents: tuple[ActiveIncident, ...] = (),
) -> tuple[ActiveIncident, ...]:
    merged = list(incidents)
    previous_by_id = {
        (item.disaster, item.news_candidate_id or item.event_id): item
        for item in previous_incidents
        if item.news_candidate_id or item.is_news_candidate
    }
    pending = []
    episodes: dict[int, list[IncidentCandidate]] = defaultdict(list)
    for candidate in candidates:
        if candidate.status is IncidentCandidateStatus.REJECTED:
            continue
        # A location and time shared by multiple provider events cannot
        # identify which one the report corroborates.
        if historical_end is not None:
            # A daily candidate can span the cutoff. Only dated sources through
            # that instant may corroborate an occurrence or appear as evidence.
            sources = _published_through(candidate.sources, historical_end)
            if not sources:
                continue
            candidate = replace(candidate, sources=sources)
        published = earliest_publication(candidate.sources)
        matches = [
            index
            for index, incident in enumerate(incidents)
            if published is not None
            and _candidate_matches_incident(candidate, incident, published)
        ]
        match = matches[0] if len(matches) == 1 else None
        if match is not None and uses_occurrence_window(
            candidate.disaster, incidents[match].event_time_precision
        ):
            episodes[match].append(candidate)
        elif (
            window_start is None or (published or candidate.event_time) >= window_start
        ):
            # Earlier reports were loaded only to corroborate measured periods.
            pending.append((candidate, published, match))

    # Day-keyed leads can corroborate one measured period. Combine only
    # their projection, leaving each source revision in the news ledger.
    for index, reports in episodes.items():
        combined = _episode_evidence(reports)
        pending.append((combined, earliest_publication(combined.sources), index))

    # Each provider row carries one candidate ID and detection timeline.
    # Competing reports must not overwrite one another in iteration order.
    claims = Counter(index for _, _, index in pending if index is not None)
    for candidate, published, match_index in pending:
        if match_index is not None and claims[match_index] > 1:
            match_index = None
        prior = previous_by_id.get((candidate.disaster, candidate.candidate_id))
        timeline = _detection_timeline(
            candidate,
            published,
            incidents[match_index] if match_index is not None else None,
            prior,
            visible_at,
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
        source = next(s for s in candidate.sources if s.known_publication == published)
        merged.append(
            ActiveIncident(
                event_id=candidate.candidate_id,
                disaster=candidate.disaster,
                country=None,
                location=candidate.location,
                event_time=published or candidate.event_time,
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


def _detection_timeline(
    candidate: IncidentCandidate,
    published: datetime | None,
    matched: ActiveIncident | None,
    prior: ActiveIncident | None,
    visible_at: datetime,
) -> IncidentDetectionTimeline:
    previous = prior.detection if prior else IncidentDetectionTimeline()
    # Detection follows the story. Verification belongs to the specific
    # provider occurrence that corroborated it before a publisher edit.
    verified_at = candidate.verified_at
    if matched is not None:
        if (
            prior
            and prior.event_id == matched.event_id
            and prior.source.source_id == matched.source.source_id
            and published is not None
            and _candidate_matches_incident(candidate, prior, published)
        ):
            verified_at = previous.verified_at or verified_at
        verified_at = verified_at or visible_at
    return IncidentDetectionTimeline(
        news_break_at=published if published == candidate.news_break_at else None,
        first_observed_at=candidate.first_observed_at,
        # Revision creation orders the ledger. The timeline records when
        # this candidate first existed, even after new publisher edits.
        candidate_created_at=previous.candidate_created_at
        or candidate.candidate_created_at,
        verified_at=verified_at,
        monitor_visible_at=previous.monitor_visible_at or visible_at,
        assistant_ready_at=previous.assistant_ready_at or visible_at,
    )


def _episode_evidence(reports: list[IncidentCandidate]) -> IncidentCandidate:
    if len(reports) == 1:
        return reports[0]
    first = min(
        reports,
        key=lambda r: (
            r.first_observed_at,
            r.candidate_created_at,
            r.news_break_at,
            r.candidate_id,
        ),
    )
    return replace(
        first,
        sources=tuple(s for report in reports for s in report.sources),
        news_break_at=min(r.news_break_at for r in reports),
    )


def _candidate_matches_incident(
    candidate: IncidentCandidate, incident: ActiveIncident, published: datetime
) -> bool:
    if candidate.disaster is not incident.disaster:
        return False
    period = uses_occurrence_window(incident.disaster, incident.event_time_precision)
    if period:
        # A report must fall within one independently located occurrence.
        # Neither a nearby date nor an estimated point establishes identity.
        end = incident.event_time_end
        geometry = incident.geometry
        if (
            end is None
            or incident.observation_kind is not ObservationKind.PHYSICAL_EVENT
            or incident.source_authority
            not in (
                SourceAuthority.NATIONAL_AUTHORITY,
                SourceAuthority.SCIENTIFIC_AUTHORITY,
            )
            or geometry is None
            or geometry.kind is not EventGeometryKind.POINT
            or geometry.estimated
            or not all(
                source.publication_precision == "exact"
                and source.published_at is not None
                and incident.event_time <= source.published_at < end
                for source in candidate.sources
            )
        ):
            return False
    elif abs((published - incident.event_time).total_seconds()) > 72 * 3600:
        return False
    # Shared administrative terms cannot resolve contradictory place names.
    # Allow a provider to add context around the complete reported place.
    location = candidate.location
    if period:
        location = regional_flood_place(location) or location
    short, long = sorted(
        (_place_words(location), _place_words(incident.location)), key=len
    )
    if len({word for word in short if len(word) >= 4}) < 2:
        return False
    if period:
        # A correction can move one story without moving the other sources
        # in its day-keyed candidate. Every headline must support this place.
        return short == long and all(
            _place_words(regional_flood_place(s.title) or headline_location(s.title))
            == short
            for s in candidate.sources
        )
    return f" {' '.join(short)} " in f" {' '.join(long)} "


def _place_words(value: str) -> list[str]:
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFC", value.casefold()))
