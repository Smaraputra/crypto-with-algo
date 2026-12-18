/**
 * FAST-STATE V1: one locked historical test of a fast turning-point layer over three existing paper
 * rules. Pre-registered. NOT SIGNED.
 *
 * WHY: on 2026-11-21 to 2026-11-23 every paper book lost while the market turned (all 95 closed
 * positions were shorts, entered after the low). The owner asked for "faster acting solutions, where we
 * also detect reversal, trend changes correctly improving what we have" and chose, on 2026-11-24, an
 * event study and then a locked test before any paper use (plan
 * ~/.claude-2/plans/based-on-our-recent-linear-thimble.md, report
 * .superpowers/research/reports/2026-11-24 loss diagnosis.md). The design follows Goulding, Harvey and
 * Mazzoleni, "Momentum turning points", JFE 2023 (doi 10.1016/j.jfineco.2023.05.007): a slow and a fast
 * trend reading split the market into agree states and two turning-point states (correction, rebound),
 * where a slow trend rule loses most.
 *
 * WHAT THIS CAN AND CANNOT SHOW: whether acting on a disagreement between a fast 1h reading and the
 * existing slow 4h rules improves those rules' daily net return on 2022-07-01 to 2026-06-30. A pass
 * names a candidate for a forward paper book (engine version 10) on the owner's go. It proves no edge:
 * the base rules themselves have no measured edge, the span was read by earlier studies, and a pass can
 * mean "loses less", not "earns".
 *
 * STATUS: SIGNED by the owner on 2026-11-24 for the text at f2769be0 ("Sign as written"). This commit
 * records the signature and charges the ledger, and the one run follows at this commit. The runner
 * refuses every return-computing mode while FAST_STATE_LOCK.signature is null. After the signature nothing in this file, in fast-state-sim.ts, in
 * fast-state-run.ts or in the trader and scoring code they import may change before the one run. A crash
 * before any return is printed may be fixed and rerun, and the RESULT block must say so.
 *
 * WHAT IS ALREADY KNOWN (disclosed):
 * - The 2026-11-24 event study (stored readings 2026-05-27 to 2026-11-23, VPS
 *   ~/lighter-track/pilot/fast-state/out/2026-11-24-run3.json) read net drift BY FAST STATE for fresh and
 *   repeated signals of the three rules under both fast readings. It overlaps this span on 2026-05-27 to
 *   2026-06-30. Its main lines: fresh entries come after a median 60 to 71% of the move from the prior
 *   72h extreme; fresh T80 entries against F1 drifted -107 bps at 16h (n 21); fresh PC90 entries that
 *   agree with F1 +32 bps at 16h and those that disagree -35 bps, both intervals across zero; PC90's fast
 *   readings turn against the position within 1 hour in most cases; STF entries never disagree with
 *   either fast reading. No return of any variant below was computed.
 * - The trimming from 24 to 18 trials was applied by the rule written before the event study ran
 *   ("remove variants with nothing to act on"): STF has 0% disagreement, so V1 and V3 cannot act, and V4
 *   is undefined for a flip rule.
 * - Literature (leads, full texts not read): changepoint and regime overlays lose their advantage to
 *   turnover at a few bps per trade (Wood, Roberts, Zohren, arXiv:2105.13727; Shu, Yu, Mulvey,
 *   arXiv:2402.05272). This test pays 14 bps per round trip.
 * - 2026-07-01 onward is read by other studies; this lock reads nothing from 2026-07-01 onward (the
 *   loaders keep the lockbox shut).
 *
 * DATA:
 * - Universe: BTCUSDT, ETHUSDT, BNBUSDT, SOLUSDT, XRPUSDT, ADAUSDT, DOGEUSDT, AVAXUSDT, DOTUSDT, LINKUSDT.
 * - Bars: USDT-M perpetual 4h and 1h klines of dataset research-p3c (manifest hash prefix
 *   b4c1a0461ca5, VPS ~/lighter-track/pilot/research-p3c), loadPerp(..., 'klines'), from 2022-01-01.
 * - Readings: trend, price4 and the SuperTrend direction of every closed perp 4h bar, rebuilt with
 *   readingRowSeries (src/lib/trader/trend-readings.ts), the engine's own scoring path (no futures,
 *   sentiment or HTF input, as the engine stores them). Before the signature, fast-state-parity.ts
 *   --dataset-dir rebuilds them from this dataset for the bars it shares with the stored traderreadings
 *   (2026-05-27 to 2026-06-30) and prints how many are equal, no return. The runner's --check-only mode
 *   runs every data check and prints the reading counts, no return.
 * - Funding: realised settlements of dataset 11c87b9c8a97 (VPS ~/round4-ds/funding), loadFunding.
 *
 * BASE RULES (the engine's dynamic books, unchanged; src/lib/trader/rules-tail.ts and rules-flip.ts):
 * - T80D: trend reading of the closed 4h bar above its 0.8 quantile and above 0 is long, below its 0.2
 *   quantile and below 0 is short (tailCutoffs and tailSignal, 1,080-bar window, at least 540 readings,
 *   signal bar excluded). Information exit at a 4h close: infoExits with exitShift 0.2 (inside the 0.6
 *   and 0.4 quantiles, or the reading across 0).
 * - PC90D: the same on the price4 reading with quantiles 0.9 and 0.1, information exit at 0.7 and 0.3.
 * - STFD: the SuperTrend direction of the closed 4h bar differs from the bar before, with the trend
 *   reading of the bar on the new direction's side of 0. Exit at a 4h close when the direction turns
 *   against the position.
 * - All three: a protective stop at computeStopUnit(4h bars, signal bar).pct from the entry price
 *   (2 median true ranges), at most 24 hours (6 bars), one position per coin per book, a new signal
 *   while the coin is flat enters (no episode filter), exits before entries at a 4h close.
 *
 * FILL MODEL (identical for every base rule and variant, disclosed as a simplification of the engine's
 * limit orders):
 * - Every entry and exit is a taker fill moved SLIPPAGE_BPS against the trade, plus TAKER_FEE_BPS.
 * - A decision at a bar close fills at the open of the next 1h bar (the close of the decision bar).
 * - The stop is checked on every 1h bar after the entry, the entry bar included: a touch of the stop by
 *   the bar's low (long) or high (short) exits at the stop price, or at the bar's open when it opened
 *   through the stop. A stop is checked before any close-based exit of the same bar.
 * - Funding: every settlement in (entry, exit] at its realised rate on the entry notional, with one
 *   exception: a stop touched inside the 1h bar that closes at a settlement time exits before it and does
 *   not pay it (the touch happens inside the bar). The settlement at 2026-07-01 00:00 is never read
 *   (lockbox), so a position open at the span end pays none at its exit.
 * - When several exits fire at one 1h close, the fill is the same; the recorded reason is the first of
 *   fast, base (information or direction), max hold. A decided fill whose 1h bar is missing fills at the
 *   coin's next available 1h open.
 * - Size: SIZE_FRACTION of the book's marked equity at entry, 1x. Each book starts at 1,000 USDT.
 * - A position still open at the end of the span closes at the last 1h close before 2026-07-01.
 *
 * FAST READINGS (fixed in the plan before the event study ran):
 * - F1 at a 1h close tau: the sign of close(tau) / close(tau - 24h) - 1 on perp 1h closes, 0 is neither.
 * - F2 at a 1h close tau: the direction of computeSuperTrend(perp 1h bars, 10, 3) computed once over the
 *   coin's whole 1h series from 2022-01-01, read at the bar that closes at tau.
 * - A position on side s DISAGREES with F at tau when F(tau) = -s.
 *
 * VARIANTS (each applied to one base rule with one fast reading; everything else is the base rule):
 * - V1 veto: a base entry is skipped when it disagrees with F at the signal close.
 * - V2 early exit: an open position exits at the first 1h close after its entry where it disagrees
 *   with F (fill at the next 1h open), unless an earlier exit of the base rule closed it.
 * - V3: V1 and V2 together.
 * - V4 rebound entry (T80D and PC90D only): the base rule unchanged, plus at every 1h close tau where the
 *   coin is flat in the book, the slow rule's signal of the latest closed 4h bar is s (non-zero), and F
 *   turned to -s at tau (F(tau) = -s and F(tau - 1h) != -s): enter side -s at the next 1h open, with the
 *   base rule's stop distance of the latest closed 4h bar, at most 24 hours, and an exit at the first 1h
 *   close where the position disagrees with F. A rebound position blocks base entries on that coin
 *   while it is open, as any position does.
 *
 * DECISION RULE (per trial, all 18 judged the same way):
 * - d_t = net return of the variant's book minus the base rule's book on UTC day t, marked to market at
 *   each day's last 1h close, every day of DECISION_SPAN counted, flat days included.
 * - (a) The one-sided lower confidence bound of mean(d) at level 1 - ALPHA / TRIALS (Bonferroni over the
 *   18 trials), by a circular block bootstrap of days (BLOCK_DAYS, RESAMPLES, SEED), is above 0.
 * - (b) mean(d) is above 0 in each of the three equal calendar thirds of DECISION_SPAN.
 * - A trial PASSES when (a) and (b) hold. Reported for every trial, never judged: the variant's and the
 *   base's mean daily net return, the per-trade mean of (net pnl / entry notional - the trade's BTC
 *   return over the same holding, signed by the trade's side), the trade counts by kind and exit reason,
 *   and mean(d) under the stressed costs (stressedSlippageBps).
 * - A pass names a candidate paper book for the owner's go. No pass: the layer is closed and recorded.
 *
 * POWER: not simulated before the signature (disclosed). With 1,461 days and a Bonferroni level of
 * 0.0028 one-sided, a difference must be large relative to its day-to-day noise to pass.
 *
 * RESULT (one run, 2026-11-24 on the VPS, commit e725bc86, image of crypto-trader with the three files
 * mounted, --network none, datasets b4c1a0461ca5 and 11c87b9c8a97, output
 * ~/lighter-track/pilot/fast-state/out/2026-11-24-result.json; no crash, no rerun):
 * NO TRIAL PASSES. Mean daily difference d (variant minus base) in bps, its lower bound at 1 - 0.05/18,
 * the three thirds, d under stressed costs, the variant's trade count:
 *   T80D-V1-F1   mean  -1.38  bound  -5.11  thirds  -1.91  -4.00  +1.77  stressed  -0.99  trades  6608  fail
 *   T80D-V1-F2   mean  -0.11  bound  -4.26  thirds  -1.50  -1.31  +2.49  stressed  +0.24  trades  6515  fail
 *   T80D-V2-F1   mean -12.26  bound -17.94  thirds -14.77 -12.13  -9.88  stressed -15.12  trades 17867  fail
 *   T80D-V2-F2   mean  -6.23  bound -11.11  thirds  -7.93  -6.08  -4.69  stressed  -7.86  trades 13574  fail
 *   T80D-V3-F1   mean  -5.57  bound -11.92  thirds  -6.85  -8.25  -1.60  stressed  -5.91  trades  8642  fail
 *   T80D-V3-F2   mean  -0.95  bound  -6.50  thirds  -1.97  -1.69  +0.81  stressed  -0.67  trades  6560  fail
 *   T80D-V4-F1   mean  -2.33  bound  -4.94  thirds  -3.83  -3.77  +0.61  stressed  -2.36  trades  8096  fail
 *   T80D-V4-F2   mean  -2.34  bound  -5.27  thirds  -5.02  -3.55  +1.56  stressed  -2.38  trades  8060  fail
 *   PC90D-V1-F1  mean  +1.02  bound  -4.16  thirds  -0.95  +0.73  +3.29  stressed  +1.51  trades  3966  fail
 *   PC90D-V1-F2  mean  +2.87  bound  -2.22  thirds  +1.31  +2.66  +4.64  stressed  +3.41  trades  3732  fail
 *   PC90D-V2-F1  mean -11.06  bound -17.46  thirds -14.34  -7.92 -10.91  stressed -13.54  trades 15072  fail
 *   PC90D-V2-F2  mean  -5.48  bound -10.49  thirds  -7.34  -3.75  -5.34  stressed  -7.37  trades 13047  fail
 *   PC90D-V3-F1  mean  -2.38  bound  -9.43  thirds  -3.75  -1.89  -1.52  stressed  -2.09  trades  4941  fail
 *   PC90D-V3-F2  mean  +2.08  bound  -3.75  thirds  +0.74  +3.06  +2.44  stressed  +2.71  trades  3766  fail
 *   PC90D-V4-F1  mean  -0.87  bound  -2.02  thirds  -1.94  -0.78  +0.11  stressed  -0.99  trades  6296  fail
 *   PC90D-V4-F2  mean  -0.92  bound  -2.09  thirds  -1.98  -0.76  -0.01  stressed  -1.03  trades  6278  fail
 *   STFD-V2-F1   mean  +0.01  bound  -1.04  thirds  -0.41  -0.64  +1.08  stressed  +0.02  trades  1838  fail
 *   STFD-V2-F2   mean  +0.11  bound  -0.61  thirds  -0.35  +0.14  +0.53  stressed  +0.11  trades  1838  fail
 * The base rules themselves over 2022-07-01 to 2026-06-30 (reported, not judged):
 *   T80D   mean daily net -1.62 bps (stressed -3.60), 7887 trades, per trade net -0.029%, minus BTC -0.071%
 *   PC90D  mean daily net -5.80 bps (stressed -7.46), 6224 trades, per trade net -0.136%, minus BTC -0.158%
 *   STFD   mean daily net -1.31 bps (stressed -1.81), 1838 trades, per trade net -0.106%, minus BTC -0.110%
 * Reading: the early exit on a fast flip (V2) costs 5 to 12 bps a day on T80D and PC90D in every third
 * (it pays round trips and cuts positions that recover); the rebound entry (V4) is negative on both rules;
 * the veto (V1) is about zero on T80D and positive in every third on PC90D with F2 (+2.87 bps a day) but
 * its bound is -2.22, so it does not pass. The layer is closed for these rules and nothing is promoted to
 * a paper book. The three base rules lose on history at 14 bps a round trip.
 */

