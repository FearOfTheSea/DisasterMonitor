import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  createFieldReport,
  fetchDuplicateCandidates,
  fetchFieldReports,
  fetchFieldReviewCapability,
  reviewFieldReport,
} from '@/features/operations/api/fieldReportsClient';
import { FieldReportWorkbench } from '@/features/operations/ui/FieldReportWorkbench';

vi.mock('@/features/operations/api/fieldReportsClient', () => ({
  createFieldReport: vi.fn(),
  fetchDuplicateCandidates: vi.fn(),
  fetchFieldReports: vi.fn(),
  fetchFieldReviewCapability: vi.fn(),
  reviewFieldReport: vi.fn(),
}));

const report = {
  report_id: 'field-report:one',
  report_type: 'road_blocked',
  text: 'Water is covering the road beside the bridge.',
  captured_at: '2026-09-16T07:45:00Z',
  source_created_at: '2026-09-16T07:50:00Z',
  received_at: '2026-09-16T08:00:00Z',
  submitter_channel: 'operator-form',
  geometry: {
    kind: 'point' as const,
    coordinates: [{ longitude: 106, latitude: 21 }],
  },
  location_precision: 'approximate' as const,
  location_uncertainty_m: 100,
  media: [],
  import_provenance: null,
  review_state: 'pending_review' as const,
  authority: 'unverified' as const,
  tags: [],
  associated_event_id: null,
  review_revision: 0,
};

async function openReport() {
  const user = userEvent.setup();
  render(<FieldReportWorkbench />);
  await user.click(screen.getByText('Add field report'));
  await user.type(screen.getByLabelText('Field report text'), 'Road closed.');
  return user;
}

