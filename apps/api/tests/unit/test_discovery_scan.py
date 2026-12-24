import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from disaster_monitor.application.incidents.discovery_report_versions import (
    assess_article_versions,
)
from disaster_monitor.application.incidents.discovery_scan import (
    DiscoveryScanService,
)
from disaster_monitor.domain.disaster_types import Disaster
from disaster_monitor.domain.discovery import (
    DiscoveryArticle,
    DiscoveryBatch,
    ReportingInterval,
    assess_article,
    group_reports,
    supplement_events,
)
from disaster_monitor.domain.events import point_event_geometry
from disaster_monitor.domain.evidence_types import SourceReference
from disaster_monitor.infrastructure.operations.file_discovery_store import (
    FileDiscoveryStore,
)

NOW = datetime(2026, 10, 17, 12, tzinfo=UTC)


@pytest.mark.parametrize(
    "headline, expected",
    [
        ("Drought in Riverton", ("Three people died.",)),
        ("Humanitarian situation report", ()),
    ],
)
def test_disaster_accounts_do_not_promote_other_hazards_conflict_or_disease(
    headline, expected
):
    report = replace(
        article(headline),
        text=(
            "Drought disrupted the water supply. Three people died. "
            "Violence killed 40 people. Cholera caused 17 deaths. "
            "Floods killed five people."
        ),
    )
    # The headline-independent case has both flood and drought and cannot admit
    # one unambiguous event, but neither branch may attribute those unrelated deaths.
    assessed = assess_article(report, ReportingInterval.at_start(7, NOW))
    assert assessed.fatality_evidence == expected


def article(title="Flood in Riverton", **kwargs):
    source = SourceReference(
        source_id="open-news",
        publisher="Unfamiliar News",
        title=title,
        canonical_url="https://unfamiliar.example/report",
        published_at=NOW,
        updated_at=None,
        retrieved_at=NOW,
    )
    return DiscoveryArticle(
        source=source, text="Officials said two people died in the flood.", **kwargs
    )


@pytest.mark.parametrize(
    "text",
    [
        "Three cows died in the flood.",
        "The floods killed 40 livestock.",
        "More than 9000 livestock deaths were reported after the flood.",
        "The flood left eight dogs dead.",
        "Three trees died after the flood.",
        "The forecast flood could cause three deaths.",
    ],
)
def test_legacy_fatality_projection_excludes_nonhuman_and_forecast_accounts(text):
    assessed = assess_article(
        replace(article(), text=text), ReportingInterval.at_start(7, NOW)
    )
    assert assessed.fatality_evidence == ()
    assert assessed.article.text == text


def test_legacy_fatality_projection_preserves_people_rescuing_animals():
    text = "Two people died while rescuing goats from the flood."
    assessed = assess_article(
        replace(article(), text=text), ReportingInterval.at_start(7, NOW)
    )
    assert assessed.fatality_evidence == (text,)


@pytest.mark.parametrize("days", [1, 3, 7, 14, 30])
def test_publication_interval_is_fixed_and_inclusive(days):
    interval = ReportingInterval.at_start(days, NOW)
    assert interval.start == NOW - timedelta(days=days)
    report = article(event_time=NOW - timedelta(days=100), indexed_at=NOW)
    for date in (interval.start, NOW):
        assert (
            assess_article(
                replace(report, source=replace(report.source, published_at=date)),
                interval,
            ).eligibility
            == "eligible"
        )
    for date in (
        interval.start - timedelta(microseconds=1),
        NOW + timedelta(microseconds=1),
        None,
    ):
        assert (
            assess_article(
                replace(report, source=replace(report.source, published_at=date)),
                interval,
            ).eligibility
            != "eligible"
        )


