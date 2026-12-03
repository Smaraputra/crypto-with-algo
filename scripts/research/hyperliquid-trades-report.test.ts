// @vitest-environment node
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import zlib from 'node:zlib';

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  DATA_STREAM,
  INSTRUMENT_STREAM,
  STALE_AFTER_MS,
  type HyperliquidHeartbeat,
  type RecorderGap,
  type UniverseLine,
} from './hyperliquid-trades-recorder';
import {
  buildReport,
  formatReport,
  main,
  parseArgs,
  type ReportResult,
} from './hyperliquid-trades-report';

const HOUR_MS = 3_600_000;
const H10 = Date.UTC(2026, 10, 11, 10, 0, 0);
const H11 = H10 + HOUR_MS;
const H12 = H11 + HOUR_MS;

const ADDR_A = '0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';
const ADDR_B = '0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb';
const HASH_1 = '0x1111111111111111111111111111111111111111111111111111111111111111';
const HASH_2 = '0x2222222222222222222222222222222222222222222222222222222222222222';
const BAD_ADDR = '0xdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef';
const BAD_HASH = '0x9999999999999999999999999999999999999999999999999999999999999999';

let dir: string;

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), 'hl-report-'));
  writeBeat(H12 + 100 * HOUR_MS);
});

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

function writeBeat(coveredUntil: number | null): void {
  const beat: Partial<HyperliquidHeartbeat> = { t: H12 + 100 * HOUR_MS, coveredUntil };
  fs.writeFileSync(path.join(dir, 'heartbeat.json'), JSON.stringify(beat));
}

function writeGzLines(relPath: string, lines: string[]): number {
  const full = path.join(dir, relPath);
  fs.mkdirSync(path.dirname(full), { recursive: true });
  const body = lines.length > 0 ? `${lines.join('\n')}\n` : '';
  const gz = zlib.gzipSync(Buffer.from(body, 'utf8'));
  fs.writeFileSync(full, gz);
  return gz.length;
}

function writeDataFile(
  hourStart: number,
  rows: Array<{ t: number; raw: string } | string>,
  part?: number
): { relPath: string; size: number } {
  const day = dayFolder(hourStart);
  const hh = hourStr(hourStart);
  const suffix = part && part > 1 ? `.part${part}` : '';
  const relPath = `${day}/${DATA_STREAM}-${hh}${suffix}.jsonl.gz`;
  const lines = rows.map((r) => (typeof r === 'string' ? r : JSON.stringify(r)));
  const size = writeGzLines(relPath, lines);
  return { relPath, size };
}

function writeInstrumentFile(hourStart: number, lines: string[], part?: number): number {
  const day = dayFolder(hourStart);
  const hh = hourStr(hourStart);
  const suffix = part && part > 1 ? `.part${part}` : '';
  return writeGzLines(`${day}/${INSTRUMENT_STREAM}-${hh}${suffix}.jsonl.gz`, lines);
}

function appendJsonl(fileName: string, rows: object[]): void {
  const full = path.join(dir, fileName);
  fs.mkdirSync(path.dirname(full), { recursive: true });
  const content = rows.map((r) => JSON.stringify(r)).join('\n') + '\n';
  fs.appendFileSync(full, content, 'utf8');
}

function tradeFrame(
  t: number,
  items: Array<{ coin: string; tid: number; time: number; pad?: string }>
): { t: number; raw: string } {
  return {
    t,
    raw: JSON.stringify({
      channel: 'trades',
      data: items.map((it) => ({
        coin: it.coin,
        side: 'B',
        px: '100',
        sz: '1',
        time: it.time,
        hash: HASH_1,
        tid: it.tid,
        users: [ADDR_A, ADDR_B],
        ...(it.pad ? { pad: it.pad } : {}),
      })),
    }),
  };
}

function pongFrame(t: number): { t: number; raw: string } {
  return { t, raw: JSON.stringify({ channel: 'pong' }) };
}

/** A frame that is neither a pong nor a trade: it stands for what a live connection delivers regularly. */
function otherFrame(t: number): { t: number; raw: string } {
  return { t, raw: JSON.stringify({ channel: 'notification', data: { text: 'x' } }) };
}

function regularFrames(start: number, end: number, stepMs = 20_000): Array<{ t: number; raw: string }> {
  const out: Array<{ t: number; raw: string }> = [];
  for (let t = start + 10_000; t < end; t += stepMs) {
    out.push(otherFrame(t));
  }
  return out;
}

function regularPongs(start: number, end: number, stepMs = 20_000): Array<{ t: number; raw: string }> {
  const out: Array<{ t: number; raw: string }> = [];
  for (let t = start + 10_000; t < end; t += stepMs) {
    out.push(pongFrame(t));
  }
  return out;
}

let canaryTid = 100_000;

/** Live trades of a canary coin every minute, each with its own id and a lag of 5 ms. */
function canaryTrades(start: number, end: number, coin = 'BTC', stepMs = 60_000): Array<{ t: number; raw: string }> {
  const out: Array<{ t: number; raw: string }> = [];
  for (let t = start + 30_000; t < end; t += stepMs) out.push(tradeFrame(t, [{ coin, tid: ++canaryTid, time: t - 5 }]));
  return out;
}

