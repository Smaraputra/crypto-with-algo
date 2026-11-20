// @vitest-environment node
/**
 * Engine version 7, the service side: the trader looks at its feed after every frame, without any
 * change to the feed's code (shared with the tape recorder). Each frame the feed counted puts the
 * coins it wrote on the receipt tape and keeps the stream's "alive" time current.
 */
import fs from 'node:fs';
import path from 'node:path';

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { FakeTapeSockets } from '@/test/fake-tape-socket';
import { BinanceFeed } from '@/lib/tape-recorder/binance-ws';
import type { QuoteState, TapeMarket } from '@/lib/tape-recorder/types';
import { ReceiptTape } from '@/lib/trader/arrival-tape';
import { observingSocketFactory, receiptRecorder, SLOW_TICK_MS, toMarkQuote } from './trader-engine';

const lines = fs
  .readFileSync(path.resolve(__dirname, '../../src/__fixtures__/tape/binance-public.jsonl'), 'utf8')
  .split('\n')
  .filter(Boolean)
  .map((l) => JSON.parse(l) as { recv: number; raw: string });

const MARKETS: TapeMarket[] = [
  { coin: 'BTC', lighterMarketId: 1, binanceSymbol: 'BTCUSDT' },
  { coin: 'ETH', lighterMarketId: 0, binanceSymbol: 'ETHUSDT' },
];
const SYMBOLS = ['BTCUSDT', 'ETHUSDT'];
const T0 = lines[0].recv;

/** The symbol of a captured frame, or null for a frame that is not a depth frame of a coin. */
const symbolOf = (raw: string): string | null => {
  const m = /"stream":"([a-z0-9]+)@depth/.exec(raw);
  return m ? m[1].toUpperCase() : null;
};
const depthLines = lines.filter((l) => symbolOf(l.raw) !== null);
const btcLines = depthLines.filter((l) => symbolOf(l.raw) === 'BTCUSDT');
const ethLines = depthLines.filter((l) => symbolOf(l.raw) === 'ETHUSDT');

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(T0);
});

afterEach(() => {
  vi.useRealTimers();
});

function build(afterFrameOverride?: () => void) {
  const sockets = new FakeTapeSockets();
  const tape = new ReceiptTape();
  const alive: number[] = [];
  const recorded: Array<{ symbol: string; recv: number }> = [];
  const record = tape.record.bind(tape);
  tape.record = (symbol, receipt) => {
    recorded.push({ symbol, recv: receipt.recv });
    return record(symbol, receipt);
  };
  let feedRef: BinanceFeed | null = null;
  const recorder = receiptRecorder({ feed: () => feedRef, symbols: SYMBOLS, tape, now: () => Date.now(), onAlive: (t) => alive.push(t) });
  const feed = new BinanceFeed({
    markets: MARKETS,
    baseUrl: 'wss://binance.test/public/',
    socketFactory: observingSocketFactory(sockets.factory, afterFrameOverride ?? recorder),
    now: () => Date.now(),
    random: () => 0,
    log: () => undefined,
    onGap: () => undefined,
  });
  feedRef = feed;
  feed.start();
  return { feed, sockets, tape, alive, recorded };
}

describe('the fixture', () => {
  it('holds depth frames of both coins', () => {
    expect(btcLines.length).toBeGreaterThan(1);
    expect(ethLines.length).toBeGreaterThan(0);
    expect(SLOW_TICK_MS).toBe(2_000);
  });
});

