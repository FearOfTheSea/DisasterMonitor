"""Retain changed publisher accounts while deduplicating repeated observations."""

import asyncio

from disaster_monitor.domain.discovery import (
    AssessedReport,
    DiscoveryArticle,
    ReportingInterval,
    assess_article,
    publisher_article_version,
)


async def assess_article_versions(
    articles: tuple[DiscoveryArticle, ...],
    retained: tuple[AssessedReport, ...],
    interval: ReportingInterval,
    *,
    country_names: frozenset[str],
    limit: int | None = None,
) -> tuple[AssessedReport, ...]:
    by_url: dict[str, dict[DiscoveryArticle, DiscoveryArticle]] = {}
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
        ordered = sorted(
            versions.values(),
            key=lambda a: (a.source.retrieved_at, a.source.effective_at),
            reverse=True,
        )
        newest.append(ordered[0])
        older.extend(ordered[1:])

    assessed = {report.article: report for report in retained}
    reports = []
    for article in (newest + older)[:limit]:
        old = assessed.get(article)
        reports.append(
            old
            if old is not None
            else await asyncio.to_thread(
                assess_article, article, interval, country_names=country_names
            )
        )
    return tuple(reports)