describe('buildReport core accounting', () => {
  it('deduplicates trades across files and parts, counts beforeWindow and backlog, and computes lag excluding backlog', async () => {
    appendJsonl('universe.jsonl', [
      { t: H10, event: 'start', carriedFrom: null },
      { t: H10, event: 'selection', coins: ['BTC', 'ETH'] },
      { t: H10, event: 'universe', symbols: ['BTC', 'ETH', 'xyz:TSLA'], added: ['BTC', 'ETH', 'xyz:TSLA'], removed: [] },
      { t: H10, event: 'subscribed', symbols: ['BTC', 'ETH', 'xyz:TSLA'] },
    ] satisfies UniverseLine[]);

    // H10 main: 1 beforeWindow trade, 2 live trades (lags: 10, 20), 1 backlog trade (>= from, < t - 60_000)
    const h10MainRows = [
      ...regularFrames(H10, H10 + 30 * 60_000),
      ...canaryTrades(H10, H10 + 30 * 60_000),
      // beforeWindow: time < H10
      tradeFrame(H10 + 5_000, [{ coin: 'BTC', tid: 1, time: H10 - 5_000 }]),
      // live trade tid=2 (lag 10)
      tradeFrame(H10 + 15_000, [{ coin: 'BTC', tid: 2, time: H10 + 15_000 - 10 }]),
      // live trade tid=3 (lag 20) + backlog trade tid=4 (time >= H10, time < t - 60_000 -> unique trade, excluded from lag)
      tradeFrame(H10 + 120_000, [
        { coin: 'ETH', tid: 3, time: H10 + 120_000 - 20 },
        { coin: 'BTC', tid: 4, time: H10 + 1_000 },
      ]),
    ];

    // H10 part2: repeat of tid=2 and tid=1 (beforeWindow resent on reconnect), plus new live trade tid=5 (lag 30)
    const h10Part2Rows = [
      ...regularFrames(H10 + 30 * 60_000, H11),
      ...canaryTrades(H10 + 30 * 60_000, H11),
      tradeFrame(H10 + 31 * 60_000, [
        { coin: 'BTC', tid: 1, time: H10 - 5_000 },
        { coin: 'BTC', tid: 2, time: H10 + 15_000 - 10 },
        { coin: 'xyz:TSLA', tid: 5, time: H10 + 31 * 60_000 - 30 },
      ]),
    ];

    // H11 main: repeat of tid=5 across hour boundary + new live trades tid=6 (lag 40), tid=7 (lag 100)
    const h11Rows = [
      ...regularFrames(H11, H12),
      ...canaryTrades(H11, H12),
      tradeFrame(H11 + 15_000, [
        { coin: 'xyz:TSLA', tid: 5, time: H10 + 31 * 60_000 - 30 },
        { coin: 'BTC', tid: 6, time: H11 + 15_000 - 40 },
        { coin: 'ETH', tid: 7, time: H11 + 15_000 - 100 },
      ]),
    ];

    const f10 = writeDataFile(H10, h10MainRows);
    const f10p2 = writeDataFile(H10, h10Part2Rows, 2);
    const f11 = writeDataFile(H11, h11Rows);
    const inst10Size = writeInstrumentFile(H10, [JSON.stringify({ t: H10 + 1_000, status: 200, body: 'ok' })]);

    const report = await buildReport(dir, H10, H12, STALE_AFTER_MS);
    expect(report.ok).toBe(true);
    expect(report.selection).toEqual(['BTC', 'ETH']);
    expect(report.hours).toEqual([
      {
        hour: new Date(H10).toISOString(),
        files: 2,
        rows: h10MainRows.length + h10Part2Rows.length,
        trades: 4 + 60, // tid 2, 3, 4, 5 (tid 1 is beforeWindow) and one canary trade a minute
        compressedBytes: f10.size + f10p2.size,
        unpublished: [],
      },
      {
        hour: new Date(H11).toISOString(),
        files: 1,
        rows: h11Rows.length,
        trades: 2 + 60, // tid 6, 7 (tid 5 was already seen in H10) and the canary trades
        compressedBytes: f11.size,
        unpublished: [],
      },
    ]);
    expect(report.totals.rows).toBe(h10MainRows.length + h10Part2Rows.length + h11Rows.length);
    expect(report.totals.trades).toBe(6 + 120);
    expect(report.totals.repeats).toBe(3); // tid 1 resent, tid 2 resent, tid 5 resent
    expect(report.totals.beforeWindow).toBe(1); // tid 1 first seen with time < from
    expect(report.totals.badRows).toBe(0);
    expect(report.totals.compressedBytes).toBe(f10.size + f10p2.size + f11.size);
    expect(report.totals.rawBytes).toBeGreaterThan(0);

    // lagMs: only live unique trades: 120 canary trades with 5, then 10, 20, 30, 40, 100.
    expect(report.lagMs).toEqual({
      count: 125,
      p50: 5,
      p90: 5,
      p99: 40,
      max: 100,
    });

    // gbPerDay from 2 full hours
    expect(report.fullHours).toBe(2);
    expect(report.gbPerDay).toBeCloseTo((((f10.size + f10p2.size + f11.size) / 2) * 24) / 1e9, 12);
    expect(report.gbPerDayAllFiles).toBeCloseTo(
      (((f10.size + f10p2.size + f11.size + inst10Size) / 2) * 24) / 1e9,
      12
    );

    // Coin shares sum to 1
    const shareSum = report.coins.reduce((s, c) => s + c.share, 0);
    expect(shareSum).toBeCloseTo(1, 12);
    expect(report.coins.find((c) => c.coin === 'xyz:TSLA')?.dex).toBe(true);
    expect(report.coins.find((c) => c.coin === 'BTC')?.dex).toBe(false);
    expect(report.coins.every((c) => c.listed)).toBe(true);
  });

  it('computes gbPerDay from full hours only and returns null when none are full', async () => {
    appendJsonl('universe.jsonl', [
      { t: H10, event: 'start', carriedFrom: null },
      { t: H10, event: 'universe', symbols: ['BTC'], added: ['BTC'], removed: [] },
      { t: H10, event: 'subscribed', symbols: ['BTC'] },
    ] satisfies UniverseLine[]);

    const h10Rows = [...regularFrames(H10, H11), tradeFrame(H10 + 40 * 60_000, [{ coin: 'BTC', tid: 1, time: H10 + 40 * 60_000 - 5 }])];
    const h11Rows = [...regularFrames(H11, H12), tradeFrame(H11 + 10 * 60_000, [{ coin: 'BTC', tid: 2, time: H11 + 10 * 60_000 - 5 }])];

    writeDataFile(H10, h10Rows);
    const f11 = writeDataFile(H11, h11Rows);

    // Window starts mid-hour H10+30m -> only H11 is a full hour
    const partialStartReport = await buildReport(dir, H10 + 30 * 60_000, H12, STALE_AFTER_MS);
    expect(partialStartReport.fullHours).toBe(1);
    expect(partialStartReport.gbPerDay).toBeCloseTo((f11.size * 24) / 1e9, 12);

    // Window wholly within one partial hour -> 0 full hours -> null
    const noFullReport = await buildReport(dir, H10 + 30 * 60_000, H11, STALE_AFTER_MS);
    expect(noFullReport.fullHours).toBe(0);
    expect(noFullReport.gbPerDay).toBeNull();
    expect(noFullReport.gbPerDayAllFiles).toBeNull();
  });

  it('respects window edge rows (t === from included, t === to excluded)', async () => {
    appendJsonl('universe.jsonl', [
      { t: H10, event: 'universe', symbols: ['BTC'], added: ['BTC'], removed: [] },
      { t: H10, event: 'subscribed', symbols: ['BTC'] },
    ] satisfies UniverseLine[]);

    const pongs = regularFrames(H10, H11);
    writeDataFile(H10, [
      tradeFrame(H10 - 1, [{ coin: 'BTC', tid: 1, time: H10 - 1 }]),
      tradeFrame(H10, [{ coin: 'BTC', tid: 2, time: H10 }]),
      ...pongs,
      tradeFrame(H11, [{ coin: 'BTC', tid: 3, time: H11 }]),
    ]);

    const report = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(report.totals.rows).toBe(pongs.length + 1);
    expect(report.totals.trades).toBe(1);
    expect(report.coins.find((c) => c.coin === 'BTC')?.trades).toBe(1);
  });
});

