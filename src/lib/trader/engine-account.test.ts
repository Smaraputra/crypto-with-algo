import { describe, expect, it } from 'vitest';
import {
  markOf,
  riskStateOf,
  rollDay,
  utcDayKey,
  viewBook,
  type BookView,
  type MarkQuote,
} from './engine-account';
import { checkOrder, type RiskCaps, type RiskOrder } from './risk';
import type { TraderAccountRecord, TraderPositionRecord } from './types';

function buildPosition(overrides: Partial<TraderPositionRecord> = {}): TraderPositionRecord {
  return {
    positionId: 'pos-1',
    book: 'p1a',
    engineVersion: 1,
    ruleId: 'rule-1',
    symbol: 'BTCUSDT',
    side: 'long',
    qty: 1,
    entryPrice: 100,
    entryT: 1_000_000,
    leverage: 1,
    liquidationPrice: null,
    exitPlan: { timeStopAt: null, stopPrice: null },
    status: 'open',
    exitPrice: null,
    exitT: null,
    exitReason: null,
    fees: 0.05,
    funding: 0.01,
    realisedPnl: null,
    ...overrides,
  };
}

function buildQuote(overrides: Partial<MarkQuote> = {}): MarkQuote {
  return {
    bid: 99.9,
    ask: 100.1,
    t: 1_000_000,
    ...overrides,
  };
}

function buildAccount(overrides: Partial<TraderAccountRecord> = {}): TraderAccountRecord {
  return {
    book: 'p1a',
    startBalance: 1000,
    leverage: 1,
    dayKey: '2026-11-15',
    equityAtDayStart: 1000,
    dayLowEquity: 950,
    updatedAt: 1_000_000,
    ...overrides,
  };
}

describe('markOf', () => {
  it('returns the mid when quote is usable', () => {
    const now = 1_000_500;
    const quote = buildQuote({ bid: 99.9, ask: 100.1, t: 1_000_000 });
    const mark = markOf(quote, now, 5000);
    expect(mark).toBeCloseTo(100, 9);
  });

  it('returns null for unusable quotes or parameters', () => {
    const now = 1_000_500;
    const validQuote = buildQuote({ bid: 99.9, ask: 100.1, t: 1_000_000 });

    expect(markOf(null, now, 5000)).toBeNull();
    expect(markOf(undefined, now, 5000)).toBeNull();
    expect(markOf(buildQuote({ t: now - 5001 }), now, 5000)).toBeNull();
    expect(markOf(buildQuote({ t: now + 1 }), now, 5000)).toBeNull();
    expect(markOf(buildQuote({ bid: 0, ask: 100.1 }), now, 5000)).toBeNull();
    expect(markOf(buildQuote({ bid: 100, ask: 100 }), now, 5000)).toBeNull();
    expect(markOf(buildQuote({ bid: NaN, ask: 100.1 }), now, 5000)).toBeNull();
    expect(markOf(validQuote, NaN, 5000)).toBeNull();
    expect(markOf(validQuote, now, 0)).toBeNull();
  });
});

