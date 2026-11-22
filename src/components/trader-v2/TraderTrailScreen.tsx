'use client';

import React from 'react';
import Link from 'next/link';
import { PageHeader, Panel, StateNotice } from '@/components/kit';
import { Button } from '@/components/ui/button';
import { useTraderView } from '@/hooks/useTraderView';
import { LIVE_CLOSE_CAUSE_WORDS } from '@/lib/trader/live/figures';
import type { TrailData } from '@/lib/trader/web/views';
import { cn } from '@/lib/utils';
import { directionClass, formatPct, formatPrice, formatUsdt, formatUtcDateTime } from './format';
import { coinOf } from './labels';
import { RecentEvents } from './RecentEvents';
import { TraderNav } from './TraderNav';
import { UpdatedAt } from './UpdatedAt';
import { Withheld } from './Withheld';

export interface TraderTrailScreenProps {
  initialData: TrailData;
  positionId: string;
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-muted-foreground text-[12px]">{label}</dt>
      <dd className="font-sans tabular-nums text-foreground text-[14px] font-medium">{children}</dd>
    </div>
  );
}

const NA = <span className="text-muted-foreground">n/a</span>;

const ROLE_WORDS: Record<string, string> = { entry: 'Entry order', exit: 'Exit order' };

/** The trail of one position: the position, then every order with its fills and events. Read only. */
export function TraderTrailScreen({ initialData, positionId }: TraderTrailScreenProps) {
  const query = useTraderView<TrailData>('trail', { book: initialData.book, positionId }, initialData);
  const data = query.data ?? initialData;
  const p = data.position;
  const follower = data.follower ?? [];
  const withheld = <Withheld reason={data.withheld} />;

  const title = p ? `${data.ruleTag} ${coinOf(p.symbol)} ${p.side === 'long' ? 'long' : 'short'}` : `${data.ruleTag} position`;

  return (
    <div className="space-y-6">
      <PageHeader title={title} description="Every order of this position, with its fills and events. Read only." />
      <TraderNav current="positions" />
      <Link href="/trader/positions" className="inline-flex min-h-[44px] items-center text-[14px] text-ink-2 hover:text-foreground">
        All positions
      </Link>

      {query.isError && !query.data ? (
        <StateNotice
          kind="error"
          title="The trail did not load."
          description={query.error?.message}
          action={
            <Button type="button" variant="outline" onClick={() => query.refetch()} className="min-h-[44px] px-4 rounded-[12px] font-semibold">
              Try again
            </Button>
          }
        />
      ) : p === null ? (
        <StateNotice kind="empty" title="Position not found." description="It is not among the newest 1,000 positions of this book." />
      ) : (
        <>
          <Panel title="Position" level={2}>
            <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
              <Field label="Status">{p.status === 'open' ? 'Open' : 'Closed'}</Field>
              <Field label="Entry">{formatPrice(p.entryPrice)}</Field>
              <Field label="Entered">{formatUtcDateTime(p.entryT)}</Field>
              <Field label="Time stop">{formatUtcDateTime(p.exitPlan.timeStopAt ?? null)}</Field>
              <Field label="Exit">{'exitPrice' in p ? formatPrice(p.exitPrice) : withheld}</Field>
              <Field label="Result">
                {'realisedPnl' in p ? (
                  <span className={cn(directionClass(p.realisedPnl))}>{formatUsdt(p.realisedPnl, { signed: true })}</span>
                ) : (
                  withheld
                )}
              </Field>
              <Field label="Exit reason">{p.exitReason ?? <span className="text-muted-foreground">n/a</span>}</Field>
              <Field label="Exited">{formatUtcDateTime(p.exitT)}</Field>
              <Field label="Engine version">{`v${p.engineVersion}`}</Field>
            </dl>
          </Panel>

          <Panel title="Follower" level={2}>
            {follower.length === 0 ? (
              <p className="text-[14px] text-muted-foreground">Not followed.</p>
            ) : (
              <div className="space-y-6">
                {follower.map(({ venue, trade, figures }) => {
                  const net = trade.result?.net ?? null;
                  return (
                    <div key={venue} className="space-y-3" data-testid={`follower-${venue}`}>
                      <h3 className="text-[13px] font-semibold text-ink-2">
                        {venue === 'demo' ? 'Demo venue' : 'Live venue'}, {trade.phase === 'ended' ? `ended: ${(trade.endReason ?? 'unknown').replace(/_/g, ' ')}` : trade.phase}
                      </h3>
                      <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
                        <Field label="Leverage">{figures.leverage !== null ? `${figures.leverage}x` : NA}</Field>
                        <Field label="Margin">
                          {figures.margin !== null ? formatUsdt(figures.margin) : NA}
                          {figures.marginBasis && (
                            <span className="ml-1 text-[12px] font-normal text-muted-foreground">
                              {figures.marginBasis === 'entry' ? 'at entry' : 'sized'}
                            </span>
                          )}
                        </Field>
                        <Field label="Notional">{figures.notional !== null ? formatUsdt(figures.notional) : NA}</Field>
                        <Field label="Entry">{figures.entryPrice !== null ? formatPrice(figures.entryPrice) : NA}</Field>
                        <Field label="Stop">{figures.stopPrice !== null ? formatPrice(figures.stopPrice) : NA}</Field>
                        <Field label="Stop % of margin (before costs)">
                          {figures.stopPctOfMargin !== null ? formatPct(figures.stopPctOfMargin) : NA}
                        </Field>
                        <Field label="Liquidation">
                          {figures.liquidationPrice !== null ? formatPrice(figures.liquidationPrice) : NA}
                        </Field>
                        <Field label="Exit">{figures.exitPrice !== null ? formatPrice(figures.exitPrice) : NA}</Field>
                        <Field label="Net">
                          {net !== null ? (
                            <span className={cn(directionClass(net))}>{formatUsdt(net, { signed: true })}</span>
                          ) : (
                            NA
                          )}
                        </Field>
                        <Field label="Net % of margin">
                          {figures.netPctOfMargin !== null ? (
                            <span className={cn(directionClass(figures.netPctOfMargin))}>
                              {formatPct(figures.netPctOfMargin, { signed: true })}
                            </span>
                          ) : (
                            NA
                          )}
                        </Field>
                        <Field label="Close cause">
                          {trade.closeCause ? (LIVE_CLOSE_CAUSE_WORDS[trade.closeCause] ?? trade.closeCause) : NA}
                          {figures.venueStopFirst && (
                            <span className="ml-1 text-[12px] font-normal text-muted-foreground">venue stop first</span>
                          )}
                          {figures.fundingMissing && (
                            <span className="ml-1 text-[12px] font-normal text-muted-foreground">funding missing</span>
                          )}
                        </Field>
                      </dl>
                    </div>
                  );
                })}
              </div>
            )}
          </Panel>

          {data.orders.length === 0 ? (
            <StateNotice kind="empty" title="No orders recorded for this position." />
          ) : (
            data.orders.map(({ order, fills, audit }) => (
              <Panel key={order.orderId} title={`${ROLE_WORDS[order.role] ?? 'Order'}, ${order.type}, ${order.status}`} level={2}>
                <div className="space-y-4">
                  <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
                    <Field label="Created">{formatUtcDateTime(order.createdAt)}</Field>
                    <Field label="Closed">{formatUtcDateTime(order.closedAt)}</Field>
                    <Field label="Reason">{order.reason ?? <span className="text-muted-foreground">n/a</span>}</Field>
                    <Field label="Engine version">{`v${order.engineVersion}`}</Field>
                  </dl>
                  <div>
                    <h3 className="text-[13px] font-semibold text-ink-2">Fills</h3>
                    {fills.length === 0 ? (
                      <p className="text-[14px] text-muted-foreground">No fill.</p>
                    ) : (
                      <ul className="divide-y divide-line">
                        {fills.map((f) => (
                          <li key={f.fillId} className="flex flex-wrap items-center justify-between gap-2 py-2 text-[14px] tabular-nums">
                            <span>{formatUtcDateTime(f.t)}</span>
                            <span className="text-ink-2">{f.liquidity}</span>
                            <span className="font-medium">{'price' in f && typeof f.price === 'number' ? formatPrice(f.price) : withheld}</span>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                  <div>
                    <h3 className="text-[13px] font-semibold text-ink-2">Events</h3>
                    <RecentEvents events={audit} />
                  </div>
                </div>
              </Panel>
            ))
          )}

          {data.truncated && (
            <p className="text-[13px] text-down">Some lists reached the 1,000 row read limit, so this trail may be incomplete.</p>
          )}
        </>
      )}

      <UpdatedAt dataUpdatedAt={query.dataUpdatedAt} isFetching={query.isFetching} isError={query.isError} />
    </div>
  );
}
