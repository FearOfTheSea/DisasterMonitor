from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest

from disaster_monitor.domain.disaster import Disaster, SourceReference
from disaster_monitor.domain.news import (
    IncidentCandidate,
    IncidentCandidateStatus,
    NewsFeedItem,
    NewsObservation,
)
from disaster_monitor.infrastructure.operations.memory_repository import (
    InMemoryOperationalRepository,
)
from disaster_monitor.infrastructure.operations.postgres_repository import (
    PostgresOperationalRepository,
)


def wildfire_candidate(now):
    identity = uuid4().hex
    source = SourceReference(
        source_id="gdelt-news",
        publisher="Associated Press",
        title="Major wildfire forces evacuations near Test Region",
        canonical_url=f"https://apnews.com/article/{identity}",
        published_at=now - timedelta(hours=1),
        updated_at=None,
        retrieved_at=now,
    )
    return IncidentCandidate(
        candidate_id=f"news-candidate:{identity}",
        revision_id=f"news-candidate:{identity}:1",
        disaster=Disaster.WILDFIRE,
        location="Test Region",
        event_time=now - timedelta(hours=1),
        status=IncidentCandidateStatus.PROVISIONAL_NEWS_DETECTED,
        sources=(source,),
        news_break_at=now - timedelta(hours=1),
        first_observed_at=now,
        candidate_created_at=now,
    )


@pytest.mark.postgres
async def test_postgres_news_candidate_survives_repository_recreation(
    postgres_dsn: str,
) -> None:
    repository = PostgresOperationalRepository(postgres_dsn)
    await repository.migrate()
    now = datetime.now(UTC)
    candidate = wildfire_candidate(now)
    assert await repository.append_incident_candidate(candidate)
    reopened = PostgresOperationalRepository(postgres_dsn)

    assert candidate in await reopened.latest_incident_candidates(
        since=now - timedelta(days=1)
    )


@pytest.mark.postgres
async def test_postgres_persists_unknown_publication_and_distinct_indexing(
    postgres_dsn,
):
    repository = PostgresOperationalRepository(postgres_dsn)
    await repository.migrate()
    now = datetime.now(UTC)
    identity = uuid4().hex
    observation = NewsObservation(
        identity,
        "gdelt-news",
        NewsFeedItem(
            identity,
            "Unfamiliar News",
            "Drought reporting",
            f"https://news.example/{identity}",
            published_at=None,
            updated_at=None,
            indexed_at=now,
        ),
        now,
    )
    assert await repository.append_news_observation(observation)
    async with await psycopg.AsyncConnection.connect(postgres_dsn) as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "SELECT published_at,indexed_at,observed_at FROM news_observation "
                "WHERE observation_id=%s",
                (identity,),
            )
            assert await cursor.fetchone() == (None, now, now)


@pytest.fixture(params=["memory", pytest.param("postgres", marks=pytest.mark.postgres)])
async def store(request):
    if request.param == "memory":
        return InMemoryOperationalRepository()
    repository = PostgresOperationalRepository(request.getfixturevalue("postgres_dsn"))
    await repository.migrate()
    return repository


async def test_candidate_window_applies_after_revision_selection(store):
    now = datetime.now(UTC)
    first = wildfire_candidate(now)
    earlier = now - timedelta(days=2)
    revised = replace(
        first,
        revision_id=first.revision_id + "2",
        news_break_at=earlier,
        event_time=earlier,
        candidate_created_at=now + timedelta(seconds=1),
    )
    await store.append_incident_candidate(first)
    await store.append_incident_candidate(revised)
    assert first not in await store.latest_incident_candidates(
        since=now - timedelta(days=1)
    )
    assert revised in await store.latest_incident_candidates(since=earlier)


async def test_concurrent_candidate_updates_keep_richer_evidence_then_review(store):
    now = datetime.now(UTC)
    first = wildfire_candidate(now)
    source = replace(first.sources[0], canonical_url="https://daily.example/second")
    # The revision suffix is an opaque hash, not a time sequence.
    richer = replace(
        first, revision_id=first.candidate_id + ":0", sources=(*first.sources, source)
    )
    for revision in (first, richer):
        await store.append_incident_candidate(revision)
    since = now - timedelta(days=1)
    assert richer in await store.latest_incident_candidates(since=since)
    rejected = replace(
        richer,
        revision_id=first.candidate_id + ":00",
        status=IncidentCandidateStatus.REJECTED,
        rejected_at=now,
    )
    await store.append_incident_candidate(rejected)
    assert rejected in await store.latest_incident_candidates(since=since)
