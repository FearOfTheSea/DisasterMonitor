import asyncio
import base64
from datetime import UTC, datetime

import httpx
import pytest

from disaster_monitor.application.field_reports.media_privacy import (
    FieldMediaPrivacyService,
)
from disaster_monitor.application.field_reports.service import FieldReportService
from disaster_monitor.application.humanitarian.context import HumanitarianContextService
from disaster_monitor.application.operator_workspace.service import (
    OperatorWorkspaceService,
)
from disaster_monitor.application.ports.operator_identity import (
    TrustedOperatorIdentityPolicy,
)
from disaster_monitor.infrastructure.field_reports.filesystem_media_store import (
    FilesystemFieldMediaStore,
)
from disaster_monitor.infrastructure.field_reports.memory_store import (
    InMemoryFieldReportStore,
)
from disaster_monitor.infrastructure.operator_workspace.memory_store import (
    InMemoryOperatorWorkspaceStore,
)
from disaster_monitor.presentation.http.api import create_http_app
from disaster_monitor.presentation.http.field_report_routes import (
    get_field_report_service,
    get_humanitarian_context_service,
    get_operator_workspace_service,
)
from disaster_monitor.presentation.http.operator_identity import (
    get_trusted_operator_identity_policy,
)

NOW = datetime(2026, 9, 16, 8, tzinfo=UTC)
OPERATOR_HEADERS = {"x-test-operator": "operator:local"}


class ExistingIncidentVerifier:
    async def exists(self, event_id: str) -> bool:
        return event_id == "event-1"


@pytest.fixture
def app(tmp_path):
    result = create_http_app(title="test")
    field_reports = FieldReportService(
        InMemoryFieldReportStore(),
        clock=lambda: NOW,
        privacy=FieldMediaPrivacyService(clock=lambda: NOW),
        media_store=FilesystemFieldMediaStore(tmp_path / "media"),
        event_verifier=ExistingIncidentVerifier(),
    )
    operator_workspace = OperatorWorkspaceService(
        InMemoryOperatorWorkspaceStore(), clock=lambda: NOW
    )
    result.dependency_overrides[get_field_report_service] = lambda: field_reports
    result.dependency_overrides[get_operator_workspace_service] = lambda: (
        operator_workspace
    )
    result.dependency_overrides[get_humanitarian_context_service] = lambda: (
        HumanitarianContextService(clock=lambda: NOW)
    )
    result.dependency_overrides[get_trusted_operator_identity_policy] = lambda: (
        TrustedOperatorIdentityPolicy(enabled=True, header_name="x-test-operator")
    )
    return result


def report_body(**overrides):
    return {
        "report_type": "flooding",
        "text": "Water is visible over the marked road.",
        "captured_at": "2026-09-16T07:45:00Z",
        "source_created_at": "2026-09-16T07:50:00Z",
        "submitter_channel": "operator-form",
        "geometry": {"type": "Point", "coordinates": [106.0, 21.0]},
        "location_precision": "approximate",
        "location_uncertainty_m": 100,
        **overrides,
    }


def attachment(filename, content):
    return {
        "filename": filename,
        "media_type": "image/png" if filename.endswith(".png") else "image/jpeg",
        "content_base64": base64.b64encode(content).decode(),
    }


def client_for(app):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


async def test_operator_submits_and_reviews_unverified_field_report(app) -> None:
    async with client_for(app) as client:
        response = await client.post(
            "/api/v1/field-reports",
            json=report_body(),
        )
        assert response.status_code == 201
        report = response.json()
        assert report["authority"] == "unverified"
        assert report["review_state"] == "pending_review"

        queued = await client.get("/api/v1/field-reports")
        assert queued.status_code == 200
        assert queued.json()[0]["report_id"] == report["report_id"]

        reviewed = await client.post(
            f"/api/v1/field-reports/{report['report_id']}/reviews",
            headers=OPERATOR_HEADERS,
            json={
                "decision": "associate_to_event",
                "rationale": "Time and location overlap the selected event.",
                "event_id": "event-1",
            },
        )
        assert reviewed.status_code == 200
        assert reviewed.json()["report"]["review_state"] == "associated"
        assert reviewed.json()["operator_observation"] is None


