import { describe, expect, it } from 'vitest';
import type { OHLCV } from '@/types/market';
import type { SignalComponent } from '@/types/signal';
import { intervalToMs } from '@/lib/intervals';
import { trendReadingAt } from '@/lib/trader/trend-readings';
import {
  buildTrendReasonLines,
  buildTrendReasons,
  recomputeTrendComponent,
  TREND_PARITY_TOLERANCE,
  TREND_REASON_FALLBACK,
  type TrendReasonDeps,
} from './reasons-trend';

const BAR_MS = intervalToMs('4h');
const BASE_BART = Date.UTC(2026, 0, 1, 20, 0, 0);

function mulberry32(seed: number): () => number {
  return function () {
    let t = (seed += 0x6d2b79f5);
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function makeBars(count: number, seed: number, endBarT: number): OHLCV[] {
  const step = BAR_MS;
  const rand = mulberry32(seed);
  const bars: OHLCV[] = [];
  let price = 100;

  for (let i = 0; i < count; i++) {
    const timestamp = endBarT - (count - 1 - i) * step;
    const open = price;
    const delta = (rand() - 0.48) * 4;
    const close = Math.max(10, open + delta);
    const high = Math.max(open, close) + rand() * 2 + 0.1;
    const low = Math.max(1, Math.min(open, close) - (rand() * 2 + 0.1));
    const volume = 1000 + rand() * 500;
    const takerBuyVolume = volume * (0.4 + rand() * 0.2);

    bars.push({
      timestamp,
      open,
      high,
      low,
      close,
      volume,
      takerBuyVolume,
    });
    price = close;
  }
  return bars;
}

function storedOf(bars: readonly OHLCV[], barT: number) {
  const reading = trendReadingAt(bars, barT, 'XRPUSDT');
  if (!reading.ok) {
    throw new Error(`trendReadingAt failed: ${reading.reason}`);
  }
  return {
    score: 12,
    components: [
      { category: 'trend', score: reading.value, weight: 0.3 },
      { category: 'momentum', score: 5, weight: 0.2 },
    ],
  };
}

describe('reasons-trend', () => {
  it("1. recomputeTrendComponent equals the engine's reading: for a 520-bar series with a forming bar appended, the returned component's score is toBe the value of trendReadingAt(closedBars, barT, 'XRPUSDT'), its category is 'trend', and fetchOhlcv was called once with ('XRPUSDT', '4h', 502)", async () => {
    const count = 520;
    const barT = BASE_BART + (count - 1) * BAR_MS;
    const closedBars = makeBars(count, 12345, barT);
    const formingBar = makeBars(1, 67890, barT + BAR_MS)[0];
    const allBars = [...closedBars, formingBar];
    const now = barT + BAR_MS + 75_000;

    const fetchCalls: Array<[string, string, number]> = [];
    const deps: TrendReasonDeps = {
      fetchOhlcv: async (symbol: string, interval: string, limit: number) => {
        fetchCalls.push([symbol, interval, limit]);
        return allBars.slice(-limit);
      },
    };

    const reading = trendReadingAt(closedBars, barT, 'XRPUSDT');
    expect(reading.ok).toBe(true);

    const component = await recomputeTrendComponent(
      { symbol: 'XRPUSDT', barT, now },
      deps
    );

    expect(fetchCalls).toEqual([['XRPUSDT', '4h', 502]]);
    expect(component).not.toBeNull();
    expect(component?.category).toBe('trend');
    if (reading.ok && component) {
      expect(component.score).toBe(reading.value);
    }
  });

  it('2. recomputeTrendComponent returns null, without throwing, when: the fetch rejects, the bar at barT is missing, only 499 closed bars exist, now is before the bar\'s close, barT is off the grid, and the fetched bars hold a repeated bar inside the window', async () => {
    const count = 520;
    const barT = BASE_BART + (count - 1) * BAR_MS;
    const closedBars = makeBars(count, 12345, barT);
    const now = barT + BAR_MS + 75_000;

    // Fetch rejects
    const resReject = await recomputeTrendComponent(
      { symbol: 'XRPUSDT', barT, now },
      {
        fetchOhlcv: async () => {
          throw new Error('fetch failed');
        },
      }
    );
    expect(resReject).toBeNull();

    // Bar at barT is missing
    const missingBarTBars = closedBars.filter((b) => b.timestamp !== barT);
    const resMissing = await recomputeTrendComponent(
      { symbol: 'XRPUSDT', barT, now },
      { fetchOhlcv: async (_s, _i, limit) => missingBarTBars.slice(-limit) }
    );
    expect(resMissing).toBeNull();

    // Only 499 closed bars exist
    const bars499 = makeBars(499, 11111, barT);
    const res499 = await recomputeTrendComponent(
      { symbol: 'XRPUSDT', barT, now },
      { fetchOhlcv: async (_s, _i, limit) => bars499.slice(-limit) }
    );
    expect(res499).toBeNull();

    // now is before the bar's close
    const resBeforeClose = await recomputeTrendComponent(
      { symbol: 'XRPUSDT', barT, now: barT + BAR_MS - 1000 },
      { fetchOhlcv: async (_s, _i, limit) => closedBars.slice(-limit) }
    );
    expect(resBeforeClose).toBeNull();

    // barT is off the grid
    const resOffGrid = await recomputeTrendComponent(
      { symbol: 'XRPUSDT', barT: barT + 1000, now },
      { fetchOhlcv: async (_s, _i, limit) => closedBars.slice(-limit) }
    );
    expect(resOffGrid).toBeNull();

    // Fetched bars hold a repeated bar inside the window
    const windowBars = closedBars.slice(-500);
    const repeatedBars = [
      ...closedBars.slice(0, -500),
      ...windowBars.slice(0, 250),
      windowBars[249],
      ...windowBars.slice(250, 499),
    ];
    const resRepeated = await recomputeTrendComponent(
      { symbol: 'XRPUSDT', barT, now },
      { fetchOhlcv: async (_s, _i, limit) => repeatedBars.slice(-limit) }
    );
    expect(resRepeated).toBeNull();
  });

  it('3. buildTrendReasonLines with a recomputed component, exact lines: for a short with signals { EMA Cross, bearish, 70, \'EMA21 below EMA55\' }, { SMA Trend, bearish, 80, \'Price below SMA50 & SMA200, death cross\' }, { SuperTrend, bearish, 60, \'SuperTrend bearish\' }, { Ichimoku, bullish, 40, \'Price above the cloud\' } and { Other, neutral, 90, \'flat\' }, and the engine reason v8 trend on perp 4h bars -63.00 below its 180-day 10th percentile -41.20, the lines are exactly: that reason, Price below SMA50 & SMA200, death cross, EMA21 below EMA55, SuperTrend bearish, Against: Price above the cloud. For a long with the same signals: the reason, Price above the cloud, Against: Price below SMA50 & SMA200, death cross', () => {
    const engineReason = 'v8 trend on perp 4h bars -63.00 below its 180-day 10th percentile -41.20';
    const recomputed: SignalComponent = {
      category: 'trend',
      score: -63,
      weight: 0.3,
      weightedScore: -18.9,
      signals: [
        { name: 'EMA Cross', direction: 'bearish', strength: 70, description: 'EMA21 below EMA55' },
        { name: 'SMA Trend', direction: 'bearish', strength: 80, description: 'Price below SMA50 & SMA200, death cross' },
        { name: 'SuperTrend', direction: 'bearish', strength: 60, description: 'SuperTrend bearish' },
        { name: 'Ichimoku', direction: 'bullish', strength: 40, description: 'Price above the cloud' },
        { name: 'Other', direction: 'neutral', strength: 90, description: 'flat' },
      ],
    };

    const shortLines = buildTrendReasonLines({
      side: 'short',
      engineReason,
      storedTrend: -63,
      recomputed,
    });
    expect(shortLines).toEqual([
      engineReason,
      'Price below SMA50 & SMA200, death cross',
      'EMA21 below EMA55',
      'SuperTrend bearish',
      'Against: Price above the cloud',
    ]);

    const longLines = buildTrendReasonLines({
      side: 'long',
      engineReason,
      storedTrend: -63,
      recomputed,
    });
    expect(longLines).toEqual([
      engineReason,
      'Price above the cloud',
      'Against: Price below SMA50 & SMA200, death cross',
    ]);
  });

  it('4. Limits and cleaning: four agreeing signals print three. maxLines 3 with an against candidate prints the reason, one agreeing line and the against line. maxLines 2 prints the reason and one agreeing line. maxLines 1 prints the reason. maxLines 0 prints nothing. Two agreeing signals of equal strength are ordered by name. A description with a line break and 300 characters is one line of at most 160 characters. An empty description prints the signal\'s name', () => {
    const engineReason = 'Test reason';

    // Four agreeing signals print three
    const comp4Agreeing: SignalComponent = {
      category: 'trend',
      score: 50,
      weight: 0.3,
      weightedScore: 15,
      signals: [
        { name: 'Sig1', direction: 'bullish', strength: 80, description: 'Desc 1' },
        { name: 'Sig2', direction: 'bullish', strength: 70, description: 'Desc 2' },
        { name: 'Sig3', direction: 'bullish', strength: 60, description: 'Desc 3' },
        { name: 'Sig4', direction: 'bullish', strength: 50, description: 'Desc 4' },
      ],
    };
    const lines4 = buildTrendReasonLines({
      side: 'long',
      engineReason,
      storedTrend: 50,
      recomputed: comp4Agreeing,
    });
    expect(lines4).toEqual([engineReason, 'Desc 1', 'Desc 2', 'Desc 3']);

    // maxLines 3 with an against candidate prints reason, 1 agreeing line, against line
    const compWithAgainst: SignalComponent = {
      category: 'trend',
      score: 50,
      weight: 0.3,
      weightedScore: 15,
      signals: [
        { name: 'Sig1', direction: 'bullish', strength: 80, description: 'Desc 1' },
        { name: 'Sig2', direction: 'bullish', strength: 70, description: 'Desc 2' },
        { name: 'AgainstSig', direction: 'bearish', strength: 65, description: 'Against Desc' },
      ],
    };
    const linesMax3 = buildTrendReasonLines({
      side: 'long',
      engineReason,
      storedTrend: 50,
      recomputed: compWithAgainst,
      maxLines: 3,
    });
    expect(linesMax3).toEqual([engineReason, 'Desc 1', 'Against: Against Desc']);

    // maxLines 2 prints reason and one agreeing line
    const linesMax2 = buildTrendReasonLines({
      side: 'long',
      engineReason,
      storedTrend: 50,
      recomputed: compWithAgainst,
      maxLines: 2,
    });
    expect(linesMax2).toEqual([engineReason, 'Desc 1']);

    // maxLines 1 prints the reason
    const linesMax1 = buildTrendReasonLines({
      side: 'long',
      engineReason,
      storedTrend: 50,
      recomputed: compWithAgainst,
      maxLines: 1,
    });
    expect(linesMax1).toEqual([engineReason]);

    // maxLines 0 prints nothing
    const linesMax0 = buildTrendReasonLines({
      side: 'long',
      engineReason,
      storedTrend: 50,
      recomputed: compWithAgainst,
      maxLines: 0,
    });
    expect(linesMax0).toEqual([]);

    // Two agreeing signals of equal strength are ordered by name
    const compEqualStrength: SignalComponent = {
      category: 'trend',
      score: 50,
      weight: 0.3,
      weightedScore: 15,
      signals: [
        { name: 'Bravo', direction: 'bullish', strength: 70, description: 'Desc Bravo' },
        { name: 'Alpha', direction: 'bullish', strength: 70, description: 'Desc Alpha' },
      ],
    };
    const linesEqual = buildTrendReasonLines({
      side: 'long',
      engineReason,
      storedTrend: 50,
      recomputed: compEqualStrength,
    });
    expect(linesEqual).toEqual([engineReason, 'Desc Alpha', 'Desc Bravo']);

    // Description with a line break and 300 characters is one line of at most 160 characters
    const longDesc = 'Line one\nline two\tcontinued ' + 'z'.repeat(280);
    const compLongDesc: SignalComponent = {
      category: 'trend',
      score: 50,
      weight: 0.3,
      weightedScore: 15,
      signals: [{ name: 'LongSig', direction: 'bullish', strength: 70, description: longDesc }],
    };
    const linesLong = buildTrendReasonLines({
      side: 'long',
      engineReason,
      storedTrend: 50,
      recomputed: compLongDesc,
    });
    expect(linesLong).toHaveLength(2);
    expect(linesLong[1].length).toBeLessThanOrEqual(160);
    expect(linesLong[1]).not.toMatch(/[\r\n\t]/);
    expect(linesLong[1]).toBe(('Line one line two continued ' + 'z'.repeat(280)).slice(0, 160));

    // An empty description prints the signal's name
    const compEmptyDesc: SignalComponent = {
      category: 'trend',
      score: 50,
      weight: 0.3,
      weightedScore: 15,
      signals: [{ name: 'EmptyDescSig', direction: 'bullish', strength: 70, description: '' }],
    };
    const linesEmpty = buildTrendReasonLines({
      side: 'long',
      engineReason,
      storedTrend: 50,
      recomputed: compEmptyDesc,
    });
    expect(linesEmpty).toEqual([engineReason, 'EmptyDescSig']);
  });

  it('5. Without a recomputed component: Trend +41.2, Trend -39.1, Trend 0.0 (also for -0.04, which rounds to zero: no sign on zero), and The engine\'s trend reading was not found for a null reading. A null, empty or blank engineReason gives TREND_REASON_FALLBACK as line 1', () => {
    // Trend +41.2
    expect(
      buildTrendReasonLines({
        side: 'long',
        engineReason: 'Reason',
        storedTrend: 41.2,
        recomputed: null,
      })
    ).toEqual(['Reason', 'Trend +41.2']);

    // Trend -39.1
    expect(
      buildTrendReasonLines({
        side: 'long',
        engineReason: 'Reason',
        storedTrend: -39.1,
        recomputed: null,
      })
    ).toEqual(['Reason', 'Trend -39.1']);

    // Trend 0.0 for 0
    expect(
      buildTrendReasonLines({
        side: 'long',
        engineReason: 'Reason',
        storedTrend: 0,
        recomputed: null,
      })
    ).toEqual(['Reason', 'Trend 0.0']);

    // Trend 0.0 for -0.04 (rounds to zero: no sign on zero)
    expect(
      buildTrendReasonLines({
        side: 'long',
        engineReason: 'Reason',
        storedTrend: -0.04,
        recomputed: null,
      })
    ).toEqual(['Reason', 'Trend 0.0']);

    // The engine's trend reading was not found for a null reading
    expect(
      buildTrendReasonLines({
        side: 'long',
        engineReason: 'Reason',
        storedTrend: null,
        recomputed: null,
      })
    ).toEqual(['Reason', "The engine's trend reading was not found"]);

    // A null, empty or blank engineReason gives TREND_REASON_FALLBACK as line 1
    expect(
      buildTrendReasonLines({
        side: 'long',
        engineReason: null,
        storedTrend: 10,
        recomputed: null,
      })[0]
    ).toBe(TREND_REASON_FALLBACK);

    expect(
      buildTrendReasonLines({
        side: 'long',
        engineReason: '',
        storedTrend: 10,
        recomputed: null,
      })[0]
    ).toBe(TREND_REASON_FALLBACK);

    expect(
      buildTrendReasonLines({
        side: 'long',
        engineReason: '   \t  \n ',
        storedTrend: 10,
        recomputed: null,
      })[0]
    ).toBe(TREND_REASON_FALLBACK);
  });

  it('6. buildTrendReasons, the gate passes: with the stored trend equal to the recomputed one, source is \'recomputed\', parityOk is true, dScore is 0, line 1 is the engine reason, and every further line is either a description of a signal of the recomputed trend component or starts with Against:', async () => {
    const count = 520;
    const barT = BASE_BART + (count - 1) * BAR_MS;
    const closedBars = makeBars(count, 12345, barT);
    const formingBar = makeBars(1, 67890, barT + BAR_MS)[0];
    const allBars = [...closedBars, formingBar];
    const now = barT + BAR_MS + 75_000;

    const stored = storedOf(closedBars, barT);
    const deps: TrendReasonDeps = {
      fetchOhlcv: async (_s: string, _i: string, limit: number) => allBars.slice(-limit),
    };

    const recomputed = await recomputeTrendComponent(
      { symbol: 'XRPUSDT', barT, now },
      deps
    );
    expect(recomputed).not.toBeNull();

    const engineReason = 'v8 trend on perp 4h bars 12.00';
    const result = await buildTrendReasons(
      {
        symbol: 'XRPUSDT',
        side: 'long',
        signalBarT: barT,
        now,
        engineReason,
        stored,
      },
      deps
    );

    expect(result.source).toBe('recomputed');
    expect(result.parityOk).toBe(true);
    expect(result.dScore).toBe(0);
    expect(result.lines[0]).toBe(engineReason);

    const recomputedSignals = recomputed?.signals ?? [];
    const validSignalTexts = new Set(
      recomputedSignals.map((s) => s.description.trim() || s.name)
    );

    for (let i = 1; i < result.lines.length; i++) {
      const line = result.lines[i];
      const isAgainst = line.startsWith('Against: ');
      const rawText = isAgainst ? line.slice('Against: '.length) : line;
      const matchesSignal = validSignalTexts.has(rawText);
      expect(isAgainst || matchesSignal).toBe(true);
    }
  });

  it('7. buildTrendReasons, the gate fails: with the stored trend moved by 2e-6 the result is source: \'categories\', parityOk: false, dScore close to -2e-6 or 2e-6 (say which and why), and the lines are exactly the engine reason and Trend <stored>. Moved by 5e-7 the gate passes', async () => {
    expect(TREND_PARITY_TOLERANCE).toBe(1e-6);

    const count = 520;
    const barT = BASE_BART + (count - 1) * BAR_MS;
    const closedBars = makeBars(count, 12345, barT);
    const formingBar = makeBars(1, 67890, barT + BAR_MS)[0];
    const allBars = [...closedBars, formingBar];
    const now = barT + BAR_MS + 75_000;

    const storedBase = storedOf(closedBars, barT);
    const trendBase = storedBase.components.find((c) => c.category === 'trend')!.score;
    const deps: TrendReasonDeps = {
      fetchOhlcv: async (_s: string, _i: string, limit: number) => allBars.slice(-limit),
    };
    const engineReason = 'Test gate reason';

    // Move stored trend by +2e-6.
    // dScore = recomputed.score - storedTrend = trendBase - (trendBase + 2e-6) = -2e-6.
    // Why: storedTrend is increased by 2e-6, making the stored value greater than the recomputed value.
    const movedStoredFailed = {
      score: storedBase.score,
      components: [
        { category: 'trend', score: trendBase + 2e-6, weight: 0.3 },
        { category: 'momentum', score: 5, weight: 0.2 },
      ],
    };

    const failResult = await buildTrendReasons(
      {
        symbol: 'XRPUSDT',
        side: 'long',
        signalBarT: barT,
        now,
        engineReason,
        stored: movedStoredFailed,
      },
      deps
    );

    expect(failResult.source).toBe('categories');
    expect(failResult.parityOk).toBe(false);
    expect(failResult.dScore).toBeCloseTo(-2e-6, 9);
    expect(failResult.lines).toEqual([
      engineReason,
      buildTrendReasonLines({
        side: 'long',
        engineReason,
        storedTrend: trendBase + 2e-6,
        recomputed: null,
      })[1],
    ]);

    // Move stored trend by +5e-7. 5e-7 <= 1e-6 (TREND_PARITY_TOLERANCE), so the gate passes.
    const movedStoredPassed = {
      score: storedBase.score,
      components: [
        { category: 'trend', score: trendBase + 5e-7, weight: 0.3 },
        { category: 'momentum', score: 5, weight: 0.2 },
      ],
    };

    const passResult = await buildTrendReasons(
      {
        symbol: 'XRPUSDT',
        side: 'long',
        signalBarT: barT,
        now,
        engineReason,
        stored: movedStoredPassed,
      },
      deps
    );

    expect(passResult.source).toBe('recomputed');
    expect(passResult.parityOk).toBe(true);
    expect(passResult.dScore).toBeCloseTo(-5e-7, 9);
  });

  it('8. buildTrendReasons when nothing can be recomputed: a rejected fetch gives source: \'categories\', parityOk: null, dScore: null and the two stored lines. stored: null gives the engine reason and The engine\'s score row was not found. A score row without a trend component gives The engine\'s trend reading was not found', async () => {
    const count = 520;
    const barT = BASE_BART + (count - 1) * BAR_MS;
    const closedBars = makeBars(count, 12345, barT);
    const now = barT + BAR_MS + 75_000;
    const stored = storedOf(closedBars, barT);
    const trendBase = stored.components.find((c) => c.category === 'trend')!.score;
    const engineReason = 'Test uncomputable reason';

    // A rejected fetch gives source: 'categories', parityOk: null, dScore: null and the two stored lines
    const depsReject: TrendReasonDeps = {
      fetchOhlcv: async () => {
        throw new Error('fetch error');
      },
    };
    const resReject = await buildTrendReasons(
      {
        symbol: 'XRPUSDT',
        side: 'long',
        signalBarT: barT,
        now,
        engineReason,
        stored,
      },
      depsReject
    );
    expect(resReject).toEqual({
      lines: [
        engineReason,
        buildTrendReasonLines({
          side: 'long',
          engineReason,
          storedTrend: trendBase,
          recomputed: null,
        })[1],
      ],
      source: 'categories',
      parityOk: null,
      dScore: null,
    });

    // stored: null gives the engine reason and The engine's score row was not found
    const resStoredNull = await buildTrendReasons(
      {
        symbol: 'XRPUSDT',
        side: 'long',
        signalBarT: barT,
        now,
        engineReason,
        stored: null,
      },
      depsReject
    );
    expect(resStoredNull).toEqual({
      lines: [engineReason, "The engine's score row was not found"],
      source: 'categories',
      parityOk: null,
      dScore: null,
    });

    // A score row without a trend component gives The engine's trend reading was not found
    const storedNoTrend = {
      score: 10,
      components: [{ category: 'momentum', score: 5, weight: 0.2 }],
    };
    const resNoTrend = await buildTrendReasons(
      {
        symbol: 'XRPUSDT',
        side: 'long',
        signalBarT: barT,
        now,
        engineReason,
        stored: storedNoTrend,
      },
      depsReject
    );
    expect(resNoTrend).toEqual({
      lines: [engineReason, "The engine's trend reading was not found"],
      source: 'categories',
      parityOk: null,
      dScore: null,
    });
  });

  it('9. buildTrendReasons never throws: a fetchOhlcv that throws synchronously, one that resolves null (cast), and stored.components of null (cast) each resolve to a result with source: \'categories\' and at least one line', async () => {
    const count = 520;
    const barT = BASE_BART + (count - 1) * BAR_MS;
    const closedBars = makeBars(count, 12345, barT);
    const now = barT + BAR_MS + 75_000;
    const stored = storedOf(closedBars, barT);
    const engineReason = 'Never throw reason';

    // fetchOhlcv that throws synchronously
    const depsSyncThrow: TrendReasonDeps = {
      fetchOhlcv: (() => {
        throw new Error('sync throw');
      }) as unknown as TrendReasonDeps['fetchOhlcv'],
    };
    const resSyncThrow = await buildTrendReasons(
      {
        symbol: 'XRPUSDT',
        side: 'long',
        signalBarT: barT,
        now,
        engineReason,
        stored,
      },
      depsSyncThrow
    );
    expect(resSyncThrow.source).toBe('categories');
    expect(resSyncThrow.lines.length).toBeGreaterThanOrEqual(1);

    // fetchOhlcv that resolves null (cast)
    const depsNullResolve: TrendReasonDeps = {
      fetchOhlcv: (async () => null) as unknown as TrendReasonDeps['fetchOhlcv'],
    };
    const resNullResolve = await buildTrendReasons(
      {
        symbol: 'XRPUSDT',
        side: 'long',
        signalBarT: barT,
        now,
        engineReason,
        stored,
      },
      depsNullResolve
    );
    expect(resNullResolve.source).toBe('categories');
    expect(resNullResolve.lines.length).toBeGreaterThanOrEqual(1);

    // stored.components of null (cast)
    const storedComponentsNull = {
      score: 10,
      components: null as unknown as Array<{ category: string; score: number; weight: number }>,
    };
    const resComponentsNull = await buildTrendReasons(
      {
        symbol: 'XRPUSDT',
        side: 'long',
        signalBarT: barT,
        now,
        engineReason,
        stored: storedComponentsNull,
      },
      depsNullResolve
    );
    expect(resComponentsNull.source).toBe('categories');
    expect(resComponentsNull.lines.length).toBeGreaterThanOrEqual(1);
  });

  it('10. The other categories do not matter: the same bars with a stored row whose composite score and momentum component differ give the same lines and the same dScore (only the trend entry is read)', async () => {
    const count = 520;
    const barT = BASE_BART + (count - 1) * BAR_MS;
    const closedBars = makeBars(count, 12345, barT);
    const formingBar = makeBars(1, 67890, barT + BAR_MS)[0];
    const allBars = [...closedBars, formingBar];
    const now = barT + BAR_MS + 75_000;
    const engineReason = 'Multi category reason';

    const storedBase = storedOf(closedBars, barT);
    const trendBase = storedBase.components.find((c) => c.category === 'trend')!.score;

    const stored1 = {
      score: 12,
      components: [
        { category: 'trend', score: trendBase, weight: 0.3 },
        { category: 'momentum', score: 5, weight: 0.2 },
      ],
    };

    const stored2 = {
      score: 99,
      components: [
        { category: 'trend', score: trendBase, weight: 0.3 },
        { category: 'momentum', score: -80, weight: 0.5 },
        { category: 'volatility', score: 50, weight: 0.2 },
      ],
    };

    const deps: TrendReasonDeps = {
      fetchOhlcv: async (_s: string, _i: string, limit: number) => allBars.slice(-limit),
    };

    const res1 = await buildTrendReasons(
      {
        symbol: 'XRPUSDT',
        side: 'long',
        signalBarT: barT,
        now,
        engineReason,
        stored: stored1,
      },
      deps
    );

    const res2 = await buildTrendReasons(
      {
        symbol: 'XRPUSDT',
        side: 'long',
        signalBarT: barT,
        now,
        engineReason,
        stored: stored2,
      },
      deps
    );

    expect(res1.lines).toEqual(res2.lines);
    expect(res1.dScore).toBe(res2.dScore);
    expect(res1.parityOk).toBe(res2.parityOk);
    expect(res1.source).toBe(res2.source);
  });

  it('11. Bars that are not strictly ascending give no recomputation: the same 502 bars answer a component in order and null with two bars inside the window swapped.', async () => {
    const barT = Date.UTC(2026, 10, 17, 0);
    const now = barT + 14_400_000 + 75_000;
    const bars = makeBars(502, 909, barT);
    const inOrder = await recomputeTrendComponent(
      { symbol: 'XRPUSDT', barT, now },
      { fetchOhlcv: async () => bars }
    );
    expect(inOrder).not.toBeNull();

    const swapped = [...bars];
    [swapped[200], swapped[201]] = [swapped[201], swapped[200]];
    const outOfOrder = await recomputeTrendComponent(
      { symbol: 'XRPUSDT', barT, now },
      { fetchOhlcv: async () => swapped }
    );
    expect(outOfOrder).toBeNull();
  });

  it('12. Never more than three agreeing lines, also when there is room for more beside the against line.', () => {
    const sig = (name: string, direction: 'bullish' | 'bearish', strength: number) => ({
      name,
      direction,
      strength,
      description: `${name} says so`,
    });
    const recomputed = {
      category: 'trend' as const,
      score: -50,
      weight: 0,
      weightedScore: 0,
      signals: [sig('A', 'bearish', 90), sig('B', 'bearish', 80), sig('C', 'bearish', 70), sig('D', 'bearish', 60), sig('E', 'bullish', 50)],
    };
    const lines = buildTrendReasonLines({ side: 'short', engineReason: 'engine', storedTrend: -50, recomputed, maxLines: 8 });
    expect(lines).toEqual(['engine', 'A says so', 'B says so', 'C says so', 'Against: E says so']);
  });

  it('13. An engine reason that is not a string does not make the builder throw.', async () => {
    const res = await buildTrendReasons(
      { symbol: 'XRPUSDT', side: 'long', signalBarT: Date.UTC(2026, 10, 17, 0), now: Date.UTC(2026, 10, 17, 5), engineReason: 42 as never, stored: null },
      { fetchOhlcv: async () => [] }
    );
    expect(res.lines[0]).toBe(TREND_REASON_FALLBACK);
    expect(res.source).toBe('categories');
  });
});
