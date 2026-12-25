import copy
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest
from provider_fixtures import client_for, five_day_query, load_fixture

from disaster_monitor.application.disaster import WorldwideDisasterQuery
from disaster_monitor.domain.disaster import (
    Disaster,
    DisasterEvent,
    EventGeometryKind,
    IncidentActivityStatus,
    MeasurementKind,
    SourceAuthority,
)
from disaster_monitor.infrastructure.disaster.nasa_eonet_adapter import (
    NasaEonetWildfireAdapter,
)
from disaster_monitor.infrastructure.geography.static_country_catalog import (
    StaticCountryCatalog,
)

NOW = datetime(2026, 8, 18, 12, tzinfo=UTC)


def _eonet_payload_with_geometry(
    geometry: list[dict[str, object]],
    *,
    event_id: str = "EONET_LONG_RUNNING",
) -> dict[str, object]:
    event = copy.deepcopy(load_fixture("nasa_eonet_wildfires.json")["events"][0])
    assert isinstance(event, dict)
    event["id"] = event_id
    event["geometry"] = geometry
    return {"events": [event]}


def _eonet_point(date: str, longitude: float = 140.0, latitude: float = 36.0):
    return {
        "date": date,
        "type": "Point",
        "coordinates": [longitude, latitude],
        "magnitudeValue": 2500,
        "magnitudeUnit": "acres",
    }


@pytest.mark.asyncio
async def test_eonet_translates_event_geometry_measurement_and_source_timestamps() -> (
    None
):
    requests: list[httpx.Request] = []
    client = client_for(load_fixture("nasa_eonet_wildfires.json"), requests)
    adapter = NasaEonetWildfireAdapter(client=client, geography=StaticCountryCatalog())

    result = await adapter.find_recent_events(
        five_day_query(Disaster.WILDFIRE), now=NOW
    )

    assert len(result.records) == 1
    event = result.records[0]
    assert isinstance(event, DisasterEvent)
    assert event.event_id == "eonet:EONET_FIXTURE_1"
    assert event.provider_ids == ("eonet:EONET_FIXTURE_1",)
    assert event.lineage_ids == ()
    assert event.event_time == datetime(2026, 8, 15, 10, tzinfo=UTC)
    assert event.source.published_at == event.event_time
    assert event.source.updated_at == datetime(2026, 8, 17, 10, tzinfo=UTC)
    assert event.source.authority is SourceAuthority.SECONDARY
    assert event.source.source_id == "nasa-eonet-wildfires"
    assert event.source.canonical_url == (
        "https://eonet.gsfc.nasa.gov/api/v3/events/EONET_FIXTURE_1"
    )
    assert event.geometry is not None
    assert event.geometry.kind is EventGeometryKind.POINT
    assert event.geometry.coordinates[0].latitude == 36.0
    assert event.geometry.coordinates[0].longitude == 140.0
    measurement = event.measurement(MeasurementKind.MAGNITUDE)
    assert measurement is not None
    assert measurement.value == 2500
    assert measurement.unit == "acres"
    assert requests[0].url.host == "eonet.gsfc.nasa.gov"
    await client.aclose()


@pytest.mark.asyncio
async def test_eonet_admits_valid_gdacs_lineage_and_explicit_closure() -> None:
    payload = _eonet_payload_with_geometry([_eonet_point("2026-08-17T10:00:00Z")])
    event = payload["events"][0]
    assert isinstance(event, dict)
    event["sources"] = [
        {
            "id": "GDACS",
            "url": "https://www.gdacs.org/report.aspx?eventtype=WF&eventid=1031816",
        }
    ]
    event["closed"] = "2026-08-17T11:00:00Z"
    client = client_for(payload, [])

    result = await NasaEonetWildfireAdapter(
        client=client, geography=StaticCountryCatalog()
    ).find_recent_events(five_day_query(Disaster.WILDFIRE), now=NOW)

    assert len(result.records) == 1
    admitted = result.records[0]
    assert admitted.lineage_ids == ("gdacs:wf:1031816",)
    assert admitted.activity_status is IncidentActivityStatus.ENDED
    await client.aclose()


