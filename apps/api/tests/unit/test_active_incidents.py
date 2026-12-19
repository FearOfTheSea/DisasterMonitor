from dataclasses import replace
from datetime import timedelta

import pytest

from disaster_monitor.application.disaster import (
    GeographicScope,
    ObservationKind,
    ProviderBatch,
    ProviderIssue,
    WorldwideDisasterEvent,
)
from disaster_monitor.application.incidents.active_incidents import (
    ActiveIncidentsQuery,
    IncidentCoverageState,
)
from disaster_monitor.application.incidents.retrieval import IncidentRetrieval
from disaster_monitor.application.sources.provider_registry import ProviderRegistry
from disaster_monitor.domain.disaster import (
    Disaster,
    DisasterEvent,
    IncidentWatchScope,
    ProviderTier,
    SourceAuthority,
    WatchCoverageState,
    point_event_geometry,
)
from disaster_monitor.domain.operations import ProviderAttemptOutcome
from disaster_monitor.infrastructure.geography.static_country_catalog import (
    StaticCountryCatalog,
)

from .active_incidents_support import (
    NOW,
    FakeWorldwideProvider,
    _active_incidents_service,
    _coverage,
    _event,
    _registration,
    _source,
    _watch,
)


def _service(*registrations):
    return _active_incidents_service(ProviderRegistry(registrations), clock=lambda: NOW)


def _event_provider(source_id, disaster, event_id, at=NOW, **details):
    event = _event(source_id, disaster, event_id, at, **details)
    return FakeWorldwideProvider(source_id, ProviderBatch((event,)))


async def test_aggregates_supported_disasters_and_orders_newest_then_identity() -> None:
    earthquake = FakeWorldwideProvider(
        "earthquake-source",
        ProviderBatch(
            (
                _event(
                    "earthquake-source",
                    Disaster.EARTHQUAKE,
                    "quake-z",
                    NOW - timedelta(hours=1),
                ),
                _event(
                    "earthquake-source",
                    Disaster.EARTHQUAKE,
                    "quake-a",
                    NOW - timedelta(hours=1),
                ),
            )
        ),
    )
    flood = _event_provider("flood-source", Disaster.FLOOD, "flood-new")
    service = _service(
        _registration("Earthquakes", earthquake, Disaster.EARTHQUAKE),
        _registration("Floods", flood, Disaster.FLOOD),
    )

    snapshot = await service.execute()

    assert [item.event_id for item in snapshot.incidents] == [
        "flood-new",
        "quake-a",
        "quake-z",
    ]
    assert len(snapshot.coverage) == len(Disaster)
    assert _coverage(snapshot)[Disaster.EARTHQUAKE].state is (
        IncidentCoverageState.EVENTS_FOUND
    )
    assert _coverage(snapshot)[Disaster.FLOOD].state is (
        IncidentCoverageState.EVENTS_FOUND
    )
    assert _coverage(snapshot)[Disaster.WILDFIRE].state is (
        IncidentCoverageState.UNAVAILABLE
    )
    assert not _coverage(snapshot)[Disaster.WILDFIRE].scan_complete
    assert snapshot.retrieved_at == NOW
    assert earthquake.queries[0][0].limit == 500
    assert flood.queries[0][0].limit == 500


async def test_labels_on_land_coordinates_for_each_disaster() -> None:
    providers = tuple(
        _registration(
            f"{disaster.value}-source",
            _event_provider(
                f"{disaster.value}-source",
                disaster,
                f"{disaster.value}-event",
                latitude=32.5,
                longitude=133.5,
            ),
            disaster,
        )
        for disaster in Disaster
    )
    service = _service(*providers)

    snapshot = await service.execute()

    assert len(snapshot.incidents) == len(Disaster)
    assert {item.country.country_name for item in snapshot.incidents} == {"Japan"}
    assert {item.location for item in snapshot.incidents} == {
        f"{disaster.value} location" for disaster in Disaster
    }


