import { fetchDepth } from '@/lib/binance-futures';
import { intervalToMs } from '@/lib/intervals';
import type { ParsedCli, TraderCommand } from '@/lib/trader/cli-core';
import {
  getDemoState,
  haltDemo,
  listDemoOrders,
  requestDemoFlatten,
  sumDemoPositions,
  unhaltDemo,
} from '@/lib/trader/demo/store';
import { summariseDemo } from '@/lib/trader/demo/plan';
import {
  getLiveState,
  haltLive,
  requestLiveFlatten,
  unhaltLive,
} from '@/lib/trader/live/state-store';
import {
  getLiveTrade,
  listActiveLiveTrades,
  listFinishedLiveTrades,
} from '@/lib/trader/live/trade-store';
import { listLiveOrdersOfTrade, listOpenLiveOrders } from '@/lib/trader/live/order-store';
import { liveTradeFigures, type LiveTradeFigures } from '@/lib/trader/live/figures';
import { LIVE_VENUES } from '@/lib/trader/live/types';
import { summariseLive } from '@/lib/trader/live/summary';
import { viewBook, type MarkQuote } from '@/lib/trader/engine-account';
import { scorePerpBars } from '@/lib/trader/perp-score';
import { explainOrder, getPerformance, getStatus } from '@/lib/trader/queries';
import { getReading, listReadingWindow } from '@/lib/trader/readings-store';
import { CONTROL_RULE, controlEntries, type RuleScore } from '@/lib/trader/rules';
import { BOOK_RULES, P1A_RULE, tailEntries, type TailDetail, type TailReadingKind, type TailRuleConfig } from '@/lib/trader/rules-tail';
import { flipEntries, type FlipDetail } from '@/lib/trader/rules-flip';
import { readingOf } from '@/lib/trader/reading-kinds';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';
import {
  CLOSED_SIGNALS_READ_CAP,
  countSignalPosts,
  getSignalState,
  listClosedSignals,
  listSignals,
  setSignalMuted,
} from '@/lib/trader/signals/store';
import { summariseSignals } from '@/lib/trader/signals/record';
import { SIGNAL_RULES } from '@/lib/trader/signals/types';
import { trendOfComponents } from '@/lib/trader/trend-readings';
import { PAIR_EXIT_GRACE_MS, PAIR_SIGNALS, pairFollower, pairReport } from '@/lib/trader/pairs';

import {
  appendAudit,
  getAccount,
  getScore,
  listAudit,
  listFills,
  listFunding,
  listOrders,
  listPairRows,
  listPositions,
  listScores,
  patchEngineState,
  sumRealised,
} from '@/lib/trader/store';
import { ENGINE_CHANGES, ENGINE_VERSION } from '@/lib/trader/version';

/** The follower summary and the pair report's follower block read at most this many finished trades per venue. */
const LIVE_SUMMARY_CAP = 200;
/** A trade id is the paper position id, a UUID; the store refuses anything else. */
const LIVE_TRADE_ID_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

/** 'web' is the admin pages' read path: read commands only, never a control, and no audit row. */
export type TraderCallVia = 'cli' | 'api' | 'web';

/**
 * The commands the web pages may run (owner 2026-11-21: "no trade actions should happen in the website").
 * Pinned on its own, not derived from READ_COMMANDS: evaluate scores bars and calls outside services, and
 * account asks the venue for a quote per open coin and returns a book's equity, and performance selects positions
 * by exit time across engine versions and returns a book's net P&L (Opus reviews 2026-11-21).
 */
export const WEB_READ_COMMANDS = [
  'status',
  'positions',
  'orders',
  'fills',
  'funding',
  'scores',
  'explain',
  'audit',
  'changes',
  'demo',
  'signals',
  'pairs',
  'live',
] as const;

const WEB_READ_SET: ReadonlySet<string> = new Set(WEB_READ_COMMANDS);

export interface TraderCliDeps {
  now: () => number;
  /** The perpetual's best bid and ask for a symbol from the venue, or null. Used by account only. */
  fetchTop: (symbol: string) => Promise<{ bid: number; ask: number } | null>;
  /** Used by evaluate only. */
  scoreBars: typeof import('@/lib/trader/perp-score').scorePerpBars;
}