@pytest.mark.asyncio
async def test_eonet_country_and_worldwide_queries_are_bounded_and_scoped() -> None:
    requests: list[httpx.Request] = []
    client = client_for(load_fixture("nasa_eonet_wildfires.json"), requests)
    adapter = NasaEonetWildfireAdapter(client=client, geography=StaticCountryCatalog())

    await adapter.find_recent_events(five_day_query(Disaster.WILDFIRE), now=NOW)
    await adapter.find_worldwide_events(
        WorldwideDisasterQuery(Disaster.WILDFIRE, time_window_days=365, limit=999),
        now=NOW,
    )

    country_params = dict(requests[0].url.params.multi_items())
    assert country_params == {
        "category": "wildfires",
        "status": "all",
        "start": "2026-08-13",
        "end": "2026-08-18",
        "limit": "500",
        "bbox": "122.0,46.0,154.0,20.0",
    }
    worldwide_params = dict(requests[1].url.params.multi_items())
    assert worldwide_params == {
        "category": "wildfires",
        "status": "all",
        "start": "2026-07-19",
        "end": "2026-08-18",
        "limit": "500",
    }
    await client.aclose()


@pytest.mark.asyncio
async def test_eonet_honors_small_worldwide_limit_without_exceeding_provider_max() -> (
    None
):
    requests: list[httpx.Request] = []
    client = client_for(load_fixture("nasa_eonet_wildfires.json"), requests)
    adapter = NasaEonetWildfireAdapter(client=client)

    await adapter.find_worldwide_events(
        WorldwideDisasterQuery(Disaster.WILDFIRE, limit=1), now=NOW
    )

    params = dict(requests[0].url.params.multi_items())
    assert params["limit"] == "1"
    await client.aclose()


@pytest.mark.asyncio
async def test_eonet_long_running_event_keeps_source_start_outside_query_window() -> (
    None
):
    payload = _eonet_payload_with_geometry(
        [
            _eonet_point("2026-08-10T10:00:00Z"),
            _eonet_point("2026-08-15T10:00:00Z", 141.0, 37.0),
            _eonet_point("2026-08-17T10:00:00Z", 142.0, 38.0),
        ]
    )
    client = client_for(payload, [])
    result = await NasaEonetWildfireAdapter(
        client=client, geography=StaticCountryCatalog()
    ).find_recent_events(five_day_query(Disaster.WILDFIRE), now=NOW)

    assert len(result.records) == 1
    event = result.records[0]
    assert event.event_time == datetime(2026, 8, 10, 10, tzinfo=UTC)
    assert event.source.updated_at == datetime(2026, 8, 17, 10, tzinfo=UTC)
    assert event.geometry is not None
    assert event.geometry.coordinates[0].longitude == 142.0
    await client.aclose()


@pytest.mark.asyncio
async def test_eonet_historical_only_event_is_not_admitted_as_current() -> None:
    payload = _eonet_payload_with_geometry([_eonet_point("2026-08-10T10:00:00Z")])
    client = client_for(payload, [])
    result = await NasaEonetWildfireAdapter(
        client=client, geography=StaticCountryCatalog()
    ).find_recent_events(five_day_query(Disaster.WILDFIRE), now=NOW)

    assert result.records == ()
    assert any(issue.reason_code == "invalid_record" for issue in result.issues)
    await client.aclose()


