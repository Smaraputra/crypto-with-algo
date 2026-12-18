// @vitest-environment node
import { createHash } from 'node:crypto';
import {
  chmodSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  statSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { NEWS_FEEDS } from '@/lib/external/news-feeds';

// A switch that makes the next file sync fail, to prove a failed sync stops the state save.
const syncFailure = vi.hoisted(() => ({ remaining: 0 }));
vi.mock('node:fs', async (importOriginal) => {
  const actual = await importOriginal<typeof import('node:fs')>();
  return {
    ...actual,
    fsyncSync: (fd: number) => {
      if (syncFailure.remaining > 0) {
        syncFailure.remaining--;
        throw Object.assign(new Error('sync failed'), { code: 'EIO' });
      }
      actual.fsyncSync(fd);
    },
  };
});

import {
  MAX_BODY_BYTES,
  MAX_ITEMS_PER_POLL,
  MAX_RUN_MS,
  SEEN_TTL_MS,
  SOURCES,
  USER_AGENT,
  apiProblem,
  appendRun,
  applyPoll,
  clean,
  dayFilePath,
  decodeUtf8,
  emptyState,
  exitCodeFor,
  fetchSource,
  itemKey,
  loadState,
  main,
  parseArgs,
  parseBinance,
  parseBybit,
  parseOkx,
  parseRss,
  parseUpbit,
  pruneSeen,
  readBodyCapped,
  repairTornTail,
  runOnce,
  saveState,
  tailIsTorn,
  titleHash,
  toRawItem,
  xmlIsWellFormed,
  type NewsManifest,
  type NewsSource,
  type RawItem,
  type RecorderDeps,
  type RecorderState,
} from './news-recorder';

const rssItem = (title: string, link: string) => `<item><title>${title}</title><link>${link}</link></item>`;
const rssDoc = (items: string) => `<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>${items}</channel></rss>`;
const rssXml = rssDoc(`
<item><title><![CDATA[Bitcoin falls below 59,000]]></title><link>https://example.com/a</link><guid>https://example.com/?p=77</guid><pubDate>Sun, 29 Nov 2026 09:00:00 GMT</pubDate><category>Markets</category><category>Bitcoin</category><description><![CDATA[<p>Price <b>fell</b>.</p>]]></description></item>
<item><title>No date item</title><link>https://example.com/b</link></item>
`);
const bybitJson = { retCode: 0, result: { total: 9210, list: [{ title: 'WSOT 2026 Update', description: 'Squad Showdown', type: { key: 'latest_activities', title: 'Latest Campaigns' }, tags: ['Latest Updates'], url: 'https://announcements.bybit.com/en-US/article/wsot/', dateTimestamp: 1795132800000, startDateTimestamp: 1795132800000, endDateTimestamp: 1798675200000, publishTime: 1795176884000 }] } };
const okxJson = { code: '0', msg: '', data: [{ totalPage: '166', details: [{ annType: 'announcements-p2p-trading', title: 'OKX Africa P2P Social Sharing Campaign', url: 'https://www.okx.com/help/okx-africa-p2p-social-sharing-campaign', pTime: '1795762877341', businessPTime: '1795708800000' }] }] };
const binanceJson = { code: '000000', success: true, data: { catalogs: [{ catalogId: 161, catalogName: 'Delisting', total: 447, articles: [{ id: 290397, code: '1c44ea17a57943aa95752f7b7360bd69', title: 'Notice of Removal of Spot Trading Pairs - 2026-11-20', type: 1, releaseDate: 1794978000000 }] }] } };
const upbitNotice = { listed_at: '2026-11-29T14:00:00+09:00', first_listed_at: '2026-11-27T13:55:30+09:00', id: 6835, uuid: 'x', title: 'HAEDAL KRW market event', category: 'event', need_new_badge: false, need_update_badge: true };
const upbitJson = { success: true, data: { total_pages: 3, total_count: 50, fixed_notices: [], notices: [upbitNotice] } };

const A: NewsSource = { source: 'A', kind: 'rss', url: 'https://a.test/rss' };
const B: NewsSource = { source: 'B', kind: 'okx', url: 'https://b.test/okx' };
const DAY = Date.UTC(2026, 10, 29, 9, 53, 20);

interface RecordedCall {
  url: string;
  init?: RequestInit;
}

function fakeFetch(answers: Record<string, () => Response | Promise<Response>>): { fetchFn: typeof fetch; calls: RecordedCall[] } {
  const calls: RecordedCall[] = [];
  const fetchFn = (async (input: string | URL | Request, init?: RequestInit): Promise<Response> => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
    calls.push({ url, init });
    const answer = answers[url];
    if (!answer) throw new Error(`Unexpected URL: ${url}`);
    return answer();
  }) as typeof fetch;
  return { fetchFn, calls };
}

const ok = (body: string) => () => new Response(body, { status: 200 });
const okJson = (value: unknown) => ok(JSON.stringify(value));

/** A clock that returns `start`, then adds `step` on every later call. */
function steppingClock(start: number, step: number): () => number {
  let clock = start;
  return () => {
    const current = clock;
    clock += step;
    return current;
  };
}

function raw(id: string, title = `title ${id}`): RawItem {
  return { id, titleHash: titleHash(title), title, url: id, publishedAt: null, categories: [], summary: '' };
}

const tempDirs: string[] = [];
function makeTempDir(): string {
  const dir = mkdtempSync(join(tmpdir(), 'news-rec-'));
  tempDirs.push(dir);
  return dir;
}

function readLines(path: string): string[] {
  const text = readFileSync(path, 'utf8');
  expect(text.endsWith('\n')).toBe(true);
  return text.slice(0, -1).split('\n');
}

function readJsonLines(path: string): Array<Record<string, unknown>> {
  return readLines(path).map((line) => JSON.parse(line) as Record<string, unknown>);
}

const HEX64 = 'a'.repeat(64);
const HEX16 = 'b'.repeat(16);

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop();
    if (dir) rmSync(dir, { recursive: true, force: true });
  }
  syncFailure.remaining = 0;
  vi.restoreAllMocks();
});

