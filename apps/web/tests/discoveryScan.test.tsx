import { cleanup, render, screen, fireEvent } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { DiscoveryScanControls } from '@/features/incidents/ui/DiscoveryScanControls';
import type { DiscoveryScanResponse } from '@/shared/api/generated/assistant';
afterEach(cleanup);

describe('publication scan controls', () => {
  it('moves focus off the scan button before it is disabled', () => {
    const onScan = vi.fn();
    render(<DiscoveryScanControls days={7} onDaysChange={vi.fn()} onScan={onScan} />);
    const start = screen.getByRole('button', { name: 'Scan the world' });
    start.focus();
    fireEvent.click(start);
    expect(onScan).toHaveBeenCalledOnce();
    expect(screen.getByRole('region', { name: 'Worldwide discovery' })).toHaveFocus();
  });

  it('identifies a pending reassessment and keeps the original results accessible', () => {
    const run = {
      status: 'running',
      scan_id: 'assessment',
      reprocessed_from: 'original',
      reports_seen: 2,
      interval_start: '2026-09-19T00:00:00Z',
      interval_end: '2026-10-19T00:00:00Z',
      issues: [],
      unlocated_count: 0,
      snapshot: { incidents: [] },
      collection: { state: 'waiting', can_continue: true },
    } as unknown as DiscoveryScanResponse;
    render(
      <DiscoveryScanControls
        days={30}
        onDaysChange={vi.fn()}
        onScan={vi.fn()}
        run={run}
        onContinue={vi.fn()}
        onReprocess={vi.fn()}
      />,
    );
    expect(screen.getByText('Reprocessing retained reports…')).toBeVisible();
    expect(
      screen.getByText(/Visible records are from the previous assessment/),
    ).toBeVisible();
    expect(screen.getByRole('link', { name: 'Open original scan' })).toHaveAttribute(
      'href',
      '?scan=original',
    );
    expect(screen.queryByRole('button', { name: 'Continue collection' })).toBeNull();
    expect(
      screen.getByRole('button', { name: 'Reprocess retained reports' }),
    ).toBeDisabled();
  });
  it('continues pending acquisition separately from retained reprocessing', () => {
    const resume = vi.fn();
    const reprocess = vi.fn();
    const run = {
      status: 'incomplete',
      scan_id: 'pending',
      reports_seen: 2,
      interval_start: '2026-09-19T12:00:00Z',
      interval_end: '2026-10-19T12:00:00Z',
      issues: [],
      unlocated_count: 0,
      snapshot: { incidents: [] },
      collection: {
        state: 'partial',
        can_continue: true,
        searches_pending: 5,
        pages_acquired: 3,
        leads_acquired: 2,
        articles_pending: 1,
        articles_unavailable: 1,
        retry_at: '2026-10-19T13:00:00Z',
      },
    } as unknown as DiscoveryScanResponse;
    render(
      <DiscoveryScanControls
        days={30}
        onDaysChange={vi.fn()}
        onScan={vi.fn()}
        run={run}
        onContinue={resume}
        onReprocess={reprocess}
      />,
    );
    const resumeButton = screen.getByRole('button', { name: 'Continue collection' });
    resumeButton.focus();
    fireEvent.click(resumeButton);
    expect(screen.getByRole('region', { name: 'Worldwide discovery' })).toHaveFocus();
    expect(resume).toHaveBeenCalledOnce();
    expect(reprocess).not.toHaveBeenCalled();
    expect(screen.getByText(/5 planned searches remain/)).toBeVisible();
    expect(screen.getByText(/News service retry/)).toBeVisible();
  });
  it('reprocesses finished retained reporting without requesting another world scan', () => {
    const reprocess = vi.fn();
    const start = vi.fn();
    const run = {
      status: 'incomplete',
      scan_id: 'retained',
      reports_seen: 1,
      interval_start: '2026-09-19T00:00:00Z',
      interval_end: '2026-10-19T00:00:00Z',
      issues: [],
      unlocated_count: 0,
      snapshot: { incidents: [] },
    } as unknown as DiscoveryScanResponse;
    render(
      <DiscoveryScanControls
        days={30}
        onDaysChange={vi.fn()}
        onScan={start}
        run={run}
        onReprocess={reprocess}
      />,
    );
    const button = screen.getByRole('button', { name: 'Reprocess retained reports' });
    button.focus();
    fireEvent.click(button);
    expect(screen.getByRole('region', { name: 'Worldwide discovery' })).toHaveFocus();
    expect(reprocess).toHaveBeenCalledOnce();
    expect(start).not.toHaveBeenCalled();
    expect(screen.getByText(/without another news search/i)).toBeVisible();
  });
  it('offers all five periods with seven days provisional default and starts a scan', () => {
    const start = vi.fn();
    render(<DiscoveryScanControls days={7} onDaysChange={vi.fn()} onScan={start} />);
    expect(screen.getByRole('combobox', { name: 'Reporting period' })).toHaveValue('7');
    expect(screen.getAllByRole('option')).toHaveLength(5);
    expect(screen.getByText(/may take a while/i)).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Scan the world' }));
    expect(start).toHaveBeenCalledOnce();
  });

  it.each([
    ['running', 0, 'Scanning the world'],
    ['completed', 0, 'No matching events were found in this scan'],
    ['completed', 1, 'Scan completed'],
    ['incomplete', 1, 'Scan incomplete'],
    ['failed', 0, 'Scan failed'],
  ])('shows %s without claiming exhaustive coverage', (status, count, text) => {
    const run = {
      status,
      scan_id: 'test',
      interval_start: '2026-10-10T12:00:00Z',
      interval_end: '2026-10-17T12:00:00Z',
      issues: ['Fixture provider limit'],
      unlocated_count: 1,
      coverage_notice:
        'Completion describes this scan process; coverage is not exhaustive.',
      snapshot: { incidents: Array(count).fill({}) },
    } as DiscoveryScanResponse;
    render(
      <DiscoveryScanControls
        days={7}
        onDaysChange={vi.fn()}
        onScan={vi.fn()}
        run={run}
      />,
    );
    expect(screen.getByText(text, { exact: false })).toBeVisible();
    expect(screen.getByText(/not exhaustive/i)).toBeVisible();
    expect(screen.getByText(/remains? accessible in the list/i)).toBeVisible();
    fireEvent.click(screen.getByText('Acquisition limits and notices'));
    expect(screen.getByText('Fixture provider limit')).toBeVisible();
  });
});

