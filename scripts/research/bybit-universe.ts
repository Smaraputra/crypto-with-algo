/**
 * Bybit V5 USDT linear perpetual universe fetcher and connection shard planner.
 *
 * Purpose:
 * Maintain the active list of Bybit USDT-margined linear perpetual symbols for
 * the liquidation stream recorder and partition those symbols across WebSocket
 * connections with minimal churn when symbols are added or delisted.
 *
 * API call:
 * Requests `GET /v5/market/instruments-info?category=linear&status=Trading&limit=1000`
 * from `BYBIT_REST_BASE` sequentially across pages.
 *
 * Filter rules:
 * An instrument entry is selected only when it is a plain object with
 * `contractType === 'LinearPerpetual'`, `status === 'Trading'`,
 * `quoteCoin === 'USDT'`, `settleCoin === 'USDT'`, and a string `symbol`.
 * Validated symbols matching `SYMBOL_PATTERN` are collected; selected symbols
 * failing `SYMBOL_PATTERN` are recorded under `rejected`.
 *
 * Cursor rule:
 * Bybit returns `nextPageCursor` already URL-encoded. When a non-empty cursor
 * contains only unreserved characters and `%`, it is appended unchanged;
 * otherwise it is percent-encoded with `encodeURIComponent`.
 *
 * Failure rule:
 * A failed, invalid, looping, over-limit, or empty page fetch fails the entire
 * universe refresh (`ok: false`). Partial symbol lists are never returned.
 */

export const BYBIT_REST_BASE = 'https://api.bybit.com';
export const INSTRUMENTS_LIMIT = 1000;
export const MAX_PAGES = 20;
export const REQUEST_TIMEOUT_MS = 20_000;
export const SYMBOL_PATTERN = /^[A-Z0-9]{2,30}$/;
/** A new list shorter than this share of the previous one is refused. */
export const MIN_KEPT_SHARE = 0.5;
export const SHARD_SIZE = 150;

export type FetchFn = (url: string, init: { signal: AbortSignal }) => Promise<{ status: number; text(): Promise<string> }>;

/** One response as received. `t` is our clock when the body had been read. */
export interface PageRecord {
  t: number;
  url: string;
  status: number;
  body: string;
}

export interface ParsedPage {
  symbols: string[];
  rejected: string[];
  listed: number;
  nextCursor: string;
}

export type UniverseResult =
  | { ok: true; symbols: string[]; rejected: string[]; pages: PageRecord[] }
  | { ok: false; error: string; pages: PageRecord[] };

export interface ShardPlan {
  shards: string[][];
  added: string[];
  removed: string[];
}

const SAFE_CURSOR_PATTERN = /^[A-Za-z0-9%._~-]+$/;

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function compareAsc(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

function sortUnique(items: readonly string[]): string[] {
  return Array.from(new Set(items)).sort(compareAsc);
}

/** Build the Bybit instruments-info request URL, preserving pre-encoded cursors. */
export function instrumentsUrl(cursor: string | null): string {
  const base = `${BYBIT_REST_BASE}/v5/market/instruments-info?category=linear&status=Trading&limit=${INSTRUMENTS_LIMIT}`;
  if (cursor === null || cursor === '') {
    return base;
  }
  const encoded = SAFE_CURSOR_PATTERN.test(cursor) ? cursor : encodeURIComponent(cursor);
  return `${base}&cursor=${encoded}`;
}

/** Parse and filter one Bybit instruments-info JSON response body. */
export function parseInstrumentsPage(body: string): ParsedPage | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(body);
  } catch {
    return null;
  }

  if (!isPlainObject(parsed) || parsed.retCode !== 0 || !isPlainObject(parsed.result)) {
    return null;
  }

  const { result } = parsed;
  if (!Array.isArray(result.list)) {
    return null;
  }

  if (result.nextPageCursor !== undefined && typeof result.nextPageCursor !== 'string') {
    return null;
  }

  const nextCursor = result.nextPageCursor ?? '';
  const symbols: string[] = [];
  const rejected: string[] = [];

  for (const item of result.list) {
    if (
      !isPlainObject(item) ||
      item.contractType !== 'LinearPerpetual' ||
      item.status !== 'Trading' ||
      item.quoteCoin !== 'USDT' ||
      item.settleCoin !== 'USDT' ||
      typeof item.symbol !== 'string'
    ) {
      continue;
    }

    if (SYMBOL_PATTERN.test(item.symbol)) {
      symbols.push(item.symbol);
    } else {
      rejected.push(item.symbol);
    }
  }

  return {
    symbols,
    rejected,
    listed: result.list.length,
    nextCursor,
  };
}

