/**
 * Test support of the leveraged follower: a store kept in memory and a simulated venue account.
 * Used by tests only. Nothing in the service imports this file.
 *
 * The simulated venue behaves as the demo venue did in the probe of 2026-11-21:
 *  - a market order fills at once at the touch, and its answer carries no average price
 *  - a reduce-only order on a flat coin is refused with -2022, one larger than the position is cut to it
 *  - a stop whose trigger is already passed is refused with -2021
 *  - a resting stop reads NEW and is in the open algo list, a triggered one reads FINISHED and names
 *    the order it created, a cancelled one reads CANCELED
 *  - a stop does NOT go away when its position closes
 *  - a cancel of a stop that is gone is refused with -2011
 *  - an unknown order and an unknown algo order read as null
 *  - algo order ids have 16 digits
 *  - leverage cannot be lowered on a held coin (-4161)
 */
import type { TraderBook, TraderPositionRecord } from '../types';
import type {
  FollowerStorePort,
  FollowerVenuePort,
  PaperPort,
  PortAlgoOrder,
  PortOrder,
  PortOrderPatch,
  PortOutcome,
  PortPosition,
  PortTrade,
  PortTradePatch,
  VenueSnapshot,
} from './ports';
import {
  LIVE_ACTIVE_PHASES,
  defaultLiveState,
  type LiveFinding,
  type LiveFlattenResult,
  type LiveState,
  type LiveHaltReason,
  type LiveOrderRecord,
  type LivePhase,
  type LiveTradeRecord,
  type LiveTradeResult,
  type LiveVenue,
} from './types';

/** An error of the simulated venue, carrying what the real client's errors say. */
export class FakeVenueError extends Error {
  readonly outcome: PortOutcome;
  readonly code: number | null;
  constructor(message: string, outcome: PortOutcome, code: number | null = null) {
    super(message);
    this.name = 'FakeVenueError';
    this.outcome = outcome;
    this.code = code;
  }
}

const OPEN_STATUSES = ['pending', 'unknown', 'working'];

/** The follower's rows, kept in memory, with the rules of the real stores. */
/**
 * The moves a trade may make, as the real store holds them (`LIVE_PHASE_MOVES` of `trade-store.ts`).
 * Kept as a copy so that this file needs no database model.
 */
export const FAKE_PHASE_MOVES: Readonly<Record<LivePhase, readonly LivePhase[]>> = {
  planned: ['entering', 'ended'],
  entering: ['open', 'ended'],
  open: ['protected', 'closing'],
  protected: ['open', 'closing'],
  closing: ['closed'],
  closed: [],
  ended: [],
};

export class FakeTradeStore implements FollowerStorePort {
  readonly orders = new Map<string, LiveOrderRecord>();
  readonly trades = new Map<string, LiveTradeRecord>();
  readonly halts: Array<{ venue: LiveVenue; reason: LiveHaltReason; now: number }> = [];
  closeSeqCounter = 0;
  /** How often each method was called. */
  readonly calls: Record<string, number> = {};

  private count(name: string): void {
    this.calls[name] = (this.calls[name] ?? 0) + 1;
  }
  private key(venue: LiveVenue, id: string): string {
    return `${venue}|${id}`;
  }

  /** Puts a trade row in the store (a test's starting state). */
  putTrade(trade: LiveTradeRecord): void {
    this.trades.set(this.key(trade.venue, trade.tradeId), { ...trade });
  }
  /** Puts an order row in the store (a test's starting state). */
  putOrder(order: LiveOrderRecord): void {
    this.orders.set(this.key(order.venue, order.clientId), { ...order });
  }
  trade(venue: LiveVenue, tradeId: string): LiveTradeRecord {
    const row = this.trades.get(this.key(venue, tradeId));
    if (!row) throw new Error(`no trade ${tradeId}`);
    return { ...row };
  }
  /** True when a halt was set, and its first reason. */
  get halted(): LiveHaltReason | null {
    return this.halts.length > 0 ? this.halts[0].reason : null;
  }

  async getLiveOrder(venue: LiveVenue, clientId: string): Promise<LiveOrderRecord | null> {
    this.count('getLiveOrder');
    const row = this.orders.get(this.key(venue, clientId));
    return row ? { ...row } : null;
  }

