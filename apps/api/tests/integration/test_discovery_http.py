import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from disaster_monitor.application.incidents.discovery_scan import DiscoveryScanService
from disaster_monitor.domain.discovery import (
    CollectionProgress,
    DiscoveryArticle,
    DiscoveryBatch,
    DiscoveryRun,
    ReportingInterval,
    assess_article,
    group_reports,
)
from disaster_monitor.domain.evidence_types import SourceReference
from disaster_monitor.infrastructure.operations.file_discovery_store import (
    FileDiscoveryStore,
)
from disaster_monitor.presentation.http.api import create_schema_app
from disaster_monitor.presentation.http.discovery_routes import scan_response

NOW = datetime(2026, 10, 17, 12, tzinfo=UTC)
PAIRED_PERIODS = "September 9–12 and September 24–29"


def test_scan_coverage_names_checked_acquisition_sources_without_article_worker():
    run = DiscoveryRun(
        str(uuid4()),
        ReportingInterval.at_start(30, NOW),
        successful_operations=3,
        collection=CollectionProgress(
            provider_requests=(
                ("bing-rss-discovery", 2),
                ("reliefweb-discovery", 1),
                ("wikipedia-citation-discovery", 1),
                ("publisher-articles", 5),
            )
        ),
    )
    response = scan_response(run)
    assert all(
        coverage.providers
        == [
            "bing-rss-discovery",
            "reliefweb-discovery",
            "wikipedia-citation-discovery",
        ]
        for coverage in response.snapshot.coverage
    )


@pytest.mark.parametrize(
    ("context", "role", "observed"),
    [
        ("Dự báo nhiều tuyến đường ở Quảng Ngãi có thể bị ngập sâu", "forecast", None),
        (
            "Dự báo nhiều tuyến đường ở Quảng Ngãi có thể bị ngập sâu",
            "forecast",
            "Nước sông Trà Khúc tràn bờ ở Quảng Ngãi",
        ),
        ("No flooding reported", "uncertain", "Floods destroy 500 homes"),
        ("No floods were observed in Riverton", "uncertain", "Flood kills 10 people"),
        ("Flooding has not been reported", "uncertain", "1,000 dead after floods"),
        ("Residents reported no flooding", "uncertain", "Floods leave 200 homeless"),
        ("What if floods leave 500 displaced?", "forecast", None),
        (
            "Floods may leave 500 displaced",
            "forecast",
            "Flash floods displace more than 500 families",
        ),
        ("Floods destroy 500 homes every year", "uncertain", None),
        ("Floods leave 500 displaced every year", "uncertain", None),
        ("Floods destroy 500 homes in 2018", "historical", None),
        ("Retrospective: Floods displaced 300 families", "historical", None),
        ("Looking back at floods that destroyed 300 homes", "historical", None),
        (f"{PAIRED_PERIODS} floods displaced 300 families", "historical", None),
        (f"Floods could displace 300 families on {PAIRED_PERIODS}", "forecast", None),
        ("Floods kill 10 people in 2029", "uncertain", None),
        ("If floods leave 500 displaced", "forecast", None),
        (
            "Floods in Riverton never killed 300 people",
            "uncertain",
            "Floods kill 10",
        ),
        (
            "No reports of 300 families displaced by floods",
            "uncertain",
            "Floods destroy twenty homes",
        ),
        (
            "Floods did not displace hundreds of families",
            "uncertain",
            "Floods displace hundreds of families",
        ),
        ("Floods could destroy 500 homes", "forecast", None),
        (
            "No families were displaced by floods",
            "uncertain",
            "Floods force 200 families to flee",
        ),
        (
            "No homes were damaged by floods",
            "uncertain",
            "Floods drive 200 people from their homes",
        ),
        (
            "No families were killed in floods",
            "uncertain",
            "Floods forced hundreds of residents to evacuate",
        ),
        ("Floods may force 200 families to flee", "forecast", None),
        (
            "Flood kills 0 people",
            "uncertain",
            "No flooding reported here but floods hit elsewhere",
        ),
    ],
)
def test_flood_context_remains_visible_without_inflating_incident_counts(
    context, role, observed
):
    interval = ReportingInterval.at_start(7, NOW)
    titles = [context, observed] if observed else [context]
    reports = []
    for i, title in enumerate(titles):
        source = SourceReference(
            "news", "Daily", title, f"https://daily.example/{i}", NOW, None, NOW
        )
        reports.append(
            assess_article(DiscoveryArticle(source, title, event_time=NOW), interval)
        )
    run = DiscoveryRun(
        str(uuid4()),
        interval,
        status="completed",
        reports=tuple(reports),
        events=group_reports(tuple(reports)),
        finished_at=NOW,
    )
    response = scan_response(run)
    snapshot = response.snapshot
    flood = next(c for c in snapshot.coverage if c.disaster.value == "flood")
    assert len(snapshot.incidents) == flood.records_seen == len(titles)
    unconfirmed = snapshot.incidents[0]
    assert unconfirmed.event_time is None and unconfirmed.event_time_basis == "unknown"
    account = unconfirmed.discovery_reports[0]
    assert account.mention_role == role
    if PAIRED_PERIODS in context:
        assert account.event_date_wording == PAIRED_PERIODS
        assert account.event_time is account.event_date_end is None
    else:
        assert account.event_time == NOW
    assert response.assessment_counts["events_with_onset"] == int(bool(observed))
    assert flood.incident_count == snapshot.total_incident_count == int(bool(observed))
    assert flood.state == ("events_found" if observed else "no_matching_records")
    assert response.associated_event_count == 0


