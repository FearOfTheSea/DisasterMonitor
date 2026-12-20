"""Read retained discovery runs and acquisition snapshots from SQLite."""

import sqlite3
from dataclasses import replace
from datetime import UTC, datetime

from disaster_monitor.application.ports.discovery import DISCOVERY_CAPACITY_NOTICE
from disaster_monitor.domain.collection import CollectionSnapshot
from disaster_monitor.domain.discovery import (
    CollectionProgress,
    CollectionProgressState,
    DiscoveryArticle,
    DiscoveryRun,
)
from disaster_monitor.infrastructure.operations.collection_run_payloads import (
    DiscoveryRunPayloads,
)
from disaster_monitor.infrastructure.operations.sqlite_collection_records import (
    COLLECTION_PAGE,
    DOCUMENT_LINK_LIMIT,
    NEWS_FEED_ITEM,
    decode_retained,
    retained_article,
)
from disaster_monitor.infrastructure.operations.sqlite_request_schedule import (
    CollectionRequestSchedule,
)


class SQLiteCollectionViews:
    def __init__(
        self, payloads: DiscoveryRunPayloads, retained_refusals: dict[str, float]
    ) -> None:
        self._payloads = payloads
        self._retained_refusals = retained_refusals

    def _decode(self, row: sqlite3.Row) -> DiscoveryRun:
        run = self._payloads.decode_scan(row["id"], row["run"])
        return _capacity_view(run, row["stopped"])

    def read(self, db: sqlite3.Connection, scan_id: str) -> DiscoveryRun | None:
        row = db.execute(
            "SELECT s.id,s.run,c.stopped FROM scans s LEFT JOIN scan_capacity c "
            "ON c.scan=s.id WHERE s.id=?",
            (scan_id,),
        ).fetchone()
        if row is None:
            return None
        return self._decode(row)

    def recent(self, db: sqlite3.Connection) -> tuple[DiscoveryRun, ...]:
        runs = []
        for row in db.execute(
            "SELECT s.id,s.run,c.stopped FROM scans s LEFT JOIN scan_capacity c "
            "ON c.scan=s.id"
        ):
            try:
                runs.append(self._decode(row))
            except ValueError:
                # Direct lookup still reports the damaged run.
                continue
        return tuple(runs)

    def snapshot(
        self, db: sqlite3.Connection, scan_id: str, *, now: datetime
    ) -> CollectionSnapshot:
        now_timestamp = now.timestamp()
        db.execute("BEGIN")
        row = db.execute(
            "SELECT s.id,s.run,p.active,c.stopped FROM scans s LEFT JOIN passes p "
            "ON p.id=s.pass_id LEFT JOIN scan_capacity c ON c.scan=s.id "
            "WHERE s.id=?",
            (scan_id,),
        ).fetchone()
        if not row:
            raise LookupError("Scan has no collection journal.")
        run = self._decode(row)
        capacity_stopped = DISCOVERY_CAPACITY_NOTICE in run.issues
        work = []
        damaged = False
        for entry in db.execute(
            "SELECT w.* FROM scan_work sw LEFT JOIN work w ON sw.work=w.id "
            "WHERE sw.scan=?",
            (scan_id,),
        ):
            if entry["kind"] not in ("search", "retrieve") or entry["state"] not in (
                "pending",
                "leased",
                "capacity",
                "done",
                "saturated",
                "failed",
                "refused",
            ):
                damaged = True
                continue
            work.append(entry)
        # Index pages repeat lead metadata available from the retrieval
        # payloads below. Retain only their projection context, one page at a time.
        # A successful attempt and its page are committed together. Missing
        # rows cannot be detected by decoding the surviving pages below.
        saturated_work = {
            row[0]
            for row in db.execute(
                "SELECT DISTINCT a.work FROM attempts a JOIN scan_work sw "
                "ON sw.work=a.work WHERE sw.scan=? AND a.outcome='page_acquired' "
                "AND NOT EXISTS (SELECT 1 FROM pages p "
                "WHERE p.token=a.token AND p.work=a.work)",
                (scan_id,),
            )
        }
        searches = [w for w in work if w["kind"] == "search"]
        # If both the final page and its attempt disappeared, earlier cursor
        # pages still cannot substantiate a completed search.
        missing_final = {w["id"] for w in searches if w["state"] == "done"}
        damaged |= bool(saturated_work)
        pages_acquired = 0
        page_notices: dict[str, None] = {}
        supplemental: list[DiscoveryArticle] = []
        # Drive the join in page order so SQLite need not sort entire page bodies.
        for saved_page in db.execute(
            "SELECT p.page,p.work FROM pages p CROSS JOIN scan_work sw ON "
            "sw.work=p.work WHERE sw.scan=? ORDER BY p.rowid",
            (scan_id,),
        ):
            page = decode_retained(COLLECTION_PAGE, saved_page[0])
            if page is None:
                damaged = True
                saturated_work.add(saved_page[1])
                continue
            # A later successful page cannot restore coverage lost on an
            # earlier page of the same search, including across restarts.
            if page.next_cursor is None:
                missing_final.discard(saved_page[1])
            if page.saturated:
                saturated_work.add(saved_page[1])
            pages_acquired += 1
            page_notices.update(dict.fromkeys(page.notices))
            supplemental.extend(page.supplemental)
        damaged |= bool(missing_final)
        saturated_work.update(missing_final)
        # The global URL index keeps the first hint ever seen. Use this
        # scan's retrieval payloads, which can gain richer metadata on rediscovery.
        retrievals = [w for w in work if w["kind"] == "retrieve"]
        leads = {}
        for item in sorted(retrievals, key=lambda w: (w["priority"], w["sequence"])):
            lead = decode_retained(NEWS_FEED_ITEM, item["payload"])
            if lead is None:
                damaged = True
                continue
            leads[lead.canonical_url] = lead
        missing_links = {
            w["id"]
            for w in retrievals
            if w["outcome"] in ("article_retrieved", "retained_article_reused")
        }
        linked_evidence = set()
        for owner, capture in db.execute(
            "SELECT we.work,we.evidence FROM work_evidence we JOIN scan_work sw "
            "ON sw.work=we.work WHERE sw.scan=?",
            (scan_id,),
        ):
            missing_links.discard(owner)
            linked_evidence.add(capture)
        damaged |= bool(missing_links)
        had_links = bool(linked_evidence)
        evidence = []
        # A feed can stop listing an article that still qualifies for this
        # interval. The retained corpus is independent of acquisition routes.
        # Stream captures so out-of-window bodies do not accumulate in memory.
        for saved in db.execute("SELECT id,article FROM evidence"):
            article = retained_article(saved[0], saved[1])
            if article is None:
                continue
            if saved[0] in linked_evidence:
                linked_evidence.remove(saved[0])
            elif not run.interval.may_include_retained(article):
                continue
            evidence.append(article)
        damaged |= bool(linked_evidence)
        requests = tuple(
            (r[0], r[1])
            for r in db.execute(
                "SELECT a.provider,COUNT(*) FROM attempts a JOIN "
                "scan_work sw ON sw.work=a.work WHERE sw.scan=? GROUP BY"
                " a.provider",
                (scan_id,),
            )
        )

        def pending(w: sqlite3.Row) -> bool:
            return w["state"] in ("pending", "leased", "capacity") or (
                w["outcome"] == "article_retrieved"
                and w["detail"] == DOCUMENT_LINK_LIMIT
            )

        remaining = sum(pending(w) for w in work)
        schedule = CollectionRequestSchedule(db, self._retained_refusals)
        retries = [
            deadline
            for w in work
            if pending(w) and (deadline := schedule.retry_deadline(w)) > now_timestamp
        ]
        progressing = any(
            (w["state"] == "leased" and (w["lease_until"] or 0) > now_timestamp)
            or (
                w["state"] in ("pending", "leased")
                and schedule.ready_at(w) <= now_timestamp
                and (w["lease_until"] or 0) <= now_timestamp
            )
            for w in work
        )
        notices = dict.fromkeys(w["detail"] for w in work if w["detail"])
        notices.update(page_notices)
        if damaged:
            notices["Stored collection records are missing or unreadable."] = None
        if capacity_stopped:
            notices[DISCOVERY_CAPACITY_NOTICE] = None
        if not searches and not row["active"]:
            notices["No discovery searches were scheduled for this interval."] = None
        unavailable = sum(w["state"] in ("failed", "refused") for w in retrievals)
        # Unrelated retained articles can appear in this window even if every
        # publisher request failed. Only linked captures show actual coverage.
        missing_coverage = damaged or not searches or (unavailable and not had_links)
        refused = sum(w["state"] in ("failed", "refused") for w in searches)
        saturated = sum(
            w["state"] == "saturated"
            or (w["state"] == "done" and w["id"] in saturated_work)
            for w in searches
        )
        state: CollectionProgressState = (
            "collecting"
            if row["active"]
            else "partial"
            if remaining or refused or saturated or capacity_stopped or missing_coverage
            else "finished"
        )
        if retries and remaining and row["active"] and not progressing:
            state = "waiting"
        progress = CollectionProgress(
            state=state,
            searches_pending=sum(pending(w) for w in searches),
            searches_completed=sum(
                w["state"] == "done" and w["id"] not in saturated_work for w in searches
            ),
            searches_refused=refused,
            searches_saturated=saturated,
            pages_acquired=pages_acquired,
            leads_acquired=len(leads),
            articles_pending=sum(pending(w) for w in retrievals),
            articles_retrieved=sum(bool(a.text.strip()) for a in evidence),
            articles_unavailable=unavailable,
            retry_at=datetime.fromtimestamp(min(retries), UTC) if retries else None,
            can_continue=bool(remaining or capacity_stopped),
            notices=tuple(notices),
            provider_requests=requests,
        )
        return CollectionSnapshot(
            run,
            tuple(evidence),
            tuple(leads.values()),
            tuple(supplemental),
            progress,
        )


def _capacity_view(run: DiscoveryRun, stopped: float | None) -> DiscoveryRun:
    if stopped is None:
        return run
    progress = run.collection or CollectionProgress()
    return replace(
        run,
        status="incomplete",
        finished_at=datetime.fromtimestamp(stopped, UTC),
        collection=replace(progress, state="partial", can_continue=True),
        truncated=True,
        issues=tuple(dict.fromkeys((*run.issues, DISCOVERY_CAPACITY_NOTICE))),
    )
