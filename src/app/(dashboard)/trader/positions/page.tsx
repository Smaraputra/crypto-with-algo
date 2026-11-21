import type { Metadata } from 'next';
import { notFound, redirect } from 'next/navigation';
import { requireAdmin } from '@/lib/admin-auth';
import { connectDB } from '@/lib/mongodb';
import { buildView, ViewParamError, type PositionsData } from '@/lib/trader/web/views';
import { TraderPositionsScreen } from '@/components/trader-v2';

export const dynamic = 'force-dynamic';
export const metadata: Metadata = { title: 'Positions | Trader | CryptoWithAlgo' };

export interface PositionsPageProps {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}

function firstParam(val: string | string[] | undefined): string {
  if (Array.isArray(val)) return val[0] ?? '';
  return val ?? '';
}

export default async function PositionsPage(props: PositionsPageProps) {
  const admin = await requireAdmin();
  if (!admin.ok) redirect('/dashboard');

  const sp = await props.searchParams;
  const book = firstParam(sp.book);
  const status = firstParam(sp.status);
  const symbol = firstParam(sp.symbol);
  const version = firstParam(sp.version);

  const initialFilters = { book, status, symbol, version };

  const params = new URLSearchParams();
  if (book) params.set('book', book);
  if (status) params.set('status', status);
  if (symbol) params.set('symbol', symbol);
  if (version) params.set('version', version);

  await connectDB();

  let data: PositionsData;
  try {
    data = (await buildView('positions', params)) as PositionsData;
  } catch (err) {
    if (err instanceof ViewParamError) {
      notFound();
    }
    throw err;
  }

  // The screen compares its version with this one to reuse the server data, so give it the effective version.
  const effectiveFilters = { ...initialFilters, version: initialFilters.version || String(data.selection.version) };
  return <TraderPositionsScreen initialData={data} initialFilters={effectiveFilters} />;
}
