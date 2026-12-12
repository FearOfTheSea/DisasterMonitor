import {
  MAP_LAYER_REGISTRY,
  MAP_TIME_WINDOWS,
  setMapLayerVisibility,
  setMapTimeWindow,
  type MapLayerId,
  type MapLayerState,
  type MapTimeWindow,
} from '@/features/map/public';
import type { OperatorAction } from '@/shared/types/assistant';

type OperatorPanelId = 'findings' | 'sources' | 'watches' | 'operations';

type MapLayerUpdate = (state: MapLayerState) => MapLayerState;

type AutomaticOperatorActionPlan = {
  updateMapLayers?: MapLayerUpdate;
  openPanels: OperatorPanelId[];
};

const PANEL_ACTIONS = {
  'open:findings': 'findings',
  'open:sources': 'sources',
  'open:watches': 'watches',
  'open:operations': 'operations',
} as const satisfies Record<string, OperatorPanelId>;

const TIME_ACTIONS = new Set(
  MAP_TIME_WINDOWS.map((timeWindow) => `time:${timeWindow}`),
);
const LAYER_IDS = new Set(MAP_LAYER_REGISTRY.map((layer) => layer.id));
const WATCH_INTERVALS = new Set([900, 1800, 3600, 21600, 86400]);

export function planAutomaticOperatorActions(
  actions: readonly OperatorAction[],
): AutomaticOperatorActionPlan {
  if (!operatorActionsAreConsistent(actions)) {
    return { openPanels: [] };
  }

  const updates: MapLayerUpdate[] = [];
  const openPanels: OperatorPanelId[] = [];
  for (const action of actions) {
    if (action.risk !== 'automatic') continue;
    if (action.action_type === 'open_panel') {
      openPanels.push(action.value);
    } else if (action.action_type === 'set_time_window') {
      const timeWindow = action.value as MapTimeWindow;
      updates.push((state) => setMapTimeWindow(state, timeWindow));
    } else if (action.action_type === 'show_layer') {
      const layer = action.value as MapLayerId;
      updates.push((state) => setMapLayerVisibility(state, layer, true));
    }
  }
  return {
    updateMapLayers: updates.length
      ? (state) => updates.reduce((current, update) => update(current), state)
      : undefined,
    openPanels,
  };
}

export function operatorActionsAreConsistent(
  actions: readonly OperatorAction[],
): boolean {
  if (actions.length > 4) return false;
  const actionIds = new Set<string>();
  for (const action of actions) {
    if (actionIds.has(action.action_id)) return false;
    actionIds.add(action.action_id);
    if (action.action_type === 'open_panel') {
      if (
        action.risk !== 'automatic' ||
        action.operation !== 'open' ||
        action.target !== 'panel' ||
        PANEL_ACTIONS[action.action_id as keyof typeof PANEL_ACTIONS] !== action.value
      ) {
        return false;
      }
    } else if (action.action_type === 'set_time_window') {
      if (
        action.risk !== 'automatic' ||
        action.operation !== 'set' ||
        action.target !== 'time_window' ||
        !TIME_ACTIONS.has(action.action_id) ||
        action.action_id !== `time:${action.value}`
      ) {
        return false;
      }
    } else if (action.action_type === 'show_layer') {
      const layerId = action.action_id.replace('show-layer:', '');
      if (
        action.risk !== 'automatic' ||
        action.operation !== 'show' ||
        action.target !== 'map_layer' ||
        !LAYER_IDS.has(layerId as MapLayerId) ||
        action.action_id !== `show-layer:${action.value}`
      ) {
        return false;
      }
    } else if (
      action.action_type !== 'create_incident_watch' ||
      action.risk !== 'confirmation_required' ||
      !WATCH_INTERVALS.has(action.refresh_interval_seconds) ||
      action.action_id !== `create-watch:${action.refresh_interval_seconds}` ||
      (action.scope.kind === 'country' &&
        (!action.scope.country_code || !action.scope.country_name)) ||
      (action.scope.kind === 'worldwide' &&
        (action.scope.country_code !== null || action.scope.country_name !== null))
    ) {
      return false;
    }
  }
  return true;
}
