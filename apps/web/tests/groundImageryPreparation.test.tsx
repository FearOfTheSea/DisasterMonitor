import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { GroundImageryPanel } from '@/features/imagery/ui/GroundImageryPanel';

import {
  comparisonRequest,
  observation,
  readiness,
  request,
} from './groundImageryPanelFixtures';

const api = vi.hoisted(() => ({
  createGroundImageryRequest: vi.fn(),
  fetchGroundImageryReadiness: vi.fn(),
  fetchGroundImageryRequest: vi.fn(),
  prepareGroundImagerySelection: vi.fn(),
  replaceGroundImageryRegion: vi.fn(),
  refreshGroundImageryRequest: vi.fn(),
  setGroundImageryWatch: vi.fn(),
}));

vi.mock(
  import('@/features/imagery/api/groundImageryClient'),
  async (importOriginal) => ({
    ...(await importOriginal()),
    ...api,
  }),
);
vi.mock('@/shared/hooks/useMonitoringReadiness', () => ({
  useMonitoringReadiness: () => ({
    available: true,
    detail: 'Test scheduler is available.',
  }),
}));

describe('Ground imagery preparation and comparison', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
    api.createGroundImageryRequest.mockResolvedValue(request);
    api.fetchGroundImageryReadiness.mockResolvedValue(readiness);
    api.refreshGroundImageryRequest.mockResolvedValue(request);
    api.setGroundImageryWatch.mockResolvedValue({
      ...request,
      watch_enabled: true,
      next_check_at: '2024-05-20T06:00:00Z',
    });
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('keeps every prepared capture selectable when a comparison pair is available', async () => {
    const user = userEvent.setup();
    api.createGroundImageryRequest.mockResolvedValue(comparisonRequest);
    render(
      <GroundImageryPanel
        incidentId="incident-1"
        incidentLabel="Flood"
        incidentTime="2024-05-19T12:00:00Z"
        onClose={vi.fn()}
      />,
    );
    await user.click(
      screen.getByRole('button', { name: 'Search satellite acquisitions' }),
    );
    expect(await screen.findByText('Matched before / after')).toBeVisible();
    const chooser = screen.getByRole('combobox', { name: 'Prepared capture' });
    expect(chooser).toHaveDisplayValue(/S1-after/);
    await user.selectOptions(chooser, 'artifact:before');
    expect(chooser).toHaveDisplayValue(/S1-before/);
    expect(
      within(screen.getByRole('region', { name: 'Prepared observation' })).getByAltText(
        'Sentinel-1 radar before capture',
      ),
    ).toHaveAttribute('src', expect.stringContaining('artifact%3Abefore/preview.png'));
  });

  it('keeps a prepared capture visible after a refresh changes the selection', async () => {
    api.createGroundImageryRequest.mockResolvedValue({
      ...request,
      request_version: 2,
      artifacts: [
        {
          ...comparisonRequest.artifacts![1],
          observation: observation('S1-after', '2024-05-21T00:00:00Z'),
        },
      ],
    });
    render(
      <GroundImageryPanel
        incidentId="incident-1"
        incidentLabel="River basin"
        incidentTime="2024-05-19T12:00:00Z"
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(
      screen.getByRole('button', { name: 'Search satellite acquisitions' }),
    );

    expect(await screen.findByText('Prepared observation')).toBeVisible();
    expect(screen.getByAltText('Sentinel-1 radar observation capture')).toBeVisible();
  });

  it('finds and prepares distinct captures on opening without another confirmation', async () => {
    api.createGroundImageryRequest.mockResolvedValue({
      ...comparisonRequest,
      artifacts: [],
    });
    api.fetchGroundImageryReadiness.mockResolvedValue({
      state: 'ready',
      detail: 'Rendering configured.',
    });
    api.prepareGroundImagerySelection.mockResolvedValue(comparisonRequest);
    render(
      <GroundImageryPanel
        incidentId="incident-1"
        incidentLabel="Flood"
        incidentTime="2024-05-19T12:00:00Z"
        findOnOpen
        onClose={vi.fn()}
      />,
    );
    expect(await screen.findByText('Matched before / after')).toBeVisible();
    expect(api.createGroundImageryRequest).toHaveBeenCalledTimes(1);
    expect(api.prepareGroundImagerySelection).toHaveBeenCalled();
  });

  it('explains unresolved time without sending a fabricated imagery target', async () => {
    render(
      <GroundImageryPanel
        incidentId="undated"
        incidentLabel="Drought"
        incidentTime={null}
        findOnOpen
        onClose={vi.fn()}
      />,
    );
    expect(
      await screen.findByText(/Publication time cannot target imagery/),
    ).toBeVisible();
    expect(api.createGroundImageryRequest).not.toHaveBeenCalled();
  });

  it('discards a pending imagery response after switching events', async () => {
    let finish: (value: typeof request) => void = () => undefined;
    api.createGroundImageryRequest.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const props = {
      incidentLabel: 'Flood',
      incidentTime: '2024-05-19T12:00:00Z',
      findOnOpen: true,
      onClose: vi.fn(),
    };
    api.createGroundImageryRequest.mockResolvedValue({
      ...request,
      incident_id: 'new',
    });
    const view = render(<GroundImageryPanel {...props} incidentId="old" />);
    await act(async () => undefined);
    view.rerender(<GroundImageryPanel {...props} incidentId="new" />);
    await screen.findByText(/Request ground-imagery:1/);
    await act(async () => finish({ ...request, request_id: 'old-result' }));
    expect(screen.queryByText(/old-result/)).toBeNull();
  });

  it('does not add preparation work when a retained request is already queued', async () => {
    api.createGroundImageryRequest.mockResolvedValue({
      ...comparisonRequest,
      state: 'queued',
      artifacts: [],
    });
    api.fetchGroundImageryReadiness.mockResolvedValue({
      state: 'ready',
      detail: 'Rendering configured.',
    });
    render(
      <GroundImageryPanel
        incidentId="incident-1"
        incidentLabel="Flood"
        incidentTime="2024-05-19T12:00:00Z"
        findOnOpen
        onClose={vi.fn()}
      />,
    );
    await screen.findByText('Region basis');
    expect(api.prepareGroundImagerySelection).not.toHaveBeenCalled();
  });

  it('does not label a prepared observation after impact when onset is unknown', async () => {
    api.createGroundImageryRequest.mockResolvedValue({
      ...comparisonRequest,
      temporal_plan: request.temporal_plan,
      artifacts: [comparisonRequest.artifacts![1]],
    });
    render(
      <GroundImageryPanel
        incidentId="incident-1"
        incidentLabel="Cyclone"
        incidentTime="2024-05-19T12:00:00Z"
        findOnOpen
        onClose={vi.fn()}
      />,
    );
    expect(
      await screen.findByAltText('Sentinel-1 radar observation capture'),
    ).toBeVisible();
    expect(screen.queryByAltText(/after capture/)).toBeNull();
  });

  it('previews a usable radar capture ahead of a newer obscured optical capture', async () => {
    api.createGroundImageryRequest.mockResolvedValue({
      ...request,
      artifacts: [
        {
          ...comparisonRequest.artifacts![1],
          selection_id: 'radar-prepared',
          observation: {
            ...observation('S1-clear', '2024-05-22T00:00:00Z'),
            quality: {
              covered_fraction: 1,
              usable_fraction: 1,
              obscured_fraction: 0,
              uncertain_fraction: 0,
              uncovered_fraction: 0,
              component_usable_fractions: { 'component-1': 1 },
              quality_state: 'useful',
              mask_definition: 's1-core-datamask-v1',
            },
          },
        },
        {
          ...comparisonRequest.artifacts![1],
          artifact_id: 'artifact:clouded',
          selection_id: 'optical-prepared',
          sensor: 'sentinel-2',
          observation: {
            ...observation('S2-clouded', '2024-05-23T00:00:00Z'),
            sensor: 'sentinel-2',
            quality: {
              covered_fraction: 1,
              usable_fraction: 0,
              obscured_fraction: 1,
              uncertain_fraction: 0,
              uncovered_fraction: 0,
              component_usable_fractions: { 'component-1': 0 },
              quality_state: 'obscured',
              mask_definition: 's2-core-scl-datamask-v1',
            },
          },
        },
      ],
    });
    render(
      <GroundImageryPanel
        incidentId="incident-1"
        incidentLabel="River basin"
        incidentTime="2024-05-19T12:00:00Z"
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(
      screen.getByRole('button', { name: 'Search satellite acquisitions' }),
    );

    expect(
      await screen.findByAltText('Sentinel-1 radar observation capture'),
    ).toBeVisible();
    expect(screen.queryByAltText('Sentinel-2 optical after capture')).toBeNull();
  });

  it('labels a fully obscured artifact as delivered but unusable', async () => {
    api.createGroundImageryRequest.mockResolvedValue({
      ...request,
      artifacts: [
        {
          ...comparisonRequest.artifacts![1],
          artifact_id: 'artifact:clouded',
          selection_id: 'optical-prepared',
          sensor: 'sentinel-2',
          observation: {
            ...observation('S2-clouded', '2024-05-23T00:00:00Z'),
            sensor: 'sentinel-2',
            quality: {
              covered_fraction: 1,
              usable_fraction: 0,
              obscured_fraction: 1,
              uncertain_fraction: 0,
              uncovered_fraction: 0,
              component_usable_fractions: { 'component-1': 0 },
              quality_state: 'obscured',
              mask_definition: 's2-core-scl-datamask-v1',
            },
          },
        },
      ],
    });
    render(
      <GroundImageryPanel
        incidentId="incident-1"
        incidentLabel="River basin"
        incidentTime="2024-05-19T12:00:00Z"
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(
      screen.getByRole('button', { name: 'Search satellite acquisitions' }),
    );

    expect(
      await screen.findByText('Artifact delivered; no usable pixels'),
    ).toBeVisible();
    expect(screen.queryByText('Image ready')).toBeNull();
  });

  it('shows matched-grid side-by-side and swipe comparison controls', async () => {
    const user = userEvent.setup();
    api.createGroundImageryRequest.mockResolvedValue(comparisonRequest);
    render(
      <GroundImageryPanel
        incidentId="incident-1"
        incidentLabel="River basin"
        incidentTime="2024-05-19T12:00:00Z"
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(
      screen.getByRole('button', { name: 'Search satellite acquisitions' }),
    );

    expect(await screen.findByText('Matched before / after')).toBeVisible();
    expect(screen.getByAltText('Sentinel-1 radar before capture')).toBeVisible();
    expect(screen.getByText(/S1-before → S1-after/)).toBeVisible();
    expect(
      screen.getByText(/no comparison manifest or export has been generated/i),
    ).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'Swipe' }));
    expect(screen.getByRole('slider', { name: 'Reveal position' })).toBeVisible();
  });

  it('shows a prepared post-event image even before a comparison pair exists', async () => {
    api.createGroundImageryRequest.mockResolvedValue({
      ...comparisonRequest,
      artifacts: [comparisonRequest.artifacts![1]],
    });
    render(
      <GroundImageryPanel
        incidentId="incident-1"
        incidentLabel="River basin"
        incidentTime="2024-05-19T12:00:00Z"
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(
      screen.getByRole('button', { name: 'Search satellite acquisitions' }),
    );

    expect(await screen.findByText('Prepared observation')).toBeVisible();
    expect(screen.getByAltText('Sentinel-1 radar after capture')).toBeVisible();
    expect(screen.getByText(/does not establish damage or safety/i)).toBeVisible();
    expect(
      screen.getByRole('region', { name: 'Observation coverage map' }),
    ).toBeVisible();
    expect(screen.getByText(/Transparent pixels have no data/)).toBeVisible();
    expect(screen.getByText(/Search window as of/)).toBeVisible();
    expect(screen.getAllByText(/Sensed through/)).toHaveLength(2);
  });

  it('prepares only the capture the operator chooses', async () => {
    api.createGroundImageryRequest.mockResolvedValue({
      ...comparisonRequest,
      artifacts: [],
    });
    api.fetchGroundImageryReadiness.mockResolvedValue({
      state: 'ready',
      detail: 'Authenticated rendering is available.',
    });
    api.prepareGroundImagerySelection.mockResolvedValue({
      ...comparisonRequest,
      artifacts: [comparisonRequest.artifacts![1]],
    });
    render(
      <GroundImageryPanel
        incidentId="incident-1"
        incidentLabel="River basin"
        incidentTime="2024-05-19T12:00:00Z"
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(
      screen.getByRole('button', { name: 'Search satellite acquisitions' }),
    );

    const buttons = await screen.findAllByRole('button', { name: 'Prepare COG' });
    expect(api.prepareGroundImagerySelection).not.toHaveBeenCalled();
    fireEvent.click(buttons[1]);
    expect(await screen.findByText('Prepared observation')).toBeVisible();
    expect(api.prepareGroundImagerySelection).toHaveBeenCalledTimes(1);
    expect(api.prepareGroundImagerySelection).toHaveBeenCalledWith('ground-imagery:1', {
      sensor: 'sentinel-1',
      role: 'first_useful_after_onset',
      overview: true,
    });
  });

  it('prepares a newer useful capture even when an older artifact exists', async () => {
    const latest = {
      ...comparisonRequest.sensors[0].selections[1],
      selection_id: 'selection:latest',
      role: 'latest_useful',
      observation: observation('S1-latest', '2024-05-23T00:00:00Z'),
    };
    api.createGroundImageryRequest.mockResolvedValue({
      ...comparisonRequest,
      sensors: [
        {
          ...comparisonRequest.sensors[0],
          selections: [...comparisonRequest.sensors[0].selections, latest],
        },
        comparisonRequest.sensors[1],
      ],
      artifacts: [comparisonRequest.artifacts![1]],
    });
    api.fetchGroundImageryReadiness.mockResolvedValue({
      state: 'ready',
      detail: 'Authenticated rendering is available.',
    });
    api.prepareGroundImagerySelection.mockResolvedValue(comparisonRequest);
    render(
      <GroundImageryPanel
        incidentId="incident-1"
        incidentLabel="River basin"
        incidentTime="2024-05-19T12:00:00Z"
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(
      screen.getByRole('button', { name: 'Search satellite acquisitions' }),
    );

    await screen.findByText('Latest useful view');
    expect(api.prepareGroundImagerySelection).not.toHaveBeenCalled();
    fireEvent.click(screen.getAllByRole('button', { name: 'Prepare COG' }).at(-1)!);
    await act(async () => undefined);
    expect(api.prepareGroundImagerySelection).toHaveBeenCalledWith('ground-imagery:1', {
      sensor: 'sentinel-1',
      role: 'latest_useful',
      overview: true,
    });
  });

  it('refreshes a queued preparation until its image is available', async () => {
    vi.useFakeTimers();
    api.createGroundImageryRequest.mockResolvedValue({
      ...comparisonRequest,
      state: 'queued',
      artifacts: [],
    });
    api.fetchGroundImageryRequest.mockResolvedValue({
      ...comparisonRequest,
      state: 'ready',
      artifacts: [comparisonRequest.artifacts![1]],
    });
    render(
      <GroundImageryPanel
        incidentId="incident-1"
        incidentLabel="River basin"
        incidentTime="2024-05-19T12:00:00Z"
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(
      screen.getByRole('button', { name: 'Search satellite acquisitions' }),
    );

    await act(async () => vi.advanceTimersByTimeAsync(0));
    await act(async () => vi.advanceTimersByTimeAsync(3_000));

    expect(api.fetchGroundImageryRequest).toHaveBeenCalledWith(
      'ground-imagery:1',
      expect.any(AbortSignal),
    );
    expect(screen.getByText('Prepared observation')).toBeVisible();
  });

  it('polls a watched request after preparation is complete', async () => {
    vi.useFakeTimers();
    api.createGroundImageryRequest.mockResolvedValue({
      ...comparisonRequest,
      watch_enabled: true,
      next_check_at: '2024-05-21T01:00:00Z',
    });
    api.fetchGroundImageryRequest.mockResolvedValue({
      ...comparisonRequest,
      request_version: 2,
      watch_enabled: true,
    });
    render(
      <GroundImageryPanel
        incidentId="incident-1"
        incidentLabel="River basin"
        incidentTime="2024-05-19T12:00:00Z"
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(
      screen.getByRole('button', { name: 'Search satellite acquisitions' }),
    );

    await act(async () => vi.advanceTimersByTimeAsync(0));
    await act(async () => vi.advanceTimersByTimeAsync(30_000));

    expect(api.fetchGroundImageryRequest).toHaveBeenCalledWith(
      'ground-imagery:1',
      expect.any(AbortSignal),
    );
    expect(screen.getByText(/Request ground-imagery:1 · version 2/)).toBeVisible();
  });
});
