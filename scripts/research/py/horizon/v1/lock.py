"""HORIZON V1 LOCK (ledger ids horizon-v1 and horizon-v1-flag). Two trials: trial M, the model's volatility state of rule
5d, and trial F, the simple flag of rule 5f (owner 2026-12-03: "Yes, test both"). Each has its own ledger line of one
trial, its own statistic, null, p and verdict. This text is the specification. It becomes the docstring of
scripts/research/py/horizon/v1/lock.py. No return of the stream of rule 6 was computed before this text and the code
beside it were written, and nothing may change after the first real run.

THE QUESTION. Does staying out of the market while a volatility state is HIGH improve the risk-adjusted return of a
fixed long stream by more than staying out for the same number of days, in spells of the same lengths, at random
times? In the program's words: does the state layer (trade or stay out) do more than cut exposure.
The same question is asked of the simple flag "yesterday's volatility was in the top fifth" (trial F). The two
verdicts are separate. No test of whether the model's state does better than the flag is made, and no result of
this lock shows that it does.

WHAT EACH ANSWER LEADS TO (owner 2026-12-03: "Advice may be proposed"). Each trial has its own verdict by rule 10.
- M PASS, F not PASS: the research version of the state layer (implementation map unit 4) is accepted on history. The
  app version (unit 5, with a bar-for-bar parity test) may be proposed to the owner, and wording that tells a user to
  trade or to stay out on the model's state may be proposed to the owner. The result does not say that the model's
  state does better than the flag. Every proposal is the owner's decision, carries the label "passed one historical
  test on a span already read by about 4,500 trials, not confirmed on any later data" and quotes the false-pass
  rates of the POWER block, the measured chance of at least one lucky pass of rule 14 (d), and the mean and the
  variance of B on HIGH and on NORMAL days of the passing trial (rule 12). Nothing goes into the product on a pass
  alone. No forward test is planned (owner 2026-12-02: backtest only). Parked items P1 and P16 of the concept report
  may be reopened as labelled explorations with their own trial counts.
- M PASS and F PASS: as above, and the result says "the model's state is not shown to add anything over the simple
  flag". A proposal uses the flag. No number of rule 12 may be given as a reason to prefer the model's state.
- F PASS, M not PASS: a proposal may use the flag only, under the same conditions. Unit 5 is not built on the model's
  state.
- Neither passes: no trade-or-stay-out wording is added to the product. The existing volatility regime line
  (src/lib/costs/volatility-regime.ts) stays a risk reading. Unit 5 is not built on this state. P1 and P16 stay
  parked. A trial that reads CANNOT BE DECIDED counts as not passed for the product, and its question stays open for a
  later lock on later data.
- Whatever the result: no book, no rule, no engine version, no lab slot, no sizing rule, no direction call (rule 13).

WHAT THIS READ CAN AND CANNOT SAY. It is one in-sample read, of two trials on the same days, on a span that 4,535
trials had read when this text was drafted (rule 2). Each trial is judged at p <= 0.10 (owner 2026-12-03: "0.10 each",
against the drafter's recommendation of 0.05 each). When both states are independent of the stream, the chance that
at least one of the two passes is between 0.10 and 0.20 (about 0.19 if the two tests were independent). When both
states know only volatility and the stream drifts upward, as the ten survivors' stream does, each trial passes
alone more often than one time in ten and at least one passes far more often: 0.24 to 0.31 in synthetic runs of
2026-12-03 (the fourth gate's and the drafter's), about one run in four to three in ten. The owner kept 0.10 each
knowing these rates (2026-12-03: "Keep 0.10 each"). The measured rates (rule 14, dry run of 2026-12-03, 1,000 replicates
each) are: at least one of the two passes in 0.164 of replicates when the states are independent of a stream that
drifts at a Sharpe of 0.5 (a), in 0.152 under drift regimes (b), and, with states that know only volatility (d), in
0.226 at a Sharpe of 0, 0.266 at 0.5 and 0.325 at 1.0. Trial M passes (whatever trial F does) in 0.130, 0.141 and 0.179 of replicates in
those three settings and trial F (whatever trial M does) in 0.132, 0.182 and 0.215. The measured chance of at least one
lucky pass is 0.325 at its largest and 0.266 at a Sharpe of 0.5.
The thresholds 0.80, 0.60, 365 days and five days are the design of reading digest 15 (section 4), which that
digest's own
verification table marks as not from a primary source. The ten coins are today's large coins, chosen with hindsight,
so the stream's drift is that of survivors. The judged span opens a week before the May 2022 collapse and contains
the November 2022 and October 2025 crashes, all known to the designers. The by-year view shows how much of the result
they carry. The power is low (POWER below).
A pass of a trial shows that, on this one stream and span, leaving the market on that state's HIGH days gave a
higher Sharpe ratio than leaving it on random days of equal number and run lengths, at p <= 0.10 under the
run-length null. It does not show that HIGH days are worse for a long. A state that forecasts only volatility, with
no information about
returns, passes this test more often than one time in ten: 0.13 to 0.18 for trial M and 0.13 to 0.22 for trial F in the
dry run of rule 14 (d) (drift Sharpe 0 to 1.0), 0.11 to 0.17 and 0.12 to 0.19 in the power table over six drift settings,
more with a stronger upward drift, and the ten coins' drift is lifted by survivorship. The mean and the variance of B on HIGH and
on NORMAL days (rule 12) say which route a pass took. A pass does not show an edge, a direction, or that the result
holds on another stream or later. A FAIL means "not shown at this power". It does not mean "shown to be absent".

CODE IS PART OF THE LOCK. lock_digest() is the sha256 of the bytes of every horizon/v1/*.py file, sorted by name. The
package imports nothing outside horizon/v1 except the Python standard library, numpy and pandas. Every output records
the digest, the git commit and the numpy and pandas versions. Any change to a horizon/v1/*.py file after the first
real run (rule 8) needs a new ledger id. Once signed, horizon/v1/*.py, the anchor and the ledger entry are never
edited, except that a signed amendment is added to the anchor beside the first (rule 8). A change between the signature and the first real run is refused by run (the anchor's digest differs) and
needs a new signature, recorded as an amendment beside the first. The command run refuses a dirty tree (or needs
HORIZON_GIT_HEAD and HORIZON_TREE_CLEAN=1 in the research image, recorded as "attested by environment"). It runs
only in the research image, on the research server, with --network none, a memory cap and --user.

REGISTRATION ANCHOR. scripts/research/py/records/horizon_v1_registration.json holds the lock digest, DATA_SHA256
(rule 1), JUDGE_FIRST and N as the count printed them, per trial K, the number of HIGH days, the number of position
changes and the number of days without a reading as the count printed them, the two ledger ids, the sha256 of
E2Xr2's manifest.json (the manifest the trust checks read), the sha256 of the two repair logs of rule 1,
the sha256 of the outputs of the trust checks and of the return-free checks 1 to 3 (CHECKS below, for data-check the
output of the standalone run before the count), and the owner's signature (date and the digest signed). run refuses
to start when the file is absent, when the lock digest run finds differs from the digest named by the owner's
signature in the anchor (after a signed amendment: from the digest named by the owner's signature on the newest
amendment), when DATA_SHA256, the sha256 of manifest.json or the two ledger ids differ from what run finds, or when
the owner's signature is missing. The sha256 of the outputs of the checks and of the repair logs are a record and
are not recreated by run. run builds both states
before any return is computed and stops unless each
trial's four counts equal the anchor's. The anchor, this lock and the ledger entry are added in one commit. Every
difference that a trust check reports as explained is written into the anchor with its explanation, and the owner
approves that list before DATA_SHA256 is filled. The result is written to
scripts/research/py/records/horizon_v1_result.json.

1. DATA. One dataset, E2Xr2, made from one export, E2X, written by scripts/research/export-dataset.ts (file sha256
   7876eb368741c6a5417e36c3a70ac003c51079204dc044b5d3f8a2d3b76f91f7) from the production database after the f1 dry
   run on that server has ended and the deploy step that follows it is finished: datasets perp and funding, perp
   series klines, intervals 5m, 1h and 1d, the ten
   signal coins (BTCUSDT, ETHUSDT, BNBUSDT, SOLUSDT, XRPUSDT, ADAUSDT, DOGEUSDT, AVAXUSDT, DOTUSDT, LINKUSDT),
   2020-01-01T00:00:00.000Z to 2026-06-30T23:59:59.999Z, into an empty folder. 40 files: perp/<SYMBOL>/5m.jsonl.gz,
   1h.jsonl.gz and 1d.jsonl.gz, and funding/<SYMBOL>/settlements.jsonl.gz. Kline rows carry t (open time, epoch ms
   UTC), o, h, l, c, v, qv, n, tbv. Settlement rows carry t, rate, intervalHours. E2X's datasetHash is
   281ddad23113b5b196443e2479be8042adf113b696b5ecc221b013223f68975e. Binance's archive klines lack the trades of
   2024-10-28 from about 19:59 to about 21:13 UTC for all ten coins, and E2X's 5m bars 19:55 to 21:10, its 1h bars
   19:00, 20:00 and 21:00 and its 1d bar of that day are short of them. E2Xr is E2X repaired by horizon/v1/repair.py:
   per coin those 16 5m bars are rebuilt from Binance's archive aggregate trades of 2024-10-28 (ten files, sha256
   pinned in repair.py), and the three 1h bars and the 1d bar from the repaired 5m bars, 20 rows per coin, 200 in all.
   Every other row and every funding file is E2X's, byte for byte. The repair writes a log of every changed row, and
   E2Xr's manifest.json names the repair. 2024-10-28 stays void under rule 4a: its 5m bars 16:25 and 16:30 have
   zero volume on all ten coins, a pause that every source shows.
   On the three coin-days of the 7 T8 bars that the trades check of 2026-12-18 read, BTCUSDT 2023-11-10 and
   XRPUSDT 2020-01-16 and 2020-01-17, E2Xr's 5m bars disagree with Binance's archive aggregate trades. That check
   read no other day. E2Xr2 is E2Xr repaired by horizon/v1/repair2.py. From those trades (three files,
   sha256 pinned in repair2.py) it rebuilds exactly the 5m bars over the floor of the trades check rule of
   2026-12-18 (sha256 9605acec16df28e475f096dd151430d30ffc2cf8a39be33cc5b34de43b67d6f9) on those days: BTCUSDT
   15:05 to 16:40 (20 bars, 19 of them with zero volume in E2Xr) and XRPUSDT 2020-01-16 23:45 and 2020-01-17 00:15
   and 00:25, 23 rows, and the 1h and 1d bars they feed, each rebuilt as the aggregate of all its 5m bars, 7 rows.
   The repair 2 log records for each of these 30 rows whether its bytes changed: 27 did, and BTCUSDT's 1h 15:00
   and 16:00 and 1d 2023-11-10 came out equal to E2Xr's. Every other row and every funding file is E2Xr's, byte
   for byte, and E2Xr2's manifest.json names both repairs. BTCUSDT's 2023-11-10 counts under rule 4a in E2Xr2 (it
   was void in E2Xr).
   DATA_SHA256 is E2Xr2's datasetHash (the sha256 of its 40 file sha256 values, sorted, joined by newlines).
   DATA_SHA256 = 4cd21ea2343e956f6b85de2f08d4dcb63ff194e2a5498ebcbebff4136ecda7ad.
   The study reads the 20 files 5m.jsonl.gz and settlements.jsonl.gz. The 1h and 1d files are opened only by the
   trust checks. Nothing with t at or after 2026-07-01 00:00 UTC is read. No other dataset is read.

2. WHAT HAS ALREADY BEEN READ ON THIS SPAN.
   - 2020-01-01 to 2021-12-31 is the holdout H of Round 4. It is SPENT: its perp 5m klines and premium index were read
     once (read id 02a386b0, family C finalist C_LHAR-X_1h, FAILED on 4 of 10 coins, the stay-out flag held: flagged
     hours had 2.26 times the realised volatility of the others, interval 2.00 to 2.55). No return of a trading rule
     was computed on H perp 5m bars. Perp daily bars and funding of 2020 to 2021 were read by the broad daily studies
     (ledger baseline and next-version-r2), and spot bars of those years by the baseline trials.
   - This lock reads H rows as history only: the ten coins' 5m bars from each coin's first bar, squared returns, to
     fit the forecasts and to fill the 365-day rank windows. No judged day lies in H and no return of the stream is
     computed on H (JUDGE_FIRST is expected on 2022-05-01, rule 5c). The owner's signature on this digest is the
     permission to read them. The return-free count (CHECKS) reads the same rows once before the signature, on the
     owner's decision of 2026-12-01.
   - 2022-01-01 to 2026-06-30 is the development span D. Every ledger entry since the baseline has read it: Round 4
     (families A, B, C and D, controls, re-tests), pilot-p1, v9-historical, fast-state-v1 and the earlier rounds.
   - Volatility on this span specifically, five reads. (i) The 9 family C forecasts: the daily log-HAR C_LHAR_1d
     passed its forecast criteria on 7 of 10 coins and was reported, not validated. It lost to plain persistence on
     AVAXUSDT and DOTUSDT, so for those coins the forecast step may add nothing over a trailing realised variance.
     The 1h stay-out flag read 2.13
     times, interval 2.00 to 2.27. (ii) The product's regime line: BTCUSDT 2022-07-01 to 2026-06-30, a top-fifth day
     follows a top-fifth day 41.4% of the time against 14.6%, post hoc. (iii) The v9 state test: score correlations
     split by that regime at 1h and 4h, no rule met. (iv) Family D's inverse-volatility weights, 0 of 9. (v) The DVOL
     and skew families of the baseline.
   - No record was found of a long stream's return conditioned on a daily volatility state with hysteresis. That is a
     search result, not a proof.
   - Sandbox output on these ten coins that splits price behaviour by a volatility state, in existence when this
     text was signed: none that splits returns, trade results or episodes. One output splits a cost: CM1 run
     cm1-20261214T001810Z (statement.md, tables.json, tables.md, hourly.csv, hours.csv and setup.json of the Mac
     copy, counts.json on the research server, unopened, and the per-coin addendum
     cm1-20261214T001810Z-per-coin-addendum.md beside them) gives the order-book execution cost of the ten coins,
     and of rank groups, separately for calm hours and stressed hours (BTCUSDT's 1h range above its 95th
     percentile over every hour from 2023-05-16 to 2024-03-30, 384 of 7,680 hours, of which 57 fall on the 15
     sampled days on which the cost was measured). Handover 64 quotes the calm and stressed figures by rank group
     and by coin in its entries of 2026-12-14 at 02:01Z and 07:01Z. Read before signing by: the research lead
     (first read, alone, on 2026-12-14 from about 01:58 UTC), the coordinator (statement.md, whose twenty coin
     lines carry each coin's hourly calm and stressed figures, checked at 02:02 UTC, and the addendum's hash at
     07:13 UTC, when by its word it opened no coin row) and the owner, to whom the statement and the addendum
     were sent through the coordinator that day. The eight files of the Mac copy (the six named above, check.json
     and ranks.csv) went read-only to the coordinator and the audit seat on 2026-12-14. Handover 64, which every
     seat reads, quotes the figures, so every seat is counted as exposed. By the owner's ruling of 2026-12-02 the
     sandbox atlas (M1 run A, config
     vol_split false) withholds its split by volatility tercile until this lock's result is committed. avol, ats
     and vret were never computed.
   - 2025-01-01 to 2026-06-29, 545 judged days, lies in the span the owner sealed for the research sandbox on
     2026-12-02 (2025-01-01 to 2026-10-31). This lock reads those days under its own registration. Its result and its
     by-year view show something of 2025 and 2026 to the people who design sandbox studies. Every sealed read of the
     sandbox lists this result when it exists at the time of that read.

3. CLOCK. T(D) is 00:00:00.000 UTC of calendar day D. A day is [T(D), T(D) + 24 h). The decision for day D is made at
   T(D) from 5m bars with open time before T(D). The position for day D is taken at MARK(D) = T(D) + 300,000 ms, the
   open of the next 5m bar, and held to MARK(D + 1).

4. THE VOLATILITY FORECAST, for each of the ten coins separately, from that coin's own bars only.
   a. Day RV. A day is valid for a coin when its file rows are exactly the 288 open times T(D), T(D) + 5 min, ...,
      each with finite positive o, h, l, c and finite v above zero. Rows are sorted by t and a duplicate t keeps the
      first. r_1 = ln(c_1 / o_1), r_i = ln(c_i / c_(i-1)) for i from 2 to 288, RV(D) = sum of r_i squared. An invalid
      day has no RV. The day a coin is listed is invalid because its first bars are absent.
   b. Components at D, from days before D only. PREV = RV(D - 1). WEEK = the mean of the valid RV among D - 7 to
      D - 1, needing at least 6. MONTH = the mean of the valid RV among D - 30 to D - 1, needing at least 26.
      x(D) = [1, ln PREV, ln WEEK, ln MONTH] with ln(v) = ln(max(v, 1e-12)). A missing component means no x(D).
   c. Fit. Refit instants are T of the first day of every UTC month, the same for every coin. For a refit R the
      coin's training days are those with x(D) and RV(D) present, T(D) + 24 h strictly before R, and T(D) at or after
      R minus 24 calendar months. With fewer than 180 training days the coin has no fit and no forecast for that
      month. Otherwise beta is the ordinary least squares solution of ln RV on x (numpy.linalg.lstsq, rcond None) and
      s2 = the residual sum of squares / (n - 4).
   d. Forecast. For every day D with T(D) in [R, next refit) and x(D) present: f(D) = exp(x(D) . beta + s2 / 2), with
      the coin's beta and s2 of R. A forecast is stored as made and never recomputed. A forecast that is not finite,
      or not above zero, is absent (no forecast for that coin and day). The exponent is evaluated so that an overflow
      gives an absent forecast and not an error. For every coin and refit the result record holds the number of
      training days, the condition number of the regressor matrix, beta, s2 and the smallest and largest forecast of
      the month. The return-free count (CHECKS) prints the same per coin and refit without the two forecasts, and per
      coin the number of absent forecasts of this kind and the number of forecasts above 100 times the coin's median
      forecast.

5. RANK, READING AND STATE. The order is fixed: per coin RV, components, fit, forecast and rank, then the median
   across coins, then one hysteresis and one dwell rule on the median. No coin has a state of its own.
   a. Coin rank. q_i(D) = (the number of days j in D - 365 to D - 1 on which coin i has a forecast with
      f_i(j) < f_i(D)) / (the number of days in that range on which coin i has a forecast). q_i(D) exists when f_i(D)
      exists, day D - 365 is on or after the coin's first forecast day, and at least 330 of the 365 days have a
      forecast.
   b. Reading (owner decision A: the median of the coin ranks). Let v_1 <= ... <= v_k be the coin ranks that exist
      on D. The reading m(D) exists when k >= 8.
      m(D) = v_((k+1)/2) when k is odd and (v_(k/2) + v_(k/2+1)) / 2 when k is even.
   c. JUDGE_FIRST is the first day on which all ten coin ranks exist (owner decision B). JUDGE_LAST is 2026-06-29.
      The judged days are JUDGE_FIRST to JUDGE_LAST, N of them. Before JUDGE_FIRST there is no reading and no state.
      The command run builds the state only for the days JUDGE_FIRST to JUDGE_LAST and refuses to start unless the
      state's first day equals the JUDGE_FIRST that the count printed and the anchor holds, its last day equals
      2026-06-29, every one of the ten coins has both study files, and the data check of CHECKS B.1 holds.
   d. The state is NORMAL on JUDGE_FIRST unless m(JUDGE_FIRST) >= 0.80, in which case it is HIGH. On each later day
      the state changes only if the current state began at least 5 days earlier: NORMAL becomes HIGH when
      m(D) >= 0.80, HIGH becomes NORMAL when m(D) < 0.60. A day without a reading keeps the state. So every run lasts
      at least 5 days, except a run cut by the end of the span.
   e. A spell is a maximal run of consecutive HIGH days among the judged days. K is the number of spells. Every
      separate run counts (owner decision 6).
   f. THE FLAG (trial F), "yesterday's volatility was in the top fifth", Null B of reading digest 15. It uses no fit,
      no forecast, no hysteresis and no dwell. Coin rank: u_i(D) = (the number of days j in D - 365 to D - 1 on which
      RV_i(j - 1) exists and RV_i(j - 1) < RV_i(D - 1)) / (the number of days j in that range on which RV_i(j - 1)
      exists). u_i(D) exists when RV_i(D - 1) exists and at least 330 of those 365 days have an RV_i(j - 1). No start
      condition other than the 330 days applies. Reading:
      w(D) is the median of the coin ranks u_i(D) that exist, by the formula of rule 5b, and exists when at least 8
      do. State: on JUDGE_FIRST the flag is HIGH when w >= 0.80 and NORMAL otherwise. On each later judged day it is
      HIGH when w(D) >= 0.80 and NORMAL when w(D) < 0.80, and a day without a reading keeps the state of the day
      before. The judged days are those of rule 5c, the same for both trials. The count (CHECKS) must find w on
      JUDGE_FIRST, or trial F is not registered. Spells and K_F are counted as in 5e. The threshold 0.80 is the flag's
      name and is not set to give the flag the HIGH share of the model's state (digest 15 asks for an equal duty
      cycle, which would need a threshold chosen on the data).

6. THE STREAM.
   a. Mark. P(i, D) is the open of coin i's 5m bar with open time MARK(D), valid when the bar exists with finite
      positive open and v above zero.
   b. Coin day return. R(i, D) = P(i, D + 1) / P(i, D) - 1 - F(i, D), where F(i, D) is the sum of the settlement rates
      of coin i with t in (MARK(D), MARK(D + 1)]. It is valid when both marks are valid. No rate is assumed: a
      settlement that is absent from the file adds nothing and is counted (rule 12).
      Settlement rows are sorted by t and a duplicate t keeps the first, as for bars (rule 4a). The trust check T7
      lists every duplicated t (none is expected: the database key is the coin and the settlement time).
   c. Basket. B(D) is the mean of the valid R(i, D) over the ten coins when at least 8 are valid. Otherwise D is a void
      day and B(D) = 0.
   d. Position. g(D) = 0 when the state of D is HIGH, else 1. Rules 6d to 12 are carried out once with the state of
      rule 5d (trial M) and once with the flag of rule 5f (trial F). The basket B(D) is the same in both.
   e. Cost. COST = 0.00074 per change of position (taker fee 5 bps plus the mean of the ten coins' taker slippage in
      r4/costs.py, 2.4 bps). k(D) = 1 when g(D) differs from g(D - 1), for D after JUDGE_FIRST, else 0.
   f. Filtered stream. X(D) = g(D) x B(D) - COST x k(D), for every judged day.

7. THE STATISTIC. S = mean(X) / sd(X) over the N judged days, sd with N - 1. The claim is one-sided: staying out on
   HIGH days gives a higher S than random stay-out. The opposite tail is reported and can support no claim.

8. THE NULL. Write the judged days as alternating runs. Let the HIGH run lengths in time order be h_1..h_K and the
   NORMAL run lengths n_1..n_M. One draw: a = rng.permutation(K), then b = rng.permutation(M). The draw's state
   sequence starts with the same state as the real one and alternates, taking HIGH lengths in the order a and NORMAL
   lengths in the order b. Every draw has the same number of HIGH days, the same run lengths and the same number of
   position changes as the real state. One timeline is permuted and applied to all ten coins. The returns B(D) are
   never moved, so the dependence between coins and between days is the real one in every draw. For each draw rules
   6d to 7 give S*.
   DRAWS = 10,000. rng = numpy.random.default_rng(SEED), SEED = 20261201, created once, used for the 10,000 draws in
   order and for nothing before them.
   Trial F has its own generator, numpy.random.default_rng(20261202), created once and used for trial F's 10,000 draws
   and then its 2,000 circular shifts, with the flag's own run lengths. Trial M's numbers do not depend on trial F in
   any way: its generator, its draws and its order of computation are those of a one-trial run.
   One circular shift is rng.integers(0, N). Each trial's 2,000 shifts (rule 12) are drawn in order after its 10,000
   draws, on its own generator.
   p = (1 + the number of draws with S* >= S) / (1 + DRAWS). A draw with an undefined S* counts as S* >= S. An
   undefined S gives p = 1.
   The command run computes every number of rules 7 to 12 for both trials, and the side-by-side view, before it
   writes or prints any of them.
   THE FIRST REAL RUN. A run that stops with an error before it has written or printed S, p or any number of rule 12
   is not the first real run. It is logged, the defect is corrected by an amendment the owner signs (the new lock
   digest is written into the anchor beside the signed one), the run is repeated with the same SEED, and every
   attempt is listed in the result. The first run that writes or prints any of those numbers is the first real run.
   After it nothing changes: any change needs a new ledger id. A trial whose numbers the first real run did not
   produce reads CANNOT BE DECIDED, is charged, and is not run again under this lock.

9. THE KILL LINE. The plan's kill line (p above 0.10, or fewer than 15 high-volatility spells) is carried out by
   rules 10 and 11, for each trial with its own p and its own K: p above 0.10 is a FAIL, fewer than 15 spells is
   CANNOT BE DECIDED.

10. PASS, FAIL, per trial (owner 2026-12-03: "0.10 each"). A trial reads PASS when its p <= 0.10 and its K >= 15 and
    no condition of rule 11 holds for it. It reads FAIL when its p > 0.10 and no condition of rule 11 holds for it.
    The two verdicts are separate: neither trial's p is adjusted for the other, and the chance that at least one
    passes is stated in WHAT THIS READ CAN AND CANNOT SAY and measured by JOINT in rule 14. If a trial's part (b) of
    rule 14 missed its gate (owner 2026-12-03: "Check first, then decide"), that trial's PASS also needs its
    circular-shift p of rule 12 at or below 0.10, and with p <= 0.10 and a circular-shift p above 0.10 that trial
    reads FAIL.
    Both trials met part (b) of rule 14 (M 82, F 95 of 1,000, gate at most 125). The plain rule applies to both: no
    circular-shift p is required for either PASS.

11. A trial reads CANNOT BE DECIDED when any of these holds for it, whatever its p is: (a) its K < 15, (b) more than
    2% of judged days are void days, (c) more than 2% of judged days have no reading of its kind (m for trial M, w for
    trial F), (d) its HIGH days are under 10% or over 60% of judged days, (e) N is under 1,400. (b) and (e) are common
    to both trials. The return-free count (CHECKS) reads (a), (c), (d) and (e) for each trial before the signature, so
    the owner signs knowing them. If the count fails any of them for trial M, the lock is not registered and no trial
    is charged. Trial F is not run alone. If the coverage check (CHECKS) finds (b) failing, the lock is not
    registered. If the count fails only for trial F, the owner is told, trial F is struck from this text before the
    signature, the struck text goes to the delta gate, and the lock is registered with trial M alone and one ledger
    line.

12. REPORTED, NOT JUDGED (views of the two trials, each view given per trial, they add no trial and rescue nothing).
    - The two states side by side: the days on which both are HIGH, only the model's state, only the flag, and
      neither, with the mean and the variance of B on each of the four sets. S of trial M less S of trial F. No p is
      computed for that difference, and it supports no claim. It includes the cost of each trial's position changes,
      which differ in number.
    - N, K, JUDGE_FIRST, the HIGH share, the run lengths, the number of episodes (spells merged when fewer than 30
      NORMAL days apart).
    - S and the unfiltered S of B, both times sqrt(365). The mean and the variance of B on HIGH and on NORMAL days.
    - Mean ln(1 + X) (ending wealth, owner decision 3), the maximum drawdown of X and its Calmar ratio, each with its
      p under the same draws.
    - p of the opposite tail. S and p by calendar year. Each coin's share of the sum of X.
    - p under 2,000 circular shifts of the state (drawn after the 10,000, same generator).
    - The share of the result carried by the five spells with the largest stay-out gain net of their entry and exit
      costs.
    - The counts of void days, invalid marks per coin, invalid days per coin, days without a forecast per coin, days
      without a reading, and settlements more than 8 h 1 min apart per coin.
    - How these views are computed. The drawdown and the Calmar ratio are taken on compounded equity (the running
      product of 1 + X). Calmar is (exp(365 x mean ln(1 + X)) - 1) over the maximum drawdown. The drawdown's p is in
      the lower tail (draws with a drawdown at least as small). S and p by
      calendar year come from slices of the 10,000 full-span draws, not from draws made per year. A coin's share
      splits the cost of a change equally over the coins. The share carried by those five spells is their
      stay-out gain net of their entry and exit costs over the same figure for all spells. A circular shift is drawn
      uniformly on 0 to N - 1, zero included. Settlement gaps are counted over the judged days and from the last
      settlement before them. Variances by state use n - 1.

13. WHAT IS NOT DONE. No threshold, window, dwell, refit rule, coin set, cost or statistic is tuned. No third state
    (a single coin's state, the median of forecasts, a majority of per-coin states, a start with fewer coins, DVOL,
    the product's regime line) and no other stream is evaluated on real returns under these ids. No rule, book or
    engine version follows from any result. No result is read before the owner has signed and the anchor, lock and
    ledger entries are committed. The "yesterday was in the top fifth" flag of reading digest 15 (its Null B) is run
    on real returns as trial F and in no other form: no other threshold, window, hysteresis or dwell of it.

14. DRY RUN, before the signature, on synthetic data only, with horizon/v1/synthetic.py (inside the lock digest).
    Every replicate draws synthetic daily RV and daily returns for the ten coins from their recorded first days
    (the generator of horizon/v1/synthetic.py, base setting, correlation 0.85 between two coins' latent log variance;
    the RV that the rules read adds independent noise of standard deviation 0.08, so its own correlation is 0.837) and runs rules 4b
    to 8, 10 and 11 (a) and (d) on them as written, with 1,000 draws in place of 10,000, 1,000 circular shifts in
    place of 2,000, no cost and no funding.
    The seeds of every replicate are constants of synthetic.py, fixed before its first run. The dry run is run once.
    A run that stops with an error before it prints any count is repeated after a logged fix, and every attempt and
    its commit are listed in RESULTS. No part is run again for any other reason, except the second run named below.
    (a) Level, constant drift. The state is built from a second set of ten synthetic coins that is independent of
        the stream. The stream drifts upward at an annual Sharpe ratio of B of 0.5. 1,000 replicates. Gate: at most
        125 passes.
    (b) Level, drift regimes. As (a), but the stream's daily mean switches between an upward and a downward value
        worth an annual Sharpe ratio of B of plus and minus 1.0, each regime's length drawn from a geometric law
        with a mean of 120 days, the first sign drawn with equal chance. 1,000 replicates. Gate: at most 125 passes.
    (c) Planted effect. The state is built from the stream's own coins and that state's HIGH days are 0.4% a day
        worse for the stream, with no other drift. 200 replicates. Gate: at least 140 passes.
    (d) No information, the state from the stream's own coins. The stream's daily mean is constant at an annual
        Sharpe ratio of B of 0, 0.5 and 1.0, with no other effect. 1,000 replicates each. No gate. For each setting
        the number of replicates in which trial M passes, trial F passes, at least one passes, and both pass is
        counted.
    A count of at most 125 has a chance of 0.995 when the true rate is 0.10, of 0.71 when it is 0.12 and of 0.01
    when it is 0.15: the level gates detect a rate of 0.15, not a modest excess.
    TRIAL F. Parts (a), (b) and (d) are run for the flag of rule 5f on the same replicates as for trial M: in (a)
    and (b) the flag is built from the second, independent set of coins, in (d) from the stream's own coins. Part
    (c) for trial F is a separate set of 200 replicates in which the stream's own coins build the flag and the
    flag's HIGH days are 0.4% a day worse for the stream. The planted part for trial M places the effect on trial
    M's HIGH days only. The gates are the same and apply to each trial alone.
    JOINT. In (a), (b) and (d) the number of replicates in which at least one of the two trials passes is counted.
    It has no gate. The largest of these rates, and the rate of (d) at an annual Sharpe ratio of 0.5, are written
    into WHAT THIS READ CAN AND CANNOT SAY and into the POWER block before the signature, as the measured chance of
    at least one lucky pass.
    Gates on the level are one-sided: (a) and (b) miss their gate only above 125. If (a) or (c) of trial M misses
    its gate, the lock is not registered and neither trial is charged. If (a) or (c) of trial F misses its gate, the
    owner is told, trial F is struck from this text before the signature and the struck text goes to the delta gate.
    If a trial's (b) is above 125, the circular-shift condition of rule 10 applies to that trial, and its (a), (b)
    and (c) are run once more with that condition, on new replicates whose seeds are fixed in synthetic.py. If any
    of the three then misses its gate, the consequence above for (a) or (c) applies to that trial, including when
    the miss is in (b). The POWER block is rewritten from the second run. There is no third run.
    RESULTS (one attempt, no error stop, no second run): `synthetic.py` at commit 3a14c192260f6e63b0cd848499e120a985d04f30
    (sha256 3a064e74282e58810ec73fcf39d7dd5936123c2189a4661bc6f3347cee846589), seed 20261204, run 1, finished
    2026-12-03 09:10:23 UTC, 8,068 s, 5,400 replicates. (a) level, constant drift, at most 125 of 1,000: trial M 84,
    trial F 101, PASS. (b) level, drift regimes, at most 125 of 1,000: M 82, F 95, PASS. (c) planted effect, at least
    140 of 200: M 175, F 161, PASS. (d) no information, state from the stream's own coins, per 1,000 replicates: at a
    Sharpe of 0, M 130, F 132, at least one 226; at 0.5, M 141, F 182, at least one 266; at 1.0, M 179, F 215, at least
    one 325. JOINT in (a) 164 and in (b) 152. Consequences: no gate of rule 14 bars registration of either trial, no
    circular-shift condition applies to either trial, the verdict rule of both is the plain one. The recorded output is
    `dry_run_result.json` of the run (9,746 bytes, read once by the research lead on 2026-12-03).

CHECKS, before the signature. No check computes a return of the stream of rule 6, a statistic or a p. Each prints
counts, hashes and the times of structural problems only. The sha256 of the output of every trust check and of the
return-free checks 1 to 3 is written into the anchor. The trust outputs written into the anchor are those of the
last run of each of T1 to T10 and T6b on E2Xr2. Each of them, and each repair log, records the lock digest it ran
with. That digest differs from the signed digest because horizon/v1 changes after them (at least lock.py:
DATA_SHA256 and what CHECKS B lets change before the signature). Outputs of checks run on E2X
or E2Xr are not trust outputs of this text.
A. TRUST CHECKS ON THE EXPORT, before DATA_SHA256 is filled. They run on the research server with --network none
   (T1 reads its two hashes on production, see T1), on copies of E2Xr2, of the Round 4 exports H (2020 to 2021,
   datasetHash 346e4747c566214d67c9246f164d7e3a551c091928be74511e0526a3b12e067e) and D (2022-01-01 to 2026-06-30,
   datasetHash 11c87b9c8a97c367b6cd7c0c983f4d2bd9e940f62856a85c6e76537ac18a9a62) and of the repaired copy research-p3c
   (datasetHash P3C_SHA256, below), each copy checked against its manifest's sha256 values and its datasetHash (for
   H, D and research-p3c the value named here, for E2Xr2 the manifest's own, recomputed from its 40 values). The H
   manifest that T3, T5 and T7 read has sha256 56f3e7157813faba35442fbb0393bce725e3e1e948d26be76cae26f3e0093fb3. A
   comparison is for equality of rows. Every trust output records the sha256 of the manifest.json of each export it
   read.
   P3C_SHA256 = b4c1a0461ca518f802ef0001a8d0c535fc1b8544ddcf95c0ee28120e4c302d18.
   T1  Exporter identity. The sha256 of export-dataset.ts and of dataset-format.ts are read inside the image that
       made E2X, on production, beside E2X. They equal the value of rule 1 and
       744a48003a02967e5b81adb85b7e2d3b133b4871fecdb919600a7829a15c6e39. The comparison is part of the trust checks
       on the research server. E2Xr2's manifest.json holds a repair object whose "of" is E2X's datasetHash (rule 1)
       and whose "script" is horizon/v1/repair.py, and a repair2 object whose "of" is E2Xr's datasetHash
       bab0b5761958716518609717920c232f20d1d86cbe4f65258af2bfce6cca901a and whose "script" is horizon/v1/repair2.py.
   T2  Manifest. 40 files, none with 0 rows, every startMs at or after 2020-01-01 00:00, every kline endMs the last
       bar of 2026-06-30 (23:55, 23:00, 00:00), nothing at or after 2026-07-01.
   T3  Each coin's first 5m bar equals the H manifest's. Its 1h and 1d files start within one bar of it.
   T4  Grid per file. Times strictly increasing, no duplicate, every time on the interval's grid, every missing slot
       between the first and the last bar listed. Passes with 0 duplicates and 0 times off the grid. Missing slots are
       listed and explained.
   T5  Row counts. 5m: the H manifest's count for the coin plus 472,896 (1,642 days of 288 bars), less the missing
       slots of T4. 1h: one twelfth of that from the first full hour. 1d: one per day.
   T6  Equality with the Round 4 exports, row by row on t: 5m klines and funding against H for 2020 to 2021, and 5m,
       1h and 1d klines and funding against D on their overlap from 2022-01-01. Per file: rows compared, rows on one
       side only, rows with a differing field, the first and the last differing t. Passes with 0 differences. Any
       difference in a row (coin, file and t) that neither repair log names stops the work and goes to the owner
       with its list. The 200 rows of the first repair (rule 1) and the 20 BTCUSDT 5m rows of repair 2 differ from D
       by construction, and the 3 XRPUSDT 5m rows of repair 2 from H. Each is listed as an expected difference with
       its row in its repair log. A 1h or 1d row of repair 2 that its log marks as unchanged in its bytes is explained
       by that log line and is not a defect. A difference in any other row, or any other listed row that does not
       differ, is not explained by the repairs.
   T6b E2Xr2's 1h and 1d klines against research-p3c (P3C_SHA256) on their overlap. Passes with 0
       differences. The 40 1h and 1d rows of the first repair (rule 1) differ by construction, because research-p3c
       holds the same short bars as E2X there, and are listed as expected differences. The BTCUSDT 1h and 1d rows of
       repair 2 are explained as in T6. Its XRPUSDT 1h and 1d rows of 2020 lie before the overlap, which starts
       2022-01-01, and no check compares them with a reference. A difference in any other row, or any other listed
       row that does not differ, is not explained by the repairs.
   T7  Funding. Settlements per coin, gaps over 8 h 1 min, the intervalHours values, stamps off the hour, duplicated
       t. For 2020 to 2021 the counts equal the H manifest's. Gaps and changes of interval after 2021 are listed.
   T8  Aggregation. Every 1h bar equals its twelve 5m bars and every 1d bar its 288 (open of the first, highest high,
       lowest low, close of the last, summed volume). Passes with 0 disagreements, or with each one explained.
   T9  The recorded defects of research-p3b are absent. SOLUSDT and XRPUSDT have full days on 2022-02-26 to 02-28 and
       on 2022-04-01 to 04-02 at all three intervals, and for all ten coins the 1h bars of 2024-10-28 20:00 and 21:00
       UTC have volume above zero and pass T8.
   T10 Zero-volume 5m bars per coin. On 2022-01-01 to 2026-06-30 the count equals the family C record (36 per coin,
       BTCUSDT 55, voiding 6 days per coin, BTCUSDT 7) less the 14 bars 20:00 to 21:05 of 2024-10-28 that the first
       repair fills and, for BTCUSDT, the 19 bars 15:10 to 16:40 of 2023-11-10 that repair 2 fills: 22 per coin,
       voiding 6 days per coin, BTCUSDT included. The counts of 2020 to 2021 are listed.
   Every difference that T4, T6, T6b or T8 reports as explained is written into the anchor with its explanation, and
   the owner approves that list before DATA_SHA256 is filled (REGISTRATION ANCHOR). For T6 and T6b a difference in
   a row (coin, file and t) that neither repair log names stops the work first, and the check counts as passed
   only once the owner has approved its explanation in that list. Differences in the rows the repair logs name go
   into that list without a stop, and so do the 1h and 1d rows of repair 2 that no check compares with a reference.
   A repair 2 row that its log marks as unchanged, and in which no check finds a difference, is not in that list.
B. RETURN-FREE CHECKS ON THE STUDY, on the frozen text, after DATA_SHA256 is filled, with the commands of horizon/v1.
   The frozen text is this text with rules 1 to 14, CHECKS and the PREDICTION final and DATA_SHA256 and P3C_SHA256
   filled. After it only the four pass probabilities of the PREDICTION, the lists of rule 2 and a strike of trial F
   (rules 5f and 11) may change before the signature.
   1. data-check. The sha256 of manifest.json equals the sha256 of the manifest that the trust checks read and
      recorded in their outputs, and equals the anchor's when the anchor exists (once the anchor exists, the anchor's
      value stands for the trust outputs' value). The sha256 of the
      manifest's 40 file sha256 values, sorted and joined by newlines, equals the manifest's datasetHash and
      DATA_SHA256. Each of the 20 study files has the sha256 that the manifest gives it. The 1h and 1d files are not
      opened: they are bound to DATA_SHA256 by the manifest. Prints hashes and row counts.
   2. count. Builds the state of rules 4 and 5 and the flag of rule 5f, once (owner 2026-12-01: once, on frozen text,
      counts only). It reads the ten coins' 5m bars from 2020-01-01 to 2026-06-30 and computes squared returns, fits,
      forecasts and ranks, and nothing of rules 6 to 12. It prints JUDGE_FIRST and N. Per coin: the first forecast
      day, the number of days without a forecast, and the two counts of rule 4d. Per coin and refit: the figures of
      rule 4d without the two forecasts. For trial M: the days without a reading, K, the number of HIGH days, the HIGH
      run lengths and the NORMAL run lengths as two lists in sorted order (not in time order), the number of episodes
      of rule 12 and the number of position changes. For trial F: whether w exists on JUDGE_FIRST, the days without w,
      K_F, the number of HIGH days, its two sorted lists, its episodes and its position changes. For both together:
      the number of judged days on which both are HIGH, only the model's state, only the flag, and neither. It prints
      no date of any spell (the numbers of HIGH and NORMAL runs show whether the first and the last judged day are
      HIGH when the two numbers differ, and a run of trial M shorter than five days is the run cut by the end of the
      span: no other fact of the timing of spells is printed), no table by year, no price and no variance by state,
      and it writes no file of daily states, readings, ranks or forecasts. A refit is named by its number in time
      order per coin, from 0 at the coin's first refit instant with a fit, not by a date.
      Per trial it also prints which of the conditions (a), (c), (d) and (e) of rule 11 hold, which follow from the
      counts above.
   3. coverage. From JUDGE_FIRST to the day after JUDGE_LAST it reads, for each coin and day, whether the 5m bar at
      MARK(D) exists with a finite positive open and volume above zero (rule 6a), and prints no value of the bar. It
      prints the number of void days of rule 6c, a coin's day being valid when both its marks are valid, and the
      invalid marks per coin.
   4. A reading of the count against the POWER block, with no run of synthetic.py (rule 14 allows none beyond its
      own): for each trial and each of the count's changes of state, HIGH spells and HIGH share, the row of the
      block's medians (correlation 0.85, 0.60, 0.30) nearest to it, with the power and false-pass figures of that
      correlation from power_result.json beside it, and the count of days on which both are HIGH beside the p5, p50
      and p95 of both_high_days in the row of each correlation in which the stream's own coins build the states with
      no drift (rows p3, p17 and p31 of power_result.json). It changes no figure of this text.
   The count may change the four probabilities of the PREDICTION and nothing else. Its consequences are those of rules
   5f and 11.

POWER AND FALSE PASSES (synthetic, horizon/v1/synthetic.py sha256 3a064e74...846589 at commit 3a14c192, the power
table run once with seed 20261205 from 2026-12-03 09:15:52 to 2026-12-04 04:10:14 UTC, exit 0, 1,000 replicates per row,
each trial under its own final verdict rule, the plain rule for both because the drift check of rule 14 (b) was met and
the circular-shift p is not required; output `power_result.json` sha256
297f89247b69905237e7db61ff53d065782319dba82baca437ee69a0892a630e). Base setting: correlation 0.85
between two coins' latent log variance. Share of replicates that pass at p <= 0.10 (with rule 11 (a) and (d) met), trial M then trial F:
False-pass rate, the state has no information about returns:
- state independent of the stream (the level of the null): 0.106 and 0.093 with no drift, 0.101 and 0.101 with a
  constant upward drift worth an annual Sharpe of 0.5.
- state built from the stream's own coins, no drift: 0.131 and 0.133.
- the same with a constant upward drift worth an annual Sharpe of 0.5: 0.173 and 0.143. Of 1.0: 0.172 and 0.185.
- the same with a downward drift worth a Sharpe of -0.5: 0.109 and 0.124. With a drift proportional to volatility:
  0.128 and 0.157. With a drift proportional to variance: 0.123 and 0.123.
- chance that at least one of the two trials passes with no information (state from the stream's own coins): 0.206 to
  0.288 over those six settings, 0.223 with no drift, 0.272 at a Sharpe of 0.5 and 0.288 at a Sharpe of 1.0. Both
  trials pass in 0.041, 0.044 and 0.069 of replicates at those three settings. These are the power table's figures
(seed 20261205), not the figure of rule 14 (d), which follows below.
Power, the stream's own coins build the state and its HIGH days are worse for a long:
- by 0.2% a day: trial M 0.486 on its own days, trial F 0.448 on its own days. By 0.4% a day: trial M 0.857, trial F
  0.775. Each trial passes in 0.23 to 0.37 of replicates in which the effect is planted on the other trial's days.
Other settings of the correlation (not the registered one): at 0.60 the false-pass rates and the power are close
(0.4% a day: M 0.832, F 0.764). At 0.30 the flag's median HIGH share is 0.094, under the 10% floor of rule 11 (d), so
trial F reads CANNOT BE DECIDED in most replicates. Its unconditional rates at 0.30 (0.03 to 0.05 false passes, 0.20 at
0.4% a day on its own days) mostly reflect that floor, and on real data such a trial F is struck by the return-free count
before the signature. Trial M keeps 0.79 at 0.30 at 0.4% a day. The real correlation is not known before the return-free count.
Medians of the synthetic stream, for comparison with the return-free count of the real export (changes of state,
HIGH spells, HIGH share), at a volatility correlation of 0.85, 0.60 and 0.30: trial M 64, 32 and 0.30; 57, 29 and 0.265;
44, 22 and 0.20. Trial F 346, 173 and 0.19; 301, 151 and 0.154; 208, 104 and 0.094.
Measured chance of at least one lucky pass (the figure rule 14 (d) asks for, from the dry run, seed 20261204, 1,000
replicates each): 0.226 at a Sharpe of 0, 0.266 at a Sharpe of 0.5 and 0.325 at a Sharpe of 1.0, so the largest is 0.325
(the power table above, seed 20261205, reads 0.223, 0.272 and 0.288 for the same three settings). The owner saw 0.24 to
0.31 (about 0.32 after a scaling correction) at "Keep 0.10 each". The binomial standard error at 1,000 replicates is
0.015, so 0.325 is one standard error above 0.31 and 0.3 above 0.32, and the pooled rate of the two runs at a Sharpe of 1.0
is 0.307. The text states the measured figures. The real K and HIGH share of the return-free count are printed beside
this block at signature, not fed into it.
Code identity. The dry run of rule 14 and this table ran on these files (`power_result.json`, package_sha256): `__init__.py`
e3b0c442... (empty), data.py 8c195ebc..., judge.py 25bfdc2e..., null.py fa0695a6..., state.py cdc2918d..., stream.py 9299ae33...,
synthetic.py 3a064e74.... In the signed digest synthetic.py is this file byte for byte. Any other of these files that differs in
the signed digest is listed below this paragraph with its old and new sha256 and the rule it corrects. Such a change is accepted
only when the old and the new code, run on the research server image on one machine, give byte-identical replicate records for
every part of rule 14 on 20 replicates per part from a seed that is neither 20261204 nor 20261205, and the delta gate has ruled
on it. If a change alters any replicate record, the owner is told before the signature, the figures of rule 14 and of this block
are stated as those of the earlier code, and rule 14 is not run again. lock.py holds these sha256 values as a constant, and
register-check compares them.

PREDICTION (registered before any run): Registered by the lead before any return was computed: trial M passes with
probability about 0.17 and trial F with about 0.17. At least one passes with probability about 0.28 and both with
about 0.06. The most likely pair is that both fail (about 0.72). A pass of trial M alone and a pass of trial F alone
are about equally likely (about 0.11 each). The most likely result of each trial is a FAIL with p between 0.2 and 0.7.
The model's state will be HIGH on 15% to 35% of judged days in 15 to 51 spells that form 6 to 14 episodes. The flag
will be HIGH on 7% to 22% of judged days in 80 to 200 spells with a median length of 1 or 2 days. The variance of the
stream on HIGH days will be 1.3 to 2.3 times its variance on NORMAL days for the model's state. If a trial fails, the
cause is its p and not its spell count, except that the flag may be struck before the signature for a HIGH share under
10%. A pass would more likely come from an upward drift plus the variance separation than from HIGH days being worse
for a long."""
# ruff: noqa: E501

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from pathlib import Path

