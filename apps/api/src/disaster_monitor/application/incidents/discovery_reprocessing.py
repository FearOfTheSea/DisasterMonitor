"""Reassess retained source text without repeating news acquisition."""

from dataclasses import replace
from datetime import datetime
from hashlib import sha256

from disaster_monitor.domain.discovery import (
    DiscoveryRun,
    assess_article,
    group_reports,
    supplement_events,
)
from disaster_monitor.domain.event_mentions import (
    EventMention,
    MentionPlace,
    MentionTime,
)


def _place_key(
    mention: EventMention,
) -> tuple[str, MentionPlace | None, str | None, str, MentionTime | None]:
    return (
        mention.mention_id,
        mention.place,
        mention.country_context,
        mention.role,
        mention.time,
    )


def reprocess_retained_run(
    original: DiscoveryRun,
    *,
    scan_id: str,
    at: datetime,
    country_names: frozenset[str],
) -> DiscoveryRun:
    reports = tuple(
        assess_article(r.article, original.interval, country_names=country_names)
        for r in original.reports
    )
    events = supplement_events(group_reports(reports), original.supplemental)
    # Only reuse geography for unchanged source/place associations. New wording
    # cannot silently inherit a previous administrative boundary.
    geography = {
        _place_key(r.mention): e.geometry
        for e in original.events
        if e.geometry is not None and e.geometry.source in e.supplemental_sources
        for r in e.reports
        if r.mention and r.mention.place and r.mention.geometry == e.geometry
    }
    derived = []
    notice = (
        f"Reprocessed retained scan {original.scan_id}; no new news acquisition. "
        "Original acquisition limits remain."
    )
    for event in events:
        if event.geometry is None and geography:
            matches = {
                mapped
                for r in event.reports
                if r.mention and (mapped := geography.get(_place_key(r.mention)))
            }
            if len(matches) == 1:
                (geometry,) = matches
                event = replace(
                    event,
                    geometry=geometry,
                    supplemental_sources=(*event.supplemental_sources, geometry.source),
                    reports=tuple(
                        replace(r, mention=replace(r.mention, geometry=geometry))
                        if r.mention and _place_key(r.mention) in geography
                        else r
                        for r in event.reports
                    ),
                )
        derived.append(
            replace(
                event,
                # Source mention indexes can change after extraction updates. Scope
                # derived event IDs to this result so old selections remain immutable.
                event_id="discovery:"
                + sha256(f"{scan_id}|{event.event_id}".encode()).hexdigest()[:24],
                collection_notices=(*original.issues, notice),
            )
        )
    return replace(
        original,
        scan_id=scan_id,
        reports=reports,
        events=tuple(derived),
        reprocessed_from=original.scan_id,
        finished_at=at,
        issues=(*original.issues, notice),
    )
