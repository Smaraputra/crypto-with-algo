/**
 * Probe of the Binance USDT-M DEMO venue for the leveraged follower.
 *
 * The follower's client (src/lib/execution/binance-venue-*.ts) was written from the venue's
 * documentation. Several answers it depends on are not documented well enough to trust: what the
 * answer of a conditional (algo) order and of its cancel look like, which code an unknown algo order
 * gives, what a triggered stop looks like, whether a reduce-only stop goes away when the position
 * closes. This script asks the venue itself, with one tiny position on one coin, and prints every
 * raw answer as a JSON line.
 *
 * Safety:
 *  - The venue is the constant 'demo'. There is no argument, variable or flag that makes it 'live'.
 *  - Without --execute it only reads. With --execute it places orders of about 8 USDT of notional
 *    at 5x on the DEMO account whose key is in BINANCE_TRIAL_API_KEY and BINANCE_TRIAL_API_SECRET.
 *  - It refuses to place anything unless the account shows no position and no order of any kind.
 *  - It ends by closing what it opened, cancelling what it placed, and reading the account flat.
 *  - It prints no key. The account alias of a balance row is removed from what it prints.
 *
 * Run it in its own container, never in a running service:
 *   node_modules/.bin/tsx scripts/ops/venue-probe.ts                       (reads only)
 *   node_modules/.bin/tsx scripts/ops/venue-probe.ts --execute             (reads, then the order steps)
 *   node_modules/.bin/tsx scripts/ops/venue-probe.ts --execute --symbol XRPUSDT --other ADAUSDT
 *   node_modules/.bin/tsx scripts/ops/venue-probe.ts --execute --trigger-only   (only the stop that triggers)
 *
 * Exit codes: 0 finished, 1 a step failed in a way that left the account to be checked by hand
 * (the last lines say what it holds), 2 usage or missing key, 3 the account was not clean.
 */

import { roundToStep, roundToTick } from '@/lib/execution/binance-demo';
import {
  VenueError,
  VenueTransport,
  venueOutcome,
  type Venue,
  type VenueParam,
} from '@/lib/execution/binance-venue-core';
import { VenueReads, type VenueRequester } from '@/lib/execution/binance-venue-reads';
import { VENUE_SYMBOL_PATTERN, VenueWrites } from '@/lib/execution/binance-venue-writes';

/** The only venue this script ever talks to. */
export const PROBE_VENUE: Venue = 'demo';
/** Leverage of the probe position. */
export const PROBE_LEVERAGE = 5;
/** Target notional of the probe position in USDT (raised to the coin's minimum when that is higher). */
export const PROBE_NOTIONAL = 8;
/** The probe never sends an order above this notional, whatever the venue's filters say. */
export const PROBE_MAX_NOTIONAL = 60;
/** How long the probe waits for a stop placed just under the market to trigger. */
export const PROBE_TRIGGER_WAIT_MS = 300_000;

export interface ProbeArgs {
  execute: boolean;
  /** With --execute: only the steps that wait for a stop to trigger. */
  triggerOnly: boolean;
  symbol: string;
  other: string;
}

/** Parses the arguments. Throws RangeError on anything it does not know. */
export function parseProbeArgs(argv: readonly string[]): ProbeArgs {
  const args: ProbeArgs = { execute: false, triggerOnly: false, symbol: 'XRPUSDT', other: 'ADAUSDT' };
  for (let i = 0; i < argv.length; i++) {
    const word = argv[i];
    if (word === '--execute') {
      args.execute = true;
    } else if (word === '--trigger-only') {
      args.triggerOnly = true;
    } else if (word === '--symbol' || word === '--other') {
      const value = argv[i + 1];
      if (typeof value !== 'string' || !VENUE_SYMBOL_PATTERN.test(value)) {
        throw new RangeError(`${word} needs a symbol such as XRPUSDT`);
      }
      if (word === '--symbol') args.symbol = value;
      else args.other = value;
      i += 1;
    } else {
      throw new RangeError(`unknown argument ${word}`);
    }
  }
  if (args.symbol === args.other) {
    throw new RangeError('--symbol and --other must differ');
  }
  return args;
}

/** A copy of a venue answer without the fields that identify the account. */
export function scrub(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value.map((v) => scrub(v));
  }
  if (value !== null && typeof value === 'object') {
    const out: Record<string, unknown> = {};
    for (const [key, v] of Object.entries(value as Record<string, unknown>)) {
      if (key === 'accountAlias') continue;
      out[key] = scrub(v);
    }
    return out;
  }
  return value;
}

