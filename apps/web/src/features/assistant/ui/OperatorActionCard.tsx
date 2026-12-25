'use client';

import { useState } from 'react';

import {
  createIncidentWatch,
  fetchIncidentWatches,
} from '@/features/operations/public';
import type { IncidentWatch } from '@/features/operations/public';
import type { CreateIncidentWatchOperatorActionResponse } from '@/shared/api/generated/assistant';

type OperatorActionCardProps = {
  action: CreateIncidentWatchOperatorActionResponse;
  onWatchReady?: () => void;
};

export function OperatorActionCard({ action, onWatchReady }: OperatorActionCardProps) {
  const [saving, setSaving] = useState(false);
  const [outcome, setOutcome] = useState<string>();
  const [error, setError] = useState<string>();
  const country =
    action.scope.country_name?.trim() || action.scope.country_code?.trim();
  const scopeLabel = action.scope.kind === 'worldwide' ? 'Worldwide' : country;

  async function confirm() {
    if (saving || outcome) return;
    if (action.scope.kind === 'country' && !country) {
      setError('The confirmed country scope is incomplete.');
      return;
    }
    setSaving(true);
    setError(undefined);
    try {
      const existingWatches = await fetchIncidentWatches();
      const matches = existingWatches.filter((watch) => isExactWatch(watch, action));
      if (matches.length) {
        setOutcome(
          matches.some((watch) => watch.enabled)
            ? 'Incident Watch already active'
            : 'Incident Watch paused',
        );
        onWatchReady?.();
        return;
      }
      await createIncidentWatch({
        disaster: action.disaster,
        scope:
          action.scope.kind === 'worldwide'
            ? { kind: 'worldwide' }
            : { kind: 'country', country: country as string },
        refresh_interval_seconds: action.refresh_interval_seconds,
      });
      setOutcome('Incident Watch created');
      onWatchReady?.();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Watch creation failed.');
    } finally {
      setSaving(false);
    }
  }

  return (
    <article className="operator-action-card" aria-label="Incident Watch confirmation">
      <h3>{action.label}</h3>
      <p>
        Disaster: <strong>{action.disaster}</strong>
      </p>
      <p>
        Scope: <strong>{scopeLabel ?? 'Unavailable'}</strong>
        {action.scope.kind === 'country' &&
        action.scope.country_name?.trim() &&
        action.scope.country_code
          ? ` (${action.scope.country_code})`
          : ''}
      </p>
      <p>
        Refresh interval:{' '}
        <strong>{formatRefreshInterval(action.refresh_interval_seconds)}</strong>
      </p>
      <p>This creates persistent bounded monitoring.</p>
      <button
        type="button"
        onClick={() => void confirm()}
        disabled={saving || Boolean(outcome)}
      >
        {saving
          ? 'Creating Incident Watch…'
          : (outcome ?? 'Confirm and create Incident Watch')}
      </button>
      {error && <p role="alert">{error}</p>}
    </article>
  );
}

function isExactWatch(
  watch: IncidentWatch,
  action: CreateIncidentWatchOperatorActionResponse,
): boolean {
  if (
    watch.disaster !== action.disaster ||
    watch.refresh_interval_seconds !== action.refresh_interval_seconds ||
    watch.scope.kind !== action.scope.kind
  ) {
    return false;
  }
  if (action.scope.kind === 'worldwide') return true;
  const code = action.scope.country_code?.trim().toUpperCase();
  const existingCode = watch.scope.country_code?.trim().toUpperCase();
  if (code && existingCode) return code === existingCode;
  const name = action.scope.country_name?.trim().toLowerCase();
  return Boolean(name && name === watch.scope.country_name?.trim().toLowerCase());
}

function formatRefreshInterval(seconds: number): string {
  const labels: Record<number, string> = {
    900: '900 seconds (15 minutes)',
    1800: '1,800 seconds (30 minutes)',
    3600: '3,600 seconds (1 hour)',
    21600: '21,600 seconds (6 hours)',
    86400: '86,400 seconds (24 hours)',
  };
  return labels[seconds] ?? `${seconds} seconds`;
}
