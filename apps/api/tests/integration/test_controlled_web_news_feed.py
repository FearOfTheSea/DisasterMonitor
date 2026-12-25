from datetime import UTC, datetime, timedelta

import httpx
import pytest

from disaster_monitor.application.ingestion.news_candidates import (
    NewsCandidateIngestion,
)
from disaster_monitor.application.ingestion.news_jobs import NewsFeedScheduler
from disaster_monitor.application.ingestion.watch_jobs import IncidentWatchWorker
from disaster_monitor.application.ports.news import NewsCoverageIncomplete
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


@pytest.fixture
async def make_feed():
    clients = []

    def build(handler, *, address="93.184.216.34", **overrides):
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        clients.append(client)
        store = InMemoryOperationalRepository()
        fetcher = BoundedWebFetcher(client=client, resolver=lambda host: (address,))
        return ControlledWebNewsFeed(_source(**overrides), fetcher, store), store

    yield build
    for client in clients:
        await client.aclose()


async def test_feed_collects_metadata_and_uses_conditional_requests(make_feed):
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

    feed, store = make_feed(handler, crawl_delay_seconds=0)

    first = await feed.fetch_since(since=NOW - timedelta(hours=1), now=NOW)
    second = await feed.fetch_since(
        since=NOW - timedelta(hours=1), now=NOW + timedelta(minutes=1)
    )
    for minutes in (2, 3):
        await feed.fetch_since(
            since=NOW - timedelta(hours=1), now=NOW + timedelta(minutes=minutes)
        )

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


async def test_fetcher_rejects_private_destinations_before_request(make_feed):
    request_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return httpx.Response(200, content=RSS)

    feed, _ = make_feed(handler, address="127.0.0.1")

    with pytest.raises(ValueError, match="public destination"):
        await feed.fetch_since(since=NOW - timedelta(hours=1), now=NOW)

    assert request_count == 0


async def test_feed_rejects_redirects_outside_the_admitted_boundary(make_feed):
    feed, _ = make_feed(
        lambda request: httpx.Response(
            302, headers={"location": "https://other.example/feed.xml"}
        )
    )
    with pytest.raises(ValueError, match="admitted URL"):
        await feed.fetch_since(since=NOW - timedelta(hours=1), now=NOW)


async def test_redirects_cannot_exceed_the_per_run_request_budget(make_feed):
    requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(
            302, headers={"location": "https://news.example/disasters-v2.xml"}
        )

    feed, _ = make_feed(handler)

    with pytest.raises(ValueError, match="request budget"):
        await feed.fetch_since(since=NOW - timedelta(hours=1), now=NOW)

    assert requests == 1


async def test_feed_fails_closed_for_expired_review_and_hostile_xml(make_feed):
    def handler(request):
        return httpx.Response(
            200,
            content=b'<!DOCTYPE rss [<!ENTITY x "boom">]><rss>&x;</rss>',
            headers={"content-type": "application/rss+xml"},
        )

    expired, _ = make_feed(handler, review_expires_at=NOW)
    with pytest.raises(ValueError, match="not currently admitted"):
        await expired.fetch_since(since=NOW - timedelta(hours=1), now=NOW)

    hostile, _ = make_feed(handler)
    with pytest.raises(ValueError, match="unsafe XML"):
        await hostile.fetch_since(since=NOW - timedelta(hours=1), now=NOW)


@pytest.mark.parametrize("status", [503, 206, 304, None])
async def test_repeated_failures_open_a_source_specific_circuit(make_feed, status):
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

    feed, store = make_feed(handler, crawl_delay_seconds=0)

    for minute in range(3):
        with pytest.raises(httpx.ReadTimeout if status is None else ValueError):
            await feed.fetch_since(
                since=NOW - timedelta(hours=1), now=NOW + timedelta(minutes=minute)
            )
    with pytest.raises(ValueError, match="circuit is open"):
        await feed.fetch_since(
            since=NOW - timedelta(hours=1), now=NOW + timedelta(minutes=3)
        )

    assert requests == 3
    state = await store.read_web_fetch_state("approved-test-news")
    assert state is not None
    assert state.circuit_open_until == NOW + timedelta(minutes=32)
    audits = await store.web_fetch_audits(source_id="approved-test-news")
    assert [a.outcome for a in audits] == [WebFetchOutcome.UPSTREAM_ERROR] * 3


async def test_news_sitemap_extracts_only_admitted_timestamped_metadata(make_feed):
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
    feed, _ = make_feed(
        lambda request: httpx.Response(
            200, content=sitemap, headers={"content-type": "application/xml"}
        ),
        acquisition_mode=WebAcquisitionMode.NEWS_SITEMAP,
    )
    items = await feed.fetch_since(since=NOW - timedelta(hours=1), now=NOW)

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


