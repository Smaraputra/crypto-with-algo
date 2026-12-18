/**
 * KEYLESS NEWS AND EXCHANGE-ANNOUNCEMENT RECORDER.
 *
 * PURPOSE.
 * A forward test on news needs many sources and an honest first-seen time. The app's own headline
 * recorder reads four feeds every 15 minutes, and those four feeds also feed a frozen score, so
 * that list and its parser must not change. This is a separate recorder with its own parser: 19 RSS
 * feeds and 6 exchange announcement lists, polled from the host crontab, storing only items it has
 * not seen before. It records only. No rule is judged on its data until a lock names it. Read-only
 * and keyless: no API key, no signing, no account. It keeps normalised items, not raw responses.
 *
 * WHAT EACH FIELD PROVES, AND WHAT IT DOES NOT.
 * - `firstSeenAt` is OUR clock, taken after the whole body of the response that listed the item was
 *   read. It proves one thing: this recorder had received the item by then. It is the only time a
 *   test may treat as "known by then". The row reached the file later, after the other sources of
 *   the run and the write itself, so a live reader of the file gets it later than `firstSeenAt`.
 * - `publishedAt` is the PUBLISHER's stamp (epoch ms), unverified and sometimes rounded to a day.
 *   It must never be used as the time the item became known.
 * - `prevPollAt` is the previous successful poll of the same SOURCE that reached the saved state,
 *   nothing more (a run that appended its rows and failed to save the state leaves an older one in
 *   use). It does not say that this poll listed or did not list the key, and it is no proof of when an item was
 *   published: lists are cached, items get pinned, re-listed and forgotten. A test keeps a row only
 *   when `0 <= firstSeenAt - prevPollAt <= its bound`: a larger gap is an outage, a negative one a
 *   step of the host clock.
 * - `backlog: true` marks a row from the first successful poll of a source. Its `firstSeenAt` is
 *   NOT a first-seen time.
 * - `edit: true` marks a key seen before whose title changed since the last poll that listed it
 *   (the whole title is compared, not the stored 300 characters). It is a new observation of an
 *   edited item, not a new item. A notice listed with an identifier and no title is stored with an
 *   empty title, so its title arriving later is an edit, not a new item.
 * - `overflow: true` on a source in the manifest is a warning: nothing listed was known although
 *   the source had been polled before, so items between the two polls may have been missed.
 *   `overflow: false` proves nothing (a pinned or re-listed item is enough to clear it).
 * - `skipped` on a source counts listed entries with no identifier, no link and no title.
 * - `rev` in the manifest is the code revision the runner passed (RECORDER_REV), or null.
 *
 * IDENTITY.
 * `key` is the sha256 of the source name and the item's full, uncapped identifier: the guid of an
 * RSS item (else its link, else its whole title), the url of a Bybit or OKX notice, the numeric id
 * of a Binance or Upbit notice. XML entities are decoded first, so an identifier is the same
 * whether the publisher escapes it or wraps it in CDATA (an identifier written as text mixed with
 * CDATA sections loses the white space between the parts). An item identified only by its title
 * gets a new key when the title changes. A key not listed for 45 days, or among the oldest ones
 * past MAX_SEEN keys, is forgotten, so an item re-listed later is recorded again. For the first
 * appearance of an item a reader keeps the EARLIEST row per key over the whole record, not per
 * day. Rows with `edit: true` carry later titles and are needed where the title matters.
 *
 * COMPLETENESS.
 * A source is ok only when its status is 'ok'. Other statuses: an HTTP status, 'timeout',
 * 'network_error', 'too_large' (the body passed MAX_BODY_BYTES and the read was stopped),
 * 'unsupported_encoding' (a declared charset other than UTF-8), 'invalid_encoding' (bytes that are
 * not UTF-8), 'invalid_xml' (an RSS body that is not well-formed XML, which a cut-off body never
 * is), 'invalid_json', 'invalid_shape' (also an RSS body with an `item` anywhere but in the
 * channel's own list, and an exchange list without the requested catalog or with an unreadable
 * group), 'api_error:<code>' (an exchange error envelope, also with
 * HTTP 200), 'empty' (no usable item), 'too_many' (more than MAX_ITEMS_PER_POLL listed entries,
 * never cut silently) and 'deadline' (the run passed MAX_RUN_MS and the source was not polled). A
 * source that is not ok never moves its baseline: `prevPollAt` stays at the last successful poll.
 * Exit code: 0 when every source is ok, 2 when some are, 1 when none is.
 *
 * FILES.
 * <out>/news-items/<YYYY-MM-DD>.jsonl, append only, one manifest line per run followed by one line
 * per item of that run (`freshTotal` of them). The day is the UTC day of the run START, so an item
 * first seen just after midnight sits in the previous day's file: filter on `firstSeenAt`.
 * <out>/news-items/state.json holds the seen keys.
 * ONE WRITER: nothing in this file stops two runs on the same folder. The runner
 * (scripts/ops/data-recorders-run.sh) holds a kernel file lock for the whole run. Never start this
 * script by hand against the live folder: use --dry-run or another --out.
 * Crash rule: the batch is appended and synced before the state is saved. A crash between the two
 * repeats still-listed items on the next run with a later `firstSeenAt`. A crash inside the append
 * leaves a fragment at the end of a day file: the next run ends that line, in any day file, and
 * its manifest says
 * `tornTail: true` (a crash during that repair can lose the flag, so a reader treats every line
 * that is not valid JSON as a fragment). A manifest followed by fewer item lines than its
 * `freshTotal` is an incomplete batch.
 *
 * LIMITS.
 * Exchange lists are read one page deep. The state file is checked for shape and for times after
 * the run start (a state from the future counts as corrupt), not for truth. A corrupt state is
 * copied aside and stays in place until a saved state replaces it, so a run that stops early
 * reports it again. Syncs are best effort against a host power loss.
 *
 * Usage:
 *   npx tsx scripts/research/news-recorder.ts --out <DIR> [--dry-run]
 */

