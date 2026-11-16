import {
  DemoExecutionError,
  type DemoOrderResult,
  type DemoPosition,
  type DemoUserTrade,
  type DemoVenueFilter,
} from '@/lib/execution/binance-demo';
import type { TraderAuditRecord, TraderFillRecord, TraderOrderRecord } from '../types';
import {
  classifyVenueOrder,
  demoClientOrderId,
  planDemoOrder,
  reconcileDemo,
  utcDayStart,
} from './plan';
import type { DemoResultPatch } from './store';
import {
  DEMO_BOOK,
  DEMO_CALLER,
  DEMO_FINAL_STATUSES,
  type DemoConfig,
  type DemoMismatch,
  type TraderDemoOrderRecord,
  type TraderDemoState,
} from './types';

/** The venue calls the follower uses. BinanceDemoClient satisfies it. */
export interface FollowerVenue {
  marketOrder(args: {
    symbol: string;
    side: 'BUY' | 'SELL';
    quantity: number;
    reduceOnly?: boolean;
    newClientOrderId?: string;
  }): Promise<DemoOrderResult>;
  orderByClientId(symbol: string, clientOrderId: string): Promise<DemoOrderResult | null>;
  openOrders(): Promise<DemoOrderResult[]>;
  openAlgoOrders(): Promise<unknown[]>;
  openPositions(): Promise<DemoPosition[]>;
  orderTrades(symbol: string, orderId: number): Promise<DemoUserTrade[]>;
  bookTicker(symbol: string): Promise<{ bid: number; ask: number; time: number }>;
}

/** The store calls the follower uses. The demo store and three reads of the paper store satisfy it. */
export interface FollowerStore {
  /** Filled paper orders of DEMO_BOOK created at or after fromMs, in any order. */
  listPaperOrders(q: { fromMs: number }): Promise<TraderOrderRecord[]>;
  /** The paper fill of a paper order, or null. */
  getPaperFill(orderId: string): Promise<TraderFillRecord | null>;
  /** The symbols in which DEMO_BOOK holds an open paper position now. */
  listPaperOpenSymbols(): Promise<string[]>;
  insertDemoOrder: typeof import('./store').insertDemoOrder;
  getDemoOrdersByPaperIds: typeof import('./store').getDemoOrdersByPaperIds;
  findDemoEntry: typeof import('./store').findDemoEntry;
  listOpenDemoOrders: typeof import('./store').listOpenDemoOrders;
  claimDemoSend: typeof import('./store').claimDemoSend;
  recordDemoResult: typeof import('./store').recordDemoResult;
  setDemoCommission: typeof import('./store').setDemoCommission;
  listDemoOrdersMissingCommission: typeof import('./store').listDemoOrdersMissingCommission;
  sumDemoPositions: typeof import('./store').sumDemoPositions;
  countDemoSends: typeof import('./store').countDemoSends;
  getDemoState: typeof import('./store').getDemoState;
  demoHeartbeat: typeof import('./store').demoHeartbeat;
  haltDemo: typeof import('./store').haltDemo;
  recordDemoReconcile: typeof import('./store').recordDemoReconcile;
  appendAudit(row: TraderAuditRecord): Promise<void>;
}

export interface FollowerConfig extends DemoConfig {
  /** False is a dry run: rows are written as skipped 'disabled', nothing is sent, a mismatch is recorded but does not halt. */
  enabled: boolean;
  /** A claim older than this may be taken by another follower instance. */
  claimStaleMs: number;
  /** No reconcile within this long after a send, and a mismatch must be seen twice this far apart before it halts. */
  settleMs: number;
  /**
   * An order is sent only while the tick is younger than this. The row's `sentAt` is the tick's
   * time, and "the venue does not know the order" is trusted `retryBackoffMs` after it, so the real
   * send must not drift far from the tick's time.
   */
  maxSendDelayMs: number;
  /** The follower halts when its rows hold a position this long while the paper book holds none in that coin. */
  orphanHaltMs: number;
}

export interface FollowerDeps {
  venue: FollowerVenue;
  store: FollowerStore;
  /** The DEMO venue's filters by symbol, as last read by the service. */
  filters: () => ReadonlyMap<string, DemoVenueFilter>;
  /** Matches /^[A-Za-z0-9-]{8,64}$/. */
  instanceId: string;
  engineVersion: number;
  /** A clock that only moves forward, in ms (performance.now in the service). Used to age a tick. */
  monotonicMs: () => number;
  log: (event: string, data?: Record<string, unknown>) => void;
}

const INSTANCE_ID_PATTERN = /^[A-Za-z0-9-]{8,64}$/;

/**
 * Venue codes after which an order may exist although the call failed: an unknown error, a
 * disconnect, an unexpected response, a backend timeout, an overload, and -4116 (the client order
 * id is already in use, so an order with it is on the venue).
 */
