"""An empty RSS channel and a page of unusable citations have different outcomes."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from disaster_monitor.domain.collection import (
    CollectionPartition,
    CollectionProviderError,
)
from disaster_monitor.infrastructure.news.bing_collection import (
    BingRssCollectionProvider,
)
from disaster_monitor.infrastructure.news.google_news_collection import (
    GoogleNewsCollectionProvider,
)

NOW = datetime(2026, 10, 19, 12, tzinfo=UTC)
INVALID = "<item><title>Missing destination</title></item>"


def citation(service):
    url = (
        "https://news.google.com/rss/articles/CBMi_123"
        if service == "google"
        else "https://paper.example/flood"
    )
    return f"""<item><title>Flood in Riverton</title><link>{url}</link>
        <pubDate>Sun, 18 Oct 2026 14:07:13 GMT</pubDate>
        <source url="https://paper.example">Daily</source></item>"""


async def fetch(service, items, *, declaration=""):
    body = f"{declaration}<rss><channel>{items}</channel></rss>".encode()
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    async with httpx.AsyncClient(transport=transport) as client:
        provider = (
            GoogleNewsCollectionProvider(
                client=client, minimum_interval=0, clock=lambda: NOW
            )
            if service == "google"
            else BingRssCollectionProvider(client=client, minimum_interval=0)
        )
        return await provider.fetch_page(
            CollectionPartition(
                provider.source_id, provider.queries[0], NOW - timedelta(days=7), NOW
            )
        )


@pytest.mark.parametrize("service", ["bing", "google"])
async def test_empty_channel_is_valid_but_only_invalid_citations_are_a_failure(service):
    page = await fetch(service, "")
    assert not page.leads and not page.children
    with pytest.raises(CollectionProviderError) as error:
        await fetch(service, INVALID)
    assert error.value.outcome == "invalid_response"


@pytest.mark.parametrize("service", ["bing", "google"])
async def test_mixed_feed_retains_usable_records_and_discloses_exclusions(service):
    page = await fetch(service, INVALID + citation(service))
    assert len(page.leads) + len(page.children) == 1
    assert any("1 malformed" in notice for notice in page.notices)


async def test_bad_utc_offset_conversion_cannot_hide_valid_bing_neighbors():
    valid = citation("bing")
    invalid = valid.replace(
        "Sun, 18 Oct 2026 14:07:13 GMT", "Fri, 31 Dec 9999 23:55:00 -0600"
    )
    page = await fetch("bing", invalid + valid)
    assert len(page.leads) == 1
    assert any("1 malformed" in notice for notice in page.notices)


async def test_unsupported_rss_encoding_uses_provider_failure_contract():
    with pytest.raises(CollectionProviderError) as error:
        await fetch(
            "google", "", declaration='<?xml version="1.0" encoding="not-a-codec"?>'
        )
    assert error.value.outcome == "invalid_response"


@pytest.mark.parametrize("zone", ["+0175", "-0060"])
async def test_bing_rejects_impossible_index_offsets_without_losing_valid_leads(zone):
    valid = citation("bing")
    bad = valid.replace(" GMT", " " + zone).replace("/flood", "/bad")
    page = await fetch("bing", bad + valid)
    assert [lead.canonical_url for lead in page.leads] == [
        "https://paper.example/flood"
    ]
    assert any("1 malformed" in notice for notice in page.notices)


def test_google_keeps_a_citation_without_assigning_a_normalized_invalid_clock():
    from disaster_monitor.infrastructure.news.google_news_metadata import feed_articles

    item = citation("google").replace(" GMT", " +0175")
    body = f"<rss><channel>{item}</channel></rss>".encode()
    records, invalid = feed_articles(body, ("en-US", "US", "US:en"), observed_at=NOW)
    assert len(records) == 1 and invalid == 0
    assert records[0].indexed_at is None