  async insertLiveOrder(rec: LiveOrderRecord): Promise<boolean> {
    this.count('insertLiveOrder');
    const k = this.key(rec.venue, rec.clientId);
    if (this.orders.has(k)) return false;
    if (rec.status !== 'pending' || rec.attempts !== 0 || rec.sentAt !== null || rec.claimedBy !== null) {
      throw new RangeError('an order row is inserted pending and unsent');
    }
    if (!(rec.qty > 0)) throw new RangeError('qty must be above 0');
    if (rec.kind === 'entry' && (rec.reduceOnly !== false || rec.triggerPrice !== null)) {
      throw new RangeError('an entry is not reduce-only and has no trigger');
    }
    if ((rec.kind === 'exit' || rec.kind === 'flatten') && (rec.reduceOnly !== true || rec.triggerPrice !== null)) {
      throw new RangeError('an exit is reduce-only and has no trigger');
    }
    if (rec.kind === 'stop' && (rec.reduceOnly !== true || !(typeof rec.triggerPrice === 'number' && rec.triggerPrice > 0))) {
      throw new RangeError('a stop is reduce-only and has a trigger');
    }
    this.orders.set(k, { ...rec });
    return true;
  }

  async listLiveOrdersOfTrade(venue: LiveVenue, tradeId: string): Promise<LiveOrderRecord[]> {
    this.count('listLiveOrdersOfTrade');
    return [...this.orders.values()]
      .filter((o) => o.venue === venue && o.tradeId === tradeId)
      .sort((a, b) => a.createdAt - b.createdAt)
      .map((o) => ({ ...o }));
  }

  private claimFree(row: LiveOrderRecord, owner: string, now: number, claimStaleMs: number): boolean {
    return row.claimedBy === null || row.claimedBy === owner || (row.claimedAt !== null && row.claimedAt < now - claimStaleMs);
  }

  async claimLiveSend(q: { venue: LiveVenue; clientId: string; owner: string; now: number; claimStaleMs: number }): Promise<LiveOrderRecord | null> {
    this.count('claimLiveSend');
    const row = this.orders.get(this.key(q.venue, q.clientId));
    if (!row || row.status !== 'pending' || row.sentAt !== null || row.attempts !== 0) return null;
    if (!this.claimFree(row, q.owner, q.now, q.claimStaleMs)) return null;
    Object.assign(row, { claimedBy: q.owner, claimedAt: q.now, sentAt: q.now, attempts: 1, updatedAt: q.now });
    return { ...row };
  }

  async releaseLiveSend(q: { venue: LiveVenue; clientId: string; owner: string; now: number; venueCode: number | null }): Promise<boolean> {
    this.count('releaseLiveSend');
    const row = this.orders.get(this.key(q.venue, q.clientId));
    if (!row || row.status !== 'pending' || row.claimedBy !== q.owner || row.attempts !== 1 || row.sentAt === null || row.venueOrderId !== null) {
      return false;
    }
    Object.assign(row, { sentAt: null, attempts: 0, reason: 'not_sent', venueCode: q.venueCode, claimedAt: q.now, updatedAt: q.now });
    return true;
  }

  async takeLiveOrder(q: { venue: LiveVenue; clientId: string; owner: string; now: number; claimStaleMs: number }): Promise<LiveOrderRecord | null> {
    this.count('takeLiveOrder');
    const row = this.orders.get(this.key(q.venue, q.clientId));
    if (!row || !OPEN_STATUSES.includes(row.status)) return null;
    if (!this.claimFree(row, q.owner, q.now, q.claimStaleMs)) return null;
    Object.assign(row, { claimedBy: q.owner, claimedAt: q.now, updatedAt: q.now });
    return { ...row };
  }

  async recordLiveOrderResult(q: { venue: LiveVenue; clientId: string; owner: string; now: number; patch: PortOrderPatch }): Promise<boolean> {
    this.count('recordLiveOrderResult');
    const row = this.orders.get(this.key(q.venue, q.clientId));
    const p = q.patch;
    if (Object.keys(p).length === 0) throw new RangeError('patch must not be empty');
    if (p.status === 'pending') throw new RangeError('a row never goes back to pending');
    if (!row || !OPEN_STATUSES.includes(row.status) || row.claimedBy !== q.owner) return false;
    // A row that was never sent can be given up and can be given no other outcome.
    if (p.status !== 'rejected' && row.sentAt === null) return false;
    if ((p.status === 'filled' || p.status === 'partial') && !(typeof p.executedQty === 'number' && p.executedQty > 0 && typeof p.avgPrice === 'number' && p.avgPrice > 0)) {
      throw new RangeError('a filled result needs a quantity and a price above 0');
    }
    for (const name of ['avgPrice', 'venueBid', 'venueAsk', 'venueT'] as const) {
      const value = p[name];
      if (value !== undefined && value !== null && !(value > 0)) throw new RangeError(`${name} must be above 0 or null`);
    }
    Object.assign(row, p, { claimedAt: q.now, updatedAt: q.now });
    return true;
  }