async def test_review_requires_trusted_identity_and_existing_event(app) -> None:
    async with client_for(app) as client:
        submitted = await client.post(
            "/api/v1/field-reports",
            json=report_body(text="Water covers the road."),
        )
        report_id = submitted.json()["report_id"]
        path = f"/api/v1/field-reports/{report_id}/reviews"
        review = {
            "decision": "admit_operator_observation",
            "rationale": "Verified against the source record.",
            "event_id": "event-1",
            "authority_policy_id": "operator-observation-admission.v1",
        }
        assert (await client.post(path, json=review)).status_code == 401
        assert (
            await client.post(
                path,
                headers=OPERATOR_HEADERS,
                json={**review, "reviewer_id": "forged"},
            )
        ).status_code == 422
        assert (
            await client.post(
                path,
                headers=OPERATOR_HEADERS,
                json={**review, "event_id": "missing"},
            )
        ).status_code == 404
        assert (
            await client.post(
                path,
                headers=OPERATOR_HEADERS,
                json={**review, "authority_policy_id": "  "},
            )
        ).status_code == 422
        admitted = await client.post(path, headers=OPERATOR_HEADERS, json=review)
        assert admitted.status_code == 200
        assert admitted.json()["review"]["reviewer_id"] == "operator:local"


async def test_field_report_attachment_is_sanitized_before_persistence(app) -> None:
    jpeg = b"\xff\xd8\xff\xe1\x00\x12Exif\x00\x00GPS SECRET\xff\xd9"
    async with client_for(app) as client:
        response = await client.post(
            "/api/v1/field-reports",
            json=report_body(
                report_type="access",
                text="A road obstruction was reported.",
                attachments=[attachment("road.jpg", jpeg)],
            ),
        )
    assert response.status_code == 201
    assert response.json()["media"][0]["transformations"][0] == (
        "stripped-jpeg-app1-exif"
    )


async def test_rejected_report_does_not_leave_media(app, tmp_path) -> None:
    png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x00IEND\xaeB\x60\x82"
    async with client_for(app) as client:
        response = await client.post(
            "/api/v1/field-reports",
            json=report_body(
                text="Contact person@example.test about flooding.",
                attachments=[attachment("road.png", png)],
            ),
        )
    assert response.status_code == 422
    assert not tuple((tmp_path / "media").rglob("*.bin"))


async def test_exact_retry_returns_existing_report_and_conflicting_retry_is_rejected(
    app,
) -> None:
    body = report_body(text="Water covers the lower road.")
    async with client_for(app) as client:
        first = await client.post("/api/v1/field-reports", json=body)
        retry = await client.post("/api/v1/field-reports", json=body)
        conflict = await client.post(
            "/api/v1/field-reports",
            json={**body, "location_uncertainty_m": 200},
        )
    assert first.status_code == 201
    assert retry.status_code == 200
    assert retry.json() == first.json()
    assert conflict.status_code == 409


async def test_field_report_body_limit_rejects_oversized_requests(app) -> None:
    async with client_for(app) as client:
        response = await client.post(
            "/api/v1/field-reports/imports",
            content=b"x" * (52 * 1024 * 1024 + 1),
        )
    assert response.status_code == 413


async def test_operator_workspace_routes_label_notes_as_non_evidence(app) -> None:
    async with client_for(app) as client:
        response = await client.post(
            "/api/v1/operator-workspace/notes",
            json={
                "incident_id": "event-1",
                "text": "Confirm source revision before briefing.",
                "tags": ["briefing"],
            },
        )
        assert response.status_code == 201
        assert response.json()["evidence"] is False

        exported = await client.get(
            "/api/v1/operator-workspace", params={"incident_id": "event-1"}
        )
        assert exported.status_code == 200
        assert exported.json()["boundary"] == "non_evidence_operator_state"


