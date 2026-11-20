import mongoose, { Schema, type Document } from 'mongoose';
import { TRADER_BOOKS, type TraderAuditRecord } from '@/lib/trader/types';

export interface ITraderAudit extends Document, TraderAuditRecord {}

const traderAuditSchema = new Schema<ITraderAudit>(
  {
    t: { type: Number, required: true },
    kind: { type: String, required: true },
    caller: { type: String, required: true },
    engineVersion: { type: Number, required: true },
    book: {
      type: String,
      default: null,
      validate: {
        validator: (v: string | null) => v === null || (TRADER_BOOKS as readonly string[]).includes(v),
        message: 'book must be null or a valid trader book',
      },
    },
    symbol: { type: String, default: null },
    detail: { type: Schema.Types.Mixed, default: () => ({}) },
  },
  { timestamps: false, minimize: false }
);

traderAuditSchema.index({ t: -1 });
traderAuditSchema.index({ kind: 1, t: -1 });
traderAuditSchema.index({ 'detail.orderId': 1, t: 1 }, { sparse: true });

export const TraderAudit =
  (mongoose.models.TraderAudit as mongoose.Model<ITraderAudit>) ||
  mongoose.model<ITraderAudit>('TraderAudit', traderAuditSchema, 'traderaudit');
