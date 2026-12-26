import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type {
  ActiveIncident,
  ActiveIncidentsSnapshot,
  DisasterType,
} from '@/features/incidents/model/activeIncidents';
import { ActiveIncidentsPanel } from '@/features/incidents/ui/ActiveIncidentsPanel';
import { TEST_INCIDENT_COUNTRY } from './fixtures/incidents';

const DISASTERS: DisasterType[] = [
  'earthquake',
  'flood',
  'wildfire',
  'landslide',
  'drought',
  'tropical_cyclone',
  'volcanic_eruption',
];

const INCIDENT: ActiveIncident = {
  event_id: 'fire-1',
  disaster: 'wildfire',
  country: TEST_INCIDENT_COUNTRY,
  location: 'Fixture reserve',
  event_time: '2026-08-20T03:00:00Z',
  geometry: {
    kind: 'point',
    coordinates: [{ latitude: 10.5, longitude: 20.25 }],
    description: null,
    source_id: 'fixture-wildfires',
    estimated: false,
  },
  measurements: [],
  provider_ids: ['fixture:fire-1'],
  provider_tier: 'primary',
  source_authority: 'scientific_authority',
  source: {
    source_id: 'fixture-wildfires',
    publisher: 'Fixture Fire Authority',
    title: 'Fixture wildfire perimeter',
    canonical_url: 'https://wildfires.example/incidents/fire-1',
    published_at: '2026-08-20T04:00:00Z',
    updated_at: '2026-08-20T05:00:00Z',
    retrieved_at: '2026-08-20T06:00:00Z',
    snapshot_id: null,
  },
};

function snapshot(incidents: ActiveIncident[] = [INCIDENT]): ActiveIncidentsSnapshot {
  return {
    retrieved_at: '2026-08-20T06:00:00Z',
    incidents,
    coverage: DISASTERS.map((disaster) => ({
      disaster,
      state:
        disaster === 'wildfire'
          ? 'degraded'
          : disaster === 'landslide'
            ? 'unavailable'
            : 'no_matching_records',
      incident_count: disaster === 'wildfire' ? incidents.length : 0,
      providers: disaster === 'landslide' ? [] : ['Fixture provider'],
      detail:
        disaster === 'wildfire'
          ? 'Usable wildfire records were retained after a provider issue.'
          : disaster === 'landslide'
            ? 'No configured worldwide provider is available for landslides.'
            : 'Configured providers returned no matching records; this is not evidence that no disaster occurred.',
    })),
    warnings: ['Fixture provider returned a partial response.'],
    correlations: [],
  };
}

afterEach(cleanup);

