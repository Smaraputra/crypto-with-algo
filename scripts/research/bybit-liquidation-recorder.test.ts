// @vitest-environment node
import { EventEmitter } from 'node:events';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import zlib from 'node:zlib';

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { FakeTapeSockets } from '@/test/fake-tape-socket';

import {
  ACK_TIMEOUT_MS,
  BYBIT_LINEAR_WS,
  BybitLiquidationRecorder,
  CANARY_RETRY_MS,
  CANARY_STALE_AFTER_MS,
  CANARY_STREAM,
  CANARY_TOPIC,
  DATA_STREAM,
  DEFAULT_MIN_FREE_GB,
  DEFAULT_REFRESH_HOURS,
  FAILED_RETRY_MS,
  FATAL_DEADLINE_MS,
  HEARTBEAT_EVERY_MS,
  INSTRUMENT_STREAM,
  main,
  parseArgs,
  PING_EVERY_MS,
  PING_MESSAGE,
  RECORDER_DIR,
  REFRESH_RETRY_MS,
  STALE_AFTER_MS,
  START_RETRY_MS,
  SUBSCRIBE_BATCH,
  TICK_MS,
  TOPIC_PREFIX,
  type BybitHeartbeat,
  type RecorderGap,
  type UniverseLine,
} from './bybit-liquidation-recorder';
import { BYBIT_REST_BASE, INSTRUMENTS_LIMIT, type FetchFn, type PageRecord } from './bybit-universe';
import { buildReport } from './stream-check';

const T0 = Date.UTC(2026, 10, 11, 12, 0, 0);

let dir: string;

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), 'bybit-liq-'));
  vi.useFakeTimers();
  vi.setSystemTime(T0);
});

afterEach(() => {
  vi.useRealTimers();
  fs.rmSync(dir, { recursive: true, force: true });
});

function symbolsList(count: number): string[] {
  return Array.from({ length: count }, (_, i) => `SYM${String(i + 1).padStart(3, '0')}USDT`);
}

function instrumentsBody(symbols: string[]): string {
  return JSON.stringify({
    retCode: 0,
    retMsg: 'OK',
    result: {
      category: 'linear',
      list: symbols.map((symbol) => ({
        symbol,
        contractType: 'LinearPerpetual',
        status: 'Trading',
        quoteCoin: 'USDT',
        settleCoin: 'USDT',
      })),
      nextPageCursor: '',
    },
  });
}

function okFetch(symbols: string[]): FetchFn {
  return async () => ({
    status: 200,
    text: async () => instrumentsBody(symbols),
  });
}

function readJsonl<T>(filePath: string): T[] {
  if (!fs.existsSync(filePath)) return [];
  const content = fs.readFileSync(filePath, 'utf8').trim();
  if (!content) return [];
  return content.split('\n').map((line) => JSON.parse(line) as T);
}

function readGaps(baseDir = dir): RecorderGap[] {
  return readJsonl<RecorderGap>(path.join(baseDir, 'gaps.jsonl'));
}

function readUniverse(baseDir = dir): UniverseLine[] {
  return readJsonl<UniverseLine>(path.join(baseDir, 'universe.jsonl'));
}

function readHeartbeat(baseDir = dir): BybitHeartbeat | null {
  const filePath = path.join(baseDir, 'heartbeat.json');
  if (!fs.existsSync(filePath)) return null;
  return JSON.parse(fs.readFileSync(filePath, 'utf8')) as BybitHeartbeat;
}

async function untilFs(check: () => boolean, probeDir = dir, maxRounds = 50_000): Promise<void> {
  for (let i = 0; i < maxRounds; i++) {
    if (check()) return;
    await fs.promises.stat(probeDir);
  }
  throw new Error('timed out waiting for fs');
}

function readPublishedRows<T>(stream: string, baseDir = dir): T[] {
  const rows: T[] = [];
  const entries = fs.readdirSync(baseDir).filter((n) => /^\d{4}-\d{2}-\d{2}$/.test(n)).sort();
  for (const day of entries) {
    const dayDir = path.join(baseDir, day);
    const files = fs
      .readdirSync(dayDir)
      .filter((n) => n.startsWith(`${stream}-`) && n.endsWith('.jsonl.gz'))
      .sort();
    for (const file of files) {
      const text = zlib.gunzipSync(fs.readFileSync(path.join(dayDir, file))).toString('utf8');
      for (const line of text.split('\n')) {
        if (line) rows.push(JSON.parse(line) as T);
      }
    }
  }
  return rows;
}

function ackAllSent(socket: ReturnType<FakeTapeSockets['last']>, over: Record<string, unknown> = {}): void {
  for (const msg of socket.sentJson()) {
    if (msg.op === 'subscribe' && typeof msg.req_id === 'string') {
      socket.message({
        success: true,
        ret_msg: '',
        conn_id: 'c1',
        req_id: msg.req_id,
        op: 'subscribe',
        ...over,
      });
    }
  }
}

interface LogEntry {
  event: string;
  fields: Record<string, unknown>;
}

function makeRecorder(opts: {
  fetchFn?: FetchFn;
  sockets?: FakeTapeSockets;
  logs?: LogEntry[];
  refreshEveryMs?: number;
  rev?: string | null;
  monotonic?: () => number;
  identity?: { host: string; pid: number };
  onFatal?: (reason: string) => void;
  canary?: boolean;
  sinkConfig?: NonNullable<ConstructorParameters<typeof BybitLiquidationRecorder>[0]['sinkConfig']>;
} = {}) {
  const sockets = opts.sockets ?? new FakeTapeSockets();
  const logs = opts.logs ?? [];
  const recorder = new BybitLiquidationRecorder({
    dir,
    socketFactory: sockets.factory,
    fetchFn: opts.fetchFn ?? okFetch(symbolsList(12)),
    log: (event, fields) => logs.push({ event, fields }),
    now: () => Date.now(),
    random: () => 0,
    minFreeBytes: 0,
    // Real file times against a faked clock: the growth check is tested in stream-sink.test.ts.
    sinkConfig: { liveFileWindowMs: 0, ...opts.sinkConfig },
    ...(opts.refreshEveryMs !== undefined ? { refreshEveryMs: opts.refreshEveryMs } : {}),
    ...(opts.rev !== undefined ? { rev: opts.rev } : {}),
    ...(opts.monotonic !== undefined ? { monotonic: opts.monotonic } : {}),
    ...(opts.identity !== undefined ? { identity: opts.identity } : {}),
    ...(opts.onFatal !== undefined ? { onFatal: opts.onFatal } : {}),
    // Off unless a test asks for it: these tests are about other behaviour and use pongs as proof of life.
    // The canary has its own tests (below).
    canary: opts.canary ?? false,
  });
  return { recorder, sockets, logs };
}

