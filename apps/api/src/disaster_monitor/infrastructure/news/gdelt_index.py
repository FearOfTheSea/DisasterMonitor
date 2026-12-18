"""Bounded file retrieval and durable continuation for GDELT archive indexes."""

import ipaddress
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx

from disaster_monitor.domain.collection import (
    CollectionPage,
    CollectionPartition,
    CollectionProviderError,
)
from disaster_monitor.domain.news import NewsFeedItem
from disaster_monitor.infrastructure.news.collection_http import CollectionHttp
from disaster_monitor.infrastructure.news.public_documents import public_document_host

_STAMP = "%Y%m%d%H%M%S"


class GdeltIndexProvider:
    supports_alternates = False
    supports_time_filter = True
    index_availability_delay: timedelta
    queries: tuple[str, ...]
    endpoint: str
    _step: timedelta
    _notice: str
    _missing_notice: str
    _invalid_notice: str
    _cursor_error: str
    _default_timeout: float
    _default_decoded_bytes: int
    _decoded_limit: int
    _download_limit: int

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float | None = None,
        minimum_interval: float = 1,
        maximum_decoded_bytes: int | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if maximum_decoded_bytes is None:
            maximum_decoded_bytes = self._default_decoded_bytes
        if not 1000 <= maximum_decoded_bytes <= self._decoded_limit:
            raise ValueError(
                f"Decoded byte limit must be between 1000 and {self._decoded_limit}."
            )
        self._maximum_decoded_bytes = maximum_decoded_bytes
        self._clock = clock or (lambda: datetime.now(UTC))
        self._http = CollectionHttp(
            client=client,
            timeout_seconds=self._default_timeout
            if timeout_seconds is None
            else timeout_seconds,
            minimum_interval=minimum_interval,
            maximum_bytes=self._download_limit,
        )

    async def fetch_page(self, partition: CollectionPartition) -> CollectionPage:
        position = self._position(partition)
        if position is None:
            return CollectionPage(saturated=True, notices=(self._notice,))
        start, last, count, offset = position
        stamp = self._select_stamp(start, last, offset)
        filename = self._filename(stamp.strftime(_STAMP), partition.query)
        url = self.endpoint + filename
        response = await self._http.get_bytes(url, {}, accepted_statuses=(200, 404))
        notices = [self._notice]
        leads: tuple[NewsFeedItem, ...] = ()
        if response.status_code == 404:
            notices.append(self._missing_notice)
        else:
            leads, invalid = self._leads(response.body, stamp, filename, url)
            if invalid:
                notices.append(self._invalid_notice.format(invalid))
        return CollectionPage(
            leads=leads,
            next_cursor=f"{last.strftime(_STAMP)}:{offset + 1}"
            if offset + 1 < count
            else None,
            saturated=True,
            notices=tuple(notices),
            requested_start=stamp,
            requested_end=stamp + self._step,
        )

    def _position(
        self, partition: CollectionPartition
    ) -> tuple[datetime, datetime, int, int] | None:
        def invalid() -> CollectionProviderError:
            return CollectionProviderError("invalid_response", self._cursor_error)

        if (
            partition.query not in self.queries
            or partition.alternate_for
            or partition.end - partition.start > timedelta(days=32)
        ):
            raise invalid()
        lower = self._floor(partition.start.astimezone(UTC))
        if lower < partition.start:
            lower += self._step
        safe = self._clock().astimezone(UTC) - self.index_availability_delay
        upper = self._floor(min(partition.end - timedelta(microseconds=1), safe))
        offset = 0
        if partition.cursor:
            if not re.fullmatch(r"\d{14}:\d{1,5}", partition.cursor):
                raise invalid()
            text, index = partition.cursor.split(":")
            try:
                frozen = datetime.strptime(text, _STAMP).replace(tzinfo=UTC)
            except ValueError as error:
                raise invalid() from error
            if self._floor(frozen) != frozen or not lower <= frozen <= upper:
                raise invalid()
            upper, offset = frozen, int(index)
        count = (upper - lower) // self._step + 1
        if count <= 0 and not partition.cursor:
            return None
        if not 0 <= offset < count:
            raise invalid()
        return lower, lower + (count - 1) * self._step, count, offset

    def _floor(self, stamp: datetime) -> datetime:
        raise NotImplementedError

    def _select_stamp(self, start: datetime, last: datetime, offset: int) -> datetime:
        return last - self._step * offset

    def _filename(self, stamp: str, query: str) -> str:
        raise NotImplementedError

    def _leads(
        self, body: bytes, stamp: datetime, filename: str, url: str
    ) -> tuple[tuple[NewsFeedItem, ...], int]:
        raise NotImplementedError

    async def aclose(self) -> None:
        await self._http.aclose()


def archive_publisher(url: str) -> str | None:
    host = public_document_host(url)
    if host is None:
        return None
    try:
        return host if ipaddress.ip_address(host).is_global else None
    except ValueError:
        # The document reader resolves and pins publisher hostnames.
        return host
