"""Explainable association of physical mentions, with ambiguity retained."""

import hashlib
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime
from typing import Literal

from disaster_monitor.domain.discovery import AssessedReport, DiscoveryEvent
from disaster_monitor.domain.event_mentions import EventMention, same_reported_place
from disaster_monitor.domain.events import EventGeometryKind, geographic_distance_km
from disaster_monitor.domain.mention_extraction import extract_mentions
from disaster_monitor.domain.mention_occurrence import same_occurrence_detail


def _nearby_onset(a: EventMention, b: EventMention) -> bool:
    return bool(
        a.geometry
        and b.geometry
        and not a.geometry.estimated
        and not b.geometry.estimated
        and a.geometry.kind == b.geometry.kind == EventGeometryKind.POINT
        and a.time
        and b.time
        and a.time.start
        and b.time.start
        and a.time.precision == b.time.precision == "exact"
        and abs((a.time.start - b.time.start).total_seconds()) <= 60
        and geographic_distance_km(a.geometry.coordinates[0], b.geometry.coordinates[0])
        <= 5
    )


def _compatible(first: AssessedReport, other: AssessedReport) -> bool:
    a, b = first.mention, other.mention
    assert a and b
    if a.disaster != b.disaster or a.role != b.role:
        return False
    if (
        first.article.location
        and other.article.location
        and not same_reported_place(first.article.location, other.article.location)
    ):
        return False
    if (
        first.article.event_key
        and other.article.event_key
        and first.article.event_key != other.article.event_key
    ):
        return False
    if a.name and b.name and a.name.casefold() != b.name.casefold():
        return False
    if (
        a.distinguishing_evidence
        and b.distinguishing_evidence
        and a.distinguishing_evidence.casefold() != b.distinguishing_evidence.casefold()
    ):
        import re

        if not same_occurrence_detail(
            a.distinguishing_evidence, b.distinguishing_evidence
        ) and not re.search(
            r"\b(?:revised|corrected|revision)\b", a.text + " " + b.text, re.I
        ):
            return False
    if a.time and b.time and a.time.start and b.time.start:
        end_a, end_b = a.time.end or a.time.start, b.time.end or b.time.start
        if end_a < b.time.start or end_b < a.time.start:
            return _nearby_onset(a, b)
        # Adjacent day ranges are different event days.
        if (
            end_a == b.time.start or end_b == a.time.start
        ) and a.time.start != b.time.start:
            return False
    return True


def _identity_reason(first: AssessedReport, other: AssessedReport) -> str | None:
    a, b = first.mention, other.mention
    assert a and b
    if (
        first.article.source.canonical_url == other.article.source.canonical_url
        and (a.occurrence_anchor_id or b.occurrence_anchor_id)
        and (a.occurrence_anchor_id or a.mention_id)
        == (b.occurrence_anchor_id or b.mention_id)
    ):
        return (
            "Same article explicitly links these accounts to one physical "
            "occurrence; impact accounts retain their reported geographic scope."
        )
    # A broad sequence or origin shared by multiple mentions is not an event key.
    single = (
        (first.mention_count or len(first.mentions))
        == (other.mention_count or len(other.mentions))
        == 1
    )
    if (
        single
        and first.article.physical_event_key
        and first.article.physical_event_key == other.article.physical_event_key
    ):
        return "Same explicit source event identifier; compatible hazard/time."
    if single and first.article.origin and first.article.origin == other.article.origin:
        return (
            "Same explicit reporting origin; "
            "republication is not independent confirmation."
        )
    if not (a.time and b.time and a.time.start and b.time.start):
        return None
    # Approximate periods cannot by themselves distinguish nearby occurrences.
    if a.time.precision not in ("day", "exact") or b.time.precision not in (
        "day",
        "exact",
    ):
        return None
    if (
        a.name
        and b.name
        and a.name.casefold() == b.name.casefold()
        and a.time.start.year == b.time.start.year
    ):
        return "Same named hazard and compatible reported event period."
    if (
        a.place
        and b.place
        and a.place.precision == b.place.precision == "named_place"
        and same_reported_place(a.place.wording, b.place.wording)
    ):
        if (
            a.time.precision == b.time.precision == "exact"
            and abs((a.time.start - b.time.start).total_seconds()) > 3600
        ):
            return None
        return "Same specific named place, hazard and compatible reported event day."
    return None


