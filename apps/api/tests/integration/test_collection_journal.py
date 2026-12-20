"""Real SQLite behavior at the durable acquisition boundary."""

import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest

from disaster_monitor.domain.collection import CollectionPage, CollectionPartition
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
from disaster_monitor.infrastructure.operations.sqlite_collection_searches import (
    initialize_search_priorities,
)

NOW = datetime(2026, 10, 19, 12, tzinfo=UTC)


def partition(provider="news", query="flood"):
    return CollectionPartition(provider, query, NOW - timedelta(days=1), NOW)


def run():
    return DiscoveryRun(str(uuid4()), ReportingInterval.at_start(1, NOW))


def lead():
    return NewsFeedItem(
        "one",
        "Publisher",
        "Flood in Riverton",
        "https://publisher.example/one",
        None,
        None,
        NOW,
    )


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize(
    "title", ["Four killed in forest fire", "Staffing gaps during deadly flood"]
)
async def test_fatality_hints_get_retrieval_priority_without_dropping_routine_work(
    tmp_path,
    legacy,
    title,
):
    path = tmp_path / "jobs.sqlite"
    store = SQLiteCollectionJournal(path)
    await store.attach(run(), (partition(),), now=NOW, budget=10)
    search = await store.claim("search", "searcher", now=NOW)
    routine = lead()
    fatal = replace(
        routine,
        external_id="fatal",
        canonical_url="https://another.example/fatal",
        title=title,
    )
    await store.commit_page(search, CollectionPage(leads=(routine, fatal)), now=NOW)
    if legacy:
        with sqlite3.connect(path) as db:
            db.execute("DROP INDEX work_acquisition_order")
            db.execute("ALTER TABLE work DROP COLUMN priority")
        store = SQLiteCollectionJournal(path)
    first = await store.claim("retrieve", "reader", now=NOW)
    second = await store.claim("retrieve", "other-reader", now=NOW)
    assert first.lead == fatal
    assert second.lead == routine


async def test_two_search_priority_upgrades_can_open_the_same_legacy_journal(tmp_path):
    path = tmp_path / "legacy.sqlite"
    journal = SQLiteCollectionJournal(path)
    search = partition()
    await journal.attach(run(), (search,), now=NOW, budget=10)
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute("DROP INDEX work_acquisition_order")
        db.execute("ALTER TABLE work DROP COLUMN priority")
        db.execute("PRAGMA user_version=0")

    begin_upgrade = Barrier(2, timeout=5)

    class ConcurrentUpgradeConnection(sqlite3.Connection):
        def execute(self, sql, parameters=()):
            if sql == "BEGIN IMMEDIATE":
                begin_upgrade.wait()
            return super().execute(sql, parameters)

    def upgrade():
        with closing(
            sqlite3.connect(
                path, isolation_level=None, factory=ConcurrentUpgradeConnection
            )
        ) as db:
            db.row_factory = sqlite3.Row
            initialize_search_priorities(db)

    with ThreadPoolExecutor(max_workers=2) as executor:
        upgrades = [executor.submit(upgrade) for _ in range(2)]
        for result in upgrades:
            result.result(timeout=10)

    reopened = SQLiteCollectionJournal(path)
    claimed = await reopened.claim("search", "recovered", now=NOW)
    assert claimed is not None and claimed.partition.key == search.key


async def test_expired_shared_pass_needs_continue_without_losing_retrieval_budget(
    tmp_path,
):
    store = SQLiteCollectionJournal(tmp_path / "jobs.sqlite", pass_seconds=10)
    first, second = run(), run()
    await store.attach(first, (partition(),), now=NOW, budget=1)
    await store.attach(second, (partition(),), now=NOW, budget=1)
    search = await store.claim("search", "searcher", now=NOW)
    leads = tuple(
        replace(lead(), canonical_url=f"https://publisher{i}.example/flood")
        for i in range(5)
    )
    await store.commit_page(search, CollectionPage(leads=leads), now=NOW)
    deadline = NOW + timedelta(seconds=10)
    assert await store.claim("retrieve", "reader", now=deadline) is None
    assert await store.next_retry(now=deadline) is None

    await store.finish_pass(now=deadline)
    await store.continue_scan(second.scan_id, now=deadline, budget=1)
    claimed = [await store.claim("retrieve", str(i), now=deadline) for i in range(4)]
    assert tuple(work.lead for work in claimed) == leads[:4]
    assert await store.claim("retrieve", "over-budget", now=deadline) is None
    assert await store.next_retry(now=deadline) is None

    await store.finish_pass(now=deadline)
    await store.continue_scan(first.scan_id, now=deadline, budget=1)
    resumed = await store.claim("retrieve", "resumed", now=deadline)
    assert resumed.lead == leads[4]


