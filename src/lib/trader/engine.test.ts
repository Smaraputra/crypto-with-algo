// @vitest-environment node
import * as fs from 'node:fs';
import * as path from 'node:path';
import { describe, expect, it, vi } from 'vitest';
import { PaperBroker } from './paper-broker';
import { CONTROL_RULE } from './rules';
import { P1A_RULE, type TailRuleConfig } from './rules-tail';
import {
  type TraderBook,
  type TraderOrderRecord,
  type TraderPositionRecord,
  type TraderReadingRecord,
  type TraderStatePatch,
} from './types';
import type { EngineConfig } from './engine';
import { EngineLeaseHeldError, EngineLeaseLostError, READING_TOLERANCE, TraderEngine } from './engine';
import { SCORER_CONFIG_VERSION } from '@/lib/signals/config-version';
import type { PerpScoreOutcome } from './perp-score';
import { FakeEngineStore, makeTestSetup } from '@/test/trader-engine-fakes';

describe('TraderEngine', () => {
  const T = Date.UTC(2026, 10, 16, 0); // bar close time
  const barT = T - 14_400_000; // bar open time

  it('Constructor: RangeError for invalid parameters', () => {
    const setup = makeTestSetup();

    // empty symbols
    expect(() => new TraderEngine({ ...setup.config, symbols: [] }, setup.deps)).toThrow(RangeError);

    // repeated symbol
    expect(() => new TraderEngine({ ...setup.config, symbols: ['BTCUSDT', 'BTCUSDT'] }, setup.deps)).toThrow(RangeError);

    // repeated book
    expect(
      () =>
        new TraderEngine(
          {
            ...setup.config,
            books: [setup.config.books[0], setup.config.books[0]],
          },
          setup.deps
        )
    ).toThrow(RangeError);

    // evaluateDelayMs: 0
    expect(() => new TraderEngine({ ...setup.config, evaluateDelayMs: 0 }, setup.deps)).toThrow(RangeError);

    // rule configured on the wrong book
    expect(
      () =>
        new TraderEngine(
          {
            ...setup.config,
            books: [
              {
                ...setup.config.books[0],
                book: 'manual',
                rule: { ...CONTROL_RULE, book: 'control' },
              },
            ],
          },
          setup.deps
        )
    ).toThrow(RangeError);

    // book with margin.leverage: 2 (message says margin availability check not implemented)
    expect(
      () =>
        new TraderEngine(
          {
            ...setup.config,
            books: [
              {
                ...setup.config.books[0],
                margin: { ...setup.config.books[0].margin, leverage: 2 },
              },
            ],
          },
          setup.deps
        )
    ).toThrow(RangeError);

    // unknown interval
    expect(() => new TraderEngine({ ...setup.config, interval: '7x' }, setup.deps)).toThrow(RangeError);
  });

  it('tick before start throws an Error', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await expect(engine.tick(T)).rejects.toThrow(Error);
  });

  it('start: creates account rows, cancels resting orders, writes engine_start and heartbeat', async () => {
    const setup = makeTestSetup();

    setup.store.orders.push({
      orderId: 'old-resting-1',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'market',
      role: 'entry',
      limitPrice: null,
      qty: 1,
      status: 'resting',
      positionId: null,
      signalBarT: null,
      replacesOrderId: null,
      reason: 'earlier run',
      createdAt: T - 1000,
      expiresAt: null,
      closedAt: null,
      closeReason: null,
    });

    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    expect(setup.store.accounts.has('control')).toBe(true);
    expect(setup.store.accounts.has('manual')).toBe(true);
    expect(setup.store.accounts.get('control')?.startBalance).toBe(1000);

    const oldOrder = setup.store.orders.find((o) => o.orderId === 'old-resting-1');
    expect(oldOrder?.status).toBe('cancelled');
    expect(oldOrder?.closeReason).toBe('engine restart');

    const cancelAudit = setup.store.audit.find((a) => a.kind === 'order_cancelled');
    expect(cancelAudit).toBeDefined();
    // The resting entry of the earlier process is lost, and named so.
    expect(setup.store.audit.filter((a) => a.kind === 'entry_lost').map((a) => a.detail)).toEqual([
      { orderId: 'old-resting-1', symbol: 'BTCUSDT', signalBarT: null, cause: 'engine restart' },
    ]);

    const startAudit = setup.store.audit.find((a) => a.kind === 'engine_start');
    expect(startAudit).toBeDefined();
    expect(startAudit?.detail.engineVersion).toBe(1);

    expect(setup.store.state.heartbeatAt).toBe(T);

    const setup2Config: EngineConfig = {
      ...setup.config,
      books: [
        {
          ...setup.config.books[0],
          startBalance: 5000,
        },
      ],
    };
    const engine2 = new TraderEngine(setup2Config, setup.deps);
    await engine2.start(T + 1000);
    expect(setup.store.accounts.get('control')?.startBalance).toBe(1000);
  });

  it('Entry flow: scores, delays, placing entries, auditing', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 74_000 });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 74_000 });
    setup.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.04, t: T + 74_000 });

    setup.setScoreOutcomes([
      {
        status: 'scored',
        symbol: 'BTCUSDT',
        interval: '4h',
        barT,
        score: 40,
        tier: 'strong_buy',
        confidence: 0.8,
        components: [{ category: 'momentum', score: 40, weight: 1 }],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
      {
        status: 'scored',
        symbol: 'ETHUSDT',
        interval: '4h',
        barT,
        score: -35,
        tier: 'strong_sell',
        confidence: 0.8,
        components: [{ category: 'momentum', score: -35, weight: 1 }],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
      {
        status: 'scored',
        symbol: 'SOLUSDT',
        interval: '4h',
        barT,
        score: 10,
        tier: 'neutral',
        confidence: 0.5,
        components: [{ category: 'momentum', score: 10, weight: 1 }],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
    ]);

    const r1 = await engine.tick(T + 74_000);
    expect(r1.scoringStarted).toBeNull();
    expect(r1.entries).toBe(0);

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 75_000 });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 75_000 });
    setup.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.04, t: T + 75_000 });

    const r2 = await engine.tick(T + 75_000);
    expect(r2.scoringStarted).toBe(barT);
    expect(r2.evaluated).toBeNull();
    expect(r2.entries).toBe(0);

    await engine.idle();

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 76_000 });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 76_000 });
    setup.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.04, t: T + 76_000 });

    const r3 = await engine.tick(T + 76_000);
    expect(r3.evaluated).toBe(barT);
    expect(r3.entries).toBe(2);

    const btcPos = setup.store.positions.find((p) => p.book === 'control' && p.symbol === 'BTCUSDT');
    expect(btcPos).toBeDefined();
    expect(btcPos?.side).toBe('long');
    expect(btcPos?.exitPlan.timeStopAt).toBe(T + 4 * 14_400_000);

    const ethPos = setup.store.positions.find((p) => p.book === 'control' && p.symbol === 'ETHUSDT');
    expect(ethPos).toBeDefined();
    expect(ethPos?.side).toBe('short');
    expect(ethPos?.exitPlan.timeStopAt).toBe(T + 4 * 14_400_000);

    expect(setup.store.scores.length).toBe(3);
    for (const score of setup.store.scores) {
      expect(score.source).toBe('perp');
    }

    const evalAudit = setup.store.audit.find((a) => a.kind === 'evaluate');
    expect(evalAudit).toBeDefined();
    const detail = evalAudit?.detail as { skips: Array<{ symbol: string; reason: string }> };
    expect(detail.skips.some((s) => s.symbol === 'SOLUSDT' && s.reason === 'inside_threshold')).toBe(true);

    expect(setup.store.state.lastEvaluatedBarT).toBe(barT);

    // Further tick starts no new scoring for that bar: tick more than 30s later to prove
    // the retry gate is not what stops it, and assert the scorer fake was called exactly once for the bar.
    const r4 = await engine.tick(T + 120_000);
    expect(r4.scoringStarted).toBeNull();
    const callsForBar = setup.scoreBarsCalls.filter((c) => c.barT === barT);
    expect(callsForBar.length).toBe(1);
  });

  it('Restart safety: no second position placed if bar is re-scored', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 75_000 });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 75_000 });
    setup.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.04, t: T + 75_000 });

    setup.setScoreOutcomes([
      {
        status: 'scored',
        symbol: 'BTCUSDT',
        interval: '4h',
        barT,
        score: 40,
        tier: 'strong_buy',
        confidence: 0.8,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
      {
        status: 'scored',
        symbol: 'SOLUSDT',
        interval: '4h',
        barT,
        score: 10,
        tier: 'neutral',
        confidence: 0.5,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
    ]);

    await engine.tick(T + 75_000);
    await engine.idle();

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 76_000 });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 76_000 });
    setup.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.04, t: T + 76_000 });
    await engine.tick(T + 76_000);
    expect(setup.store.positions.filter((p) => p.status === 'open').length).toBe(1);

    const scoresBefore = setup.store.scores.map((s) => ({ ...s }));

    // New engine on same store, lastEvaluatedBarT reset to null (its own memory is empty)
    setup.store.state.lastEvaluatedBarT = null;
    const engine2 = new TraderEngine(setup.config, setup.deps);
    await engine2.start(T + 80_000);

    // Give second scoring pass DIFFERENT scores for a coin inside threshold the first time (SOLUSDT: 10 then 60)
    setup.setScoreOutcomes([
      {
        status: 'scored',
        symbol: 'BTCUSDT',
        interval: '4h',
        barT,
        score: 40,
        tier: 'strong_buy',
        confidence: 0.8,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
      {
        status: 'scored',
        symbol: 'SOLUSDT',
        interval: '4h',
        barT,
        score: 60,
        tier: 'strong_buy',
        confidence: 0.8,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
    ]);

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 80_000 });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 80_000 });
    setup.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.04, t: T + 80_000 });
    await engine2.tick(T + 80_000);
    await engine2.idle();

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 81_000 });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 81_000 });
    setup.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.04, t: T + 81_000 });
    const r = await engine2.tick(T + 81_000);
    expect(r.entries).toBe(0);
    expect(setup.store.positions.filter((p) => p.status === 'open').length).toBe(1);

    // Score rows of the bar are unchanged
    expect(setup.store.scores).toEqual(scoresBefore);

    // The rule read the stored 10 and skipped SOLUSDT as inside_threshold, BTCUSDT as position_open
    const evalAudits = setup.store.audit.filter((a) => a.kind === 'evaluate');
    const lastEval = evalAudits[evalAudits.length - 1];
    const skips = (lastEval.detail as { skips: Array<{ symbol: string; reason: string }> }).skips;
    expect(skips.some((s) => s.symbol === 'BTCUSDT' && s.reason === 'position_open')).toBe(true);
    expect(skips.some((s) => s.symbol === 'SOLUSDT' && s.reason === 'inside_threshold')).toBe(true);
  });

  it('Paused: entries blocked with risk_block, exits still occur', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.store.positions.push({
      positionId: 'pos-paused-exit',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'SOLUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 20,
      entryT: T - 50_000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: T + 76_000, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.01,
      funding: 0,
      realisedPnl: null,
    });

    setup.store.state.paused = true;
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 75_000 });
    setup.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.04, t: T + 75_000 });

    setup.setScoreOutcomes([
      {
        status: 'scored',
        symbol: 'BTCUSDT',
        interval: '4h',
        barT,
        score: 40,
        tier: 'strong_buy',
        confidence: 0.8,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
    ]);

    await engine.tick(T + 75_000);
    await engine.idle();

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 76_000 });
    setup.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.04, t: T + 76_000 });

    const r = await engine.tick(T + 76_000);
    expect(r.evaluated).toBe(barT);
    expect(r.entries).toBe(0);
    expect(r.exits).toBe(1);

    const riskBlocks = setup.store.audit.filter((a) => a.kind === 'risk_block');
    expect(riskBlocks.some((a) => (a.detail as { reason: string }).reason === 'paused')).toBe(true);
  });

  it('Killed: no scoring starts, rule exits blocked, flatten closes open positions', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.store.positions.push({
      positionId: 'pos-killed-exit',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: T - 50_000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: T + 50_000, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    });

    setup.store.state.killed = true;
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 75_000 });

    const r1 = await engine.tick(T + 75_000);
    expect(r1.scoringStarted).toBeNull();
    expect(r1.exits).toBe(0);
    expect(r1.flattened).toBe(0);

    // Assert that NO risk_block audit row and no order row was written for it
    expect(setup.store.audit.filter((a) => a.kind === 'risk_block').length).toBe(0);
    expect(setup.store.orders.filter((o) => o.positionId === 'pos-killed-exit').length).toBe(0);
    const posBeforeFlatten = setup.store.positions.find((p) => p.positionId === 'pos-killed-exit');
    expect(posBeforeFlatten?.status).toBe('open');

    // Operator flatten requested
    setup.store.state.flattenRequestedAt = T + 76_000;
    setup.store.state.changedBy = 'operator-alice';
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 76_000 });

    const r2 = await engine.tick(T + 76_000);
    expect(r2.flattened).toBe(1);
    expect(setup.store.state.flattenHandledAt).toBe(T + 76_000);

    const pos = setup.store.positions.find((p) => p.positionId === 'pos-killed-exit');
    expect(pos?.status).toBe('closed');
    expect(pos?.exitReason).toBe('operator flatten');

    const flattenAudit = setup.store.audit.find((a) => a.kind === 'flatten_done');
    expect(flattenAudit).toBeDefined();

    // With killed: null (cast), engine behaves as killed: no scoring starts, rule exits write nothing, flatten still closes
    (setup.store.state as unknown as { killed: unknown }).killed = null;
    setup.store.state.flattenRequestedAt = null;
    setup.store.state.flattenHandledAt = null;

    setup.store.positions.push({
      positionId: 'pos-killed-null',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: T - 50_000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: T + 77_000, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    });

    const ordersCountBefore = setup.store.orders.length;
    const r3 = await engine.tick(T + 77_000);
    expect(r3.killed).toBe(true);
    expect(r3.scoringStarted).toBeNull();
    expect(setup.store.orders.length).toBe(ordersCountBefore);
    const posNull = setup.store.positions.find((p) => p.positionId === 'pos-killed-null');
    expect(posNull?.status).toBe('open');

    setup.store.state.flattenRequestedAt = T + 78_000;
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 78_000 });
    const r4 = await engine.tick(T + 78_000);
    expect(r4.flattened).toBe(1);
    expect(posNull?.status).toBe('closed');
    expect(posNull?.exitReason).toBe('operator flatten');
  });

  it('Flatten retry: stale quote leaves request open, fresh quote completes it', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.store.positions.push({
      positionId: 'pos-flatten-retry',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: T - 50_000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: null, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    });

    setup.store.state.flattenRequestedAt = T + 10_000;
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 1000 });

    const r1 = await engine.tick(T + 10_000);
    expect(r1.flattened).toBe(0);
    expect(setup.store.state.flattenHandledAt).toBeNull();

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 11_000 });
    const r2 = await engine.tick(T + 11_000);
    expect(r2.flattened).toBe(1);
    expect(setup.store.state.flattenHandledAt).toBe(T + 11_000);
  });

  it('Time stop: closes at timeStopAt by market order with correct realisedPnl net of fees', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    const stopTime = T + 100_000;
    setup.store.positions.push({
      positionId: 'pos-time-stop',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: T,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: stopTime, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    });

    setup.quotesMap.set('BTCUSDT', { bid: 105, ask: 105.1, t: stopTime - 1 });

    const r1 = await engine.tick(stopTime - 1);
    expect(r1.exits).toBe(0);

    setup.quotesMap.set('BTCUSDT', { bid: 105, ask: 105.1, t: stopTime });
    const r2 = await engine.tick(stopTime);
    expect(r2.exits).toBe(1);

    const pos = setup.store.positions.find((p) => p.positionId === 'pos-time-stop');
    expect(pos?.status).toBe('closed');
    expect(pos?.exitReason).toBe('time stop reached');
    expect(pos?.fees).toBeGreaterThan(0.05);

    // Price move minus entry fee minus exit fee, to 9 digits:
    // long qty 1 sold into bid 105 with 2 bps slippage gives exit price 104.979
    // exit fee is 0.0005 * 104.979 = 0.0524895
    // price move is 104.979 - 100 = 4.979
    // realisedPnl = 4.979 - 0.05 - 0.0524895 = 4.8765105
    const exitOrder = setup.store.orders.find((o) => o.positionId === 'pos-time-stop' && o.role === 'exit');
    expect(exitOrder).toBeDefined();
    const exitFill = setup.store.fills.find((f) => f.orderId === exitOrder!.orderId);
    expect(exitFill).toBeDefined();
    const priceMove = (exitFill!.price - pos!.entryPrice) * pos!.qty;
    const expectedPnl = priceMove - 0.05 - exitFill!.fee;
    expect(pos?.realisedPnl).not.toBeNull();
    expect(pos!.realisedPnl!).toBeCloseTo(expectedPnl, 9);
    expect(pos!.realisedPnl!).toBeCloseTo(4.8765105, 9);
  });

  it('Mark and day fields: rollDay updates dayLowEquity and persists on day change or interval', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);

    // Anchor near the end of a UTC day: 23:59:50 UTC
    const T_endOfDay = Date.UTC(2026, 10, 16, 23, 59, 50);
    await engine.start(T_endOfDay);

    setup.store.positions.push({
      positionId: 'pos-mark-day',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: T_endOfDay,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: null, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    });

    setup.quotesMap.set('BTCUSDT', { bid: 89.9, ask: 90.1, t: T_endOfDay });
    await engine.tick(T_endOfDay);
    const controlCalls = () => setup.store.patchAccountDayCalls.filter((c) => c.book === 'control');
    expect(controlCalls().length).toBe(1);
    expect(controlCalls()[0].patch.dayLowEquity).toBeLessThan(1000);
    expect(controlCalls()[0].patch.dayKey).toBe('2026-11-16');

    // Next UTC day arrives LESS than accountPersistEveryMs (60s) after the last write:
    // 15 seconds later (00:00:05 UTC next day), writes at once
    const nextDay = T_endOfDay + 15_000;
    setup.quotesMap.set('BTCUSDT', { bid: 89.9, ask: 90.1, t: nextDay });
    await engine.tick(nextDay);
    expect(controlCalls().length).toBe(2);
    expect(controlCalls()[1].patch.dayKey).toBe('2026-11-17');
  });

  it('Unmarked book: missing quote puts book in unmarked and skips entries/exits cleanly', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.store.positions.push({
      positionId: 'pos-unmarked',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: T,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: T + 76_000, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    });

    // Provide quotes at T + 75_000 stamped T + 70_000 (age 5000ms = maxMarkAgeMs)
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 70_000 });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 70_000 });
    setup.setScoreOutcomes([
      {
        status: 'scored',
        symbol: 'ETHUSDT',
        interval: '4h',
        barT,
        score: -35,
        tier: 'strong_sell',
        confidence: 0.8,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
    ]);
    await engine.tick(T + 75_000);
    await engine.idle();

    // At T + 76_000, BTCUSDT has no new quote, so its stored quote is 6000ms old (> maxMarkAgeMs 5000ms).
    // Supply fresh quote for ETHUSDT so broker has a fresh quote for entry intent.
    setup.quotesMap.set('BTCUSDT', null);
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 76_000 });

    const r = await engine.tick(T + 76_000);
    expect(r.unmarked).toContain('control');
    expect(r.exits).toBe(0);

    // Open position remains untouched, time-stop exit wrote nothing to the store
    const pos = setup.store.positions.find((p) => p.positionId === 'pos-unmarked');
    expect(pos?.status).toBe('open');
    expect(setup.store.closePositionCalls.length).toBe(0);
    expect(setup.store.orders.filter((o) => o.role === 'exit').length).toBe(0);

    // Entry result path: entry_skipped audit rows with reason invalid_input
    const entrySkips = setup.store.audit.filter((a) => a.kind === 'entry_skipped');
    expect(entrySkips.some((a) => (a.detail as { reason: string }).reason === 'invalid_input')).toBe(true);
  });

  it('Liquidation: liquidated position closed at liq price, rule exits do not touch it', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.store.positions.push({
      positionId: 'pos-liquidate',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'short',
      qty: 1,
      entryPrice: 100,
      entryT: T,
      leverage: 1,
      liquidationPrice: 110,
      exitPlan: { timeStopAt: T + 100_000, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    });

    setup.quotesMap.set('BTCUSDT', { bid: 110.9, ask: 111.1, t: T + 100_000 });

    const r = await engine.tick(T + 100_000);
    expect(r.liquidations).toBe(1);
    expect(r.exits).toBe(0);

    const pos = setup.store.positions.find((p) => p.positionId === 'pos-liquidate');
    expect(pos?.status).toBe('closed');
    expect(pos?.exitPrice).toBe(110);
    expect(pos?.exitReason).toBe('liquidated');

    // Assert no exit_conflict audit row exists after the tick and closePosition called exactly once
    expect(setup.store.audit.filter((a) => a.kind === 'exit_conflict').length).toBe(0);
    const closeCalls = setup.store.closePositionCalls.filter((c) => c.positionId === 'pos-liquidate');
    expect(closeCalls.length).toBe(1);
  });

  it('Funding: first tick starts pass, next within 300s does not, settles owed funding', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.store.positions.push({
      positionId: 'pos-funding',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: T - 3600_000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: null, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    });

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T });
    setup.setFundingRows([{ fundingTime: T - 1800_000, rate: 0.0001, markPrice: 100 }]);

    const r1 = await engine.tick(T);
    expect(r1.fundingStarted).toBe(true);

    const r2 = await engine.tick(T + 10_000);
    expect(r2.fundingStarted).toBe(false);

    await engine.idle();

    expect(setup.store.funding.length).toBe(1);
    const pos = setup.store.positions.find((p) => p.positionId === 'pos-funding');
    expect(pos?.funding).toBeGreaterThan(0);
  });

  it('logs accrueFunding_stuck once a minute while a funding pass never settles', async () => {
    const setup = makeTestSetup();
    const deps = {
      ...setup.deps,
      fetchFunding: () => new Promise<never>(() => {}),
    };
    const engine = new TraderEngine(setup.config, deps);
    await engine.start(T);

    setup.store.positions.push({
      positionId: 'pos-funding-stuck',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: T - 3600_000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: null, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    });

    const stuckLogs = () => setup.logs.filter((l) => l.data.event === 'accrueFunding_stuck');

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T });
    const r1 = await engine.tick(T);
    expect(r1.fundingStarted).toBe(true);
    expect(stuckLogs().length).toBe(0);

    // +9 minutes: not yet stuck
    const t9 = T + 9 * 60_000;
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: t9 });
    await engine.tick(t9);
    expect(stuckLogs().length).toBe(0);

    // +10 minutes 3 seconds: logged once
    const t10 = T + 10 * 60_000 + 3_000;
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: t10 });
    await engine.tick(t10);
    expect(stuckLogs().length).toBe(1);
    expect(stuckLogs()[0].event).toBe('error');
    expect(stuckLogs()[0].data.ageMs).toBe(603_000);

    // +10 minutes 30 seconds: rate-limited to once a minute
    const t10_5 = T + 10 * 60_000 + 30_000;
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: t10_5 });
    await engine.tick(t10_5);
    expect(stuckLogs().length).toBe(1);

    // +11 minutes 7 seconds: logged a second time
    const t11 = T + 11 * 60_000 + 7_000;
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: t11 });
    await engine.tick(t11);
    expect(stuckLogs().length).toBe(2);
    expect(stuckLogs()[1].data.ageMs).toBe(667_000);
  });

  it('does not log accrueFunding_stuck when passes settle normally', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.store.positions.push({
      positionId: 'pos-funding-normal',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: T - 3600_000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: null, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    });

    setup.setFundingRows([{ fundingTime: T - 1800_000, rate: 0.0001, markPrice: 100 }]);

    for (let min = 0; min <= 30; min += 5) {
      const now = T + min * 60_000;
      setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: now });
      await engine.tick(now);
      await engine.idle();
    }

    const stuckLogs = setup.logs.filter((l) => l.data.event === 'accrueFunding_stuck');
    expect(stuckLogs.length).toBe(0);
    expect(setup.fetchFundingCalls.length).toBeGreaterThan(1);
  });

  it('Production scores: asked after evaluation, once per min, stopped after window', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 75_000 });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 75_000 });
    setup.setScoreOutcomes([
      {
        status: 'scored',
        symbol: 'BTCUSDT',
        interval: '4h',
        barT,
        score: 40,
        tier: 'strong_buy',
        confidence: 0.8,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
      {
        status: 'scored',
        symbol: 'ETHUSDT',
        interval: '4h',
        barT,
        score: -35,
        tier: 'strong_sell',
        confidence: 0.8,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
    ]);

    await engine.tick(T + 75_000);
    await engine.idle();

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 76_000 });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 76_000 });
    await engine.tick(T + 76_000);

    // Tick within 60s does not query spotScores
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 100_000 });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 100_000 });
    await engine.tick(T + 100_000);
    expect(setup.spotScoresCalls.length).toBe(0);

    // Tick 60s after evaluation asks spotScores: supply score for BTCUSDT only, keeping ETHUSDT waiting
    setup.setSpotScores(new Map([['BTCUSDT', 42]]));
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 136_000 });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 136_000 });
    await engine.tick(T + 136_000);
    expect(setup.spotScoresCalls.length).toBe(1);

    const score = setup.store.scores.find((s) => s.symbol === 'BTCUSDT');
    expect(score?.spotScore).toBe(42);

    // 60s later, bar is still waiting for ETHUSDT, so spotScores is called a second time
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 200_000 });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 200_000 });
    await engine.tick(T + 200_000);
    expect(setup.spotScoresCalls.length).toBe(2);

    // After window, nothing asked even though ETHUSDT is still waiting without a production score
    const pastWindow = barT + 14_400_000 + setup.config.spotScoreWindowMs + 10_000;
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: pastWindow });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: pastWindow });
    await engine.tick(pastWindow);
    expect(setup.spotScoresCalls.length).toBe(2);
  });

  it('Heartbeat: written at start, not at 59s, written at 60s', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    expect(setup.store.state.heartbeatAt).toBe(T);

    await engine.tick(T + 59_000);
    expect(setup.store.state.heartbeatAt).toBe(T);

    await engine.tick(T + 60_000);
    expect(setup.store.state.heartbeatAt).toBe(T + 60_000);
  });

  it('Rejected getEngineState: does nothing and reports killed: true, paused: true', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.store.throwOnGetEngineState = true;
    const report = await engine.tick(T + 1000);
    expect(report.killed).toBe(true);
    expect(report.paused).toBe(true);
    expect(report.marked).toEqual([]);
    expect(setup.logs.some((l) => l.event === 'error')).toBe(true);
  });

  it('Throw from one book listPositions does not stop the other book', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.store.throwOnListPositionsBook = 'control';
    const report = await engine.tick(T + 1000);
    expect(report.marked).toContain('manual');
    expect(setup.logs.some((l) => l.event === 'error')).toBe(true);
  });

  it('insertOrder throws during first of two entries: first pos exists, second stopped, entry_error logged', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 75_000 });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 75_000 });

    setup.setScoreOutcomes([
      {
        status: 'scored',
        symbol: 'BTCUSDT',
        interval: '4h',
        barT,
        score: 40,
        tier: 'strong_buy',
        confidence: 0.8,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
      {
        status: 'scored',
        symbol: 'ETHUSDT',
        interval: '4h',
        barT,
        score: -35,
        tier: 'strong_sell',
        confidence: 0.8,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
    ]);

    await engine.tick(T + 75_000);
    await engine.idle();

    setup.store.throwOnInsertOrder = true;

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 76_000 });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 76_000 });

    const r = await engine.tick(T + 76_000);
    expect(r.entries).toBe(0);

    expect(setup.store.positions.some((p) => p.symbol === 'BTCUSDT')).toBe(true);
    expect(setup.store.positions.some((p) => p.symbol === 'ETHUSDT')).toBe(false);
    expect(setup.store.audit.some((a) => a.kind === 'entry_error')).toBe(true);
  });

  it('Quote arriving mid-tick: clamped to now, marks books, liquidates, fills entry, and deduplicates', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    // Open short BTCUSDT position with liquidationPrice 110
    setup.store.positions.push({
      positionId: 'pos-mid-tick-liq',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'short',
      qty: 1,
      entryPrice: 100,
      entryT: T - 50_000,
      leverage: 1,
      liquidationPrice: 110,
      exitPlan: { timeStopAt: null, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    });

    // Scorer intent for SOLUSDT (buy signal)
    setup.setScoreOutcomes([
      {
        status: 'scored',
        symbol: 'SOLUSDT',
        interval: '4h',
        barT,
        score: 40,
        tier: 'strong_buy',
        confidence: 0.8,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
    ]);

    // Initial tick to start scoring
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 75_000 });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 75_000 });
    setup.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.04, t: T + 75_000 });
    await engine.tick(T + 75_000);
    await engine.idle();

    // Quotes arriving mid-tick stamped now + 50
    const tickTime = T + 76_000;
    setup.quotesMap.set('BTCUSDT', { bid: 110.9, ask: 111.1, t: tickTime + 50 }); // mid 111 >= 110 liq price
    setup.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.04, t: tickTime + 50 }); // entry intent
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: tickTime + 50 });

    const r = await engine.tick(tickTime);
    expect(r.marked).toContain('control');
    expect(r.liquidations).toBe(1);
    expect(r.entries).toBe(1);

    const liqPos = setup.store.positions.find((p) => p.positionId === 'pos-mid-tick-liq');
    expect(liqPos?.status).toBe('closed');
    expect(liqPos?.exitReason).toBe('liquidated');

    const solPos = setup.store.positions.find((p) => p.symbol === 'SOLUSDT' && p.status === 'open');
    expect(solPos).toBeDefined();

    // Quote stamped later than now is accepted once, and a second tick with the same quote does not feed broker again
    const onQuoteSpy = vi.spyOn(setup.broker, 'onQuote');
    await engine.tick(tickTime);
    expect(onQuoteSpy).not.toHaveBeenCalled();
    onQuoteSpy.mockRestore();
  });

  it('Killed between scoring and entries: stores scores, skips evaluate and entries, marks bar evaluated', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 75_000 });
    setup.setScoreOutcomes([
      {
        status: 'scored',
        symbol: 'BTCUSDT',
        interval: '4h',
        barT,
        score: 40,
        tier: 'strong_buy',
        confidence: 0.8,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
    ]);

    const r1 = await engine.tick(T + 75_000);
    expect(r1.scoringStarted).toBe(barT);
    await engine.idle();

    // Kill flag set before result is applied
    setup.store.state.killed = true;

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 76_000 });
    const r2 = await engine.tick(T + 76_000);

    // Score rows stored
    expect(setup.store.scores.length).toBe(1);
    expect(setup.store.scores[0].symbol).toBe('BTCUSDT');

    // NO evaluate audit row and no entry is written
    expect(setup.store.audit.filter((a) => a.kind === 'evaluate').length).toBe(0);
    expect(setup.store.positions.filter((p) => p.status === 'open').length).toBe(0);
    expect(r2.entries).toBe(0);

    // Bar is marked evaluated
    expect(r2.evaluated).toBe(barT);
    expect(setup.store.state.lastEvaluatedBarT).toBe(barT);
  });

  it('Non-finite score outcome and insertScore rejection: coins marked no_score, others go on', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 75_000 });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 75_000 });
    setup.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.04, t: T + 75_000 });

    setup.setScoreOutcomes([
      {
        status: 'scored',
        symbol: 'BTCUSDT',
        interval: '4h',
        barT,
        score: Number.NaN,
        tier: 'neutral',
        confidence: 0.5,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
      {
        status: 'scored',
        symbol: 'ETHUSDT',
        interval: '4h',
        barT,
        score: -35,
        tier: 'strong_sell',
        confidence: 0.8,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
      {
        status: 'scored',
        symbol: 'SOLUSDT',
        interval: '4h',
        barT,
        score: 40,
        tier: 'strong_buy',
        confidence: 0.8,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
    ]);

    await engine.tick(T + 75_000);
    await engine.idle();

    // insertScore rejects for SOLUSDT
    setup.store.rejectOnInsertScoreSymbol = 'SOLUSDT';

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 76_000 });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 76_000 });
    setup.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.04, t: T + 76_000 });

    // Tick does not throw
    const r = await engine.tick(T + 76_000);

    // BTCUSDT gives no score row, SOLUSDT gives no score row, ETHUSDT stored
    expect(setup.store.scores.some((s) => s.symbol === 'BTCUSDT')).toBe(false);
    expect(setup.store.scores.some((s) => s.symbol === 'SOLUSDT')).toBe(false);
    expect(setup.store.scores.some((s) => s.symbol === 'ETHUSDT')).toBe(true);

    const evalAudit = setup.store.audit.find((a) => a.kind === 'evaluate');
    expect(evalAudit).toBeDefined();
    const skips = (evalAudit!.detail as { skips: Array<{ symbol: string; reason: string }> }).skips;
    expect(skips.some((s) => s.symbol === 'BTCUSDT' && s.reason === 'no_score')).toBe(true);
    expect(skips.some((s) => s.symbol === 'SOLUSDT' && s.reason === 'no_score')).toBe(true);

    // Other coin (ETHUSDT) is entered
    expect(r.entries).toBe(1);
    expect(setup.store.positions.some((p) => p.symbol === 'ETHUSDT' && p.status === 'open')).toBe(true);
  });

  it('Step 8 isolation: sumRealised rejection stops entries but marks evaluated, entry_error audit failure does not throw', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 75_000 });
    setup.setScoreOutcomes([
      {
        status: 'scored',
        symbol: 'BTCUSDT',
        interval: '4h',
        barT,
        score: 40,
        tier: 'strong_buy',
        confidence: 0.8,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
    ]);

    await engine.tick(T + 75_000);
    await engine.idle();

    // Reset call counts and inject rejection on 3rd sumRealised call during the evaluation tick
    // (calls 1 and 2 occur in step 3 for control and manual; call 3 occurs in step 8 for control).
    setup.store.clearFailures();
    setup.store.rejectOnNthCall('sumRealised', 3);

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 76_000 });
    const r = await engine.tick(T + 76_000);

    // Writes no entry, logs book_entries_error, still marks bar evaluated, tick resolves
    expect(r.entries).toBe(0);
    expect(setup.logs.some((l) => (l.data as Record<string, unknown>).event === 'book_entries_error')).toBe(true);
    expect(r.evaluated).toBe(barT);
    expect(setup.store.state.lastEvaluatedBarT).toBe(barT);

    // Part B: entry_error audit rejecting does not make the tick throw
    const setup2 = makeTestSetup();
    const engine2 = new TraderEngine(setup2.config, setup2.deps);
    await engine2.start(T);

    setup2.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 75_000 });
    setup2.setScoreOutcomes([
      {
        status: 'scored',
        symbol: 'BTCUSDT',
        interval: '4h',
        barT,
        score: 40,
        tier: 'strong_buy',
        confidence: 0.8,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
    ]);
    await engine2.tick(T + 75_000);
    await engine2.idle();

    setup2.store.throwOnInsertOrder = true;
    setup2.store.rejectOnAppendAuditKind = 'entry_error';

    setup2.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 76_000 });
    await expect(engine2.tick(T + 76_000)).resolves.toBeDefined();
    expect(setup2.logs.some((l) => (l.data as Record<string, unknown>).event === 'entry_error_audit_failed')).toBe(true);
  });

  it('State write failure: patchEngineState rejecting once retries and lands on later tick without re-scoring', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 75_000 });
    setup.setScoreOutcomes([
      {
        status: 'scored',
        symbol: 'BTCUSDT',
        interval: '4h',
        barT,
        score: 40,
        tier: 'strong_buy',
        confidence: 0.8,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
    ]);

    await engine.tick(T + 75_000);
    await engine.idle();

    // Reject once on patching lastEvaluatedBarT
    setup.store.rejectOnceOnPatchStateField = 'lastEvaluatedBarT';

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 76_000 });
    const r1 = await engine.tick(T + 76_000);

    // Tick resolves, entries stand, but store write failed
    expect(r1.entries).toBe(1);
    expect(setup.store.positions.some((p) => p.symbol === 'BTCUSDT' && p.status === 'open')).toBe(true);
    expect(setup.store.state.lastEvaluatedBarT).toBeNull();

    // Later tick more than 30s on does NOT start scoring again, and write is retried and lands
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 115_000 });
    const r2 = await engine.tick(T + 115_000);
    expect(r2.scoringStarted).toBeNull();
    expect(setup.store.state.lastEvaluatedBarT).toBe(barT);
  });

  it('lastEvaluatedBarT never moves backwards: store is not patched with an older bar', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 75_000 });
    setup.setScoreOutcomes([
      {
        status: 'scored',
        symbol: 'BTCUSDT',
        interval: '4h',
        barT,
        score: 40,
        tier: 'strong_buy',
        confidence: 0.8,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
    ]);

    await engine.tick(T + 75_000);
    await engine.idle();

    // Set stored value newer than barT
    const newerBarT = barT + 14_400_000;
    setup.store.state.lastEvaluatedBarT = newerBarT;

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 76_000 });
    await engine.tick(T + 76_000);

    // Stored value remains newer barT
    expect(setup.store.state.lastEvaluatedBarT).toBe(newerBarT);
  });

  it('Old pass does not clear a newer pass: promise resolved by hand, B1 applied as late, B2 evaluated once', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    const b2OpenT = T;
    const b2CloseT = T + 14_400_000;

    let resolveB1: (val: PerpScoreOutcome[]) => void;
    const b1Promise = new Promise<PerpScoreOutcome[]>((resolve) => {
      resolveB1 = resolve;
    });

    let b2CallCount = 0;
    setup.deps.scoreBars = async (args) => {
      setup.scoreBarsCalls.push(args);
      if (args.barT === barT) {
        return b1Promise;
      }
      b2CallCount++;
      return [
        {
          status: 'scored',
          symbol: 'BTCUSDT',
          interval: '4h',
          barT: args.barT,
          score: 40,
          tier: 'strong_buy',
          confidence: 0.8,
          components: [],
          inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
        },
      ];
    };

    // Start B1 pass
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 75_000 });
    const r1 = await engine.tick(T + 75_000);
    expect(r1.scoringStarted).toBe(barT);

    // Move now to B2 evaluation time: NO second pass starts while B1 is in flight
    const b2EvalTime = b2CloseT + 75_000;
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: b2EvalTime });
    const r2 = await engine.tick(b2EvalTime);
    expect(r2.scoringStarted).toBeNull();
    expect(b2CallCount).toBe(0);

    // Resolve B1 by hand
    resolveB1!([
      {
        status: 'scored',
        symbol: 'BTCUSDT',
        interval: '4h',
        barT,
        score: 40,
        tier: 'strong_buy',
        confidence: 0.8,
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
      },
    ]);
    await engine.idle();

    // Next tick: B1 is applied as late (no entries)
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: b2EvalTime + 1000 });
    const r3 = await engine.tick(b2EvalTime + 1000);
    expect(r3.evaluated).toBe(barT);
    expect(r3.entries).toBe(0);
    const evalAudit = setup.store.audit.find((a) => a.kind === 'evaluate' && (a.detail as Record<string, unknown>).barT === barT);
    expect(evalAudit).toBeDefined();
    const skips = (evalAudit!.detail as { skips: Array<{ symbol: string; reason: string }> }).skips;
    expect(skips.some((s) => s.symbol === 'BTCUSDT' && s.reason === 'late')).toBe(true);

    // Tick 30s after retry gate starts B2
    const b2StartTick = b2EvalTime + 35_000;
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: b2StartTick });
    const r4 = await engine.tick(b2StartTick);
    expect(r4.scoringStarted).toBe(b2OpenT);
    expect(b2CallCount).toBe(1);

    await engine.idle();

    // B2 evaluated exactly once
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: b2StartTick + 1000 });
    const r5 = await engine.tick(b2StartTick + 1000);
    expect(r5.evaluated).toBe(b2OpenT);
    expect(r5.entries).toBe(1);

    // Further tick starts no new pass
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: b2StartTick + 40_000 });
    const r6 = await engine.tick(b2StartTick + 40_000);
    expect(r6.scoringStarted).toBeNull();
    expect(b2CallCount).toBe(1);
  });

  it('Synchronous throw from the scorer: tick resolves, error logged, tick 30s later starts new pass', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.deps.scoreBars = () => {
      throw new Error('sync scorer crash');
    };

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 75_000 });
    const r1 = await engine.tick(T + 75_000);
    expect(r1.scoringStarted).toBe(barT);
    expect(setup.logs.some((l) => (l.data as Record<string, unknown>).event === 'scoreBars_rejected')).toBe(true);

    // Restore working scorer
    setup.deps.scoreBars = async (args) => {
      setup.scoreBarsCalls.push(args);
      return [];
    };

    // Tick 30s later starts a new pass
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 105_000 });
    const r2 = await engine.tick(T + 105_000);
    expect(r2.scoringStarted).toBe(barT);
  });

  it('Retry gate: all fetch_error retried after 30s, not evaluated in between, evaluated after maxEntryDelayMs', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 75_000 });
    setup.setScoreOutcomes(
      setup.config.symbols.map((sym) => ({
        status: 'skipped',
        reason: 'fetch_error',
        detail: 'simulated fetch error',
        symbol: sym,
        interval: '4h',
        barT,
      }))
    );

    // Start scoring
    const r1 = await engine.tick(T + 75_000);
    expect(r1.scoringStarted).toBe(barT);
    await engine.idle();

    // 29s after start: does not start new pass, bar not marked evaluated
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 75_000 + 29_000 });
    const r2 = await engine.tick(T + 75_000 + 29_000);
    expect(r2.scoringStarted).toBeNull();
    expect(r2.evaluated).toBeNull();
    expect(setup.store.state.lastEvaluatedBarT).toBeNull();

    // 30s after start: starts a new pass
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 75_000 + 30_000 });
    const r3 = await engine.tick(T + 75_000 + 30_000);
    expect(r3.scoringStarted).toBe(barT);
    await engine.idle();

    // Past maxEntryDelayMs (600_000 ms after bar close T): all-fetch_error IS marked evaluated
    const pastDelay = T + 600_001;
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: pastDelay });
    const r4 = await engine.tick(pastDelay);
    expect(r4.evaluated).toBe(barT);
    expect(setup.store.state.lastEvaluatedBarT).toBe(barT);
  });

  it('A rate limit answer is never retried: the bar is evaluated with no score', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 75_000 });
    setup.setScoreOutcomes(
      setup.config.symbols.map((sym) => ({
        status: 'skipped',
        reason: 'fetch_error',
        detail: 'Binance futures /fapi/v1/klines failed: HTTP 429',
        symbol: sym,
        interval: '4h',
        barT,
      }))
    );

    const r1 = await engine.tick(T + 75_000);
    expect(r1.scoringStarted).toBe(barT);
    await engine.idle();

    // Applied on the next tick as a finished bar, although an entry would still be allowed
    const r2 = await engine.tick(T + 76_000);
    expect(r2.evaluated).toBe(barT);
    expect(setup.store.state.lastEvaluatedBarT).toBe(barT);
    expect(setup.store.positions).toHaveLength(0);

    // No further pass for that bar, also after the retry gate has passed
    const r3 = await engine.tick(T + 75_000 + 31_000);
    expect(r3.scoringStarted).toBeNull();
  });

  it('Flatten: rate limiting, listPositions error, future request timestamp, and rule exit isolation', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    // Scenario 1: With stale quote, request stays open and exactly 1 flatten_not_closed log across 5 ticks in 1 min
    setup.store.positions.push({
      positionId: 'pos-stale-flatten',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: T - 50_000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: T + 1000, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    });

    setup.store.state.flattenRequestedAt = T + 10_000;
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 1000 }); // stale quote

    for (let i = 0; i < 5; i++) {
      await engine.tick(T + 10_000 + i * 10_000);
    }
    const notClosedLogs = setup.logs.filter((l) => (l.data as Record<string, unknown>).event === 'flatten_not_closed');
    expect(notClosedLogs.length).toBe(1);
    expect(setup.store.state.flattenHandledAt).toBeNull();

    // Scenario 4: Position tried by flatten (and not closed due to stale quote) past its time stop gets no rule exit attempt
    expect(setup.store.orders.filter((o) => o.role === 'exit' && o.ruleId !== 'operator-flatten').length).toBe(0);

    // Scenario 2: With one book's listPositions rejecting, request stays open (no flatten_done row)
    const setup2 = makeTestSetup();
    const engine2 = new TraderEngine(setup2.config, setup2.deps);
    await engine2.start(T);

    setup2.store.state.flattenRequestedAt = T + 10_000;
    setup2.store.throwOnListPositionsBook = 'manual';
    setup2.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 10_000 });
    setup2.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: T + 10_000 });
    setup2.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.04, t: T + 10_000 });

    await engine2.tick(T + 10_000);
    expect(setup2.store.state.flattenHandledAt).toBeNull();
    expect(setup2.store.audit.some((a) => a.kind === 'flatten_done')).toBe(false);

    // Scenario 3: Request stamped 3s after tick now is handled once: flattenHandledAt equals request time, second tick writes no second flatten_done row
    const setup3 = makeTestSetup();
    const engine3 = new TraderEngine(setup3.config, setup3.deps);
    await engine3.start(T);

    const nowTick = T + 10_000;
    setup3.store.state.flattenRequestedAt = nowTick + 3000;
    setup3.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: nowTick });
    setup3.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t: nowTick });
    setup3.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.04, t: nowTick });

    await engine3.tick(nowTick);
    expect(setup3.store.state.flattenHandledAt).toBe(nowTick + 3000);
    expect(setup3.store.audit.filter((a) => a.kind === 'flatten_done').length).toBe(1);

    await engine3.tick(nowTick + 4000);
    expect(setup3.store.audit.filter((a) => a.kind === 'flatten_done').length).toBe(1);
  });

  describe('Flatten with stray books', () => {
    const makeStrayPosition = (book: TraderBook, symbol: string): TraderPositionRecord => ({
      positionId: `stray-flatten-${book}-${symbol}`,
      book,
      engineVersion: 3,
      ruleId: 'some-rule',
      symbol,
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: T - 10_000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: T + 1_000_000, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0,
      funding: 0,
      realisedPnl: null,
    });

    it('flatten_done names the stray book and the flatten finishes as before', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      setup.store.positions.push(makeStrayPosition('p1a', 'BTCUSDT'));
      setup.store.state.flattenRequestedAt = T + 10_000;
      const readSpy = vi.spyOn(setup.store, 'listOpenPositionBooks');

      await engine.tick(T + 10_000);
      expect(readSpy).toHaveBeenCalledTimes(1);
      expect(setup.store.state.flattenHandledAt).toBe(T + 10_000);
      const done = setup.store.audit.filter((a) => a.kind === 'flatten_done');
      expect(done).toHaveLength(1);
      expect(done[0].detail).toEqual({ strayBooks: ['p1a'] });
      expect(setup.logs.filter((l) => l.data.event === 'flatten_done_with_strays')).toEqual([
        { event: 'warn', data: { event: 'flatten_done_with_strays', books: ['p1a'] } },
      ]);
    });

    it('a configured book returned by the store is not named as a stray', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      vi.spyOn(setup.store, 'listOpenPositionBooks').mockResolvedValue(['control', 'p1a']);
      setup.store.state.flattenRequestedAt = T + 10_000;

      await engine.tick(T + 10_000);
      const done = setup.store.audit.filter((a) => a.kind === 'flatten_done');
      expect(done).toHaveLength(1);
      expect(done[0].detail).toEqual({ strayBooks: ['p1a'] });
    });

    it('flatten_done keeps an empty detail and logs nothing when no stray book holds a position', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      setup.store.state.flattenRequestedAt = T + 10_000;

      await engine.tick(T + 10_000);
      const done = setup.store.audit.filter((a) => a.kind === 'flatten_done');
      expect(done).toHaveLength(1);
      expect(done[0].detail).toEqual({});
      expect(setup.logs.filter((l) => String(l.data.event).startsWith('flatten_done_with_strays'))).toEqual([]);
      expect(setup.logs.filter((l) => l.data.event === 'flatten_strays_check_failed')).toEqual([]);
    });

    it('a failing stray check does not hold the flatten and is recorded', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      setup.store.rejectOnce('listOpenPositionBooks');
      setup.store.state.flattenRequestedAt = T + 10_000;

      await engine.tick(T + 10_000);
      expect(setup.store.state.flattenHandledAt).toBe(T + 10_000);
      const done = setup.store.audit.filter((a) => a.kind === 'flatten_done');
      expect(done).toHaveLength(1);
      expect(done[0].detail).toEqual({ strayCheck: 'failed' });
      expect(setup.logs.filter((l) => l.event === 'error' && l.data.event === 'flatten_strays_check_failed')).toHaveLength(1);
    });

    it('a handled flatten does not run again while the stray position stays open', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      setup.store.positions.push(makeStrayPosition('p1a', 'BTCUSDT'));
      setup.store.state.flattenRequestedAt = T + 10_000;

      await engine.tick(T + 10_000);
      expect(setup.store.state.flattenHandledAt).toBe(T + 10_000);

      // A resumed engine must not be flattened again because a stray book is still open: a position
      // of a configured book that appears after the flatten stays open.
      setup.store.state.paused = false;
      setup.store.positions.push({
        ...makeStrayPosition('control', 'BTCUSDT'),
        positionId: 'after-flatten-control',
        engineVersion: 1,
        ruleId: 'control-v8-perp-4h',
        entryT: T + 15_000,
        exitPlan: { timeStopAt: null, stopPrice: null },
      });
      setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 20_000 });
      await engine.tick(T + 20_000);
      setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 90_000 });
      await engine.tick(T + 90_000);
      expect(setup.store.positions.find((p) => p.positionId === 'after-flatten-control')?.status).toBe('open');
      expect(setup.store.audit.filter((a) => a.kind === 'flatten_done')).toHaveLength(1);
      expect(setup.store.state.flattenHandledAt).toBe(T + 10_000);
      expect(setup.logs.filter((l) => l.data.event === 'flatten_done_with_strays')).toHaveLength(1);
    });

    it('a stray check that never answers is cut off after 5 seconds and recorded as failed', async () => {
      vi.useFakeTimers();
      try {
        const setup = makeTestSetup();
        const engine = new TraderEngine(setup.config, setup.deps);
        await engine.start(T);

        vi.spyOn(setup.store, 'listOpenPositionBooks').mockImplementation(() => new Promise(() => {}));
        setup.store.state.flattenRequestedAt = T + 10_000;

        const tick = engine.tick(T + 10_000);
        await vi.advanceTimersByTimeAsync(5_000);
        await tick;

        expect(setup.store.state.flattenHandledAt).toBe(T + 10_000);
        const done = setup.store.audit.filter((a) => a.kind === 'flatten_done');
        expect(done).toHaveLength(1);
        expect(done[0].detail).toEqual({ strayCheck: 'failed' });
        expect(setup.logs.filter((l) => l.data.event === 'flatten_strays_check_failed')).toHaveLength(1);
      } finally {
        vi.useRealTimers();
      }
    });

    it('no stray warning is logged when the completion cannot be written', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      setup.store.positions.push(makeStrayPosition('p1a', 'BTCUSDT'));
      setup.store.state.flattenRequestedAt = T + 10_000;
      vi.spyOn(setup.store, 'patchEngineState').mockRejectedValueOnce(new Error('write refused'));

      await engine.tick(T + 10_000).catch(() => undefined);
      expect(setup.store.audit.some((a) => a.kind === 'flatten_done')).toBe(false);
      expect(setup.logs.filter((l) => l.data.event === 'flatten_done_with_strays')).toEqual([]);
    });
  });

  it('Liquidation that throws: position not time-stopped and not flattened in same tick, next tick liquidates it', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.store.positions.push({
      positionId: 'pos-liq-throw',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'short',
      qty: 1,
      entryPrice: 100,
      entryT: T - 50_000,
      leverage: 1,
      liquidationPrice: 110,
      exitPlan: { timeStopAt: T + 100_000, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    });

    setup.store.state.flattenRequestedAt = T + 100_000;
    setup.quotesMap.set('BTCUSDT', { bid: 110.9, ask: 111.1, t: T + 100_000 });

    // closePosition rejects once
    setup.store.rejectOnce('closePosition');

    const r1 = await engine.tick(T + 100_000);
    expect(r1.liquidations).toBe(0);
    expect(r1.exits).toBe(0);
    expect(r1.flattened).toBe(0);
    expect(setup.logs.some((l) => (l.data as Record<string, unknown>).event === 'liquidation_error')).toBe(true);

    const posStillOpen = setup.store.positions.find((p) => p.positionId === 'pos-liq-throw');
    expect(posStillOpen?.status).toBe('open');

    // Next tick liquidates it
    setup.quotesMap.set('BTCUSDT', { bid: 110.9, ask: 111.1, t: T + 101_000 });
    const r2 = await engine.tick(T + 101_000);
    expect(r2.liquidations).toBe(1);
    expect(posStillOpen?.status).toBe('closed');
    expect(posStillOpen?.exitReason).toBe('liquidated');
  });

  it('Day fields: low reached and left is persisted by sec 60, daily loss stop written on same tick', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);

    // Start engine 1 second before UTC day boundary (23:59:59 UTC)
    const T_yesterday = T - 1000;
    await engine.start(T_yesterday);

    setup.store.positions.push({
      positionId: 'pos-day-fields',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: T_yesterday,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: null, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    });

    // Tick at T crosses into new UTC day -> dayChanged writes at once!
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T });
    await engine.tick(T);
    const controlCalls = () => setup.store.patchAccountDayCalls.filter((c) => c.book === 'control');
    expect(controlCalls().length).toBe(1);
    expect(controlCalls()[0].patch.dayKey).toBe('2026-11-16');

    // Low reached at second 10 (mid drops to 60 -> equity drops to 959.95)
    setup.quotesMap.set('BTCUSDT', { bid: 59.9, ask: 60.1, t: T + 10_000 });
    await engine.tick(T + 10_000);
    expect(controlCalls().length).toBe(1); // not written yet (< 60s, daily loss stop is 5% = 950, 959.95 > 950)

    // Left again at second 11 (mid rebounds to 80 -> equity 979.95)
    setup.quotesMap.set('BTCUSDT', { bid: 79.9, ask: 80.1, t: T + 11_000 });
    await engine.tick(T + 11_000);
    expect(controlCalls().length).toBe(1);

    // Persisted by second 60 on a tick where equity did not change
    setup.quotesMap.set('BTCUSDT', { bid: 79.9, ask: 80.1, t: T + 60_000 });
    await engine.tick(T + 60_000);
    expect(controlCalls().length).toBe(2);
    expect(controlCalls()[1].patch.dayLowEquity).toBe(959.95);

    // Low reaching daily loss stop (equity <= 950, mid 40 gives equity 939.95) is written on same tick
    setup.quotesMap.set('BTCUSDT', { bid: 39.9, ask: 40.1, t: T + 65_000 });
    await engine.tick(T + 65_000);
    expect(controlCalls().length).toBe(3);
    expect(controlCalls()[2].patch.dayLowEquity).toBe(939.95);
  });

  it('Day fields: dirty row is written on a tick where the book is unmarked', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);

    const T_yesterday = T - 1000;
    await engine.start(T_yesterday);

    setup.store.positions.push({
      positionId: 'pos-day-dirty-unmarked',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: T_yesterday,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: null, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    });

    // Write at T due to day change
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T });
    await engine.tick(T);
    const controlCalls = () => setup.store.patchAccountDayCalls.filter((c) => c.book === 'control');
    expect(controlCalls().length).toBe(1);

    // Low reached at second 10 (equity drops to 979.95 > 950, setting dirty row without hitting stop)
    setup.quotesMap.set('BTCUSDT', { bid: 79.9, ask: 80.1, t: T + 10_000 });
    await engine.tick(T + 10_000);
    expect(controlCalls().length).toBe(1);

    // At second 70 (> 60s after last persist), quote is missing, making book unmarked
    setup.quotesMap.set('BTCUSDT', null);
    const r = await engine.tick(T + 70_000);
    expect(r.unmarked).toContain('control');

    // Dirty row was written on the unmarked tick
    expect(controlCalls().length).toBe(2);
    expect(controlCalls()[1].patch.dayLowEquity).toBe(979.95);
  });

  it('A log sink that throws does not break a tick on an unmarked book', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.deps.log = () => {
      throw new Error('log sink failure');
    };

    // Open position with no quote triggers warning log for unmarked book
    setup.store.positions.push({
      positionId: 'pos-log-throw',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: T,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: null, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    });
    setup.quotesMap.set('BTCUSDT', null);

    await expect(engine.tick(T + 1000)).resolves.toBeDefined();
  });

  it('Rule exits skip a flatten-closed position', async () => {
    const setup = makeTestSetup();
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);

    setup.store.positions.push({
      positionId: 'pos-flatten-skip-rule-exit',
      book: 'control',
      engineVersion: 1,
      ruleId: 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: T - 50_000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: T + 10_000, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    });

    setup.store.state.killed = false;
    setup.store.state.flattenRequestedAt = T + 10_000;
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 10_000 });

    const r = await engine.tick(T + 10_000);
    expect(r.flattened).toBe(1);
    expect(r.exits).toBe(0);

    const pos = setup.store.positions.find((p) => p.positionId === 'pos-flatten-skip-rule-exit');
    expect(pos?.status).toBe('closed');
    expect(pos?.exitReason).toBe('operator flatten');

    const exitOrders = setup.store.orders.filter((o) => o.role === 'exit' && o.positionId === pos?.positionId);
    expect(exitOrders.length).toBe(1);
    expect(exitOrders[0].reason).toBe('operator flatten');
  });

  it('FakeEngineStore: rejects invalid input as strictly as the real store', async () => {
    const store = new FakeEngineStore();

    // insertScore rejects non-finite score
    await expect(
      store.insertScore({
        symbol: 'BTCUSDT',
        interval: '4h',
        barT,
        engineVersion: 1,
        source: 'perp',
        score: Number.NaN,
        tier: 'neutral',
        components: [],
        inputs: { candles: 100, htfCandles: 100, hasFutures: true, hasSentiment: false, hasHtf: true },
        spotScore: null,
        createdAt: T,
      })
    ).rejects.toThrow(RangeError);

    // insertFunding rejects non-finite amount
    await expect(
      store.insertFunding({
        positionId: 'p1',
        book: 'control',
        symbol: 'BTCUSDT',
        fundingTime: T,
        rate: 0.0001,
        markPrice: 100,
        markSource: 'venue',
        side: 'long',
        qty: 1,
        amount: Number.NaN,
        recordedAt: T,
      })
    ).rejects.toThrow(RangeError);

    // patchEngineState rejects unknown key
    await expect(
      store.patchEngineState({ unknownKey: 123 } as unknown as TraderStatePatch)
    ).rejects.toThrow(RangeError);

    // patchEngineState rejects non-finite number
    await expect(
      store.patchEngineState({ lastEvaluatedBarT: Number.NaN })
    ).rejects.toThrow(RangeError);
  });

  describe('Start never restores a resting order', () => {
    const restingLimit = (orderId: string, role: 'entry' | 'exit', reason: string): TraderOrderRecord => ({
      orderId,
      book: 'control',
      engineVersion: 3,
      ruleId: 'some-rule',
      symbol: 'ETHUSDT',
      side: 'sell',
      type: 'limit',
      role,
      limitPrice: 50.1,
      qty: 1,
      status: 'resting',
      positionId: role === 'exit' ? `pos-${orderId}` : null,
      signalBarT: role === 'entry' ? T - 14_400_000 : null,
      replacesOrderId: null,
      reason,
      createdAt: T - 60_000,
      expiresAt: T + 840_000,
      closedAt: null,
      closeReason: null,
    });

    it('cancels resting limit entries and exits of an earlier process: entry_lost, exit_lost for an information exit, nothing more for a time stop', async () => {
      const setup = makeTestSetup();
      setup.store.orders.push(
        restingLimit('lim-entry', 'entry', 'trend reading above its 80th percentile'),
        restingLimit('lim-info', 'exit', 'reading fell back: 31.20 < 60th pct 36.10'),
        restingLimit('lim-time', 'exit', 'time stop reached')
      );
      await new TraderEngine(setup.config, setup.deps).start(T);

      for (const id of ['lim-entry', 'lim-info', 'lim-time']) {
        const o = setup.store.orders.find((x) => x.orderId === id)!;
        expect(o.status).toBe('cancelled');
        expect(o.closeReason).toBe('engine restart');
        expect(o.closedAt).toBe(T);
      }
      expect(setup.store.audit.filter((a) => a.kind === 'order_cancelled')).toHaveLength(3);
      expect(setup.store.audit.filter((a) => a.kind === 'entry_lost').map((a) => a.detail)).toEqual([
        { orderId: 'lim-entry', symbol: 'ETHUSDT', signalBarT: T - 14_400_000, cause: 'engine restart' },
      ]);
      expect(setup.store.audit.filter((a) => a.kind === 'exit_lost').map((a) => a.detail)).toEqual([
        { orderId: 'lim-info', positionId: 'pos-lim-info', reason: 'reading fell back: 31.20 < 60th pct 36.10', cause: 'engine restart' },
      ]);
      expect(setup.broker.resting()).toEqual([]);
    });

    it('refuses to start with a broker that already holds a resting order, before writing anything', async () => {
      const setup = makeTestSetup();
      const restored = new PaperBroker(
        { makerFee: 0.0002, takerFee: 0.0005, marketSlippageBps: 2, quoteStaleMs: 5000, ackLatencyMs: 100, maxFutureSkewMs: 100, maxArrivalGapMs: 3000 },
        {
          now: T,
          orders: [
            {
              orderId: 'restored-1',
              symbol: 'BTCUSDT',
              side: 'buy',
              type: 'limit',
              limitPrice: 100,
              qty: 1,
              tickSize: 0.1,
              createdAt: T - 1000,
              expiresAt: null,
              arrived: true,
            },
          ],
        }
      );
      const engine = new TraderEngine(setup.config, { ...setup.deps, broker: restored });
      await expect(engine.start(T)).rejects.toThrow('the broker must start empty');
      expect(setup.store.callHistory).toEqual([]);
      expect(setup.store.state.leaseOwner).toBeNull();
    });
  });

  describe('Start check of books that hold open positions and are not configured', () => {
    const strayPosition = (book: TraderBook, symbol: string): TraderPositionRecord => ({
      positionId: `stray-${book}-${symbol}`,
      book,
      engineVersion: 3,
      ruleId: 'some-rule',
      symbol,
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: T - 10_000,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: T + 1_000_000, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0,
      funding: 0,
      realisedPnl: null,
    });

    it('writes one books_not_configured audit row and log line naming each stray book, and starts', async () => {
      const setup = makeTestSetup();
      setup.store.positions.push(strayPosition('p1a', 'BTCUSDT'), strayPosition('p1a', 'ETHUSDT'));
      setup.store.positions.push(strayPosition('t80d' as TraderBook, 'SOLUSDT'));
      setup.store.positions.push({ ...strayPosition('control', 'BTCUSDT') });
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);
      const rows = setup.store.audit.filter((a) => a.kind === 'books_not_configured');
      expect(rows).toHaveLength(1);
      expect(rows[0]).toMatchObject({ t: T, caller: 'engine', book: null, symbol: null, detail: { books: ['p1a', 't80d'] } });
      expect(setup.logs.filter((l) => l.event === 'error' && l.data.event === 'books_not_configured')).toEqual([
        { event: 'error', data: { event: 'books_not_configured', books: ['p1a', 't80d'] } },
      ]);
      expect(setup.store.audit.some((a) => a.kind === 'engine_start')).toBe(true);
      await expect(engine.tick(T + 1000)).resolves.toBeDefined();
    });

    it('writes nothing when every book with an open position is configured', async () => {
      const setup = makeTestSetup();
      setup.store.positions.push(strayPosition('control', 'BTCUSDT'), strayPosition('manual', 'ETHUSDT'));
      await new TraderEngine(setup.config, setup.deps).start(T);
      expect(setup.store.audit.filter((a) => a.kind === 'books_not_configured')).toEqual([]);
      expect(setup.logs.filter((l) => String(l.data.event).startsWith('books_not_configured'))).toEqual([]);
    });

    it('a failing read is logged and does not stop the start', async () => {
      const setup = makeTestSetup();
      setup.store.rejectOnce('listOpenPositionBooks');
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);
      expect(setup.logs.some((l) => l.data.event === 'books_not_configured_check_failed')).toBe(true);
      expect(setup.store.audit.some((a) => a.kind === 'engine_start')).toBe(true);
    });
  });

  describe('Engine lease (Brief 16 Part C)', () => {
    it('1. start calls acquireEngineLease before any other store function, with instanceId, now and leaseStaleMs', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);
      expect(setup.store.callHistory[0]).toEqual({
        method: 'acquireEngineLease',
        args: { owner: setup.deps.instanceId, now: T, staleMs: setup.config.leaseStaleMs },
      });
    });

    it('2. Lease held by another fresh engine: start rejects with EngineLeaseHeldError and writes nothing; tick throws', async () => {
      const setup = makeTestSetup();
      setup.store.state.leaseOwner = 'engine-other-9999';
      setup.store.state.leaseAt = T;
      const engine = new TraderEngine(setup.config, setup.deps);

      await expect(engine.start(T)).rejects.toThrow(EngineLeaseHeldError);

      const forbidden = ['initAccount', 'listOrders', 'closeOrder', 'appendAudit', 'patchEngineState', 'renewEngineLease'];
      for (const m of forbidden) {
        expect(setup.store.callHistory.some((c) => c.method === m)).toBe(false);
      }
      await expect(engine.tick(T)).rejects.toThrow('tick called before start');
    });

    it('3. Old image row: heartbeat 10s old rejects with EngineLeaseHeldError; heartbeat 200s old succeeds', async () => {
      const setup1 = makeTestSetup();
      setup1.store.state.leaseOwner = null;
      setup1.store.state.heartbeatAt = T - 10_000;
      const engine1 = new TraderEngine(setup1.config, setup1.deps);
      await expect(engine1.start(T)).rejects.toThrow(EngineLeaseHeldError);

      const setup2 = makeTestSetup();
      setup2.store.state.leaseOwner = null;
      setup2.store.state.heartbeatAt = T - 200_000;
      const engine2 = new TraderEngine(setup2.config, setup2.deps);
      await expect(engine2.start(T)).resolves.not.toThrow();
    });

    it('4. start whose renewEngineLease answers false: rejects with EngineLeaseLostError, no engine_start audit row', async () => {
      const setup = makeTestSetup();
      setup.store.renewEngineLease = async () => false;
      const engine = new TraderEngine(setup.config, setup.deps);

      await expect(engine.start(T)).rejects.toThrow(EngineLeaseLostError);
      expect(setup.store.audit.some((a) => a.kind === 'engine_start')).toBe(false);
      await expect(engine.tick(T)).rejects.toThrow('tick called before start');
    });

    it('5. The engine_start audit row carries detail.instanceId', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      const startAudit = setup.store.audit.find((a) => a.kind === 'engine_start');
      expect(startAudit).toBeDefined();
      expect((startAudit!.detail as Record<string, unknown>).instanceId).toBe(setup.deps.instanceId);
    });

    it('6. Takeover: next tick rejects with EngineLeaseLostError and no actions/writes happen', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      setup.store.positions.push({
        positionId: 'pos-takeover',
        book: 'control',
        engineVersion: 1,
        ruleId: 'control-v8-perp-4h',
        symbol: 'BTCUSDT',
        side: 'long',
        qty: 1,
        entryPrice: 100,
        entryT: T - 50_000,
        leverage: 1,
        liquidationPrice: null,
        exitPlan: { timeStopAt: T + 100_000, stopPrice: null },
        status: 'open',
        exitPrice: null,
        exitT: null,
        exitReason: null,
        fees: 0.05,
        funding: 0,
        realisedPnl: null,
      });
      setup.store.state.flattenRequestedAt = T + 100_000;

      // Takeover: set fake's leaseOwner to 'engine-other-0002'
      setup.store.state.leaseOwner = 'engine-other-0002';

      const placeSpy = vi.spyOn(setup.broker, 'place');
      const quoteSpy = vi.spyOn(setup.deps, 'quote');
      setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t: T + 100_000 });

      setup.store.callHistory = [];
      const tickNow = T + 100_000;
      await expect(engine.tick(tickNow)).rejects.toThrow(EngineLeaseLostError);

      const leaseLostLog = setup.logs.find((l) => l.data.event === 'lease_lost');
      expect(leaseLostLog).toBeDefined();
      expect(leaseLostLog?.data.reason).toBe('owner_changed');
      expect(leaseLostLog?.data.leaseOwner).toBe('engine-other-0002');

      expect(placeSpy).not.toHaveBeenCalled();
      expect(quoteSpy).not.toHaveBeenCalled();
      expect(setup.scoreBarsCalls.length).toBe(0);
      expect(setup.fetchFundingCalls.length).toBe(0);

      const storeWrites = [
        'closePosition',
        'insertOrder',
        'insertFill',
        'insertPosition',
        'patchEngineState',
        'patchAccountDay',
        'renewEngineLease',
        'appendAudit',
      ];
      for (const w of storeWrites) {
        expect(setup.store.callHistory.some((c) => c.method === w)).toBe(false);
      }
    });

    it('7. Short-circuit after lease loss: next tick rejects with EngineLeaseLostError without calling getEngineState', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      setup.store.state.leaseOwner = 'engine-other-0002';
      await expect(engine.tick(T + 1000)).rejects.toThrow(EngineLeaseLostError);

      setup.store.callHistory = [];
      await expect(engine.tick(T + 2000)).rejects.toThrow(EngineLeaseLostError);
      expect(setup.store.callHistory.some((c) => c.method === 'getEngineState')).toBe(false);
    });

    it('8. Heartbeat renewal: renewEngineLease called with instanceId, now and version; no patchEngineState with heartbeatAt', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      setup.store.callHistory = [];
      const patchStateSpy = vi.spyOn(setup.store, 'patchEngineState');

      const tickNow = T + setup.config.heartbeatEveryMs;
      await engine.tick(tickNow);

      const renewCalls = setup.store.callHistory.filter((c) => c.method === 'renewEngineLease');
      expect(renewCalls.length).toBe(1);
      expect(renewCalls[0].args).toEqual({
        owner: setup.deps.instanceId,
        now: tickNow,
        engineVersion: setup.config.engineVersion,
      });

      for (const call of patchStateSpy.mock.calls) {
        const patch = call[0] as Record<string, unknown>;
        expect('heartbeatAt' in patch).toBe(false);
      }
    });

    it('9. Renewal answering false: tick rejects with EngineLeaseLostError and the next tick too', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      setup.store.renewEngineLease = async () => false;

      const tickNow = T + setup.config.heartbeatEveryMs;
      await expect(engine.tick(tickNow)).rejects.toThrow(EngineLeaseLostError);

      const getEngineStateCallsBefore = setup.store.callHistory.filter((c) => c.method === 'getEngineState').length;

      // Next tick also rejects
      await expect(engine.tick(tickNow + 1000)).rejects.toThrow(EngineLeaseLostError);

      const getEngineStateCallsAfter = setup.store.callHistory.filter((c) => c.method === 'getEngineState').length;
      expect(getEngineStateCallsAfter).toBe(getEngineStateCallsBefore);
    });

    it('10. Constructor validations for leaseStaleMs and instanceId', () => {
      const setup = makeTestSetup();

      // leaseStaleMs invalid
      expect(() => new TraderEngine({ ...setup.config, leaseStaleMs: 0 }, setup.deps)).toThrow(RangeError);
      expect(() => new TraderEngine({ ...setup.config, leaseStaleMs: Number.NaN }, setup.deps)).toThrow(RangeError);
      expect(
        () => new TraderEngine({ ...setup.config, leaseStaleMs: 2 * setup.config.heartbeatEveryMs - 1 }, setup.deps)
      ).toThrow(RangeError);

      // instanceId invalid
      expect(() => new TraderEngine(setup.config, { ...setup.deps, instanceId: '' })).toThrow(RangeError);
      expect(() => new TraderEngine(setup.config, { ...setup.deps, instanceId: 'short' })).toThrow(RangeError);
      expect(() => new TraderEngine(setup.config, { ...setup.deps, instanceId: 'has space in it' })).toThrow(RangeError);
    });

    it('11. Foreign heartbeat mismatch rejects with EngineLeaseLostError and logs reason foreign_heartbeat', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      // Mutate heartbeatAt in store to simulate foreign heartbeat write
      setup.store.state.heartbeatAt = T + 500;

      const placeSpy = vi.spyOn(setup.broker, 'place');
      const quoteSpy = vi.spyOn(setup.deps, 'quote');

      await expect(engine.tick(T + 1000)).rejects.toThrow(EngineLeaseLostError);

      const leaseLostLog = setup.logs.find(
        (l) => l.data.event === 'lease_lost' && l.data.reason === 'foreign_heartbeat'
      );
      expect(leaseLostLog).toBeDefined();
      expect(leaseLostLog?.data.heartbeatAt).toBe(T + 500);
      expect(leaseLostLog?.data.expected).toBe(T);

      expect(placeSpy).not.toHaveBeenCalled();
      expect(quoteSpy).not.toHaveBeenCalled();
      expect(setup.scoreBarsCalls.length).toBe(0);
      expect(setup.fetchFundingCalls.length).toBe(0);
    });

    it('12. Lease renewal runs before money steps; refused renewal aborts before any position close', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      // Position that would exit at T + heartbeatEveryMs if money steps ran
      const stopTime = T + setup.config.heartbeatEveryMs;
      setup.store.positions.push({
        positionId: 'pos-renewal-first',
        book: 'control',
        engineVersion: 1,
        ruleId: 'control-v8-perp-4h',
        symbol: 'BTCUSDT',
        side: 'long',
        qty: 1,
        entryPrice: 100,
        entryT: T,
        leverage: 1,
        liquidationPrice: null,
        exitPlan: { timeStopAt: stopTime, stopPrice: null },
        status: 'open',
        exitPrice: null,
        exitT: null,
        exitReason: null,
        fees: 0.05,
        funding: 0,
        realisedPnl: null,
      });

      setup.quotesMap.set('BTCUSDT', { bid: 105, ask: 105.1, t: stopTime });
      setup.store.renewEngineLease = async () => false;

      const closePositionSpy = vi.spyOn(setup.store, 'closePosition');

      await expect(engine.tick(stopTime)).rejects.toThrow(EngineLeaseLostError);

      const renewalLog = setup.logs.find(
        (l) => l.data.event === 'lease_lost' && l.data.reason === 'renewal_refused'
      );
      expect(renewalLog).toBeDefined();
      expect(closePositionSpy).not.toHaveBeenCalled();
    });

    it('13. Throw in money step does not skip renewal on subsequent tick if lease was not lost', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      // Simulate failure during money step on an earlier tick (e.g. listPositions throws)
      setup.store.throwOnListPositionsBook = 'control';
      await engine.tick(T + 1000);
      expect(setup.logs.some((l) => l.data.event === 'book_step_error')).toBe(true);

      // Clear the failure and tick at heartbeat interval
      setup.store.clearFailures();
      const tickNow = T + setup.config.heartbeatEveryMs;
      const r2 = await engine.tick(tickNow);

      expect(r2).toBeDefined();
      const renewCalls = setup.store.callHistory.filter((c) => c.method === 'renewEngineLease');
      expect(renewCalls.length).toBe(1);
      expect(renewCalls[0].args).toEqual({
        owner: setup.deps.instanceId,
        now: tickNow,
        engineVersion: setup.config.engineVersion,
      });
    });

    it('14. release() lifecycle: returns false before start, true after start, false on second call or after lease lost', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);

      // Before start: returns false, releaseEngineLease not called
      const beforeStart = await engine.release();
      expect(beforeStart).toBe(false);
      expect(setup.store.callHistory.some((c) => c.method === 'releaseEngineLease')).toBe(false);

      // Start engine
      await engine.start(T);

      // Successful release
      const afterStart = await engine.release();
      expect(afterStart).toBe(true);
      expect(setup.store.state.leaseOwner).toBeNull();
      expect(setup.store.state.leaseAt).toBeNull();
      expect(setup.store.state.heartbeatAt).toBeNull();

      // Subsequent release returns false (started was set to false)
      const secondRelease = await engine.release();
      expect(secondRelease).toBe(false);

      // Engine with lost lease: release returns false, releaseEngineLease not called
      const setup2 = makeTestSetup();
      const engine2 = new TraderEngine(setup2.config, setup2.deps);
      await engine2.start(T);

      // Lose lease via foreign takeover
      setup2.store.state.leaseOwner = 'engine-other-9999';
      await expect(engine2.tick(T + 1000)).rejects.toThrow(EngineLeaseLostError);

      setup2.store.callHistory = [];
      const lostRelease = await engine2.release();
      expect(lostRelease).toBe(false);
      expect(setup2.store.callHistory.some((c) => c.method === 'releaseEngineLease')).toBe(false);
    });

    it('1. Adoption: heartbeat due, the fake\'s renewEngineLease applies the write to the fake state and then throws new Error(\'connection reset\') once. That tick rejects with that error. The next tick (store healthy) does NOT reject: the log has heartbeat_adopted, the lost flag is not set (a further tick runs normally), and no second foreign report follows', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      const renewTime = T + setup.config.heartbeatEveryMs;
      let throwOnce = true;
      setup.store.renewEngineLease = async (args) => {
        setup.store.state.heartbeatAt = args.now;
        setup.store.state.leaseAt = args.now;
        setup.store.state.engineVersion = args.engineVersion;
        if (throwOnce) {
          throwOnce = false;
          throw new Error('connection reset');
        }
        return true;
      };

      await expect(engine.tick(renewTime)).rejects.toThrow('connection reset');

      const nextTime = renewTime + 1000;
      await expect(engine.tick(nextTime)).resolves.toBeDefined();

      const adoptedLog = setup.logs.find(
        (l) => l.event === 'warn' && (l.data as Record<string, unknown>).event === 'heartbeat_adopted' && (l.data as Record<string, unknown>).heartbeatAt === renewTime
      );
      expect(adoptedLog).toBeDefined();

      const furtherTime = nextTime + 1000;
      await expect(engine.tick(furtherTime)).resolves.toBeDefined();

      const foreignLogs = setup.logs.filter((l) => (l.data as Record<string, unknown>).reason === 'foreign_heartbeat');
      expect(foreignLogs).toHaveLength(0);
    });

    it('2. A renewal that throws WITHOUT writing: that tick rejects with the error, the next tick renews again (one more renewEngineLease call with the new tick\'s now) and runs normally. The lost flag is not set', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      const renewTime = T + setup.config.heartbeatEveryMs;
      let throwOnce = true;
      const originalRenew = setup.store.renewEngineLease.bind(setup.store);
      setup.store.renewEngineLease = async (args) => {
        if (throwOnce) {
          throwOnce = false;
          throw new Error('socket hang up');
        }
        return originalRenew(args);
      };

      await expect(engine.tick(renewTime)).rejects.toThrow('socket hang up');

      setup.store.callHistory = [];
      const nextTime = renewTime + 1000;
      await expect(engine.tick(nextTime)).resolves.toBeDefined();

      const renewCalls = setup.store.callHistory.filter((c) => c.method === 'renewEngineLease');
      expect(renewCalls).toHaveLength(1);
      expect(renewCalls[0].args).toEqual({
        owner: setup.deps.instanceId,
        now: nextTime,
        engineVersion: setup.config.engineVersion,
      });

      await expect(engine.tick(nextTime + 1000)).resolves.toBeDefined();
    });

    it('3. A foreign heartbeat that is OLDER than the expected one (stored value lower than lastHeartbeatAt) is a lost lease too, and so is a stored null', async () => {
      const setup1 = makeTestSetup();
      const engine1 = new TraderEngine(setup1.config, setup1.deps);
      await engine1.start(T);
      setup1.store.state.heartbeatAt = T - 1000;
      await expect(engine1.tick(T + 1000)).rejects.toThrow(EngineLeaseLostError);
      expect(setup1.logs.some((l) => (l.data as Record<string, unknown>).event === 'lease_lost' && (l.data as Record<string, unknown>).reason === 'foreign_heartbeat')).toBe(true);

      const setup2 = makeTestSetup();
      const engine2 = new TraderEngine(setup2.config, setup2.deps);
      await engine2.start(T);
      setup2.store.state.heartbeatAt = null;
      await expect(engine2.tick(T + 1000)).rejects.toThrow(EngineLeaseLostError);
      expect(setup2.logs.some((l) => (l.data as Record<string, unknown>).event === 'lease_lost' && (l.data as Record<string, unknown>).reason === 'foreign_heartbeat')).toBe(true);
    });

    it('4. An adopted value must be the attempted one: after a thrown renewal, a stored heartbeat that is neither the last written nor the attempted value is a lost lease', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      const renewTime = T + setup.config.heartbeatEveryMs;
      setup.store.renewEngineLease = async () => {
        throw new Error('connection reset');
      };

      await expect(engine.tick(renewTime)).rejects.toThrow('connection reset');

      setup.store.state.heartbeatAt = renewTime + 999;
      await expect(engine.tick(renewTime + 1000)).rejects.toThrow(EngineLeaseLostError);
      expect(setup.logs.some((l) => (l.data as Record<string, unknown>).event === 'lease_lost' && (l.data as Record<string, unknown>).reason === 'foreign_heartbeat')).toBe(true);
    });

    it('5. The lost flag after a foreign heartbeat: the tick rejects with EngineLeaseLostError, then release() answers false and the fake\'s releaseEngineLease was never called, and a further tick rejects without a new getEngineState call', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      setup.store.state.heartbeatAt = T + 999;
      await expect(engine.tick(T + 1000)).rejects.toThrow(EngineLeaseLostError);

      setup.store.callHistory = [];
      const released = await engine.release();
      expect(released).toBe(false);
      expect(setup.store.callHistory.some((c) => c.method === 'releaseEngineLease')).toBe(false);

      setup.store.callHistory = [];
      await expect(engine.tick(T + 2000)).rejects.toThrow(EngineLeaseLostError);
      expect(setup.store.callHistory.some((c) => c.method === 'getEngineState')).toBe(false);
    });

    it('6. release() hands over the heartbeat it wrote: after a start and one renewing tick, releaseEngineLease is called once with { owner, heartbeatAt: <that tick\'s now> }', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      const renewTime = T + setup.config.heartbeatEveryMs;
      await engine.tick(renewTime);

      setup.store.callHistory = [];
      const ok = await engine.release();
      expect(ok).toBe(true);

      const releaseCalls = setup.store.callHistory.filter((c) => c.method === 'releaseEngineLease');
      expect(releaseCalls).toHaveLength(1);
      expect(releaseCalls[0].args).toEqual({
        owner: setup.deps.instanceId,
        heartbeatAt: renewTime,
      });
    });

    it('7. After release() a tick rejects with tick called before start, and a second release() answers false without a store call', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);

      const ok = await engine.release();
      expect(ok).toBe(true);

      await expect(engine.tick(T + 1000)).rejects.toThrow('tick called before start');

      setup.store.callHistory = [];
      const secondOk = await engine.release();
      expect(secondOk).toBe(false);
      expect(setup.store.callHistory.some((c) => c.method === 'releaseEngineLease')).toBe(false);
    });

    it('8. start failing after the acquire (the fake\'s initAccount throws): start rejects, then release() answers true and the fake\'s state has no lease owner. start refused the lease (EngineLeaseHeldError): release() answers false, no store call', async () => {
      const setup1 = makeTestSetup();
      const engine1 = new TraderEngine(setup1.config, setup1.deps);
      setup1.store.initAccount = async () => {
        throw new Error('initAccount exploded');
      };

      await expect(engine1.start(T)).rejects.toThrow('initAccount exploded');
      const releaseAfterFailedStart = await engine1.release();
      expect(releaseAfterFailedStart).toBe(true);
      expect(setup1.store.state.leaseOwner).toBeNull();

      const setup2 = makeTestSetup();
      const engine2 = new TraderEngine(setup2.config, setup2.deps);
      setup2.store.state.leaseOwner = 'another-instance';
      setup2.store.state.leaseAt = T;
      setup2.store.state.heartbeatAt = T;
      await expect(engine2.start(T)).rejects.toThrow(EngineLeaseHeldError);

      setup2.store.callHistory = [];
      const releaseAfterHeld = await engine2.release();
      expect(releaseAfterHeld).toBe(false);
      expect(setup2.store.callHistory.some((c) => c.method === 'releaseEngineLease')).toBe(false);
    });

    it('9. idle() waits for a start in flight, so a release during shutdown comes after every write of start', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      let openGate: () => void = () => {};
      const gate = new Promise<void>((resolve) => {
        openGate = resolve;
      });
      const realInitAccount = setup.store.initAccount.bind(setup.store);
      setup.store.initAccount = async (rec) => {
        await gate;
        return realInitAccount(rec);
      };

      const starting = engine.start(T);
      // Let start get past the acquire and block inside initAccount.
      for (let i = 0; i < 20; i++) await Promise.resolve();
      expect(setup.store.state.leaseOwner).toBe(setup.deps.instanceId);

      let idleSettled = false;
      const idling = engine.idle().then(() => {
        idleSettled = true;
      });
      for (let i = 0; i < 20; i++) await Promise.resolve();
      expect(idleSettled).toBe(false);

      openGate();
      await starting;
      await idling;
      expect(idleSettled).toBe(true);

      expect(await engine.release()).toBe(true);
      const methods = setup.store.callHistory.map((c) => c.method);
      const lastStartWrite = Math.max(methods.lastIndexOf('renewEngineLease'), methods.lastIndexOf('appendAudit'));
      expect(methods.indexOf('releaseEngineLease')).toBeGreaterThan(lastStartWrite);
      expect(setup.store.state.leaseOwner).toBeNull();
    });

    it('10. idle() settles when the start in flight fails, and when no start was ever called', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await expect(engine.idle()).resolves.toBeUndefined();

      setup.store.initAccount = async () => {
        throw new Error('initAccount exploded');
      };
      const starting = engine.start(T);
      const idling = engine.idle();
      await expect(starting).rejects.toThrow('initAccount exploded');
      await expect(idling).resolves.toBeUndefined();
    });

    it('11. A clean stop while an adoption is pending leaves the row alone (release answers false)', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);
      const realRenew = setup.store.renewEngineLease.bind(setup.store);
      setup.store.renewEngineLease = async (args) => {
        await realRenew(args);
        throw new Error('connection reset');
      };
      const dueAt = T + setup.config.heartbeatEveryMs;
      await expect(engine.tick(dueAt)).rejects.toThrow('connection reset');
      expect(setup.store.state.heartbeatAt).toBe(dueAt);

      setup.store.callHistory = [];
      expect(await engine.release()).toBe(false);
      const call = setup.store.callHistory.find((c) => c.method === 'releaseEngineLease');
      expect(call?.args).toEqual({ owner: setup.deps.instanceId, heartbeatAt: T });
      expect(setup.store.state.leaseOwner).toBe(setup.deps.instanceId);
      expect(setup.store.state.heartbeatAt).toBe(dueAt);
    });

    it('12. The adopting tick does not renew again', async () => {
      const setup = makeTestSetup();
      const engine = new TraderEngine(setup.config, setup.deps);
      await engine.start(T);
      const realRenew = setup.store.renewEngineLease.bind(setup.store);
      let failOnce = true;
      setup.store.renewEngineLease = async (args) => {
        const answer = await realRenew(args);
        if (failOnce) {
          failOnce = false;
          throw new Error('connection reset');
        }
        return answer;
      };
      const dueAt = T + setup.config.heartbeatEveryMs;
      await expect(engine.tick(dueAt)).rejects.toThrow('connection reset');

      setup.store.callHistory = [];
      await engine.tick(dueAt + 1_000);
      expect(setup.store.callHistory.some((c) => c.method === 'renewEngineLease')).toBe(false);
      expect(setup.store.state.heartbeatAt).toBe(dueAt);
    });
  });

  it('Source check: engine.ts contains buildOperatorFlatten( exactly once', () => {
    const enginePath = path.resolve(__dirname, 'engine.ts');
    const source = fs.readFileSync(enginePath, 'utf8');
    const matches = source.match(/buildOperatorFlatten\(/g);
    expect(matches).not.toBeNull();
    expect(matches?.length).toBe(1);
  });
});

