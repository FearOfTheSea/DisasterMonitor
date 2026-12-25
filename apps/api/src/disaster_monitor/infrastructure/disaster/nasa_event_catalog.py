"""Common acquisition bounds and record admission for NASA event catalogs."""

import re
from abc import ABC, abstractmethod
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from disaster_monitor.application.disaster import (
    DisasterQuery,
    ProviderBatch,
    ProviderIssue,
    WorldwideDisasterEvent,
    WorldwideDisasterQuery,
    worldwide_retrieval_time_bounds,
)
from disaster_monitor.domain.disaster import Country, Disaster, DisasterEvent
from disaster_monitor.infrastructure.disaster.errors import empty_result
from disaster_monitor.infrastructure.disaster.feed_adapter import (
    OptionalGeographyFeedAdapter,
)

_MAX_TIME_WINDOW_DAYS = 30


def trimmed_text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def require_mapping(value: object, label: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} is not an object")
    return value


def strict_iso_timestamp(value: object, label: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} is missing")
    text = value.strip()
    # fromisoformat silently carries overflowing offset minutes into hours.
    offset = re.search(r"[+-]\d{2}:?(\d{2})(?::?(\d{2}))?(?:[.,]\d+)?$", text)
    if offset and any(int(part) >= 60 for part in offset.groups("0")):
        raise ValueError(f"{label} has an invalid UTC offset")
    try:
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is not None:
            return parsed.astimezone(UTC)
    except (ValueError, OverflowError) as error:
        raise ValueError(f"{label} is invalid") from error
    raise ValueError(f"{label} is not timezone-aware")


def catalog_time_window(
    query: DisasterQuery | WorldwideDisasterQuery, *, now: datetime
) -> tuple[datetime, datetime]:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("The provider clock must be timezone-aware")
    if isinstance(query, WorldwideDisasterQuery):
        start, end = worldwide_retrieval_time_bounds(query, now=now)
    else:
        end = query.date_to or now
        start = query.date_from or now - timedelta(days=max(1, query.time_window_days))
    start = start.astimezone(UTC)
    end = end.astimezone(UTC)
    if end < start:
        raise ValueError("The query time window is inverted")
    if end - start > timedelta(days=_MAX_TIME_WINDOW_DAYS):
        start = end - timedelta(days=_MAX_TIME_WINDOW_DAYS)
    return start, end


class NasaEventCatalog(OptionalGeographyFeedAdapter, ABC):
    """Own the query scope and HTTP client lifecycle of a NASA event catalog."""

    provider_name: str
    _disaster: Disaster
    _duplicate_label: str

    @abstractmethod
    async def _find(
        self,
        query: DisasterQuery | WorldwideDisasterQuery,
        *,
        now: datetime,
        country: Country | None,
    ) -> ProviderBatch[WorldwideDisasterEvent | DisasterEvent]:
        """Read and normalize the provider's records for this query."""

    async def find_recent_events(
        self, query: DisasterQuery, *, now: datetime
    ) -> ProviderBatch[DisasterEvent]:
        if not isinstance(query, DisasterQuery) or query.disaster is not self._disaster:
            return ProviderBatch()
        result = await self._find(query, now=now, country=query.country)
        return result.records_of_type(DisasterEvent)

    async def find_worldwide_events(
        self, query: WorldwideDisasterQuery, *, now: datetime
    ) -> ProviderBatch[WorldwideDisasterEvent]:
        if (
            not isinstance(query, WorldwideDisasterQuery)
            or query.disaster is not self._disaster
            or query.limit <= 0
        ):
            return ProviderBatch()
        result = await self._find(query, now=now, country=None)
        return result.records_of_type(WorldwideDisasterEvent)

    def _finalize_records(
        self,
        records: list[WorldwideDisasterEvent | DisasterEvent],
        prior_issues: list[ProviderIssue],
    ) -> tuple[
        list[WorldwideDisasterEvent | DisasterEvent],
        list[ProviderIssue],
    ]:
        issues = prior_issues.copy()
        unique: dict[str, WorldwideDisasterEvent | DisasterEvent] = {}
        conflicting: set[str] = set()
        for index, record in enumerate(records):
            if record.event_id in conflicting:
                continue
            previous = unique.get(record.event_id)
            if previous is None:
                unique[record.event_id] = record
                continue
            if previous == record:
                continue
            del unique[record.event_id]
            conflicting.add(record.event_id)
            issues.append(
                ProviderIssue(
                    self.provider_name,
                    f"{self.provider_name}: Conflicting duplicate "
                    "event identities were excluded.",
                    reason_code="duplicate_identity",
                    detail=(
                        f"normalized event {record.event_id!r} "
                        f"at {self._duplicate_label} {index}"
                    ),
                )
            )
        if not unique and not issues:
            issues.append(empty_result(self.provider_name))
        return list(unique.values()), issues

    def _invalid_query(self, error: ValueError) -> ProviderIssue:
        return ProviderIssue(
            self.provider_name,
            f"{self.provider_name}: The normalized query window is invalid.",
            reason_code="invalid_query",
            detail=str(error),
        )
