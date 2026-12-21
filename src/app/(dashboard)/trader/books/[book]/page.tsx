import type { Metadata } from 'next';
import { notFound, redirect } from 'next/navigation';
import React, { Suspense } from 'react';
import { requireAdmin } from '@/lib/admin-auth';
import { TRADER_BOOKS } from '@/lib/trader/types';
import { parsePage, parseVersion, ViewParamError } from '@/lib/trader/web/views';
import { bookTag, TraderScreenSkeleton } from '@/components/trader-v2';
import { BookSection } from '../../_sections';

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
  if (!admin.ok) redirect('/market');

  const { book } = await props.params;
  if (!(TRADER_BOOKS as readonly string[]).includes(book)) {
    notFound();
  }

  const sp = await props.searchParams;
  const version = firstParam(sp?.version);
  const page = firstParam(sp?.page);
  const rmin = firstParam(sp?.rmin);
  const rmax = firstParam(sp?.rmax);

  try {
    parseVersion(version || null);
    parsePage(page || null);
    for (const [name, raw] of [['rmin', rmin], ['rmax', rmax]] as const) {
      if (raw !== '' && !Number.isFinite(Number(raw))) throw new ViewParamError(`${name} must be a number`);
    }
  } catch (err) {
    if (err instanceof ViewParamError) notFound();
    throw err;
  }

  return (
    <Suspense fallback={<TraderScreenSkeleton title={bookTag(book)} />}>
      <BookSection book={book} version={version} page={page} rmin={rmin} rmax={rmax} />
    </Suspense>
  );
}
