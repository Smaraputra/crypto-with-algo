import mongoose, { Schema, type Document } from 'mongoose';
import {
  DEFAULT_SIGNAL_STATE,
  SIGNAL_MODES,
  TRADER_SIGNAL_STATE_KEY,
  type TraderSignalState,
} from '@/lib/trader/signals/types';

export interface ITraderSignalState extends Document, TraderSignalState {}

const traderSignalStateSchema = new Schema<ITraderSignalState>(
  {
    key: {
      type: String,
      required: true,
      enum: [TRADER_SIGNAL_STATE_KEY],
      default: TRADER_SIGNAL_STATE_KEY,
    },
    heartbeatAt: {
      type: Number,
      default: DEFAULT_SIGNAL_STATE.heartbeatAt,
    },
    instanceId: {
      type: String,
      default: DEFAULT_SIGNAL_STATE.instanceId,
    },
    mode: {
      type: String,
      enum: [...SIGNAL_MODES, null],
      default: DEFAULT_SIGNAL_STATE.mode,
    },
    muted: {
      type: Boolean,
      required: true,
      default: DEFAULT_SIGNAL_STATE.muted,
    },
    mutedBy: {
      type: String,
      default: DEFAULT_SIGNAL_STATE.mutedBy,
    },
    mutedAt: {
      type: Number,
      default: DEFAULT_SIGNAL_STATE.mutedAt,
    },
    sinceT: {
      type: Number,
      default: DEFAULT_SIGNAL_STATE.sinceT,
    },
    legendMessageId: {
      type: Number,
      default: DEFAULT_SIGNAL_STATE.legendMessageId,
    },
    lastSendOkAt: {
      type: Number,
      default: DEFAULT_SIGNAL_STATE.lastSendOkAt,
    },
    lastError: {
      type: String,
      default: DEFAULT_SIGNAL_STATE.lastError,
    },
  },
  { timestamps: false, minimize: false }
);

traderSignalStateSchema.index({ key: 1 }, { unique: true });

export const TraderSignalStateModel =
  (mongoose.models.TraderSignalStateModel as mongoose.Model<ITraderSignalState>) ||
  mongoose.model<ITraderSignalState>('TraderSignalStateModel', traderSignalStateSchema, 'tradersignalstate');