  async transitionLiveTrade(q: { venue: LiveVenue; tradeId: string; from: readonly LivePhase[]; patch: PortTradePatch; now: number }): Promise<LiveTradeRecord | null> {
    this.count('transitionLiveTrade');
    const p = q.patch;
    if (Object.keys(p).length === 0) throw new RangeError('patch must not be empty');
    if (p.phase === 'ended' && (p.endReason === undefined || p.endReason === null)) throw new RangeError('phase ended requires an endReason');
    if (p.phase !== 'ended' && p.endReason !== undefined && p.endReason !== null) throw new RangeError('endReason only with phase ended');
    if (p.phase === 'closed' && !(typeof p.closeSeq === 'number' && p.closeSeq > 0 && typeof p.flatAt === 'number')) {
      throw new RangeError('phase closed requires a closeSeq and a flatAt');
    }
    if (p.closeSeq !== undefined && p.closeSeq !== null && p.phase !== 'closed') throw new RangeError('closeSeq only with phase closed');
    if (q.from.length === 0) throw new RangeError('from must not be empty');
    for (const f of q.from) {
      if (f === 'closed' || f === 'ended') throw new RangeError(`a ${f} trade does not change`);
      if (p.phase !== undefined && f !== p.phase && !FAKE_PHASE_MOVES[f].includes(p.phase)) {
        throw new RangeError(`a trade does not move from ${f} to ${p.phase}`);
      }
    }
    if (p.phase !== 'closed' && (p.flatAt !== undefined || p.closeSeq !== undefined)) {
      throw new RangeError('flatAt and closeSeq are written only in the move into closed');
    }
    if (p.entry !== undefined && p.entry !== null && !(p.entry.qty > 0 && p.entry.avgPrice > 0)) {
      throw new RangeError('entry.qty and entry.avgPrice must be above 0');
    }
    if (p.stop !== undefined && p.stop !== null && p.stop.algoId !== null && !(Number.isSafeInteger(p.stop.algoId) && p.stop.algoId > 0)) {
      throw new RangeError('stop.algoId must be a whole number above 0 or null');
    }
    const row = this.trades.get(this.key(q.venue, q.tradeId));
    if (!row || !q.from.includes(row.phase)) return null;
    // A trade that holds a position can never be ended.
    if (p.phase === 'ended' && row.entry !== null) return null;
    if (p.phase === 'closed' && [...this.trades.values()].some((t) => t.venue === q.venue && t.closeSeq === p.closeSeq)) {
      throw new Error('E11000 duplicate key: closeSeq');
    }
    Object.assign(row, p, { updatedAt: q.now });
    // A trade that never traded gives the loss it meant to win back free again.
    if (p.phase === 'ended') row.recovery = null;
    if (p.phase !== undefined) row.active = LIVE_ACTIVE_PHASES.includes(p.phase);
    return { ...row };
  }

  async writeLiveTradeResult(q: { venue: LiveVenue; tradeId: string; result: LiveTradeResult; now: number }): Promise<boolean> {
    this.count('writeLiveTradeResult');
    const row = this.trades.get(this.key(q.venue, q.tradeId));
    const r = q.result;
    if (!(Math.abs(r.net - (r.pnl - r.commission + r.funding)) <= 1e-9)) {
      throw new RangeError('result.net must equal pnl - commission + funding');
    }
    if (!row || row.phase !== 'closed' || row.result !== null) return false;
    row.result = { ...q.result };
    row.updatedAt = q.now;
    return true;
  }

  async nextLiveCloseSeq(): Promise<number> {
    this.count('nextLiveCloseSeq');
    this.closeSeqCounter += 1;
    return this.closeSeqCounter;
  }

  async haltLive(q: { venue: LiveVenue; reason: LiveHaltReason; now: number }): Promise<boolean> {
    this.count('haltLive');
    const first = this.halts.length === 0;
    this.halts.push({ venue: q.venue, reason: q.reason, now: q.now });
    if (first) {
      Object.assign(this.state, { halted: true, haltReason: q.reason, haltedAt: q.now });
    }
    return first;
  }

  // ---- What a whole pass needs ----

  /** The state row. A test may change it directly (a flatten request, a halt). */
  state: LiveState = defaultLiveState('demo');
  /** Every reconcile outcome that was stored, in order. */
  readonly reconciles: Array<{ now: number; ok: boolean; findings: LiveFinding[] }> = [];

  async getLiveState(): Promise<LiveState> {
    this.count('getLiveState');
    return { ...this.state, closeSeqCounter: this.closeSeqCounter, lastFindings: [...this.state.lastFindings], nakedSymbols: [...this.state.nakedSymbols] };
  }

