'use client';

import { timeWithFallback } from '@/shared/model/localTime';
import { HAZARD_OPTIONS, disasterLabel } from '@/shared/model/hazards';
import { FormEvent, useCallback, useEffect, useRef, useState } from 'react';

import { acknowledgeWatchChanges } from '@/features/operations/api/watchFindings';
import {
  createIncidentWatch,
  deleteIncidentWatch,
  fetchIncidentWatches,
  fetchIncidentWatchTimeline,
  setIncidentWatchEnabled,
} from '@/features/operations/api/incidentWatches';
import {
  type IncidentWatch,
  type IncidentWatchChange,
  type IncidentWatchEvent,
  WATCH_COVERAGE_LABELS,
  watchScopeLabel,
} from '@/features/operations/model/incidentWatch';
import { type DisasterType, isRenderableGeometry } from '@/features/incidents/public';
import { useMonitoringReadiness } from '@/shared/hooks/useMonitoringReadiness';
import {
  createRefreshController,
  REFRESH_POLICIES,
  type RefreshController,
} from '@/shared/model/refreshPolicy';

const UNREAD_BATCH_LIMIT = 500;
const formatTime = timeWithFallback('Never');

type IncidentWatchesProps = {
  onSelectIncident: (incident: IncidentWatchEvent) => void;
  refreshToken?: number;
  onDataChange?: () => void;
};

