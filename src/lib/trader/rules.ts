import { intervalToMs } from '@/lib/intervals';
import { TIER_BUY_CUTOFF } from '@/lib/signals/calibration';
import type { EnterIntent, ExitIntent } from './intents';
import type { PositionSide, TraderBook } from './types';

/** A rule that enters on a fixed level of the composite score. The other kind is the tail rule in rules-tail.ts. */
export interface ControlRuleConfig {
  kind: 'threshold';
  ruleId: string;
  book: TraderBook;
  interval: string;
  /** Long strictly above +threshold, short strictly below -threshold. */
  threshold: number;
  /** The position closes this many bars after the entry bar opened. */
  holdBars: number;
  /** Fraction of equity posted as margin per position. */
  sizeFraction: number;
  /** No entry when the evaluation runs later than this after the bar close. */
  maxEntryDelayMs: number;
}

export const CONTROL_RULE: ControlRuleConfig = {
  kind: 'threshold',
  ruleId: 'control-v8-perp-4h',
  book: 'control',
  interval: '4h',
  threshold: TIER_BUY_CUTOFF,
  holdBars: 4,
  sizeFraction: 0.1,
  maxEntryDelayMs: 600_000,
};

/** The reading of one coin for one closed bar. score is null when no score could be computed. */
export interface RuleScore {
  symbol: string;
  /** Open time of the scored bar. */
  barT: number;
  score: number | null;
}

/** What the rule needs to know about an open position of its book. */
export interface RuleOpenPosition {
  positionId: string;
  symbol: string;
  side: PositionSide;
  timeStopAt: number | null;
  /** True when an exit order of this position is already resting or was already sent. */
  exitPending: boolean;
}

export const ENTRY_SKIP_REASONS = [
  'no_score',
  'wrong_bar',
  'inside_threshold',
  'position_open',
  'entry_pending',
  'late',
  // The tail rule's own two:
  'short_history',
  'inside_cutoffs',
  // A managed book with a protective stop enters no coin whose stop distance is unknown.
  'no_stop_unit',
  // A managed book enters no coin whose stop would lie beyond the liquidation price.
  'stop_beyond_liquidation',
  // A gated tail rule (engine version 5): the gate reading is on the wrong side of its median, or
  // there is no gate reading or no median to judge it by.
  'gate_closed',
  'gate_missing',
  // A flip rule (engine version 6): no direction of the signal bar or of the bar before (or no trend
  // reading to confirm it), the direction did not turn, or it turned against the sign of the trend.
  'no_direction',
  'no_flip',
  'trend_disagrees',
  // Engine version 8: an episode tail rule enters only the first signal of an episode.
  'not_fresh',
] as const;
export type EntrySkipReason = (typeof ENTRY_SKIP_REASONS)[number];

export interface EntryDecision {
  intents: EnterIntent[];
  /** One row per coin that produced no intent, for the audit trail. */
  skips: Array<{ symbol: string; reason: EntrySkipReason; score: number | null }>;
}

