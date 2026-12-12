import { API_BASE_URL } from '@/shared/config/runtime';

export class HttpResponseError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = 'HttpResponseError';
  }
}

export async function readJsonResponse<T>(
  response: Response,
  fallbackMessage = `Request failed with status ${response.status}.`,
): Promise<T> {
  let body: unknown;
  try {
    body = await response.json();
  } catch (error) {
    if (!response.ok) {
      throw new HttpResponseError(fallbackMessage, response.status);
    }
    throw error;
  }

  if (!response.ok) {
    throw new HttpResponseError(
      responseDetail(body) ?? fallbackMessage,
      response.status,
    );
  }
  return body as T;
}

function responseDetail(body: unknown): string | undefined {
  if (typeof body !== 'object' || body === null || !('detail' in body)) {
    return undefined;
  }
  const detail = body.detail;
  return typeof detail === 'string' && detail ? detail : undefined;
}

export async function fetchJson<T>(path: string, init?: RequestInit): Promise<T> {
  return readJsonResponse<T>(await fetch(`${API_BASE_URL}${path}`, init));
}

export function jsonRequest(
  body: unknown,
  options?: { method?: 'POST' | 'PUT'; signal?: AbortSignal },
): RequestInit {
  return {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    ...options,
  };
}