describe('BybitLiquidationRecorder', () => {
  it('1. starts with 12 symbols, sends two subscribe batches, updates snapshot and universe.jsonl, and writes no gap', async () => {
    const symbols = symbolsList(12);
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbols) });

    await recorder.start();
    expect(sockets.sockets).toHaveLength(1);
    const sock = sockets.last();
    expect(sock.url).toBe(BYBIT_LINEAR_WS);
    expect(sock.sent).toEqual([]);

    sock.open();
    const sent = sock.sentJson();
    expect(sent).toHaveLength(2);
    expect(sent[0]).toEqual({
      op: 'subscribe',
      req_id: 's0-1',
      args: symbols.slice(0, SUBSCRIBE_BATCH).map((s) => `${TOPIC_PREFIX}${s}`),
    });
    expect(sent[1]).toEqual({
      op: 'subscribe',
      req_id: 's0-2',
      args: symbols.slice(SUBSCRIBE_BATCH).map((s) => `${TOPIC_PREFIX}${s}`),
    });
    expect(sent[0].req_id).not.toBe(sent[1].req_id);

    vi.advanceTimersByTime(100);
    sock.message({ success: true, ret_msg: '', conn_id: 'c1', req_id: sent[0].req_id, op: 'subscribe' });
    expect(recorder.snapshot()).toMatchObject({ subscribed: 10, shardsLive: 0, shardsConnected: 1 });

    vi.advanceTimersByTime(50);
    sock.message({ success: true, ret_msg: '', conn_id: 'c1', req_id: sent[1].req_id, op: 'subscribe' });
    expect(recorder.snapshot()).toMatchObject({
      symbols,
      shards: 1,
      shardsConnected: 1,
      shardsLive: 1,
      subscribed: 12,
      failed: [],
    });

    await recorder.stop('SIGTERM');

    expect(readGaps()).toEqual([]);
    expect(readUniverse()).toEqual([
      { t: T0, event: 'start', carriedFrom: null },
      { t: T0, event: 'universe', symbols, added: symbols, removed: [], rejected: [] },
      { t: T0 + 100, event: 'subscribed', conn: 0, symbols: symbols.slice(0, 10) },
      { t: T0 + 150, event: 'subscribed', conn: 0, symbols: symbols.slice(10) },
    ]);
    const pages = readPublishedRows<PageRecord>(INSTRUMENT_STREAM);
    expect(pages).toEqual([
      {
        t: T0,
        url: `${BYBIT_REST_BASE}/v5/market/instruments-info?category=linear&status=Trading&limit=${INSTRUMENTS_LIMIT}`,
        status: 200,
        body: instrumentsBody(symbols),
      },
    ]);
  });

  it('2. stores every frame unchanged including pong, ack, liquidation, and non-json text with receipt t and conn', async () => {
    const symbols = symbolsList(2);
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbols) });

    await recorder.start();
    const sock = sockets.last();
    sock.open();
    const reqId = sock.sentJson()[0].req_id as string;

    const ackFrame = JSON.stringify({ success: true, ret_msg: '', conn_id: 'c1', req_id: reqId, op: 'subscribe' });
    const pongFrame = '{"success":true,"ret_msg":"pong","conn_id":"c1","op":"ping"}';
    const rawGarbage = 'not json';
    const liqFrame = JSON.stringify({
      topic: 'allLiquidation.SYM001USDT',
      type: 'snapshot',
      ts: T0 + 250,
      data: [{ T: T0 + 200, s: 'SYM001USDT', S: 'Sell', v: '100', p: '1.5' }],
    });

    vi.advanceTimersByTime(10);
    sock.message(ackFrame);
    vi.advanceTimersByTime(20);
    sock.message(pongFrame);
    vi.advanceTimersByTime(30);
    sock.message(rawGarbage);
    vi.advanceTimersByTime(40);
    sock.message(liqFrame);

    await recorder.stop('SIGTERM');

    const rows = readPublishedRows<{ t: number; conn: number; raw: string }>(DATA_STREAM);
    expect(rows).toEqual([
      { t: T0 + 10, conn: 0, raw: ackFrame },
      { t: T0 + 30, conn: 0, raw: pongFrame },
      { t: T0 + 60, conn: 0, raw: rawGarbage },
      { t: T0 + 100, conn: 0, raw: liqFrame },
    ]);
  });

  it('3. splits 151 symbols across two sockets of 150 and 1 symbols', async () => {
    const symbols = symbolsList(151);
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbols) });

    await recorder.start();
    expect(sockets.sockets).toHaveLength(2);
    const [s0, s1] = sockets.sockets;
    s0.open();
    s1.open();

    const s0Args = s0.sentJson().flatMap((m) => m.args as string[]);
    const s1Args = s1.sentJson().flatMap((m) => m.args as string[]);
    expect(s0.sentJson()).toHaveLength(15);
    expect(s1.sentJson()).toHaveLength(1);
    expect(s0Args).toHaveLength(150);
    expect(s1Args).toHaveLength(1);

    ackAllSent(s0);
    ackAllSent(s1);
    expect(recorder.snapshot()).toMatchObject({
      shards: 2,
      shardsConnected: 2,
      shardsLive: 2,
      subscribed: 151,
    });

    await recorder.stop('SIGTERM');
  });

  it('4. disconnect after live keeps from at last frame across two failed reconnect attempts', async () => {
    const symbols = symbolsList(3);
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbols) });

    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    ackAllSent(s1);

    await vi.advanceTimersByTimeAsync(2_000);
    s1.message('{"ret_msg":"pong"}');
    const lastFrameAt = T0 + 2_000;

    await vi.advanceTimersByTimeAsync(1_000);
    s1.serverClose(1006);

    // Attempt 1 (500 ms backoff with random=0) fails immediately on close
    await vi.advanceTimersByTimeAsync(500);
    expect(sockets.sockets).toHaveLength(2);
    sockets.last().serverClose(1006);

    // Attempt 2 (1000 ms backoff) times out connecting (15_000 ms)
    await vi.advanceTimersByTimeAsync(1_000);
    expect(sockets.sockets).toHaveLength(3);
    await vi.advanceTimersByTimeAsync(15_000);

    // Attempt 3 (2000 ms backoff) opens and acks
    await vi.advanceTimersByTimeAsync(2_000);
    expect(sockets.sockets).toHaveLength(4);
    const s4 = sockets.last();
    s4.open();
    await vi.advanceTimersByTimeAsync(100);
    const ackTime = Date.now();
    ackAllSent(s4);

    await recorder.stop('SIGTERM');

    expect(readGaps()).toEqual([
      {
        t: ackTime,
        reason: 'disconnect',
        conn: 0,
        symbols,
        from: lastFrameAt,
        to: ackTime,
      },
    ]);
  });

  it('5. sends ping every 20s and closes/reconnects with stale gap after STALE_AFTER_MS of silence', async () => {
    const symbols = symbolsList(2);
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbols) });

    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    ackAllSent(s1);
    const lastFrameAt = T0;

    await vi.advanceTimersByTimeAsync(PING_EVERY_MS);
    expect(s1.sent.filter((m) => m === PING_MESSAGE)).toHaveLength(1);

    await vi.advanceTimersByTimeAsync(PING_EVERY_MS);
    expect(s1.sent.filter((m) => m === PING_MESSAGE)).toHaveLength(2);

    // Total silence exceeds STALE_AFTER_MS (50_000) at watchdog tick (55_000)
    await vi.advanceTimersByTimeAsync(STALE_AFTER_MS - 2 * PING_EVERY_MS + 5_000);
    expect(s1.closed).toBe(true);

    // Reconnects after backoff (500 ms)
    await vi.advanceTimersByTimeAsync(500);
    expect(sockets.sockets).toHaveLength(2);
    const s2 = sockets.last();
    s2.open();
    await vi.advanceTimersByTimeAsync(50);
    const ackTime = Date.now();
    ackAllSent(s2);

    await recorder.stop('SIGTERM');

    expect(readGaps()).toEqual([
      {
        t: ackTime,
        reason: 'stale',
        conn: 0,
        symbols,
        from: lastFrameAt,
        to: ackTime,
      },
    ]);
  });

  it('6. unacknowledged subscribe closes socket after ACK_TIMEOUT_MS, opens a new one, and opens subscribe-timeout gap when live', async () => {
    const initial = symbolsList(2);
    const expanded = symbolsList(3);
    let fetchCount = 0;
    const fetchFn: FetchFn = async () => {
      fetchCount++;
      return { status: 200, text: async () => instrumentsBody(fetchCount === 1 ? initial : expanded) };
    };
    const { recorder, sockets } = makeRecorder({ fetchFn, refreshEveryMs: 30_000 });

    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    // Unacked on initial start (never live yet) -> closes after ACK_TIMEOUT_MS, no gap opened
    await vi.advanceTimersByTimeAsync(ACK_TIMEOUT_MS);
    expect(s1.closed).toBe(true);
    await vi.advanceTimersByTimeAsync(500);
    expect(sockets.sockets).toHaveLength(2);
    const s2 = sockets.last();
    s2.open();
    ackAllSent(s2);
    expect(recorder.snapshot().shardsLive).toBe(1);

    // Advance to refresh at 30_000 -> SYM003USDT is subscribed on live s2, leave it unacked
    await vi.advanceTimersByTimeAsync(30_000);
    // The two symbols of the unanswered batch were asked one by one, and the new one on its own.
    const sentBefore = s2.sentJson().filter((m) => m.op === 'subscribe');
    expect(sentBefore.map((m) => (m.args as string[]).length)).toEqual([1, 1, 1]);

    await vi.advanceTimersByTimeAsync(ACK_TIMEOUT_MS);
    expect(s2.closed).toBe(true);
    await vi.advanceTimersByTimeAsync(500);
    expect(sockets.sockets).toHaveLength(3);
    const s3 = sockets.last();
    s3.open();
    await vi.advanceTimersByTimeAsync(50);
    const ackTime = Date.now();
    ackAllSent(s3);

    await recorder.stop('SIGTERM');

    expect(readGaps()).toEqual([
      {
        t: ackTime,
        reason: 'subscribe-timeout',
        conn: 0,
        symbols: expanded,
        from: T0 + 10_500,
        to: ackTime,
      },
    ]);
  });

  it('7. resends rejected batch one by one, records failed symbol and contiguous subscribe-failed gaps, treats already subscribed as success', async () => {
    const symbols = symbolsList(3);
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbols) });

    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    const batchReqId = s1.sentJson()[0].req_id as string;

    await vi.advanceTimersByTimeAsync(100);
    s1.message({ success: false, ret_msg: 'batch rejected', req_id: batchReqId, op: 'subscribe' });

    const retries = s1.sentJson().slice(1);
    expect(retries).toHaveLength(3);
    expect(retries.map((r) => r.args)).toEqual([
      [`${TOPIC_PREFIX}${symbols[0]}`],
      [`${TOPIC_PREFIX}${symbols[1]}`],
      [`${TOPIC_PREFIX}${symbols[2]}`],
    ]);

    await vi.advanceTimersByTimeAsync(100);
    const failTime = T0 + 200;
    s1.message({ success: true, ret_msg: '', req_id: retries[0].req_id, op: 'subscribe' });
    s1.message({ success: false, ret_msg: 'error:already subscribed', req_id: retries[1].req_id, op: 'subscribe' });
    s1.message({ success: false, ret_msg: 'invalid symbol', req_id: retries[2].req_id, op: 'subscribe' });

    expect(recorder.snapshot()).toMatchObject({
      shardsLive: 1,
      subscribed: 2,
      failed: [symbols[2]],
    });

    // Disconnect and reconnect where all 3 succeed
    await vi.advanceTimersByTimeAsync(1_000);
    const lastFrameAt = Date.now();
    s1.message('{"ret_msg":"pong"}');
    s1.serverClose(1006);

    await vi.advanceTimersByTimeAsync(500);
    const s2 = sockets.last();
    s2.open();
    await vi.advanceTimersByTimeAsync(50);
    const recoverTime = Date.now();
    ackAllSent(s2);

    expect(recorder.snapshot()).toMatchObject({
      shardsLive: 1,
      subscribed: 3,
      failed: [],
    });

    await recorder.stop('SIGTERM');

    expect(readGaps()).toEqual([
      {
        t: failTime,
        reason: 'subscribe-failed',
        conn: 0,
        symbols: [symbols[2]],
        from: failTime,
        to: failTime,
      },
      {
        t: recoverTime,
        reason: 'subscribe-failed',
        conn: 0,
        symbols: [symbols[2]],
        from: failTime,
        to: recoverTime,
      },
      {
        t: recoverTime,
        reason: 'disconnect',
        conn: 0,
        symbols,
        from: lastFrameAt,
        to: recoverTime,
      },
    ]);
  });

  it('8. restart writes one process-start gap from first coveredUntil to own first complete time only after ALL shards are complete', async () => {
    const syms1 = symbolsList(2);
    const r1 = makeRecorder({ fetchFn: okFetch(syms1) });
    await r1.recorder.start();
    r1.sockets.last().open();
    await vi.advanceTimersByTimeAsync(1_000);
    ackAllSent(r1.sockets.last());
    await vi.advanceTimersByTimeAsync(5_000);
    r1.sockets.last().message('{"ret_msg":"pong"}');
    const firstCoveredUntil = Date.now();
    await vi.advanceTimersByTimeAsync(1_000);
    await r1.recorder.stop('SIGTERM');
    expect(readHeartbeat()?.coveredUntil).toBe(firstCoveredUntil);

    // Advance 10 minutes before second recorder starts with 151 symbols
    await vi.advanceTimersByTimeAsync(10 * 60_000);
    const syms2 = symbolsList(151);
    const r2 = makeRecorder({ fetchFn: okFetch(syms2) });
    await r2.recorder.start();
    expect(r2.sockets.sockets).toHaveLength(2);
    const [s0, s1] = r2.sockets.sockets;
    s0.open();
    s1.open();

    await vi.advanceTimersByTimeAsync(100);
    ackAllSent(s0);
    // Only shard 0 complete so far: no process-start gap yet
    await vi.advanceTimersByTimeAsync(10);
    expect(readGaps()).toEqual([]);

    await vi.advanceTimersByTimeAsync(200);
    const allCompleteAt = Date.now();
    ackAllSent(s1);

    await r2.recorder.stop('SIGTERM');

    expect(readGaps()).toEqual([
      {
        t: allCompleteAt,
        reason: 'process-start',
        conn: null,
        symbols: null,
        from: firstCoveredUntil,
        to: allCompleteAt,
      },
    ]);
  });

  it('9. a second recorder that stops before ever complete keeps carried coveredUntil, and third uses that same start', async () => {
    const syms = symbolsList(2);
    const r1 = makeRecorder({ fetchFn: okFetch(syms) });
    await r1.recorder.start();
    r1.sockets.last().open();
    await vi.advanceTimersByTimeAsync(1_000);
    const originalCovered = Date.now();
    ackAllSent(r1.sockets.last());
    await r1.recorder.stop('SIGTERM');

    await vi.advanceTimersByTimeAsync(60_000);
    const r2 = makeRecorder({ fetchFn: okFetch(syms) });
    await r2.recorder.start();
    r2.sockets.last().open();
    // Never ack r2
    await vi.advanceTimersByTimeAsync(5_000);
    await r2.recorder.stop('SIGTERM');

    const beat2 = readHeartbeat();
    expect(beat2?.coveredUntil).toBe(originalCovered);
    expect(beat2?.stopped).toBe(true);
    expect(readGaps()).toEqual([]);

    await vi.advanceTimersByTimeAsync(60_000);
    const r3 = makeRecorder({ fetchFn: okFetch(syms) });
    await r3.recorder.start();
    r3.sockets.last().open();
    await vi.advanceTimersByTimeAsync(500);
    const r3Complete = Date.now();
    ackAllSent(r3.sockets.last());
    await r3.recorder.stop('SIGTERM');

    expect(readGaps()).toEqual([
      {
        t: r3Complete,
        reason: 'process-start',
        conn: null,
        symbols: null,
        from: originalCovered,
        to: r3Complete,
      },
    ]);
  });

  it('10. after a crash without stop, next start writes process-start gap from the minute heartbeat coveredUntil', async () => {
    const syms = symbolsList(2);
    const r1 = makeRecorder({ fetchFn: okFetch(syms) });
    await r1.recorder.start();
    r1.sockets.last().open();
    await vi.advanceTimersByTimeAsync(500);
    ackAllSent(r1.sockets.last());
    await vi.advanceTimersByTimeAsync(19_500);
    const lastFrame = Date.now();
    r1.sockets.last().message('{"ret_msg":"pong"}');

    // Advance to the minute timer (t = T0 + 60_000) without calling stop()
    await vi.advanceTimersByTimeAsync(HEARTBEAT_EVERY_MS - 20_000);
    await untilFs(() => readHeartbeat()?.t === T0 + HEARTBEAT_EVERY_MS);
    const beat = readHeartbeat();
    expect(beat?.coveredUntil).toBe(lastFrame);
    expect(beat?.stopped).toBe(false);

    // A crash: copy the folder as it is now, then stop r1 (which only changes the original folder).
    const crashDir = fs.mkdtempSync(path.join(os.tmpdir(), 'bybit-crash-'));
    try {
      fs.cpSync(dir, crashDir, { recursive: true });
      await r1.recorder.stop('SIGKILL-cleanup');

      await vi.advanceTimersByTimeAsync(5 * 60_000);
      const s2Sockets = new FakeTapeSockets();
      const r2 = new BybitLiquidationRecorder({
        dir: crashDir,
        socketFactory: s2Sockets.factory,
        fetchFn: okFetch(syms),
        log: () => undefined,
        now: () => Date.now(),
        random: () => 0,
        minFreeBytes: 0,
        sinkConfig: { liveFileWindowMs: 0 },
      });
      await r2.start();
      s2Sockets.last().open();
      await vi.advanceTimersByTimeAsync(200);
      const r2Complete = Date.now();
      ackAllSent(s2Sockets.last());
      await r2.stop('SIGTERM');

      const gaps = readGaps(crashDir);
      const processStartGaps = gaps.filter((g) => g.reason === 'process-start');
      expect(processStartGaps).toEqual([
        {
          t: r2Complete,
          reason: 'process-start',
          conn: null,
          symbols: null,
          from: lastFrame,
          to: r2Complete,
        },
      ]);
    } finally {
      fs.rmSync(crashDir, { recursive: true, force: true });
    }
  });

  it('11. with one shard down, coveredUntil equals that shard gap from while the other keeps receiving', async () => {
    const syms = symbolsList(151);
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(syms) });

    await recorder.start();
    const [s0, s1] = sockets.sockets;
    s0.open();
    s1.open();
    ackAllSent(s0);
    ackAllSent(s1);

    await vi.advanceTimersByTimeAsync(1_000);
    const s0Last = Date.now();
    s0.message('{"ret_msg":"pong"}');

    await vi.advanceTimersByTimeAsync(1_000);
    s0.serverClose(1006);

    await vi.advanceTimersByTimeAsync(200);
    s1.message('{"ret_msg":"pong"}');
    await vi.advanceTimersByTimeAsync(200);
    s1.message('{"ret_msg":"pong"}');

    expect(recorder.snapshot().coveredUntil).toBe(s0Last);
    expect(recorder.snapshot()).toMatchObject({
      shards: 2,
      shardsConnected: 1,
      shardsLive: 1,
    });

    await recorder.stop('SIGTERM');
  });

  it('12. handles initial fetch failure with previous list (fallback + 5m retry) and without previous list (30s retry + stop cancels)', async () => {
    // Part A: previous heartbeat exists -> starts immediately with previous symbols, retries after 5 minutes
    const prevSyms = symbolsList(2);
    const nextSyms = symbolsList(3);
    const prevBeat: BybitHeartbeat = {
      t: T0 - 10_000,
      rev: null,
      startedAt: T0 - 60_000,
      coveredUntil: T0 - 12_000,
      universeAt: T0 - 60_000,
      symbols: prevSyms,
      shards: 1,
      shardsConnected: 1,
      shardsLive: 1,
      canaryShards: 0,
      subscribed: 2,
      failed: [],
      framesLastMinute: 0,
      liquidationsLastMinute: 0,
      lagMsP50: null,
      lagMsP99: null,
      lagMsMax: null,
      rowsRefused: 0,
      linesRefused: 0,
      heartbeatsRefused: 0,
      linesWaiting: 0,
      partsWaiting: 0,
      diskFloor: false,
      freeGb: null,
      stopped: true,
    };
    fs.writeFileSync(path.join(dir, 'heartbeat.json'), JSON.stringify(prevBeat));

    let call = 0;
    const fetchA: FetchFn = async () => {
      call++;
      if (call === 1) return { status: 503, text: async () => 'unavailable' };
      return { status: 200, text: async () => instrumentsBody(nextSyms) };
    };
    const rA = makeRecorder({ fetchFn: fetchA });
    await rA.recorder.start();
    expect(rA.sockets.sockets).toHaveLength(1);
    const sA = rA.sockets.last();
    sA.open();
    expect(sA.sentJson()[0].args).toEqual(prevSyms.map((s) => `${TOPIC_PREFIX}${s}`));
    ackAllSent(sA);

    await vi.advanceTimersByTimeAsync(REFRESH_RETRY_MS - 1_000);
    expect(call).toBe(1);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(call).toBe(2);
    expect(rA.recorder.snapshot().symbols).toEqual(nextSyms);
    await rA.recorder.stop('SIGTERM');
    const pagesA = readPublishedRows<PageRecord>(INSTRUMENT_STREAM);
    expect(pagesA.map((p) => p.status)).toEqual([503, 200]);

    // Part B: no previous list -> no socket, retries after START_RETRY_MS (30s), then starts
    const dirB = fs.mkdtempSync(path.join(os.tmpdir(), 'bybit-b-'));
    try {
      let callsB = 0;
      const socksB = new FakeTapeSockets();
      const logsB: LogEntry[] = [];
      const rB = new BybitLiquidationRecorder({
        dir: dirB,
        socketFactory: socksB.factory,
        fetchFn: async () => {
          callsB++;
          if (callsB === 1) throw new Error('offline');
          return { status: 200, text: async () => instrumentsBody(prevSyms) };
        },
        log: (event, fields) => logsB.push({ event, fields }),
        now: () => Date.now(),
        random: () => 0,
        minFreeBytes: 0,
        sinkConfig: { liveFileWindowMs: 0 },
      });

      let resolved = false;
      const startP = rB.start().then(() => {
        resolved = true;
      });
      await untilFs(() => logsB.some((l) => l.event === 'universe-failed'), dirB);
      expect(resolved).toBe(false);
      expect(socksB.sockets).toHaveLength(0);

      await vi.advanceTimersByTimeAsync(START_RETRY_MS);
      await startP;
      expect(resolved).toBe(true);
      expect(socksB.sockets).toHaveLength(1);
      await rB.stop('SIGTERM');
    } finally {
      fs.rmSync(dirB, { recursive: true, force: true });
    }

    // Part C: stop during retry loop ends it and no socket is ever opened
    const dirC = fs.mkdtempSync(path.join(os.tmpdir(), 'bybit-c-'));
    try {
      const socksC = new FakeTapeSockets();
      const rC = new BybitLiquidationRecorder({
        dir: dirC,
        socketFactory: socksC.factory,
        fetchFn: async () => ({ status: 500, text: async () => 'err' }),
        log: () => undefined,
        now: () => Date.now(),
        random: () => 0,
        minFreeBytes: 0,
        sinkConfig: { liveFileWindowMs: 0 },
      });
      let resolvedC = false;
      const startC = rC.start().then(() => {
        resolvedC = true;
      });
      await vi.advanceTimersByTimeAsync(100);
      expect(socksC.sockets).toHaveLength(0);
      await rC.stop('SIGTERM');
      await startC;
      expect(resolvedC).toBe(true);
      await vi.advanceTimersByTimeAsync(10 * START_RETRY_MS);
      expect(socksC.sockets).toHaveLength(0);
    } finally {
      fs.rmSync(dirC, { recursive: true, force: true });
    }
  });

  it('13. schedules an hourly refresh by default, handles 1 added and 1 removed leaving other shard untouched, and retries refused shrunken list in 5m', async () => {
    // A new listing is not recorded until the next refresh, so the default is one hour.
    expect(DEFAULT_REFRESH_HOURS).toBe(1);
    const setTimeoutSpy = vi.spyOn(globalThis, 'setTimeout');
    const defaultDir = fs.mkdtempSync(path.join(os.tmpdir(), 'bybit-24h-'));
    try {
      const defSockets = new FakeTapeSockets();
      const defRec = new BybitLiquidationRecorder({
        dir: defaultDir,
        socketFactory: defSockets.factory,
        fetchFn: okFetch(symbolsList(2)),
        log: () => undefined,
        now: () => Date.now(),
        random: () => 0,
        minFreeBytes: 0,
        sinkConfig: { liveFileWindowMs: 0 },
      });
      await defRec.start();
      expect(setTimeoutSpy.mock.calls.some(([, ms]) => ms === DEFAULT_REFRESH_HOURS * 3_600_000)).toBe(true);
      await defRec.stop('SIGTERM');
    } finally {
      setTimeoutSpy.mockRestore();
      fs.rmSync(defaultDir, { recursive: true, force: true });
    }

    const initial = symbolsList(151); // shard 0: SYM001..SYM150, shard 1: SYM151
    const updated = [...initial.slice(1), 'ZZZNEWUSDT']; // SYM001USDT removed, ZZZNEWUSDT added
    const shrunken = symbolsList(10); // < 50% of 151 -> refused

    let stage = 0;
    const fetchFn: FetchFn = async () => {
      stage++;
      if (stage === 1) return { status: 200, text: async () => instrumentsBody(initial) };
      if (stage <= 3) return { status: 200, text: async () => instrumentsBody(updated) };
      if (stage === 4) return { status: 200, text: async () => instrumentsBody(shrunken) };
      return { status: 200, text: async () => instrumentsBody(updated) };
    };

    const logs: LogEntry[] = [];
    const refreshEveryMs = 30_000;
    const { recorder, sockets } = makeRecorder({ fetchFn, logs, refreshEveryMs });
    await recorder.start();
    const [s0, s1] = sockets.sockets;
    s0.open();
    s1.open();
    ackAllSent(s0);
    ackAllSent(s1);

    const s0CountBefore = s0.sent.length;
    const s1CountBefore = s1.sent.length;
    const sentSince = (sock: typeof s0, count: number) => sock.sentJson().slice(count).filter((m) => m.op !== 'ping');

    // First refresh: the new symbol is subscribed at once, the missing one is only held.
    await vi.advanceTimersByTimeAsync(refreshEveryMs);
    const addTime = Date.now();
    expect(stage).toBe(2);
    expect(sentSince(s0, s0CountBefore)).toEqual([]);
    const added = sentSince(s1, s1CountBefore);
    expect(added).toEqual([
      { op: 'subscribe', req_id: expect.stringMatching(/^s1-\d+$/), args: [`${TOPIC_PREFIX}ZZZNEWUSDT`] },
    ]);
    s1.message({ success: true, ret_msg: '', req_id: added[0].req_id, op: 'subscribe' });
    s0.message('{"ret_msg":"pong"}');

    // Second refresh agrees: now the missing symbol leaves, and the other connection is left alone.
    const s1CountAfterAdd = s1.sent.length;
    await vi.advanceTimersByTimeAsync(refreshEveryMs);
    const removeTime = Date.now();
    expect(stage).toBe(3);
    expect(sentSince(s0, s0CountBefore)).toEqual([
      { op: 'unsubscribe', req_id: expect.stringMatching(/^u0-\d+$/), args: [`${TOPIC_PREFIX}${initial[0]}`] },
    ]);
    expect(sentSince(s1, s1CountAfterAdd)).toEqual([]);
    s0.message('{"ret_msg":"pong"}');
    s1.message('{"ret_msg":"pong"}');

    // Next refresh returns shrunken list -> refused
    await vi.advanceTimersByTimeAsync(refreshEveryMs);
    expect(stage).toBe(4);
    expect(logs.some((l) => l.event === 'universe-rejected')).toBe(true);
    expect(recorder.snapshot().symbols).toEqual([...initial.slice(1), 'ZZZNEWUSDT'].sort());

    // Keep sockets alive with pongs while advancing REFRESH_RETRY_MS (5 min)
    for (let elapsed = 0; elapsed < REFRESH_RETRY_MS; elapsed += 20_000) {
      await vi.advanceTimersByTimeAsync(20_000);
      if (elapsed + 20_000 < REFRESH_RETRY_MS) {
        s0.message('{"ret_msg":"pong"}');
        s1.message('{"ret_msg":"pong"}');
      }
    }
    expect(stage).toBe(5);

    await recorder.stop('SIGTERM');

    const uni = readUniverse();
    expect(uni.find((u) => u.event === 'universe' && u.t === addTime)).toEqual({
      t: addTime,
      event: 'universe',
      symbols: [...initial, 'ZZZNEWUSDT'].sort(),
      added: ['ZZZNEWUSDT'],
      removed: [],
      rejected: [],
    });
    expect(uni.find((u) => u.event === 'universe' && u.t === removeTime)).toEqual({
      t: removeTime,
      event: 'universe',
      symbols: [...initial.slice(1), 'ZZZNEWUSDT'].sort(),
      added: [],
      removed: [initial[0]],
      rejected: [],
    });
  });

  it('14. heartbeat after a minute records frame/liquidation counts and nearest-rank lag percentiles, then resets counters', async () => {
    const syms = symbolsList(2);
    const logs: LogEntry[] = [];
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(syms), logs, rev: 'abc123' });

    await recorder.start();
    const sock = sockets.last();
    sock.open();
    ackAllSent(sock); // 1 frame (ack)

    await vi.advanceTimersByTimeAsync(1_000);
    sock.message('{"ret_msg":"pong"}'); // 2nd frame

    // Send 100 liquidation entries across 2 frames with lags 1..100 ms
    await vi.advanceTimersByTimeAsync(1_000);
    const recv1 = Date.now();
    const batch1 = Array.from({ length: 50 }, (_, i) => ({
      T: recv1 - (i + 1),
      s: syms[0],
      S: 'Sell',
      v: '10',
      p: '1',
    }));
    sock.message({ topic: `${TOPIC_PREFIX}${syms[0]}`, type: 'snapshot', ts: recv1, data: batch1 }); // 3rd frame

    await vi.advanceTimersByTimeAsync(1_000);
    const recv2 = Date.now();
    const batch2 = Array.from({ length: 50 }, (_, i) => ({
      T: recv2 - (i + 51),
      s: syms[1],
      S: 'Buy',
      v: '20',
      p: '2',
    }));
    sock.message({ topic: `${TOPIC_PREFIX}${syms[1]}`, type: 'snapshot', ts: recv2, data: batch2 }); // 4th frame

    // Advance to first minute heartbeat (T0 + 60_000)
    await vi.advanceTimersByTimeAsync(HEARTBEAT_EVERY_MS - 3_000);
    const hbLog1 = logs.filter((l) => l.event === 'heartbeat')[0];
    expect(hbLog1.fields).toMatchObject({
      rev: 'abc123',
      symbolCount: 2,
      framesLastMinute: 4,
      liquidationsLastMinute: 100,
      lagMsP50: 50,
      lagMsP99: 99,
      lagMsMax: 100,
    });
    expect(hbLog1.fields).not.toHaveProperty('symbols');

    await untilFs(() => readHeartbeat()?.t === T0 + HEARTBEAT_EVERY_MS);
    const beat1 = readHeartbeat();
    expect(beat1).toMatchObject({
      t: T0 + HEARTBEAT_EVERY_MS,
      rev: 'abc123',
      symbols: syms,
      framesLastMinute: 4,
      liquidationsLastMinute: 100,
      lagMsP50: 50,
      lagMsP99: 99,
      lagMsMax: 100,
      stopped: false,
    });

    // Advance second minute with no frames -> counters reset
    await vi.advanceTimersByTimeAsync(HEARTBEAT_EVERY_MS);
    await untilFs(() => readHeartbeat()?.t === T0 + 2 * HEARTBEAT_EVERY_MS);
    const beat2 = readHeartbeat();
    expect(beat2).toMatchObject({
      t: T0 + 2 * HEARTBEAT_EVERY_MS,
      framesLastMinute: 0,
      liquidationsLastMinute: 0,
      lagMsP50: null,
      lagMsP99: null,
      lagMsMax: null,
      stopped: false,
    });

    await recorder.stop('SIGTERM');
  });

  it('15. stop writes open gaps and failed symbols as gap rows, marks stopped: true, publishes files, and is idempotent', async () => {
    const syms = symbolsList(151); // 2 shards: shard 0 (150), shard 1 (1)
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(syms) });

    await recorder.start();
    const [s0, s1] = sockets.sockets;
    s0.open();
    s1.open();

    // Shard 0: fail SYM001USDT, ack the rest
    const s0Msgs = s0.sentJson();
    s0.message({ success: false, ret_msg: 'bad batch', req_id: s0Msgs[0].req_id, op: 'subscribe' });
    for (const msg of s0Msgs.slice(1)) {
      s0.message({ success: true, ret_msg: '', req_id: msg.req_id, op: 'subscribe' });
    }
    const singleRetries = s0.sentJson().slice(s0Msgs.length);
    await vi.advanceTimersByTimeAsync(100);
    const failAt = Date.now();
    s0.message({ success: false, ret_msg: 'invalid', req_id: singleRetries[0].req_id, op: 'subscribe' });
    for (const msg of singleRetries.slice(1)) {
      s0.message({ success: true, ret_msg: '', req_id: msg.req_id, op: 'subscribe' });
    }

    // Shard 1: complete, then disconnect
    ackAllSent(s1);
    await vi.advanceTimersByTimeAsync(500);
    const s1Last = Date.now();
    s1.message('{"ret_msg":"pong"}');
    await vi.advanceTimersByTimeAsync(200);
    s0.message('{"ret_msg":"pong"}');
    await vi.advanceTimersByTimeAsync(300);
    s1.serverClose(1006);

    await vi.advanceTimersByTimeAsync(300);
    const stopAt = Date.now();
    await recorder.stop('SIGTERM');
    await recorder.stop('SIGINT');

    const beat = readHeartbeat();
    expect(beat?.stopped).toBe(true);
    expect(beat?.coveredUntil).toBe(s1Last);

    expect(readGaps()).toEqual([
      {
        t: failAt,
        reason: 'subscribe-failed',
        conn: 0,
        symbols: [syms[0]],
        from: failAt,
        to: failAt,
      },
      {
        t: stopAt,
        reason: 'disconnect',
        conn: 1,
        symbols: [syms[150]],
        from: s1Last,
        to: stopAt,
      },
      {
        t: stopAt,
        reason: 'subscribe-failed',
        conn: 0,
        symbols: [syms[0]],
        from: failAt,
        to: stopAt,
      },
    ]);

    const dayFiles = fs.readdirSync(path.join(dir, '2026-11-11')).sort();
    expect(dayFiles).toEqual(['bybit-instruments-12.jsonl.gz', 'bybit-liquidation-12.jsonl.gz']);
    expect(RECORDER_DIR).toBe('bybit-liquidation');
    expect(TICK_MS).toBe(250);
  });

  it('21. a stop while the first list is being fetched keeps the previous list and coverage', async () => {
    const previous = { t: T0 - 10_000, coveredUntil: T0 - 12_000, universeAt: T0 - 60_000, symbols: symbolsList(2) };
    fs.writeFileSync(path.join(dir, 'heartbeat.json'), JSON.stringify(previous));
    let fetching = false;
    const { recorder } = makeRecorder({
      fetchFn: () => {
        fetching = true;
        return new Promise(() => undefined);
      },
    });

    void recorder.start();
    await untilFs(() => fetching);
    await recorder.stop('SIGTERM');

    expect(readHeartbeat()).toMatchObject({
      stopped: true,
      coveredUntil: previous.coveredUntil,
      universeAt: previous.universeAt,
      symbols: previous.symbols,
    });
  });

  it('17. a stop before the previous heartbeat is read leaves that heartbeat untouched', async () => {
    const previous = JSON.stringify({ t: T0 - 10_000, coveredUntil: T0 - 12_000, symbols: symbolsList(2) });
    fs.writeFileSync(path.join(dir, 'heartbeat.json'), previous);
    const { recorder, sockets } = makeRecorder();

    const started = recorder.start();
    await recorder.stop('SIGTERM');
    await started;

    expect(fs.readFileSync(path.join(dir, 'heartbeat.json'), 'utf8')).toBe(previous);
    expect(sockets.sockets).toHaveLength(0);
  });

  it('18. before every connection was ever complete, the heartbeat is no later than an open gap', async () => {
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbolsList(151)) });
    await recorder.start();
    const [s0, s1] = sockets.sockets;
    s0.open();
    s1.open();
    ackAllSent(s0); // connection 0 is complete, connection 1 is never acknowledged

    await vi.advanceTimersByTimeAsync(2_000);
    s0.message('{"ret_msg":"pong"}');
    const lastFrameAt = Date.now();
    s0.serverClose(1006);
    expect(recorder.snapshot().coveredUntil).toBe(lastFrameAt);

    await vi.advanceTimersByTimeAsync(HEARTBEAT_EVERY_MS);
    await untilFs(() => (readHeartbeat()?.t ?? 0) >= T0 + HEARTBEAT_EVERY_MS);
    expect(readHeartbeat()?.coveredUntil).toBe(lastFrameAt);

    await recorder.stop('SIGTERM');
  });

  it('19. a loss after some batches were confirmed opens a gap before the connection was ever complete', async () => {
    const syms = symbolsList(12);
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(syms) });
    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    s1.message({ success: true, ret_msg: '', req_id: s1.sentJson()[0].req_id, op: 'subscribe' });

    await vi.advanceTimersByTimeAsync(1_000);
    s1.message('{"ret_msg":"pong"}');
    const lastFrameAt = Date.now();
    s1.serverClose(1006);

    await vi.advanceTimersByTimeAsync(500);
    const s2 = sockets.last();
    s2.open();
    await vi.advanceTimersByTimeAsync(50);
    const ackTime = Date.now();
    ackAllSent(s2);
    await recorder.stop('SIGTERM');

    expect(readGaps()).toEqual([
      { t: ackTime, reason: 'disconnect', conn: 0, symbols: syms, from: lastFrameAt, to: ackTime },
    ]);
  });

  it('20. a symbol removed while its connection has an open gap gets its own gap row', async () => {
    const initial = symbolsList(3);
    const reduced = initial.slice(0, 2);
    let calls = 0;
    const fetchFn: FetchFn = async () => {
      calls++;
      return { status: 200, text: async () => instrumentsBody(calls === 1 ? initial : reduced) };
    };
    const { recorder, sockets } = makeRecorder({ fetchFn, refreshEveryMs: 30_000 });
    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    ackAllSent(s1);

    await vi.advanceTimersByTimeAsync(1_000);
    s1.message('{"ret_msg":"pong"}');
    const lastFrameAt = Date.now();
    s1.serverClose(1006);

    // No reconnect attempt is opened, so the gap is still open at both refreshes.
    await vi.advanceTimersByTimeAsync(59_000);
    expect(calls).toBe(3);
    const refreshAt = T0 + 60_000;
    const s = sockets.last();
    s.open();
    await vi.advanceTimersByTimeAsync(50);
    const ackTime = Date.now();
    ackAllSent(s);
    await recorder.stop('SIGTERM');

    expect(readGaps()).toEqual([
      { t: refreshAt, reason: 'symbol-removed', conn: 0, symbols: [initial[2]], from: lastFrameAt, to: refreshAt },
      { t: ackTime, reason: 'disconnect', conn: 0, symbols: reduced, from: lastFrameAt, to: ackTime },
    ]);
  });

  it('22. holds coveredUntil while the disk floor is active and records the span', async () => {
    let free = 2_000;
    const sockets = new FakeTapeSockets();
    const recorder = new BybitLiquidationRecorder({
      dir,
      socketFactory: sockets.factory,
      fetchFn: okFetch(symbolsList(2)),
      log: () => undefined,
      now: () => Date.now(),
      random: () => 0,
      minFreeBytes: 1_000,
      sinkConfig: { liveFileWindowMs: 0 },
      canary: false,
      statfs: async () => ({ bavail: free, bsize: 1 }),
    });
    await recorder.start();
    const sock = sockets.last();
    sock.open();
    ackAllSent(sock);

    // A pong every 20 s keeps the connection alive until the next minute disk check.
    const pongFor = async (ms: number) => {
      for (let elapsed = 0; elapsed < ms; elapsed += 20_000) {
        await vi.advanceTimersByTimeAsync(20_000);
        sock.message('{"ret_msg":"pong"}');
      }
    };

    free = 500;
    await pongFor(60_000);
    await untilFs(() => recorder.snapshot().diskFloor);
    const frozen = recorder.snapshot().coveredUntil as number;
    await pongFor(40_000);
    expect(recorder.snapshot().coveredUntil).toBe(frozen);
    expect(frozen).toBeLessThanOrEqual(T0 + 60_000);

    free = 2_000;
    await pongFor(60_000);
    await untilFs(() => !recorder.snapshot().diskFloor);
    await pongFor(20_000);
    expect(recorder.snapshot().coveredUntil).toBe(Date.now());
    await recorder.stop('SIGTERM');

    const floorGaps = readGaps().filter((g) => g.reason === 'disk-floor');
    expect(floorGaps).toHaveLength(1);
    expect(floorGaps[0]).toMatchObject({ conn: null, symbols: null });
    expect(floorGaps[0].from).toBeGreaterThanOrEqual(frozen);
    expect(floorGaps[0].to).toBeGreaterThanOrEqual(floorGaps[0].from + 40_000);
  });

  it('23. after a reconnect, waits for the pending retry of a refused symbol before it is complete', async () => {
    const syms = symbolsList(11);
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(syms) });
    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    const [first, second] = s1.sentJson();
    s1.message({ success: true, ret_msg: '', req_id: first.req_id, op: 'subscribe' });
    s1.message({ success: false, ret_msg: 'invalid', req_id: second.req_id, op: 'subscribe' });
    expect(recorder.snapshot()).toMatchObject({ shardsLive: 1, failed: [syms[10]] });

    s1.serverClose(1006);
    await vi.advanceTimersByTimeAsync(500);
    const s2 = sockets.last();
    s2.open();
    const retried = s2.sentJson();
    s2.message({ success: true, ret_msg: '', req_id: retried[0].req_id, op: 'subscribe' });
    expect(recorder.snapshot().shardsLive).toBe(0);
    s2.message({ success: true, ret_msg: '', req_id: retried[1].req_id, op: 'subscribe' });
    expect(recorder.snapshot()).toMatchObject({ shardsLive: 1, failed: [] });
    await recorder.stop('SIGTERM');
  });

  it('24. asks again for a refused symbol at the next refresh, also when the list is unchanged', async () => {
    const syms = symbolsList(1);
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(syms), refreshEveryMs: 30_000 });
    await recorder.start();
    const sock = sockets.last();
    sock.open();
    sock.message({ success: false, ret_msg: 'invalid', req_id: sock.sentJson()[0].req_id, op: 'subscribe' });

    await vi.advanceTimersByTimeAsync(20_000);
    sock.message('{"ret_msg":"pong"}');
    const before = sock.sentJson().filter((m) => m.op === 'subscribe').length;
    await vi.advanceTimersByTimeAsync(10_000);
    const asks = sock.sentJson().filter((m) => m.op === 'subscribe').slice(before);
    expect(asks.map((m) => m.args)).toEqual([[`${TOPIC_PREFIX}${syms[0]}`]]);

    sock.message({ success: true, ret_msg: '', req_id: asks[0].req_id, op: 'subscribe' });
    expect(recorder.snapshot()).toMatchObject({ subscribed: 1, failed: [] });
    await recorder.stop('SIGTERM');

    const gaps = readGaps();
    expect(gaps[gaps.length - 1]).toMatchObject({ reason: 'subscribe-failed', from: T0, to: T0 + 30_000 });
  });

  it('25. writes a start line and a heartbeat at once, before any acknowledgement', async () => {
    const { recorder } = makeRecorder({ fetchFn: okFetch(symbolsList(2)) });
    await recorder.start();
    await untilFs(() => readHeartbeat() !== null);
    expect(readHeartbeat()).toMatchObject({ t: T0, startedAt: T0, coveredUntil: null, stopped: false });
    expect(readUniverse()[0]).toEqual({ t: T0, event: 'start', carriedFrom: null });
    await recorder.stop('SIGTERM');
  });

  it('26. writes a heartbeat as soon as every connection is first complete', async () => {
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbolsList(2)) });
    await recorder.start();
    const sock = sockets.last();
    sock.open();
    await vi.advanceTimersByTimeAsync(2_000);
    ackAllSent(sock);
    await untilFs(() => readHeartbeat()?.coveredUntil === T0 + 2_000);
    await recorder.stop('SIGTERM');
  });

  it('27. without a coverage time in the previous heartbeat, starts the gap at that run start', async () => {
    fs.writeFileSync(
      path.join(dir, 'heartbeat.json'),
      JSON.stringify({ t: T0 - 1_000, startedAt: T0 - 100_000, coveredUntil: null, symbols: symbolsList(2) })
    );
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbolsList(2)) });
    await recorder.start();
    sockets.last().open();
    ackAllSent(sockets.last());
    await recorder.stop('SIGTERM');
    expect(readGaps()).toMatchObject([{ reason: 'process-start', from: T0 - 100_000, to: T0 }]);
  });

  it.each([
    ['its carried time', T0 - 500_000, T0 - 500_000],
    ['its own time', null, T0 - 300_000],
  ])('28. with an unreadable heartbeat, starts the gap at the previous start line: %s', async (_name, carried, from) => {
    fs.writeFileSync(path.join(dir, 'heartbeat.json'), '');
    fs.writeFileSync(
      path.join(dir, 'universe.jsonl'),
      `${JSON.stringify({ t: T0 - 900_000, event: 'start', carriedFrom: null })}\n` +
        `${JSON.stringify({ t: T0 - 300_000, event: 'start', carriedFrom: carried })}\n{"t":`
    );
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbolsList(2)) });
    await recorder.start();
    sockets.last().open();
    ackAllSent(sockets.last());
    await recorder.stop('SIGTERM');
    expect(readGaps()).toMatchObject([{ reason: 'process-start', from, to: T0 }]);
  });

  it('29. a stop during the recovery of a crashed file still writes its gap line', async () => {
    fs.mkdirSync(path.join(dir, '2026-11-11'));
    fs.writeFileSync(path.join(dir, '2026-11-11', `${DATA_STREAM}-11.jsonl.gz.1.1.tmp`), 'cut off');
    const { recorder } = makeRecorder();

    const started = recorder.start();
    // The process exits as soon as stop resolves, so both must already be done at that point.
    await recorder.stop('SIGTERM');
    const gaps = readGaps();
    const files = fs.readdirSync(path.join(dir, '2026-11-11'));
    await started;

    expect(gaps).toMatchObject([{ reason: 'crashed-file', stream: DATA_STREAM }]);
    expect(files).toEqual([expect.stringContaining('.crashed-')]);
  });

  it('30. never vouches past a gap line that could not be written', async () => {
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbolsList(2)) });
    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    ackAllSent(s1);
    fs.mkdirSync(path.join(dir, 'gaps.jsonl'));

    await vi.advanceTimersByTimeAsync(1_000);
    s1.message('{"ret_msg":"pong"}');
    const lastFrameAt = Date.now();
    s1.serverClose(1006);
    await vi.advanceTimersByTimeAsync(500);
    const s2 = sockets.last();
    s2.open();
    ackAllSent(s2);
    await untilFs(() => recorder.snapshot().coveredUntil === lastFrameAt);

    await vi.advanceTimersByTimeAsync(20_000);
    s2.message('{"ret_msg":"pong"}');
    expect(recorder.snapshot().coveredUntil).toBe(lastFrameAt);
    await recorder.stop('SIGTERM');
    expect(readHeartbeat()?.coveredUntil).toBe(lastFrameAt);
  });

  it('33. a heartbeat queued behind a line that fails does not vouch past it', async () => {
    fs.writeFileSync(
      path.join(dir, 'heartbeat.json'),
      JSON.stringify({ t: T0 - 1_000, startedAt: T0 - 60_000, coveredUntil: T0 - 2_000, symbols: symbolsList(2) })
    );
    fs.mkdirSync(path.join(dir, 'gaps.jsonl'));
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbolsList(2)) });
    await recorder.start();
    sockets.last().open();
    await vi.advanceTimersByTimeAsync(3_000);
    // The process-start gap and the completion heartbeat are queued together.
    ackAllSent(sockets.last());
    await untilFs(() => readHeartbeat()?.t === T0 + 3_000);
    expect(readHeartbeat()?.coveredUntil).toBe(T0 - 2_000);
    await recorder.stop('SIGTERM');
  });

  it('34. the last heartbeat accounts for a publish that failed while stopping', async () => {
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbolsList(2)) });
    await recorder.start();
    sockets.last().open();
    ackAllSent(sockets.last());
    await vi.advanceTimersByTimeAsync(5_000);
    sockets.last().message('{"ret_msg":"pong"}');
    await untilFs(() => fs.readdirSync(path.join(dir, '2026-11-11')).some((n) => n.startsWith(`${DATA_STREAM}-`)));
    fs.mkdirSync(path.join(dir, 'gaps.jsonl'));
    fs.chmodSync(path.join(dir, '2026-11-11'), 0o500);
    try {
      await recorder.stop('SIGTERM');
    } finally {
      fs.chmodSync(path.join(dir, '2026-11-11'), 0o700);
    }
    // The first frame, at T0, is in the file that could not be published.
    expect(readHeartbeat()).toMatchObject({ stopped: true, coveredUntil: T0 });
  });

  it('35. a symbol removed from a live connection is uncovered from that connection last frame', async () => {
    const initial = symbolsList(3);
    let calls = 0;
    const fetchFn: FetchFn = async () => {
      calls++;
      return { status: 200, text: async () => instrumentsBody(calls === 1 ? initial : initial.slice(0, 2)) };
    };
    const { recorder, sockets } = makeRecorder({ fetchFn, refreshEveryMs: 30_000 });
    await recorder.start();
    sockets.last().open();
    ackAllSent(sockets.last());
    for (let i = 0; i < 2; i++) {
      await vi.advanceTimersByTimeAsync(20_000);
      sockets.last().message('{"ret_msg":"pong"}');
    }
    await vi.advanceTimersByTimeAsync(20_000);
    await recorder.stop('SIGTERM');
    expect(readGaps()).toEqual([
      { t: T0 + 60_000, reason: 'symbol-removed', conn: 0, symbols: [initial[2]], from: T0 + 40_000, to: T0 + 60_000 },
    ]);
  });

  it('36. a gap written after the clock stepped back still has from before to', async () => {
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbolsList(1)) });
    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    ackAllSent(s1);
    await vi.advanceTimersByTimeAsync(10_000);
    s1.message('{"ret_msg":"pong"}');
    s1.serverClose(1006);
    await vi.advanceTimersByTimeAsync(500);
    vi.setSystemTime(T0 + 4_000);
    sockets.last().open();
    ackAllSent(sockets.last());
    await recorder.stop('SIGTERM');
    expect(readGaps()).toMatchObject([{ reason: 'disconnect', from: T0 + 4_000, to: T0 + 10_000 }]);
  });

  it('37. a connection emptied while it is down writes the loss under its own reason', async () => {
    const initial = symbolsList(151);
    let calls = 0;
    const fetchFn: FetchFn = async () => {
      calls++;
      return { status: 200, text: async () => instrumentsBody(calls === 1 ? initial : initial.slice(0, 150)) };
    };
    const { recorder, sockets } = makeRecorder({ fetchFn, refreshEveryMs: 30_000 });
    await recorder.start();
    const [s0, s1] = sockets.sockets;
    s0.open();
    s1.open();
    ackAllSent(s0);
    ackAllSent(s1);
    s1.serverClose(1006);
    for (let i = 0; i < 6; i++) {
      await vi.advanceTimersByTimeAsync(10_000);
      s0.message('{"ret_msg":"pong"}');
    }
    await recorder.stop('SIGTERM');
    expect(readGaps().filter((g) => g.conn === 1)).toEqual([
      { t: T0 + 60_000, reason: 'disconnect', conn: 1, symbols: [initial[150]], from: T0, to: T0 + 60_000 },
    ]);
  });

  it('31. "already subscribed" for several symbols is asked again one by one', async () => {
    const syms = symbolsList(2);
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(syms) });
    await recorder.start();
    const sock = sockets.last();
    sock.open();
    sock.message({ success: false, ret_msg: 'error:already subscribed', req_id: sock.sentJson()[0].req_id, op: 'subscribe' });
    expect(recorder.snapshot()).toMatchObject({ subscribed: 0, shardsLive: 0 });
    expect(sock.sentJson().slice(1).map((m) => m.args)).toEqual(syms.map((sym) => [`${TOPIC_PREFIX}${sym}`]));
    await recorder.stop('SIGTERM');
  });

  it('32. asks again for a refused symbol after five minutes', async () => {
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbolsList(1)) });
    await recorder.start();
    const sock = sockets.last();
    sock.open();
    sock.message({ success: false, ret_msg: 'invalid', req_id: sock.sentJson()[0].req_id, op: 'subscribe' });
    const asks = () => sock.sentJson().filter((m) => m.op === 'subscribe').length;

    for (let elapsed = 20_000; elapsed < FAILED_RETRY_MS; elapsed += 20_000) {
      await vi.advanceTimersByTimeAsync(20_000);
      sock.message('{"ret_msg":"pong"}');
    }
    expect(asks()).toBe(1);
    await vi.advanceTimersByTimeAsync(20_000);
    expect(asks()).toBe(2);
    await recorder.stop('SIGTERM');
  });

  it('38. writes a lost gap line again, so coverage moves on once the file takes it', async () => {
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbolsList(2)) });
    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    ackAllSent(s1);
    fs.mkdirSync(path.join(dir, 'gaps.jsonl'));
    await vi.advanceTimersByTimeAsync(1_000);
    s1.message('{"ret_msg":"pong"}');
    const lastFrameAt = Date.now();
    s1.serverClose(1006);
    await vi.advanceTimersByTimeAsync(500);
    const s2 = sockets.last();
    s2.open();
    ackAllSent(s2);
    await untilFs(() => recorder.snapshot().coveredUntil === lastFrameAt);

    fs.rmdirSync(path.join(dir, 'gaps.jsonl'));
    for (let i = 0; i < 3; i++) {
      await vi.advanceTimersByTimeAsync(20_000);
      s2.message('{"ret_msg":"pong"}');
    }
    // The line counts as written only when its sync is over, which can be after it is readable.
    await untilFs(() => readGaps().length === 1 && recorder.snapshot().coveredUntil === Date.now());
    expect(readGaps()[0]).toMatchObject({ reason: 'disconnect', from: lastFrameAt });
    await recorder.stop('SIGTERM');
    expect(readGaps()).toHaveLength(1);
    expect(readHeartbeat()?.coveredUntil).toBeGreaterThan(lastFrameAt);
  });

  it('38b. writes a gap line lost within the last minute again while stopping', async () => {
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbolsList(2)) });
    await recorder.start();
    sockets.last().open();
    ackAllSent(sockets.last());
    fs.mkdirSync(path.join(dir, 'gaps.jsonl'));
    await vi.advanceTimersByTimeAsync(1_000);
    sockets.last().message('{"ret_msg":"pong"}');
    const lastFrameAt = Date.now();
    sockets.last().serverClose(1006);
    await vi.advanceTimersByTimeAsync(500);
    sockets.last().open();
    ackAllSent(sockets.last());
    await untilFs(() => recorder.snapshot().coveredUntil === lastFrameAt);

    fs.rmdirSync(path.join(dir, 'gaps.jsonl'));
    await recorder.stop('SIGTERM');
    expect(readGaps()).toMatchObject([{ reason: 'disconnect', from: lastFrameAt }]);
  });

  it('39. after an unanswered batch asks one by one, and gives up one symbol without dropping the connection', async () => {
    const syms = symbolsList(12);
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(syms) });
    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    // Bybit answers the second batch only: the first holds a symbol it never acknowledges.
    s1.message({ success: true, ret_msg: '', req_id: s1.sentJson()[1].req_id, op: 'subscribe' });
    await vi.advanceTimersByTimeAsync(ACK_TIMEOUT_MS);
    expect(s1.closed).toBe(true);
    await vi.advanceTimersByTimeAsync(500);
    const s2 = sockets.last();
    s2.open();
    const sent = s2.sentJson();
    expect(sent.map((m) => (m.args as string[]).length)).toEqual([2, ...Array<number>(10).fill(1)]);
    const bad = `${TOPIC_PREFIX}${syms[0]}`;
    for (const msg of sent) {
      if ((msg.args as string[])[0] !== bad) s2.message({ success: true, ret_msg: '', req_id: msg.req_id, op: 'subscribe' });
    }
    await vi.advanceTimersByTimeAsync(ACK_TIMEOUT_MS);
    const gaveUpAt = Date.now();
    expect(s2.closed).toBe(false);
    expect(recorder.snapshot()).toMatchObject({ failed: [syms[0]], subscribed: 11, shardsLive: 1 });

    // Five minutes later it is asked again, stays unanswered, and the connection is still kept.
    for (let elapsed = 0; elapsed < FAILED_RETRY_MS + 2 * ACK_TIMEOUT_MS; elapsed += 5_000) {
      await vi.advanceTimersByTimeAsync(5_000);
      s2.message('{"ret_msg":"pong"}');
    }
    expect(s2.sentJson().filter((m) => m.op === 'subscribe')).toHaveLength(sent.length + 1);
    expect(sockets.sockets).toHaveLength(2);
    expect(recorder.snapshot()).toMatchObject({ failed: [syms[0]], coveredUntil: Date.now() });
    await recorder.stop('SIGTERM');

    const refused = readGaps().filter((g) => g.reason === 'subscribe-failed');
    expect(refused.length).toBeGreaterThanOrEqual(3);
    expect(refused.every((g) => g.symbols?.join() === syms[0])).toBe(true);
    // The rows join up: from the loss that began on the first connection to the stop.
    expect(refused[0].to).toBe(gaveUpAt);
    for (let i = 1; i < refused.length; i++) expect(refused[i].from).toBe(refused[i - 1].to);
  });

  it('40. records a stepped wall clock as a gap over everything it may have hidden', async () => {
    let skew = 0;
    const { recorder, sockets, logs } = makeRecorder({ fetchFn: okFetch(symbolsList(2)), monotonic: () => Date.now() - skew });
    await recorder.start();
    sockets.last().open();
    ackAllSent(sockets.last());
    await vi.advanceTimersByTimeAsync(10_000);
    sockets.last().message('{"ret_msg":"pong"}');
    expect(logs.some((l) => l.event === 'clock-step')).toBe(false);

    const before = Date.now();
    vi.setSystemTime(before - 300_000);
    skew -= 300_000;
    await vi.advanceTimersByTimeAsync(TICK_MS);
    const after = Date.now();
    await vi.advanceTimersByTimeAsync(TICK_MS);
    await recorder.stop('SIGTERM');

    expect(readGaps().filter((g) => g.reason === 'clock-step')).toEqual([
      { t: after, reason: 'clock-step', conn: null, symbols: null, from: after - STALE_AFTER_MS, to: before },
    ]);
  });

  it('41. keeps a symbol that one refresh drops and the next returns, and starts early when the list shrank', async () => {
    const initial = symbolsList(3);
    let calls = 0;
    const fetchFn: FetchFn = async () => {
      calls++;
      return { status: 200, text: async () => instrumentsBody(calls === 2 ? initial.slice(0, 2) : initial) };
    };
    const { recorder, sockets } = makeRecorder({ fetchFn, refreshEveryMs: 30_000 });
    await recorder.start();
    sockets.last().open();
    ackAllSent(sockets.last());
    for (let i = 0; i < 4; i++) {
      await vi.advanceTimersByTimeAsync(20_000);
      sockets.last().message('{"ret_msg":"pong"}');
    }
    expect(calls).toBe(3);
    await recorder.stop('SIGTERM');
    expect(sockets.last().sentJson().filter((m) => m.op === 'unsubscribe')).toEqual([]);
    expect(readGaps()).toEqual([]);
    expect(readUniverse().filter((u) => u.event === 'universe')).toHaveLength(1);

    // A start whose first list lacks a symbol of the previous run asks again after five minutes, not an hour.
    let startCalls = 0;
    const second = makeRecorder({
      fetchFn: async () => {
        startCalls++;
        return { status: 200, text: async () => instrumentsBody(initial.slice(0, 2)) };
      },
    });
    await second.recorder.start();
    second.sockets.last().open();
    ackAllSent(second.sockets.last());
    for (let elapsed = 0; elapsed < REFRESH_RETRY_MS; elapsed += 20_000) {
      await vi.advanceTimersByTimeAsync(20_000);
      second.sockets.last().message('{"ret_msg":"pong"}');
    }
    expect(startCalls).toBe(2);
    await second.recorder.stop('SIGTERM');
  });

  it('16. parseArgs parses valid flags and throws on every invalid case', () => {
    expect(parseArgs(['--out', '/tmp/data'])).toEqual({
      out: '/tmp/data',
      refreshHours: DEFAULT_REFRESH_HOURS,
      minFreeGb: DEFAULT_MIN_FREE_GB,
    });
    expect(parseArgs(['--out', '/tmp/data', '--refresh-hours', '1', '--min-free-gb', '0'])).toEqual({
      out: '/tmp/data',
      refreshHours: 1,
      minFreeGb: 0,
    });
    expect(parseArgs(['--out', '/tmp/data', '--refresh-hours', '24', '--min-free-gb', '1000'])).toEqual({
      out: '/tmp/data',
      refreshHours: 24,
      minFreeGb: 1000,
    });

    const invalidCases: string[][] = [
      [],
      ['--refresh-hours', '12'],
      ['--out', '/tmp/data', '--unknown', '1'],
      ['--out'],
      ['--out', ''],
      ['--out', '--refresh-hours', '12'],
      ['--out', '/tmp/data', '--refresh-hours'],
      ['--out', '/tmp/data', '--min-free-gb'],
      ['--out', '/tmp/data', '--refresh-hours', '1.5'],
      ['--out', '/tmp/data', '--refresh-hours', '-1'],
      ['--out', '/tmp/data', '--refresh-hours', 'abc'],
      ['--out', '/tmp/data', '--refresh-hours', '0'],
      ['--out', '/tmp/data', '--refresh-hours', '25'],
      ['--out', '/tmp/data', '--min-free-gb', '1.5'],
      ['--out', '/tmp/data', '--min-free-gb', '-1'],
      ['--out', '/tmp/data', '--min-free-gb', '1001'],
      ['out', '/tmp/data'],
      ['-o', '/tmp/data'],
      ['--out', '/tmp/data', 'extra'],
    ];

    for (const argv of invalidCases) {
      expect(() => parseArgs(argv), `expected throw for ${JSON.stringify(argv)}`).toThrow();
    }
  });
});

