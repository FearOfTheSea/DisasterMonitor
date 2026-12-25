import json
import unicodedata
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest

from disaster_monitor.application.incidents.mention_geography import (
    resolve_event_places,
)
from disaster_monitor.application.ports.mention_geography import PlaceResolution
from disaster_monitor.domain.discovery import (
    DiscoveryArticle,
    ReportingInterval,
    assess_article,
    group_reports,
)
from disaster_monitor.domain.evidence_types import SourceReference
from disaster_monitor.infrastructure.geography.nominatim_mentions import (
    NominatimMentionResolver,
)

NOW = datetime(2026, 10, 18, 12, tzinfo=UTC)
POLYGON = {"type": "Polygon", "coordinates": [[[1, 1], [2, 1], [2, 2], [1, 1]]]}


@pytest.mark.parametrize(
    "items,status",
    [
        ([], "unresolved"),
        ([{"addresstype": "country"}], "unresolved"),
        ([{}, {}], "unresolved"),
        (
            [
                {
                    "addresstype": "city",
                    "display_name": "Unrelated city, Country",
                    "geojson": POLYGON,
                    "osm_type": "relation",
                    "osm_id": 123,
                }
            ],
            "unresolved",
        ),
        (
            [
                {
                    "addresstype": "city",
                    "geojson": {"type": "Point", "coordinates": [1, 1]},
                }
            ],
            "unresolved",
        ),
        (
            [
                {
                    "addresstype": "city",
                    "geojson": POLYGON,
                    "osm_type": "relation",
                    "osm_id": 123,
                    "display_name": "Riverton, Country",
                }
            ],
            "resolved",
        ),
    ],
)
async def test_place_resolution_requires_unique_valid_noncountry_polygon_and_caches(
    tmp_path, items, status
):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=items)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = NominatimMentionResolver(
            "https://places.example/search", tmp_path / "cache.json", client=client
        )
        first = await adapter.resolve("Riverton", "Country")
        assert first.status == status
        assert await adapter.resolve("Riverton", "Country") == first
        assert len(calls) == 1
        if first.geometry:
            assert first.geometry.estimated
            assert "not a damage footprint" in first.geometry.description
            assert (
                first.geometry.source.canonical_url
                == "https://www.openstreetmap.org/relation/123"
            )
        await adapter.aclose()


async def test_place_failures_and_enrichment_budget_preserve_candidates():
    source = SourceReference(
        "news", "Daily", "Regional update", "https://news.example/one", NOW, None, NOW
    )
    reports = tuple(
        assess_article(
            DiscoveryArticle(
                replace(source, canonical_url=f"https://news.example/{i}"),
                f"Floods hit {place} on 9 October 2026.",
            ),
            ReportingInterval.at_start(7, NOW),
        )
        for i, place in enumerate(["Riverton", "Lakeview", "Hilltown"])
    )

    class Resolver:
        calls = 0

        async def resolve(self, place, country_context):
            self.calls += 1
            if self.calls == 1:
                raise TimeoutError()
            return PlaceResolution("ambiguous", detail="Ambiguous place; no selection.")

    resolver = Resolver()
    result = await resolve_event_places(group_reports(reports), resolver, maximum=2)
    assert len(result) == 3
    assert resolver.calls == 2
    assert all(e.geometry is None for e in result)
    assert "failed" in result[0].collection_notices[0]
    assert "budget" in result[2].collection_notices[0]


@pytest.mark.parametrize("point_first", [True, False])
async def test_one_named_boundary_is_usable_when_a_city_centroid_is_also_returned(
    tmp_path, point_first
):
    boundary = {
        "name": "Riverton",
        "addresstype": "province",
        "osm_type": "relation",
        "osm_id": 123,
        "geojson": POLYGON,
    }
    point = {
        "name": "Riverton",
        "addresstype": "city",
        "osm_type": "node",
        "osm_id": 456,
        "geojson": {"type": "Point", "coordinates": [1, 1]},
    }
    items = [point, boundary] if point_first else [boundary, point]
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=items))
    ) as client:
        resolver = NominatimMentionResolver(
            "https://places.example/search", tmp_path / "cache.json", client=client
        )
        result = await resolver.resolve("Riverton", "Country")
        assert result.status == "resolved"
        assert result.geometry.estimated
        assert result.geometry.source.canonical_url.endswith("/relation/123")
        assert "not a damage footprint" in result.geometry.description
        await resolver.aclose()


async def test_multiple_matching_boundaries_remain_ambiguous(tmp_path):
    items = [
        {
            "name": "Riverton",
            "addresstype": "province",
            "osm_type": "relation",
            "osm_id": identifier,
            "geojson": POLYGON,
        }
        for identifier in (123, 456)
    ]
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=items))
    ) as client:
        resolver = NominatimMentionResolver(
            "https://places.example/search", tmp_path / "cache.json", client=client
        )
        result = await resolver.resolve("Riverton", "Country")
        assert result.status == "ambiguous"
        assert result.geometry is None
        await resolver.aclose()


