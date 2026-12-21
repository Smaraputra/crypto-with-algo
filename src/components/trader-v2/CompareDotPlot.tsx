'use client';

import React from 'react';
import Link from 'next/link';
import { cn } from '@/lib/utils';
import { useChartTheme } from '@/lib/chart-theme';
import type { TraderBook } from '@/lib/trader/types';
import type { VersionCell, VersionsData } from '@/lib/trader/web/views';
import { formatPct, formatUsdt } from './format';
import { bookTag } from './labels';

export interface CompareDotPlotProps {
  data: VersionsData;
  /** The version the rows read. */
  version: number;
  /** Compact caps the chart height and adds the link to the full compare page. */
  compact?: boolean;
  className?: string;
}

interface Family {
  label: string;
  books: TraderBook[];
}

/** Rows are grouped by family and never sorted by value. P1-A heads the pairs axis (its rule is never shown). */
const PAIR_FAMILIES: Family[] = [
  { label: 'P1-A', books: ['p1a'] },
  { label: 'T80 family', books: ['t80', 't80d', 't80t', 't80e', 't80x', 't80ep'] },
  { label: 'PC90 family', books: ['pc90', 'pc90d', 'pc90p'] },
  { label: 'MT90 family', books: ['mt90', 'mt90d'] },
  { label: 'STF family', books: ['stf', 'stfd'] },
];
const CONTROL_BOOKS: TraderBook[] = ['control'];

interface PlotRow {
  book: TraderBook;
  tag: string;
  /** The mean a trade, or null when the row carries only a label. */
  value: number | null;
  /** The 95% interval ends, or null when the cell has no interval. */
  lo: number | null;
  hi: number | null;
  n: number;
  /** The label when there is no dot. */
  note: string | null;
  /** A family heading row; never plotted and never in the hidden table. */
  label?: boolean;
}

function rowOf(cell: VersionCell | undefined, book: TraderBook): PlotRow {
  const tag = bookTag(book);
  if (cell === undefined) {
    return { book, tag, value: null, lo: null, hi: null, n: 0, note: 'no closed trades' };
  }
  if (cell.stats !== undefined) {
    return {
      book,
      tag,
      // stats.mean is per trade in both bases; result.value is the version total for net-usdt.
      value: cell.stats.mean,
      lo: cell.stats.interval !== null ? cell.stats.interval[0] : null,
      hi: cell.stats.interval !== null ? cell.stats.interval[1] : null,
      n: cell.stats.n,
      note: null,
    };
  }
  if (cell.withheld === 'p1a-rule') {
    return { book, tag, value: null, lo: null, hi: null, n: cell.closed, note: 'result never shown (P1-A rule)' };
  }
  if (cell.withheld !== undefined) {
    const note =
      cell.pairs !== undefined ? `withheld, ${cell.pairs.closed} of ${cell.pairs.min} pairs` : 'withheld';
    return { book, tag, value: null, lo: null, hi: null, n: cell.closed, note };
  }
  return { book, tag, value: null, lo: null, hi: null, n: cell.closed, note: 'no closed trades' };
}

/**
 * The category rows of the pairs chart, in fixed book order: a family heading row before every
 * multi-book family (a row slot on the axis, never a dot, never in the hidden table).
 * Exported for tests.
 */
export function pairPlotRows(cellsByKey: Map<string, VersionCell>, version: number): PlotRow[] {
  return PAIR_FAMILIES.flatMap((f) => {
    const rows = f.books.map((b) => rowOf(cellsByKey.get(`${b}|${version}`), b));
    if (rows.length <= 1) return rows;
    return [
      { book: rows[0].book, tag: f.label, value: null, lo: null, hi: null, n: 0, note: null, label: true },
      ...rows,
    ];
  });
}

const ROW_H = 34;

function valueText(v: number | null, basis: 'usdt' | 'pct'): string {
  if (v === null) return 'n/a';
  return basis === 'usdt' ? formatUsdt(v, { signed: true }) : formatPct(v, { signed: true });
}

/** Three to five round tick values covering the domain. */
function niceTicks(min: number, max: number, target = 4): number[] {
  const span = max - min;
  if (!(span > 0)) return [min];
  const rough = span / target;
  const mag = Math.pow(10, Math.floor(Math.log10(rough)));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => span / s <= target + 0.5) ?? 10 * mag;
  const ticks: number[] = [];
  for (let v = Math.ceil(min / step - 1e-9) * step; v <= max + 1e-9; v += step) {
    ticks.push(Number(v.toFixed(6)));
  }
  return ticks.length > 0 ? ticks : [min, max];
}

