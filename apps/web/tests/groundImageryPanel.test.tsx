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
import type {
  GroundImageryReadinessResponse,
  GroundImageryRequestResponse,
} from '@/shared/api/generated/assistant';

import { observation, readiness, request } from './groundImageryPanelFixtures';

const api = vi.hoisted(() => ({
  createGroundImageryRequest: vi.fn(),
  fetchGroundImageryReadiness: vi.fn(),
  fetchGroundImageryRequest: vi.fn(),
  prepareGroundImagerySelection: vi.fn(),
  replaceGroundImageryRegion: vi.fn(),
  refreshGroundImageryRequest: vi.fn(),
  setGroundImageryWatch: vi.fn(),
  fetchGroundImageryObservations: vi.fn(),
  selectGroundImageryObservation: vi.fn(),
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

describe('GroundImageryPanel', () => {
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

  it('lets the user browse later pages and select an obscured optical capture', async () => {
    const user = userEvent.setup();
    const cloudy = {
      ...observation('S2-cloudy', '2024-05-19T00:00:00Z'),
      sensor: 'sentinel-2',
      cloud_cover_fraction: 0.99,
    };
    const initial = {
      ...request,
      sensors: [
        request.sensors[0],
        {
          ...request.sensors[1],
          scanned_count: 2,
          selections: [{ ...request.sensors[0].selections[0], sensor: 'sentinel-2' }],
        },
      ],
    };
    api.createGroundImageryRequest.mockResolvedValue(initial);
    api.fetchGroundImageryObservations
      .mockResolvedValueOnce({ observations: [], total: 2, next_cursor: '1' })
      .mockResolvedValueOnce({ observations: [cloudy], total: 2, next_cursor: null });
    api.selectGroundImageryObservation.mockResolvedValue({
      ...initial,
      request_version: 2,
      sensors: [
        initial.sensors[0],
        {
          ...initial.sensors[1],
          selections: [
            {
              ...initial.sensors[1].selections[0],
              observation: cloudy,
              reason: 'operator_selected',
              selection_id: 'selected-cloudy',
            },
          ],
        },
      ],
    });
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
    await user.click(
      await screen.findByRole('button', {
        name: 'Browse Sentinel-2 optical acquisitions',
      }),
    );
    await user.click(
      await screen.findByRole('button', { name: 'Load more acquisitions' }),
    );
    expect(await screen.findByText('Cloud cover: 99%')).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'Select S2-cloudy' }));
    expect(api.selectGroundImageryObservation).toHaveBeenCalledWith(
      request.request_id,
      {
        sensor: 'sentinel-2',
        role: 'latest_useful',
        observation_id: cloudy.observation_id,
      },
    );
    expect(await screen.findByText('User-selected capture')).toBeVisible();
    expect(api.prepareGroundImagerySelection).not.toHaveBeenCalled();
  });

  it('labels reused catalog cutoffs and previously retrieved imagery', async () => {
    api.createGroundImageryRequest.mockResolvedValue({
      ...request,
      reason_codes: ['catalog_snapshot_reused', 'artifact_cache_reused'],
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
    expect(await screen.findByText(/Recent catalog snapshot reused/)).toBeVisible();
    expect(screen.getByText(/Previously retrieved imagery reused/)).toBeVisible();
    expect(
      screen.getByLabelText('Catalog snapshot cutoff').getAttribute('dateTime'),
    ).toBe(request.reference_time);
  });

  it('keeps a reported month bounded in the Ground header', () => {
    render(
      <GroundImageryPanel
        incidentId="period-event"
        incidentLabel="Reported eruption"
        incidentTime="2021-12-01T00:00:00Z"
        incidentTimeEnd="2022-01-01T00:00:00Z"
        incidentTimePrecision="range"
        onClose={vi.fn()}
      />,
    );
    expect(screen.getByText('December 2021 (exact date unresolved)')).toBeVisible();
    expect(screen.queryByText(/2021-12-01.*date only/)).not.toBeInTheDocument();
    expect(api.createGroundImageryRequest).not.toHaveBeenCalled();
  });

  it('preserves date-only event precision in the Ground header', () => {
    render(
      <GroundImageryPanel
        incidentId="day-event"
        incidentLabel="Reported flood"
        incidentTime="2026-10-09T00:00:00Z"
        incidentTimePrecision="day"
        onClose={vi.fn()}
      />,
    );
    expect(
      screen.getByText('2026-10-09 (date only; exact time unknown)'),
    ).toBeVisible();
    expect(screen.queryByText(/7:00 AM/)).not.toBeInTheDocument();
  });

  it('waits for an explicit search and does not automatically prepare imagery', async () => {
    render(
      <GroundImageryPanel
        incidentId="incident-1"
        incidentLabel="River basin"
        incidentTime="2024-05-19T12:00:00Z"
        onClose={vi.fn()}
      />,
    );
    await screen.findByText('Credentials required');
    expect(api.createGroundImageryRequest).not.toHaveBeenCalled();
    expect(api.prepareGroundImagerySelection).not.toHaveBeenCalled();
    expect(
      screen.getByRole('button', { name: 'Search satellite acquisitions' }),
    ).toBeVisible();
  });

  it('shows readiness and slow-provider guidance while catalog search continues', async () => {
    vi.useFakeTimers();
    api.createGroundImageryRequest.mockImplementation(
      () => new Promise<GroundImageryRequestResponse>(() => undefined),
    );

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

    expect(screen.getByText('Catalog discovery is available.')).toBeVisible();
    expect(screen.getByText('Searching Sentinel acquisitions')).toBeVisible();

    await act(async () => vi.advanceTimersByTimeAsync(8_000));

    expect(
      screen.getByText(/Copernicus Data Space is taking longer than usual/),
    ).toBeVisible();
  });

  it('shows the region, temporal uncertainty, and independent sensor states', async () => {
    const { container } = render(
      <GroundImageryPanel
        incidentId="incident-1"
        incidentLabel="Flood · River basin"
        incidentTime="2024-05-19T12:00:00Z"
        onClose={vi.fn()}
      />,
    );

    expect(screen.getByRole('heading', { name: 'Ground view' })).toHaveFocus();
    fireEvent.click(
      screen.getByRole('button', { name: 'Search satellite acquisitions' }),
    );
    expect(await screen.findByText('Region basis')).toBeVisible();
    expect(screen.getByText('Credentials required')).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Ground view' })).toBeVisible();
    expect(screen.getByText('Flood · River basin')).toBeVisible();
    expect(
      container.querySelector('time[datetime="2024-05-19T12:00:00Z"]'),
    ).toBeVisible();
    expect(screen.getByText('Credentials required')).toBeVisible();
    expect(screen.getByText('Onset unknown')).toBeVisible();
    expect(screen.getByText('No recent observation')).toBeVisible();
    const stage = screen.getByRole('region', { name: 'Ground comparisons' });
    expect(within(stage).getByText('Sentinel-1 radar')).toBeVisible();
    expect(within(stage).getByText('No recent radar capture was found.')).toBeVisible();
    expect(within(stage).getByText('Sentinel-2 optical')).toBeVisible();
    expect(within(stage).getByText('No role result returned.')).toBeVisible();
    expect(
      screen.getByText('The reported-place boundary lookup was unavailable.'),
    ).toBeVisible();
    expect(
      screen.getByText('The region is a point-derived inspection buffer.'),
    ).toBeVisible();
  });

  it('does not call an obscured capture useful after the raster is assessed', async () => {
    api.createGroundImageryRequest.mockResolvedValue({
      ...request,
      sensors: [
        {
          ...request.sensors[0],
          selections: [
            {
              ...request.sensors[0].selections[0],
              role: 'latest_useful',
              observation: observation('S1-clouded', '2024-05-21T00:00:00Z'),
              reason: 'obscured',
            },
          ],
        },
        request.sensors[1],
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

    expect(await screen.findByText('Latest capture')).toBeVisible();
    expect(screen.queryByText('Latest useful view')).not.toBeInTheDocument();
    expect(screen.getByText('Obscured or uncertain')).toBeVisible();
  });

  it('lets an operator search a selected area when event geometry is insufficient', async () => {
    const user = userEvent.setup();
    api.createGroundImageryRequest.mockResolvedValue({
      ...request,
      state: 'needs_region',
      region: {
        state: 'needs_region',
        region: null,
        alternatives: [],
        warnings: ['The event point is only a locator.'],
        reason_code: 'needs_region',
      },
    });
    api.replaceGroundImageryRegion.mockResolvedValue({
      ...request,
      request_version: 2,
    });
    render(
      <GroundImageryPanel
        incidentId="incident-1"
        incidentLabel="Flood · broad region"
        incidentTime="2024-05-19T12:00:00Z"
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(
      screen.getByRole('button', { name: 'Search satellite acquisitions' }),
    );

    expect(await screen.findByText('The event point is only a locator.')).toBeVisible();
    const stage = screen.getByRole('region', { name: 'Ground comparisons' });
    expect(stage).not.toHaveTextContent('acquisitions scanned');
    await user.click(within(stage).getByRole('button', { name: 'Enter coordinates' }));
    expect(screen.getByLabelText('Center latitude')).toHaveFocus();
    await user.type(screen.getByLabelText('Center latitude'), '35.1');
    await user.type(screen.getByLabelText('Center longitude'), '136.9');
    await user.click(screen.getByRole('button', { name: 'Search this area' }));

    expect(api.replaceGroundImageryRegion).toHaveBeenCalledOnce();
    const [requestId, region] = api.replaceGroundImageryRegion.mock.calls[0];
    expect(requestId).toBe('ground-imagery:1');
    expect(region.type).toBe('MultiPolygon');
    expect(region.coordinates[0][0]).toHaveLength(65);
    const longitudes = region.coordinates[0][0].map((point: number[]) => point[0]);
    const latitudes = region.coordinates[0][0].map((point: number[]) => point[1]);
    expect(Math.min(...longitudes)).toBeGreaterThan(136);
    expect(Math.max(...longitudes)).toBeLessThan(138);
    expect(Math.min(...latitudes)).toBeGreaterThan(34);
    expect(Math.max(...latitudes)).toBeLessThan(36);
    expect(screen.getByText('Request ground-imagery:1 · version 2')).toBeVisible();
  });

  it('rejects an inspection circle that crosses the unsupported date line', async () => {
    const user = userEvent.setup();
    api.createGroundImageryRequest.mockResolvedValue({
      ...request,
      state: 'needs_region',
      region: { ...request.region, state: 'needs_region', region: null },
    });
    render(
      <GroundImageryPanel
        incidentId="incident-1"
        incidentLabel="Coastal flood"
        incidentTime="2024-05-19T12:00:00Z"
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(
      screen.getByRole('button', { name: 'Search satellite acquisitions' }),
    );

    await user.type(await screen.findByLabelText('Center latitude'), '35');
    await user.type(screen.getByLabelText('Center longitude'), '179.99');
    await user.selectOptions(screen.getByLabelText('Radius'), '30');
    await user.click(screen.getByRole('button', { name: 'Search this area' }));

    expect(screen.getByRole('alert')).toHaveTextContent('date line');
    await user.clear(screen.getByLabelText('Center longitude'));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(api.replaceGroundImageryRegion).not.toHaveBeenCalled();
  });

  it('clears the previous incident while the next ground view loads', async () => {
    const { rerender } = render(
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
    expect(await screen.findByText('Region basis')).toBeVisible();

    api.createGroundImageryRequest.mockImplementation(
      () => new Promise<GroundImageryRequestResponse>(() => undefined),
    );
    api.fetchGroundImageryReadiness.mockImplementation(
      () => new Promise<GroundImageryReadinessResponse>(() => undefined),
    );
    rerender(
      <GroundImageryPanel
        incidentId="incident-2"
        incidentLabel="Coastal earthquake"
        incidentTime="2024-05-19T12:00:00Z"
        onClose={vi.fn()}
      />,
    );
    fireEvent.click(
      screen.getByRole('button', { name: 'Search satellite acquisitions' }),
    );

    expect(await screen.findByText('Searching Sentinel acquisitions')).toBeVisible();
    expect(screen.getByText('Coastal earthquake')).toBeVisible();
    expect(screen.queryByText('Region basis')).not.toBeInTheDocument();
    expect(screen.queryByText('Request ground-imagery:1')).not.toBeInTheDocument();
  });

  it('refreshes the request and persists a watch action', async () => {
    const user = userEvent.setup();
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
    await screen.findByText('Refresh catalog');

    await user.click(screen.getByRole('button', { name: 'Refresh catalog' }));
    await user.click(screen.getByRole('button', { name: 'Watch for new captures' }));

    expect(api.refreshGroundImageryRequest).toHaveBeenCalledWith('ground-imagery:1');
    expect(api.setGroundImageryWatch).toHaveBeenCalledWith('ground-imagery:1', true);
  });
});
