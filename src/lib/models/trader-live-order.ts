import mongoose, { Schema, type Document } from 'mongoose';
import { ORDER_SIDES } from '@/lib/trader/types';
import {
  LIVE_ORDER_KINDS,
  LIVE_ORDER_STATUSES,
  LIVE_VENUES,
  type LiveOrderRecord,
} from '@/lib/trader/live/types';

export interface ITraderLiveOrder extends Document, LiveOrderRecord {}

const finitePositiveValidator = {
  validator: (v: number) => typeof v === 'number' && Number.isFinite(v) && v > 0,
  message: 'must be finite and above 0',
};

const finiteNullableValidator = {
  validator: (v: number | null) => v === null || (typeof v === 'number' && Number.isFinite(v)),
  message: 'must be null or finite',
};

const finiteRequiredValidator = {
  validator: (v: number) => typeof v === 'number' && Number.isFinite(v),
  message: 'must be a finite number',
};

const safeIntegerNullableValidator = {
  validator: (v: number | null) =>
    v === null || (typeof v === 'number' && Number.isSafeInteger(v) && v > 0),
  message: 'must be null or a whole number up to MAX_SAFE_INTEGER above 0',
};

const traderLiveOrderSchema = new Schema<ITraderLiveOrder>(
  {
    venue: { type: String, required: true, enum: [...LIVE_VENUES] },
    clientId: { type: String, required: true },
    tradeId: { type: String, required: true },
    kind: { type: String, required: true, enum: [...LIVE_ORDER_KINDS] },
    symbol: { type: String, required: true },
    side: { type: String, required: true, enum: [...ORDER_SIDES] },
    qty: { type: Number, required: true, validate: finitePositiveValidator },
    reduceOnly: { type: Boolean, required: true },
    triggerPrice: { type: Number, default: null, validate: finiteNullableValidator },
    status: { type: String, required: true, enum: [...LIVE_ORDER_STATUSES] },
    reason: { type: String, default: null },
    venueCode: { type: Number, default: null, validate: finiteNullableValidator },
    venueOrderId: { type: Number, default: null, validate: safeIntegerNullableValidator },
    triggeredOrderId: { type: Number, default: null, validate: safeIntegerNullableValidator },
    venueStatus: { type: String, default: null },
    executedQty: { type: Number, default: null, validate: finiteNullableValidator },
    avgPrice: { type: Number, default: null, validate: finiteNullableValidator },
    venueBid: { type: Number, default: null, validate: finiteNullableValidator },
    venueAsk: { type: Number, default: null, validate: finiteNullableValidator },
    attempts: {
      type: Number,
      required: true,
      default: 0,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isInteger(v) && v >= 0,
        message: 'attempts must be a whole number of at least 0',
      },
    },
    claimedBy: { type: String, default: null },
    claimedAt: { type: Number, default: null, validate: finiteNullableValidator },
    sentAt: { type: Number, default: null, validate: finiteNullableValidator },
    venueT: { type: Number, default: null, validate: finiteNullableValidator },
    createdAt: { type: Number, required: true, validate: finiteRequiredValidator },
    updatedAt: { type: Number, required: true, validate: finiteRequiredValidator },
  },
  { timestamps: false, minimize: false }
);

traderLiveOrderSchema.index({ venue: 1, clientId: 1 }, { unique: true });
traderLiveOrderSchema.index({ venue: 1, tradeId: 1, createdAt: 1 });
traderLiveOrderSchema.index({ venue: 1, status: 1, createdAt: 1 });
traderLiveOrderSchema.index({ venue: 1, kind: 1, sentAt: 1 });

export const TraderLiveOrder =
  (mongoose.models.TraderLiveOrder as mongoose.Model<ITraderLiveOrder>) ||
  mongoose.model<ITraderLiveOrder>('TraderLiveOrder', traderLiveOrderSchema, 'traderliveorders');
