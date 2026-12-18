"""CEMS Global Flood Monitoring event discovery through official EODC APIs."""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from disaster_monitor.application.disaster import (
    DisasterQuery,
    ObservationKind,
    ProviderBatch,
    ProviderIssue,
    WorldwideDisasterEvent,
    WorldwideDisasterQuery,
    worldwide_retrieval_time_bounds,
)
from disaster_monitor.application.ports.temporal_normalization import (
    normalize_timestamp,
)
from disaster_monitor.domain.disaster import (
    Country,
    Disaster,
    DisasterEvent,
    EventCoordinate,
    EventGeographyStatus,
    SourceAuthority,
    SourceReference,
    point_event_geometry,
)
from disaster_monitor.domain.geodesy import validate_wgs84
from disaster_monitor.domain.imagery.regions import polygon_from_geojson

from .errors import DisasterProviderError, DisasterProviderResponseError, empty_result
from .feed_adapter import OptionalGeographyFeedAdapter
from .feed_fields import require_mapping, require_number, trimmed_text
from .geojson import feature_collection, projection_issue
from .http import SnapshotCapture, post_json, validate_network_target

GFM_STAC_SEARCH_URL = "https://stac.eodc.eu/api/v1/search"
GFM_TITILER_STATISTICS_URL = "https://titiler.services.eodc.eu/cog/statistics"
_GFM_COLLECTION = "GFM"
_GFM_ASSET = "ensemble_flood_extent"
_GFM_RIGHTS_ID = "cems-gfm-eodc-license"
_MAX_TIME_WINDOW_DAYS = 30
_MAX_STAC_ITEMS = 50
_MAX_STATISTICS_CONCURRENCY = 6
_ALLOWED_HOSTS = frozenset({"stac.eodc.eu", "titiler.services.eodc.eu", "data.eodc.eu"})


@dataclass(frozen=True, slots=True)
class _GfmCandidate:
    item_id: str
    acquisition_id: str
    event_time: datetime
    published_at: datetime | None
    updated_at: datetime | None
    canonical_url: str
    asset_href: str
    geometry: dict[str, object]
    tile_center: EventCoordinate


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("The provider clock must be timezone-aware")
    return value.astimezone(UTC)


def _time_window(time_window_days: int, *, now: datetime) -> tuple[datetime, datetime]:
    bounded_days = min(max(int(time_window_days), 1), _MAX_TIME_WINDOW_DAYS)
    end = _utc(now)
    return end - timedelta(days=bounded_days), end


def _timestamp(value: object, label: str, *, required: bool = False) -> datetime | None:
    if value is None:
        if required:
            raise ValueError(f"{label} is missing")
        return None
    parsed = normalize_timestamp(value)
    if parsed is None:
        raise ValueError(f"{label} is invalid")
    return parsed


def country_geojson(country: Country) -> dict[str, object]:
    """Translate catalog polygons from stored (latitude, longitude) to GeoJSON."""
    polygons: list[list[list[list[float]]]] = []
    for polygon in country.geographic_area.polygons:
        if len(polygon) < 3:
            raise ValueError("The country has no usable polygon")
        ring: list[list[float]] = []
        for latitude, longitude in polygon:
            validate_wgs84(latitude=latitude, longitude=longitude)
            ring.append([float(longitude), float(latitude)])
        if ring[0] != ring[-1]:
            ring.append(ring[0].copy())
        polygons.append([ring])
    if not polygons:
        raise ValueError("The country has no usable polygon")
    return {"type": "MultiPolygon", "coordinates": polygons}


def _search_limit(query: DisasterQuery | WorldwideDisasterQuery) -> int:
    if isinstance(query, WorldwideDisasterQuery):
        return min(_MAX_STAC_ITEMS, max(1, query.limit))
    return _MAX_STAC_ITEMS