describe('suggested cut', () => {
  it('drops largest non-dex coins until estimate is <= 0.9 GB and never suggests a dex coin', async () => {
    appendJsonl('universe.jsonl', [
      { t: H10, event: 'universe', symbols: ['xyz:BIG', 'BTC', 'ETH', 'SOL'], added: ['xyz:BIG', 'BTC', 'ETH', 'SOL'], removed: [] },
      { t: H10, event: 'subscribed', symbols: ['xyz:BIG', 'BTC', 'ETH', 'SOL'] },
    ] satisfies UniverseLine[]);

    // Craft a high-entropy compressed file > 50 MB in 1 hour so gbPerDay > 1.2 GB/day
    // Wait: 1 hour = 1/24 day. To get ~1.2 GB/day, 1 hour needs 50 MB compressed -> instead,
    // use incompressible/large frames or check exact math: 45 MB? Even faster: 24 hours? No, 1 hour of random base64?
    // Even smaller: 1e9 / 24 = 41,666,667 bytes per hour for 1 GB/day.
    // Wait: ~4.5 MB is 0.1 GB/day, 45 MB is slow to gzip in a test. Wait: gzip level 6 on random hex/base64:
    // Actually 1.2e9 / 24 = 50 MB. Wait - can we create a 42 MB single file, or 24 hours? No, 24 hours is only 1.8 MB/hr?
    // Still ~42 MB total. Or write 1 hour with 45 MB random bytes? Wait: crypto.randomBytes(50_000_000) takes ~0.1s, gzipping 50MB takes ~2s.
    //Wait: can we just check how fast gzipping 45 MB in node is? Actually, zlib.gzipSync(..., { level: 1 }) or write a valid gzip with stored blocks (level 0)!
    // YES! zlib.gzipSync(buf, { level: 0 }) creates a 100% valid gzip file of 50 MB in ~20ms!
    const rows: string[] = [];
    for (const t of regularFrames(H10, H11)) rows.push(JSON.stringify(t));

    // Proportional raw frame bytes: xyz:BIG = 50%, BTC = 30%, ETH = 15%, SOL = 5%
    // If gbPerDay = ~1.2 GB/d:
    // xyz:BIG (dex) = 0.60 GB/d (NEVER cut)
    // BTC (main)    = 0.36 GB/d -> remaining = 0.84 <= 0.9 -> cut BTC only!
    // Better: make BTC = 0.24 GB/d, ETH = 0.18 GB/d, SOL = 0.06 GB/d, xyz:BIG = 0.72 GB/d (total 1.20 GB/d):
    // Drop BTC (0.24) -> 0.96 > 0.9
    // Drop ETH (0.18) -> 0.78 <= 0.9 -> stop! Suggested cut = [BTC, ETH].
    const makePad = (targetLen: number) => 'x'.repeat(targetLen);
    const fDex = tradeFrame(H10 + 10_000, [{ coin: 'xyz:BIG', tid: 1, time: H10 + 10_000, pad: makePad(29_999_800) }]);
    const fBtc = tradeFrame(H10 + 20_000, [{ coin: 'BTC', tid: 2, time: H10 + 20_000, pad: makePad(9_999_800) }]);
    const fEth = tradeFrame(H10 + 30_000, [{ coin: 'ETH', tid: 3, time: H10 + 30_000, pad: makePad(7_499_800) }]);
    const fSol = tradeFrame(H10 + 40_000, [{ coin: 'SOL', tid: 4, time: H10 + 40_000, pad: makePad(2_499_800) }]);

    rows.push(JSON.stringify(fDex), JSON.stringify(fBtc), JSON.stringify(fEth), JSON.stringify(fSol));
    const full = path.join(dir, `${dayFolder(H10)}/${DATA_STREAM}-${hourStr(H10)}.jsonl.gz`);
    fs.mkdirSync(path.dirname(full), { recursive: true });
    fs.writeFileSync(full, zlib.gzipSync(Buffer.from(rows.join('\n') + '\n', 'utf8'), { level: 0 }));

    const report = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(report.gbPerDay).not.toBeNull();
    expect(report.gbPerDay!).toBeGreaterThan(1.0);
    expect(report.coins[0].coin).toBe('xyz:BIG');
    expect(report.coins[0].dex).toBe(true);
    expect(report.suggestedCut.map((c) => c.coin)).toEqual(['BTC', 'ETH']);
    expect(report.suggestedCut.some((c) => c.coin.includes(':'))).toBe(false);

    const text = formatReport(report);
    expect(text).toContain('Budget 1.00 GB a day: over');
    expect(text).toContain('Suggested cut:');
    expect(text).toContain('drop BTC');
    expect(text).toContain('drop ETH');
  });
});

