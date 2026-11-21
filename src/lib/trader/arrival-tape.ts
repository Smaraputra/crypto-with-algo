/** One top-of-book quote as the feed received it. */
export interface Receipt {
  bid: number;
  ask: number;
  /** Local time the frame was handled, in ms. */
  recv: number;
  /** The venue's own event time of the frame in ms, or null when the frame carried none. */
  exch: number | null;
}

/**
 * The quote an order met at its arrival. t is the time the quote was true on the local clock: the
 * venue's event time moved by the feed's usual lag, never the time the frame happened to be handled
 * (a frame can reach the process seconds after the venue made it). handledLateMs says how late this one came.
 */
export interface ArrivalQuote {
  bid: number;
  ask: number;
  t: number;
  handledLateMs: number;
}

export interface ReceiptTapeConfig {
  /** Receipts older than this many ms before the newest receipt of any symbol are dropped. */
  keepMs: number;
  /** At most this many receipts are kept per symbol (the oldest are dropped first). */
  maxPerSymbol: number;
  /**
   * When no receipt of a symbol can answer an arrival yet and the newest receipt handled by then was
   * handled at least this many ms after the venue made it (beyond the usual lag), the answer is
   * 'behind': the feed of that symbol is late, so the book the tick holds may be older than the
   * arrival. It is a label for the log only: the engine treats it as 'none_yet'.
   */
  behindMs: number;
}

export const RECEIPT_TAPE_DEFAULTS: ReceiptTapeConfig = Object.freeze({
  keepMs: 30_000,
  maxPerSymbol: 2_000,
  behindMs: 500,
});

/** The usual lag is read from the minimum lag of each bucket of this many ms of receipt time. */
export const LAG_BUCKET_MS = 60_000;
/** The newest this many buckets (this many minutes, counting the current one) count for the usual lag. */
export const LAG_BUCKETS_KEPT = 15;

/**
 * Why arrivalQuote gave no quote: no frame of the coin from the arrival time on has been handled
 * yet, the receipts that could have held it were dropped, or no receipt has ever carried a venue
 * time, so none can be placed in time. 'behind' is a 'none_yet' with a reason: the newest frame of
 * the coin handled so far was handled well after the venue made it (behindMs), so the book the tick
 * holds may be older than the arrival. The engine does nothing different for it (the tick rule
 * decides, as in version 6) and writes the reason into its arrival_from_tick line.
 */
export const ARRIVAL_MISSES = ['none_yet', 'history_lost', 'no_exchange_time', 'behind'] as const;
export type ArrivalMiss = (typeof ARRIVAL_MISSES)[number];

export type ArrivalAnswer = { ok: true; quote: ArrivalQuote } | { ok: false; why: ArrivalMiss };

/**
 * The feed's receipts of the last seconds, per symbol.
 *
 * A frame is handled some time after the venue made it: usually about 120 ms, at times seconds
 * (measured on the tape recorder's Binance feed: a median of 125 ms, and up to 18 s on 2026-11-20
 * between 02:00 and 04:00 UTC, when 18% and 9% of an hour's frames came more than 1 s late while
 * the Lighter feed of the same process was on time, so the delay was before the process and not
 * its load). So a receipt is placed in time by the VENUE's event time, moved by the usual lag
 * (recv - exch), which is the clock offset plus the fastest the feed gets.
 *
 * The usual lag is the SECOND SMALLEST of the per-minute minimum lags of the newest 15 minutes (the
 * smallest when only one or two minutes have a receipt, see usualLagMs). One receipt with an outlying
 * venue time, or a short step of a clock, lowers the minimum of one minute only, and the second
 * smallest passes over it. A minute in which every frame came late raises one minute's minimum only,
 * and the second smallest of three or more passes over that too. The window is fifteen minutes so that a lag that really changes
 * (a clock that was set) is followed within that time.
 */
export class ReceiptTape {
  private readonly config: ReceiptTapeConfig;
  private readonly tape = new Map<string, Receipt[]>();
  private readonly lostBefore = new Map<string, number>();
  /** The smallest recv - exch of the receipts of each minute of receipt time (floor(recv / LAG_BUCKET_MS)), newest LAG_BUCKETS_KEPT minutes. */
  private readonly lagBuckets = new Map<number, number>();