describe('TraderEngine readings history', () => {
  const T = Date.UTC(2026, 10, 16, 0); // bar close time
  const barT = T - 14_400_000; // bar open time

  const scored = (
    symbol: string,
    score: number,
    trend: number | null,
    candles = 500
  ): PerpScoreOutcome => ({
    status: 'scored',
    symbol,
    interval: '4h',
    barT,
    score,
    tier: 'neutral',
    confidence: 0.5,
    components:
      trend === null
        ? [{ category: 'momentum', score: 5, weight: 1 }]
        : [
            { category: 'trend', score: trend, weight: 0.4 },
            { category: 'momentum', score: 5, weight: 0.6 },
          ],
    inputs: { candles, htfCandles: 500, hasFutures: true, hasSentiment: true, hasHtf: true },
  });

  const setQuotes = (setup: ReturnType<typeof makeTestSetup>, t: number): void => {
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t });
    setup.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.04, t });
  };

  /** Starts an engine and runs the two ticks that score and evaluate the bar. */
  const runBar = async (setup: ReturnType<typeof makeTestSetup>, outcomes: PerpScoreOutcome[]) => {
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    setup.setScoreOutcomes(outcomes);
    setQuotes(setup, T + 75_000);
    await engine.tick(T + 75_000);
    await engine.idle();
    setQuotes(setup, T + 76_000);
    const report = await engine.tick(T + 76_000);
    return { engine, report };
  };

  it('writes one reading of each kind the stored score row holds per scored coin (trend first), and none for a coin without a row', async () => {
    const setup = makeTestSetup();
    await runBar(setup, [
      scored('BTCUSDT', 10, 41.25),
      scored('ETHUSDT', 12, null),
      { status: 'skipped', symbol: 'SOLUSDT', interval: '4h', barT, reason: 'fetch_error', detail: 'x' },
    ]);

    const row = (symbol: string, kind: TraderReadingRecord['kind'], value: number): TraderReadingRecord => ({
      symbol,
      interval: '4h',
      kind,
      scorerVersion: SCORER_CONFIG_VERSION,
      barT,
      value,
      source: 'engine',
      candles: 500,
      createdAt: T + 76_000,
    });
    // The scripted rows hold a trend and a momentum score (ETH no trend), no volume or volatility
    // (so no price4) and no SuperTrend direction.
    expect(setup.store.readings).toEqual([
      row('BTCUSDT', 'trend', 41.25),
      row('BTCUSDT', 'momentum', 5),
      row('ETHUSDT', 'momentum', 5),
    ]);
  });

  it('a later tick of the same bar writes nothing more, and with appendReadings false no reading is written at all', async () => {
    const setup = makeTestSetup();
    const { engine } = await runBar(setup, [scored('BTCUSDT', 10, 41.25)]);
    const calls = () => setup.store.callHistory.filter((c) => c.method === 'insertReading').length;
    // One write per kind the row holds: its trend and its momentum.
    expect(calls()).toBe(2);
    setQuotes(setup, T + 77_000);
    await engine.tick(T + 77_000);
    await engine.idle();
    setQuotes(setup, T + 110_000);
    await engine.tick(T + 110_000);
    expect(calls()).toBe(2);
    expect(setup.store.readings.map((r) => r.kind)).toEqual(['trend', 'momentum']);

    const outcomes = [scored('BTCUSDT', 10, 5), scored('ETHUSDT', -35, -60), scored('SOLUSDT', 40, 70)];
    const on = makeTestSetup();
    await runBar(on, outcomes);
    const off = makeTestSetup();
    off.config = { ...off.config, appendReadings: false };
    const offRun = await runBar(off, outcomes);
    expect(offRun.report.entries).toBe(2);
    expect(off.store.readings).toEqual([]);
    expect(off.store.callHistory.some((c) => c.method === 'insertReading')).toBe(false);
    expect(off.store.orders).toEqual(on.store.orders);
    // The start row says which of the two ran. Every other audit row is the same.
    const startDetail = (s: ReturnType<typeof makeTestSetup>) =>
      (s.store.audit.find((a) => a.kind === 'engine_start')!.detail as { appendReadings: boolean }).appendReadings;
    expect(startDetail(on)).toBe(true);
    expect(startDetail(off)).toBe(false);
    const withoutStart = (s: ReturnType<typeof makeTestSetup>) => s.store.audit.filter((a) => a.kind !== 'engine_start');
    expect(withoutStart(off)).toEqual(withoutStart(on));
  });

  it('a composite that is not a finite number gives no reading at all, and a trend that is not gives no trend reading (the other kinds of that row are written)', async () => {
    const setup = makeTestSetup();
    await runBar(setup, [
      scored('BTCUSDT', Number.NaN, 30),
      scored('ETHUSDT', 10, Number.NaN),
      scored('SOLUSDT', 10, 0),
    ]);
    expect(setup.store.readings.map((r) => [r.symbol, r.kind, r.value])).toEqual([
      ['ETHUSDT', 'momentum', 5],
      ['SOLUSDT', 'trend', 0],
      ['SOLUSDT', 'momentum', 5],
    ]);

    // A row that does not say how many candles it scored is no reading either.
    const noCandles = makeTestSetup();
    await runBar(noCandles, [scored('BTCUSDT', 10, 30, 0), scored('ETHUSDT', 10, 31, 499.5), scored('SOLUSDT', 10, 32, 1)]);
    expect(noCandles.store.readings.map((r) => [r.symbol, r.kind, r.value, r.candles])).toEqual([
      ['SOLUSDT', 'trend', 32, 1],
      ['SOLUSDT', 'momentum', 5, 1],
    ]);
  });

  it('the reading is the STORED row`s trend when a score row of the bar exists already', async () => {
    const setup = makeTestSetup();
    setup.store.scores.push({
      symbol: 'BTCUSDT',
      interval: '4h',
      barT,
      engineVersion: 1,
      source: 'perp',
      score: 10,
      tier: 'neutral',
      components: [{ category: 'trend', score: 12, weight: 1 }],
      inputs: { candles: 499, htfCandles: 1, hasFutures: false, hasSentiment: false, hasHtf: false },
      spotScore: null,
      createdAt: T,
    });
    await runBar(setup, [scored('BTCUSDT', 10, 99)]);
    expect(setup.store.readings).toHaveLength(1);
    expect(setup.store.readings[0]).toMatchObject({ symbol: 'BTCUSDT', value: 12, candles: 499 });
  });

  it('an existing reading is never overwritten: equal within the tolerance is silent, a different one is audited', async () => {
    const existing = (value: number): TraderReadingRecord => ({
      symbol: 'BTCUSDT',
      interval: '4h',
      kind: 'trend',
      scorerVersion: SCORER_CONFIG_VERSION,
      barT,
      value,
      source: 'seed',
      candles: 500,
      createdAt: T - 1,
    });

    const same = makeTestSetup();
    same.store.readings.push(existing(41.25 + READING_TOLERANCE / 2));
    await runBar(same, [scored('BTCUSDT', 10, 41.25)]);
    const trendRows = (s: ReturnType<typeof makeTestSetup>) => s.store.readings.filter((r) => r.kind === 'trend');
    expect(trendRows(same)).toEqual([existing(41.25 + READING_TOLERANCE / 2)]);
    // The momentum reading of the same row has no stored one and is written.
    expect(same.store.readings.map((r) => [r.symbol, r.kind, r.value, r.source, r.candles, r.barT, r.createdAt])).toEqual([
      ['BTCUSDT', 'trend', 41.25 + READING_TOLERANCE / 2, 'seed', 500, barT, T - 1],
      ['BTCUSDT', 'momentum', 5, 'engine', 500, barT, T + 76_000],
    ]);
    expect(same.store.audit.filter((a) => a.kind === 'reading_mismatch')).toEqual([]);
    expect(same.logs.some((l) => l.data.event === 'reading_mismatch')).toBe(false);

    const other = makeTestSetup();
    other.store.readings.push(existing(40));
    await runBar(other, [scored('BTCUSDT', 10, 41.25)]);
    expect(trendRows(other)).toEqual([existing(40)]);
    // The whole history of the bar: the stored trend untouched, the momentum written whole.
    expect(other.store.readings).toEqual([
      existing(40),
      {
        symbol: 'BTCUSDT',
        interval: '4h',
        kind: 'momentum',
        scorerVersion: SCORER_CONFIG_VERSION,
        barT,
        value: 5,
        source: 'engine',
        candles: 500,
        createdAt: T + 76_000,
      },
    ]);
    expect(other.logs.filter((l) => l.data.event === 'reading_mismatch').map((l) => l.data.kind)).toEqual(['trend']);
    expect(other.logs.filter((l) => l.data.event === 'reading_mismatch')).toHaveLength(1);
    expect(other.store.audit.filter((a) => a.kind === 'reading_mismatch')).toEqual([
      {
        t: T + 76_000,
        kind: 'reading_mismatch',
        caller: 'engine',
        engineVersion: 1,
        book: null,
        symbol: 'BTCUSDT',
        detail: {
          barT,
          kind: 'trend',
          scorerVersion: SCORER_CONFIG_VERSION,
          stored: 40,
          computed: 41.25,
          storedSource: 'seed',
        },
      },
    ]);

    // A reading of another scorer version is another history: it does not block the write.
    const version = makeTestSetup();
    version.store.readings.push({ ...existing(40), scorerVersion: SCORER_CONFIG_VERSION + 1 });
    await runBar(version, [scored('BTCUSDT', 10, 41.25)]);
    expect(trendRows(version)).toHaveLength(2);
    expect(version.store.readings).toHaveLength(3);
    expect(version.store.audit.filter((a) => a.kind === 'reading_mismatch')).toEqual([]);
  });

  it('a failed reading write loses that reading only: the tick resolves, the other coins are written, the entries are those of a run without the failure', async () => {
    const outcomes = [scored('BTCUSDT', 10, 5), scored('ETHUSDT', -35, -60), scored('SOLUSDT', 40, 70)];

    const clean = makeTestSetup();
    const cleanRun = await runBar(clean, outcomes);

    const failing = makeTestSetup();
    failing.store.rejectOnce('insertReading');
    const failingRun = await runBar(failing, outcomes);

    expect(cleanRun.report.entries).toBe(2);
    expect(failingRun.report.entries).toBe(2);
    expect(failing.store.orders).toEqual(clean.store.orders);
    expect(failing.store.positions).toEqual(clean.store.positions);
    expect(failing.store.fills).toEqual(clean.store.fills);
    expect(failing.store.audit).toEqual(clean.store.audit);
    const pairs = (s: ReturnType<typeof makeTestSetup>) => s.store.readings.map((r) => `${r.symbol} ${r.kind}`);
    expect(pairs(clean)).toEqual([
      'BTCUSDT trend',
      'BTCUSDT momentum',
      'ETHUSDT trend',
      'ETHUSDT momentum',
      'SOLUSDT trend',
      'SOLUSDT momentum',
    ]);
    // The first write (BTC trend) fails: that one reading is lost, BTC's momentum is still written.
    expect(pairs(failing)).toEqual(pairs(clean).slice(1));
    expect(
      failing.logs.filter((l) => l.data.event === 'reading_step_failed').map((l) => [l.data.symbol, l.data.kind])
    ).toEqual([['BTCUSDT', 'trend']]);
  });

  it('the readings are written after every entry of the bar, and also when a kill arrives after the scoring began', async () => {
    const outcomes = [scored('BTCUSDT', 10, 5), scored('ETHUSDT', -35, -60), scored('SOLUSDT', 40, 70)];

    const setup = makeTestSetup();
    await runBar(setup, outcomes);
    const methods = setup.store.callHistory.map((c) => c.method);
    const firstReading = methods.indexOf('insertReading');
    const lastOrder = methods.lastIndexOf('insertOrder');
    expect(lastOrder).toBeGreaterThan(-1);
    expect(firstReading).toBeGreaterThan(lastOrder);

    // The kill lands between the tick that started the scoring and the tick that evaluates it.
    const killed = makeTestSetup();
    const engine = new TraderEngine(killed.config, killed.deps);
    await engine.start(T);
    killed.setScoreOutcomes(outcomes);
    setQuotes(killed, T + 75_000);
    await engine.tick(T + 75_000);
    await engine.idle();
    killed.store.state = { ...killed.store.state, killed: true };
    setQuotes(killed, T + 76_000);
    const report = await engine.tick(T + 76_000);
    expect(report.entries).toBe(0);
    expect(killed.store.orders).toEqual([]);
    expect(killed.store.scores).toHaveLength(3);
    expect(killed.store.readings.map((r) => [r.symbol, r.kind, r.value])).toEqual([
      ['BTCUSDT', 'trend', 5],
      ['BTCUSDT', 'momentum', 5],
      ['ETHUSDT', 'trend', -60],
      ['ETHUSDT', 'momentum', 5],
      ['SOLUSDT', 'trend', 70],
      ['SOLUSDT', 'momentum', 5],
    ]);
  });

  it('the tolerance is 1e-6 in absolute terms and two-sided, and a row the engine itself wrote is compared like any other', async () => {
    expect(READING_TOLERANCE).toBe(1e-6);
    const row = (value: number, source: 'engine' | 'seed'): TraderReadingRecord => ({
      symbol: 'BTCUSDT',
      interval: '4h',
      kind: 'trend',
      scorerVersion: SCORER_CONFIG_VERSION,
      barT,
      value,
      source,
      candles: 500,
      createdAt: T - 1,
    });
    const mismatches = async (stored: number, source: 'engine' | 'seed' = 'seed') => {
      const setup = makeTestSetup();
      setup.store.readings.push(row(stored, source));
      await runBar(setup, [scored('BTCUSDT', 10, 40)]);
      return setup.store.audit.filter((a) => a.kind === 'reading_mismatch').length;
    };
    expect(await mismatches(40 + 5e-7)).toBe(0);
    expect(await mismatches(40 - 5e-7)).toBe(0);
    expect(await mismatches(40 + 2e-6)).toBe(1);
    expect(await mismatches(40 - 2e-6)).toBe(1);
    expect(await mismatches(42.5)).toBe(1);
    expect(await mismatches(37.5)).toBe(1);
    expect(await mismatches(42.5, 'engine')).toBe(1);
  });

  it('a failure anywhere in the reading step (the read of the existing row, the audit of a mismatch) leaves the bar finished and the entries as they were', async () => {
    const outcomes = [scored('BTCUSDT', 10, 5), scored('ETHUSDT', -35, -60), scored('SOLUSDT', 40, 70)];
    const existing: TraderReadingRecord = {
      symbol: 'BTCUSDT',
      interval: '4h',
      kind: 'trend',
      scorerVersion: SCORER_CONFIG_VERSION,
      barT,
      value: 99,
      source: 'seed',
      candles: 500,
      createdAt: T - 1,
    };

    const clean = makeTestSetup();
    await runBar(clean, outcomes);

    const readFails = makeTestSetup();
    readFails.store.readings.push({ ...existing });
    readFails.store.rejectOnce('getReading');
    const readRun = await runBar(readFails, outcomes);
    expect(readRun.report.entries).toBe(2);
    expect(readFails.store.state.lastEvaluatedBarT).toBe(barT);
    expect(readFails.store.orders).toEqual(clean.store.orders);
    const sixRows = [
      'BTCUSDT trend seed',
      'BTCUSDT momentum engine',
      'ETHUSDT trend engine',
      'ETHUSDT momentum engine',
      'SOLUSDT trend engine',
      'SOLUSDT momentum engine',
    ];
    const rowsOf = (s: ReturnType<typeof makeTestSetup>) => s.store.readings.map((r) => `${r.symbol} ${r.kind} ${r.source}`);
    expect(rowsOf(readFails)).toEqual(sixRows);
    expect(readFails.logs.filter((l) => l.data.event === 'reading_step_failed')).toHaveLength(1);

    const auditFails = makeTestSetup();
    auditFails.store.readings.push({ ...existing });
    auditFails.store.rejectOnAppendAuditKind = 'reading_mismatch';
    const auditRun = await runBar(auditFails, outcomes);
    expect(auditRun.report.entries).toBe(2);
    expect(auditFails.store.state.lastEvaluatedBarT).toBe(barT);
    expect(auditFails.store.orders).toEqual(clean.store.orders);
    expect(rowsOf(auditFails)).toEqual(sixRows);
    expect(auditFails.logs.filter((l) => l.data.event === 'reading_step_failed')).toHaveLength(1);
  });

  it('a score row whose components cannot all be read costs that coin its trend reading and nothing else: its rule score stands, the control trades it as in a clean run, and no score failure is logged', async () => {
    const outcomes = [scored('BTCUSDT', 10, 5), scored('ETHUSDT', -35, -60), scored('SOLUSDT', 40, 70)];
    const clean = makeTestSetup();
    const cleanRun = await runBar(clean, outcomes);

    const odd = makeTestSetup();
    const sol = scored('SOLUSDT', 40, 70);
    if (sol.status === 'scored') {
      // A null entry: reading the trend of this row throws inside the engine.
      sol.components = [null as never, ...sol.components];
    }
    const oddRun = await runBar(odd, [outcomes[0], outcomes[1], sol]);

    expect(cleanRun.report.entries).toBe(2);
    expect(oddRun.report.entries).toBe(2);
    const trades = (s: ReturnType<typeof makeTestSetup>) => s.store.orders.map((o) => `${o.book} ${o.symbol} ${o.side} ${o.status}`);
    expect(trades(clean)).toContain('control SOLUSDT buy filled');
    expect(trades(odd)).toEqual(trades(clean));
    expect(odd.logs.some((l) => l.data.event === 'insertScore_failed')).toBe(false);
    expect(odd.store.state.lastEvaluatedBarT).toBe(barT);
    expect(odd.store.readings.map((r) => `${r.symbol} ${r.kind}`)).toEqual([
      'BTCUSDT trend',
      'BTCUSDT momentum',
      'ETHUSDT trend',
      'ETHUSDT momentum',
      'SOLUSDT momentum',
    ]);
  });

  it('a coin whose score row could not be stored gets no reading, and a paused engine still writes its readings', async () => {
    const outcomes = [scored('BTCUSDT', 10, 5), scored('ETHUSDT', -35, -60), scored('SOLUSDT', 40, 70)];

    const noRow = makeTestSetup();
    noRow.store.rejectOnInsertScoreSymbol = 'SOLUSDT';
    await runBar(noRow, outcomes);
    expect(noRow.store.scores.map((s) => s.symbol)).toEqual(['BTCUSDT', 'ETHUSDT']);
    expect(noRow.store.readings.map((r) => `${r.symbol} ${r.kind}`)).toEqual([
      'BTCUSDT trend',
      'BTCUSDT momentum',
      'ETHUSDT trend',
      'ETHUSDT momentum',
    ]);

    const paused = makeTestSetup();
    paused.store.state = { ...paused.store.state, paused: true };
    const run = await runBar(paused, outcomes);
    expect(run.report.entries).toBe(0);
    expect(paused.store.orders.filter((o) => o.status === 'filled')).toEqual([]);
    expect(paused.store.readings.map((r) => `${r.symbol} ${r.kind}`)).toEqual([
      'BTCUSDT trend',
      'BTCUSDT momentum',
      'ETHUSDT trend',
      'ETHUSDT momentum',
      'SOLUSDT trend',
      'SOLUSDT momentum',
    ]);
  });
});

