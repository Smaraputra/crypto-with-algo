// @vitest-environment node
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { Writable } from 'node:stream';
import zlib from 'node:zlib';

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  DEFAULT_SINK_CONFIG,
  HourlyGzipSink,
  hourFilePath,
  partFilePath,
  STREAM_NAME,
  type SinkConfig,
  type SinkDeps,
  type SinkGap,
} from './stream-sink';

const H12 = Date.UTC(2026, 10, 11, 12, 0, 0);
const HOUR = 3_600_000;
const GB = 1024 ** 3;

let dir: string;
let now: number;
let gaps: SinkGap[];
let logs: string[];

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), 'stream-sink-'));
  now = H12 + 5_000;
  gaps = [];
  logs = [];
});

afterEach(() => {
  fs.rmSync(dir, { recursive: true, force: true });
});

function sink(config: Partial<SinkConfig> = {}, d = dir, extra: Partial<SinkDeps> = {}): HourlyGzipSink {
  return new HourlyGzipSink({
    dir: d,
    now: () => now,
    log: (e) => logs.push(e),
    onGap: (g) => gaps.push(g),
    // The real disk is not what these tests are about.
    config: { minFreeBytes: 0, liveFileWindowMs: 0, ...config },
    // The second look at a claim of another host does not wait for a real minute.
    sleep: async () => undefined,
    ...extra,
  });
}

/** A file that writes half of what it is given and then fails, like a disk that fills mid-write. */
class FailingFile extends Writable {
  private writes = 0;

  constructor(
    private readonly file: string,
    private readonly okWrites = 0
  ) {
    super();
    fs.writeFileSync(file, '');
  }

  override _write(chunk: Buffer, _enc: BufferEncoding, cb: (err?: Error | null) => void): void {
    if (this.writes++ < this.okWrites) {
      fs.appendFileSync(this.file, chunk);
      cb();
      return;
    }
    fs.appendFileSync(this.file, chunk.subarray(0, Math.max(1, Math.floor(chunk.length / 2))));
    cb(Object.assign(new Error('ENOSPC: no space left on device'), { code: 'ENOSPC' }));
  }
}

const failing = (okWrites = 0) => ({ openFile: (f: string) => new FailingFile(f, okWrites) });

const names = (day = '2026-11-11') => fs.readdirSync(path.join(dir, day)).sort();

function readRows(file: string): Array<Record<string, unknown>> {
  return zlib
    .gunzipSync(fs.readFileSync(file))
    .toString('utf8')
    .split('\n')
    .filter(Boolean)
    .map((l) => JSON.parse(l) as Record<string, unknown>);
}

async function until(check: () => boolean, ms = 2_000): Promise<void> {
  const end = Date.now() + ms;
  while (!check()) {
    if (Date.now() > end) throw new Error('timed out waiting');
    await new Promise((r) => setTimeout(r, 5));
  }
}

const file = (name: string, hour: number) => hourFilePath(dir, name, hour);

describe('HourlyGzipSink stream name validation', () => {
  it.each(['', 'A', 'a_b', 'a/b', '../x', '-a'])('write throws for invalid stream name %j and creates no file or folder', (bad) => {
    const s = sink();
    expect(() => s.write(bad, H12, { n: 1 })).toThrow(`invalid stream name: ${bad}`);
    expect(fs.readdirSync(dir)).toEqual([]);
    expect(STREAM_NAME.test(bad)).toBe(false);
  });
});

describe('HourlyGzipSink files', () => {
  it('names files by UTC date and hour', () => {
    expect(file('bybit-liquidation', H12)).toBe(path.join(dir, '2026-11-11', 'bybit-liquidation-12.jsonl.gz'));
    expect(file('x-100ms', H12)).toBe(path.join(dir, '2026-11-11', 'x-100ms-12.jsonl.gz'));
    expect(file('binance-burst', H12 + 13 * HOUR)).toBe(path.join(dir, '2026-11-12', 'binance-burst-01.jsonl.gz'));
  });

  it('writes to a .tmp file while open and renames it on close, rows intact', async () => {
    const s = sink();
    expect(s.write('lighter-1s', H12 + 1_000, { t: H12 + 1_000, coin: 'BTC', bid: 1.5, ok: true })).toBe(true);
    expect(s.write('lighter-1s', H12 + 2_000, { t: H12 + 2_000, coin: 'BTC', bid: null, ok: false })).toBe(true);
    await until(() => fs.existsSync(path.join(dir, '2026-11-11')) && names().some((n) => n.endsWith('.tmp')));
    expect(fs.existsSync(file('lighter-1s', H12))).toBe(false);

    await s.closeAll();
    expect(names()).toEqual(['lighter-1s-12.jsonl.gz']);
    expect(readRows(file('lighter-1s', H12))).toEqual([
      { t: H12 + 1_000, coin: 'BTC', bid: 1.5, ok: true },
      { t: H12 + 2_000, coin: 'BTC', bid: null, ok: false },
    ]);
    expect(s.accepted).toBe(2);
  });

  it('keeps one file per stream and hour, including multi-part and digit-hyphen streams', async () => {
    const s = sink();
    s.write('bybit-liquidation', H12, { n: 1 });
    s.write('x-100ms', H12, { n: 2 });
    s.write('lighter-1s', H12, { n: 3 });
    s.write('binance-1s', H12, { n: 4 });
    s.write('lighter-trades', H12, { n: 5 });
    await s.closeAll();
    expect(names()).toEqual([
      'binance-1s-12.jsonl.gz',
      'bybit-liquidation-12.jsonl.gz',
      'lighter-1s-12.jsonl.gz',
      'lighter-trades-12.jsonl.gz',
      'x-100ms-12.jsonl.gz',
    ]);
    expect(readRows(path.join(dir, '2026-11-11', 'bybit-liquidation-12.jsonl.gz'))).toEqual([{ n: 1 }]);
    expect(readRows(path.join(dir, '2026-11-11', 'x-100ms-12.jsonl.gz'))).toEqual([{ n: 2 }]);
  });

  it('rotates when the hour closes, after the grace, and starts the next hour file', async () => {
    const s = sink({ lateGraceMs: 10_000 });
    s.write('lighter-1s', H12 + HOUR - 1_000, { n: 1 });
    // Hour 12 ended, but a row stamped inside it that is produced late still lands there.
    now = H12 + HOUR + 50;
    expect(s.write('lighter-1s', H12 + HOUR - 100, { n: 2 })).toBe(true);
    s.write('lighter-1s', H12 + HOUR, { n: 3 });
    s.tick(now);
    expect(fs.existsSync(file('lighter-1s', H12))).toBe(false);

    now = H12 + HOUR + 10_000;
    s.tick(now);
    await until(() => fs.existsSync(file('lighter-1s', H12)));
    expect(readRows(file('lighter-1s', H12))).toEqual([{ n: 1 }, { n: 2 }]);

    // Past the grace, a row for the published hour goes to a new part: nothing is dropped or overwritten.
    expect(s.write('lighter-1s', H12 + HOUR - 50, { n: 4 })).toBe(true);

    await s.closeAll();
    expect(readRows(file('lighter-1s', H12 + HOUR))).toEqual([{ n: 3 }]);
    expect(readRows(file('lighter-1s', H12))).toEqual([{ n: 1 }, { n: 2 }]);
    expect(readRows(partFilePath(file('lighter-1s', H12), 2))).toEqual([{ n: 4 }]);
  });

  it('writes a restart inside the same hour as its own part file and leaves the first untouched', async () => {
    const first = sink();
    first.write('lighter-1s', H12 + 1_000, { n: 1 });
    first.write('lighter-1s', H12 + 2_000, { n: 2 });
    await first.closeAll();
    const before = fs.readFileSync(file('lighter-1s', H12));

    now += 1_000;
    const second = sink();
    second.write('lighter-1s', H12 + 9_000, { n: 3 });
    await second.closeAll();
    now += 1_000;
    const third = sink();
    third.write('lighter-1s', H12 + 9_500, { n: 4 });
    await third.closeAll();

    expect(names()).toEqual(['lighter-1s-12.jsonl.gz', 'lighter-1s-12.part2.jsonl.gz', 'lighter-1s-12.part3.jsonl.gz']);
    expect(fs.readFileSync(file('lighter-1s', H12)).equals(before)).toBe(true);
    expect(readRows(file('lighter-1s', H12))).toEqual([{ n: 1 }, { n: 2 }]);
    expect(readRows(partFilePath(file('lighter-1s', H12), 2))).toEqual([{ n: 3 }]);
    expect(readRows(partFilePath(file('lighter-1s', H12), 3))).toEqual([{ n: 4 }]);
  });

  it('sync-flushes the open gzip stream so a crash loses seconds, not the hour', async () => {
    const s = sink({ flushEveryMs: 1_000 });
    s.write('lighter-1s', H12, { n: 1 });
    now += 1_000;
    s.tick(now);
    const tmp = () => path.join(dir, '2026-11-11', names().find((n) => n.endsWith('.tmp')) ?? 'none');
    await until(() => fs.existsSync(tmp()) && fs.statSync(tmp()).size > 10);
    // A truncated gzip stream still yields the flushed rows.
    const partial = zlib.gunzipSync(fs.readFileSync(tmp()), { finishFlush: zlib.constants.Z_SYNC_FLUSH }).toString('utf8');
    expect(partial.trim()).toBe('{"n":1}');
    await s.closeAll();
  });

  it('renames .tmp files a crashed process left behind, in every dated folder', async () => {
    const old = path.join(dir, '2026-09-01');
    const day = path.join(dir, '2026-11-11');
    fs.mkdirSync(old, { recursive: true });
    fs.mkdirSync(day, { recursive: true });
    fs.writeFileSync(path.join(old, 'lighter-1s-03.jsonl.gz.1700.tmp'), 'partial');
    fs.writeFileSync(path.join(day, 'lighter-1s-11.jsonl.gz.1800.tmp'), 'partial');
    fs.writeFileSync(path.join(day, 'lighter-1s-09.jsonl.gz.merge'), 'old merge leftover');
    fs.writeFileSync(path.join(day, 'lighter-1s-10.jsonl.gz'), 'fine');
    fs.writeFileSync(path.join(dir, 'not-a-day.tmp'), 'ignored');
    const recovered = await sink().recoverStale();
    expect(recovered).toHaveLength(3);
    expect(fs.readdirSync(old)).toEqual([`lighter-1s-03.jsonl.gz.1700.crashed-${now}`]);
    expect(fs.readdirSync(day).sort()).toEqual(
      [
        'lighter-1s-10.jsonl.gz',
        `lighter-1s-11.jsonl.gz.1800.crashed-${now}`,
        `lighter-1s-09.jsonl.gz.crashed-${now}`,
      ].sort()
    );
    expect(fs.existsSync(path.join(dir, 'not-a-day.tmp'))).toBe(true);
  });

  it('does not collide with a leftover tmp file from a crashed process', async () => {
    const first = sink({}, dir);
    first.write('lighter-1s', H12, { n: 1 });
    await until(() => fs.existsSync(path.join(dir, '2026-11-11')) && names().some((n) => n.endsWith('.tmp')));
    // The first process "crashes": no close. A later process starts, one second on.
    now += 1_000;
    const crashedTmp = names().find((n) => n.endsWith('.tmp')) as string;
    const second = sink();
    second.write('lighter-1s', H12 + 1_000, { n: 2 });
    await second.closeAll();
    expect(names()).toContain(crashedTmp);
    expect(readRows(file('lighter-1s', H12))).toEqual([{ n: 2 }]);
    await first.closeAll();
  });
});

