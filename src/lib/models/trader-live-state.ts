import mongoose, { Schema, type Document } from 'mongoose';
import {
  LIVE_FINDING_KINDS,
  LIVE_FLATTEN_RESULTS,
  LIVE_HALT_REASONS,
  LIVE_VENUES,
  type LiveFinding,
  type LiveState,
} from '@/lib/trader/live/types';

export interface ITraderLiveState extends Document, LiveState {}

const findingSchema = new Schema<LiveFinding>(
  {
    kind: { type: String, required: true, enum: [...LIVE_FINDING_KINDS] },
    symbol: { type: String, required: true },
    detail: { type: String, required: true },
  },
  { _id: false }
);

const traderLiveStateSchema = new Schema<ITraderLiveState>(
  {
    key: { type: String, required: true },
    venue: { type: String, required: true, enum: [...LIVE_VENUES] },
    halted: { type: Boolean, required: true, default: false },
    haltReason: { type: String, default: null, enum: [...LIVE_HALT_REASONS, null] },
    haltedAt: { type: Number, default: null },
    changedBy: { type: String, default: null },
    changedAt: { type: Number, default: null },
    heartbeatAt: { type: Number, default: null },
    instanceId: { type: String, default: null },
    enabled: { type: Boolean, default: null },
    lastReconcileAt: { type: Number, default: null },
    lastReconcileOk: { type: Boolean, default: null },
    lastFindings: { type: [findingSchema], default: () => [] },
    nakedSymbols: { type: [String], default: () => [] },
    closeSeqCounter: { type: Number, required: true, default: 0 },
    clockOffsetMs: { type: Number, default: null },
    flattenRequestedAt: { type: Number, default: null },
    flattenRequestedBy: { type: String, default: null },
    flattenHandledAt: { type: Number, default: null },
    flattenResult: { type: String, default: null, enum: [...LIVE_FLATTEN_RESULTS, null] },
  },
  { timestamps: false, minimize: false }
);

traderLiveStateSchema.index({ key: 1 }, { unique: true });

export const TraderLiveStateModel =
  (mongoose.models.TraderLiveState as mongoose.Model<ITraderLiveState>) ||
  mongoose.model<ITraderLiveState>('TraderLiveState', traderLiveStateSchema, 'traderlivestate');