import { createHash } from 'node:crypto';
import {
  chmodSync,
  closeSync,
  copyFileSync,
  existsSync,
  fstatSync,
  fsyncSync,
  mkdirSync,
  openSync,
  readdirSync,
  readFileSync,
  readSync,
  renameSync,
  writeFileSync,
} from 'node:fs';
import { dirname, join } from 'node:path';

import { XMLParser, XMLValidator } from 'fast-xml-parser';

import { NEWS_FEEDS } from '@/lib/external/news-feeds';
import { stripHtml } from '@/lib/external/rss-news';

export const SCHEMA_VERSION = 1;
export const FETCH_TIMEOUT_MS = 8_000;
/** After this long the remaining sources are skipped, so a run ends before the next 5 minute start. */
export const MAX_RUN_MS = 240_000;
export const MAX_BODY_BYTES = 5 * 1024 * 1024;
export const MAX_ITEMS_PER_POLL = 300;
export const MAX_SEEN = 300_000;
export const USER_AGENT = 'Mozilla/5.0 (compatible; feed-reader)';
export const TITLE_MAX = 300;
export const URL_MAX = 500;
export const SUMMARY_MAX = 1000;
export const CATEGORY_MAX = 60;
export const CATEGORIES_MAX = 10;
export const SEEN_TTL_MS = 45 * 24 * 60 * 60 * 1000;

export type SourceKind = 'rss' | 'bybit' | 'okx' | 'binance' | 'upbit';
export type SourceStatus = 'ok' | number | string;

export interface NewsSource {
  source: string;
  kind: SourceKind;
  url: string;
}

export interface RawItem {
  /** Full, uncapped identifier used for the key. Not stored. */
  id: string;
  /** Short hash of the whole, uncapped title. Not stored in the item, kept in the state. */
  titleHash: string;
  title: string;
  url: string;
  publishedAt: number | null;
  categories: string[];
  summary: string;
}

export interface Parsed {
  items: RawItem[];
  skipped: number;
}

export interface NewsItem {
  key: string;
  source: string;
  kind: SourceKind;
  title: string;
  url: string;
  publishedAt: number | null;
  categories: string[];
  summary: string;
  firstSeenAt: number;
  prevPollAt: number | null;
  backlog: boolean;
  edit: boolean;
}

/** `seen` maps a key to [the last poll that listed it, the short hash of its whole title then]. */
export interface RecorderState {
  schema: number;
  sources: Record<string, { lastOkPollAt: number }>;
  seen: Record<string, [number, string]>;
}

export interface SourceSummary {
  source: string;
  status: SourceStatus;
  items: number;
  skipped: number;
  fresh: number;
  edits: number;
  overflow: boolean;
}

export interface NewsManifest {
  manifest: true;
  schema: number;
  ts: number;
  sources: SourceSummary[];
  freshTotal: number;
  stateCorrupt: boolean;
  tornTail: boolean;
  /** Code revision passed by the runner, or null. */
  rev: string | null;
  durationMs: number;
}

export interface RecorderDeps {
  fetchFn: typeof fetch;
  now: () => number;
  sources: readonly NewsSource[];
  rev?: string | null;
}

const BINANCE_LIST = 'https://www.binance.com/bapi/composite/v1/public/cms/article/list/query?type=1&pageNo=1&pageSize=20&catalogId=';

