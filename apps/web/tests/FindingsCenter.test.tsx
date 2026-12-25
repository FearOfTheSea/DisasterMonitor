import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  fetchIncidentWatches,
  fetchIncidentWatchTimeline,
  markIncidentWatchTimelineRead,
} from '@/features/operations/api/incidentWatches';
import type {
  IncidentWatch,
  IncidentWatchChange,
} from '@/features/operations/model/incidentWatch';
import { FindingsCenter } from '@/features/operations/ui/FindingsCenter';
import type { ActiveIncidentsSnapshot } from '@/features/incidents/model/activeIncidents';

vi.mock('@/features/operations/api/incidentWatches', () => ({
  fetchIncidentWatches: vi.fn(),
  fetchIncidentWatchTimeline: vi.fn(),
  markIncidentWatchTimelineRead: vi.fn(),
}));

const WATCH: IncidentWatch = {
  watch_id: 'watch-1',
  disaster: 'flood',
  scope: { kind: 'country', country_code: 'VNM', country_name: 'Vietnam' },
  enabled: true,
  refresh_interval_seconds: 900,
  created_at: '2026-09-01T08:00:00Z',
  updated_at: '2026-09-01T10:00:00Z',
  next_refresh_at: '2026-09-01T10:15:00Z',
  last_checked_at: '2026-09-01T10:00:00Z',
  coverage_state: 'degraded',
  unread_change_count: 1,
};

const CHANGE: IncidentWatchChange = {
  change_id: 'change-1',
  watch_id: WATCH.watch_id,
  kind: 'new_event',
  summary: 'New exact event',
  detail: 'A source-backed event was added.',
  created_at: '2026-09-01T10:00:00Z',
  read_at: null,
  source_ids: ['fixture-source'],
  observation_id: 'observation-1',
  previous_observation_id: null,
  before_hash: null,
  after_hash: 'sha256:fixture',
  incident: {
    physical_event_id: 'physical:flood-1',
    event_id: 'flood-1',
    disaster: 'flood',
    location: 'Fixture delta',
    event_time: '2026-09-01T09:45:00Z',
    geometry: {
      kind: 'point',
      coordinates: [{ latitude: 10, longitude: 20 }],
      description: null,
      source_id: 'fixture-source',
      estimated: false,
    },
    measurements: [],
    provider_ids: ['fixture:flood-1'],
    provider_tier: 'primary',
    source_authority: 'scientific_authority',
    source: {
      source_id: 'fixture-source',
      publisher: 'Fixture Authority',
      title: 'Fixture flood',
      canonical_url: 'https://example.test/flood-1',
      published_at: '2026-09-01T09:45:00Z',
      updated_at: null,
      retrieved_at: '2026-09-01T10:00:00Z',
      snapshot_id: null,
    },
    evidence_sources: [],
  },
};

const SNAPSHOT: ActiveIncidentsSnapshot = {
  retrieved_at: '2026-09-01T10:00:00Z',
  incidents: [],
  coverage: [
    {
      disaster: 'wildfire',
      state: 'unavailable',
      incident_count: 0,
      providers: [],
      detail: 'Wildfire provider is unavailable.',
    },
  ],
  warnings: ['Active incident warning.'],
  correlations: [],
};

