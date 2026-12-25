"""Bounded article publication metadata owned by the primary publisher headline."""

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from html.parser import HTMLParser
from typing import Literal
from urllib.parse import urlsplit

from disaster_monitor.application.ports.temporal_normalization import (
    parse_iso_timestamp,
)
from disaster_monitor.infrastructure.news.headline_narrative import (
    is_article_decoration,
)

_VOID = {
    "area",
    "base",
    "br",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}
_HIDDEN = {"script", "style", "nav", "footer", "aside", "textarea", "form"}
_ARTICLE_TYPES = {
    f"{scheme}://schema.org/{kind}"
    for scheme in ("http", "https")
    for kind in ("Article", "NewsArticle", "ReportageNewsArticle")
}
_MONTHS = {
    name: index
    for index, names in enumerate(
        (
            "jan january",
            "feb february",
            "mar march",
            "apr april",
            "may",
            "jun june",
            "jul july",
            "aug august",
            "sep sept september",
            "oct october",
            "nov november",
            "dec december",
        ),
        start=1,
    )
    for name in names.split()
}


@dataclass
class _Owner:
    headings: list[str] = field(default_factory=list)
    named_headlines: list[str] = field(default_factory=list)
    metadata_clocks: list[str] = field(default_factory=list)
    clocks: list[tuple[str | None, str]] = field(default_factory=list)


@dataclass
class _Frame:
    tag: str
    owners: tuple[_Owner, ...]
    hidden: bool
    heading: bool = False
    clock: bool = False
    label_required: bool = False
    linked: bool = False
    attribute: str | None = None
    parts: list[str] = field(default_factory=list)
    characters: int = 0


def _normalized(text: str) -> str:
    return " ".join(text.split()).casefold()


def _headline_matches(heading: str, expected: str, hostname: str) -> bool:
    if heading == expected:
        return True
    for separator in (" » ", " | "):
        if not expected.startswith(heading + separator):
            continue
        brand = unicodedata.normalize("NFKD", expected[len(heading + separator) :])
        brand = re.sub(r"[^a-z0-9]", "", brand)
        labels = {label.replace("-", "") for label in hostname.casefold().split(".")}
        if len(brand) >= 4 and brand in labels:
            return True
    return False


def _publication_value(attribute: str | None, text: str) -> str | None:
    if attribute is not None:
        value = attribute.strip()
        try:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                return date.fromisoformat(value).isoformat()
            stamp = parse_iso_timestamp(value)
            return stamp.isoformat() if stamp.tzinfo is not None else None
        except ValueError:
            return None
    text = " ".join(text.split())
    spanish = re.fullmatch(r"Publicad[oa] el (\d{2})-(\d{2})-(\d{4})", text, re.I)
    english = re.fullmatch(
        r"(?:Posted|Published)(?: (?:on|at))?\s*:\s*([a-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})"
        r"(?:\s+(?:at\s+)?\d{1,2}:\d{2}(?:\s*[AP]M)?(?:\s+[A-Z]{2,5})?)?",
        text,
        re.I,
    )
    try:
        if spanish:
            return date(int(spanish[3]), int(spanish[2]), int(spanish[1])).isoformat()
        if english and (month := _MONTHS.get(english[1].casefold())):
            # A named zone abbreviation does not establish an unambiguous offset.
            # The explicit publication calendar day remains usable at day precision.
            return date(int(english[3]), month, int(english[2])).isoformat()
    except ValueError:
        pass
    return None


