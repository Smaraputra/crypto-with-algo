import { TAKE_PROFIT_REASON } from './rules';
import { DIRECTION_EXIT_PREFIX } from './rules-flip';
import type { LiveTradeRecord, LiveVenue } from './live/types';
import { summariseLive } from './live/summary';
import type { TraderAuditRecord, TraderBook, TraderOrderRecord, TraderPositionRecord } from './types';

/** The paired signals: each has a static twin and a dynamic twin book (T80 since engine version 3, PC90 since version 4, MT90 since version 5, STF since version 6). */
export const PAIR_SIGNALS = {
  t80: { staticBook: 't80', dynamicBook: 't80d' },
  pc90: { staticBook: 'pc90', dynamicBook: 'pc90d' },
  mt90: { staticBook: 'mt90', dynamicBook: 'mt90d' },
  stf: { staticBook: 'stf', dynamicBook: 'stfd' },
  // Engine version 8: each new T80 book is paired with t80d (the "static" side of these three is the
  // dynamic book t80d, the other side the book that changes one thing or two).
  t80t: { staticBook: 't80d', dynamicBook: 't80t' },
  t80e: { staticBook: 't80d', dynamicBook: 't80e' },
  t80x: { staticBook: 't80d', dynamicBook: 't80x' },
  // Engine version 9: each book with a take-profit is paired with the same book without one (the "static" side
  // of these two is the book WITHOUT the target).
  pc90p: { staticBook: 'pc90d', dynamicBook: 'pc90p' },
  t80ep: { staticBook: 't80e', dynamicBook: 't80ep' },
} as const satisfies Record<string, { staticBook: TraderBook; dynamicBook: TraderBook }>;
export type PairSignal = keyof typeof PAIR_SIGNALS;

/** How long after the span the exits of its positions are still read: the longest hold plus its rest. */
export const PAIR_EXIT_GRACE_MS = 2 * 86_400_000;

/** No mean of any kind is shown below this many closed pairs. Fixed before the first trade. */
export const PAIR_MIN_N = 100;

export type EntryKind = 'maker' | 'fallback' | 'market';
/** An exit's kind: as an entry's, or forced (a market close after its limit was cancelled for a stop or a new signal). */
export type ExitKind = EntryKind | 'forced';
export type ExitCategory = 'time_stop' | 'stop' | 'trail' | 'information' | 'liquidation' | 'flatten' | 'target' | 'other';

export interface PairMeans {
  /** The pairs the means are taken over: the closed pairs whose two positions have the same side. */
  n: number;
  /** Mean of (dynamic minus static) realised PnL over entry notional (qty times entry price), net of fees and funding. */
  diff: number;
  /** Sample standard deviation of the per-pair diff values, for the interval around diff. Null when n < 2. */
  diffSd: number | null;
  /** Mean of side * (static entry - dynamic entry) / static entry. */
  entryPrice: number;
  /** Mean of side * (dynamic exit - static exit) / static entry. */
  exitPrice: number;
  /** Mean of -((dynamic fees + funding) / dynamic notional - (static fees + funding) / static notional). */
  costs: number;
  /** Mean of diff - (entryPrice + exitPrice + costs). */
  residual: number;
  /** Mean of (dynamic hold - static hold) in hours, a hold being exitT - entryT. */
  holdHours: number;
  /** Mean diff by the dynamic entry's kind, with its count. A kind with no pair is absent. */
  byDynamicEntry: Partial<Record<EntryKind, { n: number; diff: number }>>;
}

export interface PairReport {
  staticBook: TraderBook;
  dynamicBook: TraderBook;
  /** Filled entries of each twin. */
  entries: { static: number; dynamic: number };
  /** The dynamic twin's filled entries by kind. */
  dynamicEntryKinds: Record<EntryKind, number>;
  /** Signals both twins entered. */
  pairs: number;
  /** Pairs whose two positions are both closed with a realised PnL. */
  closedPairs: number;
  /** Signals one twin entered and the other did not, by the reason found for the twin that did not. */
  unpaired: { onlyStatic: Record<string, number>; onlyDynamic: Record<string, number> };
  /** Closed positions by exit category. */
  exits: { static: Record<ExitCategory, number>; dynamic: Record<ExitCategory, number> };
  /** The dynamic twin's closed positions by the kind of their filled exit order. */
  dynamicExitKinds: Record<ExitKind, number>;
  /** Null below PAIR_MIN_N closed pairs. */
  means: PairMeans | null;
  /** 'fewer than 100 closed pairs' (or 'no closed pair with matching sides') when means is null, else null. */
  meansWithheld: string | null;
}