const OUTCOME_UNKNOWN_CODES: readonly number[] = [-1000, -1001, -1006, -1007, -1008, -4116];

/** Without an ok reconcile for this many reconcile periods the gate closes again. */
const GATE_MAX_AGE_PERIODS = 5;

const MAX_REMEMBERED_SKIPS = 5_000;

/** Pure helper: true only for a DemoExecutionError that says for certain that no order exists. */
export function isDefiniteRefusal(err: unknown): boolean {
  if (!(err instanceof DemoExecutionError)) {
    return false;
  }
  if (err.status < 400 || err.status > 499 || err.status === 408) {
    return false;
  }
  // A code that is missing or is not a whole number says nothing about the order.
  if (typeof err.code !== 'number' || !Number.isInteger(err.code)) {
    return false;
  }
  if (OUTCOME_UNKNOWN_CODES.includes(err.code)) {
    return false;
  }
  return true;
}

/** An error's message, cut short: a venue message is foreign text and goes into a log line. */
function errText(err: unknown): string {
  return (err instanceof Error ? err.message : String(err)).slice(0, 300);
}

export class DemoFollower {
  private readonly config: FollowerConfig;
  private readonly deps: FollowerDeps;

  private lastHeartbeat: number | null = null;
  private lastReconcileAt: number | null = null;
  private lastOkReconcileAt: number | null = null;
  private lastFailedReconcileAt: number | null = null;
  private lastSendAt: number | null = null;
  private recheckDueAt: number | null = null;
  private hasCompletedOkReconcile = false;
  private haltCalled = false;
  /** `changedAt` of the state at the last tick. undefined before the first tick. */
  private lastSeenChangedAt: number | null | undefined = undefined;
  private tickStartMono = 0;
  private lastOrphanCheckAt: number | null = null;
  private readonly orphanSince = new Map<string, number>();
  private readonly skippedOrderIds = new Set<string>();

  constructor(config: FollowerConfig, deps: FollowerDeps) {
    const positiveFields: Array<[string, number]> = [
      ['claimStaleMs', config.claimStaleMs],
      ['settleMs', config.settleMs],
      ['maxSendDelayMs', config.maxSendDelayMs],
      ['orphanHaltMs', config.orphanHaltMs],
      ['maxEntryLagMs', config.maxEntryLagMs],
      ['lookbackMs', config.lookbackMs],
      ['reconcileEveryMs', config.reconcileEveryMs],
      ['heartbeatEveryMs', config.heartbeatEveryMs],
      ['retryBackoffMs', config.retryBackoffMs],
    ];

    for (const [name, val] of positiveFields) {
      if (typeof val !== 'number' || !Number.isFinite(val) || val <= 0) {
        throw new RangeError(`${name} must be a finite number above 0`);
      }
    }

    if (
      typeof config.maxAttempts !== 'number' ||
      !Number.isInteger(config.maxAttempts) ||
      config.maxAttempts < 1
    ) {
      throw new RangeError('maxAttempts must be a whole number of at least 1');
    }

    if (
      typeof deps.instanceId !== 'string' ||
      !INSTANCE_ID_PATTERN.test(deps.instanceId)
    ) {
      throw new RangeError('instanceId must match /^[A-Za-z0-9-]{8,64}$/');
    }

    if (typeof deps.monotonicMs !== 'function') {
      throw new RangeError('monotonicMs must be a function');
    }

    this.config = config;
    this.deps = deps;
  }

  /** After this, no new ENTRY is planned before a fresh reconcile has passed. */
  private closeGate(): void {
    this.hasCompletedOkReconcile = false;
    this.recheckDueAt = null;
  }

  private resetOrphanClock(): void {
    this.orphanSince.clear();
    this.lastOrphanCheckAt = null;
  }

  private async halt(reason: string, now: number, mismatches?: DemoMismatch[]): Promise<boolean> {
    // Set before the write: when the write throws, this tick still stops.
    this.haltCalled = true;
    this.closeGate();
    const changed = await this.deps.store.haltDemo({ reason, now, mismatches });
    if (changed) {
      await this.deps.store.appendAudit({
        t: now,
        kind: 'demo_halt',
        caller: DEMO_CALLER,
        engineVersion: this.deps.engineVersion,
        book: DEMO_BOOK,
        symbol: null,
        detail: { reason, mismatches: mismatches ?? [] },
      });
      this.deps.log('demo_halt', { reason, mismatches: mismatches ?? [] });
    }
    return changed;
  }

  /**
   * Reads the state again right before a send. A halt written since the tick began (an operator,
   * another instance) stops this tick: true means "do not send".
   */
  private async haltedMeanwhile(): Promise<boolean> {
    const state = await this.deps.store.getDemoState();
    if (state.halted) {
      this.haltCalled = true;
      this.closeGate();
      return true;
    }
    return false;
  }

