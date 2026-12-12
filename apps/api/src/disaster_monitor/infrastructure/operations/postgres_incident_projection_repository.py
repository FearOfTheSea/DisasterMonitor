"""PostgreSQL persistence for the latest incident projection snapshots."""

from __future__ import annotations

from typing import Any

from disaster_monitor.application.ports.incident_projection import (
    IncidentProjectionRecord,
)
from disaster_monitor.infrastructure.operations.postgres_repository_base import (
    PostgresRepositoryBase,
)


class PostgresIncidentProjectionRepository(PostgresRepositoryBase):
    """Persist idempotent incident projection versions and their payloads."""

    async def append_incident_projection(
        self, projection: IncidentProjectionRecord
    ) -> bool:
        return await self._insert(
            """
            INSERT INTO incident_projection(
                projection_id, snapshot_version, retrieved_at,
                created_at, payload
            ) VALUES (%s,%s,%s,%s,%s::jsonb)
            ON CONFLICT (projection_id) DO NOTHING
            """,
            (
                projection.projection_id,
                projection.snapshot_version,
                projection.retrieved_at,
                projection.created_at,
                projection.payload_json,
            ),
        )

    async def latest_incident_projection(
        self,
    ) -> IncidentProjectionRecord | None:
        row = await self._fetchone(
            """
            SELECT projection_id, snapshot_version, retrieved_at,
                   created_at, payload::text AS payload_json
            FROM incident_projection
            ORDER BY retrieved_at DESC, projection_id DESC
            LIMIT 1
            """
        )
        return None if row is None else incident_projection_from_row(row)


def incident_projection_from_row(row: dict[str, Any]) -> IncidentProjectionRecord:
    """Map one incident projection row at the persistence boundary."""
    return IncidentProjectionRecord(
        projection_id=str(row["projection_id"]),
        snapshot_version=str(row["snapshot_version"]),
        retrieved_at=row["retrieved_at"],
        created_at=row["created_at"],
        payload_json=str(row["payload_json"]),
    )
