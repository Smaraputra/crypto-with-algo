import { describe, it, expect } from 'vitest';
import { CONTROL_RULE, PROTECTIVE_STOP_REASON, REENTRY_REASON_SUFFIX, TAKE_PROFIT_REASON, TIME_STOP_REASON, TRAILING_STOP_REASON } from '@/lib/trader/rules';
import { fallbackWhy } from '@/lib/trader/engine-orders';
import { MT90_RULE, MT90D_RULE, P1A_RULE, PC90_RULE, PC90D_RULE, PC90P_RULE, T80_RULE, T80D_RULE, T80E_RULE, T80EP_RULE } from '@/lib/trader/rules-tail';
import { FLIP_DIRECTION, STF_RULE, STFD_RULE, directionExits, flipReasonText } from '@/lib/trader/rules-flip';
import { computeSuperTrend } from '@/lib/indicators/supertrend';
import { computeStopUnit } from '@/lib/trader/stop-unit';
import { infoExits, percentileLabel, type InfoExitParams } from '@/lib/trader/rules-managed';
import type { OHLCV } from '@/types/market';
import { DEMO_BOOK } from '@/lib/trader/demo/types';
import type { SignalLevelKey, SignalLevels, SignalReasons, TraderSignalRecord } from './types';
import {
  SIGNAL_RULES,
  TAIL_READING_WORDS,
  describeControlRule,
  describeFlipRule,
  describeTailRule,
  directionExitOf,
  isDirectionExit,
  managedExitOf,
  signalRuleOf,
  type SignalRule,
} from './types';
import type { SignalRecord } from './record';
import {
  formatSignalMessage,
  formatTouchMessage,
  formatDemoEntryMessage,
  formatCloseMessage,
  formatFollowerCloseMessage,
  formatFollowerEntryMessage,
  formatFollowerSkipMessage,
  formatLegendMessage,
  formatTestMessage,
} from './format';
import { liveTradeFigures } from '@/lib/trader/live/figures';
import { LIVE_END_REASONS, type LiveOrderRecord, type LiveTradeRecord } from '@/lib/trader/live/types';

const sampleLevels: SignalLevels = {
  unitPct: 0.01,
  sl1Pct: 0.01,
  sl2Pct: 0.02,
  tp1Pct: 0.02,
  tp2Pct: 0.04,
  flooredOrCapped: false,
  bars: 1001,
  tick: 0.0001,
  tp1: 0.9906,
  tp2: 1.01,
  sl1: 0.9615,
  sl2: 0.9518,
};

const sampleReasons: SignalReasons = {
  lines: [
    'v8 composite on perp 4h bars 31.20 above +28',
    'Trend +44.0: Price above SMA50 & SMA200, golden cross',
  ],
  source: 'recomputed',
  parityOk: true,
  dScore: 0,
};

const timeStopNov18 = Date.UTC(2026, 10, 18, 8, 0);

const CONTROL = SIGNAL_RULES[0];
const P1A = SIGNAL_RULES[1];
const T80D = SIGNAL_RULES[2];
const PC90D = SIGNAL_RULES[3];
const MT90D = SIGNAL_RULES[4];
const STFD = SIGNAL_RULES[5];

