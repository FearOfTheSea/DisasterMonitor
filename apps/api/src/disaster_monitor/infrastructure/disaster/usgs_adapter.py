"""Country-neutral USGS GeoJSON earthquake catalog adapter."""

import re
from collections.abc import Mapping
from datetime import datetime
from functools import partial

from disaster_monitor.application.disaster import (
    DisasterQuery,
    ProviderBatch,
    ProviderIssue,
    WorldwideDisasterEvent,
    WorldwideDisasterQuery,
    retrieval_time_bounds,
    worldwide_retrieval_time_bounds,
)
from disaster_monitor.application.ports.provider_failures import ProviderFailureReason
from disaster_monitor.application.ports.temporal_normalization import (
    normalize_timestamp,
)
from disaster_monitor.domain.disaster import (
    BoundaryValidationQuality,
    Country,
    DisasterEvent,
    EventGeographyStatus,
    EventMeasurement,
    MeasurementKind,
    SourceAuthority,
    SourceReference,
    point_event_geometry,
)
from disaster_monitor.infrastructure.disaster.earthquake_geojson import (
    earthquake_event,
    earthquake_feature_batch,
)
from disaster_monitor.infrastructure.disaster.errors import (
    DisasterProviderResponseError,
)
from disaster_monitor.infrastructure.disaster.fdsn_query import (
    country_search,
    worldwide_search,
)
from disaster_monitor.infrastructure.disaster.feed_adapter import GeographicFeedAdapter
from disaster_monitor.infrastructure.disaster.geojson import invalid_event
from disaster_monitor.infrastructure.disaster.http import (
    captured_snapshot_id,
    validate_network_target,
)
from disaster_monitor.infrastructure.geography.us_subnational import (
    US_SUBNATIONAL_PLACE_TERMS,
)

USGS_QUERY_URL = "https://earthquake.usgs.gov/fdsnws/event/1/query"
_MAX_OFFSHORE_ASSOCIATION_DISTANCE_KM = 100.0
_MAX_NAMED_PLACE_OFFSHORE_DISTANCE_KM = 500.0
_NAMED_PLACE_SEARCH_MARGIN_DEGREES = 5.0


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _place_mentions_country(place: str, country: Country) -> bool:
    """Require explicit provider place text before assigning an offshore event."""
    terms = (country.canonical_name, country.alpha3_code, *country.aliases)
    if country.alpha3_code == "USA":
        terms = (*terms, *US_SUBNATIONAL_PLACE_TERMS)
    return any(
        re.search(rf"(?<!\w){re.escape(term)}(?!\w)", place, re.IGNORECASE)
        for term in terms
        if term
    )


def _place_mentions_named_location(place: str, location_hint: str) -> bool:
    return bool(
        re.search(rf"(?<!\w){re.escape(location_hint)}(?!\w)", place, re.IGNORECASE)
    )


def build_usgs_params(
    query: DisasterQuery, *, now: datetime
) -> dict[str, str | int | float | bool | None]:
    """Build one bounded USGS query from normalized country geography."""
    starttime, endtime = retrieval_time_bounds(query, now=now)
    search = country_search(query, regional_margin=_NAMED_PLACE_SEARCH_MARGIN_DEGREES)
    params: dict[str, str | int | float | bool | None] = {
        "format": "geojson",
        "eventtype": "earthquake",
        "starttime": starttime.isoformat(),
        "endtime": endtime.isoformat(),
        **search.bounds,
        "orderby": search.order_by,
        "limit": 50,
    }
    if search.minimum_magnitude is not None:
        params["minmagnitude"] = search.minimum_magnitude
    return params


def build_worldwide_usgs_params(
    query: WorldwideDisasterQuery, *, now: datetime
) -> dict[str, str | int | float]:
    """Build a bounded worldwide query using provider-local defaults."""
    return {
        "format": "geojson",
        "eventtype": "earthquake",
        **worldwide_search(query, now=now),
    }


