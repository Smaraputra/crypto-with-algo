/**
 * The research trial ledger: the one authoritative count of trials (configurations
 * evaluated on data) across the whole program.
 *
 * Why it matters: multiple-testing corrections (Bonferroni families, the deflated
 * Sharpe trial count, alpha spending across rounds) all need this number. Before this
 * file it lived in prose in several places that drifted apart.
 *
 * The count before 2026-10-18 is carried as one baseline entry taken from the lab-v1
 * lock (`LAB_FORWARD_V1_LOCK.ledgerAfter`), which is the last count the program
 * recorded under review. Each later study appends ONE entry when its lock is committed,
 * with the number of trials it declares, and its RESULT block cites the running total.
 */

export interface LedgerEntry {
  /** Short study id, unique, e.g. 'baseline-2026-10-18', 'next-version-r1'. */
  id: string;
  /** ISO date the lock (or baseline) was recorded, 'YYYY-MM-DD'. */
  date: string;
  /** Trials this entry adds. The baseline carries the whole prior count. */
  trials: number;
  /**
   * 'measurement': a registered study that evaluates no trading rule and computes no return of one, so it adds
   * no trial (trials 0) and changes no total. Absent on every entry that adds trials.
   */
  kind?: 'measurement';
  /** Where the trials are declared (file and constant or line). */
  source: string;
}

