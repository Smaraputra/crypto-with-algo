// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from 'vitest';

const runTraderCommand = vi.hoisted(() => vi.fn());
vi.mock('@/lib/trader/commands', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/trader/commands')>()),
  runTraderCommand,
}));

import type { TraderCommand } from '@/lib/trader/cli-core';
import { PAIR_SIGNALS, type PairReport, type PairSignal } from '@/lib/trader/pairs';
import { TRADER_BOOKS, type TraderAuditRecord, type TraderBook, type TraderPositionRecord } from '@/lib/trader/types';
import { ENGINE_VERSION } from '@/lib/trader/version';
import type { BtcMinuteCache } from './btc-adjusted';
import { createPairReportCache } from './pair-cache';
import { EVENTS_MAX, ViewParamError, WEB_READ_LANES, buildView, type BookData, type OverviewData, type ViewDeps } from './views';

const NOW = 1_795_265_000_000;
const delay = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

function memoryCache(): BtcMinuteCache {
  const opens = new Map<number, number>();
  return {
    async getOpen(minute) {
      return opens.get(minute) ?? null;
    },
    async setOpen(minute, open) {
      opens.set(minute, open);
    },
    async isPaused() {
      return false;
    },
    async pause() {},
  };
}

function makeDeps(): ViewDeps {
  return {
    now: () => NOW,
    trader: {},
    marketContext: async () => null,
    marks: async (symbols: readonly string[]) => Object.fromEntries(symbols.map((s) => [s, 100])),
    btc: { cache: memoryCache(), fetchOpen: async () => 50000, sleep: async () => {} },
  } as unknown as ViewDeps;
}

function makeAudit(over: Partial<TraderAuditRecord> = {}): TraderAuditRecord {
  return {
    t: NOW - 10_000,
    kind: 'position_opened',
    caller: 'engine',
    engineVersion: ENGINE_VERSION,
    book: 'control',
    symbol: 'ETHUSDT',
    detail: {},
    ...over,
  };
}

function makePosition(book: TraderBook, status: 'open' | 'closed', index = 0): TraderPositionRecord {
  return {
    positionId: `pos-${book}-${status}-${index}`,
    book,
    engineVersion: ENGINE_VERSION,
    ruleId: `rule-${book}`,
    symbol: 'ETHUSDT',
    side: 'long',
    qty: 1,
    entryPrice: 100,
    entryT: NOW - 600_000 - index * 1000,
    leverage: 1,
    liquidationPrice: null,
    exitPlan: { timeStopAt: null, stopPrice: null },
    status,
    exitPrice: status === 'closed' ? 110 : null,
    exitT: status === 'closed' ? NOW - 300_000 - index * 1000 : null,
    exitReason: status === 'closed' ? 'time stop' : null,
    fees: 0,
    funding: 0,
    realisedPnl: status === 'closed' ? 10 : null,
  };
}

function makePairReport(signal: PairSignal, over: Partial<PairReport> = {}): { signal: PairSignal } & PairReport {
  return {
    signal,
    staticBook: PAIR_SIGNALS[signal].staticBook,
    dynamicBook: PAIR_SIGNALS[signal].dynamicBook,
    entries: { static: 0, dynamic: 0 },
    dynamicEntryKinds: { maker: 0, fallback: 0, market: 0 },
    pairs: 0,
    closedPairs: 0,
    unpaired: { onlyStatic: {}, onlyDynamic: {} },
    exits: {
      static: { time_stop: 0, stop: 0, trail: 0, information: 0, liquidation: 0, flatten: 0, target: 0, other: 0 },
      dynamic: { time_stop: 0, stop: 0, trail: 0, information: 0, liquidation: 0, flatten: 0, target: 0, other: 0 },
    },
    dynamicExitKinds: { maker: 0, fallback: 0, forced: 0, market: 0 },
    means: null,
    meansWithheld: 'fewer than 100 closed pairs',
    ...over,
  };
}

