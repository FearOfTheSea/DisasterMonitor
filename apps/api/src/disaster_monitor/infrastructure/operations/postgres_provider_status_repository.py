"""PostgreSQL persistence for provider attempts and freshness diagnostics."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any, cast

from psycopg import AsyncCursor, IsolationLevel
from psycopg.rows import dict_row

from disaster_monitor.application.ports.provider_status import (
    ProviderActivity,
    ProviderJobStatus,
)
from disaster_monitor.domain.operations import (
    IngestJobStatus,
    ProviderAttempt,
    ProviderAttemptOutcome,
)
from disaster_monitor.infrastructure.operations.postgres_ingestion_evidence import (
    source_snapshot_from_row,
)
from disaster_monitor.infrastructure.operations.postgres_repository_base import (
    PostgresRepositoryBase,
)


class PostgresProviderStatusRepository(PostgresRepositoryBase):
    """Persist attempts and read bounded provider activity."""

    async def record_provider_attempt(self, attempt: ProviderAttempt) -> None:
        await self._execute(
            """
            INSERT INTO provider_attempt(
                source_id, attempted_at, outcome, reason_code,
                retryable, http_status, records_seen, published_at,
                parse_failure, admission_failure, truncated, hazard
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """,
            (
                attempt.source_id,
                attempt.attempted_at,
                attempt.outcome.value,
                attempt.reason_code,
                attempt.retryable,
                attempt.http_status,
                attempt.records_seen,
                attempt.published_at,
                attempt.parse_failure,
                attempt.admission_failure,
                attempt.truncated,
                attempt.hazard,
            ),
        )

    async def provider_attempts(
        self, *, source_id: str, limit: int = 100
    ) -> tuple[ProviderAttempt, ...]:
        if not 1 <= limit <= 500:
            raise ValueError(
                "Provider attempt history limit must be between 1 and 500."
            )
        async with self._dict_transaction() as cursor:
            attempts = await _read_attempts(cursor, [source_id], limit)
        return tuple(attempts.get(source_id, ()))

    async def read_provider_activity(
        self, source_ids: tuple[str, ...], *, history_limit: int
    ) -> dict[str, ProviderActivity]:
        if not 1 <= history_limit <= 500:
            raise ValueError(
                "Provider attempt history limit must be between 1 and 500."
            )
        if not source_ids:
            return {}
        selected = list(dict.fromkeys(source_ids))
        async with await self._connection() as connection:
            await connection.set_isolation_level(IsolationLevel.REPEATABLE_READ)
            await connection.set_read_only(True)
            async with connection.cursor(row_factory=dict_row) as cursor:
                await cursor.execute(
                    """
                    SELECT snapshot.*
                    FROM unnest(%s::text[]) AS requested(source_id)
                    CROSS JOIN LATERAL (
                        SELECT * FROM source_snapshot
                        WHERE source_id = requested.source_id
                        ORDER BY retrieved_at DESC, snapshot_id DESC
                        LIMIT 1
                    ) AS snapshot
                    """,
                    (selected,),
                )
                snapshot_rows = await cursor.fetchall()
                attempts = await _read_attempts(cursor, selected, history_limit)
                jobs = await _read_jobs(cursor, selected, history_limit)
        snapshots = {
            str(row["source_id"]): source_snapshot_from_row(row)
            for row in snapshot_rows
        }
        return {
            source_id: ProviderActivity(
                snapshots.get(source_id),
                tuple(attempts.get(source_id, ())),
                tuple(jobs.get(source_id, ())),
            )
            for source_id in selected
        }


async def _read_attempts(
    cursor: AsyncCursor[dict[str, Any]], source_ids: list[str], limit: int
) -> dict[str, list[ProviderAttempt]]:
    await cursor.execute(
        """
        SELECT attempt.*
        FROM unnest(%s::text[]) AS requested(source_id)
        CROSS JOIN LATERAL (
            SELECT source_id, attempted_at, attempt_id, outcome, reason_code,
                   retryable, http_status, records_seen, published_at,
                   parse_failure, admission_failure, truncated, hazard
            FROM provider_attempt
            WHERE source_id = requested.source_id
            ORDER BY attempted_at DESC, attempt_id DESC
            LIMIT %s
        ) AS attempt
        ORDER BY attempt.source_id, attempt.attempted_at DESC, attempt.attempt_id DESC
        """,
        (source_ids, limit),
    )
    attempts: dict[str, list[ProviderAttempt]] = defaultdict(list)
    for row in await cursor.fetchall():
        attempts[str(row["source_id"])].append(provider_attempt_from_row(row))
    return attempts


async def _read_jobs(
    cursor: AsyncCursor[dict[str, Any]], source_ids: list[str], limit: int
) -> dict[str, list[ProviderJobStatus]]:
    await cursor.execute(
        """
        WITH activity AS (
            SELECT source_id, job_id, status, last_error_code, completed_at,
                   COALESCE(claimed_at, completed_at, last_failed_at, created_at)
                       AS occurred_at
            FROM ingest_job WHERE source_id = ANY(%s)
        )
        SELECT source_id, occurred_at, status, last_error_code, completed_at
        FROM (
            SELECT *, row_number() OVER (
                PARTITION BY source_id ORDER BY occurred_at DESC, job_id DESC
            ) AS position
            FROM activity
        ) AS ranked
        WHERE position <= %s
        ORDER BY source_id, position
        """,
        (source_ids, limit),
    )
    jobs: dict[str, list[ProviderJobStatus]] = defaultdict(list)
    for row in await cursor.fetchall():
        jobs[str(row["source_id"])].append(
            ProviderJobStatus(
                cast(datetime, row["occurred_at"]),
                IngestJobStatus(row["status"]),
                cast(str | None, row["last_error_code"]),
                cast(datetime | None, row["completed_at"]),
            )
        )
    return jobs


def provider_attempt_from_row(row: dict[str, Any]) -> ProviderAttempt:
    """Map one provider-attempt row at the provider-status boundary."""
    return ProviderAttempt(
        source_id=str(row["source_id"]),
        attempted_at=cast(datetime, row["attempted_at"]),
        outcome=ProviderAttemptOutcome(str(row["outcome"])),
        reason_code=(
            str(row["reason_code"]) if row["reason_code"] is not None else None
        ),
        retryable=bool(row["retryable"]),
        http_status=(
            int(row["http_status"]) if row["http_status"] is not None else None
        ),
        records_seen=int(row["records_seen"]),
        published_at=cast(datetime | None, row.get("published_at")),
        parse_failure=bool(row.get("parse_failure", False)),
        admission_failure=bool(row.get("admission_failure", False)),
        truncated=bool(row.get("truncated", False)),
        hazard=cast(str | None, row.get("hazard")),
    )