@pytest.mark.parametrize(
    "hazard,title",
    [
        (Disaster.EARTHQUAKE, "Earthquake in Riverton"),
        (Disaster.FLOOD, "Flood in Riverton"),
        (Disaster.WILDFIRE, "Wildfire in Riverton"),
        (Disaster.LANDSLIDE, "Landslide in Riverton"),
        (Disaster.DROUGHT, "Drought in Riverton"),
        (Disaster.TROPICAL_CYCLONE, "Typhoon in Riverton"),
        (Disaster.VOLCANIC_ERUPTION, "Volcanic eruption in Riverton"),
    ],
)
def test_open_discovery_all_categories_and_attributed_body_fatalities(hazard, title):
    # Every category needs its own source context; a flood sentence cannot serve
    # as death evidence for an earthquake, wildfire, or another hazard.
    sentence = (
        f"Officials said two people died in the {hazard.value.replace('_', ' ')}."
    )
    assessed = assess_article(
        replace(article(title), text=sentence), ReportingInterval.at_start(7, NOW)
    )
    assert assessed.disaster == hazard
    assert assessed.fatality_evidence == (sentence,)
    assert assessed.article.source.publisher == "Unfamiliar News"


def test_major_is_not_a_fatality_claim_and_unknown_dates_are_retained():
    report = article("Major flood in Riverton")
    assessed = assess_article(
        replace(report, text="Evacuations continue. No deaths were reported."),
        ReportingInterval.at_start(7, NOW),
    )
    assert assessed.eligibility == "eligible"
    assert assessed.fatality_evidence == ()
    unknown = assess_article(
        replace(report, source=replace(report.source, published_at=None)),
        ReportingInterval.at_start(7, NOW),
    )
    assert unknown.eligibility == "unknown_publication"


def test_duplicates_syndication_and_separate_nearby_events():
    first = article(event_key="event-a", origin="wire:123", location="Riverton")
    copy = replace(
        first, source=replace(first.source, canonical_url="https://copy.example/a")
    )
    separate = replace(
        first,
        event_key="event-b",
        source=replace(first.source, canonical_url="https://other.example/b"),
    )
    interval = ReportingInterval.at_start(7, NOW)
    groups = group_reports(
        tuple(assess_article(item, interval) for item in (first, first, copy, separate))
    )
    assert len(groups) == 2
    assert len(groups[0].reports) == 2
    assert groups[0].independent_origins == 1
    assert groups[0].geometry is None


async def test_unknown_dates_attach_only_to_an_already_eligible_explicit_event(
    tmp_path,
):
    first = article(event_key="event-a")
    unknown = replace(
        first,
        source=replace(
            first.source, published_at=None, canonical_url="https://unknown.example/a"
        ),
    )
    unrelated = replace(
        unknown,
        event_key="other",
        source=replace(unknown.source, canonical_url="https://unknown.example/b"),
    )
    interval = ReportingInterval.at_start(7, NOW)
    result = await run_scan(
        FileDiscoveryStore(tmp_path),
        DiscoveryBatch(articles=(unknown, first, unrelated), successful_operations=1),
    )
    assert any("2 reports lack a publication date" in issue for issue in result.issues)
    groups = result.events
    assert len(groups) == 1
    assert len(groups[0].reports) == 2
    assert any(r.article.source.published_at is None for r in groups[0].reports)

    uncertain = replace(
        first, source=replace(first.source, publication_precision="day")
    )
    (candidate,) = group_reports(
        tuple(assess_article(a, interval) for a in (unknown, uncertain))
    )
    assert [r.article for r in candidate.reports] == [uncertain]


class Feed:
    source_id = "fixture"

    def __init__(self, *batches, gate=None):
        self.batches = batches
        self.gate = gate
        self.calls = 0

    async def discover(self, *, interval):
        self.calls += 1
        if self.gate:
            await self.gate.wait()
        for batch in self.batches:
            yield batch


async def run_scan(store, *batches, **options):
    service = DiscoveryScanService(
        (Feed(*batches),), store, clock=lambda: NOW, **options
    )
    try:
        run = await service.start(7)
        await service.wait(run.scan_id)
        return await service.get(run.scan_id)
    finally:
        await service.aclose()


async def test_terminal_storage_failure_is_explicit_instead_of_running_forever(
    tmp_path,
):
    class Store(FileDiscoveryStore):
        async def save(self, run):
            if run.status != "running":
                raise OSError("controlled disk failure")
            await super().save(run)

    result = await run_scan(
        Store(tmp_path), DiscoveryBatch(articles=(article(),), successful_operations=1)
    )
    assert result.status == "incomplete"
    assert result.events
    assert any("persistence" in issue for issue in result.issues)