def build_gfm_search_payload(
    query: DisasterQuery | WorldwideDisasterQuery,
    *,
    now: datetime,
    country_geometry: dict[str, object] | None = None,
) -> dict[str, object]:
    """Build one deterministic, bounded EODC STAC search body."""
    start, end = (
        worldwide_retrieval_time_bounds(query, now=now)
        if isinstance(query, WorldwideDisasterQuery)
        and query.occurrence_start is not None
        else _time_window(query.time_window_days, now=now)
    )
    body: dict[str, object] = {
        "collections": [_GFM_COLLECTION],
        "datetime": f"{start.isoformat().replace('+00:00', 'Z')}"
        f"/{end.isoformat().replace('+00:00', 'Z')}",
        "limit": _search_limit(query),
        "sortby": [{"field": "datetime", "direction": "desc"}],
    }
    if country_geometry is None:
        body["bbox"] = [-180.0, -90.0, 180.0, 90.0]
    else:
        body["intersects"] = country_geometry
    return body


class CemsGfmAdapter(OptionalGeographyFeedAdapter):
    """Discover only GFM acquisitions with nonzero country-clipped flood pixels."""

    provider_name = "CEMS Global Flood Monitoring (GFM)"
    source_id = "cems-gfm-floods"
    allowed_hosts = _ALLOWED_HOSTS

    async def find_recent_events(
        self, query: DisasterQuery, *, now: datetime
    ) -> ProviderBatch[DisasterEvent]:
        if not isinstance(query, DisasterQuery) or query.disaster is not Disaster.FLOOD:
            return ProviderBatch()
        if self._geography is None:
            return ProviderBatch(issues=(_country_projection_unusable(-1),))
        country = self._geography.get_by_alpha3(query.country.alpha3_code)
        if country is None:
            return ProviderBatch(issues=(_country_projection_unusable(-1),))
        try:
            geometry = country_geojson(country)
        except ValueError:
            return ProviderBatch(issues=(_country_projection_unusable(-1),))
        result = await self._find(
            query, now=now, country=query.country, geometry=geometry
        )
        return result.records_of_type(DisasterEvent)

    async def find_worldwide_events(
        self, query: WorldwideDisasterQuery, *, now: datetime
    ) -> ProviderBatch[WorldwideDisasterEvent]:
        if not isinstance(query, WorldwideDisasterQuery):
            return ProviderBatch()
        if query.disaster is not Disaster.FLOOD or query.limit <= 0:
            return ProviderBatch()
        result = await self._find(query, now=now, country=None, geometry=None)
        return result.records_of_type(WorldwideDisasterEvent)

    async def _find(
        self,
        query: DisasterQuery | WorldwideDisasterQuery,
        *,
        now: datetime,
        country: Country | None,
        geometry: dict[str, object] | None,
    ) -> ProviderBatch[DisasterEvent | WorldwideDisasterEvent]:
        search_body = build_gfm_search_payload(
            query, now=now, country_geometry=geometry
        )
        search_capture = self._capture(
            parameters={
                "operation": "stac-search",
                "collection": _GFM_COLLECTION,
                "scope": country.alpha3_code if country else "worldwide",
                "from": str(search_body["datetime"]).partition("/")[0],
                "to": str(search_body["datetime"]).partition("/")[2],
                "limit": str(search_body["limit"]),
            },
            rights_id=_GFM_RIGHTS_ID,
            retrieved_at=_utc(now),
        )
        payload = await post_json(
            self._client,
            GFM_STAC_SEARCH_URL,
            json_body=search_body,
            capture=search_capture,
            allowed_hosts=self.allowed_hosts,
            max_bytes=self._max_response_bytes,
            provider_name=self.provider_name,
        )
        features = feature_collection(payload, "EODC STAC")
        links = payload.get("links") if isinstance(payload, dict) else None
        has_next = isinstance(links, list) and any(
            isinstance(link, dict) and link.get("rel") == "next" for link in links
        )
        result_limit = _search_limit(query)
        start, end = (
            worldwide_retrieval_time_bounds(query, now=now)
            if isinstance(query, WorldwideDisasterQuery)
            and query.occurrence_start is not None
            else _time_window(query.time_window_days, now=now)
        )
        records: dict[str, DisasterEvent | WorldwideDisasterEvent] = {}
        representative_item_ids: dict[str, str] = {}
        issues: list[ProviderIssue] = []
        if not features:
            issues.append(empty_result(self.provider_name, label="CEMS GFM"))
        candidates: list[tuple[int, _GfmCandidate]] = []
        seen_items: dict[str, _GfmCandidate] = {}
        for index, raw_feature in enumerate(features[:result_limit]):
            try:
                candidate = self._candidate(
                    raw_feature, start=start, end=end, index=index
                )
            except ValueError as error:
                issues.append(_invalid_record(index, error))
                continue
            previous = seen_items.get(candidate.item_id)
            if previous is not None:
                if previous != candidate:
                    issues.append(
                        _invalid_record(
                            index, ValueError("conflicting STAC item identity")
                        )
                    )
                continue
            seen_items[candidate.item_id] = candidate
            candidates.append((index, candidate))

        semaphore = asyncio.Semaphore(_MAX_STATISTICS_CONCURRENCY)
        inspections = await asyncio.gather(
            *(
                self._inspect_candidate(
                    index,
                    candidate,
                    now=now,
                    country=country,
                    geometry=geometry,
                    search_capture=search_capture,
                    semaphore=semaphore,
                )
                for index, candidate in candidates
            )
        )
        for (_index, candidate), (positive, snapshot_id, issue) in zip(
            candidates, inspections, strict=True
        ):
            if issue is not None:
                issues.append(issue)
            if not positive:
                continue
            source = SourceReference(
                source_id=self.source_id,
                publisher="Copernicus Emergency Management Service (CEMS) / EODC",
                title=f"GFM Observed Flood Extent — {candidate.item_id}",
                canonical_url=candidate.canonical_url,
                published_at=candidate.published_at,
                updated_at=candidate.updated_at,
                retrieved_at=_utc(now),
                authority=SourceAuthority.SCIENTIFIC_AUTHORITY,
                snapshot_id=snapshot_id,
            )
            event_id = f"cems-gfm:sentinel-acquisition:{candidate.acquisition_id}"
            event_provider_ids = (event_id, f"cems-gfm:item:{candidate.item_id}")
            event_geometry = point_event_geometry(
                candidate.tile_center.latitude,
                candidate.tile_center.longitude,
                source,
                estimated=True,
            )
            if country is None:
                event: DisasterEvent | WorldwideDisasterEvent = WorldwideDisasterEvent(
                    event_id=event_id,
                    disaster=Disaster.FLOOD,
                    location=f"CEMS GFM acquisition {candidate.acquisition_id}",
                    event_time=candidate.event_time,
                    source=source,
                    geometry=event_geometry,
                    provider_ids=event_provider_ids,
                    observation_kind=ObservationKind.ACQUISITION,
                )
            else:
                event = DisasterEvent(
                    event_id=event_id,
                    disaster=Disaster.FLOOD,
                    location=country.canonical_name,
                    country=country,
                    event_time=candidate.event_time,
                    source=source,
                    geometry=event_geometry,
                    provider_ids=event_provider_ids,
                    geography_status=EventGeographyStatus.IN_COUNTRY,
                    observation_kind=ObservationKind.ACQUISITION,
                )
            existing = records.get(event_id)
            if existing is None:
                records[event_id] = event
                representative_item_ids[event_id] = candidate.item_id
            else:
                # Preserve discovery order for lineage, but take all representative
                # fields, including acquisition time, from the same tile.
                provider_ids = (*existing.provider_ids, *event.provider_ids[1:])
                if candidate.item_id < representative_item_ids[event_id]:
                    representative_item_ids[event_id] = candidate.item_id
                    existing = event
                records[event_id] = replace(existing, provider_ids=provider_ids)
        scan_complete = len(features) < result_limit and not has_next
        if not scan_complete:
            issues.append(
                ProviderIssue(
                    self.provider_name,
                    f"{self.provider_name}: More matching acquisitions may exist.",
                    reason_code="acquisition_limit_reached",
                )
            )
        return ProviderBatch(
            records=tuple(records.values()),
            issues=tuple(issues),
            scan_complete=scan_complete,
            records_seen=len(features),
        )

    async def _inspect_candidate(
        self,
        index: int,
        candidate: _GfmCandidate,
        *,
        now: datetime,
        country: Country | None,
        geometry: dict[str, object] | None,
        search_capture: SnapshotCapture | None,
        semaphore: asyncio.Semaphore,
    ) -> tuple[bool, str | None, ProviderIssue | None]:
        """Check one candidate while retaining typed per-item failures."""
        stats_body = {
            "type": "Feature",
            "geometry": geometry or candidate.geometry,
            "properties": {},
        }
        stats_capture = self._capture(
            parameters={
                "operation": "clipped-statistics",
                "scope": country.alpha3_code if country else "worldwide",
                "item": candidate.item_id,
                "asset": candidate.asset_href,
            },
            rights_id=_GFM_RIGHTS_ID,
            retrieved_at=_utc(now),
        )
        async with semaphore:
            try:
                statistics = await post_json(
                    self._client,
                    GFM_TITILER_STATISTICS_URL,
                    params={
                        "url": candidate.asset_href,
                        "bidx": 1,
                        "categorical": True,
                        "c": 1,
                        "max_size": 1024,
                    },
                    json_body=stats_body,
                    capture=stats_capture,
                    allowed_hosts=self.allowed_hosts,
                    max_bytes=self._max_response_bytes,
                    provider_name=self.provider_name,
                )
            except DisasterProviderError as error:
                return False, None, _provider_failure(index, error)
        try:
            positive = _has_observed_flood_class_one(statistics)
        except ValueError as error:
            return False, None, _invalid_record(index, error)
        snapshot_id = (
            stats_capture.snapshot.snapshot_id
            if stats_capture and stats_capture.snapshot
            else search_capture.snapshot.snapshot_id
            if search_capture and search_capture.snapshot
            else None
        )
        return positive, snapshot_id, None

    def _candidate(
        self,
        raw_feature: object,
        *,
        start: datetime,
        end: datetime,
        index: int,
    ) -> _GfmCandidate:
        feature = require_mapping(raw_feature, f"feature[{index}]")
        if trimmed_text(feature.get("type")) != "Feature":
            raise ValueError("feature type is invalid")
        collection = feature.get("collection")
        if not (
            trimmed_text(collection) == _GFM_COLLECTION
            or isinstance(collection, list)
            and _GFM_COLLECTION in collection
        ):
            raise ValueError("feature collection is not GFM")
        item_id = trimmed_text(feature.get("id"))
        properties = require_mapping(
            feature.get("properties"), f"feature[{index}].properties"
        )
        acquisition_id = trimmed_text(properties.get("parent"))
        event_time = _timestamp(
            properties.get("datetime"), "item datetime", required=True
        )
        assert event_time is not None
        if not start <= event_time <= end:
            raise ValueError("item datetime is outside the bounded query window")
        if not item_id or not acquisition_id:
            raise ValueError("item or Sentinel acquisition identity is missing")
        geometry = dict(require_mapping(feature.get("geometry"), "STAC geometry"))
        tile_center = _geometry_center(geometry)
        assets = require_mapping(feature.get("assets"), f"feature[{index}].assets")
        asset = require_mapping(assets.get(_GFM_ASSET), f"asset {_GFM_ASSET}")
        asset_href = trimmed_text(asset.get("href"))
        if not asset_href:
            raise ValueError("ensemble_flood_extent asset is missing")
        try:
            validate_network_target(asset_href, self.allowed_hosts)
        except DisasterProviderResponseError as error:
            raise ValueError(error.failure.reason_code) from error
        item_url = self._item_url(item_id, feature.get("links"))
        return _GfmCandidate(
            item_id=item_id,
            acquisition_id=acquisition_id,
            event_time=event_time,
            published_at=_timestamp(properties.get("created"), "item created"),
            updated_at=_timestamp(
                properties.get("processing:datetime"), "processing datetime"
            ),
            canonical_url=item_url,
            asset_href=asset_href,
            geometry=geometry,
            tile_center=tile_center,
        )

    def _item_url(self, item_id: str, links: object) -> str:
        if isinstance(links, list):
            for raw_link in links:
                if not isinstance(raw_link, Mapping):
                    continue
                if trimmed_text(raw_link.get("rel")) != "self":
                    continue
                href = trimmed_text(raw_link.get("href"))
                try:
                    validate_network_target(href, self.allowed_hosts)
                except DisasterProviderResponseError:
                    continue
                return href
        return (
            "https://stac.eodc.eu/api/v1/collections/GFM/items/"
            f"{quote(item_id, safe='')}"
        )


