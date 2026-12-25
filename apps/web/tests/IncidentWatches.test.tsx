import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  createIncidentWatch,
  deleteIncidentWatch,
  fetchIncidentWatches,
  fetchIncidentWatchTimeline,
  markIncidentWatchTimelineRead,
  setIncidentWatchEnabled,
} from '@/features/operations/api/incidentWatches';
import type {
  IncidentWatch,
  IncidentWatchChange,
} from '@/features/operations/model/incidentWatch';
import { IncidentWatches } from '@/features/operations/ui/IncidentWatches';

vi.mock('@/features/operations/api/incidentWatches', () => ({
  createIncidentWatch: vi.fn(),
  deleteIncidentWatch: vi.fn(),
  fetchIncidentWatches: vi.fn(),
  fetchIncidentWatchTimeline: vi.fn(),
  markIncidentWatchTimelineRead: vi.fn(),
  setIncidentWatchEnabled: vi.fn(),
}));

const monitoring = vi.hoisted(() => ({
  available: true,
  detail: 'Test scheduler is available.',
}));
vi.mock('@/shared/hooks/useMonitoringReadiness', () => ({
  useMonitoringReadiness: () => monitoring,
}));

const WATCH: IncidentWatch = {
  watch_id: 'incident-watch:1',
  disaster: 'flood',
  scope: {
    kind: 'country',
    country_code: 'VNM',
    country_name: 'Vietnam',
  },
  enabled: true,
  refresh_interval_seconds: 900,
  created_at: '2026-08-31T08:00:00Z',
  updated_at: '2026-08-31T08:00:00Z',
  next_refresh_at: '2026-08-31T08:15:00Z',
  last_checked_at: '2026-08-31T08:00:00Z',
  coverage_state: 'degraded',
  unread_change_count: 1,
};

const CHANGE: IncidentWatchChange = {
  change_id: 'incident-watch-change:1',
  watch_id: WATCH.watch_id,
  kind: 'new_event',
  summary: 'New flood event discovered',
  detail: 'A new physical event appeared in the bounded provider result.',
  created_at: '2026-08-31T08:00:00Z',
  read_at: null,
  source_ids: ['fixture-flood-source'],
  observation_id: 'incident-watch-observation:1',
  previous_observation_id: null,
  before_hash: null,
  after_hash: `sha256:${'a'.repeat(64)}`,
  incident: {
    physical_event_id: 'watch-event:fixture-flood-source:flood-1',
    event_id: 'flood-1',
    disaster: 'flood',
    location: 'Fixture delta',
    event_time: '2026-08-31T07:45:00Z',
    geometry: {
      kind: 'point',
      coordinates: [{ latitude: 10.5, longitude: 106.5 }],
      description: null,
      source_id: 'fixture-flood-source',
      estimated: false,
    },
    measurements: [],
    provider_ids: ['fixture:flood-1'],
    provider_tier: 'primary',
    source_authority: 'scientific_authority',
    source: {
      source_id: 'fixture-flood-source',
      publisher: 'Fixture Authority',
      title: 'Fixture flood event',
      canonical_url: 'https://fixture.example/flood-1',
      published_at: '2026-08-31T07:45:00Z',
      updated_at: '2026-08-31T07:50:00Z',
      retrieved_at: '2026-08-31T08:00:00Z',
      snapshot_id: null,
    },
    evidence_sources: [],
  },
};