class UsgsEarthquakeAdapter(GeographicFeedAdapter):
    """Find country-validated earthquake candidates from USGS GeoJSON."""

    provider_name = "USGS"
    source_id = "usgs-earthquakes"
    allowed_hosts = frozenset({"earthquake.usgs.gov"})

    def _parse_feature(
        self,
        raw_feature: object,
        index: int,
        *,
        now: datetime,
        country_query: DisasterQuery | None,
        snapshot_id: str | None,
    ) -> tuple[DisasterEvent | WorldwideDisasterEvent | None, ProviderIssue | None]:
        try:
            if not isinstance(raw_feature, dict):
                raise ValueError("feature is not an object")
            properties = raw_feature.get("properties")
            geometry = raw_feature.get("geometry")
            if not isinstance(properties, dict) or not isinstance(geometry, dict):
                raise ValueError("properties or geometry is missing")
            coordinates = geometry.get("coordinates")
            if not isinstance(coordinates, list) or len(coordinates) < 3:
                raise ValueError("coordinates are invalid")
            event_time = normalize_timestamp(properties.get("time"))
            event_id = _text(raw_feature.get("id"))
            if not event_id or event_time is None:
                raise ValueError("identifier or event time is missing")
            longitude, latitude, depth_km = (
                float(coordinates[0]),
                float(coordinates[1]),
                float(coordinates[2]),
            )
            if country_query is None:
                if not -180 <= longitude <= 180 or not -90 <= latitude <= 90:
                    raise ValueError("coordinates are outside the world extent")
                if depth_km < 0:
                    raise ValueError("depth is negative")
        except (TypeError, ValueError, OverflowError) as error:
            return None, invalid_event(self.provider_name, index, error)
        place = _text(properties.get("place"))
        geography_status = EventGeographyStatus.IN_COUNTRY
        if country_query is not None and not self._geography.contains(
            country_query.country, latitude, longitude
        ):
            distance_km = country_query.country.geographic_area.distance_to_boundary_km(
                latitude, longitude
            )
            named_place_offshore = bool(
                country_query.location_hint
                and country_query.date_from is not None
                and country_query.date_to is not None
                and distance_km is not None
                and distance_km <= _MAX_NAMED_PLACE_OFFSHORE_DISTANCE_KM
                and _place_mentions_named_location(place, country_query.location_hint)
            )
            if (
                distance_km is None
                or (
                    distance_km > _MAX_OFFSHORE_ASSOCIATION_DISTANCE_KM
                    and not named_place_offshore
                )
                or not _place_mentions_country(place, country_query.country)
            ):
                return None, ProviderIssue(
                    self.provider_name,
                    f"{self.provider_name}: An event outside "
                    f"{country_query.country.canonical_name} was excluded.",
                    reason_code="country_mismatch",
                    detail=f"feature[{index}] coordinate failed country validation",
                )
            geography_status = EventGeographyStatus.COUNTRY_ASSOCIATED_OFFSHORE
        url = _text(properties.get("url"))
        try:
            validate_network_target(url, self.allowed_hosts)
        except DisasterProviderResponseError:
            url = f"https://earthquake.usgs.gov/earthquakes/eventpage/{event_id}"
        updated_at = normalize_timestamp(properties.get("updated"))
        source = SourceReference(
            source_id=self.source_id,
            publisher="United States Geological Survey",
            title=_text(properties.get("title")) or "USGS earthquake event",
            canonical_url=url,
            published_at=event_time,
            updated_at=updated_at,
            retrieved_at=now,
            authority=SourceAuthority.SCIENTIFIC_AUTHORITY,
            snapshot_id=snapshot_id,
        )
        event_geometry = point_event_geometry(latitude, longitude, source)
        measurements: list[EventMeasurement] = []
        magnitude = _number(properties.get("mag"))
        if magnitude is not None:
            measurements.append(
                EventMeasurement(MeasurementKind.MAGNITUDE, magnitude, source=source)
            )
        intensity = properties.get("mmi")
        if isinstance(intensity, (int, float)):
            measurements.append(
                EventMeasurement(
                    MeasurementKind.INTENSITY, f"MMI {intensity}", source=source
                )
            )
        measurements.append(
            EventMeasurement(MeasurementKind.DEPTH, depth_km, "km", source=source)
        )
        significance = _number(properties.get("sig"))
        if significance is not None:
            measurements.append(
                EventMeasurement(
                    MeasurementKind.PROVIDER_SIGNIFICANCE, significance, source=source
                )
            )
        country = country_query.country if country_query is not None else None
        event = earthquake_event(
            f"usgs:{event_id}",
            place or (country.canonical_name if country else "Worldwide earthquake"),
            event_time,
            source,
            event_geometry,
            tuple(measurements),
            (f"usgs:{event_id}",),
            country=country,
            geography_status=geography_status,
            is_aftershock=country is not None
            and "aftershock" in _text(properties.get("title")).lower(),
        )
        return event, None

    async def find_recent_events(
        self, query: DisasterQuery, *, now: datetime
    ) -> ProviderBatch[DisasterEvent]:
        start, end = retrieval_time_bounds(query, now=now)
        result = await self._fetch(
            build_usgs_params(query, now=now),
            now=now,
            capture_parameters={
                "country": query.country.alpha3_code,
                "from": start.isoformat(),
                "to": end.isoformat(),
                "event": query.discriminator("event_id") or "",
            },
            limit=50,
            country_query=query,
        )
        return result.records_of_type(DisasterEvent)

    async def find_worldwide_events(
        self, query: WorldwideDisasterQuery, *, now: datetime
    ) -> ProviderBatch[WorldwideDisasterEvent]:
        """Find bounded worldwide events without assigning a synthetic country."""
        start, end = worldwide_retrieval_time_bounds(query, now=now)
        result = await self._fetch(
            build_worldwide_usgs_params(query, now=now),
            now=now,
            capture_parameters={
                "scope": "worldwide",
                "from": start.isoformat(),
                "to": end.isoformat(),
            },
            limit=query.limit,
            country_query=None,
        )
        return result.records_of_type(WorldwideDisasterEvent)

    async def _fetch(
        self,
        params: Mapping[str, str | int | float | bool | None],
        *,
        now: datetime,
        capture_parameters: dict[str, str],
        limit: int,
        country_query: DisasterQuery | None,
    ) -> ProviderBatch[DisasterEvent | WorldwideDisasterEvent]:
        capture = self._capture(
            parameters=capture_parameters,
            rights_id="usgs-earthquake-api-terms-2026-08",
            retrieved_at=now,
        )
        payload = await self._get_json(
            USGS_QUERY_URL,
            params=params,
            capture=capture,
        )
        return earthquake_feature_batch(
            payload,
            partial(
                self._parse_feature,
                now=now,
                country_query=country_query,
                snapshot_id=captured_snapshot_id(capture),
            ),
            provider=self.provider_name,
            limit=limit,
            approximate_country=(
                country_query is not None
                and country_query.country.geographic_area.validation_quality
                == BoundaryValidationQuality.BOUNDING_BOX
            ),
            schema_provider="USGS",
            schema_failure=ProviderFailureReason.INVALID_PAYLOAD,
        )
