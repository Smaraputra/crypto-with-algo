import { describe, expect, it } from 'vitest';
import { computeSuperTrend } from '@/lib/indicators/supertrend';
import type { OHLCV } from '@/types/market';
import { fastSeries, simulateBook, type CoinInput, type SimConfig } from './fast-state-sim';

const H = 3_600_000;
const FOUR_H = 4 * H;
const DAY = 24 * H;
const T0 = Date.UTC(2024, 5, 1); // span start, a UTC midnight

type Px = [number, number, number, number]; // open, high, low, close

interface World {
  /** Hour offsets from T0 of the 1h bars to override (a bar OPENING at T0 + h hours). Others are flat 100. */
  px?: Record<number, Px>;
  /** Hour offsets of 4h bars whose reading is overridden (default 0 in the span). */
  trend?: Record<number, number>;
  price4?: Record<number, number>;
  /** SuperTrend direction by 4h bar offset (default +1 everywhere). */
  st?: Record<number, 1 | -1>;
  funding?: Array<{ t: number; rate: number }>;
  days?: number;
}

/** One coin: flat 100 bars, history of 700 4h readings before the span in -5..4, readings 0 inside it. */
function world(w: World = {}): { coin: CoinInput; endMs: number } {
  const days = w.days ?? 3;
  const endMs = T0 + days * DAY;
  const bars1h: OHLCV[] = [];
  for (let t = T0 - 60 * H; t <= endMs + 4 * H; t += H) {
    const o = w.px?.[(t - T0) / H];
    const [open, high, low, close] = o ?? [100, 100, 100, 100];
    bars1h.push({ timestamp: t, open, high, low, close, volume: 1 });
  }
  const bars4h: OHLCV[] = [];
  for (let t = T0 - 48 * H; t <= endMs; t += FOUR_H) {
    bars4h.push({ timestamp: t, open: 100, high: 100, low: 100, close: 100, volume: 1 });
  }
  const trend = new Map<number, number>();
  const price4 = new Map<number, number>();
  const supertrend = new Map<number, 1 | -1>();
  for (let i = 700; i >= 1; i--) {
    const t = T0 - i * FOUR_H;
    const v = (i % 10) - 5;
    trend.set(t, v);
    price4.set(t, v);
    supertrend.set(t, 1);
  }
  for (let t = T0; t < endMs; t += FOUR_H) {
    const h = (t - T0) / H;
    trend.set(t, w.trend?.[h] ?? 0);
    price4.set(t, w.price4?.[h] ?? 0);
    supertrend.set(t, w.st?.[h] ?? 1);
  }
  return {
    coin: { symbol: 'BTCUSDT', bars4h, bars1h, readings: { trend, price4, supertrend }, funding: w.funding ?? [] },
    endMs,
  };
}

function cfg(endMs: number, over: Partial<SimConfig> = {}): SimConfig {
  return {
    rule: 'T80D',
    variant: null,
    fast: null,
    takerFeeBps: 5,
    slippageBps: 2,
    spanStartMs: T0,
    spanEndMs: endMs,
    ...over,
  };
}

const SLIP = 0.0002;
const FEE = 0.0005;
const STOP = 0.005; // flat 4h bars: the stop is the floor, 5 round trips of the 0.05% taker fee

