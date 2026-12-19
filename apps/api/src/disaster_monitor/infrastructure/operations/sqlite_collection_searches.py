"""Durable search scheduling with initial coverage ahead of article follow-ups."""

import sqlite3
from dataclasses import replace

from disaster_monitor.domain.collection import (
    CollectionPartition,
    search_acquisition_priority,
)
from disaster_monitor.infrastructure.operations.sqlite_collection_records import (
    SEARCH_PARTITION,
    decode_retained,
)

_SEARCH_PRIORITY_VERSION = 3


def _scheduled(partition: CollectionPartition) -> CollectionPartition:
    return replace(
        partition,
        priority=search_acquisition_priority(
            alternate_for=partition.alternate_for,
            defer_initial_request=partition.defer_initial_request,
        ),
    )


def initialize_search_priorities(db: sqlite3.Connection) -> None:
    has_priority, version = _search_priority_schema(db)
    if has_priority and version >= _SEARCH_PRIORITY_VERSION:
        return
    db.execute("BEGIN IMMEDIATE")
    with db:
        has_priority, version = _search_priority_schema(db)
        if has_priority and version >= _SEARCH_PRIORITY_VERSION:
            return
        # Search scheduling precedes retrieval ranking migrations, so later
        # versions cannot skip the initial-versus-follow-up policy on old files.
        if not has_priority:
            db.execute(
                "ALTER TABLE work ADD COLUMN priority INTEGER NOT NULL DEFAULT 0"
            )
        for row in db.execute(
            "SELECT id,payload FROM work WHERE kind='search' "
            "AND state IN ('pending','leased','capacity')"
        ).fetchall():
            saved = decode_retained(SEARCH_PARTITION, row["payload"])
            if saved is None:
                continue
            partition = _scheduled(saved)
            db.execute(
                "UPDATE work SET priority=?,payload=? WHERE id=?",
                (partition.priority, SEARCH_PARTITION.dump_json(partition), row["id"]),
            )
        db.execute(f"PRAGMA user_version={max(version, _SEARCH_PRIORITY_VERSION)}")


def _search_priority_schema(db: sqlite3.Connection) -> tuple[bool, int]:
    has_priority = any(
        row[1] == "priority" for row in db.execute("PRAGMA table_info(work)")
    )
    return has_priority, int(db.execute("PRAGMA user_version").fetchone()[0])


def enqueue_search_partition(
    db: sqlite3.Connection, partition: CollectionPartition
) -> None:
    partition = _scheduled(partition)
    existing = db.execute(
        "SELECT payload,state FROM work WHERE id=?", (partition.key,)
    ).fetchone()
    if existing is not None and existing["state"] in ("pending", "leased", "capacity"):
        retained = decode_retained(SEARCH_PARTITION, existing["payload"])
        if retained is None or retained.key != partition.key:
            # A new subscriber cannot reconstruct a lost pagination cursor.
            return
        rank = retained.window_query_rank
        if (
            existing["state"] == "pending"
            and not retained.cursor
            and partition.window_query_rank is not None
        ):
            rank = partition.window_query_rank
        partition = replace(
            retained,
            retrieval_generation=partition.retrieval_generation
            or retained.retrieval_generation,
            window_query_rank=rank,
        )
    db.execute(
        "INSERT INTO work(id,kind,provider,payload,priority,sequence) "
        "VALUES(?,'search',?,?,?,(SELECT COALESCE(MAX(sequence),0)+1 FROM work)) "
        "ON CONFLICT(id) DO UPDATE SET priority=excluded.priority,"
        "payload=excluded.payload "
        "WHERE work.state IN ('pending','leased','capacity')",
        (
            partition.key,
            partition.provider,
            SEARCH_PARTITION.dump_json(partition),
            partition.priority,
        ),
    )
