"""Preserve unique provider aliases without changing physical reconciliation."""

import asyncio
import json
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta

from disaster_monitor.application.incidents.meaningful_change import (
    mark_meaningful_changes,
)
from disaster_monitor.application.incidents.models import (
    ActiveIncident,
    ActiveIncidentsSnapshot,
)
from disaster_monitor.application.incidents.projection_codec import (
    projection_to_snapshot,
    snapshot_to_projection,
)
from disaster_monitor.application.ports.incident_identity_store import (
    IncidentIdentityStore,
)
from disaster_monitor.application.ports.incident_projection import (
    IncidentProjectionRecord,
)
from disaster_monitor.domain.disaster_types import EventTimePrecision
from disaster_monitor.domain.event_identifiers import (
    EventIdentifierRole,
    event_identifier_role,
)


def _aliases(incident: ActiveIncident) -> set[str]:
    if incident.is_news_candidate:
        return set()
    return {
        value
        for value in (
            incident.event_id,
            incident.physical_event_id,
            *incident.provider_ids,
        )
        if value and event_identifier_role(value) is EventIdentifierRole.PHYSICAL_EVENT
    }


def _compatible_alias(previous: ActiveIncident, current: ActiveIncident) -> bool:
    if previous.disaster is not current.disaster:
        return False
    # A recurring provider alias cannot connect two disjoint calendar ranges.
    # Their ends are exclusive, even when the next occurrence starts that day.
    if (
        previous.event_time_precision is EventTimePrecision.RANGE
        and current.event_time_precision is EventTimePrecision.RANGE
        and previous.event_time_end is not None
        and current.event_time_end is not None
    ):
        return (
            previous.event_time < current.event_time_end
            and current.event_time < previous.event_time_end
        )
    return True


