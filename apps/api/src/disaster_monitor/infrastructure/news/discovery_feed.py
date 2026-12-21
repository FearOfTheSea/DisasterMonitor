"""Partitioned GDELT leads enriched from public publisher article metadata."""

import asyncio
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Protocol

import httpx

from disaster_monitor.domain.discovery import (
    AcquisitionAudit,
    DiscoveryArticle,
    DiscoveryBatch,
    ReportingInterval,
)
from disaster_monitor.domain.evidence_types import SourceReference
from disaster_monitor.domain.news import NewsFeedItem

from .feeds import GDELT_ENDPOINT, gdelt_articles, gdelt_parameters
from .public_documents import PublicDocumentReader
from .publisher_document import PublisherDocument, parse_publisher_document
from .request_schedule import NewsRequestError, ScheduledNewsJson

_QUERIES = (
    "earthquake",
    "flood",
    "wildfire",
    "landslide",
    "drought",
    "(hurricane OR typhoon OR cyclone)",
    '("volcanic eruption" OR "volcano erupts")',
)


class ArticleReader(Protocol):
    async def read(self, url: str) -> PublisherDocument: ...


class GdeltDiscoveryFeed:
    source_id = "gdelt-discovery"
    endpoint = GDELT_ENDPOINT

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        reader: ArticleReader | None = None,
        maximum_records: int = 100,
        maximum_queries: int = 35,
        maximum_articles: int = 400,
        timeout_seconds: float = 15,
        minimum_request_interval: float = 5.2,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._client = client or httpx.AsyncClient(
            timeout=timeout_seconds, trust_env=False
        )
        self._owns_client = client is None
        self._reader = reader or PublicDocumentReader(timeout_seconds=timeout_seconds)
        self._maximum_records = maximum_records
        self._maximum_queries = maximum_queries
        self._maximum_articles = maximum_articles
        self._timeout = timeout_seconds
        self._clock = clock
        self._article_cache: OrderedDict[
            NewsFeedItem, tuple[float, DiscoveryArticle]
        ] = OrderedDict()
        self._article_tasks: dict[NewsFeedItem, asyncio.Task[DiscoveryArticle]] = {}
        self._schedule = ScheduledNewsJson(
            self._client,
            minimum_interval=minimum_request_interval,
            timeout_seconds=timeout_seconds,
        )

    async def aclose(self) -> None:
        article_tasks = tuple(self._article_tasks.values())
        for task in article_tasks:
            task.cancel()
        await asyncio.gather(*article_tasks, return_exceptions=True)
        await self._schedule.aclose()
        if self._owns_client:
            await self._client.aclose()

    async def discover(
        self, *, interval: ReportingInterval
    ) -> AsyncIterator[DiscoveryBatch]:
        # Breadth first: every category gets an initial query before splitting caps.
        pending = [(query, interval.start, interval.end) for query in _QUERIES]
        calls = 0
        seen: set[str] = set()
        category_counts = dict.fromkeys(_QUERIES, 0)
        remaining_reads = max(0, self._maximum_articles)
        share = remaining_reads // len(_QUERIES)
        deferred: list[tuple[str, tuple[NewsFeedItem, ...]]] = []
        while pending or deferred:
            request = bool(
                pending
                and calls < self._maximum_queries
                and (remaining_reads or calls < len(_QUERIES))
            )
            if not request and not deferred:
                break
            try:
                if request:
                    query, start, end = pending.pop(0)
                    calls += 1
                    snapshot = await self._schedule.get(
                        self.endpoint,
                        gdelt_parameters(query, start, end, self._maximum_records),
                    )
                    received, leads, overflow = gdelt_articles(
                        snapshot.payload,
                        start=start,
                        end=end,
                        limit=self._maximum_records,
                    )
                    capped = received >= self._maximum_records
                    can_split = end - start >= timedelta(minutes=30)
                    if capped and can_split:
                        middle = start + (end - start) / 2
                        pending.extend(((query, start, middle), (query, middle, end)))
                else:
                    # Spend unused category shares without another index request.
                    query, leads = deferred.pop(0)
                    received, overflow = len(leads), 0
                    capped = can_split = False
                candidates: dict[str, NewsFeedItem] = {}
                for lead in leads:
                    if lead.canonical_url not in seen:
                        candidates.setdefault(lead.canonical_url, lead)
                invalid_leads = received - overflow - len(leads)
                duplicates = len(leads) - len(candidates)
                # Reserve a fair share only for categories still in the queue.
                # Remainders and unused shares can fund actual publisher reads.
                allowance = remaining_reads
                if request:
                    waiting = {entry[0] for entry in pending} - {query}
                    reserved = sum(max(0, share - category_counts[q]) for q in waiting)
                    if share:
                        allowance -= reserved
                    elif waiting:
                        allowance = min(1, remaining_reads)
                available = list(candidates.values())
                items = available[:allowance]
                excluded = len(available) - len(items)
                if excluded and remaining_reads > allowance:
                    # Account for these rows once, when their final outcome is known.
                    deferred.append((query, tuple(available[allowance:])))
                    received -= excluded
                    excluded = 0
                seen.update(item.canonical_url for item in items)
                remaining_reads -= len(items)
                category_counts[query] += len(items)
                articles, failures = await self._read_leads(items)
                issues: list[str] = []
                if overflow:
                    issues.append(
                        f"GDELT returned {overflow} leads beyond the request limit."
                    )
                if invalid_leads:
                    issues.append(
                        f"{invalid_leads} invalid or non-HTTPS leads excluded."
                    )
                issues.extend(
                    f"{reason}; lead retained with unknown publication time."
                    for reason in failures
                )
                if excluded:
                    issues.append(
                        f"{query}: article budget reached; remaining leads uncollected."
                    )
                yield DiscoveryBatch(
                    acquisition=(
                        AcquisitionAudit(
                            provider=self.source_id,
                            partition=query,
                            leads_received=received,
                            invalid_leads=invalid_leads,
                            duplicate_urls=duplicates,
                            budget_excluded=excluded + overflow,
                            article_attempts=len(items),
                            article_failures=len(failures),
                        ),
                    ),
                    articles=articles,
                    issues=tuple(dict.fromkeys(issues)),
                    successful_operations=int(request),
                    truncated=bool(excluded or invalid_leads)
                    or (capped and not can_split),
                )
            except NewsRequestError as error:
                yield DiscoveryBatch(
                    failed_operations=1,
                    issues=(
                        f"GDELT {query}: {error}; "
                        f"{len(pending)} partitions unattempted. "
                        "Other configured discovery sources continue.",
                    ),
                )
                pending.clear()
            except Exception as error:
                yield DiscoveryBatch(
                    failed_operations=1,
                    issues=(
                        f"GDELT {query}: partition failed ({type(error).__name__}).",
                    ),
                )
        if pending:
            budget = "query" if remaining_reads else "article"
            yield DiscoveryBatch(
                truncated=True,
                issues=(f"GDELT {budget} budget reached; partitions remain.",),
            )

    async def _read_leads(
        self, items: list[NewsFeedItem]
    ) -> tuple[tuple[DiscoveryArticle, ...], list[str]]:
        articles: list[DiscoveryArticle] = []
        unavailable: list[DiscoveryArticle] = []
        failures: list[str] = []
        for offset in range(0, len(items), 4):
            group = items[offset : offset + 4]
            results = await asyncio.gather(
                *(self._article(item) for item in group), return_exceptions=True
            )
            for item, result in zip(group, results, strict=True):
                if not isinstance(result, BaseException):
                    articles.append(result)
                    continue
                reason = _access_failure(result)
                failures.append(reason)
                unavailable.append(
                    DiscoveryArticle(
                        source=SourceReference(
                            source_id=self.source_id,
                            publisher=item.publisher,
                            title=item.title,
                            canonical_url=item.canonical_url,
                            published_at=None,
                            updated_at=None,
                            retrieved_at=datetime.now(UTC),
                        ),
                        text="",
                        indexed_at=item.indexed_at,
                        access_issue=reason,
                    )
                )
        return (*articles, *unavailable), failures

    async def _article(self, item: NewsFeedItem) -> DiscoveryArticle:
        # Parsed articles retain the lead’s title, publisher and indexing time.
        cached = self._article_cache.get(item)
        if cached and self._clock() - cached[0] < 300:
            return cached[1]
        task = self._article_tasks.get(item)
        if task is None:
            task = asyncio.create_task(self._read_article(item))
            self._article_tasks[item] = task
            task.add_done_callback(
                lambda done: None if done.cancelled() else done.exception()
            )
        return await asyncio.shield(task)

    async def _read_article(self, item: NewsFeedItem) -> DiscoveryArticle:
        try:
            article = await self._parse_article(item)
            self._article_cache[item] = (self._clock(), article)
            self._article_cache.move_to_end(item)
            while len(self._article_cache) > 128:
                self._article_cache.popitem(last=False)
            return article
        finally:
            self._article_tasks.pop(item, None)

    async def _parse_article(self, item: NewsFeedItem) -> DiscoveryArticle:
        async with asyncio.timeout(self._timeout):
            document = await self._reader.read(item.canonical_url)
            return await parse_publisher_document(
                document, item, retrieved_at=datetime.now(UTC)
            )


def _access_failure(error: BaseException) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        return f"Publisher HTTP {error.response.status_code}: content unavailable"
    if isinstance(error, ValueError):
        return f"Publisher access rejected: {str(error)[:180]}"
    return f"Publisher transport or parsing failed ({type(error).__name__})"
