// @vitest-environment node
import { describe, expect, it } from 'vitest';
import {
  accrueFunding,
  nominalFundingTime,
  settlementsOwed,
  type FundingDeps,
  type FundingRow,
  type FundingStore,
} from './funding';
import type { TraderAuditRecord, TraderFundingRecord, TraderPositionRecord } from './types';

function H(n: number): number {
  return Date.UTC(2026, 10, 16, n);
}

class FakeFundingStore implements FundingStore {
  fundingRows = new Map<string, TraderFundingRecord>();
  openUpdates: Array<{ positionId: string; patch: { funding?: number } }> = [];
  lateFunding: Array<{ positionId: string; amount: number; expectedFunding?: number }> = [];
  storedFunding = new Map<string, number>();
  auditRows: TraderAuditRecord[] = [];
  sumFundingCalls: string[] = [];
  throwOnInsertPositionId: string | null = null;

  async insertFunding(rec: TraderFundingRecord): Promise<boolean> {
    if (this.throwOnInsertPositionId === rec.positionId) {
      throw new Error(`store insert error for ${rec.positionId}`);
    }
    const key = `${rec.positionId}:${rec.fundingTime}`;
    if (this.fundingRows.has(key)) {
      return false;
    }
    this.fundingRows.set(key, rec);
    return true;
  }

  async sumFunding(positionId: string): Promise<number> {
    this.sumFundingCalls.push(positionId);
    let total = 0;
    for (const rec of this.fundingRows.values()) {
      if (rec.positionId === positionId) {
        total += rec.amount;
      }
    }
    return total;
  }

  async updateOpenPosition(positionId: string, patch: { funding?: number }): Promise<boolean> {
    this.openUpdates.push({ positionId, patch });
    if (patch.funding !== undefined) {
      this.storedFunding.set(positionId, patch.funding);
    }
    return true;
  }

  async applyLateFunding(positionId: string, amount: number, expectedFunding?: number): Promise<boolean> {
    this.lateFunding.push({ positionId, amount, expectedFunding });
    const stored = this.storedFunding.get(positionId);
    if (stored !== undefined && expectedFunding !== undefined && Math.abs(stored - expectedFunding) > 1e-9) {
      return false;
    }
    if (stored !== undefined) {
      this.storedFunding.set(positionId, stored + amount);
    }
    return true;
  }

  async appendAudit(row: TraderAuditRecord): Promise<void> {
    this.auditRows.push(row);
  }
}

function makePosition(overrides: Partial<TraderPositionRecord> = {}): TraderPositionRecord {
  return {
    positionId: 'pos-1',
    book: 'p1a',
    engineVersion: 1,
    ruleId: 'rule-1',
    symbol: 'BTCUSDT',
    side: 'long',
    qty: 2,
    entryPrice: 100,
    entryT: H(0) + 75_000,
    leverage: 1,
    liquidationPrice: null,
    exitPlan: { timeStopAt: null, stopPrice: null },
    status: 'open',
    exitPrice: null,
    exitT: null,
    exitReason: null,
    fees: 0,
    funding: 0,
    realisedPnl: null,
    ...overrides,
  };
}

describe('nominalFundingTime', () => {
  it('rounds fundingTime to the nearest minute', () => {
    expect(nominalFundingTime(H(8) + 3)).toBe(H(8));
    expect(nominalFundingTime(H(8) - 29_000)).toBe(H(8));
  });

  it('throws RangeError for non-finite inputs', () => {
    expect(() => nominalFundingTime(Number.NaN)).toThrow(RangeError);
    expect(() => nominalFundingTime(Number.POSITIVE_INFINITY)).toThrow(RangeError);
    expect(() => nominalFundingTime(Number.NEGATIVE_INFINITY)).toThrow(RangeError);
  });
});

