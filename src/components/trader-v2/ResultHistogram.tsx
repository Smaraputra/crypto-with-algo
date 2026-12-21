'use client';

import React from 'react';
import { cn } from '@/lib/utils';
import type { SeriesPoint } from '@/lib/trader/web/views';
import { formatPct, formatUsdt } from './format';

export interface ResultFilter {
  min: number;
  max: number;
}

export interface ResultHistogramProps {
  /** The selected version's series points. */
  points: SeriesPoint[];
  /** gross-pct books bin grossPct; net-usdt books bin netUsdt. */
  basis: 'gross-pct' | 'net-usdt';
  /** The active filter, or null. */
  selected: ResultFilter | null;
  /** Called with the chosen bin, or null when the chosen bin was the active one. */
  onSelect: (f: ResultFilter | null) => void;
  /** False for net-usdt books: the bars are then plain, not buttons. */
  filterable: boolean;
  className?: string;
}

const TARGET_BINS = 14;
const BAR_H = 120;

/** A round bin step: span over about 14 bins, snapped to 1 / 2 / 2.5 / 5 times a power of ten. */
function niceStep(span: number): number {
  const rough = span / TARGET_BINS;
  const mag = Math.pow(10, Math.floor(Math.log10(rough)));
  for (const m of [1, 2, 2.5, 5, 10]) {
    const s = m * mag;
    if (span / s <= TARGET_BINS + 0.5) return s;
  }
  return 10 * mag;
}

interface Bin {
  min: number;
  max: number;
  count: number;
}

/** About 14 bins over the values; edges snap to step multiples so zero always sits on an edge. Exported for tests. */
export function binsOf(values: number[]): Bin[] {
  if (values.length === 0) return [];
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const step = niceStep(Math.max(hi - lo, 1e-9));
  const start = Math.floor(lo / step) * step;
  const end = Math.ceil(hi / step) * step;
  const bins: Bin[] = [];
  for (let e = start; e < end - 1e-9; e += step) bins.push({ min: e, max: e + step, count: 0 });
  // Guard against float drift in the last edge.
  if (bins.length === 0 || bins[bins.length - 1].max < hi - 1e-9) bins.push({ min: end, max: end + step, count: 0 });
  for (const v of values) {
    const i = v >= end ? bins.length - 1 : Math.min(Math.floor((v - start) / step), bins.length - 1);
    bins[i].count += 1;
  }
  return bins;
}

function median(values: number[]): number | null {
  if (values.length === 0) return null;
  const s = [...values].sort((a, b) => a - b);
  const mid = Math.floor(s.length / 2);
  return s.length % 2 === 1 ? s[mid] : (s[mid - 1] + s[mid]) / 2;
}

/**
 * The distribution of the version's per-trade results. Bars are buttons that write the result filter;
 * for books measured in net USDT they are plain bars because the server filter reads gross % only.
 */
export function ResultHistogram({ points, basis, selected, onSelect, filterable, className }: ResultHistogramProps) {
  const values = points
    .map((p) => (basis === 'net-usdt' ? p.netUsdt : p.grossPct))
    .filter((v): v is number => typeof v === 'number');
  const bins = binsOf(values);
  const med = median(values);
  const maxCount = Math.max(1, ...bins.map((b) => b.count));

  const fmt = (v: number) => (basis === 'net-usdt' ? formatUsdt(v, { signed: true }) : formatPct(v, { signed: true }));
  const fmtPlain = (v: number) => (basis === 'net-usdt' ? formatUsdt(v) : formatPct(v));

  if (bins.length === 0) {
    return <span className={cn('text-muted-foreground text-[14px]', className)}>n/a</span>;
  }

  const domainMin = bins[0].min;
  const domainMax = bins[bins.length - 1].max;
  const scale = (v: number) => ((v - domainMin) / (domainMax - domainMin)) * 100;

  const isSelected = (b: Bin) =>
    selected !== null && Math.abs(selected.min - b.min) < 1e-9 && Math.abs(selected.max - b.max) < 1e-9;

  // X labels at the domain ends, zero when it is an interior edge, and the median.
  const edgeLabels: { at: number; text: string }[] = [
    { at: domainMin, text: fmt(domainMin) },
    { at: 0, text: fmt(0) },
    { at: domainMax, text: fmt(domainMax) },
  ].filter((e, i, arr) => e.at >= domainMin - 1e-9 && e.at <= domainMax + 1e-9 && arr.findIndex((o) => Math.abs(o.at - e.at) < 1e-9) === i);

  return (
    <div className={cn('space-y-2', className)}>
      {!filterable ? (
        <p className="text-[13px] text-muted-foreground">
          Filtering by result is available for books measured in gross %.
        </p>
      ) : null}
      <div className="overflow-x-auto">
        <div className="relative min-w-max" style={{ minWidth: bins.length * 44 }}>
          {/* Median marker above the plot */}
          {med !== null ? (
            <div
              className="absolute -top-4 text-[12px] text-muted-foreground whitespace-nowrap -translate-x-1/2"
              style={{ left: `${scale(med)}%` }}
            >
              median {fmt(med)}
            </div>
          ) : null}
          <div className="flex items-end gap-[3px] pt-4" role="group" aria-label="Trades by result">
            {bins.map((b) => {
              const h = Math.max((b.count / maxCount) * BAR_H, b.count > 0 ? 3 : 1);
              const negative = b.max <= 0;
              const bar = (
                <span
                  aria-hidden="true"
                  className={cn('block w-full rounded-t-[3px]', negative ? 'cell-absent' : 'bg-ink-2')}
                  style={{ height: h }}
                />
              );
              const pressed = isSelected(b);
              return filterable ? (
                <button
                  key={b.min}
                  type="button"
                  aria-pressed={pressed}
                  aria-label={`from ${fmt(b.min)} to ${fmt(b.max)}: ${b.count} trades`}
                  title={`${fmt(b.min)} to ${fmt(b.max)}: ${b.count} trades`}
                  onClick={() => onSelect(pressed ? null : { min: b.min, max: b.max })}
                  className={cn(
                    'flex flex-col-reverse justify-start w-11 shrink-0 rounded-[4px] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring',
                    pressed && 'bg-muted'
                  )}
                  style={{ height: BAR_H + 4 }}
                >
                  {bar}
                </button>
              ) : (
                <div key={b.min} className="flex flex-col-reverse w-8 shrink-0" style={{ height: BAR_H + 4 }}>
                  {bar}
                </div>
              )
            })}
          </div>
          {/* Median line over the bars */}
          {med !== null ? (
            <div
              aria-hidden="true"
              className="absolute top-4 bottom-0 w-px bg-foreground"
              style={{ left: `${scale(med)}%` }}
            />
          ) : null}
        </div>
      </div>
      <div className="flex justify-between text-[12px] text-muted-foreground font-sans tabular-nums" aria-hidden="true">
        {edgeLabels.map((e) => (
          <span key={e.at}>{e.text}</span>
        ))}
      </div>
      <span className="sr-only">
        {bins.map((b) => `${fmtPlain(b.min)} to ${fmtPlain(b.max)}: ${b.count}`).join('; ')}
      </span>
    </div>
  );
}
