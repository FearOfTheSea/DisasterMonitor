"""Shared serialization for list, lookup, and standalone incident evidence."""

from datetime import datetime

from disaster_monitor.application.incidents.models import ActiveIncident
from disaster_monitor.application.ports.reporting_captures import (
    reporting_capture_id,
)
from disaster_monitor.domain.discovery import AssessedReport, fatality_accounts
from disaster_monitor.domain.discovery_claim_scope import scoped_disaster_text
from disaster_monitor.domain.event_mentions import HazardEpisodeAccount
from disaster_monitor.domain.reported_impacts import (
    ReportedImpact,
    extract_reported_impacts,
)
from disaster_monitor.presentation.http.common_response_serialization import (
    _event_geometry_response,
    _source_response,
    event_measurement_response,
    project_response,
)
from disaster_monitor.presentation.http.event_schemas import (
    DiscoveryReportResponse,
    HazardEpisodeAccountResponse,
    ReportedImpactResponse,
    ReportingDetail,
)
from disaster_monitor.presentation.http.schemas import (
    ActiveIncidentCountryResponse,
    ActiveIncidentResponse,
    IncidentDetectionTimelineResponse,
)


def _impact_response(claim: ReportedImpact) -> ReportedImpactResponse:
    return ReportedImpactResponse.model_validate(
        {
            "category": claim.fact.category,
            "label": claim.fact.label,
            "value": claim.fact.value,
            "excerpt": claim.excerpt,
            "qualifiers": list(claim.qualifiers),
        }
    )


def _episode_response(
    account: HazardEpisodeAccount | None,
) -> HazardEpisodeAccountResponse | None:
    if account is None:
        return None
    return HazardEpisodeAccountResponse(
        account_id=account.account_id,
        hazards=list(account.hazards),
        location=account.place.wording,
        event_date_wording=account.time.wording,
        event_time=account.time.start,
        excerpt=account.excerpt,
        claims=[_impact_response(claim) for claim in account.claims],
    )


def _discovery_report(
    report: AssessedReport, detail: ReportingDetail
) -> DiscoveryReportResponse:
    article, mention = report.article, report.mention
    # A single article may describe multiple events. Scoped mentions own
    # their clocks and locations, even when those fields are unresolved.
    onset = mention.time if mention else None
    event_time = onset.start if onset else None
    location = mention.place.wording if mention and mention.place else None
    if mention is None:
        event_time, location = article.event_time, article.location

    fatalities: list[str] = []
    claims: tuple[ReportedImpact, ...] = ()
    if detail == "full":
        if mention:
            claims = mention.claims
            fatalities = [c.excerpt for c in claims if c.fact.category == "fatalities"]
        else:
            fatalities = list(fatality_accounts(article, report.disaster))
            claims = extract_reported_impacts(
                scoped_disaster_text(
                    article.text, article.source.title, report.disaster
                ),
                article.source,
                location=article.location,
            )

    return DiscoveryReportResponse(
        capture_id=reporting_capture_id(article),
        source=_source_response(article.source),
        bylines=list(article.bylines),
        original_url=article.original_url,
        indexed_at=article.indexed_at,
        event_time=event_time,
        mention_id=mention.mention_id if mention else None,
        mention_excerpt=mention.text if mention else None,
        mention_role=mention.role if mention else "reported",
        event_date_wording=onset.wording if onset else None,
        event_date_precision=onset.precision if onset else "unknown",
        event_date_end=onset.end if onset else None,
        event_year_inferred=onset.year_inferred if onset else False,
        location_precision=mention.place.precision
        if mention and mention.place
        else "unresolved",
        mention_notices=list(mention.notices) if mention else [],
        episode_account=_episode_response(mention.episode_account) if mention else None,
        origin=article.origin,
        fatality_evidence=fatalities,
        claims=[_impact_response(claim) for claim in claims],
        location=location,
        geometry=_event_geometry_response(
            mention.geometry if mention else article.geometry
        ),
        access_issue=article.text_access_issue,
    )


def active_incident_response(
    incident: ActiveIncident, *, reporting_detail: ReportingDetail = "full"
) -> ActiveIncidentResponse:
    country = incident.country
    event_time: datetime | None = incident.event_time
    if incident.discovery_event:
        event_time = incident.discovery_event.event_time
    elif incident.is_news_candidate and incident.source.known_publication is None:
        event_time = None
    return project_response(
        ActiveIncidentResponse,
        incident,
        reporting_detail=reporting_detail if incident.discovery_event else "full",
        country=(
            None
            if country is None
            else ActiveIncidentCountryResponse(
                code=country.country_code,
                name=country.country_name,
                association_basis=country.basis.value,
                distance_km=country.distance_km,
            )
        ),
        event_time=event_time,
        event_time_basis="unknown" if event_time is None else "reported",
        independent_origins=incident.discovery_event.independent_origins
        if incident.discovery_event
        else None,
        identity_status=incident.discovery_event.identity_status
        if incident.discovery_event
        else None,
        association_reasons=list(incident.discovery_event.association_reasons)
        if incident.discovery_event
        else [],
        discovery_reports=[
            _discovery_report(report, reporting_detail)
            for report in incident.discovery_event.reports
        ]
        if incident.discovery_event
        else [],
        collection_notices=[
            (
                "Only collected reports are shown. Discovery has bounded "
                "article and query budgets; coverage is not exhaustive."
            ),
            (
                "Impact extraction uses bounded literal wording; "
                "language and phrasing gaps remain. "
                "Claims use source sentences up to 600 characters "
                "(at most 20,000 characters per article); "
                "missing claims remain unknown."
            ),
            (
                "Structured impacts exclude explicit competing causes and other "
                "hazards. Broad multi-topic reports require a hazard-linked "
                "sentence; unscoped accounts remain unknown. Source links are retained."
            ),
            *incident.discovery_event.collection_notices,
        ]
        if incident.discovery_event
        else [],
        geometry=_event_geometry_response(incident.geometry),
        measurements=[
            event_measurement_response(measurement)
            for measurement in incident.measurements
        ],
        source=_source_response(incident.source),
        evidence_sources=[
            _source_response(source) for source in incident.evidence_sources
        ],
        observation_kind=incident.observation_kind.value,
        verification_status=incident.verification_status.value,
        detection=IncidentDetectionTimelineResponse.model_validate(
            incident.detection, from_attributes=True
        ),
    )
