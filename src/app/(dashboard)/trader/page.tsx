import type { Metadata } from 'next';
import { redirect } from 'next/navigation';
import { requireAdmin } from '@/lib/admin-auth';
import { connectDB } from '@/lib/mongodb';
import { buildView, type OverviewData } from '@/lib/trader/web/views';
import { TraderOverviewScreen } from '@/components/trader-v2';

export const dynamic = 'force-dynamic';
export const metadata: Metadata = { title: 'Trader | CryptoWithAlgo' };

export default async function TraderPage() {
  const admin = await requireAdmin();
  if (!admin.ok) redirect('/dashboard');
  await connectDB();
  const data = (await buildView('overview', new URLSearchParams())) as OverviewData;
  return <TraderOverviewScreen initialData={data} />;
}