/** Entries of the control rule for the bar that opened at barT, evaluated at now. */
export function controlEntries(args: {
  config: ControlRuleConfig;
  barT: number;
  now: number;
  scores: readonly RuleScore[];
  open: readonly RuleOpenPosition[];
  /** Symbols of this book with an entry order resting or just sent. */
  pendingEntrySymbols: readonly string[];
}): EntryDecision {
  if (!Number.isFinite(args.barT) || !Number.isFinite(args.now)) {
    throw new RangeError(
      `barT and now must be finite numbers (got barT=${args.barT}, now=${args.now})`
    );
  }
  if (
    !args.config ||
    !Number.isFinite(args.config.threshold) ||
    args.config.threshold <= 0 ||
    !Number.isFinite(args.config.holdBars) ||
    args.config.holdBars <= 0 ||
    !Number.isFinite(args.config.maxEntryDelayMs) ||
    args.config.maxEntryDelayMs <= 0
  ) {
    throw new RangeError(
      'config threshold, holdBars and maxEntryDelayMs must be finite numbers > 0'
    );
  }

  const barMs = intervalToMs(args.config.interval);
  const barClose = args.barT + barMs;

  if (args.now - barClose > args.config.maxEntryDelayMs || args.now < barClose) {
    return {
      intents: [],
      skips: args.scores.map((row) => ({
        symbol: row.symbol,
        reason: 'late' as const,
        score: row.score,
      })),
    };
  }

  const intents: EnterIntent[] = [];
  const skips: Array<{
    symbol: string;
    reason: EntrySkipReason;
    score: number | null;
  }> = [];
  const seenSymbols = new Set<string>();
  const openSymbols = new Set(args.open.map((p) => p.symbol));
  const pendingSymbols = new Set(args.pendingEntrySymbols);

  for (const row of args.scores) {
    if (seenSymbols.has(row.symbol)) {
      continue;
    }
    seenSymbols.add(row.symbol);

    if (row.barT !== args.barT) {
      skips.push({ symbol: row.symbol, reason: 'wrong_bar', score: row.score });
      continue;
    }

    if (row.score === null || !Number.isFinite(row.score)) {
      skips.push({ symbol: row.symbol, reason: 'no_score', score: row.score });
      continue;
    }

    if (openSymbols.has(row.symbol)) {
      skips.push({ symbol: row.symbol, reason: 'position_open', score: row.score });
      continue;
    }

    if (pendingSymbols.has(row.symbol)) {
      skips.push({
        symbol: row.symbol,
        reason: 'entry_pending',
        score: row.score,
      });
      continue;
    }

    const { threshold } = args.config;
    if (row.score > threshold) {
      const reason = `v8 composite on perp ${args.config.interval} bars ${row.score.toFixed(2)} above +${threshold}`;
      intents.push({
        kind: 'enter',
        ruleId: args.config.ruleId,
        symbol: row.symbol,
        side: 'long',
        orderType: 'market',
        signalBarT: args.barT,
        score: row.score,
        timeStopAt: barClose + args.config.holdBars * barMs,
        reason,
      });
    } else if (row.score < -threshold) {
      const reason = `v8 composite on perp ${args.config.interval} bars ${row.score.toFixed(2)} below -${threshold}`;
      intents.push({
        kind: 'enter',
        ruleId: args.config.ruleId,
        symbol: row.symbol,
        side: 'short',
        orderType: 'market',
        signalBarT: args.barT,
        score: row.score,
        timeStopAt: barClose + args.config.holdBars * barMs,
        reason,
      });
    } else {
      skips.push({
        symbol: row.symbol,
        reason: 'inside_threshold',
        score: row.score,
      });
    }
  }

  return { intents, skips };
}

/** The reason of a time-stop exit. A time stop fires again by its own condition, so losing its order loses nothing. */
export const TIME_STOP_REASON = 'time stop reached';

/** The reason of an exit by the protective stop. */
export const PROTECTIVE_STOP_REASON = 'protective stop';
/** Engine version 8: the exit reason of a stop that the trail had moved from where the fill put it. */
export const TRAILING_STOP_REASON = 'trailing stop';
/** Engine version 9: the exit reason of a position closed at market because the price reached its take-profit. */
export const TAKE_PROFIT_REASON = 'take profit';

/** The ending of the reason of a managed book's market entry made after its earlier position closed (a re-entry). The notifier reads it. */
export const REENTRY_REASON_SUFFIX = '; market after the earlier position closed';

/** Exits of a time-stop rule at now (the control and the tail rule alike): one market exit for every open position whose time stop is reached and that has no exit pending. */
export function controlExits(args: {
  config: { ruleId: string };
  now: number;
  open: readonly RuleOpenPosition[];
}): ExitIntent[] {
  if (!Number.isFinite(args.now)) {
    throw new RangeError(`now must be a finite number (got ${args.now})`);
  }

  const exits: ExitIntent[] = [];
  for (const pos of args.open) {
    if (
      pos.timeStopAt !== null &&
      args.now >= pos.timeStopAt &&
      !pos.exitPending
    ) {
      exits.push({
        kind: 'exit',
        ruleId: args.config.ruleId,
        symbol: pos.symbol,
        positionId: pos.positionId,
        orderType: 'market',
        reason: TIME_STOP_REASON,
      });
    }
  }

  return exits;
}
