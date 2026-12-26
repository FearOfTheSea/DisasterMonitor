import {
  newsLeadTime,
  type ActiveIncident,
  type CompoundHazardCorrelation,
} from '@/features/incidents/public';
import {
  MAP_LAYER_REGISTRY,
  type MapLayerId,
} from '@/features/map/model/mapLayerRegistry';

export { MAP_TIME_WINDOWS, type MapTimeWindow } from '@/shared/model/displayTimeWindow';
import type { MapTimeWindow } from '@/shared/model/displayTimeWindow';
export const MAP_LAYER_PRESETS = [
  'minimal',
  'incidents',
  'evidence',
  'forecasts',
  'warnings',
  'satellite',
  'all',
] as const;
export type MapLayerPreset = (typeof MAP_LAYER_PRESETS)[number];

export type MapLayerVisibility = Record<MapLayerId, boolean>;

export type MapLayerState = {
  visibility: MapLayerVisibility;
  timeWindow: MapTimeWindow;
  activePreset?: MapLayerPreset;
};

const PRESET_LAYERS: Record<MapLayerPreset, readonly MapLayerId[]> = {
  minimal: ['active-incidents'],
  incidents: ['active-incidents', 'compound-correlations'],
  evidence: ['active-incidents', 'cop-evidence'],
  forecasts: ['active-incidents', 'cyclone-supplemental'],
  warnings: ['active-incidents', 'authoritative-weather-alerts'],
  satellite: ['active-incidents', 'satellite-imagery'],
  all: MAP_LAYER_REGISTRY.map((layer) => layer.id),
};

import { WINDOW_MILLISECONDS } from '@/shared/model/displayTimeWindow';

export function createDefaultMapLayerState(): MapLayerState {
  return {
    visibility: Object.fromEntries(
      MAP_LAYER_REGISTRY.map((layer) => [layer.id, layer.defaultVisible]),
    ) as MapLayerVisibility,
    timeWindow: '7d',
  };
}

export function applyMapLayerPreset(
  state: MapLayerState,
  preset: MapLayerPreset,
): MapLayerState {
  const visibleLayers = new Set(PRESET_LAYERS[preset]);
  return {
    ...state,
    activePreset: preset,
    visibility: Object.fromEntries(
      MAP_LAYER_REGISTRY.map((layer) => [layer.id, visibleLayers.has(layer.id)]),
    ) as MapLayerVisibility,
  };
}

export function setMapLayerVisibility(
  state: MapLayerState,
  layerId: MapLayerId,
  visible: boolean,
): MapLayerState {
  return {
    ...state,
    activePreset: undefined,
    visibility: { ...state.visibility, [layerId]: visible },
  };
}

export function setMapTimeWindow(
  state: MapLayerState,
  timeWindow: MapTimeWindow,
): MapLayerState {
  return { ...state, timeWindow };
}

export function filterIncidentsForDisplay(
  incidents: readonly ActiveIncident[],
  snapshotRetrievedAt: string,
  timeWindow: MapTimeWindow,
  basis: 'recent' | 'recently_updated' = 'recent',
): ActiveIncident[] {
  const retrievedAt = Date.parse(snapshotRetrievedAt);
  if (!Number.isFinite(retrievedAt)) return [];
  const cutoff = retrievedAt - WINDOW_MILLISECONDS[timeWindow];
  return incidents.filter((incident) => {
    const changed = basis === 'recently_updated' && incident.last_meaningful_change_at;
    const start = Date.parse(
      changed || incident.event_time || newsLeadTime(incident)?.value || '',
    );
    if (!Number.isFinite(start) || start > retrievedAt) return false;
    if (basis === 'recently_updated' || incident.event_time_precision === 'exact')
      return start >= cutoff;
    const end = Date.parse(incident.event_time_end ?? '');
    if (incident.event_time_precision === 'range') return end > cutoff;
    if (
      incident.event_time_precision === 'week' ||
      incident.event_time_precision === 'day'
    ) {
      const lastDate = incident.event_time_precision === 'week' ? end : start;
      return lastDate >= Math.floor(cutoff / 86_400_000) * 86_400_000;
    }
    return (Number.isFinite(end) ? end : start) >= cutoff;
  });
}

export function filterCorrelationsForDisplay(
  correlations: readonly CompoundHazardCorrelation[],
  displayedIncidents: readonly ActiveIncident[],
): CompoundHazardCorrelation[] {
  const displayedIds = new Set(displayedIncidents.map((incident) => incident.event_id));
  return correlations.filter(
    (correlation) =>
      displayedIds.has(correlation.first_event_id) &&
      displayedIds.has(correlation.second_event_id),
  );
}
