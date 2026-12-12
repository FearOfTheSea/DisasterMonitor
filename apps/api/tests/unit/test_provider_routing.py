from datetime import UTC, datetime

import pytest

from disaster_monitor.application.disaster import (
    DisasterQuery,
    GeographicScope,
    ProviderBatch,
    WorldwideDisasterQuery,
)
from disaster_monitor.application.evidence.source_evidence_policy import (
    validate_event_evidence,
    validate_situation_evidence,
)
from disaster_monitor.application.sources.provider_registry import (
    ProviderCapabilities,
    ProviderRegistration,
    ProviderRegistry,
    ProviderRole,
    ProviderTier,
)
from disaster_monitor.domain.disaster import (
    Disaster,
    DisasterEvent,
    SituationReport,
    SourceReference,
)
from disaster_monitor.infrastructure.composition import build_investigation_resources
from disaster_monitor.infrastructure.configuration import Settings
from disaster_monitor.infrastructure.disaster.composite import (
    CompositeDisasterEventProvider,
    CompositeSituationReportProvider,
)
from disaster_monitor.infrastructure.geography.static_country_catalog import (
    StaticCountryCatalog,
)

NOW = datetime(2026, 8, 6, 3, 0, tzinfo=UTC)
CATALOG = StaticCountryCatalog()
JAPAN = CATALOG.get_by_alpha3("JPN")
VENEZUELA = CATALOG.get_by_alpha3("VEN")
assert JAPAN is not None and VENEZUELA is not None

EXPECTED_EVENT_DISCOVERY_AUTHORITIES = {
    Disaster.DROUGHT: (),
    Disaster.EARTHQUAKE: (
        ("EMSC SeismicPortal", "emsc-earthquakes", ProviderTier.SECONDARY),
        ("GDACS earthquakes", "gdacs-earthquakes", ProviderTier.SECONDARY),
        ("USGS", "usgs-earthquakes", ProviderTier.SECONDARY),
    ),
    Disaster.FLOOD: (
        (
            "CEMS Global Flood Monitoring (GFM)",
            "cems-gfm-floods",
            ProviderTier.PRIMARY,
        ),
        ("GDACS floods", "gdacs-floods", ProviderTier.SECONDARY),
    ),
    Disaster.WILDFIRE: (
        (
            "NASA EONET Wildfires",
            "nasa-eonet-wildfires",
            ProviderTier.PRIMARY,
        ),
        ("GDACS wildfires", "gdacs-wildfires", ProviderTier.SECONDARY),
    ),
    Disaster.LANDSLIDE: (
        (
            "NASA COOLR Landslides",
            "nasa-coolr-landslides",
            ProviderTier.PRIMARY,
        ),
    ),
    Disaster.TROPICAL_CYCLONE: (
        (
            "GDACS tropical cyclones",
            "gdacs-tropical-cyclones",
            ProviderTier.SECONDARY,
        ),
    ),
    Disaster.VOLCANIC_ERUPTION: (
        (
            "Smithsonian / USGS Weekly Volcanic Activity Report",
            "smithsonian-usgs-volcanic-activity",
            ProviderTier.PRIMARY,
        ),
        (
            "GDACS volcanic eruptions",
            "gdacs-volcanic-eruptions",
            ProviderTier.SECONDARY,
        ),
    ),
}


def _query(disaster: Disaster, country=JAPAN) -> DisasterQuery:
    return DisasterQuery(disaster, country, "recent", ("latest developments",))


class RecordingEventProvider:
    def __init__(self, name: str, source_id: str) -> None:
        self.provider_name = name
        self.source_id = source_id
        self.queries: list[DisasterQuery] = []

    async def find_recent_events(self, query: DisasterQuery, *, now: datetime):
        self.queries.append(query)
        source = SourceReference(
            self.source_id,
            self.provider_name,
            f"{self.provider_name} event",
            f"https://example.test/{self.provider_name}",
            now,
            now,
            now,
        )
        return ProviderBatch(
            (
                DisasterEvent(
                    f"{self.provider_name}:event",
                    query.disaster,
                    query.country.canonical_name,
                    query.country,
                    now,
                    source,
                ),
            )
        )


