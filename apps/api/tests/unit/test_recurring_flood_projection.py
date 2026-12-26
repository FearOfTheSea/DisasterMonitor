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
from disaster_monitor.domain.disaster import Disaster, SourceAuthority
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


def episode(start, last, high_water, *, authority=SourceAuthority.SCIENTIFIC_AUTHORITY):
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
        authority=authority,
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


class FloodReplay:
    source_id = "synthetic-flood-news"

    def __init__(self):
        self.repo = InMemoryOperationalRepository()
        self.now = BACKFILL
        self.scheduler = NewsFeedScheduler(self.repo, (self.source_id,))
        ingest = NewsCandidateIngestion(self, self.repo, clock=self.clock)
        self.worker = IncidentWatchWorker(
            self.repo, None, news_refreshers={self.source_id: ingest}, clock=self.clock
        )

    def clock(self):
        return self.now

    async def fetch_since(self, *, since, now):
        return self.items

    async def poll(self, *items):
        self.items = items
        assert await self.scheduler.enqueue_due(now=self.now) == 1
        job = await self.worker.run_once("news")
        assert self.repo.jobs[job.job_id].status.value == "succeeded"

    def projection(self, *events):
        provider = FakeWorldwideProvider("river", ProviderBatch(events))
        return ActiveIncidentsService(
            ProviderRegistry((_registration("River", provider, Disaster.FLOOD),)),
            country_catalog=StaticCountryCatalog(),
            clock=self.clock,
            candidate_store=self.repo,
            projection_store=self.repo,
        )


@pytest.mark.parametrize("arrival", ["backfill", "reverse", "split"])
@pytest.mark.parametrize("local", [False, True])
async def test_repeated_floods_keep_their_own_evidence_and_occurrence_windows(
    arrival, local
):
    feed = FloodReplay()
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
    events = (episode(9, 12, 12), episode(24, 29, 28))
    service = feed.projection(*(events if arrival == "backfill" else events[::-1]))
    query = ActiveIncidentsQuery(time_window_days=30, hazard=Disaster.FLOOD)
    if arrival == "split":
        # The Nov 11 report arrives one poll after the Nov 12 story.
        await feed.poll(rows[3], rows[2])
        initial = await service.refresh(query)
        assert [i.detection.news_break_at for i in initial.incidents] == [
            rows[3].published_at,
            rows[2].published_at,
        ]
        feed.now += NewsFeedScheduler.interval
        await feed.poll(rows[0], rows[1], rows[4])
    else:
        await feed.poll(*(rows if arrival == "backfill" else rows[::-1]))
    recent = await service.refresh(query)
    assert len(recent.incidents) == recent.total_incident_count == 2
    feed.now += NewsFeedScheduler.interval
    await feed.poll(rows[-1])
    assert len(feed.repo.news_observations) == len(rows)
    refreshed = await service.refresh(query)
    assert refreshed.incidents == recent.incidents
    feed.now += NewsFeedScheduler.interval
    assert {obs.item.title for obs in feed.repo.news_observations.values()} == {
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
        assert incident.detection.verified_at == BACKFILL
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
    "uncertain",
    ["overlap", "estimated", "missing", "partial_place", "secondary", "end", "index"],
)
async def test_flood_period_requires_one_located_match_and_dated_evidence(uncertain):
    feed = FloodReplay()
    when = {"end": nov(13), "index": None}.get(uncertain, nov(11))
    await feed.poll(report("story", when, "Floods damage 20 homes"))
    event = episode(9, 12, 12)
    events = (event,)
    if uncertain == "overlap":
        events += (episode(10, 13, 11),)
    elif uncertain == "secondary":
        events = (episode(9, 12, 12, authority=SourceAuthority.SECONDARY),)
    elif uncertain == "estimated":
        events = (replace(event, geometry=replace(event.geometry, estimated=True)),)
    elif uncertain == "missing":
        events = (replace(event, geometry=None),)
    elif uncertain == "partial_place":
        events = (replace(event, location="Quảng Ngãi"),)
    snapshot = await feed.projection(*events).refresh(
        ActiveIncidentsQuery(time_window_days=30)
    )
    assert len(snapshot.incidents) == len(events) + 1
    assert all(i.detection.verified_at is None for i in snapshot.incidents)
    (unresolved,) = [i for i in snapshot.incidents if i.is_news_candidate]
    assert unresolved.source.canonical_url == feed.items[0].canonical_url


async def test_wider_evidence_lookup_does_not_expand_news_coverage():
    feed = FloodReplay()
    await feed.poll(
        report("local", nov(25), "Floods damage 20 homes"),
        replace(
            report("elsewhere", nov(26), "Floods displace 100 families"),
            title="Floods displace 100 families in Da Nang",
        ),
    )
    snapshot = await feed.projection(episode(24, 29, 28)).refresh(
        ActiveIncidentsQuery(time_window_days=7)
    )
    (incident,) = snapshot.incidents
    assert incident.detection.news_break_at == nov(25)
    flood = next(c for c in snapshot.coverage if c.disaster is Disaster.FLOOD)
    assert flood.incident_count == 1
    assert not any("Provisional news" in warning for warning in snapshot.warnings)
    assert len(await feed.repo.latest_incident_candidates(since=nov(24))) == 2


