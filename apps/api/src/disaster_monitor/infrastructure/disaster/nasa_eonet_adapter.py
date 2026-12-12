"""NASA EONET wildfire event discovery through the v3 events API."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from math import isfinite
from urllib.parse import parse_qs, quote, urlparse

from disaster_monitor.application.disaster import (
    DisasterQuery,
    ProviderBatch,
    ProviderIssue,
    WorldwideDisasterEvent,
    WorldwideDisasterQuery,
)
from disaster_monitor.domain.disaster import (
    Country,
    Disaster,
    DisasterEvent,
    EventCoordinate,
    EventGeographyStatus,
    EventGeometry,
    EventGeometryKind,
    EventMeasurement,
    IncidentActivityStatus,
    MeasurementKind,
    SourceAuthority,
    SourceReference,
    point_event_geometry,
)
from disaster_monitor.infrastructure.disaster.errors import (
    DisasterProviderResponseError,
)
from disaster_monitor.infrastructure.disaster.http import captured_snapshot_id
from disaster_monitor.infrastructure.disaster.nasa_eonet_geometry import (
    observation_matches_country,
)
from disaster_monitor.infrastructure.disaster.nasa_event_catalog import (
    NasaEventCatalog,
    catalog_time_window,
    require_mapping,
    strict_iso_timestamp,
    trimmed_text,
)

EONET_EVENTS_URL = "https://eonet.gsfc.nasa.gov/api/v3/events"
_EONET_EVENT_URL = "https://eonet.gsfc.nasa.gov/api/v3/events"
_EONET_RIGHTS_ID = "nasa-eonet-api"
_MAX_EVENTS = 500
_WILDFIRE_CATEGORY = "wildfires"


@dataclass(frozen=True, slots=True)
class _Observation:
    observed_at: datetime
    geometry: EventGeometry
    magnitude_value: float | int | None
    magnitude_unit: str | None


def _number(value: object) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not isfinite(float(value)):
        return None
    return value


def _category_ids(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError("categories are missing")
    identifiers: list[str] = []
    for item in value:
        category = require_mapping(item, "category")
        identifier = trimmed_text(category.get("id"))
        if identifier:
            identifiers.append(identifier.casefold())
    return tuple(identifiers)


def _coordinate(value: object, label: str) -> tuple[float, float]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise ValueError(f"{label} is missing")
    if len(value) < 2:
        raise ValueError(f"{label} is incomplete")
    longitude, latitude = value[0], value[1]
    if (
        isinstance(longitude, bool)
        or isinstance(latitude, bool)
        or not isinstance(longitude, (int, float))
        or not isinstance(latitude, (int, float))
        or not isfinite(float(longitude))
        or not isfinite(float(latitude))
        or not -180 <= float(longitude) <= 180
        or not -90 <= float(latitude) <= 90
    ):
        raise ValueError(f"{label} is outside WGS84")
    return float(latitude), float(longitude)


class NasaEonetWildfireAdapter(NasaEventCatalog):
    """Discover source-backed wildfires from NASA's curated EONET registry."""

    provider_name = "NASA EONET Wildfires"
    source_id = "nasa-eonet-wildfires"
    allowed_hosts = frozenset({"eonet.gsfc.nasa.gov"})

    _disaster = Disaster.WILDFIRE
    _duplicate_label = "record"

    def _parse_event(
        self,
        raw_event: object,
        *,
        now: datetime,
        start: datetime,
        end: datetime,
        index: int,
        country: Country | None,
        snapshot_id: str | None,
    ) -> tuple[
        WorldwideDisasterEvent | DisasterEvent | None, tuple[ProviderIssue, ...]
    ]:
        try:
            event = require_mapping(raw_event, "event")
            if _WILDFIRE_CATEGORY not in _category_ids(event.get("categories")):
                return None, ()
            raw_id = trimmed_text(event.get("id"))
            location = trimmed_text(event.get("title")) or trimmed_text(
                event.get("description")
            )
            if not raw_id or not location:
                raise ValueError("event identifier or title is missing")
            raw_geometry = event.get("geometry")
            if not isinstance(raw_geometry, list):
                raise ValueError("geometry list is missing")
        except (TypeError, ValueError) as error:
            return None, (_invalid_record(index, error),)

        lifecycle_issues: list[ProviderIssue] = []
        activity_status = IncidentActivityStatus.UNKNOWN
        closed = event.get("closed")
        if closed is not None:
            try:
                closed_at = strict_iso_timestamp(closed, "closed")
                if closed_at <= now.astimezone(UTC):
                    activity_status = IncidentActivityStatus.ENDED
            except ValueError as error:
                lifecycle_issues.append(
                    ProviderIssue(
                        self.provider_name,
                        f"{self.provider_name}: Event lifecycle metadata was invalid.",
                        reason_code="invalid_lifecycle",
                        detail=f"event[{index}]: {error}",
                    )
                )

        observations: list[_Observation] = []
        issues: list[ProviderIssue] = lifecycle_issues
        for geometry_index, raw_observation in enumerate(raw_geometry):
            try:
                observation = _parse_observation(raw_observation)
                observations.append(observation)
            except (TypeError, ValueError) as error:
                issues.append(
                    ProviderIssue(
                        self.provider_name,
                        f"{self.provider_name}: A malformed geometry observation "
                        "was skipped.",
                        reason_code="invalid_geometry",
                        detail=f"event[{index}].geometry[{geometry_index}]: {error}",
                    )
                )
        if not observations:
            return None, (
                _invalid_record(index, ValueError("no valid dated geometry")),
            )

        relevant_observations = tuple(
            observation
            for observation in observations
            if start <= observation.observed_at <= end
        )
        if not relevant_observations:
            return None, (
                _invalid_record(
                    index,
                    ValueError("no valid geometry in the bounded query window"),
                ),
            )

        selected = max(
            (
                observation
                for observation in relevant_observations
                if observation_matches_country(
                    observation.geometry, country, self._geography
                )
            ),
            key=lambda observation: observation.observed_at,
            default=None,
        )
        if country is not None and selected is None:
            return None, (
                *issues,
                ProviderIssue(
                    self.provider_name,
                    f"{self.provider_name}: An event outside "
                    f"{country.canonical_name} was excluded.",
                    reason_code="country_mismatch",
                    detail=f"event[{index}] geometry failed country validation",
                ),
            )
        selected = selected or max(
            relevant_observations, key=lambda observation: observation.observed_at
        )
        event_time = min(observation.observed_at for observation in observations)
        updated_at = max(observation.observed_at for observation in observations)
        canonical_url = f"{_EONET_EVENT_URL}/{quote(raw_id, safe='')}"
        source = SourceReference(
            source_id=self.source_id,
            publisher="NASA Earth Observatory Natural Event Tracker (EONET)",
            title=location,
            canonical_url=canonical_url,
            published_at=event_time,
            updated_at=updated_at,
            retrieved_at=now.astimezone(UTC),
            authority=SourceAuthority.SECONDARY,
            snapshot_id=snapshot_id,
        )
        selected_geometry = replace(selected.geometry, source=source)
        provider_ids = (f"eonet:{raw_id}",)
        lineage_ids = _source_lineage_ids(event.get("sources"))
        measurements = (
            (
                EventMeasurement(
                    MeasurementKind.MAGNITUDE,
                    selected.magnitude_value,
                    selected.magnitude_unit,
                    source=source,
                ),
            )
            if selected.magnitude_value is not None and selected.magnitude_unit
            else ()
        )
        if country is None:
            return (
                WorldwideDisasterEvent(
                    event_id=f"eonet:{raw_id}",
                    disaster=Disaster.WILDFIRE,
                    location=location,
                    event_time=event_time,
                    source=source,
                    geometry=selected_geometry,
                    measurements=measurements,
                    provider_ids=provider_ids,
                    lineage_ids=lineage_ids,
                    activity_status=activity_status,
                ),
                tuple(issues),
            )
        return (
            DisasterEvent(
                event_id=f"eonet:{raw_id}",
                disaster=Disaster.WILDFIRE,
                location=location,
                country=country,
                event_time=event_time,
                source=source,
                geometry=selected_geometry,
                measurements=measurements,
                provider_ids=provider_ids,
                lineage_ids=lineage_ids,
                geography_status=EventGeographyStatus.IN_COUNTRY,
                activity_status=activity_status,
            ),
            tuple(issues),
        )

    async def _find(
        self,
        query: DisasterQuery | WorldwideDisasterQuery,
        *,
        now: datetime,
        country: Country | None,
    ) -> ProviderBatch[WorldwideDisasterEvent | DisasterEvent]:
        try:
            start, end = catalog_time_window(query, now=now)
        except ValueError as error:
            return ProviderBatch(issues=(self._invalid_query(error),))
        params: dict[str, str | int] = {
            "category": _WILDFIRE_CATEGORY,
            "status": "all",
            "start": start.date().isoformat(),
            "end": end.date().isoformat(),
            "limit": min(_MAX_EVENTS, max(1, query.limit))
            if isinstance(query, WorldwideDisasterQuery)
            else _MAX_EVENTS,
        }
        if country is not None:
            area = country.geographic_area
            params["bbox"] = ",".join(
                str(value)
                for value in (
                    area.min_longitude,
                    area.max_latitude,
                    area.max_longitude,
                    area.min_latitude,
                )
            )
        capture = self._capture(
            parameters={key: str(value) for key, value in params.items()},
            rights_id=_EONET_RIGHTS_ID,
            retrieved_at=now.astimezone(UTC),
        )
        payload = await self._get_json(
            EONET_EVENTS_URL,
            params=params,
            capture=capture,
            accepted_content_types=frozenset({"application/rss+xml"}),
        )
        response = require_mapping(payload, "EONET response")
        raw_events = response.get("events")
        if not isinstance(raw_events, list):
            raise DisasterProviderResponseError(
                "The EONET response had no event list.", reason_code="invalid_schema"
            )
        records: list[WorldwideDisasterEvent | DisasterEvent] = []
        issues: list[ProviderIssue] = []
        snapshot_id = captured_snapshot_id(capture)
        result_limit = (
            min(_MAX_EVENTS, max(1, query.limit))
            if isinstance(query, WorldwideDisasterQuery)
            else _MAX_EVENTS
        )
        for index, raw_event in enumerate(raw_events[:result_limit]):
            record, event_issues = self._parse_event(
                raw_event,
                now=now,
                start=start,
                end=end,
                index=index,
                country=country,
                snapshot_id=snapshot_id,
            )
            if record is not None:
                records.append(record)
            issues.extend(event_issues)
        records, issues = self._finalize_records(records, issues)
        scan_reached_limit = (
            isinstance(query, WorldwideDisasterQuery)
            and len(raw_events) >= result_limit
        )
        return ProviderBatch(
            tuple(records),
            tuple(issues),
            scan_complete=not scan_reached_limit,
            records_seen=len(raw_events),
        )


