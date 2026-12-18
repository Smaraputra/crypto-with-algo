---
paths:
  - "src/lib/signals/lab/**"
  - "scripts/research/lab-forward-v*.ts"
  - "scripts/research/lab-v*"
  - "scripts/research/next-version-v1.ts"
---

# Research record: forward labs lab-v1 to lab-v4 (CLAUDE.md sections 4 to 7)

Moved line for line from the project `CLAUDE.md` on 2026-12-12 (sections 4 to 7 and the lab-v1 Status note). It records closed or settled work. The current state of the project is the board, section 0 of `CLAUDE.md`.

### 4. Forward Signal Lab (lab-v1, live since 2026-10-18)
- Lock: `scripts/research/lab-forward-v1.ts` (AMENDMENT 1 records the start). Never change a frozen rule. New ideas go to a separate lab-v2 lock with its own error budget.
- Hypotheses: L1 rv-v1 at 8h; L2 0.5 v8 plus 0.5 rv rank at 5m, 15m, 1h, 4h and 1d; L3 variance fade at 8h; L4 positioning fade at 8h (REST 4h ratio points pinned to T - 4h).
- Judged by a betting e-process with a turnover hurdle, e-Bonferroni threshold 800, 30-bar warm-up, 24-month limit.
- Jobs: signals every minute (fast) and at minutes 3 and 8 past each 8h close, grading hourly at minute 20. Collections `labsignals`, `labscores` (write-once). Read route `GET /api/signals/lab`, board on /research (formerly /signals).
- Started 2026-10-18: cron recreated 09:33:59 UTC, first row L2-15m for the 09:30 bar written 09:35:00 UTC, first grade 10:20 UTC.

