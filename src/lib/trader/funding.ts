import { fundingPayment } from './margin';
import type {
  TraderAuditRecord,
  TraderFundingRecord,
  TraderPositionRecord,
} from './types';

/** One realised settlement of the venue. markPrice is NaN when the venue row carries none. */
export interface FundingRow {
  fundingTime: number;
  rate: number;
  markPrice: number;
}

export interface FundingStore {
  insertFunding(rec: TraderFundingRecord): Promise<boolean>;
  sumFunding(positionId: string): Promise<number>;
  updateOpenPosition(positionId: string, patch: { funding?: number }): Promise<boolean>;
  applyLateFunding(positionId: string, amount: number, expectedFunding?: number): Promise<boolean>;
  appendAudit(row: TraderAuditRecord): Promise<void>;
}

export interface FundingDeps {
  store: FundingStore;
  /** Realised settlements of a symbol with startTime <= fundingTime <= endTime, ascending. */
  fetchFunding: (symbol: string, startTime: number, endTime: number) => Promise<FundingRow[]>;
  sleep: (ms: number) => Promise<void>;
  engineVersion: number;
}

/** The venue stamps a settlement a few milliseconds after its nominal time. This is the nominal time: fundingTime rounded to the nearest minute. */
export function nominalFundingTime(fundingTime: number): number {
  if (typeof fundingTime !== 'number' || !Number.isFinite(fundingTime)) {
    throw new RangeError('fundingTime must be a finite number');
  }
  const rounded = Math.round(fundingTime / 60_000) * 60_000;
  return rounded === 0 ? 0 : rounded;
}

/** The settlements a position owes: those whose nominal time T satisfies entryT < T, and T <= exitT when the position is closed, and T <= now. Input order is kept. */
export function settlementsOwed(
  position: Pick<TraderPositionRecord, 'entryT' | 'exitT' | 'status'>,
  rows: readonly FundingRow[],
  now: number
): FundingRow[] {
  const result: FundingRow[] = [];
  for (const row of rows) {
    if (
      typeof row.fundingTime !== 'number' ||
      !Number.isFinite(row.fundingTime) ||
      typeof row.rate !== 'number' ||
      !Number.isFinite(row.rate)
    ) {
      continue;
    }
    const t = nominalFundingTime(row.fundingTime);
    if (position.entryT >= t) {
      continue;
    }
    if (t > now) {
      continue;
    }
    if (position.status === 'closed') {
      if (position.exitT === null || position.exitT === undefined || t > position.exitT) {
        continue;
      }
    }
    result.push(row);
  }
  return result;
}

export interface FundingPassResult {
  /** Funding rows written in this pass. */
  charged: number;
  /** Positions whose stored funding total was corrected to the sum of their funding rows. */
  reconciled: number;
  /** Settlements skipped because no mark price was available. They are retried on the next pass. */
  skippedNoMark: number;
  errors: Array<{ symbol: string; message: string }>;
}

/**
 * One funding pass over the given positions (open ones, and closed ones recent enough to still get a late settlement).
 * marks gives the engine's own mid per symbol, used only when a settlement row carries no mark price.
 *
 * Contract for the caller: take now BEFORE reading the positions, and never run two passes at once.
 * A position read as open is charged every settlement up to now. If now were later than the read, a
 * position that closed in between would be charged a settlement it was not open for.
 */
export async function accrueFunding(
  args: {
    positions: readonly TraderPositionRecord[];
    marks: ReadonlyMap<string, number | null>;
    now: number;
    paceMs?: number;
  },
  deps: FundingDeps
): Promise<FundingPassResult> {
  if (typeof args.now !== 'number' || !Number.isFinite(args.now)) {
    throw new RangeError('now must be a finite number');
  }
  const paceMs = args.paceMs !== undefined ? args.paceMs : 250;
  if (typeof paceMs !== 'number' || !Number.isFinite(paceMs) || paceMs < 0) {
    throw new RangeError('paceMs must be a finite number >= 0');
  }

  const groups = new Map<string, TraderPositionRecord[]>();
  const seenPositionIds = new Set<string>();
  for (const pos of args.positions) {
    // A position listed twice would be reconciled twice from one stale total.
    if (seenPositionIds.has(pos.positionId)) {
      continue;
    }
    seenPositionIds.add(pos.positionId);
    let list = groups.get(pos.symbol);
    if (!list) {
      list = [];
      groups.set(pos.symbol, list);
    }
    list.push(pos);
  }

  let charged = 0;
  let reconciled = 0;
  let skippedNoMark = 0;
  const errors: Array<{ symbol: string; message: string }> = [];

  let isFirstSymbol = true;
  for (const [symbol, positions] of groups) {
    if (!isFirstSymbol && paceMs > 0) {
      await deps.sleep(paceMs);
    }
    isFirstSymbol = false;

    let earliestEntryT = positions[0].entryT;
    for (let i = 1; i < positions.length; i++) {
      if (positions[i].entryT < earliestEntryT) {
        earliestEntryT = positions[i].entryT;
      }
    }

    let rows: FundingRow[];
    try {
      rows = await deps.fetchFunding(symbol, earliestEntryT, args.now);
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      errors.push({ symbol, message });
      continue;
    }

    for (const position of positions) {
      try {
        const owed = settlementsOwed(position, rows, args.now);
        for (const row of owed) {
          let markPrice: number;
          let markSource: 'venue' | 'feed_mid';

          if (typeof row.markPrice === 'number' && Number.isFinite(row.markPrice) && row.markPrice > 0) {
            markPrice = row.markPrice;
            markSource = 'venue';
          } else {
            const feedMark = args.marks.get(symbol);
            if (typeof feedMark === 'number' && Number.isFinite(feedMark) && feedMark > 0) {
              markPrice = feedMark;
              markSource = 'feed_mid';
            } else {
              skippedNoMark += 1;
              continue;
            }
          }

          const amount = fundingPayment(position.side, position.qty, markPrice, row.rate);
          const inserted = await deps.store.insertFunding({
            positionId: position.positionId,
            book: position.book,
            symbol: position.symbol,
            // Keyed by the nominal time, so two raw stamps of one settlement are one row.
            fundingTime: nominalFundingTime(row.fundingTime),
            rate: row.rate,
            markPrice,
            markSource,
            side: position.side,
            qty: position.qty,
            amount,
            recordedAt: args.now,
          });

          if (inserted) {
            charged += 1;
            await deps.store.appendAudit({
              t: args.now,
              kind: 'funding',
              caller: 'engine',
              engineVersion: deps.engineVersion,
              book: position.book,
              symbol: position.symbol,
              detail: {
                positionId: position.positionId,
                fundingTime: nominalFundingTime(row.fundingTime),
                rate: row.rate,
                markPrice,
                markSource,
                amount,
                late: position.status === 'closed',
              },
            });
          }
        }

        if (owed.length === 0 && position.funding === 0) {
          continue;
        }

        const sum = await deps.store.sumFunding(position.positionId);
        if (Math.abs(sum - position.funding) > 1e-9) {
          let updated = false;
          if (position.status === 'open') {
            updated = await deps.store.updateOpenPosition(position.positionId, { funding: sum });
          } else if (position.status === 'closed') {
            updated = await deps.store.applyLateFunding(position.positionId, sum - position.funding, position.funding);
          }
          if (updated) {
            reconciled += 1;
          }
        }
      } catch (err) {
        const message = err instanceof Error ? err.message : String(err);
        errors.push({ symbol, message });
      }
    }
  }

  return {
    charged,
    reconciled,
    skippedNoMark,
    errors,
  };
}
