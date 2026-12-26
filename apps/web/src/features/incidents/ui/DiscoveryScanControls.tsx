'use client';

import { useRef } from 'react';

import type { RestoreStatus } from '@/features/incidents/hooks/useDiscoveryScan';
import type { ReportingDays } from '@/features/incidents/api/discoveryClient';
import type { DiscoveryScanResponse } from '@/shared/api/generated/assistant';
import { CollectedReporting } from './CollectedReporting';
import { IndexedReporting } from './IndexedReporting';
import { isContextOnlyIncident } from '@/features/incidents/model/activeIncidents';

function scanTitle(
  run: DiscoveryScanResponse | undefined,
  submitting: boolean,
  reassessing: boolean,
  gap: 'partial' | 'unavailable' | undefined,
) {
  if (submitting) return 'Updating reporting…';
  if (!run) return;
  if (run.status === 'failed') return 'Scan failed';
  if (reassessing) return 'Reprocessing retained reports…';
  const hasResults =
    run.snapshot.incidents?.length || run.associated_event_count || run.candidate_count;
  const retained =
    hasResults || run.reports_seen || run.collection?.leads_acquired
      ? ' — available results retained'
      : '';
  if (
    run.status !== 'completed' &&
    !run.reprocessed_from &&
    run.collection?.state === 'waiting'
  ) {
    return 'Waiting for a news service' + retained;
  }
  if (run.status === 'running') return 'Scanning the world…';
  if (run.status === 'incomplete') {
    if (gap === 'unavailable') return 'Scan incomplete · coverage unavailable';
    return 'Scan incomplete' + retained;
  }
  if (run.failed_operations || run.truncated) {
    return hasResults
      ? 'Scan completed · coverage incomplete'
      : 'No matching events · coverage incomplete';
  }
  return hasResults ? 'Scan completed' : 'No matching events were found in this scan';
}