from horizon.v1.data import SIGNAL_COINS
from horizon.v1.judge import (
    KILL_P_MAX,
    MAX_HIGH_SHARE,
    MAX_NO_READING_SHARE,
    MAX_VOID_SHARE,
    MIN_HIGH_SHARE,
    MIN_HIGH_SPELLS,
    MIN_JUDGED_DAYS,
)
from horizon.v1.null import CIRCULAR_SHIFT_DRAWS, DRAWS, SEED, SEED_F
from horizon.v1.state import (
    FLAG_THRESHOLD,
    HIGH_ENTER_THRESHOLD,
    HIGH_EXIT_THRESHOLD,
    JUDGE_LAST_DAY,
    MIN_DWELL_DAYS,
    RANK_LOOKBACK_DAYS,
)
from horizon.v1.stream import COST

__all__ = [
    "ALL_FILES",
    "ANCHOR_COUNT_FIELDS",
    "ANCHOR_FIELDS",
    "ANCHOR_PATH",
    "ATTEMPTS_PATH",
    "CIRCULAR_REQUIRED",
    "COST",
    "DATASET_FORMAT_SHA256",
    "DATA_SHA256",
    "DRAWS",
    "DRY_RUN_PACKAGE_SHA256",
    "D_DATASET_SHA256",
    "E2XR_DATASET_HASH",
    "E2X_DATASET_HASH",
    "EXPORTER_SHA256",
    "FLAG_THRESHOLD",
    "FROZEN_TEXT_PATTERNS",
    "HIGH_ENTER_THRESHOLD",
    "HIGH_EXIT_THRESHOLD",
    "H_DATASET_SHA256",
    "H_FUNDING_COUNTS",
    "H_MANIFEST_SHA256",
    "JUDGE_LAST",
    "JUDGE_LAST_DATE",
    "LEDGER_ID",
    "LEDGER_ID_F",
    "MAX_HIGH_SHARE",
    "MAX_NO_READING_SHARE",
    "MAX_VOID_SHARE",
    "MIN_DWELL_DAYS",
    "MIN_HIGH_SHARE",
    "MIN_JUDGED_DAYS",
    "MIN_SPELLS",
    "P3C_PREFIX",
    "P3C_SHA256",
    "PLACEHOLDER_PATTERNS",
    "POWER_RESULT_SHA256",
    "PREDICTION",
    "PREDICTION_VERSIONS",
    "P_LEVEL",
    "RANK_LOOKBACK_DAYS",
    "PREDICTION_DRAFT_5",
    "PREDICTION_DRAFT_6",
    "REGISTERED_TRIALS",
    "REPAIR2_MS",
    "REPAIR2_SCRIPT",
    "REPAIR_1D_MS",
    "REPAIR_1H_MS",
    "REPAIR_5M_MS",
    "REPAIR_SCRIPT",
    "RESULT_PATH",
    "SEED",
    "SEED_F",
    "SHIFTS",
    "SIGNAL_COINS",
    "STUDY_FILES",
    "TRIALS",
    "TRUST_EXPORT_NAME",
    "TRUST_MANIFEST_KEY",
    "AnchorError",
    "anchor_problems",
    "anchor_sha256",
    "count_differences",
    "frozen_file_problems",
    "frozen_text_problems",
    "funding_path",
    "listed_code_changes",
    "load_anchor",
    "lock_digest",
    "named_digest",
    "p3c_problems",
    "package_sha256",
    "perp_path",
    "placeholder_problems",
    "registered_ledger_ids",
    "registered_trials_problems",
]

