'use client';

import {
  useCallback,
  useEffect,
  useEffectEvent,
  useMemo,
  useRef,
  useState,
} from 'react';
import { HttpResponseError } from '@/shared/api/http';
import {
  fetchDiscoveryScan,
  isDiscoveryScanId,
  requestDiscoveryScan,
  reprocessDiscoveryScan,
  continueDiscoveryScan,
  type DiscoveryScan,
  type ReportingDays,
} from '@/features/incidents/api/discoveryClient';
import type {
  ActiveIncident,
  DisasterType,
} from '@/features/incidents/model/activeIncidents';

export type RestoreStatus = 'loading' | 'failed' | 'invalid';

type ScanSelection = {
  restoreStatus?: RestoreStatus;
  signal: AbortSignal;
  run?: DiscoveryScan;
  submitting: boolean;
  requestError?: string;
  pollError?: string;
};

function withRequestTimeout(signal: AbortSignal): AbortSignal {
  return AbortSignal.any([signal, AbortSignal.timeout(20_000)]);
}

function replaceScanInUrl(scanId?: string) {
  const url = new URL(window.location.href);
  if (scanId) url.searchParams.set('scan', scanId);
  else url.searchParams.delete('scan');
  window.history.replaceState(null, '', url);
}

function matchesReport(item: ActiveIncident, query: string) {
  const matches = (text?: string | null) =>
    text?.normalize().toLowerCase().includes(query);
  return (
    matches(item.country?.name) ||
    matches(item.country?.code) ||
    matches(item.location) ||
    matches(item.source.title) ||
    matches(item.source.publisher) ||
    matches(item.source.source_id) ||
    item.discovery_reports?.some(
      (report) =>
        matches(report.source?.title) ||
        matches(report.source?.publisher) ||
        matches(report.source?.source_id) ||
        matches(report.mention_excerpt) ||
        matches(report.location) ||
        matches(report.event_date_wording),
    )
  );
}

