import { describe, it, expect } from 'vitest';
import {
  RELEASE_WINDOW_MS,
  ECONOMIC_RELEASES,
  releaseWindowAt,
  validateReleases,
  type EconomicRelease,
} from './releases';

describe('releaseWindowAt', () => {
  const H = RELEASE_WINDOW_MS; // 3_600_000
  const rel: readonly EconomicRelease[] = [
    { event: 'CPI', atMs: 1000 * H, source: 'https://example.com/cpi' },
    { event: 'FOMC', atMs: 1001 * H, source: 'https://example.com/fomc' },
  ];

  it('at 1000*H - H gives CPI', () => {
    expect(releaseWindowAt(1000 * H - H, rel)).toEqual({
      event: 'CPI',
      atMs: 1000 * H,
    });
  });

  it('at 1000*H - H - 1 gives null', () => {
    expect(releaseWindowAt(1000 * H - H - 1, rel)).toBeNull();
  });

  it('at 1000*H + H/2 gives CPI (tie, earlier wins)', () => {
    expect(releaseWindowAt(1000 * H + H / 2, rel)).toEqual({
      event: 'CPI',
      atMs: 1000 * H,
    });
  });

  it('at 1001*H + H gives FOMC', () => {
    expect(releaseWindowAt(1001 * H + H, rel)).toEqual({
      event: 'FOMC',
      atMs: 1001 * H,
    });
  });

  it('at 1001*H + H + 1 gives null', () => {
    expect(releaseWindowAt(1001 * H + H + 1, rel)).toBeNull();
  });

  it('empty list gives null', () => {
    expect(releaseWindowAt(1000 * H, [])).toBeNull();
  });

  it('defaults to ECONOMIC_RELEASES when releases argument is omitted', () => {
    expect(releaseWindowAt(0)).toBeNull();
    const first = ECONOMIC_RELEASES[0];
    expect(releaseWindowAt(first.atMs)).toEqual({
      event: first.event,
      atMs: first.atMs,
    });
  });
});

describe('ECONOMIC_RELEASES file validation', () => {
  it('every entry is valid', () => {
    expect(ECONOMIC_RELEASES.length).toBeGreaterThan(0);
    const validEvents = new Set(['FOMC', 'CPI', 'EMPLOYMENT']);
    for (const entry of ECONOMIC_RELEASES) {
      expect(validEvents.has(entry.event)).toBe(true);
      expect(Number.isInteger(entry.atMs)).toBe(true);
      expect(typeof entry.source).toBe('string');
      expect(entry.source.length).toBeGreaterThan(0);
    }
  });

  it('entries are strictly sorted', () => {
    for (let i = 1; i < ECONOMIC_RELEASES.length; i++) {
      expect(ECONOMIC_RELEASES[i].atMs).toBeGreaterThan(
        ECONOMIC_RELEASES[i - 1].atMs
      );
    }
  });

  it('has dates covering at least 30 days ahead', () => {
    expect(
      ECONOMIC_RELEASES.at(-1)!.atMs - Date.now(),
      'economic-releases.json needs new dates'
    ).toBeGreaterThanOrEqual(30 * 86_400_000);
  });
});

describe('validateReleases', () => {
  it('throws on non-array input', () => {
    expect(() => validateReleases(null)).toThrow(
      'Economic releases must be an array'
    );
    expect(() => validateReleases({})).toThrow(
      'Economic releases must be an array'
    );
  });

  it('throws on unknown event', () => {
    expect(() =>
      validateReleases([
        { event: 'INVALID', atMs: 1000, source: 'https://example.com' },
      ])
    ).toThrow('Unknown event');
  });

  it('throws on non-integer atMs', () => {
    expect(() =>
      validateReleases([
        { event: 'CPI', atMs: 1000.5, source: 'https://example.com' },
      ])
    ).toThrow('Non-integer atMs');
    expect(() =>
      validateReleases([
        { event: 'CPI', atMs: '1000', source: 'https://example.com' },
      ])
    ).toThrow('Non-integer atMs');
  });

  it('throws on unsorted file', () => {
    expect(() =>
      validateReleases([
        { event: 'CPI', atMs: 2000, source: 'https://example.com' },
        { event: 'FOMC', atMs: 1000, source: 'https://example.com' },
      ])
    ).toThrow('Unsorted releases');
    expect(() =>
      validateReleases([
        { event: 'CPI', atMs: 1000, source: 'https://example.com' },
        { event: 'FOMC', atMs: 1000, source: 'https://example.com' },
      ])
    ).toThrow('Unsorted releases');
  });

  it('throws on missing or invalid source', () => {
    expect(() =>
      validateReleases([{ event: 'CPI', atMs: 1000, source: '' }])
    ).toThrow('Invalid source');
  });
});
