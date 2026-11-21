"""HORIZON F1 LOCK (ledger id horizon-f1): a forecast of the Lighter mid price over the next 5, 10 and 30 seconds from
the two order books of the quote tape, traded by a taker order that fills after the venue's delay. Drafted 2026-11-15
by the lead, revised after a gate review, the stream measurement of rule 1 written in on 2026-11-21 after another.
This module IS the specification. The study is PROSPECTIVE: the owner signs
this text before the first day it reads, so no price of the read span exists when the rules are fixed.

THE QUESTION. Lighter's standard account pays no fee and its taker orders and cancels are held for 300 ms. Every
five-minute rule tried on Lighter failed (lighter-l1, 2,064 configurations, none reached a daily t of 2). The one fast
idea the arithmetic of the horizon research did not close is a forecast at seconds: does the state of Lighter's own book
and of Binance's book at a decision time predict the move of Lighter's mid price after the order delay, by more than
the spread a taker pays twice? This is a tier 2 question (a decision for a 100 USD account). The source is one paper
(Ding and Zhai, arXiv 2611.05218, read in full): a ridge regression on anonymous order-flow features of Hyperliquid
BTC, ETH and SOL fitted on 12 to 20 July 2026 and tested on 21 to 27 July, out-of-sample R2 10.88% at 1 second, 9.17%
at 5, 7.18% at 10 and 3.56% at 30, and 6.40% at 1 second when the features are aged by 300 ms. It has no costs, no
trade rule, another venue, and a specification that its authors say was selected retrospectively.

WHY IT IS NOT A SURE THING. (i) Lighter's delay exists to protect makers from exactly this trade: an account with
instant cancels can move its quote inside the 300 ms. (ii) The tape holds the best bid and ask with their sizes, not
the deeper levels or the order events of the source paper. Binance's book reaches the recorder as its best five levels
pushed at most every 100 ms and only when they change, plus the network delay. (iii) A fit is not a profit: Albers et
al. (arXiv 2108.09750) found fits near 10% and a loss at every venue's standard fee. Here the fee is zero and the cost
is the spread. (iv) The break-even from the source's numbers is a forecast 1.1 to 2.4 standard deviations out (round
trip 0.6 to 1.3 bps), so the answer depends on whether the fit transfers to Lighter at all.

HONEST POWER (assumptions marked). The judged span has JUDGE_DAYS = 28 day clusters. Assume the rule trades about 500
times a day (assumed, and the assumption that does most of the work), a trade's standard deviation is 2.5 bps (a
10-second BTC move, about 1.8 bps at 5 seconds and about 4.4 bps at 30 seconds, more for SOL), and returns cluster
inside a day so that the standard deviation of a day sum doubles (assumed). A day sum then has a standard deviation
near 112 bps and its mean over 28 days a standard error near 21 bps, so the bound of clause (b) at 0.05 / 3 (t near
2.24) clears zero for a mean day sum above about 47 bps, a net edge near 0.10 bps a trade. Clause (a) is a point
threshold of 0.2 bps a trade, so a true edge of exactly 0.2 bps passes it only about half the time: the chance that
(a) and (b) both hold is about 0.5 at a true edge of 0.20 bps, about 0.88 at 0.25 and about 0.99 at 0.30 for the 5 and
10 second trials, and lower for the 30 second trial, whose trades are noisier. At 100 trades a day the bar of clause
(b) alone is near 0.21 bps a trade. A fail is therefore evidence against an edge of about 0.3 bps a trade (F-5, F-10)
or 0.35 bps (F-30) for this rule on these three coins in these four weeks, and no evidence about other rules, coins
or months. A pass is one month of one regime.

TWO SIGNATURES, TWO DIGESTS. spec_digest() is the sha256 of the bytes of this file. lock_digest() is the sha256 of the
bytes of every horizon/f1/*.py file (sorted by name, this file included). (1) The owner signs spec_digest() before
READ_FIRST_DATE, and only after at least PRE_SPAN_DAYS = 5 full UTC days of the 100 ms streams exist and their
return-free numbers (rule 1) are written into this text. The REGISTRATION ANCHOR
scripts/research/py/records/horizon_f1_registration.json is committed then, with the ledger entry: the spec digest, the
dates of rule 1, the recorder commit of rule 1, the commit of the measurement script and the sha256 of its record,
the sha256 of the tape markets file and the owner's signature. The owner does not sign unless at least 4
of the PRE_SPAN_DAYS measured days are kept training days in the sense of rule 2; otherwise the dates move as rule 1
says. (2) The code beside this file may be written and corrected after that signature, without changing this file.
Every place where the code decides something this text leaves open is listed in horizon/f1/readings.py, which
lock_digest() covers. When the synthetic dry run of rule 9 passes, the owner signs lock_digest(), and that signature is
committed when it is given, as scripts/research/py/records/horizon_f1_code_signature.json. The DATA ANCHOR
scripts/research/py/records/horizon_f1_data.json is committed after the span and before the run: the signed code
digest, the sha256 of the tape manifest written by the command tape-manifest (for every tape file of the read span its
name, bytes, sha256 and row count), the sha256 of the hash log of rule 1 and the sha256 of
scripts/research/py/records/horizon_f1_gaps.jsonl (the lines of the tape's gaps.jsonl that touch the read span, copied
by tape-manifest). tape-manifest is run no earlier than two days after JUDGE_LAST_DATE, because a gap line is written
when its gap ends. The command run refuses to run unless both anchors and the code signature are present, the
registration anchor's spec digest equals spec_digest() and carries the owner's signature, the signed code digest
equals lock_digest(), every file it reads matches the tape manifest and the hash log, and no file of the three streams
exists in a read-span day folder without a manifest line. A defect of the code found after the second signature is
corrected only by an amendment the owner signs, committed beside the code signature when it is given and recorded
in the data anchor with the new code digest. A run that stops
with an error before it has written or printed any statistic of the read span is not the first real run: it is
logged, corrected by such an amendment, and every attempt is listed in the result. After the first real run nothing
changes: any change needs a new ledger id. The command run refuses to run when the git working tree
has uncommitted changes under scripts/research/py/horizon/f1, unless the environment attests a clean tree
(HORIZON_GIT_HEAD and HORIZON_TREE_CLEAN=1, for the research image that has no .git, accepted only when no .git exists
above the horizon/f1 folder), and the result then says "attested by environment". The statistics helpers live in
horizon/f1/stats.py. The research image runs with --network none. The package imports no other research package. A
SYNTHETIC marker alone never disables a guard.

1. DATA AND SPAN (every read goes through horizon/f1/data.py, which enforces the span). The quote tape written by
   scripts/ops/tape-recorder.ts: per UTC day a folder YYYY-MM-DD with hourly gzip JSON Lines files, of which this study
   reads three streams: lighter-100ms and binance-100ms (one row per coin every 100 ms: t the grid tick in ms, st the
   real sampling time, exch the venue's own timestamp of the last frame applied and recv its receipt time, coin, ok,
   bid, ask, bidSz, askSz, rt100 the cost in bps of buying and selling 100 USD against the book, over the mid) and
   lighter-trades (one row per print: t
   the exchange time, recv the local receipt time, coin, px, sz, usd, buy true when the taker bought, type, and tfee
   when the venue sent a taker fee). Files of one stream and hour may come in parts (-HH, -HH.part2, ...); all parts
   are read in the order hour, part number, line. Files named .tmp, .crashed-* or .failed-* are never read. COINS =
   ("BTC", "ETH", "SOL"). A quote row is PRESENT only when ok is true, bid, ask, bidSz and askSz are positive finite
   numbers with bid < ask, and st - recv is at most STALE_ROW_MS = 2,000 (a book that has not received a frame for two
   seconds is treated as unknown). Any other row is missing. Of two rows of one stream, coin and tick the first in
   read order is used and the tick is counted as a duplicate. THE STATE of venue v at time u is the present row of v
   with the largest tick in [u - CARRY_MS, u], CARRY_MS = 200, and is undefined when there is none. JUDGE_FIRST_DATE is
   2026-11-29 and JUDGE_LAST_DATE is 2026-12-26 (28 UTC days). READ_FIRST_DATE is 2026-11-22, seven days earlier, and
   HARD_LAST_DATE is JUDGE_LAST_DATE: nothing dated before READ_FIRST_DATE or after HARD_LAST_DATE is ever read by the
   run, with no override. If the owner has not signed before READ_FIRST_DATE, the four dates move later together by
   the smallest whole number of weeks that puts READ_FIRST_DATE after the day of the signature, and the spec digest
   changes before the signature, never after it. THE HASH LOG: from READ_FIRST_DATE a daily job on the recording server
   appends the name, bytes and sha256 of every published file of the previous UTC day in the three streams to a log,
   which guards against accidental change and not against a person with access to that server. THE FREEZE: from
   READ_FIRST_DATE to JUDGE_LAST_DATE the recorder code (src/lib/tape-recorder and scripts/ops/tape-recorder.ts) and
   TAPE_FAST_COINS stay as at the commit named in the registration anchor (the recorder code has not changed since
   commit 2dbdea53 of 2026-11-14), and the tape markets file, a file on the recording server that no commit holds, keeps
   the sha256 named there; a change inside that span needs an
   amendment the owner signs in the data anchor and is reported with its time. That commit is a commit of the main
   branch that contains the 100 ms streams, and a full day of the streams is a UTC day on which it ran them from 00:00
   to 24:00, restarts allowed. Before the run no file of the read span
   is opened except by the hash job and tape-manifest, and no study computes a forecast or a return of BTC, ETH or SOL
   on the read span from any stream of the tape.
   RETURN-FREE NUMBERS (timing fields and row counts only, no price), measured by the lead with
   horizon/f1_stream_measure.py (beside this package, outside lock_digest(); its commit and the sha256 of its record
   scripts/research/py/records/horizon_f1_stream_measure.json are in the registration anchor) on the six full days
   2026-11-15 to 2026-11-20, every full day of the 100 ms streams before the signature. Until 2026-11-18 16:24 UTC the
   recorder followed 28 markets, since then the 24 of the frozen markets file. The gaps file was read at
   2026-11-21T00:20:03+00:00, and a gap still open then has no line yet. THE RECEIPT DELAY recv - exch is taken over the
   frames that were current at a 100 ms tick, each distinct pair of exch and recv counted once, the three coins and the
   six days pooled, by numpy.percentile with linear interpolation: a median of 117 ms, a 90th percentile of 129 ms and a
   99th percentile of 261 ms on Lighter (116, 141 and 427 ms on Binance), the Lighter 90th percentile of a single day
   lying between 118 and 140 ms. This understates the delay of all frames: in a recorded fixture Lighter sends a frame
   about every 50 ms, so about half of its frames are never current at a tick, and of frames that arrive together after
   a stall only the last is seen. LATENCY_P90_MS is that pooled Lighter 90th percentile raised to a whole millisecond.
   exch is the time stamp the venue puts on a frame (in a recorded Lighter fixture 2 to 25 ms after the book's own last
   update). THE AGE OF A ROW, st - exch over present rows, which is what the fill test of rule 6 leans on: a median of
   142 ms, a 90th percentile of 189 ms and a 99th of 408 ms on Lighter (179, 230 and 695 ms on Binance). The server
   clock is synchronised by NTP (offset 0.3 ms when read on 2026-11-20, and the daily hash job records the offset during
   the read span). NOT-OK ROWS were between 0.08% and 1.41% of a coin's Lighter ticks by day, and 64% to 98% of them
   were sampled more than 50 ms late (the lead's reading, which the record does not contain, is that late sampling
   follows the load of the recording server). st - recv was above 2,000 ms on at most 0.052% of a coin's ok Lighter rows
   by day and 0.016% of its ok Binance rows. USABLE DECISION SECONDS (rule 2, the lowest of the three coins) were 92.2%,
   94.2%, 96.2%, 98.6%, 62.7% and 96.9% on the six days in date order. 2026-11-19 is not a kept training day (item iii
   below), the other five are. The signature needs 4 kept days of PRE_SPAN_DAYS measured days: every run of five
   consecutive days among the six holds 4, and the six hold 5. FILL TICKS (rule 6): with LATENCY_P90_MS = 129 and
   FILL_DELAY_MS = 600 the row at the fill tick cannot fill an order sent at the decision instant st(t) on 14.9% of the
   usable decision seconds of BTC, 14.8% of ETH and 19.7% of SOL (between 6.6% and 24.8% for a coin on a day), against
   4.1%, 4.0% and 6.6% with the draft's 180 and 700 ms. The room between the earliest match and the fill tick is
   FILL_DELAY_MS - VENUE_HOLD_MS - LATENCY_P90_MS = 171 ms, less the time by which st(t) follows t (at most 50 ms on a
   usable second), and a present row shows a frame that is its receipt delay plus the time since it arrived old. On 97%
   to 98% of these seconds the row is present and its frame is too old, on the rest no row is present (the lead's
   reading, which the record does not split by cause, is that most of them are the venue's own cadence and not a lagging
   feed). On all but 0.013% of a coin's usable seconds (0.018% at most for a coin on a day) a row that can fill follows
   within FILL_SEARCH_MS: such a fill is MOVED under rule 6 to the worse price of two rows, a cost charged on about one
   fill in 6, never a gain. WHAT WAS SEEN ON THOSE DAYS, each handled by rule 2 or disclosed here, none changing a rule:
   (i) the server restarts itself at 03:00 UTC on a day when an automatic upgrade asks for it (2026-11-14 and
   2026-11-15, 62 to 70 seconds, not daily); (ii) 26 starts of the recorder process: the deploys of the application,
   each of which rebuilds and recreates its container (so its base image, Node version and dependencies are not frozen),
   the change of the markets file on 2026-11-18 at 16:23:57 UTC and the restarts around the disk floor of 2026-11-19,
   each gap apart from the restart of (i) shorter than 23 seconds on 2026-11-15 and at most 15 seconds on the other five
   days, and deploys continue inside the read span; (iii) the recorder refuses every row while the server's free disk is
   below 10 GB: 7 to 8 minutes at about 02:02 UTC on 2026-11-16, 17 and 18 and six stretches between 02:01 and 10:36 UTC
   on 2026-11-19, 8.5 hours in all (the lead's reading: the server's nightly backup and, on the 19th, a deploy's build
   on a full disk; the backup was changed on the server on 2026-11-19 and 2026-11-20 shows no floor); (iv) rows sampled
   late, as above; (v) connections: Lighter's dropped and came back 2 to 9 times a day (at most 29 seconds, the three
   coins' books synced again within 39 seconds of their last frame), Binance's 5 times on 2026-11-20 (at most 1.8
   seconds), and a Lighter connection went stale for 36 seconds on 2026-11-18, during which rows stayed ok with a frozen
   book until STALE_ROW_MS made them missing; the gap lines of Lighter markets other than the three coins (books out of
   sync for at least 10.0 hours, markets reported stuck on 2026-11-20) touch no row of the three coins; (vi) OLD FRAMES
   IN PRESENT ROWS: on 2026-11-20 from 02:00 to 04:00 UTC 18% and 9% of
   an hour's Binance frames had a receipt delay above 1 s (a 90th percentile of 3.8 s in the first hour, against 120 to
   148 ms in the same hour of the five days before), while at most 0.03% of Lighter's frames in the same process were
   that late. The cause is not known. A row is PRESENT whatever the age of its frame, on either venue, so a state can be
   a book that is seconds old. That is information from before t: it weakens features and cannot look ahead. For fills
   the exch test of rule 6 guards against it, for features nothing does, and rule 8 reports it.
   No funding data is read (rule 6 keeps every
   position inside one clock hour, and Lighter settles funding on the hour: all 15,664 stamps of each of three funding
   files checked on 2026-11-15 are whole hours).

2. DECISION TIMES. Every whole UTC second t (t divisible by 1,000 ms) of a day, for each coin separately. A decision
   second needs the Lighter row with tick t itself to be present (its st is the DECISION INSTANT, at most 50 ms after
   t), the Binance state at t, and every feature of rule 3. It is then USABLE, unless a line of the gaps file with
   venue "lighter" or "tape", a coin that is null or this coin, and no stream or the stream "lighter-trades" overlaps
   [t - 30 s, t] (prints may have been lost; a line with the span [from, to] overlaps when from <= t and to >= t -
   30,000 ms). Windows reach into the previous day when that day is inside the read span; on READ_FIRST_DATE nothing
   earlier is read and a feature whose window starts before it is undefined. A day is a KEPT TRAINING DAY when, for
   each of the three coins, at least
   DAY_MIN_USABLE = 80% of its 86,400 decision seconds are usable. A judged day HAS A MODEL when at least
   TRAIN_MIN_DAYS = 3 of the seven days before it are kept training days, which is known before the day starts. Every
   judged day with a model is judged on all its usable seconds, whatever its own coverage, because a rule on the day's
   own coverage would use rows from after its trades. The subset of judged days that also reach 80% is reported and
   not judged.

3. FEATURES AT t (per coin, from the states of rule 1 at or before t and from prints with exchange time before t and
   recv at or before the decision instant, nothing later). With mid = (bid + ask) / 2, imb = (bidSz - askSz) / (bidSz +
   askSz), spread = 10,000 x (ask - bid) / mid in bps clipped to [0, SPREAD_CLIP] = [0, 50], and ret(v, w) = 10,000 x
   ln(mid of the state of v at t / mid of the state of v at t - w) clipped to [-RET_CLIP, RET_CLIP] = [-50, 50] bps,
   defined when both states are. The order-flow imbalance of venue v over a window w: take the present rows of v with
   tick in (t - w, t] in tick order, preceded by the state of v at t - w; for each consecutive pair (previous p, next
   n) e = [bid_n >= bid_p] bidSz_n - [bid_n <= bid_p] bidSz_p - [ask_n <= ask_p] askSz_n + [ask_n >= ask_p] askSz_p
   (square brackets are 1 when true and 0 when false; Cont, Kukanov and Stoikov, arXiv 1011.6402); ofi(v, w) = the sum
   of e divided by D, the mean of bidSz + askSz over those present rows of (t - w, t], clipped to [-OFI_CLIP,
   OFI_CLIP] = [-10, 10]. It is defined when the state at t - w and the state at t are defined and at least
   OFI_MIN_ROWS = 90% of the w / 100 ticks of (t - w, t] have a present row (no row is counted twice: the state at t
   is then a row of the window). LIGHTER features (the baseline set,
   14): imb, spread, ret(L, w) for w in 100 ms, 500 ms, 1 s, 5 s, 30 s, ofi(L, w) for w in 1 s, 5 s, 30 s, the signed
   print flow flow(w) = (buy usd - sell usd) / (buy usd + sell usd) over the coin's prints with exchange time in
   [t - w, t) for w in 1 s, 5 s, 30 s (0 when buy usd + sell usd is not positive), and liq = the same ratio over the
   prints of type "liquidation" in [t - 30 s, t) (0 when none; the forced side is the taker's side). BINANCE features
   (11), all from the Binance state: imb, spread, ret(B, w) for w in 100 ms, 500 ms, 1 s, 5 s, 30 s, ofi(B, w) for w
   in 1 s, 5 s, 30 s, and gap = g(t) minus the mean of
   g(u) over the whole seconds u in [t - 300 s, t - 1 s] at which both states are defined, with g(u) = 10,000 x
   ln(mid_B(u) / mid_L(u)); the difference is clipped to [-GAP_CLIP, GAP_CLIP] = [-50, 50] and is defined when at
   least GAP_MIN_POINTS = 150 of those 300 seconds have both states. The full set has 25 features. No feature is
   added, removed or rescaled after the first signature.

4. TARGET AND FIT. For a horizon h in HORIZONS_S = (5, 10, 30) and the descriptive horizons (1, 2, 60), the target of
   a usable decision second is y_h(t) = 10,000 x ln(mid_L(t + FILL_DELAY_MS + 1,000 h) / mid_L(t + FILL_DELAY_MS)),
   defined when the Lighter rows with exactly those two ticks are present and both ticks lie in the same UTC day as t.
   For a judged day d with a model and a horizon h the TRAINING ROWS are the usable decision seconds with a defined
   target y_h of the kept training days among d - 7 to d - 1, the three coins pooled. On a set of rows, per coin:
   s_coin is the standard deviation of y_h (ddof 0) and y* = y_h / s_coin; each feature is centred by its mean and
   divided by its standard deviation (both over the coin's rows of the set, ddof 0) and then clipped to [-SCALED_CLIP,
   SCALED_CLIP] = [-5, 5]; a feature whose standard deviation is zero or whose raw value is nonzero on fewer than
   MIN_NONZERO_ROWS = 1,000 of the coin's rows is set to 0 for that coin (the column stays, and the penalty keeps the
   equations solvable when it is zero for all three). A coin with fewer than MIN_COIN_ROWS = 10,000 rows in a set, or
   with an s_coin of zero, is left out of that fit, and a coin left out of the final fit has no forecast and no trade
   on day d. The fit minimises sum (y* - a - x'b)^2 + k N
   |b|^2 over the pooled rows, N their number, with one pooled intercept a that is not penalised, solved from the
   normal equations with numpy.linalg.solve in float64. k is chosen from PENALTY_GRID = (0.0001, 0.001, 0.01, 0.1,
   1.0) by one fixed rule: with the scaling and s_coin computed on the kept training days without the last one, fit
   each k on those days and take the k with the smallest sum of (y* - a - x'b)^2 over the rows of that last kept
   training day, scaled with the same means, deviations and s_coin (the smaller k on a tie); then recompute the
   scaling and s_coin on all the training days and refit with that k. The forecast on day d is f_h(t) = (a + x'b) x
   s_coin in bps, x scaled with the training means and deviations, clipped to [-5, 5] and with the features set to 0
   in the fit kept at 0. The BASELINE model is the same procedure on the
   same rows with the 14 Lighter features alone.

5. THE FIT GATE (adds no trial). R2(h) = 1 - sum (y* - f*)^2 / sum (y*)^2 over the usable decision seconds with a
   defined target of all judged days with a model and all three coins, y* and f* being the target and the forecast
   divided by the s_coin of the day's training rows (the benchmark is a forecast of zero). THE SHIFT NULL: for draw j
   in 1 to FIT_NULL_DRAWS = 200, offsets = numpy.random.default_rng(NULL_SEED + j).integers(SHIFT_MIN_S, SHIFT_MAX_S +
   1, size = the number of days of the read span), one offset per day in date order with [SHIFT_MIN_S, SHIFT_MAX_S] =
   [600, 21,600] seconds and the same offset for the three coins; the features and the usable flag at second t of a
   day become those of second (t - offset) mod 86,400 of the same day, while targets, spreads, prices and the status
   of days (kept training day, has a model) stay as in the real data; a second counts when its rotated usable flag is
   true and its real target is defined; the whole procedure of rule 4 is rerun. p_fit(h) = (1 + the number of draws
   with R2 at or above the real R2) / (FIT_NULL_DRAWS + 1). The gate of a horizon holds when R2(h) > 0 and p_fit(h) <=
   FIT_ALPHA = 0.05. Reported beside it and not judged: the baseline R2, the increment of the full model over the
   baseline, and the same null with only the 11 Binance features rotated and the increment as its statistic (does
   Binance add anything; there a second counts when its real Lighter features are defined at t, the rotated Binance
   features are defined at t - offset and its real target is defined). The null breaks the link between features and
   targets and keeps each side's own
   autocorrelation; it cannot detect an error that pairs a feature with the future inside the real alignment, which
   is what the synthetic dry run of rule 9 and the code review are for.

6. THE TRADE RULE (one position per coin, 10 USD a bet, no fee, no leverage, no stop). For horizon h, coin c and a
   usable decision second t of a judged day with a model, with c_t the Lighter spread at t in bps (unclipped): a LONG
   signal when f_h(t) > c_t and a SHORT signal when f_h(t) < -c_t. A signal becomes an ENTRY ORDER when the coin has
   no open position, at least ENTRY_GAP_S = 9 seconds have passed since the coin's previous entry order (lost orders
   included, so three coins send at most 21 entry orders in any minute, 42 orders with their exits, inside Lighter's
   60 requests a minute), and t is at most 3,600 - HOUR_BLOCK_S = 3,480 seconds into its clock hour. WHEN A ROW CAN
   FILL AN ORDER: an order sent at instant s can match no earlier than venue time s + VENUE_HOLD_MS + LATENCY_P90_MS
   (the venue holds a taker order 300 ms, and LATENCY_P90_MS stands in for the order's path to the venue, which is not
   measured and is assumed no slower than that number, the 90th percentile of rule 1 over the frames current at a tick,
   which understates the delay of all frames; the fill probe G3 of the tier 2 plan measures it). A Lighter row can fill
   the order only when it is present and its exch is at least that time, so a row whose frame the venue made before that
   time cannot fill, whether the feed lagged or no newer frame existed yet.
   FILL_DELAY_MS = VENUE_HOLD_MS + 2 x LATENCY_P90_MS, raised to a multiple of 100 ms and at least 500: 600 ms from the
   measurement of rule 1. THE ENTRY is sent at the decision instant st(t) and its fill tick is T_e = t +
   FILL_DELAY_MS. THE EXIT is sent at E + 1,000 h, E being the tick of the row that can fill the entry and was used
   (T_e under (i) below, the later candidate under (ii) or (iii)), and its fill tick is T_x = E + 1,000 h +
   FILL_DELAY_MS. exch is the venue's clock and the sending instants are the server's clock; the server is
   NTP-synchronised and the offset is taken as negligible. A buy
   fills at a row's ask and a sell at its bid (a long buys at entry and sells at exit, a short the reverse). ONE FILL
   RULE for both: (i) when the row with the fill tick T can fill the order, the fill is at that row; (ii) otherwise,
   when a row that can fill the order exists with tick in (T, T + FILL_SEARCH_MS = 2,000], the fill is MOVED: the
   worse price for the trade of that first later row and of the last present row before T (for an entry with tick in
   [t, T), for an exit with tick in [E, T); when no such earlier row exists the later row alone is used), each at its
   own ask or bid; (iii) otherwise, when a row that can fill
   the order exists later in the same UTC day, the fill is a FALLBACK: the worse price for the trade of that first
   later row and of the last present row before T as in (ii), each at its own ask or bid and then moved against the
   trade by its own spread (price x (1 + spread / 10,000) for a buy, price x (1 - spread / 10,000) for a sell); (iv)
   otherwise an entry order is LOST (no trade) and an exit fills as in (iii) from the last present row before T
   alone. In (ii), (iii) and (iv) the earlier row may be any present row. The size rule is applied to each candidate
   row before the worse price is taken: when the size at the touched side of a row is worth less than BET_USD = 10
   USD, that row's price is mid x (1 + rt100 / 20,000) for a buy and mid x (1 - rt100 / 20,000) for a sell, or, when
   rt100 is null, the touched price moved against the trade by the row's spread. The coin is free again at T_x, or at
   the tick of the later row when a MOVED or FALLBACK exit had one; after a LOST order it is free at once, subject to
   the 9 seconds. A trade whose exit ends after the first whole hour following t is flagged CROSSED, no funding is
   charged for it
   (a limit of the study, counted in the report), and it counts in every clause. The net return of a trade in bps is
   10,000 x ln(exit / entry) for a long and its negative for a short. For a run with another fill delay D (clause (e)
   and the descriptive runs of rule 8) the whole path is simulated again with D in place of FILL_DELAY_MS and the
   earliest match at s + D - (FILL_DELAY_MS - VENUE_HOLD_MS - LATENCY_P90_MS), the signals, targets and model
   unchanged (a descriptive run with D below VENUE_HOLD_MS + LATENCY_P90_MS fills earlier than the venue allows and
   is labelled so).

7. UNITS, CLUSTERS AND THE THREE TRIALS. TRIAL_IDS = ("F-5", "F-10", "F-30"), one per horizon. The cluster is the UTC
   day of the decision second, and a cluster's value V is the SUM of the net returns of the trades decided that day,
   the three coins together (a judged day with a model and no trade has V = 0). DATA CLAUSES: (x) the judged days with
   a model hold at least MIN_USABLE_SECONDS = MIN_DAYS x 86,400 x 3 x DAY_MIN_USABLE = 4,147,200 usable decision
   seconds in total, MIN_DAYS = 20 (counted after the span, which is fair because it only labels the verdict and
   selects no trade); (y) lost orders are at most MAX_LOST_SHARE = 10% of entry orders. RESULT CLAUSES: (a)
   the mean net return over all the trial's trades is at least PASS_MIN_MEAN_BPS = 0.2; (b) the lower bound of the
   mean of V over the judged days with a model is above zero, the bound being the smaller of the bootstrap bound and
   the t bound, both one-sided at TRIAL_ALPHA = 0.05 / 3, the bootstrap using numpy.random.default_rng(BOOT_SEED), one
   generator drawing for the trials in TRIAL_IDS order, rng.integers(0, max(n, 1), size=(BOOT_RESAMPLES = 10,000,
   max(n, 1))) (n below 2 gives a NaN bound), numpy.quantile(method="linear"), and the t bound being mean - t.ppf(1 -
   TRIAL_ALPHA, n - 1) x s / sqrt(n) with ddof 1; (c) the trial has at least MIN_TRADES = 640 trades; (d) the fit gate
   of rule 5 holds at the trial's own horizon; (e) the mean net return over all trades is at least LATE_MIN_MEAN_BPS =
   PASS_MIN_MEAN_BPS / 2 = 0.1 when every
   fill of rule 6 is taken with the fill delay LATE_FILL_MS = FILL_DELAY_MS + 500 (the last paragraph of rule 6;
   half the bar of clause (a), because the order's path to the venue is not measured until the fill probe). VERDICT:
   a trial that fails a data clause is INCONCLUSIVE, whatever its result clauses say, and is never a pass. Its result
   clauses are still reported, and when its mean net return over all trades is at or below zero it counts as a fail
   for closing the route. The span is spent all the same: asking the question again needs a new ledger id and a new
   forward span, and these 3 trials stay counted. A trial that meets both data clauses PASSES when all five result
   clauses hold and FAILS when any does not (too few trades is a fail: a rule that seldom fires has no use). A pass
   makes the rule eligible for gate G0 of the tier 2 plan and for nothing else: the owner's
   gates G1 and G2, the fill probe G3 and a forward record all come before any money. When all three trials fail, the
   fast route on Lighter is closed for tier 2 (an INCONCLUSIVE trial with a mean above zero keeps it open only for a
   newly registered study). No part of this study is rerun with other settings.

8. REPORTED, NOT JUDGED (descriptive, no trial, cannot rescue a failed trial). For every horizon including 1, 2 and 60
   seconds: R2, the baseline R2, the increment and their shift-null positions, the chosen k by day, the forecast's
   standard deviation in bps against the spread. For every trial: signals, entry orders, lost, MOVED, FALLBACK and
   CROSSED counts, fills moved for size, trades, the mean, median, standard deviation and share positive of trade
   returns, the same by coin, by side, by UTC hour and by day, the gross return at the mid price (the forecast's worth
   before the spread), the mean spread paid, V by day, the result with fills at 300, 400, 500, 700, 1,000 and 1,500
   ms, the result with the signal threshold at 0.5, 1.5 and 2 times the spread, the result on the judged days that
   also reach 80% coverage, without the three days with the most trades, and on days when BTC's daily range is above
   and below its median, the same trade rule on the baseline model, the cross-coin placebo (ETH traded on the forecast
   made for BTC, SOL on ETH's and BTC on SOL's, each rescaled by the traded coin's s_coin), the realised 10-second
   volatility of the Lighter mid at usable against
   non-usable seconds, the share of usable seconds by coin and day with the reasons for the rest, the share of usable
   seconds whose Binance row has st - exch above 1,000 ms by day and hour, and a run the
   account could follow (10 USD a bet, the realised count of orders a minute against the limit). COST BY CLOCK: for
   each coin the mean Lighter spread and the mean absolute 400 ms move of the Lighter mid in seconds 0 to 10 after
   every five-minute mark against seconds 20 to 50 of the same minute, and the same for 21:00 to 22:00 UTC and for
   Saturday and Sunday against the rest (the kill line of the concept report is a ratio under 1.05). THE DELAY BY FEE
   CLASS: for prints of type "trade", the move of the Lighter mid from the state FILL_DELAY_MS before the print's
   receipt to the state at its receipt, signed by the taker's side, for prints with no tfee, with tfee 0 and with a
   positive tfee (what a taker loses before its fill, by the class of account; the venue omits tfee on many prints,
   most likely when the fee is zero, which is not confirmed in its documentation).

9. THE SYNTHETIC DRY RUN (the positive control, before the second signature). The command dry-run builds a synthetic
   tape: seeded random-walk mids, spreads and sizes for both venues laid on the real pattern of present and missing
   rows of days before READ_FIRST_DATE, repeated to the length of the read span, with synthetic prints and one planted
   feature whose true R2 at 10 seconds is 1%. With the seed fixed in the dry-run code, the whole pipeline must recover
   the planted fit against its own shift null and must find no fit when the planted link is removed. It must refuse
   to read a real tape folder, and it reports its run time and peak memory under the image's memory cap. It reads no
   real price.

10. WHAT IS NOT DONE. No parameter (features, clips, windows, penalties, threshold, delays, gaps) is tuned. No other
    horizon, coin or model is judged. No maker order, no other venue as a trading venue, no deeper book. No fit, no
    forecast and no return is computed on any real tape row before the registered run. The ledger gets 3 trials for
    this id (the total becomes 4,517 when it is the next entry after the pilot P1 lock, 4,514).

11. AFTER THIS READ. The judged span is read once and is then spent for this idea. A pass does not make the rule
    validated: it supports a decision under the tier 2 plan, the fill probe and a forward paper record. A fail or an
    INCONCLUSIVE verdict ends it on this span. No outcome starts a new search on these days.

PREDICTION (registered before any run, also the constant PREDICTION below): "Registered 2026-11-15 by the lead before
any day of the read span existed: at least one of the three trials passes with probability about 0.07 (an independent
reviewer of the first draft said 0.04). The fit gate holds at 5 or 10 seconds with probability about 0.6 (some
predictability of the next seconds is likely real) and at 30 seconds with about 0.35. The mean net return per trade is
above zero in at least one trial with probability about 0.15. The most likely failure is clause (a), (b) or (c): a
forecast that is real and smaller than the spread, so that few signals clear it and those that do lose the delay."
"""

