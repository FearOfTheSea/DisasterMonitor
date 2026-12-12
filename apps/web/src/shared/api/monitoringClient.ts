import { readApiResponse } from '@/shared/api/readApiResponse';
import { API_BASE_URL } from '@/shared/config/runtime';
import type { MonitoringReadinessResponse } from '@/shared/api/generated/assistant';

export async function fetchMonitoringReadiness(
  signal?: AbortSignal,
): Promise<MonitoringReadinessResponse> {
  const response = await fetch(`${API_BASE_URL}/operations/monitoring`, { signal });
  return readApiResponse(
    response,
    'MonitoringReadinessResponse',
    'Monitoring availability could not be verified.',
  );
}
