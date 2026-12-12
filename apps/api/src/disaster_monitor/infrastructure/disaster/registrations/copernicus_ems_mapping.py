"""Copernicus EMS Mapping executable provider registration."""

from disaster_monitor.application.sources.provider_registry import (
    ProviderRegistration,
    ProviderTier,
)
from disaster_monitor.domain.disaster import Disaster
from disaster_monitor.infrastructure.disaster.copernicus_ems_mapping_adapter import (
    CopernicusRapidMappingAdapter,
)
from disaster_monitor.infrastructure.disaster.registrations.common import (
    RegistrationContext,
    worldwide_situation_registration,
)


def build(context: RegistrationContext) -> tuple[ProviderRegistration, ...]:
    supported = tuple(
        disaster for disaster in Disaster if disaster is not Disaster.DROUGHT
    )
    return tuple(_registration(context, disaster) for disaster in supported)


def _registration(
    context: RegistrationContext, disaster: Disaster
) -> ProviderRegistration:
    adapter = CopernicusRapidMappingAdapter(
        disaster=disaster,
        **context.http_options(),
    )
    return worldwide_situation_registration(adapter, disaster, ProviderTier.SECONDARY)
