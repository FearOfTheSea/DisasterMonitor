"""GDELT lead discovery and complementary ReliefWeb report pages."""

import asyncio
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx

from disaster_monitor.domain.collection import (
    CollectionPage,
    CollectionPartition,
    CollectionProviderError,
)
from disaster_monitor.domain.discovery import DiscoveryArticle
from disaster_monitor.domain.news import NewsFeedItem
from disaster_monitor.infrastructure.disaster.http_backoff import retry_after_seconds

from .collection_http import CollectionHttp
from .discovery_feed import _QUERIES, ArticleReader
from .feeds import GDELT_ENDPOINT, gdelt_articles, gdelt_parameters
from .public_document_access import PublicAccessDeferred
from .public_documents import PublicDocumentReader
from .publisher_document import parse_publisher_document
from .reliefweb_discovery import (
    _CATEGORIES,
    _FIELDS,
    REPORTS_ENDPOINT,
    configured_app_name,
    reliefweb_citation_page,
    report_page,
    report_parameters,
)

_RELIEFWEB_CITATION = re.compile(
    r"https://reliefweb\.int/(?:node/(?P<node>[0-9]{1,12})|"
    r"report/[\w%-]{1,100}/[\w%-]{1,300})",
    re.ASCII,
)


class GdeltCollectionProvider:
    source_id = "gdelt-discovery"
    supports_alternates = True
    supports_time_filter = True
    queries = _QUERIES
    endpoint = GDELT_ENDPOINT

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        limit: int = 100,
        timeout_seconds: float = 15,
        minimum_interval: float = 5.2,
    ) -> None:
        self._http = CollectionHttp(
            client=client,
            timeout_seconds=timeout_seconds,
            minimum_interval=minimum_interval,
        )
        self._limit = limit

    async def fetch_page(self, partition: CollectionPartition) -> CollectionPage:
        now = datetime.now(UTC)
        if partition.start >= now:
            raise CollectionProviderError(
                "work_deferred",
                "GDELT search window has not started.",
                (partition.start - now).total_seconds() + 1,
            )
        requested_end = min(partition.end, now)
        snapshot = await self._http.get_json(
            self.endpoint,
            gdelt_parameters(
                partition.query, partition.start, requested_end, self._limit
            ),
        )
        try:
            received, leads, overflow = gdelt_articles(
                snapshot.payload, limit=self._limit
            )
        except ValueError as error:
            raise CollectionProviderError("invalid_response", str(error)) from error
        capped = received >= self._limit
        can_split = (
            capped
            and not partition.alternate_for
            and partition.depth < 12
            and requested_end - partition.start >= timedelta(minutes=30)
        )
        children: tuple[CollectionPartition, ...] = ()
        if can_split:
            middle = partition.start + (requested_end - partition.start) / 2
            children = (
                replace(partition, end=middle, cursor="", depth=partition.depth + 1),
                replace(
                    partition,
                    start=middle,
                    end=requested_end,
                    cursor="",
                    depth=partition.depth + 1,
                ),
            )
        invalid = received - overflow - len(leads)
        notices = []
        if invalid:
            notices.append(f"GDELT excluded {invalid} invalid leads.")
        if overflow:
            notices.append(f"GDELT returned {overflow} leads beyond the request limit.")
        return CollectionPage(
            requested_start=partition.start,
            requested_end=requested_end,
            leads=leads,
            children=children,
            saturated=bool(invalid) or (capped and not can_split),
            notices=tuple(notices),
        )

    async def aclose(self) -> None:
        await self._http.aclose()


