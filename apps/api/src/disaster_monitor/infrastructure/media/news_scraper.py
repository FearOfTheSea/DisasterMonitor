"""No-key news discovery with registry-bounded source-page media extraction."""

import asyncio
import base64
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from hashlib import sha256
from importlib.resources import files
from typing import Any, cast
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import httpx
from defusedxml import ElementTree

from disaster_monitor.application.media import (
    DisasterMediaCandidate,
    MediaContinuationError,
    MediaCreditKind,
    MediaDiscoveryBatch,
    MediaEventContext,
    MediaRightsStatus,
    MediaUnavailableSource,
    RetrievedMedia,
)
from disaster_monitor.application.ports.image_metadata import image_metadata
from disaster_monitor.infrastructure.disaster.errors import ProviderFailure
from disaster_monitor.infrastructure.disaster.http_backoff import (
    check_cooldown,
    record_failure,
)
from disaster_monitor.infrastructure.media.news_article_parser import (
    _article_metadata,
    _article_photographs,
    _ArticleMetadata,
    _clean_text,
)

_DISCOVERY_URL = "https://www.bing.com/news/search"
_DISCOVERY_HOSTS = frozenset({"www.bing.com"})
_GENERIC_IMAGE_MARKERS = (
    "logo",
    "default",
    "placeholder",
    "favicon",
    "sprite",
    "avatar",
)
_RETRYABLE_STATUS_CODES = frozenset({408, 425, 429, 500, 502, 503, 504})


@dataclass(frozen=True, slots=True)
class PublisherMediaPolicy:
    source_id: str
    display_name: str
    page_hosts: frozenset[str]
    asset_hosts: frozenset[str]
    priority: int
    search_preferred: bool
    noncommercial_only: bool = False
    required_credit: str | None = None
    license_name: str | None = None
    license_url: str | None = None
    asset_path_prefixes: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class _NewsItem:
    title: str
    description: str
    source_page_url: str
    publisher: str
    published_at: datetime | None
    policy: PublisherMediaPolicy