async def test_page_and_cursor_survive_restart_with_shared_work_and_no_duplicates(
    tmp_path,
):
    path = tmp_path / "jobs.sqlite"
    store = SQLiteCollectionJournal(path)
    first, second = run(), run()
    await store.attach(first, (partition(),), now=NOW, budget=10)
    await store.attach(second, (partition(),), now=NOW, budget=10)
    claimed = await store.claim("search", "worker", now=NOW)
    assert claimed is not None
    page = CollectionPage(leads=(lead(),), next_cursor="20")
    assert await store.commit_page(claimed, page, now=NOW)
    assert not await store.commit_page(claimed, page, now=NOW)
    restarted = SQLiteCollectionJournal(path)
    next_job = await restarted.claim("search", "new-worker", now=NOW)
    assert next_job.partition.cursor == "20"
    assert await restarted.commit_page(next_job, CollectionPage(), now=NOW)
    for scan in (first, second):
        snapshot = await restarted.snapshot(scan.scan_id, now=NOW)
        assert len(snapshot.leads) == 1
        assert snapshot.progress.searches_completed == 1
        assert snapshot.progress.pages_acquired == 2
    assert await restarted.claim("search", "other", now=NOW) is None


async def test_expired_lease_fences_stale_writer_and_claims_are_exclusive(tmp_path):
    store = SQLiteCollectionJournal(tmp_path / "jobs.sqlite", lease_seconds=10)
    await store.attach(run(), (partition(),), now=NOW, budget=10)
    claims = await asyncio.gather(
        *(store.claim("search", str(i), now=NOW) for i in range(10))
    )
    old = next(c for c in claims if c)
    assert sum(c is not None for c in claims) == 1
    current = await store.claim(
        "search", "replacement", now=NOW + timedelta(seconds=11)
    )
    assert current is not None
    assert not await store.commit_page(
        old, CollectionPage(leads=(lead(),)), now=NOW + timedelta(seconds=11)
    )
    assert await store.commit_page(
        current, CollectionPage(), now=NOW + timedelta(seconds=11)
    )
    with sqlite3.connect(tmp_path / "jobs.sqlite") as db:
        assert db.execute(
            "SELECT outcome,finished FROM attempts WHERE token=?", (old.token,)
        ).fetchone() == ("lease_expired", NOW.timestamp() + 10)


async def test_provider_cooldown_survives_continue_and_restart_without_blocking_others(
    tmp_path,
):
    path = tmp_path / "jobs.sqlite"
    store = SQLiteCollectionJournal(path)
    scan = run()
    await store.attach(
        scan, (partition("blocked"), partition("healthy")), now=NOW, budget=10
    )
    blocked = await store.claim("search", "a", now=NOW)
    retry = NOW + timedelta(hours=1)
    await store.fail(
        blocked, outcome="rate_limited", detail="HTTP 429", now=NOW, retry_at=retry
    )
    healthy = await store.claim("search", "b", now=NOW)
    assert healthy.partition.provider == "healthy"
    await store.commit_page(healthy, CollectionPage(), now=NOW)
    await store.finish_pass(now=NOW)
    restarted = SQLiteCollectionJournal(path)
    await restarted.continue_scan(scan.scan_id, now=NOW, budget=10)
    assert await restarted.claim("search", "c", now=NOW) is None
    assert (await restarted.snapshot(scan.scan_id, now=NOW)).progress.retry_at == retry
    assert await restarted.claim("search", "c", now=retry) is None
    await restarted.finish_pass(now=retry)
    await restarted.continue_scan(scan.scan_id, now=retry, budget=10)
    assert await restarted.claim("search", "c", now=retry) is not None


async def test_budget_defers_cursor_instead_of_losing_pending_work(tmp_path):
    store = SQLiteCollectionJournal(tmp_path / "jobs.sqlite")
    scan = run()
    await store.attach(scan, (partition(),), now=NOW, budget=1)
    work = await store.claim("search", "a", now=NOW)
    await store.commit_page(work, CollectionPage(next_cursor="next"), now=NOW)
    assert await store.claim("search", "b", now=NOW) is None
    await store.finish_pass(now=NOW)
    assert (await store.snapshot(scan.scan_id, now=NOW)).progress.searches_pending == 1
    await store.continue_scan(scan.scan_id, now=NOW, budget=1)
    assert (await store.claim("search", "b", now=NOW)).partition.cursor == "next"