class RecordingSituationProvider:
    provider_name = "Global Situation"

    def __init__(self) -> None:
        self.queries: list[DisasterQuery] = []

    async def get_situation_reports(
        self,
        event: DisasterEvent,
        query: DisasterQuery,
        *,
        now: datetime,
    ):
        self.queries.append(query)
        return ProviderBatch[SituationReport]()


def _registry():
    global_catalog = RecordingEventProvider("Global Catalog", "global-catalog-events")
    usgs = RecordingEventProvider("USGS", "usgs-events")
    global_situation = RecordingSituationProvider()
    event_japan = ProviderCapabilities(
        frozenset({ProviderRole.EVENT_DISCOVERY}),
        frozenset({Disaster.EARTHQUAKE}),
        frozenset({"JPN"}),
    )
    registry = ProviderRegistry(
        (
            ProviderRegistration(
                "Global Catalog",
                global_catalog,
                event_japan,
                source_id="global-catalog-events",
                allowed_hosts=frozenset({"example.test"}),
                event_provider=global_catalog,
            ),
            ProviderRegistration(
                "USGS",
                usgs,
                ProviderCapabilities(
                    frozenset({ProviderRole.EVENT_DISCOVERY}),
                    frozenset({Disaster.EARTHQUAKE}),
                    None,
                ),
                source_id="usgs-events",
                allowed_hosts=frozenset({"example.test"}),
                event_provider=usgs,
            ),
            ProviderRegistration(
                "Global Situation",
                global_situation,
                ProviderCapabilities(
                    frozenset({ProviderRole.SITUATION_EVIDENCE}),
                    frozenset({Disaster.EARTHQUAKE}),
                    frozenset({"JPN"}),
                ),
                source_id="global-situation-reports",
                allowed_hosts=frozenset({"example.test"}),
                situation_provider=global_situation,
            ),
            ProviderRegistration(
                "Global Reports",
                object(),
                ProviderCapabilities(
                    frozenset({ProviderRole.SITUATION_EVIDENCE}),
                    frozenset(Disaster),
                    None,
                    requires_configuration=True,
                ),
                source_id="global-reports-reports",
                configured=False,
                allowed_hosts=frozenset({"example.test"}),
                situation_provider=global_situation,
            ),
        )
    )
    return registry, global_catalog, usgs, global_situation


@pytest.mark.asyncio
async def test_capabilities_include_japan_providers_and_exclude_them_abroad() -> None:
    registry, global_catalog, usgs, global_situation = _registry()
    events = CompositeDisasterEventProvider(registry, validate=validate_event_evidence)
    situations = CompositeSituationReportProvider(
        registry, validate=validate_situation_evidence
    )

    japan_query = _query(Disaster.EARTHQUAKE)
    japan_batch = await events.find_recent_events(japan_query, now=NOW)
    await situations.get_situation_reports(japan_batch.records[0], japan_query, now=NOW)
    assert global_catalog.queries == [japan_query]
    assert usgs.queries == [japan_query]
    assert global_situation.queries == [japan_query]

    venezuela_query = _query(Disaster.EARTHQUAKE, VENEZUELA)
    foreign_batch = await events.find_recent_events(venezuela_query, now=NOW)
    await situations.get_situation_reports(
        foreign_batch.records[0], venezuela_query, now=NOW
    )
    assert global_catalog.queries == [japan_query]
    assert usgs.queries == [japan_query, venezuela_query]
    assert global_situation.queries == [japan_query]


