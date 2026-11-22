import { describe, it, expect } from 'vitest';

import {
  ADMIN_API_PREFIXES,
  ADMIN_PAGE_PREFIXES,
  isAdminOnlyApi,
  isAdminOnlyPage,
} from './policy';

describe('access policy', () => {
  it('holds the agreed admin-only page prefixes', () => {
    expect([...ADMIN_PAGE_PREFIXES]).toEqual([
      '/research',
      '/backtest',
      '/cost-check',
      '/trader',
      '/admin',
    ]);
  });

  it('holds the agreed admin-only API prefixes', () => {
    expect([...ADMIN_API_PREFIXES]).toEqual([
      '/api/signals',
      '/api/signal-templates',
      '/api/historical-snapshots',
      '/api/trade-plan',
      '/api/focus',
      '/api/market/levels',
      '/api/indicators',
      '/api/backtests',
      '/api/strategies',
      '/api/candles/backfill',
      '/api/cost-check',
    ]);
  });

  describe('isAdminOnlyPage', () => {
    it.each([
      '/research',
      '/research/score',
      '/research/record',
      '/research/rv-v1-revalidation',
      '/backtest',
      '/cost-check',
      '/trader',
      '/trader/positions',
      '/admin/calibration',
    ])('marks %s admin-only', (pathname) => {
      expect(isAdminOnlyPage(pathname)).toBe(true);
    });

    it.each([
      '/',
      '/market',
      '/market/BTCUSDT',
      '/portfolio',
      '/journal',
      '/alerts',
      '/research-notes',
      '/backdrop',
      '/cost-checklist',
    ])('leaves %s open', (pathname) => {
      expect(isAdminOnlyPage(pathname)).toBe(false);
    });

    it('treats a trailing slash as the same path', () => {
      expect(isAdminOnlyPage('/research/')).toBe(true);
      expect(isAdminOnlyPage('/market/')).toBe(false);
    });

    it('ignores query strings and hashes', () => {
      expect(isAdminOnlyPage('/research/score?symbol=BTCUSDT')).toBe(true);
      expect(isAdminOnlyPage('/backtest#run')).toBe(true);
      expect(isAdminOnlyPage('/market?symbol=BTCUSDT')).toBe(false);
    });
  });

  describe('isAdminOnlyApi', () => {
    it.each([
      '/api/signals',
      '/api/signals/latest',
      '/api/signals/lab-v4',
      '/api/signals/track-record/bars',
      '/api/signal-templates',
      '/api/signal-templates/day_trading',
      '/api/historical-snapshots',
      '/api/trade-plan',
      '/api/focus/mtf',
      '/api/market/levels',
      '/api/indicators/snapshot',
      '/api/backtests',
      '/api/backtests/abc123',
      '/api/strategies',
      '/api/strategies/abc123',
      '/api/candles/backfill',
      '/api/cost-check',
      '/api/cost-check/regime',
      '/api/cost-check/symbols',
    ])('marks %s admin-only', (pathname) => {
      expect(isAdminOnlyApi(pathname)).toBe(true);
    });

    it.each([
      '/api/candles',
      '/api/candles/range',
      '/api/research-notes',
      '/api/research-notes/abc123',
      '/api/prices',
      '/api/prices/history',
      '/api/futures/funding',
      '/api/symbols',
      '/api/stream',
      '/api/stream/perp',
      '/api/journal',
      '/api/analytics/metrics',
      '/api/news',
      '/api/sentiment',
      '/api/watchlist',
      '/api/alerts',
      '/api/public/candles',
      '/api/public/lab-counts',
      '/api/auth/register',
      '/api/cron/check-alerts',
      '/api/trader/overview',
      '/api/health',
      '/api/signalsx',
      '/api/market/levelsx',
    ])('leaves %s open', (pathname) => {
      expect(isAdminOnlyApi(pathname)).toBe(false);
    });

    it('treats a trailing slash as the same path', () => {
      expect(isAdminOnlyApi('/api/signals/')).toBe(true);
      expect(isAdminOnlyApi('/api/candles/')).toBe(false);
    });

    it('ignores query strings', () => {
      expect(isAdminOnlyApi('/api/signals/latest?symbol=BTCUSDT')).toBe(true);
      expect(isAdminOnlyApi('/api/candles?symbol=BTCUSDT')).toBe(false);
    });
  });
});
