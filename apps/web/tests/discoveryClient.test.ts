import { afterEach, expect, it, vi } from 'vitest';
import {
  fetchDiscoveryScan,
  continueDiscoveryScan,
  reprocessDiscoveryScan,
  requestDiscoveryScan,
} from '@/features/incidents/api/discoveryClient';
import { SPARSE_INCIDENT_RESPONSE } from './fixtures/incidents';

afterEach(() => vi.unstubAllGlobals());

const run = {
  scan_id: '00000000-0000-4000-8000-000000000001',
  reporting_days: 7,
  interval_start: '2026-10-10T12:00:00Z',
  interval_end: '2026-10-17T12:00:00Z',
  status: 'completed',
  finished_at: '2026-10-17T12:01:00Z',
  issues: [],
  truncated: false,
  reports_seen: 0,
  unknown_publication_count: 0,
  unlocated_count: 0,
  successful_operations: 7,
  failed_operations: 0,
  snapshot: {
    retrieved_at: '2026-10-17T12:00:00Z',
    incidents: [],
    coverage: [],
    warnings: [],
  },
};

it.each([1, 3, 7, 14, 30] as const)(
  'sends the %s-day reporting choice and retains server interval',
  async (days) => {
    const fetcher = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          ...run,
          reporting_days: days,
          interval_start: new Date(
            Date.parse(run.interval_end) - days * 86_400_000,
          ).toISOString(),
        }),
      ),
    );
    vi.stubGlobal('fetch', fetcher);
    const result = await requestDiscoveryScan(days);
    expect(JSON.parse(fetcher.mock.calls[0][1].body)).toEqual({ reporting_days: days });
    expect(result.interval_end).toBe(run.interval_end);
  },
);

it('rejects invalid scan transport rather than presenting successful empty results', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}')));
  await expect(fetchDiscoveryScan(run.scan_id)).rejects.toThrow(
    'invalid scan response',
  );
});

it('rejects a shifted or inconsistent reporting interval', async () => {
  vi.stubGlobal(
    'fetch',
    vi
      .fn()
      .mockResolvedValue(
        new Response(JSON.stringify({ ...run, interval_start: run.interval_end })),
      ),
  );
  await expect(fetchDiscoveryScan(run.scan_id)).rejects.toThrow(
    'invalid reporting interval',
  );
});

it('rejects a fixed reporting interval outside the supported choices', async () => {
  const invalid = { ...run, reporting_days: 5, interval_start: '2026-10-12T12:00:00Z' };
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(new Response(JSON.stringify(invalid))),
  );
  await expect(fetchDiscoveryScan(run.scan_id)).rejects.toThrow(
    'invalid reporting interval',
  );
});

it('supplies view defaults for retained discovery incidents', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          ...run,
          snapshot: {
            retrieved_at: run.interval_end,
            incidents: [
              {
                ...SPARSE_INCIDENT_RESPONSE,
                event_id: `discovery:${run.scan_id}:discovery:flood`,
              },
            ],
          },
        }),
      ),
    ),
  );
  const result = await fetchDiscoveryScan(run.scan_id);
  expect(result.snapshot.incidents?.[0]).toMatchObject({
    country: null,
    geometry: null,
    measurements: [],
    provider_ids: [],
  });
});

it('requests source details on selection when restoring a retained result index', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify(run)));
  vi.stubGlobal('fetch', fetcher);
  await fetchDiscoveryScan(run.scan_id);
  const url = new URL(fetcher.mock.calls[0][0]);
  expect(url.pathname).toBe(`/api/v1/discovery-scans/${run.scan_id}`);
  expect(url.searchParams.get('reporting_detail')).toBe('on_selection');
});

it.each([fetchDiscoveryScan, continueDiscoveryScan])(
  'rejects another scan when reading or continuing a saved scan',
  async (request) => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(run)));
    await expect(request('00000000-0000-4000-8000-000000000002')).rejects.toThrow(
      /different scan/,
    );
  },
);

it('rejects a snapshot from another scan', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(
      Response.json({
        ...run,
        snapshot: { ...run.snapshot, snapshot_version: 'another-scan' },
      }),
    ),
  );
  await expect(fetchDiscoveryScan(run.scan_id)).rejects.toThrow(/different scan/);
});