LEDGER_ID = "horizon-v1"  # trial M, rule 5d (the model's state)
LEDGER_ID_F = "horizon-v1-flag"  # trial F, rule 5f (the simple flag)
TRIALS = 1  # each id is charged one trial

P_LEVEL = KILL_P_MAX  # rule 10: a trial passes at p <= 0.10 (owner 2026-12-03: "0.10 each")
MIN_SPELLS = MIN_HIGH_SPELLS  # rule 11 (a): fewer than 15 HIGH spells cannot be decided
SHIFTS = CIRCULAR_SHIFT_DRAWS  # rule 12: 2,000 circular shifts, drawn after the 10,000 draws
JUDGE_LAST = JUDGE_LAST_DAY  # rule 5c: 2026-06-29 as a UTC day number
JUDGE_LAST_DATE = dt.date(2026, 6, 29)

# Rule 10, last paragraph: "The plain rule applies to both: no circular-shift p is required for either PASS."
# CHOICE: the constant is a plain dict keyed by trial letter, and `run` hands each value to `judge.reported`.
CIRCULAR_REQUIRED = {"M": False, "F": False}

# Rule 11: "If the count fails only for trial F, the owner is told, trial F is struck from this text before the signature,
# the struck text goes to the delta gate, and the lock is registered with trial M alone and one ledger line." Striking
# trial F is a change of this constant to ("M",) before the signature (and a matching strike of the text). Every
# function that depends on the number of trials reads it: the anchor's ledger ids and per-trial counts, the run's count
# comparison, compute_trials, the result and the side-by-side view.
REGISTERED_TRIALS: tuple[str, ...] = ("M", "F")
_LEDGER_ID_OF = {"M": LEDGER_ID, "F": LEDGER_ID_F}


