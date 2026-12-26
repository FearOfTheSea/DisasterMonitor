import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  fetchActiveIncident,
  fetchActiveIncidents,
} from '@/features/incidents/api/incidentsClient';
import type {
  ActiveIncident,
  ActiveIncidentsSnapshot,
  DisasterType,
  IncidentGeometry,
} from '@/features/incidents/model/activeIncidents';
import { SPARSE_INCIDENT_RESPONSE, TEST_INCIDENT_COUNTRY } from './fixtures/incidents';

const DISASTERS: DisasterType[] = [
  'earthquake',
  'flood',
  'wildfire',
  'landslide',
  'tropical_cyclone',
  'volcanic_eruption',
];

function incident(disaster: DisasterType, geometry: IncidentGeometry): ActiveIncident {
  return {
    event_id: `fixture-${disaster}`,
    disaster,
    country: TEST_INCIDENT_COUNTRY,
    location: `${disaster} fixture`,
    event_time: '2026-08-06T02:00:00Z',
    geometry,
    measurements: [],
    provider_ids: [`fixture:${disaster}`],
    provider_tier: 'primary',
    source_authority: 'scientific_authority',
    source: {
      source_id: 'six-hazard-fixture',
      publisher: 'Six hazard fixture',
      title: `${disaster} source record`,
      canonical_url: `https://example.test/${disaster}`,
      published_at: '2026-08-06T02:00:00Z',
      updated_at: '2026-08-06T02:30:00Z',
      retrieved_at: '2026-08-06T03:00:00Z',
      snapshot_id: null,
    },
  };
}

describe('incidentsClient', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('rejects a nonexistent publication date before storing the snapshot', async () => {
    const source = {
      ...SPARSE_INCIDENT_RESPONSE.source,
      published_at: '2026-02-29T00:00:00Z',
    };
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        Response.json({
          retrieved_at: source.retrieved_at,
          incidents: [{ ...SPARSE_INCIDENT_RESPONSE, source }],
        }),
      ),
    );
    await expect(fetchActiveIncidents({})).rejects.toThrow(/invalid response/i);
  });

  it('applies wire defaults to live incidents, coverage, and source evidence', async () => {
    const observation = {
      ...SPARSE_INCIDENT_RESPONSE,
      country: { code: 'JPN', name: 'Japan', association_basis: 'nearby_boundary' },
      geometry: { kind: 'descriptive', source_id: 'fixture' },
      measurements: [{ kind: 'maximum_wind_speed', source_id: 'fixture', value: 12 }],
      evidence_sources: [SPARSE_INCIDENT_RESPONSE.source],
    };
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            retrieved_at: SPARSE_INCIDENT_RESPONSE.source.retrieved_at,
            incidents: [SPARSE_INCIDENT_RESPONSE],
            observations: [observation],
            coverage: [
              {
                disaster: 'flood',
                state: 'degraded',
                incident_count: 1,
                detail: 'Fixture flood coverage was limited.',
              },
            ],
          }),
        ),
      ),
    );
    const result = await fetchActiveIncidents();

    expect(result.warnings).toEqual([]);
    expect(result.correlations).toEqual([]);
    expect(result.incidents[0]).toMatchObject({
      country: null,
      geometry: null,
      measurements: [],
      provider_ids: [],
      source: { published_at: null, updated_at: null, snapshot_id: null },
    });
    expect(result.observations?.[0]).toMatchObject({
      country: { distance_km: null },
      geometry: { coordinates: [], description: null, estimated: false },
      measurements: [{ kind: 'maximum_wind_speed', unit: null }],
      evidence_sources: [{ published_at: null, updated_at: null, snapshot_id: null }],
    });
    expect(result.coverage[0]).toMatchObject({ state: 'degraded', providers: [] });
  });

  it('normalizes full incident detail before opening the selected event', async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValue(new Response(JSON.stringify(SPARSE_INCIDENT_RESPONSE)));
    vi.stubGlobal('fetch', fetcher);
    const incident = await fetchActiveIncident(SPARSE_INCIDENT_RESPONSE.event_id);
    expect(incident).toMatchObject({
      measurements: [],
      provider_ids: [],
      geometry: null,
    });
  });

  it('constructs a bounded Active Incidents request', async () => {
    const responseBody = {
      retrieved_at: '2026-08-20T06:00:00Z',
      incidents: [],
      coverage: [],
      warnings: [],
      correlations: [],
    };
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify(responseBody), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
    vi.stubGlobal('fetch', fetchMock);
    const controller = new AbortController();

    const result = await fetchActiveIncidents({
      timeWindowDays: 5,
      limitPerDisaster: 4,
      signal: controller.signal,
    });

    expect(result).toEqual(responseBody);
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringMatching(/\/incidents\?time_window_days=5&limit_per_disaster=4$/),
      { signal: controller.signal },
    );
  });

  it('sends explicit historical UTC occurrence bounds', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          retrieved_at: '2026-09-15T08:00:00Z',
          incidents: [],
          coverage: [],
          warnings: [],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );
    vi.stubGlobal('fetch', fetchMock);

    await fetchActiveIncidents({
      view: 'historical',
      occurrenceStart: '2026-09-01T00:00:00.000Z',
      occurrenceEnd: '2026-09-02T00:00:00.000Z',
    });

    const url = String(fetchMock.mock.calls[0][0]);
    expect(url).toContain('view=historical');
    expect(url).toContain('occurrence_start=2026-09-01T00%3A00%3A00.000Z');
    expect(url).toContain('occurrence_end=2026-09-02T00%3A00%3A00.000Z');
  });

  it('preserves all six hazard records and per-hazard coverage at the frontend boundary', async () => {
    const geometries: Record<DisasterType, IncidentGeometry> = {
      earthquake: {
        kind: 'point',
        coordinates: [{ latitude: 52, longitude: -170 }],
        description: null,
        source_id: 'six-hazard-fixture',
        estimated: false,
      },
      flood: {
        kind: 'point',
        coordinates: [{ latitude: 15, longitude: 105 }],
        description: null,
        source_id: 'six-hazard-fixture',
        estimated: true,
      },
      wildfire: {
        kind: 'area',
        coordinates: [
          { latitude: -1, longitude: -121 },
          { latitude: 1, longitude: -121 },
          { latitude: 1, longitude: -119 },
          { latitude: -1, longitude: -119 },
        ],
        description: null,
        source_id: 'six-hazard-fixture',
        estimated: false,
      },
      landslide: {
        kind: 'point',
        coordinates: [{ latitude: 23.5, longitude: 121 }],
        description: null,
        source_id: 'six-hazard-fixture',
        estimated: false,
      },
      drought: {
        kind: 'area',
        coordinates: [
          { latitude: 10, longitude: 106 },
          { latitude: 11, longitude: 107 },
          { latitude: 10, longitude: 108 },
        ],
        description: 'Fixture drought indicator region',
        source_id: 'copernicus-global-drought-observatory',
        estimated: false,
      },
      tropical_cyclone: {
        kind: 'track',
        coordinates: [
          { latitude: 20, longitude: 145 },
          { latitude: 20, longitude: 155 },
        ],
        description: null,
        source_id: 'six-hazard-fixture',
        estimated: false,
      },
      volcanic_eruption: {
        kind: 'point',
        coordinates: [{ latitude: -3, longitude: 36 }],
        description: null,
        source_id: 'six-hazard-fixture',
        estimated: false,
      },
    };
    const responseBody: ActiveIncidentsSnapshot = {
      retrieved_at: '2026-08-06T03:00:00Z',
      incidents: DISASTERS.map((disaster) => incident(disaster, geometries[disaster])),
      coverage: DISASTERS.map((disaster) => ({
        disaster,
        state: disaster === 'flood' ? 'degraded' : 'events_found',
        incident_count: 1,
        providers: ['Six hazard fixture'],
        detail:
          disaster === 'flood'
            ? 'Usable flood records remain visible after a provider issue.'
            : 'One usable event record was returned.',
      })),
      warnings: ['Flood fixture coverage is intentionally degraded.'],
      correlations: [],
    };
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify(responseBody), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    );

    const result = await fetchActiveIncidents();

    expect(result).toEqual(responseBody);
    expect(result.incidents.map((item) => item.disaster)).toEqual(DISASTERS);
    expect(
      result.incidents.find((item) => item.disaster === 'flood')?.geometry,
    ).toEqual(geometries.flood);
    expect(
      Object.fromEntries(result.coverage.map((item) => [item.disaster, item.state])),
    ).toEqual({
      earthquake: 'events_found',
      flood: 'degraded',
      wildfire: 'events_found',
      landslide: 'events_found',
      tropical_cyclone: 'events_found',
      volcanic_eruption: 'events_found',
    });
    expect(result.incidents.some((item) => item.disaster === 'flood')).toBe(true);
  });

  it('surfaces a user-safe HTTP failure detail', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({ detail: 'Incident providers are unavailable.' }),
          {
            status: 503,
            headers: { 'Content-Type': 'application/json' },
          },
        ),
      ),
    );

    await expect(fetchActiveIncidents()).rejects.toThrow(
      'Incident providers are unavailable.',
    );
  });
});

