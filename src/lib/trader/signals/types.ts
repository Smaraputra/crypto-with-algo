/**
 * The signal notifier: each position the paper trader's control rule opens becomes one signal
 * message on a private Telegram channel, with four price levels and a few reasons, and is then
 * followed until the paper trade closes.
 *
 * What it is NOT. The four levels are an OVERLAY that is printed and tracked. The paper trade has no
 * stop and no target of its own and exits at its time stop, and the demo follower repeats exactly
 * that. Nothing here changes the engine, its rule or its record. No rule is validated: the tracking
 * is a descriptive forward record, it tests nothing and adds no trial to the research ledger.
 *
 * Owner decisions of 2026-11-16: a private channel, the control rule as the source, SL1 a tight stop
 * and SL2 the hard stop, every signal tracked, the levels sized from the existing rule (SL2 two
 * median true ranges, TP2 four, tier 1 half of each).
 */

/** The paper book whose entries become signals. */
export const SIGNAL_BOOK = 'control' as const;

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

/** How the paper trade ended. */
export interface SignalClose {
  exitT: number;
  exitPrice: number;
  exitReason: string | null;
  /** The paper position's realised result in USDT, net of fees and funding. */
  realisedPnl: number;
  /** Price move in the signal's direction as a fraction of the entry, before costs. */
  grossPct: number;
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
  /** The engine's stored score of the signal bar, or null when the row was not found. */
  score: number | null;
  /** The engine's own reason text of the entry order, or null. */
  engineReason: string | null;
  /** When the paper trade exits by its rule. Read from the position, never recomputed. */
  timeStopAt: number | null;
  /** Null until the bars could be read. A signal is posted without levels when they stay unavailable. */
  levels: SignalLevels | null;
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

export const SIGNAL_POST_KINDS = ['signal', 'demo_entry', 'touch', 'close', 'legend', 'test'] as const;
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
  /** '<positionId>:signal', '<positionId>:demo_entry', '<positionId>:touch:<n>', '<positionId>:close', 'legend:v1', 'test:<ms>'. */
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
  trackEveryMs: 60_000,
  sendGapMs: 1_100,
  unknownRetryMs: 30_000,
  claimStaleMs: 60_000,
  heartbeatEveryMs: 30_000,
  maxMessageChars: 4096,
};

/** The one status line every signal message ends with. */
export const SIGNAL_STATUS_LINE =
  'Status: unvalidated paper rule. v8 measured: no edge. TP and SL exits on it raised the win rate, not the result.';
