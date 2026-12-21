'use client';

import React, { useState } from 'react';
import { StateNotice } from '@/components/kit';
import { cn } from '@/lib/utils';
import type { TraderBook } from '@/lib/trader/types';
import type { OpenPositionRow } from '@/lib/trader/web/views';
import { directionClass, formatDuration, formatPct, formatPrice, formatUsdt } from './format';
import { bookTag } from './labels';
import { Withheld } from './Withheld';
import { TrailLink } from './TrailLink';

/** Time to the time stop. A time stop already reached reads "due" (the engine closes it at its next tick), never a negative or "under 1m". */
export function timeLeft(timeStopAt: number, nowMs: number): string {
  return timeStopAt <= nowMs ? 'due' : formatDuration(timeStopAt - nowMs);
}

export interface PositionsTableProps {
  rows: OpenPositionRow[];
  nowMs: number;
  caption: string;
  /** Groups the rows under one collapsible body per book (the overview); unset keeps the flat table. */
  groupByBook?: boolean;
  /**
   * 'compact' is the overview panel form: always grouped, four columns (Coin, Side, Unrealised, Time left),
   * the group header also reads the book's summed unrealised for a full-access group.
   */
  variant?: 'full' | 'compact';
  /** Pair progress of each withheld book, from the overview's book rows, for the group header's note. */
  pairsByBook?: Partial<Record<TraderBook, { closed: number; min: number }>>;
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

function withheldReasonOf(book: string): 'p1a-rule' | 'pairs' {
  return book === 'p1a' ? 'p1a-rule' : 'pairs';
}

function stopPriceOf(row: OpenPositionRow): number | null {
  const stopVal = (row.position.exitPlan as { stopPrice?: number | null })?.stopPrice;
  return typeof stopVal === 'number' ? stopVal : null;
}

function timeStopOf(row: OpenPositionRow): number | null {
  const timeStopAt = row.position.exitPlan?.timeStopAt;
  return typeof timeStopAt === 'number' ? timeStopAt : null;
}

function RowCells({ row, nowMs }: { row: OpenPositionRow; nowMs: number }) {
  const pos = row.position;
  const isEntryOnly = row.access === 'entry-only';
  const stopVal = stopPriceOf(row);
  const timeStopAt = timeStopOf(row);
  return (
    <tr key={pos.positionId} className="hover:bg-muted/40 transition-colors">
      <td className="py-3.5 px-4 font-semibold text-foreground">
        {bookTag(pos.book)}
      </td>
      <td className="py-3.5 px-4 text-foreground font-medium">
        <TrailLink book={pos.book} positionId={pos.positionId} symbol={pos.symbol} />
      </td>
      <td className="py-3.5 px-4 text-foreground">
        {pos.side === 'long' ? 'Long' : 'Short'}
      </td>
      <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
        {formatPrice(pos.entryPrice)}
      </td>
      {isEntryOnly ? (
        <td colSpan={3} className="py-3.5 px-4 text-right font-sans tabular-nums">
          <Withheld reason={withheldReasonOf(pos.book)} />
        </td>
      ) : (
        <>
          <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
            {formatPrice(row.mark)}
          </td>
          <td className="py-3.5 px-4 text-right font-sans tabular-nums">
            <div className="flex flex-col items-end">
              <span className={cn('font-sans tabular-nums font-medium', directionClass(row.unrealisedUsdt))}>
                {formatUsdt(row.unrealisedUsdt, { signed: true })}
              </span>
              <span className={cn('font-sans tabular-nums text-[12px]', directionClass(row.unrealisedPct))}>
                {formatPct(row.unrealisedPct, { signed: true })}
              </span>
            </div>
          </td>
          <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
            {stopVal !== null ? (
              formatPrice(stopVal)
            ) : (
              <span className="text-muted-foreground">n/a</span>
            )}
          </td>
        </>
      )}
      <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
        {timeStopAt !== null ? (
          timeLeft(timeStopAt, nowMs)
        ) : (
          <span className="text-muted-foreground">n/a</span>
        )}
      </td>
    </tr>
  );
}

function CompactRowCells({ row, nowMs }: { row: OpenPositionRow; nowMs: number }) {
  const pos = row.position;
  const isEntryOnly = row.access === 'entry-only';
  const timeStopAt = timeStopOf(row);
  return (
    <tr key={pos.positionId} className="hover:bg-muted/40 transition-colors">
      <td className="py-3.5 px-4 text-foreground font-medium">
        <TrailLink book={pos.book} positionId={pos.positionId} symbol={pos.symbol} />
      </td>
      <td className="py-3.5 px-4 text-foreground">
        {pos.side === 'long' ? 'Long' : 'Short'}
      </td>
      {isEntryOnly ? (
        <td className="py-3.5 px-4 text-right font-sans tabular-nums">
          <Withheld reason={withheldReasonOf(pos.book)} />
        </td>
      ) : (
        <td className="py-3.5 px-4 text-right font-sans tabular-nums">
          <div className="flex flex-col items-end">
            <span className={cn('font-sans tabular-nums font-medium', directionClass(row.unrealisedUsdt))}>
              {formatUsdt(row.unrealisedUsdt, { signed: true })}
            </span>
            <span className={cn('font-sans tabular-nums text-[12px]', directionClass(row.unrealisedPct))}>
              {formatPct(row.unrealisedPct, { signed: true })}
            </span>
          </div>
        </td>
      )}
      <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
        {timeStopAt !== null ? (
          timeLeft(timeStopAt, nowMs)
        ) : (
          <span className="text-muted-foreground">n/a</span>
        )}
      </td>
    </tr>
  );
}

function RowCard({ row, nowMs }: { row: OpenPositionRow; nowMs: number }) {
  const pos = row.position;
  const isEntryOnly = row.access === 'entry-only';
  const stopVal = stopPriceOf(row);
  const timeStopAt = timeStopOf(row);
  return (
    <div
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
          {pos.side === 'long' ? 'Long' : 'Short'}
        </span>
      </div>

      <dl className="grid grid-cols-2 gap-2 text-[14px]">
        <div>
          <dt className="text-muted-foreground text-[12px]">Entry</dt>
          <dd className="font-sans tabular-nums text-foreground">
            {formatPrice(pos.entryPrice)}
          </dd>
        </div>
        {isEntryOnly ? (
          <div className="col-span-2">
            <dd className="font-sans tabular-nums">
              <Withheld reason={withheldReasonOf(pos.book)} />
            </dd>
          </div>
        ) : (
          <>
            <div>
              <dt className="text-muted-foreground text-[12px]">Mark</dt>
              <dd className="font-sans tabular-nums text-foreground">
                {formatPrice(row.mark)}
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground text-[12px]">Stop</dt>
              <dd className="font-sans tabular-nums text-foreground">
                {stopVal !== null ? (
                  formatPrice(stopVal)
                ) : (
                  <span className="text-muted-foreground">n/a</span>
                )}
              </dd>
            </div>
          </>
        )}
        <div>
          <dt className="text-muted-foreground text-[12px]">Time left</dt>
          <dd className="font-sans tabular-nums text-foreground">
            {timeStopAt !== null ? (
              timeLeft(timeStopAt, nowMs)
            ) : (
              <span className="text-muted-foreground">n/a</span>
            )}
          </dd>
        </div>
        {!isEntryOnly && (
          <div className="col-span-2">
            <dt className="text-muted-foreground text-[12px]">Unrealised</dt>
            <dd className="font-sans tabular-nums">
              <div className="flex items-center gap-2">
                <span className={cn('font-sans tabular-nums font-medium', directionClass(row.unrealisedUsdt))}>
                  {formatUsdt(row.unrealisedUsdt, { signed: true })}
                </span>
                <span className={cn('font-sans tabular-nums text-[12px]', directionClass(row.unrealisedPct))}>
                  ({formatPct(row.unrealisedPct, { signed: true })})
                </span>
              </div>
            </dd>
          </div>
        )}
      </dl>
    </div>
  );
}

interface BookGroup {
  book: string;
  rows: OpenPositionRow[];
}

function GroupHeader({ group, pairsByBook, expanded, controlsId, showSum = false, onToggle }: {
  group: BookGroup;
  pairsByBook?: Partial<Record<TraderBook, { closed: number; min: number }>>;
  expanded: boolean;
  controlsId: string;
  showSum?: boolean;
  onToggle: () => void;
}) {
  const book = group.book as TraderBook;
  const entryOnly = group.rows.every((r) => r.access === 'entry-only');
  const long = group.rows.filter((r) => r.position.side === 'long').length;
  const short = group.rows.length - long;
  const unrealisedSum = !showSum || entryOnly
    ? null
    : group.rows.reduce((s, r) => s + (typeof r.unrealisedUsdt === 'number' ? r.unrealisedUsdt : 0), 0);
  return (
    <>
      <button
        type="button"
        aria-expanded={expanded}
        aria-controls={controlsId}
        onClick={onToggle}
        className="min-h-[44px] text-left font-semibold text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring rounded-[4px]"
      >
        {bookTag(group.book)}, {group.rows.length} open, {long} long, {short} short
        {unrealisedSum !== null ? (
          <span className={cn('ml-2 font-sans tabular-nums font-medium', directionClass(unrealisedSum))}>
            {formatUsdt(unrealisedSum, { signed: true })}
          </span>
        ) : null}
      </button>
      {entryOnly && (
        <Withheld
          reason={withheldReasonOf(group.book)}
          pairs={pairsByBook?.[book] ?? null}
          className="ml-2 text-[13px]"
        />
      )}
    </>
  );
}

export function PositionsTable({ rows, nowMs, caption, groupByBook = false, variant = 'full', pairsByBook, className }: PositionsTableProps) {
  const compact = variant === 'compact';
  const grouped = groupByBook || compact;
  // The books the user toggled; a full-access book starts open, an entry-only one starts closed.
  const [toggled, setToggled] = useState<ReadonlySet<string>>(new Set());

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

  const groups: BookGroup[] = [];
  if (grouped) {
    const byBook = new Map<string, OpenPositionRow[]>();
    for (const row of sorted) {
      const list = byBook.get(row.position.book) ?? [];
      list.push(row);
      byBook.set(row.position.book, list);
    }
    const orderedBooks = [
      ...BOOK_ORDER.filter((b) => byBook.has(b)),
      ...[...byBook.keys()].filter((b) => !(BOOK_ORDER as readonly string[]).includes(b)),
    ];
    for (const book of orderedBooks) groups.push({ book, rows: byBook.get(book) as OpenPositionRow[] });
  }

  const isExpanded = (group: BookGroup): boolean => {
    // Compact starts everything collapsed (one header line per group); the full form opens full-access books.
    if (compact) return toggled.has(group.book);
    const startsOpen = group.rows.some((r) => r.access === 'full');
    return startsOpen !== toggled.has(group.book);
  };

  const toggleGroup = (group: BookGroup) => {
    setToggled((prev) => {
      const next = new Set(prev);
      if (next.has(group.book)) next.delete(group.book);
      else next.add(group.book);
      return next;
    });
  };

  if (!grouped) {
    return (
      <div className={cn('space-y-4', className)}>
        {/* Desktop real table */}
        <div className="hidden md:block overflow-x-auto rounded-[14px] border border-line bg-card">
          <table className="w-full text-left border-collapse">
            <caption className="sr-only">{caption}</caption>
            <thead>
              <tr className="border-b border-line text-[13px] font-semibold text-muted-foreground">
                <th scope="col" className="py-3.5 px-4">Rule</th>
                <th scope="col" className="py-3.5 px-4">Coin</th>
                <th scope="col" className="py-3.5 px-4">Side</th>
                <th scope="col" className="py-3.5 px-4 text-right">Entry</th>
                <th scope="col" className="py-3.5 px-4 text-right">Mark</th>
                <th scope="col" className="py-3.5 px-4 text-right">Unrealised</th>
                <th scope="col" className="py-3.5 px-4 text-right">Stop</th>
                <th scope="col" className="py-3.5 px-4 text-right">Time left</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line text-[14px]">
              {sorted.map((row) => <RowCells key={row.position.positionId} row={row} nowMs={nowMs} />)}
            </tbody>
          </table>
        </div>

        {/* Phone stacked cards */}
        <div className="md:hidden space-y-3">
          {sorted.map((row) => <RowCard key={row.position.positionId} row={row} nowMs={nowMs} />)}
        </div>
      </div>
    );
  }

  return (
    <div className={cn('space-y-4', className)}>
      {/* Desktop real table, one body per book (the compact form shows it at every width, scrolled in a region) */}
      <div
        role={compact ? 'region' : undefined}
        aria-label={compact ? 'Open positions' : undefined}
        tabIndex={compact ? 0 : undefined}
        className={cn(
          'overflow-x-auto rounded-[14px] border border-line bg-card focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring',
          compact ? 'max-h-[640px] overflow-y-auto' : 'hidden md:block'
        )}
      >
        <table className="w-full text-left border-collapse">
          <caption className="sr-only">{caption}</caption>
          <thead>
            <tr className="border-b border-line text-[13px] font-semibold text-muted-foreground">
              {compact ? null : <th scope="col" className="py-3.5 px-4">Rule</th>}
              <th scope="col" className="py-3.5 px-4">Coin</th>
              <th scope="col" className="py-3.5 px-4">Side</th>
              {compact ? null : <th scope="col" className="py-3.5 px-4 text-right">Entry</th>}
              {compact ? null : <th scope="col" className="py-3.5 px-4 text-right">Mark</th>}
              <th scope="col" className="py-3.5 px-4 text-right">Unrealised</th>
              {compact ? null : <th scope="col" className="py-3.5 px-4 text-right">Stop</th>}
              <th scope="col" className="py-3.5 px-4 text-right">Time left</th>
            </tr>
          </thead>
          {groups.map((group) => {
            const expanded = isExpanded(group);
            const bodyId = `positions-group-${group.book}`;
            return (
              <tbody key={group.book} id={bodyId} className="divide-y divide-line text-[14px] border-t border-line">
                <tr>
                  <th colSpan={compact ? 4 : 8} scope="rowgroup" className="py-1.5 px-4 text-left align-middle">
                    <GroupHeader
                      group={group}
                      pairsByBook={pairsByBook}
                      expanded={expanded}
                      controlsId={bodyId}
                      showSum={compact}
                      onToggle={() => toggleGroup(group)}
                    />
                  </th>
                </tr>
                {expanded && group.rows.map((row) =>
                  compact ? (
                    <CompactRowCells key={row.position.positionId} row={row} nowMs={nowMs} />
                  ) : (
                    <RowCells key={row.position.positionId} row={row} nowMs={nowMs} />
                  )
                )}
              </tbody>
            );
          })}
        </table>
      </div>

      {/* Phone stacked cards, one section per book (the compact table scrolls inside its panel instead) */}
      <div className={cn('space-y-3', compact ? 'hidden' : 'md:hidden')}>
        {groups.map((group) => {
          const expanded = isExpanded(group);
          const listId = `positions-cards-${group.book}`;
          return (
            <div key={group.book} className="space-y-2">
              <div className="px-1">
                <GroupHeader
                  group={group}
                  pairsByBook={pairsByBook}
                  expanded={expanded}
                  controlsId={listId}
                  onToggle={() => toggleGroup(group)}
                />
              </div>
              <div id={listId} className="space-y-3">
                {expanded && group.rows.map((row) => <RowCard key={row.position.positionId} row={row} nowMs={nowMs} />)}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
