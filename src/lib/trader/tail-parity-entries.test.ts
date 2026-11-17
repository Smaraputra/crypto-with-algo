import { describe, expect, it } from 'vitest';
import {
  BAR_MS,
  simulate,
  type CoinSeries,
  type PolicyParams,
} from '../../../scripts/research/call-sim';
import { viewParams } from '../../../scripts/research/pilot-p1';
import { controlExits, type RuleOpenPosition } from './rules';
import {
  P1A_RULE,
  tailEntries,
  type TailRuleConfig,
  type TailRuleReading,
} from './rules-tail';

function createRng(seed: number): () => number {
  let s = seed >>> 0;
  return function () {
    s = (s + 0x6d2b79f5) | 0;
    let t = Math.imul(s ^ (s >>> 15), 1 | s);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

interface ParityEntry {
  symbol: string;
  signalBarT: number;
  side: 1 | -1;
}

interface LiveWalkStats {
  barsWithNoIntentForEligibleCoin: number;
}

function buildCoinSeries(
  symbol: string,
  n: number,
  t0: number,
  generateScore: (idx: number) => number
): CoinSeries {
  const t: number[] = new Array(n);
  const score: number[] = new Array(n);
  const perpOpen = new Map<number, number>();

  for (let i = 0; i < n; i++) {
    const time = t0 + i * BAR_MS;
    t[i] = time;
    score[i] = generateScore(i);
    perpOpen.set(time, 1);
  }

  return {
    symbol,
    t,
    score,
    perpOpen,
    funding: [],
  };
}

function runLockEntries(
  coins: readonly CoinSeries[],
  p: PolicyParams,
  span: { startMs: number; endMs: number }
): ParityEntry[] {
  const { trades } = simulate(coins, p, span);
  const coinOrder = new Map(coins.map((c, i) => [c.symbol, i]));

  return trades
    .filter((tr) => !tr.hedge)
    .sort((a, b) => {
      if (a.entryT !== b.entryT) return a.entryT - b.entryT;
      return coinOrder.get(a.symbol)! - coinOrder.get(b.symbol)!;
    })
    .map((tr) => ({
      symbol: tr.symbol,
      signalBarT: tr.signalBarT,
      side: tr.side,
    }));
}

function runLiveWalkEntries(
  coins: readonly CoinSeries[],
  rule: TailRuleConfig,
  span: { startMs: number; endMs: number },
  onStep?: (open: readonly RuleOpenPosition[]) => void
): { entries: ParityEntry[]; stats: LiveWalkStats } {
  let open: RuleOpenPosition[] = [];
  const entries: ParityEntry[] = [];
  let posIdSeq = 0;
  let barsWithNoIntentForEligibleCoin = 0;

  const coinData = coins.map((coin) => {
    const scoreMap = new Map<number, number>();
    const history: Array<{ barT: number; value: number }> = [];
    for (let k = 0; k < coin.t.length; k++) {
      const time = coin.t[k];
      const val = coin.score[k];
      scoreMap.set(time, val);
      history.push({ barT: time, value: val });
    }
    return {
      symbol: coin.symbol,
      firstBarT: coin.t[0],
      scoreMap,
      history,
    };
  });

  for (let currT = span.startMs; currT < span.endMs; currT += BAR_MS) {
    // 1. Exits first
    const exitIntents = controlExits({ config: rule, now: currT, open });
    const exitingIds = new Set(exitIntents.map((e) => e.positionId));
    open = open.filter((p) => !exitingIds.has(p.positionId));

    if (onStep) {
      onStep(open);
    }

    // 2. Entries
    const signalBarT = currT - BAR_MS;
    const readings: TailRuleReading[] = coinData.map((cd) => {
      let reading: number | null = null;
      if (signalBarT >= cd.firstBarT && cd.scoreMap.has(signalBarT)) {
        const val = cd.scoreMap.get(signalBarT)!;
        reading = Number.isFinite(val) ? val : null;
      }
      return {
        symbol: cd.symbol,
        barT: signalBarT,
        reading,
        history: cd.history,
      };
    });

    const openSymbols = new Set(open.map((p) => p.symbol));
    const eligibleCoinExists = coins.some((c) => !openSymbols.has(c.symbol));

    const decision = tailEntries({
      config: rule,
      barT: signalBarT,
      now: currT + 75_000,
      readings,
      open,
      pendingEntrySymbols: [],
    });

    if (eligibleCoinExists && decision.intents.length === 0) {
      barsWithNoIntentForEligibleCoin++;
    }

    for (const intent of decision.intents) {
      posIdSeq++;
      open.push({
        positionId: `pos-${posIdSeq}`,
        symbol: intent.symbol,
        side: intent.side,
        timeStopAt: intent.timeStopAt,
        exitPending: false,
      });

      entries.push({
        symbol: intent.symbol,
        signalBarT: intent.signalBarT,
        side: intent.side === 'long' ? 1 : -1,
      });
    }

    if (onStep) {
      onStep(open);
    }
  }

  return {
    entries,
    stats: {
      barsWithNoIntentForEligibleCoin,
    },
  };
}

describe('tail parity entries', () => {
  it("1. The registered rule: three coins, 2,400 bars each, seeded readings in -100 to 100 with about 3% NaN, different seeds per coin, span from the bar at index 1,200 to the last bar. The live walk's entries deep-equal the lock's (toEqual on the two arrays). Assert also that there are more than 60 entries, that both sides occur more than 10 times, and that every entry's signalBarT is at or after span.startMs - BAR_MS.", () => {
    const p = viewParams('P1-A', 'base');
    const rule = P1A_RULE;

    const t0 = 1_700_000_000_000 - (1_700_000_000_000 % BAR_MS);
    const n = 2400;
    const seeds = [101, 102, 103];
    const symbols = ['COIN_A', 'COIN_B', 'COIN_C'];

    const coins: CoinSeries[] = symbols.map((symbol, idx) => {
      const rng = createRng(seeds[idx]);
      return buildCoinSeries(symbol, n, t0, () => {
        return rng() < 0.03 ? NaN : rng() * 200 - 100;
      });
    });

    const span = { startMs: coins[0].t[1200], endMs: coins[0].t[n - 1] };

    const lockEntries = runLockEntries(coins, p, span);
    const { entries: liveEntries } = runLiveWalkEntries(coins, rule, span);

    expect(liveEntries).toEqual(lockEntries);
    expect(liveEntries.length).toBeGreaterThan(60);

    const longCount = liveEntries.filter((e) => e.side === 1).length;
    const shortCount = liveEntries.filter((e) => e.side === -1).length;
    expect(longCount).toBeGreaterThan(10);
    expect(shortCount).toBeGreaterThan(10);

    for (const e of liveEntries) {
      expect(e.signalBarT).toBeGreaterThanOrEqual(span.startMs - BAR_MS);
    }
  });

  it('2. A small window with many gaps: lookbackBars 60 and minBars / minReadings 30 on both sides, three coins of 900 bars with 35% NaN, span from index 100. The entries deep-equal. Assert more than 60 entries.', () => {
    const baseP = viewParams('P1-A', 'base');
    const p: PolicyParams = {
      ...baseP,
      lookbackBars: 60,
      minBars: 30,
    };
    const rule: TailRuleConfig = {
      ...P1A_RULE,
      lookbackBars: 60,
      minReadings: 30,
    };

    const t0 = 1_700_000_000_000 - (1_700_000_000_000 % BAR_MS);
    const n = 900;
    const seeds = [201, 202, 203];
    const symbols = ['COIN_A', 'COIN_B', 'COIN_C'];

    const coins: CoinSeries[] = symbols.map((symbol, idx) => {
      const rng = createRng(seeds[idx]);
      return buildCoinSeries(symbol, n, t0, () => {
        return rng() < 0.35 ? NaN : rng() * 200 - 100;
      });
    });

    const span = { startMs: coins[0].t[100], endMs: coins[0].t[n - 1] };

    const lockEntries = runLockEntries(coins, p, span);
    const { entries: liveEntries } = runLiveWalkEntries(coins, rule, span);

    expect(liveEntries).toEqual(lockEntries);
    expect(liveEntries.length).toBeGreaterThan(60);
  });

  it('3. Readings that sit on the cutoffs: the small window again, readings drawn only from -3, -2, -1, 0, 1, 2, 3. The entries deep-equal, and assert that at least one coin produced an entry and at least 100 bars produced none (count the bars of the walk whose tailEntries call returned no intent for a coin with no open position).', () => {
    const baseP = viewParams('P1-A', 'base');
    const p: PolicyParams = {
      ...baseP,
      lookbackBars: 60,
      minBars: 30,
    };
    const rule: TailRuleConfig = {
      ...P1A_RULE,
      lookbackBars: 60,
      minReadings: 30,
    };

    const t0 = 1_700_000_000_000 - (1_700_000_000_000 % BAR_MS);
    const n = 900;
    const seeds = [301, 302, 303];
    const symbols = ['COIN_A', 'COIN_B', 'COIN_C'];
    const choices = [-3, -2, -1, 0, 1, 2, 3];

    const coins: CoinSeries[] = symbols.map((symbol, idx) => {
      const rng = createRng(seeds[idx]);
      return buildCoinSeries(symbol, n, t0, () => {
        return choices[Math.floor(rng() * choices.length)];
      });
    });

    const span = { startMs: coins[0].t[100], endMs: coins[0].t[n - 1] };

    const lockEntries = runLockEntries(coins, p, span);
    const { entries: liveEntries, stats } = runLiveWalkEntries(coins, rule, span);

    expect(liveEntries).toEqual(lockEntries);

    const coinsWithEntries = new Set(liveEntries.map((e) => e.symbol));
    expect(coinsWithEntries.size).toBeGreaterThanOrEqual(1);

    expect(stats.barsWithNoIntentForEligibleCoin).toBeGreaterThanOrEqual(100);
  });

  it('4. Re-entry at the exit bar, by hand: one coin whose readings are a long tail value at EVERY bar after a quiet history (for example 600 bars alternating +1 and -1, then 12 bars of +50, with the small window). In both the lock and the live walk the position opened by the signal of bar i is closed at the open of bar i + 5 and the signal of bar i + 4 opens the next one at that same open: assert that consecutive entries are exactly 4 bars apart (signalBarT differences of 4 * BAR_MS) and that the two lists are deep-equal.', () => {
    const baseP = viewParams('P1-A', 'base');
    const p: PolicyParams = {
      ...baseP,
      lookbackBars: 60,
      minBars: 30,
    };
    const rule: TailRuleConfig = {
      ...P1A_RULE,
      lookbackBars: 60,
      minReadings: 30,
    };

    const t0 = 1_700_000_000_000 - (1_700_000_000_000 % BAR_MS);
    const nQuiet = 600;
    const nTail = 12;
    const n = nQuiet + nTail;

    const coin = buildCoinSeries('COIN_A', n, t0, (idx) => {
      if (idx < nQuiet) {
        return idx % 2 === 0 ? 1 : -1;
      }
      return 50;
    });

    const coins = [coin];
    const span = { startMs: coin.t[nQuiet], endMs: coin.t[n - 1] };

    const lockEntries = runLockEntries(coins, p, span);
    const { entries: liveEntries } = runLiveWalkEntries(coins, rule, span);

    expect(liveEntries).toEqual(lockEntries);
    expect(liveEntries.length).toBeGreaterThanOrEqual(2);

    for (let k = 1; k < liveEntries.length; k++) {
      expect(liveEntries[k].signalBarT - liveEntries[k - 1].signalBarT).toBe(4 * BAR_MS);
    }
  });

  it("5. One position per coin: in test 1's walk, no coin ever holds two positions (assert inside the walk that open never has two rows of one symbol), and the number of entries of each coin equals the lock's for that coin.", () => {
    const p = viewParams('P1-A', 'base');
    const rule = P1A_RULE;

    const t0 = 1_700_000_000_000 - (1_700_000_000_000 % BAR_MS);
    const n = 2400;
    const seeds = [101, 102, 103];
    const symbols = ['COIN_A', 'COIN_B', 'COIN_C'];

    const coins: CoinSeries[] = symbols.map((symbol, idx) => {
      const rng = createRng(seeds[idx]);
      return buildCoinSeries(symbol, n, t0, () => {
        return rng() < 0.03 ? NaN : rng() * 200 - 100;
      });
    });

    const span = { startMs: coins[0].t[1200], endMs: coins[0].t[n - 1] };

    const lockEntries = runLockEntries(coins, p, span);
    const { entries: liveEntries } = runLiveWalkEntries(coins, rule, span, (open) => {
      const symbolsInOpen = open.map((pos) => pos.symbol);
      const uniqueSymbols = new Set(symbolsInOpen);
      expect(symbolsInOpen.length).toBe(uniqueSymbols.size);
    });

    for (const coin of coins) {
      const liveCoinEntries = liveEntries.filter((e) => e.symbol === coin.symbol);
      const lockCoinEntries = lockEntries.filter((e) => e.symbol === coin.symbol);
      expect(liveCoinEntries.length).toBe(lockCoinEntries.length);
      expect(liveCoinEntries.length).toBeGreaterThan(0);
    }
  });
});
