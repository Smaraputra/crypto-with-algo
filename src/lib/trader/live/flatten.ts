/**
 * The operator's flatten: close everything the account holds and leave nothing resting.
 */
import type { FollowerDeps, FollowerMemory } from './follower-common';
import type { VenueSnapshot } from './ports';
import type { LiveFlattenResult, LiveState, LiveTradeRecord } from './types';

/** 'working' while the flatten goes on, otherwise the result it was marked handled with. */
export type FlattenProgress = 'working' | LiveFlattenResult;

/**
 * One pass of a pending flatten request. The follower calls it only while a request is pending.
 */
export async function flattenStep(
  _deps: FollowerDeps,
  _memory: FollowerMemory,
  _state: LiveState,
  _snapshot: VenueSnapshot,
  _active: readonly LiveTradeRecord[]
): Promise<FlattenProgress> {
  throw new Error('flattenStep is not built yet');
}
