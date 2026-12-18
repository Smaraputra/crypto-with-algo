'use client';

import React, { useState } from 'react';
import { useRouter } from 'next/navigation';
import { PageHeader, Panel, StateNotice } from '@/components/kit';
import { Button } from '@/components/ui/button';
import { useTraderView } from '@/hooks/useTraderView';
import type { EngineData } from '@/lib/trader/web/views';
import { formatUtcDateTime } from './format';
import { eventLabel } from './labels';
import { RecentEvents } from './RecentEvents';
import { TraderNav } from './TraderNav';
import { UpdatedAt } from './UpdatedAt';

export interface TraderEngineScreenProps {
  initialData: EngineData;
  initialKind?: string;
}

const AUDIT_KINDS = [
  'order_placed',
  'order_filled',
  'order_expired',
  'order_rejected',
  'position_closed',
  'funding',
  'risk_block',
  'entry_lost',
  'exit_lost',
  'reentry_planned',
  'engine_start',
  'liquidation',
  'reading_mismatch',
] as const;

export function TraderEngineScreen({ initialData, initialKind = '' }: TraderEngineScreenProps) {
  const router = useRouter();
  const [kind, setKind] = useState<string>(initialKind);

  const params: Record<string, string> = {};
  if (kind) params.kind = kind;

  const matchesInitial = kind === initialKind;
  const query = useTraderView<EngineData>(
    'engine',
    params,
    matchesInitial ? initialData : undefined
  );

  const handleKindChange = (nextKind: string) => {
    setKind(nextKind);
    const q = new URLSearchParams();
    if (nextKind) q.set('kind', nextKind);
    const qs = q.toString();
    router.replace(qs ? `/trader/engine?${qs}` : '/trader/engine', { scroll: false });
  };

  const data = query.data;

  if (!data) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Engine"
          description="Engine versions, starts and the audit trail. Read only."
        />
        <TraderNav current="engine" />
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

  const { changes, engineVersion, starts, audit } = data;
  const sortedChanges = [...changes].sort((a, b) => b.version - a.version);

  return (
    <div className="space-y-6">
      <PageHeader
        title="Engine"
        description="Engine versions, starts and the audit trail. Read only."
      />
      <TraderNav current="engine" />

      {/* Versions Panel */}
      <Panel title="Versions" level={2}>
        <div className="divide-y divide-line">
          {sortedChanges.map((change) => {
            const isCurrent = change.version === engineVersion;
            return (
              <div key={change.version} className="py-4 space-y-2 first:pt-0 last:pb-0">
                <div className="flex items-center gap-3">
                  <span className="font-semibold text-[16px] text-foreground">
                    v{change.version}
                  </span>
                  <span className="font-sans tabular-nums text-[13px] text-muted-foreground">
                    {change.date}
                  </span>
                  {isCurrent && (
                    <span className="px-2 py-0.5 rounded-[8px] bg-muted text-[12px] font-semibold text-foreground">
                      current
                    </span>
                  )}
                </div>
                <p className="whitespace-pre-line text-ink-2 text-[14px] leading-relaxed">
                  {change.summary}
                </p>
              </div>
            );
          })}
        </div>
      </Panel>

      {/* Starts Panel */}
      <Panel title="Starts" level={2}>
        {starts.length === 0 ? (
          <StateNotice kind="empty" title="No engine starts recorded." />
        ) : (
          <ol className="divide-y divide-line text-[14px]">
            {starts.map((start, idx) => (
              <li
                key={`${start.t}-${idx}`}
                className="py-2.5 flex flex-wrap items-center gap-x-3 gap-y-1"
              >
                <span className="font-sans tabular-nums text-muted-foreground text-[13px]">
                  {formatUtcDateTime(start.t)}
                </span>
                <span className="font-semibold text-foreground">v{start.engineVersion}</span>
                {start.appendReadings === false && (
                  <span className="text-down font-medium">readings off</span>
                )}
              </li>
            ))}
          </ol>
        )}
      </Panel>

      {/* Audit Panel */}
      <Panel title="Audit" level={2}>
        <div className="space-y-4">
          <div className="flex items-center gap-3">
            <label
              htmlFor="audit-kind-select"
              className="text-[13px] font-medium text-muted-foreground"
            >
              Kind
            </label>
            <select
              id="audit-kind-select"
              aria-label="Kind"
              value={kind}
              onChange={(e) => handleKindChange(e.target.value)}
              className="bg-card border border-line rounded-[8px] px-3 py-1.5 text-[14px] text-foreground focus-visible:outline-3 focus-visible:outline-ring min-h-[44px]"
            >
              <option value="">All kinds</option>
              {AUDIT_KINDS.map((k) => (
                <option key={k} value={k}>
                  {eventLabel(k)}
                </option>
              ))}
            </select>
          </div>

          <RecentEvents events={audit} />
        </div>
      </Panel>

      <UpdatedAt
        dataUpdatedAt={query.dataUpdatedAt}
        isFetching={query.isFetching}
        isError={query.isError}
      />
    </div>
  );
}
