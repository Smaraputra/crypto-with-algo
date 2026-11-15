"""HORIZON L1C LOCK (ledger id horizon-l1c): the confirmation read of ONE trial of horizon-l1, S-120, on Lighter
perpetuals for 2026-07-01 to 2026-10-31. Drafted 2026-11-14 by the lead. This module IS the specification. No price,
return or fill of the days 2026-07-01 to 2026-10-31 was read for this study before this text and the code beside it
were written, and nothing may be changed after the first real run.

THE QUESTION. horizon-l1 (registered and run on 2026-11-14, scripts/research/py/records/horizon_l1_result.json) asked,
on 2025-02-17 to 2026-06-30, whether a taker order that opens 5 minutes after a burst of forced selling has ended earns
more than it costs. One of its six trials passed its clauses: S-120, a long held for 115 minutes (398 day clusters, mean
+19.6 bps, one-sided bound +2.6 bps against a hurdle of +1.3 bps). The other five failed and the matched-control claim
line failed for all six. This lock asks the same question of S-120 on the slice that horizon-l1 did not read. It is a
tier 2 question (a decision for a small account), and a pass of this read is what rule 11 of the horizon-l1 lock
required before anything else could happen.

WHY IT IS NOT A SURE THING. Descriptive cuts of the saved horizon-l1 rows (scripts/research/py/records/
horizon_l1_posthoc.json, made after its result and not part of its verdict) show that the S-120 mean is carried by a
few events (the top 10 of 1,895 events hold 79% of the summed event return, the median event is +9 bps), that it read
+23.3 bps in 2025-02 to 2025-09 and +11.5 bps in 2025-11 to 2026-06 (+7.8 bps in 2026 alone, with a cluster standard
deviation of 143 bps in 2025-11 to 2026-06 and 159 bps in 2026 alone), and that removing any single month leaves the t
bound between +0.9 and +7.3 bps (+1.3, +0.9, +1.3 and +1.5 bps without August, September, October 2025 and June 2026),
while the judged bound is the smaller of the bootstrap and t bounds and was about 1 bps lower than the t bound for the
whole sample. The slice read here also falls after Lighter removed its oracle price caps on 2026-07-10, which makes it
a different regime. S-120 was picked as the passing trial of six, so its +19.6 bps is likely to be an overestimate of
the true mean (the winner's curse).

HONEST POWER. The return-free event count of 2026-11-14 found 189 eligible forced-sell events on 73 days (and 132
forced-buy events on 59 days) in the slice: only 73 of its 123 days have an eligible S-120 event, ETH and BTC carry
125 of the 189 events, and October has 70. So the judged trial has about 73 day clusters. With a cluster standard
deviation between 130 and 160 bps the standard error is 15 to 19 bps, so the bound at level 0.05 clears +1.3 bps only
when the sample mean is near 27 to 33 bps. If the true mean is +10 bps the chance of a pass is about 11 to 14%, at +20
bps about 25 to 33%, at +30 bps about 45 to 59% (normal approximation, the two ends are the two standard deviations,
and taking the smaller of two bounds costs a few more points). A fail is therefore weak evidence against the idea, a
pass is moderate evidence for it, and the lock does not promise otherwise. Passing is not a licence to spend: it only
keeps the idea alive for the owner's gates.

CODE IS PART OF THE LOCK. lock_digest() is the sha256 of the bytes of every horizon/l1c/*.py file (sorted by name, this
file included). Every result records that digest and the git HEAD commit. Any change to a horizon/l1c/*.py file after
the first real run changes the digest and needs a new ledger id. horizon/l1c is a copy of horizon/l1, which stays
frozen as it was registered. The anchor also holds the sha256 of lighter/fold_trades.py, which horizon/l1c/fold_liq.py
imports. The command run refuses to run when the git working tree has uncommitted changes under
scripts/research/py/horizon/l1c, unless the environment attests a clean tree (HORIZON_GIT_HEAD and HORIZON_TREE_CLEAN=1,
for the research image that has no .git), and the result then says "attested by environment". The attestation is
accepted only when no .git exists above the horizon/l1c folder, so a repository where git itself fails makes the run
refuse. The statistics helpers live in horizon/l1c/stats.py so they are inside the digest. The research image runs with
--network none.

REGISTRATION ANCHOR. scripts/research/py/records/horizon_l1c_registration.json holds the lock digest, the sha256 of
lighter/fold_trades.py, of lighter/lock.py, of the fold manifest, of the liquidation pass manifest, of markets.json,
of the funding manifest, of the panel manifest and of the funding files (funding_files_sha256, one digest over the
sorted names and sha256 of every market_*.parquet in the funding folder), and the owner's signature (the date and the
lock digest the owner signed in chat). The command register-check prints what the file should contain. The command run
refuses to run when the file is absent or anything differs, and a SYNTHETIC marker alone never disables a guard (the
real data carry no synthetic flag). The commands panel, register-check and event-count compute no return.

1. DATA (every read goes through horizon/l1c/data.py, which enforces the span guards, except that the command panel
   reads the fold once through lighter/fold_trades.py and its own span guard). (i) The Lighter fold, per market and
   UTC minute (lighter/fold_trades.py, version v1): market_id, minute, buy_usd, sell_usd, last_px, last_buy_px,
   last_buy_ts, last_sell_px, last_sell_ts, first_buy_px, first_buy_ts, first_sell_px, first_sell_ts, with the fold
   manifest and markets.json. Prices are raw integers per market and only ratios of two prices of the same market are
   used. (ii) The liquidation pass (horizon/l1c/fold_liq.py, version l1v1, the same logic as horizon/l1/fold_liq.py
   with only its last date moved): per market and minute, liq_sell_usd (forced sells), liq_buy_usd (forced buys) and
   their row counts, from rows with trade_type liquidation only (other non-trade types are counted in its manifest and
   ignored). The pass output of horizon-l1 for 2025-01-17 to 2026-06-30 (530 days) is reused unchanged, copied with
   its manifest lines and file hashes (the first 530 lines of the combined manifest are byte-identical to the
   horizon-l1 pass manifest, sha256 b77c575a0fe3e7ceeeaad859e981f65249211368dc839065c5c3ec7ca546366e, checked before
   registration), and the days 2026-07-01 to 2026-10-31 (123 days) are added by horizon/l1c/fold_liq.py to that copy.
   The forced side is the taker side: the taker bought (forced buy) when is_maker_ask is true and sold (forced sell)
   otherwise. Where the column taker_position_size_before is present the taker is closing its own position (the pass
   counts rows_side_inconsistent per day and rows_side_unchecked for null values). The run stops if, over the whole
   span, rows_side_inconsistent exceeds MAX_INCONSISTENT_SHARE = 0.1% of the liquidation rows. It reports the
   inconsistent and unchecked counts and the days that have any. Inconsistent rows stay in the volume on the taker
   side. The slice alone is worse than the history: of its 153,739 liquidation rows 746 (0.49%) are inconsistent, on
   16 days with at least 10 and up to 116 of 2,002 rows on 2026-10-14 (5.8%), while the whole span has 943 of
   1,332,789 (0.071%). The limit is applied to the whole span as written and is not tightened after seeing this; rule
   7 reports the judged trial without the flagged days. (iii) The Lighter hourly funding files
   (lighter/fetch_funding.py output: timestamp in unix seconds, rate_long_pays as a fraction per hour) with their
   manifest. Store.check_funding stops the run before any return unless every study market has a manifest line that is
   either status "empty" or status "ok" with ends_checked true and either ended_early true (the market ended) or a
   last stamp within 2 hours of the span end. (iv) markets.json for the market type and symbol. FOLD_FIRST_DATE is
   2025-01-17 and HARD_LAST_DATE is 2026-10-31: nothing dated 2026-11-01 or later is ever read, with no override.
   Every fold and pass day in the span must have a manifest line of the expected version with a matching file sha256,
   else the run stops. The command panel rewrites the fold into one file per market (the columns above, the span only,
   a derived copy with no new information) and checks the price scale of the perp markets listed in markets.json (the
   markets the study reads): any jump between consecutive printed minutes of a market with |ln(last_px ratio)| above
   ln 5 is listed, and the run stops on any listed jump not named in the tuple KNOWN_SCALE_JUMPS. The panel of this
   span (653 days, 475 markets, 65,174,352 rows) listed 1,426 jumps: 1,425 in markets that are not perp markets of
   markets.json (spot markets and about 220 market ids from 1000 up that markets.json does not list), which the study
   never reads, so the check skips them, and one in the perp market 80 (MYX), a raw price break (785 before a 16-day
   gap, 37,910 after, 2026-10-08 10:50 UTC) that no hold or control window can span, which is named in the tuple
   before any return is computed. Before the owner signs, the lead runs the liquidation pass of the slice (liquidation
   volumes and counts, no price), the panel (it reads slice prices only to list jumps above 5x) and a return-free
   event count. The earlier lighter-l1 confirm preflight had recorded no scale break and no real move for the slice on
   its markets.

2. BURSTS (events). Per market and per side separately, minutes with liquidation volume of that side are merged into a
   burst when two consecutive such minutes have starts at most BURST_GAP_MS = 300,000 ms apart. A burst has a start
   minute t0, a last minute t1, an end E = t1 + 60,000 ms, a volume (the sum of the side's liquidation USD), a row count
   and a duration. Bursts are formed over the whole data from FOLD_FIRST_DATE, so warm-up bursts exist. The burst end is
   known only when five further minutes have passed without a liquidation of that side, which is at E + 5 minutes. The
   DECISION TIME is therefore D = E + ENTRY_OFFSET_MIN = E + 5 minutes, with no slack. A burst is a candidate when its
   volume is at least BURST_MIN_USD = 100,000 and its row count at least BURST_MIN_ROWS = 3. Side S is a burst of
   forced sells (the trade is a long), side B a burst of forced buys (the trade is a short). Candidates of one market
   and side are taken in time order. A candidate is an EVENT unless an earlier EVENT of the same market and side,
   whatever its later eligibility or fill status and including events before EVENTS_FROM, satisfies t0(candidate) -
   E(earlier) < RETRIGGER_MIN = 125 minutes (so the holds of one market and side never overlap; an exit search, which
   reaches E + 135 minutes, may run up to 4 minutes into the next event's decision time, which is allowed). Events with
   E before EVENTS_FROM (2026-07-01) are not traded: every burst of 2025-01-17 to 2026-06-30 still takes part in the
   retrigger bookkeeping and in eligibility, spread and control history, but none of its trades is judged here. Events
   whose last exit search would pass HARD_END_MS (E + 120 + 16 minutes) are dropped and counted. Both sides can be
   events in the same market.

3. ELIGIBILITY AT THE DECISION TIME D (market type perp, point in time). The 1,440 minutes before D contain at least 360
   minutes with buy_usd + sell_usd above zero, and the market has a spread proxy (rule 4) from at least SP_MIN_PAIRS =
   200 qualifying minutes in the 7 days before D. An event failing this is excluded and counted by reason in the report,
   not in clause (d) of rule 6 (which covers eligible events only). The scope is all perp markets in markets.json
   (crypto, traditional-market and unclassified symbols), judged together; the result is also reported by the symbol
   classes of lighter/lock.py.

4. TRADE AND FILLS (unchanged from horizon-l1). An order is a taker order sent at a minute boundary t. It fills at the
   first print of EITHER side with timestamp at or after t + 500 ms. An ENTRY searches the minute starting at t only;
   with no such print the event is unfilled (counted in clause (d) of rule 6). An EXIT searches that minute and the
   next 15 minutes. A fill by a print of the order's own side (a taker-buy print for a buy) is at the print price. A
   fill by a print of the other side is at the print price moved against the order by SP bps: a buy at sell_print_px x
   (1 + SP / 10,000), a sell at buy_print_px x (1 - SP / 10,000). On a timestamp tie the worse price for the order is
   used. SP = max(SPM, x(m), x(m - 1)) where m is the fill minute, x(m) = (last_buy_px - last_sell_px) / ((last_buy_px +
   last_sell_px) / 2) in bps when both exist in minute m and their timestamps differ by at most 2,000 ms (else 0, and a
   negative value counts as 0), and SPM is the median of x over the qualifying minutes of the 7 days before D. A long
   is a buy at entry and a sell at exit, a short the reverse. The entry order is sent at D. The exit order is sent at
   E + h minutes for h in EXIT_OFFSETS_MIN = (30, 60, 120), so the holds are 25, 55 and 115 minutes. An exit with no
   print in its 16 minutes fills at last_px of the last minute with a print at or before E + h + 15 (but not before the
   entry minute) moved against the order by SP / 2, and is flagged, with SP = max(SPM, x(m), x(m - 1)) at the minute m
   of that last_px. The fold keeps first-print columns only for prints at least 500 ms into their own minute, so in the
   exit minutes after the first a print in the first 500 ms of a minute is not seen (a limit of the data, part of the
   rule). So an event with an entry fill always has an exit. Return per trade = exit fill / entry fill - 1 for a long
   and 1 - exit fill / entry fill for a short, a simple return on the notional, less the realised funding: for each
   Lighter funding stamp s with entry fill ts < s <= exit fill ts, a long pays rate_long_pays and a short receives it,
   as a fraction of the notional. A stamp missing from the funding file inside the hold is not filled in: the event is
   flagged funding_gap and kept. A market whose funding manifest status is "empty" (Lighter listed no funding rows at
   all) has no funding file and its trades are charged zero funding and flagged funding_gap. A market with no funding
   file and any other status stops the run. The fallback fill is stamped at the end of its minute m (m + 60,000 ms), so
   its latency can be negative and a funding stamp at that minute end is charged. There is no fee, no stop and no
   leverage in the judged result.

5. UNITS AND CLUSTERS. The cluster is the UTC day of D, because liquidation cascades hit many markets at once. A
   cluster's value is the equal-weight mean of the trade returns of its events. Statistics use clusters.

6. THE ONE JUDGED TRIAL. JUDGED_TRIALS = ("S-120",): forced-sell long, exit order at E + 120 minutes. The other five
   trial ids of horizon-l1 (S-30, S-60, B-30, B-60, B-120) are computed for the description (counts, means, clusters,
   events, the claim line) and have no bound, no clauses and no verdict (their pass flag is false because they are not
   judged, and their judged flag says so). The judged trial PASSES only if ALL of these hold: (a) the mean of cluster
   values is at least PASS_MIN_MEAN = 0.0005 (5 basis points a trade); (b) the lower bound is above PASS_MIN_BOUND =
   0.00013 (1.3 basis points), where the bound is the smaller of the bootstrap bound and the t bound, both one-sided
   at TRIAL_ALPHA = 0.05 (one trial), the bootstrap using numpy.random.default_rng( BOOT_SEED) and drawing
   rng.integers(0, max(n, 1), size=(BOOT_RESAMPLES = 10,000, max(n, 1))) (n below 2 gives a NaN bound),
   numpy.quantile(method="linear"), and the t bound being mean - t.ppf(1 - TRIAL_ALPHA, n - 1) x s / sqrt(n) with ddof
   1; (c) the number of clusters is at least MIN_CLUSTERS = 30; (d) the share of eligible events lost to a missing
   entry fill is at most MAX_EXCLUDED_SHARE = 10% (events lost for the span end or for the retrigger rule are not
   eligible events and are not counted here). The hurdles are those of horizon-l1 and nothing is tuned to this slice.
   A pass keeps the liquidation reversal alive for the owner's gates (G1, G2, the fill probe G3) and for nothing else.
   A fail closes the idea for tier 2 and no part of it is rerun with other settings: the slice is read once and is
   then spent.

7. REPORTED, NOT JUDGED (descriptive, no trial, cannot rescue a failed trial). For every trial id: the numbers of
   bursts, candidates, events, eligible events, events with an entry fill (bursts, candidates and events count the
   whole span from 2025-01-17, the later items count the slice), markets and clusters with the exclusion reasons; the
   burst duration (median and 90th percentile); the mean, median, standard deviation, share positive and t of cluster
   values and of event returns; the volume-weighted mean event return; the result by month, by symbol class and by
   market (the ten largest by event count); the worst move against the trade inside the hold and the share of events
   that moved more than 2% and more than 30% against the trade; the mean event return after adding 1 and 2 basis
   points a side of extra cost; the fill latency at entry and exit; the number of flagged exits, ties and funding
   gaps; the entry offset profile (entry at E + 5, 6, 10 and 15 minutes, exits unchanged, with eligibility and SPM
   re-evaluated at E + the offset); the realised funding sum; a run the account could follow (10 USD per trade, at
   most 10 positions open at once, events taken in time order); and, for the judged trial, the cluster and event
   statistics of this rule (n, mean, median, sd, share positive, t) split at 2026-07-10 (the day Lighter removed its
   oracle caps) and without the ten largest events by absolute return (all removed when fewer than ten exist). The
   horizon-l1 view without 2025-10-10 is kept and is empty on this slice. The judged trial is also reported without
   the flagged days: days on which more than DAY_INCONSISTENT_FLAG = 2% of the day's liquidation rows are inconsistent
   (the day is the UTC day of D), with the list of flagged days.

8. MATCHED CONTROLS (the claim line, computed in this run, adds no trial). Exactly as in horizon-l1: for each event with
   an entry fill, controls are decision times D' of the same market in the 30 days before the event's t0, with D' + 120
   minutes at most t0, no liquidation volume of either side in [D' - 125 minutes, D'), the eligibility of rule 3 at D',
   and fills at the same offsets for all three exits; R_pre(X) = last_px(minute X - 1) / last_px(minute X - 61) - 1,
   each last_px carried back at most CARRY_BACK_MIN = 5 minutes; the CONTROLS_PER_EVENT = 5 candidates with R_pre
   nearest to the event's, chosen one at a time with each later choice at least 125 minutes from the earlier ones, ties
   by the earlier D'; a control is traded exactly as the event; an event with fewer than CONTROLS_MIN = 3 controls has
   no control and is counted. The excess of an event is its return minus the mean return of its controls, a cluster's
   excess is the mean excess of its events, and the claim statistic is the one-sided bound (the same bootstrap and t
   bound, level CLAIM_ALPHA = 0.05, one generator seeded BOOT_SEED + 1 drawing for the six trial ids in TRIAL_IDS
   order) of the mean cluster excess.

9. THE CLAIM LINE. A pass of the judged trial with a claim bound of rule 8 at or below zero means the trade made money
   but the burst is not shown to be what pays (a rebound after any similar fall would have paid the same). That is
   reported, and the bet is still eligible for the owner's gates on its own result. horizon-l1's claim line failed for
   S-120 (excess +11.6 bps, bound -0.2 bps), and the lead expects it to fail again at this sample size.

10. WHAT IS NOT DONE. No parameter (size, gap, offsets, search window, costs) is tuned. No other trial is judged. The
    2025-10-10 crash is part of the warm-up history and is not removed from anything. Opposite-side bursts in one market
    are not netted. No other venue, no maker orders, no stop, no leverage in the judged result. No result is read
    before the digest, the manifests and the owner's signature are registered. The ledger gets 1 trial for this id
    (the total becomes 4,498).

11. AFTER THIS READ. The fold ends on 2026-10-31, so no further out-of-sample slice exists for this idea except forward
    data. A pass here does not make S-120 validated: it supports a decision under the tier 2 plan and a forward
    paper record. A fail ends it. Neither outcome starts a new search on these days.

PREDICTION (registered before any run, also the constant PREDICTION below): "Registered 2026-11-14 by the lead before
any return of the confirmation slice was computed: the judged trial S-120 passes all four clauses with probability about
0.10. Its cluster mean on the slice is positive with probability about 0.65 and above +11 bps (the November 2025 to
June 2026 reading) with probability about 0.4. The claim line (bound of the excess above zero) holds with probability
about 0.1. The most likely failure is clause (b), a bound that cannot clear +1.3 bps with about 73 noisy day clusters,
not a negative mean."
"""

