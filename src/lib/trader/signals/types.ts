import { DEMO_BOOK } from '@/lib/trader/demo/types';
import { CONTROL_RULE, type ControlRuleConfig } from '@/lib/trader/rules';
import {
  MT90D_RULE,
  P1A_RULE,
  PC90D_RULE,
  PC90P_RULE,
  T80D_RULE,
  type TailReadingKind,
  type TailRuleConfig,
  T80E_RULE,
  T80EP_RULE,
  T80T_RULE,
  T80X_RULE,
} from '@/lib/trader/rules-tail';
import { FLIP_DIRECTION, STFD_RULE, type FlipRuleConfig } from '@/lib/trader/rules-flip';
import type { TraderBook } from '@/lib/trader/types';
import { intervalToMs } from '@/lib/intervals';

/**
 * The signal notifier: each position a rule of the paper trader opens becomes one signal message
 * on a private Telegram channel, with four price levels and a few reasons, and is then followed
 * until the paper trade closes. Six rules post to the one channel, each message names its rule.
 *
 * The paper trade of CONTROL and P1-A has no stop and no target of its own and exits at its time stop,
 * and the demo follower repeats exactly that. Nothing here changes the engine, its rule or its record.
 * No rule is validated: the tracking is a descriptive forward record, it tests nothing and adds no
 * trial to the research ledger. The messages carry no disclaimer (owner, 2026-11-18): each signal
 * names its rule and describes it in one DESCRIPTION line.
 *
 * Engine version 3 adds a third source, the managed book t80d (tag T80-DYN). Unlike the other two it has
 * a REAL protective stop and limit fills, and its message says so: its SL1 and SL2 are not printed
 * (the real stop replaces them). Engine version 4 adds a fourth, the managed book pc90d (tag
 * PC90-DYN), which ranks the price composite in place of the trend. Engine version 5 adds a fifth,
 * the managed book mt90d (tag MT90-DYN): the trend tail of P1-A entered only when the momentum is
 * on the side of its own median. Engine version 6 adds a sixth, the managed book stfd (tag STF-DYN):
 * a turn of the SuperTrend direction with the trend reading on its side, which leaves when the
 * direction turns back. Every text of a managed rule
 * (its description, its exit line, its paragraph of the legend) is built from the rule's own constants.
 *
 * Owner decisions of 2026-11-16: a private channel, the control rule as the source, SL1 a tight stop
 * and SL2 the hard stop, every signal tracked, the levels sized from the existing rule (SL2 two
 * median true ranges, TP2 four, tier 1 half of each). Owner decisions of 2026-11-17: the trend rule
 * P1-A as a second source, on the same channel, tagged.
 */

function barHours(interval: string): number {
  return intervalToMs(interval) / 3_600_000;
}

/** 'v8 score of the closed 4h bar above +28 (Long) or below -28 (Short). Market entry, exit after 16h. TP and SL are not traded.' */
export function describeControlRule(rule: ControlRuleConfig): string {
  const hold = rule.holdBars * barHours(rule.interval);
  return `v8 score of the closed ${rule.interval} bar above +${rule.threshold} (Long) or below -${rule.threshold} (Short). Market entry, exit after ${hold}h. TP and SL are not traded.`;
}

/** How the texts name the reading a tail rule ranks: in its description, in its fade clause and in its exit line. */
export const TAIL_READING_WORDS: Readonly<Record<TailReadingKind, { described: string; fades: string; exit: string; gate: string }>> = {
  trend: { described: 'v8 trend reading', fades: 'the trend fades', exit: 'trend reading', gate: 'the trend reading' },
  price4: {
    described: 'v8 price composite (trend, momentum, volume, volatility)',
    fades: 'the composite fades',
    exit: 'price composite',
    gate: 'the price composite',
  },
  momentum: { described: 'v8 momentum reading', fades: 'the momentum fades', exit: 'momentum reading', gate: 'momentum' },
};

