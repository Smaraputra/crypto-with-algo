import type { NextConfig } from "next";

const cspDirectives = [
  "default-src 'self'",
  // challenges.cloudflare.com: Cloudflare Turnstile widget script
  "script-src 'self' 'unsafe-inline' https://static.cloudflareinsights.com https://challenges.cloudflare.com",
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "font-src 'self'",
  "connect-src 'self' https://cloudflareinsights.com https://challenges.cloudflare.com",
  // Turnstile renders its challenge inside an iframe from this origin
  "frame-src 'self' https://challenges.cloudflare.com",
  "frame-ancestors 'none'",
  "base-uri 'self'",
  "form-action 'self'",
  "worker-src 'self' blob:",
  "object-src 'none'",
].join("; ");

const nextConfig: NextConfig = {
  output: 'standalone',
  productionBrowserSourceMaps: false,
  // Next 16.4's `next dev` writes an AGENTS.md of AI-agent rules into the repo root on every run;
  // the project keeps its agent instructions elsewhere and adds no standalone Markdown docs.
  agentRules: false,
  // Route map redirects. A config redirect stays an HTTP redirect; a page-level redirect()
  // under the dashboard's loading boundaries would become a late client one.
  async redirects() {
    return [
      { source: '/analytics', destination: '/portfolio?tab=performance', permanent: false },
      { source: '/admin/optimization', destination: '/admin/calibration', permanent: false },
      { source: '/dashboard', destination: '/market', permanent: false },
      { source: '/focus', has: [{ type: 'query', key: 'symbol', value: '(?<symbol>[A-Z0-9]{2,20}USDT)' }], destination: '/market/:symbol', permanent: false },
      { source: '/focus', destination: '/market', permanent: false },
      { source: '/signal', destination: '/research', permanent: false },
      { source: '/signals', destination: '/research', permanent: false },
      { source: '/signals/:path*', destination: '/research/:path*', permanent: false },
      { source: '/lab', destination: '/research/record', permanent: false },
      { source: '/notes', destination: '/journal/notes', permanent: false },
    ];
  },
  async headers() {
    return [
      {
        source: "/(.*)",
        headers: [
          { key: "Content-Security-Policy", value: cspDirectives },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          {
            key: "Referrer-Policy",
            value: "strict-origin-when-cross-origin",
          },
          {
            key: "Permissions-Policy",
            value: "camera=(), microphone=(), geolocation=()",
          },
          {
            key: "Strict-Transport-Security",
            value: "max-age=31536000; includeSubDomains",
          },
        ],
      },
    ];
  },
};

export default nextConfig;
