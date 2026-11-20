import {
  assertBook,
  assertId,
  countOrders,
  countPositions,
  getEngineState,
  getOrder,
  getPosition,
  listAuditForOrder,
  listClosedPositions,
  listFills,
  listOrders,
  MAX_LIST_LIMIT,
} from './store';
import {
  TRADER_BOOKS,
  type TraderAuditRecord,
  type TraderBook,
  type TraderEngineState,
  type TraderFillRecord,
  type TraderOrderRecord,
  type TraderPositionRecord,
} from './types';

export interface TraderStatus {
  state: TraderEngineState;
  /** nowMs minus state.heartbeatAt. Null when the engine never wrote a heartbeat. */
  heartbeatAgeMs: number | null;
  books: Array<{ book: TraderBook; openPositions: number; restingOrders: number }>;
}

/** One entry per TRADER_BOOKS value, in that order. */
export async function getStatus(nowMs: number): Promise<TraderStatus> {
  if (typeof nowMs !== 'number' || !Number.isFinite(nowMs)) {
    throw new RangeError('nowMs must be a finite number');
  }

  const state = await getEngineState();
  const heartbeatAgeMs = state.heartbeatAt !== null ? nowMs - state.heartbeatAt : null;

  const books = await Promise.all(
    TRADER_BOOKS.map(async (book) => {
      const [openPositions, restingOrders] = await Promise.all([
        countPositions({ book, status: 'open' }),
        countOrders({ book, status: 'resting' }),
      ]);
      return {
        book,
        openPositions,
        restingOrders,
      };
    })
  );

  return {
    state,
    heartbeatAgeMs,
    books,
  };
}

export interface OrderExplanation {
  order: TraderOrderRecord;
  fills: TraderFillRecord[];
  position: TraderPositionRecord | null;
  audit: TraderAuditRecord[];
}

/** Everything recorded about one order. Null when the order does not exist. */
export async function explainOrder(orderId: string): Promise<OrderExplanation | null> {
  assertId('orderId', orderId);
  const order = await getOrder(orderId);
  if (!order) {
    return null;
  }

  const [rawFills, position, audit] = await Promise.all([
    listFills({ orderId, limit: MAX_LIST_LIMIT }),
    order.positionId ? getPosition(order.positionId) : Promise.resolve(null),
    listAuditForOrder(orderId),
  ]);

  const fills = [...rawFills].sort((a, b) => a.t - b.t);

  return {
    order,
    fills,
    position,
    audit,
  };
}

export interface BookPerformance {
  book: TraderBook;
  fromMs: number;
  toMs: number;
  /** Closed positions with fromMs <= exitT < toMs. */
  closedTrades: number;
  wins: number;
  /** wins / closedTrades. Null when closedTrades is 0. */
  hitRate: number | null;
  /** Sum of realisedPnl, in quote units. */
  netPnl: number;
  fees: number;
  funding: number;
  /** Mean of exitT - entryT. Null when closedTrades is 0. */
  avgHoldMs: number | null;
  /** Entry orders created in [fromMs, toMs), by final status. */
  entryOrders: { filled: number; expired: number; cancelled: number; rejected: number; resting: number };
  /** Fills in [fromMs, toMs) by liquidity. */
  fills: { maker: number; taker: number };
  /** True when any of the three reads hit its row limit, so the numbers are a floor. */
  truncated: boolean;
}

export async function getPerformance(q: {
  book: TraderBook;
  fromMs: number;
  toMs: number;
}): Promise<BookPerformance> {
  assertBook(q?.book);
  if (!Number.isFinite(q.fromMs) || !Number.isFinite(q.toMs) || q.toMs <= q.fromMs) {
    throw new RangeError('fromMs and toMs must be finite numbers with fromMs < toMs');
  }

  const [closedPositionsRaw, ordersRaw, fillsRaw] = await Promise.all([
    listClosedPositions({ book: q.book, fromMs: q.fromMs, toMs: q.toMs }),
    listOrders({ book: q.book, fromMs: q.fromMs, toMs: q.toMs, limit: MAX_LIST_LIMIT }),
    listFills({ book: q.book, fromMs: q.fromMs, toMs: q.toMs, limit: MAX_LIST_LIMIT }),
  ]);

  let truncated = false;
  let closedPositions = closedPositionsRaw;
  if (closedPositionsRaw.length > MAX_LIST_LIMIT) {
    truncated = true;
    closedPositions = closedPositionsRaw.slice(0, MAX_LIST_LIMIT);
  }
  if (ordersRaw.length === MAX_LIST_LIMIT) {
    truncated = true;
  }
  if (fillsRaw.length === MAX_LIST_LIMIT) {
    truncated = true;
  }

  const closedTrades = closedPositions.length;
  let wins = 0;
  let netPnl = 0;
  let fees = 0;
  let funding = 0;
  let totalHoldMs = 0;

  for (const pos of closedPositions) {
    const pnl = pos.realisedPnl ?? 0;
    if (pnl > 0) {
      wins += 1;
    }
    netPnl += pnl;
    fees += pos.fees ?? 0;
    funding += pos.funding ?? 0;
    const exitT = pos.exitT !== null ? pos.exitT : pos.entryT;
    totalHoldMs += exitT - pos.entryT;
  }

  const hitRate = closedTrades === 0 ? null : wins / closedTrades;
  const avgHoldMs = closedTrades === 0 ? null : totalHoldMs / closedTrades;

  const entryOrders = {
    filled: 0,
    expired: 0,
    cancelled: 0,
    rejected: 0,
    resting: 0,
  };

  for (const order of ordersRaw) {
    if (order.role === 'entry' && order.status in entryOrders) {
      entryOrders[order.status] += 1;
    }
  }

  const fills = {
    maker: 0,
    taker: 0,
  };

  for (const fill of fillsRaw) {
    if (fill.liquidity in fills) {
      fills[fill.liquidity] += 1;
    }
  }

  return {
    book: q.book,
    fromMs: q.fromMs,
    toMs: q.toMs,
    closedTrades,
    wins,
    hitRate,
    netPnl,
    fees,
    funding,
    avgHoldMs,
    entryOrders,
    fills,
    truncated,
  };
}