function extractCommandArgs(command: TraderCommand): Record<string, unknown> {
  const args: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(command)) {
    if (key !== 'name' && value !== undefined) {
      args[key] = value;
    }
  }
  return args;
}

const CONTROL_COMMANDS = new Set([
  'pause',
  'resume',
  'kill',
  'unkill',
  'flatten',
  'demo-halt',
  'demo-flatten',
  'demo-unhalt',
  'live-halt',
  'live-flatten',
  'live-unhalt',
  'signals-mute',
  'signals-unmute',
]);

/** Commands only the CLI may run. The HTTP parser never produces them; this is the second wall. */
const CLI_ONLY_COMMANDS: ReadonlySet<string> = new Set(['unkill', 'demo-unhalt', 'live-unhalt', 'signals-unmute']);

/** Thrown before any read or write when an HTTP caller reaches a command that is CLI only. */
export class CliOnlyCommandError extends Error {
  constructor() {
    super('This command is available from the CLI only');
    this.name = 'CliOnlyCommandError';
  }
}

/** Thrown before any read or write when the web path reaches a command outside WEB_READ_COMMANDS. */
export class WebReadOnlyError extends Error {
  constructor(name: string) {
    super(`The web pages may only read: ${name} is refused`);
    this.name = 'WebReadOnlyError';
  }
}

