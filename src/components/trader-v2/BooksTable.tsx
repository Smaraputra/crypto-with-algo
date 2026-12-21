import React from 'react';
import Link from 'next/link';
import { cn } from '@/lib/utils';
import type { BookResult, BookRow } from '@/lib/trader/web/views';
import { directionClass, formatPct, formatUsdt } from './format';
import { PairRail } from './PairRail';
import { Withheld } from './Withheld';

export interface ResultFigureProps {
  result: BookResult;
  pairs?: { closed: number; min: number } | null;
  align?: 'left' | 'right';
  inline?: boolean;
  className?: string;
}

export function ResultFigure({
  result,
  pairs,
  align = 'right',
  inline = false,
  className,
}: ResultFigureProps) {
  if (result.basis === 'net-usdt') {
    if (inline) {
      return (
        <div className={className}>
          <span className={cn('font-sans tabular-nums font-medium', directionClass(result.value))}>
            {formatUsdt(result.value, { signed: true })}
          </span>{' '}
          <span className="text-muted-foreground text-[12px]">
            (net, {result.n} closed)
          </span>
        </div>
      );
    }
    return (
      <div className={cn('flex flex-col', align === 'right' ? 'items-end' : 'items-start', className)}>
        <span className={cn('font-sans tabular-nums font-medium', directionClass(result.value))}>
          {formatUsdt(result.value, { signed: true })}
        </span>
        <span className="text-muted-foreground text-[12px]">
          net, {result.n} closed
        </span>
      </div>
    );
  }

  if (result.basis === 'gross-pct') {
    if (inline) {
      return (
        <div className={className}>
          <span className={cn('font-sans tabular-nums font-medium', directionClass(result.value))}>
            {formatPct(result.value, { signed: true })}
          </span>{' '}
          <span className="text-muted-foreground text-[12px]">
            (gross a trade, {result.n} closed)
          </span>
        </div>
      );
    }
    return (
      <div className={cn('flex flex-col', align === 'right' ? 'items-end' : 'items-start', className)}>
        <span className={cn('font-sans tabular-nums font-medium', directionClass(result.value))}>
          {formatPct(result.value, { signed: true })}
        </span>
        <span className="text-muted-foreground text-[12px]">
          gross a trade, {result.n} closed
        </span>
      </div>
    );
  }

  if (result.basis === 'withheld') {
    return <Withheld reason={result.withheld} pairs={pairs} className={className} />;
  }

  return <span className={cn('text-muted-foreground', className)}>n/a</span>;
}

export interface BooksTableProps {
  books: BookRow[];
  className?: string;
}

