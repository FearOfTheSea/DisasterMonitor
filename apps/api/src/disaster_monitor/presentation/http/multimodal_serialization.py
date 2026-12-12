"""Translate domain multimodal artifacts into stable HTTP DTOs."""

from typing import Literal

from disaster_monitor.domain.multimodal import (
    AnalyticalMapFeature,
    AnalyticalMapLayer,
    CommonOperationalPicture,
    GeoLineString,
    GeoPoint,
    GeoPolygon,
    MapFeatureAuthority,
    MapGeometry,
    MultimodalEvidenceState,
    SourceMapFeature,
    SourceMapLayer,
)
from disaster_monitor.presentation.http.common_response_serialization import (
    project_response,
)
from disaster_monitor.presentation.http.multimodal_schemas import (
    AnalyticalMapFeatureResponse,
    AnalyticalMapLayerResponse,
    CommonOperationalPictureResponse,
    GeometryResponse,
    LineStringGeometryResponse,
    MultimodalAssetResponse,
    MultimodalStateResponse,
    PointGeometryResponse,
    PolygonGeometryResponse,
    SourceMapFeatureResponse,
    SourceMapLayerResponse,
    VisualObservationResponse,
)


def multimodal_state_response(
    state: MultimodalEvidenceState | None,
) -> MultimodalStateResponse | None:
    if state is None:
        return None
    return project_response(
        MultimodalStateResponse,
        state,
        assets=[
            project_response(
                MultimodalAssetResponse,
                asset,
                footprint=(
                    None
                    if asset.footprint is None
                    else _polygon_geometry(asset.footprint)
                ),
            )
            for asset in state.assets
        ],
        observations=[
            project_response(
                VisualObservationResponse,
                item,
                modality="image",
                truth_status="analytical",
            )
            for item in state.observations
        ],
    )


def cop_response(
    cop: CommonOperationalPicture | None,
) -> CommonOperationalPictureResponse | None:
    if cop is None:
        return None
    layers = [
        _source_layer(layer)
        if isinstance(layer, SourceMapLayer)
        else _analytical_layer(layer)
        for layer in cop.layers
    ]
    return project_response(
        CommonOperationalPictureResponse,
        cop,
        layers=layers,
    )


def _source_layer(layer: SourceMapLayer) -> SourceMapLayerResponse:
    return project_response(
        SourceMapLayerResponse,
        layer,
        layer_type="source",
        features=[_source_feature(feature) for feature in layer.features],
    )


def _analytical_layer(layer: AnalyticalMapLayer) -> AnalyticalMapLayerResponse:
    return project_response(
        AnalyticalMapLayerResponse,
        layer,
        layer_type="analytical",
        features=[_analytical_feature(feature) for feature in layer.features],
    )


def _source_feature(feature: SourceMapFeature) -> SourceMapFeatureResponse:
    authority: Literal["official_source", "source_supplied"] = (
        "official_source"
        if feature.authority == MapFeatureAuthority.OFFICIAL_SOURCE
        else "source_supplied"
    )
    return project_response(
        SourceMapFeatureResponse,
        feature,
        feature_type="source",
        geometry=_geometry(feature.geometry),
        authority=authority,
        source_authority=feature.source_authority.value,
    )


def _analytical_feature(
    feature: AnalyticalMapFeature,
) -> AnalyticalMapFeatureResponse:
    return project_response(
        AnalyticalMapFeatureResponse,
        feature,
        feature_type="analytical",
        geometry=_geometry(feature.geometry),
        authority="analytical_generated",
    )


def _geometry(geometry: MapGeometry) -> GeometryResponse:
    if isinstance(geometry, GeoPoint):
        return PointGeometryResponse(
            type="Point",
            coordinates=(geometry.longitude, geometry.latitude),
            crs="EPSG:4326",
        )
    if isinstance(geometry, GeoLineString):
        return LineStringGeometryResponse(
            type="LineString",
            coordinates=[(item.longitude, item.latitude) for item in geometry.points],
            crs="EPSG:4326",
        )
    if isinstance(geometry, GeoPolygon):
        return _polygon_geometry(geometry)
    raise TypeError("Unsupported COP geometry type.")


def _polygon_geometry(geometry: GeoPolygon) -> PolygonGeometryResponse:
    return PolygonGeometryResponse(
        type="Polygon",
        coordinates=[
            [(item.longitude, item.latitude) for item in ring]
            for ring in geometry.rings
        ],
        crs="EPSG:4326",
    )
