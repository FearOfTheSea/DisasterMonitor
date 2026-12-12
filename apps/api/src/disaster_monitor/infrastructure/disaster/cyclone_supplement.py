"""Scope checks and storm-name normalization shared by NOAA cyclone supplements."""

import re
from abc import ABC, abstractmethod
from datetime import datetime

from disaster_monitor.application.disaster import (
    DisasterQuery,
    ProviderBatch,
    WorldwideDisasterEvent,
    WorldwideDisasterQuery,
)
from disaster_monitor.domain.disaster import Disaster, DisasterEvent, SituationReport
from disaster_monitor.infrastructure.disaster.feed_adapter import FeedAdapter


class GdacsCycloneSupplement(FeedAdapter, ABC):
    """Acquire provider products only for a cyclone selected from GDACS."""

    async def get_situation_reports(
        self, event: DisasterEvent, query: DisasterQuery, *, now: datetime
    ) -> ProviderBatch[SituationReport]:
        if not _eligible(event, query.disaster) or (
            event.country.alpha3_code != query.country.alpha3_code
        ):
            return ProviderBatch()
        return await self._get_reports(
            event,
            now=now,
            countries=(query.country.canonical_name,),
            country_codes=(query.country.alpha3_code,),
        )

    async def get_worldwide_situation_reports(
        self,
        event: WorldwideDisasterEvent,
        query: WorldwideDisasterQuery,
        *,
        now: datetime,
    ) -> ProviderBatch[SituationReport]:
        if not _eligible(event, query.disaster):
            return ProviderBatch()
        return await self._get_reports(event, now=now, countries=(), country_codes=())

    @abstractmethod
    async def _get_reports(
        self,
        event: DisasterEvent | WorldwideDisasterEvent,
        *,
        now: datetime,
        countries: tuple[str, ...],
        country_codes: tuple[str, ...],
    ) -> ProviderBatch[SituationReport]:
        """Acquire and reconcile selected storm products."""


def _eligible(
    event: DisasterEvent | WorldwideDisasterEvent, query_disaster: Disaster
) -> bool:
    return (
        query_disaster is Disaster.TROPICAL_CYCLONE
        and event.disaster is Disaster.TROPICAL_CYCLONE
        and event.source.source_id == "gdacs-tropical-cyclones"
    )


def storm_name_tokens(value: str) -> frozenset[str]:
    return frozenset(
        normalized_storm_name(token)
        for token in re.findall(r"[A-Za-z][A-Za-z_-]*", value)
        if normalized_storm_name(token)
    )


def normalized_storm_name(value: str) -> str:
    return "".join(character for character in value.upper() if character.isalnum())
