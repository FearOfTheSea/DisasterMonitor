"""Serialization from application/domain results to HTTP response models."""

from pydantic import BaseModel

from disaster_monitor.domain.disaster import (
    CycloneMapLayer,
    EventGeometry,
    EventMeasurement,
    SourceReference,
)
from disaster_monitor.presentation.http.schemas import (
    CycloneMapLayerResponse,
    EventGeometryResponse,
    EventMeasurementResponse,
    SourceResponse,
)


def project_response[Model: BaseModel](
    model: type[Model], source: object, /, **overrides: object
) -> Model:
    """Copy declared response fields and apply the caller's explicit projections."""
    fields = {
        name: overrides[name] if name in overrides else getattr(source, name)
        for name in model.model_fields
    }
    return model.model_validate(fields, from_attributes=True)


def event_measurement_response(
    measurement: EventMeasurement,
) -> EventMeasurementResponse:
    return EventMeasurementResponse(
        kind=measurement.kind,
        value=measurement.value,
        unit=measurement.unit,
        source_id=measurement.source.source_id,
    )


def _event_geometry_response(
    geometry: EventGeometry | None,
) -> EventGeometryResponse | None:
    if geometry is None:
        return None
    return project_response(
        EventGeometryResponse,
        geometry,
        source_id=geometry.source.source_id,
    )


def _cyclone_map_layer_response(layer: CycloneMapLayer) -> CycloneMapLayerResponse:
    return project_response(
        CycloneMapLayerResponse,
        layer,
        source=_source_response(layer.source),
    )


def _source_response(source: SourceReference) -> SourceResponse:
    # Retrieval alone establishes neither a publisher date nor source age.
    clock = source.updated_at or source.known_publication
    return project_response(
        SourceResponse,
        source,
        published_at=source.known_publication,
        source_age_seconds=max(0.0, (source.retrieved_at - clock).total_seconds())
        if clock
        else None,
    )
