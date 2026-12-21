'use client';

import React, { useState } from 'react';
import { PageHeader, Panel, StateNotice } from '@/components/kit';
import { Button } from '@/components/ui/button';
import { useTraderView } from '@/hooks/useTraderView';
import type { TraderBook } from '@/lib/trader/types';
import type { OverviewData, VersionsData } from '@/lib/trader/web/views';
import { cn } from '@/lib/utils';
import { BooksTable } from './BooksTable';
import { bookTag } from './labels';
import { KpiLine } from './KpiLine';
import { LazyCompareDotPlot } from './CompareDotPlotLazy';
import { PositionsTable } from './PositionsTable';
import { RecentEvents } from './RecentEvents';
import { StatusChips, statusHeadline } from './StatusChips';
import { TraderNav } from './TraderNav';
import { UpdatedAt } from './UpdatedAt';
import { VersionMap } from './VersionMap';
import { VersionSelect } from './VersionSelect';

export interface TraderOverviewScreenProps {
  initialData: OverviewData;
}

function PlaceholderBlock({ label }: { label: string }) {
  return (
    <div className="bg-muted rounded-[14px] motion-safe:animate-pulse" style={{ height: 240 }}>
      <span className="sr-only">{label}</span>
    </div>
  );
}

export function TraderOverviewScreen({ initialData }: TraderOverviewScreenProps) {
  const [version, setVersion] = useState<string>(String(initialData.selection.version));
  const [showBooks, setShowBooks] = useState(false);
  const [showOpenTable, setShowOpenTable] = useState(false);

  const query = useTraderView<OverviewData>(
    'overview',
    { version },
    version === String(initialData.selection.version) ? initialData : undefined
  );

  // The versions map and the compare read a heavier view; it loads client-side after paint.
  const versionsQuery = useTraderView<VersionsData>(
    'versions',
    {},
    undefined,
    { staleTime: 60_000, refetchInterval: 300_000 }
  );

  const data = query.data;

  const pairsByBook: Partial<Record<TraderBook, { closed: number; min: number }>> = data
    ? Object.fromEntries(
        data.books.filter((b) => b.pairs !== null).map((b) => [b.book, { closed: b.pairs!.closed, min: b.pairs!.min }])
      )
    : {};

  if (!data) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Trader"
          description="Paper books, the demo follower, the signal notifier and the live follower. Read only: nothing on these pages changes the trader."
        />
        <TraderNav current="overview" />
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

  const versionsData = versionsQuery.data;
  const compareVersion = version === 'all' ? versionsData?.current : Number(version);
  const compareUsingCurrent = version === 'all';

  const versionsPanel = (label: string) =>
    versionsQuery.isError ? (
      <StateNotice
        kind="error"
        title="The versions data did not load."
        description={versionsQuery.error?.message}
        action={
          <Button
            type="button"
            variant="outline"
            onClick={() => versionsQuery.refetch()}
            className="min-h-[44px] px-4 rounded-[12px] font-semibold"
          >
            Try again
          </Button>
        }
      />
    ) : versionsData === undefined ? (
      <PlaceholderBlock label={label} />
    ) : null;

  return (
    <div className="space-y-6">
      <PageHeader
        title="Trader"
        description="Paper books, the demo follower, the signal notifier and the live follower. Read only: nothing on these pages changes the trader."
      />
      <TraderNav current="overview" />

      {/* Sticky status row: the health sentence, the version switch, the update time. */}
      <div className="sticky top-14 lg:top-16 z-30 -mx-1 px-1 bg-background">
        <div className="flex flex-wrap items-center gap-x-6 gap-y-2 py-2">
          <h2 className="text-[20px] font-semibold text-foreground tracking-tight">
            {statusHeadline(data.health)}
          </h2>
          <div className="min-w-0">
            <VersionSelect selection={data.selection} value={version} onChange={setVersion} />
          </div>
          <div className="ml-auto">
            <UpdatedAt
              dataUpdatedAt={query.dataUpdatedAt}
              isFetching={query.isFetching}
              isError={query.isError}
            />
          </div>
        </div>
      </div>

      <StatusChips
        health={data.health}
        deploy={data.deploy}
        restingOrders={data.restingOrders}
        lastEvaluatedBarT={data.lastEvaluatedBarT}
        nowMs={data.nowMs}
      />
      <KpiLine market={data.market} directions={data.directions} version={data.selection.version} />

      <div
        aria-busy={query.isPlaceholderData}
        className={cn('space-y-6 transition-opacity motion-reduce:transition-none', query.isPlaceholderData && 'opacity-60')}
      >
        <div className="grid grid-cols-1 xl:grid-cols-12 gap-6">
          <Panel title="Books by version" level={2} className="xl:col-span-8">
            {versionsPanel('Loading the books by version') ?? (versionsData ? <VersionMap data={versionsData} current={versionsData.current} /> : null)}
          </Panel>
          <Panel title="Open positions" level={2} className="xl:col-span-4">
            <PositionsTable
              rows={data.openPositions}
              nowMs={data.nowMs}
              caption="Open positions of every book"
              variant="compact"
              pairsByBook={pairsByBook}
            />
            <a
              href="#all-open-positions"
              onClick={() => setShowOpenTable(true)}
              className="mt-2 inline-flex min-h-[44px] items-center text-[14px] font-medium text-foreground underline underline-offset-2 rounded-[4px] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
            >
              Open the full table
            </a>
          </Panel>

          <Panel title="Compare books" level={2} className="xl:col-span-8">
            {versionsPanel('Loading the book comparison') ??
              (versionsData ? (
                <>
                  {compareUsingCurrent ? (
                    <p className="text-[13px] text-muted-foreground">Showing the current version.</p>
                  ) : null}
                  {compareVersion !== undefined ? (
                    <LazyCompareDotPlot data={versionsData} version={compareVersion} compact />
                  ) : null}
                </>
              ) : null)}
          </Panel>
          <Panel title="Recent events" level={2} className="xl:col-span-4">
            <div
              role="region"
              aria-label="Recent events"
              tabIndex={0}
              className="max-h-[420px] overflow-y-auto rounded-[4px] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
            >
              <RecentEvents events={data.events} />
            </div>
          </Panel>
        </div>

        <Panel title="Books" level={2}>
          <Button
            type="button"
            variant="outline"
            aria-expanded={showBooks}
            aria-controls="books-table-region"
            onClick={() => setShowBooks((v) => !v)}
            className="min-h-[44px] px-4 rounded-[12px] font-semibold"
          >
            {showBooks ? 'Hide the books table' : 'Show the books table'}
          </Button>
          <div id="books-table-region" className={showBooks ? 'mt-4' : undefined}>
            {showBooks ? <BooksTable books={data.books} /> : null}
          </div>
        </Panel>

        <div id="all-open-positions">
          <Panel title="All open positions" level={2}>
            <Button
              type="button"
              variant="outline"
              aria-expanded={showOpenTable}
              aria-controls="all-open-positions-region"
              onClick={() => setShowOpenTable((v) => !v)}
              className="min-h-[44px] px-4 rounded-[12px] font-semibold"
            >
              {showOpenTable ? 'Hide the open positions table' : 'Show the open positions table'}
            </Button>
            <div id="all-open-positions-region" className={showOpenTable ? 'mt-4' : undefined}>
              {showOpenTable ? (
                <PositionsTable
                  rows={data.openPositions}
                  nowMs={data.nowMs}
                  caption="Open positions of every book"
                  groupByBook
                  pairsByBook={pairsByBook}
                />
              ) : null}
            </div>
          </Panel>
        </div>
      </div>

      {data.truncated && (
        <p className="text-[13px] text-down">
          Figures for {data.truncatedBooks.map(bookTag).join(', ')} cover only the newest 1,000 positions of each book, so their counts and results are not complete.
        </p>
      )}
      {data.btc.minutesFound < data.btc.minutesAsked && (
        <p className="text-[13px] text-muted-foreground">
          BTC prices found for {data.btc.minutesFound} of {data.btc.minutesAsked} minutes. Beat-BTC counts fill in on later refreshes.
        </p>
      )}
    </div>
  );
}
