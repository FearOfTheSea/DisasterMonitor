import { fetchJson, jsonRequest } from '@/shared/api/http';
import type {
  FieldReport,
  FieldReportDuplicateCandidate,
  FieldReportReviewOutcome,
  FieldReportReviewRequest,
  FieldReviewCapability,
  NewFieldReportRequest,
} from '@/shared/types/fieldReports';

function nonempty(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0;
}

function isPendingReport(report: FieldReport) {
  return (
    nonempty(report?.report_id) &&
    report.review_state === 'pending_review' &&
    report.authority === 'unverified' &&
    nonempty(report.report_type) &&
    nonempty(report.text) &&
    nonempty(report.captured_at) &&
    Number.isFinite(Date.parse(report.captured_at)) &&
    nonempty(report.submitter_channel) &&
    ['unknown', 'exact', 'approximate'].includes(report.location_precision) &&
    (report.location_uncertainty_m === null ||
      Number.isFinite(report.location_uncertainty_m)) &&
    (report.import_provenance == null ||
      (nonempty(report.import_provenance.source_system) &&
        nonempty(report.import_provenance.source_record_id)))
  );
}

export async function fetchFieldReports(signal?: AbortSignal) {
  const reports = await fetchJson<FieldReport[]>(
    '/field-reports?review_state=pending_review&limit=100',
    { signal },
  );
  if (
    !Array.isArray(reports) ||
    !reports.every(isPendingReport) ||
    new Set(reports.map((report) => report.report_id)).size !== reports.length
  ) {
    throw new Error('Received an invalid field report queue. Refresh to retry.');
  }
  return reports;
}

export async function fetchDuplicateCandidates(signal?: AbortSignal) {
  const candidates = await fetchJson<FieldReportDuplicateCandidate[]>(
    '/field-reports/duplicate-candidates',
    { signal },
  );
  if (
    !Array.isArray(candidates) ||
    candidates.some(
      (item) =>
        item?.auto_merge !== false ||
        !Array.isArray(item.report_ids) ||
        item.report_ids.length !== 2 ||
        !item.report_ids.every(nonempty) ||
        item.report_ids[0] === item.report_ids[1],
    )
  ) {
    throw new Error('Received invalid duplicate candidates.');
  }
  return candidates;
}

export async function fetchFieldReviewCapability(signal?: AbortSignal) {
  const capability = await fetchJson<FieldReviewCapability>(
    '/field-reports/review-capability',
    {
      signal,
    },
  );
  if (capability?.available === true && capability.reason === null) return capability;
  if (
    capability?.available === false &&
    (capability.reason === 'not_configured' || capability.reason === 'identity_missing')
  )
    return capability;
  throw new Error('Could not verify review access.');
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
