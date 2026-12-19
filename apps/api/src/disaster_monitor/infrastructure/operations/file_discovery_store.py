"""Atomic, bounded local scan persistence; never deserialize executable objects."""

import asyncio
import logging
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from uuid import UUID

from pydantic import TypeAdapter

from disaster_monitor.application.ports.discovery import UnreadableDiscoveryRun
from disaster_monitor.domain.discovery import DiscoveryRun

from .thread_io import settled_io

logger = logging.getLogger(__name__)
_CODEC = TypeAdapter(DiscoveryRun)


class FileDiscoveryStore:
    def __init__(self, root: Path) -> None:
        self._root = root
        self._lock = asyncio.Lock()

    def _path(self, scan_id: str) -> Path:
        return self._root / f"{UUID(scan_id)}.json"

    async def save(self, run: DiscoveryRun) -> None:
        async with self._lock:
            await settled_io(self._save, run)

    def _save(self, run: DiscoveryRun) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        path = self._path(run.scan_id)
        temporary = path.with_suffix(".tmp")
        temporary.write_bytes(_CODEC.dump_json(run))
        temporary.replace(path)
        # Never remove running work. Retain the latest eight finished scans.
        finished = []
        sources = {}
        keep: set[str] = set()
        for entry, retained in self._entries():
            if retained.status == "running":
                if retained.reprocessed_from:
                    keep.add(retained.reprocessed_from)
            else:
                finished.append(entry)
                sources[retained.scan_id] = retained.reprocessed_from
        # A coarse filesystem clock or a rollback must not evict this write.
        ordered = sorted(
            finished, key=lambda p: (p == path, p.stat().st_mtime_ns), reverse=True
        )
        keep.update(entry.stem for entry in ordered[:8])
        # A derived result must not evict the original acquisition it references.
        # Reprocessing always points at the original, so no unbounded chain grows.
        keep.update(
            source for identifier in tuple(keep) if (source := sources.get(identifier))
        )
        for entry in ordered[8:]:
            if entry.stem not in keep:
                entry.unlink()

    @staticmethod
    def _load(path: Path) -> DiscoveryRun:
        try:
            run = _CODEC.validate_json(path.read_bytes())
        except ValueError as error:
            raise UnreadableDiscoveryRun("Unreadable discovery projection.") from error
        if run.scan_id != path.stem:
            raise UnreadableDiscoveryRun(
                "Retained scan identity does not match its filename."
            )
        return run

    def _entries(self) -> Iterator[tuple[Path, DiscoveryRun]]:
        for path in self._root.glob("*.json"):
            try:
                if path != self._path(path.stem):
                    continue
            except ValueError:
                continue
            try:
                yield path, self._load(path)
            except (ValueError, OSError):
                # Leave unreadable files untouched and keep payloads out of logs.
                logger.warning("Skipping unreadable discovery scan %s", path.stem)

    async def read(self, scan_id: str) -> DiscoveryRun | None:
        path = self._path(scan_id)
        # Windows denies replacement/deletion while a normal reader holds the
        # destination open. Share the writer lock through the complete file read.
        async with self._lock:
            try:
                return await settled_io(self._load, path)
            except FileNotFoundError:
                return None

    async def recent(self) -> tuple[DiscoveryRun, ...]:
        async with self._lock:
            runs = await settled_io(lambda: [run for _, run in self._entries()])
        return tuple(sorted(runs, key=lambda r: r.interval.end, reverse=True))

    async def recover(self) -> None:
        for run in await self.recent():
            if run.status == "running" and run.reprocessed_from is None:
                await self.save(
                    replace(
                        run,
                        status="incomplete",
                        issues=(
                            *run.issues,
                            "Scan interrupted by backend restart; "
                            "retained results available.",
                        ),
                    )
                )
