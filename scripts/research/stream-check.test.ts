// @vitest-environment node
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { Readable } from 'node:stream';
import zlib from 'node:zlib';

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  CANARY_JUDGED_LIMIT_MS,
  CANARY_STALE_AFTER_MS,
  CANARY_STREAM,
  DATA_STREAM,
  STALE_AFTER_MS,
  TICK_MS,
  TOPIC_PREFIX,
  type RecorderGap,
  type UniverseLine,
} from './bybit-liquidation-recorder';
import {
  buildReport,
  formatReport,
  main,
  FrameClusters,
  parseArgs,
  scanDataFile,
  silencesOfRuns,
  unexplainedSilences,
} from './stream-check';

const HOUR_MS = 3_600_000;
const H10 = Date.UTC(2026, 11, 5, 10, 0, 0);
const H11 = H10 + HOUR_MS;
const H12 = H11 + HOUR_MS;

let dir: string;

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), 'stream-check-'));
  writeBeat(H12 + 100 * HOUR_MS);
});

/** The recorder's heartbeat: how far the files account for. */
function writeBeat(coveredUntil: number | null): void {
  fs.writeFileSync(path.join(dir, 'heartbeat.json'), JSON.stringify({ t: H12 + 100 * HOUR_MS, coveredUntil }));
}

afterEach(() => {
  vi.restoreAllMocks();
  fs.rmSync(dir, { recursive: true, force: true });
});

function dayFolder(ms: number): string {
  return new Date(ms).toISOString().slice(0, 10);
}

function hourStr(ms: number): string {
  return new Date(ms).toISOString().slice(11, 13);
}

function writeGzLines(relPath: string, lines: string[]): void {
  const full = path.join(dir, relPath);
  fs.mkdirSync(path.dirname(full), { recursive: true });
  const body = lines.length > 0 ? `${lines.join('\n')}\n` : '';
  fs.writeFileSync(full, zlib.gzipSync(Buffer.from(body, 'utf8')));
}

function writeDataFile(
  hourStart: number,
  rows: Array<{ t: number; conn: number; raw: string } | string>,
  part?: number
): string {
  const day = dayFolder(hourStart);
  const hh = hourStr(hourStart);
  const suffix = part && part > 1 ? `.part${part}` : '';
  const relPath = `${day}/${DATA_STREAM}-${hh}${suffix}.jsonl.gz`;
  const lines = rows.map((r) => (typeof r === 'string' ? r : JSON.stringify(r)));
  writeGzLines(relPath, lines);
  return relPath;
}

function appendJsonl(fileName: string, rows: object[]): void {
  const full = path.join(dir, fileName);
  fs.mkdirSync(path.dirname(full), { recursive: true });
  const content = rows.map((r) => JSON.stringify(r)).join('\n') + '\n';
  fs.appendFileSync(full, content, 'utf8');
}

function liqFrame(t: number, conn: number, items: Array<{ s: string; T: number }>): { t: number; conn: number; raw: string } {
  const symbol = items[0]?.s ?? 'BTCUSDT';
  return {
    t,
    conn,
    raw: JSON.stringify({
      topic: `${TOPIC_PREFIX}${symbol}`,
      type: 'snapshot',
      ts: t,
      data: items.map((it) => ({ T: it.T, s: it.s, S: 'Buy', v: '1', p: '100' })),
    }),
  };
}

/** A subscription reply: stored as a row and counted as a frame, but it shows only that the socket answers. */
function ackFrame(t: number, conn: number): { t: number; conn: number; raw: string } {
  return { t, conn, raw: JSON.stringify({ op: 'subscribe', success: true, req_id: 'x' }) };
}

/** A valid liquidation frame of BTCUSDT: the evidence of a live feed (and of a recorded hour). */
function liveFrame(t: number, conn: number): { t: number; conn: number; raw: string } {
  return liqFrame(t, conn, [{ s: 'BTCUSDT', T: t }]);
}

function realPong(t: number, conn: number): { t: number; conn: number; raw: string } {
  return { t, conn, raw: JSON.stringify({ success: true, ret_msg: 'pong', conn_id: 'c1', op: 'ping' }) };
}

function canaryRows(start: number, end: number, conn: number, stepMs = 5_000): Array<{ t: number; conn: number }> {
  const out: Array<{ t: number; conn: number }> = [];
  for (let t = start + 1_000; t < end; t += stepMs) out.push({ t, conn });
  return out;
}

function writeCanaryFile(hourStart: number, rows: Array<{ t: number; conn: number } | string>, part?: number): string {
  const suffix = part && part > 1 ? `.part${part}` : '';
  const relPath = `${dayFolder(hourStart)}/${CANARY_STREAM}-${hourStr(hourStart)}${suffix}.jsonl.gz`;
  writeGzLines(relPath, rows.map((r) => (typeof r === 'string' ? r : JSON.stringify(r))));
  return relPath;
}

function regularFrames(start: number, end: number, conn: number, stepMs = 20_000): Array<{ t: number; conn: number; raw: string }> {
  const out: Array<{ t: number; conn: number; raw: string }> = [];
  for (let t = start + 10_000; t < end; t += stepMs) {
    out.push(liveFrame(t, conn));
  }
  return out;
}

describe('unexplainedSilences', () => {
  const start = H10;
  const end = H11;

  it('reports the whole window when there are no frames and no gaps', async () => {
    expect(unexplainedSilences([], [], start, end, STALE_AFTER_MS)).toEqual([
      { from: start, to: end, ms: HOUR_MS },
    ]);
  });

  it('reports none when frames arrive every 20 s', async () => {
    const times: number[] = [];
    for (let t = start + 10_000; t < end; t += 20_000) {
      times.push(t);
    }
    expect(unexplainedSilences(times, [], start, end, STALE_AFTER_MS)).toEqual([]);
  });

  it('reports none for a 10 minute hole fully covered by one gap', async () => {
    const holeStart = start + 10 * 60_000;
    const holeEnd = holeStart + 10 * 60_000;
    const allTimes: number[] = [];
    for (let t = start + 20_000; t <= holeStart; t += 20_000) allTimes.push(t);
    for (let t = holeEnd; t < end; t += 20_000) allTimes.push(t);
    expect(
      unexplainedSilences(allTimes, [{ from: holeStart, to: holeEnd }], start, end, STALE_AFTER_MS)
    ).toEqual([]);
  });

  it('reports none for a 10 minute hole covered by two touching gaps', async () => {
    const holeStart = start + 10 * 60_000;
    const mid = holeStart + 5 * 60_000;
    const holeEnd = holeStart + 10 * 60_000;
    const allTimes: number[] = [];
    for (let t = start + 20_000; t <= holeStart; t += 20_000) allTimes.push(t);
    for (let t = holeEnd; t < end; t += 20_000) allTimes.push(t);
    expect(
      unexplainedSilences(
        allTimes,
        [
          { from: holeStart, to: mid },
          { from: mid, to: holeEnd },
        ],
        start,
        end,
        STALE_AFTER_MS
      )
    ).toEqual([]);
  });

  it('reports the 5 minute uncovered middle piece of a 15 minute hole', async () => {
    const holeStart = start + 10 * 60_000;
    const g1End = holeStart + 5 * 60_000;
    const g2Start = g1End + 5 * 60_000;
    const holeEnd = g2Start + 5 * 60_000;
    const allTimes: number[] = [];
    for (let t = start + 20_000; t <= holeStart; t += 20_000) allTimes.push(t);
    for (let t = holeEnd; t < end; t += 20_000) allTimes.push(t);
    expect(
      unexplainedSilences(
        allTimes,
        [
          { from: holeStart, to: g1End },
          { from: g2Start, to: holeEnd },
        ],
        start,
        end,
        STALE_AFTER_MS
      )
    ).toEqual([{ from: g1End, to: g2Start, ms: 5 * 60_000 }]);
  });

  it('does not report an uncovered piece of exactly maxSilenceMs', async () => {
    const holeStart = start + 10 * 60_000;
    const gapStart = holeStart + STALE_AFTER_MS;
    const holeEnd = holeStart + 5 * 60_000;
    const allTimes: number[] = [];
    for (let t = start + 20_000; t <= holeStart; t += 20_000) allTimes.push(t);
    for (let t = holeEnd; t < end; t += 20_000) allTimes.push(t);
    expect(
      unexplainedSilences(allTimes, [{ from: gapStart, to: holeEnd }], start, end, STALE_AFTER_MS)
    ).toEqual([]);
  });

  it('reports silence before the first frame and after the last frame', async () => {
    const first = start + 120_000;
    const last = end - 120_000;
    const times: number[] = [];
    for (let t = first; t <= last; t += 20_000) times.push(t);
    expect(unexplainedSilences(times, [], start, end, STALE_AFTER_MS)).toEqual([
      { from: start, to: first, ms: 120_000 },
      { from: last, to: end, ms: 120_000 },
    ]);
  });
});

