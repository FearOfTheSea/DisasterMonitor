"""Local WAL journal: short fenced transactions, atomic pages and continuations."""

import asyncio
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from threading import Lock

from disaster_monitor.application.ports.discovery import (
    DiscoveryCapacityError,
    DiscoveryStore,
)
from disaster_monitor.domain.collection import (
    ClaimedCollectionWork,
    CollectionPage,
    CollectionPartition,
    CollectionSnapshot,
    FailureOutcome,
    WorkKind,
    search_continuation_priority,
)
from disaster_monitor.domain.discovery import (
    DiscoveryArticle,
    DiscoveryRun,
)
from disaster_monitor.infrastructure.operations.collection_run_payloads import (
    DiscoveryRunPayloads,
)
from disaster_monitor.infrastructure.operations.sqlite_collection_capacity import (
    CollectionLeadBudget,
    CollectionStorageBudget,
    is_storage_full,
)
from disaster_monitor.infrastructure.operations.sqlite_collection_citations import (
    register_citation_page,
)
from disaster_monitor.infrastructure.operations.sqlite_collection_claims import (
    ACTIVE_COLLECTION_SCANS as _ACTIVE_SCANS,
)
from disaster_monitor.infrastructure.operations.sqlite_collection_claims import (
    claim_collection_work,
)
from disaster_monitor.infrastructure.operations.sqlite_collection_leads import (
    index_retrieval_lead,
    link_publisher_documents,
    resume_document_links,
)
from disaster_monitor.infrastructure.operations.sqlite_collection_links import (
    attach_collection_descendants,
    link_collection_work,
)
from disaster_monitor.infrastructure.operations.sqlite_collection_records import (
    COLLECTION_PAGE,
    DISCOVERY_ARTICLE,
    SEARCH_PARTITION,
)
from disaster_monitor.infrastructure.operations.sqlite_collection_schema import (
    initialize_collection_schema,
)
from disaster_monitor.infrastructure.operations.sqlite_collection_searches import (
    enqueue_search_partition,
)
from disaster_monitor.infrastructure.operations.sqlite_collection_views import (
    SQLiteCollectionViews,
)
from disaster_monitor.infrastructure.operations.sqlite_request_schedule import (
    CollectionRequestSchedule,
    request_scope,
    retained_publisher_refusals,
)
from disaster_monitor.infrastructure.operations.thread_io import settled_io


