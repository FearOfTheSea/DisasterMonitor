import { markIncidentWatchTimelineRead } from './incidentWatches';
import type {
  IncidentWatch,
  IncidentWatchChange,
} from '@/features/operations/model/incidentWatch';
import {
  readOfflineSnapshot,
  writeOfflineSnapshot,
} from '@/shared/model/offlineSnapshot';

const FINDINGS_CACHE_KEY = 'disaster-monitor:pwa:watch-findings:v1';

type WatchFindingData = {
  watches: IncidentWatch[];
  changes: IncidentWatchChange[];
  timelineError?: string;
};

function isWatchFindingData(value: unknown): value is WatchFindingData {
  const data = value as Partial<WatchFindingData> | null;
  return (
    Array.isArray(data?.watches) &&
    data.watches.every((watch) => typeof watch?.watch_id === 'string' && watch.scope) &&
    Array.isArray(data.changes) &&
    data.changes.every(
      (change) =>
        typeof change?.change_id === 'string' &&
        typeof change.created_at === 'string' &&
        Array.isArray(change.source_ids),
    ) &&
    (data.timelineError === undefined || typeof data.timelineError === 'string')
  );
}

export function cachedWatchFindings() {
  return readOfflineSnapshot(FINDINGS_CACHE_KEY, isWatchFindingData);
}

export function cacheWatchFindings(data: WatchFindingData) {
  writeOfflineSnapshot(FINDINGS_CACHE_KEY, data);
}

export async function acknowledgeWatchChanges(watchId: string, changeIds: string[]) {
  const result = await markIncidentWatchTimelineRead(watchId, changeIds);
  if (
    result?.watch_id !== watchId ||
    !Number.isSafeInteger(result.unread_change_count) ||
    result.unread_change_count < 0 ||
    !Number.isSafeInteger(result.marked_read_count) ||
    result.marked_read_count < 0 ||
    result.marked_read_count > changeIds.length
  ) {
    throw new Error('Could not confirm the watch update. Refresh and try again.');
  }
  // Both the timeline and individual findings can acknowledge the same cached changes.
  const cached = cachedWatchFindings();
  if (cached?.value.watches.some((watch) => watch.watch_id === watchId)) {
    const ids = new Set(changeIds);
    writeOfflineSnapshot(
      FINDINGS_CACHE_KEY,
      {
        ...cached.value,
        watches: cached.value.watches.map((watch) =>
          watch.watch_id === watchId
            ? { ...watch, unread_change_count: result.unread_change_count }
            : watch,
        ),
        changes: cached.value.changes.filter(
          (change) => change.watch_id !== watchId || !ids.has(change.change_id),
        ),
      },
      cached.cachedAt,
    );
  }
  return result;
}
