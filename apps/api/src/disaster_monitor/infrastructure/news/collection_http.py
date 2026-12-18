"""One bounded provider request per durable attempt; queue time is not network time."""

import asyncio
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic

import httpx

from disaster_monitor.domain.collection import CollectionProviderError, FailureOutcome
from disaster_monitor.infrastructure.disaster.http_backoff import retry_after_seconds
from disaster_monitor.infrastructure.http_adapter import ResponseTooLarge, read_bounded

from .request_schedule import NewsJsonSnapshot


@dataclass(frozen=True, slots=True)
class CollectionHttpResponse:
    body: bytes
    retrieved_at: datetime
    status_code: int = 200
    redirect_location: str | None = None


class CollectionHttp:
    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 15,
        minimum_interval: float = 1,
        maximum_bytes: int = 2_000_000,
        user_agent: str = "DisasterMonitorDiscovery/1.0",
    ) -> None:
        self._client = client or httpx.AsyncClient(
            timeout=timeout_seconds, trust_env=False
        )
        self._owns_client = client is None
        self._timeout = timeout_seconds
        self._interval = minimum_interval
        self._maximum_bytes = maximum_bytes
        self._user_agent = user_agent
        self._lock = asyncio.Lock()
        self._next_request = 0.0

    async def get_json(self, url: str, params: dict[str, str]) -> NewsJsonSnapshot:
        response = await self.get_bytes(url, params)
        try:
            return NewsJsonSnapshot(json.loads(response.body), response.retrieved_at)
        except (ValueError, RecursionError) as error:
            raise CollectionProviderError(
                "invalid_response", "News service returned malformed JSON."
            ) from error

    async def get_bytes(
        self,
        url: str,
        params: dict[str, str],
        *,
        accepted_statuses: tuple[int, ...] = (200,),
    ) -> CollectionHttpResponse:
        return await self._request_bytes(
            "GET", url, params, accepted_statuses=accepted_statuses
        )

    async def post_bytes(self, url: str, data: bytes) -> CollectionHttpResponse:
        return await self._request_bytes("POST", url, {}, data=data)

    async def _request_bytes(
        self,
        method: str,
        url: str,
        params: dict[str, str],
        *,
        data: bytes | None = None,
        accepted_statuses: tuple[int, ...] = (200,),
    ) -> CollectionHttpResponse:
        async with self._lock:
            await asyncio.sleep(max(0, self._next_request - monotonic()))
            self._next_request = monotonic() + self._interval
            try:
                async with asyncio.timeout(self._timeout):
                    headers = {"User-Agent": self._user_agent}
                    if data is not None:
                        headers["Content-Type"] = (
                            "application/x-www-form-urlencoded;charset=UTF-8"
                        )
                    async with self._client.stream(
                        method,
                        url,
                        params=params or None,
                        content=data,
                        follow_redirects=False,
                        headers=headers,
                    ) as response:
                        if response.status_code not in accepted_statuses:
                            outcome: FailureOutcome = (
                                "rate_limited"
                                if response.status_code == 429
                                else "access_refused"
                                if response.status_code in (401, 403)
                                else "transport_failed"
                                if response.status_code >= 500
                                or response.status_code == 408
                                else "invalid_response"
                            )
                            raise CollectionProviderError(
                                outcome,
                                f"News service HTTP {response.status_code}.",
                                retry_after_seconds(
                                    response.headers.get("Retry-After")
                                ),
                            )
                        body = await read_bounded(response, self._maximum_bytes)
                        return CollectionHttpResponse(
                            body,
                            datetime.now(UTC),
                            response.status_code,
                            response.headers.get("Location"),
                        )
            except ResponseTooLarge as error:
                raise CollectionProviderError(
                    "invalid_response", "News response exceeded the byte limit."
                ) from error
            except httpx.DecodingError as error:
                raise CollectionProviderError(
                    "invalid_response", "News response decoding failed."
                ) from error
            except (httpx.TransportError, TimeoutError) as error:
                raise CollectionProviderError(
                    "transport_failed", "News service transport failed or timed out."
                ) from error

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
