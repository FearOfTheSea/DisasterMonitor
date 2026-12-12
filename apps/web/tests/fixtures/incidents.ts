import type { IncidentCountry } from '@/features/incidents/model/activeIncidents';
import type { ActiveIncidentResponse } from '@/shared/api/generated/assistant';

export const TEST_INCIDENT_COUNTRY: IncidentCountry = {
  code: 'JPN',
  name: 'Japan',
  association_basis: 'coordinate_polygon',
  distance_km: null,
};

export const SPARSE_INCIDENT_RESPONSE = {
  event_id: 'fixture-sparse-flood',
  disaster: 'flood',
  location: 'Riverton',
  event_time: null,
  provider_tier: 'primary',
  source_authority: 'scientific_authority',
  source: {
    source_id: 'fixture',
    title: 'Flood observation',
    publisher: 'Fixture agency',
    canonical_url: 'https://example.test/flood',
    retrieved_at: '2026-08-20T06:00:00Z',
  },
} satisfies ActiveIncidentResponse;
