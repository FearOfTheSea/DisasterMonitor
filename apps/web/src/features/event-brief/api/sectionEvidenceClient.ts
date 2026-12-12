import { readApiResponse } from '@/shared/api/readApiResponse';
import { API_BASE_URL } from '@/shared/config/runtime';
import { jsonRequest } from '@/shared/api/http';
import type { StandaloneEvidenceResult } from '@/shared/api/generated/assistant';
export type EvidenceSection = StandaloneEvidenceResult['section'];

export async function fetchSectionEvidence(
  identifier: string,
  section: EvidenceSection,
  signal?: AbortSignal,
  cursor?: string,
): Promise<StandaloneEvidenceResult> {
  const query = cursor ? `?${new URLSearchParams({ cursor })}` : '';
  const response = await fetch(
    `${API_BASE_URL}/incidents/${encodeURIComponent(identifier)}/evidence/${section}${query}`,
    { signal },
  );
  const body = await readApiResponse(
    response,
    'SectionEvidenceResponse',
    'Evidence returned an invalid response.',
  );
  return body.evidence;
}

export async function fetchInspectionExposure(
  identifier: string,
  bounds: [number, number, number, number],
): Promise<StandaloneEvidenceResult> {
  const response = await fetch(
    `${API_BASE_URL}/incidents/${encodeURIComponent(identifier)}/evidence/exposure/inspection`,
    jsonRequest({ bounds }),
  );
  const body = await readApiResponse(
    response,
    'SectionEvidenceResponse',
    'Exposure returned an invalid response.',
  );
  return body.evidence;
}