describe('BybitLiquidationRecorder one writer per folder', { timeout: 30_000 }, () => {
  it('M1. a second recorder on a folder with a live recorder is refused before it touches any file', async () => {
    const first = makeRecorder({ fetchFn: okFetch(symbolsList(2)), identity: { host: 'container-a', pid: 7 } });
    await first.recorder.start();
    const sock = first.sockets.last();
    sock.open();
    ackAllSent(sock);
    sock.message('{"ret_msg":"pong"}');
    await untilFs(() => readHeartbeat()?.subscribed === 2 && fs.existsSync(path.join(dir, '2026-11-11')));
    await untilFs(() => fs.readdirSync(path.join(dir, '2026-11-11')).some((n) => n.startsWith(`${DATA_STREAM}-12`) && n.endsWith('.tmp')));
    const before = fs.readdirSync(path.join(dir, '2026-11-11')).sort();
    const universeBefore = fs.readFileSync(path.join(dir, 'universe.jsonl'), 'utf8');
    const beatBefore = fs.readFileSync(path.join(dir, 'heartbeat.json'), 'utf8');

    const second = makeRecorder({ fetchFn: okFetch(symbolsList(2)), identity: { host: 'container-b', pid: 9 } });
    await expect(second.recorder.start()).rejects.toThrow('another recorder (container-a, pid 7) is writing');
    // What the CLI does with a failed start.
    await second.recorder.stop('start-error');
    expect(second.sockets.sockets).toHaveLength(0);

    expect(fs.readdirSync(path.join(dir, '2026-11-11')).sort()).toEqual(before);
    expect(fs.readFileSync(path.join(dir, 'universe.jsonl'), 'utf8')).toBe(universeBefore);
    expect(fs.readFileSync(path.join(dir, 'heartbeat.json'), 'utf8')).toBe(beatBefore);
    expect(readGaps()).toEqual([]);

    await first.recorder.stop('SIGTERM');
    expect(readGaps()).toEqual([]);
    expect(readPublishedRows<{ raw: string }>(DATA_STREAM).some((r) => r.raw.includes('pong'))).toBe(true);
    expect(fs.readdirSync(path.join(dir, '2026-11-11')).some((n) => n.includes('crashed'))).toBe(false);
  });
});

