import type { Metadata } from 'next';
import { notFound, redirect } from 'next/navigation';
import { requireAdmin } from '@/lib/admin-auth';
import { connectDB } from '@/lib/mongodb';
import { buildView, ViewParamError, type DemoData } from '@/lib/trader/web/views';
import { TraderDemoScreen } from '@/components/trader-v2';

export const dynamic = 'force-dynamic';
export const metadata: Metadata = { title: 'Demo follower | Trader | CryptoWithAlgo' };

export default async function DemoPage() {
  const admin = await requireAdmin();
  if (!admin.ok) redirect('/dashboard');

  await connectDB();

  let data: DemoData;
  try {
    data = (await buildView('demo', new URLSearchParams())) as DemoData;
  } catch (err) {
    if (err instanceof ViewParamError) {
      notFound();
    }
    throw err;
  }

  return <TraderDemoScreen initialData={data} />;
}
