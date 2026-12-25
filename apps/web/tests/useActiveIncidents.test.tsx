import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { fetchActiveIncidents } from '@/features/incidents/api/incidentsClient';
import { useActiveIncidents } from '@/features/incidents/hooks/useActiveIncidents';
import type { ActiveIncidentsSnapshot } from '@/features/incidents/model/activeIncidents';
import { HttpResponseError } from '@/shared/api/http';
import { SPARSE_INCIDENT_RESPONSE } from './fixtures/incidents';

vi.mock('@/features/incidents/api/incidentsClient', () => ({
  fetchActiveIncidents: vi.fn(),
}));

function snapshot(retrievedAt: string): ActiveIncidentsSnapshot {
  return {
    retrieved_at: retrievedAt,
    incidents: [],
    coverage: [],
    warnings: [],
  };
}

describe('useActiveIncidents', () => {
  it('suspends catalog acquisition while another reporting workflow is active', async () => {
    vi.mocked(fetchActiveIncidents).mockResolvedValue(snapshot('catalog'));
    const { result, rerender } = renderHook(
      ({ enabled }) => useActiveIncidents(enabled),
      {
        initialProps: { enabled: false },
      },
    );
    await act(async () => {
      await result.current.refresh();
    });
    expect(fetchActiveIncidents).not.toHaveBeenCalled();
    rerender({ enabled: true });
    await waitFor(() => expect(result.current.snapshot?.retrieved_at).toBe('catalog'));
    expect(fetchActiveIncidents).toHaveBeenCalledOnce();
    rerender({ enabled: false });
    await act(async () => {
      await result.current.refresh();
    });
    expect(fetchActiveIncidents).toHaveBeenCalledOnce();
  });
  afterEach(() => cleanup());
  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
  });

  it('clears a page failure after retrying the same cursor successfully', async () => {
    vi.mocked(fetchActiveIncidents)
      .mockResolvedValueOnce({
        ...snapshot('first'),
        next_cursor: 'next',
        has_more: true,
      })
      .mockRejectedValueOnce(new Error('Page unavailable'))
      .mockResolvedValueOnce({ ...snapshot('second'), has_more: false });
    const { result } = renderHook(() => useActiveIncidents());
    await waitFor(() => expect(result.current.snapshot?.next_cursor).toBe('next'));
    await act(() => result.current.loadMore());
    expect(result.current.error).toBe('Page unavailable');
    expect(result.current.snapshot?.next_cursor).toBe('next');
    await act(() => result.current.loadMore());
    expect(result.current.snapshot?.has_more).toBe(false);
    expect(result.current.error).toBeUndefined();
  });

  it('keeps the current page when a continuation returns its own cursor', async () => {
    const first = { ...snapshot('first'), next_cursor: 'same', has_more: true };
    vi.mocked(fetchActiveIncidents)
      .mockResolvedValueOnce(first)
      .mockResolvedValueOnce({ ...first, total_incident_count: 42 });
    const { result } = renderHook(() => useActiveIncidents());
    await waitFor(() => expect(result.current.snapshot?.next_cursor).toBe('same'));
    await act(() => result.current.loadMore());
    expect(result.current.error).toMatch(/refresh/i);
    expect(result.current.snapshot?.total_incident_count).toBeUndefined();
  });

  it('retains the page on expiry and recovers through explicit refresh', async () => {
    vi.mocked(fetchActiveIncidents)
      .mockResolvedValueOnce({ ...snapshot('first'), next_cursor: 'expired' })
      .mockRejectedValueOnce(new HttpResponseError('Expired snapshot', 410))
      .mockResolvedValueOnce(snapshot('recovered'));
    const { result } = renderHook(() => useActiveIncidents());
    await waitFor(() => expect(result.current.snapshot?.retrieved_at).toBe('first'));
    await act(async () => {
      await result.current.loadMore();
    });
    expect(result.current.error).toContain('Refresh to recover');
    expect(result.current.snapshot?.retrieved_at).toBe('first');
    await act(async () => {
      await result.current.refresh();
    });
    expect(result.current.snapshot?.retrieved_at).toBe('recovered');
  });

  it('loads on first render and exposes an explicit manual refresh', async () => {
    let resolveInitial: ((value: ActiveIncidentsSnapshot) => void) | undefined;
    vi.mocked(fetchActiveIncidents)
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveInitial = resolve;
        }),
      )
      .mockResolvedValueOnce(snapshot('2026-08-20T07:00:00Z'));

    const { result } = renderHook(() => useActiveIncidents());

    expect(result.current.status).toBe('loading');
    expect(result.current.snapshot).toBeUndefined();
    await act(async () => {
      resolveInitial?.(snapshot('2026-08-20T06:00:00Z'));
    });
    await waitFor(() => expect(result.current.status).toBe('success'));
    expect(result.current.snapshot?.retrieved_at).toBe('2026-08-20T06:00:00Z');

    await act(async () => {
      await result.current.refresh();
    });

    expect(fetchActiveIncidents).toHaveBeenCalledTimes(2);
    expect(vi.mocked(fetchActiveIncidents).mock.calls[1][0]?.refresh).toBe(true);
    expect(result.current.snapshot?.retrieved_at).toBe('2026-08-20T07:00:00Z');
  });

  it('reports an initial retrieval failure without fabricating a snapshot', async () => {
    vi.mocked(fetchActiveIncidents).mockRejectedValue(
      new Error('Provider request failed.'),
    );

    const { result } = renderHook(() => useActiveIncidents());

    await waitFor(() => expect(result.current.status).toBe('error'));
    expect(result.current.error).toBe('Provider request failed.');
    expect(result.current.snapshot).toBeUndefined();
  });

  it.each([true, false])(
    'retains loaded pages read-only after an outage (cache present: %s)',
    async (cached) => {
      const first = snapshot('2026-08-20T06:00:00Z');
      vi.mocked(fetchActiveIncidents)
        .mockResolvedValueOnce({ ...first, next_cursor: 'two', has_more: true })
        .mockResolvedValueOnce({
          ...first,
          next_cursor: 'three',
          has_more: true,
          warnings: ['Provisional page two'],
        })
        .mockRejectedValue(new TypeError('offline'));
      const { result } = renderHook(() => useActiveIncidents());
      await waitFor(() => expect(result.current.status).toBe('success'));
      await act(() => result.current.loadMore());
      if (!cached) window.localStorage.clear();
      await act(() => result.current.refresh());
      expect(result.current.status).toBe('offline');
      expect(result.current.snapshot).toMatchObject({
        availability: 'offline-cache',
        warnings: ['Provisional page two'],
      });
      await act(() => result.current.loadMore());
      expect(fetchActiveIncidents).toHaveBeenCalledTimes(3);
      act(() => result.current.setView('historical'));
      await waitFor(() => expect(result.current.status).toBe('error'));
      expect(result.current.snapshot).toBeUndefined();
    },
  );

  it('restores recent results offline even after setting historical dates', async () => {
    const recent = snapshot('2026-08-20T06:00:00Z');
    vi.mocked(fetchActiveIncidents)
      .mockResolvedValueOnce(recent)
      .mockResolvedValueOnce(snapshot('2026-08-19T06:00:00Z'))
      .mockRejectedValue(new TypeError('offline'));
    const { result } = renderHook(() => useActiveIncidents());
    await waitFor(() => expect(result.current.status).toBe('success'));
    act(() => {
      result.current.setView('historical');
      result.current.setOccurrenceStart('2026-08-01T00:00');
      result.current.setOccurrenceEnd('2026-08-02T00:00');
    });
    await waitFor(() =>
      expect(result.current.snapshot?.retrieved_at).toBe('2026-08-19T06:00:00Z'),
    );
    act(() => result.current.setView('recent'));
    await waitFor(() => expect(result.current.status).toBe('offline'));
    expect(result.current.snapshot?.retrieved_at).toBe(recent.retrieved_at);
    expect(result.current.occurrenceStart).toBe('2026-08-01T00:00');
  });

  it.each([
    ['2026-08-01T00:00', '', 'end time'],
    ['', '2026-08-02T00:00', 'start time'],
    ['2026-08-03T00:00', '2026-08-02T00:00', 'before'],
    ['2025-08-01T00:00', '2026-08-02T00:01', '366 days'],
  ])('pauses invalid historical requests for %s to %s', async (start, end, hint) => {
    vi.mocked(fetchActiveIncidents).mockResolvedValue(snapshot('recent'));
    const { result } = renderHook(() => useActiveIncidents());
    await waitFor(() => expect(result.current.status).toBe('success'));
    act(() => {
      result.current.setView('historical');
      result.current.setOccurrenceStart(start);
      result.current.setOccurrenceEnd(end);
    });
    await act(() => result.current.refresh());
    expect(fetchActiveIncidents).toHaveBeenCalledOnce();
    expect(result.current.snapshot).toBeUndefined();
    expect(result.current.status).toBe('invalid');
    expect(result.current.error).toContain(hint);
    act(() => {
      result.current.setOccurrenceStart('2025-08-01T00:00');
      result.current.setOccurrenceEnd('2026-08-02T00:00');
    });
    await waitFor(() => expect(result.current.status).toBe('success'));
    expect(fetchActiveIncidents).toHaveBeenCalledTimes(2);
    expect(fetchActiveIncidents).toHaveBeenLastCalledWith(
      expect.objectContaining({
        occurrenceStart: '2025-08-01T00:00:00.000Z',
        occurrenceEnd: '2026-08-02T00:00:00.000Z',
      }),
    );
  });

  it('falls back to an explicitly stale read-only snapshot', async () => {
    window.localStorage.setItem(
      'disaster-monitor:last-snapshot:v1:recent:all:',
      JSON.stringify(snapshot('2026-08-20T06:00:00Z')),
    );
    vi.mocked(fetchActiveIncidents).mockRejectedValue(new TypeError('offline'));

    const { result } = renderHook(() => useActiveIncidents());

    await waitFor(() => expect(result.current.status).toBe('offline'));
    expect(result.current.snapshot?.availability).toBe('offline-cache');
    expect(result.current.error).toContain('stale');
  });

  it('normalizes schema-valid sparse snapshots restored from local storage', async () => {
    const retrievedAt = SPARSE_INCIDENT_RESPONSE.source.retrieved_at;
    window.localStorage.setItem(
      'disaster-monitor:last-snapshot:v1:recent:all:',
      JSON.stringify({
        retrieved_at: retrievedAt,
        cached_at: retrievedAt,
        incidents: [SPARSE_INCIDENT_RESPONSE],
      }),
    );
    vi.mocked(fetchActiveIncidents).mockRejectedValue(new TypeError('offline'));
    const { result } = renderHook(() => useActiveIncidents());

    await waitFor(() => expect(result.current.status).toBe('offline'));
    expect(result.current.snapshot).toMatchObject({
      availability: 'offline-cache',
      cached_at: retrievedAt,
      coverage: [],
      warnings: [],
      incidents: [
        { country: null, geometry: null, measurements: [], provider_ids: [] },
      ],
    });
  });

  it('does not merge a late page into a different query', async () => {
    let resolvePage: ((value: ActiveIncidentsSnapshot) => void) | undefined;
    vi.mocked(fetchActiveIncidents)
      .mockResolvedValueOnce({ ...snapshot('old'), next_cursor: 'next' })
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolvePage = resolve;
        }),
      )
      .mockResolvedValueOnce(snapshot('new'));
    const { result } = renderHook(() => useActiveIncidents());
    await waitFor(() => expect(result.current.snapshot?.retrieved_at).toBe('old'));
    let pending: Promise<void> | undefined;
    act(() => {
      pending = result.current.loadMore();
      result.current.setView('ongoing');
    });
    await waitFor(() => expect(result.current.snapshot?.retrieved_at).toBe('new'));
    await act(async () => {
      resolvePage?.({
        ...snapshot('late-old-page'),
        incidents: [
          { event_id: 'stale-event' } as ActiveIncidentsSnapshot['incidents'][number],
        ],
      });
      await pending;
    });
    expect(result.current.snapshot?.retrieved_at).toBe('new');
    expect(result.current.snapshot?.incidents).toEqual([]);
  });

  it('preserves warnings and historical limitations from every loaded page once', async () => {
    vi.mocked(fetchActiveIncidents)
      .mockResolvedValueOnce({
        ...snapshot('first'),
        next_cursor: 'two',
        warnings: ['Partial coverage'],
        historical_limitations: ['Limited archive'],
      })
      .mockResolvedValueOnce({
        ...snapshot('second'),
        warnings: ['Partial coverage', 'Provisional reports'],
        historical_limitations: ['Limited archive', 'Records missing'],
      });
    const { result } = renderHook(() => useActiveIncidents());
    await waitFor(() => expect(result.current.snapshot?.next_cursor).toBe('two'));
    await act(() => result.current.loadMore());
    expect(result.current.snapshot?.warnings).toEqual([
      'Partial coverage',
      'Provisional reports',
    ]);
    expect(result.current.snapshot?.historical_limitations).toEqual([
      'Limited archive',
      'Records missing',
    ]);
  });

  it('retains distinct sources with the same event id across pages', async () => {
    const incident = (sourceId: string) =>
      ({
        event_id: 'shared-event',
        source: { source_id: sourceId },
      }) as ActiveIncidentsSnapshot['incidents'][number];
    vi.mocked(fetchActiveIncidents)
      .mockResolvedValueOnce({
        ...snapshot('first'),
        snapshot_version: 'v1',
        next_cursor: 'page-2',
        incidents: [incident('source-a')],
      })
      .mockResolvedValueOnce({
        ...snapshot('second'),
        snapshot_version: 'v1',
        incidents: [incident('source-b'), incident('source-b')],
      });
    const { result } = renderHook(() => useActiveIncidents());
    await waitFor(() => expect(result.current.snapshot?.retrieved_at).toBe('first'));
    await act(async () => {
      await result.current.loadMore();
    });
    expect(
      result.current.snapshot?.incidents.map((item) => item.source.source_id),
    ).toEqual(['source-a', 'source-b']);
  });
});
