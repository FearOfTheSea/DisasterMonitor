import json
from dataclasses import replace
from datetime import timedelta

import pytest

from disaster_monitor.application.disaster import ProviderBatch
from disaster_monitor.application.incidents.active_incidents import (
    ActiveIncidentsQuery,
    ActiveIncidentsService,
    IncidentCoverageState,
    IncidentView,
)
from disaster_monitor.application.incidents.identity_assignments import (
    IncidentIdentityAssignments,
)
from disaster_monitor.application.ingestion.projection_jobs import (
    WorldwideIncidentProjectionScheduler,
)
from disaster_monitor.application.sources.provider_registry import ProviderRegistry
from disaster_monitor.domain.disaster import Disaster, SourceAuthority, SourceReference
from disaster_monitor.domain.news import IncidentCandidate, IncidentCandidateStatus
from disaster_monitor.infrastructure.geography.static_country_catalog import (
    StaticCountryCatalog,
)
from disaster_monitor.infrastructure.operations.file_incident_identity_store import (
    FileIncidentIdentityStore,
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


@pytest.mark.asyncio
async def test_durable_projection_is_read_without_provider_calls() -> None:
    provider = FakeWorldwideProvider(
        "projection-source",
        ProviderBatch(
            (
                _event(
                    "projection-source",
                    Disaster.EARTHQUAKE,
                    "quake-1",
                    NOW - timedelta(hours=1),
                ),
            )
        ),
    )
    repository = InMemoryOperationalRepository()
    writer = ActiveIncidentsService(
        ProviderRegistry(
            (_registration("Projection source", provider, Disaster.EARTHQUAKE),)
        ),
        country_catalog=StaticCountryCatalog(),
        clock=lambda: NOW,
        projection_store=repository,
    )

    written = await writer.refresh()

    reader = ActiveIncidentsService(
        ProviderRegistry(()),
        country_catalog=StaticCountryCatalog(),
        clock=lambda: NOW + timedelta(minutes=1),
        projection_store=repository,
        read_from_projection=True,
    )
    read = await reader.execute(ActiveIncidentsQuery(page_size=1))

    assert read.snapshot_version == written.snapshot_version
    assert [item.event_id for item in read.incidents] == ["quake-1"]
    assert len(provider.queries) == 1
    assert provider.queries[0][1] == NOW


@pytest.mark.asyncio
async def test_projection_scheduler_is_idempotent_and_worker_dispatches_it() -> None:
    repository = InMemoryOperationalRepository()
    scheduler = WorldwideIncidentProjectionScheduler(repository)

    assert await scheduler.enqueue_due(now=NOW) == 1
    assert await scheduler.enqueue_due(now=NOW + timedelta(seconds=30)) == 0

    calls = 0

    class ProjectionRefresher:
        async def refresh(self) -> object:
            nonlocal calls
            calls += 1
            return None

    class WatchRefresher:
        async def execute(self, watch_id: str) -> object:
            raise AssertionError(f"unexpected watch dispatch: {watch_id}")

    from disaster_monitor.application.ingestion.watch_jobs import IncidentWatchWorker

    job = await IncidentWatchWorker(
        repository,
        WatchRefresher(),
        projection_refresher=ProjectionRefresher(),
        clock=lambda: NOW,
    ).run_once("projection-worker")

    assert job is not None
    assert calls == 1
    assert repository.jobs[job.job_id].status.value == "succeeded"


def wildfire_candidate(
    *, observed=NOW - timedelta(minutes=10), published=NOW - timedelta(hours=2)
):
    source = SourceReference(
        source_id="gdelt-news",
        publisher="Associated Press",
        title="Wildfire forces evacuations near Antalya, Turkey",
        canonical_url="https://apnews.com/article/antalya-fire",
        published_at=published,
        updated_at=None,
        retrieved_at=observed,
        authority=SourceAuthority.SECONDARY,
    )
    return IncidentCandidate(
        candidate_id="news-candidate:antalya",
        revision_id="news-candidate:antalya:1",
        disaster=Disaster.WILDFIRE,
        location="Antalya, Turkey",
        event_time=published,
        status=IncidentCandidateStatus.PROVISIONAL_NEWS_DETECTED,
        sources=(source,),
        news_break_at=published,
        first_observed_at=observed,
        candidate_created_at=observed + timedelta(minutes=1),
    )


@pytest.mark.asyncio
async def test_projection_publishes_news_candidate_with_complete_detection_clock() -> (
    None
):
    repository = InMemoryOperationalRepository()
    candidate = wildfire_candidate()
    await repository.append_incident_candidate(candidate)
    published = candidate.news_break_at
    writer = ActiveIncidentsService(
        ProviderRegistry(()),
        country_catalog=StaticCountryCatalog(),
        clock=lambda: NOW,
        projection_store=repository,
        candidate_store=repository,
    )

    snapshot = await writer.refresh()

    incident = snapshot.incidents[0]
    coverage = next(c for c in snapshot.coverage if c.disaster is Disaster.WILDFIRE)
    assert coverage.incident_count == 1
    assert coverage.state is IncidentCoverageState.DEGRADED
    assert not coverage.scan_complete
    assert "No configured" in coverage.detail
    assert "Major-news sensing" in coverage.providers
    assert incident.event_id == "news-candidate:antalya"
    assert (
        incident.verification_status
        is IncidentCandidateStatus.PROVISIONAL_NEWS_DETECTED
    )
    assert incident.detection.news_break_at == published
    assert incident.detection.first_observed_at == NOW - timedelta(minutes=10)
    assert incident.detection.candidate_created_at == NOW - timedelta(minutes=9)
    assert incident.detection.monitor_visible_at == NOW
    assert incident.detection.assistant_ready_at == NOW
    assert incident.detection.verified_at is None

    reader = ActiveIncidentsService(
        ProviderRegistry(()),
        country_catalog=StaticCountryCatalog(),
        projection_store=repository,
        read_from_projection=True,
    )
    restored = await reader.execute()
    assert restored.incidents[0].detection == incident.detection
    assert coverage in restored.coverage

    revised = NOW + timedelta(minutes=2)
    await repository.append_incident_candidate(
        replace(
            candidate,
            revision_id="revised",
            candidate_created_at=revised,
            sources=(
                replace(candidate.sources[0], updated_at=revised, retrieved_at=revised),
            ),
        )
    )
    later_writer = ActiveIncidentsService(
        ProviderRegistry(()),
        country_catalog=StaticCountryCatalog(),
        clock=lambda: NOW + timedelta(minutes=5),
        projection_store=repository,
        candidate_store=repository,
    )
    refreshed = await later_writer.refresh()
    assert refreshed.incidents[0].source.updated_at == revised
    assert refreshed.incidents[0].detection == incident.detection


@pytest.mark.asyncio
async def test_reconciliation_preserves_counts_and_detection_clocks() -> None:
    repository = InMemoryOperationalRepository()
    candidate = wildfire_candidate()
    extra = replace(
        candidate.sources[0], canonical_url="https://apnews.com/article/second"
    )
    candidate = replace(candidate, sources=(*candidate.sources, extra))
    await repository.append_incident_candidate(candidate)
    event = _event(
        "authoritative-source",
        Disaster.WILDFIRE,
        "wildfire-1",
        candidate.news_break_at,
        location="Near Antalya – Turkey",
    )
    provider = FakeWorldwideProvider("authoritative-source", ProviderBatch((event,)))

    async def reject(item, at):
        await repository.append_incident_candidate(
            replace(
                item,
                revision_id=item.revision_id + ":rejected",
                status=IncidentCandidateStatus.REJECTED,
                rejected_at=at,
            )
        )

    async def refresh(at):
        return await ActiveIncidentsService(
            ProviderRegistry(
                (_registration("Authoritative source", provider, Disaster.WILDFIRE),)
            ),
            country_catalog=StaticCountryCatalog(),
            clock=lambda: at,
            projection_store=repository,
            candidate_store=repository,
        ).refresh()

    first = await refresh(NOW)
    second = await refresh(NOW + timedelta(minutes=5))

    assert len(first.incidents) == 1
    assert (
        next(
            item for item in first.coverage if item.disaster is Disaster.WILDFIRE
        ).incident_count
        == 1
    )
    assert set(candidate.sources) <= set(first.incidents[0].evidence_sources)
    assert not any("Provisional" in warning for warning in first.warnings)
    assert first.incidents[0].detection.verified_at == NOW
    assert second.incidents[0].detection.verified_at == NOW
    assert second.incidents[0].detection.monitor_visible_at == NOW
    assert second.incidents[0].detection.assistant_ready_at == NOW

    provider.result = RuntimeError("offline")
    outage = await refresh(NOW + timedelta(minutes=10))
    assert outage.is_stale
    assert outage.incidents[0].evidence_sources == second.incidents[0].evidence_sources
    await reject(candidate, NOW + timedelta(minutes=11))
    later = NOW + timedelta(minutes=12)
    replacement = replace(
        wildfire_candidate(observed=later, published=later),
        candidate_id="news-candidate:replacement",
        revision_id="new",
    )
    await repository.append_incident_candidate(replacement)
    poll = NOW + timedelta(minutes=15)
    (updated,) = (await refresh(poll)).incidents
    assert updated.detection.verified_at == poll
    assert updated.detection.monitor_visible_at == poll
    assert updated.evidence_sources == (updated.source, *replacement.sources)
    await reject(replacement, poll)
    (retained,) = (await refresh(NOW + timedelta(minutes=20))).incidents
    assert retained.evidence_sources == (retained.source,)
    assert retained.detection.news_break_at is None
    assert retained.detection.verified_at is None


async def test_refresh_never_uses_provisional_news_as_its_own_confirmation(tmp_path):
    repository = InMemoryOperationalRepository()
    candidate = wildfire_candidate()
    await repository.append_incident_candidate(candidate)
    service = ActiveIncidentsService(
        ProviderRegistry(()),
        country_catalog=StaticCountryCatalog(),
        clock=lambda: NOW,
        candidate_store=repository,
        identity_store=FileIncidentIdentityStore(tmp_path / "identities.json"),
    )
    for _ in range(2):
        snapshot = await service.refresh()
        (item,) = snapshot.incidents
        assert item.verification_status is candidate.status
        assert item.detection.verified_at is None
        assert not snapshot.is_stale
        assert item.physical_event_id is None
    with pytest.raises(LookupError):
        await service.lookup(candidate.sources[0].source_id)

    await repository.append_incident_candidate(
        replace(
            candidate,
            revision_id="rejected",
            status=IncidentCandidateStatus.REJECTED,
            rejected_at=NOW,
        )
    )
    refreshed = await service.refresh()
    assert not refreshed.incidents
    assert not any("Provisional" in warning for warning in refreshed.warnings)
    with pytest.raises(LookupError):
        await service.lookup(candidate.candidate_id)


@pytest.mark.parametrize("failed", [False, True])
async def test_distinct_news_candidates_cannot_verify_each_other_or_mask_outage(failed):
    repository = InMemoryOperationalRepository()
    first = wildfire_candidate()
    second = replace(
        first,
        candidate_id="news-candidate:second",
        revision_id="second",
        sources=(
            replace(
                first.sources[0], canonical_url="https://apnews.com/article/second"
            ),
        ),
    )
    for candidate in (first, second):
        await repository.append_incident_candidate(candidate)
    provider = FakeWorldwideProvider(
        "wildfires", RuntimeError("offline") if failed else ProviderBatch()
    )
    service = ActiveIncidentsService(
        ProviderRegistry((_registration("Wildfires", provider, Disaster.WILDFIRE),)),
        country_catalog=StaticCountryCatalog(),
        clock=lambda: NOW,
        candidate_store=repository,
    )
    snapshot = await service.refresh()
    assert {item.event_id for item in snapshot.incidents} == {
        first.candidate_id,
        second.candidate_id,
    }
    assert all(item.detection.verified_at is None for item in snapshot.incidents)
    coverage = next(c for c in snapshot.coverage if c.disaster is Disaster.WILDFIRE)
    assert coverage.incident_count == 2
    if failed:
        assert coverage.state is IncidentCoverageState.DEGRADED and coverage.truncated
        assert "partial" in coverage.detail
    else:
        assert coverage.state is IncidentCoverageState.EVENTS_FOUND
        assert coverage.scan_complete


@pytest.mark.parametrize(
    "index_only,count,reported,observed,stories",
    [
        ("missing", 1, "Antalya, Turkey", "Antalya, Turkey", 1),
        ("placeholder", 1, "Antalya, Turkey", "Antalya, Turkey", 1),
        (False, 1, "Antalya, Turkey", "Antalya, Turkey", 2),
        (False, 2, "Antalya, Turkey", "Antalya, Turkey", 1),
        (False, 1, "Orange County, California", "Orange County, Florida", 1),
        (False, 1, "Bay County, Florida", "Lake County, Florida", 1),
        (False, 1, "South Australia", "New South Wales, Australia", 1),
    ],
)
async def test_news_needs_a_publisher_date_and_unique_provider_match(
    index_only, count, reported, observed, stories
):
    repository = InMemoryOperationalRepository()
    candidate = replace(wildfire_candidate(), location=reported)
    if index_only:
        source = replace(
            candidate.sources[0],
            published_at=None if index_only == "missing" else candidate.news_break_at,
            publication_precision="unknown",
        )
        candidate = replace(candidate, sources=(source,))
    await repository.append_incident_candidate(candidate)
    if stories == 2:
        other = wildfire_candidate(published=NOW - timedelta(days=1))
        await repository.append_incident_candidate(
            replace(
                other,
                candidate_id="independent",
                revision_id="independent:1",
                sources=(
                    replace(
                        other.sources[0], canonical_url="https://daily.example/fire"
                    ),
                ),
            )
        )
    events = tuple(
        _event(
            "wildfires",
            Disaster.WILDFIRE,
            f"fire-{index}",
            NOW - timedelta(days=index),
            location=observed,
            latitude=36.0 + index,
            longitude=30.0,
        )
        for index in range(count)
    )
    provider = FakeWorldwideProvider("wildfires", ProviderBatch(events))
    service = ActiveIncidentsService(
        ProviderRegistry((_registration("Wildfires", provider, Disaster.WILDFIRE),)),
        country_catalog=StaticCountryCatalog(),
        clock=lambda: NOW,
        candidate_store=repository,
    )
    snapshot = await service.refresh()
    assert len(snapshot.incidents) == len(events) + stories
    assert all(item.detection.verified_at is None for item in snapshot.incidents)
    if index_only:
        historical = await service.execute(
            ActiveIncidentsQuery(view=IncidentView.HISTORICAL)
        )
        assert all(not item.is_news_candidate for item in historical.incidents)


def projected_service(repository, now, *, result=None, identity_store=None):
    registry = ProviderRegistry(())
    if result is not None:
        provider = FakeWorldwideProvider("quakes", result)
        registry = ProviderRegistry(
            (_registration("Quakes", provider, Disaster.EARTHQUAKE),)
        )
    return ActiveIncidentsService(
        registry,
        country_catalog=StaticCountryCatalog(),
        clock=lambda: now,
        projection_store=repository,
        read_from_projection=result is None,
        identity_store=identity_store,
    )


@pytest.fixture
async def saved_quakes():
    repository = InMemoryOperationalRepository()
    records = tuple(
        _event(
            "quakes",
            Disaster.EARTHQUAKE,
            f"event-{index}",
            NOW - timedelta(hours=index),
        )
        for index in range(2)
    )
    await projected_service(repository, NOW, result=ProviderBatch(records)).refresh()
    return repository


async def test_restart_during_an_outage_retains_recent_provider_evidence(saved_quakes):
    writer = projected_service(
        saved_quakes, NOW + timedelta(minutes=6), result=RuntimeError("offline")
    )
    snapshot = await writer.refresh()
    assert len(snapshot.incidents) == 2
    assert snapshot.is_stale and snapshot.refresh_state == "stale"
    assert all(row.source.retrieved_at == NOW for row in snapshot.incidents)


async def test_historical_refresh_does_not_replace_live_projection(saved_quakes):
    now = NOW + timedelta(minutes=1)
    writer = projected_service(saved_quakes, now, result=ProviderBatch())
    await writer.refresh(
        ActiveIncidentsQuery(
            view=IncidentView.HISTORICAL,
            occurrence_start=NOW - timedelta(days=20),
            occurrence_end=NOW - timedelta(days=18),
        )
    )
    live = await projected_service(saved_quakes, now).execute()
    assert len(live.incidents) == 2 and live.retrieved_at == NOW


@pytest.mark.parametrize("minutes", [6, 31])
async def test_unchanged_projection_can_be_paged_again_after_cursor_expiry(
    saved_quakes,
    minutes,
):
    now = NOW
    reader = ActiveIncidentsService(
        ProviderRegistry(()),
        country_catalog=StaticCountryCatalog(),
        clock=lambda: now,
        projection_store=saved_quakes,
        read_from_projection=True,
    )
    query = ActiveIncidentsQuery(page_size=1)
    await reader.execute(query)
    now += timedelta(minutes=minutes)
    first = await reader.execute(query)
    second = await reader.execute(replace(query, cursor=first.next_cursor))
    assert first.is_stale and second.is_stale
    assert [item.event_id for item in first.incidents + second.incidents] == [
        "event-0",
        "event-1",
    ]


@pytest.mark.parametrize(
    "path,value",
    [
        (("retrieved_at",), (NOW + timedelta(days=1)).isoformat()),
        (("incidents",), None),
        (("incidents", 0, "event_time"), "2026-08-20"),
        (("incidents", 0, "event_id"), False),
        (("incidents", 0, "provider_evidence_count"), 99),
        (("incidents", 0, "source", "retrieved_at"), "2026-08-20"),
        (("incidents", 0, "source", "published_at"), "2026-08-20"),
        (("incidents", 0, "geometry", "estimated"), "false"),
        (("incidents", 0, "geometry", "coordinates", 0, "latitude"), True),
        (("coverage", 0, "scan_complete"), "false"),
        (("coverage", 0, "records_seen"), -1),
        (("coverage", 0, "incident_count"), 1.5),
        (("total_incident_count",), True),
    ],
)
async def test_invalid_projection_is_reported_as_unavailable(saved_quakes, path, value):
    record = await saved_quakes.latest_incident_projection()
    payload = json.loads(record.payload_json)
    target = payload
    for part in path[:-1]:
        target = target[part]
    if value is None:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    saved_quakes.incident_projections[record.projection_id] = replace(
        record, payload_json=json.dumps(payload)
    )
    result = await projected_service(saved_quakes, NOW).execute()
    assert not result.incidents and result.warnings
    assert all(
        c.state is IncidentCoverageState.UNAVAILABLE and not c.scan_complete
        for c in result.coverage
    )


async def test_same_time_projection_corrections_stay_ordered_across_restarts(
    saved_quakes,
):
    for location in ("First correction", "Second correction"):
        event = _event("quakes", Disaster.EARTHQUAKE, "event-0", NOW, location=location)
        writer = projected_service(saved_quakes, NOW, result=ProviderBatch((event,)))
        written = await writer.refresh()
        read = await projected_service(saved_quakes, NOW).execute()
        assert read.snapshot_version == written.snapshot_version
        assert read.incidents[0].location == location
        replay = await writer.refresh()
        assert replay.snapshot_version == written.snapshot_version


async def test_shared_acquisition_keeps_news_outside_first_views_display_window():
    repository = InMemoryOperationalRepository()
    candidate = wildfire_candidate()
    earlier = NOW - timedelta(days=12)
    await repository.append_incident_candidate(
        replace(
            candidate,
            news_break_at=earlier,
            event_time=earlier,
            sources=(replace(candidate.sources[0], published_at=earlier),),
        )
    )
    service = ActiveIncidentsService(
        ProviderRegistry(()),
        country_catalog=StaticCountryCatalog(),
        clock=lambda: NOW,
        candidate_store=repository,
    )
    await service.execute(ActiveIncidentsQuery(view=IncidentView.RECENTLY_UPDATED))
    recent = await service.execute(ActiveIncidentsQuery(time_window_days=30))
    assert [item.event_id for item in recent.incidents] == [candidate.candidate_id]
    coverage = next(c for c in recent.coverage if c.disaster is Disaster.WILDFIRE)
    assert not coverage.scan_complete


@pytest.mark.parametrize("view", [IncidentView.RECENT, IncidentView.HISTORICAL])
async def test_durable_pages_disclose_windows_outside_scheduled_coverage(
    saved_quakes, view
):
    reader = projected_service(saved_quakes, NOW)
    query = ActiveIncidentsQuery(view=view, time_window_days=30, page_size=1)
    first = await reader.execute(query)
    second = await reader.execute(replace(query, cursor=first.next_cursor))
    for page in (first, second):
        coverage = next(c for c in page.coverage if c.disaster is Disaster.EARTHQUAKE)
        assert not coverage.scan_complete and coverage.truncated
        assert any("7 days" in warning for warning in page.warnings)
    normal = await reader.execute()
    assert next(
        c for c in normal.coverage if c.disaster is Disaster.EARTHQUAKE
    ).scan_complete
    assert not any("7 days" in warning for warning in normal.warnings)


@pytest.mark.parametrize(
    "start,end,complete", [(7, 0, True), (9, 8, False), (1, -1, False)]
)
async def test_projection_coverage_uses_explicit_historical_bounds(
    saved_quakes, start, end, complete
):
    page = await projected_service(saved_quakes, NOW).execute(
        ActiveIncidentsQuery(
            view=IncidentView.HISTORICAL,
            occurrence_start=NOW - timedelta(days=start),
            occurrence_end=NOW - timedelta(days=end),
        )
    )
    quake = next(c for c in page.coverage if c.disaster is Disaster.EARTHQUAKE)
    assert quake.scan_complete is complete


async def test_legacy_unavailable_provider_does_not_report_complete_scan(saved_quakes):
    record = await saved_quakes.latest_incident_projection()
    payload = json.loads(record.payload_json)
    for row in payload["coverage"]:
        if row["state"] == "unavailable":
            row.pop("scan_complete")
    saved_quakes.incident_projections[record.projection_id] = replace(
        record, payload_json=json.dumps(payload)
    )
    page = await projected_service(saved_quakes, NOW).execute()
    assert not next(
        c for c in page.coverage if c.disaster is Disaster.FLOOD
    ).scan_complete


async def test_failed_refreshes_do_not_renew_provider_evidence(saved_quakes):
    for hour in (12, 23, 24):
        writer = projected_service(
            saved_quakes, NOW + timedelta(hours=hour), result=RuntimeError("offline")
        )
        snapshot = await writer.refresh()
        assert len(snapshot.incidents) == (2 if hour < 24 else 0)
        quakes = next(c for c in snapshot.coverage if c.disaster == Disaster.EARTHQUAKE)
        assert quakes.state == IncidentCoverageState.DEGRADED
        assert quakes.incident_count == len(snapshot.incidents)


async def test_stable_alias_does_not_reset_recency_on_identical_polls(tmp_path):
    repository = InMemoryOperationalRepository()
    store = FileIncidentIdentityStore(tmp_path / "identities.json")
    result = ProviderBatch((_event("quakes", Disaster.EARTHQUAKE, "one", NOW),))
    initial = await projected_service(repository, NOW, result=result).refresh()
    (row,) = initial.incidents
    old = replace(row, physical_event_id="physical:earlier", provider_ids=("earlier",))
    await IncidentIdentityAssignments(store).stabilize(
        replace(initial, incidents=(old,))
    )

    for minutes in (5, 10):
        writer = projected_service(
            repository,
            NOW + timedelta(minutes=minutes),
            result=result,
            identity_store=store,
        )
        (current,) = (await writer.refresh()).incidents
        assert current.physical_event_id == old.physical_event_id
        assert current.last_meaningful_change_at == NOW + timedelta(minutes=5)
        archived = IncidentIdentityAssignments(store).lookup(
            "earlier", now=NOW + timedelta(minutes=minutes)
        )
        assert archived.last_meaningful_change_at == current.last_meaningful_change_at


@pytest.mark.parametrize("with_provider", [False, True])
async def test_saved_history_excludes_news_after_cutoff_before_search(with_provider):
    repository = InMemoryOperationalRepository()
    candidate = wildfire_candidate()
    late = replace(
        candidate.sources[0],
        canonical_url="https://daily.example/update",
        title="Evacuation update near Antalya, Turkey",
        published_at=NOW - timedelta(minutes=30),
    )
    await repository.append_incident_candidate(
        replace(candidate, sources=(*candidate.sources, late))
    )
    event = _event(
        "authority",
        Disaster.WILDFIRE,
        "wildfire-1",
        candidate.news_break_at,
        location="Near Antalya – Turkey",
    )
    provider = FakeWorldwideProvider("authority", ProviderBatch((event,)))
    writer = ActiveIncidentsService(
        ProviderRegistry(
            (_registration("Authority", provider, Disaster.WILDFIRE),)
            if with_provider
            else ()
        ),
        country_catalog=StaticCountryCatalog(),
        clock=lambda: NOW,
        projection_store=repository,
        candidate_store=repository,
    )
    await writer.refresh()
    reader = projected_service(repository, NOW)
    query = ActiveIncidentsQuery(
        view=IncidentView.HISTORICAL,
        occurrence_start=NOW - timedelta(days=1),
        occurrence_end=NOW - timedelta(hours=1),
    )
    (early,) = (await reader.execute(query)).incidents
    assert late not in early.evidence_sources
    assert candidate.sources[0] in early.evidence_sources
    assert not (
        await reader.execute(replace(query, search="Evacuation update"))
    ).incidents
    (live,) = (await reader.execute()).incidents
    assert late in live.evidence_sources


@pytest.mark.parametrize("durable", [False, True])
async def test_filtered_pages_only_warn_about_visible_news(durable):
    repository = InMemoryOperationalRepository()
    await repository.append_incident_candidate(wildfire_candidate())
    service = ActiveIncidentsService(
        ProviderRegistry(()),
        country_catalog=StaticCountryCatalog(),
        clock=lambda: NOW,
        projection_store=repository,
        candidate_store=repository,
    )
    await service.refresh()
    if durable:
        service = projected_service(repository, NOW)

    hidden = await service.execute(ActiveIncidentsQuery(search="unrelated"))
    assert not hidden.incidents
    assert not any("Provisional news" in warning for warning in hidden.warnings)
    live = await service.execute()
    assert len(live.incidents) == 1
    assert sum("Provisional news" in warning for warning in live.warnings) == 1


async def test_saved_history_explains_retention_on_every_page(saved_quakes):
    reader = projected_service(saved_quakes, NOW)
    query = ActiveIncidentsQuery(view=IncidentView.HISTORICAL, page_size=1)
    first = await reader.execute(query)
    assert first.next_cursor
    second = await reader.execute(replace(query, cursor=first.next_cursor))
    assert first.historical_limitations == second.historical_limitations
    assert any("retention" in text for text in first.historical_limitations)
    assert not (await reader.execute()).historical_limitations