describe('settlementsOwed', () => {
  it('identifies owed settlements for open and closed positions correctly', () => {
    const openPos = makePosition({
      entryT: H(0) + 75_000,
      status: 'open',
      exitT: null,
    });
    const rows: FundingRow[] = [
      { fundingTime: H(0) + 2, rate: 0.0001, markPrice: 100 },
      { fundingTime: H(8) + 5, rate: 0.0001, markPrice: 100 },
      { fundingTime: H(16) + 1, rate: 0.0001, markPrice: 100 },
    ];
    const now = H(12);

    const owed = settlementsOwed(openPos, rows, now);
    expect(owed).toHaveLength(1);
    expect(owed[0].fundingTime).toBe(H(8) + 5);

    const enteredAtEight = makePosition({
      entryT: H(8),
      status: 'open',
      exitT: null,
    });
    expect(settlementsOwed(enteredAtEight, rows, now)).toHaveLength(0);

    const closedPosAfterSixteen = makePosition({
      entryT: H(0),
      status: 'closed',
      exitT: H(16) + 1000,
    });
    const owedClosed1 = settlementsOwed(closedPosAfterSixteen, rows, H(17));
    expect(owedClosed1.map((r) => r.fundingTime)).toEqual([H(8) + 5, H(16) + 1]);

    const closedPosBeforeSixteen = makePosition({
      entryT: H(0),
      status: 'closed',
      exitT: H(16) - 1,
    });
    const owedClosed2 = settlementsOwed(closedPosBeforeSixteen, rows, H(17));
    expect(owedClosed2.map((r) => r.fundingTime)).toEqual([H(8) + 5]);

    const rowsWithNan: FundingRow[] = [
      { fundingTime: H(8) + 5, rate: Number.NaN, markPrice: 100 },
      { fundingTime: Number.NaN, rate: 0.0001, markPrice: 100 },
    ];
    expect(settlementsOwed(openPos, rowsWithNan, now)).toHaveLength(0);
  });

  it('closed position whose exitT equals a settlement nominal time exactly owes that settlement', () => {
    const closedPos = makePosition({
      entryT: H(0),
      status: 'closed',
      exitT: H(8),
    });
    const rows: FundingRow[] = [
      { fundingTime: H(8) + 10, rate: 0.0001, markPrice: 100 },
    ];
    const owed = settlementsOwed(closedPos, rows, H(10));
    expect(owed).toHaveLength(1);
    expect(owed[0].fundingTime).toBe(H(8) + 10);
  });

  it('closed position with exitT: null owes nothing', () => {
    const brokenPos = makePosition({
      entryT: H(0),
      status: 'closed',
      exitT: null,
    });
    const rows: FundingRow[] = [
      { fundingTime: H(8), rate: 0.0001, markPrice: 100 },
    ];
    const owed = settlementsOwed(brokenPos, rows, H(10));
    expect(owed).toHaveLength(0);
  });
});

