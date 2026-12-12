"""Bounded GDELT TOC archive traversal; publisher retrieval alone establishes facts."""

import gzip
import io
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from disaster_monitor.domain.collection import (
    CollectionProviderError,
)
from disaster_monitor.domain.hazards.news_classification import disasters_in_text
from disaster_monitor.domain.news import NewsFeedItem
from disaster_monitor.infrastructure.news.gdelt_index import (
    GdeltIndexProvider,
    archive_publisher,
)

_MINUTE_ORDER = (1, 2, 0, *range(3, 15))
_NOTICE = (
    "GDELT public archive: supported-hazard headline leads only. "
    "Archive dates describe indexing, never publisher publication or event onset. "
    "Publisher retrieval determines reporting-window eligibility. "
    "Continuation checks every index minute, prioritizing heartbeat minutes; "
    "a cold historical scan can require thousands of requests. "
    "The newest five minutes, unsupported headline wording and hazards mentioned "
    "only in article bodies are not covered."
)


class GdeltArchiveCollectionProvider(GdeltIndexProvider):
    source_id = "gdelt-archive-discovery"
    index_availability_delay = timedelta(minutes=5)
    queries = ("supported-hazard-headlines",)
    endpoint = "https://data.gdeltproject.org/gdeltv5/weblegacy/ngrams/"

    _step = timedelta(minutes=1)
    _notice = _NOTICE
    _missing_notice = (
        "GDELT archive HTTP404: a requested index file was unavailable. "
        "Requested minute bounds remain in the collection journal. "
        "This does not establish absence of reporting."
    )
    _invalid_notice = "GDELT archive excluded {} invalid metadata rows."
    _cursor_error = "GDELT archive continuation is invalid."
    _decoded_limit_error = "Archive decoded byte bound must be between1000 and16000000."
    _decoded_limit = 16_000_000
    _download_limit = 2_000_000

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 15,
        minimum_interval: float = 1,
        maximum_decoded_bytes: int = 8_000_000,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        super().__init__(
            client=client,
            timeout_seconds=timeout_seconds,
            minimum_interval=minimum_interval,
            maximum_decoded_bytes=maximum_decoded_bytes,
            clock=clock,
        )

    def _floor(self, stamp: datetime) -> datetime:
        return stamp.replace(second=0, microsecond=0)

    def _select_stamp(self, start: datetime, last: datetime, offset: int) -> datetime:
        # Visit all occurrences of each heartbeat minute, newest first.
        heartbeat = timedelta(minutes=15)
        for minute in _MINUTE_ORDER:
            latest = last - timedelta(minutes=(last.minute - minute) % 15)
            count = (latest - start) // heartbeat + 1
            if offset < count:
                return latest - offset * heartbeat
            offset -= count
        raise AssertionError("Archive position must be inside the reporting window.")

    def _filename(self, stamp: str, query: str) -> str:
        return stamp + ".toc.json.gz"

    def _leads(
        self, body: bytes, stamp: datetime, filename: str, url: str
    ) -> tuple[tuple[NewsFeedItem, ...], int]:
        try:
            if body[:2] == b"\x1f\x8b":
                with gzip.GzipFile(fileobj=io.BytesIO(body)) as archive:
                    body = archive.read(self._maximum_decoded_bytes + 1)
            if len(body) > self._maximum_decoded_bytes:
                raise CollectionProviderError(
                    "invalid_response", "GDELT archive exceeded the decoded byte limit."
                )
            # Unicode separators can be literal characters inside JSON strings.
            lines = [line.decode("utf8") for line in body.splitlines()]
            if len(lines) > 50_000 or not any(line.strip() for line in lines):
                raise ValueError("Archive has no bounded record list")
            rows = [json.loads(line) for line in lines if line.strip()]
            if any(not isinstance(row, dict) for row in rows):
                raise ValueError("Archive rows must be objects")
        except (ValueError, UnicodeError, OSError, EOFError) as error:
            raise CollectionProviderError(
                "invalid_response", "GDELT archive is malformed or invalid."
            ) from error
        leads: dict[str, NewsFeedItem] = {}
        invalid = 0
        for row in rows:
            lead = _lead(row, stamp, url)
            if lead is None:
                invalid += 1
            elif disasters_in_text(lead.title):
                leads.setdefault(lead.canonical_url, lead)
        return tuple(leads.values()), invalid


def _lead(
    row: dict[str, Any], minute: datetime, archive_url: str
) -> NewsFeedItem | None:
    title, url, identifier = row.get("title"), row.get("url"), row.get("ID")
    if (
        not isinstance(title, str)
        or not title.strip()
        or len(title) > 2000
        or not isinstance(url, str)
        or len(url) > 4096
        or type(identifier) is not int
        or identifier < 0
        or not isinstance(row.get("date"), str)
    ):
        return None
    host = archive_publisher(url)
    if host is None:
        return None
    try:
        stamp = datetime.fromisoformat(row["date"].replace("Z", "+00:00"))
        if stamp.tzinfo is None or stamp.astimezone(UTC) != minute:
            return None
        return NewsFeedItem(
            external_id=f"{archive_url}#{identifier}",
            publisher=host,
            title=title.strip(),
            canonical_url=url,
            published_at=None,
            updated_at=None,
            indexed_at=minute,
            discovery_hint=title.strip(),
            search_title=" ".join(title.split())[:300],
        )
    except ValueError:
        return None
