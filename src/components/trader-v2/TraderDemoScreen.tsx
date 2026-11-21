'use client';

import React from 'react';
import { PageHeader, Panel, StateNotice } from '@/components/kit';
import { Button } from '@/components/ui/button';
import { useTraderView } from '@/hooks/useTraderView';
import type { DemoData } from '@/lib/trader/web/views';
import { formatDuration, formatPrice, formatUsdt, formatUtcDateTime } from './format';
import { coinOf } from './labels';
import { TraderNav } from './TraderNav';
import { UpdatedAt } from './UpdatedAt';

export interface TraderDemoScreenProps {
  initialData: DemoData;
}

function formatHeartbeat(nowMs: number, heartbeatAt: number | null): string {
  if (heartbeatAt === null || !Number.isFinite(heartbeatAt)) return 'n/a';
  const diffMs = Math.max(0, nowMs - heartbeatAt);
  if (diffMs < 60_000) {
    const s = Math.floor(diffMs / 1000);
    return `Heartbeat ${s}s ago`;
  }
  return `Heartbeat ${formatDuration(diffMs)} ago`;
}

function formatBps(v: number | null, opts?: { signed?: boolean }): string {
  if (v === null || !Number.isFinite(v)) return 'n/a';
  const rounded = Number(v.toFixed(1));
  let sign = '';
  if (rounded === 0 || Object.is(rounded, -0)) {
    sign = '';
  } else if (v < 0) {
    sign = '-';
  } else if (opts?.signed) {
    sign = '+';
  }
  return `${sign}${Math.abs(v).toFixed(1)} bps`;
}

function formatSeconds(v: number | null): string {
  if (v === null || !Number.isFinite(v)) return 'n/a';
  return `${(v / 1000).toFixed(1)}s`;
}