async def test_shared_scan_retains_early_results_after_partial_failure(tmp_path):
    gate = asyncio.Event()
    feed = Feed(
        DiscoveryBatch(articles=(article(),), successful_operations=1),
        DiscoveryBatch(
            issues=("fixture partition failed",), failed_operations=1, truncated=True
        ),
        gate=gate,
    )
    service = DiscoveryScanService(
        (feed,), FileDiscoveryStore(tmp_path), clock=lambda: NOW
    )
    try:
        one, two = await asyncio.gather(service.start(7), service.start(7))
        assert one.scan_id == two.scan_id
        assert one.status == "running"
        gate.set()
        await service.wait(one.scan_id)
        result = await service.get(one.scan_id)
        assert feed.calls == 1
        assert result.status == "incomplete" and result.truncated
        assert len(result.events) == 1
        assert result.events[0].geometry is None
        assert result.issues
        assert await FileDiscoveryStore(tmp_path).read(one.scan_id) == result
    finally:
        await service.aclose()


@pytest.mark.parametrize(
    "batch, expected",
    [
        (DiscoveryBatch(successful_operations=1), "completed"),
        (DiscoveryBatch(failed_operations=1, issues=("failed",)), "failed"),
    ],
)
async def test_empty_scan_preserves_provider_outcome(tmp_path, batch, expected):
    result = await run_scan(FileDiscoveryStore(tmp_path), batch)
    assert result.status == expected
    assert result.events == ()


async def test_timeout_retains_results_and_restart_marks_interruption(
    tmp_path,
):
    class SlowFeed:
        source_id = "slow"

        async def discover(self, *, interval):
            yield DiscoveryBatch(articles=(article(),), successful_operations=1)
            await asyncio.Event().wait()

    store = FileDiscoveryStore(tmp_path)
    service = DiscoveryScanService(
        (SlowFeed(),), store, clock=lambda: NOW, provider_timeout_seconds=0.05
    )
    run = await service.start(7)
    await service.wait(run.scan_id)
    result = await service.get(run.scan_id)
    assert result.status == "incomplete"
    assert len(result.events) == 1
    assert result.failed_operations == 1
    interrupted = replace(result, status="running")
    await store.save(interrupted)
    await FileDiscoveryStore(tmp_path).recover()
    assert (await store.read(run.scan_id)).status == "incomplete"
    await service.aclose()


@pytest.mark.parametrize(
    "headline",
    [
        "Venezuela Earthquakes Situation Report",
        "Floods damage roads in Riverton",
        "Wildfires force evacuations",
        "Landslides block bridges",
        "Droughts threaten rural water supplies",
        "Tropical storms damage electricity networks",
        "Volcanic eruptions disrupt communications",
    ],
)
def test_plural_hazard_reporting_is_not_lost_at_classification(headline):
    assessed = assess_article(
        replace(article(headline), text=""), ReportingInterval.at_start(7, NOW)
    )
    assert assessed.eligibility == "eligible"
    assert assessed.disaster is not None


def test_recent_retrospective_article_qualifies_without_claiming_recent_onset():
    report = article(
        "Flood anniversary in Riverton", event_time=NOW - timedelta(days=365)
    )
    assessed = assess_article(
        replace(report, text="Two people died one year ago."),
        ReportingInterval.at_start(7, NOW),
    )
    assert assessed.eligibility == "eligible"
    assert assessed.fatality_evidence == ()
    assert group_reports((assessed,))[0].event_time == NOW - timedelta(days=365)


async def test_ten_compatible_requests_share_one_scan_and_different_periods_do_not(
    tmp_path,
):
    gate = asyncio.Event()

    service = DiscoveryScanService(
        (Feed(DiscoveryBatch(successful_operations=1), gate=gate),),
        FileDiscoveryStore(tmp_path),
        clock=lambda: NOW,
    )
    runs = await asyncio.gather(*(service.start(7) for _ in range(10)))
    assert len({run.scan_id for run in runs}) == 1
    other = await service.start(14)
    assert other.scan_id != runs[0].scan_id
    gate.set()
    await asyncio.gather(service.wait(other.scan_id), service.wait(runs[0].scan_id))
    await service.aclose()


