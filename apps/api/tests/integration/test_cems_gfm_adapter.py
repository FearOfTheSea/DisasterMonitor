import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
from provider_fixtures import five_day_query, load_fixture

from disaster_monitor.application.disaster import (
    WorldwideDisasterQuery,
)
from disaster_monitor.domain.disaster import (
    Disaster,
    DisasterEvent,
    EventGeographyStatus,
    SourceAuthority,
)
from disaster_monitor.infrastructure.disaster.cems_gfm_adapter import (
    CemsGfmAdapter,
)
from disaster_monitor.infrastructure.geography.static_country_catalog import (
    StaticCountryCatalog,
)

NOW = datetime(2026, 8, 18, 12, tzinfo=UTC)


async def scan(*, payload=None, stats=None, status=200, query=None, recorder=None):
    requests: list[httpx.Request] = []
    if payload is None:
        payload = load_fixture("cems_gfm_stac_search.json")
    if stats is None:
        stats = load_fixture("cems_gfm_flood_statistics.json")

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "stac.eodc.eu":
            return httpx.Response(200, json=payload)
        return httpx.Response(status, json=stats)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = CemsGfmAdapter(
            client=client, geography=StaticCountryCatalog(), snapshot_recorder=recorder
        )
        if isinstance(query, WorldwideDisasterQuery):
            result = await adapter.find_worldwide_events(query, now=NOW)
        else:
            result = await adapter.find_recent_events(
                query or five_day_query(Disaster.FLOOD), now=NOW
            )
    return result, requests


async def test_positive_clipped_observed_flood_extent_creates_one_acquisition_event():
    snapshots: list[object] = []

    async def record_snapshot(payload: object) -> object:
        snapshots.append(payload)
        return SimpleNamespace(snapshot_id=f"snapshot:gfm:{len(snapshots)}")

    result, requests = await scan(recorder=record_snapshot)

    assert len(result.records) == 1
    event = result.records[0]
    assert isinstance(event, DisasterEvent)
    assert event.event_id == (
        "cems-gfm:sentinel-acquisition:"
        "S1D_IW_GRDH_1SDV_20260818T014933_20260818T014958_004188_007AC6_64D3"
    )
    assert event.provider_ids == (
        event.event_id,
        "cems-gfm:item:ENSEMBLE_FLOOD_20260818T014933_VV_AS020M_E012N033T3",
        "cems-gfm:item:ENSEMBLE_FLOOD_20260818T014933_VV_AS020M_E012N033T4",
    )
    assert event.geometry is not None
    assert event.geometry.kind.value == "point"
    assert event.geometry.coordinates[0].latitude == 32.5
    assert event.geometry.coordinates[0].longitude == 133.5
    assert event.geometry.estimated is True
    assert event.geometry.source.source_id == event.source.source_id
    assert event.geometry.source.canonical_url == event.source.canonical_url
    assert event.geography_status is EventGeographyStatus.IN_COUNTRY
    assert event.source.source_id == "cems-gfm-floods"
    assert event.source.authority is SourceAuthority.SCIENTIFIC_AUTHORITY
    assert event.source.canonical_url.startswith("https://stac.eodc.eu/")
    assert event.source.snapshot_id == "snapshot:gfm:2"
    assert len(snapshots) == 3
    assert requests[0].url.host == "stac.eodc.eu"
    assert all(
        request.url.host == "titiler.services.eodc.eu" for request in requests[1:]
    )
    statistics_body = json.loads(requests[1].content)
    assert statistics_body["geometry"]["type"] == "MultiPolygon"
    assert statistics_body["geometry"]["coordinates"][0][0][0] == [128.0, 30.0]


async def test_country_tile_intersection_without_country_flood_pixels_is_rejected() -> (
    None
):
    result, requests = await scan(
        stats=load_fixture("cems_gfm_no_flood_statistics.json")
    )

    assert result.records == ()
    assert result.issues == ()
    assert len(requests) == 3