describe('receiptRecorder behind observingSocketFactory', () => {
  it('1. every frame the feed wrote for a coin goes on the tape with the feed`s own receipt and venue times, a coin is not written twice for one frame, and the stream is marked alive at each frame', () => {
    const { feed, sockets, tape, alive, recorded } = build();
    sockets.last().open();
    let n = 0;
    for (const l of depthLines) {
      vi.setSystemTime(l.recv);
      sockets.last().message(l.raw);
      n++;
      expect(alive).toHaveLength(n);
      expect(alive[n - 1]).toBe(l.recv);
    }
    // One receipt per depth frame, for the coin of that frame, at the time the frame was handled.
    expect(recorded).toEqual(depthLines.map((l) => ({ symbol: symbolOf(l.raw), recv: l.recv })));
    expect(tape.size('BTCUSDT')).toBe(new Set(btcLines.map((l) => l.recv)).size);
    // The tape answers with the feed's book of that frame, placed at the venue's own time for it.
    const usual = tape.usualLagMs()!;
    expect(usual).toBeGreaterThan(0);
    const last = feed.quote('BTC')!;
    const lastVenueT = (last.exch as number) + usual;
    expect(tape.arrivalQuote('BTCUSDT', lastVenueT, last.recv as number)).toEqual({
      ok: true,
      quote: { bid: last.bid, ask: last.ask, t: lastVenueT, handledLateMs: (last.recv as number) - lastVenueT },
    });
    // The captured frames were handled between 129 ms and 1.3 s after the venue made them.
    expect((last.recv as number) - lastVenueT).toBeGreaterThan(1_000);
  });

  it('2. the feed has applied the frame before the trader looks: the receipt carries the new book', () => {
    const seen: Array<number | null> = [];
    let feedRef: BinanceFeed | null = null;
    const sockets = new FakeTapeSockets();
    const feed = new BinanceFeed({
      markets: MARKETS,
      baseUrl: 'wss://binance.test/public/',
      socketFactory: observingSocketFactory(sockets.factory, () => seen.push(feedRef?.quote('BTC')?.recv ?? null)),
      now: () => Date.now(),
      random: () => 0,
      log: () => undefined,
      onGap: () => undefined,
    });
    feedRef = feed;
    feed.start();
    sockets.last().open();
    vi.setSystemTime(btcLines[0].recv);
    sockets.last().message(btcLines[0].raw);
    expect(seen).toEqual([btcLines[0].recv]);
  });

  it('3. a frame the feed does not count (an old connection) writes nothing and does not mark the stream alive', () => {
    const { sockets, alive, recorded, tape } = build();
    const first = sockets.last();
    first.open();
    vi.setSystemTime(btcLines[0].recv);
    first.message(btcLines[0].raw);
    expect(alive).toHaveLength(1);
    expect(recorded).toHaveLength(1);
    // The connection drops and a new one opens.
    vi.setSystemTime(btcLines[0].recv + 2_000);
    first.serverClose(1006);
    vi.advanceTimersByTime(500);
    expect(sockets.sockets).toHaveLength(2);
    sockets.last().open();
    // A late frame on the OLD socket: the feed ignores it, so does the trader.
    vi.setSystemTime(btcLines[0].recv + 3_000);
    first.message(btcLines[1].raw);
    expect(alive).toHaveLength(1);
    expect(recorded).toHaveLength(1);
    expect(tape.size()).toBe(1);
    // A frame on the new socket counts again.
    vi.setSystemTime(btcLines[0].recv + 3_100);
    sockets.last().message(btcLines[1].raw);
    expect(alive).toEqual([btcLines[0].recv, btcLines[0].recv + 3_100]);
    expect(recorded.map((r) => r.recv)).toEqual([btcLines[0].recv, btcLines[0].recv + 3_100]);
  });

  it('4. a frame that is not a depth frame keeps the stream alive and writes no receipt', () => {
    const { sockets, alive, recorded } = build();
    sockets.last().open();
    vi.setSystemTime(T0 + 100);
    sockets.last().message('{"result":null,"id":1}');
    vi.setSystemTime(T0 + 200);
    sockets.last().message('not json');
    expect(alive).toEqual([T0 + 100, T0 + 200]);
    expect(recorded).toEqual([]);
  });

  it('5. an observer that throws never reaches the socket, and the feed keeps its quotes', () => {
    const { feed, sockets } = build(() => {
      throw new Error('observer down');
    });
    sockets.last().open();
    vi.setSystemTime(btcLines[0].recv);
    expect(() => sockets.last().message(btcLines[0].raw)).not.toThrow();
    expect(feed.quote('BTC')?.ok).toBe(true);
  });

  it('6. before the feed exists the recorder does nothing', () => {
    const tape = new ReceiptTape();
    const alive: number[] = [];
    const recorder = receiptRecorder({ feed: () => null, symbols: SYMBOLS, tape, now: () => 1, onAlive: (t) => alive.push(t) });
    expect(() => recorder()).not.toThrow();
    expect(alive).toEqual([]);
    expect(tape.size()).toBe(0);
  });

  it('7. a quote read late in a long tick is stamped as live because the stream was marked alive by the frames in between, and as its old receipt without that', () => {
    const { feed, sockets, alive } = build();
    sockets.last().open();
    const tickStart = btcLines[0].recv;
    vi.setSystemTime(tickStart);
    sockets.last().message(btcLines[0].raw);
    const aliveAtTickStart = tickStart;
    // 2.4 s into the tick a frame of the other coin arrives, at 2.5 s the engine reads BTC again.
    vi.setSystemTime(tickStart + 2_400);
    sockets.last().message(ethLines[0].raw);
    vi.setSystemTime(tickStart + 2_500);
    const state = feed.quote('BTC');
    // With the alive time the frames kept current: a live quote at the moment it is read.
    expect(toMarkQuote(state, tickStart + 2_500, alive[alive.length - 1], 2_000)?.t).toBe(tickStart + 2_500);
    // With the alive time of the tick's start, as before version 7: the stream looks dead, the quote keeps its old receipt.
    expect(toMarkQuote(state, tickStart + 2_500, aliveAtTickStart, 2_000)?.t).toBe(tickStart);
  });
});

