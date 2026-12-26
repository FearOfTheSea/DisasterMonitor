"""HTTP request and response schemas."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from disaster_monitor.domain.disaster import (
    Disaster,
    EventTimePrecision,
    IncidentActivityStatus,
    MeasurementKind,
    ProviderTier,
    SourceAuthority,
)
from disaster_monitor.presentation.http.operational_schemas import (
    ReportSectionResponse,
)


class SourceResponse(BaseModel):
    """Source metadata exposed to the browser."""

    source_id: str
    publisher: str
    title: str
    canonical_url: str
    published_at: datetime | None = None
    updated_at: datetime | None = None
    retrieved_at: datetime
    authority: SourceAuthority = SourceAuthority.SECONDARY
    source_age_seconds: float | None = None
    snapshot_id: str | None = None
    publication_precision: Literal["exact", "day", "unknown"] = "exact"


class EventCoordinateResponse(BaseModel):
    """Source-backed WGS84 event coordinate."""

    latitude: Annotated[float, Field(ge=-90, le=90)]
    longitude: Annotated[float, Field(ge=-180, le=180)]


class EventGeometryResponse(BaseModel):
    """Typed event geometry without inferred representative coordinates."""

    kind: Literal["point", "area", "track", "descriptive"]
    coordinates: list[EventCoordinateResponse] = Field(default_factory=list)
    description: str | None = None
    source_id: str
    estimated: bool = False


class EventMeasurementResponse(BaseModel):
    """Disaster-neutral event measurement."""

    kind: MeasurementKind
    value: float | str
    unit: str | None = None
    source_id: str


class CycloneMapCoordinateResponse(BaseModel):
    """Exact WGS84 coordinate from a supplemental cyclone product."""

    latitude: Annotated[float, Field(ge=-90, le=90)]
    longitude: Annotated[float, Field(ge=-180, le=180)]
    valid_at: datetime | None = None


class CycloneMapLayerResponse(BaseModel):
    """Explicitly typed cyclone geometry separate from event occurrence."""

    layer_id: str
    semantic_role: Literal[
        "provisional_track", "forecast_track", "uncertainty_area", "wind_radii"
    ]
    geometry_kind: Literal["point", "track", "area"]
    coordinates: list[CycloneMapCoordinateResponse]
    source: SourceResponse
    issued_at: datetime
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    storm_id: str
    provisional: bool
    limitation: str
    reconciliation: str
    wind_threshold: float | None = None
    wind_threshold_unit: str | None = None


class SelectedEventResponse(BaseModel):
    """The specific event covered by a current-disaster report."""

    event_id: str
    disaster: str
    location: str
    event_time: datetime | None
    event_time_end: datetime | None = None
    event_time_precision: EventTimePrecision | None = EventTimePrecision.EXACT
    geometry: EventGeometryResponse | None = None
    measurements: list[EventMeasurementResponse] = Field(default_factory=list)
    source: SourceResponse
    location_source: SourceResponse | None = None
    provider_ids: list[str] = Field(default_factory=list)
    lineage_ids: list[str] = Field(default_factory=list)
    geography_status: str
    supplemental_geometry: list[CycloneMapLayerResponse] = Field(default_factory=list)


class ActiveIncidentCountryResponse(BaseModel):
    """Country or territory associated by deterministic retrieval policy."""

    code: str = Field(min_length=3, max_length=3)
    name: str = Field(min_length=1)
    association_basis: Literal[
        "coordinate_polygon",
        "source_mention",
        "named_region",
        "nearby_boundary",
    ]
    distance_km: Annotated[float, Field(ge=0)] | None = None


class IncidentDetectionTimelineResponse(BaseModel):
    news_break_at: datetime | None = None
    first_observed_at: datetime | None = None
    candidate_created_at: datetime | None = None
    verified_at: datetime | None = None
    monitor_visible_at: datetime | None = None
    assistant_ready_at: datetime | None = None


class DiscoveryReportResponse(BaseModel):
    source: SourceResponse
    capture_id: str | None = None
    bylines: list[str] = Field(default_factory=list)
    indexed_at: datetime | None = None
    event_time: datetime | None = None
    origin: str | None = None
    fatality_evidence: list[str] = Field(default_factory=list)
    claims: list["ReportedImpactResponse"] = Field(default_factory=list)
    episode_account: "HazardEpisodeAccountResponse | None" = None
    location: str | None = None
    geometry: EventGeometryResponse | None = None
    access_issue: str | None = None
    mention_id: str | None = None
    original_url: str | None = None
    mention_excerpt: str | None = None
    mention_role: Literal[
        "reported", "ongoing", "historical", "forecast", "uncertain"
    ] = "reported"
    event_date_wording: str | None = None
    event_date_precision: Literal["exact", "day", "range", "unknown"] = "unknown"
    event_date_end: datetime | None = None
    event_year_inferred: bool = False
    location_precision: Literal["named_place", "country_context", "unresolved"] = (
        "unresolved"
    )
    mention_notices: list[str] = Field(default_factory=list)


class RetainedReportingPageResponse(BaseModel):
    capture_id: str
    source: SourceResponse
    bylines: list[str]
    origin: str | None = None
    original_url: str | None = None
    text: str
    offset: int = Field(ge=0)
    total_characters: int = Field(ge=0)
    next_offset: int | None = Field(default=None, ge=0)
    unavailable_reason: str | None = None


class ReportedImpactResponse(BaseModel):
    category: Literal[
        "fatalities",
        "injuries",
        "displacement",
        "roads_bridges",
        "electricity",
        "water",
        "communications",
    ]
    label: str
    value: str
    excerpt: str
    qualifiers: list[str] = Field(default_factory=list)


class HazardEpisodeAccountResponse(BaseModel):
    account_id: str
    hazards: list[Disaster]
    location: str
    event_date_wording: str
    event_time: datetime | None = None
    excerpt: str
    claims: list[ReportedImpactResponse]


ReportingDetail = Literal["full", "on_selection"]


class ActiveIncidentResponse(BaseModel):
    """One worldwide event or observation with source-backed evidence."""

    event_id: str
    reporting_detail: ReportingDetail = "full"
    physical_event_id: str | None = None
    disaster: Disaster
    country: ActiveIncidentCountryResponse | None = None
    location: str
    event_time: datetime | None
    event_time_basis: Literal["reported", "unknown"] = "reported"
    discovery_reports: list[DiscoveryReportResponse] = Field(default_factory=list)
    collection_notices: list[str] = Field(default_factory=list)
    independent_origins: int | None = None
    identity_status: Literal["candidate", "associated"] | None = None
    association_reasons: list[str] = Field(default_factory=list)
    event_time_end: datetime | None = None
    event_time_precision: EventTimePrecision = EventTimePrecision.EXACT
    geometry: EventGeometryResponse | None = None
    measurements: list[EventMeasurementResponse] = Field(default_factory=list)
    provider_ids: list[str] = Field(default_factory=list)
    lineage_ids: list[str] = Field(default_factory=list)
    provider_tier: ProviderTier
    source_authority: SourceAuthority
    source: SourceResponse
    evidence_sources: list[SourceResponse] = Field(default_factory=list)
    observation_kind: Literal["physical_event", "preliminary_event", "acquisition"] = (
        "physical_event"
    )
    activity_status: IncidentActivityStatus = IncidentActivityStatus.UNKNOWN
    verification_status: Literal[
        "provisional_news_detected", "source_backed", "rejected"
    ] = "source_backed"
    detection: IncidentDetectionTimelineResponse = Field(
        default_factory=IncidentDetectionTimelineResponse
    )
    last_meaningful_change_at: datetime | None = None


class CompoundHazardCorrelationResponse(BaseModel):
    """One bounded descriptive association between incidents in this snapshot."""

    correlation_id: str
    rule_id: str
    relationship: Literal["spatiotemporal_association"]
    first_event_id: str
    first_physical_event_id: str | None = None
    first_disaster: Disaster
    second_event_id: str
    second_physical_event_id: str | None = None
    second_disaster: Disaster
    distance_km: Annotated[float, Field(ge=0)]
    time_delta_seconds: Annotated[int, Field(ge=0)]
    source_ids: list[str] = Field(default_factory=list)
    summary: str
    limitation: str


class InvestigationCaseCountryResponse(BaseModel):
    country_code: str
    country_name: str


class CrossHazardAssessmentResponse(BaseModel):
    status: Literal[
        "associated",
        "not_established",
        "unsupported_pair",
        "insufficient_evidence",
    ]
    summary: str
    limitation: str


class InvestigationTargetResponse(BaseModel):
    """One bounded branch safe for browser rendering."""

    target_id: str
    disaster: Disaster
    country_code: str
    country_name: str
    status: Literal["completed", "partial", "coverage_unavailable", "failed"]
    selected_event: "SelectedEventResponse | None" = None
    sources: list["SourceResponse"] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    sections: list["ReportSectionResponse"] = Field(default_factory=list)
    partial: bool
    termination_reason: str


class InvestigationCaseResponse(BaseModel):
    """User-safe result of one bounded multi-hazard investigation."""

    case_id: str
    country: InvestigationCaseCountryResponse | None = None
    countries: list[InvestigationCaseCountryResponse] = Field(
        min_length=1, max_length=4
    )
    status: Literal["completed", "partial"]
    partial: bool
    targets: list[InvestigationTargetResponse] = Field(min_length=2, max_length=4)
    cross_hazard_assessment: CrossHazardAssessmentResponse
    correlations: list[CompoundHazardCorrelationResponse] = Field(default_factory=list)


class DisasterIncidentCoverageResponse(BaseModel):
    """Honest provider outcome for one supported disaster."""

    disaster: Disaster
    state: Literal["events_found", "no_matching_records", "degraded", "unavailable"]
    incident_count: int
    providers: list[str] = Field(default_factory=list)
    detail: str
    scan_complete: bool = True
    records_seen: int = 0
    truncated: bool = False


class ActiveIncidentsSnapshotResponse(BaseModel):
    """Bounded all-hazard discovery result for the monitoring surface."""

    retrieved_at: datetime
    incidents: list[ActiveIncidentResponse] = Field(default_factory=list)
    observations: list[ActiveIncidentResponse] = Field(default_factory=list)
    coverage: list[DisasterIncidentCoverageResponse] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    correlations: list[CompoundHazardCorrelationResponse] = Field(default_factory=list)
    snapshot_version: str | None = None
    next_cursor: str | None = None
    has_more: bool = False
    total_incident_count: int | None = None
    historical_limitations: list[str] = Field(default_factory=list)
    refresh_state: Literal["fresh", "refreshing", "stale"] = "fresh"
    is_stale: bool = False


class CountryIncidentWatchScopeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kind: Literal["country"]
    country: Annotated[str, Field(min_length=1, max_length=200)]


class WorldwideIncidentWatchScopeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["worldwide"]


class IncidentWatchCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    disaster: Disaster
    scope: Annotated[
        CountryIncidentWatchScopeRequest | WorldwideIncidentWatchScopeRequest,
        Field(discriminator="kind"),
    ]
    refresh_interval_seconds: Annotated[int, Field(ge=300, le=86_400)]


class IncidentWatchScopeResponse(BaseModel):
    kind: Literal["country", "worldwide"]
    country_code: str | None
    country_name: str | None


class IncidentWatchResponse(BaseModel):
    watch_id: str
    disaster: Disaster
    scope: IncidentWatchScopeResponse
    enabled: bool
    refresh_interval_seconds: int
    created_at: datetime
    updated_at: datetime
    next_refresh_at: datetime
    last_checked_at: datetime | None
    coverage_state: (
        Literal[
            "events_found",
            "no_matching_records",
            "stale",
            "degraded",
            "unavailable",
        ]
        | None
    )
    unread_change_count: int


class IncidentWatchEnabledRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool


class IncidentWatchEventResponse(BaseModel):
    physical_event_id: str
    event_id: str
    disaster: Disaster
    location: str
    event_time: datetime
    geometry: EventGeometryResponse | None
    measurements: list[EventMeasurementResponse] = Field(default_factory=list)
    provider_ids: list[str] = Field(default_factory=list)
    provider_tier: ProviderTier
    source_authority: SourceAuthority
    source: SourceResponse
    evidence_sources: list[SourceResponse] = Field(default_factory=list)


class IncidentWatchChangeResponse(BaseModel):
    change_id: str
    watch_id: str
    kind: Literal[
        "new_event",
        "observation_gap",
        "measurements_changed",
        "geometry_changed",
        "evidence_set_changed",
        "coverage_changed",
    ]
    summary: str
    detail: str
    created_at: datetime
    read_at: datetime | None
    source_ids: list[str] = Field(default_factory=list)
    observation_id: str
    previous_observation_id: str | None
    before_hash: str | None
    after_hash: str | None
    incident: IncidentWatchEventResponse | None


class IncidentWatchMarkReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    change_ids: Annotated[list[str], Field(max_length=500)] = Field(
        default_factory=list
    )


class IncidentWatchMarkReadResponse(BaseModel):
    watch_id: str
    marked_read_count: int
    unread_change_count: int