class SQLiteCollectionJournal:
    def __init__(
        self,
        path: Path,
        *,
        legacy: DiscoveryStore | None = None,
        lease_seconds: float = 90,
        maximum_leads: int = 20_000,
        maximum_bytes: int = 512 * 1024 * 1024,
        pass_seconds: float = 180,
        bulk_index_providers: frozenset[str] = frozenset(),
        reserved_targeted_leads: int = 0,
        maximum_metadata_requests: int | None = None,
    ) -> None:
        if maximum_metadata_requests is not None and (
            isinstance(maximum_metadata_requests, bool)
            or not isinstance(maximum_metadata_requests, int)
            or maximum_metadata_requests < 1
        ):
            raise ValueError("Metadata request limit must be positive.")
        self._maximum_metadata_requests = maximum_metadata_requests
        self._path = path
        self._legacy = legacy
        self._lease_seconds = lease_seconds
        self._lead_budget = CollectionLeadBudget(
            maximum_leads, bulk_index_providers, reserved_targeted_leads
        )
        self._storage = CollectionStorageBudget(path, maximum_bytes)
        self._pass_seconds = pass_seconds
        self._run_payloads = DiscoveryRunPayloads()
        self._write_lock = Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            self._reuse_retained = initialize_collection_schema(db, self._run_payloads)
            self._retained_refusals = retained_publisher_refusals(db)
        self._views = SQLiteCollectionViews(self._run_payloads, self._retained_refusals)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self._path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            self._storage.configure(db)
            yield db
        finally:
            db.close()

    @contextmanager
    def _transaction(self, *, control: bool = False) -> Iterator[sqlite3.Connection]:
        # Workers and projection share this adapter. Queue its writes before
        # opening connections instead of spending SQLite's external busy timeout
        # competing with another transaction already admitted by this instance.
        with self._write_lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                if not control:
                    self._storage.check_admission(db)
                yield db
                if not control:
                    self._storage.check_admission(db)
                db.commit()
            except sqlite3.Error as error:
                db.rollback()
                if is_storage_full(error):
                    raise DiscoveryCapacityError() from error
                raise
            except BaseException:
                db.rollback()
                raise

    async def save(self, run: DiscoveryRun) -> None:
        await settled_io(self._save, run)

    def _save(self, run: DiscoveryRun) -> None:
        payload = self._run_payloads.encode(run)
        with self._transaction() as db:
            db.execute(
                "INSERT INTO scans(id,run) VALUES (?,?) ON CONFLICT(id) "
                "DO UPDATE SET run=excluded.run,projection_pending="
                "CASE WHEN ? THEN 0 ELSE scans.projection_pending END",
                (run.scan_id, payload, run.status != "running"),
            )

    async def read(self, scan_id: str) -> DiscoveryRun | None:
        run = await asyncio.to_thread(self._read, scan_id)
        return run or (await self._legacy.read(scan_id) if self._legacy else None)

    def _read(self, scan_id: str) -> DiscoveryRun | None:
        with self._connect() as db:
            return self._views.read(db, scan_id)

    async def recent(self) -> tuple[DiscoveryRun, ...]:
        runs = await asyncio.to_thread(self._recent)
        legacy = await self._legacy.recent() if self._legacy else ()
        combined = {run.scan_id: run for run in (*legacy, *runs)}
        return tuple(
            sorted(combined.values(), key=lambda r: r.interval.end, reverse=True)
        )

    def _recent(self) -> tuple[DiscoveryRun, ...]:
        with self._connect() as db:
            return self._views.recent(db)

    def _pass(self, db: sqlite3.Connection, now: datetime, budget: int) -> int:
        row = db.execute(
            "SELECT id FROM passes WHERE active=1 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row:
            return int(row[0])
        cursor = db.execute(
            "INSERT INTO passes(active,budget,started) VALUES(1,?,?)",
            (budget, now.timestamp()),
        )
        assert cursor.lastrowid is not None
        return cursor.lastrowid

    def _add_work(self, db: sqlite3.Connection, partition: CollectionPartition) -> None:
        enqueue_search_partition(db, partition)

    def _attach_descendants(self, db: sqlite3.Connection, scan: str, key: str) -> None:
        attach_collection_descendants(db, scan, key)

    async def attach(
        self,
        run: DiscoveryRun,
        partitions: tuple[CollectionPartition, ...],
        *,
        now: datetime,
        budget: int,
    ) -> None:
        await settled_io(self._attach, run, partitions, now, budget)

    def _attach(
        self,
        run: DiscoveryRun,
        partitions: tuple[CollectionPartition, ...],
        now: datetime,
        budget: int,
    ) -> None:
        with self._transaction() as db:
            pass_id = self._pass(db, now, budget)
            db.execute(
                "INSERT INTO scans(id,run,pass_id) VALUES(?,?,?)",
                (run.scan_id, self._run_payloads.encode(run), pass_id),
            )
            for partition in partitions:
                self._add_work(db, partition)
                self._attach_descendants(db, run.scan_id, partition.key)

    async def continue_scan(
        self,
        scan_id: str,
        *,
        now: datetime,
        budget: int,
        partitions: tuple[CollectionPartition, ...] = (),
    ) -> None:
        await settled_io(self._continue, scan_id, now, budget, partitions)

    def _continue(
        self,
        scan_id: str,
        now: datetime,
        budget: int,
        partitions: tuple[CollectionPartition, ...],
    ) -> None:
        with self._transaction() as db:
            row = db.execute("SELECT run FROM scans WHERE id=?", (scan_id,)).fetchone()
            if not row:
                raise LookupError(
                    "Historical scan has no resumable page journal. Start a new scan."
                )
            run = self._run_payloads.decode_scan(scan_id, row[0])
            if run.reprocessed_from:
                raise ValueError(
                    "Continue the original collection, not a reprocessed result."
                )
            pass_id = self._pass(db, now, budget)
            db.execute("DELETE FROM scan_capacity WHERE scan=?", (scan_id,))
            db.execute(
                "UPDATE work SET state='pending',attempts=0,policy_deferrals=0 "
                "WHERE state='capacity' "
                "AND id IN (SELECT work FROM scan_work WHERE scan=?)",
                (scan_id,),
            )
            db.execute(
                "UPDATE scans SET pass_id=?,run=? WHERE id=?",
                (
                    pass_id,
                    self._run_payloads.encode(
                        replace(run, status="running", finished_at=None)
                    ),
                    scan_id,
                ),
            )
            for partition in partitions:
                self._add_work(db, partition)
                self._attach_descendants(db, scan_id, partition.key)

            resume_document_links(db, scan_id, self._lead_budget)

    async def claim(
        self, kind: WorkKind, worker: str, *, now: datetime, provider: str | None = None
    ) -> ClaimedCollectionWork | None:
        return await settled_io(self._claim, kind, worker, now, provider)

    def _claim(
        self, kind: WorkKind, worker: str, now: datetime, provider: str | None
    ) -> ClaimedCollectionWork | None:
        with self._transaction() as db:
            return claim_collection_work(
                db,
                kind,
                worker,
                now=now,
                provider=provider,
                pass_seconds=self._pass_seconds,
                lease_seconds=self._lease_seconds,
                retained_refusals=self._retained_refusals,
                maximum_metadata_requests=self._maximum_metadata_requests,
                reuse_retained=self._reuse_retained,
            )

    def _owns(
        self, db: sqlite3.Connection, work: ClaimedCollectionWork, now: datetime
    ) -> bool:
        return (
            db.execute(
                "SELECT 1 FROM work WHERE id=? AND token=? AND "
                "state='leased' AND lease_until>?",
                (work.work_id, work.token, now.timestamp()),
            ).fetchone()
            is not None
        )

    def _link_child(self, db: sqlite3.Connection, parent: str, child: str) -> None:
        link_collection_work(db, parent, child)

    @staticmethod
    def _captures(articles: tuple[DiscoveryArticle, ...]) -> dict[str, bytes]:
        captures = {}
        for article in articles:
            payload = DISCOVERY_ARTICLE.dump_json(article)
            captures[sha256(payload).hexdigest()] = payload
        return captures

    @staticmethod
    def _store_captures(
        db: sqlite3.Connection, work_id: str, captures: dict[str, bytes]
    ) -> None:
        # The key is the digest of the incoming bytes. A different body at
        # that exact address is damaged, not another edition of the article.
        db.executemany(
            "INSERT INTO evidence VALUES(?,?) ON CONFLICT(id) DO UPDATE "
            "SET article=excluded.article WHERE "
            "CAST(evidence.article AS BLOB)<>excluded.article",
            captures.items(),
        )
        db.executemany(
            "INSERT OR IGNORE INTO work_evidence VALUES(?,?)",
            ((work_id, key) for key in captures),
        )

    async def commit_page(
        self, work: ClaimedCollectionWork, page: CollectionPage, *, now: datetime
    ) -> bool:
        return await settled_io(self._commit_page, work, page, now)

    def _commit_page(
        self, work: ClaimedCollectionWork, page: CollectionPage, now: datetime
    ) -> bool:
        assert work.partition is not None
        with self._transaction() as db:
            if not self._owns(db, work, now):
                return False
            # A new subscriber may advance article observation while this page
            # is in flight. Preserve its generation without changing ownership.
            partition = SEARCH_PARTITION.validate_json(
                db.execute(
                    "SELECT payload FROM work WHERE id=?", (work.work_id,)
                ).fetchone()[0]
            )
            leads = tuple(
                item
                for item in page.leads
                if not partition.publisher_document_alternate
                or item.canonical_url != partition.alternate_for
            )
            new_urls = {item.canonical_url for item in leads}
            captures = self._captures(page.articles)
            refusal = self._lead_budget.page_refusal(
                db, work.provider, new_urls, captures.keys()
            )
            if refusal:
                self._record_failure(
                    db,
                    work,
                    "capacity_exhausted",
                    refusal,
                    now,
                    None,
                )
                return False
            cursor = page.next_cursor
            if cursor is not None and (
                not cursor.strip()
                or cursor == partition.cursor
                or db.execute(
                    "SELECT 1 FROM pages WHERE work=? AND "
                    "json_valid(CAST(page AS TEXT)) AND "
                    "json_extract(CAST(page AS TEXT),'$.next_cursor')=?",
                    (work.work_id, cursor),
                ).fetchone()
            ):
                page = replace(
                    page,
                    next_cursor=None,
                    saturated=True,
                    notices=(
                        *page.notices,
                        f"{work.provider} returned a blank or repeated cursor."
                        " Further pages were not collected.",
                    ),
                )
            payload = COLLECTION_PAGE.dump_json(page)
            db.execute(
                "INSERT INTO pages VALUES(?,?,?,?)",
                (work.token, work.work_id, payload, now.timestamp()),
            )
            for item in leads:
                key = index_retrieval_lead(
                    db,
                    work.work_id,
                    item,
                    partition.retrieval_generation or partition.generation,
                    work.provider,
                )
                if partition.alternate_for:
                    db.execute("UPDATE work SET alternate_depth=1 WHERE id=?", (key,))
            self._store_captures(db, work.work_id, captures)
            for child in page.children:
                self._add_work(db, child)
                self._link_child(db, work.work_id, child.key)
            register_citation_page(db, work.work_id, partition, page.children)
            next_partition = replace(
                partition,
                cursor=page.next_cursor or "",
                defer_initial_request=False,
                priority=search_continuation_priority(partition),
                window_query_rank=None,
            )
            state = (
                "pending"
                if page.next_cursor is not None
                else "saturated"
                if page.saturated
                else "done"
            )
            db.execute(
                "UPDATE work SET "
                "payload=?,state=?,priority=?,token=NULL,lease_until=NULL,attempts=0,"
                "policy_deferrals=0,outcome=?,detail=NULL,"
                "sequence=(SELECT MAX(sequence)+1 "
                "FROM work) WHERE id=?",
                (
                    SEARCH_PARTITION.dump_json(next_partition),
                    state,
                    next_partition.priority,
                    "saturated" if page.saturated else "page_acquired",
                    work.work_id,
                ),
            )
            db.execute(
                "UPDATE attempts SET finished=?,outcome='page_acquired' WHERE token=?",
                (now.timestamp(), work.token),
            )
        return True

    async def commit_article(
        self,
        work: ClaimedCollectionWork,
        article: DiscoveryArticle,
        *,
        now: datetime,
        alternates: tuple[CollectionPartition, ...] = (),
    ) -> bool:
        return await settled_io(self._commit_article, work, article, now, alternates)

    def _commit_article(
        self,
        work: ClaimedCollectionWork,
        article: DiscoveryArticle,
        now: datetime,
        alternates: tuple[CollectionPartition, ...],
    ) -> bool:
        with self._transaction() as db:
            if not self._owns(db, work, now):
                return False
            captures = self._captures((article,))
            if not self._lead_budget.fits_evidence(db, captures.keys()):
                self._record_failure(
                    db,
                    work,
                    "capacity_exhausted",
                    "Evidence storage capacity reached; article task retained.",
                    now,
                    None,
                )
                return False
            self._store_captures(db, work.work_id, captures)
            assert work.lead is not None
            link_issue = link_publisher_documents(
                db,
                work.work_id,
                work.lead,
                work.alternate_depth,
                article,
                self._lead_budget,
            )
            for partition in alternates:
                self._add_work(db, partition)
                self._link_child(db, work.work_id, partition.key)
            db.execute(
                "UPDATE work SET "
                "state='done',outcome='article_retrieved',token=NULL,lease_until=NULL,"
                "detail=?"
                " WHERE id=?",
                (link_issue, work.work_id),
            )
            db.execute(
                "UPDATE attempts SET "
                "finished=?,outcome='article_retrieved' WHERE token=?",
                (now.timestamp(), work.token),
            )
        return True

    async def fail(
        self,
        work: ClaimedCollectionWork,
        *,
        outcome: FailureOutcome,
        detail: str,
        now: datetime,
        retry_at: datetime | None = None,
        alternates: tuple[CollectionPartition, ...] = (),
    ) -> bool:
        return await settled_io(
            self._fail, work, outcome, detail, now, retry_at, alternates
        )

    def _fail(
        self,
        work: ClaimedCollectionWork,
        outcome: FailureOutcome,
        detail: str,
        now: datetime,
        retry_at: datetime | None,
        alternates: tuple[CollectionPartition, ...],
    ) -> bool:
        with self._transaction() as db:
            if not self._owns(db, work, now):
                return False
            self._record_failure(db, work, outcome, detail, now, retry_at)
            for partition in alternates:
                self._add_work(db, partition)
                self._link_child(db, work.work_id, partition.key)
        return True

    def _record_failure(
        self,
        db: sqlite3.Connection,
        work: ClaimedCollectionWork,
        outcome: FailureOutcome,
        detail: str,
        now: datetime,
        retry_at: datetime | None,
    ) -> None:
        # Terminal failures can still delay other work on the same provider or host.
        deferred = outcome in ("policy_deferred", "work_deferred")
        retry = (
            retry_at is not None
            and (deferred or outcome in ("rate_limited", "transport_failed"))
            and (deferred or work.attempts - work.policy_deferrals < 4)
        )
        state = (
            "capacity"
            if outcome == "capacity_exhausted"
            else "pending"
            if retry
            else "refused"
            if outcome == "access_refused"
            else "failed"
        )
        db.execute(
            "UPDATE work SET "
            "state=?,due=?,outcome=?,detail=?,token=NULL,lease_until=NULL,"
            "policy_deferrals=policy_deferrals+?,"
            "sequence=(SELECT MAX(sequence)+1 FROM work) WHERE id=?",
            (
                state,
                retry_at.timestamp() if retry_at else 0,
                outcome,
                detail[:300],
                int(deferred),
                work.work_id,
            ),
        )
        db.execute(
            "UPDATE attempts SET finished=?,outcome=?,detail=? WHERE token=?",
            (now.timestamp(), outcome, detail[:300], work.token),
        )
        if outcome == "capacity_exhausted" and work.kind == "search":
            # Another page from this source can hit the same admission limit.
            # Pause its shared pass, preserving retrieval and other providers.
            # Explicit continuation grants a fresh allowance without advancing
            # the rejected cursor or removing any retained lead.
            db.execute(
                "UPDATE pass_budget SET remaining=0 WHERE provider=? AND pass_id IN "
                "(SELECT s.pass_id FROM scans s JOIN scan_work sw ON sw.scan=s.id "
                "JOIN passes p ON p.id=s.pass_id WHERE sw.work=? AND p.active=1)",
                (work.provider, work.work_id),
            )
        if retry_at and outcome != "work_deferred":
            row = db.execute(
                "SELECT * FROM work WHERE id=?", (work.work_id,)
            ).fetchone()
            db.execute(
                "INSERT INTO cooldowns VALUES(?,?) ON CONFLICT(provider) DO UPDATE SET "
                "until_time=MAX(until_time,excluded.until_time)",
                (request_scope(row), retry_at.timestamp()),
            )

    async def active_scans(self) -> tuple[str, ...]:
        return await asyncio.to_thread(self._active_scans)

    def _active_scans(self) -> tuple[str, ...]:
        with self._connect() as db:
            return tuple(
                row[0]
                for row in db.execute(
                    "SELECT s.id FROM scans s JOIN passes p ON "
                    "p.id=s.pass_id WHERE p.active=1 OR s.projection_pending=1"
                )
            )

    async def finish_pass(self, *, now: datetime) -> None:
        await settled_io(self._finish_pass)

    def _finish_pass(self) -> None:
        with self._transaction(control=True) as db:
            db.execute(
                "UPDATE scans SET projection_pending=1 WHERE pass_id IN "
                "(SELECT id FROM passes WHERE active=1)"
            )
            db.execute("UPDATE passes SET active=0 WHERE active=1")

    async def suspend_at_capacity(
        self, *, now: datetime, scan_ids: tuple[str, ...] = ()
    ) -> None:
        await settled_io(self._suspend_at_capacity, now, scan_ids)

    def _suspend_at_capacity(self, now: datetime, scan_ids: tuple[str, ...]) -> None:
        with self._transaction(control=True) as db:
            db.execute(
                "INSERT OR IGNORE INTO scan_capacity SELECT s.id,? FROM scans s "
                "JOIN passes p ON p.id=s.pass_id WHERE p.active=1",
                (now.timestamp(),),
            )
            db.executemany(
                "INSERT OR IGNORE INTO scan_capacity SELECT id,? FROM scans WHERE id=?",
                ((now.timestamp(), scan_id) for scan_id in scan_ids),
            )
            db.execute(
                "UPDATE attempts SET finished=?,outcome='capacity_exhausted',detail=? "
                "WHERE finished IS NULL AND token IN "
                "(SELECT token FROM work WHERE state='leased')",
                (now.timestamp(), "Discovery storage capacity reached."),
            )
            db.execute(
                "UPDATE work SET state='capacity',outcome='capacity_exhausted',"
                "token=NULL,lease_until=NULL WHERE state='leased'"
            )
            db.execute("UPDATE passes SET active=0 WHERE active=1")
            db.execute(
                "UPDATE scans SET projection_pending=0 WHERE id IN "
                "(SELECT scan FROM scan_capacity)"
            )

    async def next_retry(
        self,
        *,
        now: datetime,
        search_provider: str | None = None,
        available_search_providers: frozenset[str] | None = None,
    ) -> datetime | None:
        return await asyncio.to_thread(
            self._next_retry, now, search_provider, available_search_providers
        )

    def _next_retry(
        self,
        now: datetime,
        search_provider: str | None,
        available_search_providers: frozenset[str] | None,
    ) -> datetime | None:
        columns = "w.*"
        scope = ""
        parameters: tuple[float | str, ...] = (now.timestamp() - self._pass_seconds,)
        if search_provider is not None:
            # Search work is scoped by provider, so no publisher lookup is needed.
            columns = (
                "MIN(MAX(w.due,COALESCE(w.lease_until,0),COALESCE(c.until_time,0)))"
            )
            scope = " AND w.kind='search' AND w.provider=?"
            parameters = (*parameters, search_provider)
        with self._connect() as db:
            rows = db.execute(
                _ACTIVE_SCANS + f"SELECT {columns} "
                "FROM work w JOIN scan_work sw ON sw.work=w.id JOIN "
                "active_scans s ON s.id=sw.scan "
                "LEFT JOIN cooldowns c ON c.provider=w.provider "
                "LEFT JOIN pass_budget b ON b.pass_id=s.pass_id AND "
                "b.provider=CASE WHEN w.kind='retrieve' "
                "THEN 'article-retrieval' ELSE w.provider END "
                "LEFT JOIN pass_budget m ON m.pass_id=s.pass_id "
                "AND m.provider='all-metadata' WHERE "
                "w.state IN ('pending','leased') "
                "AND COALESCE(b.remaining,s.budget)>0 "
                "AND (w.kind!='search' OR COALESCE(m.remaining,1)>0)" + scope,
                parameters,
            )
            if search_provider is not None:
                retry = rows.fetchone()[0]
            else:
                schedule = CollectionRequestSchedule(db, self._retained_refusals)
                retry = min(
                    (
                        max(schedule.ready_at(row), row["lease_until"] or 0)
                        for row in rows
                        if row["kind"] != "search"
                        or available_search_providers is None
                        or row["provider"] in available_search_providers
                    ),
                    default=None,
                )
            return (
                datetime.fromtimestamp(max(retry, now.timestamp()), UTC)
                if retry is not None
                else None
            )

    async def snapshot(self, scan_id: str, *, now: datetime) -> CollectionSnapshot:
        return await asyncio.to_thread(self._snapshot, scan_id, now)

    def _snapshot(self, scan_id: str, now: datetime) -> CollectionSnapshot:
        with self._connect() as db:
            return self._views.snapshot(db, scan_id, now=now)
