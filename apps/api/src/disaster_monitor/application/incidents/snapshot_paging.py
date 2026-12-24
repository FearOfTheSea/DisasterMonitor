"""Filter incident snapshots and bind each continuation to its query."""

import base64
import hashlib
import json
import unicodedata
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from disaster_monitor.application.incidents.models import (
    ActiveIncident,
    ActiveIncidentsQuery,
    ActiveIncidentsSnapshot,
    IncidentView,
)
from disaster_monitor.domain.disaster_types import (
    EventTimePrecision,
    event_temporality_overlaps,
)
from disaster_monitor.domain.news import IncidentCandidateStatus

_NEWS_NOTICE = (
    "Provisional news-detected incidents are visible while "
    "authoritative corroboration is pending."
)
_HISTORICAL_NOTICE = (
    "Historical results are bounded by each selected provider's "
    "published retention, pagination, and availability. An empty "
    "result is not proof that an event did not occur."
)
_ONGOING_COVERAGE_NOTICE = (
    "No source-backed ongoing lifecycle status was returned. An empty ongoing "
    "view does not establish that no event is active."
)
_RETAINED_ONGOING_COVERAGE_NOTICE = (
    "No source-backed ongoing lifecycle status was returned; an empty "
    "ongoing view does not establish that no event is active."
)


def snapshot_version(
    retrieved_at: datetime,
    incidents: tuple[ActiveIncident, ...],
    observations: tuple[ActiveIncident, ...],
) -> str:
    material = "|".join(
        (
            retrieved_at.isoformat(),
            *(
                f"incident:{item.disaster.value}:{item.event_id}:{item.source.source_id}"
                for item in incidents
            ),
            *(
                f"observation:{item.disaster.value}:{item.event_id}:{item.source.source_id}"
                for item in observations
            ),
        )
    )
    return f"incident-snapshot:{hashlib.sha256(material.encode()).hexdigest()[:24]}"