def test_truncated_snapshot_cannot_claim_a_complete_empty_search():
    run = DiscoveryRun(
        str(uuid4()),
        ReportingInterval.at_start(1, NOW),
        status="completed",
        truncated=True,
    )
    for coverage in scan_response(run).snapshot.coverage:
        assert coverage.state == "degraded"
        assert coverage.truncated and not coverage.scan_complete


async def test_combined_episode_scope_survives_storage_and_http_projection(tmp_path):
    class Feed:
        source_id = "controlled"

        async def discover(self, *, interval):
            yield DiscoveryBatch(
                articles=(
                    DiscoveryArticle(
                        SourceReference(
                            "news",
                            "Public report",
                            "Flood and landslide response",
                            "https://reports.example/episode",
                            NOW,
                            None,
                            NOW,
                        ),
                        "Date of event\n\n30-09-2026\n\n"
                        "Floods and landslides hit Riverton Province.\n\n"
                        "A total of 25 deaths and 11 injuries were reported.",
                    ),
                ),
                successful_operations=1,
            )

    store = FileDiscoveryStore(tmp_path)
    service = DiscoveryScanService((Feed(),), store, clock=lambda: NOW)
    app = create_schema_app()
    app.state.dependencies = SimpleNamespace(discovery_scans=service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        started = (
            await client.post("/api/v1/discovery-scans", json={"reporting_days": 30})
        ).json()
        await service.wait(started["scan_id"])
        response = (
            await client.get(f"/api/v1/discovery-scans/{started['scan_id']}")
        ).json()
    incidents = response["snapshot"]["incidents"]
    assert {i["disaster"] for i in incidents} == {"flood", "landslide"}
    coverage = response["snapshot"]["coverage"]
    assert {
        c["disaster"]: c["records_seen"] for c in coverage if c["records_seen"]
    } == {"flood": 1, "landslide": 1}
    reports = [r for i in incidents for r in i["discovery_reports"]]
    assert all(r["claims"] == [] and r["fatality_evidence"] == [] for r in reports)
    accounts = {
        r["episode_account"]["account_id"]: r["episode_account"] for r in reports
    }
    assert len(accounts) == 1
    account = next(iter(accounts.values()))
    assert account["hazards"] == ["flood", "landslide"]
    assert account["event_time"] == "2026-09-30T00:00:00Z"
    assert {(c["category"], c["value"]) for c in account["claims"]} == {
        ("fatalities", "25"),
        ("injuries", "11"),
    }
    restored = await FileDiscoveryStore(tmp_path).read(started["scan_id"])
    assert (
        restored.events[0].reports[0].mention.episode_account.account_id
        == account["account_id"]
    )
    await service.aclose()


async def test_continue_http_retains_exact_interval_and_exposes_durable_progress(
    tmp_path,
):
    from disaster_monitor.application.incidents.resumable_discovery import (
        ResumableDiscovery,
    )
    from disaster_monitor.domain.collection import CollectionPage
    from disaster_monitor.infrastructure.operations.sqlite_collection import (
        SQLiteCollectionJournal,
    )

    class Provider:
        source_id = "controlled"
        queries = ("flood",)
        supports_time_filter = True
        supports_alternates = False

        async def fetch_page(self, partition):
            return CollectionPage(next_cursor="next" if not partition.cursor else None)

    class Reader:
        async def retrieve(self, lead):
            raise AssertionError("No lead retrieval expected")

    journal = SQLiteCollectionJournal(tmp_path / "jobs.sqlite")
    runtime = ResumableDiscovery(
        (Provider(),), Reader(), journal, clock=lambda: NOW, page_budget=1
    )
    service = DiscoveryScanService((), journal, collection=runtime)
    app = create_schema_app()
    app.state.dependencies = SimpleNamespace(discovery_scans=service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        started = await client.post(
            "/api/v1/discovery-scans", json={"reporting_days": 1}
        )
        assert started.status_code == 202
        body = started.json()
        await service.wait(body["scan_id"])
        before = (await client.get(f"/api/v1/discovery-scans/{body['scan_id']}")).json()
        assert before["collection"]["can_continue"]
        continued = await client.post(
            f"/api/v1/discovery-scans/{body['scan_id']}/continue"
        )
        assert continued.status_code == 202
        assert continued.json()["interval_start"] == body["interval_start"]
        assert continued.json()["interval_end"] == body["interval_end"]
        await service.wait(body["scan_id"])
        after = (await client.get(f"/api/v1/discovery-scans/{body['scan_id']}")).json()
        assert after["status"] == "completed"
        assert after["collection"]["pages_acquired"] == 2
    await service.aclose()


async def test_http_reprocessing_preserves_window_and_exposes_original_provenance(
    tmp_path,
):
    class Feed:
        source_id = "fixture"
        calls = 0

        async def discover(self, *, interval):
            self.calls += 1
            yield DiscoveryBatch(
                articles=(
                    DiscoveryArticle(
                        SourceReference(
                            "news",
                            "Daily",
                            "Flood response",
                            "https://fixture.example/report",
                            NOW,
                            None,
                            NOW,
                        ),
                        "Floods hit Riverton on Aug. 26. Two people died.",
                    ),
                ),
                successful_operations=1,
            )

    feed = Feed()
    service = DiscoveryScanService(
        (feed,), FileDiscoveryStore(tmp_path), clock=lambda: NOW
    )
    app = create_schema_app()
    app.state.dependencies = SimpleNamespace(discovery_scans=service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        started = (
            await client.post("/api/v1/discovery-scans", json={"reporting_days": 30})
        ).json()
        await service.wait(started["scan_id"])
        replay = await client.post(
            f"/api/v1/discovery-scans/{started['scan_id']}/reprocess"
        )
        assert replay.status_code == 202
        result = replay.json()
        assert result["status"] == "running"
        assert result["reprocessed_from"] == started["scan_id"]
        assert result["interval_start"] == started["interval_start"]
        assert result["interval_end"] == started["interval_end"]
        assert result["scan_id"] != started["scan_id"]
        await service.wait(result["scan_id"])
        result = (
            await client.get(f"/api/v1/discovery-scans/{result['scan_id']}")
        ).json()
        assert result["snapshot"]["incidents"][0]["event_time"].startswith("2026-08-26")
        assert feed.calls == 1
    await service.aclose()


async def test_multitopic_report_only_projects_hazard_linked_impact_sentences(tmp_path):
    class Feed:
        source_id = "fixture"

        async def discover(self, *, interval):
            yield DiscoveryBatch(
                articles=(
                    DiscoveryArticle(
                        source=SourceReference(
                            "open-news",
                            "Humanitarian source",
                            "Country humanitarian snapshot",
                            "https://fixture.example/snapshot",
                            NOW,
                            None,
                            NOW,
                        ),
                        text=(
                            "Drought displaced 200 people. "
                            "Violence killed dozens of people. "
                            "Cholera caused 17 deaths."
                        ),
                    ),
                ),
                successful_operations=1,
            )

    store = FileDiscoveryStore(tmp_path)
    service = DiscoveryScanService((Feed(),), store, clock=lambda: NOW)
    app = create_schema_app()
    app.state.dependencies = SimpleNamespace(discovery_scans=service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        started = await client.post(
            "/api/v1/discovery-scans", json={"reporting_days": 7}
        )
        identifier = started.json()["scan_id"]
        await service.wait(identifier)
        # A scan retained before the scope fix can contain obsolete extracted
        # fatality excerpts. Current projection must not revive those claims.
        run = await service.get(identifier)
        legacy_report = replace(
            run.reports[0], fatality_evidence=("Cholera caused 17 deaths.",)
        )
        await store.save(
            replace(
                run,
                reports=(legacy_report,),
                events=(replace(run.events[0], reports=(legacy_report,)),),
            )
        )
        result = (await client.get(f"/api/v1/discovery-scans/{identifier}")).json()
    report = result["snapshot"]["incidents"][0]["discovery_reports"][0]
    assert report["fatality_evidence"] == []
    assert result["assessment_counts"]["reports_with_fatality_evidence"] == 0
    assert [(claim["category"], claim["value"]) for claim in report["claims"]] == [
        ("displacement", "200")
    ]
    await service.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("wording", ["", " in early October"])
async def test_http_scan_retains_unlocated_reports_and_fixed_publication_window(
    tmp_path,
    wording,
):
    gate = asyncio.Event()

    class Feed:
        source_id = "fixture"

        async def discover(self, *, interval):
            await gate.wait()
            yield DiscoveryBatch(
                articles=(
                    DiscoveryArticle(
                        source=SourceReference(
                            "open-news",
                            "Fixture international news",
                            "Drought in Test Province",
                            "https://fixture.example/drought",
                            NOW,
                            None,
                            NOW,
                        ),
                        text=(
                            f"Floods hit Test Province{wording}. Two people died."
                            if wording
                            else "Officials report two people died."
                        ),
                        indexed_at=NOW,
                    ),
                ),
                successful_operations=1,
            )

    service = DiscoveryScanService(
        (Feed(),), FileDiscoveryStore(tmp_path), clock=lambda: NOW
    )
    app = create_schema_app()
    app.state.dependencies = SimpleNamespace(discovery_scans=service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for days in (1, 3, 7, 14, 30):
            response = await client.post(
                "/api/v1/discovery-scans", json={"reporting_days": days}
            )
            assert response.status_code == 202
            assert response.json()["status"] == "running"
            assert response.json()["reporting_days"] == days
        assert (
            await client.post("/api/v1/discovery-scans", json={"reporting_days": 2})
        ).status_code == 422
        gate.set()
        await service.wait(response.json()["scan_id"])
        result = (
            await client.get(f"/api/v1/discovery-scans/{response.json()['scan_id']}")
        ).json()
        assert result["status"] == "completed"
        assert result["interval_end"] == "2026-10-17T12:00:00Z"
        assert result["unlocated_count"] == 1
        incident = result["snapshot"]["incidents"][0]
        assert incident["event_id"].startswith(f"discovery:{result['scan_id']}:")
        assert incident["geometry"] is None
        assert incident["event_time"] is None
        assert incident["event_time_basis"] == "unknown"
        assert incident["verification_status"] == "provisional_news_detected"
        assert incident["discovery_reports"][0]["event_time"] is None
        if wording:
            assert incident["discovery_reports"][0]["event_date_precision"] == "unknown"
            assert (
                incident["discovery_reports"][0]["event_date_wording"]
                == "early October"
            )
        assert incident["discovery_reports"][0]["fatality_evidence"]
    await service.aclose()


@pytest.mark.parametrize("damage", ["malformed", "unattributed", "naive_time"])
async def test_damaged_saved_scan_reports_conflict_without_echoing_payload(
    tmp_path, damage
):
    scan_id = str(uuid4())
    path = tmp_path / f"{scan_id}.json"
    store = FileDiscoveryStore(tmp_path)
    await store.save(
        DiscoveryRun(scan_id, ReportingInterval.at_start(1, NOW), status="completed")
    )
    payload = json.loads(path.read_bytes())
    if damage == "malformed":
        payload["status"] = "private publisher text"
    elif damage == "naive_time":
        payload["finished_at"] = "2026-10-17T12:00:00"
    else:
        payload["events"] = [
            dict(
                event_id="missing",
                disaster="flood",
                location="Riverton",
                event_time=None,
                geometry=None,
                reports=[],
                independent_origins=0,
            )
        ]
    raw = json.dumps(payload).encode()
    path.write_bytes(raw)
    app = create_schema_app()
    service = DiscoveryScanService((), store)
    app.state.dependencies = SimpleNamespace(discovery_scans=service)
    url = f"/api/v1/discovery-scans/{scan_id}"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as client:
        for response in (await client.post(url + "/reprocess"), await client.get(url)):
            assert response.status_code == 409
            assert response.json() == {"detail": "Unreadable discovery projection."}
        assert (
            await client.get(f"/api/v1/discovery-scans/{uuid4()}")
        ).status_code == 404
    assert path.read_bytes() == raw


async def test_search_refusal_without_any_usable_page_reports_unavailable_coverage(
    tmp_path,
):
    from disaster_monitor.application.incidents.resumable_discovery import (
        ResumableDiscovery,
    )
    from disaster_monitor.domain.collection import CollectionProviderError
    from disaster_monitor.infrastructure.operations.sqlite_collection import (
        SQLiteCollectionJournal,
    )

    class Denied:
        source_id = "denied"
        queries = ("flood",)
        supports_time_filter = True
        supports_alternates = False

        async def fetch_page(self, partition):
            raise CollectionProviderError("access_refused", "HTTP 403")

    class Reader:
        async def retrieve(self, lead):
            raise AssertionError("No publisher should be contacted")

    journal = SQLiteCollectionJournal(tmp_path / "refused.sqlite")
    runtime = ResumableDiscovery((Denied(),), Reader(), journal, clock=lambda: NOW)
    service = DiscoveryScanService((), journal, collection=runtime)
    app = create_schema_app()
    app.state.dependencies = SimpleNamespace(discovery_scans=service)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            started = await client.post(
                "/api/v1/discovery-scans", json={"reporting_days": 1}
            )
            scan_id = started.json()["scan_id"]
            await service.wait(scan_id)
            result = (await client.get(f"/api/v1/discovery-scans/{scan_id}")).json()
        assert result["status"] == "incomplete"
        assert result["collection"]["searches_refused"] > 0
        assert result["collection"]["pages_acquired"] == 0
        assert not result["snapshot"]["incidents"]
        coverage = result["snapshot"]["coverage"]
        assert coverage and all(row["state"] == "unavailable" for row in coverage)
        assert all(not row["scan_complete"] for row in coverage)
        assert all("no search pages" in row["detail"].lower() for row in coverage)
    finally:
        await service.aclose()


@pytest.mark.parametrize("pages,pending", [(1, 0), (0, 1)])
def test_partial_or_pending_acquisition_avoids_an_outage_claim(pages, pending):
    run = DiscoveryRun(
        str(uuid4()),
        ReportingInterval.at_start(1, NOW),
        status="incomplete",
        failed_operations=1,
        collection=CollectionProgress(
            state="partial",
            searches_refused=1,
            pages_acquired=pages,
            searches_pending=pending,
            can_continue=bool(pending),
        ),
    )
    assert all(row.state == "degraded" for row in scan_response(run).snapshot.coverage)
