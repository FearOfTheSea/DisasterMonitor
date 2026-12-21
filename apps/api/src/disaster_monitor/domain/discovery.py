"""Publication-window discovery, attributed claims, and conservative association."""

import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Literal

from disaster_monitor.domain.disaster_types import Disaster
from disaster_monitor.domain.discovery_claim_scope import (
    has_competing_cause,
    scoped_disaster_text,
)
from disaster_monitor.domain.event_identifiers import (
    EventIdentifierRole,
    event_identifier_role,
)
from disaster_monitor.domain.event_mentions import EventMention, same_reported_place
from disaster_monitor.domain.events import EventGeometry
from disaster_monitor.domain.evidence_types import SourceReference
from disaster_monitor.domain.hazards.news_classification import classify_disaster_text
from disaster_monitor.domain.mention_occurrence import occurrence_role
from disaster_monitor.domain.news import NewsFeedItem
from disaster_monitor.domain.regional_accounts import regional_fatality_account
from disaster_monitor.domain.reported_impacts import (
    fatality_analysis_text,
    nonhuman_fatality_sentences,
    only_nonhuman_deaths,
)
from disaster_monitor.domain.reported_number_wording import REPORTED_NUMBER


@dataclass(frozen=True, slots=True)
class ReportingInterval:
    days: int
    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        if (
            isinstance(self.days, bool)
            or not isinstance(self.days, int)
            or self.days not in (1, 3, 7, 14, 30)
        ):
            raise ValueError("Reporting period must be 1, 3, 7, 14, or 30 days.")
        if self.start.utcoffset() is None or self.end.utcoffset() is None:
            raise ValueError("Reporting interval requires timezone-aware times.")
        if self.end.astimezone(UTC) - self.start.astimezone(UTC) != timedelta(
            days=self.days
        ):
            raise ValueError("Reporting interval must be a fixed rolling duration.")

    @classmethod
    def at_start(cls, days: int, now: datetime) -> "ReportingInterval":
        if now.utcoffset() is None:
            raise ValueError("Reporting interval requires timezone-aware times.")
        end = now.astimezone(UTC)
        return cls(days, end - timedelta(days=days), end)

    def may_include_retained(self, article: "DiscoveryArticle") -> bool:
        """Admit possible reporting; an observation never supplies publication time."""
        bounds = publication_bounds(article.source)
        if bounds is None:
            # A later capture or a skewed index clock must not hide an
            # independent observation inside the reporting window.
            return self.start <= article.source.retrieved_at <= self.end or (
                article.indexed_at is not None
                and self.start <= article.indexed_at <= self.end
            )
        lower, upper = bounds
        return lower <= self.end and (
            upper > self.start
            if article.source.publication_precision == "day"
            else upper >= self.start
        )


def publication_bounds(source: SourceReference) -> tuple[datetime, datetime] | None:
    if source.published_at is None or source.publication_precision == "unknown":
        return None
    if source.publication_precision == "day":
        # Midnight belongs to the publisher’s calendar, even east of UTC.
        start = source.published_at.replace(hour=0, minute=0, second=0, microsecond=0)
        # A publisher may supply a sentinel date at the datetime ceiling.
        if start.date() == datetime.max.date():
            return start, datetime.max.replace(tzinfo=start.tzinfo)
        return start, start + timedelta(days=1)
    return source.published_at, source.published_at


