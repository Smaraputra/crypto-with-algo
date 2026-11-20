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
}

export const RECEIPT_TAPE_DEFAULTS: ReceiptTapeConfig = Object.freeze({
  keepMs: 30_000,
  maxPerSymbol: 2_000,
});

/**
 * Why arrivalQuote gave no quote: no frame of the coin from the arrival time on has been handled
 * yet, the receipts that could have held it were dropped, or no receipt has ever carried a venue
 * time, so none can be placed in time.
 */
export const ARRIVAL_MISSES = ['none_yet', 'history_lost', 'no_exchange_time'] as const;
export type ArrivalMiss = (typeof ARRIVAL_MISSES)[number];

export type ArrivalAnswer = { ok: true; quote: ArrivalQuote } | { ok: false; why: ArrivalMiss };

/**
 * The feed's receipts of the last seconds, per symbol.
 *
 * A frame is handled some time after the venue made it: usually about 120 ms, at times seconds
 * (measured on the tape recorder's Binance feed: a median of 125 ms, and up to 18 s on 2026-11-20
 * between 02:00 and 04:00 UTC, when 18% and 9% of an hour's frames came more than 1 s late while
 * the Lighter feed of the same process was on time, so the delay was before the process and not
 * its load). So a receipt is placed in time by the VENUE's event time, moved by
 * the smallest lag (recv - exch) this tape has ever seen, which is the clock offset plus the fastest
 * the feed gets. That smallest lag is kept for the life of the tape: a window of only late frames
 * must not pass for the usual lag.
 */
export class ReceiptTape {
  private readonly config: ReceiptTapeConfig;
  private readonly tape = new Map<string, Receipt[]>();
  private readonly lostBefore = new Map<string, number>();
  /** The smallest recv - exch of any receipt recorded, or null before the first one with a venue time. */
  private baseLag: number | null = null;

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

    this.config = {
      keepMs: config?.keepMs ?? RECEIPT_TAPE_DEFAULTS.keepMs,
      maxPerSymbol: config?.maxPerSymbol ?? RECEIPT_TAPE_DEFAULTS.maxPerSymbol,
    };
  }

  /** The smallest lag (recv - exch) of any receipt recorded so far, or null. */
  usualLagMs(): number | null {
    return this.baseLag;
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
      if (receipt.recv <= list[list.length - 1].recv) {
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
      const lag = receipt.recv - receipt.exch;
      if (this.baseLag === null || lag < this.baseLag) {
        this.baseLag = lag;
      }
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

    const base = this.baseLag;
    if (base === null) {
      return { ok: false, why: 'no_exchange_time' };
    }

    const list = this.tape.get(symbol);
    if (!list || list.length === 0) {
      return { ok: false, why: 'none_yet' };
    }

    const target = list.find((r) => r.exch !== null && r.exch + base >= liveAt);
    if (!target || target.exch === null || target.recv > upTo) {
      return { ok: false, why: 'none_yet' };
    }

    return {
      ok: true,
      quote: {
        bid: target.bid,
        ask: target.ask,
        t: target.exch + base,
        handledLateMs: target.recv - target.exch - base,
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
