"""GDACS executable provider-family registrations."""

from dataclasses import dataclass

from disaster_monitor.application.sources.provider_registry import (
    ProviderRegistration,
    ProviderTier,
)
from disaster_monitor.domain.disaster import Disaster
from disaster_monitor.infrastructure.disaster.gdacs_adapter import (
    GdacsEarthquakeAdapter,
    GdacsFloodAdapter,
    GdacsTropicalCycloneAdapter,
    GdacsVolcanicEruptionAdapter,
    GdacsWildfireAdapter,
)
from disaster_monitor.infrastructure.disaster.registrations.common import (
    RegistrationContext,
    event_registration,
)


@dataclass(frozen=True, slots=True)
class GdacsRegistrations:
    earthquakes: ProviderRegistration
    floods: ProviderRegistration
    wildfires: ProviderRegistration
    tropical_cyclones: ProviderRegistration
    volcanic_eruptions: ProviderRegistration


def build(context: RegistrationContext) -> GdacsRegistrations:
    options = context.geographic_options(
        timeout_seconds=context.settings.gdacs_provider_timeout_seconds
    )
    return GdacsRegistrations(
        earthquakes=event_registration(
            GdacsEarthquakeAdapter(**options),
            Disaster.EARTHQUAKE,
            ProviderTier.SECONDARY,
        ),
        floods=event_registration(
            GdacsFloodAdapter(**options), Disaster.FLOOD, ProviderTier.SECONDARY
        ),
        tropical_cyclones=event_registration(
            GdacsTropicalCycloneAdapter(**options),
            Disaster.TROPICAL_CYCLONE,
            ProviderTier.SECONDARY,
        ),
        wildfires=event_registration(
            GdacsWildfireAdapter(**options), Disaster.WILDFIRE, ProviderTier.SECONDARY
        ),
        volcanic_eruptions=event_registration(
            GdacsVolcanicEruptionAdapter(**options),
            Disaster.VOLCANIC_ERUPTION,
            ProviderTier.SECONDARY,
        ),
    )
