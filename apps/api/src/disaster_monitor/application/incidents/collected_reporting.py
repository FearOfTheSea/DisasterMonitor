"""Inspect collected captures independently of hazard interpretation or association."""

import json
from dataclasses import dataclass
from hashlib import sha256

from disaster_monitor.application.incidents.retained_reporting import (
    RetainedReportingPage,
    retained_article_page,
)
from disaster_monitor.application.ports.reporting_captures import reporting_capture_id
from disaster_monitor.domain.discovery import (
    ArticleKey,
    AssessedReport,
    DiscoveryArticle,
    DiscoveryRun,
    article_key,
)

_PAGE_SIZE = 25


class ReportingCatalogChanged(ValueError):
    """The client must refresh instead of paging through a changed capture set."""


@dataclass(frozen=True, slots=True)
class CollectedReportingItem:
    capture_id: str
    report: AssessedReport
    event_linked: bool


@dataclass(frozen=True, slots=True)
class CollectedReportingPage:
    items: tuple[CollectedReportingItem, ...]
    version: str
    offset: int
    total: int
    next_offset: int | None
    unlinked_only: bool


def collected_reporting_page(
    run: DiscoveryRun,
    *,
    offset: int = 0,
    version: str | None = None,
    unlinked_only: bool = True,
) -> CollectedReportingPage:
    if type(offset) is not int or offset < 0:
        raise ValueError("Collected report offset is invalid.")
    if offset and not version:
        raise ValueError("A catalog version is required for continuation.")

    captures: dict[ArticleKey, str] = {}

    def capture(article: DiscoveryArticle) -> str:
        key = article_key(article)
        if key not in captures:
            captures[key] = reporting_capture_id(article)
        return captures[key]

    linked = {capture(r.article) for e in run.events for r in e.reports}
    unique: dict[str, CollectedReportingItem] = {}
    for report in run.reports:
        key = capture(report.article)
        event_linked = key in linked
        if not unlinked_only or not event_linked:
            unique.setdefault(key, CollectedReportingItem(key, report, event_linked))
    items = tuple(unique[key] for key in sorted(unique))
    state = sha256(json.dumps((run.scan_id, unlinked_only)).encode())
    for item in items:
        state.update(
            json.dumps(
                (
                    item.capture_id,
                    item.report.eligibility,
                    item.report.disaster,
                    item.event_linked,
                    item.report.article.access_issue,
                )
            ).encode()
        )
    current_version = state.hexdigest()
    if version is not None and version != current_version:
        raise ReportingCatalogChanged(
            "Collected reporting changed. Reload the reports."
        )
    if offset > len(items):
        raise ValueError("Collected report offset is outside the retained catalog.")
    end = min(offset + _PAGE_SIZE, len(items))
    return CollectedReportingPage(
        items[offset:end],
        current_version,
        offset,
        len(items),
        end if end < len(items) else None,
        unlinked_only,
    )


def collected_reporting_text(
    run: DiscoveryRun, capture_id: str, *, offset: int = 0
) -> RetainedReportingPage:
    return retained_article_page(
        (report.article for report in run.reports), capture_id, offset=offset
    )
