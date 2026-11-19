// @vitest-environment node
import { describe, expect, it } from 'vitest';
import {
  DIRECTION_EXIT_PREFIX,
  directionExits,
  flipEntries,
  flipReasonText,
  type DirectionWatch,
  type FlipRuleConfig,
  type FlipRuleReading,
} from './rules-flip';
import type { RuleOpenPosition } from './rules';

const BAR = 14_400_000;
const barT = 1000 * BAR;
const barClose = barT + BAR;
const now = barClose + 75_000;

const CONFIG: FlipRuleConfig = {
  kind: 'flip',
  ruleId: 'stf-test',
  book: 'manual',
  interval: '4h',
  holdBars: 4,
  sizeFraction: 0.1,
  maxEntryDelayMs: 600_000,
};

const row = (
  symbol: string,
  direction: number | null,
  previous: number | null,
  trend: number | null,
  t = barT
): FlipRuleReading => ({ symbol, barT: t, direction, previous, trend });

describe('rules-flip', () => {
  it('1. a turn up with the trend above 0 is a long and a turn down with the trend below 0 is a short, each with the whole intent', () => {
    const readings = [
      row('BTCUSDT', 1, -1, 12.3),
      row('ETHUSDT', -1, 1, -4.5),
    ];
    const res = flipEntries({
      config: CONFIG,
      barT,
      now,
      readings,
      open: [],
      pendingEntrySymbols: [],
    });

    expect(res.intents).toEqual([
      {
        kind: 'enter',
        ruleId: 'stf-test',
        symbol: 'BTCUSDT',
        side: 'long',
        orderType: 'market',
        signalBarT: barT,
        score: 12.3,
        timeStopAt: barClose + 4 * BAR,
        reason: 'SuperTrend turned up on perp 4h bars, v8 trend 12.30 above 0',
      },
      {
        kind: 'enter',
        ruleId: 'stf-test',
        symbol: 'ETHUSDT',
        side: 'short',
        orderType: 'market',
        signalBarT: barT,
        score: -4.5,
        timeStopAt: barClose + 4 * BAR,
        reason: 'SuperTrend turned down on perp 4h bars, v8 trend -4.50 below 0',
      },
    ]);
    expect(res.skips).toEqual([]);
    expect(res.detail).toEqual([
      { symbol: 'BTCUSDT', direction: 1, previous: -1, trend: 12.3 },
      { symbol: 'ETHUSDT', direction: -1, previous: 1, trend: -4.5 },
    ]);
  });

  it('2. no turn is no_flip, whatever the trend', () => {
    const readings = [
      row('BTCUSDT', 1, 1, 50),
      row('ETHUSDT', -1, -1, -50),
    ];
    const res = flipEntries({
      config: CONFIG,
      barT,
      now,
      readings,
      open: [],
      pendingEntrySymbols: [],
    });

    expect(res.intents).toEqual([]);
    expect(res.skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'no_flip', score: 50 },
      { symbol: 'ETHUSDT', reason: 'no_flip', score: -50 },
    ]);
  });

  it('3. a turn against the sign of the trend, or with a trend of exactly 0, is trend_disagrees', () => {
    const readings = [
      row('BTCUSDT', 1, -1, -3),
      row('ETHUSDT', 1, -1, 0),
      row('SOLUSDT', -1, 1, 3),
      row('XRPUSDT', -1, 1, 0),
    ];
    const res = flipEntries({
      config: CONFIG,
      barT,
      now,
      readings,
      open: [],
      pendingEntrySymbols: [],
    });

    expect(res.intents).toEqual([]);
    expect(res.skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'trend_disagrees', score: -3 },
      { symbol: 'ETHUSDT', reason: 'trend_disagrees', score: 0 },
      { symbol: 'SOLUSDT', reason: 'trend_disagrees', score: 3 },
      { symbol: 'XRPUSDT', reason: 'trend_disagrees', score: 0 },
    ]);
  });

  it('4. a missing direction, a missing previous direction or a missing trend is no_direction, and the detail shows which', () => {
    const readings = [
      row('R1', null, -1, 10),
      row('R2', 1, null, 10),
      row('R3', 1, -1, null),
      row('R4', 0, -1, 10),
      row('R5', 2, -1, 10),
      row('R6', Number.NaN, -1, 10),
      row('R7', 1, '1' as never, 10),
      row('R8', 1, -1, Number.NaN),
      row('R9', 1, -1, Number.POSITIVE_INFINITY),
    ];
    const res = flipEntries({
      config: CONFIG,
      barT,
      now,
      readings,
      open: [],
      pendingEntrySymbols: [],
    });

    expect(res.intents).toEqual([]);
    expect(res.skips).toEqual([
      { symbol: 'R1', reason: 'no_direction', score: 10 },
      { symbol: 'R2', reason: 'no_direction', score: 10 },
      { symbol: 'R3', reason: 'no_direction', score: null },
      { symbol: 'R4', reason: 'no_direction', score: 10 },
      { symbol: 'R5', reason: 'no_direction', score: 10 },
      { symbol: 'R6', reason: 'no_direction', score: 10 },
      { symbol: 'R7', reason: 'no_direction', score: 10 },
      { symbol: 'R8', reason: 'no_direction', score: null },
      { symbol: 'R9', reason: 'no_direction', score: null },
    ]);
    expect(res.detail).toEqual([
      { symbol: 'R1', direction: null, previous: -1, trend: 10 },
      { symbol: 'R2', direction: 1, previous: null, trend: 10 },
      { symbol: 'R3', direction: 1, previous: -1, trend: null },
      { symbol: 'R4', direction: null, previous: -1, trend: 10 },
      { symbol: 'R5', direction: null, previous: -1, trend: 10 },
      { symbol: 'R6', direction: null, previous: -1, trend: 10 },
      { symbol: 'R7', direction: 1, previous: null, trend: 10 },
      { symbol: 'R8', direction: 1, previous: -1, trend: null },
      { symbol: 'R9', direction: 1, previous: -1, trend: null },
    ]);
  });

  it('5. a coin with an open position is position_open and one with a pending entry is entry_pending, before the turn is looked at, and after no_direction', () => {
    const open: RuleOpenPosition[] = [
      {
        positionId: 'p1',
        symbol: 'BTCUSDT',
        side: 'long',
        timeStopAt: 0,
        exitPending: false,
      },
    ];
    const pendingEntrySymbols = ['ETHUSDT', 'SOLUSDT'];
    const readings = [
      row('BTCUSDT', 1, -1, 5),
      row('ETHUSDT', -1, 1, -5),
      row('SOLUSDT', null, -1, 5),
    ];
    const res = flipEntries({
      config: CONFIG,
      barT,
      now,
      readings,
      open,
      pendingEntrySymbols,
    });

    expect(res.intents).toEqual([]);
    expect(res.skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'position_open', score: 5 },
      { symbol: 'ETHUSDT', reason: 'entry_pending', score: -5 },
      { symbol: 'SOLUSDT', reason: 'no_direction', score: 5 },
    ]);
  });

  it('6. late and early evaluations enter nothing: every row is late with its trend as given and the detail is empty', () => {
    const readings = [
      row('BTCUSDT', 1, -1, 12.3),
      row('ETHUSDT', -1, 1, -4.5),
    ];

    // Late: now > barClose + maxEntryDelayMs (600_001)
    const lateRes = flipEntries({
      config: CONFIG,
      barT,
      now: barClose + 600_001,
      readings,
      open: [],
      pendingEntrySymbols: [],
    });
    expect(lateRes.intents).toEqual([]);
    expect(lateRes.skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'late', score: 12.3 },
      { symbol: 'ETHUSDT', reason: 'late', score: -4.5 },
    ]);
    expect(lateRes.detail).toEqual([]);

    // Early: now < barClose (barClose - 1)
    const earlyRes = flipEntries({
      config: CONFIG,
      barT,
      now: barClose - 1,
      readings,
      open: [],
      pendingEntrySymbols: [],
    });
    expect(earlyRes.intents).toEqual([]);
    expect(earlyRes.skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'late', score: 12.3 },
      { symbol: 'ETHUSDT', reason: 'late', score: -4.5 },
    ]);
    expect(earlyRes.detail).toEqual([]);

    // Exactly at maxEntryDelayMs boundary (barClose + 600_000): NOT late
    const onBoundaryRes = flipEntries({
      config: CONFIG,
      barT,
      now: barClose + 600_000,
      readings,
      open: [],
      pendingEntrySymbols: [],
    });
    expect(onBoundaryRes.intents).toHaveLength(2);
    expect(onBoundaryRes.skips).toEqual([]);
    expect(onBoundaryRes.detail).toHaveLength(2);

    // Exactly at barClose: NOT early
    const atBarCloseRes = flipEntries({
      config: CONFIG,
      barT,
      now: barClose,
      readings,
      open: [],
      pendingEntrySymbols: [],
    });
    expect(atBarCloseRes.intents).toHaveLength(2);
    expect(atBarCloseRes.skips).toEqual([]);
    expect(atBarCloseRes.detail).toHaveLength(2);
  });

  it('7. a row of another bar is wrong_bar with no detail row, and a second row of one symbol is ignored', () => {
    const wrongBarRow = row('BTCUSDT', 1, -1, 5, barT - BAR);
    const resWrongBar = flipEntries({
      config: CONFIG,
      barT,
      now,
      readings: [wrongBarRow],
      open: [],
      pendingEntrySymbols: [],
    });
    expect(resWrongBar.intents).toEqual([]);
    expect(resWrongBar.skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'wrong_bar', score: 5 },
    ]);
    expect(resWrongBar.detail).toEqual([]);

    // Second row of ETHUSDT is ignored: only first row counts
    const readings = [
      row('ETHUSDT', 1, -1, 5),
      row('ETHUSDT', -1, 1, -5),
    ];
    const resDedup = flipEntries({
      config: CONFIG,
      barT,
      now,
      readings,
      open: [],
      pendingEntrySymbols: [],
    });
    expect(resDedup.intents).toHaveLength(1);
    expect(resDedup.intents[0]?.side).toBe('long');
    expect(resDedup.skips).toEqual([]);
    expect(resDedup.detail).toEqual([
      { symbol: 'ETHUSDT', direction: 1, previous: -1, trend: 5 },
    ]);
  });

  it('8. validation: a RangeError for a NaN barT, a NaN now, a barT off the 4h grid, holdBars 0, maxEntryDelayMs 0 and a missing config', () => {
    const readings = [row('BTCUSDT', 1, -1, 5)];

    expect(() =>
      flipEntries({
        config: CONFIG,
        barT: Number.NaN,
        now,
        readings,
        open: [],
        pendingEntrySymbols: [],
      })
    ).toThrow(RangeError);

    expect(() =>
      flipEntries({
        config: CONFIG,
        barT,
        now: Number.NaN,
        readings,
        open: [],
        pendingEntrySymbols: [],
      })
    ).toThrow(RangeError);

    expect(() =>
      flipEntries({
        config: CONFIG,
        barT: barT + 1000,
        now,
        readings,
        open: [],
        pendingEntrySymbols: [],
      })
    ).toThrow(RangeError);

    expect(() =>
      flipEntries({
        config: { ...CONFIG, holdBars: 0 },
        barT,
        now,
        readings,
        open: [],
        pendingEntrySymbols: [],
      })
    ).toThrow(RangeError);

    expect(() =>
      flipEntries({
        config: { ...CONFIG, maxEntryDelayMs: 0 },
        barT,
        now,
        readings,
        open: [],
        pendingEntrySymbols: [],
      })
    ).toThrow(RangeError);

    expect(() =>
      flipEntries({
        config: undefined as never,
        barT,
        now,
        readings,
        open: [],
        pendingEntrySymbols: [],
      })
    ).toThrow(RangeError);
  });

  it('9. flipReasonText for both sides and another interval', () => {
    expect(
      flipReasonText({ interval: '1h', side: 'short', trend: -0.004 })
    ).toBe('SuperTrend turned down on perp 1h bars, v8 trend -0.00 below 0');

    expect(
      flipReasonText({ interval: '4h', side: 'long', trend: 12.3 })
    ).toBe('SuperTrend turned up on perp 4h bars, v8 trend 12.30 above 0');
  });

  it('10. directionExits: a long closes when the direction is -1 and a short when it is 1, with the reason, and holds on the same direction', () => {
    const open: DirectionWatch[] = [
      { positionId: 'p1', symbol: 'BTCUSDT', side: 'long', exitPending: false },
      { positionId: 'p2', symbol: 'ETHUSDT', side: 'short', exitPending: false },
      { positionId: 'p3', symbol: 'SOLUSDT', side: 'long', exitPending: false },
      { positionId: 'p4', symbol: 'XRPUSDT', side: 'short', exitPending: false },
    ];
    const readings = [
      { symbol: 'BTCUSDT', direction: -1 },
      { symbol: 'ETHUSDT', direction: 1 },
      { symbol: 'SOLUSDT', direction: 1 },
      { symbol: 'XRPUSDT', direction: -1 },
    ];
    const res = directionExits({ readings, open });

    expect(DIRECTION_EXIT_PREFIX).toBe('direction turned');
    expect(res.exits).toEqual([
      {
        positionId: 'p1',
        symbol: 'BTCUSDT',
        side: 'long',
        reason: 'direction turned: SuperTrend down',
      },
      {
        positionId: 'p2',
        symbol: 'ETHUSDT',
        side: 'short',
        reason: 'direction turned: SuperTrend up',
      },
    ]);
    expect(res.exits[0]?.reason.startsWith(DIRECTION_EXIT_PREFIX)).toBe(true);
    expect(res.exits[1]?.reason.startsWith(DIRECTION_EXIT_PREFIX)).toBe(true);

    expect(res.detail).toEqual([
      {
        positionId: 'p1',
        symbol: 'BTCUSDT',
        side: 'long',
        direction: -1,
        decision: 'close',
        why: 'turned',
      },
      {
        positionId: 'p2',
        symbol: 'ETHUSDT',
        side: 'short',
        direction: 1,
        decision: 'close',
        why: 'turned',
      },
      {
        positionId: 'p3',
        symbol: 'SOLUSDT',
        side: 'long',
        direction: 1,
        decision: 'hold',
        why: 'same',
      },
      {
        positionId: 'p4',
        symbol: 'XRPUSDT',
        side: 'short',
        direction: -1,
        decision: 'hold',
        why: 'same',
      },
    ]);
  });

  it('11. directionExits holds without a direction: no row for the coin, a null direction, 0, 2, NaN and a string all read no_direction with direction null, and nothing throws for a null row in the readings', () => {
    const open: DirectionWatch[] = [
      { positionId: 'p1', symbol: 'BTCUSDT', side: 'long', exitPending: false },
      { positionId: 'p2', symbol: 'ETHUSDT', side: 'short', exitPending: false },
      { positionId: 'p3', symbol: 'SOLUSDT', side: 'long', exitPending: false },
      { positionId: 'p4', symbol: 'XRPUSDT', side: 'short', exitPending: false },
      { positionId: 'p5', symbol: 'ADAUSDT', side: 'long', exitPending: false },
      { positionId: 'p6', symbol: 'DOGEUSDT', side: 'short', exitPending: false },
    ];
    const readings = [
      null as never,
      { symbol: 'ETHUSDT', direction: null },
      { symbol: 'SOLUSDT', direction: 0 },
      { symbol: 'XRPUSDT', direction: 2 },
      { symbol: 'ADAUSDT', direction: Number.NaN },
      { symbol: 'DOGEUSDT', direction: '1' as never },
    ];
    const res = directionExits({ readings, open });

    expect(res.exits).toEqual([]);
    expect(res.detail).toEqual([
      {
        positionId: 'p1',
        symbol: 'BTCUSDT',
        side: 'long',
        direction: null,
        decision: 'hold',
        why: 'no_direction',
      },
      {
        positionId: 'p2',
        symbol: 'ETHUSDT',
        side: 'short',
        direction: null,
        decision: 'hold',
        why: 'no_direction',
      },
      {
        positionId: 'p3',
        symbol: 'SOLUSDT',
        side: 'long',
        direction: null,
        decision: 'hold',
        why: 'no_direction',
      },
      {
        positionId: 'p4',
        symbol: 'XRPUSDT',
        side: 'short',
        direction: null,
        decision: 'hold',
        why: 'no_direction',
      },
      {
        positionId: 'p5',
        symbol: 'ADAUSDT',
        side: 'long',
        direction: null,
        decision: 'hold',
        why: 'no_direction',
      },
      {
        positionId: 'p6',
        symbol: 'DOGEUSDT',
        side: 'short',
        direction: null,
        decision: 'hold',
        why: 'no_direction',
      },
    ]);
  });

  it('12. directionExits: a position whose exit is pending is held as exit_pending even when the direction has turned, and it carries the direction it saw', () => {
    const open: DirectionWatch[] = [
      { positionId: 'p1', symbol: 'BTCUSDT', side: 'long', exitPending: true },
    ];
    const readings = [{ symbol: 'BTCUSDT', direction: -1 }];
    const res = directionExits({ readings, open });

    expect(res.exits).toEqual([]);
    expect(res.detail).toEqual([
      {
        positionId: 'p1',
        symbol: 'BTCUSDT',
        side: 'long',
        direction: -1,
        decision: 'hold',
        why: 'exit_pending',
      },
    ]);
  });

  it('13. directionExits reads the first row of a coin and one detail row per position, also for two positions of one coin', () => {
    const readings = [
      { symbol: 'BTCUSDT', direction: -1 },
      { symbol: 'BTCUSDT', direction: 1 },
    ];
    const open: DirectionWatch[] = [
      { positionId: 'p1', symbol: 'BTCUSDT', side: 'long', exitPending: false },
      { positionId: 'p2', symbol: 'BTCUSDT', side: 'long', exitPending: false },
    ];
    const res = directionExits({ readings, open });

    expect(res.exits).toEqual([
      {
        positionId: 'p1',
        symbol: 'BTCUSDT',
        side: 'long',
        reason: 'direction turned: SuperTrend down',
      },
      {
        positionId: 'p2',
        symbol: 'BTCUSDT',
        side: 'long',
        reason: 'direction turned: SuperTrend down',
      },
    ]);
    expect(res.detail).toEqual([
      {
        positionId: 'p1',
        symbol: 'BTCUSDT',
        side: 'long',
        direction: -1,
        decision: 'close',
        why: 'turned',
      },
      {
        positionId: 'p2',
        symbol: 'BTCUSDT',
        side: 'long',
        direction: -1,
        decision: 'close',
        why: 'turned',
      },
    ]);
  });

  it('14. purity: readings, open and pendingEntrySymbols are deep-equal to their copies afterwards, and two calls give deep-equal results', () => {
    const readingsFlip: FlipRuleReading[] = [
      row('BTCUSDT', 1, -1, 12.3),
      row('ETHUSDT', -1, 1, -4.5),
    ];
    const openFlip: RuleOpenPosition[] = [
      {
        positionId: 'p0',
        symbol: 'SOLUSDT',
        side: 'long',
        timeStopAt: 0,
        exitPending: false,
      },
    ];
    const pendingSymbols = ['ADAUSDT'];

    const readingsFlipCopy = JSON.parse(JSON.stringify(readingsFlip));
    const openFlipCopy = JSON.parse(JSON.stringify(openFlip));
    const pendingSymbolsCopy = [...pendingSymbols];

    const res1 = flipEntries({
      config: CONFIG,
      barT,
      now,
      readings: readingsFlip,
      open: openFlip,
      pendingEntrySymbols: pendingSymbols,
    });
    const res2 = flipEntries({
      config: CONFIG,
      barT,
      now,
      readings: readingsFlip,
      open: openFlip,
      pendingEntrySymbols: pendingSymbols,
    });

    expect(readingsFlip).toEqual(readingsFlipCopy);
    expect(openFlip).toEqual(openFlipCopy);
    expect(pendingSymbols).toEqual(pendingSymbolsCopy);
    expect(res1).toEqual(res2);

    const openExit: DirectionWatch[] = [
      { positionId: 'p1', symbol: 'BTCUSDT', side: 'long', exitPending: false },
      { positionId: 'p2', symbol: 'ETHUSDT', side: 'short', exitPending: false },
    ];
    const readingsExit = [
      { symbol: 'BTCUSDT', direction: -1 },
      { symbol: 'ETHUSDT', direction: 1 },
    ];

    const openExitCopy = JSON.parse(JSON.stringify(openExit));
    const readingsExitCopy = JSON.parse(JSON.stringify(readingsExit));

    const exitRes1 = directionExits({ readings: readingsExit, open: openExit });
    const exitRes2 = directionExits({ readings: readingsExit, open: openExit });

    expect(openExit).toEqual(openExitCopy);
    expect(readingsExit).toEqual(readingsExitCopy);
    expect(exitRes1).toEqual(exitRes2);
  });
  it('15. directionExits: a position whose exit is pending reads exit_pending also when its coin has no direction or no row', () => {
    const result = directionExits({
      readings: [{ symbol: 'A', direction: null }],
      open: [
        { positionId: 'a', symbol: 'A', side: 'long', exitPending: true },
        { positionId: 'b', symbol: 'B', side: 'short', exitPending: true },
      ],
    });
    expect(result.exits).toEqual([]);
    expect(result.detail.map((d) => [d.positionId, d.direction, d.decision, d.why])).toEqual([
      ['a', null, 'hold', 'exit_pending'],
      ['b', null, 'hold', 'exit_pending'],
    ]);
  });
});
