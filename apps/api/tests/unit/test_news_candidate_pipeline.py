from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from disaster_monitor.application.ingestion.news_candidates import (
    NewsCandidateIngestion,
)
from disaster_monitor.application.ingestion.news_jobs import NewsFeedScheduler
from disaster_monitor.domain.disaster import Disaster
from disaster_monitor.domain.news import (
    IncidentCandidateStatus,
    NewsFeedItem,
)
from disaster_monitor.infrastructure.operations.memory_repository import (
    InMemoryOperationalRepository,
)

NOW = datetime(2026, 9, 9, 12, tzinfo=UTC)


class BatchFeed:
    def __init__(self, *items: NewsFeedItem, source_id="approved-web-test-feed"):
        self.source_id = source_id
        self.items = items
        self.requests = []

    async def ingest_into(self, repo):
        return await NewsCandidateIngestion(self, repo, clock=lambda: NOW).refresh()

    async def fetch_since(self, *, since, now):
        self.requests.append((since, now))
        return self.items


@pytest.fixture
def repo():
    return InMemoryOperationalRepository()


@pytest.fixture
def story():
    return NewsFeedItem(
        external_id="ap-antalya-1",
        publisher="Associated Press",
        title="Wildfire forces evacuations near Antalya, Turkey",
        canonical_url="https://apnews.com/article/antalya-fire",
        published_at=NOW - timedelta(hours=2),
        updated_at=None,
    )


async def test_news_ingestion_persists_observation_and_publishable_candidate(
    repo,
    story,
) -> None:
    feed = BatchFeed(story)
    service = NewsCandidateIngestion(feed, repo, clock=lambda: NOW)

    result = await service.refresh()

    assert feed.requests == [(NOW - timedelta(minutes=30), NOW)]
    assert result.observations_seen == 1
    assert result.observations_inserted == 1
    assert result.candidates_inserted == 1
    (candidate,) = await repo.latest_incident_candidates(since=NOW - timedelta(days=1))
    assert candidate.disaster is Disaster.WILDFIRE
    assert candidate.status is IncidentCandidateStatus.PROVISIONAL_NEWS_DETECTED
    assert candidate.news_break_at == NOW - timedelta(hours=2)
    assert candidate.first_observed_at == NOW
    assert candidate.candidate_created_at == NOW
    assert candidate.location == "Antalya, Turkey"

    replay = await service.refresh()
    assert replay.observations_inserted == replay.candidates_inserted == 0


@pytest.mark.parametrize(
    ("title", "promoted"),
    [
        ("Markets rise after central bank decision", 0),
        ("Major flood forces evacuations in Example Province", 1),
    ],
)
async def test_discovery_from_unfamiliar_publishers_only_promotes_hazards(
    repo, story, title, promoted
):
    item = replace(
        story,
        title=title,
        publisher="unknown-local.example",
        canonical_url="https://unknown-local.example/report",
    )
    result = await BatchFeed(item, source_id="gdelt-news").ingest_into(repo)
    assert result.observations_inserted == 1
    assert result.candidates_inserted == promoted
    assert (
        len(await repo.latest_incident_candidates(since=NOW - timedelta(days=1)))
        == promoted
    )


async def test_news_scheduler_enqueues_each_feed_once_per_interval(repo) -> None:
    scheduler = NewsFeedScheduler(repo, ("source-a", "gdelt-news"))

    assert await scheduler.enqueue_due(now=NOW) == 2
    assert await scheduler.enqueue_due(now=NOW) == 0
    assert {job.source_id for job in repo.jobs.values()} == {
        "source-a",
        "gdelt-news",
    }