/** The tail rules. A managed rule (limit entry, real stop, information exit) says so. */
export function describeTailRule(rule: TailRuleConfig): string {
  const words = TAIL_READING_WORDS[rule.reading];
  const top = Math.round((1 - rule.upperQ) * 100);
  const bottom = Math.round(rule.lowerQ * 100);
  const days = Math.round((rule.lookbackBars * barHours(rule.interval)) / 24);
  // A gated rule names its gate: 'with momentum above (Long) or below (Short) its 180-day median'.
  const gate =
    rule.gate !== undefined
      ? `, with ${TAIL_READING_WORDS[rule.gate.reading].gate} above (Long) or below (Short) its ${days}-day median`
      : '';
  const signal = `${words.described} of the closed ${rule.interval} bar in the coin's top ${top}% of the last ${days} days and above 0 (Long), or bottom ${bottom}% and below 0 (Short)${gate}.`;
  // Engine version 8: one entry per signal episode.
  const episode = rule.episode !== undefined ? ' Only the first signal of an episode is taken.' : '';
  if (rule.managed) {
    const limit = (rule.managed.maxHoldBars ?? rule.holdBars) * barHours(rule.interval);
    // Engine version 8: a stop that trails the best price.
    const t = rule.managed.trail;
    const stop = t !== undefined ? `real stop that trails ${t.distanceUnits}u behind the best price from ${t.activateUnits}u in favour` : 'real stop';
    // Engine version 9: a real take-profit at the stop's distance (the overlay TP levels are not traded).
    if (rule.managed.target !== undefined) {
      return `${signal}${episode} Limit entry, ${stop}, real take-profit at the stop's distance, exits when ${words.fades} or after ${limit}h.`;
    }
    return `${signal}${episode} Limit entry, ${stop}, exits when ${words.fades} or after ${limit}h. TP is not traded.`;
  }
  const hold = rule.holdBars * barHours(rule.interval);
  return `${signal}${episode} Market entry, exit after ${hold}h. TP and SL are not traded.`;
}

/** 'SuperTrend (10, 3) of the closed 4h bar turns up with the v8 trend reading above 0 (Long), or turns down with it below 0 (Short). ...' */
export function describeFlipRule(rule: FlipRuleConfig): string {
  const d = FLIP_DIRECTION;
  const signal = `${d.name} (${d.period}, ${d.multiplier}) of the closed ${rule.interval} bar turns up with the v8 trend reading above 0 (Long), or turns down with it below 0 (Short).`;
  if (rule.managed) {
    const limit = (rule.managed.maxHoldBars ?? rule.holdBars) * barHours(rule.interval);
    const leaves = rule.managed.exit === 'direction' ? `exits when ${d.name} turns back or after ${limit}h` : `exits after ${limit}h`;
    return `${signal} Limit entry, real stop, ${leaves}. TP is not traded.`;
  }
  const hold = rule.holdBars * barHours(rule.interval);
  return `${signal} Market entry, exit after ${hold}h. TP and SL are not traded.`;
}

/** The information exit of a managed tail rule, as its texts state it. */
export interface SignalExitWords {
  /** How the exit line names the reading: 'trend reading', 'price composite'. */
  reading: string;
  /** The percentile a Long leaves below: the rule's upper quantile less its exit shift, as a whole number. */
  upperPct: number;
  /** The percentile a Short leaves above: the rule's lower quantile plus its exit shift. */
  lowerPct: number;
}

/** The exit words of a tail rule. Null when the rule is not managed or has no information exit. */
export function managedExitOf(rule: TailRuleConfig): SignalExitWords | null {
  const shift = rule.managed?.exitShift;
  if (shift === undefined) {
    return null;
  }
  return {
    reading: TAIL_READING_WORDS[rule.reading].exit,
    upperPct: Math.round((rule.upperQ - shift) * 100),
    lowerPct: Math.round((rule.lowerQ + shift) * 100),
  };
}

/** The information exit of a managed flip rule, as its texts state it: the direction turning against the position. */
export interface SignalDirectionExitWords {
  /** The indicator whose direction the exit watches: 'SuperTrend'. */
  direction: string;
}

/** The exit words of a flip rule. Null when the rule is not managed or has no direction exit. */
export function directionExitOf(rule: FlipRuleConfig): SignalDirectionExitWords | null {
  return rule.managed?.exit === 'direction' ? { direction: FLIP_DIRECTION.name } : null;
}

/** True for the exit words of a direction exit. */
export function isDirectionExit(exit: SignalExitWords | SignalDirectionExitWords): exit is SignalDirectionExitWords {
  return 'direction' in exit;
}

