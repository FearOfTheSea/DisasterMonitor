"""Deterministic news sensing and provisional-candidate promotion."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from disaster_monitor.application.ingestion.news_jobs import NewsFeedScheduler
from disaster_monitor.application.ports.news import (
    AcknowledgedNewsFeed,
    BreakingNewsFeed,
    NewsCandidateStore,
    NewsCoverageIncomplete,
    WindowedNewsFeed,
)
from disaster_monitor.domain.disaster import Disaster, SourceAuthority, SourceReference
from disaster_monitor.domain.discovery_claim_scope import (
    has_competing_cause,
    scoped_disaster_text,
)
from disaster_monitor.domain.hazards.news_classification import (
    HEADLINE_HAZARD,
    classify_major_disaster_headline,
    counted_impact_years,
    headline_location,
    reported_headline_impact,
    without_denied_impacts,
)
from disaster_monitor.domain.mention_occurrence import occurrence_role
from disaster_monitor.domain.mention_time import is_retrospective
from disaster_monitor.domain.news import (
    IncidentCandidate,
    IncidentCandidateStatus,
    NewsFeedItem,
    NewsObservation,
    earliest_publication,
)
from disaster_monitor.domain.reported_number_wording import REPORTED_NUMBER


@dataclass(frozen=True, slots=True)
class NewsIngestionResult:
    observations_seen: int
    observations_inserted: int
    candidates_inserted: int


_CAUTION = re.compile(
    r"\b(?:warnings?|alerts?|watches|watch|advisories|advisory|risks?|threats?|"
    r"forecasts?|drills?|exercises?|possible|potential|may(?!\s+\d)|might|would|could|will|"
    r"anniversary|years? ago|"
    r"scenarios?|simulations?|models? (?:shows?|predicts?)|"
    rf"if (?:(?:at least|over|more than|nearly|about) )?{REPORTED_NUMBER}|"
    r"what if|last year|every year|each year|annually|"
    r"before (?:it|they) (?:strikes?|hits?)|"
    r"(?:deny|denies|denied) (?:reports?|claims?)(?: that| of)|"
    r"no evidence (?:that|of)|"
    rf"no (?:major |powerful |severe )?(?:flash )?{HEADLINE_HAZARD}|"
    r"(?:reports?|claims?) of (?:missing people|deaths?) (?:were )?denied|"
    rf"{HEADLINE_HAZARD} (?:(?:is|are) )?(?:expected|feared|anticipated)|"
    rf"(?:expected|feared|anticipated|if|what to do when) (?:an? )?"
    rf"(?:major |powerful |severe )?(?:flash )?{HEADLINE_HAZARD}|"
    r"(?:did not|didn’t|didn't) (?:occur|happen|strike|hit))\b",
    re.I,
)
_HAZARD_YEAR = re.compile(rf"\b{HEADLINE_HAZARD} (?:in|of) ((?:19|20)\d{{2}})\b", re.I)
_INDEX_IMPACT = re.compile(
    r"\b(?:kills?|dead|deaths?|evacuated|displaced|missing|"
    rf"{HEADLINE_HAZARD} (?:burns|destroys|damages) (?:homes|houses|buildings)|"
    r"(?:forces?|forced|prompts?|prompted|triggers?|triggered) "
    r"(?:mass )?evacuations?)\b",
    re.I,
)


def _promotion(observation: NewsObservation) -> tuple[Disaster, datetime] | None:
    item = observation.item
    clock = observation.evidence_time
    if clock is None or clock > observation.observed_at:
        return None
    # One publication cannot anchor a separate incident for a retrospective
    # spanning multiple occurrence windows. Keep the original observation.
    if is_retrospective(item.title):
        return None
    title = without_denied_impacts(item.title)
    disaster = classify_major_disaster_headline(title)
    if disaster is None:
        return None
    if has_competing_cause(title):
        # An unrelated toll cannot supply the headline's major impact.
        title = scoped_disaster_text(title, title, disaster)
        if classify_major_disaster_headline(title) != disaster:
            return None
    # Allow a previous-year report to arrive across the New Year boundary.
    if _CAUTION.search(title) or any(
        int(year) not in (clock.year - 1, clock.year)
        for year in (*_HAZARD_YEAR.findall(title), *counted_impact_years(title))
    ):
        return None
    role = occurrence_role(title)
    if role in ("forecast", "historical"):
        return None
    # Only an observed impact or occurrence can qualify an index-only lead.
    if (
        item.published_at
        or role in ("reported", "ongoing")
        or _INDEX_IMPACT.search(title)
        or reported_headline_impact(title)
    ):
        return disaster, clock
    return None


_EVENT_NOISE = frozenset(
    "a an and as after amid across forces in near of on the to wildfire fire "
    "flood flooding earthquake quake landslide mudslide hurricane typhoon "
    "cyclone tropical storm volcano "
    "eruption erupts hit hits strike strikes".split()
)


class NewsCandidateIngestion:
    """Persist every observation and promote only recognized hazards."""

    def __init__(
        self,
        feed: BreakingNewsFeed,
        store: NewsCandidateStore,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        lookback: timedelta = timedelta(minutes=30),
    ) -> None:
        self._feed = feed
        self._store = store
        self._clock = clock
        self._lookback = lookback

    async def refresh(
        self, *, scheduled_since: datetime | None = None
    ) -> NewsIngestionResult:
        now = self._clock()
        since = now - self._lookback
        if isinstance(self._feed, AcknowledgedNewsFeed):
            # Keep the original poll's overlap on retries. A rolling feed
            # requires only one request, even when its worker was delayed.
            if scheduled_since is not None:
                overlap = max(timedelta(0), self._lookback - NewsFeedScheduler.interval)
                since = min(
                    since, max(scheduled_since - overlap, now - timedelta(hours=2))
                )
            async with self._feed.open_batch(since=since, now=now) as items:
                result = await self._ingest(items, self._clock())
                if scheduled_since is not None and scheduled_since < since:
                    raise NewsCoverageIncomplete(
                        f"Feed catch-up limit: {scheduled_since.isoformat()} "
                        f"to {since.isoformat()}"
                    )
                return result
        if scheduled_since is not None and isinstance(self._feed, WindowedNewsFeed):
            seen = inserted = promoted = 0
            async for batch in self._feed.scheduled_batches(
                since=min(since, scheduled_since), now=now
            ):
                result = await self._ingest(batch, self._clock())
                seen += result.observations_seen
                inserted += result.observations_inserted
                promoted += result.candidates_inserted
            return NewsIngestionResult(seen, inserted, promoted)
        return await self._ingest(
            await self._feed.fetch_since(since=since, now=now), now
        )

    async def _ingest(
        self, items: tuple[NewsFeedItem, ...], now: datetime
    ) -> NewsIngestionResult:
        observations_inserted = 0
        pending = []
        earliest = now
        for item in items:
            if item.published_at is not None and item.published_at > now:
                continue
            observation, inserted, origin = await self._retain(item, now)
            observations_inserted += int(inserted)
            if signal := _promotion(observation):
                disaster, clock = signal
                earliest = min(earliest, clock, origin.observed_at)
                pending.append((observation, disaster, clock, origin, inserted))

        if not pending:
            return NewsIngestionResult(len(items), observations_inserted, 0)

        # A correction can move publication to either side of the first
        # sighting. Its revision was created no earlier than either clock.
        since = earliest.astimezone(UTC).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        latest = _CandidateIndex()
        for retained in await self._store.latest_incident_candidates(
            since=since, clock="candidate_created_at"
        ):
            latest.record(retained)
        # A retry can contain just the stale edition. Include publisher
        # corrections retained in previous polls, even if they were warnings.
        updates = await self._store.latest_news_updates(
            self._feed.source_id,
            {(obs.item.external_id, obs.item.canonical_url) for obs, *_ in pending},
        )
        candidates_inserted = 0
        for observation, disaster, clock, origin, inserted in pending:
            item = observation.item
            updated = updates.get((item.external_id, item.canonical_url))
            if updated and (
                item.published_at is None or _superseded(observation, updated)
            ):
                continue
            prior_id = None
            if observation != origin or not inserted:
                prior_id = latest.cited_by(origin, disaster)
                if prior_id is None and observation != origin:
                    # A warning or undated edition can precede the first impact.
                    # Revisions may change both the headline and evidence day.
                    for edition in await self._store.timed_news_observations(origin):
                        if prior_id := latest.cited_by(edition, disaster):
                            break
            candidate_id = prior_id or latest.match(
                disaster, headline_location(item.title), clock, origin
            )
            candidate = _candidate(
                observation,
                disaster,
                clock,
                now,
                candidate_id,
                latest.by_id.get(candidate_id),
            )
            if candidate and await self._store.append_incident_candidate(candidate):
                latest.record(candidate)
                candidates_inserted += 1
        return NewsIngestionResult(
            len(items), observations_inserted, candidates_inserted
        )

    async def _retain(
        self, item: NewsFeedItem, now: datetime
    ) -> tuple[NewsObservation, bool, NewsObservation]:
        observation = _observation(self._feed.source_id, item, now)
        saved, inserted = await self._append_or_read(observation)
        origin = saved
        if not inserted and _edition(saved.item) != _edition(item):
            revision = hashlib.sha256(_edition(item).encode()).hexdigest()[:16]
            observation = replace(
                observation, observation_id=f"{observation.observation_id}:{revision}"
            )
            saved, inserted = await self._append_or_read(observation)
        # A missing or future index clock cannot anchor a detection. Retain
        # the first usable correction once, ignoring subsequent index churn.
        if observation.evidence_time is not None and saved.evidence_time is None:
            saved, inserted = await self._append_or_read(
                replace(
                    observation, observation_id=f"{observation.observation_id}:indexed"
                )
            )
        return saved, inserted, origin

    async def _append_or_read(
        self, observation: NewsObservation
    ) -> tuple[NewsObservation, bool]:
        if await self._store.append_news_observation(observation):
            return observation, True
        # Promotion may have failed after the first write. Recover its timestamp.
        return await self._store.read_news_observation(
            observation.observation_id
        ), False


def _valid_update(
    item: NewsFeedItem | SourceReference, observed_at: datetime
) -> datetime | None:
    # Retain the raw feed metadata on the observation, but an impossible
    # update cannot establish freshness or veto a later publisher correction.
    if (
        item.updated_at
        and item.updated_at <= observed_at
        and (item.published_at is None or item.updated_at >= item.published_at)
    ):
        return item.updated_at
    return None


def _superseded(observation: NewsObservation, update: datetime | None) -> bool:
    if update is None:
        return False
    item = observation.item
    clock = _valid_update(item, observation.observed_at) or item.published_at
    return clock is None or clock < update


class _CandidateIndex:
    """Keep revision IDs stable while matching new reports by current evidence."""

    def __init__(self) -> None:
        self.by_id: dict[str, IncidentCandidate] = {}
        self._matches: dict[str, set[str]] = {}

    @staticmethod
    def _key(candidate: IncidentCandidate) -> str:
        return _candidate_id(
            candidate.disaster, candidate.location, candidate.event_time
        )

    def record(self, candidate: IncidentCandidate) -> None:
        identity = candidate.candidate_id
        if previous := self.by_id.get(identity):
            self._matches[self._key(previous)].discard(identity)
        self.by_id[identity] = candidate
        self._matches.setdefault(self._key(candidate), set()).add(identity)

    def match(
        self,
        disaster: Disaster,
        location: str,
        clock: datetime,
        origin: NewsObservation,
    ) -> str:
        key = _candidate_id(disaster, location, clock)
        if matches := self._matches.get(key):
            return key if key in matches else min(matches)
        if key not in self.by_id:
            return key
        # A corrected candidate still owns the original ID. A new story
        # on its former day must never inherit its evidence or verification.
        return f"{key}:{origin.observation_id.removeprefix('news:')}"

    def cited_by(self, edition: NewsObservation, disaster: Disaster) -> str | None:
        signal = _promotion(edition)
        if not signal or signal[0] != disaster:
            return None
        key = _candidate_id(disaster, headline_location(edition.item.title), signal[1])
        # A correction may cite either the original day or the revised day.
        for identity in (key, *sorted(self._matches.get(key, ()))):
            prior = self.by_id.get(identity)
            if prior and any(
                source.source_id == edition.source_id
                and source.canonical_url == edition.item.canonical_url
                for source in prior.sources
            ):
                return identity
        return None


def _candidate(
    observation: NewsObservation,
    disaster: Disaster,
    clock: datetime,
    now: datetime,
    candidate_id: str,
    existing: IncidentCandidate | None,
) -> IncidentCandidate | None:
    item = observation.item
    location = headline_location(item.title)
    source = SourceReference(
        source_id=observation.source_id,
        publisher=item.publisher,
        title=item.title,
        canonical_url=item.canonical_url,
        published_at=item.published_at,
        publication_precision="exact" if item.published_at else "unknown",
        updated_at=_valid_update(item, observation.observed_at),
        retrieved_at=observation.observed_at,
        authority=SourceAuthority.SECONDARY,
    )
    if existing is not None and any(
        prior.source_id == source.source_id
        and prior.canonical_url == source.canonical_url
        and (
            _source_edition(prior) == _source_edition(source)
            or prior.retrieved_at > source.retrieved_at
            or (
                (prior.known_publication is not None or source.published_at is None)
                and _superseded(observation, _valid_update(prior, prior.retrieved_at))
            )
            or (prior.known_publication is not None and source.published_at is None)
        )
        for prior in existing.sources
    ):
        return None
    candidates = (*existing.sources, source) if existing is not None else (source,)
    sources = tuple(
        sorted(
            {
                (entry.source_id, entry.canonical_url): entry for entry in candidates
            }.values(),
            key=lambda entry: (
                entry.known_publication or entry.retrieved_at,
                entry.source_id,
                entry.canonical_url,
            ),
        )
    )
    # Retain the earliest index signal across revisions, even if a publisher
    # report arrives later. Only dated reports can supply a reporting time.
    published = earliest_publication(sources)
    news_break_at = min(clock, published or clock)
    if existing and (
        existing.news_break_at < existing.event_time
        or any(s.known_publication is None for s in existing.sources)
    ):
        news_break_at = min(news_break_at, existing.news_break_at)
    first_observed_at = min(source_item.retrieved_at for source_item in sources)
    if existing:
        # A publisher can correct a timestamp past our original observation.
        # Keep that sighting as the latest possible break, never as publication.
        first_observed_at = min(first_observed_at, existing.first_observed_at)
        news_break_at = min(news_break_at, first_observed_at)
    revision_material = json.dumps(
        [(s.source_id, s.canonical_url, _source_edition(s)) for s in sources]
    )
    return IncidentCandidate(
        candidate_id=candidate_id,
        revision_id=f"{candidate_id}:{hashlib.sha256(revision_material.encode()).hexdigest()[:16]}",
        disaster=disaster,
        location=location,
        event_time=published or news_break_at,
        status=existing.status
        if existing
        else IncidentCandidateStatus.PROVISIONAL_NEWS_DETECTED,
        verified_at=existing.verified_at if existing else None,
        rejected_at=existing.rejected_at if existing else None,
        sources=sources,
        news_break_at=news_break_at,
        first_observed_at=first_observed_at,
        candidate_created_at=now,
    )


def _source_edition(source: SourceReference) -> tuple[str, str]:
    # A newly confirmed publication date is a new edition even if its digits
    # match a placeholder. Keep the feed observation identity unchanged.
    return _edition(source), source.publication_precision


def _edition(item: NewsFeedItem | SourceReference) -> str:
    return json.dumps(
        (
            item.publisher,
            item.title,
            item.published_at.astimezone(UTC).isoformat()
            if item.published_at
            else None,
            item.updated_at.astimezone(UTC).isoformat() if item.updated_at else None,
        )
    )


def _observation(
    source_id: str, item: NewsFeedItem, observed_at: datetime
) -> NewsObservation:
    identity = hashlib.sha256(
        f"{source_id}|{item.external_id}|{item.canonical_url}".encode()
    ).hexdigest()
    return NewsObservation(
        observation_id=f"news:{identity[:32]}",
        source_id=source_id,
        item=item,
        observed_at=observed_at,
    )


def _candidate_id(disaster: Disaster, location: str, clock: datetime) -> str:
    identity_text = unicodedata.normalize("NFC", location.casefold())
    tokens = re.findall(r"[^\W_]+", identity_text)
    signature = " ".join(sorted(set(tokens) - _EVENT_NOISE)) or identity_text
    day = clock.astimezone(UTC).date().isoformat()
    digest = hashlib.sha256(f"{disaster.value}|{signature}|{day}".encode()).hexdigest()[
        :24
    ]
    return f"news-candidate:{digest}"
