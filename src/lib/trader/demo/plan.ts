import { roundToStep, type DemoVenueFilter } from '@/lib/execution/binance-demo';
import type { OrderRole, OrderSide, TraderFillRecord, TraderOrderRecord } from '../types';
import {
  type DemoConfig,
  type DemoMismatch,
  type DemoOrderStatus,
  DEMO_ORDER_STATUSES,
  type DemoSkipReason,
  DEMO_BOOK,
  type TraderDemoOrderRecord,
} from './types';

const CLIENT_ORDER_ID_REGEX = /^[.A-Z:/a-z0-9_-]{1,36}$/;
const PAPER_ORDER_ID_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

/** True for the id shape the paper engine gives its orders (a lower-case UUID). */
export function isPaperOrderId(value: unknown): value is string {
  return typeof value === 'string' && PAPER_ORDER_ID_REGEX.test(value);
}

/**
 * The client order id of a paper order on the venue: 'td-' and the paper order id without its dashes.
 * Throws a RangeError for an id that is not a lower-case UUID: dropping the dashes of any other id
 * could give two paper orders the same client order id.
 */
export function demoClientOrderId(paperOrderId: string): string {
  if (!isPaperOrderId(paperOrderId)) {
    throw new RangeError('demoClientOrderId needs a lower-case UUID paper order id');
  }
  const result = `td-${paperOrderId.replace(/-/g, '')}`;
  if (!CLIENT_ORDER_ID_REGEX.test(result)) {
    throw new RangeError(
      `demoClientOrderId result "${result}" does not match required format /^[.A-Z:/a-z0-9_-]{1,36}$/`
    );
  }
  return result;
}

export interface DemoPlanInput {
  /** The paper order. */
  order: TraderOrderRecord;
  /** Its paper fill, or null when none was found. */
  fill: TraderFillRecord | null;
  /** For an exit: the demo row of the ENTRY of the same paper position, or null. Ignored for an entry. */
  entryRow: TraderDemoOrderRecord | null;
  /** The DEMO venue's filter of the order's symbol. */
  filter: DemoVenueFilter | undefined;
  now: number;
  /** False in a dry run: nothing may be sent. */
  enabled: boolean;
  config: DemoConfig;
  /** Symbols the follower's own rows say the venue holds now. */
  heldSymbols: readonly string[];
  /** Orders already sent in the current UTC day. */
  sendsToday: number;
}

export type DemoPlan =
  | { action: 'send'; side: OrderSide; qty: number; reduceOnly: boolean; late: boolean }
  | { action: 'skip'; reason: DemoSkipReason };

/** A paper fill dated further than this after `now` is not trusted. */
const FUTURE_FILL_TOLERANCE_MS = 60_000;

