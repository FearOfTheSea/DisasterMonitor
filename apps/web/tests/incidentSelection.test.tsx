import { HttpResponseError } from '@/shared/api/http';
import { cleanup, renderHook, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { fetchActiveIncident } from '@/features/incidents/api/incidentsClient';
import { useIncidentSelection } from '@/features/incidents/hooks/useIncidentSelection';
import type {
  ActiveIncident,
  IncidentMapRecord,
} from '@/features/incidents/model/activeIncidents';

import { SPARSE_INCIDENT_RESPONSE } from './fixtures/incidents';

vi.mock('@/features/incidents/api/incidentsClient', () => ({
  fetchActiveIncident: vi.fn(),
}));
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

it('resolves a provider alias even when no loaded page contains the event', async () => {
  const incident = {
    event_id: 'new-provider:1',
    physical_event_id: 'physical:1',
    source: SPARSE_INCIDENT_RESPONSE.source,
    provider_ids: ['old-provider:1', 'new-provider:1'],
  } as ActiveIncident;
  vi.mocked(fetchActiveIncident).mockResolvedValue(incident);
  const { result, rerender } = renderHook(
    ({ records }) => useIncidentSelection('old-provider:1', records),
    { initialProps: { records: [] as IncidentMapRecord[] } },
  );
  await waitFor(() => expect(result.current.incident).toBe(incident));
  rerender({
    records: [
      {
        ...incident,
        event_id: 'unrelated',
        physical_event_id: 'physical:2',
        provider_ids: [],
      },
    ],
  });
  expect(result.current.incident).toBe(incident);
});

it('explains an ambiguous link without selecting a candidate', async () => {
  vi.mocked(fetchActiveIncident).mockRejectedValue(
    new Error('Incident identifier is ambiguous.'),
  );
  const { result } = renderHook(() => useIncidentSelection('old-physical:1', []));
  await waitFor(() => expect(result.current.error).toContain('ambiguous'));
  expect(result.current.incident).toBeUndefined();
});

it('resolves a shared alias directly instead of inspecting the first matching record', async () => {
  const candidates = ['one', 'two'].map(
    (event_id) =>
      ({
        ...SPARSE_INCIDENT_RESPONSE,
        event_id,
        provider_ids: ['shared:1'],
      }) as ActiveIncident,
  );
  vi.mocked(fetchActiveIncident).mockRejectedValue(
    new HttpResponseError('Ambiguous incident', 409),
  );
  const { result } = renderHook(() => useIncidentSelection('shared:1', candidates));
  expect(result.current.incident).toBeUndefined();
  await waitFor(() => expect(result.current.error).toContain('Ambiguous'));
  expect(fetchActiveIncident).toHaveBeenCalledWith('shared:1', expect.any(AbortSignal));
  expect(result.current.incident).toBeUndefined();
});

it('withdraws the local match when the server reports a split identity', async () => {
  const local = {
    ...SPARSE_INCIDENT_RESPONSE,
    provider_ids: [SPARSE_INCIDENT_RESPONSE.event_id],
    physical_event_id: 'physical:1',
  } as ActiveIncident;
  vi.mocked(fetchActiveIncident).mockRejectedValue(
    new HttpResponseError('Ambiguous incident', 409),
  );
  const { result } = renderHook(() => useIncidentSelection('physical:1', [local]));
  await waitFor(() => expect(result.current.error).toContain('Ambiguous'));
  expect(fetchActiveIncident).toHaveBeenCalledWith(
    'physical:1',
    expect.any(AbortSignal),
  );
  expect(result.current.incident).toBeUndefined();
});