  /** True while an order may still be sent in this tick. */
  private tickIsYoung(): boolean {
    const age = this.deps.monotonicMs() - this.tickStartMono;
    return Number.isFinite(age) && age >= 0 && age <= this.config.maxSendDelayMs;
  }

  private rememberSkip(orderId: string): boolean {
    if (this.skippedOrderIds.has(orderId)) return false;
    if (this.skippedOrderIds.size >= MAX_REMEMBERED_SKIPS) this.skippedOrderIds.clear();
    this.skippedOrderIds.add(orderId);
    return true;
  }

  private async recordResultDirect(
    row: TraderDemoOrderRecord,
    patch: DemoResultPatch,
    now: number
  ): Promise<boolean> {
    const recorded = await this.deps.store.recordDemoResult({
      paperOrderId: row.paperOrderId,
      owner: this.deps.instanceId,
      now,
      patch,
    });

    if (!recorded) {
      this.deps.log('demo_venue_error', { error: 'result not recorded' });
      return false;
    }

    if (patch.status && DEMO_FINAL_STATUSES.includes(patch.status)) {
      const finalDetail = {
        paperOrderId: row.paperOrderId,
        clientOrderId: row.clientOrderId,
        role: row.role,
        side: row.side,
        qty: row.qty,
        status: patch.status,
        reason: patch.reason ?? row.reason ?? null,
        venueCode: patch.venueCode ?? row.venueCode ?? null,
        executedQty: patch.executedQty ?? row.executedQty ?? null,
        avgPrice: patch.avgPrice ?? row.avgPrice ?? null,
      };

      await this.deps.store.appendAudit({
        t: now,
        kind: 'demo_order',
        caller: DEMO_CALLER,
        engineVersion: this.deps.engineVersion,
        book: DEMO_BOOK,
        symbol: row.symbol,
        detail: finalDetail,
      });

      this.deps.log('demo_order', {
        ...finalDetail,
        symbol: row.symbol,
      });
    }

    return true;
  }

  private async recordResultWithClaimIfNeeded(
    row: TraderDemoOrderRecord,
    patch: DemoResultPatch,
    now: number
  ): Promise<boolean> {
    if (row.claimedBy !== this.deps.instanceId) {
      const claimed = await this.deps.store.claimDemoSend({
        paperOrderId: row.paperOrderId,
        owner: this.deps.instanceId,
        now,
        claimStaleMs: this.config.claimStaleMs,
        expectedAttempts: row.attempts,
      });
      if (claimed === null) {
        return false;
      }
    }
    return this.recordResultDirect(row, patch, now);
  }

  private async recordOutcome(
    row: TraderDemoOrderRecord,
    o: DemoOrderResult,
    status: TraderDemoOrderRecord['status'],
    reason: string | null,
    touch: { bid: number; ask: number; time: number } | null,
    now: number
  ): Promise<boolean> {
    const patch: DemoResultPatch = {
      status,
      reason: reason ?? undefined,
      venueOrderId: o.orderId,
      venueStatus: o.status,
      executedQty: o.executedQty,
      avgPrice: o.avgPrice > 0 ? o.avgPrice : null,
      venueT: o.updateTime > 0 ? o.updateTime : null,
      ...(touch ? { venueBid: touch.bid, venueAsk: touch.ask } : {}),
    };
    return this.recordResultWithClaimIfNeeded(row, patch, now);
  }

  /**
   * An exit the venue accepted and ended without a fill. It is NOT sent again: a second order under
   * the same client order id would make every later query ambiguous (the venue accepts the
   * duplicate). The row ends rejected and the follower halts for the operator.
   */
  private async endExitWithoutFill(
    row: TraderDemoOrderRecord,
    o: DemoOrderResult,
    reason: string | null,
    touch: { bid: number; ask: number; time: number } | null,
    now: number
  ): Promise<void> {
    await this.recordOutcome(row, o, 'rejected', reason ?? 'no_fill', touch, now);
    await this.halt('exit_failed', now);
  }

