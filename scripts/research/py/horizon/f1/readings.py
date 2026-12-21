"""HORIZON F1 READINGS: every place where the code decides something the text of lock.py leaves open.

lock.py is the specification and is never edited. This module is covered by lock_digest(), so the owner's second
signature covers every reading below. THE RULE OF READING: the most literal reading of the text is taken. Where the
text does not decide, the reading that is worse for the result of a trade is taken, and where no trade is touched (a
descriptive number) the simplest reading consistent with the return-free measurement of rule 1 (horizon/
f1_stream_measure.py, whose numbers the signed text carries). Each reading names its rule and the phrase it reads.
Code refers to a reading by its id (R1.3, R6.5, ...). A reading marked [RESULT] can move a judged number.

RULE 1, DATA AND STATES

R1.1 "hourly gzip JSON Lines files ... in parts (-HH, -HH.part2, ...)". A file belongs to a stream when its name is
     <stream>-<HH>.jsonl.gz or <stream>-<HH>.part<N>.jsonl.gz, HH two digits 00 to 23, N a decimal number. A name
     without a part suffix is part 1. Files are read in the order (day folder, hour, part number, name), lines in
     file order. Any other name (.tmp, .crashed-*, .failed-*, another stream) is never opened.
R1.2 "nothing dated before READ_FIRST_DATE or after HARD_LAST_DATE is ever read". Only the day folders
     READ_FIRST_DATE to HARD_LAST_DATE are opened. A row is placed by its own t. The recorder files a quote row by
     its own t (src/lib/tape-recorder/file-sink.ts), so a quote row whose t lies outside the UTC day of its folder is
     not expected: such a row is dropped and counted, and the count is in the result (a dropped row is a missing row,
     which never helps a trade). The recorder files a PRINT by its receipt recv (recorder.ts), so a print received
     after midnight with an exchange time in the last seconds of the day before lies in the next day's folder. A
     folder therefore keeps the prints whose t lies in [its day start - 30 s, its day end), 30 s being the longest
     look-back of a print feature, and the folder of READ_FIRST_DATE keeps [its day start, its day end) only.
     Folders do not overlap in recv, so no print is counted twice. Any other print is dropped and counted.
R1.3 A blank line is skipped. A line that parses to something other than a JSON object is skipped and counted. A line
     that does not parse ends its file (R1.7). A row whose coin is not one of COINS claims nothing. A quote row claims
     a tick when its t and its st are integers (not booleans) and t is divisible by TICK_MS, as in the measurement of
     rule 1. A quote row of one of COINS with any other t or st claims nothing and is counted.
R1.4 "A quote row is PRESENT only when ok is true, bid, ask, bidSz and askSz are positive finite numbers with bid <
     ask, and st - recv is at most STALE_ROW_MS". ok must be the JSON value true. The four numbers must be JSON
     numbers (not booleans, not strings), finite and above zero. st and recv must be integers. The difference
     st - recv is signed, so a negative difference passes. exch is not part of the test: a present row with no
     integer exch is present, and by R6.3 it cannot fill an order.
R1.5 "Of two rows of one stream, coin and tick the first in read order is used and the tick is counted as a
     duplicate". The first row that claims the tick (R1.3) is used even when it is not present and a later one is.
     Prints are never deduplicated (the sentence speaks of ticks, and a print has none).
R1.6 "THE STATE of venue v at time u is the present row of v with the largest tick in [u - CARRY_MS, u]". Both ends
     are inclusive, so for u on the grid the candidates are the ticks u, u - 100 and u - 200. Every u the code asks
     for is on the grid. A candidate tick before READ_START_MS does not exist.
R1.7 A published file that cannot be read to its end (a gzip error, or a line that does not parse) gives the lines
     before the error. tape-manifest records its row count as the non-blank lines it could parse and flags the file,
     the run reads the same lines and the result lists the file.
R1.8 All prices, sizes and derived numbers are float64, all times int64 milliseconds. Logarithms are natural.
R1.9 The gaps file the run reads is scripts/research/py/records/horizon_f1_gaps.jsonl (copied by tape-manifest), never
     the recorder's live file.
R1.10 "every file it reads matches the tape manifest and the hash log" and "no file of the three streams exists in a
     read-span day folder without a manifest line". tape-manifest lists every name in a read-span day folder that
     starts with one of the three stream names followed by "-", published or not (.tmp, .crashed-*, .failed-*), with
     a flag saying whether R1.1 reads it. The run stops before any statistic when: a name of that kind is in a folder
     and not in the manifest, a manifest file that R1.1 reads is missing, or its bytes, sha256 or row count differ,
     a file that R1.1 reads has no line in the hash log, its bytes or sha256 differ from its hash-log line, the
     hash log holds two lines for one name that disagree, or the hash log names a file of a read-span day that has
     no manifest line (a file that was published and logged and has gone since: the hash job logs exactly the
     published names R1.1 reads). The span readers hash a file's bytes and parse those same bytes.
R1.11 "written or printed any statistic of the read span": a statistic is any number derived from rows of the read
     span, counts included. Until every guard has passed and the result file is written, the run prints file names,
     stage names and elapsed time only. A failed run prints the kind of its error and where it arose, never its
     message, and a guard message names a file and never a count.
R1.12 The row counts of the manifest are compared after the ingest and before any fit: the ingest turns each day into
     features in the run's work folder, and no number of it reaches the output before the comparison has passed. A
     difference stops the run there.
R1.13 [COST] [RESULT] A run takes days and can be interrupted (the recording server restarts itself for upgrades).
     It keeps what it has finished in its work folder: the features of the days once the row counts have passed (a
     marker file), and the numbers of every finished null draw (R5.7). A new start of the same command on the same
     work folder checks both anchors, the code digest, the manifest and the hash log again, continues from there and
     computes nothing a second time. A work folder belongs to one code and one tape: its first start writes an
     identity (lock_digest, spec_digest, the sha256 of every file read, of the gap lines and of the manifest, the
     draws and the days), and a start whose identity differs in anything is refused, so an amended code never
     continues an older code's work. An ingest that stopped before its marker starts again from the first day on a
     cleared folder. Every start, with its time, git head and code digest, is written to an attempts log before the
     pipeline is entered, and the result lists the starts and says "resumed" when there was more than one. No number
     depends on where a run was interrupted, so a resumed run is the same run. THE WORK FOLDER holds numbers of the
     read span before the result exists (features, the day notes with their descriptive sums, the fee-class moves,
     the null draws). They are working files of the run, not "written" in the sense of rule 10, and nobody opens
     them before the result file exists. A run that stops after its ingest is an attempt of the first real run: it
     is continued, or after an amendment the owner signs run again in a new work folder, the old one being kept.

RULE 2, DECISION TIMES

R2.1 [RESULT] "its st is the DECISION INSTANT, at most 50 ms after t". The text lists the needs of a usable second
     and st - t is not one of them: the recorder writes a row sampled more than 50 ms late as not ok, so the phrase
     describes a present row. The code tests nothing about st - t. The report counts the usable seconds whose row has
     st - t above 50 ms or below zero (expected: none).
R2.2 "the Binance state at t" is chosen by tick alone (R1.6). Its st may be later than the Lighter row's st.
R2.3 "every feature of rule 3" means all 25 features, for the baseline model too (rule 4: "the same rows").
R2.4 "on READ_FIRST_DATE nothing earlier is read and a feature whose window starts before it is undefined". A
     feature over a window w is undefined at t when t - w is before READ_START_MS. That makes flow and liq undefined
     for the first 30 s of READ_FIRST_DATE and gap for its first 300 s, although they would otherwise have a value.
R2.5 "a line of the gaps file with venue 'lighter' or 'tape', a coin that is null or this coin, and no stream or the
     stream 'lighter-trades' overlaps [t - 30 s, t]". A missing key counts as null. from and to must be JSON numbers
     in milliseconds with from <= to, any other line is ignored and counted. The line overlaps when from <= t and
     to >= t - GAP_LINE_LOOKBACK_MS, both inclusive. A gap line of venue "binance", or of a 100 ms stream, never
     makes a second unusable by this test (its rows are missing by themselves).
R2.6 "at least DAY_MIN_USABLE = 80% of its 86,400 decision seconds are usable" is the integer test
     5 x usable >= 4 x 86,400, per coin. A usable second needs no defined target.
R2.7 The usable seconds of clause (x) are counted over the judged days with a model, the three coins, by the usable
     flag alone.

RULE 3, FEATURES

R3.1 FEATURE_NAMES fixes the order of the 25 columns: the 14 Lighter features, then the 11 Binance features.
R3.2 At a usable second the Lighter state at t is the row with tick t itself. The Binance features use the Binance
     state at t. ret(v, w) uses the state of v at t - w (R1.6).
R3.3 "take the present rows of v with tick in (t - w, t] in tick order, preceded by the state of v at t - w". The
     pairs are consecutive members of that sequence, whatever number of missing ticks lies between them. D is the
     mean of bidSz + askSz over the present rows of (t - w, t] only (the preceding state is not in D). The sum of e
     is divided by D and then clipped. "at least OFI_MIN_ROWS = 90% of the w / 100 ticks" is the integer test
     10 x rows >= 9 x (w / 100).
R3.4 "the coin's prints with exchange time in [t - w, t)" and "recv at or before the decision instant": both must
     hold, the first on the print's t, the second as recv <= st of the Lighter row at t. flow counts prints of every
     type, liq the prints whose type is exactly "liquidation". A print counts only when t and recv are integers,
     usd is a positive finite number and buy is the JSON value true or false. Any other print is ignored and counted.
R3.5 "gap = g(t) minus the mean of g(u) over the whole seconds u in [t - 300 s, t - 1 s] at which both states are
     defined". g(u) uses the two states at u (R1.6). The mean is over the seconds that have both, t itself excluded.
     The clip is applied to the difference.
R3.6 The spread feature is clipped to [0, SPREAD_CLIP]. The cost c_t of rule 6 is the same number unclipped, from the
     Lighter row at t.
R3.7 The 14 Lighter features of a second are defined only when its Lighter row at tick t is present: the print
     features need the decision instant, which is that row's st, and the other Lighter features use that row as the
     state at t (R3.2). The 11 Binance features need the Binance state at t. The gap feature reads both venues by
     their states with carry at every second, t included (R3.5). This matters only where a second is not usable,
     that is under the Binance-only null of rule 5, whose three conditions are read with these definitions.
R3.8 Window sums over ticks are taken by numpy over the window's own values, and sums over prints from running sums
     in float64. A print feature is exactly 0 when the count of its prints is zero, never by a comparison of float
     sums.

RULE 4, TARGET AND FIT

R4.1 "defined when the Lighter rows with exactly those two ticks are present and both ticks lie in the same UTC day
     as t". No carry. A tick lies in the day of t when it is below the start of the next UTC day.
R4.2 [RESULT] "a feature whose standard deviation is zero". A floating-point deviation of a constant column need not
     be exactly zero, so the test is exact: the column is constant when its largest and smallest value over the
     coin's rows of the set are equal. "s_coin of zero" is the same test on y_h. "nonzero on fewer than
     MIN_NONZERO_ROWS" counts the rows where the feature of rule 3 (after its own clip) is not 0.0.
R4.3 The zeroed features, the means, the deviations and s_coin belong to one fit: the first-stage fit of the k rule
     has its own, the final fit has its own.
R4.4 [RESULT] The k rule. The first stage uses the kept training days without the last one. A coin left out of the
     first-stage fit (fewer than MIN_COIN_ROWS rows there, or constant y_h) has no first-stage scaling, so its rows
     of the last kept training day are not in the validation sum. When the validation sum has no row at all, every k
     ties and the smallest k is taken ("the smaller k on a tie"). A tie is exact equality of two float64 sums.
R4.5 "sum (y* - a - x'b)^2 + k N |b|^2 ... one pooled intercept a that is not penalised". The equations are
     [1 X]'[1 X] with k N added to the 25 feature diagonals and nothing to the intercept's, N the number of pooled
     rows of that fit. One matrix [1 X]'[1 X] and one vector [1 X]'y* are built per fit and each k is solved from
     them with numpy.linalg.solve.
R4.6 [RESULT] "a coin left out of the final fit has no forecast and no trade on day d". Its seconds of day d are
     also outside the sums of R2 (rule 5), because y* needs the s_coin of the day's training rows, which it does not
     have. This is not expected to occur (a day with a model has three kept training days of at least 69,120 usable
     seconds a coin). The report counts such seconds, and any above zero is named beside the verdict.
R4.7 The descriptive horizons (1, 2, 60) are fitted by the same procedure. They have no trade.
R4.8 Sums run in a fixed order (the fit pools rows coin, then day, then second; the R2 sums run day, then coin,
     then second) with a single-threaded BLAS: run.py sets
     OPENBLAS_NUM_THREADS, OMP_NUM_THREADS and MKL_NUM_THREADS to 1 above its imports, and the command run refuses
     to start when numpy was loaded earlier without them. So a rerun gives the same bits on the same image.
R4.9 [RESULT] THE FORECAST TRANSFORM. A row's features are centred and divided with a fit's means and deviations,
     then each scaled feature is clipped to [-SCALED_CLIP, SCALED_CLIP], then the features zeroed in that fit are set
     to 0. "clipped to [-5, 5]" in the forecast sentence speaks of x: the forecast f_h itself is never clipped. The
     validation rows of the k rule get this transform with the first-stage fit's numbers, and their y* is y_h divided
     by the first-stage s_coin. The training rows of a fit get the same transform with that fit's own numbers.

RULE 5, THE FIT GATE

R5.1 "over the usable decision seconds with a defined target of all judged days with a model and all three coins":
     pooled sums, one R2 per horizon, no average over coins or days (R4.6 for a coin without a forecast).
R5.2 "size = the number of days of the read span" is 35, one offset per date from READ_FIRST_DATE in date order,
     training days included: the rotation is applied to every day, so training rows are rotated too.
R5.3 Under a draw, a second of any day counts when its rotated usable flag is true and its real target is defined.
     Kept training days, days with a model, targets, spreads and prices stay real. Scaling, zeroed features, s_coin
     and k are recomputed on the rotated rows ("the whole procedure of rule 4 is rerun").
R5.4 "at or above" is >=. p = (1 + count) / (FIT_NULL_DRAWS + 1). A draw whose statistic is not a number counts as
     at or above.
R5.5 The Binance-only null uses the same offsets (NULL_SEED + j). A second counts by the three conditions the text
     names and no other: the 14 real Lighter features defined at t, the 11 Binance features defined at t - offset,
     the real target defined. The gaps-file test of rule 2 is not among them and is not applied. Kept training days
     and days with a model stay real. The statistic of a draw is R2 of the full model minus R2 of the baseline model,
     both fitted and scored on that draw's rows. The real value this null is compared with is the same statistic by
     the same counting rule with every offset zero, so both sit on one kind of row set. It is reported beside the
     increment on the usable seconds, which is the increment rule 5 names.
R5.6 Both nulls are run at all six horizons (rule 8 reports the shift-null positions "for every horizon including
     1, 2 and 60 seconds"). The positions of the baseline R2 and of the increment under the full null come from the
     same draws as the gate.
R5.7 A draw depends on its own number j alone. Draws may be computed in any order and in separate processes, and
     the result is the same.

RULE 6, THE TRADE RULE

R6.1 "f_h(t) > c_t" and "f_h(t) < -c_t" are strict. A signal that is not an entry order is dropped, never queued.
R6.2 [RESULT] "the coin has no open position": an order may be sent at decision second t when t is at or after the
     time the coin became free (R6.8). "at least ENTRY_GAP_S = 9 seconds have passed since the coin's previous entry
     order": orders are sent at the decision instant, so the test is st(t) - st(t_prev) >= 9,000 ms, st the sampling
     time of the Lighter row at each decision second, a LOST order included. "at most 3,480
     seconds into its clock hour": (t mod 3,600 s) <= 3,480 s, inclusive. Each trial is simulated on its own, and a
     coin's free time and t_prev carry across midnight.
R6.3 [RESULT] "A Lighter row can fill the order only when it is present and its exch is at least that time": present,
     exch an integer and exch >= s + VENUE_HOLD_MS + LATENCY_P90_MS (inclusive). For an entry s is the st of the
     Lighter row at t. For an exit s is the tick time E + 1,000 h.
R6.4 [RESULT] The four cases, T the fill tick. (i) the row with tick exactly T can fill. (ii) else the first row
     that can fill with tick in (T, T + FILL_SEARCH_MS]: MOVED. (iii) else the first row that can fill with a later
     tick in the UTC day of T: FALLBACK. (iv) else an entry is LOST and an exit fills from the earlier row alone. The
     earlier row is the last present row with tick in [t, T) for an entry and in [E, T) for an exit, T itself
     excluded, able to fill or not. An exit always has one (the row at E).
R6.5 [RESULT] FALLBACK order: each of the two rows gives its price (R6.6), each price is then moved against the trade
     by that row's own unclipped spread, and the worse of the two moved prices is the fill. In (iv) the one row is
     treated the same way ("as in (iii)").
R6.6 [RESULT] The size rule, per candidate row and before any comparison: the touched side is the ask for a buy and
     the bid for a sell, and it is "worth less than BET_USD" when size x touched price < 10 (strict). The row's price
     is then mid x (1 + rt100 / 20,000) for a buy and mid x (1 - rt100 / 20,000) for a sell when rt100 is a finite
     number at or above zero, and otherwise the touched price moved against the trade by the row's unclipped spread.
R6.7 "the worse price for the trade" is the higher price for a buy and the lower for a sell. The spread by which
     R6.5 and R6.6 move a price is the row's spread without the clip of rule 3 (the text marks only c_t as
     unclipped. Above 50 bps the unclipped spread is the worse one for the trade, so it is taken).
R6.8 "The coin is free again at T_x, or at the tick of the later row when a MOVED or FALLBACK exit had one". An exit
     under (iv) frees the coin at T_x. From the decision second of an entry order to that time the coin has an open
     position. After a LOST order the coin is free at its decision second.
R6.9 "A trade whose exit ends after the first whole hour following t": the tick at which the coin becomes free
     (R6.8) is strictly above the start of the next clock hour after t.
R6.10 A trade belongs to the UTC day of its decision second t. An exit whose fill tick lies in the next UTC day uses
      that day's rows when the day is inside the read span. After HARD_LAST_DATE no row exists, so such an exit
      falls to case (iv).
R6.11 "For a run with another fill delay D": T_e = t + D, T_x = E + 1,000 h + D, the earliest match is
      s + D - (FILL_DELAY_MS - VENUE_HOLD_MS - LATENCY_P90_MS). FILL_SEARCH_MS, ENTRY_GAP_S and HOUR_BLOCK_S are
      unchanged, and so are the forecasts and c_t.
R6.12 A sell price that R6.5 or R6.6 would put at zero or below (an unclipped spread of 10,000 bps or more, or an
      rt100 of 20,000 bps or more: a book with nothing near its mid) is no price, and its logarithm would stop the
      run. Such a sell is priced at SELL_PRICE_FLOOR x the row's mid, a loss of about 92,000 bps on the trade. A
      positive price is kept as the formula gives it, even below the floor. Either way the trade is a near-total
      loss, so the choice cannot help a trial.

RULE 7, CLAUSES

R7.1 n of clause (b) is the number of judged days with a model. The bootstrap bound is the percentile bound
     numpy.quantile(V[idx].mean(axis=1), TRIAL_ALPHA, method="linear"), idx as the text gives it. The generator
     draws once for each of the three trials, in TRIAL_IDS order, whatever the trial's n, trades or verdict, so the
     draws never depend on an outcome. No descriptive number draws from it.
R7.2 A mean over no trade, and a bound that is not a number, fail their clause. Clause (y) with no entry order holds
     (no order was lost), and the trial then fails clause (c).
R7.3 The bootstrap draw of rule 7 for a trial with fewer than two days, rng.integers(0, 1, ...), takes no random
     bits from numpy's generator (the range holds one value), so the stream of the next trial does not depend on
     whether that draw was made. The code makes it all the same, as the text says.
R7.4 "when its mean net return over all trades is at or below zero it counts as a fail for closing the route". An
     INCONCLUSIVE trial without a trade has no mean: it is read as at or below zero and counts as a fail for closing
     the route (a rule that never fires has no use, as the text says of clause (c)). The route is closed when each
     of the three trials is a FAIL or counts as one.
R7.5 [RESULT] The bars of clauses (a) and (e) are compared with the mean as numpy.mean gives it in float64, with no
     tolerance. A mean that equals the bar on paper can fall one unit in the last place below it and fail.

RULE 8, REPORTED AND NOT JUDGED (definitions the text does not give, none of them touches a verdict)

R8.1 "the result" of a descriptive run is its counts (signals, entry orders, lost, MOVED, FALLBACK, CROSSED, trades),
     the mean net return per trade and the mean of V. No bound is computed for it. The mean of V of a subset of days
     is taken over that subset's days only. "by day" is a summary of the trades decided on each day.
R8.2 "fills at 300, 400, 500, 700, 1,000 and 1,500 ms" are runs of R6.11. A run with D below VENUE_HOLD_MS +
     LATENCY_P90_MS is labelled "earlier than the venue allows". "the signal threshold at 0.5, 1.5 and 2 times the
     spread" replaces c_t by m x c_t in R6.1.
R8.3 "the judged days that also reach 80% coverage" are the judged days with a model that are kept training days by
     rule 2. "without the three days with the most trades": days ordered by trades (most first), then by date
     (earliest first), the first three removed.
R8.4 "BTC's daily range" of a judged day is 10,000 x ln(highest / lowest) of the Lighter BTC mid over the day's
     present rows. A day is "above" when its range is strictly above the median over the judged days with a model,
     and "below" otherwise.
R8.5 The cross-coin placebo trades coin X on the standardised forecast of its source coin S (ETH on BTC's, SOL on
     ETH's, BTC on SOL's) times the s_coin of X, at the seconds usable for both coins on days when both have a
     forecast, with X's own c_t, rows and fills.
R8.6 "the gross return at the mid price" of a trade is its return with every fill row's mid in place of its price.
     "the mean spread paid" is the mean of gross minus net.
R8.7 "the realised 10-second volatility": the mean of |10,000 x ln(mid(t + 10 s) / mid(t))| over the whole seconds of
     the judged days whose Lighter rows at both ticks are present (no carry), usable against not usable, by coin.
R8.8 "a run the account could follow": the judged run already bets 10 USD, so the report gives, per trial, the
     largest number of orders (entries and exits, by sending time) in any calendar minute against 60.
R8.9 COST BY CLOCK is taken over the whole seconds of the 28 judged days whose Lighter row is present: the unclipped
     spread, and |10,000 x ln(mid(t + 400 ms) / mid(t))| when the row at t + 400 ms is present too.
R8.10 THE DELAY BY FEE CLASS, over the prints of type "trade" of the 28 judged days' folders (R1.2): u is the
      largest tick at or below the print's recv, the move is 10,000 x ln(mid of the Lighter state at u / mid of the
      state at u - FILL_DELAY_MS), signed plus for a taker buy. Classes: no tfee (key missing or null), tfee equal
      to zero, tfee above zero. Mean, median and count by coin and class.
R8.11 "the forecast's standard deviation in bps against the spread": per horizon and coin, over the seconds with a
      forecast of the judged days with a model, the standard deviation of the full model's forecast in bps (around
      its own mean, n in the divisor), the mean spread c_t of rule 6 at the same seconds, and their ratio.

RULE 9, THE SYNTHETIC DRY RUN

R9.1 "the real pattern of present and missing rows of days before READ_FIRST_DATE": the command pattern reads the
     seven days PATTERN_DAYS of the real tape through a reader of data.py that is separate from the span reader and
     refuses every date on or after READ_FIRST_DATE. That reader returns, per stream, coin and tick, whether a row
     was present and the offsets st - t, exch - t and recv - t, per print its time, recv, type and whether it has a
     tfee, and the gap lines. Prices and sizes are used inside the reader for the present test alone and are not
     returned, stored or printed. No return is computed. The span reader has no mode that relaxes its guard.
R9.2 "repeated to the length of the read span": the seven pattern days in date order, five times, dated
     READ_FIRST_DATE to HARD_LAST_DATE, so the span guard of data.py runs unchanged on the synthetic tape.
R9.3 "It must refuse to read a real tape folder": the dry run takes no tape argument. It creates a new folder for its
     synthetic tape under its output folder (stopping when that exists), and its span reader opens only files whose
     sha256 equals the list the generator wrote in the same process. The one file it reads that another process
     wrote is the pattern file, whose sha256 goes into the dry-run report and whose fields are checked to hold no
     price and no size. The run command has no synthetic mode, so the anchors and the manifest are skipped only on a
     path that cannot reach the tape. No marker file is trusted.
R9.4 THE PLANTED LINK. The planted feature is the Lighter imbalance l_imb. The generator draws z(t) for every whole
     second and coin, independent of everything else, and sets the sizes of the Lighter row at tick t so that its
     imb is z(t). The Lighter mid then takes the planted jump of beta x z(t) bps at tick t + FILL_DELAY_MS + 100, the
     first tick of every target window that starts at t. The jumps of earlier seconds lie before t, and the jumps of
     later seconds are independent of everything known at t, so the generator's exact conditional mean of y_h(t)
     given what a correct pipeline sees at t is beta x z(t) at every horizon (z(t) also drives the anchor jump of
     R9.5, which lies before every correct target window of second t). beta (synth.beta_bps) is set so that
     beta^2 var(z) is 1% of the variance of y_10 with every jump of R9.5 counted. "true R2" is therefore defined on
     the pipeline's own feature value and on the target of rule 4.
R9.5 THE TRAPS, three factors a correct pipeline cannot use, each in both tapes, independent of z and of each other
     except the anchor. Each is built so that a known kind of error lifts the R2 at 10 s above the oracle.
     THE CANARY c(t) adds a jump of 1.5 x beta x c(t) at tick t + FILL_DELAY_MS + 200 and is written only where a
     correct pipeline may not look at second t: in the sizes of the Lighter and Binance rows at tick t + 100, and in
     a print with exchange time before t and recv after the decision instant. A pipeline that takes the row after t
     as the book at t, or counts a print received after the decision instant, gains R2 above the oracle; a swap of
     the planted row for the canary's gives about 2.25 times the oracle, the jump being 1.5 times as large.
     THE LOOK FACTOR q(t) adds a jump of beta x q(t) at tick t + 100 and another at tick t + FILL_DELAY_MS + 100. A
     correct pipeline sees neither before its decision, and both lie before the target windows of later seconds. A
     feature that reads a mid from after t (at t + 100 to t + FILL_DELAY_MS) sees the first and predicts the second:
     without the link a 100 ms return read one tick late reaches about 1% R2 (20 times DRY_R2_ABOVE), a 500 ms
     return read 200 ms late about 0.3% and a 1 s return read 600 ms late about 0.2% (diluted by the other ticks
     of their windows), each above the band.
     THE ANCHOR adds a jump of beta x z(t) / 2 at tick t + 300, before the fill tick. A target measured from the
     state at t in place of t + FILL_DELAY_MS holds it, so z(t) predicts that target about twice as well.
     WHAT IT DOES NOT CATCH: a size written into one row cancels out of the order-flow term (it enters once as the
     next row and once as the previous row), so an order-flow window that ends at t + 200 or later gains nothing from
     the canary's rows; one that ends at t + 100 gains half the canary. A mid read after t + FILL_DELAY_MS is caught
     by the planted jump itself, which then shows in a return feature and lifts R2 far above the oracle.
R9.6 [COST] "the whole pipeline must recover the planted fit against its own shift null and must find no fit when the
     planted link is removed": two complete runs of the run command's pipeline (six horizons, both nulls, the trade
     rule and the report), one with the link and one with beta zero (the three traps of R9.5 stay). THE ORACLE of a
     horizon is the R2 of rule 5 with the forecast beta x z(t) on the same seconds with the same s_coin. PASS needs all
     of: with the link, the fit gate holds at 10 seconds, the R2 at 10 seconds is at least the oracle minus
     max(DRY_R2_SLACK_ABS, DRY_R2_SLACK_REL x oracle) and at most the oracle plus DRY_R2_ABOVE, and the mean gross
     return at the mid of trial F-10 is above zero. Without the link, the fit gate does not hold at 10 seconds and
     the R2 is at most DRY_R2_ABOVE at each of the six horizons. Gates that hold without the link at another horizon
     are reported (one in twenty is expected by chance at each). Decided before any dry run: when the ONLY failing
     check is the gate without the link at 10 seconds, and every R2 without the link is at most DRY_R2_ABOVE, that
     is the one-in-twenty chance of a correct pipeline. The dry run is then repeated once, with the generator seed
     SEED + 1 (synth.SEEDS), both results are reported, and the repeat decides. Any other failure is a defect to be
     found and fixed in the code, followed by a new dry run of the new code.
R9.7 A dry run with fewer null draws than FIT_NULL_DRAWS is a smoke run of the wiring: its result says "registered":
     false, and it is not the dry run of rule 9. The command run has no such option. After the oracle of a run is
     computed, or when the run stops on an error, the dry run deletes that run's synthetic tape and feature store
     (several GB; a container that is killed cannot, and the wrapper removes them when it next reports),
     and keeps its notes, null draws and oracle files.
"""

