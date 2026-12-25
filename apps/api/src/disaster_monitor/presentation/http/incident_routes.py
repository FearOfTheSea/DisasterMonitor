"""FastAPI routes for the MVP."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from disaster_monitor.application.decision.record_operator_action import (
    RecordOperatorAction,
    UnknownEvidenceStateError,
)
from disaster_monitor.application.evidence.queries import EvidenceHistoryQuery
from disaster_monitor.application.incidents.active_incidents import (
    ActiveIncidentsQuery,
    ActiveIncidentsService,
    IncidentView,
)
from disaster_monitor.application.incidents.manage_incident_watches import (
    IncidentWatchNotFoundError,
    InvalidIncidentWatchScopeError,
    ManageIncidentWatches,
)
from disaster_monitor.application.incidents.snapshot_cache import (
    IncidentCursorExpiredError,
)
from disaster_monitor.domain.disaster import (
    Disaster,
    WatchScopeKind,
)
from disaster_monitor.presentation.http.active_incident_serialization import (
    active_incident_response,
)
from disaster_monitor.presentation.http.common_response_serialization import (
    project_response,
)
from disaster_monitor.presentation.http.error_handlers import (
    input_errors,
    lookup_errors,
)
from disaster_monitor.presentation.http.event_schemas import (
    RetainedReportingPageResponse,
)
from disaster_monitor.presentation.http.incident_response_serialization import (
    retained_reporting_response,
)
from disaster_monitor.presentation.http.operator_identity import (
    OperatorPolicy,
    trusted_operator_id,
)
from disaster_monitor.presentation.http.response_serialization import (
    _incident_watch_change_response,
    _incident_watch_response,
)
from disaster_monitor.presentation.http.schemas import (
    ActiveIncidentResponse,
    ActiveIncidentsSnapshotResponse,
    CompoundHazardCorrelationResponse,
    DisasterIncidentCoverageResponse,
    EvidenceSnapshotResponse,
    IncidentWatchChangeResponse,
    IncidentWatchCreateRequest,
    IncidentWatchEnabledRequest,
    IncidentWatchMarkReadRequest,
    IncidentWatchMarkReadResponse,
    IncidentWatchResponse,
    OperatorActionRequest,
    OperatorActionResponse,
)

router = APIRouter()


def get_active_incidents_service(request: Request) -> ActiveIncidentsService:
    """Retrieve the provider-backed incident discovery use case."""
    return cast(ActiveIncidentsService, request.app.state.dependencies.active_incidents)


def get_incident_watches(request: Request) -> ManageIncidentWatches:
    return cast(ManageIncidentWatches, request.app.state.dependencies.incident_watches)


def get_evidence_history_query(request: Request) -> EvidenceHistoryQuery:
    """Retrieve the operational store built by the composition root."""
    return cast(EvidenceHistoryQuery, request.app.state.dependencies.evidence_history)


def get_record_operator_action(request: Request) -> RecordOperatorAction:
    return cast(
        RecordOperatorAction, request.app.state.dependencies.record_operator_action
    )


ActiveIncidentsDep = Annotated[
    ActiveIncidentsService, Depends(get_active_incidents_service)
]


IncidentWatchesDep = Annotated[ManageIncidentWatches, Depends(get_incident_watches)]


@router.get(
    "/incidents",
    tags=["incidents"],
)
async def active_incidents(
    service: ActiveIncidentsDep,
    time_window_days: Annotated[int, Query(ge=1, le=30)] = 7,
    limit_per_disaster: Annotated[int, Query(ge=1, le=20)] = 10,
    acquisition_limit_per_disaster: Annotated[int, Query(ge=1, le=500)] = 500,
    view: Annotated[IncidentView, Query()] = IncidentView.RECENT,
    hazard: Annotated[str | None, Query(min_length=1)] = None,
    country: Annotated[str | None, Query(min_length=3, max_length=3)] = None,
    search: Annotated[str | None, Query(max_length=200)] = None,
    page_size: Annotated[int | None, Query(ge=1, le=100)] = None,
    cursor: Annotated[str | None, Query(max_length=2_000)] = None,
    occurrence_start: Annotated[datetime | None, Query()] = None,
    occurrence_end: Annotated[datetime | None, Query()] = None,
    refresh: bool = False,
) -> ActiveIncidentsSnapshotResponse:
    """Return bounded, source-backed worldwide events without model inference."""
    try:
        parsed_hazard = None if hazard is None else Disaster(hazard)
        snapshot = await (service.refresh if refresh else service.execute)(
            ActiveIncidentsQuery(
                time_window_days=time_window_days,
                limit_per_disaster=limit_per_disaster,
                acquisition_limit_per_disaster=acquisition_limit_per_disaster,
                view=view,
                hazard=parsed_hazard,
                country_code=country,
                search=search,
                page_size=page_size,
                cursor=cursor,
                occurrence_start=occurrence_start,
                occurrence_end=occurrence_end,
            )
        )
    except IncidentCursorExpiredError as error:
        raise HTTPException(status_code=410, detail=str(error)) from error
    except (ValueError, KeyError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    return project_response(
        ActiveIncidentsSnapshotResponse,
        snapshot,
        incidents=[
            active_incident_response(incident) for incident in snapshot.incidents
        ],
        observations=[
            active_incident_response(incident) for incident in snapshot.observations
        ],
        coverage=[
            DisasterIncidentCoverageResponse.model_validate(item, from_attributes=True)
            for item in snapshot.coverage
        ],
        correlations=[
            CompoundHazardCorrelationResponse.model_validate(item, from_attributes=True)
            for item in snapshot.correlations
        ],
    )


@router.get("/incidents/{identifier}", tags=["incidents"])
async def lookup_incident(
    identifier: str,
    service: ActiveIncidentsDep,
) -> ActiveIncidentResponse:
    with lookup_errors(invalid_status=409):
        return active_incident_response(await service.lookup(identifier))


@router.get(
    "/incidents/{identifier}/reporting/{capture_id}",
    tags=["incidents"],
)
async def retained_reporting(
    identifier: str,
    capture_id: str,
    service: ActiveIncidentsDep,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> RetainedReportingPageResponse:
    with lookup_errors(invalid_status=409):
        incident = await service.lookup(identifier)
    with lookup_errors():
        page = await service.reporting_text(incident, capture_id, offset=offset)
    return retained_reporting_response(page)


@contextmanager
def _existing_watch() -> Iterator[None]:
    try:
        yield
    except IncidentWatchNotFoundError:
        raise HTTPException(
            status_code=404, detail="Incident watch not found."
        ) from None


watches = APIRouter(prefix="/incident-watches", tags=["incident-watches"])


@watches.post("", status_code=status.HTTP_201_CREATED)
async def create_incident_watch(
    body: IncidentWatchCreateRequest,
    use_case: IncidentWatchesDep,
) -> IncidentWatchResponse:
    """Create one bounded local watch for a disaster and canonical scope."""
    with input_errors():
        watch = await use_case.create(
            disaster=body.disaster,
            scope_kind=WatchScopeKind(body.scope.kind),
            country=getattr(body.scope, "country", None),
            refresh_interval_seconds=body.refresh_interval_seconds,
        )
    return _incident_watch_response(watch)


@watches.get("")
async def list_incident_watches(
    use_case: IncidentWatchesDep,
) -> list[IncidentWatchResponse]:
    return [_incident_watch_response(item) for item in await use_case.list()]


@watches.post("/{watch_id}/enabled")
async def set_incident_watch_enabled(
    watch_id: str,
    body: IncidentWatchEnabledRequest,
    use_case: IncidentWatchesDep,
) -> IncidentWatchResponse:
    try:
        with _existing_watch():
            watch = await use_case.set_enabled(watch_id, enabled=body.enabled)
    except InvalidIncidentWatchScopeError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return _incident_watch_response(watch)


@watches.delete("/{watch_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_incident_watch(
    watch_id: str,
    use_case: IncidentWatchesDep,
) -> Response:
    with _existing_watch():
        await use_case.delete(watch_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@watches.get("/{watch_id}/timeline")
async def incident_watch_timeline(
    watch_id: str,
    use_case: IncidentWatchesDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    unread_only: bool = False,
) -> list[IncidentWatchChangeResponse]:
    with _existing_watch():
        values = await use_case.timeline(watch_id, limit=limit, unread_only=unread_only)
    return [_incident_watch_change_response(item) for item in values]


@watches.post("/{watch_id}/timeline/read")
async def mark_incident_watch_timeline_read(
    watch_id: str,
    body: IncidentWatchMarkReadRequest,
    use_case: IncidentWatchesDep,
) -> IncidentWatchMarkReadResponse:
    with _existing_watch():
        marked, watch = await use_case.mark_read(watch_id, tuple(body.change_ids))
    return IncidentWatchMarkReadResponse(
        watch_id=watch.watch_id,
        marked_read_count=marked,
        unread_change_count=watch.unread_change_count,
    )


router.include_router(watches)


@router.get(
    "/operations/evidence-history",
    tags=["operations"],
)
async def evidence_history(
    repository: Annotated[EvidenceHistoryQuery, Depends(get_evidence_history_query)],
    source_id: str | None = None,
    limit: int = 100,
) -> list[EvidenceSnapshotResponse]:
    """Return bounded immutable snapshot metadata, newest first."""
    with input_errors():
        snapshots = await repository.execute(source_id=source_id, limit=limit)
    return [
        EvidenceSnapshotResponse.model_validate(item, from_attributes=True)
        for item in snapshots
    ]


@router.post(
    "/operations/operator-actions",
    status_code=status.HTTP_201_CREATED,
    tags=["operations"],
)
async def operator_action(
    body: OperatorActionRequest,
    request: Request,
    policy: OperatorPolicy,
    use_case: Annotated[RecordOperatorAction, Depends(get_record_operator_action)],
) -> OperatorActionResponse:
    """Record an attributable bounded review from a trusted identity boundary."""
    operator_id = trusted_operator_id(request, policy)
    try:
        result = await use_case.execute(
            operator_id=operator_id,
            decision=body.decision,
            state_version=body.state_version,
            rationale=body.rationale,
            evidence_ids=tuple(body.evidence_ids),
            policy_ids=tuple(body.policy_ids),
        )
    except UnknownEvidenceStateError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="The reviewed evidence state does not exist.",
        ) from None
    return project_response(
        OperatorActionResponse,
        result.action,
        created=result.created,
    )
