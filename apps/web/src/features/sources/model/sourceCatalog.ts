import type { SourceCatalogResponse } from '@/shared/api/generated/assistant';

export type SourceCatalogSnapshot = ReturnType<typeof normalizeSourceCatalog>;

export function normalizeSourceCatalog(response: SourceCatalogResponse) {
  return {
    catalog_version: response.catalog_version,
    sources: (response.sources ?? []).map((source) => ({
      ...source,
      country_codes: source.country_codes ?? null,
      documentation_path: source.documentation_path ?? null,
      geographic_scopes: source.geographic_scopes ?? [],
      information_roles: source.information_roles ?? [],
      limitations: source.limitations ?? [],
      stale_threshold_seconds: source.stale_threshold_seconds ?? null,
      supported_disasters: source.supported_disasters ?? [],
      operational_state: {
        ...source.operational_state,
        execution_roles: source.operational_state.execution_roles ?? [],
        provider_tier: source.operational_state.provider_tier ?? null,
      },
    })),
  };
}
