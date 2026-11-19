import { intervalToMs } from '@/lib/intervals';
import type { EnterIntent } from './intents';
import type { EntrySkipReason, RuleOpenPosition } from './rules';
import type { ManagedPlan } from './rules-tail';
import type { PositionSide, TraderBook } from './types';

/**
 * The direction a flip rule reads: SuperTrend with the period and the multiplier the trend category of
 * the score row votes with (the defaults of computeSuperTrend, pinned by a test). The rule's texts
 * name it from here.
 */
export const FLIP_DIRECTION = { name: 'SuperTrend', period: 10, multiplier: 3 } as const;

/** A rule that enters when a stored direction turns and the trend reading agrees with the new direction. */
export interface FlipRuleConfig {
  kind: 'flip';
  ruleId: string;
  book: TraderBook;
  interval: string;
  /** The position closes this many bars after the entry bar opened. */
  holdBars: number;
  /** Fraction of equity posted as margin per position. */
  sizeFraction: number;
  /** No entry when the evaluation runs later than this after the bar close. */
  maxEntryDelayMs: number;
  /** Absent: market orders, as the control. Present: limit orders as the plan says. */
  managed?: ManagedPlan;
}

/** One coin's direction of the signal bar, the stored direction of the bar before, and its trend reading. */
export interface FlipRuleReading {
  symbol: string;
  /** Open time of the bar the readings belong to. */
  barT: number;
  /** SuperTrend direction of the signal bar: 1 up, -1 down, null when there is none. */
  direction: number | null;
  /** The stored direction of the bar that opened one bar earlier, or null. */
  previous: number | null;
  /** The v8 trend reading of the signal bar, or null. */
  trend: number | null;
}

/** What the decision of one coin rested on, for the audit trail. */
export interface FlipDetail {
  symbol: string;
  direction: 1 | -1 | null;
  previous: 1 | -1 | null;
  trend: number | null;
}

export interface FlipEntryDecision {
  intents: EnterIntent[];
  /** One row per coin that produced no intent. score is the coin's trend reading. */
  skips: Array<{ symbol: string; reason: EntrySkipReason; score: number | null }>;
  /** One row per coin whose readings belong to the signal bar, in input order. Empty when the evaluation is late. */
  detail: FlipDetail[];
}

/** The words of an entry: 'SuperTrend turned up on perp 4h bars, v8 trend 12.30 above 0'. */
export function flipReasonText(args: {
  interval: string;
  side: 'long' | 'short';
  trend: number;
}): string {
  const dirWord = args.side === 'long' ? 'up' : 'down';
  const relWord = args.side === 'long' ? 'above' : 'below';
  return `SuperTrend turned ${dirWord} on perp ${args.interval} bars, v8 trend ${args.trend.toFixed(2)} ${relWord} 0`;
}

function filterDirection(val: unknown): 1 | -1 | null {
  return val === 1 ? 1 : val === -1 ? -1 : null;
}

function filterTrend(val: unknown): number | null {
  return typeof val === 'number' && Number.isFinite(val) ? val : null;
}

/** Entries of a flip rule for the bar that opened at barT, evaluated at now. */
export function flipEntries(args: {
  config: FlipRuleConfig;
  barT: number;
  now: number;
  readings: readonly FlipRuleReading[];
  open: readonly RuleOpenPosition[];
  /** Symbols of this book with an entry order resting or just sent. */
  pendingEntrySymbols: readonly string[];
}): FlipEntryDecision {
  if (!Number.isFinite(args.barT) || !Number.isFinite(args.now)) {
    throw new RangeError(
      `barT and now must be finite numbers (got barT=${args.barT}, now=${args.now})`
    );
  }
  const { config } = args;
  if (
    !config ||
    !Number.isFinite(config.holdBars) ||
    config.holdBars <= 0 ||
    !Number.isFinite(config.maxEntryDelayMs) ||
    config.maxEntryDelayMs <= 0
  ) {
    throw new RangeError(
      'config holdBars and maxEntryDelayMs must be finite numbers > 0'
    );
  }

  const barMs = intervalToMs(config.interval);
  if (args.barT % barMs !== 0) {
    throw new RangeError(
      `barT ${args.barT} is not on the ${config.interval} grid`
    );
  }

  const barClose = args.barT + barMs;

  if (args.now - barClose > config.maxEntryDelayMs || args.now < barClose) {
    return {
      intents: [],
      skips: args.readings.map((row) => ({
        symbol: row.symbol,
        reason: 'late' as const,
        score: row.trend,
      })),
      detail: [],
    };
  }

  const intents: EnterIntent[] = [];
  const skips: Array<{
    symbol: string;
    reason: EntrySkipReason;
    score: number | null;
  }> = [];
  const detail: FlipDetail[] = [];

  const seenSymbols = new Set<string>();
  const openSymbols = new Set(args.open.map((p) => p.symbol));
  const pendingSymbols = new Set(args.pendingEntrySymbols);

  for (const row of args.readings) {
    if (seenSymbols.has(row.symbol)) {
      continue;
    }
    seenSymbols.add(row.symbol);

    if (row.barT !== args.barT) {
      skips.push({
        symbol: row.symbol,
        reason: 'wrong_bar',
        score: row.trend,
      });
      continue;
    }

    const direction = filterDirection(row.direction);
    const previous = filterDirection(row.previous);
    const trend = filterTrend(row.trend);

    detail.push({
      symbol: row.symbol,
      direction,
      previous,
      trend,
    });

    if (direction === null || previous === null || trend === null) {
      skips.push({
        symbol: row.symbol,
        reason: 'no_direction',
        score: trend,
      });
      continue;
    }

    if (openSymbols.has(row.symbol)) {
      skips.push({
        symbol: row.symbol,
        reason: 'position_open',
        score: trend,
      });
      continue;
    }

    if (pendingSymbols.has(row.symbol)) {
      skips.push({
        symbol: row.symbol,
        reason: 'entry_pending',
        score: trend,
      });
      continue;
    }

    if (direction === previous) {
      skips.push({
        symbol: row.symbol,
        reason: 'no_flip',
        score: trend,
      });
      continue;
    }

    if (direction === 1 && trend > 0) {
      intents.push({
        kind: 'enter',
        ruleId: config.ruleId,
        symbol: row.symbol,
        side: 'long',
        orderType: 'market',
        signalBarT: args.barT,
        score: trend,
        timeStopAt: barClose + config.holdBars * barMs,
        reason: flipReasonText({
          interval: config.interval,
          side: 'long',
          trend,
        }),
      });
    } else if (direction === -1 && trend < 0) {
      intents.push({
        kind: 'enter',
        ruleId: config.ruleId,
        symbol: row.symbol,
        side: 'short',
        orderType: 'market',
        signalBarT: args.barT,
        score: trend,
        timeStopAt: barClose + config.holdBars * barMs,
        reason: flipReasonText({
          interval: config.interval,
          side: 'short',
          trend,
        }),
      });
    } else {
      skips.push({
        symbol: row.symbol,
        reason: 'trend_disagrees',
        score: trend,
      });
    }
  }

  return { intents, skips, detail };
}

