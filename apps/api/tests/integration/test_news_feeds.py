import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from disaster_monitor.application.ingestion.news_candidates import (
    NewsCandidateIngestion,
)
from disaster_monitor.application.ingestion.news_jobs import NewsFeedScheduler
from disaster_monitor.application.ingestion.watch_jobs import IncidentWatchWorker
from disaster_monitor.application.ports.news import NewsFeedDeferred
from disaster_monitor.infrastructure.news.feeds import (
    GdeltDocNewsFeed,
)
from disaster_monitor.infrastructure.operations.memory_repository import (
    InMemoryOperationalRepository,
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
            with pytest.raises(NewsFeedDeferred):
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


@pytest.mark.parametrize("status,rows", [(206, []), (200, [None, {"title": "Flood"}])])
async def test_unusable_gdelt_batch_cannot_report_an_empty_success(status, rows):
    transport = httpx.MockTransport(
        lambda _: httpx.Response(status, json={"articles": rows})
    )
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(ValueError, match="GDELT"):
            await GdeltDocNewsFeed(client=client).fetch_since(since=NOW, now=NOW)


@pytest.mark.parametrize(
    "status,retry", [(429, "120"), (503, "Wed, 09 Sep 2026 12:02:00 GMT")]
)
async def test_gdelt_worker_does_not_spend_attempts_during_backoff(
    status, retry, monkeypatch
):
    monkeypatch.setattr(
        "disaster_monitor.infrastructure.disaster.http_backoff.monotonic",
        lambda: now.timestamp(),
    )
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(status, headers={"Retry-After": retry})
        return httpx.Response(200, json={"articles": []})

    now = NOW
    queue = InMemoryOperationalRepository()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        feed = GdeltDocNewsFeed(client=client)
        service = NewsCandidateIngestion(feed, queue, clock=lambda: now)
        worker = IncidentWatchWorker(
            queue, None, news_refreshers={feed.source_id: service}, clock=lambda: now
        )
        await NewsFeedScheduler(queue, (feed.source_id,)).enqueue_due(now=now)
        job = await worker.run_once("news")
        assert queue.jobs[job.job_id].scheduled_for == now + timedelta(seconds=120)
        now += timedelta(seconds=119)
        assert await worker.run_once("news") is None
        assert len(calls) == 1
        now += timedelta(seconds=1)
        assert await worker.run_once("news")
        assert queue.jobs[job.job_id].status.value == "succeeded"
        assert len(calls) == 2
