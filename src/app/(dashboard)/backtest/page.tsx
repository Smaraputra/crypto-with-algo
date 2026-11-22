import type { Metadata } from 'next';
import { redirect } from 'next/navigation';
import { BacktestScreen } from '@/components/backtest-v2';
import { requireAdmin } from '@/lib/admin-auth';

export const metadata: Metadata = {
  title: 'Backtest | CryptoWithAlgo',
};

// The guard sits in the page, not only in the layout: Next does not render a
// layout the client says it already holds, so a layout check can be skipped.
export default async function BacktestPage() {
  const admin = await requireAdmin();
  if (!admin.ok) {
    redirect('/market');
  }
  return <BacktestScreen />;
}
