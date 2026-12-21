'use client';

import React from 'react';
import { PageHeader, Panel, StateNotice } from '@/components/kit';
import { Button } from '@/components/ui/button';
import { useTraderView } from '@/hooks/useTraderView';
import type { LiveTradeFigures } from '@/lib/trader/live/figures';
import type { LiveData } from '@/lib/trader/web/views';
import { cn } from '@/lib/utils';
import { heldLiveHalt } from '@/lib/trader/web/health';
import { directionClass, formatDuration, formatPct, formatPrice, formatUsdt, formatUtcDateTime } from './format';
import { bookTag, coinOf } from './labels';
import { TraderNav } from './TraderNav';
import { UpdatedAt } from './UpdatedAt';

export interface TraderLiveScreenProps {
  initialData: LiveData;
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

function formatLeverage(
  plan: { leverage: number } | null,
  confirmed: number | null
): string {
  if (!plan) return 'n/a';
  const confStr = confirmed !== null ? `${confirmed}x confirmed` : 'n/a confirmed';
  return `${plan.leverage}x planned, ${confStr}`;
}

/** A result figure: n/a in muted text when missing, signed and coloured by direction otherwise (USDT or a percentage). */
function NetFigure({ value, usdt = false }: { value: number | null; usdt?: boolean }) {
  if (value === null || !Number.isFinite(value)) return NA;
  return (
    <span className={cn('font-sans tabular-nums font-medium', directionClass(value))}>
      {usdt ? formatUsdt(value, { signed: true }) : formatPct(value, { signed: true })}
    </span>
  );
}

/** The muted notes under a finished trade's close cause. */
function FinishedNotes({ figures, muted }: { figures: LiveTradeFigures | null; muted: boolean }) {
  if (muted || !figures) return null;
  return (
    <>
      {figures.venueStopFirst && <span className="block text-[12px] text-muted-foreground">venue stop first</span>}
      {figures.fundingMissing && <span className="block text-[12px] text-muted-foreground">funding missing</span>}
    </>
  );
}

const NA = <span className="text-muted-foreground">n/a</span>;

const LIVE_DESCRIPTION =
  'The leveraged follower of the four dynamic books, on the Binance demo venue. No live key is on the server. Mode and halt state are shown per venue below.';

function marginBasisNote(basis: 'entry' | 'sized' | null | undefined): string | null {
  return basis === 'entry' ? 'at entry' : basis === 'sized' ? 'sized' : null;
}

function leverageText(leverage: number | null | undefined): string | null {
  return typeof leverage === 'number' && Number.isFinite(leverage) ? `${leverage}x` : null;
}

export function TraderLiveScreen({ initialData }: TraderLiveScreenProps) {
  const query = useTraderView<LiveData>('live', {}, initialData);
  const data = query.data;

  if (!data) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Live follower"
          description={LIVE_DESCRIPTION}
        />
        <TraderNav current="live" />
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

  const { venues, nowMs, note } = data;

  return (
    <div className="space-y-6">
      <PageHeader
        title="Live follower"
        description={LIVE_DESCRIPTION}
      />
      <TraderNav current="live" />

      {venues.map((v) => {
        const title = v.venue === 'demo' ? 'Demo venue' : 'Live venue';

        if (v.neverUsed) {
          return (
            <Panel key={v.venue} title={title} level={2}>
              <p className="text-[14px] text-muted-foreground">Never used.</p>
            </Panel>
          );
        }

        const { state, counts, active, finished, summary, summaryWindow, openOrders } = v;

        return (
          <Panel key={v.venue} title={title} level={2}>
            <div className="space-y-6">
              {/* State Line */}
              <div className="space-y-3 text-[14px]">
                {state.nakedSymbols.length > 0 && (
                  <p className="text-down font-medium">
                    Coins without a stop: {state.nakedSymbols.join(', ')}
                  </p>
                )}

                <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
                  <div>
                    <span className="text-muted-foreground">Mode: </span>
                    <span className="font-medium text-foreground">
                      {state.enabled === true ? 'Sending' : state.enabled === false ? 'Dry run' : 'n/a'}
                    </span>
                  </div>

                  {state.halted && (
                    <div>
                      {heldLiveHalt(state) ? (
                        <span className="text-foreground font-medium">
                          Halted: {state.haltReason ?? 'unknown'}, held by the owner until {heldLiveHalt(state)!.until}
                        </span>
                      ) : (
                        <span className="text-down font-medium">
                          Halted: {state.haltReason ?? 'unknown'}
                        </span>
                      )}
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

                {state.lastFindings.length > 0 && (
                  <div className="space-y-1 pt-1">
                    {state.lastFindings.map((f, idx) => (
                      <p key={`${f.kind}-${f.symbol}-${idx}`} className="text-muted-foreground text-[13px]">
                        {f.kind} {f.symbol}: {f.detail}
                      </p>
                    ))}
                  </div>
                )}

                {/* Counts */}
                <p className="text-[14px] text-ink-2 font-medium pt-1">
                  {counts.trades} trades, {counts.wouldHaveSent} would have sent, {counts.skipped} skipped
                </p>
              </div>

              {/* Active Trades */}
              <div className="space-y-3">
                <h3 className="text-[15px] font-semibold text-foreground">Active trades</h3>
                {active.length === 0 ? (
                  <p className="text-[14px] text-muted-foreground">No active trades.</p>
                ) : (
                  <div>
                    <div className="hidden md:block overflow-x-auto rounded-[14px] border border-line bg-card">
                      <table className="w-full text-left border-collapse">
                        <caption className="sr-only">Active trades</caption>
                        <thead>
                          <tr className="border-b border-line text-[13px] font-semibold text-muted-foreground">
                            <th scope="col" className="py-3.5 px-4">Coin</th>
                            <th scope="col" className="py-3.5 px-4">Rule</th>
                            <th scope="col" className="py-3.5 px-4">Side</th>
                            <th scope="col" className="py-3.5 px-4">Phase</th>
                            <th scope="col" className="py-3.5 px-4">Leverage</th>
                            <th scope="col" className="py-3.5 px-4 text-right">Stop / Liq / Buffer</th>
                            <th scope="col" className="py-3.5 px-4 text-right">Entry</th>
                            <th scope="col" className="py-3.5 px-4 text-right">Margin</th>
                            <th
                              scope="col"
                              className="py-3.5 px-4 text-right"
                              title="The loss at the stop as a percentage of margin, before costs"
                            >
                              Stop % of margin
                              <span className="block text-[12px] font-normal">before costs</span>
                            </th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-line text-[14px]">
                          {active.map(({ trade, figures }) => {
                            const bufferPct = trade.plan?.buffer !== undefined
                              ? formatPct(trade.plan.buffer * 100)
                              : 'n/a';
                            const basisNote = marginBasisNote(figures?.marginBasis);

                            return (
                              <tr key={trade.tradeId}>
                                <td className="py-3.5 px-4 font-medium text-foreground">{coinOf(trade.symbol)}</td>
                                <td className="py-3.5 px-4 font-medium text-foreground">{bookTag(trade.book)}</td>
                                <td className="py-3.5 px-4 text-foreground">{trade.side}</td>
                                <td className="py-3.5 px-4 text-foreground">{trade.phase}</td>
                                <td className="py-3.5 px-4 text-foreground">
                                  {formatLeverage(trade.plan, trade.leverageConfirmed)}
                                </td>
                                <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
                                  {formatPrice(trade.stop?.triggerPrice ?? null)} (liq {formatPrice(trade.venueLiqPrice)}, buf {bufferPct})
                                </td>
                                <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
                                  {formatPrice(trade.entry?.avgPrice ?? null)}
                                </td>
                                <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
                                  {figures?.margin != null ? formatUsdt(figures.margin) : NA}
                                  {basisNote && <span className="block text-[12px] text-muted-foreground">{basisNote}</span>}
                                </td>
                                <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
                                  {figures?.stopPctOfMargin != null ? formatPct(figures.stopPctOfMargin) : NA}
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>

                    <div className="md:hidden space-y-3">
                      {active.map(({ trade, figures }) => {
                        const bufferPct = trade.plan?.buffer !== undefined
                          ? formatPct(trade.plan.buffer * 100)
                          : 'n/a';
                        const basisNote = marginBasisNote(figures?.marginBasis);

                        return (
                          <div
                            key={trade.tradeId}
                            className="bg-card rounded-[14px] p-4 border border-line flex flex-col gap-3"
                          >
                            <div className="flex items-center justify-between">
                              <div className="flex items-center gap-2">
                                <span className="text-[16px] font-semibold text-foreground">
                                  {coinOf(trade.symbol)}
                                </span>
                                <span className="text-ink-2 text-[13px] font-medium">
                                  {bookTag(trade.book)}
                                </span>
                              </div>
                              <span className="text-[14px] text-foreground">{trade.side}</span>
                            </div>

                            <dl className="grid grid-cols-2 gap-2 text-[14px]">
                              <div>
                                <dt className="text-muted-foreground text-[12px]">Phase</dt>
                                <dd className="text-foreground">{trade.phase}</dd>
                              </div>
                              <div>
                                <dt className="text-muted-foreground text-[12px]">Leverage</dt>
                                <dd className="text-foreground">{formatLeverage(trade.plan, trade.leverageConfirmed)}</dd>
                              </div>
                              <div>
                                <dt className="text-muted-foreground text-[12px]">Entry</dt>
                                <dd className="font-sans tabular-nums text-foreground">
                                  {formatPrice(trade.entry?.avgPrice ?? null)}
                                </dd>
                              </div>
                              <div>
                                <dt className="text-muted-foreground text-[12px]">Margin</dt>
                                <dd className="font-sans tabular-nums text-foreground">
                                  {figures?.margin != null ? formatUsdt(figures.margin) : NA}
                                  {basisNote && <span className="ml-1 text-[12px] text-muted-foreground">{basisNote}</span>}
                                </dd>
                              </div>
                              <div>
                                <dt className="text-muted-foreground text-[12px]">Stop % of margin (before costs)</dt>
                                <dd className="font-sans tabular-nums text-foreground">
                                  {figures?.stopPctOfMargin != null ? formatPct(figures.stopPctOfMargin) : NA}
                                </dd>
                              </div>
                              <div className="col-span-2">
                                <dt className="text-muted-foreground text-[12px]">Stop / Liq / Buffer</dt>
                                <dd className="font-sans tabular-nums text-foreground">
                                  {formatPrice(trade.stop?.triggerPrice ?? null)} (liq {formatPrice(trade.venueLiqPrice)}, buf {bufferPct})
                                </dd>
                              </div>
                            </dl>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}
              </div>

              {/* Finished Trades */}
              <div className="space-y-3">
                <h3 className="text-[15px] font-semibold text-foreground">Finished trades</h3>
                {finished.length === 0 ? (
                  <p className="text-[14px] text-muted-foreground">No finished trades.</p>
                ) : (
                  <div>
                    <div className="hidden md:block overflow-x-auto rounded-[14px] border border-line bg-card">
                      <table className="w-full text-left border-collapse">
                        <caption className="sr-only">Finished trades</caption>
                        <thead>
                          <tr className="border-b border-line text-[13px] font-semibold text-muted-foreground">
                            <th scope="col" className="py-3.5 px-4">Time</th>
                            <th scope="col" className="py-3.5 px-4">Coin</th>
                            <th scope="col" className="py-3.5 px-4">Rule</th>
                            <th scope="col" className="py-3.5 px-4">Side</th>
                            <th scope="col" className="py-3.5 px-4">Kind / Status</th>
                            <th scope="col" className="py-3.5 px-4 text-right">Leverage</th>
                            <th scope="col" className="py-3.5 px-4 text-right">Margin</th>
                            <th scope="col" className="py-3.5 px-4 text-right">Liq</th>
                            <th scope="col" className="py-3.5 px-4 text-right">Exit price</th>
                            <th scope="col" className="py-3.5 px-4 text-right">Net</th>
                            <th scope="col" className="py-3.5 px-4 text-right">Net % of margin</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-line text-[14px]">
                          {finished.map(({ trade, kind, figures }) => {
                            const isMutedKind = kind === 'would-have-sent' || kind === 'skipped';
                            let kindLabel = '';
                            if (kind === 'would-have-sent') {
                              kindLabel = 'Would have sent';
                            } else if (kind === 'skipped') {
                              kindLabel = `Skipped: ${trade.endReason ? trade.endReason.replace(/_/g, ' ') : ''}`;
                            } else {
                              kindLabel = `Closed: ${trade.closeCause ?? 'unknown'}`;
                            }

                            return (
                              <tr
                                key={trade.tradeId}
                                data-testid={`finished-row-${trade.tradeId}`}
                                className={isMutedKind ? 'text-ink-2' : undefined}
                              >
                                <td className="py-3.5 px-4 font-sans tabular-nums">
                                  {formatUtcDateTime(trade.updatedAt)}
                                </td>
                                <td className="py-3.5 px-4 font-medium">{coinOf(trade.symbol)}</td>
                                <td className="py-3.5 px-4 font-medium">{bookTag(trade.book)}</td>
                                <td className="py-3.5 px-4">{trade.side}</td>
                                <td className="py-3.5 px-4">
                                  {kindLabel}
                                  <FinishedNotes figures={figures} muted={isMutedKind} />
                                </td>
                                {isMutedKind ? (
                                  <td colSpan={6} />
                                ) : (
                                  <>
                                    <td className="py-3.5 px-4 text-right font-sans tabular-nums">
                                      {leverageText(figures?.leverage) ?? NA}
                                    </td>
                                    <td className="py-3.5 px-4 text-right font-sans tabular-nums">
                                      {figures?.margin != null ? formatUsdt(figures.margin) : NA}
                                    </td>
                                    <td className="py-3.5 px-4 text-right font-sans tabular-nums">
                                      {figures?.liquidationPrice != null ? formatPrice(figures.liquidationPrice) : NA}
                                    </td>
                                    <td className="py-3.5 px-4 text-right font-sans tabular-nums">
                                      {figures?.exitPrice != null ? formatPrice(figures.exitPrice) : NA}
                                    </td>
                                    <td className="py-3.5 px-4 text-right">
                                      <NetFigure value={trade.result?.net ?? null} usdt />
                                    </td>
                                    <td className="py-3.5 px-4 text-right">
                                      <NetFigure value={figures?.netPctOfMargin ?? null} />
                                    </td>
                                  </>
                                )}
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>

                    <div className="md:hidden space-y-3">
                      {finished.map(({ trade, kind, figures }) => {
                        const isMutedKind = kind === 'would-have-sent' || kind === 'skipped';
                        let kindLabel = '';
                        if (kind === 'would-have-sent') {
                          kindLabel = 'Would have sent';
                        } else if (kind === 'skipped') {
                          kindLabel = `Skipped: ${trade.endReason ? trade.endReason.replace(/_/g, ' ') : ''}`;
                        } else {
                          kindLabel = `Closed: ${trade.closeCause ?? 'unknown'}`;
                        }

                        return (
                          <div
                            key={trade.tradeId}
                            data-testid={`finished-row-${trade.tradeId}`}
                            className={cn(
                              'bg-card rounded-[14px] p-4 border border-line flex flex-col gap-3',
                              isMutedKind && 'text-ink-2'
                            )}
                          >
                            <div className="flex items-center justify-between">
                              <div className="flex items-center gap-2">
                                <span className="text-[16px] font-semibold">{coinOf(trade.symbol)}</span>
                                <span className="text-ink-2 text-[13px] font-medium">
                                  {bookTag(trade.book)}
                                </span>
                              </div>
                              <span className="text-[13px] text-muted-foreground font-sans tabular-nums">
                                {formatUtcDateTime(trade.updatedAt)}
                              </span>
                            </div>

                            <dl className="grid grid-cols-2 gap-2 text-[14px]">
                              <div>
                                <dt className="text-muted-foreground text-[12px]">Side</dt>
                                <dd>{trade.side}</dd>
                              </div>
                              <div>
                                <dt className="text-muted-foreground text-[12px]">Status</dt>
                                <dd>
                                  {kindLabel}
                                  <FinishedNotes figures={figures} muted={isMutedKind} />
                                </dd>
                              </div>
                              {!isMutedKind && (
                                <>
                                  <div>
                                    <dt className="text-muted-foreground text-[12px]">Leverage</dt>
                                    <dd className="font-sans tabular-nums">{leverageText(figures?.leverage) ?? NA}</dd>
                                  </div>
                                  <div>
                                    <dt className="text-muted-foreground text-[12px]">Margin</dt>
                                    <dd className="font-sans tabular-nums">
                                      {figures?.margin != null ? formatUsdt(figures.margin) : NA}
                                    </dd>
                                  </div>
                                  <div>
                                    <dt className="text-muted-foreground text-[12px]">Liq</dt>
                                    <dd className="font-sans tabular-nums">
                                      {figures?.liquidationPrice != null ? formatPrice(figures.liquidationPrice) : NA}
                                    </dd>
                                  </div>
                                  <div>
                                    <dt className="text-muted-foreground text-[12px]">Exit price</dt>
                                    <dd className="font-sans tabular-nums">
                                      {figures?.exitPrice != null ? formatPrice(figures.exitPrice) : NA}
                                    </dd>
                                  </div>
                                  <div>
                                    <dt className="text-muted-foreground text-[12px]">Net</dt>
                                    <dd>
                                      <NetFigure value={trade.result?.net ?? null} usdt />
                                    </dd>
                                  </div>
                                  <div>
                                    <dt className="text-muted-foreground text-[12px]">Net % of margin</dt>
                                    <dd>
                                      <NetFigure value={figures?.netPctOfMargin ?? null} />
                                    </dd>
                                  </div>
                                </>
                              )}
                            </dl>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}
              </div>

              {/* Summary */}
              <div className="space-y-2 pt-2 border-t border-line">
                <h3 className="text-[15px] font-semibold text-foreground">Summary</h3>
                {summary.closed === 0 ? (
                  <p className="text-[14px] text-muted-foreground">No finished trade yet.</p>
                ) : (
                  <div className="flex flex-wrap gap-x-6 gap-y-2 text-[14px]">
                    <div>
                      <span className="text-muted-foreground">Closed: </span>
                      <span className="font-sans tabular-nums font-medium text-foreground">{summary.closed}</span>
                    </div>
                    <div>
                      <span className="text-muted-foreground">With result: </span>
                      <span className="font-sans tabular-nums font-medium text-foreground">{summary.withResult}</span>
                    </div>
                    <div>
                      <span className="text-muted-foreground">Wins: </span>
                      <span className="font-sans tabular-nums font-medium text-foreground">{summary.wins}</span>
                    </div>
                    <div>
                      <span className="text-muted-foreground">Losses: </span>
                      <span className="font-sans tabular-nums font-medium text-foreground">{summary.losses}</span>
                    </div>
                    <div>
                      <span className="text-muted-foreground">Flat: </span>
                      <span className="font-sans tabular-nums font-medium text-foreground">{summary.flat}</span>
                    </div>
                    <div>
                      <span className="text-muted-foreground">Net: </span>
                      <span
                        className={cn(
                          'font-sans tabular-nums font-medium',
                          directionClass(summary.net)
                        )}
                      >
                        {formatUsdt(summary.net, { signed: true })}
                      </span>
                    </div>
                    <div>
                      <span className="text-muted-foreground">Commission: </span>
                      <span className="font-sans tabular-nums font-medium text-foreground">
                        {formatUsdt(summary.commission)}
                      </span>
                    </div>
                    <div>
                      <span className="text-muted-foreground">Funding: </span>
                      <span className="font-sans tabular-nums font-medium text-foreground">
                        {formatUsdt(summary.funding, { signed: true })}
                      </span>
                    </div>
                  </div>
                )}
                {summaryWindow && (
                  <p className="text-[13px] text-muted-foreground">
                    Summary over the last {summaryWindow.finishedRead} finished trades (at most {summaryWindow.cap}).
                  </p>
                )}
                {Object.keys(summary.byBook ?? {}).length > 0 && (
                  <div className="overflow-x-auto rounded-[14px] border border-line bg-card">
                    <table className="w-full text-left border-collapse">
                      <caption className="sr-only">Summary by book</caption>
                      <thead>
                        <tr className="border-b border-line text-[13px] font-semibold text-muted-foreground">
                          <th scope="col" className="py-3.5 px-4">Book</th>
                          <th scope="col" className="py-3.5 px-4 text-right">Closed</th>
                          <th scope="col" className="py-3.5 px-4 text-right">Wins</th>
                          <th scope="col" className="py-3.5 px-4 text-right">Losses</th>
                          <th scope="col" className="py-3.5 px-4 text-right">Net</th>
                          <th scope="col" className="py-3.5 px-4 text-right">Mean net % of margin</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-line text-[14px]">
                        {Object.entries(summary.byBook).map(([book, b]) => (
                          <tr key={book} data-testid={`book-row-${book}`}>
                            <td className="py-3.5 px-4 font-medium text-foreground">{bookTag(book)}</td>
                            <td className="py-3.5 px-4 text-right font-sans tabular-nums">{b.closed}</td>
                            <td className="py-3.5 px-4 text-right font-sans tabular-nums">{b.wins}</td>
                            <td className="py-3.5 px-4 text-right font-sans tabular-nums">{b.losses}</td>
                            <td className="py-3.5 px-4 text-right">
                              <NetFigure value={b.net} usdt />
                            </td>
                            <td className="py-3.5 px-4 text-right">
                              <NetFigure value={b.meanNetPctOfMargin} />
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>

              {/* Open Orders */}
              <div className="space-y-2 pt-2 border-t border-line">
                <h3 className="text-[15px] font-semibold text-foreground">
                  Open orders ({openOrders.length})
                </h3>
                {openOrders.length === 0 ? (
                  <p className="text-[14px] text-muted-foreground">No open orders.</p>
                ) : (
                  <div className="divide-y divide-line text-[14px]">
                    {openOrders.map((order) => (
                      <div
                        key={order.clientId}
                        className="py-2.5 flex flex-wrap items-center justify-between gap-3"
                      >
                        <div className="flex items-center gap-3">
                          <span className="font-medium text-foreground">{order.clientId}</span>
                          <span className="text-muted-foreground">{order.kind}</span>
                          <span className="text-foreground">{coinOf(order.symbol)}</span>
                        </div>
                        <div className="flex items-center gap-3 text-right">
                          <span className="text-foreground">{order.side}</span>
                          <span className="text-muted-foreground">{order.status}</span>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          </Panel>
        );
      })}

      {note && (
        <p className="text-[13px] text-muted-foreground">{note}</p>
      )}

      <p className="text-[13px] text-muted-foreground">
        Balances shown are as they were when a trade was sized, never the current balance.
      </p>

      <UpdatedAt
        dataUpdatedAt={query.dataUpdatedAt}
        isFetching={query.isFetching}
        isError={query.isError}
      />
    </div>
  );
}
