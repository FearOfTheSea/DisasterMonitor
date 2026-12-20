import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from disaster_monitor.infrastructure.disaster.errors import DisasterProviderError
from disaster_monitor.infrastructure.news.feeds import (
    GdeltDocNewsFeed,
)

NOW = datetime(2026, 9, 9, 12, tzinfo=UTC)


async def test_gdelt_feed_keeps_indexing_distinct_from_unknown_publication() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["mode"] == "artlist"
        assert request.url.params["startdatetime"] == "20260909113000"
        return httpx.Response(
            200,
            json={
                "articles": [
                    {
                        "url": "https://www.reuters.com/world/test-fire",
                        "title": "Major wildfire forces evacuations near Test Region",
                        "seendate": "20260909T114500Z",
                        "domain": "reuters.com",
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        feed = GdeltDocNewsFeed(client=client)
        items = await feed.fetch_since(since=NOW - timedelta(minutes=30), now=NOW)

    assert len(items) == 1
    assert items[0].publisher == "reuters.com"
    assert items[0].published_at is None
    assert items[0].indexed_at == datetime(2026, 9, 9, 11, 45, tzinfo=UTC)


async def test_news_feed_rejects_oversized_responses() -> None:
    response = httpx.Response(200, stream=httpx.ByteStream(b'{"articles": []}'))
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: response)
    ) as client:
        feed = GdeltDocNewsFeed(client=client, maximum_response_bytes=4)
        with pytest.raises(ValueError, match="response exceeded"):
            await feed.fetch_since(since=NOW - timedelta(minutes=30), now=NOW)


@pytest.mark.parametrize("status,headers", [(429, {"Retry-After": "120"}), (503, {})])
async def test_gdelt_failure_defers_followup_network_requests(status, headers):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(status, headers=headers)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        feed = GdeltDocNewsFeed(client=client)
        for _ in range(2):
            with pytest.raises((httpx.HTTPStatusError, DisasterProviderError)):
                await feed.fetch_since(since=NOW - timedelta(minutes=30), now=NOW)
        assert len(calls) == 1


@pytest.mark.parametrize("payload", [{}, [], {"articles": None}, {"articles": "bad"}])
async def test_missing_article_list_is_a_failure(payload):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
    ) as client:
        with pytest.raises(ValueError, match="article list"):
            await GdeltDocNewsFeed(client=client).fetch_since(since=NOW, now=NOW)


@pytest.mark.parametrize("field", ["url", "url_mobile", "domain", "title"])
async def test_invalid_storage_text_does_not_poison_other_gdelt_rows(field):
    valid = {
        "url": "https://daily.example/flood",
        "title": "Flood",
        "seendate": "20260909T114500Z",
    }
    rows = [
        {**valid, field: "https://daily.example/" + bad} for bad in ("\ud800", "\x00")
    ]
    rows.extend((valid, {**valid, "url": "https://daily.example/excess"}))

    def respond(request):
        return httpx.Response(200, content=json.dumps({"articles": rows}).encode())

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        feed = GdeltDocNewsFeed(client=client, maximum_records=3)
        items = await feed.fetch_since(since=NOW - timedelta(minutes=30), now=NOW)
    assert [item.canonical_url for item in items] == [valid["url"]]


async def test_scheduled_gdelt_rejects_stale_and_future_index_rows():
    times = ("112959", "113000", "120000", "120001")
    rows = [
        {
            "url": f"https://daily.example/{clock}",
            "title": "Major flood forces evacuations in Riverton",
            "seendate": f"20260909T{clock}Z",
        }
        for clock in times
    ]
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, json={"articles": rows})
    )
    async with httpx.AsyncClient(transport=transport) as client:
        feed = GdeltDocNewsFeed(client=client)
        items = await feed.fetch_since(since=NOW - timedelta(minutes=30), now=NOW)
    assert [item.indexed_at for item in items] == [NOW - timedelta(minutes=30), NOW]
