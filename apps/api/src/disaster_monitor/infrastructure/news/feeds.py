"""Bounded HTTP adapter for multilingual public news metadata."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx

from disaster_monitor.application.ports.news import (
    NewsCoverageIncomplete,
    NewsFeedDeferred,
)
from disaster_monitor.application.ports.provider_text import has_unstorable_text
from disaster_monitor.domain.news import NewsFeedItem
from disaster_monitor.infrastructure.disaster.errors import ProviderFailure
from disaster_monitor.infrastructure.disaster.http_backoff import (
    active_cooldown,
    record_failure,
)
from disaster_monitor.infrastructure.http_adapter import HttpAdapter, read_bounded

from .public_documents import public_document_host

GDELT_ENDPOINT = "https://api.gdeltproject.org/api/v2/doc/doc"
_DISASTER_QUERY = (
    "(earthquake OR flood OR wildfire OR landslide OR drought "
    "OR hurricane OR typhoon OR cyclone "
    'OR "volcanic eruption") '
    "(major OR emergency OR evacuation OR killed OR deaths OR missing OR thousands "
    "OR kills OR died OR drown OR drowned OR displaced)"
)


class GdeltDocNewsFeed(HttpAdapter):
    """Discover multilingual disaster reporting through GDELT DOC 2.0."""

    source_id = "gdelt-news"
    endpoint = GDELT_ENDPOINT

    def __init__(
        self,
        *,
        timeout_seconds: float = 10,
        maximum_records: int = 100,
        minimum_interval: float = 5.2,
        maximum_response_bytes: int = 1_000_000,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._minimum_interval = minimum_interval
        self._maximum_records = maximum_records
        self._maximum_response_bytes = maximum_response_bytes
        super().__init__(client, timeout_seconds)

    async def fetch_since(
        self, *, since: datetime, now: datetime
    ) -> tuple[NewsFeedItem, ...]:
        received, items = await self._page(since, now, now)
        if received and not items:
            raise ValueError("GDELT returned no usable article metadata.")
        return items

    async def scheduled_batches(
        self, *, since: datetime, now: datetime
    ) -> AsyncIterator[tuple[NewsFeedItem, ...]]:
        """Retain each page before another request can fail or hit cooldown."""
        _validate_window(since, now)
        width = timedelta(minutes=30)
        floor = max(since, now - 4 * width)
        gaps = []
        if since < floor:
            gaps.append(f"budget {since.isoformat()} to {floor.isoformat()}")
        pending = []
        end = now
        while end > floor:
            start = max(floor, end - width)
            pending.append((min(start, end - width / 2), end))
            end = start
        # Prioritize the regular poll and then catch up older intervals.
        for attempt in range(6):
            if not pending:
                break
            start, end = pending.pop(0)
            if attempt:
                await asyncio.sleep(self._minimum_interval)
            received, items = await self._page(start, end, now)
            if items:
                yield items
            capped = received >= self._maximum_records
            if capped and end - start >= width:
                middle = start + width / 2
                pending.extend(((start, middle), (middle, end)))
            elif capped or received != len(items):
                reason = "cap" if capped else "invalid metadata"
                gaps.append(f"{reason} {start.isoformat()} to {end.isoformat()}")
        gaps.extend(f"budget {a.isoformat()} to {b.isoformat()}" for a, b in pending)
        if gaps:
            raise NewsCoverageIncomplete("GDELT incomplete: " + "; ".join(gaps))

    async def _page(
        self, since: datetime, end: datetime, now: datetime
    ) -> tuple[int, tuple[NewsFeedItem, ...]]:
        _validate_window(since, end)
        params = gdelt_parameters(_DISASTER_QUERY, since, end, self._maximum_records)
        url = self._client.build_request("GET", self.endpoint, params=params).url
        self._check_backoff(str(url), now)
        async with self._client.stream("GET", self.endpoint, params=params) as response:
            if response.status_code in (408, 429) or response.status_code >= 500:
                record_failure(
                    self._client,
                    response,
                    ProviderFailure(
                        "rate_limited"
                        if response.status_code == 429
                        else "http_server_error",
                        retryable=True,
                        http_status=response.status_code,
                    ),
                    final_attempt=True,
                    now=now,
                )
                self._check_backoff(str(response.url), now)
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError("GDELT returned an incomplete response.")
            body = await read_bounded(response, self._maximum_response_bytes)
        try:
            received, items, _ = gdelt_articles(
                json.loads(body), start=since, end=end, limit=self._maximum_records
            )
        except RecursionError as error:
            raise ValueError("Invalid GDELT JSON.") from error
        return received, items

    def _check_backoff(self, url: str, now: datetime) -> None:
        if blocked := active_cooldown(self._client, url):
            raise NewsFeedDeferred(
                "GDELT request deferred.", now + timedelta(seconds=blocked[0])
            )


def gdelt_parameters(
    query: str, start: datetime, end: datetime, limit: int
) -> dict[str, str]:
    if limit <= 0:
        raise ValueError("GDELT requires a positive record limit.")
    return {
        "query": query,
        "mode": "artlist",
        "format": "json",
        "maxrecords": str(limit),
        "sort": "datedesc",
        "startdatetime": _gdelt_time(start),
        "enddatetime": _gdelt_time(end),
    }


def gdelt_articles(
    payload: object, *, start: datetime, end: datetime, limit: int
) -> tuple[int, tuple[NewsFeedItem, ...], int]:
    """Keep the raw count for saturation and invalid-row accounting."""
    if not isinstance(payload, dict) or not isinstance(payload.get("articles"), list):
        raise ValueError("GDELT returned no valid article list.")
    rows = payload["articles"]
    # Reject stale or future rows before URL deduplication so they cannot
    # consume a publisher read or hide valid evidence for the same URL.
    items = tuple(
        item
        for row in rows[:limit]
        if (item := _gdelt_item(row))
        and item.indexed_at is not None
        and start <= item.indexed_at <= end
    )
    return len(rows), items, max(0, len(rows) - limit)


def _gdelt_item(value: object) -> NewsFeedItem | None:
    if not isinstance(value, dict):
        return None
    if has_unstorable_text(
        *(value.get(key) for key in ("url", "url_mobile", "domain", "title"))
    ):
        return None
    url = value.get("url")
    title = value.get("title")
    seen = _parse_gdelt_datetime(value.get("seendate"))
    if (
        not isinstance(url, str)
        or not url.startswith("https://")
        or public_document_host(url) is None
        or not isinstance(title, str)
        or not title.strip()
        or seen is None
    ):
        return None
    mobile = value.get("url_mobile")
    domain = value.get("domain")
    publisher = (
        domain
        if isinstance(domain, str) and domain.strip()
        else "GDELT indexed publisher"
    )
    return NewsFeedItem(
        external_id=mobile if isinstance(mobile, str) and mobile.strip() else url,
        publisher=publisher,
        title=title,
        canonical_url=url,
        published_at=None,
        updated_at=None,
        indexed_at=seen,
    )


def _parse_gdelt_datetime(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    pattern = {16: "%Y%m%dT%H%M%SZ", 14: "%Y%m%d%H%M%S"}.get(len(value))
    if pattern is None:
        return None
    try:
        return datetime.strptime(value, pattern).replace(tzinfo=UTC)
    except ValueError:
        return None


def _gdelt_time(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y%m%d%H%M%S")


def _validate_window(since: datetime, now: datetime) -> None:
    if since.tzinfo is None or now.tzinfo is None or since > now:
        raise ValueError("News feed windows require ordered timezone-aware times.")
