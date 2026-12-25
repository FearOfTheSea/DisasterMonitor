"""Minimal PostgreSQL scheduler/worker processes for production-like Compose."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import socket
from datetime import UTC, datetime
from typing import Protocol

from disaster_monitor.application.ground_imagery.jobs import GroundImageryWorker
from disaster_monitor.application.incidents.active_incidents import (
    ActiveIncidentsService,
)
from disaster_monitor.application.incidents.refresh_incident_watch import (
    RefreshIncidentWatch,
)
from disaster_monitor.application.ingestion.jobs import ScheduledInvestigation
from disaster_monitor.application.ingestion.news_candidates import (
    NewsCandidateIngestion,
)
from disaster_monitor.application.ingestion.news_jobs import NewsFeedScheduler
from disaster_monitor.application.ingestion.projection_jobs import (
    WorldwideIncidentProjectionScheduler,
)
from disaster_monitor.application.ingestion.watch_jobs import (
    IncidentWatchScheduler,
    IncidentWatchWorker,
)
from disaster_monitor.infrastructure.composition import (
    build_breaking_news_feeds,
    build_country_catalog,
    build_operational_services,
)
from disaster_monitor.infrastructure.composition_builders import (
    build_ground_imagery_service,
    build_investigation_resources,
)
from disaster_monitor.infrastructure.configuration import Settings
from disaster_monitor.infrastructure.event_loop import create_event_loop
from disaster_monitor.infrastructure.geography.static_geographic_region_catalog import (
    StaticGeographicRegionCatalog,
)
from disaster_monitor.infrastructure.operations.postgres_repository import (
    PostgresOperationalRepository,
)

_LOGGER = logging.getLogger(__name__)


class GroundImageryMaintenance(Protocol):
    async def cleanup_artifacts(self, *, retention_days: int) -> tuple[str, ...]: ...


async def run_ground_imagery_maintenance(
    ground_imagery: GroundImageryMaintenance,
    *,
    retention_days: int,
) -> None:
    """Run optional retention without disabling critical ingestion work."""
    try:
        await ground_imagery.cleanup_artifacts(retention_days=retention_days)
    except Exception:
        _LOGGER.exception(
            "Ground imagery artifact cleanup failed; ingestion will continue."
        )


def scheduled_investigations(
    settings: Settings | None = None,
) -> tuple[ScheduledInvestigation, ...]:
    """Return no recurring jobs until worldwide scheduling is explicitly modeled."""
    return ()


def _postgres(settings: Settings) -> PostgresOperationalRepository:
    if settings.operational_database_url is None:
        raise RuntimeError(
            "OPERATIONAL_DATABASE_URL is required for scheduler and worker processes."
        )
    return PostgresOperationalRepository(
        settings.operational_database_url.get_secret_value()
    )


async def _migrate(settings: Settings) -> None:
    await _postgres(settings).migrate()


async def _run_service(settings: Settings, command: str, *, once: bool) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    # The Compose init process forwards SIGTERM. Wake idle loops immediately,
    # but let in-flight writes finish before closing the clients.
    if os.name == "posix":
        loop.add_signal_handler(signal.SIGTERM, stop.set)
    try:
        service = _scheduler if command == "scheduler" else _worker
        await service(settings, once=once, stop=stop)
    finally:
        if os.name == "posix":
            loop.remove_signal_handler(signal.SIGTERM)


async def _wait_or_stop(stop: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except TimeoutError:
        pass


async def _scheduler(settings: Settings, *, once: bool, stop: asyncio.Event) -> None:
    repository = _postgres(settings)
    scheduler = IncidentWatchScheduler(repository)
    projection_scheduler = WorldwideIncidentProjectionScheduler(repository)
    news_feeds = build_breaking_news_feeds(settings, repository)
    news_scheduler = NewsFeedScheduler(
        repository, tuple(feed.source_id for feed in news_feeds)
    )
    while not stop.is_set():
        await scheduler.enqueue_due(now=datetime.now(UTC))
        if stop.is_set():
            return
        await news_scheduler.enqueue_due(now=datetime.now(UTC))
        if stop.is_set():
            return
        await projection_scheduler.enqueue_due(now=datetime.now(UTC))
        if once:
            return
        await _wait_or_stop(stop, 30)


async def _worker(settings: Settings, *, once: bool, stop: asyncio.Event) -> None:
    repository = _postgres(settings)
    operational = build_operational_services(settings, repository)
    countries = build_country_catalog(settings)
    investigation = build_investigation_resources(
        settings,
        countries,
        snapshot_recorder=operational.snapshots.persist,
        operational_evidence=operational.evidence,
    )
    discovery = ActiveIncidentsService(
        investigation.dependencies.provider_registry,
        country_event_provider=investigation.dependencies.event_provider,
        country_catalog=countries,
        geographic_region_catalog=StaticGeographicRegionCatalog(),
        event_policies=investigation.dependencies.event_policies,
        projection_store=repository,
        read_from_projection=False,
        provider_attempt_recorder=repository,
        candidate_store=repository,
    )
    news_refreshers = {
        feed.source_id: NewsCandidateIngestion(feed, repository)
        for feed in build_breaking_news_feeds(settings, repository)
    }
    worker = IncidentWatchWorker(
        repository,
        RefreshIncidentWatch(repository, discovery),
        projection_refresher=discovery,
        news_refreshers=news_refreshers,
    )
    ground_imagery = build_ground_imagery_service(settings, discovery)
    ground_worker = (
        GroundImageryWorker(
            ground_imagery.job_queue,
            ground_imagery,
            budget_ledger=operational.provider_budget,
            budget_limit_units=settings.ground_imagery_budget_units_per_hour,
            lease_seconds=settings.ground_imagery_job_lease_seconds,
        )
        if ground_imagery.job_queue is not None
        else None
    )
    worker_id = f"{socket.gethostname()}:{os.getpid()}"
    try:
        await run_ground_imagery_maintenance(
            ground_imagery,
            retention_days=settings.ground_imagery_retention_days,
        )
        while not stop.is_set():
            ground_job = (
                await ground_worker.run_once(worker_id)
                if ground_worker is not None
                else None
            )
            if stop.is_set():
                return
            try:
                ground_watch = await ground_imagery.refresh_next_due_watch()
            except Exception:
                _LOGGER.exception("Ground imagery watch refresh failed.")
                ground_watch = None
            if stop.is_set():
                return
            job = await worker.run_once(worker_id)
            if once:
                return
            if job is None and ground_job is None and ground_watch is None:
                await _wait_or_stop(stop, 2)
    finally:
        await ground_imagery.aclose()
        await investigation.lifecycle.shutdown()


def run() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("migrate", "scheduler", "worker"))
    parser.add_argument("--once", action="store_true")
    arguments = parser.parse_args()
    settings = Settings()
    if arguments.command == "migrate":
        asyncio.run(_migrate(settings), loop_factory=create_event_loop)
    else:
        asyncio.run(
            _run_service(settings, arguments.command, once=arguments.once),
            loop_factory=create_event_loop,
        )


if __name__ == "__main__":
    run()
