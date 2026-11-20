import mongoose, { Schema, type Document } from 'mongoose';
import {
  SIGNAL_POST_KINDS,
  SIGNAL_POST_STATUSES,
  type TraderSignalPostRecord,
} from '@/lib/trader/signals/types';

export interface ITraderSignalPost extends Document, TraderSignalPostRecord {}

const traderSignalPostSchema = new Schema<ITraderSignalPost>(
  {
    postKey: { type: String, required: true },
    positionId: { type: String, default: null },
    kind: {
      type: String,
      required: true,
      enum: [...SIGNAL_POST_KINDS],
    },
    text: {
      type: String,
      required: true,
      validate: {
        validator: (v: string) => typeof v === 'string' && v.length >= 1 && v.length <= 4096,
        message: 'text must be a string of 1 to 4096 characters',
      },
    },
    replyToKey: { type: String, default: null },
    status: {
      type: String,
      required: true,
      enum: [...SIGNAL_POST_STATUSES],
    },
    notBefore: { type: Number, required: true },
    claimedBy: { type: String, default: null },
    claimedAt: { type: Number, default: null },
    attempts: {
      type: Number,
      required: true,
      default: 0,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isInteger(v) && v >= 0,
        message: 'attempts must be a whole number of at least 0',
      },
    },
    messageId: { type: Number, default: null },
    sentAt: { type: Number, default: null },
    lastError: { type: String, default: null },
    createdAt: { type: Number, required: true },
    updatedAt: { type: Number, required: true },
  },
  { timestamps: false, minimize: false }
);

traderSignalPostSchema.index({ postKey: 1 }, { unique: true });
traderSignalPostSchema.index({ status: 1, notBefore: 1 });
traderSignalPostSchema.index({ positionId: 1, createdAt: 1 });

export const TraderSignalPost =
  (mongoose.models.TraderSignalPost as mongoose.Model<ITraderSignalPost>) ||
  mongoose.model<ITraderSignalPost>('TraderSignalPost', traderSignalPostSchema, 'tradersignalposts');
