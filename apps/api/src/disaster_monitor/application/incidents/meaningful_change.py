"""Deterministic evidence-change tracking for incident recency."""

from collections import Counter
from dataclasses import replace
from datetime import datetime

from disaster_monitor.application.incidents.models import ActiveIncident
from disaster_monitor.domain.evidence_types import SourceReference


def mark_meaningful_changes(
    incidents: tuple[ActiveIncident, ...],
    previous: tuple[ActiveIncident, ...],
    *,
    observed_at: datetime,
) -> tuple[ActiveIncident, ...]:
    """Carry forward recency unless source-backed incident content changed."""
    previous_by_identity = {_identity(item): item for item in previous}
    marked: list[ActiveIncident] = []
    for incident in incidents:
        prior = previous_by_identity.get(_identity(incident))
        changed_at = observed_at
        if prior is not None and _evidence_signature(prior) == _evidence_signature(
            incident
        ):
            changed_at = prior.last_meaningful_change_at or prior.event_time
        marked.append(replace(incident, last_meaningful_change_at=changed_at))
    return tuple(marked)


def _identity(incident: ActiveIncident) -> tuple[str, str]:
    stable_id = incident.physical_event_id or (
        f"{incident.source.source_id}:{incident.event_id}"
    )
    return incident.disaster.value, stable_id.casefold()


def _attribution(source: SourceReference) -> tuple[str, ...]:
    # Re-fetch times and snapshot pointers alone do not change an incident.
    return (
        source.source_id,
        source.canonical_url,
        source.publisher,
        source.title,
        source.authority.value,
        source.publication_precision,
    )


def _evidence_signature(incident: ActiveIncident) -> tuple[object, ...]:
    geometry = incident.geometry
    return (
        incident.disaster.value,
        incident.event_time,
        incident.event_time_end,
        incident.event_time_precision,
        _attribution(incident.source),
        incident.location,
        incident.country,
        (
            None
            if geometry is None
            else (
                geometry.kind.value,
                geometry.coordinates,
                geometry.description,
                geometry.estimated,
                _attribution(geometry.source),
            )
        ),
        Counter(
            (item.kind.value, item.value, item.unit, _attribution(item.source))
            for item in incident.measurements
        ),
        frozenset(incident.provider_ids),
        frozenset(incident.lineage_ids),
        incident.activity_status.value,
        incident.verification_status.value,
        frozenset(_attribution(item) for item in incident.evidence_sources),
    )


__all__ = ["mark_meaningful_changes"]