describe('ActiveIncidentsPanel', () => {
  it('explains the initial multi-source loading state', () => {
    render(
      <ActiveIncidentsPanel
        status="loading"
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );

    expect(screen.getByText('Checking trusted source networks…')).toBeVisible();
    expect(
      screen.getByText('Some providers can take a moment to respond.'),
    ).toBeVisible();
  });

  it('describes a successful response without claiming its records are live', () => {
    render(
      <ActiveIncidentsPanel
        snapshot={snapshot()}
        status="success"
        search=""
        onSearchChange={vi.fn()}
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );

    expect(screen.getByLabelText('Incident data status')).toHaveTextContent(
      'Snapshot received',
    );
    expect(
      screen.getByRole('searchbox', { name: 'Search incidents by location or source' }),
    ).toHaveAttribute('placeholder', 'Search incidents');
  });

  it('labels provisional news incidents and exposes the detection clock', async () => {
    const user = userEvent.setup();
    const provisional: ActiveIncident = {
      ...INCIDENT,
      event_id: 'news-candidate:antalya',
      country: null,
      location: 'Antalya, Turkey',
      geometry: null,
      provider_tier: 'secondary',
      source_authority: 'secondary',
      verification_status: 'provisional_news_detected',
      detection: {
        news_break_at: '2026-08-20T04:00:00Z',
        first_observed_at: '2026-08-20T04:10:00Z',
        candidate_created_at: '2026-08-20T04:11:00Z',
        verified_at: null,
        monitor_visible_at: '2026-08-20T04:15:00Z',
        assistant_ready_at: '2026-08-20T04:15:00Z',
      },
    };

    render(
      <ActiveIncidentsPanel
        snapshot={snapshot([provisional])}
        status="success"
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );

    expect(
      screen.getByRole('button', { name: /Inspect Antalya/ }),
    ).toHaveAccessibleDescription(
      /Provisional news report.*Authoritative confirmation pending/i,
    );
    expect(screen.getByText('Provisional news report')).toBeVisible();
    expect(screen.getByText('Authoritative confirmation pending')).toBeVisible();
    await user.click(screen.getByText('Source details'));
    expect(screen.getByText(/News first published:/)).toBeVisible();
    expect(screen.getByText(/Visible in monitoring:/)).toBeVisible();
  });

  it('renders all coverage states, source metadata, warnings, and selection', async () => {
    const user = userEvent.setup();
    const onSelectIncident = vi.fn();
    render(
      <ActiveIncidentsPanel
        snapshot={snapshot()}
        status="success"
        selectedIncidentId="fire-1"
        onSelectIncident={onSelectIncident}
        onRefresh={vi.fn()}
      />,
    );

    expect(
      screen.getByRole('heading', { name: "What's happening" }),
    ).toBeInTheDocument();
    expect(screen.getByText('Recent events reported by trusted sources')).toBeVisible();
    expect(screen.getAllByTestId('incident-coverage')).toHaveLength(7);
    expect(screen.getByText('Degraded')).toBeInTheDocument();
    expect(screen.getByText('Unavailable')).toBeInTheDocument();
    expect(screen.getAllByText('No matching records')).toHaveLength(5);
    const coverageItems = screen.getAllByTestId('incident-coverage');
    expect(within(coverageItems[0]).getByText('Earthquake')).toBeInTheDocument();
    expect(
      within(coverageItems[0]).getByText('No matching records'),
    ).toBeInTheDocument();
    expect(coverageItems[0]).toHaveTextContent(
      'this is not evidence that no disaster occurred',
    );
    expect(within(coverageItems[2]).getByText('Wildfire')).toBeInTheDocument();
    expect(within(coverageItems[2]).getByText('Degraded')).toBeInTheDocument();
    expect(coverageItems[2]).toHaveTextContent(
      'Usable wildfire records were retained after a provider issue.',
    );
    expect(within(coverageItems[3]).getByText('Landslide')).toBeInTheDocument();
    expect(within(coverageItems[3]).getByText('Unavailable')).toBeInTheDocument();
    expect(screen.getByText('Some gaps')).not.toBeVisible();
    expect(
      screen.getByText('Fixture provider returned a partial response.'),
    ).toBeInTheDocument();
    expect(screen.getAllByText('Fixture Fire Authority')[0]).not.toBeVisible();
    expect(screen.getByText('Primary tier')).not.toBeVisible();
    const authorityMetadata = screen
      .getAllByText('Scientific authority')
      .find((item) => item.tagName === 'SPAN');
    expect(authorityMetadata).not.toBeVisible();
    expect(screen.getByText('Selected')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Focus Japan on map' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect(screen.getAllByText(/Source updated/)).toHaveLength(2);
    expect(
      screen.getByRole('link', { name: 'Fixture wildfire perimeter' }),
    ).toHaveAttribute('href', 'https://wildfires.example/incidents/fire-1');

    await user.click(screen.getByText('Source details'));
    expect(screen.getAllByText('Fixture Fire Authority')[0]).toBeVisible();
    expect(screen.getByText('Primary tier')).toBeVisible();
    expect(authorityMetadata).toBeVisible();

    await user.click(screen.getByRole('button', { name: 'Focus Japan on map' }));
    expect(onSelectIncident).toHaveBeenCalledWith('fire-1');
  });

  it('summarizes source coverage before revealing provider detail', async () => {
    const user = userEvent.setup();
    render(
      <ActiveIncidentsPanel
        snapshot={snapshot()}
        status="success"
        selectedIncidentId={undefined}
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );

    expect(screen.getByText('1 source provider checked')).toBeVisible();
    expect(screen.getByText('View coverage')).toBeVisible();
    expect(screen.getAllByTestId('incident-coverage')[0]).not.toBeVisible();

    await user.click(screen.getByText('View coverage'));
    expect(screen.getAllByTestId('incident-coverage')[0]).toBeVisible();
  });

  it('labels estimated geometry without adding a long explanation', () => {
    const estimatedIncident: ActiveIncident = {
      ...INCIDENT,
      event_id: 'flood-1',
      disaster: 'flood',
      location: 'Japan',
      geometry: {
        kind: 'point',
        coordinates: [{ latitude: 32.5, longitude: 133.5 }],
        description: null,
        source_id: 'cems-gfm-floods',
        estimated: true,
      },
    };
    render(
      <ActiveIncidentsPanel
        snapshot={snapshot([estimatedIncident])}
        status="success"
        selectedIncidentId={undefined}
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );

    expect(screen.getByText('estimated')).toBeInTheDocument();
  });

  it('provides a text-first incident representation for low vision and print', async () => {
    const user = userEvent.setup();
    render(
      <ActiveIncidentsPanel
        snapshot={snapshot()}
        status="success"
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );

    await user.click(screen.getByText('Text and print view'));

    const table = screen.getByRole('table', {
      name: 'Text incident representation',
    });
    const row = within(table).getByRole('row', { name: /Japan/ });

    expect(within(row).getByText('Wildfire')).toBeInTheDocument();
    expect(within(row).getByText('Scientific authority')).toBeInTheDocument();
    expect(within(row).getByText('Primary')).toBeInTheDocument();
    expect(within(row).getByText('Activity unknown')).toBeInTheDocument();
    expect(within(row).getByText('Not reported')).toBeInTheDocument();
  });

  it('uses the associated country and keeps the flood event ID in the details', () => {
    const floodEventId =
      'cems-gfm:sentinel-acquisition:S1C_IW_GRDH_1SDV_20260907T104635_20260907T104701_009340_01293B_C236';
    const longFloodIncident: ActiveIncident = {
      ...INCIDENT,
      event_id: floodEventId,
      disaster: 'flood',
      country: {
        code: 'ITA',
        name: 'Italy',
        association_basis: 'nearby_boundary',
        distance_km: 10.8,
      },
      location: `CEMS GFM acquisition ${floodEventId.slice(floodEventId.indexOf(':') + 1)}`,
      source: {
        ...INCIDENT.source,
        source_id: 'cems-gfm-floods',
      },
    };

    render(
      <ActiveIncidentsPanel
        snapshot={snapshot([longFloodIncident])}
        status="success"
        selectedIncidentId={undefined}
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );

    const button = screen.getByRole('button', { name: 'Focus Italy on map' });
    expect(button.querySelector('.incident-card-location')).toHaveTextContent('Italy');
    expect(button).toHaveTextContent('10.8 km from mapped boundary');
    expect(button.closest('.incident-card')).toHaveTextContent(
      `Event ID: ${floodEventId}`,
    );
  });

  it('uses a source-backed flood country in the card title', () => {
    const floodEventId = 'cems-gfm:sentinel-acquisition:japan-flood-1';
    const floodIncident: ActiveIncident = {
      ...INCIDENT,
      event_id: floodEventId,
      disaster: 'flood',
      location: 'Japan',
      source: {
        ...INCIDENT.source,
        source_id: 'cems-gfm-floods',
      },
    };

    render(
      <ActiveIncidentsPanel
        snapshot={snapshot([floodIncident])}
        status="success"
        selectedIncidentId={undefined}
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );

    expect(
      screen.getByRole('button', { name: 'Focus Japan on map' }),
    ).toBeInTheDocument();
    expect(
      screen
        .getAllByText('Japan')
        .find((item) => item.classList.contains('incident-card-location')),
    ).toHaveClass('incident-card-location');
    expect(screen.getByText(`Event ID: ${floodEventId}`)).toBeInTheDocument();
  });

  it('renders bounded compound-hazard context with its non-causation limit', () => {
    const correlated = snapshot();
    correlated.correlations = [
      {
        correlation_id: 'compound-correlation:v1:fixture',
        rule_id: 'compound-hazard:tropical-cyclone-flood:v1',
        relationship: 'spatiotemporal_association',
        first_event_id: 'cyclone-1',
        first_physical_event_id: 'physical:cyclone-1',
        first_disaster: 'tropical_cyclone',
        second_event_id: 'flood-1',
        second_physical_event_id: 'physical:flood-1',
        second_disaster: 'flood',
        distance_km: 82.4,
        time_delta_seconds: 18_000,
        source_ids: ['gdacs-tropical-cyclones', 'cems-gfm-floods'],
        summary:
          'Tropical cyclone cyclone-1 and flood flood-1 are approximately 82.4 km and 5 hours apart.',
        limitation: 'Spatial and temporal proximity does not establish causation.',
      },
    ];

    const { rerender } = render(
      <ActiveIncidentsPanel
        snapshot={correlated}
        status="success"
        selectedIncidentId={undefined}
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );

    const section = screen.getByRole('region', { name: 'Related hazard context' });
    expect(section).toHaveTextContent('Tropical cyclone → Flood');
    expect(section).toHaveTextContent('82.4 km');
    expect(section).toHaveTextContent('5 hours');
    expect(section).toHaveTextContent('gdacs-tropical-cyclones');
    expect(section).toHaveTextContent(
      'Spatial and temporal proximity does not establish causation.',
    );

    rerender(
      <ActiveIncidentsPanel
        snapshot={snapshot()}
        status="success"
        selectedIncidentId={undefined}
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );
    expect(
      screen.queryByRole('region', { name: 'Related hazard context' }),
    ).not.toBeInTheDocument();
  });

  it('shows loading, failed, and successful-empty states honestly', () => {
    const { rerender } = render(
      <ActiveIncidentsPanel
        status="loading"
        selectedIncidentId={undefined}
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );
    expect(screen.getByRole('status')).toHaveTextContent('Loading active incidents');

    rerender(
      <ActiveIncidentsPanel
        status="error"
        error="Incident providers failed."
        selectedIncidentId={undefined}
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );
    expect(screen.getByRole('alert')).toHaveTextContent('Incident providers failed.');

    rerender(
      <ActiveIncidentsPanel
        snapshot={snapshot([])}
        status="success"
        displayTimeWindow="1h"
        selectedIncidentId={undefined}
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );
    expect(
      screen.getByText('No incident records matched this bounded retrieval.'),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/does not prove that no disaster occurred/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/1h display window/i)).toHaveTextContent(
      'Provider coverage above is unchanged',
    );
  });

  it('consolidates offline status and recovery without duplicating an error alert', async () => {
    const user = userEvent.setup();
    const onRefresh = vi.fn();

    render(
      <ActiveIncidentsPanel
        snapshot={snapshot()}
        status="offline"
        error="Network unavailable. Showing the last successful snapshot; data is stale."
        onSelectIncident={vi.fn()}
        onRefresh={onRefresh}
      />,
    );

    const status = screen.getByRole('status', { name: 'Incident data status' });
    expect(status).toHaveTextContent('Offline snapshot');
    expect(status).toHaveTextContent('Last checked');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();

    await user.click(within(status).getByRole('button', { name: 'Try again' }));
    expect(onRefresh).toHaveBeenCalledOnce();
  });

  it('does not count hidden historical dates as active recent filters', () => {
    render(
      <ActiveIncidentsPanel
        snapshot={snapshot()}
        status="success"
        view="recent"
        occurrenceStart="2026-08-01T00:00"
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );
    const clear = screen.queryByRole('button', { name: 'Clear filters' });
    if (clear) expect(clear).toBeDisabled();
  });

  it('explains an unfinished interval without reporting a provider outage', () => {
    render(
      <ActiveIncidentsPanel
        status="invalid"
        error="Enter an end time."
        view="historical"
        occurrenceStart="2026-08-01T00:00"
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );
    expect(
      screen.getByLabelText('Historical occurrence end UTC'),
    ).toHaveAccessibleDescription('Enter an end time.');
    expect(screen.getByRole('button', { name: 'Refresh' })).toBeDisabled();
    expect(
      screen.queryByText(/unavailable|snapshot received/i),
    ).not.toBeInTheDocument();
  });

  it('resets all incident filters from one clear action', async () => {
    const user = userEvent.setup();
    const onSearchChange = vi.fn();
    const onViewChange = vi.fn();
    const onHazardChange = vi.fn();
    const onOccurrenceStartChange = vi.fn();
    const onOccurrenceEndChange = vi.fn();

    render(
      <ActiveIncidentsPanel
        snapshot={snapshot()}
        status="success"
        search="indonesia"
        onSearchChange={onSearchChange}
        view="historical"
        onViewChange={onViewChange}
        hazard="wildfire"
        onHazardChange={onHazardChange}
        occurrenceStart="2026-08-01T00:00"
        occurrenceEnd="2026-08-20T00:00"
        onOccurrenceStartChange={onOccurrenceStartChange}
        onOccurrenceEndChange={onOccurrenceEndChange}
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );

    await user.click(screen.getByRole('button', { name: 'Clear filters' }));

    expect(onSearchChange).toHaveBeenCalledWith('');
    expect(onViewChange).toHaveBeenCalledWith('recent');
    expect(onHazardChange).toHaveBeenCalledWith(undefined);
    expect(onOccurrenceStartChange).toHaveBeenCalledWith('');
    expect(onOccurrenceEndChange).toHaveBeenCalledWith('');
  });

  it('describes the visible incident count in plain language', () => {
    render(
      <ActiveIncidentsPanel
        snapshot={{ ...snapshot(), total_incident_count: 265 }}
        status="success"
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );

    expect(screen.getByText('Showing 1 of 265 incidents')).toBeVisible();
  });

  it('shows the latest dated evidence per source regardless of incident order', () => {
    const newer = {
      ...INCIDENT,
      source: { ...INCIDENT.source, source_age_seconds: 3600 },
    };
    const older = {
      ...INCIDENT,
      event_id: 'old',
      source: {
        ...INCIDENT.source,
        updated_at: '2026-08-20T09:00:00+07:00',
        source_age_seconds: 14400,
      },
    };
    const undated = {
      ...INCIDENT,
      event_id: 'undated',
      source: { ...INCIDENT.source, published_at: null, updated_at: null },
    };
    const props = {
      snapshot: snapshot([]),
      status: 'success' as const,
      onSelectIncident: vi.fn(),
      onRefresh: vi.fn(),
    };
    const view = render(
      <ActiveIncidentsPanel
        {...props}
        coverageSnapshot={snapshot([newer, older, undated])}
      />,
    );
    for (const order of [
      [newer, older, undated],
      [undated, older, newer],
    ]) {
      view.rerender(
        <ActiveIncidentsPanel {...props} coverageSnapshot={snapshot(order)} />,
      );
      const age = view.container.querySelector('.coverage-source-age');
      expect(age).toHaveTextContent('Source updated');
      expect(age).toHaveTextContent('Age at retrieval');
      expect(age).toHaveTextContent('1h 0m old');
      expect(age?.querySelector('time')).toHaveAttribute(
        'datetime',
        INCIDENT.source.updated_at,
      );
    }
  });

  it('keeps date-only publication evidence free of inferred clock times', () => {
    const dated = {
      ...INCIDENT,
      source: {
        ...INCIDENT.source,
        updated_at: null,
        publication_precision: 'day' as const,
        source_age_seconds: 7200,
      },
    };
    const view = render(
      <ActiveIncidentsPanel
        snapshot={snapshot([dated])}
        coverageSnapshot={snapshot([dated])}
        status="success"
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );
    const age = view.container.querySelector('.coverage-source-age');
    expect(age).toHaveTextContent('2026-08-20 (date only)');
    const details = view.container.querySelector('.incident-source');
    expect(details).toHaveTextContent('Source published: 2026-08-20 (date only)');
    expect(details?.querySelector('time')).toBeNull();
    expect(age).not.toHaveTextContent('2h 0m old');
  });

  it('keeps coverage freshness from the unfiltered snapshot while filtering records', async () => {
    const reset = vi.fn();
    const user = userEvent.setup();
    const view = render(
      <ActiveIncidentsPanel
        snapshot={snapshot([])}
        coverageSnapshot={snapshot([INCIDENT])}
        status="success"
        displayTimeWindow="1h"
        onResetDisplayWindow={reset}
        selectedIncidentId={undefined}
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );

    const panel = within(view.container);
    expect(panel.getByText(/fixture-wildfires.*Source updated/)).toBeInTheDocument();
    expect(
      panel.getByText('No loaded incidents in this display window.'),
    ).toBeVisible();
    expect(view.container.querySelector('.incident-empty')).toHaveTextContent(
      'Coverage incomplete.',
    );
    const button = panel.getByRole('button', { name: 'Show 7 days' });
    button.focus();
    await user.keyboard('{Enter}');
    expect(reset).toHaveBeenCalledOnce();
    expect(panel.getByRole('heading', { name: 'Recent onset' })).toHaveFocus();
  });

  it('distinguishes preliminary week reports from acquisition observations', async () => {
    const user = userEvent.setup();
    const preliminary: ActiveIncident = {
      ...INCIDENT,
      event_id: 'wvar-eruptive-activity:262000:20260910',
      disaster: 'volcanic_eruption',
      location: 'Krakatau, Sunda-Banda Volcanic Regions',
      event_time: '2026-09-10T00:00:00Z',
      event_time_end: '2026-09-16T00:00:00Z',
      event_time_precision: 'week',
      observation_kind: 'preliminary_event',
      source: {
        ...INCIDENT.source,
        publisher: 'Smithsonian Institution Global Volcanism Program',
      },
    };

    render(
      <ActiveIncidentsPanel
        snapshot={{ ...snapshot([]), observations: [preliminary] }}
        status="success"
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
      />,
    );

    expect(
      screen.getByText('1 source observation excluded from incident counts'),
    ).toBeVisible();
    await user.click(
      screen.getByText('1 source observation excluded from incident counts'),
    );
    expect(screen.getByText(/Preliminary event report/)).toHaveTextContent(
      'Week of Sep 10–Sep 16, 2026',
    );
    expect(screen.getByText(/Krakatau, Sunda-Banda Volcanic Regions/)).toBeVisible();
  });
});