export function planDemoOrder(input: DemoPlanInput): DemoPlan {
  // 1. order.book !== DEMO_BOOK, or order.type !== 'market', or order.status !== 'filled', or order.positionId === null,
  // or an order id that is not a lower-case UUID (it has no safe client order id): skip unsupported_order.
  if (
    !isPaperOrderId(input.order.orderId) ||
    input.order.book !== DEMO_BOOK ||
    input.order.type !== 'market' ||
    input.order.status !== 'filled' ||
    input.order.positionId === null
  ) {
    return { action: 'skip', reason: 'unsupported_order' };
  }

  // 2. fill is null, or fill.orderId !== order.orderId, or fill.symbol !== order.symbol, or fill.side !== order.side,
  // or fill.qty, fill.price, fill.t or now is not a finite number, or fill.qty <= 0, or fill.price <= 0: skip no_paper_fill.
  const fill = input.fill;
  if (
    fill === null ||
    fill.orderId !== input.order.orderId ||
    fill.symbol !== input.order.symbol ||
    fill.side !== input.order.side ||
    !Number.isFinite(fill.qty) ||
    !Number.isFinite(fill.price) ||
    !Number.isFinite(fill.t) ||
    !Number.isFinite(input.now) ||
    fill.qty <= 0 ||
    fill.price <= 0
  ) {
    return { action: 'skip', reason: 'no_paper_fill' };
  }

  // 3. An ENTRY whose symbol is not in config.allowedSymbols: skip symbol_not_allowed. An exit is
  // never held back by the list: a coin taken off it may still be held on the venue.
  if (input.order.role === 'entry' && !input.config.allowedSymbols.includes(input.order.symbol)) {
    return { action: 'skip', reason: 'symbol_not_allowed' };
  }

  // 4. For order.role === 'exit':
  if (input.order.role === 'exit') {
    // 4.1. entryRow is null, or entryRow.paperPositionId !== order.positionId, or entryRow.role !== 'entry',
    // or entryRow.symbol !== order.symbol, or its status is neither filled nor partial,
    // or entryRow.executedQty is not a finite number above 0, or entryRow.side === order.side: skip no_demo_position.
    const entry = input.entryRow;
    if (
      entry === null ||
      entry.paperPositionId !== input.order.positionId ||
      entry.role !== 'entry' ||
      entry.symbol !== input.order.symbol ||
      (entry.status !== 'filled' && entry.status !== 'partial') ||
      entry.executedQty === null ||
      !Number.isFinite(entry.executedQty) ||
      entry.executedQty <= 0 ||
      entry.side === input.order.side
    ) {
      return { action: 'skip', reason: 'no_demo_position' };
    }

    // 4.2. enabled is false: skip disabled.
    if (!input.enabled) {
      return { action: 'skip', reason: 'disabled' };
    }

    // 4.3. Send: side: order.side, qty: entryRow.executedQty (what the venue really holds, already on its grid, NOT the paper quantity),
    // reduceOnly: true, late: now - fill.t > config.maxEntryLagMs.
    const late = !(input.now - fill.t <= input.config.maxEntryLagMs);
    return {
      action: 'send',
      side: input.order.side,
      qty: entry.executedQty,
      reduceOnly: true,
      late,
    };
  }

  // 5. For order.role === 'entry':
  if (input.order.role === 'entry') {
    // 5.1. enabled is false: skip disabled.
    if (!input.enabled) {
      return { action: 'skip', reason: 'disabled' };
    }

    // Every comparison of an entry is written as "not inside the allowed range", so a limit or an
    // input that is not a number (NaN) blocks the order instead of letting it through.

    // 5.2. now - fill.t > config.maxEntryLagMs: skip stale. Also a fill dated more than a minute
    // after `now` (a clock that cannot be trusted).
    const lag = input.now - fill.t;
    if (!(lag >= -FUTURE_FILL_TOLERANCE_MS && lag <= input.config.maxEntryLagMs)) {
      return { action: 'skip', reason: 'stale' };
    }

    // 5.3. filter is undefined or filter.symbol !== order.symbol, or its step, minimum quantity or
    // minimum notional is not a usable number: skip no_filter. filter.status !== 'TRADING': skip not_trading.
    if (
      !input.filter ||
      input.filter.symbol !== input.order.symbol ||
      !(input.filter.stepSize > 0) ||
      !(input.filter.minQty >= 0) ||
      !(input.filter.minNotional >= 0) ||
      !Number.isFinite(input.filter.stepSize + input.filter.minQty + input.filter.minNotional)
    ) {
      return { action: 'skip', reason: 'no_filter' };
    }
    if (input.filter.status !== 'TRADING') {
      return { action: 'skip', reason: 'not_trading' };
    }

    // 5.4. heldSymbols includes order.symbol: skip symbol_already_open.
    if (input.heldSymbols.includes(input.order.symbol)) {
      return { action: 'skip', reason: 'symbol_already_open' };
    }

    // 5.5. heldSymbols.length >= config.maxOpenPositions: skip over_position_cap.
    if (!(input.heldSymbols.length < input.config.maxOpenPositions)) {
      return { action: 'skip', reason: 'over_position_cap' };
    }

    // 5.6. sendsToday >= config.maxOrdersPerDay: skip over_daily_order_cap. A count that is not a
    // number is treated as over the cap: an unknown count must never allow a send.
    if (!(input.sendsToday >= 0 && input.sendsToday < input.config.maxOrdersPerDay)) {
      return { action: 'skip', reason: 'over_daily_order_cap' };
    }

    // 5.7. qty = roundToStep(fill.qty, filter.stepSize). qty <= 0 or qty < filter.minQty: skip below_min_qty.
    const qty = roundToStep(fill.qty, input.filter.stepSize);
    if (!(qty > 0 && qty >= input.filter.minQty)) {
      return { action: 'skip', reason: 'below_min_qty' };
    }

    // 5.8. notional = qty * fill.price. notional < filter.minNotional: skip below_min_notional. notional > config.maxOrderNotional: skip over_notional_cap.
    const notional = qty * fill.price;
    if (!(notional >= input.filter.minNotional)) {
      return { action: 'skip', reason: 'below_min_notional' };
    }
    if (!(notional <= input.config.maxOrderNotional)) {
      return { action: 'skip', reason: 'over_notional_cap' };
    }

    // 5.9. Send: side: order.side, qty, reduceOnly: false, late: false.
    return {
      action: 'send',
      side: input.order.side,
      qty,
      reduceOnly: false,
      late: false,
    };
  }

  return { action: 'skip', reason: 'unsupported_order' };
}

