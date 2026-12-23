---
paths:
  - "src/lib/signals/cross-sectional/**"
  - "src/lib/paper-desk/**"
  - "scripts/research/rv-revalidation.ts"
---

# Research record: v8 and the 8-hour RV engine rv-v1 (CLAUDE.md sections 1 and 2)

Moved line for line from the project `CLAUDE.md` on 2026-12-12 (sections 1 and 2, the rv-v1 Status note and three history notes of section 3). It records closed or settled work. The current state of the project is the board, section 0 of `CLAUDE.md`.

### 1. Single-Asset Directional Signals (v1 to v8)
- The direction and exit study (24 configurations, charged as 54 trials in the ledger: D0, D1, D2 across E1, E2, E3, E4 at 1h and 4h) found that no configuration passes. Confirmation-period expectancy ranged from -0.347% to +0.169% per trade, with four positive point estimates. Exits tested were horizon, take-profit, target-and-stop and score reversal. There was no trailing-stop variant. Its reading that the calls' paths are those of random entries holds for the v8 calls at 1h and 4h. It tested no trailing stop and no exit on a second source, and it says nothing about exits on an entry with an edge.
- The v8 composite is slimmed down, not retired (PR #92, deployed 2026-10-15). Scalping 1m scoring and the monthly optimizer schedule are stopped. 5m to 1d scoring, outcome resolution and the paper desk still run, and v8 is labelled "Measured: no edge". The history is archived (tag `v8-final`, `~/archive/v8-final/` on the VPS) and SignalOutcome rows no longer expire. The RV verdict has landed. Retirement of v8 was decided against by the owner on 2026-10-24 (the 2026-10-16 literature review had recommended it): v8 keeps running, labelled "Measured: no edge", and keeps feeding lab-v1's L2 hypotheses. In the Round 4 re-test v8 at 4h passed every item except the deflated Sharpe (probability 0.38, +2.1 bps a day, 7 of 10 coins), so "no edge" means undetectable at this sample, not a measured zero.

### 2. 8-Hour Cross-Sectional Relative Value Engine (REJECTED 2026-10-15)
- **Cadence**: 8 hours at 00:00, 08:00, 16:00 UTC.
- **Universe**: `BTCUSDT`, `ETHUSDT`, `BNBUSDT`, `SOLUSDT`, `XRPUSDT`, `ADAUSDT`, `DOGEUSDT`, `AVAXUSDT`, `DOTUSDT`, `LINKUSDT` (DOT, not NEAR, `signal-symbols.ts:5-16`).
- **Prices**: since 2026-10-15 (PR #93) the live rule rv-v1 uses Binance USDT-M perp 8h klines through the shared engine `src/lib/signals/cross-sectional/engine.ts`. The earlier research and the legacy desk used spot candles (`load-dataset.ts:97`), which is part of why that validation is void.
- **Factor composite**:
  - 14-day cumulative momentum: 30%
  - 14-day residual momentum (beta-adjusted to BTC): 25%
  - Funding carry: 30%. This is minus the single latest settled funding print in (bar close - 8h, bar close], not a 14-day annualised yield. In rv-v1 a missing print skips the symbol (`carry_missing`) instead of the legacy silent 0, and settlements are synced from Binance REST before each signal.
  - Taker buy flow: 15%. This is the taker-buy share over 43 perp 8h bars. A missing taker volume skips the symbol (`flow_missing`) instead of the legacy 0.5 default.
- **Portfolio construction**:
  - Beta-neutral sizing equalises basket-average betas with equal weights within each side (`portfolio.ts:109-121`). It is not weights inverse to each asset's beta.
  - 4 concurrent legs: 2 long (ranks 1-2) and 2 short (ranks 9-10). Rank hysteresis buffer 2: a long exits when rank is 5 or worse, a short exits when rank is 6 or better.
  - No individual leg stop loss. The stop benchmarks behind that decision were spot-data runs among at least 14 unregistered configurations, so treat the decision as unverified.
  - The ±3 winsorisation never binds with 10 symbols (maximum absolute z is 2.846).
- **Execution**: v8 and rv-v1 send no order to a live venue. Venue order code exists since 2026-11 in the leveraged follower of the paper trader (`src/lib/trader/live/`, demo venue only, halted, see the `trader-ops` skill). The demo mirror (`src/lib/execution/`, `scripts/ops/demo-mirror.ts`) can mirror one paper-desk book onto the Binance USDT-M demo venue with market and conditional orders, off unless `DEMO_EXECUTION_ENABLED=true`. The rv-v1 paper desk (`src/lib/paper-desk/rv-desk.ts`, collections `rvsignals`, `rvbooks`, `rvsteps`) fills at the next 8h open: taker at that open, maker only if the first 1h bar trades through it, else taker. It started 2026-10-15 at the 2026-10-14 16:00 bar. The legacy book `rv-8h-buffer2` is archived read-only.
- **Costs**: rv-v1 uses the venue standard, 2 bps maker and 5 bps taker plus 2 bps slippage (7 bps per side on the taker track). The legacy desk's 1.8 bps maker was the BNB-discount profile.
- **Validation claims are void** (all previously listed returns, Sharpe, Deflated Sharpe and p-values: void, see session 30 handover):
  - The walk-forward permutation null is synthetic Gaussian noise (`cross-sectional-walkforward.ts:393-401`). Nothing is permuted or re-optimised, the 11 folds carry identical numbers, and the stitched out-of-sample series is a 2025-01-01 slice of one full-sample run. Its p_WF and Z measure nothing.
  - The in-sample permutation test uses fixed parameters, does not permute funding, and its net maker p of 0.012 fails the 1% bar. The 1,000-trial run omitted `--allow-lockbox` and excluded 2026-07-01 to 2026-10-12.
  - Full span including July to October 2026: +250.43% net maker, +117.80% net taker, on spot data and void as validation. The +270.18% headline excludes that span (the excluded 303 bars imply about -5.3% net maker and -8.4% net taker).
  - Deflated Sharpe used a default of 54 trials and an assumed variance (`cross-sectional-harness.ts:175, 236`). At least 14 configurations were run on the same history with no pre-registration and no ledger entry, and `1da5742` went to main without a PR.
  - Real annual turnover is about 180x, funding offset most of the maker fees, and the result rests on 100% maker fills.
- **Lead-lag harness** (`cross-returns-leadlag.ts`, deleted 2026-10-15 in #94): 27 in-sample regressions, no trade rule, hard-coded zeros for out-of-sample fields. Only ADA from BNB and ADA from BTC survived Bonferroni. Its Rank IC change was noise. The void cross-sectional harness, permutation and walk-forward scripts are quarantined (their `main()` exits 2).

### Status note on rv-v1 (from the Status block)

- rv-v1, the 8-hour RV rule, FAILED its pre-registered re-validation on 2026-10-15 (PR #95: G1 p 0.002 and G2 p 0.003 passed, G3 deflated Sharpe 0.10 failed, 2026 to date -22%). Its book reads `validationStatus: rejected` in production since 2026-10-18, and its paper desk keeps running only as a descriptive record. Its stored signals (`rvsignals`) feed lab-v1's L1 and L2, so the rv-v1 signal job must keep running. The earlier audit that voided its first validation is in `sessions/2026-10-14-session-30-handover.md`.

### History notes (from section 3)

- The question text was rewritten on 2026-12-02 after the owner's ruling "Sandbox (Recommended)". Until then it asked whether the Lighter track was still the plan of record.
- History: the 2026-10-14/15 plan (#88 to #95, all merged) corrected the docs, restarted the desk on the frozen rule rv-v1 with perp prices, and ran the pre-registered re-validation (lock and AMENDMENT 1 to 3 in `scripts/research/rv-revalidation.ts`, runner `scripts/ops/rv-revalidation-run.sh`). Its RESULT block (PR #95) records the FAIL.
- The next-version plan (new live scorer, confirmation delay, disjoint segments A, B, C plus a training-lookback arm, realtime relay) lives in `~/.claude/plans/plan-based-on-1485863b-30da-49e1-a599-5a-happy-hellman.md`. The latest session handover in `sessions/` says where it stands.