@pytest.mark.parametrize("same_feed", [True, False])
async def test_reports_for_same_hazard_place_and_day_retain_both_sources(
    repo, story, same_feed
):
    second = replace(
        story,
        external_id="reuters-1",
        publisher="Reuters",
        title="Major " + story.title,
        canonical_url="https://www.reuters.com/world/antalya-fire",
        published_at=NOW - timedelta(hours=1),
    )
    feeds = (
        (BatchFeed(story, second, source_id="gdelt-news"),)
        if same_feed
        else (BatchFeed(story), BatchFeed(second, source_id="approved-web-test-feed-b"))
    )
    for feed in feeds:
        await feed.ingest_into(repo)

    (candidate,) = await repo.latest_incident_candidates(since=NOW - timedelta(days=1))
    assert {s.publisher for s in candidate.sources} == {"Associated Press", "Reuters"}
    assert {s.source_id for s in candidate.sources} == {
        feed.source_id for feed in feeds
    }
    assert len(candidate.sources) == 2
    assert candidate.news_break_at == NOW - timedelta(hours=2)


async def test_future_publication_does_not_drop_a_valid_sibling(repo, story):
    future = replace(
        story, external_id="scheduled", published_at=NOW + timedelta(days=1)
    )
    result = await BatchFeed(future, story).ingest_into(repo)
    assert result.observations_seen == 2
    assert result.observations_inserted == result.candidates_inserted == 1


async def test_candidate_write_retry_uses_the_saved_first_observation(story):
    class Interrupted(InMemoryOperationalRepository):
        fail = True

        async def append_incident_candidate(self, candidate):
            if self.fail:
                self.fail = False
                raise OSError("Write interrupted")
            return await super().append_incident_candidate(candidate)

    repo = Interrupted()
    now = NOW
    service = NewsCandidateIngestion(BatchFeed(story), repo, clock=lambda: now)
    with pytest.raises(OSError):
        await service.refresh()
    now += timedelta(minutes=5)
    result = await service.refresh()
    assert result.observations_inserted == 0 and result.candidates_inserted == 1
    (candidate,) = await repo.latest_incident_candidates(since=NOW - timedelta(days=1))
    assert candidate.first_observed_at == NOW
    assert candidate.candidate_created_at == now


async def test_later_publication_metadata_promotes_a_previously_undated_lead(
    repo, story
):
    feed = BatchFeed(replace(story, published_at=None))
    service = NewsCandidateIngestion(feed, repo, clock=lambda: NOW)
    assert (await service.refresh()).candidates_inserted == 0
    feed.items = (story,)
    result = await service.refresh()
    assert result.observations_inserted == result.candidates_inserted == 1
    assert (await service.refresh()).observations_inserted == 0


async def test_new_report_does_not_reverse_a_review_decision(repo, story):
    feed = BatchFeed(story)
    now = NOW
    service = NewsCandidateIngestion(feed, repo, clock=lambda: now)
    await service.refresh()
    since = NOW - timedelta(days=1)
    (first,) = await repo.latest_incident_candidates(since=since)
    await repo.append_incident_candidate(
        replace(
            first,
            revision_id="rejected",
            status=IncidentCandidateStatus.REJECTED,
            rejected_at=NOW,
        )
    )
    feed.items = (
        replace(
            story, external_id="another", canonical_url="https://daily.example/story"
        ),
    )
    now += timedelta(minutes=10)
    await service.refresh()
    (latest,) = await repo.latest_incident_candidates(since=since)
    assert latest.status is IncidentCandidateStatus.REJECTED
    assert latest.rejected_at == NOW


async def test_distinct_non_latin_places_do_not_merge(repo, story):
    items = (
        replace(
            story,
            title=f"Major wildfire forces evacuations near {city}",
            canonical_url=f"https://daily.example/{i}",
        )
        for i, city in enumerate(("東京", "大阪"))
    )
    await BatchFeed(*items).ingest_into(repo)
    candidates = await repo.latest_incident_candidates(since=NOW - timedelta(days=1))
    assert {c.location for c in candidates} == {"東京", "大阪"}


