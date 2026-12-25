'use client';

import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { fetchCollectedReportingText } from '@/features/incidents/api/collectedReportingClient';
import { fetchRetainedReporting } from '@/features/incidents/api/retainedReportingClient';
import type {
  DiscoveryReportResponse,
  RetainedReportingPageResponse,
} from '@/shared/api/generated/assistant';

type Attribution = Pick<
  DiscoveryReportResponse,
  'source' | 'bylines' | 'origin' | 'original_url'
>;

function attributionKey(page: Attribution) {
  const { source } = page;
  return JSON.stringify([
    page.bylines ?? [],
    page.origin,
    page.original_url,
    source.source_id,
    source.publisher,
    source.authority ?? 'secondary',
    source.canonical_url,
    source.title,
    source.snapshot_id,
    source.retrieved_at,
    source.published_at,
    source.publication_precision ?? 'exact',
    source.updated_at,
  ]);
}

export function RetainedSourceText({
  incidentId,
  scanId,
  captureId,
  attribution,
}: ({ incidentId: string; scanId?: never } | { scanId: string; incidentId?: never }) & {
  captureId: string;
  attribution?: Attribution;
}) {
  const [expanded, setExpanded] = useState(false);
  const [pages, setPages] = useState<RetainedReportingPageResponse[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);
  const last = pages.at(-1);

  const passage = useRef<HTMLQuoteElement>(null);
  const retry = useRef<HTMLButtonElement>(null);
  const unavailable = useRef<HTMLParagraphElement>(null);
  const focusedAction = useRef<HTMLButtonElement | null>(null);

  useLayoutEffect(() => {
    const action = focusedAction.current;
    focusedAction.current = null;
    if (action && !action.isConnected && document.activeElement === document.body) {
      (retry.current ?? passage.current ?? unavailable.current)?.focus();
    }
  }, [loading, pages, error]);

  async function load(restart = false, action?: HTMLButtonElement) {
    if (pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setLoading(true);
    try {
      const owner = scanId ?? incidentId;
      if (!owner) throw new Error('Retained source context is unavailable.');
      const fetchPage =
        scanId === undefined ? fetchRetainedReporting : fetchCollectedReportingText;
      const page = await fetchPage(
        owner,
        captureId,
        restart ? 0 : (last?.next_offset ?? 0),
        controller.signal,
      );
      if (controller.signal.aborted) return;
      if (
        !restart &&
        last &&
        (last.capture_id !== page.capture_id ||
          last.total_characters !== page.total_characters ||
          attributionKey(last) !== attributionKey(page))
      ) {
        throw new Error(
          'Retained source changed. Earlier text is preserved. Reload from the start to read the new version.',
        );
      }
      if (attribution && attributionKey(attribution) !== attributionKey(page)) {
        throw new Error(
          'Retained text does not match the selected article. Check the source and retry.',
        );
      }
      setError(null);
      setPages((previous) => (restart ? [page] : [...previous, page]));
    } catch (reason) {
      if (!controller.signal.aborted)
        setError(
          reason instanceof Error
            ? reason.message
            : 'Retained source text is unavailable.',
        );
    } finally {
      if (!controller.signal.aborted) {
        if (action && action === document.activeElement) focusedAction.current = action;
        setLoading(false);
      }
      if (pending.current === controller) pending.current = null;
    }
  }

  return (
    <section aria-label="Retained source text">
      <button
        type="button"
        aria-expanded={expanded}
        onClick={() => {
          setExpanded(!expanded);
          if (expanded) {
            pending.current?.abort();
            pending.current = null;
            setLoading(false);
          } else if (!pages.length && !error) {
            void load();
          }
        }}
      >
        {expanded ? 'Hide retained source text' : 'Read retained source text'}
      </button>
      {expanded ? (
        <>
          <p>
            {scanId !== undefined
              ? 'Source text may describe multiple occurrences. Publication and event classification may be unresolved.'
              : 'Source text may describe other places or occurrences. It does not establish this event’s toll or physical identity.'}
          </p>
          {last && last.total_characters > 0 ? (
            <p role="status">
              {last.next_offset ?? last.total_characters} of {last.total_characters}{' '}
              characters loaded
            </p>
          ) : null}
          {last && last.total_characters > 0 ? (
            <blockquote
              ref={passage}
              tabIndex={0}
              className="event-retained-source-text"
            >
              {pages.map((page) => page.text).join('')}
            </blockquote>
          ) : null}
          {last?.unavailable_reason ? (
            <p ref={unavailable} tabIndex={-1}>
              {last.unavailable_reason}
            </p>
          ) : null}
          {loading ? <p role="status">Loading retained source text…</p> : null}
          {error ? (
            <>
              <p role="alert">{error}</p>
              <button
                ref={retry}
                type="button"
                aria-disabled={loading}
                onClick={(event) => void load(false, event.currentTarget)}
              >
                Retry source text
              </button>
              {last && (
                <button
                  type="button"
                  aria-disabled={loading}
                  onClick={(event) => void load(true, event.currentTarget)}
                >
                  Reload from start
                </button>
              )}
            </>
          ) : null}
          {last && !error && last.next_offset != null ? (
            <button
              type="button"
              aria-disabled={loading}
              onClick={(event) => void load(false, event.currentTarget)}
            >
              Read more source text
            </button>
          ) : null}
        </>
      ) : null}
    </section>
  );
}
