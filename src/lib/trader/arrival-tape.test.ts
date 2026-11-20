import { describe, expect, it } from 'vitest';
import {
  RECEIPT_TAPE_DEFAULTS,
  ReceiptTape,
  type Receipt,
} from './arrival-tape';

function r(recv: number, bid = 100, ask = 100.1, lag = 20): Receipt {
  return { bid, ask, recv, exch: recv - lag };
}

describe('ReceiptTape', () => {
  it('1. the first receipt at or after the arrival time is the arrival quote, also when later receipts exist, and one exactly at the arrival time counts', () => {
    const tape = new ReceiptTape();
    tape.record('BTCUSDT', { bid: 100, ask: 100.5, recv: 1000, exch: 980 });
    tape.record('BTCUSDT', { bid: 101, ask: 101.5, recv: 1100, exch: 1080 });
    tape.record('BTCUSDT', { bid: 102, ask: 102.5, recv: 1200, exch: 1180 });

    expect(tape.arrivalQuote('BTCUSDT', 1050, 5000)).toEqual({
      ok: true,
      quote: { bid: 101, ask: 101.5, t: 1100 },
    });
    expect(tape.arrivalQuote('BTCUSDT', 1100, 5000)).toEqual({
      ok: true,
      quote: { bid: 101, ask: 101.5, t: 1100 },
    });
    expect(tape.arrivalQuote('BTCUSDT', 1101, 5000)).toEqual({
      ok: true,
      quote: { bid: 102, ask: 102.5, t: 1200 },
    });
  });

  it('2. no receipt at or after the arrival time yet, or only one later than upTo, is none_yet', () => {
    const tape = new ReceiptTape();
    const s = 'BTCUSDT';
    tape.record(s, r(1000));
    tape.record(s, r(1100));

    expect(tape.arrivalQuote(s, 1101, 9000)).toEqual({ ok: false, why: 'none_yet' });

    tape.record(s, r(1300, 105, 105.1));
    expect(tape.arrivalQuote(s, 1101, 1299)).toEqual({ ok: false, why: 'none_yet' });
    expect(tape.arrivalQuote(s, 1101, 1300)).toEqual({
      ok: true,
      quote: { bid: 105, ask: 105.1, t: 1300 },
    });
  });

  it('3. an unknown symbol, a non-finite time and upTo before liveAt are none_yet', () => {
    const tape = new ReceiptTape();
    const s = 'BTCUSDT';
    tape.record(s, r(1000));

    expect(tape.arrivalQuote('NOPE', 0, 10)).toEqual({ ok: false, why: 'none_yet' });
    expect(tape.arrivalQuote(s, NaN, 10)).toEqual({ ok: false, why: 'none_yet' });
    expect(tape.arrivalQuote(s, 0, Infinity)).toEqual({ ok: false, why: 'none_yet' });
    expect(tape.arrivalQuote(s, 20, 10)).toEqual({ ok: false, why: 'none_yet' });
  });

  it('4. symbols are separate: a receipt of another coin is never the arrival quote', () => {
    const tape = new ReceiptTape();
    tape.record('BTCUSDT', r(1000, 100, 100.1));
    tape.record('ETHUSDT', r(1100, 2000, 2000.5));

    expect(tape.arrivalQuote('BTCUSDT', 1050, 5000)).toEqual({ ok: false, why: 'none_yet' });
    expect(tape.arrivalQuote('ETHUSDT', 1050, 5000)).toEqual({
      ok: true,
      quote: { bid: 2000, ask: 2000.5, t: 1100 },
    });
  });

  it('5. record refuses a bad receipt and keeps nothing: non-finite or missing prices, bid 0, ask at or below the bid, a non-finite recv, an exch that is neither null nor a finite number, an empty symbol, a null receipt', () => {
    const tape = new ReceiptTape();
    expect(tape.record('BTCUSDT', { bid: NaN, ask: 100, recv: 1000, exch: 980 })).toBe(false);
    expect(tape.record('BTCUSDT', { bid: Infinity, ask: 100, recv: 1000, exch: 980 })).toBe(false);
    expect(tape.record('BTCUSDT', { bid: undefined as unknown as number, ask: 100, recv: 1000, exch: 980 })).toBe(false);
    expect(tape.record('BTCUSDT', { bid: 100, ask: NaN, recv: 1000, exch: 980 })).toBe(false);
    expect(tape.record('BTCUSDT', { bid: 100, ask: Infinity, recv: 1000, exch: 980 })).toBe(false);
    expect(tape.record('BTCUSDT', { bid: 100, ask: undefined as unknown as number, recv: 1000, exch: 980 })).toBe(false);
    expect(tape.record('BTCUSDT', { bid: 0, ask: 100, recv: 1000, exch: 980 })).toBe(false);
    expect(tape.record('BTCUSDT', { bid: -5, ask: 100, recv: 1000, exch: 980 })).toBe(false);
    expect(tape.record('BTCUSDT', { bid: 100, ask: 100, recv: 1000, exch: 980 })).toBe(false);
    expect(tape.record('BTCUSDT', { bid: 100, ask: 99, recv: 1000, exch: 980 })).toBe(false);
    expect(tape.record('BTCUSDT', { bid: 100, ask: 101, recv: NaN, exch: 980 })).toBe(false);
    expect(tape.record('BTCUSDT', { bid: 100, ask: 101, recv: Infinity, exch: 980 })).toBe(false);
    expect(tape.record('BTCUSDT', { bid: 100, ask: 101, recv: undefined as unknown as number, exch: 980 })).toBe(false);
    expect(tape.record('BTCUSDT', { bid: 100, ask: 101, recv: 1000, exch: NaN })).toBe(false);
    expect(tape.record('BTCUSDT', { bid: 100, ask: 101, recv: 1000, exch: Infinity })).toBe(false);
    expect(tape.record('BTCUSDT', { bid: 100, ask: 101, recv: 1000, exch: undefined as unknown as number })).toBe(false);
    expect(tape.record('', { bid: 100, ask: 101, recv: 1000, exch: 980 })).toBe(false);
    expect(tape.record('BTCUSDT', null as unknown as Receipt)).toBe(false);
    expect(tape.record('BTCUSDT', undefined as unknown as Receipt)).toBe(false);
    expect(tape.size()).toBe(0);

    expect(tape.record('BTCUSDT', { bid: 100, ask: 101, recv: 1000, exch: null })).toBe(true);
    expect(tape.size()).toBe(1);
  });

  it('6. a receipt at or before the newest one of its symbol is refused, another symbol may be earlier', () => {
    const tape = new ReceiptTape();
    expect(tape.record('BTCUSDT', r(1000))).toBe(true);
    expect(tape.record('BTCUSDT', r(1000))).toBe(false);
    expect(tape.record('BTCUSDT', r(999))).toBe(false);
    expect(tape.record('ETHUSDT', r(900))).toBe(true);
    expect(tape.record('BTCUSDT', r(1001))).toBe(true);

    expect(tape.size('BTCUSDT')).toBe(2);
    expect(tape.size('ETHUSDT')).toBe(1);
    expect(tape.size()).toBe(3);
  });

  it('7. record keeps a copy: changing the object afterwards changes nothing, and the answer is a fresh object each time', () => {
    const tape = new ReceiptTape();
    const original: Receipt = { bid: 100, ask: 101, recv: 1000, exch: 980 };
    tape.record('BTCUSDT', original);
    original.bid = 999;
    original.ask = 1999;

    const ans1 = tape.arrivalQuote('BTCUSDT', 1000, 2000);
    expect(ans1).toEqual({
      ok: true,
      quote: { bid: 100, ask: 101, t: 1000 },
    });

    const ans2 = tape.arrivalQuote('BTCUSDT', 1000, 2000);
    expect(ans2).toEqual(ans1);
    expect(ans2).not.toBe(ans1);
    if (ans1.ok && ans2.ok) {
      expect(ans2.quote).toEqual(ans1.quote);
      expect(ans2.quote).not.toBe(ans1.quote);
      ans2.quote.bid = 555;
      const ans3 = tape.arrivalQuote('BTCUSDT', 1000, 2000);
      if (ans3.ok) {
        expect(ans3.quote.bid).toBe(100);
      }
    }
  });

  it('8. receipts older than keepMs before the newest receipt of ANY symbol are dropped', () => {
    const tape = new ReceiptTape({ keepMs: 1000 });
    expect(tape.record('BTCUSDT', r(1000))).toBe(true);
    expect(tape.record('BTCUSDT', r(1400))).toBe(true);
    expect(tape.record('BTCUSDT', r(1500))).toBe(true);
    expect(tape.record('ETHUSDT', r(1200))).toBe(true);
    expect(tape.size('BTCUSDT')).toBe(3);
    expect(tape.size('ETHUSDT')).toBe(1);

    expect(tape.record('ETHUSDT', r(2400))).toBe(true);
    expect(tape.size('BTCUSDT')).toBe(2);
    expect(tape.size('ETHUSDT')).toBe(1);

    const tape2 = new ReceiptTape({ keepMs: 1000 });
    tape2.record('BTCUSDT', r(1000));
    tape2.record('BTCUSDT', r(1500));
    tape2.record('ETHUSDT', r(1200));
    tape2.record('ETHUSDT', r(2400));
    expect(tape2.size('BTCUSDT')).toBe(1);
    expect(tape2.size('ETHUSDT')).toBe(1);
  });

  it('9. history_lost: an arrival time at or before the newest dropped receipt of that symbol gets no quote, a later arrival time does', () => {
    const tape = new ReceiptTape({ keepMs: 1000 });
    tape.record('BTCUSDT', r(1000));
    tape.record('BTCUSDT', r(1500));
    tape.record('ETHUSDT', r(2400));
    tape.record('SOLUSDT', r(2400, 50, 50.1));

    expect(tape.arrivalQuote('BTCUSDT', 900, 9000)).toEqual({ ok: false, why: 'history_lost' });
    expect(tape.arrivalQuote('BTCUSDT', 1000, 9000)).toEqual({ ok: false, why: 'history_lost' });
    expect(tape.arrivalQuote('BTCUSDT', 1001, 9000)).toEqual({
      ok: true,
      quote: { bid: 100, ask: 100.1, t: 1500 },
    });
    expect(tape.arrivalQuote('SOLUSDT', 2000, 9000)).toEqual({
      ok: true,
      quote: { bid: 50, ask: 50.1, t: 2400 },
    });
  });

  it('10. maxPerSymbol drops the oldest of that symbol only, and marks its history as lost', () => {
    const tape = new ReceiptTape({ maxPerSymbol: 2 });
    tape.record('BTCUSDT', r(1000));
    tape.record('BTCUSDT', r(1100));
    tape.record('BTCUSDT', r(1200));
    tape.record('ETHUSDT', r(1050));

    expect(tape.size('BTCUSDT')).toBe(2);
    expect(tape.size('ETHUSDT')).toBe(1);
    expect(tape.arrivalQuote('BTCUSDT', 1000, 9000)).toEqual({ ok: false, why: 'history_lost' });
    expect(tape.arrivalQuote('BTCUSDT', 1001, 9000)).toEqual({
      ok: true,
      quote: { bid: 100, ask: 100.1, t: 1100 },
    });
  });

  it('11. lag: the first receipt at or after the arrival time is not trusted when its lag is more than maxLagAboveMinMs above the smallest lag on the tape, and a later good receipt is NOT used instead', () => {
    const tape1 = new ReceiptTape({ maxLagAboveMinMs: 100 });
    tape1.record('ETHUSDT', r(900, 2000, 2001, 20));
    tape1.record('BTCUSDT', r(1000, 100, 100.1, 121));
    tape1.record('BTCUSDT', r(1100, 100, 100.1, 20));
    expect(tape1.arrivalQuote('BTCUSDT', 950, 9000)).toEqual({ ok: false, why: 'lag' });

    const tape2 = new ReceiptTape({ maxLagAboveMinMs: 100 });
    tape2.record('ETHUSDT', r(900, 2000, 2001, 20));
    tape2.record('BTCUSDT', r(1000, 100, 100.1, 120));
    tape2.record('BTCUSDT', r(1100, 100, 100.1, 20));
    expect(tape2.arrivalQuote('BTCUSDT', 950, 9000)).toEqual({
      ok: true,
      quote: { bid: 100, ask: 100.1, t: 1000 },
    });
  });

  it('12. a receipt without an exchange time is never trusted, and it does not count for the smallest lag', () => {
    const tape1 = new ReceiptTape();
    tape1.record('BTCUSDT', { bid: 100, ask: 100.1, recv: 1000, exch: null });
    expect(tape1.arrivalQuote('BTCUSDT', 950, 9000)).toEqual({ ok: false, why: 'lag' });

    const tape2 = new ReceiptTape();
    tape2.record('ETHUSDT', { bid: 2000, ask: 2001, recv: 800, exch: null });
    tape2.record('BTCUSDT', { bid: 100, ask: 100.1, recv: 1000, exch: null });
    expect(tape2.arrivalQuote('BTCUSDT', 950, 9000)).toEqual({ ok: false, why: 'lag' });

    const tape3 = new ReceiptTape({ maxLagAboveMinMs: 100 });
    tape3.record('NULLCOIN', { bid: 50, ask: 51, recv: 500, exch: null });
    tape3.record('MINCOIN', r(700, 50, 51, 20));
    tape3.record('MIDCOIN', r(800, 50, 51, 100));
    tape3.record('BTCUSDT', r(1000, 100, 100.1, 121));
    expect(tape3.arrivalQuote('BTCUSDT', 950, 9000)).toEqual({ ok: false, why: 'lag' });
  });

  it('13. the constructor refuses a bad config and merges a partial one over the defaults', () => {
    expect(() => new ReceiptTape({ keepMs: 0 })).toThrow(RangeError);
    expect(() => new ReceiptTape({ keepMs: 0 })).toThrow(/keepMs/);
    expect(() => new ReceiptTape({ keepMs: NaN })).toThrow(RangeError);
    expect(() => new ReceiptTape({ keepMs: NaN })).toThrow(/keepMs/);

    expect(() => new ReceiptTape({ maxLagAboveMinMs: -1 })).toThrow(RangeError);
    expect(() => new ReceiptTape({ maxLagAboveMinMs: -1 })).toThrow(/maxLagAboveMinMs/);

    expect(() => new ReceiptTape({ maxPerSymbol: 0 })).toThrow(RangeError);
    expect(() => new ReceiptTape({ maxPerSymbol: 0 })).toThrow(/maxPerSymbol/);
    expect(() => new ReceiptTape({ maxPerSymbol: 1.5 })).toThrow(RangeError);
    expect(() => new ReceiptTape({ maxPerSymbol: 1.5 })).toThrow(/maxPerSymbol/);

    expect(() => new ReceiptTape()).not.toThrow();
    expect(() => new ReceiptTape({ keepMs: 5 })).not.toThrow();

    expect(RECEIPT_TAPE_DEFAULTS).toEqual({
      keepMs: 30_000,
      maxLagAboveMinMs: 100,
      maxPerSymbol: 2_000,
    });
  });

  it('14. arrivalQuote never changes the tape: sizes and later answers are the same after many questions', () => {
    const tape = new ReceiptTape();
    tape.record('BTCUSDT', r(1000, 100, 101, 20));
    tape.record('BTCUSDT', r(1100, 102, 103, 20));
    tape.record('ETHUSDT', r(1050, 2000, 2001, 20));

    const initialTotalSize = tape.size();
    const initialBtcSize = tape.size('BTCUSDT');
    const initialEthSize = tape.size('ETHUSDT');

    const firstAns = tape.arrivalQuote('BTCUSDT', 1050, 5000);

    for (let i = 0; i < 20; i++) {
      tape.arrivalQuote('BTCUSDT', 1050, 5000);
      tape.arrivalQuote('BTCUSDT', 0, 10);
      tape.arrivalQuote('ETHUSDT', 1000, 2000);
      tape.arrivalQuote('UNKNOWN', 1000, 2000);
      tape.arrivalQuote('BTCUSDT', NaN, 5000);
    }

    expect(tape.size()).toBe(initialTotalSize);
    expect(tape.size('BTCUSDT')).toBe(initialBtcSize);
    expect(tape.size('ETHUSDT')).toBe(initialEthSize);

    const laterAns = tape.arrivalQuote('BTCUSDT', 1050, 5000);
    expect(laterAns).toEqual(firstAns);
  });
});
