import React from 'react';
import { cn } from '@/lib/utils';
import type { MarketContext } from '@/lib/trader/web/market-context';
import type { OverviewData } from '@/lib/trader/web/views';
import { directionClass, formatPct } from './format';

export interface ContextStripProps {
  market: MarketContext | null;
  directions: OverviewData['directions'];
  /** The engine version the closed count covers: a number, or 'all'. */
  version?: number | 'all';
  className?: string;
}

export function ContextStrip({ market, directions, version, className }: ContextStripProps) {
  const btc24hText = market !== null ? formatPct(market.btc24hPct, { signed: true }) : 'n/a';
  const btc7dText = market !== null ? formatPct(market.btc7dPct, { signed: true }) : 'n/a';
  const btc24hColor = directionClass(market !== null ? market.btc24hPct : null);
  const btc7dColor = directionClass(market !== null ? market.btc7dPct : null);

  const totalLong = directions.open.long + directions.closed.long;
  const totalShort = directions.open.short + directions.closed.short;
  const totalPositions = totalLong + totalShort;

  let oneSidedSentence: string | null = null;
  if (totalPositions > 0 && (totalLong === 0 || totalShort === 0)) {
    const side = totalLong > 0 ? 'long' : 'short';
    if (market !== null) {
      oneSidedSentence = `Every position is ${side} while BTC moved ${formatPct(market.btc7dPct, { signed: true })} in 7 days. Results so far mostly follow the market's direction.`;
    } else {
      oneSidedSentence = `Every position is ${side}. Results so far mostly follow the market's direction.`;
    }
  }

  return (
    <div className={cn('flex flex-col gap-3', className)}>
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        <div className="flex flex-col gap-1">
          <span className="text-[13px] text-muted-foreground">BTC perp, 24h</span>
          <span className={cn('text-[20px] font-semibold tabular-nums', btc24hColor)}>
            {btc24hText}
          </span>
        </div>

        <div className="flex flex-col gap-1">
          <span className="text-[13px] text-muted-foreground">BTC perp, 7 days</span>
          <span className={cn('text-[20px] font-semibold tabular-nums', btc7dColor)}>
            {btc7dText}
          </span>
        </div>

        <div className="flex flex-col gap-1">
          <span className="text-[13px] text-muted-foreground">Open positions</span>
          <span className="text-[20px] font-semibold tabular-nums text-foreground">
            {directions.open.long} long, {directions.open.short} short
          </span>
        </div>

        <div className="flex flex-col gap-1">
          <span className="text-[13px] text-muted-foreground">{version === 'all' ? 'Closed in all versions' : version === undefined ? 'Closed in this version' : `Closed in v${version}`}</span>
          <span className="text-[20px] font-semibold tabular-nums text-foreground">
            {directions.closed.long} long, {directions.closed.short} short
          </span>
        </div>
      </div>

      {oneSidedSentence ? (
        <p className="text-[13px] text-ink-2">{oneSidedSentence}</p>
      ) : null}
    </div>
  );
}
