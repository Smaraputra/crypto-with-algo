// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { BinanceHttpError } from '@/lib/binance-futures';
import type { OHLCV } from '@/types/market';
import { computeStopUnit } from './stop-unit';
import { perpStopUnits, STOP_UNIT_FETCH_LIMIT, type StopUnitDeps } from './stop-units';

const BAR = 14_400_000;
const barT = BAR * 5000;
/** The bar that opened at barT closes at barT + BAR. */
const now = barT + BAR + 60_000;

/** n closed bars ending at barT, each with a true range of `range` of the previous close (100), then the forming bar. */
function bars(n: number, range: number, withForming = true): OHLCV[] {
  const out: OHLCV[] = [];
  for (let i = n - 1; i >= 0; i--) {
    out.push({ timestamp: barT - i * BAR, open: 100, high: 100 + 100 * range, low: 100, close: 100, volume: 1 });
  }
  if (withForming) out.push({ timestamp: barT + BAR, open: 100, high: 150, low: 50, close: 100, volume: 1 });
  return out;
}

function deps(answers: Record<string, OHLCV[] | Error>) {
  const calls: Array<{ symbol: string; interval: string; limit: number }> = [];
  const sleeps: number[] = [];
  const d: StopUnitDeps = {
    fetchOhlcv: async (symbol, interval, limit) => {
      calls.push({ symbol, interval, limit });
      const a = answers[symbol];
      if (a instanceof Error) throw a;
      return a ?? [];
    },
    sleep: async (ms) => {
      sleeps.push(ms);
    },
  };
  return { d, calls, sleeps };
}

describe('perpStopUnits', () => {
  it('asks 1,002 perp bars per coin in order, drops the forming bar, and gives each coin the unit of its closed bars', async () => {
    const { d, calls, sleeps } = deps({ BTCUSDT: bars(1001, 0.01), ETHUSDT: bars(1001, 0.02) });
    const res = await perpStopUnits({ symbols: ['BTCUSDT', 'ETHUSDT'], barT, now, interval: '4h', paceMs: 250 }, d);
    expect(STOP_UNIT_FETCH_LIMIT).toBe(1002);
    expect(calls).toEqual([
      { symbol: 'BTCUSDT', interval: '4h', limit: 1002 },
      { symbol: 'ETHUSDT', interval: '4h', limit: 1002 },
    ]);
    expect(sleeps).toEqual([250]);
    // The forming bar's range (0.5) would change nothing in a median of 1,000, so compare with the closed bars directly.
    expect(res.units.get('BTCUSDT')).toEqual(computeStopUnit(bars(1001, 0.01, false), barT));
    expect(res.units.get('BTCUSDT')).toMatchObject({ pct: 0.02, ranges: 1000, flooredOrCapped: false });
    expect(res.units.get('ETHUSDT')).toMatchObject({ pct: 0.04 });
    expect(res.missing).toEqual([]);
  });

  it('a forming bar is never the signal bar: before barT has closed the coin gets no unit', async () => {
    const early = barT + BAR - 1; // the bar at barT has not closed yet
    const { d } = deps({ BTCUSDT: bars(1001, 0.01) });
    const res = await perpStopUnits({ symbols: ['BTCUSDT'], barT, now: early, interval: '4h' }, d);
    expect(res.units.get('BTCUSDT')).toBeNull();
    expect(res.missing).toEqual([{ symbol: 'BTCUSDT', reason: 'no_unit', detail: `no stop unit for the bar at ${barT}` }]);
  });

  it('a failed request leaves that coin without a unit and the next coin is still asked', async () => {
    const { d, calls } = deps({ BTCUSDT: new Error('socket hang up'), ETHUSDT: bars(1001, 0.02) });
    const res = await perpStopUnits({ symbols: ['BTCUSDT', 'ETHUSDT'], barT, now, interval: '4h' }, d);
    expect(calls.map((c) => c.symbol)).toEqual(['BTCUSDT', 'ETHUSDT']);
    expect(res.units.get('BTCUSDT')).toBeNull();
    expect(res.units.get('ETHUSDT')).toMatchObject({ pct: 0.04 });
    expect(res.missing).toEqual([{ symbol: 'BTCUSDT', reason: 'fetch_error', detail: 'socket hang up' }]);
  });

  it('a rate limit or ban answer ends the requests of the pass', async () => {
    for (const status of [429, 418]) {
      const { d, calls } = deps({ BTCUSDT: bars(1001, 0.01), ETHUSDT: new BinanceHttpError('/fapi/v1/klines', status), SOLUSDT: bars(1001, 0.02) });
      const res = await perpStopUnits({ symbols: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'], barT, now, interval: '4h' }, d);
      expect(calls.map((c) => c.symbol)).toEqual(['BTCUSDT', 'ETHUSDT']);
      expect(res.units.get('BTCUSDT')).toMatchObject({ pct: 0.02 });
      expect(res.units.get('ETHUSDT')).toBeNull();
      expect(res.units.get('SOLUSDT')).toBeNull();
      expect(res.missing.map((m) => [m.symbol, m.reason])).toEqual([
        ['ETHUSDT', 'rate_limited'],
        ['SOLUSDT', 'rate_limited'],
      ]);
    }
    // Another HTTP error is a fetch error and the pass goes on.
    const { d, calls } = deps({ BTCUSDT: new BinanceHttpError('/fapi/v1/klines', 500), ETHUSDT: bars(1001, 0.02) });
    const res = await perpStopUnits({ symbols: ['BTCUSDT', 'ETHUSDT'], barT, now, interval: '4h' }, d);
    expect(calls).toHaveLength(2);
    expect(res.missing.map((m) => m.reason)).toEqual(['fetch_error']);
  });
});
