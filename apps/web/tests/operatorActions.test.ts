import { describe, expect, it } from 'vitest';

import {
  planAutomaticOperatorActions,
  operatorActionsAreConsistent,
} from '@/features/assistant/model/operatorActions';
import { createDefaultMapLayerState } from '@/features/map/model/mapLayerState';
import type { OperatorAction } from '@/shared/types/assistant';

const openWatches: OperatorAction = {
  action_id: 'open:watches',
  action_type: 'open_panel',
  risk: 'automatic',
  operation: 'open',
  target: 'panel',
  value: 'watches',
  label: 'Open Incident Watches',
};
const openFindings: OperatorAction = {
  action_id: 'open:findings',
  action_type: 'open_panel',
  risk: 'automatic',
  operation: 'open',
  target: 'panel',
  value: 'findings',
  label: 'Open Findings',
};

const setTime: OperatorAction = {
  action_id: 'time:24h',
  action_type: 'set_time_window',
  risk: 'automatic',
  operation: 'set',
  target: 'time_window',
  value: '24h',
  label: 'Show a 24-hour display window',
};

const showSatellite: OperatorAction = {
  action_id: 'show-layer:satellite-imagery',
  action_type: 'show_layer',
  risk: 'automatic',
  operation: 'show',
  target: 'map_layer',
  value: 'satellite-imagery',
  label: 'Show Satellite imagery',
};

const watchProposal: OperatorAction = {
  action_id: 'create-watch:900',
  action_type: 'create_incident_watch',
  risk: 'confirmation_required',
  disaster: 'earthquake',
  scope: { kind: 'country', country_code: 'JPN', country_name: 'Japan' },
  refresh_interval_seconds: 900,
  label: 'Create a 15-minute earthquake watch for Japan',
};

describe('automatic operator action planner', () => {
  it('applies bounded automatic actions and leaves confirmation for the UI', () => {
    const initial = createDefaultMapLayerState();
    const result = planAutomaticOperatorActions([
      openFindings,
      setTime,
      showSatellite,
      watchProposal,
    ]);

    expect(result.openPanels).toEqual(['findings']);
    expect(result.updateMapLayers?.(initial).timeWindow).toBe('24h');
    expect(result.updateMapLayers?.(initial).visibility['satellite-imagery']).toBe(
      true,
    );
    expect(planAutomaticOperatorActions([openWatches]).openPanels).toEqual(['watches']);
  });

  it('makes layer visibility idempotently true rather than toggling it', () => {
    const initial = {
      ...createDefaultMapLayerState(),
      visibility: {
        ...createDefaultMapLayerState().visibility,
        'satellite-imagery': true,
      },
    };

    const result = planAutomaticOperatorActions([showSatellite]);

    expect(result.updateMapLayers?.(initial).visibility['satellite-imagery']).toBe(
      true,
    );
  });

  it('fails closed when the action list is duplicated or oversized', () => {
    expect(operatorActionsAreConsistent([openWatches, openWatches])).toBe(false);
    expect(
      planAutomaticOperatorActions([
        openWatches,
        openWatches,
        setTime,
        showSatellite,
        watchProposal,
      ]),
    ).toEqual({ openPanels: [] });
  });

  it('fails closed for malformed confirmation actions', () => {
    const malformed = {
      ...watchProposal,
      action_type: 'unknown_action',
      refresh_interval_seconds: 123,
      action_id: 'create-watch:123',
    } as unknown as OperatorAction;

    expect(operatorActionsAreConsistent([malformed])).toBe(false);
    expect(planAutomaticOperatorActions([malformed])).toEqual({
      openPanels: [],
    });
  });
});