@pytest.mark.parametrize(
    "bad_point",
    [
        _eonet_point("not-a-date"),
        _eonet_point("2026-08-16T10:00:00+01:75"),
        _eonet_point("2026-08-16T10:00:00-0060"),
        _eonet_point("2026-08-16T10:00:00+01:00:90"),
        _eonet_point("0001-01-01T00:00:00+01:00"),
        _eonet_point("2026-08-16T10:00:00Z", 10**400),
    ],
)
async def test_eonet_malformed_middle_geometry_preserves_event(bad_point) -> None:
    payload = _eonet_payload_with_geometry(
        [
            _eonet_point("2026-08-10T10:00:00Z"),
            bad_point,
            _eonet_point("2026-08-17T10:00:00Z", 141.0, 37.0),
        ]
    )
    client = client_for(payload, [])
    result = await NasaEonetWildfireAdapter(
        client=client, geography=StaticCountryCatalog()
    ).find_recent_events(five_day_query(Disaster.WILDFIRE), now=NOW)

    assert len(result.records) == 1
    assert result.records[0].event_time == datetime(2026, 8, 10, 10, tzinfo=UTC)
    assert any(issue.reason_code == "invalid_geometry" for issue in result.issues)
    await client.aclose()


@pytest.mark.asyncio
async def test_eonet_geometry_order_and_inclusive_boundaries_are_deterministic() -> (
    None
):
    start = datetime(2026, 8, 13, tzinfo=UTC)
    end = datetime(2026, 8, 18, tzinfo=UTC)
    geometry = [
        _eonet_point(start.isoformat().replace("+00:00", "Z")),
        _eonet_point(end.isoformat().replace("+00:00", "Z"), 141.0, 37.0),
    ]
    bounded = replace(five_day_query(Disaster.WILDFIRE), date_from=start, date_to=end)

    forward_client = client_for(_eonet_payload_with_geometry(geometry), [])
    reverse_client = client_for(
        _eonet_payload_with_geometry(list(reversed(geometry))), []
    )
    forward = await NasaEonetWildfireAdapter(
        client=forward_client, geography=StaticCountryCatalog()
    ).find_recent_events(bounded, now=NOW)
    reverse = await NasaEonetWildfireAdapter(
        client=reverse_client, geography=StaticCountryCatalog()
    ).find_recent_events(bounded, now=NOW)

    assert len(forward.records) == len(reverse.records) == 1
    assert forward.records[0] == reverse.records[0]
    assert forward.records[0].event_time == start
    assert forward.records[0].source.updated_at == end
    await forward_client.aclose()
    await reverse_client.aclose()


@pytest.mark.asyncio
async def test_eonet_malformed_sibling_does_not_change_valid_normalization() -> None:
    valid = copy.deepcopy(load_fixture("nasa_eonet_wildfires.json")["events"][0])
    assert isinstance(valid, dict)
    malformed = {"id": "bad"}
    results = []
    for events in ([malformed, valid], [valid, malformed]):
        client = client_for({"events": copy.deepcopy(events)}, [])
        results.append(
            await NasaEonetWildfireAdapter(client=client).find_worldwide_events(
                WorldwideDisasterQuery(Disaster.WILDFIRE), now=NOW
            )
        )
        await client.aclose()

    assert results[0].records == results[1].records
    assert all(issue.reason_code == "invalid_record" for issue in results[0].issues)
    assert all(issue.reason_code == "invalid_record" for issue in results[1].issues)


@pytest.mark.asyncio
async def test_eonet_duplicate_identity_is_deduplicated_or_rejected() -> None:
    valid = copy.deepcopy(load_fixture("nasa_eonet_wildfires.json")["events"][0])
    assert isinstance(valid, dict)
    equivalent = copy.deepcopy(valid)
    conflicting = copy.deepcopy(valid)
    assert isinstance(conflicting, dict)
    conflicting["title"] = "Conflicting same EONET identity"
    for duplicate_events, expected_count, expected_issue in (
        ([valid, equivalent], 1, None),
        ([valid, conflicting], 0, "duplicate_identity"),
    ):
        client = client_for({"events": duplicate_events}, [])
        result = await NasaEonetWildfireAdapter(client=client).find_worldwide_events(
            WorldwideDisasterQuery(Disaster.WILDFIRE), now=NOW
        )
        assert len(result.records) == expected_count
        if expected_issue is not None:
            assert any(issue.reason_code == expected_issue for issue in result.issues)
        await client.aclose()


