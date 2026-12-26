import type {
  CountryCatalogStatus,
  EvidenceSnapshot,
  OperatorReviewResult,
  ProviderBudget,
  ProviderFreshness,
} from '@/shared/types/operations';
import {
  matchesApiSchema,
  type ApiSchemaName,
  type ApiSchemaTypes,
} from '@/shared/api/generated/assistant';
import { fetchJson, jsonRequest } from '@/shared/api/http';

async function readRows<Name extends ApiSchemaName>(
  path: string,
  schema: Name,
  signal?: AbortSignal,
): Promise<ApiSchemaTypes[Name][]> {
  const data = await fetchJson<unknown>(path, { signal });
  if (
    !Array.isArray(data) ||
    !data.every((row): row is ApiSchemaTypes[Name] => matchesApiSchema(schema, row))
  ) {
    throw new Error('The service returned an invalid list.');
  }
  return data;
}

export async function fetchProviderFreshness(
  signal?: AbortSignal,
): Promise<ProviderFreshness[]> {
  const rows = await readRows(
    '/operations/providers',
    'ProviderFreshnessResponse',
    signal,
  );
  return rows.map((row): ProviderFreshness => {
    const { state } = row;
    if (
      state !== 'fresh' &&
      state !== 'stale' &&
      state !== 'unavailable' &&
      state !== 'never_ingested'
    ) {
      throw new Error('The service returned an invalid freshness state.');
    }
    return {
      ...row,
      state,
      last_attempt_at: row.last_attempt_at ?? null,
      last_success_at: row.last_success_at ?? null,
      effective_at: row.effective_at ?? null,
      age_seconds: row.age_seconds ?? null,
      latest_error_code: row.latest_error_code ?? null,
    };
  });
}

export async function fetchProviderBudgets(
  signal?: AbortSignal,
): Promise<ProviderBudget[]> {
  return readRows('/operations/provider-budgets', 'ProviderBudgetResponse', signal);
}

export async function fetchEvidenceHistory(
  signal?: AbortSignal,
): Promise<EvidenceSnapshot[]> {
  const rows = await readRows(
    '/operations/evidence-history?limit=25',
    'EvidenceSnapshotResponse',
    signal,
  );
  return rows.map((row) => ({
    ...row,
    published_at: row.published_at ?? null,
    observed_at: row.observed_at ?? null,
    content_deleted_at: row.content_deleted_at ?? null,
    content_deletion_reason: row.content_deletion_reason ?? null,
  }));
}

export async function fetchCountryCatalogStatus(signal?: AbortSignal) {
  return fetchJson<CountryCatalogStatus>('/operations/country-catalog', { signal });
}

export async function requestCountryCatalogUpdate() {
  return fetchJson<CountryCatalogStatus>('/operations/country-catalog/update', {
    method: 'POST',
  });
}

export async function recordOperatorReview(stateVersion: string, rationale: string) {
  return fetchJson<OperatorReviewResult>(
    '/operations/operator-actions',
    jsonRequest({
      state_version: stateVersion,
      decision: 'reviewed',
      rationale,
      policy_ids: ['human-review-v1'],
    }),
  );
}