  constructor(config?: Partial<ReceiptTapeConfig>) {
    if (config?.keepMs !== undefined) {
      if (typeof config.keepMs !== 'number' || !Number.isFinite(config.keepMs) || config.keepMs <= 0) {
        throw new RangeError('keepMs must be a finite number > 0');
      }
    }
    if (config?.maxPerSymbol !== undefined) {
      if (typeof config.maxPerSymbol !== 'number' || !Number.isInteger(config.maxPerSymbol) || config.maxPerSymbol < 1) {
        throw new RangeError('maxPerSymbol must be a whole number >= 1');
      }
    }

    if (config?.behindMs !== undefined) {
      if (typeof config.behindMs !== 'number' || !Number.isFinite(config.behindMs) || config.behindMs <= 0) {
        throw new RangeError('behindMs must be a finite number > 0');
      }
    }

    this.config = {
      keepMs: config?.keepMs ?? RECEIPT_TAPE_DEFAULTS.keepMs,
      maxPerSymbol: config?.maxPerSymbol ?? RECEIPT_TAPE_DEFAULTS.maxPerSymbol,
      behindMs: config?.behindMs ?? RECEIPT_TAPE_DEFAULTS.behindMs,
    };
  }

  /**
   * The usual lag (recv - exch), or null before the first receipt with a venue time. It is read from
   * the per-minute minimum lags of the newest minutes: the SMALLEST minimum with one or two minutes,
   * the SECOND SMALLEST with three or more. With two minutes the second smallest would be the larger
   * one, and the newest minute may hold only a few late frames (review finding T4: in the second
   * minute of a process the usual lag jumped to 3,020 ms after a first minute at 120 ms), so two
   * minutes use the smaller. From three minutes on, the second smallest passes over one minute with an
   * outlying venue time.
   * Limits that remain: an outlying venue time in the first two minutes of a process sets the usual
   * lag until a third minute exists, two outlier minutes within the 15 minute window still move it,
   * and a step of the local clock is followed only after about 14 minutes (when the old minutes leave
   * the window).
   */
  usualLagMs(): number | null {
    if (this.lagBuckets.size === 0) return null;
    const minima = [...this.lagBuckets.values()].sort((a, b) => a - b);
    return minima.length >= 3 ? minima[1] : minima[0];
  }

  private noteLag(recv: number, lag: number): void {
    const bucket = Math.floor(recv / LAG_BUCKET_MS);
    const current = this.lagBuckets.get(bucket);
    if (current === undefined || lag < current) {
      this.lagBuckets.set(bucket, lag);
    }
    let newest = -Infinity;
    for (const key of this.lagBuckets.keys()) {
      if (key > newest) newest = key;
    }
    for (const key of [...this.lagBuckets.keys()]) {
      if (key < newest - (LAG_BUCKETS_KEPT - 1)) this.lagBuckets.delete(key);
    }
  }

  /** Adds one receipt. Returns false, and keeps nothing, when the receipt is refused. */
  record(symbol: string, receipt: Receipt): boolean {
    if (typeof symbol !== 'string' || symbol.length === 0) {
      return false;
    }
    if (!receipt || typeof receipt !== 'object') {
      return false;
    }
    if (
      typeof receipt.bid !== 'number' ||
      !Number.isFinite(receipt.bid) ||
      typeof receipt.ask !== 'number' ||
      !Number.isFinite(receipt.ask) ||
      typeof receipt.recv !== 'number' ||
      !Number.isFinite(receipt.recv)
    ) {
      return false;
    }
    if (receipt.bid <= 0 || receipt.ask <= receipt.bid) {
      return false;
    }
    if (receipt.exch !== null && (typeof receipt.exch !== 'number' || !Number.isFinite(receipt.exch))) {
      return false;
    }

    let list = this.tape.get(symbol);
    if (list && list.length > 0) {
      const last = list[list.length - 1];
      if (receipt.recv < last.recv) {
        return false;
      }
      // Frames handled in one millisecond (a backlog delivered at once) share a receipt time. The
      // later venue time is the newer frame.
      if (receipt.recv === last.recv && !(receipt.exch !== null && last.exch !== null && receipt.exch > last.exch)) {
        return false;
      }
    } else {
      const lost = this.lostBefore.get(symbol);
      if (lost !== undefined && receipt.recv <= lost) {
        return false;
      }
    }

