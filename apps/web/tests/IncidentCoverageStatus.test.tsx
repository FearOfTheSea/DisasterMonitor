import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it } from 'vitest';

import type {
  ActiveIncident,
  ActiveIncidentsSnapshot,
  DisasterType,
} from '@/features/incidents/model/activeIncidents';
import { IncidentCoverageStatus } from '@/features/incidents/ui/IncidentCoverageStatus';
import { TEST_INCIDENT_COUNTRY } from './fixtures/incidents';

afterEach(cleanup);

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
  event_id: 'earthquake-1',
  disaster: 'earthquake',
  country: TEST_INCIDENT_COUNTRY,
  location: 'Fixture region',
  event_time: '2026-09-01T10:00:00Z',
  geometry: null,
  measurements: [],
  provider_ids: ['usgs:earthquake-1'],
  provider_tier: 'primary',
  source_authority: 'scientific_authority',
  source: {
    source_id: 'usgs-earthquakes',
    publisher: 'USGS',
    title: 'Fixture earthquake',
    canonical_url: 'https://example.test/earthquake-1',
    published_at: '2026-09-01T10:01:00Z',
    updated_at: '2026-09-01T10:05:00Z',
    retrieved_at: '2026-09-01T10:06:00Z',
    snapshot_id: null,
  },
};

function snapshot(): ActiveIncidentsSnapshot {
  const states = [
    'events_found',
    'no_matching_records',
    'degraded',
    'unavailable',
    'no_matching_records',
    'no_matching_records',
    'no_matching_records',
  ] as const;
  return {
    retrieved_at: '2026-09-01T10:10:00Z',
    incidents: [INCIDENT],
    coverage: DISASTERS.map((disaster, index) => ({
      disaster,
      state: states[index],
      incident_count: disaster === 'earthquake' ? 1 : 0,
      providers:
        disaster === 'landslide' ? [] : [`${disaster}-provider`, 'shared-provider'],
      detail: `${disaster} fixture coverage detail.`,
    })),
    warnings: ['A fixture provider returned a partial response.'],
  };
}

describe('IncidentCoverageStatus', () => {
  it('keeps successful-empty, degraded, and unavailable coverage distinct on demand', async () => {
    const user = userEvent.setup();
    render(<IncidentCoverageStatus snapshot={snapshot()} />);

    expect(screen.getByText('7 source providers checked')).toBeVisible();
    expect(screen.getAllByTestId('incident-coverage')[0]).not.toBeVisible();
    await user.click(screen.getByText('View coverage'));
    expect(screen.getByText(/Last checked:/)).toHaveTextContent(
      new Date('2026-09-01T10:10:00Z').toLocaleString(),
    );
    const items = screen.getAllByTestId('incident-coverage');
    expect(items).toHaveLength(7);
    expect(within(items[0]).getByText('Events found')).toBeInTheDocument();
    expect(within(items[1]).getByText('No matching records')).toBeInTheDocument();
    expect(within(items[2]).getByText('Degraded')).toBeInTheDocument();
    expect(within(items[3]).getByText('Unavailable')).toBeInTheDocument();
    expect(items[1]).toHaveTextContent('flood-provider');
    expect(items[3]).toHaveTextContent('No providers reported');
    expect(items[0]).toHaveTextContent('Source updated');
    expect(items[0]).toHaveTextContent(
      new Date('2026-09-01T10:05:00Z').toLocaleString(),
    );
    expect(screen.getByText('Some gaps')).toBeVisible();
    expect(
      screen.getByText('A fixture provider returned a partial response.'),
    ).toBeInTheDocument();
    expect(screen.getByText(/not disaster claims/i)).toBeInTheDocument();
  });

  it('counts a provider once when it covers several hazards', () => {
    const sharedProvider = snapshot();
    sharedProvider.coverage = sharedProvider.coverage.map((item) => ({
      ...item,
      providers: item.providers.length ? ['shared-provider'] : [],
    }));

    render(<IncidentCoverageStatus snapshot={sharedProvider} />);

    expect(screen.getByText('1 source provider checked')).toBeVisible();
  });
});

it.each([true, false])(
  'labels total coverage loss in the summary (explicit results: %s)',
  async (explicit) => {
    const empty = snapshot();
    empty.incidents = [];
    empty.coverage = explicit
      ? empty.coverage.map((row) => ({
          ...row,
          state: 'unavailable',
          incident_count: 0,
          providers: [],
        }))
      : [];
    render(<IncidentCoverageStatus snapshot={empty} />);
    const summary = screen.getByText('Coverage unavailable');
    expect(summary).toBeVisible();
    await userEvent.setup().click(summary);
    expect(screen.queryByText('Some gaps')).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Source coverage' })).toBeVisible();
  },
);