describe('HourlyGzipSink backpressure', () => {
  it('drops rows past maxBufferBytes for one stream, keeps other streams, and logs one gap when it clears', async () => {
    const s = sink({ maxBufferBytes: 50 });
    const bigRow = { n: 1, pad: 'x'.repeat(60) };
    expect(s.write('x-100ms', H12, bigRow)).toBe(true);
    // The first row is still buffered in pending / gzip, exceeding maxBufferBytes.
    expect(s.write('x-100ms', H12 + 100, { n: 2 })).toBe(false);
    expect(s.write('x-100ms', H12 + 200, { n: 3 })).toBe(false);
    // Another stream has its own buffer and is unaffected.
    expect(s.write('lighter-1s', H12, { n: 4 })).toBe(true);
    expect(s.write('lighter-1s', H12 + 1_000, { n: 6 })).toBe(true);
    expect(s.dropped).toBe(2);
    expect(gaps).toEqual([]);

    now += 1_000;
    s.tick(now);
    await new Promise((r) => setTimeout(r, 50));
    expect(s.write('x-100ms', H12 + 3_000, { n: 5 })).toBe(true);
    expect(gaps).toEqual([{ reason: 'backpressure', from: H12 + 100, to: H12 + 6_000, stream: 'x-100ms' }]);
    expect(gaps[0]).not.toHaveProperty('file');
    expect(gaps[0]).not.toHaveProperty('venue');
    expect(gaps[0]).not.toHaveProperty('coin');
    await s.closeAll();
    expect(readRows(file('x-100ms', H12))).toEqual([bigRow, { n: 5 }]);
    expect(readRows(file('lighter-1s', H12))).toEqual([{ n: 4 }, { n: 6 }]);
  });

  it('drops every row past maxBufferBytes and reports the backpressure gap on closeAll', async () => {
    const s = sink({ maxBufferBytes: 1 });
    expect(s.write('binance-1s', H12, { n: 1 })).toBe(true);
    expect(s.write('binance-1s', H12, { n: 2 })).toBe(false);
    await s.closeAll();
    expect(gaps).toHaveLength(1);
    expect(gaps[0]).toMatchObject({ reason: 'backpressure', stream: 'binance-1s' });
    expect(gaps[0]).not.toHaveProperty('file');
    expect(gaps[0]).not.toHaveProperty('venue');
    expect(gaps[0]).not.toHaveProperty('coin');
  });

  it('survives an unwritable folder by dropping rows', async () => {
    const blocker = path.join(dir, 'a-file');
    fs.writeFileSync(blocker, 'x');
    const s = sink({}, path.join(blocker, 'sub'));
    expect(s.write('lighter-1s', H12, { n: 1 })).toBe(false);
    expect(s.dropped).toBe(1);
    expect(logs).toContain('sink-error');
    await expect(s.closeAll()).resolves.toBeUndefined();
  });
});

describe('HourlyGzipSink line files and heartbeat', () => {
  it('appends lines to named jsonl files in order and never gzips them', async () => {
    const s = sink();
    const a = { t: 1, reason: 'disconnect', from: 0, to: 1 };
    const b = { t: 2, symbols: ['BTC', 'ETH'] };
    const c = { t: 3, reason: 'reconnect', from: 1, to: 3 };
    s.appendLine('gaps.jsonl', a);
    s.appendLine('universe.jsonl', b);
    s.appendLine('gaps.jsonl', c);
    await s.closeAll();

    const gapLines = fs.readFileSync(path.join(dir, 'gaps.jsonl'), 'utf8').trim().split('\n');
    const universeLines = fs.readFileSync(path.join(dir, 'universe.jsonl'), 'utf8').trim().split('\n');
    expect(gapLines.map((l) => JSON.parse(l))).toEqual([a, c]);
    expect(universeLines.map((l) => JSON.parse(l))).toEqual([b]);
  });

  it.each(['x.json', '../a.jsonl', 'A.jsonl'])('appendLine throws for invalid file name %j', (bad) => {
    const s = sink();
    expect(() => s.appendLine(bad, { ok: true })).toThrow(`invalid line file name: ${bad}`);
  });

  it('rewrites heartbeat.json atomically and reads it back', async () => {
    const s = sink();
    expect(await s.readHeartbeat()).toBeNull();
    const beat = {
      t: H12,
      markets: 2,
      rowsLastMinute: 120,
      lastGap: null,
      droppedRows: 0,
      diskFloor: false,
      freeGb: 42.5,
      stopped: false,
    };
    const nextBeat = { ...beat, t: H12 + 60_000, rowsLastMinute: 130 };
    s.writeHeartbeat(beat);
    s.writeHeartbeat(nextBeat);
    await s.closeAll();
    expect(await s.readHeartbeat<typeof beat>()).toMatchObject({ t: H12 + 60_000, rowsLastMinute: 130 });
    expect(fs.readdirSync(dir)).toEqual(['heartbeat.json']);
  });

  it('ends a torn last line before it appends', async () => {
    fs.writeFileSync(path.join(dir, 'gaps.jsonl'), '{"a":1}\n{"b":');
    const s = sink();
    s.appendLine('gaps.jsonl', { c: 3 });
    s.appendLine('gaps.jsonl', { d: 4 });
    await s.closeAll();
    expect(fs.readFileSync(path.join(dir, 'gaps.jsonl'), 'utf8')).toBe('{"a":1}\n{"b":\n{"c":3}\n{"d":4}\n');
  });

  it('reports a line that cannot be written', async () => {
    fs.mkdirSync(path.join(dir, 'gaps.jsonl'));
    const lost: [string, object][] = [];
    const s = sink({}, dir, { onLineError: (name, row) => lost.push([name, row]) });
    s.appendLine('gaps.jsonl', { from: 5 });
    await s.closeAll();
    expect(lost).toEqual([['gaps.jsonl', { from: 5 }]]);
    expect(logs).toContain('line-write-error');
  });

  it('builds a heartbeat given as a function only after the lines queued before it', async () => {
    const s = sink();
    s.appendLine('gaps.jsonl', { from: 5 });
    s.writeHeartbeat(() => ({ t: fs.existsSync(path.join(dir, 'gaps.jsonl')) ? 1 : 0 }));
    await s.closeAll();
    expect(await s.readHeartbeat()).toEqual({ t: 1 });
  });

  it('readHeartbeat returns null for a missing file, invalid JSON, and {"t":"x"}', async () => {
    const s = sink();
    expect(await s.readHeartbeat()).toBeNull();

    fs.writeFileSync(path.join(dir, 'heartbeat.json'), '{not json');
    expect(await s.readHeartbeat()).toBeNull();

    fs.writeFileSync(path.join(dir, 'heartbeat.json'), '{"t":"x"}');
    expect(await s.readHeartbeat()).toBeNull();
  });
});