describe('TraderEngine readings history, the four kinds', () => {
  const T = Date.UTC(2026, 10, 16, 0); // bar close time
  const barT = T - 14_400_000; // bar open time

  /** A score row with the four price categories and, when given, a SuperTrend direction. */
  const full = (
    symbol: string,
    cats: { trend: number; momentum: number; volume: number; volatility: number },
    supertrendDir?: unknown
  ): PerpScoreOutcome =>
    ({
      status: 'scored',
      symbol,
      interval: '4h',
      barT,
      score: 10,
      tier: 'neutral',
      confidence: 0.5,
      components: [
        { category: 'trend', score: cats.trend, weight: 0.27 },
        { category: 'momentum', score: cats.momentum, weight: 0.18 },
        { category: 'volume', score: cats.volume, weight: 0.09 },
        { category: 'volatility', score: cats.volatility, weight: 0.09 },
        { category: 'futures', score: 90, weight: 0.18 },
        { category: 'sentiment', score: 90, weight: 0.09 },
        { category: 'htf', score: 90, weight: 0.1 },
      ],
      ...(supertrendDir === undefined ? {} : { supertrendDir }),
      inputs: { candles: 500, htfCandles: 500, hasFutures: true, hasSentiment: true, hasHtf: true },
    }) as PerpScoreOutcome;

  const runBar = async (setup: ReturnType<typeof makeTestSetup>, outcomes: PerpScoreOutcome[]) => {
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    setup.setScoreOutcomes(outcomes);
    for (const t of [T + 75_000, T + 76_000]) {
      setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t });
      setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t });
      setup.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.04, t });
      await engine.tick(t);
      await engine.idle();
    }
  };

  const CATS = { trend: -57.1, momentum: -41.3, volume: 12.5, volatility: -20 };
  // (3 * -57.1 + 2 * -41.3 + 12.5 - 20) / 7 = -261.4 / 7
  const PRICE4 = (3 / 7) * -57.1 + (2 / 7) * -41.3 + (1 / 7) * 12.5 + (1 / 7) * -20;

  it('a full row gives four readings in the order trend, price4, momentum, supertrend, with the fixed price4 weights and the direction as -1 or +1', async () => {
    const setup = makeTestSetup();
    await runBar(setup, [full('BTCUSDT', CATS, -1), full('ETHUSDT', { trend: 10, momentum: 20, volume: 30, volatility: 40 }, 1)]);
    expect(PRICE4).toBeCloseTo(-37.342857142857142, 9);
    expect(setup.store.readings.map((r) => [r.symbol, r.kind, r.value, r.source, r.candles, r.barT, r.createdAt])).toEqual([
      ['BTCUSDT', 'trend', -57.1, 'engine', 500, barT, T + 76_000],
      ['BTCUSDT', 'price4', PRICE4, 'engine', 500, barT, T + 76_000],
      ['BTCUSDT', 'momentum', -41.3, 'engine', 500, barT, T + 76_000],
      ['BTCUSDT', 'supertrend', -1, 'engine', 500, barT, T + 76_000],
      ['ETHUSDT', 'trend', 10, 'engine', 500, barT, T + 76_000],
      // (3 * 10 + 2 * 20 + 30 + 40) / 7 = 20
      ['ETHUSDT', 'price4', (3 / 7) * 10 + (2 / 7) * 20 + (1 / 7) * 30 + (1 / 7) * 40, 'engine', 500, barT, T + 76_000],
      ['ETHUSDT', 'momentum', 20, 'engine', 500, barT, T + 76_000],
      ['ETHUSDT', 'supertrend', 1, 'engine', 500, barT, T + 76_000],
    ]);
    expect(setup.store.readings[5].value).toBeCloseTo(20, 9);
    // The score rows carry the direction.
    expect(setup.store.scores.map((s) => [s.symbol, s.supertrendDir])).toEqual([
      ['BTCUSDT', -1],
      ['ETHUSDT', 1],
    ]);
  });

  it('a direction that is absent or not exactly 1 or -1 is stored as null and gives no supertrend reading, and a row without one of the four price categories gives no price4', async () => {
    for (const bad of [undefined, null, 0, 2, -2, 0.5, Number.NaN, '1', 'up']) {
      const setup = makeTestSetup();
      await runBar(setup, [full('BTCUSDT', CATS, bad)]);
      expect(setup.store.scores.map((s) => s.supertrendDir)).toEqual([null]);
      expect(setup.store.readings.map((r) => r.kind)).toEqual(['trend', 'price4', 'momentum']);
    }

    const setup = makeTestSetup();
    const noVolume = full('BTCUSDT', CATS, 1);
    if (noVolume.status === 'scored') {
      noVolume.components = noVolume.components.filter((c) => c.category !== 'volume');
    }
    await runBar(setup, [noVolume]);
    expect(setup.store.readings.map((r) => r.kind)).toEqual(['trend', 'momentum', 'supertrend']);
  });

  it('every kind comes from the STORED score row when one exists: its categories and its direction, not the new outcome`s', async () => {
    const setup = makeTestSetup();
    setup.store.scores.push({
      symbol: 'BTCUSDT',
      interval: '4h',
      barT,
      engineVersion: 1,
      source: 'perp',
      score: 10,
      tier: 'neutral',
      components: [
        { category: 'trend', score: 7, weight: 1 },
        { category: 'momentum', score: 14, weight: 1 },
        { category: 'volume', score: 21, weight: 1 },
        { category: 'volatility', score: 28, weight: 1 },
      ],
      inputs: { candles: 499, htfCandles: 1, hasFutures: false, hasSentiment: false, hasHtf: false },
      supertrendDir: 1,
      spotScore: null,
      createdAt: T,
    });
    await runBar(setup, [full('BTCUSDT', CATS, -1)]);
    // (3 * 7 + 2 * 14 + 21 + 28) / 7 = 14
    expect(setup.store.readings.map((r) => [r.kind, r.value, r.candles])).toEqual([
      ['trend', 7, 499],
      ['price4', (3 / 7) * 7 + (2 / 7) * 14 + (1 / 7) * 21 + (1 / 7) * 28, 499],
      ['momentum', 14, 499],
      ['supertrend', 1, 499],
    ]);
    expect(setup.store.readings[1].value).toBeCloseTo(14, 9);

    // A stored row from before the direction was kept has none: no supertrend reading, the rest as before.
    const older = makeTestSetup();
    older.store.scores.push({
      symbol: 'BTCUSDT',
      interval: '4h',
      barT,
      engineVersion: 1,
      source: 'perp',
      score: 10,
      tier: 'neutral',
      components: [{ category: 'trend', score: 7, weight: 1 }],
      inputs: { candles: 499, htfCandles: 1, hasFutures: false, hasSentiment: false, hasHtf: false },
      spotScore: null,
      createdAt: T,
    });
    await runBar(older, [full('BTCUSDT', CATS, -1)]);
    expect(older.store.readings.map((r) => [r.kind, r.value])).toEqual([['trend', 7]]);
  });

  it('a stored reading is compared per kind: a different stored direction and a different stored price4 are each audited with their kind, the equal kinds are silent, and nothing is overwritten', async () => {
    const stored = (kind: TraderReadingRecord['kind'], value: number): TraderReadingRecord => ({
      symbol: 'BTCUSDT',
      interval: '4h',
      kind,
      scorerVersion: SCORER_CONFIG_VERSION,
      barT,
      value,
      source: 'seed',
      candles: 500,
      createdAt: T - 1,
    });
    const setup = makeTestSetup();
    setup.store.readings.push(stored('trend', -57.1), stored('price4', PRICE4 + 0.5), stored('momentum', -41.3), stored('supertrend', 1));
    await runBar(setup, [full('BTCUSDT', CATS, -1)]);

    expect(setup.store.readings).toEqual([
      stored('trend', -57.1),
      stored('price4', PRICE4 + 0.5),
      stored('momentum', -41.3),
      stored('supertrend', 1),
    ]);
    const audits = setup.store.audit.filter((a) => a.kind === 'reading_mismatch');
    expect(audits.map((a) => a.detail)).toEqual([
      { barT, kind: 'price4', scorerVersion: SCORER_CONFIG_VERSION, stored: PRICE4 + 0.5, computed: PRICE4, storedSource: 'seed' },
      { barT, kind: 'supertrend', scorerVersion: SCORER_CONFIG_VERSION, stored: 1, computed: -1, storedSource: 'seed' },
    ]);
    expect(setup.logs.filter((l) => l.data.event === 'reading_mismatch').map((l) => [l.data.symbol, l.data.kind])).toEqual([
      ['BTCUSDT', 'price4'],
      ['BTCUSDT', 'supertrend'],
    ]);
  });

  it('a failed write of one kind loses that reading only, and with appendReadings false no kind is written while the score row still carries the direction', async () => {
    const failing = makeTestSetup();
    let n = 0;
    const realInsert = failing.store.insertReading.bind(failing.store);
    failing.store.insertReading = async (rec) => {
      n += 1;
      // The second write of the bar: BTC's price4.
      if (n === 2) {
        throw new Error('simulated failure on the second reading');
      }
      return realInsert(rec);
    };
    await runBar(failing, [full('BTCUSDT', CATS, -1)]);
    expect(failing.store.readings.map((r) => r.kind)).toEqual(['trend', 'momentum', 'supertrend']);
    expect(failing.logs.filter((l) => l.data.event === 'reading_step_failed').map((l) => [l.data.symbol, l.data.kind])).toEqual([
      ['BTCUSDT', 'price4'],
    ]);
    expect(failing.store.state.lastEvaluatedBarT).toBe(barT);

    const off = makeTestSetup();
    off.config = { ...off.config, appendReadings: false };
    await runBar(off, [full('BTCUSDT', CATS, -1)]);
    expect(off.store.readings).toEqual([]);
    expect(off.store.scores.map((s) => s.supertrendDir)).toEqual([-1]);
  });

  it('the new kinds change no decision: orders, positions, fills and audit rows of a bar are the same with and without the direction and the extra categories', async () => {
    const lean = (symbol: string, score: number, trend: number): PerpScoreOutcome => ({
      status: 'scored',
      symbol,
      interval: '4h',
      barT,
      score,
      tier: 'neutral',
      confidence: 0.5,
      components: [{ category: 'trend', score: trend, weight: 0.27 }],
      inputs: { candles: 500, htfCandles: 500, hasFutures: true, hasSentiment: true, hasHtf: true },
    });
    const rich = (symbol: string, score: number, trend: number): PerpScoreOutcome => {
      const o = full(symbol, { trend, momentum: 33, volume: -12, volatility: 8 }, trend >= 0 ? 1 : -1);
      return o.status === 'scored' ? { ...o, score } : o;
    };
    const a = makeTestSetup();
    await runBar(a, [lean('BTCUSDT', 10, 5), lean('ETHUSDT', -35, -60), lean('SOLUSDT', 40, 70)]);
    const b = makeTestSetup();
    await runBar(b, [rich('BTCUSDT', 10, 5), rich('ETHUSDT', -35, -60), rich('SOLUSDT', 40, 70)]);
    expect(a.store.orders.length).toBeGreaterThan(0);
    expect(b.store.orders).toEqual(a.store.orders);
    expect(b.store.positions).toEqual(a.store.positions);
    expect(b.store.fills).toEqual(a.store.fills);
    expect(b.store.audit).toEqual(a.store.audit);
    expect(a.store.readings.map((r) => r.kind)).toEqual(['trend', 'trend', 'trend']);
    expect(b.store.readings).toHaveLength(12);
  });
});