def _parse_observation(raw_observation: object) -> _Observation:
    observation = require_mapping(raw_observation, "geometry observation")
    observed_at = strict_iso_timestamp(observation.get("date"), "geometry date")
    geometry_type = trimmed_text(observation.get("type"))
    raw_coordinates = observation.get("coordinates")
    if geometry_type == "Point":
        latitude, longitude = _coordinate(raw_coordinates, "point coordinates")
        geometry = point_event_geometry(
            latitude,
            longitude,
            SourceReference(
                source_id="nasa-eonet-wildfires",
                publisher="NASA Earth Observatory Natural Event Tracker (EONET)",
                title="EONET geometry",
                canonical_url=EONET_EVENTS_URL,
                published_at=observed_at,
                updated_at=observed_at,
                retrieved_at=observed_at,
            ),
        )
    elif geometry_type == "Polygon":
        if not isinstance(raw_coordinates, list) or len(raw_coordinates) != 1:
            raise ValueError("polygon must contain one representable outer ring")
        raw_ring = raw_coordinates[0]
        if not isinstance(raw_ring, list) or len(raw_ring) < 3:
            raise ValueError("polygon ring is incomplete")
        coordinates = tuple(
            _coordinate(item, "polygon coordinate") for item in raw_ring
        )
        geometry = EventGeometry(
            kind=EventGeometryKind.AREA,
            source=SourceReference(
                source_id="nasa-eonet-wildfires",
                publisher="NASA Earth Observatory Natural Event Tracker (EONET)",
                title="EONET geometry",
                canonical_url=EONET_EVENTS_URL,
                published_at=observed_at,
                updated_at=observed_at,
                retrieved_at=observed_at,
            ),
            coordinates=tuple(
                EventCoordinate(latitude, longitude)
                for latitude, longitude in coordinates
            ),
        )
    else:
        raise ValueError("geometry type is unsupported")
    value = _number(observation.get("magnitudeValue"))
    unit = trimmed_text(observation.get("magnitudeUnit")) or None
    return _Observation(observed_at, geometry, value, unit)


def _source_lineage_ids(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    identifiers: list[str] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        raw_url = trimmed_text(item.get("url"))
        parsed = urlparse(raw_url)
        if parsed.scheme != "https" or parsed.hostname not in {
            "gdacs.org",
            "www.gdacs.org",
        }:
            continue
        parameters = parse_qs(parsed.query)
        event_type = trimmed_text(parameters.get("eventtype", [""])[0]).casefold()
        event_id = trimmed_text(parameters.get("eventid", [""])[0])
        if (
            event_type in {"eq", "fl", "tc", "vo", "wf"}
            and event_id
            and event_id.isdigit()
        ):
            identifier = f"gdacs:{event_type}:{event_id}"
            if identifier not in identifiers:
                identifiers.append(identifier)
    return tuple(sorted(identifiers))


def _invalid_record(index: int, error: Exception) -> ProviderIssue:
    return ProviderIssue(
        NasaEonetWildfireAdapter.provider_name,
        f"{NasaEonetWildfireAdapter.provider_name}: A malformed event record "
        "was skipped.",
        reason_code="invalid_record",
        detail=f"event[{index}]: {error}",
    )