describe('BybitLiquidationRecorder unwritable gap file', { timeout: 30_000 }, () => {
  it('m6. a very long backlog of gap lines that cannot be written does not crash the coverage calculation', async () => {
    const { recorder } = makeRecorder({ fetchFn: okFetch(symbolsList(2)) });
    await recorder.start();
    const internals = recorder as unknown as { lostGaps: object[]; retryingGaps: object[] };
    // More than a spread into Math.min can take (about 125 000 arguments on Node 24).
    internals.lostGaps = Array.from({ length: 300_000 }, (_, i) => ({ from: T0 + 10_000 - (i % 5_000) }));
    internals.retryingGaps = Array.from({ length: 300_000 }, (_, i) => ({ from: T0 + 20_000 + i }));
    let beat: BybitHeartbeat | undefined;
    expect(() => {
      beat = recorder.snapshot();
    }).not.toThrow();
    expect(beat?.coveredUntil).toBeLessThanOrEqual(T0 + 10_000 - 4_999);
    internals.lostGaps = [];
    internals.retryingGaps = [];
    await recorder.stop('SIGTERM');
  });
});

describe('BybitLiquidationRecorder a recorder that can write nothing', { timeout: 30_000 }, () => {
  it('m7. asks to be stopped after ten failed heartbeats in a row, once, and a good heartbeat starts the count again', async () => {
    const fatal: string[] = [];
    const logs: LogEntry[] = [];
    // A folder in the place of heartbeat.json makes every heartbeat write fail.
    fs.mkdirSync(path.join(dir, 'heartbeat.json'), { recursive: true });
    const { recorder } = makeRecorder({ fetchFn: okFetch(symbolsList(2)), logs, onFatal: (r) => fatal.push(r) });
    const failures = () => logs.filter((l) => l.event === 'heartbeat-write-error').length;
    await recorder.start();
    await untilFs(() => failures() >= 1);
    for (let i = 0; i < 8; i++) {
      await vi.advanceTimersByTimeAsync(HEARTBEAT_EVERY_MS);
      await untilFs(() => failures() >= i + 2);
    }
    expect(failures()).toBe(9);
    expect(fatal).toEqual([]);

    // One good write in between: the count starts again.
    fs.rmSync(path.join(dir, 'heartbeat.json'), { recursive: true });
    await vi.advanceTimersByTimeAsync(HEARTBEAT_EVERY_MS);
    await untilFs(() => readHeartbeat() !== null);
    expect(fatal).toEqual([]);
    fs.rmSync(path.join(dir, 'heartbeat.json'));
    fs.mkdirSync(path.join(dir, 'heartbeat.json'));
    for (let k = 1; k <= 10; k++) {
      await vi.advanceTimersByTimeAsync(HEARTBEAT_EVERY_MS);
      await untilFs(() => failures() >= 9 + k);
      // Written once the failure is counted, so look only before the tenth.
      if (k < 10) expect(fatal).toEqual([]);
    }
    await untilFs(() => fatal.length > 0);
    expect(fatal).toEqual(['heartbeat-stuck']);
    expect(logs.filter((l) => l.event === 'heartbeat-stuck')).toHaveLength(1);
    await recorder.stop('heartbeat-stuck');
  });
});

