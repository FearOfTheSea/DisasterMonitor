import {
  type DisasterType,
  type IncidentMapRecord,
  type RenderableIncidentGeometry,
  isContextOnlyIncident,
  isRenderableGeometry,
} from '@/features/incidents/public';

export type { RenderableIncidentGeometry };

export type ActiveIncidentMapFeature = {
  incidentId: string;
  disaster: DisasterType;
  geometry: RenderableIncidentGeometry;
};

export function activeIncidentMapFeatures(
  incidents: readonly IncidentMapRecord[],
): ActiveIncidentMapFeature[] {
  return incidents.flatMap((incident) =>
    !isContextOnlyIncident(incident) && isRenderableGeometry(incident.geometry)
      ? [
          {
            incidentId: incident.event_id,
            disaster: incident.disaster,
            geometry: incident.geometry,
          },
        ]
      : [],
  );
}

export type ActiveIncidentMapPartition = {
  clusteredPoints: ActiveIncidentMapFeature[];
  sourceGeometries: ActiveIncidentMapFeature[];
};

export function partitionActiveIncidentMapFeatures(
  features: readonly ActiveIncidentMapFeature[],
): ActiveIncidentMapPartition {
  const clusteredPoints: ActiveIncidentMapFeature[] = [];
  const sourceGeometries: ActiveIncidentMapFeature[] = [];
  for (const feature of features) {
    if (feature.geometry.kind === 'point') clusteredPoints.push(feature);
    else sourceGeometries.push(feature);
  }
  return { clusteredPoints, sourceGeometries };
}
