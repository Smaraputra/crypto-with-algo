/**
 * The engine version stamped on every row. Any change of a rule, a cap, a size or the fill model is a
 * new version with a line in ENGINE_CHANGES. A change of SCORER_CONFIG_VERSION changes what every
 * rule reads, so it is such a change too (score rows carry no scorer version of their own).
 */
export const ENGINE_VERSION = 2;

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
];
