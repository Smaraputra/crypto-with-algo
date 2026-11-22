import React from 'react';
import { StateNotice } from '@/components/kit';
import { cn } from '@/lib/utils';
import type { OpenPositionRow } from '@/lib/trader/web/views';
import { directionClass, formatDuration, formatPct, formatPrice, formatUsdt } from './format';

/** Time to the time stop. A time stop already reached reads "due" (the engine closes it at its next tick), never a negative or "under 1m". */
export function timeLeft(timeStopAt: number, nowMs: number): string {
  return timeStopAt <= nowMs ? 'due' : formatDuration(timeStopAt - nowMs);
}
import { bookTag } from './labels';
import { Withheld } from './Withheld';
import { TrailLink } from './TrailLink';

export interface PositionsTableProps {
  rows: OpenPositionRow[];
  nowMs: number;
  caption: string;
  className?: string;
}

const BOOK_ORDER = [
  'control',
  'p1a',
  'manual',
  't80',
  't80d',
  'pc90',
  'pc90d',
  'mt90',
  'mt90d',
  'stf',
  'stfd',
  't80t',
  't80e',
  't80x',
  'pc90p',
  't80ep',
] as const;

function compareRows(a: OpenPositionRow, b: OpenPositionRow): number {
  const aIdx = BOOK_ORDER.indexOf(a.position.book as (typeof BOOK_ORDER)[number]);
  const bIdx = BOOK_ORDER.indexOf(b.position.book as (typeof BOOK_ORDER)[number]);
  const rankA = aIdx === -1 ? 999 : aIdx;
  const rankB = bIdx === -1 ? 999 : bIdx;
  if (rankA !== rankB) {
    return rankA - rankB;
  }
  const entryA = a.position.entryT ?? 0;
  const entryB = b.position.entryT ?? 0;
  return entryA - entryB;
}