describe('HourlyGzipSink write errors', () => {
  const failedFiles = (day = '2026-11-11') => names(day).filter((n) => n.includes('.failed-'));

  it('A: an error during the close flush publishes nothing and closeAll resolves', async () => {
    const s = sink({}, dir, failing());
    s.write('lighter-1s', H12 + 1_000, { n: 1 });
    s.write('lighter-1s', H12 + 2_000, { n: 2 });
    now += 60_000;
    await s.closeAll();
    expect(names().filter((n) => n.endsWith('.jsonl.gz'))).toEqual([]);
    expect(failedFiles()).toHaveLength(1);
    expect(names().some((n) => n.endsWith('.tmp'))).toBe(false);
    // None of the stream's rows are published, so the gap runs from its first row to the close.
    expect(gaps).toEqual([
      {
        reason: 'write-error',
        from: H12 + 1_000,
        to: H12 + 65_000,
        stream: 'lighter-1s',
        file: `2026-11-11/lighter-1s-12.jsonl.gz.failed-${H12 + 65_000}`,
      },
    ]);
    expect(fs.existsSync(path.join(dir, gaps[0].file as string))).toBe(true);
    expect(logs).toContain('sink-error');
    expect(logs).toContain('stream-failed');
    // The file really is a truncated gzip stream: it must not have been given the final name.
    expect(() => zlib.gunzipSync(fs.readFileSync(path.join(dir, '2026-11-11', failedFiles()[0])))).toThrow();
  });

  it('B: a failed second run in the same hour leaves the good first file byte for byte', async () => {
    const good = sink();
    good.write('lighter-1s', H12 + 1_000, { n: 1 });
    await good.closeAll();
    const before = fs.readFileSync(file('lighter-1s', H12));

    now += 1_000;
    const bad = sink({}, dir, failing());
    bad.write('lighter-1s', H12 + 5_000, { n: 2 });
    await bad.closeAll();

    expect(fs.readFileSync(file('lighter-1s', H12)).equals(before)).toBe(true);
    expect(readRows(file('lighter-1s', H12))).toEqual([{ n: 1 }]);
    expect(names().filter((n) => n.includes('.part'))).toEqual([]);
    expect(failedFiles()).toHaveLength(1);
    expect(gaps.map((g) => g.reason)).toEqual(['write-error']);
  });

  it('C: an error mid-hour does not hang closeAll, drops later rows and reports the span', async () => {
    const s = sink({ pushEveryMs: 0 }, dir, failing());
    s.write('lighter-1s', H12 + 1_000, { n: 1 });
    now += 20_000;
    // The tick pushes the batch into gzip and sync-flushes it: the first file write fails now.
    s.tick(now);
    await until(() => !s.write('lighter-1s', H12 + 21_000, { n: 2 }));
    expect(s.dropped).toBeGreaterThanOrEqual(1);
    expect(logs).toContain('sink-error');

    now += 3_600_000;
    await s.closeAll();
    expect(names().filter((n) => n.endsWith('.jsonl.gz'))).toEqual([]);
    expect(failedFiles()).toHaveLength(1);
    // The failure came 20 s in, but the rows from the first one (1 s in) are all unpublished.
    // A second span covers the rows refused while the stream waited to reopen.
    expect(gaps).toEqual([
      expect.objectContaining({ reason: 'write-error', from: H12 + 1_000, to: H12 + 25_000, stream: 'lighter-1s' }),
      { reason: 'write-error', from: H12 + 25_000, to: H12 + 25_000 + 3_600_000, stream: 'lighter-1s' },
    ]);
    expect(gaps[0]).not.toHaveProperty('venue');
    expect(gaps[0]).not.toHaveProperty('coin');
  });

  it('C: also resolves when the hour rolls over by itself', async () => {
    const s = sink({ pushEveryMs: 0, lateGraceMs: 0 }, dir, failing());
    s.write('binance-1s', H12 + 1_000, { n: 1 });
    s.tick(now + 1_000);
    await until(() => !s.write('binance-1s', H12 + 2_000, { n: 2 }));
    now = H12 + HOUR + 1;
    s.tick(now);
    await until(() => gaps.length > 0);
    expect(gaps[0]).toMatchObject({ reason: 'write-error', stream: 'binance-1s' });
    expect(gaps[0]).not.toHaveProperty('venue');
    await s.closeAll();
  });

  it('survives an open that throws', async () => {
    const s = sink({}, dir, {
      openFile: () => {
        throw new Error('EACCES');
      },
    });
    expect(s.write('lighter-1s', H12, { n: 1 })).toBe(false);
    await s.closeAll();
    expect(gaps.map((g) => g.reason)).toEqual(['write-error', 'write-error']);
  });

  it('reports a failure at once, refuses rows for the retry delay, then opens a new part', async () => {
    let opens = 0;
    const s = sink({ pushEveryMs: 0, retryAfterFailureMs: 60_000 }, dir, {
      openFile: (f) => (++opens === 1 ? new FailingFile(f) : fs.createWriteStream(f)),
    });
    s.write('lighter-1s', H12 + 1_000, { n: 1 });
    expect(s.unsettledSince()).toBeNull();
    now = H12 + 20_000;
    s.tick(now);
    await until(() => gaps.length === 1);
    expect(gaps[0]).toMatchObject({ reason: 'write-error', from: H12 + 1_000, to: H12 + 20_000 });
    expect(s.write('lighter-1s', H12 + 21_000, { n: 2 })).toBe(false);
    // Until the failed file is renamed, the unsettled span still starts at its first row.
    await until(() => s.unsettledSince() === H12 + 20_000);

    now = H12 + 79_999;
    s.tick(now);
    expect(gaps).toHaveLength(1);
    now = H12 + 80_000;
    s.tick(now);
    expect(gaps[1]).toEqual({ reason: 'write-error', from: H12 + 20_000, to: H12 + 80_000, stream: 'lighter-1s' });
    expect(s.unsettledSince()).toBeNull();

    expect(s.write('lighter-1s', H12 + 81_000, { n: 3 })).toBe(true);
    await s.closeAll();
    expect(readRows(file('lighter-1s', H12))).toEqual([{ n: 3 }]);
    expect(gaps).toHaveLength(2);
  });

  it('counts a failed stream as unsettled from its first row before its gap is reported', async () => {
    let seen: number | null = null;
    const s: HourlyGzipSink = sink({ pushEveryMs: 0 }, dir, {
      ...failing(),
      log: (event) => {
        if (event === 'sink-error') seen = s.unsettledSince();
      },
    });
    s.write('lighter-1s', H12 + 1_000, { n: 1 });
    now = H12 + 20_000;
    s.tick(now);
    await until(() => gaps.length === 1);
    expect(seen).toBe(H12 + 1_000);
    await s.closeAll();
  });

  it('keeps a failed file as .tmp while its gap line cannot be written', async () => {
    fs.mkdirSync(path.join(dir, 'gaps.jsonl'));
    const s: HourlyGzipSink = sink({}, dir, { ...failing(), onGap: (g) => s.appendLine('gaps.jsonl', g) });
    s.write('lighter-1s', H12 + 1_000, { n: 1 });
    await s.closeAll();
    expect(names().filter((n) => n.includes('.failed-'))).toEqual([]);
    expect(names().filter((n) => n.endsWith('.tmp'))).toHaveLength(1);
  });

  it('reports a file that vanished before it could be published', async () => {
    const s = sink();
    s.write('lighter-1s', H12 + 1_000, { n: 1 });
    await until(() => fs.existsSync(path.join(dir, '2026-11-11')) && names().some((n) => n.endsWith('.tmp')));
    fs.rmSync(path.join(dir, '2026-11-11', names()[0]));
    await s.closeAll();
    expect(gaps).toEqual([expect.objectContaining({ reason: 'write-error', from: H12 + 1_000 })]);
  });

  it('starts a backpressure span no later than the first refused row', async () => {
    const s = sink({ maxBufferBytes: 1 });
    s.write('lighter-1s', H12, { n: 1 });
    now = H12 + 9_000;
    expect(s.write('lighter-1s', H12 + 8_990, { n: 2 })).toBe(false);
    await s.closeAll();
    expect(gaps[0]).toMatchObject({ reason: 'backpressure', from: H12 + 8_990 });
  });

  it('quarantines and reports a file that cannot be published', async () => {
    const s = sink();
    s.write('lighter-1s', H12 + 1_000, { n: 1 });
    await until(() => fs.existsSync(path.join(dir, '2026-11-11')) && names().some((n) => n.endsWith('.tmp')));
    fs.chmodSync(path.join(dir, '2026-11-11'), 0o500);
    try {
      await s.closeAll();
    } finally {
      fs.chmodSync(path.join(dir, '2026-11-11'), 0o700);
    }
    expect(names().filter((n) => n.endsWith('.jsonl.gz'))).toEqual([]);
    expect(gaps).toEqual([expect.objectContaining({ reason: 'write-error', from: H12 + 1_000, stream: 'lighter-1s' })]);
  });
});

describe('HourlyGzipSink disk floor', () => {
  function floorSink(free: { bytes: number }, config: Partial<SinkConfig> = {}) {
    return sink({ minFreeBytes: 10 * GB, ...config }, dir, {
      statfs: async () => ({ bavail: free.bytes, bsize: 1 }),
    });
  }

  it('uses a 60 GiB default minFreeBytes with 5% hysteresis', async () => {
    expect(DEFAULT_SINK_CONFIG.minFreeBytes).toBe(60 * GB);
    const free = { bytes: 59 * GB };
    const s = new HourlyGzipSink({
      dir,
      now: () => now,
      log: (e) => logs.push(e),
      onGap: (g) => gaps.push(g),
      statfs: async () => ({ bavail: free.bytes, bsize: 1 }),
    });

    await s.checkDisk();
    expect(s.diskFloorActive).toBe(true);
    expect(s.write('bybit-liquidation', H12, { n: 1 })).toBe(false);
    expect(s.diskDropped).toBe(1);

    free.bytes = 61 * GB;
    now += 60_000;
    await s.checkDisk();
    expect(s.diskFloorActive).toBe(true);
    expect(s.write('bybit-liquidation', H12 + 60_000, { n: 2 })).toBe(false);

    free.bytes = 63.1 * GB;
    now += 60_000;
    await s.checkDisk();
    expect(s.diskFloorActive).toBe(false);
    expect(s.write('bybit-liquidation', H12 + 120_000, { n: 3 })).toBe(true);
    expect(gaps).toEqual([{ reason: 'disk-floor', from: H12 + 5_000, to: H12 + 125_000 }]);
    await s.closeAll();
  });

  it('stops writing below the floor, reports it, and resumes with one gap line', async () => {
    const free = { bytes: 50 * GB };
    const s = floorSink(free);
    await s.checkDisk();
    expect(s.freeGb).toBe(50);
    expect(s.write('lighter-1s', H12, { n: 1 })).toBe(true);
    await s.checkDisk(); // the probe of the new hour file

    free.bytes = 9 * GB;
    now += 61_000;
    await s.checkDisk();
    expect(s.diskFloorActive).toBe(true);
    expect(s.freeGb).toBe(9);
    expect(s.write('lighter-1s', H12 + 61_000, { n: 2 })).toBe(false);
    expect(s.write('binance-burst', H12 + 61_000, { n: 3 })).toBe(false);
    expect(s.diskDropped).toBe(2);
    expect(gaps).toEqual([]);

    // 10.2 GB is above the floor but inside the 5% resume margin.
    free.bytes = 10.2 * GB;
    now += 60_000;
    await s.checkDisk();
    expect(s.diskFloorActive).toBe(true);

    free.bytes = 20 * GB;
    now += 60_000;
    await s.checkDisk();
    expect(s.diskFloorActive).toBe(false);
    expect(gaps).toEqual([{ reason: 'disk-floor', from: H12 + 66_000, to: H12 + 186_000 }]);
    expect(gaps[0]).not.toHaveProperty('file');
    expect(s.write('lighter-1s', H12 + 186_000, { n: 4 })).toBe(true);
    await s.closeAll();
    expect(readRows(file('lighter-1s', H12))).toEqual([{ n: 1 }, { n: 4 }]);
  });

  it('checks once a minute from tick and when a new hour file opens', async () => {
    const free = { bytes: 50 * GB };
    let probes = 0;
    const s = sink({ minFreeBytes: 10 * GB }, dir, {
      statfs: async () => {
        probes++;
        return { bavail: free.bytes, bsize: 1 };
      },
    });
    await s.checkDisk();
    expect(probes).toBe(1);
    now += 30_000;
    s.tick(now);
    expect(probes).toBe(1);
    now += 31_000;
    free.bytes = 1 * GB;
    s.tick(now);
    await until(() => s.diskFloorActive);
    expect(probes).toBe(2);
    expect(s.write('lighter-1s', now, { n: 1 })).toBe(false);
    await s.closeAll();
  });

  it('reports a floor that is still open at shutdown, and keeps the old state when statfs fails', async () => {
    const free = { bytes: 1 * GB };
    let fail = false;
    const s = sink({ minFreeBytes: 10 * GB }, dir, {
      statfs: async () => {
        if (fail) throw new Error('statfs failed');
        return { bavail: free.bytes, bsize: 1 };
      },
    });
    await s.checkDisk();
    expect(s.diskFloorActive).toBe(true);
    fail = true;
    now += 60_000;
    await s.checkDisk();
    expect(s.diskFloorActive).toBe(true);
    expect(logs).toContain('statfs-error');
    await s.closeAll();
    expect(gaps).toEqual([{ reason: 'disk-floor', from: H12 + 5_000, to: H12 + 65_000 }]);
  });

  it('reports an open floor and an open backpressure episode as unsettled', async () => {
    const free = { bytes: 50 * GB };
    const s = floorSink(free, { maxBufferBytes: 1 });
    await s.checkDisk();
    s.write('lighter-1s', H12, { n: 1 });
    await s.checkDisk(); // the probe of the new hour file
    expect(s.unsettledSince()).toBeNull();
    now = H12 + 7_000;
    expect(s.write('lighter-1s', now, { n: 2 })).toBe(false);
    expect(s.unsettledSince()).toBe(H12 + 7_000);
    free.bytes = 1 * GB;
    now = H12 + 6_000;
    await s.checkDisk();
    expect(s.unsettledSince()).toBe(H12 + 6_000);
    await s.closeAll();
  });

  it('a floor of 0 disables the check', async () => {
    const s = sink({ minFreeBytes: 0 }, dir, {
      statfs: async () => {
        throw new Error('must not be called');
      },
    });
    await s.checkDisk();
    expect(s.write('lighter-1s', H12, { n: 1 })).toBe(true);
    await s.closeAll();
  });
});

