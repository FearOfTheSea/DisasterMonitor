import type {
  Disaster,
  DisasterIncidentCoverageResponse,
} from '@/shared/api/generated/assistant';

export const DISASTER_LABELS: Record<Disaster, string> = {
  earthquake: 'Earthquake',
  flood: 'Flood',
  wildfire: 'Wildfire',
  landslide: 'Landslide',
  drought: 'Drought',
  tropical_cyclone: 'Tropical cyclone',
  volcanic_eruption: 'Volcanic eruption',
};

export const HAZARD_OPTIONS = (Object.keys(DISASTER_LABELS) as Disaster[]).map(
  (value) => ({ value, label: DISASTER_LABELS[value] }),
);

export function disasterLabel(disaster: Disaster): string {
  return Object.hasOwn(DISASTER_LABELS, disaster)
    ? DISASTER_LABELS[disaster]
    : disaster;
}

export const COVERAGE_LABELS: Record<
  DisasterIncidentCoverageResponse['state'],
  string
> = {
  events_found: 'Events found',
  no_matching_records: 'No matching records',
  degraded: 'Degraded',
  unavailable: 'Unavailable',
};