  async listActiveLiveTrades(venue: LiveVenue): Promise<LiveTradeRecord[]> {
    this.count('listActiveLiveTrades');
    return [...this.trades.values()]
      .filter((t) => t.venue === venue && t.active)
      .sort((a, b) => a.createdAt - b.createdAt)
      .map((t) => ({ ...t }));
  }

  async insertLiveTrade(rec: LiveTradeRecord): Promise<'inserted' | 'exists' | 'coin_taken' | 'recovery_taken'> {
    this.count('insertLiveTrade');
    if (rec.phase !== 'planned' && rec.phase !== 'ended') throw new RangeError('a trade row is inserted as planned or ended');
    if (rec.active !== (rec.phase === 'planned')) throw new RangeError('active must agree with the phase');
    if (rec.phase === 'ended' && rec.recovery !== null) throw new RangeError('an ended row carries no recovery');
    if (rec.phase === 'ended' && rec.endReason === null) throw new RangeError('an ended row needs an endReason');
    const rows = [...this.trades.values()].filter((t) => t.venue === rec.venue);
    if (rows.some((t) => t.tradeId === rec.tradeId)) return 'exists';
    if (rec.active && rows.some((t) => t.active && t.symbol === rec.symbol)) return 'coin_taken';
    if (rec.recovery !== null && rows.some((t) => t.recovery !== null && t.recovery.fromTradeId === rec.recovery!.fromTradeId)) {
      return 'recovery_taken';
    }
    this.trades.set(this.key(rec.venue, rec.tradeId), { ...rec });
    return 'inserted';
  }

  async existingLiveTradeIds(venue: LiveVenue, tradeIds: readonly string[]): Promise<string[]> {
    this.count('existingLiveTradeIds');
    return tradeIds.filter((id) => this.trades.has(this.key(venue, id)));
  }

  async listFinishedLiveTrades(venue: LiveVenue, limit: number): Promise<LiveTradeRecord[]> {
    this.count('listFinishedLiveTrades');
    return [...this.trades.values()]
      .filter((t) => t.venue === venue && t.closeSeq !== null)
      .sort((a, b) => (b.closeSeq as number) - (a.closeSeq as number))
      .slice(0, limit)
      .map((t) => ({ ...t }));
  }

  async listLiveTradesWithoutResult(venue: LiveVenue): Promise<LiveTradeRecord[]> {
    this.count('listLiveTradesWithoutResult');
    return [...this.trades.values()]
      .filter((t) => t.venue === venue && t.phase === 'closed' && t.result === null)
      .sort((a, b) => (a.flatAt ?? 0) - (b.flatAt ?? 0))
      .map((t) => ({ ...t }));
  }

  async listRecoveredTradeIds(venue: LiveVenue): Promise<string[]> {
    this.count('listRecoveredTradeIds');
    return [...this.trades.values()].filter((t) => t.venue === venue && t.recovery !== null).map((t) => t.recovery!.fromTradeId);
  }

  async countLiveEntriesSent(q: { venue: LiveVenue; fromMs: number; toMs: number }): Promise<number> {
    this.count('countLiveEntriesSent');
    return [...this.orders.values()].filter(
      (o) => o.venue === q.venue && o.kind === 'entry' && o.sentAt !== null && o.sentAt >= q.fromMs && o.sentAt < q.toMs
    ).length;
  }

  async recordLiveReconcile(q: { venue: LiveVenue; now: number; ok: boolean; findings: readonly LiveFinding[] }): Promise<void> {
    this.count('recordLiveReconcile');
    this.reconciles.push({ now: q.now, ok: q.ok, findings: q.findings.map((f) => ({ ...f })) });
    Object.assign(this.state, { lastReconcileAt: q.now, lastReconcileOk: q.ok, lastFindings: q.findings.map((f) => ({ ...f })) });
  }

  async setLiveNaked(q: { venue: LiveVenue; symbols: readonly string[]; now: number }): Promise<void> {
    this.count('setLiveNaked');
    this.state.nakedSymbols = [...new Set(q.symbols)].sort();
  }

  async markLiveFlattenHandled(q: { venue: LiveVenue; requestedAt: number; result: LiveFlattenResult; now: number }): Promise<boolean> {
    this.count('markLiveFlattenHandled');
    if (this.state.flattenRequestedAt !== q.requestedAt || this.state.flattenHandledAt !== null) return false;
    Object.assign(this.state, { flattenHandledAt: q.now, flattenResult: q.result });
    return true;
  }
}