describe('news-recorder: normalisers', () => {
  it('clean strips control characters, collapses whitespace, trims and caps', () => {
    expect(clean('  a\u0000b\n\n c  ', 10)).toBe('a b c');
    expect(clean('a\u001fb\u007fc', 10)).toBe('a b c');
    expect(clean('abcdef', 3)).toBe('abc');
    expect(clean(5, 10)).toBe('');
    expect(clean(null, 10)).toBe('');
  });

  it('itemKey and titleHash are sha256 based', () => {
    expect(itemKey('S', 'u')).toBe(createHash('sha256').update('S\nu').digest('hex'));
    expect(itemKey('S', 'u')).not.toBe(itemKey('T', 'u'));
    expect(titleHash('abc')).toBe(createHash('sha256').update('abc').digest('hex').slice(0, 16));
    expect(titleHash('abc')).toHaveLength(16);
    expect(titleHash('abc')).not.toBe(titleHash('abd'));
  });

  it('toRawItem caps what is stored', () => {
    const item = toRawItem({
      id: 'x',
      title: 'a'.repeat(400),
      url: 'u'.repeat(600),
      publishedAt: 5,
      categories: [...Array.from({ length: 12 }, (_, i) => `c${i}`), 'z'.repeat(80)],
      summary: 's'.repeat(1500),
    });
    expect(item!.title).toHaveLength(300);
    expect(item!.url).toHaveLength(500);
    expect(item!.summary).toHaveLength(1000);
    expect(item!.categories).toEqual(Array.from({ length: 10 }, (_, i) => `c${i}`));
    expect(toRawItem({ id: 'x', title: 't', url: '', publishedAt: null, categories: ['', 'y'.repeat(80)], summary: '' })!.categories).toEqual(['y'.repeat(60)]);
    for (const bad of [0, -1, NaN, '5', null, Infinity]) {
      expect(toRawItem({ id: 'x', title: 't', url: '', publishedAt: bad, categories: [], summary: '' })!.publishedAt).toBeNull();
    }
    expect(toRawItem({ id: 'x', title: 't', url: '', publishedAt: 7, categories: [], summary: '' })!.publishedAt).toBe(7);
  });

  it('toRawItem takes the identifier from the id, then the whole url, then the whole title', () => {
    const base = { title: 'T', publishedAt: null, categories: [], summary: '' };
    expect(toRawItem({ ...base, id: ' abc ', url: 'u' })!.id).toBe('abc');
    expect(toRawItem({ ...base, id: 42, url: 'u' })!.id).toBe('42');
    expect(toRawItem({ ...base, id: '', url: ' u ' })!.id).toBe('u');
    expect(toRawItem({ ...base, id: NaN, url: '' })!.id).toBe('T');
    expect(toRawItem({ ...base, id: undefined, url: 5 })!.id).toBe('T');

    // Values that differ only after the stored cap still get different identifiers.
    const long = 'https://example.com/' + 'p'.repeat(600);
    const one = toRawItem({ ...base, id: undefined, url: long + '1' })!;
    const two = toRawItem({ ...base, id: undefined, url: long + '2' })!;
    expect(one.url).toBe(two.url);
    expect(one.id).toBe(long + '1');
    expect(two.id).toBe(long + '2');
    expect(toRawItem({ ...base, id: long + '1', url: '' })!.id).toBe(long + '1');

    const longTitle = 'x'.repeat(400);
    const first = toRawItem({ ...base, title: longTitle + ' one', id: undefined, url: '' })!;
    const second = toRawItem({ ...base, title: longTitle + ' two', id: undefined, url: '' })!;
    expect(first.title).toBe(second.title);
    expect(first.id).toBe(longTitle + ' one');
    expect(second.id).toBe(longTitle + ' two');
  });

  it('toRawItem hashes the whole title and keeps an entry that has an identifier but no title', () => {
    const base = { url: '', publishedAt: null, categories: [], summary: '' };
    const longTitle = 'x'.repeat(400);
    const before = toRawItem({ ...base, id: 'n1', title: longTitle })!;
    const after = toRawItem({ ...base, id: 'n1', title: longTitle + ' (Postponed)' })!;
    expect(before.title).toBe(after.title);
    expect(before.titleHash).toBe(titleHash(longTitle));
    expect(after.titleHash).toBe(titleHash(longTitle + ' (Postponed)'));
    expect(toRawItem({ ...base, id: 'n1', title: ' a\n b ' })!.titleHash).toBe(titleHash('a b'));

    expect(toRawItem({ ...base, id: 7, title: '' })).toMatchObject({ id: '7', title: '', titleHash: titleHash('') });
    expect(toRawItem({ ...base, id: undefined, title: null, url: 'https://x.test/1' })).toMatchObject({ id: 'https://x.test/1', title: '' });
    expect(toRawItem({ ...base, id: '', title: '  ' })).toBeNull();
    expect(toRawItem({ ...base, id: null, title: undefined, url: '   ' })).toBeNull();
  });
});