type ChartTheme = ReturnType<typeof useChartTheme>;

/**
 * One chart: every row renders, dotted or not. The track is a relative div whose dot and interval are
 * percentage-positioned, so every label is plain DOM text and never depends on canvas measurement.
 */
function DotChart({
  rows,
  basis,
  theme,
  tickWidth,
}: {
  rows: PlotRow[];
  basis: 'usdt' | 'pct';
  theme: ChartTheme;
  tickWidth: number;
}) {
  const dotted = rows.filter((r) => r.value !== null);
  const loEnd = Math.min(0, ...dotted.flatMap((r) => [r.value as number, r.lo ?? (r.value as number)]));
  const hiEnd = Math.max(0, ...dotted.flatMap((r) => [r.value as number, r.hi ?? (r.value as number)]));
  const span = hiEnd - loEnd;
  const d0 = span > 0 ? loEnd - span * 0.04 : -1;
  const d1 = span > 0 ? hiEnd + span * 0.04 : 1;
  const scale = (v: number) => ((v - d0) / (d1 - d0)) * 100;
  const ticks = niceTicks(d0, d1);

  const grid = { gridTemplateColumns: `${tickWidth}px minmax(0, 1fr)` } as const;

  return (
    <div>
      {rows.map((r) => {
        if (r.label) {
          return (
            <div
              key={`label-${r.tag}`}
              className="text-[11px] font-semibold text-muted-foreground pt-1"
              style={{ height: ROW_H * 0.8 }}
            >
              {r.tag}
            </div>
          );
        }
        const summary =
          r.value !== null
            ? `${r.tag}: mean a trade ${valueText(r.value, basis)}` +
              (r.lo !== null && r.hi !== null
                ? `, 95% interval ${valueText(r.lo, basis)} to ${valueText(r.hi, basis)}`
                : '') +
              `, ${r.n} trades`
            : `${r.tag}: ${r.note}, ${r.n} trades`;
        return (
          <div key={r.book} className="grid items-center group" style={{ ...grid, height: ROW_H }}>
            <div className="text-right pr-3 text-[12px] leading-tight truncate">
              <span className="text-foreground">{r.tag}</span>
              {r.note ? <span className="text-muted-foreground">, {r.note}</span> : null}
            </div>
            <div
              className="relative h-full"
              tabIndex={r.value !== null ? 0 : undefined}
              role={r.value !== null ? 'img' : undefined}
              aria-label={r.value !== null ? summary : undefined}
            >
              {/* Zero line */}
              <div
                aria-hidden="true"
                className="absolute top-0 bottom-0 w-px"
                style={{ left: `${scale(0)}%`, backgroundColor: theme.line }}
              />
              {r.value !== null ? (
                <>
                  {r.lo !== null && r.hi !== null ? (
                    <div
                      data-interval
                      data-book={r.book}
                      aria-hidden="true"
                      className="absolute top-1/2 -translate-y-1/2"
                      style={{
                        left: `${scale(r.lo)}%`,
                        width: `${Math.max(scale(r.hi) - scale(r.lo), 0.4)}%`,
                        height: 2,
                        backgroundColor: theme.ink2,
                      }}
                    />
                  ) : null}
                  <div
                    data-dot
                    data-book={r.book}
                    data-value={r.value}
                    aria-hidden="true"
                    className="absolute top-1/2 -translate-y-1/2 -translate-x-1/2 rounded-full"
                    style={{ left: `${scale(r.value)}%`, width: 9, height: 9, backgroundColor: theme.text }}
                  />
                  {/* Tooltip on hover/focus */}
                  <div
                    role="tooltip"
                    // display:none while hidden (an invisible box still widens a phone page) and anchored to the
                    // track's right edge, so a shown tooltip opens leftwards inside the panel.
                    className="pointer-events-none absolute z-10 right-0 top-full mt-1 w-max max-w-[240px] bg-card border border-line rounded-[8px] p-2.5 text-[13px] shadow-none hidden group-hover:block group-focus-within:block"
                  >
                    <p className="font-semibold text-foreground">{r.tag}</p>
                    <p className="font-sans tabular-nums text-foreground mt-0.5">
                      Mean a trade: {valueText(r.value, basis)}
                    </p>
                    <p className="font-sans tabular-nums text-muted-foreground text-[12px] mt-0.5">
                      {r.lo !== null && r.hi !== null
                        ? `95% interval: ${valueText(r.lo, basis)} to ${valueText(r.hi, basis)}`
                        : 'No interval'}
                    </p>
                    <p className="font-sans tabular-nums text-muted-foreground text-[12px] mt-0.5">
                      Trades: {r.n}
                    </p>
                  </div>
                </>
              ) : null}
            </div>
          </div>
        );
      })}
      {/* Shared x axis: the ticks sit under the track column. */}
      <div className="grid" style={grid}>
        <div />
        <div className="relative h-6 mt-1" aria-hidden="true">
          <div className="absolute top-0 left-0 right-0 border-t" style={{ borderColor: theme.line }} />
          {ticks.map((t) => (
            <span
              key={t}
              className="absolute top-1 -translate-x-1/2 text-[12px] font-sans tabular-nums whitespace-nowrap"
              style={{ left: `${scale(t)}%`, color: theme.mutedText }}
            >
              {basis === 'usdt' ? formatUsdt(t) : formatPct(t)}
            </span>
          ))}
        </div>
      </div>
    </div>
  );
}