async def test_retains_record_when_country_cannot_be_resolved() -> None:
    provider = _event_provider(
        "offshore-floods", Disaster.FLOOD, "offshore-flood", latitude=0.0, longitude=0.0
    )
    service = _service(_registration("Offshore floods", provider, Disaster.FLOOD))

    snapshot = await service.execute()

    assert [item.event_id for item in snapshot.incidents] == ["offshore-flood"]
    assert snapshot.incidents[0].country is None
    assert _coverage(snapshot)[Disaster.FLOOD].state is (
        IncidentCoverageState.EVENTS_FOUND
    )
    assert snapshot.warnings == (
        "A worldwide event has no trusted country association and is retained as a "
        "countryless incident.",
    )


async def test_uses_source_country_when_coordinate_is_offshore() -> None:
    provider = _event_provider(
        "offshore-earthquakes",
        Disaster.EARTHQUAKE,
        "offshore-earthquake",
        latitude=10.0,
        longitude=111.0,
        location="OFFSHORE REGION, VIETNAM",
    )
    service = _service(
        _registration("Offshore earthquakes", provider, Disaster.EARTHQUAKE)
    )

    snapshot = await service.execute()

    assert snapshot.incidents[0].country.country_name == "Vietnam"
    assert snapshot.incidents[0].location == "OFFSHORE REGION, VIETNAM"


async def test_union_of_provider_tiers_preserves_distinct_records() -> None:
    primary = _event_provider("primary-floods", Disaster.FLOOD, "primary")
    secondary = _event_provider(
        "secondary-floods", Disaster.FLOOD, "secondary", NOW - timedelta(hours=1)
    )
    service = _service(
        _registration(
            "Secondary floods", secondary, Disaster.FLOOD, tier=ProviderTier.SECONDARY
        ),
        _registration(
            "Primary floods", primary, Disaster.FLOOD, tier=ProviderTier.PRIMARY
        ),
    )

    snapshot = await service.execute()

    assert [item.event_id for item in snapshot.incidents] == ["primary", "secondary"]
    assert {item.provider_tier for item in snapshot.incidents} == {
        ProviderTier.PRIMARY,
        ProviderTier.SECONDARY,
    }


async def test_worldwide_earthquake_identity_merges_cross_source_events() -> None:
    emsc = FakeWorldwideProvider(
        "emsc-earthquakes",
        ProviderBatch(
            (
                _event(
                    "emsc-earthquakes",
                    Disaster.EARTHQUAKE,
                    "emsc-1",
                    NOW,
                    latitude=35.0,
                    longitude=139.0,
                ),
                _event(
                    "emsc-earthquakes",
                    Disaster.EARTHQUAKE,
                    "emsc-unrelated",
                    NOW,
                    latitude=36.5,
                    longitude=140.5,
                ),
            )
        ),
    )
    usgs = _event_provider(
        "usgs-earthquakes",
        Disaster.EARTHQUAKE,
        "usgs-1",
        NOW - timedelta(seconds=30),
        latitude=35.01,
        longitude=139.01,
    )
    service = _service(
        _registration("EMSC", emsc, Disaster.EARTHQUAKE),
        _registration("USGS", usgs, Disaster.EARTHQUAKE),
    )

    snapshot = await service.execute()

    assert len(snapshot.incidents) == 2
    matched = next(item for item in snapshot.incidents if item.event_id == "emsc-1")
    assert matched.physical_event_id is not None
    assert {item.source_id for item in matched.evidence_sources} == {
        "emsc-earthquakes",
        "usgs-earthquakes",
    }
    assert {item.event_id for item in snapshot.incidents} == {
        "emsc-1",
        "emsc-unrelated",
    }


async def test_acquisition_observations_are_separate_from_incident_counts() -> None:
    provider = FakeWorldwideProvider(
        "gfm-observations",
        ProviderBatch(
            (
                WorldwideDisasterEvent(
                    event_id="acquisition-1",
                    disaster=Disaster.FLOOD,
                    location="Sentinel acquisition",
                    event_time=NOW,
                    source=_source("gfm-observations", NOW),
                    geometry=point_event_geometry(
                        32.5,
                        133.5,
                        _source("gfm-observations", NOW),
                        estimated=True,
                    ),
                    observation_kind=ObservationKind.ACQUISITION,
                ),
            )
        ),
    )
    service = _service(_registration("GFM", provider, Disaster.FLOOD))

    snapshot = await service.execute()

    assert snapshot.incidents == ()
    assert len(snapshot.observations) == 1
    assert snapshot.observations[0].observation_kind is ObservationKind.ACQUISITION
    assert _coverage(snapshot)[Disaster.FLOOD].incident_count == 0


