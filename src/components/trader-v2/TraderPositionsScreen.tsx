'use client';

import React, { useState } from 'react';
import { useRouter } from 'next/navigation';
import { PageHeader, Panel, StateNotice } from '@/components/kit';
import { Button } from '@/components/ui/button';
import { useTraderView } from '@/hooks/useTraderView';
import type { PositionsData } from '@/lib/trader/web/views';
import { ClosedPositionsTable } from './ClosedPositionsTable';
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
  };
}

export function TraderPositionsScreen({
  initialData,
  initialFilters,
}: TraderPositionsScreenProps) {
  const router = useRouter();

  const [filters, setFilters] = useState<{ book: string; status: string; symbol: string }>({
    book: initialFilters.book,
    status: initialFilters.status,
    symbol: initialFilters.symbol,
  });

  const [version, setVersion] = useState<string>(
    initialFilters.version || String(initialData.selection.version)
  );

  const params: Record<string, string> = {};
  if (filters.book) params.book = filters.book;
  if (filters.status) params.status = filters.status;
  if (filters.symbol) params.symbol = filters.symbol;
  if (version) params.version = version;

  const matchesInitial =
    filters.book === initialFilters.book &&
    filters.status === initialFilters.status &&
    filters.symbol === initialFilters.symbol &&
    version === initialFilters.version;

  const query = useTraderView<PositionsData>(
    'positions',
    params,
    matchesInitial ? initialData : undefined
  );

  const updateUrl = (
    nextFilters: { book: string; status: string; symbol: string },
    nextVersion: string
  ) => {
    const q = new URLSearchParams();
    if (nextFilters.book) q.set('book', nextFilters.book);
    if (nextFilters.status) q.set('status', nextFilters.status);
    if (nextFilters.symbol) q.set('symbol', nextFilters.symbol);
    if (nextVersion) q.set('version', nextVersion);
    const qs = q.toString();
    router.replace(qs ? `/trader/positions?${qs}` : '/trader/positions', {
      scroll: false,
    });
  };

  const handleFiltersChange = (nextFilters: { book: string; status: string; symbol: string }) => {
    setFilters(nextFilters);
    updateUrl(nextFilters, version);
  };

  const handleVersionChange = (nextVersion: string) => {
    setVersion(nextVersion);
    updateUrl(filters, nextVersion);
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
      <VersionSelect selection={data.selection} onChange={handleVersionChange} />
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
        <Panel title="Closed" level={2}>
          <ClosedPositionsTable
            rows={data.closed}
            caption="Closed positions"
          />
        </Panel>
      )}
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