def _cursor_query_key(query: ActiveIncidentsQuery) -> str:
    return json.dumps(
        {
            "time_window_days": query.time_window_days,
            "limit_per_disaster": query.limit_per_disaster,
            "acquisition_limit_per_disaster": query.acquisition_limit_per_disaster,
            "view": query.view.value,
            "hazard": query.hazard.value if query.hazard is not None else None,
            "country_code": query.country_code,
            "search": query.search,
            "page_size": query.page_size,
            "occurrence_start": (
                query.occurrence_start.isoformat()
                if query.occurrence_start is not None
                else None
            ),
            "occurrence_end": (
                query.occurrence_end.isoformat()
                if query.occurrence_end is not None
                else None
            ),
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def _encode_cursor(
    snapshot_version: str, offset: int, query: ActiveIncidentsQuery
) -> str:
    payload = json.dumps(
        {
            "snapshot_version": snapshot_version,
            "offset": offset,
            "query": _query_fingerprint(query),
        },
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(payload).decode().rstrip("=")


@dataclass(frozen=True, slots=True)
class IncidentCursor:
    snapshot_version: str
    offset: int
    query_fingerprint: str

    def matches_query(self, query: ActiveIncidentsQuery) -> bool:
        return self.query_fingerprint == _query_fingerprint(query)


def _query_fingerprint(query: ActiveIncidentsQuery) -> str:
    return hashlib.sha256(_cursor_query_key(query).encode()).hexdigest()


def decode_incident_cursor(value: str) -> IncidentCursor:
    try:
        padded = value + "=" * (-len(value) % 4)
        data = base64.b64decode(padded, altchars=b"-_", validate=True)
        decoded = json.loads(data.decode("utf-8"))
        if not isinstance(decoded, dict):
            raise ValueError
        snapshot = decoded.get("snapshot_version")
        offset = decoded.get("offset")
        query = decoded.get("query")
        if (
            not isinstance(snapshot, str)
            or type(offset) is not int
            or offset < 0
            or not isinstance(query, str)
        ):
            raise ValueError
        return IncidentCursor(snapshot, offset, query)
    except (ValueError, TypeError) as error:
        raise ValueError("The incident cursor is invalid.") from error


def page_snapshot(
    snapshot: ActiveIncidentsSnapshot,
    query: ActiveIncidentsQuery,
    *,
    offset: int = 0,
) -> ActiveIncidentsSnapshot:
    filtered = tuple(
        incident
        for incident in snapshot.incidents
        if _matches_query(incident, query, reference=snapshot.retrieved_at)
    )
    if query.view is IncidentView.RECENTLY_UPDATED:
        filtered = tuple(
            sorted(
                filtered,
                key=lambda item: (
                    -(item.last_meaningful_change_at or item.event_time).timestamp(),
                    item.event_id,
                ),
            )
        )
    page_size = query.page_size
    if page_size is None:
        page = filtered[offset:]
        next_cursor = None
        has_more = False
    else:
        page = filtered[offset : offset + page_size]
        next_offset = offset + len(page)
        has_more = next_offset < len(filtered)
        next_cursor = (
            _encode_cursor(snapshot.snapshot_version or "", next_offset, query)
            if has_more
            else None
        )
    # Different providers can use the same local event ID across hazards.
    visible = (
        {
            (item.disaster, item.event_id, item.physical_event_id): index
            for index, item in enumerate(filtered[: offset + len(page)])
        }
        if snapshot.correlations
        else {}
    )
    correlations = []
    for link in snapshot.correlations:
        first = visible.get(
            (link.first_disaster, link.first_event_id, link.first_physical_event_id)
        )
        second = visible.get(
            (link.second_disaster, link.second_event_id, link.second_physical_event_id)
        )
        if first is not None and second is not None and max(first, second) >= offset:
            correlations.append(link)
    observations = tuple(
        observation
        for observation in snapshot.observations
        if _matches_query(observation, query, reference=snapshot.retrieved_at)
    )
    warnings = tuple(
        warning
        for warning in snapshot.warnings
        if warning not in {_RETAINED_ONGOING_COVERAGE_NOTICE, _NEWS_NOTICE}
    )
    if any(
        item.verification_status is IncidentCandidateStatus.PROVISIONAL_NEWS_DETECTED
        for item in page
    ):
        warnings = (*warnings, _NEWS_NOTICE)
    limitations = snapshot.historical_limitations
    if query.view is IncidentView.HISTORICAL and not limitations:
        limitations = (_HISTORICAL_NOTICE,)
    if query.view is IncidentView.ONGOING and not filtered:
        warnings = (*warnings, _ONGOING_COVERAGE_NOTICE)
    return replace(
        snapshot,
        incidents=page,
        warnings=warnings,
        historical_limitations=limitations,
        observations=observations,
        correlations=tuple(correlations),
        next_cursor=next_cursor,
        has_more=has_more,
        total_incident_count=len(filtered),
    )


def _matches_query(
    incident: ActiveIncident,
    query: ActiveIncidentsQuery,
    *,
    reference: datetime,
) -> bool:
    if query.hazard is not None and incident.disaster is not query.hazard:
        return False
    if query.country_code is not None and (
        incident.country is None or incident.country.country_code != query.country_code
    ):
        return False
    if query.search is not None:
        country_values = (
            (incident.country.country_code, incident.country.country_name)
            if incident.country is not None
            else ()
        )
        fields = (
            incident.event_id,
            incident.location,
            *country_values,
            *(
                text
                for source in (incident.source, *incident.evidence_sources)
                for text in (source.source_id, source.publisher, source.title)
            ),
        )
        term = unicodedata.normalize("NFC", query.search.casefold())
        if not any(
            term in unicodedata.normalize("NFC", text.casefold()) for text in fields
        ):
            return False
    start = reference - timedelta(days=query.time_window_days)
    if query.view is IncidentView.ONGOING:
        return incident.activity_status.value == "ongoing"
    if query.view is IncidentView.RECENTLY_UPDATED:
        effective = incident.last_meaningful_change_at or incident.event_time
        return start <= effective <= reference
    if query.view is IncidentView.HISTORICAL:
        # An index sighting is useful for recency, never an occurrence date.
        if incident.is_news_candidate and incident.source.known_publication is None:
            return False
        historical_start = query.occurrence_start or start
        historical_end = query.occurrence_end or reference
        return event_temporality_overlaps(
            incident.event_time,
            incident.event_time_end,
            incident.event_time_precision,
            historical_start,
            historical_end,
        )
    if incident.event_time_precision is EventTimePrecision.EXACT:
        return start <= incident.event_time <= reference
    return event_temporality_overlaps(
        incident.event_time,
        incident.event_time_end,
        incident.event_time_precision,
        start,
        reference,
    )
