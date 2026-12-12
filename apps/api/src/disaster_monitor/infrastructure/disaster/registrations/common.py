"""Shared inputs and capability shapes for executable provider registration."""

from dataclasses import dataclass
from typing import Protocol, TypedDict

from disaster_monitor.application.disaster import GeographicScope
from disaster_monitor.application.ports.disaster_information import (
    DisasterEventProvider,
    SituationReportProvider,
    WorldwideDisasterProvider,
    WorldwideSituationProvider,
)
from disaster_monitor.application.ports.provider_registry import ProviderIdentity
from disaster_monitor.application.sources.provider_registry import (
    ProviderCapabilities,
    ProviderRegistration,
    ProviderRole,
    ProviderTier,
)
from disaster_monitor.domain.disaster import Disaster
from disaster_monitor.infrastructure.configuration import Settings
from disaster_monitor.infrastructure.disaster.http import SourcePayloadRecorder
from disaster_monitor.infrastructure.geography.static_country_catalog import (
    StaticCountryCatalog,
)


class ProviderHttpOptions(TypedDict):
    snapshot_recorder: SourcePayloadRecorder | None
    timeout_seconds: float
    max_response_bytes: int


class GeographicProviderOptions(ProviderHttpOptions):
    geography: StaticCountryCatalog


@dataclass(frozen=True, slots=True)
class RegistrationContext:
    settings: Settings
    geography: StaticCountryCatalog
    snapshot_recorder: SourcePayloadRecorder | None

    def http_options(
        self, *, timeout_seconds: float | None = None
    ) -> ProviderHttpOptions:
        return {
            "snapshot_recorder": self.snapshot_recorder,
            "timeout_seconds": (
                self.settings.disaster_provider_timeout_seconds
                if timeout_seconds is None
                else timeout_seconds
            ),
            "max_response_bytes": self.settings.disaster_provider_max_response_bytes,
        }

    def geographic_options(
        self, *, timeout_seconds: float | None = None
    ) -> GeographicProviderOptions:
        return {
            "geography": self.geography,
            **self.http_options(timeout_seconds=timeout_seconds),
        }


class EventDiscoveryAdapter(
    ProviderIdentity, DisasterEventProvider, WorldwideDisasterProvider, Protocol
):
    provider_name: str


class WorldwideSituationAdapter(
    ProviderIdentity, SituationReportProvider, WorldwideSituationProvider, Protocol
):
    provider_name: str


def event_registration(
    adapter: EventDiscoveryAdapter, disaster: Disaster, tier: ProviderTier
) -> ProviderRegistration:
    return ProviderRegistration(
        adapter.provider_name,
        adapter,
        event_capabilities(disaster),
        tier=tier,
        source_id=adapter.source_id,
        allowed_hosts=adapter.allowed_hosts,
        event_provider=adapter,
        worldwide_provider=adapter,
    )


def worldwide_situation_registration(
    adapter: WorldwideSituationAdapter,
    disaster: Disaster,
    tier: ProviderTier,
    *,
    requires_configuration: bool = False,
    configured: bool = True,
) -> ProviderRegistration:
    return ProviderRegistration(
        adapter.provider_name,
        adapter,
        situation_capabilities(
            frozenset({disaster}),
            worldwide=True,
            requires_configuration=requires_configuration,
        ),
        tier=tier,
        source_id=adapter.source_id,
        configured=configured,
        allowed_hosts=adapter.allowed_hosts,
        situation_provider=adapter,
        worldwide_situation_provider=adapter,
    )


def event_capabilities(disaster: Disaster) -> ProviderCapabilities:
    scopes = frozenset({GeographicScope.COUNTRY, GeographicScope.WORLDWIDE})
    return ProviderCapabilities(
        roles=frozenset({ProviderRole.EVENT_DISCOVERY}),
        disasters=frozenset({disaster}),
        country_codes=None,
        geographic_scopes=scopes,
        event_scopes=scopes,
    )


def situation_capabilities(
    disasters: frozenset[Disaster],
    *,
    worldwide: bool,
    requires_configuration: bool = False,
) -> ProviderCapabilities:
    scopes = (
        frozenset({GeographicScope.COUNTRY, GeographicScope.WORLDWIDE})
        if worldwide
        else frozenset({GeographicScope.COUNTRY})
    )
    return ProviderCapabilities(
        roles=frozenset({ProviderRole.SITUATION_EVIDENCE}),
        disasters=disasters,
        country_codes=None,
        requires_configuration=requires_configuration,
        geographic_scopes=scopes,
        situation_scopes=scopes,
    )