describe('BybitLiquidationRecorder lists at start', { timeout: 30_000 }, () => {
  const priorRun = (symbols: string[]) =>
    fs.writeFileSync(
      path.join(dir, 'heartbeat.json'),
      JSON.stringify({ t: T0 - 60_000, startedAt: T0 - 3_600_000, coveredUntil: T0 - 60_000, universeAt: T0 - 60_000, symbols })
    );

  it('m2. one short first list after a restart subscribes the missing symbol anyway, and drops it only when the confirming list lacks it too', async () => {
    const full = symbolsList(4);
    priorRun(full);
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(full.slice(0, 3)) });
    await recorder.start();
    const sock = sockets.last();
    sock.open();
    const asked = sock.sentJson().filter((m) => m.op === 'subscribe').flatMap((m) => m.args as string[]);
    expect(asked).toEqual(full.map((s) => `${TOPIC_PREFIX}${s}`));
    await untilFs(() => readUniverse().some((u) => u.event === 'universe'));
    expect(readUniverse().find((u) => u.event === 'universe')).toMatchObject({ symbols: full, removed: [] });
    ackAllSent(sock);

    // The confirming list, five minutes later, lacks it again: now it leaves.
    for (let elapsed = 0; elapsed < REFRESH_RETRY_MS; elapsed += 20_000) {
      await vi.advanceTimersByTimeAsync(20_000);
      sock.message('{"ret_msg":"pong"}');
    }
    await untilFs(() => sock.sentJson().some((m) => m.op === 'unsubscribe'));
    expect(sock.sentJson().filter((m) => m.op === 'unsubscribe').flatMap((m) => m.args as string[])).toEqual([
      `${TOPIC_PREFIX}${full[3]}`,
    ]);
    await recorder.stop('SIGTERM');
    const lines = readUniverse().filter((u) => u.event === 'universe');
    expect(lines).toHaveLength(2);
    expect(lines[1]).toMatchObject({ symbols: full.slice(0, 3), removed: [full[3]] });
  });

  it('m2. a first list that lacks a symbol and a confirming list that has it again unsubscribes nothing', async () => {
    const full = symbolsList(4);
    priorRun(full);
    let calls = 0;
    const fetchFn: FetchFn = async () => {
      calls++;
      return { status: 200, text: async () => instrumentsBody(calls === 1 ? full.slice(0, 3) : full) };
    };
    const { recorder, sockets } = makeRecorder({ fetchFn });
    await recorder.start();
    const sock = sockets.last();
    sock.open();
    ackAllSent(sock);
    for (let elapsed = 0; elapsed < REFRESH_RETRY_MS + 20_000; elapsed += 20_000) {
      await vi.advanceTimersByTimeAsync(20_000);
      sock.message('{"ret_msg":"pong"}');
    }
    expect(calls).toBeGreaterThanOrEqual(2);
    await recorder.stop('SIGTERM');
    expect(sock.sentJson().filter((m) => m.op === 'unsubscribe')).toEqual([]);
    expect(readGaps().filter((g) => g.reason === 'symbol-removed')).toEqual([]);
  });
});

describe('BybitLiquidationRecorder late answers and new shards', { timeout: 30_000 }, () => {
  /** The flow of test 39 up to the moment the recorder gave up on one symbol. */
  async function giveUpOnFirstSymbol() {
    const syms = symbolsList(12);
    const made = makeRecorder({ fetchFn: okFetch(syms) });
    await made.recorder.start();
    const s1 = made.sockets.last();
    s1.open();
    s1.message({ success: true, ret_msg: '', req_id: s1.sentJson()[1].req_id, op: 'subscribe' });
    await vi.advanceTimersByTimeAsync(ACK_TIMEOUT_MS);
    await vi.advanceTimersByTimeAsync(500);
    const s2 = made.sockets.last();
    s2.open();
    const sent = s2.sentJson();
    const bad = `${TOPIC_PREFIX}${syms[0]}`;
    for (const msg of sent) {
      if ((msg.args as string[])[0] !== bad) s2.message({ success: true, ret_msg: '', req_id: msg.req_id, op: 'subscribe' });
    }
    await vi.advanceTimersByTimeAsync(ACK_TIMEOUT_MS);
    const badReq = sent.find((m) => (m.args as string[])[0] === bad)?.req_id as string;
    return { ...made, syms, s2, badReq };
  }

  it('m3. a late acknowledgement of a symbol given up on is taken: it is subscribed from then on and its failed span ends', async () => {
    const { recorder, syms, s2, badReq } = await giveUpOnFirstSymbol();
    expect(recorder.snapshot()).toMatchObject({ failed: [syms[0]], subscribed: 11 });

    await vi.advanceTimersByTimeAsync(3_000);
    const lateAt = Date.now();
    s2.message({ success: true, ret_msg: '', req_id: badReq, op: 'subscribe' });
    expect(recorder.snapshot()).toMatchObject({ failed: [], subscribed: 12 });

    await vi.advanceTimersByTimeAsync(FAILED_RETRY_MS);
    s2.message('{"ret_msg":"pong"}');
    await recorder.stop('SIGTERM');
    const lines = readUniverse().filter((u) => u.event === 'subscribed');
    expect(lines[lines.length - 1]).toEqual({ t: lateAt, event: 'subscribed', conn: 0, symbols: [syms[0]] });
    const failed = readGaps().filter((g) => g.reason === 'subscribe-failed');
    expect(failed.length).toBeGreaterThan(0);
    expect(Math.max(...failed.map((g) => g.to))).toBe(lateAt);
    // No new request: it is no longer a failed symbol.
    expect(s2.sentJson().filter((m) => m.op === 'subscribe' && (m.args as string[]).includes(`${TOPIC_PREFIX}${syms[0]}`))).toHaveLength(1);
  });

  it('m3. a failed acknowledgement of a symbol given up on changes nothing', async () => {
    const { recorder, syms, s2, badReq } = await giveUpOnFirstSymbol();
    s2.message({ success: false, ret_msg: 'handler not found', req_id: badReq, op: 'subscribe' });
    expect(recorder.snapshot()).toMatchObject({ failed: [syms[0]], subscribed: 11 });
    await recorder.stop('SIGTERM');
  });

  it('m4. a new shard that never completes does not hold back the coverage of the shards that do', async () => {
    const small = symbolsList(150);
    const grown = symbolsList(151);
    let calls = 0;
    const fetchFn: FetchFn = async () => {
      calls++;
      return { status: 200, text: async () => instrumentsBody(calls === 1 ? small : grown) };
    };
    const { recorder, sockets } = makeRecorder({ fetchFn, refreshEveryMs: 60_000 });
    await recorder.start();
    const s0 = sockets.last();
    s0.open();
    ackAllSent(s0);
    expect(recorder.snapshot().shardsLive).toBe(1);

    // The list grows past 150: a second socket opens and never answers.
    for (let elapsed = 0; elapsed < 60_000; elapsed += 20_000) {
      await vi.advanceTimersByTimeAsync(20_000);
      s0.message('{"ret_msg":"pong"}');
    }
    expect(sockets.sockets.length).toBeGreaterThanOrEqual(2);
    const s1 = sockets.sockets[1];
    expect(recorder.snapshot().shards).toBe(2);

    for (let i = 0; i < 6; i++) {
      await vi.advanceTimersByTimeAsync(5_000);
      s0.message('{"topic":"allLiquidation.SYM001USDT","data":[]}');
    }
    // Never opened, never answered: no symbol of it is covered, yet the first shard's frames count.
    expect(s1.sent).toEqual([]);
    expect(recorder.snapshot().coveredUntil).toBe(Date.now());
    await recorder.stop('SIGTERM');
  });
});

