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
  CANARY_STALE_AFTER_MS,
  CLOCK_STEP_MS,
  DATA_STREAM,
  DEFAULT_DEXES,
  DEFAULT_MIN_FREE_GB,
  DEFAULT_REFRESH_HOURS,
  DEFAULT_TOP,
  HEARTBEAT_EVERY_MS,
  HL_INFO_URL,
  FATAL_DEADLINE_MS,
  HL_WS_URL,
  HyperliquidTradesRecorder,
  INSTRUMENT_STREAM,
  main,
  MAX_SUBSCRIPTIONS,
  MIN_KEPT_SHARE,
  parseArgs,
  parseMetaAndCtxs,
  PING_EVERY_MS,
  PING_MESSAGE,
  QUARANTINE_MS,
  RECORDER_DIR,
  REFRESH_RETRY_MS,
  selectTop,
  STALE_AFTER_MS,
  START_RETRY_MS,
  TICK_MS,
  type FetchFn,
  type HyperliquidHeartbeat,
  type InstrumentRecord,
  type MetaAssetEntry,
  type RecorderGap,
  type UniverseLine,
} from './hyperliquid-trades-recorder';

const T0 = Date.UTC(2026, 10, 11, 12, 0, 0);

let dir: string;

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), 'hl-trades-'));
  vi.useFakeTimers();
  vi.setSystemTime(T0);
});

afterEach(() => {
  vi.useRealTimers();
  fs.rmSync(dir, { recursive: true, force: true });
});

interface MockCoin {
  name: string;
  oiUsd?: number;
  delisted?: boolean;
}

function metaCtxBody(coins: readonly (string | MockCoin)[]): string {
  const universe: Array<{ name: string; isDelisted?: boolean }> = [];
  const ctxs: Array<{ openInterest: string; markPx: string }> = [];
  for (let i = 0; i < coins.length; i++) {
    const entry = typeof coins[i] === 'string' ? { name: coins[i] as string } : (coins[i] as MockCoin);
    const oiUsd = entry.oiUsd ?? (coins.length - i) * 1_000;
    universe.push(entry.delisted !== undefined ? { name: entry.name, isDelisted: entry.delisted } : { name: entry.name });
    ctxs.push({ openInterest: String(oiUsd), markPx: '1' });
  }
  return JSON.stringify([{ universe }, ctxs]);
}

