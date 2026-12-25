import { afterEach, expect, it, vi } from 'vitest';
import {
  fetchFieldReports,
  fetchDuplicateCandidates,
  fetchFieldReviewCapability,
} from '@/features/operations/api/fieldReportsClient';
afterEach(() => {
  vi.unstubAllGlobals();
});
function respond(body: unknown) {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(body)));
}

it.each([
  { available: 'false', reason: 'identity_missing' },
  { available: true, reason: 'identity_missing' },
  { available: false, reason: null },
  { available: true },
])('does not treat ambiguous review access as permission (%o)', async (value) => {
  respond(value);
  await expect(fetchFieldReviewCapability()).rejects.toThrow(/review access/i);
});

it.each([
  { available: true, reason: null },
  { available: false, reason: 'not_configured' },
  { available: false, reason: 'identity_missing' },
])('accepts the declared review state %o', async (value) => {
  respond(value);
  await expect(fetchFieldReviewCapability()).resolves.toEqual(value);
});

it.each(
  [
    { items: [] },
    [null],
    [{ report_ids: ['a'] }],
    [{ report_ids: ['a', 'b'], auto_merge: true }],
  ].map((value) => ({ value })),
)('rejects an unreadable duplicate list %o', async ({ value }) => {
  respond(value);
  await expect(fetchDuplicateCandidates()).rejects.toThrow(/duplicate/i);
});

const row = {
  report_id: 'one',
  report_type: 'road_blocked',
  text: 'Nước ngập',
  captured_at: '2026-10-18T07:30:00Z',
  review_state: 'pending_review',
  authority: 'unverified',
  submitter_channel: 'operator-form',
  location_precision: 'approximate',
  location_uncertainty_m: 50,
};
it.each(
  [
    { items: [] },
    [null],
    [row, row],
    [{ ...row, review_state: 'rejected' }],
    [{ ...row, report_type: null }],
  ].map((value) => ({ value })),
)('rejects an invalid pending queue %o', async ({ value }) => {
  respond(value);
  await expect(fetchFieldReports()).rejects.toThrow(/field report/i);
});
it('keeps a valid unverified queue and duplicate hints readable', async () => {
  respond([row]);
  await expect(fetchFieldReports()).resolves.toEqual([row]);
  const hints = [{ report_ids: ['one', 'two'], auto_merge: false }];
  respond(hints);
  await expect(fetchDuplicateCandidates()).resolves.toEqual(hints);
});