function makeStatus() {
  return {
    state: {
      key: 'engine' as const,
      paused: false,
      killed: false,
      changedBy: null,
      changedAt: null,
      evaluateNowRequestedAt: null,
      flattenRequestedAt: null,
      flattenHandledAt: null,
      lastEvaluatedBarT: NOW - 60_000,
      heartbeatAt: NOW - 10_000,
      engineVersion: ENGINE_VERSION,
      leaseOwner: null,
      leaseAt: null,
    },
    heartbeatAgeMs: 10_000,
    books: TRADER_BOOKS.map((book) => ({ book, openPositions: 0, restingOrders: 0 })),
  };
}

function makeDemo() {
  return {
    state: {
      halted: false,
      haltReason: null,
      enabled: true,
      heartbeatAt: NOW - 10_000,
      lastReconcileOk: true,
    },
  };
}

function makeSignals() {
  return {
    state: {
      mode: 'live' as const,
      muted: false,
      lastError: null,
      heartbeatAt: NOW - 10_000,
    },
  };
}

function makeLive() {
  return {
    venues: [
      {
        venue: 'demo' as const,
        state: {
          halted: false,
          haltReason: null,
          enabled: false,
          heartbeatAt: NOW - 10_000,
          lastReconcileOk: true,
          nakedSymbols: [],
        },
      },
    ],
  };
}

