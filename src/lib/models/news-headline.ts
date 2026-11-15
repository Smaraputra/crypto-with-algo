import mongoose, { Schema, type Model } from 'mongoose';

export const HEADLINE_TITLE_MAX = 300;
export const HEADLINE_URL_MAX = 500;

/**
 * One headline as the snapshot ingest first saw it, written once and never
 * updated except for `symbols`. Forward data only: no score reads this
 * collection, and nothing renders these strings yet. Feed text is untrusted,
 * so a future reader must escape `title` and show only the parsed host of
 * `url`.
 *
 * Timestamps, for any later forward test:
 * - `firstSeenAt` is OUR clock, taken right after the fetch that returned the
 *   item. It is the only timestamp a test may treat as "known by then". Its
 *   resolution is the ingest cadence (15 minutes) plus up to 5 minutes of news
 *   cache age, so an item can be up to about 20 minutes old when first seen.
 * - `publishedOn` is the PUBLISHER's stamp in epoch SECONDS (the feed's
 *   pubDate), null when the feed gave none. It is unverified, can be later
 *   than `firstSeenAt` (publisher clock skew), and must never be used as the
 *   time the item became known.
 *
 * The length caps are enforced by `toHeadlineDoc` (record-headlines.ts), which
 * is the only writer. The schema's maxlength does not run on bulk upserts.
 */
export interface INewsHeadline {
  /** sha256 hex of `${source}\n${url}`, the raw link as the feed gave it. */
  key: string;
  source: string;
  title: string;
  url: string;
  publishedOn: number | null;
  firstSeenAt: Date;
  /** Every signal coin whose news fetch returned this item. */
  symbols: string[];
}

const newsHeadlineSchema = new Schema<INewsHeadline>(
  {
    key: { type: String, required: true },
    source: { type: String, required: true },
    title: { type: String, required: true, maxlength: HEADLINE_TITLE_MAX },
    url: { type: String, required: true, maxlength: HEADLINE_URL_MAX },
    publishedOn: { type: Number, default: null },
    firstSeenAt: { type: Date, required: true },
    symbols: { type: [String], required: true, default: [] },
  },
  { timestamps: false, minimize: false }
);

newsHeadlineSchema.index({ key: 1 }, { unique: true });
newsHeadlineSchema.index({ firstSeenAt: 1 });

export const NewsHeadline: Model<INewsHeadline> =
  (mongoose.models.NewsHeadline as Model<INewsHeadline>) ||
  mongoose.model<INewsHeadline>('NewsHeadline', newsHeadlineSchema, 'newsheadlines');