async def test_case_notebook_routes_keep_research_out_of_evidence(app) -> None:
    async with client_for(app) as client:
        created = await client.post(
            "/api/v1/operator-workspace/notebooks",
            json={
                "title": "Flood chronology review",
                "created_by": "operator:local",
                "incident_ids": ["event-1"],
            },
        )
        assert created.status_code == 201
        assert created.json()["evidence"] is False
        notebook_id = created.json()["notebook_id"]

        entry = await client.post(
            f"/api/v1/operator-workspace/notebooks/{notebook_id}/entries",
            json={
                "kind": "source_snapshot",
                "title": "Initial bulletin",
                "content": "Pinned for later comparison.",
                "reference_id": "snapshot:one",
                "created_by": "operator:local",
            },
        )
        assert entry.status_code == 201
        assert entry.json()["evidence"] is False
        assert entry.json()["alters_canonical_state"] is False

        entries = await client.get(
            f"/api/v1/operator-workspace/notebooks/{notebook_id}/entries"
        )
        assert entries.status_code == 200
        assert entries.json()[0]["reference_id"] == "snapshot:one"

        missing = await client.get(
            "/api/v1/operator-workspace/notebooks/missing/entries"
        )
        assert missing.status_code == 404


async def test_reviewed_kobo_import_preserves_mapping_and_sanitized_media(app) -> None:
    png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x00IEND\xaeB\x60\x82"
    async with client_for(app) as client:
        response = await client.post(
            "/api/v1/field-reports/imports",
            headers=OPERATOR_HEADERS,
            json={
                "source_system": "kobotoolbox",
                "format": "csv",
                "content": (
                    "id,kind,details,captured,created,lat,lon,verified\n"
                    "row-1,flooding,Water near bridge,2026-09-15T07:00:00Z,"
                    "2026-09-15T07:05:00Z,21.0,106.0,true\n"
                ),
                "mapping": {
                    "external_id": "id",
                    "report_type": "kind",
                    "text": "details",
                    "captured_at": "captured",
                    "source_created_at": "created",
                    "latitude": "lat",
                    "longitude": "lon",
                    "external_verification": "verified",
                },
                "media_packages": [
                    {
                        "external_id": "row-1",
                        "filename": "field.png",
                        "media_type": "image/png",
                        "content_base64": base64.b64encode(png).decode(),
                    }
                ],
            },
        )

        assert response.status_code == 201
        imported = response.json()["reports"][0]
        assert imported["authority"] == "unverified"
        assert imported["import_provenance"]["reviewed_by"] == "operator:local"
        assert imported["import_provenance"]["verification_inherited"] is False
        assert imported["media"][0]["transformations"][0] == (
            "verified-no-png-metadata"
        )

        exported = await client.get("/api/v1/field-reports/ushahidi-export")
        assert exported.status_code == 200
        assert exported.json()["results"][0]["verification_status"] == (
            "unverified_by_disastermonitor"
        )


RING = [[105, 21], [106, 21], [106, 22], [105, 21]]


@pytest.mark.parametrize(
    "coordinates",
    [
        [RING, RING],
        [[*RING[:2], None, *RING[2:]]],
        [[*RING[:2], [None, 21], *RING[2:]]],
        [[*RING[:2], [True, 21], *RING[2:]]],
        [[*RING[:2], [10**400, 21], *RING[2:]]],
        [[[1, 1], [2, 2], [3, 3], [1, 1]]],
    ],
)
async def test_invalid_polygon_is_not_repaired_or_stored(app, coordinates):
    async with client_for(app) as client:
        response = await client.post(
            "/api/v1/field-reports",
            json=report_body(geometry={"type": "Polygon", "coordinates": coordinates}),
        )
        assert response.status_code == 422
        assert (await client.get("/api/v1/field-reports")).json() == []


