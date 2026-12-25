import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import { afterAll, afterEach, beforeAll, expect, it, vi } from 'vitest';
import { DiscoveryScanControls } from '@/features/incidents/ui/DiscoveryScanControls';
import type { DiscoveryScanResponse } from '@/shared/api/generated/assistant';

const originalShow = Object.getOwnPropertyDescriptor(
  HTMLDialogElement.prototype,
  'showModal',
);
const originalClose = Object.getOwnPropertyDescriptor(
  HTMLDialogElement.prototype,
  'close',
);
beforeAll(() => {
  Object.defineProperty(HTMLDialogElement.prototype, 'showModal', {
    configurable: true,
    value() {
      this.setAttribute('open', '');
    },
  });
  Object.defineProperty(HTMLDialogElement.prototype, 'close', {
    configurable: true,
    value() {
      this.removeAttribute('open');
    },
  });
});
afterAll(() => {
  if (originalShow)
    Object.defineProperty(HTMLDialogElement.prototype, 'showModal', originalShow);
  else Reflect.deleteProperty(HTMLDialogElement.prototype, 'showModal');
  if (originalClose)
    Object.defineProperty(HTMLDialogElement.prototype, 'close', originalClose);
  else Reflect.deleteProperty(HTMLDialogElement.prototype, 'close');
});

const capture = 'b'.repeat(64);
const source = {
  source_id: 'news',
  publisher: 'Local Daily',
  title: 'Road construction account',
  canonical_url: 'https://daily.example/road',
  published_at: null,
  retrieved_at: '2026-10-27T06:00:00Z',
  publication_precision: 'unknown',
};
const item = {
  capture_id: capture,
  source,
  bylines: ['A. Reporter'],
  origin: 'wire:shared',
  original_url: null,
  disaster: null,
  eligibility: 'unknown_publication',
  event_linked: false,
  access_issue: null,
  text_preview: 'A worker died during road work.',
};
const run = {
  scan_id: 'retained-scan',
  status: 'incomplete',
  reports_seen: 1,
  interval_start: '2026-10-20T06:00:00Z',
  interval_end: '2026-10-27T06:00:00Z',
  issues: [],
  unlocated_count: 0,
  snapshot: { incidents: [] },
} as unknown as DiscoveryScanResponse;

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function scanning(pages: number, reports: number) {
  return (
    <DiscoveryScanControls
      days={7}
      onDaysChange={vi.fn()}
      onScan={vi.fn()}
      run={
        {
          ...run,
          status: 'running',
          reports_seen: reports,
          collection: { state: 'collecting', pages_acquired: pages },
        } as DiscoveryScanResponse
      }
    />
  );
}

it('rechecks an empty collected list after more reports arrive for the same scan', async () => {
  const page = (items: (typeof item)[]) =>
    Response.json({
      items,
      version: 'a'.repeat(64),
      offset: 0,
      total: items.length,
      next_offset: null,
      unlinked_only: true,
    });
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(page([]))
    .mockResolvedValueOnce(page([item]));
  vi.stubGlobal('fetch', fetcher);
  const view = render(scanning(1, 0));
  const inspect = () =>
    fireEvent.click(screen.getByText('Inspect collected reporting'));
  inspect();
  await screen.findByText('No retained reports in this selection.');
  fireEvent.click(screen.getByText('Close collected reporting'));
  view.rerender(scanning(1, 1));
  expect(fetcher).toHaveBeenCalledTimes(1);
  inspect();
  expect(await screen.findByText(source.title)).toBeVisible();
  expect(fetcher).toHaveBeenCalledTimes(2);
});

