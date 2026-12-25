from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from disaster_monitor.domain.disaster import (
    Disaster,
    IncidentChangeKind,
    IncidentWatch,
    IncidentWatchChange,
    IncidentWatchObservation,
    IncidentWatchScope,
    WatchCoverageState,
)
from disaster_monitor.infrastructure.operations.memory_repository import (
    InMemoryOperationalRepository,
)
from disaster_monitor.infrastructure.operations.postgres_repository import (
    PostgresOperationalRepository,
)

NOW = datetime(2026, 8, 31, 8, tzinfo=UTC)


@pytest.fixture(params=["memory", pytest.param("postgres", marks=pytest.mark.postgres)])
async def watch_store(request):
    if request.param == "postgres":
        dsn = request.getfixturevalue("postgres_dsn")
        repository = PostgresOperationalRepository(dsn)
        await repository.migrate()
        reopened = PostgresOperationalRepository(dsn)
    else:
        repository = reopened = InMemoryOperationalRepository()
    watch_id = f"incident-watch:test:{uuid4()}"
    selected_watch = IncidentWatch(
        watch_id=watch_id,
        disaster=Disaster.WILDFIRE,
        scope=IncidentWatchScope.worldwide(),
        enabled=True,
        refresh_interval_seconds=900,
        created_at=NOW,
        updated_at=NOW,
        next_refresh_at=NOW,
    )
    observation = IncidentWatchObservation.create(
        watch_id=watch_id,
        observed_at=NOW,
        coverage_state=WatchCoverageState.DEGRADED,
        incidents=(),
        provider_names=("Fixture provider",),
        provider_source_ids=("fixture-provider",),
        warnings=("Fixture provider timed out.",),
        successful=False,
        retryable=True,
    )
    change = IncidentWatchChange.create_coverage_change(
        watch=selected_watch,
        previous=None,
        current=observation,
    )

    try:
        assert await repository.create_watch(selected_watch)
        yield repository, reopened, selected_watch, observation, change
    finally:
        await repository.delete_watch(watch_id)


async def test_incident_watch_repository_round_trip(watch_store):
    repository, reopened, selected_watch, observation, change = watch_store
    watch_id = selected_watch.watch_id
    assert not await repository.create_watch(selected_watch)
    assert await repository.due_watches(now=NOW) == (selected_watch,)
    assert await repository.record_watch_refresh(observation, (change,)) == 1

    stored = await reopened.get_watch(watch_id)
    assert stored is not None
    assert stored.coverage_state is WatchCoverageState.DEGRADED
    assert stored.last_checked_at == NOW
    assert stored.next_refresh_at == NOW + timedelta(seconds=900)
    assert stored.unread_change_count == 1
    assert await reopened.latest_watch_observation(watch_id) == observation
    assert await reopened.latest_successful_watch_observation(watch_id) is None
    assert (await reopened.watch_changes(watch_id))[0].kind is (
        IncidentChangeKind.COVERAGE_CHANGED
    )
    assert (await reopened.watch_changes(watch_id))[0].source_ids == (
        "fixture-provider",
    )
    assert (
        await reopened.mark_watch_changes_read(
            watch_id, (change.change_id,), read_at=NOW
        )
        == 1
    )
    assert (await reopened.get_watch(watch_id)).unread_change_count == 0  # type: ignore[union-attr]
    disabled = await reopened.set_watch_enabled(
        watch_id, enabled=False, updated_at=NOW + timedelta(minutes=1)
    )
    assert disabled is not None and not disabled.enabled
    assert await reopened.due_watches(now=NOW + timedelta(days=1)) == ()


async def test_replayed_refresh_preserves_read_receipts(watch_store):
    writer, reader, watch, observation, change = watch_store
    await writer.record_watch_refresh(observation, (change,))
    await reader.mark_watch_changes_read(
        watch.watch_id, (change.change_id,), read_at=NOW
    )
    assert await writer.record_watch_refresh(observation, (change,)) == 0
    (stored,) = await reader.watch_changes(watch.watch_id)
    assert stored.read_at == NOW
    assert not await reader.watch_changes(watch.watch_id, unread_only=True)
    assert (await reader.get_watch(watch.watch_id)).unread_change_count == 0


@pytest.mark.parametrize("disabled", [False, True])
async def test_late_refresh_cannot_undo_newer_state_or_disable_action(
    watch_store, disabled
):
    writer, reader, watch, observation, change = watch_store
    later = NOW + timedelta(minutes=10)
    if disabled:
        await reader.set_watch_enabled(watch.watch_id, enabled=False, updated_at=later)
    else:
        await reader.record_watch_refresh(replace(observation, observed_at=later), ())
    prior = await reader.get_watch(watch.watch_id)
    assert await writer.record_watch_refresh(observation, (change,)) == 0
    assert await reader.get_watch(watch.watch_id) == prior
    assert not await reader.watch_changes(watch.watch_id)


@pytest.mark.parametrize("field", ["watch_id", "observation_id"])
async def test_invalid_change_rolls_back_entire_observation(watch_store, field):
    writer, reader, watch, observation, change = watch_store
    bad = replace(change, **{field: "another"})
    with pytest.raises(ValueError):
        await writer.record_watch_refresh(observation, (change, bad))
    assert await reader.latest_watch_observation(watch.watch_id) is None
    assert not await reader.watch_changes(watch.watch_id)
