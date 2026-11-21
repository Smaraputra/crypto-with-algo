'use client';

import React, { useState } from 'react';
import { PageHeader, Panel, StateNotice } from '@/components/kit';
import { Button } from '@/components/ui/button';
import { useTraderView } from '@/hooks/useTraderView';
import type { OverviewData } from '@/lib/trader/web/views';
import { BooksTable } from './BooksTable';
import { bookTag } from './labels';
import { ContextStrip } from './ContextStrip';
import { PositionsTable } from './PositionsTable';
import { RecentEvents } from './RecentEvents';
import { StatusLine } from './StatusLine';
import { TraderNav } from './TraderNav';
import { UpdatedAt } from './UpdatedAt';
import { VersionSelect } from './VersionSelect';

export interface TraderOverviewScreenProps {
  initialData: OverviewData;
}

export function TraderOverviewScreen({ initialData }: TraderOverviewScreenProps) {
  const [version, setVersion] = useState<string>(String(initialData.selection.version));

  const query = useTraderView<OverviewData>(
    'overview',
    { version },
    version === String(initialData.selection.version) ? initialData : undefined
  );

  const data = query.data;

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

  return (
    <div className="space-y-6">
      <PageHeader
        title="Trader"
        description="Paper books, the demo follower, the signal notifier and the live follower. Read only: nothing on these pages changes the trader."
      />
      <TraderNav current="overview" />
      <Panel>
        <StatusLine
          health={data.health}
          deploy={data.deploy}
          restingOrders={data.restingOrders}
          lastEvaluatedBarT={data.lastEvaluatedBarT}
          nowMs={data.nowMs}
        />
      </Panel>
      <ContextStrip market={data.market} directions={data.directions} version={data.selection.version} />
      <VersionSelect selection={data.selection} onChange={setVersion} />
      <Panel title="Open positions" level={2}>
        <PositionsTable
          rows={data.openPositions}
          nowMs={data.nowMs}
          caption="Open positions of every book"
        />
      </Panel>
      <Panel title="Books" level={2}>
        <BooksTable books={data.books} />
      </Panel>
      <Panel title="Recent events" level={2}>
        <RecentEvents events={data.events} />
      </Panel>
      <UpdatedAt
        dataUpdatedAt={query.dataUpdatedAt}
        isFetching={query.isFetching}
        isError={query.isError}
      />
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