describe('base T80D long', () => {
  it('enters at the next 1h open, exits by max hold at the open after 24h, exact pnl', () => {
    // signal bar opens +8h (reading 50), entry at the open of +12h. Readings keep 50 until the bar at +32h,
    // which reads 1.5 (above the 60th percentile, below the 80th): no info exit and no new signal.
    const trend: Record<number, number> = { 8: 50, 12: 50, 16: 50, 20: 50, 24: 50, 28: 50, 32: 1.5 };
    const px: Record<number, Px> = { 36: [101, 101, 101, 101], 23: [100, 101, 100, 101] };
    const { coin, endMs } = world({ trend, px });
    const res = simulateBook([coin], cfg(endMs));
    expect(res.trades).toHaveLength(1);
    const t = res.trades[0];
    const entryPrice = 100 * (1 + SLIP); // 100.02
    const qty = (0.1 * 1000) / entryPrice;
    const exitPrice = 101 * (1 - SLIP); // 100.9798
    const entryFee = FEE * 100;
    const exitFee = FEE * qty * exitPrice;
    expect(t.side).toBe(1);
    expect(t.kind).toBe('base');
    expect(t.signalBarT).toBe(T0 + 8 * H);
    expect(t.entryT).toBe(T0 + 12 * H);
    expect(t.entryPrice).toBeCloseTo(100.02, 10);
    expect(t.qty).toBeCloseTo(qty, 12);
    expect(t.exitT).toBe(T0 + 36 * H);
    expect(t.exitReason).toBe('max_hold');
    expect(t.exitPrice).toBeCloseTo(100.9798, 10);
    expect(t.fees).toBeCloseTo(entryFee + exitFee, 10);
    expect(t.funding).toBe(0);
    expect(t.pnl).toBeCloseTo(qty * (exitPrice - entryPrice) - entryFee - exitFee, 10);
    // BTCUSDT is the coin itself: close of the bar closing at +36h (100) over close closing at +12h (100)
    expect(t.btcReturn).toBeCloseTo(0, 12);
    // daily marking: one position open at the end of day 1, marked at the close of the bar closing at +24h (101)
    expect(res.daily).toHaveLength(3);
    const eq1 = 1000 - entryFee + qty * (101 - entryPrice);
    expect(res.daily[0].equity).toBeCloseTo(eq1, 10);
    expect(res.daily[0].ret).toBeCloseTo(eq1 / 1000 - 1, 12);
  });
});

describe('stop', () => {
  const trend = { 8: 50 };
  it('a touch inside a 1h bar exits at the stop price', () => {
    const px: Record<number, Px> = { 14: [100, 100, 99, 99.8] };
    const { coin, endMs } = world({ trend, px });
    const res = simulateBook([coin], cfg(endMs));
    expect(res.trades).toHaveLength(1);
    const t = res.trades[0];
    const entryPrice = 100 * (1 + SLIP);
    const stop = entryPrice * (1 - STOP);
    expect(t.exitReason).toBe('stop');
    expect(t.exitT).toBe(T0 + 15 * H);
    expect(t.exitPrice).toBeCloseTo(stop * (1 - SLIP), 9);
  });

  it('a bar that opens through the stop exits at its open', () => {
    const px: Record<number, Px> = { 14: [99, 99.5, 98.5, 99] };
    const { coin, endMs } = world({ trend, px });
    const t = simulateBook([coin], cfg(endMs)).trades[0];
    expect(t.exitReason).toBe('stop');
    expect(t.exitPrice).toBeCloseTo(99 * (1 - SLIP), 10);
  });

  it('a short stops on the high of the bar', () => {
    const px: Record<number, Px> = { 13: [100, 100.7, 100, 100.2] };
    const { coin, endMs } = world({ trend: { 8: -50 }, px });
    const t = simulateBook([coin], cfg(endMs)).trades[0];
    const entryPrice = 100 * (1 - SLIP);
    expect(t.side).toBe(-1);
    expect(t.exitReason).toBe('stop');
    expect(t.exitPrice).toBeCloseTo(entryPrice * (1 + STOP) * (1 + SLIP), 9);
  });

  it('is checked before a fast exit on the same bar', () => {
    // bar +14 touches the stop (low 99) and closes at 99.9, so F1 at +15h is -1 as well
    const px: Record<number, Px> = { 14: [100, 100, 99, 99.9] };
    const { coin, endMs } = world({ trend, px });
    const res = simulateBook([coin], cfg(endMs, { variant: 'V2', fast: 'F1' }));
    expect(res.trades).toHaveLength(1);
    const t = res.trades[0];
    expect(t.exitReason).toBe('stop');
    expect(t.exitPrice).toBeCloseTo(100.02 * (1 - STOP) * (1 - SLIP), 9);
  });
});

