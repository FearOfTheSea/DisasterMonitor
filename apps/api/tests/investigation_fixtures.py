"""Compose deterministic investigation providers at the same boundary as the API."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from disaster_monitor.application.agent.models import SourceDescriptor
from disaster_monitor.application.agent.tooling import DisasterToolDependencies
from disaster_monitor.application.ports.disaster_information import (
    DisasterEventProvider,
    SituationReportProvider,
)
from disaster_monitor.application.sources.provider_registry import (
    ProviderCapabilities,
    ProviderRegistration,
    ProviderRegistry,
    ProviderRole,
)
from disaster_monitor.domain.disaster import Disaster
from disaster_monitor.infrastructure.composition_models import InvestigationResources


class EmptySourceCatalog:
    version = "fixture"

    def sources(self) -> tuple[SourceDescriptor, ...]:
        return ()

    def get(self, source_id: str) -> SourceDescriptor | None:
        return None


@dataclass
class FixtureProviderIdentity:
    source_id: str
    allowed_hosts: frozenset[str] = field(default_factory=frozenset)


def fixture_capabilities(
    disasters: frozenset[Disaster],
) -> tuple[ProviderCapabilities, ProviderCapabilities]:
    return (
        ProviderCapabilities(
            frozenset({ProviderRole.EVENT_DISCOVERY}), disasters, None
        ),
        ProviderCapabilities(
            frozenset({ProviderRole.SITUATION_EVIDENCE}), disasters, None
        ),
    )


def fixture_investigation(
    event_provider: DisasterEventProvider,
    situation_provider: SituationReportProvider,
    *,
    provider_capabilities: tuple[ProviderCapabilities, ProviderCapabilities],
    clock: Callable[[], datetime],
) -> InvestigationResources:
    registry = ProviderRegistry(
        (
            ProviderRegistration(
                "Injected event provider",
                FixtureProviderIdentity("injected-event-provider"),
                provider_capabilities[0],
                event_provider=event_provider,
            ),
            ProviderRegistration(
                "Injected situation provider",
                FixtureProviderIdentity("injected-situation-provider"),
                provider_capabilities[1],
                situation_provider=situation_provider,
            ),
        )
    )
    return InvestigationResources(
        DisasterToolDependencies(
            provider_registry=registry,
            source_catalog=EmptySourceCatalog(),
            event_provider=event_provider,
            situation_provider=situation_provider,
            clock=clock,
        )
    )