it('searches loaded locations and sources without changing provider coverage', async () => {
  const user = userEvent.setup();
  render(
    <ActiveIncidentsPanel
      snapshot={snapshot()}
      status="success"
      onSelectIncident={vi.fn()}
      onRefresh={vi.fn()}
    />,
  );
  const search = screen.getByRole('searchbox', {
    name: 'Search loaded events by location or source',
  });
  await user.type(search, 'missing place');
  expect(
    screen.queryByRole('button', { name: 'Focus Japan on map' }),
  ).not.toBeInTheDocument();
  expect(screen.getByText('No loaded records match your search.')).toBeVisible();
  expect(screen.getByText('View coverage')).toBeVisible();
  await user.clear(search);
  await user.type(search, 'fire authority');
  expect(screen.getByRole('button', { name: 'Focus Japan on map' })).toBeVisible();
});

it('emits explicit server-side view and hazard filters', async () => {
  const user = userEvent.setup();
  const onViewChange = vi.fn();
  const onHazardChange = vi.fn();
  render(
    <ActiveIncidentsPanel
      snapshot={snapshot()}
      status="success"
      view="recent"
      onViewChange={onViewChange}
      onHazardChange={onHazardChange}
      onSelectIncident={vi.fn()}
      onRefresh={vi.fn()}
    />,
  );

  await user.selectOptions(
    screen.getByRole('combobox', { name: 'Incident view' }),
    'ongoing',
  );
  await user.selectOptions(
    screen.getByRole('combobox', { name: 'Hazard filter' }),
    'wildfire',
  );

  expect(onViewChange).toHaveBeenCalledWith('ongoing');
  expect(onHazardChange).toHaveBeenCalledWith('wildfire');
});

