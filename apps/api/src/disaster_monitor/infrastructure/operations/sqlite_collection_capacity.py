"""SQLite page admission budget with reserved space for durable stop metadata."""

import sqlite3
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from disaster_monitor.application.ports.discovery import DiscoveryCapacityError


@dataclass(frozen=True)
class CollectionLeadBudget:
    """Keep archive-only admissions from occupying every retained lead slot."""

    maximum_leads: int
    bulk_index_providers: frozenset[str] = frozenset()
    reserved_targeted_leads: int = 0

    def __post_init__(self) -> None:
        if (
            isinstance(self.reserved_targeted_leads, bool)
            or not 0 <= self.reserved_targeted_leads <= self.maximum_leads
        ):
            raise ValueError("Lead reservation must fit within total capacity.")

    def fits_evidence(
        self, db: sqlite3.Connection, capture_ids: Collection[str]
    ) -> bool:
        if not capture_ids:
            return True
        slots = (
            self.maximum_leads
            - db.execute("SELECT COUNT(*) FROM evidence").fetchone()[0]
        )
        return _fits(db, slots, capture_ids, "SELECT 1 FROM evidence WHERE id=?")

    def page_refusal(
        self,
        db: sqlite3.Connection,
        provider: str,
        urls: set[str],
        capture_ids: Collection[str] = (),
    ) -> str | None:
        full = "Evidence storage capacity reached; page not acknowledged."
        if not self.fits_evidence(db, capture_ids):
            return full
        if not urls:
            return None
        slots = (
            self.maximum_leads - db.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
        )
        lookup = "SELECT 1 FROM leads WHERE url=?"
        if not _fits(db, slots, urls, lookup):
            return full
        if (
            slots >= self.reserved_targeted_leads + len(urls)
            or not self.reserved_targeted_leads
            or provider not in self.bulk_index_providers
        ):
            return None
        # Every retained URL has at least one producer. A targeted discovery
        # (even of a bulk URL) satisfies one slot of the reservation.
        providers = tuple(sorted(self.bulk_index_providers))
        placeholders = ",".join("?" for _ in providers)
        targeted = db.execute(
            "SELECT COUNT(DISTINCT l.url) FROM work_leads l JOIN work w ON w.id=l.work "
            f"WHERE w.provider NOT IN ({placeholders})",
            providers,
        ).fetchone()[0]
        reserved = max(0, self.reserved_targeted_leads - targeted)
        if reserved and not _fits(db, slots - reserved, urls, lookup):
            return (
                "Bulk archive lead capacity reached; other discovery routes retain "
                "reserved space. Page not acknowledged."
            )
        return None


def _fits(
    db: sqlite3.Connection, slots: int, keys: Collection[str], lookup: str
) -> bool:
    # Only check primary keys near capacity. Even after a limit reduction,
    # existing records can still be linked without allocating another slot.
    if len(keys) <= slots:
        return True
    for key in keys:
        if db.execute(lookup, (key,)).fetchone() is None:
            slots -= 1
            if slots < 0:
                return False
    return True


@dataclass(frozen=True)
class CollectionStorageBudget:
    path: Path
    maximum_bytes: int

    def __post_init__(self) -> None:
        if self.maximum_bytes < 1024 * 1024:
            raise ValueError("Discovery storage budget must be at least one MiB.")

    def configure(self, db: sqlite3.Connection) -> None:
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        # SQLite preserves an existing database larger than a newly lowered limit.
        # Admission checks refuse growth; no retained rows are deleted to fit it.
        db.execute(f"PRAGMA max_page_count={self.maximum_bytes // page_size}")
        db.execute(f"PRAGMA journal_size_limit={self.maximum_bytes}")
        db.execute("PRAGMA wal_autocheckpoint=128")

    def check_admission(self, db: sqlite3.Connection) -> None:
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        reserve = min(8 * 1024 * 1024, self.maximum_bytes // 8)
        if pages * page_size > self.maximum_bytes - reserve:
            raise DiscoveryCapacityError()
        # A long-lived reader can prevent checkpoints. Stop admitting writes rather
        # than allowing its WAL to grow without a bound. A single transaction can
        # add at most the configured database page budget before this next check.
        try:
            wal_bytes = Path(str(self.path) + "-wal").stat().st_size
        except FileNotFoundError:
            wal_bytes = 0
        if wal_bytes >= self.maximum_bytes:
            raise DiscoveryCapacityError()


def is_storage_full(error: sqlite3.Error) -> bool:
    return getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL
