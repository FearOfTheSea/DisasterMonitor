'use client';

import { formatTime } from '@/shared/model/localTime';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import type {
  ActiveIncident,
  ActiveIncidentsSnapshot,
  CompoundHazardCorrelation,
} from '@/features/incidents/public';
import {
  fetchIncidentWatches,
  fetchIncidentWatchTimeline,
} from '@/features/operations/api/incidentWatches';
import type {
  IncidentWatch,
  IncidentWatchChange,
} from '@/features/operations/model/incidentWatch';
import {
  buildOperationalFindings,
  type OperationalFindingKind,
} from '@/features/operations/model/operationalFinding';
import {
  acknowledgeWatchChanges,
  cachedWatchFindings,
  cacheWatchFindings,
} from '@/features/operations/api/watchFindings';

type FindingsCenterProps = {
  activeSnapshot?: ActiveIncidentsSnapshot;
  displayedIncidents: readonly ActiveIncident[];
  displayedCorrelations: readonly CompoundHazardCorrelation[];
  onSelectIncident: (incident: ActiveIncident) => void;
  onWatchDataChange?: () => void;
  refreshToken?: number;
};

const KIND_LABELS: Record<OperationalFindingKind, string> = {
  watch_change: 'Unread watch change',
  watch_coverage: 'Watch coverage',
  active_coverage: 'Active Incidents coverage',
  active_warning: 'Retrieval warning',
  compound_correlation: 'Descriptive correlation',
};

async function fetchWatchFindingData(signal?: AbortSignal) {
  const watches = await fetchIncidentWatches(signal);
  const watchesWithUnread = watches.filter((watch) => watch.unread_change_count > 0);
  const timelineResults = await Promise.all(
    watchesWithUnread.map(async (watch) => {
      try {
        return {
          changes: await fetchIncidentWatchTimeline(watch.watch_id, signal, {
            unreadOnly: true,
          }),
        };
      } catch (caught) {
        if (caught instanceof DOMException && caught.name === 'AbortError') {
          throw caught;
        }
        return {
          changes: [] as IncidentWatchChange[],
          error:
            caught instanceof Error
              ? caught.message
              : `Timeline for ${watch.watch_id} failed.`,
        };
      }
    }),
  );
  return {
    watches,
    changes: timelineResults.flatMap((result) => result.changes),
    timelineError: timelineResults.find((result) => result.error)?.error,
  };
}

export function FindingsCenter({
  activeSnapshot,
  displayedIncidents,
  displayedCorrelations,
  onSelectIncident,
  onWatchDataChange,
  refreshToken = 0,
}: FindingsCenterProps) {
  const heading = useRef<HTMLHeadingElement>(null);
  const [watches, setWatches] = useState<IncidentWatch[]>([]);
  const [watchChanges, setWatchChanges] = useState<IncidentWatchChange[]>([]);
  const [loading, setLoading] = useState(true);
  const [timelineError, setTimelineError] = useState<string>();
  const [error, setError] = useState<string>();
  const [offlineCachedAt, setOfflineCachedAt] = useState<string>();
  const [markingChangeId, setMarkingChangeId] = useState<string>();

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError(undefined);
    try {
      const result = await fetchWatchFindingData(signal);
      if (signal?.aborted) return;
      setWatches(result.watches);
      setWatchChanges(result.changes);
      cacheWatchFindings(result);
      setOfflineCachedAt(undefined);
      setTimelineError(result.timelineError);
      setError(undefined);
    } catch (caught) {
      if (!(caught instanceof DOMException && caught.name === 'AbortError')) {
        const cached = cachedWatchFindings();
        if (cached) {
          setWatches(cached.value.watches);
          setWatchChanges(cached.value.changes);
          setOfflineCachedAt(cached.cachedAt);
          setTimelineError(cached.value.timelineError);
          setError(undefined);
        } else {
          setError(
            caught instanceof Error ? caught.message : 'Findings failed to load.',
          );
        }
      }
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void fetchWatchFindingData(controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        setWatches(result.watches);
        setWatchChanges(result.changes);
        cacheWatchFindings(result);
        setOfflineCachedAt(undefined);
        setTimelineError(result.timelineError);
        setError(undefined);
      })
      .catch((caught: unknown) => {
        if (!(caught instanceof DOMException && caught.name === 'AbortError')) {
          const cached = cachedWatchFindings();
          if (cached) {
            setWatches(cached.value.watches);
            setWatchChanges(cached.value.changes);
            setOfflineCachedAt(cached.cachedAt);
            setTimelineError(cached.value.timelineError);
            setError(undefined);
          } else {
            setError(
              caught instanceof Error ? caught.message : 'Findings failed to load.',
            );
          }
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [refreshToken]);

  const findings = useMemo(
    () =>
      buildOperationalFindings({
        watches,
        watchChanges,
        activeSnapshot,
        displayedIncidents,
        displayedCorrelations,
      }),
    [activeSnapshot, displayedCorrelations, displayedIncidents, watchChanges, watches],
  );

  const unreadCount = watches.reduce(
    (sum, watch) => sum + watch.unread_change_count,
    0,
  );
  const displayedUnread = findings.filter(
    (finding) => finding.kind === 'watch_change',
  ).length;
  const hasMoreUnread = displayedUnread < unreadCount;

  async function markRead(watchId: string, changeId: string) {
    if (loading || markingChangeId || offlineCachedAt) return;
    setMarkingChangeId(changeId);
    setError(undefined);
    try {
      const result = await acknowledgeWatchChanges(watchId, [changeId]);
      setWatchChanges((current) =>
        current.filter(
          (change) => change.watch_id !== watchId || change.change_id !== changeId,
        ),
      );
      setWatches((current) =>
        current.map((watch) =>
          watch.watch_id === watchId
            ? {
                ...watch,
                unread_change_count: result.unread_change_count,
              }
            : watch,
        ),
      );
      onWatchDataChange?.();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Finding update failed.');
    } finally {
      setMarkingChangeId(undefined);
    }
  }

  return (
    <section className="findings-center" aria-labelledby="findings-center-heading">
      <div className="operations-heading">
        <div>
          <h3 ref={heading} id="findings-center-heading" tabIndex={-1}>
            Findings
          </h3>
          <p>Deterministic views of retained changes, coverage, and correlations.</p>
        </div>
        <button
          type="button"
          onClick={() => void load()}
          disabled={loading || markingChangeId !== undefined}
        >
          Refresh findings
        </button>
      </div>
      {loading && findings.length === 0 ? <p role="status">Loading findings…</p> : null}
      {timelineError ? (
        <div className="assistant-error" role="alert">
          Some watch findings are unavailable: {timelineError}
        </div>
      ) : null}
      {error ? (
        <div className="assistant-error" role="alert">
          {error}
        </div>
      ) : null}
      {offlineCachedAt ? (
        <p role="status">
          Offline · read-only · stale findings cached {formatTime(offlineCachedAt)}.
        </p>
      ) : null}
      {!loading && !error && !timelineError && hasMoreUnread ? (
        <p role="status">
          Showing {displayedUnread} of {unreadCount} unread changes.{' '}
          {offlineCachedAt
            ? 'Reconnect and refresh for more.'
            : displayedUnread
              ? 'Mark displayed changes read to see more.'
              : 'Refresh findings to retry.'}
        </p>
      ) : null}
      {!loading &&
      !error &&
      !timelineError &&
      !hasMoreUnread &&
      findings.length === 0 ? (
        <p className="findings-empty">
          {offlineCachedAt
            ? 'No findings in this cached view.'
            : 'No current findings match this view.'}
        </p>
      ) : null}
      <div className="findings-list">
        {findings.map((finding) => (
          <article
            key={finding.id}
            className={`finding finding-${finding.kind.replaceAll('_', '-')}`}
          >
            <div className="finding-heading">
              <span>{KIND_LABELS[finding.kind]}</span>
              {finding.occurredAt ? (
                <time dateTime={finding.occurredAt}>
                  {formatTime(finding.occurredAt)}
                </time>
              ) : null}
            </div>
            <strong>{finding.title}</strong>
            <p>{finding.detail}</p>
            {finding.sourceIds.length > 0 ? (
              <small>Sources: {finding.sourceIds.join(', ')}</small>
            ) : null}
            <div className="finding-actions">
              {finding.focusIncident ? (
                <button
                  type="button"
                  onClick={() =>
                    onSelectIncident(finding.focusIncident as ActiveIncident)
                  }
                  aria-label={`Focus ${finding.focusIncident.location} on map`}
                >
                  Focus on map
                </button>
              ) : null}
              {finding.kind === 'watch_change' &&
              finding.watchId &&
              finding.changeId ? (
                <button
                  type="button"
                  disabled={
                    loading ||
                    offlineCachedAt !== undefined ||
                    markingChangeId !== undefined
                  }
                  onClick={(event) => {
                    if (event.detail === 0) heading.current?.focus();
                    void markRead(
                      finding.watchId as string,
                      finding.changeId as string,
                    );
                  }}
                  aria-label={`Mark ${finding.title} read`}
                >
                  {markingChangeId === finding.changeId ? 'Marking…' : 'Mark read'}
                </button>
              ) : null}
            </div>
          </article>
        ))}
      </div>
      <p className="findings-limitation">
        Findings add no new facts, rankings, causal claims, or notifications.
      </p>
    </section>
  );
}
