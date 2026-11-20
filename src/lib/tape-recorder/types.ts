/**
 * Shared types for the tape recorder (scripts/ops/tape-recorder.ts): a
 * forward-only recorder of top-of-book and depth on Lighter and the matching
 * Binance USDT-M perps, plus Lighter trade prints, written as hourly gzip
 * JSON Lines. DATA INFRASTRUCTURE, NOT EXECUTION: nothing here trades.
 */
import type { SocketHandlers } from '@/lib/market-recorder/recorder';

export type { SocketHandlers };

/** One market in the markets file. `binanceSymbol` is null when Binance has no matching perp. */
export interface TapeMarket {
  coin: string;
  lighterMarketId: number;
  binanceSymbol: string | null;
}

export type Venue = 'lighter' | 'binance';

/** Round-trip cost sizes in USD, in the order of the `rt*` row fields. */
export const RT_SIZES_USD = [100, 1_000, 5_000, 20_000] as const;

/** A price level: [price, base size]. */
export type Level = [number, number];

/** The book summary a quote row is built from. All fields null when a side is empty. */
export interface BookSummary {
  bid: number | null;
  ask: number | null;
  bidSz: number | null;
  askSz: number | null;
  rt100: number | null;
  rt1000: number | null;
  rt5000: number | null;
  rt20000: number | null;
}

/** What a feed reports for one coin at sample time. */
export interface QuoteState extends BookSummary {
  /** False when the book is not synced: every price field is then null. */
  ok: boolean;
  /**
   * Latest exchange timestamp applied, ms. Lighter: the frame `timestamp`.
   * Binance: the depth frame event time `E`. Null before the first frame.
   */
  exch: number | null;
  /** Local receive time of the latest frame applied, ms. Null before the first frame. */
  recv: number | null;
}

/**
 * A 1 s, burst or 100ms row. `t` is the sample boundary, never the time the row was
 * produced; `st` is the real sampling time (ms), so `st - t` is the lateness.
 *
 * READ RULE: use rows with `ok: true` only. A row is `ok: false` when the
 * book was not synced, when the market is unknown to the venue feed, or when
 * the row was sampled more than `LATE_ROW_MS` after its tick (`reason: 'late'`),
 * because its state could then include frames from after `t`. Every price
 * field of an `ok: false` row is null; `exch` and `recv` keep the last known
 * values so the age of the book can still be read.
 */
export interface QuoteRow extends QuoteState {
  t: number;
  st: number;
  coin: string;
  reason?: 'late';
}

/** A row sampled later than this after its tick is marked `ok: false`, `reason: 'late'`. */
export const LATE_ROW_MS = 50;

/** A burst row also carries the 5-minute boundary `g` it belongs to. */
export interface BurstRow extends QuoteRow {
  g: number;
}

/**
 * A Lighter print. `t` is the exchange timestamp, `buy` is true when the taker bought.
 *
 * `askAcct` is `ask_account_id`, the account of the sell order, and `bidAcct`
 * is `bid_account_id`, the account of the buy order. One of the two is the
 * taker: when `buy` is true the taker is `bidAcct` and the maker is `askAcct`,
 * when `buy` is false the taker is `askAcct` and the maker is `bidAcct`.
 *
 * `tfee` and `mfee` are the raw `taker_fee` and `maker_fee` as sent, in the
 * venue's units, not converted. The venue omits a fee field on many prints (in
 * the recorded fixture 55 of 114 prints have no `taker_fee` and 12 have no
 * `maker_fee`), most likely when that fee is zero. This is an observation, not
 * confirmed in the venue's documentation, so a missing `tfee` or `mfee` means
 * "not sent", not a proven zero. Every one of the four keys is present only
 * when the venue sent a valid value.
 */
export interface TradeRow {
  t: number;
  recv: number;
  coin: string;
  px: number;
  sz: number;
  usd: number;
  buy: boolean;
  type: string;
  tfee?: number;
  mfee?: number;
  askAcct?: number;
  bidAcct?: number;
}

/**
 * The streams, one hourly file each. `lighter-100ms` and `binance-100ms` carry
 * a plain `QuoteRow` (no `g`) every 100 ms, all day, for the coins in
 * TAPE_FAST_COINS only.
 */
export type StreamName =
  | 'lighter-1s'
  | 'binance-1s'
  | 'lighter-burst'
  | 'binance-burst'
  | 'lighter-100ms'
  | 'binance-100ms'
  | 'lighter-trades';

export const STREAM_NAMES: readonly StreamName[] = [
  'lighter-1s',
  'binance-1s',
  'lighter-burst',
  'binance-burst',
  'lighter-100ms',
  'binance-100ms',
  'lighter-trades',
];

/** Streams whose rows the file sink may drop past its soft buffer limit (burst and 100ms rows, never 1 s rows or prints). */
export function isDroppableStream(stream: StreamName): boolean {
  return stream.endsWith('burst') || stream.endsWith('100ms');
}

export type GapReason =
  | 'disconnect'
  | 'connect-failed'
  | 'stale'
  | 'resubscribe'
  | 'nonce-break'
  | 'crossed-book'
  | 'sampler-skip'
  | 'backpressure'
  | 'process-start'
  | 'write-error'
  | 'disk-floor'
  | 'stuck'
  | 'crashed-file'
  | 'late-row';

/**
 * A gap line in gaps.jsonl. `coin` is null for a connection-wide gap.
 *
 * `stream` and `file` (path relative to the tape folder) are present on the gap
 * lines that describe unpublished data of one hour file (`file` is never
 * written as null or undefined: the key is absent when there is no file): `write-error`
 * (rows from the first row of the file to the close are in a `.failed-<ms>`
 * file, not published), `crashed-file` (a `.tmp` left by a crash was renamed
 * `.crashed-<ms>`) and `late-row` (rows refused for an hour file that had
 * already closed). A `backpressure` gap carries `stream` only (no `file`): it
 * names the one stream whose rows were dropped, so a reader discards that
 * stream's span and keeps the venue's other streams. Files ending in `.failed-<ms>` or `.crashed-<ms>` are NOT
 * part of the published data (they do not match `*.jsonl.gz`); they are
 * truncated gzip streams that may be salvaged by hand (for example
 * `gzip -dc file 2>/dev/null`, which prints everything up to the break).
 */
export interface GapRow {
  t: number;
  venue: Venue | 'tape';
  coin: string | null;
  reason: GapReason;
  from: number;
  to: number;
  stream?: StreamName;
  file?: string;
}

/** The slice of a gap a component reports. The recorder stamps `t`. */
export type GapReport = Omit<GapRow, 't'>;

export interface Heartbeat {
  t: number;
  markets: number;
  lighterConnected: boolean;
  binanceConnected: boolean;
  rowsLastMinute: number;
  lastGap: GapRow | null;
  droppedRows: number;
  /** True while rows are not being written because free space is below the floor. */
  diskFloor: boolean;
  /** Free space on the tape volume at the last check, GB. Null before the first check. */
  freeGb: number | null;
  /** True on the last write of a clean shutdown. */
  stopped: boolean;
}

/** A socket the tape feeds can write to. */
export interface TapeSocket {
  send(data: string): void;
  /** Detaches every handler, then closes. No handler fires afterwards. */
  close(): void;
}

export type TapeSocketFactory = (url: string, handlers: SocketHandlers) => TapeSocket;

export type LogFn = (event: string, fields: Record<string, unknown>) => void;