describe('buildReport', () => {
  it('computes exact per-hour counts, part files, lag percentiles, and ok: true for a two-hour two-connection window', async () => {
    const universe: UniverseLine[] = [
      { t: H10, event: 'universe', symbols: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'], added: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'], removed: [], rejected: [] },
      { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT', 'ETHUSDT'] },
      { t: H10, event: 'subscribed', conn: 1, symbols: ['SOLUSDT'] },
    ];
    appendJsonl('universe.jsonl', universe);

    // The proof of life of both connections is their canary rows. Control replies are stored too and counted as
    // frames, but they prove nothing.
    for (const h of [H10, H11]) {
      writeCanaryFile(h, [...canaryRows(h, h + HOUR_MS, 0), ...canaryRows(h, h + HOUR_MS, 1)]);
    }

    // Hour 10: liquidation frames with known lags:
    // lags: 10, 20, 30, 40, 50, 60, 70, 80, 90, 100 (count=10 => min=10, p50=50, p90=90, p99=100, max=100)
    const h10Acks = [ackFrame(H10 + 5_000, 0), ackFrame(H10 + 5_000, 1)];
    const h10Liq = [
      liqFrame(H10 + 15_000, 0, [
        { s: 'BTCUSDT', T: H10 + 15_000 - 10 },
        { s: 'ETHUSDT', T: H10 + 15_000 - 20 },
      ]),
      liqFrame(H10 + 25_000, 0, [
        { s: 'BTCUSDT', T: H10 + 25_000 - 30 },
      ]),
      liqFrame(H10 + 35_000, 1, [
        { s: 'SOLUSDT', T: H10 + 35_000 - 40 },
        { s: 'SOLUSDT', T: H10 + 35_000 - 50 },
      ]),
    ];
    writeDataFile(H10, [...h10Acks, ...h10Liq]);

    // Hour 11: main file has first half + part2 has second half
    const mid = H11 + 30 * 60_000;
    const h11MainRows = [
      liqFrame(H11 + 15_000, 0, [
        { s: 'BTCUSDT', T: H11 + 15_000 - 60 },
        { s: 'BTCUSDT', T: H11 + 15_000 - 70 },
      ]),
    ];
    const h11PartRows = [
      ackFrame(mid + 1_000, 1),
      liqFrame(H11 + 45 * 60_000 + 5_000, 1, [
        { s: 'SOLUSDT', T: H11 + 45 * 60_000 + 5_000 - 80 },
        { s: 'SOLUSDT', T: H11 + 45 * 60_000 + 5_000 - 90 },
        { s: 'SOLUSDT', T: H11 + 45 * 60_000 + 5_000 - 100 },
      ]),
    ];
    writeDataFile(H11, h11MainRows);
    writeDataFile(H11, h11PartRows, 2);

    const report = await buildReport(dir, H10, H12, STALE_AFTER_MS);
    expect(report.problems).toEqual([]);
    expect(report.ok).toBe(true);
    expect(report.hours).toEqual([
      {
        hour: new Date(H10).toISOString(),
        files: 1,
        frames: 5,
        dataFrames: 3,
        liquidations: 5,
        symbols: 3,
        unpublished: [],
        misfiled: 0,
        duplicates: [],
        firstFrame: H10 + 5_000,
        lastFrame: H10 + 35_000,
        longestPauseMs: 10_000,
      },
      {
        hour: new Date(H11).toISOString(),
        files: 2,
        frames: 3,
        dataFrames: 2,
        liquidations: 5,
        symbols: 2,
        unpublished: [],
        misfiled: 0,
        duplicates: [],
        firstFrame: H11 + 15_000,
        lastFrame: H11 + 45 * 60_000 + 5_000,
        longestPauseMs: 15 * 60_000 + 4_000,
      },
    ]);
    expect(report.totals).toEqual({ frames: 8, liquidations: 10, symbols: 3, badRows: 0 });
    expect(report.lagMs).toEqual({
      count: 10,
      min: 10,
      p50: 50,
      p90: 90,
      p99: 100,
      max: 100,
    });
    expect(report.unexplained).toEqual([]);
    expect(report.neverSubscribed).toEqual([]);
    expect(report.failedSymbols).toEqual([]);
    expect(report.connections).toEqual([
      { conn: 0, frames: 4, firstFrame: H10 + 5_000, lastFrame: H11 + 15_000 },
      { conn: 1, frames: 4, firstFrame: H10 + 5_000, lastFrame: H11 + 45 * 60_000 + 5_000 },
    ]);
    expect(report.bytes.total).toBeGreaterThan(0);
    expect(report.bytes.byDay[dayFolder(H10)]).toBeGreaterThan(0);
  });

  it('treats a missing hour file for one connection as unexplained unless covered by process-start (conn: null), and not by subscribe-failed', async () => {
    const universe: UniverseLine[] = [
      { t: H10, event: 'universe', symbols: ['BTCUSDT', 'SOLUSDT'], added: ['BTCUSDT', 'SOLUSDT'], removed: [], rejected: [] },
      { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT'] },
      { t: H10, event: 'subscribed', conn: 1, symbols: ['SOLUSDT'] },
    ];
    appendJsonl('universe.jsonl', universe);

    // Hour 10 has both connections; Hour 11 has only conn 0 (conn 1 is missing for the entire hour 11).
    writeDataFile(H10, [...regularFrames(H10, H11, 0), ...regularFrames(H10, H11, 1)]);
    writeDataFile(H11, regularFrames(H11, H12, 0));

    const rMissing = await buildReport(dir, H10, H12, STALE_AFTER_MS);
    expect(rMissing.ok).toBe(false);
    expect(rMissing.unexplained).toEqual([
      { conn: 1, from: H11 - 10_000, to: H12, ms: HOUR_MS + 10_000 },
    ]);

    // Adding a subscribe-failed gap over it does NOT explain the silence.
    const subFailedGap: RecorderGap = {
      t: H12,
      reason: 'subscribe-failed',
      conn: 1,
      symbols: ['SOLUSDT'],
      from: H11 - 10_000,
      to: H12,
    };
    fs.writeFileSync(path.join(dir, 'gaps.jsonl'), `${JSON.stringify(subFailedGap)}\n`);
    const rSubFailed = await buildReport(dir, H10, H12, STALE_AFTER_MS);
    expect(rSubFailed.ok).toBe(false);
    expect(rSubFailed.unexplained).toEqual([
      { conn: 1, from: H11 - 10_000, to: H12, ms: HOUR_MS + 10_000 },
    ]);

    // Adding a process-start gap with conn: null over it makes it explained.
    const startGap: RecorderGap = {
      t: H12,
      reason: 'process-start',
      conn: null,
      symbols: null,
      from: H11 - 10_000,
      to: H12,
    };
    fs.writeFileSync(path.join(dir, 'gaps.jsonl'), `${JSON.stringify(startGap)}\n`);
    const rExplained = await buildReport(dir, H10, H12, STALE_AFTER_MS);
    expect(rExplained.unexplained).toEqual([]);
    expect(rExplained.ok).toBe(true);
  });

  it('does not expect a connection before its first subscribed line', async () => {
    const lateStart = H10 + 30 * 60_000;
    appendJsonl('universe.jsonl', [
      { t: H10, event: 'universe', symbols: ['BTCUSDT', 'SOLUSDT'], added: ['BTCUSDT', 'SOLUSDT'], removed: [], rejected: [] },
      { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT'] },
      { t: lateStart, event: 'subscribed', conn: 1, symbols: ['SOLUSDT'] },
    ] satisfies UniverseLine[]);

    writeDataFile(H10, [
      ...regularFrames(H10, H11, 0),
      ...regularFrames(lateStart, H11, 1),
    ]);

    const report = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(report.unexplained).toEqual([]);
    expect(report.ok).toBe(true);
  });

  it('marks ok false for .crashed-123, bad row, neverSubscribed, failedSymbols, and handles equal subscribe/fail times and crashed-file stream filter', async () => {
    appendJsonl('universe.jsonl', [
      { t: H10, event: 'universe', symbols: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'XRPUSDT'], added: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'XRPUSDT'], removed: [], rejected: [] },
      { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'] },
    ] satisfies UniverseLine[]);

    const baseFrames = regularFrames(H10, H11, 0);
    writeDataFile(H10, baseFrames);

    // Baseline: XRPUSDT is neverSubscribed -> ok false
    let r = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(r.neverSubscribed).toEqual(['XRPUSDT']);
    expect(r.ok).toBe(false);

    // Subscribe XRPUSDT; test failedSymbols when subscribe-failed to > subscribed t
    const tSubXrp = H10 + 60_000;
    const tFailAfter = H10 + 120_000;
    appendJsonl('universe.jsonl', [
      { t: tSubXrp, event: 'subscribed', conn: 0, symbols: ['XRPUSDT'] },
    ] satisfies UniverseLine[]);
    const gapFail: RecorderGap = {
      t: tFailAfter,
      reason: 'subscribe-failed',
      conn: 0,
      symbols: ['ETHUSDT'],
      from: H10 + 10_000,
      to: tFailAfter,
    };
    fs.writeFileSync(path.join(dir, 'gaps.jsonl'), `${JSON.stringify(gapFail)}\n`);
    r = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(r.neverSubscribed).toEqual([]);
    expect(r.failedSymbols).toEqual(['ETHUSDT']);
    expect(r.ok).toBe(false);

    // A subscribe-failed gap whose `to` equals a later-written subscribed line leaves the symbol out of failedSymbols.
    appendJsonl('universe.jsonl', [
      { t: tFailAfter, event: 'subscribed', conn: 0, symbols: ['ETHUSDT'] },
    ] satisfies UniverseLine[]);
    r = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(r.failedSymbols).toEqual([]);
    // Accepted in the end, but refused for 110 s of the window.
    expect(r.refused).toEqual([{ symbol: 'ETHUSDT', ms: 110_000 }]);
    expect(r.ok).toBe(false);

    // A bad row makes ok false
    writeDataFile(H10, [...baseFrames, 'not json']);
    r = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(r.totals.badRows).toBe(1);
    expect(r.ok).toBe(false);

    // Restore clean data file, add .crashed-123 file -> ok false
    writeDataFile(H10, baseFrames);
    const crashedPath = path.join(dir, `${dayFolder(H10)}/${DATA_STREAM}-${hourStr(H10)}.jsonl.gz.1.1.crashed-123`);
    fs.writeFileSync(crashedPath, 'partial');
    r = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(r.hours[0].unpublished.length).toBe(1);
    expect(r.ok).toBe(false);

    // Remove crashed file, create a silence in data and test crashed-file stream filter
    fs.rmSync(crashedPath);
    const silenceMid = H10 + 20 * 60_000;
    const silenceEnd = H10 + 30 * 60_000;
    writeDataFile(H10, [
      ...regularFrames(H10, silenceMid + 10_000, 0),
      ...regularFrames(silenceEnd - 10_000, H11, 0),
    ]);
    const instGap: RecorderGap = {
      t: silenceEnd,
      reason: 'crashed-file',
      conn: null,
      symbols: null,
      from: silenceMid,
      to: silenceEnd,
      stream: 'bybit-instruments',
    };
    fs.writeFileSync(path.join(dir, 'gaps.jsonl'), `${JSON.stringify(instGap)}\n`);
    r = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(r.unexplained.length).toBe(1);
    expect(r.ok).toBe(false);

    const dataGap: RecorderGap = {
      ...instGap,
      stream: 'bybit-liquidation',
    };
    fs.writeFileSync(path.join(dir, 'gaps.jsonl'), `${JSON.stringify(dataGap)}\n`);
    r = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(r.unexplained).toEqual([]);
    expect(r.ok).toBe(true);
  });
});

describe('parseArgs', () => {
  it('computes default to and from around the 120s grace boundary', async () => {
    const nowBefore = Date.UTC(2026, 11, 5, 12, 1, 0);
    const a1 = parseArgs(['--dir', '/tmp/x'], nowBefore);
    expect(a1.to).toBe(Date.UTC(2026, 11, 5, 11, 0, 0));
    expect(a1.from).toBe(a1.to - 24 * HOUR_MS);
    // The recorder's own canary limit: a feed it accepts is not called silent here.
    expect(a1.maxSilenceMs).toBe(CANARY_JUDGED_LIMIT_MS);
    expect(a1.maxSilenceMs).toBeGreaterThanOrEqual(CANARY_STALE_AFTER_MS);
    expect(a1.json).toBe(false);

    const nowAt = Date.UTC(2026, 11, 5, 12, 2, 0);
    const a2 = parseArgs(['--dir', '/tmp/x'], nowAt);
    expect(a2.to).toBe(Date.UTC(2026, 11, 5, 12, 0, 0));
    expect(a2.from).toBe(a2.to - 24 * HOUR_MS);
  });

  it('throws on every invalid case in rule 1', async () => {
    const now = Date.UTC(2026, 11, 5, 12, 5, 0);
    expect(() => parseArgs([], now)).toThrow();
    expect(() => parseArgs(['--dir'], now)).toThrow();
    expect(() => parseArgs(['--dir', '/tmp/x', '--unknown'], now)).toThrow();
    expect(() => parseArgs(['--dir', '/tmp/x', 'positional'], now)).toThrow();
    expect(() => parseArgs(['--dir', '/tmp/x', '--from'], now)).toThrow();
    expect(() => parseArgs(['--dir', '/tmp/x', '--from', '2026-12-05T10:00:00'], now)).toThrow();
    expect(() => parseArgs(['--dir', '/tmp/x', '--to', 'not-a-dateZ'], now)).toThrow();
    expect(() => parseArgs(['--dir', '/tmp/x', '--from', '2026-02-30T10:00:00Z'], now)).toThrow();
    expect(() =>
      parseArgs(['--dir', '/tmp/x', '--from', '2026-12-05T11:00:00Z', '--to', '2026-12-05T11:00:00Z'], now)
    ).toThrow();
    expect(() =>
      parseArgs(['--dir', '/tmp/x', '--from', '2026-12-05T12:00:00Z', '--to', '2026-12-05T11:00:00Z'], now)
    ).toThrow();
    expect(() => parseArgs(['--dir', '/tmp/x', '--max-silence-ms'], now)).toThrow();
    expect(() => parseArgs(['--dir', '/tmp/x', '--max-silence-ms', '999'], now)).toThrow();
    expect(() => parseArgs(['--dir', '/tmp/x', '--max-silence-ms', '1000.5'], now)).toThrow();
    expect(() => parseArgs(['--dir', '/tmp/x', '--max-silence-ms', 'abc'], now)).toThrow();
  });
});

describe('main and formatReport', () => {
  it('returns 0 when ok, 2 when not ok, and 1 on bad args or unreadable folder', async () => {
    const logSpy = vi.spyOn(console, 'log').mockImplementation(() => undefined);
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => undefined);

    // 1 on bad args
    expect(await main(['--unknown'])).toBe(1);
    expect(errSpy).toHaveBeenCalledTimes(1);

    // 1 on missing folder
    errSpy.mockClear();
    expect(
      await main([
        '--dir',
        path.join(dir, 'does-not-exist'),
        '--from',
        new Date(H10).toISOString(),
        '--to',
        new Date(H11).toISOString(),
      ])
    ).toBe(1);
    expect(errSpy).toHaveBeenCalledTimes(1);

    // 2 when not ok (empty folder -> 0 frames)
    logSpy.mockClear();
    expect(
      await main([
        '--dir',
        dir,
        '--from',
        new Date(H10).toISOString(),
        '--to',
        new Date(H11).toISOString(),
      ])
    ).toBe(2);
    expect(String(logSpy.mock.calls[0]?.[0] ?? '')).toContain('RESULT: NOT OK');

    // 0 when ok (and test --json)
    appendJsonl('universe.jsonl', [
      { t: H10, event: 'universe', symbols: ['BTCUSDT'], added: ['BTCUSDT'], removed: [], rejected: [] },
      { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT'] },
    ] satisfies UniverseLine[]);
    writeDataFile(H10, regularFrames(H10, H11, 0));

    logSpy.mockClear();
    expect(
      await main([
        '--dir',
        dir,
        '--from',
        new Date(H10).toISOString(),
        '--to',
        new Date(H11).toISOString(),
      ])
    ).toBe(0);
    const textOut = String(logSpy.mock.calls[0]?.[0] ?? '');
    expect(textOut).toContain('RESULT: OK');
    expect(formatReport(await buildReport(dir, H10, H11, STALE_AFTER_MS))).toBe(textOut);

    logSpy.mockClear();
    expect(
      await main([
        '--dir',
        dir,
        '--from',
        new Date(H10).toISOString(),
        '--to',
        new Date(H11).toISOString(),
        '--json',
      ])
    ).toBe(0);
    const parsed = JSON.parse(String(logSpy.mock.calls[0]?.[0] ?? '{}'));
    expect(parsed.ok).toBe(true);
  });
});

describe('buildReport coverage edges', () => {
  const twoConnections: UniverseLine[] = [
    { t: H10, event: 'universe', symbols: ['BTCUSDT', 'SOLUSDT'], added: ['BTCUSDT', 'SOLUSDT'], removed: [], rejected: [] },
    { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT'] },
    { t: H10, event: 'subscribed', conn: 1, symbols: ['SOLUSDT'] },
  ];

  it('does not let a gap of another connection explain a silence', async () => {
    appendJsonl('universe.jsonl', twoConnections);
    const half = H10 + 30 * 60_000;
    writeDataFile(H10, [...regularFrames(H10, half, 0), ...regularFrames(H10, H11, 1)]);
    appendJsonl('gaps.jsonl', [
      { t: H11, reason: 'disconnect', conn: 1, symbols: ['SOLUSDT'], from: half - 20_000, to: H11 },
    ] satisfies RecorderGap[]);

    const report = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(report.unexplained.map((s) => s.conn)).toEqual([0]);
    expect(report.ok).toBe(false);
  });

  it('reports a subscribed connection that has no frame at all', async () => {
    appendJsonl('universe.jsonl', twoConnections);
    writeDataFile(H10, regularFrames(H10, H11, 0));

    const report = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(report.unexplained).toEqual([{ conn: 1, from: H10, to: H11, ms: HOUR_MS }]);
    expect(report.connections[1]).toEqual({ conn: 1, frames: 0, firstFrame: null, lastFrame: null });
    expect(report.ok).toBe(false);
  });

  it('counts a row at the window start and not one at the window end', async () => {
    appendJsonl('universe.jsonl', twoConnections.slice(0, 2));
    const end = H10 + 30 * 60_000;
    const middle = regularFrames(H10, end, 0);
    writeDataFile(H10, [liveFrame(H10, 0), ...middle, liveFrame(end, 0)]);

    const report = await buildReport(dir, H10, end, STALE_AFTER_MS);
    expect(report.totals.frames).toBe(middle.length + 1);
    expect(report.totals.badRows).toBe(0);
  });
});

describe('buildReport refuses to vouch for what it cannot see', () => {
  const run: UniverseLine[] = [
    { t: H10, event: 'start', carriedFrom: null },
    { t: H10, event: 'universe', symbols: ['BTCUSDT'], added: ['BTCUSDT'], removed: [], rejected: [] },
    { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT'] },
  ];
  const wholeHour = () => writeDataFile(H10, regularFrames(H10, H11, 0));
  const report = async () => await buildReport(dir, H10, H11, STALE_AFTER_MS);

  it('passes a whole hour with a heartbeat that reaches the window end', async () => {
    appendJsonl('universe.jsonl', run);
    wholeHour();
    writeBeat(H11);
    expect((await report())).toMatchObject({ ok: true, problems: [], refused: [], unexplained: [], coveredUntil: H11 });
  });

  it('reports a window that starts before the first recording', async () => {
    const late = H10 + 30 * 60_000;
    appendJsonl('universe.jsonl', run.map((line) => ({ ...line, t: late })));
    writeDataFile(H10, regularFrames(late, H11, 0));
    expect((await report()).unexplained).toEqual([{ conn: null, from: H10, to: late + 10_000, ms: late + 10_000 - H10 }]);
    expect((await report()).ok).toBe(false);
  });

  it.each([
    ['short of the window end', H11 - 1, `coverage recorded only up to ${new Date(H11 - 1).toISOString()}`],
    ['null', null, 'coverage recorded only up to none'],
  ])('refuses a heartbeat that is %s', async (_name, coveredUntil, problem) => {
    appendJsonl('universe.jsonl', run);
    wholeHour();
    writeBeat(coveredUntil);
    expect((await report())).toMatchObject({ ok: false, problems: [problem] });
  });

  it('refuses a missing heartbeat and a missing universe record', async () => {
    wholeHour();
    fs.rmSync(path.join(dir, 'heartbeat.json'));
    expect((await report())).toMatchObject({ ok: false, problems: ['no universe record', 'no readable heartbeat.json'] });
  });

  it('counts unreadable lines of gaps.jsonl and universe.jsonl as bad rows', async () => {
    appendJsonl('universe.jsonl', run);
    wholeHour();
    fs.writeFileSync(path.join(dir, 'gaps.jsonl'), '{"reason":\n{"reason":"stale","from":"x","to":1}\n');
    fs.appendFileSync(path.join(dir, 'universe.jsonl'), 'torn\n');
    expect((await report())).toMatchObject({ ok: false, totals: { badRows: 3 } });
  });

  it('lists a symbol that was refused for longer than the silence limit, though it was accepted later', async () => {
    appendJsonl('universe.jsonl', [...run, { t: H10 + 59 * 60_000, event: 'subscribed', conn: 0, symbols: ['BTCUSDT'] }]);
    wholeHour();
    appendJsonl('gaps.jsonl', [
      { t: H10, reason: 'subscribe-failed', conn: 0, symbols: ['BTCUSDT'], from: H10, to: H10 + 5 * 60_000 },
      { t: H10, reason: 'subscribe-failed', conn: 0, symbols: ['BTCUSDT'], from: H10 + 4 * 60_000, to: H10 + 59 * 60_000 },
    ] satisfies RecorderGap[]);
    expect((await report())).toMatchObject({ ok: false, refused: [{ symbol: 'BTCUSDT', ms: 59 * 60_000 }], failedSymbols: [] });
  });

  it('does not count a subscription of an earlier run', async () => {
    const restart = H10 + 30 * 60_000;
    appendJsonl('universe.jsonl', [
      ...run,
      { t: restart, event: 'start', carriedFrom: restart },
      { t: restart, event: 'universe', symbols: ['BTCUSDT'], added: ['BTCUSDT'], removed: [], rejected: [] },
    ] satisfies UniverseLine[]);
    wholeHour();
    expect((await report())).toMatchObject({ ok: false, neverSubscribed: ['BTCUSDT'] });
  });

  it('does not report the symbols of a run that restarted moments before the window end', async () => {
    const restart = H11 - 1_250;
    appendJsonl('universe.jsonl', [
      ...run,
      { t: restart, event: 'start', carriedFrom: restart },
      // The new run read its list only after the window had ended.
      { t: H11 + 1_750, event: 'universe', symbols: ['BTCUSDT'], added: ['BTCUSDT'], removed: [], rejected: [] },
    ] satisfies UniverseLine[]);
    wholeHour();
    writeBeat(H11);
    expect((await report())).toMatchObject({ ok: true, neverSubscribed: [], unexplained: [] });
  });

  it('does not expect a connection of an earlier run after a restart', async () => {
    const restart = H10 + 30 * 60_000;
    appendJsonl('universe.jsonl', [
      ...run,
      { t: H10, event: 'subscribed', conn: 1, symbols: ['SOLUSDT'] },
      { t: restart, event: 'start', carriedFrom: restart },
      { t: restart, event: 'universe', symbols: ['BTCUSDT'], added: ['BTCUSDT'], removed: [], rejected: [] },
      { t: restart, event: 'subscribed', conn: 0, symbols: ['BTCUSDT'] },
    ] satisfies UniverseLine[]);
    writeDataFile(H10, [...regularFrames(H10, H11, 0), ...regularFrames(H10, restart, 1)]);
    expect((await report())).toMatchObject({ ok: true, unexplained: [] });
  });

  it('forgets the symbols a connection carried before a restart', async () => {
    const restart = H10 + 10 * 60_000;
    const removed = H10 + 30 * 60_000;
    appendJsonl('universe.jsonl', [
      ...run,
      { t: H10, event: 'subscribed', conn: 1, symbols: ['XRPUSDT'] },
      { t: restart, event: 'start', carriedFrom: restart },
      { t: restart, event: 'universe', symbols: ['BTCUSDT', 'SOLUSDT'], added: ['BTCUSDT', 'SOLUSDT'], removed: [], rejected: [] },
      { t: restart, event: 'subscribed', conn: 0, symbols: ['BTCUSDT'] },
      { t: restart, event: 'subscribed', conn: 1, symbols: ['SOLUSDT'] },
      // The only symbol the second connection carries in this run leaves the list.
      { t: removed, event: 'universe', symbols: ['BTCUSDT'], added: [], removed: ['SOLUSDT'], rejected: [] },
    ] satisfies UniverseLine[]);
    writeDataFile(H10, [...regularFrames(H10, H11, 0), ...regularFrames(H10, removed, 1)]);
    expect((await report())).toMatchObject({ ok: true, unexplained: [] });
  });

  it('does not expect a connection whose symbols have all left the list', async () => {
    const removed = H10 + 30 * 60_000;
    appendJsonl('universe.jsonl', [
      ...run,
      { t: H10, event: 'subscribed', conn: 1, symbols: ['SOLUSDT'] },
      { t: removed, event: 'universe', symbols: ['BTCUSDT'], added: [], removed: ['SOLUSDT'], rejected: [] },
    ] satisfies UniverseLine[]);
    writeDataFile(H10, [...regularFrames(H10, H11, 0), ...regularFrames(H10, removed, 1)]);
    expect((await report())).toMatchObject({ ok: true, unexplained: [] });
  });

  it('does not let a row for removed symbols explain the silence of a connection', async () => {
    appendJsonl('universe.jsonl', [...run, { t: H10, event: 'subscribed', conn: 1, symbols: ['SOLUSDT'] }]);
    const half = H10 + 30 * 60_000;
    writeDataFile(H10, [...regularFrames(H10, H11, 0), ...regularFrames(H10, half, 1)]);
    appendJsonl('gaps.jsonl', [
      { t: H11, reason: 'symbol-removed', conn: 1, symbols: ['XRPUSDT'], from: half - 20_000, to: H11 },
    ] satisfies RecorderGap[]);
    expect((await report()).unexplained.map((silence) => silence.conn)).toEqual([1]);
  });

  it('refuses a crashed file beside an otherwise complete hour', async () => {
    appendJsonl('universe.jsonl', run);
    wholeHour();
    fs.writeFileSync(path.join(dir, `${dayFolder(H10)}/${DATA_STREAM}-${hourStr(H10)}.jsonl.gz.1.1.crashed-9`), 'x');
    expect((await report())).toMatchObject({ ok: false, problems: [], refused: [], unexplained: [] });
  });

  it('refuses a symbol whose last word was a refusal, however short', async () => {
    appendJsonl('universe.jsonl', run);
    wholeHour();
    const at = H10 + 60_000;
    appendJsonl('gaps.jsonl', [
      { t: at, reason: 'subscribe-failed', conn: 0, symbols: ['BTCUSDT'], from: at, to: at },
    ] satisfies RecorderGap[]);
    expect((await report())).toMatchObject({ ok: false, failedSymbols: ['BTCUSDT'], refused: [], unexplained: [] });
  });

  it('refuses a window without a single frame, even when a gap covers all of it', async () => {
    appendJsonl('universe.jsonl', run);
    appendJsonl('gaps.jsonl', [
      { t: H11, reason: 'process-start', conn: null, symbols: null, from: H10, to: H11 },
    ] satisfies RecorderGap[]);
    expect((await report())).toMatchObject({ ok: false, totals: { frames: 0 }, unexplained: [], problems: [] });
  });

  it('does not count a torn line that lies wholly before the window', async () => {
    const old = H10 - HOUR_MS;
    appendJsonl('universe.jsonl', [{ t: old, event: 'start', carriedFrom: null }] satisfies UniverseLine[]);
    fs.appendFileSync(path.join(dir, 'universe.jsonl'), '{"t":\n');
    appendJsonl('universe.jsonl', run.map((line) => ({ ...line, t: H10 - 60_000 })));
    wholeHour();
    appendJsonl('gaps.jsonl', [
      { t: old, reason: 'stale', conn: 0, symbols: ['BTCUSDT'], from: old, to: old + 1 },
    ] satisfies RecorderGap[]);
    fs.appendFileSync(path.join(dir, 'gaps.jsonl'), '{"t":\n');
    appendJsonl('gaps.jsonl', [
      { t: old + 2, reason: 'stale', conn: 0, symbols: ['BTCUSDT'], from: old + 1, to: old + 2 },
    ] satisfies RecorderGap[]);
    expect((await report())).toMatchObject({ ok: true, totals: { badRows: 0 } });
  });

  it.each([
    ['inside the silence limit of the window end', H11 - 10_000, true, []],
    ['older than the silence limit', H11 - 60_000, false, ['SOLUSDT']],
  ])('judges a symbol listed %s', async (_name, listedAt, ok, never) => {
    appendJsonl('universe.jsonl', [
      ...run,
      { t: listedAt, event: 'universe', symbols: ['BTCUSDT', 'SOLUSDT'], added: ['SOLUSDT'], removed: [], rejected: [] },
    ] satisfies UniverseLine[]);
    wholeHour();
    expect((await report())).toMatchObject({ ok, neverSubscribed: never });
  });
});


describe('buildReport judges a connection by its canary, not by pongs', () => {
  const run: UniverseLine[] = [
    { t: H10, event: 'start', carriedFrom: null },
    { t: H10, event: 'universe', symbols: ['BTCUSDT'], added: ['BTCUSDT'], removed: [], rejected: [] },
    { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT'] },
  ];
  const report = async () => await buildReport(dir, H10, H11, STALE_AFTER_MS);
  const dataWithLiquidation = (extra: Array<{ t: number; conn: number; raw: string }> = []) => [
    liqFrame(H10 + 1_000, 0, [{ s: 'BTCUSDT', T: H10 + 900 }]),
    ...extra,
  ];

  it('a connection that delivers only pongs for an hour is reported silent', async () => {
    appendJsonl('universe.jsonl', run);
    const pongs: Array<{ t: number; conn: number; raw: string }> = [];
    for (let t = H10 + 10_000; t < H11; t += 20_000) pongs.push(realPong(t, 0));
    writeDataFile(H10, dataWithLiquidation(pongs));
    writeBeat(H11);
    const r = (await report());
    expect(r.ok).toBe(false);
    expect(r.unexplained).toEqual([expect.objectContaining({ conn: 0, from: H10 + 1_000, to: H11 })]);
    // The pongs are still stored and counted as rows.
    expect(r.totals.frames).toBe(1 + pongs.length);
  });

  it('does not take the op ping or op pong frame of any venue shape for proof of life', async () => {
    appendJsonl('universe.jsonl', run);
    const shapes = [{ op: 'pong' }, { op: 'ping' }, { ret_msg: 'pong' }];
    const rows: Array<{ t: number; conn: number; raw: string }> = [];
    for (let t = H10 + 10_000, i = 0; t < H11; t += 20_000, i++) rows.push({ t, conn: 0, raw: JSON.stringify(shapes[i % 3]) });
    writeDataFile(H10, [liqFrame(H10 + 1_000, 0, [{ s: 'BTCUSDT', T: H10 + 900 }]), ...rows]);
    writeBeat(H11);
    expect((await report()).unexplained).toEqual([expect.objectContaining({ conn: 0, from: H10 + 1_000, to: H11 })]);
  });

  it('canary rows count as the frames of their connection and keep a pong-only data stream OK', async () => {
    appendJsonl('universe.jsonl', run);
    const pongs: Array<{ t: number; conn: number; raw: string }> = [];
    for (let t = H10 + 10_000; t < H11; t += 20_000) pongs.push(realPong(t, 0));
    writeDataFile(H10, dataWithLiquidation(pongs));
    writeCanaryFile(H10, canaryRows(H10, H11, 0));
    writeBeat(H11);
    const r = (await report());
    expect(r).toMatchObject({ ok: true, unexplained: [], problems: [] });
    // Canary rows are no data frames.
    expect(r.connections).toEqual([expect.objectContaining({ conn: 0, frames: 1 + pongs.length })]);
  });

  it('a canary that stops while pongs go on is an unexplained silence of that connection', async () => {
    appendJsonl('universe.jsonl', run);
    const pongs: Array<{ t: number; conn: number; raw: string }> = [];
    for (let t = H10 + 10_000; t < H11; t += 20_000) pongs.push(realPong(t, 0));
    writeDataFile(H10, dataWithLiquidation(pongs));
    const mid = H10 + 30 * 60_000;
    writeCanaryFile(H10, [...canaryRows(H10, mid, 0), ...canaryRows(mid + 5 * 60_000, H11, 0)]);
    writeBeat(H11);
    const r = (await report());
    expect(r.ok).toBe(false);
    expect(r.unexplained).toEqual([expect.objectContaining({ conn: 0, from: expect.any(Number), to: expect.any(Number) })]);
    const silence = r.unexplained[0];
    expect(silence.ms).toBeGreaterThan(4 * 60_000);
    expect(silence.from).toBeGreaterThanOrEqual(mid - 5_000);
  });

  it('a recorded gap explains the silence of a canary, and so does a gap of the canary stream itself', async () => {
    appendJsonl('universe.jsonl', run);
    const pongs: Array<{ t: number; conn: number; raw: string }> = [];
    for (let t = H10 + 10_000; t < H11; t += 20_000) pongs.push(realPong(t, 0));
    writeDataFile(H10, dataWithLiquidation(pongs));
    const mid = H10 + 30 * 60_000;
    writeCanaryFile(H10, [...canaryRows(H10, mid, 0), ...canaryRows(mid + 5 * 60_000, H11, 0)]);
    writeBeat(H11);
    expect((await report()).unexplained).toHaveLength(1);

    appendJsonl('gaps.jsonl', [
      { t: mid, reason: 'write-error', conn: null, symbols: null, from: mid - 2_000, to: mid + 5 * 60_000 + 2_000, stream: CANARY_STREAM },
    ] satisfies RecorderGap[]);
    expect((await report()).unexplained).toEqual([]);
    expect((await report()).ok).toBe(true);

    // A gap of the connection explains it as well.
    fs.rmSync(path.join(dir, 'gaps.jsonl'));
    appendJsonl('gaps.jsonl', [
      { t: mid, reason: 'stale', conn: 0, symbols: ['BTCUSDT'], from: mid - 2_000, to: mid + 5 * 60_000 + 2_000 },
    ] satisfies RecorderGap[]);
    expect((await report()).unexplained).toEqual([]);
  });

  it('a canary file that is not published makes the hour unpublished', async () => {
    appendJsonl('universe.jsonl', run);
    writeDataFile(H10, [...regularFrames(H10, H11, 0)]);
    const tmp = path.join(dir, dayFolder(H10), `${CANARY_STREAM}-${hourStr(H10)}.jsonl.gz.1.1.tmp`);
    fs.writeFileSync(tmp, 'partial');
    writeBeat(H11);
    const r = (await report());
    expect(r.ok).toBe(false);
    expect(r.hours[0].unpublished).toEqual([`${dayFolder(H10)}/${CANARY_STREAM}-${hourStr(H10)}.jsonl.gz.1.1.tmp`]);
  });

  it('counts a canary row without a valid time or connection as a bad row', async () => {
    appendJsonl('universe.jsonl', run);
    writeDataFile(H10, [...regularFrames(H10, H11, 0)]);
    writeCanaryFile(H10, [...canaryRows(H10, H11, 0), '{"t":"x","conn":0}', '{"t":1,"conn":-1}', 'not json']);
    writeBeat(H11);
    const r = (await report());
    expect(r.totals.badRows).toBe(3);
    expect(r.ok).toBe(false);
  });
});

describe('buildReport evidence per hour and damaged input (brief 10, B2)', () => {
  const run: UniverseLine[] = [
    { t: H10, event: 'start', carriedFrom: null },
    { t: H10, event: 'universe', symbols: ['BTCUSDT'], added: ['BTCUSDT'], removed: [], rejected: [] },
    { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT'] },
  ];
  const report = async (to = H12) => await buildReport(dir, H10, to, CANARY_STALE_AFTER_MS);
  const canaryTwoHours = () => {
    writeCanaryFile(H10, canaryRows(H10, H11, 0));
    writeCanaryFile(H11, canaryRows(H11, H12, 0));
  };

  it('B2a. timely canaries in every hour do not make up for an hour with no liquidation frame at all', async () => {
    appendJsonl('universe.jsonl', run);
    canaryTwoHours();
    writeDataFile(H10, [liveFrame(H10 + 30_000, 0)]);
    const r = await report();
    expect(r.ok).toBe(false);
    expect(r.unexplained).toEqual([]);
    expect(r.hours.map((h) => h.files)).toEqual([1, 0]);
    expect(r.problems).toEqual([`no liquidation frame recorded in the hour of ${new Date(H11).toISOString()}`]);
  });

  it('B2a. an hour entirely inside a recorded gap needs no frame, an hour partly inside one still does', async () => {
    appendJsonl('universe.jsonl', run);
    canaryTwoHours();
    writeDataFile(H10, [liveFrame(H10 + 30_000, 0)]);
    appendJsonl('gaps.jsonl', [
      { t: H12, reason: 'write-error', conn: null, symbols: null, from: H11 + 1, to: H12, stream: DATA_STREAM },
    ] satisfies RecorderGap[]);
    expect((await report()).problems).toHaveLength(1);
    fs.rmSync(path.join(dir, 'gaps.jsonl'));
    appendJsonl('gaps.jsonl', [
      { t: H12, reason: 'write-error', conn: null, symbols: null, from: H11, to: H12, stream: DATA_STREAM },
    ] satisfies RecorderGap[]);
    expect(await report()).toMatchObject({ ok: true, problems: [] });
  });

  it('B2b. frames that are not valid JSON are bad rows and never prove the feed alive', async () => {
    appendJsonl('universe.jsonl', run);
    const garbage: Array<{ t: number; conn: number; raw: string }> = [];
    for (let t = H10 + 5_000; t < H11; t += 20_000) garbage.push({ t, conn: 0, raw: '{"topic":' });
    writeDataFile(H10, [liveFrame(H10 + 1_000, 0), ...garbage]);
    const r = await report(H11);
    expect(r.ok).toBe(false);
    expect(r.totals.badRows).toBe(garbage.length);
    expect(r.totals.frames).toBe(1);
    expect(r.unexplained).toEqual([expect.objectContaining({ conn: 0, from: H10 + 1_000, to: H11 })]);
  });

  it('B2b. an invalid entry of a liquidation frame is a bad row and is not counted as a liquidation', async () => {
    appendJsonl('universe.jsonl', run);
    const t = H10 + 1_000;
    const frame = {
      t,
      conn: 0,
      raw: JSON.stringify({
        topic: `${TOPIC_PREFIX}BTCUSDT`,
        data: [{ T: t - 5, s: 'BTCUSDT' }, { T: 'x', s: 'BTCUSDT' }, 'junk', { T: t, s: 7 }],
      }),
    };
    writeDataFile(H10, [frame]);
    const r = await report(H11);
    expect(r.totals).toMatchObject({ liquidations: 1, badRows: 3 });
    expect(r.hours[0]).toMatchObject({ dataFrames: 1, liquidations: 1 });
    expect(r.ok).toBe(false);
    // A frame whose entries are all invalid is no evidence of the hour.
    writeDataFile(H10, [{ t, conn: 0, raw: JSON.stringify({ topic: `${TOPIC_PREFIX}BTCUSDT`, data: [{}] }) }]);
    expect((await report(H11)).hours[0]).toMatchObject({ dataFrames: 0, liquidations: 0 });
  });

  it('B2b. subscription replies and pongs are stored and counted but are no evidence of data', async () => {
    appendJsonl('universe.jsonl', run);
    const acks: Array<{ t: number; conn: number; raw: string }> = [];
    for (let t = H10 + 10_000; t < H11; t += 20_000) acks.push(ackFrame(t, 0), realPong(t + 1, 0));
    writeDataFile(H10, acks);
    const r = await report(H11);
    expect(r.totals.frames).toBe(acks.length);
    expect(r.hours[0].dataFrames).toBe(0);
    expect(r.ok).toBe(false);
    expect(r.problems).toContain(`no liquidation frame recorded in the hour of ${new Date(H10).toISOString()}`);
    expect(r.unexplained.length).toBeGreaterThan(0);
  });

  it('B2c. rows filed under the wrong hour are reported, not moved to the hour of their stamp', async () => {
    appendJsonl('universe.jsonl', run);
    writeCanaryFile(H10, canaryRows(H10, H11, 0));
    writeCanaryFile(H11, canaryRows(H11, H12, 0));
    writeDataFile(H10, [liveFrame(H11 + 5_000, 0)]);
    writeDataFile(H11, [liveFrame(H10 + 5_000, 0)]);
    const r = await report();
    expect(r.ok).toBe(false);
    expect(r.hours.map((h) => h.misfiled)).toEqual([1, 1]);
    expect(r.totals.badRows).toBe(2);
    expect(r.hours.map((h) => h.dataFrames)).toEqual([0, 0]);
  });

  it('B2c. a valid gzip copied to a free part name is reported as a duplicate and counted once', async () => {
    appendJsonl('universe.jsonl', run);
    writeCanaryFile(H10, canaryRows(H10, H11, 0));
    const rel = writeDataFile(H10, [liqFrame(H10 + 5_000, 0, [{ s: 'BTCUSDT', T: H10 + 4_990 }, { s: 'BTCUSDT', T: H10 + 4_980 }])]);
    fs.copyFileSync(path.join(dir, rel), path.join(dir, rel.replace('.jsonl.gz', '.part2.jsonl.gz')));
    const r = await report(H11);
    expect(r.ok).toBe(false);
    expect(r.hours[0]).toMatchObject({ files: 1, liquidations: 2, duplicates: [rel.replace('.jsonl.gz', '.part2.jsonl.gz')] });
    expect(r.problems).toEqual([`${rel.replace('.jsonl.gz', '.part2.jsonl.gz')} repeats the content of another part of its hour`]);
  });

  it('B2c. two different parts of one hour are not duplicates', async () => {
    appendJsonl('universe.jsonl', run);
    writeCanaryFile(H10, canaryRows(H10, H11, 0));
    writeDataFile(H10, [liveFrame(H10 + 5_000, 0)]);
    writeDataFile(H10, [liveFrame(H10 + 6_000, 0)], 2);
    expect(await report(H11)).toMatchObject({ ok: true, hours: [expect.objectContaining({ files: 2, duplicates: [] })] });
  });

  it('B2d. an existing but empty universe record is not OK', async () => {
    fs.writeFileSync(path.join(dir, 'universe.jsonl'), '');
    writeCanaryFile(H10, canaryRows(H10, H11, 0));
    writeDataFile(H10, [liveFrame(H10 + 5_000, 0)]);
    const r = await report(H11);
    expect(r.ok).toBe(false);
    expect(r.problems).toContain('universe record has no readable line');
  });

  it('B2d. the acknowledgement of a symbol that left is dropped, so a relisted symbol needs a new one', async () => {
    appendJsonl('universe.jsonl', [
      { t: H10, event: 'start', carriedFrom: null },
      { t: H10, event: 'universe', symbols: ['BTCUSDT', 'ETHUSDT'], added: ['BTCUSDT', 'ETHUSDT'], removed: [], rejected: [] },
      { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT', 'ETHUSDT'] },
      { t: H10 + 600_000, event: 'universe', symbols: ['BTCUSDT'], added: [], removed: ['ETHUSDT'], rejected: [] },
      { t: H10 + 1_200_000, event: 'universe', symbols: ['BTCUSDT', 'ETHUSDT'], added: ['ETHUSDT'], removed: [], rejected: [] },
    ] satisfies UniverseLine[]);
    writeCanaryFile(H10, canaryRows(H10, H11, 0));
    writeDataFile(H10, [liveFrame(H10 + 5_000, 0)]);
    const r = await report(H11);
    expect(r.neverSubscribed).toEqual(['ETHUSDT']);
    expect(r.ok).toBe(false);
    // A new acknowledgement after the relisting settles it.
    appendJsonl('universe.jsonl', [{ t: H10 + 1_201_000, event: 'subscribed', conn: 0, symbols: ['ETHUSDT'] }] satisfies UniverseLine[]);
    expect(await report(H11)).toMatchObject({ neverSubscribed: [], ok: true });
  });

  describe('B2e. a gap line explains a silence only when it is valid and names the symbols of the connection', () => {
    const setup = () => {
      appendJsonl('universe.jsonl', [
        ...run.slice(0, 2),
        { t: H10, event: 'universe', symbols: ['BTCUSDT', 'ETHUSDT'], added: ['BTCUSDT', 'ETHUSDT'], removed: [], rejected: [] },
        { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT', 'ETHUSDT'] },
      ] satisfies UniverseLine[]);
      const mid = H10 + 20 * 60_000;
      const end = H10 + 30 * 60_000;
      writeCanaryFile(H10, [...canaryRows(H10, mid, 0), ...canaryRows(end, H11, 0)]);
      writeDataFile(H10, [liveFrame(H10 + 5_000, 0)]);
      return { mid, end };
    };
    const write = (gap: object) => {
      fs.rmSync(path.join(dir, 'gaps.jsonl'), { force: true });
      fs.writeFileSync(path.join(dir, 'gaps.jsonl'), `${JSON.stringify(gap)}\n`);
    };

    it('a gap that names every symbol of the connection explains it', async () => {
      const { mid, end } = setup();
      write({ t: end, reason: 'disconnect', conn: 0, symbols: ['BTCUSDT', 'ETHUSDT'], from: mid - 2_000, to: end + 2_000 });
      expect(await report(H11)).toMatchObject({ unexplained: [], ok: true });
    });

    it('a gap that names only some of the symbols does not', async () => {
      const { mid, end } = setup();
      write({ t: end, reason: 'disconnect', conn: 0, symbols: ['BTCUSDT'], from: mid - 2_000, to: end + 2_000 });
      const r = await report(H11);
      expect(r.unexplained).toEqual([expect.objectContaining({ conn: 0, from: mid - 4_000, ms: 605_000 })]);
      expect(r.ok).toBe(false);
    });

    it.each([
      ['an unknown reason', { reason: 'because', conn: 0, symbols: null }],
      ['a missing connection id', { reason: 'disconnect', symbols: null }],
      ['a connection id that is not a number', { reason: 'disconnect', conn: 'a', symbols: null }],
      ['missing symbols', { reason: 'disconnect', conn: 0 }],
      ['symbols that are not a list of strings', { reason: 'disconnect', conn: 0, symbols: [1, 2] }],
    ])('%s explains nothing and is a bad row', async (_name, fields) => {
      const { mid, end } = setup();
      write({ t: end, from: mid - 2_000, to: end + 2_000, ...fields });
      const r = await report(H11);
      expect(r.unexplained.length).toBeGreaterThan(0);
      expect(r.totals.badRows).toBe(1);
      expect(r.ok).toBe(false);
    });
  });

  it('B2f. a canary every 55 s, which the recorder accepts, is a healthy feed with the default silence limit', async () => {
    appendJsonl('universe.jsonl', run);
    const rows: Array<{ t: number; conn: number }> = [];
    for (let t = H10 + 55_000; t < H11; t += 55_000) rows.push({ t, conn: 0 });
    writeCanaryFile(H10, rows);
    writeDataFile(H10, [liveFrame(H10 + 30_000, 0)]);
    const args = parseArgs(['--dir', dir, '--from', new Date(H10).toISOString(), '--to', new Date(H11).toISOString()]);
    expect(args.maxSilenceMs).toBeGreaterThanOrEqual(CANARY_STALE_AFTER_MS);
    expect(await buildReport(dir, args.from, args.to, args.maxSilenceMs)).toMatchObject({ ok: true, unexplained: [] });
    // The old limit of 50 s called the same recording silent.
    expect((await buildReport(dir, H10, H11, STALE_AFTER_MS)).unexplained.length).toBeGreaterThan(0);
  });

  it('B2g. a temporary name that is one file with a published name is published, any other temporary name is not', async () => {
    appendJsonl('universe.jsonl', run);
    writeCanaryFile(H10, canaryRows(H10, H11, 0));
    const rel = writeDataFile(H10, [liveFrame(H10 + 5_000, 0)]);
    const tmp = path.join(dir, `${rel}.1.1.tmp`);
    fs.linkSync(path.join(dir, rel), tmp);
    expect(await report(H11)).toMatchObject({ ok: true, hours: [expect.objectContaining({ unpublished: [], files: 1 })] });
    fs.rmSync(tmp);
    fs.writeFileSync(tmp, 'a copy, not a link');
    const r = await report(H11);
    expect(r.ok).toBe(false);
    expect(r.hours[0].unpublished).toEqual([`${rel}.1.1.tmp`]);
  });
});

describe('parts ledger, empty parts, limits and the first recording (brief 11, A1, A6, A14)', () => {
  const run: UniverseLine[] = [
    { t: H10, event: 'start', carriedFrom: null },
    { t: H10, event: 'universe', symbols: ['BTCUSDT'], added: ['BTCUSDT'], removed: [], rejected: [] },
    { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT'] },
  ];
  const report = async (from = H10, to = H11) => await buildReport(dir, from, to, CANARY_JUDGED_LIMIT_MS);
  const contentHash = (rel: string) => crypto.createHash('sha256').update(zlib.gunzipSync(fs.readFileSync(path.join(dir, rel)))).digest('hex');
  const rowsOf = (rel: string) => zlib.gunzipSync(fs.readFileSync(path.join(dir, rel))).toString('utf8').split('\n').filter(Boolean).length;
  const listPart = (rel: string, stream: string, hour: number, extra: Record<string, unknown> = {}) =>
    appendJsonl('parts.jsonl', [{ t: hour + 60_000, stream, hour, file: rel, rows: rowsOf(rel), sha256: contentHash(rel), ...extra }]);

  /** Two runs inside one hour: data parts 1 and 2 and canary parts 1 and 2, all listed in the ledger. */
  function twoRunsInTheHour(): { data: string[]; canary: string[] } {
    appendJsonl('universe.jsonl', run);
    const half = H10 + 30 * 60_000;
    const canary = [writeCanaryFile(H10, canaryRows(H10, half, 0)), writeCanaryFile(H10, canaryRows(half, H11, 0), 2)];
    const data = [writeDataFile(H10, [liveFrame(H10 + 5_000, 0)]), writeDataFile(H10, [liveFrame(half + 5_000, 0)], 2)];
    for (const rel of data) listPart(rel, DATA_STREAM, H10);
    for (const rel of canary) listPart(rel, CANARY_STREAM, H10);
    return { data, canary };
  }

  it('A1. an hour of two parts that are all there is OK', async () => {
    twoRunsInTheHour();
    expect(await report()).toMatchObject({ ok: true, problems: [], hours: [expect.objectContaining({ files: 2 })] });
  });

  it('item 4. a part that is published and ledgered while the hour folders are scanned is not reported missing', async () => {
    twoRunsInTheHour();
    const dayDir = path.join(dir, dayFolder(H10));
    const realReaddir = fs.readdirSync;
    let published = false;
    vi.spyOn(fs, 'readdirSync').mockImplementation(((...args: unknown[]) => {
      const result = (realReaddir as (...a: unknown[]) => unknown)(...args);
      if (!published && args.length === 1 && args[0] === dayDir) {
        // The recorder publishes a third part and lists it right after the folder was read.
        published = true;
        const rel = writeDataFile(H10, [liveFrame(H10 + 50 * 60_000, 0)], 3);
        listPart(rel, DATA_STREAM, H10);
      }
      return result;
    }) as typeof fs.readdirSync);
    const r = await report();
    expect(published).toBe(true);
    expect(r.problems).toEqual([]);
    expect(r.ok).toBe(true);
  });

  it('A1. a lost second data part makes the check NOT OK and names the part, though the hour still has data', async () => {
    const { data } = twoRunsInTheHour();
    fs.rmSync(path.join(dir, data[1]));
    const r = await report();
    expect(r.ok).toBe(false);
    expect(r.hours[0].dataFrames).toBeGreaterThan(0);
    expect(r.problems).toHaveLength(1);
    expect(r.problems[0]).toContain(data[1]);
    expect(r.problems[0]).toContain('missing');
  });

  it('A1. a lost first data part, and a lost canary part, are named as well', async () => {
    const { data, canary } = twoRunsInTheHour();
    fs.rmSync(path.join(dir, data[0]));
    expect((await report()).problems.some((p) => p.includes(data[0]))).toBe(true);
    fs.rmSync(path.join(dir, canary[1]));
    const r = await report();
    expect(r.problems.some((p) => p.includes(canary[1]))).toBe(true);
    expect(r.ok).toBe(false);
  });

  it('A1. a part that was lost is still missing when a later run took its name with other content', async () => {
    const { data } = twoRunsInTheHour();
    fs.rmSync(path.join(dir, data[0]));
    writeDataFile(H10, [liveFrame(H10 + 40_000, 0)]);
    const r = await report();
    expect(r.ok).toBe(false);
    expect(r.problems.some((p) => p.includes(data[0]) && p.includes('missing or changed'))).toBe(true);
  });

  it('A1. a part listed without its content is checked by name, and a changed part is reported', async () => {
    appendJsonl('universe.jsonl', run);
    writeCanaryFile(H10, canaryRows(H10, H11, 0));
    const rel = writeDataFile(H10, [liveFrame(H10 + 5_000, 0)]);
    appendJsonl('parts.jsonl', [{ t: H10 + 60_000, stream: DATA_STREAM, hour: H10, file: rel, rows: null, sha256: null }]);
    expect((await report()).ok).toBe(true);
    fs.rmSync(path.join(dir, rel));
    writeDataFile(H10, [liveFrame(H10 + 6_000, 0)], 2);
    expect((await report()).problems).toEqual([`part ${rel} of ${new Date(H10).toISOString()} is missing (listed in parts.jsonl)`]);

    fs.rmSync(path.join(dir, 'parts.jsonl'));
    const rel2 = writeDataFile(H10, [liveFrame(H10 + 5_000, 0), liveFrame(H10 + 5_500, 0)], 2);
    listPart(rel2, DATA_STREAM, H10, { rows: 5 });
    expect((await report()).problems).toEqual([`part ${rel2} has 2 rows, parts.jsonl lists 5`]);
  });

  it('A1. ledger entries of hours outside the window are not asked for, and a torn line inside it is a bad row', async () => {
    appendJsonl('universe.jsonl', run);
    writeCanaryFile(H10, canaryRows(H10, H11, 0));
    writeDataFile(H10, [liveFrame(H10 + 5_000, 0)]);
    appendJsonl('parts.jsonl', [
      { t: H10 - 3_600_000 + 5, stream: DATA_STREAM, hour: H10 - 3_600_000, file: 'gone.jsonl.gz', rows: 1, sha256: 'a'.repeat(64) },
    ]);
    expect((await report()).ok).toBe(true);
    fs.appendFileSync(path.join(dir, 'parts.jsonl'), '{"t":' + String(H10 + 10) + ',"stream":\n');
    appendJsonl('parts.jsonl', [
      { t: H10 + 1_000_000, stream: DATA_STREAM, hour: H10, file: 'x', rows: 1, sha256: 'b'.repeat(64) },
    ]);
    const r = await report();
    expect(r.totals.badRows).toBe(1);
    expect(r.ok).toBe(false);
  });

  it('A14. two empty parts of one hour are not reported as duplicates of each other', async () => {
    appendJsonl('universe.jsonl', run);
    writeCanaryFile(H10, canaryRows(H10, H11, 0));
    writeDataFile(H10, [liveFrame(H10 + 5_000, 0)]);
    writeDataFile(H10, [], 2);
    writeDataFile(H10, [], 3);
    expect(await report()).toMatchObject({ ok: true, problems: [], hours: [expect.objectContaining({ files: 3, duplicates: [] })] });
  });

  it('A6. the default silence limit is the recorder limit plus its tick, so a canary 60.2 s apart is no silence', async () => {
    expect(CANARY_JUDGED_LIMIT_MS).toBe(CANARY_STALE_AFTER_MS + TICK_MS);
    const args = parseArgs(['--dir', dir]);
    expect(args.maxSilenceMs).toBe(CANARY_JUDGED_LIMIT_MS);
    appendJsonl('universe.jsonl', run);
    const rows: Array<{ t: number; conn: number }> = [];
    for (let t = H10 + 60_200; t < H11; t += 60_200) rows.push({ t, conn: 0 });
    writeCanaryFile(H10, rows);
    writeDataFile(H10, [liveFrame(H10 + 30_000, 0)]);
    expect(await report()).toMatchObject({ ok: true, unexplained: [] });
    // One tick more than the recorder lets through is a silence.
    const slow: Array<{ t: number; conn: number }> = [];
    for (let t = H10 + 60_300; t < H11; t += 60_300) slow.push({ t, conn: 0 });
    writeCanaryFile(H10, slow);
    expect((await report()).unexplained.length).toBeGreaterThan(0);
  });

  it('says in one line when the window starts before the first recording, and --help documents --from', async () => {
    const late = H10 + 30 * 60_000;
    appendJsonl('universe.jsonl', run.map((line) => ({ ...line, t: late })));
    writeDataFile(H10, regularFrames(late, H11, 0));
    const early = await report();
    expect(early.firstRecordingAt).toBe(late);
    const text = formatReport(early);
    const noteLines = text.split('\n').filter((l) => l.includes('window starts before the first recording at'));
    expect(noteLines).toEqual([`Note: window starts before the first recording at ${new Date(late).toISOString()} (start later with --from)`]);
    const started = await report(late, H11);
    expect(formatReport(started)).not.toContain('window starts before the first recording');

    const logSpy = vi.spyOn(console, 'log').mockImplementation(() => undefined);
    expect(await main(['--help'])).toBe(0);
    const help = String(logSpy.mock.calls[0]?.[0] ?? '');
    expect(help).toContain('--from <ISO-Z>');
    expect(help).toContain('first recording');
    expect(help).toContain(String(CANARY_JUDGED_LIMIT_MS));
  });
});

describe('universe lines after the window end (brief 13, b)', () => {
  const report = async (from = H10, to = H11) => await buildReport(dir, from, to, CANARY_JUDGED_LIMIT_MS);
  const base: UniverseLine[] = [
    { t: H10, event: 'start', carriedFrom: null },
    { t: H10, event: 'universe', symbols: ['BTCUSDT', 'SOLUSDT'], added: ['BTCUSDT', 'SOLUSDT'], removed: [], rejected: [] },
    { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT', 'SOLUSDT'] },
  ];

  it('b1. an outage that runs past the window end, with a symbol removed after the end and before the outage closed, is explained by the gap that names the remaining symbols', async () => {
    const cut = H10 + 30 * 60_000;
    const removedAt = H11 + 5 * 60_000;
    appendJsonl('universe.jsonl', [
      ...base,
      { t: removedAt, event: 'universe', symbols: ['BTCUSDT'], added: [], removed: ['SOLUSDT'], rejected: [] },
    ] satisfies UniverseLine[]);
    writeDataFile(H10, regularFrames(H10, cut, 0));
    // The recorder closes the outage after the removal, so the line names only the symbol that is left.
    appendJsonl('gaps.jsonl', [
      { t: H11 + 10 * 60_000, reason: 'disconnect', conn: 0, symbols: ['BTCUSDT'], from: cut, to: H11 + 10 * 60_000 },
    ] satisfies RecorderGap[]);
    const r = await report();
    expect(r.unexplained).toEqual([]);
    expect(r.problems).toEqual([]);
    expect(r.ok).toBe(true);
  });

  it('b2. a gap that does not name a symbol the connection still carried at its end is still no explanation', async () => {
    const cut = H10 + 30 * 60_000;
    appendJsonl('universe.jsonl', [
      ...base,
      { t: H11 + 5 * 60_000, event: 'universe', symbols: ['BTCUSDT', 'SOLUSDT'], added: [], removed: [], rejected: [] },
    ] satisfies UniverseLine[]);
    writeDataFile(H10, regularFrames(H10, cut, 0));
    appendJsonl('gaps.jsonl', [
      { t: H11 + 10 * 60_000, reason: 'disconnect', conn: 0, symbols: ['BTCUSDT'], from: cut, to: H11 + 10 * 60_000 },
    ] satisfies RecorderGap[]);
    const r = await report();
    expect(r.unexplained.length).toBeGreaterThan(0);
    expect(r.ok).toBe(false);
  });

  it('b3. a removal or a subscription after the window end changes nothing that is judged inside the window', async () => {
    // XRPUSDT is listed in the window and never acknowledged, and the list drops it after the window end.
    appendJsonl('universe.jsonl', [
      { t: H10, event: 'start', carriedFrom: null },
      { t: H10, event: 'universe', symbols: ['BTCUSDT', 'XRPUSDT'], added: ['BTCUSDT', 'XRPUSDT'], removed: [], rejected: [] },
      { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT'] },
      { t: H11 + 60_000, event: 'universe', symbols: ['BTCUSDT'], added: [], removed: ['XRPUSDT'], rejected: [] },
      // A connection that first subscribed after the window end is not expected inside it.
      { t: H11 + 120_000, event: 'subscribed', conn: 1, symbols: ['SOLUSDT'] },
    ] satisfies UniverseLine[]);
    writeDataFile(H10, regularFrames(H10, H11, 0));
    const r = await report();
    expect(r.neverSubscribed).toEqual(['XRPUSDT']);
    expect(r.unexplained).toEqual([]);
    expect(r.ok).toBe(false);
  });
});

describe('a published part that is in no ledger read (brief 13, d)', () => {
  const run: UniverseLine[] = [
    { t: H10, event: 'start', carriedFrom: null },
    { t: H10, event: 'universe', symbols: ['BTCUSDT'], added: ['BTCUSDT'], removed: [], rejected: [] },
    { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT'] },
  ];
  const report = async () => await buildReport(dir, H10, H11, CANARY_JUDGED_LIMIT_MS);
  const contentHash = (rel: string) => crypto.createHash('sha256').update(zlib.gunzipSync(fs.readFileSync(path.join(dir, rel)))).digest('hex');
  const rowsOf = (rel: string) => zlib.gunzipSync(fs.readFileSync(path.join(dir, rel))).toString('utf8').split('\n').filter(Boolean).length;
  const listPart = (rel: string, stream: string, hour: number) =>
    appendJsonl('parts.jsonl', [{ t: hour + 60_000, stream, hour, file: rel, rows: rowsOf(rel), sha256: contentHash(rel) }]);

  it('d1. a part that is on disk and was never ledgered is named as a note, with its hour, and the check stays OK', async () => {
    appendJsonl('universe.jsonl', run);
    const half = H10 + 30 * 60_000;
    const canary = writeCanaryFile(H10, canaryRows(H10, H11, 0));
    const first = writeDataFile(H10, [liveFrame(H10 + 5_000, 0)]);
    const second = writeDataFile(H10, [liveFrame(half + 5_000, 0)], 2);
    listPart(canary, CANARY_STREAM, H10);
    listPart(first, DATA_STREAM, H10);
    // The recorder crashed between publishing the second part and writing its ledger line.
    const r = await report();
    expect(r.ok).toBe(true);
    expect(r.problems).toEqual([]);
    expect(r.unledgeredParts).toEqual([{ file: second, hour: new Date(H10).toISOString() }]);
    const text = formatReport(r);
    expect(text).toContain(`UNLEDGERED PART ${second} of ${new Date(H10).toISOString()}`);
    expect(text).toContain('a later loss of it cannot be detected');
    expect(text).toMatch(/Totals: .*unledgeredParts=1/);
    expect(text).toContain('RESULT: OK');
  });

  it('d1. a part that was ledgered between the two reads of the ledger is not named', async () => {
    appendJsonl('universe.jsonl', run);
    const canary = writeCanaryFile(H10, canaryRows(H10, H11, 0));
    const first = writeDataFile(H10, [liveFrame(H10 + 5_000, 0)]);
    listPart(canary, CANARY_STREAM, H10);
    listPart(first, DATA_STREAM, H10);
    const dayDir = path.join(dir, dayFolder(H10));
    const realReaddir = fs.readdirSync;
    let published = false;
    vi.spyOn(fs, 'readdirSync').mockImplementation(((...args: unknown[]) => {
      if (!published && args.length === 1 && args[0] === dayDir) {
        // The first read of the ledger is over. The recorder publishes a second part and ledgers it, and the
        // folder read that follows sees the part: it is in the second read of the ledger and not in the first.
        published = true;
        const rel = writeDataFile(H10, [liveFrame(H10 + 50 * 60_000, 0)], 2);
        listPart(rel, DATA_STREAM, H10);
      }
      return (realReaddir as (...a: unknown[]) => unknown)(...args);
    }) as typeof fs.readdirSync);
    const r = await report();
    expect(published).toBe(true);
    expect(r.hours[0].files).toBe(2);
    expect(r.unledgeredParts).toEqual([]);
    expect(r.ok).toBe(true);
    expect(formatReport(r)).not.toContain('UNLEDGERED PART');
  });
});

describe('streaming read (brief 10, B4c)', () => {
  it('FrameClusters gives the silences of the sorted points, whatever the order of arrival', () => {
    const points = [5, 1, 90_000, 20, 90_030, 400_000, 100, 399_990];
    const sorted = [...points].sort((a, b) => a - b);
    const clusters = new FrameClusters(50_000);
    for (const t of points) clusters.add(t);
    expect(clusters.runs).toEqual([
      { lo: 1, hi: 100 },
      { lo: 90_000, hi: 90_030 },
      { lo: 399_990, hi: 400_000 },
    ]);
    const expected = unexplainedSilences(sorted, [], 0, 500_000, 50_000);
    expect(silencesOfRuns(clusters.runs, [], 0, 500_000, 50_000)).toEqual(expected);
    expect(expected).toEqual([
      { from: 100, to: 90_000, ms: 89_900 },
      { from: 90_030, to: 399_990, ms: 309_960 },
      { from: 400_000, to: 500_000, ms: 100_000 },
    ]);
  });

  it('keeps the memory of a check flat for an hour far larger than its result', async () => {
    const rows = 700_000;
    const start = H10;
    function* lines(): Generator<string> {
      for (let i = 0; i < rows; i++) {
        const t = start + i * 5;
        const raw = JSON.stringify({
          topic: `${TOPIC_PREFIX}BTCUSDT`,
          type: 'snapshot',
          ts: t,
          data: [{ T: t - (i % 90), s: 'BTCUSDT', S: 'Buy', v: '0.001', p: '100000.50' }],
        });
        yield `${JSON.stringify({ t, conn: i % 2, raw })}\n`;
      }
    }
    const gz = Readable.from(lines()).pipe(zlib.createGzip({ level: 1 }));
    let peak = 0;
    const baseline = process.memoryUsage();
    const base = baseline.heapUsed + baseline.external + baseline.arrayBuffers;
    const sampler = setInterval(() => {
      const m = process.memoryUsage();
      peak = Math.max(peak, m.heapUsed + m.external + m.arrayBuffers - base);
    }, 20);
    let scan;
    try {
      scan = await scanDataFile(gz, { from: H10, to: H11, hourStart: H10, gapMs: CANARY_STALE_AFTER_MS });
    } finally {
      clearInterval(sampler);
    }
    expect(scan.frames).toBe(rows);
    expect(scan.dataFrames).toBe(rows);
    expect(scan.liquidations).toBe(rows);
    expect(scan.bad).toBe(0);
    expect(scan.conns.get(0)?.clusters.runs).toHaveLength(1);
    expect(scan.lags.size).toBe(90);
    // About 190 MB of text went through: a whole-hour inflate would hold all of it at once.
    expect(peak).toBeLessThan(80 * 1024 * 1024);
  }, 120_000);
});
