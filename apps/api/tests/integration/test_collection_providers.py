"""Provider protocols return one resumable page without publisher retrieval."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from disaster_monitor.domain.collection import (
    CollectionPartition,
    CollectionProviderError,
)
from disaster_monitor.infrastructure.news.collection_providers import (
    GdeltCollectionProvider,
    ReliefWebCollectionProvider,
)
from disaster_monitor.infrastructure.news.gdelt_archive import (
    GdeltArchiveCollectionProvider,
)
from disaster_monitor.infrastructure.news.gdelt_gkg import GdeltGkgCollectionProvider
from disaster_monitor.infrastructure.news.google_news_collection import (
    GoogleNewsCollectionProvider,
)

NOW = datetime(2026, 10, 19, 12, tzinfo=UTC)
ARTICLE = {
    "title": "Flood in Riverton",
    "seendate": "20261019T120000Z",
    "url": "https://publisher.example/flood",
}


async def gdelt_page(response, *, window=timedelta(days=1), limit=100):
    def respond(request):
        assert request.url.params["maxrecords"] == str(limit)
        return response

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = GdeltCollectionProvider(
            client=client, limit=limit, minimum_interval=0
        )
        part = CollectionPartition(provider.source_id, "flood", NOW - window, NOW)
        return await provider.fetch_page(part)


@pytest.mark.parametrize("minutes", [5, 30, 1440])
async def test_capped_page_keeps_leads_and_splits_only_at_thirty_minutes_or_more(
    minutes,
):
    window = timedelta(minutes=minutes)
    page = await gdelt_page(
        httpx.Response(200, json={"articles": [ARTICLE]}), window=window, limit=1
    )
    assert len(page.leads) == 1
    assert not page.articles
    assert page.leads[0].published_at is None
    assert page.saturated is (minutes < 30)
    if page.saturated:
        assert not page.children
    else:
        left, right = page.children
        assert left.start == NOW - window
        assert left.end == right.start == NOW - window / 2
        assert right.end == NOW


async def reliefweb_page(handler, *, cursor="", limit=20):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = ReliefWebCollectionProvider(
            app_name="approved-test", client=client, limit=limit
        )
        part = CollectionPartition(
            provider.source_id, "Flood", NOW - timedelta(days=7), NOW, cursor=cursor
        )
        return await provider.fetch_page(part)


async def test_reliefweb_continuation_has_no_permanent_two_page_ceiling():
    def respond(request):
        assert request.url.params["offset"] == "40"
        return httpx.Response(200, json={"totalCount": 61, "data": []})

    assert (await reliefweb_page(respond, cursor="40")).next_cursor == "60"


@pytest.mark.parametrize(
    "provider_type",
    [
        GdeltCollectionProvider,
        GdeltArchiveCollectionProvider,
        GdeltGkgCollectionProvider,
    ],
)
@pytest.mark.parametrize(
    "status,outcome",
    [(429, "rate_limited"), (403, "access_refused"), (503, "transport_failed")],
)
async def test_provider_outcomes_preserve_retry_after_and_do_not_retry_internally(
    provider_type, status, outcome
):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(status, headers={"Retry-After": "1800"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = provider_type(client=client, minimum_interval=0)
        part = CollectionPartition(
            provider.source_id, provider.queries[0], NOW - timedelta(days=1), NOW
        )
        with pytest.raises(CollectionProviderError) as error:
            await provider.fetch_page(part)
    assert error.value.outcome == outcome
    assert error.value.retry_after_seconds == 1800
    assert len(calls) == 1


async def test_fixed_replay_retains_reports_beyond_legacy_page_budget(tmp_path):
    from disaster_monitor.application.incidents.resumable_discovery import (
        ResumableDiscovery,
    )
    from disaster_monitor.domain.discovery import ReportingInterval
    from disaster_monitor.infrastructure.news.reliefweb_discovery import (
        ReliefWebDiscoveryFeed,
    )
    from disaster_monitor.infrastructure.operations.sqlite_collection import (
        SQLiteCollectionJournal,
    )

    calls = []

    def respond(request):
        calls.append(request)
        params = request.url.params
        if params["filter[conditions][0][value]"] != "Flood":
            return httpx.Response(200, json={"totalCount": 0, "data": []})
        offset = int(params["offset"])
        return httpx.Response(
            200,
            json={
                "totalCount": 61,
                "data": [
                    {
                        "fields": {
                            "title": "Flood in Riverton",
                            "url": f"https://reliefweb.int/node/{i}",
                            "body": (
                                "Floods struck Riverton on October 18, 2026. "
                                "Officials said two people died in the flood."
                            ),
                            "date": {
                                "original": (NOW - timedelta(hours=1)).isoformat()
                            },
                            "source": [{"name": "CONTROLLED publisher"}],
                        }
                    }
                    for i in range(offset, min(offset + 20, 61))
                ],
            },
        )

    class UnusedReader:
        async def retrieve(self, lead):
            raise AssertionError("ReliefWeb supplied article text")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        legacy = ReliefWebDiscoveryFeed(
            app_name="approved-test", client=client, minimum_request_interval=0
        )
        batches = [
            batch
            async for batch in legacy.discover(
                interval=ReportingInterval.at_start(1, NOW)
            )
        ]
        old_urls = {a.source.canonical_url for batch in batches for a in batch.articles}
        old_calls = len(calls)
        provider = ReliefWebCollectionProvider(
            app_name="approved-test", client=client, minimum_interval=0
        )
        runtime = ResumableDiscovery(
            (provider,),
            UnusedReader(),
            SQLiteCollectionJournal(tmp_path / "jobs.sqlite"),
            clock=lambda: NOW,
        )
        run = await runtime.start(1)
        await runtime.wait(run.scan_id)
        result = await runtime.get(run.scan_id)
        assert len(old_urls) == 40
        assert len(result.reports) == 61
        assert old_calls == 8
        assert len(calls) - old_calls == 10
        assert result.status == "completed"
        await runtime.aclose()


async def test_provider_queue_wait_does_not_consume_the_network_timeout():
    from disaster_monitor.infrastructure.news.collection_http import CollectionHttp

    async def respond(request):
        await asyncio.sleep(0.4)
        return httpx.Response(200, json={"articles": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        http = CollectionHttp(client=client, timeout_seconds=1, minimum_interval=0)
        responses = await asyncio.gather(
            *(http.get_json("https://provider.example/search", {}) for _ in range(3))
        )
        assert len(responses) == 3


async def test_bad_gdelt_rows_do_not_discard_valid_leads():
    rows = [
        {**ARTICLE, "title": "  "},
        {**ARTICLE, "url": "https://"},
        {**ARTICLE, "seendate": "20261018T12000Z"},
        {**ARTICLE, "seendate": "20261018T115959Z"},
        {**ARTICLE, "seendate": "20261019T120001Z"},
        {**ARTICLE, "url_mobile": " "},
    ]
    page = await gdelt_page(httpx.Response(200, json={"articles": rows}))
    assert [lead.external_id for lead in page.leads] == [ARTICLE["url"]]
    assert page.saturated
    assert page.notices == ("GDELT excluded 5 invalid leads.",)


@pytest.mark.parametrize(
    "header", ["inf", "NaN", "1e300", "9" * 20, "Fri, 31 Dec 9999 23:59:59 -1200"]
)
async def test_unusable_retry_delay_preserves_rate_limit_with_default_backoff(header):
    with pytest.raises(CollectionProviderError) as caught:
        await gdelt_page(httpx.Response(429, headers={"Retry-After": header}))
    assert caught.value.outcome == "rate_limited"
    assert caught.value.retry_after_seconds is None


async def test_deeply_nested_metadata_is_an_invalid_response():
    with pytest.raises(CollectionProviderError) as caught:
        await gdelt_page(httpx.Response(200, content=b"[" * 20000 + b"]" * 20000))
    assert caught.value.outcome == "invalid_response"


async def test_invalid_content_encoding_is_not_a_transport_failure():
    response = httpx.Response(
        200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b"broken")
    )
    with pytest.raises(CollectionProviderError) as caught:
        await gdelt_page(response)
    assert caught.value.outcome == "invalid_response"


@pytest.mark.parametrize("cursor", ["-1", "2.5", "1_0", " 20", "abc"])
async def test_reliefweb_invalid_offset_fails_before_the_request(cursor):
    with pytest.raises(CollectionProviderError, match="continuation"):
        await reliefweb_page(
            lambda _: pytest.fail("invalid cursor sent"), cursor=cursor
        )


@pytest.mark.parametrize("total", [False, -1, "unknown", None])
async def test_invalid_reliefweb_total_does_not_hide_the_next_page(total):
    fields = {"title": "Flood report", "url": "https://reliefweb.int/node/1"}
    rows = [{"fields": fields}, {"fields": {**fields, "title": " "}}]
    response = httpx.Response(200, json={"data": rows, "totalCount": total})
    page = await reliefweb_page(lambda _: response, limit=2)
    assert page.next_cursor == "2"
    assert len(page.articles) == 1
    assert page.saturated
    assert page.notices == ("ReliefWeb excluded 1 malformed reports.",)


@pytest.mark.parametrize("total", [43, 61])
async def test_short_reliefweb_page_advances_by_rows_received_including_invalid(total):
    row = {"fields": {"title": "Flood report", "url": "https://reliefweb.int/node/1"}}
    response = httpx.Response(
        200, json={"offset": 40, "totalCount": total, "data": [row, None]}
    )
    page = await reliefweb_page(lambda _: response, cursor="40")
    assert page.next_cursor == "42"
    assert len(page.articles) == 1
    assert page.notices


@pytest.mark.parametrize("offset", [0, True, "20"])
async def test_reliefweb_does_not_commit_a_different_page_as_the_requested_one(offset):
    response = httpx.Response(
        200, json={"offset": offset, "totalCount": 50, "data": [None]}
    )
    with pytest.raises(CollectionProviderError, match="offset"):
        await reliefweb_page(lambda _: response, cursor="20")


@pytest.mark.parametrize("total", [False, "45", -1, 40, None])
async def test_short_reliefweb_page_cannot_confirm_coverage_with_invalid_total(total):
    row = {"fields": {"title": "Flood report", "url": "https://reliefweb.int/node/1"}}
    response = httpx.Response(200, json={"totalCount": total, "data": [row]})
    page = await reliefweb_page(lambda _: response, cursor="40")
    assert len(page.articles) == 1 and page.next_cursor is None
    assert page.saturated and any("total" in note for note in page.notices)


async def test_reliefweb_empty_page_with_outstanding_rows_is_visible():
    response = httpx.Response(200, json={"totalCount": 13, "data": []})
    page = await reliefweb_page(lambda _: response)
    assert page.notices and page.next_cursor is None


@pytest.mark.parametrize(
    "date, expected",
    [
        ("2026-10-18", "eligible"),
        ("2026-10-18T00:00:00+07:00", "eligible"),
        ("2026-10-19T00:00:00+07:00", "uncertain_publication"),
    ],
)
async def test_reliefweb_retains_the_publishers_calendar_day(date, expected):
    from disaster_monitor.domain.discovery import ReportingInterval, assess_article

    fields = {
        "title": "Flood in Riverton",
        "url": "https://reliefweb.int/node/1",
        "body": "Floods struck Riverton. Two people died.",
        "date": {"original": date},
    }
    response = httpx.Response(200, json={"data": [{"fields": fields}]})
    page = await reliefweb_page(lambda _: response)
    (article,) = page.articles
    assert article.source.publication_precision == "day"
    interval = ReportingInterval.at_start(3, NOW)
    assert assess_article(article, interval).eligibility == expected


async def test_reliefweb_mixed_case_scheme_cannot_drop_other_reports():
    rows = [
        {"fields": {"title": "Flood", "url": f"{scheme}://reliefweb.int/node/{i}"}}
        for i, scheme in enumerate(("HTTPS", "https"))
    ]
    page = await reliefweb_page(lambda _: httpx.Response(200, json={"data": rows}))
    assert [r.source.canonical_url for r in page.articles] == [
        "https://reliefweb.int/node/0",
        "https://reliefweb.int/node/1",
    ]


async def test_gdelt_unexpected_overflow_is_reported_separately_from_invalid_rows():
    page = await gdelt_page(
        httpx.Response(
            200,
            json={
                "articles": [ARTICLE, {**ARTICLE, "url": "https://daily.example/extra"}]
            },
        ),
        window=timedelta(minutes=10),
        limit=1,
    )
    assert len(page.leads) == 1 and page.saturated
    assert any("limit" in notice for notice in page.notices)
    assert not any("invalid" in notice for notice in page.notices)


@pytest.mark.parametrize(
    "provider_type", [GdeltCollectionProvider, GoogleNewsCollectionProvider]
)
async def test_future_partition_defers_without_an_inverted_request(provider_type):
    start = datetime.now(UTC) + timedelta(hours=1)

    def respond(request):
        pytest.fail("future partition requested")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = provider_type(client=client, minimum_interval=0)
        part = CollectionPartition(
            provider.source_id, provider.queries[0], start, start + timedelta(days=1)
        )
        with pytest.raises(CollectionProviderError) as exc:
            await provider.fetch_page(part)
    assert exc.value.outcome == "work_deferred"
    assert 3500 < exc.value.retry_after_seconds < 3700


@pytest.mark.parametrize(
    "bad",
    [
        {"title": "\ud800"},
        {"body": "flood\x00report"},
        {"url": "https://reliefweb.int/node/\ud801"},
        {"source": [{"name": "\udc00"}]},
        {"primary_country": {"name": "\ud800"}},
        {"origin": "https://daily.example/\udfff"},
    ],
)
async def test_non_storable_report_does_not_drop_valid_reliefweb_siblings(bad):
    fields = {"title": "Flood", "url": "https://reliefweb.int/node/1"}
    rows = [{"fields": {**fields, **bad}}, {"fields": fields}]
    body = json.dumps({"data": rows, "totalCount": 3}).encode()
    page = await reliefweb_page(lambda _: httpx.Response(200, content=body))
    assert len(page.articles) == 1
    assert page.articles[0].source.title == "Flood"
    assert page.next_cursor == "2"
    assert page.saturated
    assert page.notices == ("ReliefWeb excluded 1 malformed reports.",)


async def test_reliefweb_oversized_page_resumes_at_first_unprocessed_slot():
    rows = [
        {"fields": {"title": "Flood", "url": f"https://reliefweb.int/node/{i}"}}
        for i in range(3)
    ]
    page = await reliefweb_page(
        lambda _: httpx.Response(200, json={"data": rows, "totalCount": 3}), limit=2
    )
    assert len(page.articles) == 2 and page.next_cursor == "2"
    assert any("limit" in note for note in page.notices)


@pytest.mark.parametrize("count", [1, True, "0", -1])
async def test_reliefweb_contradictory_page_count_cannot_confirm_an_empty_search(count):
    page = await reliefweb_page(
        lambda _: httpx.Response(
            200, json={"data": [], "count": count, "totalCount": 0}
        )
    )
    assert not page.articles and page.next_cursor is None
    assert page.saturated and any("count" in notice for notice in page.notices)


@pytest.mark.parametrize("count, gap", [(1, False), (True, True), (2, True)])
async def test_reliefweb_counts_raw_rows_and_continues_after_a_metadata_gap(count, gap):
    row = {"fields": {"title": "Flood", "url": "https://reliefweb.int/node/1"}}
    page = await reliefweb_page(
        lambda _: httpx.Response(
            200, json={"data": [row], "count": count, "totalCount": 3}
        )
    )
    assert len(page.articles) == 1 and page.next_cursor == "1"
    assert page.saturated is gap