@pytest.mark.parametrize(
    "extra",
    [
        '<link href="https://outside.example/story"/>',
        '<media:link xmlns:media="urn:media" href="https://news.example/articles/photo"/>',
        '<link type="application/json" href="https://news.example/articles/data"/>',
    ],
)
def test_atom_entry_uses_its_own_title_and_identity(extra):
    body = (
        b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
    <source><title>Original feed</title><id>feed-id</id></source>
    <title>Floods struck Riverton</title><id>entry-id</id>
    """
        + extra.encode()
        + b"""<link href="HTTPS://news.example/articles/story"/>
    <published>2026-09-10T07:30:00Z</published></entry></feed>"""
    )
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
        b"<rss/>",
        b"<error>Unavailable</error>",
        b'<?xml version="1.0" encoding="UNKNOWN"?><feed/>',
    ],
)
def test_non_feed_xml_is_not_a_successful_empty_feed(body):
    with pytest.raises(ValueError, match="feed"):
        parse_web_metadata(_source(), body, since=NOW - timedelta(hours=1), now=NOW)


@pytest.mark.parametrize(
    "date",
    [
        "10 Sep 999999999999 07:30:00 GMT",
        "10 Sep 2026 07:30:00 +999999999999999",
        "10 Sep 2026 08:30:00 +0060",
        "2026-09-10T08:30:00+00:60",
        "0001-01-01T00:00:00+01:00",
    ],
)
def test_invalid_rss_calendar_does_not_hide_valid_siblings(date):
    malformed = f"""<item><title>Invalid date</title><pubDate>{date}</pubDate>
        <link>https://news.example/articles/invalid</link>
        <updated>2026-09-10T07:56:00Z</updated></item>""".encode()
    body = RSS.replace(b"<item>", malformed + b"<item>")
    (valid,) = parse_web_metadata(
        _source(), body, since=NOW - timedelta(hours=1), now=NOW
    )
    assert valid.external_id == "fire-1"


def test_atom_xhtml_title_keeps_inline_text():
    body = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
    <title type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml">
        Floods <b>struck</b> Riverton</div></title>
    <link href="https://news.example/articles/story"/>
    <published>2026-09-10T07:30:00Z</published></entry></feed>"""
    (entry,) = parse_web_metadata(
        _source(), body, since=NOW - timedelta(hours=1), now=NOW
    )
    assert entry.title == "Floods struck Riverton"


@pytest.mark.parametrize(
    "updated", ["0001-01-01T00:00:00+01:00", "2026-09-10T09:00:00Z"]
)
def test_unusable_update_clock_does_not_override_valid_publication(updated):
    body = RSS.replace(b"</item>", f"<updated>{updated}</updated></item>".encode())
    (item,) = parse_web_metadata(
        _source(), body, since=NOW - timedelta(hours=1), now=NOW
    )
    assert item.published_at == NOW - timedelta(minutes=30)
    assert item.updated_at is None


@pytest.fixture
def conditional_feed(make_feed):
    requests = []

    def handler(request):
        requests.append(request)
        if "if-none-match" in request.headers or "if-modified-since" in request.headers:
            return httpx.Response(304)
        return httpx.Response(
            200,
            content=RSS,
            headers={
                "content-type": "application/rss+xml",
                "etag": '"one"',
                "last-modified": "Thu, 10 Sep 2026 07:30:00 GMT",
            },
        )

    feed, store = make_feed(handler)
    return feed, store, requests


@pytest.mark.parametrize(
    "operation", ["append_news_observation", "append_incident_candidate"]
)
async def test_failed_write_retries_before_using_feed_validators(
    conditional_feed, monkeypatch, operation
):
    async def interrupted(candidate):
        raise RuntimeError("interrupted")

    feed, store, requests = conditional_feed
    now = NOW
    service = NewsCandidateIngestion(
        feed, store, clock=lambda: now, lookback=timedelta(hours=1)
    )
    with monkeypatch.context() as patch:
        patch.setattr(store, operation, interrupted)
        with pytest.raises(RuntimeError, match="interrupted"):
            await service.refresh()
    now += timedelta(minutes=1)
    retry = await service.refresh()
    assert retry.observations_inserted == int(operation == "append_news_observation")
    assert retry.candidates_inserted == 1
    (candidate,) = await store.latest_incident_candidates(
        since=NOW - timedelta(hours=1)
    )
    assert candidate.first_observed_at == (now if retry.observations_inserted else NOW)
    now += timedelta(minutes=1)
    assert (await service.refresh()).observations_seen == 0
    assert requests[-1].headers["if-none-match"] == '"one"'


@pytest.mark.parametrize(
    "status,header,delay",
    [
        (None, None, 60),
        (503, None, 60),
        (429, "120", 120),
        (503, "Thu, 10 Sep 2026 08:03:00 GMT", 180),
    ],
)
async def test_scheduled_retry_waits_for_feed_and_server_delays(
    make_feed, status, header, delay
):
    requests = []

    def handler(request):
        requests.append(request)
        if len(requests) == 1:
            if status is None:
                raise httpx.ReadTimeout("interrupted")
            headers = {"Retry-After": header} if header else {}
            return httpx.Response(status, headers=headers)
        return httpx.Response(
            200, content=RSS, headers={"content-type": "application/rss+xml"}
        )

    feed, store = make_feed(handler)
    now = NOW
    ingestion = NewsCandidateIngestion(
        feed, store, clock=lambda: now, lookback=timedelta(hours=1)
    )
    worker = IncidentWatchWorker(
        store, None, news_refreshers={feed.source_id: ingestion}, clock=lambda: now
    )
    await NewsFeedScheduler(store, (feed.source_id,)).enqueue_due(now=now)
    assert await worker.run_once("news")
    if header:
        state = await store.read_web_fetch_state(feed.source_id)
        assert state.circuit_open_until == NOW + timedelta(seconds=delay)
    if status is None:
        now += timedelta(seconds=2)
        assert await worker.run_once("news")
    now = NOW + timedelta(seconds=delay - 1)
    assert await worker.run_once("news") is None
    assert len(requests) == 1
    now += timedelta(seconds=1)
    assert await worker.run_once("news")
    assert len(requests) == 2
    assert await store.latest_incident_candidates(since=NOW - timedelta(hours=1))


@pytest.mark.parametrize("clock", ["published_at", "updated_at"])
async def test_unchanged_feed_releases_future_metadata_only_when_due(make_feed, clock):
    body = RSS.replace(b"07:30:00", b"08:01:00")
    if clock == "updated_at":
        body = RSS.replace(
            b"</item>", b"<updated>2026-09-10T08:01:00Z</updated></item>"
        )

    def handler(request):
        if "if-none-match" in request.headers:
            return httpx.Response(304)
        return httpx.Response(
            200,
            content=body,
            headers={"content-type": "application/rss+xml", "etag": '"scheduled"'},
        )

    feed, store = make_feed(handler)
    since = NOW - timedelta(hours=1)
    initial = await feed.fetch_since(since=since, now=NOW)
    if clock == "published_at":
        assert not initial
    else:
        assert initial[0].updated_at is None
    due = NOW + timedelta(minutes=1)
    (story,) = await feed.fetch_since(since=since, now=due)
    assert getattr(story, clock) == due
    assert (await store.read_web_fetch_state(feed.source_id)).etag == '"scheduled"'


def test_atom_extension_entries_cannot_supply_news_records():
    body = b"""<feed xmlns="http://www.w3.org/2005/Atom" xmlns:x="urn:extension">
    <x:entry><x:title>Unrelated</x:title><x:link href="https://news.example/articles/extension"/>
    <x:published>2026-09-10T07:30:00Z</x:published></x:entry>
    <entry><title>Floods</title><link href="https://news.example/articles/story"/>
    <published>2026-09-10T07:30:00Z</published></entry></feed>"""
    (item,) = parse_web_metadata(
        _source(), body, since=NOW - timedelta(hours=1), now=NOW
    )
    assert item.title == "Floods"


async def test_delayed_rss_retry_cannot_acknowledge_a_lost_story(
    conditional_feed, monkeypatch
):
    async def interrupted(candidate):
        raise RuntimeError("interrupted")

    feed, store, requests = conditional_feed
    now = NOW + timedelta(minutes=45)
    service = NewsCandidateIngestion(feed, store, clock=lambda: now)
    worker = IncidentWatchWorker(
        store, None, news_refreshers={feed.source_id: service}, clock=lambda: now
    )
    await NewsFeedScheduler(store, (feed.source_id,)).enqueue_due(now=NOW)
    with monkeypatch.context() as patch:
        patch.setattr(store, "append_incident_candidate", interrupted)
        job = await worker.run_once("news")
    assert store.jobs[job.job_id].status.value == "retry"
    assert (await store.read_web_fetch_state(feed.source_id)).etag is None
    now += timedelta(minutes=5)
    await worker.run_once("news")
    assert len(requests) == 2 and "if-none-match" not in requests[1].headers
    assert (await store.read_web_fetch_state(feed.source_id)).etag == '"one"'
    (candidate,) = await store.latest_incident_candidates(
        since=NOW - timedelta(hours=1)
    )
    assert candidate.first_observed_at == NOW + timedelta(minutes=45)
    assert candidate.candidate_created_at == now


def test_recent_feed_update_keeps_an_older_publication_clock():
    body = RSS.replace(b"</item>", b"<updated>2026-09-10T07:58:00Z</updated></item>")
    (item,) = parse_web_metadata(
        _source(), body, since=NOW - timedelta(minutes=15), now=NOW
    )
    assert item.published_at == NOW - timedelta(minutes=30)
    assert item.updated_at == NOW - timedelta(minutes=2)


async def test_delayed_feed_discloses_expired_range_after_retaining_rows(
    conditional_feed,
):
    feed, store, requests = conditional_feed
    now = NOW + timedelta(hours=1)
    service = NewsCandidateIngestion(feed, store, clock=lambda: now)
    with pytest.raises(NewsCoverageIncomplete, match="07:00"):
        await service.refresh(scheduled_since=NOW - timedelta(hours=2))
    assert len(requests) == len(store.news_observations) == 1
    assert (await store.read_web_fetch_state(feed.source_id)).etag is None
