"""Complementary humanitarian reporting via an explicitly configured ReliefWeb API.

This adapter supplies articles to the existing publication-window assessment. The
editorial catalog is complementary coverage, never a universal publisher gate.
"""

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx

from disaster_monitor.application.ports.provider_text import (
    has_unstorable_text,
    sanitize_provider_text,
)
from disaster_monitor.domain.collection import CollectionPage, CollectionProviderError
from disaster_monitor.domain.discovery import (
    AcquisitionAudit,
    ArticleKey,
    DiscoveryArticle,
    DiscoveryBatch,
    ReportingInterval,
    publisher_article_version,
)
from disaster_monitor.domain.evidence_types import SourceReference
from disaster_monitor.domain.news import NewsFeedItem

from .article_metadata import _date, _publication_date
from .public_documents import original_article_url, public_document_host
from .publisher_document_links import publisher_pdf_lead
from .request_schedule import NewsRequestError, ScheduledNewsJson

_CATEGORIES = (
    "Earthquake",
    "Flood",
    "Wild Fire",
    "Land Slide",
    "Drought",
    "Tropical Cyclone",
    "Volcano",
)
_FIELDS = (
    "title",
    "url",
    "body",
    "date",
    "source",
    "disaster",
    "primary_country",
    "origin",
)
_ATTACHMENT_URL = re.compile(
    r"https://reliefweb\.int/attachments/"
    r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/[^/?#]+\.pdf",
    re.I,
)


REPORTS_ENDPOINT = "https://api.reliefweb.int/v2/reports"


def configured_app_name(value: str | None) -> str:
    name = (value or "").strip()
    if name.lower() in {"disaster-monitor-local", "change-me", "your-app-name"}:
        return ""
    return name


def report_parameters(
    app_name: str,
    category: str,
    start: datetime,
    end: datetime,
    *,
    limit: int,
    offset: int,
) -> dict[str, str]:
    return {
        "appname": app_name,
        "filter[operator]": "AND",
        "filter[conditions][0][field]": "disaster_type.name",
        "filter[conditions][0][value]": category,
        "filter[conditions][1][field]": "date.original",
        "filter[conditions][1][value][from]": start.isoformat(timespec="seconds"),
        "filter[conditions][1][value][to]": end.isoformat(timespec="seconds"),
        "sort[]": "date.original:desc",
        "limit": str(limit),
        "offset": str(offset),
        **{f"fields[include][{i}]": field for i, field in enumerate(_FIELDS)},
    }


@dataclass(frozen=True, slots=True)
class ReportPage:
    articles: tuple[DiscoveryArticle, ...]
    received: int
    next_offset: int | None
    pagination_issue: str | None
    overflow: int

    @property
    def invalid(self) -> int:
        return self.received - self.overflow - len(self.articles)

    @property
    def gap(self) -> bool:
        return bool(self.pagination_issue or self.invalid)

    @property
    def notices(self) -> tuple[str, ...]:
        notices = [self.pagination_issue] if self.pagination_issue else []
        if self.invalid:
            notices.append(f"ReliefWeb excluded {self.invalid} malformed reports.")
        if self.overflow:
            notices.append(
                f"ReliefWeb returned {self.overflow} rows beyond the request limit."
            )
        return tuple(notices)


def report_page(
    payload: object, *, retrieved_at: datetime, offset: int, limit: int
) -> ReportPage:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("ReliefWeb returned no valid report list.")
    actual_offset = payload.get("offset", offset)
    if type(actual_offset) is not int or actual_offset != offset:
        raise ValueError("ReliefWeb returned an unexpected page offset.")
    if limit <= 0:
        raise ValueError("ReliefWeb requires a positive page limit.")
    received = len(payload["data"])
    rows = payload["data"][:limit]
    articles = tuple(
        article for row in rows if (article := _article(row, retrieved_at=retrieved_at))
    )
    total = payload.get("totalCount")
    # Malformed rows still consume slots. For an empty gap, skip one requested
    # window and report the gap instead of repeatedly issuing the same request.
    next_offset = offset + (len(rows) or limit)
    issue = None
    if type(total) is int and total >= offset + len(rows):
        has_more = total > next_offset
        if not rows and total > offset:
            issue = "ReliefWeb returned an empty page before the reported total."
    else:
        has_more = len(rows) >= limit
        if not has_more and "totalCount" in payload:
            issue = "ReliefWeb returned an invalid total on a short page."
    count = payload.get("count", received)
    if not issue and (type(count) is not int or count != received):
        issue = "ReliefWeb page count did not match the returned reports."
    return ReportPage(
        articles,
        received,
        next_offset if has_more or received > limit else None,
        pagination_issue=issue,
        overflow=received - len(rows),
    )


class ReliefWebDiscoveryFeed:
    source_id = "reliefweb-discovery"
    endpoint = REPORTS_ENDPOINT

    def __init__(
        self,
        *,
        app_name: str | None,
        client: httpx.AsyncClient | None = None,
        maximum_records: int = 20,
        maximum_pages: int = 2,
        timeout_seconds: float = 15,
        minimum_request_interval: float = 1,
    ) -> None:
        self._app_name = configured_app_name(app_name)
        self._client = client or httpx.AsyncClient(
            timeout=timeout_seconds, trust_env=False
        )
        self._owns_client = client is None
        self._limit = maximum_records
        self._pages = maximum_pages
        self._schedule = ScheduledNewsJson(
            self._client,
            minimum_interval=minimum_request_interval,
            timeout_seconds=timeout_seconds,
        )

    async def aclose(self) -> None:
        await self._schedule.aclose()
        if self._owns_client:
            await self._client.aclose()

    async def discover(
        self, *, interval: ReportingInterval
    ) -> AsyncIterator[DiscoveryBatch]:
        if not self._app_name:
            yield DiscoveryBatch(
                failed_operations=1,
                issues=(
                    "ReliefWeb complementary discovery requires an approved "
                    "configured appname; open search remains available.",
                ),
            )
            return
        seen: set[ArticleKey] = set()
        # Breadth first: category coverage precedes additional pages.
        pending = [(category, 0, 0) for category in _CATEGORIES]
        start = interval.start.replace(hour=0, minute=0, second=0, microsecond=0)
        end = interval.end.replace(
            hour=0, minute=0, second=0, microsecond=0
        ) + timedelta(days=1)
        while pending:
            category, page, offset = pending.pop(0)
            params = report_parameters(
                self._app_name, category, start, end, limit=self._limit, offset=offset
            )
            try:
                snapshot = await self._schedule.get(self.endpoint, params)
                reports = report_page(
                    snapshot.payload,
                    retrieved_at=snapshot.retrieved_at,
                    offset=offset,
                    limit=self._limit,
                )
                articles = []
                for article in reports.articles:
                    version = publisher_article_version(article)
                    if version not in seen:
                        articles.append(article)
                        seen.add(version)
                more = reports.next_offset
                at_limit = more is not None and page + 1 >= self._pages
                if more is not None and not at_limit:
                    pending.append((category, page + 1, more))
                issues = [f"{category}: {notice}" for notice in reports.notices]
                if at_limit:
                    issues.append(
                        f"ReliefWeb {category}: page budget reached; "
                        "additional reports uncollected."
                    )
                yield DiscoveryBatch(
                    articles=tuple(articles),
                    successful_operations=1,
                    truncated=at_limit or reports.gap,
                    issues=tuple(issues),
                    acquisition=(
                        AcquisitionAudit(
                            provider=self.source_id,
                            partition=f"{category} page {page + 1}",
                            leads_received=reports.received,
                            invalid_leads=reports.invalid,
                            budget_excluded=reports.overflow,
                            duplicate_urls=len(reports.articles) - len(articles),
                        ),
                    ),
                )
            except NewsRequestError as error:
                yield DiscoveryBatch(
                    failed_operations=1,
                    issues=(
                        f"ReliefWeb {category}: {error}; "
                        f"{len(pending)} partitions unattempted. "
                        "Available reporting retained.",
                    ),
                )
                if error.http_status == 408 and error.retry_after_seconds is None:
                    continue
                return
            except (ValueError, TypeError):
                yield DiscoveryBatch(
                    failed_operations=1,
                    issues=(
                        f"ReliefWeb {category}: malformed response; "
                        "other partitions continue.",
                    ),
                )


def _article(item: Any, *, retrieved_at: datetime) -> DiscoveryArticle | None:
    if not isinstance(item, dict) or not isinstance(item.get("fields"), dict):
        return None
    fields = item["fields"]
    title, url = fields.get("title"), fields.get("url")
    if not isinstance(title, str) or not title.strip() or not isinstance(url, str):
        return None
    if public_document_host(url) != "reliefweb.int":
        return None
    dates = fields.get("date")
    dates = dates if isinstance(dates, dict) else {}
    sources = fields.get("source")
    sources = sources if isinstance(sources, list) else []
    names = [
        source["name"].strip()
        for source in sources
        if isinstance(source, dict)
        and isinstance(source.get("name"), str)
        and source["name"].strip()
    ]
    body = fields.get("body")
    text = (
        "\n".join(
            sanitize_provider_text(line, limit=20_000)
            for line in body[:40_000].splitlines()
        ).strip()[:20_000]
        if isinstance(body, str)
        else ""
    )
    country = fields.get("primary_country")
    country = country if isinstance(country, dict) else {}
    if has_unstorable_text(
        title, url, text, country.get("name"), fields.get("origin"), *names
    ):
        return None
    publication, _ = _publication_date(dates.get("original"))
    date_only = publication is not None and publication.time().isoformat() == "00:00:00"
    notices = [
        "ReliefWeb-supplied report text; source link retained."
        if text
        else "ReliefWeb supplied metadata but no report text; source link retained.",
        "Country is report context, not a damage boundary.",
    ]
    if date_only:
        notices.append(
            "Original publication is provider-supplied at midnight; "
            "this may represent date precision rather than a known exact time."
        )
    if isinstance(body, str) and len(body) > 20_000:
        notices.append("Text truncated at 20,000 characters.")
    # Taxonomy country context is never a point, affected polygon, or event onset.
    return DiscoveryArticle(
        source=SourceReference(
            source_id="reliefweb-discovery",
            publisher="; ".join(names) or "ReliefWeb (origin unknown)",
            title=title,
            canonical_url=urlsplit(url).geturl(),
            published_at=publication,
            publication_precision="day"
            if date_only
            else "exact"
            if publication
            else "unknown",
            updated_at=_date(dates.get("changed")),
            retrieved_at=retrieved_at,
        ),
        text=text,
        indexed_at=_date(dates.get("created")),
        location=country.get("name") if isinstance(country.get("name"), str) else None,
        access_issue=" ".join(notices),
        original_url=original_article_url(fields.get("origin")),
        # Each report URL remains separate unless explicit physical identity is
        # supplied by a source. A broad disaster taxonomy tag is insufficient.
    )


def reliefweb_citation_page(
    payload: Any, *, citation: str, identity_field: str, retrieved_at: datetime
) -> CollectionPage:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise CollectionProviderError(
            "invalid_response", "ReliefWeb returned no valid citation list."
        )
    matches = [
        entry
        for entry in payload["data"]
        if isinstance(entry, dict)
        and isinstance(fields := entry.get("fields"), dict)
        and fields.get("status") == "published"
        and fields.get(identity_field) == citation
    ]
    if len(matches) > 1:
        raise CollectionProviderError(
            "invalid_response", "ReliefWeb returned an ambiguous citation."
        )
    article = _article(matches[0], retrieved_at=retrieved_at) if matches else None
    if article is None:
        return CollectionPage(
            notices=("ReliefWeb supplied no exact published report.",)
        )
    return CollectionPage(
        articles=(article,),
        leads=_citation_attachments(matches[0]["fields"].get("file"), article.source),
    )


def _citation_attachments(
    value: Any, source: SourceReference
) -> tuple[NewsFeedItem, ...]:
    if not isinstance(value, list):
        return ()
    leads: dict[str, NewsFeedItem] = {}
    for entry in value:
        if not isinstance(entry, dict) or entry.get("mimetype") != "application/pdf":
            continue
        url = entry.get("url")
        if not isinstance(url, str) or not _ATTACHMENT_URL.fullmatch(url):
            continue
        label = entry.get("description") or entry.get("filename")
        if has_unstorable_text(url, label):
            continue
        lead = publisher_pdf_lead(
            url,
            label if isinstance(label, str) else "PDF attachment",
            page_url=source.canonical_url,
            publisher=source.publisher,
            page_title=source.title,
        )
        if lead is not None:
            leads.setdefault(lead.canonical_url, lead)
        if len(leads) == 2:
            break
    return tuple(leads.values())
