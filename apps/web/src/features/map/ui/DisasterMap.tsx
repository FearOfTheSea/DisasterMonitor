'use client';

import {
  useCallback,
  useEffect,
  useEffectEvent,
  useMemo,
  useRef,
  useState,
} from 'react';
import 'ol/ol.css';

import {
  OpenLayersMapAdapter,
  type SatelliteLayerConfiguration,
} from '@/features/map/adapters/openLayersMapAdapter';
import type { IncidentMapRecord } from '@/features/incidents/public';
import type { AssistantMapAreaOfInterest } from '@/features/map/model/assistantMapFocus';
import { activeIncidentMapFeatures } from '@/features/map/model/activeIncidentMap';
import { cycloneMapLayers } from '@/features/map/model/cycloneMapLayers';
import { DEFAULT_MAP_VIEW } from '@/features/map/model/mapView';
import {
  createDefaultMapLayerState,
  MAP_TIME_WINDOWS,
  setMapTimeWindow,
  type MapLayerState,
} from '@/features/map/model/mapLayerState';
import { REGIONAL_PRESETS } from '@/features/map/model/regionalPresets';
import { MapLayerControls } from '@/features/map/ui/MapLayerControls';
import { fetchSatelliteTemporalAvailability } from '@/features/map/api/satelliteImageryClient';
import {
  SATELLITE_IMAGERY_SOURCES,
  buildNasaGibsTileUrl,
  type SatelliteMapState,
  type SatelliteImagerySource,
  type SatelliteSourceId,
  validObservationTime,
} from '@/features/map/model/satelliteImagery';
import type {
  RegionalPresetId,
  RegionalSelection,
} from '@/features/map/model/regionalPresets';
import type { WeatherAlertsSnapshot } from '@/features/weather/public';
import type {
  CommonOperationalPicture,
  CycloneMapLayer,
  MapView,
  SelectedEvent,
} from '@/shared/types/assistant';
import {
  createRefreshController,
  REFRESH_POLICIES,
} from '@/shared/model/refreshPolicy';
import {
  CommonOperationalPictureLegend,
  CycloneLegend,
  IncidentClusterPicker,
  SatelliteImageryControls,
  WeatherAlertCoverage,
} from '@/features/map/ui/DisasterMapPanels';

const DEFAULT_SATELLITE_SOURCE: SatelliteSourceId = 'nasa-viirs-snpp-true-color';
const DEFAULT_SATELLITE_OPACITY = 0.75;
const EMPTY_ACTIVE_INCIDENTS: IncidentMapRecord[] = [];

function sameMapView(first: MapView, second: MapView): boolean {
  return (
    Math.abs(first.centerLatitude - second.centerLatitude) < 0.0001 &&
    Math.abs(first.centerLongitude - second.centerLongitude) < 0.0001 &&
    Math.abs(first.zoom - second.zoom) < 0.01
  );
}

type DisasterMapProps = {
  onViewChange: (view: MapView) => void;
  onSelectIncident: (incidentId: string) => void;
  commonOperationalPicture?: CommonOperationalPicture;
  areaOfInterest?: AssistantMapAreaOfInterest;
  activeIncidents?: IncidentMapRecord[];
  selectedIncidentId?: string;
  selectedEvent?: SelectedEvent;
  standaloneCycloneLayers?: CycloneMapLayer[];
  layerState?: MapLayerState;
  showTimeControls?: boolean;
  onLayerStateChange?: (state: MapLayerState) => void;
  correlationCount?: number;
  view?: MapView;
  regionalSelection?: RegionalSelection;
  onRegionalSelectionChange?: (preset: RegionalPresetId) => void;
  satelliteState?: SatelliteMapState;
  onSatelliteStateChange?: (state: SatelliteMapState) => void;
  weatherAlerts?: WeatherAlertsSnapshot;
  focusRequestToken?: number;
  basemap?: 'atlas' | 'streets';
  onBasemapChange?: (basemap: 'atlas' | 'streets') => void;
};

