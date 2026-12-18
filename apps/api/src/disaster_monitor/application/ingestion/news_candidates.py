"""Deterministic news sensing and provisional-candidate promotion."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from disaster_monitor.application.ports.news import BreakingNewsFeed, NewsCandidateStore
from disaster_monitor.domain.disaster import Disaster, SourceAuthority, SourceReference
from disaster_monitor.domain.hazards.news_classification import (
    classify_major_disaster_headline,
)
from disaster_monitor.domain.news import (
    IncidentCandidate,
    IncidentCandidateStatus,
    NewsFeedItem,
    NewsObservation,
)


@dataclass(frozen=True, slots=True)
class NewsIngestionResult:
    observations_seen: int
    observations_inserted: int
    candidates_inserted: int


_LOCATION_PATTERNS = (
    re.compile(r"\b(?:near|in|across)\s+([^:;]+?)(?:\s+(?:as|after|amid)\b|$)", re.I),
    re.compile(
        r"\b(?:hits?|strikes?|forces evacuations near)\s+([^:;]+?)"
        r"(?:\s+(?:as|after|amid)\b|$)",
        re.I,
    ),
)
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

    async def refresh(self) -> NewsIngestionResult:
        now = self._clock()
        items = await self._feed.fetch_since(since=now - self._lookback, now=now)
        observations_inserted = 0
        pending = []
        earliest = now
        for item in items:
            if item.published_at is not None and item.published_at > now:
                continue
            observation, inserted = await self._retain(item, now)
            observations_inserted += int(inserted)
            if item.published_at is None:
                continue
            disaster = classify_major_disaster_headline(item.title)
            if disaster is not None:
                earliest = min(earliest, item.published_at)
                pending.append((observation, disaster))

        if not pending:
            return NewsIngestionResult(len(items), observations_inserted, 0)

        # Candidate identity includes the UTC publication day.
        since = earliest.astimezone(UTC).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        latest = {
            c.candidate_id: c
            for c in await self._store.latest_incident_candidates(since=since)
        }
        candidates_inserted = 0
        for observation, disaster in pending:
            candidate = _candidate(observation, disaster, now, latest)
            if candidate and await self._store.append_incident_candidate(candidate):
                latest[candidate.candidate_id] = candidate
                candidates_inserted += 1
        return NewsIngestionResult(
            len(items), observations_inserted, candidates_inserted
        )

    async def _retain(
        self, item: NewsFeedItem, now: datetime
    ) -> tuple[NewsObservation, bool]:
        observation = _observation(self._feed.source_id, item, now)
        if await self._store.append_news_observation(observation):
            return observation, True
        # Promotion may have failed after the first write. Recover its timestamp.
        saved = await self._store.read_news_observation(observation.observation_id)
        if _edition(saved.item) == _edition(item):
            return saved, False
        # Keep publisher corrections separate from changes in index timestamps.
        revision = hashlib.sha256(_edition(item).encode()).hexdigest()[:16]
        revised = replace(
            observation, observation_id=f"{observation.observation_id}:{revision}"
        )
        if await self._store.append_news_observation(revised):
            return revised, True
        return await self._store.read_news_observation(revised.observation_id), False


def _candidate(
    observation: NewsObservation,
    disaster: Disaster,
    now: datetime,
    latest: dict[str, IncidentCandidate],
) -> IncidentCandidate | None:
    item = observation.item
    assert item.published_at is not None
    location = _location(item.title)
    candidate_id = _candidate_id(disaster, location, published_at=item.published_at)
    existing = latest.get(candidate_id)
    source = SourceReference(
        source_id=observation.source_id,
        publisher=item.publisher,
        title=item.title,
        canonical_url=item.canonical_url,
        published_at=item.published_at,
        updated_at=item.updated_at,
        retrieved_at=observation.observed_at,
        authority=SourceAuthority.SECONDARY,
    )
    if existing is not None and any(
        prior.source_id == source.source_id
        and prior.canonical_url == source.canonical_url
        and (
            _edition(prior) == _edition(source)
            or prior.retrieved_at > source.retrieved_at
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
                entry.published_at or entry.retrieved_at,
                entry.source_id,
                entry.canonical_url,
            ),
        )
    )
    news_break_at = min(
        source_item.published_at or source_item.retrieved_at for source_item in sources
    )
    first_observed_at = min(source_item.retrieved_at for source_item in sources)
    if existing and existing.first_observed_at >= news_break_at:
        first_observed_at = min(first_observed_at, existing.first_observed_at)
    revision_material = json.dumps(
        [(s.source_id, s.canonical_url, _edition(s)) for s in sources]
    )
    return IncidentCandidate(
        candidate_id=candidate_id,
        revision_id=f"{candidate_id}:{hashlib.sha256(revision_material.encode()).hexdigest()[:16]}",
        disaster=disaster,
        location=location,
        event_time=news_break_at,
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


def _location(title: str) -> str:
    for pattern in _LOCATION_PATTERNS:
        match = pattern.search(title)
        if match:
            value = match.group(1).strip(" .,-")
            if value:
                return value
    return title.strip()


def _candidate_id(disaster: Disaster, location: str, *, published_at: datetime) -> str:
    identity_text = unicodedata.normalize("NFC", location.casefold())
    tokens = re.findall(r"[^\W_]+", identity_text)
    signature = " ".join(sorted(set(tokens) - _EVENT_NOISE)) or identity_text
    day = published_at.astimezone(UTC).date().isoformat()
    digest = hashlib.sha256(f"{disaster.value}|{signature}|{day}".encode()).hexdigest()[
        :24
    ]
    return f"news-candidate:{digest}"
