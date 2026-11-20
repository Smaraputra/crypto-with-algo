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
      quote: { bid: 101, ask: 101.5, t: 1100, handledLateMs: 0 },
    });
    expect(tape.arrivalQuote('BTCUSDT', 1100, 5000)).toEqual({
      ok: true,
      quote: { bid: 101, ask: 101.5, t: 1100, handledLateMs: 0 },
    });
    expect(tape.arrivalQuote('BTCUSDT', 1101, 5000)).toEqual({
      ok: true,
      quote: { bid: 102, ask: 102.5, t: 1200, handledLateMs: 0 },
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
      quote: { bid: 105, ask: 105.1, t: 1300, handledLateMs: 0 },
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
      quote: { bid: 2000, ask: 2000.5, t: 1100, handledLateMs: 0 },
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
      quote: { bid: 100, ask: 101, t: 1000, handledLateMs: 0 },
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
      quote: { bid: 100, ask: 100.1, t: 1500, handledLateMs: 0 },
    });
    expect(tape.arrivalQuote('SOLUSDT', 2000, 9000)).toEqual({
      ok: true,
      quote: { bid: 50, ask: 50.1, t: 2400, handledLateMs: 0 },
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
      quote: { bid: 100, ask: 100.1, t: 1100, handledLateMs: 0 },
    });
  });

  it('11. a receipt is placed in time by the venue, not by when it was handled: a frame handled seconds late is the arrival quote at its own venue time, and says how late it was handled', () => {
    const tape = new ReceiptTape();
    // The usual lag is 20 ms (seen on ETH).
    tape.record('ETHUSDT', r(900, 2000, 2001, 20));
    // BTC: the venue made this frame at 1010 (1030 on the local clock), the busy process handled it at 3000.
    tape.record('BTCUSDT', { bid: 100, ask: 100.1, recv: 3000, exch: 1010 });
    tape.record('BTCUSDT', r(3100, 101, 101.1, 20));
    expect(tape.usualLagMs()).toBe(20);
    // An order that reached the venue at 1000 met that frame, at 1030, handled 1,970 ms late.
    expect(tape.arrivalQuote('BTCUSDT', 1000, 9000)).toEqual({ ok: true, quote: { bid: 100, ask: 100.1, t: 1030, handledLateMs: 1970 } });
    expect(tape.arrivalQuote('BTCUSDT', 1030, 9000)).toEqual({ ok: true, quote: { bid: 100, ask: 100.1, t: 1030, handledLateMs: 1970 } });
    // The frame has to be handled before it can be used: until 2999 nothing is known.
    expect(tape.arrivalQuote('BTCUSDT', 1000, 2999)).toEqual({ ok: false, why: 'none_yet' });
    // An order that arrived at 1031 did not meet it: the next frame is its quote.
    expect(tape.arrivalQuote('BTCUSDT', 1031, 9000)).toEqual({ ok: true, quote: { bid: 101, ask: 101.1, t: 3100, handledLateMs: 0 } });
  });

  it('12. a frame handled AFTER the arrival time that the venue made BEFORE it is the book from before the arrival: it is passed over, however late it was handled', () => {
    const tape = new ReceiptTape();
    tape.record('ETHUSDT', r(900, 2000, 2001, 20));
    // Handled at 2500, made at 880 (900 on the local clock): older than an arrival at 1000.
    tape.record('BTCUSDT', { bid: 90, ask: 90.1, recv: 2500, exch: 880 });
    // Handled at 2501, made at 1100 (1120 on the local clock): the first frame after the arrival.
    tape.record('BTCUSDT', { bid: 100, ask: 100.1, recv: 2501, exch: 1100 });
    expect(tape.arrivalQuote('BTCUSDT', 1000, 9000)).toEqual({ ok: true, quote: { bid: 100, ask: 100.1, t: 1120, handledLateMs: 1381 } });
    // With only the old frame handled so far there is no arrival quote yet.
    expect(tape.arrivalQuote('BTCUSDT', 1000, 2500)).toEqual({ ok: false, why: 'none_yet' });
  });

  it('13. the usual lag is the smallest ever recorded, kept when the receipts that showed it are dropped: a window of only late frames does not pass for the usual lag', () => {
    const tape = new ReceiptTape({ keepMs: 1000 });
    expect(tape.usualLagMs()).toBeNull();
    tape.record('ETHUSDT', r(1000, 2000, 2001, 20));
    expect(tape.usualLagMs()).toBe(20);
    tape.record('ETHUSDT', r(1100, 2000, 2001, 15));
    expect(tape.usualLagMs()).toBe(15);
    // Ten seconds on, every frame is three seconds late and the fast receipts are long dropped.
    tape.record('BTCUSDT', { bid: 100, ask: 100.1, recv: 13_000, exch: 10_000 });
    tape.record('BTCUSDT', { bid: 101, ask: 101.1, recv: 13_100, exch: 10_100 });
    expect(tape.size('ETHUSDT')).toBe(0);
    expect(tape.usualLagMs()).toBe(15);
    // An order that arrived at 10,050 met the frame made at 10,100, not the one made at 10,000.
    expect(tape.arrivalQuote('BTCUSDT', 10_050, 99_000)).toEqual({ ok: true, quote: { bid: 101, ask: 101.1, t: 10_115, handledLateMs: 2985 } });
  });

  it('15. receipts without a venue time cannot be placed: with none that has one the answer is no_exchange_time, and beside ones that have one they are passed over', () => {
    const none = new ReceiptTape();
    none.record('BTCUSDT', { bid: 100, ask: 100.1, recv: 1000, exch: null });
    expect(none.usualLagMs()).toBeNull();
    expect(none.arrivalQuote('BTCUSDT', 950, 9000)).toEqual({ ok: false, why: 'no_exchange_time' });

    const mixed = new ReceiptTape();
    mixed.record('ETHUSDT', r(900, 2000, 2001, 20));
    mixed.record('BTCUSDT', { bid: 100, ask: 100.1, recv: 1000, exch: null });
    expect(mixed.arrivalQuote('BTCUSDT', 950, 9000)).toEqual({ ok: false, why: 'none_yet' });
    mixed.record('BTCUSDT', r(1100, 101, 101.1, 20));
    expect(mixed.arrivalQuote('BTCUSDT', 950, 9000)).toEqual({ ok: true, quote: { bid: 101, ask: 101.1, t: 1100, handledLateMs: 0 } });
  });

  it('16. the constructor refuses a bad config and takes a partial one over the defaults, also one with an undefined field', () => {
    expect(() => new ReceiptTape({ keepMs: 0 })).toThrow(/keepMs/);
    expect(() => new ReceiptTape({ keepMs: NaN })).toThrow(RangeError);
    expect(() => new ReceiptTape({ maxPerSymbol: 0 })).toThrow(/maxPerSymbol/);
    expect(() => new ReceiptTape({ maxPerSymbol: 1.5 })).toThrow(RangeError);
    expect(() => new ReceiptTape()).not.toThrow();
    expect(() => new ReceiptTape({ keepMs: 5 })).not.toThrow();
    expect(RECEIPT_TAPE_DEFAULTS).toEqual({ keepMs: 30_000, maxPerSymbol: 2_000 });
    // An undefined field is the default, not "no limit": the 30 seconds still hold.
    const tape = new ReceiptTape({ keepMs: undefined, maxPerSymbol: undefined });
    tape.record('BTCUSDT', r(1000));
    tape.record('BTCUSDT', r(31_001));
    expect(tape.size('BTCUSDT')).toBe(1);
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

  it('17. a symbol whose receipts were all dropped by another coin refuses a receipt at or before the newest one it lost, and takes a later one', () => {
    const tape = new ReceiptTape({ keepMs: 1000 });
    expect(tape.record('BTCUSDT', r(1000))).toBe(true);
    // ETH moves the window on: every BTC receipt is older than the cutoff of 1400 and is dropped.
    expect(tape.record('ETHUSDT', r(2400))).toBe(true);
    expect(tape.size('BTCUSDT')).toBe(0);
    // The BTC list is empty but its lost mark stands at 1000: nothing at or before it comes back.
    expect(tape.record('BTCUSDT', r(1000))).toBe(false);
    expect(tape.record('BTCUSDT', r(999))).toBe(false);
    expect(tape.size('BTCUSDT')).toBe(0);
    expect(tape.record('BTCUSDT', r(2401))).toBe(true);
    expect(tape.size('BTCUSDT')).toBe(1);
  });

  it('18. upTo equal to the arrival time answers with the receipt handled at exactly that moment', () => {
    const tape = new ReceiptTape();
    tape.record('BTCUSDT', r(1000, 100, 100.1, 20)); // venue time 980, usual lag 20: placed at 1000
    expect(tape.arrivalQuote('BTCUSDT', 1000, 1000)).toEqual({
      ok: true,
      quote: { bid: 100, ask: 100.1, t: 1000, handledLateMs: 0 },
    });
    expect(tape.arrivalQuote('BTCUSDT', 1000, 999)).toEqual({ ok: false, why: 'none_yet' });
  });
});
