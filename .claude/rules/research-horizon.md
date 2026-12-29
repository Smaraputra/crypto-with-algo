---
paths:
  - "scripts/research/py/horizon/**"
  - "scripts/research/venue-spread-lock.txt"
  - "scripts/research/venue-recorder.ts"
  - "scripts/research/ledger.ts"
---

# Research record: horizon research, venue spread and the Status paragraph

Moved line for line from the project `CLAUDE.md` on 2026-12-12 (two Status notes and the Status paragraph). It records closed or settled work. The current state of the project is the board, section 0 of `CLAUDE.md`.

### Status notes (from the Status block)

- Beside it, the horizon research also registered `horizon-l1` (Lighter liquidation reversal, taker orders 5 minutes after a burst, 6 trials, 2026-11-14, code `scripts/research/py/horizon/l1/`, record `scripts/research/py/records/horizon_l1_result.json`). One trial passes its registered clauses, S-120 (mean +19.6 bps over 398 day clusters, bound +2.6 bps against +1.3), the matched-control claim line fails, it leans on October 2025, and its confirmation read `horizon-l1c` (S-120 alone on 2026-07-01 to 2026-10-31, record `scripts/research/py/records/horizon_l1c_result.json`) FAILED on 2026-11-14 (72 clusters, mean +9.8 bps, bound -12.9 bps), so the liquidation reversal is closed for tier 2. The horizon research, in more detail (concept report `.superpowers/research/reports/Horizon concept 2026-11.md`, plans `~/.claude-2/plans/horizon-implementation-map.md` and `horizon-tier2-plan.md`) registered its first lock `horizon-e1` on 2026-11-14 (BTC-hedged shorts on Binance perps after monitoring-tag and spot delisting notices, 4 trials, code `scripts/research/py/horizon/e1/`, record `scripts/research/py/records/horizon_e1_result.json`). Result, in the wording of the verdict audit (case B7, 2026-12-13, which replaces the earlier sentence "The event short is closed for tier 2", the trials being T-4h, T-24h, D-4h and D-24h in that order): NO TRIAL PASSES (26 clusters each, stated pass chance about 0.3 for any trial). Class T net +0.7%, +1.8% (95% intervals hold 0% and +2%). Class D +3.8%, +3.1%, failing only the bound (stated chance 0.07 each, 73 of 76 tokens tagged before). Stopped for tier 2 by the lock's rule, not a finding of no effect. Post-freeze events unread. Python for this track runs only in the research image on the VPS (the Mac has no numpy), through `.superpowers/research/tools/horizon_pytest.sh`.
- Outside the signal engine, a locked one-shot read of a Binance against Hyperliquid funding spread rule (lock v3, `scripts/research/venue-spread-lock.txt`, read 2024-07-01 to 2026-07-01) FAILED on 2026-11-11: -5.2% a year on capital, interval [-19.2%, +10.2%], all four cost profiles negative, ledger 2,423. No power was stated: by the read's own interval a pass needed about 14% a year, above the registered prediction (under 7.75%). This rule is closed for Binance/Hyperliquid and 2024-07 to 2026-06 is spent for that pair. (Wording of the verdict audit, case B7, 2026-12-13, which replaces the earlier sentence "The idea is closed".) A keyless hourly recorder across five venues (`scripts/research/venue-recorder.ts`) runs on the VPS for forward study.

### The Status paragraph as it stood until 2026-12-12 (its ledger is now a table in `CLAUDE.md`)

