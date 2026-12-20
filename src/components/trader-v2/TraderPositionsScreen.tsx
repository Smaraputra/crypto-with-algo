'use client';

import React, { useRef, useState } from 'react';
import { useRouter } from 'next/navigation';
import { PageHeader, Panel, StateNotice } from '@/components/kit';
import { Button } from '@/components/ui/button';
import { useTraderView } from '@/hooks/useTraderView';
import type { PositionsData } from '@/lib/trader/web/views';
import { cn } from '@/lib/utils';
import { ClosedPositionsTable } from './ClosedPositionsTable';
import { Pager } from './Pager';
import { PositionsFilters } from './PositionsFilters';
import { PositionsTable } from './PositionsTable';
import { TraderNav } from './TraderNav';
import { UpdatedAt } from './UpdatedAt';
import { VersionSelect } from './VersionSelect';

export interface TraderPositionsScreenProps {
  initialData: PositionsData;
  initialFilters: {
    book: string;
    status: string;
    symbol: string;
    version: string;
    page: string;
  };
}

export function TraderPositionsScreen({
  initialData,
  initialFilters,
}: TraderPositionsScreenProps) {
  const router = useRouter();
  const closedPanelRef = useRef<HTMLDivElement>(null);

  const [filters, setFilters] = useState<{ book: string; status: string; symbol: string }>({
    book: initialFilters.book,
    status: initialFilters.status,
    symbol: initialFilters.symbol,
  });

  const [version, setVersion] = useState<string>(
    initialFilters.version || String(initialData.selection.version)
  );

  const [page, setPage] = useState<number>(initialData.page);

  const params: Record<string, string> = {};
  if (filters.book) params.book = filters.book;
  if (filters.status) params.status = filters.status;
  if (filters.symbol) params.symbol = filters.symbol;
  if (version) params.version = version;
  if (page > 1) params.page = String(page);

  const matchesInitial =
    filters.book === initialFilters.book &&
    filters.status === initialFilters.status &&
    filters.symbol === initialFilters.symbol &&
    version === initialFilters.version &&
    page === Number(initialFilters.page || '1');

  const query = useTraderView<PositionsData>(
    'positions',
    params,
    matchesInitial ? initialData : undefined
  );

  const updateUrl = (
    nextFilters: { book: string; status: string; symbol: string },
    nextVersion: string,
    nextPage: number
  ) => {
    const q = new URLSearchParams();
    if (nextFilters.book) q.set('book', nextFilters.book);
    if (nextFilters.status) q.set('status', nextFilters.status);
    if (nextFilters.symbol) q.set('symbol', nextFilters.symbol);
    if (nextVersion) q.set('version', nextVersion);
    if (nextPage > 1) q.set('page', String(nextPage));
    const qs = q.toString();
    router.replace(qs ? `/trader/positions?${qs}` : '/trader/positions', {
      scroll: false,
    });
  };

  // A filter or version change reshapes the list, so the page goes back to 1 rather than landing empty.
  const handleFiltersChange = (nextFilters: { book: string; status: string; symbol: string }) => {
    setFilters(nextFilters);
    setPage(1);
    updateUrl(nextFilters, version, 1);
  };

  const handleVersionChange = (nextVersion: string) => {
    setVersion(nextVersion);
    setPage(1);
    updateUrl(filters, nextVersion, 1);
  };

  const handlePageChange = (nextPage: number) => {
    setPage(nextPage);
    updateUrl(filters, version, nextPage);
    closedPanelRef.current?.scrollIntoView({ behavior: 'auto' });
  };

  const data = query.data;

  if (!data) {
    return (
      <div className="space-y-6">
        <PageHeader title="Positions" />
        <TraderNav current="positions" />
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

  return (
    <div className="space-y-6">
      <PageHeader title="Positions" />
      <TraderNav current="positions" />
      <PositionsFilters value={filters} onChange={handleFiltersChange} />
      <VersionSelect selection={data.selection} value={version} onChange={handleVersionChange} />
      <div
        aria-busy={query.isPlaceholderData}
        className={cn('space-y-6 transition-opacity motion-reduce:transition-none', query.isPlaceholderData && 'opacity-60')}
      >
        {filters.status !== 'closed' && (
          <Panel title="Open" level={2}>
            <PositionsTable
              rows={data.open}
              nowMs={data.nowMs}
              caption="Open positions"
            />
          </Panel>
        )}
        {filters.status !== 'open' && (
          <div ref={closedPanelRef}>
            <Panel title="Closed" level={2}>
              <div className="space-y-4">
                <ClosedPositionsTable
                  rows={data.closed}
                  caption="Closed positions"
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
        )}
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
