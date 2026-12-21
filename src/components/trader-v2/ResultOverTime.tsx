'use client';

import React, { useState } from 'react';
import {
  Area,
  ComposedChart,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { cn } from '@/lib/utils';
import { useChartTheme } from '@/lib/chart-theme';
import { SegmentedControl, type SegmentedControlOption } from '@/components/kit';
import type { SeriesPoint } from '@/lib/trader/web/views';
import { formatPct, formatUtcDateTime, formatUsdt } from './format';

export interface ResultOverTimeProps {
  /** The selected version first, then up to two previous ones; never present for 'all' or entry-only books. */
  series: { version: number; points: SeriesPoint[] }[];
  className?: string;
}

type Mode = 'pct' | 'usdt';

interface Row {
  exitT: number;
  cum: number;
  /** The trade's own result in the current mode. */
  result: number;
  coin: string;
  side: 'long' | 'short';
  minusBtcPct?: number;
  /** Running sum of minusBtcPct over the selected version. */
  minusBtcCum?: number;
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
function dateTick(ms: number): string {
  const d = new Date(ms);
  return `${MONTHS[d.getUTCMonth()]} ${d.getUTCDate()}`;
}

/** At most 20 evenly sampled rows for the hidden table. Exported for tests. */
export function sampled(points: SeriesPoint[], count = 20): SeriesPoint[] {
  if (points.length <= count) return points;
  const step = points.length / count;
  const out: SeriesPoint[] = [];
  for (let i = 0; i < count; i++) out.push(points[Math.floor(i * step)]);
  return out;
}

/**
 * The cumulative result over the version's closed trades, each version its own unjoined segment. A drawdown
 * strip on the same x axis sits under the chart.
 */
export function ResultOverTime({ series, className }: ResultOverTimeProps) {
  const theme = useChartTheme();
  const [mode, setMode] = useState<Mode>('pct');
  const [showMinusBtc, setShowMinusBtc] = useState(false);

  const valueOf = (p: SeriesPoint) => (mode === 'pct' ? p.grossPct : p.netUsdt);
  const fmt = (v: number | null) =>
    mode === 'pct' ? formatPct(v, { signed: true }) : formatUsdt(v, { signed: true });

  const segments = series.map((seg) => {
    let cum = 0;
    const rows: Row[] = [];
    for (const p of seg.points) {
      const v = valueOf(p);
      if (v === null) continue; // a trade without a recorded result never moves the line
      cum += v;
      rows.push({
        exitT: p.exitT,
        cum,
        result: v,
        coin: p.coin,
        side: p.side,
        ...(p.minusBtcPct !== undefined ? { minusBtcPct: p.minusBtcPct } : {}),
      });
    }
    return { version: seg.version, rows };
  });

  const selected = segments[0];
  const hasMinusBtc = selected.rows.some((r) => r.minusBtcPct !== undefined);
  // The minus-BTC cumulative, only over the selected version.
  const minusBtcRows: Row[] = [];
  {
    let btcCum = 0;
    for (const r of selected.rows) {
      if (typeof r.minusBtcPct === 'number') btcCum += r.minusBtcPct;
      minusBtcRows.push({ ...r, minusBtcCum: btcCum });
    }
  }
  const showBtcLine = hasMinusBtc && mode === 'pct' && showMinusBtc;

  // Drawdown of each segment: cumulative minus its running peak, on the same x axis.
  const drawdown = segments.map((seg) => {
    let peak = -Infinity;
    return {
      version: seg.version,
      rows: seg.rows.map((r) => {
        peak = Math.max(peak, r.cum);
        return { exitT: r.exitT, dd: r.cum - peak };
      }),
    };
  });
  const worst = drawdown
    .flatMap((seg) => seg.rows.map((r) => ({ ...r, version: seg.version })))
    .reduce<{ exitT: number; dd: number } | null>((w, r) => (w === null || r.dd < w.dd ? r : w), null);

  const modeOptions: SegmentedControlOption[] = [
    { value: 'pct', label: 'Sum of trade %' },
    { value: 'usdt', label: 'Net USDT' },
  ];

  const tooltip = ({ active, payload }: { active?: boolean; payload?: readonly { payload: unknown }[] }) => {
    if (!active || !payload || payload.length === 0) return null;
    const r = payload[0].payload as Row;
    return (
      <div className="bg-card border border-line rounded-[8px] p-2.5 text-[13px] shadow-none">
        <p className="font-semibold text-foreground">{formatUtcDateTime(r.exitT)}</p>
        <p className="text-foreground mt-0.5">
          {r.coin} {r.side === 'long' ? 'Long' : 'Short'}: {fmt(r.result)}
        </p>
        <p className="font-sans tabular-nums text-muted-foreground text-[12px] mt-0.5">
          Cumulative: {fmt(r.cum)}
        </p>
        {typeof r.minusBtcPct === 'number' ? (
          <p className="font-sans tabular-nums text-muted-foreground text-[12px] mt-0.5">
            Minus BTC: {formatPct(r.minusBtcPct, { signed: true })}
          </p>
        ) : null}
      </div>
    );
  };

  return (
    <div className={cn('space-y-2', className)}>
      <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
        <SegmentedControl options={modeOptions} value={mode} onChange={(v) => setMode(v as Mode)} legend="Result measure" />
        {hasMinusBtc && mode === 'pct' ? (
          <label className="inline-flex items-center gap-2 min-h-[44px] text-[14px] text-foreground cursor-pointer">
            <input
              type="checkbox"
              checked={showMinusBtc}
              onChange={(e) => setShowMinusBtc(e.target.checked)}
              className="w-4 h-4 accent-foreground"
            />
            Show minus BTC
          </label>
        ) : null}
      </div>

      <div className="w-full overflow-x-auto">
        <div className="min-w-[560px]">
          <div style={{ height: 300 }}>
            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart margin={{ top: 8, right: 16, bottom: 4, left: 0 }} syncId="result-over-time">
                <XAxis
                  type="number"
                  dataKey="exitT"
                  domain={['dataMin', 'dataMax']}
                  tickFormatter={dateTick}
                  stroke={theme.grid}
                  tick={{ fill: theme.mutedText, fontSize: 12 }}
                  scale="time"
                />
                <YAxis
                  type="number"
                  stroke={theme.grid}
                  tick={{ fill: theme.mutedText, fontSize: 12 }}
                  tickFormatter={(v: number) => (mode === 'pct' ? formatPct(v) : formatUsdt(v))}
                  width={70}
                />
                <Tooltip content={(props) => tooltip(props as { active?: boolean; payload?: readonly { payload: unknown }[] })} />
                {segments.map((seg, i) =>
                  seg.rows.length > 0 ? (
                    <Line
                      key={seg.version}
                      data={seg.rows}
                      dataKey="cum"
                      name={`v${seg.version}`}
                      type="monotone"
                      stroke={i === 0 ? theme.text : theme.mutedText}
                      strokeWidth={i === 0 ? 2 : 1.5}
                      strokeDasharray={i === 0 ? undefined : '4 3'}
                      dot={false}
                      isAnimationActive={false}
                    />
                  ) : null
                )}
                {showBtcLine ? (
                  <Line
                    data={minusBtcRows}
                    dataKey="minusBtcCum"
                    name="Minus BTC"
                    type="monotone"
                    stroke={theme.ink2}
                    strokeWidth={1.5}
                    dot={false}
                    isAnimationActive={false}
                    label={(p: { index?: number; x?: unknown; y?: unknown; value?: unknown }) =>
                      p.index === minusBtcRows.length - 1 ? (
                        <text x={Number(p.x) - 4} y={Number(p.y) - 6} textAnchor="end" fontSize={12} fill={theme.ink2}>
                          Minus BTC: {formatPct(minusBtcRows[minusBtcRows.length - 1].minusBtcCum ?? null, { signed: true })}
                        </text>
                      ) : null
                    }
                  />
                ) : null}
                {segments.map((seg) =>
                  seg.rows.length > 0 ? (
                    <ReferenceLine
                      key={`start-${seg.version}`}
                      x={seg.rows[0].exitT}
                      stroke={theme.line}
                      label={{ value: `v${seg.version}`, position: 'top', fontSize: 11, fill: theme.mutedText }}
                    />
                  ) : null
                )}
              </ComposedChart>
            </ResponsiveContainer>
          </div>
          {/* Drawdown strip on the same x axis */}
          <div style={{ height: 64 }}>
            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart margin={{ top: 0, right: 16, bottom: 0, left: 0 }} syncId="result-over-time">
                <XAxis type="number" dataKey="exitT" domain={['dataMin', 'dataMax']} hide />
                <YAxis
                  type="number"
                  stroke={theme.grid}
                  tick={{ fill: theme.mutedText, fontSize: 10 }}
                  tickFormatter={(v: number) => (mode === 'pct' ? formatPct(v) : formatUsdt(v))}
                  width={70}
                />
                {drawdown.map((seg) => (
                  <Area
                    key={seg.version}
                    data={seg.rows}
                    dataKey="dd"
                    stroke={theme.ink2}
                    strokeWidth={1}
                    fill={theme.volume}
                    isAnimationActive={false}
                  />
                ))}
                {worst !== null ? (
                  <ReferenceLine
                    x={worst.exitT}
                    stroke={theme.mutedText}
                    label={{ value: fmt(worst.dd), position: 'insideBottomRight', fontSize: 11, fill: theme.mutedText }}
                  />
                ) : null}
              </ComposedChart>
            </ResponsiveContainer>
          </div>
        </div>
      </div>

      <p className="text-[13px] text-muted-foreground">
        Each version is drawn on its own: a version restart is never joined to the one before.
      </p>

      <div className="sr-only">
        <table>
          <caption>
            Cumulative result of the selected version{series[0].points.length > 20 ? `, one row per ${Math.ceil(series[0].points.length / 20)} trades of ${series[0].points.length}` : ''}
          </caption>
          <thead>
            <tr>
              <th scope="col">Time</th>
              <th scope="col">Coin</th>
              <th scope="col">Side</th>
              <th scope="col">Result</th>
              <th scope="col">Cumulative</th>
            </tr>
          </thead>
          <tbody>
            {sampled(series[0].points).map((p) => (
              <tr key={p.positionId}>
                <td>{formatUtcDateTime(p.exitT)}</td>
                <td>{p.coin}</td>
                <td>{p.side}</td>
                <td>{fmt(valueOf(p))}</td>
                <td>
                  {fmt(
                    series[0].points
                      .slice(0, series[0].points.indexOf(p) + 1)
                      .reduce((s, q) => s + (valueOf(q) ?? 0), 0)
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
