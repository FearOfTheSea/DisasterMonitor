from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest

from disaster_monitor.application.incidents.news_projection import merge_news_candidates
from disaster_monitor.application.ingestion.jobs import scheduled_job
from disaster_monitor.application.ingestion.news_candidates import (
    NewsCandidateIngestion,
)
from disaster_monitor.application.ingestion.news_jobs import NewsFeedScheduler
from disaster_monitor.application.ingestion.watch_jobs import IncidentWatchWorker
from disaster_monitor.domain.disaster import Disaster, SourceReference
from disaster_monitor.domain.news import (
    IncidentCandidate,
    IncidentCandidateStatus,
    NewsFeedItem,
    NewsObservation,
)
from disaster_monitor.domain.operations import IngestJobStatus
from disaster_monitor.infrastructure.news.feeds import GdeltDocNewsFeed
from disaster_monitor.infrastructure.operations.memory_repository import (
    InMemoryOperationalRepository,
)
from disaster_monitor.infrastructure.operations.postgres_repository import (
    PostgresOperationalRepository,
)
from disaster_monitor.presentation.http.active_incident_serialization import (
    active_incident_response,
)


def wildfire_candidate(now):
    identity = uuid4().hex
    source = SourceReference(
        source_id="gdelt-news",
        publisher="Associated Press",
        title="Major wildfire forces evacuations near Test Region",
        canonical_url=f"https://apnews.com/article/{identity}",
        published_at=now - timedelta(hours=1),
        updated_at=None,
        retrieved_at=now,
    )
    return IncidentCandidate(
        candidate_id=f"news-candidate:{identity}",
        revision_id=f"news-candidate:{identity}:1",
        disaster=Disaster.WILDFIRE,
        location="Test Region",
        event_time=now - timedelta(hours=1),
        status=IncidentCandidateStatus.PROVISIONAL_NEWS_DETECTED,
        sources=(source,),
        news_break_at=now - timedelta(hours=1),
        first_observed_at=now,
        candidate_created_at=now,
    )


@pytest.mark.postgres
async def test_postgres_news_candidate_survives_repository_recreation(
    postgres_dsn: str,
) -> None:
    repository = PostgresOperationalRepository(postgres_dsn)
    await repository.migrate()
    now = datetime.now(UTC)
    candidate = wildfire_candidate(now)
    assert await repository.append_incident_candidate(candidate)
    reopened = PostgresOperationalRepository(postgres_dsn)

    assert candidate in await reopened.latest_incident_candidates(
        since=now - timedelta(days=1)
    )


async def test_unknown_publication_and_distinct_indexing(store):
    repository = store
    now = datetime.now(UTC)
    identity = uuid4().hex
    observation = NewsObservation(
        identity,
        "gdelt-news",
        NewsFeedItem(
            identity,
            "Unfamiliar News",
            "Drought reporting",
            f"https://news.example/{identity}",
            published_at=None,
            updated_at=None,
            indexed_at=now,
        ),
        now,
    )
    for suffix, item in (
        ("future", replace(observation.item, indexed_at=now + timedelta(minutes=1))),
        ("other", replace(observation.item, external_id="other")),
    ):
        assert await repository.append_news_observation(
            replace(observation, observation_id=identity + suffix, item=item)
        )
    assert await repository.timed_news_observations(observation) == ()
    assert await repository.append_news_observation(observation)
    later = replace(
        observation,
        observation_id=identity + "later",
        observed_at=now + timedelta(minutes=1),
        item=replace(observation.item, title="Updated report"),
    )
    assert await repository.append_news_observation(later)
    assert await repository.timed_news_observations(observation) == (observation, later)
    assert await repository.read_news_observation(identity) == observation


@pytest.fixture(params=["memory", pytest.param("postgres", marks=pytest.mark.postgres)])
async def store(request):
    if request.param == "memory":
        return InMemoryOperationalRepository()
    repository = PostgresOperationalRepository(request.getfixturevalue("postgres_dsn"))
    await repository.migrate()
    return repository