export function DisasterMap({
  onViewChange,
  onSelectIncident,
  commonOperationalPicture,
  areaOfInterest,
  activeIncidents = EMPTY_ACTIVE_INCIDENTS,
  selectedIncidentId,
  selectedEvent,
  standaloneCycloneLayers,
  layerState: controlledLayerState,
  showTimeControls = true,
  onLayerStateChange,
  correlationCount = 0,
  view,
  regionalSelection = 'custom',
  onRegionalSelectionChange,
  satelliteState: controlledSatelliteState,
  onSatelliteStateChange,
  weatherAlerts,
  focusRequestToken = 0,
  basemap = 'atlas',
  onBasemapChange,
}: DisasterMapProps) {
  const mapElement = useRef<HTMLDivElement>(null);
  const adapter = useRef<OpenLayersMapAdapter | null>(null);
  const fittedAreaKey = useRef<string | undefined>(undefined);
  const shouldFitInitialWorld = useRef(false);
  const [uncontrolledLayerState, setUncontrolledLayerState] = useState(
    createDefaultMapLayerState,
  );
  const layerState = controlledLayerState ?? uncontrolledLayerState;
  const changeLayerState = onLayerStateChange ?? setUncontrolledLayerState;
  const satelliteEnabled = layerState.visibility['satellite-imagery'];
  const [clusterIncidentIds, setClusterIncidentIds] = useState<string[]>([]);
  const [atlasError, setAtlasError] = useState(false);
  const [atlasLoading, setAtlasLoading] = useState(true);
  const [regionsOpen, setRegionsOpen] = useState(false);
  const regionsRef = useRef<HTMLDivElement>(null);
  const regionsButtonRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!regionsOpen) return;
    const dismiss = (event: MouseEvent | KeyboardEvent) => {
      if (event instanceof KeyboardEvent) {
        if (event.key === 'Escape') {
          setRegionsOpen(false);
          regionsButtonRef.current?.focus();
        }
      } else if (
        event.target instanceof Node &&
        !regionsRef.current?.contains(event.target)
      ) {
        setRegionsOpen(false);
      }
    };
    document.addEventListener('mousedown', dismiss);
    document.addEventListener('keydown', dismiss);
    return () => {
      document.removeEventListener('mousedown', dismiss);
      document.removeEventListener('keydown', dismiss);
    };
  }, [regionsOpen]);
  const [uncontrolledSatelliteState, setUncontrolledSatelliteState] =
    useState<SatelliteMapState>(() => {
      const source = SATELLITE_IMAGERY_SOURCES.find(
        (item) => item.id === DEFAULT_SATELLITE_SOURCE,
      ) as SatelliteImagerySource;
      return {
        sourceId: source.id,
      };
    });
  const satelliteState = controlledSatelliteState ?? uncontrolledSatelliteState;
  const changeSatelliteState = onSatelliteStateChange ?? setUncontrolledSatelliteState;
  const satelliteSourceId = satelliteState.sourceId;
  const [satelliteOpacity, setSatelliteOpacity] = useState(DEFAULT_SATELLITE_OPACITY);
  const [satelliteSources, setSatelliteSources] = useState(() =>
    SATELLITE_IMAGERY_SOURCES.map((source) => ({ ...source })),
  );
  const [catalogUnavailable, setCatalogUnavailable] = useState(false);
  const loadSatelliteCatalog = useCallback(async (signal: AbortSignal) => {
    try {
      const availability = await fetchSatelliteTemporalAvailability(signal);
      if (signal.aborted) return;
      const byId = new Map(availability.map((item) => [item.sourceId, item]));
      setSatelliteSources((current) =>
        current.map((source) => ({
          ...source,
          ...byId.get(source.id),
        })),
      );
      setCatalogUnavailable(false);
    } catch {
      if (signal.aborted) return;
      setCatalogUnavailable(true);
    }
  }, []);
  const activeWarnings = useMemo(
    () =>
      weatherAlerts?.alerts.filter(
        (alert) => (alert.lifecycle_state ?? 'active') === 'active',
      ) ?? [],
    [weatherAlerts?.alerts],
  );
  const incidentFeatures = useMemo(
    () => activeIncidentMapFeatures(activeIncidents),
    [activeIncidents],
  );
  const cycloneLayers = useMemo(
    () => standaloneCycloneLayers ?? cycloneMapLayers(selectedEvent),
    [selectedEvent, standaloneCycloneLayers],
  );
  const selectedSatelliteSource = useMemo(
    () =>
      satelliteSources.find((source) => source.id === satelliteSourceId) ??
      satelliteSources[0],
    [satelliteSourceId, satelliteSources],
  );
  const requestedObservationTime =
    satelliteState.observationTime ?? selectedSatelliteSource.defaultTime;
  const [missingTilesFor, setMissingTilesFor] = useState<string>();
  const satelliteTileKey = `${satelliteSourceId}:${requestedObservationTime}`;
  const initialView = useRef(view ?? DEFAULT_MAP_VIEW);
  const selectMapIncident = useEffectEvent(onSelectIncident);
  const lastReportedView = useRef(view ?? DEFAULT_MAP_VIEW);
  const handleViewChange = useCallback(
    (nextView: MapView) => {
      lastReportedView.current = nextView;
      onViewChange(nextView);
    },
    [onViewChange],
  );
  const reportMapView = useEffectEvent(handleViewChange);
  const satelliteLayerConfiguration = useMemo<
    SatelliteLayerConfiguration | undefined
  >(() => {
    if (
      !satelliteEnabled ||
      !selectedSatelliteSource.available ||
      !validObservationTime(selectedSatelliteSource, requestedObservationTime)
    ) {
      return undefined;
    }
    const url = buildNasaGibsTileUrl(
      selectedSatelliteSource.id,
      requestedObservationTime as string,
    );
    return {
      sourceId: selectedSatelliteSource.id,
      url,
      attribution: selectedSatelliteSource.attribution,
      maximumUsefulZoom: selectedSatelliteSource.maximumUsefulZoom,
      opacity: DEFAULT_SATELLITE_OPACITY,
      onTileError: () => setMissingTilesFor(satelliteTileKey),
    };
  }, [
    satelliteEnabled,
    requestedObservationTime,
    selectedSatelliteSource,
    satelliteTileKey,
  ]);

  useEffect(() => {
    const controller = createRefreshController(
      REFRESH_POLICIES['satellite-availability'],
      loadSatelliteCatalog,
      document,
    );
    controller.start();
    return () => controller.stop();
  }, [loadSatelliteCatalog]);

  useEffect(() => {
    if (!mapElement.current) {
      return;
    }
    adapter.current = new OpenLayersMapAdapter({
      target: mapElement.current,
      initialView: initialView.current,
      onViewChange: (next) => reportMapView(next),
      onSelectIncident: (identifier) => selectMapIncident(identifier),
      onSelectIncidentCluster: setClusterIncidentIds,
      onAtlasError: () => {
        setAtlasError(true);
        setAtlasLoading(false);
      },
      onAtlasReady: () => setAtlasLoading(false),
    });
    const parameters = new URLSearchParams(window.location.search);
    shouldFitInitialWorld.current = !['c', 'z', 'r'].some((key) => parameters.has(key));
    const fitTimer = window.setTimeout(() => {
      if (shouldFitInitialWorld.current) {
        adapter.current?.fitInitialWorld();
        shouldFitInitialWorld.current = false;
      }
    }, 50);
    return () => {
      window.clearTimeout(fitTimer);
      adapter.current?.destroy();
      adapter.current = null;
      fittedAreaKey.current = undefined;
    };
  }, []);

  useEffect(() => {
    const target = mapElement.current;
    if (!target || typeof ResizeObserver === 'undefined') {
      return;
    }
    const observer = new ResizeObserver(() => {
      adapter.current?.updateSize();
      if (shouldFitInitialWorld.current) {
        adapter.current?.fitInitialWorld();
        shouldFitInitialWorld.current = false;
      }
    });
    observer.observe(target);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    adapter.current?.setCommonOperationalPicture(commonOperationalPicture);
  }, [commonOperationalPicture]);

  useEffect(() => {
    adapter.current?.setCycloneMapLayers(cycloneLayers);
  }, [cycloneLayers]);

  useEffect(() => {
    adapter.current?.setActiveIncidents(incidentFeatures);
  }, [incidentFeatures]);

  useEffect(() => {
    adapter.current?.setWeatherAlerts(activeWarnings);
  }, [activeWarnings]);

  useEffect(() => {
    if (!view || sameMapView(view, lastReportedView.current)) {
      return;
    }
    adapter.current?.setView(view);
    lastReportedView.current = view;
  }, [view]);

  useEffect(() => {
    adapter.current?.setLayerVisibility(layerState.visibility);
  }, [layerState.visibility]);

  useEffect(() => {
    adapter.current?.setBasemap(basemap);
  }, [basemap]);

  useEffect(() => {
    adapter.current?.setSelectedIncident(selectedIncidentId);
  }, [focusRequestToken, selectedIncidentId]);

  useEffect(() => {
    adapter.current?.setSatelliteImagery(satelliteLayerConfiguration);
  }, [satelliteLayerConfiguration]);

  useEffect(() => {
    adapter.current?.setSatelliteOpacity(satelliteOpacity);
  }, [satelliteOpacity, satelliteLayerConfiguration]);

  const selectedGeometryKey = JSON.stringify(
    incidentFeatures.find((item) => item.incidentId === selectedIncidentId)?.geometry,
  );
  useEffect(() => {
    if (selectedIncidentId) {
      adapter.current?.focusActiveIncident(selectedIncidentId);
    }
  }, [selectedIncidentId, selectedGeometryKey]);

  useEffect(() => {
    if (!areaOfInterest || !adapter.current) {
      return;
    }
    const maxZoom = areaOfInterest.maxZoom ?? 10;
    const key = `${areaOfInterest.id}:${areaOfInterest.bounds.join(',')}:${maxZoom}`;
    if (fittedAreaKey.current === key) {
      return;
    }
    adapter.current.fitArea(areaOfInterest.bounds, maxZoom);
    fittedAreaKey.current = key;
  }, [areaOfInterest]);

  const runtimeDetails = useMemo(
    () =>
      ({
        'active-incidents': {
          available: true,
          availabilityLabel: `${activeIncidents.length} displayed record${activeIncidents.length === 1 ? '' : 's'}`,
        },
        'satellite-imagery': {
          available: selectedSatelliteSource.available,
          availabilityLabel: selectedSatelliteSource.available
            ? selectedSatelliteSource.provider
            : 'Provider unavailable',
          sourceDetail: `${selectedSatelliteSource.provider}. ${selectedSatelliteSource.attribution}`,
          freshnessDetail: `Requested observation: ${requestedObservationTime ?? 'not selected'}. Available observation time is not reported by this client.`,
          attribution: selectedSatelliteSource.attribution,
        },
        'authoritative-weather-alerts': {
          available:
            weatherAlerts?.coverage.state === 'alerts_found' ||
            weatherAlerts?.coverage.state === 'no_active_alerts',
          availabilityLabel: weatherAlerts
            ? `${activeWarnings.length} active alert${activeWarnings.length === 1 ? '' : 's'} · ${weatherAlerts.coverage.state.replaceAll('_', ' ')}`
            : 'Coverage not loaded',
          sourceDetail: weatherAlerts
            ? `${weatherAlerts.coverage.publisher}. ${weatherAlerts.coverage.geographic_scope}`
            : undefined,
          freshnessDetail: weatherAlerts
            ? `Retrieved ${weatherAlerts.retrieved_at}. ${weatherAlerts.coverage.detail}`
            : undefined,
          attribution: weatherAlerts?.coverage.publisher,
        },
        'cop-evidence': {
          available: Boolean(commonOperationalPicture),
          availabilityLabel: commonOperationalPicture
            ? `${commonOperationalPicture.layers.length} retained layer${commonOperationalPicture.layers.length === 1 ? '' : 's'}`
            : 'No current data',
        },
        'cyclone-supplemental': {
          available: cycloneLayers.length > 0,
          availabilityLabel:
            cycloneLayers.length > 0
              ? `${cycloneLayers.length} retained layer${cycloneLayers.length === 1 ? '' : 's'}`
              : 'No current data',
          sourceDetail:
            cycloneLayers.length > 0
              ? [...new Set(cycloneLayers.map((layer) => layer.source.publisher))].join(
                  ', ',
                )
              : undefined,
        },
        'compound-correlations': {
          available: correlationCount > 0,
          availabilityLabel:
            correlationCount > 0
              ? `${correlationCount} displayed correlation${correlationCount === 1 ? '' : 's'}`
              : 'No current data',
        },
      }) as const,
    [
      activeIncidents.length,
      activeWarnings.length,
      commonOperationalPicture,
      correlationCount,
      cycloneLayers,
      requestedObservationTime,
      selectedSatelliteSource,
      weatherAlerts,
    ],
  );
  const clusteredIncidents = useMemo(() => {
    const incidentsById = new Map(
      activeIncidents.map((incident) => [incident.event_id, incident]),
    );
    return clusterIncidentIds.flatMap((incidentId) => {
      const incident = incidentsById.get(incidentId);
      return incident ? [{ incidentId, incident }] : [];
    });
  }, [activeIncidents, clusterIncidentIds]);
  const weatherAlertContext =
    weatherAlerts && layerState.visibility['authoritative-weather-alerts'] ? (
      <WeatherAlertCoverage snapshot={weatherAlerts} />
    ) : null;

  return (
    <>
      <div className="map-canvas" ref={mapElement} aria-label="Interactive map" />
      <div className="map-top-controls">
        <div className="map-region-control" ref={regionsRef}>
          <button
            ref={regionsButtonRef}
            type="button"
            aria-expanded={regionsOpen}
            onClick={() => setRegionsOpen((current) => !current)}
          >
            Regions
          </button>
          {regionsOpen && (
            <div className="map-region-menu" aria-label="Regions">
              {REGIONAL_PRESETS.map((preset) => (
                <button
                  key={preset.id}
                  type="button"
                  aria-pressed={regionalSelection === preset.id}
                  onClick={() => {
                    onRegionalSelectionChange?.(preset.id);
                    setRegionsOpen(false);
                  }}
                >
                  {preset.label}
                </button>
              ))}
            </div>
          )}
        </div>
      </div>
      <MapLayerControls
        state={layerState}
        onChange={changeLayerState}
        runtimeDetails={runtimeDetails}
        showTimeControls={false}
        basemap={basemap}
        onBasemapChange={onBasemapChange}
        atlasIsGeneralized={(view?.zoom ?? 0) > 5}
        supplemental={weatherAlertContext}
      >
        <SatelliteImageryControls
          enabled={satelliteEnabled}
          source={selectedSatelliteSource}
          sources={satelliteSources}
          state={satelliteState}
          opacity={satelliteOpacity}
          catalogUnavailable={catalogUnavailable}
          missingTiles={missingTilesFor === satelliteTileKey}
          onStateChange={changeSatelliteState}
          onOpacityChange={setSatelliteOpacity}
        />
      </MapLayerControls>
      {atlasError && basemap === 'atlas' ? (
        <div className="atlas-error" role="alert">
          Atlas geography could not load. Event records remain available.{' '}
          <button type="button" onClick={() => onBasemapChange?.('streets')}>
            Switch to Streets
          </button>
        </div>
      ) : null}
      {atlasLoading && basemap === 'atlas' ? (
        <div className="atlas-loading" role="status">
          Loading atlas geography…
        </div>
      ) : null}
      {basemap === 'atlas' ? (
        <a
          className="atlas-attribution"
          href="https://www.naturalearthdata.com/about/terms-of-use/"
          target="_blank"
          rel="noreferrer"
        >
          Made with Natural Earth
        </a>
      ) : null}
      <fieldset className="map-display-time" hidden={!showTimeControls}>
        <legend>Display time</legend>
        <div>
          {MAP_TIME_WINDOWS.map((window) => (
            <label key={window}>
              <input
                type="radio"
                name="map-bottom-display-time"
                checked={layerState.timeWindow === window}
                onChange={() => changeLayerState(setMapTimeWindow(layerState, window))}
              />
              <span>{window}</span>
            </label>
          ))}
        </div>
      </fieldset>
      <IncidentClusterPicker
        incidents={clusteredIncidents}
        onClose={() => setClusterIncidentIds([])}
        onSelectIncident={(incidentId) => {
          setClusterIncidentIds([]);
          onSelectIncident(incidentId);
        }}
      />
      <CommonOperationalPictureLegend
        picture={commonOperationalPicture}
        visible={layerState.visibility['cop-evidence']}
      />
      <CycloneLegend
        layers={cycloneLayers}
        visible={layerState.visibility['cyclone-supplemental']}
      />
    </>
  );
}
