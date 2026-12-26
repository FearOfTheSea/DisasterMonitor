"""Saved incident inspection and exports must describe the same retained reports."""

import json
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

from disaster_monitor.application.evidence.provenance_graph import (
    ProvenanceGraphBuilder,
)
from disaster_monitor.application.incidents.active_incidents import (
    ActiveIncidentsService,
)
from disaster_monitor.application.incidents.discovery_projection import (
    discovery_incident,
)
from disaster_monitor.application.sources.provider_registry import ProviderRegistry
from disaster_monitor.domain.discovery import (
    DiscoveryArticle,
    DiscoveryRun,
    ReportingInterval,
    assess_article,
    group_reports,
)
from disaster_monitor.domain.evidence_types import SourceReference
from disaster_monitor.infrastructure.geography.static_country_catalog import (
    StaticCountryCatalog,
)
from disaster_monitor.infrastructure.operations.file_discovery_store import (
    FileDiscoveryStore,
)
from disaster_monitor.presentation.http.api import create_schema_app

NOW = datetime(2026, 10, 20, tzinfo=UTC)


def _saved():
    interval = ReportingInterval.at_start(30, NOW)
    first = SourceReference(
        "news",
        "Daily",
        "Flood in Riverton",
        "https://news.example/flood",
        NOW,
        None,
        NOW,
    )
    second = replace(
        first, title="Roads & bridges", canonical_url="https://news.example/roads"
    )
    reports = tuple(
        assess_article(
            DiscoveryArticle(
                source, "Floods hit Riverton on 14 October. Two people died."
            ),
            interval,
        )
        for source in (first, second)
    )
    event = replace(group_reports(reports)[0], reports=reports, event_time=None)
    return DiscoveryRun(
        "11111111-1111-4111-8111-111111111111",
        interval,
        "incomplete",
        reports,
        (event,),
        finished_at=NOW,
        issues=("Publisher <offline>",),
        failed_operations=1,
        successful_operations=1,
    )


def test_distinct_articles_from_one_provider_have_distinct_stable_provenance():
    run = _saved()
    row = discovery_incident(run.events[0], NOW, scan_id=run.scan_id)
    build = ProvenanceGraphBuilder().for_incident
    graph = build(row)
    assert graph.nodes[0].kind.value == "report_claim"
    assert len({n.node_id for n in graph.nodes}) == len(graph.nodes) == 4
    assert len({e.edge_id for e in graph.edges}) == len(graph.edges) == 3
    assert build(replace(row, evidence_sources=row.evidence_sources[::-1])) == graph


@pytest.mark.asyncio
async def test_saved_exports_preserve_sources_gaps_and_scope_without_live_lookup(
    tmp_path,
):
    run = _saved()
    event = run.events[0]
    store = FileDiscoveryStore(tmp_path)
    await store.save(run)
    service = ActiveIncidentsService(
        ProviderRegistry(()),
        country_catalog=StaticCountryCatalog(),
        discovery_store=store,
    )
    app = create_schema_app()
    app.state.dependencies = SimpleNamespace(active_incidents=service)
    prefix = "/api/v1/incidents/"
    ref = f"discovery:{run.scan_id}:{event.event_id}"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        detail = (await client.get(prefix + ref)).json()
        assert detail["location"] == "Riverton"
        legacy = await client.get(prefix + event.event_id + "/why")
        assert legacy.status_code == 200
        assert legacy.json()["event_id"] == ref
        other = replace(
            run,
            scan_id="22222222-2222-4222-8222-222222222222",
            events=(replace(event, location="Another district"),),
        )
        await store.save(other)
        for suffix in ("brief.html", "provenance", "why"):
            ambiguous = await client.get(f"{prefix}{event.event_id}/{suffix}")
            assert ambiguous.status_code == 409
            missing = await client.get(f"{prefix}{ref}-missing/{suffix}")
            assert missing.status_code == 404
        brief = await client.get(prefix + ref + "/brief.html")
        assert brief.status_code == 200
        assert "Riverton" in brief.text and "Another district" not in brief.text
        assert "Publisher &lt;offline&gt;" in brief.text
        assert "degraded" in brief.text and "unverified" in brief.text
        assert "<dt>Occurrence</dt><dd>Unknown</dd>" in brief.text
        assert "Roads &amp; bridges" in brief.text
        assert "Provisional news report" in brief.text
        graph = (await client.get(prefix + ref + "/provenance")).json()
        trace = (await client.get(prefix + ref + "/why")).json()
        assert trace["graph_id"] == graph["graph_id"]
        assert trace["event_id"] == ref
        for article in run.reports:
            url = article.article.source.canonical_url
            assert url in brief.text
            assert url in {node["reference"] for node in graph["nodes"]}
            assert url in {
                node["reference"]
                for node in json.loads(trace["model_context"])["nodes"]
            }
