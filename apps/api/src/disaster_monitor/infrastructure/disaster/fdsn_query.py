"""Shared FDSN event search bounds and ranking for earthquake feeds."""

from datetime import datetime
from typing import NamedTuple

from disaster_monitor.application.disaster import (
    DisasterQuery,
    WorldwideDisasterQuery,
    WorldwideSelectionIntent,
    worldwide_retrieval_time_bounds,
)


class CountrySearch(NamedTuple):
    bounds: dict[str, float]
    order_by: str
    minimum_magnitude: float | None


def country_search(
    query: DisasterQuery, *, regional_margin: float = 0
) -> CountrySearch:
    """Apply the feed's regional margin before narrowing the coordinate search."""
    regional_event_query = bool(
        query.location_hint
        and query.date_from is not None
        and query.date_to is not None
    )
    generic_query = (
        not any(
            (
                query.discriminator("event_id"),
                query.date_from,
                query.date_to,
                query.prefecture,
                query.city,
                query.location_hint,
                query.latitude is not None and query.longitude is not None,
                query.discriminator("magnitude") is not None,
            )
        )
        and query.selection_intent is WorldwideSelectionIntent.STRONGEST
    )
    area = query.country.geographic_area
    min_latitude = area.min_latitude
    max_latitude = area.max_latitude
    min_longitude = area.min_longitude
    max_longitude = area.max_longitude
    if regional_event_query and regional_margin:
        min_latitude = max(-90.0, min_latitude - regional_margin)
        max_latitude = min(90.0, max_latitude + regional_margin)
        min_longitude = max(-180.0, min_longitude - regional_margin)
        max_longitude = min(180.0, max_longitude + regional_margin)
    if query.latitude is not None and query.longitude is not None:
        min_latitude = max(min_latitude, query.latitude - 2)
        max_latitude = min(max_latitude, query.latitude + 2)
        min_longitude = max(min_longitude, query.longitude - 2)
        max_longitude = min(max_longitude, query.longitude + 2)
    magnitude = query.discriminator("magnitude")
    minimum = 4.5 if generic_query else None
    if magnitude is not None:
        minimum = float(magnitude) - 0.1
    return CountrySearch(
        {
            "minlatitude": min_latitude,
            "maxlatitude": max_latitude,
            "minlongitude": min_longitude,
            "maxlongitude": max_longitude,
        },
        "magnitude" if generic_query or regional_event_query else "time",
        minimum,
    )


def worldwide_search(
    query: WorldwideDisasterQuery, *, now: datetime
) -> dict[str, str | int | float]:
    start, end = worldwide_retrieval_time_bounds(query, now=now)
    return {
        "starttime": start.isoformat(),
        "endtime": end.isoformat(),
        "minmagnitude": 4.5,
        "orderby": (
            "magnitude"
            if query.selection_intent is WorldwideSelectionIntent.STRONGEST
            else "time"
        ),
        "limit": query.limit,
    }
