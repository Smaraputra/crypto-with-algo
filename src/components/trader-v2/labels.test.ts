import { describe, it, expect } from 'vitest';
import { bookTag, coinOf, eventLabel } from './labels';

describe('labels', () => {
  describe('bookTag', () => {
    it('maps known books to their tags', () => {
      expect(bookTag('control')).toBe('CONTROL');
      expect(bookTag('p1a')).toBe('P1-A');
      expect(bookTag('manual')).toBe('MANUAL');
      expect(bookTag('t80')).toBe('T80');
      expect(bookTag('t80d')).toBe('T80-DYN');
      expect(bookTag('pc90')).toBe('PC90');
      expect(bookTag('pc90d')).toBe('PC90-DYN');
      expect(bookTag('mt90')).toBe('MT90');
      expect(bookTag('mt90d')).toBe('MT90-DYN');
      expect(bookTag('stf')).toBe('STF');
      expect(bookTag('stfd')).toBe('STF-DYN');
    });

    it('returns unknown books unchanged', () => {
      expect(bookTag('other_book')).toBe('other_book');
    });
  });

  describe('coinOf', () => {
    it('strips trailing USDT', () => {
      expect(coinOf('BTCUSDT')).toBe('BTC');
      expect(coinOf('ETHUSDT')).toBe('ETH');
      expect(coinOf('SOLUSDT')).toBe('SOL');
    });

    it('leaves symbols without trailing USDT unchanged', () => {
      expect(coinOf('BTC')).toBe('BTC');
    });
  });

  describe('eventLabel', () => {
    it('maps known event kinds', () => {
      expect(eventLabel('order_placed')).toBe('Order placed');
      expect(eventLabel('order_filled')).toBe('Order filled');
      expect(eventLabel('order_expired')).toBe('Order expired');
      expect(eventLabel('order_rejected')).toBe('Order rejected');
      expect(eventLabel('order_cancelled')).toBe('Order cancelled');
      expect(eventLabel('position_opened')).toBe('Position opened');
      expect(eventLabel('position_closed')).toBe('Position closed');
      expect(eventLabel('funding')).toBe('Funding settled');
      expect(eventLabel('risk_block')).toBe('Entry blocked by a risk limit');
      expect(eventLabel('entry_lost')).toBe('Entry lost on restart');
      expect(eventLabel('exit_lost')).toBe('Exit lost on restart');
      expect(eventLabel('exit_cancelled')).toBe('Exit cancelled');
      expect(eventLabel('reentry_planned')).toBe('Re-entry planned');
      expect(eventLabel('engine_start')).toBe('Engine started');
      expect(eventLabel('liquidation')).toBe('Liquidated');
      expect(eventLabel('reading_mismatch')).toBe('Reading mismatch');
      expect(eventLabel('books_not_configured')).toBe('Books not configured');
      expect(eventLabel('flatten_done')).toBe('Flatten finished');
    });

    it('formats unknown kinds by replacing underscores with spaces and capitalising first letter', () => {
      expect(eventLabel('foo_bar_baz')).toBe('Foo bar baz');
    });
  });
});