describe('format', () => {
  const outputsToAudit: string[] = [];

  function recordOutput(text: string): string {
    outputsToAudit.push(text);
    return text;
  }

  it('19. The normal long signal above, character for character, with maxChars 4096.', () => {
    const signal: Pick<
      TraderSignalRecord,
      'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable' | 'managed'
    > = {
      symbol: 'XRPUSDT',
      side: 'long',
      entryPrice: 0.9712,
      entryT: Date.UTC(2026, 10, 17, 16, 0),
      timeStopAt: timeStopNov18,
      levels: sampleLevels,
      reasons: sampleReasons,
      postable: 'normal',
      managed: null,
    };

    const expected =
      '🔔 SIGNAL\n\n' +
      'RULE: CONTROL\n' +
      'DESCRIPTION: v8 score of the closed 4h bar above +28 (Long) or below -28 (Short). Market entry, exit after 16h. TP and SL are not traded.\n' +
      'PAIR: XRP/USDT\n' +
      'DIRECTION: 🟢 Long\n' +
      'Entry Price: 0.9712\n' +
      '🎯 TP1 (not traded): 0.9906 (+2.00%)\n' +
      '🎯 TP2 (not traded): 1.0100 (+4.00%)\n' +
      '🛑 SL1 (not traded): 0.9615 (-1.00%)\n' +
      '🛑 SL2 (not traded): 0.9518 (-2.00%)\n' +
      '⏰ Exit: 2026-11-18 08:00 UTC (time stop)\n\n' +
      'Reason\n' +
      '- v8 composite on perp 4h bars 31.20 above +28\n' +
      '- Trend +44.0: Price above SMA50 & SMA200, golden cross';

    const actual = recordOutput(formatSignalMessage({ signal, rule: CONTROL, lateMinutes: 0, maxChars: 4096 }));
    expect(actual).toBe(expected);
  });

  it('20. A short: DIRECTION: Short, TP prices below the entry with + percentages, SL prices above with -.', () => {
    const shortLevels: SignalLevels = {
      ...sampleLevels,
      tp1: 0.9518,
      tp2: 0.9324,
      sl1: 0.9809,
      sl2: 0.9906,
    };

    const signal: Pick<
      TraderSignalRecord,
      'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable' | 'managed'
    > = {
      symbol: 'XRPUSDT',
      side: 'short',
      entryPrice: 0.9712,
      entryT: Date.UTC(2026, 10, 17, 16, 0),
      timeStopAt: timeStopNov18,
      levels: shortLevels,
      reasons: sampleReasons,
      postable: 'normal',
      managed: null,
    };

    const text = recordOutput(formatSignalMessage({ signal, rule: CONTROL, lateMinutes: 0, maxChars: 4096 }));
    expect(text).toContain('DIRECTION: 🔴 Short');
    expect(text).toContain('🎯 TP1 (not traded): 0.9518 (+2.00%)');
    expect(text).toContain('🎯 TP2 (not traded): 0.9324 (+4.00%)');
    expect(text).toContain('🛑 SL1 (not traded): 0.9809 (-1.00%)');
    expect(text).toContain('🛑 SL2 (not traded): 0.9906 (-2.00%)');
    expect(text).toContain('⏰ Exit: 2026-11-18 08:00 UTC (time stop)');
  });

  it("21. Late, without levels, floored, without reasons, without a time stop: each variant's exact differing lines.", () => {
    const base: Pick<
      TraderSignalRecord,
      'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable' | 'managed'
    > = {
      symbol: 'XRPUSDT',
      side: 'long',
      entryPrice: 0.9712,
      entryT: Date.UTC(2026, 10, 17, 16, 0),
      timeStopAt: timeStopNov18,
      levels: sampleLevels,
      reasons: sampleReasons,
      postable: 'normal',
      managed: null,
    };

    // Late variant
    const lateText = recordOutput(
      formatSignalMessage({
        signal: { ...base, postable: 'late' },
        rule: CONTROL,
        lateMinutes: 12,
        maxChars: 4096,
      })
    );
    expect(lateText.startsWith('⏳ LATE: entry was 12 min ago\n\n🔔 SIGNAL')).toBe(true);

    // Without levels
    const noLevelsText = recordOutput(
      formatSignalMessage({
        signal: { ...base, levels: null },
        rule: CONTROL,
        lateMinutes: 0,
        maxChars: 4096,
      })
    );
    expect(noLevelsText).toContain('Levels: unavailable (the bars could not be read)');
    expect(noLevelsText).not.toContain('TP1');

    // Floored
    const flooredText = recordOutput(
      formatSignalMessage({
        signal: {
          ...base,
          levels: { ...sampleLevels, flooredOrCapped: true },
        },
        rule: CONTROL,
        lateMinutes: 0,
        maxChars: 4096,
      })
    );
    expect(flooredText).toContain('🛑 SL2 (not traded): 0.9518 (-2.00%) (floor)');

    // Without reasons
    const noReasonsText = recordOutput(
      formatSignalMessage({
        signal: { ...base, reasons: null },
        rule: CONTROL,
        lateMinutes: 0,
        maxChars: 4096,
      })
    );
    expect(noReasonsText).toContain('Reason\n- (no reason recorded)');

    // Without time stop
    const noTimeStopText = recordOutput(
      formatSignalMessage({
        signal: { ...base, timeStopAt: null },
        rule: CONTROL,
        lateMinutes: 0,
        maxChars: 4096,
      })
    );
    expect(noTimeStopText).toContain('⏰ Exit: time stop not set');
  });

  it('22. maxChars too small: reason lines are dropped from the end, the first reason stays, and the result is never longer than maxChars.', () => {
    const multiReasons: SignalReasons = {
      lines: [
        'First reason line which is preserved',
        'Second reason line to be dropped first',
        'Third reason line to be dropped first',
      ],
      source: 'recomputed',
      parityOk: true,
      dScore: 0,
    };

    const signal: Pick<
      TraderSignalRecord,
      'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable' | 'managed'
    > = {
      symbol: 'XRPUSDT',
      side: 'long',
      entryPrice: 0.9712,
      entryT: Date.UTC(2026, 10, 17, 16, 0),
      timeStopAt: timeStopNov18,
      levels: sampleLevels,
      reasons: multiReasons,
      postable: 'normal',
      managed: null,
    };

    // Normal full length
    const full = formatSignalMessage({ signal, rule: CONTROL, lateMinutes: 0, maxChars: 4096 });
    // Cut maxChars so that dropping line 3 and 2 is needed
    const smallerMax = full.length - 50;
    const cutOutput = recordOutput(formatSignalMessage({ signal, rule: CONTROL, lateMinutes: 0, maxChars: smallerMax }));
    expect(cutOutput.length).toBeLessThanOrEqual(smallerMax);
    expect(cutOutput).not.toContain('Third reason line to be dropped first');

    // Tighter maxChars where even first reason line must be cut with ...
    const tightMax = full.length - 95;
    const veryCut = recordOutput(formatSignalMessage({ signal, rule: CONTROL, lateMinutes: 0, maxChars: tightMax }));
    expect(veryCut.length).toBeLessThanOrEqual(tightMax);
    // The cut keeps as much of the first reason as fits: not one character is given away.
    expect(veryCut.length).toBe(tightMax);
    expect(veryCut).toContain('- First reason line w...');
    expect(veryCut).toContain('First reason');
    expect(veryCut).toContain('...');
  });

  it('23. A reason holding &, <, > and a quote is printed unchanged.', () => {
    const specialReason: SignalReasons = {
      lines: ['SMA & EMA < 50 > 20 "bullish" and \'tight\''],
      source: 'recomputed',
      parityOk: true,
      dScore: 0,
    };

    const signal: Pick<
      TraderSignalRecord,
      'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable' | 'managed'
    > = {
      symbol: 'XRPUSDT',
      side: 'long',
      entryPrice: 0.9712,
      entryT: Date.UTC(2026, 10, 17, 16, 0),
      timeStopAt: timeStopNov18,
      levels: sampleLevels,
      reasons: specialReason,
      postable: 'normal',
      managed: null,
    };

    const text = recordOutput(formatSignalMessage({ signal, rule: CONTROL, lateMinutes: 0, maxChars: 4096 }));
    expect(text).toContain('- SMA & EMA < 50 > 20 "bullish" and \'tight\'');
  });

  it('24. formatTouchMessage: a target alone, a stop alone, both in one bar with the ambiguity line, exact strings.', () => {
    const signal: Pick<TraderSignalRecord, 'symbol' | 'side' | 'entryPrice' | 'levels' | 'timeStopAt'> = {
      symbol: 'XRPUSDT',
      side: 'long',
      entryPrice: 0.9712,
      levels: sampleLevels,
      timeStopAt: Date.UTC(2026, 10, 18, 16, 0),
    };

    const at = Date.UTC(2026, 10, 17, 19, 14);

    // Target alone
    const targetAlone = recordOutput(
      formatTouchMessage({
        signal,
        rule: CONTROL,
        newlyTouched: ['tp1'],
        touches: { tp1T: at, tp2T: null, sl1T: null, sl2T: null, ambiguous: [] },
        at,
      })
    );
    const expectedTargetAlone =
      'RULE: CONTROL\n' +
      'XRP/USDT Long, entry 0.9712\n' +
      '🎯 TP1 touched: 0.9906 (+2.00%) at 2026-11-17 19:14 UTC\n' +
      'Not traded, still open, exits 2026-11-18 16:00 UTC';
    expect(targetAlone).toBe(expectedTargetAlone);

    // Stop alone
    const stopAlone = recordOutput(
      formatTouchMessage({
        signal,
        rule: CONTROL,
        newlyTouched: ['sl1'],
        touches: { tp1T: null, tp2T: null, sl1T: at, sl2T: null, ambiguous: [] },
        at,
      })
    );
    const expectedStopAlone =
      'RULE: CONTROL\n' +
      'XRP/USDT Long, entry 0.9712\n' +
      '🛑 SL1 touched: 0.9615 (-1.00%) at 2026-11-17 19:14 UTC\n' +
      'Not traded, still open, exits 2026-11-18 16:00 UTC';
    expect(stopAlone).toBe(expectedStopAlone);

    // Both in one bar (ambiguous)
    const bothAmbiguous = recordOutput(
      formatTouchMessage({
        signal,
        rule: CONTROL,
        newlyTouched: ['sl1', 'tp1'],
        touches: { tp1T: at, tp2T: null, sl1T: at, sl2T: null, ambiguous: ['sl1', 'tp1'] },
        at,
      })
    );
    const expectedBoth =
      'RULE: CONTROL\n' +
      'XRP/USDT Long, entry 0.9712\n' +
      '🛑 SL1 touched: 0.9615 (-1.00%) at 2026-11-17 19:14 UTC\n' +
      '🎯 TP1 touched: 0.9906 (+2.00%) at 2026-11-17 19:14 UTC\n' +
      'TP and SL touched in the same minute, order unknown.\n' +
      'Not traded, still open, exits 2026-11-18 16:00 UTC';
    expect(bothAmbiguous).toBe(expectedBoth);

    // Two levels touched in different minutes and reported in one message: each line has its own time.
    const twoTimes = recordOutput(
      formatTouchMessage({
        signal,
        rule: CONTROL,
        newlyTouched: ['tp1', 'tp2'],
        touches: {
          tp1T: Date.UTC(2026, 10, 17, 19, 14),
          tp2T: Date.UTC(2026, 10, 17, 20, 3),
          sl1T: null,
          sl2T: null,
          ambiguous: [],
        },
        at: Date.UTC(2026, 10, 17, 19, 14),
      })
    );
    expect(twoTimes).toBe(
      'RULE: CONTROL\n' +
        'XRP/USDT Long, entry 0.9712\n' +
        '🎯 TP1 touched: 0.9906 (+2.00%) at 2026-11-17 19:14 UTC\n' +
        '🎯 TP2 touched: 1.0100 (+4.00%) at 2026-11-17 20:03 UTC\n' +
        'Not traded, still open, exits 2026-11-18 16:00 UTC'
    );

    // A level whose own time is missing falls back to `at`.
    const fallback = recordOutput(
      formatTouchMessage({
        signal,
        rule: CONTROL,
        newlyTouched: ['tp1'],
        touches: { tp1T: null, tp2T: null, sl1T: null, sl2T: null, ambiguous: [] },
        at: Date.UTC(2026, 10, 17, 21, 30),
      })
    );
    expect(fallback).toContain('🎯 TP1 touched: 0.9906 (+2.00%) at 2026-11-17 21:30 UTC');
  });

  it('24b. formatTouchMessage for a short: the heading reads Short and a stop sits above the entry.', () => {
    const shortLevels: SignalLevels = {
      ...sampleLevels,
      tp1: 0.9518,
      tp2: 0.9324,
      sl1: 0.9809,
      sl2: 0.9906,
    };
    const text = recordOutput(
      formatTouchMessage({
        signal: { symbol: 'XRPUSDT', side: 'short', entryPrice: 0.9712, levels: shortLevels, timeStopAt: null },
        rule: CONTROL,
        newlyTouched: ['sl1', 'sl2'],
        touches: {
          tp1T: null,
          tp2T: null,
          sl1T: Date.UTC(2026, 10, 17, 19, 14),
          sl2T: Date.UTC(2026, 10, 17, 19, 14),
          ambiguous: [],
        },
        at: Date.UTC(2026, 10, 17, 19, 14),
      })
    );
    expect(text).toBe(
      'RULE: CONTROL\n' +
        'XRP/USDT Short, entry 0.9712\n' +
        '🛑 SL1 touched: 0.9809 (-1.00%) at 2026-11-17 19:14 UTC\n' +
        '🛑 SL2 touched: 0.9906 (-2.00%) at 2026-11-17 19:14 UTC\n' +
        'Not traded, still open'
    );
  });

  it('25. formatDemoEntryMessage with a gap and with a null gap.', () => {
    const signal: Pick<TraderSignalRecord, 'symbol' | 'side' | 'entryPrice'> = {
      symbol: 'XRPUSDT',
      side: 'long',
      entryPrice: 0.9712,
    };

    const withGap = recordOutput(
      formatDemoEntryMessage({
        signal,
        rule: CONTROL,
        demoAvg: 0.9715,
        gapBps: 3.1,
      })
    );
    expect(withGap).toBe(
      'RULE: CONTROL\n' +
      'XRP/USDT Long, entry 0.9712\n' +
      '🧪 Demo fill: 0.9715, 3.1 bps worse than paper'
    );

    const withNullGap = recordOutput(
      formatDemoEntryMessage({
        signal,
        rule: CONTROL,
        demoAvg: 0.9715,
        gapBps: null,
      })
    );
    expect(withNullGap).toBe(
      'RULE: CONTROL\n' +
      'XRP/USDT Long, entry 0.9712\n' +
      '🧪 Demo fill: 0.9715'
    );
  });

  it('26. formatCloseMessage: the example above character for character, the variant without a demo exit, the variant with no level touched, the variant with an ambiguous level.', () => {
    const signal: Pick<
      TraderSignalRecord,
      'symbol' | 'side' | 'entryPrice' | 'levels' | 'touches' | 'closed' | 'demo'
    > = {
      symbol: 'XRPUSDT',
      side: 'long',
      entryPrice: 0.9712,
      levels: sampleLevels,
      touches: {
        tp1T: Date.UTC(2026, 10, 17, 19, 14),
        tp2T: null,
        sl1T: Date.UTC(2026, 10, 17, 23, 2),
        sl2T: null,
        ambiguous: [],
      },
      closed: {
        exitT: Date.UTC(2026, 10, 18, 8, 0),
        exitPrice: 0.9788,
        exitReason: 'time stop reached',
        realisedPnl: 0.05,
        grossPct: 0.0078,
        exitKind: null,
      },
      demo: {
        entryAvg: 0.9715,
        exitAvg: 0.9786,
      },
    };

    const record: SignalRecord = {
      closed: 3,
      firstTarget: 2,
      firstStop: 1,
      firstNeither: 0,
      touched: { tp1: 2, tp2: 0, sl1: 1, sl2: 0 },
      meanGrossPct: 0.0021,
    };

    const expectedFull =
      'RULE: CONTROL\n' +
      'XRP/USDT Long, entry 0.9712\n' +
      '✅ CLOSED at 0.9788 on 2026-11-18 08:00 UTC\n' +
      'Exit reason: time stop reached\n' +
      'Result: +0.78% before costs, +0.05 USDT net of fees and funding\n' +
      '🧪 Demo exit: 0.9786\n' +
      'Levels touched: TP1 19:14, SL1 23:02\n' +
      '📊 Record: 3 closed, mean +0.21% before costs. First touch TP1 2, SL1 1, neither 0.';

    const actualFull = recordOutput(formatCloseMessage({ signal, rule: CONTROL, record }));
    expect(actualFull).toBe(expectedFull);

    // Variant without demo exit
    const noDemoSignal = {
      ...signal,
      demo: { entryAvg: 0.9715, exitAvg: null },
    };
    const noDemoText = recordOutput(formatCloseMessage({ signal: noDemoSignal, rule: CONTROL, record }));
    expect(noDemoText).not.toContain('Demo exit:');

    // Variant with no level touched
    const noTouchSignal = {
      ...signal,
      touches: { tp1T: null, tp2T: null, sl1T: null, sl2T: null, ambiguous: [] },
    };
    const noTouchText = recordOutput(formatCloseMessage({ signal: noTouchSignal, rule: CONTROL, record }));
    expect(noTouchText).toContain('Levels touched: none');

    // Variant with ambiguous level
    const ambiguousSignal = {
      ...signal,
      touches: {
        tp1T: Date.UTC(2026, 10, 17, 19, 14),
        tp2T: null,
        sl1T: Date.UTC(2026, 10, 17, 19, 14),
        sl2T: null,
        ambiguous: ['sl1' as const, 'tp1' as const],
      },
    };
    const ambiguousText = recordOutput(formatCloseMessage({ signal: ambiguousSignal, rule: CONTROL, record }));
    expect(ambiguousText).toContain('Levels touched: SL1 19:14 (order unknown), TP1 19:14 (order unknown)');

    // Two levels at different times are listed in time order, whatever their kind.
    const laterStopSignal = {
      ...signal,
      touches: {
        tp1T: Date.UTC(2026, 10, 17, 23, 2),
        tp2T: Date.UTC(2026, 10, 18, 1, 30),
        sl1T: Date.UTC(2026, 10, 17, 19, 14),
        sl2T: null,
        ambiguous: [],
      },
    };
    const laterStopText = recordOutput(formatCloseMessage({ signal: laterStopSignal, rule: CONTROL, record }));
    expect(laterStopText).toContain('Levels touched: SL1 19:14, TP1 23:02, TP2 01:30');
  });

  it('26b. Signed figures: a loss carries a minus, a value that rounds to zero carries no sign, a missing mean reads n/a.', () => {
    const base: Pick<
      TraderSignalRecord,
      'symbol' | 'side' | 'entryPrice' | 'levels' | 'touches' | 'closed' | 'demo'
    > = {
      symbol: 'XRPUSDT',
      side: 'short',
      entryPrice: 0.9712,
      levels: sampleLevels,
      touches: { tp1T: null, tp2T: null, sl1T: null, sl2T: null, ambiguous: [] },
      closed: {
        exitT: Date.UTC(2026, 10, 18, 8, 0),
        exitPrice: 0.9788,
        exitReason: '',
        realisedPnl: -1.234,
        grossPct: -0.0078,
        exitKind: null,
      },
      demo: { entryAvg: null, exitAvg: 0 },
    };
    const emptyRecord: SignalRecord = {
      closed: 0,
      firstTarget: 0,
      firstStop: 0,
      firstNeither: 0,
      touched: { tp1: 0, tp2: 0, sl1: 0, sl2: 0 },
      meanGrossPct: null,
    };

    const loss = recordOutput(formatCloseMessage({ signal: base, rule: CONTROL, record: emptyRecord }));
    expect(loss.split('\n')).toEqual([
      'RULE: CONTROL',
      'XRP/USDT Short, entry 0.9712',
      '❌ CLOSED at 0.9788 on 2026-11-18 08:00 UTC',
      'Exit reason: not recorded',
      'Result: -0.78% before costs, -1.23 USDT net of fees and funding',
      'Levels touched: none',
      '📊 Record: 0 closed, mean n/a before costs. First touch TP1 0, SL1 0, neither 0.',
    ]);

    const flat = recordOutput(
      formatCloseMessage({
        signal: {
          ...base,
          closed: { ...base.closed!, realisedPnl: -0.004, grossPct: -0.00004 },
        },
        rule: CONTROL,
        record: { ...emptyRecord, meanGrossPct: 0 },
      })
    );
    expect(flat).toContain('Result: 0.00% before costs, 0.00 USDT net of fees and funding');
    expect(flat).toContain('📊 Record: 0 closed, mean 0.00% before costs. First touch TP1 0, SL1 0, neither 0.');

    // An unmeasured close: its result reads n/a with the neutral icon, never a fabricated 0.00.
    const unknown = recordOutput(
      formatCloseMessage({
        signal: { ...base, closed: { ...base.closed!, realisedPnl: null, grossPct: null } },
        rule: CONTROL,
        record: emptyRecord,
      })
    );
    expect(unknown.split('\n')).toEqual([
      'RULE: CONTROL',
      'XRP/USDT Short, entry 0.9712',
      '➖ CLOSED at 0.9788 on 2026-11-18 08:00 UTC',
      'Exit reason: not recorded',
      'Result: n/a before costs, n/a net of fees and funding',
      'Levels touched: none',
      '📊 Record: 0 closed, mean n/a before costs. First touch TP1 0, SL1 0, neither 0.',
    ]);

    const entry = { symbol: 'XRPUSDT', side: 'short' as const, entryPrice: 0.9712 };
    expect(recordOutput(formatDemoEntryMessage({ signal: entry, rule: CONTROL, demoAvg: 0.9709, gapBps: -3.1 }))).toBe(
      'RULE: CONTROL\nXRP/USDT Short, entry 0.9712\n🧪 Demo fill: 0.9709, 3.1 bps better than paper'
    );
    expect(recordOutput(formatDemoEntryMessage({ signal: entry, rule: CONTROL, demoAvg: 0.9712, gapBps: -0.04 }))).toContain(
      '🧪 Demo fill: 0.9712, same as paper'
    );
    expect(recordOutput(formatDemoEntryMessage({ signal: entry, rule: CONTROL, demoAvg: 0.9712, gapBps: 0 }))).toContain(
      '🧪 Demo fill: 0.9712, same as paper'
    );
  });

  it('27. formatLegendMessage equals the text above exactly. formatTestMessage starts with TEST, not a signal.', () => {
    const expectedLegend = [
      "LEGEND",
      "",
      "Each SIGNAL is an entry by one of eleven paper rules on a Binance USDT-M perpetual, named in its RULE line.",
      "CONTROL: v8 score of the closed 4h bar above +28 (Long) or below -28 (Short). Market entry, exit after 16h. TP and SL are not traded.",
      "P1-A: v8 trend reading of the closed 4h bar in the coin's top 10% of the last 180 days and above 0 (Long), or bottom 10% and below 0 (Short). Market entry, exit after 16h. TP and SL are not traded.",
      "T80-DYN: v8 trend reading of the closed 4h bar in the coin's top 20% of the last 180 days and above 0 (Long), or bottom 20% and below 0 (Short). Limit entry, real stop, exits when the trend fades or after 24h. TP is not traded.",
      "PC90-DYN: v8 price composite (trend, momentum, volume, volatility) of the closed 4h bar in the coin's top 10% of the last 180 days and above 0 (Long), or bottom 10% and below 0 (Short). Limit entry, real stop, exits when the composite fades or after 24h. TP is not traded.",
      "MT90-DYN: v8 trend reading of the closed 4h bar in the coin's top 10% of the last 180 days and above 0 (Long), or bottom 10% and below 0 (Short), with momentum above (Long) or below (Short) its 180-day median. Limit entry, real stop, exits when the trend fades or after 24h. TP is not traded.",
      "STF-DYN: SuperTrend (10, 3) of the closed 4h bar turns up with the v8 trend reading above 0 (Long), or turns down with it below 0 (Short). Limit entry, real stop, exits when SuperTrend turns back or after 24h. TP is not traded.",
      "T80-TRAIL: v8 trend reading of the closed 4h bar in the coin's top 20% of the last 180 days and above 0 (Long), or bottom 20% and below 0 (Short). Limit entry, real stop that trails 2u behind the best price from 2u in favour, exits when the trend fades or after 24h. TP is not traded.",
      "T80-EP: v8 trend reading of the closed 4h bar in the coin's top 20% of the last 180 days and above 0 (Long), or bottom 20% and below 0 (Short). Only the first signal of an episode is taken. Limit entry, real stop, exits when the trend fades or after 24h. TP is not traded.",
      "T80-X: v8 trend reading of the closed 4h bar in the coin's top 20% of the last 180 days and above 0 (Long), or bottom 20% and below 0 (Short). Only the first signal of an episode is taken. Limit entry, real stop that trails 2u behind the best price from 2u in favour, exits when the trend fades or after 24h. TP is not traded.",
      "The dynamic rules in detail: a post-only limit entry at the bar's close or the touch (the better price), then market if the limit is rejected or unfilled after 15 minutes. The real stop is 2u from the fill (0.5% to 25%) and closes at market. Exit at a 4h close, within 24 hours, by a limit at the touch (market after 15 minutes): rules that rank a reading leave when it is back inside its exit percentile (T80-DYN, T80-TRAIL, T80-EP and T80-X the 60th for a Long and the 40th for a Short, PC90-DYN and MT90-DYN the 70th and the 30th) or has crossed 0, STF-DYN when SuperTrend has turned against the position.",
      "T80-TRAIL and T80-X trail their stop: from 2u in favour it follows the best price 2u behind, only ever tightened.",
      "PC90-TP and T80-EP-TP are PC90-DYN and T80-EP with a take-profit at the stop's distance from the fill, closed at market.",
      "T80-EP and T80-X take a signal only after the reading was back inside its 60th or 40th percentile (or across 0).",
      "Levels: u is the coin's median 4h true range over the last 1000 bars. TP1 2u, TP2 4u, SL1 1u, SL2 2u. TP1 and TP2 are not traded, nor are SL1 and SL2 of CONTROL and P1-A. The stop of a dynamic rule is its SL2.",
      "Each rule holds at most one position per coin. Different rules can hold the same coin, also in opposite directions.",
      "Entry Price is the paper fill. Only CONTROL is repeated on the first demo account.",
      "Replies report the levels touched and the close, with the rule's running record.",
      "Lines with a lightning bolt come from the follower's own demo account (PC90-DYN, MT90-DYN, STF-DYN, T80-X): leverage, margin, liquidation and result as a % of margin.",
    ].join('\n');

    const legend = recordOutput(formatLegendMessage());
    expect(legend).toBe(expectedLegend);

    const nowMs = Date.UTC(2026, 10, 17, 16, 0);
    const testMsg = recordOutput(formatTestMessage(nowMs));
    expect(testMsg.split('\n')[0]).toMatch(/^TEST, not a signal \(\d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC\)$/);
    expect(testMsg).toContain('TEST, not a signal (2026-11-17 16:00 UTC)');
    // The sample is a signal of the control rule, and says so.
    expect(testMsg.split('\n').slice(2, 5)).toEqual(['🔔 SIGNAL', '', 'RULE: CONTROL']);
    expect(testMsg).not.toContain('P1-A');
    expect(testMsg).not.toContain('T80-DYN');
  });

  it('29. The six rules: books and rule ids are the engine`s, only the control is mirrored on the demo venue, t80d, pc90d, mt90d and stfd are managed and carry their exit words, each has its own description.', () => {
    // The six rules of engine versions 1 to 7, unchanged.
    expect(SIGNAL_RULES.slice(0, 6)).toEqual([
      {
        book: 'control',
        ruleId: 'control-v8-perp-4h',
        tag: 'CONTROL',
        description: describeControlRule(CONTROL_RULE),
        reasonFocus: 'composite',
        mirrored: true,
        managed: false,
        exit: null,
      },
      {
        book: 'p1a',
        ruleId: 'p1a-trend-tail-perp-4h',
        tag: 'P1-A',
        description: describeTailRule(P1A_RULE),
        reasonFocus: 'trend',
        mirrored: false,
        managed: false,
        exit: null,
      },
      {
        book: 't80d',
        ruleId: 't80d-trend-tail-managed-perp-4h',
        tag: 'T80-DYN',
        description: describeTailRule(T80D_RULE),
        reasonFocus: 'trend',
        mirrored: false,
        managed: true,
        exit: { reading: 'trend reading', upperPct: 60, lowerPct: 40 },
      },
      {
        book: 'pc90d',
        ruleId: 'pc90d-price4-tail-managed-perp-4h',
        tag: 'PC90-DYN',
        description: describeTailRule(PC90D_RULE),
        reasonFocus: 'price4',
        mirrored: false,
        managed: true,
        exit: { reading: 'price composite', upperPct: 70, lowerPct: 30 },
      },
      {
        book: 'mt90d',
        ruleId: 'mt90d-trend-momentum-gate-managed-perp-4h',
        tag: 'MT90-DYN',
        description: describeTailRule(MT90D_RULE),
        reasonFocus: 'trend',
        mirrored: false,
        managed: true,
        exit: { reading: 'trend reading', upperPct: 70, lowerPct: 30 },
      },
      {
        book: 'stfd',
        ruleId: 'stfd-supertrend-flip-managed-perp-4h',
        tag: 'STF-DYN',
        description: describeFlipRule(STFD_RULE),
        reasonFocus: 'trend',
        mirrored: false,
        managed: true,
        exit: { direction: 'SuperTrend' },
      },
    ]);
    expect([STFD.book, STFD.ruleId]).toEqual([STFD_RULE.book, STFD_RULE.ruleId]);
    expect(signalRuleOf({ book: 'stfd', ruleId: 'stfd-supertrend-flip-managed-perp-4h' })).toBe(STFD);
    expect(signalRuleOf({ book: 'stf', ruleId: 'stf-supertrend-flip-perp-4h' }).tag).toBe('stf-supertrend-flip-perp-4h');
    expect([PC90D.book, PC90D.ruleId]).toEqual([PC90D_RULE.book, PC90D_RULE.ruleId]);
    expect([MT90D.book, MT90D.ruleId]).toEqual([MT90D_RULE.book, MT90D_RULE.ruleId]);
    expect(new Set(SIGNAL_RULES.map((r) => r.tag)).size).toBe(11);
    expect(new Set(SIGNAL_RULES.map((r) => r.description)).size).toBe(11);
    expect([T80D.book, T80D.ruleId]).toEqual([T80D_RULE.book, T80D_RULE.ruleId]);
    expect(SIGNAL_RULES.filter((r) => r.managed).map((r) => r.book)).toEqual(['t80d', 'pc90d', 'mt90d', 'stfd', 't80t', 't80e', 't80x', 'pc90p', 't80ep']);
    expect([CONTROL.book, CONTROL.ruleId]).toEqual([CONTROL_RULE.book, CONTROL_RULE.ruleId]);
    expect([P1A.book, P1A.ruleId]).toEqual([P1A_RULE.book, P1A_RULE.ruleId]);
    expect(SIGNAL_RULES.filter((r) => r.mirrored).map((r) => r.book)).toEqual([DEMO_BOOK]);

    // A signal belongs to the rule of its BOOK, whatever rule id the row carries.
    expect(signalRuleOf({ book: 'control', ruleId: 'control-v8-perp-4h' })).toBe(CONTROL);
    expect(signalRuleOf({ book: 'p1a', ruleId: 'p1a-trend-tail-perp-4h' })).toBe(P1A);
    expect(signalRuleOf({ book: 'p1a', ruleId: 'control-v8-perp-4h' })).toBe(P1A);
    expect(signalRuleOf({ book: 't80d', ruleId: 't80d-trend-tail-managed-perp-4h' })).toBe(T80D);
    expect(signalRuleOf({ book: 'pc90d', ruleId: 'pc90d-price4-tail-managed-perp-4h' })).toBe(PC90D);
    // The static twins post nothing: their rows would read as an unknown book.
    expect(signalRuleOf({ book: 'pc90', ruleId: 'pc90-price4-tail-perp-4h' }).tag).toBe('pc90-price4-tail-perp-4h');
    expect(SIGNAL_RULES.some((r) => r.book === 'pc90' || r.book === 't80' || r.book === 'mt90' || r.book === 'stf')).toBe(false);
    expect(signalRuleOf({ book: 'mt90d', ruleId: 'mt90d-trend-momentum-gate-managed-perp-4h' })).toBe(MT90D);
    // A book no rule here trades: named by its rule id, never mirrored, fallback description.
    expect(signalRuleOf({ book: 'manual', ruleId: 'some-rule' })).toEqual({
      book: 'manual',
      ruleId: 'some-rule',
      tag: 'some-rule',
      description: 'Paper rule some-rule.',
      reasonFocus: 'composite',
      mirrored: false,
      managed: false,
      exit: null,
    });

    // Engine version 8: the three T80 books post with their own tags, managed, not mirrored.
    expect(SIGNAL_RULES.slice(6)).toEqual([
      {
        book: 't80t',
        ruleId: 't80t-trend-tail-trail-perp-4h',
        tag: 'T80-TRAIL',
        description: "v8 trend reading of the closed 4h bar in the coin's top 20% of the last 180 days and above 0 (Long), or bottom 20% and below 0 (Short). Limit entry, real stop that trails 2u behind the best price from 2u in favour, exits when the trend fades or after 24h. TP is not traded.",
        reasonFocus: 'trend',
        mirrored: false,
        managed: true,
        exit: { reading: 'trend reading', upperPct: 60, lowerPct: 40 },
      },
      {
        book: 't80e',
        ruleId: 't80e-trend-tail-episode-perp-4h',
        tag: 'T80-EP',
        description: "v8 trend reading of the closed 4h bar in the coin's top 20% of the last 180 days and above 0 (Long), or bottom 20% and below 0 (Short). Only the first signal of an episode is taken. Limit entry, real stop, exits when the trend fades or after 24h. TP is not traded.",
        reasonFocus: 'trend',
        mirrored: false,
        managed: true,
        exit: { reading: 'trend reading', upperPct: 60, lowerPct: 40 },
      },
      {
        book: 't80x',
        ruleId: 't80x-trend-tail-trail-episode-perp-4h',
        tag: 'T80-X',
        description: "v8 trend reading of the closed 4h bar in the coin's top 20% of the last 180 days and above 0 (Long), or bottom 20% and below 0 (Short). Only the first signal of an episode is taken. Limit entry, real stop that trails 2u behind the best price from 2u in favour, exits when the trend fades or after 24h. TP is not traded.",
        reasonFocus: 'trend',
        mirrored: false,
        managed: true,
        exit: { reading: 'trend reading', upperPct: 60, lowerPct: 40 },
      },
      // Engine version 9: the take-profit twins of pc90d and t80e.
      {
        book: 'pc90p',
        ruleId: 'pc90p-price4-tail-managed-target-perp-4h',
        tag: 'PC90-TP',
        description: "v8 price composite (trend, momentum, volume, volatility) of the closed 4h bar in the coin's top 10% of the last 180 days and above 0 (Long), or bottom 10% and below 0 (Short). Limit entry, real stop, real take-profit at the stop's distance, exits when the composite fades or after 24h.",
        reasonFocus: 'price4',
        mirrored: false,
        managed: true,
        exit: { reading: 'price composite', upperPct: 70, lowerPct: 30 },
      },
      {
        book: 't80ep',
        ruleId: 't80ep-trend-tail-episode-target-perp-4h',
        tag: 'T80-EP-TP',
        description: "v8 trend reading of the closed 4h bar in the coin's top 20% of the last 180 days and above 0 (Long), or bottom 20% and below 0 (Short). Only the first signal of an episode is taken. Limit entry, real stop, real take-profit at the stop's distance, exits when the trend fades or after 24h.",
        reasonFocus: 'trend',
        mirrored: false,
        managed: true,
        exit: { reading: 'trend reading', upperPct: 60, lowerPct: 40 },
      },
    ]);
  });

  it('30. A signal of P1-A, character for character: its RULE line and DESCRIPTION line, and the replies carry its tag.', () => {
    const signal: Pick<
      TraderSignalRecord,
      'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable' | 'managed' | 'touches' | 'closed' | 'demo'
    > = {
      symbol: 'XRPUSDT',
      side: 'long',
      entryPrice: 0.9712,
      entryT: Date.UTC(2026, 10, 17, 16, 0),
      timeStopAt: timeStopNov18,
      levels: sampleLevels,
      reasons: {
        lines: ['v8 trend on perp 4h bars 71.20 above its 180-day 90th percentile 63.41', 'Price above SMA50 & SMA200, golden cross'],
        source: 'recomputed',
        parityOk: true,
        dScore: 0,
      },
      postable: 'normal',
      managed: null,
      touches: { tp1T: null, tp2T: null, sl1T: null, sl2T: null, ambiguous: [] },
      closed: {
        exitT: Date.UTC(2026, 10, 18, 8, 0),
        exitPrice: 0.9788,
        exitReason: 'time stop reached',
        realisedPnl: 0.05,
        grossPct: 0.0078,
        exitKind: null,
      },
      demo: { entryAvg: null, exitAvg: null },
    };

    expect(recordOutput(formatSignalMessage({ signal, rule: P1A, lateMinutes: 0, maxChars: 4096 }))).toBe(
      '🔔 SIGNAL\n\n' +
        'RULE: P1-A\n' +
        `DESCRIPTION: ${P1A.description}\n` +
        'PAIR: XRP/USDT\n' +
        'DIRECTION: 🟢 Long\n' +
        'Entry Price: 0.9712\n' +
        '🎯 TP1 (not traded): 0.9906 (+2.00%)\n' +
        '🎯 TP2 (not traded): 1.0100 (+4.00%)\n' +
        '🛑 SL1 (not traded): 0.9615 (-1.00%)\n' +
        '🛑 SL2 (not traded): 0.9518 (-2.00%)\n' +
        '⏰ Exit: 2026-11-18 08:00 UTC (time stop)\n\n' +
        'Reason\n' +
        '- v8 trend on perp 4h bars 71.20 above its 180-day 90th percentile 63.41\n' +
        '- Price above SMA50 & SMA200, golden cross'
    );

    // A late one keeps its first line, and a cut message keeps the rule's tag and description.
    const late = recordOutput(formatSignalMessage({ signal: { ...signal, postable: 'late' }, rule: P1A, lateMinutes: 7, maxChars: 4096 }));
    expect(late.split('\n').slice(0, 5)).toEqual(['⏳ LATE: entry was 7 min ago', '', '🔔 SIGNAL', '', 'RULE: P1-A']);
    const cut = recordOutput(formatSignalMessage({ signal, rule: P1A, lateMinutes: 0, maxChars: 450 }));
    expect(cut.length).toBeLessThanOrEqual(450);
    expect(cut).toContain('RULE: P1-A');
    expect(cut).toContain(`DESCRIPTION: ${P1A.description}`);

    const at = Date.UTC(2026, 10, 17, 19, 14);
    expect(
      recordOutput(
        formatTouchMessage({
          signal,
          rule: P1A,
          newlyTouched: ['tp1'],
          touches: { tp1T: at, tp2T: null, sl1T: null, sl2T: null, ambiguous: [] },
          at,
        })
      ).split('\n')
    ).toEqual([
      'RULE: P1-A',
      'XRP/USDT Long, entry 0.9712',
      '🎯 TP1 touched: 0.9906 (+2.00%) at 2026-11-17 19:14 UTC',
      'Not traded, still open, exits 2026-11-18 08:00 UTC',
    ]);
    expect(recordOutput(formatDemoEntryMessage({ signal, rule: P1A, demoAvg: 0.9715, gapBps: 3.1 })).split('\n')[0]).toBe('RULE: P1-A');

    const record: SignalRecord = {
      closed: 4,
      firstTarget: 1,
      firstStop: 2,
      firstNeither: 1,
      touched: { tp1: 1, tp2: 0, sl1: 2, sl2: 1 },
      meanGrossPct: -0.0012,
    };
    expect(recordOutput(formatCloseMessage({ signal, rule: P1A, record })).split('\n')).toEqual([
      'RULE: P1-A',
      'XRP/USDT Long, entry 0.9712',
      '✅ CLOSED at 0.9788 on 2026-11-18 08:00 UTC',
      'Exit reason: time stop reached',
      'Result: +0.78% before costs, +0.05 USDT net of fees and funding',
      'Levels touched: none',
      '📊 Record: 4 closed, mean -0.12% before costs. First touch TP1 1, SL1 2, neither 1.',
    ]);
  });

  const timeStopMax = Date.UTC(2026, 10, 18, 16, 0);
  const managedReasons: SignalReasons = {
    lines: [
      'v8 trend on perp 4h bars 71.20 above its 180-day 80th percentile 58.10',
      'Price above SMA50 & SMA200, golden cross',
    ],
    source: 'recomputed',
    parityOk: true,
    dScore: 0,
  };
  const managedSignal = (
    over: Partial<
      Pick<TraderSignalRecord, 'side' | 'managed' | 'levels' | 'timeStopAt'>
    > = {}
  ): Pick<
    TraderSignalRecord,
    'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable' | 'managed'
  > => ({
    symbol: 'XRPUSDT',
    side: 'long',
    entryPrice: 0.9712,
    entryT: Date.UTC(2026, 10, 17, 16, 0),
    timeStopAt: timeStopMax,
    levels: sampleLevels,
    reasons: managedReasons,
    postable: 'normal',
    managed: { stopPrice: 0.9518, entryKind: 'limit' },
    ...over,
  });

  it('31. A managed long with a limit fill, character for character: the entry suffix, the real stop, TP levels without overlay, no SL lines, the exit rule and DESCRIPTION line.', () => {
    const text = recordOutput(formatSignalMessage({ signal: managedSignal(), rule: T80D, lateMinutes: 0, maxChars: 4096 }));
    expect(text).toBe(
      '🔔 SIGNAL\n\n' +
        'RULE: T80-DYN\n' +
        `DESCRIPTION: ${T80D.description}\n` +
        'PAIR: XRP/USDT\n' +
        'DIRECTION: 🟢 Long\n' +
        'Entry Price: 0.9712 (limit fill)\n' +
        '🛑 Stop: 0.9518 (-2.00%)\n' +
        '🎯 TP1 (not traded): 0.9906 (+2.00%)\n' +
        '🎯 TP2 (not traded): 1.0100 (+4.00%)\n' +
        '⏰ Exit: at a 4h close when the trend reading falls below its 60th percentile or to 0, by 2026-11-18 16:00 UTC at the latest\n\n' +
        'Reason\n' +
        '- v8 trend on perp 4h bars 71.20 above its 180-day 80th percentile 58.10\n' +
        '- Price above SMA50 & SMA200, golden cross'
    );
    expect(text).not.toContain('SL1');
    expect(text).not.toContain('SL2');
    expect(text).not.toContain('Time stop');
    expect(text).not.toContain('Time limit');
    expect(text).not.toContain('(overlay)');
  });

  it('32. A managed short after a market fallback carries a - stop percent and its suffix. A re-entry, a plain market entry, a missing stop, missing levels and a missing time stop each read as specified.', () => {
    const shortLevels: SignalLevels = { ...sampleLevels, tp1: 0.9518, tp2: 0.9324, sl1: 0.9809, sl2: 0.9906 };
    const fallback = recordOutput(
      formatSignalMessage({
        signal: managedSignal({ side: 'short', levels: shortLevels, managed: { stopPrice: 0.9906, entryKind: 'fallback' } }),
        rule: T80D,
        lateMinutes: 0,
        maxChars: 4096,
      })
    );
    expect(fallback.split('\n').slice(2, 10)).toEqual([
      'RULE: T80-DYN',
      `DESCRIPTION: ${T80D.description}`,
      'PAIR: XRP/USDT',
      'DIRECTION: 🔴 Short',
      'Entry Price: 0.9712 (market, limit did not fill)',
      '🛑 Stop: 0.9906 (-2.00%)',
      '🎯 TP1 (not traded): 0.9518 (+2.00%)',
      '🎯 TP2 (not traded): 0.9324 (+4.00%)',
    ]);
    expect(fallback).toContain(
      '⏰ Exit: at a 4h close when the trend reading rises above its 40th percentile or to 0, by 2026-11-18 16:00 UTC at the latest\n\nReason\n'
    );

    const entryLine = (text: string) => text.split('\n').find((l) => l.startsWith('Entry Price'));
    const reentry = recordOutput(
      formatSignalMessage({
        signal: managedSignal({ managed: { stopPrice: 0.9518, entryKind: 'reentry' } }),
        rule: T80D,
        lateMinutes: 0,
        maxChars: 4096,
      })
    );
    expect(entryLine(reentry)).toBe('Entry Price: 0.9712 (market re-entry)');
    const plain = recordOutput(
      formatSignalMessage({
        signal: managedSignal({ managed: { stopPrice: 0.9518, entryKind: 'market' } }),
        rule: T80D,
        lateMinutes: 0,
        maxChars: 4096,
      })
    );
    expect(entryLine(plain)).toBe('Entry Price: 0.9712');

    const noStop = recordOutput(
      formatSignalMessage({
        signal: managedSignal({ managed: { stopPrice: null, entryKind: 'limit' } }),
        rule: T80D,
        lateMinutes: 0,
        maxChars: 4096,
      })
    );
    expect(noStop.split('\n').slice(6, 8)).toEqual(['Entry Price: 0.9712 (limit fill)', '🛑 Stop: not set']);

    // Without levels the real stop is still printed, the overlay lines are replaced by the usual notice.
    const noLevels = recordOutput(
      formatSignalMessage({ signal: managedSignal({ levels: null }), rule: T80D, lateMinutes: 0, maxChars: 4096 })
    );
    expect(noLevels.split('\n').slice(6, 9)).toEqual([
      'Entry Price: 0.9712 (limit fill)',
      '🛑 Stop: 0.9518 (-2.00%)',
      'Levels: unavailable (the bars could not be read)',
    ]);

    const noTimeStop = recordOutput(
      formatSignalMessage({ signal: managedSignal({ timeStopAt: null }), rule: T80D, lateMinutes: 0, maxChars: 4096 })
    );
    expect(noTimeStop).toContain(
      '⏰ Exit: at a 4h close when the trend reading falls below its 60th percentile or to 0, time limit not set\n\nReason\n'
    );

    // A cut message keeps the real stop, the exit rule and DESCRIPTION.
    const full = formatSignalMessage({ signal: managedSignal(), rule: T80D, lateMinutes: 0, maxChars: 4096 });
    const cut = recordOutput(formatSignalMessage({ signal: managedSignal(), rule: T80D, lateMinutes: 0, maxChars: full.length - 30 }));
    expect(cut.length).toBeLessThanOrEqual(full.length - 30);
    expect(cut).toContain('🛑 Stop: 0.9518 (-2.00%)');
    expect(cut).toContain(`DESCRIPTION: ${T80D.description}`);
  });

  it('33. A CONTROL or P1-A message is byte-identical whatever the managed field holds: the field changes nothing for a rule that is not managed.', () => {
    const base = managedSignal({ managed: null });
    const withManaged = managedSignal({ managed: { stopPrice: 0.9518, entryKind: 'fallback' } });
    for (const rule of [CONTROL, P1A]) {
      const a = formatSignalMessage({ signal: base, rule, lateMinutes: 0, maxChars: 4096 });
      const b = recordOutput(formatSignalMessage({ signal: withManaged, rule, lateMinutes: 0, maxChars: 4096 }));
      expect(b).toBe(a);
      expect(a).toContain('⏰ Exit: 2026-11-18 16:00 UTC (time stop)');
      expect(a).toContain('🛑 SL1 (not traded): 0.9615 (-1.00%)\n🛑 SL2 (not traded): 0.9518 (-2.00%)');
      expect(a).not.toContain('Stop:');
      expect(a).not.toContain('(overlay)');
    }
  });

  it('34. A managed close: (limit fill), (market) or nothing after the reason, only TP levels listed, the short record line. A P1-A close ignores the exit kind.', () => {
    const closeSignal = (exitKind: 'limit' | 'market' | null): Pick<
      TraderSignalRecord,
      'symbol' | 'side' | 'entryPrice' | 'levels' | 'touches' | 'closed' | 'demo'
    > => ({
      symbol: 'XRPUSDT',
      side: 'long',
      entryPrice: 0.9712,
      levels: sampleLevels,
      touches: {
        tp1T: Date.UTC(2026, 10, 17, 19, 14),
        tp2T: null,
        sl1T: Date.UTC(2026, 10, 17, 23, 2),
        sl2T: Date.UTC(2026, 10, 17, 23, 5),
        ambiguous: [],
      },
      closed: {
        exitT: Date.UTC(2026, 10, 18, 8, 0),
        exitPrice: 0.9788,
        exitReason: 'information exit',
        realisedPnl: 0.05,
        grossPct: 0.0078,
        exitKind,
      },
      demo: { entryAvg: null, exitAvg: null },
    });
    const record: SignalRecord = {
      closed: 3,
      firstTarget: 2,
      firstStop: 1,
      firstNeither: 0,
      touched: { tp1: 2, tp2: 0, sl1: 1, sl2: 0 },
      meanGrossPct: 0.0021,
    };

    expect(recordOutput(formatCloseMessage({ signal: closeSignal('limit'), rule: T80D, record })).split('\n')).toEqual([
      'RULE: T80-DYN',
      'XRP/USDT Long, entry 0.9712',
      '✅ CLOSED at 0.9788 on 2026-11-18 08:00 UTC (limit fill)',
      'Exit reason: information exit',
      'Result: +0.78% before costs, +0.05 USDT net of fees and funding',
      'Levels touched: TP1 19:14',
      '📊 Record: 3 closed, mean +0.21% before costs.',
    ]);
    expect(recordOutput(formatCloseMessage({ signal: closeSignal('market'), rule: T80D, record })).split('\n')[2]).toBe(
      '✅ CLOSED at 0.9788 on 2026-11-18 08:00 UTC (market)'
    );
    expect(recordOutput(formatCloseMessage({ signal: closeSignal(null), rule: T80D, record })).split('\n')[2]).toBe(
      '✅ CLOSED at 0.9788 on 2026-11-18 08:00 UTC'
    );
    // An STF-DYN close carries the engine's direction reason, and reads like every managed close.
    const turnedClose = closeSignal('limit');
    expect(
      recordOutput(
        formatCloseMessage({ signal: { ...turnedClose, closed: { ...turnedClose.closed!, exitReason: 'direction turned: SuperTrend down' } }, rule: STFD, record })
      ).split('\n')
    ).toEqual([
      'RULE: STF-DYN',
      'XRP/USDT Long, entry 0.9712',
      '✅ CLOSED at 0.9788 on 2026-11-18 08:00 UTC (limit fill)',
      'Exit reason: SuperTrend turned down',
      'Result: +0.78% before costs, +0.05 USDT net of fees and funding',
      'Levels touched: TP1 19:14',
      '📊 Record: 3 closed, mean +0.21% before costs.',
    ]);

    // No target touched: none, even when a stop level was touched. A missing mean reads n/a.
    const noTarget = recordOutput(
      formatCloseMessage({
        signal: {
          ...closeSignal('limit'),
          touches: { tp1T: null, tp2T: null, sl1T: Date.UTC(2026, 10, 17, 23, 2), sl2T: null, ambiguous: [] },
        },
        rule: T80D,
        record: { ...record, closed: 0, meanGrossPct: null },
      })
    );
    expect(noTarget).toContain('Levels touched: none');

    // A target touched in the same minute as an overlay stop: a managed close lists the target without '(order unknown)', P1-A keeps it.
    const sameMinute = Date.UTC(2026, 10, 17, 19, 14);
    const ambiguousSignal = {
      ...closeSignal('limit'),
      touches: { tp1T: sameMinute, tp2T: null, sl1T: sameMinute, sl2T: null, ambiguous: ['tp1', 'sl1'] as SignalLevelKey[] },
    };
    expect(recordOutput(formatCloseMessage({ signal: ambiguousSignal, rule: T80D, record })).split('\n')[5]).toBe(
      'Levels touched: TP1 19:14'
    );
    expect(recordOutput(formatCloseMessage({ signal: ambiguousSignal, rule: P1A, record })).split('\n')[5]).toBe(
      'Levels touched: SL1 19:14 (order unknown), TP1 19:14 (order unknown)'
    );
    expect(noTarget).toContain('📊 Record: 0 closed, mean n/a before costs.');

    // A rule that is not managed prints no exit kind and lists every touched level, as before.
    const p1a = recordOutput(formatCloseMessage({ signal: closeSignal('limit'), rule: P1A, record })).split('\n');
    expect(p1a[2]).toBe('✅ CLOSED at 0.9788 on 2026-11-18 08:00 UTC');
    expect(p1a[3]).toBe('Exit reason: information exit');
    expect(p1a[5]).toBe('Levels touched: TP1 19:14, SL1 23:02, SL2 23:05');
    expect(p1a[6]).toBe(
      '📊 Record: 3 closed, mean +0.21% before costs. First touch TP1 2, SL1 1, neither 0.'
    );
  });

  it('35. The T80-DYN texts state the values of T80D_RULE, its static twin and the stop unit. A change of any of them must change the texts: 80th and 20th, 15 minutes, 2u, 60th and 40th, 24 hours, 0.5% and 25%, 16 hours.', () => {
    expect(T80D_RULE).toMatchObject({ book: 't80d', interval: '4h', reading: 'trend', lookbackBars: 1080, upperQ: 0.8, lowerQ: 0.2 });
    // 1,080 bars of 4h are the 180 days the texts name. maxHoldBars 6 of 4h is the 24 hours.
    expect(T80D_RULE.lookbackBars * 4).toBe(180 * 24);
    expect(T80D_RULE.managed).toEqual({ restMs: 900_000, stopUnits: 2, exitShift: 0.2, maxHoldBars: 6 });
    expect(T80_RULE).toMatchObject({ book: 't80', interval: '4h', reading: 'trend', lookbackBars: 1080, upperQ: 0.8, lowerQ: 0.2, holdBars: 4 });
    expect(T80_RULE.managed).toBeUndefined();

    const H = 14_400_000;
    const bar = (i: number, high: number, low: number, close: number): OHLCV => ({ timestamp: i * H, open: close, high, low, close, volume: 1 });
    const flat = Array.from({ length: 10 }, (_, i) => bar(i, 100, 100, 100));
    expect(computeStopUnit(flat, 9 * H)!.pct).toBeCloseTo(0.005, 12);
    const wild = Array.from({ length: 10 }, (_, i) => (i % 2 === 1 ? bar(i, 300, 100, 300) : bar(i, 100, 30, 30)));
    expect(computeStopUnit(wild, 9 * H)!.pct).toBe(0.25);
  });

  it('36. describeControlRule and describeTailRule builders return the exact approved texts.', () => {
    expect(describeControlRule(CONTROL_RULE)).toBe(
      'v8 score of the closed 4h bar above +28 (Long) or below -28 (Short). Market entry, exit after 16h. TP and SL are not traded.'
    );
    expect(describeTailRule(P1A_RULE)).toBe(
      "v8 trend reading of the closed 4h bar in the coin's top 10% of the last 180 days and above 0 (Long), or bottom 10% and below 0 (Short). Market entry, exit after 16h. TP and SL are not traded."
    );
    expect(describeTailRule(T80D_RULE)).toBe(
      "v8 trend reading of the closed 4h bar in the coin's top 20% of the last 180 days and above 0 (Long), or bottom 20% and below 0 (Short). Limit entry, real stop, exits when the trend fades or after 24h. TP is not traded."
    );
  });

  it('37. Full CONTROL short signal exact match.', () => {
    const signal: Pick<
      TraderSignalRecord,
      'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable' | 'managed'
    > = {
      symbol: 'BNBUSDT',
      side: 'short',
      entryPrice: 597.600456,
      entryT: Date.UTC(2026, 10, 18, 0, 0),
      timeStopAt: Date.UTC(2026, 10, 18, 16, 0),
      levels: {
        unitPct: 0.010110206839441627,
        sl1Pct: 0.010110206839441627,
        sl2Pct: 0.020220413678883255,
        tp1Pct: 0.020220413678883255,
        tp2Pct: 0.04044082735776651,
        flooredOrCapped: false,
        bars: 1001,
        tick: 0.01,
        tp1: 585.52,
        tp2: 573.43,
        sl1: 603.64,
        sl2: 609.68,
      },
      reasons: {
        lines: [
          'v8 composite on perp 4h bars -28.49 below -28',
          'Trend -57.1: Price below SMA50 & SMA200, death cross',
          'Momentum -41.3: Williams %R overbought at -10.5',
          'Higher timeframe -60.0: 1d SuperTrend bearish',
          'Against: Sentiment +60.0: Extreme Fear (11)',
        ],
        source: 'recomputed',
        parityOk: true,
        dScore: 0,
      },
      postable: 'normal',
      managed: null,
    };

    const expected = [
      '🔔 SIGNAL',
      '',
      'RULE: CONTROL',
      'DESCRIPTION: v8 score of the closed 4h bar above +28 (Long) or below -28 (Short). Market entry, exit after 16h. TP and SL are not traded.',
      'PAIR: BNB/USDT',
      'DIRECTION: 🔴 Short',
      'Entry Price: 597.60',
      '🎯 TP1 (not traded): 585.52 (+2.02%)',
      '🎯 TP2 (not traded): 573.43 (+4.04%)',
      '🛑 SL1 (not traded): 603.64 (-1.01%)',
      '🛑 SL2 (not traded): 609.68 (-2.02%)',
      '⏰ Exit: 2026-11-18 16:00 UTC (time stop)',
      '',
      'Reason',
      '- v8 composite on perp 4h bars -28.49 below -28',
      '- Trend -57.1: Price below SMA50 & SMA200, death cross',
      '- Momentum -41.3: Williams %R overbought at -10.5',
      '- Higher timeframe -60.0: 1d SuperTrend bearish',
      '- Against: Sentiment +60.0: Extreme Fear (11)',
    ].join('\n');

    const text = recordOutput(formatSignalMessage({ signal, rule: CONTROL, lateMinutes: 0, maxChars: 4096 }));
    expect(text).toBe(expected);
  });

  it('38. Full T80-DYN short signal exact match.', () => {
    const signal: Pick<
      TraderSignalRecord,
      'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable' | 'managed'
    > = {
      symbol: 'BNBUSDT',
      side: 'short',
      entryPrice: 579.74,
      entryT: Date.UTC(2026, 10, 18, 16, 0),
      timeStopAt: Date.UTC(2026, 10, 19, 16, 0),
      levels: {
        unitPct: 0.010110206839441627,
        sl1Pct: 0.010110206839441627,
        sl2Pct: 0.020220413678883255,
        tp1Pct: 0.020220413678883255,
        tp2Pct: 0.04044082735776651,
        flooredOrCapped: false,
        bars: 1001,
        tick: 0.01,
        tp1: 568.05,
        tp2: 556.35,
        sl1: 0,
        sl2: 0,
      },
      reasons: {
        lines: [
          'v8 trend on perp 4h bars -61.15 below its 180-day 20th percentile -60.01; market after the limit rested 15 min unfilled',
          'Price below SMA50 & SMA200, death cross',
          'Price below cloud, bearish TK cross',
          'SuperTrend bearish',
        ],
        source: 'recomputed',
        parityOk: true,
        dScore: 0,
      },
      postable: 'normal',
      managed: { stopPrice: 591.44, entryKind: 'fallback' },
    };

    const expected = [
      '🔔 SIGNAL',
      '',
      'RULE: T80-DYN',
      "DESCRIPTION: v8 trend reading of the closed 4h bar in the coin's top 20% of the last 180 days and above 0 (Long), or bottom 20% and below 0 (Short). Limit entry, real stop, exits when the trend fades or after 24h. TP is not traded.",
      'PAIR: BNB/USDT',
      'DIRECTION: 🔴 Short',
      'Entry Price: 579.74 (market, limit unfilled after 15 min)',
      '🛑 Stop: 591.44 (-2.02%)',
      '🎯 TP1 (not traded): 568.05 (+2.02%)',
      '🎯 TP2 (not traded): 556.35 (+4.03%)',
      '⏰ Exit: at a 4h close when the trend reading rises above its 40th percentile or to 0, by 2026-11-19 16:00 UTC at the latest',
      '',
      'Reason',
      '- v8 trend on perp 4h bars -61.15 below its 180-day 20th percentile -60.01',
      '- Price below SMA50 & SMA200, death cross',
      '- Price below cloud, bearish TK cross',
      '- SuperTrend bearish',
    ].join('\n');

    const text = recordOutput(formatSignalMessage({ signal, rule: SIGNAL_RULES[2], lateMinutes: 0, maxChars: 4096 }));
    expect(text).toBe(expected);
  });

  it('39. T80-DYN stop line reads (-x.xx%) for a LONG too, and Stop: not set when null.', () => {
    const longSignal: Pick<
      TraderSignalRecord,
      'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable' | 'managed'
    > = {
      symbol: 'BNBUSDT',
      side: 'long',
      entryPrice: 600.0,
      entryT: Date.UTC(2026, 10, 18, 16, 0),
      timeStopAt: Date.UTC(2026, 10, 19, 16, 0),
      levels: sampleLevels,
      reasons: sampleReasons,
      postable: 'normal',
      managed: { stopPrice: 588.0, entryKind: 'limit' },
    };
    const textLong = recordOutput(formatSignalMessage({ signal: longSignal, rule: T80D, lateMinutes: 0, maxChars: 4096 }));
    expect(textLong).toContain('🛑 Stop: 588.00 (-2.00%)');

    const nullStopSignal = { ...longSignal, managed: { stopPrice: null, entryKind: 'limit' as const } };
    const textNull = recordOutput(formatSignalMessage({ signal: nullStopSignal, rule: T80D, lateMinutes: 0, maxChars: 4096 }));
    expect(textNull).toContain('🛑 Stop: not set');
  });

  it('40. A managed reason line 1 ending in REENTRY_REASON_SUFFIX is cut before it; a first line without semicolon-space is unchanged; a CONTROL line keeps its semicolon-space.', () => {
    const signalWithSuffix: Pick<
      TraderSignalRecord,
      'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable' | 'managed'
    > = {
      symbol: 'BNBUSDT',
      side: 'long',
      entryPrice: 600.0,
      entryT: Date.UTC(2026, 10, 18, 16, 0),
      timeStopAt: Date.UTC(2026, 10, 19, 16, 0),
      levels: sampleLevels,
      reasons: {
        lines: [
          `Base reason text${REENTRY_REASON_SUFFIX}`,
          'Second reason unchanged',
        ],
        source: 'recomputed',
        parityOk: true,
        dScore: 0,
      },
      postable: 'normal',
      managed: { stopPrice: 588.0, entryKind: 'reentry' },
    };
    const textCut = recordOutput(formatSignalMessage({ signal: signalWithSuffix, rule: T80D, lateMinutes: 0, maxChars: 4096 }));
    expect(textCut).toContain('- Base reason text\n- Second reason unchanged');
    expect(textCut).not.toContain(REENTRY_REASON_SUFFIX);
    expect(textCut).toContain('Entry Price: 600.00 (market re-entry)');

    // A rule that is not managed never gets the entry kind in its reason, so its first line is printed whole.
    const controlText = recordOutput(
      formatSignalMessage({ signal: { ...signalWithSuffix, managed: null }, rule: CONTROL, lateMinutes: 0, maxChars: 4096 })
    );
    expect(controlText).toContain(`- Base reason text${REENTRY_REASON_SUFFIX}\n- Second reason unchanged`);

    const signalNoSuffix: Pick<
      TraderSignalRecord,
      'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable' | 'managed'
    > = {
      ...signalWithSuffix,
      reasons: {
        lines: [
          'First line without semicolon',
          'Second line',
        ],
        source: 'recomputed',
        parityOk: true,
        dScore: 0,
      },
    };
    const textUnchanged = recordOutput(formatSignalMessage({ signal: signalNoSuffix, rule: CONTROL, lateMinutes: 0, maxChars: 4096 }));
    expect(textUnchanged).toContain('- First line without semicolon\n- Second line');
  });

  it('41. Demo reply third line variations for gaps: null, 0.04, -2.5, 3.1.', () => {
    const signal = { symbol: 'BNBUSDT', side: 'short' as const, entryPrice: 597.6 };
    const demoAvg = 597.75;

    const gNull = recordOutput(formatDemoEntryMessage({ signal, rule: CONTROL, demoAvg, gapBps: null }));
    expect(gNull.split('\n')[2]).toBe('🧪 Demo fill: 597.75');

    const gZero = recordOutput(formatDemoEntryMessage({ signal, rule: CONTROL, demoAvg, gapBps: 0.04 }));
    expect(gZero.split('\n')[2]).toBe('🧪 Demo fill: 597.75, same as paper');

    const gBetter = recordOutput(formatDemoEntryMessage({ signal, rule: CONTROL, demoAvg, gapBps: -2.5 }));
    expect(gBetter.split('\n')[2]).toBe('🧪 Demo fill: 597.75, 2.5 bps better than paper');

    const gWorse = recordOutput(formatDemoEntryMessage({ signal, rule: CONTROL, demoAvg, gapBps: 3.1 }));
    expect(gWorse.split('\n')[2]).toBe('🧪 Demo fill: 597.75, 3.1 bps worse than paper');
  });

  it('42. Touch message endings for CONTROL, T80-DYN, and ambiguity line.', () => {
    const ctrlSignal = {
      symbol: 'BNBUSDT',
      side: 'short' as const,
      entryPrice: 597.6,
      levels: sampleLevels,
      timeStopAt: Date.UTC(2026, 10, 18, 16, 0),
    };
    const ctrlTouch = recordOutput(
      formatTouchMessage({
        signal: ctrlSignal,
        rule: CONTROL,
        newlyTouched: ['tp1'],
        touches: { tp1T: Date.UTC(2026, 10, 18, 14, 0), tp2T: null, sl1T: null, sl2T: null, ambiguous: [] },
        at: Date.UTC(2026, 10, 18, 14, 0),
      })
    );
    expect(ctrlTouch.endsWith('Not traded, still open, exits 2026-11-18 16:00 UTC')).toBe(true);

    const dynTouch = recordOutput(
      formatTouchMessage({
        signal: ctrlSignal,
        rule: T80D,
        newlyTouched: ['tp1'],
        touches: { tp1T: Date.UTC(2026, 10, 18, 14, 0), tp2T: null, sl1T: null, sl2T: null, ambiguous: [] },
        at: Date.UTC(2026, 10, 18, 14, 0),
      })
    );
    expect(dynTouch.endsWith('\nNot traded, still open, time limit 2026-11-18 16:00 UTC')).toBe(true);

    const ambTouch = recordOutput(
      formatTouchMessage({
        signal: ctrlSignal,
        rule: CONTROL,
        newlyTouched: ['tp1', 'sl1'],
        touches: {
          tp1T: Date.UTC(2026, 10, 18, 14, 0),
          tp2T: null,
          sl1T: Date.UTC(2026, 10, 18, 14, 0),
          sl2T: null,
          ambiguous: ['tp1', 'sl1'],
        },
        at: Date.UTC(2026, 10, 18, 14, 0),
      })
    );
    expect(ambTouch).toContain('TP and SL touched in the same minute, order unknown.');
  });

  it('43. Close: CONTROL close of BNBUSDT short exact match.', () => {
    const signal: Pick<
      TraderSignalRecord,
      'symbol' | 'side' | 'entryPrice' | 'levels' | 'touches' | 'closed' | 'demo'
    > = {
      symbol: 'BNBUSDT',
      side: 'short',
      entryPrice: 597.600456,
      levels: sampleLevels,
      touches: {
        tp1T: Date.UTC(2026, 10, 18, 14, 39),
        tp2T: null,
        sl1T: null,
        sl2T: null,
        ambiguous: [],
      },
      closed: {
        exitT: Date.UTC(2026, 10, 18, 16, 0),
        exitPrice: 582.67,
        exitReason: 'time stop reached',
        realisedPnl: 2.3,
        grossPct: 0.025,
        exitKind: null,
      },
      demo: {
        entryAvg: 597.6,
        exitAvg: 582.78,
      },
    };

    const record: SignalRecord = {
      closed: 3,
      firstTarget: 2,
      firstStop: 0,
      firstNeither: 1,
      touched: { tp1: 2, tp2: 0, sl1: 0, sl2: 0 },
      meanGrossPct: 0.0125,
    };

    const expected = [
      'RULE: CONTROL',
      'BNB/USDT Short, entry 597.60',
      '✅ CLOSED at 582.67 on 2026-11-18 16:00 UTC',
      'Exit reason: time stop reached',
      'Result: +2.50% before costs, +2.30 USDT net of fees and funding',
      '🧪 Demo exit: 582.78',
      'Levels touched: TP1 14:39',
      '📊 Record: 3 closed, mean +1.25% before costs. First touch TP1 2, SL1 0, neither 1.',
    ].join('\n');

    const actual = recordOutput(formatCloseMessage({ signal, rule: CONTROL, record }));
    expect(actual).toBe(expected);
  });

  it('44. Legend: length below 4096, contains each rule tag and description, contains no banned words.', () => {
    const text = recordOutput(formatLegendMessage());
    expect(text.length).toBeLessThanOrEqual(3900);
    expect(text).toContain(`${CONTROL.tag}: ${CONTROL.description}`);
    expect(text).toContain(`${P1A.tag}: ${P1A.description}`);
    expect(text).toContain(`${T80D.tag}: ${T80D.description}`);
    expect(text).toContain(`${PC90D.tag}: ${PC90D.description}`);
    expect(text).toContain(`${MT90D.tag}: ${MT90D.description}`);
    expect(text).toContain(`${STFD.tag}: ${STFD.description}`);
  });

  it('45. No signal text of any rule, fallback rule, touch, demo, close, legend or test message contains banned words.', () => {
    const bannedWords = [
      'Status:',
      'validates nothing',
      'validated',
      'override',
      'overlay',
      'Overlay',
      'advice',
      'Descriptive record',
    ];
    // The audit reads what the tests above recorded: run alone, this test must fail rather than pass on nothing.
    expect(outputsToAudit.length).toBeGreaterThan(10);

    const fallbackRule = signalRuleOf({ book: 'unknown-book', ruleId: 'unknown-rule' });
    const fallbackSignalText = formatSignalMessage({
      signal: {
        symbol: 'BTCUSDT',
        side: 'long',
        entryPrice: 50000,
        entryT: Date.UTC(2026, 10, 18, 12, 0),
        timeStopAt: Date.UTC(2026, 10, 18, 16, 0),
        levels: sampleLevels,
        reasons: sampleReasons,
        postable: 'normal',
        managed: null,
      },
      rule: fallbackRule,
      lateMinutes: 0,
      maxChars: 4096,
    });
    recordOutput(fallbackSignalText);

    for (const output of outputsToAudit) {
      for (const banned of bannedWords) {
        expect(output).not.toContain(banned);
      }
    }
  });

  it('46. describeTailRule names the reading of the rule: the PC90 twins read the price composite, the texts of the trend rules are the approved ones, and the exit words of a managed rule are its own quantiles less the shift.', () => {
    expect(describeTailRule(PC90D_RULE)).toBe(
      "v8 price composite (trend, momentum, volume, volatility) of the closed 4h bar in the coin's top 10% of the last 180 days and above 0 (Long), or bottom 10% and below 0 (Short). Limit entry, real stop, exits when the composite fades or after 24h. TP is not traded."
    );
    expect(describeTailRule(PC90_RULE)).toBe(
      "v8 price composite (trend, momentum, volume, volatility) of the closed 4h bar in the coin's top 10% of the last 180 days and above 0 (Long), or bottom 10% and below 0 (Short). Market entry, exit after 16h. TP and SL are not traded."
    );
    expect(describeTailRule({ ...P1A_RULE, reading: 'momentum' })).toBe(
      "v8 momentum reading of the closed 4h bar in the coin's top 10% of the last 180 days and above 0 (Long), or bottom 10% and below 0 (Short). Market entry, exit after 16h. TP and SL are not traded."
    );
    expect(describeTailRule(T80D_RULE)).toBe(
      "v8 trend reading of the closed 4h bar in the coin's top 20% of the last 180 days and above 0 (Long), or bottom 20% and below 0 (Short). Limit entry, real stop, exits when the trend fades or after 24h. TP is not traded."
    );
    expect(Object.keys(TAIL_READING_WORDS)).toEqual(['trend', 'price4', 'momentum']);
    // A gated rule names its gate (engine version 5).
    expect(describeTailRule(MT90D_RULE)).toBe(
      "v8 trend reading of the closed 4h bar in the coin's top 10% of the last 180 days and above 0 (Long), or bottom 10% and below 0 (Short), with momentum above (Long) or below (Short) its 180-day median. Limit entry, real stop, exits when the trend fades or after 24h. TP is not traded."
    );
    expect(describeTailRule(MT90_RULE)).toBe(
      "v8 trend reading of the closed 4h bar in the coin's top 10% of the last 180 days and above 0 (Long), or bottom 10% and below 0 (Short), with momentum above (Long) or below (Short) its 180-day median. Market entry, exit after 16h. TP and SL are not traded."
    );
    expect(describeTailRule({ ...PC90_RULE, gate: { reading: 'trend' } })).toContain(', with the trend reading above (Long) or below (Short) its 180-day median.');
    expect(describeTailRule({ ...T80_RULE, gate: { reading: 'price4' } })).toContain(', with the price composite above (Long) or below (Short) its 180-day median.');
    expect(managedExitOf(MT90D_RULE)).toEqual({ reading: 'trend reading', upperPct: 70, lowerPct: 30 });

    expect(managedExitOf(T80D_RULE)).toEqual({ reading: 'trend reading', upperPct: 60, lowerPct: 40 });
    expect(managedExitOf(PC90D_RULE)).toEqual({ reading: 'price composite', upperPct: 70, lowerPct: 30 });
    expect(managedExitOf(P1A_RULE)).toBeNull();
    expect(managedExitOf(PC90_RULE)).toBeNull();
    // A managed plan without an information exit has no exit words.
    expect(managedExitOf({ ...PC90D_RULE, managed: { restMs: 900_000, stopUnits: 2, maxHoldBars: 6 } })).toBeNull();
    expect(managedExitOf({ ...PC90D_RULE, upperQ: 0.95, lowerQ: 0.05, managed: { restMs: 900_000, exitShift: 0.15 } })).toEqual({
      reading: 'price composite',
      upperPct: 80,
      lowerPct: 20,
    });
    // The percentiles are rounded as the engine rounds them in its exit reasons: 0.85 less 0.2 is
    // 0.6499999999999999 in floating point, the 65th percentile and not the 64th.
    expect((0.85 - 0.2) * 100).toBeLessThan(65);
    for (const [upperQ, lowerQ, exitShift] of [
      [0.85, 0.15, 0.2],
      [0.9, 0.1, 0.2],
      [0.8, 0.2, 0.2],
      [0.95, 0.05, 0.3],
      [0.7, 0.3, 0.07],
    ]) {
      const exit = managedExitOf({ ...PC90D_RULE, upperQ, lowerQ, managed: { restMs: 900_000, exitShift } })!;
      expect(percentileLabel(upperQ - exitShift)).toBe(`${exit.upperPct}${percentileLabel(upperQ - exitShift).replace(/^-?\d+/, '')}`);
      expect(percentileLabel(lowerQ + exitShift)).toBe(`${exit.lowerPct}${percentileLabel(lowerQ + exitShift).replace(/^-?\d+/, '')}`);
    }
    expect(managedExitOf({ ...PC90D_RULE, upperQ: 0.85, lowerQ: 0.15, managed: { restMs: 900_000, exitShift: 0.2 } })).toEqual({
      reading: 'price composite',
      upperPct: 65,
      lowerPct: 35,
    });
  });

  it('47. Full PC90-DYN short signal exact match, the Long exit line, and a missing time limit.', () => {
    const levels: SignalLevels = {
      unitPct: 0.010110206839441627,
      sl1Pct: 0.010110206839441627,
      sl2Pct: 0.020220413678883255,
      tp1Pct: 0.020220413678883255,
      tp2Pct: 0.04044082735776651,
      flooredOrCapped: false,
      bars: 1001,
      tick: 0.01,
      tp1: 568.05,
      tp2: 556.35,
      sl1: 585.6,
      sl2: 591.44,
    };
    const signal = (side: 'long' | 'short', timeStopAt: number | null) => ({
      symbol: 'BNBUSDT',
      side,
      entryPrice: 579.74,
      entryT: Date.UTC(2026, 10, 18, 16, 16),
      timeStopAt,
      levels,
      reasons: {
        lines: [
          'v8 price composite on perp 4h bars -37.34 below its 180-day 10th percentile -30.10; market after the limit rested 15 min unfilled',
          'Trend -57.1 (weight 3/7)',
          'Momentum -41.3 (weight 2/7)',
          'Volume +12.5 (weight 1/7)',
          'Volatility -20.0 (weight 1/7)',
        ],
        source: 'categories' as const,
        parityOk: null,
        dScore: null,
      },
      postable: 'normal' as const,
      managed: { stopPrice: 591.44, entryKind: 'fallback' as const },
    });
    const text = recordOutput(
      formatSignalMessage({ signal: signal('short', Date.UTC(2026, 10, 19, 16)), rule: PC90D, lateMinutes: 0, maxChars: 4096 })
    );
    expect(text).toBe(
      [
        '🔔 SIGNAL',
        '',
        'RULE: PC90-DYN',
        "DESCRIPTION: v8 price composite (trend, momentum, volume, volatility) of the closed 4h bar in the coin's top 10% of the last 180 days and above 0 (Long), or bottom 10% and below 0 (Short). Limit entry, real stop, exits when the composite fades or after 24h. TP is not traded.",
        'PAIR: BNB/USDT',
        'DIRECTION: 🔴 Short',
        'Entry Price: 579.74 (market, limit unfilled after 15 min)',
        '🛑 Stop: 591.44 (-2.02%)',
        '🎯 TP1 (not traded): 568.05 (+2.02%)',
        '🎯 TP2 (not traded): 556.35 (+4.03%)',
        '⏰ Exit: at a 4h close when the price composite rises above its 30th percentile or to 0, by 2026-11-19 16:00 UTC at the latest',
        '',
        'Reason',
        '- v8 price composite on perp 4h bars -37.34 below its 180-day 10th percentile -30.10',
        '- Trend -57.1 (weight 3/7)',
        '- Momentum -41.3 (weight 2/7)',
        '- Volume +12.5 (weight 1/7)',
        '- Volatility -20.0 (weight 1/7)',
      ].join('\n')
    );
    const exitOf = (t: string) => t.split('\n').find((l) => l.startsWith('⏰ Exit'));
    const long = recordOutput(
      formatSignalMessage({ signal: signal('long', Date.UTC(2026, 10, 19, 16)), rule: PC90D, lateMinutes: 0, maxChars: 4096 })
    );
    expect(exitOf(long)).toBe(
      '⏰ Exit: at a 4h close when the price composite falls below its 70th percentile or to 0, by 2026-11-19 16:00 UTC at the latest'
    );
    const noLimit = recordOutput(formatSignalMessage({ signal: signal('short', null), rule: PC90D, lateMinutes: 0, maxChars: 4096 }));
    expect(exitOf(noLimit)).toBe('⏰ Exit: at a 4h close when the price composite rises above its 30th percentile or to 0, time limit not set');

    // The same signal under T80-DYN reads the trend at the 40th: the exit line is the rule's, not a constant.
    const asT80 = recordOutput(
      formatSignalMessage({ signal: signal('short', Date.UTC(2026, 10, 19, 16)), rule: T80D, lateMinutes: 0, maxChars: 4096 })
    );
    expect(exitOf(asT80)).toBe(
      '⏰ Exit: at a 4h close when the trend reading rises above its 40th percentile or to 0, by 2026-11-19 16:00 UTC at the latest'
    );
    // A managed rule without an information exit leaves at its time limit.
    const noExit: SignalRule = { ...PC90D, exit: null };
    expect(exitOf(recordOutput(formatSignalMessage({ signal: signal('short', Date.UTC(2026, 10, 19, 16)), rule: noExit, lateMinutes: 0, maxChars: 4096 })))).toBe(
      '⏰ Exit: by 2026-11-19 16:00 UTC at the latest'
    );
    expect(exitOf(recordOutput(formatSignalMessage({ signal: signal('short', null), rule: noExit, lateMinutes: 0, maxChars: 4096 })))).toBe(
      '⏰ Exit: time limit not set'
    );
    // Ordinals of other percentiles.
    const odd: SignalRule = { ...PC90D, exit: { reading: 'price composite', upperPct: 71, lowerPct: 22 } };
    expect(exitOf(formatSignalMessage({ signal: signal('long', null), rule: odd, lateMinutes: 0, maxChars: 4096 }))).toContain('its 71st percentile');
    expect(exitOf(formatSignalMessage({ signal: signal('short', null), rule: odd, lateMinutes: 0, maxChars: 4096 }))).toContain('its 22nd percentile');
    const teens: SignalRule = { ...PC90D, exit: { reading: 'price composite', upperPct: 63, lowerPct: 12 } };
    expect(exitOf(formatSignalMessage({ signal: signal('long', null), rule: teens, lateMinutes: 0, maxChars: 4096 }))).toContain('its 63rd percentile');
    expect(exitOf(formatSignalMessage({ signal: signal('short', null), rule: teens, lateMinutes: 0, maxChars: 4096 }))).toContain('its 12th percentile');
  });

  it('48. The PC90-DYN texts state the values of PC90D_RULE and its static twin. A change of any of them must change the texts: price4, 90th and 10th, 180 days, 70th and 30th, 15 minutes, 2u, 24 hours, 16 hours.', () => {
    expect(PC90D_RULE).toMatchObject({ book: 'pc90d', interval: '4h', reading: 'price4', lookbackBars: 1080, upperQ: 0.9, lowerQ: 0.1 });
    expect(PC90D_RULE.lookbackBars * 4).toBe(180 * 24);
    // The managed plan is the one the legend's paragraph describes for every dynamic rule.
    expect(PC90D_RULE.managed).toEqual({ restMs: 900_000, stopUnits: 2, exitShift: 0.2, maxHoldBars: 6 });
    expect(PC90D_RULE.managed).toEqual(T80D_RULE.managed);
    expect(PC90_RULE).toMatchObject({ book: 'pc90', interval: '4h', reading: 'price4', lookbackBars: 1080, upperQ: 0.9, lowerQ: 0.1, holdBars: 4 });
    expect(PC90_RULE.managed).toBeUndefined();
    // A retune moves the texts with it.
    const retuned = { ...PC90D_RULE, upperQ: 0.85, lowerQ: 0.15, lookbackBars: 540, managed: { restMs: 900_000, stopUnits: 2 as const, exitShift: 0.1, maxHoldBars: 3 } };
    expect(describeTailRule(retuned)).toBe(
      "v8 price composite (trend, momentum, volume, volatility) of the closed 4h bar in the coin's top 15% of the last 90 days and above 0 (Long), or bottom 15% and below 0 (Short). Limit entry, real stop, exits when the composite fades or after 12h. TP is not traded."
    );
    expect(managedExitOf(retuned)).toEqual({ reading: 'price composite', upperPct: 75, lowerPct: 25 });
  });

  it('49. The legend is built from the rules it is given: one line per rule, a paragraph for the managed ones with each rule`s exit percentiles, the count in words, and the mirrored rule by name.', () => {
    const one = recordOutput(formatLegendMessage([CONTROL, P1A, T80D]));
    expect(one.split('\n')).toEqual([
      'LEGEND',
      '',
      'Each SIGNAL is an entry by one of three paper rules on a Binance USDT-M perpetual, named in its RULE line.',
      `CONTROL: ${CONTROL.description}`,
      `P1-A: ${P1A.description}`,
      `T80-DYN: ${T80D.description}`,
      "T80-DYN in detail: a post-only limit entry at the bar's close or the touch (the better price), then market if the limit is rejected or unfilled after 15 minutes. The real stop is 2u from the fill (0.5% to 25%) and closes at market. It exits at a 4h close where the reading it ranks is back inside its exit percentile (T80-DYN the 60th for a Long and the 40th for a Short) or has crossed 0, within 24 hours, by a limit at the touch (market after 15 minutes).",
      "Levels: u is the coin's median 4h true range over the last 1000 bars. TP1 2u, TP2 4u, SL1 1u, SL2 2u. TP1 and TP2 are not traded, nor are SL1 and SL2 of CONTROL and P1-A. The stop of a dynamic rule is its SL2.",
      'Each rule holds at most one position per coin. Different rules can hold the same coin, also in opposite directions.',
      'Entry Price is the paper fill. Only CONTROL is repeated on the first demo account.',
      "Replies report the levels touched and the close, with the rule's running record.",
    ]);

    // No managed rule: no paragraph, and the levels line does not speak of a dynamic stop.
    const plain = recordOutput(formatLegendMessage([CONTROL, P1A]));
    expect(plain).toContain('one of two paper rules');
    expect(plain).not.toContain('in detail');
    expect(plain).toContain('TP1 2u, TP2 4u, SL1 1u, SL2 2u. TP1 and TP2 are not traded, nor are SL1 and SL2 of CONTROL and P1-A.\nEach rule holds');

    // Three managed rules are listed with a comma and an "and", and no rule is mirrored.
    const third: SignalRule = { ...PC90D, tag: 'X-DYN', exit: { reading: 'x', upperPct: 55, lowerPct: 45 } };
    const three = recordOutput(formatLegendMessage([P1A, T80D, PC90D, third]));
    expect(three).toContain('The dynamic rules in detail:');
    expect(three).toContain('(T80-DYN the 60th for a Long and the 40th for a Short, PC90-DYN the 70th and the 30th, X-DYN the 55th and the 45th)');
    expect(three).toContain('\nEntry Price is the paper fill.\n');
    expect(three).not.toContain('demo venue');
    // Two mirrored rules are named with "are".
    const twoMirrored = recordOutput(formatLegendMessage([CONTROL, { ...P1A, mirrored: true }]));
    expect(twoMirrored).toContain('Entry Price is the paper fill. Only CONTROL and P1-A are repeated on the first demo account.');

    // The default is every rule that posts.
    expect(formatLegendMessage()).toBe(formatLegendMessage(SIGNAL_RULES));
    expect(formatLegendMessage().length).toBeLessThanOrEqual(3900);
  });

  it('50. Full MT90-DYN long signal exact match: the gate in its description and its first reason line, the trend exit at the 70th percentile.', () => {
    const levels: SignalLevels = {
      unitPct: 0.01,
      sl1Pct: 0.01,
      sl2Pct: 0.02,
      tp1Pct: 0.02,
      tp2Pct: 0.04,
      flooredOrCapped: false,
      bars: 1001,
      tick: 0.01,
      tp1: 102,
      tp2: 104,
      sl1: 99,
      sl2: 98,
    };
    const text = recordOutput(
      formatSignalMessage({
        signal: {
          symbol: 'SOLUSDT',
          side: 'long',
          entryPrice: 100,
          entryT: Date.UTC(2026, 10, 19, 4, 1),
          timeStopAt: Date.UTC(2026, 10, 20, 4),
          levels,
          reasons: {
            lines: [
              'v8 trend on perp 4h bars 61.15 above its 180-day 90th percentile 58.10, v8 momentum 12.30 above its 180-day median 4.10; market after the limit rested 15 min unfilled',
              'Price above SMA50 & SMA200, golden cross',
              'SuperTrend bullish',
            ],
            source: 'recomputed',
            parityOk: true,
            dScore: 0,
          },
          postable: 'normal',
          managed: { stopPrice: 98, entryKind: 'fallback' },
        },
        rule: MT90D,
        lateMinutes: 0,
        maxChars: 4096,
      })
    );
    expect(text).toBe(
      [
        '🔔 SIGNAL',
        '',
        'RULE: MT90-DYN',
        "DESCRIPTION: v8 trend reading of the closed 4h bar in the coin's top 10% of the last 180 days and above 0 (Long), or bottom 10% and below 0 (Short), with momentum above (Long) or below (Short) its 180-day median. Limit entry, real stop, exits when the trend fades or after 24h. TP is not traded.",
        'PAIR: SOL/USDT',
        'DIRECTION: 🟢 Long',
        'Entry Price: 100.00 (market, limit unfilled after 15 min)',
        '🛑 Stop: 98.00 (-2.00%)',
        '🎯 TP1 (not traded): 102.00 (+2.00%)',
        '🎯 TP2 (not traded): 104.00 (+4.00%)',
        '⏰ Exit: at a 4h close when the trend reading falls below its 70th percentile or to 0, by 2026-11-20 04:00 UTC at the latest',
        '',
        'Reason',
        '- v8 trend on perp 4h bars 61.15 above its 180-day 90th percentile 58.10, v8 momentum 12.30 above its 180-day median 4.10',
        '- Price above SMA50 & SMA200, golden cross',
        '- SuperTrend bullish',
      ].join('\n')
    );
  });

  it('51. The MT90-DYN texts state the values of MT90D_RULE and its static twin: the trend at the 90th and 10th, the momentum gate at its median of the same 180 days, the exit at the 70th and 30th, the managed plan of T80-DYN.', () => {
    expect(MT90D_RULE).toMatchObject({ book: 'mt90d', interval: '4h', reading: 'trend', lookbackBars: 1080, upperQ: 0.9, lowerQ: 0.1, gate: { reading: 'momentum' } });
    expect(MT90D_RULE.managed).toEqual(T80D_RULE.managed);
    expect(MT90_RULE).toMatchObject({ book: 'mt90', reading: 'trend', lookbackBars: 1080, upperQ: 0.9, lowerQ: 0.1, holdBars: 4, gate: { reading: 'momentum' } });
    expect(MT90_RULE.managed).toBeUndefined();
    // A gate on another window length names that length.
    expect(describeTailRule({ ...MT90D_RULE, lookbackBars: 540 })).toContain('its 90-day median.');
  });

  it('52. Full STF-DYN signal exact match for both sides: the turn in its description and its first reason line, the exit on the direction, the real stop, no SL lines.', () => {
    const levels: SignalLevels = {
      unitPct: 0.01,
      sl1Pct: 0.01,
      sl2Pct: 0.02,
      tp1Pct: 0.02,
      tp2Pct: 0.04,
      flooredOrCapped: false,
      bars: 1001,
      tick: 0.01,
      tp1: 102,
      tp2: 104,
      sl1: 99,
      sl2: 98,
    };
    const long = recordOutput(
      formatSignalMessage({
        signal: {
          symbol: 'SOLUSDT',
          side: 'long',
          entryPrice: 100,
          entryT: Date.UTC(2026, 10, 19, 16, 1),
          timeStopAt: Date.UTC(2026, 10, 20, 16),
          levels,
          reasons: {
            lines: [`${flipReasonText({ interval: '4h', side: 'long', trend: 12.3 })}; market after the limit rested 15 min unfilled`, 'SuperTrend bullish', 'Against: Price below SMA200'],
            source: 'recomputed',
            parityOk: true,
            dScore: 0,
          },
          postable: 'normal',
          managed: { stopPrice: 98, entryKind: 'limit' },
        },
        rule: STFD,
        lateMinutes: 0,
        maxChars: 4096,
      })
    );
    expect(long).toBe(
      [
        '🔔 SIGNAL',
        '',
        'RULE: STF-DYN',
        'DESCRIPTION: SuperTrend (10, 3) of the closed 4h bar turns up with the v8 trend reading above 0 (Long), or turns down with it below 0 (Short). Limit entry, real stop, exits when SuperTrend turns back or after 24h. TP is not traded.',
        'PAIR: SOL/USDT',
        'DIRECTION: 🟢 Long',
        'Entry Price: 100.00 (limit fill)',
        '🛑 Stop: 98.00 (-2.00%)',
        '🎯 TP1 (not traded): 102.00 (+2.00%)',
        '🎯 TP2 (not traded): 104.00 (+4.00%)',
        '⏰ Exit: at a 4h close when SuperTrend turns down, by 2026-11-20 16:00 UTC at the latest',
        '',
        'Reason',
        '- SuperTrend turned up on perp 4h bars, v8 trend 12.30 above 0',
        '- SuperTrend bullish',
        '- Against: Price below SMA200',
      ].join('\n')
    );
    const short = recordOutput(
      formatSignalMessage({
        signal: {
          symbol: 'SOLUSDT',
          side: 'short',
          entryPrice: 100,
          entryT: Date.UTC(2026, 10, 19, 16, 1),
          timeStopAt: null,
          levels: { ...levels, tp1: 98, tp2: 96, sl1: 101, sl2: 102 },
          reasons: {
            lines: [flipReasonText({ interval: '4h', side: 'short', trend: -7.5 })],
            source: 'recomputed',
            parityOk: true,
            dScore: 0,
          },
          postable: 'normal',
          managed: { stopPrice: 102, entryKind: 'reentry' },
        },
        rule: STFD,
        lateMinutes: 0,
        maxChars: 4096,
      })
    );
    expect(short.split('\n').slice(5, 11)).toEqual([
      'DIRECTION: 🔴 Short',
      'Entry Price: 100.00 (market re-entry)',
      '🛑 Stop: 102.00 (-2.00%)',
      '🎯 TP1 (not traded): 98.00 (+2.00%)',
      '🎯 TP2 (not traded): 96.00 (+4.00%)',
      '⏰ Exit: at a 4h close when SuperTrend turns up, time limit not set',
    ]);
    expect(short).toContain('- SuperTrend turned down on perp 4h bars, v8 trend -7.50 below 0');
    for (const text of [long, short]) {
      expect(text).not.toMatch(/SL1|SL2|percentile|overlay|Status:|validated|override|advice/);
    }
  });

  it('53. The STF-DYN texts state the values of STFD_RULE, its static twin and the direction it reads: SuperTrend 10 and 3, the 4h bar, a direction exit, 15 minutes, 2u, 24 hours, 16 hours. A change of any of them must change the texts.', () => {
    expect(STFD_RULE).toEqual({
      kind: 'flip',
      ruleId: 'stfd-supertrend-flip-managed-perp-4h',
      book: 'stfd',
      interval: '4h',
      holdBars: 4,
      sizeFraction: 0.1,
      maxEntryDelayMs: 600_000,
      managed: { restMs: 900_000, stopUnits: 2, exit: 'direction', maxHoldBars: 6 },
    });
    expect(STF_RULE).toEqual({ ...STFD_RULE, ruleId: 'stf-supertrend-flip-perp-4h', book: 'stf', managed: undefined });
    expect('managed' in STF_RULE).toBe(false);
    // The managed plan of the other dynamic rules, with the direction in place of the reading exit.
    expect({ ...STFD_RULE.managed, exit: undefined, exitShift: 0.2 }).toEqual({ ...T80D_RULE.managed, exit: undefined });
    expect(FLIP_DIRECTION).toEqual({ name: 'SuperTrend', period: 10, multiplier: 3 });
    // 10 and 3 are the defaults of the SuperTrend the trend category votes with.
    const candles: OHLCV[] = Array.from({ length: 80 }, (_, i) => {
      const mid = 100 + 12 * Math.sin(i / 5) + (i % 7) - 3;
      return { timestamp: i * 14_400_000, open: mid - 1, high: mid + 3, low: mid - 3, close: mid + ((i % 3) - 1), volume: 1000 };
    });
    const byDefault = computeSuperTrend(candles);
    expect(byDefault).toEqual(computeSuperTrend(candles, FLIP_DIRECTION.period, FLIP_DIRECTION.multiplier));
    expect(byDefault).not.toEqual(computeSuperTrend(candles, FLIP_DIRECTION.period + 1, FLIP_DIRECTION.multiplier));
    expect(byDefault).not.toEqual(computeSuperTrend(candles, FLIP_DIRECTION.period, FLIP_DIRECTION.multiplier + 1));

    expect(describeFlipRule(STFD_RULE)).toBe(
      'SuperTrend (10, 3) of the closed 4h bar turns up with the v8 trend reading above 0 (Long), or turns down with it below 0 (Short). Limit entry, real stop, exits when SuperTrend turns back or after 24h. TP is not traded.'
    );
    expect(describeFlipRule(STF_RULE)).toBe(
      'SuperTrend (10, 3) of the closed 4h bar turns up with the v8 trend reading above 0 (Long), or turns down with it below 0 (Short). Market entry, exit after 16h. TP and SL are not traded.'
    );
    // The texts follow the rule: another time limit, another hold, a managed plan without the direction exit.
    expect(describeFlipRule({ ...STFD_RULE, managed: { ...STFD_RULE.managed!, maxHoldBars: 3 } })).toContain('exits when SuperTrend turns back or after 12h.');
    expect(describeFlipRule({ ...STFD_RULE, managed: { restMs: 900_000, stopUnits: 2 } })).toContain('Limit entry, real stop, exits after 16h. TP is not traded.');
    expect(describeFlipRule({ ...STF_RULE, holdBars: 2 })).toContain('Market entry, exit after 8h.');
    expect(directionExitOf(STFD_RULE)).toEqual({ direction: 'SuperTrend' });
    expect(directionExitOf(STF_RULE)).toBeNull();
    expect(directionExitOf({ ...STFD_RULE, managed: { restMs: 900_000, stopUnits: 2 } })).toBeNull();
    expect(isDirectionExit({ direction: 'SuperTrend' })).toBe(true);
    expect(isDirectionExit({ reading: 'trend reading', upperPct: 60, lowerPct: 40 })).toBe(false);
    // The exit line's words are the engine's: a long leaves on a turn down, a short on a turn up.
    const turned = directionExits({
      readings: [
        { symbol: 'A', direction: -1 },
        { symbol: 'B', direction: 1 },
      ],
      open: [
        { positionId: 'a', symbol: 'A', side: 'long', exitPending: false },
        { positionId: 'b', symbol: 'B', side: 'short', exitPending: false },
      ],
    });
    expect(turned.exits.map((x) => x.reason)).toEqual(['direction turned: SuperTrend down', 'direction turned: SuperTrend up']);
    // The legend states 15 minutes, 2u and 24 hours for every dynamic rule, STF-DYN included.
    expect([STFD_RULE.managed?.restMs, STFD_RULE.managed?.stopUnits, STFD_RULE.managed?.maxHoldBars]).toEqual([900_000, 2, 6]);
  });

  it('54. The legend names how each dynamic rule leaves: a rule with a direction exit alone, beside one reading rule, beside several, and two direction rules.', () => {
    const alone = recordOutput(formatLegendMessage([CONTROL, STFD]));
    expect(alone.split('\n')[5]).toBe(
      "STF-DYN in detail: a post-only limit entry at the bar's close or the touch (the better price), then market if the limit is rejected or unfilled after 15 minutes. The real stop is 2u from the fill (0.5% to 25%) and closes at market. It exits at a 4h close where SuperTrend has turned against the position, within 24 hours, by a limit at the touch (market after 15 minutes)."
    );
    expect(alone).not.toContain('percentile');

    const beside = recordOutput(formatLegendMessage([T80D, STFD]));
    expect(beside).toContain(
      'closes at market. Exit at a 4h close, within 24 hours, by a limit at the touch (market after 15 minutes): rules that rank a reading leave when it is back inside its exit percentile (T80-DYN the 60th for a Long and the 40th for a Short) or has crossed 0, STF-DYN when SuperTrend has turned against the position.'
    );
    expect(beside).toContain('The dynamic rules in detail:');

    const second: SignalRule = { ...STFD, tag: 'Y-DYN' };
    const two = recordOutput(formatLegendMessage([T80D, PC90D, STFD, second]));
    expect(two).toContain('(T80-DYN the 60th for a Long and the 40th for a Short, PC90-DYN the 70th and the 30th) or has crossed 0, STF-DYN and Y-DYN when SuperTrend has turned against the position.');
    const onlyTurns = recordOutput(formatLegendMessage([STFD, second]));
    expect(onlyTurns).toContain('Each exits at a 4h close where SuperTrend has turned against the position, within 24 hours, by a limit at the touch (market after 15 minutes).');

    // Rules that leave on their reading only keep the earlier wording.
    const readingOnly = recordOutput(formatLegendMessage([T80D, PC90D, MT90D]));
    expect(readingOnly).toContain('closes at market. Each exits at a 4h close where the reading it ranks is back inside its exit percentile (');
    // The legend of the eleven rules (engine version 9: the two take-profit twins are one line, not two rule
    // lines). It must stay at 3,900 characters or less, which leaves room for one more rule below Telegram's
    // limit of 4,096 characters.
    const all = formatLegendMessage();
    expect(all.length).toBeLessThanOrEqual(3900);
    expect(all.split('\n')).toHaveLength(21);
  });

  // Shared fixtures of tests 55 to 60.
  const adaLevels: SignalLevels = {
    unitPct: 0.02102944237149064,
    sl1Pct: 0.02102944237149064,
    sl2Pct: 0.04205888474298128,
    tp1Pct: 0.04205888474298128,
    tp2Pct: 0.08411776948596256,
    flooredOrCapped: false,
    bars: 1001,
    tick: 0.0001,
    tp1: 0.1458,
    tp2: 0.1394,
    sl1: 0.1554,
    sl2: 0.1586,
  };
  const adaSignal = (
    over: Partial<Pick<TraderSignalRecord, 'managed' | 'levels' | 'reasons' | 'timeStopAt'>> = {}
  ): Pick<
    TraderSignalRecord,
    'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable' | 'managed'
  > => ({
    symbol: 'ADAUSDT',
    side: 'short',
    entryPrice: 0.15216956,
    entryT: Date.UTC(2026, 10, 20, 0, 0),
    timeStopAt: Date.UTC(2026, 10, 21, 0, 0),
    levels: adaLevels,
    reasons: {
      lines: ['v8 price composite on perp 4h bars -41.64 below its 180-day 10th percentile -36.67'],
      source: 'recomputed',
      parityOk: true,
      dScore: 0,
    },
    postable: 'normal',
    managed: { stopPrice: 0.1586, entryKind: 'fallback' },
    ...over,
  });
  const adaReasonHead = 'v8 price composite on perp 4h bars -41.64 below its 180-day 10th percentile -36.67';
  const entryLineOf = (text: string): string | undefined => text.split('\n').find((l) => l.startsWith('Entry Price'));
  const emptyTouches = { tp1T: null, tp2T: null, sl1T: null, sl2T: null, ambiguous: [] as SignalLevelKey[] };

  it('55. Entry suffix of a fallback comes from the words after the first "; " of the first reason line, built with the engine`s own fallbackWhy.', () => {
    const withLine = (line: string | null, managed: TraderSignalRecord['managed'] = { stopPrice: 0.1586, entryKind: 'fallback' }) =>
      recordOutput(
        formatSignalMessage({
          signal: adaSignal({
            managed,
            reasons: line === null ? null : { lines: [line], source: 'recomputed', parityOk: true, dScore: 0 },
          }),
          rule: PC90D,
          lateMinutes: 0,
          maxChars: 4096,
        })
      );

    expect(entryLineOf(withLine(`${adaReasonHead}; ${fallbackWhy({ kind: 'rejected', reason: 'arrival_gap' }, 900_000)}`))).toBe(
      'Entry Price: 0.1522 (market, limit rejected)'
    );
    expect(entryLineOf(withLine(`${adaReasonHead}; ${fallbackWhy({ kind: 'rejected', reason: 'would_cross' }, 900_000)}`))).toBe(
      'Entry Price: 0.1522 (market, limit rejected)'
    );
    expect(entryLineOf(withLine(`${adaReasonHead}; ${fallbackWhy({ kind: 'expired' }, 900_000)}`))).toBe(
      'Entry Price: 0.1522 (market, limit unfilled after 15 min)'
    );
    expect(entryLineOf(withLine(`${adaReasonHead}; ${fallbackWhy({ kind: 'expired' }, 1_800_000)}`))).toBe(
      'Entry Price: 0.1522 (market, limit unfilled after 30 min)'
    );
    // No reasons, no '; ', or other words after it: today's text.
    expect(entryLineOf(withLine(null))).toBe('Entry Price: 0.1522 (market, limit did not fill)');
    expect(entryLineOf(withLine(adaReasonHead))).toBe('Entry Price: 0.1522 (market, limit did not fill)');
    expect(entryLineOf(withLine(`${adaReasonHead}; something else happened`))).toBe(
      'Entry Price: 0.1522 (market, limit did not fill)'
    );
    // The words start after the FIRST '; ' of the line.
    expect(entryLineOf(withLine(`${adaReasonHead}; ${fallbackWhy({ kind: 'expired' }, 900_000)}; and more`))).toBe(
      'Entry Price: 0.1522 (market, limit unfilled after 15 min)'
    );
    // The other entry kinds do not read the reason line.
    const rejectedLine = `${adaReasonHead}; ${fallbackWhy({ kind: 'rejected', reason: 'arrival_gap' }, 900_000)}`;
    expect(entryLineOf(withLine(rejectedLine, { stopPrice: 0.1586, entryKind: 'limit' }))).toBe('Entry Price: 0.1522 (limit fill)');
    expect(entryLineOf(withLine(rejectedLine, { stopPrice: 0.1586, entryKind: 'reentry' }))).toBe(
      'Entry Price: 0.1522 (market re-entry)'
    );
    // A CONTROL signal (not managed) gets no suffix whatever its reason line holds.
    const control = recordOutput(
      formatSignalMessage({
        signal: adaSignal({
          managed: { stopPrice: 0.1586, entryKind: 'fallback' },
          reasons: { lines: [rejectedLine], source: 'recomputed', parityOk: true, dScore: 0 },
        }),
        rule: CONTROL,
        lateMinutes: 0,
        maxChars: 4096,
      })
    );
    expect(entryLineOf(control)).toBe('Entry Price: 0.1522');
    expect(control).toContain(`- ${rejectedLine}`);
  });

  it('56. Every level percentage is the real distance from the entry price to the level price, in the signal and in the touch, and the stored fractions are not read.', () => {
    const dyn = recordOutput(formatSignalMessage({ signal: adaSignal(), rule: PC90D, lateMinutes: 0, maxChars: 4096 })).split('\n');
    expect(dyn).toContain('🛑 Stop: 0.1586 (-4.23%)');
    expect(dyn).toContain('🎯 TP1 (not traded): 0.1458 (+4.19%)');
    expect(dyn).toContain('🎯 TP2 (not traded): 0.1394 (+8.39%)');

    const at = Date.UTC(2026, 10, 20, 2, 30);
    const touch = recordOutput(
      formatTouchMessage({
        signal: { symbol: 'ADAUSDT', side: 'short', entryPrice: 0.15216956, levels: adaLevels, timeStopAt: Date.UTC(2026, 10, 21, 0, 0) },
        rule: PC90D,
        newlyTouched: ['tp1'],
        touches: { ...emptyTouches, tp1T: at },
        at,
      })
    ).split('\n');
    expect(touch).toContain('🎯 TP1 touched: 0.1458 (+4.19%) at 2026-11-20 02:30 UTC');

    const ethLevels: SignalLevels = {
      unitPct: 0.013,
      sl1Pct: 0.013,
      sl2Pct: 0.026,
      tp1Pct: 0.026,
      tp2Pct: 0.052,
      flooredOrCapped: false,
      bars: 1001,
      tick: 0.01,
      tp1: 1731.55,
      tp2: 1685.32,
      sl1: 1800.89,
      sl2: 1824,
    };
    const ethSignal = {
      symbol: 'ETHUSDT',
      side: 'short' as const,
      entryPrice: 1777.774374,
      entryT: Date.UTC(2026, 10, 20, 0, 0),
      timeStopAt: Date.UTC(2026, 10, 20, 16, 0),
      levels: ethLevels,
      reasons: managedReasons,
      postable: 'normal' as const,
      managed: null,
    };
    const ctrl = recordOutput(formatSignalMessage({ signal: ethSignal, rule: CONTROL, lateMinutes: 0, maxChars: 4096 })).split('\n');
    expect(ctrl).toContain('🎯 TP1 (not traded): 1731.55 (+2.60%)');
    expect(ctrl).toContain('🎯 TP2 (not traded): 1685.32 (+5.20%)');
    expect(ctrl).toContain('🛑 SL1 (not traded): 1800.89 (-1.30%)');
    expect(ctrl).toContain('🛑 SL2 (not traded): 1824.00 (-2.60%)');

    // A stored fraction that is deliberately wrong changes nothing: it is not read.
    const wrong = recordOutput(
      formatSignalMessage({
        signal: { ...ethSignal, levels: { ...ethLevels, tp1Pct: 0.5, tp2Pct: 0.5, sl1Pct: 0.5, sl2Pct: 0.5 } },
        rule: CONTROL,
        lateMinutes: 0,
        maxChars: 4096,
      })
    );
    expect(wrong).toBe(ctrl.join('\n'));
    const wrongTouch = recordOutput(
      formatTouchMessage({
        signal: { symbol: 'ETHUSDT', side: 'short', entryPrice: 1777.774374, levels: { ...ethLevels, sl2Pct: 0.5 }, timeStopAt: null },
        rule: CONTROL,
        newlyTouched: ['sl2'],
        touches: { ...emptyTouches, sl2T: at },
        at,
      })
    ).split('\n');
    expect(wrongTouch).toContain('🛑 SL2 touched: 1824.00 (-2.60%) at 2026-11-20 02:30 UTC');
  });

  it('57. Exit reason words: each stored reason is read in plain words, built from the engine`s own reasons where it can, and an unknown reason is printed unchanged.', () => {
    const closed = (exitReason: string | null) => ({
      exitT: Date.UTC(2026, 10, 20, 4, 5, 41),
      exitPrice: 0.1489,
      exitReason,
      realisedPnl: 2.0752965,
      grossPct: 0.0214863,
      exitKind: 'limit' as const,
    });
    const record: SignalRecord = { closed: 2, firstTarget: 0, firstStop: 0, firstNeither: 2, touched: { tp1: 0, tp2: 0, sl1: 0, sl2: 0 }, meanGrossPct: 0.0104 };
    const reasonLine = (reason: string | null, rule: SignalRule): string =>
      recordOutput(
        formatCloseMessage({
          signal: {
            symbol: 'ADAUSDT',
            side: 'short',
            entryPrice: 0.15216956,
            levels: adaLevels,
            touches: emptyTouches,
            closed: closed(reason),
            demo: { entryAvg: null, exitAvg: null },
          },
          rule,
          record,
        })
      ).split('\n')[3];

    expect(reasonLine('reading fell back: -21.09 > 30th pct -28.25', PC90D)).toBe(
      'Exit reason: price composite -21.09 rose above its 30th percentile -28.25'
    );
    expect(reasonLine('reading fell back: 55.10 < 60th pct 58.20', T80D)).toBe(
      'Exit reason: trend reading 55.10 fell below its 60th percentile 58.20'
    );
    expect(reasonLine('reading crossed zero: 1.25', PC90D)).toBe('Exit reason: price composite crossed 0 (1.25)');
    expect(reasonLine('direction turned: SuperTrend up', STFD)).toBe('Exit reason: SuperTrend turned up');
    expect(reasonLine(TIME_STOP_REASON, T80D)).toBe('Exit reason: time limit reached');
    expect(reasonLine(TIME_STOP_REASON, CONTROL)).toBe('Exit reason: time stop reached');
    expect(reasonLine(PROTECTIVE_STOP_REASON, T80D)).toBe('Exit reason: stop hit');
    // Engine version 8: a stop the trail had moved.
    expect(reasonLine(TRAILING_STOP_REASON, T80D)).toBe('Exit reason: trailing stop hit');
    expect(reasonLine(null, T80D)).toBe('Exit reason: not recorded');
    expect(reasonLine('', T80D)).toBe('Exit reason: not recorded');
    expect(reasonLine('operator flatten', T80D)).toBe('Exit reason: operator flatten');
    expect(reasonLine('reading fell back: abc > 30th pct -28.25', PC90D)).toBe('Exit reason: reading fell back: abc > 30th pct -28.25');
    // Only a whole reason is put into words: anything before or after it leaves the text as stored.
    for (const odd of [
      'reading fell back: -21.09 > 30th pct -28.25 and more',
      'old reading fell back: -21.09 > 30th pct -28.25',
      'reading crossed zero: 1.25 and more',
      'old reading crossed zero: 1.25',
      'direction turned: SuperTrend up again',
      'old direction turned: SuperTrend up',
    ]) {
      expect(reasonLine(odd, PC90D)).toBe(`Exit reason: ${odd}`);
    }
    // A rule without exit words names the reading generically.
    expect(reasonLine('reading crossed zero: 1.25', CONTROL)).toBe('Exit reason: reading crossed 0 (1.25)');

    // The engine's own reasons, so the engine and the words cannot drift apart.
    const barMs = 14_400_000;
    const barT = barMs * 1000;
    const params: InfoExitParams = { lookbackBars: 20, minReadings: 10, upperQ: 0.8, lowerQ: 0.2, exitShift: 0.2 };
    const history = Array.from({ length: 20 }, (_, i) => ({ barT: barT - (20 - i) * barMs, value: i - 10 }));
    const engineReason = (side: 'long' | 'short', reading: number): string => {
      const res = infoExits({
        params,
        barT,
        barMs,
        readings: [{ symbol: 'BTCUSDT', reading, history, windowReadFailed: false }],
        open: [{ positionId: 'p', symbol: 'BTCUSDT', side, exitPending: false }],
      });
      expect(res.exits).toHaveLength(1);
      return res.exits[0].reason;
    };
    const wordsPattern = /^Exit reason: .+ (rose above|fell below) its \d+(st|nd|rd|th) percentile -?\d+\.\d\d$/;
    const shortReason = engineReason('short', -1);
    const longReason = engineReason('long', 1.3);
    expect(shortReason.startsWith('reading fell back: ')).toBe(true);
    expect(longReason.startsWith('reading fell back: ')).toBe(true);
    const shortLine = reasonLine(shortReason, PC90D);
    const longLine = reasonLine(longReason, T80D);
    expect(shortLine).not.toBe(`Exit reason: ${shortReason}`);
    expect(longLine).not.toBe(`Exit reason: ${longReason}`);
    expect(shortLine).toMatch(wordsPattern);
    expect(longLine).toMatch(wordsPattern);
    expect(shortLine).toContain('rose above');
    expect(longLine).toContain('fell below');

    const turned = directionExits({
      readings: [{ symbol: 'BTCUSDT', direction: -1 }],
      open: [{ positionId: 'p', symbol: 'BTCUSDT', side: 'long', exitPending: false }],
    });
    expect(turned.exits).toHaveLength(1);
    const turnedLine = reasonLine(turned.exits[0].reason, STFD);
    expect(turnedLine).not.toBe(`Exit reason: ${turned.exits[0].reason}`);
    expect(turnedLine).toMatch(/^Exit reason: \S+ turned (up|down)$/);
  });

  it('58. The close icon follows the net result rounded to cents, and the kind suffix stays on line 3 of a managed close.', () => {
    const record: SignalRecord = { closed: 2, firstTarget: 0, firstStop: 0, firstNeither: 2, touched: { tp1: 0, tp2: 0, sl1: 0, sl2: 0 }, meanGrossPct: 0.0104 };
    const closeLines = (
      realisedPnl: number | undefined,
      rule: SignalRule,
      exitKind: 'limit' | 'market' | null
    ): string[] =>
      recordOutput(
        formatCloseMessage({
          signal: {
            symbol: 'ADAUSDT',
            side: 'short',
            entryPrice: 0.15216956,
            levels: adaLevels,
            touches: emptyTouches,
            closed: {
              exitT: Date.UTC(2026, 10, 20, 4, 5, 41),
              exitPrice: 0.1489,
              exitReason: TIME_STOP_REASON,
              realisedPnl: realisedPnl as number,
              grossPct: 0.0214863,
              exitKind,
            },
            demo: { entryAvg: null, exitAvg: null },
          },
          rule,
          record,
        })
      ).split('\n');

    expect(closeLines(2.0752965, T80D, 'limit')[2].startsWith('✅ CLOSED at')).toBe(true);
    expect(closeLines(-0.14633774, T80D, 'limit')[2].startsWith('❌ CLOSED at')).toBe(true);
    expect(closeLines(0.004, T80D, 'limit')[2].startsWith('➖ CLOSED at')).toBe(true);
    expect(closeLines(-0.004, T80D, 'limit')[2].startsWith('➖ CLOSED at')).toBe(true);
    expect(closeLines(0, T80D, 'limit')[2].startsWith('➖ CLOSED at')).toBe(true);
    expect(closeLines(undefined, T80D, 'limit')[2].startsWith('➖ CLOSED at')).toBe(true);

    expect(closeLines(2.0752965, PC90D, 'limit')[2]).toBe('✅ CLOSED at 0.1489 on 2026-11-20 04:05 UTC (limit fill)');
    expect(closeLines(2.0752965, PC90D, 'market')[2]).toBe('✅ CLOSED at 0.1489 on 2026-11-20 04:05 UTC (market)');
    expect(closeLines(2.0752965, PC90D, null)[2]).toBe('✅ CLOSED at 0.1489 on 2026-11-20 04:05 UTC');
    expect(closeLines(2.0752965, CONTROL, 'limit')[2]).toBe('✅ CLOSED at 0.1489 on 2026-11-20 04:05 UTC');
  });

  it('59. Touch message ending: a managed rule names its time limit, a CONTROL rule its exit, and a missing time stop only that it is still open. Each says that the level is not traded.', () => {
    const at = Date.UTC(2026, 10, 20, 2, 30);
    const touchLast = (rule: SignalRule, timeStopAt: number | null): string => {
      const lines = recordOutput(
        formatTouchMessage({
          signal: { symbol: 'ADAUSDT', side: 'short', entryPrice: 0.15216956, levels: adaLevels, timeStopAt },
          rule,
          newlyTouched: ['tp1'],
          touches: { ...emptyTouches, tp1T: at },
          at,
        })
      ).split('\n');
      return lines[lines.length - 1];
    };
    const limitAt = Date.UTC(2026, 10, 20, 16, 0);
    expect(touchLast(PC90D, limitAt)).toBe('Not traded, still open, time limit 2026-11-20 16:00 UTC');
    expect(touchLast(PC90D, null)).toBe('Not traded, still open');
    expect(touchLast(CONTROL, limitAt)).toBe('Not traded, still open, exits 2026-11-20 16:00 UTC');
    expect(touchLast(CONTROL, null)).toBe('Not traded, still open');
  });

  it('60. A full PC90-DYN close, character for character.', () => {
    const record: SignalRecord = { closed: 2, firstTarget: 0, firstStop: 0, firstNeither: 2, touched: { tp1: 0, tp2: 0, sl1: 0, sl2: 0 }, meanGrossPct: 0.0104 };
    const text = recordOutput(
      formatCloseMessage({
        signal: {
          symbol: 'ADAUSDT',
          side: 'short',
          entryPrice: 0.15216956,
          levels: adaLevels,
          touches: emptyTouches,
          closed: {
            exitT: Date.UTC(2026, 10, 20, 4, 5, 41),
            exitPrice: 0.1489,
            exitReason: 'reading fell back: -21.09 > 30th pct -28.25',
            realisedPnl: 2.0752965352056227,
            grossPct: 0.021486294630805296,
            exitKind: 'limit',
          },
          demo: { entryAvg: null, exitAvg: null },
        },
        rule: PC90D,
        record,
      })
    );
    expect(text).toBe(
      'RULE: PC90-DYN\n' +
        'ADA/USDT Short, entry 0.1522\n' +
        '✅ CLOSED at 0.1489 on 2026-11-20 04:05 UTC (limit fill)\n' +
        'Exit reason: price composite -21.09 rose above its 30th percentile -28.25\n' +
        'Result: +2.15% before costs, +2.08 USDT net of fees and funding\n' +
        'Levels touched: none\n' +
        '📊 Record: 2 closed, mean +1.04% before costs.'
    );
  });

  // Follower replies: fixtures of tests 61 to 64.
  const followerTrade = (over: Partial<LiveTradeRecord> = {}): LiveTradeRecord => ({
    venue: 'demo',
    tradeId: 'pos-follow',
    book: 'pc90d',
    ruleId: 'pc90d-price4-tail-managed-perp-4h',
    engineVersion: 8,
    symbol: 'ETHUSDT',
    side: 'short',
    paper: { entryPrice: 1683.6, entryT: 1000, qty: 0.122, stopPrice: 1728.59, signalBarT: null, reason: null },
    active: false,
    phase: 'closed',
    endReason: null,
    plan: null,
    recovery: null,
    leverageConfirmed: 23,
    leverageConfirmedAt: 1000,
    entry: { qty: 0.122, avgPrice: 1683.60557, t: 1000 },
    stop: { clientAlgoId: 'ls0-x', algoId: 1, triggerPrice: 1728.59, qty: 0.122, seq: 0, confirmedAt: 1000 },
    venueLiqPrice: 1748.15,
    closeCause: 'paper_exit',
    closeStartedAt: 2000,
    flatAt: 2100,
    closeSeq: 1,
    result: { pnl: 2.4, commission: 0.2, funding: 0.01, net: 2.21, fills: 3, unmatchedFills: 0, fundingMissing: false, readAt: 2200 },
    createdAt: 1000,
    updatedAt: 2200,
    ...over,
  });
  const followerExit = (price: number): LiveOrderRecord => ({
    venue: 'demo',
    clientId: 'lx1-x',
    tradeId: 'pos-follow',
    kind: 'exit',
    symbol: 'ETHUSDT',
    side: 'buy',
    qty: 0.122,
    reduceOnly: true,
    triggerPrice: null,
    status: 'filled',
    reason: null,
    venueCode: null,
    venueOrderId: 9,
    triggeredOrderId: null,
    venueStatus: 'FILLED',
    executedQty: 0.122,
    avgPrice: price,
    venueBid: null,
    venueAsk: null,
    attempts: 1,
    claimedBy: null,
    claimedAt: null,
    sentAt: 2000,
    venueT: 2000,
    createdAt: 2000,
    updatedAt: 2000,
  });
  const followerSignal = { symbol: 'ETHUSDT', side: 'short' as const };

  it('61. The follower entry reply, character for character: an ETH short of PC90-DYN at 23x. A planned (not filled) trade reads its sized margin and n/a for what is not known, never a 0.', () => {
    const text = recordOutput(
      formatFollowerEntryMessage({ signal: followerSignal, rule: PC90D, venue: 'demo', figures: liveTradeFigures(followerTrade()) })
    );
    expect(text).toBe(
      'RULE: PC90-DYN\n' +
        'ETH/USDT Short\n' +
        '⚡ Demo 23x, margin 8.93 USDT (at entry), notional 205.40 USDT\n' +
        'Entry 1683.61, stop 1728.59 = -61.5% of margin before costs\n' +
        'Liquidation 1748.15'
    );

    const live = recordOutput(
      formatFollowerEntryMessage({ signal: followerSignal, rule: PC90D, venue: 'live', figures: liveTradeFigures(followerTrade()) })
    );
    expect(live.split('\n')[2]).toBe('⚡ Live 23x, margin 8.93 USDT (at entry), notional 205.40 USDT');

    const sized = recordOutput(
      formatFollowerEntryMessage({
        signal: followerSignal,
        rule: PC90D,
        venue: 'demo',
        figures: liveTradeFigures(
          followerTrade({
            entry: null,
            stop: null,
            venueLiqPrice: null,
            leverageConfirmed: null,
            plan: {
              touch: 1683,
              stopPrice: 1728.59,
              stopDistance: 45,
              buffer: 1,
              required: 10,
              mmr: 0.05,
              bracketMaxLeverage: 25,
              bracketNotionalCap: 50000,
              leverage: 22.5,
              availableBalance: 100,
              marginInUse: 0,
              sizingBalance: 100,
              baseMargin: 10,
              recoveryNotional: 0,
              margin: 9.1,
              capped: false,
              notional: 204.75,
              qty: 0.121,
            },
          })
        ),
      })
    );
    expect(sized.split('\n').slice(2)).toEqual([
      '⚡ Demo 22.5x, margin 9.10 USDT (sized), notional 204.75 USDT',
      'Entry n/a, stop 1728.59',
      'Liquidation n/a',
    ]);

    const empty = recordOutput(
      formatFollowerEntryMessage({
        signal: followerSignal,
        rule: PC90D,
        venue: 'demo',
        figures: liveTradeFigures(followerTrade({ entry: null, stop: null, venueLiqPrice: null, leverageConfirmed: null, plan: null })),
      })
    );
    expect(empty.split('\n').slice(2)).toEqual(['⚡ Demo n/ax, margin n/a, notional n/a USDT', 'Entry n/a, stop n/a', 'Liquidation n/a']);
  });

  it('62. The follower skip reply, character for character, and a plain-words line for every end reason (unknown ones print with spaces).', () => {
    expect(recordOutput(formatFollowerSkipMessage({ signal: followerSignal, rule: PC90D, venue: 'demo', endReason: 'halted' }))).toBe(
      'RULE: PC90-DYN\nETH/USDT Short\n⚡ Demo: not followed (follower halted)'
    );
    expect(recordOutput(formatFollowerSkipMessage({ signal: followerSignal, rule: PC90D, venue: 'live', endReason: 'below_min_notional' }))).toContain(
      '⚡ Live: not followed (below the minimum order)'
    );
    expect(formatFollowerSkipMessage({ signal: followerSignal, rule: PC90D, venue: 'demo', endReason: 'no_balance' })).toContain('(no balance)');
    expect(formatFollowerSkipMessage({ signal: followerSignal, rule: PC90D, venue: 'demo', endReason: 'over_bracket' })).toContain(
      '(size above the leverage bracket)'
    );
    expect(formatFollowerSkipMessage({ signal: followerSignal, rule: PC90D, venue: 'demo', endReason: 'some_new_reason' })).toContain(
      '(some new reason)'
    );
    for (const reason of LIVE_END_REASONS) {
      const line = formatFollowerSkipMessage({ signal: followerSignal, rule: PC90D, venue: 'demo', endReason: reason }).split('\n')[2];
      expect(line).toMatch(/^⚡ Demo: not followed \([a-z0-9 ]+\)$/);
      expect(line).not.toContain('_');
    }
  });

  it('63. The follower close reply, character for character: the venue stop fired first, the paper exit, a missing funding read, a missing result (net n/a, never 0) and a missing exit price.', () => {
    const stopFirst = followerTrade({
      closeCause: 'stop_fired',
      result: { pnl: -6, commission: 1, funding: -0.05130651, net: -7.05130651, fills: 3, unmatchedFills: 0, fundingMissing: false, readAt: 2200 },
    });
    const first = recordOutput(
      formatFollowerCloseMessage({
        signal: followerSignal,
        rule: PC90D,
        venue: 'demo',
        trade: stopFirst,
        figures: liveTradeFigures(stopFirst, [{ ...followerExit(1728.6), kind: 'stop' }]),
      })
    );
    expect(first).toBe(
      'RULE: PC90-DYN\n' +
        'ETH/USDT Short\n' +
        '⚡ Demo closed: venue stop fired before the paper exit\n' +
        'Exit 1728.60, net -7.05 USDT (-79.0% of margin)'
    );

    const paper = followerTrade();
    expect(
      recordOutput(
        formatFollowerCloseMessage({
          signal: followerSignal,
          rule: PC90D,
          venue: 'live',
          trade: paper,
          figures: liveTradeFigures(paper, [followerExit(1670)]),
        })
      )
    ).toBe(
      'RULE: PC90-DYN\n' +
        'ETH/USDT Short\n' +
        '⚡ Live closed: with the paper exit\n' +
        'Exit 1670.00, net +2.21 USDT (+24.7% of margin)'
    );

    const noFunding = followerTrade({
      result: { pnl: 2.4, commission: 0.2, funding: 0, net: 2.2, fills: 3, unmatchedFills: 0, fundingMissing: true, readAt: 2200 },
    });
    expect(
      formatFollowerCloseMessage({ signal: followerSignal, rule: PC90D, venue: 'demo', trade: noFunding, figures: liveTradeFigures(noFunding, [followerExit(1670)]) }).split('\n')[3]
    ).toBe('Exit 1670.00, net +2.20 USDT (+24.6% of margin) (funding missing)');

    const noResult = followerTrade({ closeCause: 'stop_fired', result: null });
    const unread = recordOutput(
      formatFollowerCloseMessage({
        signal: followerSignal,
        rule: PC90D,
        venue: 'demo',
        trade: noResult,
        figures: liveTradeFigures(noResult, [{ ...followerExit(1728.6), kind: 'stop' }]),
      })
    );
    expect(unread).toBe(
      'RULE: PC90-DYN\n' +
        'ETH/USDT Short\n' +
        '⚡ Demo closed: venue stop fired before the paper exit\n' +
        'Exit 1728.60, net n/a'
    );

    expect(
      formatFollowerCloseMessage({ signal: followerSignal, rule: PC90D, venue: 'demo', trade: noResult, figures: liveTradeFigures(noResult) }).split('\n')[3]
    ).toBe('Exit n/a, net n/a');

    const words = (cause: LiveTradeRecord['closeCause']): string => {
      const trade = followerTrade({ closeCause: cause });
      return formatFollowerCloseMessage({ signal: followerSignal, rule: PC90D, venue: 'demo', trade, figures: liveTradeFigures(trade) }).split('\n')[2];
    };
    expect(words('stop_through')).toBe('⚡ Demo closed: stop already through at placement');
    expect(words('stop_refused')).toBe('⚡ Demo closed: stop refused');
    expect(words('no_stop_timeout')).toBe('⚡ Demo closed: no stop in time');
    expect(words('liq_inside_stop')).toBe('⚡ Demo closed: liquidation inside the stop');
    expect(words('liquidated')).toBe('⚡ Demo closed: liquidated');
    expect(words('flatten')).toBe('⚡ Demo closed: flatten');
    expect(words(null)).toBe('⚡ Demo closed');
  });

  it('64. The legend holds no emoji and names the follower lines in words.', () => {
    const legend = formatLegendMessage();
    expect(legend).not.toMatch(/\p{Extended_Pictographic}/u);
    expect(legend).toContain(
      "Lines with a lightning bolt come from the follower's own demo account (PC90-DYN, MT90-DYN, STF-DYN, T80-X): leverage, margin, liquidation and result as a % of margin."
    );
    expect(legend).not.toContain('repeated on the demo venue');
    // A legend of rules the follower does not follow has no such sentence.
    expect(formatLegendMessage([CONTROL, P1A, T80D])).not.toContain('lightning bolt');
  });

  it('65. A PC90-TP signal, character for character: the Stop and the Target lines, no TP1, TP2, SL1 or SL2. A PC90-DYN signal of the same data keeps its overlay TP lines.', () => {
    const levels: SignalLevels = {
      unitPct: 0.0133,
      sl1Pct: 0.0133,
      sl2Pct: 0.0267,
      tp1Pct: 0.0267,
      tp2Pct: 0.0534,
      flooredOrCapped: false,
      bars: 1001,
      tick: 0.01,
      tp1: 1638.63,
      tp2: 1593.65,
      sl1: 1706.1,
      sl2: 1728.59,
    };
    const reasons: SignalReasons = {
      lines: [
        'v8 price composite on perp 4h bars -37.34 below its 180-day 10th percentile -30.10; limit filled',
        'Trend -57.1 (weight 3/7)',
      ],
      source: 'categories',
      parityOk: null,
      dScore: null,
    };
    const signal = (managed: TraderSignalRecord['managed']) => ({
      symbol: 'ETHUSDT',
      side: 'short' as const,
      entryPrice: 1683.61,
      entryT: Date.UTC(2026, 10, 22, 8, 0),
      timeStopAt: Date.UTC(2026, 10, 23, 8, 0),
      levels,
      reasons,
      postable: 'normal' as const,
      managed,
    });
    const PC90P = SIGNAL_RULES.find((r) => r.tag === 'PC90-TP')!;
    const text = recordOutput(
      formatSignalMessage({
        signal: signal({ stopPrice: 1728.59, targetPrice: 1638.63, entryKind: 'limit' }),
        rule: PC90P,
        lateMinutes: 0,
        maxChars: 4096,
      })
    );
    expect(text).toBe(
      [
        '🔔 SIGNAL',
        '',
        'RULE: PC90-TP',
        "DESCRIPTION: v8 price composite (trend, momentum, volume, volatility) of the closed 4h bar in the coin's top 10% of the last 180 days and above 0 (Long), or bottom 10% and below 0 (Short). Limit entry, real stop, real take-profit at the stop's distance, exits when the composite fades or after 24h.",
        'PAIR: ETH/USDT',
        'DIRECTION: 🔴 Short',
        'Entry Price: 1683.61 (limit fill)',
        '🛑 Stop: 1728.59 (-2.67%)',
        '🎯 Target: 1638.63 (+2.67%)',
        '⏰ Exit: at a 4h close when the price composite rises above its 30th percentile or to 0, by 2026-11-23 08:00 UTC at the latest',
        '',
        'Reason',
        '- v8 price composite on perp 4h bars -37.34 below its 180-day 10th percentile -30.10',
        '- Trend -57.1 (weight 3/7)',
      ].join('\n')
    );
    expect(text).not.toMatch(/TP1|TP2|SL1|SL2/);

    // Without a target the same rule data keeps the overlay lines, as every other managed rule does.
    const noTarget = recordOutput(
      formatSignalMessage({
        signal: signal({ stopPrice: 1728.59, entryKind: 'limit' }),
        rule: PC90D,
        lateMinutes: 0,
        maxChars: 4096,
      })
    ).split('\n');
    expect(noTarget).toContain('🎯 TP1 (not traded): 1638.63 (+2.67%)');
    expect(noTarget).toContain('🎯 TP2 (not traded): 1593.65 (+5.34%)');
    expect(noTarget.some((l) => l.includes('Target'))).toBe(false);

    // A target with no levels read still prints the Target line and no 'Levels: unavailable' line.
    const noLevels = recordOutput(
      formatSignalMessage({
        signal: { ...signal({ stopPrice: 1728.59, targetPrice: 1638.63, entryKind: 'limit' }), levels: null },
        rule: PC90P,
        lateMinutes: 0,
        maxChars: 4096,
      })
    );
    expect(noLevels).toContain('🎯 Target: 1638.63 (+2.67%)');
    expect(noLevels).not.toContain('Levels: unavailable');
  });

  it('66. The take-profit close reads "take-profit hit", and the two take-profit rules carry their own tags, descriptions and legend line.', () => {
    const record: SignalRecord = { closed: 1, firstTarget: 0, firstStop: 0, firstNeither: 1, touched: { tp1: 0, tp2: 0, sl1: 0, sl2: 0 }, meanGrossPct: 0.0267 };
    const PC90P = SIGNAL_RULES.find((r) => r.tag === 'PC90-TP')!;
    const T80EP_TP = SIGNAL_RULES.find((r) => r.tag === 'T80-EP-TP')!;
    const close = recordOutput(
      formatCloseMessage({
        signal: {
          symbol: 'ETHUSDT',
          side: 'short',
          entryPrice: 1683.61,
          levels: null,
          touches: emptyTouches,
          closed: {
            exitT: Date.UTC(2026, 10, 22, 12, 30),
            exitPrice: 1638.63,
            exitReason: TAKE_PROFIT_REASON,
            realisedPnl: 4.1,
            grossPct: 0.0267,
            exitKind: 'market',
          },
          demo: { entryAvg: null, exitAvg: null },
          managed: { stopPrice: 1728.59, targetPrice: 1638.63, entryKind: 'limit' },
        },
        rule: PC90P,
        record,
      })
    ).split('\n');
    // A take-profit book never showed TP1, TP2, SL1 or SL2, so its close has no "Levels touched" line.
    expect(close).toEqual([
      'RULE: PC90-TP',
      'ETH/USDT Short, entry 1683.61',
      '✅ CLOSED at 1638.63 on 2026-11-22 12:30 UTC (market)',
      'Exit reason: take-profit hit',
      'Result: +2.67% before costs, +4.10 USDT net of fees and funding',
      '📊 Record: 1 closed, mean +2.67% before costs.',
    ]);
    expect(close.some((l) => l.startsWith('Levels touched'))).toBe(false);

    // The same close of a managed rule with no target keeps its "Levels touched" line.
    const twinClose = recordOutput(
      formatCloseMessage({
        signal: {
          symbol: 'ETHUSDT',
          side: 'short',
          entryPrice: 1683.61,
          levels: null,
          touches: emptyTouches,
          closed: {
            exitT: Date.UTC(2026, 10, 22, 12, 30),
            exitPrice: 1638.63,
            exitReason: TAKE_PROFIT_REASON,
            realisedPnl: 4.1,
            grossPct: 0.0267,
            exitKind: 'market',
          },
          demo: { entryAvg: null, exitAvg: null },
          managed: { stopPrice: 1728.59, entryKind: 'limit' },
        },
        rule: PC90D,
        record,
      })
    ).split('\n');
    expect(twinClose).toContain('Levels touched: none');

    expect(TAKE_PROFIT_REASON).toBe('take profit');
    expect(PC90P.description).toBe(describeTailRule(PC90P_RULE));
    expect(T80EP_TP.description).toBe(describeTailRule(T80EP_RULE));
    expect(PC90P.description).toContain("real take-profit at the stop's distance");
    expect(PC90P.description).not.toContain('TP is not traded');
    expect(PC90P.exit).toEqual({ reading: 'price composite', upperPct: 70, lowerPct: 30 });
    expect(T80EP_TP.exit).toEqual({ reading: 'trend reading', upperPct: 60, lowerPct: 40 });
    // The text of every rule without a target is unchanged.
    expect(describeTailRule(PC90D_RULE)).toContain('Limit entry, real stop, exits when the composite fades or after 24h. TP is not traded.');
    expect(describeTailRule(T80E_RULE)).toContain('Limit entry, real stop, exits when the trend fades or after 24h. TP is not traded.');

    const legend = recordOutput(formatLegendMessage());
    expect(legend).toContain(
      "PC90-TP and T80-EP-TP are PC90-DYN and T80-EP with a take-profit at the stop's distance from the fill, closed at market."
    );
    // Said once, in one line: the twins have no rule line of their own, which keeps the legend inside one message.
    expect(legend).not.toContain(`${PC90P.tag}: ${PC90P.description}`);
    expect(legend).toContain('one of eleven paper rules');
    expect(legend).not.toMatch(/\p{Extended_Pictographic}/u);

    // A take-profit rule given without its twin keeps its full line and the whole sentence.
    const alone = recordOutput(formatLegendMessage([CONTROL, PC90P]));
    expect(alone).toContain(`${PC90P.tag}: ${PC90P.description}`);
    expect(alone).toContain("PC90-TP closes the whole position at market when the price reaches the take-profit, at the stop's distance from the fill.");
  });

  it('67. TP1 and TP2, and SL1 and SL2 of a rule without a stop, say that they are not traded. A real Stop and a real Target never say it, and a touch reply says it once.', () => {
    const at = Date.UTC(2026, 10, 20, 2, 30);
    for (const rule of SIGNAL_RULES) {
      const hasTarget = rule.description.includes('real take-profit');
      const lines = recordOutput(
        formatSignalMessage({
          signal: {
            symbol: 'ADAUSDT',
            side: 'short',
            entryPrice: 0.15216956,
            entryT: Date.UTC(2026, 10, 20, 0, 1),
            timeStopAt: Date.UTC(2026, 10, 21, 0, 0),
            levels: adaLevels,
            reasons: { lines: ['a reason'], source: 'categories', parityOk: null, dScore: null },
            postable: 'normal',
            managed: rule.managed ? { stopPrice: 0.1585, ...(hasTarget ? { targetPrice: 0.1458 } : {}), entryKind: 'limit' } : null,
          },
          rule,
          lateMinutes: 0,
          maxChars: 4096,
        })
      ).split('\n');
      const marked = lines.filter((l) => l.includes('(not traded)')).map((l) => l.split(' (not traded): ')[0]);
      expect([rule.tag, marked]).toEqual([rule.tag, hasTarget ? [] : rule.managed ? ['🎯 TP1', '🎯 TP2'] : ['🎯 TP1', '🎯 TP2', '🛑 SL1', '🛑 SL2']]);

      const touch = recordOutput(
        formatTouchMessage({
          signal: { symbol: 'ADAUSDT', side: 'short', entryPrice: 0.15216956, levels: adaLevels, timeStopAt: null },
          rule,
          newlyTouched: ['tp1'],
          touches: { ...emptyTouches, tp1T: at },
          at,
        })
      );
      expect(touch.match(/not traded/gi)).toHaveLength(1);
    }
  });

  it('28. Every output holds only the thirteen allowed emoji (the twelve of before and the follower bolt) (no variation selector), no em dash or en dash, is at most 4096 characters long, and the legend holds no emoji at all.', () => {
    expect(outputsToAudit.length).toBeGreaterThan(10);
    const dashRegex = /[\u2014\u2013]/;
    const allowed = new Set(['🔔', '⏳', '🟢', '🔴', '🛑', '🎯', '⏰', '🧪', '✅', '❌', '➖', '📊', '⚡']);
    const variationSelector = '\uFE0F';

    for (const output of outputsToAudit) {
      expect(output).not.toMatch(dashRegex);
      expect(output).not.toContain(variationSelector);
      for (const found of output.match(/\p{Extended_Pictographic}/gu) ?? []) {
        expect(allowed.has(found)).toBe(true);
      }
      expect(output.length).toBeLessThanOrEqual(4096);
    }
    expect(formatLegendMessage()).not.toMatch(/\p{Extended_Pictographic}/u);
    expect(formatLegendMessage()).not.toContain(variationSelector);
  });
});
