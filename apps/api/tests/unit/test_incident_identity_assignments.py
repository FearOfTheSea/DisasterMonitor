import asyncio
from dataclasses import replace
from datetime import timedelta

import pytest

from disaster_monitor.application.incidents.active_incidents import (
    ActiveIncidentsService,
)
from disaster_monitor.application.incidents.identity_assignments import (
    IncidentIdentityAssignments,
)
from disaster_monitor.application.incidents.models import (
    ActiveIncident,
    ActiveIncidentsSnapshot,
)
from disaster_monitor.application.incidents.projection_codec import (
    snapshot_to_projection,
)
from disaster_monitor.application.sources.provider_registry import ProviderRegistry
from disaster_monitor.domain.disaster import Disaster, ProviderTier
from disaster_monitor.domain.disaster_types import EventTimePrecision
from disaster_monitor.infrastructure.geography.static_country_catalog import (
    StaticCountryCatalog,
)
from disaster_monitor.infrastructure.operations.memory_repository import (
    InMemoryOperationalRepository,
)

from .active_incidents_support import NOW, _source


class Store:
    def __init__(self):
        self.raw = None

    def read(self):
        return self.raw

    async def write(self, content):
        self.raw = content


def row(event_id, physical, aliases):
    source = _source("quakes", NOW)
    return ActiveIncident(
        event_id,
        Disaster.EARTHQUAKE,
        None,
        "Offshore",
        NOW,
        None,
        (),
        aliases,
        ProviderTier.PRIMARY,
        source.authority,
        source,
        physical_event_id=physical,
    )


def snapshot(*rows):
    return ActiveIncidentsSnapshot(NOW, rows, (), (), snapshot_version="fixture")


async def test_unique_alias_preserves_physical_id_and_link_across_restart():
    store = Store()
    registry = IncidentIdentityAssignments(store)
    original = row("usgs:1", "physical:original", ("usgs:1",))
    await registry.stabilize(snapshot(original))
    restarted = IncidentIdentityAssignments(store)
    replacement = row("gdacs:eq:1", "physical:replacement", ("usgs:1", "gdacs:eq:1"))
    updated = await restarted.stabilize(snapshot(replacement))
    assert updated.incidents[0].physical_event_id == "physical:original"
    assert restarted.lookup("usgs:1", now=NOW).event_id == "gdacs:eq:1"


@pytest.mark.parametrize("left", ["physical:a", "physical:old"])
async def test_split_cluster_makes_old_link_ambiguous(left):
    store = Store()
    registry = IncidentIdentityAssignments(store)
    await registry.stabilize(
        snapshot(row("usgs:1", "physical:old", ("usgs:1", "gdacs:eq:2")))
    )
    updated = await registry.stabilize(
        snapshot(
            row("usgs:1", left, ("usgs:1",)),
            row("gdacs:eq:2", "physical:b", ("gdacs:eq:2",)),
        )
    )
    assert {item.physical_event_id for item in updated.incidents} == {
        left,
        "physical:b",
    }
    assert registry.lookup("usgs:1", now=NOW).physical_event_id == left
    with pytest.raises(ValueError, match="ambiguous"):
        registry.lookup("physical:old", now=NOW)

    repository = InMemoryOperationalRepository()
    await repository.append_incident_projection(
        snapshot_to_projection(updated, created_at=NOW)
    )
    reader = ActiveIncidentsService(
        ProviderRegistry(()),
        country_catalog=StaticCountryCatalog(),
        clock=lambda: NOW,
        projection_store=repository,
        read_from_projection=True,
        identity_store=store,
    )
    assert (await reader.lookup("usgs:1")).event_id == "usgs:1"
    with pytest.raises(ValueError, match="ambiguous"):
        await reader.lookup("physical:old")


async def test_failed_write_does_not_publish_or_reuse_uncommitted_aliases():
    class Failing(Store):
        async def write(self, content):
            if self.raw is not None:
                raise OSError("disk full")
            await super().write(content)

    store = Failing()
    registry = IncidentIdentityAssignments(store)
    original = row("usgs:1", "physical:1", ("usgs:1",))
    await registry.stabilize(snapshot(original))
    with pytest.raises(OSError):
        await registry.stabilize(snapshot(row("emsc:2", "physical:2", ("usgs:1",))))
    assert registry.lookup("emsc:2", now=NOW) is None
    assert registry.lookup("usgs:1", now=NOW) == original