async def test_failed_page_is_not_acknowledged_and_refusal_is_distinct_from_empty(
    tmp_path,
):
    store = SQLiteCollectionJournal(tmp_path / "jobs.sqlite")
    scan = run()
    await store.attach(
        scan, (partition("refused"), partition("empty")), now=NOW, budget=10
    )
    work = await store.claim("search", "a", now=NOW)
    await store.fail(work, outcome="access_refused", detail="HTTP 403", now=NOW)
    work = await store.claim("search", "b", now=NOW)
    await store.commit_page(work, CollectionPage(), now=NOW)
    progress = (await store.snapshot(scan.scan_id, now=NOW)).progress
    assert progress.searches_completed == 1
    assert progress.searches_refused == 1
    assert progress.pages_acquired == 1


def capture():
    return DiscoveryArticle(
        SourceReference(
            "publisher",
            "Publisher",
            "Flood",
            lead().canonical_url,
            NOW,
            None,
            NOW,
        ),
        "Two people died in the flood.",
    )


async def test_invalid_page_rolls_back_evidence_and_continuation(tmp_path):
    path = tmp_path / "jobs.sqlite"
    store = SQLiteCollectionJournal(path)
    scan = run()
    await store.attach(scan, (partition(),), now=NOW, budget=10)
    work = await store.claim("search", "a", now=NOW)
    report = capture()
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TRIGGER fail_evidence BEFORE INSERT ON evidence "
            "BEGIN SELECT RAISE(ABORT,'controlled write failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="controlled write failure"):
        await store.commit_page(
            work,
            CollectionPage(leads=(lead(),), articles=(report,), next_cursor="next"),
            now=NOW,
        )
    snapshot = await store.snapshot(scan.scan_id, now=NOW)
    assert not snapshot.leads and not snapshot.articles
    assert snapshot.progress.pages_acquired == 0
    later = NOW + timedelta(seconds=91)
    resumed = await store.claim("search", "restart", now=later)
    assert resumed.partition.cursor == ""


async def test_historical_file_scan_links_and_evidence_remain_readable(tmp_path):
    from disaster_monitor.infrastructure.operations.file_discovery_store import (
        FileDiscoveryStore,
    )

    legacy = FileDiscoveryStore(tmp_path / "historical")
    historical = run()
    await legacy.save(historical)
    store = SQLiteCollectionJournal(tmp_path / "jobs.sqlite", legacy=legacy)
    assert await store.read(historical.scan_id) == historical
    assert historical in await store.recent()
    assert (tmp_path / "historical" / f"{historical.scan_id}.json").exists()


async def test_capacity_preserves_unacknowledged_page_for_a_later_configured_limit(
    tmp_path,
):
    from dataclasses import replace

    path = tmp_path / "jobs.sqlite"
    store = SQLiteCollectionJournal(path, maximum_leads=1)
    scan = run()
    await store.attach(scan, (partition(),), now=NOW, budget=10)
    work = await store.claim("search", "a", now=NOW)
    page = CollectionPage(
        leads=(lead(), replace(lead(), canonical_url="https://publisher.example/two")),
        next_cursor="next",
    )
    assert not await store.commit_page(work, page, now=NOW)
    snapshot = await store.snapshot(scan.scan_id, now=NOW)
    assert snapshot.progress.can_continue
    assert snapshot.progress.pages_acquired == 0
    assert not snapshot.leads
    await store.finish_pass(now=NOW)
    configured = SQLiteCollectionJournal(path, maximum_leads=10)
    await configured.continue_scan(scan.scan_id, now=NOW, budget=10)
    resumed = await configured.claim("search", "b", now=NOW)
    assert resumed.partition.cursor == ""
    assert await configured.commit_page(resumed, page, now=NOW)