export const SOURCES: readonly NewsSource[] = [
  ...NEWS_FEEDS.map((feed): NewsSource => ({ source: feed.source, kind: 'rss', url: feed.url })),
  { source: 'Bitcoin Magazine', kind: 'rss', url: 'https://bitcoinmagazine.com/feed' },
  { source: 'DL News', kind: 'rss', url: 'https://www.dlnews.com/arc/outboundfeeds/rss/' },
  { source: 'The Defiant', kind: 'rss', url: 'https://thedefiant.io/api/feed' },
  { source: 'CryptoPotato', kind: 'rss', url: 'https://cryptopotato.com/feed/' },
  { source: 'U.Today', kind: 'rss', url: 'https://u.today/rss' },
  { source: 'Bitcoinist', kind: 'rss', url: 'https://bitcoinist.com/feed/' },
  { source: 'NewsBTC', kind: 'rss', url: 'https://www.newsbtc.com/feed/' },
  { source: 'BeInCrypto', kind: 'rss', url: 'https://beincrypto.com/feed/' },
  { source: 'Cryptonews', kind: 'rss', url: 'https://cryptonews.com/news/feed/' },
  { source: 'The Daily Hodl', kind: 'rss', url: 'https://dailyhodl.com/feed/' },
  { source: 'Crypto Briefing', kind: 'rss', url: 'https://cryptobriefing.com/feed/' },
  { source: 'Protos', kind: 'rss', url: 'https://protos.com/feed/' },
  { source: 'Federal Reserve', kind: 'rss', url: 'https://www.federalreserve.gov/feeds/press_all.xml' },
  { source: 'CFTC', kind: 'rss', url: 'https://www.cftc.gov/RSS/RSSGP/rssgp.xml' },
  { source: 'Kraken Blog', kind: 'rss', url: 'https://blog.kraken.com/feed' },
  { source: 'Bybit Announcements', kind: 'bybit', url: 'https://api.bybit.com/v5/announcements/index?locale=en-US&limit=50' },
  { source: 'OKX Announcements', kind: 'okx', url: 'https://www.okx.com/api/v5/support/announcements?page=1' },
  { source: 'Binance New Listings', kind: 'binance', url: `${BINANCE_LIST}48` },
  { source: 'Binance News', kind: 'binance', url: `${BINANCE_LIST}49` },
  { source: 'Binance Delisting', kind: 'binance', url: `${BINANCE_LIST}161` },
  { source: 'Upbit Notices', kind: 'upbit', url: 'https://api-manager.upbit.com/api/v1/announcements?os=web&page=1&per_page=20&category=all' },
];

// ---------------------------------------------------------------------------
// Helpers and Pure Normalisers
// ---------------------------------------------------------------------------

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

/** Strips control characters, collapses whitespace, trims, and caps length. */
export function clean(text: unknown, max: number): string {
  if (typeof text !== 'string') return '';
  let out = '';
  for (let i = 0; i < text.length; i++) {
    const code = text.charCodeAt(i);
    out += code <= 0x1f || code === 0x7f ? ' ' : text[i];
  }
  return out.replace(/\s+/g, ' ').trim().slice(0, max);
}

/** Per-source item key: sha256 hex of the source name and the item's full identifier. */
export function itemKey(source: string, id: string): string {
  return createHash('sha256').update(`${source}\n${id}`).digest('hex');
}

/** A short hash of a whole title, kept in the state to notice an edit under an unchanged key. */
export function titleHash(title: string): string {
  return createHash('sha256').update(title).digest('hex').slice(0, 16);
}

/**
 * Validates and caps one listed entry. The identifier is the explicit `id` (a string or a finite
 * number), else the whole url, else the whole title, so the key never depends on a capped value.
 * Returns null only when the entry has none of the three. An entry with an identifier and no title
 * is kept with an empty title.
 */
export function toRawItem(input: {
  id: unknown;
  title: unknown;
  url: unknown;
  publishedAt: unknown;
  categories: unknown[];
  summary: unknown;
}): RawItem | null {
  const fullTitle = clean(input.title, Number.MAX_SAFE_INTEGER);
  const explicitId =
    typeof input.id === 'string' ? input.id.trim() : isFiniteNumber(input.id) ? String(input.id) : '';
  const fullUrl = typeof input.url === 'string' ? input.url.trim() : '';
  const id = explicitId || fullUrl || fullTitle;
  if (!id) return null;

  const categories: string[] = [];
  for (const rawCat of input.categories) {
    const cleaned = clean(rawCat, CATEGORY_MAX);
    if (!cleaned) continue;
    categories.push(cleaned);
    if (categories.length >= CATEGORIES_MAX) break;
  }

  return {
    id,
    titleHash: titleHash(fullTitle),
    title: fullTitle.slice(0, TITLE_MAX),
    url: clean(input.url, URL_MAX),
    publishedAt: isFiniteNumber(input.publishedAt) && input.publishedAt > 0 ? input.publishedAt : null,
    categories,
    summary: clean(input.summary, SUMMARY_MAX),
  };
}

