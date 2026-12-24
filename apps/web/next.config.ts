import type { NextConfig } from 'next';

const nextConfig: NextConfig = {
  output: 'standalone',
  // Hosted model calls can run for five minutes before the API times out.
  experimental: process.env.API_PROXY_ORIGIN ? { proxyTimeout: 330_000 } : {},
  async rewrites() {
    const origin = process.env.API_PROXY_ORIGIN;
    return origin
      ? [{ source: '/api/v1/:path*', destination: `${origin}/api/v1/:path*` }]
      : [];
  },
  async headers() {
    return [
      {
        source: '/sw.js',
        headers: [
          { key: 'Content-Type', value: 'application/javascript; charset=utf-8' },
          { key: 'Cache-Control', value: 'no-cache, no-store, must-revalidate' },
          { key: 'Service-Worker-Allowed', value: '/' },
        ],
      },
    ];
  },
};

export default nextConfig;