it('requires the selected reporting duration even for internally consistent results', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(run)));
  await expect(requestDiscoveryScan(30)).rejects.toThrow(/reporting interval/);
});

const reassessed = {
  ...run,
  scan_id: '00000000-0000-4000-8000-000000000002',
  reprocessed_from: run.scan_id,
};
it.each([
  { ...reassessed, reprocessed_from: null },
  { ...reassessed, reprocessed_from: '00000000-0000-4000-8000-000000000003' },
  { ...reassessed, scan_id: run.scan_id },
  {
    ...reassessed,
    interval_start: '2026-10-11T12:00:00Z',
    interval_end: '2026-10-18T12:00:00Z',
  },
])('rejects a reassessment for unrelated retained evidence %#', async (response) => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(new Response(JSON.stringify(response))),
  );
  await expect(reprocessDiscoveryScan(run)).rejects.toThrow(/original scan/);
});

it('accepts a second reassessment linked to the original collection', async () => {
  const next = { ...reassessed, scan_id: '00000000-0000-4000-8000-000000000003' };
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify(next)));
  vi.stubGlobal('fetch', fetcher);
  expect((await reprocessDiscoveryScan(reassessed)).scan_id).toBe(next.scan_id);
  expect(new URL(fetcher.mock.calls[0][0]).pathname).toBe(
    '/api/v1/discovery-scans/' + reassessed.scan_id + '/reprocess',
  );
});

it('rejects a newly started scan that cannot be restored by its identifier', async () => {
  vi.stubGlobal(
    'fetch',
    vi
      .fn()
      .mockResolvedValue(
        new Response(JSON.stringify({ ...run, scan_id: 'not-a-uuid' })),
      ),
  );
  await expect(requestDiscoveryScan(7)).rejects.toThrow(/scan identifier/);
});

it('rejects a calendar overflow even when the normalized interval spans seven days', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(
      Response.json({
        ...run,
        interval_start: '2026-02-29T12:00:00Z',
        interval_end: '2026-03-08T12:00:00Z',
      }),
    ),
  );
  await expect(fetchDiscoveryScan(run.scan_id)).rejects.toThrow(
    /invalid scan response/,
  );
});

it.each([fetchDiscoveryScan, continueDiscoveryScan])(
  'protects the original scan window and lineage on follow-up reads',
  async (request) => {
    const fetcher = vi.fn();
    vi.stubGlobal('fetch', fetcher);
    for (const changed of [
      {
        ...run,
        interval_start: '2026-10-11T12:00:00Z',
        interval_end: '2026-10-18T12:00:00Z',
      },
      { ...run, reprocessed_from: reassessed.scan_id },
    ]) {
      fetcher.mockResolvedValueOnce(Response.json(changed));
      await expect(request(run.scan_id, undefined, run)).rejects.toThrow(
        /original scan/,
      );
    }
    fetcher.mockResolvedValueOnce(
      Response.json({ ...run, interval_start: '2026-10-10T19:00:00+07:00' }),
    );
    expect((await request(run.scan_id, undefined, run)).scan_id).toBe(run.scan_id);
  },
);

it.each([run.scan_id, 'bad-link', ''])(
  'rejects unusable original scan references %s',
  async (original) => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(Response.json({ ...run, reprocessed_from: original })),
    );
    await expect(fetchDiscoveryScan(run.scan_id)).rejects.toThrow(/original scan/);
  },
);

it('does not treat a reassessment as a new collection', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(reassessed)));
  await expect(requestDiscoveryScan(7)).rejects.toThrow(/new scan/);
});

it.each(['incidents', 'observations'])(
  'rejects a different scan inside %s even if the snapshot ID matches',
  async (field) => {
    const incident = {
      ...SPARSE_INCIDENT_RESPONSE,
      event_id: `discovery:${reassessed.scan_id}:discovery:flood`,
    };
    const snapshot = {
      ...run.snapshot,
      snapshot_version: run.scan_id,
      [field]: [incident],
    };
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(Response.json({ ...run, snapshot })),
    );
    await expect(fetchDiscoveryScan(run.scan_id)).rejects.toThrow(/different scan/);
  },
);
