import { describe, expect, it } from 'vitest';
import { ENGINE_CHANGES, ENGINE_VERSION } from './version';

describe('trader engine version', () => {
  it('has non-empty ENGINE_CHANGES with strictly ascending integers starting at 1', () => {
    expect(ENGINE_CHANGES.length).toBeGreaterThan(0);
    ENGINE_CHANGES.forEach((change, idx) => {
      expect(Number.isInteger(change.version)).toBe(true);
      expect(change.version).toBe(idx + 1);
    });
  });

  it('has last version equal to ENGINE_VERSION', () => {
    const last = ENGINE_CHANGES[ENGINE_CHANGES.length - 1];
    expect(last.version).toBe(ENGINE_VERSION);
    expect(ENGINE_VERSION).toBe(6);
  });

  it('has valid YYYY-MM-DD dates', () => {
    const dateRegex = /^\d{4}-\d{2}-\d{2}$/;
    for (const change of ENGINE_CHANGES) {
      expect(change.date).toMatch(dateRegex);
    }
  });

  it('contains no em dash in any change summary', () => {
    for (const change of ENGINE_CHANGES) {
      expect(change.summary.includes('—')).toBe(false);
      expect(change.summary.includes('\u2014')).toBe(false);
    }
  });
});
