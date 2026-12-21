"""Synthetic scheduled-feed replay. All titles, URLs and measurements are fixtures."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from disaster_monitor.application.disaster import ProviderBatch
from disaster_monitor.application.incidents.active_incidents import (
    ActiveIncidentsQuery,
    ActiveIncidentsService,
    IncidentView,
)
from disaster_monitor.application.ingestion.news_candidates import (
    NewsCandidateIngestion,
)
from disaster_monitor.application.ingestion.news_jobs import NewsFeedScheduler
from disaster_monitor.application.ingestion.watch_jobs import IncidentWatchWorker
from disaster_monitor.application.sources.provider_registry import ProviderRegistry
from disaster_monitor.domain.disaster import Disaster
from disaster_monitor.domain.disaster_types import EventTimePrecision
from disaster_monitor.domain.events import EventMeasurement, MeasurementKind
from disaster_monitor.domain.news import NewsFeedItem
from disaster_monitor.infrastructure.geography.static_country_catalog import (
    StaticCountryCatalog,
)
from disaster_monitor.infrastructure.operations.memory_repository import (
    InMemoryOperationalRepository,
)

from .active_incidents_support import FakeWorldwideProvider, _event, _registration

PLACE = "Phước Giang, Quảng Ngãi"
BACKFILL = datetime(2026, 12, 5, tzinfo=UTC)


def nov(day, hour=0):
    return datetime(2026, 11, day, hour, tzinfo=UTC)


def episode(start, last, high_water):
    event = _event(
        "river",
        Disaster.FLOOD,
        f"flood-{start}",
        nov(start),
        location=PLACE,
        latitude=15.1,
        longitude=108.8,
    )
    source = replace(
        event.source,
        canonical_url=f"https://river.example/{high_water}",
        title="Sông Vệ high water",
        published_at=nov(high_water, 12),
        updated_at=None,
        retrieved_at=BACKFILL,
    )
    return replace(
        event,
        source=source,
        geometry=replace(event.geometry, source=source),
        event_time_end=nov(last) + timedelta(days=1),
        event_time_precision=EventTimePrecision.RANGE,
        measurements=(
            EventMeasurement(MeasurementKind.SEVERITY, "high water", source=source),
        ),
    )


def report(key, when, title):
    return NewsFeedItem(
        key,
        "Local news",
        f"{title} in {PLACE}",
        f"https://daily.example/{key}",
        when,
        None,
        indexed_at=BACKFILL,
    )


class Feed:
    source_id = "synthetic-flood-news"

    async def fetch_since(self, *, since, now):
        return self.items


def projection(repo, events, *, clock=lambda: BACKFILL):
    provider = FakeWorldwideProvider("river", ProviderBatch(events))
    return ActiveIncidentsService(
        ProviderRegistry((_registration("River", provider, Disaster.FLOOD),)),
        country_catalog=StaticCountryCatalog(),
        clock=clock,
        candidate_store=repo,
        projection_store=repo,
    )


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("local", [False, True])
async def test_repeated_floods_keep_their_own_evidence_and_occurrence_windows(
    reverse, local
):
    repo = InMemoryOperationalRepository()
    feed = Feed()
    rows = (
        report("warning", nov(10), "Flood warning"),
        report("first", nov(11, 23), "Floods displace 100 families"),
        report("roads", nov(12, 1), "Floods damage 20 homes"),
        report("second", nov(28, 8), "Floods destroy 12 homes"),
        report(
            "review",
            datetime(2026, 12, 4, tzinfo=UTC),
            "November 9–12 and November 24–29 floods displaced 300 families",
        ),
    )
    if local:
        titles = (
            "Dự báo nước sông Vệ tràn bờ ở Phước Giang, Quảng Ngãi",
            "Nước sông Vệ tràn bờ ở Phước Giang, Quảng Ngãi",
            "Nhiều tuyến đường ở Phước Giang, Quảng Ngãi bị ngập sâu",
            "Nhiều tuyến đường tại xã Phước Giang, tỉnh Quảng Ngãi ngập nặng sau mưa",
            "Nhìn lại hai đợt lũ 9–12 và 24–29/11, "
            "nước sông Vệ tràn bờ ở Phước Giang, Quảng Ngãi",
        )
        rows = tuple(
            replace(row, title=title) for row, title in zip(rows, titles, strict=True)
        )
    feed.items = rows[::-1] if reverse else rows
    ingest = NewsCandidateIngestion(feed, repo, clock=lambda: BACKFILL)
    await NewsFeedScheduler(repo, (feed.source_id,)).enqueue_due(now=BACKFILL)
    worker = IncidentWatchWorker(
        repo, None, news_refreshers={feed.source_id: ingest}, clock=lambda: BACKFILL
    )
    job = await worker.run_once("news")
    assert repo.jobs[job.job_id].status.value == "succeeded"
    assert len(repo.news_observations) == len(rows)

    events = (episode(9, 12, 12), episode(24, 29, 28))
    now = BACKFILL
    service = projection(repo, events[::-1] if reverse else events, clock=lambda: now)
    query = ActiveIncidentsQuery(time_window_days=30, hazard=Disaster.FLOOD)
    recent = await service.refresh(query)
    assert len(recent.incidents) == recent.total_incident_count == 2
    now += timedelta(minutes=15)
    refreshed = await service.refresh(query)
    assert refreshed.incidents == recent.incidents
    now += timedelta(minutes=15)
    assert {obs.item.title for obs in repo.news_observations.values()} == {
        row.title for row in rows
    }
    for event, stories in zip(events, (rows[1:3], rows[3:4]), strict=True):
        (incident,) = [i for i in recent.incidents if i.event_id == event.event_id]
        assert incident.event_time == event.event_time
        assert incident.event_time_end == event.event_time_end
        assert incident.measurements == event.measurements
        assert {s.canonical_url for s in incident.evidence_sources} == {
            event.source.canonical_url,
            *(s.canonical_url for s in stories),
        }
        assert incident.detection.news_break_at == stories[0].published_at
        assert incident.detection.first_observed_at == BACKFILL
        history = await service.execute(
            replace(
                query,
                view=IncidentView.HISTORICAL,
                occurrence_start=event.source.published_at,
                occurrence_end=event.event_time_end - timedelta(seconds=1),
            )
        )
        assert history.incidents == (incident,)
    for day in (nov(13), rows[-1].published_at):
        empty = await service.execute(
            replace(
                query,
                view=IncidentView.HISTORICAL,
                occurrence_start=day,
                occurrence_end=day + timedelta(hours=23),
            )
        )
        assert not empty.incidents


@pytest.mark.parametrize(
    "uncertain", ["overlap", "estimated", "missing", "partial_place", "end", "index"]
)
async def test_flood_period_requires_one_located_match_and_dated_evidence(uncertain):
    repo = InMemoryOperationalRepository()
    feed = Feed()
    when = {"end": nov(13), "index": None}.get(uncertain, nov(11))
    feed.items = (report("story", when, "Floods damage 20 homes"),)
    await NewsCandidateIngestion(feed, repo, clock=lambda: BACKFILL).refresh()
    event = episode(9, 12, 12)
    events = (event,)
    if uncertain == "overlap":
        events += (episode(10, 13, 11),)
    elif uncertain == "estimated":
        events = (replace(event, geometry=replace(event.geometry, estimated=True)),)
    elif uncertain == "missing":
        events = (replace(event, geometry=None),)
    elif uncertain == "partial_place":
        events = (replace(event, location="Quảng Ngãi"),)
    snapshot = await projection(repo, events).refresh(
        ActiveIncidentsQuery(time_window_days=30)
    )
    assert len(snapshot.incidents) == len(events) + 1
    assert all(i.detection.verified_at is None for i in snapshot.incidents)
    (unresolved,) = [i for i in snapshot.incidents if i.is_news_candidate]
    assert unresolved.source.canonical_url == feed.items[0].canonical_url


async def test_wider_evidence_lookup_does_not_expand_news_coverage():
    repo = InMemoryOperationalRepository()
    feed = Feed()
    feed.items = (
        report("local", nov(25), "Floods damage 20 homes"),
        replace(
            report("elsewhere", nov(26), "Floods displace 100 families"),
            title="Floods displace 100 families in Da Nang",
        ),
    )
    await NewsCandidateIngestion(feed, repo, clock=lambda: BACKFILL).refresh()
    snapshot = await projection(repo, (episode(24, 29, 28),)).refresh(
        ActiveIncidentsQuery(time_window_days=7)
    )
    (incident,) = snapshot.incidents
    assert incident.detection.news_break_at == nov(25)
    flood = next(c for c in snapshot.coverage if c.disaster is Disaster.FLOOD)
    assert flood.incident_count == 1
    assert not any("Provisional news" in warning for warning in snapshot.warnings)
    assert len(await repo.latest_incident_candidates(since=nov(24))) == 2


async def test_corrected_location_cannot_verify_another_story_at_the_old_place():
    repo = InMemoryOperationalRepository()
    feed = Feed()
    original = report("road", nov(11), "Floods damage 20 homes")
    feed.items = (original, report("families", nov(11), "Floods displace 100 families"))
    now = BACKFILL
    ingest = NewsCandidateIngestion(feed, repo, clock=lambda: now)
    await ingest.refresh()
    now += timedelta(minutes=10)
    feed.items = (
        replace(
            original,
            title="Floods damage 20 homes in Bình Sơn, Quảng Ngãi",
            updated_at=now,
        ),
    )
    await ingest.refresh()
    event = replace(episode(9, 12, 12), location="Bình Sơn, Quảng Ngãi")
    snapshot = await projection(repo, (event,), clock=lambda: now).refresh(
        ActiveIncidentsQuery(time_window_days=30)
    )
    (provider,) = [i for i in snapshot.incidents if not i.is_news_candidate]
    assert provider.evidence_sources == (event.source,)
    (unresolved,) = [i for i in snapshot.incidents if i.is_news_candidate]
    assert {s.title for s in unresolved.evidence_sources} == {
        feed.items[0].title,
        f"Floods displace 100 families in {PLACE}",
    }


async def test_publisher_correction_cannot_backdate_verification_of_another_period():
    repo = InMemoryOperationalRepository()
    feed = Feed()
    story = report("flood", nov(11), "Floods damage 20 homes")
    feed.items = (story,)
    now = BACKFILL
    ingest = NewsCandidateIngestion(feed, repo, clock=lambda: now)
    await ingest.refresh()
    service = projection(
        repo, (episode(9, 12, 12), episode(24, 29, 28)), clock=lambda: now
    )
    query = ActiveIncidentsQuery(time_window_days=30)
    later, earlier = (await service.refresh(query)).incidents
    assert earlier.detection.verified_at == now
    assert later.detection.verified_at is None

    now += timedelta(minutes=10)
    feed.items = (replace(story, published_at=nov(28), updated_at=now),)
    await ingest.refresh()
    later, earlier = (await service.refresh(query)).incidents
    assert earlier.detection.verified_at is None
    assert later.detection.first_observed_at == BACKFILL
    assert later.detection.news_break_at == nov(28)
    assert later.detection.verified_at == now


async def test_historical_news_coverage_needs_publication_inside_the_requested_dates():
    repo = InMemoryOperationalRepository()
    feed = Feed()
    inside = report("inside", nov(12), "Floods destroy 20 homes")
    feed.items = (replace(inside, published_at=None, indexed_at=nov(8)),)
    await NewsCandidateIngestion(feed, repo, clock=lambda: nov(8)).refresh()
    feed.items = (
        inside,
        report("later", nov(28), "Floods destroy 30 homes"),
        replace(report("index", None, "Floods destroy 40 homes"), indexed_at=nov(11)),
    )
    await NewsCandidateIngestion(feed, repo, clock=lambda: BACKFILL).refresh()
    service = projection(repo, ())
    query = ActiveIncidentsQuery(
        view=IncidentView.HISTORICAL, occurrence_start=nov(9), occurrence_end=nov(12)
    )
    snapshot = await service.refresh(query)
    (incident,) = snapshot.incidents
    assert incident.source.canonical_url == feed.items[0].canonical_url
    flood = next(c for c in snapshot.coverage if c.disaster is Disaster.FLOOD)
    assert flood.incident_count == 1
    empty = await service.refresh(replace(query, occurrence_end=nov(11)))
    assert not empty.incidents
    assert not any("Provisional news" in warning for warning in empty.warnings)
