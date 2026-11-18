import { intervalToMs } from '@/lib/intervals';
import type { EnterIntent } from './intents';
import { CONTROL_RULE, type ControlRuleConfig, type EntrySkipReason, type RuleOpenPosition } from './rules';
import { tailCutoffs, tailSignal } from './tail';
import type { TraderBook } from './types';

/**
 * How a managed book executes its rule: a post-only limit entry at the signal bar's close and a
 * post-only limit exit at the touch, each resting restMs before a market order replaces it. The
 * optional parts add a protective stop, an information exit and a longer hold (engine version 3).
 */
export interface ManagedPlan {
  /** A limit entry or exit rests this long, then a market order replaces it. At most one hour. */
  restMs: number;
  /**
   * The protective stop is this many median true ranges of the last 1,000 closed perp bars up to the
   * signal bar, through stopsFor (floored at 0.5%, capped at 25%). Only 2 exists. Absent: no stop.
   */
  stopUnits?: 2;
  /**
   * The information exit: at each bar close the reading is ranked again on the entry's window with
   * the quantiles moved this far toward the centre. Absent: no information exit.
   */
  exitShift?: number;
  /** The position closes at the latest this many bars after the signal bar closed. Absent: holdBars. */
  maxHoldBars?: number;
}

/** The longest rest of a managed limit order. */
export const MAX_MANAGED_REST_MS = 3_600_000;

/** A rule that enters when a reading is in the tail of that coin's own recent readings. */
export interface TailRuleConfig {
  kind: 'tail';
  ruleId: string;
  book: TraderBook;
  interval: string;
  /** Which stored reading the rule ranks. */
  reading: 'trend';
  /** The window: this many bars before the signal bar. */
  lookbackBars: number;
  /** No decision with fewer readings than this in the window. */
  minReadings: number;
  upperQ: number;
  lowerQ: number;
  /** The position closes this many bars after the entry bar opened. */
  holdBars: number;
  /** Fraction of equity posted as margin per position. */
  sizeFraction: number;
  /** No entry when the evaluation runs later than this after the bar close. */
  maxEntryDelayMs: number;
  /** Absent: market orders, as the control. Present: limit orders as the plan says. */
  managed?: ManagedPlan;
}

export type BookRuleConfig = ControlRuleConfig | TailRuleConfig;

export const P1A_RULE: TailRuleConfig = {
  kind: 'tail',
  ruleId: 'p1a-trend-tail-perp-4h',
  book: 'p1a',
  interval: '4h',
  reading: 'trend',
  lookbackBars: 1080,
  minReadings: 540,
  upperQ: 0.9,
  lowerQ: 0.1,
  holdBars: 4,
  sizeFraction: 0.1,
  maxEntryDelayMs: 600_000,
};

/**
 * Engine version 3, the static twin: the 4h trend rule at the 80th and 20th percentiles, traded as the
 * control (market entry, 16-hour time stop). Unvalidated, run by the owner's override as a forward
 * record paired with its dynamic twin.
 */
export const T80_RULE: TailRuleConfig = {
  kind: 'tail',
  ruleId: 't80-trend-tail-perp-4h',
  book: 't80',
  interval: '4h',
  reading: 'trend',
  lookbackBars: 1080,
  minReadings: 540,
  upperQ: 0.8,
  lowerQ: 0.2,
  holdBars: 4,
  sizeFraction: 0.1,
  maxEntryDelayMs: 600_000,
};

/**
 * Engine version 3, the dynamic twin: the same signal, a limit entry at the signal close and limit
 * exits at the touch (15 minutes, then market), a protective stop of 2 median true ranges, an
 * information exit at the 60th and 40th percentiles (or the reading crossing 0), at most 24 hours.
 */
export const T80D_RULE: TailRuleConfig = {
  ...T80_RULE,
  ruleId: 't80d-trend-tail-managed-perp-4h',
  book: 't80d',
  managed: { restMs: 900_000, stopUnits: 2, exitShift: 0.2, maxHoldBars: 6 },
};

/** Every rule that trades a book, for looking a rule up by its id. The engine's book order is set by its own config. */
export const BOOK_RULES: readonly BookRuleConfig[] = [CONTROL_RULE, P1A_RULE, T80_RULE, T80D_RULE];

/** One coin's reading of the signal bar and its stored history. */
export interface TailRuleReading {
  symbol: string;
  /** Open time of the bar the reading belongs to. */
  barT: number;
  /** Null when the bar has no reading. */
  reading: number | null;
  /** Stored readings of this coin. Rows outside the window are ignored. */
  history: ReadonlyArray<{ barT: number; value: number }>;
}

/** What the decision of one coin rested on, for the audit trail. */
export interface TailDetail {
  symbol: string;
  reading: number | null;
  upper: number | null;
  lower: number | null;
  readingsUsed: number;
  fromBarT: number;
  toBarT: number;
}

export interface TailEntryDecision {
  intents: EnterIntent[];
  /** One row per coin that produced no intent. `score` is the coin's reading. */
  skips: Array<{ symbol: string; reason: EntrySkipReason; score: number | null }>;
  /** One row per coin whose reading belongs to the signal bar, in input order. Empty when the evaluation is late. */
  detail: TailDetail[];
}

