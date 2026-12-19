import base64
import json
from dataclasses import replace
from datetime import timedelta

import pytest

from disaster_monitor.application.disaster import ProviderBatch
from disaster_monitor.application.incidents.active_incidents import (
    ActiveIncidentsQuery,
    ActiveIncidentsService,
    IncidentView,
)
from disaster_monitor.application.sources.provider_registry import ProviderRegistry
from disaster_monitor.domain.disaster import Disaster, IncidentActivityStatus
from disaster_monitor.infrastructure.geography.static_country_catalog import (
    StaticCountryCatalog,
)
from disaster_monitor.infrastructure.operations.memory_repository import (
    InMemoryOperationalRepository,
)

from .active_incidents_support import (
    NOW,
    FakeWorldwideProvider,
    _event,
    _registration,
)


def _service(
    provider: FakeWorldwideProvider, *, now=NOW, store=None
) -> ActiveIncidentsService:
    return ActiveIncidentsService(
        ProviderRegistry(
            (_registration("View source", provider, Disaster.EARTHQUAKE),)
        ),
        country_catalog=StaticCountryCatalog(),
        clock=lambda: now,
        projection_store=store,
    )


@pytest.mark.asyncio
async def test_lifecycle_views_keep_onset_and_update_time_separate() -> None:
    ongoing_old = _event(
        "view-source",
        Disaster.EARTHQUAKE,
        "ongoing-old",
        NOW - timedelta(days=12),
        activity_status=IncidentActivityStatus.ONGOING,
    )
    updated_old = replace(
        _event(
            "view-source",
            Disaster.EARTHQUAKE,
            "updated-old",
            NOW - timedelta(days=12),
        ),
        source=replace(
            ongoing_old.source,
            updated_at=NOW - timedelta(days=1),
        ),
    )
    updated_old = replace(
        updated_old,
        geometry=(
            replace(updated_old.geometry, source=updated_old.source)
            if updated_old.geometry is not None
            else None
        ),
    )
    recent = _event(
        "view-source",
        Disaster.EARTHQUAKE,
        "recent",
        NOW - timedelta(hours=2),
    )
    service = _service(
        FakeWorldwideProvider(
            "view-source", ProviderBatch((ongoing_old, updated_old, recent))
        )
    )

    recent_result = await service.execute(
        ActiveIncidentsQuery(time_window_days=7, view=IncidentView.RECENT)
    )
    ongoing_result = await service.execute(
        ActiveIncidentsQuery(time_window_days=7, view=IncidentView.ONGOING)
    )
    updated_result = await service.execute(
        ActiveIncidentsQuery(time_window_days=7, view=IncidentView.RECENTLY_UPDATED)
    )

    assert [item.event_id for item in recent_result.incidents] == ["recent"]
    assert [item.event_id for item in ongoing_result.incidents] == ["ongoing-old"]
    assert [item.event_id for item in updated_result.incidents] == [
        "ongoing-old",
        "recent",
        "updated-old",
    ]


@pytest.mark.asyncio
async def test_recent_onset_excludes_older_flood_with_recent_reported_end() -> None:
    flood = replace(
        _event(
            "view-source",
            Disaster.FLOOD,
            "older-flood",
            NOW - timedelta(days=12),
        ),
        event_time_end=NOW - timedelta(days=1),
    )
    provider = FakeWorldwideProvider("view-source", ProviderBatch((flood,)))
    service = ActiveIncidentsService(
        ProviderRegistry((_registration("View source", provider, Disaster.FLOOD),)),
        country_catalog=StaticCountryCatalog(),
        clock=lambda: NOW,
    )

    recent = await service.execute(ActiveIncidentsQuery(time_window_days=7))
    historical = await service.execute(
        ActiveIncidentsQuery(
            view=IncidentView.HISTORICAL,
            occurrence_start=NOW - timedelta(days=2),
            occurrence_end=NOW,
        )
    )

    assert recent.incidents == ()
    assert [item.event_id for item in historical.incidents] == ["older-flood"]


@pytest.mark.asyncio
async def test_cursor_pagination_is_bound_to_one_snapshot_and_query() -> None:
    events = tuple(
        _event(
            "view-source",
            Disaster.EARTHQUAKE,
            f"quake-{index}",
            NOW - timedelta(hours=index),
        )
        for index in range(3)
    )
    service = _service(FakeWorldwideProvider("view-source", ProviderBatch(events)))
    first = await service.execute(ActiveIncidentsQuery(page_size=2))

    assert first.has_more is True
    assert first.next_cursor is not None
    second = await service.execute(
        ActiveIncidentsQuery(page_size=2, cursor=first.next_cursor)
    )

    assert second.snapshot_version == first.snapshot_version
    assert [item.event_id for item in second.incidents] == ["quake-2"]
    assert second.has_more is False
    with pytest.raises(ValueError, match="does not match"):
        await service.execute(
            ActiveIncidentsQuery(
                page_size=2,
                cursor=first.next_cursor,
                search="different query",
            )
        )


@pytest.mark.asyncio
async def test_incident_cursor_requires_an_integer_offset() -> None:
    events = tuple(
        _event(
            "view-source",
            Disaster.EARTHQUAKE,
            f"quake-{index}",
            NOW - timedelta(hours=index),
        )
        for index in range(2)
    )
    service = _service(FakeWorldwideProvider("view-source", ProviderBatch(events)))
    first = await service.execute(ActiveIncidentsQuery(page_size=1))
    assert first.next_cursor is not None
    padded = first.next_cursor + "=" * (-len(first.next_cursor) % 4)
    payload = json.loads(base64.urlsafe_b64decode(padded))
    payload["offset"] = True
    cursor = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()

    with pytest.raises(ValueError, match="cursor is invalid"):
        await service.execute(ActiveIncidentsQuery(page_size=1, cursor=cursor))


