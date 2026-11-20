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
import { parseTraderArgs, TRADER_USAGE, type ParsedCli } from '@/lib/trader/cli-core';
import {
  defaultTraderDeps,
  runTraderCommand,
  type TraderCliDeps,
} from '@/lib/trader/commands';
import { writeFully } from '@/lib/write-fully';

export { runTraderCommand, type TraderCliDeps };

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

    const result = await runTraderCommand(parsed, defaultTraderDeps(), 'cli');
    await writeFully(`${JSON.stringify(result, null, 2)}\n`);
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
