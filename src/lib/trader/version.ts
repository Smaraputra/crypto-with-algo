/**
 * The engine version stamped on every row. Any change of a rule, a cap, a size or the fill model is a
 * new version with a line in ENGINE_CHANGES. A change of SCORER_CONFIG_VERSION changes what every
 * rule reads, so it is such a change too (score rows carry no scorer version of their own).
 */
export const ENGINE_VERSION = 1;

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
];
