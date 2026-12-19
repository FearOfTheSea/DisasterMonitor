"""Shared codecs for durable SQLite collection records."""

from hashlib import sha256

from pydantic import TypeAdapter

from disaster_monitor.domain.collection import CollectionPage, CollectionPartition
from disaster_monitor.domain.discovery import DiscoveryArticle
from disaster_monitor.domain.news import NewsFeedItem

# Existing journals record this notice on a successful parent retrieval
# whose child links could not be admitted. Keep the stored wording stable.
DOCUMENT_LINK_LIMIT = "Publisher report links exceed available collection capacity."

COLLECTION_PAGE = TypeAdapter(CollectionPage)
DISCOVERY_ARTICLE = TypeAdapter(DiscoveryArticle)
NEWS_FEED_ITEM = TypeAdapter(NewsFeedItem)
SEARCH_PARTITION = TypeAdapter(CollectionPartition)


def retained_article(identity: str, payload: bytes | str) -> DiscoveryArticle | None:
    """Only serve archived bytes that still match the original capture."""
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    if not isinstance(payload, bytes) or sha256(payload).hexdigest() != identity:
        return None
    return decode_retained(DISCOVERY_ARTICLE, payload)


def decode_retained[T](codec: TypeAdapter[T], payload: bytes | str) -> T | None:
    """Skip damaged rows during reads and upgrades. Claims record failed work."""
    try:
        return codec.validate_json(payload)
    except ValueError:
        return None
