import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { ActiveIncident } from '@/features/incidents/model/activeIncidents';
import { DisasterMap } from '@/features/map/ui/DisasterMap';
import type { WeatherAlertsSnapshot } from '@/features/weather/model/weatherAlert';
import type { MapView, SelectedEvent } from '@/shared/types/assistant';
import { TEST_INCIDENT_COUNTRY } from './fixtures/incidents';

const adapterMocks = vi.hoisted(() => ({
  destroy: vi.fn(),
  fitArea: vi.fn(),
  fitInitialWorld: vi.fn(),
  focusActiveIncident: vi.fn(),
  onViewChange: undefined as ((view: MapView) => void) | undefined,
  onSelectIncidentCluster: undefined as ((incidentIds: string[]) => void) | undefined,
  onSelectIncident: undefined as ((incidentId: string) => void) | undefined,
  setActiveIncidents: vi.fn(),
  setCommonOperationalPicture: vi.fn(),
  setCycloneMapLayers: vi.fn(),
  setLayerVisibility: vi.fn(),
  setSatelliteImagery: vi.fn(),
  setSatelliteOpacity: vi.fn(),
  setSelectedIncident: vi.fn(),
  setView: vi.fn(),
  setBasemap: vi.fn(),
  setWeatherAlerts: vi.fn(),
}));

const satelliteClientMocks = vi.hoisted(() => ({
  fetchCatalog: vi.fn(),
}));

vi.mock('@/features/map/api/satelliteImageryClient', async (importOriginal) => {
  const original =
    await importOriginal<typeof import('@/features/map/api/satelliteImageryClient')>();
  return {
    ...original,
    fetchSatelliteTemporalAvailability: satelliteClientMocks.fetchCatalog,
  };
});

vi.mock('@/features/map/adapters/openLayersMapAdapter', () => ({
  OpenLayersMapAdapter: class {
    constructor(options: {
      onViewChange: (view: MapView) => void;
      onSelectIncident: (incidentId: string) => void;
      onSelectIncidentCluster?: (incidentIds: string[]) => void;
    }) {
      adapterMocks.onViewChange = options.onViewChange;
      adapterMocks.onSelectIncident = options.onSelectIncident;
      adapterMocks.onSelectIncidentCluster = options.onSelectIncidentCluster;
    }

    destroy = adapterMocks.destroy;
    fitArea = adapterMocks.fitArea;
    fitInitialWorld = adapterMocks.fitInitialWorld;
    focusActiveIncident = adapterMocks.focusActiveIncident;
    setActiveIncidents = adapterMocks.setActiveIncidents;
    setCommonOperationalPicture = adapterMocks.setCommonOperationalPicture;
    setCycloneMapLayers = adapterMocks.setCycloneMapLayers;
    setLayerVisibility = adapterMocks.setLayerVisibility;
    setSatelliteImagery = adapterMocks.setSatelliteImagery;
    setSatelliteOpacity = adapterMocks.setSatelliteOpacity;
    setSelectedIncident = adapterMocks.setSelectedIncident;
    setView = adapterMocks.setView;
    setBasemap = adapterMocks.setBasemap;
    setWeatherAlerts = adapterMocks.setWeatherAlerts;
  },
}));

