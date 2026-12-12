import { readApiResponse } from '@/shared/api/readApiResponse';
import {
  normalizeSourceCatalog,
  type SourceCatalogSnapshot,
} from '@/features/sources/model/sourceCatalog';
import { API_BASE_URL } from '@/shared/config/runtime';

export async function fetchSourceCatalog(
  signal?: AbortSignal,
): Promise<SourceCatalogSnapshot> {
  const response = await fetch(`${API_BASE_URL}/sources`, { signal });
  if (!response.ok) {
    throw new Error(`Source Catalog request failed with status ${response.status}.`);
  }
  const body = await readApiResponse(
    response,
    'SourceCatalogResponse',
    'Source Catalog returned an invalid response.',
  );
  return normalizeSourceCatalog(body);
}