from __future__ import annotations

import datetime as dt
import functools
import hashlib
from pathlib import Path

LEDGER_ID = "horizon-f1"

PREDICTION = (
    "Registered 2026-11-15 by the lead before any day of the read span existed: at least one of the three trials "
    "passes with probability about 0.07 (an independent reviewer of the first draft said 0.04). The fit gate holds at "
    "5 or 10 seconds with probability about 0.6 (some predictability of the next seconds is likely real) and at 30 "
    "seconds with about 0.35. The mean net return per trade is above zero in at least one trial with probability "
    "about 0.15. The most likely failure is clause (a), (b) or (c): a forecast that is real and smaller than the "
    "spread, so that few signals clear it and those that do lose the delay."
)

COINS = ("BTC", "ETH", "SOL")
STREAMS = ("lighter-100ms", "binance-100ms", "lighter-trades")
HORIZONS_S = (5, 10, 30)  # the judged horizons, one trial each
DESCRIPTIVE_HORIZONS_S = (1, 2, 60)
TRIAL_IDS = tuple(f"F-{h}" for h in HORIZONS_S)
TRIALS = len(TRIAL_IDS)

TICK_MS = 100
SECOND_MS = 1_000
HOUR_S = 3_600
DAY_S = 86_400
DAY_MS = 86_400_000


