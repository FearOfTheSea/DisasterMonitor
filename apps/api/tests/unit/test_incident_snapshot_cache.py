"""Browsing reuses acquisitions while retaining immutable pagination."""

import asyncio
from dataclasses import replace
from datetime import timedelta

import pytest

from disaster_monitor.application.disaster import ProviderBatch
from disaster_monitor.application.incidents.models import (
    ActiveIncidentsQuery,
    IncidentView,
)
from disaster_monitor.application.incidents.snapshot_paging import page_snapshot
from disaster_monitor.application.sources.provider_registry import ProviderRegistry
from disaster_monitor.domain.disaster import Disaster, IncidentActivityStatus

from .active_incidents_support import (
    NOW,
    FakeWorldwideProvider,
    _active_incidents_service,
    _event,
    _registration,
)


def _service(clock=lambda: NOW):
    provider = FakeWorldwideProvider(
        "quake-source",
        ProviderBatch(
            tuple(
                _event("quake-source", Disaster.EARTHQUAKE, f"quake-{index}", NOW)
                for index in range(3)
            )
        ),
    )
    return _active_incidents_service(
        ProviderRegistry((_registration("Quakes", provider, Disaster.EARTHQUAKE),)),
        clock=clock,
    ), provider


@pytest.mark.asyncio
async def test_filters_and_concurrent_reads_share_one_acquisition() -> None:
    service, provider = _service()
    await asyncio.gather(service.execute(), service.execute())
    filtered = await service.execute(ActiveIncidentsQuery(search="quake-1"))
    assert [incident.event_id for incident in filtered.incidents] == ["quake-1"]
    assert len(provider.queries) == 1


@pytest.mark.asyncio
async def test_shared_acquisition_keeps_events_for_each_concurrent_view() -> None:
    provider = FakeWorldwideProvider(
        "quake-source",
        ProviderBatch(
            (
                _event(
                    "quake-source",
                    Disaster.EARTHQUAKE,
                    "ongoing",
                    NOW,
                    activity_status=IncidentActivityStatus.ONGOING,
                ),
                _event(
                    "quake-source",
                    Disaster.EARTHQUAKE,
                    "ended",
                    NOW,
                    activity_status=IncidentActivityStatus.ENDED,
                ),
            )
        ),
    )
    service = _active_incidents_service(
        ProviderRegistry((_registration("Quakes", provider, Disaster.EARTHQUAKE),)),
        clock=lambda: NOW,
    )

    ongoing, updated = await asyncio.gather(
        service.execute(ActiveIncidentsQuery(view=IncidentView.ONGOING)),
        service.execute(ActiveIncidentsQuery(view=IncidentView.RECENTLY_UPDATED)),
    )

    assert [incident.event_id for incident in ongoing.incidents] == ["ongoing"]
    assert {incident.event_id for incident in updated.incidents} == {"ongoing", "ended"}
    assert len(provider.queries) == 1


@pytest.mark.asyncio
async def test_empty_ongoing_view_reports_its_own_coverage_limit() -> None:
    service, _ = _service()

    ongoing = await service.execute(ActiveIncidentsQuery(view=IncidentView.ONGOING))
    updated = await service.execute(
        ActiveIncidentsQuery(view=IncidentView.RECENTLY_UPDATED)
    )

    assert not ongoing.incidents
    assert any("does not establish" in warning for warning in ongoing.warnings)
    assert updated.incidents
    assert not any("ongoing view" in warning for warning in updated.warnings)


@pytest.mark.asyncio
async def test_retained_ongoing_notice_stays_out_of_other_views() -> None:
    service, _ = _service()
    snapshot = await service.refresh()
    retained = replace(
        snapshot,
        warnings=(
            "No source-backed ongoing lifecycle status was returned; an empty "
            "ongoing view does not establish that no event is active.",
            "Retained provider warning.",
        ),
    )

    updated = page_snapshot(
        retained, ActiveIncidentsQuery(view=IncidentView.RECENTLY_UPDATED)
    )

    assert updated.warnings == ("Retained provider warning.",)


@pytest.mark.asyncio
async def test_cursor_survives_more_than_eight_other_refreshes() -> None:
    current = [NOW]
    service, _ = _service(lambda: current[0])
    first = await service.execute(ActiveIncidentsQuery(page_size=1))
    for index in range(10):
        current[0] = NOW + timedelta(seconds=index + 1)
        await service.refresh()
    next_page = await service.execute(
        ActiveIncidentsQuery(page_size=1, cursor=first.next_cursor)
    )
    assert len(next_page.incidents) == 1
    assert next_page.snapshot_version == first.snapshot_version


@pytest.mark.asyncio
async def test_drought_does_not_fetch_other_hazards() -> None:
    service, provider = _service()
    result = await service.execute(ActiveIncidentsQuery(hazard=Disaster.DROUGHT))
    assert result.incidents == ()
    assert provider.queries == []


@pytest.mark.asyncio
async def test_provider_alias_lookup_ignores_page_and_filters() -> None:
    service, _ = _service()
    await service.execute(ActiveIncidentsQuery(page_size=1, search="quake-0"))
    selected = await service.lookup("quake-source:quake-2")
    assert selected.event_id == "quake-2"


@pytest.mark.asyncio
async def test_refresh_failure_retains_previous_hazard_rows_and_marks_stale():
    service, provider = _service()
    first = await service.execute()
    provider.result = RuntimeError("upstream unavailable")
    second = await service.refresh()
    assert second.incidents == first.incidents
    assert second.is_stale
    assert second.refresh_state == "stale"
    quake = next(row for row in second.coverage if row.disaster is Disaster.EARTHQUAKE)
    assert quake.incident_count == len(first.incidents)
    assert (await service.execute()).is_stale


@pytest.mark.asyncio
async def test_cursor_expiry_is_explicit_after_thirty_minutes():
    from disaster_monitor.application.incidents.snapshot_cache import (
        IncidentCursorExpiredError,
    )

    current = [NOW]
    service, _ = _service(lambda: current[0])
    first = await service.execute(ActiveIncidentsQuery(page_size=1))
    current[0] += timedelta(minutes=31)
    with pytest.raises(IncidentCursorExpiredError):
        await service.execute(
            ActiveIncidentsQuery(page_size=1, cursor=first.next_cursor)
        )


async def test_provider_failure_after_cursor_expiry_retains_last_current_rows():
    current = [NOW]
    service, provider = _service(lambda: current[0])
    first = await service.execute()
    current[0] += timedelta(minutes=31)
    provider.result = RuntimeError("provider outage")
    second = await service.refresh()
    assert second.incidents == first.incidents
    assert second.is_stale


async def test_same_time_correction_updates_browsing_without_rewriting_old_pages():
    service, provider = _service()
    query = ActiveIncidentsQuery(page_size=1)
    first = await service.execute(query)
    provider.result = ProviderBatch(
        tuple(replace(event, location="Corrected") for event in provider.result.records)
    )
    updated = await service.refresh(query)
    assert updated.snapshot_version != first.snapshot_version
    assert (await service.execute(query)).incidents[0].location == "Corrected"
    old_page = await service.execute(replace(query, cursor=first.next_cursor))
    assert old_page.incidents[0].location == first.incidents[0].location


@pytest.mark.parametrize("size", [True, 1.5, "5"])
def test_page_size_requires_an_integer(size):
    with pytest.raises(ValueError, match="page_size"):
        ActiveIncidentsQuery(page_size=size)
