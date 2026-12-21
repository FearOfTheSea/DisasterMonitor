"""Bounded reuse of a retained capture for an unchanged metadata observation."""

from datetime import datetime, timedelta

from disaster_monitor.domain.discovery import DiscoveryArticle, publication_bounds
from disaster_monitor.domain.news import NewsFeedItem

# Unchanged index metadata cannot prove the publisher body stayed unchanged.
# Reuse preserves the old capture time and expires to permit another body request.
RETAINED_OBSERVATION_MAX_AGE = timedelta(days=1)


def can_reuse_observation(
    lead: NewsFeedItem,
    retained_lead: NewsFeedItem,
    article: DiscoveryArticle,
    *,
    now: datetime,
) -> bool:
    """Routing identities and query hints do not constitute a new observation."""
    source = article.source
    bounds = publication_bounds(source)
    if bounds is None or not any((lead.published_at, lead.updated_at, lead.indexed_at)):
        return False
    if (
        lead.canonical_url != retained_lead.canonical_url
        or lead.publisher != retained_lead.publisher
        or lead.title != retained_lead.title
        or lead.search_title != retained_lead.search_title
        or lead.indexed_at != retained_lead.indexed_at
        # Publisher-local dates anchor relative references in the report.
        or str(lead.published_at) != str(retained_lead.published_at)
        or str(lead.updated_at) != str(retained_lead.updated_at)
    ):
        return False
    # A capture cannot cover a later sighting or a publisher update that
    # predates the report. Keep the capture but allow another publisher read.
    earliest, _ = bounds
    if not earliest <= (source.updated_at or earliest) <= source.retrieved_at:
        return False
    if lead.indexed_at is not None and lead.indexed_at > source.retrieved_at:
        return False
    return (
        bool(article.text.strip())
        and source.canonical_url == lead.canonical_url
        and article.indexed_at == lead.indexed_at
        and source.title in (lead.title, lead.search_title)
        and (
            lead.published_at is None
            or str(lead.published_at) == str(source.published_at)
        )
        and (lead.updated_at is None or str(lead.updated_at) == str(source.updated_at))
        and timedelta(0) <= now - source.retrieved_at <= RETAINED_OBSERVATION_MAX_AGE
    )