export function PositionsTable({ rows, nowMs, caption, className }: PositionsTableProps) {
  if (rows.length === 0) {
    return (
      <StateNotice
        kind="empty"
        title="No open positions."
        description="The engine enters at a 4h close when a rule signals."
        className={className}
      />
    );
  }

  const sorted = [...rows].sort(compareRows);

  return (
    <div className={cn('space-y-4', className)}>
      {/* Desktop real table */}
      <div className="hidden md:block overflow-x-auto rounded-[14px] border border-line bg-card">
        <table className="w-full text-left border-collapse">
          <caption className="sr-only">{caption}</caption>
          <thead>
            <tr className="border-b border-line text-[13px] font-semibold text-muted-foreground">
              <th scope="col" className="py-3.5 px-4">
                Rule
              </th>
              <th scope="col" className="py-3.5 px-4">
                Coin
              </th>
              <th scope="col" className="py-3.5 px-4">
                Side
              </th>
              <th scope="col" className="py-3.5 px-4 text-right">
                Entry
              </th>
              <th scope="col" className="py-3.5 px-4 text-right">
                Mark
              </th>
              <th scope="col" className="py-3.5 px-4 text-right">
                Unrealised
              </th>
              <th scope="col" className="py-3.5 px-4 text-right">
                Stop
              </th>
              <th scope="col" className="py-3.5 px-4 text-right">
                Time left
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line text-[14px]">
            {sorted.map((row) => {
              const pos = row.position;
              const isEntryOnly = row.access === 'entry-only';
              const sideLabel = pos.side === 'long' ? 'Long' : 'Short';
              const withheldReason = pos.book === 'p1a' ? 'p1a-rule' : 'pairs';

              const stopVal = (pos.exitPlan as { stopPrice?: number | null })?.stopPrice;
              const hasStop = typeof stopVal === 'number';

              const timeStopAt = pos.exitPlan?.timeStopAt;
              const hasTimeStop = typeof timeStopAt === 'number';

              return (
                <tr key={pos.positionId} className="hover:bg-muted/40 transition-colors">
                  <td className="py-3.5 px-4 font-semibold text-foreground">
                    {bookTag(pos.book)}
                  </td>
                  <td className="py-3.5 px-4 text-foreground font-medium">
                    <TrailLink book={pos.book} positionId={pos.positionId} symbol={pos.symbol} />
                  </td>
                  <td className="py-3.5 px-4 text-foreground">
                    {sideLabel}
                  </td>
                  <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
                    {formatPrice(pos.entryPrice)}
                  </td>
                  <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
                    {isEntryOnly ? (
                      <Withheld reason={withheldReason} />
                    ) : (
                      formatPrice(row.mark)
                    )}
                  </td>
                  <td className="py-3.5 px-4 text-right font-sans tabular-nums">
                    {isEntryOnly ? (
                      <Withheld reason={withheldReason} />
                    ) : (
                      <div className="flex flex-col items-end">
                        <span className={cn('font-sans tabular-nums font-medium', directionClass(row.unrealisedUsdt))}>
                          {formatUsdt(row.unrealisedUsdt, { signed: true })}
                        </span>
                        <span className={cn('font-sans tabular-nums text-[12px]', directionClass(row.unrealisedPct))}>
                          {formatPct(row.unrealisedPct, { signed: true })}
                        </span>
                      </div>
                    )}
                  </td>
                  <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
                    {isEntryOnly ? (
                      <Withheld reason={withheldReason} />
                    ) : hasStop ? (
                      formatPrice(stopVal)
                    ) : (
                      <span className="text-muted-foreground">n/a</span>
                    )}
                  </td>
                  <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
                    {hasTimeStop ? (
                      timeLeft(timeStopAt, nowMs)
                    ) : (
                      <span className="text-muted-foreground">n/a</span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {/* Phone stacked cards */}
      <div className="md:hidden space-y-3">
        {sorted.map((row) => {
          const pos = row.position;
          const isEntryOnly = row.access === 'entry-only';
          const sideLabel = pos.side === 'long' ? 'Long' : 'Short';
          const withheldReason = pos.book === 'p1a' ? 'p1a-rule' : 'pairs';

          const stopVal = (pos.exitPlan as { stopPrice?: number | null })?.stopPrice;
          const hasStop = typeof stopVal === 'number';

          const timeStopAt = pos.exitPlan?.timeStopAt;
          const hasTimeStop = typeof timeStopAt === 'number';

          return (
            <div
              key={pos.positionId}
              data-testid={`position-card-${pos.positionId}`}
              className="bg-card rounded-[14px] p-4 border border-line flex flex-col gap-3"
            >
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <span className="text-[16px] font-semibold text-foreground">
                    <TrailLink book={pos.book} positionId={pos.positionId} symbol={pos.symbol} />
                  </span>
                  <span className="text-ink-2 text-[13px] font-medium">
                    {bookTag(pos.book)}
                  </span>
                </div>
                <span className="text-[14px] text-foreground font-medium">
                  {sideLabel}
                </span>
              </div>

              <dl className="grid grid-cols-2 gap-2 text-[14px]">
                <div>
                  <dt className="text-muted-foreground text-[12px]">Entry</dt>
                  <dd className="font-sans tabular-nums text-foreground">
                    {formatPrice(pos.entryPrice)}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground text-[12px]">Mark</dt>
                  <dd className="font-sans tabular-nums text-foreground">
                    {isEntryOnly ? (
                      <Withheld reason={withheldReason} />
                    ) : (
                      formatPrice(row.mark)
                    )}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground text-[12px]">Stop</dt>
                  <dd className="font-sans tabular-nums text-foreground">
                    {isEntryOnly ? (
                      <Withheld reason={withheldReason} />
                    ) : hasStop ? (
                      formatPrice(stopVal)
                    ) : (
                      <span className="text-muted-foreground">n/a</span>
                    )}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground text-[12px]">Time left</dt>
                  <dd className="font-sans tabular-nums text-foreground">
                    {hasTimeStop ? (
                      timeLeft(timeStopAt, nowMs)
                    ) : (
                      <span className="text-muted-foreground">n/a</span>
                    )}
                  </dd>
                </div>
                <div className="col-span-2">
                  <dt className="text-muted-foreground text-[12px]">Unrealised</dt>
                  <dd className="font-sans tabular-nums">
                    {isEntryOnly ? (
                      <Withheld reason={withheldReason} />
                    ) : (
                      <div className="flex items-center gap-2">
                        <span className={cn('font-sans tabular-nums font-medium', directionClass(row.unrealisedUsdt))}>
                          {formatUsdt(row.unrealisedUsdt, { signed: true })}
                        </span>
                        <span className={cn('font-sans tabular-nums text-[12px]', directionClass(row.unrealisedPct))}>
                          ({formatPct(row.unrealisedPct, { signed: true })})
                        </span>
                      </div>
                    )}
                  </dd>
                </div>
              </dl>
            </div>
          );
        })}
      </div>
    </div>
  );
}