from __future__ import annotations

import datetime as dt

from horizon.f1 import lock

__all__ = [
    "BINANCE_FEATURE_NAMES",
    "DESCRIPTIVE_FILL_DELAYS_MS",
    "DRY_R2_ABOVE",
    "DRY_R2_SLACK_ABS",
    "DRY_R2_SLACK_REL",
    "EARLIEST_MATCH_MS",
    "FEATURE_NAMES",
    "LIGHTER_FEATURE_NAMES",
    "NULL_HORIZONS_S",
    "PATTERN_DAYS",
    "PLACEBO_SOURCE",
    "PLANTED_FEATURE",
    "PLANTED_HORIZON_S",
    "PLANTED_R2",
    "SELL_PRICE_FLOOR",
    "SPAN_DAYS",
    "THRESHOLD_MULTIPLES",
]

# R3.1: the column order of the design matrix.
LIGHTER_FEATURE_NAMES = (
    "l_imb",
    "l_spread",
    *(f"l_ret_{w}" for w in lock.RET_WINDOWS_MS),
    *(f"l_ofi_{w}" for w in lock.OFI_WINDOWS_MS),
    *(f"l_flow_{w}" for w in lock.FLOW_WINDOWS_MS),
    "l_liq",
)
BINANCE_FEATURE_NAMES = (
    "b_imb",
    "b_spread",
    *(f"b_ret_{w}" for w in lock.RET_WINDOWS_MS),
    *(f"b_ofi_{w}" for w in lock.OFI_WINDOWS_MS),
    "b_gap",
)
FEATURE_NAMES = LIGHTER_FEATURE_NAMES + BINANCE_FEATURE_NAMES

