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
from disaster_monitor.domain.disaster_types import Disaster
from disaster_monitor.domain.news import IncidentCandidateStatus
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
        impact_terms = (
            request.url.params["query"].rsplit("(", 1)[1].rstrip(")").split(" OR ")
        )
        assert {"killed", "kills", "died", "drown", "drowned", "displaced"} <= set(
            impact_terms
        )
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


@pytest.mark.parametrize(
    "status,rows",
    [
        (206, []),
        (200, [None, {"title": "Flood"}]),
        (
            200,
            [
                {
                    "title": "Flood",
                    "url": "https://daily.example/old",
                    "seendate": "20260908T120000Z",
                }
            ],
        ),
    ],
)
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


async def test_scheduled_flood_headlines_require_observed_impact():
    observed = (
        "El barranc del Poio es desborda i inunda carreteres a Paiporta",
        "El riu Magre s’ha desbordat a Algemesí",
        "Es desborda el barranc del Poio a Paiporta",
        "S'ha desbordat el riu Magre a Algemesí",
        "Carreteres inundades a l’Horta Sud després de les pluges",
        "Nước sông Hồng tràn bờ, nhiều tuyến đường ở Hà Nội ngập sâu",
        "Nhiều tuyến đường ở Huế bị ngập sâu sau mưa lớn",
        "Nhiều tuyến đường bị ngập ở Đà Nẵng",
        "El desbordament del riu Xúquer deixa diverses carreteres inundades",
        "Sông Bồ tràn bờ ở Huế",
        "Nhiều tuyến đường ở Quảng Ngãi chìm trong biển nước",
        "Mưa lớn gây ngập hàng loạt tuyến đường ở Quảng Ngãi",
        "Nhiều tuyến đường tại Quảng Ngãi ngập nặng sau mưa",
        "Nước sông dâng cao gây ngập nhiều tuyến đường ở Quảng Trị",
        "Sông Cầu tràn bờ, không có thiệt hại về người",
        "Carreteres inundades a Gandia sense víctimes",
        "Major flood destroys homes in Riverton",
        "Three people died in floods near Lakeside",
        "Two children drowned in flash floods near Hilltown",
        "Flooding across Quảng Ngãi destroys 300 homes",
        "Floods in New Delhi displace more than 500 families",
        "1,000 people displaced by floods near Lakeside",
    )
    controls = (
        "Avís per risc de desbordament del barranc del Poio",
        "Previsió de carreteres inundades a l’Horta Sud",
        "Alerta: el riu Magre es pot desbordar",
        "Cảnh báo nước sông Hồng tràn bờ, nhiều tuyến đường ngập sâu",
        "Dự báo nhiều tuyến đường ở Huế có thể bị ngập sâu",
        "Major flood warning in Riverton",
        "Flooding across Quảng Ngãi could destroy 300 homes",
        "Floods in New Delhi may displace more than 500 families",
        "If 1,000 people displaced by floods near Lakeside need help",
        "No one died in floods near Hilltown",
        "La Generalitat demana a la població que es quede a casa",
        "Không có tuyến đường nào bị ngập sâu ở Huế",
        "No hi ha carreteres inundades a València",
        "El riu Magre no s’ha desbordat",
        "Si el riu Magre es desborda, què fer?",
        "Què fer si es desborda el barranc del Poio?",
        "El riu Magre es desborda cada any",
        "El riu Magre es desborda l’any passat",
        "No es desborda el barranc del Poio",
        "Es desborda el teatre de València",
        "Preveuen carreteres inundades si continua plovent",
        "Simulació de carreteres inundades a Alzira",
        "Simulació de carreteres inundades i dos morts a Alzira",
        "Avís per risc de carreteres inundades i dos morts",
        "El riu Magre no s’ha desbordat ni ha causat morts",
        "Nguy cơ nhiều tuyến đường bị ngập ở Đà Nẵng",
        "Nhiều tuyến đường hết ngập sâu sau mưa",
        "Nhiều tuyến đường ở Phước Giang, Quảng Ngãi dễ bị ngập sâu",
        "Nhiều tuyến đường tại Phước Giang, Quảng Ngãi từng bị ngập sâu",
        "Nhiều tuyến đường ở Phước Giang, Quảng Ngãi bị ngập sâu mỗi năm",
        "Nhiều tuyến đường ở Phước Giang, Quảng Ngãi không bị ngập sâu",
        "Nước sông Hồng chưa tràn bờ",
        "Nước sông Hồng chưa từng tràn bờ",
        "Nhiều tuyến đường không còn bị ngập",
        "Nước sông Trà Khúc sắp tràn bờ ở Quảng Ngãi",
        "Quảng Ngãi lo ngại nhiều tuyến đường bị ngập sâu",
        "Quảng Ngãi chưa ghi nhận tuyến đường nào bị ngập",
        "Quảng Ngãi không ghi nhận tuyến đường bị ngập",
        "Nhiều tuyến đường tại Quảng Ngãi có thể ngập nặng",
        "Sông Trà Khúc tràn bờ năm ngoái",
        "Risc que es desborda el barranc del Poio",
        "Người dân được khuyến cáo ở nhà",
    )
    rows = [
        {
            "title": title,
            "url": f"https://daily.example/{i}",
            "seendate": "20260909T114500Z",
        }
        for i, title in enumerate(observed + controls)
    ]
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, json={"articles": rows})
    )
    queue = InMemoryOperationalRepository()
    async with httpx.AsyncClient(transport=transport) as client:
        feed = GdeltDocNewsFeed(client=client)
        service = NewsCandidateIngestion(feed, queue, clock=lambda: NOW)
        worker = IncidentWatchWorker(
            queue, None, news_refreshers={feed.source_id: service}, clock=lambda: NOW
        )
        await NewsFeedScheduler(queue, (feed.source_id,)).enqueue_due(now=NOW)
        job = await worker.run_once("news")
        assert queue.jobs[job.job_id].status.value == "succeeded"
    assert len(queue.news_observations) == len(rows)
    indexed = NOW - timedelta(minutes=15)
    candidates = await queue.latest_incident_candidates(since=indexed)
    sources = [source for c in candidates for source in c.sources]
    assert sorted(s.title for s in sources) == sorted(observed)
    for source in sources:
        assert source.published_at is None and source.publication_precision == "unknown"
    for candidate in candidates:
        assert candidate.disaster is Disaster.FLOOD
        assert candidate.status is IncidentCandidateStatus.PROVISIONAL_NEWS_DETECTED
        assert candidate.news_break_at == indexed
        assert candidate.first_observed_at == NOW