function toOrdinal(n: number): string {
  const mod100 = n % 100;
  if (mod100 >= 11 && mod100 <= 13) {
    return `${n}th`;
  }
  switch (n % 10) {
    case 1:
      return `${n}st`;
    case 2:
      return `${n}nd`;
    case 3:
      return `${n}rd`;
    default:
      return `${n}th`;
  }
}

/** The words of an entry: 'v8 trend on perp 4h bars 41.20 above its 180-day 90th percentile 37.85'. */
export function tailReasonText(args: {
  config: Pick<TailRuleConfig, 'interval' | 'lookbackBars' | 'upperQ' | 'lowerQ'>;
  side: 'long' | 'short';
  reading: number;
  cutoff: number;
}): string {
  const barMs = intervalToMs(args.config.interval);
  const days = (args.config.lookbackBars * barMs) / 86_400_000;
  const daysStr = Number.isInteger(days) ? `${days}` : days.toFixed(1);
  const q = args.side === 'long' ? args.config.upperQ : args.config.lowerQ;
  const n = Math.round(q * 100);
  const ordinal = toOrdinal(n);
  const rel = args.side === 'long' ? 'above' : 'below';
  return `v8 trend on perp ${args.config.interval} bars ${args.reading.toFixed(2)} ${rel} its ${daysStr}-day ${ordinal} percentile ${args.cutoff.toFixed(2)}`;
}

/** Entries of a tail rule for the bar that opened at barT, evaluated at now. */
export function tailEntries(args: {
  config: TailRuleConfig;
  barT: number;
  now: number;
  readings: readonly TailRuleReading[];
  open: readonly RuleOpenPosition[];
  /** Symbols of this book with an entry order resting or just sent. */
  pendingEntrySymbols: readonly string[];
}): TailEntryDecision {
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
  if (config.reading !== 'trend') {
    throw new RangeError(
      `config reading must be 'trend' (got '${config.reading}')`
    );
  }
  if (
    !Number.isInteger(config.lookbackBars) ||
    config.lookbackBars < 1 ||
    !Number.isInteger(config.minReadings) ||
    config.minReadings < 1 ||
    config.minReadings > config.lookbackBars ||
    !Number.isFinite(config.lowerQ) ||
    !Number.isFinite(config.upperQ) ||
    !(config.lowerQ > 0 && config.lowerQ < config.upperQ && config.upperQ < 1)
  ) {
    throw new RangeError('Invalid tail rule window parameters');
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
        score: row.reading,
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
  const detail: TailDetail[] = [];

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
        score: row.reading,
      });
      continue;
    }

    const c = tailCutoffs(row.history, {
      barT: args.barT,
      barMs,
      lookbackBars: config.lookbackBars,
      minReadings: config.minReadings,
      upperQ: config.upperQ,
      lowerQ: config.lowerQ,
    });

    const isFiniteReading =
      row.reading !== null && Number.isFinite(row.reading);

    detail.push({
      symbol: row.symbol,
      reading: isFiniteReading ? (row.reading as number) : null,
      upper: c.upper,
      lower: c.lower,
      readingsUsed: c.used,
      fromBarT: c.fromBarT,
      toBarT: c.toBarT,
    });

    if (!isFiniteReading) {
      skips.push({
        symbol: row.symbol,
        reason: 'no_score',
        score: null,
      });
      continue;
    }

    if (openSymbols.has(row.symbol)) {
      skips.push({
        symbol: row.symbol,
        reason: 'position_open',
        score: row.reading,
      });
      continue;
    }

    if (pendingSymbols.has(row.symbol)) {
      skips.push({
        symbol: row.symbol,
        reason: 'entry_pending',
        score: row.reading,
      });
      continue;
    }

    if (c.upper === null) {
      skips.push({
        symbol: row.symbol,
        reason: 'short_history',
        score: row.reading,
      });
      continue;
    }

    const s = tailSignal(row.reading, c);
    if (s === 1) {
      intents.push({
        kind: 'enter',
        ruleId: config.ruleId,
        symbol: row.symbol,
        side: 'long',
        orderType: 'market',
        signalBarT: args.barT,
        score: row.reading as number,
        timeStopAt: barClose + config.holdBars * barMs,
        reason: tailReasonText({
          config,
          side: 'long',
          reading: row.reading as number,
          cutoff: c.upper!,
        }),
      });
    } else if (s === -1) {
      intents.push({
        kind: 'enter',
        ruleId: config.ruleId,
        symbol: row.symbol,
        side: 'short',
        orderType: 'market',
        signalBarT: args.barT,
        score: row.reading as number,
        timeStopAt: barClose + config.holdBars * barMs,
        reason: tailReasonText({
          config,
          side: 'short',
          reading: row.reading as number,
          cutoff: c.lower!,
        }),
      });
    } else {
      skips.push({
        symbol: row.symbol,
        reason: 'inside_cutoffs',
        score: row.reading,
      });
    }
  }

  return { intents, skips, detail };
}
