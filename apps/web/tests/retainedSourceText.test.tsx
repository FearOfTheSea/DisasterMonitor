import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { RetainedSourceText } from '@/features/incidents/ui/RetainedSourceText';
import { fetchRetainedReporting } from '@/features/incidents/api/retainedReportingClient';

vi.mock('@/features/incidents/api/retainedReportingClient', () => ({
  fetchRetainedReporting: vi.fn(),
}));
afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});
const page = {
  capture_id: 'one',
  source: {
    source_id: 'news',
    publisher: 'Daily',
    title: 'Regional wildfires',
    canonical_url: 'https://daily.example/report',
    retrieved_at: '2026-10-26T12:00:00Z',
  },
  bylines: ['Author'],
  origin: null,
  original_url: null,
  text: 'Regional account. ',
  offset: 0,
  total_characters: 72,
  next_offset: 18,
  unavailable_reason: null,
};

it('loads on demand, continues source passages and keeps them separate from claims', async () => {
  vi.mocked(fetchRetainedReporting)
    .mockResolvedValueOnce(page)
    .mockResolvedValueOnce({
      ...page,
      text: 'A fire in Hilltown killed one person. <script>x</script>',
      offset: 18,
      next_offset: null,
    });
  render(<RetainedSourceText incidentId="event" captureId="one" />);
  expect(fetchRetainedReporting).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Read retained source text' }));
  expect(await screen.findByText('Regional account.')).toBeVisible();
  expect(screen.getByText(/may describe other places or occurrences/)).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Read more source text' }));
  expect(
    await screen.findByText(
      'Regional account. A fire in Hilltown killed one person. <script>x</script>',
    ),
  ).toBeVisible();
  expect(document.querySelector('script')).toBeNull();
  expect(screen.queryByRole('button', { name: 'Read more source text' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Hide retained source text' }));
  fireEvent.click(screen.getByRole('button', { name: 'Read retained source text' }));
  expect(fetchRetainedReporting).toHaveBeenCalledTimes(2);
});

it('keeps earlier text during a continuation failure and retries the same offset', async () => {
  vi.mocked(fetchRetainedReporting)
    .mockResolvedValueOnce(page)
    .mockRejectedValueOnce(new Error('Unavailable now.'))
    .mockResolvedValueOnce({
      ...page,
      text: 'Later passage.',
      offset: 18,
      next_offset: null,
    });
  render(<RetainedSourceText incidentId="event" captureId="one" />);
  fireEvent.click(screen.getByRole('button', { name: 'Read retained source text' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Read more source text' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Unavailable now.');
  expect(screen.getByText('Regional account.')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Retry source text' }));
  expect(await screen.findByText(/Later passage\./)).toBeVisible();
  expect(vi.mocked(fetchRetainedReporting).mock.calls[2].slice(0, 3)).toEqual([
    'event',
    'one',
    18,
  ]);
});

it('shows unavailable text explicitly', async () => {
  vi.mocked(fetchRetainedReporting).mockResolvedValueOnce({
    ...page,
    text: '',
    total_characters: 0,
    next_offset: null,
    unavailable_reason: 'No readable source text was retained.',
  });
  render(<RetainedSourceText incidentId="event" captureId="one" />);
  fireEvent.click(screen.getByRole('button', { name: 'Read retained source text' }));
  expect(
    await screen.findByText('No readable source text was retained.'),
  ).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Read more source text' })).toBeNull();
});

it('aborts an outstanding capture read when the article is removed', async () => {
  vi.mocked(fetchRetainedReporting).mockImplementation(() => new Promise(() => {}));
  const view = render(<RetainedSourceText incidentId="event" captureId="one" />);
  fireEvent.click(screen.getByRole('button', { name: 'Read retained source text' }));
  await waitFor(() => expect(fetchRetainedReporting).toHaveBeenCalledOnce());
  const signal = vi.mocked(fetchRetainedReporting).mock.calls[0][3];
  view.unmount();
  expect(signal?.aborted).toBe(true);
});

it.each([
  { total_characters: 200 },
  { source: { ...page.source, canonical_url: 'https://daily.example/different' } },
  { source: { ...page.source, updated_at: '2026-10-27T00:00:00Z' } },
  { bylines: ['Another reporter'] },
])(
  'keeps a changed continuation separate from previously read evidence (%o)',
  async (changed) => {
    vi.mocked(fetchRetainedReporting)
      .mockResolvedValueOnce(page)
      .mockResolvedValueOnce({
        ...page,
        ...changed,
        offset: 18,
        next_offset: 32,
        text: 'Unrelated text',
      });
    render(<RetainedSourceText incidentId="event" captureId="one" />);
    fireEvent.click(screen.getByRole('button', { name: 'Read retained source text' }));
    fireEvent.click(
      await screen.findByRole('button', { name: 'Read more source text' }),
    );
    expect(await screen.findByRole('alert')).toHaveTextContent(/source changed/i);
    expect(screen.getByText('Regional account.')).toBeVisible();
    expect(screen.queryByText(/Unrelated text/)).toBeNull();
    expect(screen.getByText(/18 of 72 characters/)).toBeVisible();
    vi.mocked(fetchRetainedReporting).mockResolvedValueOnce({
      ...page,
      ...changed,
      text: 'New version.',
    });
    fireEvent.click(screen.getByRole('button', { name: 'Reload from start' }));
    expect(await screen.findByText('New version.')).toBeVisible();
    expect(screen.queryByText('Regional account.')).toBeNull();
    expect(vi.mocked(fetchRetainedReporting).mock.calls[2][2]).toBe(0);
  },
);

it.each([0, 18])(
  'can retry a stalled read at offset %i after hiding the text',
  async (offset) => {
    const fetcher = vi.mocked(fetchRetainedReporting);
    if (offset) fetcher.mockResolvedValueOnce(page);
    fetcher
      .mockImplementationOnce(() => new Promise(() => {}))
      .mockResolvedValueOnce({
        ...page,
        offset,
        text: 'Recovered text.',
        next_offset: null,
      });
    render(<RetainedSourceText incidentId="event" captureId="one" />);
    const open = () =>
      fireEvent.click(
        screen.getByRole('button', { name: 'Read retained source text' }),
      );
    open();
    if (offset)
      fireEvent.click(
        await screen.findByRole('button', { name: 'Read more source text' }),
      );
    const signal = fetcher.mock.calls.at(-1)?.[3];
    fireEvent.click(screen.getByRole('button', { name: 'Hide retained source text' }));
    expect(signal?.aborted).toBe(true);
    open();
    if (offset) {
      expect(screen.getByText('Regional account.')).toBeVisible();
      fireEvent.click(screen.getByRole('button', { name: 'Read more source text' }));
    }
    expect(fetcher.mock.calls.at(-1)?.[2]).toBe(offset);
    expect(await screen.findByText(/Recovered text/)).toBeVisible();
  },
);

it.each([
  { source: { ...page.source, publisher: 'Different paper' } },
  { source: { ...page.source, authority: 'national_authority' as const } },
  { bylines: ['Different author'] },
  { origin: 'wire:different' },
  { original_url: 'https://other.example/story' },
])(
  'checks the first passage against the displayed article before showing it (%o)',
  async (changed) => {
    vi.mocked(fetchRetainedReporting)
      .mockResolvedValueOnce({ ...page, ...changed })
      .mockResolvedValueOnce(page);
    render(
      <RetainedSourceText incidentId="event" captureId="one" attribution={page} />,
    );
    fireEvent.click(screen.getByText('Read retained source text'));
    expect(await screen.findByRole('alert')).toHaveTextContent(/does not match/i);
    expect(screen.queryByText('Regional account.')).toBeNull();
    fireEvent.click(screen.getByText('Retry source text'));
    expect(await screen.findByText('Regional account.')).toBeVisible();
  },
);

it('keeps keyboard focus through a failed continuation and a successful retry', async () => {
  vi.mocked(fetchRetainedReporting)
    .mockResolvedValueOnce(page)
    .mockRejectedValueOnce(new Error('Interrupted'))
    .mockResolvedValueOnce({
      ...page,
      text: 'Final passage.',
      offset: 18,
      next_offset: null,
    });
  render(<RetainedSourceText incidentId="event" captureId="one" />);
  fireEvent.click(screen.getByText('Read retained source text'));
  const more = await screen.findByText('Read more source text');
  more.focus();
  fireEvent.click(more);
  const retry = await screen.findByText('Retry source text');
  expect(retry).toHaveFocus();
  fireEvent.click(retry);
  expect(await screen.findByText(/Final passage/)).toHaveFocus();
});

it('does not pull focus back after the reader moves away during a request', async () => {
  vi.mocked(fetchRetainedReporting)
    .mockResolvedValueOnce(page)
    .mockResolvedValueOnce({
      ...page,
      text: 'Final passage.',
      offset: 18,
      next_offset: null,
    });
  render(<RetainedSourceText incidentId="event" captureId="one" />);
  fireEvent.click(screen.getByText('Read retained source text'));
  const more = await screen.findByText('Read more source text');
  more.focus();
  fireEvent.click(more);
  const hide = screen.getByText('Hide retained source text');
  hide.focus();
  await screen.findByText(/Final passage/);
  expect(hide).toHaveFocus();
});