describe('news-recorder: parsers', () => {
  it('xmlIsWellFormed refuses a cut body and a body with a missing closing tag', () => {
    expect(xmlIsWellFormed(rssXml)).toBe(true);
    expect(xmlIsWellFormed(rssXml + '\n<!-- cached page -->\n')).toBe(true);
    expect(xmlIsWellFormed(rssDoc('<item><title><![CDATA[a <!-- b]]></title></item>') + '<!-- c -->')).toBe(true);
    expect(xmlIsWellFormed(rssXml.slice(0, rssXml.length - 20))).toBe(false);
    expect(xmlIsWellFormed('')).toBe(false);
    expect(xmlIsWellFormed('<rss><channel><item><title>a</title></item><!-- </rss> -->')).toBe(false);
    expect(xmlIsWellFormed(rssXml.replace('</rss>', '</RSS>'))).toBe(false);
    // A missing closing tag between two items would nest the second one inside the first.
    expect(xmlIsWellFormed(rssDoc('<item><title>a</title><item><title>b</title></item>'))).toBe(false);
  });

  it('parseRss keys on the guid, then the link, then the title, and keeps every value a string', () => {
    const parsed = parseRss(rssXml);
    expect(parsed!.skipped).toBe(0);
    expect(parsed!.items).toHaveLength(2);
    expect(parsed!.items[0]).toMatchObject({
      id: 'https://example.com/?p=77',
      title: 'Bitcoin falls below 59,000',
      titleHash: titleHash('Bitcoin falls below 59,000'),
      url: 'https://example.com/a',
      publishedAt: Date.UTC(2026, 10, 29, 9, 0, 0),
      categories: ['Markets', 'Bitcoin'],
    });
    expect(parsed!.items[0].summary).toContain('Price');
    expect(parsed!.items[0].summary).toContain('fell');
    expect(parsed!.items[0].summary).not.toContain('<');
    expect(parsed!.items[1]).toEqual({ id: 'https://example.com/b', titleHash: titleHash('No date item'), title: 'No date item', url: 'https://example.com/b', publishedAt: null, categories: [], summary: '' });

    // Numeric guids keep their leading zeros, and a numeric title stays text.
    const numeric = parseRss(rssDoc('<item><title>007</title><guid>0012</guid></item><item><title>2026</title><guid>12</guid></item>'));
    expect(numeric!.items.map((i) => [i.id, i.title, i.url])).toEqual([
      ['0012', '007', ''],
      ['12', '2026', ''],
    ]);
    // A guid that is a web address is used as the link when there is none.
    expect(parseRss(rssDoc('<item><title>t</title><guid>https://example.com/g</guid></item>'))!.items[0]).toMatchObject({ id: 'https://example.com/g', url: 'https://example.com/g' });
    // Linkless items are told apart by their whole title, and an empty entry is counted.
    const long = 'y'.repeat(400);
    const linkless = parseRss(rssDoc(`<item><title>${long} one</title></item><item><title>${long} two</title></item><item><description>d</description></item>`));
    expect(linkless!.items.map((i) => i.id)).toEqual([`${long} one`, `${long} two`]);
    expect(linkless!.skipped).toBe(1);
    // One item is not an array in the parser's output.
    expect(parseRss(rssDoc(rssItem('Solo', 'https://example.com/s')))!.items).toHaveLength(1);
    expect(parseRss(rssDoc(''))).toEqual({ items: [], skipped: 0 });

    // An identifier is the same whether it is escaped or wrapped in CDATA.
    const escaped = parseRss(rssDoc('<item><title>It&#8217;s &quot;up&quot; &amp; away</title><guid>a&amp;b</guid></item><item><title>x</title><guid><![CDATA[a&b]]></guid></item>'));
    expect(escaped!.items.map((i) => i.id)).toEqual(['a&b', 'a&b']);
    expect(escaped!.items[0].title).toBe('It\u2019s "up" & away');
  });

  it('parseRss refuses what is not a well-formed RSS document', () => {
    expect(parseRss('not xml')).toBeNull();
    expect(parseRss(rssXml.slice(0, rssXml.length - 20))).toBeNull();
    expect(parseRss('<feed><entry><title>atom</title></entry></feed>')).toBeNull();
    expect(parseRss('<rss>text</rss>')).toBeNull();
    // The lenient parser alone would return one item here and lose the second.
    expect(parseRss(rssDoc('<item><title>a</title><item><title>b</title></item>'))).toBeNull();
    expect(parseRss('<rss><channel><item><title>a</title><link>https://example.com/a</link></item><!-- </rss> -->')).toBeNull();
  });

  it('parseBybit keys on the url and uses the exact publish time', () => {
    expect(parseBybit(bybitJson)).toEqual({
      skipped: 0,
      items: [
        {
          id: 'https://announcements.bybit.com/en-US/article/wsot/',
          titleHash: titleHash('WSOT 2026 Update'),
          title: 'WSOT 2026 Update',
          url: 'https://announcements.bybit.com/en-US/article/wsot/',
          publishedAt: 1795176884000,
          categories: ['Latest Campaigns', 'Latest Updates'],
          summary: 'Squad Showdown',
        },
      ],
    });
    for (const bad of [null, {}, { result: {} }, { result: { list: 'x' } }]) expect(parseBybit(bad)).toBeNull();
    const mixed = parseBybit({ result: { list: [null, { title: '' }, { title: 'ok' }, { url: 'https://b.test/1' }] } });
    expect(mixed!.skipped).toBe(2);
    expect(mixed!.items.map((i) => [i.id, i.title, i.url, i.publishedAt, i.categories])).toEqual([
      ['ok', 'ok', '', null, []],
      ['https://b.test/1', '', 'https://b.test/1', null, []],
    ]);
  });

  it('parseOkx keys on the url and reads pTime', () => {
    expect(parseOkx(okxJson)!.items).toEqual([
      {
        id: 'https://www.okx.com/help/okx-africa-p2p-social-sharing-campaign',
        titleHash: titleHash('OKX Africa P2P Social Sharing Campaign'),
        title: 'OKX Africa P2P Social Sharing Campaign',
        url: 'https://www.okx.com/help/okx-africa-p2p-social-sharing-campaign',
        publishedAt: 1795762877341,
        categories: ['announcements-p2p-trading'],
        summary: '',
      },
    ]);
    for (const bad of [{}, { data: [] }, { data: [{}] }]) expect(parseOkx(bad)).toBeNull();
    expect(parseOkx({ data: [{ details: [] }] })).toEqual({ items: [], skipped: 0 });
    const second = { ...okxJson.data[0].details[0], url: 'https://www.okx.com/help/second', title: 'Second' };
    expect(parseOkx({ data: [okxJson.data[0], { details: [second] }] })!.items.map((i) => i.title)).toEqual(['OKX Africa P2P Social Sharing Campaign', 'Second']);
    expect(parseOkx({ data: [okxJson.data[0], {}] })).toBeNull();
    expect(parseOkx({ data: [okxJson.data[0], 'x'] })).toBeNull();
  });

  it('parseBinance keys on the numeric id and builds the url from the code', () => {
    expect(parseBinance(binanceJson, 161)!.items).toEqual([
      {
        id: '290397',
        titleHash: titleHash('Notice of Removal of Spot Trading Pairs - 2026-11-20'),
        title: 'Notice of Removal of Spot Trading Pairs - 2026-11-20',
        url: 'https://www.binance.com/en/support/announcement/1c44ea17a57943aa95752f7b7360bd69',
        publishedAt: 1794978000000,
        categories: ['Delisting'],
        summary: '',
      },
    ]);
    for (const bad of [{}, { data: {} }, { data: { catalogs: [] } }, { data: { catalogs: [{}] } }, { data: { catalogs: [{ catalogId: 161 }] } }]) {
      expect(parseBinance(bad, 161)).toBeNull();
    }
    const listings = { catalogId: 48, catalogName: 'New Cryptocurrency Listing', articles: [{ id: 7, code: 'n', title: 'Listing' }] };
    expect(parseBinance({ data: { catalogs: [binanceJson.data.catalogs[0], listings] } }, 48)!.items.map((i) => [i.title, i.categories])).toEqual([
      ['Listing', ['New Cryptocurrency Listing']],
    ]);
    expect(parseBinance(binanceJson, 48)).toBeNull();
    const noId = parseBinance({ data: { catalogs: [{ catalogId: 161, catalogName: 'C', articles: [{ code: 'abc', title: 'T' }, { title: 'U' }, { id: 9 }] }] } }, 161);
    expect(noId!.items.map((i) => [i.id, i.title, i.url])).toEqual([
      ['abc', 'T', 'https://www.binance.com/en/support/announcement/abc'],
      ['U', 'U', ''],
      ['9', '', ''],
    ]);
  });

  it('parseUpbit keys on the id, prefers the first listing time and includes pinned notices', () => {
    expect(parseUpbit(upbitJson)!.items).toEqual([
      { id: '6835', titleHash: titleHash('HAEDAL KRW market event'), title: 'HAEDAL KRW market event', url: 'https://upbit.com/service_center/notice?id=6835', publishedAt: Date.UTC(2026, 10, 27, 4, 55, 30), categories: ['event'], summary: '' },
    ]);
    const noFirst = { ...upbitNotice, first_listed_at: undefined };
    expect(parseUpbit({ data: { notices: [noFirst] } })!.items[0].publishedAt).toBe(Date.UTC(2026, 10, 29, 5, 0, 0));
    const noDates = { ...noFirst, listed_at: undefined };
    expect(parseUpbit({ data: { notices: [noDates] } })!.items[0].publishedAt).toBeNull();
    for (const bad of [{}, { data: {} }]) expect(parseUpbit(bad)).toBeNull();

    const pinned = parseUpbit({ data: { fixed_notices: [{ id: 1, title: 'Pinned' }], notices: [{ id: 2, title: 'Plain' }] } });
    expect(pinned!.items.map((i) => i.id)).toEqual(['1', '2']);
    expect(parseUpbit({ data: { fixed_notices: null, notices: [{ id: 2, title: 'Plain' }] } })!.items.map((i) => i.id)).toEqual(['2']);
    for (const fixed of ['x', {}, 3]) expect(parseUpbit({ data: { fixed_notices: fixed, notices: [{ id: 2, title: 'Plain' }] } })).toBeNull();
  });

  it('apiProblem reads each exchange error envelope', () => {
    expect(apiProblem('bybit', bybitJson)).toBeNull();
    expect(apiProblem('bybit', { retCode: 10001, result: { list: [] } })).toBe('api_error:10001');
    expect(apiProblem('okx', okxJson)).toBeNull();
    expect(apiProblem('okx', { code: '50011', data: [] })).toBe('api_error:50011');
    expect(apiProblem('binance', binanceJson)).toBeNull();
    expect(apiProblem('binance', { code: '000002', success: false })).toBe('api_error:000002');
    expect(apiProblem('upbit', upbitJson)).toBeNull();
    expect(apiProblem('upbit', { success: false })).toBe('api_error:unknown');
    expect(apiProblem('okx', [])).toBe('invalid_shape');
  });

  it('SOURCES lists the four app feeds first, then the new feeds and exchange lists', () => {
    expect(SOURCES).toHaveLength(25);
    expect(SOURCES.slice(0, 4)).toEqual(NEWS_FEEDS.map((f) => ({ source: f.source, kind: 'rss', url: f.url })));
    expect(SOURCES.filter((s) => s.kind === 'rss')).toHaveLength(19);
    expect(new Set(SOURCES.map((s) => s.source)).size).toBe(25);
    expect(new Set(SOURCES.map((s) => s.url)).size).toBe(25);
    expect(SOURCES.every((s) => s.url.startsWith('https://'))).toBe(true);
    expect(SOURCES.filter((s) => s.kind === 'binance').map((s) => s.url.split('catalogId=')[1])).toEqual(['48', '49', '161']);
  });
});

