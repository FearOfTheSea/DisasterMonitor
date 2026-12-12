"""EMSC SeismicPortal FDSN earthquake event discovery adapter."""

import re
from datetime import datetime
from functools import partial
from math import isfinite
from urllib.parse import urlencode

from disaster_monitor.application.disaster import (
    DisasterQuery,
    ProviderBatch,
    ProviderIssue,
    WorldwideDisasterEvent,
    WorldwideDisasterQuery,
    retrieval_time_bounds,
)
from disaster_monitor.application.ports.temporal_normalization import (
    normalize_timestamp,
)
from disaster_monitor.domain.disaster import (
    BoundaryValidationQuality,
    Country,
    Disaster,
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
    empty_result,
)
from disaster_monitor.infrastructure.disaster.fdsn_query import (
    country_search,
    worldwide_search,
)
from disaster_monitor.infrastructure.disaster.feed_adapter import GeographicFeedAdapter
from disaster_monitor.infrastructure.disaster.geojson import invalid_event
from disaster_monitor.infrastructure.disaster.http import captured_snapshot_id

EMSC_QUERY_URL = "https://www.seismicportal.eu/fdsnws/event/1/query"
_EMSC_CATALOG = "EMSC-RTS"
_EMSC_RIGHTS_ID = "emsc-fdsn-event-cc-by-4.0"
_MAX_OFFSHORE_ASSOCIATION_DISTANCE_KM = 100.0


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} is invalid")
    parsed = float(value)
    if not isfinite(parsed):
        raise ValueError(f"{label} is invalid")
    return parsed


def _place_mentions_country(place: str, country: Country) -> bool:
    terms = (country.canonical_name, country.alpha3_code, *country.aliases)
    return any(
        re.search(rf"(?<!\w){re.escape(term)}(?!\w)", place, re.IGNORECASE)
        for term in terms
        if term
    )


def build_emsc_params(
    query: DisasterQuery, *, now: datetime
) -> dict[str, str | int | float]:
    """Build a bounded EMSC request from normalized country geography."""
    starttime, endtime = retrieval_time_bounds(query, now=now)
    search = country_search(query)
    params: dict[str, str | int | float] = {
        "format": "json",
        "catalog": _EMSC_CATALOG,
        "starttime": starttime.isoformat(),
        "endtime": endtime.isoformat(),
        "minmagnitude": 4.5
        if search.minimum_magnitude is None
        else search.minimum_magnitude,
        "orderby": search.order_by,
        "limit": 50,
        **search.bounds,
    }
    raw_event_id = query.discriminator("event_id")
    if isinstance(raw_event_id, str) and raw_event_id.lower().startswith("emsc:"):
        params["eventid"] = raw_event_id.partition(":")[2]
    return params


def build_worldwide_emsc_params(
    query: WorldwideDisasterQuery, *, now: datetime
) -> dict[str, str | int | float]:
    """Build a bounded worldwide EMSC request without synthetic geography."""
    return {
        "format": "json",
        "catalog": _EMSC_CATALOG,
        **worldwide_search(query, now=now),
    }


