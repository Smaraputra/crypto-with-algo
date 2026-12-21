import React from 'react';
import { cn } from '@/lib/utils';
import type { MarketContext } from '@/lib/trader/web/market-context';
import type { OverviewData } from '@/lib/trader/web/views';
import { directionClass, formatPct } from './format';

export interface KpiLineProps {
  market: MarketContext | null;
  directions: OverviewData['directions'];
  /** The engine version the closed count covers: a number, or 'all'. */
  version?: number | 'all';
  className?: string;
}

function Kpi({ label, children, tone }: { label: string; children: React.ReactNode; tone?: string }) {
  return (
    <div className="flex flex-col gap-1">
      <span className="text-[12px] text-muted-foreground">{label}</span>
      <span className={cn('text-[20px] font-semibold tabular-nums', tone ?? 'text-foreground')}>{children}</span>
    </div>
  );
}

/** The four headline figures in one line: BTC perp 24h and 7 days, open positions, closed in the version. */
export function KpiLine({ market, directions, version, className }: KpiLineProps) {
  const closedLabel =
    version === 'all' ? 'Closed in all versions' : version === undefined ? 'Closed in this version' : `Closed in v${version}`;
  return (
    <div className={cn('flex flex-wrap gap-x-8 gap-y-3', className)}>
      <Kpi label="BTC perp, 24h" tone={directionClass(market !== null ? market.btc24hPct : null)}>
        {market !== null ? formatPct(market.btc24hPct, { signed: true }) : 'n/a'}
      </Kpi>
      <Kpi label="BTC perp, 7 days" tone={directionClass(market !== null ? market.btc7dPct : null)}>
        {market !== null ? formatPct(market.btc7dPct, { signed: true }) : 'n/a'}
      </Kpi>
      <Kpi label="Open positions">
        {directions.open.long} long, {directions.open.short} short
      </Kpi>
      <Kpi label={closedLabel}>
        {directions.closed.long} long, {directions.closed.short} short
      </Kpi>
    </div>
  );
}