# R5.2: one null offset per day of the read span.
SPAN_DAYS = (lock.HARD_LAST_DATE - lock.READ_FIRST_DATE).days + 1

# R5.6: both nulls run at every horizon.
NULL_HORIZONS_S = lock.HORIZONS_S + lock.DESCRIPTIVE_HORIZONS_S

# R6.3: an order sent at s can match no earlier than venue time s + EARLIEST_MATCH_MS.
EARLIEST_MATCH_MS = lock.VENUE_HOLD_MS + lock.LATENCY_P90_MS

# R8.2
DESCRIPTIVE_FILL_DELAYS_MS = (300, 400, 500, 700, 1_000, 1_500)
# R6.12: the lowest price a sell can get, as a share of its row's mid.
SELL_PRICE_FLOOR = 1e-4
THRESHOLD_MULTIPLES = (0.5, 1.5, 2.0)

# R8.5: traded coin -> the coin whose forecast it trades.
PLACEBO_SOURCE = {"ETH": "BTC", "SOL": "ETH", "BTC": "SOL"}

# R9.1: the seven full days before READ_FIRST_DATE whose pattern of rows the dry run repeats.
PATTERN_DAYS = tuple(lock.READ_FIRST_DATE - dt.timedelta(days=k) for k in range(7, 0, -1))

# R9.4 to R9.6: the planted feature, the planted R2 at 10 seconds, and the bounds of the dry run's verdict.
PLANTED_FEATURE = "l_imb"
PLANTED_R2 = 0.01
PLANTED_HORIZON_S = 10
DRY_R2_SLACK_ABS = 0.001
DRY_R2_SLACK_REL = 0.1
DRY_R2_ABOVE = 0.0005

if len(LIGHTER_FEATURE_NAMES) != lock.LIGHTER_FEATURES or len(BINANCE_FEATURE_NAMES) != lock.BINANCE_FEATURES:
    raise AssertionError("the feature lists do not have the counts of rule 3")
if SPAN_DAYS != lock.JUDGE_DAYS + lock.TRAIN_DAYS:
    raise AssertionError("the read span is not the judged days plus the training days")
if PLANTED_FEATURE not in LIGHTER_FEATURE_NAMES or PLANTED_HORIZON_S not in lock.HORIZONS_S:
    raise AssertionError("the planted feature and horizon must be a Lighter feature and a judged horizon")
if PATTERN_DAYS[-1] != lock.READ_FIRST_DATE - dt.timedelta(days=1):
    raise AssertionError("the pattern days must end the day before READ_FIRST_DATE")
