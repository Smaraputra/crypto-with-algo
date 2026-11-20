import mongoose, { Schema, type Document } from 'mongoose';
import { READING_KINDS, READING_SOURCES, type TraderReadingRecord } from '@/lib/trader/types';

export interface ITraderReading extends Document, TraderReadingRecord {}

const traderReadingSchema = new Schema<ITraderReading>(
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
    kind: {
      type: String,
      required: true,
      enum: [...READING_KINDS],
    },
    scorerVersion: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isInteger(v) && v >= 1,
        message: 'scorerVersion must be a whole number of 1 or more',
      },
    },
    value: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v),
        message: 'value must be a finite number',
      },
    },
    source: {
      type: String,
      required: true,
      enum: [...READING_SOURCES],
    },
    candles: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isInteger(v) && v >= 1,
        message: 'candles must be a whole number of 1 or more',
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

traderReadingSchema.index(
  { symbol: 1, interval: 1, kind: 1, scorerVersion: 1, barT: 1 },
  { unique: true }
);

export const TraderReading =
  (mongoose.models.TraderReading as mongoose.Model<ITraderReading>) ||
  mongoose.model<ITraderReading>('TraderReading', traderReadingSchema, 'traderreadings');