export interface ProbeDeps {
  requester: VenueRequester;
  args: ProbeArgs;
  log: (line: Record<string, unknown>) => void;
  sleep: (ms: number) => Promise<void>;
  now: () => number;
}

/** What an error says, in a form that can be printed. */
function errorLine(err: unknown): Record<string, unknown> {
  if (err instanceof VenueError) {
    return { error: 'VenueError', status: err.status, code: err.code, venueMsg: err.venueMsg, outcome: venueOutcome(err) };
  }
  if (err instanceof Error) {
    return { error: err.name, message: err.message.slice(0, 300), outcome: venueOutcome(err) };
  }
  return { error: 'unknown', outcome: venueOutcome(err) };
}

/**
 * Runs the probe. Returns the exit code. Every raw answer of the venue is logged by the tapped
 * requester, and every step logs what the typed client made of it.
 */
export async function runProbe(deps: ProbeDeps): Promise<number> {
  const { args, log, sleep, now } = deps;
  if (deps.requester.venue !== PROBE_VENUE) {
    log({ step: 'refused', why: 'the probe runs on the demo venue only' });
    return 2;
  }

  // Every request and its raw answer is printed, whatever the typed client then makes of it.
  const tapped: VenueRequester = {
    venue: deps.requester.venue,
    async request<T>(
      method: 'GET' | 'POST' | 'DELETE',
      path: string,
      params?: Record<string, VenueParam>,
      options?: { signed?: boolean; write?: boolean }
    ): Promise<T> {
      try {
        const body = await deps.requester.request<T>(method, path, params, options);
        // The exchange information is large and public: only its size is printed.
        const shown = path === '/fapi/v1/exchangeInfo' ? { symbols: (body as { symbols?: unknown[] })?.symbols?.length } : scrub(body);
        log({ raw: `${method} ${path}`, params: params ?? {}, body: shown });
        return body;
      } catch (err) {
        log({ raw: `${method} ${path}`, params: params ?? {}, ...errorLine(err) });
        throw err;
      }
    },
  };
  const reads = new VenueReads(tapped);
  const writes = new VenueWrites(tapped);

  /** Runs one step and logs what the typed call returned or threw. Never throws. */
  async function step<T>(name: string, run: () => Promise<T>): Promise<{ ok: true; value: T } | { ok: false; err: unknown }> {
    try {
      const value = await run();
      log({ step: name, typed: 'ok', value: scrub(value) });
      return { ok: true, value };
    } catch (err) {
      log({ step: name, typed: 'threw', ...errorLine(err) });
      return { ok: false, err };
    }
  }

  const { symbol, other } = args;
  const startedAt = now();
  log({ step: 'start', venue: PROBE_VENUE, execute: args.execute, symbol, other });

  // ---- Reads ----
  await step('account', () => reads.account());
  await step('usdtBalance', () => reads.usdtBalance());
  const oneWay = await step('isOneWayMode', () => reads.isOneWayMode());
  await step('symbolConfig', () => reads.symbolConfig(symbol));
  await step('leverageBrackets', () => reads.leverageBrackets(symbol));
  const filters = await step('venueFilters', async () => {
    const all = await reads.venueFilters();
    return { [symbol]: all.get(symbol) ?? null, [other]: all.get(other) ?? null };
  });
  const quote = await step('bookTicker', () => reads.bookTicker(symbol));
  const positions = await step('openPositions', () => reads.openPositions());
  const orders = await step('openOrders', () => reads.openOrders());
  const algos = await step('openAlgoOrders', () => reads.openAlgoOrders());
  // The code the venue gives for an algo order it does not know (ALGO_NOT_FOUND_CODES is set from this).
  await step('algoOrderByClientId of an unknown id', () => reads.algoOrderByClientId(`lp-none-${startedAt}`));
  await step('orderByClientId of an unknown id', () => reads.orderByClientId(symbol, `lp-none-${startedAt}`));

  if (!args.execute) {
    log({ step: 'done', note: 'reads only, pass --execute for the order steps' });
    return 0;
  }

  // ---- Preconditions of the order steps ----
  if (!positions.ok || !orders.ok || !algos.ok || !oneWay.ok || !filters.ok || !quote.ok) {
    log({ step: 'stopped', why: 'a read needed before the order steps failed' });
    return 1;
  }
  if (positions.value.length !== 0 || orders.value.length !== 0 || algos.value.length !== 0) {
    log({ step: 'stopped', why: 'the account holds a position or an order: the probe needs a clean account' });
    return 3;
  }
  if (oneWay.value !== true) {
    log({ step: 'stopped', why: 'the account is not in one-way mode' });
    return 3;
  }
  const filter = filters.value[symbol];
  if (!filter || filter.status !== 'TRADING') {
    log({ step: 'stopped', why: `no usable filter for ${symbol}` });
    return 1;
  }
  const stepSize = filter.marketStepSize ?? filter.stepSize;
  const target = Math.max(PROBE_NOTIONAL, filter.minNotional * 1.6);
  const qty = roundToStep(target / quote.value.ask, stepSize);
  const notional = qty * quote.value.ask;
  if (!(qty > 0) || !(notional >= filter.minNotional) || !(notional <= PROBE_MAX_NOTIONAL)) {
    log({ step: 'stopped', why: 'no quantity between the minimum notional and the probe limit', qty, notional });
    return 1;
  }
  log({ step: 'plan', qty, notional, leverage: PROBE_LEVERAGE });

  const id = (tag: string): string => `lp-${tag}-${startedAt}`;
  let holding = false;

  /** Closes whatever the coin holds and cancels what rests on it. Used at the end and after a failed step. */
  async function cleanUp(): Promise<boolean> {
    const left = await step('cleanup: openAlgoOrders', () => reads.openAlgoOrders(symbol));
    if (left.ok) {
      for (const algo of left.value) {
        await step(`cleanup: cancelAlgoOrder ${algo.algoId}`, () => writes.cancelAlgoOrder({ symbol, algoId: algo.algoId }));
      }
    }
    const held = await step('cleanup: openPositions', () => reads.openPositions());
    if (held.ok) {
      for (const position of held.value) {
        if (position.symbol !== symbol) continue;
        await step('cleanup: reduce-only market exit', () =>
          writes.marketOrder({
            symbol,
            side: position.positionAmt > 0 ? 'SELL' : 'BUY',
            quantity: Math.abs(position.positionAmt),
            reduceOnly: true,
            clientOrderId: id(`clean${now() % 100000}`),
          })
        );
      }
    }
    await sleep(1500);
    const finalPositions = await step('final: openPositions', () => reads.openPositions());
    const finalOrders = await step('final: openOrders', () => reads.openOrders());
    const finalAlgos = await step('final: openAlgoOrders', () => reads.openAlgoOrders());
    const clean =
      finalPositions.ok &&
      finalOrders.ok &&
      finalAlgos.ok &&
      finalPositions.value.length === 0 &&
      finalOrders.value.length === 0 &&
      finalAlgos.value.length === 0;
    log({ step: 'final', clean });
    return clean;
  }

  try {
    // ---- Margin mode and leverage ----
    await step('setIsolatedMargin', () => writes.setIsolatedMargin(symbol));
    await step('setIsolatedMargin again (already isolated)', () => writes.setIsolatedMargin(symbol));
    const leverage = await step('setLeverage', () => writes.setLeverage(symbol, PROBE_LEVERAGE));
    await step('symbolConfig after setLeverage', () => reads.symbolConfig(symbol));
    if (!leverage.ok) {
      log({ step: 'stopped', why: 'leverage was not confirmed, no order sent' });
      await cleanUp();
      return 1;
    }

    if (!args.triggerOnly) {
    // ---- Entry ----
    const entry = await step('marketOrder entry', () =>
      writes.marketOrder({ symbol, side: 'BUY', quantity: qty, reduceOnly: false, clientOrderId: id('entry') })
    );
    holding = true;
    await sleep(500);
    await step('orderByClientId of the entry', () => reads.orderByClientId(symbol, id('entry')));
    const held = await step('openPositions while holding', () => reads.openPositions());
    const heldQty = held.ok ? Math.abs(held.value.find((p) => p.symbol === symbol)?.positionAmt ?? 0) : 0;
    if (!(heldQty > 0)) {
      log({ step: 'stopped', why: 'no position after the entry', entryTyped: entry.ok });
      await cleanUp();
      return 1;
    }

    // ---- Leverage while something is held ----
    await step('setIsolatedMargin on another coin while holding', () => writes.setIsolatedMargin(other));
    await step('setLeverage on another coin while holding', () => writes.setLeverage(other, PROBE_LEVERAGE + 2));
    await step('setLeverage UP on the held coin', () => writes.setLeverage(symbol, PROBE_LEVERAGE + 1));
    await step('setLeverage DOWN on the held coin (expected to be refused on isolated margin)', () =>
      writes.setLeverage(symbol, PROBE_LEVERAGE)
    );

    // ---- The stop ----
    const fresh = await step('bookTicker before the stop', () => reads.bookTicker(symbol));
    const bid = fresh.ok ? fresh.value.bid : quote.value.bid;
    const farTrigger = roundToTick(bid * 0.97, filter.tickSize);
    const stop = await step('stopMarketOrder 3% under the bid', () =>
      writes.stopMarketOrder({ symbol, side: 'SELL', triggerPrice: farTrigger, quantity: heldQty, clientAlgoId: id('stop') })
    );
    await sleep(500);
    await step('openAlgoOrders with the stop resting', () => reads.openAlgoOrders(symbol));
    await step('algoOrderByClientId of the resting stop', () => reads.algoOrderByClientId(id('stop')));
    await step('openOrders with the stop resting (is a stop also a regular open order?)', () => reads.openOrders(symbol));
    await step('openPositions with the stop resting', () => reads.openPositions());
    await step('setLeverage UP on the held coin while its stop rests', () => writes.setLeverage(symbol, PROBE_LEVERAGE + 2));

    // A stop whose trigger is already passed: the code of "would immediately trigger".
    const aboveTrigger = roundToTick(bid * 1.03, filter.tickSize);
    const through = await step('stopMarketOrder ABOVE the market (expected -2021)', () =>
      writes.stopMarketOrder({ symbol, side: 'SELL', triggerPrice: aboveTrigger, quantity: heldQty, clientAlgoId: id('thru') })
    );
    if (through.ok) {
      await step('cancel the stop that should have been refused', () =>
        writes.cancelAlgoOrder({ symbol, algoId: through.value.algoId })
      );
    }

    // ---- A reduce-only exit larger than the position ----
    await step('reduce-only market exit for TWICE the position (reduced or rejected?)', () =>
      writes.marketOrder({ symbol, side: 'SELL', quantity: roundToStep(heldQty * 2, stepSize), reduceOnly: true, clientOrderId: id('exit2x') })
    );
    await sleep(1000);
    const afterExit = await step('openPositions after the exit', () => reads.openPositions());
    const stillHeld = afterExit.ok ? Math.abs(afterExit.value.find((p) => p.symbol === symbol)?.positionAmt ?? 0) : heldQty;
    if (stillHeld > 0) {
      await step('reduce-only market exit for the exact position', () =>
        writes.marketOrder({ symbol, side: 'SELL', quantity: stillHeld, reduceOnly: true, clientOrderId: id('exit1x') })
      );
      await sleep(1000);
    }
    holding = false;

    // ---- Does the stop of a closed position go away by itself? ----
    await step('openAlgoOrders right after the position closed', () => reads.openAlgoOrders(symbol));
    await sleep(3000);
    const lingering = await step('openAlgoOrders 3 s later', () => reads.openAlgoOrders(symbol));
    await step('algoOrderByClientId of the stop after the position closed', () => reads.algoOrderByClientId(id('stop')));
    if (stop.ok) {
      if (lingering.ok && lingering.value.some((a) => a.algoId === stop.value.algoId)) {
        await step('cancelAlgoOrder of the resting stop', () => writes.cancelAlgoOrder({ symbol, algoId: stop.value.algoId }));
        await step('algoOrderByClientId after the cancel', () => reads.algoOrderByClientId(id('stop')));
      }
      await step('cancelAlgoOrder of a stop that is gone (the code of "already gone")', () =>
        writes.cancelAlgoOrder({ symbol, algoId: stop.value.algoId })
      );
    }
    await step('reduce-only market order on a flat coin (expected -2022)', () =>
      writes.marketOrder({ symbol, side: 'SELL', quantity: qty, reduceOnly: true, clientOrderId: id('flat') })
    );
    }

    // ---- A stop that triggers ----
    const entry2 = await step('second entry, for the trigger test', () =>
      writes.marketOrder({ symbol, side: 'BUY', quantity: qty, reduceOnly: false, clientOrderId: id('entry2') })
    );
    holding = true;
    await sleep(500);
    const held2 = await step('openPositions after the second entry', () => reads.openPositions());
    const heldQty2 = held2.ok ? Math.abs(held2.value.find((p) => p.symbol === symbol)?.positionAmt ?? 0) : 0;
    if (entry2.ok && heldQty2 > 0) {
      const near = await step('bookTicker before the near stop', () => reads.bookTicker(symbol));
      const nearBid = near.ok ? near.value.bid : quote.value.bid;
      // One tick under the bid: close enough to trigger on ordinary movement.
      const nearTrigger = roundToTick(nearBid - filter.tickSize, filter.tickSize);
      const nearStop = await step('stopMarketOrder one tick under the bid', () =>
        writes.stopMarketOrder({ symbol, side: 'SELL', triggerPrice: nearTrigger, quantity: heldQty2, clientAlgoId: id('near') })
      );
      let triggered = false;
      const deadline = now() + PROBE_TRIGGER_WAIT_MS;
      while (nearStop.ok && now() < deadline) {
        await sleep(3000);
        const state = await step('poll: algoOrderByClientId of the near stop', () => reads.algoOrderByClientId(id('near')));
        const flat = await step('poll: openPositions', () => reads.openPositions());
        if (flat.ok && !flat.value.some((p) => p.symbol === symbol)) {
          triggered = true;
          log({ step: 'the near stop triggered', state: state.ok ? scrub(state.value) : null });
          break;
        }
      }
      if (triggered && nearStop.ok) {
        holding = false;
        await step('openAlgoOrders after the trigger', () => reads.openAlgoOrders(symbol));
        const after = await step('algoOrderByClientId after the trigger', () => reads.algoOrderByClientId(id('near')));
        await sleep(3000);
        await step('algoOrderByClientId 3 s after the trigger', () => reads.algoOrderByClientId(id('near')));
        if (after.ok && after.value !== null && after.value.actualOrderId !== null) {
          const triggeredOrderId = after.value.actualOrderId;
          await step('userTrades of the order the stop created', () => reads.userTrades({ symbol, orderId: triggeredOrderId }));
        }
        await step('cancelAlgoOrder after the trigger (the code of "already triggered")', () =>
          writes.cancelAlgoOrder({ symbol, algoId: nearStop.value.algoId })
        );
      } else {
        log({ step: 'the near stop did not trigger in time', waitedMs: PROBE_TRIGGER_WAIT_MS });
      }
    }

    // ---- What the trade left behind ----
    await step('userTrades since the start', () => reads.userTrades({ symbol, startTime: startedAt - 1000 }));
    await step('fundingIncome since the start', () => reads.fundingIncome({ symbol, startTime: startedAt - 1000, endTime: now() + 1000 }));
    await step('forceOrders since the start', () => reads.forceOrders({ symbol, startTime: startedAt - 1000 }));
    await step('cancelAllOpenOrders (the shape of its answer)', () => writes.cancelAllOpenOrders(symbol));
  } finally {
    log({ step: 'cleanup', holding });
  }

  const clean = await cleanUp();
  log({ step: 'done', clean });
  return clean ? 0 : 1;
}