describe('gaps, silences, refused, neverSubscribed, torn lines, and problems', () => {
  it('computes gaps by reason, gapUnionMs ignoring hl-instruments and partial-coin gaps, and unexplained silences', async () => {
    appendJsonl('universe.jsonl', [
      { t: H10, event: 'universe', symbols: ['BTC', 'ETH'], added: ['BTC', 'ETH'], removed: [] },
      { t: H10, event: 'subscribed', symbols: ['BTC', 'ETH'] },
    ] satisfies UniverseLine[]);

    const hole1Start = H10 + 10 * 60_000;
    const hole1End = H10 + 15 * 60_000;
    const hole2Start = H10 + 30 * 60_000;
    const hole2End = H10 + 35 * 60_000;
    const hole3Start = H10 + 45 * 60_000;
    const hole3End = H10 + 50 * 60_000;

    writeDataFile(H10, [
      ...regularFrames(H10, hole1Start + 10_000),
      tradeFrame(hole1Start, [{ coin: 'BTC', tid: 1, time: hole1Start }]),
      ...regularFrames(hole1End - 10_000, hole2Start + 10_000),
      ...regularFrames(hole2End - 10_000, hole3Start + 10_000),
      ...regularFrames(hole3End - 10_000, H11),
    ]);

    appendJsonl('gaps.jsonl', [
      // Hole 1: covered by disconnect naming every coin
      { t: hole1End, reason: 'disconnect', conn: 0, symbols: ['BTC', 'ETH'], from: hole1Start, to: hole1End },
      // Hole 2: gap only for hl-instruments -> ignored!
      { t: hole2End, reason: 'crashed-file', conn: null, symbols: null, from: hole2Start, to: hole2End, stream: INSTRUMENT_STREAM },
      // Hole 3: gap naming only BTC (not ETH) -> does not cover every coin!
      { t: hole3End, reason: 'stale', conn: 0, symbols: ['BTC'], from: hole3Start, to: hole3End },
    ] satisfies RecorderGap[]);

    const report = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(report.gaps).toEqual({
      disconnect: { count: 1, ms: 5 * 60_000 },
      'crashed-file': { count: 1, ms: 5 * 60_000 },
      stale: { count: 1, ms: 5 * 60_000 },
    });
    expect(report.gapUnionMs).toBe(5 * 60_000);
    expect(report.unexplained).toEqual([
      { from: hole2Start, to: hole2End, ms: 5 * 60_000 },
      { from: hole3Start, to: hole3End, ms: 5 * 60_000 },
    ]);
    expect(report.ok).toBe(false);
  });

  describe('an outage gap is judged against the coins in force at its time', () => {
    const holeStart = H10 + 10 * 60_000;
    const holeEnd = H10 + 15 * 60_000;
    let tid = 0;

    /** BTC trades every 20 s outside the hole: the feed is alive, so only the hole needs explaining. */
    function writeFeedWithHole(): void {
      const rows: Array<{ t: number; raw: string }> = [];
      for (let t = H10 + 10_000; t < H11; t += 20_000) {
        if (t >= holeStart && t < holeEnd) continue;
        rows.push(tradeFrame(t, [{ coin: 'BTC', tid: ++tid, time: t }]));
      }
      writeDataFile(H10, rows);
    }

    it('S1. a coin listed after the outage in the same window does not make the outage unexplained', async () => {
      appendJsonl('universe.jsonl', [
        { t: H10, event: 'start', carriedFrom: null },
        { t: H10, event: 'universe', symbols: ['BTC', 'ETH'], added: ['BTC', 'ETH'], removed: [] },
        { t: H10, event: 'subscribed', symbols: ['BTC', 'ETH'] },
        { t: H10 + 40 * 60_000, event: 'universe', symbols: ['BTC', 'ETH', 'SOL'], added: ['SOL'], removed: [] },
        { t: H10 + 40 * 60_000, event: 'subscribed', symbols: ['SOL'] },
      ] satisfies UniverseLine[]);
      writeFeedWithHole();
      // The recorder wrote this gap with the list in force when the outage ended: BTC and ETH.
      appendJsonl('gaps.jsonl', [
        { t: holeEnd, reason: 'disconnect', conn: 0, symbols: ['BTC', 'ETH'], from: holeStart, to: holeEnd },
      ] satisfies RecorderGap[]);

      const report = await buildReport(dir, H10, H11, STALE_AFTER_MS);
      expect(report.unexplained).toEqual([]);
      expect(report.canarySilences).toEqual([]);
      expect(report.gapUnionMs).toBe(5 * 60_000);
      expect(report.ok).toBe(true);
    });

    it('S1. a coin that left during the outage is not required in the gap, a coin that stayed still is', async () => {
      appendJsonl('universe.jsonl', [
        { t: H10, event: 'start', carriedFrom: null },
        { t: H10, event: 'universe', symbols: ['BTC', 'ETH', 'DOGE'], added: ['BTC', 'ETH', 'DOGE'], removed: [] },
        { t: H10, event: 'subscribed', symbols: ['BTC', 'ETH', 'DOGE'] },
        { t: H10 + 12 * 60_000, event: 'universe', symbols: ['BTC', 'ETH'], added: [], removed: ['DOGE'] },
      ] satisfies UniverseLine[]);
      writeFeedWithHole();
      appendJsonl('gaps.jsonl', [
        { t: holeEnd, reason: 'disconnect', conn: 0, symbols: ['BTC', 'ETH'], from: holeStart, to: holeEnd },
      ] satisfies RecorderGap[]);
      const removedOk = await buildReport(dir, H10, H11, STALE_AFTER_MS);
      expect(removedOk.unexplained).toEqual([]);

      // The same outage naming only BTC leaves ETH, which stayed, unaccounted for.
      fs.rmSync(path.join(dir, 'gaps.jsonl'));
      appendJsonl('gaps.jsonl', [
        { t: holeEnd, reason: 'disconnect', conn: 0, symbols: ['BTC'], from: holeStart, to: holeEnd },
      ] satisfies RecorderGap[]);
      const missing = await buildReport(dir, H10, H11, STALE_AFTER_MS);
      expect(missing.unexplained).toEqual([{ from: expect.any(Number), to: expect.any(Number), ms: expect.any(Number) }]);
      expect(missing.ok).toBe(false);
    });
  });

  it('item 5. an outage that runs past the window end, with a coin removed after the end but before the outage ended, is explained', async () => {
    const holeFrom = H10 + 55 * 60_000;
    const holeTo = H11 + 10 * 60_000;
    appendJsonl('universe.jsonl', [
      { t: H10, event: 'start', carriedFrom: null },
      { t: H10, event: 'universe', symbols: ['BTC', 'ETH', 'DOGE'], added: ['BTC', 'ETH', 'DOGE'], removed: [] },
      { t: H10, event: 'subscribed', symbols: ['BTC', 'ETH', 'DOGE'] },
      // Removed after the window end and before the outage ended.
      { t: H11 + 5 * 60_000, event: 'universe', symbols: ['BTC', 'ETH'], added: [], removed: ['DOGE'] },
    ] satisfies UniverseLine[]);
    const rows: Array<{ t: number; raw: string }> = [];
    for (let t = H10 + 10_000, tid = 0; t < holeFrom; t += 20_000) rows.push(tradeFrame(t, [{ coin: 'BTC', tid: ++tid, time: t }]));
    writeDataFile(H10, rows);
    // The recorder wrote the gap when the outage ended, with the list in force then: BTC and ETH.
    appendJsonl('gaps.jsonl', [
      { t: holeTo, reason: 'disconnect', conn: 0, symbols: ['BTC', 'ETH'], from: holeFrom, to: holeTo },
    ] satisfies RecorderGap[]);
    const report = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(report.unexplained).toEqual([]);
    expect(report.problems).toEqual([]);
    expect(report.ok).toBe(true);
  });

  it('tracks refused coins > maxSilenceMs and neverSubscribed respecting start/listing grace', async () => {
    const recent = H11 - 10_000;
    appendJsonl('universe.jsonl', [
      { t: H10, event: 'start', carriedFrom: null },
      { t: H10, event: 'universe', symbols: ['BTC', 'ETH'], added: ['BTC', 'ETH'], removed: [] },
      { t: H10, event: 'subscribed', symbols: ['BTC'] },
      // Restart 10s before end (< maxSilenceMs) listing SOL -> ignored because younger than maxSilenceMs
      { t: recent, event: 'start', carriedFrom: recent },
      { t: recent, event: 'universe', symbols: ['BTC', 'ETH', 'SOL'], added: ['SOL'], removed: [] },
    ] satisfies UniverseLine[]);

    writeDataFile(H10, [
      ...regularFrames(H10, H11),
      tradeFrame(H10 + 10_000, [{ coin: 'BTC', tid: 1, time: H10 + 10_000 }]),
    ]);

    appendJsonl('gaps.jsonl', [
      { t: H10 + 120_000, reason: 'subscribe-refused', conn: 0, symbols: ['ETH'], from: H10 + 10_000, to: H10 + 120_000 },
      { t: H10 + 150_000, reason: 'subscribe-refused', conn: 0, symbols: ['BTC'], from: H10 + 140_000, to: H10 + 150_000 },
    ] satisfies RecorderGap[]);

    const report = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(report.neverSubscribed).toEqual(['ETH']);
    expect(report.refused).toEqual([{ coin: 'ETH', ms: 110_000 }]);
    expect(report.ok).toBe(false);
  });

  it('leaves the backlog that follows an acknowledgement out of the lag, however young it is', async () => {
    appendJsonl('universe.jsonl', [
      { t: H10, event: 'start', carriedFrom: null },
      { t: H10, event: 'universe', symbols: ['BTC'], added: ['BTC'], removed: [] },
      { t: H10, event: 'subscribed', symbols: ['BTC'] },
    ] satisfies UniverseLine[]);
    const ack = (t: number) => ({
      t,
      raw: JSON.stringify({ channel: 'subscriptionResponse', data: { method: 'subscribe', subscription: { type: 'trades', coin: 'BTC' } } }),
    });
    writeDataFile(H10, [
      ...regularFrames(H10, H11),
      ack(H10 + 1_000),
      tradeFrame(H10 + 1_001, [{ coin: 'BTC', tid: 1, time: H10 - 30_000 + 31_001 }]),
      tradeFrame(H10 + 2_000, [{ coin: 'BTC', tid: 2, time: H10 + 2_000 - 7 }]),
      ack(H10 + 40_000),
      tradeFrame(H10 + 40_001, [{ coin: 'BTC', tid: 3, time: H10 + 20_000 }]),
      tradeFrame(H10 + 41_000, [{ coin: 'BTC', tid: 4, time: H10 + 41_000 - 9 }]),
    ].sort((a, b) => a.t - b.t));
    const report = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(report.totals.trades).toBe(4);
    expect(report.lagMs).toEqual({ count: 2, p50: 7, p90: 9, p99: 9, max: 9 });
  });

  it('counts torn/bad rows inside window, ignores torn lines wholly before window, and flags unpublished files', async () => {
    const old = H10 - HOUR_MS;
    appendJsonl('universe.jsonl', [{ t: old, event: 'start', carriedFrom: null }] satisfies UniverseLine[]);
    fs.appendFileSync(path.join(dir, 'universe.jsonl'), '{"t":\n');
    appendJsonl('universe.jsonl', [
      { t: H10 - 60_000, event: 'universe', symbols: ['BTC'], added: ['BTC'], removed: [] },
      { t: H10 - 60_000, event: 'subscribed', symbols: ['BTC'] },
    ] satisfies UniverseLine[]);

    appendJsonl('gaps.jsonl', [{ t: old, reason: 'stale', conn: 0, symbols: null, from: old, to: old + 1 }] satisfies RecorderGap[]);
    fs.appendFileSync(path.join(dir, 'gaps.jsonl'), '{"t":\n');
    appendJsonl('gaps.jsonl', [{ t: old + 2, reason: 'stale', conn: 0, symbols: null, from: old + 1, to: old + 2 }] satisfies RecorderGap[]);

    writeDataFile(H10, [
      ...regularFrames(H10, H11),
      ...canaryTrades(H10, H11),
      tradeFrame(H10 + 15_000, [{ coin: 'BTC', tid: 1, time: H10 + 15_000 }]),
    ]);

    const clean = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(clean.totals.badRows).toBe(0);
    expect(clean.ok).toBe(true);

    // Add a torn line in data file and a .tmp file -> badRows = 1, unpublished = 1, ok = false
    writeDataFile(H10, [
      ...regularFrames(H10, H11),
      ...canaryTrades(H10, H11),
      tradeFrame(H10 + 15_000, [{ coin: 'BTC', tid: 1, time: H10 + 15_000 }]),
      'not-json-row',
    ]);
    fs.writeFileSync(path.join(dir, `${dayFolder(H10)}/${DATA_STREAM}-${hourStr(H10)}.jsonl.gz.1.1.tmp`), 'partial');

    const dirty = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(dirty.totals.badRows).toBe(1);
    expect(dirty.hours[0].unpublished).toEqual([`${dayFolder(H10)}/${DATA_STREAM}-${hourStr(H10)}.jsonl.gz.1.1.tmp`]);
    expect(dirty.problems.some((p) => p.includes('unpublished'))).toBe(true);
    expect(dirty.ok).toBe(false);
  });
});