it('flags an older index snapshot without replacing an open search or submitting a draft', async () => {
  const page = () =>
    Response.json({ items: [], query: '', snapshot: 'first', next_cursor: null });
  const fetcher = vi.fn().mockResolvedValueOnce(page()).mockResolvedValueOnce(page());
  vi.stubGlobal('fetch', fetcher);
  const view = render(scanning(0, 0));
  const inspect = () => fireEvent.click(screen.getByText('Inspect indexed reporting'));
  inspect();
  const empty = 'No matching index observations in this scan.';
  await screen.findByText(empty);
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'draft' } });
  view.rerender(scanning(1, 0));
  expect(screen.queryByText(empty)).toBeNull();
  expect(screen.getByText(/scan advanced/i)).toBeVisible();
  expect(fetcher).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByText('Close indexed reporting'));
  inspect();
  await screen.findByText(empty);
  expect(screen.getByRole('searchbox')).toHaveValue('draft');
  expect(new URL(fetcher.mock.calls[1][0]).searchParams.get('query')).toBe('');
  fireEvent.click(screen.getByText('Close indexed reporting'));
  inspect();
  expect(fetcher).toHaveBeenCalledTimes(2);
});

it('opens unclassified collected evidence without requiring a hazard event', async () => {
  const text = 'A worker died when material fell. <script>literal quote</script> 😀';
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          items: [item],
          version: 'a'.repeat(64),
          offset: 0,
          total: 1,
          next_offset: null,
          unlinked_only: true,
        }),
      ),
    )
    .mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          capture_id: capture,
          source,
          bylines: ['A. Reporter'],
          origin: 'wire:shared',
          original_url: null,
          text,
          offset: 0,
          total_characters: Array.from(text).length,
          next_offset: null,
          unavailable_reason: null,
        }),
      ),
    );
  vi.stubGlobal('fetch', fetcher);
  const { container } = render(
    <DiscoveryScanControls
      days={7}
      onDaysChange={vi.fn()}
      onScan={vi.fn()}
      run={run}
    />,
  );
  expect(fetcher).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Inspect collected reporting' }));
  const entry = await screen.findByRole('article', {
    name: 'Road construction account',
  });
  expect(within(entry).getByText(/Publication unknown/)).toBeVisible();
  expect(within(entry).getByText(/Unclassified/)).toBeVisible();
  expect(within(entry).getByText(/A\. Reporter/)).toBeVisible();
  fireEvent.click(
    within(entry).getByRole('button', { name: 'Read retained source text' }),
  );
  await waitFor(() => expect(within(entry).getByText(text)).toBeVisible());
  expect(container.querySelector('script')).toBeNull();
  expect(fetcher.mock.calls[1][0]).toContain(
    `/discovery-scans/retained-scan/reporting/${capture}`,
  );
});

it('continues the report catalog without losing earlier rows', async () => {
  const entries = Array.from({ length: 26 }, (_, index) => ({
    ...item,
    capture_id: index.toString(16).padStart(64, '0'),
    source: { ...source, title: `Account ${index}` },
  }));
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          items: entries.slice(0, 25),
          version: 'a'.repeat(64),
          offset: 0,
          total: 26,
          next_offset: 25,
          unlinked_only: true,
        }),
      ),
    )
    .mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          items: entries.slice(25),
          version: 'a'.repeat(64),
          offset: 25,
          total: 26,
          next_offset: null,
          unlinked_only: true,
        }),
      ),
    );
  vi.stubGlobal('fetch', fetcher);
  render(
    <DiscoveryScanControls
      days={7}
      onDaysChange={vi.fn()}
      onScan={vi.fn()}
      run={run}
    />,
  );
  fireEvent.click(screen.getByRole('button', { name: 'Inspect collected reporting' }));
  await screen.findByRole('article', { name: 'Account 0' });
  const more = screen.getByRole('button', { name: 'Show more collected reports' });
  more.focus();
  fireEvent.click(more);
  expect(await screen.findByRole('article', { name: 'Account 25' })).toHaveFocus();
  expect(screen.getAllByRole('article')).toHaveLength(26);
  expect(screen.getByText('26 of 26 reports loaded.')).toBeVisible();
  expect(fetcher.mock.calls[1][0]).toContain(
    `offset=25&unlinked_only=true&version=${'a'.repeat(64)}`,
  );
});