def registered_trials_problems() -> list[str]:
    """Rule 11, "Trial F is not run alone": REGISTERED_TRIALS is ("M", "F") or ("M",) and nothing else.

    register-check calls this, and `run` goes through register-check before anything else.
    """
    if tuple(REGISTERED_TRIALS) in (("M", "F"), ("M",)):
        return []
    return ['REGISTERED_TRIALS must be ("M", "F") or ("M",)']


def registered_ledger_ids() -> dict[str, str]:
    """The ledger id of every registered trial (one line each): {"M": ..., "F": ...}, or {"M": ...} when F is struck.

    A letter that is not a trial has no id here (`registered_trials_problems` refuses it before this matters).
    """
    return {trial: _LEDGER_ID_OF.get(trial, "no ledger id") for trial in REGISTERED_TRIALS}


# Rule 1: the exporter and the data.
EXPORTER_SHA256 = "7876eb368741c6a5417e36c3a70ac003c51079204dc044b5d3f8a2d3b76f91f7"
DATASET_FORMAT_SHA256 = (
    "744a48003a02967e5b81adb85b7e2d3b133b4871fecdb919600a7829a15c6e39"  # dataset-format.ts, CHECKS T1
)
# Draft 17 rule 1: DATA_SHA256 is E2Xr2's datasetHash, filled after trust run 3 on E2Xr2 and the owner's approval of
# every listed difference. None means "not registered" (tests set it to None to run under that condition).
DATA_SHA256: str | None = "4cd21ea2343e956f6b85de2f08d4dcb63ff194e2a5498ebcbebff4136ecda7ad"