describe('privacy rule', () => {
  it('never leaks wallet addresses, users, or hashes in text, JSON, or errors even for a bad frame', async () => {
    appendJsonl('universe.jsonl', [
      { t: H10, event: 'universe', symbols: ['BTC'], added: ['BTC'], removed: [] },
      { t: H10, event: 'subscribed', symbols: ['BTC'] },
    ] satisfies UniverseLine[]);

    const badFramePayload = `{"channel":"trades","data":[{"coin":"BTC","users":["${BAD_ADDR}"],"hash":"${BAD_HASH}"`; // truncated bad JSON inside raw
    writeDataFile(H10, [
      ...regularFrames(H10, H11),
      tradeFrame(H10 + 15_000, [{ coin: 'BTC', tid: 1, time: H10 + 15_000 }]),
      { t: H10 + 25_000, raw: badFramePayload },
    ]);

    const outLines: string[] = [];
    const errLines: string[] = [];
    const code = await main(
      ['--dir', dir, '--from', new Date(H10).toISOString(), '--to', new Date(H11).toISOString(), '--json'],
      { stdout: (s) => outLines.push(s), stderr: (s) => errLines.push(s) }
    );
    expect(code).toBe(2); // bad frame -> badRows=1 -> NOT OK

    const jsonOutput = outLines.join('\n');
    const parsed = JSON.parse(jsonOutput) as ReportResult;
    expect(parsed.totals.badRows).toBe(1);
    const textOutput = formatReport(parsed);

    for (const haystack of [jsonOutput, textOutput, errLines.join('\n')]) {
      for (const secret of [ADDR_A, ADDR_B, HASH_1, HASH_2, BAD_ADDR, BAD_HASH, 'users']) {
        expect(haystack).not.toContain(secret);
      }
    }
  });
});