describe('V1 veto', () => {
  it('skips an entry when F1 disagrees at the signal close and enters when it agrees', () => {
    const base = { trend: { 8: 50 } };
    const down = world({ ...base, px: { 11: [100, 101, 99, 99] } });
    const up = world({ ...base, px: { 11: [100, 101, 99, 101] } });
    // the base rule enters in both
    expect(simulateBook([down.coin], cfg(down.endMs)).trades).toHaveLength(1);
    expect(simulateBook([up.coin], cfg(up.endMs)).trades).toHaveLength(1);
    const c = (e: number) => cfg(e, { variant: 'V1', fast: 'F1' });
    expect(simulateBook([down.coin], c(down.endMs)).trades).toHaveLength(0);
    const kept = simulateBook([up.coin], c(up.endMs)).trades;
    expect(kept).toHaveLength(1);
    expect(kept[0].entryT).toBe(T0 + 12 * H);
    expect(kept[0].exitReason).toBe('info'); // the next reading is 0: crossed zero
  });
});

describe('V2 early exit', () => {
  it('exits at the first 1h close where F disagrees, filled at the next open', () => {
    // long entered at +12h; F1 is 0 at +13h and +14h (close 100), -1 at +15h (bar +14 closes 99.9)
    const px: Record<number, Px> = { 14: [100, 100, 99.9, 99.9], 15: [99.95, 100, 99.9, 99.95] };
    const { coin, endMs } = world({ trend: { 8: 50 }, px });
    const res = simulateBook([coin], cfg(endMs, { variant: 'V2', fast: 'F1' }));
    expect(res.trades).toHaveLength(1);
    const t = res.trades[0];
    expect(t.exitReason).toBe('fast');
    expect(t.exitT).toBe(T0 + 15 * H);
    expect(t.exitPrice).toBeCloseTo(99.95 * (1 - SLIP), 10);
  });
});

describe('V4 rebound', () => {
  // slow long signal at the bar +8h. The base long enters at +12h and is stopped on the bar +12 (low 99).
  // Bar +13 closes 99.5: F1(+14h) = -1 against close 100 a day earlier, F1(+13h) = 0. Rebound short at +14h.
  const common: Record<number, Px> = {
    12: [100, 100, 99, 100],
    13: [100, 100, 99.5, 99.5],
  };

  it('fires once when F turns, not on later bars where F stays turned', () => {
    const px: Record<number, Px> = {
      ...common,
      14: [99.5, 100.2, 99.4, 99.4], // high through the short's stop 99.4801 * 1.005 = 99.9775
      15: [99.4, 99.4, 99.3, 99.3],
    };
    const { coin, endMs } = world({ trend: { 8: 50 }, px });
    const res = simulateBook([coin], cfg(endMs, { variant: 'V4', fast: 'F1' }));
    expect(res.trades.map((t) => [t.kind, t.side, t.exitReason])).toEqual([
      ['base', 1, 'stop'],
      ['rebound', -1, 'stop'],
    ]);
    const rb = res.trades[1];
    const entry = 99.5 * (1 - SLIP);
    expect(rb.signalBarT).toBeNull();
    expect(rb.entryT).toBe(T0 + 14 * H);
    expect(rb.entryPrice).toBeCloseTo(entry, 10);
    expect(rb.exitPrice).toBeCloseTo(entry * (1 + STOP) * (1 + SLIP), 9);
    // F stays at -1 at +15h and later: no second rebound
    expect(res.trades).toHaveLength(2);
  });

  it('exits the rebound at the first 1h close where F turns back', () => {
    const px: Record<number, Px> = {
      ...common,
      14: [99.5, 99.6, 99.4, 99.4],
      15: [99.4, 99.9, 99.3, 99.3],
      16: [99.35, 99.4, 99.3, 99.35],
      // the close of the bar opening at -9h is the reference of F1 at +16h: 99, so F1(+16h) = +1
      [-9]: [99, 99, 99, 99],
    };
    const { coin, endMs } = world({ trend: { 8: 50 }, px });
    const res = simulateBook([coin], cfg(endMs, { variant: 'V4', fast: 'F1' }));
    expect(res.trades).toHaveLength(2);
    const rb = res.trades[1];
    expect(rb.kind).toBe('rebound');
    expect(rb.exitReason).toBe('fast');
    expect(rb.exitT).toBe(T0 + 16 * H);
    expect(rb.exitPrice).toBeCloseTo(99.35 * (1 + SLIP), 10);
  });
});

