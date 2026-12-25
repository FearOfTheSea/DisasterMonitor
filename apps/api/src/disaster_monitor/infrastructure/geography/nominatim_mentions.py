"""Opt-in, cached named-place lookup under the configured operator's policy.

The public endpoint is not enabled by default. One process serializes queries at
four per minute, persists results, honors Retry-After and caps new work per scan.
"""

import asyncio
import json
import logging
from datetime import datetime
from pathlib import Path
from time import monotonic
from unicodedata import normalize
from urllib.parse import urlsplit

import httpx
from shapely.errors import GEOSException
from shapely.geometry import shape

from disaster_monitor.application.ports.mention_geography import PlaceResolution
from disaster_monitor.domain.events import (
    EventCoordinate,
    EventGeometry,
    EventGeometryKind,
)
from disaster_monitor.domain.evidence_types import SourceReference
from disaster_monitor.infrastructure.news.request_schedule import (
    NewsRequestError,
    ScheduledNewsJson,
)


class NominatimMentionResolver:
    def __init__(
        self,
        endpoint: str,
        cache_path: Path,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        parsed = urlsplit(endpoint)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
        ):
            raise ValueError("Place resolver requires a configured HTTPS endpoint.")
        self._endpoint = endpoint
        self._path = cache_path
        self._client = client or httpx.AsyncClient(
            timeout=12,
            trust_env=False,
            headers={
                "User-Agent": "DisasterMonitor/1.0 source-place-inspection "
                "(local desktop)"
            },
        )
        self._owns_client = client is None
        self._lock = asyncio.Lock()
        self._schedule = ScheduledNewsJson(
            self._client, minimum_interval=15, timeout_seconds=30
        )
        self._retry_after = 0.0
        try:
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
            self._cache = payload if isinstance(payload, dict) else {}
        except (OSError, ValueError, RecursionError):
            self._cache = {}

    async def resolve(self, place: str, country_context: str | None) -> PlaceResolution:
        place = normalize("NFC", place)
        parts = dict.fromkeys(
            normalize("NFC", part) for part in (place, country_context) if part
        )
        query = ", ".join(parts)[:220]
        async with self._lock:
            cached = _resolution(self._cache.get(query), place)
            if cached is not None:
                return cached
            if monotonic() < self._retry_after:
                return PlaceResolution(
                    "unavailable",
                    detail="Place provider cooldown; source wording retained.",
                )
            try:
                snapshot = await self._schedule.get(
                    self._endpoint,
                    {
                        "q": query,
                        "format": "jsonv2",
                        "limit": "3",
                        "polygon_geojson": "1",
                        "polygon_threshold": "0.005",
                        "accept-language": "en",
                    },
                )
            except (
                NewsRequestError,
                ValueError,
                TypeError,
                httpx.HTTPError,
                TimeoutError,
            ) as error:
                # A longer provider delay must not trigger a second local
                # cooldown when the default 15 minutes have elapsed.
                delay = (
                    error.retry_after_seconds
                    if isinstance(error, NewsRequestError)
                    else None
                )
                self._retry_after = monotonic() + max(900, delay or 0)
                return PlaceResolution(
                    "unavailable",
                    detail="Place provider failed or restricted access; "
                    "source wording retained.",
                )
            payload = {
                "items": snapshot.payload,
                "retrieved_at": snapshot.retrieved_at.isoformat(),
            }
            result = _resolution(payload, place)
            if result is None:
                return PlaceResolution(
                    "unavailable", detail="Invalid place-provider response."
                )
            self._cache.pop(query, None)
            self._cache[query] = payload
            if len(self._cache) > 512:
                self._cache = dict(list(self._cache.items())[-512:])
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self._path.with_suffix(".tmp")
                temporary.write_text(json.dumps(self._cache), encoding="utf-8")
                temporary.replace(self._path)
            except (OSError, RecursionError):
                logging.getLogger(__name__).warning(
                    "Place cache could not be saved. Retaining results in memory."
                )
            return result

    async def aclose(self) -> None:
        await self._schedule.aclose()
        if self._owns_client:
            await self._client.aclose()


def _resolution(payload: object, place: str) -> PlaceResolution | None:
    """Only complete responses, including legitimate empty searches, are reusable."""
    if not isinstance(payload, dict):
        return None
    rows = payload.get("items")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        return None
    try:
        retrieved_at = datetime.fromisoformat(payload["retrieved_at"])
        if retrieved_at.utcoffset() is None:
            return None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    # City centroids cannot establish administrative inspection areas.
    # Judge ambiguity among matching boundary candidates, not raw hits.
    items = [item for item in rows if _named_boundary(item, place)]
    if len(items) != 1:
        return PlaceResolution(
            "ambiguous" if items else "unresolved",
            detail="Multiple or no matching administrative boundaries; "
            "no location selected.",
        )
    item = items[0]
    geo = item["geojson"]
    try:
        polygon = shape(geo)
        if not polygon.is_valid or polygon.is_empty or polygon.geom_type != "Polygon":
            raise ValueError("Invalid geographic polygon")
        coordinates = tuple(EventCoordinate(y, x) for x, y in polygon.exterior.coords)
        if not 4 <= len(coordinates) <= 1000:
            raise ValueError("Place boundary exceeds display budget")
        kind = {"relation": "relation", "way": "way", "node": "node"}.get(
            str(item.get("osm_type"))
        )
        raw_id = item["osm_id"]
        if (
            not isinstance(raw_id, (int, str))
            or not str(raw_id).isascii()
            or not str(raw_id).isdecimal()
        ):
            raise ValueError("Invalid geographic identity")
        identifier = int(raw_id)
        if not kind or identifier <= 0:
            raise ValueError("Missing geographic identity")
        source = SourceReference(
            "osm-nominatim",
            "OpenStreetMap contributors (ODbL)",
            str(item.get("display_name") or place),
            f"https://www.openstreetmap.org/{kind}/{identifier}",
            None,
            None,
            retrieved_at,
            publication_precision="unknown",
        )
        geometry = EventGeometry(
            EventGeometryKind.AREA,
            source,
            coordinates,
            description=f"Administrative area for reported place '{place}'; "
            "simplified OpenStreetMap boundary. Inspection context, "
            "not a damage footprint.",
            estimated=True,
        )
        return PlaceResolution(
            "resolved",
            geometry,
            "Administrative area resolved by OpenStreetMap contributors "
            "(ODbL); not an exact event site or damage footprint.",
        )
    except (ValueError, TypeError, KeyError, IndexError, OverflowError, GEOSException):
        return None


def _named_boundary(value: object, place: str) -> bool:
    if not isinstance(value, dict) or str(value.get("addresstype")) in {
        "country",
        "continent",
    }:
        return False
    name = str(value.get("name") or value.get("display_name") or "").split(",", 1)[0]
    geo = value.get("geojson")
    return (
        normalize("NFC", name.strip()).casefold() == place.casefold()
        and isinstance(geo, dict)
        and geo.get("type") == "Polygon"
    )