function collect(list: unknown[], mapEntry: (rec: Record<string, unknown>) => Parameters<typeof toRawItem>[0]): Parsed {
  const items: RawItem[] = [];
  let skipped = 0;
  for (const el of list) {
    const raw = isPlainObject(el) ? toRawItem(mapEntry(el)) : null;
    if (raw) items.push(raw);
    else skipped++;
  }
  return { items, skipped };
}

// ---------------------------------------------------------------------------
// Pure Source Parsers
// ---------------------------------------------------------------------------

// Every value stays a string (a guid of "0012" must not become the number 12), and entities are
// decoded, so "a&amp;b" and a CDATA "a&b" are the same identifier.
const RSS_PARSER = new XMLParser({ ignoreAttributes: true, trimValues: true, processEntities: true, htmlEntities: true, parseTagValue: false });

/** fast-xml-parser yields a bare value, an object with #text, or an array of them. */
function firstText(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (Array.isArray(value)) return firstText(value[0]);
  if (isPlainObject(value)) return firstText(value['#text']);
  return String(value);
}

function allTexts(value: unknown): string[] {
  if (value === null || value === undefined) return [];
  return (Array.isArray(value) ? value : [value]).map(firstText).filter((text) => text.length > 0);
}

/**
 * True when the body is well-formed XML. A body cut off in transit, or one with a missing closing
 * tag inside it, is not, so its items can never be half read.
 */
export function xmlIsWellFormed(xml: string): boolean {
  return XMLValidator.validate(xml) === true;
}

/** Every `item` element of a parsed document, at any depth. */
function countItems(node: unknown): number {
  if (Array.isArray(node)) return node.reduce<number>((sum, child) => sum + countItems(child), 0);
  if (!isPlainObject(node)) return 0;
  let count = 0;
  for (const [name, child] of Object.entries(node)) {
    if (name === 'item') count += Array.isArray(child) ? child.length : 1;
    count += countItems(child);
  }
  return count;
}

/**
 * Parses an RSS 2.0 body. Null when it is not well-formed XML, has no rss channel, or holds an
 * `item` outside the channel's own list, which would otherwise be dropped without a trace. An item
 * is identified by its guid, else its link, else its whole title.
 */
