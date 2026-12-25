"""Start and inspect independently running publication-window scans."""

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from disaster_monitor.application.incidents.discovery_projection import (
    discovery_incident,
)
from disaster_monitor.application.incidents.discovery_scan import DiscoveryScanService
from disaster_monitor.application.ports.collection import ARTICLE_RETRIEVAL_PROVIDER
from disaster_monitor.application.ports.discovery import DiscoveryCapacityError
from disaster_monitor.domain.disaster_types import Disaster
from disaster_monitor.domain.discovery import (
    AcquisitionAudit,
    CollectionProgress,
    DiscoveryRun,
)
from disaster_monitor.presentation.http.active_incident_serialization import (
    active_incident_response,
)
from disaster_monitor.presentation.http.event_schemas import ReportingDetail
from disaster_monitor.presentation.http.schemas import (
    ActiveIncidentsSnapshotResponse,
    DisasterIncidentCoverageResponse,
)

router = APIRouter(tags=["discovery"])


class DiscoveryScanRequest(BaseModel):
    reporting_days: Literal[1, 3, 7, 14, 30] = 7


class DiscoveryScanResponse(BaseModel):
    scan_id: str
    reprocessed_from: str | None = None
    collection: CollectionProgress | None = None
    reporting_days: int
    interval_start: datetime
    interval_end: datetime
    status: Literal["running", "completed", "incomplete", "failed"]
    finished_at: datetime | None
    issues: list[str]
    truncated: bool
    reports_seen: int
    unknown_publication_count: int
    unlocated_count: int
    candidate_count: int = 0
    associated_event_count: int = 0
    uncertain_publication_count: int = 0
    successful_operations: int
    failed_operations: int
    acquisition: list[AcquisitionAudit] = Field(default_factory=list)
    assessment_counts: dict[str, int] = Field(default_factory=dict)
    snapshot: ActiveIncidentsSnapshotResponse
    coverage_notice: str = Field(
        default="Completion describes this scan process. Worldwide coverage is not "
        "exhaustive; provider indexing, language, article access, "
        "and extraction limits remain."
    )


def service(request: Request) -> DiscoveryScanService:
    value = request.app.state.dependencies.discovery_scans
    if value is None:
        raise HTTPException(503, "Discovery scans are unavailable.")
    return cast(DiscoveryScanService, value)


def _no_search_coverage(run: DiscoveryRun) -> bool:
    progress = run.collection
    return (
        run.status == "incomplete"
        and progress is not None
        and progress.state == "partial"
        and not progress.can_continue
        and not progress.searches_pending
        and not progress.articles_pending
        and not progress.pages_acquired
        and not progress.leads_acquired
        and not run.reports
        and not run.events
    )