describe('news-recorder: state', () => {
  it('applyPoll marks the first poll of a source as backlog', () => {
    const state = emptyState();
    const { fresh, edits, overflow } = applyPoll(state, A, [raw('u1'), raw('u2')], 1000);
    expect(fresh).toEqual([
      { key: itemKey('A', 'u1'), source: 'A', kind: 'rss', title: 'title u1', url: 'u1', publishedAt: null, categories: [], summary: '', firstSeenAt: 1000, prevPollAt: null, backlog: true, edit: false },
      { key: itemKey('A', 'u2'), source: 'A', kind: 'rss', title: 'title u2', url: 'u2', publishedAt: null, categories: [], summary: '', firstSeenAt: 1000, prevPollAt: null, backlog: true, edit: false },
    ]);
    expect(edits).toBe(0);
    expect(overflow).toBe(false);
    expect(state.sources).toEqual({ A: { lastOkPollAt: 1000 } });
    expect(state.seen).toEqual({
      [itemKey('A', 'u1')]: [1000, titleHash('title u1')],
      [itemKey('A', 'u2')]: [1000, titleHash('title u2')],
    });
  });

  it('applyPoll returns only unseen items on a later poll and refreshes what is still listed', () => {
    const state = emptyState();
    applyPoll(state, A, [raw('u1'), raw('u2')], 1000);
    const { fresh, edits, overflow } = applyPoll(state, A, [raw('u2'), raw('u3'), raw('u3', 'another title')], 2000);

    expect(fresh).toHaveLength(1);
    expect(fresh[0]).toMatchObject({ key: itemKey('A', 'u3'), title: 'title u3', firstSeenAt: 2000, prevPollAt: 1000, backlog: false, edit: false });
    expect(edits).toBe(0);
    expect(overflow).toBe(false);
    expect(state.seen[itemKey('A', 'u1')]).toEqual([1000, titleHash('title u1')]);
    expect(state.seen[itemKey('A', 'u2')]).toEqual([2000, titleHash('title u2')]);
    expect(state.seen[itemKey('A', 'u3')]).toEqual([2000, titleHash('title u3')]);
    expect(state.sources.A.lastOkPollAt).toBe(2000);
    // The same identifier under another source is a different item.
    expect(applyPoll(state, B, [raw('u1')], 2500).fresh).toHaveLength(1);
  });

  it('applyPoll records an edited title as a new observation of the same key', () => {
    const state = emptyState();
    applyPoll(state, A, [raw('u1', 'Listing on 1 December')], 1000);
    const { fresh, edits } = applyPoll(state, A, [raw('u1', 'Listing on 1 December (Postponed)')], 2000);
    expect(edits).toBe(1);
    expect(fresh).toHaveLength(1);
    expect(fresh[0]).toMatchObject({ key: itemKey('A', 'u1'), title: 'Listing on 1 December (Postponed)', edit: true, backlog: false, prevPollAt: 1000, firstSeenAt: 2000 });
    // The same title again is not recorded a third time.
    expect(applyPoll(state, A, [raw('u1', 'Listing on 1 December (Postponed)')], 3000).fresh).toEqual([]);

    // A notice first listed with no title: its title arriving later is an edit, not a new item.
    const untitled = toRawItem({ id: 5, title: '', url: '', publishedAt: null, categories: [], summary: '' })!;
    const titled = toRawItem({ id: 5, title: 'New pair', url: '', publishedAt: null, categories: [], summary: '' })!;
    expect(applyPoll(state, A, [untitled], 4000).fresh).toMatchObject([{ title: '', edit: false }]);
    expect(applyPoll(state, A, [titled], 5000).fresh).toMatchObject([{ title: 'New pair', edit: true, prevPollAt: 4000 }]);

    // An edit beyond the stored 300 characters is still seen.
    const long = 'z'.repeat(400);
    const item = (title: string) => toRawItem({ id: 'L', title, url: '', publishedAt: null, categories: [], summary: '' })!;
    applyPoll(state, A, [item(long)], 6000);
    expect(applyPoll(state, A, [item(long + ' (Updated)')], 7000).fresh).toMatchObject([{ edit: true, title: long.slice(0, 300) }]);
  });

  it('applyPoll keeps the titled copy of a key listed twice, and prevPollAt is only the last source poll', () => {
    const entry = (id: number, title: string) => toRawItem({ id, title, url: '', publishedAt: null, categories: [], summary: '' })!;
    // A pinned copy without a title and a plain copy with one, in both orders.
    const state = emptyState();
    expect(applyPoll(state, A, [entry(7, ''), entry(7, 'Trading suspended')], 1000).fresh).toMatchObject([{ title: 'Trading suspended' }]);
    expect(applyPoll(state, A, [entry(7, 'Trading suspended')], 2000).fresh).toEqual([]);
    const other = emptyState();
    expect(applyPoll(other, A, [entry(8, 'Trading resumed'), entry(8, '')], 1000).fresh).toMatchObject([{ title: 'Trading resumed' }]);
    // Two titled copies: the first one listed is kept.
    expect(applyPoll(emptyState(), A, [entry(9, 'first'), entry(9, 'second')], 1000).fresh).toMatchObject([{ title: 'first' }]);

    // prevPollAt is the previous successful poll of the source, also when that poll did not list
    // the key: the old title was last seen at 10, the poll at 20 listed something else.
    const gap = emptyState();
    applyPoll(gap, A, [entry(1, 'old')], 10);
    applyPoll(gap, A, [entry(2, 'unrelated')], 20);
    expect(applyPoll(gap, A, [entry(1, 'new')], 30).fresh).toMatchObject([{ title: 'new', edit: true, prevPollAt: 20 }]);
  });

  it('applyPoll flags an overflow when nothing listed was known, and never cuts a list', () => {
    const state = emptyState();
    expect(applyPoll(state, A, [raw('u1')], 1000).overflow).toBe(false);
    expect(applyPoll(state, A, [raw('u2'), raw('u3')], 2000).overflow).toBe(true);
    expect(applyPoll(state, A, [raw('u3'), raw('u4')], 3000).overflow).toBe(false);
    expect(applyPoll(state, A, [], 4000)).toEqual({ fresh: [], edits: 0, overflow: false });

    const many = Array.from({ length: MAX_ITEMS_PER_POLL + 5 }, (_, i) => raw(`m${i}`));
    const big = emptyState();
    expect(applyPoll(big, A, many, 1000).fresh).toHaveLength(MAX_ITEMS_PER_POLL + 5);
    expect(Object.keys(big.seen)).toHaveLength(MAX_ITEMS_PER_POLL + 5);
  });

  it('pruneSeen forgets old keys, keeps the boundary, and enforces the size cap oldest first', () => {
    const now = SEEN_TTL_MS + 100;
    const state: RecorderState = { schema: 1, sources: {}, seen: { a: [99, 'h'], b: [100, 'h'], c: [101, 'h'] } };
    expect(pruneSeen(state, now)).toBe(1);
    expect(state.seen).toEqual({ b: [100, 'h'], c: [101, 'h'] });

    const big: RecorderState = { schema: 1, sources: {}, seen: { a: [300, 'h'], b: [100, 'h'], c: [200, 'h'], d: [400, 'h'] } };
    expect(pruneSeen(big, 500, 2)).toBe(2);
    expect(Object.keys(big.seen).sort()).toEqual(['a', 'd']);
    expect(pruneSeen(big, 500, 2)).toBe(0);
    expect(SEEN_TTL_MS).toBe(3_888_000_000);
  });

  it('loadState and saveState round trip, and invalid content is copied aside', () => {
    const dir = makeTempDir();
    const path = join(dir, 'sub', 'state.json');
    expect(loadState(path, 5)).toEqual({ state: emptyState(), corrupt: false });

    const now = 1_000_000;
    const state: RecorderState = { schema: 1, sources: { A: { lastOkPollAt: now } }, seen: { [HEX64]: [now, HEX16] } };
    saveState(path, state);
    expect(loadState(path, now)).toEqual({ state, corrupt: false });
    expect(statSync(path).mode & 0o777).toBe(0o600);
    expect(statSync(join(dir, 'sub')).mode & 0o777).toBe(0o700);
    expect(readdirSync(join(dir, 'sub'))).toEqual(['state.json']);

    const seen = (key: string, entry: unknown) => JSON.stringify({ schema: 1, sources: {}, seen: { [key]: entry } });
    const invalid = [
      '{oops',
      '[]',
      '{"schema":1,"sources":[],"seen":{}}',
      '{"schema":2,"sources":{},"seen":{}}',
      '{"schema":1,"sources":{"A":{"lastOkPollAt":"9"}},"seen":{}}',
      // A baseline in the future would make every gap negative.
      JSON.stringify({ schema: 1, sources: { A: { lastOkPollAt: now + 1 } }, seen: {} }),
      seen(HEX64, 9),
      seen(HEX64, ['9', HEX16]),
      seen(HEX64, [9, 1]),
      seen(HEX64, [9, 'b']),
      seen(HEX64, [9, HEX16, 0]),
      seen(HEX64, [now + 1, HEX16]),
      seen('not-a-key', [9, HEX16]),
    ];
    for (const content of invalid) {
      writeFileSync(path, content);
      expect(loadState(path, now), content).toEqual({ state: emptyState(), corrupt: true });
      expect(readFileSync(`${path}.corrupt-${now}`, 'utf8')).toBe(content);
      // A run that stops before it appends must find the same corruption again.
      expect(readFileSync(path, 'utf8'), content).toBe(content);
      expect(loadState(path, now), content).toEqual({ state: emptyState(), corrupt: true });
    }
  });

  it.skipIf(process.getuid?.() === 0)('loadState throws on an unreadable file and leaves it in place', () => {
    const dir = makeTempDir();
    const path = join(dir, 'state.json');
    saveState(path, emptyState());
    chmodSync(path, 0o000);
    try {
      expect(() => loadState(path, 5)).toThrow();
      expect(readdirSync(dir)).toEqual(['state.json']);
    } finally {
      chmodSync(path, 0o600);
    }
  });

});

