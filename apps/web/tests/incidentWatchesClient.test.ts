import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  createIncidentWatch,
  fetchIncidentWatches,
  fetchIncidentWatchTimeline,
  markIncidentWatchTimelineRead,
} from '@/features/operations/api/incidentWatches';

describe('incident watches client', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('keeps the default timeline and opts in to unread entries for activity', async () => {
    const fetchMock = vi.fn().mockImplementation(async () => Response.json([]));
    vi.stubGlobal('fetch', fetchMock);
    await fetchIncidentWatchTimeline('watch:1');
    await fetchIncidentWatchTimeline('watch:1', undefined, { unreadOnly: true });
    await fetchIncidentWatchTimeline('watch:1', undefined, {
      unreadOnly: true,
      limit: 500,
    });
    expect(
      fetchMock.mock.calls.map(([url]) => new URL(url, 'http://local').search),
    ).toEqual(['', '?unread_only=true', '?unread_only=true&limit=500']);
  });

  it('rejects malformed watch lists and timelines while allowing a later retry', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json([null]))
      .mockResolvedValueOnce(Response.json({ changes: [] }))
      .mockResolvedValueOnce(Response.json([]));
    vi.stubGlobal('fetch', fetchMock);
    await expect(fetchIncidentWatches()).rejects.toThrow(/watch/i);
    await expect(fetchIncidentWatchTimeline('watch:1')).rejects.toThrow(/timeline/i);
    await expect(fetchIncidentWatchTimeline('watch:1')).resolves.toEqual([]);
  });

  it('keeps timeline records scoped to the requested watch', async () => {
    const entry = {
      watch_id: 'watch:2',
      change_id: 'c1',
      kind: 'coverage_changed',
      summary: 'Coverage',
      detail: 'Source checked',
      created_at: '2026-12-01T10:00:00Z',
      read_at: null,
      source_ids: [],
      observation_id: 'obs',
      previous_observation_id: null,
      before_hash: null,
      after_hash: null,
      incident: null,
    };
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(async () => Response.json([entry])),
    );
    await expect(fetchIncidentWatchTimeline('watch:1')).rejects.toThrow(/timeline/i);
    await expect(fetchIncidentWatchTimeline('watch:2')).resolves.toEqual([entry]);
  });

  it('uses typed local watch endpoints', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response('[]', {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            watch_id: 'incident-watch:1',
            disaster: 'flood',
            scope: {
              kind: 'worldwide',
              country_code: null,
              country_name: null,
            },
            enabled: true,
            refresh_interval_seconds: 900,
            created_at: '2026-08-31T08:00:00Z',
            updated_at: '2026-08-31T08:00:00Z',
            next_refresh_at: '2026-08-31T08:00:00Z',
            last_checked_at: null,
            coverage_state: null,
            unread_change_count: 0,
          }),
          { status: 201, headers: { 'Content-Type': 'application/json' } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            watch_id: 'incident-watch:1',
            marked_read_count: 1,
            unread_change_count: 0,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      );
    vi.stubGlobal('fetch', fetchMock);

    await fetchIncidentWatches();
    await createIncidentWatch({
      disaster: 'flood',
      scope: { kind: 'worldwide' },
      refresh_interval_seconds: 900,
    });
    await markIncidentWatchTimelineRead('incident-watch:1', ['change:1']);

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      expect.stringMatching(/\/incident-watches$/),
      expect.objectContaining({ signal: undefined }),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      expect.stringMatching(/\/incident-watches$/),
      expect.objectContaining({ method: 'POST' }),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      expect.stringMatching(/\/incident-watches\/incident-watch%3A1\/timeline\/read$/),
      expect.objectContaining({ method: 'POST' }),
    );
  });
});
