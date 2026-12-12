"""Serialize ground imagery application records without leaking provider secrets."""

from __future__ import annotations

from typing import Any

from disaster_monitor.application.ground_imagery.identifiers import selection_id
from disaster_monitor.application.ground_imagery.models import (
    GroundImageryRequest,
    GroundImagerySelection,
    ImageryArtifactReference,
    SelectionReason,
)
from disaster_monitor.application.ports.ground_imagery.jobs import GroundImageryJob
from disaster_monitor.domain.imagery.observations import Observation, Sensor
from disaster_monitor.domain.imagery.regions import ImageryRegionVersion, RegionEvidence
from disaster_monitor.presentation.http.common_response_serialization import (
    project_response,
)
from disaster_monitor.presentation.http.ground_imagery_schemas import (
    GroundImageryArtifactResponse,
    GroundImageryObservationPageResponse,
    GroundImageryObservationResponse,
    GroundImageryQualityResponse,
    GroundImageryRegionResolutionResponse,
    GroundImageryRegionResponse,
    GroundImageryRequestResponse,
    GroundImagerySelectionResponse,
    GroundImagerySensorStatusResponse,
    GroundImageryTemporalPlanResponse,
)


def ground_imagery_request_response(
    request: GroundImageryRequest,
    jobs: tuple[GroundImageryJob, ...] = (),
) -> GroundImageryRequestResponse:
    region_resolution = request.region_resolution
    region = region_resolution.region
    plan = request.temporal_plan
    onset = plan.onset
    selections = {}
    if request.selection is not None:
        for sensor in request.requested_sensors:
            selections[sensor] = [
                _selection_response(request, sensor, outcome)
                for outcome in request.selection.for_sensor(sensor).selections
            ]
    return project_response(
        GroundImageryRequestResponse,
        request,
        region=GroundImageryRegionResolutionResponse(
            state=region_resolution.state.value,
            region=None if region is None else _region_response(region),
            alternatives=[
                _evidence_document(item) for item in region_resolution.alternatives
            ],
            warnings=list(region_resolution.warnings),
            reason_code=region_resolution.reason_code,
        ),
        temporal_plan=project_response(
            GroundImageryTemporalPlanResponse,
            plan,
            impact_start_earliest=onset.earliest if onset else None,
            impact_start_latest=onset.latest if onset else None,
            onset_precision=onset.precision if onset else None,
            onset_source_id=onset.source_id if onset else None,
        ),
        sensors=[
            project_response(
                GroundImagerySensorStatusResponse,
                status,
                selections=selections.get(status.sensor, []),
            )
            for status in request.search_status
        ],
        artifacts=[_artifact_response(item) for item in request.artifacts],
        jobs=jobs,
    )


def observation_response(observation: Observation) -> GroundImageryObservationResponse:
    quality = observation.quality
    return project_response(
        GroundImageryObservationResponse,
        observation,
        product_id=observation.identity.product_id,
        acquisition_id=observation.identity.acquisition_id,
        revision=observation.identity.revision,
        platform=observation.identity.platform,
        captured_start=observation.capture.start,
        captured_end=observation.capture.end,
        footprint=observation.footprint.as_geojson(),
        source_url=observation.identity.source_url,
        quality=(
            None
            if quality is None
            else project_response(
                GroundImageryQualityResponse,
                quality,
                component_usable_fractions=dict(quality.component_usable_fractions),
            )
        ),
    )


def observation_page_response(
    observations: tuple[Observation, ...], next_cursor: str | None, total: int
) -> GroundImageryObservationPageResponse:
    return GroundImageryObservationPageResponse(
        observations=[observation_response(item) for item in observations],
        next_cursor=next_cursor,
        total=total,
    )


def _selection_response(
    request: GroundImageryRequest,
    sensor: Sensor,
    outcome: GroundImagerySelection,
) -> GroundImagerySelectionResponse:
    observation = outcome.observation
    return GroundImagerySelectionResponse(
        selection_id=(
            selection_id(request.request_id, sensor, outcome.role, observation)
            if observation is not None
            else f"selection:{request.request_id}:{sensor.value}:{outcome.role.value}"
        ),
        sensor=sensor,
        role=outcome.role.value,
        label="User-selected capture"
        if outcome.reason is SelectionReason.OPERATOR_SELECTED
        else request.temporal_plan.label_for(outcome.role),
        observation=None if observation is None else observation_response(observation),
        reason=outcome.reason.value,
        explanation=outcome.explanation,
        age_class=outcome.age_class.value if outcome.age_class is not None else None,
        alternative_observation_ids=[
            item.observation_id for item in outcome.alternatives
        ],
    )


def _region_response(region: ImageryRegionVersion) -> GroundImageryRegionResponse:
    return GroundImageryRegionResponse(
        region_id=region.region_id,
        version=region.version,
        geometry_hash=region.geometry_hash,
        association=region.association.value,
        core=region.core.as_geojson(),
        inspection=region.inspection.as_geojson(),
        source_footprints=[
            _evidence_document(item) for item in region.source_footprints
        ],
    )


def _evidence_document(item: RegionEvidence) -> dict[str, Any]:
    return {
        "evidence_id": item.evidence_id,
        "source_id": item.source.source_id,
        "source_kind": item.source.source_kind.value,
        "semantic_role": item.semantic_role,
        "association": item.association.value,
        "place_name": item.place_name,
        "country_code": item.country_code,
    }


def _artifact_response(
    artifact: ImageryArtifactReference,
) -> GroundImageryArtifactResponse:
    return project_response(
        GroundImageryArtifactResponse,
        artifact,
        observation=(
            None
            if artifact.observation is None
            else observation_response(artifact.observation)
        ),
    )