async def test_stac_search_and_statistics_are_bounded_and_country_polygon_is_lon_lat():
    _, requests = await scan(stats=load_fixture("cems_gfm_no_flood_statistics.json"))

    search = json.loads(requests[0].content)
    assert search["collections"] == ["GFM"]
    assert search["limit"] == 50
    assert search["datetime"] == "2026-08-13T12:00:00Z/2026-08-18T12:00:00Z"
    assert search["sortby"] == [{"field": "datetime", "direction": "desc"}]
    country_geometry = search["intersects"]
    assert country_geometry["type"] == "MultiPolygon"
    assert country_geometry["coordinates"][0][0][0] == [128.0, 30.0]
    statistics_query = dict(requests[1].url.params.multi_items())
    assert statistics_query == {
        "url": "https://data.eodc.eu/collections/GFM_LAYERS/flood_extent/AS020M/2026/08/18/ENSEMBLE_FLOOD_20260818T014933_VV_AS020M_E012N033T3.tif",
        "bidx": "1",
        "categorical": "true",
        "c": "1",
        "max_size": "1024",
    }


async def test_worldwide_scan_is_bounded_and_uses_tile_center_geometry():
    result, requests = await scan(
        query=WorldwideDisasterQuery(Disaster.FLOOD, time_window_days=365, limit=999)
    )

    assert len(result.records) == 1
    event = result.records[0]
    assert event.geometry is not None
    assert event.geometry.coordinates[0].latitude == 32.5
    assert event.geometry.coordinates[0].longitude == 133.5
    assert event.geometry.estimated is True
    search = json.loads(requests[0].content)
    assert search["limit"] == 50
    assert search["bbox"] == [-180.0, -90.0, 180.0, 90.0]
    assert search["datetime"] == "2026-07-19T12:00:00Z/2026-08-18T12:00:00Z"


async def test_coalesced_acquisition_uses_deterministic_tile_center() -> None:
    payload = load_fixture("cems_gfm_stac_search.json")
    features = payload["features"]
    assert isinstance(features, list)
    payload["features"] = list(reversed(features))
    payload["features"][0]["properties"]["datetime"] = "2026-08-18T01:49:34Z"
    result, _ = await scan(payload=payload)

    assert len(result.records) == 1
    event = result.records[0]
    assert isinstance(event, DisasterEvent)
    assert event.geometry is not None
    assert event.geometry.coordinates[0].latitude == 32.5
    assert event.geometry.coordinates[0].longitude == 133.5
    assert event.source.canonical_url.endswith("E012N033T3")
    assert event.event_time == datetime(2026, 8, 18, 1, 49, 33, tzinfo=UTC)
    assert event.provider_ids == (
        event.event_id,
        "cems-gfm:item:ENSEMBLE_FLOOD_20260818T014933_VV_AS020M_E012N033T4",
        "cems-gfm:item:ENSEMBLE_FLOOD_20260818T014933_VV_AS020M_E012N033T3",
    )


async def test_malformed_or_untrusted_assets_fail_closed() -> None:
    payload = load_fixture("cems_gfm_stac_search.json")
    features = payload["features"]
    assert isinstance(features, list)
    for feature in features:
        assert isinstance(feature, dict)
        assets = feature["assets"]
        assert isinstance(assets, dict)
        assets["ensemble_flood_extent"]["href"] = "https://evil.example/flood.tif"
    result, requests = await scan(payload=payload)

    assert result.records == ()
    assert result.issues[0].reason_code == "source_policy_violation"
    assert len(requests) == 1


@pytest.mark.parametrize("asset_value", [None, {}])
async def test_missing_or_malformed_assets_fail_closed(asset_value: object) -> None:
    payload = load_fixture("cems_gfm_stac_search.json")
    features = payload["features"]
    assert isinstance(features, list)
    for feature in features:
        assert isinstance(feature, dict)
        assets = feature["assets"]
        assert isinstance(assets, dict)
        assets["ensemble_flood_extent"] = asset_value
    result, requests = await scan(payload=payload)

    assert result.records == ()
    assert [issue.reason_code for issue in result.issues] == [
        "invalid_record",
        "invalid_record",
    ]
    assert len(requests) == 1


