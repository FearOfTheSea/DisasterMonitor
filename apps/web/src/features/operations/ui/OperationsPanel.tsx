'use client';

import { FormEvent, useCallback, useEffect, useState } from 'react';

import { timeWithFallback } from '@/shared/model/localTime';
import {
  fetchCountryCatalogStatus,
  fetchEvidenceHistory,
  fetchProviderBudgets,
  fetchProviderFreshness,
  recordOperatorReview,
  requestCountryCatalogUpdate,
} from '@/features/operations/api/operationsClient';
import type { ProviderFreshness } from '@/shared/types/operations';
import type {
  ActiveIncident,
  ActiveIncidentsSnapshot,
  CompoundHazardCorrelation,
  IncidentMapRecord,
} from '@/features/incidents/public';
import { FindingsCenter } from '@/features/operations/ui/FindingsCenter';
import { FieldReportWorkbench } from '@/features/operations/ui/FieldReportWorkbench';
import { IncidentWatches } from '@/features/operations/ui/IncidentWatches';
import { OperatorWorkspace } from '@/features/operations/ui/OperatorWorkspace';
import { PanelCloseButton } from '@/shared/ui/PanelCloseButton';
type OperationsSection =
  | 'watches'
  | 'bookmarks'
  | 'activity'
  | 'field-reports'
  | 'workspace'
  | 'source-health'
  | 'evidence-history'
  | 'maintenance';

const SECTION_DESCRIPTIONS: Record<OperationsSection, string> = {
  watches: 'Monitor places and events within each saved watch scope.',
  bookmarks: 'Return to records you saved for later review.',
  activity: 'Review findings and retained changes within their recorded scope.',
  'field-reports':
    'Create and review field observations with their verification status.',
  workspace: 'Keep investigation notes and checklists separate from evidence.',
  'source-health': 'Inspect provider freshness, failures, and coverage.',
  'evidence-history': 'Review immutable snapshots and record bounded decisions.',
  maintenance: 'Manage the country catalog and inspect provider budgets.',
};

type OperationsPanelProps = {
  evidenceStateVersion?: string;
  selectedIncidentId?: string;
  onClose: () => void;
  onSelectWatchIncident: (incident: IncidentMapRecord) => void;
  activeIncidentsSnapshot?: ActiveIncidentsSnapshot;
  displayedIncidents?: readonly ActiveIncident[];
  displayedCorrelations?: readonly CompoundHazardCorrelation[];
  section?: OperationsSection | 'all';
};

const formatTime = timeWithFallback('Never');

function freshSourceIssue(provider: ProviderFreshness) {
  if (provider.state !== 'fresh') return null;
  const health =
    provider.health_state ?? (provider.consecutive_failures ? 'degraded' : 'healthy');
  return health === 'healthy' ? null : health;
}

function formatDuration(seconds: number | null) {
  if (seconds === null) return 'Not available';
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  const remainingMinutes = minutes % 60;
  return remainingMinutes ? `${hours}h ${remainingMinutes}m` : `${hours}h`;
}

export function OperationsPanel({
  evidenceStateVersion,
  selectedIncidentId,
  onClose,
  onSelectWatchIncident,
  activeIncidentsSnapshot,
  displayedIncidents = [],
  displayedCorrelations = [],
  section = 'all',
}: OperationsPanelProps) {
  const health = useOperationRead(
    section === 'all' || section === 'source-health',
    fetchProviderFreshness,
  );
  const snapshots = useOperationRead(
    section === 'all' || section === 'evidence-history',
    fetchEvidenceHistory,
  );
  const maintenance = section === 'all' || section === 'maintenance';
  const catalog = useOperationRead(maintenance, fetchCountryCatalogStatus);
  const ledger = useOperationRead(maintenance, fetchProviderBudgets);
  const providers = health.data ?? [];
  const history = snapshots.data ?? [];
  const budgets = ledger.data ?? [];
  const countryCatalog = catalog.data;
  const [updateError, setUpdateError] = useState<string | null>(null);
  const [catalogUpdating, setCatalogUpdating] = useState(false);
  const [watchRefreshToken, setWatchRefreshToken] = useState(0);
  const handleWatchDataChange = useCallback(
    () => setWatchRefreshToken((current) => current + 1),
    [],
  );
  const orderedProviders = providers
    .map((provider) => {
      const issue = freshSourceIssue(provider);
      const priority = provider.state !== 'fresh' ? 0 : issue ? 1 : 2;
      return { provider, issue, priority };
    })
    .sort(
      (left, right) =>
        left.priority - right.priority ||
        left.provider.source_id.localeCompare(right.provider.source_id),
    );
  const freshWithIssues = orderedProviders.filter(({ issue }) => issue).length;
  const providerCounts = providers.reduce<Record<ProviderFreshness['state'], number>>(
    (counts, provider) => ({ ...counts, [provider.state]: counts[provider.state] + 1 }),
    { fresh: 0, stale: 0, unavailable: 0, never_ingested: 0 },
  );

  async function updateCountryCatalog() {
    setCatalogUpdating(true);
    setUpdateError(null);
    try {
      catalog.accept(await requestCountryCatalogUpdate());
    } catch (caught) {
      setUpdateError(
        caught instanceof Error ? caught.message : 'Country catalog update failed.',
      );
    } finally {
      setCatalogUpdating(false);
    }
  }

  return (
    <aside
      id="operations-panel"
      className="operations-panel"
      aria-label="Operational evidence status"
    >
      <header className="operations-panel-header">
        <div>
          <h2>
            {section === 'all'
              ? 'Saved & activity'
              : section
                  .replaceAll('-', ' ')
                  .replace(/^./, (letter) => letter.toUpperCase())}
          </h2>
          <p>
            {section === 'all'
              ? 'Follow places and review recent monitoring updates.'
              : SECTION_DESCRIPTIONS[section]}
          </p>
        </div>
        <PanelCloseButton label="Close operations panel" onClick={onClose} />
      </header>
      <div className="operations-scroll">
        {(section === 'all' || section === 'activity') && (
          <FindingsCenter
            activeSnapshot={activeIncidentsSnapshot}
            displayedIncidents={displayedIncidents}
            displayedCorrelations={displayedCorrelations}
            onSelectIncident={onSelectWatchIncident}
            onWatchDataChange={handleWatchDataChange}
            refreshToken={watchRefreshToken}
          />
        )}
        {(section === 'all' || section === 'watches') && (
          <IncidentWatches
            onSelectIncident={onSelectWatchIncident}
            onDataChange={handleWatchDataChange}
            refreshToken={watchRefreshToken}
          />
        )}
        {(section === 'all' || section === 'field-reports') && (
          <FieldReportWorkbench selectedIncidentId={selectedIncidentId} />
        )}
        {(section === 'all' || section === 'workspace' || section === 'bookmarks') && (
          <OperatorWorkspace
            selectedIncidentId={selectedIncidentId}
            section={section === 'bookmarks' ? 'bookmarks' : 'workspace'}
          />
        )}
        {(section === 'all' || section === 'maintenance') && (
          <section className="operations-section">
            <div className="operations-heading">
              <h3>Country catalog automation</h3>
              <button
                type="button"
                onClick={() => void updateCountryCatalog()}
                disabled={catalog.loading || catalogUpdating}
              >
                {catalogUpdating ? 'Updating countries…' : 'Update countries now'}
              </button>
            </div>
            {updateError && <p role="alert">{updateError}</p>}
            <ReadStatus state={catalog} label="country catalog" />
            {catalog.error && (
              <button
                type="button"
                disabled={catalogUpdating}
                onClick={catalog.refresh}
              >
                Retry catalog status
              </button>
            )}
            {countryCatalog ? (
              <div className="catalog-status">
                <div>
                  <strong>{countryCatalog.country_count} active countries</strong>
                  <span className={`freshness freshness-${countryCatalog.state}`}>
                    {countryCatalog.state.replaceAll('_', ' ')}
                  </span>
                </div>
                <small>Version: {countryCatalog.active_version}</small>
                <small>
                  Last successful update: {formatTime(countryCatalog.last_success_at)}
                </small>
                <small>
                  Next automatic attempt: {formatTime(countryCatalog.next_scheduled_at)}
                </small>
                <p role="status">{countryCatalog.message}</p>
                {countryCatalog.failure_code && (
                  <small>Failure code: {countryCatalog.failure_code}</small>
                )}
                {countryCatalog.sources.map((source) => (
                  <small key={source.source_id}>
                    {source.source_id}: {source.version}
                  </small>
                ))}
              </div>
            ) : null}
          </section>
        )}
        {(section === 'all' || section === 'source-health') && (
          <section className="operations-section">
            <div className="operations-heading">
              <h3>Source health &amp; coverage</h3>
              <button
                type="button"
                onClick={health.refresh}
                aria-disabled={health.loading}
                aria-label="Refresh source health"
              >
                Refresh
              </button>
            </div>
            <ReadStatus state={health} label="source health" />
            {providers.length > 0 && (
              <div className="provider-summary" aria-label="Source health summary">
                <span>Sources {providers.length}</span>
                <span
                  className={freshWithIssues ? 'summary-unavailable' : 'summary-fresh'}
                >
                  Fresh {providerCounts.fresh}
                  {freshWithIssues ? ` (${freshWithIssues} with issues)` : ''}
                </span>
                <span className="summary-stale">Stale {providerCounts.stale}</span>
                <span className="summary-unavailable">
                  Unavailable {providerCounts.unavailable}
                </span>
                <span className="summary-never">
                  Never ingested {providerCounts.never_ingested}
                </span>
              </div>
            )}
            <div className="provider-grid">
              {orderedProviders.map(({ provider, issue }) => (
                <article key={provider.source_id} className="provider-status">
                  <div>
                    <strong data-testid="provider-source">{provider.source_id}</strong>
                    <span
                      className={`freshness freshness-${issue ? 'failed' : provider.state}`}
                    >
                      Status: {(issue ?? provider.state).replaceAll('_', ' ')}
                    </span>
                  </div>
                  <small>Evidence time: {formatTime(provider.effective_at)}</small>
                  <small>Evidence age: {formatDuration(provider.age_seconds)}</small>
                  {issue ? (
                    <small>Evidence freshness: fresh</small>
                  ) : (
                    <small>
                      Operational health:{' '}
                      {(provider.health_state ?? provider.state).replaceAll('_', ' ')}
                    </small>
                  )}
                  <small>
                    Source publication age:{' '}
                    {formatDuration(provider.source_publication_age_seconds ?? null)}
                  </small>
                  <small>
                    Retrieval lag:{' '}
                    {formatDuration(provider.retrieval_lag_seconds ?? null)}
                  </small>
                  <small>
                    Parse/admission failures: {provider.parse_failures ?? 0}/
                    {provider.admission_failures ?? 0}
                  </small>
                  <small>Truncated: {provider.truncated ? 'yes' : 'no'}</small>
                  {provider.stale_projection_age_seconds !== null &&
                  provider.stale_projection_age_seconds !== undefined ? (
                    <small>
                      Projection age:{' '}
                      {formatDuration(provider.stale_projection_age_seconds)}
                    </small>
                  ) : null}
                  {provider.hazard ? <small>Hazard: {provider.hazard}</small> : null}
                  <small>Last attempt: {formatTime(provider.last_attempt_at)}</small>
                  <small>Last success: {formatTime(provider.last_success_at)}</small>
                  <small>
                    Expected interval:{' '}
                    {formatDuration(provider.expected_freshness_seconds)}
                  </small>
                  <small>Consecutive failures: {provider.consecutive_failures}</small>
                  {provider.latest_error_code && (
                    <small>Latest error: {provider.latest_error_code}</small>
                  )}
                </article>
              ))}
              {!health.loading && !health.error && providers.length === 0 && (
                <p className="provider-empty">
                  No provider freshness records are available.
                </p>
              )}
            </div>
          </section>
        )}
        {(section === 'all' || section === 'maintenance') && (
          <section className="operations-section">
            <div className="operations-heading">
              <div>
                <h3>Provider budget ledger</h3>
                <p>Reserved work is visible before requests are sent upstream.</p>
              </div>
              <button
                type="button"
                onClick={ledger.refresh}
                aria-label="Refresh provider budgets"
                aria-disabled={ledger.loading}
              >
                Refresh
              </button>
            </div>
            <ReadStatus state={ledger} label="provider budgets" />
            {!ledger.loading && !ledger.error && budgets.length === 0 ? (
              <p>No provider budget windows are active.</p>
            ) : (
              <div className="provider-budget-grid">
                {budgets.map((budget) => (
                  <article
                    key={`${budget.provider_id}:${budget.budget_window}`}
                    className="provider-budget"
                  >
                    <div>
                      <strong>{budget.provider_id}</strong>
                      <span>{budget.budget_window} window</span>
                    </div>
                    <small>
                      Remaining: {budget.remaining_units} / {budget.limit_units} units
                    </small>
                    <small>
                      Reserved/settled/released: {budget.reserved_units}/
                      {budget.settled_units}/{budget.released_units}
                    </small>
                    <small>Resets: {formatTime(budget.reset_at)}</small>
                  </article>
                ))}
              </div>
            )}
          </section>
        )}
        {(section === 'all' || section === 'evidence-history') && (
          <section className="operations-section">
            <div className="operations-heading">
              <h3>Latest immutable snapshots</h3>
              <button
                type="button"
                onClick={snapshots.refresh}
                aria-label="Refresh evidence history"
                aria-disabled={snapshots.loading}
              >
                Refresh
              </button>
            </div>
            <ReadStatus state={snapshots} label="evidence history" />
            {!snapshots.loading && !snapshots.error && history.length === 0 ? (
              <p>No source snapshots have been admitted in this runtime.</p>
            ) : (
              <div className="snapshot-list">
                {history.map((snapshot) => (
                  <article key={snapshot.snapshot_id} className="snapshot-card">
                    <div>
                      <strong>{snapshot.source_id}</strong>
                      <span>
                        {snapshot.content_available ? 'Content retained' : 'Tombstone'}
                      </span>
                    </div>
                    <small>{formatTime(snapshot.effective_at)}</small>
                    <code>{snapshot.payload_sha256}</code>
                    <small>Rights record: {snapshot.rights_id}</small>
                    {snapshot.content_deletion_reason && (
                      <small>Deletion reason: {snapshot.content_deletion_reason}</small>
                    )}
                  </article>
                ))}
              </div>
            )}
          </section>
        )}
        <EvidenceReview
          key={evidenceStateVersion}
          version={evidenceStateVersion}
          active={section === 'all' || section === 'evidence-history'}
        />
      </div>
    </aside>
  );
}

function useOperationRead<T>(
  active: boolean,
  read: (signal?: AbortSignal) => Promise<T>,
) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<string>();
  const [loading, setLoading] = useState(true);
  const [revision, setRevision] = useState(0);
  const accept = useCallback((value: T) => {
    setData(value);
    setError(undefined);
  }, []);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    const { signal } = controller;
    async function load() {
      setLoading(true);
      setError(undefined);
      try {
        const next = await read(signal);
        if (!signal.aborted) accept(next);
      } catch (caught) {
        if (!signal.aborted)
          setError(caught instanceof Error ? caught.message : 'Request failed.');
      } finally {
        if (!signal.aborted) setLoading(false);
      }
    }
    const timer = window.setTimeout(() => void load(), 0);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [active, read, revision, accept]);
  function refresh() {
    if (loading) return;
    setLoading(true);
    setRevision((current) => current + 1);
  }
  return { data, error, loading, refresh, accept };
}

function ReadStatus({
  state,
  label,
}: {
  state: { loading: boolean; error?: string; data: unknown };
  label: string;
}) {
  if (state.loading)
    return (
      <div className="operations-loading" role="status">
        <span className="loading-indicator" aria-hidden="true" />
        Loading {label}…
      </div>
    );
  if (!state.error) return null;
  return (
    <div className="assistant-error" role="alert">
      Could not load {label}. {state.error}
      {state.data !== undefined ? ' Showing previously loaded data.' : ''}
    </div>
  );
}

