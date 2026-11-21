import type { LiveTradeRecord } from './types';

export interface LiveSummary {
  /** Finished trades read (rows with a closeSeq). */
  closed: number;
  /** Of those, how many have a result. */
  withResult: number;
  /** Trades whose result net is above 0, below 0, exactly 0. */
  wins: number;
  losses: number;
  flat: number;
  /** Sums over the trades with a result, in USDT. */
  pnl: number;
  commission: number;
  funding: number;
  net: number;
  /** Trades that carried a recovery top-up, and their summed net. */
  recoveryTrades: number;
  recoveryNet: number;
  /** Closed trades by close cause. */
  byCause: Record<string, number>;
  /** True when a result was written without its funding. */
  anyFundingMissing: boolean;
}

export function summariseLive(finished: readonly LiveTradeRecord[]): LiveSummary {
  let closed = 0;
  let withResult = 0;
  let wins = 0;
  let losses = 0;
  let flat = 0;
  let pnl = 0;
  let commission = 0;
  let funding = 0;
  let net = 0;
  let recoveryTrades = 0;
  let recoveryNet = 0;
  const byCause: Record<string, number> = {};
  let anyFundingMissing = false;

  for (const row of finished) {
    if (row.closeSeq === null || row.closeSeq === undefined) {
      continue;
    }
    closed += 1;

    const cause = row.closeCause ?? 'unknown';
    byCause[cause] = (byCause[cause] ?? 0) + 1;

    const hasRecovery = row.recovery !== null && row.recovery !== undefined;
    if (hasRecovery) {
      recoveryTrades += 1;
    }

    if (row.result !== null && row.result !== undefined) {
      withResult += 1;
      pnl += row.result.pnl;
      commission += row.result.commission;
      funding += row.result.funding;
      net += row.result.net;

      if (row.result.net > 0) {
        wins += 1;
      } else if (row.result.net < 0) {
        losses += 1;
      } else {
        flat += 1;
      }

      if (hasRecovery) {
        recoveryNet += row.result.net;
      }

      if (row.result.fundingMissing) {
        anyFundingMissing = true;
      }
    }
  }

  return {
    closed,
    withResult,
    wins,
    losses,
    flat,
    pnl,
    commission,
    funding,
    net,
    recoveryTrades,
    recoveryNet,
    byCause,
    anyFundingMissing,
  };
}