/** One rule whose entries become signals. */
export interface SignalRule {
  /** The paper book the rule trades. A position belongs to the rule of its book. */
  book: TraderBook;
  ruleId: string;
  /** The name in the RULE line of every message and in the record line. */
  tag: string;
  /** The DESCRIPTION line of every signal message of this rule, built from the rule's own constants. */
  description: string;
  /** What the reason lines explain: the v8 composite, the trend reading alone, or the four price categories of the price composite. */
  reasonFocus: 'composite' | 'trend' | 'price4';
  /** True when the demo follower repeats this book's orders on the demo venue. */
  mirrored: boolean;
  /** True when the book has a real protective stop and limit fills (t80d, pc90d, mt90d, stfd). Its message shows the real stop. */
  managed: boolean;
  /** The information exit of a managed rule, for its exit line and the legend: a reading falling back or a direction turning. Null for a rule without one. */
  exit: SignalExitWords | SignalDirectionExitWords | null;
}

/** The rules that post, in the order their books are read. */
export const SIGNAL_RULES: readonly SignalRule[] = [
  {
    book: CONTROL_RULE.book,
    ruleId: CONTROL_RULE.ruleId,
    tag: 'CONTROL',
    description: describeControlRule(CONTROL_RULE),
    reasonFocus: 'composite',
    mirrored: CONTROL_RULE.book === DEMO_BOOK,
    managed: false,
    exit: null,
  },
  {
    book: P1A_RULE.book,
    ruleId: P1A_RULE.ruleId,
    tag: 'P1-A',
    description: describeTailRule(P1A_RULE),
    reasonFocus: 'trend',
    mirrored: P1A_RULE.book === DEMO_BOOK,
    managed: false,
    exit: null,
  },
  {
    book: T80D_RULE.book,
    ruleId: T80D_RULE.ruleId,
    tag: 'T80-DYN',
    description: describeTailRule(T80D_RULE),
    reasonFocus: 'trend',
    mirrored: T80D_RULE.book === DEMO_BOOK,
    managed: true,
    exit: managedExitOf(T80D_RULE),
  },
  {
    book: PC90D_RULE.book,
    ruleId: PC90D_RULE.ruleId,
    tag: 'PC90-DYN',
    description: describeTailRule(PC90D_RULE),
    reasonFocus: 'price4',
    mirrored: PC90D_RULE.book === DEMO_BOOK,
    managed: true,
    exit: managedExitOf(PC90D_RULE),
  },
  {
    book: MT90D_RULE.book,
    ruleId: MT90D_RULE.ruleId,
    tag: 'MT90-DYN',
    description: describeTailRule(MT90D_RULE),
    // The engine reason carries the gate (', v8 momentum 12.30 above its 180-day median 4.10'), and the
    // other lines explain the trend reading, as for P1-A and T80-DYN.
    reasonFocus: 'trend',
    mirrored: MT90D_RULE.book === DEMO_BOOK,
    managed: true,
    exit: managedExitOf(MT90D_RULE),
  },
  {
    book: STFD_RULE.book,
    ruleId: STFD_RULE.ruleId,
    tag: 'STF-DYN',
    description: describeFlipRule(STFD_RULE),
    // The engine reason states the turn and the trend ('SuperTrend turned up on perp 4h bars, v8 trend
    // 12.30 above 0'), and the other lines explain the trend reading.
    reasonFocus: 'trend',
    mirrored: STFD_RULE.book === DEMO_BOOK,
    managed: true,
    exit: directionExitOf(STFD_RULE),
  },
  // Engine version 8 (owner 2026-11-21: "Post both, tagged", and the combined book): the three T80
  // books that change t80d's exits, its entries, or both.
  {
    book: T80T_RULE.book,
    ruleId: T80T_RULE.ruleId,
    tag: 'T80-TRAIL',
    description: describeTailRule(T80T_RULE),
    reasonFocus: 'trend',
    mirrored: T80T_RULE.book === DEMO_BOOK,
    managed: true,
    exit: managedExitOf(T80T_RULE),
  },
  {
    book: T80E_RULE.book,
    ruleId: T80E_RULE.ruleId,
    tag: 'T80-EP',
    description: describeTailRule(T80E_RULE),
    reasonFocus: 'trend',
    mirrored: T80E_RULE.book === DEMO_BOOK,
    managed: true,
    exit: managedExitOf(T80E_RULE),
  },
  {
    book: T80X_RULE.book,
    ruleId: T80X_RULE.ruleId,
    tag: 'T80-X',
    description: describeTailRule(T80X_RULE),
    reasonFocus: 'trend',
    mirrored: T80X_RULE.book === DEMO_BOOK,
    managed: true,
    exit: managedExitOf(T80X_RULE),
  },
  // Engine version 9 (owner 2026-11-22): the take-profit twins of pc90d and t80e.
  {
    book: PC90P_RULE.book,
    ruleId: PC90P_RULE.ruleId,
    tag: 'PC90-TP',
    description: describeTailRule(PC90P_RULE),
    reasonFocus: 'price4',
    mirrored: PC90P_RULE.book === DEMO_BOOK,
    managed: true,
    exit: managedExitOf(PC90P_RULE),
  },
  {
    book: T80EP_RULE.book,
    ruleId: T80EP_RULE.ruleId,
    tag: 'T80-EP-TP',
    description: describeTailRule(T80EP_RULE),
    reasonFocus: 'trend',
    mirrored: T80EP_RULE.book === DEMO_BOOK,
    managed: true,
    exit: managedExitOf(T80EP_RULE),
  },
];

