"""Narrow OGC API Features-style read-only incident projection."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from disaster_monitor.application.incidents.models import (
    ActiveIncident,
    ActiveIncidentsSnapshot,
)
from disaster_monitor.application.interoperability.exports import (
    incident_feature,
    utc_timestamp,
)
from disaster_monitor.domain.disaster import EventGeometry
from disaster_monitor.domain.disaster_types import event_temporality_overlaps


class OgcFeatureProjection:
    collections = ("incidents", "observations")

    def __init__(self, snapshot: ActiveIncidentsSnapshot) -> None:
        self._snapshot = snapshot

    def query(
        self,
        collection: str,
        *,
        bbox: tuple[float, float, float, float] | None = None,
        occurrence_start: datetime | None = None,
        occurrence_end: datetime | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        if collection not in self.collections:
            raise ValueError("The OGC feature collection is not supported.")
        if not 1 <= limit <= 1000:
            raise ValueError("The OGC feature limit must be between 1 and 1000.")
        for value in (occurrence_start, occurrence_end):
            if value is not None and (
                value.tzinfo is None or value.utcoffset() is None
            ):
                raise ValueError("OGC occurrence bounds must be timezone-aware.")
        if occurrence_start and occurrence_end and occurrence_end < occurrence_start:
            raise ValueError("The OGC occurrence interval is reversed.")
        if collection == "incidents":
            record_type, records = "incident", self._snapshot.incidents
        else:
            record_type, records = "observation", self._snapshot.observations
        matches = [
            record
            for record in records
            if _matches_time(record, occurrence_start, occurrence_end)
            and _matches_bbox(record.geometry, bbox)
        ]
        return {
            "type": "FeatureCollection",
            "timeStamp": utc_timestamp(self._snapshot.retrieved_at),
            "numberMatched": len(matches),
            "numberReturned": min(limit, len(matches)),
            "features": [
                incident_feature(record, record_type=record_type)
                for record in matches[:limit]
            ],
            "links": [
                {
                    "rel": "self",
                    "type": "application/geo+json",
                    "href": f"/api/v1/ogc/collections/{collection}/items",
                }
            ],
        }


def _matches_time(
    record: ActiveIncident, start: datetime | None, end: datetime | None
) -> bool:
    if start is None and end is None:
        return True
    occurrence = record.occurrence_time
    if occurrence is None:
        return False
    return event_temporality_overlaps(
        occurrence,
        record.event_time_end,
        record.event_time_precision,
        start or datetime.min.replace(tzinfo=UTC),
        end or datetime.max.replace(tzinfo=UTC),
    )


def _matches_bbox(
    geometry: EventGeometry | None,
    bbox: tuple[float, float, float, float] | None,
) -> bool:
    if bbox is None:
        return True
    if geometry is None:
        return False
    west, south, east, north = bbox
    return any(
        west <= point.longitude <= east and south <= point.latitude <= north
        for point in geometry.coordinates
    )


__all__ = ["OgcFeatureProjection"]
