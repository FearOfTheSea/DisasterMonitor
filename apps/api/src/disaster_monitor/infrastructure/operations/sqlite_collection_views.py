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
    DISCOVERY_ARTICLE,
    NEWS_FEED_ITEM,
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

    def read(self, db: sqlite3.Connection, scan_id: str) -> DiscoveryRun | None:
        row = db.execute(
            "SELECT s.run,c.stopped FROM scans s LEFT JOIN scan_capacity c "
            "ON c.scan=s.id WHERE s.id=?",
            (scan_id,),
        ).fetchone()
        if row is None:
            return None
        return _capacity_view(self._payloads.decode(row["run"]), row["stopped"])

    def recent(self, db: sqlite3.Connection) -> tuple[DiscoveryRun, ...]:
        return tuple(
            _capacity_view(self._payloads.decode(row["run"]), row["stopped"])
            for row in db.execute(
                "SELECT s.run,c.stopped FROM scans s LEFT JOIN scan_capacity c "
                "ON c.scan=s.id"
            )
        )

    def snapshot(
        self, db: sqlite3.Connection, scan_id: str, *, now: datetime
    ) -> CollectionSnapshot:
        now_timestamp = now.timestamp()
        db.execute("BEGIN")
        row = db.execute(
            "SELECT s.run,p.active,c.stopped FROM scans s LEFT JOIN passes p "
            "ON p.id=s.pass_id LEFT JOIN scan_capacity c ON c.scan=s.id "
            "WHERE s.id=?",
            (scan_id,),
        ).fetchone()
        if not row:
            raise LookupError("Scan has no collection journal.")
        run = _capacity_view(self._payloads.decode(row["run"]), row["stopped"])
        capacity_stopped = DISCOVERY_CAPACITY_NOTICE in run.issues
        work = db.execute(
            "SELECT w.*,c.until_time FROM work w JOIN scan_work sw ON sw.work=w.id "
            "LEFT JOIN cooldowns c ON c.provider=w.provider WHERE sw.scan=?",
            (scan_id,),
        ).fetchall()
        # Index pages repeat lead metadata already read from the unique-lead
        # table below. Retain only their projection context, one page at a time.
        pages_acquired = 0
        page_notices: list[str] = []
        supplemental: list[DiscoveryArticle] = []
        for saved_page in db.execute(
            "SELECT page FROM pages p JOIN scan_work sw ON "
            "sw.work=p.work WHERE sw.scan=?",
            (scan_id,),
        ):
            page = COLLECTION_PAGE.validate_json(saved_page[0])
            pages_acquired += 1
            page_notices.extend(page.notices)
            supplemental.extend(page.supplemental)
        leads = tuple(
            NEWS_FEED_ITEM.validate_json(r[0])
            for r in db.execute(
                "SELECT DISTINCT l.lead FROM leads l JOIN work_leads wl "
                "ON wl.url=l.url JOIN scan_work sw ON sw.work=wl.work "
                "WHERE sw.scan=?",
                (scan_id,),
            )
        )
        linked_evidence = {
            r[0]
            for r in db.execute(
                "SELECT we.evidence FROM work_evidence we JOIN scan_work sw "
                "ON sw.work=we.work WHERE sw.scan=?",
                (scan_id,),
            )
        }
        evidence = []
        # A feed can stop listing an article that still qualifies for this
        # interval. The retained corpus is independent of acquisition routes.
        # Stream captures so out-of-window bodies do not accumulate in memory.
        for saved in db.execute("SELECT id,article FROM evidence"):
            article = DISCOVERY_ARTICLE.validate_json(saved[1])
            if saved[0] in linked_evidence or run.interval.may_include_retained(
                article
            ):
                evidence.append(article)
        requests = tuple(
            (r[0], r[1])
            for r in db.execute(
                "SELECT a.provider,COUNT(*) FROM attempts a JOIN "
                "scan_work sw ON sw.work=a.work WHERE sw.scan=? GROUP BY"
                " a.provider",
                (scan_id,),
            )
        )
        searches = [w for w in work if w["kind"] == "search"]
        retrievals = [w for w in work if w["kind"] == "retrieve"]

        def pending(w: sqlite3.Row) -> bool:
            return w["state"] in ("pending", "leased", "capacity")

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
        notices = tuple(
            dict.fromkeys(
                [w["detail"] for w in work if w["detail"]]
                + page_notices
                + ([DISCOVERY_CAPACITY_NOTICE] if capacity_stopped else [])
            )
        )
        failed = sum(w["state"] in ("failed", "refused", "saturated") for w in searches)
        state: CollectionProgressState = (
            "collecting"
            if row["active"]
            else "partial"
            if remaining or failed or capacity_stopped
            else "finished"
        )
        if retries and remaining and row["active"] and not progressing:
            state = "waiting"
        progress = CollectionProgress(
            state=state,
            searches_pending=sum(pending(w) for w in searches),
            searches_completed=sum(w["state"] == "done" for w in searches),
            searches_refused=sum(w["state"] in ("refused", "failed") for w in searches),
            searches_saturated=sum(w["state"] == "saturated" for w in searches),
            pages_acquired=pages_acquired,
            leads_acquired=len(leads),
            articles_pending=sum(pending(w) for w in retrievals),
            articles_retrieved=len([a for a in evidence if a.text]),
            articles_unavailable=sum(
                w["state"] in ("failed", "refused") for w in retrievals
            ),
            retry_at=datetime.fromtimestamp(min(retries), UTC) if retries else None,
            can_continue=bool(remaining or capacity_stopped),
            notices=notices,
            provider_requests=requests,
        )
        return CollectionSnapshot(
            run,
            tuple(evidence),
            leads,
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