describe('HourlyGzipSink crashed leftovers', () => {
  const day = () => path.join(dir, '2026-11-11');

  /** A real gzip stream cut off in the middle, like a crash leaves. */
  function truncatedGzip(rows: object[]): Buffer {
    const full = zlib.gzipSync(rows.map((r) => `${JSON.stringify(r)}\n`).join(''), { level: 0 });
    return full.subarray(0, full.length - 12);
  }

  function leftover(name: string, content: Buffer | string): string {
    fs.mkdirSync(day(), { recursive: true });
    const filePath = path.join(day(), name);
    fs.writeFileSync(filePath, content);
    return filePath;
  }

  it('writes a crashed-file gap from the first readable row to the previous heartbeat', async () => {
    leftover('lighter-1s-12.jsonl.gz.1700.1.tmp', truncatedGzip([{ t: H12 + 30 * 60_000, coin: 'BTC' }, { t: H12 + 31 * 60_000 }]));
    fs.writeFileSync(path.join(dir, 'heartbeat.json'), JSON.stringify({ t: H12 + 45 * 60_000 }));
    now = H12 + 50 * 60_000;
    await sink().recoverStale();
    expect(gaps).toEqual([
      {
        reason: 'crashed-file',
        from: H12 + 30 * 60_000,
        to: H12 + 45 * 60_000,
        stream: 'lighter-1s',
        file: `2026-11-11/lighter-1s-12.jsonl.gz.1700.1.crashed-${now}`,
      },
    ]);
    expect(names()).toEqual([`lighter-1s-12.jsonl.gz.1700.1.crashed-${now}`]);
  });

  it.each(['bybit-liquidation', 'x-100ms', 'lighter-100ms', 'binance-100ms'])(
    'reports a crashed %s file with its exact stream and hour',
    async (stream) => {
      leftover(
        `${stream}-12.jsonl.gz.1700.1.tmp`,
        truncatedGzip([{ t: H12 + 10 * 60_000, coin: 'BTC' }, { t: H12 + 10 * 60_000 + 100 }])
      );
      fs.writeFileSync(path.join(dir, 'heartbeat.json'), JSON.stringify({ t: H12 + 20 * 60_000 }));
      now = H12 + 25 * 60_000;
      await sink().recoverStale();
      expect(gaps).toEqual([
        {
          reason: 'crashed-file',
          from: H12 + 10 * 60_000,
          to: H12 + 20 * 60_000,
          stream,
          file: `2026-11-11/${stream}-12.jsonl.gz.1700.1.crashed-${now}`,
        },
      ]);
      expect(names()).toEqual([`${stream}-12.jsonl.gz.1700.1.crashed-${now}`]);
    }
  );

  it('falls back to the hour start when no row is readable, and to the hour end when the heartbeat is later or missing', async () => {
    leftover('binance-burst-12.jsonl.gz.1700.2.tmp', 'not gzip at all');
    leftover('lighter-trades-12.jsonl.gz.1700.3.tmp', '');
    fs.writeFileSync(path.join(dir, 'heartbeat.json'), JSON.stringify({ t: H12 + 2 * HOUR }));
    await sink().recoverStale();
    expect(gaps).toHaveLength(2);
    for (const g of gaps) expect(g).toMatchObject({ reason: 'crashed-file', from: H12, to: H12 + HOUR });
    expect(gaps.map((g) => g.stream).sort()).toEqual(['binance-burst', 'lighter-trades']);

    fs.rmSync(path.join(dir, 'heartbeat.json'));
    gaps.length = 0;
    leftover('lighter-1s-12.jsonl.gz.1700.4.tmp', '');
    await sink().recoverStale();
    expect(gaps).toEqual([expect.objectContaining({ from: H12, to: H12 + HOUR })]);
  });

  it('leaves a crashed file in place while its gap line cannot be written', async () => {
    leftover('lighter-1s-12.jsonl.gz.1700.9.tmp', truncatedGzip([{ t: H12 + 60_000 }]));
    fs.mkdirSync(path.join(dir, 'gaps.jsonl'));
    const s: HourlyGzipSink = sink({}, dir, { onGap: (g) => s.appendLine('gaps.jsonl', g) });
    expect(await s.recoverStale()).toEqual([]);
    expect(names()).toEqual(['lighter-1s-12.jsonl.gz.1700.9.tmp']);

    fs.rmdirSync(path.join(dir, 'gaps.jsonl'));
    expect(await s.recoverStale()).toHaveLength(1);
    expect(fs.readFileSync(path.join(dir, 'gaps.jsonl'), 'utf8')).toContain('crashed-file');
  });

  it('a heartbeat before the first row never makes a negative span', async () => {
    leftover('lighter-1s-12.jsonl.gz.1700.5.tmp', truncatedGzip([{ t: H12 + 40 * 60_000 }, { t: H12 + 41 * 60_000 }]));
    fs.writeFileSync(path.join(dir, 'heartbeat.json'), JSON.stringify({ t: H12 + 10 * 60_000 }));
    await sink().recoverStale();
    expect(gaps[0].from).toBe(H12 + 40 * 60_000);
    expect(gaps[0].to).toBe(H12 + 40 * 60_000);
  });

  it('a tmp file with another link is the remnant of a crash between link and unlink: unlinked, no gap, published file intact', async () => {
    const good = sink();
    good.write('lighter-1s', H12 + 1_000, { n: 1 });
    await good.closeAll();
    const published = file('lighter-1s', H12);
    const before = fs.readFileSync(published);
    const remnant = `${published}.1700.1.tmp`;
    fs.linkSync(published, remnant);
    expect(fs.statSync(published).nlink).toBe(2);
    leftover('binance-1s-12.jsonl.gz.1700.2.tmp', 'real leftover');
    gaps.length = 0;

    const recovered = await sink().recoverStale();
    expect(fs.existsSync(remnant)).toBe(false);
    expect(fs.statSync(published).nlink).toBe(1);
    expect(fs.readFileSync(published).equals(before)).toBe(true);
    expect(readRows(published)).toEqual([{ n: 1 }]);
    // Only the real leftover is renamed and reported.
    expect(recovered).toHaveLength(1);
    expect(gaps).toHaveLength(1);
    expect(gaps[0]).toMatchObject({ stream: 'binance-1s', reason: 'crashed-file' });
    expect(names().filter((n) => n.includes('crashed'))).toHaveLength(1);
    expect(logs).toContain('recover-unlinked-published');
  });

  it('a tmp file with a second link that is no published file, as a backup makes, is reported as crashed', async () => {
    // Another hour is published beside it, so the folder holds a file that is not its twin.
    const good = sink();
    good.write('lighter-1s', H12 + 1_000, { n: 1 });
    await good.closeAll();
    leftover('binance-1s-12.jsonl.gz.1700.3.tmp', 'never published');
    const tmp = path.join(dir, '2026-11-11', 'binance-1s-12.jsonl.gz.1700.3.tmp');
    fs.linkSync(tmp, path.join(dir, 'backup-copy'));
    gaps.length = 0;

    const recovered = await sink().recoverStale();
    expect(recovered).toHaveLength(1);
    expect(fs.existsSync(tmp)).toBe(false);
    expect(gaps).toEqual([expect.objectContaining({ reason: 'crashed-file', stream: 'binance-1s' })]);
    expect(logs).not.toContain('recover-unlinked-published');
  });

  it('counts the row refused because its file could not be opened as part of the loss', async () => {
    const s = sink({ retryAfterFailureMs: 60_000 }, dir, {
      openFile: () => {
        throw new Error('EACCES: permission denied');
      },
    });
    expect(s.write('lighter-1s', H12 + 4_999, { n: 1 })).toBe(false);
    expect(s.unsettledSince()).toBe(H12 + 4_999);
    await s.closeAll();
    expect(Math.min(...gaps.map((g) => g.from))).toBe(H12 + 4_999);
  });
});