async def test_bounded_lookup_prioritizes_dated_occurrences_over_forecasts():
    source = SourceReference(
        "news", "Daily", "Regional update", "https://news.example/one", NOW, None, NOW
    )
    reports = tuple(
        assess_article(
            DiscoveryArticle(
                replace(source, canonical_url=f"https://news.example/{i}"), text
            ),
            ReportingInterval.at_start(7, NOW),
        )
        for i, text in enumerate(
            (
                "Forecast floods could hit Lakeview.",
                "An earthquake struck Riverton on 9 October 2026.",
            )
        )
    )
    calls = []

    class Resolver:
        async def resolve(self, place, country_context):
            calls.append(place)
            return PlaceResolution("unresolved", detail="No unique match")

    await resolve_event_places(group_reports(reports), Resolver(), maximum=1)
    assert calls == ["Riverton"]


async def test_compound_named_places_can_supply_explicit_partial_inspection_context():
    source = SourceReference(
        "news",
        "Daily",
        "Earthquake in Highland & River Province",
        "https://news.example/quake",
        NOW,
        None,
        NOW,
    )
    (event,) = group_reports(
        (
            assess_article(
                DiscoveryArticle(
                    source,
                    "An earthquake struck on 9 October 2026.",
                    location="Country",
                ),
                ReportingInterval.at_start(7, NOW),
            ),
        )
    )
    calls = []

    class Resolver:
        async def resolve(self, place, country_context):
            calls.append(place)
            if place == "Highland":
                return PlaceResolution("unresolved", detail="No polygon")
            from disaster_monitor.domain.events import (
                EventCoordinate,
                EventGeometry,
                EventGeometryKind,
            )

            return PlaceResolution(
                "resolved",
                EventGeometry(
                    EventGeometryKind.AREA,
                    source,
                    tuple(
                        EventCoordinate(lat, lon)
                        for lat, lon in ((1, 1), (1, 2), (2, 2), (1, 1))
                    ),
                    description="Administrative context; not a damage footprint",
                    estimated=True,
                ),
                "Administrative context",
            )

    (enriched,) = await resolve_event_places((event,), Resolver(), maximum=2)
    assert calls == ["Highland", "River Province"]
    assert enriched.geometry is not None
    assert "Only River Province" in enriched.geometry.description
    assert "Highland & River Province" in enriched.geometry.description
    assert enriched.location == event.location


LOCAL_BOUNDARY = {
    "name": "Cần Thơ",
    "addresstype": "city",
    "osm_id": 123,
    "osm_type": "relation",
    "geojson": POLYGON,
}


async def test_malformed_place_response_does_not_survive_provider_recovery(tmp_path):
    path = tmp_path / "places.json"
    attempts = []

    def respond(request):
        attempts.append(request)
        return httpx.Response(
            200,
            json={"error": "temporarily unavailable"}
            if len(attempts) == 1
            else [LOCAL_BOUNDARY],
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        for expected in ("unavailable", "resolved"):
            resolver = NominatimMentionResolver(
                "https://places.example/search", path, client=client
            )
            try:
                result = await resolver.resolve("Cần Thơ", "Việt Nam")
                assert result.status == expected
                if expected == "unavailable":
                    assert (
                        await resolver.resolve("Cần Thơ", "Việt Nam")
                    ).status == expected
                    assert len(attempts) == 1
            finally:
                await resolver.aclose()
    assert len(attempts) == 2


@pytest.mark.parametrize(
    "broken",
    [
        {"items": {"error": "not a search result"}, "retrieved_at": NOW.isoformat()},
        {"items": [LOCAL_BOUNDARY], "retrieved_at": "2026-10-18"},
        {"items": [LOCAL_BOUNDARY], "retrieved_at": "invalid"},
        {"items": [None], "retrieved_at": NOW.isoformat()},
    ],
)
async def test_recover_corrupt_cache_row_without_replacing_other_results(
    tmp_path, broken
):
    path = tmp_path / "places.json"
    valid = {"items": [], "retrieved_at": NOW.isoformat()}
    path.write_text(json.dumps({"Cần Thơ, Việt Nam": broken, "Another place": valid}))
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json=[LOCAL_BOUNDARY])

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        resolver = NominatimMentionResolver(
            "https://places.example/search", path, client=client
        )
        try:
            result = await resolver.resolve("Cần Thơ", "Việt Nam")
            assert (
                result.status == "resolved"
                and result.geometry.source.retrieved_at.utcoffset() is not None
            )
            assert len(calls) == 1
            assert (
                await resolver.resolve("Another place", None)
            ).status == "unresolved"
            assert json.loads(path.read_text())["Another place"] == valid
        finally:
            await resolver.aclose()