describe('news-recorder: fetchSource', () => {
  const bytesOf = (text: string) => new TextEncoder().encode(text);
  const text = (bytes: Uint8Array | null) => (bytes === null ? null : Buffer.from(bytes).toString('utf8'));

  it('stamps polledAt after the whole body was read and sends the timeout signal and headers', async () => {
    let clock = 500;
    // The second part of the body is produced only when the reader asks for it, which happens
    // after fetch has returned. A stamp taken before the body read would read 700, not 900.
    const slowBody = () => {
      const bytes = bytesOf(rssXml);
      let pulls = 0;
      clock = 700;
      return new Response(
        new ReadableStream<Uint8Array>(
          {
            pull(controller) {
              pulls++;
              if (pulls === 1) {
                controller.enqueue(bytes.slice(0, 40));
                return;
              }
              if (pulls === 2) {
                clock = 800;
                controller.enqueue(bytes.slice(40));
                return;
              }
              clock = 900;
              controller.close();
            },
          },
          { highWaterMark: 0 }
        ),
        { status: 200 }
      );
    };
    const { fetchFn, calls } = fakeFetch({ [A.url]: slowBody });
    const result = await fetchSource(A, fetchFn, () => clock);
    expect(result.status).toBe('ok');
    expect(result.raw).toHaveLength(2);
    expect(result.skipped).toBe(0);
    expect(result.polledAt).toBe(900);

    const headers = calls[0].init?.headers as Record<string, string>;
    expect(headers['User-Agent']).toBe(USER_AGENT);
    expect(headers.Accept).toContain('xml');
    expect(calls[0].init?.signal).toBeInstanceOf(AbortSignal);
    expect(calls[0].init?.signal?.aborted).toBe(false);

    const json = fakeFetch({ [B.url]: okJson(okxJson) });
    expect(await fetchSource(B, json.fetchFn, () => 9)).toMatchObject({ status: 'ok', polledAt: 9 });
    expect((json.calls[0].init?.headers as Record<string, string>).Accept).toBe('application/json');
  });

  it('readBodyCapped returns the bytes and stops reading at the cap', async () => {
    expect(text(await readBodyCapped(new Response('abcdef'), 6))).toBe('abcdef');
    expect(await readBodyCapped(new Response('abcdef'), 5)).toBeNull();

    // A character split across two chunks is put back together.
    const euro = bytesOf('a\u20acb');
    const split = new Response(
      new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(euro.slice(0, 2));
          controller.enqueue(euro.slice(2));
          controller.close();
        },
      })
    );
    expect(text(await readBodyCapped(split, 100))).toBe('a\u20acb');

    let pulls = 0;
    let cancelled = false;
    const endless = new Response(
      new ReadableStream<Uint8Array>({
        pull(controller) {
          pulls++;
          controller.enqueue(new Uint8Array(1024));
        },
        cancel() {
          cancelled = true;
        },
      })
    );
    expect(await readBodyCapped(endless, 4096)).toBeNull();
    expect(pulls).toBeLessThan(20);
    expect(cancelled).toBe(true);

    const noStream = new Response(null);
    vi.spyOn(noStream, 'arrayBuffer').mockResolvedValue(bytesOf('abcdef').buffer as ArrayBuffer);
    expect(text(await readBodyCapped(noStream, 6))).toBe('abcdef');
    expect(await readBodyCapped(noStream, 5)).toBeNull();
    expect(MAX_BODY_BYTES).toBe(5_242_880);
  });

  it('decodeUtf8 accepts only UTF-8 and never guesses', () => {
    expect(decodeUtf8(bytesOf('caf\u00e9'), null)).toEqual({ text: 'caf\u00e9' });
    expect(decodeUtf8(bytesOf('x'), 'application/xml; charset=UTF-8')).toEqual({ text: 'x' });
    expect(decodeUtf8(bytesOf('x'), 'text/xml; charset="utf8"')).toEqual({ text: 'x' });
    expect(decodeUtf8(bytesOf('<?xml version="1.0" encoding="utf-8"?><rss/>'), 'text/xml')).toMatchObject({ text: expect.stringContaining('<rss/>') });
    // A byte order mark is accepted and dropped.
    expect(decodeUtf8(new Uint8Array([0xef, 0xbb, 0xbf, ...bytesOf('<?xml version="1.0" encoding="utf-8"?><a/>')]), null)).toEqual({ text: '<?xml version="1.0" encoding="utf-8"?><a/>' });

    expect(decodeUtf8(bytesOf('x'), 'text/xml; charset=ISO-8859-1')).toEqual({ problem: 'unsupported_encoding' });
    expect(decodeUtf8(bytesOf("<?xml version='1.0' encoding='windows-1252'?><rss/>"), 'text/xml')).toEqual({ problem: 'unsupported_encoding' });
    expect(decodeUtf8(new Uint8Array([0xef, 0xbb, 0xbf, ...bytesOf('<?xml version="1.0" encoding="latin1"?><a/>')]), null)).toEqual({ problem: 'unsupported_encoding' });
    const padded = `<?xml version="1.0"${' '.repeat(2000)}encoding="ISO-8859-1"?><a/>`;
    expect(decodeUtf8(bytesOf(padded), null)).toEqual({ problem: 'unsupported_encoding' });
    // Latin-1 bytes without a declaration are refused, not turned into replacement characters.
    expect(decodeUtf8(new Uint8Array([0x63, 0x61, 0x66, 0xe9]), null)).toEqual({ problem: 'invalid_encoding' });
  });

  it('names every failure and never returns items with it', async () => {
    const timeoutError = Object.assign(new Error('t'), { name: 'TimeoutError' });
    const stalledBody = () =>
      new Response(
        new ReadableStream<Uint8Array>({
          pull() {
            throw timeoutError;
          },
        }),
        { status: 200 }
      );
    const many = (n: number) => Array.from({ length: n }, (_, i) => rssItem(`t${i}`, `https://example.com/${i}`)).join('');
    const emptyItem = '<item><description>no title, no link</description></item>';
    const withType = (body: string, contentType: string) => () => new Response(body, { status: 200, headers: { 'content-type': contentType } });
    const cases: Array<[NewsSource, () => Response | Promise<Response>, number | string, number]> = [
      [A, () => new Response('x', { status: 503 }), 503, 0],
      [A, () => Promise.reject(timeoutError), 'timeout', 0],
      [A, () => Promise.reject(new Error('boom')), 'network_error', 0],
      [A, stalledBody, 'timeout', 0],
      [A, ok(rssDoc('')), 'empty', 0],
      [A, ok(rssDoc(emptyItem)), 'empty', 1],
      [A, ok(rssXml.slice(0, rssXml.length - 20)), 'invalid_xml', 0],
      [A, ok('<rss><channel><item><title>a</title><link>https://example.com/a</link></item><!-- </rss> -->'), 'invalid_xml', 0],
      [A, ok(rssDoc('<item><title>a</title><item><title>b</title></item>')), 'invalid_xml', 0],
      [A, ok('<feed><entry><title>atom</title></entry></feed>'), 'invalid_shape', 0],
      [A, ok(rssDoc(many(MAX_ITEMS_PER_POLL + 1))), 'too_many', 0],
      [A, ok(rssDoc(many(MAX_ITEMS_PER_POLL) + emptyItem)), 'too_many', 1],
      [A, ok('x'.repeat(MAX_BODY_BYTES + 1)), 'too_large', 0],
      // An item anywhere but in the channel's own list would be dropped now and look new later.
      [A, ok(rssDoc(`<item><title>a</title><link>https://example.com/a</link>${rssItem('b', 'https://example.com/b')}</item>`)), 'invalid_shape', 0],
      [A, ok(rssDoc(rssItem('a', 'https://example.com/a')).replace('</channel>', `</channel>${rssItem('b', 'https://example.com/b')}`)), 'invalid_shape', 0],
      [A, ok(rssDoc(`${rssItem('a', 'https://example.com/a')}<group>${rssItem('b', 'https://example.com/b')}</group>`)), 'invalid_shape', 0],
      // A part of a body is not the list.
      [A, () => new Response(rssXml, { status: 206 }), 206, 0],
      [A, () => new Response(rssXml, { status: 201 }), 201, 0],
      [A, () => new Response(rssXml, { status: 203 }), 203, 0],
      [A, ok(rssDoc(`${rssItem('a', 'https://example.com/a')}<x><y><z>${rssItem('b', 'https://example.com/b')}</z></y></x>`)), 'invalid_shape', 0],
      [A, ok(rssDoc(emptyItem.repeat(MAX_ITEMS_PER_POLL + 1))), 'too_many', MAX_ITEMS_PER_POLL + 1],
      [{ source: 'Bn', kind: 'binance', url: 'https://d.test/q?catalogId=48' }, okJson(binanceJson), 'invalid_shape', 0],
      [A, withType(rssXml, 'application/rss+xml; charset=ISO-8859-1'), 'unsupported_encoding', 0],
      [A, () => new Response(new Uint8Array([0x3c, 0x72, 0x73, 0x73, 0x3e, 0xe9]), { status: 200 }), 'invalid_encoding', 0],
      [B, ok('<html>'), 'invalid_json', 0],
      [B, ok('{}'), 'api_error:undefined', 0],
      [B, okJson({ code: '0', data: [] }), 'invalid_shape', 0],
      [B, okJson({ code: '50011', msg: 'busy', data: [] }), 'api_error:50011', 0],
      [B, okJson({ code: '0', data: [{ details: [] }] }), 'empty', 0],
      [B, okJson({ code: '0', data: [{ details: [{ annType: 'x' }] }] }), 'empty', 1],
      [{ source: 'By', kind: 'bybit', url: 'https://c.test/x' }, okJson({ retCode: 10001, result: { list: bybitJson.result.list } }), 'api_error:10001', 0],
    ];
    for (const [source, answer, status, skipped] of cases) {
      const { fetchFn } = fakeFetch({ [source.url]: answer });
      expect(await fetchSource(source, fetchFn, () => 500), String(status)).toEqual({ raw: null, skipped, status, polledAt: 500 });
    }
    // A list exactly at the cap is accepted whole.
    const full = await fetchSource(A, fakeFetch({ [A.url]: ok(rssDoc(many(MAX_ITEMS_PER_POLL))) }).fetchFn, () => 1);
    expect(full.status).toBe('ok');
    expect(full.raw).toHaveLength(MAX_ITEMS_PER_POLL);
    expect(MAX_ITEMS_PER_POLL).toBe(300);
    // A listed entry with nothing to identify it is counted, and the rest is accepted.
    const partly = await fetchSource(B, fakeFetch({ [B.url]: okJson({ code: '0', data: [{ details: [{ annType: 'x' }, okxJson.data[0].details[0]] }] }) }).fetchFn, () => 1);
    expect(partly).toMatchObject({ status: 'ok', skipped: 1 });
    expect(partly.raw).toHaveLength(1);
    const asked: NewsSource = { source: 'Bn', kind: 'binance', url: 'https://d.test/q?catalogId=161' };
    expect(await fetchSource(asked, fakeFetch({ [asked.url]: okJson(binanceJson) }).fetchFn, () => 1)).toMatchObject({ status: 'ok', skipped: 0 });
    // A declared UTF-8 body is read.
    expect((await fetchSource(A, fakeFetch({ [A.url]: withType(rssXml, 'application/rss+xml; charset=UTF-8') }).fetchFn, () => 1)).status).toBe('ok');
  });
});

