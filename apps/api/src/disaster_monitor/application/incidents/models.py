"""Bounded provider-backed discovery for the Active Incidents surface."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal

from disaster_monitor.application.disaster import ObservationKind
from disaster_monitor.application.evidence.event_policies import (
    CompoundHazardCorrelation,
)
from disaster_monitor.application.incidents.country_association import (
    IncidentCountryAssociation,
)
from disaster_monitor.domain.disaster import (
    Disaster,
    EventGeometry,
    EventMeasurement,
    EventTimePrecision,
    IncidentActivityStatus,
    ProviderTier,
    SourceAuthority,
    SourceReference,
)
from disaster_monitor.domain.disaster_types import validate_event_temporality
from disaster_monitor.domain.discovery import DiscoveryEvent
from disaster_monitor.domain.news import (
    IncidentCandidateStatus,
    IncidentDetectionTimeline,
)
from disaster_monitor.domain.operations import ProviderAttempt


class IncidentView(StrEnum):
    """Temporal interpretation of an incident query."""

    RECENT = "recent"
    ONGOING = "ongoing"
    RECENTLY_UPDATED = "recently_updated"
    HISTORICAL = "historical"


@dataclass(frozen=True, slots=True)
class ActiveIncidentsQuery:
    """Operator-controlled bounds for one all-hazard retrieval."""

    time_window_days: int = 7
    limit_per_disaster: int = 10
    acquisition_limit_per_disaster: int = 500
    view: IncidentView = IncidentView.RECENT
    hazard: Disaster | None = None
    country_code: str | None = None
    search: str | None = None
    page_size: int | None = None
    cursor: str | None = None
    occurrence_start: datetime | None = None
    occurrence_end: datetime | None = None

    @property
    def acquisition_days(self) -> int:
        """Views that depend on activity or revisions share a wider source scan."""
        return self.time_window_days if self.view is IncidentView.RECENT else 30

    def __post_init__(self) -> None:
        for name, value, maximum in (
            ("page_size", self.page_size if self.page_size is not None else 1, 100),
            ("time_window_days", self.time_window_days, 30),
            ("limit_per_disaster", self.limit_per_disaster, 20),
            (
                "acquisition_limit_per_disaster",
                self.acquisition_limit_per_disaster,
                500,
            ),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not 1 <= value <= maximum
            ):
                raise ValueError(f"{name} must be between 1 and {maximum}.")
        if not isinstance(self.view, IncidentView):
            raise ValueError("view must be a supported incident view.")
        if self.country_code is not None:
            normalized_country = self.country_code.strip().upper()
            if len(normalized_country) != 3 or not normalized_country.isalpha():
                raise ValueError("country_code must be a three-letter ISO code.")
            object.__setattr__(self, "country_code", normalized_country)
        if self.search is not None:
            normalized_search = self.search.strip()
            object.__setattr__(self, "search", normalized_search or None)
        if self.cursor is not None and not self.cursor.strip():
            raise ValueError("cursor must not be empty.")
        if (self.occurrence_start is None) != (self.occurrence_end is None):
            raise ValueError("Historical occurrence intervals require both bounds.")
        if self.occurrence_start is not None:
            if self.view is not IncidentView.HISTORICAL:
                raise ValueError(
                    "Explicit occurrence intervals require historical view."
                )
            if self.occurrence_start.tzinfo is None or self.occurrence_end is None:
                raise ValueError("Occurrence interval bounds must be timezone-aware.")
            if self.occurrence_end.tzinfo is None:
                raise ValueError("Occurrence interval bounds must be timezone-aware.")
            if self.occurrence_start > self.occurrence_end:
                raise ValueError("Occurrence interval bounds are out of order.")
            if self.occurrence_end - self.occurrence_start > timedelta(days=366):
                raise ValueError("Occurrence intervals may span at most 366 days.")


class IncidentCoverageState(StrEnum):
    """Honest outcome of one disaster-specific provider lookup."""

    EVENTS_FOUND = "events_found"
    NO_MATCHING_RECORDS = "no_matching_records"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class ActiveIncident:
    """One worldwide event retained with its exact source-backed evidence."""

    event_id: str
    disaster: Disaster
    country: IncidentCountryAssociation | None
    location: str
    event_time: datetime
    geometry: EventGeometry | None
    measurements: tuple[EventMeasurement, ...]
    provider_ids: tuple[str, ...]
    provider_tier: ProviderTier
    source_authority: SourceAuthority
    source: SourceReference
    event_time_end: datetime | None = None
    event_time_precision: EventTimePrecision = EventTimePrecision.EXACT
    lineage_ids: tuple[str, ...] = ()
    physical_event_id: str | None = None
    evidence_sources: tuple[SourceReference, ...] = ()
    observation_kind: ObservationKind = ObservationKind.PHYSICAL_EVENT
    activity_status: IncidentActivityStatus = IncidentActivityStatus.UNKNOWN
    verification_status: IncidentCandidateStatus = IncidentCandidateStatus.SOURCE_BACKED
    detection: IncidentDetectionTimeline = IncidentDetectionTimeline()
    last_meaningful_change_at: datetime | None = None
    discovery_event: DiscoveryEvent | None = None
    # When news is attached, provider sources precede the news sources.
    provider_evidence_count: int | None = None
    news_candidate_id: str | None = None

    def __post_init__(self) -> None:
        validate_event_temporality(
            self.event_time,
            self.event_time_end,
            self.event_time_precision,
            self.observation_kind,
        )

    @property
    def occurrence_time(self) -> datetime | None:
        """Keep sorting clocks and context dates out of event targeting."""
        if self.discovery_event is not None:
            if self.discovery_event.context_only:
                return None
            return self.discovery_event.event_time
        # Standalone feed leads have reporting clocks but no observed onset.
        if self.is_news_candidate:
            return None
        return self.event_time

    @property
    def is_news_candidate(self) -> bool:
        """Standalone news rows have their own revisions and no provider identity."""
        return (
            self.verification_status is not IncidentCandidateStatus.SOURCE_BACKED
            or self.event_id.startswith("news-candidate:")
            or (
                self.news_candidate_id is not None
                and self.provider_evidence_count is None
            )
        )


@dataclass(frozen=True, slots=True)
class DisasterIncidentCoverage:
    """Per-disaster retrieval result, separate from factual event claims."""

    disaster: Disaster
    state: IncidentCoverageState
    incident_count: int
    providers: tuple[str, ...]
    detail: str
    scan_complete: bool = True
    records_seen: int = 0
    truncated: bool = False

    def __post_init__(self) -> None:
        # Legacy projections also defaulted unavailable scans to complete.
        if self.state is IncidentCoverageState.UNAVAILABLE:
            object.__setattr__(self, "scan_complete", False)


@dataclass(frozen=True, slots=True)
class ActiveIncidentsSnapshot:
    """Bounded all-hazard incident list and its explicit coverage state."""

    retrieved_at: datetime
    incidents: tuple[ActiveIncident, ...]
    coverage: tuple[DisasterIncidentCoverage, ...]
    warnings: tuple[str, ...]
    observations: tuple[ActiveIncident, ...] = ()
    correlations: tuple[CompoundHazardCorrelation, ...] = ()
    snapshot_version: str | None = None
    next_cursor: str | None = None
    has_more: bool = False
    total_incident_count: int | None = None
    historical_limitations: tuple[str, ...] = ()
    refresh_state: Literal["fresh", "refreshing", "stale"] = "fresh"
    is_stale: bool = False


@dataclass(frozen=True, slots=True)
class IncidentRetrievalResult:
    incidents: tuple[ActiveIncident, ...]
    coverage: DisasterIncidentCoverage
    warnings: tuple[str, ...]
    observations: tuple[ActiveIncident, ...] = ()
    successful: bool = True
    retryable: bool = False
    provider_source_ids: tuple[str, ...] = ()
    provider_attempts: tuple[ProviderAttempt, ...] = ()
