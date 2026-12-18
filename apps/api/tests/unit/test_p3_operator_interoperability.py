import json
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import pytest

from disaster_monitor.application.field_reports.importers import (
    ExternalFieldMapping,
    FieldReportImportService,
    UshahidiMapper,
)
from disaster_monitor.application.interoperability.collaboration import (
    build_mapping_workflow_package,
)
from disaster_monitor.application.interoperability.evidence_packages import (
    EvidencePackageBuilder,
    EvidencePackageVerificationError,
    EvidencePackageVerifier,
)
from disaster_monitor.application.operator_workspace.service import (
    OperatorWorkspaceService,
)
from disaster_monitor.domain.field_reports import FieldReportReviewState
from disaster_monitor.infrastructure.operator_workspace.memory_store import (
    InMemoryOperatorWorkspaceStore,
)

NOW = datetime(2026, 9, 16, 8, tzinfo=UTC)


MAPPING = ExternalFieldMapping(
    "submission_id",
    "kind",
    "details",
    "when",
    "created",
    "latitude",
    "longitude",
    "verified",
)
CSV_TEXT = (
    "submission_id,kind,details,when,created,latitude,longitude,verified\n"
    "row-1,flooding,Water near bridge,2026-09-16T07:00:00Z,"
    "2026-09-16T07:05:00Z,21.0,106.0,true\n"
)


def test_kobo_odk_csv_import_requires_mapping_and_never_inherits_verification() -> None:
    service = FieldReportImportService(clock=lambda: NOW)
    result = service.import_csv(
        CSV_TEXT,
        source_system="kobotoolbox",
        reviewed_by="operator:local",
        mapping=MAPPING,
    )

    assert len(result.reports) == 1
    report = result.reports[0]
    assert report.review_state is FieldReportReviewState.PENDING_REVIEW
    assert report.authority == "unverified"
    assert report.import_provenance is not None
    assert report.import_provenance.reviewed_by == "operator:local"
    assert report.import_provenance.external_verification == "true"
    assert report.import_provenance.verification_inherited is False


def test_ushahidi_mapping_round_trips_as_unverified() -> None:
    mapper = UshahidiMapper(clock=lambda: NOW)
    imported = mapper.import_posts(
        {
            "results": [
                {
                    "id": 42,
                    "title": "Bridge access",
                    "content": "Road is reportedly blocked.",
                    "created": "2026-09-16T07:00:00Z",
                    "status": "published",
                    "categories": ["access"],
                    "geometry": {"type": "Point", "coordinates": [106, 21]},
                }
            ]
        },
        reviewed_by="operator:local",
    )
    exported = mapper.export_posts(imported.reports)

    assert imported.reports[0].authority == "unverified"
    assert exported["results"][0]["verification_status"] == (
        "unverified_by_disastermonitor"
    )
    assert exported["results"][0]["categories"] == ["access"]


async def test_notes_bookmarks_and_runbooks_are_explicitly_non_evidence() -> None:
    service = OperatorWorkspaceService(
        InMemoryOperatorWorkspaceStore(), clock=lambda: NOW
    )
    note = await service.add_note(
        incident_id="event-1",
        text="Call the regional desk before the next briefing.",
        tags=("handoff", "priority"),
    )
    bookmark = await service.add_bookmark(
        incident_id="event-1",
        target_type="source",
        target_id="source:snapshot-1",
        label="Latest situation report",
    )
    runbook = await service.create_runbook_template(
        name="Evidence review",
        steps=(
            "Inspect evidence finding:claim-1",
            "Record unresolved source gaps",
        ),
    )

    assert note.evidence is False
    assert bookmark.evidence is False
    assert runbook.autonomous_actions is False
    exported = await service.export_state(incident_id="event-1")
    assert exported["boundary"] == "non_evidence_operator_state"


def test_mapping_workflow_package_exports_aoi_without_creating_external_tasks() -> None:
    package = build_mapping_workflow_package(
        incident_id="event-1",
        aoi={
            "type": "Polygon",
            "coordinates": [[[106, 21], [107, 21], [107, 22], [106, 21]]],
        },
    )

    assert package.hot_tasking_manager_url.startswith("https://tasks.hotosm.org/")
    assert package.mapswipe_url.startswith("https://mapswipe.org/")
    assert package.external_task_created is False
    assert package.aoi_geojson["features"][0]["properties"]["incidentId"] == ("event-1")