describe('news-recorder: runOnce', () => {
  const twoItems = rssDoc(rssItem('One', 'https://example.com/1') + rssItem('Two', 'https://example.com/2'));
  const threeItems = rssDoc(rssItem('One', 'https://example.com/1') + rssItem('Two', 'https://example.com/2') + rssItem('Third', 'https://example.com/3'));

  it('records each item with the clock of its own source and keeps a failed source at its baseline', async () => {
    const dir = makeTempDir();
    const file = join(dir, 'news-items', '2026-11-29.jsonl');
    const statePath = join(dir, 'news-items', 'state.json');

    // Run 1. Clock calls: start, A check, A read, B check, B read, end.
    const run1 = await runOnce(dir, { ...fakeFetch({ [A.url]: ok(twoItems), [B.url]: okJson(okxJson) }), now: steppingClock(DAY, 1000), sources: [A, B] });
    expect(run1.manifest).toEqual({
      manifest: true,
      schema: 1,
      ts: DAY,
      sources: [
        { source: 'A', status: 'ok', items: 2, skipped: 0, fresh: 2, edits: 0, overflow: false },
        { source: 'B', status: 'ok', items: 1, skipped: 0, fresh: 1, edits: 0, overflow: false },
      ],
      freshTotal: 3,
      stateCorrupt: false,
      tornTail: false,
      rev: null,
      durationMs: 5000,
    });
    const lines1 = readJsonLines(file);
    expect(lines1).toHaveLength(4);
    expect(lines1[0]).toEqual(run1.manifest);
    expect(lines1.slice(1).map((l) => [l.source, l.title, l.firstSeenAt, l.prevPollAt, l.backlog, l.edit])).toEqual([
      ['A', 'One', DAY + 2000, null, true, false],
      ['A', 'Two', DAY + 2000, null, true, false],
      ['B', 'OKX Africa P2P Social Sharing Campaign', DAY + 4000, null, true, false],
    ]);
    expect(lines1.slice(1)).toEqual(run1.items);
    expect(Object.keys(lines1[1]).sort()).toEqual(['backlog', 'categories', 'edit', 'firstSeenAt', 'key', 'kind', 'prevPollAt', 'publishedAt', 'source', 'summary', 'title', 'url']);
    const state1 = JSON.parse(readFileSync(statePath, 'utf8')) as RecorderState;
    expect(state1.sources).toEqual({ A: { lastOkPollAt: DAY + 2000 }, B: { lastOkPollAt: DAY + 4000 } });
    expect(Object.keys(state1.seen)).toHaveLength(3);
    expect(statSync(file).mode & 0o777).toBe(0o600);
    expect(statSync(join(dir, 'news-items')).mode & 0o777).toBe(0o700);
    // Nothing else is left in the folder.
    expect(readdirSync(join(dir, 'news-items')).sort()).toEqual(['2026-11-29.jsonl', 'state.json']);

    // Run 2, five minutes later: A lists one more item, B answers 500.
    const later = DAY + 300_000;
    const run2 = await runOnce(dir, {
      ...fakeFetch({ [A.url]: ok(threeItems), [B.url]: () => new Response('x', { status: 500 }) }),
      now: steppingClock(later, 1000),
      sources: [A, B],
    });
    expect(run2.manifest.sources).toEqual([
      { source: 'A', status: 'ok', items: 3, skipped: 0, fresh: 1, edits: 0, overflow: false },
      { source: 'B', status: 500, items: 0, skipped: 0, fresh: 0, edits: 0, overflow: false },
    ]);
    const lines2 = readJsonLines(file);
    expect(lines2).toHaveLength(6);
    expect(lines2[4]).toEqual(run2.manifest);
    expect(lines2[5]).toMatchObject({ source: 'A', title: 'Third', firstSeenAt: later + 2000, prevPollAt: DAY + 2000, backlog: false, edit: false });
    const state2 = JSON.parse(readFileSync(statePath, 'utf8')) as RecorderState;
    expect(state2.sources).toEqual({ A: { lastOkPollAt: later + 2000 }, B: { lastOkPollAt: DAY + 4000 } });
  });

  it('appends the batch before it saves the state', async () => {
    const dir = makeTempDir();
    // A directory in the place of the state temp file makes the save fail after the append.
    mkdirSync(join(dir, 'news-items', 'state.json.tmp'), { recursive: true });
    const deps: RecorderDeps = { ...fakeFetch({ [A.url]: ok(twoItems) }), now: steppingClock(DAY, 1000), sources: [A] };
    await expect(runOnce(dir, deps)).rejects.toThrow();
    expect(readJsonLines(join(dir, 'news-items', '2026-11-29.jsonl'))).toHaveLength(3);
    expect(existsSync(join(dir, 'news-items', 'state.json'))).toBe(false);
  });

  it('does not save the state when the batch could not be synced to disk', async () => {
    const dir = makeTempDir();
    const statePath = join(dir, 'news-items', 'state.json');
    await runOnce(dir, { ...fakeFetch({ [A.url]: ok(twoItems) }), now: steppingClock(DAY, 1000), sources: [A] });
    const before = readFileSync(statePath, 'utf8');

    // The next sync is the one of the appended batch.
    syncFailure.remaining = 1;
    const deps: RecorderDeps = { ...fakeFetch({ [A.url]: ok(threeItems) }), now: steppingClock(DAY + 300_000, 1000), sources: [A] };
    await expect(runOnce(dir, deps)).rejects.toThrow('sync failed');
    expect(readFileSync(statePath, 'utf8')).toBe(before);

    // The item is still unseen, so the next run records it (a second time in the file, later stamp).
    const retry = await runOnce(dir, { ...fakeFetch({ [A.url]: ok(threeItems) }), now: steppingClock(DAY + 600_000, 1000), sources: [A] });
    expect(retry.items.map((i) => [i.title, i.prevPollAt])).toEqual([['Third', DAY + 2000]]);
  });

  it('ends a torn last line, also in an earlier day file, and says so', async () => {
    const dir = makeTempDir();
    const file = dayFilePath(dir, DAY);
    expect(file).toBe(join(dir, 'news-items', '2026-11-29.jsonl'));
    expect(tailIsTorn(file)).toBe(false);
    expect(repairTornTail(dir)).toBe(false);
    mkdirSync(join(dir, 'news-items'), { recursive: true, mode: 0o755 });
    chmodSync(join(dir, 'news-items'), 0o755);
    expect(repairTornTail(dir)).toBe(false);
    writeFileSync(file, '');
    expect(tailIsTorn(file)).toBe(false);
    writeFileSync(file, '{"manifest":true}\n{"key":"abc","tit');
    expect(tailIsTorn(file)).toBe(true);

    const { manifest } = await runOnce(dir, { ...fakeFetch({ [A.url]: ok(twoItems) }), now: steppingClock(DAY, 1000), sources: [A] });
    expect(manifest.tornTail).toBe(true);
    const lines = readLines(file);
    expect(lines).toHaveLength(5);
    expect(lines[1]).toBe('{"key":"abc","tit');
    expect(JSON.parse(lines[2])).toEqual(manifest);
    expect(tailIsTorn(file)).toBe(false);
    // The folder is made private even when it existed with a wider mode.
    expect(statSync(join(dir, 'news-items')).mode & 0o777).toBe(0o700);

    const next = await runOnce(dir, { ...fakeFetch({ [A.url]: ok(twoItems) }), now: steppingClock(DAY + 300_000, 1000), sources: [A] });
    expect(next.manifest.tornTail).toBe(false);
    expect(readLines(file)).toHaveLength(6);

    // A torn write just before midnight is found by the first run of the next day.
    writeFileSync(file, readFileSync(file, 'utf8') + '{"key":"zzz"');
    const nextDay = DAY + 86_400_000;
    const after = await runOnce(dir, { ...fakeFetch({ [A.url]: ok(twoItems) }), now: steppingClock(nextDay, 1000), sources: [A] });
    expect(after.manifest.tornTail).toBe(true);
    expect(readLines(file).at(-1)).toBe('{"key":"zzz"');
    expect(readJsonLines(dayFilePath(dir, nextDay))).toEqual([after.manifest]);
    expect(repairTornTail(dir)).toBe(false);

    // After a step of the clock back across midnight the run appends to the OLDER file, which
    // is checked too, not only the newest one.
    const newest = dayFilePath(dir, nextDay);
    writeFileSync(file, readFileSync(file, 'utf8') + '{"key":"old"');
    const newestBefore = readFileSync(newest, 'utf8');
    expect(repairTornTail(dir)).toBe(true);
    expect(readFileSync(file, 'utf8').endsWith('{"key":"old"\n')).toBe(true);
    expect(readFileSync(newest, 'utf8')).toBe(newestBefore);

    // Both are ended when both are torn, and an intact older file is left alone otherwise.
    writeFileSync(newest, newestBefore + '{"key":"new"');
    writeFileSync(file, readFileSync(file, 'utf8') + '{"key":"again"');
    expect(repairTornTail(dir)).toBe(true);
    expect(tailIsTorn(newest)).toBe(false);
    expect(tailIsTorn(file)).toBe(false);
    writeFileSync(newest, readFileSync(newest, 'utf8') + '{"key":"last"');
    const olderBefore = readFileSync(file, 'utf8');
    expect(repairTornTail(dir)).toBe(true);
    expect(readFileSync(file, 'utf8')).toBe(olderBefore);
  });

  it('ends a torn line in any day file, also one that is neither the newest nor the target', () => {
    const dir = makeTempDir();
    mkdirSync(join(dir, 'news-items'), { recursive: true });
    const middle = dayFilePath(dir, DAY + 86_400_000);
    writeFileSync(dayFilePath(dir, DAY), '{"a":1}\n');
    writeFileSync(middle, '{"b":1}\n{"torn');
    writeFileSync(dayFilePath(dir, DAY + 2 * 86_400_000), '{"c":1}\n');
    expect(repairTornTail(dir)).toBe(true);
    expect(readFileSync(middle, 'utf8')).toBe('{"b":1}\n{"torn\n');
    expect(repairTornTail(dir)).toBe(false);
  });

  it('appendRun writes the manifest line then the items, in the day file of the run start', () => {
    const dir = makeTempDir();
    const manifest: NewsManifest = { manifest: true, schema: 1, ts: Date.UTC(2026, 10, 29, 23, 59, 58), sources: [], freshTotal: 1, stateCorrupt: false, tornTail: false, rev: null, durationMs: 1 };
    const item = applyPoll(emptyState(), A, [raw('u1')], Date.UTC(2026, 10, 30, 0, 0, 4)).fresh[0];
    const path = appendRun(dir, manifest, [item]);
    expect(path).toBe(join(dir, 'news-items', '2026-11-29.jsonl'));
    expect(readJsonLines(path)).toEqual([manifest, item]);
  });

  it('skips the remaining sources after the run deadline', async () => {
    const dir = makeTempDir();
    // Clock calls: start, A check, A read (the clock has jumped past the deadline), B check.
    const times = [DAY, DAY, DAY + MAX_RUN_MS + 1];
    const now = () => (times.length > 1 ? times.shift()! : times[0]);
    const fake = fakeFetch({ [A.url]: ok(twoItems), [B.url]: okJson(okxJson) });
    const { manifest } = await runOnce(dir, { ...fake, now, sources: [A, B] });
    expect(fake.calls.map((c) => c.url)).toEqual([A.url]);
    expect(manifest.sources.map((s) => s.status)).toEqual(['ok', 'deadline']);
    const state = JSON.parse(readFileSync(join(dir, 'news-items', 'state.json'), 'utf8')) as RecorderState;
    expect(Object.keys(state.sources)).toEqual(['A']);
    expect(MAX_RUN_MS).toBe(240_000);
  });

  it('reports a corrupt state, forgets old keys, and flags an overflow', async () => {
    const dir = makeTempDir();
    const statePath = join(dir, 'news-items', 'state.json');
    mkdirSync(join(dir, 'news-items'), { recursive: true });

    writeFileSync(statePath, '{oops');
    const corrupt = await runOnce(dir, { ...fakeFetch({ [A.url]: ok(twoItems) }), now: steppingClock(DAY, 1000), sources: [A] });
    expect(corrupt.manifest.stateCorrupt).toBe(true);
    expect(corrupt.items.every((i) => i.backlog)).toBe(true);
    expect(existsSync(`${statePath}.corrupt-${DAY}`)).toBe(true);

    // An old key is forgotten by the run, and a list with nothing known is flagged.
    const state = JSON.parse(readFileSync(statePath, 'utf8')) as RecorderState;
    state.seen[HEX64] = [DAY - SEEN_TTL_MS - 1, HEX16];
    saveState(statePath, state);
    const other = rssDoc(rssItem('Nine', 'https://example.com/9'));
    const later = DAY + 600_000;
    const run = await runOnce(dir, { ...fakeFetch({ [A.url]: ok(other) }), now: steppingClock(later, 1000), sources: [A] });
    expect(run.manifest.stateCorrupt).toBe(false);
    expect(run.manifest.sources).toEqual([{ source: 'A', status: 'ok', items: 1, skipped: 0, fresh: 1, edits: 0, overflow: true }]);
    const after = JSON.parse(readFileSync(statePath, 'utf8')) as RecorderState;
    expect(after.seen).not.toHaveProperty(HEX64);
    expect(Object.keys(after.seen)).toHaveLength(3);
  });

  it('never cuts a long list: an item past the cap is not recorded as new later', async () => {
    const dir = makeTempDir();
    const list = (n: number) => rssDoc(Array.from({ length: n }, (_, i) => rssItem(`t${i}`, `https://example.com/${i}`)).join(''));
    const first = await runOnce(dir, { ...fakeFetch({ [A.url]: ok(list(MAX_ITEMS_PER_POLL + 1)) }), now: steppingClock(DAY, 1000), sources: [A] });
    expect(first.manifest.sources[0]).toMatchObject({ status: 'too_many', items: 0, fresh: 0 });
    expect(first.items).toEqual([]);

    // The source has no baseline yet, so the next good poll is still a backlog.
    const second = await runOnce(dir, { ...fakeFetch({ [A.url]: ok(list(3)) }), now: steppingClock(DAY + 300_000, 1000), sources: [A] });
    expect(second.items.map((i) => [i.title, i.backlog, i.prevPollAt])).toEqual([
      ['t0', true, null],
      ['t1', true, null],
      ['t2', true, null],
    ]);
  });

  it('records an edit and a skipped entry through a whole run', async () => {
    const dir = makeTempDir();
    await runOnce(dir, { ...fakeFetch({ [A.url]: ok(rssDoc(rssItem('Listing soon', 'https://example.com/1'))) }), now: steppingClock(DAY, 1000), sources: [A] });
    const run = await runOnce(dir, {
      ...fakeFetch({ [A.url]: ok(rssDoc(rssItem('Listing soon (Postponed)', 'https://example.com/1') + '<item><description>x</description></item>')) }),
      now: steppingClock(DAY + 300_000, 1000),
      sources: [A],
    });
    expect(run.manifest.sources).toEqual([{ source: 'A', status: 'ok', items: 1, skipped: 1, fresh: 1, edits: 1, overflow: false }]);
    expect(run.items[0]).toMatchObject({ title: 'Listing soon (Postponed)', edit: true, backlog: false, prevPollAt: DAY + 2000 });
    expect(run.items[0].key).toBe(itemKey('A', 'https://example.com/1'));

    // A poll that fails keeps its count of unusable entries in the manifest.
    const empty = await runOnce(dir, {
      ...fakeFetch({ [A.url]: ok(rssDoc('<item><description>x</description></item>')) }),
      now: steppingClock(DAY + 600_000, 1000),
      sources: [A],
    });
    expect(empty.manifest.sources).toEqual([{ source: 'A', status: 'empty', items: 0, skipped: 1, fresh: 0, edits: 0, overflow: false }]);
  });
});

