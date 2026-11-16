import { describe, it, expect } from 'vitest';
import type { SignalLevels, SignalReasons, TraderSignalRecord } from './types';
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

describe('format', () => {
  const outputsToAudit: string[] = [];

  function recordOutput(text: string): string {
    outputsToAudit.push(text);
    return text;
  }

  it('19. The normal long signal above, character for character, with maxChars 4096.', () => {
    const signal: Pick<
      TraderSignalRecord,
      'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable'
    > = {
      symbol: 'XRPUSDT',
      side: 'long',
      entryPrice: 0.9712,
      entryT: Date.UTC(2026, 10, 17, 16, 0),
      timeStopAt: timeStopNov18,
      levels: sampleLevels,
      reasons: sampleReasons,
      postable: 'normal',
    };

    const expected =
      'SIGNAL\n\n' +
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

    const actual = recordOutput(formatSignalMessage({ signal, lateMinutes: 0, maxChars: 4096 }));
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
      'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable'
    > = {
      symbol: 'XRPUSDT',
      side: 'short',
      entryPrice: 0.9712,
      entryT: Date.UTC(2026, 10, 17, 16, 0),
      timeStopAt: timeStopNov18,
      levels: shortLevels,
      reasons: sampleReasons,
      postable: 'normal',
    };

    const text = recordOutput(formatSignalMessage({ signal, lateMinutes: 0, maxChars: 4096 }));
    expect(text).toContain('DIRECTION: Short');
    expect(text).toContain('TP1: 0.9518 (+2.00%)');
    expect(text).toContain('TP2: 0.9324 (+4.00%)');
    expect(text).toContain('SL1: 0.9809 (-1.00%)');
    expect(text).toContain('SL2: 0.9906 (-2.00%)');
  });

  it("21. Late, without levels, floored, without reasons, without a time stop: each variant's exact differing lines.", () => {
    const base: Pick<
      TraderSignalRecord,
      'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable'
    > = {
      symbol: 'XRPUSDT',
      side: 'long',
      entryPrice: 0.9712,
      entryT: Date.UTC(2026, 10, 17, 16, 0),
      timeStopAt: timeStopNov18,
      levels: sampleLevels,
      reasons: sampleReasons,
      postable: 'normal',
    };

    // Late variant
    const lateText = recordOutput(
      formatSignalMessage({
        signal: { ...base, postable: 'late' },
        lateMinutes: 12,
        maxChars: 4096,
      })
    );
    expect(lateText.startsWith('LATE: entry was 12 min ago\n\nSIGNAL')).toBe(true);

    // Without levels
    const noLevelsText = recordOutput(
      formatSignalMessage({
        signal: { ...base, levels: null },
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
        lateMinutes: 0,
        maxChars: 4096,
      })
    );
    expect(flooredText).toContain('SL2: 0.9518 (-2.00%) (floor)');

    // Without reasons
    const noReasonsText = recordOutput(
      formatSignalMessage({
        signal: { ...base, reasons: null },
        lateMinutes: 0,
        maxChars: 4096,
      })
    );
    expect(noReasonsText).toContain('Reason\n- (no reason recorded)');

    // Without time stop
    const noTimeStopText = recordOutput(
      formatSignalMessage({
        signal: { ...base, timeStopAt: null },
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
      'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable'
    > = {
      symbol: 'XRPUSDT',
      side: 'long',
      entryPrice: 0.9712,
      entryT: Date.UTC(2026, 10, 17, 16, 0),
      timeStopAt: timeStopNov18,
      levels: sampleLevels,
      reasons: multiReasons,
      postable: 'normal',
    };

    // Normal full length
    const full = formatSignalMessage({ signal, lateMinutes: 0, maxChars: 4096 });
    // Cut maxChars so that dropping line 3 and 2 is needed
    const smallerMax = full.length - 50;
    const cutOutput = recordOutput(formatSignalMessage({ signal, lateMinutes: 0, maxChars: smallerMax }));
    expect(cutOutput.length).toBeLessThanOrEqual(smallerMax);
    expect(cutOutput).not.toContain('Third reason line to be dropped first');
    expect(cutOutput).toContain('Status: unvalidated paper rule');

    // Tighter maxChars where even first reason line must be cut with ...
    const tightMax = full.length - 95;
    const veryCut = recordOutput(formatSignalMessage({ signal, lateMinutes: 0, maxChars: tightMax }));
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
      'symbol' | 'side' | 'entryPrice' | 'entryT' | 'timeStopAt' | 'levels' | 'reasons' | 'postable'
    > = {
      symbol: 'XRPUSDT',
      side: 'long',
      entryPrice: 0.9712,
      entryT: Date.UTC(2026, 10, 17, 16, 0),
      timeStopAt: timeStopNov18,
      levels: sampleLevels,
      reasons: specialReason,
      postable: 'normal',
    };

    const text = recordOutput(formatSignalMessage({ signal, lateMinutes: 0, maxChars: 4096 }));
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
        newlyTouched: ['tp1'],
        touches: { tp1T: at, tp2T: null, sl1T: null, sl2T: null, ambiguous: [] },
        at,
      })
    );
    const expectedTargetAlone =
      'XRP/USDT Long, entry 0.9712\n' +
      'TP1 touched: 0.9906 (+2.00%) at 2026-11-17 19:14 UTC\n' +
      'Overlay level. The paper trade has no target and is still open.';
    expect(targetAlone).toBe(expectedTargetAlone);

    // Stop alone
    const stopAlone = recordOutput(
      formatTouchMessage({
        signal,
        newlyTouched: ['sl1'],
        touches: { tp1T: null, tp2T: null, sl1T: at, sl2T: null, ambiguous: [] },
        at,
      })
    );
    const expectedStopAlone =
      'XRP/USDT Long, entry 0.9712\n' +
      'SL1 touched: 0.9615 (-1.00%) at 2026-11-17 19:14 UTC\n' +
      'Overlay level. The paper trade has no stop and is still open.';
    expect(stopAlone).toBe(expectedStopAlone);

    // Both in one bar (ambiguous)
    const bothAmbiguous = recordOutput(
      formatTouchMessage({
        signal,
        newlyTouched: ['sl1', 'tp1'],
        touches: { tp1T: at, tp2T: null, sl1T: at, sl2T: null, ambiguous: ['sl1', 'tp1'] },
        at,
      })
    );
    const expectedBoth =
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
      'XRP/USDT Long, entry 0.9712\n' +
        'TP1 touched: 0.9906 (+2.00%) at 2026-11-17 19:14 UTC\n' +
        'TP2 touched: 1.0100 (+4.00%) at 2026-11-17 20:03 UTC\n' +
        'Overlay level. The paper trade has no target and is still open.'
    );

    // A level whose own time is missing falls back to `at`.
    const fallback = recordOutput(
      formatTouchMessage({
        signal,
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
        demoAvg: 0.9715,
        gapBps: 3.1,
      })
    );
    expect(withGap).toBe(
      'XRP/USDT Long, entry 0.9712\n' +
      'Demo venue fill: 0.9715 (paper 0.9712, gap +3.1 bps)'
    );

    const withNullGap = recordOutput(
      formatDemoEntryMessage({
        signal,
        demoAvg: 0.9715,
        gapBps: null,
      })
    );
    expect(withNullGap).toBe(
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
      'XRP/USDT Long, entry 0.9712\n' +
      'CLOSED at 0.9788 on 2026-11-18 08:00 UTC (time stop reached)\n' +
      'Paper result: +0.78% before costs, +0.05 USDT after fees and funding\n' +
      'Demo venue exit: 0.9786\n' +
      'Levels touched: TP1 19:14, SL1 23:02\n' +
      'Record: 3 closed. First touch TP1 2, SL1 1, neither 0. Touched TP1 2, TP2 0, SL1 1, SL2 0. Mean paper result +0.21% before costs.\n' +
      'Descriptive record. It validates nothing, and a touch count is not a result.';

    const actualFull = recordOutput(formatCloseMessage({ signal, record }));
    expect(actualFull).toBe(expectedFull);

    // Variant without demo exit
    const noDemoSignal = {
      ...signal,
      demo: { entryAvg: 0.9715, exitAvg: null },
    };
    const noDemoText = recordOutput(formatCloseMessage({ signal: noDemoSignal, record }));
    expect(noDemoText).not.toContain('Demo venue exit:');

    // Variant with no level touched
    const noTouchSignal = {
      ...signal,
      touches: { tp1T: null, tp2T: null, sl1T: null, sl2T: null, ambiguous: [] },
    };
    const noTouchText = recordOutput(formatCloseMessage({ signal: noTouchSignal, record }));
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
    const ambiguousText = recordOutput(formatCloseMessage({ signal: ambiguousSignal, record }));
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
    const laterStopText = recordOutput(formatCloseMessage({ signal: laterStopSignal, record }));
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

    const loss = recordOutput(formatCloseMessage({ signal: base, record: emptyRecord }));
    expect(loss.split('\n')).toEqual([
      'XRP/USDT Short, entry 0.9712',
      'CLOSED at 0.9788 on 2026-11-18 08:00 UTC (no reason recorded)',
      'Paper result: -0.78% before costs, -1.23 USDT after fees and funding',
      'Levels touched: none',
      'Record: 0 closed. First touch TP1 0, SL1 0, neither 0. Touched TP1 0, TP2 0, SL1 0, SL2 0. Mean paper result n/a before costs.',
      'Descriptive record. It validates nothing, and a touch count is not a result.',
    ]);

    const flat = recordOutput(
      formatCloseMessage({
        signal: {
          ...base,
          closed: { ...base.closed!, realisedPnl: -0.004, grossPct: -0.00004 },
        },
        record: { ...emptyRecord, meanGrossPct: 0 },
      })
    );
    expect(flat).toContain('Paper result: 0.00% before costs, 0.00 USDT after fees and funding');
    expect(flat).toContain('Mean paper result 0.00% before costs.');

    const entry = { symbol: 'XRPUSDT', side: 'short' as const, entryPrice: 0.9712 };
    expect(recordOutput(formatDemoEntryMessage({ signal: entry, demoAvg: 0.9709, gapBps: -3.1 }))).toBe(
      'XRP/USDT Short, entry 0.9712\nDemo venue fill: 0.9709 (paper 0.9712, gap -3.1 bps)'
    );
    expect(recordOutput(formatDemoEntryMessage({ signal: entry, demoAvg: 0.9712, gapBps: -0.04 }))).toContain(
      'gap 0.0 bps'
    );
    expect(recordOutput(formatDemoEntryMessage({ signal: entry, demoAvg: 0.9712, gapBps: 0 }))).toContain(
      'gap 0.0 bps'
    );
  });

  it('27. formatLegendMessage equals the text above exactly. formatTestMessage starts with TEST, NOT A SIGNAL and contains the status line.', () => {
    const expectedLegend =
      'LEGEND\n\n' +
      'Every SIGNAL is an entry the paper trader\'s control rule just made: the v8 score of the closed 4h bar on the perpetual was above +28 (Long) or below -28 (Short).\n' +
      'Entry Price is the paper fill.\n' +
      'u is the coin\'s median 4h true range over the last 1000 bars.\n' +
      'SL1 = 1u (tight stop), SL2 = 2u (hard stop), TP1 = 2u, TP2 = 4u.\n' +
      'The four levels are an overlay. The paper trade and the demo venue trade have no target and no stop. They exit at the time stop, about 16 hours after the entry.\n' +
      'Replies under a signal report each level touched and how the paper trade closed.\n' +
      'No rule here is validated. This channel is a record, not advice.';

    const legend = recordOutput(formatLegendMessage());
    expect(legend).toBe(expectedLegend);

    const nowMs = Date.UTC(2026, 10, 17, 16, 0);
    const testMsg = recordOutput(formatTestMessage(nowMs));
    expect(testMsg.startsWith('TEST, NOT A SIGNAL')).toBe(true);
    expect(testMsg).toContain('Sent by an operator at 2026-11-17 16:00 UTC to check the channel.');
    expect(testMsg).toContain('Status: unvalidated paper rule. v8 measured: no edge. TP and SL exits on it raised the win rate, not the result.');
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
