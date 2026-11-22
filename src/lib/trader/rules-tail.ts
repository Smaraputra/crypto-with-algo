import { intervalToMs } from '@/lib/intervals';
import type { EnterIntent } from './intents';
import { CONTROL_RULE, type ControlRuleConfig, type EntrySkipReason, type RuleOpenPosition } from './rules';
import { STF_RULE, STFD_RULE, type FlipRuleConfig } from './rules-flip';
import { gateMedian, medianGate } from './median-gate';
import { tailCutoffs, tailSignal } from './tail';
import type { TrailPlan } from './trail';
import { signalFreshness } from './episode';
import type { TraderBook } from './types';

/** Engine version 9: a full take-profit at the stop's distance on the other side of the fill, closed at market when touched. */
export interface TargetPlan {
  /** The target sits this many units from the fill, the same units as the stop. Only 2 exists (the stop distance). */
  units: 2;
}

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
  /**
   * What the information exit watches. 'reading' (the default, a tail rule): the ranked reading
   * falling back, which needs exitShift. 'direction' (a flip rule, engine version 6): the stored
   * direction turning against the position, which takes no exitShift.
   */
  exit?: 'reading' | 'direction';
  /** Engine version 8: the stop trails the best price. Absent: the stop stays where the fill put it. */
  trail?: TrailPlan;
  /** Engine version 9: a take-profit at the stop's distance. Absent: no target. Needs stopUnits, refused together with trail. */
  target?: TargetPlan;
}

/** The longest rest of a managed limit order. */
export const MAX_MANAGED_REST_MS = 3_600_000;

/** The stored reading kinds a tail rule can rank: the ones on a continuous scale. (The SuperTrend direction is one of two values and has no tail.) */
export const TAIL_READING_KINDS = ['trend', 'price4', 'momentum'] as const;
export type TailReadingKind = (typeof TAIL_READING_KINDS)[number];

/** How an entry reason names each reading. The trend text is the one stored since engine version 2. */
export const TAIL_READING_LABELS: Readonly<Record<TailReadingKind, string>> = {
  trend: 'v8 trend',
  price4: 'v8 price composite',
  momentum: 'v8 momentum',
};

/** A rule that enters when a reading is in the tail of that coin's own recent readings. */
export interface TailRuleConfig {
  kind: 'tail';
  ruleId: string;
  book: TraderBook;
  interval: string;
  /** Which stored reading the rule ranks. */
  reading: TailReadingKind;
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
  /**
   * A second reading that must agree before an entry (engine version 5): a long only when the gate
   * reading of the signal bar is ABOVE its own median over the same window (the lookbackBars bars
   * before, at least minReadings readings), a short only when it is BELOW it. It gates entries only,
   * never an exit. Absent: no gate.
   */
  gate?: { reading: TailReadingKind };
  /** Engine version 8: a signal is entered only when it is the first of its episode. The re-arm lines are the entry quantiles moved this far toward the centre. Absent: every signal bar can enter, as before. */
  episode?: {
    rearmShift: number;
    /**
     * How many bars back the episode is looked for. The engine reads this many bars of readings more
     * than the rule's window, so that every earlier bar is judged on its own cutoffs.
     */
    maxBars: number;
  };
}

export type BookRuleConfig = ControlRuleConfig | TailRuleConfig | FlipRuleConfig;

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

/**
 * Engine version 8, unvalidated, run by the owner's override of 2026-11-21 as a forward record paired with t80d:
 * the t80d signal and managed plan with a trailing stop of 2 median true ranges.
 */
/**
 * How many 4h bars back an episode book looks for the bar that ended the last episode: 180 bars, 30
 * days. A signal with no such bar in 30 days is not fresh.
 */
export const EPISODE_MAX_BARS = 180;

export const T80T_RULE: TailRuleConfig = {
  ...T80D_RULE,
  ruleId: 't80t-trend-tail-trail-perp-4h',
  book: 't80t',
  managed: { ...T80D_RULE.managed!, trail: { activateUnits: 2, distanceUnits: 2 } },
};

/**
 * Engine version 8, unvalidated, run by the owner's override of 2026-11-21 as a forward record paired with t80d:
 * the t80d signal with an episode re-arm shift of 0.2.
 */
export const T80E_RULE: TailRuleConfig = {
  ...T80D_RULE,
  ruleId: 't80e-trend-tail-episode-perp-4h',
  book: 't80e',
  episode: { rearmShift: 0.2, maxBars: EPISODE_MAX_BARS },
};