async def test_candidate_window_applies_after_revision_selection(store):
    now = datetime.now(UTC)
    first = wildfire_candidate(now)
    earlier = now - timedelta(days=2)
    revised = replace(
        first,
        revision_id=first.revision_id + "2",
        news_break_at=earlier,
        event_time=earlier,
        candidate_created_at=now + timedelta(seconds=1),
    )
    await store.append_incident_candidate(first)
    await store.append_incident_candidate(revised)
    cutoff = now - timedelta(days=1)
    assert first not in await store.latest_incident_candidates(since=cutoff)
    assert first not in await store.latest_incident_candidates(
        since=cutoff, clock="event_time"
    )
    assert revised in await store.latest_incident_candidates(since=earlier)
    assert revised in await store.latest_incident_candidates(
        since=cutoff, clock="first_observed_at"
    )
    # Publisher enrichment after the first index sighting enters the report
    # window without rewriting the original news break.
    enriched = replace(
        revised,
        revision_id=revised.revision_id + "3",
        event_time=first.event_time,
        candidate_created_at=now + timedelta(seconds=2),
    )
    await store.append_incident_candidate(enriched)
    assert enriched not in await store.latest_incident_candidates(since=cutoff)
    assert enriched in await store.latest_incident_candidates(
        since=cutoff, clock="event_time"
    )


async def test_concurrent_candidate_updates_keep_richer_evidence_then_review(store):
    now = datetime.now(UTC)
    first = wildfire_candidate(now)
    source = replace(
        first.sources[0],
        canonical_url="https://daily.example/second",
        publication_precision="day",
    )
    # The revision suffix is an opaque hash, not a time sequence.
    richer = replace(
        first, revision_id=first.candidate_id + ":0", sources=(*first.sources, source)
    )
    for revision in (first, richer):
        await store.append_incident_candidate(revision)
    since = now - timedelta(days=1)
    assert richer in await store.latest_incident_candidates(since=since)
    rejected = replace(
        richer,
        revision_id=first.candidate_id + ":00",
        status=IncidentCandidateStatus.REJECTED,
        rejected_at=now,
    )
    await store.append_incident_candidate(rejected)
    assert rejected in await store.latest_incident_candidates(since=since)


async def test_gdelt_index_only_impact_is_provisional_and_replay_safe(store):
    now = datetime(2026, 9, 10, 0, 5, tzinfo=UTC)
    indexed = now - timedelta(minutes=10)
    place = "Test Region " + uuid4().hex
    rows = [
        {
            "url": f"https://news.example/{uuid4().hex}",
            "title": f"{title} near {place}",
            "seendate": indexed.strftime("%Y%m%dT%H%M%SZ"),
        }
        for title in (
            "Major wildfire forces evacuations",
            "Major flood warning issued",
            "Major earthquake drill",
            "Powerful cyclone could trigger evacuations",
        )
    ]

    def respond(request):
        assert request.url.params["startdatetime"] == "20260909233500"
        return httpx.Response(200, json={"articles": rows})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        service = NewsCandidateIngestion(
            GdeltDocNewsFeed(client=client), store, clock=lambda: now
        )
        queue = InMemoryOperationalRepository()
        worker = IncidentWatchWorker(
            queue, None, news_refreshers={"gdelt-news": service}, clock=lambda: now
        )
        assert await NewsFeedScheduler(queue, ("gdelt-news",)).enqueue_due(now=now) == 1
        assert await worker.run_once("news")
        rows[0]["seendate"] = now.strftime("%Y%m%dT%H%M%SZ")
        replay = await service.refresh()
        assert replay.observations_inserted == replay.candidates_inserted == 0

    candidates = await store.latest_incident_candidates(since=indexed)
    (candidate,) = [c for c in candidates if c.location == place]
    assert candidate.disaster is Disaster.WILDFIRE
    assert candidate.news_break_at == indexed
    assert candidate.first_observed_at == now
    assert candidate.sources[0].published_at is None
    assert candidate.sources[0].publication_precision == "unknown"
    (incident,) = merge_news_candidates((), (candidate,), visible_at=now)
    assert (
        incident.verification_status
        is IncidentCandidateStatus.PROVISIONAL_NEWS_DETECTED
    )
    response = active_incident_response(incident)
    assert response.event_time is None and response.event_time_basis == "unknown"
    assert response.detection.news_break_at is None


