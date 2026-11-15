import type { LocalSession } from '@/lib/market-sessions';
import { getLocalSession } from '@/lib/market-sessions';
import type { RatioPoint } from '@/lib/signals/lab/factors';
import type { PositioningState } from '@/lib/signals/state/positioning';
import { positioningState } from '@/lib/signals/state/positioning';
import type { ReleaseEvent } from '@/lib/signals/state/releases';
import { releaseWindowAt } from '@/lib/signals/state/releases';

export interface MarketState {
  asOf: number;
  volatility: { state: 'high' | 'normal' | null };
  release: { event: ReleaseEvent; atMs: number } | null;
  positioning: PositioningState;
  session: LocalSession;
}

export function assembleMarketState(input: {
  nowMs: number;
  regimeHigh: boolean | null;
  points: readonly RatioPoint[];
}): MarketState {
  return {
    asOf: input.nowMs,
    volatility: {
      state:
        input.regimeHigh === null
          ? null
          : input.regimeHigh
            ? 'high'
            : 'normal',
    },
    release: releaseWindowAt(input.nowMs),
    positioning: positioningState(input.points, input.nowMs),
    session: getLocalSession(input.nowMs),
  };
}
