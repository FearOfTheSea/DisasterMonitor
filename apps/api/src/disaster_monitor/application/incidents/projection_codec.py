"""Stable JSON encoding for the durable worldwide incident projection."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from datetime import datetime
from typing import Any, cast

from disaster_monitor.application.evidence.event_policies import (
    CompoundHazardCorrelation,
    CompoundHazardRelationship,
)
from disaster_monitor.application.incidents.country_association import (
    CountryAssociationBasis,
    IncidentCountryAssociation,
)
from disaster_monitor.application.incidents.models import (
    ActiveIncident,
    ActiveIncidentsSnapshot,
    DisasterIncidentCoverage,
    IncidentCoverageState,
)
from disaster_monitor.application.ports.incident_projection import (
    IncidentProjectionRecord,
)
from disaster_monitor.domain.disaster import (
    Disaster,
    EventTimePrecision,
    IncidentActivityStatus,
    ObservationKind,
    ProviderTier,
    SourceAuthority,
)
from disaster_monitor.domain.incident_watch_documents import (
    document_identifier,
    document_identifiers,
    document_time,
    incident_evidence_document,
    incident_evidence_from_document,
)
from disaster_monitor.domain.news import (
    IncidentCandidateStatus,
    IncidentDetectionTimeline,
)


def version_snapshot(
    snapshot: ActiveIncidentsSnapshot, previous: ActiveIncidentsSnapshot | None
) -> ActiveIncidentsSnapshot:
    """Bind cursors to the complete published content, including stale coverage."""
    payload = snapshot_to_projection(snapshot, created_at=snapshot.retrieved_at)
    digest = hashlib.sha256(payload.payload_json.encode()).hexdigest()[:24]
    # Both repositories order equal retrieval timestamps by descending ID.
    # Preserve the revision on replay and advance it only for a correction.
    revision = 0
    if previous and previous.retrieved_at == snapshot.retrieved_at:
        match = re.fullmatch(
            r"incident-snapshot:v2:(\d{12}):([0-9a-f]{24})",
            previous.snapshot_version or "",
        )
        if match:
            revision = int(match[1]) + (match[2] != digest)
    return replace(
        snapshot, snapshot_version=f"incident-snapshot:v2:{revision:012d}:{digest}"
    )


def snapshot_to_projection(
    snapshot: ActiveIncidentsSnapshot, *, created_at: datetime
) -> IncidentProjectionRecord:
    version = snapshot.snapshot_version
    if version is None:
        raise ValueError("A durable incident projection requires a snapshot version.")
    payload = {
        "retrieved_at": snapshot.retrieved_at.isoformat(),
        "refresh_state": snapshot.refresh_state,
        "is_stale": snapshot.is_stale,
        "incidents": [_incident_document(item) for item in snapshot.incidents],
        "observations": [_incident_document(item) for item in snapshot.observations],
        "coverage": [_coverage_document(item) for item in snapshot.coverage],
        "warnings": list(snapshot.warnings),
        "correlations": [_correlation_document(item) for item in snapshot.correlations],
        "snapshot_version": version,
        "total_incident_count": snapshot.total_incident_count,
        "historical_limitations": list(snapshot.historical_limitations),
    }
    return IncidentProjectionRecord(
        projection_id=version,
        snapshot_version=version,
        retrieved_at=snapshot.retrieved_at,
        created_at=created_at,
        payload_json=json.dumps(payload, sort_keys=True, separators=(",", ":")),
    )


def projection_to_snapshot(
    projection: IncidentProjectionRecord,
) -> ActiveIncidentsSnapshot:
    try:
        payload = _mapping(json.loads(projection.payload_json))
        retrieved = document_time(payload["retrieved_at"])
        if retrieved != projection.retrieved_at:
            raise ValueError("Projection payload and row timestamps differ.")
        if "incidents" not in payload or "coverage" not in payload:
            raise ValueError("Projection is missing incidents or coverage.")
        stale = _flag(payload.get("is_stale", False))
        incidents = tuple(
            _incident_from_document(item) for item in _list(payload, "incidents")
        )
        observations = tuple(
            _incident_from_document(item) for item in _list(payload, "observations")
        )
        coverage = tuple(
            _coverage_from_document(item) for item in _list(payload, "coverage")
        )
        correlations = tuple(
            _correlation_from_document(item) for item in _list(payload, "correlations")
        )
        version = str(payload["snapshot_version"])
        if version != projection.snapshot_version:
            raise ValueError("Projection payload and row versions differ.")
        total = payload.get("total_incident_count")
        return ActiveIncidentsSnapshot(
            retrieved_at=retrieved,
            refresh_state="refreshing"
            if payload.get("refresh_state") == "refreshing"
            else "stale"
            if stale
            else "fresh",
            is_stale=stale,
            incidents=incidents,
            observations=observations,
            coverage=coverage,
            warnings=tuple(str(item) for item in _list(payload, "warnings")),
            correlations=correlations,
            snapshot_version=version,
            total_incident_count=(_count(total) if total is not None else None),
            historical_limitations=tuple(
                str(item) for item in payload.get("historical_limitations", [])
            ),
        )
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError) as error:
        raise ValueError("The durable incident projection is invalid.") from error


def _incident_document(value: ActiveIncident) -> dict[str, object]:
    return {
        "event_id": value.event_id,
        "physical_event_id": value.physical_event_id,
        "disaster": value.disaster.value,
        "country": (
            {
                "country_code": value.country.country_code,
                "country_name": value.country.country_name,
                "basis": value.country.basis.value,
                "distance_km": value.country.distance_km,
            }
            if value.country is not None
            else None
        ),
        "location": value.location,
        "event_time": value.event_time.isoformat(),
        "event_time_end": _optional_time(value.event_time_end),
        "event_time_precision": value.event_time_precision.value,
        **incident_evidence_document(
            value.source, value.evidence_sources, value.geometry, value.measurements
        ),
        "provider_evidence_count": value.provider_evidence_count,
        "news_candidate_id": value.news_candidate_id,
        "provider_ids": list(value.provider_ids),
        "lineage_ids": list(value.lineage_ids),
        "provider_tier": value.provider_tier.value,
        "source_authority": value.source_authority.value,
        "observation_kind": value.observation_kind.value,
        "activity_status": value.activity_status.value,
        "last_meaningful_change_at": _optional_time(value.last_meaningful_change_at),
        "verification_status": value.verification_status.value,
        "detection": {
            "news_break_at": _optional_time(value.detection.news_break_at),
            "first_observed_at": _optional_time(value.detection.first_observed_at),
            "candidate_created_at": _optional_time(
                value.detection.candidate_created_at
            ),
            "verified_at": _optional_time(value.detection.verified_at),
            "monitor_visible_at": _optional_time(value.detection.monitor_visible_at),
            "assistant_ready_at": _optional_time(value.detection.assistant_ready_at),
        },
    }


def _incident_from_document(value: object) -> ActiveIncident:
    item = _mapping(value)
    source, evidence_sources, geometry, measurements = incident_evidence_from_document(
        item
    )
    provider_count = item.get("provider_evidence_count")
    if provider_count is not None and _count(provider_count) > len(evidence_sources):
        raise ValueError("Provider evidence exceeds retained sources.")
    country_value = item.get("country")
    country = None
    if country_value is not None:
        country_item = _mapping(country_value)
        country = IncidentCountryAssociation(
            country_code=str(country_item["country_code"]),
            country_name=str(country_item["country_name"]),
            basis=CountryAssociationBasis(str(country_item["basis"])),
            distance_km=(
                float(country_item["distance_km"])
                if country_item.get("distance_km") is not None
                else None
            ),
        )
    detection_item = _mapping(item.get("detection", {}))
    return ActiveIncident(
        event_id=document_identifier(item["event_id"]),
        physical_event_id=(
            document_identifier(item["physical_event_id"])
            if item.get("physical_event_id") is not None
            else None
        ),
        disaster=Disaster(str(item["disaster"])),
        country=country,
        location=str(item["location"]),
        event_time=document_time(item["event_time"]),
        event_time_end=_optional_datetime(item.get("event_time_end")),
        event_time_precision=EventTimePrecision(
            str(item.get("event_time_precision", EventTimePrecision.EXACT))
        ),
        geometry=geometry,
        measurements=measurements,
        provider_ids=document_identifiers(item.get("provider_ids", [])),
        lineage_ids=document_identifiers(item.get("lineage_ids", [])),
        provider_tier=ProviderTier(str(item["provider_tier"])),
        source_authority=SourceAuthority(str(item["source_authority"])),
        source=source,
        evidence_sources=evidence_sources,
        provider_evidence_count=provider_count,
        news_candidate_id=(
            document_identifier(item["news_candidate_id"])
            if item.get("news_candidate_id") is not None
            else None
        ),
        observation_kind=ObservationKind(str(item["observation_kind"])),
        activity_status=IncidentActivityStatus(str(item["activity_status"])),
        last_meaningful_change_at=_optional_datetime(
            item.get("last_meaningful_change_at")
        ),
        verification_status=IncidentCandidateStatus(
            str(item.get("verification_status", IncidentCandidateStatus.SOURCE_BACKED))
        ),
        detection=IncidentDetectionTimeline(
            news_break_at=_optional_datetime(detection_item.get("news_break_at")),
            first_observed_at=_optional_datetime(
                detection_item.get("first_observed_at")
            ),
            candidate_created_at=_optional_datetime(
                detection_item.get("candidate_created_at")
            ),
            verified_at=_optional_datetime(detection_item.get("verified_at")),
            monitor_visible_at=_optional_datetime(
                detection_item.get("monitor_visible_at")
            ),
            assistant_ready_at=_optional_datetime(
                detection_item.get("assistant_ready_at")
            ),
        ),
    )


def _optional_time(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _optional_datetime(value: object) -> datetime | None:
    return document_time(value) if value is not None else None


def _count(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("Projection counts must be non-negative integers.")
    return value


def _flag(value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError("Projection flags must be booleans.")
    return value


def _coverage_document(value: DisasterIncidentCoverage) -> dict[str, object]:
    return {
        "disaster": value.disaster.value,
        "state": value.state.value,
        "incident_count": value.incident_count,
        "providers": list(value.providers),
        "detail": value.detail,
        "scan_complete": value.scan_complete,
        "records_seen": value.records_seen,
        "truncated": value.truncated,
    }


def _coverage_from_document(value: object) -> DisasterIncidentCoverage:
    item = _mapping(value)
    return DisasterIncidentCoverage(
        disaster=Disaster(str(item["disaster"])),
        state=IncidentCoverageState(str(item["state"])),
        incident_count=_count(item["incident_count"]),
        providers=tuple(str(entry) for entry in _list(item, "providers")),
        detail=str(item["detail"]),
        scan_complete=_flag(item.get("scan_complete", True)),
        records_seen=_count(item.get("records_seen", 0)),
        truncated=_flag(item.get("truncated", False)),
    )


def _correlation_document(value: CompoundHazardCorrelation) -> dict[str, object]:
    return {
        "correlation_id": value.correlation_id,
        "rule_id": value.rule_id,
        "relationship": value.relationship.value,
        "first_event_id": value.first_event_id,
        "first_physical_event_id": value.first_physical_event_id,
        "first_disaster": value.first_disaster.value,
        "second_event_id": value.second_event_id,
        "second_physical_event_id": value.second_physical_event_id,
        "second_disaster": value.second_disaster.value,
        "distance_km": value.distance_km,
        "time_delta_seconds": value.time_delta_seconds,
        "source_ids": list(value.source_ids),
        "summary": value.summary,
        "limitation": value.limitation,
    }


def _correlation_from_document(value: object) -> CompoundHazardCorrelation:
    item = _mapping(value)
    return CompoundHazardCorrelation(
        correlation_id=str(item["correlation_id"]),
        rule_id=str(item["rule_id"]),
        relationship=CompoundHazardRelationship(str(item["relationship"])),
        first_event_id=document_identifier(item["first_event_id"]),
        first_physical_event_id=(
            document_identifier(item["first_physical_event_id"])
            if item.get("first_physical_event_id") is not None
            else None
        ),
        first_disaster=Disaster(str(item["first_disaster"])),
        second_event_id=document_identifier(item["second_event_id"]),
        second_physical_event_id=(
            document_identifier(item["second_physical_event_id"])
            if item.get("second_physical_event_id") is not None
            else None
        ),
        second_disaster=Disaster(str(item["second_disaster"])),
        distance_km=float(item["distance_km"]),
        time_delta_seconds=int(item["time_delta_seconds"]),
        source_ids=document_identifiers(item.get("source_ids", [])),
        summary=str(item["summary"]),
        limitation=str(item["limitation"]),
    )


def _mapping(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Projection document values must be objects.")
    return cast(dict[str, Any], value)


def _list(value: dict[str, Any], key: str) -> list[object]:
    items = value.get(key, [])
    if not isinstance(items, list):
        raise ValueError(f"Projection field {key!r} must be a list.")
    return items