@pytest.mark.asyncio
async def test_eonet_rejects_bbox_hit_outside_country_polygon_and_supports_area() -> (
    None
):
    payload = load_fixture("nasa_eonet_wildfires.json")
    events = payload["events"]
    assert isinstance(events, list)
    valid = events[0]
    assert isinstance(valid, dict)
    geometry = valid["geometry"]
    assert isinstance(geometry, list)
    for observation in geometry:
        assert isinstance(observation, dict)
        observation["coordinates"] = [124.0, 40.0]
    requests: list[httpx.Request] = []
    client = client_for(payload, requests)
    adapter = NasaEonetWildfireAdapter(client=client, geography=StaticCountryCatalog())

    result = await adapter.find_recent_events(
        five_day_query(Disaster.WILDFIRE), now=NOW
    )

    assert result.records == ()
    assert any(issue.reason_code == "country_mismatch" for issue in result.issues)
    await client.aclose()

    area_payload = load_fixture("nasa_eonet_wildfires.json")
    area_events = area_payload["events"]
    assert isinstance(area_events, list)
    area_event = area_events[0]
    assert isinstance(area_event, dict)
    area_event["geometry"] = [
        {
            "date": "2026-08-17T10:00:00Z",
            "type": "Polygon",
            "coordinates": [
                [
                    [138.0, 34.0],
                    [141.0, 34.0],
                    [141.0, 37.0],
                    [138.0, 34.0],
                ]
            ],
            "magnitudeValue": 2500,
            "magnitudeUnit": "acres",
        }
    ]
    area_requests: list[httpx.Request] = []
    area_client = client_for(area_payload, area_requests)
    area_adapter = NasaEonetWildfireAdapter(
        client=area_client, geography=StaticCountryCatalog()
    )
    area_result = await area_adapter.find_recent_events(
        five_day_query(Disaster.WILDFIRE), now=NOW
    )
    assert len(area_result.records) == 1
    assert area_result.records[0].geometry is not None
    assert area_result.records[0].geometry.kind is EventGeometryKind.AREA
    await area_client.aclose()


@pytest.mark.asyncio
async def test_eonet_does_not_use_nested_urls_and_keeps_valid_siblings() -> None:
    payload = load_fixture("nasa_eonet_wildfires.json")
    requests: list[httpx.Request] = []
    client = client_for(payload, requests)
    adapter = NasaEonetWildfireAdapter(client=client)

    result = await adapter.find_worldwide_events(
        WorldwideDisasterQuery(Disaster.WILDFIRE), now=NOW
    )

    assert [event.event_id for event in result.records] == ["eonet:EONET_FIXTURE_1"]
    assert any(issue.reason_code == "invalid_record" for issue in result.issues)
    assert result.records[0].source.canonical_url.startswith(
        "https://eonet.gsfc.nasa.gov/"
    )
    assert NasaEonetWildfireAdapter.allowed_hosts == frozenset({"eonet.gsfc.nasa.gov"})
    await client.aclose()


@pytest.mark.asyncio
async def test_eonet_accepts_its_json_body_with_provider_rss_media_type() -> None:
    requests: list[httpx.Request] = []
    client = client_for(
        load_fixture("nasa_eonet_wildfires.json"),
        requests,
        content_type="application/rss+xml; charset=utf-8",
    )
    adapter = NasaEonetWildfireAdapter(client=client)

    result = await adapter.find_worldwide_events(
        WorldwideDisasterQuery(Disaster.WILDFIRE), now=NOW
    )

    assert result.records
    await client.aclose()