describe('HourlyGzipSink hours that have closed', () => {
  it('writes a row for a published hour into a new part, also after the clock stepped back', async () => {
    const s = sink({ lateGraceMs: 15_000 });
    s.write('lighter-trades', H12 + 3_000_000, { n: 1 });
    now = H12 + HOUR + 15_000;
    s.tick(now);
    await until(() => fs.existsSync(file('lighter-trades', H12)));
    const published = fs.readFileSync(file('lighter-trades', H12));

    now = H12 + HOUR - 60_000;
    expect(s.write('lighter-trades', now, { n: 2 })).toBe(true);
    await s.closeAll();
    expect(fs.readFileSync(file('lighter-trades', H12)).equals(published)).toBe(true);
    expect(readRows(partFilePath(file('lighter-trades', H12), 2))).toEqual([{ n: 2 }]);
    expect(gaps).toEqual([]);
    expect(names().some((n) => n.endsWith('.tmp'))).toBe(false);
  });

  it('gives every open its own tmp path (boot time and a sequence number)', async () => {
    const opened: string[] = [];
    const s = sink({}, dir, {
      openFile: (f) => {
        opened.push(f);
        return fs.createWriteStream(f);
      },
    });
    const streams = [
      'lighter-1s',
      'binance-1s',
      'lighter-burst',
      'binance-burst',
      'lighter-100ms',
      'binance-100ms',
      'bybit-liquidation',
    ];
    for (const name of streams) {
      s.write(name, H12, { n: 1 });
    }
    s.write('lighter-1s', H12 + HOUR, { n: 2 });
    expect(new Set(opened).size).toBe(8);
    const seqs = opened.map((p) => Number(/\.(\d+)\.tmp$/.exec(p)?.[1]));
    expect(seqs).toEqual([1, 2, 3, 4, 5, 6, 7, 8]);
    expect(opened.slice(0, 7).map((p) => /([a-z0-9]+(?:-[a-z0-9]+)*)-12\.jsonl\.gz/.exec(p)?.[1])).toEqual(streams);
    // A second sink started in the same millisecond still cannot reuse a path of a leftover: the leftover is renamed away first.
    await s.closeAll();
  });
});

describe('HourlyGzipSink publish', { timeout: 30_000 }, () => {
  it('a failed unlink of the tmp name after a successful link leaves a published hour, a log line and no gap', async () => {
    const s = sink();
    for (let i = 0; i < 20; i++) s.write('lighter-1s', H12 + 1_000 + i, { n: i });
    const real = fs.promises.unlink;
    const spy = vi.spyOn(fs.promises, 'unlink').mockImplementation(async (p) => {
      if (String(p).endsWith('.tmp')) throw Object.assign(new Error('EIO simulated'), { code: 'EIO' });
      return real.call(fs.promises, p);
    });
    try {
      await s.closeAll();
    } finally {
      spy.mockRestore();
    }
    expect(gaps).toEqual([]);
    expect(readRows(file('lighter-1s', H12))).toHaveLength(20);
    // No `.failed-` second name for the same inode: the leftover tmp name stays as it is.
    expect(names().some((n) => n.includes('.failed-'))).toBe(false);
    expect(logs).toContain('tmp-unlink-error');
    expect(logs).not.toContain('stream-failed');
  });

  it('the tmp name left by a failed unlink is removed at the next start without a gap', async () => {
    const s = sink();
    s.write('lighter-1s', H12 + 1_000, { n: 1 });
    const real = fs.promises.unlink;
    const spy = vi.spyOn(fs.promises, 'unlink').mockImplementation(async (p) => {
      if (String(p).endsWith('.tmp')) throw Object.assign(new Error('EIO simulated'), { code: 'EIO' });
      return real.call(fs.promises, p);
    });
    try {
      await s.closeAll();
    } finally {
      spy.mockRestore();
    }
    expect(names().filter((n) => n.endsWith('.tmp'))).toHaveLength(1);
    await sink().recoverStale();
    expect(names()).toEqual(['lighter-1s-12.jsonl.gz']);
    expect(gaps).toEqual([]);
  });
});

describe('HourlyGzipSink one writer per folder', { timeout: 30_000 }, () => {
  const A = { host: 'container-a', pid: 7 };
  const day = () => path.join(dir, '2026-11-11');
  const staleMs = DEFAULT_SINK_CONFIG.claimStaleAfterMs;

  const claimOf = () => JSON.parse(fs.readFileSync(path.join(dir, 'writer.json'), 'utf8')) as Record<string, unknown>;
  const beat = (t: number, extra: object = {}) => fs.writeFileSync(path.join(dir, 'heartbeat.json'), JSON.stringify({ t, ...extra }));

  it('a second writer on a folder with a live heartbeat is refused and renames none of the first writer files', async () => {
    const first = sink({}, dir, { identity: A });
    await first.claimFolder();
    await first.recoverStale();
    first.write('lighter-1s', H12 + 1_000, { n: 1 });
    first.writeHeartbeat({ t: now });
    await first.drain();
    await until(() => fs.existsSync(day()) && names().some((n) => n.endsWith('.tmp')));
    const before = names();

    const second = sink({}, dir, { identity: { host: 'container-b', pid: 9 } });
    await expect(second.claimFolder()).rejects.toThrow('another recorder (container-a, pid 7) is writing');
    expect(claimOf()).toMatchObject({ host: 'container-a', pid: 7 });
    expect(names()).toEqual(before);
    expect(gaps).toEqual([]);

    await first.closeAll();
    expect(gaps).toEqual([]);
    expect(readRows(file('lighter-1s', H12))).toEqual([{ n: 1 }]);
    expect(names().some((n) => n.includes('crashed'))).toBe(false);
  });

  it('takes the folder when it has no claim, writing one with host, pid and time', async () => {
    await sink({}, dir, { identity: A }).claimFolder();
    expect(claimOf()).toEqual({ host: 'container-a', pid: 7, t: now, token: expect.stringMatching(/^[0-9a-f-]{36}$/) });
    expect(fs.readdirSync(dir)).toEqual(['writer.json']);
  });

  it('a restarted container (same host name) takes over at once, whether its old pid is gone or reused', async () => {
    await sink({}, dir, { identity: A }).claimFolder();
    beat(now);
    const gone = { ...A, pid: 8, isAlive: () => false };
    await sink({}, dir, { identity: gone }).claimFolder();
    expect(claimOf()).toMatchObject({ host: 'container-a', pid: 8 });
    // The same pid again, as in a restarted container.
    await sink({}, dir, { identity: { ...A, pid: 8, isAlive: () => true } }).claimFolder();
    expect(claimOf()).toMatchObject({ host: 'container-a', pid: 8 });
  });

  it('a second process of the same host while the first one is alive and beating is refused', async () => {
    await sink({}, dir, { identity: A }).claimFolder();
    beat(now);
    const other = { ...A, pid: 8, isAlive: () => true };
    await expect(sink({}, dir, { identity: other }).claimFolder()).rejects.toThrow('another recorder');
  });

  it('another host may take a claim whose heartbeat stopped, is stale, or whose claim is stale', async () => {
    const b = { host: 'container-b', pid: 9 };
    await sink({}, dir, { identity: A }).claimFolder();
    beat(now, { stopped: true });
    // The heartbeat is newer than the claim only when it is not equal: write the claim earlier.
    now += 1_000;
    beat(now, { stopped: true });
    await sink({}, dir, { identity: b }).claimFolder();
    expect(claimOf()).toMatchObject({ host: 'container-b' });

    now += 10_000;
    beat(now);
    await expect(sink({}, dir, { identity: A }).claimFolder()).rejects.toThrow('another recorder');
    now += staleMs - 1;
    await expect(sink({}, dir, { identity: A }).claimFolder()).rejects.toThrow('another recorder');
    now += 1;
    await sink({}, dir, { identity: A }).claimFolder();
    expect(claimOf()).toMatchObject({ host: 'container-a' });
  });

  it('a claim that has no heartbeat yet blocks another host until it is stale', async () => {
    await sink({}, dir, { identity: A }).claimFolder();
    const b = { host: 'container-b', pid: 9 };
    now += staleMs - 1;
    await expect(sink({}, dir, { identity: b }).claimFolder()).rejects.toThrow('another recorder');
    now += 1;
    await sink({}, dir, { identity: b }).claimFolder();
    expect(claimOf()).toMatchObject({ host: 'container-b' });
  });

  it('a claim written after the last heartbeat of an earlier run counts: the new holder has not beaten yet', async () => {
    beat(now - 5_000, { stopped: true });
    await sink({}, dir, { identity: A }).claimFolder();
    await expect(sink({}, dir, { identity: { host: 'container-b', pid: 9 } }).claimFolder()).rejects.toThrow('another recorder');
  });

  it('replaces a claim file that cannot be read', async () => {
    fs.writeFileSync(path.join(dir, 'writer.json'), '{"host":');
    await sink({}, dir, { identity: A }).claimFolder();
    expect(claimOf()).toMatchObject({ host: 'container-a', pid: 7 });
    expect(fs.readdirSync(dir)).toEqual(['writer.json']);
  });

  it('two first-ever claims at once leave exactly one winner', async () => {
    const results = await Promise.allSettled([
      sink({}, dir, { identity: A }).claimFolder(),
      sink({}, dir, { identity: { host: 'container-b', pid: 9 } }).claimFolder(),
    ]);
    expect(results.filter((r) => r.status === 'fulfilled')).toHaveLength(1);
    expect(results.filter((r) => r.status === 'rejected')).toHaveLength(1);
    expect(fs.readdirSync(dir)).toEqual(['writer.json']);
  });
});

