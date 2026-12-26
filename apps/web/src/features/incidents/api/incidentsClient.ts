import { matchesDiscoveryReference } from '@/features/incidents/model/discoveryReference';
import { readApiResponse } from '@/shared/api/readApiResponse';
import type {
  ActiveIncident,
  ActiveIncidentsSnapshot,
  DisasterType,
  IncidentView,
} from '@/features/incidents/model/activeIncidents';
import { API_BASE_URL } from '@/shared/config/runtime';
import { toActiveIncident, toActiveIncidentsSnapshot } from './incidentResponse';

type ActiveIncidentsRequest = {
  timeWindowDays?: number;
  limitPerDisaster?: number;
  view?: IncidentView;
  hazard?: DisasterType;
  country?: string;
  search?: string;
  pageSize?: number;
  cursor?: string;
  occurrenceStart?: string;
  occurrenceEnd?: string;
  signal?: AbortSignal;
  refresh?: boolean;
};

export async function fetchActiveIncidents({
  timeWindowDays = 7,
  limitPerDisaster = 10,
  view,
  hazard,
  country,
  search,
  pageSize,
  cursor,
  occurrenceStart,
  occurrenceEnd,
  signal,
  refresh,
}: ActiveIncidentsRequest = {}): Promise<ActiveIncidentsSnapshot> {
  const parameters = new URLSearchParams({
    time_window_days: String(timeWindowDays),
    limit_per_disaster: String(limitPerDisaster),
  });
  if (view) parameters.set('view', view);
  if (hazard) parameters.set('hazard', hazard);
  if (country?.trim()) parameters.set('country', country.trim().toUpperCase());
  if (search?.trim()) parameters.set('search', search.trim());
  if (pageSize !== undefined) parameters.set('page_size', String(pageSize));
  if (cursor) parameters.set('cursor', cursor);
  if (occurrenceStart) parameters.set('occurrence_start', occurrenceStart);
  if (occurrenceEnd) parameters.set('occurrence_end', occurrenceEnd);
  if (refresh) parameters.set('refresh', 'true');
  const response = await fetch(`${API_BASE_URL}/incidents?${parameters}`, { signal });
  const body = await readApiResponse(
    response,
    'ActiveIncidentsSnapshotResponse',
    'Active Incidents returned an invalid response.',
    `Active Incidents request failed with status ${response.status}.`,
  );
  return toActiveIncidentsSnapshot(body);
}

export async function fetchActiveIncident(
  identifier: string,
  signal?: AbortSignal,
): Promise<ActiveIncident> {
  const response = await fetch(
    `${API_BASE_URL}/incidents/${encodeURIComponent(identifier)}`,
    { signal },
  );
  const body = await readApiResponse(
    response,
    'ActiveIncidentResponse',
    'Incident lookup returned an invalid response.',
  );
  if (
    (identifier.startsWith('discovery:') || body.event_id.startsWith('discovery:')) &&
    !matchesDiscoveryReference(identifier, body.event_id)
  )
    throw new Error('Incident lookup returned evidence for a different event.');
  if (body.reporting_detail === 'on_selection')
    throw new Error('The selected incident’s source details are not available yet.');
  return toActiveIncident(body);
}