def _group_reason(group: list[AssessedReport], report: AssessedReport) -> str | None:
    if not all(_compatible(member, report) for member in group):
        return None
    for member in group:
        if reason := _identity_reason(member, report):
            return reason
    # Proximity is not transitive. Every member must support a match
    # when points and clocks are the only evidence linking the reports.
    assert report.mention
    if all(
        member.mention and _nearby_onset(member.mention, report.mention)
        for member in group
    ):
        return "Compatible source points within 5 km and exact onset within one minute."
    return None


def _event_ids(
    groups: list[list[AssessedReport]], previous: tuple[DiscoveryEvent, ...]
) -> list[str]:
    # Reserve the natural IDs before reusing prior assignments. A split must
    # not give the first group visited the identity of a different group.
    identities = []
    owners: dict[str, int] = {}
    for index, group in enumerate(groups):
        first = group[0].mention
        assert first is not None
        identities.append(
            "discovery:" + hashlib.sha256(first.mention_id.encode()).hexdigest()[:24]
        )
        owners.update((r.mention.mention_id, index) for r in group if r.mention)
    reserved = set(identities)
    previous_ids = {event.event_id for event in previous}
    assigned = {i for i, identity in enumerate(identities) if identity in previous_ids}
    for event in previous:
        targets = {
            owners[r.mention.mention_id]
            for r in event.reports
            if r.mention and r.mention.mention_id in owners
        }
        if len(targets) != 1 or event.event_id in reserved:
            continue
        target = targets.pop()
        if target not in assigned:
            identities[target] = event.event_id
            reserved.add(event.event_id)
            assigned.add(target)
    return identities


def _mention_rank(
    report: AssessedReport, mention: EventMention
) -> tuple[bool, bool, bool, datetime, bool, bool]:
    # A newer capture can correct a point. On a tied capture prefer source
    # coordinates and timing together, without combining different editions.
    return (
        report.eligibility == "eligible",
        report.eligibility != "unknown_publication",
        report.article.source.publication_precision == "exact",
        report.article.source.retrieved_at,
        bool(mention.geometry and not mention.geometry.estimated),
        bool(mention.time and mention.time.start),
    )


def _select_mentions(reports: tuple[AssessedReport, ...]) -> Iterator[AssessedReport]:
    """Select one capture per text revision without using ambiguous points."""
    selected: dict[str, AssessedReport] = {}
    conflicting_points: set[str] = set()
    for report in reports:
        if report.eligibility in ("outside_interval", "unclassified"):
            continue
        mentions = report.mentions or extract_mentions(
            report.article.text,
            report.article.source,
            location=report.article.location,
            event_time=report.article.event_time,
            geometry=report.article.geometry,
        )
        count = len(
            {
                m.occurrence_anchor_id or m.mention_id
                for m in mentions
                if m.role in ("reported", "ongoing")
            }
        )
        for item in mentions:
            # Publication precision is not part of a text revision's ID.
            prior = selected.get(item.mention_id)
            if prior and prior.mention:
                rank = _mention_rank(report, item)
                previous_rank = _mention_rank(prior, prior.mention)
                if rank == previous_rank:
                    left, right = item.geometry, prior.mention.geometry
                    if (
                        left
                        and right
                        and left.kind == right.kind == EventGeometryKind.POINT
                        and left.coordinates != right.coordinates
                    ):
                        conflicting_points.add(item.mention_id)
                if rank <= previous_rank:
                    continue
                conflicting_points.discard(item.mention_id)
            selected[item.mention_id] = replace(
                report,
                disaster=item.disaster,
                mention=item,
                mentions=(),
                mention_count=count,
            )
    for key, projected in selected.items():
        if key in conflicting_points:
            mention = projected.mention
            assert mention
            projected = replace(
                projected,
                mention=replace(
                    mention,
                    geometry=None,
                    notices=(
                        *mention.notices,
                        "Conflicting source points omitted for this capture.",
                    ),
                ),
            )
        yield projected


