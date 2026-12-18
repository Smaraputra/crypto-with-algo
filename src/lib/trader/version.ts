/**
 * The engine version stamped on every row. Any change of a rule, a cap, a size or the fill model is a
 * new version with a line in ENGINE_CHANGES. A change of SCORER_CONFIG_VERSION changes what every
 * rule reads, so it is such a change too (score rows carry no scorer version of their own).
 */
export const ENGINE_VERSION = 9;

export interface EngineChange {
  version: number;
  /** UTC date, YYYY-MM-DD. */
  date: string;
  summary: string;
}

export const ENGINE_CHANGES: readonly EngineChange[] = [
  {
    version: 1,
    date: '2026-11-15',
    summary:
      'First version. One rule, the control: the v8 composite of the closed 4h bar computed on USDT-M perpetual bars, long above +28 and short below -28, market entry after the close, market exit 16 hours after the entry bar opened, 10% of equity per position at 1x isolated margin, one position per coin. The pilot lock measured this rule on scores from spot candles (it lost), so this book is a forward record of an unvalidated rule.',
  },
  {
    version: 2,
    date: '2026-11-17',
    summary:
      'A second rule, P1-A (p1a-trend-tail-perp-4h), in its own book p1a (1,000 USDT, 1x, the caps of the control). Its reading is the v8 trend category of the closed 4h bar on USDT-M perpetual bars, kept in traderreadings. It enters long when the reading is above its own 90th percentile of the 1,080 bars before (180 days, at least 540 readings, type 7 quantile) and above 0, and short when it is below the 10th percentile and below 0. Entry, exit, size and one position per coin are those of the control. P1-A failed its pre-registered decision rule in pilot P1, where it was read on spot candles. It runs by the owner override of 2026-11-17 as a descriptive forward record that validates nothing. The control book and its rule are unchanged.',
  },
  {
    version: 3,
    date: '2026-11-18',
    summary:
      'Two paired books on one new signal, by the owner override of 2026-11-18 as a paired forward record that validates nothing. The signal (T80): the v8 trend reading of the closed 4h perpetual bar above its own 80th percentile of the 1,080 bars before and above 0 is long, below the 20th and below 0 is short. Book t80, the static twin: market entry after the close and a time stop 16 hours after the entry bar opened, as the control. Book t80d, the dynamic twin: a post-only limit entry at the signal bar close (floored to the tick, never better than the touch) that rests 15 minutes and is then replaced by a market order; a protective stop of 2 median true ranges of the last 1,000 closed perpetual 4h bars up to the signal bar, floored at 0.5% and capped at 25% (the notifier SL2), set from the fill and executed at market on a fresh quote; an information exit when the reading falls back inside its 60th (long) or 40th (short) percentile of the same window or crosses 0, checked at each 4h close; at most 6 bars (24 hours) after the signal bar closed. Its time stop and information exit are post-only limits at the touch that rest 15 minutes and then go to market; the stop is always a market order. When a coin signals again while its exit rests, the exit goes to market and the new entry follows at market (owner decision). The paper broker fills a limit only when the quote trades one tick through it, so maker fills are undercounted and the ones counted are the most adversely selected. Both books: 1,000 USDT, 1x, the control caps, 10% of equity. The pair report (pairs --signal t80) shows counts only below 100 closed pairs. The control, P1-A and manual books are unchanged.',
  },
  {
    version: 4,
    date: '2026-11-19',
    summary:
      'Two more paired books on a second signal, by the owner override of 2026-11-18 as a paired forward record that validates nothing. The signal (PC90): the price composite price4 of the closed 4h perpetual bar (the four price categories of the v8 score with fixed weights, 3/7 trend, 2/7 momentum, 1/7 volume, 1/7 volatility, taken from the stored score row and kept in traderreadings) above its own 90th percentile of the 1,080 bars before and above 0 is long, below the 10th and below 0 is short. Book pc90, the static twin: market entry after the close and a time stop 16 hours after the entry bar opened, as the control. Book pc90d, the dynamic twin: the managed plan of version 3 unchanged (post-only limit entry at the signal bar close resting 15 minutes then market, a protective stop of 2 median true ranges floored at 0.5% and capped at 25%, post-only limit exits at the touch resting 15 minutes then market, at most 24 hours), with the information exit when the composite falls back inside its 70th (long) or 30th (short) percentile of the same window or crosses 0. A tail rule now ranks the reading its config names (trend, price4 or momentum): the rules of versions 2 and 3 name the trend and are unchanged. Both books: 1,000 USDT, 1x, the control caps, 10% of equity. The pair report takes --signal pc90. The control, P1-A, T80, T80-DYN and manual books are unchanged.',
  },
  {
    version: 5,
    date: '2026-11-19',
    summary:
      'Two more paired books on a third signal, by the owner override of 2026-11-18 as a paired forward record that validates nothing. The signal (MT90): the trend tail of P1-A (the v8 trend reading of the closed 4h perpetual bar above its own 90th percentile of the 1,080 bars before and above 0 is long, below the 10th and below 0 is short), entered only when a gate agrees: the v8 momentum reading of the same bar above (long) or below (short) its own median of the same window (type 7 quantile at 0.5, at least 540 readings). A momentum equal to its median, a missing momentum reading or too few readings is no entry (skips gate_closed and gate_missing). The gate decides entries only. Book mt90, the static twin: market entry after the close and a time stop 16 hours after the entry bar opened, as the control. Book mt90d, the dynamic twin: the managed plan of version 3 unchanged, with the information exit when the trend falls back inside its 70th (long) or 30th (short) percentile of the same window or crosses 0. A tail rule may now carry a gate on a second stored reading. Both books: 1,000 USDT, 1x, the control caps, 10% of equity. The pair report takes --signal mt90. The control, P1-A, T80, T80-DYN, PC90, PC90-DYN and manual books are unchanged.',
  },
  {
    version: 6,
    date: '2026-11-19',
    summary:
      'Two more paired books on a fourth signal, by the owner override of 2026-11-18 as a paired forward record that validates nothing. The signal (STF): the SuperTrend direction (period 10, multiplier 3, the one the trend category of the stored score row votes with) of the closed 4h perpetual bar differs from the stored direction of the bar before, and the v8 trend reading of the bar has the sign of the new direction: up with the trend above 0 is long, down with the trend below 0 is short. No direction of either bar or no trend reading is no entry, and nothing is entered while the readings history is not trusted. Book stf, the static twin: market entry after the close and a time stop 16 hours after the entry bar opened, as the control. Book stfd, the dynamic twin: the managed plan of version 3 (post-only limit entry at the signal bar close resting 15 minutes then market, a protective stop of 2 median true ranges floored at 0.5% and capped at 25%, post-only limit exits at the touch resting 15 minutes then market, at most 24 hours), with a direction exit in place of the reading exit: the position leaves at a 4h close whose direction is against it. A new rule kind, flip, beside the threshold and tail kinds. Both books: 1,000 USDT, 1x, the control caps, 10% of equity. The pair report takes --signal stf. Every earlier book is unchanged.',
  },
  {
    version: 7,
    date: '2026-11-20',
    summary:
      'A change of the fill path, no rule, size or cap changes. Until version 6 every order carried the time its tick STARTED, and a limit order was judged to have arrived on the next tick\'s quote: the tick that decides a closed bar runs 2 to 3 seconds, so on 2026-11-19 two limit entries were rejected as arrival_gap by the engine\'s own delay (3,006 ms against a bound of 3,000). From version 7 an order is stamped and priced at the moment it is SENT (every order of every book except a liquidation, which fills at the model price): the symbol\'s quote is read again at the send and stored at the broker without judging any resting order. A limit order\'s arrival is judged on the first quote the VENUE sent for its coin at or after its arrival time, read from an in-memory tape of the feed\'s receipts of the last 30 seconds. A receipt is placed in time by the venue\'s own event time moved by the feed\'s usual lag (taken from the smallest lags of the last 15 minutes, minute by minute, and never later than the frame was received), not by the moment the frame was handled, because a frame can reach the process seconds after the venue made it (measured on the tape recorder\'s Binance feed: a median of 125 ms, up to 18 s on 2026-11-20 between 02:00 and 04:00 UTC, while the Lighter feed of the same process was on time): marketable on that quote is would_cross, more than 3 seconds after the arrival time is arrival_gap, otherwise it has arrived. That judgement never fills. A fill still needs a later quote of a tick, one price tick through the limit, so fills are sampled as before, but an order can now fill one tick earlier than under version 6 because its arrival is known sooner: rows of the dynamic books are not comparable across the two versions. A receipt can judge an order only once its frame has been handled. When no such receipt has been handled by the next tick (a quiet book, a feed that runs late, a stretch of history the tape has lost, no venue time at all), the version 6 rule decides on the tick\'s own quote, and the log names the order and the reason once (arrival_from_tick). In a spell of late frames that quote can be a book the venue made before the order arrived, exactly the weakness of version 6: such an order is marked why: behind in the log so it can be counted or set aside. The send time never runs backwards inside a tick, and a clock reading more than 15 seconds ahead of the tick is ignored. Cancels and the deadlines of fallbacks and re-entries count at the send as well. Audit rows keep the tick time.',
  },
  {
    version: 8,
    date: '2026-11-21',
    summary:
      'Three more paper books on the signal T80, by the owner override of 2026-11-21 as a forward record that validates nothing, each paired with t80d, which is unchanged. t80t: t80d with a trailing stop (from 2 units in favour the stop follows the best exit-side price 2 units behind, on the tick, only ever tightened, fired at market like the entry stop, exit reason "trailing stop"). t80e: t80d with one entry per signal episode (a signal is entered only when, going back through the stored readings, the first decisive bar is one inside the 60th or 40th percentile line or across 0, and not another signal bar: skip reason not_fresh). t80x: both, the book the leveraged follower follows in place of t80d. No change of any other book, size, cap or of the fill model.',
  },
  {
    version: 9,
    date: '2026-11-22',
    summary:
      "Two paper books with a take-profit (owner decision of 2026-11-22): pc90p (pc90d plus a target) and t80ep (t80e plus a target). The target is the mirror of the protective stop: the stop's distance from the fill on the profit side (targetPrice in the exit plan, stopPct above the fill for a long, below for a short, on the tick). It fires on a fresh quote when the exit-side touch reaches it (bid for a long, ask for a short) and closes the whole position at market, reason 'take profit'; a resting limit exit is cancelled first (cause 'target'). The stop wins a tie on the same tick; under a kill the target is held. A target and a trailing stop cannot be combined. Every other book is unchanged. Unvalidated: a take-profit changes the shape of the results (more and smaller wins), not their mean, on the evidence of the 2026-10-11 exit study and the 2026-11-22 measurement. Known: a time-stop limit exit rejected as would_cross while the price is at or past the target closes by its market fallback with the time stop's reason, not 'take profit' (one exit either way).",
  },
];