@dataclass(frozen=True, slots=True)
class DiscoveryArticle:
    source: SourceReference
    text: str
    indexed_at: datetime | None = None
    event_time: datetime | None = None
    location: str | None = None
    geometry: EventGeometry | None = None
    event_key: str | None = None
    origin: str | None = None
    access_issue: str | None = None
    original_url: str | None = None
    photograph_captions: tuple[str, ...] = ()
    # Publisher-declared names; neither report identities nor independence evidence.
    bylines: tuple[str, ...] = ()
    document_leads: tuple[NewsFeedItem, ...] = ()

    def __post_init__(self) -> None:
        for value in (
            self.source.published_at,
            self.source.updated_at,
            self.source.retrieved_at,
            self.indexed_at,
            self.event_time,
        ):
            if value is not None and (
                value.tzinfo is None or value.utcoffset() is None
            ):
                raise ValueError("Discovery timestamps must be timezone-aware.")

    @property
    def text_access_issue(self) -> str | None:
        if self.access_issue or self.text.strip():
            return self.access_issue
        return "Article content was not available for extraction."

    @property
    def physical_event_key(self) -> str | None:
        if (
            self.event_key
            and event_identifier_role(self.event_key)
            is EventIdentifierRole.PHYSICAL_EVENT
        ):
            return self.event_key.strip()
        return None


_OBSERVATION_CLOCK = datetime(1970, 1, 1, tzinfo=UTC)


def _publisher_source(source: SourceReference) -> SourceReference:
    return replace(source, retrieved_at=_OBSERVATION_CLOCK, snapshot_id=None)


ArticleKey = tuple[DiscoveryArticle, str, str, str]


def article_key(article: DiscoveryArticle) -> ArticleKey:
    # Datetime equality collapses different publisher calendars to one instant.
    # Mention extraction and capture addresses both preserve the written offsets.
    source = article.source
    return (
        article,
        str(source.published_at),
        str(source.updated_at),
        str(source.retrieved_at),
    )


def publisher_article_version(article: DiscoveryArticle) -> ArticleKey:
    """Separate a publisher account from repeated observations of that account."""
    # Index sightings, retrieval clocks and snapshot pointers are observation
    # metadata. Changed publisher clocks, text, authors and origins are versions.
    edition = replace(
        article,
        source=_publisher_source(article.source),
        geometry=replace(
            article.geometry, source=_publisher_source(article.geometry.source)
        )
        if article.geometry
        else None,
        indexed_at=None,
    )
    return article_key(edition)


@dataclass(frozen=True, slots=True)
class AssessedReport:
    article: DiscoveryArticle
    disaster: Disaster | None
    eligibility: Literal[
        "eligible",
        "unknown_publication",
        "outside_interval",
        "unclassified",
        "uncertain_publication",
    ]
    fatality_evidence: tuple[str, ...]
    mentions: tuple[EventMention, ...] = ()
    mention: EventMention | None = None
    # Physical occurrence mentions in the article, excluding response/forecast context.
    mention_count: int = 0

    @property
    def has_fatality_evidence(self) -> bool:
        # Older scans can contain obsolete excerpts or only a scoped regional
        # claim. Inspect the retained evidence without parsing whole articles.
        return any(
            not has_competing_cause(line) and _affirmative_fatality(line)
            for line in self.fatality_evidence
        ) or any(
            claim.fact.category == "fatalities"
            and _positive_count(claim.fact.value)
            and not has_competing_cause(claim.excerpt)
            for mention in self.mentions
            if mention.role in ("reported", "ongoing")
            for claim in mention.claims
        )


@dataclass(frozen=True, slots=True)
class DiscoveryEvent:
    event_id: str
    disaster: Disaster
    location: str
    event_time: datetime | None
    geometry: EventGeometry | None
    reports: tuple[AssessedReport, ...]
    independent_origins: int
    supplemental_sources: tuple[SourceReference, ...] = ()
    collection_notices: tuple[str, ...] = ()
    identity_status: Literal["candidate", "associated"] = "candidate"
    association_reasons: tuple[str, ...] = ()

    @property
    def onset_mention(self) -> EventMention | None:
        """Keep the selected occurrence clock tied to its source and precision."""
        if self.event_time is None:
            return None
        return next(
            (
                r.mention
                for r in self.reports
                if r.mention
                and r.mention.time
                and r.mention.time.start == self.event_time
            ),
            None,
        )

    @property
    def context_only(self) -> bool:
        """Unscoped legacy reports retain their existing reported role."""
        return bool(self.reports) and all(
            r.mention is not None and r.mention.role not in ("reported", "ongoing")
            for r in self.reports
        )

    def __post_init__(self) -> None:
        if not self.reports and not self.supplemental_sources:
            raise ValueError("Discovery events require attributable evidence.")
        if self.event_time is not None and self.event_time.utcoffset() is None:
            raise ValueError("Discovery event times must be timezone-aware.")