describe('HourlyGzipSink fenced claim', { timeout: 30_000 }, () => {
  const A = { host: 'container-a', pid: 7 };
  const B = { host: 'container-b', pid: 9 };
  const staleMs = DEFAULT_SINK_CONFIG.claimStaleAfterMs;
  const claimPath = () => path.join(dir, 'writer.json');
  const claimOf = () => JSON.parse(fs.readFileSync(claimPath(), 'utf8')) as Record<string, unknown>;
  const writeClaim = (claim: object) => fs.writeFileSync(claimPath(), JSON.stringify(claim));
  const lines = (name: string) => fs.readFileSync(path.join(dir, name), 'utf8').split('\n').filter(Boolean);

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('two stale takeovers that interleave leave one writer: the other stops before it appends', async () => {
    writeClaim({ host: 'old', pid: 1, t: now - staleMs - 1, token: 'old-token' });
    const fatalA: string[] = [];
    const a = sink({}, dir, { identity: A, onFatal: (r) => fatalA.push(r) });
    const fatalB: string[] = [];
    const b = sink({}, dir, { identity: B, onFatal: (r) => fatalB.push(r) });

    // B has judged the stale claim and is about to rename: A takes the whole of its turn first.
    const realRename = fs.promises.rename.bind(fs.promises);
    let interleaved = false;
    vi.spyOn(fs.promises, 'rename').mockImplementation(async (from, to) => {
      if (!interleaved) {
        interleaved = true;
        await a.claimFolder();
      }
      return realRename(from, to);
    });
    await b.claimFolder();
    // Both calls returned: the read-back alone cannot tell them apart.
    expect(claimOf()).toMatchObject({ host: 'container-b' });

    a.appendLine('universe.jsonl', { from: 'a' });
    b.appendLine('universe.jsonl', { from: 'b' });
    await Promise.all([a.drain(), b.drain()]);
    expect(fatalA).toEqual(['writer-lost']);
    expect(fatalB).toEqual([]);
    expect(a.writerLost).toBe(true);
    expect(logs.filter((l) => l === 'writer-lost')).toHaveLength(1);
    expect(lines('universe.jsonl')).toEqual([JSON.stringify({ from: 'b' })]);
    expect(fs.readdirSync(dir).sort()).toEqual(['universe.jsonl', 'writer.json']);
  });

  it('refuses a holder that is alive on this host even when its claim and heartbeat are old', async () => {
    await sink({}, dir, { identity: A }).claimFolder();
    now += 10 * staleMs;
    const claimBefore = fs.readFileSync(claimPath(), 'utf8');
    await expect(sink({}, dir, { identity: { host: A.host, pid: 8, isAlive: () => true } }).claimFolder()).rejects.toThrow(
      'another recorder (container-a, pid 7) is writing'
    );
    expect(fs.readFileSync(claimPath(), 'utf8')).toBe(claimBefore);
    // Once its pid is gone the claim is taken at once.
    await sink({}, dir, { identity: { host: A.host, pid: 8, isAlive: () => false } }).claimFolder();
    expect(claimOf()).toMatchObject({ pid: 8 });
  });

  it('takes the claim of another host only after the claim and heartbeat stayed the same for a heartbeat interval', async () => {
    await sink({}, dir, { identity: A }).claimFolder();
    now += staleMs + 1;
    const waits: number[] = [];
    const beatPath = path.join(dir, 'heartbeat.json');
    // The old holder writes a heartbeat while the second look waits: it is alive.
    await expect(
      sink({}, dir, {
        identity: B,
        sleep: async (ms) => {
          waits.push(ms);
          fs.writeFileSync(beatPath, JSON.stringify({ t: now - staleMs - 5 }));
        },
      }).claimFolder()
    ).rejects.toThrow('is still writing');
    expect(waits).toEqual([DEFAULT_SINK_CONFIG.claimObserveMs]);
    expect(claimOf()).toMatchObject({ host: 'container-a' });

    const quiet: number[] = [];
    await sink({}, dir, { identity: B, sleep: async (ms) => void quiet.push(ms) }).claimFolder();
    expect(quiet).toEqual([DEFAULT_SINK_CONFIG.claimObserveMs]);
    expect(claimOf()).toMatchObject({ host: 'container-b' });
  });

  it('gives two claimants with the same pid and different hosts staging files of their own', async () => {
    const opened: string[] = [];
    const realOpen = fs.promises.open.bind(fs.promises);
    vi.spyOn(fs.promises, 'open').mockImplementation(((file: fs.PathLike, ...rest: unknown[]) => {
      opened.push(String(file));
      return (realOpen as (...args: unknown[]) => unknown)(file, ...rest);
    }) as typeof fs.promises.open);
    const results = await Promise.allSettled([
      sink({}, dir, { identity: { host: 'one', pid: 1 } }).claimFolder(),
      sink({}, dir, { identity: { host: 'two', pid: 1 } }).claimFolder(),
    ]);
    expect(results.filter((r) => r.status === 'fulfilled')).toHaveLength(1);
    const staging = opened.filter((f) => path.basename(f).startsWith('writer.json.'));
    expect(staging.length).toBeGreaterThanOrEqual(2);
    expect(new Set(staging).size).toBe(staging.length);
    expect(staging.some((f) => f.includes('.one.1.'))).toBe(true);
    expect(staging.some((f) => f.includes('.two.1.'))).toBe(true);
    expect(fs.readdirSync(dir)).toEqual(['writer.json']);
  });

  it('never opens a staging file that exists already: the collision is refused and a new token is drawn', async () => {
    const stagingFor = (token: string) => path.join(dir, `writer.json.${A.host}.${A.pid}.${token}.tmp`);
    fs.writeFileSync(stagingFor('taken'), 'foreign');
    const tokens = ['taken', 'fresh'];
    const drawn: string[] = [];
    const opened: string[] = [];
    const realOpen = fs.promises.open.bind(fs.promises);
    vi.spyOn(fs.promises, 'open').mockImplementation(((target: fs.PathLike, ...rest: unknown[]) => {
      opened.push(String(target));
      return (realOpen as (...args: unknown[]) => unknown)(target, ...rest);
    }) as typeof fs.promises.open);
    await sink({}, dir, {
      identity: A,
      newToken: () => {
        const token = tokens.shift() ?? 'unexpected';
        drawn.push(token);
        return token;
      },
    }).claimFolder();
    // The wx open of the first name really ran, collided, and left the foreign file alone.
    expect(opened).toContain(stagingFor('taken'));
    expect(fs.readFileSync(stagingFor('taken'), 'utf8')).toBe('foreign');
    expect(drawn).toEqual(['taken', 'fresh']);
    expect(claimOf()).toMatchObject({ host: A.host, pid: A.pid, token: 'fresh' });
    expect(fs.existsSync(stagingFor('fresh'))).toBe(false);
  });

  it('refuses to start when every staging name it can draw exists already, and overwrites none of them', async () => {
    const stagingFor = (token: string) => path.join(dir, `writer.json.${A.host}.${A.pid}.${token}.tmp`);
    fs.writeFileSync(stagingFor('same'), 'foreign');
    await expect(sink({}, dir, { identity: A, newToken: () => 'same' }).claimFolder()).rejects.toThrow('keeps claiming');
    expect(fs.readFileSync(stagingFor('same'), 'utf8')).toBe('foreign');
    expect(fs.existsSync(claimPath())).toBe(false);
  });

  it('a writer whose claim was replaced by a newer token stops at its next heartbeat and writes nothing more', async () => {
    const fatal: string[] = [];
    const a = sink({}, dir, { identity: A, onFatal: (r) => fatal.push(r) });
    await a.claimFolder();
    a.writeHeartbeat({ t: now });
    await a.drain();
    expect(JSON.parse(fs.readFileSync(path.join(dir, 'heartbeat.json'), 'utf8'))).toEqual({ t: now });

    // The same host and pid, a newer token: a claim by another start of the same container.
    writeClaim({ host: A.host, pid: A.pid, t: now + 1, token: 'newer' });
    const results: boolean[] = [];
    a.writeHeartbeat({ t: now + 60_000 }, (ok) => results.push(ok));
    await a.drain();
    expect(fatal).toEqual(['writer-lost']);
    expect(results).toEqual([false]);
    expect(JSON.parse(fs.readFileSync(path.join(dir, 'heartbeat.json'), 'utf8'))).toEqual({ t: now });
    a.writeHeartbeat({ t: now + 120_000 });
    await a.drain();
    expect(fatal).toEqual(['writer-lost']);
    expect(logs.filter((l) => l === 'writer-lost')).toHaveLength(1);
  });

  it('an unreadable claim counts as lost', async () => {
    const fatal: string[] = [];
    const a = sink({}, dir, { identity: A, onFatal: (r) => fatal.push(r) });
    await a.claimFolder();
    fs.writeFileSync(claimPath(), '{"host":');
    a.appendLine('gaps.jsonl', { n: 1 });
    await a.drain();
    expect(fatal).toEqual(['writer-lost']);
    expect(fs.existsSync(path.join(dir, 'gaps.jsonl'))).toBe(false);
  });

  it('A5. one failed read of the claim (EIO) is looked at again and does not lose the folder', async () => {
    const fatal: string[] = [];
    const waits: number[] = [];
    const a = sink({}, dir, { identity: A, onFatal: (r) => fatal.push(r), sleep: async (ms) => void waits.push(ms) });
    await a.claimFolder();
    waits.length = 0;
    const realRead = fs.promises.readFile.bind(fs.promises);
    let failures = 1;
    vi.spyOn(fs.promises, 'readFile').mockImplementation((async (target: fs.PathLike, ...rest: unknown[]) => {
      if (String(target) === claimPath() && failures-- > 0) throw Object.assign(new Error('EIO: i/o error'), { code: 'EIO' });
      return (realRead as (...args: unknown[]) => unknown)(target, ...rest);
    }) as typeof fs.promises.readFile);
    a.appendLine('gaps.jsonl', { n: 1 });
    await a.drain();
    expect(fatal).toEqual([]);
    expect(a.writerLost).toBe(false);
    expect(waits).toEqual([DEFAULT_SINK_CONFIG.claimRereadMs]);
    expect(lines('gaps.jsonl')).toEqual(['{"n":1}']);
  });

  it('A5. two failed reads in a row, a missing claim, a torn claim and a claim with another token all lose the folder', async () => {
    const realRead = fs.promises.readFile.bind(fs.promises);
    const cases: Array<{ label: string; arrange: () => void }> = [
      {
        label: 'two EIO',
        arrange: () => {
          vi.spyOn(fs.promises, 'readFile').mockImplementation((async (target: fs.PathLike, ...rest: unknown[]) => {
            if (String(target) === claimPath()) throw Object.assign(new Error('EIO: i/o error'), { code: 'EIO' });
            return (realRead as (...args: unknown[]) => unknown)(target, ...rest);
          }) as typeof fs.promises.readFile);
        },
      },
      { label: 'ENOENT', arrange: () => fs.rmSync(claimPath()) },
      { label: 'parse error', arrange: () => fs.writeFileSync(claimPath(), '{"host":') },
      { label: 'foreign token', arrange: () => writeClaim({ host: B.host, pid: B.pid, t: now, token: 'other' }) },
    ];
    for (const c of cases) {
      vi.restoreAllMocks();
      fs.rmSync(dir, { recursive: true, force: true });
      fs.mkdirSync(dir, { recursive: true });
      const fatal: string[] = [];
      const a = sink({}, dir, { identity: A, onFatal: (r) => fatal.push(r) });
      await a.claimFolder();
      c.arrange();
      a.appendLine('gaps.jsonl', { n: 1 });
      await a.drain();
      expect(fatal, c.label).toEqual(['writer-lost']);
      expect(a.writerLost, c.label).toBe(true);
    }
  });

  it('A5. one failed read of the claim before a new hour file is looked at again, after a short wait', async () => {
    const waits: number[] = [];
    const a = sink({}, dir, { identity: A, syncSleep: (ms) => void waits.push(ms) });
    await a.claimFolder();
    const realRead = fs.readFileSync;
    let failures = 1;
    vi.spyOn(fs, 'readFileSync').mockImplementation(((target: fs.PathOrFileDescriptor, ...rest: unknown[]) => {
      if (String(target) === claimPath() && failures-- > 0) throw Object.assign(new Error('EMFILE: too many open files'), { code: 'EMFILE' });
      return (realRead as (...args: unknown[]) => unknown)(target, ...rest);
    }) as typeof fs.readFileSync);
    expect(a.write('lighter-1s', H12 + 1_000, { n: 1 })).toBe(true);
    expect(waits).toEqual([DEFAULT_SINK_CONFIG.claimRereadMs]);
    expect(a.writerLost).toBe(false);
    vi.restoreAllMocks();
    await a.closeAll();
    expect(readRows(file('lighter-1s', H12))).toEqual([{ n: 1 }]);
  });

  it('A13. a claim of another host is observed for 90 s, one and a half heartbeat intervals', () => {
    expect(DEFAULT_SINK_CONFIG.claimObserveMs).toBe(90_000);
  });

  it('creates no hour file once the claim is gone, and refuses the row', async () => {
    const a = sink({}, dir, { identity: A });
    await a.claimFolder();
    fs.rmSync(claimPath());
    expect(a.write('lighter-1s', H12 + 1_000, { n: 1 })).toBe(false);
    expect(fs.existsSync(path.join(dir, '2026-11-11'))).toBe(false);
    expect(a.dropped).toBe(1);
    await a.closeAll();
  });

  it('abandons its open files unpublished when the claim changes before the publish', async () => {
    const a = sink({}, dir, { identity: A });
    await a.claimFolder();
    a.write('lighter-1s', H12 + 1_000, { n: 1 });
    await until(() => fs.existsSync(path.join(dir, '2026-11-11')) && fs.readdirSync(path.join(dir, '2026-11-11')).some((n) => n.endsWith('.tmp')));
    writeClaim({ host: B.host, pid: B.pid, t: now, token: 'other' });
    await a.closeAll();
    expect(names().some((n) => !n.endsWith('.tmp'))).toBe(false);
    expect(fs.existsSync(file('lighter-1s', H12))).toBe(false);
    expect(gaps).toEqual([]);
    expect(logs.filter((l) => l === 'writer-lost')).toHaveLength(1);
  });
});

