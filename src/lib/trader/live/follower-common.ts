/**
 * What one pass of the leveraged follower works with: its dependencies and the little it remembers
 * from one pass to the next.
 */
import type { FollowerStorePort, FollowerVenuePort, MarketPort, PaperPort } from './ports';
import type { LiveSizingConfig } from './sizing';
import type { TradeDeps } from './trade-common';
import type { LiveConfig } from './types';

export interface FollowerDeps extends Omit<TradeDeps, 'flatSeenAt'> {
  venue: FollowerVenuePort;
  store: FollowerStorePort;
  /** The paper trader, read only. */
  paper: PaperPort;
  /** The venue's filter and the account's first bracket of each coin. */
  market: MarketPort;
  /** The follower's limits. */
  live: LiveConfig;
  /** True only when the server's switch is on. Anything else is a dry run: no order is sent. */
  enabled: boolean;
  /** Sizing limits. The owner's defaults when absent. */
  sizing?: LiveSizingConfig;
  /** Writes one row of the audit trail. It never throws. */
  audit(kind: string, symbol: string | null, detail: Record<string, unknown>): Promise<void>;
}

/** The dependencies every step of a pass gets: the follower's plus its flat memory. */
export type FollowerStepDeps = FollowerDeps & Pick<TradeDeps, 'flatSeenAt'>;

/** What a follower remembers between passes. Lost on a restart, and nothing rests on it surviving one. */
export interface FollowerMemory {
  /** When each reconcile finding was first seen, by `${kind}|${symbol}`. */
  findings: Map<string, number>;
  /** When a trade of each coin last changed in a pass. */
  touched: Map<string, number>;
  /** The coins last stored as holding a position without a stop, joined with a comma. Null before the first write. */
  nakedKey: string | null;
  /** When the reconcile outcome was last stored, and what was stored (the finding keys, joined). */
  reconcileAt: number | null;
  reconcileKey: string | null;
  /** When each open or protected trade's coin was first read flat, by trade id. The flat-confirm wait of the steps. */
  flatSeenAt: Map<string, number>;
  /** Finished trades whose result was given up, each logged and audited once. */
  resultGivenUp: Set<string>;
  /** When the account was first read clean during the pending flatten, by its request time. */
  flattenCleanAt: { requestedAt: number; t: number } | null;
}

export function newFollowerMemory(): FollowerMemory {
  return {
    findings: new Map(),
    touched: new Map(),
    nakedKey: null,
    reconcileAt: null,
    reconcileKey: null,
    flatSeenAt: new Map(),
    resultGivenUp: new Set(),
    flattenCleanAt: null,
  };
}