def test_evidence_package_round_trip_verifies_checksums_and_stays_historical() -> None:
    builder = EvidencePackageBuilder(clock=lambda: NOW)
    archive = builder.build(
        incident_id="event-1",
        incident_snapshot={"event_id": "event-1", "status": "ongoing"},
        source_links=("https://example.test/source",),
        normalized_data={"claims": [{"id": "claim-1", "value": "5"}]},
        findings=({"finding_id": "finding-1"},),
        imagery_manifests=({"artifact_id": "image-1", "sha256": "a" * 64},),
        software_version="0.1.0",
        policy_versions=("evidence-reconciliation.v1",),
    )
    verified = EvidencePackageVerifier().verify(archive)

    assert verified.incident_id == "event-1"
    assert verified.external is True
    assert verified.historical is True
    assert verified.merge_into_live_state is False
    assert set(verified.verified_files) >= {
        "incident.json",
        "normalized-data.json",
        "findings.json",
        "imagery-manifests.json",
    }

    with pytest.raises(EvidencePackageVerificationError, match="checksum"):
        EvidencePackageVerifier().verify(_rewrite(archive, {"incident.json": b"{}"}))


def _package(*, event_id="event-1", padding=0):
    return EvidencePackageBuilder(clock=lambda: NOW).build(
        incident_id="event-1",
        incident_snapshot={"event_id": event_id},
        source_links=(),
        normalized_data={"padding": "x" * padding} if padding else {},
        findings=(),
        imagery_manifests=(),
        software_version="0.1.0",
        policy_versions=(),
    )


def _rewrite(archive, replacements):
    target = BytesIO()
    with ZipFile(BytesIO(archive)) as source, ZipFile(target, "w") as changed:
        files = {name: source.read(name) for name in source.namelist()}
        for name, content in (files | replacements).items():
            changed.writestr(name, content)
    return target.getvalue()


def _manifest(archive):
    with ZipFile(BytesIO(archive)) as package:
        return json.loads(package.read("manifest.json"))


def test_evidence_package_manifest_is_deterministic_json() -> None:
    archive = _package()
    assert archive == _package()
    manifest = _manifest(archive)
    assert manifest["schema_version"] == "disastermonitor-evidence-package.v1"
    assert manifest["classification"] == "bounded_incident_snapshot"


@pytest.mark.parametrize("event_id", ["event-2", "", 123, None])
def test_evidence_package_builder_rejects_inconsistent_incident_identity(event_id):
    with pytest.raises(ValueError, match="incident identity"):
        _package(event_id=event_id)


def test_evidence_package_rejects_undeclared_files_and_expansion_bombs() -> None:
    archive = _package(padding=100_000)
    with pytest.raises(EvidencePackageVerificationError, match="undeclared"):
        EvidencePackageVerifier().verify(_rewrite(archive, {"undeclared.json": b"{}"}))
    with pytest.raises(EvidencePackageVerificationError, match="expanded"):
        EvidencePackageVerifier(maximum_bytes=5_000).verify(archive)


@pytest.mark.parametrize(
    "replacement",
    [
        b"not-json",
        b'{"event_id":null}',
        b'{"count":NaN}',
        b'{"event_id":"other","event_id":"event-1"}',
    ],
)
def test_evidence_package_rejects_checksum_valid_invalid_payload(replacement):
    archive = _package()
    manifest = _manifest(archive)
    for item in manifest["files"]:
        if item["path"] == "incident.json":
            item.update(sha256=sha256(replacement).hexdigest(), bytes=len(replacement))
    changed = _rewrite(
        archive, {"manifest.json": json.dumps(manifest), "incident.json": replacement}
    )
    with pytest.raises(
        EvidencePackageVerificationError, match="JSON payload|incident identity"
    ):
        EvidencePackageVerifier().verify(changed)


