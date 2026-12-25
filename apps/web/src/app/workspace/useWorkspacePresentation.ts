'use client';

import { useMemo } from 'react';
import {
  useIncidentSelection,
  matchesIncidentIdentifier,
} from '@/features/incidents/hooks/useIncidentSelection';

import type {
  ActiveIncidentsSnapshot,
  IncidentMapRecord,
  IncidentView,
} from '@/features/incidents/model/activeIncidents';
import { assistantMapAreaOfInterest } from '@/features/map/model/assistantMapFocus';
import {
  filterCorrelationsForDisplay,
  filterIncidentsForDisplay,
  type MapLayerState,
} from '@/features/map/model/mapLayerState';
import type { ConversationMessage } from '@/shared/types/assistant';

export function useWorkspacePresentation({
  messages,
  view = 'recent',
  snapshot,
  mapLayerState,
  watchFocusIncident,
  selectedIncidentId,
}: {
  messages: ConversationMessage[];
  view?: IncidentView;
  snapshot?: ActiveIncidentsSnapshot;
  mapLayerState: MapLayerState;
  watchFocusIncident?: IncidentMapRecord;
  selectedIncidentId?: string;
}) {
  const areaOfInterest = useMemo(
    () => assistantMapAreaOfInterest(messages),
    [messages],
  );
  const commonOperationalPicture = [...messages]
    .reverse()
    .find((message) => message.report?.commonOperationalPicture)
    ?.report?.commonOperationalPicture;
  const selectedEvent = [...messages].reverse().find((message) => message.report)
    ?.report?.selectedEvent;
  const evidenceStateVersion = [...messages]
    .reverse()
    .find((message) => message.report?.decisionSupport?.evidence_state_version)?.report
    ?.decisionSupport?.evidence_state_version;
  // Historical intervals, ongoing activity and reporting scans have their own inclusion rules.
  const displayTimeWindow =
    !snapshot?.publication_scan && (view === 'recent' || view === 'recently_updated')
      ? mapLayerState.timeWindow
      : undefined;
  const displayedIncidents = useMemo(() => {
    if (!snapshot) return [];
    if (!displayTimeWindow) return snapshot.incidents;
    return filterIncidentsForDisplay(
      snapshot.incidents,
      snapshot.retrieved_at,
      displayTimeWindow,
      view === 'recently_updated' ? 'recently_updated' : 'recent',
    );
  }, [snapshot, displayTimeWindow, view]);
  const displayedCorrelations = useMemo(
    () =>
      mapLayerState.visibility['compound-correlations']
        ? filterCorrelationsForDisplay(snapshot?.correlations ?? [], displayedIncidents)
        : [],
    [mapLayerState.visibility, snapshot, displayedIncidents],
  );
  const displayedSnapshot = useMemo(
    () =>
      snapshot
        ? {
            ...snapshot,
            incidents: displayedIncidents,
            correlations: displayedCorrelations,
          }
        : undefined,
    [snapshot, displayedIncidents, displayedCorrelations],
  );
  const listedMapIncidents = useMemo(
    () =>
      watchFocusIncident
        ? [
            watchFocusIncident,
            ...displayedIncidents.filter(
              (incident) => incident.event_id !== watchFocusIncident.event_id,
            ),
          ]
        : displayedIncidents,
    [watchFocusIncident, displayedIncidents],
  );
  const selectionRecords = useMemo(
    () =>
      watchFocusIncident
        ? [watchFocusIncident, ...(snapshot?.incidents ?? [])]
        : (snapshot?.incidents ?? []),
    [watchFocusIncident, snapshot],
  );
  const selection = useIncidentSelection(selectedIncidentId, selectionRecords);
  const selectedIncident = selection.incident;
  const mapIncidents = useMemo(
    () => listedMapIncidents.map(selection.withResolvedLocation),
    [listedMapIncidents, selection.withResolvedLocation],
  );
  const selectionOutsideView = Boolean(
    selectedIncident &&
    selectedIncidentId &&
    !mapIncidents.some((item) => matchesIncidentIdentifier(item, selectedIncidentId)),
  );

  return {
    areaOfInterest,
    commonOperationalPicture,
    selectedEvent,
    evidenceStateVersion,
    displayTimeWindow,
    displayedIncidents,
    displayedCorrelations,
    displayedSnapshot,
    mapIncidents,
    selectedIncident,
    selectionOutsideView,
    selectionError: selection.error,
    selectionLoading: selection.loading,
  };
}
