/**
 * Parity check of the fast-state simulator's BASE rules against the paper engine (lock
 * scripts/research/fast-state-v1.ts, verification section of the plan). Read only: it reads stored
 * readings and paper positions, fetches public perp klines and funding, places no order and writes
 * nothing to the database. It computes no return of any variant: it runs the three base books only and
 * prints decisions (entries and exit reasons), not money.
 *
 * Compared per book (t80d to T80D, pc90d to PC90D, stfd to STFD), for entries whose signal bar opens in
 * [--from, --to): the set of (symbol, side, signal bar) and, per matched entry, the exit reason
 * category. Prices are not compared: the simulator fills every order as a taker at the next 1h open, the
 * engine rests limit orders (disclosed in the lock).
 *
 * Run on the VPS in the trader image, like the event study:
 *   docker compose -f docker-compose.server.yml run --rm --no-deps -T --name crypto-trader-faststate-parity \
 *     -e NODE_PATH=/app/node_modules -v <this file and fast-state-*.ts>:/tmp/fs:ro trader \
 *     node_modules/.bin/tsx --tsconfig /app/tsconfig.json /tmp/fs/fast-state-parity.ts --from <iso> --to <iso>
 */
import mongoose from 'mongoose';
import { connectDB } from '@/lib/mongodb';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';
import { listReadingWindow } from '@/lib/trader/readings-store';
import { fetchPerpKlinesRange } from '@/lib/binance-futures';
import { TraderPosition } from '@/lib/models/trader-position';
import type { OHLCV } from '@/types/market';
import { FAST_STATE_LOCK, type BaseRule } from './fast-state-v1';
import { simulateBook, type CoinInput, type SimTrade } from './fast-state-sim';
import { buildReadings, rowsToBars } from './fast-state-run';
import { loadPerp } from './load-dataset';

const H = 3_600_000;
const BAR = 4 * H;
const BOOKS: Array<{ book: string; rule: BaseRule }> = [
  { book: 't80d', rule: 'T80D' },
  { book: 'pc90d', rule: 'PC90D' },
  { book: 'stfd', rule: 'STFD' },
];
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function arg(name: string): string {
  const i = process.argv.indexOf(name);
  if (i < 0 || !process.argv[i + 1]) throw new Error(`missing ${name}`);
  return process.argv[i + 1];
}

function optArg(name: string): string | null {
  const i = process.argv.indexOf(name);
  return i < 0 || !process.argv[i + 1] ? null : process.argv[i + 1];
}

const DAY = 24 * H;

/**
 * The readings of research-p3c rebuilt by the runner's own buildReadings, compared with the stored
 * traderreadings on [fromMs, toMs). Counts only, no return. Equal means |difference| < 1e-9 for trend
 * and price4 and the same SuperTrend direction.
 */
async function compareReadings(datasetDir: string, fromMs: number, toMs: number) {
  const out: Record<string, unknown> = {};
  let unequal = 0;
  for (const symbol of FAST_STATE_LOCK.universe) {
    const bars4h = rowsToBars(loadPerp(datasetDir, symbol, '4h', 'klines').rows).filter(
      (b) => b.timestamp >= fromMs - 600 * BAR && b.timestamp < toMs
    );
    const rebuilt = buildReadings(bars4h, symbol).readings;
    const row: Record<string, { both: number; equal: number; onlyStored: number; onlyRebuilt: number; maxAbsDiff: number }> = {};
    for (const kind of ['trend', 'price4', 'supertrend'] as const) {
      const stored = await listReadingWindow({
        symbol, interval: '4h', kind, scorerVersion: SCORER_CONFIG_VERSION, fromBarT: fromMs, toBarT: toMs - BAR,
      } as never);
      const st = new Map<number, number>();
      for (const r of stored) if (r.value !== null && Number.isFinite(r.value) && !st.has(r.barT)) st.set(r.barT, r.value);
      const rb = rebuilt[kind] as Map<number, number>;
      let both = 0, equal = 0, onlyStored = 0, onlyRebuilt = 0, maxAbsDiff = 0;
      for (const [t, v] of st) {
        const w = rb.get(t);
        if (w === undefined) { onlyStored++; continue; }
        both++;
        const d = Math.abs(w - v);
        maxAbsDiff = Math.max(maxAbsDiff, d);
        if (d < 1e-9) equal++;
      }
      for (const t of rb.keys()) if (t >= fromMs && t < toMs && !st.has(t)) onlyRebuilt++;
      unequal += both - equal;
      row[kind] = { both, equal, onlyStored, onlyRebuilt, maxAbsDiff };
    }
    out[symbol] = row;
  }
  return { unequal, perCoin: out };
}

