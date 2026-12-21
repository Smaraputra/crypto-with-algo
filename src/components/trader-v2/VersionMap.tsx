'use client';

import React, { useState } from 'react';
import Link from 'next/link';
import { cn } from '@/lib/utils';
import type { TraderBook } from '@/lib/trader/types';
import type { BookResult, VersionCell, VersionsData } from '@/lib/trader/web/views';
import { PairRail } from './PairRail';
import { directionClass, formatPct, formatUsdt } from './format';
import { bookTag } from './labels';

export interface VersionMapProps {
  data: VersionsData;
  /** The engine version whose column is marked as current. */
  current: number;
  /** How many of the newest versions show by default; the rest sit behind the toggle. */
  initialColumns?: number;
  className?: string;
}

/** The pairs group, in the order the overview lists it. */
const PAIR_GROUP: TraderBook[] = [
  'p1a',
  't80',
  't80d',
  't80t',
  't80e',
  't80x',
  't80ep',
  'pc90',
  'pc90d',
  'pc90p',
  'mt90',
  'mt90d',
  'stf',
  'stfd',
];
const CONTROL_GROUP: TraderBook[] = ['control'];

const GROUP_NOTE = 'Groups are not ranked against each other: each reports on its own basis.';

function resultText(result: BookResult): { text: string; tone: string } {
  if (result.basis === 'net-usdt') {
    return { text: formatUsdt(result.value, { signed: true }), tone: directionClass(result.value) };
  }
  if (result.basis === 'gross-pct') {
    return { text: formatPct(result.value, { signed: true }), tone: directionClass(result.value) };
  }
  return { text: 'n/a', tone: 'text-muted-foreground' };
}

function Cell({ book, version, cell, current }: { book: TraderBook; version: number; cell: VersionCell | undefined; current: number }) {
  const isCurrent = version === current;
  const tdClass = cn('py-2 px-2 align-top text-[14px]', isCurrent && 'bg-card-hover');

  if (cell === undefined) {
    return (
      <td className={cn(tdClass, 'cell-absent')}>
        <span className="sr-only">{bookTag(book)} was not in v{version}</span>
      </td>
    );
  }

  const closedText = cell.truncated ? `at least ${cell.closed}` : String(cell.closed);

  if (cell.result !== undefined && cell.result.basis === 'none') {
    return (
      <td className={tdClass}>
        <span className="block font-semibold text-foreground tabular-nums">{closedText}</span>
        <span className="block text-[13px] text-muted-foreground">no closed trades</span>
      </td>
    );
  }

  if (cell.result !== undefined) {
    const r = resultText(cell.result);
    const label = `${bookTag(book)} in v${version}: ${cell.closed} closed${cell.truncated ? ' (read cap reached)' : ''}, result ${r.text}`;
    return (
      <td className={tdClass}>
        <Link
          href={`/trader/books/${book}?version=${version}`}
          prefetch={false}
          aria-label={label}
          className="block min-h-[44px] rounded-[4px] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          <span className="block font-semibold text-foreground tabular-nums">
            {cell.truncated ? <span className="font-normal text-muted-foreground">at least </span> : null}
            {cell.closed}
          </span>
          <span className={cn('block tabular-nums', r.tone)}>{r.text}</span>
        </Link>
      </td>
    );
  }

  if (cell.withheld === 'p1a-rule') {
    return (
      <td className={tdClass}>
        <span className="block font-semibold text-foreground tabular-nums">
          {cell.truncated ? <span className="font-normal text-muted-foreground">at least </span> : null}
          {cell.closed}
        </span>
        <span className="block text-[13px] text-muted-foreground">result never shown (P1-A rule)</span>
      </td>
    );
  }

  if (cell.withheld === 'pairs' && cell.pairs !== undefined) {
    return (
      <td className={tdClass}>
        <span className="block font-semibold text-foreground tabular-nums">{closedText}</span>
        <span className="block text-[13px] text-muted-foreground">
          withheld, {cell.pairs.closed} of {cell.pairs.min} pairs
        </span>
        <PairRail closed={cell.pairs.closed} min={cell.pairs.min} label={`${bookTag(book)} in v${version}`} />
      </td>
    );
  }

  return (
    <td className={tdClass}>
      <span className="block font-semibold text-foreground tabular-nums">{closedText}</span>
      <span className="block text-[13px] text-muted-foreground">withheld</span>
    </td>
  );
}