/**
 * The books whose NEW entries post in the channel (owner 2026-11-24: "Quiet the channel only"): CONTROL and the
 * four books the leveraged follower trades. The other rules of SIGNAL_RULES keep their paper books, records
 * and the replies of signals already posted, but post no new signal. Order follows SIGNAL_RULES.
 */
export const POSTING_BOOKS: readonly TraderBook[] = ['control', 't80x', 'pc90d', 'mt90d', 'stfd'];

/** The rules that post new signals: SIGNAL_RULES filtered to POSTING_BOOKS, in SIGNAL_RULES order. */
export const POSTING_RULES: readonly SignalRule[] = SIGNAL_RULES.filter((r) => POSTING_BOOKS.includes(r.book));

/**
 * The rule of a signal, by its book. A row of a book that no rule here trades (none is written
 * today) reads as its own rule id, explained by the composite, not mirrored.
 */
export function signalRuleOf(signal: { book: string; ruleId: string }): SignalRule {
  const known = SIGNAL_RULES.find((r) => r.book === signal.book);
  if (known) {
    return known;
  }
  return {
    book: signal.book as TraderBook,
    ruleId: signal.ruleId,
    tag: signal.ruleId,
    description: `Paper rule ${signal.ruleId}.`,
    reasonFocus: 'composite',
    mirrored: false,
    managed: false,
    exit: null,
  };
}

/** Caller label of the notifier's own audit rows. An operator cannot claim it. */
export const SIGNAL_CALLER = 'signals';

export type SignalSide = 'long' | 'short';

export const SIGNAL_LEVEL_KEYS = ['tp1', 'tp2', 'sl1', 'sl2'] as const;
export type SignalLevelKey = (typeof SIGNAL_LEVEL_KEYS)[number];

/** The four levels of one signal. Frozen when the signal is first seen and never recomputed. */
export interface SignalLevels {
  /** u: the median true range as a fraction of price over the bars measured. */
  unitPct: number;
  /** Distances from the entry as fractions of it: sl1 = sl2 / 2, tp1 = tp2 / 2, tp2 = 2 * sl2. */
  sl1Pct: number;
  sl2Pct: number;
  tp1Pct: number;
  tp2Pct: number;
  /** True when the existing rule's floor (0.5%) or cap (25%) set sl2, so the levels are not plain multiples of u. */
  flooredOrCapped: boolean;
  /** Closed bars the median was measured over. */
  bars: number;
  /** The venue's price tick the levels are rounded to. */
  tick: number;
  /** The printed prices. */
  tp1: number;
  tp2: number;
  sl1: number;
  sl2: number;
}

/**
 * How late the signal was first seen, measured from the paper entry:
 * 'normal' up to 5 minutes, 'late' up to 1 hour (posted with a first line that says so),
 * 'skipped_old' beyond that (not posted, still tracked and counted).
 */
export const SIGNAL_POSTABLE = ['normal', 'late', 'skipped_old'] as const;
export type SignalPostable = (typeof SIGNAL_POSTABLE)[number];

/** The reason lines of a signal and where they came from. */
export interface SignalReasons {
  /** Three to five short lines, without a leading dash. */
  lines: string[];
  /**
   * 'recomputed': the bar was scored again with the same pure scorer and equalled the engine's
   * stored score, so the lines carry indicator descriptions.
   * 'categories': it did not (or could not), so the lines are built from the engine's stored
   * category scores only. A reason never contradicts the stored score.
   */
  source: 'recomputed' | 'categories';
  /** Null when no recomputation was possible. */
  parityOk: boolean | null;
  /** Recomputed score minus the stored score, or null. */
  dScore: number | null;
}