async def test_secondary_records_are_fallback_after_empty_primary() -> None:
    primary = FakeWorldwideProvider(
        "primary-floods",
        ProviderBatch(
            issues=(
                ProviderIssue(
                    "Primary floods",
                    "Primary floods returned no matching records.",
                    reason_code="empty_result",
                ),
            )
        ),
    )
    secondary = _event_provider("secondary-floods", Disaster.FLOOD, "fallback")
    service = _service(
        _registration(
            "Primary floods", primary, Disaster.FLOOD, tier=ProviderTier.PRIMARY
        ),
        _registration(
            "Secondary floods", secondary, Disaster.FLOOD, tier=ProviderTier.SECONDARY
        ),
    )

    snapshot = await service.execute()

    assert [item.event_id for item in snapshot.incidents] == ["fallback"]
    assert snapshot.incidents[0].provider_tier is ProviderTier.SECONDARY
    assert _coverage(snapshot)[Disaster.FLOOD].state is (
        IncidentCoverageState.EVENTS_FOUND
    )


async def test_provider_failure_degrades_only_affected_coverage() -> None:
    failed = FakeWorldwideProvider("failed-floods", RuntimeError("secret failure"))
    earthquake = _event_provider("earthquake-source", Disaster.EARTHQUAKE, "quake")
    service = _service(
        _registration("Failed floods", failed, Disaster.FLOOD),
        _registration("Earthquakes", earthquake, Disaster.EARTHQUAKE),
    )

    snapshot = await service.execute()

    assert [item.event_id for item in snapshot.incidents] == ["quake"]
    assert _coverage(snapshot)[Disaster.FLOOD].state is IncidentCoverageState.DEGRADED
    assert _coverage(snapshot)[Disaster.EARTHQUAKE].state is (
        IncidentCoverageState.EVENTS_FOUND
    )
    assert snapshot.warnings == (
        "Worldwide provider Failed floods could not be reached or returned "
        "invalid data.",
    )
    assert "secret failure" not in snapshot.warnings[0]


async def test_source_policy_invalid_records_are_excluded() -> None:
    invalid = FakeWorldwideProvider(
        "approved-source",
        ProviderBatch((_event("spoofed-source", Disaster.WILDFIRE, "bad", NOW),)),
    )
    service = _service(_registration("Wildfires", invalid, Disaster.WILDFIRE))

    snapshot = await service.execute()

    assert snapshot.incidents == ()
    assert _coverage(snapshot)[Disaster.WILDFIRE].state is (
        IncidentCoverageState.DEGRADED
    )
    assert snapshot.warnings == (
        "A worldwide disaster record violated source policy and was excluded.",
    )


async def test_successful_empty_result_differs_from_provider_failure() -> None:
    empty = FakeWorldwideProvider("empty-earthquakes", ProviderBatch())
    failed = FakeWorldwideProvider("failed-floods", RuntimeError("offline"))
    service = _service(
        _registration("Empty earthquakes", empty, Disaster.EARTHQUAKE),
        _registration("Failed floods", failed, Disaster.FLOOD),
    )

    snapshot = await service.execute()

    assert _coverage(snapshot)[Disaster.EARTHQUAKE].state is (
        IncidentCoverageState.NO_MATCHING_RECORDS
    )
    assert _coverage(snapshot)[Disaster.FLOOD].state is IncidentCoverageState.DEGRADED


