"""At-least-once ingestion, immutable snapshots, and bounded worker policy."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from functools import partial
from typing import Protocol

from disaster_monitor.application.incidents.refresh_incident_watch import (
    IncidentWatchRefreshNotFoundError,
)
from disaster_monitor.application.ingestion.failure_policy import (
    SCHEDULED_REQUEST_NOT_REGISTERED_ERROR_CODE,
)
from disaster_monitor.application.ingestion.jobs import (
    execute_claimed_job,
    record_terminal_failure,
    scheduled_job,
)
from disaster_monitor.application.ingestion.news_jobs import NewsFeedScheduler
from disaster_monitor.application.ingestion.projection_jobs import (
    IncidentProjectionRefresher,
    WorldwideIncidentProjectionScheduler,
)
from disaster_monitor.application.ports.ingest_jobs import IngestJobQueue
from disaster_monitor.domain.incident_watch import IncidentWatch
from disaster_monitor.domain.operations import (
    IngestJob,
)


class IncidentWatchRefresher(Protocol):
    async def execute(self, watch_id: str) -> object: ...


class NewsFeedRefresher(Protocol):
    async def refresh(self, *, scheduled_since: datetime) -> object: ...


class IncidentWatchQueueStore(Protocol):
    async def due_watches(self, *, now: datetime) -> tuple[IncidentWatch, ...]: ...

    async def enqueue(self, job: IngestJob) -> bool: ...


class IncidentWatchScheduler:
    """Enqueue due enabled watches into the existing operational queue."""

    source_id = "incident-watch-refresh"

    def __init__(self, store: IncidentWatchQueueStore) -> None:
        self._store = store

    async def enqueue_due(self, *, now: datetime) -> int:
        if now.tzinfo is None:
            raise ValueError("Scheduler time must be timezone-aware.")
        created = 0
        for watch in await self._store.due_watches(now=now):
            job = scheduled_job(
                source_id=self.source_id,
                request_identity=watch.watch_id,
                scheduled_for=watch.next_refresh_at,
            )
            created += int(await self._store.enqueue(job))
        return created


class IncidentWatchWorker:
    """Dispatch claimed queue jobs to deterministic incident-watch refreshes."""

    def __init__(
        self,
        repository: IngestJobQueue,
        refresher: IncidentWatchRefresher,
        *,
        projection_refresher: IncidentProjectionRefresher | None = None,
        news_refreshers: Mapping[str, NewsFeedRefresher] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        lease_seconds: int = 300,
    ) -> None:
        self._repository = repository
        self._refresher = refresher
        self._projection_refresher = projection_refresher
        self._news_refreshers = dict(news_refreshers or {})
        self._clock = clock
        self._lease_seconds = lease_seconds

    async def run_once(self, worker_id: str) -> IngestJob | None:
        job = await self._repository.claim(
            worker_id, now=self._clock(), lease_seconds=self._lease_seconds
        )
        if job is None:
            return None
        work: Callable[[], Awaitable[object]]
        if job.source_id == WorldwideIncidentProjectionScheduler.source_id:
            if self._projection_refresher is None:
                await record_terminal_failure(
                    self._repository,
                    job,
                    failed_at=self._clock(),
                    error_code="projection_refresher_not_registered",
                )
                return job
            work = self._projection_refresher.refresh
        elif (news_refresher := self._news_refreshers.get(job.source_id)) is not None:
            work = partial(self._refresh_news, job, news_refresher)
        elif job.source_id == IncidentWatchScheduler.source_id:
            work = partial(self._refresh_watch, job.canonical_request_identity)
        else:
            await record_terminal_failure(
                self._repository,
                job,
                failed_at=self._clock(),
                error_code=SCHEDULED_REQUEST_NOT_REGISTERED_ERROR_CODE,
            )
            return job
        await execute_claimed_job(
            self._repository,
            job,
            worker_id=worker_id,
            clock=self._clock,
            lease_seconds=self._lease_seconds,
            work=work,
        )
        return job

    async def _refresh_news(self, job: IngestJob, refresher: NewsFeedRefresher) -> None:
        # Retries move scheduled_for. The original bucket remains in created_at.
        previous = await self._repository.previous_schedule(job)
        await refresher.refresh(
            scheduled_since=previous or job.created_at - NewsFeedScheduler.interval
        )

    async def _refresh_watch(self, watch_id: str) -> None:
        try:
            await self._refresher.execute(watch_id)
        except IncidentWatchRefreshNotFoundError:
            return
