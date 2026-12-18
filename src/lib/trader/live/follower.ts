/**
 * One pass of the leveraged follower: read the venue once, step every trade,
 * take new paper entries, place stops in the same pass, read results,
 * reconcile, and record naked coins.
 */
import type { VenueSnapshot } from './ports';
import type { FlattenProgress } from './flatten';
import { flattenStep } from './flatten';
import type { FollowerDeps, FollowerMemory, FollowerStepDeps } from './follower-common';
import { abandonOrder } from './orders';
import {
  coinHasOrders,
  endUnopened,
  isFlat,
  orderDepsOf,
  ordersOfKind,
} from './trade-common';
import { closeTrade, readTradeResult, watchTrade } from './trade-close';
import { enterTrade, protectTrade, settleEntry } from './trade-open';
import {
  planLiveEntry,
  reconcileLive,
  type LiveEntryInput,
} from './plan';
import { recoveryFor } from './sizing';
import {
  isLiveFlattenPending,
  LIVE_BOOKS,
  type LiveFinding,
  type LiveHaltReason,
  type LiveState,
  type LiveTradeRecord,
} from './types';
import { utcDayStart } from '../demo/plan';

export interface TickReport {
  /** False when the venue could not be read and nothing was done. */
  ok: boolean;
  /** Active trades at the end of the pass. */
  active: number;
  /** Trade rows inserted in this pass as planned, and as ended (skips). */
  planned: number;
  skipped: number;
  /** Results written in this pass. */
  results: number;
  /** Findings of the reconcile that count (see step 8). */
  findings: LiveFinding[];
  /** Coins that hold a position without a stop. */
  naked: string[];
  /** Null when no flatten was pending. */
  flatten: FlattenProgress | null;
}

function logStepFailed(deps: FollowerDeps, tradeId: string, err: unknown): void {
  const error = err instanceof Error ? err.message : String(err);
  deps.log('live_step_failed', { tradeId, error, message: error });
}

async function isPaperClosed(deps: FollowerDeps, trade: LiveTradeRecord): Promise<boolean> {
  try {
    const pos = await deps.paper.getPosition(trade.tradeId);
    if (pos === null) {
      deps.log('live_paper_unreadable', { tradeId: trade.tradeId, symbol: trade.symbol });
      return false;
    }
    return pos.status !== 'open';
  } catch (err) {
    deps.log('live_paper_unreadable', {
      tradeId: trade.tradeId,
      symbol: trade.symbol,
      error: err instanceof Error ? err.message : String(err),
    });
    return false;
  }
}

/**
 * Places the stop of a trade that just came to open, on a venue snapshot read NOW. It runs right
 * after the fill and before anything else of the pass: a position waits for its stop no longer
 * than these few calls, however many other entries the pass still has to make.
 */
async function protectNow(deps: FollowerStepDeps, memory: FollowerMemory, trade: LiveTradeRecord): Promise<void> {
  let fresh: VenueSnapshot;
  try {
    fresh = await deps.venue.readSnapshot();
  } catch (err) {
    deps.log('live_snapshot_failed', { error: err instanceof Error ? err.message : String(err) });
    return;
  }
  try {
    await protectTrade(deps, trade, fresh, false);
    memory.touched.set(trade.symbol, deps.now());
  } catch (err) {
    logStepFailed(deps, trade.tradeId, err);
  }
}