async def test_corrected_headline_preserves_first_detection_and_resists_replay(
    repo, story
):
    feed = BatchFeed(story)
    now = NOW
    service = NewsCandidateIngestion(feed, repo, clock=lambda: now)
    await service.refresh()
    now += timedelta(minutes=10)
    corrected = replace(story, title="Major " + story.title, updated_at=now)
    feed.items = (corrected,)
    assert (await service.refresh()).candidates_inserted == 1
    now += timedelta(minutes=5)
    stale = replace(story, updated_at=NOW + timedelta(minutes=2))
    unmarked = replace(story, title="Deadly " + story.title)
    for old in (story, stale, unmarked):
        feed.items = (old,)
        assert (await service.refresh()).candidates_inserted == 0
    (latest,) = await repo.latest_incident_candidates(since=NOW - timedelta(days=1))
    assert latest.first_observed_at == NOW
    assert latest.sources[0].title == corrected.title


async def test_earlier_index_only_detection_survives_later_publisher_report(
    repo, story
):
    indexed = NOW - timedelta(minutes=10)
    item = replace(story, published_at=None, indexed_at=indexed)
    await BatchFeed(item).ingest_into(repo)
    later = NOW + timedelta(minutes=15)
    dated = replace(
        story, canonical_url="https://daily.example/fire", published_at=later
    )
    service = NewsCandidateIngestion(BatchFeed(dated), repo, clock=lambda: later)
    assert (await service.refresh()).candidates_inserted == 1
    (candidate,) = await repo.latest_incident_candidates(since=indexed)
    assert len(candidate.sources) == 2
    assert candidate.first_observed_at == NOW
    assert candidate.news_break_at == indexed
    assert candidate.event_time == later


@pytest.mark.parametrize("initial", [None, NOW + timedelta(hours=1)])
async def test_first_usable_index_time_can_repair_an_undated_observation(
    repo, story, initial
):
    item = replace(story, published_at=None, indexed_at=initial)
    feed = BatchFeed(item)
    now = NOW
    service = NewsCandidateIngestion(feed, repo, clock=lambda: now)
    assert (await service.refresh()).candidates_inserted == 0
    now += timedelta(minutes=15)
    feed.items = (replace(item, indexed_at=NOW),)
    repaired = await service.refresh()
    assert repaired.observations_inserted == repaired.candidates_inserted == 1
    feed.items = (replace(item, indexed_at=now),)
    replay = await service.refresh()
    assert replay.observations_inserted == replay.candidates_inserted == 0
    (candidate,) = await repo.latest_incident_candidates(since=NOW)
    assert candidate.first_observed_at == now
    assert candidate.news_break_at == NOW
    assert candidate.sources[0].published_at is None


@pytest.mark.parametrize(
    "minute, repaired",
    [
        (-2, None),
        (1, None),
        (-2, "clock"),
        (-2, "headline"),
        (-2, "warning"),
        (-2, "routine"),
    ],
)
async def test_publisher_enrichment_keeps_indexed_identity_across_midnight(
    repo, story, minute, repaired
):
    midnight = NOW.replace(hour=0)
    now = midnight + timedelta(minutes=5)
    lead = replace(story, published_at=None, indexed_at=midnight + timedelta(minutes=2))
    feed = BatchFeed(lead)
    service = NewsCandidateIngestion(feed, repo, clock=lambda: now)
    if repaired:
        original = replace(lead, indexed_at=None)
        if repaired == "routine":
            original = replace(
                story,
                title="Wildfire near Antalya",
                published_at=midnight - timedelta(minutes=5),
            )
        if repaired == "headline":
            original = replace(original, title="Wildfire near Antalya")
        if repaired == "warning":
            original = replace(
                lead,
                title="Major wildfire warning near Antalya",
                indexed_at=midnight - timedelta(minutes=5),
            )
        feed.items = (original,)
        assert (await service.refresh()).candidates_inserted == 0
        feed.items = (lead,)
    await service.refresh()
    since = midnight - timedelta(days=1)
    (first,) = await repo.latest_incident_candidates(since=since)
    now += timedelta(minutes=5)
    published = midnight + timedelta(minutes=minute)
    dated = replace(lead, published_at=published, indexed_at=None)
    feed.items = (dated,)
    assert (await service.refresh()).candidates_inserted == 1
    (latest,) = await repo.latest_incident_candidates(since=since)
    assert latest.candidate_id == first.candidate_id
    assert latest.first_observed_at == midnight + timedelta(minutes=5)
    assert latest.news_break_at == latest.event_time == published
    assert latest.candidate_created_at == latest.sources[0].retrieved_at == now
    assert latest.sources[0].published_at == published
    assert latest.status is IncidentCandidateStatus.PROVISIONAL_NEWS_DETECTED
    assert latest.verified_at is None
    for item in (lead, dated):
        feed.items = (item,)
        assert (await service.refresh()).candidates_inserted == 0