function okFetch(
  main: readonly (string | MockCoin)[] = [
    { name: 'BTC', oiUsd: 300 },
    { name: 'ETH', oiUsd: 200 },
    { name: 'SOL', oiUsd: 100 },
  ],
  dexes: Record<string, readonly (string | MockCoin)[]> = { xyz: ['xyz:TSLA', 'xyz:AAPL'] }
): FetchFn {
  return async (_url, init) => {
    const req = JSON.parse(init.body) as { type: string; dex?: string };
    const list = req.dex === undefined ? main : (dexes[req.dex] ?? []);
    return { status: 200, text: async () => metaCtxBody(list) };
  };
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

function readHeartbeat(baseDir = dir): HyperliquidHeartbeat | null {
  const filePath = path.join(baseDir, 'heartbeat.json');
  if (!fs.existsSync(filePath)) return null;
  return JSON.parse(fs.readFileSync(filePath, 'utf8')) as HyperliquidHeartbeat;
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

function sentSubCoins(socket: ReturnType<FakeTapeSockets['last']>, fromIdx = 0): string[] {
  return socket
    .sentJson()
    .slice(fromIdx)
    .filter((m) => m.method === 'subscribe')
    .map((m) => (m.subscription as { coin: string }).coin);
}

function sentUnsubCoins(socket: ReturnType<FakeTapeSockets['last']>, fromIdx = 0): string[] {
  return socket
    .sentJson()
    .slice(fromIdx)
    .filter((m) => m.method === 'unsubscribe')
    .map((m) => (m.subscription as { coin: string }).coin);
}

function ackCoin(socket: ReturnType<FakeTapeSockets['last']>, coin: string): void {
  socket.message({
    channel: 'subscriptionResponse',
    data: { method: 'subscribe', subscription: { type: 'trades', coin } },
  });
}

function ackAllSent(socket: ReturnType<FakeTapeSockets['last']>, except: ReadonlySet<string> = new Set()): void {
  for (const msg of socket.sentJson()) {
    if (msg.method === 'subscribe') {
      const coin = (msg.subscription as { coin: string }).coin;
      if (!except.has(coin)) ackCoin(socket, coin);
    }
  }
}

const GB = 1024 ** 3;
/** The floor of the default test recorder, far below what the fake statfs reports. */
const PLENTY_FLOOR_BYTES = 1 * GB;
const plentyOfSpace = async () => ({ bavail: 500 * GB, bsize: 1 });

interface LogEntry {
  event: string;
  fields: Record<string, unknown>;
}

function makeRecorder(
  opts: {
    baseDir?: string;
    fetchFn?: FetchFn;
    sockets?: FakeTapeSockets;
    logs?: LogEntry[];
    top?: number;
    dexes?: readonly string[];
    coins?: readonly string[] | null;
    refreshEveryMs?: number;
    minFreeBytes?: number;
    statfs?: (dir: string) => Promise<{ bavail: number | bigint; bsize: number | bigint }>;
    rev?: string | null;
    monotonic?: () => number;
    identity?: { host: string; pid: number };
    onFatal?: (reason: string) => void;
    canary?: boolean;
    sinkConfig?: Record<string, number>;
  } = {}
) {
  const sockets = opts.sockets ?? new FakeTapeSockets();
  const logs = opts.logs ?? [];
  const recorder = new HyperliquidTradesRecorder({
    dir: opts.baseDir ?? dir,
    socketFactory: sockets.factory,
    fetchFn: opts.fetchFn ?? okFetch(),
    log: (event, fields) => logs.push({ event, fields }),
    now: () => Date.now(),
    random: () => 0,
    // The fail-closed free-space probe runs in every test unless one names `minFreeBytes: 0`: a fake statfs
    // reports plenty of space, so rows flow once the first reading has returned.
    minFreeBytes: opts.minFreeBytes ?? PLENTY_FLOOR_BYTES,
    statfs: opts.statfs ?? plentyOfSpace,
    // Real file times against a faked clock: the growth check is tested in stream-sink.test.ts.
    sinkConfig: { liveFileWindowMs: 0, ...opts.sinkConfig },
    ...(opts.top !== undefined ? { top: opts.top } : {}),
    ...(opts.dexes !== undefined ? { dexes: opts.dexes } : {}),
    ...(opts.coins !== undefined ? { coins: opts.coins } : {}),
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

describe('HyperliquidTradesRecorder', () => {
  it('1. parseMetaAndCtxs, selectTop, and list rejection rules', async () => {
    const parsed = parseMetaAndCtxs(
      JSON.stringify([
        { universe: [{ name: 'BTC' }, { name: 'ETH', isDelisted: false }, { name: 'OLD', isDelisted: true }, { name: 'BAD' }] },
        [
          { openInterest: '10', markPx: '50000' },
          { openInterest: '20', markPx: '3000' },
          { openInterest: '999', markPx: '999' },
          { openInterest: 'NaN', markPx: '10' },
        ],
      ])
    );
    expect(parsed).toEqual([
      { name: 'BTC', delisted: false, oiUsd: 500_000 },
      { name: 'ETH', delisted: false, oiUsd: 60_000 },
      { name: 'OLD', delisted: true, oiUsd: 998_001 },
      { name: 'BAD', delisted: false, oiUsd: 0 },
    ]);

    const entries: MetaAssetEntry[] = [
      { name: 'ZEC', delisted: false, oiUsd: 100 },
      { name: 'ADA', delisted: false, oiUsd: 100 },
      { name: 'DEL', delisted: true, oiUsd: 9999 },
      { name: 'BTC', delisted: false, oiUsd: 500 },
    ];
    expect(selectTop(entries, 2)).toEqual(['BTC', 'ADA']);
    expect(selectTop(entries, 10)).toEqual(['BTC', 'ADA', 'ZEC']);
    expect(selectTop(entries, 0)).toEqual([]);

    const invalidBodies = [
      'not json',
      '{}',
      '[{"universe":[{"name":"BTC"}]}]',
      '[{"universe":[{"name":"BTC"}]}, [{"openInterest":"1","markPx":"1"}], 3]',
      '[{"universe":[]}, []]',
      '[{"universe":[{"name":"BTC"}]}, []]',
      '[{"universe":[{"name":""}]}, [{"openInterest":"1","markPx":"1"}]]',
      '[{"universe":[{"name":123}]}, [{"openInterest":"1","markPx":"1"}]]',
      '[{"universe":[{"name":"BTC"},{"name":"BTC"}]}, [{"openInterest":"1","markPx":"1"},{"openInterest":"2","markPx":"1"}]]',
      '[{"universe":[{"name":"BTC","isDelisted":"yes"}]}, [{"openInterest":"1","markPx":"1"}]]',
      '[{"universe":[{"name":"BTC"}]}, [{"openInterest":1,"markPx":"1"}]]',
      '[{"universe":[{"name":"BTC"}]}, [{"openInterest":"1"}]]',
      '[{"universe":[{"name":"BTC"}]}, [null]]',
    ];
    for (const body of invalidBodies) {
      expect(parseMetaAndCtxs(body), `expected null for ${body}`).toBeNull();
    }

    // Rejections at runtime: non-200, unparseable, empty dex, shrunken dex, > MAX_SUBSCRIPTIONS, empty final list
    const checkInitialReject = async (label: string, fetchFn: FetchFn, extra: { dexes?: string[]; coins?: string[] } = {}) => {
      const subDir = fs.mkdtempSync(path.join(os.tmpdir(), 'hl-rej-'));
      try {
        const logs: LogEntry[] = [];
        const socks = new FakeTapeSockets();
        const r = new HyperliquidTradesRecorder({
          dir: subDir,
          socketFactory: socks.factory,
          fetchFn,
          log: (event, fields) => logs.push({ event, fields }),
          now: () => Date.now(),
          minFreeBytes: 0,
          sinkConfig: { liveFileWindowMs: 0 },
          ...extra,
        });
        void r.start();
        await vi.advanceTimersByTimeAsync(100);
        expect(socks.sockets, `${label} should not open socket`).toHaveLength(0);
        await r.stop('SIGTERM');
        expect(readUniverse(subDir).some((u) => u.event === 'selection'), `${label} must not write selection`).toBe(false);
      } finally {
        fs.rmSync(subDir, { recursive: true, force: true });
      }
    };

    await checkInitialReject('non-200 dex', async (_u, init) => {
      const req = JSON.parse(init.body) as { dex?: string };
      return req.dex ? { status: 503, text: async () => 'down' } : { status: 200, text: async () => metaCtxBody(['BTC']) };
    });
    await checkInitialReject('bad json dex', async (_u, init) => {
      const req = JSON.parse(init.body) as { dex?: string };
      return req.dex ? { status: 200, text: async () => '{bad' } : { status: 200, text: async () => metaCtxBody(['BTC']) };
    });
    await checkInitialReject('empty live dex', okFetch(['BTC'], { xyz: [{ name: 'xyz:OLD', delisted: true }] }));
    await checkInitialReject(
      'over MAX_SUBSCRIPTIONS',
      okFetch(
        ['BTC'],
        { xyz: Array.from({ length: MAX_SUBSCRIPTIONS }, (_, i) => `xyz:C${i}`) }
      )
    );
    await checkInitialReject('empty final list', okFetch([{ name: 'BTC', delisted: false }], {}), {
      dexes: [],
      coins: ['MISSING'],
    });
  });

  it('2. start writes selection once, subscribes in order, acks (subscriptionResponse + Already subscribed), batches subscribed, no gap', async () => {
    const requests: Array<{ url: string; headers: Record<string, string>; body: unknown }> = [];
    const baseFetch = okFetch(
      [
        { name: 'ETH', oiUsd: 200 },
        { name: 'BTC', oiUsd: 500 },
        { name: 'SOL', oiUsd: 100 },
      ],
      { xyz: ['xyz:TSLA', 'xyz:AAPL'] }
    );
    const fetchFn: FetchFn = async (url, init) => {
      requests.push({ url, headers: init.headers, body: JSON.parse(init.body) });
      return baseFetch(url, init);
    };
    const { recorder, sockets } = makeRecorder({ fetchFn, top: 2 });

    await recorder.start();
    expect(requests).toEqual([
      { url: HL_INFO_URL, headers: { 'content-type': 'application/json' }, body: { type: 'metaAndAssetCtxs' } },
      { url: HL_INFO_URL, headers: { 'content-type': 'application/json' }, body: { type: 'metaAndAssetCtxs', dex: 'xyz' } },
    ]);

    expect(sockets.sockets).toHaveLength(1);
    const sock = sockets.last();
    expect(sock.url).toBe(HL_WS_URL);
    sock.open();

    // Main coins in top-OI order (BTC, ETH), followed by dex coins sorted (xyz:AAPL, xyz:TSLA)
    const expectedList = ['BTC', 'ETH', 'xyz:AAPL', 'xyz:TSLA'];
    expect(sock.sentJson()).toEqual(
      expectedList.map((coin) => ({ method: 'subscribe', subscription: { type: 'trades', coin } }))
    );

    vi.advanceTimersByTime(100);
    ackCoin(sock, 'BTC');
    vi.advanceTimersByTime(50);
    sock.message({
      channel: 'error',
      data: 'Already subscribed: {"type":"trades","coin":"ETH"}',
    });

    // Tick at T0 + 250 flushes the batch [BTC, ETH] with t = T0 + 150 (latest receipt among them)
    vi.advanceTimersByTime(100);
    await untilFs(() => readUniverse().some((u) => u.event === 'subscribed'));

    vi.advanceTimersByTime(100); // T0 + 350
    ackCoin(sock, 'xyz:AAPL');
    vi.advanceTimersByTime(50); // T0 + 400
    ackCoin(sock, 'xyz:TSLA');

    expect(recorder.snapshot()).toMatchObject({
      symbols: expectedList,
      connected: true,
      live: true,
      canary: false,
      subscribed: 4,
      quarantined: [],
    });

    await recorder.stop('SIGTERM');

    expect(readGaps()).toEqual([]);
    expect(readUniverse()).toEqual([
      { t: T0, event: 'start', carriedFrom: null },
      { t: T0, event: 'selection', coins: ['BTC', 'ETH'] },
      { t: T0, event: 'universe', symbols: expectedList, added: expectedList, removed: [] },
      { t: T0 + 150, event: 'subscribed', symbols: ['BTC', 'ETH'] },
      { t: T0 + 400, event: 'subscribed', symbols: ['xyz:AAPL', 'xyz:TSLA'] },
    ]);

    const records = readPublishedRows<InstrumentRecord>(INSTRUMENT_STREAM);
    expect(records).toHaveLength(2);
    expect(records[0]).toMatchObject({ t: T0, request: { type: 'metaAndAssetCtxs' }, status: 200 });
    expect(records[1]).toMatchObject({ t: T0, request: { type: 'metaAndAssetCtxs', dex: 'xyz' }, status: 200 });
  });

  it('3. restart reuses selection despite OI change and writes process-start from previous coveredUntil only when complete', async () => {
    const r1 = makeRecorder({
      fetchFn: okFetch(
        [
          { name: 'BTC', oiUsd: 500 },
          { name: 'ETH', oiUsd: 200 },
          { name: 'SOL', oiUsd: 100 },
        ],
        { xyz: ['xyz:TSLA'] }
      ),
      top: 2,
    });
    await r1.recorder.start();
    r1.sockets.last().open();
    await vi.advanceTimersByTimeAsync(1_000);
    ackAllSent(r1.sockets.last());
    await vi.advanceTimersByTimeAsync(4_000);
    r1.sockets.last().message('{"channel":"pong"}');
    const prevCovered = Date.now();
    await vi.advanceTimersByTimeAsync(1_000);
    await r1.recorder.stop('SIGTERM');
    expect(readHeartbeat()?.coveredUntil).toBe(prevCovered);

    // Advance 10 minutes; now SOL has highest OI (9999), BTC/ETH lowest
    await vi.advanceTimersByTimeAsync(10 * 60_000);
    const r2 = makeRecorder({
      fetchFn: okFetch(
        [
          { name: 'SOL', oiUsd: 9999 },
          { name: 'DOGE', oiUsd: 8888 },
          { name: 'BTC', oiUsd: 10 },
          { name: 'ETH', oiUsd: 5 },
        ],
        { xyz: ['xyz:TSLA'] }
      ),
      top: 2,
    });
    await r2.recorder.start();
    const s2 = r2.sockets.last();
    s2.open();
    expect(sentSubCoins(s2)).toEqual(['BTC', 'ETH', 'xyz:TSLA']);

    await vi.advanceTimersByTimeAsync(100);
    ackCoin(s2, 'BTC');
    ackCoin(s2, 'ETH');
    // Not complete yet -> no process-start gap yet, coveredUntil stays prevCovered
    expect(readGaps()).toEqual([]);
    expect(r2.recorder.snapshot().coveredUntil).toBe(prevCovered);

    await vi.advanceTimersByTimeAsync(200);
    const completeAt = Date.now();
    ackCoin(s2, 'xyz:TSLA');
    await r2.recorder.stop('SIGTERM');

    expect(readGaps()).toEqual([
      {
        t: completeAt,
        reason: 'process-start',
        conn: null,
        symbols: null,
        from: prevCovered,
        to: completeAt,
      },
    ]);
    // Only one selection line across both runs
    expect(readUniverse().filter((u) => u.event === 'selection')).toHaveLength(1);
  });

  it('4. stores every frame unchanged, counts trades/lag after open only, and leaks zero wallet addresses anywhere', async () => {
    const addr1 = '0x111122223333444455556666777788889999aaaa';
    const addr2 = '0xbbbbccccddddeeeeffff00001111222233334444';
    const errAddr = '0xdeadbeef1234567890abcdef1234567890abcdef';
    const closeAddr = '0x9999888877776666555544443333222211110000';
    const logs: LogEntry[] = [];
    const { recorder, sockets } = makeRecorder({
      fetchFn: okFetch(['BTC'], { xyz: ['xyz:TSLA'] }),
      top: 1,
      logs,
      rev: 'r1',
    });

    await recorder.start();
    const sock = sockets.last();
    await vi.advanceTimersByTimeAsync(500);
    const openAt = Date.now();
    sock.open();
    ackAllSent(sock);

    const pongFrame = '{"channel":"pong"}';
    const rawGarbage = 'not json';
    // Backlog trade (time < openAt) must NOT enter lag percentiles, while live trades DO
    const backlogTradeFrame = JSON.stringify({
      channel: 'trades',
      data: [
        {
          coin: 'BTC',
          side: 'B',
          px: '90000',
          sz: '0.1',
          time: openAt - 5_000,
          hash: '0x01',
          tid: 1,
          users: [addr1, addr2],
        },
      ],
    });

    await vi.advanceTimersByTimeAsync(1_000);
    const recvLive = Date.now();
    const liveTradeFrame = JSON.stringify({
      channel: 'trades',
      data: [
        {
          coin: 'BTC',
          side: 'A',
          px: '90100',
          sz: '0.2',
          time: recvLive - 10,
          hash: '0x02',
          tid: 2,
          users: [addr1, addr2],
        },
        {
          coin: 'xyz:TSLA',
          side: 'B',
          px: '300',
          sz: '1',
          time: recvLive - 30,
          hash: '0x03',
          tid: 3,
          users: [addr2, addr1],
        },
      ],
    });

    const longErrorText = `Invalid user ${errAddr} ` + 'z'.repeat(250);
    const errorFrame = JSON.stringify({ channel: 'error', data: longErrorText });

    sock.message(pongFrame);
    sock.message(rawGarbage);
    sock.message(backlogTradeFrame);
    sock.message(liveTradeFrame);
    sock.message(errorFrame);

    // Server closes with an address in the close reason
    await vi.advanceTimersByTimeAsync(100);
    sock.serverClose(1008, `banned ${closeAddr}`);

    await vi.advanceTimersByTimeAsync(HEARTBEAT_EVERY_MS - 1_600);
    await untilFs(() => readHeartbeat()?.t === T0 + HEARTBEAT_EVERY_MS);
    const beat = readHeartbeat();
    expect(beat).toMatchObject({
      tradesLastMinute: 3,
      lagMsP50: 10,
      lagMsP99: 30,
      lagMsMax: 30,
    });

    await recorder.stop('SIGTERM');

    const dataRows = readPublishedRows<{ t: number; raw: string }>(DATA_STREAM);
    expect(dataRows.map((r) => r.raw)).toContain(pongFrame);
    expect(dataRows.map((r) => r.raw)).toContain(rawGarbage);
    expect(dataRows.map((r) => r.raw)).toContain(backlogTradeFrame);
    expect(dataRows.map((r) => r.raw)).toContain(liveTradeFrame);
    expect(dataRows.map((r) => r.raw)).toContain(errorFrame);
    // Single-connection row shape has { t, raw } without conn
    expect(Object.keys(dataRows[0]).sort()).toEqual(['raw', 't']);

    // Check privacy: NO address in logs, heartbeat, gaps, or universe
    const allLogs = JSON.stringify(logs);
    const hbRaw = fs.readFileSync(path.join(dir, 'heartbeat.json'), 'utf8');
    const gapsRaw = fs.existsSync(path.join(dir, 'gaps.jsonl')) ? fs.readFileSync(path.join(dir, 'gaps.jsonl'), 'utf8') : '';
    const uniRaw = fs.readFileSync(path.join(dir, 'universe.jsonl'), 'utf8');
    for (const addr of [addr1, addr2, errAddr, closeAddr]) {
      expect(allLogs).not.toContain(addr);
      expect(hbRaw).not.toContain(addr);
      expect(gapsRaw).not.toContain(addr);
      expect(uniRaw).not.toContain(addr);
    }

    // Error log is redacted and cut to 200 chars
    const errLog = logs.find((l) => typeof l.fields.error === 'string' && String(l.fields.error).includes('0x[redacted]'));
    expect(errLog).toBeDefined();
    expect((errLog!.fields.error as string).length).toBe(200);
  });

  it('5. disconnect opens a gap from last frame, held over failed reconnects, closed at completion', async () => {
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(['BTC'], { xyz: ['xyz:TSLA'] }), top: 1 });
    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    ackAllSent(s1);

    await vi.advanceTimersByTimeAsync(2_000);
    s1.message('{"channel":"pong"}');
    const lastFrameAt = Date.now();

    await vi.advanceTimersByTimeAsync(1_000);
    s1.serverClose(1006);

    // Attempt 1 fails immediately
    await vi.advanceTimersByTimeAsync(500);
    expect(sockets.sockets).toHaveLength(2);
    sockets.last().serverClose(1006);

    // Attempt 2 times out connecting (15_000 ms)
    await vi.advanceTimersByTimeAsync(1_000);
    expect(sockets.sockets).toHaveLength(3);
    await vi.advanceTimersByTimeAsync(15_000);

    // Attempt 3 opens and completes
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
        symbols: ['BTC', 'xyz:TSLA'],
        from: lastFrameAt,
        to: ackTime,
      },
    ]);
  });

  it('6. sends ping every 20s and reconnects with stale and subscribe-timeout gap reasons', async () => {
    let stage = 0;
    const { recorder, sockets } = makeRecorder({
      fetchFn: async (_u, init) => {
        const req = JSON.parse(init.body) as { dex?: string };
        if (req.dex === 'xyz') {
          return { status: 200, text: async () => metaCtxBody(stage <= 1 ? ['xyz:TSLA'] : ['xyz:TSLA', 'xyz:NVDA']) };
        }
        stage++;
        return { status: 200, text: async () => metaCtxBody(['BTC']) };
      },
      top: 1,
      refreshEveryMs: 80_000,
    });
    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    ackAllSent(s1);
    const firstFrame = T0;

    await vi.advanceTimersByTimeAsync(PING_EVERY_MS);
    expect(s1.sent.filter((m) => m === PING_MESSAGE)).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(PING_EVERY_MS);
    expect(s1.sent.filter((m) => m === PING_MESSAGE)).toHaveLength(2);

    await vi.advanceTimersByTimeAsync(STALE_AFTER_MS - 2 * PING_EVERY_MS + 5_000);
    expect(s1.closed).toBe(true);

    await vi.advanceTimersByTimeAsync(500);
    const s2 = sockets.last();
    // A closed socket here would mean the backoff has not run out and the step proves nothing.
    expect(s2.closed).toBe(false);
    s2.open();
    await vi.advanceTimersByTimeAsync(50);
    const staleAckAt = Date.now();
    ackAllSent(s2);

    // Advance to refresh at T0 + 80_000 -> xyz:NVDA added and left unacked
    await vi.advanceTimersByTimeAsync(80_000 - (staleAckAt - T0));
    await vi.advanceTimersByTimeAsync(ACK_TIMEOUT_MS);
    expect(s2.closed).toBe(true);

    // This loss backs off longer than the first one did.
    const s3 = await reopen(sockets);
    expect(s3).not.toBe(s2);
    await vi.advanceTimersByTimeAsync(50);
    const timeoutAckAt = Date.now();
    ackCoin(s3, 'BTC');
    expect(sentSubCoins(s3)).toEqual(['BTC', 'xyz:TSLA']);
    ackCoin(s3, 'xyz:TSLA');
    expect(sentSubCoins(s3)).toEqual(['BTC', 'xyz:TSLA', 'xyz:NVDA']);
    ackCoin(s3, 'xyz:NVDA');

    await recorder.stop('SIGTERM');

    expect(readGaps()).toEqual([
      {
        t: staleAckAt,
        reason: 'stale',
        conn: 0,
        symbols: ['BTC', 'xyz:TSLA'],
        from: firstFrame,
        to: staleAckAt,
      },
      {
        t: timeoutAckAt,
        reason: 'subscribe-timeout',
        conn: 0,
        symbols: ['BTC', 'xyz:NVDA', 'xyz:TSLA'],
        from: staleAckAt,
        to: timeoutAckAt,
      },
    ]);
  });

  const threeCoins = () => okFetch(['GOOD1', 'NEAR1', 'BAD', 'GOOD2'], { xyz: ['xyz:TSLA'] });

  /** Opens the socket that follows a loss, after the backoff. */
  async function reopen(sockets: FakeTapeSockets): Promise<ReturnType<FakeTapeSockets['last']>> {
    const before = sockets.sockets.length;
    for (let i = 0; i < 400 && sockets.sockets.length === before; i++) await vi.advanceTimersByTimeAsync(250);
    expect(sockets.sockets.length).toBe(before + 1);
    sockets.last().open();
    return sockets.last();
  }

  it('7. names a refused coin only when it was asked alone, not the neighbour whose answer was lost', async () => {
    const { recorder, sockets } = makeRecorder({ fetchFn: threeCoins(), top: 4 });
    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    // The venue refuses BAD, and the answer for NEAR1, sent just before it, is lost with the socket.
    await vi.advanceTimersByTimeAsync(10);
    ackCoin(s1, 'GOOD1');
    const coverageEnd = Date.now();
    s1.serverClose(1006);
    expect(recorder.snapshot().quarantined).toEqual([]);

    const s2 = await reopen(sockets);
    expect(sentSubCoins(s2)).toEqual(['GOOD1']);
    ackCoin(s2, 'GOOD1');
    expect(sentSubCoins(s2)).toEqual(['GOOD1', 'NEAR1']);
    ackCoin(s2, 'NEAR1');
    expect(sentSubCoins(s2)).toEqual(['GOOD1', 'NEAR1', 'BAD']);
    const refusedAt = Date.now();
    s2.serverClose(1006);
    expect(recorder.snapshot().quarantined).toEqual(['BAD']);

    // The culprit is known, so everything else goes out together again.
    const s3 = await reopen(sockets);
    expect(sentSubCoins(s3)).toEqual(['GOOD1', 'NEAR1', 'GOOD2', 'xyz:TSLA']);
    await vi.advanceTimersByTimeAsync(20);
    const completeAt = Date.now();
    ackAllSent(s3);
    expect(recorder.snapshot()).toMatchObject({ live: true, subscribed: 4, quarantined: ['BAD'] });
    await recorder.stop('SIGTERM');

    const gaps = readGaps();
    expect(gaps.find((g) => g.reason === 'disconnect')).toEqual({
      t: completeAt,
      reason: 'disconnect',
      conn: 0,
      symbols: ['GOOD1', 'NEAR1', 'BAD', 'GOOD2', 'xyz:TSLA'],
      from: coverageEnd,
      to: completeAt,
    });
    expect(gaps.find((g) => g.reason === 'subscribe-refused')).toEqual({
      t: refusedAt,
      reason: 'subscribe-refused',
      conn: 0,
      symbols: ['BAD'],
      from: coverageEnd,
      to: refusedAt,
    });
  });

  it('7b. never names a coin for losses of a socket that answered nothing', async () => {
    const { recorder, sockets } = makeRecorder({ fetchFn: threeCoins(), top: 4 });
    await recorder.start();
    const all = ['GOOD1', 'NEAR1', 'BAD', 'GOOD2', 'xyz:TSLA'];
    sockets.last().open();
    sockets.last().serverClose(1006);
    // One silent loss changes nothing.
    const s2 = await reopen(sockets);
    expect(sentSubCoins(s2)).toEqual(all);
    s2.serverClose(1006);
    // After the second the coins are asked one by one, and a silent loss moves the first to the back.
    for (const expected of ['GOOD1', 'NEAR1', 'BAD']) {
      const sock = await reopen(sockets);
      expect(sentSubCoins(sock)).toEqual([expected]);
      sock.serverClose(1006);
      expect(recorder.snapshot().quarantined).toEqual([]);
    }
    await recorder.stop('SIGTERM');
    expect(readGaps().filter((g) => g.reason === 'subscribe-refused')).toEqual([]);
  });

  it('7c. finds a refused coin that comes first in the list', async () => {
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(['BAD', 'GOOD'], { xyz: ['xyz:TSLA'] }), top: 2 });
    await recorder.start();
    sockets.last().open();
    sockets.last().serverClose(1006);
    (await reopen(sockets)).serverClose(1006);
    const s3 = await reopen(sockets);
    expect(sentSubCoins(s3)).toEqual(['BAD']);
    s3.serverClose(1006);
    const s4 = await reopen(sockets);
    expect(sentSubCoins(s4)).toEqual(['GOOD']);
    // One answer shows the socket works, so the coin lost before is asked next, not after all the rest.
    ackCoin(s4, 'GOOD');
    expect(sentSubCoins(s4)).toEqual(['GOOD', 'BAD']);
    s4.serverClose(1006);
    expect(recorder.snapshot().quarantined).toEqual(['BAD']);
    const s5 = await reopen(sockets);
    expect(sentSubCoins(s5)).toEqual(['GOOD', 'xyz:TSLA']);
    await recorder.stop('SIGTERM');
  });

  it('7d. asks a refused coin alone again, convicts it on that one answer and doubles the wait', async () => {
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(['GOOD', 'BAD'], { xyz: ['xyz:TSLA'] }), top: 2 });
    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    ackCoin(s1, 'GOOD');
    s1.serverClose(1006);
    const s2 = await reopen(sockets);
    ackCoin(s2, 'GOOD');
    s2.serverClose(1006);
    const s3 = await reopen(sockets);
    ackAllSent(s3);
    expect(recorder.snapshot()).toMatchObject({ live: true, quarantined: ['BAD'] });

    const waitForRetry = async (sock: ReturnType<FakeTapeSockets['last']>, limit: number) => {
      const asked = sentSubCoins(sock).filter((c) => c === 'BAD').length;
      const since = Date.now();
      while (Date.now() - since < limit) {
        await vi.advanceTimersByTimeAsync(5_000);
        sock.message('{"channel":"pong"}');
        if (sentSubCoins(sock).filter((c) => c === 'BAD').length > asked) return Date.now() - since;
      }
      return null;
    };
    const first = await waitForRetry(s3, QUARANTINE_MS + 20_000);
    expect(first).toBeGreaterThan(QUARANTINE_MS - 20_000);
    s3.serverClose(1006);
    expect(recorder.snapshot().quarantined).toEqual(['BAD']);

    const s4 = await reopen(sockets);
    expect(sentSubCoins(s4)).toEqual(['GOOD', 'xyz:TSLA']);
    ackAllSent(s4);
    expect(await waitForRetry(s4, QUARANTINE_MS + 20_000)).toBeNull();
    expect(await waitForRetry(s4, QUARANTINE_MS)).not.toBeNull();

    // Accepted at last: the record closes and the wait starts over.
    ackCoin(s4, 'BAD');
    expect(recorder.snapshot()).toMatchObject({ live: true, subscribed: 3, quarantined: [] });
    await recorder.stop('SIGTERM');

    const refused = readGaps().filter((g) => g.reason === 'subscribe-refused');
    expect(refused.length).toBeGreaterThanOrEqual(20);
    for (let i = 1; i < refused.length; i++) expect(refused[i].from).toBe(refused[i - 1].to);
    const subscribed = readUniverse().filter((u) => u.event === 'subscribed' && u.symbols.includes('BAD'));
    expect(subscribed.map((u) => u.t)).toEqual([refused[refused.length - 1].to]);
  });

  it('7g. asks a coin whose wait ran out on its own after a reconnect, and starts the count again once it is accepted', async () => {
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(['GOOD', 'BAD'], { xyz: ['xyz:TSLA'] }), top: 2 });
    await recorder.start();
    /** Keeps the socket alive until `ms` have passed. */
    const live = async (sock: ReturnType<FakeTapeSockets['last']>, ms: number) => {
      for (let left = ms; left > 0; left -= 5_000) {
        await vi.advanceTimersByTimeAsync(Math.min(5_000, left));
        sock.message('{"channel":"pong"}');
      }
    };
    /** From a fresh list, loses sockets until BAD is refused while asked alone. */
    const refuse = async (sock: ReturnType<FakeTapeSockets['last']>) => {
      sock.serverClose(1006);
      const next = await reopen(sockets);
      ackCoin(next, 'GOOD');
      next.serverClose(1006);
      expect(recorder.snapshot().quarantined).toEqual(['BAD']);
    };

    const s1 = sockets.last();
    s1.open();
    ackCoin(s1, 'GOOD');
    await refuse(s1);
    const refusedAt = Date.now();

    // The wait runs out while the socket is down: the next one asks it after the others, alone.
    const s3 = await reopen(sockets);
    ackAllSent(s3);
    await live(s3, QUARANTINE_MS - (Date.now() - refusedAt) - 200);
    s3.serverClose(1006);
    const s4 = await reopen(sockets);
    expect(sentSubCoins(s4)).toEqual(['GOOD', 'xyz:TSLA']);
    ackAllSent(s4);
    expect(sentSubCoins(s4)).toEqual(['GOOD', 'xyz:TSLA', 'BAD']);
    ackCoin(s4, 'BAD');

    // Accepted, then refused again later: the wait is the first one, not a doubled one.
    s4.serverClose(1006);
    const s5 = await reopen(sockets);
    expect(sentSubCoins(s5)).toEqual(['GOOD', 'BAD', 'xyz:TSLA']);
    ackCoin(s5, 'GOOD');
    await refuse(s5);
    const s7 = await reopen(sockets);
    ackAllSent(s7);
    expect(sentSubCoins(s7)).not.toContain('BAD');
    await live(s7, QUARANTINE_MS);
    expect(sentSubCoins(s7)).toContain('BAD');
    await recorder.stop('SIGTERM');
  });

  it('7h. vouches for nothing past a loss that came before the first completion', async () => {
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(['BTC', 'ETH'], { xyz: ['xyz:TSLA'] }), top: 2 });
    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    ackCoin(s1, 'BTC');
    await vi.advanceTimersByTimeAsync(1_000);
    s1.message('{"channel":"pong"}');
    const lastFrame = Date.now();
    s1.serverClose(1006);
    const s2 = await reopen(sockets);
    await vi.advanceTimersByTimeAsync(2_000);
    s2.message('{"channel":"pong"}');
    expect(recorder.snapshot().coveredUntil).toBe(lastFrame);
    await recorder.stop('SIGTERM');
    expect(readHeartbeat()?.coveredUntil).toBe(lastFrame);
  });

  it('7e. counts the ack limit from the last answer, and a coin left unanswered alone is the one named', async () => {
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(['A', 'B', 'C'], { xyz: ['xyz:TSLA'] }), top: 3 });
    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    for (const coin of ['A', 'B', 'C']) {
      await vi.advanceTimersByTimeAsync(ACK_TIMEOUT_MS - 2_000);
      ackCoin(s1, coin);
    }
    expect(s1.closed).toBe(false);
    await vi.advanceTimersByTimeAsync(ACK_TIMEOUT_MS);
    expect(s1.closed).toBe(true);
    const s2 = await reopen(sockets);
    expect(sentSubCoins(s2)).toEqual(['A', 'B', 'C']);
    ackAllSent(s2);
    expect(sentSubCoins(s2)).toEqual(['A', 'B', 'C', 'xyz:TSLA']);
    await vi.advanceTimersByTimeAsync(ACK_TIMEOUT_MS);
    expect(recorder.snapshot().quarantined).toEqual(['xyz:TSLA']);
    await recorder.stop('SIGTERM');
  });

  it('7f. does not search for a refused coin after a stale loss, and a refresh can remove a suspect', async () => {
    let dexCalls = 0;
    const { recorder, sockets } = makeRecorder({
      fetchFn: async (_u, init) => {
        const req = JSON.parse(init.body) as { dex?: string };
        if (req.dex === undefined) return { status: 200, text: async () => metaCtxBody(['BTC']) };
        dexCalls++;
        return { status: 200, text: async () => metaCtxBody(dexCalls === 1 ? ['xyz:GOOD'] : ['xyz:BAD', 'xyz:GOOD']) };
      },
      top: 1,
      refreshEveryMs: 48_000,
    });
    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    ackAllSent(s1);
    await vi.advanceTimersByTimeAsync(55_000);
    expect(s1.closed).toBe(true);
    const s2 = await reopen(sockets);
    expect(sentSubCoins(s2)).toEqual(['BTC', 'xyz:BAD', 'xyz:GOOD']);
    await recorder.stop('SIGTERM');
  });

  it('8. refresh: new dex coin subscribed live, two-refresh removal, failed/shrunken refresh keeps list, shrunk start retries early', async () => {
    let stage = 0;
    const { recorder, sockets, logs } = makeRecorder({
      fetchFn: async (_u, init) => {
        const req = JSON.parse(init.body) as { dex?: string };
        if (req.dex === undefined) {
          return { status: 200, text: async () => metaCtxBody(['BTC']) };
        }
        stage++;
        if (stage === 1) return { status: 200, text: async () => metaCtxBody(['xyz:A', 'xyz:B', 'xyz:C', 'xyz:D']) };
        // Refresh 1: xyz:E added, xyz:D missing once -> xyz:D held, xyz:E subscribed
        if (stage === 2) return { status: 200, text: async () => metaCtxBody(['xyz:A', 'xyz:B', 'xyz:C', 'xyz:E']) };
        // Refresh 2 (confirm delay): xyz:D still missing -> xyz:D unsubscribed and removed!
        if (stage === 3) return { status: 200, text: async () => metaCtxBody(['xyz:A', 'xyz:B', 'xyz:C', 'xyz:E']) };
        // Refresh 3: shrunken (< MIN_KEPT_SHARE of 4) -> rejected!
        if (stage === 4) return { status: 200, text: async () => metaCtxBody(['xyz:A']) };
        // Refresh 4 (after REFRESH_RETRY_MS): 500 error -> rejected!
        if (stage === 5) return { status: 500, text: async () => 'err' };
        // Refresh 5 (after REFRESH_RETRY_MS): xyz:C dropped once, then returns on Refresh 6
        if (stage === 6) return { status: 200, text: async () => metaCtxBody(['xyz:A', 'xyz:B', 'xyz:E']) };
        return { status: 200, text: async () => metaCtxBody(['xyz:A', 'xyz:B', 'xyz:C', 'xyz:E']) };
      },
      top: 1,
      refreshEveryMs: 600_000,
    });

    await recorder.start();
    const sock = sockets.last();
    sock.open();
    ackAllSent(sock);

    const keepAliveUntil = async (ms: number) => {
      let left = ms;
      while (left > 0) {
        const step = Math.min(20_000, left);
        await vi.advanceTimersByTimeAsync(step);
        left -= step;
        if (left > 0 && sock.closed === false) sock.message('{"channel":"pong"}');
      }
    };

    const beforeAddIdx = sock.sent.length;
    await keepAliveUntil(600_000);
    expect(stage).toBe(2);
    expect(sentSubCoins(sock, beforeAddIdx)).toEqual(['xyz:E']);
    expect(sentUnsubCoins(sock, beforeAddIdx)).toEqual([]);
    ackCoin(sock, 'xyz:E');

    // Second refresh runs early after REFRESH_RETRY_MS (5 min)
    const beforeRemoveIdx = sock.sent.length;
    await keepAliveUntil(REFRESH_RETRY_MS);
    const removeAt = Date.now();
    expect(stage).toBe(3);
    expect(sentUnsubCoins(sock, beforeRemoveIdx)).toEqual(['xyz:D']);

    // Regular refresh (600_000) returns shrunken list -> rejected, keeps list
    await keepAliveUntil(600_000);
    expect(stage).toBe(4);
    expect(logs.some((l) => l.event === 'universe-rejected')).toBe(true);
    expect(recorder.snapshot().symbols).toEqual(['BTC', 'xyz:A', 'xyz:B', 'xyz:C', 'xyz:E']);

    // Retry after REFRESH_RETRY_MS returns 500 -> rejected, keeps list
    await keepAliveUntil(REFRESH_RETRY_MS);
    expect(stage).toBe(5);
    expect(logs.some((l) => l.event === 'universe-failed')).toBe(true);

    // Retry after REFRESH_RETRY_MS drops xyz:C once (held), then 5 min later returns it
    await keepAliveUntil(REFRESH_RETRY_MS);
    expect(stage).toBe(6);
    expect(sentUnsubCoins(sock, beforeRemoveIdx)).toEqual(['xyz:D']);

    await keepAliveUntil(REFRESH_RETRY_MS);
    expect(stage).toBe(7);
    expect(sentUnsubCoins(sock, beforeRemoveIdx)).toEqual(['xyz:D']);

    await recorder.stop('SIGTERM');

    const removedGaps = readGaps().filter((g) => g.reason === 'symbol-removed');
    expect(removedGaps).toHaveLength(1);
    expect(removedGaps[0]).toMatchObject({ reason: 'symbol-removed', conn: 0, symbols: ['xyz:D'], to: removeAt });

    // Start list smaller than previous heartbeat triggers early second refresh at REFRESH_RETRY_MS
    let restartStage = 0;
    const r2 = makeRecorder({
      fetchFn: async (_u, init) => {
        const req = JSON.parse(init.body) as { dex?: string };
        if (req.dex === 'xyz') {
          restartStage++;
          return { status: 200, text: async () => metaCtxBody(['xyz:A', 'xyz:B', 'xyz:C']) };
        }
        return { status: 200, text: async () => metaCtxBody(['BTC']) };
      },
      top: 1,
    });
    await r2.recorder.start();
    r2.sockets.last().open();
    ackAllSent(r2.sockets.last());
    for (let elapsed = 0; elapsed < REFRESH_RETRY_MS; elapsed += 20_000) {
      await vi.advanceTimersByTimeAsync(20_000);
      r2.sockets.last().message('{"channel":"pong"}');
    }
    expect(restartStage).toBe(2);
    await r2.recorder.stop('SIGTERM');
    expect(MIN_KEPT_SHARE).toBe(0.5);
  });

  it('9. crash then restart uses minute heartbeat coveredUntil; stop during startup keeps previous coverage', async () => {
    // Part A: crash without stop
    const r1 = makeRecorder({ fetchFn: okFetch(['BTC'], { xyz: ['xyz:TSLA'] }), top: 1 });
    await r1.recorder.start();
    r1.sockets.last().open();
    await vi.advanceTimersByTimeAsync(500);
    ackAllSent(r1.sockets.last());
    await vi.advanceTimersByTimeAsync(19_500);
    const lastFrame = Date.now();
    r1.sockets.last().message('{"channel":"pong"}');

    await vi.advanceTimersByTimeAsync(HEARTBEAT_EVERY_MS - 20_000);
    await untilFs(() => readHeartbeat()?.t === T0 + HEARTBEAT_EVERY_MS);
    expect(readHeartbeat()?.stopped).toBe(false);
    expect(readHeartbeat()?.coveredUntil).toBe(lastFrame);

    const crashDir = fs.mkdtempSync(path.join(os.tmpdir(), 'hl-crash-'));
    try {
      fs.cpSync(dir, crashDir, { recursive: true });
      await r1.recorder.stop('SIGKILL-cleanup');

      await vi.advanceTimersByTimeAsync(5 * 60_000);
      const r2 = makeRecorder({ baseDir: crashDir, fetchFn: okFetch(['BTC'], { xyz: ['xyz:TSLA'] }), top: 1 });
      await r2.recorder.start();
      r2.sockets.last().open();
      await vi.advanceTimersByTimeAsync(200);
      const completeAt = Date.now();
      ackAllSent(r2.sockets.last());
      await r2.recorder.stop('SIGTERM');

      expect(readGaps(crashDir).filter((g) => g.reason === 'process-start')).toEqual([
        { t: completeAt, reason: 'process-start', conn: null, symbols: null, from: lastFrame, to: completeAt },
      ]);
    } finally {
      fs.rmSync(crashDir, { recursive: true, force: true });
    }

    // Part B: stop during initial fetch keeps previous heartbeat coverage
    const dirB = fs.mkdtempSync(path.join(os.tmpdir(), 'hl-stop-fetch-'));
    try {
      const prevBeat = { t: T0 - 10_000, coveredUntil: T0 - 12_000, universeAt: T0 - 60_000, symbols: ['BTC', 'xyz:TSLA'] };
      fs.writeFileSync(path.join(dirB, 'heartbeat.json'), JSON.stringify(prevBeat));
      let fetching = false;
      const rB = makeRecorder({
        baseDir: dirB,
        fetchFn: () => {
          fetching = true;
          return new Promise(() => undefined);
        },
      });
      void rB.recorder.start();
      await untilFs(() => fetching, dirB);
      await rB.recorder.stop('SIGTERM');
      expect(readHeartbeat(dirB)).toMatchObject({
        stopped: true,
        coveredUntil: prevBeat.coveredUntil,
        universeAt: prevBeat.universeAt,
        symbols: prevBeat.symbols,
      });
    } finally {
      fs.rmSync(dirB, { recursive: true, force: true });
    }

    // Part C: stop before heartbeat read leaves heartbeat untouched
    const dirC = fs.mkdtempSync(path.join(os.tmpdir(), 'hl-stop-early-'));
    try {
      const rawPrev = JSON.stringify({ t: T0 - 10_000, coveredUntil: T0 - 12_000, symbols: ['BTC'] });
      fs.writeFileSync(path.join(dirC, 'heartbeat.json'), rawPrev);
      const rC = makeRecorder({ baseDir: dirC });
      const started = rC.recorder.start();
      await rC.recorder.stop('SIGTERM');
      await started;
      expect(fs.readFileSync(path.join(dirC, 'heartbeat.json'), 'utf8')).toBe(rawPrev);
      expect(rC.sockets.sockets).toHaveLength(0);
    } finally {
      fs.rmSync(dirC, { recursive: true, force: true });
    }
  });

  it('10. retries lost gap line, writes clock-step gap, and holds coveredUntil on disk floor', async () => {
    // Part A: lost gap line retried every minute
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(['BTC'], { xyz: ['xyz:TSLA'] }), top: 1 });
    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    ackAllSent(s1);

    fs.mkdirSync(path.join(dir, 'gaps.jsonl'));
    await vi.advanceTimersByTimeAsync(1_000);
    s1.message('{"channel":"pong"}');
    const lastFrame = Date.now();
    s1.serverClose(1006);

    await vi.advanceTimersByTimeAsync(500);
    const s2 = sockets.last();
    // A closed socket here would mean the backoff has not run out and the step proves nothing.
    expect(s2.closed).toBe(false);
    s2.open();
    ackAllSent(s2);
    await untilFs(() => recorder.snapshot().coveredUntil === lastFrame);

    await vi.advanceTimersByTimeAsync(20_000);
    s2.message('{"channel":"pong"}');
    expect(recorder.snapshot().coveredUntil).toBe(lastFrame);

    fs.rmdirSync(path.join(dir, 'gaps.jsonl'));
    for (let i = 0; i < 3; i++) {
      await vi.advanceTimersByTimeAsync(20_000);
      s2.message('{"channel":"pong"}');
    }
    await untilFs(() => readGaps().length === 1 && recorder.snapshot().coveredUntil === Date.now());
    await recorder.stop('SIGTERM');
    expect(readHeartbeat()?.coveredUntil).toBeGreaterThan(lastFrame);

    // Part B: clock-step gap
    const dirClock = fs.mkdtempSync(path.join(os.tmpdir(), 'hl-clock-'));
    try {
      let skew = 0;
      const rClock = makeRecorder({
        baseDir: dirClock,
        fetchFn: okFetch(['BTC'], { xyz: ['xyz:TSLA'] }),
        top: 1,
        monotonic: () => Date.now() - skew,
      });
      await rClock.recorder.start();
      rClock.sockets.last().open();
      ackAllSent(rClock.sockets.last());
      await vi.advanceTimersByTimeAsync(10_000);
      const before = Date.now();
      vi.setSystemTime(before - 300_000);
      skew -= 300_000;
      await vi.advanceTimersByTimeAsync(TICK_MS);
      const after = Date.now();
      await vi.advanceTimersByTimeAsync(TICK_MS);
      await rClock.recorder.stop('SIGTERM');
      expect(readGaps(dirClock).filter((g) => g.reason === 'clock-step')).toEqual([
        { t: after, reason: 'clock-step', conn: null, symbols: null, from: after - STALE_AFTER_MS, to: before },
      ]);
      expect(CLOCK_STEP_MS).toBe(1_000);
    } finally {
      fs.rmSync(dirClock, { recursive: true, force: true });
    }

    // Part C: disk floor holds coverage and records disk-floor gap
    const dirDisk = fs.mkdtempSync(path.join(os.tmpdir(), 'hl-disk-'));
    try {
      let free = 2_000;
      const rDisk = makeRecorder({
        baseDir: dirDisk,
        fetchFn: okFetch(['BTC'], { xyz: ['xyz:TSLA'] }),
        top: 1,
        minFreeBytes: 1_000,
        statfs: async () => ({ bavail: free, bsize: 1 }),
      });
      await rDisk.recorder.start();
      const sock = rDisk.sockets.last();
      sock.open();
      ackAllSent(sock);

      const pongFor = async (ms: number) => {
        for (let elapsed = 0; elapsed < ms; elapsed += 20_000) {
          await vi.advanceTimersByTimeAsync(20_000);
          sock.message('{"channel":"pong"}');
        }
      };

      free = 500;
      await pongFor(60_000);
      await untilFs(() => rDisk.recorder.snapshot().diskFloor, dirDisk);
      const frozen = rDisk.recorder.snapshot().coveredUntil as number;
      await pongFor(40_000);
      expect(rDisk.recorder.snapshot().coveredUntil).toBe(frozen);

      free = 2_000;
      await pongFor(60_000);
      await untilFs(() => !rDisk.recorder.snapshot().diskFloor, dirDisk);
      await pongFor(20_000);
      expect(rDisk.recorder.snapshot().coveredUntil).toBe(Date.now());
      await rDisk.recorder.stop('SIGTERM');

      const floorGaps = readGaps(dirDisk).filter((g) => g.reason === 'disk-floor');
      expect(floorGaps).toHaveLength(1);
      expect(floorGaps[0]).toMatchObject({ conn: null, symbols: null });
    } finally {
      fs.rmSync(dirDisk, { recursive: true, force: true });
    }
  });

  it('11. parseArgs accepts valid flags and rejects every invalid case', () => {
    expect(parseArgs(['--out', '/tmp/data'])).toEqual({
      out: '/tmp/data',
      top: DEFAULT_TOP,
      dexes: DEFAULT_DEXES,
      coins: null,
      refreshHours: DEFAULT_REFRESH_HOURS,
      minFreeGb: DEFAULT_MIN_FREE_GB,
    });
    expect(
      parseArgs([
        '--out',
        '/tmp/data',
        '--top',
        '200',
        '--dexes',
        'xyz,abc1',
        '--coins',
        'BTC,xyz:TSLA,@107,kPEPE_1.2-x',
        '--refresh-hours',
        '24',
        '--min-free-gb',
        '1000',
      ])
    ).toEqual({
      out: '/tmp/data',
      top: 200,
      dexes: ['xyz', 'abc1'],
      coins: ['BTC', 'xyz:TSLA', '@107', 'kPEPE_1.2-x'],
      refreshHours: 24,
      minFreeGb: 1000,
    });
    expect(parseArgs(['--out', '/tmp/data', '--top', '1', '--refresh-hours', '1', '--min-free-gb', '0'])).toMatchObject({
      top: 1,
      refreshHours: 1,
      minFreeGb: 0,
    });

    const invalidCases: string[][] = [
      [],
      ['--top', '10'],
      ['--out'],
      ['--out', ''],
      ['--out', '   '],
      ['--out', '--top', '10'],
      ['--out', '/tmp/data', '--unknown', '1'],
      ['out', '/tmp/data'],
      ['-o', '/tmp/data'],
      ['--out', '/tmp/data', 'extra'],
      ['--out', '/tmp/data', '--top'],
      ['--out', '/tmp/data', '--top', '0'],
      ['--out', '/tmp/data', '--top', '201'],
      ['--out', '/tmp/data', '--top', '1.5'],
      ['--out', '/tmp/data', '--top', '-1'],
      ['--out', '/tmp/data', '--top', 'abc'],
      ['--out', '/tmp/data', '--dexes'],
      ['--out', '/tmp/data', '--dexes', ''],
      ['--out', '/tmp/data', '--dexes', 'xyz,'],
      ['--out', '/tmp/data', '--dexes', ',xyz'],
      ['--out', '/tmp/data', '--dexes', 'XYZ'],
      ['--out', '/tmp/data', '--dexes', 'a_b'],
      ['--out', '/tmp/data', '--dexes', 'abcdefghijklm'],
      ['--out', '/tmp/data', '--dexes', 'xyz,xyz'],
      ['--out', '/tmp/data', '--coins'],
      ['--out', '/tmp/data', '--coins', ''],
      ['--out', '/tmp/data', '--coins', 'BTC,'],
      ['--out', '/tmp/data', '--coins', ',BTC'],
      ['--out', '/tmp/data', '--coins', 'BTC/USDC'],
      ['--out', '/tmp/data', '--coins', 'BTC ETH'],
      ['--out', '/tmp/data', '--coins', 'A'.repeat(33)],
      ['--out', '/tmp/data', '--coins', 'BTC,BTC'],
      ['--out', '/tmp/data', '--refresh-hours'],
      ['--out', '/tmp/data', '--refresh-hours', '0'],
      ['--out', '/tmp/data', '--refresh-hours', '25'],
      ['--out', '/tmp/data', '--refresh-hours', '1.5'],
      ['--out', '/tmp/data', '--min-free-gb'],
      ['--out', '/tmp/data', '--min-free-gb', '-1'],
      ['--out', '/tmp/data', '--min-free-gb', '1001'],
      ['--out', '/tmp/data', '--min-free-gb', '1.5'],
    ];

    for (const argv of invalidCases) {
      expect(() => parseArgs(argv), `expected throw for ${JSON.stringify(argv)}`).toThrow();
    }
    expect(RECORDER_DIR).toBe('hyperliquid-trades');
    expect(START_RETRY_MS).toBe(30_000);
  });

  it('12. --coins picks live specified coins without writing selection, and multiple dexes sort together', async () => {
    const { recorder, sockets } = makeRecorder({
      fetchFn: okFetch(
        [
          { name: 'BTC', oiUsd: 10 },
          { name: 'ETH', oiUsd: 500 },
          { name: 'DEAD', oiUsd: 999, delisted: true },
        ],
        {
          xyz: ['xyz:TSLA', 'xyz:AAPL'],
          abc: ['abc:NVDA', { name: 'abc:OLD', delisted: true }],
        }
      ),
      dexes: ['xyz', 'abc'],
      coins: ['ETH', 'DEAD', 'BTC', 'NOPE'],
    });

    await recorder.start();
    const sock = sockets.last();
    sock.open();
    // Explicit coins in CLI order (live only), then sorted dex coins across both dexes
    expect(sentSubCoins(sock)).toEqual(['ETH', 'BTC', 'abc:NVDA', 'xyz:AAPL', 'xyz:TSLA']);
    ackAllSent(sock);
    await recorder.stop('SIGTERM');

    expect(readUniverse().some((u) => u.event === 'selection')).toBe(false);
  });

  it('13. initial fetch failure: falls back with previous heartbeat, retries 30s without it, stop cancels retry', async () => {
    // Part A: previous heartbeat exists -> starts with previous list and retries in 5m
    const prevBeat: HyperliquidHeartbeat = {
      t: T0 - 10_000,
      rev: null,
      startedAt: T0 - 60_000,
      coveredUntil: T0 - 12_000,
      universeAt: T0 - 60_000,
      symbols: ['BTC', 'xyz:AAPL'],
      connected: true,
      live: true,
      canary: false,
      subscribed: 2,
      quarantined: [],
      framesLastMinute: 0,
      tradesLastMinute: 0,
      lagMsP50: null,
      lagMsP99: null,
      lagMsMax: null,
      rowsRefused: 0,
      linesRefused: 0,
      heartbeatsRefused: 0,
      linesWaiting: 0,
      diskFloor: false,
      freeGb: null,
      stopped: true,
    };
    fs.writeFileSync(path.join(dir, 'heartbeat.json'), JSON.stringify(prevBeat));
    fs.writeFileSync(path.join(dir, 'universe.jsonl'), `${JSON.stringify({ t: T0 - 60_000, event: 'selection', coins: ['BTC'] })}\n`);

    let call = 0;
    const rA = makeRecorder({
      fetchFn: async (_u, init) => {
        const req = JSON.parse(init.body) as { dex?: string };
        if (req.dex === undefined) call++;
        if (call === 1) return { status: 503, text: async () => 'unavailable' };
        return req.dex ? { status: 200, text: async () => metaCtxBody(['xyz:AAPL', 'xyz:TSLA']) } : { status: 200, text: async () => metaCtxBody(['BTC']) };
      },
    });
    await rA.recorder.start();
    const sA = rA.sockets.last();
    sA.open();
    expect(sentSubCoins(sA)).toEqual(['BTC', 'xyz:AAPL']);
    ackAllSent(sA);

    await vi.advanceTimersByTimeAsync(REFRESH_RETRY_MS - 1_000);
    expect(call).toBe(1);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(call).toBe(2);
    expect(rA.recorder.snapshot().symbols).toEqual(['BTC', 'xyz:AAPL', 'xyz:TSLA']);
    await rA.recorder.stop('SIGTERM');
    expect(readPublishedRows<InstrumentRecord>(INSTRUMENT_STREAM).map((r) => r.status)).toEqual([503, 200, 200]);

    // Part B: no previous list -> retries after START_RETRY_MS, and stop during retry cancels it
    const dirB = fs.mkdtempSync(path.join(os.tmpdir(), 'hl-start-retry-'));
    try {
      let callsB = 0;
      const rB = makeRecorder({
        baseDir: dirB,
        fetchFn: async (_u, init) => {
          const req = JSON.parse(init.body) as { dex?: string };
          if (req.dex === undefined) callsB++;
          if (callsB === 1) throw new Error('offline');
          return req.dex ? { status: 200, text: async () => metaCtxBody(['xyz:TSLA']) } : { status: 200, text: async () => metaCtxBody(['BTC']) };
        },
      });
      let resolved = false;
      const startP = rB.recorder.start().then(() => {
        resolved = true;
      });
      await untilFs(() => rB.logs.some((l) => l.event === 'universe-failed'), dirB);
      expect(resolved).toBe(false);
      expect(rB.sockets.sockets).toHaveLength(0);
      await vi.advanceTimersByTimeAsync(START_RETRY_MS);
      await startP;
      expect(resolved).toBe(true);
      expect(rB.sockets.sockets).toHaveLength(1);
      await rB.recorder.stop('SIGTERM');
    } finally {
      fs.rmSync(dirB, { recursive: true, force: true });
    }
  });

  it('14. unreadable heartbeat falls back to last start line, stop before completion keeps coverage, and crashed file recovers', async () => {
    // Part A: unreadable heartbeat falls back to start line ignoring trailing torn line
    fs.writeFileSync(path.join(dir, 'heartbeat.json'), '');
    fs.writeFileSync(
      path.join(dir, 'universe.jsonl'),
      `${JSON.stringify({ t: T0 - 900_000, event: 'start', carriedFrom: null })}\n` +
        `${JSON.stringify({ t: T0 - 300_000, event: 'start', carriedFrom: T0 - 500_000 })}\n{"t":`
    );
    const rA = makeRecorder({ fetchFn: okFetch(['BTC'], { xyz: ['xyz:TSLA'] }), top: 1 });
    await rA.recorder.start();
    rA.sockets.last().open();
    ackAllSent(rA.sockets.last());
    await rA.recorder.stop('SIGTERM');
    expect(readGaps()).toMatchObject([{ reason: 'process-start', from: T0 - 500_000, to: T0 }]);

    // Part B: stop before completion preserves carried coveredUntil
    const dirB = fs.mkdtempSync(path.join(os.tmpdir(), 'hl-incomplete-stop-'));
    try {
      fs.writeFileSync(
        path.join(dirB, 'heartbeat.json'),
        JSON.stringify({ t: T0 - 1_000, startedAt: T0 - 100_000, coveredUntil: null, symbols: ['BTC'] })
      );
      const rB = makeRecorder({ baseDir: dirB, fetchFn: okFetch(['BTC'], { xyz: ['xyz:TSLA'] }), top: 1 });
      await rB.recorder.start();
      rB.sockets.last().open();
      // Never ack
      await vi.advanceTimersByTimeAsync(2_000);
      await rB.recorder.stop('SIGTERM');
      await rB.recorder.stop('SIGINT');
      expect(readHeartbeat(dirB)).toMatchObject({ stopped: true, coveredUntil: T0 - 100_000 });
    } finally {
      fs.rmSync(dirB, { recursive: true, force: true });
    }

    // Part C: stop during recovery of a crashed .tmp file still writes crashed-file gap
    const dirC = fs.mkdtempSync(path.join(os.tmpdir(), 'hl-recover-stop-'));
    try {
      fs.mkdirSync(path.join(dirC, '2026-11-11'));
      fs.writeFileSync(path.join(dirC, '2026-11-11', `${DATA_STREAM}-11.jsonl.gz.1.1.tmp`), 'cut off');
      const rC = makeRecorder({ baseDir: dirC });
      const started = rC.recorder.start();
      await rC.recorder.stop('SIGTERM');
      await started;
      expect(readGaps(dirC)).toMatchObject([{ reason: 'crashed-file', stream: DATA_STREAM }]);
      expect(fs.readdirSync(path.join(dirC, '2026-11-11'))).toEqual([expect.stringContaining('.crashed-')]);
    } finally {
      fs.rmSync(dirC, { recursive: true, force: true });
    }
  });

  it('15. heartbeat log omits symbols, counts frames/trades/lag percentiles, resets counters, and handles publish failure + clock normalization', async () => {
    const logs: LogEntry[] = [];
    const { recorder, sockets } = makeRecorder({ fetchFn: okFetch(['BTC'], { xyz: ['xyz:TSLA'] }), top: 1, logs, rev: 'rev42' });
    await recorder.start();
    const s1 = sockets.last();
    s1.open();
    ackAllSent(s1);

    await vi.advanceTimersByTimeAsync(1_000);
    const recv = Date.now();
    const trades = Array.from({ length: 10 }, (_, i) => ({
      coin: 'BTC',
      side: 'B',
      px: '100',
      sz: '1',
      time: recv - (i + 1) * 10,
      hash: `0x0${i}`,
      tid: i + 1,
      users: ['0xaaaa111122223333', '0xbbbb444455556666'],
    }));
    s1.message({ channel: 'trades', data: trades });

    await vi.advanceTimersByTimeAsync(HEARTBEAT_EVERY_MS - 1_000);
    const hbLog = logs.find((l) => l.event === 'heartbeat');
    expect(hbLog?.fields).toMatchObject({
      rev: 'rev42',
      symbolCount: 2,
      framesLastMinute: 3, // 2 subscriptionResponse + 1 trades frame
      tradesLastMinute: 10,
      lagMsP50: 50,
      lagMsP99: 100,
      lagMsMax: 100,
    });
    expect(hbLog?.fields).not.toHaveProperty('symbols');

    // Backward clock step during disconnect normalizes from <= to
    await vi.advanceTimersByTimeAsync(10_000);
    s1.message('{"channel":"pong"}');
    s1.serverClose(1006);
    await vi.advanceTimersByTimeAsync(500);
    vi.setSystemTime(T0 + HEARTBEAT_EVERY_MS + 4_000);
    const s2 = sockets.last();
    s2.open();
    ackAllSent(s2);

    await untilFs(() => fs.readdirSync(path.join(dir, '2026-11-11')).some((n) => n.startsWith(`${DATA_STREAM}-`)));
    fs.mkdirSync(path.join(dir, 'gaps.jsonl'));
    fs.chmodSync(path.join(dir, '2026-11-11'), 0o500);
    try {
      await recorder.stop('SIGTERM');
    } finally {
      fs.chmodSync(path.join(dir, '2026-11-11'), 0o700);
    }
    // First frame was at T0 (inside the file whose publish failed), so final coveredUntil is clamped to T0
    expect(readHeartbeat()).toMatchObject({ stopped: true, coveredUntil: T0 });
  });

  it('16. holds coverage on a lost universe line, and opens a gap on a partial confirm loss', async () => {
    // Part B: universe.jsonl failure holds coveredUntil even across subsequent minutes
    const dirB = fs.mkdtempSync(path.join(os.tmpdir(), 'hl-unilost-'));
    try {
      const tB = Date.now();
      const rB = makeRecorder({ baseDir: dirB, fetchFn: okFetch(['BTC', 'ETH'], { xyz: ['xyz:TSLA'] }), top: 2 });
      await rB.recorder.start();
      const b1 = rB.sockets.last();
      b1.open();
      await vi.advanceTimersByTimeAsync(500);
      ackCoin(b1, 'BTC');
      // Wait for start/selection/universe to hit disk, then replace universe.jsonl with a dir so subscribed fails
      await untilFs(() => readUniverse(dirB).some((u) => u.event === 'universe'), dirB);
      fs.unlinkSync(path.join(dirB, 'universe.jsonl'));
      fs.mkdirSync(path.join(dirB, 'universe.jsonl'));

      await vi.advanceTimersByTimeAsync(500);
      ackCoin(b1, 'ETH');
      ackCoin(b1, 'xyz:TSLA');
      for (let i = 0; i < 3; i++) {
        await vi.advanceTimersByTimeAsync(20_000);
        b1.message('{"channel":"pong"}');
      }
      await untilFs(() => (readHeartbeat(dirB)?.t ?? 0) >= tB + HEARTBEAT_EVERY_MS, dirB);
      expect(readHeartbeat(dirB)?.coveredUntil).toBe(tB + 500);
      await rB.recorder.stop('SIGTERM');
    } finally {
      fs.rmSync(dirB, { recursive: true, force: true });
    }

    // Part C: loss after partial confirmation opens gap from last frame; loss with zero confirms does not
    const dirC = fs.mkdtempSync(path.join(os.tmpdir(), 'hl-partial-'));
    try {
      const tC = Date.now();
      const rC = makeRecorder({ baseDir: dirC, fetchFn: okFetch(['BTC', 'ETH'], { xyz: ['xyz:TSLA'] }), top: 2 });
      await rC.recorder.start();
      const c1 = rC.sockets.last();
      c1.open();
      // Zero confirms -> disconnect opens NO gap
      await vi.advanceTimersByTimeAsync(100);
      c1.serverClose(1006);

      await vi.advanceTimersByTimeAsync(500);
      const c2 = rC.sockets.last();
      // A closed socket here would mean the backoff has not run out and the step proves nothing.
      expect(c2.closed).toBe(false);
      c2.open();
      ackCoin(c2, 'BTC'); // partial confirm!
      await vi.advanceTimersByTimeAsync(400);
      const lastFrame = Date.now();
      c2.message('{"channel":"pong"}');
      await vi.advanceTimersByTimeAsync(100);
      c2.serverClose(1006);

      await vi.advanceTimersByTimeAsync(1_000);
      const c3 = rC.sockets.last();
      // A closed socket here would mean the backoff has not run out and the step proves nothing.
      expect(c3.closed).toBe(false);
      c3.open();
      await vi.advanceTimersByTimeAsync(50);
      const completeAt = Date.now();
      ackAllSent(c3);
      await rC.recorder.stop('SIGTERM');

      expect(readGaps(dirC)).toEqual([
        {
          t: completeAt,
          reason: 'disconnect',
          conn: 0,
          symbols: ['BTC', 'ETH', 'xyz:TSLA'],
          from: lastFrame,
          to: completeAt,
        },
      ]);
      expect(completeAt).toBe(tC + 2_150);
    } finally {
      fs.rmSync(dirC, { recursive: true, force: true });
    }
  });
});

