import type { EnterIntent } from './intents';
import type { MarginConfig } from './margin';
import type { BrokerEvent } from './paper-broker';
import { writeEntryFill, writeExitFill, type ExecDeps } from './execution';
import type { TraderBook, TraderPositionRecord } from './types';

/** An entry limit order resting on the paper broker. */
export interface PendingEntry {
  orderId: string;
  book: TraderBook;
  symbol: string;
  intent: EnterIntent;
  /** Notional at the limit price, counted against the book's caps while the order rests. */
  notional: number;
  margin: MarginConfig;
  tickSize: number;
  /** The protective stop as a fraction of the fill price, or null. */
  stopPct: number | null;
  sizeFraction: number;
  placedAt: number;
  restMs: number;
  /** No market fallback is placed at or after this time: the entry is lost instead. */
  fallbackDeadline: number;
  /** Why the engine asked the broker to cancel (for example 'kill', 'pause', 'daily loss stop', 'exposure cap'), or null. */
  cancelCause: string | null;
}

/** An exit limit order resting on the paper broker. */
export interface PendingExit {
  orderId: string;
  book: TraderBook;
  positionId: string;
  symbol: string;
  ruleId: string;
  /** The trigger reason, stored as the position's exitReason on a fill. */
  reason: string;
  /** 'time': a time stop, which fires again by its own condition. 'info': an information exit, lost with its order. */
  trigger: 'time' | 'info';
  placedAt: number;
  restMs: number;
  /**
   * Why the engine asked the broker to cancel, or null. 'stop', 'target' (engine version 9: the take-profit
   * was reached), 'flatten' and 'signal' (the coin signalled again while this exit rested) hand the
   * position to a market order.
   */
  cancelCause: 'stop' | 'target' | 'flatten' | 'signal' | 'kill' | 'liquidation' | null;
}

export type FollowUp =
  /** Place a market entry for this pending entry (it rested unfilled or was rejected). */
  | { kind: 'entry_fallback'; pending: PendingEntry; replacesOrderId: string; why: string }
  /** Place a market exit for this pending exit (it rested unfilled or was rejected). */
  | { kind: 'exit_fallback'; pending: PendingExit; replacesOrderId: string; why: string }
  /** The exit's order is gone after a cancel asked for a stop, a target, a flatten or a new signal: that market close may go now. */
  | { kind: 'exit_after_cancel'; pending: PendingExit; cause: 'stop' | 'target' | 'flatten' | 'signal' };

export interface SettleContext {
  now: number;
  caller: string;
  deps: ExecDeps;
  pendingEntries: Map<string, PendingEntry>;
  pendingExits: Map<string, PendingExit>;
  /** The stored OPEN position with this id, or null when it is not open. */
  openPosition: (positionId: string) => Promise<TraderPositionRecord | null>;
}

export interface SettleResult {
  followUps: FollowUp[];
  /** Events of no pending order in either map, in input order. The engine logs them. */
  unmatched: BrokerEvent[];
  entriesFilled: number;
  exitsFilled: number;
  /** One per event whose handling threw. The event's pending order is already removed from its map. */
  errors: Array<{ orderId: string; error: string }>;
}

/** The words of a fallback: 'market after the limit rested 15 min unfilled' or 'market after the limit was rejected: would_cross'. */
export function fallbackWhy(
  event: { kind: 'expired' } | { kind: 'rejected'; reason: string },
  restMs: number
): string {
  if (event.kind === 'expired') {
    return `market after the limit rested ${Math.round(restMs / 60000)} min unfilled`;
  }
  return `market after the limit was rejected: ${event.reason}`;
}

