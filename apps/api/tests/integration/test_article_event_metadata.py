import json
from datetime import UTC, datetime

import pytest

from disaster_monitor.infrastructure.news.discovery_parser import (
    parse_discovery_article,
)
from disaster_monitor.infrastructure.news.reliefweb_discovery import _article

NOW = datetime(2026, 10, 18, 12, tzinfo=UTC)


def parse_html(html):
    return parse_discovery_article(
        html,
        url="https://news.example/a",
        title="Regional update",
        publisher="Daily",
        retrieved_at=NOW,
        indexed_at=None,
    )


def parse_metadata(**fields):
    data = json.dumps({"@type": "NewsArticle", **fields})
    return parse_html(f'<script type="application/ld+json">{data}</script>')


def test_html_day_publication_and_paragraph_boundaries_are_retained():
    article = parse_html(
        """<script type="application/ld+json">{
      "@type":"NewsArticle", "datePublished":"2026-10-17"}</script>
      <article><h2>Flooding – Riverton</h2><p>Two people died.</p>
      <h2>Earthquake – Lakeview</h2><p>Five injured.</p></article>""",
    )
    assert article.source.publication_precision == "day"
    assert article.source.published_at == datetime(2026, 10, 17, tzinfo=UTC)
    assert "Flooding" in article.text and "Earthquake" in article.text
    assert "\n" in article.text


def test_reliefweb_retains_original_url_separately_from_article_identity():
    article = _article(
        {
            "fields": {
                "title": "Flood report",
                "url": "https://reliefweb.int/node/123",
                "origin": "https://www.ifrc.org/article/flood-report",
                "body": "Floods hit Riverton.",
                "date": {"original": "2026-10-17T00:00:00+00:00"},
            }
        },
        retrieved_at=NOW,
    )
    assert article.original_url == "https://www.ifrc.org/article/flood-report"
    assert article.source.canonical_url == "https://reliefweb.int/node/123"
    assert article.source.publication_precision == "day"


def test_parser_marks_sections_and_omits_hidden_republication_and_topic_tags():
    article = parse_html(
        """<article><h2>Flood recovery</h2>
      <p>Floods hit Riverton.</p><div class="entry-footer"><p>Hurricane Prep</p></div>
      <textarea><p>Earthquake in Lakeview</p></textarea></article>""",
    )
    assert "## Flood recovery" in article.text
    assert "Hurricane Prep" not in article.text
    assert "Earthquake in Lakeview" not in article.text


def test_main_article_body_is_used_when_publisher_has_no_article_element():
    article = parse_html(
        "<main><h1>Regional update</h1><p>Floods hit Riverton on 9 October.</p>"
        "<aside><p>Unrelated floods in Lakeview.</p></aside></main>"
    )
    assert "Floods hit Riverton on 9 October." in article.text
    assert "Lakeview" not in article.text


@pytest.mark.parametrize("latitude", [True, False, 10**400, "1_2"])
def test_bad_location_does_not_discard_an_attributed_event(latitude):
    event = {
        "@type": "Event",
        "location": {
            "name": "Riverton",
            "geo": {"latitude": latitude, "longitude": "105"},
        },
    }
    article = parse_metadata(about=event, articleBody="Flooding was reported.")
    assert article.geometry is None
    assert article.location == "Riverton"
    assert article.text == "Flooding was reported."


@pytest.mark.parametrize(
    "origin",
    [
        "https://[broken/story",
        "https:///story",
        "https://user@example.com/story",
        "https://example.com:bad/story",
        "https://example.com/a b",
        "https://@example.com/a",
    ],
)
def test_invalid_origin_cannot_claim_attribution_or_erase_the_report(origin):
    article = parse_metadata(isBasedOn={"@id": origin}, articleBody="Flood report")
    assert article.origin is None
    assert article.text == "Flood report"


@pytest.mark.parametrize(
    "body", [{"related": "Nine died in a flood."}, ["Nine died in a flood."]]
)
def test_structured_metadata_is_not_a_report_narrative(body):
    assert not parse_metadata(articleBody=body).text


@pytest.mark.parametrize(
    "value",
    [
        "0001-01-01T00:00:00+01:00",
        "9999-12-31T23:59:00-01:00",
        "2026-10-17T00:00:00+01:75",
        "2026-10-17T00:00:00+0160",
    ],
)
def test_unrepresentable_utc_instants_cannot_enter_report_clocks(value):
    article = parse_metadata(
        datePublished=value,
        dateModified=value,
        about={"@type": "Event", "startDate": value},
    )
    assert (
        article.source.published_at
        is article.source.updated_at
        is article.event_time
        is None
    )


def test_event_geometry_is_attributed_to_the_same_dated_article():
    item = parse_metadata(
        datePublished="2026-10-17",
        about={
            "@type": "Event",
            "location": {"geo": {"latitude": 12.5, "longitude": 34.2}},
        },
    )
    assert item.geometry is not None and item.geometry.source == item.source
