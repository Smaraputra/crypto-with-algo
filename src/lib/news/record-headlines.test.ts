// @vitest-environment node
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import type { CryptoNewsItem } from '@/types/news';
import { NewsHeadline } from '@/lib/models/news-headline';
import {
  headlineKey,
  toHeadlineDoc,
  recordHeadlines,
  HEADLINE_TITLE_MAX,
  HEADLINE_URL_MAX,
} from './record-headlines';

let mongoServer: MongoMemoryServer;

beforeAll(async () => {
  mongoServer = await MongoMemoryServer.create();
  await mongoose.connect(mongoServer.getUri());
  await NewsHeadline.init();
}, 30_000);

afterAll(async () => {
  await mongoose.disconnect();
  await mongoServer.stop();
});

afterEach(async () => {
  await NewsHeadline.deleteMany({});
  vi.restoreAllMocks();
});

function makeItem(overrides: Partial<CryptoNewsItem> = {}): CryptoNewsItem {
  return {
    id: 'news-1',
    title: 'Bitcoin breaks through resistance level',
    url: 'https://news.example.com/btc-breakout',
    source: 'CoinDesk',
    body: 'Sample body text',
    categories: 'BTC,CRYPTO',
    publishedOn: 1700000000,
    imageUrl: 'https://news.example.com/image.jpg',
    ...overrides,
  };
}

describe('toHeadlineDoc and headlineKey', () => {
  const fetchedAt = new Date('2026-11-15T10:00:00Z');

  it('produces a stable key from source and url', () => {
    const key1 = headlineKey('CoinDesk', 'https://news.example.com/btc');
    const key2 = headlineKey('CoinDesk', 'https://news.example.com/btc');
    const keyDiffSource = headlineKey('CoinTelegraph', 'https://news.example.com/btc');
    const keyDiffUrl = headlineKey('CoinDesk', 'https://news.example.com/eth');

    expect(key1).toBe(key2);
    expect(key1).toHaveLength(64);
    expect(key1).not.toBe(keyDiffSource);
    expect(key1).not.toBe(keyDiffUrl);
  });

  it('returns null for a javascript: link', () => {
    const item = makeItem({ url: 'javascript:alert(1)' });
    const doc = toHeadlineDoc(item, 'BTCUSDT', fetchedAt);
    expect(doc).toBeNull();
  });

  it('returns null for a missing link', () => {
    const itemEmpty = makeItem({ url: '' });
    expect(toHeadlineDoc(itemEmpty, 'BTCUSDT', fetchedAt)).toBeNull();

    const itemMissing = makeItem({ url: undefined as unknown as string });
    expect(toHeadlineDoc(itemMissing, 'BTCUSDT', fetchedAt)).toBeNull();
  });

  it('cuts a 5,000-character title to 300 characters', () => {
    const longTitle = 'B'.repeat(5000);
    const item = makeItem({ title: longTitle });
    const doc = toHeadlineDoc(item, 'BTCUSDT', fetchedAt);

    expect(doc).not.toBeNull();
    expect(doc?.title).toHaveLength(HEADLINE_TITLE_MAX);
    expect(doc?.title).toBe('B'.repeat(HEADLINE_TITLE_MAX));
  });

  it('returns null for an empty or whitespace title', () => {
    expect(toHeadlineDoc(makeItem({ title: '' }), 'BTCUSDT', fetchedAt)).toBeNull();
    expect(toHeadlineDoc(makeItem({ title: '   \n  \t  ' }), 'BTCUSDT', fetchedAt)).toBeNull();
  });

  it('returns null for a missing source instead of storing a made-up one', () => {
    expect(toHeadlineDoc(makeItem({ source: '' }), 'BTCUSDT', fetchedAt)).toBeNull();
    expect(toHeadlineDoc(makeItem({ source: '   ' }), 'BTCUSDT', fetchedAt)).toBeNull();
  });

  it('stores a missing publisher timestamp as null, never as zero', () => {
    // parseFeed turns a missing or unparseable pubDate into 0.
    for (const bad of [0, -5, Number.NaN, undefined as unknown as number]) {
      const doc = toHeadlineDoc(makeItem({ publishedOn: bad }), 'BTCUSDT', fetchedAt);
      expect(doc).not.toBeNull();
      expect(doc!.publishedOn).toBeNull();
    }
    expect(toHeadlineDoc(makeItem({ publishedOn: 1794700000 }), 'BTCUSDT', fetchedAt)!.publishedOn).toBe(1794700000);
  });

  it('does not leave half of a surrogate pair when it cuts a title', () => {
    const title = 'a'.repeat(HEADLINE_TITLE_MAX - 1) + '\u{1F600}';
    const doc = toHeadlineDoc(makeItem({ title }), 'BTCUSDT', fetchedAt);
    expect(doc!.title).toBe('a'.repeat(HEADLINE_TITLE_MAX - 1));
  });

  it('returns null when a field is not a string', () => {
    expect(toHeadlineDoc(makeItem({ url: { $gt: '' } as unknown as string }), 'BTCUSDT', fetchedAt)).toBeNull();
    expect(toHeadlineDoc(makeItem({ title: { $gt: '' } as unknown as string }), 'BTCUSDT', fetchedAt)).toBeNull();
  });

  it('returns null for an url exceeding HEADLINE_URL_MAX', () => {
    const longUrl = 'https://example.com/' + 'x'.repeat(HEADLINE_URL_MAX);
    const item = makeItem({ url: longUrl });
    expect(toHeadlineDoc(item, 'BTCUSDT', fetchedAt)).toBeNull();
  });

  it('populates fields correctly for a valid item', () => {
    const item = makeItem();
    const doc = toHeadlineDoc(item, 'BTCUSDT', fetchedAt);

    expect(doc).toEqual({
      key: headlineKey(item.source, item.url),
      source: item.source,
      title: item.title,
      url: item.url,
      publishedOn: item.publishedOn,
      firstSeenAt: fetchedAt,
      symbol: 'BTCUSDT',
    });
  });
});