/**
 * The mean result per trade of every book of one version, as a dot with its 95% interval. Rows group by
 * family and are never sorted by value; a cell without statistics reads as a text label, not a dot.
 */
export function CompareDotPlot({ data, version, compact = false, className }: CompareDotPlotProps) {
  const theme = useChartTheme();
  const cellsByKey = new Map(data.cells.map((c) => [`${c.book}|${c.version}`, c]));

  const controlRows = CONTROL_BOOKS.map((b) => rowOf(cellsByKey.get(`${b}|${version}`), b));
  const allPairRows = pairPlotRows(cellsByKey, version);
  const tickWidth = compact ? 190 : 230;

  const controlChart = <DotChart rows={controlRows} basis="usdt" theme={theme} tickWidth={tickWidth} />;
  const pairsChart = <DotChart rows={allPairRows} basis="pct" theme={theme} tickWidth={tickWidth} />;

  const altRows = [...controlRows, ...allPairRows.filter((r) => !r.label)];

  return (
    <div className={cn('space-y-3', className)}>
      <div className="text-[13px] font-semibold text-muted-foreground">Control, net USDT a trade</div>
      {controlChart}
      <div className="text-[13px] font-semibold text-muted-foreground">Static and dynamic pairs, gross % a trade</div>
      <div className={compact ? 'max-h-[320px] overflow-y-auto' : undefined}>{pairsChart}</div>

      <p className="text-[13px] text-muted-foreground">
        Bars show the noise around each mean. With about 120 trades most books overlap zero, so the order of
        the dots is not a ranking.
      </p>
      {compact ? (
        <Link
          href="/trader/compare"
          prefetch={false}
          className="inline-flex min-h-[44px] items-center text-[14px] font-medium text-foreground underline underline-offset-2 rounded-[4px] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          Open full compare
        </Link>
      ) : null}

      {/* sr-only on a wrapper: a table ignores the 1px box and would widen the page on phones. */}
      <div className="sr-only">
      <table>
        <caption>Mean result per trade of every book in v{version}</caption>
        <thead>
          <tr>
            <th scope="col">Book</th>
            <th scope="col">Mean</th>
            <th scope="col">95% interval</th>
            <th scope="col">Trades</th>
          </tr>
        </thead>
        <tbody>
          {altRows.map((r) => (
            <tr key={r.book}>
              <th scope="row">{r.tag}</th>
              <td>{r.value !== null ? valueText(r.value, CONTROL_BOOKS.includes(r.book) ? 'usdt' : 'pct') : r.note}</td>
              <td>
                {r.lo !== null && r.hi !== null
                  ? `${valueText(r.lo, CONTROL_BOOKS.includes(r.book) ? 'usdt' : 'pct')} to ${valueText(r.hi, CONTROL_BOOKS.includes(r.book) ? 'usdt' : 'pct')}`
                  : 'n/a'}
              </td>
              <td>{r.n}</td>
            </tr>
          ))}
        </tbody>
      </table>
      </div>
    </div>
  );
}