# Draft 17 rule 1 and CHECKS A (T1, T6, T6b): E2Xr is E2X repaired by horizon/v1/repair.py. E2X_DATASET_HASH is E2X's
# datasetHash, which the repair object of E2Xr's manifest.json names as "of" (T1). REPAIR_SCRIPT is the repair object's
# "script". The repaired rows (T6, T6b), per coin: the 16 5m bars 2024-10-28 19:55 to 21:10 UTC, the three 1h bars 19:00,
# 20:00 and 21:00, and the 1d bar of 2024-10-28 (open times in milliseconds).
E2X_DATASET_HASH = "281ddad23113b5b196443e2479be8042adf113b696b5ecc221b013223f68975e"
REPAIR_SCRIPT = "horizon/v1/repair.py"
REPAIR_5M_MS: tuple[int, ...] = tuple(1_730_145_300_000 + 300_000 * k for k in range(16))
REPAIR_1H_MS: tuple[int, ...] = (1_730_142_000_000, 1_730_145_600_000, 1_730_149_200_000)
REPAIR_1D_MS: tuple[int, ...] = (1_730_073_600_000,)

# Brief 08 (the owner's ruling of 2026-12-18 17:50:00Z, "Repair both from trades"): E2Xr2 is E2Xr repaired a second time
# by horizon/v1/repair2.py. E2XR_DATASET_HASH is E2Xr's datasetHash, which the repair2 object of E2Xr2's manifest.json
# names as "of" (T1). REPAIR2_SCRIPT is the repair2 object's "script". REPAIR2_MS holds the repaired rows of the second
# repair, per coin and file kind (open times in milliseconds, BTCUSDT and XRPUSDT only): BTCUSDT 2023-11-10 5m 15:05 to
# 16:40 (20 bars), 1h 15:00 and 16:00, 1d 2023-11-10; XRPUSDT 5m 2020-01-16 23:45, 2020-01-17 00:15 and 00:25, 1h
# 2020-01-16 23:00 and 2020-01-17 00:00, 1d 2020-01-16 and 2020-01-17.
E2XR_DATASET_HASH = "bab0b5761958716518609717920c232f20d1d86cbe4f65258af2bfce6cca901a"
REPAIR2_SCRIPT = "horizon/v1/repair2.py"
REPAIR2_MS: dict[str, dict[str, tuple[int, ...]]] = {
    "BTCUSDT": {
        "5m": tuple(1_699_628_700_000 + 300_000 * k for k in range(20)),
        "1h": (1_699_628_400_000, 1_699_632_000_000),
        "1d": (1_699_574_400_000,),
    },
    "XRPUSDT": {
        "5m": (1_579_218_300_000, 1_579_220_100_000, 1_579_220_700_000),
        "1h": (1_579_215_600_000, 1_579_219_200_000),
        "1d": (1_579_132_800_000, 1_579_219_200_000),
    },
}

