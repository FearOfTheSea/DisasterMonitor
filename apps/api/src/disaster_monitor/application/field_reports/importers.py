"""Explicit-mapping imports for KoboToolbox, ODK, and Ushahidi records."""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from hashlib import sha256
from itertools import islice
from typing import Any

from disaster_monitor.domain.field_reports import (
    FieldCoordinate,
    FieldImportProvenance,
    FieldMediaLineage,
    FieldReportGeometry,
    FieldReportGeometryKind,
    FieldReportReviewState,
    LocationPrecision,
    UnverifiedFieldReport,
)


@dataclass(frozen=True, slots=True)
class ExternalFieldMapping:
    external_id: str
    report_type: str
    text: str
    captured_at: str
    source_created_at: str
    latitude: str
    longitude: str
    external_verification: str | None = None

    def __post_init__(self) -> None:
        names = [name for _, name in self.pairs()]
        if any(not name.strip() for name in names):
            raise ValueError("Field imports require an explicit complete mapping.")
        if names.count(self.longitude) != 1 or names.count(self.latitude) != 1:
            raise ValueError("Field import coordinate columns must be distinct.")

    def pairs(self) -> tuple[tuple[str, str], ...]:
        return tuple(
            (field.name, str(getattr(self, field.name)))
            for field in fields(self)
            if getattr(self, field.name) is not None
        )


@dataclass(frozen=True, slots=True)
class FieldReportImportResult:
    import_id: str
    source_system: str
    reports: tuple[UnverifiedFieldReport, ...]
    rejected_rows: tuple[str, ...]


_MAXIMUM_ROWS = 1000


class FieldReportImportService:
    def __init__(
        self,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        maximum_rows: int = _MAXIMUM_ROWS,
    ) -> None:
        self._clock = clock
        self._maximum_rows = maximum_rows

    def import_csv(
        self,
        content: str,
        *,
        source_system: str,
        mapping: ExternalFieldMapping,
        reviewed_by: str,
        media_by_external_id: Mapping[str, tuple[FieldMediaLineage, ...]] | None = None,
    ) -> FieldReportImportResult:
        reader = csv.DictReader(
            io.StringIO(content.removeprefix("\ufeff"), newline=""), strict=True
        )
        try:
            headers = reader.fieldnames
            if not headers or len(headers) != len(set(headers)):
                raise ValueError("Field-report CSV requires unique column headers.")
            rows = list(islice(reader, self._maximum_rows + 1))
        except csv.Error as error:
            raise ValueError("Malformed field-report CSV.") from error
        return self._import_rows(
            rows,
            parse=_csv_row,
            source_system=source_system,
            mapping=mapping,
            reviewed_by=reviewed_by,
            media_by_external_id=media_by_external_id or {},
        )

    def import_geojson(
        self,
        document: Mapping[str, Any],
        *,
        source_system: str,
        mapping: ExternalFieldMapping,
        reviewed_by: str,
        media_by_external_id: Mapping[str, tuple[FieldMediaLineage, ...]] | None = None,
    ) -> FieldReportImportResult:
        features = document.get("features")
        if document.get("type") != "FeatureCollection" or not isinstance(
            features, list
        ):
            raise ValueError("Field-report GeoJSON must be a FeatureCollection.")
        return self._import_rows(
            features,
            parse=_geojson_row,
            source_system=source_system,
            mapping=mapping,
            reviewed_by=reviewed_by,
            media_by_external_id=media_by_external_id or {},
        )

    def _import_rows(
        self,
        rows: Sequence[object],
        *,
        parse: Callable[[object, ExternalFieldMapping], _Row],
        source_system: str,
        mapping: ExternalFieldMapping,
        reviewed_by: str,
        media_by_external_id: Mapping[str, tuple[FieldMediaLineage, ...]],
    ) -> FieldReportImportResult:
        if len(rows) > self._maximum_rows:
            raise ValueError("Field-report import exceeds the row limit.")
        if source_system.casefold() not in {"kobotoolbox", "odk", "ushahidi"}:
            raise ValueError("Unsupported field-report import source.")
        if not reviewed_by.strip():
            raise ValueError("Field-report imports require reviewer attribution.")
        imported_at = self._clock()
        digest = sha256(
            f"{source_system}|{imported_at.isoformat()}|{len(rows)}".encode()
        ).hexdigest()[:24]
        import_id = f"field-import:{digest}"
        field_mapping = mapping.pairs()
        reports: list[UnverifiedFieldReport] = []
        rejected: list[str] = []
        for index, raw in enumerate(rows, start=1):
            try:
                row, tags = parse(raw, mapping)
                external_id = _required(row, mapping.external_id)
                captured_at = _timestamp(_required(row, mapping.captured_at))
                source_created_at = _timestamp(
                    _required(row, mapping.source_created_at)
                )
                longitude = float(_required(row, mapping.longitude))
                latitude = float(_required(row, mapping.latitude))
                verification = (
                    _optional(row, mapping.external_verification)
                    if mapping.external_verification
                    else None
                )
                identity = sha256(
                    f"{source_system}|{external_id}".encode()
                ).hexdigest()[:24]
                report = UnverifiedFieldReport(
                    report_id=f"field-report:{identity}",
                    report_type=_required(row, mapping.report_type),
                    text=_required(row, mapping.text),
                    captured_at=captured_at,
                    source_created_at=source_created_at,
                    received_at=imported_at,
                    submitter_channel=f"import:{source_system.casefold()}",
                    geometry=FieldReportGeometry(
                        FieldReportGeometryKind.POINT,
                        (FieldCoordinate(longitude, latitude),),
                    ),
                    location_precision=LocationPrecision.APPROXIMATE,
                    location_uncertainty_m=1_000,
                    tags=tags,
                    media=media_by_external_id.get(external_id, ()),
                    import_provenance=FieldImportProvenance(
                        import_id=import_id,
                        source_system=source_system,
                        source_record_id=external_id,
                        imported_at=imported_at,
                        reviewed_by=reviewed_by.strip(),
                        field_mapping=field_mapping,
                        external_verification=verification,
                    ),
                    review_state=FieldReportReviewState.PENDING_REVIEW,
                )
                report.validate_capture_time()
                reports.append(report)
            except (TypeError, ValueError) as error:
                rejected.append(f"row {index}: {error}")
        return FieldReportImportResult(
            import_id, source_system, tuple(reports), tuple(rejected)
        )


