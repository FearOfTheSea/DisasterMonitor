"""Shared acquisition windows retain independent, exact scan eligibility."""

import re
from datetime import UTC, datetime, timedelta

from disaster_monitor.application.incidents.collection_index_planning import (
    plan_index_collection,
)
from disaster_monitor.application.ports.collection import (
    CollectionProvider,
    HistoricalReportSearchProvider,
    ImmutableIndexProvider,
    PublisherCitationProvider,
)
from disaster_monitor.domain.collection import (
    ClaimedCollectionWork,
    CollectionPartition,
    fatality_hint_needs_followup,
    search_acquisition_priority,
)
from disaster_monitor.domain.discovery import DiscoveryArticle, ReportingInterval
from disaster_monitor.domain.evidence_types import SourceReference
from disaster_monitor.domain.hazards.news_classification import disasters_in_text
from disaster_monitor.domain.mention_extraction import extract_mentions
from disaster_monitor.domain.news import NewsFeedItem
from disaster_monitor.domain.news_search import (
    bounded_query,
    search_words,
    specific_caption,
)

PLAN_VERSION = "collection-v125"
# A 30-day scan can include five earlier aligned weeks. Give them each one
# query turn per 15 current-week roots while the current week still has work.
# Start that first group early so every week gets a seed under a small allowance.
_CURRENT_WEEK_TURNS = 15
_FIRST_EARLIER_WEEK_TURN = 3
# Give report publications one turn immediately before the second ordinary
# query for each earlier week. The current week keeps its original ordering.
_EARLIER_REPORT_TURN = _FIRST_EARLIER_WEEK_TURN + _CURRENT_WEEK_TURNS - 1


def plan_collection(
    interval: ReportingInterval,
    providers: tuple[CollectionProvider, ...],
    *,
    observed_at: datetime,
) -> tuple[CollectionPartition, ...]:
    # Aligned UTC weeks permit compatible viewers to share work. Six-hour refresh
    # generations revisit late indexing, without changing a viewer's exact interval.
    span = 7 * 86400
    start = int(interval.start.timestamp()) // span * span
    current_week = int(observed_at.timestamp()) // span * span
    generation = f"{PLAN_VERSION}:{int(observed_at.timestamp()) // 21600}"
    result = []
    # A maintained directory can refresh between calls, but one plan must retain
    # one immutable query ordering while its aligned windows are assembled.
    dated = tuple(
        (
            p.source_id,
            p.queries,
            p.historical_report_query
            if isinstance(p, HistoricalReportSearchProvider)
            else None,
        )
        for p in providers
        if p.supports_time_filter and not isinstance(p, ImmutableIndexProvider)
    )
    while start <= interval.end.timestamp():
        lower = datetime.fromtimestamp(start, UTC)
        upper = lower + timedelta(days=7)
        for index in range(max((len(queries) for _, queries, _ in dated), default=0)):
            for source_id, queries, report_query in dated:
                if index < len(queries):
                    query = queries[index]
                    rank = index
                    if start != current_week:
                        rank = index * _CURRENT_WEEK_TURNS + _FIRST_EARLIER_WEEK_TURN
                        if query == report_query:
                            rank = min(rank, _EARLIER_REPORT_TURN)
                    result.append(
                        CollectionPartition(
                            source_id,
                            query,
                            lower,
                            upper,
                            generation=generation,
                            priority=search_acquisition_priority(),
                            window_query_rank=rank,
                        )
                    )
        start += span
    for provider in providers:
        result.extend(
            plan_index_collection(
                interval, provider, observed_at=observed_at, version=PLAN_VERSION
            )
        )
    # A recent RSS snapshot has no historical query contract. Share that one
    # observation across windows; publisher evidence still uses each exact interval.
    observed = int(observed_at.timestamp()) // 21600 * 21600
    lower = datetime.fromtimestamp(observed, UTC)
    for provider in providers:
        if not provider.supports_time_filter:
            result.extend(
                CollectionPartition(
                    provider.source_id,
                    query,
                    lower,
                    lower + timedelta(hours=6),
                    generation=generation,
                    priority=search_acquisition_priority(),
                )
                for query in provider.queries
            )
    return tuple(result)