describe('BybitLiquidationRecorder canary', { timeout: 30_000 }, () => {
  type Sock = ReturnType<FakeTapeSockets['last']>;
  const canaryFrame = (sock: Sock) =>
    sock.message({ topic: CANARY_TOPIC, type: 'snapshot', ts: Date.now(), data: [{ start: Date.now(), close: '1' }] });
  const canaryReq = (sock: Sock) =>
    sock.sentJson().find((m) => m.op === 'subscribe' && (m.args as string[]).includes(CANARY_TOPIC));
  const PONG = '{"success":true,"ret_msg":"pong","conn_id":"c1","op":"ping"}';

  async function liveShard(symbolCount = 2) {
    const made = makeRecorder({ fetchFn: okFetch(symbolsList(symbolCount)), canary: true });
    await made.recorder.start();
    const sock = made.sockets.last();
    sock.open();
    ackAllSent(sock);
    return { ...made, sock };
  }

  it('subscribes one canary topic on every shard, after the symbol batches, with its own request id', async () => {
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbolsList(151)), canary: true });
    await recorder.start();
    const [s0, s1] = sockets.sockets;
    s0.open();
    s1.open();
    for (const sock of [s0, s1]) {
      const sent = sock.sentJson();
      const last = sent[sent.length - 1];
      expect(last.args).toEqual([CANARY_TOPIC]);
      expect(String(last.req_id)).toMatch(/^k\d-\d+$/);
      expect(sent.filter((m) => (m.args as string[]).includes(CANARY_TOPIC))).toHaveLength(1);
    }
    expect(s0.sentJson().filter((m) => String(m.req_id).startsWith('s0-'))).toHaveLength(15);
    ackAllSent(s0);
    ackAllSent(s1);
    expect(recorder.snapshot()).toMatchObject({ shards: 2, shardsLive: 2, canaryShards: 2 });
    await recorder.stop('SIGTERM');
  });

  it('stores canary frames in their own stream, not among the liquidations, and follows them for coverage', async () => {
    const { recorder, sock } = await liveShard();
    await vi.advanceTimersByTimeAsync(1_000);
    const canaryAt = Date.now();
    canaryFrame(sock);
    await vi.advanceTimersByTimeAsync(5_000);
    sock.message(PONG);
    // The pong is newer than the canary frame, and coverage still stops at the canary frame.
    expect(recorder.snapshot()).toMatchObject({ coveredUntil: canaryAt, canaryShards: 1 });
    await recorder.stop('SIGTERM');

    expect(readPublishedRows<{ t: number; conn: number }>(CANARY_STREAM)).toEqual([{ t: canaryAt, conn: 0 }]);
    const dataRaws = readPublishedRows<{ raw: string }>(DATA_STREAM).map((r) => r.raw);
    expect(dataRaws.some((raw) => raw.includes(CANARY_TOPIC) && raw.includes('snapshot'))).toBe(false);
    expect(dataRaws).toContain(PONG);
  });

  it('pongs alone do not advance coverage, and past the bound the connection is dropped and the span recorded from the last canary frame', async () => {
    const symbols = symbolsList(2);
    const { recorder, sockets, sock } = await liveShard();
    await vi.advanceTimersByTimeAsync(2_000);
    const lastCanary = Date.now();
    canaryFrame(sock);

    let elapsed = 0;
    while (elapsed < CANARY_STALE_AFTER_MS - 5_000) {
      await vi.advanceTimersByTimeAsync(5_000);
      elapsed += 5_000;
      if (elapsed % 20_000 === 0) sock.message(PONG);
      expect(recorder.snapshot().coveredUntil).toBe(lastCanary);
    }
    expect(sock.closed).toBe(false);

    // Past the bound (the next tick after 60 s without a canary frame).
    await vi.advanceTimersByTimeAsync(5_000 + 1_000);
    sock.message(PONG);
    expect(sock.closed).toBe(true);
    expect(recorder.snapshot().coveredUntil).toBe(lastCanary);

    await vi.advanceTimersByTimeAsync(500);
    const s2 = sockets.last();
    expect(s2).not.toBe(sock);
    s2.open();
    // The canary is asked again on the new connection.
    expect(canaryReq(s2)?.req_id).not.toBe(canaryReq(sock)?.req_id);
    await vi.advanceTimersByTimeAsync(50);
    const ackedAt = Date.now();
    ackAllSent(s2);
    await recorder.stop('SIGTERM');

    expect(readGaps()).toEqual([{ t: ackedAt, reason: 'stale', conn: 0, symbols, from: lastCanary, to: ackedAt }]);
  });

  it('a loss while only pongs arrived starts the gap at the last canary frame, not at the last pong', async () => {
    const symbols = symbolsList(2);
    const { recorder, sockets, sock } = await liveShard();
    await vi.advanceTimersByTimeAsync(2_000);
    const lastCanary = Date.now();
    canaryFrame(sock);
    await vi.advanceTimersByTimeAsync(20_000);
    sock.message(PONG);
    await vi.advanceTimersByTimeAsync(1_000);
    sock.serverClose(1006);
    await vi.advanceTimersByTimeAsync(500);
    const s2 = sockets.last();
    s2.open();
    await vi.advanceTimersByTimeAsync(50);
    const ackedAt = Date.now();
    ackAllSent(s2);
    await recorder.stop('SIGTERM');
    expect(readGaps()).toEqual([{ t: ackedAt, reason: 'disconnect', conn: 0, symbols, from: lastCanary, to: ackedAt }]);
  });

  it('a canary frame of a connection that was not acknowledged yet is stored as a frame, not trusted', async () => {
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbolsList(2)), canary: true });
    await recorder.start();
    const sock = sockets.last();
    sock.open();
    canaryFrame(sock);
    expect(recorder.snapshot().canaryShards).toBe(0);
    await recorder.stop('SIGTERM');
    expect(readPublishedRows(CANARY_STREAM)).toEqual([]);
    expect(readPublishedRows<{ raw: string }>(DATA_STREAM)).toHaveLength(1);
  });

  it('a canary that Bybit refuses is logged and asked again later, and pongs alone never move coverage meanwhile', async () => {
    const logs: LogEntry[] = [];
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbolsList(2)), canary: true, logs });
    await recorder.start();
    const sock = sockets.last();
    sock.open();
    const first = canaryReq(sock);
    sock.message({ success: false, ret_msg: 'handler not found', req_id: first?.req_id, op: 'subscribe' });
    for (const msg of sock.sentJson()) {
      if (msg.req_id !== first?.req_id) sock.message({ success: true, ret_msg: '', req_id: msg.req_id, op: 'subscribe' });
    }
    expect(logs.some((l) => l.event === 'canary-rejected')).toBe(true);
    expect(recorder.snapshot()).toMatchObject({ canaryShards: 0, shardsLive: 1 });
    await vi.advanceTimersByTimeAsync(20_000);
    sock.message(PONG);
    // The old fallback vouched for the pong's time here. Now coverage stays at the first request.
    expect(recorder.snapshot().coveredUntil).toBe(T0);
    expect(sockets.sockets).toHaveLength(1);

    // After CANARY_RETRY_MS a new request goes out, under a new id.
    await vi.advanceTimersByTimeAsync(CANARY_RETRY_MS);
    sock.message(PONG);
    const requests = sock.sentJson().filter((m) => m.op === 'subscribe' && (m.args as string[]).includes(CANARY_TOPIC));
    expect(requests).toHaveLength(2);
    expect(requests[1].req_id).not.toBe(first?.req_id);
    // An answer to the old id is ignored, the new one is taken.
    sock.message({ success: true, ret_msg: '', req_id: first?.req_id, op: 'subscribe' });
    expect(recorder.snapshot().canaryShards).toBe(0);
    sock.message({ success: true, ret_msg: '', req_id: requests[1].req_id, op: 'subscribe' });
    expect(recorder.snapshot().canaryShards).toBe(1);
    await recorder.stop('SIGTERM');
  });

  it('a canary request whose answer is lost holds coverage, is repeated, and the unverified stretch is recorded once it works', async () => {
    const symbols = symbolsList(2);
    const logs: LogEntry[] = [];
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbols), canary: true, logs });
    await recorder.start();
    const sock = sockets.last();
    sock.open();
    const first = canaryReq(sock);
    for (const msg of sock.sentJson()) {
      if (msg.req_id !== first?.req_id) sock.message({ success: true, ret_msg: '', req_id: msg.req_id, op: 'subscribe' });
    }
    // Pongs for 85 s, the canary request never answered, and a repeat every CANARY_RETRY_MS after each give-up.
    for (let elapsed = 0; elapsed < 80_000; elapsed += 20_000) {
      await vi.advanceTimersByTimeAsync(20_000);
      sock.message(PONG);
      expect(recorder.snapshot().coveredUntil).toBe(T0);
    }
    expect(logs.filter((l) => l.event === 'canary-unanswered').length).toBeGreaterThanOrEqual(2);
    expect(sock.closed).toBe(false);
    const requests = sock.sentJson().filter((m) => m.op === 'subscribe' && (m.args as string[]).includes(CANARY_TOPIC));
    expect(requests.length).toBeGreaterThanOrEqual(3);
    expect(new Set(requests.map((r) => r.req_id)).size).toBe(requests.length);

    await vi.advanceTimersByTimeAsync(5_000);
    const ackedAt = Date.now();
    sock.message({ success: true, ret_msg: '', req_id: requests[requests.length - 1].req_id, op: 'subscribe' });
    expect(recorder.snapshot().canaryShards).toBe(1);
    await recorder.stop('SIGTERM');
    expect(readGaps()).toEqual([{ t: ackedAt, reason: 'stale', conn: 0, symbols, from: T0, to: ackedAt }]);
  });
});