export function IncidentWatches({
  onSelectIncident,
  refreshToken = 0,
  onDataChange,
}: IncidentWatchesProps) {
  const monitoring = useMonitoringReadiness();
  const [watches, setWatches] = useState<IncidentWatch[]>([]);
  const [selectedWatchId, setSelectedWatchId] = useState<string>();
  const [timeline, setTimeline] = useState<IncidentWatchChange[]>([]);
  const [loading, setLoading] = useState(true);
  const timelineHeading = useRef<HTMLHeadingElement>(null);
  const timelineRequest = useRef<AbortController | undefined>(undefined);
  const [timelineError, setTimelineError] = useState<string>();
  const [markingRead, setMarkingRead] = useState(false);
  const [timelineLoading, setTimelineLoading] = useState(false);
  const [error, setError] = useState<string>();
  const [disaster, setDisaster] = useState<DisasterType>('earthquake');
  const [scopeKind, setScopeKind] = useState<'country' | 'worldwide'>('country');
  const [country, setCountry] = useState('');
  const [interval, setInterval] = useState(900);
  const [saving, setSaving] = useState(false);
  const creating = useRef(false);
  const watchRevision = useRef(0);
  const refreshController = useRef<RefreshController | undefined>(undefined);

  const loadWatches = useCallback(async (signal?: AbortSignal) => {
    const revision = watchRevision.current;
    setLoading(true);
    setError(undefined);
    try {
      const records = await fetchIncidentWatches(signal);
      if (!signal?.aborted && revision === watchRevision.current) setWatches(records);
    } catch (caught) {
      if (signal?.aborted || revision !== watchRevision.current) return;
      if (!(caught instanceof DOMException && caught.name === 'AbortError')) {
        setError(caught instanceof Error ? caught.message : 'Incident watches failed.');
      }
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = createRefreshController(
      REFRESH_POLICIES['incident-watches'],
      loadWatches,
      document,
    );
    refreshController.current = controller;
    controller.start();
    return () => {
      timelineRequest.current?.abort();
      controller.stop();
      refreshController.current = undefined;
    };
  }, [loadWatches]);

  useEffect(() => {
    if (refreshToken > 0) void refreshController.current?.refreshNow();
  }, [refreshToken]);

  async function submitCreate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!monitoring.available || creating.current) return;
    if (scopeKind === 'country' && !country.trim()) return;
    creating.current = true;
    setSaving(true);
    setError(undefined);
    try {
      const created = await createIncidentWatch({
        disaster,
        scope:
          scopeKind === 'worldwide'
            ? { kind: 'worldwide' }
            : { kind: 'country', country: country.trim() },
        refresh_interval_seconds: interval,
      });
      watchRevision.current += 1;
      setWatches((current) => [
        created,
        ...current.filter((item) => item.watch_id !== created.watch_id),
      ]);
      setCountry('');
      onDataChange?.();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Watch creation failed.');
    } finally {
      creating.current = false;
      setSaving(false);
    }
  }

  async function showTimeline(watch: IncidentWatch, unreadOnly = false) {
    timelineRequest.current?.abort();
    const controller = new AbortController();
    timelineRequest.current = controller;
    setSelectedWatchId(watch.watch_id);
    setTimeline([]);
    setTimelineError(undefined);
    setTimelineLoading(true);
    try {
      const changes = await fetchIncidentWatchTimeline(
        watch.watch_id,
        controller.signal,
        unreadOnly ? { unreadOnly, limit: UNREAD_BATCH_LIMIT } : undefined,
      );
      if (!controller.signal.aborted) setTimeline(changes);
    } catch (caught) {
      if (!controller.signal.aborted) {
        setTimelineError(
          caught instanceof Error ? caught.message : 'Watch timeline failed.',
        );
      }
    } finally {
      if (!controller.signal.aborted) setTimelineLoading(false);
    }
  }

  async function toggleWatch(watch: IncidentWatch) {
    setError(undefined);
    try {
      const updated = await setIncidentWatchEnabled(watch.watch_id, !watch.enabled);
      watchRevision.current += 1;
      setWatches((current) =>
        current.map((item) => (item.watch_id === updated.watch_id ? updated : item)),
      );
      onDataChange?.();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Watch update failed.');
    }
  }

  async function removeWatch(watch: IncidentWatch) {
    setError(undefined);
    try {
      await deleteIncidentWatch(watch.watch_id);
      watchRevision.current += 1;
      setWatches((current) =>
        current.filter((item) => item.watch_id !== watch.watch_id),
      );
      setSelectedWatchId((current) =>
        current === watch.watch_id ? undefined : current,
      );
      onDataChange?.();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Watch deletion failed.');
    }
  }

  async function markRead() {
    if (!selectedWatchId || timelineLoading || markingRead) return;
    const unreadIds = timeline
      .filter((item) => item.read_at === null)
      .map((item) => item.change_id);
    if (unreadIds.length === 0) return;
    setMarkingRead(true);
    setError(undefined);
    try {
      const result = await acknowledgeWatchChanges(selectedWatchId, unreadIds);
      const readAt = new Date().toISOString();
      setTimeline((current) =>
        current.map((item) =>
          item.watch_id === selectedWatchId && unreadIds.includes(item.change_id)
            ? { ...item, read_at: readAt }
            : item,
        ),
      );
      watchRevision.current += 1;
      setWatches((current) =>
        current.map((item) =>
          item.watch_id === selectedWatchId
            ? { ...item, unread_change_count: result.unread_change_count }
            : item,
        ),
      );
      onDataChange?.();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Timeline update failed.');
    } finally {
      setMarkingRead(false);
    }
  }

  const displayedUnread = timeline.filter((item) => item.read_at === null).length;
  const selectedWatch = watches.find((item) => item.watch_id === selectedWatchId);

  return (
    <section className="incident-watches" aria-labelledby="incident-watches-heading">
      <div className="operations-heading">
        <div>
          <h3 id="incident-watches-heading" tabIndex={-1}>
            Incident watches
          </h3>
          <p>Bounded scheduled monitoring; not complete global surveillance.</p>
        </div>
        <button
          type="button"
          onClick={() => void refreshController.current?.refreshNow()}
          disabled={loading}
        >
          Refresh watches
        </button>
      </div>
      <form className="incident-watch-create" onSubmit={submitCreate}>
        <p role="status">{monitoring.detail}</p>
        <label>
          <span>Watch disaster</span>
          <select
            aria-label="Watch disaster"
            value={disaster}
            onChange={(event) => setDisaster(event.target.value as DisasterType)}
          >
            {HAZARD_OPTIONS.map((item) => (
              <option
                key={item.value}
                value={item.value}
                disabled={item.value === 'drought'}
              >
                {item.label}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>Watch scope</span>
          <select
            aria-label="Watch scope"
            value={scopeKind}
            onChange={(event) =>
              setScopeKind(event.target.value as 'country' | 'worldwide')
            }
          >
            <option value="country">Named country</option>
            <option value="worldwide">Worldwide</option>
          </select>
        </label>
        {scopeKind === 'country' ? (
          <label>
            <span>Country name</span>
            <input
              aria-label="Country name"
              value={country}
              maxLength={200}
              onChange={(event) => setCountry(event.target.value)}
              placeholder="Vietnam"
            />
          </label>
        ) : null}
        <label>
          <span>Refresh interval</span>
          <select
            aria-label="Refresh interval"
            value={interval}
            onChange={(event) => setInterval(Number(event.target.value))}
          >
            <option value="900">15 minutes</option>
            <option value="1800">30 minutes</option>
            <option value="3600">1 hour</option>
            <option value="21600">6 hours</option>
            <option value="86400">24 hours</option>
          </select>
        </label>
        <button
          type="submit"
          disabled={
            !monitoring.available ||
            saving ||
            (scopeKind === 'country' && !country.trim())
          }
        >
          {saving ? 'Creating…' : 'Create watch'}
        </button>
      </form>
      {loading ? (
        <div className="operations-loading" role="status">
          <span className="loading-indicator" aria-hidden="true" />
          <span>Loading incident watches…</span>
        </div>
      ) : null}
      {error ? (
        <div className="assistant-error" role="alert">
          {error}
        </div>
      ) : null}
      {!loading && !error && watches.length === 0 ? (
        <div className="incident-watch-empty">
          <strong>No incident watches have been created.</strong>
          <p>
            {monitoring.available
              ? 'Create one bounded monitoring scope to begin scheduled source checks.'
              : 'Scheduled watches cannot run in this deployment. Manual incident browsing remains available.'}
          </p>
        </div>
      ) : null}
      <div className="incident-watch-list">
        {watches.map((watch) => {
          const label = watchScopeLabel(watch);
          return (
            <article key={watch.watch_id} className="incident-watch-card">
              <div className="incident-watch-card-heading">
                <div>
                  <strong>{label}</strong>
                  <span>{disasterLabel(watch.disaster)}</span>
                </div>
                <span className={watch.enabled ? 'watch-enabled' : 'watch-disabled'}>
                  {watch.enabled ? 'Enabled' : 'Disabled'}
                </span>
              </div>
              <div className="incident-watch-meta">
                <span>
                  {watch.coverage_state
                    ? WATCH_COVERAGE_LABELS[watch.coverage_state]
                    : 'Not checked'}
                </span>
                <span>{watch.unread_change_count} unread</span>
                <span>Last checked: {formatTime(watch.last_checked_at)}</span>
              </div>
              <div className="incident-watch-actions">
                <button
                  type="button"
                  onClick={() => void showTimeline(watch)}
                  aria-pressed={selectedWatchId === watch.watch_id}
                  aria-label={`Show timeline for ${label}`}
                >
                  Timeline
                </button>
                <button
                  type="button"
                  onClick={() => void toggleWatch(watch)}
                  disabled={!watch.enabled && !monitoring.available}
                  aria-label={`${watch.enabled ? 'Disable' : 'Enable'} ${label} watch`}
                >
                  {watch.enabled ? 'Disable' : 'Enable'}
                </button>
                <button
                  type="button"
                  onClick={() => void removeWatch(watch)}
                  aria-label={`Delete ${label} watch`}
                >
                  Delete
                </button>
              </div>
            </article>
          );
        })}
      </div>
      {selectedWatch ? (
        <section className="incident-watch-timeline" aria-label="Watch timeline">
          <div className="operations-heading">
            <h4 tabIndex={-1} ref={timelineHeading}>
              {watchScopeLabel(selectedWatch)} timeline
            </h4>
            <button
              type="button"
              onClick={(event) => {
                if (event.detail === 0) timelineHeading.current?.focus();
                void markRead();
              }}
              disabled={markingRead || !displayedUnread}
            >
              Mark timeline read
            </button>
          </div>
          {timelineLoading ? <p role="status">Loading watch timeline…</p> : null}
          {timelineError ? <p role="alert">{timelineError}</p> : null}
          {!timelineLoading &&
          !timelineError &&
          selectedWatch.unread_change_count > displayedUnread ? (
            <div className="incident-watch-actions">
              <span role="status">
                Showing {displayedUnread} of {selectedWatch.unread_change_count} unread
                changes.
                {displayedUnread >= UNREAD_BATCH_LIMIT
                  ? ' Mark this batch read to load more.'
                  : null}
              </span>
              {displayedUnread < UNREAD_BATCH_LIMIT ? (
                <button
                  type="button"
                  disabled={markingRead}
                  onClick={(event) => {
                    if (event.detail === 0) timelineHeading.current?.focus();
                    void showTimeline(selectedWatch, true);
                  }}
                >
                  Load unread changes
                </button>
              ) : null}
            </div>
          ) : null}
          {!timelineLoading &&
          !timelineError &&
          !selectedWatch.unread_change_count &&
          timeline.length === 0 ? (
            <p>No meaningful source-backed changes have been recorded.</p>
          ) : null}
          <div className="incident-watch-change-list">
            {timeline.map((change) => (
              <article
                key={change.change_id}
                className={`incident-watch-change${change.read_at ? '' : ' incident-watch-change-unread'}`}
              >
                <div>
                  <strong>{change.summary}</strong>
                  <span>{change.read_at ? 'Read' : 'Unread'}</span>
                </div>
                <small>{formatTime(change.created_at)}</small>
                <p>{change.detail}</p>
                {change.source_ids.length > 0 ? (
                  <small>Sources: {change.source_ids.join(', ')}</small>
                ) : null}
                {change.incident ? (
                  <a
                    href={change.incident.source.canonical_url}
                    target="_blank"
                    rel="noreferrer"
                  >
                    {change.incident.source.publisher}
                  </a>
                ) : null}
                {change.incident && isRenderableGeometry(change.incident.geometry) ? (
                  <button
                    type="button"
                    onClick={() =>
                      onSelectIncident(change.incident as IncidentWatchEvent)
                    }
                    aria-label={`Focus ${change.incident.location} on map`}
                  >
                    Focus on map
                  </button>
                ) : null}
              </article>
            ))}
          </div>
        </section>
      ) : null}
    </section>
  );
}
