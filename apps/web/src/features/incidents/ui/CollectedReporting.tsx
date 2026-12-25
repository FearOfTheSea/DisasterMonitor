'use client';

import { useReportingPageFocus } from '@/features/incidents/hooks/useReportingPageFocus';
import { useEffect, useRef, useState } from 'react';
import { fetchCollectedReporting } from '@/features/incidents/api/collectedReportingClient';
import type { CollectedReportingResponse } from '@/shared/api/generated/assistant';
import { publicationDay } from './incidentPresentation';
import { RetainedSourceText } from './RetainedSourceText';
import './collectedReporting.css';

const ELIGIBILITY = {
  eligible: 'Within reporting window',
  unknown_publication: 'Publication unknown',
  outside_interval: 'Publication outside this scan',
  unclassified: 'Classification unresolved',
  uncertain_publication: 'Publication may overlap the window boundary',
};

export function CollectedReporting({
  scanId,
  gap,
  revision,
}: {
  scanId: string;
  gap?: 'partial' | 'unavailable';
  revision?: string;
}) {
  const [open, setOpen] = useState(false);
  const [unlinkedOnly, setUnlinkedOnly] = useState(true);
  const [pages, setPages] = useState<CollectedReportingResponse[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const pending = useRef<AbortController | null>(null);
  const dialog = useRef<HTMLDialogElement | null>(null);
  useEffect(() => {
    const current = dialog.current;
    if (!current) return;
    if (open && !current.open) current.showModal();
    if (!open && current.open) current.close();
  }, [open]);
  useEffect(() => () => pending.current?.abort(), []);
  const [loadedRevision, setLoadedRevision] = useState(revision);
  const last = pages.at(-1);
  const stale = Boolean(last) && loadedRevision !== revision;
  const items = pages.flatMap((page) => page.items);

  function cancelAndClose() {
    pending.current?.abort();
    pending.current = null;
    setLoading(false);
    setOpen(false);
  }

  const {
    list: listRef,
    alert: alertRef,
    loadMore,
  } = useReportingPageFocus(items.length, loading, error);

  async function load(reset = false, onlyUnlinked = unlinkedOnly) {
    if (reset) setLoadedRevision(revision);
    if (pending.current && !reset) return;
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    setLoading(true);
    setError(null);
    if (reset) setPages([]);
    try {
      const page = await fetchCollectedReporting(
        scanId,
        reset ? 0 : (last?.next_offset ?? 0),
        reset ? null : (last?.version ?? null),
        onlyUnlinked,
        controller.signal,
        reset ? [] : pages,
      );
      if (!controller.signal.aborted)
        setPages((previous) => (reset ? [page] : [...previous, page]));
    } catch (reason) {
      if (!controller.signal.aborted)
        setError(
          reason instanceof Error
            ? reason.message
            : 'Collected reporting is unavailable.',
        );
    } finally {
      if (!controller.signal.aborted) setLoading(false);
      if (pending.current === controller) pending.current = null;
    }
  }

  return (
    <section className="collected-reporting" aria-label="Collected reporting">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => {
          if (open) return cancelAndClose();
          setOpen(true);
          if ((!pages.length || stale) && !loading) void load(true);
        }}
      >
        {open ? 'Hide collected reporting' : 'Inspect collected reporting'}
      </button>
      <dialog
        ref={dialog}
        className="collected-reporting-dialog"
        aria-label="Collected reporting"
        onCancel={cancelAndClose}
        onClose={cancelAndClose}
      >
        {open ? (
          <>
            <header className="collected-reporting-header">
              <h3>Collected reporting</h3>
              <button type="button" onClick={cancelAndClose}>
                Close collected reporting
              </button>
            </header>
            <p>
              Collected sources may be unclassified or outside the reporting window.
              Review their publication and context before treating them as event
              evidence.
            </p>
            <label>
              <input
                type="checkbox"
                checked={unlinkedOnly}
                onChange={(event) => {
                  const checked = event.target.checked;
                  setUnlinkedOnly(checked);
                  void load(true, checked);
                }}
              />
              Only reports not shown with events
            </label>
            <button type="button" onClick={() => void load(true)}>
              Reload collected reports
            </button>
            {last ? (
              <p>
                {items.length} of {last.total} reports loaded.
              </p>
            ) : null}
            {loading ? <p role="status">Loading collected reporting…</p> : null}
            {error ? (
              <p ref={alertRef} tabIndex={-1} role="alert">
                {error}
              </p>
            ) : null}
            {stale ? (
              <p role="status">
                Scan advanced. Reload collected reports to check for updates.
              </p>
            ) : null}
            {last && !stale && !items.length && gap ? (
              <p role="status">
                {gap === 'unavailable'
                  ? 'Coverage unavailable.'
                  : 'Coverage incomplete.'}
              </p>
            ) : null}
            {last && !stale && gap !== 'unavailable' && !items.length ? (
              <p>No retained reports in this selection.</p>
            ) : null}
            <div ref={listRef} className="collected-reporting-list">
              {items.map((item) => (
                <article
                  tabIndex={-1}
                  key={item.capture_id}
                  aria-label={item.source.title}
                >
                  <h4>
                    {/^https?:\/\//i.test(item.source.canonical_url) ? (
                      <a
                        href={item.source.canonical_url}
                        target="_blank"
                        rel="noreferrer"
                      >
                        {item.source.title}
                      </a>
                    ) : (
                      item.source.title
                    )}
                  </h4>
                  <p>
                    {item.source.publisher} · Byline:{' '}
                    {item.bylines.length ? item.bylines.join('; ') : 'Unknown'}
                  </p>
                  <p>
                    {item.origin
                      ? `Shared reporting origin: ${item.origin}`
                      : 'Reporting independence unknown.'}
                  </p>
                  <p>
                    {ELIGIBILITY[item.eligibility]} ·{' '}
                    {item.disaster?.replaceAll('_', ' ') ?? 'Unclassified'}
                  </p>
                  <p>
                    Published:{' '}
                    {publicationDay(item.source) ??
                      (item.source.published_at
                        ? new Date(item.source.published_at).toLocaleString()
                        : 'Unknown')}
                    <br />
                    Updated:{' '}
                    {item.source.updated_at
                      ? new Date(item.source.updated_at).toLocaleString()
                      : 'Unknown'}
                    <br />
                    Retrieved: {new Date(item.source.retrieved_at).toLocaleString()}
                  </p>
                  <p>{item.text_preview}</p>
                  {item.access_issue ? <p>{item.access_issue}</p> : null}
                  <RetainedSourceText
                    scanId={scanId}
                    captureId={item.capture_id}
                    attribution={item}
                  />
                </article>
              ))}
            </div>
            {last?.next_offset != null && !error ? (
              <button
                type="button"
                aria-disabled={loading}
                onClick={(event) => loadMore(event.currentTarget, () => load())}
              >
                Show more collected reports
              </button>
            ) : null}
          </>
        ) : null}
      </dialog>
    </section>
  );
}
