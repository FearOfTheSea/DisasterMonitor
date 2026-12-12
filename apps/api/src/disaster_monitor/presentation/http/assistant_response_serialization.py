"""Serialization from application/domain results to HTTP response models."""

from fastapi import Request

from disaster_monitor.application.agent.investigation_cases import (
    InvestigationCaseArtifact,
)
from disaster_monitor.application.agent.operator_actions import (
    IncidentWatchOperatorAction,
    OperatorAction,
    OperatorActionType,
)
from disaster_monitor.application.disaster import SelectedEventSummary
from disaster_monitor.application.dto import AssistantAnswer
from disaster_monitor.application.media import DisasterMediaGallery
from disaster_monitor.domain.decision import DecisionSupportArtifact
from disaster_monitor.domain.models import MapNavigationAction
from disaster_monitor.presentation.http.common_response_serialization import (
    _cyclone_map_layer_response,
    _event_geometry_response,
    _source_response,
    event_measurement_response,
    project_response,
)
from disaster_monitor.presentation.http.evidence_serialization import (
    evidence_claim_response,
    evidence_timeline_response,
)
from disaster_monitor.presentation.http.multimodal_serialization import (
    cop_response,
    multimodal_state_response,
)
from disaster_monitor.presentation.http.schemas import (
    AssistantOperatorActionResponse,
    AssistantResponse,
    CreateIncidentWatchOperatorActionResponse,
    DecisionSupportResponse,
    DisasterMediaGalleryResponse,
    DisasterMediaItemResponse,
    InvestigationCaseResponse,
    InvestigationResponse,
    InvestigationTargetResponse,
    MapNavigationActionResponse,
    OpenPanelOperatorActionResponse,
    SelectedEventResponse,
    SetTimeWindowOperatorActionResponse,
    ShowLayerOperatorActionResponse,
)


def _assistant_response(
    result: AssistantAnswer, http_request: Request
) -> AssistantResponse:
    investigation = (
        None
        if result.investigation is None
        else InvestigationResponse.model_validate(
            result.investigation, from_attributes=True
        )
    )
    if result.response_type == "assistant":
        map_action = _map_action_response(result.map_action)
        if map_action is not None:
            return AssistantResponse(
                message=result.message,
                conversation_id=result.conversation_id,
                model=result.model,
                map_action=map_action,
                operator_actions=_operator_actions_response(result.operator_actions),
            )
        return AssistantResponse(
            message=result.message,
            conversation_id=result.conversation_id,
            model=result.model,
            operator_actions=_operator_actions_response(result.operator_actions),
        )
    return project_response(
        AssistantResponse,
        result,
        map_action=_map_action_response(result.map_action),
        operator_actions=_operator_actions_response(result.operator_actions),
        selected_event=_selected_event_response(result.selected_event),
        sources=[_source_response(source) for source in result.sources],
        investigation=investigation,
        decision_support=_decision_support_response(result.decision_support),
        multimodal=multimodal_state_response(result.multimodal_state),
        common_operational_picture=cop_response(result.common_operational_picture),
        media_gallery=_media_gallery_response(result.media_gallery, http_request),
        investigation_case=_investigation_case_response(result.investigation_case),
        claims=[evidence_claim_response(item) for item in result.claims],
        timeline=[evidence_timeline_response(item) for item in result.timeline],
    )


def _investigation_case_response(
    case: InvestigationCaseArtifact | None,
) -> InvestigationCaseResponse | None:
    if case is None:
        return None
    return project_response(
        InvestigationCaseResponse,
        case,
        targets=[
            project_response(
                InvestigationTargetResponse,
                branch,
                target_id=branch.target.target_id,
                disaster=branch.target.disaster,
                country_code=branch.target.country.alpha3_code,
                country_name=branch.target.country.canonical_name,
                selected_event=_selected_event_response(branch.selected_event),
                sources=[_source_response(source) for source in branch.sources],
            )
            for branch in case.targets
        ],
    )


def _selected_event_response(
    selected_event: SelectedEventSummary | None,
) -> SelectedEventResponse | None:
    if selected_event is None:
        return None
    return project_response(
        SelectedEventResponse,
        selected_event,
        geometry=_event_geometry_response(selected_event.geometry),
        measurements=[
            event_measurement_response(item) for item in selected_event.measurements
        ],
        supplemental_geometry=[
            _cyclone_map_layer_response(layer)
            for layer in selected_event.supplemental_geometry
        ],
        source=_source_response(selected_event.source),
        location_source=(
            _source_response(selected_event.location_source)
            if selected_event.location_source is not None
            else None
        ),
    )


def _media_gallery_response(
    value: DisasterMediaGallery | None, request: Request
) -> DisasterMediaGalleryResponse | None:
    if value is None:
        return None
    return project_response(
        DisasterMediaGalleryResponse,
        value,
        items=[
            project_response(
                DisasterMediaItemResponse,
                item,
                image_url=str(
                    request.url_for("event_media_asset", media_id=item.media_id)
                ),
            )
            for item in value.items
        ],
    )


def _map_action_response(
    action: MapNavigationAction | None,
) -> MapNavigationActionResponse | None:
    if action is None:
        return None
    return MapNavigationActionResponse(
        type="fit_bounds",
        bounds=action.bounds,
        label=action.label,
        max_zoom=action.max_zoom,
    )


def _operator_actions_response(
    actions: tuple[OperatorAction, ...],
) -> list[AssistantOperatorActionResponse]:
    return [_operator_action_response(action) for action in actions]


def _operator_action_response(
    action: OperatorAction,
) -> AssistantOperatorActionResponse:
    if isinstance(action, IncidentWatchOperatorAction):
        return project_response(
            CreateIncidentWatchOperatorActionResponse,
            action,
            action_type="create_incident_watch",
            risk="confirmation_required",
            label=action.user_safe_label,
        )
    if action.action_type is OperatorActionType.OPEN_PANEL:
        return project_response(
            OpenPanelOperatorActionResponse,
            action,
            action_type="open_panel",
            risk="automatic",
            operation="open",
            target="panel",
            label=action.user_safe_label,
        )
    if action.action_type is OperatorActionType.SET_TIME_WINDOW:
        return project_response(
            SetTimeWindowOperatorActionResponse,
            action,
            action_type="set_time_window",
            risk="automatic",
            operation="set",
            target="time_window",
            label=action.user_safe_label,
        )
    return project_response(
        ShowLayerOperatorActionResponse,
        action,
        action_type="show_layer",
        risk="automatic",
        operation="show",
        target="map_layer",
        label=action.user_safe_label,
    )


def _decision_support_response(
    artifact: DecisionSupportArtifact | None,
) -> DecisionSupportResponse | None:
    if artifact is None:
        return None
    return project_response(
        DecisionSupportResponse,
        artifact,
        scenario_mode=artifact.scenario_analysis.mode.value,
        recommendation_status=artifact.scenario_analysis.recommendation.status.value,
    )
