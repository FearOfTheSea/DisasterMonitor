"""Shared HTTP lifecycle and request policy for registered disaster feeds."""

from collections.abc import Mapping
from datetime import datetime
from typing import Any

import httpx

from disaster_monitor.application.ports.geography import CountryCatalog
from disaster_monitor.infrastructure.disaster.http import (
    HttpParam,
    SnapshotCapture,
    SourcePayloadRecorder,
    build_snapshot_capture,
    get_json,
)


class FeedAdapter:
    """Bind each request to the feed's registry identity and transport limits."""

    provider_name: str
    source_id: str
    allowed_hosts: frozenset[str]

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        snapshot_recorder: SourcePayloadRecorder | None = None,
        timeout_seconds: float = 10.0,
        max_response_bytes: int = 1_000_000,
    ) -> None:
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds)
        self._owns_client = client is None
        self._snapshot_recorder = snapshot_recorder
        self._max_response_bytes = max_response_bytes

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _capture(
        self, *, parameters: Mapping[str, str], rights_id: str, retrieved_at: datetime
    ) -> SnapshotCapture | None:
        return build_snapshot_capture(
            self._snapshot_recorder,
            source_id=self.source_id,
            parameters=parameters,
            rights_id=rights_id,
            retrieved_at=retrieved_at,
        )

    async def _get_json(
        self,
        url: str,
        *,
        params: Mapping[str, HttpParam],
        capture: SnapshotCapture | None,
        accepted_content_types: frozenset[str] = frozenset(),
    ) -> Any:
        return await get_json(
            self._client,
            url,
            params=params,
            capture=capture,
            allowed_hosts=self.allowed_hosts,
            max_bytes=self._max_response_bytes,
            provider_name=self.provider_name,
            accepted_content_types=accepted_content_types,
        )


class GeographicFeedAdapter(FeedAdapter):
    """Feed requiring a country catalog for event association."""

    def __init__(
        self,
        *,
        geography: CountryCatalog,
        client: httpx.AsyncClient | None = None,
        snapshot_recorder: SourcePayloadRecorder | None = None,
        timeout_seconds: float = 10.0,
        max_response_bytes: int = 1_000_000,
    ) -> None:
        self._geography = geography
        super().__init__(
            client=client,
            snapshot_recorder=snapshot_recorder,
            timeout_seconds=timeout_seconds,
            max_response_bytes=max_response_bytes,
        )


class OptionalGeographyFeedAdapter(FeedAdapter):
    """Feed supporting acquisition without country association."""

    def __init__(
        self,
        *,
        geography: CountryCatalog | None = None,
        client: httpx.AsyncClient | None = None,
        snapshot_recorder: SourcePayloadRecorder | None = None,
        timeout_seconds: float = 10.0,
        max_response_bytes: int = 1_000_000,
    ) -> None:
        super().__init__(
            client=client,
            snapshot_recorder=snapshot_recorder,
            timeout_seconds=timeout_seconds,
            max_response_bytes=max_response_bytes,
        )
        self._geography = geography
