"""Bounded read-only pages over immutable JSON index entries and scan membership."""

import asyncio
import json
import logging
import sqlite3
import unicodedata
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from pydantic import AnyHttpUrl

from disaster_monitor.application.ports.indexed_reporting import (
    IndexedReportingObservation,
    IndexedReportingPage,
    IndexReportingPosition,
    IndexReportingSnapshot,
)
from disaster_monitor.infrastructure.operations.sqlite_collection_records import (
    NEWS_FEED_ITEM,
)

_LOG = logging.getLogger(__name__)
_SEARCH_FIELDS = (
    "title",
    "publisher",
    "canonical_url",
    "discovery_hint",
    "search_title",
)


class SQLiteIndexedReportingReader:
    """No constructor migration, acquisition or queue mutation authority."""

    def __init__(self, path: Path) -> None:
        self._uri = path.resolve().as_uri() + "?mode=ro"

    async def read_page(
        self,
        scan_id: str,
        *,
        query: str,
        snapshot: IndexReportingSnapshot | None,
        after: IndexReportingPosition | None,
        limit: int,
    ) -> IndexedReportingPage | None:
        return await asyncio.to_thread(
            self._read, scan_id, query, snapshot, after, limit
        )

    def _read(
        self,
        scan_id: str,
        query: str,
        snapshot: IndexReportingSnapshot | None,
        after: IndexReportingPosition | None,
        limit: int,
    ) -> IndexedReportingPage | None:
        with closing(sqlite3.connect(self._uri, uri=True)) as db:
            db.execute("BEGIN")
            if (
                db.execute("SELECT 1 FROM scans WHERE id=?", (scan_id,)).fetchone()
                is None
            ):
                return None
            if snapshot is None:
                page_watermark = db.execute(
                    "SELECT COALESCE(MAX(p.rowid),0) FROM pages p WHERE EXISTS "
                    "(SELECT 1 FROM scan_work sw WHERE sw.scan=? AND sw.work=p.work)",
                    (scan_id,),
                ).fetchone()[0]
                membership_watermark = db.execute(
                    "SELECT COALESCE(MAX(rowid),0) FROM scan_work WHERE scan=?",
                    (scan_id,),
                ).fetchone()[0]
                snapshot = IndexReportingSnapshot(page_watermark, membership_watermark)
            # Stream retained pages in row order. Keep the original array
            # positions even when an entry cannot be decoded or does not match.
            position = after or IndexReportingPosition(snapshot.page, -1)
            rows = db.execute(
                "SELECT p.rowid,p.token,p.acquired,w.provider,p.page "
                "FROM pages p CROSS JOIN work w ON w.id=p.work "
                "CROSS JOIN scan_work sw ON sw.work=p.work "
                "WHERE sw.scan=? AND sw.rowid<=? AND p.rowid<=? "
                "ORDER BY p.rowid DESC",
                (scan_id, snapshot.membership, min(snapshot.page, position.page)),
            )
            observations: list[IndexedReportingObservation] = []
            last = None
            unreadable = False
            for page, token, acquired, provider, payload in rows:
                try:
                    document = json.loads(payload)
                    if not isinstance(document, dict):
                        raise ValueError
                    leads = document.get("leads")
                    observed = datetime.fromtimestamp(acquired, UTC)
                    if not isinstance(leads, list):
                        raise ValueError
                except (ValueError, TypeError, OverflowError, OSError, RecursionError):
                    unreadable = True
                    _LOG.warning("Skipped unreadable index page %s", page)
                    continue
                warned = False
                for index, value in enumerate(leads):
                    if page == position.page and index <= position.item:
                        continue
                    try:
                        item = NEWS_FEED_ITEM.validate_python(value)
                        link = AnyHttpUrl(item.canonical_url)
                        if link.username or link.password:
                            raise ValueError
                    except ValueError:
                        unreadable = True
                        if not warned:
                            _LOG.warning(
                                "Skipped unreadable entries on index page %s", page
                            )
                            warned = True
                        continue
                    if query:
                        text = " ".join(
                            getattr(item, key) or "" for key in _SEARCH_FIELDS
                        )
                        if query not in unicodedata.normalize("NFC", text.casefold()):
                            continue
                    if len(observations) == limit:
                        return IndexedReportingPage(
                            tuple(observations),
                            snapshot,
                            last,
                            unreadable_entries=unreadable,
                        )
                    observations.append(
                        IndexedReportingObservation(
                            f"{token}:{index}", provider, observed, item
                        )
                    )
                    last = IndexReportingPosition(page, index)
            return IndexedReportingPage(
                tuple(observations), snapshot, None, unreadable_entries=unreadable
            )