/** The exit category of a stored exitReason. */
export function exitCategory(exitReason: string | null): ExitCategory {
  if (exitReason === null) {
    return 'other';
  }
  if (exitReason === 'time stop reached') {
    return 'time_stop';
  }
  if (exitReason === 'protective stop') {
    return 'stop';
  }
  if (exitReason === 'trailing stop') {
    return 'trail';
  }
  if (
    exitReason.startsWith('reading fell back') ||
    exitReason.startsWith('reading crossed zero') ||
    exitReason.startsWith(DIRECTION_EXIT_PREFIX)
  ) {
    return 'information';
  }
  if (exitReason === 'liquidated') {
    return 'liquidation';
  }
  if (exitReason === 'operator flatten') {
    return 'flatten';
  }
  if (exitReason === TAKE_PROFIT_REASON) {
    return 'target';
  }
  return 'other';
}

/** The kind of a filled order: maker for a limit order, fallback for a market order that replaces another, else market. */
export function orderKind(order: Pick<TraderOrderRecord, 'type' | 'replacesOrderId'>): EntryKind {
  if (order.type === 'limit') {
    return 'maker';
  }
  if (order.replacesOrderId !== null) {
    return 'fallback';
  }
  return 'market';
}

function getFilledEntries(orders: readonly TraderOrderRecord[], book: TraderBook): Map<string, TraderOrderRecord> {
  const map = new Map<string, TraderOrderRecord>();
  for (const order of orders) {
    if (
      order.book === book &&
      order.role === 'entry' &&
      order.status === 'filled' &&
      order.positionId !== null &&
      order.signalBarT !== null
    ) {
      const key = `${order.signalBarT}|${order.symbol}`;
      const existing = map.get(key);
      if (!existing || order.createdAt < existing.createdAt) {
        map.set(key, order);
      }
    }
  }
  return map;
}

function findUnpairedReason(
  otherBook: TraderBook,
  signalBarT: number,
  symbol: string,
  audit: readonly TraderAuditRecord[],
  orders: readonly TraderOrderRecord[]
): string {
  // 1. Evaluate audit row of that book with detail.barT === signalBarT whose detail.skips holds an entry with this symbol
  for (const row of audit) {
    if (row.book === otherBook && row.kind === 'evaluate') {
      const detail = row.detail as { barT?: unknown; skips?: unknown } | undefined;
      if (detail && detail.barT === signalBarT && Array.isArray(detail.skips)) {
        const skip = detail.skips.find(
          (s: unknown) => typeof s === 'object' && s !== null && (s as { symbol?: unknown }).symbol === symbol
        ) as { reason?: unknown } | undefined;
        if (skip && typeof skip.reason === 'string') {
          return skip.reason;
        }
      }
    }
  }

  // 2. entry_lost row of that book with detail.signalBarT === signalBarT and symbol equal
  for (const row of audit) {
    if (row.book === otherBook && row.kind === 'entry_lost') {
      const detail = row.detail as { signalBarT?: unknown; cause?: unknown; symbol?: unknown } | undefined;
      const rowSymbol = row.symbol ?? detail?.symbol;
      if (detail && detail.signalBarT === signalBarT && rowSymbol === symbol) {
        return `entry_lost:${detail.cause ?? 'unknown'}`;
      }
    }
  }

  // 3. risk_block row of that book with detail.signalBarT === signalBarT and symbol equal
  for (const row of audit) {
    if (row.book === otherBook && row.kind === 'risk_block') {
      const detail = row.detail as { signalBarT?: unknown; reason?: unknown; symbol?: unknown } | undefined;
      const rowSymbol = row.symbol ?? detail?.symbol;
      if (detail && detail.signalBarT === signalBarT && rowSymbol === symbol) {
        return `risk_block:${detail.reason ?? 'unknown'}`;
      }
    }
  }

  // 4. entry_skipped row of that book with detail.signalBarT === signalBarT and symbol equal
  for (const row of audit) {
    if (row.book === otherBook && row.kind === 'entry_skipped') {
      const detail = row.detail as { signalBarT?: unknown; reason?: unknown; symbol?: unknown } | undefined;
      const rowSymbol = row.symbol ?? detail?.symbol;
      if (detail && detail.signalBarT === signalBarT && rowSymbol === symbol) {
        return `entry_skipped:${detail.reason ?? 'unknown'}`;
      }
    }
  }

  // 5. order of that book with role: 'entry', status: 'rejected' and the same key
  for (const order of orders) {
    if (
      order.book === otherBook &&
      order.role === 'entry' &&
      order.status === 'rejected' &&
      order.signalBarT === signalBarT &&
      order.symbol === symbol
    ) {
      return `rejected:${order.closeReason ?? ''}`;
    }
  }

  // 6. a re-entry planned for that book and key that never came (a restart lost it)
  for (const row of audit) {
    if (row.book === otherBook && row.kind === 'reentry_planned') {
      const detail = row.detail as { signalBarT?: unknown; symbol?: unknown } | undefined;
      const rowSymbol = row.symbol ?? detail?.symbol;
      if (detail && detail.signalBarT === signalBarT && rowSymbol === symbol) {
        return 'reentry_planned';
      }
    }
  }

  // 7. otherwise unknown
  return 'unknown';
}

