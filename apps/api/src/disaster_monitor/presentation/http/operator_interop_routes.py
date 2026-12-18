"""HTTP boundary for operator state and shareable verification packages."""

from __future__ import annotations

import base64
import binascii
from dataclasses import asdict
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from disaster_monitor.application.interoperability.collaboration import (
    build_mapping_workflow_package,
)
from disaster_monitor.application.interoperability.evidence_packages import (
    EvidencePackageBuilder,
    EvidencePackageVerificationError,
    EvidencePackageVerifier,
)
from disaster_monitor.application.operator_workspace.service import (
    OperatorWorkspaceService,
)
from disaster_monitor.domain.operator_workspace import NotebookEntryKind
from disaster_monitor.presentation.http.error_handlers import input_errors
from disaster_monitor.presentation.http.field_report_routes import (
    get_operator_workspace_service,
)
from disaster_monitor.presentation.http.operator_interop_schemas import (
    AnalystNoteRequest,
    BookmarkRequest,
    CaseNotebookRequest,
    EvidencePackageCreateRequest,
    EvidencePackageVerifyRequest,
    MappingWorkflowRequest,
    NotebookEntryRequest,
    RunbookTemplateRequest,
)

router = APIRouter()


WorkspaceDep = Annotated[
    OperatorWorkspaceService, Depends(get_operator_workspace_service)
]


workspace = APIRouter(prefix="/operator-workspace", tags=["operator-workspace"])


@workspace.post("/notes", status_code=status.HTTP_201_CREATED)
async def add_analyst_note(
    body: AnalystNoteRequest,
    service: WorkspaceDep,
) -> dict[str, object]:
    with input_errors():
        return asdict(
            await service.add_note(
                incident_id=body.incident_id,
                text=body.text,
                tags=tuple(body.tags),
            )
        )


@workspace.post("/bookmarks", status_code=status.HTTP_201_CREATED)
async def add_bookmark(
    body: BookmarkRequest,
    service: WorkspaceDep,
) -> dict[str, object]:
    with input_errors():
        return asdict(
            await service.add_bookmark(
                incident_id=body.incident_id,
                target_type=body.target_type,
                target_id=body.target_id,
                label=body.label,
            )
        )


@workspace.post("/runbooks", status_code=status.HTTP_201_CREATED)
async def add_runbook(
    body: RunbookTemplateRequest,
    service: WorkspaceDep,
) -> dict[str, object]:
    with input_errors():
        return asdict(
            await service.create_runbook_template(
                name=body.name, steps=tuple(body.steps)
            )
        )


@workspace.post("/notebooks", status_code=status.HTTP_201_CREATED)
async def create_case_notebook(
    body: CaseNotebookRequest,
    service: WorkspaceDep,
) -> dict[str, object]:
    with input_errors():
        return asdict(
            await service.create_notebook(
                title=body.title,
                created_by=body.created_by,
                incident_ids=tuple(body.incident_ids),
            )
        )


@workspace.post("/notebooks/{notebook_id}/entries", status_code=status.HTTP_201_CREATED)
async def add_case_notebook_entry(
    notebook_id: str,
    body: NotebookEntryRequest,
    service: WorkspaceDep,
) -> dict[str, object]:
    try:
        return asdict(
            await service.add_notebook_entry(
                notebook_id=notebook_id,
                kind=NotebookEntryKind(body.kind),
                title=body.title,
                content=body.content,
                reference_id=body.reference_id,
                created_by=body.created_by,
            )
        )
    except LookupError as error:
        raise HTTPException(
            status_code=404, detail="Case notebook not found."
        ) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@workspace.get("/notebooks/{notebook_id}/entries")
async def case_notebook_entries(
    notebook_id: str,
    service: WorkspaceDep,
) -> list[dict[str, object]]:
    try:
        return [asdict(item) for item in await service.notebook_entries(notebook_id)]
    except LookupError as error:
        raise HTTPException(
            status_code=404, detail="Case notebook not found."
        ) from error


@workspace.get("")
async def operator_workspace(
    service: WorkspaceDep,
    incident_id: Annotated[str | None, Query()] = None,
    global_scope: bool = False,
) -> dict[str, object]:
    return await service.export_state(
        incident_id=incident_id, aggregate_bookmarks=not global_scope
    )


router.include_router(workspace)


@router.post("/mapping-workflows", tags=["interoperability"])
async def mapping_workflow(body: MappingWorkflowRequest) -> dict[str, object]:
    with input_errors():
        return asdict(
            build_mapping_workflow_package(incident_id=body.incident_id, aoi=body.aoi)
        )


@router.post("/evidence-packages", tags=["interoperability"])
async def create_evidence_package(body: EvidencePackageCreateRequest) -> Response:
    with input_errors():
        content = EvidencePackageBuilder().build(
            incident_id=body.incident_id,
            incident_snapshot=body.incident_snapshot,
            source_links=tuple(body.source_links),
            normalized_data=body.normalized_data,
            findings=tuple(body.findings),
            imagery_manifests=tuple(body.imagery_manifests),
            software_version=body.software_version,
            policy_versions=tuple(body.policy_versions),
        )
    filename = quote(f"evidence-{body.incident_id}.zip", safe="")
    return Response(
        content,
        media_type="application/zip",
        headers={"Content-Disposition": (f"attachment; filename*=UTF-8''{filename}")},
    )


@router.post("/evidence-packages/verify", tags=["interoperability"])
async def verify_evidence_package(
    body: EvidencePackageVerifyRequest,
) -> dict[str, object]:
    try:
        content = base64.b64decode(body.content_base64, validate=True)
        return asdict(EvidencePackageVerifier().verify(content))
    except (binascii.Error, EvidencePackageVerificationError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


__all__ = ["router"]
