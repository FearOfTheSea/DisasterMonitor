"""Aggregate executable provider-family registrations for composition."""

from disaster_monitor.application.sources.provider_registry import (
    ProviderRegistration,
    ProviderTier,
)
from disaster_monitor.domain.disaster import Disaster
from disaster_monitor.infrastructure.configuration import Settings
from disaster_monitor.infrastructure.disaster.cems_gfm_adapter import CemsGfmAdapter
from disaster_monitor.infrastructure.disaster.emsc_adapter import EmscEarthquakeAdapter
from disaster_monitor.infrastructure.disaster.http import SourcePayloadRecorder
from disaster_monitor.infrastructure.disaster.ibtracs_adapter import IbtracsTrackAdapter
from disaster_monitor.infrastructure.disaster.nasa_coolr_adapter import (
    NasaCoolrLandslideAdapter,
)
from disaster_monitor.infrastructure.disaster.nasa_eonet_adapter import (
    NasaEonetWildfireAdapter,
)
from disaster_monitor.infrastructure.disaster.nhc_forecast_adapter import (
    NhcCycloneForecastAdapter,
)
from disaster_monitor.infrastructure.disaster.registrations import (
    copernicus_ems_mapping,
    gdacs_situation,
)
from disaster_monitor.infrastructure.disaster.registrations.common import (
    RegistrationContext,
    event_registration,
    worldwide_situation_registration,
)
from disaster_monitor.infrastructure.disaster.registrations.gdacs import (
    build as build_gdacs,
)
from disaster_monitor.infrastructure.disaster.registrations.nasa_firms import (
    build as build_nasa_firms,
)
from disaster_monitor.infrastructure.disaster.registrations.reliefweb import (
    build as build_reliefweb,
)
from disaster_monitor.infrastructure.disaster.smithsonian_gvp_adapter import (
    SmithsonianGvpAdapter,
)
from disaster_monitor.infrastructure.disaster.usgs_adapter import UsgsEarthquakeAdapter
from disaster_monitor.infrastructure.geography.static_country_catalog import (
    StaticCountryCatalog,
)


def build_provider_registrations(
    settings: Settings,
    geography: StaticCountryCatalog,
    snapshot_recorder: SourcePayloadRecorder | None,
) -> tuple[ProviderRegistration, ...]:
    """Build the governed executable registry without consulting the source catalog."""
    context = RegistrationContext(settings, geography, snapshot_recorder)
    gdacs = build_gdacs(context)
    event_options = context.geographic_options()
    http_options = context.http_options()
    return (
        event_registration(
            CemsGfmAdapter(**event_options), Disaster.FLOOD, ProviderTier.PRIMARY
        ),
        gdacs.floods,
        gdacs.earthquakes,
        event_registration(
            EmscEarthquakeAdapter(**event_options),
            Disaster.EARTHQUAKE,
            ProviderTier.SECONDARY,
        ),
        event_registration(
            UsgsEarthquakeAdapter(**event_options),
            Disaster.EARTHQUAKE,
            ProviderTier.SECONDARY,
        ),
        event_registration(
            NasaEonetWildfireAdapter(**event_options),
            Disaster.WILDFIRE,
            ProviderTier.PRIMARY,
        ),
        gdacs.wildfires,
        *build_nasa_firms(context),
        event_registration(
            NasaCoolrLandslideAdapter(**event_options),
            Disaster.LANDSLIDE,
            ProviderTier.PRIMARY,
        ),
        *copernicus_ems_mapping.build(context),
        gdacs.tropical_cyclones,
        worldwide_situation_registration(
            IbtracsTrackAdapter(**http_options),
            Disaster.TROPICAL_CYCLONE,
            ProviderTier.SECONDARY,
        ),
        worldwide_situation_registration(
            NhcCycloneForecastAdapter(**http_options),
            Disaster.TROPICAL_CYCLONE,
            ProviderTier.PRIMARY,
        ),
        event_registration(
            SmithsonianGvpAdapter(**event_options),
            Disaster.VOLCANIC_ERUPTION,
            ProviderTier.PRIMARY,
        ),
        gdacs.volcanic_eruptions,
        *build_reliefweb(context),
        *gdacs_situation.build(context),
    )


__all__ = ["build_provider_registrations"]