def test_same_headline_and_country_without_event_identity_remain_separate():
    first = article(location="Japan")
    second = replace(
        first, source=replace(first.source, canonical_url="https://other.example/story")
    )
    interval = ReportingInterval.at_start(7, NOW)
    assert (
        len(
            group_reports(
                tuple(assess_article(item, interval) for item in (first, second))
            )
        )
        == 2
    )


def test_precise_shared_point_and_onset_associate_different_headlines():
    first = article(event_time=NOW, location="Riverton")
    first = replace(first, geometry=point_event_geometry(12, 105, first.source))
    second = replace(
        first,
        source=replace(
            first.source,
            title="Flood aftermath in Riverton",
            canonical_url="https://other.example/story",
        ),
    )
    separate = replace(
        second,
        event_time=NOW + timedelta(hours=1),
        source=replace(second.source, canonical_url="https://third.example/story"),
    )
    interval = ReportingInterval.at_start(7, NOW)
    for duplicate in (
        replace(first, geometry=None),
        replace(first, geometry=replace(first.geometry, estimated=True)),
        replace(first, event_time=None),
        replace(
            first,
            source=replace(first.source, retrieved_at=NOW - timedelta(minutes=1)),
            geometry=point_event_geometry(15, 105, first.source),
        ),
    ):
        for pair in ((first, duplicate), (duplicate, first)):
            reports = tuple(
                assess_article(a, interval) for a in (*pair, second, separate)
            )
            shared, other = group_reports(reports)
            assert [r.article for r in shared.reports] == [first, second]
            assert [r.article for r in other.reports] == [separate]


def test_conflicting_points_on_one_capture_cannot_locate_another_story():
    item = article(event_time=NOW, location="Riverton")
    first = replace(item, geometry=point_event_geometry(12, 105, item.source))
    other = replace(item, geometry=point_event_geometry(15, 105, item.source))
    second = replace(
        first, source=replace(item.source, canonical_url="https://daily.example/2")
    )
    interval = ReportingInterval.at_start(7, NOW)
    for pair in ((first, other), (other, first)):
        reports = tuple(assess_article(a, interval) for a in (*pair, second))
        unresolved, independent = group_reports(reports)
        assert unresolved.geometry is None
        assert independent.geometry == second.geometry


@pytest.mark.parametrize("undated", [False, True])
def test_point_association_cannot_extend_by_chaining_nearby_reports(undated):
    interval = ReportingInterval.at_start(7, NOW)
    reports = []
    for i in range(3):
        item = article("Flood", event_time=NOW)
        source = replace(
            item.source,
            canonical_url=f"https://daily.example/{i}",
            published_at=None if undated and i == 2 else NOW,
        )
        # Neighbours are about 4.4 km apart, but the endpoints are 8.9 km apart.
        point = point_event_geometry(12 + i * 0.04, 105, source)
        reports.append(
            assess_article(replace(item, source=source, geometry=point), interval)
        )
    assert [len(e.reports) for e in group_reports(tuple(reports))] == (
        [2] if undated else [2, 1]
    )


def test_nearby_events_and_country_only_metadata_do_not_merge():
    report = article(location="Riverton", event_time=NOW)
    other = replace(
        report,
        location="East Riverton",
        source=replace(report.source, canonical_url="https://other.example/story"),
    )
    interval = ReportingInterval.at_start(7, NOW)
    assert (
        len(
            group_reports(
                tuple(assess_article(item, interval) for item in (report, other))
            )
        )
        == 2
    )