export function DiscoveryScanControls({
  days,
  onDaysChange,
  onScan,
  run,
  error,
  submitting = false,
  restoreStatus,
  onRetryRestore,
  onClear,
  onReprocess,
  onContinue,
}: {
  days: ReportingDays;
  onDaysChange: (days: ReportingDays) => void;
  onScan: () => void | Promise<void>;
  run?: DiscoveryScanResponse;
  error?: string;
  submitting?: boolean;
  restoreStatus?: RestoreStatus;
  onRetryRestore?: () => void;
  onClear?: () => void;
  onReprocess?: () => void | Promise<void>;
  onContinue?: () => void | Promise<void>;
}) {
  const controls = useRef<HTMLElement>(null);
  function focusControls() {
    if (!controls.current) return;
    controls.current.scrollTop = 0;
    controls.current.focus();
  }
  const running = submitting || run?.status === 'running';
  const reassessing = run?.status === 'running' && Boolean(run.reprocessed_from);
  const contextCount =
    run?.snapshot.incidents?.filter(isContextOnlyIncident).length ?? 0;
  const coverage = run?.snapshot.coverage;
  const gap =
    coverage?.length && coverage.every((row) => row.state === 'unavailable')
      ? 'unavailable'
      : coverage?.some((row) => row.state === 'degraded' || row.state === 'unavailable')
        ? 'partial'
        : undefined;
  const title =
    restoreStatus === 'loading'
      ? 'Restoring saved scan…'
      : scanTitle(run, submitting, reassessing, gap);
  return (
    <section
      ref={controls}
      tabIndex={-1}
      className="discovery-scan-controls"
      aria-label="Worldwide discovery"
    >
      <label>
        Reporting period
        <select
          aria-label="Reporting period"
          value={days}
          onChange={(event) =>
            onDaysChange(Number(event.target.value) as ReportingDays)
          }
          disabled={running}
        >
          <option value={1}>Past 24 hours</option>
          <option value={3}>Past 3 days</option>
          <option value={7}>Past 7 days</option>
          <option value={14}>Past 14 days</option>
          <option value={30}>Past 30 days</option>
        </select>
      </label>
      <button
        type="button"
        onClick={() => {
          focusControls();
          void onScan();
        }}
        disabled={running}
      >
        {submitting
          ? 'Updating…'
          : reassessing
            ? 'Reprocessing…'
            : running
              ? 'Scanning…'
              : 'Scan the world'}
      </button>
      <p>
        Scanning may take a while. The reporting interval is fixed at scan start and
        uses article publication time.
      </p>
      {title ? (
        <div role={run?.status === 'failed' && !submitting ? 'alert' : 'status'}>
          <strong>{title}</strong>
          {run ? (
            <>
              <p>
                {new Date(run.interval_start).toLocaleString()} –{' '}
                {new Date(run.interval_end).toLocaleString()}
              </p>
              <p>
                {run.associated_event_count ?? 0} associated physical events ·{' '}
                {Math.max(
                  0,
                  (run.candidate_count ?? run.snapshot.incidents?.length ?? 0) -
                    contextCount,
                )}{' '}
                unresolved event candidates · {contextCount} context/fragment records ·{' '}
                {run.reports_seen} collected reports.
              </p>
            </>
          ) : null}
        </div>
      ) : null}
      {run ? (
        <CollectedReporting
          key={run.scan_id}
          scanId={run.scan_id}
          gap={gap}
          revision={[
            run.status,
            run.reports_seen,
            run.collection?.articles_retrieved,
            run.finished_at,
          ].join(':')}
        />
      ) : null}
      {run?.collection ? (
        <IndexedReporting
          key={`indexed:${run.scan_id}`}
          originalScanId={run.reprocessed_from}
          scanId={run.scan_id}
          gap={gap}
          revision={[
            run.status,
            run.collection.pages_acquired,
            run.collection.leads_acquired,
            run.finished_at,
          ].join(':')}
          intervalStart={run.interval_start}
          intervalEnd={run.interval_end}
        />
      ) : null}
      {run ? (
        <div className="scan-notices">
          {run.uncertain_publication_count ? (
            <p>
              {run.uncertain_publication_count} reports overlap the window boundary with
              date-only publication. Their candidates remain inspectable; window
              eligibility is uncertain.
            </p>
          ) : null}
          <p>{run.coverage_notice}</p>
          {run.collection ? (
            <>
              <p>
                {run.collection.pages_acquired} pages collected ·{' '}
                {run.collection.searches_pending} planned searches remain ·{' '}
                {run.collection.articles_pending} articles awaiting retrieval.
              </p>
              {run.collection.articles_unavailable ? (
                <p>
                  {run.collection.articles_unavailable} articles could not be retrieved.
                  Their leads and access outcomes remain retained.
                </p>
              ) : null}
              {run.collection.retry_at ? (
                <p>
                  News service retry:{' '}
                  {new Date(run.collection.retry_at).toLocaleString()}. Continuing
                  respects this wait.
                </p>
              ) : null}
            </>
          ) : null}
          {run.reprocessed_from ? (
            <>
              <p>
                {reassessing
                  ? 'Reassessment is running. Visible records are from the previous assessment. No new news search is being performed.'
                  : 'These results reprocess retained reports. No new news search was performed.'}
              </p>
              <a href={`?scan=${encodeURIComponent(run.reprocessed_from)}`}>
                Open original scan
              </a>
            </>
          ) : null}
          {run.unlocated_count > 0 ? (
            <p>
              {run.unlocated_count}{' '}
              {run.unlocated_count === 1
                ? 'record has an unresolved location and remains'
                : 'records have unresolved locations and remain'}{' '}
              accessible in the list.
            </p>
          ) : null}
          {run.issues.length ? (
            <details>
              <summary>Acquisition limits and notices</summary>
              <ul>
                {run.issues.map((issue) => (
                  <li key={issue}>{issue}</li>
                ))}
              </ul>
            </details>
          ) : null}
        </div>
      ) : null}
      {error ? <p role="alert">{error}</p> : null}
      {run?.collection?.can_continue &&
      restoreStatus !== 'failed' &&
      !run.reprocessed_from &&
      onContinue ? (
        <>
          <button
            type="button"
            disabled={running}
            onClick={() => {
              focusControls();
              void onContinue();
            }}
          >
            Continue collection
          </button>
          <p>
            Resume remaining news searches and article retrieval for this same reporting
            interval.
          </p>
        </>
      ) : null}
      {run && onReprocess ? (
        <>
          <button
            type="button"
            disabled={running}
            onClick={() => {
              focusControls();
              void onReprocess();
            }}
          >
            Reprocess retained reports
          </button>
          <p>
            Reassess collected reporting without another news search. The original scan
            remains available.
          </p>
        </>
      ) : null}
      {restoreStatus === 'failed' && onRetryRestore ? (
        <button
          type="button"
          onClick={() => {
            focusControls();
            onRetryRestore();
          }}
        >
          Retry saved scan
        </button>
      ) : null}
      {(run || restoreStatus) && onClear ? (
        <button
          type="button"
          onClick={() => {
            focusControls();
            onClear();
          }}
        >
          Browse provider catalogs
        </button>
      ) : null}
    </section>
  );
}