@pytest.mark.parametrize("text, readable", [("Flood report", 1), (" \n\n", 0)])
async def test_duplicate_captures_only_need_one_evidence_slot_and_preserve_work_links(
    tmp_path, text, readable
):
    path = tmp_path / "jobs.sqlite"
    store = SQLiteCollectionJournal(path, maximum_leads=1)
    scan = run()
    await store.attach(
        scan, (partition("first"), partition("second")), now=NOW, budget=10
    )
    report = replace(capture(), text=text)
    first = await store.claim("search", "one", now=NOW)
    assert await store.commit_page(
        first, CollectionPage(articles=(report, report)), now=NOW
    )
    second = await store.claim("search", "two", now=NOW)
    assert await store.commit_page(
        second, CollectionPage(articles=(report,), leads=(lead(),)), now=NOW
    )
    retrieval = await store.claim("retrieve", "reader", now=NOW)
    assert await store.commit_article(retrieval, report, now=NOW)
    snapshot = await store.snapshot(scan.scan_id, now=NOW)
    assert snapshot.articles == (report,)
    assert snapshot.progress.articles_retrieved == readable
    assert snapshot.progress.pages_acquired == 2
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM work_evidence").fetchone()[0] == 3


@pytest.mark.parametrize("changed", [True, False])
async def test_retrieval_at_capacity_accepts_only_exact_recaptures(tmp_path, changed):
    store = SQLiteCollectionJournal(tmp_path / "jobs.sqlite", maximum_leads=1)
    scan = run()
    await store.attach(scan, (partition(),), now=NOW, budget=10)
    work = await store.claim("search", "index", now=NOW)
    report = capture()
    assert await store.commit_page(
        work, CollectionPage(articles=(report,), leads=(lead(),)), now=NOW
    )
    retrieval = await store.claim("retrieve", "reader", now=NOW)
    incoming = replace(report, text="Revised report") if changed else report
    assert await store.commit_article(retrieval, incoming, now=NOW) is (not changed)
    snapshot = await store.snapshot(scan.scan_id, now=NOW)
    assert snapshot.articles == (report,)
    assert snapshot.progress.can_continue is changed


@pytest.mark.parametrize("capacity", [False, True])
async def test_search_retry_budget_starts_fresh_after_page_or_capacity_reset(
    tmp_path, capacity
):
    store = SQLiteCollectionJournal(tmp_path / "jobs.sqlite")
    scan = run()
    await store.attach(scan, (partition(),), now=NOW, budget=10)
    work = await store.claim("search", "index", now=NOW)
    later = NOW + timedelta(seconds=1)
    await store.fail(
        work, outcome="policy_deferred", detail="Wait", now=NOW, retry_at=later
    )
    work = await store.claim("search", "index", now=later)
    assert work.policy_deferrals == 1
    if capacity:
        await store.fail(work, outcome="capacity_exhausted", detail="Full", now=later)
        await store.finish_pass(now=later)
        await store.continue_scan(scan.scan_id, now=later, budget=10)
    else:
        await store.commit_page(work, CollectionPage(next_cursor="2"), now=later)
    next_work = await store.claim("search", "index", now=later)
    assert next_work.attempts == 1 and next_work.policy_deferrals == 0


async def test_cursor_cycle_across_restarts_keeps_last_evidence_and_stops(tmp_path):
    path = tmp_path / "jobs.sqlite"
    store = SQLiteCollectionJournal(path)
    scan = run()
    await store.attach(scan, (partition(),), now=NOW, budget=10)
    for cursor in ("first", "second"):
        work = await store.claim("search", "index", now=NOW)
        await store.commit_page(work, CollectionPage(next_cursor=cursor), now=NOW)
    reopened = SQLiteCollectionJournal(path)
    work = await reopened.claim("search", "index", now=NOW)
    report = capture()
    assert await reopened.commit_page(
        work, CollectionPage(next_cursor="first", articles=(report,)), now=NOW
    )
    assert await reopened.claim("search", "repeat", now=NOW) is None
    await reopened.finish_pass(now=NOW)
    view = await reopened.snapshot(scan.scan_id, now=NOW)
    assert view.articles == (report,)
    assert view.progress.searches_saturated == 1
    assert view.progress.state == "partial" and not view.progress.can_continue
    assert any("cursor" in notice for notice in view.progress.notices)


async def test_work_deferral_does_not_cool_down_other_queries(tmp_path):
    store = SQLiteCollectionJournal(tmp_path / "jobs.sqlite")
    await store.attach(
        run(), (partition(), partition(query="fire")), now=NOW, budget=10
    )
    first = await store.claim("search", "worker", now=NOW)
    later = NOW + timedelta(seconds=30)
    await store.fail(
        first, outcome="work_deferred", detail="not yet due", now=NOW, retry_at=later
    )
    sibling = await store.claim("search", "worker", now=NOW)
    assert sibling and sibling.partition != first.partition
    resumed = await store.claim("search", "worker", now=later)
    assert resumed.partition == first.partition and resumed.policy_deferrals == 1


