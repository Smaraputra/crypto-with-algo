import mongoose, { Schema, type Document } from 'mongoose';
import { type TraderScoreRecord } from '@/lib/trader/types';

export interface ITraderScore extends Document, TraderScoreRecord {}

const scoreComponentSchema = new Schema(
  {
    category: { type: String, required: true },
    score: { type: Number, required: true },
    weight: { type: Number, required: true },
  },
  { _id: false }
);

const scoreInputsSchema = new Schema(
  {
    candles: { type: Number, required: true },
    htfCandles: { type: Number, required: true },
    hasFutures: { type: Boolean, required: true },
    hasSentiment: { type: Boolean, required: true },
    hasHtf: { type: Boolean, required: true },
  },
  { _id: false }
);

const traderScoreSchema = new Schema<ITraderScore>(
  {
    symbol: { type: String, required: true },
    interval: { type: String, required: true },
    barT: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v),
        message: 'barT must be a finite number',
      },
    },
    engineVersion: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v),
        message: 'engineVersion must be a finite number',
      },
    },
    source: { type: String, required: true, enum: ['perp'] },
    score: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v),
        message: 'score must be a finite number',
      },
    },
    tier: { type: String, required: true },
    components: { type: [scoreComponentSchema], default: [] },
    inputs: { type: scoreInputsSchema, required: true },
    supertrendDir: {
      type: Number,
      default: null,
      validate: {
        validator: (v: number | null) => v === null || v === 1 || v === -1,
        message: 'supertrendDir must be null, 1 or -1',
      },
    },
    spotScore: {
      type: Number,
      default: null,
      validate: {
        validator: (v: number | null) => v === null || (typeof v === 'number' && Number.isFinite(v)),
        message: 'spotScore must be null or a finite number',
      },
    },
    createdAt: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v),
        message: 'createdAt must be a finite number',
      },
    },
  },
  { timestamps: false, minimize: false, versionKey: false }
);

traderScoreSchema.index(
  { symbol: 1, interval: 1, barT: 1, engineVersion: 1 },
  { unique: true }
);
traderScoreSchema.index({ barT: -1 });

export const TraderScore =
  (mongoose.models.TraderScore as mongoose.Model<ITraderScore>) ||
  mongoose.model<ITraderScore>('TraderScore', traderScoreSchema, 'traderscores');