async def test_unconfigured_worldwide_coverage_is_unavailable() -> None:
    provider = FakeWorldwideProvider("wildfires", ProviderBatch())
    service = _service(
        _registration(
            "Unconfigured wildfires", provider, Disaster.WILDFIRE, configured=False
        )
    )

    snapshot = await service.execute()

    assert _coverage(snapshot)[Disaster.WILDFIRE].state is (
        IncidentCoverageState.UNAVAILABLE
    )
    assert provider.queries == []


async def test_watch_observation_preserves_empty_failure_stale_and_unavailable() -> (
    None
):
    empty = FakeWorldwideProvider("empty-earthquakes", ProviderBatch())
    failed = FakeWorldwideProvider("failed-floods", RuntimeError("offline"))
    stale = _event_provider(
        "stale-wildfires", Disaster.WILDFIRE, "old-fire", NOW - timedelta(days=2)
    )
    service = _service(
        _registration("Empty earthquakes", empty, Disaster.EARTHQUAKE),
        _registration("Failed floods", failed, Disaster.FLOOD),
        _registration("Stale wildfires", stale, Disaster.WILDFIRE),
    )

    no_match = await service.observe_watch(_watch(Disaster.EARTHQUAKE))
    degraded = await service.observe_watch(_watch(Disaster.FLOOD))
    stale_result = await service.observe_watch(_watch(Disaster.WILDFIRE))
    unavailable = await service.observe_watch(_watch(Disaster.LANDSLIDE))

    assert no_match.coverage_state is WatchCoverageState.NO_MATCHING_RECORDS
    assert no_match.successful is True
    assert degraded.coverage_state is WatchCoverageState.DEGRADED
    assert degraded.successful is False and degraded.retryable is True
    assert degraded.provider_source_ids == ("failed-floods",)
    assert stale_result.coverage_state is WatchCoverageState.STALE
    assert stale_result.successful is False
    assert unavailable.coverage_state is WatchCoverageState.UNAVAILABLE
    assert unavailable.successful is False


async def test_query_bounds_separate_acquisition_from_result_paging() -> None:
    for field, maximum in (
        ("time_window_days", 30),
        ("limit_per_disaster", 20),
        ("acquisition_limit_per_disaster", 500),
    ):
        for value in (0, maximum + 1, True):
            with pytest.raises(ValueError, match=field):
                ActiveIncidentsQuery(**{field: value})

    events = tuple(
        _event(
            "earthquakes",
            Disaster.EARTHQUAKE,
            f"quake-{index}",
            NOW - timedelta(minutes=index),
        )
        for index in range(5)
    )
    provider = FakeWorldwideProvider("earthquakes", ProviderBatch(events))
    service = _service(_registration("Earthquakes", provider, Disaster.EARTHQUAKE))

    snapshot = await service.execute(
        ActiveIncidentsQuery(
            time_window_days=3,
            limit_per_disaster=2,
            acquisition_limit_per_disaster=4,
        )
    )

    assert [item.event_id for item in snapshot.incidents] == [
        "quake-0",
        "quake-1",
        "quake-2",
        "quake-3",
        "quake-4",
    ]
    provider_query, provider_now = provider.queries[0]
    assert provider_query.time_window_days == 3
    assert provider_query.limit == 4
    assert provider_now == NOW


async def test_incomplete_provider_scan_is_distinct_from_page_continuation() -> None:
    provider = FakeWorldwideProvider(
        "earthquakes",
        ProviderBatch(
            (
                _event(
                    "earthquakes",
                    Disaster.EARTHQUAKE,
                    "quake-1",
                    NOW,
                ),
            ),
            scan_complete=False,
            records_seen=50,
        ),
    )
    service = _service(_registration("Earthquakes", provider, Disaster.EARTHQUAKE))

    snapshot = await service.execute(ActiveIncidentsQuery(page_size=3))

    coverage = _coverage(snapshot)[Disaster.EARTHQUAKE]
    assert snapshot.has_more is False
    assert coverage.scan_complete is False
    assert coverage.records_seen == 50
    assert coverage.truncated is True
    assert coverage.state is IncidentCoverageState.DEGRADED


