"""Retain changed publisher accounts while deduplicating repeated observations."""

import asyncio
from datetime import datetime

from disaster_monitor.domain.discovery import (
    ArticleKey,
    AssessedReport,
    DiscoveryArticle,
    ReportingInterval,
    article_key,
    assess_article,
    publisher_article_version,
)


def publication_notice(reports: tuple[AssessedReport, ...]) -> str | None:
    missing = sum(report.eligibility == "unknown_publication" for report in reports)
    if not missing:
        return None
    subject = "1 report lacks" if missing == 1 else f"{missing} reports lack"
    return (
        f"{subject} a publication date. Undated reports can supplement a matching "
        "event but cannot establish that it falls within the reporting window."
    )


def _unavailable(article: DiscoveryArticle) -> bool:
    # A failed publisher read is an index lead, not a new publisher edition.
    return (
        article.source.known_publication is None
        and article.source.updated_at is None
        and bool(article.access_issue)
        and not article.text.strip()
    )


def _edition_order(
    article: DiscoveryArticle,
) -> tuple[bool, datetime, bool, datetime, bool]:
    source = article.source
    published = source.known_publication
    publisher_clock = source.updated_at or published
    # On a tied capture, a missing publisher clock cannot outrank a dated edition.
    return (
        not _unavailable(article),
        source.retrieved_at,
        publisher_clock is not None,
        publisher_clock or source.retrieved_at,
        published is not None and source.publication_precision == "exact",
    )


async def assess_article_versions(
    articles: tuple[DiscoveryArticle, ...],
    retained: tuple[AssessedReport, ...],
    interval: ReportingInterval,
    *,
    country_names: frozenset[str],
    limit: int | None = None,
) -> tuple[AssessedReport, ...]:
    by_url: dict[str, dict[ArticleKey, DiscoveryArticle]] = {}
    for article in articles:
        versions = by_url.setdefault(article.source.canonical_url, {})
        key = publisher_article_version(article)
        previous = versions.get(key)
        if (
            previous is None
            or previous.source.retrieved_at <= article.source.retrieved_at
        ):
            versions[key] = article

    # In a bounded scan, give distinct URLs a slot before retaining older editions.
    newest = []
    older = []
    for versions in by_url.values():
        ordered = sorted(versions.values(), key=_edition_order, reverse=True)
        newest.append(ordered[0])
        older.extend(ordered[1:])

    assessed = {article_key(report.article): report for report in retained}
    reports = []
    newest.sort(key=_unavailable)
    for article in (newest + older)[:limit]:
        old = assessed.get(article_key(article)) if assessed else None
        reports.append(
            old
            if old is not None
            else await asyncio.to_thread(
                assess_article,
                article,
                interval,
                country_names=country_names,
            )
        )
    return tuple(reports)
