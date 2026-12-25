import { describe, expect, it } from 'vitest';

import { LAB_FORWARD_V1_LOCK } from './lab-forward-v1';
import { LEDGER, ledgerTotal } from './ledger';

describe('ledger', () => {
  it('returns the running total, 25760 after the December entry of the sandbox', () => {
    expect(ledgerTotal()).toBe(25760);
  });

  it('counts Round 1 and Round 2 separately', () => {
    expect(ledgerTotal('next-version-r1')).toBe(2189);
    expect(ledgerTotal('next-version-r2')).toBe(2199);
    expect(ledgerTotal('round3-lab-v4-preview')).toBe(2204);
    expect(ledgerTotal('scalp-s1-r')).toBe(2216);
    expect(ledgerTotal('round4-controls')).toBe(2268);
    expect(ledgerTotal('round4-retests')).toBe(2274);
    expect(ledgerTotal('round4-controls-c4')).toBe(2326);
    expect(ledgerTotal('round4-retests-c4')).toBe(2332);
    expect(ledgerTotal('round4-family-a')).toBe(2377);
    expect(ledgerTotal('round4-family-c')).toBe(2386);
    expect(ledgerTotal('round4-family-c-twin')).toBe(2387);
    expect(ledgerTotal('round4-family-d')).toBe(2396);
    expect(ledgerTotal('round4-family-b')).toBe(2414);
    expect(ledgerTotal('round4-family-b-noise')).toBe(2422);
    expect(ledgerTotal('venue-spread-locked-read')).toBe(2423);
    expect(ledgerTotal('lighter-l1')).toBe(4487);
    expect(ledgerTotal('horizon-e1')).toBe(4491);
    expect(ledgerTotal('horizon-l1')).toBe(4497);
    expect(ledgerTotal('horizon-l1c')).toBe(4498);
    expect(ledgerTotal('v9-historical')).toBe(4512);
    expect(ledgerTotal('pilot-p1')).toBe(4514);
    expect(ledgerTotal('horizon-f1')).toBe(4517);
    expect(ledgerTotal('fast-state-v1')).toBe(4535);
    expect(ledgerTotal('horizon-v1')).toBe(4536);
    expect(ledgerTotal('horizon-v1-flag')).toBe(4537);
    expect(ledgerTotal('horizon-zf1')).toBe(4537);
    expect(ledgerTotal('sandbox-2026-12')).toBe(25760);
  });

  it('matches baseline trials to LAB_FORWARD_V1_LOCK.ledgerAfter', () => {
    const baseline = LEDGER.find((entry) => entry.id === 'baseline-2026-10-18');
    expect(baseline).toBeDefined();
    expect(baseline?.trials).toBe(LAB_FORWARD_V1_LOCK.ledgerAfter);
  });

  it('validates every entry schema and constraints', () => {
    const ids = LEDGER.map((entry) => entry.id);
    expect(new Set(ids).size).toBe(ids.length);

    for (const entry of LEDGER) {
      expect(entry.id.trim().length).toBeGreaterThan(0);
      expect(entry.date).toMatch(/^\d{4}-\d{2}-\d{2}$/);
      expect(Number.isInteger(entry.trials)).toBe(true);
      if (entry.kind === 'measurement') {
        expect(entry.trials).toBe(0);
      } else {
        expect(entry.kind).toBeUndefined();
        expect(entry.trials).toBeGreaterThan(0);
      }
      expect(entry.source.trim().length).toBeGreaterThan(0);
    }
  });

  it('ensures dates never decrease along the array', () => {
    for (let i = 1; i < LEDGER.length; i++) {
      expect(LEDGER[i].date >= LEDGER[i - 1].date).toBe(true);
    }
  });

  it('calculates total through specific entry and throws on unknown entry', () => {
    expect(ledgerTotal('baseline-2026-10-18')).toBe(2169);
    expect(() => ledgerTotal('nope')).toThrow('unknown ledger entry: nope');
  });
});
