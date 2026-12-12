import { readApiResponse } from '@/shared/api/readApiResponse';
import type {
  ApiSchemaName,
  ApiSchemaTypes,
  GroundImageryReadinessResponse,
  GroundImageryRequestResponse,
  GroundImageryPrepareRequest,
  GroundImageryObservationPageResponse,
  GroundImagerySelectionRequest,
  GroundImageryRegionRequest,
  GroundImageryWatchRequest,
  Sensor,
} from '@/shared/api/generated/assistant';
import { jsonRequest } from '@/shared/api/http';
import { API_BASE_URL } from '@/shared/config/runtime';

let desktopScope: string | undefined;
function imageryScope() {
  desktopScope ??= `desktop:${crypto.randomUUID()}`;
  return desktopScope;
}

export async function createGroundImageryRequest(
  incidentId: string,
  signal?: AbortSignal,
): Promise<GroundImageryRequestResponse> {
  const scope = imageryScope();
  return requestJson(
    'GroundImageryRequestResponse',
    requestUrl('/requests'),
    jsonRequest(
      {
        incident_id: incidentId,
        owner_scope: scope,
        idempotency_key: incidentId,
        refresh_if_stale: true,
      },
      { signal },
    ),
  );
}

export async function fetchGroundImageryRequest(
  requestId: string,
  signal?: AbortSignal,
): Promise<GroundImageryRequestResponse> {
  return requestJson('GroundImageryRequestResponse', requestPath(requestId), {
    signal,
  });
}

export async function fetchGroundImageryReadiness(
  signal?: AbortSignal,
): Promise<GroundImageryReadinessResponse> {
  return requestJson('GroundImageryReadinessResponse', requestUrl('/readiness'), {
    signal,
  });
}

export async function refreshGroundImageryRequest(
  requestId: string,
): Promise<GroundImageryRequestResponse> {
  return requestJson(
    'GroundImageryRequestResponse',
    requestPath(requestId, '/refresh'),
    { method: 'POST' },
  );
}

export async function fetchGroundImageryObservations(
  requestId: string,
  sensor: Sensor,
  cursor = '0',
  signal?: AbortSignal,
): Promise<GroundImageryObservationPageResponse> {
  const query = new URLSearchParams({ sensor, cursor, limit: '20' });
  return requestJson(
    'GroundImageryObservationPageResponse',
    requestPath(requestId, `/observations?${query}`),
    { signal },
  );
}

export async function selectGroundImageryObservation(
  requestId: string,
  payload: GroundImagerySelectionRequest,
): Promise<GroundImageryRequestResponse> {
  return requestJson(
    'GroundImageryRequestResponse',
    requestPath(requestId, '/selections'),
    jsonRequest(payload),
  );
}

export async function replaceGroundImageryRegion(
  requestId: string,
  region: GroundImageryRegionRequest['region'],
): Promise<GroundImageryRequestResponse> {
  return requestJson(
    'GroundImageryRequestResponse',
    requestPath(requestId, '/regions'),
    jsonRequest({ region }),
  );
}

export async function setGroundImageryWatch(
  requestId: string,
  enabled: boolean,
): Promise<GroundImageryRequestResponse> {
  const payload: GroundImageryWatchRequest = {
    enabled,
    interval_seconds: null,
  };
  return requestJson(
    'GroundImageryRequestResponse',
    requestPath(requestId, '/watch'),
    jsonRequest(payload, { method: 'PUT' }),
  );
}

export async function prepareGroundImagerySelection(
  requestId: string,
  payload: GroundImageryPrepareRequest,
  signal?: AbortSignal,
): Promise<GroundImageryRequestResponse> {
  return requestJson(
    'GroundImageryRequestResponse',
    requestPath(requestId, '/prepare'),
    jsonRequest(payload, { signal }),
  );
}

export function groundArtifactUrl(
  artifactId: string,
  resource: 'preview.png' | 'tiles/{z}/{x}/{y}.png' | 'download',
): string {
  return requestUrl(`/artifacts/${encodeURIComponent(artifactId)}/${resource}`);
}

function requestUrl(path: string): string {
  return `${API_BASE_URL}/ground-imagery${path}`;
}

function requestPath(requestId: string, suffix = ''): string {
  return requestUrl(`/requests/${encodeURIComponent(requestId)}${suffix}`);
}

async function requestJson<Name extends ApiSchemaName>(
  schema: Name,
  url: string,
  init: RequestInit,
): Promise<ApiSchemaTypes[Name]> {
  let response: Response;
  try {
    response = await fetch(url, init);
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error;
    throw new Error('The Ground view API could not be reached.');
  }
  return readApiResponse(
    response,
    schema,
    'The Ground view API returned an invalid response.',
    `Ground view request failed with status ${response.status}.`,
  );
}
