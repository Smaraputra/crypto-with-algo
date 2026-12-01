// @vitest-environment node
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import zlib from 'node:zlib';

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  CANARY_STREAM,
  DATA_STREAM,
  STALE_AFTER_MS,
  TOPIC_PREFIX,
  type RecorderGap,
  type UniverseLine,
} from './bybit-liquidation-recorder';
import {
  buildReport,
  formatReport,
  main,
  parseArgs,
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

/**
 * A frame that is not a pong: it stands for what a live connection delivers regularly (the canary rows
 * of a real recording are written by `canaryRows`). A pong is no proof of life, see the tests below.
 */
function pongFrame(t: number, conn: number): { t: number; conn: number; raw: string } {
  return { t, conn, raw: JSON.stringify({ op: 'subscribe', success: true, req_id: 'x' }) };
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
    out.push(pongFrame(t, conn));
  }
  return out;
}

describe('unexplainedSilences', () => {
  const start = H10;
  const end = H11;

  it('reports the whole window when there are no frames and no gaps', () => {
    expect(unexplainedSilences([], [], start, end, STALE_AFTER_MS)).toEqual([
      { from: start, to: end, ms: HOUR_MS },
    ]);
  });

  it('reports none when frames arrive every 20 s', () => {
    const times: number[] = [];
    for (let t = start + 10_000; t < end; t += 20_000) {
      times.push(t);
    }
    expect(unexplainedSilences(times, [], start, end, STALE_AFTER_MS)).toEqual([]);
  });

  it('reports none for a 10 minute hole fully covered by one gap', () => {
    const holeStart = start + 10 * 60_000;
    const holeEnd = holeStart + 10 * 60_000;
    const allTimes: number[] = [];
    for (let t = start + 20_000; t <= holeStart; t += 20_000) allTimes.push(t);
    for (let t = holeEnd; t < end; t += 20_000) allTimes.push(t);
    expect(
      unexplainedSilences(allTimes, [{ from: holeStart, to: holeEnd }], start, end, STALE_AFTER_MS)
    ).toEqual([]);
  });

  it('reports none for a 10 minute hole covered by two touching gaps', () => {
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

  it('reports the 5 minute uncovered middle piece of a 15 minute hole', () => {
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

  it('does not report an uncovered piece of exactly maxSilenceMs', () => {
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

  it('reports silence before the first frame and after the last frame', () => {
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
  it('computes exact per-hour counts, part files, lag percentiles, and ok: true for a two-hour two-connection window', () => {
    const universe: UniverseLine[] = [
      { t: H10, event: 'universe', symbols: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'], added: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'], removed: [], rejected: [] },
      { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT', 'ETHUSDT'] },
      { t: H10, event: 'subscribed', conn: 1, symbols: ['SOLUSDT'] },
    ];
    appendJsonl('universe.jsonl', universe);

    // Hour 10: conn 0 + conn 1 regular pongs, plus liquidation frames with known lags:
    // lags: 10, 20, 30, 40, 50, 60, 70, 80, 90, 100 (count=10 => min=10, p50=50, p90=90, p99=100, max=100)
    const h10Pongs0 = regularFrames(H10, H11, 0);
    const h10Pongs1 = regularFrames(H10, H11, 1);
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
    writeDataFile(H10, [...h10Pongs0, ...h10Pongs1, ...h10Liq]);

    // Hour 11: main file has first half + part2 has second half
    const h11Pongs0 = regularFrames(H11, H12, 0);
    const h11Pongs1 = regularFrames(H11, H12, 1);
    const mid = H11 + 30 * 60_000;
    const h11MainRows = [
      ...h11Pongs0.filter((r) => r.t < mid),
      ...h11Pongs1.filter((r) => r.t < mid),
      liqFrame(H11 + 15_000, 0, [
        { s: 'BTCUSDT', T: H11 + 15_000 - 60 },
        { s: 'BTCUSDT', T: H11 + 15_000 - 70 },
      ]),
    ];
    const h11PartRows = [
      ...h11Pongs0.filter((r) => r.t >= mid),
      ...h11Pongs1.filter((r) => r.t >= mid),
      liqFrame(H11 + 45 * 60_000 + 5_000, 1, [
        { s: 'SOLUSDT', T: H11 + 45 * 60_000 + 5_000 - 80 },
        { s: 'SOLUSDT', T: H11 + 45 * 60_000 + 5_000 - 90 },
        { s: 'SOLUSDT', T: H11 + 45 * 60_000 + 5_000 - 100 },
      ]),
    ];
    writeDataFile(H11, h11MainRows);
    writeDataFile(H11, h11PartRows, 2);

    const report = buildReport(dir, H10, H12, STALE_AFTER_MS);
    expect(report.ok).toBe(true);
    expect(report.hours).toEqual([
      {
        hour: new Date(H10).toISOString(),
        files: 1,
        frames: h10Pongs0.length + h10Pongs1.length + 3,
        dataFrames: 3,
        liquidations: 5,
        symbols: 3,
        unpublished: [],
      },
      {
        hour: new Date(H11).toISOString(),
        files: 2,
        frames: h11Pongs0.length + h11Pongs1.length + 2,
        dataFrames: 2,
        liquidations: 5,
        symbols: 2,
        unpublished: [],
      },
    ]);
    expect(report.totals).toEqual({
      frames: h10Pongs0.length + h10Pongs1.length + h11Pongs0.length + h11Pongs1.length + 5,
      liquidations: 10,
      symbols: 3,
      badRows: 0,
    });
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
      {
        conn: 0,
        frames: h10Pongs0.length + h11Pongs0.length + 3,
        firstFrame: H10 + 10_000,
        lastFrame: H12 - 10_000,
      },
      {
        conn: 1,
        frames: h10Pongs1.length + h11Pongs1.length + 2,
        firstFrame: H10 + 10_000,
        lastFrame: H12 - 10_000,
      },
    ]);
    expect(report.bytes.total).toBeGreaterThan(0);
    expect(report.bytes.byDay[dayFolder(H10)]).toBeGreaterThan(0);
  });

  it('treats a missing hour file for one connection as unexplained unless covered by process-start (conn: null), and not by subscribe-failed', () => {
    const universe: UniverseLine[] = [
      { t: H10, event: 'universe', symbols: ['BTCUSDT', 'SOLUSDT'], added: ['BTCUSDT', 'SOLUSDT'], removed: [], rejected: [] },
      { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT'] },
      { t: H10, event: 'subscribed', conn: 1, symbols: ['SOLUSDT'] },
    ];
    appendJsonl('universe.jsonl', universe);

    // Hour 10 has both connections; Hour 11 has only conn 0 (conn 1 is missing for the entire hour 11).
    writeDataFile(H10, [...regularFrames(H10, H11, 0), ...regularFrames(H10, H11, 1)]);
    writeDataFile(H11, regularFrames(H11, H12, 0));

    const rMissing = buildReport(dir, H10, H12, STALE_AFTER_MS);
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
    const rSubFailed = buildReport(dir, H10, H12, STALE_AFTER_MS);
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
    const rExplained = buildReport(dir, H10, H12, STALE_AFTER_MS);
    expect(rExplained.unexplained).toEqual([]);
    expect(rExplained.ok).toBe(true);
  });

  it('does not expect a connection before its first subscribed line', () => {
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

    const report = buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(report.unexplained).toEqual([]);
    expect(report.ok).toBe(true);
  });

  it('marks ok false for .crashed-123, bad row, neverSubscribed, failedSymbols, and handles equal subscribe/fail times and crashed-file stream filter', () => {
    appendJsonl('universe.jsonl', [
      { t: H10, event: 'universe', symbols: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'XRPUSDT'], added: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'XRPUSDT'], removed: [], rejected: [] },
      { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'] },
    ] satisfies UniverseLine[]);

    const baseFrames = regularFrames(H10, H11, 0);
    writeDataFile(H10, baseFrames);

    // Baseline: XRPUSDT is neverSubscribed -> ok false
    let r = buildReport(dir, H10, H11, STALE_AFTER_MS);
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
    r = buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(r.neverSubscribed).toEqual([]);
    expect(r.failedSymbols).toEqual(['ETHUSDT']);
    expect(r.ok).toBe(false);

    // A subscribe-failed gap whose `to` equals a later-written subscribed line leaves the symbol out of failedSymbols.
    appendJsonl('universe.jsonl', [
      { t: tFailAfter, event: 'subscribed', conn: 0, symbols: ['ETHUSDT'] },
    ] satisfies UniverseLine[]);
    r = buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(r.failedSymbols).toEqual([]);
    // Accepted in the end, but refused for 110 s of the window.
    expect(r.refused).toEqual([{ symbol: 'ETHUSDT', ms: 110_000 }]);
    expect(r.ok).toBe(false);

    // A bad row makes ok false
    writeDataFile(H10, [...baseFrames, 'not json']);
    r = buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(r.totals.badRows).toBe(1);
    expect(r.ok).toBe(false);

    // Restore clean data file, add .crashed-123 file -> ok false
    writeDataFile(H10, baseFrames);
    const crashedPath = path.join(dir, `${dayFolder(H10)}/${DATA_STREAM}-${hourStr(H10)}.jsonl.gz.1.1.crashed-123`);
    fs.writeFileSync(crashedPath, 'partial');
    r = buildReport(dir, H10, H11, STALE_AFTER_MS);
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
    r = buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(r.unexplained.length).toBe(1);
    expect(r.ok).toBe(false);

    const dataGap: RecorderGap = {
      ...instGap,
      stream: 'bybit-liquidation',
    };
    fs.writeFileSync(path.join(dir, 'gaps.jsonl'), `${JSON.stringify(dataGap)}\n`);
    r = buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(r.unexplained).toEqual([]);
    expect(r.ok).toBe(true);
  });
});

describe('parseArgs', () => {
  it('computes default to and from around the 120s grace boundary', () => {
    const nowBefore = Date.UTC(2026, 11, 5, 12, 1, 0);
    const a1 = parseArgs(['--dir', '/tmp/x'], nowBefore);
    expect(a1.to).toBe(Date.UTC(2026, 11, 5, 11, 0, 0));
    expect(a1.from).toBe(a1.to - 24 * HOUR_MS);
    expect(a1.maxSilenceMs).toBe(STALE_AFTER_MS);
    expect(a1.json).toBe(false);

    const nowAt = Date.UTC(2026, 11, 5, 12, 2, 0);
    const a2 = parseArgs(['--dir', '/tmp/x'], nowAt);
    expect(a2.to).toBe(Date.UTC(2026, 11, 5, 12, 0, 0));
    expect(a2.from).toBe(a2.to - 24 * HOUR_MS);
  });

  it('throws on every invalid case in rule 1', () => {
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
  it('returns 0 when ok, 2 when not ok, and 1 on bad args or unreadable folder', () => {
    const logSpy = vi.spyOn(console, 'log').mockImplementation(() => undefined);
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => undefined);

    // 1 on bad args
    expect(main(['--unknown'])).toBe(1);
    expect(errSpy).toHaveBeenCalledTimes(1);

    // 1 on missing folder
    errSpy.mockClear();
    expect(
      main([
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
      main([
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
      main([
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
    expect(formatReport(buildReport(dir, H10, H11, STALE_AFTER_MS))).toBe(textOut);

    logSpy.mockClear();
    expect(
      main([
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

  it('does not let a gap of another connection explain a silence', () => {
    appendJsonl('universe.jsonl', twoConnections);
    const half = H10 + 30 * 60_000;
    writeDataFile(H10, [...regularFrames(H10, half, 0), ...regularFrames(H10, H11, 1)]);
    appendJsonl('gaps.jsonl', [
      { t: H11, reason: 'disconnect', conn: 1, symbols: ['SOLUSDT'], from: half - 20_000, to: H11 },
    ] satisfies RecorderGap[]);

    const report = buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(report.unexplained.map((s) => s.conn)).toEqual([0]);
    expect(report.ok).toBe(false);
  });

  it('reports a subscribed connection that has no frame at all', () => {
    appendJsonl('universe.jsonl', twoConnections);
    writeDataFile(H10, regularFrames(H10, H11, 0));

    const report = buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(report.unexplained).toEqual([{ conn: 1, from: H10, to: H11, ms: HOUR_MS }]);
    expect(report.connections[1]).toEqual({ conn: 1, frames: 0, firstFrame: null, lastFrame: null });
    expect(report.ok).toBe(false);
  });

  it('counts a row at the window start and not one at the window end', () => {
    appendJsonl('universe.jsonl', twoConnections.slice(0, 2));
    const middle = regularFrames(H10, H11, 0);
    writeDataFile(H10, [pongFrame(H10, 0), ...middle, pongFrame(H11, 0)]);

    const report = buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(report.totals.frames).toBe(middle.length + 1);
  });
});

describe('buildReport refuses to vouch for what it cannot see', () => {
  const run: UniverseLine[] = [
    { t: H10, event: 'start', carriedFrom: null },
    { t: H10, event: 'universe', symbols: ['BTCUSDT'], added: ['BTCUSDT'], removed: [], rejected: [] },
    { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT'] },
  ];
  const wholeHour = () => writeDataFile(H10, regularFrames(H10, H11, 0));
  const report = () => buildReport(dir, H10, H11, STALE_AFTER_MS);

  it('passes a whole hour with a heartbeat that reaches the window end', () => {
    appendJsonl('universe.jsonl', run);
    wholeHour();
    writeBeat(H11);
    expect(report()).toMatchObject({ ok: true, problems: [], refused: [], unexplained: [], coveredUntil: H11 });
  });

  it('reports a window that starts before the first recording', () => {
    const late = H10 + 30 * 60_000;
    appendJsonl('universe.jsonl', run.map((line) => ({ ...line, t: late })));
    writeDataFile(H10, regularFrames(late, H11, 0));
    expect(report().unexplained).toEqual([{ conn: null, from: H10, to: late + 10_000, ms: late + 10_000 - H10 }]);
    expect(report().ok).toBe(false);
  });

  it.each([
    ['short of the window end', H11 - 1, `coverage recorded only up to ${new Date(H11 - 1).toISOString()}`],
    ['null', null, 'coverage recorded only up to none'],
  ])('refuses a heartbeat that is %s', (_name, coveredUntil, problem) => {
    appendJsonl('universe.jsonl', run);
    wholeHour();
    writeBeat(coveredUntil);
    expect(report()).toMatchObject({ ok: false, problems: [problem] });
  });

  it('refuses a missing heartbeat and a missing universe record', () => {
    wholeHour();
    fs.rmSync(path.join(dir, 'heartbeat.json'));
    expect(report()).toMatchObject({ ok: false, problems: ['no universe record', 'no readable heartbeat.json'] });
  });

  it('counts unreadable lines of gaps.jsonl and universe.jsonl as bad rows', () => {
    appendJsonl('universe.jsonl', run);
    wholeHour();
    fs.writeFileSync(path.join(dir, 'gaps.jsonl'), '{"reason":\n{"reason":"stale","from":"x","to":1}\n');
    fs.appendFileSync(path.join(dir, 'universe.jsonl'), 'torn\n');
    expect(report()).toMatchObject({ ok: false, totals: { badRows: 3 } });
  });

  it('lists a symbol that was refused for longer than the silence limit, though it was accepted later', () => {
    appendJsonl('universe.jsonl', [...run, { t: H10 + 59 * 60_000, event: 'subscribed', conn: 0, symbols: ['BTCUSDT'] }]);
    wholeHour();
    appendJsonl('gaps.jsonl', [
      { t: H10, reason: 'subscribe-failed', conn: 0, symbols: ['BTCUSDT'], from: H10, to: H10 + 5 * 60_000 },
      { t: H10, reason: 'subscribe-failed', conn: 0, symbols: ['BTCUSDT'], from: H10 + 4 * 60_000, to: H10 + 59 * 60_000 },
    ] satisfies RecorderGap[]);
    expect(report()).toMatchObject({ ok: false, refused: [{ symbol: 'BTCUSDT', ms: 59 * 60_000 }], failedSymbols: [] });
  });

  it('does not count a subscription of an earlier run', () => {
    const restart = H10 + 30 * 60_000;
    appendJsonl('universe.jsonl', [
      ...run,
      { t: restart, event: 'start', carriedFrom: restart },
      { t: restart, event: 'universe', symbols: ['BTCUSDT'], added: ['BTCUSDT'], removed: [], rejected: [] },
    ] satisfies UniverseLine[]);
    wholeHour();
    expect(report()).toMatchObject({ ok: false, neverSubscribed: ['BTCUSDT'] });
  });

  it('does not report the symbols of a run that restarted moments before the window end', () => {
    const restart = H11 - 1_250;
    appendJsonl('universe.jsonl', [
      ...run,
      { t: restart, event: 'start', carriedFrom: restart },
      // The new run read its list only after the window had ended.
      { t: H11 + 1_750, event: 'universe', symbols: ['BTCUSDT'], added: ['BTCUSDT'], removed: [], rejected: [] },
    ] satisfies UniverseLine[]);
    wholeHour();
    writeBeat(H11);
    expect(report()).toMatchObject({ ok: true, neverSubscribed: [], unexplained: [] });
  });

  it('does not expect a connection of an earlier run after a restart', () => {
    const restart = H10 + 30 * 60_000;
    appendJsonl('universe.jsonl', [
      ...run,
      { t: H10, event: 'subscribed', conn: 1, symbols: ['SOLUSDT'] },
      { t: restart, event: 'start', carriedFrom: restart },
      { t: restart, event: 'universe', symbols: ['BTCUSDT'], added: ['BTCUSDT'], removed: [], rejected: [] },
      { t: restart, event: 'subscribed', conn: 0, symbols: ['BTCUSDT'] },
    ] satisfies UniverseLine[]);
    writeDataFile(H10, [...regularFrames(H10, H11, 0), ...regularFrames(H10, restart, 1)]);
    expect(report()).toMatchObject({ ok: true, unexplained: [] });
  });

  it('forgets the symbols a connection carried before a restart', () => {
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
    expect(report()).toMatchObject({ ok: true, unexplained: [] });
  });

  it('does not expect a connection whose symbols have all left the list', () => {
    const removed = H10 + 30 * 60_000;
    appendJsonl('universe.jsonl', [
      ...run,
      { t: H10, event: 'subscribed', conn: 1, symbols: ['SOLUSDT'] },
      { t: removed, event: 'universe', symbols: ['BTCUSDT'], added: [], removed: ['SOLUSDT'], rejected: [] },
    ] satisfies UniverseLine[]);
    writeDataFile(H10, [...regularFrames(H10, H11, 0), ...regularFrames(H10, removed, 1)]);
    expect(report()).toMatchObject({ ok: true, unexplained: [] });
  });

  it('does not let a row for removed symbols explain the silence of a connection', () => {
    appendJsonl('universe.jsonl', [...run, { t: H10, event: 'subscribed', conn: 1, symbols: ['SOLUSDT'] }]);
    const half = H10 + 30 * 60_000;
    writeDataFile(H10, [...regularFrames(H10, H11, 0), ...regularFrames(H10, half, 1)]);
    appendJsonl('gaps.jsonl', [
      { t: H11, reason: 'symbol-removed', conn: 1, symbols: ['XRPUSDT'], from: half - 20_000, to: H11 },
    ] satisfies RecorderGap[]);
    expect(report().unexplained.map((silence) => silence.conn)).toEqual([1]);
  });

  it('refuses a crashed file beside an otherwise complete hour', () => {
    appendJsonl('universe.jsonl', run);
    wholeHour();
    fs.writeFileSync(path.join(dir, `${dayFolder(H10)}/${DATA_STREAM}-${hourStr(H10)}.jsonl.gz.1.1.crashed-9`), 'x');
    expect(report()).toMatchObject({ ok: false, problems: [], refused: [], unexplained: [] });
  });

  it('refuses a symbol whose last word was a refusal, however short', () => {
    appendJsonl('universe.jsonl', run);
    wholeHour();
    const at = H10 + 60_000;
    appendJsonl('gaps.jsonl', [
      { t: at, reason: 'subscribe-failed', conn: 0, symbols: ['BTCUSDT'], from: at, to: at },
    ] satisfies RecorderGap[]);
    expect(report()).toMatchObject({ ok: false, failedSymbols: ['BTCUSDT'], refused: [], unexplained: [] });
  });

  it('refuses a window without a single frame, even when a gap covers all of it', () => {
    appendJsonl('universe.jsonl', run);
    appendJsonl('gaps.jsonl', [
      { t: H11, reason: 'process-start', conn: null, symbols: null, from: H10, to: H11 },
    ] satisfies RecorderGap[]);
    expect(report()).toMatchObject({ ok: false, totals: { frames: 0 }, unexplained: [], problems: [] });
  });

  it('does not count a torn line that lies wholly before the window', () => {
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
    expect(report()).toMatchObject({ ok: true, totals: { badRows: 0 } });
  });

  it.each([
    ['inside the silence limit of the window end', H11 - 10_000, true, []],
    ['older than the silence limit', H11 - 60_000, false, ['SOLUSDT']],
  ])('judges a symbol listed %s', (_name, listedAt, ok, never) => {
    appendJsonl('universe.jsonl', [
      ...run,
      { t: listedAt, event: 'universe', symbols: ['BTCUSDT', 'SOLUSDT'], added: ['SOLUSDT'], removed: [], rejected: [] },
    ] satisfies UniverseLine[]);
    wholeHour();
    expect(report()).toMatchObject({ ok, neverSubscribed: never });
  });
});


describe('buildReport judges a connection by its canary, not by pongs', () => {
  const run: UniverseLine[] = [
    { t: H10, event: 'start', carriedFrom: null },
    { t: H10, event: 'universe', symbols: ['BTCUSDT'], added: ['BTCUSDT'], removed: [], rejected: [] },
    { t: H10, event: 'subscribed', conn: 0, symbols: ['BTCUSDT'] },
  ];
  const report = () => buildReport(dir, H10, H11, STALE_AFTER_MS);
  const dataWithLiquidation = (extra: Array<{ t: number; conn: number; raw: string }> = []) => [
    liqFrame(H10 + 1_000, 0, [{ s: 'BTCUSDT', T: H10 + 900 }]),
    ...extra,
  ];

  it('a connection that delivers only pongs for an hour is reported silent', () => {
    appendJsonl('universe.jsonl', run);
    const pongs: Array<{ t: number; conn: number; raw: string }> = [];
    for (let t = H10 + 10_000; t < H11; t += 20_000) pongs.push(realPong(t, 0));
    writeDataFile(H10, dataWithLiquidation(pongs));
    writeBeat(H11);
    const r = report();
    expect(r.ok).toBe(false);
    expect(r.unexplained).toEqual([expect.objectContaining({ conn: 0, from: H10 + 1_000, to: H11 })]);
    // The pongs are still stored and counted as rows.
    expect(r.totals.frames).toBe(1 + pongs.length);
  });

  it('does not take the op ping or op pong frame of any venue shape for proof of life', () => {
    appendJsonl('universe.jsonl', run);
    const shapes = [{ op: 'pong' }, { op: 'ping' }, { ret_msg: 'pong' }];
    const rows: Array<{ t: number; conn: number; raw: string }> = [];
    for (let t = H10 + 10_000, i = 0; t < H11; t += 20_000, i++) rows.push({ t, conn: 0, raw: JSON.stringify(shapes[i % 3]) });
    writeDataFile(H10, [liqFrame(H10 + 1_000, 0, [{ s: 'BTCUSDT', T: H10 + 900 }]), ...rows]);
    writeBeat(H11);
    expect(report().unexplained).toEqual([expect.objectContaining({ conn: 0, from: H10 + 1_000, to: H11 })]);
  });

  it('canary rows count as the frames of their connection and keep a pong-only data stream OK', () => {
    appendJsonl('universe.jsonl', run);
    const pongs: Array<{ t: number; conn: number; raw: string }> = [];
    for (let t = H10 + 10_000; t < H11; t += 20_000) pongs.push(realPong(t, 0));
    writeDataFile(H10, dataWithLiquidation(pongs));
    writeCanaryFile(H10, canaryRows(H10, H11, 0));
    writeBeat(H11);
    const r = report();
    expect(r).toMatchObject({ ok: true, unexplained: [], problems: [] });
    // Canary rows are no data frames.
    expect(r.connections).toEqual([expect.objectContaining({ conn: 0, frames: 1 + pongs.length })]);
  });

  it('a canary that stops while pongs go on is an unexplained silence of that connection', () => {
    appendJsonl('universe.jsonl', run);
    const pongs: Array<{ t: number; conn: number; raw: string }> = [];
    for (let t = H10 + 10_000; t < H11; t += 20_000) pongs.push(realPong(t, 0));
    writeDataFile(H10, dataWithLiquidation(pongs));
    const mid = H10 + 30 * 60_000;
    writeCanaryFile(H10, [...canaryRows(H10, mid, 0), ...canaryRows(mid + 5 * 60_000, H11, 0)]);
    writeBeat(H11);
    const r = report();
    expect(r.ok).toBe(false);
    expect(r.unexplained).toEqual([expect.objectContaining({ conn: 0, from: expect.any(Number), to: expect.any(Number) })]);
    const silence = r.unexplained[0];
    expect(silence.ms).toBeGreaterThan(4 * 60_000);
    expect(silence.from).toBeGreaterThanOrEqual(mid - 5_000);
  });

  it('a recorded gap explains the silence of a canary, and so does a gap of the canary stream itself', () => {
    appendJsonl('universe.jsonl', run);
    const pongs: Array<{ t: number; conn: number; raw: string }> = [];
    for (let t = H10 + 10_000; t < H11; t += 20_000) pongs.push(realPong(t, 0));
    writeDataFile(H10, dataWithLiquidation(pongs));
    const mid = H10 + 30 * 60_000;
    writeCanaryFile(H10, [...canaryRows(H10, mid, 0), ...canaryRows(mid + 5 * 60_000, H11, 0)]);
    writeBeat(H11);
    expect(report().unexplained).toHaveLength(1);

    appendJsonl('gaps.jsonl', [
      { t: mid, reason: 'write-error', conn: null, symbols: null, from: mid - 2_000, to: mid + 5 * 60_000 + 2_000, stream: CANARY_STREAM },
    ] satisfies RecorderGap[]);
    expect(report().unexplained).toEqual([]);
    expect(report().ok).toBe(true);

    // A gap of the connection explains it as well.
    fs.rmSync(path.join(dir, 'gaps.jsonl'));
    appendJsonl('gaps.jsonl', [
      { t: mid, reason: 'stale', conn: 0, symbols: ['BTCUSDT'], from: mid - 2_000, to: mid + 5 * 60_000 + 2_000 },
    ] satisfies RecorderGap[]);
    expect(report().unexplained).toEqual([]);
  });

  it('a canary file that is not published makes the hour unpublished', () => {
    appendJsonl('universe.jsonl', run);
    writeDataFile(H10, [...regularFrames(H10, H11, 0)]);
    const tmp = path.join(dir, dayFolder(H10), `${CANARY_STREAM}-${hourStr(H10)}.jsonl.gz.1.1.tmp`);
    fs.writeFileSync(tmp, 'partial');
    writeBeat(H11);
    const r = report();
    expect(r.ok).toBe(false);
    expect(r.hours[0].unpublished).toEqual([`${dayFolder(H10)}/${CANARY_STREAM}-${hourStr(H10)}.jsonl.gz.1.1.tmp`]);
  });

  it('counts a canary row without a valid time or connection as a bad row', () => {
    appendJsonl('universe.jsonl', run);
    writeDataFile(H10, [...regularFrames(H10, H11, 0)]);
    writeCanaryFile(H10, [...canaryRows(H10, H11, 0), '{"t":"x","conn":0}', '{"t":1,"conn":-1}', 'not json']);
    writeBeat(H11);
    const r = report();
    expect(r.totals.badRows).toBe(3);
    expect(r.ok).toBe(false);
  });
});
