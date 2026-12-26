import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { useDiscoveryScan } from '@/features/incidents/hooks/useDiscoveryScan';
import type { DiscoveryScanResponse } from '@/shared/api/generated/assistant';
import { HttpResponseError } from '@/shared/api/http';

const clients = vi.hoisted(() => ({ fetch: vi.fn(), start: vi.fn(), resume: vi.fn() }));
vi.mock('@/features/incidents/api/discoveryClient', async (importOriginal) => ({
  ...(await importOriginal<
    typeof import('@/features/incidents/api/discoveryClient')
  >()),
  fetchDiscoveryScan: clients.fetch,
  requestDiscoveryScan: clients.start,
  continueDiscoveryScan: clients.resume,
}));
const scan = {
  scan_id: '11111111-1111-4111-8111-111111111111',
  reporting_days: 30,
  status: 'completed',
  snapshot: { incidents: [] },
} as unknown as DiscoveryScanResponse;
afterEach(() => {
  cleanup();
  vi.resetAllMocks();
  vi.useRealTimers();
  window.history.replaceState(null, '', '/');
});

it('restores an explicitly referenced retained scan without starting acquisition', async () => {
  window.history.replaceState(null, '', `/?scan=${scan.scan_id}`);
  clients.fetch.mockResolvedValue(scan);
  const { result } = renderHook(() => useDiscoveryScan());
  await waitFor(() => expect(result.current.run?.scan_id).toBe(scan.scan_id));
  expect(result.current.days).toBe(30);
  expect(clients.start).not.toHaveBeenCalled();
});

it('does not let a late restored scan replace a newly requested scan', async () => {
  window.history.replaceState(null, '', `/?scan=${scan.scan_id}`);
  let finish!: (value: DiscoveryScanResponse) => void;
  clients.fetch.mockReturnValue(
    new Promise((resolve) => {
      finish = resolve;
    }),
  );
  const next = { ...scan, scan_id: '22222222-2222-4222-8222-222222222222' };
  clients.start.mockResolvedValue(next);
  const { result } = renderHook(() => useDiscoveryScan());
  await act(() => result.current.start());
  await act(async () => {
    finish(scan);
  });
  expect(result.current.run?.scan_id).toBe(next.scan_id);
  expect(new URLSearchParams(window.location.search).get('scan')).toBe(next.scan_id);
});

it('finds a named event inside a regional report passage', async () => {
  clients.start.mockResolvedValue({
    ...scan,
    snapshot: {
      incidents: [
        {
          event_id: 'named-storm',
          location: 'Western coast',
          disaster: 'tropical_cyclone',
          source: { title: 'Regional situation update', publisher: 'Agency' },
          discovery_reports: [{ mention_excerpt: 'Hurricane Arlen damaged homes.' }],
        },
      ],
    },
  });
  const { result } = renderHook(() => useDiscoveryScan());
  await act(() => result.current.start());
  act(() => result.current.setSearch('Arlen'));
  expect(result.current.snapshot?.incidents.map((i) => i.event_id)).toEqual([
    'named-storm',
  ]);
});

it.each([
  new DOMException('signal timed out', 'TimeoutError'),
  new TypeError('Failed to fetch'),
  new SyntaxError('Unexpected end of JSON input'),
  new Error('Discovery returned results for a different scan.'),
  new HttpResponseError('Gateway timeout', 504),
  new HttpResponseError('Bad gateway', 502),
])(
  'reads saved status after a lost Continue response without repeating the mutation (%s)',
  async (error) => {
    window.history.replaceState(null, '', `/?scan=${scan.scan_id}`);
    const retained = { ...scan, status: 'incomplete' };
    const running = { ...scan, status: 'running' };
    clients.fetch.mockResolvedValueOnce(retained).mockResolvedValue(running);
    clients.resume.mockRejectedValue(error);
    const { result } = renderHook(() => useDiscoveryScan());
    await waitFor(() => expect(result.current.run?.status).toBe('incomplete'));
    await act(() => result.current.continueCollection());
    expect(result.current.run?.status).toBe('running');
    expect(result.current.error).toBeUndefined();
    expect(clients.resume.mock.calls[0][2]).toBe(retained);
    expect(clients.fetch.mock.calls[1][2]).toBe(retained);
    expect(clients.resume).toHaveBeenCalledOnce();
    expect(clients.fetch).toHaveBeenCalledTimes(2);
    expect(clients.fetch.mock.calls[1][1]).not.toBe(clients.resume.mock.calls[0][1]);
    expect(clients.start).not.toHaveBeenCalled();
  },
);

