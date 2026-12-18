"""Project FDSN earthquake collections after provider-specific record parsing."""

from collections.abc import Callable
from datetime import datetime

from disaster_monitor.application.disaster import (
    ProviderBatch,
    ProviderIssue,
    WorldwideDisasterEvent,
)
from disaster_monitor.application.ports.provider_failures import ProviderFailureReason
from disaster_monitor.domain.disaster import (
    Country,
    Disaster,
    EarthquakeEvent,
    EventGeographyStatus,
    EventGeometry,
    EventMeasurement,
    SourceReference,
)
from disaster_monitor.infrastructure.disaster.errors import (
    empty_result,
)
from disaster_monitor.infrastructure.disaster.geojson import (
    feature_collection,
    parse_features,
)


def earthquake_event(
    event_id: str,
    location: str,
    event_time: datetime,
    source: SourceReference,
    geometry: EventGeometry,
    measurements: tuple[EventMeasurement, ...],
    provider_ids: tuple[str, ...],
    *,
    country: Country | None,
    geography_status: EventGeographyStatus,
    is_aftershock: bool = False,
) -> EarthquakeEvent | WorldwideDisasterEvent:
    if country is None:
        return WorldwideDisasterEvent(
            event_id=event_id,
            disaster=Disaster.EARTHQUAKE,
            location=location,
            event_time=event_time,
            source=source,
            geometry=geometry,
            measurements=measurements,
            provider_ids=provider_ids,
        )
    return EarthquakeEvent(
        event_id=event_id,
        disaster=Disaster.EARTHQUAKE,
        location=location,
        country=country,
        event_time=event_time,
        source=source,
        geometry=geometry,
        measurements=measurements,
        provider_ids=provider_ids,
        geography_status=geography_status,
        is_aftershock=is_aftershock,
    )


def earthquake_feature_batch[Event](
    payload: object,
    parse_feature: Callable[[object, int], tuple[Event | None, ProviderIssue | None]],
    *,
    provider: str,
    limit: int,
    approximate_country: bool,
    schema_provider: str,
    schema_failure: ProviderFailureReason | str,
) -> ProviderBatch[Event]:
    features = feature_collection(
        payload,
        schema_provider,
        reason=schema_failure,
        list_label=f"{schema_provider} GeoJSON",
    )
    events, issues = parse_features(features[:limit], parse_feature)
    if events and approximate_country:
        issues.append(
            ProviderIssue(
                provider,
                f"{provider}: Country membership was validated only against an "
                "approximate bounding box.",
                reason_code="country_membership_approximate",
            )
        )
    if not events and not issues:
        issues.append(empty_result(provider))
    scan_complete = len(features) < limit
    if not scan_complete:
        issues.append(
            ProviderIssue(
                provider,
                f"{provider}: The acquisition limit was reached; additional matching "
                "records may exist.",
                reason_code="acquisition_limit_reached",
            )
        )
    return ProviderBatch(
        tuple(events),
        tuple(issues),
        scan_complete=scan_complete,
        records_seen=len(features),
    )