class EmscEarthquakeAdapter(GeographicFeedAdapter):
    """Find global scientific earthquake observations from EMSC SeismicPortal."""

    provider_name = "EMSC SeismicPortal"
    source_id = "emsc-earthquakes"
    allowed_hosts = frozenset({"www.seismicportal.eu"})

    def _parse_feature(
        self,
        raw_feature: object,
        index: int,
        *,
        now: datetime,
        snapshot_id: str | None,
        country_query: DisasterQuery | None = None,
    ) -> tuple[WorldwideDisasterEvent | DisasterEvent | None, ProviderIssue | None]:
        try:
            if not isinstance(raw_feature, dict):
                raise ValueError("feature is not an object")
            if _text(raw_feature.get("type")) != "Feature":
                raise ValueError("feature type is invalid")
            properties = raw_feature.get("properties")
            geometry = raw_feature.get("geometry")
            if not isinstance(properties, dict) or not isinstance(geometry, dict):
                raise ValueError("properties or geometry is missing")
            if _text(geometry.get("type")) != "Point":
                raise ValueError("geometry is not a point")
            coordinates = geometry.get("coordinates")
            if not isinstance(coordinates, list) or len(coordinates) < 2:
                raise ValueError("coordinates are invalid")
            event_id = _text(raw_feature.get("id")) or _text(properties.get("unid"))
            event_time = normalize_timestamp(properties.get("time"))
            updated_at = normalize_timestamp(properties.get("lastupdate"))
            location = _text(properties.get("flynn_region"))
            source_event_id = _text(properties.get("source_id"))
            source_catalog = _text(properties.get("source_catalog"))
            if not event_id or event_time is None or not location:
                raise ValueError("identifier, event time, or region is missing")
            if properties.get("lastupdate") is not None and updated_at is None:
                raise ValueError("last update time is invalid")
            longitude = _number(coordinates[0], "longitude")
            latitude = _number(coordinates[1], "latitude")
            depth_km = _number(properties.get("depth"), "depth")
            magnitude = _number(properties.get("mag"), "magnitude")
        except (TypeError, ValueError, OverflowError) as error:
            return None, invalid_event(
                EmscEarthquakeAdapter.provider_name, index, error
            )

        geography_status = EventGeographyStatus.WORLDWIDE
        if country_query is not None:
            geography_status = EventGeographyStatus.IN_COUNTRY
            if not self._geography.contains(country_query.country, latitude, longitude):
                distance_km = (
                    country_query.country.geographic_area.distance_to_boundary_km(
                        latitude, longitude
                    )
                )
                if (
                    distance_km is None
                    or distance_km > _MAX_OFFSHORE_ASSOCIATION_DISTANCE_KM
                    or not _place_mentions_country(location, country_query.country)
                ):
                    return None, ProviderIssue(
                        self.provider_name,
                        f"{self.provider_name}: An event outside "
                        f"{country_query.country.canonical_name} was excluded.",
                        reason_code="country_mismatch",
                        detail=f"feature[{index}] coordinate failed country validation",
                    )
                geography_status = EventGeographyStatus.COUNTRY_ASSOCIATED_OFFSHORE

        canonical_url = "https://www.seismicportal.eu/eventdetails.html?" + urlencode(
            {"unid": event_id}
        )
        source = SourceReference(
            source_id=self.source_id,
            publisher="Euro-Mediterranean Seismological Centre (EMSC)",
            title=location,
            canonical_url=canonical_url,
            published_at=event_time,
            updated_at=updated_at,
            retrieved_at=now,
            authority=SourceAuthority.SCIENTIFIC_AUTHORITY,
            snapshot_id=snapshot_id,
        )
        provider_ids = [f"emsc:{event_id}"]
        if source_catalog and source_event_id:
            provider_ids.append(f"emsc-catalog:{source_catalog}:{source_event_id}")
        measurements = (
            EventMeasurement(MeasurementKind.MAGNITUDE, magnitude, source=source),
            EventMeasurement(MeasurementKind.DEPTH, depth_km, "km", source=source),
        )
        event = earthquake_event(
            f"emsc:{event_id}",
            location,
            event_time,
            source,
            point_event_geometry(latitude, longitude, source),
            measurements,
            tuple(provider_ids),
            country=country_query.country if country_query is not None else None,
            geography_status=geography_status,
        )
        return event, None

    async def _fetch(
        self,
        params: dict[str, str | int | float],
        *,
        now: datetime,
        country_query: DisasterQuery | None,
    ) -> ProviderBatch[WorldwideDisasterEvent | DisasterEvent]:
        capture = self._capture(
            parameters={key: str(value) for key, value in params.items()},
            rights_id=_EMSC_RIGHTS_ID,
            retrieved_at=now,
        )
        try:
            payload = await self._get_json(
                EMSC_QUERY_URL,
                params=params,
                capture=capture,
                accepted_content_types=frozenset({""}),
            )
        except DisasterProviderResponseError as error:
            if error.failure.reason_code == "empty_result":
                return ProviderBatch(issues=(empty_result(self.provider_name),))
            raise
        if payload is None:
            return ProviderBatch(issues=(empty_result(self.provider_name),))
        return earthquake_feature_batch(
            payload,
            partial(
                self._parse_feature,
                now=now,
                snapshot_id=captured_snapshot_id(capture),
                country_query=country_query,
            ),
            provider=self.provider_name,
            limit=int(params["limit"]),
            approximate_country=(
                country_query is not None
                and country_query.country.geographic_area.validation_quality
                is BoundaryValidationQuality.BOUNDING_BOX
            ),
            schema_provider="EMSC",
            schema_failure="invalid_schema",
        )

    async def find_recent_events(
        self, query: DisasterQuery, *, now: datetime
    ) -> ProviderBatch[DisasterEvent]:
        if (
            not isinstance(query, DisasterQuery)
            or query.disaster is not Disaster.EARTHQUAKE
        ):
            return ProviderBatch()
        result = await self._fetch(
            build_emsc_params(query, now=now), now=now, country_query=query
        )
        return result.records_of_type(DisasterEvent)

    async def find_worldwide_events(
        self, query: WorldwideDisasterQuery, *, now: datetime
    ) -> ProviderBatch[WorldwideDisasterEvent]:
        if (
            not isinstance(query, WorldwideDisasterQuery)
            or query.disaster is not Disaster.EARTHQUAKE
            or query.limit <= 0
        ):
            return ProviderBatch()
        result = await self._fetch(
            build_worldwide_emsc_params(query, now=now),
            now=now,
            country_query=None,
        )
        return result.records_of_type(WorldwideDisasterEvent)
