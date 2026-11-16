// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { TraderOrder } from './trader-order';
import { TraderFill } from './trader-fill';
import { TraderPosition } from './trader-position';
import { TraderAudit } from './trader-audit';
import { TraderState } from './trader-state';
import { DEFAULT_ENGINE_STATE, type TraderOrderRecord } from '@/lib/trader/types';

describe('trader models schema tests', () => {
  it('each model declares exact collection name and indexes matching specification', () => {
    // TraderOrder
    expect(TraderOrder.collection.name).toBe('traderorders');
    expect(TraderOrder.schema.indexes()).toEqual([
      [{ orderId: 1 }, expect.objectContaining({ unique: true })],
      [{ book: 1, status: 1 }, expect.not.objectContaining({ unique: true })],
      [{ book: 1, createdAt: -1 }, expect.not.objectContaining({ unique: true })],
    ]);

    // TraderFill
    expect(TraderFill.collection.name).toBe('traderfills');
    expect(TraderFill.schema.indexes()).toEqual([
      [{ fillId: 1 }, expect.objectContaining({ unique: true })],
      [{ orderId: 1 }, expect.not.objectContaining({ unique: true })],
      [{ book: 1, t: -1 }, expect.not.objectContaining({ unique: true })],
    ]);

    // TraderPosition
    expect(TraderPosition.collection.name).toBe('traderpositions');
    expect(TraderPosition.schema.indexes()).toEqual([
      [{ positionId: 1 }, expect.objectContaining({ unique: true })],
      [{ book: 1, status: 1 }, expect.not.objectContaining({ unique: true })],
      [{ book: 1, entryT: -1 }, expect.not.objectContaining({ unique: true })],
      [
        { book: 1, symbol: 1 },
        expect.objectContaining({
          unique: true,
          partialFilterExpression: { status: 'open' },
        }),
      ],
    ]);

    // TraderAudit
    expect(TraderAudit.collection.name).toBe('traderaudit');
    expect(TraderAudit.schema.indexes()).toEqual([
      [{ t: -1 }, expect.not.objectContaining({ unique: true })],
      [{ kind: 1, t: -1 }, expect.not.objectContaining({ unique: true })],
      [{ 'detail.orderId': 1, t: 1 }, expect.objectContaining({ sparse: true })],
    ]);

    // TraderState
    expect(TraderState.collection.name).toBe('traderstate');
    expect(TraderState.schema.indexes()).toEqual([
      [{ key: 1 }, expect.objectContaining({ unique: true })],
    ]);
  });

  it('sets minimize: false on all five schemas', () => {
    expect(TraderOrder.schema.get('minimize')).toBe(false);
    expect(TraderFill.schema.get('minimize')).toBe(false);
    expect(TraderPosition.schema.get('minimize')).toBe(false);
    expect(TraderAudit.schema.get('minimize')).toBe(false);
    expect(TraderState.schema.get('minimize')).toBe(false);
  });

  it('validates trader order documents correctly', async () => {
    const validOrder: TraderOrderRecord = {
      orderId: 'ord-1',
      book: 'p1a',
      engineVersion: 1,
      ruleId: 'r1',
      symbol: 'BTCUSDT',
      side: 'buy',
      type: 'limit',
      role: 'entry',
      limitPrice: 50000,
      qty: 0.1,
      status: 'resting',
      positionId: null,
      signalBarT: 1000,
      replacesOrderId: null,
      reason: 'signal test',
      createdAt: 1000,
      expiresAt: 2000,
      closedAt: null,
      closeReason: null,
    };

    const doc = new TraderOrder(validOrder);
    await expect(doc.validate()).resolves.toBeUndefined();

    // Market order with limitPrice: null passes
    const marketOrder = new TraderOrder({
      ...validOrder,
      orderId: 'ord-2',
      type: 'market',
      limitPrice: null,
    });
    await expect(marketOrder.validate()).resolves.toBeUndefined();

    // Invalid side 'hold'
    const invalidSide = new TraderOrder({
      ...validOrder,
      side: 'hold' as unknown as TraderOrderRecord['side'],
    });
    await expect(invalidSide.validate()).rejects.toThrow();

    // Invalid book 'other'
    const invalidBook = new TraderOrder({
      ...validOrder,
      book: 'other' as unknown as TraderOrderRecord['book'],
    });
    await expect(invalidBook.validate()).rejects.toThrow();

    // Invalid qty: 0
    const zeroQty = new TraderOrder({ ...validOrder, qty: 0 });
    await expect(zeroQty.validate()).rejects.toThrow();

    // Invalid qty: NaN
    const nanQty = new TraderOrder({ ...validOrder, qty: Number.NaN });
    await expect(nanQty.validate()).rejects.toThrow();

    // Invalid limitPrice: -1
    const negLimit = new TraderOrder({ ...validOrder, limitPrice: -1 });
    await expect(negLimit.validate()).rejects.toThrow();
  });

  it('initialises TraderState with only key: engine to DEFAULT_ENGINE_STATE defaults', () => {
    const doc = new TraderState({ key: 'engine' });
    expect(doc.key).toBe(DEFAULT_ENGINE_STATE.key);
    expect(doc.paused).toBe(DEFAULT_ENGINE_STATE.paused);
    expect(doc.killed).toBe(DEFAULT_ENGINE_STATE.killed);
    expect(doc.changedBy).toBe(DEFAULT_ENGINE_STATE.changedBy);
    expect(doc.changedAt).toBe(DEFAULT_ENGINE_STATE.changedAt);
    expect(doc.evaluateNowRequestedAt).toBe(DEFAULT_ENGINE_STATE.evaluateNowRequestedAt);
    expect(doc.flattenRequestedAt).toBe(DEFAULT_ENGINE_STATE.flattenRequestedAt);
    expect(doc.heartbeatAt).toBe(DEFAULT_ENGINE_STATE.heartbeatAt);
    expect(doc.engineVersion).toBe(DEFAULT_ENGINE_STATE.engineVersion);
  });
});
