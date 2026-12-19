from datetime import timedelta

import pytest

from disaster_monitor.application.disaster import ProviderBatch
from disaster_monitor.application.incidents.active_incidents import ActiveIncidentsQuery
from disaster_monitor.application.sources.provider_registry import ProviderRegistry
from disaster_monitor.domain.disaster import Disaster

from .active_incidents_support import (
    NOW,
    FakeWorldwideProvider,
    _active_incidents_service,
    _event,
    _registration,
)


def correlated_service(slide_id="slide"):
    quake = _event(
        "earthquakes", Disaster.EARTHQUAKE, "quake", NOW - timedelta(hours=2)
    )
    slide = _event("landslides", Disaster.LANDSLIDE, slide_id, NOW, longitude=133.7)
    earthquake = FakeWorldwideProvider("earthquakes", ProviderBatch((quake,)))
    landslide = FakeWorldwideProvider("landslides", ProviderBatch((slide,)))
    return _active_incidents_service(
        ProviderRegistry(
            (
                _registration("Earthquakes", earthquake, Disaster.EARTHQUAKE),
                _registration("Landslides", landslide, Disaster.LANDSLIDE),
            )
        ),
        clock=lambda: NOW,
    )


@pytest.mark.asyncio
async def test_active_incidents_correlate_only_retained_cross_hazard_records() -> None:
    snapshot = await correlated_service().execute()

    assert len(snapshot.correlations) == 1
    assert snapshot.correlations[0].first_event_id == "quake"
    assert snapshot.correlations[0].second_event_id == "slide"
    assert snapshot.correlations[0].source_ids == ("earthquakes", "landslides")


@pytest.mark.asyncio
@pytest.mark.parametrize("slide_id", ["slide", "quake"])
async def test_cross_page_correlation_appears_when_second_incident_is_loaded(slide_id):
    service = correlated_service(slide_id)
    first = await service.execute(ActiveIncidentsQuery(page_size=1))
    assert first.correlations == ()
    assert first.next_cursor is not None

    second = await service.execute(
        ActiveIncidentsQuery(page_size=1, cursor=first.next_cursor)
    )
    assert len(second.correlations) == 1
    filtered = await service.execute(ActiveIncidentsQuery(hazard=Disaster.LANDSLIDE))
    assert len(filtered.incidents) == 1 and not filtered.correlations
