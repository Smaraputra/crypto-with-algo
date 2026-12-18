import { defineConfig, devices } from '@playwright/test';
import { loadEnvConfig } from '@next/env';

// Load .env.local (and friends) into process.env so the setup project (which talks to
// MongoDB directly) shares the same MONGODB_URI as the dev server. In CI there is no
// .env.local, so the job-level env vars are used instead.
loadEnvConfig(process.cwd());

// With no ADMIN_EMAIL the admin routes answer 500, which no spec expects. An address no test user has makes such a
// run behave like CI. To run the admin specs, set ADMIN_EMAIL to the test user's address.
process.env.ADMIN_EMAIL ||= 'e2e-no-admin@example.invalid';

// E2E tests use dedicated TEST_PORT (defaults to 3300) to avoid conflicts with dev server
const TEST_PORT = process.env.TEST_PORT || '3300';

// Env shared by both servers: always-pass Turnstile keys, no Redis rate limiter, no SMTP (see webServer below).
const SERVER_ENV = `PORT=${TEST_PORT} ALLOW_REGISTRATION=true REDIS_URL= SMTP_HOST= NEXT_PUBLIC_TURNSTILE_SITE_KEY=1x00000000000000000000AA TURNSTILE_SECRET_KEY=1x0000000000000000000000000000000AA`;
// CI tests the production build (ci.yml assembles .next/standalone the way the Dockerfile does).
// Locally the dev server keeps the edit-and-rerun loop fast.
const SERVER_START = process.env.CI ? 'HOSTNAME=127.0.0.1 node .next/standalone/server.js' : 'npm run dev';

export default defineConfig({
  testDir: './e2e',
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  workers: process.env.CI ? 1 : 3,
  timeout: 60000,
  reporter: process.env.CI ? [['github'], ['html', { open: 'never' }]] : 'html',
  use: {
    baseURL: `http://localhost:${TEST_PORT}`,
    trace: 'on-first-retry',
    navigationTimeout: 30000,
  },
  projects: [
    // Auth setup -- runs first, saves storage state for authenticated tests
    {
      name: 'setup',
      testMatch: /auth\.setup\.ts/,
    },

    // Unauthenticated tests -- no dependencies, no stored auth
    {
      name: 'unauthenticated',
      use: {
        ...devices['Desktop Chrome'],
        viewport: { width: 1280, height: 720 },
      },
      testMatch: /auth\.spec\.ts|landing\.spec\.ts|marketing-pages\.spec\.ts|email-auth\.spec\.ts/,
    },

    // Mobile viewport tests -- unauthenticated, small screen
    {
      name: 'mobile',
      use: {
        ...devices['Desktop Chrome'],
        viewport: { width: 375, height: 667 },
      },
      testMatch: /landing-mobile\.spec\.ts/,
    },

    // Authenticated tests -- depend on setup project
    {
      name: 'authenticated',
      use: {
        ...devices['Desktop Chrome'],
        storageState: 'e2e/.auth/user.json',
      },
      dependencies: ['setup'],
      testIgnore: /auth\.(spec|setup)\.ts|landing\.spec\.ts|landing-mobile\.spec\.ts|marketing-pages\.spec\.ts|email-auth\.spec\.ts|live-data-tablet\.spec\.ts/,
    },

    // Tablet portrait tests
    {
      name: 'tablet-portrait',
      use: {
        ...devices['Desktop Chrome'],
        viewport: { width: 768, height: 1024 },
        hasTouch: true,
        storageState: 'e2e/.auth/user.json',
      },
      dependencies: ['setup'],
      testMatch: /live-data-tablet\.spec\.ts|when-to-look\.spec\.ts/,
    },

    // Tablet landscape tests
    {
      name: 'tablet-landscape',
      use: {
        ...devices['Desktop Chrome'],
        viewport: { width: 1024, height: 768 },
        hasTouch: true,
        storageState: 'e2e/.auth/user.json',
      },
      dependencies: ['setup'],
      testMatch: /live-data-tablet\.spec\.ts|when-to-look\.spec\.ts/,
    },
  ],
  webServer: {
    // Force Cloudflare's always-pass Turnstile test keys so the widget auto-succeeds
    // headlessly and server-side verification passes deterministically during E2E.
    // REDIS_URL='' disables the rate limiter (matching CI, which has no Redis) so
    // repeated local runs are not blocked by 429s on the auth endpoints.
    // SMTP_HOST='' keeps E2E off a real mail server (matching CI, which has no SMTP):
    // the auth routes catch the send failure and carry on. With .env.local's SMTP set,
    // every registration made a real SMTP round trip (about 11 s against a sandbox at
    // its recipient limit), enough to time out the auth setup and email-auth specs.
    command: `${SERVER_ENV} ${SERVER_START}`,
    url: `http://localhost:${TEST_PORT}`,
    reuseExistingServer: !process.env.CI,
  },
});