def _ms(day: dt.date) -> int:
    return int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC).timestamp() * 1000)


JUDGE_FIRST_DATE = dt.date(2026, 11, 29)
JUDGE_LAST_DATE = dt.date(2026, 12, 26)
JUDGE_DAYS = (JUDGE_LAST_DATE - JUDGE_FIRST_DATE).days + 1
TRAIN_DAYS = 7
READ_FIRST_DATE = JUDGE_FIRST_DATE - dt.timedelta(days=TRAIN_DAYS)  # nothing dated earlier is ever read by the run
HARD_LAST_DATE = JUDGE_LAST_DATE  # nothing dated later is ever read
READ_START_MS = _ms(READ_FIRST_DATE)
JUDGE_START_MS = _ms(JUDGE_FIRST_DATE)
HARD_END_MS = _ms(HARD_LAST_DATE) + DAY_MS  # exclusive end of the readable span
PRE_SPAN_DAYS = 5  # full days of the 100 ms streams measured (return-free) before the first signature

STALE_ROW_MS = 2_000
CARRY_MS = 200
GAP_LINE_LOOKBACK_MS = 30_000
DAY_MIN_USABLE = 0.80
TRAIN_MIN_DAYS = 3

RET_WINDOWS_MS = (100, 500, 1_000, 5_000, 30_000)
OFI_WINDOWS_MS = (1_000, 5_000, 30_000)
OFI_MIN_ROWS = 0.90
FLOW_WINDOWS_MS = (1_000, 5_000, 30_000)
LIQ_WINDOW_MS = 30_000
GAP_WINDOW_S = 300
GAP_MIN_POINTS = 150
RET_CLIP = 50.0
SPREAD_CLIP = 50.0
GAP_CLIP = 50.0
OFI_CLIP = 10.0
LIGHTER_FEATURES = 14
BINANCE_FEATURES = 11
FEATURES = LIGHTER_FEATURES + BINANCE_FEATURES

