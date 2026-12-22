"""Consumer-owned ports for breaking-news sensing and candidate persistence."""

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Protocol, runtime_checkable

from disaster_monitor.domain.news import (
    CandidateClock,
    IncidentCandidate,
    NewsFeedItem,
    NewsObservation,
)


class NewsCoverageIncomplete(ValueError):
    """The scheduled scan retained evidence but could not cover its full range."""


class NewsFeedDeferred(ValueError):
    def __init__(self, message: str, retry_at: datetime) -> None:
        super().__init__(message)
        self.retry_at = retry_at


class BreakingNewsFeed(Protocol):
    source_id: str

    async def fetch_since(
        self, *, since: datetime, now: datetime
    ) -> tuple[NewsFeedItem, ...]: ...


@runtime_checkable
class WindowedNewsFeed(BreakingNewsFeed, Protocol):
    def scheduled_batches(
        self, *, since: datetime, now: datetime
    ) -> AsyncIterator[tuple[NewsFeedItem, ...]]: ...


@runtime_checkable
class AcknowledgedNewsFeed(BreakingNewsFeed, Protocol):
    """Commit conditional request headers only after the consumer succeeds."""

    def open_batch(
        self, *, since: datetime, now: datetime
    ) -> AbstractAsyncContextManager[tuple[NewsFeedItem, ...]]: ...


class NewsCandidateStore(Protocol):
    async def append_news_observation(self, observation: NewsObservation) -> bool: ...

    async def read_news_observation(self, observation_id: str) -> NewsObservation: ...

    async def latest_news_updates(
        self, source_id: str, stories: set[tuple[str, str]]
    ) -> dict[tuple[str, str], datetime]: ...

    async def timed_news_observations(
        self, origin: NewsObservation
    ) -> tuple[NewsObservation, ...]: ...

    async def append_incident_candidate(self, candidate: IncidentCandidate) -> bool: ...

    async def latest_incident_candidates(
        self, *, since: datetime, clock: CandidateClock = "news_break_at"
    ) -> tuple[IncidentCandidate, ...]: ...