class NewsEventMediaProvider:
    """Discover source pages, then scrape only maintained publisher policies."""

    provider_id = "bounded-news-event-media-v1"

    def __init__(
        self,
        *,
        timeout_seconds: float,
        maximum_page_bytes: int,
        maximum_image_bytes: int,
        candidate_limit: int = 12,
        client: httpx.AsyncClient | None = None,
        noncommercial_use: bool = False,
        rss_search_enabled: bool = False,
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._maximum_page_bytes = maximum_page_bytes
        self._maximum_image_bytes = maximum_image_bytes
        if type(candidate_limit) is not int or candidate_limit < 1:
            raise ValueError("Media candidate limit must be a positive integer.")
        self._candidate_limit = candidate_limit
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds)
        self._owns_client = client is None
        self._noncommercial_use = noncommercial_use
        self._rss_search_enabled = rss_search_enabled
        self._policies = _load_policies()
        self._by_page_host = {
            host: policy for policy in self._policies for host in policy.page_hosts
        }
        self._by_source_id = {item.source_id: item for item in self._policies}

    async def discover(
        self,
        context: MediaEventContext,
        *,
        now: datetime,
        cursor: str | None = None,
        maximum_candidates: int = 72,
    ) -> tuple[DisasterMediaCandidate, ...] | MediaDiscoveryBatch:
        if type(maximum_candidates) is not int or not 1 <= maximum_candidates <= 180:
            raise ValueError("Media page must request between 1 and 180 candidates.")
        if context.collected_articles:
            return await self._collected(context, cursor, maximum_candidates)
        if cursor is not None:
            raise MediaContinuationError(
                "This media search has no retained continuation."
            )
        if not self._rss_search_enabled:
            return MediaDiscoveryBatch(
                (),
                warnings=(
                    "Additional photograph search is disabled for this installation. "
                    "Photographs from collected reports remain accessible.",
                ),
            )
        if not context.event_time_known:
            return ()
        del now
        news_items: list[_NewsItem] = []
        preferred_domains = tuple(
            sorted(
                host.removeprefix("www.")
                for policy in self._policies
                if policy.search_preferred
                for host in policy.page_hosts
            )
        )
        searches = await asyncio.gather(
            *(
                self._search_feed(query)
                for query in _search_queries(context, preferred_domains)
            ),
            return_exceptions=True,
        )
        successful_searches = 0
        for result in searches:
            if isinstance(result, BaseException):
                continue
            successful_searches += 1
            news_items.extend(result)
        if successful_searches == 0:
            raise RuntimeError("All bounded event-media searches were unavailable.")
        unique = {item.source_page_url: item for item in news_items}
        ranked = sorted(
            unique.values(),
            key=lambda item: (
                item.policy.priority,
                -item.published_at.timestamp() if item.published_at else float("inf"),
                item.source_page_url,
            ),
        )[: self._candidate_limit * 3]
        candidates: list[DisasterMediaCandidate] = []
        unavailable: list[MediaUnavailableSource] = []
        limit = min(self._candidate_limit, maximum_candidates)
        for start in range(0, len(ranked), self._candidate_limit):
            if len(candidates) >= limit:
                break
            page_batch = ranked[start : start + self._candidate_limit]
            scraped = await asyncio.gather(
                *(self._scrape_item(item) for item in page_batch),
                return_exceptions=True,
            )
            for page, outcome in zip(page_batch, scraped, strict=True):
                if isinstance(outcome, DisasterMediaCandidate):
                    candidates.append(outcome)
                elif isinstance(outcome, Exception):
                    unavailable.append(
                        MediaUnavailableSource(
                            page.source_page_url,
                            page.publisher,
                            _media_access_notice(outcome),
                        )
                    )
        found = tuple(candidates[:limit])
        failed = len(searches) - successful_searches
        if failed or unavailable:
            return MediaDiscoveryBatch(
                found,
                warnings=(
                    f"{failed} of {len(searches)} photo searches were unavailable.",
                )
                if failed
                else (),
                unavailable_sources=tuple(unavailable),
            )
        return found

    async def _collected(
        self, context: MediaEventContext, cursor: str | None, maximum_candidates: int
    ) -> MediaDiscoveryBatch:
        candidates: list[DisasterMediaCandidate] = []
        unavailable: list[MediaUnavailableSource] = []
        scope = context.collection_version
        index, offset, revision = _media_position(
            cursor, scope, len(context.collected_articles)
        )
        visited = 0
        while (
            index < len(context.collected_articles) and visited < self._candidate_limit
        ):
            source = context.collected_articles[index]
            visited += 1
            policy = self._by_page_host.get(
                (urlsplit(source.canonical_url).hostname or "").casefold()
            )
            if policy is None:
                unavailable.append(
                    MediaUnavailableSource(
                        source.canonical_url,
                        source.publisher,
                        (
                            "No maintained publisher media-access policy; no media "
                            "fetched."
                        ),
                    )
                )
                index += 1
                offset, revision = 0, None
                continue
            if policy.noncommercial_only and not self._noncommercial_use:
                unavailable.append(
                    MediaUnavailableSource(
                        source.canonical_url,
                        source.publisher,
                        "Publisher permits only noncommercial use; "
                        "this deployment has not enabled that use.",
                    )
                )
                index += 1
                offset, revision = 0, None
                continue
            try:
                body, kind = await self._bounded_get(
                    source.canonical_url,
                    allowed_hosts=policy.page_hosts,
                    maximum_bytes=self._maximum_page_bytes,
                    accept="text/html, application/xhtml+xml",
                )
                if kind not in {"text/html", "application/xhtml+xml"}:
                    raise ValueError("Publisher did not return HTML.")
                photographs = _article_photographs(
                    body.decode("utf-8", errors="replace"), source.canonical_url
                )
                current_revision = sha256(
                    json.dumps(
                        [
                            (
                                p.image_url,
                                p.caption,
                                p.credit,
                                str(p.published_at),
                                str(p.captured_at),
                            )
                            for p in photographs
                        ]
                    ).encode()
                ).hexdigest()
                if (
                    revision is not None and revision != current_revision
                ) or offset > len(photographs):
                    raise MediaContinuationError(
                        "Source photographs changed during collection. "
                        "Restart photographs to avoid skipping evidence."
                    )
                stop = min(
                    len(photographs),
                    offset + 6,
                    offset + maximum_candidates - len(candidates),
                )
                accepted = 0
                for metadata in photographs[offset:stop]:
                    candidate = self._candidate(
                        _NewsItem(
                            source.title,
                            "",
                            source.canonical_url,
                            source.publisher,
                            source.published_at,
                            policy,
                        ),
                        metadata,
                    )
                    if candidate is not None:
                        candidates.append(candidate)
                        accepted += 1
                offset = stop
                if not accepted and offset == len(photographs):
                    unavailable.append(
                        MediaUnavailableSource(
                            source.canonical_url,
                            source.publisher,
                            "No photograph in this batch met publisher metadata, "
                            "credit, and asset-access policy.",
                        )
                    )
                if offset < len(photographs):
                    revision = current_revision
                    break
            except MediaContinuationError:
                raise
            except Exception as error:
                unavailable.append(
                    MediaUnavailableSource(
                        source.canonical_url,
                        source.publisher,
                        _media_access_notice(error),
                    )
                )
            index += 1
            offset, revision = 0, None
            if len(candidates) >= maximum_candidates:
                break
        next_cursor = (
            _media_cursor(scope, index, offset, revision)
            if index < len(context.collected_articles)
            else None
        )
        return MediaDiscoveryBatch(
            tuple(candidates),
            warnings=(
                (
                    f"Media acquisition checks at most {self._candidate_limit} "
                    f"collected articles and six photographs per article in one batch, "
                    "under maintained publisher policies. Continue collection "
                    "to inspect later photographs and articles. JPEG/PNG and "
                    "storage limits also apply."
                ),
            ),
            unavailable_sources=tuple(unavailable),
            truncated=next_cursor is not None,
            next_cursor=next_cursor,
        )

    async def retrieve(self, candidate: DisasterMediaCandidate) -> RetrievedMedia:
        policy = self._by_source_id.get(candidate.source_id)
        if policy is None:
            raise ValueError("The media candidate has no maintained source policy.")
        if policy.noncommercial_only and not self._noncommercial_use:
            raise ValueError("This publisher requires noncommercial use.")
        if policy.required_credit and (
            policy.required_credit.casefold() not in candidate.credit.casefold()
        ):
            raise ValueError("The photograph lacks the required publisher credit.")
        body, response_type = await self._bounded_get(
            candidate.image_url,
            allowed_hosts=policy.asset_hosts,
            maximum_bytes=self._maximum_image_bytes,
            accept="image/jpeg, image/png",
            asset_policy=policy,
        )
        media_type, width, height = image_metadata(body)
        if response_type and response_type not in {
            media_type,
            "application/octet-stream",
        }:
            raise ValueError("The image response type did not match its content.")
        if width < 320 or height < 180 or width * height > 80_000_000:
            raise ValueError("The source preview dimensions are outside safe bounds.")
        return RetrievedMedia(candidate, body, media_type, width, height)

    async def _search_feed(self, query: str) -> tuple[_NewsItem, ...]:
        parameters = urlencode({"q": query, "format": "rss", "mkt": "en-US"})
        url = f"{_DISCOVERY_URL}?{parameters}"
        body, _ = await self._bounded_get(
            url,
            allowed_hosts=_DISCOVERY_HOSTS,
            maximum_bytes=self._maximum_page_bytes,
            accept="application/rss+xml, application/xml, text/xml",
        )
        return self._parse_feed(body)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _parse_feed(self, body: bytes) -> tuple[_NewsItem, ...]:
        root = ElementTree.fromstring(body)
        if _local_name(root.tag) != "rss" or not any(
            _local_name(child.tag) == "channel" for child in root
        ):
            raise ValueError("Expected an RSS channel for photograph discovery.")
        items: list[_NewsItem] = []
        for element in root.iter():
            if _local_name(element.tag) != "item":
                continue
            values = {
                _local_name(child.tag): (child.text or "").strip() for child in element
            }
            underlying = _underlying_page_url(values.get("link", ""))
            if underlying is None:
                continue
            host = (urlsplit(underlying).hostname or "").casefold().rstrip(".")
            policy = self._by_page_host.get(host)
            if policy is None:
                continue
            if policy.noncommercial_only and not self._noncommercial_use:
                continue
            try:
                published_at = parsedate_to_datetime(values.get("pubDate", ""))
            except (TypeError, ValueError, OverflowError):
                continue
            if published_at.tzinfo is None:
                published_at = published_at.replace(tzinfo=UTC)
            items.append(
                _NewsItem(
                    title=_clean_text(values.get("title", "")),
                    description=_clean_text(values.get("description", "")),
                    source_page_url=underlying,
                    publisher=_clean_text(values.get("Source", ""))
                    or policy.display_name,
                    published_at=published_at,
                    policy=policy,
                )
            )
        return tuple(items)

    async def _scrape_item(self, item: _NewsItem) -> DisasterMediaCandidate | None:
        body, _ = await self._bounded_get(
            item.source_page_url,
            allowed_hosts=item.policy.page_hosts,
            maximum_bytes=self._maximum_page_bytes,
            accept="text/html, application/xhtml+xml",
        )
        text = body.decode("utf-8", errors="replace")
        metadata = _article_metadata(text, item.source_page_url)
        if metadata is None:
            return None
        return self._candidate(item, metadata)

    def _candidate(
        self, item: _NewsItem, metadata: _ArticleMetadata
    ) -> DisasterMediaCandidate | None:
        image_host = (
            (urlsplit(metadata.image_url).hostname or "").casefold().rstrip(".")
        )
        if image_host not in item.policy.asset_hosts or not _asset_path_allowed(
            metadata.image_url, item.policy
        ):
            return None
        if item.policy.noncommercial_only and not self._noncommercial_use:
            return None
        if item.policy.required_credit and (
            metadata.credit is None
            or item.policy.required_credit.casefold() not in metadata.credit.casefold()
        ):
            return None
        lowered_image_url = metadata.image_url.casefold()
        if any(marker in lowered_image_url for marker in _GENERIC_IMAGE_MARKERS):
            return None
        published_at = metadata.published_at or item.published_at
        credit = metadata.credit or item.policy.display_name
        credit_kind = metadata.credit_kind or MediaCreditKind.PUBLISHER
        candidate_material = f"{item.source_page_url}|{metadata.image_url}"
        return DisasterMediaCandidate(
            candidate_id=(
                "media-candidate:"
                f"{sha256(candidate_material.encode('utf-8')).hexdigest()[:24]}"
            ),
            provider_id=self.provider_id,
            source_id=item.policy.source_id,
            publisher=item.policy.display_name,
            source_page_url=item.source_page_url,
            image_url=metadata.image_url,
            article_title=metadata.title or item.title,
            context_text=" ".join(
                value
                for value in (
                    item.title,
                    item.description,
                    metadata.title,
                    metadata.description,
                )
                if value
            ),
            caption=metadata.caption or metadata.title or item.title,
            credit=credit,
            credit_kind=credit_kind,
            published_at=published_at,
            captured_at=metadata.captured_at,
            license_name=item.policy.license_name,
            license_url=item.policy.license_url,
            rights_status=MediaRightsStatus.LICENSED_REUSE
            if item.policy.license_url
            else MediaRightsStatus.SOURCE_PREVIEW,
            source_priority=item.policy.priority,
        )

    async def _bounded_get(
        self,
        url: str,
        *,
        allowed_hosts: frozenset[str],
        maximum_bytes: int,
        accept: str,
        asset_policy: PublisherMediaPolicy | None = None,
    ) -> tuple[bytes, str]:
        check_cooldown(self._client, url)
        for attempt in range(2):
            try:
                return await self._bounded_get_once(
                    url,
                    allowed_hosts=allowed_hosts,
                    maximum_bytes=maximum_bytes,
                    accept=accept,
                    asset_policy=asset_policy,
                )
            except (httpx.TimeoutException, httpx.TransportError):
                if attempt == 0:
                    continue
                raise
            except httpx.HTTPStatusError as error:
                defer = record_failure(
                    self._client,
                    error.response,
                    ProviderFailure(
                        "http_error",
                        retryable=error.response.status_code in _RETRYABLE_STATUS_CODES,
                        http_status=error.response.status_code,
                    ),
                    final_attempt=attempt == 1,
                )
                if (
                    attempt == 0
                    and not defer
                    and error.response.status_code in _RETRYABLE_STATUS_CODES
                ):
                    continue
                raise
        raise RuntimeError("The bounded media request exhausted its retry budget.")

    async def _bounded_get_once(
        self,
        url: str,
        *,
        allowed_hosts: frozenset[str],
        maximum_bytes: int,
        accept: str,
        asset_policy: PublisherMediaPolicy | None = None,
    ) -> tuple[bytes, str]:
        current = url
        for _ in range(4):
            _validate_url(current, allowed_hosts)
            if asset_policy and not _asset_path_allowed(current, asset_policy):
                raise ValueError(
                    "The asset escaped the publisher's registered CDN namespace."
                )
            check_cooldown(self._client, current)
            headers = {
                "Accept": accept,
                "User-Agent": "DisasterMonitor/0.1 event-media-preview",
            }
            async with self._client.stream(
                "GET", current, headers=headers, follow_redirects=False
            ) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    if not location:
                        raise ValueError("The source returned an empty redirect.")
                    current = urljoin(current, location)
                    continue
                response.raise_for_status()
                if response.status_code != 200:
                    raise httpx.HTTPStatusError(
                        "Publisher has not returned completed media content.",
                        request=response.request,
                        response=response,
                    )
                content_length = response.headers.get("content-length")
                if content_length and int(content_length) > maximum_bytes:
                    raise ValueError("The source response exceeds its byte limit.")
                chunks: list[bytes] = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > maximum_bytes:
                        raise ValueError("The source response exceeds its byte limit.")
                    chunks.append(chunk)
                response_type = response.headers.get("content-type", "")
                return b"".join(chunks), response_type.split(";", 1)[0].casefold()
        raise ValueError("The source exceeded the redirect limit.")