@pytest.mark.parametrize("maximum_reports", [2, 3])
async def test_feed_scans_retain_corrections_without_displacing_a_second_source(
    tmp_path, maximum_reports
):
    first = article()
    updated = replace(
        first,
        text="Officials said three people died in the flood.",
        source=replace(first.source, retrieved_at=NOW + timedelta(minutes=1)),
    )
    other = replace(
        first,
        source=replace(first.source, canonical_url="https://other.example/report"),
    )

    result = await run_scan(
        FileDiscoveryStore(tmp_path),
        DiscoveryBatch(articles=(updated, other), successful_operations=1),
        DiscoveryBatch(articles=(first,), successful_operations=1),
        maximum_reports=maximum_reports,
    )
    captures = [report.article for report in result.reports]
    assert updated in captures and other in captures
    assert (first in captures) == (maximum_reports == 3)
    assert result.truncated == (maximum_reports == 2)
    if first in captures:
        assert captures.index(updated) < captures.index(first)


@pytest.mark.parametrize("same_url", [True, False])
@pytest.mark.parametrize("limit", [1, 2])
async def test_failed_read_does_not_displace_publisher_evidence(
    tmp_path, same_url, limit
):
    report = article()
    source = replace(
        report.source,
        published_at=None,
        publication_precision="unknown",
        retrieved_at=NOW + timedelta(minutes=1),
        canonical_url=report.source.canonical_url
        if same_url
        else "https://other.example/news",
    )
    failed = DiscoveryArticle(
        source, "", indexed_at=NOW, access_issue="Publisher unavailable"
    )
    captures = (report, failed) if same_url else (failed, report)
    run = await run_scan(
        FileDiscoveryStore(tmp_path),
        *(
            DiscoveryBatch(articles=(item,), successful_operations=1)
            for item in captures
        ),
        maximum_reports=limit,
    )
    assert run.reports[0].article == report
    assert run.reports[0].eligibility == "eligible"
    assert run.truncated == (limit == 1)
    assert [r.article for r in run.reports[1:]] == ([failed] if limit == 2 else [])


async def test_repeat_geocoded_capture_preserves_real_location_changes_only():
    first = article()

    def located(minutes, latitude):
        source = replace(
            first.source,
            retrieved_at=NOW + timedelta(minutes=minutes),
            snapshot_id=f"snap:{minutes}",
        )
        return replace(
            first, source=source, geometry=point_event_geometry(latitude, 105, source)
        )

    old, recapture, changed = located(0, 12), located(1, 12), located(2, 13)
    reports = await assess_article_versions(
        (changed, old, recapture),
        (),
        ReportingInterval.at_start(7, NOW),
        country_names=frozenset(),
    )
    assert [report.article for report in reports] == [changed, recapture]


def test_last_representable_publication_day_does_not_break_retained_scans():
    report = article()
    report = replace(
        report,
        source=replace(
            report.source,
            published_at=datetime(9999, 12, 31, tzinfo=UTC),
            publication_precision="day",
        ),
    )
    interval = ReportingInterval.at_start(1, NOW)
    assert not interval.may_include_retained(report)
    assert assess_article(report, interval).eligibility == "outside_interval"


@pytest.mark.parametrize("month, day", [(3, 8), (11, 1)])
def test_rolling_day_spans_exactly_24_hours_across_clock_changes(month, day):
    from zoneinfo import ZoneInfo

    now = datetime(2026, month, day, 12, tzinfo=ZoneInfo("America/New_York"))
    interval = ReportingInterval.at_start(1, now)
    assert interval.end == now
    assert interval.end.timestamp() - interval.start.timestamp() == 86400


async def test_clock_rollback_cannot_reuse_a_scan_from_the_future(tmp_path):
    gate = asyncio.Event()
    now = NOW

    service = DiscoveryScanService(
        (Feed(DiscoveryBatch(successful_operations=1), gate=gate),),
        FileDiscoveryStore(tmp_path),
        clock=lambda: now,
    )
    try:
        first = await service.start(1)
        now -= timedelta(hours=1)
        second = await service.start(1)
        assert first.scan_id != second.scan_id
        assert second.interval.end == now
    finally:
        gate.set()
        await service.aclose()