it.each([
  new DOMException('signal timed out', 'TimeoutError'),
  new TypeError('Failed to fetch'),
  new SyntaxError('Unexpected end of JSON input'),
  new Error('Discovery returned results for a different scan.'),
])('offers a read-only retry when Continue is unconfirmed (%s)', async (failure) => {
  window.history.replaceState(null, '', `/?scan=${scan.scan_id}`);
  const retained = {
    ...scan,
    status: 'incomplete',
    finished_at: '2026-08-06T01:00:00Z',
  };
  clients.fetch
    .mockResolvedValueOnce(retained)
    .mockResolvedValueOnce(retained)
    .mockResolvedValueOnce(scan);
  clients.resume.mockRejectedValue(failure);
  const { result } = renderHook(() => useDiscoveryScan());
  await waitFor(() => expect(result.current.run).toBe(retained));
  act(() => {
    result.current.setSearch('Riverton');
    result.current.setHazard('flood');
  });
  await act(() => result.current.continueCollection());
  expect(result.current.run).toBe(retained);
  expect(result.current.error).toMatch(/could not confirm/i);
  expect(result.current.restoreStatus).toBe('failed');
  await act(() => result.current.retryRestore());
  expect(result.current.run).toBe(scan);
  expect(result.current.error).toBeUndefined();
  expect(result.current.search).toBe('Riverton');
  expect(result.current.hazard).toBe('flood');
  expect(clients.resume).toHaveBeenCalledOnce();
  expect(clients.fetch).toHaveBeenCalledTimes(3);
});

it('keeps the gateway error when a status read cannot confirm continuation', async () => {
  window.history.replaceState(null, '', `/?scan=${scan.scan_id}`);
  const retained = { ...scan, status: 'incomplete' };
  clients.fetch.mockResolvedValue(retained);
  clients.resume.mockRejectedValue(new HttpResponseError('Gateway timeout', 504));
  const { result } = renderHook(() => useDiscoveryScan());
  await waitFor(() => expect(result.current.run?.status).toBe('incomplete'));
  await act(() => result.current.continueCollection());
  expect(clients.fetch).toHaveBeenCalledTimes(2);
  expect(clients.resume).toHaveBeenCalledOnce();
  expect(result.current.run).toBe(retained);
  expect(result.current.error).toBe('Gateway timeout');
});

it('keeps a definite Continue rejection visible without a recovery request', async () => {
  window.history.replaceState(null, '', `/?scan=${scan.scan_id}`);
  clients.fetch.mockResolvedValue({ ...scan, status: 'incomplete' });
  clients.resume.mockRejectedValue(
    new HttpResponseError('Storage capacity reached.', 507),
  );
  const { result } = renderHook(() => useDiscoveryScan());
  await waitFor(() => expect(result.current.run?.status).toBe('incomplete'));
  await act(() => result.current.continueCollection());
  expect(result.current.error).toBe('Storage capacity reached.');
  expect(clients.fetch).toHaveBeenCalledOnce();
  expect(clients.resume).toHaveBeenCalledOnce();
});

it('does not restore a cleared scan when a continuation status read arrives late', async () => {
  window.history.replaceState(null, '', `/?scan=${scan.scan_id}`);
  let finish!: (value: DiscoveryScanResponse) => void;
  clients.fetch
    .mockResolvedValueOnce({ ...scan, status: 'incomplete' })
    .mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
  clients.resume.mockRejectedValue(
    new DOMException('signal timed out', 'TimeoutError'),
  );
  const { result } = renderHook(() => useDiscoveryScan());
  await waitFor(() => expect(result.current.run?.status).toBe('incomplete'));
  let continuing!: Promise<void>;
  await act(async () => {
    continuing = result.current.continueCollection();
  });
  await waitFor(() => expect(clients.fetch).toHaveBeenCalledTimes(2));
  act(() => result.current.clear());
  await act(async () => {
    finish({ ...scan, status: 'running' });
    await continuing;
  });
  expect(result.current.run).toBeUndefined();
  expect(new URLSearchParams(window.location.search).has('scan')).toBe(false);
});

