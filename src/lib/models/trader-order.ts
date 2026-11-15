import mongoose, { Schema, type Document } from 'mongoose';
import {
  ORDER_ROLES,
  ORDER_SIDES,
  ORDER_STATUSES,
  ORDER_TYPES,
  TRADER_BOOKS,
  type TraderOrderRecord,
} from '@/lib/trader/types';

export interface ITraderOrder extends Document, TraderOrderRecord {}

const traderOrderSchema = new Schema<ITraderOrder>(
  {
    orderId: { type: String, required: true },
    book: { type: String, required: true, enum: [...TRADER_BOOKS] },
    engineVersion: { type: Number, required: true },
    ruleId: { type: String, required: true },
    symbol: { type: String, required: true },
    side: { type: String, required: true, enum: [...ORDER_SIDES] },
    type: { type: String, required: true, enum: [...ORDER_TYPES] },
    role: { type: String, required: true, enum: [...ORDER_ROLES] },
    limitPrice: {
      type: Number,
      default: null,
      validate: {
        validator: (v: number | null) => v === null || (typeof v === 'number' && Number.isFinite(v) && v > 0),
        message: 'limitPrice must be null or finite and positive',
      },
    },
    qty: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v) && v > 0,
        message: 'qty must be finite and positive',
      },
    },
    status: { type: String, required: true, enum: [...ORDER_STATUSES] },
    positionId: { type: String, default: null },
    signalBarT: { type: Number, default: null },
    replacesOrderId: { type: String, default: null },
    reason: { type: String, required: true },
    createdAt: { type: Number, required: true },
    expiresAt: { type: Number, default: null },
    closedAt: { type: Number, default: null },
    closeReason: { type: String, default: null },
  },
  { timestamps: false, minimize: false }
);

traderOrderSchema.index({ orderId: 1 }, { unique: true });
traderOrderSchema.index({ book: 1, status: 1 });
traderOrderSchema.index({ book: 1, createdAt: -1 });

export const TraderOrder =
  (mongoose.models.TraderOrder as mongoose.Model<ITraderOrder>) ||
  mongoose.model<ITraderOrder>('TraderOrder', traderOrderSchema, 'traderorders');
