import type {
  IncidentWatch,
  IncidentWatchChange,
  IncidentWatchCreate,
  IncidentWatchReadResult,
} from '@/features/operations/model/incidentWatch';
import { API_BASE_URL } from '@/shared/config/runtime';
import { fetchJson, jsonRequest, readJsonResponse } from '@/shared/api/http';

function watchPath(watchId: string, suffix = ''): string {
  return `/incident-watches/${encodeURIComponent(watchId)}${suffix}`;
}

export async function fetchIncidentWatches(
  signal?: AbortSignal,
): Promise<IncidentWatch[]> {
  return fetchJson<IncidentWatch[]>('/incident-watches', { signal });
}

export async function createIncidentWatch(
  request: IncidentWatchCreate,
): Promise<IncidentWatch> {
  return fetchJson<IncidentWatch>('/incident-watches', jsonRequest(request));
}

export async function setIncidentWatchEnabled(
  watchId: string,
  enabled: boolean,
): Promise<IncidentWatch> {
  return fetchJson<IncidentWatch>(
    watchPath(watchId, '/enabled'),
    jsonRequest({ enabled }),
  );
}

export async function deleteIncidentWatch(watchId: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}${watchPath(watchId)}`, {
    method: 'DELETE',
  });
  if (!response.ok) await readJsonResponse<never>(response);
}

export async function fetchIncidentWatchTimeline(
  watchId: string,
  signal?: AbortSignal,
): Promise<IncidentWatchChange[]> {
  return fetchJson<IncidentWatchChange[]>(watchPath(watchId, '/timeline'), { signal });
}

export async function markIncidentWatchTimelineRead(
  watchId: string,
  changeIds: string[],
): Promise<IncidentWatchReadResult> {
  return fetchJson<IncidentWatchReadResult>(
    watchPath(watchId, '/timeline/read'),
    jsonRequest({ change_ids: changeIds }),
  );
}