@pytest.mark.parametrize(
    "damage", ["capture", "link", "page", "missing_page", "missing_attempt_and_page"]
)
async def test_damaged_journal_evidence_preserves_usable_reports_and_discloses_gap(
    tmp_path, damage
):
    path = tmp_path / "jobs.sqlite"
    journal = SQLiteCollectionJournal(path)
    scan = run()
    await journal.attach(scan, (partition(),), now=NOW, budget=1)
    search = await journal.claim("search", "worker", now=NOW)
    first = capture()
    second = replace(first, text="Additional report.")
    await journal.commit_page(search, CollectionPage(articles=(first, second)), now=NOW)
    await journal.finish_pass(now=NOW)
    with sqlite3.connect(path) as db:
        if damage == "page":
            db.execute("UPDATE pages SET page=?", (b'{"articles":[null]}',))
        elif damage.endswith("page"):
            if damage == "missing_attempt_and_page":
                db.execute("DELETE FROM attempts")
            db.execute("DELETE FROM pages")
        elif damage == "capture":
            db.execute(
                "UPDATE evidence SET article=? WHERE json_extract(article, '$.text')=?",
                (b"{}", second.text),
            )
        else:
            db.execute(
                "DELETE FROM evidence WHERE json_extract(article, '$.text')=?",
                (second.text,),
            )
    saved = await journal.snapshot(scan.scan_id, now=NOW)
    assert first in saved.articles
    assert len(saved.articles) == (2 if damage.endswith("page") else 1)
    assert saved.progress.searches_completed == int(not damage.endswith("page"))
    assert saved.progress.state == "partial"
    assert any("unreadable" in notice for notice in saved.progress.notices)


@pytest.mark.parametrize("damage", ["bad_payload", "wrong_id"])
async def test_one_bad_projection_does_not_hide_other_scans_or_return_wrong_run(
    tmp_path, damage
):
    path = tmp_path / "jobs.sqlite"
    journal = SQLiteCollectionJournal(path)
    first, second = run(), run()
    await journal.save(first)
    await journal.save(second)
    with sqlite3.connect(path) as db:
        content = (
            b"DMRUN-ZLIB-1:invalid"
            if damage == "bad_payload"
            else db.execute(
                "SELECT run FROM scans WHERE id=?", (first.scan_id,)
            ).fetchone()[0]
        )
        db.execute("UPDATE scans SET run=? WHERE id=?", (content, second.scan_id))
    assert await journal.recent() == (first,)
    with pytest.raises(ValueError):
        await journal.read(second.scan_id)
    with pytest.raises(ValueError):
        await journal.continue_scan(second.scan_id, now=NOW, budget=1)


@pytest.mark.parametrize("kind", ["search", "retrieve"])
@pytest.mark.parametrize("payload", [b"{}", b"{"])
@pytest.mark.parametrize("upgrade", [False, True])
async def test_unreadable_pending_work_does_not_block_siblings_or_spend_budget(
    tmp_path, kind, payload, upgrade
):
    path = tmp_path / "jobs.sqlite"
    journal = SQLiteCollectionJournal(path)
    scan = run()
    roots = (
        (partition(), partition(query="storm")) if kind == "search" else (partition(),)
    )
    await journal.attach(scan, roots, now=NOW, budget=1)
    if kind == "retrieve":
        search = await journal.claim("search", "worker", now=NOW)
        other = replace(
            lead(), external_id="other", canonical_url="https://other.example/two"
        )
        await journal.commit_page(
            search, CollectionPage(leads=(lead(), other)), now=NOW
        )
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE work SET payload=? WHERE id=("
            "SELECT id FROM work WHERE kind=? ORDER BY sequence LIMIT 1)",
            (payload, kind),
        )
        if upgrade:
            db.execute("PRAGMA user_version=0")
    if upgrade:
        journal = SQLiteCollectionJournal(path)
        await journal.continue_scan(scan.scan_id, now=NOW, budget=1, partitions=roots)
    await journal.snapshot(scan.scan_id, now=NOW)
    assert await journal.claim(kind, "worker", now=NOW)
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT state, attempts FROM work WHERE payload=?", (payload,)
        ).fetchone() == ("failed", 0)