it('keeps loaded reporting visible after a changed-catalog response and allows reload', async () => {
  const response = {
    items: [item],
    version: 'a'.repeat(64),
    offset: 0,
    total: 2,
    next_offset: 1,
    unlinked_only: true,
  };
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(new Response(JSON.stringify(response)))
    .mockResolvedValueOnce(
      new Response(
        JSON.stringify({ detail: 'Collected reporting changed. Reload the reports.' }),
        { status: 409 },
      ),
    )
    .mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          ...response,
          version: 'c'.repeat(64),
          total: 1,
          next_offset: null,
        }),
      ),
    );
  vi.stubGlobal('fetch', fetcher);
  render(
    <DiscoveryScanControls
      days={7}
      onDaysChange={vi.fn()}
      onScan={vi.fn()}
      run={run}
    />,
  );
  fireEvent.click(screen.getByRole('button', { name: 'Inspect collected reporting' }));
  await screen.findByRole('article', { name: 'Road construction account' });
  const more = screen.getByRole('button', { name: 'Show more collected reports' });
  more.focus();
  fireEvent.click(more);
  expect(await screen.findByRole('alert')).toHaveTextContent(
    'Collected reporting changed',
  );
  expect(screen.getByRole('alert')).toHaveFocus();
  expect(
    screen.getByRole('article', { name: 'Road construction account' }),
  ).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Reload collected reports' }));
  await screen.findByText('1 of 1 reports loaded.');
  expect(screen.queryByRole('alert')).toBeNull();
});

it.each(['button', 'escape'])(
  'retries a stalled collection after closing by %s',
  async (method) => {
    const fetcher = vi
      .fn()
      .mockImplementationOnce(() => new Promise(() => {}))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            items: [item],
            version: 'a'.repeat(64),
            offset: 0,
            total: 1,
            next_offset: null,
            unlinked_only: true,
          }),
        ),
      );
    vi.stubGlobal('fetch', fetcher);
    render(
      <DiscoveryScanControls
        days={7}
        onDaysChange={vi.fn()}
        onScan={vi.fn()}
        run={run}
      />,
    );
    const inspect = () =>
      fireEvent.click(
        screen.getByRole('button', { name: 'Inspect collected reporting' }),
      );
    inspect();
    if (method === 'escape') {
      fireEvent(screen.getByRole('dialog'), new Event('cancel'));
    } else {
      fireEvent.click(
        screen.getByRole('button', { name: 'Close collected reporting' }),
      );
    }
    expect(fetcher.mock.calls[0][1].signal.aborted).toBe(true);
    inspect();
    expect(await screen.findByRole('article', { name: source.title })).toBeVisible();
  },
);

it('shows day-precision collected publications without a local clock time', async () => {
  const dated = {
    ...item,
    eligibility: 'uncertain_publication',
    source: {
      ...source,
      published_at: '2026-10-20T00:00:00Z',
      publication_precision: 'day',
    },
  };
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          items: [dated],
          version: 'a'.repeat(64),
          offset: 0,
          total: 1,
          next_offset: null,
          unlinked_only: true,
        }),
      ),
    ),
  );
  render(
    <DiscoveryScanControls
      days={7}
      onDaysChange={vi.fn()}
      onScan={vi.fn()}
      run={run}
    />,
  );
  fireEvent.click(screen.getByRole('button', { name: 'Inspect collected reporting' }));
  expect(await screen.findByRole('article')).toHaveTextContent(
    'Published: 2026-10-20 (date only)',
  );
});

it.each(['duplicate', 'total'])(
  'keeps the first page when a continuation has a conflicting %s',
  async (fault) => {
    const first = {
      items: [item],
      version: 'a'.repeat(64),
      offset: 0,
      total: 2,
      next_offset: 1,
      unlinked_only: true,
    };
    const second = { ...first, offset: 1, next_offset: fault === 'total' ? 2 : null };
    if (fault === 'total') {
      second.items = [{ ...item, capture_id: 'd'.repeat(64) }];
      second.total = 3;
    }
    vi.stubGlobal(
      'fetch',
      vi
        .fn()
        .mockResolvedValueOnce(new Response(JSON.stringify(first)))
        .mockResolvedValueOnce(new Response(JSON.stringify(second))),
    );
    render(
      <DiscoveryScanControls
        days={7}
        onDaysChange={vi.fn()}
        onScan={vi.fn()}
        run={run}
      />,
    );
    fireEvent.click(
      screen.getByRole('button', { name: 'Inspect collected reporting' }),
    );
    fireEvent.click(
      await screen.findByRole('button', { name: 'Show more collected reports' }),
    );
    expect(await screen.findByRole('alert')).toHaveTextContent(/reload/i);
    expect(screen.getAllByRole('article')).toHaveLength(1);
    expect(screen.getByText('1 of 2 reports loaded.')).toBeVisible();
  },
);

