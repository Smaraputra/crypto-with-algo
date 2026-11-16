import mongoose, { Schema, type Document } from 'mongoose';
import {
  FUNDING_MARK_SOURCES,
  POSITION_SIDES,
  TRADER_BOOKS,
  type TraderFundingRecord,
} from '@/lib/trader/types';

export interface ITraderFunding extends Document, TraderFundingRecord {}

const traderFundingSchema = new Schema<ITraderFunding>(
  {
    positionId: { type: String, required: true },
    book: { type: String, required: true, enum: [...TRADER_BOOKS] },
    symbol: { type: String, required: true },
    fundingTime: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v),
        message: 'fundingTime must be a finite number',
      },
    },
    rate: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v),
        message: 'rate must be a finite number',
      },
    },
    markPrice: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v) && v > 0,
        message: 'markPrice must be finite and > 0',
      },
    },
    markSource: { type: String, required: true, enum: [...FUNDING_MARK_SOURCES] },
    side: { type: String, required: true, enum: [...POSITION_SIDES] },
    qty: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v) && v > 0,
        message: 'qty must be finite and > 0',
      },
    },
    amount: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v),
        message: 'amount must be a finite number',
      },
    },
    recordedAt: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v),
        message: 'recordedAt must be a finite number',
      },
    },
  },
  { timestamps: false, minimize: false, versionKey: false }
);

traderFundingSchema.index({ positionId: 1, fundingTime: 1 }, { unique: true });
traderFundingSchema.index({ book: 1, fundingTime: -1 });

export const TraderFunding =
  (mongoose.models.TraderFunding as mongoose.Model<ITraderFunding>) ||
  mongoose.model<ITraderFunding>('TraderFunding', traderFundingSchema, 'traderfunding');