describe('HyperliquidTradesRecorder one writer per folder', { timeout: 30_000 }, () => {
  it('M1. a second recorder on a folder with a live recorder is refused before it touches any file', async () => {
    const first = makeRecorder({ identity: { host: 'container-a', pid: 7 } });
    await first.recorder.start();
    const sock = first.sockets.last();
    sock.open();
    ackAllSent(sock);
    sock.message({ channel: 'trades', data: [{ coin: 'BTC', px: '1', sz: '1', time: Date.now(), tid: 1 }] });
    await untilFs(() => readHeartbeat()?.subscribed === 5 && fs.existsSync(path.join(dir, '2026-11-11')));
    await untilFs(() => fs.readdirSync(path.join(dir, '2026-11-11')).some((n) => n.startsWith(`${DATA_STREAM}-12`) && n.endsWith('.tmp')));
    const before = fs.readdirSync(path.join(dir, '2026-11-11')).sort();
    const universeBefore = fs.readFileSync(path.join(dir, 'universe.jsonl'), 'utf8');
    const beatBefore = fs.readFileSync(path.join(dir, 'heartbeat.json'), 'utf8');

    const second = makeRecorder({ identity: { host: 'container-b', pid: 9 } });
    await expect(second.recorder.start()).rejects.toThrow('another recorder (container-a, pid 7) is writing');
    await second.recorder.stop('start-error');
    expect(second.sockets.sockets).toHaveLength(0);

    expect(fs.readdirSync(path.join(dir, '2026-11-11')).sort()).toEqual(before);
    expect(fs.readFileSync(path.join(dir, 'universe.jsonl'), 'utf8')).toBe(universeBefore);
    expect(fs.readFileSync(path.join(dir, 'heartbeat.json'), 'utf8')).toBe(beatBefore);
    expect(readGaps()).toEqual([]);

    await first.recorder.stop('SIGTERM');
    expect(readGaps()).toEqual([]);
    expect(readPublishedRows<{ raw: string }>(DATA_STREAM).some((r) => r.raw.includes('trades'))).toBe(true);
    expect(fs.readdirSync(path.join(dir, '2026-11-11')).some((n) => n.includes('crashed'))).toBe(false);
  });
});