export type FastReading = 'F1' | 'F2';
export type Variant = 'V1' | 'V2' | 'V3' | 'V4';
export type BaseRule = 'T80D' | 'PC90D' | 'STFD';

export interface TrialSpec {
  id: string;
  rule: BaseRule;
  variant: Variant;
  fast: FastReading;
}

const ALL_TRIALS: TrialSpec[] = [];
for (const rule of ['T80D', 'PC90D', 'STFD'] as const) {
  const variants: Variant[] = rule === 'STFD' ? ['V2'] : ['V1', 'V2', 'V3', 'V4'];
  for (const variant of variants) {
    for (const fast of ['F1', 'F2'] as const) {
      ALL_TRIALS.push({ id: `${rule}-${variant}-${fast}`, rule, variant, fast });
    }
  }
}

export const FAST_STATE_LOCK = {
  ledgerId: 'fast-state-v1',
  /** Set to the owner's words, the date and the commit of the signed text. Null: no return may be computed. */
  signature: {
    by: 'owner',
    date: '2026-11-24',
    words: 'Sign as written',
    textCommit: 'f2769be049f9add1b141403f513124901ecb5d87',
  } as null | { by: string; date: string; words: string; textCommit: string },
  trials: ALL_TRIALS as readonly TrialSpec[],
  universe: [
    'BTCUSDT',
    'ETHUSDT',
    'BNBUSDT',
    'SOLUSDT',
    'XRPUSDT',
    'ADAUSDT',
    'DOGEUSDT',
    'AVAXUSDT',
    'DOTUSDT',
    'LINKUSDT',
  ] as const,
  datasetHashPrefix: 'b4c1a0461ca5',
  fundingHashPrefix: '11c87b9c8a97',
  /** First perp bar loaded (readings and the SuperTrend series start here). */
  dataStartMs: Date.UTC(2022, 0, 1),
  /** Signal bars opening in [start, end) are traded; days in [start, end) are judged. */
  decisionSpan: { startMs: Date.UTC(2022, 6, 1), endMs: Date.UTC(2026, 6, 1) },
  bars: { slowMs: 4 * 3_600_000, fastMs: 3_600_000 },
  rules: {
    T80D: { reading: 'trend', upperQ: 0.8, lowerQ: 0.2, exitShift: 0.2 },
    PC90D: { reading: 'price4', upperQ: 0.9, lowerQ: 0.1, exitShift: 0.2 },
    STFD: { reading: 'supertrend' },
  },
  lookbackBars: 1080,
  minReadings: 540,
  maxHoldBars: 6,
  fast: { f1LookbackHours: 24, f2Period: 10, f2Multiplier: 3 },
  sizeFraction: 0.1,
  startEquity: 1000,
  costs: { takerFeeBps: 5, slippageBps: 2, stressedSlippageBps: 4 },
  decision: { alpha: 0.05, blockDays: 10, resamples: 10_000, seed: 20261124, thirds: 3 },
} as const;

export const TRIAL_COUNT = FAST_STATE_LOCK.trials.length;