/** When each level was first touched (the close time of the 1m bar), or null. */
export interface SignalTouches {
  tp1T: number | null;
  tp2T: number | null;
  sl1T: number | null;
  sl2T: number | null;
  /** Levels first touched in a 1m bar that also touched a level on the other side: the order inside that bar is not known. */
  ambiguous: SignalLevelKey[];
}

export const EMPTY_SIGNAL_TOUCHES: SignalTouches = {
  tp1T: null,
  tp2T: null,
  sl1T: null,
  sl2T: null,
  ambiguous: [],
};

/** How the entry of a managed signal filled: a limit fill, a market order after the limit rested, a market re-entry, or a plain market order. */
export type SignalEntryKind = 'limit' | 'fallback' | 'reentry' | 'market' | 'unknown';

/** What a managed book adds to a signal: its real stop and how the entry filled. */
export interface SignalManaged {
  /** The protective stop of the paper position, or null when the position has none. */
  stopPrice: number | null;
  /** Engine version 9: the take-profit of the paper position, or null/absent when its book has none. */
  targetPrice?: number | null;
  entryKind: SignalEntryKind;
}

/** How the paper trade ended. */
export interface SignalClose {
  exitT: number;
  exitPrice: number;
  exitReason: string | null;
  /** The paper position's realised result in USDT, net of fees and funding. Null when the position holds none: never a fabricated 0. */
  realisedPnl: number | null;
  /** Price move in the signal's direction as a fraction of the entry, before costs. Null when it cannot be computed: never a fabricated 0. */
  grossPct: number | null;
  /** How the exit order filled: 'limit' at the touch, 'market' for any other order, null when no exit order was found or the row is older than this field. */
  exitKind: 'limit' | 'market' | null;
}

/** The demo venue's fills of the same trade, when the follower sent them. */
export interface SignalDemo {
  entryAvg: number | null;
  exitAvg: number | null;
}

/** One row per paper position. Unique by positionId. */
export interface TraderSignalRecord {
  positionId: string;
  book: string;
  ruleId: string;
  engineVersion: number;
  symbol: string;
  side: SignalSide;
  /** Open time of the bar whose score fired the entry. */
  signalBarT: number;
  /** The paper entry: time and fill price. */
  entryT: number;
  entryPrice: number;
  /** The engine's stored v8 composite of the signal bar (for every rule), or null when the row was not found. */
  score: number | null;
  /** The engine's own reason text of the entry order, or null. */
  engineReason: string | null;
  /** When the paper trade exits by its rule. Read from the position, never recomputed. */
  timeStopAt: number | null;
  /** Null until the bars could be read. A signal is posted without levels when they stay unavailable. */
  levels: SignalLevels | null;
  /** Set for a rule whose book is managed, null for the others and for rows written before engine version 3. */
  managed: SignalManaged | null;
  reasons: SignalReasons | null;
  firstSeenAt: number;
  postable: SignalPostable;
  /** Close time of the last 1m bar the touches were judged on. */
  trackedUntil: number;
  touches: SignalTouches;
  closed: SignalClose | null;
  demo: SignalDemo;
  /** True once the close was recorded and its post was created. */
  finished: boolean;
  createdAt: number;
  updatedAt: number;
}

export const SIGNAL_POST_KINDS = ['signal', 'demo_entry', 'follower_entry', 'follower_close', 'touch', 'close', 'legend', 'test'] as const;
export type SignalPostKind = (typeof SIGNAL_POST_KINDS)[number];

/**
 * 'pending': waiting to be sent. 'sending': claimed, the call is in flight. 'sent': Telegram
 * answered ok. 'unknown': the call timed out, the message may or may not have arrived.
 * 'failed': Telegram refused it for good, or a second try also ended unknown.
 * 'dry': created in a dry run, never sent. 'skipped_old': too old when its turn came.
 */
export const SIGNAL_POST_STATUSES = ['pending', 'sending', 'sent', 'unknown', 'failed', 'dry', 'skipped_old'] as const;
export type SignalPostStatus = (typeof SIGNAL_POST_STATUSES)[number];

export const SIGNAL_POST_FINAL_STATUSES: readonly SignalPostStatus[] = ['sent', 'failed', 'dry', 'skipped_old'];

