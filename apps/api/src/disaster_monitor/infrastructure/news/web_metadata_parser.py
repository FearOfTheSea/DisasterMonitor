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
            link = _admitted_link(source, _child_text(entry, "loc"))
            identity = None
            updated = None
        else:
            title = _child_text(entry, "title")
            link = _entry_link(source, entry)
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
        records.append(
            NewsFeedItem(
                external_id=identity or link,
                publisher=source.publisher_name,
                title=title,
                canonical_url=link,
                published_at=published_at,
                updated_at=updated
                if updated and published_at <= updated <= now
                else None,
            )
        )
    return tuple(records)


def _child_tag(element: Element, name: str) -> str:
    prefix, separator, _ = element.tag.rpartition("}")
    return prefix + separator + name


def _child_text(element: Element, name: str) -> str | None:
    # A nested Atom source or media caption describes a different resource.
    child = element.find(_child_tag(element, name))
    if child is None:
        return None
    if name == "title" and child.get("type") == "xhtml":
        return "".join(child.itertext()).strip() or None
    return (child.text or "").strip() or None


def _admitted_link(source: ApprovedWebSource, url: str | None) -> str | None:
    if not url or not url.lower().startswith("https://") or not source.allows_url(url):
        return None
    return "https:" + url.partition(":")[2]


def _entry_link(source: ApprovedWebSource, element: Element) -> str | None:
    fallback = None
    for child in element.iterfind(_child_tag(element, "link")):
        if child.get("rel") not in {None, "alternate"}:
            continue
        url = _admitted_link(source, (child.get("href") or child.text or "").strip())
        if not url:
            continue
        media = child.get("type", "").partition(";")[0].strip().lower()
        if media in {"", "text/html", "application/xhtml+xml"}:
            return url
        fallback = fallback or url
    return fallback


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
