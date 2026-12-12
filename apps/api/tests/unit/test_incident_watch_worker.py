import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from disaster_monitor.application.incidents.refresh_incident_watch import (
    IncidentWatchRefreshRetryableError,
)
from disaster_monitor.application.ingestion.operational_ingestion import (
    IncidentWatchScheduler,
    IncidentWatchWorker,
)
from disaster_monitor.domain.disaster import (
    Disaster,
    IncidentWatch,
    IncidentWatchScope,
)
from disaster_monitor.domain.operations import IngestJobStatus
from disaster_monitor.infrastructure.operations.memory_repository import (
    InMemoryOperationalRepository,
)

NOW = datetime(2026, 8, 31, 8, tzinfo=UTC)


def watch() -> IncidentWatch:
    return IncidentWatch(
        watch_id="incident-watch:scheduled",
        disaster=Disaster.FLOOD,
        scope=IncidentWatchScope.worldwide(),
        enabled=True,
        refresh_interval_seconds=900,
        created_at=NOW,
        updated_at=NOW,
        next_refresh_at=NOW,
    )


@pytest.mark.asyncio
async def test_watch_scheduler_enqueues_due_watches_once_per_refresh_bucket() -> None:
    repository = InMemoryOperationalRepository()
    await repository.create_watch(watch())
    scheduler = IncidentWatchScheduler(repository)

    assert await scheduler.enqueue_due(now=NOW) == 1
    assert await scheduler.enqueue_due(now=NOW) == 0
    queued = next(iter(repository.jobs.values()))
    assert queued.source_id == "incident-watch-refresh"
    assert queued.canonical_request_identity == watch().watch_id


@pytest.mark.asyncio
async def test_watch_worker_retries_provider_failure_and_completes_success() -> None:
    class Queue(InMemoryOperationalRepository):
        completed_at: datetime | None = None

        async def complete(self, job_id, *, completed_at, fencing_token=None):
            await super().complete(
                job_id, completed_at=completed_at, fencing_token=fencing_token
            )
            self.completed_at = completed_at

    repository = Queue()
    await repository.create_watch(watch())
    await IncidentWatchScheduler(repository).enqueue_due(now=NOW)

    class Refresh:
        calls = 0

        async def execute(self, watch_id: str):
            nonlocal current
            self.calls += 1
            assert watch_id == watch().watch_id
            current += timedelta(seconds=45)
            if self.calls == 1:
                raise IncidentWatchRefreshRetryableError("provider timeout")
            return object()

    refresh = Refresh()
    current = NOW
    worker = IncidentWatchWorker(repository, refresh, clock=lambda: current)

    first = await worker.run_once("worker-1")
    assert first is not None
    failed = repository.jobs[first.job_id]
    assert failed.status is IngestJobStatus.RETRY
    assert failed.last_failed_at == current
    assert failed.scheduled_for == current + timedelta(seconds=2)
    assert await worker.run_once("worker-1") is None
    current += timedelta(seconds=2)
    second = await worker.run_once("worker-1")
    assert second is not None
    assert repository.jobs[first.job_id].status is IngestJobStatus.SUCCEEDED
    assert repository.completed_at == current
    assert refresh.calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("renewal_outcome", ["renewed", "lost", "storage_error"])
async def test_watch_worker_keeps_running_only_while_its_lease_is_renewed(
    renewal_outcome: str,
) -> None:
    renewal = asyncio.Event()
    release = asyncio.Event()
    stopped = asyncio.Event()

    class Queue(InMemoryOperationalRepository):
        async def renew(
            self, job_id, *, worker_id, fencing_token, now, lease_seconds=300
        ):
            renewal.set()
            if renewal_outcome == "storage_error":
                raise OSError("Fixture queue is unavailable")
            return renewal_outcome == "renewed" and await super().renew(
                job_id,
                worker_id=worker_id,
                fencing_token=fencing_token,
                now=now,
                lease_seconds=lease_seconds,
            )

    class Refresh:
        async def execute(self, watch_id: str) -> None:
            try:
                await release.wait()
            finally:
                stopped.set()

    repository = Queue()
    await repository.create_watch(watch())
    await IncidentWatchScheduler(repository).enqueue_due(now=NOW)
    current = NOW
    worker = IncidentWatchWorker(
        repository, Refresh(), clock=lambda: current, lease_seconds=1
    )
    running = asyncio.create_task(worker.run_once("worker-1"))
    try:
        await asyncio.sleep(0)
        current += timedelta(milliseconds=400)
        await asyncio.wait_for(renewal.wait(), timeout=2)
        if renewal_outcome == "renewed":
            assert (
                await repository.claim("worker-2", now=NOW + timedelta(seconds=1))
                is None
            )
            release.set()
        if renewal_outcome == "storage_error":
            with pytest.raises(OSError, match="Fixture queue is unavailable"):
                await asyncio.wait_for(asyncio.shield(running), timeout=2)
        else:
            assert await asyncio.wait_for(asyncio.shield(running), timeout=2)
        assert stopped.is_set()
        saved = next(iter(repository.jobs.values()))
        if renewal_outcome == "renewed":
            assert saved.status is IngestJobStatus.SUCCEEDED
        else:
            assert saved.status is IngestJobStatus.RUNNING
            reclaimed = await repository.claim(
                "worker-2", now=NOW + timedelta(seconds=1)
            )
            assert reclaimed and reclaimed.fencing_token > saved.fencing_token
    finally:
        release.set()
        await asyncio.gather(running, return_exceptions=True)