async def test_report_polygon_retains_every_coordinate_in_order(app):
    async with client_for(app) as client:
        response = await client.post(
            "/api/v1/field-reports",
            json=report_body(geometry={"type": "Polygon", "coordinates": [RING]}),
        )
    assert response.status_code == 201
    assert response.json()["geometry"]["coordinates"] == [
        {"longitude": x, "latitude": y} for x, y in RING
    ]


async def test_conflicting_import_does_not_overwrite_or_partially_insert(app):
    post = {
        "id": 12,
        "content": "Water near bridge",
        "created": "2026-09-16T07:00:00Z",
        "geometry": {"type": "Point", "coordinates": [106, 21]},
    }
    async with client_for(app) as client:
        for rows, status in [
            ([post, post], 409),
            ([post], 201),
            ([{**post, "id": 13}, {**post, "content": "Different report"}], 409),
        ]:
            response = await client.post(
                "/api/v1/field-reports/imports",
                headers=OPERATOR_HEADERS,
                json={
                    "format": "ushahidi",
                    "source_system": "ushahidi",
                    "content": {"results": rows},
                },
            )
            assert response.status_code == status
        (saved,) = (await client.get("/api/v1/field-reports")).json()
        assert saved["text"] == post["content"]


@pytest.mark.parametrize(
    "changes",
    [
        {"captured_at": "2026-09-16T08:00:01Z"},
        {"location_uncertainty_m": True},
    ],
)
async def test_report_rejects_impossible_measurements(app, changes):
    async with client_for(app) as client:
        result = await client.post("/api/v1/field-reports", json=report_body(**changes))
        assert result.status_code == 422
        assert (await client.get("/api/v1/field-reports")).json() == []


async def test_competing_reviews_preserve_one_revision(app, monkeypatch):
    barrier = asyncio.Barrier(2)

    async def verify(self, event_id):
        await barrier.wait()
        return True

    monkeypatch.setattr(ExistingIncidentVerifier, "exists", verify)
    async with client_for(app) as client:
        created = await client.post("/api/v1/field-reports", json=report_body())
        path = f"/api/v1/field-reports/{created.json()['report_id']}/reviews"
        review = {
            "decision": "associate_to_event",
            "rationale": "Location verified.",
            "event_id": "event-1",
        }
        async with asyncio.timeout(5):
            responses = await asyncio.gather(
                *(
                    client.post(path, json=review, headers=OPERATOR_HEADERS)
                    for _ in range(2)
                )
            )
        assert sorted(response.status_code for response in responses) == [200, 409]
        assert (await client.get("/api/v1/field-reports")).json()[0][
            "review_revision"
        ] == 1


async def test_ushahidi_import_cannot_silently_change_source_system(app):
    async with client_for(app) as client:
        result = await client.post(
            "/api/v1/field-reports/imports",
            headers=OPERATOR_HEADERS,
            json={
                "source_system": "odk",
                "format": "ushahidi",
                "content": {"results": []},
            },
        )
        assert result.status_code == 422


async def test_evidence_download_handles_international_incident_ids(app):
    incident_id = 'Hà Nội/洪水"'
    async with client_for(app) as client:
        exported = await client.post(
            "/api/v1/evidence-packages",
            json={
                "incident_id": incident_id,
                "incident_snapshot": {"event_id": incident_id},
                "normalized_data": {},
                "software_version": "1",
            },
        )
        assert exported.status_code == 200
        assert exported.headers["content-disposition"].isascii()
        assert "/" not in exported.headers["content-disposition"]
        verified = await client.post(
            "/api/v1/evidence-packages/verify",
            json={"content_base64": base64.b64encode(exported.content).decode()},
        )
        assert verified.json()["incident_id"] == incident_id
