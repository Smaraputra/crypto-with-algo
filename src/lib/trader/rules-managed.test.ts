// @vitest-environment node

import { describe, expect, it } from 'vitest';
import type { MarkQuote } from './engine-account';
import {
  infoExits,
  percentileLabel,
  stopExits,
  targetExits,
  type InfoExitParams,
  type InfoReading,
  type InfoWatch,
  type StopWatch,
  type TargetWatch,
} from './rules-managed';

// Type 7 quantile calculation worked out by hand for 20 sorted values: -10 to 9.
// Sorted array: [-10, -9, -8, -7, -6, -5, -4, -3, -2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9].
// n = 20, idx = q * (n - 1) = q * 19.
// For 60th percentile (q = 0.6):
// idx = 0.6 * 19 = 11.4. lo = 11, hi = 12, frac = 0.4.
// array[11] = 1, array[12] = 2.
// 60th = 1 * (1 - 0.4) + 2 * 0.4 = 0.6 + 0.8 = 1.4 (or -10 + 11.4 = 1.4).
// For 40th percentile (q = 0.4):
// idx = 0.4 * 19 = 7.6. lo = 7, hi = 8, frac = 0.6.
// array[7] = -3, array[8] = -2.
// 40th = -3 * (1 - 0.6) + -2 * 0.6 = -1.2 - 1.2 = -2.4 (or -10 + 7.6 = -2.4).