@pytest.mark.parametrize("placeholder", [True, False])
async def test_simultaneous_revisions_prefer_dated_evidence_over_opaque_id(
    store, placeholder
):
    dated = wildfire_candidate(datetime.now(UTC))
    lead = replace(
        dated,
        revision_id=dated.revision_id + "z",
        sources=(
            replace(
                dated.sources[0],
                published_at=dated.news_break_at if placeholder else None,
                publication_precision="unknown",
            ),
        ),
    )
    await store.append_incident_candidate(lead)
    await store.append_incident_candidate(dated)
    assert dated in await store.latest_incident_candidates(since=dated.news_break_at)
    second = replace(lead.sources[0], canonical_url="https://daily.example/second")
    broader = replace(
        lead, revision_id=dated.revision_id + "0", sources=(*lead.sources, second)
    )
    await store.append_incident_candidate(broader)
    assert broader in await store.latest_incident_candidates(since=dated.news_break_at)


@pytest.mark.parametrize("updated", [False, True])
def test_unknown_precision_never_supplies_a_news_occurrence_clock(updated):
    now = datetime.now(UTC)
    dated = wildfire_candidate(now)
    source = replace(
        dated.sources[0],
        publication_precision="unknown",
        updated_at=now - timedelta(minutes=5) if updated else None,
    )
    lead = replace(dated, sources=(source,))
    (incident,) = merge_news_candidates((), (lead,), visible_at=now)
    response = active_incident_response(incident)
    assert response.event_time is None
    assert response.detection.news_break_at is None
    for attribution in (response.source, *response.evidence_sources):
        assert attribution.published_at is None
        assert attribution.updated_at == source.updated_at
        assert attribution.source_age_seconds == (300 if updated else None)
    assert source.published_at == dated.news_break_at


def test_mixed_legacy_candidate_uses_the_dated_source_for_reconciliation():
    now = datetime.now(UTC)
    dated = wildfire_candidate(now)
    old = now - timedelta(days=5)
    placeholder = replace(
        dated.sources[0],
        canonical_url="https://daily.example/old",
        published_at=old,
        publication_precision="unknown",
    )
    mixed = replace(
        dated, sources=(placeholder, *dated.sources), event_time=old, news_break_at=old
    )
    (projected,) = merge_news_candidates((), (mixed,), visible_at=now)
    assert projected.event_time == dated.event_time
    assert projected.source == dated.sources[0]
    provider = replace(
        projected,
        event_id="provider",
        news_candidate_id=None,
        event_time=old,
        verification_status=IncidentCandidateStatus.SOURCE_BACKED,
    )
    assert len(merge_news_candidates((provider,), (mixed,), visible_at=now)) == 2


class ReplayFeed:
    source_id = "test-news"

    def __init__(self, *items):
        self.items = items

    async def fetch_since(self, *, since, now):
        return self.items


async def test_reworded_impact_after_warning_keeps_detection_across_midnight(store):
    key = uuid4().hex
    midnight = datetime(2026, 9, 9, tzinfo=UTC)
    now = midnight - timedelta(minutes=5)
    warning = NewsFeedItem(
        key,
        "Daily",
        f"Flood warning in {key}",
        f"https://daily.example/{key}",
        None,
        None,
        indexed_at=now,
    )
    feed = ReplayFeed(warning)
    service = NewsCandidateIngestion(feed, store, clock=lambda: now)
    assert (await service.refresh()).candidates_inserted == 0
    detected = now = midnight + timedelta(minutes=5)
    lead = replace(
        warning, title=f"Flood destroys 20 homes in {key}", indexed_at=midnight
    )
    feed.items = (lead,)
    assert (await service.refresh()).candidates_inserted == 1
    now += timedelta(minutes=5)
    published = midnight - timedelta(minutes=2)
    revised = replace(
        lead, title=f"Flood displaces 300 families in {key}", published_at=published
    )
    feed.items = (revised,)
    assert (await service.refresh()).candidates_inserted == 1
    feed.items = (lead, revised)
    assert (await service.refresh()).candidates_inserted == 0
    candidates = await store.latest_incident_candidates(since=published)
    (candidate,) = [c for c in candidates if c.location == key]
    assert candidate.first_observed_at == detected
    assert candidate.news_break_at == candidate.event_time == published
    assert candidate.sources[0].title == revised.title
    assert candidate.status is IncidentCandidateStatus.PROVISIONAL_NEWS_DETECTED