async def test_canonical_local_spelling_matches_and_reuses_one_lookup(tmp_path):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json=[LOCAL_BOUNDARY])

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        resolver = NominatimMentionResolver(
            "https://places.example/search", tmp_path / "places.json", client=client
        )
        try:
            result = await resolver.resolve(
                unicodedata.normalize("NFD", "Cần Thơ"), "Việt Nam"
            )
            assert result.status == "resolved"
            assert (await resolver.resolve("Cần Thơ", "Việt Nam")).status == "resolved"
            assert len(requests) == 1
        finally:
            await resolver.aclose()


@pytest.mark.parametrize("identity", [True, 123.9, "+123"])
async def test_invalid_osm_identity_must_not_point_to_a_different_boundary(
    tmp_path, identity
):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json=[dict(LOCAL_BOUNDARY, osm_id=identity)])
        )
    ) as client:
        resolver = NominatimMentionResolver(
            "https://places.example/search", tmp_path / "places.json", client=client
        )
        try:
            result = await resolver.resolve("Cần Thơ", "Việt Nam")
            assert result.geometry is None
        finally:
            await resolver.aclose()


async def test_cache_write_failure_preserves_resolved_place_in_memory(tmp_path):
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("existing file")
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json=[LOCAL_BOUNDARY])

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        resolver = NominatimMentionResolver(
            "https://places.example/search", blocked / "places.json", client=client
        )
        try:
            first = await resolver.resolve("Cần Thơ", "Việt Nam")
            assert first.status == "resolved"
            assert await resolver.resolve("Cần Thơ", "Việt Nam") == first
            assert len(calls) == 1
            assert blocked.read_text() == "existing file"
        finally:
            await resolver.aclose()


async def test_place_recovery_respects_retry_after_without_delaying_other_valid_results(
    tmp_path, monkeypatch
):
    from disaster_monitor.infrastructure.geography import nominatim_mentions

    clock = [100.0]

    def now():
        return clock[0]

    schedule = nominatim_mentions.ScheduledNewsJson
    monkeypatch.setattr(nominatim_mentions, "monotonic", now)
    monkeypatch.setattr(
        nominatim_mentions,
        "ScheduledNewsJson",
        lambda *args, **kwargs: schedule(*args, clock=now, **kwargs),
    )
    requests = []

    def respond(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(429, headers={"Retry-After": "1200"})
        if len(requests) == 2:
            return httpx.Response(200, json=[dict(LOCAL_BOUNDARY, osm_id=False)])
        return httpx.Response(200, json=[dict(LOCAL_BOUNDARY, name="Mỹ Tho")])

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        resolver = NominatimMentionResolver(
            "https://places.example/search", tmp_path / "places.json", client=client
        )
        try:
            assert (
                await resolver.resolve("Cần Thơ", "Việt Nam")
            ).status == "unavailable"
            clock[0] += 901
            assert (
                await resolver.resolve("Cần Thơ", "Việt Nam")
            ).status == "unavailable"
            assert len(requests) == 1
            clock[0] += 300
            assert (await resolver.resolve("Cần Thơ", "Việt Nam")).geometry is None
            assert len(requests) == 2
            clock[0] += 16
            assert (await resolver.resolve("Mỹ Tho", "Việt Nam")).status == "resolved"
        finally:
            await resolver.aclose()


def _flood_in(place, day=12):
    source = SourceReference(
        "news",
        "Daily",
        "Regional update",
        f"https://news.example/{day}",
        NOW,
        None,
        NOW,
    )
    article = DiscoveryArticle(
        source, f"Floods in {place} unleashed chaos on {day} October 2026."
    )
    return assess_article(article, ReportingInterval.at_start(7, NOW))


@pytest.mark.parametrize(
    "place", ["Đà Nẵng", "Bình Định", "Ấp Bắc", unicodedata.normalize("NFD", "Cần Thơ")]
)
def test_local_names_preserve_the_complete_location_and_occurrence_wording(place):
    report = _flood_in(place)
    (mention,) = report.mentions
    assert mention.place is not None and mention.place.wording == place
    assert mention.role == "reported"
    assert mention.text == report.article.text
    (event,) = group_reports((report,))
    assert event.location == place


async def test_equivalent_place_spellings_share_one_lookup_without_changing_quotes():
    places = ["Cần Thơ", unicodedata.normalize("NFD", "Cần Thơ"), "Đà Nẵng"]
    events = group_reports(
        tuple(_flood_in(place, day) for day, place in enumerate(places, 12))
    )
    calls = []

    class Resolver:
        async def resolve(self, place, country_context):
            calls.append(place)
            return PlaceResolution("unresolved", detail="No unique match")

    results = await resolve_event_places(events, Resolver(), maximum=2)
    assert calls == ["Cần Thơ", "Đà Nẵng"]
    assert [event.location for event in results] == places
    assert all("No unique match" in event.collection_notices for event in results)
