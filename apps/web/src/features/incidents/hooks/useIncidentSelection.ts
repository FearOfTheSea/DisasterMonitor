'use client';

import { useCallback, useEffect, useMemo, useState } from 'react';

import { HttpResponseError } from '@/shared/api/http';
import { fetchActiveIncident } from '@/features/incidents/api/incidentsClient';
import {
  incidentEvidenceRevision,
  type IncidentMapRecord,
} from '@/features/incidents/model/activeIncidents';

const RESOLVED_LOCATIONS_LIMIT = 64;
const REPORTING_CHANGED =
  'Discovery reporting changed while the event was loading. Reopen the saved scan for the current details.';

type ResolvedLocation = { revision: string; incident: IncidentMapRecord };

export function matchesIncidentIdentifier(
  incident: IncidentMapRecord,
  identifier: string,
): boolean {
  return (
    incident.event_id === identifier ||
    // Old bookmarks retain a local extraction ID and a separate scan URL. Only
    // records from that loaded scan may translate it to an inspection reference.
    (identifier.startsWith('discovery:') &&
      incident.event_id.replace(
        /^discovery:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}:/i,
        '',
      ) === identifier) ||
    incident.physical_event_id === identifier ||
    incident.provider_ids.some(
      (alias) => !alias.startsWith('glide:') && alias === identifier,
    )
  );
}

export function useIncidentSelection(
  identifier: string | undefined,
  records: IncidentMapRecord[],
) {
  const [resolvedLocations, setResolvedLocations] = useState(
    () => new Map<string, ResolvedLocation>(),
  );
  const local = useMemo(() => {
    if (!identifier) return undefined;
    const matches = records.filter((item) =>
      matchesIncidentIdentifier(item, identifier),
    );
    return matches.length === 1 ? matches[0] : undefined;
  }, [identifier, records]);
  const [lookup, setLookup] = useState<{
    identifier: string;
    revision?: string;
    incident?: IncidentMapRecord;
    error?: string;
    ambiguous?: boolean;
  }>();
  // Resolving a provider alias to a visible row can bypass a retained identity split.
  // Only legacy scan bookmarks require a scoped identifier from the loaded scan.
  const lookupIdentifier =
    identifier?.startsWith('discovery:') && local?.event_id.startsWith('discovery:')
      ? local.event_id
      : identifier;
  // A refreshed summary must not reuse details from an older source capture.
  const detailRevision = useMemo(
    () =>
      local?.reporting_detail === 'on_selection'
        ? incidentEvidenceRevision(local)
        : undefined,
    [local],
  );
  useEffect(() => {
    if (!lookupIdentifier) return;
    const controller = new AbortController();
    fetchActiveIncident(lookupIdentifier, controller.signal)
      .then((incident) => {
        if (controller.signal.aborted) return;
        const revision = incidentEvidenceRevision(incident);
        if (detailRevision !== undefined && revision !== detailRevision) {
          throw new Error(REPORTING_CHANGED);
        }
        setLookup({ identifier: lookupIdentifier, revision: detailRevision, incident });
        if (incident.geometry) {
          setResolvedLocations((current) => {
            const locations = new Map(current);
            locations.delete(incident.event_id);
            locations.set(incident.event_id, { revision, incident });
            if (locations.size > RESOLVED_LOCATIONS_LIMIT) {
              const oldest = locations.keys().next();
              if (!oldest.done) locations.delete(oldest.value);
            }
            return locations;
          });
        }
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        if (error instanceof HttpResponseError && error.status === 409) {
          setLookup({
            identifier: lookupIdentifier,
            revision: detailRevision,
            error: error.message,
            ambiguous: true,
          });
          return;
        }
        setLookup((current) => ({
          identifier: lookupIdentifier,
          revision: detailRevision,
          incident:
            current?.identifier === lookupIdentifier &&
            current.revision === detailRevision
              ? current.incident
              : undefined,
          error:
            error instanceof Error ? error.message : 'Incident lookup is unavailable.',
        }));
      });
    return () => controller.abort();
  }, [lookupIdentifier, detailRevision]);
  const retained =
    lookup?.identifier === lookupIdentifier && lookup?.revision === detailRevision
      ? lookup
      : undefined;
  const withResolvedLocation = useCallback(
    (record: IncidentMapRecord) => {
      if (record.geometry) return record;
      const saved = resolvedLocations.get(record.event_id);
      if (!saved || saved.revision !== incidentEvidenceRevision(record)) return record;
      const resolved = saved.incident;
      return {
        ...record,
        geometry: resolved.geometry,
        ...(record.reporting_detail === 'on_selection'
          ? {}
          : {
              evidence_sources: resolved.evidence_sources,
              discovery_reports: resolved.discovery_reports,
              collection_notices: resolved.collection_notices,
            }),
      };
    },
    [resolvedLocations],
  );
  const incident = useMemo(
    () =>
      local?.reporting_detail === 'on_selection'
        ? retained?.incident
        : local
          ? withResolvedLocation(local)
          : retained?.incident,
    [local, retained?.incident, withResolvedLocation],
  );
  return {
    incident: retained?.ambiguous ? undefined : incident,
    withResolvedLocation,
    error: retained?.error,
    loading: Boolean(
      identifier && (!local || local.reporting_detail === 'on_selection') && !retained,
    ),
  };
}