describe('DisasterMap assistant focus', () => {
  it('focuses a selected event when its location arrives without refocusing identical geometry', () => {
    const event: ActiveIncident = {
      event_id: 'discovery:selected',
      disaster: 'flood',
      country: TEST_INCIDENT_COUNTRY,
      location: 'Reported district',
      event_time: '2026-08-26T00:00:00Z',
      geometry: null,
      measurements: [],
      provider_ids: [],
      provider_tier: 'secondary',
      source_authority: 'secondary',
      source: {
        source_id: 'report',
        publisher: 'Publisher',
        title: 'Flood report',
        canonical_url: 'https://example.test/report',
        published_at: null,
        updated_at: null,
        retrieved_at: '2026-10-19T00:00:00Z',
        snapshot_id: null,
      },
    };
    const props = {
      onViewChange: vi.fn(),
      onSelectIncident: vi.fn(),
      selectedIncidentId: event.event_id,
    };
    const { rerender } = render(<DisasterMap {...props} activeIncidents={[event]} />);
    adapterMocks.focusActiveIncident.mockClear();
    const located: ActiveIncident = {
      ...event,
      geometry: {
        kind: 'point',
        coordinates: [{ latitude: 28, longitude: 85 }],
        source_id: 'report',
        description: 'Administrative context',
        estimated: true,
      },
    };
    rerender(<DisasterMap {...props} activeIncidents={[located]} />);
    expect(adapterMocks.focusActiveIncident).toHaveBeenCalledOnce();
    expect(adapterMocks.focusActiveIncident).toHaveBeenLastCalledWith(event.event_id);
    rerender(<DisasterMap {...props} activeIncidents={[structuredClone(located)]} />);
    expect(adapterMocks.focusActiveIncident).toHaveBeenCalledOnce();
  });
  it('retains rendered layers when selection callbacks change and calls the latest callback', () => {
    const first = vi.fn();
    const next = vi.fn();
    const view = vi.fn();
    const props = { onSelectIncident: first, onViewChange: view };
    const rendered = render(<DisasterMap {...props} />);
    const selection = adapterMocks.onSelectIncident;
    rendered.rerender(<DisasterMap {...props} onSelectIncident={next} />);
    expect(adapterMocks.destroy).not.toHaveBeenCalled();
    selection?.('discovery:current');
    expect(first).not.toHaveBeenCalled();
    expect(next).toHaveBeenCalledWith('discovery:current');
  });
  afterEach(cleanup);

  beforeEach(() => {
    vi.clearAllMocks();
    satelliteClientMocks.fetchCatalog.mockResolvedValue([
      {
        sourceId: 'nasa-viirs-snpp-true-color',
        availabilityState: 'available',
        defaultTime: 'nasa-viirs-snpp-true-color'.includes('true-color')
          ? '2026-08-20'
          : '2026-08-20T12:00:00Z',
        limitations: [],
      },
      {
        sourceId: 'nasa-modis-terra-true-color',
        availabilityState: 'available',
        defaultTime: 'nasa-modis-terra-true-color'.includes('true-color')
          ? '2026-08-20'
          : '2026-08-20T12:00:00Z',
        limitations: [],
      },
      {
        sourceId: 'nasa-modis-aqua-true-color',
        availabilityState: 'available',
        defaultTime: 'nasa-modis-aqua-true-color'.includes('true-color')
          ? '2026-08-20'
          : '2026-08-20T12:00:00Z',
        limitations: [],
      },
      {
        sourceId: 'nasa-goes-east-geocolor',
        availabilityState: 'available',
        defaultTime: 'nasa-goes-east-geocolor'.includes('true-color')
          ? '2026-08-20'
          : '2026-08-20T12:00:00Z',
        limitations: [],
      },
      {
        sourceId: 'nasa-goes-west-geocolor',
        availabilityState: 'available',
        defaultTime: 'nasa-goes-west-geocolor'.includes('true-color')
          ? '2026-08-20'
          : '2026-08-20T12:00:00Z',
        limitations: [],
      },
      {
        sourceId: 'nasa-himawari-9-visible',
        availabilityState: 'available',
        defaultTime: 'nasa-himawari-9-visible'.includes('true-color')
          ? '2026-08-20'
          : '2026-08-20T12:00:00Z',
        limitations: [],
      },
    ]);
  });

  it('fits each logical area once and refits when its bounds change', () => {
    const onViewChange = vi.fn();
    const onSelectIncident = vi.fn();
    const { rerender, unmount } = render(
      <DisasterMap
        onViewChange={onViewChange}
        onSelectIncident={onSelectIncident}
        areaOfInterest={{ id: 'assistant-1:event:event-1', bounds: [137, 37, 137, 37] }}
      />,
    );

    expect(adapterMocks.fitArea).toHaveBeenCalledTimes(1);
    expect(adapterMocks.fitArea).toHaveBeenLastCalledWith([137, 37, 137, 37], 10);

    rerender(
      <DisasterMap
        onViewChange={onViewChange}
        onSelectIncident={onSelectIncident}
        areaOfInterest={{ id: 'assistant-1:event:event-1', bounds: [137, 37, 137, 37] }}
      />,
    );
    expect(adapterMocks.fitArea).toHaveBeenCalledTimes(1);

    rerender(
      <DisasterMap
        onViewChange={onViewChange}
        onSelectIncident={onSelectIncident}
        areaOfInterest={{
          id: 'assistant-1:event:event-1',
          bounds: [136, 36, 138, 38],
          maxZoom: 8,
        }}
      />,
    );
    expect(adapterMocks.fitArea).toHaveBeenCalledTimes(2);
    expect(adapterMocks.fitArea).toHaveBeenLastCalledWith([136, 36, 138, 38], 8);

    unmount();
    expect(adapterMocks.destroy).toHaveBeenCalledTimes(1);
  });

  it('does not reapply a view that the map has just reported', () => {
    const initialView = { centerLatitude: 21.03, centerLongitude: 105.85, zoom: 10 };
    const reportedView = { centerLatitude: 37.02, centerLongitude: 137.01, zoom: 10 };
    const { rerender } = render(
      <DisasterMap
        onViewChange={vi.fn()}
        onSelectIncident={vi.fn()}
        view={initialView}
      />,
    );

    adapterMocks.setView.mockClear();
    adapterMocks.onViewChange?.(reportedView);
    rerender(
      <DisasterMap
        onViewChange={vi.fn()}
        onSelectIncident={vi.fn()}
        view={reportedView}
      />,
    );

    expect(adapterMocks.setView).not.toHaveBeenCalled();
  });

  it('hands exact renderable incident geometries to a distinct map layer', () => {
    const source = {
      source_id: 'fixture-source',
      publisher: 'Fixture publisher',
      title: 'Fixture source',
      canonical_url: 'https://example.test/incidents',
      published_at: '2026-08-20T02:00:00Z',
      updated_at: '2026-08-20T03:00:00Z',
      retrieved_at: '2026-08-20T04:00:00Z',
      snapshot_id: null,
    };
    const pointGeometry = {
      kind: 'point' as const,
      coordinates: [{ latitude: 10.5, longitude: 20.25 }],
      description: null,
      source_id: source.source_id,
      estimated: false,
    };
    const areaGeometry = {
      kind: 'area' as const,
      coordinates: [
        { latitude: 1, longitude: 2 },
        { latitude: 3, longitude: 4 },
        { latitude: 5, longitude: 6 },
      ],
      description: null,
      source_id: source.source_id,
      estimated: false,
    };
    const incidents: ActiveIncident[] = [
      {
        event_id: 'point-1',
        disaster: 'earthquake',
        country: TEST_INCIDENT_COUNTRY,
        location: 'Point event',
        event_time: '2026-08-20T03:00:00Z',
        geometry: pointGeometry,
        measurements: [],
        provider_ids: [],
        provider_tier: 'secondary',
        source_authority: 'scientific_authority',
        source,
      },
      {
        event_id: 'flood-1',
        disaster: 'flood',
        country: TEST_INCIDENT_COUNTRY,
        location: 'Estimated flood tile',
        event_time: '2026-08-20T02:30:00Z',
        geometry: {
          kind: 'point',
          coordinates: [{ latitude: 32.5, longitude: 133.5 }],
          description: null,
          source_id: source.source_id,
          estimated: true,
        },
        measurements: [],
        provider_ids: [],
        provider_tier: 'primary',
        source_authority: 'scientific_authority',
        source,
      },
      {
        event_id: 'area-1',
        disaster: 'wildfire',
        country: TEST_INCIDENT_COUNTRY,
        location: 'Area event',
        event_time: '2026-08-20T02:00:00Z',
        geometry: areaGeometry,
        measurements: [],
        provider_ids: [],
        provider_tier: 'primary',
        source_authority: 'secondary',
        source,
      },
      {
        event_id: 'descriptive-1',
        disaster: 'flood',
        country: TEST_INCIDENT_COUNTRY,
        location: 'Descriptive event',
        event_time: '2026-08-20T01:00:00Z',
        geometry: {
          kind: 'descriptive',
          coordinates: [],
          description: 'Provider supplied location text',
          source_id: source.source_id,
          estimated: false,
        },
        measurements: [],
        provider_ids: [],
        provider_tier: 'primary',
        source_authority: 'scientific_authority',
        source,
      },
    ];

    render(
      <DisasterMap
        onViewChange={vi.fn()}
        onSelectIncident={vi.fn()}
        activeIncidents={incidents}
        selectedIncidentId="area-1"
      />,
    );

    expect(adapterMocks.setActiveIncidents).toHaveBeenCalledWith([
      { incidentId: 'point-1', disaster: 'earthquake', geometry: pointGeometry },
      {
        incidentId: 'flood-1',
        disaster: 'flood',
        geometry: incidents[1].geometry,
      },
      { incidentId: 'area-1', disaster: 'wildfire', geometry: areaGeometry },
    ]);
    expect(adapterMocks.focusActiveIncident).toHaveBeenCalledWith('area-1');
    expect(adapterMocks.setSelectedIncident).toHaveBeenCalledWith('area-1');
  });

  it('selects the corresponding incident when a map feature is clicked', () => {
    const onSelectIncident = vi.fn();
    render(<DisasterMap onViewChange={vi.fn()} onSelectIncident={onSelectIncident} />);

    adapterMocks.onSelectIncident?.('flood-1');

    expect(onSelectIncident).toHaveBeenCalledWith('flood-1');
  });

  it('lets an operator choose every canonical incident exposed by a cluster', async () => {
    const user = userEvent.setup();
    const onSelectIncident = vi.fn();
    const source = {
      source_id: 'fixture-source',
      publisher: 'Fixture publisher',
      title: 'Fixture source',
      canonical_url: 'https://example.test/incidents',
      published_at: '2026-08-20T02:00:00Z',
      updated_at: null,
      retrieved_at: '2026-08-20T04:00:00Z',
      snapshot_id: null,
    };
    const incidents: ActiveIncident[] = ['first', 'second'].map((eventId, index) => ({
      event_id: eventId,
      disaster: 'earthquake',
      country: TEST_INCIDENT_COUNTRY,
      location: `${eventId} location`,
      event_time: '2026-08-20T03:00:00Z',
      geometry: {
        kind: 'point',
        coordinates: [{ latitude: 10 + index / 100, longitude: 20 }],
        description: null,
        source_id: source.source_id,
        estimated: false,
      },
      measurements: [],
      provider_ids: [`fixture:${eventId}`],
      provider_tier: 'primary',
      source_authority: 'scientific_authority',
      source,
    }));
    render(
      <DisasterMap
        onViewChange={vi.fn()}
        onSelectIncident={onSelectIncident}
        activeIncidents={incidents}
      />,
    );

    act(() => adapterMocks.onSelectIncidentCluster?.(['first', 'second']));

    expect(
      screen.getByRole('complementary', { name: 'Clustered incidents' }),
    ).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'Japan — second location' }));
    expect(onSelectIncident).toHaveBeenCalledWith('second');
    expect(
      screen.queryByRole('complementary', { name: 'Clustered incidents' }),
    ).not.toBeInTheDocument();
  });

  it('renders distinct cyclone layer semantics and clears stale layers', () => {
    const source = {
      source_id: 'noaa-nhc-cyclone-forecast',
      publisher: 'NOAA NHC/CPHC',
      title: 'Advisory products',
      canonical_url: 'https://www.nhc.noaa.gov/fixture.kmz',
      published_at: '2026-08-31T03:00:00Z',
      updated_at: '2026-08-31T03:00:00Z',
      retrieved_at: '2026-08-31T03:05:00Z',
      snapshot_id: null,
    };
    const selectedEvent: SelectedEvent = {
      event_id: 'gdacs:tc:42',
      disaster: 'tropical_cyclone',
      location: 'Pacific Ocean',
      event_time: '2026-08-31T03:00:00Z',
      geometry: null,
      measurements: [],
      provider_ids: ['atcf:EP112026'],
      geography_status: 'worldwide',
      source,
      supplemental_geometry: [
        {
          layer_id: 'provisional',
          semantic_role: 'provisional_track',
          geometry_kind: 'track',
          coordinates: [
            { latitude: 16, longitude: -122, valid_at: '2026-08-30T12:00:00Z' },
            { latitude: 17, longitude: -124, valid_at: '2026-08-31T00:00:00Z' },
          ],
          source,
          issued_at: '2026-08-31T00:00:00Z',
          valid_from: '2026-08-30T12:00:00Z',
          valid_to: '2026-08-31T00:00:00Z',
          storm_id: 'EP112026',
          provisional: true,
          limitation: 'Provisional best-track context, not a forecast.',
          reconciliation: 'Unique identity match.',
          wind_threshold: null,
          wind_threshold_unit: null,
        },
        {
          layer_id: 'forecast',
          semantic_role: 'forecast_track',
          geometry_kind: 'track',
          coordinates: [
            { latitude: 17.2, longitude: -124.4, valid_at: '2026-08-31T12:00:00Z' },
            { latitude: 17.8, longitude: -127, valid_at: '2026-09-01T00:00:00Z' },
          ],
          source,
          issued_at: '2026-08-31T03:00:00Z',
          valid_from: '2026-08-31T12:00:00Z',
          valid_to: '2026-09-01T00:00:00Z',
          storm_id: 'EP112026',
          provisional: false,
          limitation: 'Forecast positions are not an observed storm footprint.',
          reconciliation: 'Unique identity match.',
          wind_threshold: null,
          wind_threshold_unit: null,
        },
        {
          layer_id: 'cone',
          semantic_role: 'uncertainty_area',
          geometry_kind: 'area',
          coordinates: [
            { latitude: 16, longitude: -124, valid_at: null },
            { latitude: 16, longitude: -130, valid_at: null },
            { latitude: 20, longitude: -130, valid_at: null },
          ],
          source,
          issued_at: '2026-08-31T03:00:00Z',
          valid_from: '2026-08-31T03:00:00Z',
          valid_to: '2026-09-05T03:00:00Z',
          storm_id: 'EP112026',
          provisional: false,
          limitation: 'The cone is not an observed storm footprint.',
          reconciliation: 'Unique identity match.',
          wind_threshold: null,
          wind_threshold_unit: null,
        },
      ],
    };

    const { rerender } = render(
      <DisasterMap
        onViewChange={vi.fn()}
        onSelectIncident={vi.fn()}
        selectedEvent={selectedEvent}
      />,
    );

    expect(adapterMocks.setCycloneMapLayers).toHaveBeenCalledWith(
      selectedEvent.supplemental_geometry,
    );
    expect(
      screen
        .getByText('Provisional track')
        .closest('li')
        ?.querySelector('.cyclone-legend-mark'),
    ).toHaveClass('cyclone-legend-provisional_track');
    expect(
      screen
        .getByText('Forecast track')
        .closest('li')
        ?.querySelector('.cyclone-legend-mark'),
    ).toHaveClass('cyclone-legend-forecast_track');
    expect(
      screen
        .getByText('Forecast uncertainty')
        .closest('li')
        ?.querySelector('.cyclone-legend-mark'),
    ).toHaveClass('cyclone-legend-uncertainty_area');
    expect(
      screen.getByText(
        'Forecast and uncertainty geometry are not observed storm footprints.',
      ),
    ).toBeVisible();

    rerender(
      <DisasterMap
        onViewChange={vi.fn()}
        onSelectIncident={vi.fn()}
        selectedEvent={{
          ...selectedEvent,
          event_id: 'earthquake-1',
          disaster: 'earthquake',
          supplemental_geometry: [],
        }}
      />,
    );
    expect(adapterMocks.setCycloneMapLayers).toHaveBeenLastCalledWith([]);
    expect(screen.queryByText('Forecast track')).not.toBeInTheDocument();
  });

  it('switches the one satellite layer and preserves daily versus UTC controls', async () => {
    const user = userEvent.setup();
    render(<DisasterMap onViewChange={vi.fn()} onSelectIncident={vi.fn()} />);

    await user.click(screen.getByRole('button', { name: 'Layers' }));
    await user.click(screen.getByRole('checkbox', { name: 'Satellite imagery' }));
    await waitFor(() =>
      expect(adapterMocks.setSatelliteImagery).toHaveBeenLastCalledWith(
        expect.objectContaining({
          sourceId: 'nasa-viirs-snpp-true-color',
          url: expect.stringContaining('VIIRS_SNPP_CorrectedReflectance_TrueColor'),
        }),
      ),
    );
    expect(screen.getByLabelText('Observation date')).toHaveAttribute('type', 'date');

    await user.selectOptions(
      screen.getByLabelText('Satellite source'),
      'nasa-goes-east-geocolor',
    );
    const utcInput = screen.getByLabelText('Observation date/time (UTC)');
    expect(utcInput).toHaveAttribute('type', 'datetime-local');
    expect(utcInput).toHaveAttribute('step', '600');
    fireEvent.change(utcInput, { target: { value: '2026-08-20T12:20' } });
    await waitFor(() =>
      expect(adapterMocks.setSatelliteImagery).toHaveBeenLastCalledWith(
        expect.objectContaining({
          sourceId: 'nasa-goes-east-geocolor',
          url: expect.stringContaining('2026-08-20T12:20:00Z'),
        }),
      ),
    );

    const activeLayers = adapterMocks.setSatelliteImagery.mock.calls
      .map(([configuration]) => configuration)
      .filter(Boolean);
    expect(activeLayers.at(-1)).toMatchObject({ sourceId: 'nasa-goes-east-geocolor' });
    expect(screen.getByText(/Imagery is not live/i)).toBeVisible();
    expect(screen.getByText(/Requested observation:/i)).toHaveTextContent(
      '2026-08-20T12:20:00Z',
    );
  });

  it('updates imagery opacity and turns the satellite layer off', async () => {
    const user = userEvent.setup();
    render(<DisasterMap onViewChange={vi.fn()} onSelectIncident={vi.fn()} />);

    await user.click(screen.getByRole('button', { name: 'Layers' }));
    await user.click(screen.getByRole('checkbox', { name: 'Satellite imagery' }));
    fireEvent.change(screen.getByLabelText('Satellite opacity'), {
      target: { value: '0.4' },
    });
    expect(adapterMocks.setSatelliteOpacity).toHaveBeenLastCalledWith(0.4);

    await user.click(screen.getByRole('checkbox', { name: 'Satellite imagery' }));
    expect(adapterMocks.setSatelliteImagery).toHaveBeenLastCalledWith(undefined);
  });

  it('keeps retired protected imagery out of the public map catalog', async () => {
    render(<DisasterMap onViewChange={vi.fn()} onSelectIncident={vi.fn()} />);

    await userEvent.setup().click(screen.getByRole('button', { name: 'Layers' }));
    await userEvent
      .setup()
      .click(screen.getByRole('checkbox', { name: 'Satellite imagery' }));
    await waitFor(() => expect(satelliteClientMocks.fetchCatalog).toHaveBeenCalled());
    expect(
      screen.queryByRole('option', { name: 'Copernicus Sentinel-2 True Color' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('option', { name: 'Planet configured mosaic' }),
    ).not.toBeInTheDocument();
    expect(screen.getByLabelText('Interactive map')).toBeInTheDocument();
  });

  it('passes only source weather alert geometry to its layer and labels alert semantics', async () => {
    const snapshot: WeatherAlertsSnapshot = {
      retrieved_at: '2026-09-01T02:00:00Z',
      alerts: [
        {
          provider_alert_id: 'alert-1',
          source_id: 'nws-weather-alerts',
          publisher: 'NOAA/National Weather Service',
          event: 'Tornado Warning',
          headline: 'Tornado Warning issued September 1',
          severity: 'extreme',
          urgency: 'immediate',
          certainty: 'observed',
          sent: '2026-09-01T01:45:00Z',
          effective: '2026-09-01T01:45:00Z',
          onset: '2026-09-01T01:45:00Z',
          expires: '2026-09-01T02:30:00Z',
          affected_area: 'Fixture County',
          geometry: {
            kind: 'polygon',
            rings: [
              [
                { latitude: 35, longitude: -98 },
                { latitude: 36, longitude: -98 },
                { latitude: 35, longitude: -98 },
              ],
            ],
          },
          canonical_url: 'https://api.weather.gov/alerts/urn:fixture',
          retrieved_at: '2026-09-01T02:00:00Z',
          attribution: 'NOAA/National Weather Service',
          limitations: [],
        },
      ],
      coverage: {
        source_id: 'nws-weather-alerts',
        publisher: 'NOAA/National Weather Service',
        state: 'alerts_found',
        detail: 'One active alert was returned.',
        geographic_scope: 'United States land areas served by NWS.',
        limitations: [],
      },
      warnings: [],
    };

    render(
      <DisasterMap
        onViewChange={vi.fn()}
        onSelectIncident={vi.fn()}
        weatherAlerts={{
          ...snapshot,
          alerts: [
            ...snapshot.alerts,
            ...(['expired', 'cancelled'] as const).map((state) => ({
              ...snapshot.alerts[0]!,
              provider_alert_id: state,
              event: state + ' warning',
              lifecycle_state: state,
            })),
          ],
        }}
      />,
    );

    await userEvent.setup().click(screen.getByRole('button', { name: 'Layers' }));
    expect(adapterMocks.setWeatherAlerts).toHaveBeenLastCalledWith(snapshot.alerts);
    expect(screen.getByText('1 active alert · alerts found')).toBeVisible();
    await userEvent
      .setup()
      .click(screen.getByRole('button', { name: 'Browse authoritative alerts' }));
    expect(
      screen.getByRole('complementary', { name: 'Weather alert coverage' }),
    ).toHaveTextContent(
      'official warning areas, not observed disaster event footprints',
    );
    expect(screen.getByText('Tornado Warning')).toBeVisible();
    expect(screen.getByText('expired warning')).toBeVisible();
    expect(screen.getByText('cancelled warning')).toBeVisible();
  });
});