@pytest.mark.asyncio
async def test_configured_registry_routes_only_physical_event_discovery_sources() -> (
    None
):
    service = build_investigation_resources(Settings(), country_catalog=CATALOG)
    try:
        registry = service.dependencies.provider_registry
        assert set(EXPECTED_EVENT_DISCOVERY_AUTHORITIES) == set(Disaster)
        for disaster in Disaster:
            expected = EXPECTED_EVENT_DISCOVERY_AUTHORITIES[disaster]
            for country in CATALOG.countries():
                selection = registry.select(
                    _query(disaster, country), ProviderRole.EVENT_DISCOVERY
                )
                assert [
                    (item.name, item.source_id, item.tier)
                    for item in selection.registrations
                ] == list(expected)
                assert all(
                    GeographicScope.COUNTRY in registration.capabilities.event_scopes
                    for registration in selection.registrations
                )
                assert all(
                    registration.capabilities.country_codes is None
                    for registration in selection.registrations
                )
            worldwide = registry.select(
                WorldwideDisasterQuery(disaster), ProviderRole.EVENT_DISCOVERY
            )
            assert [
                (item.name, item.source_id, item.tier)
                for item in worldwide.registrations
            ] == list(expected)
            assert all(
                GeographicScope.WORLDWIDE in registration.capabilities.event_scopes
                for registration in worldwide.registrations
            )
    finally:
        await service.lifecycle.shutdown()


def test_disabled_global_reports_is_a_configuration_limitation() -> None:
    registry, _global_catalog, _usgs, _global_situation = _registry()
    selection = registry.select(
        _query(Disaster.EARTHQUAKE), ProviderRole.SITUATION_EVIDENCE
    )

    assert [item.name for item in selection.registrations] == ["Global Situation"]
    assert selection.unavailable_configuration == ("Global Reports",)


@pytest.mark.asyncio
async def test_gfm_and_gdacs_floods_are_routable_for_every_catalog_country() -> None:
    service = build_investigation_resources(Settings(), country_catalog=CATALOG)
    try:
        registry = service.dependencies.provider_registry
        for country in CATALOG.countries():
            selection = registry.select(
                _query(Disaster.FLOOD, country), ProviderRole.EVENT_DISCOVERY
            )
            assert [item.name for item in selection.registrations] == [
                "CEMS Global Flood Monitoring (GFM)",
                "GDACS floods",
            ]
    finally:
        await service.lifecycle.shutdown()


@pytest.mark.asyncio
async def test_firms_is_optional_wildfire_observation_evidence_not_discovery() -> None:
    disabled = build_investigation_resources(
        Settings(_env_file=None, nasa_firms_map_key=None), country_catalog=CATALOG
    )
    try:
        registry = disabled.dependencies.provider_registry
        situation = registry.select(
            _query(Disaster.WILDFIRE), ProviderRole.SITUATION_EVIDENCE
        )
        assert [item.source_id for item in situation.registrations] == [
            "copernicus-rapid-mapping-wildfires",
            "gdacs-situation-reports",
        ]
        assert situation.unavailable_configuration == (
            "NASA FIRMS observations",
            "ReliefWeb",
        )
        assert all(
            item.name != "NASA FIRMS observations"
            for item in registry.select(
                _query(Disaster.WILDFIRE), ProviderRole.EVENT_DISCOVERY
            ).registrations
        )
        descriptor = disabled.dependencies.source_catalog.get("nasa-firms-observations")
        assert descriptor is not None
        assert descriptor.configured is False
    finally:
        await disabled.lifecycle.shutdown()

    enabled = build_investigation_resources(
        Settings(_env_file=None, nasa_firms_map_key="configured-test-key"),
        country_catalog=CATALOG,
    )
    try:
        registry = enabled.dependencies.provider_registry
        situation = registry.select(
            _query(Disaster.WILDFIRE), ProviderRole.SITUATION_EVIDENCE
        )
        assert [
            (item.name, item.source_id, item.tier) for item in situation.registrations
        ] == [
            (
                "Copernicus EMS Rapid Mapping wildfires",
                "copernicus-rapid-mapping-wildfires",
                ProviderTier.SECONDARY,
            ),
            (
                "GDACS situation reports",
                "gdacs-situation-reports",
                ProviderTier.SECONDARY,
            ),
            (
                "NASA FIRMS observations",
                "nasa-firms-observations",
                ProviderTier.SECONDARY,
            ),
        ]
        registration = situation.registrations[0]
        assert registration.capabilities.roles == frozenset(
            {ProviderRole.SITUATION_EVIDENCE}
        )
        assert registration.capabilities.situation_scopes == frozenset(
            {GeographicScope.COUNTRY, GeographicScope.WORLDWIDE}
        )
        assert (
            enabled.dependencies.source_catalog.get(
                "nasa-firms-observations"
            ).configured
            is True
        )
    finally:
        await enabled.lifecycle.shutdown()