describe('viewBook', () => {
  it('computes account and position views for open positions', () => {
    const now = 1_000_000;
    const longPos = buildPosition({
      positionId: 'pos-long',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      leverage: 1,
      liquidationPrice: null,
      fees: 0.05,
      funding: 0.01,
    });
    const shortPos = buildPosition({
      positionId: 'pos-short',
      symbol: 'ETHUSDT',
      side: 'short',
      qty: 2,
      entryPrice: 50,
      leverage: 1,
      liquidationPrice: 99.0099,
      fees: 0.05,
      funding: 0.01,
    });

    const quotes = new Map<string, MarkQuote | null>([
      ['BTCUSDT', { bid: 103.9, ask: 104.1, t: now }],
      ['ETHUSDT', { bid: 50.9, ask: 51.1, t: now }],
    ]);

    const view = viewBook({
      startBalance: 1000,
      realisedClosed: -12.5,
      open: [longPos, shortPos],
      quotes,
      now,
      maxMarkAgeMs: 5000,
    });

    expect(view.ok).toBe(true);
    if (!view.ok) {
      return;
    }

    expect(view.account.walletBalance).toBeCloseTo(987.38, 9);
    expect(view.account.unrealisedPnl).toBeCloseTo(2, 9);
    expect(view.account.equity).toBeCloseTo(989.38, 9);
    expect(view.account.openNotional).toBeCloseTo(206, 9);
    expect(view.account.marginUsed).toBeCloseTo(200, 9);

    expect(view.positions).toHaveLength(2);

    const longView = view.positions[0]!;
    expect(longView.positionId).toBe('pos-long');
    expect(longView.symbol).toBe('BTCUSDT');
    expect(longView.liquidationPrice).toBeNull();
    expect(longView.liquidationDistance).toBeNull();
    expect(longView.liquidated).toBe(false);

    const shortView = view.positions[1]!;
    expect(shortView.positionId).toBe('pos-short');
    expect(shortView.symbol).toBe('ETHUSDT');
    expect(shortView.liquidationPrice).toBeCloseTo(99.0099, 9);
    expect(shortView.liquidationDistance).toBeCloseTo((99.0099 - 51) / 51, 9);
    expect(shortView.liquidated).toBe(false);
  });

  it('marks position as liquidated when mark reaches liquidation price', () => {
    const now = 1_000_000;
    const shortPos = buildPosition({
      positionId: 'pos-liq',
      symbol: 'ETHUSDT',
      side: 'short',
      qty: 1,
      entryPrice: 50,
      leverage: 1,
      liquidationPrice: 51,
      fees: 0.05,
      funding: 0.01,
    });

    const quotes = new Map<string, MarkQuote | null>([
      ['ETHUSDT', { bid: 50.9, ask: 51.1, t: now }],
    ]);

    const view = viewBook({
      startBalance: 1000,
      realisedClosed: 0,
      open: [shortPos],
      quotes,
      now,
      maxMarkAgeMs: 5000,
    });

    expect(view.ok).toBe(true);
    if (!view.ok) {
      return;
    }
    expect(view.positions[0]!.liquidated).toBe(true);
  });

  it('returns no_mark with missing symbols in position order without repeats when quotes are missing or stale', () => {
    const now = 1_000_000;
    const pos1 = buildPosition({
      positionId: 'pos-1',
      symbol: 'BTCUSDT',
    });
    const pos2 = buildPosition({
      positionId: 'pos-2',
      symbol: 'ETHUSDT',
    });

    const quotes = new Map<string, MarkQuote | null>([
      ['ETHUSDT', { bid: 100, ask: 102, t: now - 6000 }],
    ]);

    const view = viewBook({
      startBalance: 1000,
      realisedClosed: 0,
      open: [pos1, pos2],
      quotes,
      now,
      maxMarkAgeMs: 5000,
    });

    expect(view).toEqual({
      ok: false,
      reason: 'no_mark',
      missing: ['BTCUSDT', 'ETHUSDT'],
    });
  });

  it('handles empty open positions with empty quote map', () => {
    const view = viewBook({
      startBalance: 1000,
      realisedClosed: -50,
      open: [],
      quotes: new Map(),
      now: 1_000_000,
      maxMarkAgeMs: 5000,
    });

    expect(view.ok).toBe(true);
    if (!view.ok) {
      return;
    }
    expect(view.account.equity).toBeCloseTo(950, 9);
    expect(view.positions).toEqual([]);
  });

  it('throws RangeError when a closed position is passed in open', () => {
    const closedPos = buildPosition({
      positionId: 'pos-closed',
      status: 'closed',
    });

    expect(() =>
      viewBook({
        startBalance: 1000,
        realisedClosed: 0,
        open: [closedPos],
        quotes: new Map(),
        now: 1_000_000,
        maxMarkAgeMs: 5000,
      }),
    ).toThrow(RangeError);
  });
});

describe('utcDayKey', () => {
  it('formats UTC day as YYYY-MM-DD', () => {
    const ms1 = Date.UTC(2026, 10, 15, 23, 59, 59, 999);
    expect(utcDayKey(ms1)).toBe('2026-11-15');
    expect(utcDayKey(ms1 + 1)).toBe('2026-11-16');
  });

  it('throws RangeError for non-finite ms', () => {
    expect(() => utcDayKey(NaN)).toThrow(RangeError);
  });
});

