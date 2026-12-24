"""Operational status queries independent of the HTTP transport."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from disaster_monitor.application.incidents.projection_codec import (
    projection_to_snapshot,
)
from disaster_monitor.application.ingestion.projection_jobs import (
    WorldwideIncidentProjectionScheduler,
)
from disaster_monitor.application.ports.incident_projection import (
    IncidentProjectionReader,
)
from disaster_monitor.application.ports.ingest_jobs import JobStatusReader
from disaster_monitor.domain.operations import IngestJobStatus


class QueueStatusQuery:
    def __init__(self, reader: JobStatusReader) -> None:
        self._reader = reader

    async def execute(self) -> dict[IngestJobStatus, int]:
        return await self._reader.job_status_counts()


@dataclass(frozen=True, slots=True)
class MonitoringReadiness:
    status: Literal["ready", "degraded", "unavailable"]
    durable_storage: bool
    scheduler_worker_configured: bool
    projection_available: bool
    detail: str


class MonitoringReadinessQuery:
    def __init__(
        self,
        projections: IncidentProjectionReader,
        *,
        durable_storage: bool,
        scheduled_monitoring_enabled: bool,
    ) -> None:
        self._projections = projections
        self._durable_storage = durable_storage
        self._scheduled_monitoring_enabled = scheduled_monitoring_enabled

    @property
    def monitoring_available(self) -> bool:
        return self._durable_storage and self._scheduled_monitoring_enabled

    async def execute(self) -> MonitoringReadiness:
        if not self.monitoring_available:
            return MonitoringReadiness(
                status="degraded",
                durable_storage=self._durable_storage,
                scheduler_worker_configured=False,
                projection_available=False,
                detail=(
                    "Scheduled monitoring is unavailable. Durable operational storage "
                    "and explicitly configured scheduler/worker processes are "
                    "required. "
                    "Manual browsing and retained local records remain available."
                ),
            )
        try:
            projection = await self._projections.latest_incident_projection()
        except Exception:
            return MonitoringReadiness(
                status="unavailable",
                durable_storage=True,
                scheduler_worker_configured=True,
                projection_available=False,
                detail=(
                    "Durable operational storage is configured but could not be read; "
                    "scheduler/worker monitoring is unavailable."
                ),
            )
        if projection is None:
            return MonitoringReadiness(
                status="degraded",
                durable_storage=True,
                scheduler_worker_configured=True,
                projection_available=False,
                detail=(
                    "Durable storage is configured, but no incident projection "
                    "has been written by the worker yet."
                ),
            )
        try:
            snapshot = projection_to_snapshot(projection)
        except ValueError:
            return MonitoringReadiness(
                status="unavailable",
                durable_storage=True,
                scheduler_worker_configured=True,
                projection_available=False,
                detail="The stored incident projection is invalid. Check worker logs.",
            )
        age = datetime.now(UTC) - snapshot.retrieved_at
        current = (
            not snapshot.is_stale
            and timedelta(0) <= age < WorldwideIncidentProjectionScheduler.interval
        )
        return MonitoringReadiness(
            status="ready" if current else "degraded",
            durable_storage=True,
            scheduler_worker_configured=True,
            projection_available=True,
            detail=(
                "A current incident projection is available. Check scheduler "
                "and worker heartbeats separately."
                if current
                else "The stored incident projection is readable but does not "
                "confirm current monitoring. Check refresh jobs and system clocks."
            ),
        )