def _media_access_notice(error: Exception) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        reason = f"Publisher HTTP {error.response.status_code}"
    elif isinstance(error, httpx.TimeoutException):
        reason = "Publisher request timed out"
    elif isinstance(error, httpx.TransportError):
        reason = "Publisher transport unavailable"
    elif isinstance(error, ValueError):
        reason = "Publisher media response rejected by access/content bounds"
    else:
        reason = "Publisher media access failed or was restricted"
    return f"{reason}; open the source article to inspect publisher-hosted media."


def _load_policies() -> tuple[PublisherMediaPolicy, ...]:
    resource = files("disaster_monitor.infrastructure.media.resources").joinpath(
        "event_media_sources.v1.json"
    )
    payload = json.loads(resource.read_text(encoding="utf-8"))
    raw_sources = cast(list[dict[str, Any]], payload["sources"])
    policies = tuple(
        PublisherMediaPolicy(
            source_id=str(item["source_id"]),
            display_name=str(item["display_name"]),
            page_hosts=frozenset(
                str(value) for value in cast(list[object], item["page_hosts"])
            ),
            asset_hosts=frozenset(
                str(value) for value in cast(list[object], item["asset_hosts"])
            ),
            priority=int(cast(int, item["priority"])),
            search_preferred=bool(item.get("search_preferred", False)),
            noncommercial_only=bool(item.get("noncommercial_only", False)),
            required_credit=item.get("required_credit"),
            license_name=item.get("license_name"),
            license_url=item.get("license_url"),
            asset_path_prefixes=tuple(
                (host, prefix)
                for host, prefix in item.get("asset_path_prefixes", {}).items()
            ),
        )
        for item in raw_sources
    )
    page_hosts = [host for item in policies for host in item.page_hosts]
    if len(page_hosts) != len(set(page_hosts)):
        raise ValueError("Event-media source policies have duplicate page hosts.")
    return policies


