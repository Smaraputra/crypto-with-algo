import { createHash } from 'node:crypto';
import type { CryptoNewsItem } from '@/types/news';
import {
  NewsHeadline,
  type INewsHeadline,
  HEADLINE_TITLE_MAX,
  HEADLINE_URL_MAX,
} from '@/lib/models/news-headline';

export { HEADLINE_TITLE_MAX, HEADLINE_URL_MAX, type INewsHeadline };

export function headlineKey(source: string, url: string): string {
  return createHash('sha256').update(`${source}\n${url}`).digest('hex');
}

export function toHeadlineDoc(
  item: CryptoNewsItem,
  symbol: string,
  fetchedAt: Date
): (Omit<INewsHeadline, 'symbols'> & { symbol: string }) | null {
  if (!item || typeof item.url !== 'string' || item.url.length > HEADLINE_URL_MAX) {
    return null;
  }

  try {
    const parsed = new URL(item.url);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      return null;
    }
  } catch {
    return null;
  }

  if (typeof item.title !== 'string') {
    return null;
  }

  const trimmedTitle = item.title.trim();
  if (trimmedTitle.length === 0) {
    return null;
  }

  // An item with no source is skipped rather than stored under a made-up one.
  if (typeof item.source !== 'string' || item.source.trim().length === 0) {
    return null;
  }

  // The feed parser turns a missing or unparseable pubDate into 0. That is
  // "no publisher timestamp", stored as null, never as a date in 1970.
  const publishedOn =
    typeof item.publishedOn === 'number' && Number.isFinite(item.publishedOn) && item.publishedOn > 0
      ? item.publishedOn
      : null;

  // Cut to the cap without leaving half of a surrogate pair at the end.
  let title = trimmedTitle.slice(0, HEADLINE_TITLE_MAX);
  const last = title.charCodeAt(title.length - 1);
  if (last >= 0xd800 && last <= 0xdbff) {
    title = title.slice(0, -1);
  }
  const source = item.source;
  const key = headlineKey(source, item.url);

  return {
    key,
    source,
    title,
    url: item.url,
    publishedOn,
    firstSeenAt: fetchedAt,
    symbol,
  };
}

export async function recordHeadlines(
  items: readonly CryptoNewsItem[],
  symbol: string,
  fetchedAt: Date
): Promise<{ written: number; skipped: number }> {
  if (!items || items.length === 0) {
    return { written: 0, skipped: 0 };
  }

  try {
    const validDocs: Array<Omit<INewsHeadline, 'symbols'> & { symbol: string }> = [];
    const seenKeys = new Set<string>();

    for (const item of items) {
      const doc = toHeadlineDoc(item, symbol, fetchedAt);
      if (doc && !seenKeys.has(doc.key)) {
        seenKeys.add(doc.key);
        validDocs.push(doc);
      }
    }

    if (validDocs.length === 0) {
      return { written: 0, skipped: items.length };
    }

    const operations = validDocs.map((doc) => ({
      updateOne: {
        filter: { key: doc.key },
        update: {
          $setOnInsert: {
            key: doc.key,
            source: doc.source,
            title: doc.title,
            url: doc.url,
            publishedOn: doc.publishedOn,
            firstSeenAt: doc.firstSeenAt,
          },
          $addToSet: {
            symbols: doc.symbol,
          },
        },
        upsert: true,
      },
    }));

    const result = await NewsHeadline.bulkWrite(operations, { ordered: false });
    const written = (result.upsertedCount ?? 0) + (result.modifiedCount ?? 0);
    const skipped = items.length - written;

    return { written, skipped };
  } catch (error) {
    console.error(
      'Failed to record headlines:',
      error instanceof Error ? error.message : String(error)
    );
    return { written: 0, skipped: items.length };
  }
}