export const LEDGER: readonly LedgerEntry[] = [
  {
    id: 'baseline-2026-10-18',
    date: '2026-10-18',
    trials: 2169,
    source: 'scripts/research/lab-forward-v1.ts LAB_FORWARD_V1_LOCK.ledgerAfter (all trials through lab-v1)',
  },
  {
    id: 'next-version-r1',
    date: '2026-10-18',
    trials: 20,
    source: 'scripts/research/next-version-v1.ts NV1_LOCK (C1 4, C2 12, C3 4)',
  },
  {
    id: 'next-version-r2',
    date: '2026-10-20',
    trials: 10,
    source:
      'scripts/research/nv2-preview.ts SIGNALS x HOLDS (5 x 2), run on the VPS 2026-10-20 at 55ded39; lab-v3 F1-1d is the fund7 h7 cell and adds none',
  },
  {
    id: 'round3-lab-v4-preview',
    date: '2026-10-22',
    trials: 5,
    source:
      'scripts/research/lab-v4-preview.ts CANDIDATES C1, C2, C7 run 2026-10-22 at 05d427f, plus the C1 and C2 run of 2026-10-21 at a0474ae; nothing registered',
  },
  {
    id: 'scalp-s1-r',
    date: '2026-10-29',
    trials: 12,
    source: 'scripts/research/py/scalp/lock.py CONFIG_IDS (3 rules x 2 holds x 2 executions) on span R',
  },
  {
    id: 'round4-controls',
    date: '2026-10-29',
    trials: 52,
    source:
      'scripts/research/py/r4/calibration.py noise_final_set() 40, pc_family() 6 (P1, P2, 4 decoys), exit_block() 6; kind control, outside the alpha-bearing N and the round-close V (r4/method.py A1.9)',
  },
  {
    id: 'round4-retests',
    date: '2026-10-29',
    trials: 6,
    source:
      'scripts/research/py/r4/natives.py NATIVE_RULES, the Phase 4 native re-tests; alpha-bearing within the 12 re-test budget (r4/method.py A1.9)',
  },
  {
    id: 'round4-controls-c4',
    date: '2026-11-02',
    trials: 52,
    source:
      'the Phase 4 re-run at C4 (r4/method.py A4.3 and A4.4): 40 noise, 6 positive-control and 6 exit runs, counted as re-runs after a code fix under M; kind control, outside the alpha-bearing N and the round-close V',
  },
  {
    id: 'round4-retests-c4',
    date: '2026-11-02',
    trials: 6,
    source:
      'the six native re-tests at C4 (r4/method.py A4.3 and A4.4); the re-test family reaches its cap of 12 and no re-test slot remains',
  },
  {
    id: 'round4-family-a',
    date: '2026-11-04',
    trials: 45,
    source:
      'scripts/research/py/r4/family_a.py family_a(), the 45 declared Phase 5 family A configurations (alpha-bearing, cap 48 with 3 reserved for refit twins and re-runs, .superpowers/sdd/round4/family-a-draft.md draft 3)',
  },
  {
    id: 'round4-family-c',
    date: '2026-11-04',
    trials: 9,
    source:
      'scripts/research/py/r4/family_c.py family_c(), the 9 declared Phase 5 family C volatility forecasts (counted separately from the 120 alpha-bearing trials, cap 12 with 3 reserved, .superpowers/sdd/round4/family-c-draft.md draft 5, declared by the final reviewed code commit)',
  },
  {
    id: 'round4-family-c-twin',
    date: '2026-11-04',
    trials: 1,
    source:
      'scripts/research/py/r4/family_c.py family_c_twin("C_LHAR-X_1h"), the no-refit twin of the family C finalist, run on D at c8f5849f in one of the 3 reserved slots (descriptive refit comparison, records/family_c_result_c8f5849f.json)',
  },
  {
    id: 'round4-family-d',
    date: '2026-11-05',
    trials: 9,
    source:
      'scripts/research/py/r4/family_d.py family_d(), the 9 declared Phase 5 family D configurations under Amendment 6 (A-lgbm score, inverse-volatility weights from the family C finalist, bands 0, 0.045 and 0.09 in cells C2, C4 and C5; alpha-bearing, cap 12 with 3 reserved, .superpowers/sdd/round4/family-d-draft.md draft 3)',
  },  {
    id: 'round4-family-b',
    date: '2026-11-06',
    trials: 18,
    source:
      'scripts/research/py/r4/family_b.py family_b(), the 18 declared Phase 5 family B configurations under Amendments 8 and 9 (six primaries alone and twelve LightGBM meta-labels on v8, BTC lead-lag, 5m RSI, small-trade imbalance and positioning; alpha-bearing, cap 24 with 6 reserved, .superpowers/sdd/round4/family-b-draft.md draft 4)',
  },
  {
    id: 'round4-family-b-noise',
    date: '2026-11-06',
    trials: 8,
    source:
      'scripts/research/py/r4/family_b.py family_b_noise(), the 8 Tier B noise mini-control configurations of Amendment 8 A8.6 (registered after the synthetic activity check records/synth_b_noise_9a30f3f9.json); kind control, outside the alpha-bearing N and the round-close V',
  },
  {
    id: 'venue-spread-locked-read',
    date: '2026-11-11',
    trials: 1,
    source:
      'scripts/research/venue-spread-lock.txt (lock v3, sha256 6baba23f), the one read of the Binance against Hyperliquid funding spread rule on 2024-07-01 to 2026-07-01: one frozen rule, one test. The 14 scouted cells were descriptive and added nothing.',
  },
  {
    id: 'lighter-l1',
    date: '2026-11-11',
    trials: 2064,
    source:
      'scripts/research/py/lighter/lock.py (LEDGER_ID lighter-l1, TRIALS = len(GRID)), the declared stage 2 grid on Lighter perpetuals: F1 to F5 as 57 signal configurations x 6 holds x 3 exits x 2 universes = 2,052, plus F6 as 6 x 2 = 12. Development 2025-07-01 to 2026-06-30, one confirmation slice 2026-07-01 to 2026-10-31 read once. The 20 shift runs and 20 sign-flip runs of the noise control set the bars and add no trials. Registration anchor: scripts/research/py/records/lighter_l1_registration.json.',
  },
  {
    id: 'horizon-e1',
    date: '2026-11-14',
    trials: 4,
    source:
      'scripts/research/py/horizon/e1/lock.py (LEDGER_ID horizon-e1, TRIALS = 4: class T monitoring-tag notices and class D spot delisting notices x exits at 4 h and 24 h), BTC-hedged shorts on Binance USDT-M perpetuals opened in the second full minute after the notice stamp, one read of the frozen event record scripts/research/py/records/horizon_e1_events.json (notices 2022-01-01 to 2026-11-12). The claim nulls (placebo days, matched controls) and the entry-delay profile add no trial. Registration anchor: scripts/research/py/records/horizon_e1_registration.json.',
  },
  {
    id: 'horizon-l1',
    date: '2026-11-14',
    trials: 6,
    source:
      'scripts/research/py/horizon/l1/lock.py (LEDGER_ID horizon-l1, TRIALS = 6: forced-sell long and forced-buy short x exits at E + 30, 60 and 120 minutes), taker orders 5 minutes after the end of a liquidation burst on Lighter perpetuals, one read of the fold and the liquidation-only pass 2025-01-17 to 2026-06-30 (the slice from 2026-07-01 stays unread). The matched-control claim line and the entry-offset profile add no trial. Registration anchor: scripts/research/py/records/horizon_l1_registration.json.',
  },
  {
    id: 'horizon-l1c',
    date: '2026-11-14',
    trials: 1,
    source:
      'scripts/research/py/horizon/l1c/lock.py (LEDGER_ID horizon-l1c, JUDGED_TRIALS = S-120 only): the confirmation read of the one passing trial of horizon-l1 (a long 5 minutes after forced selling ends, exit order at E + 120 minutes) on Lighter perpetuals for 2026-07-01 to 2026-10-31, one read, level 0.05, the same four clauses. The five other trial ids are computed for description only and the matched-control claim line, the 2026-07-10 split and the flagged-day view add no trial. Registration anchor: scripts/research/py/records/horizon_l1c_registration.json.',
  },
  {
    id: 'v9-historical',
    date: '2026-11-15',
    trials: 14,
    source:
      'scripts/research/v9-columns.ts (RESULT block) and scripts/research/v9-power.ts: one historical run of the v9 reversal-family direction on dataset e84cd66dbe01, declared before it ran. 1 trial for the v9 score, 12 for the state test (3 state splits x 2 scores x 2 judged timeframes, no rule met), 1 for the per-coin forward statistic. In-sample and descriptive: no rule was promoted and no forward slot was registered (the two forward designs crossed in 7 and 1 of 300 simulated runs).',
  },
  {
    id: 'pilot-p1',
    date: '2026-11-15',
    trials: 2,
    source:
      'scripts/research/pilot-p1.ts PILOT_P1_LOCK (signed by the owner 2026-11-15): policy P1-A (4h trend-category tail rule, per-coin trailing cutoffs) and its control (v8 composite calls beyond 28), one run on datasets e84cd66dbe01 and 11c87b9c8a97 for 2022-01-01 to 2026-06-30. The six views per policy (stressed costs, long, short, BTC-hedged) and the power statement are views of the two trials and add none. It picks the paper engine first rule and proves no edge.',
  },
  {
    id: 'horizon-f1',
    date: '2026-11-21',
    trials: 3,
    source:
      'scripts/research/py/horizon/f1/lock.py (LEDGER_ID horizon-f1, TRIAL_IDS F-5, F-10 and F-30, first signature by the owner 2026-11-21 on spec digest e39bc32f51b4...9be8): a prospective forecast of the Lighter mid price over the next 5, 10 and 30 seconds from the Lighter and Binance order books of the quote tape, traded on BTC, ETH and SOL by a taker order that fills after the venue delay (FILL_DELAY_MS 600). Read span 2026-11-22 to 2026-12-26, judged on 2026-11-29 to 2026-12-26, one read, three trials at level 0.05 / 3. Charged at registration, before any row of the read span exists. Registration anchor: scripts/research/py/records/horizon_f1_registration.json.',
  },
  {
    id: 'fast-state-v1',
    date: '2026-11-24',
    trials: 18,
    source:
      'scripts/research/fast-state-v1.ts FAST_STATE_LOCK (signed by the owner 2026-11-24 for the text at f2769be0): a fast 1h reading (F1 sign of the 24h return, F2 SuperTrend 10,3 on perp 1h) acting on the paper rules T80D and PC90D (V1 entry veto, V2 early exit, V3 both, V4 rebound entry) and STFD (V2), one run on research-p3c (b4c1a0461ca5) and funding 11c87b9c8a97 for 2022-07-01 to 2026-06-30, judged on the daily return of each variant minus its base rule at 1 - 0.05/18 and in each third. The event study of 2026-11-24 read state-conditional drift on 2026-05-27 to 2026-11-23 first (disclosed). Proves no edge.',
  },
  {
    id: 'horizon-v1',
    date: '2026-12-19',
    trials: 1,
    source:
      'scripts/research/py/horizon/v1/lock.py (LEDGER_ID horizon-v1, TRIALS = 1, signed by the owner 2026-12-19 on digest b76975d4a038de11cceead4683a7ac0ae6af04aeeb2a784bbe8dd290c14809d5): one daily volatility state (per coin a log-HAR forecast ranked against its previous 365 days, the median rank of the ten signal coins, HIGH from 0.80, NORMAL below 0.60, five days minimum) used as a stay-out filter on an equal-weight long of the ten signal perps, judged by the Sharpe ratio of the filtered stream against 10,000 run-length permutations of the state, one read of export 4cd21ea2343e956f6b85de2f08d4dcb63ff194e2a5498ebcbebff4136ecda7ad (2020-01-01 to 2026-06-30, judged from 2022-05-01). The span includes the spent holdout H (2020 to 2021), read as fit and rank history. The permutation draws, the return-free count, the price-neutralised dry run and the reported views of rule 12 add no trial. Registration anchor: scripts/research/py/records/horizon_v1_registration.json.',
  },
  {
    id: 'horizon-v1-flag',
    date: '2026-12-19',
    trials: 1,
    source:
      'scripts/research/py/horizon/v1/lock.py (trial F of the horizon-v1 lock, TRIALS = 1, signed by the owner 2026-12-19 on digest b76975d4a038de11cceead4683a7ac0ae6af04aeeb2a784bbe8dd290c14809d5): the simple flag "yesterday was in the top fifth" (per coin the previous day RV ranked against its previous 365 days, the median rank of the ten signal coins, HIGH at 0.80 or above, no hysteresis, no dwell) used as a stay-out filter on the same stream, days and export as horizon-v1, judged by the Sharpe ratio of the filtered stream against 10,000 run-length permutations of the flag from its own generator, at p <= 0.10 with its own verdict (owner 2026-12-03: "Yes, test both", "0.10 each"). Registration anchor: scripts/research/py/records/horizon_v1_registration.json.',
  },
  {
    id: 'horizon-zf1',
    date: '2026-12-21',
    trials: 0,
    kind: 'measurement',
    source:
      'scripts/research/py/horizon/zf1/lock.py (study id horizon-zf1, 0 trials, a measurement, rule 14, signed by the owner 2026-12-21 on digest e852d1d9dc79de5c27485fb056bfec051706307c11c0743a76348bd055dced34, lock draft 30): whether the zero-fee account class on Lighter perpetuals is picked off by the faster premium class, measured on real fills of the public trade archive in two legs (M resting orders, T taker orders) over the 20 judged weeks 2026-02-09 to 2026-06-28, one read, PASS, FAIL or CANNOT BE DECIDED per leg against a line of 0.10 scaled bps a fill. No rule is traded, no return of a rule is computed, and the two verdicts are charged to neither the forward ceiling nor the sealed budget. No outcome unparks Lighter, starts a forward test or changes horizon-f1: each verdict is on file for a later owner decision. Registration anchor: scripts/research/py/records/horizon_zf1_registration.json.',
  },
  {
    id: 'sandbox-2026-12',
    date: '2026-12-25',
    trials: 21223,
    source:
      'scripts/research/py/sandbox/ (the research sandbox: history before 2025-01-01, exploration and no claim), the monthly entry of December 2026 in two parts. First, 6,695 configurations of kind trial (6,636) or control (59) in the run log of the research server, counted once per key by python -m sandbox.runlog charge --month 2026-12 on the log as read 2026-12-25 03:16:59 UTC (runs.jsonl sha256 26aad9ef521a51ed4f13e007017662dc3e2aa48eb09a406e279159bade43058f): X1 3,370, C1m 1,272, T1 675, AS1 425, XS2 329, SH1 287, AB1 195, K1 53, M1 52, PM1 13, TF1 7, PZ1 6, DR1 4, DR2 4, TF2 3. Second, 14,528 scores that two other sessions computed on stored sandbox results in the same month: 14,527 by a rule fixed before the numbers (owner 2026-12-24: "Count all 14,527 (Recommended)") and one more Sharpe ratio of TF1 found after it. This second part is an upper count, about 11 of every 13 are the same charged cells at another cost or window. Nine scans named no nominee, 0 of 5 sealed reads are spent. A configuration charged after this read enters the January entry.',
  },
];

/** Sum of trials over the ledger, or over the entries up to and including `throughId`. */
export function ledgerTotal(throughId?: string): number {
  if (throughId === undefined) {
    return LEDGER.reduce((sum, entry) => sum + entry.trials, 0);
  }

  const targetIndex = LEDGER.findIndex((entry) => entry.id === throughId);
  if (targetIndex === -1) {
    throw new Error(`unknown ledger entry: ${throughId}`);
  }

  let total = 0;
  for (let i = 0; i <= targetIndex; i++) {
    total += LEDGER[i].trials;
  }
  return total;
}
