import type {
  ActiveIncidentCountryResponse,
  ActiveIncidentResponse,
  ActiveIncidentsSnapshotResponse,
  CompoundHazardCorrelationResponse,
  Disaster,
  DisasterIncidentCoverageResponse,
  DiscoveryScanResponse,
  EventGeometryResponse,
  EventMeasurementResponse,
  IncidentView as IncidentViewResponse,
  SourceAuthority,
  SourceResponse,
} from '@/shared/api/generated/assistant';

export type DisasterType = Disaster;
export type IncidentCoverageState = DisasterIncidentCoverageResponse['state'];
export type IncidentView = IncidentViewResponse;
export type IncidentSourceAuthority = SourceAuthority;

export type IncidentSource = SourceResponse & {
  published_at: string | null;
  updated_at: string | null;
  snapshot_id: string | null;
};

export type IncidentGeometry = EventGeometryResponse & {
  coordinates: NonNullable<EventGeometryResponse['coordinates']>;
  description: string | null;
  estimated: boolean;
};

export type RenderableIncidentGeometry = IncidentGeometry & {
  kind: 'point' | 'area' | 'track';
};

export function isRenderableGeometry(
  geometry: IncidentGeometry | null | undefined,
): geometry is RenderableIncidentGeometry {
  if (!geometry || geometry.kind === 'descriptive') return false;
  if (geometry.kind === 'point') return geometry.coordinates.length === 1;
  if (geometry.kind === 'track') return geometry.coordinates.length >= 2;
  return geometry.coordinates.length >= 3;
}

type IncidentMeasurement = EventMeasurementResponse & { unit: string | null };

export type IncidentCountry = ActiveIncidentCountryResponse & {
  distance_km: number | null;
};

type IncidentDisplayFields = {
  country: IncidentCountry | null;
  geometry: IncidentGeometry | null;
  measurements: IncidentMeasurement[];
  provider_ids: string[];
  source: IncidentSource;
  evidence_sources?: IncidentSource[];
};

export type ActiveIncident = Omit<ActiveIncidentResponse, keyof IncidentDisplayFields> &
  IncidentDisplayFields;

export type IncidentMapRecord = Omit<ActiveIncident, 'country'> & {
  country?: IncidentCountry | null;
};

/** Reporting clocks for standalone news leads. Never use these to target event evidence. */
export function newsLeadTime(incident: IncidentMapRecord) {
  if (
    incident.event_time ||
    incident.verification_status !== 'provisional_news_detected' ||
    incident.discovery_reports?.length
  )
    return;
  if (incident.source.published_at)
    return { kind: 'published' as const, value: incident.source.published_at };
  const observed = incident.detection?.first_observed_at;
  if (observed) return { kind: 'observed' as const, value: observed };
}

function sourceRevision(source: SourceResponse) {
  return [
    source.source_id,
    source.canonical_url,
    source.snapshot_id,
    source.published_at,
    source.updated_at,
    source.publication_precision,
  ];
}

export function incidentEvidenceRevision(incident: IncidentMapRecord): string {
  return JSON.stringify([
    incident.event_id,
    incident.disaster,
    incident.location,
    incident.event_time,
    incident.event_time_basis,
    incident.event_time_end,
    incident.event_time_precision,
    sourceRevision(incident.source),
    (incident.discovery_reports ?? []).map((report) => [
      report.capture_id ?? [
        ...sourceRevision(report.source),
        report.source.retrieved_at,
      ],
      report.mention_id,
    ]),
  ]);
}

export function isContextOnlyIncident(
  incident: Pick<IncidentMapRecord, 'discovery_reports'>,
): boolean {
  const reports = incident.discovery_reports ?? [];
  return (
    reports.length > 0 &&
    reports.every(
      (report) => !['reported', 'ongoing'].includes(report.mention_role ?? 'reported'),
    )
  );
}

export function displayActiveIncidentCountry(incident: IncidentMapRecord): string {
  return incident.country?.name ?? incident.location;
}

export function countryAssociationLabel(incident: IncidentMapRecord): string {
  if (!incident.country) return 'Country association unavailable';
  switch (incident.country.association_basis) {
    case 'coordinate_polygon':
      return 'Coordinate within mapped country or territory';
    case 'source_mention':
      return 'Country or territory named by source';
    case 'named_region':
      return 'Verified named-region association';
    case 'nearby_boundary':
      return incident.country.distance_km === null
        ? 'Near a mapped country or territory boundary'
        : `${incident.country.distance_km.toFixed(1)} km from mapped boundary`;
  }
}

export function displayActiveIncidentContext(
  incident: IncidentMapRecord,
): string | null {
  const country = displayActiveIncidentCountry(incident);
  if (incident.location === country) return null;
  if (
    incident.source.source_id === 'cems-gfm-floods' &&
    incident.location.startsWith('CEMS GFM acquisition ')
  ) {
    return countryAssociationLabel(incident);
  }
  return incident.location;
}

export type CompoundHazardCorrelation = CompoundHazardCorrelationResponse & {
  source_ids: string[];
};

export type DisasterIncidentCoverage = DisasterIncidentCoverageResponse & {
  providers: string[];
};

type SnapshotDisplayFields = {
  incidents: ActiveIncident[];
  coverage: DisasterIncidentCoverage[];
  warnings: string[];
  observations?: ActiveIncident[];
  correlations?: CompoundHazardCorrelation[];
  publication_scan?: boolean;
  scan_status?: DiscoveryScanResponse['status'];
  availability?: 'live' | 'offline-cache';
  cached_at?: string;
};

export type ActiveIncidentsSnapshot = Omit<
  ActiveIncidentsSnapshotResponse,
  keyof SnapshotDisplayFields
> &
  SnapshotDisplayFields;