@pytest.mark.parametrize("different", ["canonical_url", "external_id", "source_id"])
async def test_independent_stories_do_not_bridge_evidence_days(repo, story, different):
    now = NOW.replace(hour=0, minute=5)
    feed = BatchFeed(replace(story, published_at=None, indexed_at=now))
    service = NewsCandidateIngestion(feed, repo, clock=lambda: now)
    await service.refresh()
    prior = replace(story, published_at=now - timedelta(minutes=7))
    if different == "source_id":
        feed.source_id = "another-feed"
    else:
        prior = replace(prior, **{different: "https://daily.example/another"})
    feed.items = (prior,)
    await service.refresh()
    candidates = await repo.latest_incident_candidates(since=now - timedelta(days=1))
    assert len(candidates) == 2


@pytest.mark.parametrize("minute, undated", [(-2, False), (1, False), (-2, True)])
async def test_index_refresh_cannot_erase_a_known_publication(
    repo, story, minute, undated
):
    midnight = NOW.replace(hour=0)
    now = midnight + timedelta(minutes=5)
    story = replace(story, published_at=midnight + timedelta(minutes=minute))
    feed = BatchFeed(story)
    service = NewsCandidateIngestion(feed, repo, clock=lambda: now)
    if undated:
        feed.items = (replace(story, published_at=None),)
        assert (await service.refresh()).candidates_inserted == 0
        feed.items = (story,)
    await service.refresh()
    now += timedelta(minutes=5)
    feed.items = (replace(story, published_at=None, indexed_at=now),)
    result = await service.refresh()
    assert result.observations_inserted == 1
    assert result.candidates_inserted == 0
    (latest,) = await repo.latest_incident_candidates(
        since=midnight - timedelta(days=1)
    )
    assert latest.sources[0].published_at == story.published_at
    assert latest.first_observed_at == midnight + timedelta(minutes=5)


async def test_later_edits_preserve_original_index_detection(repo, story):
    now = NOW
    lead = replace(story, published_at=None, indexed_at=now)
    feed = BatchFeed(lead)
    service = NewsCandidateIngestion(feed, repo, clock=lambda: now)
    await service.refresh()
    now += timedelta(minutes=5)
    dated = replace(story, published_at=now)
    feed.items = (dated,)
    await service.refresh()
    now += timedelta(minutes=5)
    feed.items = (replace(dated, updated_at=now),)
    await service.refresh()
    (latest,) = await repo.latest_incident_candidates(since=NOW)
    assert latest.news_break_at == latest.first_observed_at == NOW
    assert latest.event_time == dated.published_at
    assert latest.sources[0].updated_at == now


