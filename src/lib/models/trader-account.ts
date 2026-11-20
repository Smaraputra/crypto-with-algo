import mongoose, { Schema, type Document } from 'mongoose';
import { TRADER_BOOKS, type TraderAccountRecord } from '@/lib/trader/types';

export interface ITraderAccount extends Document, TraderAccountRecord {}

const traderAccountSchema = new Schema<ITraderAccount>(
  {
    book: { type: String, required: true, enum: [...TRADER_BOOKS] },
    startBalance: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v) && v > 0,
        message: 'startBalance must be finite and > 0',
      },
    },
    leverage: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v) && v >= 1,
        message: 'leverage must be finite and >= 1',
      },
    },
    dayKey: {
      type: String,
      required: true,
      validate: {
        validator: (v: string) => typeof v === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(v),
        message: 'dayKey must match YYYY-MM-DD',
      },
    },
    equityAtDayStart: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v),
        message: 'equityAtDayStart must be a finite number',
      },
    },
    dayLowEquity: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v),
        message: 'dayLowEquity must be a finite number',
      },
    },
    updatedAt: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v),
        message: 'updatedAt must be a finite number',
      },
    },
  },
  { timestamps: false, minimize: false, versionKey: false }
);

traderAccountSchema.index({ book: 1 }, { unique: true });

export const TraderAccount =
  (mongoose.models.TraderAccount as mongoose.Model<ITraderAccount>) ||
  mongoose.model<ITraderAccount>('TraderAccount', traderAccountSchema, 'traderaccounts');