describe('trader web views parallel reads', () => {
  let deps: ViewDeps;
  let inFlight: number;
  let maxInFlight: number;
  let recordedCommands: TraderCommand[];

  function setupMock(handler: (command: TraderCommand) => Promise<unknown> | unknown) {
    runTraderCommand.mockImplementation(async ({ command }: { command: TraderCommand }) => {
      recordedCommands.push(command);
      inFlight += 1;
      maxInFlight = Math.max(maxInFlight, inFlight);
      try {
        return await handler(command);
      } finally {
        inFlight -= 1;
      }
    });
  }

  function defaultAnswer(command: TraderCommand): unknown {
    switch (command.name) {
      case 'audit':
        if (command.kind === 'engine_start') {
          return [makeAudit({ t: NOW - 100_000, kind: 'engine_start', book: null, symbol: null })];
        }
        return [];
      case 'pairs':
        return makePairReport(command.signal);
      case 'status':
        return makeStatus();
      case 'demo':
        return makeDemo();
      case 'signals':
        return makeSignals();
      case 'live':
        return makeLive();
      case 'positions':
        return [];
      case 'orders':
        return [];
      default:
        throw new Error(`Unexpected command in test: ${command.name}`);
    }
  }

  beforeEach(() => {
    runTraderCommand.mockReset();
    deps = makeDeps();
    inFlight = 0;
    maxInFlight = 0;
    recordedCommands = [];
  });

  it('overview: the reads run side by side', async () => {
    setupMock(async (command) => {
      await delay(5);
      return defaultAnswer(command);
    });

    await buildView('overview', new URLSearchParams(), deps);
    expect(maxInFlight).toBe(WEB_READ_LANES);
  });

  it('the cap holds over simultaneous requests', async () => {
    setupMock(async (command) => {
      await delay(5);
      return defaultAnswer(command);
    });

    const outs = await Promise.all([
      buildView('overview', new URLSearchParams(), deps),
      buildView('overview', new URLSearchParams(), deps),
      buildView('overview', new URLSearchParams(), deps),
    ]);
    expect(outs).toHaveLength(3);
    expect(outs.every((o) => o !== undefined)).toBe(true);
    expect(maxInFlight).toBe(WEB_READ_LANES);
  });

  it('a rejected read frees its lane', async () => {
    setupMock(async (command) => {
      await delay(5);
      if (command.name === 'positions') throw new Error('positions read failed');
      return defaultAnswer(command);
    });

    await expect(buildView('overview', new URLSearchParams(), deps)).rejects.toThrow('positions read failed');
    // The reads that were queued behind the failed one still run: wait until none is in flight, twice.
    await vi.waitFor(() => expect(inFlight).toBe(0));
    await delay(10);
    await vi.waitFor(() => expect(inFlight).toBe(0));

    maxInFlight = 0;
    setupMock(async (command) => {
      await delay(5);
      return defaultAnswer(command);
    });

    await expect(buildView('overview', new URLSearchParams(), deps)).resolves.toBeDefined();
    expect(maxInFlight).toBe(WEB_READ_LANES);
  });

  it('overview: rows keep the order of TRADER_BOOKS whatever order the reads finish in', async () => {
    setupMock(async (command) => {
      if (command.name === 'positions' && command.status === 'open' && command.book) {
        const index = TRADER_BOOKS.indexOf(command.book);
        await delay((TRADER_BOOKS.length - index) * 2);
        return [makePosition(command.book, 'open', 0)];
      }
      await delay(1);
      return defaultAnswer(command);
    });

    const out = (await buildView('overview', new URLSearchParams(), deps)) as OverviewData;
    expect(out.openPositions.map((r) => r.position.book)).toEqual([...TRADER_BOOKS]);
    expect(out.books.map((b) => b.book)).toEqual([...TRADER_BOOKS]);
  });

  it('overview: the books that reach the read limit are named in TRADER_BOOKS order', async () => {
    setupMock(async (command) => {
      if (command.name === 'positions' && command.status === 'closed') {
        if (command.book === 't80') {
          await delay(1);
          return Array.from({ length: 1000 }, (_, i) => makePosition('t80', 'closed', i));
        }
        if (command.book === 'control') {
          await delay(15);
          return Array.from({ length: 1000 }, (_, i) => makePosition('control', 'closed', i));
        }
      }
      await delay(1);
      return defaultAnswer(command);
    });

    const out = (await buildView('overview', new URLSearchParams(), deps)) as OverviewData;
    expect(out.truncated).toBe(true);
    expect(out.truncatedBooks).toEqual(['control', 't80']);
  });

  it('pairs: closed pairs are summed over the segments and the report is the last segment\'s', async () => {
    const olderMeans = {
      n: 40,
      diff: 0.01,
      diffSd: 0.005,
      entryPrice: 0.001,
      exitPrice: 0.002,
      costs: 0.003,
      residual: 0.004,
      holdHours: 1,
      byDynamicEntry: { maker: { n: 40, diff: 0.01 } },
    };
    const newerMeans = {
      n: 70,
      diff: 0.05,
      diffSd: 0.02,
      entryPrice: 0.01,
      exitPrice: 0.02,
      costs: 0.01,
      residual: 0.01,
      holdHours: 2,
      byDynamicEntry: { maker: { n: 70, diff: 0.05 } },
    };

    const signalNames = Object.keys(PAIR_SIGNALS) as PairSignal[];
    setupMock(async (command) => {
      if (command.name === 'audit' && command.kind === 'engine_start') {
        return [
          makeAudit({ t: 100, kind: 'engine_start', engineVersion: ENGINE_VERSION, book: null, symbol: null }),
          makeAudit({ t: 200, kind: 'engine_start', engineVersion: ENGINE_VERSION - 1, book: null, symbol: null }),
          makeAudit({ t: 300, kind: 'engine_start', engineVersion: ENGINE_VERSION, book: null, symbol: null }),
        ];
      }
      if (command.name === 'pairs') {
        const index = signalNames.indexOf(command.signal);
        if (command.fromMs === 100) {
          await delay(20);
          return makePairReport(command.signal, { closedPairs: 40 + index, pairs: 42 + index, means: olderMeans, meansWithheld: null });
        }
        if (command.fromMs === 300) {
          await delay(1);
          return makePairReport(command.signal, { closedPairs: 70 + index, pairs: 73 + index, means: newerMeans, meansWithheld: null });
        }
      }
      return defaultAnswer(command);
    });

    const overview = (await buildView('overview', new URLSearchParams(), deps)) as OverviewData;
    const seenSignals = new Set<PairSignal>();
    for (const row of overview.books) {
      if (row.pairs !== null) {
        const index = signalNames.indexOf(row.pairs.signal);
        seenSignals.add(row.pairs.signal);
        expect(row.pairs.closed).toBe(110 + 2 * index);
      }
    }
    expect(seenSignals.size).toBeGreaterThan(1);

    const t80Book = (await buildView('book', new URLSearchParams('book=t80'), deps)) as BookData;
    expect(t80Book.pair?.closedPairs).toBe(110 + 2 * signalNames.indexOf('t80'));
    expect(t80Book.pair?.means).toEqual(newerMeans);

    const pc90Book = (await buildView('book', new URLSearchParams('book=pc90'), deps)) as BookData;
    expect(pc90Book.pair?.closedPairs).toBe(110 + 2 * signalNames.indexOf('pc90'));
    expect(pc90Book.pair?.means).toEqual(newerMeans);
  });

  it('overview: one audit read of 200 rows when they hold 20 events', async () => {
    const noiseKinds = ['evaluate', 'api_call', 'cli_call'] as const;
    const noiseSet = new Set<string>(noiseKinds);
    const rows = Array.from({ length: 200 }, (_, i) =>
      makeAudit({
        t: NOW - i * 1000,
        kind: i < 60 && i % 2 === 0 ? noiseKinds[(i / 2) % noiseKinds.length] : 'position_opened',
        detail: { n: i },
      })
    );
    setupMock(async (command) => {
      if (command.name === 'audit' && command.kind === undefined) {
        return rows;
      }
      return defaultAnswer(command);
    });

    const out = (await buildView('overview', new URLSearchParams(), deps)) as OverviewData;
    const auditCalls = recordedCommands.filter((c): c is Extract<TraderCommand, { name: 'audit' }> => c.name === 'audit' && !c.kind);
    expect(auditCalls).toHaveLength(1);
    expect(auditCalls[0].limit).toBe(200);
    const expected = rows.filter((r) => !noiseSet.has(r.kind)).slice(0, EVENTS_MAX);
    expect(out.events).toHaveLength(100);
    expect(out.events.map((e) => e.t)).toEqual(expected.map((e) => e.t));
    expect(out.events.map((e) => e.detail)).toEqual(expected.map((e) => e.detail));
  });

  it('overview: the full window is read when the first 200 rows hold fewer than 20 events', async () => {
    const noiseKinds = ['evaluate', 'api_call', 'cli_call'] as const;
    const noiseSet = new Set<string>(noiseKinds);
    const first200 = Array.from({ length: 200 }, (_, i) =>
      makeAudit({
        t: NOW - i * 1000,
        kind: i % 20 === 5 ? 'position_opened' : noiseKinds[i % noiseKinds.length],
        detail: { n: i },
      })
    );
    const extra30 = Array.from({ length: 30 }, (_, i) =>
      makeAudit({
        t: NOW - (200 + i) * 1000,
        kind: i % 2 === 0 ? 'position_opened' : noiseKinds[i % noiseKinds.length],
        detail: { n: 200 + i },
      })
    );
    const fullWindow = [...first200, ...extra30];

    setupMock(async (command) => {
      if (command.name === 'audit' && command.kind === undefined) {
        return command.limit === 200 ? first200 : fullWindow;
      }
      return defaultAnswer(command);
    });

    const out = (await buildView('overview', new URLSearchParams(), deps)) as OverviewData;
    const auditCalls = recordedCommands.filter((c): c is Extract<TraderCommand, { name: 'audit' }> => c.name === 'audit' && !c.kind);
    expect(auditCalls.map((c) => c.limit)).toEqual([200, 1000]);
    const expected = fullWindow.filter((r) => !noiseSet.has(r.kind)).slice(0, EVENTS_MAX);
    expect(out.events).toHaveLength(25);
    expect(out.events.map((e) => e.t)).toEqual(expected.map((e) => e.t));
    expect(out.events.map((e) => e.detail)).toEqual(expected.map((e) => e.detail));
  });

  it('overview: a short audit log is read once', async () => {
    const noiseSet = new Set<string>(['evaluate', 'api_call', 'cli_call']);
    const shortKinds = ['evaluate', 'position_opened', 'api_call', 'position_opened', 'cli_call', 'position_opened', 'position_opened', 'position_opened'] as const;
    const shortRows = shortKinds.map((kind, i) => makeAudit({ t: NOW - i * 1000, kind, detail: { n: i } }));
    setupMock(async (command) => {
      if (command.name === 'audit' && command.kind === undefined) {
        return shortRows;
      }
      return defaultAnswer(command);
    });

    const out = (await buildView('overview', new URLSearchParams(), deps)) as OverviewData;
    const auditCalls = recordedCommands.filter((c): c is Extract<TraderCommand, { name: 'audit' }> => c.name === 'audit' && !c.kind);
    expect(auditCalls).toHaveLength(1);
    expect(auditCalls[0].limit).toBe(200);
    const expected = shortRows.filter((r) => !noiseSet.has(r.kind));
    expect(out.events).toHaveLength(5);
    expect(out.events.map((e) => e.t)).toEqual(expected.map((e) => e.t));
    expect(out.events.map((e) => e.detail)).toEqual(expected.map((e) => e.detail));
  });

  it('positions: a bad status is refused before any read', async () => {
    setupMock(async (command) => defaultAnswer(command));

    await expect(buildView('positions', new URLSearchParams('status=bogus'), deps)).rejects.toBeInstanceOf(ViewParamError);
    expect(runTraderCommand).not.toHaveBeenCalled();
  });

  it('the open rows are read before the closed rows', async () => {
    const timings: { status: 'open' | 'closed' | undefined; start: number; end: number }[] = [];
    runTraderCommand.mockImplementation(async ({ command }: { command: TraderCommand }) => {
      const start = performance.now();
      inFlight += 1;
      maxInFlight = Math.max(maxInFlight, inFlight);
      try {
        if (command.name === 'positions') {
          await delay(5);
        }
        return defaultAnswer(command);
      } finally {
        inFlight -= 1;
        if (command.name === 'positions') {
          timings.push({ status: command.status, start, end: performance.now() });
        }
      }
    });

    for (const [view, params] of [
      ['overview', new URLSearchParams()],
      ['positions', new URLSearchParams()],
      ['book', new URLSearchParams('book=control')],
    ] as const) {
      timings.length = 0;
      await buildView(view, params, deps);
      const openEnds = timings.filter((t) => t.status === 'open').map((t) => t.end);
      const closedStarts = timings.filter((t) => t.status === 'closed').map((t) => t.start);
      expect(openEnds.length).toBeGreaterThan(0);
      expect(closedStarts.length).toBeGreaterThan(0);
      expect(Math.min(...closedStarts)).toBeGreaterThanOrEqual(Math.max(...openEnds));
    }
  });

  it('with pairCache, two overview builds 30 s apart issue each (signal, segment) pairs read once', async () => {
    let nowMs = NOW;
    deps.now = () => nowMs;
    deps.pairCache = createPairReportCache();
    setupMock(async (command) => defaultAnswer(command));

    await buildView('overview', new URLSearchParams(), deps);
    const firstPairs = recordedCommands.filter((c) => c.name === 'pairs').length;
    expect(firstPairs).toBeGreaterThan(0);

    nowMs = NOW + 30_000;
    recordedCommands.length = 0;
    await buildView('overview', new URLSearchParams(), deps);
    expect(recordedCommands.filter((c) => c.name === 'pairs')).toHaveLength(0);
  });

  it('with pairCache, a rollback gives two segments two distinct keys, each read once', async () => {
    deps.pairCache = createPairReportCache();
    setupMock(async (command) => {
      if (command.name === 'audit' && command.kind === 'engine_start') {
        return [
          makeAudit({ t: 100, kind: 'engine_start', engineVersion: ENGINE_VERSION, book: null, symbol: null }),
          makeAudit({ t: 200, kind: 'engine_start', engineVersion: ENGINE_VERSION - 1, book: null, symbol: null }),
          makeAudit({ t: 300, kind: 'engine_start', engineVersion: ENGINE_VERSION, book: null, symbol: null }),
        ];
      }
      return defaultAnswer(command);
    });

    await buildView('overview', new URLSearchParams(), deps);
    const signalCount = Object.keys(PAIR_SIGNALS).length;
    expect(recordedCommands.filter((c) => c.name === 'pairs')).toHaveLength(2 * signalCount);

    recordedCommands.length = 0;
    await buildView('overview', new URLSearchParams(), deps);
    expect(recordedCommands.filter((c) => c.name === 'pairs')).toHaveLength(0);
  });

  it('without pairCache both builds issue all reads', async () => {
    setupMock(async (command) => defaultAnswer(command));

    await buildView('overview', new URLSearchParams(), deps);
    const firstPairs = recordedCommands.filter((c) => c.name === 'pairs').length;
    recordedCommands.length = 0;
    await buildView('overview', new URLSearchParams(), deps);
    expect(recordedCommands.filter((c) => c.name === 'pairs')).toHaveLength(firstPairs);
  });
});
