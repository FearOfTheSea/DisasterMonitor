import type { IncidentWatch } from '@/features/operations/model/incidentWatch';

export const japanWatch: IncidentWatch = {
  watch_id: 'incident-watch:1',
  enabled: true,
  disaster: 'earthquake',
  scope: { kind: 'country', country_code: 'JPN', country_name: 'Japan' },
  refresh_interval_seconds: 900,
  created_at: '2026-08-31T08:00:00Z',
  updated_at: '2026-08-31T08:00:00Z',
  next_refresh_at: '2026-08-31T08:15:00Z',
  last_checked_at: null,
  coverage_state: null,
  unread_change_count: 0,
};