async function handlePendingEntry(
  event: BrokerEvent,
  p: PendingEntry,
  ctx: SettleContext,
  followUps: FollowUp[],
  onFilled: () => void
): Promise<void> {
  const { orderId } = event;

  if (event.kind === 'fill') {
    const written = await writeEntryFill(
      {
        book: p.book,
        intent: p.intent,
        orderId,
        fill: event,
        margin: p.margin,
        placedAt: p.placedAt,
        now: ctx.now,
        caller: ctx.caller,
        stopPct: p.stopPct,
        tickSize: p.tickSize,
        order: { kind: 'close' },
      },
      ctx.deps
    );
    if (written.status === 'filled') {
      onFilled();
    }
    return;
  }

  if (event.kind === 'cancelled') {
    const cause = p.cancelCause ?? 'unknown';
    await ctx.deps.store.closeOrder(orderId, {
      status: 'cancelled',
      closedAt: event.t,
      closeReason: `cancelled: ${cause}`,
    });
    await ctx.deps.store.appendAudit({
      t: ctx.now,
      kind: 'entry_lost',
      caller: ctx.caller,
      engineVersion: ctx.deps.engineVersion,
      book: p.book,
      symbol: p.symbol,
      detail: {
        orderId,
        symbol: p.symbol,
        signalBarT: p.intent.signalBarT,
        cause,
      },
    });
    return;
  }

  if (event.kind === 'expired' || event.kind === 'rejected') {
    const status = event.kind;
    const reason = event.kind === 'expired' ? 'expired' : event.reason;
    await ctx.deps.store.closeOrder(orderId, {
      status,
      closedAt: event.t,
      closeReason: reason,
    });
    await ctx.deps.store.appendAudit({
      t: ctx.now,
      kind: event.kind === 'expired' ? 'order_expired' : 'order_rejected',
      caller: ctx.caller,
      engineVersion: ctx.deps.engineVersion,
      book: p.book,
      symbol: p.symbol,
      detail: {
        orderId,
        symbol: p.symbol,
        role: 'entry',
        reason,
      },
    });

    if (p.cancelCause !== null) {
      await ctx.deps.store.appendAudit({
        t: ctx.now,
        kind: 'entry_lost',
        caller: ctx.caller,
        engineVersion: ctx.deps.engineVersion,
        book: p.book,
        symbol: p.symbol,
        detail: {
          orderId,
          symbol: p.symbol,
          signalBarT: p.intent.signalBarT,
          cause: p.cancelCause,
        },
      });
    } else if (ctx.now >= p.fallbackDeadline) {
      await ctx.deps.store.appendAudit({
        t: ctx.now,
        kind: 'entry_lost',
        caller: ctx.caller,
        engineVersion: ctx.deps.engineVersion,
        book: p.book,
        symbol: p.symbol,
        detail: {
          orderId,
          symbol: p.symbol,
          signalBarT: p.intent.signalBarT,
          cause: 'fallback deadline passed',
        },
      });
    } else {
      followUps.push({
        kind: 'entry_fallback',
        pending: p,
        replacesOrderId: orderId,
        why: fallbackWhy(event, p.restMs),
      });
    }
    return;
  }
}

