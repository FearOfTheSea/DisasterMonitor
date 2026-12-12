"""Stable application records for one event-focused imagery request."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from disaster_monitor.application.ports.ground_imagery.rendering import ImageryGrid
from disaster_monitor.domain.disaster import Disaster
from disaster_monitor.domain.imagery.observations import (
    ImpactOnset,
    Observation,
    Sensor,
    TemporalRole,
)
from disaster_monitor.domain.imagery.regions import (
    ImageryRegionVersion,
    MultiPolygon,
    RegionEvidence,
)


class GroundImageryRequestState(StrEnum):
    """Aggregate state; sensor and role gaps remain in the detail records."""

    QUEUED = "queued"
    RESOLVING = "resolving"
    SEARCHING = "searching"
    ASSESSING = "assessing"
    READY = "ready"
    PARTIAL = "partial"
    NEEDS_REGION = "needs_region"
    FAILED = "failed"
    CANCELLED = "cancelled"


class RegionResolutionState(StrEnum):
    """Outcome of selecting a geographic subject for imagery."""

    RESOLVED = "resolved"
    AMBIGUOUS = "ambiguous"
    NEEDS_REGION = "needs_region"


@dataclass(frozen=True, slots=True)
class RegionResolution:
    """Region result plus selectable alternatives and honest diagnostics."""

    state: RegionResolutionState
    region: ImageryRegionVersion | None
    alternatives: tuple[RegionEvidence, ...] = ()
    warnings: tuple[str, ...] = ()
    reason_code: str | None = None


class AgeClass(StrEnum):
    """Operator-facing freshness class, always accompanied by exact age."""

    RECENT = "recent"
    AGING = "aging"
    OLDER_CONTEXT = "older_context"
    HISTORICAL = "historical"


@dataclass(frozen=True, slots=True)
class RoleWindow:
    """Initial and bounded expansion window for one sensor role."""

    role: TemporalRole
    sensor: Sensor
    start: datetime
    end: datetime
    expanded_start: datetime
    expanded_end: datetime

    def __post_init__(self) -> None:
        timestamps = (
            self.start,
            self.end,
            self.expanded_start,
            self.expanded_end,
        )
        if any(
            value.tzinfo is None or value.utcoffset() is None for value in timestamps
        ):
            raise ValueError("Imagery role windows must use timezone-aware timestamps.")
        if self.expanded_start > self.start or self.expanded_end < self.end:
            raise ValueError(
                "An expanded imagery window must contain its initial window."
            )

    @property
    def is_empty(self) -> bool:
        return self.end < self.start


@dataclass(frozen=True, slots=True)
class TemporalPlan:
    """Immutable temporal plan bound to a reference time and policy version."""

    reference_time: datetime
    onset: ImpactOnset | None
    impact_end: datetime | None
    policy_version: str
    windows: tuple[RoleWindow, ...]
    recovery_anchor: datetime | None = None

    def __post_init__(self) -> None:
        if (
            self.reference_time.tzinfo is None
            or self.reference_time.utcoffset() is None
        ):
            raise ValueError("The imagery reference time must be timezone-aware.")
        if self.impact_end is not None and (
            self.impact_end.tzinfo is None or self.impact_end.utcoffset() is None
        ):
            raise ValueError("The imagery impact end must be timezone-aware.")
        if not self.policy_version.strip():
            raise ValueError("A temporal plan requires a policy version.")

    def window_for(
        self,
        role: TemporalRole,
        *,
        sensor: Sensor | None = None,
        expanded: bool = False,
    ) -> RoleWindow:
        matches = [
            window
            for window in self.windows
            if window.role is role and (sensor is None or window.sensor is sensor)
        ]
        if not matches:
            raise KeyError(f"No temporal window exists for {role.value}.")
        window = matches[0]
        if not expanded:
            return window
        return RoleWindow(
            role=window.role,
            sensor=window.sensor,
            start=window.expanded_start,
            end=window.expanded_end,
            expanded_start=window.expanded_start,
            expanded_end=window.expanded_end,
        )

    def label_for(self, role: TemporalRole) -> str:
        if self.onset is None and role in {
            TemporalRole.LATEST_USEFUL,
            TemporalRole.EARLIER_REFERENCE,
        }:
            return (
                "Latest observation"
                if role is TemporalRole.LATEST_USEFUL
                else "Earlier observation"
            )
        return {
            TemporalRole.PRE_EVENT_REFERENCE: "Before event",
            TemporalRole.FIRST_USEFUL_AFTER_ONSET: "First observation after impact",
            TemporalRole.LATEST_USEFUL: "Latest useful observation",
            TemporalRole.EARLIER_REFERENCE: "Earlier observation",
            TemporalRole.RECOVERY_CHECKPOINT: "Recovery checkpoint",
        }[role]


class SelectionReason(StrEnum):
    """Stable reason codes for selection and availability gaps."""

    SELECTED = "selected"
    OPERATOR_SELECTED = "operator_selected"
    NO_ACQUISITION = "no_acquisition"
    NO_RECENT_OBSERVATION = "no_recent_observation"
    OBSCURED = "obscured"
    PARTIAL_COVERAGE = "partial_coverage"
    CATALOG_SCAN_TRUNCATED = "catalog_scan_truncated"
    QUALITY_SEARCH_INCOMPLETE = "quality_search_incomplete"
    QUALITY_UNASSESSED = "quality_unassessed"
    NOT_RENDERABLE_YET = "not_renderable_yet"
    NO_COMPARABLE_BASELINE = "no_comparable_baseline"
    ONSET_UNKNOWN = "onset_unknown"


@dataclass(frozen=True, slots=True)
class GroundImagerySelection:
    """One role outcome, including an explicit missing/limited reason."""

    role: TemporalRole
    observation: Observation | None
    reason: SelectionReason
    explanation: str
    age_class: AgeClass | None = None
    alternatives: tuple[Observation, ...] = ()

    @property
    def has_observation(self) -> bool:
        return self.observation is not None


@dataclass(frozen=True, slots=True)
class SensorSelection:
    """All selected roles for one sensor, independent of the other sensor."""

    sensor: Sensor
    selections: tuple[GroundImagerySelection, ...]

    def for_role(self, role: TemporalRole | str) -> GroundImagerySelection:
        role_value = TemporalRole(role)
        for selection in self.selections:
            if selection.role is role_value:
                return selection
        raise KeyError(role_value.value)

    @property
    def has_observation(self) -> bool:
        return any(item.has_observation for item in self.selections)

    @property
    def partial_failure_reason(self) -> SelectionReason | None:
        reasons = [item.reason for item in self.selections if not item.has_observation]
        return reasons[0] if reasons else None


@dataclass(frozen=True, slots=True)
class SelectionResult:
    """Independent S1/S2 outcomes bound to one temporal plan."""

    plan: TemporalPlan
    sensors: tuple[SensorSelection, ...]

    def for_sensor(self, sensor: Sensor) -> SensorSelection:
        for selection in self.sensors:
            if selection.sensor is sensor:
                return selection
        raise KeyError(sensor.value)


@dataclass(frozen=True, slots=True)
class GroundImageryObservationPage:
    observations: tuple[Observation, ...]
    next_cursor: str | None
    total: int


@dataclass(frozen=True, slots=True)
class GroundImageryRequestInput:
    incident_id: str
    reference_time: datetime
    sensors: tuple[Sensor, ...] = (Sensor.SENTINEL_1, Sensor.SENTINEL_2)
    user_region: MultiPolygon | None = None
    context_margin_km: float | None = None
    fallback_radius_km: float | None = None
    owner_scope: str = "local"
    idempotency_key: str | None = None
    refresh_if_stale: bool = False
    onset_override: ImpactOnset | None = None

    def __post_init__(self) -> None:
        if not self.incident_id.strip() or not self.owner_scope.strip():
            raise ValueError("An imagery request requires incident and owner scope.")
        if (
            self.reference_time.tzinfo is None
            or self.reference_time.utcoffset() is None
        ):
            raise ValueError(
                "An imagery request reference time must be timezone-aware."
            )
        if not self.sensors or len(set(self.sensors)) != len(self.sensors):
            raise ValueError("An imagery request requires unique sensors.")
        if any(not isinstance(sensor, Sensor) for sensor in self.sensors):
            raise ValueError("The imagery request contains an unsupported sensor.")
        if self.idempotency_key is not None and not self.idempotency_key.strip():
            raise ValueError("An imagery idempotency key must not be empty.")


@dataclass(frozen=True, slots=True)
class SensorSearchStatus:
    sensor: Sensor
    scanned_count: int
    scan_complete: bool
    next_cursor: str | None = None
    failure_code: str | None = None
    failure_detail: str | None = None

    def __post_init__(self) -> None:
        if self.scanned_count < 0:
            raise ValueError("A catalog scan count cannot be negative.")


@dataclass(frozen=True, slots=True)
class ImageryArtifactReference:
    """Immutable artifact metadata bound to a request selection and grid."""

    artifact_id: str
    selection_id: str
    sensor: Sensor
    role: TemporalRole
    output_kind: str
    content_type: str
    storage_key: str
    byte_count: int
    sha256: str
    source_product_ids: tuple[str, ...]
    grid: ImageryGrid
    created_at: datetime
    observation: Observation | None = None

    def __post_init__(self) -> None:
        if (
            not self.artifact_id.strip()
            or not self.selection_id.strip()
            or not self.output_kind.strip()
            or not self.storage_key.strip()
            or not self.sha256.strip()
        ):
            raise ValueError("An imagery artifact requires stable identity metadata.")
        if self.byte_count < 1 or not self.source_product_ids:
            raise ValueError("An imagery artifact requires bounded content provenance.")
        if self.created_at.tzinfo is None or self.created_at.utcoffset() is None:
            raise ValueError("Imagery artifact timestamps must be timezone-aware.")


@dataclass(frozen=True, slots=True)
class ImageryPreparationFailure:
    """Latest failure and recovery for one immutable preparation, with attempt count."""

    request_version: int
    selection_id: str
    artifact_id: str
    failed_at: datetime
    recovered_at: datetime | None = None
    failure_count: int = 1

    def __post_init__(self) -> None:
        if self.request_version < 1 or self.failure_count < 1:
            raise ValueError("Preparation failure version and count must be positive.")
        if not self.selection_id.strip() or not self.artifact_id.strip():
            raise ValueError("Preparation failures require immutable target identity.")
        for value in (self.failed_at, self.recovered_at):
            if value is not None and value.utcoffset() is None:
                raise ValueError("Preparation failure clocks must be timezone-aware.")
        if self.recovered_at is not None and self.recovered_at < self.failed_at:
            raise ValueError("Preparation recovery cannot precede its failure.")


@dataclass(frozen=True, slots=True)
class GroundImageryRequest:
    request_id: str
    request_version: int
    incident_id: str
    disaster: Disaster
    reference_time: datetime
    requested_sensors: tuple[Sensor, ...]
    region_resolution: RegionResolution
    temporal_plan: TemporalPlan
    candidates: tuple[Observation, ...]
    search_status: tuple[SensorSearchStatus, ...]
    selection: SelectionResult | None
    state: GroundImageryRequestState
    reason_codes: tuple[str, ...]
    created_at: datetime
    updated_at: datetime
    owner_scope: str = "local"
    watch_enabled: bool = False
    watch_interval_seconds: int | None = None
    next_check_at: datetime | None = None
    artifacts: tuple[ImageryArtifactReference, ...] = ()
    preparation_failures: tuple[ImageryPreparationFailure, ...] = ()
    preparation_failure_scope_unknown: bool = False

    def __post_init__(self) -> None:
        if not self.request_id.strip() or self.request_version < 1:
            raise ValueError(
                "An imagery request requires a positive versioned identity."
            )
        for value in (self.reference_time, self.created_at, self.updated_at):
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError("Imagery request timestamps must be timezone-aware.")
        if self.updated_at < self.created_at:
            raise ValueError("An imagery request cannot be updated before creation.")

    def observations_for(self, sensor: Sensor | None = None) -> tuple[Observation, ...]:
        if sensor is None:
            return self.candidates
        return tuple(item for item in self.candidates if item.sensor is sensor)

    def selected_observation(
        self, sensor: Sensor, role: TemporalRole
    ) -> Observation | None:
        if self.selection is None:
            return None
        return self.selection.for_sensor(sensor).for_role(role).observation
