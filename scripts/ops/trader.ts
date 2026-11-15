/**
 * Operator and AI session CLI for the trader engine.
 *
 * This CLI places no order and changes no rule, cap, or engine version.
 * Control commands only set flags in the database that the unattended
 * engine loop reads.
 *
 * Usage examples:
 *   trader.ts status
 *   trader.ts account --book control
 *   trader.ts evaluate SOLUSDT
 *   trader.ts performance --book control --from 2026-12-01
 *   trader.ts flatten --caller owner
 *
 * Running inside the engine container:
 *   docker exec crypto-trader-paper node_modules/.bin/tsx scripts/ops/trader.ts status
 */

import mongoose from 'mongoose';
import { connectDB } from '@/lib/mongodb';
import { fetchDepth } from '@/lib/binance-futures';
import { intervalToMs } from '@/lib/intervals';
import {
  parseTraderArgs,
  TRADER_USAGE,
  type ParsedCli,
  type TraderCommand,
} from '@/lib/trader/cli-core';
import { viewBook, type MarkQuote } from '@/lib/trader/engine-account';
import { scorePerpBars } from '@/lib/trader/perp-score';
import { explainOrder, getPerformance, getStatus } from '@/lib/trader/queries';
import { CONTROL_RULE, controlEntries, type RuleScore } from '@/lib/trader/rules';
import {
  appendAudit,
  getAccount,
  getScore,
  listAudit,
  listFills,
  listFunding,
  listOrders,
  listPositions,
  listScores,
  patchEngineState,
  sumRealised,
} from '@/lib/trader/store';
import { ENGINE_CHANGES, ENGINE_VERSION } from '@/lib/trader/version';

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

const CONTROL_COMMANDS = new Set(['pause', 'resume', 'kill', 'unkill', 'flatten']);

/** Runs one parsed command against the connected database and returns the object to print. */
export async function runTraderCommand(parsed: ParsedCli, deps: TraderCliDeps): Promise<unknown> {
  const now = deps.now();
  const command = parsed.command;
  let result: unknown;

  switch (command.name) {
    case 'status': {
      const status = await getStatus(now);
      result = { ...status, engineVersionOfCode: ENGINE_VERSION };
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
      let score = null;
      if (exp.order.signalBarT !== null) {
        score = await getScore({
          symbol: exp.order.symbol,
          interval: CONTROL_RULE.interval,
          barT: exp.order.signalBarT,
          engineVersion: ENGINE_VERSION,
        });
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
      result = {
        symbol: command.symbol,
        barT,
        outcome,
        decision,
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
  }

  const commandBook = 'book' in command && command.book ? command.book : null;
  const commandSymbol = 'symbol' in command && command.symbol ? command.symbol : null;

  await appendAudit({
    t: now,
    kind: 'cli_call',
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
      kind: command.name,
      caller: parsed.caller,
      engineVersion: ENGINE_VERSION,
      book: null,
      symbol: null,
      detail: {
        command: command.name,
        args: extractCommandArgs(command),
      },
    });
  }

  return result;
}

export async function main(argv: readonly string[]): Promise<number> {
  let parsed: ParsedCli;
  try {
    parsed = parseTraderArgs(argv, Date.now());
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    console.error(message);
    console.error(TRADER_USAGE);
    return 2;
  }

  let connected = false;
  try {
    // Read-only towards the production collections: no index or collection command is sent to them.
    mongoose.set('autoIndex', false);
    mongoose.set('autoCreate', false);
    await connectDB();
    connected = true;

    const deps: TraderCliDeps = {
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

    const result = await runTraderCommand(parsed, deps);
    console.log(JSON.stringify(result, null, 2));
    return 0;
  } catch (err) {
    let message = 'internal error';
    if (err instanceof TypeError || err instanceof RangeError) {
      message = err.message;
    }
    console.error(JSON.stringify({ error: message }));
    return 1;
  } finally {
    if (connected) {
      try {
        await mongoose.disconnect();
      } catch {
        // Disconnect failure is suppressed
      }
    }
  }
}

if (require.main === module) {
  main(process.argv.slice(2))
    .then((code) => {
      process.exit(code);
    })
    .catch(() => {
      process.exit(1);
    });
}