interface ClosedPairMatch {
  dynamicOrder: TraderOrderRecord;
  posStatic: TraderPositionRecord;
  posDynamic: TraderPositionRecord;
}

export function pairReport(input: {
  staticBook: TraderBook;
  dynamicBook: TraderBook;
  orders: readonly TraderOrderRecord[];
  positions: readonly TraderPositionRecord[];
  audit: readonly TraderAuditRecord[];
}): PairReport {
  const staticEntries = getFilledEntries(input.orders, input.staticBook);
  const dynamicEntries = getFilledEntries(input.orders, input.dynamicBook);

  const dynamicEntryKinds: Record<EntryKind, number> = {
    maker: 0,
    fallback: 0,
    market: 0,
  };
  for (const order of dynamicEntries.values()) {
    dynamicEntryKinds[orderKind(order)]++;
  }

  // Index positions by book and positionId
  const staticPositions = new Map<string, TraderPositionRecord>();
  const dynamicPositions = new Map<string, TraderPositionRecord>();
  for (const pos of input.positions) {
    if (pos.book === input.staticBook) {
      staticPositions.set(pos.positionId, pos);
    } else if (pos.book === input.dynamicBook) {
      dynamicPositions.set(pos.positionId, pos);
    }
  }

  // Exits by category
  const exits: PairReport['exits'] = {
    static: {
      time_stop: 0,
      stop: 0,
      trail: 0,
      information: 0,
      liquidation: 0,
      flatten: 0,
      target: 0,
      other: 0,
    },
    dynamic: {
      time_stop: 0,
      stop: 0,
      trail: 0,
      information: 0,
      liquidation: 0,
      flatten: 0,
      target: 0,
      other: 0,
    },
  };

  for (const pos of input.positions) {
    if (pos.status === 'closed') {
      const category = exitCategory(pos.exitReason);
      if (pos.book === input.staticBook) {
        exits.static[category]++;
      } else if (pos.book === input.dynamicBook) {
        exits.dynamic[category]++;
      }
    }
  }

  // Dynamic exit kinds: for each closed dynamic position, its filled exit order
  const dynamicExitOrders = new Map<string, TraderOrderRecord>();
  for (const order of input.orders) {
    if (
      order.book === input.dynamicBook &&
      order.role === 'exit' &&
      order.status === 'filled' &&
      order.positionId !== null
    ) {
      const existing = dynamicExitOrders.get(order.positionId);
      if (!existing || order.createdAt < existing.createdAt) {
        dynamicExitOrders.set(order.positionId, order);
      }
    }
  }

  const dynamicExitKinds: Record<ExitKind, number> = {
    maker: 0,
    fallback: 0,
    forced: 0,
    market: 0,
  };
  const orderById = new Map(input.orders.map((o) => [o.orderId, o]));
  for (const pos of input.positions) {
    if (pos.book === input.dynamicBook && pos.status === 'closed') {
      const exitOrder = dynamicExitOrders.get(pos.positionId);
      if (exitOrder) {
        const kind = orderKind(exitOrder);
        const replaced = exitOrder.replacesOrderId !== null ? orderById.get(exitOrder.replacesOrderId) : undefined;
        dynamicExitKinds[kind === 'fallback' && replaced?.status === 'cancelled' ? 'forced' : kind]++;
      }
    }
  }

  // Pairs and closed pairs
  let pairsCount = 0;
  const closedPairs: ClosedPairMatch[] = [];

  for (const [key, staticOrder] of staticEntries) {
    const dynamicOrder = dynamicEntries.get(key);
    if (!dynamicOrder) {
      continue;
    }
    pairsCount++;

    const posStatic = staticPositions.get(staticOrder.positionId!);
    const posDynamic = dynamicPositions.get(dynamicOrder.positionId!);

    if (
      posStatic &&
      posDynamic &&
      posStatic.status === 'closed' &&
      posStatic.realisedPnl !== null &&
      posStatic.exitPrice !== null &&
      posStatic.exitT !== null &&
      posDynamic.status === 'closed' &&
      posDynamic.realisedPnl !== null &&
      posDynamic.exitPrice !== null &&
      posDynamic.exitT !== null
    ) {
      closedPairs.push({
        dynamicOrder,
        posStatic,
        posDynamic,
      });
    }
  }

  // Unpaired
  const unpaired: PairReport['unpaired'] = {
    onlyStatic: {},
    onlyDynamic: {},
  };

  for (const [key, staticOrder] of staticEntries) {
    if (!dynamicEntries.has(key)) {
      const reason = findUnpairedReason(
        input.dynamicBook,
        staticOrder.signalBarT!,
        staticOrder.symbol,
        input.audit,
        input.orders
      );
      unpaired.onlyStatic[reason] = (unpaired.onlyStatic[reason] ?? 0) + 1;
    }
  }

  for (const [key, dynamicOrder] of dynamicEntries) {
    if (!staticEntries.has(key)) {
      const reason = findUnpairedReason(
        input.staticBook,
        dynamicOrder.signalBarT!,
        dynamicOrder.symbol,
        input.audit,
        input.orders
      );
      unpaired.onlyDynamic[reason] = (unpaired.onlyDynamic[reason] ?? 0) + 1;
    }
  }

  // Means calculation
  const closedPairsCount = closedPairs.length;
  let means: PairMeans | null = null;
  let meansWithheld: string | null = null;

  if (closedPairsCount < PAIR_MIN_N) {
    means = null;
    meansWithheld = 'fewer than 100 closed pairs';
  } else {
    meansWithheld = null;
    // Leave out pairs whose sides differ
    const eligible = closedPairs.filter((cp) => cp.posStatic.side === cp.posDynamic.side);
    const n = eligible.length;

    if (n === 0) {
      // Never a fabricated zero: with no pair to average there is no mean.
      means = null;
      meansWithheld = 'no closed pair with matching sides';
    } else {
      let sumDiff = 0;
      let sumEntryPrice = 0;
      let sumExitPrice = 0;
      let sumCosts = 0;
      let sumResidual = 0;
      let sumHoldHours = 0;
      const diffs: number[] = [];

      const kindSums = new Map<EntryKind, { n: number; sumDiff: number }>();

      for (const cp of eligible) {
        const sideMultiplier = cp.posStatic.side === 'long' ? 1 : -1;
        const entryStatic = cp.posStatic.entryPrice;
        const entryDynamic = cp.posDynamic.entryPrice;
        const exitStatic = cp.posStatic.exitPrice!;
        const exitDynamic = cp.posDynamic.exitPrice!;
        const notionalStatic = cp.posStatic.qty * entryStatic;
        const notionalDynamic = cp.posDynamic.qty * entryDynamic;

        const pnlStatic = cp.posStatic.realisedPnl!;
        const pnlDynamic = cp.posDynamic.realisedPnl!;
        const feesFundingStatic = cp.posStatic.fees + cp.posStatic.funding;
        const feesFundingDynamic = cp.posDynamic.fees + cp.posDynamic.funding;

        const diff = pnlDynamic / notionalDynamic - pnlStatic / notionalStatic;
        const entryPrice = (sideMultiplier * (entryStatic - entryDynamic)) / entryStatic;
        const exitPrice = (sideMultiplier * (exitDynamic - exitStatic)) / entryStatic;
        const costs = -(feesFundingDynamic / notionalDynamic - feesFundingStatic / notionalStatic);
        const residual = diff - (entryPrice + exitPrice + costs);
        const holdHours =
          (cp.posDynamic.exitT! - cp.posDynamic.entryT - (cp.posStatic.exitT! - cp.posStatic.entryT)) / 3_600_000;

        sumDiff += diff;
        diffs.push(diff);
        sumEntryPrice += entryPrice;
        sumExitPrice += exitPrice;
        sumCosts += costs;
        sumResidual += residual;
        sumHoldHours += holdHours;

        const k = orderKind(cp.dynamicOrder);
        const currentKind = kindSums.get(k) ?? { n: 0, sumDiff: 0 };
        currentKind.n++;
        currentKind.sumDiff += diff;
        kindSums.set(k, currentKind);
      }

      const byDynamicEntry: PairMeans['byDynamicEntry'] = {};
      for (const [k, v] of kindSums) {
        if (v.n > 0) {
          byDynamicEntry[k] = {
            n: v.n,
            diff: v.sumDiff / v.n,
          };
        }
      }

      const meanDiff = sumDiff / n;
      const diffSd =
        n < 2 ? null : Math.sqrt(diffs.reduce((s, d) => s + (d - meanDiff) * (d - meanDiff), 0) / (n - 1));

      means = {
        n,
        diff: meanDiff,
        diffSd,
        entryPrice: sumEntryPrice / n,
        exitPrice: sumExitPrice / n,
        costs: sumCosts / n,
        residual: sumResidual / n,
        holdHours: sumHoldHours / n,
        byDynamicEntry,
      };
    }
  }

  return {
    staticBook: input.staticBook,
    dynamicBook: input.dynamicBook,
    entries: {
      static: staticEntries.size,
      dynamic: dynamicEntries.size,
    },
    dynamicEntryKinds,
    pairs: pairsCount,
    closedPairs: closedPairsCount,
    unpaired,
    exits,
    dynamicExitKinds,
    means,
    meansWithheld,
  };
}

