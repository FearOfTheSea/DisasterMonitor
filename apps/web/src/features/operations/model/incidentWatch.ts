import { matchesApiSchema } from '@/shared/api/generated/assistant';
import { COVERAGE_LABELS } from '@/shared/model/hazards';
import type {
  ActiveIncident,
  DisasterType,
  IncidentCoverageState,
  IncidentSource,
} from '@/features/incidents/public';

export type IncidentWatchCoverageState = IncidentCoverageState | 'stale';

export const WATCH_COVERAGE_LABELS: Record<IncidentWatchCoverageState, string> = {
  ...COVERAGE_LABELS,
  stale: 'Stale evidence',
};

export function watchScopeLabel(watch: Pick<IncidentWatch, 'scope'>): string {
  if (watch.scope.kind === 'worldwide') return 'Worldwide';
  return (
    watch.scope.country_name?.trim() ||
    watch.scope.country_code?.trim() ||
    'Country unavailable'
  );
}

type IncidentWatchScope = {
  kind: 'country' | 'worldwide';
  country_code: string | null;
  country_name: string | null;
};

export type IncidentWatch = {
  watch_id: string;
  disaster: DisasterType;
  scope: IncidentWatchScope;
  enabled: boolean;
  refresh_interval_seconds: number;
  created_at: string;
  updated_at: string;
  next_refresh_at: string;
  last_checked_at: string | null;
  coverage_state: IncidentWatchCoverageState | null;
  unread_change_count: number;
};

export type IncidentWatchEvent = Omit<ActiveIncident, 'country'> & {
  physical_event_id: string;
  evidence_sources: IncidentSource[];
};

type IncidentWatchChangeKind =
  | 'new_event'
  | 'observation_gap'
  | 'measurements_changed'
  | 'geometry_changed'
  | 'evidence_set_changed'
  | 'coverage_changed';

export type IncidentWatchChange = {
  change_id: string;
  watch_id: string;
  kind: IncidentWatchChangeKind;
  summary: string;
  detail: string;
  created_at: string;
  read_at: string | null;
  source_ids: string[];
  observation_id: string;
  previous_observation_id: string | null;
  before_hash: string | null;
  after_hash: string | null;
  incident: IncidentWatchEvent | null;
};

export type IncidentWatchCreate = {
  disaster: DisasterType;
  scope: { kind: 'worldwide' } | { kind: 'country'; country: string };
  refresh_interval_seconds: number;
};

export type IncidentWatchReadResult = {
  watch_id: string;
  marked_read_count: number;
  unread_change_count: number;
};

export function isIncidentWatch(value: unknown): value is IncidentWatch {
  return (
    matchesApiSchema('IncidentWatchResponse', value) &&
    !!value.watch_id.trim() &&
    Number.isSafeInteger(value.unread_change_count) &&
    value.unread_change_count >= 0
  );
}

export function isIncidentWatchChange(value: unknown): value is IncidentWatchChange {
  if (
    !matchesApiSchema('IncidentWatchChangeResponse', value) ||
    !value.change_id.trim() ||
    !value.watch_id.trim() ||
    !Array.isArray(value.source_ids)
  )
    return false;
  const incident = value.incident;
  return (
    !incident ||
    (Array.isArray(incident.measurements) &&
      Array.isArray(incident.provider_ids) &&
      Array.isArray(incident.evidence_sources) &&
      (!incident.geometry || Array.isArray(incident.geometry.coordinates)))
  );
}
