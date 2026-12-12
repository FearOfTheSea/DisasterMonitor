"""At-least-once ingestion, immutable snapshots, and bounded worker policy."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from disaster_monitor.application.disaster import DisasterQuery, DisasterReport
from disaster_monitor.application.evidence.snapshot_persistence import (
    SnapshotPersistenceService,
)
from disaster_monitor.application.ingestion.failure_policy import (
    SCHEDULED_REQUEST_NOT_REGISTERED_ERROR_CODE,
    SOURCE_NOT_REGISTERED_ERROR_CODE,
    classify_ingestion_failure,
    terminal_failure,
)
from disaster_monitor.application.ports.ingest_jobs import (
    IngestJobLeaseLostError,
    IngestJobQueue,
)
from disaster_monitor.application.ports.provider_budget import ProviderBudgetLedger
from disaster_monitor.application.ports.source_payload import (
    SourcePayloadAcquirer,
)
from disaster_monitor.domain.operations import (
    IngestJob,
    IngestJobStatus,
)

_LOGGER = logging.getLogger(__name__)


class ScheduledDisasterInvestigator(Protocol):
    """Execute one deterministic, source-bounded disaster investigation."""

    async def execute(self, query: DisasterQuery) -> DisasterReport: ...


@dataclass(frozen=True, slots=True)
class ScheduledInvestigation:
    """One allowlisted recurring query; it carries no action authority."""

    source_id: str
    request_identity: str
    query: DisasterQuery
    interval: timedelta


class IngestionScheduler:
    """Enqueue one idempotent job per recurring-task time bucket."""

    def __init__(
        self,
        repository: IngestJobQueue,
        tasks: tuple[ScheduledInvestigation, ...],
    ) -> None:
        self._repository = repository
        self._tasks = tasks

    async def enqueue_due(self, *, now: datetime) -> int:
        if now.tzinfo is None:
            raise ValueError("Scheduler time must be timezone-aware.")
        created = 0
        for task in self._tasks:
            seconds = int(task.interval.total_seconds())
            if seconds < 60:
                raise ValueError(
                    "Scheduled ingestion intervals must be at least one minute."
                )
            bucket = int(now.timestamp()) // seconds * seconds
            scheduled_for = datetime.fromtimestamp(bucket, tz=UTC)
            job = scheduled_job(
                source_id=task.source_id,
                request_identity=task.request_identity,
                scheduled_for=scheduled_for,
            )
            created += int(await self._repository.enqueue(job))
        return created


class ScheduledInvestigationWorker:
    """Run queued investigations with retry/dead-letter semantics."""

    def __init__(
        self,
        repository: IngestJobQueue,
        investigator: ScheduledDisasterInvestigator,
        tasks: tuple[ScheduledInvestigation, ...],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        lease_seconds: int = 300,
    ) -> None:
        self._repository = repository
        self._investigator = investigator
        self._queries = {task.request_identity: task.query for task in tasks}
        if len(self._queries) != len(tasks):
            raise ValueError("Scheduled request identities must be unique.")
        self._clock = clock
        self._lease_seconds = lease_seconds

    async def run_once(self, worker_id: str) -> IngestJob | None:
        now = self._clock()
        job = await self._repository.claim(
            worker_id, now=now, lease_seconds=self._lease_seconds
        )
        if job is None:
            return None
        query = self._queries.get(job.canonical_request_identity)
        if query is None:
            await record_terminal_failure(
                self._repository,
                job,
                failed_at=self._clock(),
                error_code=SCHEDULED_REQUEST_NOT_REGISTERED_ERROR_CODE,
            )
            return job

        async def execute() -> None:
            await self._investigator.execute(query)

        await execute_claimed_job(
            self._repository,
            job,
            worker_id=worker_id,
            clock=self._clock,
            lease_seconds=self._lease_seconds,
            work=execute,
        )
        return job


def scheduled_job(
    *,
    source_id: str,
    request_identity: str,
    scheduled_for: datetime,
    max_attempts: int = 5,
) -> IngestJob:
    """Create a duplicate-safe recurring job identity for one schedule instant."""
    timestamp = scheduled_for.astimezone(UTC).isoformat()
    digest = hashlib.sha256(
        f"{source_id}|{request_identity}|{timestamp}".encode()
    ).hexdigest()[:24]
    return IngestJob(
        job_id=f"ingest-job:{digest}",
        source_id=source_id,
        canonical_request_identity=request_identity,
        scheduled_for=scheduled_for,
        status=IngestJobStatus.QUEUED,
        attempt_count=0,
        max_attempts=max_attempts,
        created_at=scheduled_for,
    )


class IngestionWorker:
    """Claim one durable job, persist evidence, and retry without duplicate state."""

    def __init__(
        self,
        repository: IngestJobQueue,
        persistence: SnapshotPersistenceService,
        acquirers: Mapping[str, SourcePayloadAcquirer],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        budget_ledger: ProviderBudgetLedger | None = None,
        provider_budget_limits: Mapping[str, int] | None = None,
        lease_seconds: int = 300,
    ) -> None:
        self._repository = repository
        self._persistence = persistence
        self._acquirers = dict(acquirers)
        self._clock = clock
        self._budget_ledger = budget_ledger
        self._provider_budget_limits = dict(provider_budget_limits or {})
        self._lease_seconds = lease_seconds

    async def run_once(self, worker_id: str) -> IngestJob | None:
        now = self._clock()
        job = await self._repository.claim(
            worker_id, now=now, lease_seconds=self._lease_seconds
        )
        if job is None:
            return None
        acquirer = self._acquirers.get(job.source_id)
        if acquirer is None:
            await record_terminal_failure(
                self._repository,
                job,
                failed_at=self._clock(),
                error_code=SOURCE_NOT_REGISTERED_ERROR_CODE,
            )
            return job

        async def acquire_and_persist() -> None:
            reservation = None
            budget_ledger = self._budget_ledger
            if budget_ledger is not None:
                reservation = await budget_ledger.reserve(
                    job.source_id,
                    worker_id=worker_id,
                    estimated_units=1,
                    limit_units=self._provider_budget_limits.get(job.source_id, 100),
                    now=self._clock(),
                )
            try:
                payload = await acquirer.acquire(job.canonical_request_identity)
                if payload.source_id != job.source_id:
                    raise ValueError(
                        "Acquirer source identity escaped its registration."
                    )
                await self._persistence.persist(payload)
            except (Exception, asyncio.CancelledError):
                if reservation is not None and budget_ledger is not None:
                    await budget_ledger.release(
                        reservation.reservation_id, now=self._clock()
                    )
                raise
            else:
                if reservation is not None and budget_ledger is not None:
                    await budget_ledger.settle(
                        reservation.reservation_id, actual_units=1, now=self._clock()
                    )

        await execute_claimed_job(
            self._repository,
            job,
            worker_id=worker_id,
            clock=self._clock,
            lease_seconds=self._lease_seconds,
            work=acquire_and_persist,
        )
        return job


async def execute_claimed_job(
    repository: IngestJobQueue,
    job: IngestJob,
    *,
    worker_id: str,
    clock: Callable[[], datetime],
    lease_seconds: int,
    work: Callable[[], Awaitable[object]],
) -> None:
    """Run an attempt while its queue lease can be renewed."""
    execution = asyncio.create_task(_run_job_attempt(repository, job, work, clock))
    renewal = asyncio.create_task(
        _renew_lease(repository, job, worker_id, clock, lease_seconds)
    )
    try:
        done, _ = await asyncio.wait(
            (execution, renewal), return_when=asyncio.FIRST_COMPLETED
        )
        await (execution if execution in done else renewal)
    except IngestJobLeaseLostError:
        _LOGGER.info("Ingestion job lease lost", extra={"job_id": job.job_id})
    finally:
        for task in (execution, renewal):
            if not task.done():
                task.cancel()
        await asyncio.gather(execution, renewal, return_exceptions=True)


async def _renew_lease(
    repository: IngestJobQueue,
    job: IngestJob,
    worker_id: str,
    clock: Callable[[], datetime],
    lease_seconds: int,
) -> None:
    interval = min(30.0, lease_seconds / 3)
    while True:
        await asyncio.sleep(interval)
        renewed = await repository.renew(
            job.job_id,
            worker_id=worker_id,
            fencing_token=job.fencing_token,
            now=clock(),
            lease_seconds=lease_seconds,
        )
        if not renewed:
            raise IngestJobLeaseLostError


async def _run_job_attempt(
    repository: IngestJobQueue,
    job: IngestJob,
    work: Callable[[], Awaitable[object]],
    clock: Callable[[], datetime],
) -> None:
    try:
        await work()
    except Exception as error:
        failed_at = clock()
        decision = classify_ingestion_failure(
            error, failed_at=failed_at, attempt_count=job.attempt_count
        )
        await repository.fail(
            job.job_id,
            failed_at=failed_at,
            error_code=decision.error_code,
            retry_at=decision.retry_at,
            fencing_token=job.fencing_token,
            error_detail=f"{type(error).__name__}: {error}",
        )
    else:
        await repository.complete(
            job.job_id, completed_at=clock(), fencing_token=job.fencing_token
        )


async def record_terminal_failure(
    repository: IngestJobQueue,
    job: IngestJob,
    *,
    failed_at: datetime,
    error_code: str,
) -> None:
    decision = terminal_failure(error_code)
    try:
        await repository.fail(
            job.job_id,
            failed_at=failed_at,
            error_code=decision.error_code,
            retry_at=decision.retry_at,
            fencing_token=job.fencing_token,
            error_detail="The scheduled identity is not registered by the worker.",
        )
    except IngestJobLeaseLostError:
        _LOGGER.info("Ingestion job lease lost", extra={"job_id": job.job_id})