describe('FieldReportWorkbench', () => {
  afterEach(() => cleanup());

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(fetchFieldReports).mockResolvedValue([report]);
    vi.mocked(fetchFieldReviewCapability).mockResolvedValue({
      available: true,
      reason: null,
    });
    vi.mocked(fetchDuplicateCandidates).mockResolvedValue([
      {
        candidate_id: 'duplicate:one',
        report_ids: ['field-report:one', 'field-report:two'],
        time_delta_seconds: 300,
        distance_km: 0.4,
        same_type: true,
        score: 0.91,
        auto_merge: false,
      },
    ]);
    vi.mocked(createFieldReport).mockResolvedValue(report);
    vi.mocked(reviewFieldReport).mockResolvedValue({
      report: { ...report, review_state: 'associated', associated_event_id: 'event-1' },
      review: {
        review_id: 'field-review:one',
        report_id: report.report_id,
        decision: 'associate_to_event',
        reviewer_id: 'operator:local',
        rationale: 'Matches the selected event in time and place.',
        reviewed_at: '2026-09-16T08:05:00Z',
        event_id: 'event-1',
        authority_policy_id: null,
        revision: 1,
      },
      operator_observation: null,
    });
  });

  it('submits point reports as unverified with explicit time and uncertainty', async () => {
    const user = userEvent.setup();
    render(<FieldReportWorkbench selectedIncidentId="event-1" />);
    await screen.findByText('Water is covering the road beside the bridge.');

    await user.selectOptions(screen.getByLabelText('Report type'), 'flooding');
    await user.type(screen.getByLabelText('Field report text'), 'Floodwater rising.');
    await user.clear(screen.getByLabelText('Captured at'));
    await user.type(screen.getByLabelText('Captured at'), '2026-09-16T07:30');
    await user.clear(screen.getByLabelText('Source created at'));
    await user.type(screen.getByLabelText('Source created at'), '2026-09-16T07:35');
    await user.clear(screen.getByLabelText('Longitude'));
    await user.type(screen.getByLabelText('Longitude'), '106.1');
    await user.clear(screen.getByLabelText('Latitude'));
    await user.type(screen.getByLabelText('Latitude'), '21.1');
    await user.clear(screen.getByLabelText('Location uncertainty in metres'));
    await user.type(screen.getByLabelText('Location uncertainty in metres'), '250');
    await user.click(screen.getByRole('button', { name: 'Submit unverified report' }));

    await waitFor(() => expect(createFieldReport).toHaveBeenCalledOnce());
    expect(createFieldReport).toHaveBeenCalledWith(
      expect.objectContaining({
        report_type: 'flooding',
        text: 'Floodwater rising.',
        submitter_channel: 'operator-form',
        location_precision: 'approximate',
        location_uncertainty_m: 250,
        geometry: { type: 'Point', coordinates: [106.1, 21.1] },
        attachments: [],
      }),
    );
    expect(await screen.findByText('Report queued as unverified.')).toBeInTheDocument();
  });

  it('rejects blank polygon axes and submits corrected zero coordinates', async () => {
    const user = await openReport();
    await user.selectOptions(screen.getByLabelText('Geometry'), 'polygon');
    const field = screen.getByLabelText(/Polygon coordinates/);
    const submit = screen.getByRole('button', { name: 'Submit unverified report' });
    await user.type(field, '1,1{Enter}2,{Enter}2,1{Enter}1,1');
    await user.click(submit);
    expect(createFieldReport).not.toHaveBeenCalled();
    expect(await screen.findByRole('alert')).toHaveTextContent(/longitude/i);
    await user.clear(field);
    await user.type(field, '1,1{Enter}2,0{Enter}2,1{Enter}1,1');
    await user.click(submit);
    expect(createFieldReport).toHaveBeenCalledWith(
      expect.objectContaining({
        geometry: {
          type: 'Polygon',
          coordinates: [
            [
              [1, 1],
              [2, 0],
              [2, 1],
              [1, 1],
            ],
          ],
        },
      }),
    );
  });

  it.each(['Infinity', '181', '0x10'])(
    'rejects invalid longitude %s before upload',
    async (value) => {
      const user = await openReport();
      await user.type(screen.getByLabelText('Longitude'), value);
      await user.type(screen.getByLabelText('Latitude'), '21');
      await user.click(
        screen.getByRole('button', { name: 'Submit unverified report' }),
      );
      expect(createFieldReport).not.toHaveBeenCalled();
      expect(await screen.findByRole('alert')).toHaveTextContent(/longitude/i);
    },
  );

  it('blocks duplicate submissions until the server accepts the report', async () => {
    const pending = Promise.withResolvers<typeof report>();
    vi.mocked(createFieldReport).mockReturnValueOnce(pending.promise);
    const user = await openReport();
    await user.type(screen.getByLabelText('Longitude'), '0');
    await user.type(screen.getByLabelText('Latitude'), '0');
    const submit = screen.getByRole('button', { name: 'Submit unverified report' });
    await user.dblClick(submit);
    expect(createFieldReport).toHaveBeenCalledOnce();
    expect(submit).toBeDisabled();
    pending.resolve(report);
    await screen.findByText('Report queued as unverified.');
    expect(screen.getByLabelText('Field report text')).toHaveValue('');
  });

  it('keeps duplicate decisions human and supports explicit association review', async () => {
    const user = userEvent.setup();
    render(<FieldReportWorkbench selectedIncidentId="event-1" />);

    expect(
      await screen.findByText('Possible duplicate · never auto-merged'),
    ).toBeInTheDocument();
    await user.selectOptions(
      screen.getByLabelText('Review decision for field-report:one'),
      'associate_to_event',
    );
    await user.type(
      screen.getByLabelText('Review rationale for field-report:one'),
      'Matches the selected event in time and place.',
    );
    await user.click(
      screen.getByRole('button', { name: 'Record field report review' }),
    );

    await waitFor(() =>
      expect(reviewFieldReport).toHaveBeenCalledWith(
        'field-report:one',
        expect.objectContaining({
          decision: 'associate_to_event',
          event_id: 'event-1',
          authority_policy_id: null,
        }),
      ),
    );
  });

  it('prevents competing review clicks and keeps the rationale after a failed save', async () => {
    const user = userEvent.setup();
    const pending = Promise.withResolvers<never>();
    vi.mocked(reviewFieldReport).mockReturnValueOnce(pending.promise);
    render(<FieldReportWorkbench />);
    const reason = await screen.findByLabelText(/Review rationale/);
    await user.type(reason, 'Not yet confirmed.');
    const submit = screen.getByRole('button', { name: 'Record field report review' });
    await user.dblClick(submit);
    expect(reviewFieldReport).toHaveBeenCalledOnce();
    expect(reason).toBeDisabled();
    pending.reject(new Error('Save failed'));
    expect(await screen.findByRole('alert')).toHaveTextContent('Save failed');
    expect(submit).toBeEnabled();
    expect(reason).toHaveValue('Not yet confirmed.');
    vi.mocked(fetchFieldReports).mockRejectedValueOnce(new Error('Refresh failed'));
    await user.click(submit);
    await screen.findByText('Refresh failed');
    expect(screen.queryByText(report.text)).not.toBeInTheDocument();
  });

  it('discards an older queue response after a successful submission', async () => {
    const initial = Promise.withResolvers<(typeof report)[]>();
    vi.mocked(fetchFieldReports).mockReturnValueOnce(initial.promise);
    const user = await openReport();
    await user.type(screen.getByLabelText('Longitude'), '0');
    await user.type(screen.getByLabelText('Latitude'), '0');
    await user.click(screen.getByRole('button', { name: 'Submit unverified report' }));
    await screen.findByText(report.text);
    await act(async () => initial.resolve([]));
    expect(screen.getByText(report.text)).toBeInTheDocument();
  });

  it('disables review when trusted identity is unavailable', async () => {
    vi.mocked(fetchFieldReviewCapability).mockResolvedValue({
      available: false,
      reason: 'not_configured',
    });
    render(<FieldReportWorkbench selectedIncidentId="event-1" />);
    await screen.findByText('Water is covering the road beside the bridge.');
    expect(await screen.findByText(/Review is unavailable until/)).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Record field report review' }),
    ).toBeDisabled();
  });

  it.each(['identity', 'duplicates'])(
    'shows pending reports when the %s check fails and restores review on refresh',
    async (check) => {
      const user = userEvent.setup();
      if (check === 'identity')
        vi.mocked(fetchFieldReviewCapability).mockRejectedValueOnce(
          new Error('Identity service offline.'),
        );
      else
        vi.mocked(fetchDuplicateCandidates).mockRejectedValueOnce(
          new Error('Duplicates offline.'),
        );
      render(<FieldReportWorkbench />);
      const alert = await screen.findByRole('alert');
      expect(alert).toHaveTextContent(
        check === 'identity' ? /review access/i : /duplicate check/i,
      );
      expect(screen.getByText(report.text)).toBeVisible();
      expect(screen.queryByText(/proxy is configured/i)).toBeNull();
      const review = screen.getByLabelText(/Review rationale/);
      expect(review).toBeDisabled();
      await user.click(screen.getByRole('button', { name: 'Refresh' }));
      await waitFor(() => expect(review).toBeEnabled());
      expect(screen.queryByRole('alert')).toBeNull();
      expect(screen.getByText(/possible duplicate/i)).toBeVisible();
      expect(reviewFieldReport).not.toHaveBeenCalled();
    },
  );

  it('keeps the queue visible and review disabled while access is still being checked', async () => {
    const check = Promise.withResolvers<{ available: boolean; reason: null }>();
    vi.mocked(fetchFieldReviewCapability).mockReturnValueOnce(check.promise);
    render(<FieldReportWorkbench />);
    expect(await screen.findByText(report.text)).toBeVisible();
    expect(screen.queryByText(/proxy is configured/i)).toBeNull();
    expect(screen.getByLabelText(/Review rationale/)).toBeDisabled();
    await act(async () => check.resolve({ available: true, reason: null }));
    expect(screen.getByLabelText(/Review rationale/)).toBeEnabled();
  });

  it('keeps the queue outage visible after a separate submission fails validation', async () => {
    vi.mocked(fetchFieldReports).mockRejectedValueOnce(new Error('Queue offline.'));
    const user = await openReport();
    await screen.findByText('Queue offline.');
    await user.click(screen.getByRole('button', { name: 'Submit unverified report' }));
    expect(screen.getByText(/Enter a longitude/)).toBeVisible();
    expect(screen.getByText('Queue offline.')).toBeVisible();
    expect(screen.queryByText(/No field reports await/)).toBeNull();
    expect(screen.queryByText(/proxy is configured/)).toBeNull();
  });
  it('keeps focus on keyboard refresh and blocks duplicate reads while the queue is pending', async () => {
    const user = userEvent.setup();
    render(<FieldReportWorkbench />);
    await screen.findByText(report.text);
    const pending = Promise.withResolvers<(typeof report)[]>();
    vi.mocked(fetchFieldReports).mockReturnValueOnce(pending.promise);
    const refresh = screen.getByRole('button', { name: 'Refresh' });
    refresh.focus();
    await user.keyboard('{Enter}{Enter}');
    expect(refresh).toHaveAttribute('aria-disabled', 'true');
    expect(refresh).toHaveFocus();
    expect(fetchFieldReports).toHaveBeenCalledTimes(2);
    expect(screen.getByLabelText(/Review rationale/)).toBeDisabled();
    await act(async () => pending.resolve([report]));
    expect(refresh).toHaveFocus();
    expect(screen.getByLabelText(/Review rationale/)).toBeEnabled();
  });
});
