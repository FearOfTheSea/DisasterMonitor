import { fetchJson, jsonRequest } from '@/shared/api/http';
import type {
  FieldReport,
  FieldReportDuplicateCandidate,
  FieldReportReviewOutcome,
  FieldReportReviewRequest,
  FieldReviewCapability,
  NewFieldReportRequest,
} from '@/shared/types/fieldReports';

export async function fetchFieldReports(signal?: AbortSignal) {
  return fetchJson<FieldReport[]>(
    '/field-reports?review_state=pending_review&limit=100',
    { signal },
  );
}

export async function fetchDuplicateCandidates(signal?: AbortSignal) {
  return fetchJson<FieldReportDuplicateCandidate[]>(
    '/field-reports/duplicate-candidates',
    { signal },
  );
}

export async function fetchFieldReviewCapability(signal?: AbortSignal) {
  return fetchJson<FieldReviewCapability>('/field-reports/review-capability', {
    signal,
  });
}

export async function createFieldReport(body: NewFieldReportRequest) {
  return fetchJson<FieldReport>('/field-reports', jsonRequest(body));
}

export async function reviewFieldReport(
  reportId: string,
  body: FieldReportReviewRequest,
) {
  return fetchJson<FieldReportReviewOutcome>(
    `/field-reports/${reportId}/reviews`,
    jsonRequest(body),
  );
}
