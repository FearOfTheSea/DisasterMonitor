"""Shared client lifetime and bounded HTTP response reading."""

from __future__ import annotations

import httpx


class HttpAdapter:
    """Borrow an injected client or own a client with the provider's timeout."""

    def __init__(
        self, client: httpx.AsyncClient | None, timeout_seconds: float
    ) -> None:
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds)
        self._owns_client = client is None

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


class ResponseTooLarge(ValueError):
    """The advertised or decoded response exceeds the caller's byte budget."""


async def read_bounded(response: httpx.Response, limit: int) -> bytes:
    declared = response.headers.get("content-length")
    if declared is not None and declared.isascii() and declared.isdigit():
        digits = declared.lstrip("0") or "0"
        if len(digits) > len(str(limit)) or int(digits) > limit:
            raise ResponseTooLarge("HTTP response exceeded the byte limit.")
    body = bytearray()
    async for chunk in response.aiter_bytes(
        chunk_size=max(1, min(limit + 1, 64 * 1024))
    ):
        if len(body) + len(chunk) > limit:
            raise ResponseTooLarge("HTTP response exceeded the byte limit.")
        body.extend(chunk)
    return bytes(body)
