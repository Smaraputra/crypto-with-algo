import { liveTradeFigures } from './figures';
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
  /** Per book, over the same closed rows. meanNetPctOfMargin averages netPctOfMargin over the rows that have it, null when none. */
  byBook: Record<string, LiveBookSummary>;
}

export interface LiveBookSummary {
  closed: number;
  withResult: number;
  wins: number;
  losses: number;
  flat: number;
  /** Net of the trades with a result, in USDT. Null while the book has none (never a fabricated 0). */
  net: number | null;
  meanNetPctOfMargin: number | null;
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
  const books: Record<string, Omit<LiveBookSummary, 'net'> & { net: number; pctSum: number; pctCount: number }> = {};

  for (const row of finished) {
    if (row.closeSeq === null || row.closeSeq === undefined) {
      continue;
    }
    closed += 1;

    const cause = row.closeCause ?? 'unknown';
    byCause[cause] = (byCause[cause] ?? 0) + 1;

    const book = (books[row.book] ??= {
      closed: 0,
      withResult: 0,
      wins: 0,
      losses: 0,
      flat: 0,
      net: 0,
      meanNetPctOfMargin: null,
      pctSum: 0,
      pctCount: 0,
    });
    book.closed += 1;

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
      book.withResult += 1;
      book.net += row.result.net;
      const pct = liveTradeFigures(row).netPctOfMargin;
      if (pct !== null) {
        book.pctSum += pct;
        book.pctCount += 1;
      }

      if (row.result.net > 0) {
        wins += 1;
        book.wins += 1;
      } else if (row.result.net < 0) {
        losses += 1;
        book.losses += 1;
      } else {
        flat += 1;
        book.flat += 1;
      }

      if (hasRecovery) {
        recoveryNet += row.result.net;
      }

      if (row.result.fundingMissing) {
        anyFundingMissing = true;
      }
    }
  }

  const byBook: Record<string, LiveBookSummary> = {};
  for (const [name, b] of Object.entries(books)) {
    byBook[name] = {
      closed: b.closed,
      withResult: b.withResult,
      wins: b.wins,
      losses: b.losses,
      flat: b.flat,
      net: b.withResult > 0 ? b.net : null,
      meanNetPctOfMargin: b.pctCount > 0 ? b.pctSum / b.pctCount : null,
    };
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
    byBook,
  };
}