it('clears a polling error and filters when returning to provider catalogs', async () => {
  vi.useFakeTimers();
  window.history.replaceState(null, '', `/?scan=${scan.scan_id}`);
  clients.fetch
    .mockResolvedValueOnce({ ...scan, status: 'running' })
    .mockRejectedValueOnce(new Error('Status temporarily unavailable.'));
  const { result } = renderHook(() => useDiscoveryScan());
  await act(async () => {});
  act(() => {
    result.current.setSearch('Floods');
    result.current.setHazard('flood');
  });
  await act(() => vi.advanceTimersByTimeAsync(500));
  expect(result.current.error).toContain('Status temporarily unavailable.');

  act(() => result.current.clear());
  await act(() => vi.advanceTimersByTimeAsync(2_000));
  expect(result.current.run).toBeUndefined();
  expect(result.current.error).toBeUndefined();
  expect(result.current.search).toBe('');
  expect(result.current.hazard).toBeUndefined();
  expect(clients.fetch).toHaveBeenCalledTimes(2);
});

it('cancels a superseded poll and resumes the retained scan after a failed request', async () => {
  vi.useFakeTimers();
  window.history.replaceState(null, '', `/?scan=${scan.scan_id}`);
  const running = { ...scan, status: 'running' as const };
  let finishPoll!: (value: DiscoveryScanResponse) => void;
  clients.fetch
    .mockResolvedValueOnce(running)
    .mockReturnValueOnce(
      new Promise((resolve) => {
        finishPoll = resolve;
      }),
    )
    .mockResolvedValueOnce(scan);
  clients.start.mockRejectedValueOnce(new Error('New scan was rejected.'));
  const { result } = renderHook(() => useDiscoveryScan());
  await act(async () => {});
  await act(() => vi.advanceTimersByTimeAsync(500));
  expect(clients.fetch.mock.calls[1][2]).toBe(running);
  const stalePollSignal: AbortSignal = clients.fetch.mock.calls[1][1];

  await act(() => result.current.start());
  expect(stalePollSignal.aborted).toBe(true);
  await act(async () => finishPoll(scan));
  expect(result.current.run?.status).toBe('running');
  expect(result.current.error).toBe('New scan was rejected.');

  await act(() => vi.advanceTimersByTimeAsync(500));
  expect(clients.fetch).toHaveBeenCalledTimes(3);
  expect(result.current.run?.status).toBe('completed');
  expect(result.current.error).toBe('New scan was rejected.');
});

it.each(['Second Daily', 'river closures', 'Quảng Ngãi', 'vietnam', 'VNM'])(
  'finds an event by its country, reporting source or location (%s)',
  async (term) => {
    clients.start.mockResolvedValue({
      ...scan,
      snapshot: {
        incidents: [
          {
            event_id: 'flood',
            location: 'Central coast',
            country: { name: 'Vietnam', code: 'VNM' },
            disaster: 'flood',
            source: { title: 'Regional update', publisher: 'First Daily' },
            discovery_reports: [
              {
                source: { title: 'River closures reported', publisher: 'Second Daily' },
                location: 'Quảng Ngãi',
              },
            ],
          },
        ],
      },
    });
    const { result } = renderHook(() => useDiscoveryScan());
    await act(() => result.current.start());
    act(() => result.current.setSearch(term));
    expect(result.current.snapshot?.incidents.map((i) => i.event_id)).toEqual([
      'flood',
    ]);
  },
);

it('retains the active search and hazard when continuing the same collection', async () => {
  const retained = { ...scan, status: 'incomplete' };
  clients.start
    .mockResolvedValueOnce(retained)
    .mockResolvedValueOnce({ ...scan, scan_id: 'new' });
  clients.resume.mockResolvedValueOnce({ ...retained, status: 'running' });
  const { result } = renderHook(() => useDiscoveryScan());
  await act(() => result.current.start());
  act(() => {
    result.current.setSearch('Central coast');
    result.current.setHazard('wildfire');
  });
  await act(() => result.current.continueCollection());
  expect(result.current.search).toBe('Central coast');
  expect(result.current.hazard).toBe('wildfire');
  await act(() => result.current.start());
  expect(result.current.search).toBe('');
  expect(result.current.hazard).toBeUndefined();
});