@dataclass(frozen=True, slots=True)
class AcquisitionAudit:
    provider: str
    partition: str
    leads_received: int = 0
    invalid_leads: int = 0
    duplicate_urls: int = 0
    budget_excluded: int = 0
    article_attempts: int = 0
    article_failures: int = 0


@dataclass(frozen=True, slots=True)
class DiscoveryBatch:
    articles: tuple[DiscoveryArticle, ...] = ()
    issues: tuple[str, ...] = ()
    successful_operations: int = 0
    failed_operations: int = 0
    truncated: bool = False
    supplemental: tuple[DiscoveryArticle, ...] = ()
    acquisition: tuple[AcquisitionAudit, ...] = ()


CollectionProgressState = Literal["collecting", "waiting", "partial", "finished"]


@dataclass(frozen=True, slots=True)
class CollectionProgress:
    state: CollectionProgressState = "collecting"
    searches_pending: int = 0
    searches_completed: int = 0
    searches_refused: int = 0
    searches_saturated: int = 0
    pages_acquired: int = 0
    leads_acquired: int = 0
    articles_pending: int = 0
    articles_retrieved: int = 0
    articles_unavailable: int = 0
    retry_at: datetime | None = None
    can_continue: bool = False
    notices: tuple[str, ...] = ()
    provider_requests: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class DiscoveryRun:
    scan_id: str
    interval: ReportingInterval
    status: Literal["running", "completed", "incomplete", "failed"] = "running"
    reports: tuple[AssessedReport, ...] = ()
    events: tuple[DiscoveryEvent, ...] = ()
    issues: tuple[str, ...] = ()
    successful_operations: int = 0
    failed_operations: int = 0
    truncated: bool = False
    finished_at: datetime | None = None
    supplemental: tuple[DiscoveryArticle, ...] = ()
    acquisition: tuple[AcquisitionAudit, ...] = ()
    reprocessed_from: str | None = None
    collection: CollectionProgress | None = None

    def __post_init__(self) -> None:
        if self.finished_at is not None and self.finished_at.utcoffset() is None:
            raise ValueError("Discovery completion times must be timezone-aware.")


# Provisional extraction: retain attributed affirmative sentences, never infer deaths
# from severity words or add figures across accounts. This is a claim, not verification.
_FATALITY = re.compile(
    rf"\b(?:(?!0+\b){REPORTED_NUMBER}|a person|a man|a woman|a child)\b"
    r"[^.!?]{0,65}\b(?:died|dead|killed|drowned|deaths?|fatalities)\b|"
    r"\b(?:killed|claimed the lives of)\s+(?:at least\s+)?"
    rf"(?!0+\b){REPORTED_NUMBER}\b",
    re.I,
)
_NEGATED = re.compile(
    r"\b(?:no|not|zero|denied|false|unconfirmed|anniversary|years? ago)\b", re.I
)