describe('HyperliquidTradesRecorder unwritable gap file', { timeout: 30_000 }, () => {
  it('m6. a very long backlog of gap lines that cannot be written does not crash the coverage calculation', async () => {
    const { recorder } = makeRecorder();
    await recorder.start();
    const internals = recorder as unknown as { lostGaps: object[]; retryingGaps: object[] };
    internals.lostGaps = Array.from({ length: 300_000 }, (_, i) => ({ from: T0 + 10_000 - (i % 5_000) }));
    internals.retryingGaps = Array.from({ length: 300_000 }, (_, i) => ({ from: T0 + 20_000 + i }));
    let beat: HyperliquidHeartbeat | undefined;
    expect(() => {
      beat = recorder.snapshot();
    }).not.toThrow();
    expect(beat?.coveredUntil).toBeLessThanOrEqual(T0 + 10_000 - 4_999);
    internals.lostGaps = [];
    internals.retryingGaps = [];
    await recorder.stop('SIGTERM');
  });
});

describe('HyperliquidTradesRecorder real retry of a long gap backlog', { timeout: 60_000 }, () => {
  it('S2. 300,000 unwritten gap lines go through the real retry method without a RangeError, in linear time', async () => {
    const { recorder } = makeRecorder({ sinkConfig: { maxQueuedFileTasks: 20 } });
    await recorder.start();
    const internals = recorder as unknown as {
      lostGaps: object[];
      retryingGaps: object[];
      retryLostGaps: () => void;
      sink: { drain: () => Promise<void> };
    };
    await internals.sink.drain();
    internals.lostGaps = Array.from({ length: 300_000 }, (_, i) => ({
      t: T0 + i,
      reason: 'disconnect',
      conn: 0,
      symbols: null,
      from: T0 + i,
      to: T0 + i + 1,
    }));
    const startedAt = performance.now();
    expect(() => internals.retryLostGaps()).not.toThrow();
    await internals.sink.drain();
    // The quadratic filter with includes needed minutes for this size.
    expect(performance.now() - startedAt).toBeLessThan(20_000);
    const written = readGaps().length;
    expect(written).toBeGreaterThan(0);
    expect(written).toBeLessThanOrEqual(20);
    // What the queue took is on disk, the rest is back in the backlog (still unaccounted for), nothing is lost silently.
    expect(internals.lostGaps.length + written).toBe(300_000);
    expect(internals.retryingGaps).toEqual([]);
    // M2: the heartbeat carries the lines refused (once each) and the lines that still wait.
    expect(recorder.snapshot()).toMatchObject({ linesRefused: 300_000 - written, linesWaiting: 300_000 - written });
    internals.lostGaps = [];
    await recorder.stop('SIGTERM');
  });
});

