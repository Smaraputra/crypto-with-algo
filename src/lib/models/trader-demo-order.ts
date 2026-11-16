import mongoose, { Schema, type Document } from 'mongoose';
import {
  ORDER_ROLES,
  ORDER_SIDES,
  TRADER_BOOKS,
} from '@/lib/trader/types';
import {
  DEMO_ORDER_STATUSES,
  type TraderDemoOrderRecord,
} from '@/lib/trader/demo/types';

export interface ITraderDemoOrder extends Document, TraderDemoOrderRecord {}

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

const traderDemoOrderSchema = new Schema<ITraderDemoOrder>(
  {
    paperOrderId: { type: String, required: true },
    paperPositionId: { type: String, required: true },
    book: { type: String, required: true, enum: [...TRADER_BOOKS] },
    engineVersion: { type: Number, required: true, validate: finiteRequiredValidator },
    symbol: { type: String, required: true },
    side: { type: String, required: true, enum: [...ORDER_SIDES] },
    role: { type: String, required: true, enum: [...ORDER_ROLES] },
    clientOrderId: { type: String, required: true },
    paperQty: { type: Number, required: true, validate: finitePositiveValidator },
    paperPrice: { type: Number, required: true, validate: finitePositiveValidator },
    paperT: { type: Number, required: true, validate: finiteRequiredValidator },
    qty: { type: Number, default: null, validate: finiteNullableValidator },
    reduceOnly: { type: Boolean, required: true },
    status: { type: String, required: true, enum: [...DEMO_ORDER_STATUSES] },
    reason: { type: String, default: null },
    venueCode: { type: Number, default: null, validate: finiteNullableValidator },
    venueOrderId: { type: Number, default: null, validate: finiteNullableValidator },
    venueStatus: { type: String, default: null },
    executedQty: { type: Number, default: null, validate: finiteNullableValidator },
    avgPrice: { type: Number, default: null, validate: finiteNullableValidator },
    commission: { type: Number, default: null, validate: finiteNullableValidator },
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
    late: { type: Boolean, required: true },
    createdAt: { type: Number, required: true, validate: finiteRequiredValidator },
    updatedAt: { type: Number, required: true, validate: finiteRequiredValidator },
  },
  { timestamps: false, minimize: false }
);

traderDemoOrderSchema.index({ paperOrderId: 1 }, { unique: true });
traderDemoOrderSchema.index({ clientOrderId: 1 }, { unique: true });
traderDemoOrderSchema.index({ status: 1, createdAt: 1 });
traderDemoOrderSchema.index({ paperPositionId: 1, role: 1 });
traderDemoOrderSchema.index({ createdAt: -1 });
traderDemoOrderSchema.index({ sentAt: 1 });

export const TraderDemoOrder =
  (mongoose.models.TraderDemoOrder as mongoose.Model<ITraderDemoOrder>) ||
  mongoose.model<ITraderDemoOrder>('TraderDemoOrder', traderDemoOrderSchema, 'traderdemoorders');
