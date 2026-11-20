/** One top-of-book quote as the feed received it. */
export interface Receipt {
  bid: number;
  ask: number;
  /** Local time the frame was handled, in ms. */
  recv: number;
  /** The venue's own event time of the frame in ms, or null when the frame carried none. */
  exch: number | null;
}

/** The quote an order met at its arrival. t is the receipt's recv. */
export interface ArrivalQuote {
  bid: number;
  ask: number;
  t: number;
}

export interface ReceiptTapeConfig {
  /** Receipts older than this many ms before the newest receipt of any symbol are dropped. */
  keepMs: number;
  /** A receipt whose lag (recv - exch) exceeds the smallest lag on the tape by more than this is not trusted. */
  maxLagAboveMinMs: number;
  /** At most this many receipts are kept per symbol (the oldest are dropped first). */
  maxPerSymbol: number;
}

export const RECEIPT_TAPE_DEFAULTS: ReceiptTapeConfig = Object.freeze({
  keepMs: 30_000,
  maxLagAboveMinMs: 100,
  maxPerSymbol: 2_000,
});

/** Why arrivalQuote gave no quote. */
export const ARRIVAL_MISSES = ['none_yet', 'history_lost', 'lag'] as const;
export type ArrivalMiss = (typeof ARRIVAL_MISSES)[number];

export type ArrivalAnswer = { ok: true; quote: ArrivalQuote } | { ok: false; why: ArrivalMiss };

export class ReceiptTape {
  private readonly config: ReceiptTapeConfig;
  private readonly tape = new Map<string, Receipt[]>();
  private readonly lostBefore = new Map<string, number>();

  constructor(config?: Partial<ReceiptTapeConfig>) {
    if (config?.keepMs !== undefined) {
      if (typeof config.keepMs !== 'number' || !Number.isFinite(config.keepMs) || config.keepMs <= 0) {
        throw new RangeError('keepMs must be a finite number > 0');
      }
    }
    if (config?.maxLagAboveMinMs !== undefined) {
      if (typeof config.maxLagAboveMinMs !== 'number' || !Number.isFinite(config.maxLagAboveMinMs) || config.maxLagAboveMinMs <= 0) {
        throw new RangeError('maxLagAboveMinMs must be a finite number > 0');
      }
    }
    if (config?.maxPerSymbol !== undefined) {
      if (typeof config.maxPerSymbol !== 'number' || !Number.isInteger(config.maxPerSymbol) || config.maxPerSymbol < 1) {
        throw new RangeError('maxPerSymbol must be a whole number >= 1');
      }
    }

    this.config = {
      ...RECEIPT_TAPE_DEFAULTS,
      ...config,
    };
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

  /** The first receipt of the symbol with liveAt <= recv <= upTo, or why there is none. */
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

    const lost = this.lostBefore.get(symbol) ?? -Infinity;
    if (liveAt <= lost) {
      return { ok: false, why: 'history_lost' };
    }

    const list = this.tape.get(symbol);
    if (!list || list.length === 0) {
      return { ok: false, why: 'none_yet' };
    }

    const target = list.find((r) => r.recv >= liveAt);
    if (!target || target.recv > upTo) {
      return { ok: false, why: 'none_yet' };
    }

    if (target.exch === null || typeof target.exch !== 'number' || !Number.isFinite(target.exch)) {
      return { ok: false, why: 'lag' };
    }

    let minLag = Infinity;
    for (const receipts of this.tape.values()) {
      for (const r of receipts) {
        if (r.exch !== null && typeof r.exch === 'number' && Number.isFinite(r.exch)) {
          const lag = r.recv - r.exch;
          if (lag < minLag) {
            minLag = lag;
          }
        }
      }
    }

    const targetLag = target.recv - target.exch;
    if (targetLag > minLag + this.config.maxLagAboveMinMs) {
      return { ok: false, why: 'lag' };
    }

    return {
      ok: true,
      quote: {
        bid: target.bid,
        ask: target.ask,
        t: target.recv,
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