export interface VenueOrderView {
  status: string;
  executedQty: number;
}

/**
 * FILLED with an executed quantity above 0: 'filled'.
 * CANCELED, EXPIRED, REJECTED or EXPIRED_IN_MATCH: 'partial' when something was executed, else 'rejected' with the reason 'no_fill'.
 * Anything else (NEW, PARTIALLY_FILLED, an unknown word, a FILLED with nothing executed, an executed quantity that is not a finite number): 'unknown', to be asked again.
 */
export function classifyVenueOrder(view: VenueOrderView): {
  status: 'filled' | 'partial' | 'rejected' | 'unknown';
  reason: string | null;
} {
  if (!Number.isFinite(view.executedQty)) {
    return { status: 'unknown', reason: null };
  }

  if (view.status === 'FILLED') {
    if (view.executedQty > 0) {
      return { status: 'filled', reason: null };
    }
    return { status: 'unknown', reason: null };
  }

  if (
    view.status === 'CANCELED' ||
    view.status === 'EXPIRED' ||
    view.status === 'REJECTED' ||
    view.status === 'EXPIRED_IN_MATCH'
  ) {
    if (view.executedQty > 0) {
      return { status: 'partial', reason: null };
    }
    return { status: 'rejected', reason: 'no_fill' };
  }

  return { status: 'unknown', reason: null };
}