@pytest.mark.parametrize("published", [None, NOW])
async def test_precautionary_evacuations_and_denials_remain_observations(
    repo, story, published
):
    titles = (
        "Major flooding expected tomorrow, thousands evacuated in Riverton",
        "Major wildfire feared as families evacuated near Riverton",
        "Residents evacuated before expected major cyclone near Riverton",
        "Major flooding did not occur despite reports of deaths in Riverton",
        "Cảnh báo lũ quét có thể khiến 30 người mất tích",
        "Động đất giả định khiến 20 người thiệt mạng",
        "Banjir diperkirakan meluas, 300 warga dievakuasi",
        "Risque d’inondations : 200 personnes évacuées",
        "Inundaciones: 0 personas evacuadas",
        "Cháy rừng: 0 người thiệt mạng",
        "Lũ quét tại Lào Cai, một vụ nổ súng khiến 2 người thiệt mạng",
        "Banjir di Bandung, 5 orang tewas dalam penembakan",
        "Flood update: cholera kills five in Riverton",
        "Forecast: flash floods displace 200 families",
        "Earthquake drill leaves 7 injured",
        "Wildfire could destroy 200 homes",
        "Flood leaves 0 homeless",
        "Floods in Riverton Could Displace 300 Families",
        "Floods in Riverton Never Displaced 500 People",
        "Floods in Riverton Never Killed 300 People",
        "Floods in Riverton Have Not Killed 300 People",
        "Floods in Riverton: conflict displaces 500 families",
        "Floods in Riverton, storms destroy 200 homes",
        "Floods in Riverton, Storms Destroy 200 Homes",
        "Floods in Phước Giang, Quảng Ngãi could displace twenty families",
        "Floods in Phước Giang, Quảng Ngãi displaced zero families",
        "Floods did not displace hundreds of families",
        "Floods did not displace hundreds of families but could damage 40 homes",
        "Floods never killed thousands of people",
        "No reports of 300 families displaced by floods",
        "No reports of hundreds of people injured in floods",
        "No reports of hundreds of homes destroyed by floods",
        "No reports of 30 killed in an earthquake",
        "Zero families displaced by floods",
        "0,000 dead after floods",
        "Floods, 0 people displaced",
        "0 people injured after earthquake",
        "No homes destroyed by wildfires",
        "No families were killed in floods in Riverton",
        "Floods may force 200 people from their homes",
        "Floods did not force thousands of residents to evacuate",
        "Floods did not drive hundreds of families from their homes",
        "No one injured after earthquake near Riverton",
        "Not one person injured by flooding",
        "400 families displaced by floods every year",
        "9–12 and 24–29 November floods displaced 300 families",
        "9–12 November and 24–29 November floods displaced 300 families",
        "Hai đợt lũ 9–12 và 24–29/11, nước sông Vệ tràn bờ ở Phước Giang, Quảng Ngãi",
        "Floods destroy 500 homes in 2018",
        "1,000 homes destroyed in floods in 2018",
        "1,000 homes destroyed in floods in 2029",
        "What happens if more than 300 families displaced by floods require shelter?",
        "Forecast: 200 homes destroyed by wildfires",
        "Drill simulates 50 people injured in a quake",
        "More than 300 people displaced by conflict seek shelter from floods",
        "200 cattle displaced by flooding",
        "Up to 200 homes could be destroyed by floods",
        "If 300 families displaced by floods need food, how can we help?",
        "At least 100 homes feared destroyed by floods",
        "Three homes damaged in a fire after earthquake",
        "Floods displace more than 200 cattle",
        "No deaths reported after earthquake",
        "No reports of deaths after the earthquake",
        "No flood deaths in Riverton",
        "No reports of missing people after flood",
        "No emergency evacuations after the wildfire",
        "Flood did not kill anyone",
        "Earthquake killed no one in Riverton",
        "Zero confirmed deaths after the wildfire",
        "Flood left no one missing",
        "No evacuations after wildfire in Riverton",
        "No major flood in Riverton",
        "No one was killed in the earthquake",
        "No one died in floods near Riverton",
        "Not one person died in the earthquake",
        "Zero people died in flash floods",
        "0 die after the earthquake",
        "Police deny reports that four died in floods",
        "No evidence that four people died in floods",
        "Flood kills no people",
        "What happens if five people die in floods?",
        "Four cattle died in floods",
        "What if 5 people die in floods?",
        "If three people die in floods, what happens next?",
        "Experts ask how many would die in a flood",
        "No one has died in floods in Riverton",
        "Not one child died in floods",
        "Two children drowned in floods last year",
        "Video shows how 4 people die in floods in a simulation",
        "Simulation: 12 people died in the landslide",
        "Two people die in collision after earthquake",
        "Four died in floods 20 years ago",
        "Earthquake leaves 0 dead",
        "Nobody missing after flooding",
        "Flood claims of missing people denied by police",
        "Flood study: 200 homes at risk",
        "What if flash floods displace 200 families?",
        "Scenario: quake leaves 7 injured",
        "Thousands flee wildfire before it strikes",
        "Model shows how wildfire destroys 300 homes",
        "What happens if a major flood destroys homes in Riverton?",
        "What to do when a major wildfire burns homes nearby",
        "What if a major quake strikes and thousands are displaced?",
    )
    feed = BatchFeed(
        *(
            replace(story, title=title, published_at=published, indexed_at=NOW)
            for title in titles
        )
    )
    result = await feed.ingest_into(repo)
    assert result.observations_inserted == len(titles)
    assert result.candidates_inserted == 0