export function parseRss(xml: string): Parsed | null {
  if (!xmlIsWellFormed(xml)) return null;
  let doc: unknown;
  try {
    doc = RSS_PARSER.parse(xml);
  } catch {
    return null;
  }
  const rss = isPlainObject(doc) ? doc.rss : undefined;
  const channel = isPlainObject(rss) ? rss.channel : undefined;
  if (!isPlainObject(channel)) return null;

  const rawItems: unknown[] = channel.item === undefined ? [] : Array.isArray(channel.item) ? channel.item : [channel.item];
  if (countItems(doc) !== rawItems.length) return null;
  return collect(rawItems, (item) => {
    const guid = firstText(item.guid).trim();
    const link = firstText(item.link).trim();
    const published = Date.parse(firstText(item.pubDate));
    return {
      id: guid || link,
      title: firstText(item.title),
      url: link || (/^https?:\/\//i.test(guid) ? guid : ''),
      publishedAt: Number.isNaN(published) ? null : published,
      categories: allTexts(item.category),
      summary: stripHtml(firstText(item.description)),
    };
  });
}

/** Parses the Bybit announcement list. Null on an unexpected shape. */
export function parseBybit(json: unknown): Parsed | null {
  if (!isPlainObject(json) || !isPlainObject(json.result) || !Array.isArray(json.result.list)) return null;
  return collect(json.result.list, (el) => ({
    id: el.url,
    title: el.title,
    url: el.url,
    publishedAt: el.publishTime,
    categories: [isPlainObject(el.type) ? el.type.title : undefined, ...(Array.isArray(el.tags) ? el.tags : [])],
    summary: el.description,
  }));
}

/** Parses the OKX announcement list. Null on an unexpected shape. */
export function parseOkx(json: unknown): Parsed | null {
  if (!isPlainObject(json) || !Array.isArray(json.data) || json.data.length === 0) return null;
  const details: unknown[] = [];
  for (const group of json.data as unknown[]) {
    if (!isPlainObject(group) || !Array.isArray(group.details)) return null;
    details.push(...(group.details as unknown[]));
  }
  return collect(details, (d) => ({
    id: d.url,
    title: d.title,
    url: d.url,
    publishedAt: typeof d.pTime === 'number' || typeof d.pTime === 'string' ? Number(d.pTime) : NaN,
    categories: [d.annType],
    summary: '',
  }));
}

/** Parses the Binance announcement catalog `catalogId`. Null when the answer does not hold it. */
export function parseBinance(json: unknown, catalogId: number): Parsed | null {
  if (!isPlainObject(json) || !isPlainObject(json.data) || !Array.isArray(json.data.catalogs)) return null;
  const catalog = (json.data.catalogs as unknown[]).find((c) => isPlainObject(c) && c.catalogId === catalogId);
  if (!isPlainObject(catalog) || !Array.isArray(catalog.articles)) return null;
  return collect(catalog.articles, (a) => {
    const code = typeof a.code === 'string' && a.code.length > 0 ? a.code : '';
    return {
      id: isFiniteNumber(a.id) ? a.id : code,
      title: a.title,
      url: code ? `https://www.binance.com/en/support/announcement/${code}` : '',
      publishedAt: a.releaseDate,
      categories: [catalog.catalogName],
      summary: '',
    };
  });
}

/** Parses the Upbit notice list, pinned notices included. Null on an unexpected shape. */
export function parseUpbit(json: unknown): Parsed | null {
  if (!isPlainObject(json) || !isPlainObject(json.data) || !Array.isArray(json.data.notices)) return null;
  const fixed: unknown = json.data.fixed_notices ?? [];
  if (!Array.isArray(fixed)) return null;
  const pinned: unknown[] = fixed;
  return collect([...pinned, ...json.data.notices], (n) => ({
    id: isFiniteNumber(n.id) ? n.id : '',
    title: n.title,
    url: isFiniteNumber(n.id) ? `https://upbit.com/service_center/notice?id=${n.id}` : '',
    publishedAt:
      typeof n.first_listed_at === 'string'
        ? Date.parse(n.first_listed_at)
        : typeof n.listed_at === 'string'
          ? Date.parse(n.listed_at)
          : null,
    categories: [n.category],
    summary: '',
  }));
}

/** An exchange's own error envelope, which can arrive with HTTP 200. Null when the answer is good. */
export function apiProblem(kind: Exclude<SourceKind, 'rss'>, json: unknown): string | null {
  if (!isPlainObject(json)) return 'invalid_shape';
  switch (kind) {
    case 'bybit':
      return json.retCode === 0 ? null : `api_error:${String(json.retCode)}`;
    case 'okx':
      return json.code === '0' ? null : `api_error:${String(json.code)}`;
    case 'binance':
      return json.success === true ? null : `api_error:${String(json.code)}`;
    case 'upbit':
      return json.success === true ? null : 'api_error:unknown';
  }
}

function parseJsonByKind(kind: Exclude<SourceKind, 'rss'>, json: unknown, url: string): Parsed | null {
  switch (kind) {
    case 'bybit':
      return parseBybit(json);
    case 'okx':
      return parseOkx(json);
    case 'binance':
      return parseBinance(json, Number(new URL(url).searchParams.get('catalogId')));
    case 'upbit':
      return parseUpbit(json);
  }
}

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------

/** Returns a fresh empty recorder state. */
export function emptyState(): RecorderState {
  return { schema: SCHEMA_VERSION, sources: {}, seen: {} };
}

function isValidState(value: unknown, now: number): value is RecorderState {
  if (!isPlainObject(value) || value.schema !== SCHEMA_VERSION) return false;
  if (!isPlainObject(value.sources) || !isPlainObject(value.seen)) return false;
  for (const entry of Object.values(value.sources)) {
    if (!isPlainObject(entry) || !isFiniteNumber(entry.lastOkPollAt) || entry.lastOkPollAt > now) return false;
  }
  for (const [key, entry] of Object.entries(value.seen)) {
    if (!/^[0-9a-f]{64}$/.test(key) || !Array.isArray(entry) || entry.length !== 2) return false;
    if (!isFiniteNumber(entry[0]) || entry[0] > now) return false;
    if (typeof entry[1] !== 'string' || !/^[0-9a-f]{16}$/.test(entry[1])) return false;
  }
  return true;
}

/**
 * Loads the state. A missing file gives an empty state. A file whose content is not a valid state
 * (wrong shape, a time after `now`, a malformed key or hash) is copied aside
 * as `<path>.corrupt-<now>` and gives an empty state with `corrupt: true`. It stays in place until
 * `saveState` replaces it. A file that cannot be
 * READ (a permission or I/O error) throws: healthy history is never replaced.
 */
export function loadState(path: string, now: number): { state: RecorderState; corrupt: boolean } {
  if (!existsSync(path)) return { state: emptyState(), corrupt: false };
  const text = readFileSync(path, 'utf8');
  try {
    const parsed: unknown = JSON.parse(text);
    if (isValidState(parsed, now)) return { state: parsed, corrupt: false };
  } catch {
    // Not JSON: handled below as corrupt content.
  }
  copyFileSync(path, `${path}.corrupt-${now}`);
  return { state: emptyState(), corrupt: true };
}

/** Syncs a folder so a new name in it survives a crash. Best effort: not every system allows it. */
function syncDir(dir: string): void {
  let fd: number;
  try {
    fd = openSync(dir, 'r');
  } catch {
    return;
  }
  try {
    fsyncSync(fd);
  } catch {
    // Some filesystems refuse to sync a folder. The file itself is synced.
  } finally {
    closeSync(fd);
  }
}

/** Writes or appends text, synced to disk before it returns. A failed sync throws. */
function writeSynced(path: string, flags: 'w' | 'a', text: string): void {
  const fd = openSync(path, flags, 0o600);
  try {
    writeFileSync(fd, text);
    fsyncSync(fd);
  } finally {
    closeSync(fd);
  }
  syncDir(dirname(path));
}

/** Writes the state through a synced temp file and a rename, private to the owner. */
export function saveState(path: string, state: RecorderState): void {
  mkdirSync(dirname(path), { recursive: true, mode: 0o700 });
  const tmpPath = `${path}.tmp`;
  writeSynced(tmpPath, 'w', JSON.stringify(state));
  renameSync(tmpPath, path);
  syncDir(dirname(path));
}

/**
 * Forgets keys last listed before `now - SEEN_TTL_MS`, then, when more than `maxSeen` remain, the
 * oldest ones down to `maxSeen`. Returns the number forgotten.
 */
export function pruneSeen(state: RecorderState, now: number, maxSeen: number = MAX_SEEN): number {
  const cutoff = now - SEEN_TTL_MS;
  let removed = 0;
  for (const [key, entry] of Object.entries(state.seen)) {
    if (entry[0] < cutoff) {
      delete state.seen[key];
      removed++;
    }
  }

  const remaining = Object.entries(state.seen);
  if (remaining.length > maxSeen) {
    remaining.sort((a, b) => a[1][0] - b[1][0]);
    for (const [key] of remaining.slice(0, remaining.length - maxSeen)) {
      delete state.seen[key];
      removed++;
    }
  }
  return removed;
}

/**
 * Applies one successful poll to the state (in place) and returns the rows to record: the keys
 * never seen, and the keys seen before under another title (`edit: true`).
 */
export function applyPoll(
  state: RecorderState,
  source: NewsSource,
  raw: RawItem[],
  polledAt: number
): { fresh: NewsItem[]; edits: number; overflow: boolean } {
  const prevPollAt = state.sources[source.source]?.lastOkPollAt ?? null;
  const backlog = prevPollAt === null;
  const fresh: NewsItem[] = [];
  let edits = 0;
  let known = 0;

  // One entry per key, in list order. When a key is listed twice, the copy with a title wins over
  // a copy without one, so a title that was received is never stored as missing.
  const listed = new Map<string, RawItem>();
  for (const item of raw) {
    const key = itemKey(source.source, item.id);
    const earlier = listed.get(key);
    if (earlier === undefined || (earlier.title === '' && item.title !== '')) listed.set(key, item);
  }

  for (const [key, item] of listed) {
    const entry = Object.prototype.hasOwnProperty.call(state.seen, key) ? state.seen[key] : undefined;
    const edit = entry !== undefined && entry[1] !== item.titleHash;
    if (entry !== undefined) known++;
    if (edit) edits++;

    if (entry === undefined || edit) {
      fresh.push({
        key,
        source: source.source,
        kind: source.kind,
        title: item.title,
        url: item.url,
        publishedAt: item.publishedAt,
        categories: item.categories,
        summary: item.summary,
        firstSeenAt: polledAt,
        prevPollAt,
        backlog,
        edit,
      });
    }
    state.seen[key] = [polledAt, item.titleHash];
  }

  state.sources[source.source] = { lastOkPollAt: polledAt };
  return { fresh, edits, overflow: !backlog && listed.size > 0 && known === 0 };
}

// ---------------------------------------------------------------------------
// Fetching
// ---------------------------------------------------------------------------

function failureStatus(error: unknown): string {
  const name = error instanceof Error ? error.name : isPlainObject(error) ? String(error.name) : '';
  return name === 'TimeoutError' ? 'timeout' : 'network_error';
}

/** Reads a body and stops at `maxBytes`. Null when the body is larger. */
export async function readBodyCapped(res: Response, maxBytes: number): Promise<Uint8Array | null> {
  if (!res.body) {
    const bytes = new Uint8Array(await res.arrayBuffer());
    return bytes.byteLength > maxBytes ? null : bytes;
  }
  const reader = res.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > maxBytes) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  return Buffer.concat(chunks);
}

