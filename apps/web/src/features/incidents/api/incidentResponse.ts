import type {
  ActiveIncident,
  ActiveIncidentsSnapshot,
  IncidentSource,
} from '@/features/incidents/model/activeIncidents';
import type {
  ActiveIncidentResponse,
  ActiveIncidentsSnapshotResponse,
  SourceResponse,
} from '@/shared/api/generated/assistant';

export function toActiveIncidentsSnapshot(
  snapshot: ActiveIncidentsSnapshotResponse,
): ActiveIncidentsSnapshot {
  const { observations, correlations, incidents, coverage, warnings, ...metadata } =
    snapshot;
  return {
    ...metadata,
    incidents: (incidents ?? []).map(toActiveIncident),
    coverage: (coverage ?? []).map((item) => ({
      ...item,
      providers: item.providers ?? [],
    })),
    warnings: warnings ?? [],
    correlations: (correlations ?? []).map((correlation) => ({
      ...correlation,
      source_ids: correlation.source_ids ?? [],
    })),
    ...(observations && { observations: observations.map(toActiveIncident) }),
  };
}

export function toActiveIncident(incident: ActiveIncidentResponse): ActiveIncident {
  const {
    country,
    geometry,
    measurements,
    provider_ids,
    source,
    evidence_sources,
    ...metadata
  } = incident;
  return {
    ...metadata,
    country: country ? { ...country, distance_km: country.distance_km ?? null } : null,
    geometry: geometry
      ? {
          ...geometry,
          coordinates: geometry.coordinates ?? [],
          description: geometry.description ?? null,
          estimated: geometry.estimated ?? false,
        }
      : null,
    measurements: (measurements ?? []).map((measurement) => ({
      ...measurement,
      unit: measurement.unit ?? null,
    })),
    provider_ids: provider_ids ?? [],
    source: toIncidentSource(source),
    ...(evidence_sources && {
      evidence_sources: evidence_sources.map(toIncidentSource),
    }),
  };
}

function toIncidentSource(source: SourceResponse): IncidentSource {
  return {
    ...source,
    published_at: source.published_at ?? null,
    updated_at: source.updated_at ?? null,
    snapshot_id: source.snapshot_id ?? null,
  };
}