async function handlePendingExit(
  event: BrokerEvent,
  x: PendingExit,
  ctx: SettleContext,
  followUps: FollowUp[],
  onFilled: () => void
): Promise<void> {
  const { orderId } = event;

  if (event.kind === 'fill') {
    const position = await ctx.openPosition(x.positionId);
    if (!position) {
      await ctx.deps.store.closeOrder(orderId, {
        status: 'filled',
        closedAt: event.t,
        closeReason: 'filled: position no longer open',
      });
      await ctx.deps.store.appendAudit({
        t: ctx.now,
        kind: 'exit_conflict',
        caller: ctx.caller,
        engineVersion: ctx.deps.engineVersion,
        book: x.book,
        symbol: x.symbol,
        detail: {
          orderId,
          positionId: x.positionId,
          symbol: x.symbol,
          detail: 'position is no longer open',
        },
      });
      return;
    }

    const written = await writeExitFill(
      {
        position,
        orderId,
        fill: event,
        ruleId: x.ruleId,
        reason: x.reason,
        placedAt: x.placedAt,
        now: ctx.now,
        caller: ctx.caller,
        operatorFlatten: false,
        order: { kind: 'close' },
      },
      ctx.deps
    );
    if (written.status === 'closed') {
      onFilled();
    }
    return;
  }

  if (event.kind === 'cancelled') {
    const cause = x.cancelCause;
    await ctx.deps.store.closeOrder(orderId, {
      status: 'cancelled',
      closedAt: event.t,
      closeReason: `cancelled: ${cause ?? 'unknown'}`,
    });

    if (cause === 'stop' || cause === 'target' || cause === 'flatten' || cause === 'signal') {
      followUps.push({
        kind: 'exit_after_cancel',
        pending: x,
        cause,
      });
    } else {
      await ctx.deps.store.appendAudit({
        t: ctx.now,
        kind: 'exit_cancelled',
        caller: ctx.caller,
        engineVersion: ctx.deps.engineVersion,
        book: x.book,
        symbol: x.symbol,
        detail: {
          orderId,
          positionId: x.positionId,
          cause: cause ?? 'unknown',
          trigger: x.trigger,
        },
      });
      if (x.trigger === 'info') {
        await ctx.deps.store.appendAudit({
          t: ctx.now,
          kind: 'exit_lost',
          caller: ctx.caller,
          engineVersion: ctx.deps.engineVersion,
          book: x.book,
          symbol: x.symbol,
          detail: {
            orderId,
            positionId: x.positionId,
            reason: x.reason,
            cause: cause ?? 'unknown',
          },
        });
      }
    }
    return;
  }

  if (event.kind === 'expired' || event.kind === 'rejected') {
    const status = event.kind;
    const reason = event.kind === 'expired' ? 'expired' : event.reason;
    await ctx.deps.store.closeOrder(orderId, {
      status,
      closedAt: event.t,
      closeReason: reason,
    });
    await ctx.deps.store.appendAudit({
      t: ctx.now,
      kind: event.kind === 'expired' ? 'order_expired' : 'order_rejected',
      caller: ctx.caller,
      engineVersion: ctx.deps.engineVersion,
      book: x.book,
      symbol: x.symbol,
      detail: {
        orderId,
        symbol: x.symbol,
        role: 'exit',
        positionId: x.positionId,
        reason,
      },
    });

    if (x.cancelCause === 'stop' || x.cancelCause === 'target' || x.cancelCause === 'flatten' || x.cancelCause === 'signal') {
      followUps.push({
        kind: 'exit_after_cancel',
        pending: x,
        cause: x.cancelCause,
      });
    } else if (x.cancelCause === 'kill' || x.cancelCause === 'liquidation') {
      await ctx.deps.store.appendAudit({
        t: ctx.now,
        kind: 'exit_cancelled',
        caller: ctx.caller,
        engineVersion: ctx.deps.engineVersion,
        book: x.book,
        symbol: x.symbol,
        detail: {
          orderId,
          positionId: x.positionId,
          cause: x.cancelCause,
          trigger: x.trigger,
        },
      });
      if (x.trigger === 'info') {
        await ctx.deps.store.appendAudit({
          t: ctx.now,
          kind: 'exit_lost',
          caller: ctx.caller,
          engineVersion: ctx.deps.engineVersion,
          book: x.book,
          symbol: x.symbol,
          detail: {
            orderId,
            positionId: x.positionId,
            reason: x.reason,
            cause: x.cancelCause,
          },
        });
      }
    } else {
      followUps.push({
        kind: 'exit_fallback',
        pending: x,
        replacesOrderId: orderId,
        why: fallbackWhy(event, x.restMs),
      });
    }
    return;
  }
}

/**
 * Settles the broker's events of one tick, in input order. Each event of a pending order removes that
 * order from its map FIRST, then writes. A throw while handling one event is recorded in errors and
 * the next event is handled.
 */
export async function settleBrokerEvents(
  events: readonly BrokerEvent[],
  ctx: SettleContext
): Promise<SettleResult> {
  const followUps: FollowUp[] = [];
  const unmatched: BrokerEvent[] = [];
  let entriesFilled = 0;
  let exitsFilled = 0;
  const errors: Array<{ orderId: string; error: string }> = [];

  for (const event of events) {
    if (event.kind === 'accepted') {
      unmatched.push(event);
      continue;
    }

    const p = ctx.pendingEntries.get(event.orderId);
    if (p) {
      ctx.pendingEntries.delete(event.orderId);
      try {
        await handlePendingEntry(event, p, ctx, followUps, () => {
          entriesFilled++;
        });
      } catch (err) {
        errors.push({
          orderId: event.orderId,
          error: err instanceof Error ? err.message : String(err),
        });
      }
      continue;
    }

    const x = ctx.pendingExits.get(event.orderId);
    if (x) {
      ctx.pendingExits.delete(event.orderId);
      try {
        await handlePendingExit(event, x, ctx, followUps, () => {
          exitsFilled++;
        });
      } catch (err) {
        errors.push({
          orderId: event.orderId,
          error: err instanceof Error ? err.message : String(err),
        });
      }
      continue;
    }

    unmatched.push(event);
  }

  return {
    followUps,
    unmatched,
    entriesFilled,
    exitsFilled,
    errors,
  };
}
