"""Windows readers must not make a scan's terminal replacement fail."""

import asyncio
import os
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest

from disaster_monitor.domain.discovery import DiscoveryRun, ReportingInterval
from disaster_monitor.infrastructure.operations.file_discovery_store import (
    FileDiscoveryStore,
)


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing semantics")
async def test_terminal_scan_write_survives_an_active_reader(tmp_path, monkeypatch):
    run = DiscoveryRun(str(uuid4()), ReportingInterval.at_start(7, datetime.now(UTC)))
    store = FileDiscoveryStore(tmp_path)
    await store.save(run)
    opened, release = Event(), Event()
    original = Path.read_bytes
    target = tmp_path / f"{run.scan_id}.json"

    def held_read(path):
        if path != target or opened.is_set():
            return original(path)
        with path.open("rb") as reader:
            opened.set()
            assert release.wait(3)
            return reader.read()

    monkeypatch.setattr(Path, "read_bytes", held_read)
    reading = asyncio.create_task(store.read(run.scan_id))
    assert await asyncio.to_thread(opened.wait, 3)
    writing = asyncio.create_task(store.save(replace(run, status="completed")))
    try:
        await asyncio.sleep(0.05)
    finally:
        release.set()
    await asyncio.gather(reading, writing)
    assert (await store.read(run.scan_id)).status == "completed"


@pytest.mark.parametrize("operation", ["read", "save"])
async def test_cancellation_does_not_release_file_lock_while_io_is_live(
    tmp_path, monkeypatch, operation
):
    store = FileDiscoveryStore(tmp_path)
    run = DiscoveryRun(str(uuid4()), ReportingInterval.at_start(7, datetime.now(UTC)))
    await store.save(run)
    started, release = Event(), Event()
    method = "read_bytes" if operation == "read" else "write_bytes"
    original = getattr(Path, method)

    def blocked(path, *args):
        if not started.is_set():
            started.set()
            assert release.wait(3)
        return original(path, *args)

    monkeypatch.setattr(Path, method, blocked)
    task = asyncio.create_task(
        store.read(run.scan_id) if operation == "read" else store.save(run)
    )
    try:
        assert await asyncio.to_thread(started.wait, 2)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    await store.save(replace(run, status="completed"))
    assert (await store.read(run.scan_id)).status == "completed"


async def test_unreadable_or_misfiled_scan_does_not_block_recovery_or_get_rewritten(
    tmp_path, caplog
):
    store = FileDiscoveryStore(tmp_path)
    run = DiscoveryRun(str(uuid4()), ReportingInterval.at_start(7, datetime.now(UTC)))
    await store.save(run)
    broken = tmp_path / f"{uuid4()}.json"
    broken.write_bytes(b'{"secret_payload":')
    misplaced = tmp_path / f"{uuid4()}.json"
    original = (tmp_path / f"{run.scan_id}.json").read_bytes()
    misplaced.write_bytes(original)
    unrelated = tmp_path / "settings.json"
    unrelated.write_bytes(original)
    await store.recover()
    (recovered,) = await store.recent()
    assert recovered.scan_id == run.scan_id and recovered.status == "incomplete"
    assert broken.read_bytes() == b'{"secret_payload":'
    assert unrelated.read_bytes() == misplaced.read_bytes() == original
    assert "secret_payload" not in caplog.text
    with pytest.raises(ValueError, match="identity"):
        await store.read(misplaced.stem)


async def test_clock_rollback_cannot_evict_the_scan_just_saved(tmp_path):
    store = FileDiscoveryStore(tmp_path)
    run = DiscoveryRun(
        str(uuid4()),
        ReportingInterval.at_start(7, datetime.now(UTC)),
        status="completed",
    )
    for _ in range(8):
        await store.save(replace(run, scan_id=str(uuid4())))
    for path in tmp_path.glob("*.json"):
        future = path.stat().st_mtime + 3600
        os.utime(path, (future, future))
    await store.save(run)
    assert await store.read(run.scan_id) == run
    assert len(await store.recent()) == 8