class ReliefWebCollectionProvider:
    source_id = "reliefweb-discovery"
    supports_alternates = False
    supports_time_filter = True
    queries = _CATEGORIES
    endpoint = REPORTS_ENDPOINT

    def __init__(
        self,
        *,
        app_name: str | None,
        client: httpx.AsyncClient | None = None,
        limit: int = 20,
        timeout_seconds: float = 15,
        minimum_interval: float = 1,
    ) -> None:
        self._app_name = configured_app_name(app_name)
        self._limit = limit
        self._http = CollectionHttp(
            client=client,
            timeout_seconds=timeout_seconds,
            minimum_interval=minimum_interval,
        )

    async def fetch_page(self, partition: CollectionPartition) -> CollectionPage:
        if not self._app_name:
            raise CollectionProviderError(
                "access_refused", "ReliefWeb needs an approved configured appname."
            )
        if partition.publisher_document_alternate:
            return await self._fetch_citation(partition)
        cursor = partition.cursor or "0"
        try:
            if not cursor.isascii() or not cursor.isdecimal():
                raise ValueError("Expected an unsigned decimal offset")
            offset = int(cursor)
        except ValueError as error:
            raise CollectionProviderError(
                "invalid_response", "ReliefWeb continuation is invalid."
            ) from error
        params = report_parameters(
            self._app_name,
            partition.query,
            partition.start,
            partition.end,
            offset=offset,
            limit=self._limit,
        )
        snapshot = await self._http.get_json(self.endpoint, params)
        try:
            page = report_page(
                snapshot.payload,
                retrieved_at=snapshot.retrieved_at,
                offset=offset,
                limit=self._limit,
            )
        except ValueError as error:
            raise CollectionProviderError("invalid_response", str(error)) from error
        return CollectionPage(
            requested_start=partition.start,
            requested_end=partition.end,
            articles=page.articles,
            next_cursor=str(page.next_offset) if page.next_offset is not None else None,
            saturated=page.gap,
            notices=page.notices,
        )

    def publisher_citation_partition(
        self, url: str, *, observed_at: datetime, generation: str
    ) -> CollectionPartition | None:
        if not self._app_name or not _RELIEFWEB_CITATION.fullmatch(url):
            return None
        day = observed_at.astimezone(UTC).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return CollectionPartition(
            self.source_id,
            url,
            day,
            day + timedelta(days=1),
            generation=generation,
            alternate_for=url,
            publisher_document_alternate=True,
        )

    async def _fetch_citation(self, partition: CollectionPartition) -> CollectionPage:
        url = partition.query
        match = _RELIEFWEB_CITATION.fullmatch(url)
        if not match or partition.alternate_for != url or partition.cursor:
            raise CollectionProviderError(
                "invalid_response", "ReliefWeb citation identity is invalid."
            )
        node = match["node"]
        params = {
            "appname": self._app_name,
            "filter[field]": "id" if node else "url_alias",
            "filter[value]": node or url,
            "limit": "2",
            **{
                f"fields[include][{i}]": field
                for i, field in enumerate((*_FIELDS, "url_alias", "status", "file"))
            },
        }
        snapshot = await self._http.get_json(self.endpoint, params)
        return reliefweb_citation_page(
            snapshot.payload,
            citation=url,
            identity_field="url" if node else "url_alias",
            retrieved_at=snapshot.retrieved_at,
        )

    async def aclose(self) -> None:
        await self._http.aclose()


class PublicCollectionArticleReader:
    def __init__(
        self, *, reader: ArticleReader | None = None, timeout_seconds: float = 15
    ) -> None:
        self._reader = reader or PublicDocumentReader(timeout_seconds=timeout_seconds)
        self._timeout = timeout_seconds

    async def retrieve(self, lead: NewsFeedItem) -> DiscoveryArticle:
        try:
            async with asyncio.timeout(self._timeout):
                document = await self._reader.read(lead.canonical_url)
                # Publisher metadata sets publication; provider age stays separate.
                article = await parse_publisher_document(
                    document, lead, retrieved_at=datetime.now(UTC)
                )
        except PublicAccessDeferred as error:
            raise CollectionProviderError(
                "policy_deferred", str(error), error.retry_after_seconds
            ) from error
        except (
            TimeoutError,
            httpx.TimeoutException,
            httpx.NetworkError,
            httpx.RemoteProtocolError,
        ) as error:
            raise CollectionProviderError(
                "transport_failed", "Publisher request interrupted."
            ) from error
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            delay = retry_after_seconds(error.response.headers.get("Retry-After"))
            raise CollectionProviderError(
                "rate_limited" if status == 429 else "article_unavailable",
                f"Publisher HTTP {status}; article access unavailable.",
                delay,
            ) from error
        except ValueError as error:
            raise CollectionProviderError(
                "article_unavailable", str(error)[:200]
            ) from error
        if (
            not article.text.strip()
            and article.source.published_at is None
            and not article.document_leads
        ):
            raise CollectionProviderError(
                "article_unavailable",
                "Retrieved page has no publisher text or publication evidence.",
            )
        return article