describe('HourlyGzipSink disk probe and ledger limits', () => {
  const probeSink = (statfs: SinkDeps['statfs'], config: Partial<SinkConfig> = {}, extra: Partial<SinkDeps> = {}) =>
    sink({ minFreeBytes: 10 * GB, ...config }, dir, { statfs, ...extra });

  it('writes nothing until the first probe has returned, and reports the wait only when a row was refused', async () => {
    const s = probeSink(async () => ({ bavail: 50 * GB, bsize: 1 }));
    expect(s.write('lighter-1s', H12, { n: 1 })).toBe(false);
    expect(s.diskDropped).toBe(1);
    expect(s.unsettledSince()).toBe(H12 + 5_000);
    now += 1_000;
    await s.checkDisk();
    expect(gaps).toEqual([{ reason: 'disk-probe-failed', from: H12 + 5_000, to: H12 + 6_000 }]);
    expect(s.write('lighter-1s', H12 + 6_000, { n: 2 })).toBe(true);
    await s.closeAll();
    expect(readRows(file('lighter-1s', H12))).toEqual([{ n: 2 }]);

    gaps.length = 0;
    const quiet = probeSink(async () => ({ bavail: 50 * GB, bsize: 1 }));
    await quiet.checkDisk();
    expect(gaps).toEqual([]);
    expect(quiet.unsettledSince()).toBeNull();
  });

  it('a probe that fails at start keeps rows out and records a probe-failed gap when it works again', async () => {
    let fail = true;
    const s = probeSink(async () => {
      if (fail) throw new Error('statfs failed');
      return { bavail: 50 * GB, bsize: 1 };
    });
    await s.checkDisk();
    expect(s.diskFloorActive).toBe(true);
    expect(s.write('lighter-1s', H12 + 1_000, { n: 1 })).toBe(false);
    now += 60_000;
    await s.checkDisk();
    expect(s.write('lighter-1s', H12 + 61_000, { n: 2 })).toBe(false);
    fail = false;
    now += 60_000;
    await s.checkDisk();
    expect(gaps).toEqual([{ reason: 'disk-probe-failed', from: H12 + 5_000, to: H12 + 125_000 }]);
    expect(s.write('lighter-1s', H12 + 125_000, { n: 3 })).toBe(true);
    await s.closeAll();
  });

  it('a probe that starts failing after a good one stops the rows until it succeeds', async () => {
    let fail = false;
    const s = probeSink(async () => {
      if (fail) throw new Error('statfs failed');
      return { bavail: 50 * GB, bsize: 1 };
    });
    await s.checkDisk();
    expect(s.write('lighter-1s', H12, { n: 1 })).toBe(true);
    await s.checkDisk();
    fail = true;
    now += 60_000;
    await s.checkDisk();
    expect(s.write('lighter-1s', H12 + 60_000, { n: 2 })).toBe(false);
    expect(s.unsettledSince()).toBe(H12 + 65_000);
    fail = false;
    now += 60_000;
    await s.checkDisk();
    expect(gaps).toEqual([{ reason: 'disk-probe-failed', from: H12 + 65_000, to: H12 + 125_000 }]);
    await s.closeAll();
    expect(readRows(file('lighter-1s', H12))).toEqual([{ n: 1 }]);
  });

  it('a new hour file holds its rows until its own probe returns, and drops them when the probe finds the floor', async () => {
    const free = { bytes: 50 * GB };
    let release: () => void = () => undefined;
    let hold: Promise<void> | null = null;
    const s = probeSink(async () => {
      if (hold) await hold;
      return { bavail: free.bytes, bsize: 1 };
    });
    await s.checkDisk();
    hold = new Promise<void>((resolve) => {
      release = resolve;
    });
    now += 61_000;
    expect(s.write('lighter-1s', H12 + 61_000, { n: 1 })).toBe(true);
    s.tick(now + 1_000);
    // Rows of this file are not handed to gzip while its probe is out.
    await new Promise((r) => setTimeout(r, 30));
    expect(s.diskDropped).toBe(0);
    free.bytes = 1 * GB;
    release();
    await until(() => s.diskFloorActive);
    expect(s.diskDropped).toBe(1);
    expect(s.unsettledSince()).toBe(H12 + 61_000);
    await s.closeAll();
    expect(readRows(file('lighter-1s', H12))).toEqual([]);
  });

  it('A12. a probe that never returns counts as failed after the timeout: rows do not wait and closeAll does not hang', async () => {
    let calls = 0;
    let answerLate: (st: { bavail: number; bsize: number }) => void = () => undefined;
    const s = probeSink(
      () => {
        calls++;
        if (calls === 1) return Promise.resolve({ bavail: 50 * GB, bsize: 1 });
        return new Promise((resolve) => {
          answerLate = resolve;
        });
      },
      { probeTimeoutMs: 40 }
    );
    await s.checkDisk();
    expect(s.diskFloorActive).toBe(false);
    now += 61_000;
    // A new hour file: its own probe hangs.
    expect(s.write('lighter-1s', H12 + 61_000, { n: 1 })).toBe(true);
    const closed = await Promise.race([s.closeAll().then(() => 'closed'), new Promise((r) => setTimeout(() => r('hung'), 3_000))]);
    expect(closed).toBe('closed');
    expect(s.diskFloorActive).toBe(true);
    expect(s.diskDropped).toBe(1);
    expect(logs).toContain('disk-probe-failed');
    expect(gaps).toEqual([expect.objectContaining({ reason: 'disk-probe-failed' })]);

    // The answer that comes late is not trusted: the block stays until a probe that returns in time.
    answerLate({ bavail: 50 * GB, bsize: 1 });
    await new Promise((r) => setTimeout(r, 20));
    expect(s.diskFloorActive).toBe(true);
    now += 60_000;
    calls = 0;
    await s.checkDisk();
    expect(s.diskFloorActive).toBe(false);
  });

  it('A3. a line refused again and again is counted once, whether the floor or a full queue refused it', async () => {
    const free = { bytes: 50 * GB };
    const s = probeSink(async () => ({ bavail: free.bytes, bsize: 1 }), {}, { onLineError: () => undefined });
    await s.checkDisk();
    free.bytes = 4 * GB;
    now += 60_000;
    await s.checkDisk();
    const row = { n: 1 };
    for (let i = 0; i < 5; i++) s.appendLine('gaps.jsonl', row);
    expect(s.linesRefused).toBe(1);
    s.appendLine('gaps.jsonl', { n: 2 });
    expect(s.linesRefused).toBe(2);

    const q = sink({ maxQueuedFileTasks: 1 }, dir, { onLineError: () => undefined });
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const realMkdir = fs.promises.mkdir.bind(fs.promises);
    vi.spyOn(fs.promises, 'mkdir').mockImplementation(((...args: Parameters<typeof fs.promises.mkdir>) =>
      gate.then(() => realMkdir(...args))) as typeof fs.promises.mkdir);
    try {
      q.appendLine('universe.jsonl', { held: true });
      const again = { n: 3 };
      for (let i = 0; i < 4; i++) q.appendLine('universe.jsonl', again);
      expect(q.linesRefused).toBe(1);
    } finally {
      release();
      vi.restoreAllMocks();
    }
    await q.drain();
  });

  it('stops appending ledger lines below half the floor and counts them, and keeps the heartbeat', async () => {
    const free = { bytes: 50 * GB };
    const lost: string[] = [];
    const s = probeSink(async () => ({ bavail: free.bytes, bsize: 1 }), {}, { onLineError: (f) => lost.push(f) });
    await s.checkDisk();
    s.appendLine('gaps.jsonl', { n: 1 });
    free.bytes = 8 * GB;
    now += 60_000;
    await s.checkDisk();
    expect(s.diskFloorActive).toBe(true);
    s.appendLine('gaps.jsonl', { n: 2 });
    expect(s.linesRefused).toBe(0);
    free.bytes = 4 * GB;
    now += 60_000;
    await s.checkDisk();
    s.appendLine('gaps.jsonl', { n: 3 });
    s.appendLine('universe.jsonl', { n: 4 });
    s.writeHeartbeat({ t: now });
    await s.drain();
    expect(s.linesRefused).toBe(2);
    expect(lost).toEqual(['gaps.jsonl', 'universe.jsonl']);
    expect(fs.readFileSync(path.join(dir, 'gaps.jsonl'), 'utf8')).toBe('{"n":1}\n{"n":2}\n');
    expect(fs.existsSync(path.join(dir, 'universe.jsonl'))).toBe(false);
    expect(JSON.parse(fs.readFileSync(path.join(dir, 'heartbeat.json'), 'utf8'))).toEqual({ t: now });
  });

  it('drops writes behind a stalled file operation once the queue is full, counts them and logs once', async () => {
    const lost: string[] = [];
    const s = sink({ maxQueuedFileTasks: 3 }, dir, { onLineError: (f) => lost.push(f) });
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const realMkdir = fs.promises.mkdir.bind(fs.promises);
    vi.spyOn(fs.promises, 'mkdir').mockImplementation(((...args: Parameters<typeof fs.promises.mkdir>) =>
      gate.then(() => realMkdir(...args))) as typeof fs.promises.mkdir);
    try {
      for (let i = 0; i < 6; i++) s.appendLine('gaps.jsonl', { n: i });
      s.writeHeartbeat({ t: now });
      // Three lines did not fit, and the heartbeat did not fit: the heartbeat is no line, it has its own count.
      expect(s.linesRefused).toBe(3);
      expect(s.heartbeatsRefused).toBe(1);
      expect(lost).toEqual(['gaps.jsonl', 'gaps.jsonl', 'gaps.jsonl']);
      expect(logs.filter((l) => l === 'file-queue-full')).toHaveLength(1);
    } finally {
      release();
      vi.restoreAllMocks();
    }
    await s.drain();
    s.appendLine('gaps.jsonl', { n: 9 });
    await s.drain();
    expect(s.linesRefused).toBe(3);
    expect(s.heartbeatsRefused).toBe(1);
    expect(fs.readFileSync(path.join(dir, 'gaps.jsonl'), 'utf8')).toBe('{"n":0}\n{"n":1}\n{"n":2}\n{"n":9}\n');
  });
});

