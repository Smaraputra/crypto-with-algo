import React from 'react';
import { notFound } from 'next/navigation';
import { connectDB } from '@/lib/mongodb';
import { buildView, ViewParamError, type BookData, type OverviewData, type PositionsData, type VersionsData } from '@/lib/trader/web/views';
import { TraderBookScreen, TraderCompareScreen, TraderOverviewScreen, TraderPositionsScreen } from '@/components/trader-v2';

/** The overview's reads, inside the page's Suspense so the header and nav stream first. */
export async function OverviewSection() {
  await connectDB();
  const data = (await buildView('overview', new URLSearchParams())) as OverviewData;
  return <TraderOverviewScreen initialData={data} />;
}

export interface BookSectionProps {
  book: string;
  version: string;
  page: string;
  rmin: string;
  rmax: string;
}

export async function BookSection({ book, version, page, rmin, rmax }: BookSectionProps) {
  await connectDB();
  const params = new URLSearchParams({ book });
  if (version) params.set('version', version);
  if (page) params.set('page', page);
  if (rmin) params.set('rmin', rmin);
  if (rmax) params.set('rmax', rmax);

  let data: BookData;
  try {
    data = (await buildView('book', params)) as BookData;
  } catch (err) {
    if (err instanceof ViewParamError) notFound();
    throw err;
  }
  return <TraderBookScreen initialData={data} />;
}

export interface PositionsSectionProps {
  book: string;
  status: string;
  symbol: string;
  version: string;
  page: string;
}

export async function PositionsSection({ book, status, symbol, version, page }: PositionsSectionProps) {
  await connectDB();
  const params = new URLSearchParams();
  if (book) params.set('book', book);
  if (status) params.set('status', status);
  if (symbol) params.set('symbol', symbol);
  if (version) params.set('version', version);
  if (page) params.set('page', page);

  let data: PositionsData;
  try {
    data = (await buildView('positions', params)) as PositionsData;
  } catch (err) {
    if (err instanceof ViewParamError) notFound();
    throw err;
  }

  // The screen compares its filters with these to reuse the server data, so give it the effective values:
  // the version and page the server used when the URL left them out or asked beyond the last page.
  const initialFilters = { book, status, symbol, version: version || String(data.selection.version), page: String(data.page) };
  return <TraderPositionsScreen initialData={data} initialFilters={initialFilters} />;
}

export interface CompareSectionProps {
  /** The validated ?version= value, null when the URL gave none (or 'all'): the screen opens on the current version. */
  version: number | null;
}

export async function CompareSection({ version }: CompareSectionProps) {
  await connectDB();
  const data = (await buildView('versions', new URLSearchParams())) as VersionsData;
  return <TraderCompareScreen initialData={data} initialVersion={version ?? data.current} />;
}