describe('CLI parseArgs and main', () => {
  it('computes default 24h window ending at the last full hour at least 120s old', () => {
    const beforeGrace = Date.UTC(2026, 10, 11, 12, 1, 59);
    const a1 = parseArgs(['--dir', '/tmp/hl'], beforeGrace);
    expect(a1.to).toBe(Date.UTC(2026, 10, 11, 11, 0, 0));
    expect(a1.from).toBe(a1.to - 24 * HOUR_MS);
    expect(a1.maxSilenceMs).toBe(STALE_AFTER_MS);

    const atGrace = Date.UTC(2026, 10, 11, 12, 2, 0);
    const a2 = parseArgs(['--dir', '/tmp/hl'], atGrace);
    expect(a2.to).toBe(Date.UTC(2026, 10, 11, 12, 0, 0));
    expect(a2.from).toBe(a2.to - 24 * HOUR_MS);
  });

  it('rejects bad arguments', () => {
    const now = Date.UTC(2026, 10, 11, 12, 5, 0);
    expect(() => parseArgs([], now)).toThrow();
    expect(() => parseArgs(['--dir'], now)).toThrow();
    expect(() => parseArgs(['--dir', '/tmp/hl', '--bogus'], now)).toThrow();
    expect(() => parseArgs(['--dir', '/tmp/hl', '--from', '2026-11-11T10:00:00'], now)).toThrow();
    expect(() => parseArgs(['--dir', '/tmp/hl', '--max-silence-ms', '500'], now)).toThrow();
    expect(() =>
      parseArgs(['--dir', '/tmp/hl', '--from', '2026-11-11T12:00:00Z', '--to', '2026-11-11T11:00:00Z'], now)
    ).toThrow();
  });

  it('returns 0 when OK, 2 when NOT OK, and 1 on bad args or unreadable folder', async () => {
    const out: string[] = [];
    const err: string[] = [];
    const deps = { stdout: (s: string) => out.push(s), stderr: (s: string) => err.push(s) };

    expect(await main(['--bad'], deps)).toBe(1);
    expect(err.length).toBe(1);

    err.length = 0;
    expect(
      await main(
        ['--dir', path.join(dir, 'missing'), '--from', new Date(H10).toISOString(), '--to', new Date(H11).toISOString()],
        deps
      )
    ).toBe(1);
    expect(err.length).toBe(1);

    // Empty folder -> 0 trades -> NOT OK -> exit 2
    out.length = 0;
    expect(
      await main(['--dir', dir, '--from', new Date(H10).toISOString(), '--to', new Date(H11).toISOString()], deps)
    ).toBe(2);
    expect(out[0]).toContain('RESULT: NOT OK');

    // Valid folder -> exit 0
    appendJsonl('universe.jsonl', [
      { t: H10, event: 'universe', symbols: ['BTC'], added: ['BTC'], removed: [] },
      { t: H10, event: 'subscribed', symbols: ['BTC'] },
    ] satisfies UniverseLine[]);
    writeDataFile(H10, [
      ...regularFrames(H10, H11),
      ...canaryTrades(H10, H11),
      tradeFrame(H10 + 15_000, [{ coin: 'BTC', tid: 1, time: H10 + 15_000 - 10 }]),
    ]);

    out.length = 0;
    expect(
      await main(['--dir', dir, '--from', new Date(H10).toISOString(), '--to', new Date(H11).toISOString()], deps)
    ).toBe(0);
    expect(out[0]).toContain('Budget 1.00 GB a day: within');
    expect(out[0]).toContain('Suggested cut:\n  none needed');
    expect(out[0]).toContain('RESULT: OK');

    out.length = 0;
    expect(
      await main(
        ['--dir', dir, '--from', new Date(H10).toISOString(), '--to', new Date(H11).toISOString(), '--json'],
        deps
      )
    ).toBe(0);
    expect((JSON.parse(out[0]) as ReportResult).ok).toBe(true);

    // Default 24h window via deps.now
    out.length = 0;
    const fakeNow = H11 + 2 * 60_000;
    const defaultCode = await main(['--dir', dir], { ...deps, now: () => fakeNow });
    expect(defaultCode).toBe(2); // earlier 23h have no data -> NOT OK
    expect(out[0]).toContain(`Window: ${new Date(H11 - 24 * HOUR_MS).toISOString()} to ${new Date(H11).toISOString()}`);
  });

  it('reports problems for missing heartbeat, short coveredUntil, missing universe, and limits text output to top 25 coins', async () => {
    const coins = Array.from({ length: 27 }, (_, i) => `C${String(i + 1).padStart(2, '0')}`);
    const frames = coins.map((c, idx) =>
      tradeFrame(H10 + 15_000 + idx, [{ coin: c, tid: idx + 1, time: H10 + 15_000, pad: 'a'.repeat(50 - idx) }])
    );
    writeDataFile(H10, [...regularFrames(H10, H11), ...frames]);

    // Missing universe.jsonl and short heartbeat
    writeBeat(H11 - 1);
    const shortReport = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(shortReport.ok).toBe(false);
    expect(shortReport.problems).toEqual([
      'no universe record',
      `coverage recorded only up to ${new Date(H11 - 1).toISOString()}`,
    ]);

    const text = formatReport(shortReport);
    expect(text).toContain('  C01  ');
    expect(text).toContain('  C25  ');
    expect(text).not.toContain('  C26  ');
    expect(text).not.toContain('  C27  ');

    // Missing heartbeat.json
    fs.rmSync(path.join(dir, 'heartbeat.json'));
    const noBeatReport = await buildReport(dir, H10, H11, STALE_AFTER_MS);
    expect(noBeatReport.problems).toEqual(['no universe record', 'no readable heartbeat.json']);
  });
});