describe('STFD', () => {
  it('enters on a direction flip with the trend on the right side and exits when the direction turns back', () => {
    const { coin, endMs } = world({ trend: { 8: -5, 16: 0 }, st: { 8: -1, 12: -1, 16: 1 } });
    const res = simulateBook([coin], cfg(endMs, { rule: 'STFD' }));
    expect(res.trades).toHaveLength(1);
    const t = res.trades[0];
    const entryPrice = 100 * (1 - SLIP);
    const qty = 100 / entryPrice;
    const exitPrice = 100 * (1 + SLIP);
    const fees = FEE * 100 + FEE * qty * exitPrice;
    expect(t.side).toBe(-1);
    expect(t.signalBarT).toBe(T0 + 8 * H);
    expect(t.entryT).toBe(T0 + 12 * H);
    // the closed bar +16h has direction up: exit at the close of +20h, filled at the open of +20h
    expect(t.exitReason).toBe('direction');
    expect(t.exitT).toBe(T0 + 20 * H);
    expect(t.pnl).toBeCloseTo(-qty * (exitPrice - entryPrice) - fees, 10);
  });

  it('does not enter on a flip against the trend reading', () => {
    const { coin, endMs } = world({ trend: { 8: 5 }, st: { 8: -1, 12: -1, 16: 1 } });
    expect(simulateBook([coin], cfg(endMs, { rule: 'STFD' })).trades).toHaveLength(0);
  });
});

describe('funding', () => {
  const trendLong = { 8: 50, 12: 50, 16: 50, 20: 50, 24: 50, 28: 50, 32: 1.5 };
  const trendShort = { 8: -50, 12: -50, 16: -50, 20: -50, 24: -50, 28: -50, 32: -2.3 };
  // settlements: at the entry (not paid), +16h, at the exit +36h (paid), after the exit (not paid)
  const funding = [
    { t: T0 + 12 * H, rate: 0.01 },
    { t: T0 + 16 * H, rate: 0.001 },
    { t: T0 + 36 * H, rate: 0.0005 },
    { t: T0 + 40 * H, rate: 0.02 },
  ];

  it('a long pays a positive rate on the entry notional', () => {
    const { coin, endMs } = world({ trend: trendLong, funding });
    const res = simulateBook([coin], cfg(endMs));
    expect(res.trades).toHaveLength(1);
    const t = res.trades[0];
    expect(t.funding).toBeCloseTo(-(0.001 + 0.0005) * 100, 10);
    const entryPrice = 100 * (1 + SLIP);
    const exitPrice = 100 * (1 - SLIP);
    const qty = 100 / entryPrice;
    expect(t.pnl).toBeCloseTo(
      qty * (exitPrice - entryPrice) - FEE * 100 - FEE * qty * exitPrice - 0.15,
      10
    );
  });

  it('a short receives a positive rate', () => {
    const { coin, endMs } = world({ trend: trendShort, funding });
    const res = simulateBook([coin], cfg(endMs));
    expect(res.trades).toHaveLength(1);
    expect(res.trades[0].side).toBe(-1);
    expect(res.trades[0].funding).toBeCloseTo(0.15, 10);
  });
});

