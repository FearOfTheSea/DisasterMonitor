"""Durable local repository for field reports and review history."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from disaster_monitor.domain.field_reports import (
    FieldCoordinate,
    FieldImportProvenance,
    FieldMediaLineage,
    FieldReportGeometry,
    FieldReportGeometryKind,
    FieldReportReview,
    FieldReportReviewDecision,
    FieldReportReviewState,
    LocationPrecision,
    OperatorObservation,
    UnverifiedFieldReport,
)
from disaster_monitor.infrastructure.field_reports.memory_store import (
    InMemoryFieldReportStore,
)
from disaster_monitor.infrastructure.private_files import (
    private_state_path,
    write_private_records,
)


class JsonFieldReportStore(InMemoryFieldReportStore):
    def __init__(self, path: Path, *, maximum_reports: int = 10_000) -> None:
        if maximum_reports <= 0:
            raise ValueError("Field-report capacity must be positive.")
        self._path = private_state_path(path)
        super().__init__()
        self._maximum_reports = maximum_reports
        self._load()

    def referenced_media_ids(self) -> frozenset[str]:
        return frozenset(
            media.media_id
            for report in self._reports.values()
            for media in report.media
        )

    def _load(self) -> None:
        if not self._path.is_file():
            return
        raw = json.loads(self._path.read_text(encoding="utf-8"))
        if raw.get("schema_version") != "field-report-store.v1":
            raise ValueError("Unsupported field-report store schema.")
        self._reports = {
            item["report_id"]: _report_from_dict(item)
            for item in raw.get("reports", [])
        }
        self._reviews = {}
        for item in raw.get("reviews", []):
            review = _review_from_dict(item)
            self._reviews.setdefault(review.report_id, []).append(review)
        self.operator_observations = {
            item["observation_id"]: _observation_from_dict(item)
            for item in raw.get("operator_observations", [])
        }

    def _persist_record(
        self,
        report: UnverifiedFieldReport,
        review: FieldReportReview | None = None,
        observation: OperatorObservation | None = None,
    ) -> None:
        reviews = self._reviews
        if review is not None:
            reviews = {
                **reviews,
                report.report_id: [*reviews.get(report.report_id, ()), review],
            }
        observations = self.operator_observations
        if observation is not None:
            observations = {**observations, observation.observation_id: observation}
        self._persist(
            {**self._reports, report.report_id: report}, reviews, observations
        )

    def _persist(
        self,
        reports: dict[str, UnverifiedFieldReport],
        reviews: dict[str, list[FieldReportReview]],
        observations: dict[str, OperatorObservation],
    ) -> None:
        write_private_records(
            self._path,
            "field-report-store.v1",
            reports=list(reports.values()),
            reviews=[review for history in reviews.values() for review in history],
            operator_observations=list(observations.values()),
        )


def _report_from_dict(raw: dict[str, Any]) -> UnverifiedFieldReport:
    geometry = raw["geometry"]
    provenance = raw.get("import_provenance")
    return UnverifiedFieldReport(
        report_id=raw["report_id"],
        report_type=raw["report_type"],
        text=raw["text"],
        captured_at=datetime.fromisoformat(raw["captured_at"]),
        source_created_at=datetime.fromisoformat(raw["source_created_at"]),
        received_at=datetime.fromisoformat(raw["received_at"]),
        submitter_channel=raw["submitter_channel"],
        geometry=FieldReportGeometry(
            kind=FieldReportGeometryKind(geometry["kind"]),
            coordinates=tuple(
                FieldCoordinate(**coordinate) for coordinate in geometry["coordinates"]
            ),
        ),
        location_precision=LocationPrecision(raw["location_precision"]),
        location_uncertainty_m=raw.get("location_uncertainty_m"),
        media=tuple(_media_from_dict(item) for item in raw.get("media", [])),
        import_provenance=(
            _provenance_from_dict(provenance) if provenance is not None else None
        ),
        review_state=FieldReportReviewState(raw["review_state"]),
        authority=raw["authority"],
        tags=tuple(raw.get("tags", [])),
        associated_event_id=raw.get("associated_event_id"),
        review_revision=raw.get("review_revision", 0),
    )


def _media_from_dict(raw: dict[str, Any]) -> FieldMediaLineage:
    return FieldMediaLineage(
        media_id=raw["media_id"],
        original_filename=raw["original_filename"],
        media_type=raw["media_type"],
        original_sha256=raw["original_sha256"],
        stored_sha256=raw["stored_sha256"],
        byte_length=raw["byte_length"],
        transformations=tuple(raw["transformations"]),
        retention_expires_at=datetime.fromisoformat(raw["retention_expires_at"]),
    )


def _provenance_from_dict(raw: dict[str, Any]) -> FieldImportProvenance:
    return FieldImportProvenance(
        import_id=raw["import_id"],
        source_system=raw["source_system"],
        source_record_id=raw["source_record_id"],
        imported_at=datetime.fromisoformat(raw["imported_at"]),
        reviewed_by=raw["reviewed_by"],
        field_mapping=tuple(tuple(item) for item in raw["field_mapping"]),
        external_verification=raw.get("external_verification"),
        verification_inherited=raw.get("verification_inherited", False),
    )


def _review_from_dict(raw: dict[str, Any]) -> FieldReportReview:
    return FieldReportReview(
        review_id=raw["review_id"],
        report_id=raw["report_id"],
        decision=FieldReportReviewDecision(raw["decision"]),
        reviewer_id=raw["reviewer_id"],
        rationale=raw["rationale"],
        reviewed_at=datetime.fromisoformat(raw["reviewed_at"]),
        event_id=raw.get("event_id"),
        authority_policy_id=raw.get("authority_policy_id"),
        revision=raw["revision"],
    )


def _observation_from_dict(raw: dict[str, Any]) -> OperatorObservation:
    return OperatorObservation(
        observation_id=raw["observation_id"],
        source_report_id=raw["source_report_id"],
        event_id=raw["event_id"],
        admitted_at=datetime.fromisoformat(raw["admitted_at"]),
        admitted_by=raw["admitted_by"],
        authority_policy_id=raw["authority_policy_id"],
        authority=raw["authority"],
    )
