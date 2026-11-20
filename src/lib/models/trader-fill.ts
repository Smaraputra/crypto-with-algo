import mongoose, { Schema, type Document } from 'mongoose';
import {
  LIQUIDITY_KINDS,
  ORDER_SIDES,
  TRADER_BOOKS,
  type TraderFillRecord,
} from '@/lib/trader/types';

export interface ITraderFill extends Document, TraderFillRecord {}

const traderFillSchema = new Schema<ITraderFill>(
  {
    fillId: { type: String, required: true },
    orderId: { type: String, required: true },
    book: { type: String, required: true, enum: [...TRADER_BOOKS] },
    engineVersion: { type: Number, required: true },
    symbol: { type: String, required: true },
    side: { type: String, required: true, enum: [...ORDER_SIDES] },
    price: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v) && v > 0,
        message: 'price must be finite and positive',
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
    fee: { type: Number, required: true, validate: { validator: (v: number) => typeof v === 'number' && Number.isFinite(v), message: 'fee must be finite' } },
    liquidity: { type: String, required: true, enum: [...LIQUIDITY_KINDS] },
    t: { type: Number, required: true },
    bid: { type: Number, required: true, validate: { validator: (v: number) => typeof v === 'number' && Number.isFinite(v), message: 'bid must be finite' } },
    ask: { type: Number, required: true, validate: { validator: (v: number) => typeof v === 'number' && Number.isFinite(v), message: 'ask must be finite' } },
  },
  { timestamps: false, minimize: false }
);

traderFillSchema.index({ fillId: 1 }, { unique: true });
traderFillSchema.index({ orderId: 1 });
traderFillSchema.index({ book: 1, t: -1 });

export const TraderFill =
  (mongoose.models.TraderFill as mongoose.Model<ITraderFill>) ||
  mongoose.model<ITraderFill>('TraderFill', traderFillSchema, 'traderfills');
