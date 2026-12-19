"""Own primary-article metadata without borrowing from other page content."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit


def _date(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    labelled = re.fullmatch(
        r"(\d{4}-\d{2}-\d{2})(CET|CEST)"
        r"(\d{2}:\d{2}:\d{2}(?:[.,]\d+)?)(\+0[12]:?00)",
        value,
    )
    if labelled:
        day, label, clock, offset = labelled.groups()
        # Keep the publisher's explicit offset. A label alone is insufficient,
        # and disagreement between the label and offset must remain unresolved.
        expected = "+0100" if label == "CET" else "+0200"
        if offset.replace(":", "") != expected:
            return None
        value = f"{day}T{clock}{offset}"
    # fromisoformat normalizes some invalid offsets (e.g. +01:75).
    if re.search(r"[+-]\d{2}:?[6-9]\d$", value):
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.tzinfo is None:
            return None
        # Check representability without losing the source offset.
        result.astimezone(UTC)
        return result
    except (ValueError, OverflowError):
        return None


def _publication_date(value: Any) -> tuple[datetime | None, bool]:
    if not isinstance(value, str):
        return None, False
    value = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return datetime.fromisoformat(value).replace(tzinfo=UTC), True
        except ValueError:
            return None, False
    return _date(value), False


def page_identities(url: str, document_url: str | None) -> set[str]:
    return {
        identity
        for value in (url, document_url)
        if value and (identity := _page_identity(value)) is not None
    }


def _page_identity(value: str) -> str | None:
    """Compare HTTPS page identity without changing retained source URLs."""
    # urlsplit silently removes tabs and line breaks, changing article identity.
    if any(char.isspace() or ord(char) < 32 for char in value):
        return None
    try:
        parts = urlsplit(value)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
        ):
            return None
        host = parts.hostname
        authority = f"[{host}]" if ":" in host else host
        if parts.port not in (None, 443):
            authority += f":{parts.port}"
        identity = urlunsplit((parts.scheme, authority, parts.path, parts.query, ""))
        if not parts.query and "?" in value.split("#", 1)[0]:
            identity += "?"
        return identity
    except ValueError:
        return None


def _article_identity_values(article: dict[str, Any]) -> tuple[str, ...]:
    result = []
    for value in (
        article.get("url"),
        article.get("@id"),
        article.get("mainEntityOfPage"),
    ):
        if isinstance(value, dict):
            value = value.get("@id") or value.get("url")
        if isinstance(value, str) and value.strip():
            result.append(value)
    return tuple(result)


def article_identities(article: dict[str, Any]) -> set[str]:
    return {
        identity
        for value in _article_identity_values(article)
        if (identity := _page_identity(value)) is not None
    }


def primary_news(
    objects: list[dict[str, Any]], url: str, document_url: str | None = None
) -> dict[str, Any]:
    articles = []
    seen_articles: set[str] = set()
    for obj in objects:
        kind = obj.get("@type")
        kinds = kind if isinstance(kind, list) else [kind]
        if any(k in ("NewsArticle", "Article", "ReportageNewsArticle") for k in kinds):
            identity = json.dumps(obj, sort_keys=True, ensure_ascii=False)
            if identity not in seen_articles:
                seen_articles.add(identity)
                articles.append(obj)

    page_urls = page_identities(url, document_url)
    matching = [
        article for article in articles if page_urls & article_identities(article)
    ]
    if len(matching) == 1:
        return matching[0]
    if len(matching) > 1:
        # Repeated templates can describe the same publication in different
        # offsets or with only the publisher's local calendar day.
        dated = []
        clocks = []
        for article in matching:
            clock, day_only = _publication_date(article.get("datePublished"))
            if clock is None:
                continue
            dated.append(article)
            clocks.append((clock, day_only, article["datePublished"].strip()))
        days = {clock.date() for clock, day_only, _ in clocks if day_only}
        exact = {clock for clock, day_only, _ in clocks if not day_only}
        headlines = {
            " ".join(article["headline"].split()).casefold()
            for article in matching
            if isinstance(article.get("headline"), str) and article["headline"].strip()
        }
        if len(headlines) > 1 or len(exact) > 1 or len(days) > 1:
            return {}
        if len(dated) == 1:
            return dated[0]
        compatible = [
            raw
            for clock, day_only, raw in clocks
            if (not exact or not day_only) and (not days or clock.date() in days)
        ]
        if compatible:
            return agreeing_article_metadata(dated, min(compatible))
    if len(articles) == 1 and not _article_identity_values(articles[0]):
        return articles[0]
    return {}


def agreeing_article_metadata(
    articles: list[dict[str, Any]], publication: str
) -> dict[str, Any]:
    """Retain owned, agreeing assertions without selecting a conflicting template."""
    result: dict[str, Any] = {}
    keys = set().union(*(article.keys() for article in articles))
    for key in keys - {"author"}:
        values = {
            json.dumps(article[key], sort_keys=True, ensure_ascii=False): article[key]
            for article in articles
            if key in article and article[key] not in (None, "")
        }
        if len(values) == 1:
            result[key] = next(iter(values.values()))
    # A schema can use id or url for the same named author. Preserve every
    # explicit byline from these owned objects; names do not prove independence.
    names = {name for article in articles for name in article_bylines(article, [])}
    result["author"] = sorted(names, key=lambda name: (name.casefold(), name))[:32]
    # Equivalent headline whitespace/case was already checked across all objects.
    headlines = sorted(
        article["headline"]
        for article in articles
        if isinstance(article.get("headline"), str) and article["headline"].strip()
    )
    if headlines:
        result["headline"] = headlines[0]
    result["datePublished"] = publication
    return result


def article_bylines(news: dict[str, Any], page_authors: list[str]) -> tuple[str, ...]:
    """Retain explicit names without treating a producer as a specific report."""
    authors = news.get("author")
    authors = authors if isinstance(authors, list) else [authors]
    names = [a.get("name") if isinstance(a, dict) else a for a in authors[:32]]
    result: dict[str, str] = {}
    for value in [*names, *page_authors[:32]]:
        if not isinstance(value, str):
            continue
        name = " ".join(value.split())
        if not name or len(name) > 256 or name.startswith(("https://", "http://")):
            continue
        result.setdefault(name.casefold(), name)
    return tuple(result.values())