# CHECKS A: the reference exports and the repaired copy, named by their full datasetHash.
H_DATASET_SHA256 = "346e4747c566214d67c9246f164d7e3a551c091928be74511e0526a3b12e067e"
D_DATASET_SHA256 = "11c87b9c8a97c367b6cd7c0c983f4d2bd9e940f62856a85c6e76537ac18a9a62"
H_MANIFEST_SHA256 = "56f3e7157813faba35442fbb0393bce725e3e1e948d26be76cae26f3e0093fb3"
P3C_PREFIX = "b4c1a0461ca5"
P3C_SHA256: str | None = "b4c1a0461ca518f802ef0001a8d0c535fc1b8544ddcf95c0ee28120e4c302d18"
POWER_RESULT_SHA256 = "297f89247b69905237e7db61ff53d065782319dba82baca437ee69a0892a630e"

# CHOICE: how `run data-check` reads the sha256 of manifest.json that the trust checks recorded (draft 8, CHECKS B.1).
# Every trust output is a JSON object whose "manifest_sha256" member maps the name of each export it read to the
# sha256 of that export's manifest.json, and E2Xr2 is the name of the export under test (brief 08: E2Xr, the first
# repair, is no longer the export under test, so the outputs of trust run 2, keyed "E2Xr", no longer count).
TRUST_MANIFEST_KEY = "manifest_sha256"
TRUST_EXPORT_NAME = "E2Xr2"

# Section 8.1 of the lock draft (T7, not part of the text to sign): the settlement counts of the H manifest, 2020 to 2021.
H_FUNDING_COUNTS = {
    "BTCUSDT": 2193,
    "ETHUSDT": 2193,
    "BNBUSDT": 2072,
    "SOLUSDT": 1423,
    "XRPUSDT": 2177,
    "ADAUSDT": 2137,
    "DOGEUSDT": 1619,
    "AVAXUSDT": 1396,
    "DOTUSDT": 1496,
    "LINKUSDT": 2144,
}