  /** Sends a row this instance has claimed. True when the follower halted. */
  private async send(row: TraderDemoOrderRecord, now: number): Promise<boolean> {
    if (row.qty === null || !Number.isFinite(row.qty) || row.qty <= 0) {
      await this.recordResultDirect(row, { status: 'rejected', reason: 'gave_up' }, now);
      if (row.role === 'exit') {
        await this.halt('exit_failed', now);
        return true;
      }
      return false;
    }

    let touch: { bid: number; ask: number; time: number } | null = null;
    try {
      touch = await this.deps.venue.bookTicker(row.symbol);
    } catch {
      touch = null;
    }

    // The claim stamped `sentAt` with the tick's time. A tick that has grown old must not send:
    // the row stays claimed and is asked about, then retried or ended, after the backoff.
    if (!this.tickIsYoung()) {
      this.deps.log('demo_send_abandoned', {
        paperOrderId: row.paperOrderId,
        clientOrderId: row.clientOrderId,
        symbol: row.symbol,
      });
      return false;
    }

    this.lastSendAt = now;

    let result: DemoOrderResult;
    try {
      result = await this.deps.venue.marketOrder({
        symbol: row.symbol,
        side: (row.side === 'buy' ? 'BUY' : 'SELL') as 'BUY' | 'SELL',
        quantity: row.qty,
        ...(row.reduceOnly ? { reduceOnly: true } : {}),
        newClientOrderId: row.clientOrderId,
      });
      this.deps.log('demo_send', {
        paperOrderId: row.paperOrderId,
        clientOrderId: row.clientOrderId,
        symbol: row.symbol,
        side: row.side,
        qty: row.qty,
      });
    } catch (err: unknown) {
      if (isDefiniteRefusal(err)) {
        const code = (err as DemoExecutionError).code;
        if (row.role === 'entry') {
          await this.recordResultDirect(
            row,
            {
              status: 'rejected',
              reason: 'venue_refused',
              venueCode: code,
              ...(touch ? { venueBid: touch.bid, venueAsk: touch.ask } : {}),
            },
            now
          );
        } else {
          // No order exists on the venue, so the same client order id may be used again.
          await this.recordResultDirect(
            row,
            {
              venueCode: code,
              ...(touch ? { venueBid: touch.bid, venueAsk: touch.ask } : {}),
            },
            now
          );
        }
      } else {
        await this.recordResultDirect(
          row,
          {
            status: 'unknown',
            ...(touch ? { venueBid: touch.bid, venueAsk: touch.ask } : {}),
          },
          now
        );
        this.deps.log('demo_unknown', {
          paperOrderId: row.paperOrderId,
          clientOrderId: row.clientOrderId,
          symbol: row.symbol,
          error: errText(err),
        });
      }
      return false;
    }

    const recordUnknown = async (): Promise<void> => {
      await this.recordResultDirect(
        row,
        {
          status: 'unknown',
          venueOrderId: result.orderId,
          venueStatus: result.status,
          ...(touch ? { venueBid: touch.bid, venueAsk: touch.ask } : {}),
        },
        now
      );
    };

    const c = classifyVenueOrder(result);
    if (c.status === 'filled' || c.status === 'partial') {
      let final: DemoOrderResult | null = result.avgPrice > 0 ? result : null;
      let finalStatus: 'filled' | 'partial' = c.status;
      let finalReason = c.reason;

      if (final === null) {
        // The venue's answer to a market order carries no average price: ask once.
        let confirmed: DemoOrderResult | null = null;
        try {
          confirmed = await this.deps.venue.orderByClientId(row.symbol, row.clientOrderId);
        } catch {
          confirmed = null;
        }
        if (confirmed !== null && confirmed.orderId === result.orderId && confirmed.avgPrice > 0) {
          const confC = classifyVenueOrder(confirmed);
          if (confC.status === 'filled' || confC.status === 'partial') {
            final = confirmed;
            finalStatus = confC.status;
            finalReason = confC.reason;
          }
        }
      }

      if (final === null) {
        // Never a fill without a price: a later tick's query finishes the row.
        await recordUnknown();
        return false;
      }

      await this.recordOutcome(row, final, finalStatus, finalReason, touch, now);
      if (row.role === 'exit' && finalStatus === 'partial') {
        await this.halt('exit_partial', now);
        return true;
      }
      return false;
    }

    if (c.status === 'rejected') {
      if (row.role === 'entry') {
        await this.recordResultDirect(
          row,
          {
            status: 'rejected',
            reason: c.reason ?? 'no_fill',
            venueOrderId: result.orderId,
            venueStatus: result.status,
            ...(touch ? { venueBid: touch.bid, venueAsk: touch.ask } : {}),
          },
          now
        );
        return false;
      }
      await this.endExitWithoutFill(row, result, c.reason, touch, now);
      return true;
    }

    // The order is still working.
    await recordUnknown();
    this.deps.log('demo_unknown', {
      paperOrderId: row.paperOrderId,
      clientOrderId: row.clientOrderId,
      symbol: row.symbol,
      status: 'unknown',
    });
    return false;
  }

