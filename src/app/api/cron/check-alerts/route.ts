import { isObjectIdOrHexString } from 'mongoose';
import { NextRequest, NextResponse } from 'next/server';
import { connectDB } from '@/lib/mongodb';
import { Alert, type IAlert } from '@/lib/models/alert';
import { Portfolio, type IPortfolio } from '@/lib/models/portfolio';
import { getSpotPrices } from '@/lib/spot-prices';
import { verifyCronSecret } from '@/lib/cron-auth';
import { withJobRun } from '@/lib/job-run';

function isWithinCooldown(alert: IAlert): boolean {
  if (!alert.lastTriggeredAt) return false;
  const cooldownMs = alert.cooldownMinutes * 60 * 1000;
  return Date.now() - new Date(alert.lastTriggeredAt).getTime() < cooldownMs;
}

type AlertPortfolio = Pick<IPortfolio, 'userId'> & {
  _id: unknown;
  holdings: Array<Pick<IPortfolio['holdings'][number], 'symbol' | 'quantity' | 'avgBuyPrice'>>;
};
type PortfolioMap = Map<string, AlertPortfolio>;

/** The portfolios that the alerts name. A malformed id would fail the query for every alert. */
async function loadPortfolios(alerts: IAlert[]): Promise<PortfolioMap> {
  const ids = [
    ...new Set(alerts.map((a) => a.portfolioId).filter((id) => isObjectIdOrHexString(id))),
  ];
  if (ids.length === 0) return new Map();
  const portfolios = await Portfolio.find({ _id: { $in: ids } })
    .select('userId holdings.symbol holdings.quantity holdings.avgBuyPrice')
    .lean<AlertPortfolio[]>();
  return new Map(portfolios.map((p) => [String(p._id), p]));
}

/** The alert's portfolio, only when the same user owns both. */
function ownPortfolio(alert: IAlert, portfolios: PortfolioMap): AlertPortfolio | null {
  const portfolio = portfolios.get(alert.portfolioId ?? '');
  return portfolio && portfolio.userId === alert.userId ? portfolio : null;
}

async function evaluatePriceAlerts(
  alerts: IAlert[],
  prices: Record<string, number>
): Promise<IAlert[]> {
  const triggered: IAlert[] = [];
  const now = new Date();

  for (const alert of alerts) {
    const price = prices[alert.symbol];
    if (price === undefined) continue;

    let shouldTrigger = false;

    switch (alert.type) {
      case 'price_above':
        shouldTrigger = alert.targetPrice !== null && price >= alert.targetPrice;
        break;
      case 'price_below':
        shouldTrigger = alert.targetPrice !== null && price <= alert.targetPrice;
        break;
      case 'price_change_pct':
        if (alert.referencePrice !== null && alert.percentChange !== null) {
          const pctChange =
            ((price - alert.referencePrice) / alert.referencePrice) * 100;
          shouldTrigger = Math.abs(pctChange) >= Math.abs(alert.percentChange);
        }
        break;
    }

    if (!shouldTrigger) continue;
    if (alert.recurring && isWithinCooldown(alert)) continue;

    if (alert.recurring) {
      await Alert.updateOne(
        { _id: alert._id },
        { lastTriggeredAt: now, triggeredAt: now }
      );
    } else {
      await Alert.updateOne(
        { _id: alert._id },
        { status: 'triggered', triggeredAt: now }
      );
    }
    triggered.push(alert);
  }

  return triggered;
}

async function evaluatePortfolioAlerts(
  alerts: IAlert[],
  portfolios: PortfolioMap,
  prices: Record<string, number>
): Promise<IAlert[]> {
  const triggered: IAlert[] = [];
  const now = new Date();

  for (const alert of alerts) {
    const portfolio = ownPortfolio(alert, portfolios);
    if (!portfolio) continue;

    // Without a price for every coin the total is only a lower bound: enough to
    // say that it is above a target, and never that it is below one.
    let totalValue = 0;
    let complete = true;
    for (const holding of portfolio.holdings) {
      const holdingPrice = prices[holding.symbol];
      if (holdingPrice !== undefined) {
        totalValue += holding.quantity * holdingPrice;
      } else if (holding.quantity > 0) {
        complete = false;
      }
    }

    let shouldTrigger = false;

    if (
      alert.type === 'portfolio_value_above' &&
      alert.targetPrice !== null
    ) {
      shouldTrigger = totalValue >= alert.targetPrice;
    } else if (
      alert.type === 'portfolio_value_below' &&
      alert.targetPrice !== null
    ) {
      shouldTrigger = complete && totalValue <= alert.targetPrice;
    }

    if (!shouldTrigger) continue;
    if (alert.recurring && isWithinCooldown(alert)) continue;

    if (alert.recurring) {
      await Alert.updateOne(
        { _id: alert._id },
        { lastTriggeredAt: now, triggeredAt: now }
      );
    } else {
      await Alert.updateOne(
        { _id: alert._id },
        { status: 'triggered', triggeredAt: now }
      );
    }
    triggered.push(alert);
  }

  return triggered;
}