async def test_failed_intermediate_save_is_not_attributed_to_the_provider(tmp_path):
    class Store(FileDiscoveryStore):
        async def save(self, run):
            if run.status == "running" and run.successful_operations == 1:
                raise OSError("Temporary write failure")
            await super().save(run)

    store = Store(tmp_path)
    result = await run_scan(
        store,
        DiscoveryBatch(articles=(article(),), successful_operations=1),
        DiscoveryBatch(successful_operations=1),
    )
    assert await store.read(result.scan_id) == result
    assert result.successful_operations == 2 and not result.failed_operations
    assert result.events and any("save" in issue for issue in result.issues)


@pytest.mark.parametrize("edition", ["day", "unknown", "undated", "correction"])
async def test_capture_limit_prefers_publisher_clocks_over_retrieval(edition):
    first = article()
    source = replace(first.source, published_at=NOW - timedelta(hours=1))
    preferred = replace(first, source=source)
    if edition == "correction":
        other = preferred
        preferred = replace(
            first, source=replace(source, updated_at=NOW + timedelta(minutes=1))
        )
    else:
        other = replace(
            first,
            source=replace(source, published_at=None)
            if edition == "undated"
            else replace(source, publication_precision=edition),
        )
    (report,) = await assess_article_versions(
        (other, preferred),
        (),
        ReportingInterval.at_start(1, NOW),
        country_names=frozenset(),
        limit=1,
    )
    assert report.article == preferred


@pytest.mark.parametrize("precision", ["day", "unknown"])
def test_less_precise_duplicate_cannot_hide_an_eligible_mention(precision):
    interval = ReportingInterval.at_start(1, NOW)
    exact = article(event_key="event-a")
    coarser = replace(
        exact, source=replace(exact.source, publication_precision=precision)
    )
    assessed = tuple(assess_article(a, interval) for a in (coarser, exact))
    for ordered in (assessed, assessed[::-1]):
        (event,) = group_reports(ordered)
        assert [r.article for r in event.reports] == [exact]
        assert event.identity_status == "associated"


def test_reordered_split_preserves_unique_discovery_references():
    interval = ReportingInterval.at_start(1, NOW)
    first = article(event_key="one")
    second = replace(
        first, source=replace(first.source, canonical_url="https://other.example/b")
    )
    original = tuple(assess_article(a, interval) for a in (first, second))
    merged = group_reports(original)
    assert len(merged) == 1
    corrected = assess_article(replace(second, event_key="two"), interval)
    for ordered in ((corrected, original[0]), (original[0], corrected)):
        split = group_reports(ordered, merged)
        assert len({event.event_id for event in split}) == 2
        archived = next(
            event for event in split if event.event_id == merged[0].event_id
        )
        assert [report.article for report in archived.reports] == [first]
        assert group_reports(original, split)[0].event_id == merged[0].event_id


@pytest.mark.parametrize(
    "key, catalog_key, timed, match",
    [
        ("#event", "#event", False, False),
        ("sequence:one", "sequence:one", False, False),
        ("one", "two", True, False),
        ("one", "one", False, True),
        (None, None, True, True),
    ],
)
def test_catalog_geography_requires_a_physical_match(key, catalog_key, timed, match):
    report = article(
        event_key=key, location="Riverton", event_time=NOW if timed else None
    )
    catalog = replace(
        report,
        event_key=catalog_key,
        source=replace(report.source, canonical_url="https://catalog.example/one"),
    )
    events = group_reports(
        (assess_article(report, ReportingInterval.at_start(1, NOW)),)
    )
    (result,) = supplement_events(events, (catalog,))
    assert result.supplemental_sources == ((catalog.source,) if match else ())


@pytest.mark.parametrize(
    "reported, catalog, match",
    [
        ("Quảng Ngãi", "Qua\u0309ng Nga\u0303i", True),
        ("Quảng Ngãi", "Quang Ngai", False),
        (" ", " ", False),
    ],
)
def test_catalog_place_comparison_preserves_accents(reported, catalog, match):
    report = article("Flood", location=reported, event_time=NOW)
    record = replace(
        report,
        location=catalog,
        source=replace(report.source, canonical_url="https://catalog.example/flood"),
    )
    events = group_reports(
        (assess_article(report, ReportingInterval.at_start(1, NOW)),)
    )
    (event,) = supplement_events(events, (record,))
    assert bool(event.supplemental_sources) is match


