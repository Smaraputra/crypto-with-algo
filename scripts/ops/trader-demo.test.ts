// @vitest-environment node
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import mongoose from 'mongoose';
import { MongoMemoryServer } from 'mongodb-memory-server';
import {
  readDemoEnv,
  demoFollowerConfig,
  demoWiring,
  buildFollowerStore,
  runPreflight,
  type PreflightVenue,
} from './trader-demo';
import { SIGNAL_SYMBOLS } from '@/lib/signals/signal-symbols';
import {
  DemoFollower,
  type FollowerDeps,
  type FollowerStore,
  type FollowerVenue,
} from '@/lib/trader/demo/follower';
import { DEMO_BOOK, type TraderDemoOrderRecord } from '@/lib/trader/demo/types';
import {
  ensureTraderIndexes,
  insertOrder,
  insertFill,
  insertPosition,
} from '@/lib/trader/store';
import * as traderStore from '@/lib/trader/store';
import { ensureDemoIndexes } from '@/lib/trader/demo/store';
import type {
  TraderOrderRecord,
  TraderFillRecord,
  TraderPositionRecord,
} from '@/lib/trader/types';

describe('scripts/ops/trader-demo.test.ts', () => {
  describe('test 1: readDemoEnv parses env correctly and enforces exact values', () => {
    it('evaluates enabled, hasKeys, and tickMs with default and edge values', () => {
      // enabled: true only for exactly 'true'
      const baseKeys = {
        BINANCE_DEMO_API_KEY: 'test-key',
        BINANCE_DEMO_API_SECRET: 'test-secret',
      };

      expect(readDemoEnv({ ...baseKeys, TRADER_DEMO_ENABLED: 'true' }).enabled).toBe(true);
      expect(readDemoEnv({ ...baseKeys, TRADER_DEMO_ENABLED: 'TRUE' }).enabled).toBe(false);
      expect(readDemoEnv({ ...baseKeys, TRADER_DEMO_ENABLED: '1' }).enabled).toBe(false);
      expect(readDemoEnv({ ...baseKeys, TRADER_DEMO_ENABLED: ' true' }).enabled).toBe(false);
      expect(readDemoEnv({ ...baseKeys, TRADER_DEMO_ENABLED: 'yes' }).enabled).toBe(false);
      expect(readDemoEnv({ ...baseKeys, TRADER_DEMO_ENABLED: '' }).enabled).toBe(false);
      expect(readDemoEnv({ ...baseKeys, TRADER_DEMO_ENABLED: undefined }).enabled).toBe(false);

      // hasKeys needs both key variables non-empty
      expect(readDemoEnv({ BINANCE_DEMO_API_KEY: 'k', BINANCE_DEMO_API_SECRET: 's' }).hasKeys).toBe(true);
      expect(readDemoEnv({ BINANCE_DEMO_API_KEY: 'k', BINANCE_DEMO_API_SECRET: '' }).hasKeys).toBe(false);
      expect(readDemoEnv({ BINANCE_DEMO_API_KEY: '', BINANCE_DEMO_API_SECRET: 's' }).hasKeys).toBe(false);
      expect(readDemoEnv({ BINANCE_DEMO_API_KEY: 'k' }).hasKeys).toBe(false);
      expect(readDemoEnv({ BINANCE_DEMO_API_SECRET: 's' }).hasKeys).toBe(false);
      expect(readDemoEnv({}).hasKeys).toBe(false);

      // tickMs defaults to 1000, accepts '250' and '60000', empty string is default
      expect(readDemoEnv({}).tickMs).toBe(1000);
      expect(readDemoEnv({ TRADER_DEMO_TICK_MS: '' }).tickMs).toBe(1000);
      expect(readDemoEnv({ TRADER_DEMO_TICK_MS: '250' }).tickMs).toBe(250);
      expect(readDemoEnv({ TRADER_DEMO_TICK_MS: '60000' }).tickMs).toBe(60000);

      // RangeError for '249', '60001', '1.5', 'abc'
      expect(() => readDemoEnv({ TRADER_DEMO_TICK_MS: '249' })).toThrow(RangeError);
      expect(() => readDemoEnv({ TRADER_DEMO_TICK_MS: '60001' })).toThrow(RangeError);
      expect(() => readDemoEnv({ TRADER_DEMO_TICK_MS: '1.5' })).toThrow(RangeError);
      expect(() => readDemoEnv({ TRADER_DEMO_TICK_MS: 'abc' })).toThrow(RangeError);
    });
  });

  describe('test 2: readDemoEnv never returns or throws a key value in error messages', () => {
    it('ensures keys are never leaked in error messages', () => {
      const sensitiveKey = 'SUPER_SECRET_BINANCE_DEMO_KEY_XYZ';
      const sensitiveSecret = 'SUPER_SECRET_BINANCE_DEMO_SECRET_XYZ';

      try {
        readDemoEnv({
          BINANCE_DEMO_API_KEY: sensitiveKey,
          BINANCE_DEMO_API_SECRET: sensitiveSecret,
          TRADER_DEMO_TICK_MS: 'invalid-tick-val',
        });
        expect.unreachable('expected readDemoEnv to throw');
      } catch (err) {
        expect(err).toBeInstanceOf(RangeError);
        const message = (err as Error).message;
        expect(message).not.toContain(sensitiveKey);
        expect(message).not.toContain(sensitiveSecret);
        expect(message).toContain('TRADER_DEMO_TICK_MS');
      }
    });
  });

  describe('test 3: demoFollowerConfig returns valid configuration and DemoFollower constructs without throwing', () => {
    it('builds config with required limits and constructs DemoFollower', () => {
      const cfgTrue = demoFollowerConfig(true);
      expect(cfgTrue.enabled).toBe(true);
      expect(cfgTrue.allowedSymbols).toEqual([...SIGNAL_SYMBOLS]);
      expect(cfgTrue.allowedSymbols).toHaveLength(10);
      expect(cfgTrue.maxOrderNotional).toBe(250);
      expect(cfgTrue.maxEntryLagMs).toBe(30_000);
      expect(cfgTrue.claimStaleMs).toBe(60_000);
      expect(cfgTrue.settleMs).toBe(5_000);
      expect(cfgTrue.maxSendDelayMs).toBe(5_000);
      expect(cfgTrue.orphanHaltMs).toBe(600_000);
      expect(cfgTrue.lookbackMs).toBe(7 * 86_400_000);
      // The follower trusts a "no such order" answer only after the backoff, and the touch read
      // plus the order call plus the venue's receive window can take 10 s + 10 s + 5 s.
      expect(cfgTrue.retryBackoffMs).toBeGreaterThanOrEqual(25_000);

      const cfgFalse = demoFollowerConfig(false);
      expect(cfgFalse.enabled).toBe(false);

      const dummyDeps: FollowerDeps = {
        venue: {} as unknown as FollowerVenue,
        store: {} as unknown as FollowerStore,
        filters: () => new Map(),
        instanceId: 'test-instance-1234',
        engineVersion: 1,
        monotonicMs: () => 100,
        newId: () => '00000000-0000-4000-9000-000000000001',
        log: () => {},
      };

      expect(() => new DemoFollower(cfgTrue, dummyDeps)).not.toThrow();
      expect(() => new DemoFollower(cfgFalse, dummyDeps)).not.toThrow();
    });
  });

  describe('test 4: runPreflight passes on a good account and configures isolated margin at 1x for free symbols', () => {
    it('runs preflight checks and configures free symbols in order', async () => {
      const calls: string[] = [];
      const venue: PreflightVenue = {
        permissions: vi.fn().mockResolvedValue({ canTrade: true, feeTier: 0, multiAssetsMargin: false }),
        isOneWayMode: vi.fn().mockResolvedValue(true),
        openPositions: vi.fn().mockResolvedValue([{ symbol: 'ETHUSDT' }]),
        setMarginType: vi.fn().mockImplementation(async (symbol, marginType) => {
          calls.push(`setMarginType:${symbol}:${marginType}`);
        }),
        setLeverage: vi.fn().mockImplementation(async (symbol, leverage) => {
          calls.push(`setLeverage:${symbol}:${leverage}`);
        }),
      };

      const res = await runPreflight(venue, {
        enabled: true,
        symbols: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'],
        log: vi.fn(),
      });

      expect(res).toEqual({ ok: true });
      expect(venue.permissions).toHaveBeenCalledTimes(1);
      expect(venue.isOneWayMode).toHaveBeenCalledTimes(1);
      expect(venue.openPositions).toHaveBeenCalledTimes(1);
      // ETHUSDT is held, so only BTCUSDT and SOLUSDT should be configured in order: marginType then leverage
      expect(calls).toEqual([
        'setMarginType:BTCUSDT:ISOLATED',
        'setLeverage:BTCUSDT:1',
        'setMarginType:SOLUSDT:ISOLATED',
        'setLeverage:SOLUSDT:1',
      ]);
    });
  });

  describe('test 5: runPreflight with enabled: false calls no write method and does not call openPositions', () => {
    it('skips openPositions and margin/leverage setup when disabled', async () => {
      const venue: PreflightVenue = {
        permissions: vi.fn().mockResolvedValue({ canTrade: true, feeTier: 0, multiAssetsMargin: false }),
        isOneWayMode: vi.fn().mockResolvedValue(true),
        openPositions: vi.fn().mockResolvedValue([]),
        setMarginType: vi.fn(),
        setLeverage: vi.fn(),
      };

      const res = await runPreflight(venue, {
        enabled: false,
        symbols: ['BTCUSDT', 'ETHUSDT'],
        log: vi.fn(),
      });

      expect(res).toEqual({ ok: true });
      expect(venue.permissions).toHaveBeenCalledTimes(1);
      expect(venue.isOneWayMode).toHaveBeenCalledTimes(1);
      expect(venue.openPositions).not.toHaveBeenCalled();
      expect(venue.setMarginType).not.toHaveBeenCalled();
      expect(venue.setLeverage).not.toHaveBeenCalled();
    });
  });

  describe('test 6: runPreflight handles failure reasons and venue errors without rejecting', () => {
    it('returns structured reasons on account issues or call errors', async () => {
      // canTrade false
      const venueNoTrade: PreflightVenue = {
        permissions: vi.fn().mockResolvedValue({ canTrade: false, feeTier: 0, multiAssetsMargin: false }),
        isOneWayMode: vi.fn().mockResolvedValue(true),
        openPositions: vi.fn().mockResolvedValue([]),
        setMarginType: vi.fn(),
        setLeverage: vi.fn(),
      };
      const resNoTrade = await runPreflight(venueNoTrade, { enabled: true, symbols: ['BTCUSDT'], log: vi.fn() });
      expect(resNoTrade).toEqual({ ok: false, reason: 'cannot_trade', detail: expect.any(String) });

      // multiAssetsMargin true
      const venueMultiAsset: PreflightVenue = {
        permissions: vi.fn().mockResolvedValue({ canTrade: true, feeTier: 0, multiAssetsMargin: true }),
        isOneWayMode: vi.fn().mockResolvedValue(true),
        openPositions: vi.fn().mockResolvedValue([]),
        setMarginType: vi.fn(),
        setLeverage: vi.fn(),
      };
      const resMultiAsset = await runPreflight(venueMultiAsset, { enabled: true, symbols: ['BTCUSDT'], log: vi.fn() });
      expect(resMultiAsset).toEqual({ ok: false, reason: 'multi_assets_margin', detail: expect.any(String) });

      // hedge mode (isOneWayMode false)
      const venueHedge: PreflightVenue = {
        permissions: vi.fn().mockResolvedValue({ canTrade: true, feeTier: 0, multiAssetsMargin: false }),
        isOneWayMode: vi.fn().mockResolvedValue(false),
        openPositions: vi.fn().mockResolvedValue([]),
        setMarginType: vi.fn(),
        setLeverage: vi.fn(),
      };
      const resHedge = await runPreflight(venueHedge, { enabled: true, symbols: ['BTCUSDT'], log: vi.fn() });
      expect(resHedge).toEqual({ ok: false, reason: 'hedge_mode', detail: expect.any(String) });

      // throwing permissions (venue_error)
      const venuePermThrows: PreflightVenue = {
        permissions: vi.fn().mockRejectedValue(new Error('binance connection reset')),
        isOneWayMode: vi.fn().mockResolvedValue(true),
        openPositions: vi.fn().mockResolvedValue([]),
        setMarginType: vi.fn(),
        setLeverage: vi.fn(),
      };
      const resPermThrows = await runPreflight(venuePermThrows, { enabled: true, symbols: ['BTCUSDT'], log: vi.fn() });
      expect(resPermThrows).toEqual({
        ok: false,
        reason: 'venue_error',
        detail: 'binance connection reset',
      });

      // throwing setLeverage (margin_setup_failed, and no further symbol is touched)
      const calls: string[] = [];
      const venueLevThrows: PreflightVenue = {
        permissions: vi.fn().mockResolvedValue({ canTrade: true, feeTier: 0, multiAssetsMargin: false }),
        isOneWayMode: vi.fn().mockResolvedValue(true),
        openPositions: vi.fn().mockResolvedValue([]),
        setMarginType: vi.fn().mockImplementation(async (s) => {
          calls.push(`setMarginType:${s}`);
        }),
        setLeverage: vi.fn().mockImplementation(async (s) => {
          calls.push(`setLeverage:${s}`);
          throw new Error('leverage error on venue');
        }),
      };
      const resLevThrows = await runPreflight(venueLevThrows, {
        enabled: true,
        symbols: ['BTCUSDT', 'SOLUSDT'],
        log: vi.fn(),
      });
      expect(resLevThrows).toEqual({
        ok: false,
        reason: 'margin_setup_failed',
        detail: 'leverage error on venue',
      });
      expect(calls).toEqual(['setMarginType:BTCUSDT', 'setLeverage:BTCUSDT']);
    });
  });

  describe('test 7: buildFollowerStore binds paper reads and demo store methods against mongodb-memory-server', () => {
    let mongoServer: MongoMemoryServer;

    beforeAll(async () => {
      mongoServer = await MongoMemoryServer.create();
      await mongoose.connect(mongoServer.getUri());
    }, 30_000);

    afterAll(async () => {
      await mongoose.disconnect();
      await mongoServer.stop();
    });

    beforeEach(async () => {
      await mongoose.connection.db?.dropDatabase();
      await ensureTraderIndexes();
      await ensureDemoIndexes();
    });

    it('implements listPaperOrders, getPaperFill, listPaperOpenSymbols, demo store operations, and onTruncated', async () => {
      const onTruncated = vi.fn();
      const followerStore = buildFollowerStore(onTruncated);

      // Seed two filled paper orders of control, one resting of control, one filled of manual
      const order1: TraderOrderRecord = {
        orderId: 'ord-ctrl-filled-1',
        book: 'control',
        engineVersion: 1,
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'buy',
        type: 'market',
        role: 'entry',
        limitPrice: null,
        qty: 0.1,
        status: 'filled',
        positionId: null,
        signalBarT: 1000,
        replacesOrderId: null,
        reason: 'entry',
        createdAt: 1000,
        expiresAt: null,
        closedAt: 1000,
        closeReason: 'filled',
      };
      const order2: TraderOrderRecord = {
        orderId: 'ord-ctrl-filled-2',
        book: 'control',
        engineVersion: 1,
        ruleId: 'r1',
        symbol: 'SOLUSDT',
        side: 'buy',
        type: 'market',
        role: 'entry',
        limitPrice: null,
        qty: 1,
        status: 'filled',
        positionId: null,
        signalBarT: 2000,
        replacesOrderId: null,
        reason: 'entry',
        createdAt: 2000,
        expiresAt: null,
        closedAt: 2000,
        closeReason: 'filled',
      };
      const orderResting: TraderOrderRecord = {
        orderId: 'ord-ctrl-resting',
        book: 'control',
        engineVersion: 1,
        ruleId: 'r1',
        symbol: 'ETHUSDT',
        side: 'buy',
        type: 'limit',
        role: 'entry',
        limitPrice: 2000,
        qty: 1,
        status: 'resting',
        positionId: null,
        signalBarT: 3000,
        replacesOrderId: null,
        reason: 'entry',
        createdAt: 3000,
        expiresAt: null,
        closedAt: null,
        closeReason: null,
      };
      const orderManual: TraderOrderRecord = {
        orderId: 'ord-manual-filled',
        book: 'manual',
        engineVersion: 1,
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'buy',
        type: 'market',
        role: 'entry',
        limitPrice: null,
        qty: 0.5,
        status: 'filled',
        positionId: null,
        signalBarT: 4000,
        replacesOrderId: null,
        reason: 'manual entry',
        createdAt: 4000,
        expiresAt: null,
        closedAt: 4000,
        closeReason: 'filled',
      };

      await insertOrder(order1);
      await insertOrder(order2);
      await insertOrder(orderResting);
      await insertOrder(orderManual);

      const paperOrders = await followerStore.listPaperOrders({ fromMs: 0 });
      expect(paperOrders).toHaveLength(2);
      const returnedIds = paperOrders.map((o) => o.orderId).sort();
      expect(returnedIds).toEqual(['ord-ctrl-filled-1', 'ord-ctrl-filled-2']);

      // getPaperFill: returns fill of order, null for order without one
      const fill1: TraderFillRecord = {
        fillId: 'fill-100',
        orderId: 'ord-ctrl-filled-1',
        book: 'control',
        engineVersion: 1,
        symbol: 'BTCUSDT',
        side: 'buy',
        price: 50000,
        qty: 0.1,
        fee: 0.05,
        liquidity: 'taker',
        t: 1005,
        bid: 49999,
        ask: 50001,
      };
      await insertFill(fill1);

      const fillFound = await followerStore.getPaperFill('ord-ctrl-filled-1');
      expect(fillFound).not.toBeNull();
      expect(fillFound?.fillId).toBe('fill-100');

      const fillMissing = await followerStore.getPaperFill('ord-ctrl-filled-2');
      expect(fillMissing).toBeNull();

      // listPaperOpenSymbols: seed open control position in XRPUSDT, closed control in BTCUSDT, open manual in ETHUSDT
      const posControlOpen: TraderPositionRecord = {
        positionId: 'pos-ctrl-open',
        book: 'control',
        engineVersion: 1,
        ruleId: 'r1',
        symbol: 'XRPUSDT',
        side: 'long',
        qty: 100,
        entryPrice: 0.5,
        entryT: 1000,
        leverage: 1,
        liquidationPrice: null,
        exitPlan: { timeStopAt: 50000, stopPrice: 0.45 },
        status: 'open',
        exitPrice: null,
        exitT: null,
        exitReason: null,
        fees: 0,
        funding: 0,
        realisedPnl: null,
      };
      const posControlClosed: TraderPositionRecord = {
        positionId: 'pos-ctrl-closed',
        book: 'control',
        engineVersion: 1,
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'long',
        qty: 0.1,
        entryPrice: 50000,
        entryT: 1000,
        leverage: 1,
        liquidationPrice: null,
        exitPlan: { timeStopAt: 50000, stopPrice: 45000 },
        status: 'closed',
        exitPrice: 55000,
        exitT: 2000,
        exitReason: 'tp',
        fees: 0,
        funding: 0,
        realisedPnl: 500,
      };
      const posManualOpen: TraderPositionRecord = {
        positionId: 'pos-manual-open',
        book: 'manual',
        engineVersion: 1,
        ruleId: 'r1',
        symbol: 'ETHUSDT',
        side: 'long',
        qty: 1,
        entryPrice: 2000,
        entryT: 1000,
        leverage: 1,
        liquidationPrice: null,
        exitPlan: { timeStopAt: 50000, stopPrice: 1800 },
        status: 'open',
        exitPrice: null,
        exitT: null,
        exitReason: null,
        fees: 0,
        funding: 0,
        realisedPnl: null,
      };

      await insertPosition(posControlOpen);
      await insertPosition(posControlClosed);
      await insertPosition(posManualOpen);

      const openSymbols = await followerStore.listPaperOpenSymbols();
      expect(openSymbols).toEqual(['XRPUSDT']);

      // insertDemoOrder and getDemoState are the demo store's
      const demoOrderRow: TraderDemoOrderRecord = {
        paperOrderId: 'ord-ctrl-filled-1',
        paperPositionId: 'pos-ctrl-open',
        book: DEMO_BOOK,
        engineVersion: 1,
        symbol: 'BTCUSDT',
        side: 'buy',
        role: 'entry',
        clientOrderId: 'co-demo-test-1',
        paperQty: 0.1,
        paperPrice: 50000,
        paperT: 1000,
        qty: 0.1,
        reduceOnly: false,
        status: 'pending',
        reason: null,
        venueCode: null,
        venueOrderId: null,
        venueStatus: null,
        executedQty: null,
        avgPrice: null,
        commission: null,
        venueBid: null,
        venueAsk: null,
        attempts: 0,
        claimedBy: null,
        claimedAt: null,
        sentAt: null,
        venueT: null,
        late: false,
        createdAt: 1000,
        updatedAt: 1000,
      };

      const inserted = await followerStore.insertDemoOrder(demoOrderRow);
      expect(inserted).toBe(true);

      const demoOrders = await followerStore.getDemoOrdersByPaperIds(['ord-ctrl-filled-1']);
      expect(demoOrders).toHaveLength(1);
      expect(demoOrders[0].clientOrderId).toBe('co-demo-test-1');

      const demoState = await followerStore.getDemoState();
      expect(demoState.key).toBe('demo');
      expect(demoState.halted).toBe(false);

      // onTruncated is called when listPaperOrders gets 1000 rows back and not for 999
      const listOrdersSpy = vi.spyOn(traderStore, 'listOrders');
      listOrdersSpy.mockResolvedValueOnce(new Array(999).fill(order1));
      await followerStore.listPaperOrders({ fromMs: 0 });
      expect(onTruncated).not.toHaveBeenCalled();

      listOrdersSpy.mockResolvedValueOnce(new Array(1000).fill(order1));
      await followerStore.listPaperOrders({ fromMs: 0 });
      expect(onTruncated).toHaveBeenCalledTimes(1);
      listOrdersSpy.mockRestore();
    });

    it('listPaperOrders leaves out an order created before fromMs (review 2026-11-16)', async () => {
      const followerStore = buildFollowerStore();
      const base: TraderOrderRecord = {
        orderId: 'ord-old',
        book: 'control',
        engineVersion: 1,
        ruleId: 'r1',
        symbol: 'BTCUSDT',
        side: 'buy',
        type: 'market',
        role: 'entry',
        limitPrice: null,
        qty: 0.1,
        status: 'filled',
        positionId: null,
        signalBarT: 1000,
        replacesOrderId: null,
        reason: 'entry',
        createdAt: 1000,
        expiresAt: null,
        closedAt: 1000,
        closeReason: 'filled',
      };
      await insertOrder(base);
      await insertOrder({ ...base, orderId: 'ord-new', createdAt: 2000, closedAt: 2000 });
      expect((await followerStore.listPaperOrders({ fromMs: 1500 })).map((o) => o.orderId)).toEqual(['ord-new']);
      expect((await followerStore.listPaperOrders({ fromMs: 2000 })).map((o) => o.orderId)).toEqual(['ord-new']);
      expect(await followerStore.listPaperOrders({ fromMs: 2001 })).toEqual([]);
      expect((await followerStore.listPaperOrders({ fromMs: 0 })).map((o) => o.orderId).sort()).toEqual([
        'ord-new',
        'ord-old',
      ]);
    });
  });

  describe('test 8: trader-demo file can be imported without starting anything', () => {
    it('imports cleanly without running background jobs or network/db connections', async () => {
      const mod = await import('./trader-demo');
      expect(mod.readDemoEnv).toBeDefined();
      expect(mod.demoFollowerConfig).toBeDefined();
      expect(mod.buildFollowerStore).toBeDefined();
      expect(mod.runPreflight).toBeDefined();
    });
  });

  describe('review 2026-11-16', () => {
    const KEYS = { BINANCE_DEMO_API_KEY: 'k'.repeat(16), BINANCE_DEMO_API_SECRET: 's'.repeat(16) };

    it('9. only the exact string true enables: a trailing space, a newline and quotes do not', () => {
      for (const v of ['true ', ' true', 'true\n', 'true\r\n', '"true"', "'true'", 'True', 'TRUE', 'yes', '1', 'on']) {
        expect(readDemoEnv({ ...KEYS, TRADER_DEMO_ENABLED: v }).enabled, JSON.stringify(v)).toBe(false);
      }
      expect(readDemoEnv({ ...KEYS, TRADER_DEMO_ENABLED: 'true' }).enabled).toBe(true);
    });

    it('10. the tick length must be digits only', () => {
      for (const v of ['1000ms', '1e3', '0x400', ' 1000', '1000 ', '+1000', '-1000', '1000.0']) {
        expect(() => readDemoEnv({ ...KEYS, TRADER_DEMO_TICK_MS: v }), JSON.stringify(v)).toThrow(RangeError);
      }
      expect(readDemoEnv({ ...KEYS, TRADER_DEMO_TICK_MS: '1000' }).tickMs).toBe(1000);
    });

    it('11. demoWiring turns the client, the follower and the preflight on together, and only for an enabled env', () => {
      for (const v of [undefined, '', 'false', 'TRUE', 'true ', '1']) {
        const w = demoWiring(readDemoEnv({ ...KEYS, TRADER_DEMO_ENABLED: v }));
        expect(w.clientOptions, JSON.stringify(v)).toEqual({ writesEnabled: false });
        expect(w.followerConfig.enabled, JSON.stringify(v)).toBe(false);
        expect(w.preflightEnabled, JSON.stringify(v)).toBe(false);
      }
      const on = demoWiring(readDemoEnv({ ...KEYS, TRADER_DEMO_ENABLED: 'true' }));
      expect(on.clientOptions).toEqual({ writesEnabled: true });
      expect(on.followerConfig.enabled).toBe(true);
      expect(on.preflightEnabled).toBe(true);
      expect(on.followerConfig).toEqual(demoFollowerConfig(true));
      // A value that is not the boolean true is never read as on.
      const odd = demoWiring({ enabled: 'true' as unknown as boolean, hasKeys: true, tickMs: 1000 });
      expect(odd.clientOptions.writesEnabled).toBe(false);
      expect(odd.followerConfig.enabled).toBe(false);
      expect(odd.preflightEnabled).toBe(false);
    });

    function goodVenue(over: Partial<PreflightVenue> = {}): PreflightVenue {
      return {
        permissions: vi.fn().mockResolvedValue({ canTrade: true, feeTier: 0, multiAssetsMargin: false }),
        isOneWayMode: vi.fn().mockResolvedValue(true),
        openPositions: vi.fn().mockResolvedValue([]),
        setMarginType: vi.fn().mockResolvedValue(undefined),
        setLeverage: vi.fn().mockResolvedValue(undefined),
        ...over,
      };
    }

    it('12. a failing position read is a venue error and no account setting is changed', async () => {
      const venue = goodVenue({ openPositions: vi.fn().mockRejectedValue(new Error('down')) });
      const res = await runPreflight(venue, { enabled: true, symbols: ['BTCUSDT', 'SOLUSDT'], log: vi.fn() });
      expect(res).toEqual({ ok: false, reason: 'venue_error', detail: 'down' });
      expect(venue.setMarginType).not.toHaveBeenCalled();
      expect(venue.setLeverage).not.toHaveBeenCalled();
    });

    it('13. a stop ends the account setup before the next coin', async () => {
      let stop = false;
      const venue = goodVenue({
        setLeverage: vi.fn().mockImplementation(async () => {
          stop = true;
        }),
      });
      const res = await runPreflight(venue, {
        enabled: true,
        symbols: ['BTCUSDT', 'SOLUSDT', 'XRPUSDT'],
        log: vi.fn(),
        shouldStop: () => stop,
      });
      expect(res.ok).toBe(false);
      expect(venue.setMarginType).toHaveBeenCalledTimes(1);
      expect(venue.setLeverage).toHaveBeenCalledTimes(1);
    });
  });
});