async function evaluateHoldingAlerts(
  alerts: IAlert[],
  portfolios: PortfolioMap,
  prices: Record<string, number>
): Promise<IAlert[]> {
  const triggered: IAlert[] = [];
  const now = new Date();

  for (const alert of alerts) {
    const portfolio = ownPortfolio(alert, portfolios);
    if (!portfolio) continue;

    const holding = portfolio.holdings.find(
      (h: { symbol: string }) => h.symbol === alert.symbol
    );
    if (!holding || holding.avgBuyPrice === 0) continue;

    const currentPrice = prices[alert.symbol];
    if (currentPrice === undefined) continue;

    const pctChange =
      ((currentPrice - holding.avgBuyPrice) / holding.avgBuyPrice) * 100;

    if (alert.percentChange === null) continue;
    const shouldTrigger = Math.abs(pctChange) >= Math.abs(alert.percentChange);

    if (!shouldTrigger) continue;
    if (alert.recurring && isWithinCooldown(alert)) continue;

    if (alert.recurring) {
      await Alert.updateOne(
        { _id: alert._id },
        { lastTriggeredAt: now, triggeredAt: now }
      );
    } else {
      await Alert.updateOne(
        { _id: alert._id },
        { status: 'triggered', triggeredAt: now }
      );
    }
    triggered.push(alert);
  }

  return triggered;
}

async function handler(req: NextRequest) {
  if (!verifyCronSecret(req)) {
    return NextResponse.json({ error: 'Unauthorized' }, { status: 401 });
  }

  await connectDB();
  const activeAlerts: IAlert[] = await Alert.find({ status: 'active' });

  if (activeAlerts.length === 0) {
    return NextResponse.json({ evaluated: 0, triggered: 0 });
  }

  const priceAlerts = activeAlerts.filter((a) =>
    ['price_above', 'price_below', 'price_change_pct'].includes(a.type)
  );
  const portfolioAlerts = activeAlerts.filter((a) =>
    ['portfolio_value_above', 'portfolio_value_below'].includes(a.type)
  );
  const holdingAlerts = activeAlerts.filter((a) => a.type === 'holding_change_pct');

  // Collect all needed symbols
  const allSymbols = new Set<string>();
  for (const a of priceAlerts) {
    if (a.symbol) allSymbols.add(a.symbol);
  }
  const portfolios = await loadPortfolios([...portfolioAlerts, ...holdingAlerts]);
  for (const p of portfolios.values()) {
    for (const h of p.holdings) allSymbols.add(h.symbol);
  }
  for (const a of holdingAlerts) {
    if (a.symbol) allSymbols.add(a.symbol);
  }

  const prices = await getSpotPrices([...allSymbols]);

  const allTriggered: IAlert[] = [];

  if (priceAlerts.length > 0) {
    const t = await evaluatePriceAlerts(priceAlerts, prices);
    allTriggered.push(...t);
  }

  if (portfolioAlerts.length > 0) {
    const t = await evaluatePortfolioAlerts(portfolioAlerts, portfolios, prices);
    allTriggered.push(...t);
  }

  if (holdingAlerts.length > 0) {
    const t = await evaluateHoldingAlerts(holdingAlerts, portfolios, prices);
    allTriggered.push(...t);
  }

  return NextResponse.json({
    evaluated: activeAlerts.length,
    triggered: allTriggered.length,
  });
}

// The wrapper only records that the run happened and what it returned.
// A 401 writes nothing.
export const GET = withJobRun('check-alerts', handler);
