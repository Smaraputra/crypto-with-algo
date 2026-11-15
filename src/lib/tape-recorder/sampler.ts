import { LATE_ROW_MS, type BurstRow, type GapReport, type QuoteRow, type QuoteState, type StreamName, type Venue } from './types';

/**
 * Wall-clock sampler. It owns no timer: the caller calls `advance(now)` as
 * often as it likes (the recorder does it every 100 ms) and the sampler emits
 * a row for every grid tick up to `now`, in order.
 *
 *   1 s rows     every whole second, one row per coin per venue
 *   burst rows   every 100 ms from 1 s before to 3 s after every 5-minute UTC
 *                boundary (both ends included), the boundary `g` in the row
 *   100ms rows   every 100 ms, all day, only for the coins in `fast` (one list
 *                per venue), the same row as a 1 s row and no `g`. The stream
 *                is self-contained: a tick that is also a whole second or
 *                inside a burst window gets its 1 s or burst row as well.
 *                Within a tick the order is 1 s rows, burst rows, 100ms rows.
 *
 * LATENESS. A row's `t` is always the grid tick, never the time it was
 * produced, and `st` is the real sampling time. A late call emits the missed
 * ticks, so a stalled process never skips a second silently, but a row
 * sampled more than `LATE_ROW_MS` after its tick could carry state from after
 * `t`, so it is written `ok: false`, `reason: 'late'`, prices null (read rule
 * in types.ts: use rows with ok true). If the sampler is more than
 * `maxCatchUpMs` behind, the oldest ticks are dropped and the span is
 * reported through `onGap`.
 *
 * WAKE-UPS. Between rows there is nothing to do, so `nextDue` names the next
 * tick that emits (a whole second or a burst tick) and the caller sleeps until
 * then: 1 wake-up a second outside the burst windows instead of 10. When a
 * `fast` list is non-empty every tick emits, so `nextDue` is `nextTick` and the
 * process wakes every 100 ms.
 */

export const TICK_MS = 100;
export const SECOND_MS = 1_000;
export const BOUNDARY_MS = 5 * 60 * SECOND_MS;
export const BURST_BEFORE_MS = 1_000;
export const BURST_AFTER_MS = 3_000;

export interface SamplerSource {
  quote(venue: Venue, coin: string): QuoteState | null;
}

export interface SamplerConfig {
  maxCatchUpMs: number;
}

export const DEFAULT_SAMPLER_CONFIG: SamplerConfig = { maxCatchUpMs: 5_000 };

export interface SamplerDeps {
  coins: Record<Venue, readonly string[]>;
  source: SamplerSource;
  emit(stream: StreamName, row: QuoteRow | BurstRow): void;
  onGap(gap: GapReport): void;
  config?: Partial<SamplerConfig>;
  /** Coins that also get a row every 100 ms, per venue. Absent or empty: no 100ms rows. */
  fast?: Record<Venue, readonly string[]>;
}

type StreamPair = Record<Venue, StreamName>;

const ONE_SECOND_STREAMS: StreamPair = { lighter: 'lighter-1s', binance: 'binance-1s' };
const BURST_STREAMS: StreamPair = { lighter: 'lighter-burst', binance: 'binance-burst' };
const FAST_STREAMS: StreamPair = { lighter: 'lighter-100ms', binance: 'binance-100ms' };
const NO_COINS: Record<Venue, readonly string[]> = { lighter: [], binance: [] };

/** The 5-minute boundary whose burst window contains `t`, or null. */
export function burstBoundary(t: number): number | null {
  const g = Math.round(t / BOUNDARY_MS) * BOUNDARY_MS;
  const offset = t - g;
  return offset >= -BURST_BEFORE_MS && offset <= BURST_AFTER_MS ? g : null;
}

export class Sampler {
  private readonly cfg: SamplerConfig;
  /** The next tick to emit. Null until `start`. */
  private cursor: number | null = null;
  private readonly fast: Record<Venue, readonly string[]>;

  constructor(private readonly deps: SamplerDeps) {
    this.cfg = { ...DEFAULT_SAMPLER_CONFIG, ...deps.config };
    this.fast = deps.fast ?? NO_COINS;
  }

  /** The first tick strictly after `now` becomes the first emitted row. */
  start(now: number): void {
    this.cursor = (Math.floor(now / TICK_MS) + 1) * TICK_MS;
  }

  /** The next tick not yet emitted, for scheduling. */
  get nextTick(): number {
    if (this.cursor === null) throw new Error('Sampler.start was not called');
    return this.cursor;
  }

  /** The next tick that emits at least one row. Never more than 1 s away. */
  get nextDue(): number {
    let t = this.nextTick;
    if (this.fast.lighter.length > 0 || this.fast.binance.length > 0) return t;
    for (let i = 0; i < SECOND_MS / TICK_MS; i++, t += TICK_MS) {
      if (t % SECOND_MS === 0 || burstBoundary(t) !== null) return t;
    }
    return t;
  }

  /** Emits every tick with `t <= now` that has not been emitted. Returns the number of rows emitted. */
  advance(now: number): number {
    if (this.cursor === null) throw new Error('Sampler.start was not called');
    const last = Math.floor(now / TICK_MS) * TICK_MS;
    if (last < this.cursor) return 0;

    const earliest = last - Math.floor(this.cfg.maxCatchUpMs / TICK_MS) * TICK_MS;
    if (this.cursor < earliest) {
      this.deps.onGap({ venue: 'tape', coin: null, reason: 'sampler-skip', from: this.cursor, to: earliest - TICK_MS });
      this.cursor = earliest;
    }

    let rows = 0;
    for (let t = this.cursor; t <= last; t += TICK_MS) {
      if (t % SECOND_MS === 0) rows += this.sample(t, null, now, ONE_SECOND_STREAMS, this.deps.coins);
      const g = burstBoundary(t);
      if (g !== null) rows += this.sample(t, g, now, BURST_STREAMS, this.deps.coins);
      rows += this.sample(t, null, now, FAST_STREAMS, this.fast);
    }
    this.cursor = last + TICK_MS;
    return rows;
  }

  /** Emits one row per listed coin per venue into `streams`, with `g` when it is a burst row. */
  private sample(t: number, g: number | null, st: number, streams: StreamPair, coins: Record<Venue, readonly string[]>): number {
    const late = st - t > LATE_ROW_MS;
    let rows = 0;
    for (const venue of ['lighter', 'binance'] as const) {
      const stream = streams[venue];
      for (const coin of coins[venue]) {
        const q = late ? NOT_QUOTED : (this.deps.source.quote(venue, coin) ?? NOT_QUOTED);
        const known = late ? this.deps.source.quote(venue, coin) : q;
        const row: QuoteRow = {
          t,
          st,
          coin,
          exch: known?.exch ?? null,
          recv: known?.recv ?? null,
          bid: q.bid,
          ask: q.ask,
          bidSz: q.bidSz,
          askSz: q.askSz,
          rt100: q.rt100,
          rt1000: q.rt1000,
          rt5000: q.rt5000,
          rt20000: q.rt20000,
          ok: q.ok,
        };
        if (late) row.reason = 'late';
        this.deps.emit(stream, g === null ? row : { ...row, g });
        rows++;
      }
    }
    return rows;
  }
}

const NOT_QUOTED: QuoteState = {
  ok: false,
  exch: null,
  recv: null,
  bid: null,
  ask: null,
  bidSz: null,
  askSz: null,
  rt100: null,
  rt1000: null,
  rt5000: null,
  rt20000: null,
};