async def test_worldwide_provider_results_keep_coverage_and_retry_diagnostics() -> None:
    incomplete = FakeWorldwideProvider(
        "incomplete-floods",
        ProviderBatch(
            (_event("incomplete-floods", Disaster.FLOOD, "flood", NOW),),
            scan_complete=False,
            records_seen=50,
        ),
    )
    failed = FakeWorldwideProvider("failed-floods", RuntimeError("offline"))
    retrieval = IncidentRetrieval(
        ProviderRegistry(
            (
                _registration("Incomplete floods", incomplete, Disaster.FLOOD),
                _registration("Failed floods", failed, Disaster.FLOOD),
            )
        ),
        country_catalog=StaticCountryCatalog(),
    )

    result = await retrieval.worldwide(Disaster.FLOOD, ActiveIncidentsQuery(), now=NOW)

    assert [item.event_id for item in result.incidents] == ["flood"]
    assert result.coverage.state is IncidentCoverageState.DEGRADED
    assert result.coverage.scan_complete is False
    assert result.coverage.records_seen == 50
    assert result.coverage.truncated is True
    assert result.retryable is True
    assert {
        attempt.source_id: attempt.outcome for attempt in result.provider_attempts
    } == {
        "incomplete-floods": ProviderAttemptOutcome.INCOMPLETE,
        "failed-floods": ProviderAttemptOutcome.FAILED,
    }


async def test_descriptive_geometry_remains_without_coordinates() -> None:
    provider = _event_provider(
        "cyclones",
        Disaster.TROPICAL_CYCLONE,
        "storm",
        descriptive=True,
        location="Japan",
    )
    service = _service(_registration("Cyclones", provider, Disaster.TROPICAL_CYCLONE))

    snapshot = await service.execute()

    geometry = snapshot.incidents[0].geometry
    assert geometry is not None
    assert geometry.kind.value == "descriptive"
    assert geometry.coordinates == ()
    assert snapshot.incidents[0].source_authority is (
        SourceAuthority.SCIENTIFIC_AUTHORITY
    )


async def _worldwide_flood_batch(batch):
    provider = FakeWorldwideProvider("floods", batch)
    retrieval = IncidentRetrieval(
        ProviderRegistry((_registration("Floods", provider, Disaster.FLOOD),)),
        country_catalog=StaticCountryCatalog(),
    )
    return await retrieval.worldwide(Disaster.FLOOD, ActiveIncidentsQuery(), now=NOW)


async def test_incomplete_empty_page_is_not_a_successful_no_match():
    result = await _worldwide_flood_batch(
        ProviderBatch(scan_complete=False, records_seen=4)
    )
    assert result.coverage.state is IncidentCoverageState.DEGRADED
    assert not result.successful
    assert result.warnings
    (attempt,) = result.provider_attempts
    assert attempt.outcome is ProviderAttemptOutcome.INCOMPLETE
    assert attempt.truncated and attempt.records_seen == 4


@pytest.mark.parametrize("bad", [None, _event("other", Disaster.FLOOD, "foreign", NOW)])
async def test_rejected_sibling_cannot_supply_provider_freshness_or_drop_a_valid_event(
    bad,
):
    valid = _event("floods", Disaster.FLOOD, "kept", NOW - timedelta(hours=3))
    result = await _worldwide_flood_batch(ProviderBatch((bad, valid)))
    assert [event.event_id for event in result.incidents] == ["kept"]
    (attempt,) = result.provider_attempts
    assert attempt.admission_failure and attempt.records_seen == 2
    assert attempt.published_at == valid.source.updated_at


@pytest.mark.parametrize(
    "batch",
    [
        ProviderBatch(scan_complete=False, records_seen=9),
        ProviderBatch(
            issues=(
                ProviderIssue(
                    "Floods", "Page limit", reason_code="pagination_limit_reached"
                ),
            ),
            records_seen=9,
        ),
        RuntimeError("offline"),
    ],
)
async def test_country_watch_keeps_incomplete_provider_coverage(batch):
    result = await _country_flood_batch(batch)
    assert result.coverage.state is IncidentCoverageState.DEGRADED
    assert not result.successful
    assert result.coverage.truncated and not result.coverage.scan_complete
    assert result.coverage.records_seen == (0 if isinstance(batch, Exception) else 9)


