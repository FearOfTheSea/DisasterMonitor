import type {
  CountryCatalogStatus,
  EvidenceSnapshot,
  OperatorReviewResult,
  ProviderBudget,
  ProviderFreshness,
} from '@/shared/types/operations';
import { fetchJson, jsonRequest } from '@/shared/api/http';

export async function fetchProviderFreshness(signal?: AbortSignal) {
  return fetchJson<ProviderFreshness[]>('/operations/providers', { signal });
}

export async function fetchProviderBudgets(signal?: AbortSignal) {
  return fetchJson<ProviderBudget[]>('/operations/provider-budgets', { signal });
}

export async function fetchEvidenceHistory(signal?: AbortSignal) {
  return fetchJson<EvidenceSnapshot[]>('/operations/evidence-history?limit=25', {
    signal,
  });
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
