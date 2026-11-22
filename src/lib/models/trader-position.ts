import mongoose, { Schema, type Document } from 'mongoose';
import {
  POSITION_SIDES,
  POSITION_STATUSES,
  TRADER_BOOKS,
  type TraderExitPlan,
  type TraderPositionRecord,
} from '@/lib/trader/types';

export interface ITraderPosition extends Document, TraderPositionRecord {}

const exitPlanSchema = new Schema<TraderExitPlan>(
  {
    timeStopAt: { type: Number, default: null },
    stopPrice: { type: Number, default: null },
    targetPrice: { type: Number, default: undefined },
    trail: {
      type: new Schema(
        {
          unit: { type: Number, required: true },
          best: { type: Number, required: true },
        },
        { _id: false }
      ),
      default: undefined,
    },
  },
  { _id: false }
);

const traderPositionSchema = new Schema<ITraderPosition>(
  {
    positionId: { type: String, required: true },
    book: { type: String, required: true, enum: [...TRADER_BOOKS] },
    engineVersion: { type: Number, required: true },
    ruleId: { type: String, required: true },
    symbol: { type: String, required: true },
    side: { type: String, required: true, enum: [...POSITION_SIDES] },
    qty: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v) && v > 0,
        message: 'qty must be finite and positive',
      },
    },
    entryPrice: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v) && v > 0,
        message: 'entryPrice must be finite and positive',
      },
    },
    entryT: { type: Number, required: true },
    leverage: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v) && v >= 1,
        message: 'leverage must be finite and >= 1',
      },
    },
    liquidationPrice: {
      type: Number,
      default: null,
      validate: {
        validator: (v: number | null) => v === null || (typeof v === 'number' && Number.isFinite(v) && v > 0),
        message: 'liquidationPrice must be null or finite and > 0',
      },
    },
    exitPlan: {
      type: exitPlanSchema,
      default: () => ({ timeStopAt: null, stopPrice: null }),
      required: true,
    },
    status: { type: String, required: true, enum: [...POSITION_STATUSES] },
    exitPrice: { type: Number, default: null },
    exitT: { type: Number, default: null },
    exitReason: { type: String, default: null },
    fees: { type: Number, required: true, default: 0 },
    funding: { type: Number, required: true, default: 0 },
    realisedPnl: { type: Number, default: null },
  },
  { timestamps: false, minimize: false }
);

traderPositionSchema.index({ positionId: 1 }, { unique: true });
traderPositionSchema.index({ book: 1, status: 1 });
traderPositionSchema.index({ book: 1, entryT: -1 });
traderPositionSchema.index(
  { book: 1, symbol: 1 },
  { unique: true, partialFilterExpression: { status: 'open' } }
);

export const TraderPosition =
  (mongoose.models.TraderPosition as mongoose.Model<ITraderPosition>) ||
  mongoose.model<ITraderPosition>('TraderPosition', traderPositionSchema, 'traderpositions');