async def test_corrected_location_cannot_verify_another_story_at_the_old_place():
    feed = FloodReplay()
    original = report("road", nov(11), "Floods damage 20 homes")
    await feed.poll(
        original, report("families", nov(11), "Floods displace 100 families")
    )
    feed.now += NewsFeedScheduler.interval
    await feed.poll(
        replace(
            original,
            title="Floods damage 20 homes in Bình Sơn, Quảng Ngãi",
            updated_at=feed.now,
        ),
    )
    event = replace(episode(9, 12, 12), location="Bình Sơn, Quảng Ngãi")
    snapshot = await feed.projection(event).refresh(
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
    feed = FloodReplay()
    story = report("flood", nov(11), "Floods damage 20 homes")
    await feed.poll(story)
    service = feed.projection(episode(9, 12, 12), episode(24, 29, 28))
    query = ActiveIncidentsQuery(time_window_days=30)
    later, earlier = (await service.refresh(query)).incidents
    assert earlier.detection.verified_at == feed.now
    assert later.detection.verified_at is None

    feed.now += NewsFeedScheduler.interval
    await feed.poll(replace(story, published_at=nov(28), updated_at=feed.now))
    later, earlier = (await service.refresh(query)).incidents
    assert earlier.detection.verified_at is None
    assert later.detection.first_observed_at == BACKFILL
    assert later.detection.news_break_at == nov(28)
    assert later.detection.verified_at == feed.now


async def test_historical_news_coverage_needs_publication_inside_the_requested_dates():
    feed = FloodReplay()
    inside = report("inside", nov(12), "Floods destroy 20 homes")
    feed.now = nov(8)
    await feed.poll(replace(inside, published_at=None, indexed_at=feed.now))
    feed.now = BACKFILL
    await feed.poll(
        inside,
        report("later", nov(28), "Floods destroy 30 homes"),
        replace(report("index", None, "Floods destroy 40 homes"), indexed_at=nov(11)),
    )
    service = feed.projection()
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


async def test_historical_cutoff_applies_to_each_source_in_a_daily_candidate():
    feed = FloodReplay()
    morning = report("morning", nov(12, 8), "Floods destroy 20 homes")
    evening = report("evening", nov(12, 19), "Floods destroy 30 homes")
    await feed.poll(morning, evening)
    service = feed.projection()
    query = ActiveIncidentsQuery(
        view=IncidentView.HISTORICAL,
        occurrence_start=nov(9),
        occurrence_end=nov(12, 12),
    )
    (early,) = (await service.refresh(query)).incidents
    assert [s.canonical_url for s in early.evidence_sources] == [morning.canonical_url]
    (later,) = (await service.refresh(replace(query, occurrence_end=nov(13)))).incidents
    assert {s.canonical_url for s in later.evidence_sources} == {
        morning.canonical_url,
        evening.canonical_url,
    }


@pytest.mark.parametrize("term", ["Local news", "20 homes", "Quảng Ngãi"])
async def test_provider_event_search_includes_attached_news_and_unicode_location(term):
    feed = FloodReplay()
    await feed.poll(report("morning", nov(12, 8), "Floods destroy 20 homes"))
    service = feed.projection(episode(9, 12, 12))
    snapshot = await service.refresh(
        ActiveIncidentsQuery(time_window_days=30, search=term)
    )
    assert [row.event_id for row in snapshot.incidents] == ["flood-9"]


async def test_midnight_correction_keeps_followup_reports_with_their_flood_period():
    feed = FloodReplay()
    boundary = nov(13)
    original = report(
        "changed", boundary - timedelta(minutes=1), "Floods damage 20 homes"
    )
    await feed.poll(original)
    feed.now += NewsFeedScheduler.interval
    corrected = replace(original, published_at=boundary, updated_at=feed.now)
    await feed.poll(corrected)
    feed.now += NewsFeedScheduler.interval
    early = report("roads", nov(12, 8), "Floods displace 100 families")
    later = report("farms", nov(13, 8), "Floods damage 30 homes")
    await feed.poll(early, later)

    first, second = episode(9, 12, 11), episode(13, 16, 15)
    snapshot = await feed.projection(first, second).refresh(
        ActiveIncidentsQuery(time_window_days=30)
    )
    assert len(snapshot.incidents) == 2
    by_event = {
        incident.event_id: {
            source.canonical_url for source in incident.evidence_sources
        }
        for incident in snapshot.incidents
    }
    assert by_event == {
        first.event_id: {first.source.canonical_url, early.canonical_url},
        second.event_id: {
            second.source.canonical_url,
            corrected.canonical_url,
            later.canonical_url,
        },
    }


async def test_news_publication_cannot_target_imagery_or_time_specific_evidence():
    from disaster_monitor.application.incidents.evidence_context import (
        IncidentEvidenceContextReader,
    )
    from disaster_monitor.application.incidents.imagery_context import (
        ActiveIncidentImageryContextReader,
    )

    feed = FloodReplay()
    published = BACKFILL - timedelta(hours=1)
    await feed.poll(report("article", published, "Floods damage 20 homes"))
    service = feed.projection()
    (lead,) = (await service.execute()).incidents
    assert lead.is_news_candidate
    assert lead.source.published_at == published
    assert (
        await ActiveIncidentImageryContextReader(service).get_imagery_context(
            lead.event_id
        )
        is None
    )
    context = await IncidentEvidenceContextReader(service, StaticCountryCatalog()).read(
        lead.event_id
    )
    assert not context.media.event_time_known
    assert context.event is None