@pytest.mark.parametrize(
    "title",
    [
        "Major flood destroys homes in Riverton",
        "No deaths as wildfire forces evacuations near Riverton",
        "No flood deaths as flash floods displace 200 families",
        "Flood kills no fewer than three people",
        "Flood kills three in Riverton, nobody missing",
        "Flash floods displace 200 families with no reported deaths",
        "Major wildfire burns homes in Riverton",
        "Wildfire destroys 200 homes",
        "Flash floods displace 200 families",
        "Floods force 200 people from their homes",
        "Floods drove 200 families from their homes",
        "Floods in Riverton force 200 families to flee",
        "Floods force hundreds of families to leave their homes",
        "Floods forced thousands of residents to evacuate",
        "Flood leaves 200 homeless",
        "Quake leaves 7 injured",
        "More than 3,000 people displaced by floods in Riverton",
        "1,000 dead after floods",
        "No deaths as 3,000 people displaced by floods",
        "No reports of 30 killed as floods destroy twenty homes",
        "Floods did not displace hundreds, but 40 homes destroyed by flooding",
        "Floods did not displace hundreds of families but damaged 40 homes",
        "1,000 homes destroyed in floods in 2026",
        "200,000 evacuated in wildfire",
        "1,000,000 residents missing after earthquake",
        "3,200 displaced after flash flooding near Riverton",
        "15 families displaced by wildfires",
        "40 people injured after earthquake in Riverton",
        "At least 100 residents have been displaced by flooding",
        "Over 600 homes destroyed by wildfires near Riverton",
        "Flash floods displace more than 500 families",
        "Floods leave at least 200 homeless",
        "Wildfire destroys over 30 homes",
        "Floods have displaced 1200 residents in Kathmandu",
        "Four die in floods as officials investigate if a dam failed",
        "5 die after earthquake strikes Riverton",
        "At least 12 people have died in the landslide",
        "Three firefighters die battling a wildfire",
        "One woman dies in earthquake in Riverton",
        "Thousands flee wildfire",
        "Flood kills three in Riverton. Cholera outbreak investigated",
        "Three feared dead after major earthquake struck Riverton",
        "Three died when a major earthquake struck Riverton",
    ],
)
async def test_indexed_headline_reports_physical_impact(repo, story, title):
    feed = BatchFeed(replace(story, title=title, published_at=None, indexed_at=NOW))
    result = await feed.ingest_into(repo)
    assert result.candidates_inserted == 1


