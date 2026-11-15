import mongoose, { Schema, type Document } from 'mongoose';
import {
  DEFAULT_ENGINE_STATE,
  TRADER_STATE_KEY,
  type TraderEngineState,
} from '@/lib/trader/types';

export interface ITraderState extends Document, TraderEngineState {
  updatedAt?: Date;
}

const traderStateSchema = new Schema<ITraderState>(
  {
    key: { type: String, required: true, enum: [TRADER_STATE_KEY], default: TRADER_STATE_KEY },
    paused: { type: Boolean, required: true, default: DEFAULT_ENGINE_STATE.paused },
    killed: { type: Boolean, required: true, default: DEFAULT_ENGINE_STATE.killed },
    changedBy: { type: String, default: DEFAULT_ENGINE_STATE.changedBy },
    changedAt: { type: Number, default: DEFAULT_ENGINE_STATE.changedAt },
    evaluateNowRequestedAt: { type: Number, default: DEFAULT_ENGINE_STATE.evaluateNowRequestedAt },
    flattenRequestedAt: { type: Number, default: DEFAULT_ENGINE_STATE.flattenRequestedAt },
    flattenHandledAt: { type: Number, default: DEFAULT_ENGINE_STATE.flattenHandledAt },
    lastEvaluatedBarT: { type: Number, default: DEFAULT_ENGINE_STATE.lastEvaluatedBarT },
    heartbeatAt: { type: Number, default: DEFAULT_ENGINE_STATE.heartbeatAt },
    engineVersion: { type: Number, default: DEFAULT_ENGINE_STATE.engineVersion },
    leaseOwner: { type: String, default: null },
    leaseAt: { type: Number, default: null },
  },
  { timestamps: { createdAt: false, updatedAt: true }, minimize: false }
);

traderStateSchema.index({ key: 1 }, { unique: true });

export const TraderState =
  (mongoose.models.TraderState as mongoose.Model<ITraderState>) ||
  mongoose.model<ITraderState>('TraderState', traderStateSchema, 'traderstate');
