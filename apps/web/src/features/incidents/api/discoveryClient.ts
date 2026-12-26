import {
  discoveryReference,
  isDiscoveryScanId,
} from '@/features/incidents/model/discoveryReference';
import { readApiResponse } from '@/shared/api/readApiResponse';
import type { ActiveIncidentsSnapshot } from '@/features/incidents/model/activeIncidents';
import {
  matchesApiSchema,
  type DiscoveryScanRequest,
  type DiscoveryScanResponse,
} from '@/shared/api/generated/assistant';
import { jsonRequest } from '@/shared/api/http';
import { API_BASE_URL } from '@/shared/config/runtime';
import { toActiveIncidentsSnapshot } from './incidentResponse';

export type ReportingDays = NonNullable<DiscoveryScanRequest['reporting_days']>;

export type DiscoveryScan = Omit<
  DiscoveryScanResponse,
  'snapshot' | 'reporting_days'
> & {
  snapshot: ActiveIncidentsSnapshot;
  reporting_days: ReportingDays;
};

type ScanScope = Pick<
  DiscoveryScan,
  'interval_start' | 'interval_end' | 'reprocessed_from'
>;

function sameInterval(response: ScanScope, original: ScanScope) {
  return (
    Date.parse(response.interval_start) === Date.parse(original.interval_start) &&
    Date.parse(response.interval_end) === Date.parse(original.interval_end)
  );
}

export { isDiscoveryScanId };

export async function requestDiscoveryScan(
  days: ReportingDays,
  signal?: AbortSignal,
): Promise<DiscoveryScan> {
  return readScan(
    await fetch(
      `${API_BASE_URL}/discovery-scans?reporting_detail=on_selection`,
      jsonRequest({ reporting_days: days }, { signal }),
    ),
    { days },
  );
}

export async function fetchDiscoveryScan(
  id: string,
  signal?: AbortSignal,
  scope?: ScanScope,
): Promise<DiscoveryScan> {
  return readScan(
    await fetch(
      `${API_BASE_URL}/discovery-scans/${encodeURIComponent(id)}?reporting_detail=on_selection`,
      {
        signal,
      },
    ),
    { id, scope },
  );
}

export async function reprocessDiscoveryScan(
  selected: ScanScope & Pick<DiscoveryScan, 'scan_id'>,
  signal?: AbortSignal,
): Promise<DiscoveryScan> {
  const next = await readScan(
    await fetch(
      `${API_BASE_URL}/discovery-scans/${encodeURIComponent(selected.scan_id)}/reprocess?reporting_detail=on_selection`,
      {
        method: 'POST',
        signal,
      },
    ),
  );
  // Reassessing a previous assessment still points back to the first collection.
  const original = selected.reprocessed_from ?? selected.scan_id;
  if (
    next.reprocessed_from?.toLowerCase() !== original.toLowerCase() ||
    !sameInterval(next, selected)
  )
    throw new Error(
      'Reassessment did not match the original scan and reporting interval.',
    );
  return next;
}

export async function continueDiscoveryScan(
  id: string,
  signal?: AbortSignal,
  scope?: ScanScope,
): Promise<DiscoveryScan> {
  return readScan(
    await fetch(
      `${API_BASE_URL}/discovery-scans/${encodeURIComponent(id)}/continue?reporting_detail=on_selection`,
      {
        method: 'POST',
        signal,
      },
    ),
    { id, scope },
  );
}

async function readScan(
  response: Response,
  expected: { id?: string; days?: ReportingDays; scope?: ScanScope } = {},
): Promise<DiscoveryScan> {
  const body = await readApiResponse(
    response,
    'DiscoveryScanResponse',
    'Discovery returned an invalid scan response.',
  );
  const { interval_start, interval_end, reporting_days, snapshot } = body;
  // Both the restore link and the scan routes require a UUID.
  if (!isDiscoveryScanId(body.scan_id))
    throw new Error('Discovery returned an invalid scan identifier.');
  if (
    (expected.id !== undefined &&
      body.scan_id.toLowerCase() !== expected.id.toLowerCase()) ||
    (snapshot.snapshot_version != null && snapshot.snapshot_version !== body.scan_id)
  )
    throw new Error('Discovery returned results for a different scan.');
  const scanId = body.scan_id.toLowerCase();
  for (const rows of [snapshot.incidents, snapshot.observations]) {
    if (rows?.some((row) => discoveryReference(row.event_id)?.scanId !== scanId))
      throw new Error('Discovery returned records for a different scan.');
  }
  if (body.reprocessed_from != null) {
    if (
      !isDiscoveryScanId(body.reprocessed_from) ||
      body.reprocessed_from.toLowerCase() === body.scan_id.toLowerCase()
    )
      throw new Error('Discovery returned an invalid original scan reference.');
    if (expected.days !== undefined)
      throw new Error('Expected a new scan but received reassessed reports.');
  }
  if (
    expected.scope &&
    (!sameInterval(body, expected.scope) ||
      body.reprocessed_from?.toLowerCase() !==
        expected.scope.reprocessed_from?.toLowerCase())
  )
    throw new Error(
      'Updated evidence did not match the original scan and reporting interval.',
    );
  const period = { reporting_days };
  if (
    (expected.days !== undefined && expected.days !== reporting_days) ||
    !matchesApiSchema('DiscoveryScanRequest', period) ||
    Date.parse(interval_end) - Date.parse(interval_start) !==
      reporting_days * 86_400_000
  ) {
    throw new Error('Discovery returned an invalid reporting interval.');
  }
  return {
    ...body,
    reporting_days: period.reporting_days,
    snapshot: toActiveIncidentsSnapshot(snapshot),
  };
}