describe('rollDay', () => {
  it('returns the same object when equity is higher on the same day', () => {
    const account = buildAccount({
      dayKey: '2026-11-15',
      equityAtDayStart: 1000,
      dayLowEquity: 950,
      updatedAt: 1_000_000,
    });
    const now = Date.UTC(2026, 10, 15, 12, 0, 0);
    const rolled = rollDay(account, 960, now);
    expect(rolled).toBe(account);
  });

  it('updates dayLowEquity and updatedAt on the same day when equity is lower', () => {
    const account = buildAccount({
      dayKey: '2026-11-15',
      equityAtDayStart: 1000,
      dayLowEquity: 950,
      updatedAt: 1_000_000,
    });
    const now = Date.UTC(2026, 10, 15, 12, 0, 0);
    const rolled = rollDay(account, 920, now);
    expect(rolled).not.toBe(account);
    expect(rolled.dayLowEquity).toBe(920);
    expect(rolled.equityAtDayStart).toBe(1000);
    expect(rolled.updatedAt).toBe(now);
    expect(rolled.dayKey).toBe('2026-11-15');
  });

  it('rolls to new day with both day fields equal to equity', () => {
    const account = buildAccount({
      dayKey: '2026-11-15',
      equityAtDayStart: 1000,
      dayLowEquity: 950,
      updatedAt: 1_000_000,
    });
    const nextDayNow = Date.UTC(2026, 10, 16, 1, 0, 0);
    const rolled = rollDay(account, 1050, nextDayNow);
    expect(rolled).not.toBe(account);
    expect(rolled.dayKey).toBe('2026-11-16');
    expect(rolled.equityAtDayStart).toBe(1050);
    expect(rolled.dayLowEquity).toBe(1050);
    expect(rolled.updatedAt).toBe(nextDayNow);
  });

  it('throws RangeError on non-finite equity or now', () => {
    const account = buildAccount();
    const now = Date.UTC(2026, 10, 15, 12, 0, 0);
    expect(() => rollDay(account, NaN, now)).toThrow(RangeError);
    expect(() => rollDay(account, 1000, NaN)).toThrow(RangeError);
  });
});

describe('riskStateOf', () => {
  it('builds RiskState from an ok view and account', () => {
    const account = buildAccount({
      equityAtDayStart: 1000,
      dayLowEquity: 950,
    });

    const view: BookView = {
      ok: true,
      account: {
        walletBalance: 1000,
        unrealisedPnl: 50,
        equity: 1050,
        openNotional: 200,
        marginUsed: 100,
        freeMargin: 950,
        effectiveLeverage: 0.19047619,
      },
      positions: [],
    };

    const state = riskStateOf({
      view,
      account,
      pendingEntries: [
        { symbol: 'ETHUSDT', notional: 100 },
        { symbol: 'SOLUSDT', notional: 99.5 },
      ],
      openSymbols: ['BTCUSDT'],
      paused: false,
      killed: false,
    });

    expect(state.pendingEntryNotional).toBeCloseTo(199.5, 9);
    expect(state.pendingEntries).toBe(2);
    expect(state.openPositions).toBe(1);
    expect(state.busySymbols).toEqual(['BTCUSDT', 'ETHUSDT', 'SOLUSDT']);
    expect(state.equity).toBeCloseTo(1050, 9);
    expect(state.openNotional).toBeCloseTo(200, 9);
    expect(state.equityAtDayStart).toBe(1000);
    expect(state.dayLowEquity).toBe(950);
    expect(state.paused).toBe(false);
    expect(state.killed).toBe(false);
  });

  it('sets equity and openNotional to NaN for non-ok view, blocking entries while allowing reducing exits', () => {
    const account = buildAccount({
      equityAtDayStart: 1000,
      dayLowEquity: 950,
    });

    const view: BookView = {
      ok: false,
      reason: 'no_mark',
      missing: ['BTCUSDT'],
    };

    const state = riskStateOf({
      view,
      account,
      pendingEntries: [],
      openSymbols: ['BTCUSDT'],
      paused: false,
      killed: null as unknown as boolean,
    });

    expect(Number.isNaN(state.equity)).toBe(true);
    expect(Number.isNaN(state.openNotional)).toBe(true);
    expect(state.killed).toBeNull();

    const caps: RiskCaps = {
      maxGrossExposure: 3,
      maxOrderNotional: 1000,
      maxOpenPositions: 3,
      dailyLossStop: 0.05,
    };

    const entryOrder: RiskOrder = {
      role: 'entry',
      symbol: 'SOLUSDT',
      notional: 100,
    };

    // A null kill flag passes through and the risk check reads it as killed.
    const killedDecision = checkOrder(entryOrder, state, caps);
    expect(killedDecision).toMatchObject({ allow: false, reason: 'killed' });

    // With the flag clear, the missing equity is what blocks the entry.
    const entryDecision = checkOrder(entryOrder, { ...state, killed: false }, caps);
    expect(entryDecision).toMatchObject({ allow: false, reason: 'invalid_state' });

    const validExitOrder: RiskOrder = {
      role: 'exit',
      symbol: 'BTCUSDT',
      side: 'sell',
      qty: 1,
      position: {
        symbol: 'BTCUSDT',
        status: 'open',
        side: 'long',
        qty: 1,
        pendingExitQty: 0,
      },
    };

    const exitState = { ...state, killed: false };
    const exitDecision = checkOrder(validExitOrder, exitState, caps);
    expect(exitDecision.allow).toBe(true);
  });
});
