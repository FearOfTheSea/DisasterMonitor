"""Create and upgrade the SQLite collection journal on open."""

import logging
import sqlite3

from disaster_monitor.application.ports.discovery import UnreadableDiscoveryRun
from disaster_monitor.infrastructure.operations.collection_run_payloads import (
    DiscoveryRunPayloads,
)
from disaster_monitor.infrastructure.operations.sqlite_collection_capacity import (
    is_storage_full,
)
from disaster_monitor.infrastructure.operations.sqlite_collection_citations import (
    initialize_citation_schedule,
)
from disaster_monitor.infrastructure.operations.sqlite_collection_claims import (
    initialize_metadata_attempts,
)
from disaster_monitor.infrastructure.operations.sqlite_collection_leads import (
    initialize_retrieval_priorities,
)
from disaster_monitor.infrastructure.operations.sqlite_collection_searches import (
    initialize_search_priorities,
)
from disaster_monitor.infrastructure.operations.sqlite_reporting_captures import (
    initialize_reporting_lookup,
)
from disaster_monitor.infrastructure.operations.sqlite_retained_observations import (
    initialize_retained_observation_lookup,
)
from disaster_monitor.infrastructure.operations.sqlite_retrieval_sources import (
    initialize_retrieval_sources,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS passes (
 id INTEGER PRIMARY KEY, active INTEGER NOT NULL, budget INTEGER NOT NULL,
 started REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS scans (
 id TEXT PRIMARY KEY, run BLOB NOT NULL, pass_id INTEGER
);
CREATE TABLE IF NOT EXISTS scan_capacity (
 scan TEXT PRIMARY KEY, stopped REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS work (
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, provider TEXT NOT NULL,
 payload BLOB NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
 attempts INTEGER NOT NULL DEFAULT 0, token TEXT, lease_until REAL,
 due REAL NOT NULL DEFAULT 0, outcome TEXT, detail TEXT,
 sequence INTEGER NOT NULL DEFAULT 0, alternate_depth INTEGER NOT NULL DEFAULT 0,
 priority INTEGER NOT NULL DEFAULT 0, policy_deferrals INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS scan_work (
 scan TEXT NOT NULL, work TEXT NOT NULL, PRIMARY KEY(scan,work)
);
CREATE TABLE IF NOT EXISTS work_links (
 parent TEXT NOT NULL, child TEXT NOT NULL, PRIMARY KEY(parent,child)
);
CREATE TABLE IF NOT EXISTS retrieval_rotation (
 id INTEGER PRIMARY KEY CHECK(id=1), claimed INTEGER NOT NULL
);
INSERT OR IGNORE INTO retrieval_rotation VALUES(1,0);
CREATE TABLE IF NOT EXISTS pass_budget (
 pass_id INTEGER NOT NULL, provider TEXT NOT NULL, remaining INTEGER NOT NULL,
 PRIMARY KEY(pass_id,provider)
);
CREATE TABLE IF NOT EXISTS cooldowns (
 provider TEXT PRIMARY KEY, until_time REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS attempts (
 token TEXT PRIMARY KEY, work TEXT NOT NULL, provider TEXT NOT NULL,
 started REAL NOT NULL, finished REAL,
 outcome TEXT NOT NULL DEFAULT 'started', detail TEXT
);
CREATE TABLE IF NOT EXISTS pages (
 token TEXT PRIMARY KEY, work TEXT NOT NULL, page BLOB NOT NULL, acquired REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS leads (
 url TEXT PRIMARY KEY, lead BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS work_leads (
 work TEXT NOT NULL, url TEXT NOT NULL, PRIMARY KEY(work,url)
);
CREATE TABLE IF NOT EXISTS evidence (
 id TEXT PRIMARY KEY, article BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS work_evidence (
 work TEXT NOT NULL, evidence TEXT NOT NULL, PRIMARY KEY(work,evidence)
);
CREATE INDEX IF NOT EXISTS work_due ON work(kind,state,due,sequence);
CREATE INDEX IF NOT EXISTS scan_work_reverse ON scan_work(work,scan);
"""


def initialize_collection_schema(
    db: sqlite3.Connection, payloads: DiscoveryRunPayloads
) -> bool:
    """Upgrade retained data and return whether the reuse index is available."""
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(_SCHEMA)
    initialize_reporting_lookup(db)
    reuse_retained = initialize_retained_observation_lookup(db)
    initialize_metadata_attempts(db)
    columns = _ensure_work_columns(db)
    initialize_search_priorities(db)
    initialize_citation_schedule(db)
    initialize_retrieval_sources(db)
    initialize_retrieval_priorities(
        db, priority_column_created="priority" not in columns
    )
    _restore_unfinished_projections(db, payloads)
    db.execute(
        "CREATE INDEX IF NOT EXISTS work_acquisition_order "
        "ON work(kind,priority DESC,sequence,id)"
    )
    # Enqueue also allocates a global ordinal for existing partitions.
    # Its MAX lookup must not traverse the ledger inside the writer lock.
    try:
        db.execute("CREATE INDEX IF NOT EXISTS work_sequence ON work(sequence)")
        # Detect pagination cycles across restarts without reparsing every page.
        db.execute(
            "CREATE INDEX IF NOT EXISTS page_cursor ON pages("
            "work,json_extract(CAST(page AS TEXT),'$.next_cursor')) "
            "WHERE json_valid(CAST(page AS TEXT))"
        )
    except sqlite3.Error as error:
        # An optimization must not hide retained views in a full journal.
        # A later open retries it when storage capacity is available.
        if not is_storage_full(error):
            raise
    return reuse_retained


def _ensure_work_columns(db: sqlite3.Connection) -> set[str]:
    columns = _work_columns(db)
    required = {"alternate_depth", "policy_deferrals"}
    if required <= columns:
        return columns

    db.execute("BEGIN IMMEDIATE")
    with db:
        columns = _work_columns(db)
        for column in sorted(required - columns):
            db.execute(
                f"ALTER TABLE work ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0"
            )
        return columns | required


def _work_columns(db: sqlite3.Connection) -> set[str]:
    return {str(row[1]) for row in db.execute("PRAGMA table_info(work)")}


def _restore_unfinished_projections(
    db: sqlite3.Connection, payloads: DiscoveryRunPayloads
) -> None:
    db.execute("BEGIN IMMEDIATE")
    try:
        scan_columns = {row[1] for row in db.execute("PRAGMA table_info(scans)")}
        if "projection_pending" not in scan_columns:
            db.execute(
                "ALTER TABLE scans ADD COLUMN projection_pending INTEGER "
                "NOT NULL DEFAULT 0"
            )
            # Older journals can have a closed pass whose terminal view was
            # never saved. Restore that work without reopening acquisition.
            for row in db.execute(
                "SELECT id,run FROM scans WHERE id NOT IN "
                "(SELECT scan FROM scan_capacity)"
            ).fetchall():
                try:
                    run = payloads.decode_scan(row["id"], row["run"])
                except UnreadableDiscoveryRun:
                    logging.getLogger(__name__).warning(
                        "Cannot migrate unreadable discovery scan %s", row["id"]
                    )
                    continue
                if run.status == "running":
                    db.execute(
                        "UPDATE scans SET projection_pending=1 WHERE id=?",
                        (row["id"],),
                    )
        db.commit()
    except BaseException:
        db.rollback()
        raise