async def test_cancellation_during_identity_write_publishes_only_a_committed_result():
    started = asyncio.Event()
    release = asyncio.Event()

    class Slow(Store):
        async def write(self, content):
            started.set()
            await release.wait()
            await super().write(content)

    store = Slow()
    registry = IncidentIdentityAssignments(store)
    original = row("usgs:1", "physical:1", ("usgs:1",))
    task = asyncio.create_task(registry.stabilize(snapshot(original)))
    await started.wait()
    during = registry.lookup("usgs:1", now=NOW)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert during is None
    assert registry.lookup("usgs:1", now=NOW) == original
    assert IncidentIdentityAssignments(store).lookup("usgs:1", now=NOW) == original


async def test_identifier_shared_by_different_hazards_does_not_reassign_identity():
    registry = IncidentIdentityAssignments(Store())
    quake = row("1", "physical:quake", ("usgs:1",))
    flood = replace(
        row("1", "physical:flood", ("gdacs:fl:1",)), disaster=Disaster.FLOOD
    )
    await registry.stabilize(snapshot(quake))
    assert (await registry.stabilize(snapshot(flood))).incidents == (flood,)
    assert registry.lookup("usgs:1", now=NOW) == quake
    with pytest.raises(ValueError, match="ambiguous"):
        registry.lookup("1", now=NOW)


async def test_alias_capacity_protects_physical_and_current_provider_links():
    store = Store()
    registry = IncidentIdentityAssignments(store, maximum_records=1)
    for index in range(18):
        latest = row(f"usgs:{index}", "physical:original", (f"usgs:{index}",))
        await registry.stabilize(snapshot(latest))
        assert registry.lookup("physical:original", now=NOW) == latest
    reopened = IncidentIdentityAssignments(store, maximum_records=1)
    assert reopened.lookup("physical:original", now=NOW) == latest
    assert reopened.lookup(latest.event_id, now=NOW) == latest


async def test_same_provider_geometry_keeps_exact_source_after_restart():
    from disaster_monitor.domain.disaster import point_event_geometry

    store = Store()
    original = row("usgs:1", "physical:1", ("usgs:1",))
    map_source = replace(original.source, snapshot_id="snapshot:map")
    value = replace(
        original,
        geometry=point_event_geometry(10, 20, map_source),
        evidence_sources=(map_source, original.source),
    )
    await IncidentIdentityAssignments(store).stabilize(snapshot(value))
    restored = IncidentIdentityAssignments(store).lookup("usgs:1", now=NOW)
    assert restored.geometry.source == map_source


async def test_expired_alias_does_not_revive_when_a_physical_key_is_reused():
    store = Store()
    registry = IncidentIdentityAssignments(store)
    await registry.stabilize(snapshot(row("old", "physical:1", ("usgs:old",))))
    later = NOW + timedelta(days=31)
    assert registry.lookup("usgs:old", now=later) is None
    new = row("new", "physical:1", ("usgs:new",))
    await registry.stabilize(replace(snapshot(new), retrieved_at=later))
    reopened = IncidentIdentityAssignments(store)
    assert reopened.lookup("physical:1", now=later) == new
    assert reopened.lookup("usgs:old", now=later) is None


@pytest.mark.parametrize("gap", [0, 11])
@pytest.mark.parametrize("reverse", [False, True])
async def test_disjoint_occurrence_windows_cannot_reuse_an_alias_across_restarts(
    gap, reverse
):
    store = Store()
    day = NOW.replace(hour=0)

    def period(identity, start):
        return replace(
            row(identity, f"physical:{identity}", ("river:shared",)),
            disaster=Disaster.FLOOD,
            event_time=start,
            event_time_end=start + timedelta(days=4),
            event_time_precision=EventTimePrecision.RANGE,
        )

    first, second = (
        period("first", day - timedelta(days=8 + gap)),
        period("second", day - timedelta(days=4)),
    )
    for item in (second, first) if reverse else (first, second):
        result = await IncidentIdentityAssignments(store).stabilize(snapshot(item))
        assert result.incidents == (item,)
    reader = IncidentIdentityAssignments(store)
    assert reader.lookup("first", now=NOW) == first
    assert reader.lookup("second", now=NOW) == second
    with pytest.raises(ValueError, match="ambiguous"):
        reader.lookup("river:shared", now=NOW)
    correction = replace(
        first,
        event_id="corrected",
        physical_event_id="physical:new",
        event_time=first.event_time + timedelta(days=1),
    )
    (updated,) = (await reader.stabilize(snapshot(correction))).incidents
    assert updated.physical_event_id == first.physical_event_id
    assert reader.lookup("second", now=NOW) == second