@pytest.mark.asyncio
async def test_incident_cursor_supports_the_full_multilingual_search_bound() -> None:
    search = "🌊" * 200
    events = tuple(
        replace(
            _event(
                "view-source",
                Disaster.EARTHQUAKE,
                f"quake-{index}",
                NOW - timedelta(hours=index),
            ),
            location=search,
        )
        for index in range(2)
    )
    service = _service(FakeWorldwideProvider("view-source", ProviderBatch(events)))
    first = await service.execute(ActiveIncidentsQuery(page_size=1, search=search))
    assert first.next_cursor is not None
    assert len(first.next_cursor) <= 2_000

    second = await service.execute(
        ActiveIncidentsQuery(page_size=1, search=search, cursor=first.next_cursor)
    )
    assert [item.event_id for item in second.incidents] == ["quake-1"]


@pytest.mark.asyncio
async def test_filters_search_complete_inventory_before_three_row_pages() -> None:
    events = tuple(
        _event(
            "view-source",
            Disaster.EARTHQUAKE,
            f"quake-{index:02d}",
            NOW - timedelta(hours=index),
        )
        for index in range(25)
    )
    service = _service(FakeWorldwideProvider("view-source", ProviderBatch(events)))

    first = await service.execute(ActiveIncidentsQuery(page_size=3))
    collected = list(first.incidents)
    cursor = first.next_cursor
    while cursor is not None:
        page = await service.execute(ActiveIncidentsQuery(page_size=3, cursor=cursor))
        collected.extend(page.incidents)
        cursor = page.next_cursor

    assert len(collected) == 25
    assert len({item.event_id for item in collected}) == 25
    assert first.total_incident_count == 25

    matching = await service.execute(
        ActiveIncidentsQuery(page_size=3, search="quake-24")
    )
    assert [item.event_id for item in matching.incidents] == ["quake-24"]
    assert matching.has_more is False


@pytest.mark.asyncio
async def test_historical_view_uses_explicit_utc_occurrence_interval() -> None:
    event = _event(
        "view-source",
        Disaster.EARTHQUAKE,
        "historical-quake",
        NOW - timedelta(days=100),
    )
    provider = FakeWorldwideProvider("view-source", ProviderBatch((event,)))
    service = _service(provider)
    start = NOW - timedelta(days=101)
    end = NOW - timedelta(days=99)

    result = await service.execute(
        ActiveIncidentsQuery(
            view=IncidentView.HISTORICAL,
            occurrence_start=start,
            occurrence_end=end,
        )
    )

    assert [item.event_id for item in result.incidents] == ["historical-quake"]
    assert provider.queries[0][0].occurrence_start == start
    assert provider.queries[0][0].occurrence_end == end
    assert result.historical_limitations


@pytest.mark.parametrize("change", ["clock", "title", "url", "estimated", "end"])
async def test_recently_updated_tracks_evidence_but_ignores_observation_clocks(change):
    now = NOW - timedelta(days=4)
    event = _event(
        "view-source", Disaster.EARTHQUAKE, "stable-quake", NOW - timedelta(days=6)
    )
    original = replace(event.source, retrieved_at=now)
    event = replace(
        event, source=original, geometry=replace(event.geometry, source=original)
    )
    provider = FakeWorldwideProvider("view-source", ProviderBatch((event,)))
    store = InMemoryOperationalRepository()
    first = await _service(provider, now=now, store=store).refresh()
    assert len(first.incidents) == 1

    now = NOW
    source = replace(original, updated_at=now, retrieved_at=now, snapshot_id="new")
    if change == "title":
        source = replace(source, title="Corrected bulletin")
    if change == "url":
        source = replace(source, canonical_url="https://view-source.example/corrected")
    revised = replace(
        event,
        source=source,
        geometry=replace(
            event.geometry, source=source, estimated=change == "estimated"
        ),
        event_time_end=event.event_time + timedelta(hours=1)
        if change == "end"
        else None,
    )
    provider.result = ProviderBatch((revised,))
    service = _service(provider, store=store)
    query = ActiveIncidentsQuery(view=IncidentView.RECENTLY_UPDATED, time_window_days=1)
    refreshed = await service.refresh(query)
    assert len(refreshed.incidents) == int(change != "clock")
    all_rows = await service.execute(ActiveIncidentsQuery(time_window_days=30))
    assert len(all_rows.incidents) == 1


def test_explicit_occurrence_interval_is_fail_closed() -> None:
    with pytest.raises(ValueError, match="require both"):
        ActiveIncidentsQuery(
            view=IncidentView.HISTORICAL,
            occurrence_start=NOW - timedelta(days=2),
        )
    with pytest.raises(ValueError, match="require historical"):
        ActiveIncidentsQuery(
            occurrence_start=NOW - timedelta(days=2),
            occurrence_end=NOW,
        )
    with pytest.raises(ValueError, match="at most 366 days"):
        ActiveIncidentsQuery(
            view=IncidentView.HISTORICAL,
            occurrence_start=NOW - timedelta(days=367),
            occurrence_end=NOW,
        )