@pytest.mark.parametrize(
    "link",
    [
        "https://[broken/report",
        "https://www.gdacs.org:invalid/report.aspx?eventtype=WF&eventid=123",
        "https://www.gdacs.org/report.aspx?eventtype=WF&eventid=123&eventid=456",
        "https://www.gdacs.org/report.aspx?eventtype=WF&eventtype=EQ&eventid=123",
    ],
)
async def test_bad_lineage_links_do_not_discard_or_misattribute_the_wildfire(link):
    payload = _eonet_payload_with_geometry([_eonet_point("2026-08-17T10:00:00Z")])
    payload["events"][0]["sources"] = [{"id": "GDACS", "url": link}]
    async with client_for(payload, []) as client:
        result = await NasaEonetWildfireAdapter(client=client).find_worldwide_events(
            WorldwideDisasterQuery(Disaster.WILDFIRE), now=NOW
        )
    (event,) = result.records
    assert not event.lineage_ids


async def test_eonet_country_result_at_request_cap_is_incomplete(monkeypatch):
    monkeypatch.setattr(
        "disaster_monitor.infrastructure.disaster.nasa_eonet_adapter._MAX_EVENTS", 1
    )
    async with client_for(load_fixture("nasa_eonet_wildfires.json"), []) as client:
        adapter = NasaEonetWildfireAdapter(
            client=client, geography=StaticCountryCatalog()
        )
        result = await adapter.find_recent_events(
            five_day_query(Disaster.WILDFIRE), now=NOW
        )
    assert len(result.records) == 1
    assert not result.scan_complete


async def test_nasa_catalog_skips_empty_requests():
    requests = []
    async with client_for(
        load_fixture("nasa_eonet_wildfires.json"), requests
    ) as client:
        result = await NasaEonetWildfireAdapter(client=client).find_worldwide_events(
            WorldwideDisasterQuery(Disaster.WILDFIRE, limit=0), now=NOW
        )
    assert not requests and not result.records


@pytest.mark.parametrize("categories", [[], [{}], [{"id": "  "}], [{"id": 17}]])
async def test_unreadable_eonet_categories_are_not_a_successful_empty_scan(
    categories: list[object],
) -> None:
    event = copy.deepcopy(load_fixture("nasa_eonet_wildfires.json")["events"][0])
    event["categories"] = categories
    async with client_for({"events": [event]}, []) as client:
        batch = await NasaEonetWildfireAdapter(client=client).find_worldwide_events(
            WorldwideDisasterQuery(Disaster.WILDFIRE), now=NOW
        )
    assert not batch.records
    assert [issue.reason_code for issue in batch.issues] == ["invalid_record"]


async def test_eonet_valid_non_fire_categories_are_filtered_normally() -> None:
    async with client_for(
        {"events": [{"categories": [{"id": "volcanoes"}]}]}, []
    ) as client:
        batch = await NasaEonetWildfireAdapter(client=client).find_worldwide_events(
            WorldwideDisasterQuery(Disaster.WILDFIRE), now=NOW
        )
    assert not batch.records
    assert [issue.reason_code for issue in batch.issues] == ["empty_result"]


async def test_future_observation_cannot_set_a_valid_wildfire_update_time() -> None:
    payload = _eonet_payload_with_geometry(
        [
            _eonet_point("2026-08-15T10:00:00Z"),
            _eonet_point("2026-08-19T10:00:00Z", 142, 38),
            _eonet_point("2026-08-17T10:00:00Z", 141, 37),
        ]
    )
    async with client_for(payload, []) as client:
        batch = await NasaEonetWildfireAdapter(client=client).find_worldwide_events(
            WorldwideDisasterQuery(Disaster.WILDFIRE), now=NOW
        )
    (event,) = batch.records
    assert event.event_time == datetime(2026, 8, 15, 10, tzinfo=UTC)
    assert event.source.updated_at == datetime(2026, 8, 17, 10, tzinfo=UTC)
    assert event.geometry is not None
    assert event.geometry.coordinates[0].longitude == 141
    assert [issue.reason_code for issue in batch.issues] == ["invalid_geometry"]
