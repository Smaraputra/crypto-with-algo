/**
 * CLI, HTTP client, atomic storage, verification, and offline CSV rebuild
 * for pinned one-time public research pulls.
 */

import { createHash } from 'node:crypto';
import {
  closeSync,
  existsSync,
  fsyncSync,
  linkSync,
  mkdirSync,
  openSync,
  readdirSync,
  readFileSync,
  readSync,
  renameSync,
  statSync,
  unlinkSync,
  writeSync,
} from 'node:fs';
import { dirname, join, posix } from 'node:path';
import { gunzipSync, gzipSync } from 'node:zlib';

import {
  SOURCES,
  formatCsvRow,
  formatUtcDate,
  parseUtcDate,
  unitWindow,
  type PullSource,
  type Span,
  type StoredResponse,
} from './pinned-pull-sources';

const DAY_MS = 86_400_000;
const HOUR_MS = 3_600_000;
const MINUTE_MS = 60_000;
const REQUEST_TIMEOUT_MS = 30_000;
const MAX_RETRY_AFTER_SEC = 300;
const READ_CHUNK_BYTES = 1024 * 1024;
const ROW_FLUSH_BATCH = 512;

/**
 * The longest run of absent grid steps a monthly unit may hold, edges included. A truncated or empty
 * answer leaves one long hole, while minutes without a trade are scattered. Minutes for candles,
 * hours for dvol.
 */
export const DEFAULT_MAX_GAP_STEPS: Record<PullSource['name'], number> = { candles: 240, dvol: 12, cftc: 0, wiki: 0 };

export const RETRY_WAITS_MS = [2_000, 4_000, 8_000, 16_000, 32_000, 64_000] as const;

export const DEFAULT_RANGES: Record<PullSource['name'], { from: string; to: string }> = {
  dvol: { from: '2021-04-01', to: '2026-11-30' },
  cftc: { from: '2018-01-01', to: '2026-11-30' },
  wiki: { from: '2015-07-01', to: '2026-11-30' },
  candles: { from: '2020-01-01', to: '2026-06-30' },
};

export interface PinnedPullDeps {
  fetchFn?: typeof fetch;
  now?: () => number;
  sleep?: (ms: number) => Promise<void>;
  log?: (msg: string) => void;
}

export interface PullManifest {
  schema: 1;
  name: PullSource['name'];
  from: string;
  to: string;
  createdAt: string;
  rev: string | null;
  maxGapSteps: number;
}

