---
paths:
  - "e2e/**"
  - "playwright.config.ts"
  - "src/**/*.test.ts"
  - "src/**/*.test.tsx"
  - "src/test/**"
  - "src/__mocks__/**"
  - "src/__fixtures__/**"
---

# Testing strategy and E2E setup (CLAUDE.md, full text)

Moved line for line from the project `CLAUDE.md` on 2026-12-12 (the sections Testing Strategy and E2E Test Setup). It records closed or settled work. The current state of the project is the board, section 0 of `CLAUDE.md`.

## Testing Strategy
- Unit tests: Vitest + Testing Library (every component, hook, utility)
- E2E tests: Playwright (auth flows, dashboard interactions, feature smoke tests)
- Mocking: Binance REST via `vi.mock`, WebSocket via MockWebSocket class, MongoDB via mongodb-memory-server, Redis via module mock
- Fixtures in `src/__fixtures__/`, mocks in `src/__mocks__/`
- Tests live alongside source: `src/lib/utils.ts` -> `src/lib/utils.test.ts`

## E2E Test Setup
E2E tests require Docker MongoDB running (`docker-compose up -d`).

**Playwright project structure** (`playwright.config.ts`):
- `setup` -- Registers a test user via `/api/auth/register`, logs in via the UI, saves `storageState` to `e2e/.auth/user.json`
- `unauthenticated` -- Tests that run without auth (login/register page rendering, redirects)
- `authenticated` -- Tests that depend on `setup` and use the saved storage state (every signed-in screen)

**E2E spec files** (`e2e/`):
- `auth.setup.ts` -- Auth setup project (runs first)
- `auth.spec.ts` -- Unauthenticated auth page tests
- `dashboard-layout.spec.ts`, `shell.spec.ts` -- Authenticated app shell tests (top bar, phone bottom bar, More sheet, coin search, alerts bell)
- `dashboard.spec.ts` and one spec per screen (lab, focus, signals, portfolio, journal, notes, alerts, cost-check, backtest, calibration) -- Authenticated feature tests
- `landing.spec.ts`, `landing-mobile.spec.ts`, `marketing-pages.spec.ts` -- Public site tests
- Admin specs skip themselves for the non-admin CI user; data that a test creates gets a unique name and is cleaned up, because CI retries run on the same database

**Notes:**
- Binance REST may 403 from US IPs -- E2E tests for market data accept either loaded or error/loading state
- `e2e/.auth/` is gitignored (contains ephemeral session state)