describe('news-recorder: cli', () => {
  const sources = [A, B];
  const allOk = () => fakeFetch({ [A.url]: ok(rssXml), [B.url]: okJson(okxJson) });
  const oneFails = () => fakeFetch({ [A.url]: ok(rssXml), [B.url]: () => new Response('x', { status: 500 }) });
  const allFail = () => fakeFetch({ [A.url]: () => new Response('x', { status: 500 }), [B.url]: () => new Response('x', { status: 500 }) });

  it('main returns 0, 2 or 1 and a dry run writes nothing', async () => {
    const logSpy = vi.spyOn(console, 'log').mockImplementation(() => {});
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

    const okDir = makeTempDir();
    expect(await main(['--out', okDir], { ...allOk(), now: steppingClock(DAY, 1000), sources })).toBe(0);
    expect(readdirSync(join(okDir, 'news-items')).sort()).toEqual(['2026-11-29.jsonl', 'state.json']);
    expect(errorSpy.mock.calls.at(-1)?.[0]).toBe('news-recorder: 3 new items, 2 of 2 sources ok');

    const partialDir = makeTempDir();
    expect(await main(['--out', partialDir], { ...oneFails(), now: steppingClock(DAY, 1000), sources })).toBe(2);
    expect(errorSpy.mock.calls.at(-1)?.[0]).toBe('news-recorder: 2 new items, 1 of 2 sources ok');

    const failDir = makeTempDir();
    expect(await main(['--out', failDir], { ...allFail(), now: steppingClock(DAY, 1000), sources })).toBe(1);
    // A failed run still leaves its manifest as evidence.
    expect(readJsonLines(join(failDir, 'news-items', '2026-11-29.jsonl'))).toHaveLength(1);

    const dryDir = makeTempDir();
    expect(await main(['--dry-run'], { ...allOk(), now: steppingClock(DAY, 1000), sources })).toBe(0);
    expect(JSON.parse(logSpy.mock.calls.at(-1)?.[0] as string)).toMatchObject({ manifest: true, freshTotal: 3 });
    expect(await main(['--out', dryDir, '--dry-run'], { ...allOk(), now: steppingClock(DAY, 1000), sources })).toBe(0);
    expect(readdirSync(dryDir)).toEqual([]);
    expect(await main(['--dry-run'], { ...allFail(), now: steppingClock(DAY, 1000), sources })).toBe(1);

    // The revision the runner passes is written into the manifest.
    const revDir = makeTempDir();
    await main(['--out', revDir], { ...allOk(), now: steppingClock(DAY, 1000), sources, rev: 'abc1234' });
    expect(readJsonLines(join(revDir, 'news-items', '2026-11-29.jsonl'))[0].rev).toBe('abc1234');

    // A failure to write is not swallowed.
    const brokenDir = makeTempDir();
    mkdirSync(join(brokenDir, 'news-items', 'state.json.tmp'), { recursive: true });
    await expect(main(['--out', brokenDir], { ...allOk(), now: steppingClock(DAY, 1000), sources })).rejects.toThrow();
  });

  it('exitCodeFor separates complete, partial and empty runs', () => {
    const summary = (status: 'ok' | number) => ({ source: 's', status, items: 0, skipped: 0, fresh: 0, edits: 0, overflow: false });
    const manifest = (statuses: Array<'ok' | number>): NewsManifest => ({
      manifest: true, schema: 1, ts: 0, sources: statuses.map(summary), freshTotal: 0, stateCorrupt: false, tornTail: false, rev: null, durationMs: 0,
    });
    expect(exitCodeFor(manifest(['ok', 'ok']))).toBe(0);
    expect(exitCodeFor(manifest(['ok', 500]))).toBe(2);
    expect(exitCodeFor(manifest([500, 404]))).toBe(1);
    expect(exitCodeFor(manifest([]))).toBe(1);
  });

  it('parseArgs accepts --out and --dry-run and rejects everything else', () => {
    expect(parseArgs(['--out', '/x'])).toEqual({ out: '/x', dryRun: false });
    expect(parseArgs(['--dry-run'])).toEqual({ out: null, dryRun: true });
    expect(parseArgs(['--dry-run', '--out', '/x'])).toEqual({ out: '/x', dryRun: true });
    const bad: string[][] = [[], ['--out'], ['--out', ''], ['--out', '--dry-run'], ['--nope'], ['out', '/x'], ['--out', '/x', '--out', '/y']];
    for (const argv of bad) expect(() => parseArgs(argv), JSON.stringify(argv)).toThrow();
  });
});
