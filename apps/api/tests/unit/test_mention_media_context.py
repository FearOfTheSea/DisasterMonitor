from dataclasses import replace
from datetime import UTC, datetime
from typing import cast

import pytest

from disaster_monitor.application.incidents.active_incidents import (
    ActiveIncidentsService,
)
from disaster_monitor.application.incidents.discovery_projection import (
    discovery_incident,
)
from disaster_monitor.application.incidents.evidence_context import (
    IncidentEvidenceContextReader,
)
from disaster_monitor.application.incidents.imagery_context import (
    ActiveIncidentImageryContextReader,
)
from disaster_monitor.application.ports.geography import CountryCatalog
from disaster_monitor.domain.disaster import ObservationKind
from disaster_monitor.domain.discovery import (
    DiscoveryArticle,
    ReportingInterval,
    assess_article,
    group_reports,
)
from disaster_monitor.domain.evidence_types import SourceReference


@pytest.mark.parametrize(
    ("text", "multi_event"),
    [
        ("Floods hit Riverton. Earthquakes struck Lakeview.", True),
        (
            "Floods hit Riverton on 26 August. "
            "Aid is responding in Lakeview. "
            "Medical teams provide treatment after the floods.",
            False,
        ),
    ],
)
async def test_original_article_url_reaches_media_without_changing_report_identity(
    text, multi_event
):
    now = datetime(2026, 10, 18, 12, tzinfo=UTC)
    source = SourceReference(
        "news",
        "Daily",
        "Regional update",
        "https://reliefweb.int/node/123",
        now,
        None,
        now,
    )
    article = DiscoveryArticle(
        source,
        text,
        original_url="https://www.nbcnews.com/story",
    )
    event = group_reports(
        (assess_article(article, ReportingInterval.at_start(7, now)),)
    )[0]
    incident = discovery_incident(
        event, now, scan_id="11111111-1111-4111-8111-111111111111"
    )

    context, imagery = await _contexts(incident)
    assert (imagery is None) == multi_event
    urls = tuple(s.canonical_url for s in context.media.collected_articles)
    assert urls == (source.canonical_url, article.original_url)
    assert context.media.multi_event_article_urls == (urls if multi_event else ())
    assert event.reports[0].article.source.canonical_url == source.canonical_url
    assert context.media.event_time_known is (not multi_event)


@pytest.mark.parametrize("indexed", [False, True])
async def test_forecasts_and_index_clocks_cannot_target_event_imagery(indexed):
    now = datetime(2026, 10, 18, 12, tzinfo=UTC)
    title = "Flood warning in Riverton"
    source = SourceReference(
        "news", "Daily", title, "https://daily.example/warning", now, None, now
    )
    article = DiscoveryArticle(source, title, event_time=now)
    (event,) = group_reports(
        (assess_article(article, ReportingInterval.at_start(1, now)),)
    )
    incident = discovery_incident(event, now, scan_id="test")
    if indexed:
        incident = replace(
            incident,
            discovery_event=None,
            source=replace(
                source,
                title="Flood hits Riverton",
                published_at=None,
                publication_precision="unknown",
            ),
            observation_kind=ObservationKind.ACQUISITION,
        )

    context, imagery = await _contexts(incident)
    assert not context.media.event_time_known
    assert imagery is None


async def _contexts(incident):
    class Incidents:
        async def lookup(self, identifier):
            return incident

    service = cast(ActiveIncidentsService, Incidents())
    media = IncidentEvidenceContextReader(service, cast(CountryCatalog, object()))
    imagery = ActiveIncidentImageryContextReader(service)
    return await media.read(incident.event_id), await imagery.get_imagery_context(
        incident.event_id
    )
