import type { Metadata } from 'next';
import { notFound, redirect } from 'next/navigation';
import { requireAdmin } from '@/lib/admin-auth';
import { connectDB } from '@/lib/mongodb';
import { TRADER_BOOKS } from '@/lib/trader/types';
import { buildView, ViewParamError, type TrailData } from '@/lib/trader/web/views';
import { TraderTrailScreen } from '@/components/trader-v2';

export const dynamic = 'force-dynamic';

export const metadata: Metadata = { title: 'Order trail | Trader | CryptoWithAlgo' };

export interface TrailPageProps {
  params: Promise<{ positionId: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}

export default async function TrailPage(props: TrailPageProps) {
  const admin = await requireAdmin();
  if (!admin.ok) redirect('/dashboard');

  const { positionId } = await props.params;
  const sp = await props.searchParams;
  const book = Array.isArray(sp.book) ? sp.book[0] : sp.book;
  if (!book || !(TRADER_BOOKS as readonly string[]).includes(book)) notFound();

  await connectDB();
  let data: TrailData;
  try {
    data = (await buildView('trail', new URLSearchParams({ book, positionId }))) as TrailData;
  } catch (err) {
    if (err instanceof ViewParamError) notFound();
    throw err;
  }
  return <TraderTrailScreen initialData={data} positionId={positionId} />;
}