def _asset_path_allowed(url: str, policy: PublisherMediaPolicy) -> bool:
    parsed = urlsplit(url)
    prefixes = [
        prefix for host, prefix in policy.asset_path_prefixes if parsed.hostname == host
    ]
    return not prefixes or any(parsed.path.startswith(prefix) for prefix in prefixes)


def _search_queries(
    context: MediaEventContext, preferred_domains: tuple[str, ...]
) -> tuple[str, ...]:
    disaster = context.disaster.value.replace("_", " ")
    location = re.sub(
        r"^\s*\d+(?:\.\d+)?\s*km\s+[A-Z-]+\s+of\s+",
        "",
        context.location,
        flags=re.IGNORECASE,
    )
    country = next((item for item in context.country_terms if len(item) >= 4), "")
    if not country and "," in location:
        country = location.rsplit(",", 1)[-1].strip()
    locality = location.split(",", 1)[0].strip()
    terms = [disaster, f'"{locality}"']
    if country and country.casefold() not in locality.casefold():
        terms.append(country)
    exact = " ".join(item for item in terms if item).strip()[:200]
    broad = " ".join(item for item in (disaster, country) if item).strip()[:200]
    preferred = (
        f"{broad} ("
        + " OR ".join(f"site:{domain}" for domain in preferred_domains)
        + ")"
        if broad and preferred_domains
        else ""
    )
    rescue = f"{broad} rescue" if broad else ""
    return tuple(
        dict.fromkeys(item[:200] for item in (exact, preferred, rescue) if item)
    )


