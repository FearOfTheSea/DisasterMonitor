"""Bounded HTTP adapter for multilingual public news metadata."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx

from disaster_monitor.domain.news import NewsFeedItem
from disaster_monitor.infrastructure.disaster.errors import ProviderFailure
from disaster_monitor.infrastructure.disaster.http_backoff import (
    check_cooldown,
    record_failure,
)
from disaster_monitor.infrastructure.http_adapter import HttpAdapter, read_bounded

from .public_documents import public_document_host

GDELT_ENDPOINT = "https://api.gdeltproject.org/api/v2/doc/doc"
_DISASTER_QUERY = (
    "(earthquake OR flood OR wildfire OR landslide OR drought "
    "OR hurricane OR typhoon OR cyclone "
    'OR "volcanic eruption") '
    "(major OR emergency OR evacuation OR killed OR deaths OR missing OR thousands)"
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
        maximum_response_bytes: int = 1_000_000,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._maximum_records = maximum_records
        self._maximum_response_bytes = maximum_response_bytes
        super().__init__(client, timeout_seconds)

    async def fetch_since(
        self, *, since: datetime, now: datetime
    ) -> tuple[NewsFeedItem, ...]:
        _validate_window(since, now)
        params = gdelt_parameters(_DISASTER_QUERY, since, now, self._maximum_records)
        url = self._client.build_request("GET", self.endpoint, params=params).url
        check_cooldown(self._client, str(url))
        async with self._client.stream("GET", self.endpoint, params=params) as response:
            if response.status_code == 429 or response.status_code >= 500:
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
                )
            response.raise_for_status()
            body = await read_bounded(response, self._maximum_response_bytes)
        try:
            _, items, _ = gdelt_articles(json.loads(body), limit=self._maximum_records)
        except RecursionError as error:
            raise ValueError("Invalid GDELT JSON.") from error
        return items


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
    payload: object, *, limit: int
) -> tuple[int, tuple[NewsFeedItem, ...], int]:
    """Keep the raw count for saturation and invalid-row accounting."""
    if not isinstance(payload, dict) or not isinstance(payload.get("articles"), list):
        raise ValueError("GDELT returned no valid article list.")
    rows = payload["articles"]
    items = tuple(item for row in rows[:limit] if (item := _gdelt_item(row)))
    return len(rows), items, max(0, len(rows) - limit)


def _gdelt_item(value: object) -> NewsFeedItem | None:
    if not isinstance(value, dict):
        return None
    # JSON can carry escaped NULs and unpaired surrogates that cannot be
    # stored in the journal or in PostgreSQL text columns.
    for key in ("url", "url_mobile", "domain", "title"):
        field = value.get(key)
        if isinstance(field, str):
            if "\x00" in field:
                return None
            try:
                field.encode("utf-8")
            except UnicodeEncodeError:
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