export async function followerTick(given: FollowerDeps, memory: FollowerMemory): Promise<TickReport> {
  const venue = given.venue.venue;
  // Every step of this pass asks this right before an ENTRY order leaves: the state as it is THEN,
  // not as it was when the pass began. A state that cannot be read allows nothing.
  const deps: FollowerStepDeps = {
    ...given,
    flatSeenAt: memory.flatSeenAt,
    entryAllowed: async () => {
      if (given.enabled !== true) return false;
      try {
        const now = await given.store.getLiveState(venue);
        return now.halted === false && !isLiveFlattenPending(now);
      } catch {
        return false;
      }
    },
  };

  // 1. Read
  const state = await deps.store.getLiveState(venue);
  let snapshot: VenueSnapshot;
  try {
    snapshot = await deps.venue.readSnapshot();
  } catch (err) {
    deps.log('live_snapshot_failed', {
      error: err instanceof Error ? err.message : String(err),
    });
    return {
      ok: false,
      active: 0,
      planned: 0,
      skipped: 0,
      results: 0,
      findings: [],
      naked: [],
      flatten: null,
    };
  }

  // 2. Flatten
  const flattenPending = isLiveFlattenPending(state);
  let active = await deps.store.listActiveLiveTrades(venue);
  let flatten: FlattenProgress | null = null;

  if (flattenPending) {
    flatten = 'working';
    try {
      flatten = await flattenStep(deps, memory, state, snapshot, active);
    } catch (err) {
      logStepFailed(deps, 'flatten', err);
      flatten = 'working';
    }
    active = await deps.store.listActiveLiveTrades(venue);
  }

  // 3. Blocked
  const blocked = state.halted !== false || deps.enabled !== true || flattenPending;

  // 4. Step every active trade
  const sortedActive = [...active].sort((a, b) => a.createdAt - b.createdAt);
  const steppedPhases = new Map<string, LiveTradeRecord['phase']>();

  for (const trade of sortedActive) {
    const phaseBefore = trade.phase;
    const updatedAtBefore = trade.updatedAt;
    try {
      let stepped: LiveTradeRecord = trade;
      if (trade.phase === 'planned') {
        if (blocked) {
          stepped = await endUnopened(deps, trade, ['planned'], 'halted');
        } else {
          stepped = await enterTrade(deps, trade, snapshot);
        }
      } else if (trade.phase === 'entering') {
        if (blocked) {
          const rows = await deps.store.listLiveOrdersOfTrade(venue, trade.tradeId);
          const entries = ordersOfKind(rows, 'entry');
          const entryRow = entries[0];
          if (entryRow && entryRow.status === 'pending' && entryRow.sentAt === null) {
            await abandonOrder(orderDepsOf(deps), entryRow, 'abandoned');
          }
        }
        stepped = await settleEntry(deps, trade, snapshot);
      } else if (trade.phase === 'open') {
        const closed = await isPaperClosed(deps, trade);
        stepped = await protectTrade(deps, trade, snapshot, closed);
      } else if (trade.phase === 'protected') {
        const closed = await isPaperClosed(deps, trade);
        stepped = await watchTrade(deps, trade, snapshot, closed);
      } else if (trade.phase === 'closing') {
        stepped = await closeTrade(deps, trade, snapshot);
      }

      if (stepped.phase !== phaseBefore || stepped.updatedAt !== updatedAtBefore) {
        memory.touched.set(trade.symbol, deps.now());
      }

      // A trade that came to open in this pass (its entry filled, or its stop was lost) gets its
      // stop in this pass, whatever blocks new entries: a stop never adds exposure.
      if (stepped.phase === 'open' && phaseBefore !== 'open') {
        await protectNow(deps, memory, stepped);
      }
      steppedPhases.set(trade.tradeId, stepped.phase);
    } catch (err) {
      logStepFailed(deps, trade.tradeId, err);
      // Its step failed on a flat read, so its flat-confirm wait keeps running; dropping the key
      // here would let the reconcile's older first sighting halt first. A coin that read held this
      // pass restarts the wait, so its key drops like it does on any held read.
      if (isFlat(deps, snapshot, trade.symbol)) {
        steppedPhases.set(trade.tradeId, trade.phase);
      }
    }
  }

  // The flat-confirm wait of a trade that left open or protected (or that no pass stepped) is over.
  for (const id of memory.flatSeenAt.keys()) {
    const phase = steppedPhases.get(id);
    if (phase !== 'open' && phase !== 'protected') {
      memory.flatSeenAt.delete(id);
    }
  }

  // 5. New entries
  let planned = 0;
  let skipped = 0;

  if (state.halted === false && !flattenPending) {
   try {
    const positions = await deps.paper.listPositionsEnteredSince(
      LIVE_BOOKS,
      deps.now() - deps.live.lookbackMs
    );
    const ids = positions.map((p) => p.positionId);
    const known = await deps.store.existingLiveTradeIds(venue, ids);
    const candidates = positions
      .filter((p) => !known.includes(p.positionId))
      .sort((a, b) => (a.entryT === b.entryT ? a.positionId.localeCompare(b.positionId) : a.entryT - b.entryT));

    if (candidates.length > 0) {
      let stateNow: LiveState | null = null;
      let activeNow: LiveTradeRecord[] | null = null;
      let balance: { availableBalance: number; marginInUse: number } | null = null;
      let entriesToday: number | null = null;
      let finished: LiveTradeRecord[] | null = null;
      let recovered: string[] | null = null;

      try {
        const now = deps.now();
        stateNow = await deps.store.getLiveState(venue);
        activeNow = await deps.store.listActiveLiveTrades(venue);
        balance = await deps.venue.readBalance();
        entriesToday = await deps.store.countLiveEntriesSent({
          venue,
          fromMs: utcDayStart(now),
          toMs: now + 1,
        });
        finished = await deps.store.listFinishedLiveTrades(venue, 10);
        recovered = await deps.store.listRecoveredTradeIds(venue);
      } catch (err) {
        deps.log('live_entries_unreadable', {
          error: err instanceof Error ? err.message : String(err),
        });
      }

      if (
        stateNow !== null &&
        activeNow !== null &&
        balance !== null &&
        entriesToday !== null &&
        finished !== null &&
        recovered !== null
      ) {
        let recovery = recoveryFor(
          finished
            .filter((t) => t.result !== null && t.closeSeq !== null)
            .map((t) => ({
              tradeId: t.tradeId,
              closeSeq: t.closeSeq as number,
              result: t.result!.net,
              wasRecovery: t.recovery !== null,
            })),
          {
            closeSeqCounter: stateNow.closeSeqCounter,
            recoveredTradeIds: recovered,
          }
        );

        const held = activeNow.map((t) => t.symbol);
        let reserved = 0;

        for (const candidate of candidates) {
          try {
            // A step or an earlier entry of this pass may have halted the follower.
            const haltedNow = (await deps.store.getLiveState(venue)).halted;
            if (haltedNow !== false) {
              break;
            }
            const holder = activeNow.find((t) => t.symbol === candidate.symbol);
            if (holder && holder.phase === 'closing') {
              continue;
            }
            // The paper engine closes one position and opens the next on the same coin within
            // milliseconds. When the holder's paper position has closed since step 4 read it, the
            // holder starts to close in the next pass: the candidate waits, it is not skipped.
            if (holder && (await isPaperClosed(deps, holder))) {
              continue;
            }

            let quote: { bid: number; ask: number; time: number };
            try {
              quote = await deps.venue.bookTicker(candidate.symbol);
            } catch {
              continue;
            }

            const venueFlat =
              isFlat(deps, snapshot, candidate.symbol) && !coinHasOrders(snapshot, candidate.symbol);

            const planInput: LiveEntryInput = {
              position: candidate,
              now: deps.now(),
              enabled: deps.enabled,
              halted: haltedNow,
              config: deps.live,
              heldSymbols: held,
              entriesToday,
              venueFlat,
              filter: deps.market.filterOf(candidate.symbol),
              bracket: deps.market.bracketOf(candidate.symbol),
              quote: { bid: quote.bid, ask: quote.ask },
              availableBalance: balance.availableBalance - reserved,
              marginInUse: balance.marginInUse + reserved,
              recoveryLoss: recovery ? recovery.loss : null,
            };
            if (deps.sizing !== undefined) {
              planInput.sizing = deps.sizing;
            }

            let answer = planLiveEntry(planInput);

            let detail = { signalBarT: null as number | null, reason: null as string | null };
            try {
              detail = await deps.paper.entryDetail(candidate);
            } catch {
              detail = { signalBarT: null, reason: null };
            }

            const stopPrice =
              typeof candidate.exitPlan.stopPrice === 'number' &&
              Number.isFinite(candidate.exitPlan.stopPrice) &&
              candidate.exitPlan.stopPrice > 0
                ? candidate.exitPlan.stopPrice
                : 0;

            const now = deps.now();
            const baseRow: LiveTradeRecord = {
              venue,
              tradeId: candidate.positionId,
              book: candidate.book,
              ruleId: candidate.ruleId,
              engineVersion: candidate.engineVersion,
              symbol: candidate.symbol,
              side: candidate.side,
              paper: {
                entryPrice: candidate.entryPrice,
                entryT: candidate.entryT,
                qty: candidate.qty,
                stopPrice,
                signalBarT: detail.signalBarT,
                reason: detail.reason,
              },
              createdAt: now,
              updatedAt: now,
              leverageConfirmed: null,
              leverageConfirmedAt: null,
              entry: null,
              stop: null,
              venueLiqPrice: null,
              closeCause: null,
              closeStartedAt: null,
              flatAt: null,
              closeSeq: null,
              result: null,
              active: answer.action === 'enter',
              phase: answer.action === 'enter' ? 'planned' : 'ended',
              endReason: answer.action === 'skip' ? answer.reason : null,
              plan: answer.plan,
              recovery:
                answer.action === 'enter' && answer.plan.recoveryNotional > 0 && recovery
                  ? { fromTradeId: recovery.fromTradeId, loss: recovery.loss }
                  : null,
            };

            let inserted = await deps.store.insertLiveTrade(baseRow);
            let row = baseRow;

            if (inserted === 'recovery_taken') {
              const retryInput: LiveEntryInput = {
                ...planInput,
                now: deps.now(),
                recoveryLoss: null,
              };
              answer = planLiveEntry(retryInput);
              row = {
                ...baseRow,
                active: answer.action === 'enter',
                phase: answer.action === 'enter' ? 'planned' : 'ended',
                endReason: answer.action === 'skip' ? answer.reason : null,
                plan: answer.plan,
                recovery: null,
                updatedAt: deps.now(),
              };
              inserted = await deps.store.insertLiveTrade(row);
            }

            if (inserted === 'coin_taken') {
              row = {
                ...baseRow,
                phase: 'ended',
                active: false,
                endReason: 'coin_held',
                plan: null,
                recovery: null,
                updatedAt: deps.now(),
              };
              inserted = await deps.store.insertLiveTrade(row);
            }

            if (inserted === 'inserted') {
              if (row.phase === 'ended') {
                skipped += 1;
              } else if (row.phase === 'planned') {
                planned += 1;
                held.push(row.symbol);
                entriesToday += 1;
                reserved += row.plan!.margin;
                if (row.recovery !== null) {
                  recovery = null;
                }
                memory.touched.set(row.symbol, deps.now());
                const entered = await enterTrade(deps, row, snapshot);
                if (entered.phase === 'open') {
                  await protectNow(deps, memory, entered);
                }
                await deps.audit('live_entry', row.symbol, {
                  tradeId: row.tradeId,
                  book: row.book,
                  leverage: row.plan!.leverage,
                  margin: row.plan!.margin,
                  qty: row.plan!.qty,
                  recovery: row.recovery !== null,
                });
              }
            }
          } catch (err) {
            logStepFailed(deps, candidate.positionId, err);
          }
        }
      }
    }
   } catch (err) {
    // The paper trader or the store could not be read. No row was written for the candidates, so
    // the next pass looks at them again, and the stops below still go out.
    deps.log('live_entries_unreadable', { error: err instanceof Error ? err.message : String(err) });
   }
  }

  // 7. Results
  let results = 0;
  const pending = await deps.store.listLiveTradesWithoutResult(venue);
  for (const row of pending) {
    try {
      if (row.flatAt !== null && deps.now() - row.flatAt > deps.config.resultGiveUpMs) {
        // Given up: the loss or gain of this trade is not known and the recovery rule will not see it.
        if (!memory.resultGivenUp.has(row.tradeId)) {
          memory.resultGivenUp.add(row.tradeId);
          deps.log('live_result_given_up', { tradeId: row.tradeId, symbol: row.symbol, flatAt: row.flatAt });
          await deps.audit('live_result_given_up', row.symbol, { tradeId: row.tradeId, flatAt: row.flatAt });
        }
        continue;
      }
      const after = await readTradeResult(deps, row);
      if (after.result !== null) {
        results += 1;
        await deps.audit('live_result', row.symbol, {
          tradeId: row.tradeId,
          net: after.result.net,
        });
      }
    } catch (err) {
      logStepFailed(deps, row.tradeId, err);
    }
  }

  // 8. Reconcile
  const trades = await deps.store.listActiveLiveTrades(venue);
  const all = reconcileLive({
    trades: trades.map((t) => ({
      symbol: t.symbol,
      side: t.side,
      phase: t.phase,
      plannedQty: t.plan ? t.plan.qty : null,
      entryQty: t.entry ? t.entry.qty : null,
      stopClientAlgoId: t.stop ? t.stop.clientAlgoId : null,
      stopTrigger: t.stop ? t.stop.triggerPrice : null,
    })),
    positions: snapshot.positions,
    openOrders: snapshot.openOrders,
    algoOrders: snapshot.algoOrders,
    stepOf: deps.stepOf,
    tickOf: (s) => deps.market.filterOf(s)?.tickSize,
  });

  const counted = all.filter(
    (f) => (memory.touched.get(f.symbol) ?? -Infinity) < snapshot.t
  );

  const countedKeys = new Set(counted.map((f) => `${f.kind}|${f.symbol}`));
  for (const key of countedKeys) {
    if (!memory.findings.has(key)) {
      memory.findings.set(key, snapshot.readT);
    }
  }
  for (const key of memory.findings.keys()) {
    if (!countedKeys.has(key)) {
      memory.findings.delete(key);
    }
  }

  if (state.halted === false) {
    for (const f of counted) {
      const firstSeen = memory.findings.get(`${f.kind}|${f.symbol}`);
      if (firstSeen !== undefined && snapshot.t - firstSeen >= deps.live.settleMs) {
        let reason: LiveHaltReason | null = null;
        if (
          f.kind === 'unknown_position' ||
          f.kind === 'missing_position' ||
          f.kind === 'wrong_side' ||
          f.kind === 'qty_above_entry'
        ) {
          reason = 'position_mismatch';
        } else if (
          f.kind === 'unexpected_order' ||
          f.kind === 'unexpected_algo' ||
          f.kind === 'stop_mismatch'
        ) {
          reason = 'open_order_on_venue';
        } else if (f.kind === 'stop_missing') {
          // A held coin whose stop the venue does not show, on two reads settleMs apart, with no
          // step of this pass having touched it. The steps keep trying to place it. Entries stop.
          reason = 'stop_refused';
        }

        if (reason !== null) {
          const now = deps.now();
          const set = await deps.store.haltLive({ venue, reason, now });
          deps.log('live_halt', {
            reason,
            symbol: f.symbol,
            kind: f.kind,
            detail: f.detail,
            first: set,
            set,
          });
          await deps.audit('live_halt', f.symbol, {
            reason,
            kind: f.kind,
            detail: f.detail,
            set,
          });
          break;
        }
      }
    }
  }

  const reconcileKey = counted
    .map((f) => `${f.kind}|${f.symbol}`)
    .sort()
    .join(',');
  if (
    reconcileKey !== memory.reconcileKey ||
    memory.reconcileAt === null ||
    deps.now() - memory.reconcileAt >= deps.live.reconcileEveryMs
  ) {
    const now = deps.now();
    await deps.store.recordLiveReconcile({
      venue,
      now,
      ok: counted.length === 0,
      findings: counted,
    });
    memory.reconcileAt = now;
    memory.reconcileKey = reconcileKey;
  }

  // 9. Naked coins
  const nakedSymbols = snapshot.positions
    .filter((p) => {
      const hasStop = snapshot.algoOrders.some(
        (a) => a.symbol === p.symbol && a.reduceOnly === true && a.type === 'STOP_MARKET'
      );
      if (hasStop) return false;
      return (memory.touched.get(p.symbol) ?? -Infinity) < snapshot.t;
    })
    .map((p) => p.symbol);

  const naked = [...new Set(nakedSymbols)].sort();
  const nakedKey = naked.join(',');
  if (nakedKey !== memory.nakedKey) {
    await deps.store.setLiveNaked({ venue, symbols: naked, now: deps.now() });
    memory.nakedKey = nakedKey;
  }

  // 10. Return the report
  return {
    ok: true,
    active: trades.length,
    planned,
    skipped,
    results,
    findings: counted,
    naked,
    flatten,
  };
}
