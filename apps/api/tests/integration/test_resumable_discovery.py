"""Controlled end-to-end collection, with real persistence and fake provider ports."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import pytest

from disaster_monitor.application.incidents.collection_planning import plan_collection
from disaster_monitor.application.incidents.resumable_discovery import (
    ResumableDiscovery,
)
from disaster_monitor.domain.collection import CollectionPage, CollectionProviderError
from disaster_monitor.domain.discovery import (
    DiscoveryArticle,
    DiscoveryRun,
    ReportingInterval,
)
from disaster_monitor.domain.evidence_types import SourceReference
from disaster_monitor.domain.news import NewsFeedItem
from disaster_monitor.infrastructure.operations.sqlite_collection import (
    SQLiteCollectionJournal,
)
from disaster_monitor.presentation.http.discovery_routes import scan_response

NOW = datetime(2026, 10, 19, 12, tzinfo=UTC)


def article(url="https://publisher.example/flood", at=NOW):
    return DiscoveryArticle(
        SourceReference(
            "controlled", "Publisher", "Flood in Riverton", url, at, None, NOW
        ),
        "Floods struck Riverton on October 18, 2026. Officials "
        "said two people died in the flood.",
    )


class Provider:
    source_id = "controlled"
    supports_alternates = False
    supports_time_filter = True
    queries = ("flood",)

    def __init__(self):
        self.calls = []

    async def fetch_page(self, partition):
        self.calls.append(partition)
        return CollectionPage(articles=(article(),))


class Reader:
    async def retrieve(self, lead):
        return article(lead.canonical_url)


@pytest.mark.parametrize("newest_first", [False, True])
async def test_repeated_captures_keep_latest_reporting_and_other_sources(
    tmp_path, newest_first
):
    older = article()
    latest = replace(
        older,
        source=replace(
            older.source,
            retrieved_at=NOW + timedelta(seconds=1),
            updated_at=NOW,
        ),
        text="Floods struck Riverton on October 18, 2026. Officials said "
        "three people died in the flood.",
    )
    other = article("https://another.example/flood")
    captures = (latest, other, older) if newest_first else (older, other, latest)

    class Repeated(Provider):
        async def fetch_page(self, partition):
            return CollectionPage(articles=captures)

    service = ResumableDiscovery(
        (Repeated(),),
        Reader(),
        SQLiteCollectionJournal(tmp_path / "jobs.sqlite"),
        clock=lambda: NOW,
    )
    try:
        run = await service.start(1)
        await service.wait(run.scan_id)
        result = await service.get(run.scan_id)
        reports = [r.article for r in result.reports]
        assert len(reports) == 3
        assert older in reports and latest in reports and other in reports
        assert reports.index(latest) < reports.index(older)
        values = {
            claim.fact.value.casefold()
            for event in result.events
            for report in event.reports
            for claim in report.mention.claims
            if claim.fact.category == "fatalities"
        }
        assert {"two", "three"} <= values
        assert result.collection.articles_retrieved == 3
    finally:
        await service.aclose()


async def test_unexpected_worker_failure_pauses_scan_and_keeps_same_work_resumable(
    tmp_path,
):
    class InterruptedJournal(SQLiteCollectionJournal):
        interrupted = False

        async def claim(self, kind, worker, *, now, provider=None):
            if kind == "search" and not self.interrupted:
                self.interrupted = True
                raise RuntimeError("Controlled journal interruption")
            return await super().claim(kind, worker, now=now, provider=provider)

    store = InterruptedJournal(tmp_path / "jobs.sqlite")
    provider = Provider()
    service = ResumableDiscovery((provider,), Reader(), store, clock=lambda: NOW)
    run = await service.start(1)
    try:
        with pytest.raises(RuntimeError, match="Controlled journal interruption"):
            await service.wait(run.scan_id)
        paused = await service.get(run.scan_id)
        assert paused.status == "incomplete"
        assert paused.collection.state == "partial"
        assert paused.collection.can_continue
        assert paused.collection.searches_pending == 1
        assert not await store.active_scans()
        assert not provider.calls

        continued = await service.continue_collection(run.scan_id)
        assert continued.interval == run.interval
        await service.wait(run.scan_id)
        finished = await service.get(run.scan_id)
        assert finished.status == "completed"
        assert len(finished.reports) == len(provider.calls) == 1
    finally:
        await service.aclose()


@pytest.mark.parametrize("operation", ["page", "article"])
async def test_journal_write_failure_keeps_acquired_work_pending(tmp_path, operation):
    searching_next_page = asyncio.Event()
    search_cancelled = asyncio.Event()

    class FailingJournal(SQLiteCollectionJournal):
        interrupted = False

        async def commit_page(self, work, page, *, now):
            if operation == "page" and not self.interrupted:
                self.interrupted = True
                raise OSError("Fixture journal write failed")
            return await super().commit_page(work, page, now=now)

        async def commit_article(self, work, report, *, now, alternates=()):
            if operation == "article" and not self.interrupted:
                await searching_next_page.wait()
                self.interrupted = True
                raise OSError("Fixture journal write failed")
            return await super().commit_article(
                work, report, now=now, alternates=alternates
            )

    class LeadProvider(Provider):
        async def fetch_page(self, partition):
            if partition.cursor:
                searching_next_page.set()
                if not journal.interrupted:
                    try:
                        await asyncio.Event().wait()
                    finally:
                        search_cancelled.set()
                return CollectionPage()
            return CollectionPage(
                leads=(
                    NewsFeedItem(
                        "one",
                        "Publisher",
                        "Flood in Riverton",
                        "https://publisher.example/flood",
                        None,
                        None,
                        NOW,
                    ),
                ),
                next_cursor="next" if operation == "article" else None,
            )

    now = NOW
    journal = FailingJournal(tmp_path / "jobs.sqlite", lease_seconds=10)
    service = ResumableDiscovery(
        (LeadProvider(),), Reader(), journal, clock=lambda: now, pass_seconds=1
    )
    try:
        run = await service.start(1)
        with pytest.raises(OSError, match="Fixture journal write failed"):
            await asyncio.wait_for(service.wait(run.scan_id), timeout=3)
        paused = await service.get(run.scan_id)
        assert paused.status == "incomplete"
        assert paused.collection.can_continue
        assert paused.collection.searches_refused == 0
        assert paused.collection.articles_unavailable == 0
        assert paused.collection.searches_pending == 1
        assert paused.collection.articles_pending == (operation == "article")
        assert search_cancelled.is_set() == (operation == "article")
        assert paused.collection.retry_at is None
        assert any("internal error" in issue for issue in paused.issues)
        assert not await journal.active_scans()

        now += timedelta(seconds=11)
        await service.continue_collection(run.scan_id)
        await asyncio.wait_for(service.wait(run.scan_id), timeout=3)
        finished = await service.get(run.scan_id)
        assert finished.status == "completed"
        assert len(finished.reports) == 1
    finally:
        await service.aclose()


async def test_progress_projection_failure_stops_a_blocked_provider(tmp_path):
    provider_started = asyncio.Event()
    provider_cancelled = asyncio.Event()

    class SlowProvider(Provider):
        async def fetch_page(self, partition):
            provider_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                provider_cancelled.set()

    class FailingJournal(SQLiteCollectionJournal):
        interrupted = False

        async def snapshot(self, scan_id, *, now):
            if not self.interrupted:
                self.interrupted = True
                await provider_started.wait()
                raise OSError("Fixture projection read failed")
            return await super().snapshot(scan_id, now=now)

    journal = FailingJournal(tmp_path / "jobs.sqlite")
    service = ResumableDiscovery(
        (SlowProvider(),), Reader(), journal, clock=lambda: NOW
    )
    try:
        run = await service.start(1)
        with pytest.raises(OSError, match="Fixture projection read failed"):
            await asyncio.wait_for(service.wait(run.scan_id), timeout=2)
        assert provider_cancelled.is_set()
        paused = await service.get(run.scan_id)
        assert paused.status == "incomplete"
        assert paused.collection.can_continue
        assert paused.collection.searches_pending == 1
    finally:
        await service.aclose()


async def test_compatible_users_share_acquisition_but_keep_each_exact_interval(
    tmp_path,
):
    now = [NOW]
    provider = Provider()
    store = SQLiteCollectionJournal(tmp_path / "jobs.sqlite")
    service = ResumableDiscovery((provider,), Reader(), store, clock=lambda: now[0])
    first = await service.start(1)
    now[0] += timedelta(microseconds=1)
    second = await service.start(1)
    assert first.scan_id != second.scan_id
    assert first.interval.end != second.interval.end
    await service.wait(first.scan_id)
    assert len(provider.calls) == 1
    assert (await service.get(first.scan_id)).reports[0].eligibility == "eligible"
    assert (await service.get(second.scan_id)).interval == second.interval
    await service.aclose()


async def test_slow_article_does_not_block_subsequent_lead_pages(tmp_path):
    gate = asyncio.Event()
    second_page = asyncio.Event()

    class Paged(Provider):
        async def fetch_page(self, partition):
            if partition.cursor:
                second_page.set()
                return CollectionPage()
            return CollectionPage(
                leads=(
                    NewsFeedItem(
                        "one",
                        "Publisher",
                        "Flood in Riverton",
                        "https://publisher.example/blocked",
                        None,
                        None,
                        NOW,
                    ),
                ),
                next_cursor="next",
            )

    class SlowReader:
        async def retrieve(self, lead):
            await gate.wait()
            return article(lead.canonical_url)

    service = ResumableDiscovery(
        (Paged(),),
        SlowReader(),
        SQLiteCollectionJournal(tmp_path / "jobs.sqlite"),
        clock=lambda: NOW,
    )
    run = await service.start(1)
    await asyncio.wait_for(second_page.wait(), 2)
    gate.set()
    await service.wait(run.scan_id)
    assert (await service.get(run.scan_id)).collection.pages_acquired == 2
    await service.aclose()


async def test_publisher_workers_use_four_distinct_hosts_with_one_shared_budget(
    tmp_path,
):
    urls = (
        "https://first.example/one",
        "https://first.example/two",
        "https://second.example/one",
        "https://third.example/one",
        "https://fourth.example/one",
        "https://fifth.example/one",
    )
    release = asyncio.Event()
    four_started = asyncio.Event()
    started_hosts = []

    class LeadProvider(Provider):
        async def fetch_page(self, partition):
            return CollectionPage(
                leads=tuple(
                    NewsFeedItem(
                        url, "Publisher", "Flood in Riverton", url, None, None, NOW
                    )
                    for url in urls
                )
            )

    class WaitingReader:
        async def retrieve(self, lead):
            started_hosts.append(urlsplit(lead.canonical_url).hostname)
            if len(started_hosts) == 4:
                four_started.set()
            await release.wait()
            return article(lead.canonical_url)

    service = ResumableDiscovery(
        (LeadProvider(),),
        WaitingReader(),
        SQLiteCollectionJournal(tmp_path / "jobs.sqlite"),
        clock=lambda: NOW,
        page_budget=1,
    )
    try:
        run = await service.start(1)
        await asyncio.wait_for(four_started.wait(), 2)
        assert len(set(started_hosts)) == 4
        release.set()
        await service.wait(run.scan_id)
        assert len(started_hosts) == 4
        result = await service.get(run.scan_id)
        assert result.collection.articles_retrieved == 4
        assert result.collection.can_continue
    finally:
        release.set()
        await service.aclose()


async def test_provider_retries_when_cooldown_expires_during_other_search(tmp_path):
    now = [NOW]
    slow_started = asyncio.Event()
    slow_release = asyncio.Event()
    cooldown_observed = asyncio.Event()
    resumed = asyncio.Event()

    class CoolingProvider(Provider):
        async def fetch_page(self, partition):
            resumed.set()
            return CollectionPage()

    class SlowProvider(Provider):
        source_id = "slow"

        async def fetch_page(self, partition):
            slow_started.set()
            await slow_release.wait()
            return CollectionPage()

    class ObservedJournal(SQLiteCollectionJournal):
        async def claim(self, kind, worker, *, now, provider=None):
            work = await super().claim(kind, worker, now=now, provider=provider)
            if provider == Provider.source_id and work is None and now == NOW:
                cooldown_observed.set()
            return work

    journal = ObservedJournal(tmp_path / "jobs.sqlite")
    providers = (CoolingProvider(), SlowProvider())
    scan = DiscoveryRun("scan", ReportingInterval.at_start(1, NOW))
    await journal.attach(
        scan,
        plan_collection(scan.interval, providers, observed_at=NOW),
        now=NOW,
        budget=2,
    )
    previous = await journal.claim(
        "search", "seed", now=NOW, provider=Provider.source_id
    )
    assert previous is not None
    retry = NOW + timedelta(milliseconds=50)
    assert await journal.fail(
        previous, outcome="rate_limited", detail="HTTP 429", now=NOW, retry_at=retry
    )
    service = ResumableDiscovery(
        providers, Reader(), journal, clock=lambda: now[0], page_budget=2
    )
    try:
        await service.recover()
        await asyncio.wait_for(slow_started.wait(), 2)
        await asyncio.wait_for(cooldown_observed.wait(), 2)
        assert not resumed.is_set()
        now[0] = retry
        await asyncio.wait_for(resumed.wait(), 2)
        assert not slow_release.is_set()
        slow_release.set()
        await service.wait(scan.scan_id)
    finally:
        await service.aclose()


async def test_budget_continue_and_restart_resume_same_cursor(tmp_path):
    class Paged(Provider):
        async def fetch_page(self, partition):
            self.calls.append(partition.cursor)
            return CollectionPage(
                articles=(article(),),
                next_cursor="next" if not partition.cursor else None,
            )

    path = tmp_path / "jobs.sqlite"
    provider = Paged()
    service = ResumableDiscovery(
        (provider,),
        Reader(),
        SQLiteCollectionJournal(path),
        clock=lambda: NOW,
        page_budget=1,
    )
    run = await service.start(1)
    await service.wait(run.scan_id)
    first = await service.get(run.scan_id)
    assert first.status == "incomplete"
    assert first.collection.can_continue
    await service.aclose()
    restarted = ResumableDiscovery(
        (provider,),
        Reader(),
        SQLiteCollectionJournal(path),
        clock=lambda: NOW,
        page_budget=1,
    )
    continued = await restarted.continue_collection(run.scan_id)
    assert continued.interval == run.interval
    await restarted.wait(run.scan_id)
    assert provider.calls == ["", "next"]
    assert (await restarted.get(run.scan_id)).status == "completed"
    await restarted.aclose()


async def test_unknown_publication_is_article_uncertainty_not_collection_failure(
    tmp_path,
):
    class Undated(Provider):
        async def fetch_page(self, partition):
            known = article()
            return CollectionPage(
                articles=(
                    replace(known, source=replace(known.source, published_at=None)),
                )
            )

    service = ResumableDiscovery(
        (Undated(),),
        Reader(),
        SQLiteCollectionJournal(tmp_path / "jobs.sqlite"),
        clock=lambda: NOW,
    )
    run = await service.start(1)
    await service.wait(run.scan_id)
    result = await service.get(run.scan_id)
    assert result.status == "completed"
    assert result.collection.state == "finished"
    assert result.reports[0].eligibility == "unknown_publication"
    assert any("1 report lacks a publication date" in issue for issue in result.issues)
    assert not result.events
    await service.aclose()


@pytest.mark.parametrize("delay", [None, 1800, float("inf"), 1e100])
async def test_provider_refusal_keeps_healthy_reports_visible(tmp_path, delay):
    class Refused(Provider):
        source_id = "refused"
        queries = ("flood", "storm")

        async def fetch_page(self, partition):
            raise CollectionProviderError("access_refused", "HTTP 403", delay)

    service = ResumableDiscovery(
        (Refused(), Provider()),
        Reader(),
        SQLiteCollectionJournal(tmp_path / "jobs.sqlite"),
        clock=lambda: NOW,
    )
    run = await service.start(1)
    await service.wait(run.scan_id)
    result = await service.get(run.scan_id)
    assert result.reports and result.events
    cooldown = delay == 1800
    assert result.collection.searches_refused == (1 if cooldown else 2)
    assert result.collection.searches_pending == int(cooldown)
    assert result.collection.retry_at == (
        NOW + timedelta(seconds=1800) if cooldown else None
    )
    assert result.status == "incomplete"
    await service.aclose()


async def test_startup_resumes_interrupted_article_without_repeating_saved_search(
    tmp_path,
):
    now = [NOW]
    reading = asyncio.Event()

    class Leads(Provider):
        async def fetch_page(self, partition):
            self.calls.append(partition)
            return CollectionPage(
                leads=(
                    NewsFeedItem(
                        "one",
                        "Publisher",
                        "Flood in Riverton",
                        "https://publisher.example/flood",
                        None,
                        None,
                        NOW,
                    ),
                )
            )

    class Interrupted:
        async def retrieve(self, lead):
            reading.set()
            await asyncio.Event().wait()

    path = tmp_path / "jobs.sqlite"
    provider = Leads()
    service = ResumableDiscovery(
        (provider,), Interrupted(), SQLiteCollectionJournal(path), clock=lambda: now[0]
    )
    run = await service.start(1)
    await asyncio.wait_for(reading.wait(), 2)
    await service.aclose()
    now[0] += timedelta(seconds=91)
    restarted = ResumableDiscovery(
        (provider,), Reader(), SQLiteCollectionJournal(path), clock=lambda: now[0]
    )
    await restarted.recover()
    await restarted.wait(run.scan_id)
    result = await restarted.get(run.scan_id)
    assert len(provider.calls) == 1
    assert result.collection.pages_acquired == 1
    assert result.collection.articles_retrieved == 1
    assert result.status == "completed"
    await restarted.aclose()


async def test_blocked_article_keeps_bounded_searches_and_actual_report_attribution(
    tmp_path,
):
    class Alternatives(Provider):
        supports_alternates = True

        async def fetch_page(self, partition):
            self.calls.append(partition)
            url = (
                "https://alternative.example/flood"
                if partition.alternate_for
                else "https://blocked.example/flood"
            )
            return CollectionPage(
                leads=(
                    NewsFeedItem(
                        url,
                        "Alternative" if partition.alternate_for else "Blocked",
                        "Flood in Riverton",
                        url,
                        None,
                        None,
                        NOW,
                    ),
                )
            )

    class Accessible:
        async def retrieve(self, lead):
            if "blocked.example" in lead.canonical_url:
                raise ValueError("Publisher access refused")
            report = article(lead.canonical_url)
            return replace(
                report, source=replace(report.source, publisher=lead.publisher)
            )

    provider = Alternatives()
    service = ResumableDiscovery(
        (provider,),
        Accessible(),
        SQLiteCollectionJournal(tmp_path / "jobs.sqlite"),
        clock=lambda: NOW,
    )
    run = await service.start(1)
    await service.wait(run.scan_id)
    result = await service.get(run.scan_id)
    assert len(provider.calls) == 3
    alternatives = provider.calls[1:]
    assert len({part.query for part in alternatives}) == 2
    assert all(
        part.alternate_for == "https://blocked.example/flood" for part in alternatives
    )
    assert result.reports[0].article.source.publisher == "Alternative"
    assert result.collection.articles_unavailable == 1
    assert result.collection.leads_acquired == 2
    assert result.status == "completed"
    snapshot = scan_response(result).snapshot
    flood = next(c for c in snapshot.coverage if c.disaster.value == "flood")
    assert flood.incident_count == 1
    assert flood.state == "degraded"
    assert flood.scan_complete and not flood.truncated
    await service.aclose()


@pytest.mark.parametrize("next_cursor", ["", "page-2", "   "])
async def test_nonadvancing_cursor_keeps_evidence_and_stops_early(
    tmp_path, next_cursor
):
    class Stuck(Provider):
        async def fetch_page(self, partition):
            self.calls.append(partition)
            if not partition.cursor:
                return CollectionPage(next_cursor="page-2")
            return CollectionPage(articles=(article(),), next_cursor=next_cursor)

    provider = Stuck()
    service = ResumableDiscovery(
        (provider,),
        Reader(),
        SQLiteCollectionJournal(tmp_path / "jobs.sqlite"),
        clock=lambda: NOW,
        page_budget=4,
    )
    try:
        run = await service.start(1)
        await service.wait(run.scan_id)
        result = await service.get(run.scan_id)
        assert len(provider.calls) == 2
        assert len(result.reports) == 1
        assert result.truncated and result.status == "incomplete"
        assert not result.collection.can_continue
        assert any("cursor" in issue.lower() for issue in result.issues)
    finally:
        await service.aclose()


async def test_earlier_saturated_pages_stay_visible_after_resuming_a_search(tmp_path):
    class Partial(Provider):
        async def fetch_page(self, partition):
            if partition.cursor == "end":
                return CollectionPage(articles=(article(),))
            return CollectionPage(
                saturated=True, next_cursor="end" if partition.cursor else "middle"
            )

    path = tmp_path / "jobs.sqlite"
    scan_id = None
    for attempt in range(3):
        service = ResumableDiscovery(
            (Partial(),),
            Reader(),
            SQLiteCollectionJournal(path),
            clock=lambda: NOW,
            page_budget=1,
        )
        try:
            run = (
                await service.start(1)
                if scan_id is None
                else await service.continue_collection(scan_id)
            )
            scan_id = run.scan_id
            await service.wait(scan_id)
            result = await service.get(run.scan_id)
            assert result.collection.pages_acquired == attempt + 1
        finally:
            await service.aclose()
    assert result.status == "incomplete" and result.truncated
    assert result.collection.searches_saturated == 1
    assert result.collection.searches_completed == 0
    assert not result.collection.can_continue
    assert len(result.reports) == 1


@pytest.mark.parametrize("configured", [False, True])
async def test_missing_searches_or_total_publisher_failure_cannot_claim_completion(
    tmp_path, configured
):
    class Index(Provider):
        async def fetch_page(self, partition):
            return CollectionPage(
                leads=(
                    NewsFeedItem(
                        "one",
                        "Daily",
                        "Flood",
                        "https://blocked.example/news",
                        None,
                        None,
                    ),
                )
            )

    class Blocked:
        async def retrieve(self, lead):
            raise ValueError("Publication unavailable")

    service = ResumableDiscovery(
        (Index(),) if configured else (),
        Blocked(),
        SQLiteCollectionJournal(tmp_path / "jobs.sqlite"),
        clock=lambda: NOW,
    )
    try:
        run = await service.start(1)
        await service.wait(run.scan_id)
        result = await service.get(run.scan_id)
        assert result.status == "incomplete"
        assert result.collection.state == "partial"
        assert result.collection.articles_unavailable == int(configured)
        assert result.issues and not result.collection.can_continue
    finally:
        await service.aclose()


@pytest.mark.parametrize("stage", ["search", "retrieve"])
@pytest.mark.parametrize("pass_expires", [True, False])
async def test_timeouts_release_stalled_work_for_continuation(
    tmp_path, stage, pass_expires
):
    blocked = True
    cancelled = asyncio.Event()

    async def stall():
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    class Index(Provider):
        async def fetch_page(self, partition):
            if blocked and stage == "search":
                await stall()
            return CollectionPage(
                leads=(
                    NewsFeedItem(
                        "one",
                        "Publisher",
                        "Flood",
                        "https://publisher.example/story",
                        None,
                        None,
                        NOW,
                    ),
                )
            )

    class Publisher(Reader):
        async def retrieve(self, lead):
            if blocked and stage == "retrieve":
                await stall()
            return await super().retrieve(lead)

    now = NOW
    service = ResumableDiscovery(
        (Index(),),
        Publisher(),
        SQLiteCollectionJournal(tmp_path / "jobs.sqlite"),
        clock=lambda: now,
        pass_seconds=0.3 if pass_expires else 2,
        search_timeout=2 if pass_expires else 0.05,
        article_timeout=2 if pass_expires else 0.05,
    )
    try:
        run = await service.start(1)
        await asyncio.wait_for(service.wait(run.scan_id), timeout=1.5)
        paused = await service.get(run.scan_id)
        assert cancelled.is_set() and paused.collection.can_continue
        assert (
            paused.collection.articles_unavailable
            == paused.collection.searches_refused
            == 0
        )
        blocked = False
        if pass_expires:
            now += timedelta(seconds=1)
        else:
            assert paused.collection.retry_at >= NOW + timedelta(seconds=30)
            now = paused.collection.retry_at
        await service.continue_collection(run.scan_id)
        await asyncio.wait_for(service.wait(run.scan_id), timeout=1.5)
        finished = await service.get(run.scan_id)
        assert finished.status == "completed" and len(finished.reports) == 1
    finally:
        await service.aclose()


async def test_restart_without_previous_search_provider_preserves_work_without_polling(
    tmp_path,
):
    journal = SQLiteCollectionJournal(tmp_path / "jobs.sqlite")
    run = DiscoveryRun("prior", ReportingInterval.at_start(1, NOW))
    provider = Provider()
    roots = plan_collection(run.interval, (provider,), observed_at=NOW)
    await journal.attach(run, roots, now=NOW, budget=10)
    offline = ResumableDiscovery((), Reader(), journal, clock=lambda: NOW)
    try:
        await offline.recover()
        await asyncio.wait_for(offline.wait(run.scan_id), timeout=1)
        paused = await offline.get(run.scan_id)
        assert paused.status == "incomplete" and paused.collection.can_continue
        assert paused.collection.searches_pending == len(roots)
        assert not paused.collection.provider_requests
    finally:
        await offline.aclose()
    restored = ResumableDiscovery((provider,), Reader(), journal, clock=lambda: NOW)
    try:
        await restored.continue_collection(run.scan_id)
        await restored.wait(run.scan_id)
        assert (await restored.get(run.scan_id)).status == "completed"
        assert len(provider.calls) == len(roots)
    finally:
        await restored.aclose()


@pytest.mark.parametrize("budget", [2, 3])
async def test_scan_attached_during_final_queue_check_gets_collected(tmp_path, budget):
    checked, release = asyncio.Event(), asyncio.Event()

    class Journal(SQLiteCollectionJournal):
        async def next_retry(self, **kwargs):
            retry = await super().next_retry(**kwargs)
            if (
                retry is None
                and "available_search_providers" in kwargs
                and not checked.is_set()
            ):
                checked.set()
                await release.wait()
            return retry

    provider = Provider()
    journal = Journal(tmp_path / "jobs.sqlite")
    service = ResumableDiscovery(
        (provider,), Reader(), journal, clock=lambda: NOW, page_budget=budget
    )
    try:
        first = await service.start(1)
        await asyncio.wait_for(checked.wait(), 3)
        later = await service.start(14)
        release.set()
        await service.wait(later.scan_id)
        assert (await service.get(first.scan_id)).status == "completed"
        saved = await service.get(later.scan_id)
        assert saved.status == ("completed" if budget == 3 else "incomplete")
        assert saved.collection.searches_pending == 3 - budget
        assert len(provider.calls) == budget
    finally:
        release.set()
        await service.aclose()