/**
 * Engine version 8, unvalidated, run by the owner's override of 2026-11-21 as a forward record paired with t80d:
 * the t80d signal and managed plan with both trailing stop and episode re-arm.
 */
export const T80X_RULE: TailRuleConfig = {
  ...T80D_RULE,
  ruleId: 't80x-trend-tail-trail-episode-perp-4h',
  book: 't80x',
  managed: { ...T80D_RULE.managed!, trail: { activateUnits: 2, distanceUnits: 2 } },
  episode: { rearmShift: 0.2, maxBars: EPISODE_MAX_BARS },
};

/**
 * Engine version 9, unvalidated, run by the owner's decision of 2026-11-22 as a forward record paired with t80e:
 * the t80e signal, episode filter and managed plan plus a full take-profit at the stop's distance, closed at market.
 */
export const T80EP_RULE: TailRuleConfig = {
  ...T80E_RULE,
  ruleId: 't80ep-trend-tail-episode-target-perp-4h',
  book: 't80ep',
  managed: { ...T80E_RULE.managed!, target: { units: 2 } },
};

/**
 * Engine version 4, the static twin of PC90: the price composite `price4` (the four price categories
 * of the v8 score with fixed weights: 3/7 trend, 2/7 momentum, 1/7 volume, 1/7 volatility) of the
 * closed 4h perpetual bar above its own 90th percentile of the 1,080 bars before and above 0 is long,
 * below the 10th and below 0 is short. Traded as the control (market entry, 16-hour time stop).
 * Unvalidated, run by the owner's override as a forward record paired with its dynamic twin.
 */
export const PC90_RULE: TailRuleConfig = {
  kind: 'tail',
  ruleId: 'pc90-price4-tail-perp-4h',
  book: 'pc90',
  interval: '4h',
  reading: 'price4',
  lookbackBars: 1080,
  minReadings: 540,
  upperQ: 0.9,
  lowerQ: 0.1,
  holdBars: 4,
  sizeFraction: 0.1,
  maxEntryDelayMs: 600_000,
};

/**
 * Engine version 4, the dynamic twin of PC90: the same signal with the managed plan of engine version
 * 3 unchanged (limit entry at the signal close, limit exits at the touch, 15 minutes then market, a
 * protective stop of 2 median true ranges, at most 24 hours). Its information exit is the composite
 * falling back inside its 70th (long) or 30th (short) percentile, or crossing 0.
 */
export const PC90D_RULE: TailRuleConfig = {
  ...PC90_RULE,
  ruleId: 'pc90d-price4-tail-managed-perp-4h',
  book: 'pc90d',
  managed: { restMs: 900_000, stopUnits: 2, exitShift: 0.2, maxHoldBars: 6 },
};

/**
 * Engine version 9, unvalidated, run by the owner's decision of 2026-11-22 as a forward record paired with pc90d:
 * the pc90d signal and managed plan plus a full take-profit at the stop's distance, closed at market.
 */
export const PC90P_RULE: TailRuleConfig = {
  ...PC90D_RULE,
  ruleId: 'pc90p-price4-tail-managed-target-perp-4h',
  book: 'pc90p',
  managed: { ...PC90D_RULE.managed!, target: { units: 2 } },
};

/**
 * Engine version 5, the static twin of MT90: P1-A's trend tail (90th and 10th percentiles of the
 * 1,080 bars before, above or below 0), entered only when the v8 momentum reading of the same bar is
 * above (long) or below (short) its own median over the same window. Traded as the control.
 * Unvalidated, run by the owner's override as a forward record paired with its dynamic twin.
 */
export const MT90_RULE: TailRuleConfig = {
  kind: 'tail',
  ruleId: 'mt90-trend-momentum-gate-perp-4h',
  book: 'mt90',
  interval: '4h',
  reading: 'trend',
  lookbackBars: 1080,
  minReadings: 540,
  upperQ: 0.9,
  lowerQ: 0.1,
  holdBars: 4,
  sizeFraction: 0.1,
  maxEntryDelayMs: 600_000,
  gate: { reading: 'momentum' },
};

/**
 * Engine version 5, the dynamic twin of MT90: the same signal and gate with the managed plan of
 * engine version 3 unchanged. Its information exit is the trend back inside its 70th (long) or 30th
 * (short) percentile, or crossing 0: the gate decides entries only.
 */