### 5. Forward Signal Lab (lab-v2, live from 2026-10-19 00:00 UTC)
- Lock: `scripts/research/lab-forward-v2.ts` (`a8b3eb7`), the Round 1 screen survivors frozen as tested: N2-1w (weekly ridge, 260 weeks, k 1, weak) and N3-1d (value-area drift, k 1). Round 1 lock and RESULT: `scripts/research/next-version-v1.ts`.
- Statistic: net book return after costs and perp funding (not lab-v1's IC). X = min(R / c, 1), with c 0.13 and 0.8. Null tested: H0' with losses beyond 2c counted at 2c. Threshold 400 per slot (four slots at alpha 0.01). Funding is never assumed.
- Honest power: annual Sharpe 0.17 and 0.23 over B and C. Neither is likely to cross within 24 months.
- Jobs: `lab-v2-signals:1w` (Monday 00:03, retry 00:08) and `lab-v2-signals:1d` (00:03, retry 00:08), graded in the hourly lab run. Route `GET /api/signals/lab-v2`, a section on /research (formerly /signals).
- lab-v1 AMENDMENT 2 (2026-10-18): L4 inputs come from a stored point history (`labratiopoints`), because Binance REST keeps only 180 points of the 4h ratio. The rule is unchanged.

### 6. Forward Signal Lab (lab-v3, PR #108 merged and deployed 2026-10-21, first bar 2026-10-22 00:00 UTC, AMENDMENT 1 start record merged in PR #111 on 2026-10-22)
- Audit C1 note D (2026-12-13): Round 3 was opened on 2026-10-22 (local) over the program stop rule that the lab-v3 lock cites (line 6). No file holds that rule's text, and the only record of the decision is a session's memory note. Families D and B of Round 4 ran by the owner's choice after family A read 0 of 45 (Amendments 6 and 8). Whether the owner's opening (2026-10-21 UTC) came before or after the earlier C1 and C2 run of 2026-10-21 by session `focus-chart-round-3` (`lab-v4-preview.ts` lines 48 to 51) is not established.
- One hypothesis, F1-1d: weekly staggered funding-level carry on 30 USDT-M perps frozen 2026-10-20 (`scripts/research/top30-perps-2026-10-20.json`). fund7 = minus the sum of settlements in (T - 7d, T], at least 18 and including the one at T, REST times rounded to the hour. Centred-rank, dollar-neutral, gross-1 target, cash below 10 coins. The active book is 1/7 of the last seven stored targets.
- Grading is lab-v2's net book return with the Round 2 preview's costs: 5 bps taker plus 2, 5 or 10 bps slippage by manifest rank. An unpriced coin adds nothing, and a delisted coin takes a 2% haircut. x = min(R / 0.036, 1), threshold 200 (alpha 0.005, the whole Round 2 budget), lossUnbounded. The forward labs carry 0.025 in all.
- c = 0.036 is the owner's choice (2026-10-21) over agy's 0.1, which left about 0% power. Honest power: about 2 to 3% at the measured Sharpe 0.82, about 25% at Sharpe 2.
- Parity on real data (VPS 2026-10-21): books 1,947/1,947, costs 1,946/1,946, REST funding 3,214/3,214. The preview (`scripts/research/nv2-preview.ts`, `55ded39`) and `scripts/research/lab-v3-parity.ts` and `lab-v3-power.ts` are on the branch.
- Jobs: `lab-v3-signals:1d` at 00:04 UTC (retry 00:09). It reads exchangeInfo, skips non-TRADING coins as 'delisted', and grades in its own pass of the hourly lab run (sequential klines 250 ms apart). Route `GET /api/signals/lab-v3`, a section on /research (formerly /signals).
- Session 35 was done by a direct agy conversation (`b447794d`). Its handover and lock held false claims, corrected in session 36. That conversation also exposed the prod Mongo root and app passwords (not rotated, owner decision, see memory `production-ops`).

### 7. Forward Signal Lab (lab-v4, Round 3, owner override, PR #112, lock `scripts/research/lab-forward-v4.ts`)
- **Override:** S1-1h (Round 3 C1: a 1h swing CHoCH, pivot length 20, close-break, with same-sign break-bar taker delta) and S2-1h (Round 3 C2: a taker-delta divergence between the last two swing pivots, at most 72 bars apart, faded). Round 3's pre-committed decision table (`scripts/research/lab-v4-preview.ts`, `05d427f`) registered nothing. The owner overrode it after seeing the result.
- **History:** net per trade S1 -0.126% (t -2.53), S2 -0.093% (t -1.55). The lock predicts both lose.
- **Trading rules:** the 10 signal coins on perp 1h. Live rules run over the last 720 closed bars (`src/lib/signals/lab/v4/rules.ts`). Entry at T + 10m, held 8h, one trade per coin per rule (stored entries block the coin for 8h).
- **Statistic:** R_t is the sum of side x (r - F) - 0.0014 per entering coin. x = min(R / c, 1), c 0.15 and 0.14, threshold 800 per slot (alpha 0.0025 over two slots). The forward labs now carry 0.0275 in all. Ledger 2,204 (no trials added).
- **Parity:** signals 386,890/386,890 bars equal the preview. Trades 2,430/2,459 and 1,576/1,594, the rest being the warm-up. REST equals the archive.
- **Jobs and route:** `lab-v4-signals:1h` at minute 3 (retry 8). Graded in its own pass (`job-grade-v4.ts`, per rule) after lab-v1 to v3 in the lab-grade route; `job-grade.ts` is untouched. Route `GET /api/signals/lab-v4`, a section on /research (formerly /signals), S1 and S2 rows and chart marks on the coin page /market/<SYMBOL> (formerly /focus).
- **AMENDMENT 2 (PR #148, 2026-10-25):** the per-trade grading of overlapping 8h holds broke Ville's bound for S1 (overlap simulation 0.196% against 0.125%). The JUDGED statistic is now a daily mark-to-market e-process.
  - Hypotheses `S1-1h-daily` and `S2-1h-daily`, with c 0.19 and 0.18, threshold 800 and losses unbounded.
  - Funding is charged inside both the day and the trade. A day waits for prices, and up to 72h for needed settlements, after which any gap is recorded.
  - It starts 2026-10-26 under AMENDMENT 3 (PR #152). The per-trade e-process continues as a descriptive record only.

### Status note on lab-v1 (from the Status block)

- The forward signal lab lab-v1 (section 4) keeps judging 8 frozen hypotheses on live bars only, with lab-v2 to lab-v4 beside it. Since 2026-12-02 they are running records, not the active work (see the board).