export function BooksTable({ books, className }: BooksTableProps) {
  return (
    <div className={cn('space-y-3', className)}>
      {/* Desktop real table */}
      <div className="hidden md:block overflow-x-auto rounded-[14px] border border-line bg-card">
        <table className="w-full text-left border-collapse">
          <caption className="sr-only">Trading books summary</caption>
          <thead>
            <tr className="border-b border-line text-[13px] font-semibold text-muted-foreground">
              <th scope="col" className="py-3.5 px-4">
                Rule
              </th>
              <th scope="col" className="py-3.5 px-4 text-right">
                Entries
              </th>
              <th scope="col" className="py-3.5 px-4 text-right">
                Open
              </th>
              <th scope="col" className="py-3.5 px-4 text-right">
                Closed
              </th>
              <th scope="col" className="py-3.5 px-4 text-right">
                Long / short
              </th>
              <th scope="col" className="py-3.5 px-4 text-right">
                Result
              </th>
              <th scope="col" className="py-3.5 px-4 text-right">
                Beat BTC
              </th>
              <th scope="col" className="py-3.5 px-4 text-right">
                Pairs
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line text-[14px]">
            {books.map((row) => {
              let beatBtcNode: React.ReactNode = <span className="text-muted-foreground">n/a</span>;
              if (row.beatBtc !== null && row.beatBtc.above === null) {
                beatBtcNode = <Withheld reason={row.result.withheld ?? 'pairs'} pairs={row.pairs} />;
              } else if (row.beatBtc !== null && row.beatBtc.counted > 0) {
                beatBtcNode = (
                  <div className="flex flex-col items-end">
                    <span className="font-sans tabular-nums text-foreground font-medium">
                      {row.beatBtc.above} of {row.beatBtc.counted}
                    </span>
                    <span className="text-muted-foreground text-[12px]">
                      beat BTC
                    </span>
                  </div>
                );
              }

              let pairsNode: React.ReactNode = <span className="text-muted-foreground">n/a</span>;
              if (row.pairs !== null) {
                pairsNode = (
                  <div className="flex justify-end">
                    <PairRail
                      closed={row.pairs.closed}
                      min={row.pairs.min}
                      label={`${row.ruleTag} pair`}
                    />
                  </div>
                );
              }

              return (
                <tr key={row.book} className="hover:bg-muted/40 transition-colors">
                  <td className="py-3.5 px-4 font-semibold">
                    <Link
                      prefetch={false}
                      href={`/trader/books/${row.book}`}
                      className="text-foreground hover:underline focus-visible:outline-3 focus-visible:outline-ring rounded-xs"
                    >
                      {row.ruleTag}
                    </Link>
                  </td>
                  <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
                    {row.entries}
                  </td>
                  <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
                    {row.open}
                  </td>
                  <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
                    {row.closed}
                  </td>
                  <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
                    {row.long} / {row.short}
                  </td>
                  <td className="py-3.5 px-4 text-right font-sans tabular-nums">
                    <ResultFigure result={row.result} pairs={row.pairs} align="right" />
                  </td>
                  <td className="py-3.5 px-4 text-right font-sans tabular-nums">
                    {beatBtcNode}
                  </td>
                  <td className="py-3.5 px-4 text-right">
                    {pairsNode}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {/* Phone stacked cards */}
      <div className="md:hidden space-y-3">
        {books.map((row) => {
          let beatBtcNode: React.ReactNode = <span className="text-muted-foreground">n/a</span>;
          if (row.beatBtc !== null && row.beatBtc.above === null) {
            beatBtcNode = <Withheld reason={row.result.withheld ?? 'pairs'} pairs={row.pairs} />;
          } else if (row.beatBtc !== null && row.beatBtc.counted > 0) {
            beatBtcNode = (
              <div>
                <span className="font-sans tabular-nums text-foreground font-medium">
                  {row.beatBtc.above} of {row.beatBtc.counted}
                </span>{' '}
                <span className="text-muted-foreground text-[12px]">
                  beat BTC
                </span>
              </div>
            );
          }

          let pairsNode: React.ReactNode = <span className="text-muted-foreground">n/a</span>;
          if (row.pairs !== null) {
            pairsNode = (
              <PairRail
                closed={row.pairs.closed}
                min={row.pairs.min}
                label={`${row.ruleTag} pair`}
              />
            );
          }

          return (
            <div
              key={row.book}
              data-testid={`book-card-${row.book}`}
              className="bg-card rounded-[14px] p-4 border border-line flex flex-col gap-3"
            >
              <div className="flex items-center justify-between">
                <Link
                  prefetch={false}
                  href={`/trader/books/${row.book}`}
                  className="text-[16px] font-semibold text-foreground hover:underline focus-visible:outline-3 focus-visible:outline-ring rounded-xs"
                >
                  {row.ruleTag}
                </Link>
                <span className="text-[13px] font-sans tabular-nums text-muted-foreground">
                  {row.long} / {row.short} (long / short)
                </span>
              </div>

              <dl className="grid grid-cols-2 gap-2 text-[14px]">
                <div>
                  <dt className="text-muted-foreground text-[12px]">Entries</dt>
                  <dd className="font-sans tabular-nums text-foreground font-medium">
                    {row.entries}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground text-[12px]">Open / Closed</dt>
                  <dd className="font-sans tabular-nums text-foreground font-medium">
                    {row.open} / {row.closed}
                  </dd>
                </div>
                <div className="col-span-2">
                  <dt className="text-muted-foreground text-[12px]">Result</dt>
                  <dd className="font-sans tabular-nums">
                    <ResultFigure result={row.result} pairs={row.pairs} inline />
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground text-[12px]">Beat BTC</dt>
                  <dd className="font-sans tabular-nums">
                    {beatBtcNode}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground text-[12px]">Pairs</dt>
                  <dd>
                    {pairsNode}
                  </dd>
                </div>
              </dl>
            </div>
          );
        })}
      </div>

      <p className="text-[13px] text-muted-foreground">
        Results use different bases and are not ranked. Every figure is a paper record, not the return of a validated rule.
      </p>
    </div>
  );
}
