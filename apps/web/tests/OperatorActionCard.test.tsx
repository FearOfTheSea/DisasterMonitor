import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { OperatorActionCard } from '@/features/assistant/ui/OperatorActionCard';
import { japanWatch } from './fixtures/watch';
import { watchScopeLabel } from '@/features/operations/model/incidentWatch';

const action = {
  action_id: 'earthquake-watch',
  action_type: 'create_incident_watch',
  risk: 'confirmation_required',
  disaster: 'earthquake',
  refresh_interval_seconds: 900,
  label: 'Earthquake watch',
  scope: { kind: 'country', country_code: 'JPN', country_name: null },
} as const;

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

async function confirm(watches: unknown[]) {
  const user = userEvent.setup();
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(Response.json(watches))
    .mockResolvedValueOnce(Response.json(japanWatch));
  vi.stubGlobal('fetch', fetcher);
  const ready = vi.fn();
  render(<OperatorActionCard action={action} onWatchReady={ready} />);
  await user.click(
    screen.getByRole('button', { name: 'Confirm and create Incident Watch' }),
  );
  expect(ready).toHaveBeenCalledOnce();
  return fetcher;
}

it('does not match countries by two absent names', async () => {
  const fetcher = await confirm([
    { ...japanWatch, scope: { ...action.scope, country_code: 'VNM' } },
  ]);
  expect(fetcher).toHaveBeenCalledTimes(2);
  expect(fetcher.mock.calls[1][1].method).toBe('POST');
  expect(JSON.parse(fetcher.mock.calls[1][1].body).scope.country).toBe('JPN');
});

it('identifies a paused watch without creating or enabling a duplicate', async () => {
  const fetcher = await confirm([
    { ...japanWatch, scope: action.scope, enabled: false },
  ]);
  expect(fetcher).toHaveBeenCalledOnce();
  expect(screen.getByRole('button', { name: /paused/i })).toBeDisabled();
});

it('shows a country code when its name is missing', () => {
  expect(watchScopeLabel({ scope: action.scope })).toBe('JPN');
});

it('does not submit a duplicate when the watch list is malformed', async () => {
  const user = userEvent.setup();
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(Response.json([{ ...japanWatch, enabled: 'false' }]));
  vi.stubGlobal('fetch', fetcher);
  const ready = vi.fn();
  render(<OperatorActionCard action={action} onWatchReady={ready} />);
  await user.click(
    screen.getByRole('button', { name: 'Confirm and create Incident Watch' }),
  );
  expect(fetcher).toHaveBeenCalledOnce();
  expect(ready).not.toHaveBeenCalled();
  expect(screen.getByText(/Invalid watch list/)).toBeVisible();
});
