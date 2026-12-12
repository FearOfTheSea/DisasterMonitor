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

export async function requestDiscoveryScan(
  days: ReportingDays,
  signal?: AbortSignal,
): Promise<DiscoveryScan> {
  return readScan(
    await fetch(
      `${API_BASE_URL}/discovery-scans?reporting_detail=on_selection`,
      jsonRequest({ reporting_days: days }, { signal }),
    ),
  );
}

export async function fetchDiscoveryScan(
  id: string,
  signal?: AbortSignal,
): Promise<DiscoveryScan> {
  return readScan(
    await fetch(
      `${API_BASE_URL}/discovery-scans/${encodeURIComponent(id)}?reporting_detail=on_selection`,
      {
        signal,
      },
    ),
  );
}

export async function reprocessDiscoveryScan(
  id: string,
  signal?: AbortSignal,
): Promise<DiscoveryScan> {
  return readScan(
    await fetch(
      `${API_BASE_URL}/discovery-scans/${encodeURIComponent(id)}/reprocess?reporting_detail=on_selection`,
      {
        method: 'POST',
        signal,
      },
    ),
  );
}

export async function continueDiscoveryScan(
  id: string,
  signal?: AbortSignal,
): Promise<DiscoveryScan> {
  return readScan(
    await fetch(
      `${API_BASE_URL}/discovery-scans/${encodeURIComponent(id)}/continue?reporting_detail=on_selection`,
      {
        method: 'POST',
        signal,
      },
    ),
  );
}

async function readScan(response: Response): Promise<DiscoveryScan> {
  const body = await readApiResponse(
    response,
    'DiscoveryScanResponse',
    'Discovery returned an invalid scan response.',
  );
  const { interval_start, interval_end, reporting_days, snapshot } = body;
  const period = { reporting_days };
  if (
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
