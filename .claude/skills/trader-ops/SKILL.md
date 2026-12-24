---
name: trader-ops
description: "Runbook for the paper futures trader and its followers in this repo: the paper engine (src/lib/trader, engine versions, books such as control, p1a, t80d, pc90d, mt90d, stfd, t80x, pc90p, t80ep), the demo follower (trader-demo), the Telegram signal notifier (trader-signals), and the leveraged live follower (trader-live, src/lib/trader/live). Use before any change, deploy, restart, rollback, flatten, halt, unhalt, mute or check of these services, before reading /api/trader or trader.ts output, when running trader-check.sh, trader-pairs.sh, trader-seed.sh or manual-deploy.sh on the VPS, and before editing notifier texts, the legend, ENGINE_VERSION, LIVE_BOOKS or the golden fixture."
---

# Trader operations

The paper trader places no order on any venue and validates nothing. Every rule it trades is unvalidated, most by the owner's override. Read the topic file that matches the task before acting.

Owner rulings of 2026-12-14 (verdict audit, case B9). The 16 paper books and the demo follower of `control` run as a check of the engine and the order path, and produce no evidence for or against any rule (taken under the owner's standing word of 16:15 UTC, "pick all the recommended options", the owner may rule otherwise). The leveraged follower `trader-live` stays halted, and any unhalt, on the demo venue or with a live key, waits for a rule that passes a registered test, not only for the fix of its stop-status check ("Wait for a registered pass (Recommended)").

## Hard rules (also kept in CLAUDE.md section 10)

- Never read a return of P1-A. Never edit `scripts/research/pilot-p1.ts` or `call-sim.ts`.
- Never deploy or restart the trader within 20 minutes after a 4h close. A deploy needs 0 resting orders, then check `df`, the tape's `diskFloor` and the `send-timing` log line.
- A rollback below a version that added a book: read `rollback.md` and that version's entry in `engine-versions.md` first. `flatten` has no book argument.
- A change of a rule, a cap, a size or the fill model is a new `ENGINE_VERSION` with a line in `ENGINE_CHANGES`. Re-record the golden fixture only for an intended change of the control, P1-A or manual books.
- Never ask for, print or copy venue keys or Telegram credentials. The live key and the live switch are the owner's own steps.
- The trader rule set is frozen (owner decision 2026-11-28, taken from "do all the recommended steps"): no new book and no new engine version until a registered test passes.
- The web control center is read-only: no pause, kill, flatten or mute from a page.
- Merges need the owner's go. Pushing and draft PRs do not.

## Current state (2026-11-28)

| Service (container) | State |
| :--- | :--- |
| `trader` (`crypto-trader`) | Engine version 9 since 2026-11-22 13:28 UTC, paper, 1x. Books: control, p1a, t80, t80d, pc90, pc90d, mt90, mt90d, stf, stfd, t80t, t80e, t80x, pc90p, t80ep, manual |
| `trader-demo` (`crypto-trader-demo`) | Sending since 2026-11-16: repeats the paper book `control` as market orders on the Binance demo venue |
| `trader-signals` (`crypto-trader-signals`) | Live on the owner's private Telegram channel since 2026-11-18; since 2026-11-24 only CONTROL and the four follower books post (`POSTING_BOOKS`), legend `legend:v12` in the code since 2026-12-24 (`legend:v11` on the channel until the service is deployed with it) |
| `trader-live` (`crypto-trader-live`) | HALTED since 2026-11-27 17:46 UTC (`position_mismatch`, a false alarm from a venue status lag, diagnosis and the precondition of an unhalt in `live-follower.md`), stays halted by the owner's decision. Sent on the DEMO venue (the second demo account) from 2026-11-21 15:07 UTC, follows `LIVE_BOOKS` with leverage and venue stops. No live key on the server |

## Where to look

| Task or symptom | Read |
| :--- | :--- |
| What the engine is, its rules, books, limit orders, pair report, records, lease, CLI and HTTP interface | `engine.md` |
| What a given engine version changed (3 to 9), its first bar, its frequency counts, its review | `engine-versions.md` |
| Deploy or rollback of the paper engine | `rollback.md`, then the version entry in `engine-versions.md`, then the deploy rule in `engine.md` |
| Reading gaps after downtime, `seed-trend-readings.ts`, reading kinds, `reading_mismatch` | `readings.md` |
| Demo follower halted, `demo-flatten`, `demo-unhalt`, double order worries | `demo-follower.md` |
| Telegram texts, emoji list, legend keys, mute and unmute, `send-test`, a post that failed | `notifier.md` |
| Live follower halted, `live-flatten`, preflight failures, leverage and margin figures, the switch | `live-follower.md` |
| A rule or text retune of a posting book | `engine-versions.md` for the rule, then `notifier.md` (a new legend key is needed) |
