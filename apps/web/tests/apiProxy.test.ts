import { afterEach, expect, it, vi } from 'vitest';

afterEach(() => {
  vi.unstubAllEnvs();
  vi.resetModules();
});

it('keeps the same-origin API path and allows the hosted model its full response time', async () => {
  vi.stubEnv('API_PROXY_ORIGIN', 'http://api:8001');
  const { default: config } = await import('../next.config');
  expect(await config.rewrites?.()).toEqual([
    { source: '/api/v1/:path*', destination: 'http://api:8001/api/v1/:path*' },
  ]);
  expect(config.experimental?.proxyTimeout).toBeGreaterThan(60_000);
});