  /**
   * One open row. A row "may be on the venue" exactly when `sentAt !== null`: `attempts` does not
   * say so, an operator's unhalt sets it back to 0 and keeps `sentAt`. True when the follower halted.
   */
  private async resolve(
    row: TraderDemoOrderRecord,
    now: number,
    state: TraderDemoState
  ): Promise<boolean> {
    // 1. Give up on age
    if (row.sentAt !== null) {
      const referenceTime = Math.max(row.createdAt, state.changedAt ?? 0);
      if (now - referenceTime > this.config.unresolvedHaltMs) {
        await this.halt('unresolved_order', now);
        return true;
      }
    }

    // 2. Backoff. An unknown row is asked about from 2 s on, anything else waits.
    const insideBackoff = row.sentAt !== null && now - row.sentAt < this.config.retryBackoffMs;
    if (insideBackoff && !(row.status === 'unknown' && now - row.sentAt! >= 2_000)) {
      return false;
    }

    // 3. Ownership
    if (
      row.claimedBy !== null &&
      row.claimedBy !== this.deps.instanceId &&
      row.claimedAt !== null &&
      now - row.claimedAt < this.config.claimStaleMs
    ) {
      return false;
    }

    // 4. Query
    if (row.sentAt !== null) {
      let found: DemoOrderResult | null = null;
      try {
        found = await this.deps.venue.orderByClientId(row.symbol, row.clientOrderId);
      } catch (err) {
        this.deps.log('demo_venue_error', { error: errText(err) });
        return false;
      }

      if (found !== null) {
        // The venue answered this row's send with an order id before. Another id under the same
        // client order id means two orders share it, and neither answer can be trusted.
        if (row.venueOrderId !== null && found.orderId !== row.venueOrderId) {
          await this.halt('order_id_conflict', now);
          return true;
        }
        const c = classifyVenueOrder(found);
        if (c.status === 'unknown') {
          return false;
        }
        if ((c.status === 'filled' || c.status === 'partial') && !(found.avgPrice > 0)) {
          return false;
        }
        if (row.role === 'exit' && c.status === 'rejected') {
          await this.endExitWithoutFill(row, found, c.reason, null, now);
          return true;
        }

        await this.recordOutcome(row, found, c.status, c.reason, null, now);
        if (row.role === 'exit' && c.status === 'partial') {
          await this.halt('exit_partial', now);
          return true;
        }
        return false;
      }

      // The venue does not know the order. This soon it proves nothing: the order may still land.
      if (insideBackoff) {
        return false;
      }
      // It answered the send with an order id, so the order existed. "Unknown" now contradicts
      // that: nothing is sent again, and the row halts for its age if this goes on.
      if (row.venueOrderId !== null) {
        this.deps.log('demo_venue_error', { error: 'the venue no longer knows an order it accepted' });
        return false;
      }
      if (row.role === 'entry' && now - row.paperT > this.config.maxEntryLagMs) {
        await this.recordResultWithClaimIfNeeded(
          row,
          { status: 'rejected', reason: 'not_placed' },
          now
        );
        return false;
      }
    }

    // 5. Send
    if (!this.config.enabled) {
      return false;
    }
    if (!this.tickIsYoung()) {
      return false;
    }
    if (await this.haltedMeanwhile()) {
      return true;
    }

    // Out of attempts. An exit stays OPEN and the follower halts: the operator's unhalt gives the
    // row its attempts back, and it is then asked about and sent again. An entry is given up.
    if (row.attempts >= this.config.maxAttempts && row.role === 'exit') {
      await this.halt('exit_failed', now);
      return true;
    }

    const claimed = await this.deps.store.claimDemoSend({
      paperOrderId: row.paperOrderId,
      owner: this.deps.instanceId,
      now,
      claimStaleMs: this.config.claimStaleMs,
      expectedAttempts: row.attempts,
    });
    if (claimed === null) {
      return false;
    }

    if (row.attempts >= this.config.maxAttempts) {
      await this.recordResultDirect(claimed, { status: 'rejected', reason: 'gave_up' }, now);
      return false;
    }

    if (claimed.role === 'entry' && now - claimed.paperT > this.config.maxEntryLagMs) {
      await this.recordResultDirect(claimed, { status: 'rejected', reason: 'not_placed' }, now);
      return false;
    }

    return this.send(claimed, now);
  }