it('keeps text attributed to another publisher out of a collected report', async () => {
  const text = 'An unrelated article';
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(
      Response.json({
        items: [item],
        version: 'a'.repeat(64),
        offset: 0,
        total: 1,
        next_offset: null,
        unlinked_only: true,
      }),
    )
    .mockResolvedValueOnce(
      Response.json({
        capture_id: capture,
        source: { ...source, publisher: 'Other paper' },
        bylines: item.bylines,
        origin: item.origin,
        original_url: null,
        text,
        offset: 0,
        total_characters: text.length,
        next_offset: null,
      }),
    );
  vi.stubGlobal('fetch', fetcher);
  render(
    <DiscoveryScanControls
      days={7}
      onDaysChange={vi.fn()}
      onScan={vi.fn()}
      run={run}
    />,
  );
  fireEvent.click(screen.getByText('Inspect collected reporting'));
  fireEvent.click(await screen.findByText('Read retained source text'));
  expect(await screen.findByRole('alert')).toHaveTextContent(/does not match/i);
  expect(screen.queryByText(text)).toBeNull();
});

it.each(['unavailable', 'degraded'] as const)(
  'carries %s scan coverage into both empty evidence dialogs',
  async (state) => {
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({ items: [], query: '', snapshot: 'initial', next_cursor: null }),
      )
      .mockResolvedValueOnce(
        Response.json({
          items: [],
          version: 'a'.repeat(64),
          offset: 0,
          total: 0,
          next_offset: null,
          unlinked_only: true,
        }),
      );
    vi.stubGlobal('fetch', fetcher);
    const result = {
      ...run,
      reports_seen: 0,
      collection: { state: 'partial' },
      snapshot: { incidents: [], coverage: [{ disaster: 'flood', state }] },
    } as unknown as DiscoveryScanResponse;
    render(
      <DiscoveryScanControls
        days={7}
        onDaysChange={vi.fn()}
        onScan={vi.fn()}
        run={result}
      />,
    );
    for (const label of ['indexed reporting', 'collected reporting']) {
      fireEvent.click(screen.getByText('Inspect ' + label));
      const dialog = within(screen.getByRole('dialog'));
      await dialog.findByText(/loaded\./);
      expect(
        dialog.getByText(
          state === 'unavailable' ? 'Coverage unavailable.' : 'Coverage incomplete.',
        ),
      ).toBeVisible();
      if (state === 'unavailable')
        expect(dialog.queryByText(/No matching|No retained/)).toBeNull();
      fireEvent.click(dialog.getByText('Close ' + label));
    }
  },
);

it('reads the original index but keeps reassessed report links on the new scan', async () => {
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(
      Response.json({ items: [], query: '', snapshot: 'first', next_cursor: null }),
    )
    .mockResolvedValueOnce(
      Response.json({
        items: [],
        version: 'a'.repeat(64),
        offset: 0,
        total: 0,
        next_offset: null,
        unlinked_only: true,
      }),
    );
  vi.stubGlobal('fetch', fetcher);
  render(
    <DiscoveryScanControls
      days={7}
      onDaysChange={vi.fn()}
      onScan={vi.fn()}
      run={{ ...run, reprocessed_from: 'original', collection: { state: 'finished' } }}
    />,
  );
  fireEvent.click(screen.getByText('Inspect indexed reporting'));
  await screen.findByText('0 index observations loaded.');
  expect(fetcher.mock.calls[0][0]).toContain('/original/indexed-reporting?');
  expect(screen.getByText(/Index entries come from the original scan/)).toBeVisible();
  fireEvent.click(screen.getByText('Close indexed reporting'));
  fireEvent.click(screen.getByText('Inspect collected reporting'));
  await screen.findByText('0 of 0 reports loaded.');
  expect(fetcher.mock.calls[1][0]).toContain('/retained-scan/reporting?');
});
