"""Serialization from application/domain results to HTTP response models."""

from disaster_monitor.application.incidents.retained_reporting import (
    RetainedReportingPage,
)
from disaster_monitor.domain.disaster import (
    IncidentWatch,
    IncidentWatchChange,
    WatchIncident,
)
from disaster_monitor.presentation.http.common_response_serialization import (
    _event_geometry_response,
    _source_response,
    event_measurement_response,
    project_response,
)
from disaster_monitor.presentation.http.event_schemas import (
    RetainedReportingPageResponse,
)
from disaster_monitor.presentation.http.schemas import (
    IncidentWatchChangeResponse,
    IncidentWatchEventResponse,
    IncidentWatchResponse,
)


def _incident_watch_response(watch: IncidentWatch) -> IncidentWatchResponse:
    return project_response(IncidentWatchResponse, watch)


def _incident_watch_event_response(
    incident: WatchIncident,
) -> IncidentWatchEventResponse:
    return project_response(
        IncidentWatchEventResponse,
        incident,
        geometry=_event_geometry_response(incident.geometry),
        measurements=[
            event_measurement_response(item) for item in incident.measurements
        ],
        source=_source_response(incident.source),
        evidence_sources=[_source_response(item) for item in incident.evidence_sources],
    )


def _incident_watch_change_response(
    change: IncidentWatchChange,
) -> IncidentWatchChangeResponse:
    return project_response(
        IncidentWatchChangeResponse,
        change,
        kind=change.kind.value,
        incident=(
            _incident_watch_event_response(change.incident)
            if change.incident is not None
            else None
        ),
    )


def retained_reporting_response(
    page: RetainedReportingPage,
) -> RetainedReportingPageResponse:
    return project_response(
        RetainedReportingPageResponse,
        page,
        source=_source_response(page.article.source),
        bylines=list(page.article.bylines),
        origin=page.article.origin,
        original_url=page.article.original_url,
    )