it('does not present deferred source details as complete incident evidence', async () => {
  const preview = {
    ...incident('earthquake', {
      kind: 'point',
      coordinates: [],
      description: null,
      source_id: 'source',
      estimated: true,
    }),
    reporting_detail: 'on_selection',
  };
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(new Response(JSON.stringify(preview))),
  );
  await expect(fetchActiveIncident(preview.event_id)).rejects.toThrow(
    'source details are not available yet',
  );
});

const scanId = '11111111-1111-4111-8111-111111111111';
const floodId = `discovery:${scanId}:discovery:flood`;
it.each([
  [floodId, `discovery:${scanId}:discovery:drought`],
  [floodId, 'discovery:22222222-2222-4222-8222-222222222222:discovery:flood'],
  ['discovery:drought', floodId],
  [floodId, 'fixture-sparse-flood'],
])('does not show %s with the evidence from %s', async (requested, returned) => {
  vi.stubGlobal(
    'fetch',
    vi
      .fn()
      .mockResolvedValue(
        Response.json({ ...SPARSE_INCIDENT_RESPONSE, event_id: returned }),
      ),
  );
  await expect(fetchActiveIncident(requested)).rejects.toThrow(/different event/);
});

it.each(['discovery:flood', floodId])(
  'accepts a matching retained lookup for %s',
  async (identifier) => {
    vi.stubGlobal(
      'fetch',
      vi
        .fn()
        .mockResolvedValue(
          Response.json({ ...SPARSE_INCIDENT_RESPONSE, event_id: floodId }),
        ),
    );
    expect((await fetchActiveIncident(identifier)).event_id).toBe(floodId);
  },
);
