import { cleanup, render, screen, within } from '@testing-library/react';
import { afterEach, it, expect } from 'vitest';
import { DisasterReportView } from '@/features/assistant/ui/AssistantEvidenceViews';
import type { AssistantReport } from '@/shared/types/assistant';
import { formatTime } from '@/shared/model/localTime';

afterEach(cleanup);

const source: AssistantReport['sources'][number] = {
  source_id: 'fixture',
  title: 'Flood report',
  publisher: 'Riverton Daily',
  canonical_url: 'https://example.test/report',
  published_at: '2026-08-05T00:00:00Z',
  publication_precision: 'day',
  source_age_seconds: 97200,
  retrieved_at: '2026-08-06T03:00:00Z',
};

function show(article: typeof source) {
  const report: AssistantReport = {
    responseType: 'current_disaster',
    sources: [article],
    warnings: [],
    sections: [],
    partial: false,
    claims: [],
    timeline: [],
    selectedEvent: {
      disaster: 'flood',
      event_id: 'fixture-1',
      event_time: null,
      location: 'Riverton',
      geography_status: 'worldwide',
      measurements: [],
      source: article,
    },
  };
  render(<DisasterReportView report={report} message="Roads closed" />);
  return screen.getByRole('link', { name: /Riverton Daily/ });
}

it('keeps the publisher day in the report and link without inferring an hour or age', () => {
  const link = show(source);
  expect(link).toHaveTextContent('Published: 2026-08-05 (date only)');
  expect(link).toHaveTextContent('Retrieved: ' + formatTime(source.retrieved_at));
  expect(screen.getByText('2026-08-05 (date only)')).toHaveAttribute(
    'datetime',
    '2026-08-05',
  );
  expect(screen.queryByText(/27h 0m old/)).toBeNull();
  expect(screen.queryByTitle(/Source evidence/)).toBeNull();
});

it('keeps the original date visible alongside an exact update and dates the age estimate', () => {
  const updated_at = '2026-08-05T18:30:00Z';
  const link = show({ ...source, updated_at, source_age_seconds: 30600 });
  expect(link).toHaveTextContent('Published: 2026-08-05 (date only)');
  expect(link).toHaveTextContent('Updated: ' + formatTime(updated_at));
  expect(within(link).getByText('Age at retrieval')).toBeVisible();
});

it('does not present a retrieval or legacy placeholder as a known publication', () => {
  const link = show({
    ...source,
    publication_precision: 'unknown',
    source_age_seconds: null,
  });
  expect(link).toHaveTextContent('Published: Unknown');
  expect(link).toHaveTextContent('Retrieved: ' + formatTime(source.retrieved_at));
  expect(screen.getByText('Retrieved')).toBeVisible();
  expect(screen.queryByTitle(/Source evidence/)).toBeNull();
});

it('does not restore an invented midnight in a situation report timeline', () => {
  const report: AssistantReport = {
    responseType: 'current_disaster',
    sources: [],
    warnings: [],
    sections: [],
    partial: false,
    claims: [],
    timeline: [
      {
        entry_id: 'bulletin',
        event_type: 'situation_report',
        title: 'Situation report updated',
        occurred_at: source.published_at!,
        source,
        detail: 'River flooding.',
      },
    ],
  };
  render(<DisasterReportView report={report} message="Roads closed" />);
  const timeline = screen.getByRole('region', { name: 'Report evidence timeline' });
  expect(timeline).not.toHaveTextContent(formatTime(source.published_at!));
  expect(timeline).toHaveTextContent('2026-08-05 (date only)');
});
