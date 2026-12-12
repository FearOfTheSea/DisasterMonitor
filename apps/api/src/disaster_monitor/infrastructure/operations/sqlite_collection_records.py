"""Shared codecs for durable SQLite collection records."""

from pydantic import TypeAdapter

from disaster_monitor.domain.collection import CollectionPage, CollectionPartition
from disaster_monitor.domain.discovery import DiscoveryArticle
from disaster_monitor.domain.news import NewsFeedItem

COLLECTION_PAGE = TypeAdapter(CollectionPage)
DISCOVERY_ARTICLE = TypeAdapter(DiscoveryArticle)
NEWS_FEED_ITEM = TypeAdapter(NewsFeedItem)
SEARCH_PARTITION = TypeAdapter(CollectionPartition)