def test_one_catalog_record_cannot_locate_two_incompatible_events():
    interval = ReportingInterval.at_start(1, NOW)
    first = article(event_key="one", location="Riverton", event_time=NOW)
    second = replace(
        first,
        event_key="two",
        source=replace(first.source, canonical_url="https://other.example/b"),
    )
    events = group_reports(tuple(assess_article(a, interval) for a in (first, second)))
    assert len(events) == 2
    catalog = replace(first, event_key=None)
    assert supplement_events(events, (catalog,)) == events


async def test_changed_publication_calendar_reassesses_weekday_at_equal_instants():
    interval = ReportingInterval.at_start(7, NOW)
    sunday = datetime(2026, 10, 11, 23, tzinfo=UTC)
    monday = sunday.astimezone(timezone(timedelta(hours=7)))
    item = article()
    editions = tuple(
        replace(
            item,
            source=replace(item.source, published_at=publication),
            text="Floods hit Riverton on Monday.",
        )
        for publication in (sunday, monday)
    )
    retained = (assess_article(editions[0], interval),)
    reports = await assess_article_versions(
        editions, retained, interval, country_names=frozenset()
    )
    assert sorted(r.mentions[0].time.start.day for r in reports) == [5, 12]


async def test_immediate_shutdown_closes_scan_before_first_provider_call(tmp_path):
    store = FileDiscoveryStore(tmp_path)
    feed = Feed(DiscoveryBatch(successful_operations=1))
    service = DiscoveryScanService((feed,), store, clock=lambda: NOW)
    run = await service.start()
    await service.aclose()
    retained = await store.read(run.scan_id)
    assert retained.status == "incomplete"
    assert retained.finished_at == NOW
    assert feed.calls == 0


@pytest.mark.parametrize("phase", ["initial", "progress", "completed"])
async def test_shutdown_drains_dispatched_writes_before_terminal_status(
    tmp_path, phase
):
    began, release = asyncio.Event(), asyncio.Event()
    writes = []

    class DelayedStore(FileDiscoveryStore):
        async def save(self, run):
            checkpoint = (
                ("initial" if not run.successful_operations else "progress")
                if run.status == "running"
                else run.status
            )

            async def write():
                if checkpoint == phase:
                    began.set()
                    await release.wait()
                await super(DelayedStore, self).save(run)
                writes.append(checkpoint)

            task = asyncio.create_task(write())
            if checkpoint == phase:
                self.outstanding = task
            await asyncio.shield(task)

    store = DelayedStore(tmp_path)
    feed = Feed(DiscoveryBatch(articles=(article(),), successful_operations=1))
    service = DiscoveryScanService((feed,), store, clock=lambda: NOW)
    start = asyncio.create_task(service.start())
    await began.wait()
    if phase == "initial":
        start.cancel()
    closing = asyncio.create_task(service.aclose())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(start, closing, return_exceptions=True)
    await store.outstanding
    (retained,) = await store.recent()
    expected = "completed" if phase == "completed" else "incomplete"
    assert retained.status == expected
    assert writes[-1] == expected
    if phase == "completed":
        assert "incomplete" not in writes
    if phase != "initial":
        assert retained.events
    if phase == "progress":
        assert any(
            "interrupted" in note for note in retained.events[0].collection_notices
        )


async def test_shutdown_cannot_launch_new_work_after_pending_scan_save(tmp_path):
    began, release = asyncio.Event(), asyncio.Event()

    class Store(FileDiscoveryStore):
        async def save(self, run):
            began.set()
            await release.wait()
            await super().save(run)

    feed = Feed(DiscoveryBatch(successful_operations=1))
    store = Store(tmp_path)
    service = DiscoveryScanService((feed,), store, clock=lambda: NOW)
    start = asyncio.create_task(service.start())
    await began.wait()
    closing = asyncio.create_task(service.aclose())
    await asyncio.sleep(0)
    release.set()
    run, _ = await asyncio.gather(start, closing)
    await service.wait(run.scan_id)
    assert feed.calls == 0
    assert (await store.read(run.scan_id)).status == "incomplete"