from __future__ import annotations

import datetime as dt
import functools
import hashlib
from pathlib import Path

LEDGER_ID = "horizon-l1c"

PREDICTION = (
    "Registered 2026-11-14 by the lead before any return of the confirmation slice was computed: the judged trial "
    "S-120 passes all four clauses with probability about 0.10. Its cluster mean on the slice is positive with "
    "probability about 0.65 and above +11 bps (the November 2025 to June 2026 reading) with probability about 0.4. "
    "The claim line (bound of the excess above zero) holds with probability about 0.1. The most likely failure is "
    "clause (b), a bound that cannot clear +1.3 bps with about 73 noisy day clusters, not a negative mean."
)

SIDES = ("S", "B")
EXIT_OFFSETS_MIN = (30, 60, 120)
TRIAL_IDS = tuple(f"{side}-{h}" for side in SIDES for h in EXIT_OFFSETS_MIN)
TRIALS = len(TRIAL_IDS)
JUDGED_TRIALS = ("S-120",)  # the one trial with a bound, clauses and verdict; the others are descriptive
JUDGED_COUNT = len(JUDGED_TRIALS)

MINUTE_MS = 60_000
DAY_MS = 86_400_000
HOUR_MS = 3_600_000


def _ms(day: dt.date) -> int:
    return int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC).timestamp() * 1000)