export function reconcileDemo(input: {
  /** Signed quantities from the follower's rows. Positive is long. */
  expected: ReadonlyArray<{ symbol: string; qty: number }>;
  /** Signed quantities the venue reports. */
  actual: ReadonlyArray<{ symbol: string; positionAmt: number }>;
  /** Regular and conditional orders resting on the venue. The follower sends market orders only, so any is a mismatch. */
  openOrderCount: number;
  /** The venue's quantity step of a symbol, or undefined when unknown. */
  stepOf: (symbol: string) => number | undefined;
}): { ok: boolean; reason: 'position_mismatch' | 'open_order_on_venue' | null; mismatches: DemoMismatch[] } {
  const expectedMap = new Map<string, number>();
  for (const row of input.expected) {
    expectedMap.set(row.symbol, (expectedMap.get(row.symbol) ?? 0) + row.qty);
  }

  const actualMap = new Map<string, number>();
  for (const row of input.actual) {
    actualMap.set(row.symbol, (actualMap.get(row.symbol) ?? 0) + row.positionAmt);
  }

  const allSymbols = new Set<string>([...expectedMap.keys(), ...actualMap.keys()]);
  const sortedSymbols = Array.from(allSymbols).sort();

  const mismatches: DemoMismatch[] = [];

  for (const symbol of sortedSymbols) {
    const exp = expectedMap.get(symbol) ?? 0;
    const act = actualMap.get(symbol) ?? 0;

    if (!Number.isFinite(exp) || !Number.isFinite(act)) {
      mismatches.push({ symbol, expected: exp, actual: act });
      continue;
    }

    const rawStep = input.stepOf(symbol);
    const step = rawStep !== undefined && Number.isFinite(rawStep) && rawStep > 0 ? rawStep : 0;
    const tolerance = step / 2 + 1e-9;

    if (Math.abs(exp - act) > tolerance) {
      mismatches.push({ symbol, expected: exp, actual: act });
    }
  }

  const hasMismatch = mismatches.length > 0;
  const hasBadOpenOrders = !Number.isFinite(input.openOrderCount) || input.openOrderCount !== 0;

  if (hasMismatch) {
    return {
      ok: false,
      reason: 'position_mismatch',
      mismatches,
    };
  }

  if (hasBadOpenOrders) {
    return {
      ok: false,
      reason: 'open_order_on_venue',
      mismatches: [],
    };
  }

  return {
    ok: true,
    reason: null,
    mismatches: [],
  };
}

export interface DemoGap {
  paperOrderId: string;
  symbol: string;
  side: OrderSide;
  role: OrderRole;
  /** Venue average price against the paper price, in bps, signed so that a positive number means the venue fill was WORSE for the taker: a buy filled higher, a sell lower. */
  gapBps: number;
  /** Venue average price against the venue's own touch read before the send (the ask for a buy, the bid for a sell), same sign. Null when no touch was stored. */
  venueSlipBps: number | null;
  /** That touch against the paper price, same sign: how far the demo book stood from the paper fill. Null when no touch was stored. */
  basisBps: number | null;
  /** Venue update time minus the paper fill time. Null when the venue time is missing. */
  delayMs: number | null;
  /** Executed quantity over the paper quantity. */
  qtyRatio: number;
}

/** Null unless the row is filled or partial with a finite executed quantity above 0, a finite average price above 0 and a paper price and paper quantity above 0. */
export function demoGap(row: TraderDemoOrderRecord): DemoGap | null {
  if (row.status !== 'filled' && row.status !== 'partial') {
    return null;
  }
  if (row.executedQty === null || !Number.isFinite(row.executedQty) || row.executedQty <= 0) {
    return null;
  }
  if (row.avgPrice === null || !Number.isFinite(row.avgPrice) || row.avgPrice <= 0) {
    return null;
  }
  if (!Number.isFinite(row.paperPrice) || row.paperPrice <= 0) {
    return null;
  }
  if (!Number.isFinite(row.paperQty) || row.paperQty <= 0) {
    return null;
  }

  const sign = row.side === 'buy' ? 1 : -1;
  const gapBps = ((sign * (row.avgPrice - row.paperPrice)) / row.paperPrice) * 10_000;

  const rawTouch = row.side === 'buy' ? row.venueAsk : row.venueBid;
  const hasTouch = rawTouch !== null && Number.isFinite(rawTouch) && rawTouch > 0;
  const venueSlipBps = hasTouch
    ? ((sign * (row.avgPrice - rawTouch)) / rawTouch) * 10_000
    : null;
  const basisBps = hasTouch
    ? ((sign * (rawTouch - row.paperPrice)) / row.paperPrice) * 10_000
    : null;

  const hasVenueT = row.venueT !== null && Number.isFinite(row.venueT) && row.venueT > 0;
  const delayMs = hasVenueT && Number.isFinite(row.paperT) ? row.venueT! - row.paperT : null;

  const qtyRatio = row.executedQty / row.paperQty;

  return {
    paperOrderId: row.paperOrderId,
    symbol: row.symbol,
    side: row.side,
    role: row.role,
    gapBps,
    venueSlipBps,
    basisBps,
    delayMs,
    qtyRatio,
  };
}

