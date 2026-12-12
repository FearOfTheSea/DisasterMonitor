"""PostgreSQL persistence for versioned ground-imagery request metadata."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from disaster_monitor.application.ground_imagery.models import GroundImageryRequest
from disaster_monitor.application.ports.ground_imagery.repository import (
    GroundImageryRequestStore,
)
from disaster_monitor.application.ports.ground_imagery.selection_identity import (
    selected_observations,
)
from disaster_monitor.infrastructure.ground_imagery.repository_codec import (
    request_from_document,
    request_to_document,
)
from disaster_monitor.infrastructure.operations.postgres_repository_base import (
    PostgresRepository,
)


class GroundImageryPersistenceError(RuntimeError):
    """Durable imagery metadata could not be read or written safely."""


class PostgresGroundImageryRequestStore(PostgresRepository, GroundImageryRequestStore):
    """Persist the current request version while preserving immutable payloads.

    The complete typed request is retained in JSONB for forward-compatible
    reconstruction. Indexed columns support operational queries without making
    provider metadata or geometry part of the application model's SQL shape.
    Historical region, selection, observation, job, and artifact rows are
    written by the durable workflow in later stages; this store never mutates
    a request to an older version.
    """

    durable = True

    async def get_request(self, request_id: str) -> GroundImageryRequest | None:
        row = await self._fetchone(
            "SELECT payload FROM imagery_requests WHERE request_id = %s",
            (request_id,),
        )
        if row is None:
            return None
        return _decode_request(row["payload"])

    async def list_requests(self) -> tuple[GroundImageryRequest, ...]:
        rows = await self._fetchall(
            "SELECT payload FROM imagery_requests "
            "ORDER BY updated_at DESC, request_id DESC"
        )
        return tuple(_decode_request(row["payload"]) for row in rows)

    async def get_request_for_selection(
        self, selection_id_value: str
    ) -> GroundImageryRequest | None:
        row = await self._fetchone(
            """
            SELECT requests.payload
            FROM imagery_selections AS selections
            JOIN imagery_requests AS requests
              ON requests.request_id = selections.request_id
            WHERE selections.selection_id = %s
            """,
            (selection_id_value,),
        )
        if row is None:
            return None
        return _decode_request(row["payload"])

    async def save_request(self, request: GroundImageryRequest) -> None:
        document = request_to_document(request)
        async with self._transaction() as cursor:
            await cursor.execute(
                """
                INSERT INTO imagery_requests(
                    request_id, incident_id, owner_scope, request_version,
                    reference_time, state, payload, created_at, updated_at
                ) VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s)
                ON CONFLICT (request_id) DO UPDATE SET
                    incident_id=EXCLUDED.incident_id,
                    owner_scope=EXCLUDED.owner_scope,
                    request_version=EXCLUDED.request_version,
                    reference_time=EXCLUDED.reference_time,
                    state=EXCLUDED.state,
                    payload=EXCLUDED.payload,
                    updated_at=EXCLUDED.updated_at
                WHERE EXCLUDED.request_version >= imagery_requests.request_version
                RETURNING request_id
                """,
                (
                    request.request_id,
                    request.incident_id,
                    request.owner_scope,
                    request.request_version,
                    request.reference_time,
                    request.state.value,
                    json.dumps(document, separators=(",", ":")),
                    request.created_at,
                    request.updated_at,
                ),
            )
            if await cursor.fetchone() is None:
                return
            region = request.region_resolution.region
            if region is not None:
                region_document = document["region_resolution"]["region"]
                await cursor.execute(
                    """
                    INSERT INTO imagery_regions(
                        request_id, region_version, region_id, geometry_hash,
                        association, core_geometry, inspection_geometry, payload,
                        created_at
                    ) VALUES (%s,%s,%s,%s,%s,
                              ST_SetSRID(ST_GeomFromGeoJSON(%s),4326),
                              ST_SetSRID(ST_GeomFromGeoJSON(%s),4326),%s::jsonb,%s)
                    ON CONFLICT (request_id, region_version) DO UPDATE SET
                        region_id=EXCLUDED.region_id,
                        geometry_hash=EXCLUDED.geometry_hash,
                        association=EXCLUDED.association,
                        core_geometry=EXCLUDED.core_geometry,
                        inspection_geometry=EXCLUDED.inspection_geometry,
                        payload=EXCLUDED.payload
                    """,
                    (
                        request.request_id,
                        region.version,
                        region.region_id,
                        region.geometry_hash,
                        region.association.value,
                        json.dumps(region_document["core"], separators=(",", ":")),
                        json.dumps(
                            region_document["inspection"], separators=(",", ":")
                        ),
                        json.dumps(region_document, separators=(",", ":")),
                        request.created_at,
                    ),
                )
            await cursor.execute(
                """
                INSERT INTO imagery_time_plans(
                    request_id, request_version, policy_version, payload, created_at
                ) VALUES (%s,%s,%s,%s::jsonb,%s)
                ON CONFLICT (request_id, request_version) DO UPDATE SET
                    policy_version=EXCLUDED.policy_version,
                    payload=EXCLUDED.payload
                """,
                (
                    request.request_id,
                    request.request_version,
                    request.temporal_plan.policy_version,
                    json.dumps(document["temporal_plan"], separators=(",", ":")),
                    request.created_at,
                ),
            )
            for observation, observation_document in zip(
                request.candidates, document["candidates"], strict=True
            ):
                await cursor.execute(
                    """
                    INSERT INTO imagery_observations(
                        request_id, request_version, observation_id, sensor,
                        provider, product_id, revision, capture_start, capture_end,
                        footprint, payload, created_at
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,
                              ST_SetSRID(ST_GeomFromGeoJSON(%s),4326),%s::jsonb,%s)
                    ON CONFLICT (request_id, request_version, observation_id)
                    DO UPDATE SET
                        provider=EXCLUDED.provider,
                        product_id=EXCLUDED.product_id,
                        revision=EXCLUDED.revision,
                        capture_start=EXCLUDED.capture_start,
                        capture_end=EXCLUDED.capture_end,
                        footprint=EXCLUDED.footprint,
                        payload=EXCLUDED.payload
                    """,
                    (
                        request.request_id,
                        request.request_version,
                        observation.observation_id,
                        observation.sensor.value,
                        observation.identity.provider,
                        observation.identity.product_id,
                        observation.identity.revision,
                        observation.capture.start,
                        observation.capture.end,
                        json.dumps(
                            observation_document["footprint"], separators=(",", ":")
                        ),
                        json.dumps(observation_document, separators=(",", ":")),
                        request.created_at,
                    ),
                )
            for (
                selection_key,
                sensor,
                outcome,
                selected_observation,
            ) in selected_observations(request):
                await cursor.execute(
                    """
                    INSERT INTO imagery_selections(
                        selection_id, request_id, request_version,
                        sensor, temporal_role, observation_id,
                        pinned, payload
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
                    ON CONFLICT (selection_id) DO UPDATE SET
                        request_id=EXCLUDED.request_id,
                        request_version=EXCLUDED.request_version,
                        sensor=EXCLUDED.sensor,
                        temporal_role=EXCLUDED.temporal_role,
                        observation_id=EXCLUDED.observation_id,
                        payload=EXCLUDED.payload
                    WHERE EXCLUDED.request_version >=
                        imagery_selections.request_version
                    """,
                    (
                        selection_key,
                        request.request_id,
                        request.request_version,
                        sensor.value,
                        outcome.role.value,
                        selected_observation.observation_id,
                        False,
                        json.dumps(
                            {
                                "selection_id": selection_key,
                                "request_id": request.request_id,
                                "request_version": request.request_version,
                                "sensor": sensor.value,
                                "role": outcome.role.value,
                                "observation_id": (selected_observation.observation_id),
                                "reason": outcome.reason.value,
                            },
                            separators=(",", ":"),
                        ),
                    ),
                )
            for artifact, artifact_document in zip(
                request.artifacts, document["artifacts"], strict=True
            ):
                await cursor.execute(
                    """
                    INSERT INTO imagery_artifacts(
                        artifact_id, request_id, selection_id, storage_key,
                        content_type, sha256, byte_count, grid, manifest,
                        created_at
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s)
                    ON CONFLICT (artifact_id) DO NOTHING
                    """,
                    (
                        artifact.artifact_id,
                        request.request_id,
                        artifact.selection_id,
                        artifact.storage_key,
                        artifact.content_type,
                        artifact.sha256,
                        artifact.byte_count,
                        json.dumps(artifact_document["grid"], separators=(",", ":")),
                        json.dumps(
                            {
                                "source_product_ids": list(artifact.source_product_ids),
                                "request_version": request.request_version,
                            },
                            separators=(",", ":"),
                        ),
                        artifact.created_at,
                    ),
                )

            await cursor.execute(
                """
                INSERT INTO imagery_watches(
                    watch_id, request_id, enabled, interval_seconds,
                    next_check_at, end_policy, created_at, updated_at
                ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (request_id) DO UPDATE SET
                    enabled=EXCLUDED.enabled,
                    interval_seconds=EXCLUDED.interval_seconds,
                    next_check_at=EXCLUDED.next_check_at,
                    updated_at=EXCLUDED.updated_at
                """,
                (
                    request.request_id,
                    request.request_id,
                    request.watch_enabled,
                    request.watch_interval_seconds or 3_600,
                    request.next_check_at,
                    "source_reported_end",
                    request.created_at,
                    request.updated_at,
                ),
            )

    async def claim_due_watch(self, *, now: datetime) -> str | None:
        """Advance one due watch atomically across worker processes."""
        async with self._dict_transaction() as cursor:
            await cursor.execute(
                """
                SELECT request_id, interval_seconds
                FROM imagery_watches
                WHERE enabled = true AND next_check_at <= %s
                ORDER BY next_check_at, watch_id
                FOR UPDATE SKIP LOCKED
                LIMIT 1
                """,
                (now,),
            )
            row: dict[str, Any] | None = await cursor.fetchone()
            if row is None:
                return None
            request_id = str(row["request_id"])
            next_check = now + timedelta(seconds=int(row["interval_seconds"]))
            await cursor.execute(
                """
                UPDATE imagery_watches
                SET next_check_at = %s, last_checked_at = %s, updated_at = %s
                WHERE request_id = %s
                """,
                (next_check, now, now, request_id),
            )
            await cursor.execute(
                """
                UPDATE imagery_requests
                SET payload = jsonb_set(payload, '{next_check_at}', %s::jsonb),
                    updated_at = %s
                WHERE request_id = %s
                """,
                (json.dumps(next_check.isoformat()), now, request_id),
            )
            return request_id

    async def aclose(self) -> None:
        return None


def _decode_request(payload: object) -> GroundImageryRequest:
    try:
        return request_from_document(payload)
    except (TypeError, ValueError, KeyError) as error:
        raise GroundImageryPersistenceError(
            "Stored ground-imagery request metadata is invalid."
        ) from error