function compareStrings(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

function parseRetryAfterMs(headerVal: string | null): number {
  if (headerVal === null) return 0;
  const trimmed = headerVal.trim();
  if (trimmed === '') return 0;
  const sec = Number(trimmed);
  if (!Number.isFinite(sec) || sec < 0) return 0;
  return Math.min(sec, MAX_RETRY_AFTER_SEC) * 1000;
}

/**
 * Rate-limited, retrying HTTP GET client for pinned pulls.
 */
export class PinnedPullHttpClient {
  private lastRequestStartAt: number | null = null;
  private readonly fetchFn: typeof fetch;
  private readonly now: () => number;
  private readonly sleep: (ms: number) => Promise<void>;

  constructor(
    private readonly minGapMs: number,
    deps: Pick<PinnedPullDeps, 'fetchFn' | 'now' | 'sleep'> = {}
  ) {
    this.fetchFn = deps.fetchFn ?? fetch;
    this.now = deps.now ?? (() => Date.now());
    this.sleep = deps.sleep ?? ((ms) => new Promise((resolve) => setTimeout(resolve, ms)));
  }

  async get(url: string, accept404 = false): Promise<StoredResponse> {
    if (this.lastRequestStartAt !== null) {
      const elapsed = this.now() - this.lastRequestStartAt;
      const gapWait = this.minGapMs - elapsed;
      if (gapWait > 0) {
        await this.sleep(gapWait);
      }
    }

    let lastFailure = 'unknown error';

    for (let attempt = 0; attempt <= RETRY_WAITS_MS.length; attempt++) {
      const requestedAt = this.now();
      this.lastRequestStartAt = requestedAt;

      let retryWaitMs: number | null = null;
      try {
        const res = await this.fetchFn(url, {
          method: 'GET',
          headers: { 'user-agent': 'research-pull/1.0' },
          signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
        });

        if (res.status === 200 || (accept404 && res.status === 404)) {
          const body = await res.text();
          const receivedAt = this.now();
          return {
            url,
            requestedAt,
            receivedAt,
            status: res.status,
            body,
          };
        }

        if (res.status === 429 || res.status >= 500) {
          lastFailure = `HTTP ${res.status} for ${url}`;
          if (attempt < RETRY_WAITS_MS.length) {
            const retryAfterMs = parseRetryAfterMs(res.headers.get('retry-after'));
            retryWaitMs = Math.max(RETRY_WAITS_MS[attempt], retryAfterMs, this.minGapMs);
          }
          await res.body?.cancel().catch(() => {});
        } else {
          await res.body?.cancel().catch(() => {});
          throw new Error(`HTTP ${res.status} for ${url}`);
        }
      } catch (err) {
        if (err instanceof Error && /^HTTP (?!429\b|5\d\d\b)\d+ for /.test(err.message)) {
          throw err;
        }
        lastFailure = err instanceof Error ? err.message : String(err);
        if (attempt < RETRY_WAITS_MS.length) {
          retryWaitMs = Math.max(RETRY_WAITS_MS[attempt], this.minGapMs);
        }
      }

      if (retryWaitMs !== null) {
        await this.sleep(retryWaitMs);
      }
    }

    throw new Error(`Failed after ${RETRY_WAITS_MS.length} retries: ${lastFailure}`);
  }
}

// ---------------------------------------------------------------------------
// File & Hash Helpers
// ---------------------------------------------------------------------------

/** Computes SHA-256 hex digest of a file in fixed-size chunks without loading it all into memory. */
export function sha256File(filePath: string): string {
  const hash = createHash('sha256');
  const buf = Buffer.allocUnsafe(READ_CHUNK_BYTES);
  const fd = openSync(filePath, 'r');
  try {
    while (true) {
      const n = readSync(fd, buf, 0, READ_CHUNK_BYTES, null);
      if (n === 0) break;
      hash.update(buf.subarray(0, n));
    }
  } finally {
    closeSync(fd);
  }
  return hash.digest('hex');
}

function writeAtomicLink(finalPath: string, data: Buffer): void {
  const tmpPath = `${finalPath}.${process.pid}.tmp`;
  const fd = openSync(tmpPath, 'wx', 0o600);
  try {
    let offset = 0;
    while (offset < data.length) {
      offset += writeSync(fd, data, offset, data.length - offset);
    }
    fsyncSync(fd);
  } finally {
    closeSync(fd);
  }
  try {
    linkSync(tmpPath, finalPath);
  } finally {
    if (existsSync(tmpPath)) {
      unlinkSync(tmpPath);
    }
  }
}

function writeAtomicRename(finalPath: string, content: string | Buffer): void {
  const tmpPath = `${finalPath}.${process.pid}.tmp`;
  const buf = typeof content === 'string' ? Buffer.from(content, 'utf8') : content;
  const fd = openSync(tmpPath, 'w', 0o600);
  try {
    let offset = 0;
    while (offset < buf.length) {
      offset += writeSync(fd, buf, offset, buf.length - offset);
    }
    fsyncSync(fd);
  } finally {
    closeSync(fd);
  }
  try {
    renameSync(tmpPath, finalPath);
  } catch (err) {
    if (existsSync(tmpPath)) unlinkSync(tmpPath);
    throw err;
  }
}

function walkRelativeFiles(baseDir: string, relPrefix: string, out: string[]): void {
  const targetDir = join(baseDir, relPrefix);
  if (!existsSync(targetDir)) return;
  const entries = readdirSync(targetDir, { withFileTypes: true });
  for (const entry of entries) {
    const rel = relPrefix === '' ? entry.name : posix.join(relPrefix, entry.name);
    if (entry.isDirectory()) {
      walkRelativeFiles(baseDir, rel, out);
    } else {
      out.push(rel);
    }
  }
}

/**
 * Removes the temp files an interrupted fetch left behind. One fetch at a time owns a pull folder,
 * and in a container the process id repeats, so a leftover would block its unit for good.
 */
function removeLeftoverTemps(dir: string): string[] {
  const rels = readdirSync(dir, { withFileTypes: true })
    .filter((e) => e.isFile())
    .map((e) => e.name);
  walkRelativeFiles(dir, 'raw', rels);
  walkRelativeFiles(dir, 'rows', rels);
  const temps = rels.filter((rel) => rel.endsWith('.tmp'));
  for (const rel of temps) unlinkSync(join(dir, rel));
  return temps;
}

function readStoredUnit(unitPath: string): StoredResponse[] {
  const compressed = readFileSync(unitPath);
  const text = gunzipSync(compressed).toString('utf8');
  const responses: StoredResponse[] = [];
  for (const line of text.split('\n')) {
    if (line.trim() === '') continue;
    responses.push(JSON.parse(line) as StoredResponse);
  }
  return responses;
}

function spanFromDates(from: string, to: string): Span {
  const fromMs = parseUtcDate(from);
  const toMs = parseUtcDate(to);
  if (fromMs === null || toMs === null || fromMs > toMs) {
    throw new Error(`Invalid span ${from}..${to}`);
  }
  return { fromMs, toMsExclusive: toMs + DAY_MS };
}

function isPullSourceName(name: string): name is PullSource['name'] {
  return name === 'dvol' || name === 'cftc' || name === 'wiki' || name === 'candles';
}

// ---------------------------------------------------------------------------
// CLI Parsing
// ---------------------------------------------------------------------------

type ParsedCli =
  | {
      cmd: 'fetch';
      name: PullSource['name'];
      dir: string;
      from: string;
      to: string;
      maxGapSteps: number | null;
    }
  | {
      cmd: 'verify' | 'rebuild';
      dir: string;
    };

function parseCli(argv: string[], nowMs: number): ParsedCli {
  if (argv.length === 0) {
    throw new Error('Missing command (expected fetch, verify, or rebuild)');
  }
  const cmd = argv[0];
  if (cmd !== 'fetch' && cmd !== 'verify' && cmd !== 'rebuild') {
    throw new Error(`Unknown command "${cmd}"`);
  }

  let idx = 1;
  let sourceName: PullSource['name'] | null = null;
  if (cmd === 'fetch') {
    const rawName = argv[idx];
    if (!rawName || rawName.startsWith('--') || !isPullSourceName(rawName)) {
      throw new Error(`Invalid or missing source name "${rawName ?? ''}"`);
    }
    sourceName = rawName;
    idx++;
  }

  const allowedFlags = cmd === 'fetch' ? new Set(['dir', 'from', 'to', 'max-gap-steps']) : new Set(['dir']);
  const flags = new Map<string, string>();

  while (idx < argv.length) {
    const arg = argv[idx];
    if (!arg.startsWith('--')) {
      throw new Error(`Unexpected positional argument "${arg}"`);
    }
    const key = arg.slice(2);
    if (!allowedFlags.has(key)) {
      throw new Error(`Unknown flag "${arg}"`);
    }
    if (flags.has(key)) {
      throw new Error(`Repeated flag "${arg}"`);
    }
    const val = argv[idx + 1];
    if (val === undefined || val.startsWith('--')) {
      throw new Error(`Missing value for "${arg}"`);
    }
    flags.set(key, val);
    idx += 2;
  }

  const dir = flags.get('dir');
  if (!dir) {
    throw new Error('--dir is required');
  }

  if (cmd === 'verify' || cmd === 'rebuild') {
    return { cmd, dir };
  }

  const name = sourceName!;
  const defaults = DEFAULT_RANGES[name];
  const from = flags.get('from') ?? defaults.from;
  const to = flags.get('to') ?? defaults.to;

  const fromMs = parseUtcDate(from);
  if (fromMs === null) {
    throw new Error(`Invalid --from date "${from}"`);
  }
  const toMs = parseUtcDate(to);
  if (toMs === null) {
    throw new Error(`Invalid --to date "${to}"`);
  }
  if (fromMs > toMs) {
    throw new Error(`--from (${from}) must not be after --to (${to})`);
  }

  const todayUtc = formatUtcDate(nowMs);
  if (to >= todayUtc) {
    throw new Error(`--to (${to}) must be strictly before today's UTC date (${todayUtc})`);
  }

  const rawGap = flags.get('max-gap-steps');
  if (rawGap !== undefined && !(/^\d{1,6}$/.test(rawGap) && Number(rawGap) <= 100_000)) {
    throw new Error(`--max-gap-steps must be a whole number from 0 to 100000, got "${rawGap}"`);
  }
  const maxGapSteps = rawGap === undefined ? null : Number(rawGap);

  return { cmd: 'fetch', name, dir, from, to, maxGapSteps };
}

// ---------------------------------------------------------------------------
// Series Row Derivation (Streaming Unit-by-Unit)
// ---------------------------------------------------------------------------

interface SeriesDerivationResult {
  rowCount: number;
  firstKey: number | null;
  lastKey: number | null;
  missingSteps: number;
  sha256: string;
  problems: string[];
}

function stepMsForSource(name: PullSource['name']): number {
  switch (name) {
    case 'dvol':
      return HOUR_MS;
    case 'candles':
      return MINUTE_MS;
    case 'wiki':
      return DAY_MS;
    case 'cftc':
      return 0;
  }
}

function formatEdgeKey(name: PullSource['name'], key: number): string {
  if (name === 'cftc' || name === 'wiki') {
    return formatUtcDate(key);
  }
  return new Date(key).toISOString();
}

/**
 * Streams one series unit-by-unit into a SHA-256 hasher and optionally writes a CSV file atomically.
 * Never holds more than one unit's rows in memory.
 */
function deriveSeriesCsv(
  dir: string,
  source: PullSource,
  series: string,
  span: Span,
  writeOutPath: string | null,
  maxGapSteps: number
): SeriesDerivationResult {
  const units = source.units(series, span);
  const hash = createHash('sha256');
  const stepMs = stepMsForSource(source.name);

  let rowCount = 0;
  let firstKey: number | null = null;
  let lastKey: number | null = null;
  let missingSteps = 0;
  let prevKeyForSteps: number | null = null;
  // The last key of the grid series so far, carried from unit to unit so a hole over a month end counts whole.
  let gridPrevious: number | null = null;
  let currentWikiTitle: string | null = null;
  let headerWritten = false;
  const problems: string[] = [];

  const tmpPath = writeOutPath ? `${writeOutPath}.${process.pid}.tmp` : null;
  let fd: number | null = null;

  const emitChunk = (text: string): void => {
    if (text.length === 0) return;
    const buf = Buffer.from(text, 'utf8');
    hash.update(buf);
    if (fd !== null) {
      let offset = 0;
      while (offset < buf.length) {
        offset += writeSync(fd, buf, offset, buf.length - offset);
      }
    }
  };

  try {
    if (tmpPath !== null) {
      mkdirSync(dirname(tmpPath), { recursive: true, mode: 0o700 });
      fd = openSync(tmpPath, 'w', 0o600);
    }

    for (const unit of units) {
      const unitPath = join(dir, 'raw', series, `${unit}.jsonl.gz`);
      const responses = readStoredUnit(unitPath);
      const result = source.rows(series, unit, span, responses);

      if (result.problems.length > 0) {
        problems.push(...result.problems.map((p) => `${series} ${unit}: ${p}`));
      }

      if (!headerWritten) {
        emitChunk(formatCsvRow(result.columns));
        headerWritten = true;
      }

      let chunkLines: string[] = [];
      for (let i = 0; i < result.rows.length; i++) {
        const row = result.rows[i];
        const key = result.keys[i];
        rowCount++;

        if (firstKey === null || key < firstKey) firstKey = key;
        if (lastKey === null || key > lastKey) lastKey = key;

        if (source.name === 'wiki') {
          const title = row[0];
          if (title !== currentWikiTitle) {
            currentWikiTitle = title;
            prevKeyForSteps = key;
          } else if (prevKeyForSteps !== null) {
            missingSteps += Math.max(0, Math.round((key - prevKeyForSteps) / DAY_MS) - 1);
            prevKeyForSteps = key;
          }
        }

        chunkLines.push(formatCsvRow(row));
        if (chunkLines.length >= ROW_FLUSH_BATCH) {
          emitChunk(chunkLines.join(''));
          chunkLines = [];
        }
      }
      if (chunkLines.length > 0) {
        emitChunk(chunkLines.join(''));
      }

      // Monthly units sit on a grid. A run of absent steps is measured from the last key of the previous
      // unit, so a hole over a month end counts whole, and only the span's own start and end are sentinels.
      if (source.name === 'dvol' || source.name === 'candles') {
        const { windowStart, windowEnd } = unitWindow(unit, span);
        const expected = Math.round((windowEnd - windowStart) / stepMs);
        missingSteps += Math.max(0, expected - result.rows.length);
        if (gridPrevious === null) gridPrevious = windowStart - stepMs;
        const isLastUnit = unit === units[units.length - 1];
        let longest = 0;
        let longestFrom = windowStart;
        for (const key of isLastUnit ? [...result.keys, windowEnd] : result.keys) {
          const absent = Math.round((key - gridPrevious) / stepMs) - 1;
          if (absent > longest) {
            longest = absent;
            longestFrom = gridPrevious + stepMs;
          }
          gridPrevious = key;
        }
        if (longest > maxGapSteps) {
          const startUnit = new Date(longestFrom).toISOString().slice(0, 7);
          const touched = units.filter((u) => u >= startUnit && u <= unit);
          const files =
            touched.length <= 1
              ? `raw/${series}/${unit}.jsonl.gz`
              : `raw/${series}/${touched[0]}.jsonl.gz to raw/${series}/${unit}.jsonl.gz`;
          problems.push(
            `${series} ${unit}: ${longest} steps absent in a row from ${new Date(longestFrom).toISOString()}, ` +
              `over the allowed ${maxGapSteps}. Delete ${files} to fetch it again.`
          );
        }
      }
    }

    if (fd !== null) {
      fsyncSync(fd);
      closeSync(fd);
      fd = null;
    }

    if (problems.length > 0) {
      if (tmpPath && existsSync(tmpPath)) unlinkSync(tmpPath);
      return { rowCount, firstKey, lastKey, missingSteps, sha256: '', problems };
    }

    if (tmpPath && writeOutPath) {
      renameSync(tmpPath, writeOutPath);
    }

    return {
      rowCount,
      firstKey,
      lastKey,
      missingSteps,
      sha256: hash.digest('hex'),
      problems: [],
    };
  } catch (err) {
    if (fd !== null) {
      closeSync(fd);
      fd = null;
    }
    if (tmpPath && existsSync(tmpPath)) {
      unlinkSync(tmpPath);
    }
    throw err;
  }
}

// ---------------------------------------------------------------------------
// Commands: fetch, verify, rebuild
// ---------------------------------------------------------------------------

function manifestText(manifest: PullManifest): string {
  return JSON.stringify(manifest, null, 2) + '\n';
}

function readAndValidateManifest(dir: string): PullManifest {
  const manifestPath = join(dir, 'pull.json');
  const raw = readFileSync(manifestPath, 'utf8');
  const parsed = JSON.parse(raw) as Partial<PullManifest>;
  if (
    typeof parsed !== 'object' ||
    parsed === null ||
    parsed.schema !== 1 ||
    typeof parsed.name !== 'string' ||
    !isPullSourceName(parsed.name) ||
    typeof parsed.from !== 'string' ||
    typeof parsed.to !== 'string' ||
    parseUtcDate(parsed.from) === null ||
    parseUtcDate(parsed.to) === null ||
    parsed.from > parsed.to ||
    typeof parsed.maxGapSteps !== 'number'
  ) {
    throw new Error('Invalid pull.json manifest');
  }
  return parsed as PullManifest;
}

async function runFetch(
  args: Extract<ParsedCli, { cmd: 'fetch' }>,
  deps: Required<PinnedPullDeps>
): Promise<number> {
  const { name, dir, from, to } = args;
  const source = SOURCES[name];
  const span = spanFromDates(from, to);

  mkdirSync(dir, { recursive: true, mode: 0o700 });
  for (const rel of removeLeftoverTemps(dir)) deps.log(`removed leftover ${rel}`);

  const manifestPath = join(dir, 'pull.json');
  if (existsSync(manifestPath)) {
    let existing: PullManifest;
    try {
      existing = readAndValidateManifest(dir);
    } catch (err) {
      deps.log(err instanceof Error ? err.message : String(err));
      return 64;
    }
    if (existing.name !== name || existing.from !== from || existing.to !== to) {
      deps.log(
        `pull.json mismatch: existing (${existing.name} ${existing.from}..${existing.to}) != requested (${name} ${from}..${to})`
      );
      return 64;
    }
    const currentRev = process.env.RECORDER_REV?.trim() || null;
    if (currentRev !== (existing.rev ?? null)) {
      deps.log(
        `code revision mismatch: pull.json was written by ${existing.rev ?? 'no revision'}, this run is ${currentRev ?? 'no revision'}. ` +
          `A pull is fetched and derived by one revision, so start a new folder or run the original revision.`
      );
      return 64;
    }
    if (args.maxGapSteps !== null && args.maxGapSteps !== existing.maxGapSteps) {
      deps.log(`max gap steps changed from ${existing.maxGapSteps} to ${args.maxGapSteps}`);
      writeAtomicRename(manifestPath, manifestText({ ...existing, maxGapSteps: args.maxGapSteps }));
    }
  } else {
    const stray: string[] = [];
    walkRelativeFiles(dir, 'raw', stray);
    if (stray.length > 0) {
      deps.log(`raw files without pull.json (their span is unknown): ${stray[0]}`);
      return 64;
    }
    const rev = process.env.RECORDER_REV?.trim() || null;
    const manifest: PullManifest = {
      schema: 1,
      name,
      from,
      to,
      createdAt: new Date(deps.now()).toISOString(),
      rev,
      maxGapSteps: args.maxGapSteps ?? DEFAULT_MAX_GAP_STEPS[name],
    };
    writeAtomicLink(manifestPath, Buffer.from(manifestText(manifest), 'utf8'));
  }

  // From here the folder changes, so an earlier list of hashes no longer vouches for it.
  const shaPath = join(dir, 'SHA256SUMS');
  if (existsSync(shaPath)) unlinkSync(shaPath);
  const { maxGapSteps } = readAndValidateManifest(dir);

  const client = new PinnedPullHttpClient(source.minGapMs, {
    fetchFn: deps.fetchFn,
    now: deps.now,
    sleep: deps.sleep,
  });

  let anyUnitFailed = false;

  for (const series of source.series) {
    const units = source.units(series, span);
    const seriesRawDir = join(dir, 'raw', series);
    mkdirSync(seriesRawDir, { recursive: true, mode: 0o700 });

    for (const unit of units) {
      const unitPath = join(seriesRawDir, `${unit}.jsonl.gz`);
      if (existsSync(unitPath)) {
        continue;
      }

      try {
        const responses = await source.fetchUnit(series, unit, span, (url, accept404) =>
          client.get(url, accept404)
        );
        const ndjson = responses.map((r) => JSON.stringify(r)).join('\n') + '\n';
        const compressed = gzipSync(Buffer.from(ndjson, 'utf8'));
        writeAtomicLink(unitPath, compressed);
      } catch (err) {
        anyUnitFailed = true;
        deps.log(`failed unit ${series}/${unit}: ${err instanceof Error ? err.message : String(err)}`);
      }
    }
  }

  if (anyUnitFailed) {
    return 2;
  }

  const summaryLines: string[] = [];
  for (const series of source.series) {
    const csvPath = join(dir, 'rows', `${series}.csv`);
    let derived: SeriesDerivationResult;
    try {
      derived = deriveSeriesCsv(dir, source, series, span, csvPath, maxGapSteps);
    } catch (err) {
      deps.log(`error building rows for ${series}: ${err instanceof Error ? err.message : String(err)}`);
      return 1;
    }

    if (derived.problems.length > 0) {
      for (const p of derived.problems) {
        deps.log(p);
      }
      return 1;
    }

    const firstLabel = derived.firstKey !== null ? formatEdgeKey(source.name, derived.firstKey) : 'none';
    const lastLabel = derived.lastKey !== null ? formatEdgeKey(source.name, derived.lastKey) : 'none';
    summaryLines.push(
      `series ${series}: ${derived.rowCount} rows, ${firstLabel} to ${lastLabel}, ${derived.missingSteps} missing steps`
    );
  }

  const relFiles: string[] = [];
  if (existsSync(manifestPath)) relFiles.push('pull.json');
  walkRelativeFiles(dir, 'raw', relFiles);
  walkRelativeFiles(dir, 'rows', relFiles);
  relFiles.sort(compareStrings);

  const sumLines = relFiles.map((rel) => `${sha256File(join(dir, rel))}  ${rel}\n`).join('');
  writeAtomicRename(shaPath, sumLines);

  for (const line of summaryLines) {
    deps.log(line);
  }
  return 0;
}

function runVerify(dir: string, log: (msg: string) => void): number {
  const shaPath = join(dir, 'SHA256SUMS');
  if (!existsSync(shaPath)) {
    log('missing SHA256SUMS');
    return 1;
  }

  const rawText = readFileSync(shaPath, 'utf8');
  const lines = rawText.split('\n');
  if (lines.length > 0 && lines[lines.length - 1] === '') {
    lines.pop();
  }

  const problems: string[] = [];
  if (lines.length === 0) {
    problems.push('empty SHA256SUMS');
  }

  const listed = new Map<string, string>();
  for (const line of lines) {
    const match = /^([0-9a-f]{64})  (.+)$/.exec(line);
    if (!match) {
      problems.push(`malformed SHA256SUMS line: ${line}`);
      continue;
    }
    const [, expectedHash, relPath] = match;
    if (
      relPath.startsWith('/') ||
      relPath.includes('\\') ||
      relPath.split('/').includes('..') ||
      !(relPath === 'pull.json' || relPath.startsWith('raw/') || relPath.startsWith('rows/'))
    ) {
      problems.push(`invalid listed path: ${relPath}`);
      continue;
    }
    if (listed.has(relPath)) {
      problems.push(`duplicate listed path: ${relPath}`);
      continue;
    }
    listed.set(relPath, expectedHash);
  }

  for (const [relPath, expectedHash] of listed) {
    const fullPath = join(dir, relPath);
    if (!existsSync(fullPath)) {
      problems.push(`missing file: ${relPath}`);
      continue;
    }
    const st = statSync(fullPath);
    if (!st.isFile()) {
      problems.push(`not a regular file: ${relPath}`);
      continue;
    }
    const actualHash = sha256File(fullPath);
    if (actualHash !== expectedHash) {
      problems.push(`hash mismatch: ${relPath}`);
    }
  }

  // The whole folder counts: a leftover temp or any other file beside the hashed set is a problem.
  const onDisk: string[] = [];
  walkRelativeFiles(dir, '', onDisk);

  for (const relPath of onDisk) {
    if (relPath !== 'SHA256SUMS' && !listed.has(relPath)) {
      problems.push(`unlisted file: ${relPath}`);
    }
  }

  if (!listed.has('pull.json') && !existsSync(join(dir, 'pull.json'))) {
    problems.push('missing file: pull.json');
  }

  for (const p of problems) {
    log(p);
  }
  return problems.length === 0 ? 0 : 1;
}

function runRebuild(dir: string, log: (msg: string) => void): number {
  if (runVerify(dir, log) !== 0) {
    return 1;
  }

  let manifest: PullManifest;
  try {
    manifest = readAndValidateManifest(dir);
  } catch (err) {
    log(err instanceof Error ? err.message : String(err));
    return 1;
  }

  const source = SOURCES[manifest.name];
  const span = spanFromDates(manifest.from, manifest.to);

  const expectedRaw = new Set<string>();
  const expectedRows = new Set<string>();
  for (const series of source.series) {
    expectedRows.add(posix.join('rows', `${series}.csv`));
    for (const unit of source.units(series, span)) {
      expectedRaw.add(posix.join('raw', series, `${unit}.jsonl.gz`));
    }
  }

  const actualRaw: string[] = [];
  walkRelativeFiles(dir, 'raw', actualRaw);
  const actualRawSet = new Set(actualRaw);

  const actualRows: string[] = [];
  walkRelativeFiles(dir, 'rows', actualRows);
  const actualRowsSet = new Set(actualRows);

  let failed = false;

  for (const exp of expectedRaw) {
    if (!actualRawSet.has(exp)) {
      log(`missing expected raw unit: ${exp}`);
      failed = true;
    }
  }
  for (const act of actualRaw) {
    if (!expectedRaw.has(act)) {
      log(`unexpected raw file: ${act}`);
      failed = true;
    }
  }
  for (const exp of expectedRows) {
    if (!actualRowsSet.has(exp)) {
      log(`missing expected rows file: ${exp}`);
      failed = true;
    }
  }
  for (const act of actualRows) {
    if (!expectedRows.has(act)) {
      log(`unexpected rows file: ${act}`);
      failed = true;
    }
  }

  if (failed) {
    return 1;
  }

  for (const series of source.series) {
    let derived: SeriesDerivationResult;
    try {
      derived = deriveSeriesCsv(dir, source, series, span, null, manifest.maxGapSteps);
    } catch (err) {
      log(`error rebuilding ${series}: ${err instanceof Error ? err.message : String(err)}`);
      failed = true;
      continue;
    }

    if (derived.problems.length > 0) {
      for (const p of derived.problems) {
        log(p);
      }
      failed = true;
      continue;
    }

    const storedHash = sha256File(join(dir, 'rows', `${series}.csv`));
    if (derived.sha256 === storedHash) {
      log(`series ${series}: ${derived.rowCount} rows, identical`);
    } else {
      log(`series ${series}: ${derived.rowCount} rows, DIFFERENT`);
      failed = true;
    }
  }

  return failed ? 1 : 0;
}

/**
 * CLI entrypoint for pinned research pulls.
 */
export async function main(argv: string[] = process.argv.slice(2), deps: PinnedPullDeps = {}): Promise<number> {
  const resolved: Required<PinnedPullDeps> = {
    fetchFn: deps.fetchFn ?? fetch,
    now: deps.now ?? (() => Date.now()),
    sleep: deps.sleep ?? ((ms) => new Promise((resolve) => setTimeout(resolve, ms))),
    log: deps.log ?? ((msg) => console.log(msg)),
  };

  let parsed: ParsedCli;
  try {
    parsed = parseCli(argv, resolved.now());
  } catch (err) {
    resolved.log(err instanceof Error ? err.message : String(err));
    return 64;
  }

  if (parsed.cmd === 'fetch') {
    return runFetch(parsed, resolved);
  }
  if (parsed.cmd === 'verify') {
    return runVerify(parsed.dir, resolved.log);
  }
  return runRebuild(parsed.dir, resolved.log);
}

if (require.main === module) {
  main()
    .then((code) => process.exit(code))
    .catch((error) => {
      console.error(error instanceof Error ? error.message : String(error));
      process.exit(1);
    });
}
