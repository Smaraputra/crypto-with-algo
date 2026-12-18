import mongoose, { Schema, type Document } from 'mongoose';
import {
  SIGNAL_POSTABLE,
  type SignalClose,
  type SignalDemo,
  type SignalLevels,
  type SignalManaged,
  type SignalReasons,
  type SignalTouches,
  type TraderSignalRecord,
} from '@/lib/trader/signals/types';

export interface ITraderSignal extends Document, TraderSignalRecord {}

const signalLevelsSchema = new Schema<SignalLevels>(
  {
    unitPct: { type: Number, required: true },
    sl1Pct: { type: Number, required: true },
    sl2Pct: { type: Number, required: true },
    tp1Pct: { type: Number, required: true },
    tp2Pct: { type: Number, required: true },
    flooredOrCapped: { type: Boolean, required: true },
    bars: { type: Number, required: true },
    tick: { type: Number, required: true },
    tp1: { type: Number, required: true },
    tp2: { type: Number, required: true },
    sl1: { type: Number, required: true },
    sl2: { type: Number, required: true },
  },
  { _id: false }
);

const signalReasonsSchema = new Schema<SignalReasons>(
  {
    lines: { type: [String], required: true },
    source: { type: String, required: true, enum: ['recomputed', 'categories'] },
    parityOk: { type: Boolean, default: null },
    dScore: { type: Number, default: null },
  },
  { _id: false }
);

const signalTouchesSchema = new Schema<SignalTouches>(
  {
    tp1T: { type: Number, default: null },
    tp2T: { type: Number, default: null },
    sl1T: { type: Number, default: null },
    sl2T: { type: Number, default: null },
    ambiguous: { type: [String], default: () => [] },
  },
  { _id: false }
);

const signalCloseSchema = new Schema<SignalClose>(
  {
    exitT: { type: Number, required: true },
    exitPrice: { type: Number, required: true },
    exitReason: { type: String, default: null },
    // Null when the close could not be measured (an unknown value is never stored as 0).
    realisedPnl: { type: Number, default: null },
    grossPct: { type: Number, default: null },
    exitKind: { type: String, enum: ['limit', 'market'], default: null },
  },
  { _id: false }
);

const signalManagedSchema = new Schema<SignalManaged>(
  {
    stopPrice: { type: Number, default: null },
    targetPrice: { type: Number, default: undefined },
    entryKind: { type: String, required: true, enum: ['limit', 'fallback', 'reentry', 'market', 'unknown'] },
  },
  { _id: false }
);

const signalDemoSchema = new Schema<SignalDemo>(
  {
    entryAvg: { type: Number, default: null },
    exitAvg: { type: Number, default: null },
  },
  { _id: false }
);

const traderSignalSchema = new Schema<ITraderSignal>(
  {
    positionId: { type: String, required: true },
    book: { type: String, required: true },
    ruleId: { type: String, required: true },
    engineVersion: { type: Number, required: true },
    symbol: { type: String, required: true },
    side: {
      type: String,
      required: true,
      enum: ['long', 'short'],
    },
    signalBarT: { type: Number, required: true },
    entryT: { type: Number, required: true },
    entryPrice: {
      type: Number,
      required: true,
      validate: {
        validator: (v: number) => typeof v === 'number' && Number.isFinite(v) && v > 0,
        message: 'entryPrice must be finite and above 0',
      },
    },
    score: { type: Number, default: null },
    engineReason: { type: String, default: null },
    timeStopAt: { type: Number, default: null },
    levels: { type: signalLevelsSchema, default: null },
    managed: { type: signalManagedSchema, default: null },
    reasons: { type: signalReasonsSchema, default: null },
    firstSeenAt: { type: Number, required: true },
    postable: {
      type: String,
      required: true,
      enum: [...SIGNAL_POSTABLE],
    },
    trackedUntil: { type: Number, required: true },
    touches: { type: signalTouchesSchema, required: true },
    closed: { type: signalCloseSchema, default: null },
    demo: { type: signalDemoSchema, required: true },
    finished: { type: Boolean, required: true, default: false },
    createdAt: { type: Number, required: true },
    updatedAt: { type: Number, required: true },
  },
  { timestamps: false, minimize: false }
);

traderSignalSchema.index({ positionId: 1 }, { unique: true });
traderSignalSchema.index({ finished: 1, entryT: 1 });
traderSignalSchema.index({ entryT: -1 });

export const TraderSignal =
  (mongoose.models.TraderSignal as mongoose.Model<ITraderSignal>) ||
  mongoose.model<ITraderSignal>('TraderSignal', traderSignalSchema, 'tradersignals');