class UshahidiMapper:
    def __init__(
        self, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._clock = clock

    def import_posts(
        self, document: Mapping[str, Any], *, reviewed_by: str
    ) -> FieldReportImportResult:
        raw_results = document.get("results")
        if not isinstance(raw_results, list):
            raise ValueError("Ushahidi import requires a results list.")
        return FieldReportImportService(clock=self._clock)._import_rows(
            raw_results,
            parse=_ushahidi_row,
            source_system="ushahidi",
            mapping=ExternalFieldMapping(
                external_id="id",
                report_type="kind",
                text="text",
                captured_at="captured",
                source_created_at="created",
                latitude="latitude",
                longitude="longitude",
                external_verification="verification",
            ),
            reviewed_by=reviewed_by,
            media_by_external_id={},
        )

    def export_posts(
        self, reports: tuple[UnverifiedFieldReport, ...]
    ) -> dict[str, object]:
        return {
            "results": [
                {
                    "id": report.report_id,
                    "title": report.report_type,
                    "content": report.text,
                    "created": report.source_created_at.isoformat(),
                    "verification_status": "unverified_by_disastermonitor",
                    "categories": list(report.tags or (report.report_type,)),
                    "geometry": {
                        "type": "Point",
                        "coordinates": [
                            report.geometry.centroid.longitude,
                            report.geometry.centroid.latitude,
                        ],
                    },
                }
                for report in reports
            ]
        }


_Row = tuple[Mapping[str, object], tuple[str, ...]]


def _csv_row(raw: object, _: ExternalFieldMapping) -> _Row:
    if not isinstance(raw, dict) or None in raw:
        raise ValueError("unexpected CSV columns")
    return raw, ()


def _geojson_row(raw: object, mapping: ExternalFieldMapping) -> _Row:
    if (
        not isinstance(raw, dict)
        or raw.get("type") != "Feature"
        or not isinstance(raw.get("properties"), dict)
    ):
        raise ValueError("expected a GeoJSON Feature with properties")
    point = _point(raw.get("geometry"))
    return {
        **raw["properties"],
        mapping.longitude: point.longitude,
        mapping.latitude: point.latitude,
    }, ()


def _ushahidi_row(raw: object, _: ExternalFieldMapping) -> _Row:
    if not isinstance(raw, dict):
        raise ValueError("expected an Ushahidi post")
    categories = raw.get("categories", [])
    if not isinstance(categories, list) or not all(
        isinstance(item, str) for item in categories
    ):
        raise ValueError("expected a list of category names")
    tags = tuple(item.strip() for item in categories if item.strip())
    point = _point(raw.get("geometry"))
    text = " — ".join(
        part for field in ("title", "content") if (part := _optional(raw, field))
    )
    return {
        "id": raw.get("id"),
        "kind": tags[0] if tags else "ushahidi_report",
        "text": text,
        "captured": raw.get("created"),
        "created": raw.get("created"),
        "longitude": point.longitude,
        "latitude": point.latitude,
        "verification": raw.get("status"),
    }, tags


def _point(geometry: object) -> FieldCoordinate:
    if not isinstance(geometry, dict) or geometry.get("type") != "Point":
        raise ValueError("Field imports require a point geometry.")
    return FieldCoordinate.from_geojson(geometry.get("coordinates"))


def _required(row: Mapping[str, object], field: str) -> str:
    value = row.get(field)
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError(f"missing or invalid mapped field {field}")
    result = str(value).strip()
    if not result:
        raise ValueError(f"missing mapped field {field}")
    return result


def _optional(row: Mapping[str, object], field: str) -> str | None:
    value = row.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"invalid mapped field {field}")
    return value.strip() or None


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("mapped timestamps must include a timezone")
    return parsed