def _underlying_page_url(value: str) -> str | None:
    try:
        target = parse_qs(urlsplit(value).query).get("url", [None])[0]
        if not target:
            return None
        parsed = urlsplit(target)
    except ValueError:
        return None
    return target if parsed.scheme == "https" and parsed.hostname else None


def _media_cursor(scope: str, article: int, photo: int, revision: str | None) -> str:
    return base64.urlsafe_b64encode(
        json.dumps([scope, article, photo, revision], separators=(",", ":")).encode()
    ).decode()


def _media_position(
    cursor: str | None, scope: str, count: int
) -> tuple[int, int, str | None]:
    if cursor is None:
        return 0, 0, None
    try:
        if len(cursor) > 4096:
            raise ValueError("Cursor exceeds bound")
        values = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        if not isinstance(values, list) or len(values) != 4:
            raise ValueError("Invalid cursor")
        supplied_scope, article, photo, revision = values
        if (
            supplied_scope != scope
            or type(article) is not int
            or not 0 <= article < count
            or type(photo) is not int
            or photo < 0
            or (
                photo > 0
                and (
                    not isinstance(revision, str)
                    or not re.fullmatch("[0-9a-f]{64}", revision)
                )
            )
            or (photo == 0 and revision is not None)
        ):
            raise ValueError("Cursor does not match source collection")
        return article, photo, revision
    except (ValueError, TypeError, UnicodeDecodeError, RecursionError):
        raise MediaContinuationError(
            "Invalid or changed photograph collection. "
            "Restart photographs from the selected event."
        ) from None


def _validate_url(url: str, allowed_hosts: frozenset[str]) -> None:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").casefold().rstrip(".")
    if (
        parsed.scheme != "https"
        or parsed.port not in (None, 443)
        or parsed.username
        or parsed.password
        or host not in allowed_hosts
    ):
        raise ValueError("The media request escaped its registered HTTPS hosts.")


def _local_name(value: str) -> str:
    return value.rsplit("}", 1)[-1].rsplit(":", 1)[-1]