it('explains a broken scan link without requesting another scan', async () => {
  window.history.replaceState(null, '', '/?scan=broken');
  const { result } = renderHook(() => useDiscoveryScan());
  await waitFor(() => expect(result.current.error).toMatch(/could not be restored/i));
  expect(clients.fetch).not.toHaveBeenCalled();
  expect(clients.start).not.toHaveBeenCalled();
});

function traverse(url: string) {
  act(() => {
    window.history.replaceState(null, '', url);
    window.dispatchEvent(new PopStateEvent('popstate'));
  });
}

it('follows scan history without refreshing the same scan or losing its filters', async () => {
  clients.start.mockResolvedValue(scan);
  const next = {
    ...scan,
    scan_id: '22222222-2222-4222-8222-222222222222',
    reporting_days: 7,
  };
  clients.fetch.mockResolvedValueOnce(next).mockResolvedValueOnce(scan);
  const { result } = renderHook(() => useDiscoveryScan());
  await act(() => result.current.start());
  act(() => result.current.setSearch('Flood'));
  traverse('/?w=faq&scan=' + scan.scan_id);
  expect(result.current.search).toBe('Flood');
  expect(clients.fetch).not.toHaveBeenCalled();
  traverse('/?scan=' + next.scan_id);
  expect(result.current.run).toBeUndefined();
  await waitFor(() => expect(result.current.run?.scan_id).toBe(next.scan_id));
  expect(result.current.search).toBe('');
  expect(result.current.days).toBe(7);
  traverse('/?w=faq');
  expect(result.current.run).toBeUndefined();
  traverse('/?scan=' + scan.scan_id);
  await waitFor(() => expect(result.current.run?.scan_id).toBe(scan.scan_id));
  expect(clients.fetch).toHaveBeenCalledTimes(2);
});

it('aborts an outstanding restore on traversal to the catalog and ignores late data', async () => {
  let finish!: (value: DiscoveryScanResponse) => void;
  clients.fetch.mockReturnValueOnce(
    new Promise((resolve) => {
      finish = resolve;
    }),
  );
  const { result } = renderHook(() => useDiscoveryScan());
  traverse('/?scan=' + scan.scan_id);
  expect(result.current.restoreStatus).toBe('loading');
  traverse('/?w=faq');
  expect(clients.fetch.mock.calls[0][1].aborted).toBe(true);
  await act(async () => finish(scan));
  expect(result.current.run).toBeUndefined();
  expect(result.current.restoreStatus).toBeUndefined();
});

it('retries the retained scan read without starting new acquisition', async () => {
  window.history.replaceState(null, '', '/?scan=' + scan.scan_id);
  clients.fetch
    .mockRejectedValueOnce(new TypeError('offline'))
    .mockResolvedValueOnce(scan);
  const { result } = renderHook(() => useDiscoveryScan());
  await waitFor(() => expect(result.current.error).toBeDefined());
  expect(result.current.restoreStatus).toBe('failed');
  await act(() => result.current.retryRestore());
  expect(result.current.run?.scan_id).toBe(scan.scan_id);
  expect(result.current.error).toBeUndefined();
  expect(clients.start).not.toHaveBeenCalled();
});

it('offers a read-only retry after both Continue and the status read fail', async () => {
  window.history.replaceState(null, '', `/?scan=${scan.scan_id}`);
  const retained = { ...scan, status: 'incomplete' };
  clients.fetch
    .mockResolvedValueOnce(retained)
    .mockRejectedValueOnce(new HttpResponseError('Unavailable', 503))
    .mockRejectedValueOnce(new TypeError('Offline'))
    .mockResolvedValueOnce(scan);
  clients.resume.mockRejectedValue(new HttpResponseError('Gateway timeout', 504));
  const { result } = renderHook(() => useDiscoveryScan());
  await waitFor(() => expect(result.current.run).toBe(retained));
  act(() => result.current.setSearch('Cần Thơ'));
  await act(() => result.current.continueCollection());
  expect(result.current.restoreStatus).toBe('failed');
  await act(() => result.current.retryRestore());
  expect(result.current.run).toBe(retained);
  expect(result.current.restoreStatus).toBe('failed');
  await act(() => result.current.retryRestore());
  expect(result.current.run).toBe(scan);
  expect(result.current.error).toBeUndefined();
  expect(result.current.search).toBe('Cần Thơ');
  expect(clients.fetch.mock.calls[3][2]).toBe(retained);
  expect(clients.resume).toHaveBeenCalledOnce();
});