def scan_response(
    run: DiscoveryRun, *, reporting_detail: ReportingDetail = "full"
) -> DiscoveryScanResponse:
    retrieved_at = run.finished_at or max(
        (report.article.source.retrieved_at for report in run.reports),
        default=run.interval.end,
    )
    incidents = tuple(
        discovery_incident(event, retrieved_at, scan_id=run.scan_id, issues=run.issues)
        for event in run.events
    )
    eligibility: Counter[str] = Counter(r.eligibility for r in run.reports)
    identities = Counter(e.identity_status for e in run.events)
    # Context stays inspectable in the response but outside the incident list.
    occurrences = [e for e in run.events if not e.context_only]
    counts = Counter(e.disaster for e in occurrences)
    context = {e.disaster for e in run.events} - counts.keys()
    providers = _checked_providers(run)
    # A finished collection can retain alternate coverage after some requests
    # failed. Failures are scan-wide, with no reliable per-hazard attribution.
    complete = run.status == "completed" and not run.truncated
    no_coverage = _no_search_coverage(run)
    detail = (
        "No search pages were collected."
        if no_coverage
        else "Some acquisition requests failed. Retained reports remain unverified."
        if run.failed_operations
        else "Reports remain attributed and unverified."
    )
    records: Counter[Disaster] = Counter()
    for report in run.reports:
        hazards = {m.disaster for m in report.mentions}
        if report.disaster is not None:
            hazards.add(report.disaster)
        records.update(hazards)
    return DiscoveryScanResponse(
        scan_id=run.scan_id,
        reprocessed_from=run.reprocessed_from,
        collection=run.collection,
        reporting_days=run.interval.days,
        interval_start=run.interval.start,
        interval_end=run.interval.end,
        status=run.status,
        finished_at=run.finished_at,
        issues=list(run.issues),
        truncated=run.truncated,
        reports_seen=len(run.reports),
        candidate_count=identities["candidate"],
        associated_event_count=identities["associated"],
        uncertain_publication_count=eligibility["uncertain_publication"],
        unknown_publication_count=eligibility["unknown_publication"],
        unlocated_count=sum(item.geometry is None for item in incidents),
        successful_operations=run.successful_operations,
        failed_operations=run.failed_operations,
        acquisition=list(run.acquisition),
        assessment_counts={
            **{
                status: eligibility[status]
                for status in (
                    "eligible",
                    "unknown_publication",
                    "outside_interval",
                    "unclassified",
                    "uncertain_publication",
                )
            },
            "empty_extracted_text": sum(
                not report.article.text.strip() for report in run.reports
            ),
            "reports_with_fatality_evidence": sum(
                report.has_fatality_evidence for report in run.reports
            ),
            "associated_events": identities["associated"],
            "event_candidates": identities["candidate"],
            "extracted_mentions": sum(len(r.mentions) for r in run.reports),
            "events_with_geometry": sum(
                event.geometry is not None for event in occurrences
            ),
            "events_with_onset": sum(
                event.event_time is not None for event in occurrences
            ),
        },
        snapshot=ActiveIncidentsSnapshotResponse(
            retrieved_at=retrieved_at,
            incidents=[
                active_incident_response(item, reporting_detail=reporting_detail)
                for item in incidents
            ],
            coverage=[
                DisasterIncidentCoverageResponse(
                    disaster=disaster,
                    state="unavailable"
                    if run.status == "failed" or no_coverage
                    else "degraded"
                    if not complete or run.failed_operations
                    else "events_found"
                    if counts[disaster]
                    else "no_matching_records",
                    incident_count=counts[disaster],
                    providers=providers,
                    detail=(
                        "Only context records were identified for this hazard. "
                        "No reported or ongoing occurrence was established."
                        if disaster in context
                        else detail
                    ),
                    scan_complete=complete,
                    truncated=run.truncated,
                    records_seen=records[disaster],
                )
                for disaster in Disaster
            ],
            warnings=list(run.issues),
            total_incident_count=counts.total(),
            snapshot_version=run.scan_id,
        ),
    )


def _checked_providers(run: DiscoveryRun) -> list[str]:
    if run.collection is not None:
        return sorted(
            {
                provider
                for provider, requests in run.collection.provider_requests
                if requests > 0 and provider != ARTICLE_RETRIEVAL_PROVIDER
            }
        )
    return ["open-news"] if run.successful_operations or run.failed_operations else []


@contextmanager
def _scan_errors() -> Iterator[None]:
    try:
        yield
    except DiscoveryCapacityError as error:
        raise HTTPException(507, str(error)) from error
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


DiscoveryScansDep = Annotated[DiscoveryScanService, Depends(service)]


@router.post("/discovery-scans", status_code=202)
async def start_scan(
    body: DiscoveryScanRequest,
    scans: DiscoveryScansDep,
    reporting_detail: ReportingDetail = "full",
) -> DiscoveryScanResponse:
    try:
        return scan_response(
            await scans.start(body.reporting_days), reporting_detail=reporting_detail
        )
    except DiscoveryCapacityError as error:
        raise HTTPException(507, str(error)) from error
    except ValueError as error:
        raise HTTPException(429, str(error)) from error


@router.get("/discovery-scans/{scan_id}")
async def get_scan(
    scan_id: UUID,
    scans: DiscoveryScansDep,
    reporting_detail: ReportingDetail = "full",
) -> DiscoveryScanResponse:
    with _scan_errors():
        run = await scans.get(str(scan_id))
    return scan_response(run, reporting_detail=reporting_detail)


@router.post("/discovery-scans/{scan_id}/reprocess", status_code=202)
async def reprocess_scan(
    scan_id: UUID,
    scans: DiscoveryScansDep,
    reporting_detail: ReportingDetail = "full",
) -> DiscoveryScanResponse:
    with _scan_errors():
        return scan_response(
            await scans.reprocess(str(scan_id)), reporting_detail=reporting_detail
        )


@router.post("/discovery-scans/{scan_id}/continue", status_code=202)
async def continue_scan(
    scan_id: UUID,
    scans: DiscoveryScansDep,
    reporting_detail: ReportingDetail = "full",
) -> DiscoveryScanResponse:
    with _scan_errors():
        return scan_response(
            await scans.continue_collection(str(scan_id)),
            reporting_detail=reporting_detail,
        )