export interface DemoStat {
  n: number;
  mean: number;
  median: number;
  min: number;
  max: number;
}

export interface DemoSummary {
  rows: number;
  /** Every status of DEMO_ORDER_STATUSES is a key, 0 when none. */
  byStatus: Record<DemoOrderStatus, number>;
  /** Reason to count, over skipped rows. */
  skipReasons: Record<string, number>;
  /** Reason to count, over rejected rows (a null reason counts under 'unknown'). */
  rejectReasons: Record<string, number>;
  /** Rows marked late. */
  late: number;
  /** Rows in the statistics: a gap exists and the row is not late. */
  compared: number;
  gapBps: DemoStat | null;
  venueSlipBps: DemoStat | null;
  basisBps: DemoStat | null;
  delayMs: DemoStat | null;
  /** Sum of the stored commissions, in USDT. */
  commission: number;
}

function computeStat(values: number[]): DemoStat | null {
  if (values.length === 0) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const n = sorted.length;
  const sum = sorted.reduce((acc, v) => acc + v, 0);
  const mean = sum / n;
  const min = sorted[0];
  const max = sorted[n - 1];
  let median: number;
  if (n % 2 === 1) {
    median = sorted[Math.floor(n / 2)];
  } else {
    median = (sorted[n / 2 - 1] + sorted[n / 2]) / 2;
  }
  return { n, mean, median, min, max };
}

export function summariseDemo(rows: readonly TraderDemoOrderRecord[]): DemoSummary {
  const byStatus: Record<DemoOrderStatus, number> = Object.fromEntries(
    DEMO_ORDER_STATUSES.map((status) => [status, 0])
  ) as Record<DemoOrderStatus, number>;
  const skipReasons: Record<string, number> = {};
  const rejectReasons: Record<string, number> = {};
  let lateCount = 0;
  let commissionSum = 0;

  const gapBpsList: number[] = [];
  const venueSlipBpsList: number[] = [];
  const basisBpsList: number[] = [];
  const delayMsList: number[] = [];
  let comparedCount = 0;

  for (const row of rows) {
    byStatus[row.status] = (byStatus[row.status] ?? 0) + 1;

    if (row.status === 'skipped') {
      const reasonKey = row.reason ?? 'unknown';
      skipReasons[reasonKey] = (skipReasons[reasonKey] ?? 0) + 1;
    } else if (row.status === 'rejected') {
      const reasonKey = row.reason ?? 'unknown';
      rejectReasons[reasonKey] = (rejectReasons[reasonKey] ?? 0) + 1;
    }

    if (row.late) {
      lateCount += 1;
    }

    if (row.commission !== null && Number.isFinite(row.commission)) {
      commissionSum += row.commission;
    }

    const gap = demoGap(row);
    if (gap !== null && !row.late) {
      comparedCount += 1;
      gapBpsList.push(gap.gapBps);
      if (gap.venueSlipBps !== null) {
        venueSlipBpsList.push(gap.venueSlipBps);
      }
      if (gap.basisBps !== null) {
        basisBpsList.push(gap.basisBps);
      }
      if (gap.delayMs !== null) {
        delayMsList.push(gap.delayMs);
      }
    }
  }

  return {
    rows: rows.length,
    byStatus,
    skipReasons,
    rejectReasons,
    late: lateCount,
    compared: comparedCount,
    gapBps: computeStat(gapBpsList),
    venueSlipBps: computeStat(venueSlipBpsList),
    basisBps: computeStat(basisBpsList),
    delayMs: computeStat(delayMsList),
    commission: commissionSum,
  };
}

/** 00:00 UTC of the day `now` falls in. */
export function utcDayStart(now: number): number {
  const d = new Date(now);
  return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate());
}
