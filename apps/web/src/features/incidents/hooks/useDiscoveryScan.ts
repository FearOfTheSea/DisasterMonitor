'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  fetchDiscoveryScan,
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

type ScanSelection = {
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
  const run = selection?.run;
  const id = run?.scan_id;
  const running = run?.status === 'running';
  const selectionSignal = selection?.signal;
  const submitting = selection?.submitting ?? false;

  useEffect(() => () => controller.current?.abort(), []);

  useEffect(() => {
    const retainedId = new URLSearchParams(window.location.search).get('scan');
    if (retainedId === null) return;
    const valid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(retainedId);
    const restoring = new AbortController();
    controller.current = restoring;
    const signal = restoring.signal;
    void (
      valid
        ? fetchDiscoveryScan(retainedId, withRequestTimeout(signal))
        : Promise.reject(new Error('Invalid scan link'))
    )
      .then((value) => {
        if (signal.aborted) return;
        setSelection({ signal, run: value, submitting: false });
        setDays(value.reporting_days);
      })
      .catch(() => {
        if (!signal.aborted)
          setSelection({
            signal,
            submitting: false,
            requestError:
              'The retained scan could not be restored. Start a new scan or browse provider catalogs.',
          });
      });
    return () => restoring.abort();
  }, []);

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
        const next = await fetchDiscoveryScan(id, withRequestTimeout(signal));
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
      continuingId?: string,
    ) => {
      controller.current?.abort();
      const nextController = new AbortController();
      controller.current = nextController;
      const signal = nextController.signal;
      setSelection((current) => ({ signal, run: current?.run, submitting: true }));
      try {
        let next: DiscoveryScan;
        try {
          next = await request(withRequestTimeout(signal));
        } catch (caught) {
          if (
            !continuingId ||
            signal.aborted ||
            !(caught instanceof Error || caught instanceof DOMException) ||
            !['TimeoutError', 'AbortError', 'TypeError'].includes(caught.name)
          )
            throw caught;
          // A lost acknowledgement does not mean the server rejected Continue.
          // Read the existing scan with a fresh deadline; never repeat the POST.
          next = await fetchDiscoveryScan(continuingId, withRequestTimeout(signal));
        }
        if (signal.aborted) return;
        setSelection({ signal, run: next, submitting: false });
        replaceScanInUrl(next.scan_id);
        if (!continuingId) {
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
                requestError:
                  caught instanceof Error ? caught.message : 'Scan could not start.',
              }
            : current,
        );
      }
    },
    [],
  );

  const start = useCallback(
    () => update((signal) => requestDiscoveryScan(days, signal)),
    [days, update],
  );
  const reprocess = useCallback(async () => {
    if (run) await update((signal) => reprocessDiscoveryScan(run, signal));
  }, [run, update]);
  const continueCollection = useCallback(async () => {
    if (id) await update((signal) => continueDiscoveryScan(id, signal), id);
  }, [id, update]);
  const clear = useCallback(() => {
    controller.current?.abort();
    setSelection(undefined);
    setSearch('');
    setHazard(undefined);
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