FOLD_FIRST_DATE = dt.date(2025, 1, 17)
EVENTS_FROM_DATE = dt.date(2026, 7, 1)  # the confirmation slice starts here; earlier events only keep the books
HARD_LAST_DATE = dt.date(2026, 10, 31)  # nothing dated later is ever read
EVENTS_FROM_MS = _ms(EVENTS_FROM_DATE)
HARD_END_MS = _ms(HARD_LAST_DATE) + DAY_MS  # exclusive end of the readable span

BURST_GAP_MS = 5 * MINUTE_MS
BURST_MIN_USD = 100_000.0
BURST_MIN_ROWS = 3
RETRIGGER_MIN = 125
ENTRY_OFFSET_MIN = 5
ENTRY_PROFILE_MIN = (5, 6, 10, 15)
EXIT_SEARCH_MIN = 15
FILL_DELAY_MS = 500
PAIR_MAX_GAP_MS = 2_000
SP_WINDOW_DAYS = 7
SP_MIN_PAIRS = 200
ACTIVITY_WINDOW_MIN = 1_440
ACTIVITY_MIN_ACTIVE_MIN = 360
SCALE_JUMP_LN = 1.6094379124341003  # ln 5
# (market_id, minute start in ms), fixed from the panel output of 2026-11-14: the one jump in a perp market of
# markets.json. Market 80 (MYX) printed raw price 785 on 2026-09-22 and 37,910 on 2026-10-08 10:50 UTC after 16
# days with no print: a denomination break that no trade or control price window can span.
KNOWN_SCALE_JUMPS: tuple[tuple[int, int], ...] = ((80, 1_791_456_600_000),)

