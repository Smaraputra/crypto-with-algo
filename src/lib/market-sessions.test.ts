import { describe, it, expect } from 'vitest';
import {
  LOCAL_SESSIONS,
  getLocalSession,
} from './market-sessions';

describe('getLocalSession', () => {
  const at = (iso: string) => getLocalSession(Date.parse(iso));

  it('matches all required reference timestamps from specification', () => {
    expect(at('2026-01-15T03:00:00Z')).toBe('tokyo'); // 12:00 JST Thu
    expect(at('2026-01-15T06:30:00Z')).toBe('off_hours'); // Tokyo closed at 15:30 JST
    expect(at('2026-01-15T08:00:00Z')).toBe('london'); // 08:00 GMT
    expect(at('2026-01-15T14:30:00Z')).toBe('london_ny_overlap'); // 09:30 EST
    expect(at('2026-01-15T16:30:00Z')).toBe('new_york'); // London closed
    expect(at('2026-01-15T21:00:00Z')).toBe('off_hours'); // 16:00 EST
    expect(at('2026-07-15T07:00:00Z')).toBe('london'); // 08:00 BST
    expect(at('2026-07-15T13:29:00Z')).toBe('london');
    expect(at('2026-07-15T13:30:00Z')).toBe('london_ny_overlap'); // 09:30 EDT
    expect(at('2026-07-15T15:30:00Z')).toBe('new_york'); // 16:30 BST
    expect(at('2026-03-16T13:45:00Z')).toBe('london_ny_overlap'); // US on DST, UK not yet
    expect(at('2026-03-02T13:45:00Z')).toBe('london'); // neither on DST
    expect(at('2026-01-17T03:00:00Z')).toBe('off_hours'); // Saturday
    expect(at('2026-01-18T23:30:00Z')).toBe('off_hours'); // 08:30 JST Monday, before the open
    expect(at('2026-01-19T00:00:00Z')).toBe('tokyo'); // 09:00 JST Monday, still Sunday in UTC-5
  });

  it('exports LOCAL_SESSIONS constant with five expected sessions', () => {
    expect(LOCAL_SESSIONS).toEqual([
      'tokyo',
      'london',
      'london_ny_overlap',
      'new_york',
      'off_hours',
    ]);
  });

  it('handles inclusive start and exclusive end boundaries accurately', () => {
    // Tokyo 09:00 JST (00:00 UTC) start inclusive, 15:30 JST (06:30 UTC) end exclusive
    expect(at('2026-01-16T00:00:00Z')).toBe('tokyo');
    expect(at('2026-01-15T23:59:59Z')).toBe('off_hours');
    expect(at('2026-01-16T06:29:59Z')).toBe('tokyo');
    expect(at('2026-01-16T06:30:00Z')).toBe('off_hours');

    // London 08:00 GMT start inclusive
    expect(at('2026-01-16T07:59:59Z')).toBe('off_hours');
    expect(at('2026-01-16T08:00:00Z')).toBe('london');

    // Overlap boundaries (winter 2026: London 08:00-16:30 GMT, NY 14:30-21:00 GMT)
    expect(at('2026-01-16T14:29:59Z')).toBe('london');
    expect(at('2026-01-16T14:30:00Z')).toBe('london_ny_overlap');
    expect(at('2026-01-16T16:29:59Z')).toBe('london_ny_overlap');
    expect(at('2026-01-16T16:30:00Z')).toBe('new_york');

    // NY 16:00 EST (21:00 UTC) end exclusive
    expect(at('2026-01-16T20:59:59Z')).toBe('new_york');
    expect(at('2026-01-16T21:00:00Z')).toBe('off_hours');
  });

  it('returns off_hours for non-finite timestamps', () => {
    expect(getLocalSession(Number.NaN)).toBe('off_hours');
    expect(getLocalSession(Number.POSITIVE_INFINITY)).toBe('off_hours');
  });
});