export const MT90D_RULE: TailRuleConfig = {
  ...MT90_RULE,
  ruleId: 'mt90d-trend-momentum-gate-managed-perp-4h',
  book: 'mt90d',
  managed: { restMs: 900_000, stopUnits: 2, exitShift: 0.2, maxHoldBars: 6 },
};

/** Every rule that trades a book, for looking a rule up by its id. The engine's book order is set by its own config. */
export const BOOK_RULES: readonly BookRuleConfig[] = [
  CONTROL_RULE,
  P1A_RULE,
  T80_RULE,
  T80D_RULE,
  PC90_RULE,
  PC90D_RULE,
  MT90_RULE,
  MT90D_RULE,
  STF_RULE,
  STFD_RULE,
];

/** One coin's reading of the signal bar and its stored history. */
export interface TailRuleReading {
  symbol: string;
  /** Open time of the bar the reading belongs to. */
  barT: number;
  /** Null when the bar has no reading. */
  reading: number | null;
  /** Stored readings of this coin. Rows outside the window are ignored. */
  history: ReadonlyArray<{ barT: number; value: number }>;
  /**
   * A gated rule only: the gate reading of the signal bar (null when there is none) and its stored
   * history. A null history: the gate window was not read (no trend reading to judge, no gate
   * reading, or the read failed).
   */
  gate?: { reading: number | null; history: ReadonlyArray<{ barT: number; value: number }> | null };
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
  /**
   * A gated rule only: the gate reading, the median of its window and the readings it was taken over.
   * `windowRead: false` when the gate window was not read, so that "no median" is not taken for an
   * empty history.
   */
  gate?: { reading: number | null; median: number | null; readingsUsed: number; windowRead?: false };
  fresh?: { fresh: boolean; why: string; decidedAtBarT: number | null };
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

/** The words of an entry: 'v8 trend on perp 4h bars 41.20 above its 180-day 90th percentile 37.85'. The reading is named by its kind (the trend when the config names none). */
export function tailReasonText(args: {
  config: Pick<TailRuleConfig, 'interval' | 'lookbackBars' | 'upperQ' | 'lowerQ'> & { reading?: TailReadingKind };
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
  const label = TAIL_READING_LABELS[args.config.reading ?? 'trend'];
  if (label === undefined) {
    throw new RangeError(`no label for the reading '${String(args.config.reading)}'`);
  }
  return `${label} on perp ${args.config.interval} bars ${args.reading.toFixed(2)} ${rel} its ${daysStr}-day ${ordinal} percentile ${args.cutoff.toFixed(2)}`;
}

/** The words a gated entry adds to its reason: ', v8 momentum 12.30 above its 180-day median 4.10'. */
export function gateReasonText(args: {
  config: Pick<TailRuleConfig, 'interval' | 'lookbackBars'> & { gate: { reading: TailReadingKind } };
  side: 'long' | 'short';
  value: number;
  median: number;
}): string {
  const barMs = intervalToMs(args.config.interval);
  const days = (args.config.lookbackBars * barMs) / 86_400_000;
  const daysStr = Number.isInteger(days) ? `${days}` : days.toFixed(1);
  const label = TAIL_READING_LABELS[args.config.gate.reading];
  if (label === undefined) {
    throw new RangeError(`no label for the gate reading '${String(args.config.gate.reading)}'`);
  }
  const rel = args.side === 'long' ? 'above' : 'below';
  return `, ${label} ${args.value.toFixed(2)} ${rel} its ${daysStr}-day median ${args.median.toFixed(2)}`;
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
  if (!(TAIL_READING_KINDS as readonly string[]).includes(config.reading)) {
    throw new RangeError(
      `config reading must be one of ${TAIL_READING_KINDS.join(', ')} (got '${config.reading}')`
    );
  }
  if (config.gate !== undefined && !(TAIL_READING_KINDS as readonly string[]).includes(config.gate?.reading)) {
    throw new RangeError(
      `config gate reading must be one of ${TAIL_READING_KINDS.join(', ')} (got '${String(config.gate?.reading)}')`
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
  if (config.episode !== undefined) {
    if (
      !Number.isInteger(config.episode.maxBars) ||
      config.episode.maxBars < 1 ||
      !Number.isFinite(config.episode.rearmShift) ||
      config.episode.rearmShift <= 0 ||
      !(config.upperQ - config.episode.rearmShift > config.lowerQ + config.episode.rearmShift)
    ) {
      throw new RangeError(
        'config episode.rearmShift must be a finite number > 0 and upperQ - rearmShift > lowerQ + rearmShift'
      );
    }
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

    const gateParams = {
      barT: args.barT,
      barMs,
      lookbackBars: config.lookbackBars,
      minReadings: config.minReadings,
    };
    const gateValue =
      row.gate !== undefined && row.gate.reading !== null && Number.isFinite(row.gate.reading) ? row.gate.reading : null;
    const gateHistory = row.gate?.history ?? null;
    let gateDetail: TailDetail['gate'];
    if (config.gate !== undefined) {
      const gm = gateMedian(gateHistory ?? [], gateParams);
      gateDetail = {
        reading: gateValue,
        median: gm.median,
        readingsUsed: gm.readingsUsed,
        ...(gateHistory === null ? { windowRead: false as const } : {}),
      };
    }

    const detailRow: TailDetail = {
      symbol: row.symbol,
      reading: isFiniteReading ? (row.reading as number) : null,
      upper: c.upper,
      lower: c.lower,
      readingsUsed: c.used,
      fromBarT: c.fromBarT,
      toBarT: c.toBarT,
      ...(gateDetail !== undefined ? { gate: gateDetail } : {}),
    };
    detail.push(detailRow);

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
    // A gated rule enters only when its gate agrees with the side of the signal.
    let gateText = '';
    if (s !== 0 && config.gate !== undefined) {
      const side = s === 1 ? 'long' : 'short';
      const g = medianGate({ value: gateValue, history: gateHistory ?? [], side, params: gateParams });
      if (!g.open) {
        skips.push({
          symbol: row.symbol,
          reason: g.why === 'gate_closed' ? 'gate_closed' : 'gate_missing',
          score: row.reading,
        });
        continue;
      }
      gateText = gateReasonText({
        config: { ...config, gate: config.gate },
        side,
        value: g.value as number,
        median: g.median as number,
      });
    }

    if (s !== 0 && config.episode !== undefined) {
      const side = s === 1 ? 'long' : 'short';
      const rearmCutoffs = tailCutoffs(row.history, {
        barT: args.barT,
        barMs,
        lookbackBars: config.lookbackBars,
        minReadings: config.minReadings,
        upperQ: config.upperQ - config.episode.rearmShift,
        lowerQ: config.lowerQ + config.episode.rearmShift,
      });

      let f: { fresh: boolean; why: string; decidedAtBarT: number | null };
      if (rearmCutoffs.upper === null || rearmCutoffs.lower === null || c.upper === null || c.lower === null) {
        f = { fresh: false, why: 'no_rearm_in_window', decidedAtBarT: null };
      } else {
        f = signalFreshness({
          side,
          barT: args.barT,
          barMs,
          maxBars: config.episode.maxBars,
          history: row.history,
          upper: c.upper,
          lower: c.lower,
          rearmUpper: rearmCutoffs.upper,
          rearmLower: rearmCutoffs.lower,
          // Each earlier bar on its own window, as the engine judged it on that bar. The engine reads
          // maxBars bars of readings more than the window, so these windows are complete.
          cutoffsAt: (earlierBarT) => {
            const ep = config.episode!;
            const own = tailCutoffs(row.history, { barT: earlierBarT, barMs, lookbackBars: config.lookbackBars, minReadings: config.minReadings, upperQ: config.upperQ, lowerQ: config.lowerQ });
            const ownRearm = tailCutoffs(row.history, { barT: earlierBarT, barMs, lookbackBars: config.lookbackBars, minReadings: config.minReadings, upperQ: config.upperQ - ep.rearmShift, lowerQ: config.lowerQ + ep.rearmShift });
            if (own.upper === null || own.lower === null || ownRearm.upper === null || ownRearm.lower === null) return null;
            return { upper: own.upper, lower: own.lower, rearmUpper: ownRearm.upper, rearmLower: ownRearm.lower };
          },
        });
      }

      detailRow.fresh = { fresh: f.fresh, why: f.why, decidedAtBarT: f.decidedAtBarT };

      if (!f.fresh) {
        skips.push({
          symbol: row.symbol,
          reason: 'not_fresh',
          score: row.reading,
        });
        continue;
      }
    }

    const episodeText = config.episode !== undefined ? ', first signal of its episode' : '';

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
        reason:
          tailReasonText({
            config,
            side: 'long',
            reading: row.reading as number,
            cutoff: c.upper!,
          }) + gateText + episodeText,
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
        reason:
          tailReasonText({
            config,
            side: 'short',
            reading: row.reading as number,
            cutoff: c.lower!,
          }) + gateText + episodeText,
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