/**
 * Decodes a body as UTF-8. Returns 'unsupported_encoding' when the content type or the XML
 * declaration names another charset, and 'invalid_encoding' when the bytes are not UTF-8, so a
 * wrongly decoded identifier can never be recorded.
 */
export function decodeUtf8(bytes: Uint8Array, contentType: string | null): { text: string } | { problem: string } {
  // The XML declaration ends at the first '>', however long it is.
  const head = Buffer.from(bytes.subarray(0, bytes.indexOf(0x3e) + 1)).toString('latin1').replace(/^\u00ef\u00bb\u00bf/, '');
  const declared = [
    /charset\s*=\s*"?([^";\s]+)/i.exec(contentType ?? '')?.[1],
    /^\s*(?:\uFEFF)?<\?xml[^>]*encoding\s*=\s*["']([^"']+)["']/i.exec(head)?.[1],
  ];
  for (const label of declared) {
    if (label !== undefined && !/^utf-?8$/i.test(label)) return { problem: 'unsupported_encoding' };
  }
  try {
    return { text: new TextDecoder('utf-8', { fatal: true }).decode(bytes) };
  } catch {
    return { problem: 'invalid_encoding' };
  }
}

/**
 * Fetches and parses one source. `polledAt` is our clock after the whole body was read (or after
 * the failure). `raw` is null unless the status is 'ok'.
 */