export function useDiscoveryScan() {
  const [days, setDays] = useState<ReportingDays>(7);
  const [selection, setSelection] = useState<ScanSelection>();
  const [search, setSearch] = useState('');
  const [hazard, setHazard] = useState<DisasterType>();
  const controller = useRef<AbortController | undefined>(undefined);
  const linkedScan = useRef<string | null>(null);
  const run = selection?.run;
  const id = run?.scan_id;
  const running = run?.status === 'running';
  const selectionSignal = selection?.signal;
  const submitting = selection?.submitting ?? false;

  const restore = useCallback(async (retainedId: string | null) => {
    controller.current?.abort();
    linkedScan.current = retainedId;
    setSearch('');
    setHazard(undefined);
    if (retainedId === null) {
      setSelection(undefined);
      return;
    }
    const restoring = new AbortController();
    controller.current = restoring;
    const signal = restoring.signal;
    if (!isDiscoveryScanId(retainedId)) {
      setSelection({
        signal,
        submitting: false,
        restoreStatus: 'invalid',
        requestError: 'The saved scan could not be restored. Check the scan link.',
      });
      return;
    }
    setSelection({ signal, submitting: true, restoreStatus: 'loading' });
    try {
      const value = await fetchDiscoveryScan(retainedId, withRequestTimeout(signal));
      if (signal.aborted) return;
      setSelection({ signal, run: value, submitting: false });
      setDays(value.reporting_days);
    } catch {
      if (!signal.aborted)
        setSelection({
          signal,
          submitting: false,
          restoreStatus: 'failed',
          requestError:
            'The saved scan could not be restored. It may have expired or the service may be unavailable.',
        });
    }
  }, []);

  useEffect(() => {
    const followLocation = () => {
      const id = new URLSearchParams(window.location.search).get('scan');
      if (id !== linkedScan.current) void restore(id);
    };
    followLocation();
    window.addEventListener('popstate', followLocation);
    return () => {
      window.removeEventListener('popstate', followLocation);
      controller.current?.abort();
      linkedScan.current = null;
    };
  }, [restore]);

  // Read the current evidence window without restarting the poll timer on each result.
  const readStatus = useEffectEvent((scanId: string, signal: AbortSignal) =>
    fetchDiscoveryScan(scanId, signal, run),
  );

  useEffect(() => {
    if (!id || !running || submitting || !selectionSignal) return;
    const polling = new AbortController();
    const signal = AbortSignal.any([selectionSignal, polling.signal]);
    let timer: ReturnType<typeof setTimeout>;
    const updateFromPoll = (changes: Pick<ScanSelection, 'run' | 'pollError'>) => {
      setSelection((current) =>
        current?.signal === selectionSignal ? { ...current, ...changes } : current,
      );
    };
    const poll = async () => {
      if (signal.aborted) return;
      try {
        const next = await readStatus(id, withRequestTimeout(signal));
        if (signal.aborted) return;
        updateFromPoll({ run: next, pollError: undefined });
        if (next.status !== 'running') return;
      } catch (caught) {
        if (signal.aborted) return;
        updateFromPoll({
          pollError: `Scan status could not be refreshed. Available results are retained. ${caught instanceof Error ? caught.message : ''}`,
        });
      }
      timer = setTimeout(() => void poll(), 2000);
    };
    timer = setTimeout(() => void poll(), 500);
    return () => {
      polling.abort();
      clearTimeout(timer);
    };
  }, [id, running, selectionSignal, submitting]);

  const update = useCallback(
    async (
      request: (signal: AbortSignal) => Promise<DiscoveryScan>,
      continuing?: DiscoveryScan,
      statusOnly = false,
    ) => {
      controller.current?.abort();
      const nextController = new AbortController();
      controller.current = nextController;
      const signal = nextController.signal;
      let readingStatus = statusOnly;
      setSelection((current) => ({ signal, run: current?.run, submitting: true }));
      try {
        let next: DiscoveryScan;
        let requestError: string | undefined;
        try {
          next = await request(withRequestTimeout(signal));
        } catch (caught) {
          if (statusOnly) throw caught;
          if (!continuing || signal.aborted) throw caught;
          if (
            caught instanceof HttpResponseError &&
            caught.status !== 502 &&
            caught.status !== 504
          )
            throw caught;
          // A lost or invalid acknowledgement may follow a committed Continue.
          // Only read the original scan, with its original interval and lineage.
          readingStatus = true;
          next = await fetchDiscoveryScan(
            continuing.scan_id,
            withRequestTimeout(signal),
            continuing,
          );
          if (
            next.status === 'incomplete' &&
            next.finished_at === continuing.finished_at
          ) {
            requestError =
              caught instanceof HttpResponseError
                ? caught.message
                : 'Could not confirm that collection resumed. Retry to check the saved scan.';
          }
        }
        if (signal.aborted) return;
        setSelection({
          signal,
          run: next,
          submitting: false,
          requestError,
          restoreStatus: requestError !== undefined ? 'failed' : undefined,
        });
        linkedScan.current = next.scan_id;
        replaceScanInUrl(next.scan_id);
        if (!continuing) {
          setSearch('');
          setHazard(undefined);
        }
      } catch (caught) {
        if (signal.aborted) return;
        setSelection((current) =>
          current?.signal === signal
            ? {
                ...current,
                submitting: false,
                restoreStatus: readingStatus ? 'failed' : undefined,
                requestError: readingStatus
                  ? 'Scan status unavailable. Retained results are shown. Retry to check the saved scan.'
                  : caught instanceof Error
                    ? caught.message
                    : 'Scan could not start.',
              }
            : current,
        );
      }
    },
    [],
  );

  const retryRestore = useCallback(
    () =>
      run
        ? update((signal) => fetchDiscoveryScan(run.scan_id, signal, run), run, true)
        : restore(linkedScan.current),
    [restore, run, update],
  );

  const start = useCallback(
    () => update((signal) => requestDiscoveryScan(days, signal)),
    [days, update],
  );
  const reprocess = useCallback(async () => {
    if (run) await update((signal) => reprocessDiscoveryScan(run, signal));
  }, [run, update]);
  const continueCollection = useCallback(async () => {
    if (run)
      await update((signal) => continueDiscoveryScan(run.scan_id, signal, run), run);
  }, [run, update]);
  const clear = useCallback(() => {
    controller.current?.abort();
    setSelection(undefined);
    setSearch('');
    setHazard(undefined);
    linkedScan.current = null;
    replaceScanInUrl();
  }, []);

  const snapshot = useMemo(() => {
    if (!run) return undefined;
    const value = run.snapshot;
    const query = search.trim().normalize().toLowerCase();
    return {
      ...value,
      publication_scan: true,
      scan_status: run.status,
      incidents: value.incidents.filter(
        (item) =>
          (!hazard || item.disaster === hazard) &&
          (!query || matchesReport(item, query)),
      ),
    };
  }, [run, search, hazard]);
  return {
    days,
    setDays,
    run,
    snapshot,
    error: selection?.requestError ?? selection?.pollError,
    submitting,
    restoreStatus: selection?.restoreStatus,
    retryRestore,
    start,
    reprocess,
    continueCollection,
    search,
    setSearch,
    hazard,
    setHazard,
    clear,
  };
}