/** Fetch all pages of Bybit linear instruments sequentially without throwing. */
export async function fetchUniverse(fetchFn: FetchFn, now: () => number): Promise<UniverseResult> {
  const pages: PageRecord[] = [];
  const allSymbols: string[] = [];
  const allRejected: string[] = [];
  const seenCursors = new Set<string>();
  let cursor: string | null = null;

  for (;;) {
    const url = instrumentsUrl(cursor);
    let status: number;
    let body: string;

    try {
      const response = await fetchFn(url, { signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS) });
      status = response.status;
      body = await response.text();
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      return { ok: false, error: `network: ${message}`, pages };
    }

    pages.push({ t: now(), url, status, body });

    if (status !== 200) {
      return { ok: false, error: `http ${status}`, pages };
    }

    const page = parseInstrumentsPage(body);
    if (page === null) {
      return { ok: false, error: 'invalid page', pages };
    }

    for (const symbol of page.symbols) {
      allSymbols.push(symbol);
    }
    for (const symbol of page.rejected) {
      allRejected.push(symbol);
    }

    if (page.nextCursor === '') {
      break;
    }

    if (seenCursors.has(page.nextCursor)) {
      return { ok: false, error: 'repeated cursor', pages };
    }

    if (pages.length >= MAX_PAGES) {
      return { ok: false, error: 'too many pages', pages };
    }

    seenCursors.add(page.nextCursor);
    cursor = page.nextCursor;
  }

  const symbols = sortUnique(allSymbols);
  const rejected = sortUnique(allRejected);

  if (symbols.length === 0) {
    return { ok: false, error: 'empty list', pages };
  }

  return { ok: true, symbols, rejected, pages };
}

/** Validate a newly fetched universe against the previous one to guard against truncated lists. */
export function acceptUniverse(
  previous: readonly string[],
  next: readonly string[]
): { accepted: true } | { accepted: false; reason: string } {
  if (next.length === 0) {
    return { accepted: false, reason: 'empty list' };
  }

  if (previous.length > 0 && next.length < previous.length * MIN_KEPT_SHARE) {
    return {
      accepted: false,
      reason: `list shrank from ${previous.length} to ${next.length}`,
    };
  }

  return { accepted: true };
}

/** Partition symbols across shards while preserving existing shard placements. */
export function planShards(
  symbols: readonly string[],
  existing: readonly (readonly string[])[],
  maxPerShard: number = SHARD_SIZE
): ShardPlan {
  if (!Number.isInteger(maxPerShard) || maxPerShard <= 0) {
    throw new Error('maxPerShard must be a positive whole number');
  }

  const listedSet = new Set(symbols);
  const kept = new Set<string>();
  const removedSet = new Set<string>();

  const shards: string[][] = existing.map((shard) => {
    const nextShard: string[] = [];
    for (const symbol of shard) {
      if (!listedSet.has(symbol)) {
        removedSet.add(symbol);
      } else if (!kept.has(symbol)) {
        kept.add(symbol);
        nextShard.push(symbol);
      }
    }
    return nextShard;
  });

  const added = sortUnique(symbols.filter((symbol) => !kept.has(symbol)));

  for (const symbol of added) {
    const target = shards.find((shard) => shard.length < maxPerShard);
    if (target) {
      target.push(symbol);
    } else {
      shards.push([symbol]);
    }
  }

  const removed = Array.from(removedSet).sort(compareAsc);

  return { shards, added, removed };
}