/** The paper trader's positions, as a test sets them. */
export class FakePaper implements PaperPort {
  readonly positions = new Map<string, TraderPositionRecord>();
  readonly details = new Map<string, { signalBarT: number | null; reason: string | null }>();
  readonly calls: Record<string, number> = {};
  private count(name: string): void {
    this.calls[name] = (this.calls[name] ?? 0) + 1;
  }
  put(position: TraderPositionRecord, detail?: { signalBarT: number | null; reason: string | null }): void {
    this.positions.set(position.positionId, { ...position });
    if (detail) this.details.set(position.positionId, detail);
  }
  /** Closes a paper position (any exit path of the paper trader). */
  close(positionId: string, exitT: number, exitPrice: number, exitReason = 'time stop'): void {
    const row = this.positions.get(positionId);
    if (!row) throw new Error(`no paper position ${positionId}`);
    Object.assign(row, { status: 'closed', exitT, exitPrice, exitReason });
  }
  async listPositionsEnteredSince(books: readonly TraderBook[], sinceMs: number): Promise<TraderPositionRecord[]> {
    this.count('listPositionsEnteredSince');
    return [...this.positions.values()]
      .filter((p) => books.includes(p.book) && p.entryT >= sinceMs)
      .sort((a, b) => a.entryT - b.entryT)
      .map((p) => ({ ...p }));
  }
  async getPosition(positionId: string): Promise<TraderPositionRecord | null> {
    this.count('getPosition');
    const row = this.positions.get(positionId);
    return row ? { ...row } : null;
  }
  async entryDetail(position: TraderPositionRecord): Promise<{ signalBarT: number | null; reason: string | null }> {
    this.count('entryDetail');
    return this.details.get(position.positionId) ?? { signalBarT: null, reason: null };
  }
}

interface SimOrder extends PortOrder {
  /** The average price the order query reports (the answer of the order itself carries 0). */
  realAvgPrice: number;
}

/** One simulated venue account. Prices move only when a test calls `setQuote`. */
export class FakeTradeVenue implements FollowerVenuePort {
  readonly venue: LiveVenue;
  /** Taker commission as a fraction of the notional. */
  feeRate = 0.0004;
  private readonly quotes = new Map<string, { bid: number; ask: number }>();
  private readonly positions = new Map<string, { qty: number; entryPrice: number; leverage: number }>();
  private readonly config = new Map<string, { marginType: string; leverage: number }>();
  private readonly orders = new Map<string, SimOrder>();
  private readonly algos: PortAlgoOrder[] = [];
  private readonly fills: PortTrade[] = [];
  private readonly forced: Array<{ orderId: number; symbol: string; time: number; autoCloseType: string; executedQty: number }> = [];
  private readonly funding: Array<{ symbol: string; income: number; time: number }> = [];
  private readonly failures = new Map<string, unknown[]>();
  private readonly algoLag = new Set<string>();
  private readonly laggedTriggered = new Map<number, number>();
  private nextOrderId = 3547374562;
  private nextAlgoId = 1000000296245676;
  private nextFillId = 189228088;
  /** The simulated venue's clock, in ms. A test moves it. */
  time = 1_000_000;
  /** Every call, in order: `[method, argument]`. */
  readonly calls: Array<[string, unknown]> = [];

  constructor(venue: LiveVenue = 'demo') {
    this.venue = venue;
  }

  // ---- A test's controls ----