describe('BybitLiquidationRecorder coverage and subscription state (brief 10, B3)', { timeout: 60_000 }, () => {
  type Sock = ReturnType<FakeTapeSockets['last']>;
  const PONG = '{"success":true,"ret_msg":"pong","conn_id":"c1","op":"ping"}';
  const canaryFrame = (sock: Sock) =>
    sock.message({ topic: CANARY_TOPIC, type: 'snapshot', ts: Date.now(), data: [{ start: Date.now(), close: '1' }] });

  /** Advances in 20 s steps, keeping every socket answering pings and delivering canary frames. */
  async function keepAlive(socks: Sock[], ms: number): Promise<void> {
    for (let elapsed = 0; elapsed < ms; elapsed += 20_000) {
      await vi.advanceTimersByTimeAsync(Math.min(20_000, ms - elapsed));
      for (const sock of socks) {
        sock.message(PONG);
        canaryFrame(sock);
      }
    }
  }

  const subscribeCount = (sock: Sock, symbol: string) =>
    sock.sentJson().filter((m) => m.op === 'subscribe' && (m.args as string[]).includes(`${TOPIC_PREFIX}${symbol}`)).length;

  it('B3a. a symbol removed from a shard starts its loss at the last canary frame when that is earlier than the last pong', async () => {
    const initial = symbolsList(12);
    const shrunken = initial.slice(1);
    let calls = 0;
    const fetchFn: FetchFn = async () => {
      calls++;
      return { status: 200, text: async () => instrumentsBody(calls === 1 ? initial : shrunken) };
    };
    const { recorder, sockets } = makeRecorder({ fetchFn, canary: true, refreshEveryMs: 30_000 });
    await recorder.start();
    const sock = sockets.last();
    sock.open();
    ackAllSent(sock);

    await vi.advanceTimersByTimeAsync(25_000);
    const lastCanary = Date.now();
    canaryFrame(sock);
    await vi.advanceTimersByTimeAsync(4_000);
    sock.message(PONG);
    await vi.advanceTimersByTimeAsync(1_000); // first refresh: the symbol is only held
    expect(calls).toBe(2);
    await vi.advanceTimersByTimeAsync(28_000);
    sock.message(PONG);
    await vi.advanceTimersByTimeAsync(3_000); // second refresh: it leaves
    expect(calls).toBe(3);
    // The second list arrives 60 s after the start.
    const removedAt = T0 + 60_000;
    await recorder.stop('SIGTERM');

    const removal = readGaps().filter((g) => g.reason === 'symbol-removed');
    expect(removal).toEqual([
      { t: removedAt, reason: 'symbol-removed', conn: 0, symbols: [initial[0]], from: lastCanary, to: removedAt },
    ]);
  });

  async function giveUpOnFirstSymbol() {
    const syms = symbolsList(12);
    const logs: LogEntry[] = [];
    const made = makeRecorder({ fetchFn: okFetch(syms), logs });
    await made.recorder.start();
    const s1 = made.sockets.last();
    s1.open();
    s1.message({ success: true, ret_msg: '', req_id: s1.sentJson()[1].req_id, op: 'subscribe' });
    await vi.advanceTimersByTimeAsync(ACK_TIMEOUT_MS);
    await vi.advanceTimersByTimeAsync(500);
    const s2 = made.sockets.last();
    s2.open();
    const sent = s2.sentJson();
    const bad = `${TOPIC_PREFIX}${syms[0]}`;
    for (const msg of sent) {
      if ((msg.args as string[])[0] !== bad) s2.message({ success: true, ret_msg: '', req_id: msg.req_id, op: 'subscribe' });
    }
    await vi.advanceTimersByTimeAsync(ACK_TIMEOUT_MS);
    const badReq = sent.find((m) => (m.args as string[])[0] === bad)?.req_id as string;
    return { ...made, logs, syms, s2, badReq };
  }

  it('B3c. a late success of an old request id does not undo the newer retry: only the newest id is answered', async () => {
    const { recorder, syms, s2, badReq } = await giveUpOnFirstSymbol();
    expect(recorder.snapshot()).toMatchObject({ failed: [syms[0]], subscribed: 11 });
    const internals = recorder as unknown as { shards: Array<{ givenUp: Map<string, unknown> }> };
    expect(internals.shards[0].givenUp.size).toBe(1);

    for (let elapsed = 0; elapsed < FAILED_RETRY_MS; elapsed += 20_000) {
      await vi.advanceTimersByTimeAsync(20_000);
      s2.message(PONG);
    }
    const retries = s2.sentJson().filter((m) => m.op === 'subscribe' && (m.args as string[])[0] === `${TOPIC_PREFIX}${syms[0]}`);
    expect(retries).toHaveLength(2);
    const retryId = retries[1].req_id as string;
    expect(retryId).not.toBe(badReq);
    // The old id is retired: its late success changes nothing.
    s2.message({ success: true, ret_msg: '', req_id: badReq, op: 'subscribe' });
    expect(recorder.snapshot()).toMatchObject({ failed: [syms[0]], subscribed: 11 });
    // The newest request is rejected: the symbol is failed and nothing says it is also subscribed.
    s2.message({ success: false, ret_msg: 'handler not found', req_id: retryId, op: 'subscribe' });
    expect(recorder.snapshot()).toMatchObject({ failed: [syms[0]], subscribed: 11 });
    expect(internals.shards[0].givenUp.size).toBe(0);
    await recorder.stop('SIGTERM');
    expect(readUniverse().filter((u) => u.event === 'subscribed' && u.symbols.includes(syms[0]))).toEqual([]);
  });

  it('B3c. an unanswered retry does not keep the retired id: the given-up map holds one request per symbol', async () => {
    const { recorder, syms, s2, badReq } = await giveUpOnFirstSymbol();
    for (let elapsed = 0; elapsed < FAILED_RETRY_MS + ACK_TIMEOUT_MS + 1_000; elapsed += 5_000) {
      await vi.advanceTimersByTimeAsync(5_000);
      if (elapsed % 20_000 === 0) s2.message(PONG);
    }
    const internals = recorder as unknown as { shards: Array<{ givenUp: Map<string, { symbols: string[] }> }> };
    const held = [...internals.shards[0].givenUp.keys()];
    expect(held).toHaveLength(1);
    expect(held[0]).not.toBe(badReq);
    expect(internals.shards[0].givenUp.get(held[0])?.symbols).toEqual([syms[0]]);
    await recorder.stop('SIGTERM');
  });

  it('B3d. a one-symbol shard whose liquidation request stays unanswered is given up on after one reconnect, not looped on', async () => {
    const syms = symbolsList(151);
    const logs: LogEntry[] = [];
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(syms), canary: true, logs });
    await recorder.start();
    const [s0, s1] = sockets.sockets;
    s0.open();
    ackAllSent(s0);
    s1.open();
    const ackAllButSymbol = (sock: Sock) => {
      for (const msg of sock.sentJson()) {
        if (!(msg.args as string[]).some((a) => a.startsWith(TOPIC_PREFIX))) {
          sock.message({ success: true, ret_msg: '', req_id: msg.req_id, op: 'subscribe' });
        }
      }
    };
    ackAllButSymbol(s1);

    // The first time out replaces the connection, the second gives up on the symbol.
    await keepAlive([s0], ACK_TIMEOUT_MS + 1_000);
    const s1b = sockets.sockets.find((sock, i) => i > 1 && sock !== s0) as Sock;
    expect(s1b).toBeDefined();
    s1b.open();
    ackAllButSymbol(s1b);
    await keepAlive([s0, s1b], ACK_TIMEOUT_MS + 1_000);
    expect(sockets.sockets).toHaveLength(3);
    expect(recorder.snapshot()).toMatchObject({ failed: [syms[150]], shardsLive: 2, canaryShards: 2 });
    expect(logs.some((l) => l.event === 'subscribe-unanswered')).toBe(true);

    // It keeps being asked for on the five-minute schedule, without another reconnect.
    const before = subscribeCount(s1b, syms[150]);
    await keepAlive([s0, s1b], FAILED_RETRY_MS);
    expect(subscribeCount(s1b, syms[150])).toBeGreaterThan(before);
    expect(sockets.sockets).toHaveLength(3);
    expect(recorder.snapshot().coveredUntil).not.toBeNull();
    await recorder.stop('SIGTERM');
  });

  async function removalSetup() {
    const initial = symbolsList(12);
    const shrunken = initial.slice(1);
    let calls = 0;
    const fetchFn: FetchFn = async () => {
      calls++;
      return { status: 200, text: async () => instrumentsBody(calls === 1 ? initial : shrunken) };
    };
    const logs: LogEntry[] = [];
    const made = makeRecorder({ fetchFn, canary: true, refreshEveryMs: 30_000, logs });
    await made.recorder.start();
    const sock = made.sockets.last();
    sock.open();
    ackAllSent(sock);
    await keepAlive([sock], 55_000);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(calls).toBe(3);
    const unsubs = () => sock.sentJson().filter((m) => m.op === 'unsubscribe');
    return { ...made, logs, initial, sock, unsubs };
  }

  it('B3e. an unsubscribe that is refused or unanswered is asked once more, then the connection is replaced', async () => {
    const { recorder, sockets, sock, unsubs, initial } = await removalSetup();
    expect(unsubs()).toHaveLength(1);
    expect(String(unsubs()[0].req_id)).toMatch(/^u0-\d+$/);
    expect(unsubs()[0].args).toEqual([`${TOPIC_PREFIX}${initial[0]}`]);

    await keepAlive([sock], ACK_TIMEOUT_MS + 1_000);
    expect(unsubs()).toHaveLength(2);
    expect(unsubs()[1].req_id).not.toBe(unsubs()[0].req_id);
    expect(unsubs()[1].args).toEqual(unsubs()[0].args);
    expect(sockets.sockets).toHaveLength(1);

    await keepAlive([sock], ACK_TIMEOUT_MS + 1_000);
    expect(sock.closed).toBe(true);
    expect(sockets.sockets).toHaveLength(2);
    await recorder.stop('SIGTERM');
  });

  it('B3e. an answered unsubscribe settles, and a refused one is repeated at once', async () => {
    const { recorder, sockets, sock, unsubs } = await removalSetup();
    sock.message({ success: true, ret_msg: '', req_id: unsubs()[0].req_id, op: 'unsubscribe' });
    await keepAlive([sock], 2 * ACK_TIMEOUT_MS);
    expect(unsubs()).toHaveLength(1);
    expect(sockets.sockets).toHaveLength(1);
    await recorder.stop('SIGTERM');

    const second = await removalSetup();
    second.sock.message({ success: false, ret_msg: 'not subscribed', req_id: second.unsubs()[0].req_id, op: 'unsubscribe' });
    expect(second.unsubs()).toHaveLength(2);
    await second.recorder.stop('SIGTERM');
  });

  it('A2. an unsubscribe that is refused twice replaces the connection at once', async () => {
    const { recorder, sockets, sock, unsubs, logs } = await removalSetup();
    sock.message({ success: false, ret_msg: 'not subscribed', req_id: unsubs()[0].req_id, op: 'unsubscribe' });
    expect(unsubs()).toHaveLength(2);
    expect(sock.closed).toBe(false);
    sock.message({ success: false, ret_msg: 'not subscribed', req_id: unsubs()[1].req_id, op: 'unsubscribe' });
    expect(logs.some((l) => l.event === 'unsubscribe-failed')).toBe(true);
    expect(sock.closed).toBe(true);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(sockets.sockets).toHaveLength(2);
    // The new connection subscribes the current list only: no unsubscribe goes out again.
    const s2 = sockets.last();
    s2.open();
    expect(s2.sentJson().filter((m) => m.op === 'unsubscribe')).toEqual([]);
    await recorder.stop('SIGTERM');
  });

  it('A2. an answer that comes after the wait ran out changes nothing: the retry is the one that counts', async () => {
    const { recorder, sockets, sock, unsubs } = await removalSetup();
    const firstId = unsubs()[0].req_id;
    await keepAlive([sock], ACK_TIMEOUT_MS + 1_000);
    expect(unsubs()).toHaveLength(2);
    // The old request is answered late, with a refusal: it is no longer known, so nothing is repeated or replaced.
    sock.message({ success: false, ret_msg: 'late', req_id: firstId, op: 'unsubscribe' });
    expect(unsubs()).toHaveLength(2);
    expect(sock.closed).toBe(false);
    sock.message({ success: true, ret_msg: '', req_id: unsubs()[1].req_id, op: 'unsubscribe' });
    await keepAlive([sock], 3 * ACK_TIMEOUT_MS);
    expect(unsubs()).toHaveLength(2);
    expect(sock.closed).toBe(false);
    expect(sockets.sockets).toHaveLength(1);
    await recorder.stop('SIGTERM');
  });

  it('B3e. frames of a symbol that left the shard are not stored as covered', async () => {
    const { recorder, sock, initial, logs } = await removalSetup();
    const gone = JSON.stringify({ topic: `${TOPIC_PREFIX}${initial[0]}`, data: [{ T: Date.now(), s: initial[0] }] });
    const kept = JSON.stringify({ topic: `${TOPIC_PREFIX}${initial[1]}`, data: [{ T: Date.now(), s: initial[1] }] });
    sock.message(gone);
    sock.message(kept);
    await recorder.stop('SIGTERM');
    const raws = readPublishedRows<{ raw: string }>(DATA_STREAM).map((r) => r.raw);
    expect(raws).toContain(kept);
    expect(raws).not.toContain(gone);
    expect(logs.some((l) => l.event === 'frame-of-removed-symbol')).toBe(true);
  });

  it('B3f. a backlog of 300,000 unwritten gap lines goes through the real retry path without a RangeError, and the queue behind it is bounded', async () => {
    const logs: LogEntry[] = [];
    const { recorder } = makeRecorder({ fetchFn: okFetch(symbolsList(2)), logs, sinkConfig: { maxQueuedFileTasks: 20 } });
    await recorder.start();
    const internals = recorder as unknown as {
      lostGaps: object[];
      retryingGaps: object[];
      retryLostGaps: () => void;
      sink: { drain: () => Promise<void>; linesRefused: number };
    };
    await internals.sink.drain();
    internals.lostGaps = Array.from({ length: 300_000 }, (_, i) => ({ t: T0 + i, reason: 'disconnect', conn: 0, symbols: null, from: T0 + i, to: T0 + i + 1 }));
    expect(() => internals.retryLostGaps()).not.toThrow();
    await internals.sink.drain();
    // What the queue took is on disk, the rest is back in the backlog (still unaccounted for), nothing is lost silently.
    const written = readGaps().length;
    expect(written).toBeGreaterThan(0);
    expect(written).toBeLessThanOrEqual(20);
    expect(internals.lostGaps.length + written).toBe(300_000);
    expect(internals.retryingGaps).toEqual([]);
    // Each line is counted once, when the queue first refused it.
    const refusedOnce = 300_000 - written;
    expect(internals.sink.linesRefused).toBe(refusedOnce);
    expect(logs.filter((l) => l.event === 'line-lost').length).toBeLessThan(400);
    expect(logs.some((l) => l.event === 'file-queue-full')).toBe(true);
    internals.lostGaps = [];
    await recorder.stop('SIGTERM');
  });

  it('A3. a refused gap line that is tried again every minute is counted once, and the heartbeat tells how many wait', async () => {
    const { recorder } = makeRecorder({ fetchFn: okFetch(symbolsList(2)), sinkConfig: { maxQueuedFileTasks: 20 } });
    await recorder.start();
    const internals = recorder as unknown as {
      lostGaps: object[];
      retryLostGaps: () => void;
      sink: { drain: () => Promise<void>; linesRefused: number };
    };
    await internals.sink.drain();
    internals.lostGaps = Array.from({ length: 100 }, (_, i) => ({ t: T0 + i, reason: 'disconnect', conn: 0, symbols: null, from: T0 + i, to: T0 + i + 1 }));
    internals.retryLostGaps();
    await internals.sink.drain();
    const afterFirst = internals.sink.linesRefused;
    expect(afterFirst).toBeGreaterThan(0);
    expect(recorder.snapshot().linesRefused).toBe(afterFirst);
    expect(recorder.snapshot().linesWaiting).toBe(internals.lostGaps.length);
    expect(internals.lostGaps.length).toBe(100 - readGaps().length);

    // The same refused lines are offered again each minute: nothing new is refused, so the count stays.
    for (let minute = 0; minute < 3; minute++) {
      internals.retryLostGaps();
      await internals.sink.drain();
      expect(internals.sink.linesRefused).toBe(afterFirst);
    }
    expect(readGaps().length + internals.lostGaps.length).toBe(100);
    expect(recorder.snapshot().linesWaiting).toBe(internals.lostGaps.length);
    internals.lostGaps = [];
    await recorder.stop('SIGTERM');
  });

  it('A4. a backlog of retried lines that fills the queue does not drop the heartbeat, and the recorder does not exit heartbeat-stuck', async () => {
    const fatal: string[] = [];
    const logs: LogEntry[] = [];
    const { recorder } = makeRecorder({
      fetchFn: okFetch(symbolsList(2)),
      logs,
      onFatal: (r) => fatal.push(r),
      sinkConfig: { maxQueuedFileTasks: 20 },
    });
    await recorder.start();
    const internals = recorder as unknown as { lostGaps: object[]; sink: { drain: () => Promise<void> } };
    await internals.sink.drain();
    internals.lostGaps = Array.from({ length: 5_000 }, (_, i) => ({ t: T0 + i, reason: 'disconnect', conn: 0, symbols: null, from: T0 + i, to: T0 + i + 1 }));
    // More than HEARTBEAT_STUCK_AFTER minutes with the backlog standing: every minute offers it to a queue of 20.
    for (let minute = 1; minute <= 14; minute++) {
      await vi.advanceTimersByTimeAsync(HEARTBEAT_EVERY_MS);
      await internals.sink.drain();
      expect(readHeartbeat()?.t, `heartbeat of minute ${minute}`).toBe(Date.now());
    }
    expect(fatal).toEqual([]);
    expect(logs.some((l) => l.event === 'heartbeat-stuck')).toBe(false);
    expect(readHeartbeat()?.linesWaiting).toBeGreaterThan(0);
    internals.lostGaps = [];
    await recorder.stop('SIGTERM');
  });
});