/** Runs one parsed command against the connected database and returns the object to send back. */
export async function runTraderCommand(
  parsed: ParsedCli,
  deps: TraderCliDeps,
  /** Required on purpose: 'cli' is the privileged side (it may undo a kill), so it is never a default. */
  via: TraderCallVia
): Promise<unknown> {
  if (via !== 'cli' && via !== 'api' && via !== 'web') {
    throw new RangeError(`Unsupported via: ${via}`);
  }
  if (via === 'web' && !WEB_READ_SET.has(parsed.command.name)) {
    throw new WebReadOnlyError(parsed.command.name);
  }
  if (via !== 'cli' && CLI_ONLY_COMMANDS.has(parsed.command.name)) {
    throw new CliOnlyCommandError();
  }

  const now = deps.now();
  const command = parsed.command;
  let result: unknown;

  switch (command.name) {
    case 'status': {
      const status = await getStatus(now);
      // What the running engine said when it last started: its version, and whether it keeps the
      // readings history (false switches the trend rule off until an operator has repaired the index).
      const starts = await listAudit({ kind: 'engine_start', limit: 1 });
      const start = starts[0] ?? null;
      const startDetail = (start?.detail ?? {}) as { appendReadings?: unknown };
      result = {
        ...status,
        engineVersionOfCode: ENGINE_VERSION,
        lastStart:
          start === null
            ? null
            : {
                t: start.t,
                engineVersion: start.engineVersion,
                appendReadings: typeof startDetail.appendReadings === 'boolean' ? startDetail.appendReadings : null,
              },
      };
      break;
    }
    case 'account': {
      const accountDoc = await getAccount(command.book);
      if (!accountDoc) {
        result = { book: command.book, account: null };
        break;
      }
      const open = await listPositions({ book: command.book, status: 'open', limit: 1000 });
      const realised = await sumRealised(command.book);

      const quotesMap = new Map<string, MarkQuote | null>();
      for (const pos of open) {
        if (!quotesMap.has(pos.symbol)) {
          const top = await deps.fetchTop(pos.symbol);
          if (top) {
            quotesMap.set(pos.symbol, { bid: top.bid, ask: top.ask, t: now });
          } else {
            quotesMap.set(pos.symbol, null);
          }
        }
      }

      const view = viewBook({
        startBalance: accountDoc.startBalance,
        realisedClosed: realised.realisedPnl,
        open,
        quotes: quotesMap,
        now,
        maxMarkAgeMs: 60_000,
      });

      let fundingPaidOpen = 0;
      let feesPaidOpen = 0;
      for (const pos of open) {
        fundingPaidOpen += pos.funding ?? 0;
        feesPaidOpen += pos.fees ?? 0;
      }

      result = {
        book: command.book,
        startBalance: accountDoc.startBalance,
        leverage: accountDoc.leverage,
        dayKey: accountDoc.dayKey,
        equityAtDayStart: accountDoc.equityAtDayStart,
        dayLowEquity: accountDoc.dayLowEquity,
        realisedClosed: realised.realisedPnl,
        closedPositions: realised.closed,
        view,
        fundingPaidOpen,
        feesPaidOpen,
      };
      break;
    }
    case 'positions': {
      result = await listPositions({
        book: command.book,
        status: command.status,
        limit: command.limit ?? 100,
      });
      break;
    }
    case 'orders': {
      result = await listOrders({
        book: command.book,
        status: command.status,
        fromMs: command.fromMs,
        toMs: command.toMs,
        limit: command.limit ?? 100,
      });
      break;
    }
    case 'fills': {
      result = await listFills({
        book: command.book,
        fromMs: command.fromMs,
        toMs: command.toMs,
        limit: command.limit ?? 100,
      });
      break;
    }
    case 'funding': {
      result = await listFunding({
        book: command.book,
        fromMs: command.fromMs,
        toMs: command.toMs,
        limit: command.limit ?? 100,
      });
      break;
    }
    case 'scores': {
      result = await listScores({
        symbol: command.symbol,
        fromMs: command.fromMs,
        toMs: command.toMs,
        limit: command.limit ?? 100,
      });
      break;
    }
    case 'explain': {
      const exp = await explainOrder(command.orderId);
      if (!exp) {
        result = null;
        break;
      }
      // The score row is the one the order was decided on: the bar of the order's own rule, written
      // by the engine version that placed it (not the version of this code).
      const rule = BOOK_RULES.find((r) => r.ruleId === exp.order.ruleId) ?? null;
      const interval = rule?.interval ?? CONTROL_RULE.interval;
      let score = null;
      if (exp.order.signalBarT !== null) {
        score = await getScore({
          symbol: exp.order.symbol,
          interval,
          barT: exp.order.signalBarT,
          engineVersion: exp.order.engineVersion,
        });
      }
      if (rule?.kind === 'tail' && exp.order.signalBarT !== null) {
        // A tail rule's decision also rested on the cutoffs, kept in the evaluate row of its bar.
        // The row is the newest one written no later than the order: the engine stamps both with
        // the time of the same tick, and a bar evaluated again after a restart writes a later row.
        const barClose = exp.order.signalBarT + intervalToMs(interval);
        const rows = await listAudit({
          kind: 'evaluate',
          fromMs: barClose,
          toMs: Math.min(barClose + rule.maxEntryDelayMs, exp.order.createdAt) + 1,
          limit: 100,
        });
        let tail: (TailDetail & { scorerVersion: number | null }) | null = null;
        for (const row of rows) {
          const detail = row.detail as {
            barT?: unknown;
            tail?: { scorerVersion?: unknown; coins?: unknown };
          };
          if (row.book !== exp.order.book || detail.barT !== exp.order.signalBarT || !Array.isArray(detail.tail?.coins)) {
            continue;
          }
          const coin = (detail.tail.coins as TailDetail[]).find((c) => c?.symbol === exp.order.symbol);
          if (coin) {
            const version = detail.tail.scorerVersion;
            tail = { ...coin, scorerVersion: typeof version === 'number' ? version : null };
            break;
          }
        }
        result = { ...exp, score, tail };
        break;
      }
      if (rule?.kind === 'flip' && exp.order.signalBarT !== null) {
        // A flip rule's decision rested on the two directions and the trend, kept in the evaluate
        // row of its bar. The row is found as a tail rule's row is.
        const barClose = exp.order.signalBarT + intervalToMs(interval);
        const rows = await listAudit({
          kind: 'evaluate',
          fromMs: barClose,
          toMs: Math.min(barClose + rule.maxEntryDelayMs, exp.order.createdAt) + 1,
          limit: 100,
        });
        let flip: (FlipDetail & { scorerVersion: number | null }) | null = null;
        for (const row of rows) {
          const detail = row.detail as {
            barT?: unknown;
            flip?: { scorerVersion?: unknown; coins?: unknown };
          };
          if (row.book !== exp.order.book || detail.barT !== exp.order.signalBarT || !Array.isArray(detail.flip?.coins)) {
            continue;
          }
          const coin = (detail.flip.coins as FlipDetail[]).find((c) => c?.symbol === exp.order.symbol);
          if (coin) {
            const version = detail.flip.scorerVersion;
            flip = { ...coin, scorerVersion: typeof version === 'number' ? version : null };
            break;
          }
        }
        result = { ...exp, score, flip };
        break;
      }
      result = { ...exp, score };
      break;
    }
    case 'performance': {
      result = await getPerformance({
        book: command.book,
        fromMs: command.fromMs,
        toMs: command.toMs,
      });
      break;
    }
    case 'audit': {
      result = await listAudit({
        kind: command.kind,
        fromMs: command.fromMs,
        toMs: command.toMs,
        limit: command.limit ?? 100,
      });
      break;
    }
    case 'pairs': {
      // The pair report of a signal's two twins (engine version 3): counts always, means only at 100
      // closed pairs. Read only. From the start of time to now unless a span is given.
      const twins = PAIR_SIGNALS[command.signal];
      const fromMs = command.fromMs ?? 0;
      const toMs = command.toMs ?? now;
      const rows = await listPairRows({
        books: [twins.staticBook, twins.dynamicBook],
        fromMs,
        toMs,
        exitGraceMs: PAIR_EXIT_GRACE_MS,
      });
      // With a venue the report gains the follower's own result on the dynamic book. Without one it is unchanged.
      // The store lists the venue's newest finished trades of every book (it has no book filter), so the block says what it covered.
      const followerPart = command.venue
        ? pairFollower({
            venue: command.venue,
            dynamicBook: twins.dynamicBook,
            finished: await listFinishedLiveTrades(command.venue, LIVE_SUMMARY_CAP),
            cap: LIVE_SUMMARY_CAP,
            fromMs: command.fromMs,
            toMs: command.toMs,
          })
        : {};
      result = {
        signal: command.signal,
        fromMs,
        toMs,
        ...pairReport({ staticBook: twins.staticBook, dynamicBook: twins.dynamicBook, ...rows }),
        ...followerPart,
      };
      break;
    }
    case 'changes': {
      result = ENGINE_CHANGES;
      break;
    }
    case 'evaluate': {
      const barMs = intervalToMs(CONTROL_RULE.interval);
      const barT = Math.floor(now / barMs) * barMs - barMs;
      const outcomes = await deps.scoreBars({
        symbols: [command.symbol],
        barT,
        now,
        paceMs: 0,
      });
      const outcome = outcomes[0] ?? null;
      const scoreVal = outcome && outcome.status === 'scored' ? outcome.score : null;
      const scores: RuleScore[] = [{ symbol: command.symbol, barT, score: scoreVal }];
      const decision = controlEntries({
        config: CONTROL_RULE,
        barT,
        now: barT + barMs,
        scores,
        open: [],
        pendingEntrySymbols: [],
      });
      // The tail rules on the same dry outcome: each rule's reading is its own kind of the outcome
      // (the engine takes it from the row it stores), ranked against the stored readings of that
      // kind of the bars before. A window is read once per kind and length.
      const dryRow =
        outcome &&
        outcome.status === 'scored' &&
        Number.isFinite(outcome.score) &&
        Number.isInteger(outcome.inputs.candles) &&
        outcome.inputs.candles >= 1
          ? outcome
          : null;
      const windows = new Map<string, { history: Array<{ barT: number; value: number }>; error: string | null }>();
      const windowOf = async (rule: TailRuleConfig, kind: TailReadingKind) => {
        const key = `${kind}|${rule.lookbackBars}`;
        let read = windows.get(key);
        if (read === undefined) {
          try {
            read = {
              history: await listReadingWindow({
                symbol: command.symbol,
                interval: rule.interval,
                kind,
                scorerVersion: SCORER_CONFIG_VERSION,
                fromBarT: barT - rule.lookbackBars * barMs,
                toBarT: barT - barMs,
              }),
              error: null,
            };
          } catch (err) {
            read = { history: [], error: err instanceof Error ? err.message : String(err) };
          }
          windows.set(key, read);
        }
        return read;
      };
      const valueOf = (kind: TailReadingKind): number | null =>
        dryRow === null ? null : kind === 'trend' ? trendOfComponents(dryRow.components) : readingOf(kind, dryRow);
      const dryTail = async (rule: TailRuleConfig) => {
        let value = valueOf(rule.reading);
        let history: Array<{ barT: number; value: number }> = [];
        let windowError: string | null = null;
        if (value !== null) {
          const read = await windowOf(rule, rule.reading);
          if (read.error !== null) {
            value = null;
            windowError = read.error;
          } else {
            history = read.history;
          }
        }
        // A gated rule: the gate reading and its window, read as the engine reads them.
        let gate: { reading: number | null; history: Array<{ barT: number; value: number }> | null } | undefined;
        let gateWindowError: string | null = null;
        if (rule.gate !== undefined) {
          let gateValue = valueOf(rule.gate.reading);
          let gateHistory: Array<{ barT: number; value: number }> | null = null;
          if (value !== null && gateValue !== null) {
            const read = await windowOf(rule, rule.gate.reading);
            if (read.error !== null) {
              gateValue = null;
              gateWindowError = read.error;
            } else {
              gateHistory = read.history;
            }
          }
          gate = { reading: gateValue, history: gateHistory };
        }
        const dryDecision = tailEntries({
          config: rule,
          barT,
          now: barT + barMs,
          readings: [{ symbol: command.symbol, barT, reading: value, history, ...(gate !== undefined ? { gate } : {}) }],
          open: [],
          pendingEntrySymbols: [],
        });
        return {
          value,
          windowError,
          gate: rule.gate !== undefined ? { reading: rule.gate.reading, value: gate?.reading ?? null, windowError: gateWindowError } : null,
          decision: dryDecision,
        };
      };
      const p1a = await dryTail(P1A_RULE);
      const reading = p1a.value;
      const windowError = p1a.windowError;
      const tailDecision = p1a.decision;
      // Every tail rule's dry decision on its own reading and window. A dynamic twin's stop distance
      // and exits are not dry run here: its entries also need the bar's stop unit.
      const tails: Array<Record<string, unknown>> = [];
      for (const r of BOOK_RULES) {
        if (r.kind !== 'tail') {
          continue;
        }
        const dry = await dryTail(r);
        tails.push({
          book: r.book,
          ruleId: r.ruleId,
          managed: r.managed !== undefined,
          reading: r.reading,
          value: dry.value,
          windowError: dry.windowError,
          ...(dry.gate !== null ? { gate: dry.gate } : {}),
          decision: dry.decision,
        });
      }
      // Every flip rule's dry decision: the direction and the trend of the same dry outcome, and the
      // stored direction of the bar before, read once. A dynamic twin's exits are not dry run here.
      const flips: Array<Record<string, unknown>> = [];
      if (BOOK_RULES.some((r) => r.kind === 'flip')) {
        const direction = dryRow === null ? null : readingOf('supertrend', dryRow);
        const trend = valueOf('trend');
        let previous: number | null = null;
        let previousError: string | null = null;
        if (direction !== null) {
          try {
            const row = await getReading({
              symbol: command.symbol,
              interval: CONTROL_RULE.interval,
              kind: 'supertrend',
              scorerVersion: SCORER_CONFIG_VERSION,
              barT: barT - barMs,
            });
            previous = row ? row.value : null;
          } catch (err) {
            previousError = err instanceof Error ? err.message : String(err);
          }
        }
        for (const r of BOOK_RULES) {
          if (r.kind !== 'flip') {
            continue;
          }
          flips.push({
            book: r.book,
            ruleId: r.ruleId,
            managed: r.managed !== undefined,
            direction,
            previous,
            previousError,
            trend,
            decision: flipEntries({
              config: r,
              barT,
              now: barT + barMs,
              readings: [{ symbol: command.symbol, barT, direction, previous, trend }],
              open: [],
              pendingEntrySymbols: [],
            }),
          });
        }
      }
      result = {
        symbol: command.symbol,
        barT,
        outcome,
        decision,
        tail: {
          book: P1A_RULE.book,
          ruleId: P1A_RULE.ruleId,
          reading,
          scorerVersion: SCORER_CONFIG_VERSION,
          windowError,
          decision: tailDecision,
        },
        tails,
        flips,
        note: 'dry run on perpetual bars, nothing stored',
      };
      break;
    }
    case 'pause': {
      result = await patchEngineState({
        paused: true,
        changedBy: parsed.caller,
        changedAt: now,
      });
      break;
    }
    case 'resume': {
      result = await patchEngineState({
        paused: false,
        changedBy: parsed.caller,
        changedAt: now,
      });
      break;
    }
    case 'kill': {
      result = await patchEngineState({
        killed: true,
        changedBy: parsed.caller,
        changedAt: now,
      });
      break;
    }
    case 'unkill': {
      result = await patchEngineState({
        killed: false,
        changedBy: parsed.caller,
        changedAt: now,
      });
      break;
    }
    case 'flatten': {
      result = await patchEngineState({
        paused: true,
        flattenRequestedAt: now,
        changedBy: parsed.caller,
        changedAt: now,
      });
      break;
    }
    case 'demo': {
      const toMs = command.toMs ?? now + 1;
      const fromMs = command.fromMs ?? toMs - 7 * 86_400_000;
      const [state, positions, windowRows] = await Promise.all([
        getDemoState(),
        sumDemoPositions(),
        listDemoOrders({ fromMs, toMs, limit: 1000 }),
      ]);
      result = {
        state,
        positions,
        fromMs,
        toMs,
        summary: summariseDemo(windowRows),
        /** True when the summary read its full 1000 rows, so the window may hold more. */
        truncated: windowRows.length === 1000,
        rows: windowRows.slice(0, command.limit ?? 50),
        note: 'venue fills are on the DEMO venue, whose order book is not the live one',
      };
      break;
    }
    // The two demo controls send NO index command, on purpose. A halt must not depend on anything
    // else succeeding: an index build fails when the state collection already holds two rows, and
    // the halt behind it would never happen. The store is safe without the index (haltDemo never
    // inserts a second row, getDemoState is halted when any row is, unhaltDemo clears every row),
    // and the follower's service builds the indexes when it starts.
    case 'demo-halt': {
      const changed = await haltDemo({ reason: 'operator', now });
      result = { changed, state: await getDemoState() };
      break;
    }
    case 'demo-flatten': {
      // Halt first: from here on the follower plans and sends nothing but the flatten itself, and
      // only the CLI (demo-unhalt) lets it run again.
      const changed = await haltDemo({ reason: 'flatten', now });
      const state = await requestDemoFlatten({ caller: parsed.caller, now });
      result = { haltChanged: changed, state };
      break;
    }
    case 'demo-unhalt': {
      result = await unhaltDemo({ caller: parsed.caller, now });
      break;
    }
    // The three live controls send NO index command, on purpose, like the demo controls.
    case 'live': {
      const venuesToQuery = command.venue ? [command.venue] : LIVE_VENUES;
      if (command.tradeId !== undefined) {
        // One trade by its id (the paper position id), per venue: its row, its figures with the exit price read from
        // its orders. A malformed id has no row.
        const tradeId = command.tradeId;
        const venues = await Promise.all(
          venuesToQuery.map(async (venue) => {
            const trade = LIVE_TRADE_ID_REGEX.test(tradeId) ? await getLiveTrade(venue, tradeId) : null;
            const orders = trade ? await listLiveOrdersOfTrade(venue, tradeId) : [];
            return { venue, trade, figures: trade ? liveTradeFigures(trade, orders) : null };
          })
        );
        result = { tradeId, venues };
        break;
      }
      const venues = await Promise.all(
        venuesToQuery.map(async (venue) => {
          const [state, active, finished, openOrders] = await Promise.all([
            getLiveState(venue),
            listActiveLiveTrades(venue),
            listFinishedLiveTrades(venue, LIVE_SUMMARY_CAP),
            listOpenLiveOrders(venue),
          ]);
          const shown = finished.slice(0, command.limit ?? 20);
          // One indexed order read per shown finished trade: at most `limit` (the web asks for 100) per call.
          const shownOrders = await Promise.all(shown.map((t) => listLiveOrdersOfTrade(venue, t.tradeId)));
          const activeFigures: Record<string, LiveTradeFigures> = {};
          for (const t of active) activeFigures[t.tradeId] = liveTradeFigures(t);
          const finishedFigures: Record<string, LiveTradeFigures> = {};
          shown.forEach((t, i) => {
            finishedFigures[t.tradeId] = liveTradeFigures(t, shownOrders[i]);
          });
          return {
            venue,
            state,
            active,
            summary: summariseLive(finished),
            finished: shown,
            openOrders,
            activeFigures,
            finishedFigures,
            /** The summary covers at most the last `cap` finished trades. */
            summaryWindow: { finishedRead: finished.length, cap: LIVE_SUMMARY_CAP },
          };
        })
      );
      result = {
        venues,
        note: 'the venue demo is the DEMO venue, whose order book is not the live one. Nothing here validates a rule.',
      };
      break;
    }
    case 'live-halt': {
      const venuesToHalt = command.venue ? [command.venue] : LIVE_VENUES;
      const venues = [];
      for (const venue of venuesToHalt) {
        const changed = await haltLive({ venue, reason: 'operator', now });
        const state = await getLiveState(venue);
        venues.push({ venue, changed, state });
      }
      result = { venues };
      break;
    }
    case 'live-flatten': {
      const haltChanged = await haltLive({ venue: command.venue, reason: 'flatten', now });
      const state = await requestLiveFlatten({ venue: command.venue, caller: parsed.caller, now });
      result = { venue: command.venue, haltChanged, state };
      break;
    }
    case 'live-unhalt': {
      result = await unhaltLive({ venue: command.venue, caller: parsed.caller, now });
      break;
    }
    case 'signals': {
      const [state, posts, latest] = await Promise.all([
        getSignalState(),
        countSignalPosts(),
        listSignals({ limit: command.limit ?? 20 }),
      ]);
      // One record per rule: each counts the closed signals of its own rule, as the close messages do.
      const records = await Promise.all(
        SIGNAL_RULES.map(async (rule) => {
          const closed = await listClosedSignals({ book: rule.book });
          return {
            rule: rule.tag,
            book: rule.book,
            ruleId: rule.ruleId,
            record: summariseSignals(closed),
            /** True when the record reached the read cap, so it covers the newest signals only. */
            truncated: closed.length >= CLOSED_SIGNALS_READ_CAP,
          };
        })
      );
      result = {
        state,
        posts,
        records,
        /** How the reasons of the signals listed below were built (the listed ones only, not all of the record). */
        reasons: {
          recomputed: latest.filter((s) => s.reasons?.source === 'recomputed').length,
          categories: latest.filter((s) => s.reasons?.source === 'categories').length,
          parityFailed: latest.filter((s) => s.reasons?.parityOk === false).length,
        },
        signals: latest,
        note: 'the four levels are an overlay: the paper trades of CONTROL and P1-A have no target and no stop, T80-DYN has a real stop and its TP levels are an overlay. The SL1 and SL2 counts of the T80-DYN record are touches of the overlay levels, not stop-outs. These records validate nothing. A signal`s score is the v8 composite of its bar for every rule (the trend rules P1-A and T80-DYN decide on the trend reading, which is in their reasons).',
      };
      break;
    }
    case 'signals-mute': {
      result = await setSignalMuted({ muted: true, caller: parsed.caller, now });
      break;
    }
    case 'signals-unmute': {
      result = await setSignalMuted({ muted: false, caller: parsed.caller, now });
      break;
    }
  }

  // A web read changes nothing and the pages poll it every 30 s, so it leaves no audit row.
  if (via === 'web') {
    return result;
  }

  const commandBook = 'book' in command && command.book ? command.book : null;
  const commandSymbol = 'symbol' in command && command.symbol ? command.symbol : null;

  await appendAudit({
    t: now,
    kind: via === 'cli' ? 'cli_call' : 'api_call',
    caller: parsed.caller,
    engineVersion: ENGINE_VERSION,
    book: commandBook,
    symbol: commandSymbol,
    detail: {
      command: command.name,
      args: extractCommandArgs(command),
    },
  });

  if (CONTROL_COMMANDS.has(command.name)) {
    await appendAudit({
      t: now,
      kind: command.name.replace(/-/g, '_'),
      caller: parsed.caller,
      engineVersion: ENGINE_VERSION,
      book: null,
      symbol: null,
      // `via` tells a control that came over HTTP from one typed in the CLI under the same label.
      detail: {
        command: command.name,
        args: extractCommandArgs(command),
        via,
      },
    });
  }

  return result;
}

/** The production dependencies: the clock, the venue's top of book through fetchDepth, the perp scorer. */
export function defaultTraderDeps(): TraderCliDeps {
  return {
    now: () => Date.now(),
    fetchTop: async (symbol: string) => {
      try {
        const depth = await fetchDepth(symbol, 5);
        const bid = depth.bids[0]?.[0];
        const ask = depth.asks[0]?.[0];
        if (
          typeof bid === 'number' &&
          Number.isFinite(bid) &&
          typeof ask === 'number' &&
          Number.isFinite(ask)
        ) {
          return { bid, ask };
        }
        return null;
      } catch {
        return null;
      }
    },
    scoreBars: scorePerpBars,
  };
}