describe('trader rules: managed rules (protective stop and information exit)', () => {
  const barMs = 14_400_000;
  const barT = 14_400_000 * 1000;

  const defaultParams: InfoExitParams = {
    lookbackBars: 20,
    minReadings: 10,
    upperQ: 0.8,
    lowerQ: 0.2,
    exitShift: 0.2,
  };

  function buildHistory(
    values: readonly number[],
    startOffsetBars = 20
  ): Array<{ barT: number; value: number }> {
    return values.map((val, idx) => ({
      barT: barT - (startOffsetBars - idx) * barMs,
      value: val,
    }));
  }

  const baseValues = Array.from({ length: 20 }, (_, i) => i - 10);
  const baseHistory = buildHistory(baseValues);

  it("1. percentileLabel: 0.6 '60th', 0.4 '40th', 0.7 '70th', 0.3 '30th', 0.71 '71st', 0.22 '22nd', 0.13 '13th', 0.11 '11th', 0.03 '3rd', 0.01 '1st'.", () => {
    expect(percentileLabel(0.6)).toBe('60th');
    expect(percentileLabel(0.4)).toBe('40th');
    expect(percentileLabel(0.7)).toBe('70th');
    expect(percentileLabel(0.3)).toBe('30th');
    expect(percentileLabel(0.71)).toBe('71st');
    expect(percentileLabel(0.22)).toBe('22nd');
    expect(percentileLabel(0.13)).toBe('13th');
    expect(percentileLabel(0.11)).toBe('11th');
    expect(percentileLabel(0.03)).toBe('3rd');
    expect(percentileLabel(0.01)).toBe('1st');
  });

  it('2. stopExits long: stop 98, bid 98.0 ask 98.1 fires with touch 98.0. Bid 98.1 does not.', () => {
    const now = 1_000_000;
    const maxMarkAgeMs = 5_000;
    const open: StopWatch[] = [
      {
        positionId: 'pos-long',
        symbol: 'BTCUSDT',
        side: 'long',
        stopPrice: 98,
        exitPending: false,
      },
    ];

    const hit = stopExits({
      open,
      quote: () => ({ bid: 98.0, ask: 98.1, t: now }),
      now,
      maxMarkAgeMs,
    });
    expect(hit).toEqual([
      {
        positionId: 'pos-long',
        symbol: 'BTCUSDT',
        side: 'long',
        stopPrice: 98,
        touch: 98.0,
        quoteT: now,
      },
    ]);

    const miss = stopExits({
      open,
      quote: () => ({ bid: 98.1, ask: 98.2, t: now }),
      now,
      maxMarkAgeMs,
    });
    expect(miss).toEqual([]);
  });

  it('3. stopExits short: stop 102, ask 102.0 fires with touch 102.0. Ask 101.9 does not.', () => {
    const now = 1_000_000;
    const maxMarkAgeMs = 5_000;
    const open: StopWatch[] = [
      {
        positionId: 'pos-short',
        symbol: 'ETHUSDT',
        side: 'short',
        stopPrice: 102,
        exitPending: false,
      },
    ];

    const hit = stopExits({
      open,
      quote: () => ({ bid: 101.9, ask: 102.0, t: now }),
      now,
      maxMarkAgeMs,
    });
    expect(hit).toEqual([
      {
        positionId: 'pos-short',
        symbol: 'ETHUSDT',
        side: 'short',
        stopPrice: 102,
        touch: 102.0,
        quoteT: now,
      },
    ]);

    const miss = stopExits({
      open,
      quote: () => ({ bid: 101.8, ask: 101.9, t: now }),
      now,
      maxMarkAgeMs,
    });
    expect(miss).toEqual([]);
  });

  it('4. stopExits skips: stopPrice null, exitPending true, quote null, quote 5001 ms old with maxMarkAgeMs 5000, a quote stamped 1 ms after now. A quote exactly 5000 ms old still fires. The output keeps the input order for two hits.', () => {
    const now = 1_000_000;
    const maxMarkAgeMs = 5_000;

    // stopPrice null
    expect(
      stopExits({
        open: [
          {
            positionId: 'p-nostop',
            symbol: 'BTCUSDT',
            side: 'long',
            stopPrice: null,
            exitPending: false,
          },
        ],
        quote: () => ({ bid: 90, ask: 91, t: now }),
        now,
        maxMarkAgeMs,
      })
    ).toEqual([]);

    // exitPending true
    expect(
      stopExits({
        open: [
          {
            positionId: 'p-pending',
            symbol: 'BTCUSDT',
            side: 'long',
            stopPrice: 98,
            exitPending: true,
          },
        ],
        quote: () => ({ bid: 97, ask: 98, t: now }),
        now,
        maxMarkAgeMs,
      })
    ).toEqual([]);

    // quote null
    expect(
      stopExits({
        open: [
          {
            positionId: 'p-noquote',
            symbol: 'BTCUSDT',
            side: 'long',
            stopPrice: 98,
            exitPending: false,
          },
        ],
        quote: () => null,
        now,
        maxMarkAgeMs,
      })
    ).toEqual([]);

    // quote 5001 ms old
    expect(
      stopExits({
        open: [
          {
            positionId: 'p-old',
            symbol: 'BTCUSDT',
            side: 'long',
            stopPrice: 98,
            exitPending: false,
          },
        ],
        quote: () => ({ bid: 97, ask: 98, t: now - 5001 }),
        now,
        maxMarkAgeMs,
      })
    ).toEqual([]);

    // quote stamped 1 ms after now
    expect(
      stopExits({
        open: [
          {
            positionId: 'p-future',
            symbol: 'BTCUSDT',
            side: 'long',
            stopPrice: 98,
            exitPending: false,
          },
        ],
        quote: () => ({ bid: 97, ask: 98, t: now + 1 }),
        now,
        maxMarkAgeMs,
      })
    ).toEqual([]);

    // quote exactly 5000 ms old still fires
    expect(
      stopExits({
        open: [
          {
            positionId: 'p-exact',
            symbol: 'BTCUSDT',
            side: 'long',
            stopPrice: 98,
            exitPending: false,
          },
        ],
        quote: () => ({ bid: 97, ask: 98, t: now - 5000 }),
        now,
        maxMarkAgeMs,
      })
    ).toEqual([
      {
        positionId: 'p-exact',
        symbol: 'BTCUSDT',
        side: 'long',
        stopPrice: 98,
        touch: 97,
        quoteT: now - 5000,
      },
    ]);

    // The output keeps the input order for two hits
    const quotesMap: Record<string, MarkQuote> = {
      BTCUSDT: { bid: 97, ask: 98, t: now },
      ETHUSDT: { bid: 104, ask: 105, t: now },
    };
    const hits = stopExits({
      open: [
        {
          positionId: 'first-hit',
          symbol: 'BTCUSDT',
          side: 'long',
          stopPrice: 98,
          exitPending: false,
        },
        {
          positionId: 'second-hit',
          symbol: 'ETHUSDT',
          side: 'short',
          stopPrice: 103,
          exitPending: false,
        },
      ],
      quote: (sym) => quotesMap[sym] ?? null,
      now,
      maxMarkAgeMs,
    });
    expect(hits).toEqual([
      {
        positionId: 'first-hit',
        symbol: 'BTCUSDT',
        side: 'long',
        stopPrice: 98,
        touch: 97,
        quoteT: now,
      },
      {
        positionId: 'second-hit',
        symbol: 'ETHUSDT',
        side: 'short',
        stopPrice: 103,
        touch: 105,
        quoteT: now,
      },
    ]);
  });

  it("5. infoExits long holds at reading 1.5 (above 1.4) with why: 'inside', exitUpper 1.4, exitLower -2.4, used 20, and closes at reading 1.3 with why: 'fell_back' and reason reading fell back: 1.30 < 60th pct 1.40.", () => {
    const open: InfoWatch[] = [
      {
        positionId: 'pos-long',
        symbol: 'BTCUSDT',
        side: 'long',
        exitPending: false,
      },
    ];

    // Hold at 1.5
    const holdRes = infoExits({
      params: defaultParams,
      barT,
      barMs,
      readings: [
        {
          symbol: 'BTCUSDT',
          reading: 1.5,
          history: baseHistory,
          windowReadFailed: false,
        },
      ],
      open,
    });
    expect(holdRes.exits).toEqual([]);
    expect(holdRes.detail).toEqual([
      {
        positionId: 'pos-long',
        symbol: 'BTCUSDT',
        side: 'long',
        reading: 1.5,
        exitUpper: expect.closeTo(1.4, 9),
        exitLower: expect.closeTo(-2.4, 9),
        used: 20,
        decision: 'hold',
        why: 'inside',
      },
    ]);

    // Close at 1.3
    const closeRes = infoExits({
      params: defaultParams,
      barT,
      barMs,
      readings: [
        {
          symbol: 'BTCUSDT',
          reading: 1.3,
          history: baseHistory,
          windowReadFailed: false,
        },
      ],
      open,
    });
    expect(closeRes.exits).toEqual([
      {
        positionId: 'pos-long',
        symbol: 'BTCUSDT',
        side: 'long',
        reason: 'reading fell back: 1.30 < 60th pct 1.40',
      },
    ]);
    expect(closeRes.detail).toEqual([
      {
        positionId: 'pos-long',
        symbol: 'BTCUSDT',
        side: 'long',
        reading: 1.3,
        exitUpper: expect.closeTo(1.4, 9),
        exitLower: expect.closeTo(-2.4, 9),
        used: 20,
        decision: 'close',
        why: 'fell_back',
      },
    ]);
  });

  it('6. infoExits long: with history shifted so that the 60th percentile is below 0 (values -30..-11, 60th is -18.6), reading -5 closes crossed_zero with reason reading crossed zero: -5.00 (it is not below -18.6), reading 0 closes crossed_zero.', () => {
    // Values -30..-11.
    // 60th percentile type 7 on 20 values: idx = 0.6 * 19 = 11.4.
    // array[11] = -19, array[12] = -18.
    // -19 * 0.6 + -18 * 0.4 = -11.4 - 7.2 = -18.6.
    const shiftedValues = Array.from({ length: 20 }, (_, i) => i - 30);
    const shiftedHistory = buildHistory(shiftedValues);

    const open: InfoWatch[] = [
      {
        positionId: 'pos-long',
        symbol: 'BTCUSDT',
        side: 'long',
        exitPending: false,
      },
    ];

    // Reading -5 closes crossed_zero
    const resNeg5 = infoExits({
      params: defaultParams,
      barT,
      barMs,
      readings: [
        {
          symbol: 'BTCUSDT',
          reading: -5,
          history: shiftedHistory,
          windowReadFailed: false,
        },
      ],
      open,
    });
    expect(resNeg5.exits).toEqual([
      {
        positionId: 'pos-long',
        symbol: 'BTCUSDT',
        side: 'long',
        reason: 'reading crossed zero: -5.00',
      },
    ]);
    expect(resNeg5.detail).toEqual([
      {
        positionId: 'pos-long',
        symbol: 'BTCUSDT',
        side: 'long',
        reading: -5,
        exitUpper: expect.closeTo(-18.6, 9),
        exitLower: expect.closeTo(-22.4, 9),
        used: 20,
        decision: 'close',
        why: 'crossed_zero',
      },
    ]);

    // Reading 0 closes crossed_zero
    const resZero = infoExits({
      params: defaultParams,
      barT,
      barMs,
      readings: [
        {
          symbol: 'BTCUSDT',
          reading: 0,
          history: shiftedHistory,
          windowReadFailed: false,
        },
      ],
      open,
    });
    expect(resZero.exits).toEqual([
      {
        positionId: 'pos-long',
        symbol: 'BTCUSDT',
        side: 'long',
        reason: 'reading crossed zero: 0.00',
      },
    ]);
    expect(resZero.detail).toEqual([
      {
        positionId: 'pos-long',
        symbol: 'BTCUSDT',
        side: 'long',
        reading: 0,
        exitUpper: expect.closeTo(-18.6, 9),
        exitLower: expect.closeTo(-22.4, 9),
        used: 20,
        decision: 'close',
        why: 'crossed_zero',
      },
    ]);
  });

  it('7. infoExits short holds at reading -2.5 (inside) and closes at -2.3 with reason reading fell back: -2.30 > 40th pct -2.40. With history 11..30 (40th is 18.6), reading 5 closes crossed_zero.', () => {
    const open: InfoWatch[] = [
      {
        positionId: 'pos-short',
        symbol: 'BTCUSDT',
        side: 'short',
        exitPending: false,
      },
    ];

    // Hold at -2.5
    const holdRes = infoExits({
      params: defaultParams,
      barT,
      barMs,
      readings: [
        {
          symbol: 'BTCUSDT',
          reading: -2.5,
          history: baseHistory,
          windowReadFailed: false,
        },
      ],
      open,
    });
    expect(holdRes.exits).toEqual([]);
    expect(holdRes.detail).toEqual([
      {
        positionId: 'pos-short',
        symbol: 'BTCUSDT',
        side: 'short',
        reading: -2.5,
        exitUpper: expect.closeTo(1.4, 9),
        exitLower: expect.closeTo(-2.4, 9),
        used: 20,
        decision: 'hold',
        why: 'inside',
      },
    ]);

    // Close at -2.3
    const closeRes = infoExits({
      params: defaultParams,
      barT,
      barMs,
      readings: [
        {
          symbol: 'BTCUSDT',
          reading: -2.3,
          history: baseHistory,
          windowReadFailed: false,
        },
      ],
      open,
    });
    expect(closeRes.exits).toEqual([
      {
        positionId: 'pos-short',
        symbol: 'BTCUSDT',
        side: 'short',
        reason: 'reading fell back: -2.30 > 40th pct -2.40',
      },
    ]);
    expect(closeRes.detail).toEqual([
      {
        positionId: 'pos-short',
        symbol: 'BTCUSDT',
        side: 'short',
        reading: -2.3,
        exitUpper: expect.closeTo(1.4, 9),
        exitLower: expect.closeTo(-2.4, 9),
        used: 20,
        decision: 'close',
        why: 'fell_back',
      },
    ]);

    // With history 11..30 (40th is 18.6), reading 5 closes crossed_zero
    // 40th percentile type 7 on 20 values 11..30: idx = 0.4 * 19 = 7.6.
    // array[7] = 18, array[8] = 19.
    // 18 * 0.4 + 19 * 0.6 = 7.2 + 11.4 = 18.6.
    const posHistory = buildHistory(
      Array.from({ length: 20 }, (_, i) => i + 11)
    );
    const zeroRes = infoExits({
      params: defaultParams,
      barT,
      barMs,
      readings: [
        {
          symbol: 'BTCUSDT',
          reading: 5,
          history: posHistory,
          windowReadFailed: false,
        },
      ],
      open,
    });
    expect(zeroRes.exits).toEqual([
      {
        positionId: 'pos-short',
        symbol: 'BTCUSDT',
        side: 'short',
        reason: 'reading crossed zero: 5.00',
      },
    ]);
    expect(zeroRes.detail).toEqual([
      {
        positionId: 'pos-short',
        symbol: 'BTCUSDT',
        side: 'short',
        reading: 5,
        exitUpper: expect.closeTo(22.4, 9),
        exitLower: expect.closeTo(18.6, 9),
        used: 20,
        decision: 'close',
        why: 'crossed_zero',
      },
    ]);
  });

  it('8. infoExits holds without a decision: no_reading (no row for the symbol, and a row with reading null), window_failed, short_history (9 readings in the window), exit_pending (no window ranked: exitUpper null and used 0).', () => {
    // 1. no_reading (no row for the symbol)
    const resNoRow = infoExits({
      params: defaultParams,
      barT,
      barMs,
      readings: [],
      open: [
        {
          positionId: 'pos-1',
          symbol: 'BTCUSDT',
          side: 'long',
          exitPending: false,
        },
      ],
    });
    expect(resNoRow.exits).toEqual([]);
    expect(resNoRow.detail).toEqual([
      {
        positionId: 'pos-1',
        symbol: 'BTCUSDT',
        side: 'long',
        reading: null,
        exitUpper: null,
        exitLower: null,
        used: 0,
        decision: 'hold',
        why: 'no_reading',
      },
    ]);

    // 2. no_reading (row with reading null)
    const resNullReading = infoExits({
      params: defaultParams,
      barT,
      barMs,
      readings: [
        {
          symbol: 'BTCUSDT',
          reading: null,
          history: baseHistory,
          windowReadFailed: false,
        },
      ],
      open: [
        {
          positionId: 'pos-2',
          symbol: 'BTCUSDT',
          side: 'long',
          exitPending: false,
        },
      ],
    });
    expect(resNullReading.exits).toEqual([]);
    expect(resNullReading.detail).toEqual([
      {
        positionId: 'pos-2',
        symbol: 'BTCUSDT',
        side: 'long',
        reading: null,
        exitUpper: null,
        exitLower: null,
        used: 0,
        decision: 'hold',
        why: 'no_reading',
      },
    ]);

    // 3. window_failed
    const resWindowFailed = infoExits({
      params: defaultParams,
      barT,
      barMs,
      readings: [
        {
          symbol: 'BTCUSDT',
          reading: 1.5,
          history: baseHistory,
          windowReadFailed: true,
        },
      ],
      open: [
        {
          positionId: 'pos-3',
          symbol: 'BTCUSDT',
          side: 'long',
          exitPending: false,
        },
      ],
    });
    expect(resWindowFailed.exits).toEqual([]);
    expect(resWindowFailed.detail).toEqual([
      {
        positionId: 'pos-3',
        symbol: 'BTCUSDT',
        side: 'long',
        reading: 1.5,
        exitUpper: null,
        exitLower: null,
        used: 0,
        decision: 'hold',
        why: 'window_failed',
      },
    ]);

    // 4. short_history (9 readings in the window, minReadings: 10)
    const shortHistory = buildHistory(
      Array.from({ length: 9 }, (_, i) => i - 5),
      9
    );
    const resShortHistory = infoExits({
      params: defaultParams,
      barT,
      barMs,
      readings: [
        {
          symbol: 'BTCUSDT',
          reading: 1.5,
          history: shortHistory,
          windowReadFailed: false,
        },
      ],
      open: [
        {
          positionId: 'pos-4',
          symbol: 'BTCUSDT',
          side: 'long',
          exitPending: false,
        },
      ],
    });
    expect(resShortHistory.exits).toEqual([]);
    expect(resShortHistory.detail).toEqual([
      {
        positionId: 'pos-4',
        symbol: 'BTCUSDT',
        side: 'long',
        reading: 1.5,
        exitUpper: null,
        exitLower: null,
        used: 9,
        decision: 'hold',
        why: 'short_history',
      },
    ]);

    // 5. exit_pending (no window ranked: exitUpper null and used 0)
    const resExitPending = infoExits({
      params: defaultParams,
      barT,
      barMs,
      readings: [
        {
          symbol: 'BTCUSDT',
          reading: 1.5,
          history: baseHistory,
          windowReadFailed: false,
        },
      ],
      open: [
        {
          positionId: 'pos-5',
          symbol: 'BTCUSDT',
          side: 'long',
          exitPending: true,
        },
      ],
    });
    expect(resExitPending.exits).toEqual([]);
    expect(resExitPending.detail).toEqual([
      {
        positionId: 'pos-5',
        symbol: 'BTCUSDT',
        side: 'long',
        reading: 1.5,
        exitUpper: null,
        exitLower: null,
        used: 0,
        decision: 'hold',
        why: 'exit_pending',
      },
    ]);
  });

  it('9. infoExits ignores history outside the window (a value of 1000 one bar before the window and one at barT itself) and gives the same cutoffs as without them.', () => {
    // Window is [barT - 20 * barMs, barT - barMs].
    // One bar before window: barT - 21 * barMs.
    // At barT itself: barT.
    const withoutExtras = infoExits({
      params: defaultParams,
      barT,
      barMs,
      readings: [
        {
          symbol: 'BTCUSDT',
          reading: 1.5,
          history: baseHistory,
          windowReadFailed: false,
        },
      ],
      open: [
        {
          positionId: 'pos-1',
          symbol: 'BTCUSDT',
          side: 'long',
          exitPending: false,
        },
      ],
    });

    const historyWithExtras = [
      { barT: barT - 21 * barMs, value: 1000 },
      ...baseHistory,
      { barT, value: 1000 },
    ];

    const res = infoExits({
      params: defaultParams,
      barT,
      barMs,
      readings: [
        {
          symbol: 'BTCUSDT',
          reading: 1.5,
          history: historyWithExtras,
          windowReadFailed: false,
        },
      ],
      open: [
        {
          positionId: 'pos-1',
          symbol: 'BTCUSDT',
          side: 'long',
          exitPending: false,
        },
      ],
    });

    expect(res.detail[0].exitUpper).toBe(withoutExtras.detail[0].exitUpper);
    expect(res.detail[0].exitLower).toBe(withoutExtras.detail[0].exitLower);
    expect(res.detail[0].exitUpper).toBeCloseTo(1.4, 9);
    expect(res.detail[0].exitLower).toBeCloseTo(-2.4, 9);
    expect(res.detail[0].used).toBe(20);
    expect(res.detail[0].decision).toBe('hold');
    expect(res.detail[0].why).toBe('inside');
  });

  it('10. infoExits throws a RangeError for exitShift 0, for exitShift 0.3 with quantiles 0.8 and 0.2 (0.5 is not below 0.5), and accepts exitShift 0.29.', () => {
    const baseArgs: {
      barT: number;
      barMs: number;
      readings: readonly InfoReading[];
      open: readonly InfoWatch[];
    } = {
      barT,
      barMs,
      readings: [
        {
          symbol: 'BTCUSDT',
          reading: 1.5,
          history: baseHistory,
          windowReadFailed: false,
        },
      ],
      open: [
        {
          positionId: 'pos-1',
          symbol: 'BTCUSDT',
          side: 'long',
          exitPending: false,
        },
      ],
    };

    // exitShift 0 throws RangeError
    expect(() =>
      infoExits({
        ...baseArgs,
        params: { ...defaultParams, exitShift: 0 },
      })
    ).toThrow(RangeError);

    // exitShift 0.3 with upperQ 0.8 and lowerQ 0.2 throws RangeError (0.5 is not below 0.5)
    expect(() =>
      infoExits({
        ...baseArgs,
        params: { ...defaultParams, upperQ: 0.8, lowerQ: 0.2, exitShift: 0.3 },
      })
    ).toThrow(RangeError);

    // exitShift 0.29 accepts
    expect(() =>
      infoExits({
        ...baseArgs,
        params: { ...defaultParams, upperQ: 0.8, lowerQ: 0.2, exitShift: 0.29 },
      })
    ).not.toThrow();
  });

  it('11. Two positions on two coins in one call: one closes and one holds, the detail has two rows in input order and exits has one.', () => {
    const open: InfoWatch[] = [
      {
        positionId: 'pos-btc',
        symbol: 'BTCUSDT',
        side: 'long',
        exitPending: false,
      },
      {
        positionId: 'pos-eth',
        symbol: 'ETHUSDT',
        side: 'long',
        exitPending: false,
      },
    ];

    const readings: InfoReading[] = [
      {
        symbol: 'BTCUSDT',
        reading: 1.3, // Closes (1.3 < 1.4)
        history: baseHistory,
        windowReadFailed: false,
      },
      {
        symbol: 'ETHUSDT',
        reading: 1.5, // Holds (1.5 >= 1.4)
        history: baseHistory,
        windowReadFailed: false,
      },
    ];

    const res = infoExits({
      params: defaultParams,
      barT,
      barMs,
      readings,
      open,
    });

    expect(res.detail).toHaveLength(2);
    expect(res.detail[0]).toEqual({
      positionId: 'pos-btc',
      symbol: 'BTCUSDT',
      side: 'long',
      reading: 1.3,
      exitUpper: expect.closeTo(1.4, 9),
      exitLower: expect.closeTo(-2.4, 9),
      used: 20,
      decision: 'close',
      why: 'fell_back',
    });
    expect(res.detail[1]).toEqual({
      positionId: 'pos-eth',
      symbol: 'ETHUSDT',
      side: 'long',
      reading: 1.5,
      exitUpper: expect.closeTo(1.4, 9),
      exitLower: expect.closeTo(-2.4, 9),
      used: 20,
      decision: 'hold',
      why: 'inside',
    });

    expect(res.exits).toHaveLength(1);
    expect(res.exits[0]).toEqual({
      positionId: 'pos-btc',
      symbol: 'BTCUSDT',
      side: 'long',
      reason: 'reading fell back: 1.30 < 60th pct 1.40',
    });
  });

  it('12. boundaries: a reading exactly at its exit cutoff holds, a short at exactly 0 closes, and the shift check runs without open positions', () => {
    const one = (side: 'long' | 'short', reading: number, history = baseHistory) =>
      infoExits({
        params: defaultParams,
        barT,
        barMs,
        readings: [{ symbol: 'BTCUSDT', reading, history, windowReadFailed: false }],
        open: [{ positionId: 'p', symbol: 'BTCUSDT', side, exitPending: false }],
      });
    // The cutoffs as computed (the 60th percentile carries float noise), then a reading equal to each.
    const cut = one('long', 5).detail[0];
    expect(cut.exitUpper).toBeCloseTo(1.4, 12);
    expect(cut.exitLower).toBeCloseTo(-2.4, 12);
    expect(one('long', cut.exitUpper!).detail[0]).toMatchObject({ decision: 'hold', why: 'inside' });
    expect(one('short', cut.exitLower!).detail[0]).toMatchObject({ decision: 'hold', why: 'inside' });
    // History 11..30: the 40th percentile is 18.6, so a short at exactly 0 closes on the zero rule.
    const high = buildHistory(Array.from({ length: 20 }, (_, i) => i + 11));
    expect(one('short', 0, high)).toMatchObject({
      exits: [{ positionId: 'p', reason: 'reading crossed zero: 0.00' }],
      detail: [{ decision: 'close', why: 'crossed_zero' }],
    });
    // The parameters are checked before any window is ranked.
    expect(() =>
      infoExits({ params: { ...defaultParams, upperQ: 0.75, lowerQ: 0.25, exitShift: 0.25 }, barT, barMs, readings: [], open: [] })
    ).toThrow(RangeError);
    expect(() =>
      infoExits({ params: { ...defaultParams, upperQ: 0.75, lowerQ: 0.25, exitShift: 0.24 }, barT, barMs, readings: [], open: [] })
    ).not.toThrow();
  });
});

