import { describe, expect, it } from 'vitest';
import {
  directionClass,
  formatDuration,
  formatPct,
  formatPrice,
  formatUsdt,
  formatUtcDateTime,
  formatUtcTime,
} from './format';

describe('format utilities', () => {
  describe('formatUtcTime', () => {
    it('formats UTC milliseconds to HH:mm UTC', () => {
      expect(formatUtcTime(1795262400000)).toBe('12:00 UTC');
      expect(formatUtcTime(Date.UTC(2026, 10, 21, 14, 5))).toBe('14:05 UTC');
    });

    it('returns n/a for null', () => {
      expect(formatUtcTime(null)).toBe('n/a');
    });
  });

  describe('formatUtcDateTime', () => {
    it('formats UTC milliseconds to Nov 21, 14:05 UTC', () => {
      expect(formatUtcDateTime(Date.UTC(2026, 10, 21, 14, 5))).toBe('Nov 21, 14:05 UTC');
    });

    it('returns n/a for null', () => {
      expect(formatUtcDateTime(null)).toBe('n/a');
    });
  });

  describe('formatDuration', () => {
    it('formats 10_680_000 ms as 2h 58m', () => {
      expect(formatDuration(10_680_000)).toBe('2h 58m');
    });

    it('formats minutes under 1 hour as 45m', () => {
      expect(formatDuration(45 * 60_000)).toBe('45m');
    });

    it('formats days and hours as 3d 4h', () => {
      expect(formatDuration(3 * 86_400_000 + 4 * 3_600_000)).toBe('3d 4h');
    });

    it('returns under 1m for ms below 60_000 and negative values', () => {
      expect(formatDuration(59_000)).toBe('under 1m');
      expect(formatDuration(0)).toBe('under 1m');
      expect(formatDuration(-10_000)).toBe('under 1m');
    });

    it('drops zero units', () => {
      expect(formatDuration(2 * 3_600_000)).toBe('2h');
      expect(formatDuration(3 * 86_400_000)).toBe('3d');
    });
  });

  describe('formatUsdt', () => {
    it('formats standard values with 2 decimals and thousands separators', () => {
      expect(formatUsdt(7.82)).toBe('7.82 USDT');
      expect(formatUsdt(1007.82)).toBe('1,007.82 USDT');
    });

    it('handles signed option', () => {
      expect(formatUsdt(7.82, { signed: true })).toBe('+7.82 USDT');
      expect(formatUsdt(-7.82, { signed: true })).toBe('-7.82 USDT');
      expect(formatUsdt(-7.82)).toBe('-7.82 USDT');
    });

    it('has no sign when rounding to 0.00', () => {
      expect(formatUsdt(0.004, { signed: true })).toBe('0.00 USDT');
      expect(formatUsdt(-0.004, { signed: true })).toBe('0.00 USDT');
      expect(formatUsdt(0, { signed: true })).toBe('0.00 USDT');
    });

    it('returns n/a for null', () => {
      expect(formatUsdt(null)).toBe('n/a');
    });
  });

  describe('formatPct', () => {
    it('formats percentage with signed option and 2 decimals by default', () => {
      expect(formatPct(2.79, { signed: true })).toBe('+2.79%');
      expect(formatPct(-2.79, { signed: true })).toBe('-2.79%');
      expect(formatPct(2.79)).toBe('2.79%');
    });

    it('has no sign when rounding to 0.00%', () => {
      expect(formatPct(-0.001, { signed: true })).toBe('0.00%');
      expect(formatPct(0.001, { signed: true })).toBe('0.00%');
    });

    it('supports custom digits', () => {
      expect(formatPct(2.7915, { digits: 3 })).toBe('2.792%');
      expect(formatPct(2.7915, { signed: true, digits: 3 })).toBe('+2.792%');
    });

    it('returns n/a for null', () => {
      expect(formatPct(null)).toBe('n/a');
    });
  });

  describe('formatPrice', () => {
    it('shows 4 decimals below 1', () => {
      expect(formatPrice(0.88952206)).toBe('0.8895');
    });

    it('shows 3 decimals below 100', () => {
      expect(formatPrice(67.2974)).toBe('67.297');
    });

    it('shows 2 decimals with separators for 100 and above', () => {
      expect(formatPrice(58162.271)).toBe('58,162.27');
    });

    it('returns n/a for null', () => {
      expect(formatPrice(null)).toBe('n/a');
    });
  });

  describe('directionClass', () => {
    it('returns text-up above 0', () => {
      expect(directionClass(2.5)).toBe('text-up');
      expect(directionClass(0.01)).toBe('text-up');
    });

    it('returns text-down below 0', () => {
      expect(directionClass(-1.2)).toBe('text-down');
      expect(directionClass(-0.01)).toBe('text-down');
    });

    it('returns text-foreground for 0 and values rounding to 0.00', () => {
      expect(directionClass(0)).toBe('text-foreground');
      expect(directionClass(0.004)).toBe('text-foreground');
      expect(directionClass(-0.004)).toBe('text-foreground');
    });

    it('returns text-muted-foreground for null', () => {
      expect(directionClass(null)).toBe('text-muted-foreground');
    });
  });
});