async def test_full_lead_budget_defers_attached_report_without_refetching_parent(
    tmp_path,
):
    path = tmp_path / "journal.sqlite"
    store = SQLiteCollectionJournal(path, maximum_leads=1)
    scan = run()
    await store.attach(scan, (partition(),), now=NOW, budget=5)
    search = await store.claim("search", "index", now=NOW)
    await store.commit_page(search, CollectionPage(leads=(lead(),)), now=NOW)
    parent = await store.claim("retrieve", "publisher", now=NOW)
    pdf = replace(
        lead(),
        canonical_url="https://publisher.example/full.pdf",
        referring_document_url=lead().canonical_url,
    )
    article = replace(capture(), document_leads=(pdf,))
    assert await store.commit_article(parent, article, now=NOW)
    await store.finish_pass(now=NOW)
    for _ in range(2):
        paused = await store.snapshot(scan.scan_id, now=NOW)
        assert paused.articles == (article,)
        assert paused.progress.state == "partial" and paused.progress.can_continue
        assert paused.progress.articles_pending == 1
        assert any("capacity" in message for message in paused.progress.notices)
        await store.continue_scan(scan.scan_id, now=NOW, budget=5)
        assert await store.claim("retrieve", "no-room", now=NOW) is None
        await store.finish_pass(now=NOW)

    reopened = SQLiteCollectionJournal(path, maximum_leads=2)
    await reopened.continue_scan(scan.scan_id, now=NOW, budget=5)
    child = await reopened.claim("retrieve", "reader", now=NOW)
    assert child and child.lead == pdf
    report = replace(
        capture(), source=replace(capture().source, canonical_url=pdf.canonical_url)
    )
    assert await reopened.commit_article(child, report, now=NOW)
    await reopened.finish_pass(now=NOW)
    saved = await reopened.snapshot(scan.scan_id, now=NOW)
    assert saved.progress.state == "finished" and not saved.progress.notices
    assert set(saved.articles) == {article, report}
    assert sum(count for _, count in saved.progress.provider_requests) == 3


async def test_misfiled_search_payload_is_not_charged_or_fetched(tmp_path):
    path = tmp_path / "jobs.sqlite"
    journal = SQLiteCollectionJournal(path)
    scan = run()
    first, second = partition(), partition(query="storm")
    await journal.attach(scan, (first, second), now=NOW, budget=1)
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE work SET payload=(SELECT payload FROM work WHERE id=?) WHERE id=?",
            (second.key, first.key),
        )
    # A second subscriber cannot adopt a damaged cursor or rewrite its sibling.
    await journal.attach(run(), (first,), now=NOW, budget=1)
    work = await journal.claim("search", "worker", now=NOW)
    assert work.partition.key == second.key
    assert work.work_id == second.key
    saved = await journal.snapshot(scan.scan_id, now=NOW)
    assert saved.progress.searches_refused == 1
    assert saved.progress.provider_requests == (("news", 1),)


async def test_final_expired_lease_releases_ownership_without_another_attempt(tmp_path):
    path = tmp_path / "jobs.sqlite"
    store = SQLiteCollectionJournal(path, lease_seconds=1)
    await store.attach(run(), (partition(),), now=NOW, budget=10)
    for second in range(4):
        claim = await store.claim(
            "search", "worker", now=NOW + timedelta(seconds=second)
        )
        assert claim.attempts == second + 1
    assert await store.claim("search", "worker", now=NOW + timedelta(seconds=4)) is None
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT outcome,token,lease_until FROM work").fetchone() == (
            "attempts_exhausted",
            None,
            None,
        )
        assert db.execute("SELECT count(finished) FROM attempts").fetchone() == (4,)


@pytest.mark.parametrize(
    "damage",
    [
        "DELETE FROM work",
        "UPDATE work SET kind='invalid'",
        "UPDATE work SET state='invalid'",
    ],
)
async def test_damaged_work_cannot_hide_behind_a_completed_sibling(tmp_path, damage):
    path = tmp_path / "jobs.sqlite"
    store = SQLiteCollectionJournal(path)
    scan = run()
    await store.attach(scan, (partition(), partition("other")), now=NOW, budget=2)
    for _ in range(2):
        work = await store.claim("search", "worker", now=NOW)
        await store.commit_page(work, CollectionPage(), now=NOW)
    await store.finish_pass(now=NOW)
    with sqlite3.connect(path) as db:
        db.execute(damage + " WHERE provider='other'")
    progress = (await store.snapshot(scan.scan_id, now=NOW)).progress
    assert progress.searches_completed == 1
    assert progress.state == "partial"
    assert any("unreadable" in notice for notice in progress.notices)