describe('pongs and canary coins', () => {
  const listed = (symbols: string[]) =>
    appendJsonl('universe.jsonl', [
      { t: H10, event: 'universe', symbols, added: symbols, removed: [] },
      { t: H10, event: 'subscribed', symbols },
    ] satisfies UniverseLine[]);
  const run = () => buildReport(dir, H10, H11, STALE_AFTER_MS);

  it('a feed that only answers pings is reported as silent: pongs end no silence', async () => {
    listed(['BTC']);
    writeDataFile(H10, [tradeFrame(H10 + 1_000, [{ coin: 'BTC', tid: 1, time: H10 + 990 }]), ...regularPongs(H10, H11)]);
    const report = await run();
    expect(report.ok).toBe(false);
    expect(report.unexplained).toEqual([{ from: H10 + 1_000, to: H11, ms: H11 - H10 - 1_000 }]);
    // They are still stored rows.
    expect(report.totals.rows).toBe(1 + regularPongs(H10, H11).length);
  });

  it('other frames keep a connection alive in the general test, but not the canary coins', async () => {
    listed(['BTC', 'ETH', 'SOL']);
    const mid = H10 + 30 * 60_000;
    writeDataFile(H10, [
      ...regularFrames(H10, H11),
      ...canaryTrades(H10, mid),
      ...canaryTrades(mid + 10 * 60_000, H11, 'ETH'),
      ...canaryTrades(H10, H11, 'SOL', 20_000),
    ]);
    const report = await run();
    expect(report.unexplained).toEqual([]);
    expect(report.canarySilences).toHaveLength(1);
    const silence = report.canarySilences[0];
    expect(silence.ms).toBeGreaterThan(9 * 60_000);
    expect(silence.from).toBeGreaterThanOrEqual(mid - 60_000);
    expect(report.ok).toBe(false);
    expect(formatReport(report)).toContain('Silences of the canary coins (BTC, ETH):\n  ');
    expect(formatReport(report)).not.toContain('Silences of the canary coins (BTC, ETH):\n  none');
  });

  it('either canary coin is enough, and BTC with ETH trading in turn leaves no silence', async () => {
    listed(['BTC', 'ETH']);
    writeDataFile(H10, [...regularFrames(H10, H11), ...canaryTrades(H10, H11, 'BTC', 120_000), ...canaryTrades(H10 + 60_000, H11, 'ETH', 120_000)]);
    const report = await run();
    expect(report.canarySilences).toEqual([]);
    expect(report.ok).toBe(true);
  });

  it('a gap that names every coin explains a canary silence, one that names a single coin does not', async () => {
    listed(['BTC', 'ETH']);
    const from = H10 + 20 * 60_000;
    const to = H10 + 30 * 60_000;
    writeDataFile(H10, [...regularFrames(H10, H11), ...canaryTrades(H10, from), ...canaryTrades(to, H11)]);
    appendJsonl('gaps.jsonl', [{ t: to, reason: 'stale', conn: 0, symbols: ['BTC'], from, to }] satisfies RecorderGap[]);
    expect((await run()).canarySilences).toHaveLength(1);
    fs.rmSync(path.join(dir, 'gaps.jsonl'));
    appendJsonl('gaps.jsonl', [{ t: to, reason: 'stale', conn: 0, symbols: ['BTC', 'ETH'], from: from - 1_000, to: to + 1_000 }] satisfies RecorderGap[]);
    expect((await run()).canarySilences).toEqual([]);
  });

  it('looks for no canary silence when neither canary coin is listed', async () => {
    listed(['SOL']);
    writeDataFile(H10, [...regularFrames(H10, H11), ...canaryTrades(H10, H11, 'SOL')]);
    const report = await run();
    expect(report.canarySilences).toEqual([]);
    expect(report.ok).toBe(true);
  });
});