it.each([
  ['flood', undefined, ''],
  ['landslide', undefined, 'Coverage unavailable.'],
  ['wildfire', undefined, 'Coverage incomplete.'],
  [undefined, undefined, 'Coverage incomplete.'],
  ['flood', 'incomplete', 'Scan incomplete.'],
  ['landslide', 'incomplete', 'Coverage unavailable.'],
] as const)(
  'qualifies empty results for %s with scan state %s',
  (hazard, scan_status, message) => {
    const { container } = render(
      <ActiveIncidentsPanel
        status="success"
        snapshot={{ ...snapshot([]), scan_status }}
        hazard={hazard}
        onSelectIncident={vi.fn()}
        onRefresh={vi.fn()}
        compact
      />,
    );
    const empty = container.querySelector('.incident-empty');
    expect(empty).toBeVisible();
    if (message) expect(empty).toHaveTextContent(message);
    else expect(empty).not.toHaveTextContent(/coverage|incomplete/i);
  },
);

it('preserves event periods and publication-only dates in cards and print', async () => {
  const user = userEvent.setup();
  const events: ActiveIncident[] = [
    {
      ...INCIDENT,
      event_time: '2021-12-01T00:00:00Z',
      event_time_end: '2022-01-01T00:00:00Z',
      event_time_precision: 'range',
    },
    {
      ...INCIDENT,
      event_id: 'two',
      event_time: null,
      source: {
        ...INCIDENT.source,
        published_at: '2026-08-20T00:00:00Z',
        publication_precision: 'day',
      },
    },
  ];
  const { container } = render(
    <ActiveIncidentsPanel
      snapshot={snapshot(events)}
      status="success"
      onSelectIncident={vi.fn()}
      onRefresh={vi.fn()}
    />,
  );
  await user.click(screen.getByText('Text and print view'));
  const table = screen.getByRole('table', { name: 'Text incident representation' });
  expect(table).toHaveTextContent('December 2021 (exact date unresolved)');
  expect(table).toHaveTextContent(
    'Event time unknown; published 2026-08-20 (date only)',
  );
  expect(
    container.querySelector('.incident-card time[datetime="2021-12-01T00:00:00Z"]'),
  ).toBeNull();
  expect(
    container.querySelector('.incident-card time[datetime="2026-08-20"]'),
  ).toHaveTextContent('Reported: 2026-08-20 (date only)');
});