it('does not present a failed scan with a pending provider retry as still waiting', () => {
  render(
    <DiscoveryScanControls
      days={7}
      onDaysChange={vi.fn()}
      onScan={vi.fn()}
      run={
        {
          status: 'failed',
          snapshot: { incidents: [] },
          issues: [],
          collection: { state: 'waiting' },
          reports_seen: 0,
        } as unknown as DiscoveryScanResponse
      }
    />,
  );
  expect(screen.getByRole('alert')).toHaveTextContent('Scan failed');
});

it('uses the scan totals for its outcome even when the current snapshot has no rows', () => {
  render(
    <DiscoveryScanControls
      days={7}
      onDaysChange={vi.fn()}
      onScan={vi.fn()}
      run={
        {
          status: 'completed',
          snapshot: { incidents: [] },
          issues: [],
          associated_event_count: 2,
          candidate_count: 1,
          reports_seen: 4,
        } as unknown as DiscoveryScanResponse
      }
    />,
  );
  expect(screen.getByRole('status')).toHaveTextContent('Scan completed');
  expect(screen.getByText(/2 associated physical events/)).toBeVisible();
  expect(
    screen
      .getByRole('button', { name: 'Inspect collected reporting' })
      .closest('[aria-live]'),
  ).toBeNull();
});

it.each([
  { failed_operations: 1, truncated: false },
  { failed_operations: 0, truncated: true },
])('qualifies an empty completed scan with incomplete acquisition %j', (limits) => {
  render(
    <DiscoveryScanControls
      days={7}
      onDaysChange={vi.fn()}
      onScan={vi.fn()}
      run={
        {
          ...limits,
          status: 'completed',
          snapshot: { incidents: [] },
          issues: [],
          reports_seen: 0,
        } as unknown as DiscoveryScanResponse
      }
    />,
  );
  expect(screen.getByRole('status')).toHaveTextContent(
    'No matching events · coverage incomplete',
  );
});

it('offers read-only recovery and a catalog exit after a restore failure', () => {
  const start = vi.fn(),
    retry = vi.fn(),
    clear = vi.fn();
  render(
    <DiscoveryScanControls
      days={7}
      onDaysChange={vi.fn()}
      onScan={start}
      error="Scan could not be restored."
      restoreStatus="failed"
      onRetryRestore={retry}
      onClear={clear}
    />,
  );
  fireEvent.click(screen.getByRole('button', { name: 'Retry saved scan' }));
  expect(retry).toHaveBeenCalledOnce();
  expect(screen.getByRole('region', { name: 'Worldwide discovery' })).toHaveFocus();
  expect(start).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Browse provider catalogs' }));
  expect(clear).toHaveBeenCalledOnce();
});

it.each([
  ['unavailable', 'Scan incomplete · coverage unavailable'],
  ['degraded', 'Scan incomplete'],
])('explains %s coverage without claiming retained results', (state, title) => {
  const run = {
    status: 'incomplete',
    reports_seen: 0,
    issues: [],
    snapshot: { incidents: [], coverage: [{ disaster: 'flood', state }] },
  } as unknown as DiscoveryScanResponse;
  render(
    <DiscoveryScanControls
      days={7}
      onDaysChange={vi.fn()}
      onScan={vi.fn()}
      run={run}
    />,
  );
  expect(screen.getByText(title)).toBeVisible();
  expect(screen.queryByText(/results retained|no matching events/i)).toBeNull();
});
