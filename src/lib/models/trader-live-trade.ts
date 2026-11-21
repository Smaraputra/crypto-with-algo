import mongoose, { Schema, type Document } from 'mongoose';
import { POSITION_SIDES, TRADER_BOOKS } from '@/lib/trader/types';
import {
  LIVE_CLOSE_CAUSES,
  LIVE_END_REASONS,
  LIVE_PHASES,
  LIVE_VENUES,
  type LiveTradeRecord,
} from '@/lib/trader/live/types';

export interface ITraderLiveTrade extends Document, LiveTradeRecord {}

const finiteNullableValidator = {
  validator: (v: number | null) => v === null || (typeof v === 'number' && Number.isFinite(v)),
  message: 'must be null or finite',
};

const finiteRequiredValidator = {
  validator: (v: number) => typeof v === 'number' && Number.isFinite(v),
  message: 'must be a finite number',
};

const traderLiveTradeSchema = new Schema<ITraderLiveTrade>(
  {
    venue: { type: String, required: true, enum: [...LIVE_VENUES] },
    tradeId: { type: String, required: true },
    book: { type: String, required: true, enum: [...TRADER_BOOKS] },
    ruleId: { type: String, required: true },
    engineVersion: { type: Number, required: true, validate: finiteRequiredValidator },
    symbol: { type: String, required: true },
    side: { type: String, required: true, enum: [...POSITION_SIDES] },
    paper: { type: Schema.Types.Mixed, required: true },
    active: { type: Boolean, required: true },
    phase: { type: String, required: true, enum: [...LIVE_PHASES] },
    endReason: { type: String, default: null, enum: [...LIVE_END_REASONS, null] },
    plan: { type: Schema.Types.Mixed, default: null },
    recovery: { type: Schema.Types.Mixed, default: null },
    leverageConfirmed: { type: Number, default: null, validate: finiteNullableValidator },
    leverageConfirmedAt: { type: Number, default: null, validate: finiteNullableValidator },
    entry: { type: Schema.Types.Mixed, default: null },
    stop: { type: Schema.Types.Mixed, default: null },
    venueLiqPrice: { type: Number, default: null, validate: finiteNullableValidator },
    closeCause: { type: String, default: null, enum: [...LIVE_CLOSE_CAUSES, null] },
    closeStartedAt: { type: Number, default: null, validate: finiteNullableValidator },
    flatAt: { type: Number, default: null, validate: finiteNullableValidator },
    closeSeq: { type: Number, default: null, validate: finiteNullableValidator },
    result: { type: Schema.Types.Mixed, default: null },
    createdAt: { type: Number, required: true, validate: finiteRequiredValidator },
    updatedAt: { type: Number, required: true, validate: finiteRequiredValidator },
  },
  { timestamps: false, minimize: false }
);

traderLiveTradeSchema.index({ venue: 1, tradeId: 1 }, { unique: true });
traderLiveTradeSchema.index({ venue: 1, symbol: 1 }, { unique: true, partialFilterExpression: { active: true } });
traderLiveTradeSchema.index(
  { venue: 1, 'recovery.fromTradeId': 1 },
  { unique: true, partialFilterExpression: { 'recovery.fromTradeId': { $type: 'string' } } }
);
// One number per finished trade of a venue: the recovery rule orders trades by it.
traderLiveTradeSchema.index(
  { venue: 1, closeSeq: 1 },
  { unique: true, partialFilterExpression: { closeSeq: { $type: 'number' } } }
);
traderLiveTradeSchema.index({ venue: 1, createdAt: -1 });

export const TraderLiveTrade =
  (mongoose.models.TraderLiveTrade as mongoose.Model<ITraderLiveTrade>) ||
  mongoose.model<ITraderLiveTrade>('TraderLiveTrade', traderLiveTradeSchema, 'traderlivetrades');
