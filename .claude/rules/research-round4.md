---
paths:
  - "scripts/research/py/r4/**"
  - "scripts/research/py/records/**"
---

# Research record: Round 4 (CLAUDE.md section 8)

Moved line for line from the project `CLAUDE.md` on 2026-12-12 (section 8). It records closed or settled work. The current state of the project is the board, section 0 of `CLAUDE.md`.

### 8. Round 4 (2026-10-25 to 2026-11-06, CLOSED with nothing promoted; plan `~/.claude/plans/squishy-zooming-wilkes.md`)
- **Scope:** new 1h and 4h models that use 5m and 15m bars inside the decision bar and closed 4h and 1d bars as context. Families: direct multi-timeframe (ridge or logistic and LightGBM), meta-labelling, volatility and regime, vol-scaled cross-section, and exits (fixed time, fixed range, trailing, model-driven close, meta-exit). Phase 1 rechecks lab-v1 to lab-v4, rv-v1, v8 and Rounds 1 to 3. Phase 4 re-runs the closed rules as labelled re-reads and negative controls.
- **Lead:** Claude's main session (owner change 2026-10-25, "just do it here directly, you direct agy as much as possible"). agy-run workers implement from briefs in `.superpowers/sdd/round4/briefs/` and `fixes/`, Claude verifies, reviews, commits and runs every VPS step. agy gets no ssh or VPS access. When the agy-run kill switch trips (it did on 2026-10-25 after two contradicted reviews), tasks move to Sonnet subagents until it clears. Progress is in `.superpowers/sdd/round4/progress.md`.
- **Lock M v3.1** is signed (`scripts/research/py/r4/method.py`, signature commit `bbc4330b`). Never edit it.
- **Amendment 1** (Binance netting and per-coin slippage, the exit engine and its null, the tripwire on exit models, within-cell DSR variance, the Phase 4 calibration definitions) is appended to M and signed by the owner on 2026-10-29 for the text at `3c68c376`. Its program total of 2,262 predates the scalp study's 12 trials, so the real total after Phase 4 is 2,274.
- **Engineering fixes from the Phase 1 audit, all merged and deployed 2026-10-25:**
  - E1 #145: lab-v1 and lab-v2 prefix grading after a failed fetch (lab-v1 AMENDMENT 3).
  - E2 #146: strict kline histories for lab-v2.
  - E3 #147: v8 context pinned to the candle close.
  - E4 #149: signal coins synced first.
  - E5 #151: lab-v3 coverage needs each 00:00, 08:00 and 16:00 UTC settlement (lab-v3 AMENDMENT 2). #150 was closed when its stacked base was deleted.
  - E6 #148: lab-v4 daily mark-to-market (AMENDMENT 2).
  - The E6 start record (AMENDMENT 3, `LAB_V4_DAILY_START_MS` 2026-10-26 00:00 UTC) is PR #152, which must deploy before 2026-10-27 00:05 UTC.
- **Data:** development D is perp 2022-01-01 to 2026-06-30 (already read). The one-shot holdout H is perp 5m to 4h from 2020-01 (or each coin's listing) to 2021-12-31. H was never stored before 2026-10-25, and is now ingested (klines 100%, premium index 99.99% or better). Nothing computes on H until a finalist lock is committed and the owner signs it. (This is Round 4's rule. On 2026-12-01 the owner opened H to the research sandbox, see section 11.)
- **Stack:** Python research image `scripts/research/py/` (`crypto-ops:round4-py` on the VPS), run with `--network none`, a memory cap and `--user`. Hashed locks, packages at least 14 days old with no OSV advisory (`lock.py`). Live inference stays TypeScript, with bar-for-bar parity.
- **Owner signs:** the method lock M, each finalist lock (before its H read), and lab-v5 registration. Everything else proceeds on Opus gate reviews.
- **Result (closed 2026-11-06, records in `scripts/research/py/records/`):**
  - Lock M carries Amendments 1 to 11, all owner-signed. A10 withdrew family B's small-trade imbalance frame after its noise mini-control failed the activity gate. A11 set the forecast finalist's H rules.
  - Directional families 0 of 69: A 0 of 45 (`family_a_result_b011ea1e.json`), D 0 of 9 (`family_d_result_56276796.json`), B 0 of 15 (`family_b_result_fefeaf38.json`). Family E never opened, because its gate required a family A configuration that passed item 1 and none did. E2 to E6 and X1 ran only on noise entries and synthetic panels, never on real entries. Gross edges of about 0 to 2 bps a day lost to costs of 5 to 30 bps a day.
  - Audit C1 note D (2026-12-13): Round 3 was opened on 2026-10-22 (local) over the program stop rule that the lab-v3 lock cites (line 6). No file holds that rule's text, and the only record of the decision is a session's memory note. Families D and B of Round 4 ran by the owner's choice after family A read 0 of 45 (Amendments 6 and 8). Whether the owner's opening (2026-10-21 UTC) came before or after the earlier C1 and C2 run of 2026-10-21 by session `focus-chart-round-3` (`lab-v4-preview.ts` lines 48 to 51) is not established.
  - Family C (log-HAR volatility forecasts) gave one finalist, C_LHAR-X_1h (`family_c_result_c8f5849f.json`). Its finalist lock was signed on 2026-11-06 (`c_lhar_x_1h_finalist_lock.json`, read id `02a386b0`). The one H read FAILED: 4 of 10 coins passed every criterion, against 8 required (`c_holdout_result_02a386b0.json`). 80% coverage missed on AVAX, DOT, SOL and XRP. ETH and LINK did not beat the EWMA on log-MSE. SOL's forecast collapsed on 2021-01-06, when its premium reached 12.7 times the training maximum (the record calls the link to the collapse plausible, not shown). The stay-out flag and 95% coverage held. The owner's registered call "Pass" was wrong.
  - H is now spent for these 10 coins' 5m klines and premium index. A future forecast idea can only be validated forward (Round 4's rule for these inputs. Since 2026-12-02 a sandbox candidate is tested once on the sealed span instead and a pass is worded "passed a sealed backtest", never "confirmed", clause C7, section 11). The ledger stays at 2,422 (the H read adds no trial).