def test_evidence_package_policy_requires_actual_booleans():
    archive = _package()
    manifest = _manifest(archive)
    manifest["import_policy"]["merge_into_live_state"] = 0
    with pytest.raises(EvidencePackageVerificationError, match="import boundary"):
        EvidencePackageVerifier().verify(
            _rewrite(archive, {"manifest.json": json.dumps(manifest)})
        )


@pytest.mark.parametrize(
    "bad",
    [
        {"geometry": {"type": "Point", "coordinates": []}},
        {"geometry": {"type": "Point", "coordinates": [106]}},
        {"geometry": {"type": "LineString", "coordinates": [106, 21]}},
        {"categories": "roads"},
        {"categories": None},
        {"id": {"nested": 1}},
        {"content": {"structured": True}},
        {"title": ["title"]},
        {"status": {"structured": True}},
        {"categories": ["access", 2]},
        {"created": "2026-09-16T09:00:00Z"},
    ],
)
def test_malformed_ushahidi_rows_do_not_claim_a_location_or_drop_valid_posts(bad):
    post = {
        "id": 1,
        "content": "Water near bridge",
        "created": "2026-09-16T07:00:00Z",
        "geometry": {"type": "Point", "coordinates": [106, 21]},
        "categories": ["access"],
    }
    result = UshahidiMapper(clock=lambda: NOW).import_posts(
        {"results": [{**post, "id": 2, **bad}, post]}, reviewed_by="operator"
    )
    assert len(result.rejected_rows) == 1
    (report,) = result.reports
    assert report.tags == ("access",)


def test_ushahidi_obeys_the_field_import_row_limit():
    with pytest.raises(ValueError, match="row limit"):
        UshahidiMapper(clock=lambda: NOW).import_posts(
            {"results": [{}] * 1001}, reviewed_by="operator"
        )


def test_nonpoint_geojson_cannot_use_properties_as_substitute_coordinates():
    mapping = ExternalFieldMapping(
        "id", "kind", "text", "captured", "created", "lat", "lon"
    )
    fields = {
        "id": "7",
        "kind": "access",
        "text": "Water near bridge",
        "created": "2026-09-16T07:00:00Z",
        "captured": "2026-09-16T07:00:00Z",
        "lat": 21,
        "lon": 106,
    }
    result = FieldReportImportService(clock=lambda: NOW).import_geojson(
        {
            "type": "FeatureCollection",
            "features": [{"type": "Feature", "properties": fields, "geometry": None}],
        },
        source_system="odk",
        mapping=mapping,
        reviewed_by="operator",
    )
    assert not result.reports
    assert len(result.rejected_rows) == 1


def _csv(content):
    return FieldReportImportService(clock=lambda: NOW).import_csv(
        content, source_system="odk", mapping=MAPPING, reviewed_by="operator"
    )


def test_csv_preserves_first_column_after_utf8_signature():
    assert len(_csv("\ufeff" + CSV_TEXT).reports) == 1


@pytest.mark.parametrize(
    "csv_text",
    [
        CSV_TEXT.replace("verified", "longitude"),
        CSV_TEXT.replace("true", '"unterminated'),
    ],
)
def test_ambiguous_or_malformed_csv_is_rejected(csv_text):
    with pytest.raises(ValueError, match="CSV"):
        _csv(csv_text)


def test_coordinate_mappings_cannot_overwrite_each_other_or_report_fields():
    for name in [MAPPING.latitude, MAPPING.text]:
        with pytest.raises(ValueError, match="coordinate"):
            replace(MAPPING, longitude=name)


def test_rejected_row_does_not_relabel_an_accepted_ushahidi_post():
    post = {
        "id": 42,
        "categories": ["access"],
        "created": "2026-09-16T07:00:00Z",
        "content": "Bridge closed",
        "geometry": {"type": "Point", "coordinates": [106, 21]},
    }
    result = UshahidiMapper(clock=lambda: NOW).import_posts(
        {"results": [post, {**post, "categories": ["storm"], "created": "bad"}]},
        reviewed_by="operator",
    )
    assert len(result.rejected_rows) == 1
    assert result.reports[0].tags == ("access",)
