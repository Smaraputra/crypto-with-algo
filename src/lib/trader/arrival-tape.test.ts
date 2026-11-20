import { describe, expect, it } from 'vitest';
import {
  ARRIVAL_MISSES,
  LAG_BUCKET_MS,
  LAG_BUCKETS_KEPT,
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
    // With only the old frame handled so far there is no arrival quote yet, and the feed is seen to be behind (handled 1,600 ms after the venue made it).
    expect(tape.arrivalQuote('BTCUSDT', 1000, 2500)).toEqual({ ok: false, why: 'behind' });
  });

  it('13. the usual lag of one minute is its smallest lag, kept when the receipts that showed it are dropped: a window of only late frames does not pass for the usual lag', () => {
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
    expect(RECEIPT_TAPE_DEFAULTS).toEqual({ keepMs: 30_000, maxPerSymbol: 2_000, behindMs: 500 });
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

  it('19. a receipt with the same receipt time as the newest one is accepted when both carry a venue time and the new one is later, and refused with an equal or earlier venue time, a missing one on either side, or an earlier receipt time', () => {
    const tape = new ReceiptTape();
    const s = 'BTCUSDT';
    expect(tape.record(s, { bid: 100, ask: 100.1, recv: 1000, exch: 900 })).toBe(true);
    // Same millisecond, later venue time: the next frame of a backlog.
    expect(tape.record(s, { bid: 101, ask: 101.1, recv: 1000, exch: 910 })).toBe(true);
    expect(tape.size(s)).toBe(2);
    // Same millisecond, same or earlier venue time.
    expect(tape.record(s, { bid: 102, ask: 102.1, recv: 1000, exch: 910 })).toBe(false);
    expect(tape.record(s, { bid: 102, ask: 102.1, recv: 1000, exch: 905 })).toBe(false);
    // A venue time missing on the new receipt, or on the newest one (also against a venue time below 0).
    expect(tape.record(s, { bid: 102, ask: 102.1, recv: 1000, exch: null })).toBe(false);
    expect(tape.record('SOLUSDT', { bid: 20, ask: 20.1, recv: 1000, exch: -10 })).toBe(true);
    expect(tape.record('SOLUSDT', { bid: 21, ask: 21.1, recv: 1000, exch: null })).toBe(false);
    expect(tape.record('ETHUSDT', { bid: 50, ask: 50.1, recv: 1000, exch: null })).toBe(true);
    expect(tape.record('ETHUSDT', { bid: 51, ask: 51.1, recv: 1000, exch: 990 })).toBe(false);
    // An earlier receipt time is refused whatever its venue time.
    expect(tape.record(s, { bid: 102, ask: 102.1, recv: 999, exch: 990 })).toBe(false);
    expect(tape.size(s)).toBe(2);
    // The two accepted frames are two arrivals. The usual lag is 90 (the second frame), so they are placed at 990 and 1000.
    expect(tape.arrivalQuote(s, 995, 5000)).toEqual({ ok: true, quote: { bid: 101, ask: 101.1, t: 1000, handledLateMs: 0 } });
    expect(tape.arrivalQuote(s, 990, 5000)).toEqual({ ok: true, quote: { bid: 100, ask: 100.1, t: 990, handledLateMs: 10 } });
    // A refused receipt moved nothing: the next receipt time is still accepted.
    expect(tape.record(s, { bid: 103, ask: 103.1, recv: 1001, exch: 920 })).toBe(true);
  });

  it('20. a receipt equal in receipt time to a lost mark is still refused, also with a later venue time', () => {
    const tape = new ReceiptTape({ keepMs: 1000 });
    tape.record('BTCUSDT', { bid: 100, ask: 100.1, recv: 1000, exch: 900 });
    tape.record('ETHUSDT', r(2400));
    expect(tape.size('BTCUSDT')).toBe(0);
    expect(tape.record('BTCUSDT', { bid: 100, ask: 100.1, recv: 1000, exch: 950 })).toBe(false);
  });

  it('21. ARRIVAL_MISSES names behind, and the constructor refuses a behindMs that is not a finite number above 0', () => {
    expect(ARRIVAL_MISSES).toEqual(['none_yet', 'history_lost', 'no_exchange_time', 'behind']);
    expect(() => new ReceiptTape({ behindMs: 0 })).toThrow(/behindMs/);
    expect(() => new ReceiptTape({ behindMs: -1 })).toThrow(RangeError);
    expect(() => new ReceiptTape({ behindMs: NaN })).toThrow(RangeError);
    expect(() => new ReceiptTape({ behindMs: Infinity })).toThrow(RangeError);
    expect(() => new ReceiptTape({ behindMs: '5' as unknown as number })).toThrow(RangeError);
    expect(() => new ReceiptTape({ behindMs: 1 })).not.toThrow();
    // An undefined field is the default.
    const tape = new ReceiptTape({ behindMs: undefined });
    tape.record('BTCUSDT', r(1000, 100, 100.1, 20));
    tape.record('BTCUSDT', { bid: 100, ask: 100.1, recv: 2500, exch: 1980 }); // lateness 500 at usual lag 20
    expect(tape.arrivalQuote('BTCUSDT', 2200, 2600)).toEqual({ ok: false, why: 'behind' });
  });

  describe('behind', () => {
    /** The usual lag is 20 (ETH). BTC: one receipt handled at 1500, `late` ms after the venue made it beyond the usual lag. */
    function lateTape(late: number, config?: { behindMs: number }) {
      const tape = new ReceiptTape(config);
      tape.record('ETHUSDT', r(900, 2000, 2001, 20));
      tape.record('BTCUSDT', { bid: 100, ask: 100.1, recv: 1500, exch: 1500 - 20 - late });
      return tape;
    }

    it('22. no receipt can answer and the newest handled one was handled behindMs or more after the venue made it: behind. One millisecond less: none_yet', () => {
      // The receipt was made at 1480 - late, local 1500 - late, before the order arrived at 1100.
      expect(lateTape(499).arrivalQuote('BTCUSDT', 1100, 1600)).toEqual({ ok: false, why: 'none_yet' });
      expect(lateTape(500).arrivalQuote('BTCUSDT', 1100, 1600)).toEqual({ ok: false, why: 'behind' });
      expect(lateTape(501).arrivalQuote('BTCUSDT', 1100, 1600)).toEqual({ ok: false, why: 'behind' });
      // A configured threshold moves the line.
      expect(lateTape(299, { behindMs: 300 }).arrivalQuote('BTCUSDT', 1300, 1600)).toEqual({ ok: false, why: 'none_yet' });
      expect(lateTape(300, { behindMs: 300 }).arrivalQuote('BTCUSDT', 1300, 1600)).toEqual({ ok: false, why: 'behind' });
    });

    it('23. a receipt that does answer wins over behind: the arrival quote is returned', () => {
      const tape = lateTape(800);
      // Handled at 1550, made at 1530 (usual lag 20): placed at 1550, after the arrival at 1100.
      tape.record('BTCUSDT', { bid: 101, ask: 101.1, recv: 1550, exch: 1530 });
      expect(tape.arrivalQuote('BTCUSDT', 1100, 1600)).toEqual({ ok: true, quote: { bid: 101, ask: 101.1, t: 1550, handledLateMs: 0 } });
    });

    it('24. a newer receipt handled on time ends the lateness: the newest handled receipt decides, not an older late one', () => {
      const tape = lateTape(800);
      // The frame made at 1530 comes on time but is before an order that arrived at 1560, so no receipt qualifies yet.
      tape.record('BTCUSDT', { bid: 101, ask: 101.1, recv: 1550, exch: 1530 });
      expect(tape.arrivalQuote('BTCUSDT', 1560, 1600)).toEqual({ ok: false, why: 'none_yet' });
    });

    it('25. only receipts handled by upTo count, and receipts without a venue time are skipped', () => {
      const tape = lateTape(800);
      // Not handled yet at upTo 1499: nothing to be late about.
      expect(tape.arrivalQuote('BTCUSDT', 1100, 1499)).toEqual({ ok: false, why: 'none_yet' });
      expect(tape.arrivalQuote('BTCUSDT', 1100, 1500)).toEqual({ ok: false, why: 'behind' });
      // A newest receipt with no venue time says nothing: the late one before it still does.
      tape.record('BTCUSDT', { bid: 101, ask: 101.1, recv: 1520, exch: null });
      expect(tape.arrivalQuote('BTCUSDT', 1100, 1600)).toEqual({ ok: false, why: 'behind' });
    });

    it('26. an empty list, an unknown symbol, a list with no receipt with a venue time, and the early returns are unchanged', () => {
      const tape = lateTape(800);
      expect(tape.arrivalQuote('SOLUSDT', 1100, 1600)).toEqual({ ok: false, why: 'none_yet' });
      tape.record('SOLUSDT', { bid: 20, ask: 20.1, recv: 1500, exch: null });
      expect(tape.arrivalQuote('SOLUSDT', 1100, 1600)).toEqual({ ok: false, why: 'none_yet' });
      // Upto before liveAt, not finite: none_yet as before, never behind.
      expect(tape.arrivalQuote('BTCUSDT', 1100, 1000)).toEqual({ ok: false, why: 'none_yet' });
      expect(tape.arrivalQuote('BTCUSDT', NaN, 1600)).toEqual({ ok: false, why: 'none_yet' });
      // No venue time anywhere: no_exchange_time.
      const none = new ReceiptTape();
      none.record('BTCUSDT', { bid: 100, ask: 100.1, recv: 1500, exch: null });
      expect(none.arrivalQuote('BTCUSDT', 1100, 1600)).toEqual({ ok: false, why: 'no_exchange_time' });
      // History lost comes first.
      const lost = new ReceiptTape({ keepMs: 1000 });
      lost.record('ETHUSDT', r(900, 2000, 2001, 20));
      lost.record('BTCUSDT', { bid: 100, ask: 100.1, recv: 1000, exch: 100 });
      lost.record('ETHUSDT', r(2400, 2000, 2001, 20));
      expect(lost.arrivalQuote('BTCUSDT', 1000, 2500)).toEqual({ ok: false, why: 'history_lost' });
    });

    it('27. lateness is measured beyond the usual lag: a feed that is always 300 ms behind the venue clock is not behind', () => {
      const tape = new ReceiptTape();
      for (let rcv = 1000; rcv <= 1500; rcv += 100) tape.record('BTCUSDT', { bid: 100, ask: 100.1, recv: rcv, exch: rcv - 300 });
      // Usual lag 300, newest frame made at 1200 (placed at 1500), an order that arrived at 1501 has no frame yet.
      expect(tape.usualLagMs()).toBe(300);
      expect(tape.arrivalQuote('BTCUSDT', 1501, 1600)).toEqual({ ok: false, why: 'none_yet' });
    });
  });

  describe('the usual lag', () => {
    const MIN = LAG_BUCKET_MS;
    /** A receipt of the given minute (receipt time) with the given lag (recv - exch). */
    const at = (tape: ReceiptTape, symbol: string, minute: number, lag: number, offset = 1_000) =>
      tape.record(symbol, { bid: 100, ask: 100.1, recv: minute * MIN + offset, exch: minute * MIN + offset - lag });

    it('28. null with no receipt that has a venue time, the smallest lag of a single minute, however many receipts', () => {
      expect(LAG_BUCKET_MS).toBe(60_000);
      expect(LAG_BUCKETS_KEPT).toBe(15);
      const tape = new ReceiptTape();
      expect(tape.usualLagMs()).toBeNull();
      tape.record('BTCUSDT', { bid: 100, ask: 100.1, recv: 1_000, exch: null });
      expect(tape.usualLagMs()).toBeNull();
      at(tape, 'BTCUSDT', 3, 50, 1_000);
      expect(tape.usualLagMs()).toBe(50);
      at(tape, 'BTCUSDT', 3, 30, 2_000);
      expect(tape.usualLagMs()).toBe(30);
      // A larger lag later in the minute does not raise the minimum.
      at(tape, 'BTCUSDT', 3, 40, 3_000);
      expect(tape.usualLagMs()).toBe(30);
      // The last millisecond of the minute is still the minute, the next one is a new minute.
      tape.record('BTCUSDT', { bid: 100, ask: 100.1, recv: 3 * MIN + MIN - 1, exch: 3 * MIN + MIN - 1 - 10 });
      expect(tape.usualLagMs()).toBe(10);
    });

    it('28b. a receipt exactly on a minute boundary belongs to the minute it starts, the one before it to the minute before', () => {
      const tape = new ReceiptTape();
      tape.record('BTCUSDT', { bid: 100, ask: 100.1, recv: MIN - 1, exch: MIN - 1 - 50 });
      tape.record('BTCUSDT', { bid: 100, ask: 100.1, recv: MIN, exch: MIN - 10 });
      // A third minute with the minimum 30. Three minutes with the minima 50, 10 and 30: the second smallest is 30.
      // Were the two boundary receipts in one minute, the minima would be 10 and 30 and the usual lag 10.
      at(tape, 'BTCUSDT', 2, 30);
      expect(tape.usualLagMs()).toBe(30);
    });

    it('29. with one or two minutes the smallest of the minima, with three or more the second smallest', () => {
      const one = new ReceiptTape();
      at(one, 'BTCUSDT', 1, 90);
      at(one, 'BTCUSDT', 1, 20, 2_000);
      expect(one.usualLagMs()).toBe(20);

      const two = new ReceiptTape();
      at(two, 'BTCUSDT', 1, 20);
      at(two, 'BTCUSDT', 2, 90);
      expect(two.usualLagMs()).toBe(20);
      const twoReversed = new ReceiptTape();
      at(twoReversed, 'BTCUSDT', 1, 90);
      at(twoReversed, 'BTCUSDT', 2, 20);
      expect(twoReversed.usualLagMs()).toBe(20);

      const three = new ReceiptTape();
      at(three, 'BTCUSDT', 1, 90);
      at(three, 'BTCUSDT', 2, 20);
      at(three, 'BTCUSDT', 3, 60);
      expect(three.usualLagMs()).toBe(60);
      // Another symbol in an existing minute lowers that minute's minimum for everyone.
      at(three, 'ETHUSDT', 1, 5);
      expect(three.usualLagMs()).toBe(20);
      // A fourth minute: the second smallest of [5, 20, 60, 40] is 20, and of [5, 20, 60, 1] it is 5.
      at(three, 'BTCUSDT', 4, 40);
      expect(three.usualLagMs()).toBe(20);
      at(three, 'BTCUSDT', 5, 1);
      expect(three.usualLagMs()).toBe(5);
    });

    it('29b. T4: after a first minute at lag 120, a second minute that holds only late frames (lag 3,020) keeps the usual lag at 120, so the late frames are placed at the venue time and not at the time they were handled', () => {
      const tape = new ReceiptTape();
      at(tape, 'BTCUSDT', 1, 120);
      at(tape, 'BTCUSDT', 2, 3_020, 1_000);
      at(tape, 'BTCUSDT', 2, 3_020, 2_000);
      expect(tape.usualLagMs()).toBe(120);
      // The frames of minute 2 were made at 2 * MIN - 2,020 and 2 * MIN - 1,020 (placed 120 ms later). An order live
      // at 2 * MIN - 1,500 meets the second one, handled 2,900 ms after its placed time (with the usual lag 3,020 it
      // would be placed at its receipt time 2 * MIN + 2,000 and show no lateness).
      expect(tape.arrivalQuote('BTCUSDT', 2 * MIN - 1_500, 3 * MIN)).toEqual({
        ok: true,
        quote: { bid: 100, ask: 100.1, t: 2 * MIN - 900, handledLateMs: 2_900 },
      });
    });

    it('30. one receipt with a venue time far ahead, in a minute of its own among three or more, does not move the usual lag (the reviewer probe P6)', () => {
      const tape = new ReceiptTape();
      for (let rcv = 1_000_000; rcv < 1_010_000; rcv += 100) tape.record('BTCUSDT', { bid: 100, ask: 100.1, recv: rcv + 120, exch: rcv });
      for (let rcv = 1_030_000; rcv < 1_040_000; rcv += 100) tape.record('BTCUSDT', { bid: 100, ask: 100.1, recv: rcv + 120, exch: rcv });
      expect(tape.usualLagMs()).toBe(120);
      // Minute 18 of receipt time starts at 1,080,000. One frame of ETH with a venue time 5 s ahead.
      tape.record('ETHUSDT', { bid: 50, ask: 50.1, recv: 1_090_150, exch: 1_095_150 });
      for (let rcv = 1_090_000; rcv < 1_100_000; rcv += 100) tape.record('BTCUSDT', { bid: 100, ask: 100.1, recv: rcv + 120, exch: rcv });
      // Three minutes [120, 120, -5000]: the second smallest is 120.
      expect(tape.usualLagMs()).toBe(120);
      // An order that reached the venue at 1_092_000 meets the frame the venue made at 1_091_900 (placed at 1_092_020 with the usual lag 120).
      const answer = tape.arrivalQuote('BTCUSDT', 1_092_000, 1_100_200);
      expect(answer).toEqual({ ok: true, quote: { bid: 100, ask: 100.1, t: 1_092_020, handledLateMs: 0 } });
    });

    it('30a. the limit that remains: an outlying venue time in the first two minutes of a process sets the usual lag until a third minute exists, and two outlier minutes among fifteen still move it', () => {
      const early = new ReceiptTape();
      at(early, 'BTCUSDT', 1, 120);
      early.record('ETHUSDT', { bid: 50, ask: 50.1, recv: 2 * MIN + 1_000, exch: 2 * MIN + 6_000 });
      expect(early.usualLagMs()).toBe(-5_000);
      at(early, 'BTCUSDT', 3, 120);
      expect(early.usualLagMs()).toBe(120);

      const twice = new ReceiptTape();
      for (const m of [1, 2, 3, 4]) at(twice, 'BTCUSDT', m, 120);
      twice.record('ETHUSDT', { bid: 50, ask: 50.1, recv: 5 * MIN + 1_000, exch: 5 * MIN + 6_000 });
      twice.record('ETHUSDT', { bid: 50, ask: 50.1, recv: 6 * MIN + 1_000, exch: 6 * MIN + 6_000 });
      expect(twice.usualLagMs()).toBe(-5_000);
    });

    it('30b. a receipt faster than the usual lag is placed at its own receipt time, never after it', () => {
      const tape = new ReceiptTape({ keepMs: 200_000 });
      // Minute 1: the fastest frame has a lag of 100. Minutes 2 and 3: 110. The usual lag is the second smallest of [100, 110, 110], 110.
      tape.record('BTCUSDT', { bid: 100, ask: 100.1, recv: 60_000 + 1_100, exch: 60_000 + 1_000 });
      tape.record('BTCUSDT', { bid: 101, ask: 101.1, recv: 120_000 + 1_110, exch: 120_000 + 1_000 });
      tape.record('BTCUSDT', { bid: 102, ask: 102.1, recv: 180_000 + 1_110, exch: 180_000 + 1_000 });
      expect(tape.usualLagMs()).toBe(110);
      // The first frame's venue time moved by 110 would be 61,110, ten ms after it was received.
      const fast = tape.arrivalQuote('BTCUSDT', 61_050, 300_000);
      expect(fast).toEqual({ ok: true, quote: { bid: 100, ask: 100.1, t: 61_100, handledLateMs: 0 } });
      // An order live just after that receipt does not meet it: the next frame is its arrival quote.
      const after = tape.arrivalQuote('BTCUSDT', 61_101, 300_000);
      expect(after).toEqual({ ok: true, quote: { bid: 101, ask: 101.1, t: 121_110, handledLateMs: 0 } });
    });

    it('31. a minute in which every frame came late does not raise the usual lag', () => {
      const tape = new ReceiptTape();
      at(tape, 'BTCUSDT', 1, 120);
      at(tape, 'BTCUSDT', 2, 3_000);
      expect(tape.usualLagMs()).toBe(120); // two minutes: the smaller one
      at(tape, 'BTCUSDT', 3, 110);
      expect(tape.usualLagMs()).toBe(120);
      at(tape, 'BTCUSDT', 4, 3_500);
      expect(tape.usualLagMs()).toBe(120);
    });

    it('32. only the newest 15 minutes count: a minute 14 minutes older than the newest stays, one 15 minutes older goes', () => {
      const tape = new ReceiptTape();
      at(tape, 'BTCUSDT', 0, 5);
      at(tape, 'BTCUSDT', 1, 6);
      at(tape, 'BTCUSDT', 2, 100);
      expect(tape.usualLagMs()).toBe(6);
      // Minute 14: minutes 0 and 1 are 14 and 13 minutes older, both kept.
      at(tape, 'BTCUSDT', 14, 100);
      expect(tape.usualLagMs()).toBe(6);
      // Minute 15: minute 0 is 15 minutes older and is dropped, the second smallest of [6, 100, 100, 100] is 100.
      at(tape, 'BTCUSDT', 15, 100);
      expect(tape.usualLagMs()).toBe(100);
      // The dropped minute does not come back with a larger lag, and the newest minute is never dropped.
      at(tape, 'BTCUSDT', 40, 70);
      expect(tape.usualLagMs()).toBe(70);
    });

    it('33. a receipt whose minute is already older than the window leaves no trace in the usual lag', () => {
      const tape = new ReceiptTape();
      at(tape, 'BTCUSDT', 20, 100);
      at(tape, 'BTCUSDT', 21, 100);
      // ETH is recorded with a receipt time 20 minutes older than the newest: its minute is outside the window, so it is dropped on arrival.
      at(tape, 'ETHUSDT', 1, 1);
      expect(tape.usualLagMs()).toBe(100);
    });
  });
});
