import {
  isIncidentWatch,
  isIncidentWatchChange,
  type IncidentWatch,
  type IncidentWatchChange,
  type IncidentWatchCreate,
  type IncidentWatchReadResult,
} from '@/features/operations/model/incidentWatch';
import { API_BASE_URL } from '@/shared/config/runtime';
import { fetchJson, jsonRequest, readJsonResponse } from '@/shared/api/http';

function watchPath(watchId: string, suffix = ''): string {
  return `/incident-watches/${encodeURIComponent(watchId)}${suffix}`;
}

export async function fetchIncidentWatches(
  signal?: AbortSignal,
): Promise<IncidentWatch[]> {
  const data = await fetchJson<unknown>('/incident-watches', { signal });
  if (!Array.isArray(data) || !data.every(isIncidentWatch))
    throw new Error('Invalid watch list. Refresh to try again.');
  return data;
}

export async function createIncidentWatch(
  request: IncidentWatchCreate,
): Promise<IncidentWatch> {
  const data = await fetchJson<unknown>('/incident-watches', jsonRequest(request));
  if (!isIncidentWatch(data))
    throw new Error('Could not confirm watch creation. Refresh before trying again.');
  return data;
}

export async function setIncidentWatchEnabled(
  watchId: string,
  enabled: boolean,
): Promise<IncidentWatch> {
  const data = await fetchJson<unknown>(
    watchPath(watchId, '/enabled'),
    jsonRequest({ enabled }),
  );
  if (!isIncidentWatch(data) || data.watch_id !== watchId || data.enabled !== enabled)
    throw new Error('Could not confirm the watch update. Refresh and try again.');
  return data;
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
  { unreadOnly = false, limit }: { unreadOnly?: boolean; limit?: number } = {},
): Promise<IncidentWatchChange[]> {
  const path = watchPath(watchId, '/timeline');
  const params = new URLSearchParams();
  if (unreadOnly) params.set('unread_only', 'true');
  if (limit !== undefined) params.set('limit', String(limit));
  const data = await fetchJson<unknown>(
    params.size ? path + '?' + params.toString() : path,
    { signal },
  );
  if (
    !Array.isArray(data) ||
    !data.every(isIncidentWatchChange) ||
    data.some((change) => change.watch_id !== watchId)
  )
    throw new Error('Invalid watch timeline. Reload the timeline to try again.');
  return data;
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
