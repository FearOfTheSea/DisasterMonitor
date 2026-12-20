"""Deterministic metadata-only parsers for admitted news feeds."""

import re
from datetime import datetime
from email.utils import parsedate_to_datetime
from xml.etree.ElementTree import Element

from defusedxml import ElementTree

from disaster_monitor.domain.news import NewsFeedItem
from disaster_monitor.domain.web_collection import (
    ApprovedWebSource,
    WebAcquisitionMode,
)


def parse_web_metadata(
    source: ApprovedWebSource,
    body: bytes,
    *,
    since: datetime,
    now: datetime,
) -> tuple[NewsFeedItem, ...]:
    if b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():
        raise ValueError("Web source returned unsafe XML.")
    if source.source_id == "nasa-earth-observatory-natural-events":
        # Verified NASA feed defect: adjacent namespace attributes lack whitespace.
        body = re.sub(rb"([\x22\x27])(?=xmlns(?::[A-Za-z][\w.-]*)?=)", rb"\1 ", body)
    try:
        root = ElementTree.fromstring(body)
    except (ElementTree.ParseError, LookupError, ValueError) as error:
        raise ValueError("Web feed returned malformed XML.") from error
    sitemap = source.acquisition_mode is WebAcquisitionMode.NEWS_SITEMAP
    paths = (
        {"urlset": "{*}url"}
        if sitemap
        else {"feed": "{*}entry", "rss": "{*}channel/{*}item", "RDF": "{*}item"}
    )
    path = paths.get(_local_name(root.tag))
    if not path:
        raise ValueError("Web source returned an unexpected feed format.")

    records = []
    for entry in root.iterfind(path):
        if sitemap:
            news = entry.find("{*}news")
            if news is None:
                continue
            title = _child_text(news, "title")
            published = _child_text(news, "publication_date")
            link = _child_text(entry, "loc")
            identity = None
            updated = None
        else:
            title = _child_text(entry, "title")
            link = _entry_link(entry)
            identity = _child_text(entry, "guid") or _child_text(entry, "id")
            published = _child_text(entry, "pubDate") or _child_text(entry, "published")
            updated = _publication_time(_child_text(entry, "updated"))
        published_at = _publication_time(published)
        if (
            not title
            or not link
            or published_at is None
            or not since <= published_at <= now
        ):
            continue
        if not link.lower().startswith("https://") or not source.allows_url(link):
            continue
        link = "https:" + link.partition(":")[2]
        records.append(
            NewsFeedItem(
                external_id=identity or link,
                publisher=source.publisher_name,
                title=title,
                canonical_url=link,
                published_at=published_at,
                updated_at=updated,
            )
        )
    return tuple(records)


def _child_text(element: Element, name: str) -> str | None:
    # A nested Atom source or media caption describes a different resource.
    prefix, separator, _ = element.tag.rpartition("}")
    return (element.findtext(prefix + separator + name) or "").strip() or None


def _entry_link(element: Element) -> str | None:
    for child in element:
        if _local_name(child.tag) != "link":
            continue
        relation = child.attrib.get("rel")
        if relation not in {None, "alternate"}:
            continue
        href = child.attrib.get("href")
        if href:
            return href.strip()
        if child.text and child.text.strip():
            return child.text.strip()
    return None


def _publication_time(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return parsed if parsed.tzinfo is not None else None


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]
