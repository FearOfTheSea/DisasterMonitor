import { act, renderHook, waitFor, render, cleanup } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';

import { useWorkspaceActions } from '@/app/workspace/useWorkspaceActions';
import {
  createDefaultMapLayerState,
  setMapTimeWindow,
} from '@/features/map/model/mapLayerState';
import type { AssistantResponse } from '@/shared/types/assistant';

describe('workspace actions', () => {
  it('returns focus after the selected card loses its selection styling', async () => {
    const { container } = render(
      <div className="incident-card-selected">
        <button>Flood</button>
      </div>,
    );
    const { result } = renderHook(() =>
      useWorkspaceActions({
        ...inputs(),
        clearSelectedIncident: () =>
          container.firstElementChild?.removeAttribute('class'),
      }),
    );
    try {
      act(() => result.current.closeEvent());
      await waitFor(() => expect(container.querySelector('button')).toHaveFocus());
    } finally {
      cleanup();
    }
  });

  it('selects an incident and opens its overview with a restorable URL identity', () => {
    const selectActiveIncident = vi.fn();
    const openPane = vi.fn();
    const { result } = renderHook(() =>
      useWorkspaceActions({
        ...inputs(),
        selectActiveIncident,
        openPane,
      }),
    );

    act(() => result.current.selectIncident('event-1'));

    expect(selectActiveIncident).toHaveBeenCalledWith('event-1');
    expect(openPane).toHaveBeenCalledWith('event', 'event-1');
  });

  it('applies assistant actions to layers and opens the requested workspace', async () => {
    const setMapLayerState = vi.fn();
    const openSection = vi.fn();
    const response = {
      conversation_id: 'fixture',
      message: 'Satellite imagery and Findings opened.',
      model: 'fixture',
      claims: [],
      timeline: [],
      operator_actions: [
        {
          action_id: 'show-layer:satellite-imagery',
          action_type: 'show_layer',
          risk: 'automatic',
          operation: 'show',
          target: 'map_layer',
          value: 'satellite-imagery',
          label: 'Show Satellite imagery',
        },
        {
          action_id: 'open:findings',
          action_type: 'open_panel',
          risk: 'automatic',
          operation: 'open',
          target: 'panel',
          value: 'findings',
          label: 'Open Findings',
        },
      ],
    } satisfies AssistantResponse;
    const submit = vi.fn().mockResolvedValue(response);
    const { result } = renderHook(() =>
      useWorkspaceActions({
        ...inputs(),
        submit,
        setMapLayerState,
        openSection,
      }),
    );

    let submitted = false;
    await act(async () => {
      submitted = await result.current.submitQuestion('Show satellite and findings');
    });

    expect(submitted).toBe(true);
    const update = setMapLayerState.mock.calls[0][0];
    expect(update(createDefaultMapLayerState()).visibility['satellite-imagery']).toBe(
      true,
    );
    expect(openSection).toHaveBeenCalledWith('activity');
  });

  it('keeps operator layer settings changed during an assistant turn', async () => {
    const pending = Promise.withResolvers<AssistantResponse>();
    const submit = vi.fn().mockReturnValue(pending.promise);
    const { result } = renderHook(() => {
      const [mapLayerState, setMapLayerState] = useState(createDefaultMapLayerState);
      const actions = useWorkspaceActions({
        ...inputs(),
        submit,
        mapLayerState,
        setMapLayerState,
      });
      return {
        mapLayerState,
        setMapLayerState,
        submitQuestion: actions.submitQuestion,
      };
    });

    let turn: Promise<boolean> | undefined;
    act(() => {
      turn = result.current.submitQuestion('Show satellite imagery');
    });
    act(() => {
      result.current.setMapLayerState((current) => setMapTimeWindow(current, '24h'));
    });
    await act(async () => {
      pending.resolve({
        conversation_id: 'fixture',
        message: 'Satellite imagery enabled.',
        model: 'fixture',
        claims: [],
        timeline: [],
        operator_actions: [
          {
            action_id: 'show-layer:satellite-imagery',
            action_type: 'show_layer',
            risk: 'automatic',
            operation: 'show',
            target: 'map_layer',
            value: 'satellite-imagery',
            label: 'Show Satellite imagery',
          },
        ],
      });
      await turn;
    });

    expect(result.current.mapLayerState.timeWindow).toBe('24h');
    expect(result.current.mapLayerState.visibility['satellite-imagery']).toBe(true);
  });
});

function inputs() {
  return {
    submit: vi.fn().mockResolvedValue(undefined),
    mapView: { centerLatitude: 0, centerLongitude: 0, zoom: 2 },
    mapLayerState: createDefaultMapLayerState(),
    setMapLayerState: vi.fn(),
    incidents: [],
    selectedIncidentId: undefined,
    selectedIncident: undefined,
    selectActiveIncident: vi.fn(),
    selectWatchIncident: vi.fn(),
    clearSelectedIncident: vi.fn(),
    setFocusRequestToken: vi.fn(),
    selectRegion: vi.fn(),
    navigate: vi.fn(),
    openPane: vi.fn(),
    openSection: vi.fn(),
  };
}
