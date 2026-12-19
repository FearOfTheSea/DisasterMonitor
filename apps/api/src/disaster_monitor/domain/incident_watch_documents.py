"""Canonical incident-watch fingerprints and persistence documents."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from disaster_monitor.domain.disaster_types import Disaster, ProviderTier
from disaster_monitor.domain.events import (
    EventCoordinate,
    EventGeometry,
    EventGeometryKind,
    EventMeasurement,
    MeasurementKind,
)
from disaster_monitor.domain.evidence_types import SourceAuthority, SourceReference

if TYPE_CHECKING:
    from disaster_monitor.domain.incident_watch import WatchIncident


def canonical_hash(value: object) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def incident_evidence_document(
    primary: SourceReference,
    evidence: tuple[SourceReference, ...],
    geometry: EventGeometry | None,
    measurements: tuple[EventMeasurement, ...],
) -> dict[str, object]:
    """Bind each observation to its exact source, even within one provider."""
    sources = list(evidence)
    for observation in (geometry, *measurements):
        if (
            observation
            and observation.source != primary
            and observation.source not in sources
        ):
            sources.append(observation.source)
    defaults = {source.source_id: source for source in (*sources, primary)}

    def bind(document: dict[str, object], source: SourceReference) -> None:
        if defaults[source.source_id] != source:
            document["source_index"] = sources.index(source)

    shape = geometry_document(geometry)
    if shape is not None and geometry is not None:
        bind(shape, geometry.source)
    readings = []
    for measurement in measurements:
        reading = measurement_document(measurement)
        bind(reading, measurement.source)
        readings.append(reading)
    return {
        "geometry": shape,
        "measurements": readings,
        "source": source_document(primary),
        "evidence_sources": [source_document(entry) for entry in sources],
    }


def incident_evidence_from_document(
    item: dict[str, Any],
) -> tuple[
    SourceReference,
    tuple[SourceReference, ...],
    EventGeometry | None,
    tuple[EventMeasurement, ...],
]:
    primary = source_from_document(item["source"])
    sources = item.get("evidence_sources", [])
    readings = item.get("measurements", [])
    if not isinstance(sources, list) or not isinstance(readings, list):
        raise ValueError("Incident sources and measurements must be lists.")
    evidence = tuple(source_from_document(entry) for entry in sources)
    # Older documents only have a provider ID. Prefer the primary source
    # when a provider supplied more than one reference.
    by_id = {source.source_id: source for source in (*evidence, primary)}

    def references(document: object) -> dict[str, SourceReference]:
        if document is None:
            return by_id
        reference = _mapping(document)
        if "source_index" not in reference:
            return by_id
        index = reference["source_index"]
        if type(index) is not int or not 0 <= index < len(evidence):
            raise ValueError("Invalid incident evidence index.")
        source = evidence[index]
        return {source.source_id: source}

    shape = item.get("geometry")
    return (
        primary,
        evidence,
        geometry_from_document(shape, references(shape)),
        tuple(
            measurement_from_document(entry, references(entry)) for entry in readings
        ),
    )


def watch_incident_document(value: WatchIncident) -> dict[str, object]:
    return {
        "physical_event_id": value.physical_event_id,
        "event_id": value.event_id,
        "disaster": value.disaster.value,
        "location": value.location,
        "event_time": value.event_time.isoformat(),
        **incident_evidence_document(
            value.source, value.evidence_sources, value.geometry, value.measurements
        ),
        "provider_ids": list(value.provider_ids),
        "provider_tier": value.provider_tier.value,
        "source_authority": value.source_authority.value,
    }


def document_identifier(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Incident identifiers must be non-empty strings.")
    return value


def document_identifiers(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError("Incident identifiers must be a list.")
    return tuple(document_identifier(entry) for entry in value)


def watch_incident_from_document(value: object) -> WatchIncident:
    from disaster_monitor.domain.incident_watch import WatchIncident

    item = _mapping(value)
    source_value, evidence_sources, geometry, measurements = (
        incident_evidence_from_document(item)
    )
    return WatchIncident.from_source_evidence(
        physical_event_id=document_identifier(item["physical_event_id"]),
        event_id=document_identifier(item["event_id"]),
        disaster=Disaster(str(item["disaster"])),
        location=str(item["location"]),
        event_time=document_time(item["event_time"]),
        geometry=geometry,
        measurements=measurements,
        provider_ids=document_identifiers(item.get("provider_ids", [])),
        provider_tier=ProviderTier(str(item["provider_tier"])),
        source_authority=SourceAuthority(str(item["source_authority"])),
        source=source_value,
        evidence_sources=evidence_sources,
    )


def source_document(value: SourceReference) -> dict[str, object]:
    document: dict[str, object] = {
        "source_id": value.source_id,
        "publisher": value.publisher,
        "title": value.title,
        "canonical_url": value.canonical_url,
        "published_at": _optional_datetime(value.published_at),
        "updated_at": _optional_datetime(value.updated_at),
        "retrieved_at": value.retrieved_at.isoformat(),
        "authority": value.authority.value,
        "snapshot_id": value.snapshot_id,
    }
    # Exact precision was implicit in earlier watch fingerprints.
    if value.publication_precision != "exact":
        document["publication_precision"] = value.publication_precision
    return document


def source_evidence_document(value: SourceReference) -> dict[str, object]:
    document = source_document(value)
    document.pop("retrieved_at")
    return document


def source_from_document(value: object) -> SourceReference:
    item = _mapping(value)
    precision = item.get("publication_precision", "exact")
    if precision not in ("exact", "day", "unknown"):
        raise ValueError("Invalid publication precision.")
    return SourceReference(
        publication_precision=precision,
        source_id=document_identifier(item["source_id"]),
        publisher=str(item["publisher"]),
        title=str(item["title"]),
        canonical_url=str(item["canonical_url"]),
        published_at=_parse_optional_datetime(item.get("published_at")),
        updated_at=_parse_optional_datetime(item.get("updated_at")),
        retrieved_at=document_time(item["retrieved_at"]),
        authority=SourceAuthority(str(item["authority"])),
        snapshot_id=(str(item["snapshot_id"]) if item.get("snapshot_id") else None),
    )


def geometry_document(value: EventGeometry | None) -> dict[str, object] | None:
    if value is None:
        return None
    return {
        "kind": value.kind.value,
        "coordinates": [
            {"latitude": item.latitude, "longitude": item.longitude}
            for item in value.coordinates
        ],
        "description": value.description,
        "source_id": value.source.source_id,
        "estimated": value.estimated,
    }


def geometry_from_document(
    value: object, sources_by_id: dict[str, SourceReference]
) -> EventGeometry | None:
    if value is None:
        return None
    item = _mapping(value)
    source = _document_source(item, sources_by_id)
    coordinates = item.get("coordinates", [])
    if not isinstance(coordinates, list):
        raise ValueError("Incident geometry coordinates must be a list.")
    return EventGeometry(
        kind=EventGeometryKind(str(item["kind"])),
        source=source,
        coordinates=tuple(
            EventCoordinate(
                _mapping(entry)["latitude"],
                _mapping(entry)["longitude"],
            )
            for entry in coordinates
        ),
        description=(str(item["description"]) if item.get("description") else None),
        estimated=item.get("estimated", False),
    )


def measurement_document(value: EventMeasurement) -> dict[str, object]:
    return {
        "kind": value.kind.value,
        "value": value.value,
        "unit": value.unit,
        "source_id": value.source.source_id,
    }


def measurement_from_document(
    value: object, sources_by_id: dict[str, SourceReference]
) -> EventMeasurement:
    item = _mapping(value)
    source = _document_source(item, sources_by_id)
    return EventMeasurement(
        MeasurementKind(str(item["kind"])),
        cast(float | str, item["value"]),
        str(item["unit"]) if item.get("unit") is not None else None,
        source=source,
    )


def _document_source(
    item: dict[str, Any], sources_by_id: dict[str, SourceReference]
) -> SourceReference:
    source_id = document_identifier(item["source_id"])
    try:
        return sources_by_id[source_id]
    except KeyError as error:
        raise ValueError(
            f"Watch incident references unknown evidence source {source_id!r}."
        ) from error


def _stable_physical_event_id(disaster: Disaster, source_id: str, event_id: str) -> str:
    material = f"{disaster.value}|{source_id.casefold()}|{event_id.casefold()}"
    return "watch-event:" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:24]


def _source_order_key(value: SourceReference) -> tuple[str, ...]:
    return (
        value.source_id,
        value.canonical_url,
        _optional_datetime(value.updated_at) or "",
        value.snapshot_id or "",
        _optional_datetime(value.published_at) or "",
        value.publication_precision,
        value.publisher,
        value.title,
        value.authority.value,
        value.retrieved_at.isoformat(),
    )


def _measurement_order_key(
    value: EventMeasurement,
) -> tuple[str, ...]:
    return (
        value.kind.value,
        str(value.value),
        value.unit or "",
        *_source_order_key(value.source),
    )


def _optional_datetime(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _parse_optional_datetime(value: object) -> datetime | None:
    return document_time(value) if value is not None else None


def document_time(value: object) -> datetime:
    parsed = datetime.fromisoformat(str(value))
    _require_aware(parsed, "Incident timestamps must be timezone-aware.")
    return parsed


def _mapping(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Watch incident document must be an object.")
    return cast(dict[str, Any], value)


def _require_aware(value: datetime, message: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(message)


def _valid_prefixed_sha256(value: str) -> bool:
    prefix, separator, digest = value.partition(":")
    if prefix != "sha256" or separator != ":" or len(digest) != 64:
        return False
    try:
        int(digest, 16)
    except ValueError:
        return False
    return True
