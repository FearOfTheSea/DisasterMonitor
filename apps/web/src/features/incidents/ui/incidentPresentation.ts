import type { SourceResponse } from '@/shared/api/generated/assistant';
import { disasterLabel } from '@/shared/model/hazards';
import { formatCalendarPeriod } from '@/shared/model/calendarPeriod';
import type {
  ActiveIncident,
  IncidentView,
  IncidentMapRecord,
  IncidentSourceAuthority,
} from '@/features/incidents/model/activeIncidents';

export { disasterLabel };
export { HAZARD_OPTIONS } from '@/shared/model/hazards';

export const VIEW_LABELS: Record<IncidentView, string> = {
  recent: 'Recent onset',
  ongoing: 'Ongoing',
  recently_updated: 'Recently updated',
  historical: 'Historical window',
};

export function publicationDay(source: SourceResponse): string | undefined {
  return source.publication_precision === 'day' && source.published_at
    ? source.published_at.slice(0, 10) + ' (date only)'
    : undefined;
}

export function sourceTimestamp(incident: ActiveIncident): {
  label: string;
  value: string;
  dateOnly?: string;
} {
  if (incident.source.updated_at) {
    return { label: 'Source updated', value: incident.source.updated_at };
  }
  if (incident.source.published_at) {
    return {
      label: 'Source published',
      value: incident.source.published_at,
      dateOnly: publicationDay(incident.source),
    };
  }
  return { label: 'Source retrieved', value: incident.source.retrieved_at };
}

export const AUTHORITY_LABELS: Record<IncidentSourceAuthority, string> = {
  national_authority: 'National authority',
  scientific_authority: 'Scientific authority',
  humanitarian_aggregator: 'Humanitarian aggregator',
  secondary: 'Secondary authority',
};

export function incidentDateOnly(incident: IncidentMapRecord): string | undefined {
  const value = incident.event_time ?? incident.source.published_at;
  const precision = incident.event_time
    ? incident.event_time_precision
    : incident.source.publication_precision;
  if (value && precision === 'range')
    return formatCalendarPeriod(value, incident.event_time_end);
  return value && precision === 'day' ? `${value.slice(0, 10)} (date only)` : undefined;
}

export function relatedInvestigation(
  incident: Pick<IncidentMapRecord, 'disaster' | 'country'>,
): { label: string; question: string } {
  const hazard = `${disasterLabel(incident.disaster).toLowerCase()}s`;
  const scope = incident.country
    ? `${hazard} in ${incident.country.name}`
    : `worldwide ${hazard}`;
  return {
    label: `Ask about ${scope}`,
    question: incident.country
      ? `What are the latest ${scope}?`
      : `What are the latest ${hazard} worldwide?`,
  };
}

export function activityStatusLabel(status: ActiveIncident['activity_status']): string {
  switch (status) {
    case 'ongoing':
      return 'Ongoing';
    case 'ended':
      return 'Ended';
    default:
      return 'Activity unknown';
  }
}

export function severityLabel(incident: ActiveIncident): string {
  const severity = incident.measurements.find(
    (measurement) => measurement.kind === 'severity',
  );
  if (!severity) return 'Not reported';
  return severity.unit ? `${severity.value} ${severity.unit}` : String(severity.value);
}