describe('TraderEngine tail rule book', () => {
  const BAR = 14_400_000;
  const T = Date.UTC(2026, 10, 16, 0); // bar close time
  const barT = T - BAR; // bar open time
  const SYMBOLS = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT'] as const;

  /** The trend rule with a window short enough to write out: 20 bars, at least 10 readings. */
  const TEST_TAIL: TailRuleConfig = { ...P1A_RULE, lookbackBars: 20, minReadings: 10 };
  /** Twenty readings -10 to 9: the type 7 cutoffs are 7.1 above and -8.1 below. */
  const TWENTY = Array.from({ length: 20 }, (_, i) => i - 10);

  const scored = (symbol: string, score: number, trend: number | null): PerpScoreOutcome => ({
    status: 'scored',
    symbol,
    interval: '4h',
    barT,
    score,
    tier: 'neutral',
    confidence: 0.5,
    components:
      trend === null
        ? [{ category: 'momentum', score: 5, weight: 1 }]
        : [
            { category: 'trend', score: trend, weight: 0.4 },
            { category: 'momentum', score: 5, weight: 0.6 },
          ],
    inputs: { candles: 500, htfCandles: 500, hasFutures: true, hasSentiment: true, hasHtf: true },
  });

  const setQuotes = (setup: ReturnType<typeof makeTestSetup>, t: number): void => {
    setup.quotesMap.set('BTCUSDT', { bid: 100, ask: 100.2, t });
    setup.quotesMap.set('ETHUSDT', { bid: 50, ask: 50.1, t });
    setup.quotesMap.set('SOLUSDT', { bid: 20, ask: 20.04, t });
  };

  /** Adds the tail book between the control and the manual book, as production orders them. */
  const withTail = (setup: ReturnType<typeof makeTestSetup>, rule: TailRuleConfig = TEST_TAIL) => {
    const [control, manual] = setup.config.books;
    setup.config = { ...setup.config, books: [control, { ...control, book: 'p1a', rule }, manual] };
    return setup;
  };

  const reading = (symbol: string, t: number, value: number, over: Partial<TraderReadingRecord> = {}): TraderReadingRecord => ({
    symbol,
    interval: '4h',
    kind: 'trend',
    scorerVersion: SCORER_CONFIG_VERSION,
    barT: t,
    value,
    source: 'seed',
    candles: 500,
    createdAt: T - 1,
    ...over,
  });

  /** Stores values[0] one bar before the signal bar, values[1] two bars before, and so on. */
  const seedHistory = (setup: ReturnType<typeof makeTestSetup>, symbol: string, values: readonly number[] = TWENTY): void => {
    values.forEach((value, i) => {
      setup.store.readings.push(reading(symbol, barT - (i + 1) * BAR, value));
    });
  };
  const seedAll = (setup: ReturnType<typeof makeTestSetup>): void => {
    for (const symbol of SYMBOLS) seedHistory(setup, symbol);
  };

  /** Starts an engine and runs the two ticks that score and evaluate the bar. */
  const runBar = async (setup: ReturnType<typeof makeTestSetup>, outcomes: PerpScoreOutcome[]) => {
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    setup.setScoreOutcomes(outcomes);
    setQuotes(setup, T + 75_000);
    await engine.tick(T + 75_000);
    await engine.idle();
    setQuotes(setup, T + 76_000);
    const report = await engine.tick(T + 76_000);
    return { engine, report };
  };

  const tailRow = (setup: ReturnType<typeof makeTestSetup>) => {
    const rows = setup.store.audit.filter((a) => a.kind === 'evaluate' && a.book === 'p1a');
    expect(rows).toHaveLength(1);
    return rows[0].detail as {
      intents: number;
      skips: Array<{ symbol: string; reason: string; score: number | null }>;
      scores: Array<{ symbol: string; score: number | null; status: string }>;
      tail: {
        historyTrusted: boolean;
        windowReadFailed: string[];
        coins: Array<{ symbol: string; reading: number | null; upper: number | null; lower: number | null; readingsUsed: number }>;
      };
    };
  };
  const windowCalls = (setup: ReturnType<typeof makeTestSetup>) =>
    setup.store.callHistory.filter((c) => c.method === 'listReadingWindow').map((c) => c.args);
  const tailPositions = (setup: ReturnType<typeof makeTestSetup>) =>
    setup.store.positions.filter((p) => p.book === 'p1a').map((p) => [p.symbol, p.side]);

  // The composite and the trend disagree on purpose: the control reads the one, the tail rule the other.
  const OUTCOMES = [scored('BTCUSDT', -35, 41.25), scored('ETHUSDT', -35, -60), scored('SOLUSDT', 40, 5)];

  it('the control book trades the same bar the same way with and without the tail book, and its orders are placed before the tail book reads a window', async () => {
    const alone = makeTestSetup();
    seedAll(alone);
    const aloneRun = await runBar(alone, OUTCOMES);

    const both = withTail(makeTestSetup());
    seedAll(both);
    const bothRun = await runBar(both, OUTCOMES);

    const ofControl = (s: ReturnType<typeof makeTestSetup>) => ({
      orders: s.store.orders.filter((o) => o.book === 'control'),
      positions: s.store.positions.filter((p) => p.book === 'control'),
      fills: s.store.fills.filter((f) => f.book === 'control'),
      audit: s.store.audit.filter((a) => a.book === 'control'),
      account: s.store.accounts.get('control'),
      // The score rows and the spot scores asked for belong to the bar, not to a book: the tail
      // book must not change which coins count as scored.
      scores: s.store.scores,
      spotCalls: s.spotScoresCalls,
    });
    expect(ofControl(alone).orders).toHaveLength(3);
    expect(ofControl(alone).audit.length).toBeGreaterThan(0);
    expect(ofControl(both)).toEqual(ofControl(alone));
    expect(aloneRun.report.entries).toBe(3);
    expect(bothRun.report.entries).toBe(5);

    // The same holds when the trend and the composite name different coins as scored: a coin with
    // a trend and no finite composite, and the ticks that ask for the spot scores afterwards.
    const mixed = [scored('BTCUSDT', -35, 41.25), scored('ETHUSDT', Number.NaN, -60), scored('SOLUSDT', 40, null)];
    const later = async (s: ReturnType<typeof makeTestSetup>) => {
      s.setSpotScores(new Map([['BTCUSDT', 11], ['ETHUSDT', 22], ['SOLUSDT', 33]]));
      const run = await runBar(s, mixed);
      for (const dt of [140_000, 200_000, 260_000]) {
        setQuotes(s, T + dt);
        await run.engine.tick(T + dt);
        await run.engine.idle();
      }
    };
    const aloneMixed = makeTestSetup();
    seedAll(aloneMixed);
    await later(aloneMixed);
    const bothMixed = withTail(makeTestSetup());
    seedAll(bothMixed);
    await later(bothMixed);
    const spotWrites = (s: ReturnType<typeof makeTestSetup>) =>
      s.store.callHistory.filter((c) => c.method === 'setScoreSpot').map((c) => c.args);
    // The spot score is written for the coins with a stored composite, BTC and SOL, with or without the tail book.
    expect(aloneMixed.store.scores.map((r) => [r.symbol, r.spotScore])).toEqual([
      ['BTCUSDT', 11],
      ['SOLUSDT', 33],
    ]);
    expect(spotWrites(aloneMixed).length).toBeGreaterThan(0);
    expect(spotWrites(bothMixed)).toEqual(spotWrites(aloneMixed));
    expect(ofControl(bothMixed)).toEqual(ofControl(aloneMixed));

    const controlEvaluate = both.store.audit.find((a) => a.kind === 'evaluate' && a.book === 'control');
    expect(controlEvaluate).toBeDefined();
    expect('tail' in (controlEvaluate!.detail as Record<string, unknown>)).toBe(false);
    expect((controlEvaluate!.detail as { scores: Array<{ score: number }> }).scores.map((s) => s.score)).toEqual([-35, -35, 40]);

    const history = both.store.callHistory;
    const lastControlOrder = history.reduce(
      (last, c, i) => (c.method === 'insertOrder' && (c.args as TraderOrderRecord).book === 'control' ? i : last),
      -1
    );
    const firstWindow = history.findIndex((c) => c.method === 'listReadingWindow');
    expect(lastControlOrder).toBeGreaterThan(-1);
    expect(firstWindow).toBeGreaterThan(lastControlOrder);
    expect(alone.store.callHistory.some((c) => c.method === 'listReadingWindow')).toBe(false);
    // The readings history is the same whoever trades.
    expect(both.store.readings).toEqual(alone.store.readings);
  });

  it('the tail book enters from the stored trend readings: long above the upper cutoff, short below the lower, in its own book, also against the control', async () => {
    const setup = withTail(makeTestSetup());
    seedAll(setup);
    await runBar(setup, OUTCOMES);

    const positions = setup.store.positions.filter((p) => p.book === 'p1a');
    expect(positions.map((p) => [p.symbol, p.side, p.ruleId, p.exitPlan.timeStopAt, p.engineVersion])).toEqual([
      ['BTCUSDT', 'long', 'p1a-trend-tail-perp-4h', T + 4 * BAR, 1],
      ['ETHUSDT', 'short', 'p1a-trend-tail-perp-4h', T + 4 * BAR, 1],
    ]);
    // The control holds the same coins, BTC the other way round.
    expect(setup.store.positions.filter((p) => p.book === 'control').map((p) => [p.symbol, p.side])).toEqual([
      ['BTCUSDT', 'short'],
      ['ETHUSDT', 'short'],
      ['SOLUSDT', 'long'],
    ]);

    const orders = setup.store.orders.filter((o) => o.book === 'p1a');
    expect(orders.map((o) => [o.symbol, o.side, o.type, o.role, o.status, o.signalBarT, o.ruleId, o.reason])).toEqual([
      ['BTCUSDT', 'buy', 'market', 'entry', 'filled', barT, 'p1a-trend-tail-perp-4h', 'v8 trend on perp 4h bars 41.25 above its 3.3-day 90th percentile 7.10'],
      ['ETHUSDT', 'sell', 'market', 'entry', 'filled', barT, 'p1a-trend-tail-perp-4h', 'v8 trend on perp 4h bars -60.00 below its 3.3-day 10th percentile -8.10'],
    ]);
    // 10% of 1,000 USDT at 1x: 100 USDT of notional each, from the book's own account.
    expect(positions[0].qty * positions[0].entryPrice).toBeGreaterThan(99);
    expect(positions[0].qty * positions[0].entryPrice).toBeLessThanOrEqual(100.1);
    expect(setup.store.accounts.get('p1a')?.startBalance).toBe(1000);

    const rows = setup.store.audit.filter((a) => a.kind === 'evaluate' && a.book === 'p1a');
    expect(rows).toHaveLength(1);
    const coin = (symbol: string, value: number) => ({
      symbol,
      reading: value,
      upper: expect.closeTo(7.1, 9),
      lower: expect.closeTo(-8.1, 9),
      readingsUsed: 20,
      fromBarT: barT - 20 * BAR,
      toBarT: barT - BAR,
    });
    expect(rows[0].detail).toEqual({
      barT,
      ruleId: 'p1a-trend-tail-perp-4h',
      intents: 2,
      skips: [{ symbol: 'SOLUSDT', reason: 'inside_cutoffs', score: 5 }],
      scores: [
        { symbol: 'BTCUSDT', score: 41.25, status: 'scored' },
        { symbol: 'ETHUSDT', score: -60, status: 'scored' },
        { symbol: 'SOLUSDT', score: 5, status: 'scored' },
      ],
      tail: {
        reading: 'trend',
        scorerVersion: SCORER_CONFIG_VERSION,
        lookbackBars: 20,
        minReadings: 10,
        upperQ: 0.9,
        lowerQ: 0.1,
        historyTrusted: true,
        windowReadFailed: [],
        coins: [coin('BTCUSDT', 41.25), coin('ETHUSDT', -60), coin('SOLUSDT', 5)],
      },
    });
  });

  it('a coin with fewer readings than the minimum is skipped as short_history, one with exactly the minimum is decided', async () => {
    const setup = withTail(makeTestSetup());
    seedHistory(setup, 'BTCUSDT', TWENTY.slice(0, 9));
    seedHistory(setup, 'ETHUSDT', [-5, -4, -3, -2, -1, 0, 1, 2, 3, 4]);
    await runBar(setup, [scored('BTCUSDT', 0, 41.25), scored('ETHUSDT', 0, -60), scored('SOLUSDT', 0, 70)]);

    expect(tailPositions(setup)).toEqual([['ETHUSDT', 'short']]);
    const detail = tailRow(setup);
    expect(detail.intents).toBe(1);
    expect(detail.skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'short_history', score: 41.25 },
      { symbol: 'SOLUSDT', reason: 'short_history', score: 70 },
    ]);
    expect(detail.tail.coins.map((c) => [c.symbol, c.readingsUsed, c.upper === null, c.lower === null])).toEqual([
      ['BTCUSDT', 9, true, true],
      ['ETHUSDT', 10, false, false],
      ['SOLUSDT', 0, true, true],
    ]);
  });

  it('the window asked for is the rule`s: the 1,080 bars before the signal bar for P1-A, by coin, kind and scorer version', async () => {
    const real = withTail(makeTestSetup(), P1A_RULE);
    await runBar(real, OUTCOMES);
    expect(windowCalls(real)).toEqual(
      SYMBOLS.map((symbol) => ({
        symbol,
        interval: '4h',
        kind: 'trend',
        scorerVersion: SCORER_CONFIG_VERSION,
        fromBarT: barT - 1080 * BAR,
        toBarT: barT - BAR,
      }))
    );
    expect(tailPositions(real)).toEqual([]);
    expect(tailRow(real).skips.map((s) => s.reason)).toEqual(['short_history', 'short_history', 'short_history']);

    // Rows that are not in the window change nothing: the signal bar itself, a bar before the window,
    // another scorer version, another interval.
    const noisy = withTail(makeTestSetup());
    seedAll(noisy);
    for (const symbol of SYMBOLS) {
      noisy.store.readings.push(reading(symbol, barT - 21 * BAR, 1000));
      noisy.store.readings.push(reading(symbol, barT - 5 * BAR, 1000, { scorerVersion: SCORER_CONFIG_VERSION + 1 }));
      noisy.store.readings.push(reading(symbol, barT - 5 * BAR, 1000, { interval: '1h' }));
    }
    noisy.store.readings.push(reading('SOLUSDT', barT, 5));
    await runBar(noisy, OUTCOMES);
    expect(windowCalls(noisy).map((q) => [(q as { fromBarT: number }).fromBarT, (q as { toBarT: number }).toBarT])).toEqual([
      [barT - 20 * BAR, barT - BAR],
      [barT - 20 * BAR, barT - BAR],
      [barT - 20 * BAR, barT - BAR],
    ]);
    expect(tailRow(noisy).tail.coins.map((c) => c.readingsUsed)).toEqual([20, 20, 20]);
    expect(tailRow(noisy).tail.coins[0].upper).toBeCloseTo(7.1, 9);
    expect(tailPositions(noisy)).toEqual([
      ['BTCUSDT', 'long'],
      ['ETHUSDT', 'short'],
    ]);
  });

  it('a window that cannot be read gives that coin no decision and stops nothing else', async () => {
    const clean = withTail(makeTestSetup());
    seedAll(clean);
    await runBar(clean, OUTCOMES);

    const setup = withTail(makeTestSetup());
    seedAll(setup);
    setup.store.rejectOnListReadingWindowSymbol = 'BTCUSDT';
    const run = await runBar(setup, OUTCOMES);

    expect(tailPositions(setup)).toEqual([['ETHUSDT', 'short']]);
    expect(run.report.entries).toBe(4);
    expect(setup.store.state.lastEvaluatedBarT).toBe(barT);
    const detail = tailRow(setup);
    expect(detail.skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'no_score', score: null },
      { symbol: 'SOLUSDT', reason: 'inside_cutoffs', score: 5 },
    ]);
    expect(detail.scores[0]).toEqual({ symbol: 'BTCUSDT', score: null, status: 'scored' });
    expect(detail.tail.windowReadFailed).toEqual(['BTCUSDT']);
    expect(detail.tail.coins[0]).toMatchObject({ symbol: 'BTCUSDT', reading: null, upper: null, readingsUsed: 0 });
    expect(
      setup.logs.filter((l) => l.data.event === 'listReadingWindow_failed').map((l) => [l.data.book, l.data.symbol, l.data.barT])
    ).toEqual([['p1a', 'BTCUSDT', barT]]);
    // The control and the readings of the bar are those of a run without the failure.
    expect(setup.store.orders.filter((o) => o.book === 'control')).toEqual(clean.store.orders.filter((o) => o.book === 'control'));
    expect(setup.store.readings).toEqual(clean.store.readings);
    expect(clean.store.readings.filter((r) => r.barT === barT && r.kind === 'trend').map((r) => r.symbol)).toEqual(['BTCUSDT', 'ETHUSDT', 'SOLUSDT']);
  });

  it('without the readings index (appendReadings false) the tail book reads no window and enters nothing, and the control trades as before', async () => {
    const on = withTail(makeTestSetup());
    seedAll(on);
    await runBar(on, OUTCOMES);

    const off = withTail(makeTestSetup());
    seedAll(off);
    off.config = { ...off.config, appendReadings: false };
    const run = await runBar(off, OUTCOMES);

    expect(run.report.entries).toBe(3);
    expect(tailPositions(off)).toEqual([]);
    expect(windowCalls(off)).toEqual([]);
    const detail = tailRow(off);
    expect(detail.tail.historyTrusted).toBe(false);
    expect(detail.skips).toEqual([
      { symbol: 'BTCUSDT', reason: 'short_history', score: 41.25 },
      { symbol: 'ETHUSDT', reason: 'short_history', score: -60 },
      { symbol: 'SOLUSDT', reason: 'short_history', score: 5 },
    ]);
    expect(off.store.orders.filter((o) => o.book === 'control')).toEqual(on.store.orders.filter((o) => o.book === 'control'));
    expect(tailRow(on).tail.historyTrusted).toBe(true);
  });

  it('the reading is the trend of the STORED score row, and a coin without a stored trend gets no decision and no window read', async () => {
    const setup = withTail(makeTestSetup());
    seedAll(setup);
    // A row of this bar exists already (a restart): its trend decides, not the new outcome's.
    setup.store.scores.push({
      symbol: 'BTCUSDT',
      interval: '4h',
      barT,
      engineVersion: 1,
      source: 'perp',
      score: 0,
      tier: 'neutral',
      components: [{ category: 'trend', score: 41.25, weight: 1 }],
      inputs: { candles: 500, htfCandles: 1, hasFutures: false, hasSentiment: false, hasHtf: false },
      spotScore: null,
      createdAt: T,
    });
    await runBar(setup, [
      scored('BTCUSDT', 0, -60),
      // No trend component in the row.
      scored('ETHUSDT', 0, null),
      // A composite that is not a number stores no row, so the trend of the outcome is not used.
      scored('SOLUSDT', Number.NaN, 70),
    ]);

    expect(tailPositions(setup)).toEqual([['BTCUSDT', 'long']]);
    expect(tailRow(setup).skips).toEqual([
      { symbol: 'ETHUSDT', reason: 'no_score', score: null },
      { symbol: 'SOLUSDT', reason: 'no_score', score: null },
    ]);
    expect(windowCalls(setup).map((q) => (q as { symbol: string }).symbol)).toEqual(['BTCUSDT']);

    // A coin that was not scored at all is in the row with its status and no decision.
    const skipped = withTail(makeTestSetup());
    seedAll(skipped);
    await runBar(skipped, [
      scored('BTCUSDT', 0, 41.25),
      { status: 'skipped', symbol: 'ETHUSDT', interval: '4h', barT, reason: 'fetch_error', detail: 'x' },
      scored('SOLUSDT', 0, 5),
    ]);
    expect(tailPositions(skipped)).toEqual([['BTCUSDT', 'long']]);
    expect(tailRow(skipped).scores).toEqual([
      { symbol: 'BTCUSDT', score: 41.25, status: 'scored' },
      { symbol: 'ETHUSDT', score: null, status: 'skipped', reason: 'fetch_error' },
      { symbol: 'SOLUSDT', score: 5, status: 'scored' },
    ]);
    // It is in the decision too, as a coin with no reading.
    expect(tailRow(skipped).skips).toEqual([
      { symbol: 'ETHUSDT', reason: 'no_score', score: null },
      { symbol: 'SOLUSDT', reason: 'inside_cutoffs', score: 5 },
    ]);
    expect(tailRow(skipped).tail.coins.map((c) => c.symbol)).toEqual(['BTCUSDT', 'ETHUSDT', 'SOLUSDT']);
    expect(windowCalls(skipped).map((q) => (q as { symbol: string }).symbol)).toEqual(['BTCUSDT', 'SOLUSDT']);
  });

  it('one position per coin per book: an open position of the tail book blocks its entry, one of the control does not', async () => {
    const position = (book: TraderBook, positionId: string): TraderPositionRecord => ({
      positionId,
      book,
      engineVersion: 1,
      ruleId: book === 'p1a' ? 'p1a-trend-tail-perp-4h' : 'control-v8-perp-4h',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryPrice: 100,
      entryT: T - BAR,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: T + 3 * BAR, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    });
    const outcomes = [scored('BTCUSDT', 0, 41.25), scored('ETHUSDT', 0, 5), scored('SOLUSDT', 0, 5)];

    const own = withTail(makeTestSetup());
    seedAll(own);
    own.store.positions.push(position('p1a', 'pos-own'));
    await runBar(own, outcomes);
    expect(own.store.positions.filter((p) => p.book === 'p1a').map((p) => p.positionId)).toEqual(['pos-own']);
    expect(tailRow(own).skips[0]).toEqual({ symbol: 'BTCUSDT', reason: 'position_open', score: 41.25 });
    // Its window is read and recorded all the same: the row shows what the reading was ranked against.
    expect(tailRow(own).tail.coins[0]).toMatchObject({ symbol: 'BTCUSDT', reading: 41.25, readingsUsed: 20 });
    expect(tailRow(own).tail.coins[0].upper).toBeCloseTo(7.1, 9);

    const other = withTail(makeTestSetup());
    seedAll(other);
    other.store.positions.push(position('control', 'pos-control'));
    await runBar(other, outcomes);
    expect(tailPositions(other)).toEqual([['BTCUSDT', 'long']]);
    expect(other.store.positions.find((p) => p.positionId === 'pos-control')?.status).toBe('open');
  });

  it('a position of the tail book closes at its time stop, by an exit order of that book and rule', async () => {
    const setup = withTail(makeTestSetup());
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const stopTime = T + 100_000;
    setup.store.positions.push({
      positionId: 'pos-tail-stop',
      book: 'p1a',
      engineVersion: 1,
      ruleId: 'p1a-trend-tail-perp-4h',
      symbol: 'BTCUSDT',
      side: 'short',
      qty: 1,
      entryPrice: 100,
      entryT: T,
      leverage: 1,
      liquidationPrice: null,
      exitPlan: { timeStopAt: stopTime, stopPrice: null },
      status: 'open',
      exitPrice: null,
      exitT: null,
      exitReason: null,
      fees: 0.05,
      funding: 0,
      realisedPnl: null,
    });

    setup.quotesMap.set('BTCUSDT', { bid: 95, ask: 95.1, t: stopTime - 1 });
    expect((await engine.tick(stopTime - 1)).exits).toBe(0);
    setup.quotesMap.set('BTCUSDT', { bid: 95, ask: 95.1, t: stopTime });
    expect((await engine.tick(stopTime)).exits).toBe(1);

    const pos = setup.store.positions.find((p) => p.positionId === 'pos-tail-stop');
    expect(pos?.status).toBe('closed');
    expect(pos?.exitReason).toBe('time stop reached');
    const exit = setup.store.orders.filter((o) => o.positionId === 'pos-tail-stop' && o.role === 'exit');
    expect(exit.map((o) => [o.book, o.ruleId, o.side, o.type, o.status])).toEqual([
      ['p1a', 'p1a-trend-tail-perp-4h', 'buy', 'market', 'filled'],
    ]);
  });

  it('the constructor refuses a tail rule whose window makes no sense, and names the rule in the start row', async () => {
    const bad = (over: Partial<TailRuleConfig>) => () => {
      const setup = withTail(makeTestSetup(), { ...TEST_TAIL, ...over });
      return new TraderEngine(setup.config, setup.deps);
    };
    expect(bad({})).not.toThrow();
    expect(bad({ minReadings: 20 })).not.toThrow();
    expect(bad({ minReadings: 21 })).toThrow(RangeError);
    expect(bad({ minReadings: 0 })).toThrow(RangeError);
    expect(bad({ minReadings: 10.5 })).toThrow(RangeError);
    expect(bad({ lookbackBars: 0, minReadings: 0 })).toThrow(RangeError);
    expect(bad({ lookbackBars: 20.5 })).toThrow(RangeError);
    expect(bad({ lowerQ: 0.9, upperQ: 0.9 })).toThrow(RangeError);
    expect(bad({ lowerQ: 0 })).toThrow(RangeError);
    expect(bad({ upperQ: 1 })).toThrow(RangeError);
    expect(bad({ reading: 'composite' as 'trend' })).toThrow(RangeError);
    expect(bad({ book: 'control' })).toThrow(RangeError);
    expect(bad({ interval: '1h' })).toThrow(RangeError);

    const setup = withTail(makeTestSetup());
    const engine = new TraderEngine(setup.config, setup.deps);
    await engine.start(T);
    const start = setup.store.audit.find((a) => a.kind === 'engine_start');
    expect((start?.detail as { appendReadings: boolean }).appendReadings).toBe(true);
    expect((start?.detail as { books: Array<{ book: string; ruleId: string | null }> }).books.map((b) => [b.book, b.ruleId])).toEqual([
      ['control', 'control-v8-perp-4h'],
      ['p1a', 'p1a-trend-tail-perp-4h'],
      ['manual', null],
    ]);
  });

  it('a bar whose scores arrive after the entry window is not entered by the tail book, and an outcome of another bar is not taken for the signal bar', async () => {
    // The scoring starts in time and its result is applied 11 minutes after the close.
    const late = withTail(makeTestSetup());
    seedAll(late);
    const engine = new TraderEngine(late.config, late.deps);
    await engine.start(T);
    late.setScoreOutcomes(OUTCOMES);
    setQuotes(late, T + 75_000);
    await engine.tick(T + 75_000);
    await engine.idle();
    setQuotes(late, T + 660_000);
    const report = await engine.tick(T + 660_000);
    expect(report.evaluated).toBe(barT);
    expect(report.entries).toBe(0);
    expect(late.store.orders).toEqual([]);
    const lateRow = tailRow(late);
    expect(lateRow.intents).toBe(0);
    expect(lateRow.skips.map((s) => s.reason)).toEqual(['late', 'late', 'late']);
    expect(lateRow.tail.coins).toEqual([]);
    // One tick inside the window, for contrast: 10 minutes after the close is still in time.
    const inTime = withTail(makeTestSetup());
    seedAll(inTime);
    const engine2 = new TraderEngine(inTime.config, inTime.deps);
    await engine2.start(T);
    inTime.setScoreOutcomes(OUTCOMES);
    setQuotes(inTime, T + 75_000);
    await engine2.tick(T + 75_000);
    await engine2.idle();
    setQuotes(inTime, T + 600_000);
    await engine2.tick(T + 600_000);
    expect(tailPositions(inTime)).toEqual([
      ['BTCUSDT', 'long'],
      ['ETHUSDT', 'short'],
    ]);

    // The scorer hands back a row of the bar before for one coin: that coin is skipped as wrong_bar.
    const stale = withTail(makeTestSetup());
    seedAll(stale);
    await runBar(stale, [{ ...scored('BTCUSDT', 0, 41.25), barT: barT - BAR }, scored('ETHUSDT', 0, -60), scored('SOLUSDT', 0, 5)]);
    expect(tailPositions(stale).filter(([symbol]) => symbol === 'BTCUSDT')).toEqual([]);
    expect(tailRow(stale).skips.find((s) => s.symbol === 'BTCUSDT')?.reason).toBe('wrong_bar');
  });

  it('a killed engine evaluates no tail book, and a paused one records the decision and places nothing', async () => {
    const killed = withTail(makeTestSetup());
    seedAll(killed);
    const engine = new TraderEngine(killed.config, killed.deps);
    await engine.start(T);
    killed.setScoreOutcomes(OUTCOMES);
    setQuotes(killed, T + 75_000);
    await engine.tick(T + 75_000);
    await engine.idle();
    killed.store.state = { ...killed.store.state, killed: true };
    setQuotes(killed, T + 76_000);
    await engine.tick(T + 76_000);
    expect(killed.store.audit.filter((a) => a.kind === 'evaluate')).toEqual([]);
    expect(windowCalls(killed)).toEqual([]);
    expect(killed.store.orders).toEqual([]);

    const paused = withTail(makeTestSetup());
    seedAll(paused);
    paused.store.state = { ...paused.store.state, paused: true };
    const run = await runBar(paused, OUTCOMES);
    expect(run.report.entries).toBe(0);
    expect(tailRow(paused).intents).toBe(2);
    expect(tailPositions(paused)).toEqual([]);
    expect(paused.store.orders.filter((o) => o.status === 'filled')).toEqual([]);
  });
});