function GroupBody({
  name,
  books,
  versions,
  current,
  cellsByKey,
}: {
  name: string;
  books: TraderBook[];
  versions: number[];
  current: number;
  cellsByKey: Map<string, VersionCell>;
}) {
  const colSpan = versions.length + 1;
  return (
    <tbody className="divide-y divide-line border-t border-line">
      <tr>
        <th scope="rowgroup" colSpan={colSpan} className="py-2 px-2 text-left align-top">
          <span className="block text-[13px] font-semibold text-muted-foreground">{name}</span>
          <span className="block text-[12px] font-normal text-muted-foreground">{GROUP_NOTE}</span>
        </th>
      </tr>
      {books.map((book) => (
        <tr key={book}>
          <th scope="row" className="sticky left-0 bg-card py-2 px-2 text-left text-[14px] font-semibold text-foreground">
            {bookTag(book)}
          </th>
          {versions.map((v) => (
            <Cell key={v} book={book} version={v} cell={cellsByKey.get(`${book}|${v}`)} current={current} />
          ))}
        </tr>
      ))}
    </tbody>
  );
}

/**
 * Every rule book by engine version: counts always, a result only where the cell carries one. A version
 * before the book existed reads as a hatched cell, never as zero.
 */
export function VersionMap({ data, current, initialColumns = 7, className }: VersionMapProps) {
  const [showOlder, setShowOlder] = useState(false);
  const versions = showOlder ? data.versions : data.versions.slice(0, initialColumns);
  const hidden = data.versions.slice(initialColumns);
  const cellsByKey = new Map(data.cells.map((c) => [`${c.book}|${c.version}`, c]));

  let toggleLabel = 'Show older versions';
  if (hidden.length === 1) toggleLabel = `Show v${hidden[0]}`;
  else if (hidden.length === 2) toggleLabel = `Show v${Math.min(...hidden)} and v${Math.max(...hidden)}`;

  return (
    <div className={cn('space-y-2', className)}>
      <div className="overflow-x-auto rounded-[14px] border border-line bg-card">
        <table className="w-full text-left border-collapse">
          <caption className="sr-only">Closed count and result of every book by engine version</caption>
          <thead>
            <tr className="border-b border-line text-[13px] font-semibold text-muted-foreground">
              <th scope="col" className="sticky left-0 bg-card py-2 px-2 text-left">
                Book
              </th>
              {versions.map((v) => (
                <th key={v} scope="col" className={cn('py-2 px-2', v === current && 'border-t-2 border-foreground')}>
                  v{v}
                </th>
              ))}
            </tr>
          </thead>
          <GroupBody
            name="Control, net USDT"
            books={CONTROL_GROUP}
            versions={versions}
            current={current}
            cellsByKey={cellsByKey}
          />
          <GroupBody
            name="Static and dynamic pairs, gross % a trade"
            books={PAIR_GROUP}
            versions={versions}
            current={current}
            cellsByKey={cellsByKey}
          />
        </table>
      </div>
      {hidden.length > 0 && !showOlder ? (
        <button
          type="button"
          onClick={() => setShowOlder(true)}
          className="min-h-[44px] text-left text-[14px] font-medium text-foreground underline underline-offset-2 rounded-[4px] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          {toggleLabel}
        </button>
      ) : null}
      <p className="text-[13px] text-muted-foreground">
        Counts are always shown. A result needs its own version to reach 100 closed pairs.
      </p>
    </div>
  );
}