SCALED_CLIP = 5.0
MIN_NONZERO_ROWS = 1_000
MIN_COIN_ROWS = 10_000
PENALTY_GRID = (0.0001, 0.001, 0.01, 0.1, 1.0)

VENUE_HOLD_MS = 300
LATENCY_P90_MS = 129  # recv - exch over the frames current at a tick, Lighter, six days to 2026-11-20 (rule 1)
FILL_DELAY_MS = 600  # VENUE_HOLD_MS + 2 x LATENCY_P90_MS, raised to a multiple of 100 ms, at least 500
LATE_FILL_MS = FILL_DELAY_MS + 500
FILL_SEARCH_MS = 2_000

FIT_NULL_DRAWS = 200
NULL_SEED = 20_261_200
SHIFT_MIN_S = 600
SHIFT_MAX_S = 21_600
FIT_ALPHA = 0.05

BET_USD = 10.0
ENTRY_GAP_S = 9
HOUR_BLOCK_S = 120

BOOT_RESAMPLES = 10_000
BOOT_SEED = 20_261_201
TRIAL_ALPHA = 0.05 / TRIALS
PASS_MIN_MEAN_BPS = 0.2
MIN_TRADES = 640
MIN_DAYS = 20
MIN_USABLE_SECONDS = int(MIN_DAYS * DAY_S * len(COINS) * DAY_MIN_USABLE)
MAX_LOST_SHARE = 0.10
LATE_MIN_MEAN_BPS = PASS_MIN_MEAN_BPS / 2

