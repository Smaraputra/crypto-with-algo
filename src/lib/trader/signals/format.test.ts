import { describe, it, expect } from 'vitest';
import { CONTROL_RULE } from '@/lib/trader/rules';
import { P1A_RULE, T80_RULE, T80D_RULE } from '@/lib/trader/rules-tail';
import { computeStopUnit } from '@/lib/trader/stop-unit';
import type { OHLCV } from '@/types/market';
import { DEMO_BOOK } from '@/lib/trader/demo/types';
import type { SignalLevelKey, SignalLevels, SignalReasons, TraderSignalRecord } from './types';
import {
  SIGNAL_RULES,
  SIGNAL_STATUS_LINE,
  SIGNAL_STATUS_LINE_P1A,
  SIGNAL_STATUS_LINE_T80D,
  signalRuleOf,
} from './types';
import type { SignalRecord } from './record';
import {
  formatSignalMessage,
  formatTouchMessage,
  formatDemoEntryMessage,
  formatCloseMessage,
  formatLegendMessage,
  formatTestMessage,
} from './format';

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
      'SIGNAL\n\n' +
      'RULE: CONTROL\n' +
      'PAIR: XRP/USDT\n' +
      'DIRECTION: Long\n' +
      'Entry Price: 0.9712\n' +
      'TP1: 0.9906 (+2.00%)\n' +
      'TP2: 1.0100 (+4.00%)\n' +
      'SL1: 0.9615 (-1.00%)\n' +
      'SL2: 0.9518 (-2.00%)\n\n' +
      'Reason\n' +
      '- v8 composite on perp 4h bars 31.20 above +28\n' +
      '- Trend +44.0: Price above SMA50 & SMA200, golden cross\n\n' +
      'Time stop: 2026-11-18 08:00 UTC (the paper trade exits here)\n' +
      'Status: unvalidated paper rule. v8 measured: no edge. TP and SL exits on it raised the win rate, not the result.';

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
    expect(text).toContain('DIRECTION: Short');
    expect(text).toContain('TP1: 0.9518 (+2.00%)');
    expect(text).toContain('TP2: 0.9324 (+4.00%)');
    expect(text).toContain('SL1: 0.9809 (-1.00%)');
    expect(text).toContain('SL2: 0.9906 (-2.00%)');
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
    expect(lateText.startsWith('LATE: entry was 12 min ago\n\nSIGNAL')).toBe(true);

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
    expect(noLevelsText).not.toContain('TP1:');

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
    expect(flooredText).toContain('SL2: 0.9518 (-2.00%) (floor)');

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
    expect(noTimeStopText).toContain('Time stop: not set');
  });

  it('22. maxChars too small: reason lines are dropped from the end, the first reason and the status line stay, and the result is never longer than maxChars.', () => {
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
    expect(cutOutput).toContain('Status: unvalidated paper rule');

    // Tighter maxChars where even first reason line must be cut with ...
    const tightMax = full.length - 95;
    const veryCut = recordOutput(formatSignalMessage({ signal, rule: CONTROL, lateMinutes: 0, maxChars: tightMax }));
    expect(veryCut.length).toBeLessThanOrEqual(tightMax);
    // The cut keeps as much of the first reason as fits: not one character is given away.
    expect(veryCut.length).toBe(tightMax);
    expect(veryCut).toContain('- First reason line w...\n');
    expect(veryCut).toContain('First reason');
    expect(veryCut).toContain('...');
    expect(veryCut).toContain('Status: unvalidated paper rule');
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
    const signal: Pick<TraderSignalRecord, 'symbol' | 'side' | 'entryPrice' | 'levels'> = {
      symbol: 'XRPUSDT',
      side: 'long',
      entryPrice: 0.9712,
      levels: sampleLevels,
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
      'TP1 touched: 0.9906 (+2.00%) at 2026-11-17 19:14 UTC\n' +
      'Overlay level. The paper trade has no target and is still open.';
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
      'SL1 touched: 0.9615 (-1.00%) at 2026-11-17 19:14 UTC\n' +
      'Overlay level. The paper trade has no stop and is still open.';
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
      'SL1 touched: 0.9615 (-1.00%) at 2026-11-17 19:14 UTC\n' +
      'TP1 touched: 0.9906 (+2.00%) at 2026-11-17 19:14 UTC\n' +
      'A target and a stop were touched inside one minute bar. Their order is not known, the stop is counted first.\n' +
      'Overlay levels. The paper trade has no target and no stop and is still open.';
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
        'TP1 touched: 0.9906 (+2.00%) at 2026-11-17 19:14 UTC\n' +
        'TP2 touched: 1.0100 (+4.00%) at 2026-11-17 20:03 UTC\n' +
        'Overlay level. The paper trade has no target and is still open.'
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
    expect(fallback).toContain('TP1 touched: 0.9906 (+2.00%) at 2026-11-17 21:30 UTC');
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
        signal: { symbol: 'XRPUSDT', side: 'short', entryPrice: 0.9712, levels: shortLevels },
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
        'SL1 touched: 0.9809 (-1.00%) at 2026-11-17 19:14 UTC\n' +
        'SL2 touched: 0.9906 (-2.00%) at 2026-11-17 19:14 UTC\n' +
        'Overlay level. The paper trade has no stop and is still open.'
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
      'Demo venue fill: 0.9715 (paper 0.9712, gap +3.1 bps)'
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
      'Demo venue fill: 0.9715 (paper 0.9712, gap n/a)'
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
      'CLOSED at 0.9788 on 2026-11-18 08:00 UTC (time stop reached)\n' +
      'Paper result: +0.78% before costs, +0.05 USDT after fees and funding\n' +
      'Demo venue exit: 0.9786\n' +
      'Levels touched: TP1 19:14, SL1 23:02\n' +
      'Record (CONTROL): 3 closed. First touch TP1 2, SL1 1, neither 0. Touched TP1 2, TP2 0, SL1 1, SL2 0. Mean paper result +0.21% before costs.\n' +
      'Descriptive record. It validates nothing, and a touch count is not a result.';

    const actualFull = recordOutput(formatCloseMessage({ signal, rule: CONTROL, record }));
    expect(actualFull).toBe(expectedFull);

    // Variant without demo exit
    const noDemoSignal = {
      ...signal,
      demo: { entryAvg: 0.9715, exitAvg: null },
    };
    const noDemoText = recordOutput(formatCloseMessage({ signal: noDemoSignal, rule: CONTROL, record }));
    expect(noDemoText).not.toContain('Demo venue exit:');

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
      'CLOSED at 0.9788 on 2026-11-18 08:00 UTC (no reason recorded)',
      'Paper result: -0.78% before costs, -1.23 USDT after fees and funding',
      'Levels touched: none',
      'Record (CONTROL): 0 closed. First touch TP1 0, SL1 0, neither 0. Touched TP1 0, TP2 0, SL1 0, SL2 0. Mean paper result n/a before costs.',
      'Descriptive record. It validates nothing, and a touch count is not a result.',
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
    expect(flat).toContain('Paper result: 0.00% before costs, 0.00 USDT after fees and funding');
    expect(flat).toContain('Mean paper result 0.00% before costs.');

    const entry = { symbol: 'XRPUSDT', side: 'short' as const, entryPrice: 0.9712 };
    expect(recordOutput(formatDemoEntryMessage({ signal: entry, rule: CONTROL, demoAvg: 0.9709, gapBps: -3.1 }))).toBe(
      'RULE: CONTROL\nXRP/USDT Short, entry 0.9712\nDemo venue fill: 0.9709 (paper 0.9712, gap -3.1 bps)'
    );
    expect(recordOutput(formatDemoEntryMessage({ signal: entry, rule: CONTROL, demoAvg: 0.9712, gapBps: -0.04 }))).toContain(
      'gap 0.0 bps'
    );
    expect(recordOutput(formatDemoEntryMessage({ signal: entry, rule: CONTROL, demoAvg: 0.9712, gapBps: 0 }))).toContain(
      'gap 0.0 bps'
    );
  });

  it('27. formatLegendMessage equals the text above exactly. formatTestMessage starts with TEST, NOT A SIGNAL and contains the status line.', () => {
    const expectedLegend =
      'LEGEND\n\n' +
      'Every SIGNAL is an entry one of three paper rules just made on a USDT perpetual. Its RULE line says which.\n' +
      'CONTROL: the v8 score of the closed 4h bar was above +28 (Long) or below -28 (Short).\n' +
      "P1-A: the v8 trend reading of the closed 4h bar was above the coin's own 90th percentile of the last 180 days and above 0 (Long), or below its 10th percentile and below 0 (Short).\n" +
      "P1-A failed its pre-registered test: +2.2 bps of equity a day on history, t 0.70, not distinguishable from zero, and negative once hedged. It runs by the owner's override. CONTROL lost in every view of the same test.\n" +
      "T80-DYN: the v8 trend reading of the closed 4h bar was above the coin's own 80th percentile of the last 180 days and above 0 (Long), or below its 20th and below 0 (Short). It loosens the cutoffs of P1-A, has no test behind it and validates nothing. It enters by a post-only limit at the bar's close or the touch, whichever is the better price, and goes to market when the limit is rejected or has not filled in 15 minutes. Its stop is real, 2u from the fill (at least 0.5%, at most 25%), and closes at market. It exits at a 4h close where the reading is back inside its 60th (Long) or 40th (Short) percentile or has crossed 0, and after about 24 hours at the latest, by a limit at the touch that goes to market after 15 minutes. A twin trades the same signal with market orders, no stop and a 16 hour exit in its own book and does not post.\n" +
      'Each rule holds one position per coin at most, in its own paper book. Several rules can hold the same coin, also in opposite directions.\n' +
      'Entry Price is the paper fill.\n' +
      "u is the coin's median 4h true range over the last 1000 bars.\n" +
      'SL1 = 1u (tight stop), SL2 = 2u (hard stop), TP1 = 2u, TP2 = 4u.\n' +
      'The levels are an overlay. CONTROL and P1-A have no target or stop of their own and each exits at its time stop, about 16 hours after the entry. T80-DYN shows TP1 and TP2 as an overlay and its real stop in place of SL1 and SL2.\n' +
      'Only CONTROL is repeated on the demo venue, so only its signals get a demo fill line.\n' +
      'Replies under a signal report each level touched (for T80-DYN only TP1 and TP2) and how the paper trade closed. A record counts the closed signals of its own rule.\n' +
      'No rule here is validated. This channel is a record, not advice.';

    const legend = recordOutput(formatLegendMessage());
    expect(legend).toBe(expectedLegend);

    const nowMs = Date.UTC(2026, 10, 17, 16, 0);
    const testMsg = recordOutput(formatTestMessage(nowMs));
    expect(testMsg.startsWith('TEST, NOT A SIGNAL')).toBe(true);
    expect(testMsg).toContain('Sent by an operator at 2026-11-17 16:00 UTC to check the channel.');
    expect(testMsg).toContain('Status: unvalidated paper rule. v8 measured: no edge. TP and SL exits on it raised the win rate, not the result.');
    // The sample is a signal of the control rule, and says so.
    expect(testMsg.split('\n').slice(3, 6)).toEqual(['SIGNAL', '', 'RULE: CONTROL']);
    expect(testMsg).not.toContain('P1-A');
    expect(testMsg).not.toContain('T80-DYN');
  });

  it('29. The three rules: books and rule ids are the engine`s, only the control is mirrored on the demo venue, only t80d is managed, each has its own status line.', () => {
    expect(SIGNAL_RULES).toEqual([
      {
        book: 'control',
        ruleId: 'control-v8-perp-4h',
        tag: 'CONTROL',
        statusLine: SIGNAL_STATUS_LINE,
        reasonFocus: 'composite',
        mirrored: true,
        managed: false,
      },
      {
        book: 'p1a',
        ruleId: 'p1a-trend-tail-perp-4h',
        tag: 'P1-A',
        statusLine: SIGNAL_STATUS_LINE_P1A,
        reasonFocus: 'trend',
        mirrored: false,
        managed: false,
      },
      {
        book: 't80d',
        ruleId: 't80d-trend-tail-managed-perp-4h',
        tag: 'T80-DYN',
        statusLine: SIGNAL_STATUS_LINE_T80D,
        reasonFocus: 'trend',
        mirrored: false,
        managed: true,
      },
    ]);
    expect([T80D.book, T80D.ruleId]).toEqual([T80D_RULE.book, T80D_RULE.ruleId]);
    expect(SIGNAL_RULES.filter((r) => r.managed).map((r) => r.book)).toEqual(['t80d']);
    expect(SIGNAL_STATUS_LINE_T80D).toBe(
      "Status: unvalidated paper rule on a new signal. It runs by the owner's override as a paired forward record and validates nothing."
    );
    expect([CONTROL.book, CONTROL.ruleId]).toEqual([CONTROL_RULE.book, CONTROL_RULE.ruleId]);
    expect([P1A.book, P1A.ruleId]).toEqual([P1A_RULE.book, P1A_RULE.ruleId]);
    expect(SIGNAL_RULES.filter((r) => r.mirrored).map((r) => r.book)).toEqual([DEMO_BOOK]);
    expect(SIGNAL_STATUS_LINE_P1A).toBe(
      "Status: P1-A failed its pre-registered test. It runs by the owner's override as a forward record and validates nothing."
    );

    // A signal belongs to the rule of its BOOK, whatever rule id the row carries.
    expect(signalRuleOf({ book: 'control', ruleId: 'control-v8-perp-4h' })).toBe(CONTROL);
    expect(signalRuleOf({ book: 'p1a', ruleId: 'p1a-trend-tail-perp-4h' })).toBe(P1A);
    expect(signalRuleOf({ book: 'p1a', ruleId: 'control-v8-perp-4h' })).toBe(P1A);
    expect(signalRuleOf({ book: 't80d', ruleId: 't80d-trend-tail-managed-perp-4h' })).toBe(T80D);
    // A book no rule here trades: named by its rule id, never mirrored, never a known status line.
    expect(signalRuleOf({ book: 'manual', ruleId: 'some-rule' })).toEqual({
      book: 'manual',
      ruleId: 'some-rule',
      tag: 'some-rule',
      statusLine: 'Status: unvalidated paper rule.',
      reasonFocus: 'composite',
      mirrored: false,
      managed: false,
    });
  });

  it('30. A signal of P1-A, character for character: its RULE line and its own status line, and the replies carry its tag.', () => {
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
      'SIGNAL\n\n' +
        'RULE: P1-A\n' +
        'PAIR: XRP/USDT\n' +
        'DIRECTION: Long\n' +
        'Entry Price: 0.9712\n' +
        'TP1: 0.9906 (+2.00%)\n' +
        'TP2: 1.0100 (+4.00%)\n' +
        'SL1: 0.9615 (-1.00%)\n' +
        'SL2: 0.9518 (-2.00%)\n\n' +
        'Reason\n' +
        '- v8 trend on perp 4h bars 71.20 above its 180-day 90th percentile 63.41\n' +
        '- Price above SMA50 & SMA200, golden cross\n\n' +
        'Time stop: 2026-11-18 08:00 UTC (the paper trade exits here)\n' +
        "Status: P1-A failed its pre-registered test. It runs by the owner's override as a forward record and validates nothing."
    );

    // A late one keeps its first line, and a cut message keeps the rule's own status line.
    const late = recordOutput(formatSignalMessage({ signal: { ...signal, postable: 'late' }, rule: P1A, lateMinutes: 7, maxChars: 4096 }));
    expect(late.split('\n').slice(0, 5)).toEqual(['LATE: entry was 7 min ago', '', 'SIGNAL', '', 'RULE: P1-A']);
    const cut = recordOutput(formatSignalMessage({ signal, rule: P1A, lateMinutes: 0, maxChars: 380 }));
    expect(cut.length).toBeLessThanOrEqual(380);
    expect(cut.endsWith(SIGNAL_STATUS_LINE_P1A)).toBe(true);
    expect(cut).toContain('RULE: P1-A');
    expect(cut).not.toContain(SIGNAL_STATUS_LINE);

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
      'TP1 touched: 0.9906 (+2.00%) at 2026-11-17 19:14 UTC',
      'Overlay level. The paper trade has no target and is still open.',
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
      'CLOSED at 0.9788 on 2026-11-18 08:00 UTC (time stop reached)',
      'Paper result: +0.78% before costs, +0.05 USDT after fees and funding',
      'Levels touched: none',
      'Record (P1-A): 4 closed. First touch TP1 1, SL1 2, neither 1. Touched TP1 1, TP2 0, SL1 2, SL2 1. Mean paper result -0.12% before costs.',
      'Descriptive record. It validates nothing, and a touch count is not a result.',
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

  it('31. A managed long with a limit fill, character for character: the entry suffix, the real stop, TP levels marked overlay, no SL lines, the exit rule and the T80-DYN status line.', () => {
    const text = recordOutput(formatSignalMessage({ signal: managedSignal(), rule: T80D, lateMinutes: 0, maxChars: 4096 }));
    expect(text).toBe(
      'SIGNAL\n\n' +
        'RULE: T80-DYN\n' +
        'PAIR: XRP/USDT\n' +
        'DIRECTION: Long\n' +
        'Entry Price: 0.9712 (limit fill)\n' +
        'Stop (real): 0.9518 (-2.00%)\n' +
        'TP1: 0.9906 (+2.00%) (overlay)\n' +
        'TP2: 1.0100 (+4.00%) (overlay)\n\n' +
        'Reason\n' +
        '- v8 trend on perp 4h bars 71.20 above its 180-day 80th percentile 58.10\n' +
        '- Price above SMA50 & SMA200, golden cross\n\n' +
        'Exit: at a 4h close with the trend reading below its 60th percentile or at or below 0\n' +
        'Time limit: 2026-11-18 16:00 UTC (the exit starts here at the latest)\n' +
        "Status: unvalidated paper rule on a new signal. It runs by the owner's override as a paired forward record and validates nothing."
    );
    expect(text).not.toContain('SL1');
    expect(text).not.toContain('SL2');
    expect(text).not.toContain('Time stop');
  });

  it('32. A managed short after a market fallback carries a + stop percent and its suffix. A re-entry, a plain market entry, a missing stop, missing levels and a missing time stop each read as specified.', () => {
    const shortLevels: SignalLevels = { ...sampleLevels, tp1: 0.9518, tp2: 0.9324, sl1: 0.9809, sl2: 0.9906 };
    const fallback = recordOutput(
      formatSignalMessage({
        signal: managedSignal({ side: 'short', levels: shortLevels, managed: { stopPrice: 0.9906, entryKind: 'fallback' } }),
        rule: T80D,
        lateMinutes: 0,
        maxChars: 4096,
      })
    );
    expect(fallback.split('\n').slice(2, 9)).toEqual([
      'RULE: T80-DYN',
      'PAIR: XRP/USDT',
      'DIRECTION: Short',
      'Entry Price: 0.9712 (market after the limit did not fill)',
      'Stop (real): 0.9906 (+2.00%)',
      'TP1: 0.9518 (+2.00%) (overlay)',
      'TP2: 0.9324 (+4.00%) (overlay)',
    ]);
    expect(fallback).toContain(
      '\nExit: at a 4h close with the trend reading above its 40th percentile or at or above 0\nTime limit: 2026-11-18 16:00 UTC (the exit starts here at the latest)\n'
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
    expect(entryLine(reentry)).toBe('Entry Price: 0.9712 (market after the earlier position closed)');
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
    expect(noStop.split('\n').slice(5, 7)).toEqual(['Entry Price: 0.9712 (limit fill)', 'Stop (real): not set']);

    // Without levels the real stop is still printed, the overlay lines are replaced by the usual notice.
    const noLevels = recordOutput(
      formatSignalMessage({ signal: managedSignal({ levels: null }), rule: T80D, lateMinutes: 0, maxChars: 4096 })
    );
    expect(noLevels.split('\n').slice(5, 8)).toEqual([
      'Entry Price: 0.9712 (limit fill)',
      'Stop (real): 0.9518 (-2.00%)',
      'Levels: unavailable (the bars could not be read)',
    ]);

    const noTimeStop = recordOutput(
      formatSignalMessage({ signal: managedSignal({ timeStopAt: null }), rule: T80D, lateMinutes: 0, maxChars: 4096 })
    );
    expect(noTimeStop).toContain(
      '\nExit: at a 4h close with the trend reading below its 60th percentile or at or below 0\nTime limit: not set\n'
    );

    // A cut message keeps the real stop, the exit rule and the rule's own status line.
    const full = formatSignalMessage({ signal: managedSignal(), rule: T80D, lateMinutes: 0, maxChars: 4096 });
    const cut = recordOutput(formatSignalMessage({ signal: managedSignal(), rule: T80D, lateMinutes: 0, maxChars: full.length - 60 }));
    expect(cut.length).toBeLessThanOrEqual(full.length - 60);
    expect(cut).toContain('Stop (real): 0.9518 (-2.00%)');
    expect(cut.endsWith(SIGNAL_STATUS_LINE_T80D)).toBe(true);
  });

  it('33. A CONTROL or P1-A message is byte-identical whatever the managed field holds: the field changes nothing for a rule that is not managed.', () => {
    const base = managedSignal({ managed: null });
    const withManaged = managedSignal({ managed: { stopPrice: 0.9518, entryKind: 'fallback' } });
    for (const rule of [CONTROL, P1A]) {
      const a = formatSignalMessage({ signal: base, rule, lateMinutes: 0, maxChars: 4096 });
      const b = recordOutput(formatSignalMessage({ signal: withManaged, rule, lateMinutes: 0, maxChars: 4096 }));
      expect(b).toBe(a);
      expect(a).toContain('Time stop: 2026-11-18 16:00 UTC (the paper trade exits here)');
      expect(a).toContain('SL1: 0.9615 (-1.00%)\nSL2: 0.9518 (-2.00%)');
      expect(a).not.toContain('Stop (real)');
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
      'CLOSED at 0.9788 on 2026-11-18 08:00 UTC (information exit) (limit fill)',
      'Paper result: +0.78% before costs, +0.05 USDT after fees and funding',
      'Levels touched: TP1 19:14',
      'Record (T80-DYN): 3 closed. Mean paper result +0.21% before costs.',
      'Descriptive record. It validates nothing, and a touch count is not a result.',
    ]);
    expect(recordOutput(formatCloseMessage({ signal: closeSignal('market'), rule: T80D, record })).split('\n')[2]).toBe(
      'CLOSED at 0.9788 on 2026-11-18 08:00 UTC (information exit) (market)'
    );
    expect(recordOutput(formatCloseMessage({ signal: closeSignal(null), rule: T80D, record })).split('\n')[2]).toBe(
      'CLOSED at 0.9788 on 2026-11-18 08:00 UTC (information exit)'
    );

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
    expect(recordOutput(formatCloseMessage({ signal: ambiguousSignal, rule: T80D, record })).split('\n')[4]).toBe(
      'Levels touched: TP1 19:14'
    );
    expect(recordOutput(formatCloseMessage({ signal: ambiguousSignal, rule: P1A, record })).split('\n')[4]).toBe(
      'Levels touched: SL1 19:14 (order unknown), TP1 19:14 (order unknown)'
    );
    expect(noTarget).toContain('Record (T80-DYN): 0 closed. Mean paper result n/a before costs.');

    // A rule that is not managed prints no exit kind and lists every touched level, as before.
    const p1a = recordOutput(formatCloseMessage({ signal: closeSignal('limit'), rule: P1A, record })).split('\n');
    expect(p1a[2]).toBe('CLOSED at 0.9788 on 2026-11-18 08:00 UTC (information exit)');
    expect(p1a[4]).toBe('Levels touched: TP1 19:14, SL1 23:02, SL2 23:05');
    expect(p1a[5]).toBe(
      'Record (P1-A): 3 closed. First touch TP1 2, SL1 1, neither 0. Touched TP1 2, TP2 0, SL1 1, SL2 0. Mean paper result +0.21% before costs.'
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

  it('28. No function\'s output contains an em dash, an en dash or an emoji (assert over every output of this test file), and none is longer than 4096 characters.', () => {
    expect(outputsToAudit.length).toBeGreaterThan(10);
    const dashRegex = /[—–]/;
    // Regex matching emoji characters
    const emojiRegex = /[\u{1F300}-\u{1F9FF}\u{2600}-\u{26FF}\u{2700}-\u{27BF}]/u;

    for (const output of outputsToAudit) {
      expect(output).not.toMatch(dashRegex);
      expect(output).not.toMatch(emojiRegex);
      expect(output.length).toBeLessThanOrEqual(4096);
    }
  });
});