@pytest.mark.parametrize("indexed", [False, True])
async def test_retry_cannot_revive_an_impact_superseded_by_a_warning(store, indexed):
    now = datetime.now(UTC)
    key = uuid4().hex
    warning = NewsFeedItem(
        key,
        "Daily",
        f"Flood warning in {key}",
        f"https://daily.example/{key}",
        now - timedelta(minutes=20),
        now - timedelta(minutes=5),
    )
    stale = replace(
        warning,
        title=f"Major flood destroys homes in {key}",
        updated_at=now - timedelta(minutes=10),
    )
    if indexed:
        stale = replace(stale, published_at=None, updated_at=None, indexed_at=now)

    feed = ReplayFeed(stale, warning)
    service = NewsCandidateIngestion(feed, store, clock=lambda: now)
    first = await service.refresh()
    assert first.observations_inserted == 2 and first.candidates_inserted == 0
    feed.items = (stale,)
    retry = await NewsCandidateIngestion(feed, store, clock=lambda: now).refresh()
    assert retry.observations_inserted == retry.candidates_inserted == 0
    # Same external ID at another URL and a genuinely newer correction both qualify.
    feed.items = (
        replace(
            stale,
            canonical_url=f"https://other.example/{key}",
            title=stale.title + " North",
        ),
        replace(warning, title=stale.title, updated_at=now),
    )
    assert (await service.refresh()).candidates_inserted == 2


async def test_news_schedule_lookup_is_scoped_to_earlier_feed_buckets(store):
    now = datetime.now(UTC)
    source = "news-" + uuid4().hex
    current = scheduled_job(
        source_id=source, request_identity=source, scheduled_for=now
    )
    for identity, minutes in ((source, -60), ("other", -15), (source, 0), (source, 15)):
        job = scheduled_job(
            source_id=source,
            request_identity=identity,
            scheduled_for=now + timedelta(minutes=minutes),
        )
        await store.enqueue(replace(job, status=IngestJobStatus.DEAD_LETTER))
    assert await store.previous_schedule(current) == now - timedelta(hours=1)


@pytest.mark.parametrize("forward", [True, False])
async def test_matching_follows_corrected_utc_day_without_reusing_the_old_episode(
    store, forward
):
    place = uuid4().hex
    midnight = datetime(2026, 9, 9, tzinfo=UTC)
    old, new = midnight - timedelta(minutes=2), midnight + timedelta(minutes=1)
    if not forward:
        old, new = new, old
    now = old + timedelta(seconds=30)
    first = NewsFeedItem(
        place,
        "Daily",
        f"Flood destroys 20 homes in {place}",
        f"https://daily.example/{place}",
        old,
        None,
    )
    feed = ReplayFeed(first)
    service = NewsCandidateIngestion(feed, store, clock=lambda: now)
    since = midnight - timedelta(days=2)

    async def episodes():
        return [
            item
            for item in await store.latest_incident_candidates(since=since)
            if item.location == place
        ]

    await service.refresh()
    (original,) = await episodes()
    now = midnight + timedelta(minutes=5)
    revised = replace(first, published_at=new, updated_at=now)
    feed.items = (revised,)
    await service.refresh()
    (corrected,) = await episodes()
    assert corrected.event_time == new
    assert corrected.candidate_id == original.candidate_id
    assert corrected.first_observed_at == original.first_observed_at

    now += timedelta(minutes=5)
    other = replace(
        first,
        external_id=place + "-other",
        canonical_url=first.canonical_url + "-other",
    )
    corroboration = replace(
        first,
        external_id=place + "-also",
        canonical_url=first.canonical_url + "-also",
        published_at=new,
    )
    for report in (corroboration, other):
        feed.items = (report,)
        assert (await service.refresh()).candidates_inserted == 1
        now += timedelta(minutes=5)

    current = await episodes()
    assert len(current) == 2
    by_id = {
        item.candidate_id: {s.canonical_url for s in item.sources} for item in current
    }
    assert by_id.pop(original.candidate_id) == {
        first.canonical_url,
        corroboration.canonical_url,
    }
    assert list(by_id.values()) == [{other.canonical_url}]
    for report in (first, revised, other, corroboration):
        feed.items = (report,)
        assert (await service.refresh()).candidates_inserted == 0


def test_publisher_time_is_not_the_occurrence_time_of_a_standalone_lead():
    now = datetime(2026, 9, 9, 12, tzinfo=UTC)
    candidate = wildfire_candidate(now)
    (lead,) = merge_news_candidates((), (candidate,), visible_at=now)
    response = active_incident_response(lead)
    assert response.event_time is None
    assert response.event_time_basis == "unknown"
    assert response.source.published_at == candidate.news_break_at
    assert response.detection.news_break_at == candidate.news_break_at
