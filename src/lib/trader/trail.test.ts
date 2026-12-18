// @vitest-environment node
import { describe, expect, it } from 'vitest';
import type { MarkQuote } from './engine-account';
import { assertTrailPlan, initialTrail, trailStops, type TrailPlan, type TrailWatch } from './trail';

function fakeQuote(bid: number, ask: number, t = 1_000_000): MarkQuote {
  return { bid, ask, t };
}

describe('trail', () => {
  it('1. initialTrail: the unit is the entry stop distance over its units, and the best price starts at the fill', () => {
    const res1 = initialTrail({ fillPrice: 100, stopPrice: 102, stopUnits: 2 });
    expect(res1).toEqual({ unit: 1, best: 100 });

    const res2 = initialTrail({ fillPrice: 58525.2, stopPrice: 59664.4, stopUnits: 2 });
    expect(Math.abs(res2.unit - 569.6)).toBeLessThan(1e-9);
    expect(res2.best).toBe(58525.2);

    expect(() => initialTrail({ fillPrice: 100, stopPrice: 100, stopUnits: 2 })).toThrow(RangeError);
    expect(() => initialTrail({ fillPrice: -100, stopPrice: 102, stopUnits: 2 })).toThrow(RangeError);
    expect(() => initialTrail({ fillPrice: 100, stopPrice: -102, stopUnits: 2 })).toThrow(RangeError);
    expect(() => initialTrail({ fillPrice: 100, stopPrice: 102, stopUnits: -2 })).toThrow(RangeError);
    expect(() => initialTrail({ fillPrice: NaN, stopPrice: 102, stopUnits: 2 })).toThrow(RangeError);
    expect(() => initialTrail({ fillPrice: 100, stopPrice: NaN, stopUnits: 2 })).toThrow(RangeError);
    expect(() => initialTrail({ fillPrice: 100, stopPrice: 102, stopUnits: NaN })).toThrow(RangeError);
  });

  it('2. a short: nothing moves until the ask is 2 units below the entry, then the stop sits at the entry price', () => {
    const plan: TrailPlan = { activateUnits: 2, distanceUnits: 2 };
    const now = 1_000_000;
    const maxMarkAgeMs = 10_000;

    let pos: TrailWatch = {
      positionId: 'pos-1',
      symbol: 'BTCUSDT',
      side: 'short',
      entryPrice: 100,
      stopPrice: 102,
      trail: { unit: 1, best: 100 },
      exitPending: false,
    };

    // Ask 99: one move with best: 99, stopPrice: 102, stopMoved: false, active: false
    const moves1 = trailStops({
      open: [pos],
      plan,
      quote: () => fakeQuote(98.5, 99, now),
      tickOf: () => 0.01,
      now,
      maxMarkAgeMs,
    });
    expect(moves1).toHaveLength(1);
    expect(moves1[0]).toEqual({
      positionId: 'pos-1',
      symbol: 'BTCUSDT',
      side: 'short',
      best: 99,
      stopPrice: 102,
      stopMoved: false,
      active: false,
      quoteT: now,
    });

    pos = {
      ...pos,
      trail: { ...pos.trail, best: moves1[0].best },
      stopPrice: moves1[0].stopPrice,
    };

    // Ask 98.01: best: 98.01, stop 102, not active
    const moves2 = trailStops({
      open: [pos],
      plan,
      quote: () => fakeQuote(97.5, 98.01, now),
      tickOf: () => 0.01,
      now,
      maxMarkAgeMs,
    });
    expect(moves2).toHaveLength(1);
    expect(moves2[0]).toEqual({
      positionId: 'pos-1',
      symbol: 'BTCUSDT',
      side: 'short',
      best: 98.01,
      stopPrice: 102,
      stopMoved: false,
      active: false,
      quoteT: now,
    });

    pos = {
      ...pos,
      trail: { ...pos.trail, best: moves2[0].best },
      stopPrice: moves2[0].stopPrice,
    };

    // Ask 98: best: 98, stopPrice: 100, stopMoved: true, active: true
    const moves3 = trailStops({
      open: [pos],
      plan,
      quote: () => fakeQuote(97.5, 98, now),
      tickOf: () => 0.01,
      now,
      maxMarkAgeMs,
    });
    expect(moves3).toHaveLength(1);
    expect(moves3[0]).toEqual({
      positionId: 'pos-1',
      symbol: 'BTCUSDT',
      side: 'short',
      best: 98,
      stopPrice: 100,
      stopMoved: true,
      active: true,
      quoteT: now,
    });
  });

  it('3. a short: from there the stop follows the lowest ask 2 units behind, and at 4 units in favour it locks in 2 units', () => {
    const plan: TrailPlan = { activateUnits: 2, distanceUnits: 2 };
    const now = 1_000_000;
    const maxMarkAgeMs = 10_000;

    let pos: TrailWatch = {
      positionId: 'pos-1',
      symbol: 'BTCUSDT',
      side: 'short',
      entryPrice: 100,
      stopPrice: 100,
      trail: { unit: 1, best: 98 },
      exitPending: false,
    };

    // Ask 97 gives stop 99
    const moves1 = trailStops({
      open: [pos],
      plan,
      quote: () => fakeQuote(96.5, 97, now),
      tickOf: () => 0.01,
      now,
      maxMarkAgeMs,
    });
    expect(moves1).toHaveLength(1);
    expect(moves1[0]).toEqual({
      positionId: 'pos-1',
      symbol: 'BTCUSDT',
      side: 'short',
      best: 97,
      stopPrice: 99,
      stopMoved: true,
      active: true,
      quoteT: now,
    });

    pos = {
      ...pos,
      trail: { ...pos.trail, best: moves1[0].best },
      stopPrice: moves1[0].stopPrice,
    };

    // Ask 96 gives stop 98 (entry 100: 2 units of profit locked)
    const moves2 = trailStops({
      open: [pos],
      plan,
      quote: () => fakeQuote(95.5, 96, now),
      tickOf: () => 0.01,
      now,
      maxMarkAgeMs,
    });
    expect(moves2).toHaveLength(1);
    expect(moves2[0]).toEqual({
      positionId: 'pos-1',
      symbol: 'BTCUSDT',
      side: 'short',
      best: 96,
      stopPrice: 98,
      stopMoved: true,
      active: true,
      quoteT: now,
    });
  });

  it('4. the stop is never loosened: a worse quote changes nothing, and a stored stop tighter than the trail is kept', () => {
    const plan: TrailPlan = { activateUnits: 2, distanceUnits: 2 };
    const now = 1_000_000;
    const maxMarkAgeMs = 10_000;

    const pos1: TrailWatch = {
      positionId: 'pos-1',
      symbol: 'BTCUSDT',
      side: 'short',
      entryPrice: 100,
      stopPrice: 98,
      trail: { unit: 1, best: 96 },
      exitPending: false,
    };

    // Ask 97.5: NO move at all (an empty list)
    const moves1 = trailStops({
      open: [pos1],
      plan,
      quote: () => fakeQuote(97, 97.5, now),
      tickOf: () => 0.01,
      now,
      maxMarkAgeMs,
    });
    expect(moves1).toEqual([]);

    // Best 96 and a stored stop of 97.2 (tighter than the trail 98), ask 95.9
    const pos2: TrailWatch = {
      positionId: 'pos-2',
      symbol: 'BTCUSDT',
      side: 'short',
      entryPrice: 100,
      stopPrice: 97.2,
      trail: { unit: 1, best: 96 },
      exitPending: false,
    };

    // Candidate is 95.9 + 2 = 97.9, min(97.2, 97.9) = 97.2, so best moves to 95.9, stop stays 97.2, stopMoved: false
    const moves2 = trailStops({
      open: [pos2],
      plan,
      quote: () => fakeQuote(95, 95.9, now),
      tickOf: () => 0.01,
      now,
      maxMarkAgeMs,
    });
    expect(moves2).toHaveLength(1);
    expect(moves2[0]).toEqual({
      positionId: 'pos-2',
      symbol: 'BTCUSDT',
      side: 'short',
      best: 95.9,
      stopPrice: 97.2,
      stopMoved: false,
      active: true,
      quoteT: now,
    });
  });

  it('5. a long is the mirror, on the BID', () => {
    const plan: TrailPlan = { activateUnits: 2, distanceUnits: 2 };
    const now = 1_000_000;
    const maxMarkAgeMs = 10_000;

    let pos: TrailWatch = {
      positionId: 'pos-long',
      symbol: 'BTCUSDT',
      side: 'long',
      entryPrice: 100,
      stopPrice: 98,
      trail: { unit: 1, best: 100 },
      exitPending: false,
    };

    // Bid 101.99 not active
    const moves1 = trailStops({
      open: [pos],
      plan,
      quote: () => fakeQuote(101.99, 102.5, now),
      tickOf: () => 0.01,
      now,
      maxMarkAgeMs,
    });
    expect(moves1).toHaveLength(1);
    expect(moves1[0]).toEqual({
      positionId: 'pos-long',
      symbol: 'BTCUSDT',
      side: 'long',
      best: 101.99,
      stopPrice: 98,
      stopMoved: false,
      active: false,
      quoteT: now,
    });

    pos = {
      ...pos,
      trail: { ...pos.trail, best: moves1[0].best },
      stopPrice: moves1[0].stopPrice,
    };

    // Bid 102: stop 100. The ASK is never used for a long (wild ask given)
    const moves2 = trailStops({
      open: [pos],
      plan,
      quote: () => fakeQuote(102, 999999, now),
      tickOf: () => 0.01,
      now,
      maxMarkAgeMs,
    });
    expect(moves2).toHaveLength(1);
    expect(moves2[0]).toEqual({
      positionId: 'pos-long',
      symbol: 'BTCUSDT',
      side: 'long',
      best: 102,
      stopPrice: 100,
      stopMoved: true,
      active: true,
      quoteT: now,
    });

    pos = {
      ...pos,
      trail: { ...pos.trail, best: moves2[0].best },
      stopPrice: moves2[0].stopPrice,
    };

    // Bid 104: stop 102
    const moves3 = trailStops({
      open: [pos],
      plan,
      quote: () => fakeQuote(104, NaN, now),
      tickOf: () => 0.01,
      now,
      maxMarkAgeMs,
    });
    expect(moves3).toHaveLength(1);
    expect(moves3[0]).toEqual({
      positionId: 'pos-long',
      symbol: 'BTCUSDT',
      side: 'long',
      best: 104,
      stopPrice: 102,
      stopMoved: true,
      active: true,
      quoteT: now,
    });

    pos = {
      ...pos,
      trail: { ...pos.trail, best: moves3[0].best },
      stopPrice: moves3[0].stopPrice,
    };

    // Then bid 103: no move
    const moves4 = trailStops({
      open: [pos],
      plan,
      quote: () => fakeQuote(103, 103.5, now),
      tickOf: () => 0.01,
      now,
      maxMarkAgeMs,
    });
    expect(moves4).toEqual([]);
  });

  it('6. the stop is put on the tick', () => {
    const plan: TrailPlan = { activateUnits: 2, distanceUnits: 2 };
    const now = 1_000_000;
    const maxMarkAgeMs = 10_000;

    // Unit 0.7, tick 0.5, a short with entry 100 and best ask 98.6:
    // candidate is 98.6 + 2 * 0.7 = 100.0, rounded to 0.5 is 100.0
    const shortPos: TrailWatch = {
      positionId: 'pos-short',
      symbol: 'BTCUSDT',
      side: 'short',
      entryPrice: 100,
      stopPrice: 101.4,
      trail: { unit: 0.7, best: 100 },
      exitPending: false,
    };

    const shortMoves = trailStops({
      open: [shortPos],
      plan,
      quote: () => fakeQuote(98, 98.6, now),
      tickOf: () => 0.5,
      now,
      maxMarkAgeMs,
    });
    expect(shortMoves).toHaveLength(1);
    expect(shortMoves[0].stopPrice).toBe(100);
    expect(shortMoves[0].best).toBe(98.6);
    expect(shortMoves[0].stopMoved).toBe(true);

    // Another short candidate: ask 97.9, 97.9 + 1.4 = 99.3, roundPrice(99.3, 0.5) = 99.5
    const shortMoves2 = trailStops({
      open: [{ ...shortPos, trail: { unit: 0.7, best: 98.6 }, stopPrice: 100 }],
      plan,
      quote: () => fakeQuote(97, 97.9, now),
      tickOf: () => 0.5,
      now,
      maxMarkAgeMs,
    });
    expect(shortMoves2).toHaveLength(1);
    expect(shortMoves2[0].stopPrice).toBe(99.5);
    expect(shortMoves2[0].best).toBe(97.9);

    // Long mirrored: entry 100, unit 0.7, tick 0.5, best bid 101.4
    // candidate 101.4 - 1.4 = 100.0, roundPrice(100.0, 0.5) = 100.0
    const longPos: TrailWatch = {
      positionId: 'pos-long',
      symbol: 'BTCUSDT',
      side: 'long',
      entryPrice: 100,
      stopPrice: 98.6,
      trail: { unit: 0.7, best: 100 },
      exitPending: false,
    };

    const longMoves = trailStops({
      open: [longPos],
      plan,
      quote: () => fakeQuote(101.4, 102, now),
      tickOf: () => 0.5,
      now,
      maxMarkAgeMs,
    });
    expect(longMoves).toHaveLength(1);
    expect(longMoves[0].stopPrice).toBe(100);
    expect(longMoves[0].best).toBe(101.4);
    expect(longMoves[0].stopMoved).toBe(true);

    // Long candidate: bid 102.1, 102.1 - 1.4 = 100.7, roundPrice(100.7, 0.5) = 100.5
    const longMoves2 = trailStops({
      open: [{ ...longPos, trail: { unit: 0.7, best: 101.4 }, stopPrice: 100 }],
      plan,
      quote: () => fakeQuote(102.1, 103, now),
      tickOf: () => 0.5,
      now,
      maxMarkAgeMs,
    });
    expect(longMoves2).toHaveLength(1);
    expect(longMoves2[0].stopPrice).toBe(100.5);
    expect(longMoves2[0].best).toBe(102.1);
  });

  it('7. a position is skipped when its exit is pending, its quote is missing, stale or from the future, or its tick is unknown', () => {
    const plan: TrailPlan = { activateUnits: 2, distanceUnits: 2 };
    const now = 1_000_000;
    const maxMarkAgeMs = 10_000;

    const basePos: TrailWatch = {
      positionId: 'pos-1',
      symbol: 'BTCUSDT',
      side: 'short',
      entryPrice: 100,
      stopPrice: 102,
      trail: { unit: 1, best: 100 },
      exitPending: false,
    };

    // Case 1: exit pending
    expect(
      trailStops({
        open: [{ ...basePos, exitPending: true }],
        plan,
        quote: () => fakeQuote(97, 98, now),
        tickOf: () => 0.01,
        now,
        maxMarkAgeMs,
      })
    ).toEqual([]);

    // Case 2: quote missing
    expect(
      trailStops({
        open: [basePos],
        plan,
        quote: () => null,
        tickOf: () => 0.01,
        now,
        maxMarkAgeMs,
      })
    ).toEqual([]);

    // Case 3: stale quote (now - t === maxMarkAgeMs + 1 ms)
    expect(
      trailStops({
        open: [basePos],
        plan,
        quote: () => fakeQuote(97, 98, now - maxMarkAgeMs - 1),
        tickOf: () => 0.01,
        now,
        maxMarkAgeMs,
      })
    ).toEqual([]);

    // Verify exact stale bound: now - t === maxMarkAgeMs still counts as fresh
    const freshAtExactBound = trailStops({
      open: [basePos],
      plan,
      quote: () => fakeQuote(97, 98, now - maxMarkAgeMs),
      tickOf: () => 0.01,
      now,
      maxMarkAgeMs,
    });
    expect(freshAtExactBound).toHaveLength(1);

    // Case 4: quote from future (t > now)
    expect(
      trailStops({
        open: [basePos],
        plan,
        quote: () => fakeQuote(97, 98, now + 1),
        tickOf: () => 0.01,
        now,
        maxMarkAgeMs,
      })
    ).toEqual([]);

    // Case 5: tick is unknown or invalid
    expect(
      trailStops({
        open: [basePos],
        plan,
        quote: () => fakeQuote(97, 98, now),
        tickOf: () => undefined,
        now,
        maxMarkAgeMs,
      })
    ).toEqual([]);

    expect(
      trailStops({
        open: [basePos],
        plan,
        quote: () => fakeQuote(97, 98, now),
        tickOf: () => 0,
        now,
        maxMarkAgeMs,
      })
    ).toEqual([]);
  });

  it('8. bad numbers move nothing', () => {
    const plan: TrailPlan = { activateUnits: 2, distanceUnits: 2 };
    const now = 1_000_000;
    const maxMarkAgeMs = 10_000;

    const testBadPos = (patch: Partial<TrailWatch>): void => {
      const pos: TrailWatch = {
        positionId: 'pos-bad',
        symbol: 'BTCUSDT',
        side: 'short',
        entryPrice: 100,
        stopPrice: 102,
        trail: { unit: 1, best: 100 },
        exitPending: false,
        ...patch,
      };
      const res = trailStops({
        open: [pos],
        plan,
        quote: () => fakeQuote(97, 98, now),
        tickOf: () => 0.01,
        now,
        maxMarkAgeMs,
      });
      expect(res).toEqual([]);
    };

    // unit of 0
    testBadPos({ trail: { unit: 0, best: 100 } });
    // NaN best
    testBadPos({ trail: { unit: 1, best: NaN } });
    // stop of 0
    testBadPos({ stopPrice: 0 });
    // entryPrice of 0 or NaN
    testBadPos({ entryPrice: 0 });
    testBadPos({ entryPrice: NaN });

    // Ask of NaN or 0 for a short
    const validPos: TrailWatch = {
      positionId: 'pos-1',
      symbol: 'BTCUSDT',
      side: 'short',
      entryPrice: 100,
      stopPrice: 102,
      trail: { unit: 1, best: 100 },
      exitPending: false,
    };

    expect(
      trailStops({
        open: [validPos],
        plan,
        quote: () => fakeQuote(97, NaN, now),
        tickOf: () => 0.01,
        now,
        maxMarkAgeMs,
      })
    ).toEqual([]);

    expect(
      trailStops({
        open: [validPos],
        plan,
        quote: () => fakeQuote(97, 0, now),
        tickOf: () => 0.01,
        now,
        maxMarkAgeMs,
      })
    ).toEqual([]);
  });

  it('9. several positions keep their order and only the changed ones are returned', () => {
    const plan: TrailPlan = { activateUnits: 2, distanceUnits: 2 };
    const now = 1_000_000;
    const maxMarkAgeMs = 10_000;

    const pos1: TrailWatch = {
      positionId: 'pos-1',
      symbol: 'BTCUSDT',
      side: 'short',
      entryPrice: 100,
      stopPrice: 102,
      trail: { unit: 1, best: 100 },
      exitPending: false,
    };
    const pos2: TrailWatch = {
      positionId: 'pos-2',
      symbol: 'ETHUSDT',
      side: 'short',
      entryPrice: 100,
      stopPrice: 98,
      trail: { unit: 1, best: 96 },
      exitPending: false,
    };
    const pos3: TrailWatch = {
      positionId: 'pos-3',
      symbol: 'SOLUSDT',
      side: 'long',
      entryPrice: 100,
      stopPrice: 98,
      trail: { unit: 1, best: 100 },
      exitPending: false,
    };

    const quoteMap: Record<string, MarkQuote> = {
      BTCUSDT: fakeQuote(97, 98, now), // moves best to 98 and stop to 100
      ETHUSDT: fakeQuote(97, 97.5, now), // ask 97.5 > best 96, stop 98 unchanged: no change
      SOLUSDT: fakeQuote(102, 103, now), // moves best to 102 and stop to 100
    };

    const moves = trailStops({
      open: [pos1, pos2, pos3],
      plan,
      quote: (sym) => quoteMap[sym] ?? null,
      tickOf: () => 0.01,
      now,
      maxMarkAgeMs,
    });

    expect(moves).toHaveLength(2);
    expect(moves[0].positionId).toBe('pos-1');
    expect(moves[1].positionId).toBe('pos-3');
  });

  it('10. activation is reached on the equal value, also through floating point', () => {
    const plan: TrailPlan = { activateUnits: 2, distanceUnits: 2 };
    const now = 1_000_000;
    const maxMarkAgeMs = 10_000;

    // Entry 0.3, unit 0.1, a short with ask 0.1 (0.3 - 0.1 is 0.19999999999999998 in float)
    const pos: TrailWatch = {
      positionId: 'pos-float',
      symbol: 'BTCUSDT',
      side: 'short',
      entryPrice: 0.3,
      stopPrice: 0.5,
      trail: { unit: 0.1, best: 0.3 },
      exitPending: false,
    };

    const moves = trailStops({
      open: [pos],
      plan,
      quote: () => fakeQuote(0.09, 0.1, now),
      tickOf: () => 0.001,
      now,
      maxMarkAgeMs,
    });

    expect(moves).toHaveLength(1);
    expect(moves[0].active).toBe(true);
    expect(moves[0].best).toBe(0.1);
    expect(moves[0].stopPrice).toBe(0.3);
    expect(moves[0].stopMoved).toBe(true);
  });

  it('11. the trail of an active position holds through a restart: best and stop given back in give the same answer', () => {
    const plan: TrailPlan = { activateUnits: 2, distanceUnits: 2 };
    const now = 1_000_000;
    const maxMarkAgeMs = 10_000;

    const initialPos: TrailWatch = {
      positionId: 'pos-1',
      symbol: 'BTCUSDT',
      side: 'short',
      entryPrice: 100,
      stopPrice: 102,
      trail: { unit: 1, best: 100 },
      exitPending: false,
    };

    const quoteFn = () => fakeQuote(97, 98, now);

    const moves1 = trailStops({
      open: [initialPos],
      plan,
      quote: quoteFn,
      tickOf: () => 0.01,
      now,
      maxMarkAgeMs,
    });
    expect(moves1).toHaveLength(1);
    expect(moves1[0].best).toBe(98);
    expect(moves1[0].stopPrice).toBe(100);

    const restartedPos: TrailWatch = {
      ...initialPos,
      trail: { unit: initialPos.trail.unit, best: moves1[0].best },
      stopPrice: moves1[0].stopPrice,
    };

    const moves2 = trailStops({
      open: [restartedPos],
      plan,
      quote: quoteFn,
      tickOf: () => 0.01,
      now,
      maxMarkAgeMs,
    });
    expect(moves2).toEqual([]);
  });

  it('12. assertTrailPlan refuses 0, a negative number, NaN and Infinity for either number', () => {
    const badValues = [0, -1, -0.001, NaN, Infinity, -Infinity];

    for (const bad of badValues) {
      expect(() => assertTrailPlan({ activateUnits: bad, distanceUnits: 2 })).toThrow(RangeError);
      expect(() => assertTrailPlan({ activateUnits: 2, distanceUnits: bad })).toThrow(RangeError);
    }

    expect(() => assertTrailPlan({ activateUnits: 2, distanceUnits: 2 })).not.toThrow();
  });

  // ---- Added by the reviewer. ----

  const call = (open: TrailWatch[], plan: TrailPlan, bid: number, ask: number) =>
    trailStops({ open, plan, quote: () => fakeQuote(bid, ask), tickOf: () => 0.01, now: 1_000_000, maxMarkAgeMs: 10_000 });
  const watch = (over: Partial<TrailWatch>): TrailWatch => ({
    positionId: 'p1',
    symbol: 'BNBUSDT',
    side: 'short',
    entryPrice: 100,
    stopPrice: 102,
    trail: { unit: 1, best: 100 },
    exitPending: false,
    ...over,
  });

  it('13. reviewer: a long whose stored stop is tighter than the trail keeps it', () => {
    const moves = call([watch({ side: 'long', stopPrice: 102.8, trail: { unit: 1, best: 104 } })], { activateUnits: 2, distanceUnits: 2 }, 104.1, 104.2);
    expect(moves).toEqual([{ positionId: 'p1', symbol: 'BNBUSDT', side: 'long', best: 104.1, stopPrice: 102.8, stopMoved: false, active: true, quoteT: 1_000_000 }]);
  });

  it('14. reviewer: the distance of the trail is its own number, not the activation number', () => {
    const plan: TrailPlan = { activateUnits: 2, distanceUnits: 1 };
    // A short 2 units in favour: the stop is ONE unit behind the best ask.
    expect(call([watch({})], plan, 97.9, 98)[0]).toMatchObject({ best: 98, stopPrice: 99, stopMoved: true, active: true });
    // A long 3 units in favour: one unit behind the best bid.
    expect(call([watch({ side: 'long', stopPrice: 98 })], plan, 103, 103.1)[0]).toMatchObject({ best: 103, stopPrice: 102, stopMoved: true, active: true });
  });

  it('15. reviewer: a best price on the WRONG side of the entry never activates the trail', () => {
    // A stored state that should not exist: the best ask of a short is above its entry.
    const moves = call([watch({ trail: { unit: 1, best: 105 } })], { activateUnits: 2, distanceUnits: 2 }, 104.8, 104.9);
    expect(moves).toEqual([{ positionId: 'p1', symbol: 'BNBUSDT', side: 'short', best: 104.9, stopPrice: 102, stopMoved: false, active: false, quoteT: 1_000_000 }]);
    const long = call([watch({ side: 'long', stopPrice: 98, trail: { unit: 1, best: 95 } })], { activateUnits: 2, distanceUnits: 2 }, 95.5, 95.6);
    expect(long[0]).toMatchObject({ best: 95.5, stopPrice: 98, stopMoved: false, active: false });
  });
});
