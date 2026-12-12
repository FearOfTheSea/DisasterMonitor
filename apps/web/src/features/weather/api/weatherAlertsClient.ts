import { readApiResponse } from '@/shared/api/readApiResponse';
import type {
  WeatherAlert,
  WeatherAlertGeometry,
  WeatherAlertsSnapshot,
} from '@/features/weather/model/weatherAlert';
import {
  type WeatherAlertGeometryResponse,
  type WeatherAlertResponse,
} from '@/shared/api/generated/assistant';
import { API_BASE_URL } from '@/shared/config/runtime';

const APPROVED_WARNING_HOSTS = new Set([
  'api.weather.gov',
  'feeds.meteoalarm.org',
  'meteoalarm.org',
  'www.meteoalarm.org',
  'tsunami.gov',
  'www.tsunami.gov',
]);

export async function fetchWeatherAlerts(
  signal?: AbortSignal,
): Promise<WeatherAlertsSnapshot> {
  const response = await fetch(`${API_BASE_URL}/weather-alerts`, { signal });
  if (!response.ok) {
    throw new Error(`Weather alerts request failed with status ${response.status}.`);
  }
  const body = await readApiResponse(
    response,
    'WeatherAlertsSnapshotResponse',
    'Weather alerts returned an invalid response.',
  );
  return {
    ...body,
    alerts: (body.alerts ?? []).map(parseAlert),
    warnings: body.warnings ?? [],
    coverage: { ...body.coverage, limitations: body.coverage.limitations ?? [] },
  };
}

function parseAlert(value: WeatherAlertResponse): WeatherAlert {
  if (value.canonical_url && !validCanonicalUrl(value.canonical_url)) {
    throw new Error('Weather alert canonical URL is invalid.');
  }
  return {
    ...value,
    headline: value.headline ?? null,
    sent: value.sent ?? null,
    effective: value.effective ?? null,
    onset: value.onset ?? null,
    expires: value.expires ?? null,
    geometry: parseGeometry(value.geometry ?? null),
    canonical_url: value.canonical_url ?? null,
    limitations: value.limitations ?? [],
  };
}

function parseGeometry(
  value: WeatherAlertGeometryResponse | null,
): WeatherAlertGeometry | null {
  if (value === null) return null;
  const { rings } = value;
  if (!rings?.length) {
    throw new Error('Weather alert geometry is invalid.');
  }
  for (const ring of rings) {
    if (ring.length < 4) {
      throw new Error('Weather alert geometry has an invalid ring.');
    }
    const first = ring[0];
    const last = ring[ring.length - 1];
    if (first.latitude !== last.latitude || first.longitude !== last.longitude) {
      throw new Error('Weather alert geometry ring is not closed.');
    }
  }
  return { kind: 'polygon', rings };
}

function validCanonicalUrl(value: string): boolean {
  try {
    const target = new URL(value);
    return (
      target.protocol === 'https:' &&
      APPROVED_WARNING_HOSTS.has(target.hostname) &&
      target.username === '' &&
      target.password === '' &&
      target.port === ''
    );
  } catch {
    return false;
  }
}