export function TraderDemoScreen({ initialData }: TraderDemoScreenProps) {
  const query = useTraderView<DemoData>('demo', {}, initialData);
  const data = query.data;

  if (!data) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Demo follower"
          description="Repeats each fill of the CONTROL paper book as a market order on the Binance demo venue. The demo venue validates nothing."
        />
        <TraderNav current="demo" />
        {query.isError ? (
          <StateNotice
            kind="error"
            title="The trader data did not load."
            description={query.error?.message}
            action={
              <Button
                type="button"
                variant="outline"
                onClick={() => query.refetch()}
                className="min-h-[44px] px-4 rounded-[12px] font-semibold"
              >
                Try again
              </Button>
            }
          />
        ) : (
          <StateNotice kind="loading" title="Loading the trader..." />
        )}
      </div>
    );
  }

  const { demo, nowMs } = data;
  const { state, summary } = demo;
  const sortedOrders = [...demo.rows].sort((a, b) => b.paperT - a.paperT);

  return (
    <div className="space-y-6">
      <PageHeader
        title="Demo follower"
        description="Repeats each fill of the CONTROL paper book as a market order on the Binance demo venue. The demo venue validates nothing."
      />
      <TraderNav current="demo" />

      {/* State Panel */}
      <Panel title="State" level={2}>
        <div className="space-y-3 text-[14px]">
          <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
            <div>
              <span className="text-muted-foreground">Mode: </span>
              <span className="font-medium text-foreground">
                {state.enabled === true ? 'Sending' : state.enabled === false ? 'Dry run' : 'n/a'}
              </span>
            </div>

            {state.halted && (
              <div>
                <span className="text-down font-medium">
                  Halted: {state.haltReason ?? 'unknown'}
                </span>
              </div>
            )}

            <div>
              <span className="text-muted-foreground">{formatHeartbeat(nowMs, state.heartbeatAt)}</span>
            </div>

            <div>
              <span className="text-muted-foreground">Reconcile: </span>
              {state.lastReconcileAt !== null && Number.isFinite(state.lastReconcileAt) ? (
                <>
                  <span className="font-sans tabular-nums text-foreground">
                    {formatUtcDateTime(state.lastReconcileAt)}
                  </span>{' '}
                  {state.lastReconcileOk === true ? (
                    <span className="text-foreground">ok</span>
                  ) : state.lastReconcileOk === false ? (
                    <span className="text-down font-medium">failed</span>
                  ) : (
                    <span className="text-muted-foreground">n/a</span>
                  )}
                </>
              ) : (
                <span className="text-muted-foreground">n/a</span>
              )}
            </div>
          </div>

          {state.lastMismatches.length > 0 && (
            <div className="space-y-1 pt-1">
              {state.lastMismatches.map((m) => (
                <p key={m.symbol} className="text-down font-medium">
                  {coinOf(m.symbol)}: expected {m.expected}, venue {m.actual}
                </p>
              ))}
            </div>
          )}
        </div>
      </Panel>

      {/* Venue positions Panel */}
      <Panel title="Venue positions" level={2}>
        {demo.positions.length === 0 ? (
          <p className="text-[14px] text-muted-foreground">
            Flat: no position on the demo venue.
          </p>
        ) : (
          <div>
            <div className="hidden md:block overflow-x-auto rounded-[14px] border border-line bg-card">
              <table className="w-full text-left border-collapse">
                <caption className="sr-only">Venue positions</caption>
                <thead>
                  <tr className="border-b border-line text-[13px] font-semibold text-muted-foreground">
                    <th scope="col" className="py-3.5 px-4">Coin</th>
                    <th scope="col" className="py-3.5 px-4 text-right">Quantity</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line text-[14px]">
                  {demo.positions.map((pos) => (
                    <tr key={pos.symbol}>
                      <td className="py-3.5 px-4 font-medium text-foreground">{coinOf(pos.symbol)}</td>
                      <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">{pos.qty}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="md:hidden space-y-3">
              {demo.positions.map((pos) => (
                <div
                  key={pos.symbol}
                  className="bg-card rounded-[14px] p-4 border border-line flex flex-col gap-3"
                >
                  <div className="flex items-center justify-between">
                    <span className="text-[16px] font-semibold text-foreground">{coinOf(pos.symbol)}</span>
                    <span className="font-sans tabular-nums text-foreground">{pos.qty}</span>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </Panel>

      {/* Fills against paper Panel */}
      <Panel title="Fills against paper" level={2}>
        <div className="space-y-4">
          <div className="flex flex-wrap gap-x-6 gap-y-2 text-[14px]">
            <div>
              <span className="text-muted-foreground">Rows: </span>
              <span className="font-sans tabular-nums font-medium text-foreground">{summary.rows}</span>
            </div>
            <div>
              <span className="text-muted-foreground">Filled: </span>
              <span className="font-sans tabular-nums font-medium text-foreground">{summary.byStatus.filled}</span>
            </div>
            <div>
              <span className="text-muted-foreground">Rejected: </span>
              <span className="font-sans tabular-nums font-medium text-foreground">{summary.byStatus.rejected}</span>
            </div>
            <div>
              <span className="text-muted-foreground">Skipped: </span>
              <span className="font-sans tabular-nums font-medium text-foreground">{summary.byStatus.skipped}</span>
            </div>
            <div>
              <span className="text-muted-foreground">Late: </span>
              <span className="font-sans tabular-nums font-medium text-foreground">{summary.late}</span>
            </div>
            <div>
              <span className="text-muted-foreground">Compared: </span>
              <span className="font-sans tabular-nums font-medium text-foreground">{summary.compared}</span>
            </div>
            <div>
              <span className="text-muted-foreground">Commission: </span>
              <span className="font-sans tabular-nums font-medium text-foreground">{formatUsdt(summary.commission)}</span>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-[14px] pt-1 border-t border-line">
            <div>
              <h3 className="font-semibold text-foreground mb-1">Gap</h3>
              {summary.gapBps ? (
                <p className="font-sans tabular-nums text-foreground">
                  n: {summary.gapBps.n}, mean: {formatBps(summary.gapBps.mean, { signed: true })}, median:{' '}
                  {formatBps(summary.gapBps.median, { signed: true })}, min:{' '}
                  {formatBps(summary.gapBps.min, { signed: true })}, max:{' '}
                  {formatBps(summary.gapBps.max, { signed: true })}
                </p>
              ) : (
                <p className="text-muted-foreground">n/a</p>
              )}
            </div>

            <div>
              <h3 className="font-semibold text-foreground mb-1">Delay</h3>
              {summary.delayMs ? (
                <p className="font-sans tabular-nums text-foreground">
                  n: {summary.delayMs.n}, mean: {formatSeconds(summary.delayMs.mean)}, median:{' '}
                  {formatSeconds(summary.delayMs.median)}, min: {formatSeconds(summary.delayMs.min)}, max:{' '}
                  {formatSeconds(summary.delayMs.max)}
                </p>
              ) : (
                <p className="text-muted-foreground">n/a</p>
              )}
            </div>
          </div>

          <p className="text-[13px] text-muted-foreground">
            Gap is the demo fill against the paper fill in basis points.
          </p>
        </div>
      </Panel>

      {/* Orders Panel */}
      <Panel title="Orders" level={2}>
        {sortedOrders.length === 0 ? (
          <StateNotice kind="empty" title="No orders yet." />
        ) : (
          <div>
            <div className="hidden md:block overflow-x-auto rounded-[14px] border border-line bg-card">
              <table className="w-full text-left border-collapse">
                <caption className="sr-only">Demo orders</caption>
                <thead>
                  <tr className="border-b border-line text-[13px] font-semibold text-muted-foreground">
                    <th scope="col" className="py-3.5 px-4">Time</th>
                    <th scope="col" className="py-3.5 px-4">Coin</th>
                    <th scope="col" className="py-3.5 px-4">Side</th>
                    <th scope="col" className="py-3.5 px-4">Role</th>
                    <th scope="col" className="py-3.5 px-4 text-right">Paper price</th>
                    <th scope="col" className="py-3.5 px-4 text-right">Venue avg price</th>
                    <th scope="col" className="py-3.5 px-4">Status</th>
                    <th scope="col" className="py-3.5 px-4">Late</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line text-[14px]">
                  {sortedOrders.map((row) => (
                    <tr key={row.paperOrderId}>
                      <td className="py-3.5 px-4 font-sans tabular-nums text-foreground">
                        {formatUtcDateTime(row.paperT)}
                      </td>
                      <td className="py-3.5 px-4 font-medium text-foreground">{coinOf(row.symbol)}</td>
                      <td className="py-3.5 px-4 text-foreground">{row.side}</td>
                      <td className="py-3.5 px-4 text-foreground">{row.role}</td>
                      <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
                        {formatPrice(row.paperPrice)}
                      </td>
                      <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
                        {formatPrice(row.avgPrice)}
                      </td>
                      <td className="py-3.5 px-4 text-foreground">{row.status}</td>
                      <td className="py-3.5 px-4 text-ink-2">{row.late ? 'late' : ''}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="md:hidden space-y-3">
              {sortedOrders.map((row) => (
                <div
                  key={row.paperOrderId}
                  className="bg-card rounded-[14px] p-4 border border-line flex flex-col gap-3"
                >
                  <div className="flex items-center justify-between">
                    <span className="text-[16px] font-semibold text-foreground">{coinOf(row.symbol)}</span>
                    <span className="text-[13px] text-muted-foreground font-sans tabular-nums">
                      {formatUtcDateTime(row.paperT)}
                    </span>
                  </div>

                  <dl className="grid grid-cols-2 gap-2 text-[14px]">
                    <div>
                      <dt className="text-muted-foreground text-[12px]">Side / Role</dt>
                      <dd className="text-foreground">{row.side} / {row.role}</dd>
                    </div>
                    <div>
                      <dt className="text-muted-foreground text-[12px]">Status</dt>
                      <dd className="text-foreground">{row.status} {row.late ? '(late)' : ''}</dd>
                    </div>
                    <div>
                      <dt className="text-muted-foreground text-[12px]">Paper price</dt>
                      <dd className="font-sans tabular-nums text-foreground">{formatPrice(row.paperPrice)}</dd>
                    </div>
                    <div>
                      <dt className="text-muted-foreground text-[12px]">Venue avg price</dt>
                      <dd className="font-sans tabular-nums text-foreground">{formatPrice(row.avgPrice)}</dd>
                    </div>
                  </dl>
                </div>
              ))}
            </div>
          </div>
        )}
      </Panel>

      {demo.note && (
        <p className="text-[13px] text-muted-foreground">{demo.note}</p>
      )}

      <UpdatedAt
        dataUpdatedAt={query.dataUpdatedAt}
        isFetching={query.isFetching}
        isError={query.isError}
      />

      {demo.truncated && (
        <p className="text-[13px] text-muted-foreground">
          Some lists reached the 1,000 row read limit, so counts may be low.
        </p>
      )}
    </div>
  );
}