async def test_counted_impacts_keep_places_distinct_from_the_cause(repo, story):
    titles = (
        "Four people died in flash floods near Riverton",
        "Two children drown in floods in Riverton",
        "Five people died in floods",
        "Six people died in floods",
        "12 killed in floods near Riverton",
        "Four dead in floods near Riverton",
        "500 houses were destroyed in flash floods near Riverton",
        "Floods in Riverton have displaced 300 families",
        "Floods in New Delhi displace more than 500 families",
        "Flooding across Quảng Ngãi destroys 300 homes",
        "Earthquake near Antakya leaves 500 injured",
        "Flash floods in San José kill 4 people",
        "Floods in The Hague kill at least 10",
        "Floods in Phước Giang, Quảng Ngãi destroy 200 homes",
        "Floods in Quảng Ngãi displace hundreds of families",
        "Floods in Riverton destroy twenty homes",
        "Dozens of people killed in floods near Riverton",
        "Floods in San Jose\u0301 leave twenty people injured",
    )
    feed = BatchFeed(
        *(
            replace(
                story,
                title=title,
                external_id=str(i),
                published_at=None,
                indexed_at=NOW,
                canonical_url=f"https://daily.example/{i}",
            )
            for i, title in enumerate(titles)
        )
    )
    await feed.ingest_into(repo)
    candidates = await repo.latest_incident_candidates(since=NOW - timedelta(days=1))
    assert {c.location: len(c.sources) for c in candidates} == {
        "Riverton": 8,
        "New Delhi": 1,
        "Quảng Ngãi": 2,
        "Phước Giang, Quảng Ngãi": 1,
        "Antakya": 1,
        "San José": 2,
        "The Hague": 1,
        titles[2]: 1,
        titles[3]: 1,
    }


@pytest.mark.parametrize("newest_first", [True, False])
@pytest.mark.parametrize("older_kind", ["dated", "indexed", "future_update"])
@pytest.mark.parametrize(
    "correction",
    [
        "Major wildfire forces evacuations near Antalya",
        "Major wildfire warning near Antalya",
    ],
)
async def test_same_batch_preserves_latest_publisher_edit(
    repo, story, newest_first, older_kind, correction
):
    older = replace(story, updated_at=NOW - timedelta(minutes=10))
    if older_kind == "indexed":
        older = replace(story, published_at=None, indexed_at=NOW - timedelta(minutes=1))
    if older_kind == "future_update":
        older = replace(story, updated_at=NOW + timedelta(days=1))
    newer = replace(story, title=correction, updated_at=NOW)
    feed = BatchFeed(*((newer, older) if newest_first else (older, newer)))
    result = await feed.ingest_into(repo)
    assert result.observations_inserted == 2
    latest = await repo.latest_incident_candidates(since=story.published_at)
    assert [item.sources[0].title for item in latest] == (
        [] if "warning" in correction else [correction]
    )


@pytest.mark.parametrize(
    "title, hazard, caution",
    [
        ("Lũ quét khiến 3 người thiệt mạng tại Lào Cai", Disaster.FLOOD, "Dự báo"),
        ("Cháy rừng, 200 người được sơ tán", Disaster.WILDFIRE, "Kịch bản"),
        ("Động đất khiến 7 người tử vong", Disaster.EARTHQUAKE, "Giả định"),
        ("Inundación obligó a evacuar a 120 personas", Disaster.FLOOD, "Alerta"),
        (
            "Sạt lở đất khiến 5 người mất tích tại Đà Nẵng",
            Disaster.LANDSLIDE,
            "Diễn tập",
        ),
        (
            "Inundaciones obligan a evacuar a 300 personas en Valencia",
            Disaster.FLOOD,
            "Simulacro",
        ),
        ("Inondations à Lyon : 200 personnes évacuées", Disaster.FLOOD, "Exercice"),
        ("Banjir di Bandung, 500 warga dievakuasi", Disaster.FLOOD, "Simulasi"),
    ],
)
async def test_regional_impact_and_forecast_are_retained_separately(
    repo, story, title, hazard, caution
):
    item = replace(story, title=title, published_at=None, indexed_at=NOW)
    forecast = replace(
        item,
        title=f"{caution}: {title}",
        canonical_url="https://daily.example/forecast",
    )
    feed = BatchFeed(item, forecast)
    result = await feed.ingest_into(repo)
    assert result.observations_inserted == 2
    (candidate,) = await repo.latest_incident_candidates(since=NOW)
    assert candidate.disaster is hazard
    assert candidate.status is IncidentCandidateStatus.PROVISIONAL_NEWS_DETECTED
    (source,) = candidate.sources
    assert source.title == title and source.published_at is None