Status: no rule has passed validation (ledger 25,760 trials in `scripts/research/ledger.ts`: 21,223 are the December entry `sandbox-2026-12` of 2026-12-25 (6,695 charged configurations of the sandbox, counted by `python -m sandbox.runlog charge`, and 14,528 scores that two other sessions computed on stored sandbox results, an upper count), and 4,537 came before it, of these 4,537, 0 are the zero-fee measurement `horizon-zf1` of 2026-12-21 (`scripts/research/py/horizon/zf1/lock.py`, signed by the owner, a measurement with no trial: leg M FAIL, leg T PASS), 2 are the volatility state test `horizon-v1` and `horizon-v1-flag` of 2026-12-19 (`scripts/research/py/horizon/v1/lock.py`, signed by the owner, trials M and F, run once: both FAIL, M p 0.7557, F p 0.8708), 18 are the fast-state v1 test of 2026-11-24 (`scripts/research/fast-state-v1.ts`, signed by the owner, a fast 1h reading used as an entry veto, an early exit or a rebound entry on the paper rules T80D, PC90D and STFD, run once at `e725bc86`: NO TRIAL PASSES), 3 are the prospective tape forecast `horizon-f1` (lock `scripts/research/py/horizon/f1/lock.py`, the owner's FIRST signature 2026-11-21 on spec digest `e39bc32f51b4...9be8`, anchor `scripts/research/py/records/horizon_f1_registration.json`, PR #206 merged as `defb5011`, read span 2026-11-22 to 2026-12-26, no real tape row read or run yet, never edit that lock file; the study code is complete (PR #211, draft, head `29f8bf28`, digest `6bc714d8...75ca`), its synthetic dry run `dry1r` has run on the VPS since 2026-11-28 17:11:56 UTC (the first one, `dry1`, was killed by the VPS auto-reboot of 2026-11-26 03:00 UTC), and the owner's second signature is still to come), 2 are the pilot P1 lock of 2026-11-15 (`scripts/research/pilot-p1.ts`, one 4h trend rule P1-A and its control, signed by the owner, run once: P1-A FAILED its decision rule, so the paper engine starts with the control book only and no rule is a candidate), 14 are the v9 historical run of 2026-11-15 (no rule promoted, no forward slot), 2,064 are the Lighter stage 2 grid, 1 is the horizon-l1c confirmation, 6 are the horizon-l1 liquidation reversal, 4 are the horizon-e1 event shorts and 2,423 came before them). Every round is now a forward lab (lab-v1 to lab-v4). By the stop rule Round 2 (lab-v3) was the last exploratory round. On 2026-10-22 the owner overrode the stop rule and opened Round 3. Its decision table, committed before the run, registered nothing because C1, C2 and C7 all lost on history. The owner then registered C1 and C2 anyway as lab-v4 (S1-1h, S2-1h, section 7), as a recorded override with the prediction that both lose. Round 4 (section 8) closed on 2026-11-06 with nothing promoted: its directional families went 0 of 69 and its one forecast finalist failed the holdout H.

`horizon-f1` was read once on 2026-12-29: FAIL on all three trials (F-5, F-10, F-30), the fast route on Lighter is closed for tier 2. Verdict only: the figures in `scripts/research/py/records/horizon_f1_result.json` are returns from after 2025-01-01 (rule C11).

### Order-by-order (L3) data on Binance USDT-M (recorded 2026-12-13)

Recorded by the research lead on the owner's answer of 2026-12-13 ("Record it, lead writes (Recommended)"). The wording is that of the verdict audit's judge on case D2 (section 8 (i) of the judge's text, sha256 `bdabbf267aef97ed74c5a1814bb3c4f1047ef3381229c007f0bd9b617e2d7c0c`). It corrects a chat answer of 2026-12-10. It is a record only: it opens no study and changes no rule. The lead did not re-derive the judge's listing.

L3 (order by order): Binance USDT-M futures publishes no order-by-order feed, live or in its archive (its stream list, read 2026-12-13 through a documentation index, and the project's archive notes). What it does publish:

- every aggregate trade from 2019-09
- best bid and ask files only for 2023-05-16 to 2024-03-30
- depth bands every 30 seconds from 2023-01-01
- live depth by price level (5, 10 or 20 levels, and a diff stream)

What the project holds:

- 30-second depth folded to 5-minute slots, in the September 2026 dataset
- aggregate trades folded to 5-minute buckets (qh-flow)
- since 2026-11-11, the tape's top of book and four round-trip costs at 1 second and 100 ms (the book levels are not kept)
- Lighter trades with account ids

Measured: depth and trade-flow forecasts at 5 minutes and longer (none tradable at Binance VIP 0 costs), and costs at holds of 15 minutes and longer.

Not measured: any forecast or cost on Binance under 5 minutes, and depth imbalance ranked across the coins as a traded book. That reading survived its screen at 1h and 4h in September 2026, was left out of the container built two days later with no recorded reason, and was never run.

The one test at the scale of seconds is `horizon-f1`, on Lighter, read after 2026-12-26.