it('keeps source disclosures with their own report when same-country rows reorder', async () => {
  const user = userEvent.setup();
  const second = {
    ...INCIDENT,
    source: { ...INCIDENT.source, source_id: 'second', publisher: 'Regional Daily' },
  };
  const panel = (items: ActiveIncident[]) => (
    <ActiveIncidentsPanel
      snapshot={snapshot(items)}
      status="success"
      onSelectIncident={vi.fn()}
      onRefresh={vi.fn()}
    />
  );
  const { rerender, container } = render(panel([INCIDENT, second]));
  await user.click(screen.getAllByText('Source details')[0]);
  rerender(panel([second, INCIDENT]));
  expect(container.querySelector('.incident-card details[open]')).toHaveTextContent(
    'Fixture Fire Authority',
  );
  expect(
    screen.getByRole('button', { name: /Focus Japan on map.*Regional Daily/ }),
  ).toBeVisible();
  expect(
    screen.getByRole('button', { name: /Focus Japan on map.*Fixture Fire Authority/ }),
  ).toBeVisible();
});

it.each([
  ['offline', 'refreshing', 'Offline snapshot'],
  ['offline', 'stale', 'Offline snapshot'],
  ['error', 'refreshing', 'Refresh failed'],
  ['loading', 'stale', 'Updating snapshot'],
] as const)('prioritizes %s over a saved %s status', (status, refresh_state, title) => {
  render(
    <ActiveIncidentsPanel
      snapshot={{ ...snapshot(), is_stale: true, refresh_state }}
      status={status}
      onRefresh={vi.fn()}
      onSelectIncident={vi.fn()}
    />,
  );
  const notice = screen.getByRole(status === 'error' ? 'alert' : 'status', {
    name: 'Incident data status',
  });
  expect(notice).toHaveTextContent(title);
  expect(notice).not.toHaveTextContent(/refreshing/i);
  expect(screen.getByRole('button', { name: 'Focus Japan on map' })).toBeVisible();
});