class _PublicationParser(HTMLParser):
    def __init__(self, mode: Literal["microdata", "visible"]) -> None:
        super().__init__(convert_charrefs=True)
        self.mode = mode
        self.stack: list[_Frame] = []
        self.owners: list[_Owner] = []
        self.nodes = 0
        self.overflow = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.overflow or (self.mode == "visible" and tag in _VOID):
            return
        self.nodes += 1
        if self.nodes > 10_000 or len(self.stack) >= 128:
            self.overflow = True
            return
        values = dict(attrs)
        classes = (values.get("class") or "").split()
        # Article-footer metadata may own a publication clock even though the
        # narrative parser excludes footer prose from attributed source accounts.
        decoration_attrs = (
            {**values, "class": " ".join(c for c in classes if c != "entry-footer")}
            if self.mode == "visible"
            else values
        )
        hidden = (
            bool(self.stack and self.stack[-1].hidden)
            or tag in _HIDDEN
            or is_article_decoration(tag, decoration_attrs)
        )
        owners = self.stack[-1].owners if self.stack else ()
        if self.mode == "microdata":
            owners = self._microdata(tag, values, owners, hidden)
            if tag in _VOID or tag == "col":
                return
        elif not hidden and (
            tag in {"article", "main", "header"} or "content-header" in classes
        ):
            owner = _Owner()
            self.owners.append(owner)
            owners = (owner,) if tag in {"article", "main"} else (*owners, owner)
        if tag == "a":
            for frame in self.stack:
                if frame.heading:
                    frame.linked = True
        heading = tag == "h1" and not hidden
        clock = (
            self.mode == "visible"
            and not hidden
            and (
                (
                    tag == "time"
                    and (
                        "published" in classes
                        or "datePublished" in (values.get("itemprop") or "").split()
                    )
                )
                or "content-date-posted" in classes
                or "updated-time" in classes
            )
        )
        self.stack.append(
            _Frame(
                tag,
                owners,
                hidden,
                heading=heading,
                clock=clock,
                label_required="updated-time" in classes,
                linked=heading and any(f.tag == "a" for f in self.stack),
                attribute=values.get("datetime") if tag == "time" else None,
            )
        )

    def _microdata(
        self,
        tag: str,
        values: dict[str, str | None],
        owners: tuple[_Owner, ...],
        hidden: bool,
    ) -> tuple[_Owner, ...]:
        if "itemscope" in values:
            # A nested item supplies publication metadata only to its own scope.
            if hidden or not _ARTICLE_TYPES.intersection(
                (values.get("itemtype") or "").split()
            ):
                return ()
            owner = _Owner()
            self.owners.append(owner)
            return (owner,)
        if hidden or not owners:
            return owners
        owner = owners[0]
        properties = (values.get("itemprop") or "").split()
        if tag == "meta":
            if "datePublished" in properties:
                owner.metadata_clocks.append((values.get("content") or "").strip())
            if "headline" in properties:
                owner.named_headlines.append(_normalized(values.get("content") or ""))
        elif tag == "time" and "datePublished" in properties:
            owner.metadata_clocks.append((values.get("datetime") or "").strip())
        return owners

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index].tag != tag:
                continue
            closing, self.stack = self.stack[index:], self.stack[:index]
            for frame in closing:
                if frame.hidden:
                    continue
                text = " ".join(frame.parts)
                if frame.heading and not frame.linked and frame.characters <= 600:
                    for owner in frame.owners:
                        owner.headings.append(_normalized(text))
                if frame.clock:
                    if frame.label_required and not re.match(
                        r"^(?:Published|Posted)(?:\s+(?:on|at))?\s*:", text, re.I
                    ):
                        continue
                    for owner in frame.owners:
                        owner.clocks.append(
                            (frame.attribute, text if frame.characters <= 256 else "")
                        )
            break

    def handle_data(self, data: str) -> None:
        if not self.stack or self.stack[-1].hidden:
            return
        for frame in self.stack:
            if frame.heading or frame.clock:
                frame.characters += len(data)
                if frame.characters <= 600:
                    frame.parts.append(data)


def scoped_article_publication(html: str, headline: str) -> str | None:
    """Keep one agreeing explicit clock under an exact, unlinked primary h1."""
    expected = _normalized(headline)
    if not expected:
        return None
    parser = _PublicationParser("microdata")
    parser.feed(html)
    if parser.overflow:
        return None
    clocks = {
        clock
        for owner in parser.owners
        if owner.headings == [expected]
        and all(value == expected for value in owner.named_headlines)
        for clock in owner.metadata_clocks
    }
    return next(iter(clocks)) if len(clocks) == 1 else None


def visible_article_publication(html: str, headline: str, *, url: str) -> str | None:
    """Use an explicit publication marker only under one matching primary headline."""
    expected = _normalized(headline)
    hostname = urlsplit(url).hostname or ""
    if not expected:
        return None
    parser = _PublicationParser("visible")
    parser.feed(html)
    if parser.overflow:
        return None
    values = set()
    for owner in parser.owners:
        if (
            len(owner.headings) != 1
            or not _headline_matches(owner.headings[0], expected, hostname)
            or not owner.clocks
        ):
            continue
        for attribute, text in owner.clocks:
            value = _publication_value(attribute, text)
            if value is None:
                return None
            values.add(value)
    return next(iter(values)) if len(values) == 1 else None