def associate_mentions(
    reports: tuple[AssessedReport, ...], previous: tuple[DiscoveryEvent, ...]
) -> tuple[DiscoveryEvent, ...]:
    groups: list[list[AssessedReport]] = []
    reasons: list[list[str]] = []
    deferred: list[AssessedReport] = []
    for projected in _select_mentions(reports):
        if projected.eligibility == "unknown_publication":
            deferred.append(projected)
        else:
            _place_report(projected, groups, reasons)
    for report in deferred:
        matches = [
            i
            for i, group in enumerate(groups)
            if any(r.eligibility == "eligible" for r in group)
            and _group_reason(group, report)
        ]
        if len(matches) == 1:
            groups[matches[0]].append(report)
            reasons[matches[0]].append(
                "Undated account supplements an eligible event; "
                "does not establish window eligibility."
            )
    result = []
    for group, why, event_id in zip(
        groups, reasons, _event_ids(groups, previous), strict=True
    ):
        first = group[0]
        mention = first.mention
        assert mention is not None
        anchors = {
            r.mention.occurrence_anchor_id
            for r in group
            if r.mention and r.mention.occurrence_anchor_id
        }
        identity_anchor = next(
            (r.mention for r in group if r.mention and r.mention.mention_id in anchors),
            None,
        )
        located = next(
            (r.mention for r in group if r.mention and r.mention.geometry), mention
        )
        if identity_anchor is not None:
            located = identity_anchor
        timed = next(
            (
                r.mention
                for r in group
                if r.mention and r.mention.time and r.mention.time.start
            ),
            mention,
        )
        known = (
            len(group) > 1
            or (first.mention_count == 1 and first.article.physical_event_key)
            or (
                located.place
                and located.place.precision == "named_place"
                and timed.time
                and timed.time.start
            )
        )
        ambiguous = any(reason.startswith("Ambiguous association") for reason in why)
        status: Literal["candidate", "associated"] = (
            "associated"
            if known
            and not ambiguous
            and any(r.eligibility == "eligible" for r in group)
            and mention.role in ("reported", "ongoing")
            else "candidate"
        )
        result.append(
            DiscoveryEvent(
                event_id=event_id,
                disaster=mention.disaster,
                location=next(
                    (
                        r.mention.place.wording
                        for r in group
                        if r.mention
                        and r.mention.occurrence_anchor_id
                        and r.mention.place
                        and r.mention.place.precision == "country_context"
                    ),
                    located.place.wording
                    if located.place
                    else first.article.source.title,
                ),
                event_time=timed.time.start if timed.time else None,
                geometry=located.geometry,
                reports=tuple(group),
                independent_origins=len(
                    {r.article.origin for r in group if r.article.origin}
                ),
                identity_status=status,
                association_reasons=tuple(dict.fromkeys(why))
                or (
                    "No unique cross-report association established; "
                    "retained source mention.",
                ),
            )
        )
    return tuple(result)


def _place_report(
    report: AssessedReport, groups: list[list[AssessedReport]], reasons: list[list[str]]
) -> None:
    matches = []
    for index, group in enumerate(groups):
        if why := _group_reason(group, report):
            matches.append((index, why))
    if len(matches) == 1:
        index, why = matches[0]
        groups[index].append(report)
        reasons[index].append(why)
    else:
        groups.append([report])
        reasons.append(
            [
                "Ambiguous association to multiple existing events; "
                "candidate retained separately."
            ]
            if matches
            else []
        )