CONTROLS_PER_EVENT = 5
CONTROLS_MIN = 3
CONTROL_LOOKBACK_DAYS = 30
CONTROL_QUIET_BEFORE_MIN = 125
CONTROL_HOLD_MIN = 120
CONTROL_SPACING_MIN = 125
RPRE_LOOKBACK_MIN = 60
CARRY_BACK_MIN = 5

BOOT_RESAMPLES = 10_000
BOOT_SEED = 20_261_115
TRIAL_ALPHA = 0.05 / JUDGED_COUNT
CLAIM_ALPHA = 0.05
PASS_MIN_MEAN = 0.0005
PASS_MIN_BOUND = 0.00013
MIN_CLUSTERS = 30
MAX_EXCLUDED_SHARE = 0.10
MAX_INCONSISTENT_SHARE = 0.001
DAY_INCONSISTENT_FLAG = 0.02  # a day is flagged when more than this share of its liquidation rows is inconsistent

__all__ = ["JUDGED_TRIALS", "LEDGER_ID", "PREDICTION", "SIDES", "TRIALS", "TRIAL_IDS"]


@functools.lru_cache(maxsize=1)
def lock_digest() -> str:
    """sha256 over the bytes of every horizon/l1c/*.py file, sorted by name (this file included)."""
    h = hashlib.sha256()
    for path in sorted(Path(__file__).resolve().parent.glob("*.py"), key=lambda p: p.name):
        h.update(path.name.encode() + b"\0")
        h.update(path.read_bytes())
        h.update(b"\0")
    return h.hexdigest()