describe('HourlyGzipSink recovery leaves a growing tmp file alone', { timeout: 30_000 }, () => {
  const day = () => path.join(dir, '2026-11-11');

  it('a tmp file that is still written to is not renamed and raises no gap, a static one is recovered', async () => {
    fs.mkdirSync(day(), { recursive: true });
    const busy = path.join(day(), 'lighter-1s-12.jsonl.gz.1700.1.tmp');
    const idle = path.join(day(), 'binance-1s-12.jsonl.gz.1700.2.tmp');
    fs.writeFileSync(busy, 'a');
    fs.writeFileSync(idle, 'b');
    let running = true;
    const writer = setInterval(() => {
      if (running) fs.appendFileSync(busy, 'more');
    }, 20);
    try {
      const recovered = await sink({ liveFileWindowMs: 300 }).recoverStale();
      expect(recovered).toHaveLength(1);
    } finally {
      running = false;
      clearInterval(writer);
    }
    expect(fs.existsSync(busy)).toBe(true);
    expect(fs.existsSync(idle)).toBe(false);
    expect(gaps).toEqual([expect.objectContaining({ reason: 'crashed-file', stream: 'binance-1s' })]);
    expect(logs).toContain('recover-skipped-live');
  });

  it('a tmp file of a writer that died moments ago is recovered after one window', async () => {
    fs.mkdirSync(day(), { recursive: true });
    fs.writeFileSync(path.join(day(), 'lighter-1s-12.jsonl.gz.1700.1.tmp'), 'cut off');
    const started = Date.now();
    expect(await sink({ liveFileWindowMs: 200 }).recoverStale()).toHaveLength(1);
    expect(Date.now() - started).toBeGreaterThanOrEqual(190);
    expect(names()).toEqual([`lighter-1s-12.jsonl.gz.1700.1.crashed-${now}`]);
  });

  it('a file older than the window is recovered without waiting', async () => {
    fs.mkdirSync(day(), { recursive: true });
    const old = path.join(day(), 'lighter-1s-12.jsonl.gz.1700.1.tmp');
    fs.writeFileSync(old, 'cut off');
    const past = new Date(Date.now() - 60_000);
    fs.utimesSync(old, past, past);
    const started = Date.now();
    expect(await sink({ liveFileWindowMs: 5_000 }).recoverStale()).toHaveLength(1);
    expect(Date.now() - started).toBeLessThan(2_000);
  });
});

describe('HourlyGzipSink parts ledger', { timeout: 30_000 }, () => {
  const ledger = () =>
    fs
      .readFileSync(path.join(dir, 'parts.jsonl'), 'utf8')
      .split('\n')
      .filter(Boolean)
      .map((l) => JSON.parse(l) as Record<string, unknown>);
  const sha = (f: string) => crypto.createHash('sha256').update(zlib.gunzipSync(fs.readFileSync(f))).digest('hex');

  it('writes nothing by default', async () => {
    const s = sink();
    s.write('lighter-1s', H12 + 1_000, { n: 1 });
    await s.closeAll();
    expect(fs.existsSync(path.join(dir, 'parts.jsonl'))).toBe(false);
  });

  it('lists every published part with its row count and the sha256 of its decompressed content', async () => {
    const first = sink({ partsLedger: true });
    first.write('lighter-1s', H12 + 1_000, { n: 1 });
    first.write('lighter-1s', H12 + 2_000, { n: 2 });
    first.write('lighter-canary', H12 + 2_500, { n: 9 });
    await first.closeAll();
    now += 1_000;
    const second = sink({ partsLedger: true });
    second.write('lighter-1s', H12 + 9_000, { n: 3 });
    await second.closeAll();

    const entries = ledger();
    const mine = entries.filter((e) => e.stream === 'lighter-1s');
    expect(mine).toEqual([
      { t: expect.any(Number), stream: 'lighter-1s', hour: H12, file: '2026-11-11/lighter-1s-12.jsonl.gz', rows: 2, sha256: sha(file('lighter-1s', H12)) },
      {
        t: expect.any(Number),
        stream: 'lighter-1s',
        hour: H12,
        file: '2026-11-11/lighter-1s-12.part2.jsonl.gz',
        rows: 1,
        sha256: sha(partFilePath(file('lighter-1s', H12), 2)),
      },
    ]);
    expect(entries.filter((e) => e.stream === 'lighter-canary')).toHaveLength(1);
    expect(mine[0].sha256).not.toBe(mine[1].sha256);
  });

  it('lists a failed or abandoned stream not at all, and a part it cannot read back without content', async () => {
    const failed = sink({ partsLedger: true }, dir, failing());
    failed.write('lighter-1s', H12 + 1_000, { n: 1 });
    await failed.closeAll();
    expect(fs.existsSync(path.join(dir, 'parts.jsonl'))).toBe(false);

    const s = sink({ partsLedger: true });
    s.write('lighter-1s', H12 + 3_000, { n: 2 });
    const realCreate = fs.createReadStream;
    vi.spyOn(fs, 'createReadStream').mockImplementation(((target: fs.PathLike, ...rest: unknown[]) => {
      if (String(target).endsWith('.jsonl.gz')) throw new Error('EIO: i/o error');
      return (realCreate as (...args: unknown[]) => unknown)(target, ...rest);
    }) as typeof fs.createReadStream);
    await s.closeAll();
    vi.restoreAllMocks();
    expect(ledger()).toEqual([
      { t: expect.any(Number), stream: 'lighter-1s', hour: H12, file: expect.stringContaining('lighter-1s-12'), rows: null, sha256: null },
    ]);
    expect(logs).toContain('part-hash-error');
    expect(fs.existsSync(file('lighter-1s', H12)) || fs.readdirSync(path.join(dir, '2026-11-11')).some((n) => n.endsWith('.jsonl.gz'))).toBe(true);
  });
});