async def _country_flood_batch(batch):
    class Provider(FakeWorldwideProvider):
        find_recent_events = FakeWorldwideProvider.find_worldwide_events

    provider = Provider("floods", batch)
    registration = _registration("Floods", provider, Disaster.FLOOD)
    scopes = frozenset({GeographicScope.COUNTRY})
    registry = ProviderRegistry(
        (
            replace(
                registration,
                event_provider=provider,
                capabilities=replace(
                    registration.capabilities,
                    geographic_scopes=scopes,
                    event_scopes=scopes,
                ),
            ),
        )
    )
    retrieval = IncidentRetrieval(
        registry,
        country_catalog=StaticCountryCatalog(),
        country_event_provider=provider,
    )
    watch = replace(
        _watch(Disaster.FLOOD), scope=IncidentWatchScope.country("JPN", "Japan")
    )
    return await retrieval.country(watch, ActiveIncidentsQuery(), now=NOW)


async def test_country_watch_uses_overlap_for_events_and_acquisitions():
    catalog = StaticCountryCatalog()
    event = DisasterEvent(
        "ongoing",
        Disaster.FLOOD,
        "Japan",
        catalog.get_by_alpha3("JPN"),
        NOW - timedelta(days=8),
        _source("floods", NOW),
        event_time_end=NOW,
    )
    acquisition = replace(
        event, event_id="inside", observation_kind=ObservationKind.ACQUISITION
    )
    result = await _country_flood_batch(
        ProviderBatch(
            (
                event,
                acquisition,
                replace(
                    event,
                    event_id="future",
                    event_time=NOW + timedelta(seconds=1),
                    event_time_end=None,
                ),
                replace(acquisition, event_id="expired", event_time_end=None),
                replace(
                    acquisition,
                    event_id="elsewhere",
                    country=catalog.get_by_alpha3("VNM"),
                ),
                replace(acquisition, event_id="other", disaster=Disaster.EARTHQUAKE),
            )
        )
    )
    assert [item.event_id for item in result.incidents] == ["ongoing"]
    assert [item.event_id for item in result.observations] == ["inside"]
    assert result.coverage.records_seen == 6


@pytest.mark.parametrize("retrieve", [_worldwide_flood_batch, _country_flood_batch])
async def test_explicit_incomplete_issue_overrides_default_scan_flag(retrieve):
    issue = ProviderIssue(
        "Floods", "Some pages unavailable", reason_code="incomplete_scan"
    )
    result = await retrieve(ProviderBatch(issues=(issue,)))
    assert result.coverage.truncated and not result.coverage.scan_complete
    assert not result.successful


@pytest.mark.parametrize(
    "metadata",
    [{"records_seen": count} for count in (-1, 0, True, "1", float("nan"), 2**31)]
    + [
        {"issues": (None,)},
        {"issues": (ProviderIssue("Floods", "invalid", reason_code=[]),)},
        {"scan_complete": "false"},
    ],
)
async def test_malformed_diagnostics_do_not_discard_valid_events(metadata):
    valid = _event("floods", Disaster.FLOOD, "kept", NOW)
    result = await _worldwide_flood_batch(ProviderBatch((valid,), **metadata))
    assert [event.event_id for event in result.incidents] == ["kept"]
    (attempt,) = result.provider_attempts
    assert attempt.records_seen == 1 and attempt.parse_failure
    assert attempt.outcome is ProviderAttemptOutcome.INCOMPLETE
    assert result.coverage.truncated and result.warnings


async def test_invalid_country_record_does_not_drop_usable_sibling():
    valid = DisasterEvent(
        "kept",
        Disaster.FLOOD,
        "Japan",
        StaticCountryCatalog().get_by_alpha3("JPN"),
        NOW,
        _source("floods", NOW),
    )
    result = await _country_flood_batch(ProviderBatch((None, valid)))
    assert [event.event_id for event in result.incidents] == ["kept"]
    assert result.coverage.state is IncidentCoverageState.DEGRADED
    assert result.warnings and result.coverage.records_seen == 2