/** The leveraged follower's own result on a pair's dynamic book, from its finished trades on one venue. */
export interface PairFollower {
  venue: LiveVenue;
  book: TraderBook;
  /** Finished trades of the book in the read. */
  trades: number;
  withResult: number;
  wins: number;
  losses: number;
  /** Summed net in USDT over the trades with a result, null when none has one. */
  net: number | null;
  /** Mean of the net as a % of margin over the trades that have it, null when none. */
  meanNetPctOfMargin: number | null;
  /**
   * What the read covered. The store lists finished trades of the venue (all books together, newest first) up
   * to `cap`, and the book and the span are filtered afterwards, so an older trade can be missing.
   */
  window: { finishedRead: number; cap: number; note: string };
}

/**
 * The follower block of a pair report: the dynamic book's finished follower trades (newest first, as read from
 * the store, optionally inside a span of creation times). It is shown whenever the venue holds follower rows of
 * that book, also for a book the follower no longer follows (t80d was followed before engine version 8). Null
 * with a reason when there are none. Descriptive money of the owner's own follower, never a return of a paper rule.
 */
export function pairFollower(input: {
  venue: LiveVenue;
  dynamicBook: TraderBook;
  finished: readonly LiveTradeRecord[];
  /** The most finished trades the store was asked for. */
  cap: number;
  fromMs?: number;
  toMs?: number;
}): { follower: PairFollower | null; followerReason: string | null } {
  const rows = input.finished.filter(
    (t) =>
      t.book === input.dynamicBook &&
      (input.fromMs === undefined || t.createdAt >= input.fromMs) &&
      (input.toMs === undefined || t.createdAt < input.toMs)
  );
  const finishedRead = input.finished.length;
  if (rows.length === 0) {
    // A read that hit its cap may have cut older trades of this book away: say so.
    const cut = finishedRead >= input.cap ? ` among the newest ${input.cap} finished trades` : '';
    return { follower: null, followerReason: `no follower trades of ${input.dynamicBook} on ${input.venue}${cut}` };
  }
  const b = summariseLive(rows).byBook[input.dynamicBook];
  return {
    follower: {
      venue: input.venue,
      book: input.dynamicBook,
      trades: b?.closed ?? 0,
      withResult: b?.withResult ?? 0,
      wins: b?.wins ?? 0,
      losses: b?.losses ?? 0,
      net: b?.net ?? null,
      meanNetPctOfMargin: b?.meanNetPctOfMargin ?? null,
      window: {
        finishedRead,
        cap: input.cap,
        note: `covers at most the newest ${input.cap} finished trades of the venue (all books together), so older trades are not counted`,
      },
    },
    followerReason: null,
  };
}