/** The outbox: one row per message. Unique by postKey, and the row is the claim to send. */
export interface TraderSignalPostRecord {
  /** '<positionId>:signal', '<positionId>:demo_entry', '<positionId>:follower_entry:<venue>', '<positionId>:follower_close:<venue>', '<positionId>:touch:<n>', '<positionId>:close', 'legend:v11', 'test:<ms>'. */
  postKey: string;
  positionId: string | null;
  kind: SignalPostKind;
  /** The text as it will be sent. Frozen at creation. */
  text: string;
  /** postKey of the message this one replies to, or null. */
  replyToKey: string | null;
  status: SignalPostStatus;
  /** Not sent before this time (a retry, or Telegram's retry_after). */
  notBefore: number;
  claimedBy: string | null;
  claimedAt: number | null;
  attempts: number;
  /** Telegram's message id once sent. */
  messageId: number | null;
  sentAt: number | null;
  /** Short and redacted. Never a token. */
  lastError: string | null;
  createdAt: number;
  updatedAt: number;
}

export const TRADER_SIGNAL_STATE_KEY = 'signals';

export const SIGNAL_MODES = ['live', 'dry_run', 'bad_credentials'] as const;
export type SignalMode = (typeof SIGNAL_MODES)[number];

/** The single state row of the notifier. */
export interface TraderSignalState {
  key: typeof TRADER_SIGNAL_STATE_KEY;
  heartbeatAt: number | null;
  instanceId: string | null;
  /** 'dry_run' without both Telegram variables, 'bad_credentials' when Telegram refuses the token. Null before the first start. */
  mode: SignalMode | null;
  /** While true nothing is sent. Set by an operator, cleared from the CLI only. */
  muted: boolean;
  mutedBy: string | null;
  mutedAt: number | null;
  /** Set once, at the first ever start. Positions entered before it are never announced. */
  sinceT: number | null;
  legendMessageId: number | null;
  lastSendOkAt: number | null;
  lastError: string | null;
}

export const DEFAULT_SIGNAL_STATE: TraderSignalState = {
  key: TRADER_SIGNAL_STATE_KEY,
  heartbeatAt: null,
  instanceId: null,
  mode: null,
  muted: false,
  mutedBy: null,
  mutedAt: null,
  sinceT: null,
  legendMessageId: null,
  lastSendOkAt: null,
  lastError: null,
};

/** Limits and cadences of the notifier. */
export interface SignalConfig {
  /** How often the paper positions are read. */
  pollEveryMs: number;
  /** How far back positions are read. */
  lookbackMs: number;
  /** First seen later than this after the entry: posted as late. */
  lateAfterMs: number;
  /** First seen (or, for any post, due) later than this: not posted. */
  skipAfterMs: number;
  /** Closed bars the levels' median true range needs (the existing rule's window plus one). */
  levelBars: number;
  /** The levels' bars are tried for this long before the signal goes out without levels. */
  levelsRetryForMs: number;
  /** The demo venue's entry fill is looked for this long after the signal. */
  demoFillWaitMs: number;
  /** The leveraged follower's entry is looked for this long after the signal was first seen. */
  followerEntryWaitMs: number;
  /** The follower's result is waited for this long after its flat time before its close reply says "n/a". */
  followerResultWaitMs: number;
  /** The signal's own close post waits at most this long after the paper exit for the follower's close reply. */
  followerCloseHoldMs: number;
  /** How often the 1m bars of an open signal are read. */
  trackEveryMs: number;
  /** Least time between two sends to the channel. */
  sendGapMs: number;
  /** A send of unknown outcome is tried once more after this long. */
  unknownRetryMs: number;
  /** A claim older than this belongs to a process that died. */
  claimStaleMs: number;
  heartbeatEveryMs: number;
  /** Telegram's limit for one message. */
  maxMessageChars: number;
}

export const SIGNAL_CONFIG_DEFAULTS: SignalConfig = {
  pollEveryMs: 10_000,
  lookbackMs: 48 * 3_600_000,
  lateAfterMs: 5 * 60_000,
  skipAfterMs: 60 * 60_000,
  levelBars: 1001,
  levelsRetryForMs: 3 * 60_000,
  demoFillWaitMs: 5 * 60_000,
  followerEntryWaitMs: 600_000,
  followerResultWaitMs: 720_000,
  followerCloseHoldMs: 1_800_000,
  trackEveryMs: 60_000,
  sendGapMs: 1_100,
  unknownRetryMs: 30_000,
  claimStaleMs: 60_000,
  heartbeatEveryMs: 30_000,
  maxMessageChars: 4096,
};