export interface DirectionWatch {
  positionId: string;
  symbol: string;
  side: PositionSide;
  exitPending: boolean;
}

export const DIRECTION_WHYS = ['turned', 'same', 'no_direction', 'exit_pending'] as const;
export type DirectionWhy = (typeof DIRECTION_WHYS)[number];

export interface DirectionDetail {
  positionId: string;
  symbol: string;
  side: PositionSide;
  direction: 1 | -1 | null;
  decision: 'close' | 'hold';
  why: DirectionWhy;
}

export interface DirectionExit {
  positionId: string;
  symbol: string;
  side: PositionSide;
  reason: string;
}

/** Every direction exit reason starts with this. The pair report reads it as an information exit. */
export const DIRECTION_EXIT_PREFIX = 'direction turned';

/**
 * The direction exits of one bar: one detail row per open position in the order given, and one exit
 * per position whose direction has turned against it (a long when the bar's direction is -1, a short
 * when it is 1).
 */
export function directionExits(args: {
  readings: ReadonlyArray<{ symbol: string; direction: number | null }>;
  open: readonly DirectionWatch[];
}): { exits: DirectionExit[]; detail: DirectionDetail[] } {
  const symbolDirections = new Map<string, 1 | -1 | null>();
  for (const row of args.readings) {
    if (!row || typeof row.symbol !== 'string') {
      continue;
    }
    if (!symbolDirections.has(row.symbol)) {
      symbolDirections.set(row.symbol, filterDirection(row.direction));
    }
  }

  const exits: DirectionExit[] = [];
  const detail: DirectionDetail[] = [];

  for (const pos of args.open) {
    const dir = symbolDirections.get(pos.symbol) ?? null;
    if (pos.exitPending) {
      detail.push({
        positionId: pos.positionId,
        symbol: pos.symbol,
        side: pos.side,
        direction: dir,
        decision: 'hold',
        why: 'exit_pending',
      });
      continue;
    }

    if (dir === null) {
      detail.push({
        positionId: pos.positionId,
        symbol: pos.symbol,
        side: pos.side,
        direction: null,
        decision: 'hold',
        why: 'no_direction',
      });
      continue;
    }

    if (
      (pos.side === 'long' && dir === -1) ||
      (pos.side === 'short' && dir === 1)
    ) {
      const reason = `${DIRECTION_EXIT_PREFIX}: SuperTrend ${pos.side === 'long' ? 'down' : 'up'}`;
      detail.push({
        positionId: pos.positionId,
        symbol: pos.symbol,
        side: pos.side,
        direction: dir,
        decision: 'close',
        why: 'turned',
      });
      exits.push({
        positionId: pos.positionId,
        symbol: pos.symbol,
        side: pos.side,
        reason,
      });
      continue;
    }

    detail.push({
      positionId: pos.positionId,
      symbol: pos.symbol,
      side: pos.side,
      direction: dir,
      decision: 'hold',
      why: 'same',
    });
  }

  return { exits, detail };
}

/**
 * Engine version 6, the static twin of STF: the SuperTrend direction (10, 3) of the closed 4h
 * perpetual bar differs from the stored direction of the bar before, and the v8 trend reading of the
 * bar has the sign of the new direction. Up with the trend above 0 is long, down with the trend below
 * 0 is short. Traded as the control (market entry, 16-hour time stop). Unvalidated, run by the
 * owner's override as a forward record paired with its dynamic twin.
 */
export const STF_RULE: FlipRuleConfig = {
  kind: 'flip',
  ruleId: 'stf-supertrend-flip-perp-4h',
  book: 'stf',
  interval: '4h',
  holdBars: 4,
  sizeFraction: 0.1,
  maxEntryDelayMs: 600_000,
};

/**
 * Engine version 6, the dynamic twin of STF: the same signal with the managed plan of engine version
 * 3 (limit entry at the signal close, limit exits at the touch, 15 minutes then market, a protective
 * stop of 2 median true ranges, at most 24 hours). Its information exit is the direction turning
 * against the position.
 */
export const STFD_RULE: FlipRuleConfig = {
  ...STF_RULE,
  ruleId: 'stfd-supertrend-flip-managed-perp-4h',
  book: 'stfd',
  managed: { restMs: 900_000, stopUnits: 2, exit: 'direction', maxHoldBars: 6 },
};