  /** Sets the touch of a coin and triggers every resting stop the new touch reaches. */
  setQuote(symbol: string, bid: number, ask: number): void {
    this.quotes.set(symbol, { bid, ask });
    for (const algo of this.algos) {
      if (algo.symbol !== symbol || algo.algoStatus !== 'NEW' || this.laggedTriggered.has(algo.algoId)) continue;
      const hit = algo.side === 'SELL' ? bid <= algo.triggerPrice : ask >= algo.triggerPrice;
      if (hit) this.trigger(algo);
    }
  }
  /** The next call of `method` throws `error` (queued: several calls can be made to fail in turn). */
  failNext(method: string, error: unknown): void {
    const queue = this.failures.get(method) ?? [];
    queue.push(error);
    this.failures.set(method, queue);
  }
  /** Marks an algo so its next trigger fills as usual but the venue keeps reporting it NEW until `endAlgoLag` (the lag of 2026-11-27: the position read flat about 2 s before the fired stop read FINISHED). */
  lagAlgoFinish(clientAlgoId: string): void {
    this.algoLag.add(clientAlgoId);
  }
  /** Lets an algo marked by `lagAlgoFinish` report the status it really reached. */
  endAlgoLag(clientAlgoId: string): void {
    this.algoLag.delete(clientAlgoId);
    const algo = this.algos.find((a) => a.clientAlgoId === clientAlgoId);
    if (algo && this.laggedTriggered.has(algo.algoId)) {
      algo.algoStatus = 'FINISHED';
      algo.actualOrderId = this.laggedTriggered.get(algo.algoId) ?? null;
      this.laggedTriggered.delete(algo.algoId);
    }
  }
  /** Adds a funding payment of a coin (signed: above 0 was received). */
  addFunding(symbol: string, income: number, time: number): void {
    this.funding.push({ symbol, income, time });
  }
  /** Liquidates a coin's position at a price: the position is gone and a forced order is recorded. */
  liquidate(symbol: string, price: number): void {
    const pos = this.positions.get(symbol);
    if (!pos || pos.qty === 0) return;
    const side = pos.qty > 0 ? 'SELL' : 'BUY';
    const orderId = this.fill(symbol, side, Math.abs(pos.qty), price, `autoclose-${this.nextOrderId}`, true);
    this.forced.push({ orderId, symbol, time: this.time, autoCloseType: 'LIQUIDATION', executedQty: Math.abs(pos.qty) });
  }
  /** Puts a position on the account that no order of the follower made (someone else's, for a test). */
  seedPosition(symbol: string, qty: number, entryPrice: number, leverage = 20): void {
    this.positions.set(symbol, { qty, entryPrice, leverage });
  }
  /** Puts a stop on the account that the follower did not place. */
  seedAlgo(algo: Partial<PortAlgoOrder> & { symbol: string; clientAlgoId: string }): void {
    this.algos.push({
      algoId: this.nextAlgoId++,
      side: 'SELL',
      type: 'STOP_MARKET',
      algoStatus: 'NEW',
      triggerPrice: 1,
      quantity: 1,
      reduceOnly: true,
      closePosition: false,
      workingType: 'CONTRACT_PRICE',
      actualOrderId: null,
      ...algo,
    });
  }
  /** The signed quantity the account holds on a coin. */
  positionOf(symbol: string): number {
    return this.positions.get(symbol)?.qty ?? 0;
  }
  /** Every algo order the account ever had on a coin, in the state it has now. */
  algosOf(symbol: string): PortAlgoOrder[] {
    return this.algos.filter((a) => a.symbol === symbol).map((a) => ({ ...a }));
  }
  /** How often a method was called. */
  callCount(method: string): number {
    return this.calls.filter(([name]) => name === method).length;
  }
  /** What the venue holds now, as the follower reads it at the start of a tick. */
  snapshot(): VenueSnapshot {
    const positions: PortPosition[] = [];
    for (const [symbol, pos] of this.positions) {
      if (pos.qty === 0) continue;
      positions.push({ symbol, positionAmt: pos.qty, entryPrice: pos.entryPrice, liquidationPrice: this.liquidationPrice(pos) });
    }
    return {
      t: this.time,
      readT: this.time,
      positions,
      openOrders: [],
      algoOrders: this.algos.filter((a) => a.algoStatus === 'NEW').map((a) => ({ ...a })),
    };
  }

  // ---- Internals ----