describe('recordHeadlines', () => {
  it('records the same item for BTCUSDT then ETHUSDT into one document with both symbols and the first firstSeenAt', async () => {
    const item = makeItem({
      title: 'Major protocol update announced',
      url: 'https://news.example.com/protocol-update',
      source: 'CryptoBriefing',
    });

    const firstTime = new Date('2026-11-15T08:00:00Z');
    const secondTime = new Date('2026-11-15T09:00:00Z');

    const res1 = await recordHeadlines([item], 'BTCUSDT', firstTime);
    expect(res1.written).toBe(1);
    expect(res1.skipped).toBe(0);

    const res2 = await recordHeadlines([item], 'ETHUSDT', secondTime);
    expect(res2.written).toBe(1);
    expect(res2.skipped).toBe(0);

    const docs = await NewsHeadline.find({}).lean();
    expect(docs).toHaveLength(1);
    expect(docs[0].key).toBe(headlineKey(item.source, item.url));
    expect(docs[0].symbols).toEqual(['BTCUSDT', 'ETHUSDT']);
    expect(docs[0].firstSeenAt).toEqual(firstTime);
  });

  it('yields { written: 0, skipped: n } and does not throw when bulkWrite rejects', async () => {
    const items = [
      makeItem({ url: 'https://news.example.com/item1' }),
      makeItem({ url: 'https://news.example.com/item2' }),
      makeItem({ url: 'https://news.example.com/item3' }),
    ];

    vi.spyOn(NewsHeadline, 'bulkWrite').mockRejectedValueOnce(
      new Error('Simulated database write failure')
    );
    const consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

    const result = await recordHeadlines(items, 'BTCUSDT', new Date());

    expect(result).toEqual({ written: 0, skipped: 3 });
    expect(consoleErrorSpy).toHaveBeenCalled();
  });

  it('stores only the valid item of a mixed batch, once, and keeps its first title on a later edit', async () => {
    const good = makeItem({ url: 'https://news.example.com/good', title: 'First title', publishedOn: 0 });
    const batch = [
      good,
      { ...good },
      makeItem({ url: 'javascript:alert(1)' }),
      makeItem({ url: 'https://news.example.com/untitled', title: '   ' }),
    ];
    const firstTime = new Date('2026-11-15T08:00:00Z');
    await recordHeadlines(batch, 'BTCUSDT', firstTime);
    await recordHeadlines([{ ...good, title: 'Edited title', publishedOn: 1794700000 }], 'BTCUSDT', new Date('2026-11-15T08:15:00Z'));

    const docs = await NewsHeadline.find({}).lean();
    expect(docs).toHaveLength(1);
    expect(docs[0].title).toBe('First title');
    expect(docs[0].publishedOn).toBeNull();
    expect(docs[0].firstSeenAt).toEqual(firstTime);
    expect(docs[0].symbols).toEqual(['BTCUSDT']);
  });

  it('returns { written: 0, skipped: 0 } when items array is empty', async () => {
    const result = await recordHeadlines([], 'BTCUSDT', new Date());
    expect(result).toEqual({ written: 0, skipped: 0 });
  });
});