describe('settlement at the exit close (interpretation 2)', () => {
  const trendLong = { 8: 50, 12: 50, 16: 50, 20: 50, 24: 50, 28: 50, 32: 1.5 };

  it('a stop touched on a bar closing exactly at a settlement does not pay it, an earlier one is paid', () => {
    // entry +12h, the bar opening +14h touches the stop and closes at +15h
    const px: Record<number, Px> = { 14: [100, 100, 99, 99.8] };
    const funding = [
      { t: T0 + 14 * H, rate: 0.001 }, // inside the holding, before the bar's close: paid
      { t: T0 + 15 * H, rate: 0.01 }, // exactly the stop bar's close: not paid
    ];
    const { coin, endMs } = world({ trend: { 8: 50 }, px, funding });
    const res = simulateBook([coin], cfg(endMs));
    expect(res.trades).toHaveLength(1);
    const t = res.trades[0];
    expect(t.exitReason).toBe('stop');
    expect(t.exitT).toBe(T0 + 15 * H);
    const notional = 0.1 * 1000;
    expect(t.funding).toBeCloseTo(-0.001 * notional, 12);
  });

  it('a max-hold exit at a settlement time pays that settlement', () => {
    const funding = [{ t: T0 + 36 * H, rate: 0.01 }];
    const { coin, endMs } = world({ trend: trendLong, funding });
    const res = simulateBook([coin], cfg(endMs));
    expect(res.trades).toHaveLength(1);
    const t = res.trades[0];
    expect(t.exitReason).toBe('max_hold');
    expect(t.exitT).toBe(T0 + 36 * H);
    expect(t.funding).toBeCloseTo(-0.01 * 0.1 * 1000, 12);
  });
});

describe('compounded sizing', () => {
  it('sizes the next entry on the marked equity after a winning trade, not on 1,000', () => {
    // trade 1 as in the first test: entry +12h, max hold exit at the open of +36h at 101
    // trade 2: signal bar +40h (reading 50), entry at the open of +44h at 100
    const trend: Record<number, number> = { 8: 50, 12: 50, 16: 50, 20: 50, 24: 50, 28: 50, 32: 1.5, 40: 50 };
    const px: Record<number, Px> = { 36: [101, 101, 101, 101], 23: [100, 101, 100, 101] };
    const { coin, endMs } = world({ trend, px, days: 4 });
    const res = simulateBook([coin], cfg(endMs));
    const [t1, t2] = res.trades;
    expect(t1.pnl).toBeGreaterThan(0.5);
    expect(t2.entryT).toBe(T0 + 44 * H);
    const entryPrice = 100 * (1 + SLIP);
    expect(t2.qty).toBeCloseTo((0.1 * (1000 + t1.pnl)) / entryPrice, 12);
    expect(t2.qty).toBeGreaterThan((0.1 * 1000) / entryPrice);
  });
});

describe('btcReturn sign', () => {
  // BTC closes at 100 before the entry and rises to 100.4 by the exit, inside the stop distance
  const px: Record<number, Px> = { 35: [100, 100.4, 100, 100.4] };
  const trendShort = { 8: -50, 12: -50, 16: -50, 20: -50, 24: -50, 28: -50, 32: -2.3 };
  const trendLong = { 8: 50, 12: 50, 16: 50, 20: 50, 24: 50, 28: 50, 32: 1.5 };

  it('is negative for a short while BTC rises', () => {
    const { coin, endMs } = world({ trend: trendShort, px });
    const t = simulateBook([coin], cfg(endMs)).trades[0];
    expect(t.side).toBe(-1);
    expect(t.exitReason).toBe('max_hold');
    expect(t.btcReturn).toBeCloseTo(-0.004, 12);
  });

  it('is positive for a long while BTC rises', () => {
    const { coin, endMs } = world({ trend: trendLong, px });
    const t = simulateBook([coin], cfg(endMs)).trades[0];
    expect(t.side).toBe(1);
    expect(t.btcReturn).toBeCloseTo(0.004, 12);
  });
});

