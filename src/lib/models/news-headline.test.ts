// @vitest-environment node
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import {
  NewsHeadline,
  HEADLINE_TITLE_MAX,
  HEADLINE_URL_MAX,
} from './news-headline';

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
});

function makeValidHeadline(overrides = {}) {
  return {
    key: 'testkey1234567890abcdef',
    source: 'CoinDesk',
    title: 'Bitcoin reaches new heights',
    url: 'https://coindesk.com/article/1',
    publishedOn: 1700000000,
    firstSeenAt: new Date('2026-11-15T10:00:00Z'),
    symbols: ['BTCUSDT'],
    ...overrides,
  };
}

describe('NewsHeadline model', () => {
  it('exports HEADLINE_TITLE_MAX as 300 and HEADLINE_URL_MAX as 500', () => {
    expect(HEADLINE_TITLE_MAX).toBe(300);
    expect(HEADLINE_URL_MAX).toBe(500);
  });

  it('creates a headline document with valid fields', async () => {
    const doc = await NewsHeadline.create(makeValidHeadline());
    expect(doc.key).toBe('testkey1234567890abcdef');
    expect(doc.source).toBe('CoinDesk');
    expect(doc.title).toBe('Bitcoin reaches new heights');
    expect(doc.url).toBe('https://coindesk.com/article/1');
    expect(doc.publishedOn).toBe(1700000000);
    expect(doc.firstSeenAt).toEqual(new Date('2026-11-15T10:00:00Z'));
    expect(doc.symbols).toEqual(['BTCUSDT']);
  });

  it('rejects documents with missing required fields', async () => {
    await expect(NewsHeadline.create({ source: 'CoinDesk' })).rejects.toThrow();
  });

  it('enforces a unique index on key', async () => {
    await NewsHeadline.syncIndexes();
    await NewsHeadline.create(makeValidHeadline({ key: 'same-key' }));
    await expect(
      NewsHeadline.create(makeValidHeadline({ key: 'same-key', source: 'Other' }))
    ).rejects.toThrow();
  });

  it('has an index on firstSeenAt', async () => {
    await NewsHeadline.syncIndexes();
    const indexes = await NewsHeadline.collection.indexes();
    const firstSeenAtIndex = indexes.find((idx) => idx.key.firstSeenAt !== undefined);
    expect(firstSeenAtIndex).toBeDefined();
  });

  it('has no TTL index, so headlines are durable', async () => {
    await NewsHeadline.syncIndexes();
    const indexes = await NewsHeadline.collection.indexes();
    const ttlIndex = indexes.find((idx) => idx.expireAfterSeconds !== undefined);
    expect(ttlIndex).toBeUndefined();
  });

  it('rejects title longer than 300 characters', async () => {
    const longTitle = 'A'.repeat(HEADLINE_TITLE_MAX + 1);
    await expect(
      NewsHeadline.create(makeValidHeadline({ title: longTitle }))
    ).rejects.toThrow();
  });

  it('rejects url longer than 500 characters', async () => {
    const longUrl = 'https://example.com/' + 'a'.repeat(HEADLINE_URL_MAX);
    await expect(
      NewsHeadline.create(makeValidHeadline({ url: longUrl }))
    ).rejects.toThrow();
  });
});