describe('HyperliquidTradesRecorder a recorder that can write nothing', { timeout: 30_000 }, () => {
  it('m7. asks to be stopped after ten failed heartbeats in a row, once, and a good heartbeat starts the count again', async () => {
    const fatal: string[] = [];
    const logs: LogEntry[] = [];
    // A folder in the place of heartbeat.json makes every heartbeat write fail.
    fs.mkdirSync(path.join(dir, 'heartbeat.json'), { recursive: true });
    const { recorder } = makeRecorder({ logs, onFatal: (r) => fatal.push(r) });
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

describe('HyperliquidTradesRecorder lists at start', { timeout: 30_000 }, () => {
  const priorRun = (symbols: string[]) => {
    fs.writeFileSync(
      path.join(dir, 'heartbeat.json'),
      JSON.stringify({ t: T0 - 60_000, startedAt: T0 - 3_600_000, coveredUntil: T0 - 60_000, universeAt: T0 - 60_000, symbols })
    );
    // The main coins are chosen once and kept: the previous run's choice stands.
    fs.writeFileSync(
      path.join(dir, 'universe.jsonl'),
      `${JSON.stringify({ t: T0 - 3_600_000, event: 'selection', coins: symbols.filter((c) => !c.includes(':')) })}\n`
    );
  };
  const prior = ['BTC', 'ETH', 'SOL', 'DOGE', 'xyz:AAPL', 'xyz:NVDA', 'xyz:TSLA'];

  it('m2. one short first list after a restart subscribes the missing coins anyway, and drops them only when the confirming list lacks them too', async () => {
    priorRun(prior);
    const { recorder, sockets } = makeRecorder();
    await recorder.start();
    const sock = sockets.last();
    sock.open();
    expect(sentSubCoins(sock).sort()).toEqual([...prior].sort());
    await untilFs(() => readUniverse().some((u) => u.event === 'universe'));
    expect(readUniverse().find((u) => u.event === 'universe')).toMatchObject({ removed: [] });
    ackAllSent(sock);

    for (let elapsed = 0; elapsed < REFRESH_RETRY_MS; elapsed += 20_000) {
      await vi.advanceTimersByTimeAsync(20_000);
      sock.message('{"channel":"pong"}');
    }
    await untilFs(() => sentUnsubCoins(sock).length === 2);
    expect(sentUnsubCoins(sock).sort()).toEqual(['DOGE', 'xyz:NVDA']);
    await recorder.stop('SIGTERM');
  });

  it('m2. coins that the first list lacks and the confirming list has again are never unsubscribed', async () => {
    priorRun(prior);
    let calls = 0;
    const fetchFn: FetchFn = async (_url, init) => {
      const req = JSON.parse(init.body) as { dex?: string };
      if (calls < 2) {
        // The first answer (main and dex) is short.
        calls++;
        return { status: 200, text: async () => metaCtxBody(req.dex === undefined ? ['BTC', 'ETH', 'SOL'] : ['xyz:AAPL', 'xyz:TSLA']) };
      }
      return {
        status: 200,
        text: async () => metaCtxBody(req.dex === undefined ? ['BTC', 'ETH', 'SOL', 'DOGE'] : ['xyz:AAPL', 'xyz:NVDA', 'xyz:TSLA']),
      };
    };
    const { recorder, sockets } = makeRecorder({ fetchFn, top: 30 });
    await recorder.start();
    const sock = sockets.last();
    sock.open();
    ackAllSent(sock);
    for (let elapsed = 0; elapsed < REFRESH_RETRY_MS + 20_000; elapsed += 20_000) {
      await vi.advanceTimersByTimeAsync(20_000);
      sock.message('{"channel":"pong"}');
    }
    await recorder.stop('SIGTERM');
    expect(sentUnsubCoins(sock)).toEqual([]);
    expect(readGaps().filter((g) => g.reason === 'symbol-removed')).toEqual([]);
  });
});

describe('HyperliquidTradesRecorder canary', { timeout: 30_000 }, () => {
  type Sock = ReturnType<FakeTapeSockets['last']>;
  let tid = 0;
  const trade = (sock: Sock, coin: string) =>
    sock.message({
      channel: 'trades',
      data: [{ coin, side: 'B', px: '1', sz: '1', time: Date.now(), hash: '0xabc', tid: ++tid, users: ['0xa', '0xb'] }],
    });
  const PONG = '{"channel":"pong"}';

  async function liveFeed(opts: Parameters<typeof makeRecorder>[0] = {}) {
    const made = makeRecorder({ canary: true, ...opts });
    await made.recorder.start();
    const sock = made.sockets.last();
    sock.open();
    ackAllSent(sock);
    return { ...made, sock };
  }

  /** Pongs every 20 s for `ms`, nothing else. */
  async function pongsOnly(sock: Sock, ms: number) {
    for (let elapsed = 0; elapsed < ms; elapsed += 20_000) {
      await vi.advanceTimersByTimeAsync(20_000);
      sock.message(PONG);
    }
  }

  it('follows the trades of BTC and ETH for coverage: a pong after them does not move it', async () => {
    const { recorder, sock } = await liveFeed();
    expect(recorder.snapshot()).toMatchObject({ canary: true, live: true });
    await vi.advanceTimersByTimeAsync(2_000);
    trade(sock, 'ETH');
    const ethAt = Date.now();
    await vi.advanceTimersByTimeAsync(10_000);
    sock.message(PONG);
    expect(recorder.snapshot().coveredUntil).toBe(ethAt);
    await vi.advanceTimersByTimeAsync(3_000);
    trade(sock, 'BTC');
    expect(recorder.snapshot().coveredUntil).toBe(Date.now());
    await recorder.stop('SIGTERM');
  });

  it('a coin that is no canary does not keep the feed alive', async () => {
    const { recorder, sock } = await liveFeed();
    await vi.advanceTimersByTimeAsync(2_000);
    trade(sock, 'BTC');
    const lastCanary = Date.now();
    for (let elapsed = 0; elapsed < 60_000; elapsed += 10_000) {
      await vi.advanceTimersByTimeAsync(10_000);
      trade(sock, 'SOL');
      expect(recorder.snapshot().coveredUntil).toBe(lastCanary);
    }
    await recorder.stop('SIGTERM');
  });

  it('pongs alone past the bound drop the connection and record the span from the last canary trade for every coin', async () => {
    const { recorder, sockets, sock } = await liveFeed();
    const symbols = ['BTC', 'ETH', 'SOL', 'xyz:AAPL', 'xyz:TSLA'];
    await vi.advanceTimersByTimeAsync(2_000);
    trade(sock, 'BTC');
    const lastCanary = Date.now();

    await pongsOnly(sock, CANARY_STALE_AFTER_MS - 20_000);
    expect(sock.closed).toBe(false);
    expect(recorder.snapshot().coveredUntil).toBe(lastCanary);

    await pongsOnly(sock, 40_000);
    expect(sock.closed).toBe(true);
    expect(recorder.snapshot().coveredUntil).toBe(lastCanary);

    await vi.advanceTimersByTimeAsync(500);
    const s2 = sockets.last();
    expect(s2).not.toBe(sock);
    s2.open();
    await vi.advanceTimersByTimeAsync(50);
    const ackedAt = Date.now();
    ackAllSent(s2);
    await recorder.stop('SIGTERM');

    const gaps = readGaps();
    expect(gaps).toEqual([{ t: ackedAt, reason: 'stale', conn: 0, symbols, from: lastCanary, to: ackedAt }]);
  });

  it('a loss while only pongs arrived starts the gap at the last canary trade, not at the last pong', async () => {
    const { recorder, sockets, sock } = await liveFeed();
    await vi.advanceTimersByTimeAsync(2_000);
    trade(sock, 'BTC');
    const lastCanary = Date.now();
    await vi.advanceTimersByTimeAsync(20_000);
    sock.message(PONG);
    await vi.advanceTimersByTimeAsync(1_000);
    sock.serverClose(1006);
    await vi.advanceTimersByTimeAsync(500);
    const s2 = sockets.last();
    s2.open();
    await vi.advanceTimersByTimeAsync(50);
    ackAllSent(s2);
    await recorder.stop('SIGTERM');
    expect(readGaps()).toEqual([expect.objectContaining({ reason: 'disconnect', from: lastCanary })]);
  });

  it('starts again on a new connection: the acknowledgement is the first sign of life', async () => {
    const { recorder, sockets, sock } = await liveFeed();
    await vi.advanceTimersByTimeAsync(2_000);
    trade(sock, 'BTC');
    sock.serverClose(1006);
    await vi.advanceTimersByTimeAsync(500);
    const s2 = sockets.last();
    s2.open();
    await vi.advanceTimersByTimeAsync(5_000);
    const ackedAt = Date.now();
    ackAllSent(s2);
    await vi.advanceTimersByTimeAsync(10_000);
    s2.message(PONG);
    expect(recorder.snapshot().coveredUntil).toBe(ackedAt);
    await recorder.stop('SIGTERM');
  });

  it('S3. a removed coin\'s gap starts at the last canary trade when that is earlier than the last frame', async () => {
    let dexCalls = 0;
    const fetchFn: FetchFn = async (_u, init) => {
      const req = JSON.parse(init.body) as { dex?: string };
      if (req.dex === undefined) return { status: 200, text: async () => metaCtxBody(['BTC', 'ETH', 'SOL']) };
      dexCalls++;
      // Refresh 1 misses xyz:B once (held), refresh 2 five minutes later confirms it is gone.
      return { status: 200, text: async () => metaCtxBody(dexCalls === 1 ? ['xyz:A', 'xyz:B'] : ['xyz:A']) };
    };
    const { recorder, sock } = await liveFeed({ fetchFn, refreshEveryMs: 600_000 });
    const refreshTwoAt = T0 + 600_000 + REFRESH_RETRY_MS;
    let lastCanaryTrade = 0;
    // Canary trades until 100 s before the removal (inside the 120 s bound), then only pongs.
    while (Date.now() < refreshTwoAt) {
      await vi.advanceTimersByTimeAsync(20_000);
      if (Date.now() <= refreshTwoAt - 100_000) {
        trade(sock, 'BTC');
        lastCanaryTrade = Date.now();
      } else if (Date.now() < refreshTwoAt) {
        sock.message(PONG);
      }
    }
    await vi.advanceTimersByTimeAsync(10);
    expect(dexCalls).toBe(3);
    expect(sock.closed).toBe(false);
    const removedAt = refreshTwoAt;
    await recorder.stop('SIGTERM');

    expect(lastCanaryTrade).toBe(refreshTwoAt - 100_000);
    const removed = readGaps().filter((g) => g.reason === 'symbol-removed');
    expect(removed).toEqual([expect.objectContaining({ symbols: ['xyz:B'], from: lastCanaryTrade, to: removedAt })]);
  });

  it('without a canary coin in the list the silence limit stays what it was, and the heartbeat says so', async () => {
    const { recorder, sock } = await liveFeed({ coins: ['SOL'], dexes: ['xyz'] });
    expect(recorder.snapshot().canary).toBe(false);
    await pongsOnly(sock, 5 * 60_000);
    expect(recorder.snapshot().coveredUntil).toBe(Date.now());
    expect(sock.closed).toBe(false);
    await recorder.stop('SIGTERM');
  });
});

describe('HyperliquidTradesRecorder free-space probe and a lost folder (brief 11, S5)', { timeout: 30_000 }, () => {
  const tradeOf = (coin: string, tid: number) => ({
    channel: 'trades',
    data: [{ coin, side: 'B', px: '1', sz: '1', time: Date.now(), hash: '0xabc', tid, users: ['0xa', '0xb'] }],
  });

  it('S5. the default test recorder runs the fail-closed probe: it reads free space and refuses rows until it has', async () => {
    const calls: string[] = [];
    const { recorder, sockets } = makeRecorder({
      statfs: async (d) => {
        calls.push(d);
        return { bavail: 200 * GB, bsize: 1 };
      },
    });
    await recorder.start();
    const sock = sockets.last();
    sock.open();
    ackAllSent(sock);
    await vi.advanceTimersByTimeAsync(2_000);
    expect(calls.length).toBeGreaterThan(0);
    sock.message(tradeOf('BTC', 1));
    expect(recorder.snapshot()).toMatchObject({ diskFloor: false, freeGb: 200, rowsRefused: 0, linesRefused: 0, linesWaiting: 0 });
    await recorder.stop('SIGTERM');
    expect(readPublishedRows<{ raw: string }>(DATA_STREAM).some((r) => r.raw.includes('"tid":1'))).toBe(true);
  });

  it('S5. a statfs that fails keeps the recorder running, refuses the rows and records a disk-probe-failed gap when it works again', async () => {
    let failing = true;
    const fatal: string[] = [];
    const logs: LogEntry[] = [];
    const { recorder, sockets } = makeRecorder({
      logs,
      onFatal: (r) => fatal.push(r),
      statfs: async () => {
        if (failing) throw new Error('statfs: EIO');
        return { bavail: 200 * GB, bsize: 1 };
      },
    });
    await recorder.start();
    const sock = sockets.last();
    sock.open();
    ackAllSent(sock);
    await vi.advanceTimersByTimeAsync(2_000);
    const refusedAt = Date.now();
    const refusedBefore = recorder.snapshot().rowsRefused;
    sock.message(tradeOf('BTC', 1));
    expect(recorder.snapshot()).toMatchObject({ diskFloor: true, rowsRefused: refusedBefore + 1, connected: true });
    expect(logs.some((l) => l.event === 'statfs-error')).toBe(true);

    failing = false;
    for (let elapsed = 0; elapsed < 61_000; elapsed += 20_000) {
      await vi.advanceTimersByTimeAsync(20_000);
      sock.message('{"channel":"pong"}');
    }
    sock.message(tradeOf('BTC', 2));
    await untilFs(() => readGaps().some((g) => g.reason === 'disk-probe-failed'));
    const gap = readGaps().find((g) => g.reason === 'disk-probe-failed');
    expect(gap?.from).toBeLessThanOrEqual(refusedAt);
    expect(recorder.snapshot()).toMatchObject({ diskFloor: false, connected: true });
    expect(fatal).toEqual([]);
    await recorder.stop('SIGTERM');
    const raws = readPublishedRows<{ raw: string }>(DATA_STREAM).map((r) => r.raw);
    expect(raws.some((r) => r.includes('"tid":2'))).toBe(true);
    expect(raws.some((r) => r.includes('"tid":1'))).toBe(false);
  });

  it('S5. a claim taken by another writer asks to be stopped once, and nothing more is written', async () => {
    const fatal: string[] = [];
    const { recorder, sockets } = makeRecorder({ onFatal: (r) => fatal.push(r), identity: { host: 'container-a', pid: 7 } });
    await recorder.start();
    const sock = sockets.last();
    sock.open();
    ackAllSent(sock);
    await vi.advanceTimersByTimeAsync(2_000);
    fs.writeFileSync(path.join(dir, 'writer.json'), JSON.stringify({ host: 'container-b', pid: 9, t: Date.now(), token: 'taken' }));
    await vi.advanceTimersByTimeAsync(HEARTBEAT_EVERY_MS);
    await untilFs(() => fatal.length > 0);
    expect(fatal).toEqual(['writer-lost']);
    const beatPath = path.join(dir, 'heartbeat.json');
    const beatBefore = fs.existsSync(beatPath) ? fs.readFileSync(beatPath, 'utf8') : null;
    sock.message(tradeOf('BTC', 5));
    await vi.advanceTimersByTimeAsync(HEARTBEAT_EVERY_MS);
    await recorder.stop('writer-lost');
    expect(fatal).toEqual(['writer-lost']);
    expect(fs.existsSync(beatPath) ? fs.readFileSync(beatPath, 'utf8') : null).toBe(beatBefore);
    expect(fs.readFileSync(path.join(dir, 'writer.json'), 'utf8')).toContain('"token":"taken"');
    expect(readPublishedRows<{ raw: string }>(DATA_STREAM).some((r) => r.raw.includes('"tid":5'))).toBe(false);
  });
});

describe('HyperliquidTradesRecorder main (brief 11, S5, M3)', { timeout: 30_000 }, () => {
  function mainHarness(extra: Partial<Parameters<typeof main>[1]> = {}) {
    const sockets = new FakeTapeSockets();
    const signals = new EventEmitter();
    const exits: number[] = [];
    const errors: string[] = [];
    const lines: LogEntry[] = [];
    const overrides = {
      socketFactory: sockets.factory,
      fetchFn: okFetch(),
      statfs: plentyOfSpace,
      signals,
      exit: (code: number) => void exits.push(code),
      logError: (line: string) => void errors.push(line),
      log: (event: string, fields: Record<string, unknown>) => void lines.push({ event, fields }),
      ...extra,
    };
    const result = main(['--out', dir, '--min-free-gb', '1', '--top', '2'], overrides);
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
    const beat = JSON.parse(fs.readFileSync(path.join(recorderDir(), 'heartbeat.json'), 'utf8')) as HyperliquidHeartbeat;
    expect(beat.stopped).toBe(true);
  });

  it('a second signal while the stop is under way exits 1 at once', async () => {
    const stop = vi.spyOn(HyperliquidTradesRecorder.prototype, 'stop').mockReturnValue(new Promise<void>(() => undefined));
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

  it('a stop that fails resolves 1 and says why', async () => {
    const stop = vi.spyOn(HyperliquidTradesRecorder.prototype, 'stop').mockRejectedValue(new Error('disk gone'));
    try {
      const h = mainHarness();
      await connected(h);
      h.signals.emit('SIGTERM', 'SIGTERM');
      expect(await h.result).toBe(1);
      expect(h.errors.map((l) => JSON.parse(l) as { event: string; error: string })).toEqual([
        expect.objectContaining({ event: 'stop-error', error: expect.stringContaining('disk gone') }),
      ]);
    } finally {
      stop.mockRestore();
    }
  });

  it('a folder taken by another writer stops the recorder and main resolves 1, not 0', async () => {
    const h = mainHarness();
    const sock = await connected(h);
    fs.writeFileSync(path.join(recorderDir(), 'writer.json'), JSON.stringify({ host: 'container-b', pid: 9, t: Date.now(), token: 'taken' }));
    await vi.advanceTimersByTimeAsync(HEARTBEAT_EVERY_MS + 1_000);
    expect(await h.result).toBe(1);
    expect(sock.closed).toBe(true);
    expect(h.signals.listenerCount('SIGTERM')).toBe(0);
    expect(h.lines.some((l) => l.event === 'writer-lost')).toBe(true);
    // A signal after that finds nobody listening, and nothing was exited by force.
    expect(h.exits).toEqual([]);
  });

  it('M3. a stop that never returns after a fatal error ends in exit code 1 after the deadline', async () => {
    expect(FATAL_DEADLINE_MS).toBe(30_000);
    let stoppedAt = 0;
    const stop = vi.spyOn(HyperliquidTradesRecorder.prototype, 'stop').mockImplementation(() => {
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
      // The fatal path has started and its stop hangs: main has not returned yet.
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
    const start = vi.spyOn(HyperliquidTradesRecorder.prototype, 'start').mockRejectedValue(new Error('cannot claim the folder'));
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

  it('a list that cannot be fetched keeps the recorder retrying, and a signal then ends it cleanly with 0', async () => {
    const h = mainHarness({ fetchFn: async () => ({ status: 503, text: async () => 'down' }) });
    await untilFs(() => fs.existsSync(path.join(dir, RECORDER_DIR, 'universe.jsonl')));
    await vi.advanceTimersByTimeAsync(1_000);
    // No list and no earlier heartbeat: the recorder retries by itself, and a signal ends it cleanly.
    expect(h.settled()).toBeNull();
    h.signals.emit('SIGTERM', 'SIGTERM');
    expect(await h.result).toBe(0);
  });
});

describe('HyperliquidTradesRecorder heartbeat first at the queue cap (brief 12, S-B)', { timeout: 60_000 }, () => {
  const backlogRows = (count: number) =>
    Array.from({ length: count }, (_, i) => ({ t: T0 + i, reason: 'disconnect', conn: 0, symbols: null, from: T0 + i, to: T0 + i + 1 }));

  it('S-B1. a gap backlog of the whole queue, refilled every minute, does not starve the minute heartbeat, and the stuck counter stays at 0', async () => {
    const fatal: string[] = [];
    const logs: LogEntry[] = [];
    // A cap of 200 tasks keeps the run short (each line is a real fsync): the point is a backlog at or above the cap.
    const { recorder } = makeRecorder({ logs, onFatal: (r) => fatal.push(r), sinkConfig: { maxQueuedFileTasks: 200 } });
    await recorder.start();
    const internals = recorder as unknown as { lostGaps: object[]; heartbeatFailures: number; sink: { drain: () => Promise<void> } };
    await internals.sink.drain();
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
    const { recorder } = makeRecorder({ sinkConfig: { maxQueuedFileTasks: 500 } });
    await recorder.start();
    const internals = recorder as unknown as { lostGaps: object[]; sink: { drain: () => Promise<void> } };
    await internals.sink.drain();
    internals.lostGaps = backlogRows(600);
    await recorder.stop('SIGTERM');
    expect(readHeartbeat()).toMatchObject({ stopped: true });
  });

  it('I1. linesWaiting counts a refused row once while it is in the retry list and back in the backlog (read before the drain)', async () => {
    const { recorder } = makeRecorder({ sinkConfig: { maxQueuedFileTasks: 20 } });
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

  it('R4a. a refused-coin gap line whose write fails with an I/O error in the minute does not leave a heartbeat that vouches past it', async () => {
    const { recorder, sockets } = makeRecorder();
    await recorder.start();
    sockets.last().open();
    ackAllSent(sockets.last());
    const internals = recorder as unknown as {
      refused: Map<string, number>;
      lostGaps: object[];
      sink: { drain: () => Promise<void> };
    };
    await internals.sink.drain();
    // gaps.jsonl is a folder: every write of a gap line fails with an I/O error (EISDIR), the queue is not full.
    fs.mkdirSync(path.join(dir, 'gaps.jsonl'));
    const refusedSince = T0 - 30_000;
    internals.refused.set('BAD', refusedSince);
    // Frames keep arriving, so without the refused line the coverage would reach the heartbeat's own time.
    for (let left = HEARTBEAT_EVERY_MS; left > 0; left -= 5_000) {
      await vi.advanceTimersByTimeAsync(5_000);
      sockets.last().message('{"channel":"pong"}');
    }
    await internals.sink.drain();
    expect(internals.lostGaps).toHaveLength(1);
    const beat = readHeartbeat();
    expect(beat?.t).toBe(Date.now());
    // The line that would explain the minute is missing from the disk: the heartbeat on disk must not vouch past it.
    expect(beat?.coveredUntil ?? Number.POSITIVE_INFINITY).toBeLessThanOrEqual(refusedSince);
    internals.refused.clear();
    internals.lostGaps = [];
    fs.rmdirSync(path.join(dir, 'gaps.jsonl'));
    await recorder.stop('SIGTERM');
  });

  it('R4c. a slow drain (longer than a minute) and a refused row retried again: the row stays counted once and the heartbeat does not vouch past it, to the end', async () => {
    const { recorder, sockets } = makeRecorder();
    await recorder.start();
    const sock = sockets.last();
    sock.open();
    ackAllSent(sock);
    const internals = recorder as unknown as {
      lostGaps: object[];
      retryingGaps: object[];
      handleLineError: (file: string, row: object) => void;
      sink: {
        appendLine: (file: string, row: object) => void;
        drain: () => Promise<void>;
        writeHeartbeat: (beat: unknown, onResult?: (ok: boolean) => void) => void;
      };
    };
    await internals.sink.drain();
    const real = { appendLine: internals.sink.appendLine, drain: internals.sink.drain, writeHeartbeat: internals.sink.writeHeartbeat };
    const sink = internals.sink;
    let mode: 'refuse' | 'queue' = 'refuse';
    const drains: Array<() => void> = [];
    const beats: Array<() => { coveredUntil: number | null }> = [];
    sink.appendLine = (file, row) => {
      if (file !== 'gaps.jsonl') return real.appendLine.call(sink, file, row);
      if (mode === 'refuse') internals.handleLineError(file, row);
    };
    sink.drain = () => new Promise<void>((resolve) => drains.push(resolve));
    sink.writeHeartbeat = (beat) => {
      beats.push(beat as () => { coveredUntil: number | null });
    };
    const minute = async () => {
      for (let left = HEARTBEAT_EVERY_MS; left > 0; left -= 5_000) {
        await vi.advanceTimersByTimeAsync(5_000);
        sock.message('{"channel":"pong"}');
      }
    };
    const row = { t: T0 + 1_000, reason: 'disconnect', conn: 0, symbols: null, from: T0 + 1_000, to: T0 + 2_000 };
    internals.lostGaps = [row];

    // Minute N: the queue is full, the row is refused again at once, and the drain of this minute is slow.
    await minute();
    expect(recorder.snapshot().linesWaiting).toBe(1);
    // Minute N+1: room again, the row is accepted into the queue while N's drain is still pending.
    mode = 'queue';
    await minute();
    expect(drains).toHaveLength(2);
    expect(recorder.snapshot().linesWaiting).toBe(1);
    // N's drain ends before the heartbeat of N+1 comes to its turn in the queue.
    drains[0]();
    await vi.advanceTimersByTimeAsync(0);
    expect(recorder.snapshot().linesWaiting).toBe(1);
    expect(beats.at(-1)?.().coveredUntil ?? Number.POSITIVE_INFINITY).toBeLessThanOrEqual(row.from);
    // The second copy's write then fails with an I/O error: the row is a lost line again, counted once.
    internals.handleLineError('gaps.jsonl', row);
    drains[1]();
    await vi.advanceTimersByTimeAsync(0);
    expect(recorder.snapshot().linesWaiting).toBe(1);
    expect(internals.retryingGaps).toEqual([]);
    expect(internals.lostGaps).toEqual([row]);
    // Minute N+2: the row is written for good.
    await minute();
    drains[2]();
    await vi.advanceTimersByTimeAsync(0);
    expect(recorder.snapshot().linesWaiting).toBe(0);
    // The next heartbeat is built with nothing waiting, so it vouches again.
    await minute();
    expect(beats.at(-1)?.().coveredUntil ?? 0).toBeGreaterThan(row.from);

    sink.appendLine = real.appendLine;
    sink.drain = real.drain;
    sink.writeHeartbeat = real.writeHeartbeat;
    await recorder.stop('SIGTERM');
  });
});
