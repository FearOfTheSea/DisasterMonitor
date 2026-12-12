"""NASA FIRMS executable provider registration."""

from disaster_monitor.application.sources.provider_registry import (
    ProviderRegistration,
    ProviderTier,
)
from disaster_monitor.domain.disaster import Disaster
from disaster_monitor.infrastructure.disaster.nasa_firms_adapter import (
    NasaFirmsObservationAdapter,
)
from disaster_monitor.infrastructure.disaster.registrations.common import (
    RegistrationContext,
    worldwide_situation_registration,
)


def build(context: RegistrationContext) -> tuple[ProviderRegistration, ...]:
    adapter = NasaFirmsObservationAdapter(
        map_key=context.settings.nasa_firms_map_key,
        **context.http_options(),
    )
    return (
        worldwide_situation_registration(
            adapter,
            Disaster.WILDFIRE,
            ProviderTier.SECONDARY,
            requires_configuration=True,
            configured=adapter.configured,
        ),
    )
