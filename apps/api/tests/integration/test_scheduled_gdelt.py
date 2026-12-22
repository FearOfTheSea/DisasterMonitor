"""Synthetic GDELT responses through the durable news-job boundary."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from disaster_monitor.application.ingestion.news_candidates import (
    NewsCandidateIngestion,
)
from disaster_monitor.application.ingestion.news_jobs import NewsFeedScheduler
from disaster_monitor.application.ingestion.provider_freshness import (
    ProviderFreshnessService,
)
from disaster_monitor.application.ingestion.watch_jobs import IncidentWatchWorker
from disaster_monitor.domain.news import IncidentCandidateStatus
from disaster_monitor.infrastructure.news.feeds import GdeltDocNewsFeed
from disaster_monitor.infrastructure.operations.memory_repository import (
    InMemoryOperationalRepository,
)

START = datetime(2026, 9, 9, 8, tzinfo=UTC)
HOUR = timedelta(hours=1)


def lead(minute):
    return {
        "url": f"https://daily.example/{minute}",
        "title": f"Floods displace 300 families in Region {minute}",
        "seendate": (START + timedelta(minutes=minute)).strftime("%Y%m%dT%H%M%SZ"),
    }


class Replay:
    def __init__(self):
        self.now = START
        self.repo = InMemoryOperationalRepository()
        self.calls = []
        self.defer_on = None
        self.rows = [lead(10), lead(55)]
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.respond))

    def respond(self, request):
        params = request.url.params
        start, end = params["startdatetime"], params["enddatetime"]
        self.calls.append((start, end))
        if self.defer_on == len(self.calls):
            return httpx.Response(429, headers={"Retry-After": "120"})
        rows = [
            row
            for row in self.rows
            if not row or start <= row["seendate"].replace("T", "")[:-1] <= end
        ]
        return httpx.Response(200, json={"articles": rows[: int(params["maxrecords"])]})

    async def poll(self, scheduled, executed, *, limit=100):
        self.now = executed
        feed = GdeltDocNewsFeed(
            client=self.client, maximum_records=limit, minimum_interval=0
        )
        service = NewsCandidateIngestion(feed, self.repo, clock=lambda: self.now)
        self.worker = IncidentWatchWorker(
            self.repo,
            None,
            news_refreshers={feed.source_id: service},
            clock=lambda: self.now,
        )
        await NewsFeedScheduler(self.repo, (feed.source_id,)).enqueue_due(now=scheduled)
        job = await self.worker.run_once("news")
        return self.repo.jobs[job.job_id]


@pytest.fixture
async def replay():
    replay = Replay()
    async with replay.client:
        yield replay


@pytest.mark.parametrize("outage", [False, True])
async def test_late_execution_and_missing_schedule_buckets(replay, outage):
    now = START + HOUR
    if outage:
        await replay.poll(START, START)
    job = await replay.poll(now if outage else START + NewsFeedScheduler.interval, now)
    assert job.status.value == "succeeded"
    candidates = await replay.repo.latest_incident_candidates(since=START)
    assert {c.news_break_at for c in candidates} == {
        START + timedelta(minutes=m) for m in (10, 55)
    }
    for c in candidates:
        assert c.first_observed_at == c.candidate_created_at == now
        assert c.sources[0].published_at is None
        assert c.status is IncidentCandidateStatus.PROVISIONAL_NEWS_DETECTED


@pytest.mark.parametrize("invalid", [False, True])
async def test_raw_cap_keeps_evidence_and_discloses_residual_gap(replay, invalid):
    now = START + HOUR
    replay.rows = [lead(55), None if invalid else lead(56)]
    job = await replay.poll(now, now, limit=2)
    assert len(replay.repo.news_observations) == (1 if invalid else 2)
    assert job.last_error_code == "news_coverage_incomplete"
    assert "08:45" in job.diagnostic
    assert len(replay.calls) == 3
    replay.rows = []
    now += NewsFeedScheduler.interval
    assert (await replay.poll(now, now)).status.value == "succeeded"
    (status,) = await ProviderFreshnessService(
        replay.repo, expectations={"gdelt-news": HOUR}, clock=lambda: now
    ).list()
    assert status.truncated and status.consecutive_failures == 0


async def test_split_recovers_a_lead_hidden_by_the_raw_limit(replay):
    now = START + HOUR
    replay.rows = [lead(59), lead(50), lead(40), lead(36)]
    job = await replay.poll(now, now, limit=3)
    assert job.status.value == "succeeded"
    assert len(replay.repo.news_observations) == 4


async def test_budget_exposes_unscanned_time_after_long_outage(replay):
    await replay.poll(START, START)
    now = START + 3 * HOUR
    replay.rows = [lead(10), lead(170)]
    job = await replay.poll(now, now)
    assert job.last_error_code == "news_coverage_incomplete"
    assert "08:00" in job.diagnostic and "09:00" in job.diagnostic
    assert len(replay.calls) == 5
    (observed,) = replay.repo.news_observations.values()
    assert observed.item.indexed_at == now - timedelta(minutes=10)


async def test_retry_keeps_original_bucket_and_evidence_after_partial_poll(
    replay, monkeypatch
):
    monkeypatch.setattr(
        "disaster_monitor.infrastructure.disaster.http_backoff.monotonic",
        lambda: replay.now.timestamp(),
    )
    now = START + HOUR
    replay.defer_on = 2
    job = await replay.poll(START + NewsFeedScheduler.interval, now)
    assert job.scheduled_for == now + timedelta(minutes=2)
    (recent,) = replay.repo.news_observations.values()
    assert recent.observed_at == now
    replay.now = job.scheduled_for
    retried = await replay.worker.run_once("news")
    assert replay.repo.jobs[retried.job_id].status.value == "succeeded"
    assert {o.observed_at for o in replay.repo.news_observations.values()} == {
        now,
        replay.now,
    }
