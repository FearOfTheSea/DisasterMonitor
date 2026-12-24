"""Construct discovery collection, local read adapters, and lifecycle hooks."""

from dataclasses import dataclass
from typing import Protocol

from disaster_monitor.application.incidents.discovery_scan import DiscoveryScanService
from disaster_monitor.application.incidents.indexed_reporting import (
    IndexedReportingQueries,
)
from disaster_monitor.application.incidents.resumable_discovery import (
    ResumableDiscovery,
)
from disaster_monitor.application.ports.collection import CollectionProvider
from disaster_monitor.application.ports.discovery import DiscoveryStore
from disaster_monitor.application.ports.geography import CountryCatalog
from disaster_monitor.application.ports.mention_geography import MentionPlaceResolver
from disaster_monitor.application.ports.reporting_captures import ReportingCaptureReader
from disaster_monitor.infrastructure.app_dependencies import AppLifecycle, AsyncHook
from disaster_monitor.infrastructure.configuration import Settings
from disaster_monitor.infrastructure.geography.nominatim_mentions import (
    NominatimMentionResolver,
)
from disaster_monitor.infrastructure.news.bing_collection import (
    BingRssCollectionProvider,
)
from disaster_monitor.infrastructure.news.collection_providers import (
    GdeltCollectionProvider,
    PublicCollectionArticleReader,
    ReliefWebCollectionProvider,
)
from disaster_monitor.infrastructure.news.gdelt_archive import (
    GdeltArchiveCollectionProvider,
)
from disaster_monitor.infrastructure.news.gdelt_gkg import GdeltGkgCollectionProvider
from disaster_monitor.infrastructure.news.google_news_collection import (
    GoogleNewsCollectionProvider,
)
from disaster_monitor.infrastructure.news.public_documents import PublicDocumentReader
from disaster_monitor.infrastructure.news.wikipedia_collection import (
    WikipediaCitationCollectionProvider,
)
from disaster_monitor.infrastructure.operations.file_discovery_store import (
    FileDiscoveryStore,
)
from disaster_monitor.infrastructure.operations.sqlite_collection import (
    SQLiteCollectionJournal,
)
from disaster_monitor.infrastructure.operations.sqlite_indexed_reporting import (
    SQLiteIndexedReportingReader,
)
from disaster_monitor.infrastructure.operations.sqlite_public_document_access import (
    SQLitePublicDocumentAccess,
)
from disaster_monitor.infrastructure.operations.sqlite_reporting_captures import (
    SQLiteReportingCaptureReader,
)


@dataclass(frozen=True, slots=True)
class DiscoveryServices:
    scans: DiscoveryScanService
    indexed_reporting: IndexedReportingQueries
    store: DiscoveryStore
    capture_reader: ReportingCaptureReader
    place_resolver: MentionPlaceResolver | None
    lifecycle: AppLifecycle


class ClosableCollectionProvider(CollectionProvider, Protocol):
    async def aclose(self) -> None: ...


def build_discovery_services(
    settings: Settings,
    country_catalog: CountryCatalog,
    *,
    scans: DiscoveryScanService | None = None,
) -> DiscoveryServices:
    path = settings.discovery_collection_path
    legacy = FileDiscoveryStore(settings.discovery_scan_store_path)
    journal = SQLiteCollectionJournal(
        path,
        legacy=legacy,
        pass_seconds=settings.discovery_pass_seconds,
        maximum_leads=settings.discovery_capacity_records,
        maximum_bytes=settings.discovery_storage_max_bytes,
        maximum_metadata_requests=(
            settings.discovery_metadata_request_limit
            if settings.discovery_metadata_request_limit is not None
            else settings.discovery_page_budget * 6
        ),
        # Classify retained archive work even when its providers are disabled.
        bulk_index_providers=frozenset(
            (
                GdeltArchiveCollectionProvider.source_id,
                GdeltGkgCollectionProvider.source_id,
            )
        ),
        reserved_targeted_leads=settings.discovery_capacity_records // 5,
    )
    capture_reader = SQLiteReportingCaptureReader(path)
    place_resolver = (
        NominatimMentionResolver(
            settings.discovery_place_endpoint, settings.discovery_place_cache_path
        )
        if settings.discovery_place_endpoint
        else None
    )
    provider_shutdown: tuple[AsyncHook, ...] = ()
    legacy_startup: tuple[AsyncHook, ...] = ()
    if scans is None:
        legacy_startup = (legacy.recover,)
        providers = _build_collection_providers(settings, country_catalog)
        provider_shutdown = tuple(provider.aclose for provider in providers)
        country_names = frozenset(
            name.casefold()
            for country in country_catalog.countries()
            for name in (country.canonical_name, *country.aliases)
        )
        scans = DiscoveryScanService(
            (),
            journal,
            capture_reader=capture_reader,
            place_resolver=place_resolver,
            country_names=country_names,
            collection=ResumableDiscovery(
                providers,
                PublicCollectionArticleReader(
                    reader=PublicDocumentReader(
                        timeout_seconds=settings.news_feed_timeout_seconds,
                        access=SQLitePublicDocumentAccess(
                            path.with_suffix(".access.sqlite")
                        ),
                    ),
                    timeout_seconds=settings.news_feed_timeout_seconds,
                ),
                journal,
                page_budget=settings.discovery_page_budget,
                pass_seconds=settings.discovery_pass_seconds,
                country_names=country_names,
            ),
        )
    return DiscoveryServices(
        scans=scans,
        indexed_reporting=IndexedReportingQueries(SQLiteIndexedReportingReader(path)),
        store=journal,
        capture_reader=capture_reader,
        place_resolver=place_resolver,
        lifecycle=AppLifecycle(
            startup_hooks=(*legacy_startup, scans.recover),
            shutdown_hooks=(
                scans.aclose,
                *provider_shutdown,
                *((place_resolver.aclose,) if place_resolver is not None else ()),
            ),
        ),
    )


def _build_collection_providers(
    settings: Settings, country_catalog: CountryCatalog
) -> tuple[ClosableCollectionProvider, ...]:
    if not settings.news_sensing_enabled:
        return ()
    timeout = settings.news_feed_timeout_seconds
    providers: list[ClosableCollectionProvider] = [
        ReliefWebCollectionProvider(
            app_name=settings.reliefweb_app_name, timeout_seconds=timeout
        )
    ]
    if settings.google_news_rss_enabled:
        providers.append(
            GoogleNewsCollectionProvider(
                countries=country_catalog.countries, timeout_seconds=timeout
            )
        )
    if settings.bing_news_rss_enabled:
        providers.append(BingRssCollectionProvider(timeout_seconds=timeout))
    if settings.wikipedia_news_enabled:
        providers.append(WikipediaCitationCollectionProvider(timeout_seconds=timeout))
    if settings.gdelt_news_enabled:
        providers.append(GdeltCollectionProvider(timeout_seconds=timeout))
        if settings.gdelt_gkg_enabled:
            providers.append(GdeltGkgCollectionProvider(timeout_seconds=timeout))
        if settings.gdelt_archive_enabled:
            providers.append(GdeltArchiveCollectionProvider(timeout_seconds=timeout))
    return tuple(providers)