describe('FindingsCenter', () => {
  afterEach(cleanup);
  beforeEach(() => {
    window.localStorage.removeItem('disaster-monitor:pwa:watch-findings:v1');
    vi.clearAllMocks();
    vi.mocked(fetchIncidentWatches).mockResolvedValue([WATCH]);
    vi.mocked(fetchIncidentWatchTimeline).mockResolvedValue([CHANGE]);
    vi.mocked(markIncidentWatchTimelineRead).mockResolvedValue({
      watch_id: WATCH.watch_id,
      marked_read_count: 1,
      unread_change_count: 0,
    });
  });

  it('loads deterministic findings, focuses retained geometry, and marks read via the watch API', async () => {
    const user = userEvent.setup();
    const onSelectIncident = vi.fn();
    const onWatchDataChange = vi.fn();
    render(
      <FindingsCenter
        activeSnapshot={SNAPSHOT}
        displayedIncidents={[]}
        displayedCorrelations={[]}
        onSelectIncident={onSelectIncident}
        onWatchDataChange={onWatchDataChange}
      />,
    );

    expect(await screen.findByText(CHANGE.summary)).toBeInTheDocument();
    expect(screen.getByText('Wildfire provider is unavailable.')).toBeInTheDocument();
    expect(screen.getByText('Active incident warning.')).toBeInTheDocument();
    expect(screen.getByText(/Vietnam.*Degraded/i)).toBeInTheDocument();
    expect(screen.getByText('Sources: fixture-source')).toBeInTheDocument();

    await user.click(
      screen.getByRole('button', { name: 'Focus Fixture delta on map' }),
    );
    expect(onSelectIncident).toHaveBeenCalledWith(CHANGE.incident);

    await user.click(
      screen.getByRole('button', { name: `Mark ${CHANGE.summary} read` }),
    );
    expect(markIncidentWatchTimelineRead).toHaveBeenCalledWith(WATCH.watch_id, [
      CHANGE.change_id,
    ]);
    await waitFor(() => expect(onWatchDataChange).toHaveBeenCalledOnce());
  });

  const props = {
    displayedIncidents: [],
    displayedCorrelations: [],
    onSelectIncident: vi.fn(),
  };

  it('requests unread entries first and shows when more changes remain', async () => {
    vi.mocked(fetchIncidentWatches).mockResolvedValueOnce([
      { ...WATCH, unread_change_count: 2 },
    ]);
    render(<FindingsCenter {...props} />);
    expect(await screen.findByText(CHANGE.summary)).toBeVisible();
    expect(fetchIncidentWatchTimeline).toHaveBeenCalledWith(
      WATCH.watch_id,
      expect.any(AbortSignal),
      { unreadOnly: true },
    );
    expect(screen.getByText(/Showing 1 of 2 unread changes/)).toBeVisible();
  });

  it('rejects a malformed cached source instead of breaking the workspace', async () => {
    window.localStorage.setItem(
      'disaster-monitor:pwa:watch-findings:v1',
      JSON.stringify({
        schemaVersion: 1,
        cachedAt: WATCH.updated_at,
        value: { watches: [WATCH], changes: [{ ...CHANGE, source_ids: [{}] }] },
      }),
    );
    vi.mocked(fetchIncidentWatches).mockRejectedValueOnce(
      new Error('Watches unavailable'),
    );
    render(<FindingsCenter {...props} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Watches unavailable');
    expect(screen.queryByText(CHANGE.summary)).not.toBeInTheDocument();
  });

  it('keeps confirmed changes read when a refresh falls back to the snapshot', async () => {
    const user = userEvent.setup();
    const { rerender } = render(<FindingsCenter {...props} />);
    const mark = await screen.findByRole('button', {
      name: 'Mark New exact event read',
    });
    const key = 'disaster-monitor:pwa:watch-findings:v1';
    const cachedAt = JSON.parse(window.localStorage.getItem(key)!).cachedAt;
    mark.focus();
    await user.keyboard('{Enter}');
    expect(screen.getByRole('heading', { name: 'Findings' })).toHaveFocus();
    vi.mocked(fetchIncidentWatches).mockRejectedValueOnce(new Error('Unavailable'));
    rerender(<FindingsCenter {...props} refreshToken={1} />);
    expect(await screen.findByText(/stale findings cached/)).toBeInTheDocument();
    expect(screen.queryByText(CHANGE.summary)).not.toBeInTheDocument();
    expect(screen.getByText(/Vietnam.*Degraded/i)).toBeInTheDocument();
    expect(JSON.parse(window.localStorage.getItem(key)!)).toMatchObject({
      cachedAt,
      value: { watches: [{ unread_change_count: 0 }], changes: [] },
    });
  });

  it('keeps partial timeline warnings when offline instead of reporting no matches', async () => {
    const user = userEvent.setup();
    vi.mocked(fetchIncidentWatches)
      .mockResolvedValueOnce([{ ...WATCH, coverage_state: null }])
      .mockRejectedValueOnce(new Error('Offline'));
    vi.mocked(fetchIncidentWatchTimeline).mockRejectedValueOnce(
      new Error('Timeline unavailable'),
    );
    render(<FindingsCenter {...props} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Timeline unavailable');
    await user.click(screen.getByRole('button', { name: 'Refresh findings' }));
    expect(await screen.findByText(/stale findings cached/)).toBeInTheDocument();
    expect(screen.queryByText(/No current findings/)).not.toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent(
      /Some watch findings are unavailable/,
    );
  });

  it('does not remove a finding on an acknowledgement for another watch', async () => {
    const user = userEvent.setup();
    vi.mocked(markIncidentWatchTimelineRead).mockResolvedValueOnce({
      watch_id: 'different',
      marked_read_count: 1,
      unread_change_count: 0,
    });
    render(<FindingsCenter {...props} />);
    await user.click(
      await screen.findByRole('button', { name: 'Mark New exact event read' }),
    );
    expect(screen.getByText(CHANGE.summary)).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent(/confirm/i);
  });
});