describe('BybitLiquidationRecorder heartbeat first at the queue cap (brief 12, S-B)', { timeout: 60_000 }, () => {
  const backlogRows = (count: number) =>
    Array.from({ length: count }, (_, i) => ({ t: T0 + i, reason: 'disconnect', conn: 0, symbols: null, from: T0 + i, to: T0 + i + 1 }));

  it('S-B1. a gap backlog of the whole queue, refilled every minute, does not starve the minute heartbeat, and the stuck counter stays at 0', async () => {
    const fatal: string[] = [];
    const logs: LogEntry[] = [];
    // A cap of 200 tasks keeps the run short (each line is a real fsync): the point is a backlog at or above the cap, whatever the cap is.
    const { recorder } = makeRecorder({ fetchFn: okFetch(symbolsList(2)), logs, onFatal: (r) => fatal.push(r), sinkConfig: { maxQueuedFileTasks: 200 } });
    await recorder.start();
    const internals = recorder as unknown as { lostGaps: object[]; heartbeatFailures: number; sink: { drain: () => Promise<void> } };
    await internals.sink.drain();
    // More than HEARTBEAT_STUCK_AFTER minutes with a backlog of at least the cap waiting at every minute.
    for (let minute = 1; minute <= 12; minute++) {
      internals.lostGaps = backlogRows(300);
      await vi.advanceTimersByTimeAsync(HEARTBEAT_EVERY_MS);
      await internals.sink.drain();
      expect(readHeartbeat()?.t, `heartbeat of minute ${minute}`).toBe(Date.now());
      expect(internals.heartbeatFailures, `stuck counter of minute ${minute}`).toBe(0);
    }
    expect(fatal).toEqual([]);
    expect(logs.some((l) => l.event === 'heartbeat-stuck')).toBe(false);
    internals.lostGaps = [];
    await recorder.stop('SIGTERM');
  });

  it('S-B2. the final stopped heartbeat is still written when a backlog of the whole queue is waiting at stop', async () => {
    const { recorder } = makeRecorder({ fetchFn: okFetch(symbolsList(2)), sinkConfig: { maxQueuedFileTasks: 500 } });
    await recorder.start();
    const internals = recorder as unknown as { lostGaps: object[]; sink: { drain: () => Promise<void> } };
    await internals.sink.drain();
    internals.lostGaps = backlogRows(600);
    await recorder.stop('SIGTERM');
    expect(readHeartbeat()).toMatchObject({ stopped: true });
  });

  it('I1. linesWaiting counts a refused row once while it is in the retry list and back in the backlog (read before the drain)', async () => {
    const { recorder } = makeRecorder({ fetchFn: okFetch(symbolsList(2)), sinkConfig: { maxQueuedFileTasks: 20 } });
    await recorder.start();
    const internals = recorder as unknown as { lostGaps: object[]; retryingGaps: object[]; retryLostGaps: () => void; sink: { drain: () => Promise<void> } };
    await internals.sink.drain();
    internals.lostGaps = backlogRows(100);
    internals.retryLostGaps();
    // Twenty rows are in the queue and eighty were refused at once: the refused ones sit in both lists right now.
    expect(internals.lostGaps.length).toBeGreaterThan(0);
    expect(internals.retryingGaps.length).toBe(100);
    expect(recorder.snapshot().linesWaiting).toBe(100);
    await internals.sink.drain();
    expect(recorder.snapshot().linesWaiting).toBe(internals.lostGaps.length);
    internals.lostGaps = [];
    await recorder.stop('SIGTERM');
  });

  describe.each([
    {
      name: 'gap',
      file: 'gaps.jsonl',
      lost: 'lostGaps',
      retrying: 'retryingGaps',
      field: 'linesWaiting' as const,
      caps: true,
      row: { t: T0 + 1_000, reason: 'disconnect', conn: 0, symbols: null, from: T0 + 1_000, to: T0 + 2_000 },
    },
    {
      name: 'parts',
      file: 'parts.jsonl',
      lost: 'lostParts',
      retrying: 'retryingParts',
      field: 'partsWaiting' as const,
      caps: false,
      row: { t: T0 + 1_000, stream: DATA_STREAM, hour: T0, file: 'x', rows: 1, sha256: 'y' },
    },
  ])('R4c. a slow drain and a row retried again ($name list)', ({ file, lost, retrying, field, caps, row }) => {
    it('keeps the row counted once and, for gaps, the heartbeat from vouching past it, at every step', async () => {
      const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(symbolsList(2)) });
      await recorder.start();
      const sock = sockets.last();
      sock.open();
      ackAllSent(sock);
      const internals = recorder as unknown as Record<string, object[]> & {
        handleLineError: (f: string, r: object) => void;
        sink: {
          appendLine: (f: string, r: object) => void;
          drain: () => Promise<void>;
          writeHeartbeat: (beat: unknown, onResult?: (ok: boolean) => void) => void;
        };
      };
      await internals.sink.drain();
      const sink = internals.sink;
      const real = { appendLine: sink.appendLine, drain: sink.drain, writeHeartbeat: sink.writeHeartbeat };
      let mode: 'refuse' | 'queue' = 'refuse';
      const drains: Array<() => void> = [];
      const beats: Array<() => { coveredUntil: number | null }> = [];
      sink.appendLine = (f, r) => {
        if (f !== file) return real.appendLine.call(sink, f, r);
        if (mode === 'refuse') internals.handleLineError(f, r);
      };
      sink.drain = () => new Promise<void>((resolve) => drains.push(resolve));
      sink.writeHeartbeat = (beat) => {
        beats.push(beat as () => { coveredUntil: number | null });
      };
      const minute = async () => {
        for (let left = HEARTBEAT_EVERY_MS; left > 0; left -= 10_000) {
          sock.message(JSON.stringify({ topic: `${TOPIC_PREFIX}SYM001USDT`, data: [{ T: Date.now(), s: 'SYM001USDT' }] }));
          await vi.advanceTimersByTimeAsync(10_000);
        }
      };
      internals[lost] = [row];

      // Minute N: the queue is full, the row is refused at once, and the drain of this minute is slow.
      await minute();
      expect(recorder.snapshot()[field]).toBe(1);
      // Minute N+1: room again, the row goes into the queue while N's drain is still pending.
      mode = 'queue';
      await minute();
      expect(drains).toHaveLength(2);
      expect(recorder.snapshot()[field]).toBe(1);
      // N's drain ends before the heartbeat of N+1 comes to its turn in the queue.
      drains[0]();
      await vi.advanceTimersByTimeAsync(0);
      expect(recorder.snapshot()[field]).toBe(1);
      if (caps) expect(beats.at(-1)?.().coveredUntil ?? Number.POSITIVE_INFINITY).toBeLessThanOrEqual(row.t);
      // The second copy's write fails with an I/O error: the row is a lost line again, still counted once.
      internals.handleLineError(file, row);
      drains[1]();
      await vi.advanceTimersByTimeAsync(0);
      expect(recorder.snapshot()[field]).toBe(1);
      expect(internals[retrying]).toEqual([]);
      expect(internals[lost]).toEqual([row]);
      // Minute N+2: the row is written for good.
      await minute();
      drains[2]();
      await vi.advanceTimersByTimeAsync(0);
      expect(recorder.snapshot()[field]).toBe(0);
      // The next heartbeat is built with nothing waiting, so it vouches again.
      await minute();
      if (caps) expect(beats.at(-1)?.().coveredUntil ?? 0).toBeGreaterThan(row.t);

      sink.appendLine = real.appendLine;
      sink.drain = real.drain;
      sink.writeHeartbeat = real.writeHeartbeat;
      await recorder.stop('SIGTERM');
    });
  });
});

describe('BybitLiquidationRecorder a lost parts.jsonl line (brief 12, S-A)', { timeout: 120_000 }, () => {
  const frame = (sym: string) => JSON.stringify({ topic: `${TOPIC_PREFIX}${sym}`, data: [{ T: Date.now(), s: sym }] });

  /** Runs the recorder with a liquidation frame every ten seconds. */
  async function feed(sock: ReturnType<FakeTapeSockets['last']>, ms: number): Promise<number> {
    let lastFrame = Date.now();
    for (let spent = 0; spent < ms; spent += 10_000) {
      sock.message(frame('SYM001USDT'));
      lastFrame = Date.now();
      await vi.advanceTimersByTimeAsync(10_000);
    }
    return lastFrame;
  }

  /** The fake clock runs ahead of the real file system: lets every queued write finish. */
  async function settle(recorder: BybitLiquidationRecorder): Promise<void> {
    const sink = (recorder as unknown as { sink: { queuedTasks: number; drain: () => Promise<void> } }).sink;
    for (let i = 0; i < 50; i++) {
      await sink.drain();
      await fs.promises.stat(dir);
      if (sink.queuedTasks === 0) return;
    }
  }

  async function runningRecorder(logs: LogEntry[]) {
    // A close must not time out on fake time while the real file system is still working.
    const made = makeRecorder({ fetchFn: okFetch(symbolsList(2)), logs, sinkConfig: { closeTimeoutMs: 24 * 3_600_000 } });
    await made.recorder.start();
    const sock = made.sockets.last();
    sock.open();
    ackAllSent(sock);
    return { ...made, sock };
  }

  /** Runs through the 13:00 hour change with the ledger unwritable, until the lost line was seen. */
  async function throughHourChange(logs: LogEntry[]) {
    const run = await runningRecorder(logs);
    // A folder in the place of the ledger makes its write fail at the hour change.
    fs.mkdirSync(path.join(dir, 'parts.jsonl'));
    await feed(run.sock, 62 * 60_000);
    await untilFs(() => logs.some((l) => l.event === 'line-lost' && l.fields.file === 'parts.jsonl'));
    await feed(run.sock, 4 * 60_000);
    await settle(run.recorder);
    return run;
  }

  it('S-A1. a parts line that fails at an hour change does not cap the coverage, is written by the retry, and the checker reads OK', async () => {
    const logs: LogEntry[] = [];
    const { recorder, sock } = await throughHourChange(logs);
    const beat = readHeartbeat();
    // Not capped at the time the part was listed: it reaches the last frame of the minute.
    expect(beat?.coveredUntil).toBeGreaterThanOrEqual((beat?.t ?? 0) - 20_000);
    expect(beat?.partsWaiting).toBeGreaterThan(0);
    // A parts line does not cap the coverage, so it is not counted with the lines that do.
    expect(beat?.linesWaiting).toBe(0);

    fs.rmSync(path.join(dir, 'parts.jsonl'), { recursive: true });
    await feed(sock, 70_000);
    await settle(recorder);
    const ledger = readJsonl<{ stream: string; hour: number; file: string }>(path.join(dir, 'parts.jsonl'));
    expect(ledger.some((e) => e.stream === DATA_STREAM && e.hour === T0)).toBe(true);
    expect(recorder.snapshot()).toMatchObject({ linesWaiting: 0, partsWaiting: 0 });

    const lastFrame = await feed(sock, 20_000);
    await recorder.stop('SIGTERM');
    const report = await buildReport(dir, T0, lastFrame, 60_000);
    expect(report.problems).toEqual([]);
    expect(report.ok).toBe(true);
  });

  it('S-A2. a parts line that can never be written leaves the part unledgered and logged, and the coverage is not capped', async () => {
    const logs: LogEntry[] = [];
    const { recorder, sock } = await throughHourChange(logs);
    await feed(sock, 5 * 60_000);
    await settle(recorder);
    const unledgered = logs.filter((l) => l.event === 'part-unledgered').map((l) => String(l.fields.part));
    expect(unledgered.some((file) => file.includes(`${DATA_STREAM}-12`))).toBe(true);
    // Each lost line is reported once, however often it is tried again.
    expect(unledgered).toHaveLength(new Set(unledgered).size);
    const beat = readHeartbeat();
    expect(beat?.coveredUntil).toBeGreaterThanOrEqual((beat?.t ?? 0) - 20_000);
    expect(beat?.partsWaiting).toBeGreaterThan(0);
    // A parts line does not cap the coverage, so it is not counted with the lines that do.
    expect(beat?.linesWaiting).toBe(0);
    const lastFrame = await feed(sock, 20_000);
    await recorder.stop('SIGTERM');
    expect(readHeartbeat()).toMatchObject({ stopped: true });
    expect(readHeartbeat()?.coveredUntil).toBeGreaterThanOrEqual(lastFrame);
  });

  it('S-A3. a lost universe line still caps the coverage, and a lost parts line beside it does not lower the cap', async () => {
    const { recorder, sock } = await runningRecorder([]);
    await feed(sock, 30_000);
    const internals = recorder as unknown as { handleLineError: (file: string, row: object) => void };
    const open = recorder.snapshot().coveredUntil as number;
    expect(open).toBeGreaterThan(T0 + 10_000);
    internals.handleLineError('parts.jsonl', { t: T0 + 1_000, stream: DATA_STREAM, hour: T0, file: 'x', rows: 1, sha256: 'y' });
    expect(recorder.snapshot().coveredUntil).toBe(open);
    internals.handleLineError('universe.jsonl', { t: T0 + 5_000, event: 'subscribed', symbols: [] });
    expect(recorder.snapshot().coveredUntil).toBe(T0 + 5_000);
    await recorder.stop('SIGTERM');
  });
});

describe('BybitLiquidationRecorder main (brief 12, item 9)', { timeout: 30_000 }, () => {
  function mainHarness(extra: Partial<NonNullable<Parameters<typeof main>[1]>> = {}) {
    const sockets = new FakeTapeSockets();
    const signals = new EventEmitter();
    const exits: number[] = [];
    const errors: string[] = [];
    const lines: LogEntry[] = [];
    const overrides = {
      socketFactory: sockets.factory,
      fetchFn: okFetch(symbolsList(2)),
      signals,
      exit: (code: number) => void exits.push(code),
      logError: (line: string) => void errors.push(line),
      log: (event: string, fields: Record<string, unknown>) => void lines.push({ event, fields }),
      ...extra,
    };
    const result = main(['--out', dir, '--min-free-gb', '0'], overrides);
    let settled: number | null = null;
    void result.then((code) => {
      settled = code;
    });
    return { sockets, signals, exits, errors, lines, result, settled: () => settled };
  }
  const recorderDir = () => path.join(dir, RECORDER_DIR);

  async function connected(h: ReturnType<typeof mainHarness>) {
    // The recorder starts on real file operations: wait for its socket, not for fake time.
    await untilFs(() => h.sockets.sockets.length > 0);
    await vi.advanceTimersByTimeAsync(1_000);
    const sock = h.sockets.last();
    sock.open();
    ackAllSent(sock);
    await vi.advanceTimersByTimeAsync(2_000);
    return sock;
  }

  it('a signal stops the recorder cleanly and main resolves 0, with the signal handlers removed', async () => {
    const h = mainHarness();
    const sock = await connected(h);
    expect(h.signals.listenerCount('SIGTERM')).toBe(1);
    expect(h.signals.listenerCount('SIGINT')).toBe(1);
    h.signals.emit('SIGTERM', 'SIGTERM');
    expect(await h.result).toBe(0);
    expect(sock.closed).toBe(true);
    expect(h.signals.listenerCount('SIGTERM')).toBe(0);
    expect(h.signals.listenerCount('SIGINT')).toBe(0);
    expect(h.exits).toEqual([]);
    const beat = JSON.parse(fs.readFileSync(path.join(recorderDir(), 'heartbeat.json'), 'utf8')) as BybitHeartbeat;
    expect(beat.stopped).toBe(true);
  });

  it('a second signal while the stop is under way exits 1 at once', async () => {
    const stop = vi.spyOn(BybitLiquidationRecorder.prototype, 'stop').mockReturnValue(new Promise<void>(() => undefined));
    try {
      const h = mainHarness();
      await connected(h);
      h.signals.emit('SIGTERM', 'SIGTERM');
      expect(h.exits).toEqual([]);
      h.signals.emit('SIGINT', 'SIGINT');
      expect(h.exits).toEqual([1]);
      expect(h.errors.map((l) => JSON.parse(l) as { event: string })).toEqual([expect.objectContaining({ event: 'forced-exit' })]);
      expect(h.settled()).toBeNull();
    } finally {
      stop.mockRestore();
    }
  });

  it('item 9. a stop that never returns after a fatal error ends in exit code 1 after the deadline', async () => {
    expect(FATAL_DEADLINE_MS).toBe(30_000);
    let stoppedAt = 0;
    const stop = vi.spyOn(BybitLiquidationRecorder.prototype, 'stop').mockImplementation(() => {
      stoppedAt = Date.now();
      return new Promise<void>(() => undefined);
    });
    try {
      const h = mainHarness({ fatalDeadlineMs: 5_000 });
      await connected(h);
      fs.writeFileSync(path.join(recorderDir(), 'writer.json'), JSON.stringify({ host: 'container-b', pid: 9, t: Date.now(), token: 'taken' }));
      // Small steps with real file work in between: the fatal path starts at the first write that finds the claim
      // gone, and the deadline runs from that moment.
      for (let step = 0; step < 30 && stoppedAt === 0; step++) {
        await vi.advanceTimersByTimeAsync(500);
        await fs.promises.stat(dir);
        await fs.promises.stat(dir);
      }
      await untilFs(() => stoppedAt > 0);
      expect(stop).toHaveBeenCalledWith('writer-lost');
      const deadlineAt = stoppedAt + 5_000;
      expect(Date.now()).toBeLessThan(deadlineAt - 1_000);
      expect(h.settled()).toBeNull();
      await vi.advanceTimersByTimeAsync(deadlineAt - 1_000 - Date.now());
      expect(h.settled()).toBeNull();
      await vi.advanceTimersByTimeAsync(1_001);
      expect(await h.result).toBe(1);
      expect(h.errors.map((l) => JSON.parse(l) as { event: string; reason: string })).toEqual([
        expect.objectContaining({ event: 'fatal-deadline', reason: 'writer-lost' }),
      ]);
      expect(h.signals.listenerCount('SIGTERM')).toBe(0);
    } finally {
      stop.mockRestore();
    }
  });

  it('item 12. a start that rejects is logged, stops the recorder and main resolves 1', async () => {
    const start = vi.spyOn(BybitLiquidationRecorder.prototype, 'start').mockRejectedValue(new Error('cannot claim the folder'));
    try {
      const h = mainHarness();
      expect(await h.result).toBe(1);
      expect(h.lines.find((l) => l.event === 'start-error')?.fields).toEqual({ error: 'cannot claim the folder' });
      expect(h.signals.listenerCount('SIGTERM')).toBe(0);
      expect(h.exits).toEqual([]);
    } finally {
      start.mockRestore();
    }
  });
});