describe('daily marking', () => {
  it('covers every day of the span, flat days with ret 0', () => {
    const { coin, endMs } = world({ days: 4 });
    const res = simulateBook([coin], cfg(endMs));
    expect(res.trades).toHaveLength(0);
    expect(res.daily.map((d) => d.dayMs)).toEqual([T0, T0 + DAY, T0 + 2 * DAY, T0 + 3 * DAY]);
    for (const d of res.daily) {
      expect(d.ret).toBe(0);
      expect(d.equity).toBe(1000);
    }
  });

  it('closes a position still open at the span end at the last close with reason span_end', () => {
    // long entered at +12h of the last day (day 1 of a 1-day span ends at +24h)
    const { coin, endMs } = world({ days: 1, trend: { 8: 50, 12: 50, 16: 50, 20: 50 }, px: { 23: [100, 102, 100, 102] } });
    const res = simulateBook([coin], cfg(endMs));
    expect(res.trades).toHaveLength(1);
    const t = res.trades[0];
    expect(t.exitReason).toBe('span_end');
    expect(t.exitT).toBe(endMs);
    expect(t.exitPrice).toBeCloseTo(102 * (1 - SLIP), 10);
    expect(res.daily).toHaveLength(1);
    expect(res.daily[0].equity).toBeCloseTo(1000 + t.pnl, 10);
  });
});

describe('fastSeries', () => {
  it('F1 is the sign of the 24h change, 0 without a bar 24h earlier', () => {
    const bars: OHLCV[] = [];
    for (let i = 0; i < 30; i++) {
      const close = i < 24 ? 100 : i === 24 ? 101 : i === 25 ? 100 : 99;
      bars.push({ timestamp: T0 + i * H, open: close, high: close, low: close, close, volume: 1 });
    }
    const f = fastSeries(bars, 'F1');
    expect(f.get(T0 + 1 * H)).toBe(0); // keyed by close time
    expect(f.get(T0 + 24 * H)).toBe(0); // bar 23: no bar 24h earlier
    expect(f.get(T0 + 25 * H)).toBe(1); // bar 24: 101 vs bar 0 at 100
    expect(f.get(T0 + 26 * H)).toBe(0); // bar 25: 100 vs 100
    expect(f.get(T0 + 27 * H)).toBe(-1); // bar 26: 99 vs 100
  });

  it('F2 follows the SuperTrend direction of the bar that closes at tau', () => {
    const bars: OHLCV[] = [];
    for (let i = 0; i < 60; i++) {
      const close = i < 40 ? 100 + i * 0.1 : 100 - (i - 39) * 3;
      bars.push({ timestamp: T0 + i * H, open: close, high: close + 0.2, low: close - 0.2, close, volume: 1 });
    }
    const { values } = computeSuperTrend(bars, 10, 3);
    const offset = bars.length - values.length;
    expect(offset).toBe(10);
    const flip = values.findIndex((v) => v.direction === 'down');
    expect(flip).toBeGreaterThan(0);
    const flipBar = flip + offset; // index in the bar series of the first 'down'
    const f = fastSeries(bars, 'F2');
    expect(values[flip - 1].direction).toBe('up');
    // the value of the bar that closes at tau sits at key bar.open + 1h
    expect(f.get(T0 + (flipBar - 1) * H + H)).toBe(1);
    expect(f.get(T0 + flipBar * H + H)).toBe(-1);
    expect(f.get(T0 + 59 * H + H)).toBe(-1);
    // the crash starts at bar 40, the first bar below the lower band comes shortly after it
    expect(flipBar).toBeGreaterThanOrEqual(40);
    expect(flipBar).toBeLessThanOrEqual(43);
    // before the series' first value (index < 10) the reading is 0
    expect(f.get(T0 + 3 * H + H)).toBe(0);
  });
});
