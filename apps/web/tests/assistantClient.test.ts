import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  AssistantApiError,
  AssistantClient,
  toAssistantReport,
} from '@/features/assistant/api/assistantClient';

describe('AssistantClient', () => {
  afterEach(() => vi.restoreAllMocks());

  it('lists, loads, and deletes backend-owned conversations', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(
        JSON.stringify([
          {
            conversation_id: 'conversation-1',
            created_at: '2026-08-21T10:00:00Z',
            updated_at: '2026-08-21T10:01:00Z',
            preview: 'What happened?',
          },
        ]),
        { status: 200 },
      ),
    );
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          conversation_id: 'conversation-1',
          created_at: '2026-08-21T10:00:00Z',
          updated_at: '2026-08-21T10:01:00Z',
          messages: [
            {
              id: 'message-1',
              role: 'user',
              content: 'What happened?',
              created_at: '2026-08-21T10:00:00Z',
            },
            {
              id: 'message-2',
              role: 'assistant',
              content: 'A legacy answer.',
              created_at: '2026-08-21T10:01:00Z',
              assistant_response: null,
            },
          ],
        }),
        { status: 200 },
      ),
    );
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }));
    const client = new AssistantClient('http://localhost:8001/api/v1');

    await expect(client.listConversations()).resolves.toHaveLength(1);
    await expect(client.getConversation('conversation-1')).resolves.toMatchObject({
      messages: [
        { content: 'What happened?' },
        { content: 'A legacy answer.', assistant_response: null },
      ],
    });
    await expect(client.deleteConversation('conversation-1')).resolves.toBeUndefined();

    expect(fetchMock.mock.calls.map(([url, init]) => [url, init?.method])).toEqual([
      ['http://localhost:8001/api/v1/conversations', 'GET'],
      ['http://localhost:8001/api/v1/conversations/conversation-1', 'GET'],
      ['http://localhost:8001/api/v1/conversations/conversation-1', 'DELETE'],
    ]);
  });

  it('rejects a follow-up answer from a different conversation', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      Response.json({
        conversation_id: 'other',
        message: 'Unrelated answer',
        model: 'fixture',
      }),
    );
    await expect(
      new AssistantClient('/api/v1').ask('What changed?', 'active', {
        centerLatitude: 0,
        centerLongitude: 0,
        zoom: 2,
      }),
    ).rejects.toMatchObject({ status: 502 });
  });

  it.each([
    ['other', 'other'],
    ['active', 'other'],
  ])(
    'rejects an unrelated transcript or embedded answer (%s, %s)',
    async (conversation, answer) => {
      const timestamp = '2026-08-21T10:01:00Z';
      vi.spyOn(globalThis, 'fetch').mockResolvedValue(
        Response.json({
          conversation_id: conversation,
          created_at: timestamp,
          updated_at: timestamp,
          messages: [
            {
              id: 'message',
              role: 'assistant',
              content: 'An answer',
              created_at: timestamp,
              assistant_response: {
                conversation_id: answer,
                message: 'An answer',
                model: 'fixture',
              },
            },
          ],
        }),
      );
      await expect(
        new AssistantClient('/api/v1').getConversation('active'),
      ).rejects.toMatchObject({ status: 502 });
    },
  );

  it('posts the typed question and current map view', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(
        JSON.stringify({
          message: 'Use the map to inspect the area.',
          conversation_id: 'session-1',
          model: 'fake-qwen',
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );
    const client = new AssistantClient('http://localhost:8001/api/v1');

    await expect(
      client.ask('What is visible?', null, {
        centerLatitude: 21.03,
        centerLongitude: 105.85,
        zoom: 10,
      }),
    ).resolves.toMatchObject({ model: 'fake-qwen' });
    expect(fetchMock).toHaveBeenCalledWith(
      'http://localhost:8001/api/v1/assistant',
      expect.objectContaining({
        method: 'POST',
        body: expect.stringContaining('center_latitude'),
      }),
    );
  });

  it('accepts a bounded two-hazard investigation case without a top-level event', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(
        JSON.stringify({
          message: 'Two-hazard investigation.',
          conversation_id: 'case-1',
          model: 'source-backed-investigation-agent',
          response_type: 'current_disaster_investigation_case',
          partial: true,
          investigation_case: {
            case_id: 'investigation-case:v1:test',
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
                sources: [],
                warnings: ['No matching event.'],
                sections: [],
                partial: true,
                termination_reason: 'coverage_unavailable',
              },
            ],
            cross_hazard_assessment: {
              status: 'insufficient_evidence',
              summary: 'One branch did not establish a selected event.',
              limitation:
                'Spatial and temporal proximity does not establish causation.',
            },
            correlations: [],
          },
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );
    const client = new AssistantClient('http://localhost:8001/api/v1');

    const answer = await client.ask('Investigate both hazards in Japan.', null, {
      centerLatitude: 0,
      centerLongitude: 0,
      zoom: 2,
    });

    expect(answer.selected_event).toBeUndefined();
    expect(answer.investigation_case?.targets).toHaveLength(2);
    expect(toAssistantReport(answer)?.investigationCase?.case_id).toBe(
      'investigation-case:v1:test',
    );
  });

  it('explains a rejected question without rendering validation objects or submitted text', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      Response.json(
        {
          detail: [
            {
              type: 'string_too_long',
              ctx: { max_length: 2000 },
              loc: ['body', 'question'],
              msg: 'String should have at most 2000 characters',
              input: 'private text',
            },
          ],
        },
        { status: 422 },
      ),
    );
    await expect(
      new AssistantClient('/api/v1').ask('a'.repeat(2001), null, {
        centerLatitude: 0,
        centerLongitude: 0,
        zoom: 2,
      }),
    ).rejects.toMatchObject({
      status: 422,
      message: 'Question must be 2,000 characters or fewer.',
    });
  });

  it('translates an API error into a stable client error', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ detail: 'The local model is unavailable.' }), {
        status: 503,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
    const client = new AssistantClient('http://localhost:8001/api/v1');

    await expect(
      client.ask('Will it flood?', null, {
        centerLatitude: 21,
        centerLongitude: 105,
        zoom: 8,
      }),
    ).rejects.toEqual(
      expect.objectContaining<Partial<AssistantApiError>>({ status: 503 }),
    );
  });

  it('accepts a validated viewport action from the assistant', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(
        JSON.stringify({
          message: 'Showing Japan on the map.',
          conversation_id: 'session-map',
          model: 'fake-qwen',
          map_action: {
            type: 'fit_bounds',
            bounds: [122, 20, 154, 46],
            label: 'Japan',
            max_zoom: 10,
          },
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );
    const client = new AssistantClient('http://localhost:8001/api/v1');

    await expect(
      client.ask('Zoom into Japan.', null, {
        centerLatitude: 21.03,
        centerLongitude: 105.85,
        zoom: 10,
      }),
    ).resolves.toMatchObject({
      map_action: { type: 'fit_bounds', label: 'Japan' },
    });
  });

  it('accepts only semantically consistent typed operator actions', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(
        JSON.stringify({
          message: 'Operator actions ready.',
          conversation_id: 'session-actions',
          model: 'source-backed-agent',
          operator_actions: [
            {
              action_id: 'time:24h',
              action_type: 'set_time_window',
              risk: 'automatic',
              operation: 'set',
              target: 'time_window',
              value: '24h',
              label: 'Show a 24-hour display window',
            },
            {
              action_id: 'create-watch:900',
              action_type: 'create_incident_watch',
              risk: 'confirmation_required',
              disaster: 'earthquake',
              scope: {
                kind: 'country',
                country_code: 'JPN',
                country_name: 'Japan',
              },
              refresh_interval_seconds: 900,
              label: 'Create a 15-minute earthquake watch for Japan',
            },
          ],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );
    const client = new AssistantClient('http://localhost:8001/api/v1');

    await expect(
      client.ask('Show the last day and watch Japan.', null, {
        centerLatitude: 0,
        centerLongitude: 0,
        zoom: 2,
      }),
    ).resolves.toMatchObject({
      operator_actions: [
        { action_type: 'set_time_window', value: '24h' },
        { action_type: 'create_incident_watch', refresh_interval_seconds: 900 },
      ],
    });

    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          message: 'Unsafe operator action.',
          conversation_id: 'session-actions',
          model: 'source-backed-agent',
          operator_actions: [
            {
              action_id: 'open:watches',
              action_type: 'open_panel',
              risk: 'automatic',
              operation: 'open',
              target: 'panel',
              value: 'operations',
              label: 'Open Evidence Operations',
            },
          ],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );
    await expect(
      client.ask('Open it.', null, {
        centerLatitude: 0,
        centerLongitude: 0,
        zoom: 2,
      }),
    ).rejects.toMatchObject({ status: 502 });
  });

  it('rejects arbitrary or malformed assistant UI actions', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(
        JSON.stringify({
          message: 'Unsafe action',
          conversation_id: 'session-map',
          model: 'fake-qwen',
          map_action: {
            type: 'run_javascript',
            code: 'arbitrary()',
          },
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );
    const client = new AssistantClient('http://localhost:8001/api/v1');

    await expect(
      client.ask('Move the map.', null, {
        centerLatitude: 21.03,
        centerLongitude: 105.85,
        zoom: 10,
      }),
    ).rejects.toEqual(
      expect.objectContaining<Partial<AssistantApiError>>({ status: 502 }),
    );
  });

  it('rejects nested payloads that violate the generated OpenAPI contract', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(
        JSON.stringify({
          message: 'Malformed event.',
          conversation_id: 'session-contract',
          model: 'source-backed-agent',
          selected_event: {
            event_id: 'event-1',
            disaster: 'earthquake',
            location: 'Test location',
            event_time: '2026-08-27T12:00:00Z',
            geometry: {
              kind: 'point',
              coordinates: [{ latitude: 0, longitude: 0 }],
              source_id: 'source-1',
              estimated: 'yes',
            },
            measurements: [],
            geography_status: 'in_country',
            source: {
              source_id: 'source-1',
              publisher: 'Publisher',
              title: 'Event notice',
              canonical_url: 'https://example.test/event',
              retrieved_at: '2026-08-27T12:01:00Z',
            },
          },
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );
    const client = new AssistantClient('http://localhost:8001/api/v1');

    await expect(
      client.ask('What happened?', null, {
        centerLatitude: 0,
        centerLongitude: 0,
        zoom: 2,
      }),
    ).rejects.toMatchObject({ status: 502 });
  });

  it('accepts valid generated-contract defaults omitted by the backend', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(
        JSON.stringify({
          message: 'Valid event.',
          conversation_id: 'session-contract',
          model: 'source-backed-agent',
          selected_event: {
            event_id: 'event-1',
            disaster: 'earthquake',
            location: 'Test location',
            event_time: '2026-08-27T12:00:00Z',
            geography_status: 'in_country',
            source: {
              source_id: 'source-1',
              publisher: 'Publisher',
              title: 'Event notice',
              canonical_url: 'https://example.test/event',
              retrieved_at: '2026-08-27T12:01:00Z',
            },
          },
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );
    const client = new AssistantClient('http://localhost:8001/api/v1');

    await expect(
      client.ask('What happened?', null, {
        centerLatitude: 0,
        centerLongitude: 0,
        zoom: 2,
      }),
    ).resolves.toMatchObject({
      selected_event: {
        disaster: 'earthquake',
        measurements: [],
        supplemental_geometry: [],
      },
    });
  });

  it('accepts valid cyclone layers and rejects semantic mixing or invalid times', async () => {
    const source = {
      source_id: 'noaa-nhc-cyclone-forecast',
      publisher: 'NOAA NHC/CPHC',
      title: 'Advisory forecast track',
      canonical_url: 'https://www.nhc.noaa.gov/fixture.kmz',
      published_at: '2026-08-31T03:00:00Z',
      updated_at: '2026-08-31T03:00:00Z',
      retrieved_at: '2026-08-31T03:05:00Z',
    };
    const layer = {
      layer_id: 'noaa-nhc:EP112026:advisory-016:forecast-track',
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
    };
    const event = {
      event_id: 'gdacs:tc:42',
      disaster: 'tropical_cyclone',
      location: 'Pacific Ocean',
      event_time: '2026-08-31T03:00:00Z',
      geography_status: 'worldwide',
      source,
      supplemental_geometry: [layer],
    };
    const response = (selectedEvent: object) =>
      new Response(
        JSON.stringify({
          message: 'Forecast context.',
          conversation_id: 'session-cyclone',
          model: 'source-backed-agent',
          selected_event: selectedEvent,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    vi.spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(response(event))
      .mockResolvedValueOnce(response({ ...event, disaster: 'earthquake' }))
      .mockResolvedValueOnce(
        response({
          ...event,
          supplemental_geometry: [{ ...layer, issued_at: 'not-a-time' }],
        }),
      );
    const client = new AssistantClient('http://localhost:8001/api/v1');
    const view = { centerLatitude: 0, centerLongitude: 0, zoom: 2 };

    await expect(client.ask('Forecast?', null, view)).resolves.toMatchObject({
      selected_event: {
        disaster: 'tropical_cyclone',
        supplemental_geometry: [{ semantic_role: 'forecast_track' }],
      },
    });
    await expect(client.ask('Mixed?', null, view)).rejects.toMatchObject({
      status: 502,
    });
    await expect(client.ask('Invalid?', null, view)).rejects.toMatchObject({
      status: 502,
    });
  });
});