describe('receiptRecorder on a feed that is read by coin', () => {
  const good = (bid: number, recv: number): QuoteState =>
    ({ ok: true, bid, ask: bid + 0.1, exch: recv - 20, recv }) as unknown as QuoteState;

  function fake(states: Record<string, QuoteState | null>) {
    const counters = { frames: 0 };
    const tape = new ReceiptTape();
    const recorder = receiptRecorder({
      feed: () => ({ counters, quote: (coin) => states[coin] ?? null }),
      symbols: SYMBOLS,
      tape,
      now: () => 1,
      onAlive: () => undefined,
    });
    return { counters, tape, recorder };
  }

  it('8. a book that is not synced is not recorded, and a coin without a usable book does not stop the coins after it', () => {
    const { counters, tape, recorder } = fake({
      // The feed keeps the last known times on a book that is not synced, but its prices are null.
      BTC: { ok: false, bid: null, ask: null, exch: 980, recv: 1000 } as unknown as QuoteState,
      ETH: good(2000, 1100),
    });
    counters.frames = 1;
    recorder();
    expect(tape.size('BTCUSDT')).toBe(0);
    expect(tape.size('ETHUSDT')).toBe(1);

    // A coin the feed has no state for at all, before a coin that has one.
    const gap = fake({ BTC: null, ETH: good(2000, 1100) });
    gap.counters.frames = 1;
    gap.recorder();
    expect(gap.tape.size('BTCUSDT')).toBe(0);
    expect(gap.tape.size('ETHUSDT')).toBe(1);

    // A synced flag that is false with prices still present (a book that went stale) is not recorded either.
    const stale = fake({ BTC: { ...good(100, 1000), ok: false } as QuoteState, ETH: good(2000, 1100) });
    stale.counters.frames = 1;
    stale.recorder();
    expect(stale.tape.size('BTCUSDT')).toBe(0);
    expect(stale.tape.size('ETHUSDT')).toBe(1);
  });
});