it.each([
  ['refreshing', /refreshing .*snapshot|refreshing saved results/i],
  ['stale', /stale/i],
] as const)('shows the live provider state %s', (refresh_state, title) => {
  render(
    <ActiveIncidentsPanel
      snapshot={{ ...snapshot(), refresh_state }}
      status="success"
      onRefresh={vi.fn()}
      onSelectIncident={vi.fn()}
    />,
  );
  expect(
    screen.getByRole('status', { name: 'Incident data status' }),
  ).toHaveTextContent(title);
});

it('includes historical retention limits in coverage even without other warnings', async () => {
  const user = userEvent.setup();
  const limitation = 'Historical records are limited to the provider archive.';
  render(
    <ActiveIncidentsPanel
      view="historical"
      snapshot={{ ...snapshot([]), warnings: [], historical_limitations: [limitation] }}
      status="success"
      onSelectIncident={vi.fn()}
      onRefresh={vi.fn()}
    />,
  );
  await user.click(screen.getByText(/providers? checked/));
  expect(screen.getByText(limitation)).toBeVisible();
});

it('distinguishes same-place flood periods and preserves the right description after a reorder', () => {
  const early: ActiveIncident = {
    ...INCIDENT,
    disaster: 'flood',
    location: 'Fixture river',
    event_time: '2026-11-11T00:00:00Z',
    event_time_end: '2026-11-13T00:00:00Z',
    event_time_precision: 'range',
  };
  const late: ActiveIncident = {
    ...early,
    event_id: 'flood-13',
    event_time: early.event_time_end!,
    event_time_end: '2026-11-17T00:00:00Z',
  };
  const panel = (items: ActiveIncident[]) => (
    <ActiveIncidentsPanel
      snapshot={snapshot(items)}
      status="success"
      onSelectIncident={vi.fn()}
      onRefresh={vi.fn()}
    />
  );
  const { rerender } = render(panel([early, late]));
  const cards = () =>
    screen.getAllByRole('button', { name: /Focus Japan on map, Flood/ });
  expect(cards()[0]).toHaveAccessibleDescription(
    /Fixture river.*2026-11-11 to 2026-11-12.*exact date unresolved/,
  );
  rerender(panel([late, early]));
  expect(cards()[0]).toHaveAccessibleDescription(
    /Fixture river.*2026-11-13 to 2026-11-16.*exact date unresolved/,
  );
  expect(cards()[1]).toHaveAccessibleDescription(
    /Fixture river.*2026-11-11 to 2026-11-12.*exact date unresolved/,
  );
});

it('labels an undated news lead by observation in cards and print', async () => {
  const user = userEvent.setup();
  const lead: ActiveIncident = {
    ...INCIDENT,
    source: { ...INCIDENT.source, published_at: null },
    event_time: null,
    event_time_basis: 'unknown',
    verification_status: 'provisional_news_detected',
    geometry: null,
    detection: { first_observed_at: '2026-08-20T05:00:00Z' },
  };
  const { container } = render(
    <ActiveIncidentsPanel
      snapshot={snapshot([lead])}
      status="success"
      onSelectIncident={vi.fn()}
      onRefresh={vi.fn()}
    />,
  );
  expect(
    container.querySelector('.incident-card time[datetime="2026-08-20T05:00:00Z"]'),
  ).toHaveTextContent(/First observed/);
  await user.click(screen.getByText('Text and print view'));
  expect(screen.getByRole('table')).toHaveTextContent(
    /Event time unknown.*first observed/,
  );
});