export async function fetchSource(
  source: NewsSource,
  fetchFn: typeof fetch,
  now: () => number
): Promise<{ raw: RawItem[] | null; skipped: number; status: SourceStatus; polledAt: number }> {
  let bytes: Uint8Array | null;
  let contentType: string | null;
  try {
    const res = await fetchFn(source.url, {
      signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
      headers: {
        'User-Agent': USER_AGENT,
        Accept: source.kind === 'rss' ? 'application/rss+xml, application/xml, text/xml' : 'application/json',
      },
    });
    // Only a whole answer counts: a 206 is a part of one.
    if (res.status !== 200) return { raw: null, skipped: 0, status: res.status, polledAt: now() };
    contentType = res.headers.get('content-type');
    bytes = await readBodyCapped(res, MAX_BODY_BYTES);
  } catch (error: unknown) {
    return { raw: null, skipped: 0, status: failureStatus(error), polledAt: now() };
  }

  const polledAt = now();
  const failAt = (status: SourceStatus, skipped = 0) => ({ raw: null, skipped, status, polledAt });
  if (bytes === null) return failAt('too_large');
  const decoded = decodeUtf8(bytes, contentType);
  if ('problem' in decoded) return failAt(decoded.problem);

  let parsed: Parsed | null;
  if (source.kind === 'rss') {
    if (!xmlIsWellFormed(decoded.text)) return failAt('invalid_xml');
    parsed = parseRss(decoded.text);
  } else {
    let json: unknown;
    try {
      json = JSON.parse(decoded.text);
    } catch {
      return failAt('invalid_json');
    }
    const problem = apiProblem(source.kind, json);
    if (problem) return failAt(problem);
    parsed = parseJsonByKind(source.kind, json, source.url);
  }
  if (parsed === null) return failAt('invalid_shape');

  // A list is never cut: a cut would drop items now and report them as new later.
  if (parsed.items.length + parsed.skipped > MAX_ITEMS_PER_POLL) return failAt('too_many', parsed.skipped);
  // Every source here always lists items, so an answer with no usable item is not a baseline.
  if (parsed.items.length === 0) return failAt('empty', parsed.skipped);
  return { raw: parsed.items, skipped: parsed.skipped, status: 'ok', polledAt };
}

// ---------------------------------------------------------------------------
// File Output and Run
// ---------------------------------------------------------------------------

/** Path of the day file a run that started at `ts` appends to. */
export function dayFilePath(outDir: string, ts: number): string {
  return join(outDir, 'news-items', `${new Date(ts).toISOString().slice(0, 10)}.jsonl`);
}

/** True when the file exists, is not empty, and does not end with a newline (a torn earlier write). */
export function tailIsTorn(path: string): boolean {
  if (!existsSync(path)) return false;
  const fd = openSync(path, 'r');
  try {
    const size = fstatSync(fd).size;
    if (size === 0) return false;
    const last = Buffer.alloc(1);
    readSync(fd, last, 0, 1, size - 1);
    return last[0] !== 0x0a;
  } finally {
    closeSync(fd);
  }
}

/**
 * Ends a torn last line with a newline, so the fragment stays alone on its line and the next batch
 * starts clean. Every day file is checked (one byte each): after a step of the clock the last
 * write need not be in the newest file or in the one this run appends to. Returns whether a torn
 * tail was found.
 */
export function repairTornTail(outDir: string): boolean {
  const dir = join(outDir, 'news-items');
  if (!existsSync(dir)) return false;
  const dayFiles = readdirSync(dir).filter((name) => /^\d{4}-\d{2}-\d{2}\.jsonl$/.test(name)).sort();

  let torn = false;
  for (const path of dayFiles.map((name) => join(dir, name))) {
    if (!tailIsTorn(path)) continue;
    writeSynced(path, 'a', '\n');
    torn = true;
  }
  return torn;
}

