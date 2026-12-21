'use client';

import React from 'react';
import Link from 'next/link';
import {
  ErrorBar,
  ReferenceLine,
  ResponsiveContainer,
  Scatter,
  ScatterChart,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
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
  /** Half the 95% interval (the ErrorBar offset), or null when the cell has no interval. */
  err: number | null;
  /** The interval ends, for the tooltip and the hidden table. */
  lo: number | null;
  hi: number | null;
  n: number;
  /** The label when there is no dot. */
  note: string | null;
  /** A family heading row on the category axis; never plotted and never in the table. */
  label?: boolean;
}

function rowOf(cell: VersionCell | undefined, book: TraderBook): PlotRow {
  const tag = bookTag(book);
  if (cell === undefined) {
    return { book, tag, value: null, err: null, lo: null, hi: null, n: 0, note: 'no closed trades' };
  }
  if (cell.stats !== undefined) {
    const half =
      cell.stats.interval !== null ? (cell.stats.interval[1] - cell.stats.interval[0]) / 2 : null;
    return {
      book,
      tag,
      value: cell.stats.mean,
      err: half,
      lo: cell.stats.interval !== null ? cell.stats.interval[0] : null,
      hi: cell.stats.interval !== null ? cell.stats.interval[1] : null,
      n: cell.stats.n,
      note: null,
    };
  }
  if (cell.withheld === 'p1a-rule') {
    return { book, tag, value: null, err: null, lo: null, hi: null, n: cell.closed, note: 'result never shown (P1-A rule)' };
  }
  if (cell.withheld !== undefined) {
    const note =
      cell.pairs !== undefined ? `withheld, ${cell.pairs.closed} of ${cell.pairs.min} pairs` : 'withheld';
    return { book, tag, value: null, err: null, lo: null, hi: null, n: cell.closed, note };
  }
  return { book, tag, value: null, err: null, lo: null, hi: null, n: cell.closed, note: 'no closed trades' };
}

const ROW_H = 34;

function valueText(v: number | null, basis: 'usdt' | 'pct'): string {
  if (v === null) return 'n/a';
  return basis === 'usdt' ? formatUsdt(v, { signed: true }) : formatPct(v, { signed: true });
}

interface DotPayload extends PlotRow {
  x: number;
  y: string;
}

interface TickProps {
  x?: number | string;
  y?: number | string;
  payload?: { value: string };
  rows: Map<string, PlotRow>;
  mutedText: string;
  text: string;
}

/** The axis tick: the book tag, plus the withheld/empty label for a row with no dot. */
function FamilyTick({ x, y, payload, rows, mutedText, text }: TickProps) {
  const tag = payload?.value ?? '';
  const row = rows.get(tag);
  if (row?.label) {
    return (
      <text x={Number(x)} y={Number(y)} textAnchor="end" dy={3} fontSize={11} fontWeight={600} fill={mutedText}>
        {tag}
      </text>
    );
  }
  return (
    <text x={Number(x)} y={Number(y)} textAnchor="end" dy={4} fontSize={12} fill={text}>
      {tag}
      {row?.note ? <tspan fill={mutedText}>{`, ${row.note}`}</tspan> : null}
    </text>
  );
}

function DotChart({
  rows,
  basis,
  height,
  theme,
  tickWidth,
}: {
  rows: PlotRow[];
  basis: 'usdt' | 'pct';
  height: number;
  theme: ReturnType<typeof useChartTheme>;
  tickWidth: number;
}) {
  const byTag = new Map(rows.map((r) => [r.tag, r]));
  const dotted = rows.filter((r): r is PlotRow & { value: number } => r.value !== null);
  const points: DotPayload[] = dotted.map((r) => ({ ...r, x: r.value, y: r.tag }));
  const withInterval = points.filter((p) => p.err !== null);
  const withoutInterval = points.filter((p) => p.err === null);

  return (
    <div className="w-full" style={{ height }}>
      <ResponsiveContainer width="100%" height="100%">
        <ScatterChart margin={{ top: 8, right: 24, bottom: 4, left: 4 }}>
          <XAxis
            type="number"
            dataKey="x"
            domain={[(dataMin: number) => Math.min(0, dataMin * 1.2 - 0.001), (dataMax: number) => Math.max(0, dataMax * 1.2 + 0.001)]}
            stroke={theme.grid}
            tick={{ fill: theme.mutedText, fontSize: 12 }}
            tickFormatter={(v: number) => (basis === 'usdt' ? formatUsdt(v) : formatPct(v))}
          />
          <YAxis
            type="category"
            dataKey="y"
            domain={rows.map((r) => r.tag)}
            ticks={rows.map((r) => r.tag)}
            width={tickWidth}
            stroke={theme.grid}
            tickLine={false}
            interval={0}
            tick={(props: { x?: number | string; y?: number | string; payload?: { value: string } }) => (
              <FamilyTick {...props} rows={byTag} mutedText={theme.mutedText} text={theme.text} />
            )}
          />
          <ReferenceLine x={0} stroke={theme.line} />
          <Tooltip
            content={({ active, payload }) => {
              if (!active || !payload || payload.length === 0) return null;
              const pt = payload[0].payload as DotPayload;
              return (
                <div className="bg-card border border-line rounded-[8px] p-2.5 text-[13px] shadow-none">
                  <p className="font-semibold text-foreground">{pt.tag}</p>
                  <p className="font-sans tabular-nums text-foreground mt-0.5">
                    Mean a trade: {valueText(pt.value, basis)}
                  </p>
                  <p className="font-sans tabular-nums text-muted-foreground text-[12px] mt-0.5">
                    {pt.lo !== null && pt.hi !== null
                      ? `95% interval: ${valueText(pt.lo, basis)} to ${valueText(pt.hi, basis)}`
                      : 'No interval'}
                  </p>
                  <p className="font-sans tabular-nums text-muted-foreground text-[12px] mt-0.5">
                    Trades: {pt.n}
                  </p>
                </div>
              );
            }}
          />
          {withInterval.length > 0 && (
            <Scatter name="With interval" data={withInterval} fill={theme.text} shape="circle" isAnimationActive={false}>
              <ErrorBar dataKey="err" width={4} strokeWidth={1.5} stroke={theme.ink2} direction="x" />
            </Scatter>
          )}
          {withoutInterval.length > 0 && (
            <Scatter name="No interval" data={withoutInterval} fill={theme.text} shape="circle" isAnimationActive={false} />
          )}
        </ScatterChart>
      </ResponsiveContainer>
    </div>
  );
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
      { book: rows[0].book, tag: f.label, value: null, err: null, lo: null, hi: null, n: 0, note: null, label: true },
      ...rows,
    ];
  });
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

  const controlChart = (
    <DotChart rows={controlRows} basis="usdt" height={ROW_H + 44} theme={theme} tickWidth={tickWidth} />
  );
  const pairsChart = (
    <DotChart rows={allPairRows} basis="pct" height={allPairRows.length * ROW_H + 48} theme={theme} tickWidth={tickWidth} />
  );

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

      <table className="sr-only">
        <caption className="sr-only">Mean result per trade of every book in v{version}</caption>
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
  );
}

/** The grey block shown while the dynamically loaded chart chunk loads. */
export function CompareDotPlotPlaceholder() {
  return (
    <div
      aria-hidden="true"
      className="bg-muted rounded-[14px] motion-safe:animate-pulse"
      style={{ height: 240 }}
    />
  );
}