describe('targetExits', () => {
  const now = 1_000_000;
  const maxMarkAgeMs = 5_000;

  const longWatch = (over: Partial<TargetWatch> = {}): TargetWatch => ({
    positionId: 'pos-long',
    symbol: 'BTCUSDT',
    side: 'long',
    targetPrice: 102,
    exitPending: false,
    ...over,
  });
  const shortWatch = (over: Partial<TargetWatch> = {}): TargetWatch => ({
    positionId: 'pos-short',
    symbol: 'ETHUSDT',
    side: 'short',
    targetPrice: 98,
    exitPending: false,
    ...over,
  });

  it('1. long target 102: bid 102.0 fires with touch 102.0, bid 102.5 fires, bid 101.9 does not', () => {
    const at = targetExits({ open: [longWatch()], quote: () => ({ bid: 102.0, ask: 102.1, t: now }), now, maxMarkAgeMs });
    expect(at).toEqual([
      { positionId: 'pos-long', symbol: 'BTCUSDT', side: 'long', targetPrice: 102, touch: 102.0, quoteT: now },
    ]);
    const above = targetExits({ open: [longWatch()], quote: () => ({ bid: 102.5, ask: 102.6, t: now }), now, maxMarkAgeMs });
    expect(above).toHaveLength(1);
    expect(above[0].touch).toBe(102.5);
    const below = targetExits({ open: [longWatch()], quote: () => ({ bid: 101.9, ask: 102.5, t: now }), now, maxMarkAgeMs });
    expect(below).toEqual([]);
  });

  it('2. short target 98: ask 98.0 fires with touch 98.0, ask 97.5 fires, ask 98.1 does not', () => {
    const at = targetExits({ open: [shortWatch()], quote: () => ({ bid: 97.9, ask: 98.0, t: now }), now, maxMarkAgeMs });
    expect(at).toEqual([
      { positionId: 'pos-short', symbol: 'ETHUSDT', side: 'short', targetPrice: 98, touch: 98.0, quoteT: now },
    ]);
    const below = targetExits({ open: [shortWatch()], quote: () => ({ bid: 97.4, ask: 97.5, t: now }), now, maxMarkAgeMs });
    expect(below).toHaveLength(1);
    expect(below[0].touch).toBe(97.5);
    const above = targetExits({ open: [shortWatch()], quote: () => ({ bid: 97.0, ask: 98.1, t: now }), now, maxMarkAgeMs });
    expect(above).toEqual([]);
  });

  it('3. skips a null target, an undefined target, an exit pending, a missing quote, a quote 5001 ms old and a quote from the future; a quote exactly 5000 ms old still fires', () => {
    const fresh = () => ({ bid: 110, ask: 90, t: now });
    expect(targetExits({ open: [longWatch({ targetPrice: null })], quote: fresh, now, maxMarkAgeMs })).toEqual([]);
    expect(targetExits({ open: [longWatch({ targetPrice: undefined })], quote: fresh, now, maxMarkAgeMs })).toEqual([]);
    expect(targetExits({ open: [shortWatch({ targetPrice: null })], quote: fresh, now, maxMarkAgeMs })).toEqual([]);
    expect(targetExits({ open: [longWatch({ exitPending: true })], quote: fresh, now, maxMarkAgeMs })).toEqual([]);
    expect(targetExits({ open: [shortWatch({ exitPending: true })], quote: fresh, now, maxMarkAgeMs })).toEqual([]);
    expect(targetExits({ open: [longWatch()], quote: () => null, now, maxMarkAgeMs })).toEqual([]);
    expect(
      targetExits({ open: [longWatch()], quote: () => ({ bid: 110, ask: 111, t: now - 5001 }), now, maxMarkAgeMs })
    ).toEqual([]);
    expect(
      targetExits({ open: [longWatch()], quote: () => ({ bid: 110, ask: 111, t: now + 1 }), now, maxMarkAgeMs })
    ).toEqual([]);
    expect(
      targetExits({ open: [longWatch()], quote: () => ({ bid: Number.NaN, ask: 111, t: now }), now, maxMarkAgeMs })
    ).toEqual([]);
    expect(
      targetExits({ open: [longWatch()], quote: () => ({ bid: 110, ask: 111, t: now - 5000 }), now, maxMarkAgeMs })
    ).toHaveLength(1);
  });

  it('4. two hits keep the input order and carry touch and quoteT', () => {
    const hits = targetExits({
      open: [shortWatch({ positionId: 'a', symbol: 'ETHUSDT' }), longWatch({ positionId: 'b', symbol: 'BTCUSDT' })],
      quote: (symbol) =>
        symbol === 'ETHUSDT' ? { bid: 96.9, ask: 97, t: now - 10 } : { bid: 103, ask: 103.1, t: now - 20 },
      now,
      maxMarkAgeMs,
    });
    expect(hits).toEqual([
      { positionId: 'a', symbol: 'ETHUSDT', side: 'short', targetPrice: 98, touch: 97, quoteT: now - 10 },
      { positionId: 'b', symbol: 'BTCUSDT', side: 'long', targetPrice: 102, touch: 103, quoteT: now - 20 },
    ]);
  });
});
