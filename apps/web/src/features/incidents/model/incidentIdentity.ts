import type { ActiveIncident } from './activeIncidents';

// Use the same source identity for page merging and disclosure state.
export function incidentIdentity(incident: ActiveIncident): string {
  return JSON.stringify([
    incident.disaster,
    incident.event_id,
    incident.physical_event_id,
    incident.source.source_id,
    incident.observation_kind,
  ]);
}
