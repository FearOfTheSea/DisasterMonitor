"""Inspect exact retained publisher captures without interpreting missing passages."""

from dataclasses import dataclass

from disaster_monitor.application.ports.reporting_captures import (
    ReportingCaptureReader,
    reporting_capture_id,
)
from disaster_monitor.domain.discovery import (
    DiscoveryArticle,
    publisher_article_version,
)

_TEXT_PAGE_SIZE = 4000


@dataclass(frozen=True, slots=True)
class RetainedReportingPage:
    capture_id: str
    article: DiscoveryArticle
    text: str
    offset: int
    total_characters: int
    next_offset: int | None
    unavailable_reason: str | None = None


async def read_retained_reporting(
    articles: tuple[DiscoveryArticle, ...],
    capture_id: str,
    *,
    reader: ReportingCaptureReader | None,
    offset: int = 0,
) -> RetainedReportingPage:
    """Resolve an archived observation only for an account owned by this view."""
    article = next((a for a in articles if reporting_capture_id(a) == capture_id), None)
    if article is None and reader is not None:
        archived = await reader.read_capture(
            capture_id,
            canonical_urls=tuple(
                dict.fromkeys(a.source.canonical_url for a in articles)
            ),
        )
        # Verify both the exact address and ownership of the publisher edition.
        if archived is not None and reporting_capture_id(archived) == capture_id:
            edition = publisher_article_version(archived)
            if any(
                a.source.canonical_url == archived.source.canonical_url
                and publisher_article_version(a) == edition
                for a in articles
            ):
                article = archived
    if article is None:
        raise LookupError("This source capture is not retained in this collection.")
    if (
        isinstance(offset, bool)
        or not isinstance(offset, int)
        or not 0 <= offset <= len(article.text)
    ):
        raise ValueError("Source text offset is outside this retained capture.")
    end = min(offset + _TEXT_PAGE_SIZE, len(article.text))
    return RetainedReportingPage(
        capture_id,
        article,
        article.text[offset:end],
        offset,
        len(article.text),
        end if end < len(article.text) else None,
        None
        if article.text.strip()
        else "No readable source text was retained for this capture.",
    )