  /** True when a reconcile ran and was ok. */
  private async runStep6Reconcile(
    now: number,
    halted: boolean,
    fromGate = false
  ): Promise<boolean> {
    if (this.lastSendAt !== null && now - this.lastSendAt < this.config.settleMs) {
      return false;
    }

    if (!halted) {
      const openOrders = await this.deps.store.listOpenDemoOrders();
      if (openOrders.length > 0) {
        return false;
      }
    }

    // A reconcile whose venue read failed is not tried again at once: every tick would repeat
    // three weighted reads.
    if (
      this.lastFailedReconcileAt !== null &&
      now - this.lastFailedReconcileAt < this.config.settleMs
    ) {
      return false;
    }

    const isNeverRun = this.lastReconcileAt === null;
    const isIntervalDue =
      this.lastReconcileAt !== null && now - this.lastReconcileAt >= this.config.reconcileEveryMs;
    const isRecheckDue = this.recheckDueAt !== null && now >= this.recheckDueAt;

    if (this.recheckDueAt !== null && !isRecheckDue) {
      return false;
    }

    const isDue = isNeverRun || isIntervalDue || isRecheckDue;
    if (!isDue && !fromGate) {
      return false;
    }

    const expected = await this.deps.store.sumDemoPositions();

    let actual: DemoPosition[];
    let openOrderCount: number;
    try {
      actual = await this.deps.venue.openPositions();
      const [openReg, openAlgo] = await Promise.all([
        this.deps.venue.openOrders(),
        this.deps.venue.openAlgoOrders(),
      ]);
      openOrderCount = openReg.length + openAlgo.length;
    } catch (err) {
      this.lastFailedReconcileAt = now;
      this.deps.log('demo_venue_error', { error: errText(err) });
      return false;
    }
    this.lastFailedReconcileAt = null;

    const r = reconcileDemo({
      expected,
      actual,
      openOrderCount,
      stepOf: (s) => this.deps.filters().get(s)?.stepSize,
    });

    // A position the venue reported without a usable number is a failed read, not a mismatch.
    if (r.mismatches.some((m) => !Number.isFinite(m.expected) || !Number.isFinite(m.actual))) {
      this.lastFailedReconcileAt = now;
      this.deps.log('demo_venue_error', { error: 'the venue reported a position without a usable quantity' });
      return false;
    }

    // Stamped before the write: when the store throws, the next try still waits the settle time.
    this.lastFailedReconcileAt = now;
    await this.deps.store.recordDemoReconcile({
      now,
      ok: r.ok,
      mismatches: r.mismatches,
    });
    this.lastFailedReconcileAt = null;
    this.lastReconcileAt = now;
    this.deps.log('demo_reconcile', { ok: r.ok, count: r.mismatches.length });

    if (r.ok) {
      this.recheckDueAt = null;
      this.hasCompletedOkReconcile = true;
      this.lastOkReconcileAt = now;
      return true;
    }

    if (!halted && this.config.enabled) {
      if (this.recheckDueAt === null) {
        // Entries wait from the first sight of a mismatch. The recheck opens the gate or halts.
        this.hasCompletedOkReconcile = false;
        this.recheckDueAt = now + this.config.settleMs;
        return false;
      } else if (now >= this.recheckDueAt) {
        this.recheckDueAt = null;
        await this.halt(r.reason ?? 'position_mismatch', now, r.mismatches);
        return false;
      }
    }

    return false;
  }

  /**
   * The check the reconcile cannot make, because its expected side comes from the follower's own
   * rows: do those rows hold a position in a coin where the paper book holds none? For a moment
   * that is normal (the exit is on its way). When it lasts `orphanHaltMs`, an exit was lost (a
   * paper exit outside the lookback, one the follower could not plan, a halt that was not written)
   * and the follower halts.
   */
  private async checkOrphans(now: number): Promise<void> {
    if (
      this.lastOrphanCheckAt !== null &&
      now - this.lastOrphanCheckAt < this.config.reconcileEveryMs
    ) {
      return;
    }
    this.lastOrphanCheckAt = now;

    const held = await this.deps.store.sumDemoPositions();
    const paperOpen = new Set(await this.deps.store.listPaperOpenSymbols());
    const orphaned = new Set<string>();
    const overdue: DemoMismatch[] = [];
    for (const p of held) {
      if (paperOpen.has(p.symbol)) continue;
      orphaned.add(p.symbol);
      const since = this.orphanSince.get(p.symbol) ?? now;
      this.orphanSince.set(p.symbol, since);
      if (now - since >= this.config.orphanHaltMs) {
        // expected: what the paper book holds (nothing). actual: what the follower's rows hold.
        overdue.push({ symbol: p.symbol, expected: 0, actual: p.qty });
      }
    }
    for (const symbol of [...this.orphanSince.keys()]) {
      if (!orphaned.has(symbol)) this.orphanSince.delete(symbol);
    }

    if (overdue.length > 0) {
      this.deps.log('demo_orphan', { count: overdue.length, symbol: overdue[0].symbol });
      if (this.config.enabled) {
        await this.halt('orphan_position', now, overdue);
      }
    }
  }

