import mongoose, { Schema, type Document } from 'mongoose';

export interface IHistoricalSnapshot extends Document {
  symbol: string;
  timestamp: number; // Unix milliseconds, aligned to candle close
  interval: string; // "15m" | "1h" | "4h" | "1d"
  data: {
    fundingRate?: {
      rate: number;
      /** Absent on Binance funding events before mid-2023, which return an empty string. */
      markPrice?: number;
    };
    longShortRatio?: {
      ratio: number;
      longAccount: number;
      shortAccount: number;
    };
    openInterest?: {
      value: number;
      /**
       * The unit depends on the writer. The archive ingest and the snapshot backfill store a
       * notional value in the quote currency (Binance's sum_open_interest_value and
       * sumOpenInterestValue). The live ingest route stores the
       * same number as `value`, in contracts (base-asset units), because the endpoint it calls
       * returns no notional. No scorer and no lab reads this field. The dataset export, the
       * admin LLM packet and the raw admin snapshot API pass it through, so read it per source.
       */
      sumValue: number;
    };
    newsSentiment?: {
      count: number; // Articles in this interval
      avgSentiment: number; // -1 to +1
      topics: string[];
    };
    fearGreed?: {
      index: number; // 0-100
      label: string; // "Extreme Fear", "Greed", etc.
    };
  };
  createdAt: Date;
}

const historicalSnapshotSchema = new Schema<IHistoricalSnapshot>(
  {
    symbol: { type: String, required: true },
    timestamp: { type: Number, required: true },
    interval: { type: String, required: true },
    data: {
      type: {
        fundingRate: {
          type: {
            rate: Number,
            markPrice: Number,
          },
          required: false,
        },
        longShortRatio: {
          type: {
            ratio: Number,
            longAccount: Number,
            shortAccount: Number,
          },
          required: false,
        },
        openInterest: {
          type: {
            value: Number,
            sumValue: Number,
          },
          required: false,
        },
        newsSentiment: {
          type: {
            count: Number,
            avgSentiment: Number,
            topics: [String],
          },
          required: false,
        },
        fearGreed: {
          type: {
            index: Number,
            label: String,
          },
          required: false,
        },
      },
      default: {},
    },
  },
  { timestamps: { createdAt: true, updatedAt: false } }
);

// Primary lookup index
historicalSnapshotSchema.index({ symbol: 1, interval: 1, timestamp: -1 });

// History is durable: no TTL index on createdAt. The research program relies
// on multi-year funding, long/short, open interest, and Fear & Greed history,
// which a TTL would silently delete a year after each row was inserted.
// A production collection created before this change still carries the old
// TTL index; Mongoose never drops an existing index on its own, so
// scripts/ops/backfill-history.ts --drop-snapshot-ttl removes it explicitly.

export const HistoricalSnapshot =
  mongoose.models.HistoricalSnapshot ||
  mongoose.model<IHistoricalSnapshot>('HistoricalSnapshot', historicalSnapshotSchema);