def perp_path(coin: str, interval: str) -> str:
    """Relative path of a kline file of the export (rule 1)."""
    return f"perp/{coin}/{interval}.jsonl.gz"


def funding_path(coin: str) -> str:
    """Relative path of a settlements file of the export (rule 1)."""
    return f"funding/{coin}/settlements.jsonl.gz"


# CHOICE: the 20 study files are listed coin by coin in the text's coin order (5m file, then settlements file), and
# the 40 files coin by coin as 5m, 1h, 1d, settlements.
STUDY_FILES = tuple(path for coin in SIGNAL_COINS for path in (perp_path(coin, "5m"), funding_path(coin)))
ALL_FILES = tuple(
    path
    for coin in SIGNAL_COINS
    for path in (perp_path(coin, "5m"), perp_path(coin, "1h"), perp_path(coin, "1d"), funding_path(coin))
)

# Paths of the records, relative to scripts/research/py (REGISTRATION ANCHOR, rule 8).
ANCHOR_PATH = "records/horizon_v1_registration.json"
RESULT_PATH = "records/horizon_v1_result.json"
ATTEMPTS_PATH = "records/horizon_v1_attempts.jsonl"

# The sha256 of the seven files as the dry run of rule 14 and the power table ran them (CODE IDENTITY, package_sha256 at
# commit 3a14c192, computed from the working tree). register-check compares them with the files.
DRY_RUN_PACKAGE_SHA256 = {
    "__init__.py": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "data.py": "8c195ebc90af79132bcb789c2a24323fbfcff114ff1d27127ee1fc0c3645f182",
    "judge.py": "25bfdc2ef75761075e600a7c84fcbf65bcacae11f82bfb27bf345205d7c84dde",
    "null.py": "fa0695a6aa5aa5128d4c122f67147b7c71f2cc6c24999c142e29d54848b9600e",
    "state.py": "cdc2918d4a09ec3c6f4888a2fb9c1010dff5bcf922ac3fe94af8a84ab7e24d8d",
    "stream.py": "9299ae3329b9be400c1b4a8b315787b69f34215f0ee83474357d11fb432b1b9f",
    "synthetic.py": "3a064e74282e58810ec73fcf39d7dd5936123c2189a4661bc6f3347cee846589",
}

PREDICTION = (
    "Registered by the lead before any return was computed: trial M passes with probability about 0.17 and trial F "
    "with about 0.17. At least one passes with probability about 0.28 and both with about 0.06. The most likely pair "
    "is that both fail (about 0.72). A pass of trial M alone and a pass of trial F alone are about equally likely "
    "(about 0.11 each). The most likely result of each trial is a FAIL with p between 0.2 and 0.7. The model's state "
    "will be HIGH on 15% to 35% of judged days in 15 to 51 spells that form 6 to 14 episodes. The flag will be HIGH "
    "on 7% to 22% of judged days in 80 to 200 spells with a median length of 1 or 2 days. The variance of the stream "
    "on HIGH days will be 1.3 to 2.3 times its variance on NORMAL days for the model's state. If a trial fails, the "
    "cause is its p and not its spell count, except that the flag may be struck before the signature for a HIGH "
    "share under 10%. A pass would more likely come from an upward drift plus the variance separation than from "
    "HIGH days being worse for a long."
)

# The text of draft 5 (written 2026-12-03 04:27 UTC), copied verbatim from the lead's file prediction-draft5.txt (sha256
# of the file 2afc9eee406de0215513f9a225fc8edc0bab0ffdb8cd7a2a3ea6e9b436a86e4e, 1,025 bytes whose last byte is a
# newline that is not part of the text). Only the line breaks of this source differ, the string is the same text.
PREDICTION_DRAFT_5 = (
    "Registered by the lead before any return was computed: trial M passes with probability about 0.17 and trial F "
    "with about 0.17. At least one passes with probability about 0.28 and both with about 0.06. The most likely pair "
    "is that both fail (about 0.72). A pass of trial M alone and a pass of trial F alone are about equally likely "
    "(about 0.11 each). The most likely result of each trial is a FAIL with p between 0.2 and 0.7. The model's state "
    "will be HIGH on 15% to 35% of judged days in 19 to 51 spells that form 6 to 14 episodes. The flag will be HIGH "
    "on 9% to 22% of judged days in 80 to 200 spells with a median length of 1 or 2 days. The variance of the stream "
    "on HIGH days will be 1.3 to 2.3 times its variance on NORMAL days for the model's state. If a trial fails, the "
    "cause is its p and not its spell count, except that the flag may be struck before the signature for a HIGH "
    "share under 10%. A pass would more likely come from an upward drift plus the variance separation than from "
    "HIGH days being worse for a long."
)

# The text of draft 6 (written 2026-12-04 06:35 UTC), copied verbatim from the lead's file prediction-draft6.txt (sha256
# of the file 336cbb842f8704d840529142af181b471d6897ba9fde3976b0de48d7f917544d, same trailing newline rule). It equals
# PREDICTION above to the last character, so a test holds them equal after whitespace is normalised.
PREDICTION_DRAFT_6 = (
    "Registered by the lead before any return was computed: trial M passes with probability about 0.17 and trial F "
    "with about 0.17. At least one passes with probability about 0.28 and both with about 0.06. The most likely pair "
    "is that both fail (about 0.72). A pass of trial M alone and a pass of trial F alone are about equally likely "
    "(about 0.11 each). The most likely result of each trial is a FAIL with p between 0.2 and 0.7. The model's state "
    "will be HIGH on 15% to 35% of judged days in 15 to 51 spells that form 6 to 14 episodes. The flag will be HIGH "
    "on 7% to 22% of judged days in 80 to 200 spells with a median length of 1 or 2 days. The variance of the stream "
    "on HIGH days will be 1.3 to 2.3 times its variance on NORMAL days for the model's state. If a trial fails, the "
    "cause is its p and not its spell count, except that the flag may be struck before the signature for a HIGH "
    "share under 10%. A pass would more likely come from an upward drift plus the variance separation than from "
    "HIGH days being worse for a long."
)

# CHOICE: "keeps each version marked with when it was written" (section 10: "draft 5's, draft 6's, and the four
# probabilities revised after the count if they are revised") is a tuple of (label, written, text), oldest first.
# Draft 10 (written 2026-12-04 20:58 UTC, unchanged in draft 11) is the text above. A revision of the four pass
# probabilities after the count is added as a new entry at the end, never by editing an old one.
PREDICTION_VERSIONS: tuple[tuple[str, str, str], ...] = (
    ("draft 5", "2026-12-03 04:27 UTC", PREDICTION_DRAFT_5),
    ("draft 6", "2026-12-04 06:35 UTC", PREDICTION_DRAFT_6),
    ("draft 10", "2026-12-04 20:58 UTC", PREDICTION),
)

# The placeholders of the text to sign. register-check refuses on every one that is left. The count and the coverage
# check run on the frozen text, where the two lists filled at the signature may still be open.
PLACEHOLDER_PATTERNS = ("<TO BE FILLED", "<LIST EACH OUTPUT", "<SESSIONS AND THE OWNER", "<THE LEAD'S TEXT")
FROZEN_TEXT_PATTERNS = ("<TO BE FILLED", "<THE LEAD'S TEXT")

_UNSET: object = object()
_HEX64 = re.compile(r"[0-9a-f]{64}")

ANCHOR_FIELDS = (
    "lock_digest",
    "data_sha256",
    "judge_first",
    "judge_last",
    "n",
    "trials",
    "ledger_ids",
    "manifest_sha256",
    "repair_log_sha256",
    "repair2_log_sha256",
    "check_output_sha256",
    "explained_differences",
    "signature",
    "amendments",
)
ANCHOR_COUNT_FIELDS = ("k_spells", "high_days", "position_changes", "days_without_reading")


class AnchorError(Exception):
    """The registration anchor is absent or cannot be read."""


def _package_dir() -> Path:
    return Path(__file__).resolve().parent


def package_sha256(directory: str | Path | None = None) -> dict[str, str]:
    """sha256 of the bytes of every *.py file of the package folder, by file name, sorted by name."""
    folder = _package_dir() if directory is None else Path(directory)
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(folder.glob("*.py"), key=lambda p: p.name)
    }


