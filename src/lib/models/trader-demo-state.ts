import mongoose, { Schema, type Document } from 'mongoose';
import {
  DEFAULT_DEMO_STATE,
  DEMO_FLATTEN_RESULTS,
  TRADER_DEMO_STATE_KEY,
  type DemoMismatch,
  type TraderDemoState,
} from '@/lib/trader/demo/types';

export interface ITraderDemoState extends Document, TraderDemoState {}

const mismatchSchema = new Schema<DemoMismatch>(
  {
    symbol: { type: String, required: true },
    expected: { type: Number, required: true },
    actual: { type: Number, required: true },
  },
  { _id: false }
);

const traderDemoStateSchema = new Schema<ITraderDemoState>(
  {
    key: {
      type: String,
      required: true,
      enum: [TRADER_DEMO_STATE_KEY],
      default: TRADER_DEMO_STATE_KEY,
    },
    halted: {
      type: Boolean,
      required: true,
      default: DEFAULT_DEMO_STATE.halted,
    },
    haltReason: {
      type: String,
      default: DEFAULT_DEMO_STATE.haltReason,
    },
    haltedAt: {
      type: Number,
      default: DEFAULT_DEMO_STATE.haltedAt,
    },
    changedBy: {
      type: String,
      default: DEFAULT_DEMO_STATE.changedBy,
    },
    changedAt: {
      type: Number,
      default: DEFAULT_DEMO_STATE.changedAt,
    },
    heartbeatAt: {
      type: Number,
      default: DEFAULT_DEMO_STATE.heartbeatAt,
    },
    instanceId: {
      type: String,
      default: DEFAULT_DEMO_STATE.instanceId,
    },
    enabled: {
      type: Boolean,
      default: DEFAULT_DEMO_STATE.enabled,
    },
    lastReconcileAt: {
      type: Number,
      default: DEFAULT_DEMO_STATE.lastReconcileAt,
    },
    lastReconcileOk: {
      type: Boolean,
      default: DEFAULT_DEMO_STATE.lastReconcileOk,
    },
    lastMismatches: {
      type: [mismatchSchema],
      default: () => [],
    },
    flattenRequestedAt: {
      type: Number,
      default: DEFAULT_DEMO_STATE.flattenRequestedAt,
    },
    flattenRequestedBy: {
      type: String,
      default: DEFAULT_DEMO_STATE.flattenRequestedBy,
    },
    flattenHandledAt: {
      type: Number,
      default: DEFAULT_DEMO_STATE.flattenHandledAt,
    },
    flattenResult: {
      type: String,
      enum: [...DEMO_FLATTEN_RESULTS, null],
      default: DEFAULT_DEMO_STATE.flattenResult,
    },
  },
  { timestamps: false, minimize: false }
);

traderDemoStateSchema.index({ key: 1 }, { unique: true });

export const TraderDemoStateModel =
  (mongoose.models.TraderDemoStateModel as mongoose.Model<ITraderDemoState>) ||
  mongoose.model<ITraderDemoState>('TraderDemoStateModel', traderDemoStateSchema, 'traderdemostate');
