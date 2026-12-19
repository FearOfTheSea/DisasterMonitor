"""Consumer-owned seams for resumable discovery, acquisition and article retrieval."""

from datetime import datetime, timedelta
from typing import Protocol, runtime_checkable

from disaster_monitor.application.ports.discovery import DiscoveryStore
from disaster_monitor.domain.collection import (
    ClaimedCollectionWork,
    CollectionPage,
    CollectionPartition,
    CollectionSnapshot,
    FailureOutcome,
    WorkKind,
)
from disaster_monitor.domain.discovery import DiscoveryArticle, DiscoveryRun
from disaster_monitor.domain.news import NewsFeedItem

ARTICLE_RETRIEVAL_PROVIDER = "publisher-articles"
COLLECTION_RATE_LIMIT_MINIMUM_SECONDS = 900


class CollectionProvider(Protocol):
    source_id: str

    @property
    def queries(self) -> tuple[str, ...]:
        """Return a stable query snapshot for one collection planning call."""
        ...

    supports_alternates: bool
    supports_time_filter: bool

    async def fetch_page(self, partition: CollectionPartition) -> CollectionPage: ...


@runtime_checkable
class ImmutableIndexProvider(Protocol):
    """An archive whose closed index-time windows can be reused unchanged."""

    index_availability_delay: timedelta


@runtime_checkable
class HistoricalReportSearchProvider(Protocol):
    """A dated index with one dedicated historical publication query."""

    historical_report_query: str


@runtime_checkable
class PublisherCitationProvider(Protocol):
    """An official API that can resolve its own public report citations."""

    def publisher_citation_partition(
        self, url: str, *, observed_at: datetime, generation: str
    ) -> CollectionPartition | None: ...


class CollectionArticleReader(Protocol):
    async def retrieve(self, lead: NewsFeedItem) -> DiscoveryArticle: ...


class CollectionJournal(DiscoveryStore, Protocol):
    async def attach(
        self,
        run: DiscoveryRun,
        partitions: tuple[CollectionPartition, ...],
        *,
        now: datetime,
        budget: int,
    ) -> None: ...

    async def continue_scan(
        self,
        scan_id: str,
        *,
        now: datetime,
        budget: int,
        partitions: tuple[CollectionPartition, ...] = (),
    ) -> None: ...

    async def claim(
        self, kind: WorkKind, worker: str, *, now: datetime, provider: str | None = None
    ) -> ClaimedCollectionWork | None: ...

    async def commit_page(
        self, work: ClaimedCollectionWork, page: CollectionPage, *, now: datetime
    ) -> bool: ...

    async def commit_article(
        self,
        work: ClaimedCollectionWork,
        article: DiscoveryArticle,
        *,
        now: datetime,
        alternates: tuple[CollectionPartition, ...] = (),
    ) -> bool: ...

    async def fail(
        self,
        work: ClaimedCollectionWork,
        *,
        outcome: FailureOutcome,
        detail: str,
        now: datetime,
        retry_at: datetime | None = None,
        alternates: tuple[CollectionPartition, ...] = (),
    ) -> bool: ...

    async def snapshot(self, scan_id: str, *, now: datetime) -> CollectionSnapshot: ...

    async def finish_pass(self, *, now: datetime) -> None: ...

    async def suspend_at_capacity(
        self, *, now: datetime, scan_ids: tuple[str, ...] = ()
    ) -> None: ...

    async def active_scans(self) -> tuple[str, ...]:
        """Scans with active acquisition or an unfinished terminal projection."""
        ...

    async def next_retry(
        self,
        *,
        now: datetime,
        search_provider: str | None = None,
        available_search_providers: frozenset[str] | None = None,
    ) -> datetime | None: ...


class CollectionRuntime(Protocol):
    async def start(self, days: int = 7) -> DiscoveryRun: ...
    async def get(self, scan_id: str) -> DiscoveryRun: ...
    async def continue_collection(self, scan_id: str) -> DiscoveryRun: ...
    async def wait(self, scan_id: str) -> None: ...
    async def recover(self) -> None: ...
    async def aclose(self) -> None: ...
