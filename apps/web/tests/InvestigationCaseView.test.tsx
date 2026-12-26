import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { InvestigationCaseView } from '@/features/assistant/ui/InvestigationCaseView';

afterEach(cleanup);

describe('InvestigationCaseView', () => {
  it('keeps a spatiotemporal association distinct from causation', () => {
    render(
      <InvestigationCaseView
        investigationCase={{
          case_id: 'case-1',
          country: { country_code: 'JPN', country_name: 'Japan' },
          countries: [{ country_code: 'JPN', country_name: 'Japan' }],
          status: 'partial',
          partial: true,
          targets: [
            {
              target_id: 'target-quake',
              disaster: 'earthquake',
              country_code: 'JPN',
              country_name: 'Japan',
              status: 'completed',
              selected_event: null,
              sources: [],
              warnings: [],
              sections: [],
              partial: false,
              termination_reason: 'grounded_answer_composed',
            },
            {
              target_id: 'target-slide',
              disaster: 'landslide',
              country_code: 'JPN',
              country_name: 'Japan',
              status: 'coverage_unavailable',
              selected_event: null,
              sources: [],
              warnings: ['No matching event.'],
              sections: [],
              partial: true,
              termination_reason: 'coverage_unavailable',
            },
          ],
          cross_hazard_assessment: {
            status: 'associated',
            summary: 'The maintained rule found a spatiotemporal association.',
            limitation: 'Spatial and temporal proximity does not establish causation.',
          },
          correlations: [
            {
              correlation_id: 'correlation-1',
              rule_id: 'compound-hazard:earthquake-landslide:v1',
              relationship: 'spatiotemporal_association',
              first_event_id: 'quake',
              first_physical_event_id: null,
              first_disaster: 'earthquake',
              second_event_id: 'slide',
              second_physical_event_id: null,
              second_disaster: 'landslide',
              distance_km: 22.2,
              time_delta_seconds: 3600,
              source_ids: ['fixture'],
              summary: 'The events are close.',
              limitation:
                'Spatial and temporal proximity does not establish causation.',
            },
          ],
        }}
      />,
    );

    expect(screen.getByText(/Earthquake/)).toBeVisible();
    expect(screen.getByText(/Landslide/)).toBeVisible();
    expect(screen.getByText('Partial investigation')).toBeVisible();
    expect(screen.getByText('Spatiotemporal association')).toBeVisible();
    expect(screen.getAllByText(/does not establish causation/i)).not.toHaveLength(0);
    expect(screen.queryByText(/caused/i)).not.toBeInTheDocument();
  });
});

it.each([
  [null, null, null, 'Event time unresolved'],
  ['2026-11-24T00:00:00Z', '2026-11-30T00:00:00Z', 'range', '2026-11-24 to 2026-11-29'],
  ['2026-11-24T00:00:00Z', '2026-11-30T00:00:00Z', 'week', '2026-11-24 to 2026-11-30'],
  ['2026-11-24T00:00:00Z', null, 'day', '2026-11-24 (date only)'],
] as const)(
  'preserves the selected event date for %s to %s (%s)',
  (event_time, event_time_end, event_time_precision, expected) => {
    const country = { country_code: 'VNM', country_name: 'Vietnam' };
    const source = {
      source_id: 'news',
      publisher: 'Wire',
      title: 'Flood report',
      canonical_url: 'https://example.org/news',
      retrieved_at: '2026-12-01T00:00:00Z',
    };
    render(
      <InvestigationCaseView
        investigationCase={{
          case_id: 'case-flood',
          countries: [country],
          status: 'partial',
          partial: true,
          targets: [
            {
              ...country,
              target_id: 'flood',
              disaster: 'flood',
              status: 'partial',
              partial: true,
              selected_event: {
                event_id: 'flood',
                disaster: 'flood',
                location: 'Quảng Ngãi',
                geography_status: 'country',
                measurements: [],
                source,
                event_time,
                event_time_end,
                event_time_precision,
              },
              sources: [source],
              warnings: [],
              sections: [],
              termination_reason: 'partial_evidence',
            },
          ],
          cross_hazard_assessment: {
            status: 'insufficient_evidence',
            summary: 'One report.',
            limitation: 'No comparison available.',
          },
          correlations: [],
        }}
      />,
    );
    expect(screen.getByText(/Selected event/)).toHaveTextContent(expected);
  },
);