describe('IncidentWatches', () => {
  afterEach(cleanup);

  beforeEach(() => {
    vi.clearAllMocks();
    monitoring.available = true;
    vi.mocked(fetchIncidentWatches).mockResolvedValue([WATCH]);
    vi.mocked(fetchIncidentWatchTimeline).mockResolvedValue([CHANGE]);
    vi.mocked(setIncidentWatchEnabled).mockResolvedValue({
      ...WATCH,
      enabled: false,
    });
    vi.mocked(markIncidentWatchTimelineRead).mockResolvedValue({
      watch_id: WATCH.watch_id,
      unread_change_count: 0,
      marked_read_count: 1,
    });
    vi.mocked(deleteIncidentWatch).mockResolvedValue(undefined);
    vi.mocked(createIncidentWatch).mockResolvedValue({
      ...WATCH,
      watch_id: 'incident-watch:2',
      scope: { kind: 'worldwide', country_code: null, country_name: null },
      unread_change_count: 0,
      coverage_state: null,
      last_checked_at: null,
    });
  });

  it('keeps timeline results and read actions scoped to the most recent selection', async () => {
    const user = userEvent.setup();
    const other = {
      ...WATCH,
      watch_id: 'watch-2',
      scope: { ...WATCH.scope, country_name: 'Japan', country_code: 'JPN' },
    };
    vi.mocked(fetchIncidentWatches).mockResolvedValue([WATCH, other]);
    let finish!: (value: IncidentWatchChange[]) => void;
    const slow = new Promise<IncidentWatchChange[]>((resolve) => {
      finish = resolve;
    });
    vi.mocked(fetchIncidentWatchTimeline)
      .mockResolvedValueOnce([CHANGE])
      .mockReturnValueOnce(slow)
      .mockResolvedValueOnce([
        {
          ...CHANGE,
          summary: 'New Japan report',
          watch_id: other.watch_id,
          change_id: 'change-2',
        },
      ]);
    render(<IncidentWatches onSelectIncident={vi.fn()} />);
    const first = await screen.findByRole('button', {
      name: 'Show timeline for Vietnam',
    });
    await user.click(first);
    expect(await screen.findByText(CHANGE.summary)).toBeVisible();
    await user.click(first);
    expect(screen.queryByText(CHANGE.summary)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Mark timeline read' })).toBeDisabled();
    await user.click(screen.getByRole('button', { name: 'Show timeline for Japan' }));
    await act(async () => finish([CHANGE]));
    expect(screen.getByText('New Japan report')).toBeVisible();
    vi.mocked(markIncidentWatchTimelineRead).mockResolvedValueOnce({
      watch_id: other.watch_id,
      marked_read_count: 1,
      unread_change_count: 0,
    });
    expect(screen.queryByText(CHANGE.summary)).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Mark timeline read' }));
    expect(markIncidentWatchTimelineRead).toHaveBeenCalledWith(other.watch_id, [
      'change-2',
    ]);
  });

  it('submits a pending timeline acknowledgement once and updates offline activity', async () => {
    const key = 'disaster-monitor:pwa:watch-findings:v1';
    const cachedAt = '2026-10-01T10:00:00Z';
    window.localStorage.setItem(
      key,
      JSON.stringify({
        schemaVersion: 1,
        cachedAt,
        value: { watches: [WATCH], changes: [CHANGE] },
      }),
    );
    const user = userEvent.setup();
    let finish!: () => void;
    vi.mocked(markIncidentWatchTimelineRead).mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = () =>
            resolve({
              watch_id: WATCH.watch_id,
              marked_read_count: 1,
              unread_change_count: 0,
            });
        }),
    );
    render(<IncidentWatches onSelectIncident={vi.fn()} />);
    await user.click(
      await screen.findByRole('button', { name: 'Show timeline for Vietnam' }),
    );
    await screen.findByText(CHANGE.summary);
    const mark = screen.getByRole('button', { name: 'Mark timeline read' });
    await user.dblClick(mark);
    expect(markIncidentWatchTimelineRead).toHaveBeenCalledOnce();
    await act(async () => finish());
    expect(JSON.parse(window.localStorage.getItem(key)!)).toMatchObject({
      cachedAt,
      value: { changes: [], watches: [{ unread_change_count: 0 }] },
    });
    window.localStorage.removeItem(key);
  });

  it('can reach unread changes outside the recent timeline and only acknowledge displayed IDs', async () => {
    const user = userEvent.setup();
    vi.mocked(fetchIncidentWatchTimeline)
      .mockResolvedValueOnce([
        {
          ...CHANGE,
          change_id: 'recent',
          read_at: WATCH.updated_at,
          summary: 'Already read',
        },
      ])
      .mockResolvedValueOnce([CHANGE]);
    render(<IncidentWatches onSelectIncident={vi.fn()} />);
    await user.click(
      await screen.findByRole('button', { name: 'Show timeline for Vietnam' }),
    );
    expect(await screen.findByText('Already read')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Mark timeline read' })).toBeDisabled();
    screen.getByRole('button', { name: 'Load unread changes' }).focus();
    await user.keyboard('{Enter}');
    expect(screen.getByRole('heading', { name: 'Vietnam timeline' })).toHaveFocus();
    expect(fetchIncidentWatchTimeline).toHaveBeenLastCalledWith(
      WATCH.watch_id,
      expect.any(AbortSignal),
      { unreadOnly: true, limit: 500 },
    );
    expect(await screen.findByText(CHANGE.summary)).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'Mark timeline read' }));
    expect(markIncidentWatchTimelineRead).toHaveBeenCalledWith(WATCH.watch_id, [
      CHANGE.change_id,
    ]);
    expect(
      screen.queryByRole('button', { name: 'Load unread changes' }),
    ).not.toBeInTheDocument();
  });

  it('offers a larger unread batch once and explains when the batch is full', async () => {
    const user = userEvent.setup();
    vi.mocked(fetchIncidentWatches).mockResolvedValueOnce([
      { ...WATCH, unread_change_count: 501 },
    ]);
    const batch = Array.from({ length: 500 }, (_, i) => ({
      ...CHANGE,
      change_id: 'item-' + i,
      incident: null,
      summary: 'Item ' + i,
    }));
    vi.mocked(fetchIncidentWatchTimeline)
      .mockResolvedValueOnce(batch.slice(0, 100))
      .mockResolvedValueOnce(batch);
    render(<IncidentWatches onSelectIncident={vi.fn()} />);
    await user.click(
      await screen.findByRole('button', { name: 'Show timeline for Vietnam' }),
    );
    await user.click(await screen.findByText('Load unread changes'));
    expect(await screen.findByText('Item 499')).toBeVisible();
    expect(screen.queryByText('Load unread changes')).not.toBeInTheDocument();
    expect(screen.getByText(/Showing 500 of 501/)).toHaveTextContent(
      /Showing 500 of 501 unread changes.*Mark/i,
    );
  });

  it('does not report an empty timeline when loading failed', async () => {
    vi.mocked(fetchIncidentWatchTimeline).mockRejectedValueOnce(
      new Error('Timeline offline'),
    );
    render(<IncidentWatches onSelectIncident={vi.fn()} />);
    await userEvent
      .setup()
      .click(await screen.findByRole('button', { name: 'Show timeline for Vietnam' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Timeline offline');
    expect(
      screen.queryByText(/No meaningful source-backed changes/),
    ).not.toBeInTheDocument();
  });

  it('shows loading and honest empty states', async () => {
    let resolve: ((value: IncidentWatch[]) => void) | undefined;
    vi.mocked(fetchIncidentWatches).mockReturnValue(
      new Promise((next) => {
        resolve = next;
      }),
    );
    render(<IncidentWatches onSelectIncident={vi.fn()} />);

    expect(screen.getByText('Loading incident watches…')).toBeVisible();
    resolve?.([]);

    expect(
      await screen.findByText('No incident watches have been created.'),
    ).toBeInTheDocument();
    expect(screen.getByText(/bounded monitoring/i)).toBeInTheDocument();
  });

  it('shows degraded coverage, unread timeline, map selection, read, toggle, delete', async () => {
    const user = userEvent.setup();
    const onSelectIncident = vi.fn();
    const onDataChange = vi.fn();
    render(
      <IncidentWatches
        onSelectIncident={onSelectIncident}
        onDataChange={onDataChange}
      />,
    );

    expect(await screen.findByText('Vietnam')).toBeInTheDocument();
    expect(screen.getByText('Degraded')).toBeInTheDocument();
    expect(screen.getByText('1 unread')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Show timeline for Vietnam' }));
    expect(await screen.findByText('New flood event discovered')).toBeInTheDocument();
    expect(screen.getByText('Fixture Authority')).toBeInTheDocument();
    expect(screen.getByText('Sources: fixture-flood-source')).toBeInTheDocument();

    await user.click(
      screen.getByRole('button', { name: 'Focus Fixture delta on map' }),
    );
    expect(onSelectIncident).toHaveBeenCalledWith(CHANGE.incident);

    await user.click(screen.getByRole('button', { name: 'Mark timeline read' }));
    await waitFor(() =>
      expect(markIncidentWatchTimelineRead).toHaveBeenCalledWith(WATCH.watch_id, [
        CHANGE.change_id,
      ]),
    );
    expect(await screen.findByText('0 unread')).toBeInTheDocument();
    expect(onDataChange).toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Disable Vietnam watch' }));
    expect(setIncidentWatchEnabled).toHaveBeenCalledWith(WATCH.watch_id, false);
    expect(await screen.findByText('Disabled')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Delete Vietnam watch' }));
    await waitFor(() =>
      expect(deleteIncidentWatch).toHaveBeenCalledWith(WATCH.watch_id),
    );
    expect(
      await screen.findByText('No incident watches have been created.'),
    ).toBeInTheDocument();
  });

  it('disables creation and enabling when the deployment has no scheduler', async () => {
    monitoring.available = false;
    vi.mocked(fetchIncidentWatches).mockResolvedValue([{ ...WATCH, enabled: false }]);
    render(<IncidentWatches onSelectIncident={vi.fn()} />);
    expect(
      await screen.findByRole('button', { name: 'Enable Vietnam watch' }),
    ).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Create watch' })).toBeDisabled();
  });

  it('sends only one create request while a submission is pending', async () => {
    const user = userEvent.setup();
    vi.mocked(createIncidentWatch).mockImplementationOnce(() => new Promise(() => {}));
    render(<IncidentWatches onSelectIncident={vi.fn()} />);
    await user.selectOptions(screen.getByLabelText('Watch scope'), 'worldwide');
    const form = screen.getByRole('button', { name: 'Create watch' }).closest('form')!;
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(createIncidentWatch).toHaveBeenCalledOnce();
  });

  it('keeps a newly created watch when an earlier refresh finishes late', async () => {
    let finish!: (value: IncidentWatch[]) => void;
    vi.mocked(fetchIncidentWatches)
      .mockResolvedValueOnce([])
      .mockReturnValueOnce(
        new Promise((resolve) => {
          finish = resolve;
        }),
      );
    const user = userEvent.setup();
    render(<IncidentWatches onSelectIncident={vi.fn()} />);
    await screen.findByText('No incident watches have been created.');
    await user.selectOptions(screen.getByLabelText('Watch scope'), 'worldwide');
    await user.click(screen.getByRole('button', { name: 'Refresh watches' }));
    await user.click(screen.getByRole('button', { name: 'Create watch' }));
    const card = await screen.findByRole('button', {
      name: 'Show timeline for Worldwide',
    });
    await act(async () => finish([]));
    expect(card).toBeVisible();
  });

  it('creates a worldwide single-disaster watch', async () => {
    const user = userEvent.setup();
    vi.mocked(fetchIncidentWatches).mockResolvedValue([]);
    render(<IncidentWatches onSelectIncident={vi.fn()} />);

    await screen.findByText('No incident watches have been created.');
    await user.selectOptions(screen.getByLabelText('Watch disaster'), 'wildfire');
    await user.selectOptions(screen.getByLabelText('Watch scope'), 'worldwide');
    await user.selectOptions(screen.getByLabelText('Refresh interval'), '900');
    await user.click(screen.getByRole('button', { name: 'Create watch' }));

    await waitFor(() =>
      expect(createIncidentWatch).toHaveBeenCalledWith({
        disaster: 'wildfire',
        scope: { kind: 'worldwide' },
        refresh_interval_seconds: 900,
      }),
    );
  });
});
