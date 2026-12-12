"""Versioned time windows and freshness language for ground imagery."""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import StrEnum

from disaster_monitor.application.ground_imagery.models import (
    AgeClass,
    RoleWindow,
    TemporalPlan,
)
from disaster_monitor.domain.disaster import Disaster, IncidentActivityStatus
from disaster_monitor.domain.imagery.observations import (
    CaptureInterval,
    ImpactOnset,
    Sensor,
    TemporalRole,
)

__all__ = [
    "CaptureRelation",
    "POLICY_VERSION",
    "build_temporal_plan",
    "classify_capture",
    "classify_freshness",
    "watch_check_interval",
]

POLICY_VERSION = "sentinel-ground-view-v1"


class CaptureRelation(StrEnum):
    """Temporal relation to the bounded onset interval."""

    DEFINITELY_PRE_EVENT = "definitely_pre_event"
    DEFINITELY_AFTER_ONSET = "definitely_after_onset"
    ONSET_OVERLAP_OR_UNCERTAIN = "onset_overlap_or_uncertain"
    ONSET_UNKNOWN = "onset_unknown"


def build_temporal_plan(
    *,
    onset: ImpactOnset | None,
    reference_time: datetime,
    disaster: Disaster,
    activity_status: IncidentActivityStatus = IncidentActivityStatus.UNKNOWN,
    impact_end: datetime | None = None,
    recovery_anchor: datetime | None = None,
    policy_version: str = POLICY_VERSION,
) -> TemporalPlan:
    """Build bounded S1/S2 windows without using publication timestamps."""
    _require_aware(reference_time, "reference_time")
    if impact_end is not None:
        _require_aware(impact_end, "impact_end")
    if recovery_anchor is not None:
        _require_aware(recovery_anchor, "recovery_anchor")
    windows: list[RoleWindow] = []

    if onset is not None:
        for sensor, initial_days, expanded_days in (
            (Sensor.SENTINEL_2, 30, 90),
            (Sensor.SENTINEL_1, 24, 72),
        ):
            windows.append(
                RoleWindow(
                    TemporalRole.PRE_EVENT_REFERENCE,
                    sensor,
                    onset.earliest - timedelta(days=initial_days),
                    onset.earliest,
                    onset.earliest - timedelta(days=expanded_days),
                    onset.earliest,
                )
            )
        first_start = onset.latest
        windows.extend(
            RoleWindow(
                TemporalRole.FIRST_USEFUL_AFTER_ONSET,
                sensor,
                first_start,
                min(first_start + timedelta(days=14), reference_time),
                first_start,
                min(first_start + timedelta(days=30), reference_time),
            )
            for sensor in Sensor
        )
        for sensor in Sensor:
            windows.append(
                RoleWindow(
                    TemporalRole.LATEST_USEFUL,
                    sensor,
                    max(reference_time - timedelta(days=14), onset.latest),
                    reference_time,
                    max(reference_time - timedelta(days=30), onset.latest),
                    reference_time,
                )
            )
    else:
        for sensor in Sensor:
            latest_start = reference_time - timedelta(days=14)
            windows.extend(
                (
                    RoleWindow(
                        TemporalRole.LATEST_USEFUL,
                        sensor,
                        latest_start,
                        reference_time,
                        reference_time - timedelta(days=30),
                        reference_time,
                    ),
                    RoleWindow(
                        TemporalRole.EARLIER_REFERENCE,
                        sensor,
                        reference_time - timedelta(days=44),
                        latest_start,
                        reference_time - timedelta(days=74),
                        latest_start,
                    ),
                )
            )

    if (impact_end is not None or recovery_anchor is not None) and onset is not None:
        anchor = recovery_anchor or impact_end
        assert anchor is not None
        for sensor in Sensor:
            start = max(anchor - timedelta(days=3), onset.latest)
            end = min(anchor + timedelta(days=3), reference_time)
            windows.append(
                RoleWindow(
                    TemporalRole.RECOVERY_CHECKPOINT,
                    sensor,
                    start,
                    end,
                    start,
                    end,
                )
            )

    return TemporalPlan(
        reference_time=reference_time,
        onset=onset,
        impact_end=impact_end,
        policy_version=policy_version,
        windows=tuple(windows),
        recovery_anchor=recovery_anchor or impact_end,
    )


def classify_capture(
    capture: CaptureInterval, onset: ImpactOnset | None
) -> CaptureRelation:
    if onset is None:
        return CaptureRelation.ONSET_UNKNOWN
    if capture.end < onset.earliest:
        return CaptureRelation.DEFINITELY_PRE_EVENT
    if capture.start >= onset.latest:
        return CaptureRelation.DEFINITELY_AFTER_ONSET
    return CaptureRelation.ONSET_OVERLAP_OR_UNCERTAIN


def classify_freshness(
    capture: CaptureInterval,
    reference_time: datetime,
    disaster: Disaster,
) -> AgeClass:
    """Classify age using capture end, not provider publication or retrieval."""
    _require_aware(reference_time, "reference_time")
    age = reference_time - capture.end
    if age < timedelta(0):
        return AgeClass.HISTORICAL
    if disaster in {
        Disaster.FLOOD,
        Disaster.WILDFIRE,
        Disaster.TROPICAL_CYCLONE,
        Disaster.VOLCANIC_ERUPTION,
    }:
        if age <= timedelta(hours=48):
            return AgeClass.RECENT
        if age <= timedelta(days=7):
            return AgeClass.AGING
    else:
        if age <= timedelta(days=7):
            return AgeClass.RECENT
        if age <= timedelta(days=30):
            return AgeClass.AGING
    return AgeClass.OLDER_CONTEXT


def watch_check_interval(
    created_at: datetime,
    now: datetime,
    source_reported_ended: bool = False,
) -> timedelta | None:
    """Return the policy cadence, or ``None`` after the ended-event stop date."""
    _require_aware(created_at, "created_at")
    _require_aware(now, "now")
    elapsed = now - created_at
    if elapsed < timedelta(0):
        raise ValueError("A watch cannot be checked before it was created.")
    if source_reported_ended:
        return timedelta(hours=24) if elapsed <= timedelta(days=30) else None
    if elapsed <= timedelta(hours=72):
        return timedelta(hours=1)
    if elapsed <= timedelta(days=14):
        return timedelta(hours=3)
    if elapsed <= timedelta(days=30):
        return timedelta(hours=12)
    return timedelta(hours=24)


def _require_aware(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware.")