  private liquidationPrice(pos: { qty: number; entryPrice: number; leverage: number }): number {
    const mmr = 0.005;
    return pos.qty > 0 ? (pos.entryPrice * (1 - 1 / pos.leverage)) / (1 - mmr) : (pos.entryPrice * (1 + 1 / pos.leverage)) / (1 + mmr);
  }
  private enter(method: string, arg: unknown): void {
    this.calls.push([method, arg]);
    const queue = this.failures.get(method);
    if (queue && queue.length > 0) {
      throw queue.shift();
    }
  }
  private quote(symbol: string): { bid: number; ask: number } {
    const q = this.quotes.get(symbol);
    if (!q) throw new FakeVenueError(`no quote for ${symbol}`, 'unknown');
    return q;
  }
  /** Applies a fill to the position and records the order and the fill. Returns the order id. */
  private fill(symbol: string, side: 'BUY' | 'SELL', qty: number, price: number, clientOrderId: string, reduceOnly: boolean): number {
    const pos = this.positions.get(symbol) ?? { qty: 0, entryPrice: 0, leverage: this.config.get(symbol)?.leverage ?? 20 };
    const signed = side === 'BUY' ? qty : -qty;
    let realizedPnl = 0;
    if (pos.qty !== 0 && Math.sign(pos.qty) !== Math.sign(signed)) {
      const closed = Math.min(Math.abs(pos.qty), qty);
      realizedPnl = (price - pos.entryPrice) * closed * Math.sign(pos.qty);
    } else {
      pos.entryPrice = pos.qty === 0 ? price : (pos.entryPrice * Math.abs(pos.qty) + price * qty) / (Math.abs(pos.qty) + qty);
      pos.leverage = this.config.get(symbol)?.leverage ?? pos.leverage;
    }
    pos.qty = Number((pos.qty + signed).toFixed(8));
    this.positions.set(symbol, pos);
    const orderId = this.nextOrderId++;
    this.orders.set(clientOrderId, {
      orderId,
      clientOrderId,
      symbol,
      status: 'FILLED',
      side,
      origQty: qty,
      executedQty: qty,
      avgPrice: 0,
      realAvgPrice: price,
      reduceOnly,
      updateTime: this.time,
    });
    this.fills.push({
      id: this.nextFillId++,
      orderId,
      symbol,
      side,
      price,
      qty,
      realizedPnl,
      commission: price * qty * this.feeRate,
      commissionAsset: 'USDT',
      time: this.time,
    });
    return orderId;
  }
  private trigger(algo: PortAlgoOrder): void {
    const held = Math.abs(this.positionOf(algo.symbol));
    const closing = algo.side === 'SELL' ? this.positionOf(algo.symbol) > 0 : this.positionOf(algo.symbol) < 0;
    let actualOrderId: number;
    if (held > 0 && closing) {
      const q = this.quote(algo.symbol);
      const price = algo.side === 'SELL' ? q.bid : q.ask;
      actualOrderId = this.fill(algo.symbol, algo.side as 'BUY' | 'SELL', Math.min(held, algo.quantity), price, `algo-${algo.algoId}`, true);
    } else {
      // A reduce-only stop that triggers on a flat coin creates an order that fills nothing.
      actualOrderId = this.nextOrderId++;
    }
    if (this.algoLag.has(algo.clientAlgoId)) {
      // Still reports NEW, so it carries no actualOrderId yet; `endAlgoLag` fills it in.
      this.laggedTriggered.set(algo.algoId, actualOrderId);
    } else {
      algo.algoStatus = 'FINISHED';
      algo.actualOrderId = actualOrderId;
    }
  }

  // ---- The venue port ----

  /** USDT the account can still put up as margin. A test sets it. */
  availableBalance = 100;
  /** Regular open orders a test put on the account (the follower itself places none that rest). */
  readonly openOrders: Array<{ symbol: string; clientOrderId: string }> = [];

  async readSnapshot(): Promise<VenueSnapshot> {
    this.enter('readSnapshot', null);
    return { ...this.snapshot(), openOrders: this.openOrders.map((o) => ({ ...o })) };
  }

  async readBalance(): Promise<{ availableBalance: number; marginInUse: number }> {
    this.enter('readBalance', null);
    let marginInUse = 0;
    for (const pos of this.positions.values()) {
      marginInUse += (Math.abs(pos.qty) * pos.entryPrice) / pos.leverage;
    }
    return { availableBalance: this.availableBalance, marginInUse };
  }

  async cancelOpenOrders(symbol: string): Promise<void> {
    this.enter('cancelOpenOrders', symbol);
    for (let i = this.openOrders.length - 1; i >= 0; i--) {
      if (this.openOrders[i].symbol === symbol) this.openOrders.splice(i, 1);
    }
  }

  outcomeOf(err: unknown): PortOutcome {
    return err instanceof FakeVenueError ? err.outcome : 'unknown';
  }
  codeOf(err: unknown): number | null {
    return err instanceof FakeVenueError ? err.code : null;
  }

  async bookTicker(symbol: string): Promise<{ bid: number; ask: number; time: number }> {
    this.enter('bookTicker', symbol);
    return { ...this.quote(symbol), time: this.time };
  }

  async orderByClientId(symbol: string, clientOrderId: string): Promise<PortOrder | null> {
    this.enter('orderByClientId', { symbol, clientOrderId });
    const order = this.orders.get(clientOrderId);
    if (!order || order.symbol !== symbol) return null;
    const { realAvgPrice, ...rest } = order;
    return { ...rest, avgPrice: realAvgPrice };
  }

  async algoOrderByClientId(clientAlgoId: string): Promise<PortAlgoOrder | null> {
    this.enter('algoOrderByClientId', clientAlgoId);
    const algo = this.algos.find((a) => a.clientAlgoId === clientAlgoId);
    return algo ? { ...algo } : null;
  }

  async userTrades(q: { symbol: string; orderId?: number; startTime?: number; endTime?: number }): Promise<PortTrade[]> {
    this.enter('userTrades', q);
    return this.fills
      .filter((f) => f.symbol === q.symbol)
      .filter((f) => q.orderId === undefined || f.orderId === q.orderId)
      .filter((f) => q.startTime === undefined || f.time >= q.startTime)
      .filter((f) => q.endTime === undefined || f.time <= q.endTime)
      .map((f) => ({ ...f }));
  }