__all__ = ["COINS", "HORIZONS_S", "LEDGER_ID", "PREDICTION", "STREAMS", "TRIALS", "TRIAL_IDS"]


def _expected_fill_delay(latency_p90_ms: int) -> int:
    """Rule 6: VENUE_HOLD_MS + 2 x p90, raised to a multiple of 100 ms, at least 500."""
    raw = VENUE_HOLD_MS + 2 * latency_p90_ms
    return max(500, -(-raw // 100) * 100)


if _expected_fill_delay(LATENCY_P90_MS) != FILL_DELAY_MS:
    raise AssertionError("FILL_DELAY_MS does not follow from LATENCY_P90_MS by the formula of rule 6")


@functools.lru_cache(maxsize=1)
def spec_digest() -> str:
    """sha256 over the bytes of this file: what the owner signs first."""
    return hashlib.sha256(Path(__file__).resolve().read_bytes()).hexdigest()


@functools.lru_cache(maxsize=1)
def lock_digest() -> str:
    """sha256 over the bytes of every horizon/f1/*.py file, sorted by name (this file included)."""
    h = hashlib.sha256()
    for path in sorted(Path(__file__).resolve().parent.glob("*.py"), key=lambda p: p.name):
        h.update(path.name.encode() + b"\0")
        h.update(path.read_bytes())
        h.update(b"\0")
    return h.hexdigest()