class IncidentIdentityAssignments:
    def __init__(self, store: IncidentIdentityStore, *, maximum_records: int = 2000):
        self._store, self._maximum_records = store, maximum_records
        self._incidents: dict[str, ActiveIncident] = {}
        self._aliases: dict[str, set[str]] = {}
        self._seen: dict[str, datetime] = {}
        self._lock = asyncio.Lock()
        raw = store.read()
        if raw is not None:
            document = json.loads(raw)
            if document.get("version") != 1:
                raise ValueError("Unsupported incident identity store version.")
            when = datetime.fromisoformat(document["retrieved_at"])
            projection = IncidentProjectionRecord(
                "identities", "identities", when, when, document["projection"]
            )
            snapshot = projection_to_snapshot(projection)
            self._incidents = {
                item.physical_event_id or item.event_id: item
                for item in snapshot.incidents
                if not item.is_news_candidate
            }
            self._aliases = {
                key: set(values) for key, values in document["aliases"].items()
            }
            self._seen = {
                key: datetime.fromisoformat(value)
                for key, value in document["seen"].items()
                if key in self._incidents
            }
            if len(self._incidents) > maximum_records:
                raise ValueError("Incident identity store exceeds its record bound.")

    async def stabilize(
        self,
        snapshot: ActiveIncidentsSnapshot,
        *,
        previous_incidents: tuple[ActiveIncident, ...] | None = None,
    ) -> ActiveIncidentsSnapshot:
        async with self._lock:
            now = snapshot.retrieved_at
            # Drop expired links before assigning IDs. Seeing the same physical
            # key again must not renew provider aliases from a former cluster.
            seen = {
                key: when
                for key, when in self._seen.items()
                if now - when <= timedelta(days=30)
            }
            proposed = []
            for incident in snapshot.incidents:
                known = {
                    identity
                    for alias in _aliases(incident)
                    for identity in self._aliases.get(alias, ())
                    if identity in seen
                    and _compatible_alias(self._incidents[identity], incident)
                }
                proposed.append(next(iter(known)) if len(known) == 1 else None)
            counts = Counter(value for value in proposed if value)
            # Readers must see only the last successfully persisted assignment.
            incidents = self._incidents.copy()
            live_ids = set(seen)
            aliases = {
                key: live
                for key, values in self._aliases.items()
                if (live := values & live_ids)
            }
            current_aliases: dict[str, set[str]] = {}
            rows = tuple(
                replace(incident, physical_event_id=identity)
                if identity and counts[identity] == 1
                else incident
                for incident, identity in zip(snapshot.incidents, proposed, strict=True)
            )
            if previous_incidents is not None:
                rows = mark_meaningful_changes(
                    rows, previous_incidents, observed_at=now
                )
            for incident in rows:
                if incident.is_news_candidate:
                    continue
                stable = incident.physical_event_id or incident.event_id
                incidents[stable] = incident
                seen[stable] = now
                for alias in _aliases(incident):
                    current_aliases.setdefault(alias, set()).add(stable)
            for alias, keys in current_aliases.items():
                aliases[alias] = aliases.get(alias, set()) | keys
            # A formerly merged cluster can split. Its old link must disclose ambiguity.
            for previous, count in counts.items():
                if count <= 1:
                    continue
                replacements = {
                    row.physical_event_id or row.event_id
                    for row, proposed_id in zip(rows, proposed, strict=True)
                    if proposed_id == previous
                }
                for alias, identities in tuple(aliases.items()):
                    if previous in identities:
                        aliases[alias] = current_aliases.get(
                            alias, (identities - {previous}) | replacements
                        )
                aliases[previous] = replacements
                if previous not in replacements:
                    incidents.pop(previous, None)
                    seen.pop(previous, None)
            sorted_keys = sorted(seen, key=lambda key: (seen[key], key), reverse=True)
            retained = set(sorted_keys[: self._maximum_records])
            incidents = {
                key: value for key, value in incidents.items() if key in retained
            }
            seen = {key: value for key, value in seen.items() if key in retained}
            aliases = {
                key: values & retained
                for key, values in aliases.items()
                if values & retained
            }
            # Aliases are additionally bounded; physical IDs and newest records win.
            capacity = self._maximum_records * 16
            if len(aliases) > capacity:
                event_ids = {item.event_id for item in incidents.values()}
                ordered = sorted(
                    aliases,
                    key=lambda key: (
                        key in retained,
                        key in event_ids,
                        key in current_aliases,
                        max(seen[value] for value in aliases[key]),
                        key,
                    ),
                    reverse=True,
                )
                aliases = {key: aliases[key] for key in ordered[:capacity]}
            archive = replace(
                snapshot,
                incidents=tuple(incidents.values()),
                observations=(),
                coverage=(),
                warnings=(),
                correlations=(),
                snapshot_version="identities",
            )
            projection = snapshot_to_projection(archive, created_at=now)
            content = json.dumps(
                {
                    "version": 1,
                    "retrieved_at": now.isoformat(),
                    "projection": projection.payload_json,
                    "aliases": {key: sorted(values) for key, values in aliases.items()},
                    "seen": {key: value.isoformat() for key, value in seen.items()},
                },
                separators=(",", ":"),
            )
            # File writes can outlive cancellation. Keep the lock until the
            # outcome is known, then publish the same state a restart would see.
            write = asyncio.create_task(self._store.write(content))
            cancelled = None
            while not write.done():
                try:
                    await asyncio.wait((write,))
                except asyncio.CancelledError as error:
                    cancelled = error
            write.result()
            self._incidents, self._seen, self._aliases = incidents, seen, aliases
            if cancelled is not None:
                raise cancelled
            return replace(snapshot, incidents=rows)

    def lookup(self, identifier: str, *, now: datetime) -> ActiveIncident | None:
        matches = [
            self._incidents[identity]
            for identity in self._aliases.get(identifier, ())
            if identity in self._incidents
            and now - self._seen[identity] <= timedelta(days=30)
        ]
        if len(matches) > 1:
            raise ValueError(
                "The retained incident identifier is ambiguous. Select a "
                "current physical event."
            )
        return matches[0] if matches else None
