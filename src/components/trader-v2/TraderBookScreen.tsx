'use client';

import React, { useRef, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { PageHeader, Panel, StateNotice } from '@/components/kit';
import { Button } from '@/components/ui/button';
import { useTraderView } from '@/hooks/useTraderView';
import type { BookData } from '@/lib/trader/web/views';
import { cn } from '@/lib/utils';
import { ResultFigure } from './BooksTable';
import { ClosedPositionsTable } from './ClosedPositionsTable';
import {
  directionClass,
  formatDuration,
  formatPct,
  formatPrice,
  formatUsdt,
  formatUtcDateTime,
} from './format';
import { bookTag, coinOf } from './labels';
import { Pager } from './Pager';
import { Withheld } from './Withheld';
import { PairRail } from './PairRail';
import { TraderNav } from './TraderNav';
import { UpdatedAt } from './UpdatedAt';
import { VersionSelect } from './VersionSelect';

export interface TraderBookScreenProps {
  initialData: BookData;
}

export function TraderBookScreen({ initialData }: TraderBookScreenProps) {
  const router = useRouter();
  const closedPanelRef = useRef<HTMLDivElement>(null);

  const [version, setVersion] = useState<string>(
    String(initialData.selection.version)
  );
  const [page, setPage] = useState<number>(initialData.page);

  const params: Record<string, string> = { book: initialData.book, version };
  if (page > 1) params.page = String(page);

  const query = useTraderView<BookData>(
    'book',
    params,
    version === String(initialData.selection.version) && page === initialData.page ? initialData : undefined
  );

  const updateUrl = (nextVersion: string, nextPage: number) => {
    const q = new URLSearchParams({ version: nextVersion });
    if (nextPage > 1) q.set('page', String(nextPage));
    router.replace(`/trader/books/${initialData.book}?${q.toString()}`, { scroll: false });
  };

  // A version change reshapes the list, so the page goes back to 1 rather than landing empty.
  const handleVersionChange = (nextVersion: string) => {
    setVersion(nextVersion);
    setPage(1);
    updateUrl(nextVersion, 1);
  };

  const handlePageChange = (nextPage: number) => {
    setPage(nextPage);
    updateUrl(version, nextPage);
    closedPanelRef.current?.scrollIntoView({ behavior: 'auto' });
  };

  const data = query.data;

  if (!data) {
    return (
      <div className="space-y-6">
        <PageHeader
          title={initialData.ruleTag}
          description={initialData.description}
          actions={
            <Link
              href="/trader"
              className="inline-flex items-center min-h-[44px] px-3 rounded-[12px] text-[14px] font-medium text-ink-2 hover:bg-muted"
            >
              All books
            </Link>
          }
        />
        <TraderNav />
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
          <StateNotice
            kind="loading"
            title="Loading the trader..."
          />
        )}
      </div>
    );
  }

  const openPositions = data.positions.filter((p) => p.position.status === 'open');
  const closedPositions = data.positions.filter((p) => p.position.status === 'closed');
  const btcFull =
    data.access === 'full' && data.btc
      ? (data.btc as Partial<{
          meanAdjustedPct: number | null;
          meanTradePct: number | null;
          meanWithheld: string | null;
        }>)
      : null;

  return (
    <div className="space-y-6">
      <PageHeader
        title={data.ruleTag}
        description={data.description}
        actions={
          <Link
            href="/trader"
            className="inline-flex items-center min-h-[44px] px-3 rounded-[12px] text-[14px] font-medium text-ink-2 hover:bg-muted"
          >
            All books
          </Link>
        }
      />
      <TraderNav />

      {data.withheld === 'p1a-rule' && (
        <p className="text-[14px] text-muted-foreground leading-relaxed">
          P1-A failed its registered test. The project never reads its return, so only counts and entries are shown.
        </p>
      )}
      {data.withheld === 'pairs' && (
        <p className="text-[14px] text-muted-foreground leading-relaxed">
          This is the fixed-exit twin of a pair. Its results stay withheld until the pair has 100 closed pairs in one engine version.
        </p>
      )}

      <VersionSelect selection={data.selection} value={version} onChange={handleVersionChange} />

      <div
        aria-busy={query.isPlaceholderData}
        className={cn('space-y-6 transition-opacity motion-reduce:transition-none', query.isPlaceholderData && 'opacity-60')}
      >
        {/* Four count tiles */}
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
          <div className="bg-card rounded-[14px] p-4 border border-line">
            <div className="text-[12px] text-muted-foreground font-medium">Entries</div>
            <div className="text-[20px] font-semibold tabular-nums text-foreground mt-1">
              {data.counts.entries}
            </div>
          </div>
          <div className="bg-card rounded-[14px] p-4 border border-line">
            <div className="text-[12px] text-muted-foreground font-medium">Open</div>
            <div className="text-[20px] font-semibold tabular-nums text-foreground mt-1">
              {data.counts.open}
            </div>
          </div>
          <div className="bg-card rounded-[14px] p-4 border border-line">
            <div className="text-[12px] text-muted-foreground font-medium">Closed</div>
            <div className="text-[20px] font-semibold tabular-nums text-foreground mt-1">
              {data.counts.closed}
            </div>
          </div>
          <div className="bg-card rounded-[14px] p-4 border border-line">
            <div className="text-[12px] text-muted-foreground font-medium">Long / short</div>
            <div className="text-[20px] font-semibold tabular-nums text-foreground mt-1">
              {data.counts.long} / {data.counts.short}
            </div>
          </div>
        </div>

        {/* Result Panel */}
        <Panel title="Result" level={2}>
          <div className="space-y-4">
            <ResultFigure
              result={data.result}
              pairs={data.pair ? { closed: data.pair.closedPairs, min: data.pair.min } : null}
              align="left"
            />
            {data.access === 'full' && data.performance !== null && (
              <dl className="grid grid-cols-2 sm:grid-cols-4 gap-4 pt-4 border-t border-line text-[14px]">
                <div>
                  <dt className="text-muted-foreground text-[12px]">Closed trades</dt>
                  <dd className="font-sans tabular-nums text-foreground font-medium">
                    {data.performance.closedTrades}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground text-[12px]">Wins</dt>
                  <dd className="font-sans tabular-nums text-foreground font-medium">
                    {data.performance.wins}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground text-[12px]">Hit rate</dt>
                  <dd className="font-sans tabular-nums text-foreground font-medium">
                    {data.performance.hitRate !== null
                      ? formatPct(data.performance.hitRate * 100)
                      : 'n/a'}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground text-[12px]">Net P&L</dt>
                  <dd className={cn('font-sans tabular-nums font-medium', directionClass(data.performance.netPnl))}>
                    {formatUsdt(data.performance.netPnl, { signed: true })}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground text-[12px]">Fees</dt>
                  <dd className="font-sans tabular-nums text-foreground font-medium">
                    {formatUsdt(data.performance.fees)}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground text-[12px]">Funding</dt>
                  <dd className="font-sans tabular-nums text-foreground font-medium">
                    {formatUsdt(data.performance.funding)}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground text-[12px]">Average hold</dt>
                  <dd className="font-sans tabular-nums text-foreground font-medium">
                    {data.performance.avgHoldMs !== null
                      ? formatDuration(data.performance.avgHoldMs)
                      : 'n/a'}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground text-[12px]">Entry orders</dt>
                  <dd className="font-sans tabular-nums text-foreground text-[13px]">
                    {data.performance.entryOrders.filled} filled, {data.performance.entryOrders.expired} expired, {data.performance.entryOrders.cancelled} cancelled, {data.performance.entryOrders.rejected} rejected, {data.performance.entryOrders.resting} resting
                  </dd>
                </div>
              </dl>
            )}
          </div>
        </Panel>

        {/* Against BTC Panel */}
        <Panel title="Against BTC" level={2}>
          <div className="space-y-3">
            <p className="text-[14px] text-muted-foreground leading-relaxed">
              {"Each closed trade's return minus BTC perp's return over the same hold, before costs. Descriptive only."}
            </p>
            {data.btc === null ? (
              <span className="text-muted-foreground text-[14px]">n/a</span>
            ) : (
              <div className="space-y-3">
                {'above' in data.btc ? (
                  <div className="text-[16px] font-semibold tabular-nums text-foreground">
                    {data.btc.above} of {data.btc.counted} beat BTC
                  </div>
                ) : (
                  <div className="text-[14px]">
                    {data.btc.counted} closed trades counted.{' '}
                    <Withheld reason={data.withheld} pairs={data.pair ? { closed: data.pair.closedPairs, min: data.pair.min } : null} />
                  </div>
                )}
                {btcFull && typeof btcFull.meanAdjustedPct === 'number' ? (
                  <dl className="grid grid-cols-2 gap-4 text-[14px]">
                    <div>
                      <dt className="text-muted-foreground text-[12px]">Mean adjusted</dt>
                      <dd className={cn('font-sans tabular-nums font-medium', directionClass(btcFull.meanAdjustedPct))}>
                        {formatPct(btcFull.meanAdjustedPct, { signed: true })}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-muted-foreground text-[12px]">Mean traded</dt>
                      <dd className={cn('font-sans tabular-nums font-medium', directionClass(btcFull.meanTradePct ?? null))}>
                        {formatPct(btcFull.meanTradePct ?? null, { signed: true })}
                      </dd>
                    </div>
                  </dl>
                ) : (
                  <p className="text-[13px] text-muted-foreground">
                    {(btcFull && btcFull.meanWithheld) ||
                      'Means appear from 100 counted trades.'}
                  </p>
                )}
              </div>
            )}
          </div>
        </Panel>

        {/* Pair Panel */}
        {data.pair && (
          <Panel title="Pair" level={2}>
            <div className="space-y-4">
              <PairRail
                closed={data.pair.closedPairs}
                min={data.pair.min}
                label="Pair"
              />
              <div className="grid grid-cols-2 gap-4 text-[14px]">
                <div>
                  <span className="text-muted-foreground text-[12px] block">Static book</span>
                  <span className="font-semibold text-foreground">{bookTag(data.pair.staticBook)}</span>
                  <span className="text-muted-foreground text-[12px] block mt-1">
                    {data.pair.entries.static} entries
                  </span>
                </div>
                <div>
                  <span className="text-muted-foreground text-[12px] block">Dynamic book</span>
                  <span className="font-semibold text-foreground">{bookTag(data.pair.dynamicBook)}</span>
                  <span className="text-muted-foreground text-[12px] block mt-1">
                    {data.pair.entries.dynamic} entries
                  </span>
                </div>
              </div>

              <div>
                <span className="text-muted-foreground text-[12px] block mb-1">Dynamic entry kinds</span>
                <span className="text-[14px] text-foreground font-sans tabular-nums">
                  {[
                    `${data.pair.dynamicEntryKinds?.maker ?? 0} limit fills`,
                    `${data.pair.dynamicEntryKinds?.fallback ?? 0} market after the limit`,
                    ...((data.pair.dynamicEntryKinds?.market ?? 0) > 0 ? [`${data.pair.dynamicEntryKinds.market} market`] : []),
                  ].join(', ')}
                </span>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 pt-2 border-t border-line text-[14px]">
                <div>
                  <span className="text-muted-foreground text-[12px] block mb-1">Static exits</span>
                  <ul className="space-y-1 font-sans tabular-nums text-foreground">
                    {Object.entries(data.pair.exits.static).map(([category, count]) => (
                      <li key={category}>
                        {category.replace(/_/g, ' ')} {count}
                      </li>
                    ))}
                  </ul>
                </div>
                <div>
                  <span className="text-muted-foreground text-[12px] block mb-1">Dynamic exits</span>
                  <ul className="space-y-1 font-sans tabular-nums text-foreground">
                    {Object.entries(data.pair.exits.dynamic).map(([category, count]) => (
                      <li key={category}>
                        {category.replace(/_/g, ' ')} {count}
                      </li>
                    ))}
                  </ul>
                </div>
              </div>

              <div className="pt-2 border-t border-line">
                {data.pair.means !== null ? (
                  <div>
                    <div className="text-muted-foreground text-[12px]">
                      Dynamic minus static, mean per pair
                    </div>
                    <div className="flex items-center gap-2 mt-1">
                      <span className={cn('text-[16px] font-semibold font-sans tabular-nums', directionClass(data.pair.means.diff))}>
                        {formatPct(data.pair.means.diff * 100, { signed: true })}
                      </span>
                      <span className="text-[13px] text-muted-foreground tabular-nums">
                        (n: {data.pair.means.n})
                      </span>
                    </div>
                  </div>
                ) : (
                  <p className="text-[13px] text-muted-foreground">
                    {data.pair.meansWithheld}
                  </p>
                )}
              </div>
            </div>
          </Panel>
        )}

        {/* Exits and orders Panel */}
        <Panel title="Exits and orders" level={2}>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-6 text-[14px]">
            <div>
              <h3 className="text-[14px] font-semibold text-ink-2 mb-2">Exit reasons</h3>
              {Object.entries(data.exitReasons).length === 0 ? (
                <span className="text-muted-foreground">n/a</span>
              ) : (
                <ul className="space-y-1.5 font-sans tabular-nums text-foreground">
                  {Object.entries(data.exitReasons).map(([category, count]) => (
                    <li key={category}>
                      {category.replace(/_/g, ' ')} {count}
                    </li>
                  ))}
                </ul>
              )}
            </div>
            <div>
              <h3 className="text-[14px] font-semibold text-ink-2 mb-2">Orders</h3>
              {Object.entries(data.orders).length === 0 ? (
                <span className="text-muted-foreground">n/a</span>
              ) : (
                <ul className="space-y-1.5 font-sans tabular-nums text-foreground">
                  {Object.entries(data.orders).map(([orderType, count]) => (
                    <li key={orderType}>
                      {orderType} {count}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        </Panel>

        {/* Positions Panel */}
        <div ref={closedPanelRef}>
          <Panel title="Positions" level={2}>
            <div className="space-y-4">
              {openPositions.length > 0 && (
                <div className="space-y-2">
                  <h3 className="text-[14px] font-semibold text-ink-2">Open positions</h3>
                  <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
                    {openPositions.map((p) => (
                      <div
                        key={p.position.positionId}
                        className="bg-card rounded-[14px] p-3 border border-line flex flex-col gap-1 text-[13px]"
                      >
                        <div className="flex items-center justify-between font-semibold text-foreground">
                          <span>{coinOf(p.position.symbol)}</span>
                          <span className="font-medium text-foreground">
                            {p.position.side === 'long' ? 'Long' : 'Short'}
                          </span>
                        </div>
                        <div className="flex items-center justify-between font-sans tabular-nums text-foreground">
                          <span className="text-muted-foreground">Entry</span>
                          <span>{formatPrice(p.position.entryPrice)}</span>
                        </div>
                        <div className="flex items-center justify-between font-sans tabular-nums text-foreground">
                          <span className="text-muted-foreground">Entered</span>
                          <span>{formatUtcDateTime(p.position.entryT)}</span>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}
              <ClosedPositionsTable
                rows={closedPositions}
                caption={`Closed positions for ${data.ruleTag}`}
              />
              <Pager
                page={data.page}
                pageCount={data.pageCount}
                total={data.closedTotal}
                noun="closed"
                busy={query.isPlaceholderData}
                onChange={handlePageChange}
              />
            </div>
          </Panel>
        </div>
      </div>

      <UpdatedAt
        dataUpdatedAt={query.dataUpdatedAt}
        isFetching={query.isFetching}
        isError={query.isError}
      />
      {data.truncated && (
        <p className="text-[13px] text-muted-foreground">
          Some lists reached the 1,000 row read limit, so counts may be low.
        </p>
      )}
    </div>
  );
}
