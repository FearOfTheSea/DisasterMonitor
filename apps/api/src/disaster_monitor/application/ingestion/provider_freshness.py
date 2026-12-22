"""Provider freshness policy and application-facing calculation."""

from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from itertools import takewhile

from disaster_monitor.application.ingestion.failure_policy import (
    NEWS_COVERAGE_INCOMPLETE,
)
from disaster_monitor.application.ports.incident_projection import (
    IncidentProjectionReader,
)
from disaster_monitor.application.ports.provider_status import (
    ProviderActivity,
    ProviderStatusReader,
)
from disaster_monitor.domain.operations import (
    IngestJobStatus,
    ProviderAttempt,
    ProviderAttemptOutcome,
    ProviderFreshness,
    freshness_for,
)

DEFAULT_PROVIDER_FRESHNESS_EXPECTATIONS: Mapping[str, timedelta] = {
    "usgs-earthquakes": timedelta(minutes=15),
    "gdacs-tropical-cyclones": timedelta(hours=1),
}
DEFAULT_UNMEASURED_PROVIDER_FRESHNESS = timedelta(hours=1)
_HISTORY_LIMIT = 100
_FAILED_ATTEMPT_OUTCOMES = {
    ProviderAttemptOutcome.FAILED,
    ProviderAttemptOutcome.INCOMPLETE,
}
_FAILED_JOB_STATUSES = {IngestJobStatus.RETRY, IngestJobStatus.DEAD_LETTER}


class ProviderFreshnessService:
    """Calculate source freshness against application-owned expectations."""

    def __init__(
        self,
        repository: ProviderStatusReader,
        *,
        projections: IncidentProjectionReader | None = None,
        expectations: Mapping[str, timedelta] = (
            DEFAULT_PROVIDER_FRESHNESS_EXPECTATIONS
        ),
        source_ids: Iterable[str] = (),
        news_source_ids: Iterable[str] = (),
        unconfigured_source_ids: Iterable[str] = (),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._repository = repository
        self._projections = projections
        self._expectations = dict(expectations)
        for source_id in source_ids:
            if source_id.strip():
                self._expectations.setdefault(
                    source_id, DEFAULT_UNMEASURED_PROVIDER_FRESHNESS
                )
        self._news_sources = set(news_source_ids)
        for source_id in self._news_sources:
            self._expectations.setdefault(source_id, timedelta(minutes=30))
        self._clock = clock
        self._unconfigured_source_ids = set(unconfigured_source_ids)

    async def list(self) -> tuple[ProviderFreshness, ...]:
        now = self._clock()
        if now.tzinfo is None:
            raise ValueError("Provider freshness time must be timezone-aware.")
        projection_age: int | None = None
        if self._projections is not None:
            projection = await self._projections.latest_incident_projection()
            if projection is not None:
                projection_age = _elapsed_seconds(now, projection.retrieved_at)
        sources = sorted(self._expectations.items())
        activity = await self._repository.read_provider_activity(
            tuple(source_id for source_id, _ in sources), history_limit=_HISTORY_LIMIT
        )
        return tuple(
            _freshness_from_activity(
                activity[source_id],
                source_id=source_id,
                now=now,
                expected_freshness=expected,
                projection_age=projection_age,
                configured=source_id not in self._unconfigured_source_ids,
                news_feed=source_id in self._news_sources,
            )
            for source_id, expected in sources
        )


def _freshness_from_activity(
    activity: ProviderActivity,
    *,
    source_id: str,
    now: datetime,
    expected_freshness: timedelta,
    projection_age: int | None,
    configured: bool,
    news_feed: bool,
) -> ProviderFreshness:
    last_attempt = activity.attempts[0] if activity.attempts else None
    jobs = activity.jobs
    last_scan_at = None
    if news_feed:
        jobs = tuple(job for job in jobs if job.status is not IngestJobStatus.QUEUED)
        last_scan_at = next(
            (
                job.completed_at
                for job in jobs
                if job.status is IngestJobStatus.SUCCEEDED and job.completed_at
            ),
            None,
        )
    last_job = jobs[0] if jobs else None
    active_attempts: tuple[ProviderAttempt, ...] = ()
    if last_attempt is None:
        consecutive_failures = sum(
            1 for _ in takewhile(lambda job: job.status in _FAILED_JOB_STATUSES, jobs)
        )
        last_attempt_at = last_job.occurred_at if last_job is not None else None
        latest_error_code = (
            last_job.last_error_code if last_job and consecutive_failures else None
        )
    else:
        last_attempt_at = last_attempt.attempted_at
        if last_attempt.outcome in _FAILED_ATTEMPT_OUTCOMES:
            active_attempts = tuple(
                takewhile(
                    lambda attempt: attempt.outcome in _FAILED_ATTEMPT_OUTCOMES,
                    activity.attempts,
                )
            )
            consecutive_failures = len(active_attempts)
            latest_error_code = last_attempt.reason_code
        else:
            active_attempts = (last_attempt,)
            consecutive_failures = 0
            latest_error_code = None

    snapshot = activity.snapshot
    snapshot_publication = snapshot.published_at if snapshot is not None else None
    published_at = snapshot_publication or (
        last_attempt.published_at if last_attempt is not None else None
    )
    return freshness_for(
        source_id=source_id,
        now=now,
        expected_freshness=expected_freshness,
        last_attempt_at=last_attempt_at,
        last_snapshot=snapshot,
        last_scan_at=last_scan_at,
        consecutive_failures=consecutive_failures,
        latest_error_code=latest_error_code,
        source_publication_age_seconds=(
            _elapsed_seconds(now, published_at) if published_at is not None else None
        ),
        retrieval_lag_seconds=(
            _elapsed_seconds(snapshot.retrieved_at, snapshot_publication)
            if snapshot is not None and snapshot_publication is not None
            else None
        ),
        parse_failures=sum(attempt.parse_failure for attempt in active_attempts),
        admission_failures=sum(
            attempt.admission_failure for attempt in active_attempts
        ),
        truncated=any(attempt.truncated for attempt in active_attempts)
        or any(
            job.last_error_code == NEWS_COVERAGE_INCOMPLETE
            and now - timedelta(days=1) <= job.occurred_at <= now
            for job in activity.jobs
        ),
        hazard=next(
            (
                attempt.hazard
                for attempt in active_attempts
                if attempt.hazard is not None
            ),
            None,
        ),
        stale_projection_age_seconds=projection_age,
        configured=configured,
    )


def _elapsed_seconds(later: datetime, earlier: datetime) -> int:
    return max(0, int((later - earlier).total_seconds()))