def assess_article(
    article: DiscoveryArticle,
    interval: ReportingInterval,
    *,
    country_names: frozenset[str] = frozenset(),
) -> AssessedReport:
    from disaster_monitor.domain.mention_extraction import extract_mentions

    mentions = extract_mentions(
        article.text,
        article.source,
        location=article.location,
        event_time=article.event_time,
        geometry=article.geometry,
        country_names=country_names,
    )
    disaster = classify_disaster_text(article.source.title) or classify_disaster_text(
        article.text
    )
    bounds = publication_bounds(article.source)
    eligibility: Literal[
        "eligible",
        "unknown_publication",
        "outside_interval",
        "unclassified",
        "uncertain_publication",
    ] = "eligible"
    if bounds is None:
        eligibility = "unknown_publication"
    elif article.source.publication_precision == "day":
        day, end = bounds
        if day > interval.end or end <= interval.start:
            eligibility = "outside_interval"
        elif not (interval.start <= day and end <= interval.end):
            eligibility = "uncertain_publication"
        elif not mentions:
            eligibility = "unclassified"
    elif not interval.start <= bounds[0] <= interval.end:
        eligibility = "outside_interval"
    elif not mentions:
        eligibility = "unclassified"
    return AssessedReport(
        article,
        disaster,
        eligibility,
        fatality_accounts(article, disaster),
        mentions,
        mention_count=sum(m.role in ("reported", "ongoing") for m in mentions),
    )


def _positive_count(value: str) -> bool:
    return value.isdecimal() and bool(value.strip("0"))


def _affirmative_fatality(
    sentence: str, nonhuman_sentences: frozenset[str] = frozenset()
) -> bool:
    text = fatality_analysis_text(sentence, nonhuman_sentences=nonhuman_sentences)
    if not _FATALITY.search(text) or _NEGATED.search(sentence):
        account = regional_fatality_account(text)
        if not account or not _positive_count(account.value):
            return False
    return (
        sentence.strip() not in nonhuman_sentences
        and not only_nonhuman_deaths(sentence)
        and occurrence_role(sentence) != "forecast"
    )


def fatality_accounts(
    article: DiscoveryArticle, disaster: Disaster | None
) -> tuple[str, ...]:
    """Project current source-scoping policy, including for older retained scans."""
    nonhuman_sentences = nonhuman_fatality_sentences(article.text)
    return tuple(
        sentence.strip()[:600]
        for sentence in re.split(
            r"(?<=[.!?])\s+",
            scoped_disaster_text(article.text, article.source.title, disaster),
        )
        if _affirmative_fatality(sentence, nonhuman_sentences)
    )[:10]


def group_reports(
    reports: tuple[AssessedReport, ...], previous: tuple[DiscoveryEvent, ...] = ()
) -> tuple[DiscoveryEvent, ...]:
    from disaster_monitor.domain.event_association import associate_mentions

    return associate_mentions(reports, previous)


def _catalog_match(event: DiscoveryEvent, item: DiscoveryArticle) -> bool:
    key = item.physical_event_key
    nearby = False
    for report in event.reports:
        if (
            report.mention_count != 1
            or not report.mention
            or report.mention.role not in ("reported", "ongoing")
        ):
            continue
        article = report.article
        if key and (reported := article.physical_event_key):
            return key == reported
        if (
            article.location
            and item.location
            and same_reported_place(article.location, item.location)
            and article.event_time
            and item.event_time
            and abs((article.event_time - item.event_time).total_seconds()) <= 3600
        ):
            nearby = True
    return nearby


def supplement_events(
    events: tuple[DiscoveryEvent, ...], catalog: tuple[DiscoveryArticle, ...]
) -> tuple[DiscoveryEvent, ...]:
    """Attach catalog geometry only with explicit identity or precise place/time."""
    if not catalog or not events:
        return events
    # Both the event and the catalog entry need a unique counterpart.
    matches: dict[int, DiscoveryArticle | None] = {}
    for item in catalog:
        hazard = classify_disaster_text(item.source.title)
        targets = [
            i
            for i, event in enumerate(events)
            if hazard == event.disaster and _catalog_match(event, item)
        ]
        for i in targets:
            matches[i] = item if len(targets) == 1 and i not in matches else None
    result = list(events)
    for i, match in matches.items():
        if match is not None:
            event = events[i]
            result[i] = replace(
                event,
                geometry=event.geometry or match.geometry,
                event_time=event.event_time or match.event_time,
                supplemental_sources=(*event.supplemental_sources, match.source),
            )
    return tuple(result)