  async tick(now: number): Promise<void> {
    if (typeof now !== 'number' || !Number.isFinite(now)) {
      throw new RangeError('now must be a finite number');
    }

    this.haltCalled = false;
    this.tickStartMono = this.deps.monotonicMs();

    // Step 1: heartbeat
    if (this.lastHeartbeat === null || now - this.lastHeartbeat >= this.config.heartbeatEveryMs) {
      await this.deps.store.demoHeartbeat({
        instanceId: this.deps.instanceId,
        now,
        enabled: this.config.enabled,
      });
      this.lastHeartbeat = now;
    }

    // Step 2: state
    const state = await this.deps.store.getDemoState();
    // An unhalt (the only writer of changedAt) since the last tick closes the gate, also when the
    // halt itself came and went between two ticks.
    if (this.lastSeenChangedAt !== undefined && state.changedAt !== this.lastSeenChangedAt) {
      this.closeGate();
      this.resetOrphanClock();
    }
    this.lastSeenChangedAt = state.changedAt;

    if (state.halted) {
      await this.runStep6Reconcile(now, true);
      // A halt closes the gate again: after the operator's unhalt no new entry is planned before a
      // fresh reconcile has passed, whatever was seen before or during the halt.
      this.closeGate();
      // The time spent halted is not time an exit was missing: the count starts over.
      this.resetOrphanClock();
      return;
    }

    // Step 3: open rows
    const openRows = await this.deps.store.listOpenDemoOrders();
    for (const row of openRows) {
      const didHalt = await this.resolve(row, now, state);
      if (didHalt || this.haltCalled) {
        return;
      }
    }

    // Step 4: the gate. It holds back new ENTRIES until the venue is known to match the rows. An
    // exit is reduce-only and closes a position the rows hold, so it is never held back by it.
    let entriesAllowed = true;
    if (this.config.enabled) {
      if (
        this.hasCompletedOkReconcile &&
        this.lastOkReconcileAt !== null &&
        now - this.lastOkReconcileAt > this.config.reconcileEveryMs * GATE_MAX_AGE_PERIODS
      ) {
        // The venue could not be read for too long.
        this.closeGate();
        this.deps.log('demo_gate_closed', { count: GATE_MAX_AGE_PERIODS });
      }
      if (!this.hasCompletedOkReconcile) {
        entriesAllowed = await this.runStep6Reconcile(now, false, true);
        if (this.haltCalled) {
          return;
        }
      }
    }

    const openRemaining = await this.deps.store.listOpenDemoOrders();
    if (openRemaining.length > 0) {
      await this.runStep6Reconcile(now, false);
      if (!this.haltCalled) {
        await this.checkOrphans(now);
      }
      return;
    }

    // Step 5: new paper orders
    const rawOrders = await this.deps.store.listPaperOrders({
      fromMs: now - this.config.lookbackMs,
    });
    const orders = [...rawOrders].sort((a, b) => {
      if (a.createdAt !== b.createdAt) {
        return a.createdAt - b.createdAt;
      }
      return a.orderId.localeCompare(b.orderId);
    });

    const allIds = orders.map((o) => o.orderId);
    const existingMap = new Map<string, TraderDemoOrderRecord>();
    for (let i = 0; i < allIds.length; i += 1000) {
      const chunk = allIds.slice(i, i + 1000);
      const chunkRows = await this.deps.store.getDemoOrdersByPaperIds(chunk);
      for (const r of chunkRows) {
        existingMap.set(r.paperOrderId, r);
      }
    }

    for (const order of orders) {
      if (existingMap.has(order.orderId)) {
        continue;
      }
      // The gate: an entry waits (and is skipped as stale when it has waited too long).
      if (!entriesAllowed && order.role !== 'exit') {
        continue;
      }

      const fill = await this.deps.store.getPaperFill(order.orderId);
      const entryRow =
        order.role === 'exit' && order.positionId
          ? await this.deps.store.findDemoEntry(order.positionId)
          : null;
      const held = (await this.deps.store.sumDemoPositions()).map((p) => p.symbol);
      const sendsToday = await this.deps.store.countDemoSends({
        fromMs: utcDayStart(now),
        toMs: now + 1,
      });

      const planned = planDemoOrder({
        order,
        fill,
        entryRow,
        filter: this.deps.filters().get(order.symbol),
        now,
        enabled: this.config.enabled,
        config: this.config,
        heldSymbols: held,
        sendsToday,
      });

      // An entry that waited (behind the gate, or through a restart) while its paper position was
      // already closed again must not be opened now: no exit would ever follow it.
      const closedAlready =
        order.role === 'entry' &&
        order.positionId !== null &&
        orders.some((o) => o.role === 'exit' && o.positionId === order.positionId);
      const plan: typeof planned =
        closedAlready && planned.action === 'send' ? { action: 'skip', reason: 'stale' } : planned;

      const holds =
        order.role === 'exit' &&
        entryRow !== null &&
        entryRow.role === 'entry' &&
        (entryRow.status === 'filled' || entryRow.status === 'partial') &&
        (entryRow.executedQty ?? 0) > 0;

      if (holds && plan.action === 'skip') {
        if (plan.reason === 'disabled') {
          // A dry run over a held position: no row, so the exit is sent (late) once enabled.
          if (this.rememberSkip(order.orderId)) {
            this.deps.log('demo_skip', { paperOrderId: order.orderId, reason: plan.reason });
          }
          continue;
        }
        // Any other skip of an exit over a held position would leave it open unseen.
        if (this.rememberSkip(order.orderId)) {
          this.deps.log('demo_skip', { paperOrderId: order.orderId, reason: plan.reason });
        }
        if (this.config.enabled) {
          await this.halt('exit_not_planned', now);
          break;
        }
        continue;
      }

      if (
        plan.action === 'skip' &&
        (plan.reason === 'unsupported_order' || plan.reason === 'no_paper_fill')
      ) {
        if (this.rememberSkip(order.orderId)) {
          this.deps.log('demo_skip', { paperOrderId: order.orderId, reason: plan.reason });
        }
        continue;
      }

      const clientOrderId = demoClientOrderId(order.orderId);

      if (plan.action === 'skip') {
        const row: TraderDemoOrderRecord = {
          paperOrderId: order.orderId,
          paperPositionId: order.positionId ?? '',
          book: order.book,
          engineVersion: order.engineVersion,
          symbol: order.symbol,
          side: order.side,
          role: order.role,
          clientOrderId,
          paperQty: fill?.qty ?? order.qty,
          paperPrice: fill?.price ?? 0,
          paperT: fill?.t ?? order.createdAt,
          qty: null,
          reduceOnly: order.role === 'exit',
          status: 'skipped',
          reason: plan.reason,
          venueCode: null,
          venueOrderId: null,
          venueStatus: null,
          executedQty: null,
          avgPrice: null,
          commission: null,
          venueBid: null,
          venueAsk: null,
          attempts: 0,
          claimedBy: null,
          claimedAt: null,
          sentAt: null,
          venueT: null,
          late: false,
          createdAt: now,
          updatedAt: now,
        };
        await this.deps.store.insertDemoOrder(row);
        this.deps.log('demo_skip', {
          paperOrderId: order.orderId,
          clientOrderId,
          symbol: order.symbol,
          reason: plan.reason,
        });
        continue;
      }

      // plan.action === 'send'. No row is written for a send this tick can no longer make: the
      // next tick plans the order again.
      if (!this.tickIsYoung()) {
        break;
      }
      if (await this.haltedMeanwhile()) {
        break;
      }

      const row: TraderDemoOrderRecord = {
        paperOrderId: order.orderId,
        paperPositionId: order.positionId ?? '',
        book: order.book,
        engineVersion: order.engineVersion,
        symbol: order.symbol,
        side: order.side,
        role: order.role,
        clientOrderId,
        paperQty: fill?.qty ?? order.qty,
        paperPrice: fill?.price ?? 0,
        paperT: fill?.t ?? order.createdAt,
        qty: plan.qty,
        reduceOnly: plan.reduceOnly,
        status: 'pending',
        reason: null,
        venueCode: null,
        venueOrderId: null,
        venueStatus: null,
        executedQty: null,
        avgPrice: null,
        commission: null,
        venueBid: null,
        venueAsk: null,
        attempts: 0,
        claimedBy: this.deps.instanceId,
        claimedAt: now,
        sentAt: null,
        venueT: null,
        late: plan.late,
        createdAt: now,
        updatedAt: now,
      };

      const inserted = await this.deps.store.insertDemoOrder(row);
      if (!inserted) {
        // Another instance has this order. It is open, so nothing more is planned in this tick.
        break;
      }

      const claimed = await this.deps.store.claimDemoSend({
        paperOrderId: row.paperOrderId,
        owner: this.deps.instanceId,
        now,
        claimStaleMs: this.config.claimStaleMs,
        expectedAttempts: 0,
      });

      if (claimed !== null) {
        const didHalt = await this.send(claimed, now);
        if (didHalt || this.haltCalled) {
          break;
        }
      }

      const openAfter = await this.deps.store.listOpenDemoOrders();
      if (openAfter.some((o) => o.paperOrderId === row.paperOrderId)) {
        break;
      }
    }

    if (this.haltCalled) {
      return;
    }

    // Step 6: reconcile, then the orphan check
    await this.runStep6Reconcile(now, false);
    if (this.haltCalled) {
      return;
    }
    await this.checkOrphans(now);
    if (this.haltCalled) {
      return;
    }

    // Step 7: commissions
    const missing = await this.deps.store.listDemoOrdersMissingCommission({
      fromMs: now - 3_600_000,
    });
    const candidates = missing.filter((r) => r.venueOrderId !== null).slice(0, 2);
    for (const row of candidates) {
      let trades: DemoUserTrade[];
      try {
        trades = await this.deps.venue.orderTrades(row.symbol, row.venueOrderId!);
      } catch (err) {
        this.deps.log('demo_venue_error', { error: errText(err) });
        continue;
      }
      // Only the venue call is guarded: a store error rejects the tick like everywhere else.
      if (trades.length > 0 && trades.every((t) => t.commissionAsset === 'USDT')) {
        const commission = trades.reduce((sum, t) => sum + t.commission, 0);
        if (Number.isFinite(commission) && commission >= 0) {
          await this.deps.store.setDemoCommission({
            paperOrderId: row.paperOrderId,
            commission,
            now,
          });
        }
      }
    }
  }
}