def _context_query(lead: NewsFeedItem, observed_at: datetime) -> str:
    hint = lead.discovery_hint or lead.title
    source = SourceReference(
        "acquired-lead",
        lead.publisher,
        lead.title,
        lead.canonical_url,
        None,
        None,
        observed_at,
    )
    mentions = extract_mentions(hint, source)
    anchored = next(
        (m for m in mentions if m.place and m.place.precision == "named_place"), None
    )
    if anchored and anchored.place:
        words = search_words(anchored.place.wording)
        if words:
            hazard = anchored.disaster.value.replace("_", " ")
            return hazard + ' "' + " ".join(words) + '"'
    return " ".join(search_words(hint)[:12])


def plan_alternate_reports(
    work: ClaimedCollectionWork,
    providers: tuple[CollectionProvider, ...],
    *,
    observed_at: datetime,
    article: DiscoveryArticle | None = None,
    publisher_unavailable: bool = False,
) -> tuple[CollectionPartition, ...]:
    if work.lead is None:
        return ()
    lead = work.lead
    generation = f"{PLAN_VERSION}:{int(observed_at.timestamp()) // 21600}"
    if publisher_unavailable:
        for citation_provider in providers:
            if isinstance(citation_provider, PublisherCitationProvider):
                citation = citation_provider.publisher_citation_partition(
                    lead.canonical_url, observed_at=observed_at, generation=generation
                )
                if citation is not None:
                    return (citation,)
    if work.alternate_depth:
        return ()
    if lead.referring_document_url is not None:
        if not publisher_unavailable or not lead.search_title:
            return ()
        words = search_words(lead.search_title)[:16]
        # A generic caption cannot locate an independently published edition.
        if not specific_caption(words):
            return ()
        provider = next(
            (p for p in providers if p.supports_alternates and p.supports_time_filter),
            None,
        )
        if provider is None:
            return ()
        day = observed_at.astimezone(UTC).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return (
            CollectionPartition(
                provider.source_id,
                " ".join(words),
                day - timedelta(days=30),
                day + timedelta(days=1),
                generation=generation,
                alternate_for=lead.canonical_url,
                publisher_document_alternate=True,
            ),
        )
    if article is not None and not fatality_hint_needs_followup(lead, article):
        return ()
    native = search_words(lead.search_title or "")
    if native and lead.search_title:
        # The native headline can locate a different publisher. It never
        # supplies article facts or publication time.
        queries: tuple[str, ...] = (" ".join(native[:16]),)
        subject = re.match(
            r"^([\wÀ-ž’'-]+(?:\s+[\wÀ-ž’'-]+){0,4})\s+"
            r"(?:marks?|recalls?|remembers?)\b",
            lead.search_title,
            re.I,
        )
        hazards = disasters_in_text(lead.search_title)
        if subject and len(hazards) == 1:
            # The grammatical subject is a raw search hint, not event geography.
            context = hazards[0].value.replace("_", " ") + ' "' + subject[1] + '"'
            queries = (*queries, context)
    else:
        # A generic dateline can obscure the headline, and the headline
        # can omit the place. Retain both distinct search routes.
        headline = " ".join(search_words(lead.title))
        context = _context_query(lead, observed_at)
        queries = (headline, context)
    queries = tuple(dict.fromkeys(bounded_query(q) for q in queries if q))
    if not queries:
        return ()
    alternatives = tuple(p for p in providers if p.supports_alternates)
    # Index timestamps are hints. A sentinel cannot be allowed to break the
    # publisher transaction or move the search into a future window.
    date_hint = lead.indexed_at or observed_at
    if date_hint.year == datetime.min.year or date_hint > observed_at:
        date_hint = observed_at
    historical = observed_at - date_hint >= timedelta(days=1)
    provider = next(
        (p for p in alternatives if p.supports_time_filter == historical),
        next(iter(alternatives), None),
    )
    if provider is None:
        return ()
    return tuple(
        CollectionPartition(
            provider.source_id,
            alternate_query,
            date_hint - timedelta(days=3),
            date_hint + timedelta(days=1),
            generation=generation,
            alternate_for=lead.canonical_url,
            priority=search_acquisition_priority(alternate_for=lead.canonical_url),
        )
        for alternate_query in queries
    )
