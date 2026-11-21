import type { Metadata } from 'next';
import { notFound, redirect } from 'next/navigation';
import { requireAdmin } from '@/lib/admin-auth';
import { connectDB } from '@/lib/mongodb';
import { TRADER_BOOKS } from '@/lib/trader/types';
import { buildView, ViewParamError, type BookData } from '@/lib/trader/web/views';
import { TraderBookScreen } from '@/components/trader-v2';

export const dynamic = 'force-dynamic';

export interface BookPageProps {
  params: Promise<{ book: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}

export async function generateMetadata(props: BookPageProps): Promise<Metadata> {
  const { book } = await props.params;
  return {
    title: `${book} | Trader | CryptoWithAlgo`,
  };
}

function firstParam(val: string | string[] | undefined): string {
  if (Array.isArray(val)) return val[0] ?? '';
  return val ?? '';
}

export default async function BookPage(props: BookPageProps) {
  const admin = await requireAdmin();
  if (!admin.ok) redirect('/dashboard');

  const { book } = await props.params;
  if (!(TRADER_BOOKS as readonly string[]).includes(book)) {
    notFound();
  }

  const sp = await props.searchParams;
  const version = firstParam(sp?.version);

  await connectDB();

  const params = new URLSearchParams({ book });
  if (version) {
    params.set('version', version);
  }

  let data: BookData;
  try {
    data = (await buildView('book', params)) as BookData;
  } catch (err) {
    if (err instanceof ViewParamError) {
      notFound();
    }
    throw err;
  }

  return <TraderBookScreen initialData={data} />;
}