/** The engine's free-text exit reason as one of the simulator's categories, or 'other:<text>'. */
export function reasonCategory(text: string | null | undefined): string {
  const t = (text ?? '').toLowerCase();
  if (/stop/.test(t) && !/time stop/.test(t)) return 'stop';
  if (/time|max|24h|hold/.test(t)) return 'max_hold';
  if (/supertrend|direction/.test(t)) return 'direction';
  if (/fell back|rose above|fell below|reading|composite|percentile|pct|zero|cross/.test(t)) return 'info';
  return `other:${t.slice(0, 40)}`;
}

async function bars(symbol: string, interval: string, from: number, to: number): Promise<OHLCV[]> {
  const raw = await fetchPerpKlinesRange(symbol, interval, from, to);
  await sleep(300);
  return raw
    .filter((k) => k.openTime <= to)
    .map((k) => ({ timestamp: k.openTime, open: k.open, high: k.high, low: k.low, close: k.close, volume: k.volume }));
}

async function main() {
  const fromMs = Date.parse(arg('--from'));
  const toMs = Date.parse(arg('--to'));
  if (!(fromMs % DAY === 0 && toMs % DAY === 0 && fromMs < toMs)) throw new Error('--from and --to must be UTC midnights, from < to');
  await connectDB();
  const datasetDir = optArg('--dataset-dir');
  let readingsCheck: unknown = null;
  if (datasetDir) {
    const rf = Date.parse(optArg('--readings-from') ?? '2026-05-27T00:00:00Z');
    const rt = Date.parse(optArg('--readings-to') ?? '2026-07-01T00:00:00Z');
    readingsCheck = await compareReadings(datasetDir, rf, rt);
  }
  const lastClosed1h = Math.floor(Date.now() / H) * H - H;
  const coins: CoinInput[] = [];
  for (const symbol of FAST_STATE_LOCK.universe) {
    const b4 = await bars(symbol, '4h', fromMs - 1200 * BAR, toMs + 8 * BAR);
    const b1 = await bars(symbol, '1h', fromMs - 60 * 24 * H, Math.min(lastClosed1h, toMs + 32 * H));
    const kinds = ['trend', 'price4', 'supertrend'] as const;
    const maps = { trend: new Map<number, number>(), price4: new Map<number, number>(), supertrend: new Map<number, 1 | -1>() };
    for (const kind of kinds) {
      const rows = await listReadingWindow({
        symbol, interval: '4h', kind, scorerVersion: SCORER_CONFIG_VERSION,
        fromBarT: fromMs - 1199 * BAR, toBarT: toMs + 8 * BAR,
      } as never);
      for (const r of rows) {
        if (r.value === null || !Number.isFinite(r.value)) continue;
        if (kind === 'supertrend') {
          if (r.value === 1 || r.value === -1) maps.supertrend.set(r.barT, r.value);
        } else if (!maps[kind].has(r.barT)) {
          maps[kind].set(r.barT, r.value);
        }
      }
    }
    const fres = await fetch(`https://fapi.binance.com/fapi/v1/fundingRate?symbol=${symbol}&startTime=${fromMs - 2 * DAY - 2 * BAR}&endTime=${toMs + 8 * BAR}&limit=1000`);
    await sleep(300);
    const funding = fres.ok
      ? ((await fres.json()) as Array<{ fundingTime: number; fundingRate: string }>).map((r) => ({ t: Number(r.fundingTime), rate: Number(r.fundingRate) }))
      : [];
    coins.push({ symbol, bars4h: b4, bars1h: b1, readings: maps, funding });
  }

  const report: Record<string, unknown> = {};
  let mismatches = 0;
  for (const { book, rule } of BOOKS) {
    // The span ends when the last simulated exit can be known: 24h after the last signal close at most.
    // The simulator needs UTC-midnight span ends: the last full day for which 1h bars exist.
    const simEnd = Math.floor(Math.min(lastClosed1h + H, toMs + 2 * DAY) / DAY) * DAY;
    if (simEnd <= fromMs) throw new Error('no full day of bars after --from');
    // Start two days early so the simulated book holds what the engine held at --from (every position
    // lasts at most 24h); only signals inside [--from, --to) are compared.
    const sim = simulateBook(coins, {
      rule, variant: null, fast: null,
      takerFeeBps: FAST_STATE_LOCK.costs.takerFeeBps, slippageBps: FAST_STATE_LOCK.costs.slippageBps,
      spanStartMs: fromMs - 2 * DAY, spanEndMs: simEnd,
    });
    const simTrades = sim.trades.filter((t: SimTrade) => t.signalBarT !== null && t.signalBarT >= fromMs && t.signalBarT < toMs);
    const live = (await TraderPosition.find({ book } as never).lean()) as unknown[];
    const liveTrades = live
      .map((p) => {
        const anyP = p as unknown as { symbol: string; side: string; entryT: number; status: string; exitReason?: string };
        // The signal bar is the 4h bar that closed just before the entry.
        const signalBarT = Math.floor(anyP.entryT / BAR) * BAR - BAR;
        return { symbol: anyP.symbol, side: anyP.side === 'long' ? 1 : -1, signalBarT, status: anyP.status, reason: anyP.exitReason };
      })
      .filter((p) => p.signalBarT >= fromMs && p.signalBarT < toMs);
    const key = (s: string, side: number, t: number) => `${s}|${side}|${new Date(t).toISOString().slice(0, 16)}`;
    const simKeys = new Map(simTrades.map((t) => [key(t.symbol, t.side, t.signalBarT as number), t]));
    const liveKeys = new Map(liveTrades.map((t) => [key(t.symbol, t.side, t.signalBarT), t]));
    const onlySim = [...simKeys.keys()].filter((k) => !liveKeys.has(k));
    const onlyLive = [...liveKeys.keys()].filter((k) => !simKeys.has(k));
    const reasonDiff: string[] = [];
    for (const [k, l] of liveKeys) {
      const s = simKeys.get(k);
      if (!s || l.status !== 'closed') continue;
      const lc = reasonCategory(l.reason);
      // A simulated span end at or after 24h of holding is the time stop the engine reached.
      const sc = s.exitReason === 'span_end' && s.exitT - s.entryT >= FAST_STATE_LOCK.maxHoldBars * BAR ? 'max_hold' : s.exitReason;
      if (lc !== sc) reasonDiff.push(`${k} engine ${lc} (${(l.reason ?? '').slice(0, 50)}) sim ${sc}`);
    }
    mismatches += onlySim.length + onlyLive.length + reasonDiff.length;
    report[book] = { sim: simKeys.size, live: liveKeys.size, onlySim, onlyLive, reasonDiff };
  }
  console.log(JSON.stringify({ from: new Date(fromMs).toISOString(), to: new Date(toMs).toISOString(), mismatches, report, readingsCheck }, null, 1));
  await mongoose.disconnect();
  process.exit(0);
}

if (process.argv[1]?.endsWith('fast-state-parity.ts')) {
  main().catch((e) => {
    console.error(String(e));
    process.exit(1);
  });
}