def lock_digest(directory: str | Path | None = None) -> str:
    """sha256 over the bytes of every horizon/v1/*.py file, sorted by name (this file included).

    Built as f1's lock_digest builds its own: for each file in name order the sha256 is fed the file name in bytes, a
    NUL byte, the file's bytes and a NUL byte.
    """
    folder = _package_dir() if directory is None else Path(directory)
    digest = hashlib.sha256()
    for path in sorted(folder.glob("*.py"), key=lambda p: p.name):
        digest.update(path.name.encode() + b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _docstring(doc: str | None) -> str:
    return (globals().get("__doc__") or "") if doc is None else doc


def placeholder_problems(doc: str | None = None) -> list[str]:
    """One line for every placeholder of PLACEHOLDER_PATTERNS that the docstring (or `doc`) still holds."""
    text = _docstring(doc)
    return [
        f"the lock text still holds the placeholder {pattern}" for pattern in PLACEHOLDER_PATTERNS if pattern in text
    ]


def p3c_problems(value: str | None | object = _UNSET) -> list[str]:
    """P3C_SHA256 counts as unfilled when it is None or does not begin with the prefix on record."""
    given = P3C_SHA256 if value is _UNSET else value
    if not isinstance(given, str) or not given.startswith(P3C_PREFIX) or _HEX64.fullmatch(given) is None:
        return [f"P3C_SHA256 is not filled (a 64-hex value beginning {P3C_PREFIX})"]
    return []


def frozen_text_problems(
    doc: str | None = None,
    *,
    data_sha256: str | None | object = _UNSET,
    p3c_sha256: str | None | object = _UNSET,
) -> list[str]:
    """Why count and coverage refuse (CHECKS B): the frozen text is not frozen yet.

    The docstring holds `<TO BE FILLED` or `<THE LEAD'S TEXT`, or DATA_SHA256 or P3C_SHA256 is unfilled. The two
    placeholders filled at the signature (`<LIST EACH OUTPUT`, `<SESSIONS AND THE OWNER`) do not count here.
    """
    text = _docstring(doc)
    data_value = DATA_SHA256 if data_sha256 is _UNSET else data_sha256
    problems = [
        f"the lock text still holds the placeholder {pattern}" for pattern in FROZEN_TEXT_PATTERNS if pattern in text
    ]
    if data_value is None:
        problems.append("DATA_SHA256 is not filled")
    problems.extend(p3c_problems(p3c_sha256))
    return problems


_LISTED_PUNCTUATION = ".,;:()`"
_RULE_WORD = re.compile(r"\brule\s+\d+", re.IGNORECASE)


def _listed_lines(doc: str | None = None) -> list[str]:
    """The lines below the CODE IDENTITY paragraph and above PREDICTION (empty when a marker is missing)."""
    text = _docstring(doc)
    start_marker = "register-check compares them."
    start = text.find(start_marker)
    end = text.find("PREDICTION (registered before any run)")
    if start < 0 or end < 0 or end < start:
        return []
    return text[start + len(start_marker) : end].splitlines()


def listed_code_changes(doc: str | None = None) -> dict[str, list[str]]:
    """The files listed below the CODE IDENTITY paragraph (before PREDICTION), by name, with the hex tokens of the line.

    Reading aid only (the last line of a name wins); `frozen_file_problems` judges every line by `_listed_with`.
    """
    listed: dict[str, list[str]] = {}
    for line in _listed_lines(doc):
        words = line.split()
        if not words:
            continue
        listed[words[0]] = [
            w.strip(_LISTED_PUNCTUATION)
            for w in words[1:]
            if re.fullmatch(r"[0-9a-f]{8,64}\.*", w.strip(_LISTED_PUNCTUATION))
        ]
    return listed


def _listed_with(lines: list[str], name: str, old: str, new: str) -> bool:
    """Whether one line starts with `name`, holds the FULL old and the FULL new sha256 and names a rule by number.

    Draft section "Code identity": "listed below this paragraph with its old and new sha256 and the rule it corrects".
    CHOICE: a prefix of a sha256 does not count, and the rule is the word "rule" followed by a number (for example
    "rule 4a"). A line is "starting with the file name" when its first word is exactly the name.
    """
    for line in lines:
        words = line.split()
        if not words or words[0] != name:
            continue
        tokens = [w.strip(_LISTED_PUNCTUATION) for w in words[1:]]
        if old in tokens and new in tokens and _RULE_WORD.search(line) is not None:
            return True
    return False


def frozen_file_problems(directory: str | Path | None = None, doc: str | None = None) -> list[str]:
    """Frozen files whose sha256 differs from DRY_RUN_PACKAGE_SHA256 and are not listed in the CODE IDENTITY paragraph.

    synthetic.py is "this file byte for byte" in the signed digest, so a difference there is never accepted. Any other
    file is accepted only on a line that starts with its name and holds the full old and the full new sha256 and a rule
    number (see `_listed_with`).
    """
    actual = package_sha256(directory)
    lines = _listed_lines(doc)
    problems: list[str] = []
    for name, expected in DRY_RUN_PACKAGE_SHA256.items():
        found = actual.get(name)
        if found is None:
            problems.append(f"frozen file {name} is missing")
        elif found != expected:
            if name == "synthetic.py" or not _listed_with(lines, name, expected, found):
                problems.append(
                    f"frozen file {name} differs from the dry run ({found[:8]} against {expected[:8]}) and is not "
                    "listed with its full old and new sha256 and the rule it corrects"
                )
    return problems


def load_anchor(path: str | Path) -> dict[str, object]:
    """Read the registration anchor (REGISTRATION ANCHOR, rule 8)."""
    anchor_file = Path(path)
    if not anchor_file.is_file():
        raise AnchorError(f"the registration anchor is absent: {anchor_file}")
    try:
        obj = json.loads(anchor_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AnchorError(f"the registration anchor cannot be read: {type(exc).__name__}") from exc
    if not isinstance(obj, dict):
        raise AnchorError("the registration anchor is not a JSON object")
    return obj


def anchor_sha256(path: str | Path) -> str:
    """sha256 of the anchor file's bytes (recorded in the result)."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _is_hex64(value: object) -> bool:
    return isinstance(value, str) and _HEX64.fullmatch(value) is not None


def _is_text(value: object) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _signature_problem(signature: object, what: str) -> str | None:
    if not isinstance(signature, dict) or not _is_text(signature.get("date")) or not _is_hex64(signature.get("digest")):
        return f"{what}: the owner's signature is missing (it needs a date and the 64-hex digest signed)"
    return None


def named_digest(anchor: dict[str, object]) -> tuple[str | None, list[str]]:
    """The digest the owner's signature names, and the problems found in the signatures.

    Without an amendment it is the digest of the first signature. With signed amendments it is the digest of the
    newest signed one (list order). CHOICE: an amendment is signed when its `signature` holds a date and a digest and
    that digest equals the amendment's own `digest`. An unsigned amendment is a problem and is never accepted.
    """
    problems: list[str] = []
    named: str | None = None
    signature = anchor.get("signature")
    problem = _signature_problem(signature, "anchor")
    if problem is None and isinstance(signature, dict):
        named = str(signature["digest"])
    else:
        problems.append(problem or "anchor: the owner's signature is missing")
    amendments = anchor.get("amendments")
    if not isinstance(amendments, list):
        problems.append("anchor amendments is not a list")
        return (named, problems)
    for index, entry in enumerate(amendments, start=1):
        what = f"amendment {index}"
        if not isinstance(entry, dict) or not _is_hex64(entry.get("digest")) or not _is_text(entry.get("date")):
            problems.append(f"{what}: a digest and a date are required")
            continue
        if not _is_text(entry.get("reason")):
            problems.append(f"{what}: a reason is required")
            continue
        sig_problem = _signature_problem(entry.get("signature"), what)
        if sig_problem is not None:
            problems.append(sig_problem)
            continue
        if entry["signature"]["digest"] != entry["digest"]:
            problems.append(f"{what}: the signature names another digest than the amendment")
            continue
        named = str(entry["digest"])
    return (named, problems)


def count_differences(anchor: dict[str, object], counts: dict[str, object]) -> list[str]:
    """Names of the fields in which `counts` (as the count printed them) differ from the anchor (names only).

    Only the registered trials are compared (REGISTERED_TRIALS). `counts` may hold "F_span", the first judged day, the
    last judged day and N of the flag's own series, which are compared with the anchor's judge_first, judge_last and
    n as "F.judge_first", "F.judge_last" and "F.n".
    """
    names: list[str] = []
    for key in ("judge_first", "judge_last", "n"):
        if anchor.get(key) != counts.get(key):
            names.append(key)
    span_f = counts.get("F_span")
    if "F" in REGISTERED_TRIALS and isinstance(span_f, dict):
        names.extend(f"F.{key}" for key in ("judge_first", "judge_last", "n") if anchor.get(key) != span_f.get(key))
    anchor_trials = anchor.get("trials")
    for trial in REGISTERED_TRIALS:
        found = counts.get(trial)
        recorded = anchor_trials.get(trial) if isinstance(anchor_trials, dict) else None
        if not isinstance(found, dict):
            names.append(f"{trial} (no state could be built)")
            continue
        if not isinstance(recorded, dict):
            names.append(f"{trial} (not in the anchor)")
            continue
        names.extend(f"{trial}.{field}" for field in ANCHOR_COUNT_FIELDS if recorded.get(field) != found.get(field))
    return names


def anchor_problems(
    anchor: dict[str, object],
    *,
    digest: str,
    data_sha256: str | None,
    manifest_sha256: str | None,
    counts: dict[str, object] | None,
) -> list[str]:
    """One line per disagreement between the anchor and what is found; an empty list means everything agrees.

    `digest` is the lock digest found. `manifest_sha256` and `counts` are None when they cannot be known yet
    (register-check without data), and are then not compared. A digest equal to the newest signed amendment is
    accepted, any other is a problem (REGISTRATION ANCHOR).
    """
    problems: list[str] = [f"anchor field {field} is missing" for field in ANCHOR_FIELDS if field not in anchor]
    # Rule 5c: "its last day equals 2026-06-29". A hand-typed anchor with another day is caught here, before any run.
    if "judge_last" in anchor and anchor["judge_last"] != JUDGE_LAST_DATE.isoformat():
        problems.append(f"the anchor's judge_last is not {JUDGE_LAST_DATE.isoformat()}")
    named, signature_problems = named_digest(anchor)
    problems.extend(signature_problems)
    if named is not None and digest != named:
        problems.append(f"the lock digest {digest[:12]} differs from the digest the owner signed, {named[:12]}")
    signature = anchor.get("signature")
    if _signature_problem(signature, "anchor") is None and isinstance(signature, dict):
        if anchor.get("lock_digest") != signature.get("digest"):
            problems.append("the anchor's lock_digest differs from the digest named by the owner's signature")
    if data_sha256 is None:
        problems.append("DATA_SHA256 is not filled")
    elif anchor.get("data_sha256") != data_sha256:
        problems.append("the anchor's data_sha256 differs from DATA_SHA256")
    if manifest_sha256 is not None and anchor.get("manifest_sha256") != manifest_sha256:
        problems.append("the anchor's manifest_sha256 differs from the sha256 of manifest.json")
    # Draft 17, REGISTRATION ANCHOR: the sha256 of each of the two repair logs is a record, not recreated by run, so it
    # is never compared.
    if "repair_log_sha256" in anchor and not _is_hex64(anchor["repair_log_sha256"]):
        problems.append("the anchor's repair_log_sha256 is not a sha256")
    # Brief 08: the same for the repair 2 log, a record that is compared with nothing.
    if "repair2_log_sha256" in anchor and not _is_hex64(anchor["repair2_log_sha256"]):
        problems.append("the anchor's repair2_log_sha256 is not a sha256")
    ids = registered_ledger_ids()
    if anchor.get("ledger_ids") != ids:
        problems.append("the anchor's ledger_ids are not " + " and ".join(ids.values()))
    if "check_output_sha256" in anchor and not isinstance(anchor["check_output_sha256"], dict):
        problems.append("the anchor's check_output_sha256 is not an object")
    if "explained_differences" in anchor and not isinstance(anchor["explained_differences"], list):
        problems.append("the anchor's explained_differences is not a list")
    if counts is not None:
        names = count_differences(anchor, counts)
        if names:
            problems.append("the counts differ from the anchor in: " + ", ".join(names))
    return problems
