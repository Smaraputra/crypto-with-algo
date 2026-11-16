import {
  bookAccount,
  isLiquidated,
  liquidationDistance,
  unrealisedPnl,
  type BookAccount,
  type PositionMark,
} from './margin';
import type { RiskState } from './risk';
import type { PositionSide, TraderAccountRecord, TraderPositionRecord } from './types';

/** Top of the perpetual's book as the engine last saw it. t is the engine's own receipt time. */
export interface MarkQuote {
  bid: number;
  ask: number;
  t: number;
}

/** The mid of a quote when it is usable at now, else null. Usable: bid and ask finite, bid > 0, ask > bid, t finite, 0 <= now - t <= maxAgeMs. */
export function markOf(
  quote: MarkQuote | null | undefined,
  now: number,
  maxAgeMs: number,
): number | null {
  if (
    quote == null ||
    typeof quote !== 'object' ||
    !Number.isFinite(now) ||
    !Number.isFinite(maxAgeMs) ||
    maxAgeMs <= 0
  ) {
    return null;
  }

  const { bid, ask, t } = quote;
  if (
    !Number.isFinite(bid) ||
    !Number.isFinite(ask) ||
    !Number.isFinite(t) ||
    bid <= 0 ||
    ask <= bid ||
    t > now ||
    now - t > maxAgeMs
  ) {
    return null;
  }

  return (bid + ask) / 2;
}

export interface PositionView {
  positionId: string;
  symbol: string;
  side: PositionSide;
  qty: number;
  entryPrice: number;
  leverage: number;
  markPrice: number;
  /** qty * markPrice. */
  notional: number;
  unrealisedPnl: number;
  liquidationPrice: number | null;
  /** Fraction of the mark. Null when there is no liquidation price. */
  liquidationDistance: number | null;
  liquidated: boolean;
}

export type BookView =
  | { ok: true; account: BookAccount; positions: PositionView[] }
  /** At least one open position has no usable mark. missing lists their symbols, in position order, without repeats. */
  | { ok: false; reason: 'no_mark'; missing: string[] };

export function viewBook(args: {
  startBalance: number;
  /** Sum of realisedPnl over the book's closed positions. */
  realisedClosed: number;
  /** The book's OPEN positions. */
  open: readonly TraderPositionRecord[];
  quotes: ReadonlyMap<string, MarkQuote | null>;
  now: number;
  maxMarkAgeMs: number;
}): BookView {
  for (const pos of args.open) {
    if (pos.status !== 'open') {
      throw new RangeError(
        `Position ${pos.positionId} has status '${pos.status}', expected 'open'`,
      );
    }
  }

  if (args.open.length === 0) {
    const account = bookAccount(args.startBalance, args.realisedClosed, []);
    return { ok: true, account, positions: [] };
  }

  const missing: string[] = [];
  const marksMap = new Map<string, number>();

  for (const pos of args.open) {
    if (!marksMap.has(pos.symbol)) {
      const quote = args.quotes.get(pos.symbol);
      const mark = markOf(quote, args.now, args.maxMarkAgeMs);
      if (mark === null) {
        if (!missing.includes(pos.symbol)) {
          missing.push(pos.symbol);
        }
      } else {
        marksMap.set(pos.symbol, mark);
      }
    }
  }

  if (missing.length > 0) {
    return { ok: false, reason: 'no_mark', missing };
  }

  const positions: PositionView[] = [];
  const marks: PositionMark[] = [];

  for (const pos of args.open) {
    const markPrice = marksMap.get(pos.symbol)!;
    marks.push({
      side: pos.side,
      qty: pos.qty,
      entryPrice: pos.entryPrice,
      markPrice,
      feesPaid: pos.fees,
      fundingPaid: pos.funding,
      leverage: pos.leverage,
    });
    positions.push({
      positionId: pos.positionId,
      symbol: pos.symbol,
      side: pos.side,
      qty: pos.qty,
      entryPrice: pos.entryPrice,
      leverage: pos.leverage,
      markPrice,
      notional: pos.qty * markPrice,
      unrealisedPnl: unrealisedPnl(pos.side, pos.qty, pos.entryPrice, markPrice),
      liquidationPrice: pos.liquidationPrice,
      liquidationDistance: liquidationDistance(
        pos.side,
        markPrice,
        pos.liquidationPrice,
      ),
      liquidated: isLiquidated(pos.side, markPrice, pos.liquidationPrice),
    });
  }

  const account = bookAccount(args.startBalance, args.realisedClosed, marks);
  return { ok: true, account, positions };
}

/** The UTC day of a time as YYYY-MM-DD. */
export function utcDayKey(ms: number): string {
  if (!Number.isFinite(ms)) {
    throw new RangeError('ms must be a finite number');
  }
  return new Date(ms).toISOString().slice(0, 10);
}

/**
 * The account row after the book's equity was seen at now. A new UTC day sets dayKey, equityAtDayStart and
 * dayLowEquity to the new day and the given equity. On the same day dayLowEquity drops to equity when equity
 * is lower. updatedAt becomes now whenever a field changed. Returns the SAME object when nothing changed.
 */
export function rollDay(
  account: TraderAccountRecord,
  equity: number,
  now: number,
): TraderAccountRecord {
  if (!Number.isFinite(equity)) {
    throw new RangeError('equity must be a finite number');
  }
  if (!Number.isFinite(now)) {
    throw new RangeError('now must be a finite number');
  }

  const today = utcDayKey(now);
  if (today !== account.dayKey) {
    return {
      ...account,
      dayKey: today,
      equityAtDayStart: equity,
      dayLowEquity: equity,
      updatedAt: now,
    };
  }

  if (equity < account.dayLowEquity) {
    return {
      ...account,
      dayLowEquity: equity,
      updatedAt: now,
    };
  }

  return account;
}

/** The risk state of a book. A view that is not ok gives NaN for equity and openNotional, so the risk check answers invalid_state for an entry. */
export function riskStateOf(args: {
  view: BookView;
  account: TraderAccountRecord;
  /** Entry orders of this book that are resting or just sent. */
  pendingEntries: ReadonlyArray<{ symbol: string; notional: number }>;
  /** Symbols of the book's open positions. */
  openSymbols: readonly string[];
  paused: boolean;
  killed: boolean;
}): RiskState {
  const equity = args.view.ok ? args.view.account.equity : NaN;
  const openNotional = args.view.ok ? args.view.account.openNotional : NaN;

  let pendingEntryNotional = 0;
  for (const entry of args.pendingEntries) {
    pendingEntryNotional += entry.notional;
  }

  const busySymbols: string[] = [];
  for (const symbol of args.openSymbols) {
    if (!busySymbols.includes(symbol)) {
      busySymbols.push(symbol);
    }
  }
  for (const entry of args.pendingEntries) {
    if (!busySymbols.includes(entry.symbol)) {
      busySymbols.push(entry.symbol);
    }
  }

  return {
    equity,
    equityAtDayStart: args.account.equityAtDayStart,
    dayLowEquity: args.account.dayLowEquity,
    openNotional,
    pendingEntryNotional,
    openPositions: args.openSymbols.length,
    pendingEntries: args.pendingEntries.length,
    paused: args.paused,
    killed: args.killed,
    busySymbols,
  };
}