@pytest.mark.parametrize(
    "bad_update", [NOW + timedelta(days=1), NOW - timedelta(days=1)]
)
async def test_impossible_update_cannot_block_a_later_correction(
    repo, story, bad_update
):
    now = NOW
    feed = BatchFeed(replace(story, updated_at=bad_update))
    service = NewsCandidateIngestion(feed, repo, clock=lambda: now)
    assert (await service.refresh()).observations_inserted == 1
    (raw,) = repo.news_observations.values()
    assert raw.item.updated_at == bad_update
    (original,) = await repo.latest_incident_candidates(since=story.published_at)
    assert original.sources[0].updated_at is None
    now += timedelta(minutes=5)
    corrected = replace(story, title="Major " + story.title, updated_at=now)
    feed.items = (corrected,)
    assert (await service.refresh()).candidates_inserted == 1
    (latest,) = await repo.latest_incident_candidates(since=story.published_at)
    assert latest.first_observed_at == NOW
    assert latest.sources[0].updated_at == now


async def test_older_undated_edit_cannot_replace_an_explicit_update(repo, story):
    current = replace(story, published_at=None, indexed_at=NOW, updated_at=NOW)
    feed = BatchFeed(current)
    now = NOW
    service = NewsCandidateIngestion(feed, repo, clock=lambda: now)
    assert (await service.refresh()).candidates_inserted == 1
    now += timedelta(minutes=5)
    feed.items = (
        replace(
            current, title="Major " + story.title, updated_at=NOW - timedelta(minutes=1)
        ),
    )
    assert (await service.refresh()).candidates_inserted == 0


async def test_corrected_publication_after_detection_keeps_first_observation(
    repo, story
):
    now = NOW
    feed = BatchFeed(story)
    service = NewsCandidateIngestion(feed, repo, clock=lambda: now)
    await service.refresh()
    now += timedelta(minutes=15)
    published = NOW + timedelta(minutes=10)
    feed.items = (replace(story, published_at=published, updated_at=now),)
    assert (await service.refresh()).candidates_inserted == 1
    (latest,) = await repo.latest_incident_candidates(since=story.published_at)
    assert latest.first_observed_at == NOW
    assert latest.news_break_at == NOW
    assert latest.event_time == latest.sources[0].published_at == published
    assert (await service.refresh()).candidates_inserted == 0


@pytest.mark.parametrize("same_story", [True, False])
async def test_placeholder_cannot_block_enrichment_or_date_a_sibling(
    repo, story, same_story
):
    seed = InMemoryOperationalRepository()
    await BatchFeed(story).ingest_into(seed)
    (initial,) = await seed.latest_incident_candidates(since=story.published_at)
    legacy = replace(initial.sources[0], publication_precision="unknown")
    await repo.append_incident_candidate(
        replace(initial, revision_id="legacy", sources=(legacy,))
    )
    current = (
        story
        if same_story
        else replace(
            story,
            canonical_url="https://daily.example/second",
            external_id="second",
            published_at=NOW - timedelta(minutes=30),
        )
    )
    service = NewsCandidateIngestion(
        BatchFeed(current), repo, clock=lambda: NOW + timedelta(minutes=5)
    )
    assert (await service.refresh()).candidates_inserted == 1
    (latest,) = await repo.latest_incident_candidates(since=story.published_at)
    assert latest.event_time == current.published_at
    assert [s.known_publication for s in latest.sources if s.known_publication] == [
        current.published_at
    ]
    assert (await service.refresh()).candidates_inserted == 0