    if (!list) {
      list = [];
      this.tape.set(symbol, list);
    }

    list.push({
      bid: receipt.bid,
      ask: receipt.ask,
      recv: receipt.recv,
      exch: receipt.exch,
    });
    if (receipt.exch !== null) {
      this.noteLag(receipt.recv, receipt.recv - receipt.exch);
    }

    let newest = -Infinity;
    for (const receipts of this.tape.values()) {
      if (receipts.length > 0) {
        const lastRecv = receipts[receipts.length - 1].recv;
        if (lastRecv > newest) {
          newest = lastRecv;
        }
      }
    }

    const cutoff = newest - this.config.keepMs;

    for (const [sym, receipts] of this.tape.entries()) {
      let dropCount = 0;
      while (dropCount < receipts.length && receipts[dropCount].recv < cutoff) {
        dropCount++;
      }
      if (dropCount > 0) {
        const highestDropped = receipts[dropCount - 1].recv;
        const currentLost = this.lostBefore.get(sym) ?? -Infinity;
        this.lostBefore.set(sym, Math.max(currentLost, highestDropped));
        receipts.splice(0, dropCount);
      }
    }

    if (list.length > this.config.maxPerSymbol) {
      const excess = list.length - this.config.maxPerSymbol;
      const highestDropped = list[excess - 1].recv;
      const currentLost = this.lostBefore.get(symbol) ?? -Infinity;
      this.lostBefore.set(symbol, Math.max(currentLost, highestDropped));
      list.splice(0, excess);
    }

    return true;
  }

  /**
   * The quote an order of this symbol met when it reached the venue at liveAt (a time of the local
   * clock): the first receipt whose venue time, moved by the usual lag, is at or after liveAt. It
   * must have been handled by upTo. A frame handled after liveAt that the venue made BEFORE it is
   * the book from before the arrival and is passed over, however late it was handled.
   *
   * When no receipt qualifies yet, the newest receipt of the symbol handled by upTo says why: if it
   * was handled at least behindMs after the venue made it (beyond the usual lag) the answer is
   * 'behind', else 'none_yet' (a quiet book, or a frame not handled yet).
   */
  arrivalQuote(symbol: string, liveAt: number, upTo: number): ArrivalAnswer {
    if (
      typeof liveAt !== 'number' ||
      !Number.isFinite(liveAt) ||
      typeof upTo !== 'number' ||
      !Number.isFinite(upTo) ||
      upTo < liveAt
    ) {
      return { ok: false, why: 'none_yet' };
    }

    // A dropped receipt was handled at or before the mark, so the venue made it before that too.
    const lost = this.lostBefore.get(symbol) ?? -Infinity;
    if (liveAt <= lost) {
      return { ok: false, why: 'history_lost' };
    }

    const base = this.usualLagMs();
    if (base === null) {
      return { ok: false, why: 'no_exchange_time' };
    }

    const list = this.tape.get(symbol);
    if (!list || list.length === 0) {
      return { ok: false, why: 'none_yet' };
    }

    // A frame cannot have been made after it was received: a receipt faster than the usual lag is
    // placed at its own receipt time, so a placed time is never later than the time it was handled.
    const placed = (r: Receipt): number => Math.min((r.exch as number) + base, r.recv);
    const target = list.find((r) => r.exch !== null && placed(r) >= liveAt);
    if (!target || target.exch === null || target.recv > upTo) {
      for (let i = list.length - 1; i >= 0; i--) {
        const seen = list[i];
        if (seen.recv <= upTo && seen.exch !== null) {
          if (seen.recv - seen.exch - base >= this.config.behindMs) {
            return { ok: false, why: 'behind' };
          }
          break;
        }
      }
      return { ok: false, why: 'none_yet' };
    }

    return {
      ok: true,
      quote: {
        bid: target.bid,
        ask: target.ask,
        t: placed(target),
        handledLateMs: target.recv - placed(target),
      },
    };
  }

  /** Receipts kept for one symbol, or for all symbols when none is named. */
  size(symbol?: string): number {
    if (symbol !== undefined) {
      return this.tape.get(symbol)?.length ?? 0;
    }
    let total = 0;
    for (const receipts of this.tape.values()) {
      total += receipts.length;
    }
    return total;
  }
}