  async marketOrder(args: { symbol: string; side: 'BUY' | 'SELL'; quantity: number; reduceOnly: boolean; clientOrderId: string }): Promise<PortOrder> {
    this.enter('marketOrder', args);
    const q = this.quote(args.symbol);
    const held = this.positionOf(args.symbol);
    let qty = args.quantity;
    if (args.reduceOnly) {
      const closing = args.side === 'SELL' ? held > 0 : held < 0;
      if (!closing) throw new FakeVenueError('ReduceOnly Order is rejected.', 'refused', -2022);
      qty = Math.min(qty, Math.abs(held));
    }
    this.fill(args.symbol, args.side, qty, args.side === 'BUY' ? q.ask : q.bid, args.clientOrderId, args.reduceOnly);
    const { realAvgPrice: _real, ...answer } = this.orders.get(args.clientOrderId) as SimOrder;
    void _real;
    return answer;
  }

  async stopMarketOrder(args: { symbol: string; side: 'BUY' | 'SELL'; triggerPrice: number; quantity: number; clientAlgoId: string }): Promise<{ algoId: number; clientAlgoId: string }> {
    this.enter('stopMarketOrder', args);
    const q = this.quote(args.symbol);
    const through = args.side === 'SELL' ? args.triggerPrice >= q.bid : args.triggerPrice <= q.ask;
    if (through) throw new FakeVenueError('Order would immediately trigger.', 'refused', -2021);
    const algoId = this.nextAlgoId++;
    this.algos.push({
      algoId,
      clientAlgoId: args.clientAlgoId,
      symbol: args.symbol,
      side: args.side,
      type: 'STOP_MARKET',
      algoStatus: 'NEW',
      triggerPrice: args.triggerPrice,
      quantity: args.quantity,
      reduceOnly: true,
      closePosition: false,
      workingType: 'CONTRACT_PRICE',
      actualOrderId: null,
    });
    return { algoId, clientAlgoId: args.clientAlgoId };
  }

  async cancelAlgoOrder(args: { symbol: string; algoId: number }): Promise<void> {
    this.enter('cancelAlgoOrder', args);
    const algo = this.algos.find((a) => a.algoId === args.algoId && a.symbol === args.symbol);
    if (!algo || algo.algoStatus !== 'NEW') throw new FakeVenueError('Unknown order sent.', 'refused', -2011);
    algo.algoStatus = 'CANCELED';
  }

  async setIsolatedMargin(symbol: string): Promise<'set' | 'unchanged'> {
    this.enter('setIsolatedMargin', symbol);
    const current = this.config.get(symbol) ?? { marginType: 'CROSSED', leverage: 20 };
    if (current.marginType === 'ISOLATED') return 'unchanged';
    this.config.set(symbol, { ...current, marginType: 'ISOLATED' });
    return 'set';
  }

  async setLeverage(symbol: string, leverage: number): Promise<{ leverage: number; maxNotionalValue: number | null }> {
    this.enter('setLeverage', { symbol, leverage });
    const current = this.config.get(symbol) ?? { marginType: 'CROSSED', leverage: 20 };
    if (this.positionOf(symbol) !== 0 && leverage < current.leverage) {
      throw new FakeVenueError('Leverage reduction is not supported in Isolated Margin Mode with open positions.', 'refused', -4161);
    }
    this.config.set(symbol, { ...current, leverage });
    return { leverage, maxNotionalValue: 1_000_000 };
  }

  async symbolConfig(symbol: string): Promise<{ symbol: string; marginType: string; leverage: number; maxNotionalValue: number | null } | null> {
    this.enter('symbolConfig', symbol);
    const current = this.config.get(symbol) ?? { marginType: 'CROSSED', leverage: 20 };
    return { symbol, ...current, maxNotionalValue: 1_000_000 };
  }

  async forceOrders(q: { symbol: string; startTime: number }): Promise<Array<{ orderId: number; time: number; autoCloseType: string; executedQty: number }>> {
    this.enter('forceOrders', q);
    return this.forced
      .filter((f) => f.symbol === q.symbol && f.time >= q.startTime)
      .map((f) => ({ orderId: f.orderId, time: f.time, autoCloseType: f.autoCloseType, executedQty: f.executedQty }));
  }

  async fundingIncome(q: { symbol: string; startTime: number; endTime: number }): Promise<Array<{ income: number; time: number }>> {
    this.enter('fundingIncome', q);
    return this.funding
      .filter((f) => f.symbol === q.symbol && f.time >= q.startTime && f.time <= q.endTime)
      .map((f) => ({ income: f.income, time: f.time }));
  }
}