@pytest.mark.asyncio
async def test_copernicus_rapid_mapping_is_map_evidence_for_supported_disasters() -> (
    None
):
    service = build_investigation_resources(
        Settings(_env_file=None), country_catalog=CATALOG
    )
    try:
        registry = service.dependencies.provider_registry
        for disaster in set(Disaster) - {Disaster.DROUGHT}:
            source_id = {
                Disaster.EARTHQUAKE: "copernicus-rapid-mapping-earthquakes",
                Disaster.FLOOD: "copernicus-rapid-mapping-floods",
                Disaster.WILDFIRE: "copernicus-rapid-mapping-wildfires",
                Disaster.LANDSLIDE: "copernicus-rapid-mapping-landslides",
                Disaster.TROPICAL_CYCLONE: (
                    "copernicus-rapid-mapping-tropical-cyclones"
                ),
                Disaster.VOLCANIC_ERUPTION: (
                    "copernicus-rapid-mapping-volcanic-eruptions"
                ),
            }[disaster]
            country = registry.select(_query(disaster), ProviderRole.SITUATION_EVIDENCE)
            worldwide = registry.select(
                WorldwideDisasterQuery(disaster),
                ProviderRole.SITUATION_EVIDENCE,
            )

            assert source_id in {item.source_id for item in country.registrations}
            assert source_id in {item.source_id for item in worldwide.registrations}
            assert all(
                item.source_id != source_id
                for item in registry.select(
                    _query(disaster), ProviderRole.EVENT_DISCOVERY
                ).registrations
            )
        drought = registry.select(
            _query(Disaster.DROUGHT), ProviderRole.SITUATION_EVIDENCE
        )
        assert all(
            not item.source_id.startswith("copernicus-rapid-mapping-")
            for item in drought.registrations
        )
    finally:
        await service.lifecycle.shutdown()


@pytest.mark.asyncio
async def test_cyclone_map_sources_are_situation_context_not_discovery() -> None:
    service = build_investigation_resources(
        Settings(_env_file=None), country_catalog=CATALOG
    )
    try:
        registry = service.dependencies.provider_registry
        country = registry.select(
            _query(Disaster.TROPICAL_CYCLONE), ProviderRole.SITUATION_EVIDENCE
        )
        worldwide = registry.select(
            WorldwideDisasterQuery(Disaster.TROPICAL_CYCLONE),
            ProviderRole.SITUATION_EVIDENCE,
        )

        assert [
            (item.name, item.source_id, item.tier) for item in country.registrations
        ] == [
            (
                "NOAA NHC/CPHC cyclone forecasts",
                "noaa-nhc-cyclone-forecast",
                ProviderTier.PRIMARY,
            ),
            (
                "Copernicus EMS Rapid Mapping tropical cyclones",
                "copernicus-rapid-mapping-tropical-cyclones",
                ProviderTier.SECONDARY,
            ),
            (
                "GDACS situation reports",
                "gdacs-situation-reports",
                ProviderTier.SECONDARY,
            ),
            (
                "NOAA IBTrACS track reconciliation",
                "noaa-ibtracs-tracks",
                ProviderTier.SECONDARY,
            ),
        ]
        assert country.unavailable_configuration == ("ReliefWeb",)
        assert [item.name for item in worldwide.registrations] == [
            "NOAA NHC/CPHC cyclone forecasts",
            "Copernicus EMS Rapid Mapping tropical cyclones",
            "NOAA IBTrACS track reconciliation",
        ]
        discovery_names = {
            item.name
            for item in registry.select(
                _query(Disaster.TROPICAL_CYCLONE),
                ProviderRole.EVENT_DISCOVERY,
            ).registrations
        }
        assert "NOAA NHC/CPHC cyclone forecasts" not in discovery_names
        assert "NOAA IBTrACS track reconciliation" not in discovery_names
    finally:
        await service.lifecycle.shutdown()