async def test_non_flood_disasters_make_no_network_request() -> None:
    result, requests = await scan(query=five_day_query(Disaster.EARTHQUAKE))

    assert result.records == ()
    assert requests == []


async def test_provider_http_failures_remain_typed() -> None:
    result, _ = await scan(status=503)

    assert result.records == ()
    assert result.issues[0].reason_code == "http_server_error"
    assert result.issues[0].retryable


async def worldwide_scan(payload, *, stats=None, limit=50):
    return await scan(
        payload=payload,
        stats=stats,
        query=WorldwideDisasterQuery(Disaster.FLOOD, limit=limit),
    )


async def test_excess_stac_items_do_not_trigger_extra_statistics_requests():
    payload = load_fixture("cems_gfm_stac_search.json")
    result, requests = await worldwide_scan(payload, limit=1)
    assert len(requests) == 2
    assert len(result.records[0].provider_ids) == 2
    assert not result.scan_complete


async def test_dateline_tile_center_stays_on_the_dateline():
    payload = load_fixture("cems_gfm_stac_search.json")
    payload["features"][0]["geometry"]["coordinates"] = [
        [[179, 0], [-179, 0], [-179, 1], [179, 1], [179, 0]]
    ]
    result, _ = await worldwide_scan(payload)
    center = result.records[0].geometry.coordinates[0]
    assert abs(center.longitude) == 180
    assert center.latitude == 0.5


@pytest.mark.parametrize(
    "coordinates",
    [
        [139, 35],
        [[139, 35], [141, 35], [140, 36], [139, 35]],
        [[[139, 35], [141, 35], [140, 36], [139, 37]]],
        [[[139, 35], [139, 35], [139, 35], [139, 35]]],
        [[[10**400, 35], [141, 35], [140, 36], [10**400, 35]]],
    ],
)
async def test_malformed_tile_is_excluded_before_statistics(coordinates):
    payload = load_fixture("cems_gfm_stac_search.json")
    payload["features"][0]["geometry"]["coordinates"] = coordinates
    result, requests = await worldwide_scan(payload)
    assert len(requests) == 2
    assert len(result.records) == 1
    assert result.records[0].source.canonical_url.endswith("E012N033T4")
    assert result.issues[0].reason_code == "invalid_record"


@pytest.mark.parametrize(
    "histogram",
    [
        [[], []],
        [[10**400], [1]],
        [[True], [1]],
        [[-1, 2], [0, 1]],
        [[2, 0], [1, 1]],
    ],
)
async def test_malformed_statistics_are_not_evidence_of_flood_or_absence(histogram):
    payload = load_fixture("cems_gfm_stac_search.json")
    stats = load_fixture("cems_gfm_flood_statistics.json")
    stats["properties"]["statistics"]["b1"]["histogram"] = histogram
    result, _ = await worldwide_scan(payload, stats=stats)
    assert not result.records
    assert result.issues and all(
        issue.reason_code == "invalid_record" for issue in result.issues
    )


async def test_repeated_stac_item_is_inspected_and_attributed_only_once():
    payload = load_fixture("cems_gfm_stac_search.json")
    payload["features"].append(payload["features"][0])
    result, requests = await worldwide_scan(payload)
    assert len(requests) == 3
    assert result.records_seen == 3
    assert len(result.records[0].provider_ids) == 3


async def test_short_stac_page_with_next_link_cannot_claim_complete_coverage():
    payload = load_fixture("cems_gfm_stac_search.json")
    payload["links"] = [
        {"rel": "next", "href": "https://stac.eodc.eu/api/v1/search?page=2"}
    ]
    result, requests = await worldwide_scan(payload)
    assert not result.scan_complete
    assert len(requests) == 3
    assert any(
        issue.reason_code == "acquisition_limit_reached" for issue in result.issues
    )


async def test_conflicting_tile_ids_do_not_trigger_a_second_inspection():
    payload = load_fixture("cems_gfm_stac_search.json")
    first, second = payload["features"]
    second["id"] = first["id"]
    result, requests = await worldwide_scan(payload)
    assert len(requests) == 2
    assert result.issues[0].reason_code == "invalid_record"
    assert len(result.records[0].provider_ids) == 2
