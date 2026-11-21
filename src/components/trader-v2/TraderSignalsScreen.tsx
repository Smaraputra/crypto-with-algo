'use client';

import React from 'react';
import { PageHeader, Panel, StateNotice } from '@/components/kit';
import { Button } from '@/components/ui/button';
import { useTraderView } from '@/hooks/useTraderView';
import type { SignalsData } from '@/lib/trader/web/views';
import { cn } from '@/lib/utils';
import { directionClass, formatDuration, formatPct, formatPrice, formatUtcDateTime } from './format';
import { bookTag, coinOf } from './labels';
import { TraderNav } from './TraderNav';
import { UpdatedAt } from './UpdatedAt';
import { Withheld } from './Withheld';

export interface TraderSignalsScreenProps {
  initialData: SignalsData;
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

export function TraderSignalsScreen({ initialData }: TraderSignalsScreenProps) {
  const query = useTraderView<SignalsData>('signals', {}, initialData);
  const data = query.data;

  if (!data) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Signals"
          description="The Telegram notifier: one post per entry of the posting rules, then the touches and the close."
        />
        <TraderNav current="signals" />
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

  const { state, posts, records, signals, nowMs, note } = data;
  const sortedSignals = [...signals].sort((a, b) => b.signal.signalBarT - a.signal.signalBarT);

  return (
    <div className="space-y-6">
      <PageHeader
        title="Signals"
        description="The Telegram notifier: one post per entry of the posting rules, then the touches and the close."
      />
      <TraderNav current="signals" />

      {/* Notifier Panel */}
      <Panel title="Notifier" level={2}>
        <div className="space-y-3 text-[14px]">
          <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
            <div>
              <span className="text-muted-foreground">Mode: </span>
              <span
                className={cn(
                  'font-medium',
                  state.mode === 'bad_credentials' ? 'text-down' : 'text-foreground'
                )}
              >
                {state.mode === 'live'
                  ? 'Sending to the channel'
                  : state.mode === 'dry_run'
                    ? 'Dry run'
                    : state.mode === 'bad_credentials'
                      ? 'Bad credentials'
                      : 'n/a'}
              </span>
            </div>

            {state.muted && (
              <div>
                <span className="text-down font-medium">Muted</span>
              </div>
            )}

            {state.lastError && (
              <div>
                <span className="text-down font-medium">{state.lastError}</span>
              </div>
            )}

            <div>
              <span className="text-muted-foreground">Last send: </span>
              <span className="font-sans tabular-nums text-foreground">
                {formatUtcDateTime(state.lastSendOkAt)}
              </span>
            </div>

            <div>
              <span className="text-muted-foreground">
                {formatHeartbeat(nowMs, state.heartbeatAt)}
              </span>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-x-6 gap-y-2 pt-1 border-t border-line">
            <span className="text-muted-foreground">Posts:</span>
            {Object.entries(posts).map(([status, count]) => (
              <div key={status} className="flex items-center gap-1.5">
                <span className="text-muted-foreground capitalize">{status.replace(/_/g, ' ')}:</span>
                <span className="font-sans tabular-nums font-medium text-foreground">{count}</span>
              </div>
            ))}
          </div>
        </div>
      </Panel>

      {/* Records Panel */}
      <Panel title="Records" level={2}>
        <div className="space-y-3">
          <div className="divide-y divide-line">
            {records.map((r) => {
              const rec = r.record;
              const hasMeanGross = 'meanGrossPct' in rec && typeof rec.meanGrossPct === 'number';
              const meanGrossPct = hasMeanGross ? rec.meanGrossPct : null;
              const touches = 'firstTarget' in rec ? rec : null;

              return (
                <div
                  key={r.rule}
                  data-testid={`record-row-${r.rule}`}
                  className="py-3 flex flex-wrap items-center justify-between gap-3 text-[14px]"
                >
                  <div className="flex items-center gap-3">
                    <span className="font-medium text-foreground">{r.rule}</span>
                    <span className="text-muted-foreground">
                      <span className="font-sans tabular-nums font-medium text-foreground">{rec.closed}</span> closed
                    </span>
                  </div>

                  <div className="flex flex-wrap items-center gap-4 text-right">
                    {r.withheld ? (
                      <Withheld reason={r.withheld} />
                    ) : meanGrossPct !== null && touches !== null ? (
                      <>
                        <div className="flex items-center gap-1.5">
                          <span
                            className={cn(
                              'font-sans tabular-nums font-medium',
                              directionClass(meanGrossPct)
                            )}
                          >
                            {formatPct(meanGrossPct * 100, { signed: true })}
                          </span>
                          <span className="text-muted-foreground">mean gross a trade</span>
                        </div>
                        <div className="text-muted-foreground">
                          <span className="font-sans tabular-nums">{touches.firstTarget}</span> target first,{' '}
                          <span className="font-sans tabular-nums">{touches.firstStop}</span> stop first,{' '}
                          <span className="font-sans tabular-nums">{touches.firstNeither}</span> neither
                        </div>
                      </>
                    ) : (
                      <span className="text-muted-foreground">n/a</span>
                    )}
                  </div>
                </div>
              );
            })}
          </div>

          <p className="text-[13px] text-muted-foreground pt-1">
            Before costs. Records are descriptive and validate nothing.
          </p>
        </div>
      </Panel>

      {/* Recent signals Panel */}
      <Panel title="Recent signals" level={2}>
        {sortedSignals.length === 0 ? (
          <StateNotice kind="empty" title="No signals yet." />
        ) : (
          <div>
            <div className="hidden md:block overflow-x-auto rounded-[14px] border border-line bg-card">
              <table className="w-full text-left border-collapse">
                <caption className="sr-only">Recent signals</caption>
                <thead>
                  <tr className="border-b border-line text-[13px] font-semibold text-muted-foreground">
                    <th scope="col" className="py-3.5 px-4">Rule</th>
                    <th scope="col" className="py-3.5 px-4">Coin</th>
                    <th scope="col" className="py-3.5 px-4">Side</th>
                    <th scope="col" className="py-3.5 px-4 text-right">Entry price</th>
                    <th scope="col" className="py-3.5 px-4">Signal bar time</th>
                    <th scope="col" className="py-3.5 px-4">Status</th>
                    <th scope="col" className="py-3.5 px-4 text-right">Result</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line text-[14px]">
                  {sortedSignals.map(({ signal, access }) => {
                    const statusText = signal.closed === null
                      ? 'open'
                      : `closed, ${signal.closed.exitReason ?? 'unknown'}`;

                    let resultNode: React.ReactNode;
                    if (signal.closed && 'grossPct' in signal.closed && typeof signal.closed.grossPct === 'number') {
                      resultNode = (
                        <span
                          className={cn(
                            'font-sans tabular-nums font-medium',
                            directionClass(signal.closed.grossPct)
                          )}
                        >
                          {formatPct(signal.closed.grossPct * 100, { signed: true })}
                        </span>
                      );
                    } else if (access === 'entry-only' || signal.book === 'p1a') {
                      resultNode = <Withheld reason="p1a-rule" />;
                    } else {
                      resultNode = <span className="text-muted-foreground">n/a</span>;
                    }

                    return (
                      <tr key={signal.positionId}>
                        <td className="py-3.5 px-4 font-medium text-foreground">{bookTag(signal.book)}</td>
                        <td className="py-3.5 px-4 font-medium text-foreground">{coinOf(signal.symbol)}</td>
                        <td className="py-3.5 px-4 text-foreground">{signal.side}</td>
                        <td className="py-3.5 px-4 text-right font-sans tabular-nums text-foreground">
                          {formatPrice(signal.entryPrice)}
                        </td>
                        <td className="py-3.5 px-4 font-sans tabular-nums text-foreground">
                          {formatUtcDateTime(signal.signalBarT)}
                        </td>
                        <td className="py-3.5 px-4 text-foreground">{statusText}</td>
                        <td className="py-3.5 px-4 text-right">{resultNode}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            <div className="md:hidden space-y-3">
              {sortedSignals.map(({ signal, access }) => {
                const statusText = signal.closed === null
                  ? 'open'
                  : `closed, ${signal.closed.exitReason ?? 'unknown'}`;

                let resultNode: React.ReactNode;
                if (signal.closed && 'grossPct' in signal.closed && typeof signal.closed.grossPct === 'number') {
                  resultNode = (
                    <span
                      className={cn(
                        'font-sans tabular-nums font-medium',
                        directionClass(signal.closed.grossPct)
                      )}
                    >
                      {formatPct(signal.closed.grossPct * 100, { signed: true })}
                    </span>
                  );
                } else if (access === 'entry-only' || signal.book === 'p1a') {
                  resultNode = <Withheld reason="p1a-rule" />;
                } else {
                  resultNode = <span className="text-muted-foreground">n/a</span>;
                }

                return (
                  <div
                    key={signal.positionId}
                    className="bg-card rounded-[14px] p-4 border border-line flex flex-col gap-3"
                  >
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-2">
                        <span className="text-[16px] font-semibold text-foreground">
                          {coinOf(signal.symbol)}
                        </span>
                        <span className="text-ink-2 text-[13px] font-medium">
                          {bookTag(signal.book)}
                        </span>
                      </div>
                      <span className="text-[14px] text-foreground">{signal.side}</span>
                    </div>

                    <dl className="grid grid-cols-2 gap-2 text-[14px]">
                      <div>
                        <dt className="text-muted-foreground text-[12px]">Signal bar</dt>
                        <dd className="font-sans tabular-nums text-foreground">
                          {formatUtcDateTime(signal.signalBarT)}
                        </dd>
                      </div>
                      <div>
                        <dt className="text-muted-foreground text-[12px]">Entry price</dt>
                        <dd className="font-sans tabular-nums text-foreground">
                          {formatPrice(signal.entryPrice)}
                        </dd>
                      </div>
                      <div>
                        <dt className="text-muted-foreground text-[12px]">Status</dt>
                        <dd className="text-foreground">{statusText}</dd>
                      </div>
                      <div>
                        <dt className="text-muted-foreground text-[12px]">Result</dt>
                        <dd>{resultNode}</dd>
                      </div>
                    </dl>
                  </div>
                );
              })}
            </div>
          </div>
        )}
      </Panel>

      {note && (
        <p className="text-[13px] text-muted-foreground">{note}</p>
      )}

      <UpdatedAt
        dataUpdatedAt={query.dataUpdatedAt}
        isFetching={query.isFetching}
        isError={query.isError}
      />
    </div>
  );
}
