import React from 'react';
import { StateNotice } from '@/components/kit';
import { cn } from '@/lib/utils';
import type { PositionsData } from '@/lib/trader/web/views';
import { directionClass, formatPrice, formatUsdt, formatUtcDateTime } from './format';
import { bookTag } from './labels';
import { Withheld } from './Withheld';
import { TrailLink } from './TrailLink';

export interface ClosedPositionsTableProps {
  rows: PositionsData['closed'];
  caption: string;
  className?: string;
}

export function ClosedPositionsTable({ rows, caption, className }: ClosedPositionsTableProps) {
  if (rows.length === 0) {
    return (
      <StateNotice
        kind="empty"
        title="No closed positions for this filter."
        className={className}
      />
    );
  }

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
                Exit
              </th>
              <th scope="col" className="py-3.5 px-4 text-right">
                Result
              </th>
              <th scope="col" className="py-3.5 px-4">
                Exit reason
              </th>
              <th scope="col" className="py-3.5 px-4 text-right">
                Entered
              </th>
              <th scope="col" className="py-3.5 px-4 text-right">
                Exited
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line text-[14px]">
            {rows.map((row) => {
              const pos = row.position;
              const isEntryOnly = row.access === 'entry-only';
              const sideLabel = pos.side === 'long' ? 'Long' : 'Short';
              const withheldReason = pos.book === 'p1a' ? 'p1a-rule' : 'pairs';

              const fullPos = pos as { exitPrice?: number | null; realisedPnl?: number | null };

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
                      formatPrice(fullPos.exitPrice ?? null)
                    )}
                  </td>
                  <td className="py-3.5 px-4 text-right font-sans tabular-nums">
                    {isEntryOnly ? (
                      <Withheld reason={withheldReason} />
                    ) : (
                      <span className={cn('font-sans tabular-nums font-medium', directionClass(fullPos.realisedPnl ?? null))}>
                        {formatUsdt(fullPos.realisedPnl ?? null, { signed: true })}
                      </span>
                    )}
                  </td>
                  <td className="py-3.5 px-4 text-foreground">
                    {pos.exitReason || <span className="text-muted-foreground">n/a</span>}
                  </td>
                  <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
                    {formatUtcDateTime(pos.entryT)}
                  </td>
                  <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
                    {formatUtcDateTime(pos.exitT)}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {/* Phone stacked cards */}
      <div className="md:hidden space-y-3">
        {rows.map((row) => {
          const pos = row.position;
          const isEntryOnly = row.access === 'entry-only';
          const sideLabel = pos.side === 'long' ? 'Long' : 'Short';
          const withheldReason = pos.book === 'p1a' ? 'p1a-rule' : 'pairs';
          const fullPos = pos as { exitPrice?: number | null; realisedPnl?: number | null };

          return (
            <div
              key={pos.positionId}
              data-testid={`closed-position-card-${pos.positionId}`}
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
                  <dt className="text-muted-foreground text-[12px]">Exit</dt>
                  <dd className="font-sans tabular-nums text-foreground">
                    {isEntryOnly ? (
                      <Withheld reason={withheldReason} />
                    ) : (
                      formatPrice(fullPos.exitPrice ?? null)
                    )}
                  </dd>
                </div>
                <div className="col-span-2">
                  <dt className="text-muted-foreground text-[12px]">Result</dt>
                  <dd className="font-sans tabular-nums">
                    {isEntryOnly ? (
                      <Withheld reason={withheldReason} />
                    ) : (
                      <span className={cn('font-sans tabular-nums font-medium', directionClass(fullPos.realisedPnl ?? null))}>
                        {formatUsdt(fullPos.realisedPnl ?? null, { signed: true })}
                      </span>
                    )}
                  </dd>
                </div>
                <div className="col-span-2">
                  <dt className="text-muted-foreground text-[12px]">Exit reason</dt>
                  <dd className="text-foreground">
                    {pos.exitReason || <span className="text-muted-foreground">n/a</span>}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground text-[12px]">Entered</dt>
                  <dd className="font-sans tabular-nums text-foreground">
                    {formatUtcDateTime(pos.entryT)}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground text-[12px]">Exited</dt>
                  <dd className="font-sans tabular-nums text-foreground">
                    {formatUtcDateTime(pos.exitT)}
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