async function main(): Promise<number> {
  const log = (line: Record<string, unknown>): void => {
    process.stdout.write(`${JSON.stringify({ t: Date.now(), ...line })}\n`);
  };
  let args: ProbeArgs;
  try {
    args = parseProbeArgs(process.argv.slice(2));
  } catch (err) {
    log({ step: 'usage', message: err instanceof Error ? err.message : String(err) });
    return 2;
  }
  let transport: VenueTransport | null;
  try {
    // Writes are on only with --execute. The venue is the constant.
    transport = VenueTransport.fromEnv(PROBE_VENUE, process.env, { writesEnabled: args.execute });
  } catch (err) {
    log({ step: 'refused', message: err instanceof Error ? err.message : String(err) });
    return 2;
  }
  if (transport === null) {
    log({ step: 'refused', message: 'BINANCE_TRIAL_API_KEY and BINANCE_TRIAL_API_SECRET are not both set' });
    return 2;
  }
  return runProbe({
    requester: transport,
    args,
    log,
    sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
    now: Date.now,
  });
}

if (require.main === module) {
  main().then(
    (code) => process.exit(code),
    (err) => {
      process.stdout.write(`${JSON.stringify({ t: Date.now(), step: 'crashed', message: err instanceof Error ? err.message.slice(0, 300) : 'unknown' })}\n`);
      process.exit(1);
    }
  );
}
