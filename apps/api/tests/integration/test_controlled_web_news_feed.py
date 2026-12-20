from datetime import UTC, datetime, timedelta

import httpx
import pytest

from disaster_monitor.domain.web_collection import (
    ApprovedWebSource,
    WebAcquisitionMode,
    WebFetchOutcome,
)
from disaster_monitor.infrastructure.news.controlled_web import (
    BoundedWebFetcher,
    ControlledWebNewsFeed,
)
from disaster_monitor.infrastructure.news.web_metadata_parser import parse_web_metadata
from disaster_monitor.infrastructure.operations.memory_repository import (
    InMemoryOperationalRepository,
)

NOW = datetime(2026, 9, 10, 8, tzinfo=UTC)
RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Disasters</title><item>
<guid>fire-1</guid><title>Major wildfire forces evacuations in Test Region</title>
<link>https://news.example/articles/fire-1</link>
<pubDate>Thu, 10 Sep 2026 07:30:00 GMT</pubDate>
</item></channel></rss>"""


def test_atom_update_and_source_dates_cannot_substitute_for_entry_publication():
    body = b"""<feed><entry><id>story</id><title>Major flood</title>
    <link href="https://news.example/articles/story" />
    <source><published>2026-09-10T07:00:00Z</published></source>
    <updated>2026-09-10T07:30:00Z</updated></entry></feed>"""
    assert (
        parse_web_metadata(_source(), body, since=NOW - timedelta(days=1), now=NOW)
        == ()
    )


def _source(**overrides: object) -> ApprovedWebSource:
    values = {
        "source_id": "approved-test-news",
        "publisher_name": "news.example",
        "feed_url": "https://news.example/disasters.xml",
        "allowed_hosts": ("news.example",),
        "allowed_path_prefixes": ("/disasters", "/articles/"),
        "acquisition_mode": WebAcquisitionMode.RSS_ATOM,
        "user_agent": "DisasterMonitor/1.0 (+mailto:ops@example.org)",
        "contact_email": "ops@example.org",
        "robots_policy_url": "https://news.example/robots.txt",
        "terms_url": "https://news.example/terms",
        "reviewed_at": NOW - timedelta(days=1),
        "review_expires_at": NOW + timedelta(days=30),
        "crawl_delay_seconds": 60,
        "request_limit_per_run": 1,
        "maximum_response_bytes": 100_000,
    }
    values.update(overrides)
    return ApprovedWebSource(**values)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_feed_collects_metadata_and_uses_conditional_requests() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 2:
            return httpx.Response(304)
        headers = {"content-type": "application/rss+xml"}
        if len(requests) == 1:
            headers["etag"] = '"feed-v1"'
            headers["last-modified"] = "Thu, 10 Sep 2026 07:30:00 GMT"
        return httpx.Response(200, content=RSS, headers=headers)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    store = InMemoryOperationalRepository()
    feed = ControlledWebNewsFeed(
        _source(crawl_delay_seconds=0),
        BoundedWebFetcher(client=client, resolver=lambda host: ("93.184.216.34",)),
        store,
    )

    first = await feed.fetch_since(since=NOW - timedelta(hours=1), now=NOW)
    second = await feed.fetch_since(
        since=NOW - timedelta(hours=1), now=NOW + timedelta(minutes=1)
    )
    for minutes in (2, 3):
        await feed.fetch_since(
            since=NOW - timedelta(hours=1), now=NOW + timedelta(minutes=minutes)
        )
    await client.aclose()

    assert [item.external_id for item in first] == ["fire-1"]
    assert first[0].publisher == "news.example"
    assert second == ()
    assert requests[0].headers["user-agent"].startswith("DisasterMonitor/")
    for request in requests[1:3]:
        assert request.headers["if-none-match"] == '"feed-v1"'
        assert "if-modified-since" in request.headers
    assert "if-none-match" not in requests[3].headers
    assert "if-modified-since" not in requests[3].headers
    assert [
        audit.outcome
        for audit in reversed(
            await store.web_fetch_audits(source_id="approved-test-news")
        )
    ] == [
        WebFetchOutcome.SUCCESS,
        WebFetchOutcome.NOT_MODIFIED,
        WebFetchOutcome.SUCCESS,
        WebFetchOutcome.SUCCESS,
    ]


@pytest.mark.asyncio
async def test_fetcher_rejects_private_destinations_before_request() -> None:
    request_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return httpx.Response(200, content=RSS)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    feed = ControlledWebNewsFeed(
        _source(),
        BoundedWebFetcher(client=client, resolver=lambda host: ("127.0.0.1",)),
        InMemoryOperationalRepository(),
    )

    with pytest.raises(ValueError, match="public destination"):
        await feed.fetch_since(since=NOW - timedelta(hours=1), now=NOW)

    await client.aclose()
    assert request_count == 0


@pytest.mark.asyncio
async def test_feed_rejects_redirects_outside_the_admitted_boundary() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                302, headers={"location": "https://other.example/feed.xml"}
            )
        )
    )
    feed = ControlledWebNewsFeed(
        _source(),
        BoundedWebFetcher(client=client, resolver=lambda host: ("93.184.216.34",)),
        InMemoryOperationalRepository(),
    )

    with pytest.raises(ValueError, match="admitted URL"):
        await feed.fetch_since(since=NOW - timedelta(hours=1), now=NOW)

    await client.aclose()


@pytest.mark.asyncio
async def test_redirects_cannot_exceed_the_per_run_request_budget() -> None:
    requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(
            302, headers={"location": "https://news.example/disasters-v2.xml"}
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    feed = ControlledWebNewsFeed(
        _source(request_limit_per_run=1),
        BoundedWebFetcher(client=client, resolver=lambda host: ("93.184.216.34",)),
        InMemoryOperationalRepository(),
    )

    with pytest.raises(ValueError, match="request budget"):
        await feed.fetch_since(since=NOW - timedelta(hours=1), now=NOW)

    await client.aclose()
    assert requests == 1


@pytest.mark.asyncio
async def test_feed_fails_closed_for_expired_review_and_hostile_xml() -> None:
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                content=b'<!DOCTYPE rss [<!ENTITY x "boom">]><rss>&x;</rss>',
                headers={"content-type": "application/rss+xml"},
            )
        )
    )

    def resolver(host: str) -> tuple[str, ...]:
        return ("93.184.216.34",)

    expired = ControlledWebNewsFeed(
        _source(review_expires_at=NOW),
        BoundedWebFetcher(client=client, resolver=resolver),
        InMemoryOperationalRepository(),
    )
    with pytest.raises(ValueError, match="not currently admitted"):
        await expired.fetch_since(since=NOW - timedelta(hours=1), now=NOW)

    hostile = ControlledWebNewsFeed(
        _source(),
        BoundedWebFetcher(client=client, resolver=resolver),
        InMemoryOperationalRepository(),
    )
    with pytest.raises(ValueError, match="unsafe XML"):
        await hostile.fetch_since(since=NOW - timedelta(hours=1), now=NOW)

    await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [503, 206, 304, None])
async def test_repeated_failures_open_a_source_specific_circuit(status) -> None:
    requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        if status is None:
            raise httpx.ReadTimeout("Connection interrupted")
        return httpx.Response(
            status,
            content=RSS if status != 304 else b"",
            headers={"content-type": "application/rss+xml"},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    store = InMemoryOperationalRepository()
    feed = ControlledWebNewsFeed(
        _source(crawl_delay_seconds=0),
        BoundedWebFetcher(client=client, resolver=lambda host: ("93.184.216.34",)),
        store,
    )

    for minute in range(3):
        with pytest.raises(httpx.ReadTimeout if status is None else ValueError):
            await feed.fetch_since(
                since=NOW - timedelta(hours=1), now=NOW + timedelta(minutes=minute)
            )
    with pytest.raises(ValueError, match="circuit is open"):
        await feed.fetch_since(
            since=NOW - timedelta(hours=1), now=NOW + timedelta(minutes=3)
        )

    await client.aclose()
    assert requests == 3
    state = await store.read_web_fetch_state("approved-test-news")
    assert state is not None
    assert state.circuit_open_until == NOW + timedelta(minutes=32)
    audits = await store.web_fetch_audits(source_id="approved-test-news")
    assert [a.outcome for a in audits] == [WebFetchOutcome.UPSTREAM_ERROR] * 3


@pytest.mark.asyncio
async def test_news_sitemap_extracts_only_admitted_timestamped_metadata() -> None:
    sitemap = b"""<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
      xmlns:news="http://www.google.com/schemas/sitemap-news/0.9">
      <url><loc>https://news.example/articles/flood-1</loc>
        <image><title>Photo caption</title></image><news:news>
        <news:publication_date>2026-09-10T07:45:00Z</news:publication_date>
        <news:title>Major flood forces evacuations in Test Region</news:title>
      </news:news></url>
      <url><loc>https://other.example/articles/rejected</loc><news:news>
        <news:publication_date>2026-09-10T07:50:00Z</news:publication_date>
        <news:title>Major flood outside the boundary</news:title>
      </news:news></url>
    </urlset>"""
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                content=sitemap,
                headers={"content-type": "application/xml"},
            )
        )
    )
    feed = ControlledWebNewsFeed(
        _source(acquisition_mode=WebAcquisitionMode.NEWS_SITEMAP),
        BoundedWebFetcher(client=client, resolver=lambda host: ("93.184.216.34",)),
        InMemoryOperationalRepository(),
    )

    items = await feed.fetch_since(since=NOW - timedelta(hours=1), now=NOW)

    await client.aclose()
    assert items[0].title == "Major flood forces evacuations in Test Region"
    assert [item.canonical_url for item in items] == [
        "https://news.example/articles/flood-1"
    ]


def test_known_nasa_namespace_spacing_defect_is_repaired_without_accepting_unsafe_xml():
    nasa = _source(source_id="nasa-earth-observatory-natural-events")
    malformed = RSS.replace(
        b'<rss version="2.0">',
        b'<rss version="2.0" xmlns:apod="https://science.nasa.gov/apod/"xmlns:media="http://search.yahoo.com/mrss/">',
    )
    assert (
        len(
            parse_web_metadata(nasa, malformed, since=NOW - timedelta(hours=1), now=NOW)
        )
        == 1
    )
    with pytest.raises(ValueError, match="unsafe XML"):
        parse_web_metadata(
            nasa, b"<!DOCTYPE rss>" + malformed, since=NOW - timedelta(hours=1), now=NOW
        )
    with pytest.raises(ValueError, match="malformed XML"):
        parse_web_metadata(
            _source(), malformed, since=NOW - timedelta(hours=1), now=NOW
        )


def test_atom_entry_uses_its_own_title_and_identity():
    body = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
    <source><title>Original feed</title><id>feed-id</id></source>
    <title>Floods struck Riverton</title><id>entry-id</id>
    <link href="HTTPS://news.example/articles/story"/>
    <published>2026-09-10T07:30:00Z</published></entry></feed>"""
    (entry,) = parse_web_metadata(
        _source(), body, since=NOW - timedelta(hours=1), now=NOW
    )
    assert entry.title == "Floods struck Riverton"
    assert entry.external_id == "entry-id"
    assert entry.canonical_url == "https://news.example/articles/story"


@pytest.mark.parametrize(
    "body",
    [
        b"<html/>",
        b"<error>Unavailable</error>",
        b'<?xml version="1.0" encoding="UNKNOWN"?><feed/>',
    ],
)
def test_non_feed_xml_is_not_a_successful_empty_feed(body):
    with pytest.raises(ValueError, match="feed"):
        parse_web_metadata(_source(), body, since=NOW - timedelta(hours=1), now=NOW)


@pytest.mark.parametrize(
    "date",
    ["10 Sep 999999999999 07:30:00 GMT", "10 Sep 2026 07:30:00 +999999999999999"],
)
def test_invalid_rss_calendar_does_not_hide_valid_siblings(date):
    malformed = (
        f"<item><title>Invalid date</title><pubDate>{date}</pubDate></item>".encode()
    )
    body = RSS.replace(b"<item>", malformed + b"<item>")
    (valid,) = parse_web_metadata(
        _source(), body, since=NOW - timedelta(hours=1), now=NOW
    )
    assert valid.external_id == "fire-1"
