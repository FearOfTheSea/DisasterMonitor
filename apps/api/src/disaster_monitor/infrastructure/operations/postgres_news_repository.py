"""PostgreSQL persistence for immutable news observations and candidates."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, cast

from disaster_monitor.domain.disaster import Disaster, source_from_document
from disaster_monitor.domain.incident_watch_documents import source_document
from disaster_monitor.domain.news import (
    CandidateClock,
    IncidentCandidate,
    IncidentCandidateStatus,
    NewsFeedItem,
    NewsObservation,
)
from disaster_monitor.infrastructure.operations.postgres_repository_base import (
    PostgresRepositoryBase,
)


class PostgresNewsRepository(PostgresRepositoryBase):
    async def append_news_observation(self, observation: NewsObservation) -> bool:
        item = observation.item
        return await self._insert(
            """
            INSERT INTO news_observation(
                observation_id, source_id, external_id, publisher, title,
                canonical_url, published_at, updated_at, observed_at, indexed_at
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (observation_id) DO NOTHING
            """,
            (
                observation.observation_id,
                observation.source_id,
                item.external_id,
                item.publisher,
                item.title,
                item.canonical_url,
                item.published_at,
                item.updated_at,
                observation.observed_at,
                item.indexed_at,
            ),
        )

    async def read_news_observation(self, observation_id: str) -> NewsObservation:
        row = await self._fetchone(
            """
            SELECT source_id, external_id, publisher, title, canonical_url,
                   published_at, updated_at, indexed_at, observed_at
            FROM news_observation WHERE observation_id = %s
            """,
            (observation_id,),
        )
        if row is None:
            raise KeyError(observation_id)
        return _observation(observation_id, **row)

    async def latest_news_updates(
        self, source_id: str, stories: set[tuple[str, str]]
    ) -> dict[tuple[str, str], datetime]:
        if not stories:
            return {}
        identifiers, urls = zip(*stories, strict=True)
        rows = await self._fetchall(
            """
            SELECT external_id, canonical_url, max(updated_at) AS latest
            FROM news_observation
            JOIN unnest(%s::text[], %s::text[]) AS requested(external_id, canonical_url)
              USING (external_id, canonical_url)
            WHERE source_id = %s AND updated_at BETWEEN published_at AND observed_at
            GROUP BY external_id, canonical_url
            """,
            (list(identifiers), list(urls), source_id),
        )
        return {
            (row["external_id"], row["canonical_url"]): row["latest"] for row in rows
        }

    async def timed_news_observations(
        self, origin: NewsObservation
    ) -> tuple[NewsObservation, ...]:
        rows = await self._fetchall(
            """
            SELECT observation_id, source_id, external_id, publisher, title,
                   canonical_url, published_at, updated_at, indexed_at, observed_at
            FROM news_observation
            WHERE source_id=%s AND external_id=%s AND canonical_url=%s
              AND (published_at IS NOT NULL OR indexed_at <= observed_at)
            ORDER BY observed_at, observation_id
            """,
            (origin.source_id, origin.item.external_id, origin.item.canonical_url),
        )
        return tuple(_observation(**row) for row in rows)

    async def append_incident_candidate(self, candidate: IncidentCandidate) -> bool:
        return await self._insert(
            """
            INSERT INTO incident_candidate_revision(
                revision_id, candidate_id, disaster, location, event_time,
                status, sources, news_break_at, first_observed_at,
                candidate_created_at, verified_at, rejected_at
            ) VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s)
            ON CONFLICT (revision_id) DO NOTHING
            """,
            (
                candidate.revision_id,
                candidate.candidate_id,
                candidate.disaster.value,
                candidate.location,
                candidate.event_time,
                candidate.status.value,
                json.dumps([source_document(item) for item in candidate.sources]),
                candidate.news_break_at,
                candidate.first_observed_at,
                candidate.candidate_created_at,
                candidate.verified_at,
                candidate.rejected_at,
            ),
        )

    async def latest_incident_candidates(
        self, *, since: datetime, clock: CandidateClock = "news_break_at"
    ) -> tuple[IncidentCandidate, ...]:
        rows = await self._fetchall(
            """
            SELECT * FROM (
                SELECT DISTINCT ON (candidate_id)
                    revision_id, candidate_id, disaster, location, event_time,
                    status, sources, news_break_at, first_observed_at,
                    candidate_created_at, verified_at, rejected_at
                FROM incident_candidate_revision
                ORDER BY candidate_id, candidate_created_at DESC,
                    (rejected_at IS NOT NULL) DESC, (verified_at IS NOT NULL) DESC,
                    jsonb_array_length(sources) DESC,
                    (SELECT count(*) FROM jsonb_array_elements(sources) AS evidence
                     WHERE evidence->>'published_at' IS NOT NULL
                       AND evidence->>'publication_precision' IS DISTINCT FROM 'unknown'
                    ) DESC, revision_id DESC
            ) AS latest
            WHERE (CASE %s
                WHEN 'first_observed_at' THEN first_observed_at
                WHEN 'event_time' THEN event_time
                WHEN 'candidate_created_at' THEN candidate_created_at
                ELSE news_break_at END) >= %s
            """,
            (clock, since),
        )
        return tuple(
            sorted(
                (_candidate(row) for row in rows),
                key=lambda item: (item.news_break_at, item.candidate_id),
                reverse=True,
            )
        )


def _candidate(row: dict[str, Any]) -> IncidentCandidate:
    raw_sources = row["sources"]
    source_items = (
        json.loads(raw_sources) if isinstance(raw_sources, str) else raw_sources
    )
    return IncidentCandidate(
        revision_id=str(row["revision_id"]),
        candidate_id=str(row["candidate_id"]),
        disaster=Disaster(str(row["disaster"])),
        location=str(row["location"]),
        event_time=cast(datetime, row["event_time"]),
        status=IncidentCandidateStatus(str(row["status"])),
        sources=tuple(source_from_document(item) for item in source_items),
        news_break_at=cast(datetime, row["news_break_at"]),
        first_observed_at=cast(datetime, row["first_observed_at"]),
        candidate_created_at=cast(datetime, row["candidate_created_at"]),
        verified_at=cast(datetime | None, row["verified_at"]),
        rejected_at=cast(datetime | None, row["rejected_at"]),
    )


def _observation(
    observation_id: str, source_id: str, observed_at: datetime, **item: Any
) -> NewsObservation:
    return NewsObservation(observation_id, source_id, NewsFeedItem(**item), observed_at)