describe('accrueFunding', () => {
  it('charges open long position across two rows and reconciles stored funding', async () => {
    const store = new FakeFundingStore();
    const rows: FundingRow[] = [
      { fundingTime: H(8), rate: 0.0001, markPrice: 100 },
      { fundingTime: H(16), rate: -0.0002, markPrice: 110 },
    ];
    const pos = makePosition({
      side: 'long',
      qty: 2,
      entryT: H(0) + 75_000,
      funding: 0,
    });
    const deps: FundingDeps = {
      store,
      fetchFunding: async () => rows,
      sleep: async () => {},
      engineVersion: 1,
    };

    const result = await accrueFunding(
      {
        positions: [pos],
        marks: new Map(),
        now: H(17),
      },
      deps
    );

    expect(result).toEqual({
      charged: 2,
      reconciled: 1,
      skippedNoMark: 0,
      errors: [],
    });

    const fundingRecords = Array.from(store.fundingRows.values());
    expect(fundingRecords).toHaveLength(2);
    expect(fundingRecords[0].amount).toBeCloseTo(0.02, 9);
    expect(fundingRecords[0].markSource).toBe('venue');
    expect(fundingRecords[1].amount).toBeCloseTo(-0.044, 9);
    expect(fundingRecords[1].markSource).toBe('venue');

    expect(store.auditRows).toHaveLength(2);
    expect(store.auditRows[0].kind).toBe('funding');
    expect(store.auditRows[0].caller).toBe('engine');
    expect(store.auditRows[0].detail.late).toBe(false);
    expect(store.auditRows[1].detail.late).toBe(false);

    expect(store.openUpdates).toHaveLength(1);
    expect(store.openUpdates[0].positionId).toBe('pos-1');
    expect(store.openUpdates[0].patch.funding).toBeCloseTo(-0.024, 9);

    // Second pass with the updated position funding
    const secondPassPos = { ...pos, funding: -0.024 };
    const secondResult = await accrueFunding(
      {
        positions: [secondPassPos],
        marks: new Map(),
        now: H(17),
      },
      deps
    );

    expect(secondResult).toEqual({
      charged: 0,
      reconciled: 0,
      skippedNoMark: 0,
      errors: [],
    });
    expect(store.auditRows).toHaveLength(2);
  });

  it('charges short positions with opposite signs', async () => {
    const store = new FakeFundingStore();
    const rows: FundingRow[] = [
      { fundingTime: H(8), rate: 0.0001, markPrice: 100 },
      { fundingTime: H(16), rate: -0.0002, markPrice: 110 },
    ];
    const pos = makePosition({
      side: 'short',
      qty: 2,
      entryT: H(0) + 75_000,
      funding: 0,
    });
    const deps: FundingDeps = {
      store,
      fetchFunding: async () => rows,
      sleep: async () => {},
      engineVersion: 1,
    };

    await accrueFunding(
      {
        positions: [pos],
        marks: new Map(),
        now: H(17),
      },
      deps
    );

    const fundingRecords = Array.from(store.fundingRows.values());
    expect(fundingRecords).toHaveLength(2);
    expect(fundingRecords[0].amount).toBeCloseTo(-0.02, 9);
    expect(fundingRecords[1].amount).toBeCloseTo(0.044, 9);
  });

  it('performs crash repair by reconciling stored funding even when no new settlement is charged', async () => {
    const store = new FakeFundingStore();
    store.fundingRows.set('pos-1:' + H(8), {
      positionId: 'pos-1',
      book: 'p1a',
      symbol: 'BTCUSDT',
      fundingTime: H(8),
      rate: 0.0001,
      markPrice: 100,
      markSource: 'venue',
      side: 'long',
      qty: 2,
      amount: 0.02,
      recordedAt: H(8),
    });

    const rows: FundingRow[] = [
      { fundingTime: H(8), rate: 0.0001, markPrice: 100 },
    ];
    const pos = makePosition({
      side: 'long',
      qty: 2,
      entryT: H(0) + 75_000,
      funding: 0,
    });
    const deps: FundingDeps = {
      store,
      fetchFunding: async () => rows,
      sleep: async () => {},
      engineVersion: 1,
    };

    const result = await accrueFunding(
      {
        positions: [pos],
        marks: new Map(),
        now: H(9),
      },
      deps
    );

    expect(result.charged).toBe(0);
    expect(result.reconciled).toBe(1);
    expect(store.openUpdates).toHaveLength(1);
    expect(store.openUpdates[0].patch.funding).toBeCloseTo(0.02, 9);
  });

  it('handles closed position late funding and calls applyLateFunding', async () => {
    const store = new FakeFundingStore();
    store.fundingRows.set('pos-1:' + H(8), {
      positionId: 'pos-1',
      book: 'p1a',
      symbol: 'BTCUSDT',
      fundingTime: H(8),
      rate: 0.0001,
      markPrice: 100,
      markSource: 'venue',
      side: 'long',
      qty: 2,
      amount: 0.02,
      recordedAt: H(8),
    });

    const pos = makePosition({
      side: 'long',
      qty: 2,
      entryT: H(0),
      status: 'closed',
      exitT: H(16) + 1000,
      funding: 0.02,
    });
    store.storedFunding.set(pos.positionId, 0.02);

    const rows: FundingRow[] = [
      { fundingTime: H(8), rate: 0.0001, markPrice: 100 },
      { fundingTime: H(16), rate: 0.0001, markPrice: 110 },
    ];

    const deps: FundingDeps = {
      store,
      fetchFunding: async () => rows,
      sleep: async () => {},
      engineVersion: 1,
    };

    const result = await accrueFunding(
      {
        positions: [pos],
        marks: new Map(),
        now: H(17),
      },
      deps
    );

    expect(result.charged).toBe(1);
    expect(result.reconciled).toBe(1);
    const newFunding = store.fundingRows.get('pos-1:' + H(16));
    expect(newFunding).toBeDefined();
    expect(newFunding?.amount).toBeCloseTo(0.022, 9);

    expect(store.auditRows).toHaveLength(1);
    expect(store.auditRows[0].detail.late).toBe(true);

    expect(store.lateFunding).toHaveLength(1);
    expect(store.lateFunding[0].positionId).toBe('pos-1');
    expect(store.lateFunding[0].amount).toBeCloseTo(0.022, 9);
    expect(store.lateFunding[0].expectedFunding).toBe(0.02);
  });

  it('falls back to feed_mid when markPrice is NaN or skips when no mark is available', async () => {
    const store = new FakeFundingStore();
    const pos = makePosition({
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryT: H(0),
    });
    const rows: FundingRow[] = [
      { fundingTime: H(8), rate: 0.0001, markPrice: Number.NaN },
    ];
    const deps: FundingDeps = {
      store,
      fetchFunding: async () => rows,
      sleep: async () => {},
      engineVersion: 1,
    };

    // Pass 1: no mark in marks map
    const res1 = await accrueFunding(
      {
        positions: [pos],
        marks: new Map(),
        now: H(9),
      },
      deps
    );
    expect(res1.skippedNoMark).toBe(1);
    expect(res1.charged).toBe(0);
    expect(store.fundingRows.size).toBe(0);

    // Pass 2: mark available in marks map
    const res2 = await accrueFunding(
      {
        positions: [pos],
        marks: new Map([['BTCUSDT', 105]]),
        now: H(9),
      },
      deps
    );
    expect(res2.skippedNoMark).toBe(0);
    expect(res2.charged).toBe(1);
    const row = store.fundingRows.get('pos-1:' + H(8));
    expect(row?.markPrice).toBe(105);
    expect(row?.markSource).toBe('feed_mid');
    expect(row?.amount).toBeCloseTo(1 * 105 * 0.0001, 9);
  });

  it('groups multiple symbols, calculates earliest entryT, and applies sleep pacing', async () => {
    const store = new FakeFundingStore();
    const posBtc1 = makePosition({
      positionId: 'btc-1',
      symbol: 'BTCUSDT',
      entryT: H(2),
    });
    const posBtc2 = makePosition({
      positionId: 'btc-2',
      symbol: 'BTCUSDT',
      entryT: H(1),
    });
    const posEth = makePosition({
      positionId: 'eth-1',
      symbol: 'ETHUSDT',
      entryT: H(3),
    });

    const fetchCalls: Array<{ symbol: string; startTime: number; endTime: number }> = [];
    const sleepCalls: number[] = [];

    const deps: FundingDeps = {
      store,
      fetchFunding: async (symbol, startTime, endTime) => {
        fetchCalls.push({ symbol, startTime, endTime });
        return [];
      },
      sleep: async (ms) => {
        sleepCalls.push(ms);
      },
      engineVersion: 1,
    };

    await accrueFunding(
      {
        positions: [posBtc1, posBtc2, posEth],
        marks: new Map(),
        now: H(10),
        paceMs: 250,
      },
      deps
    );

    expect(fetchCalls).toHaveLength(2);
    expect(fetchCalls[0]).toEqual({ symbol: 'BTCUSDT', startTime: H(1), endTime: H(10) });
    expect(fetchCalls[1]).toEqual({ symbol: 'ETHUSDT', startTime: H(3), endTime: H(10) });
    expect(sleepCalls).toEqual([250]);

    // With paceMs: 0, sleep should never be called
    sleepCalls.length = 0;
    await accrueFunding(
      {
        positions: [posBtc1, posEth],
        marks: new Map(),
        now: H(10),
        paceMs: 0,
      },
      deps
    );
    expect(sleepCalls).toHaveLength(0);
  });

  it('continues to next symbol when fetchFunding rejects', async () => {
    const store = new FakeFundingStore();
    const posBtc = makePosition({
      positionId: 'btc-1',
      symbol: 'BTCUSDT',
      entryT: H(0),
    });
    const posEth = makePosition({
      positionId: 'eth-1',
      symbol: 'ETHUSDT',
      entryT: H(0),
    });

    const deps: FundingDeps = {
      store,
      fetchFunding: async (symbol) => {
        if (symbol === 'BTCUSDT') {
          throw new Error('fetch error for BTCUSDT');
        }
        return [{ fundingTime: H(8), rate: 0.0001, markPrice: 100 }];
      },
      sleep: async () => {},
      engineVersion: 1,
    };

    const result = await accrueFunding(
      {
        positions: [posBtc, posEth],
        marks: new Map(),
        now: H(9),
      },
      deps
    );

    expect(result.errors).toEqual([
      { symbol: 'BTCUSDT', message: 'fetch error for BTCUSDT' },
    ]);
    expect(result.charged).toBe(1);
    expect(store.fundingRows.has('eth-1:' + H(8))).toBe(true);
  });

  it('records error when store throws for one position and continues with the next position', async () => {
    const store = new FakeFundingStore();
    store.throwOnInsertPositionId = 'pos-1';

    const pos1 = makePosition({
      positionId: 'pos-1',
      symbol: 'BTCUSDT',
      entryT: H(0),
    });
    const pos2 = makePosition({
      positionId: 'pos-2',
      symbol: 'BTCUSDT',
      entryT: H(0),
    });

    const deps: FundingDeps = {
      store,
      fetchFunding: async () => [
        { fundingTime: H(8), rate: 0.0001, markPrice: 100 },
      ],
      sleep: async () => {},
      engineVersion: 1,
    };

    const result = await accrueFunding(
      {
        positions: [pos1, pos2],
        marks: new Map(),
        now: H(9),
      },
      deps
    );

    expect(result.errors).toHaveLength(1);
    expect(result.errors[0].symbol).toBe('BTCUSDT');
    expect(result.errors[0].message).toContain('store insert error for pos-1');
    expect(result.charged).toBe(1);
    expect(store.fundingRows.has('pos-2:' + H(8))).toBe(true);
  });

  it('skips sumFunding when a position has no owed settlement and funding is 0', async () => {
    const store = new FakeFundingStore();
    const pos = makePosition({
      positionId: 'pos-clean',
      entryT: H(10),
      funding: 0,
    });

    const deps: FundingDeps = {
      store,
      fetchFunding: async () => [
        { fundingTime: H(8), rate: 0.0001, markPrice: 100 },
      ],
      sleep: async () => {},
      engineVersion: 1,
    };

    await accrueFunding(
      {
        positions: [pos],
        marks: new Map(),
        now: H(9),
      },
      deps
    );

    expect(store.sumFundingCalls).toHaveLength(0);
  });

  it('keys funding rows and audit rows by nominal settlement time, deduplicating multiple venue rows for one settlement', async () => {
    const store = new FakeFundingStore();
    const rows: FundingRow[] = [
      { fundingTime: H(8) + 1, rate: 0.0001, markPrice: 100 },
      { fundingTime: H(8) + 3, rate: 0.0001, markPrice: 100 },
    ];
    const pos = makePosition({
      side: 'long',
      qty: 2,
      entryT: H(0),
      funding: 0,
    });
    const deps: FundingDeps = {
      store,
      fetchFunding: async () => rows,
      sleep: async () => {},
      engineVersion: 1,
    };

    const result = await accrueFunding(
      {
        positions: [pos],
        marks: new Map(),
        now: H(9),
      },
      deps
    );

    expect(result.charged).toBe(1);
    expect(result.reconciled).toBe(1);
    expect(store.fundingRows.size).toBe(1);
    const row = store.fundingRows.get('pos-1:' + H(8));
    expect(row).toBeDefined();
    expect(row?.fundingTime).toBe(H(8));
    expect(store.auditRows).toHaveLength(1);
    expect(store.auditRows[0].detail.fundingTime).toBe(H(8));
  });

  it('deduplicates positions list by positionId so closed position passed twice is reconciled once', async () => {
    const store = new FakeFundingStore();
    const closedPos = makePosition({
      positionId: 'pos-dup',
      side: 'long',
      qty: 2,
      entryT: H(0),
      status: 'closed',
      exitT: H(16) + 1000,
      funding: 0,
    });
    store.storedFunding.set('pos-dup', 0);

    const rows: FundingRow[] = [
      { fundingTime: H(8), rate: 0.0001, markPrice: 100 },
    ];
    const deps: FundingDeps = {
      store,
      fetchFunding: async () => rows,
      sleep: async () => {},
      engineVersion: 1,
    };

    const result = await accrueFunding(
      {
        positions: [closedPos, closedPos],
        marks: new Map(),
        now: H(17),
      },
      deps
    );

    expect(result.charged).toBe(1);
    expect(result.reconciled).toBe(1);
    expect(store.lateFunding).toHaveLength(1);
    expect(store.lateFunding[0].positionId).toBe('pos-dup');
    expect(store.storedFunding.get('pos-dup')).toBeCloseTo(0.02, 9);
    const sum = await store.sumFunding('pos-dup');
    expect(store.storedFunding.get('pos-dup')).toBe(sum);
  });

  it('applyLateFunding passes expected funding and fake returns false if stored funding differs', async () => {
    const store = new FakeFundingStore();
    const closedPos = makePosition({
      positionId: 'pos-stale',
      side: 'long',
      qty: 2,
      entryT: H(0),
      status: 'closed',
      exitT: H(16) + 1000,
      funding: 0.02,
    });
    store.storedFunding.set('pos-stale', 0.05);

    const rows: FundingRow[] = [
      { fundingTime: H(8), rate: 0.0001, markPrice: 100 },
      { fundingTime: H(16), rate: 0.0001, markPrice: 110 },
    ];
    const deps: FundingDeps = {
      store,
      fetchFunding: async () => rows,
      sleep: async () => {},
      engineVersion: 1,
    };

    const result = await accrueFunding(
      {
        positions: [closedPos],
        marks: new Map(),
        now: H(17),
      },
      deps
    );

    expect(store.lateFunding).toHaveLength(1);
    expect(store.lateFunding[0].expectedFunding).toBe(0.02);
    expect(result.reconciled).toBe(0);
    expect(store.storedFunding.get('pos-stale')).toBe(0.05);
  });

  it('reconciles open position with NO owed settlement when stored funding differs from sum of rows', async () => {
    const store = new FakeFundingStore();
    const openPos = makePosition({
      positionId: 'pos-no-owed',
      entryT: H(10),
      status: 'open',
      funding: 0.05,
    });
    const rows: FundingRow[] = [
      { fundingTime: H(8), rate: 0.0001, markPrice: 100 },
    ];
    const deps: FundingDeps = {
      store,
      fetchFunding: async () => rows,
      sleep: async () => {},
      engineVersion: 1,
    };

    const result = await accrueFunding(
      {
        positions: [openPos],
        marks: new Map(),
        now: H(11),
      },
      deps
    );

    expect(result.charged).toBe(0);
    expect(result.reconciled).toBe(1);
    expect(store.openUpdates).toHaveLength(1);
    expect(store.openUpdates[0].positionId).toBe('pos-no-owed');
    expect(store.openUpdates[0].patch.funding).toBe(0);
  });

  it('open position reconcile writes exactly sum of funding rows, not sum plus stored value', async () => {
    const store = new FakeFundingStore();
    store.fundingRows.set('pos-sum:' + H(8), {
      positionId: 'pos-sum',
      book: 'p1a',
      symbol: 'BTCUSDT',
      fundingTime: H(8),
      rate: 0.0001,
      markPrice: 100,
      markSource: 'venue',
      side: 'long',
      qty: 1,
      amount: 0.07,
      recordedAt: H(8),
    });

    const openPos = makePosition({
      positionId: 'pos-sum',
      entryT: H(10),
      status: 'open',
      funding: 0.05,
    });
    const deps: FundingDeps = {
      store,
      fetchFunding: async () => [],
      sleep: async () => {},
      engineVersion: 1,
    };

    const result = await accrueFunding(
      {
        positions: [openPos],
        marks: new Map(),
        now: H(11),
      },
      deps
    );

    expect(result.reconciled).toBe(1);
    expect(store.openUpdates).toHaveLength(1);
    expect(store.openUpdates[0].patch.funding).toBe(0.07);
  });

  it('uses valid venue markPrice even when marks has a different mid for the symbol', async () => {
    const store = new FakeFundingStore();
    const pos = makePosition({
      positionId: 'pos-mark',
      symbol: 'BTCUSDT',
      side: 'long',
      qty: 1,
      entryT: H(0),
      funding: 0,
    });
    const rows: FundingRow[] = [
      { fundingTime: H(8), rate: 0.0001, markPrice: 100 },
    ];
    const deps: FundingDeps = {
      store,
      fetchFunding: async () => rows,
      sleep: async () => {},
      engineVersion: 1,
    };

    const result = await accrueFunding(
      {
        positions: [pos],
        marks: new Map([['BTCUSDT', 200]]),
        now: H(9),
      },
      deps
    );

    expect(result.charged).toBe(1);
    const row = store.fundingRows.get('pos-mark:' + H(8));
    expect(row?.markPrice).toBe(100);
    expect(row?.markSource).toBe('venue');
  });

  it('throws RangeError for invalid now and paceMs inputs', async () => {
    const store = new FakeFundingStore();
    const deps: FundingDeps = {
      store,
      fetchFunding: async () => [],
      sleep: async () => {},
      engineVersion: 1,
    };

    await expect(
      accrueFunding(
        {
          positions: [],
          marks: new Map(),
          now: Number.NaN,
        },
        deps
      )
    ).rejects.toThrow(RangeError);

    await expect(
      accrueFunding(
        {
          positions: [],
          marks: new Map(),
          now: H(1),
          paceMs: -1,
        },
        deps
      )
    ).rejects.toThrow(RangeError);

    await expect(
      accrueFunding(
        {
          positions: [],
          marks: new Map(),
          now: H(1),
          paceMs: Number.NaN,
        },
        deps
      )
    ).rejects.toThrow(RangeError);
  });
});