/** Appends one manifest line and one line per item in one synced write. Returns the path. */
export function appendRun(outDir: string, manifest: NewsManifest, items: NewsItem[]): string {
  const filePath = dayFilePath(outDir, manifest.ts);
  const dir = dirname(filePath);
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  chmodSync(dir, 0o700);
  writeSynced(filePath, 'a', [JSON.stringify(manifest), ...items.map((item) => JSON.stringify(item))].join('\n') + '\n');
  return filePath;
}

/** Polls every source once, appends the batch, then saves the state. `outDir` null is a dry run. */
export async function runOnce(
  outDir: string | null,
  deps: RecorderDeps
): Promise<{ manifest: NewsManifest; items: NewsItem[] }> {
  const ts = deps.now();
  const statePath = outDir !== null ? join(outDir, 'news-items', 'state.json') : null;
  const loaded = statePath !== null ? loadState(statePath, ts) : { state: emptyState(), corrupt: false };
  const state = loaded.state;
  const summaries: SourceSummary[] = [];
  const items: NewsItem[] = [];
  const failed = (source: NewsSource, status: SourceStatus, skipped: number): SourceSummary => ({
    source: source.source,
    status,
    items: 0,
    skipped,
    fresh: 0,
    edits: 0,
    overflow: false,
  });

  for (const source of deps.sources) {
    if (deps.now() - ts > MAX_RUN_MS) {
      summaries.push(failed(source, 'deadline', 0));
      continue;
    }
    const result = await fetchSource(source, deps.fetchFn, deps.now);
    if (result.raw === null) {
      summaries.push(failed(source, result.status, result.skipped));
      continue;
    }
    const applied = applyPoll(state, source, result.raw, result.polledAt);
    items.push(...applied.fresh);
    summaries.push({
      source: source.source,
      status: 'ok',
      items: result.raw.length,
      skipped: result.skipped,
      fresh: applied.fresh.length,
      edits: applied.edits,
      overflow: applied.overflow,
    });
  }

  pruneSeen(state, ts);
  const manifest: NewsManifest = {
    manifest: true,
    schema: SCHEMA_VERSION,
    ts,
    sources: summaries,
    freshTotal: items.length,
    stateCorrupt: loaded.corrupt,
    tornTail: outDir !== null ? repairTornTail(outDir) : false,
    rev: deps.rev ?? null,
    durationMs: deps.now() - ts,
  };

  if (outDir !== null && statePath !== null) {
    appendRun(outDir, manifest, items);
    saveState(statePath, state);
  }
  return { manifest, items };
}

// ---------------------------------------------------------------------------
// CLI Arguments and Entrypoint
// ---------------------------------------------------------------------------

/** Parses `--out <DIR>` and `--dry-run`. */
export function parseArgs(argv: string[]): { out: string | null; dryRun: boolean } {
  let out: string | null = null;
  let dryRun = false;

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (!arg.startsWith('--')) throw new Error(`Unexpected argument "${arg}"`);
    const key = arg.slice(2);
    if (key === 'dry-run') {
      dryRun = true;
      continue;
    }
    if (key !== 'out') throw new Error(`Unknown flag "${arg}"`);
    if (out !== null) throw new Error('Flag "--out" given twice');
    const value = argv[i + 1];
    if (value === undefined || value === '' || value.startsWith('--')) throw new Error(`Missing value for "${arg}"`);
    out = value;
    i++;
  }

  if (out === null && !dryRun) throw new Error('--out is required unless --dry-run is set');
  return { out, dryRun };
}

/** 0 when every source is ok, 2 when some are, 1 when none is. */
export function exitCodeFor(manifest: NewsManifest): number {
  const ok = manifest.sources.filter((s) => s.status === 'ok').length;
  if (ok === manifest.sources.length && ok > 0) return 0;
  return ok === 0 ? 1 : 2;
}

/** Runs one poll cycle. */
export async function main(
  argv: string[] = process.argv.slice(2),
  deps: RecorderDeps = { fetchFn: fetch, now: Date.now, sources: SOURCES, rev: process.env.RECORDER_REV?.trim() || null }
): Promise<number> {
  const args = parseArgs(argv);
  const { manifest } = await runOnce(args.dryRun ? null : args.out, deps);
  const okCount = manifest.sources.filter((s) => s.status === 'ok').length;
  if (args.dryRun) console.log(JSON.stringify(manifest));
  else console.error(`news-recorder: ${manifest.freshTotal} new items, ${okCount} of ${manifest.sources.length} sources ok`);
  return exitCodeFor(manifest);
}

if (require.main === module) {
  main()
    .then((code) => process.exit(code))
    .catch((error) => {
      console.error(error instanceof Error ? error.message : String(error));
      process.exit(1);
    });
}