function EvidenceReview({ version, active }: { version?: string; active: boolean }) {
  const [rationale, setRationale] = useState('');
  const [saving, setSaving] = useState(false);
  const [status, setStatus] = useState('');
  const [error, setError] = useState('');
  async function submitReview(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!version || saving || !rationale.trim()) return;
    setSaving(true);
    setStatus('Recording review…');
    setError('');
    try {
      const result = await recordOperatorReview(version, rationale.trim());
      if (
        result?.state_version !== version ||
        result.decision !== 'reviewed' ||
        !result.operator_id
      ) {
        throw new Error(
          'Review confirmation did not match this evidence state. Check the recorded action before retrying.',
        );
      }
      setStatus(`Review recorded for ${result.operator_id}.`);
      setRationale('');
    } catch (caught) {
      setStatus('');
      setError(
        caught instanceof Error ? caught.message : 'The review could not be recorded.',
      );
    } finally {
      setSaving(false);
    }
  }
  if (!active) return null;
  return (
    <section className="operations-section">
      <h3>Record bounded review</h3>
      <p>
        This records that an evidence state was reviewed. It does not issue a public
        warning or operational command.
      </p>
      {version ? (
        <form className="review-form" onSubmit={submitReview}>
          <small>State: {version}</small>
          <textarea
            aria-label="Review rationale"
            readOnly={saving}
            value={rationale}
            onChange={(event) => setRationale(event.target.value)}
            maxLength={2000}
            rows={3}
            placeholder="Describe the evidence and freshness checked."
          />
          <button type="submit" disabled={saving || !rationale.trim()}>
            Record review
          </button>
          {status && <p role="status">{status}</p>}
          {error && <p role="alert">{error}</p>}
        </form>
      ) : (
        <p>Run an evidence-backed investigation before recording a review.</p>
      )}
    </section>
  );
}
