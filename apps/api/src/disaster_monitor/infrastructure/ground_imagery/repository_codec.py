"""JSON-safe codec for the durable ground-imagery request boundary."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from disaster_monitor.application.ground_imagery.models import (
    AgeClass,
    GroundImageryRequest,
    GroundImageryRequestState,
    GroundImagerySelection,
    ImageryArtifactReference,
    SelectionReason,
    SelectionResult,
    SensorSelection,
    TemporalPlan,
)
from disaster_monitor.domain.disaster import Disaster
from disaster_monitor.domain.imagery.observations import (
    Observation,
    Sensor,
    TemporalRole,
)
from disaster_monitor.infrastructure.ground_imagery import (
    repository_codec_records as records,
)
from disaster_monitor.infrastructure.ground_imagery import (
    repository_codec_values as values,
)


def request_to_document(request: GroundImageryRequest) -> dict[str, Any]:
    """Encode a request without provider credentials or signed URLs."""
    return {
        "request_id": request.request_id,
        "request_version": request.request_version,
        "incident_id": request.incident_id,
        "disaster": request.disaster.value,
        "reference_time": request.reference_time.isoformat(),
        "requested_sensors": [sensor.value for sensor in request.requested_sensors],
        "region_resolution": records.REGION_RESOLUTION.encode(
            request.region_resolution
        ),
        "temporal_plan": _temporal_plan_document(request.temporal_plan),
        "candidates": [records.OBSERVATION.encode(item) for item in request.candidates],
        "search_status": [
            records.SEARCH_STATUS.encode(item) for item in request.search_status
        ],
        "selection": _selection_document(request.selection),
        "state": request.state.value,
        "reason_codes": list(request.reason_codes),
        "created_at": request.created_at.isoformat(),
        "updated_at": request.updated_at.isoformat(),
        "owner_scope": request.owner_scope,
        "watch_enabled": request.watch_enabled,
        "watch_interval_seconds": request.watch_interval_seconds,
        "next_check_at": values.optional_timestamp_document(request.next_check_at),
        "artifacts": [_artifact_document(item) for item in request.artifacts],
        "preparation_failures": [
            records.PREPARATION_FAILURE.encode(item)
            for item in request.preparation_failures
        ],
        "preparation_failure_scope_unknown": request.preparation_failure_scope_unknown,
    }


def request_from_document(raw: object) -> GroundImageryRequest:
    """Validate and decode a retained request document.

    A corrupt or partially migrated document raises ``ValueError``. The repository
    can report a durable metadata failure.
    """
    document = values.mapping_value(raw)
    region_resolution = records.REGION_RESOLUTION.decode(
        values.mapping(document, "region_resolution")
    )
    temporal_plan = _temporal_plan_from_document(
        values.mapping(document, "temporal_plan")
    )
    candidates = tuple(
        records.read_observation(item)
        for item in values.list_value(document, "candidates")
    )
    by_id = {item.observation_id: item for item in candidates}
    selection = _selection_from_document(
        document.get("selection"), temporal_plan, by_id
    )
    return GroundImageryRequest(
        request_id=values.string(document, "request_id"),
        request_version=values.integer(document, "request_version"),
        incident_id=values.string(document, "incident_id"),
        disaster=Disaster(values.string(document, "disaster")),
        reference_time=values.datetime_value(document, "reference_time"),
        requested_sensors=tuple(
            Sensor(value) for value in values.list_value(document, "requested_sensors")
        ),
        region_resolution=region_resolution,
        temporal_plan=temporal_plan,
        candidates=candidates,
        search_status=tuple(
            records.SEARCH_STATUS.decode(values.mapping_value(item))
            for item in values.list_value(document, "search_status")
        ),
        selection=selection,
        state=GroundImageryRequestState(values.string(document, "state")),
        reason_codes=values.text_list(document, "reason_codes"),
        created_at=values.datetime_value(document, "created_at"),
        updated_at=values.datetime_value(document, "updated_at"),
        owner_scope=values.string(document, "owner_scope"),
        watch_enabled=values.boolean(document, "watch_enabled"),
        watch_interval_seconds=values.optional_integer(
            document, "watch_interval_seconds"
        ),
        next_check_at=values.optional_datetime(document, "next_check_at"),
        artifacts=tuple(
            _artifact_from_document(item)
            for item in (
                values.list_value(document, "artifacts")
                if "artifacts" in document
                else []
            )
        ),
        preparation_failures=tuple(
            records.PREPARATION_FAILURE.decode(values.mapping_value(item))
            for item in (
                values.list_value(document, "preparation_failures")
                if "preparation_failures" in document
                else []
            )
        ),
        preparation_failure_scope_unknown=(
            values.boolean(document, "preparation_failure_scope_unknown")
            if "preparation_failure_scope_unknown" in document
            else "artifact_preparation_failed" in document.get("reason_codes", [])
        ),
    )


def _artifact_document(artifact: ImageryArtifactReference) -> dict[str, Any]:
    document = records.ARTIFACT.encode(artifact)
    document["observation"] = (
        None
        if artifact.observation is None
        else records.OBSERVATION.encode(artifact.observation)
    )
    return document


def _artifact_from_document(document: object) -> ImageryArtifactReference:
    value = values.mapping_value(document)
    artifact = records.ARTIFACT.decode(value)
    observation = value.get("observation")
    return (
        artifact
        if observation is None
        else replace(artifact, observation=records.read_observation(observation))
    )


def _temporal_plan_document(plan: TemporalPlan) -> dict[str, Any]:
    return {
        "reference_time": plan.reference_time.isoformat(),
        "impact_end": values.optional_timestamp_document(plan.impact_end),
        "policy_version": plan.policy_version,
        "recovery_anchor": values.optional_timestamp_document(plan.recovery_anchor),
        "onset": None if plan.onset is None else records.ONSET.encode(plan.onset),
        "windows": [records.ROLE_WINDOW.encode(item) for item in plan.windows],
    }


def _temporal_plan_from_document(document: Mapping[str, Any]) -> TemporalPlan:
    onset_document = document.get("onset")
    onset = (
        None
        if onset_document is None
        else records.ONSET.decode(values.mapping_value(onset_document))
    )
    return TemporalPlan(
        reference_time=values.datetime_value(document, "reference_time"),
        onset=onset,
        impact_end=values.optional_datetime(document, "impact_end"),
        policy_version=values.string(document, "policy_version"),
        windows=tuple(
            records.ROLE_WINDOW.decode(item)
            for item in values.list_value(document, "windows")
        ),
        recovery_anchor=values.optional_datetime(document, "recovery_anchor"),
    )


def _selection_document(selection: SelectionResult | None) -> dict[str, Any] | None:
    if selection is None:
        return None
    return {
        "sensors": [
            {
                "sensor": item.sensor.value,
                "selections": [
                    {
                        "role": outcome.role.value,
                        "observation_id": (
                            None
                            if outcome.observation is None
                            else outcome.observation.observation_id
                        ),
                        "reason": outcome.reason.value,
                        "explanation": outcome.explanation,
                        "age_class": (
                            None
                            if outcome.age_class is None
                            else outcome.age_class.value
                        ),
                        "alternative_observation_ids": [
                            item.observation_id for item in outcome.alternatives
                        ],
                    }
                    for outcome in item.selections
                ],
            }
            for item in selection.sensors
        ]
    }


def _selection_from_document(
    document: object,
    plan: TemporalPlan,
    candidates: Mapping[str, Observation],
) -> SelectionResult | None:
    if document is None:
        return None
    value = values.mapping_value(document)
    sensors: list[SensorSelection] = []
    for sensor_document in values.list_value(value, "sensors"):
        sensor_value = values.mapping_value(sensor_document)
        sensor = Sensor(values.string(sensor_value, "sensor"))
        selections: list[GroundImagerySelection] = []
        for outcome_document in values.list_value(sensor_value, "selections"):
            outcome = values.mapping_value(outcome_document)
            observation_id = outcome.get("observation_id")
            selected = None
            if observation_id is not None:
                selected = candidates.get(
                    values.string_value(observation_id, "observation_id")
                )
                if selected is None:
                    raise ValueError(
                        "A durable imagery selection references no candidate."
                    )
            alternatives_list: list[Observation] = []
            for item in values.list_value(outcome, "alternative_observation_ids"):
                alternative_id = values.string_value(
                    item, "alternative_observation_ids"
                )
                alternative = candidates.get(alternative_id)
                if alternative is None:
                    raise ValueError(
                        "A durable imagery selection alternative references "
                        "no candidate."
                    )
                alternatives_list.append(alternative)
            alternatives = tuple(alternatives_list)
            selections.append(
                GroundImagerySelection(
                    role=TemporalRole(values.string(outcome, "role")),
                    observation=selected,
                    reason=SelectionReason(values.string(outcome, "reason")),
                    explanation=values.string(outcome, "explanation"),
                    age_class=(
                        None
                        if outcome.get("age_class") is None
                        else AgeClass(values.string(outcome, "age_class"))
                    ),
                    alternatives=alternatives,
                )
            )
        sensors.append(SensorSelection(sensor=sensor, selections=tuple(selections)))
    return SelectionResult(plan=plan, sensors=tuple(sensors))