def _geometry_center(geometry: dict[str, object]) -> EventCoordinate:
    """Return the midpoint of a validated Sentinel tile, including dateline tiles."""
    footprint = polygon_from_geojson(geometry)
    west, south, east, north = footprint.bounds
    if east - west > 180:
        # A single tile covers a short arc. Unwrap across the antimeridian.
        longitudes = [
            point.longitude % 360
            for polygon in footprint.polygons
            for point in polygon.exterior.coordinates
        ]
        west, east = min(longitudes), max(longitudes)
        if east - west > 180:
            raise ValueError("Ambiguous Sentinel tile longitude extent")
    longitude = (west + east) / 2
    return EventCoordinate(
        (south + north) / 2, longitude - 360 if longitude > 180 else longitude
    )


def _has_observed_flood_class_one(payload: object) -> bool:
    document = require_mapping(payload, "statistics response")
    if trimmed_text(document.get("type")) == "Feature":
        features = [document]
    elif trimmed_text(document.get("type")) == "FeatureCollection":
        raw_features = document.get("features")
        if not isinstance(raw_features, list):
            raise ValueError("statistics feature list is missing")
        features = [
            require_mapping(item, "statistics feature") for item in raw_features
        ]
    else:
        raise ValueError("statistics response is not GeoJSON")
    if not features:
        raise ValueError("statistics feature list is empty")
    positive = False
    for feature in features:
        properties = require_mapping(feature.get("properties"), "statistics properties")
        statistics = require_mapping(properties.get("statistics"), "statistics")
        band = statistics.get("b1") or statistics.get(_GFM_ASSET)
        band_mapping = require_mapping(band, "ensemble_flood_extent statistics")
        histogram = band_mapping.get("histogram")
        if (
            not isinstance(histogram, list)
            or len(histogram) != 2
            or not isinstance(histogram[0], list)
            or not isinstance(histogram[1], list)
            or len(histogram[0]) != len(histogram[1])
        ):
            raise ValueError("statistics histogram is missing or malformed")
        counts, categories = histogram
        if not counts:
            raise ValueError("statistics histogram is empty")
        seen: set[float] = set()
        for raw_count, raw_category in zip(counts, categories, strict=True):
            count = require_number(raw_count, "pixel count")
            category = require_number(raw_category, "flood class")
            if count < 0 or category in seen:
                raise ValueError("Invalid count or repeated flood class")
            seen.add(category)
            if category == 1 and count > 0:
                positive = True
    return positive


def _invalid_record(index: int, error: Exception) -> ProviderIssue:
    return ProviderIssue(
        CemsGfmAdapter.provider_name,
        "CEMS GFM: A malformed or unauthorized acquisition record was skipped.",
        reason_code=(
            "source_policy_violation"
            if str(error) == "source_policy_violation"
            else "invalid_record"
        ),
        detail=f"feature[{index}]: {error}",
    )


def _provider_failure(index: int, error: DisasterProviderError) -> ProviderIssue:
    return error.as_issue(
        CemsGfmAdapter.provider_name,
        "CEMS GFM: One clipped statistics request failed.",
        context=f"feature[{index}]",
    )


def _country_projection_unusable(index: int) -> ProviderIssue:
    return projection_issue(
        CemsGfmAdapter.provider_name,
        index,
        "CEMS GFM: The country has no usable polygon for clipped flood statistics.",
    )
