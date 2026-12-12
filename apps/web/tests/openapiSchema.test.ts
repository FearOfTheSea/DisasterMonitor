import { describe, expect, expectTypeOf, it } from 'vitest';
import {
  matchesApiSchema,
  type MonitoringReadinessResponse,
} from '@/shared/api/generated/assistant';
import { matchesOpenApiSchema } from '@/shared/api/openapiSchema';

describe('OpenAPI response validation', () => {
  it('applies the item schema only after the positional schemas', () => {
    const schema = {
      type: 'array',
      prefixItems: [{ type: 'string' }, { type: 'integer' }],
      items: { type: 'boolean' },
    };

    expect(matchesOpenApiSchema(['fixture'], schema, {})).toBe(true);
    expect(matchesOpenApiSchema(['fixture', 1, true], schema, {})).toBe(true);
    expect(matchesOpenApiSchema(['fixture', 'invalid'], schema, {})).toBe(false);
    expect(matchesOpenApiSchema(['fixture', 1, 'invalid'], schema, {})).toBe(false);
  });

  it('rejects items when the schema forbids them', () => {
    const schema = { type: 'array', items: false };

    expect(matchesOpenApiSchema([], schema, {})).toBe(true);
    expect(matchesOpenApiSchema([1], schema, {})).toBe(false);
  });

  it('counts Unicode characters in string limits', () => {
    const value = '🌊';

    expect(matchesOpenApiSchema(value, { type: 'string', maxLength: 1 }, {})).toBe(
      true,
    );
    expect(matchesOpenApiSchema(value, { type: 'string', minLength: 2 }, {})).toBe(
      false,
    );
  });

  it('narrows a validated response to the type of its schema', () => {
    const response: unknown = {
      status: 'degraded',
      durable_storage: true,
      scheduler_worker_configured: true,
      projection_available: false,
      detail: 'Projection pending.',
    };

    if (!matchesApiSchema('MonitoringReadinessResponse', response)) {
      throw new Error('The monitoring response did not match its schema.');
    }

    expectTypeOf(response).toEqualTypeOf<MonitoringReadinessResponse>();
  });
});
