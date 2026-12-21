// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { PAIR_MIN_N, PAIR_SIGNALS } from '@/lib/trader/pairs';
import { CONTROL_RULE } from '@/lib/trader/rules';
import { TRADER_BOOKS, type TraderBook } from '@/lib/trader/types';
import { ENGINE_VERSION } from '@/lib/trader/version';
import { ruleSettings } from './rule-settings';

const MATRIX_BOOKS = TRADER_BOOKS.filter((b) => b !== 'manual');

describe('ruleSettings', () => {
  const settings = ruleSettings();

  it('is labelled with the current engine version and pairs every twin as configured', () => {
    expect(settings.engineVersion).toBe(ENGINE_VERSION);
    expect(settings.twins).toEqual({
      t80: 't80d',
      t80d: 't80',
      pc90: 'pc90d',
      pc90d: 'pc90',
      mt90: 'mt90d',
      mt90d: 'mt90',
      stf: 'stfd',
      stfd: 'stf',
      t80t: 't80d',
      t80e: 't80d',
      t80x: 't80d',
      pc90p: 'pc90d',
      t80ep: 't80e',
    });
  });

  it('every book except manual has a short and a full value on every row', () => {
    expect(settings.rows.length).toBeGreaterThan(10);
    for (const row of settings.rows) {
      for (const book of MATRIX_BOOKS) {
        const value = row.values[book];
        expect({ group: row.group, key: row.key, book, value }).toMatchObject({
          group: row.group,
          key: row.key,
          book,
          value: { short: expect.any(String), full: expect.any(String) },
        });
        expect(value!.short.length).toBeGreaterThan(0);
        expect(value!.full.length).toBeGreaterThan(0);
      }
      expect(row.values.manual).toBeUndefined();
    }
  });

  it('real values: control threshold, T80-DYN managed plan, gate and episode rows', () => {
    const row = (key: string) => settings.rows.find((r) => r.key === key)!;
    const val = (key: string, book: TraderBook) => row(key).values[book]!;

    // CONTROL: the v8 score threshold in the weights row, market order, 16 h hold.
    expect(val('weights', 'control')).toEqual({ short: `+-${CONTROL_RULE.threshold}`, full: `v8 score threshold +-${CONTROL_RULE.threshold}` });
    expect(val('entry-order', 'control').short).toBe('market');
    expect(val('hold', 'control').short).toBe('16 h');
    expect(val('percentiles', 'control')).toEqual({ short: 'n/a', full: 'n/a' });

    // T80-DYN: 80th/20th percentiles of the trend, managed entry and exits.
    expect(val('reading', 't80d').short).toBe('v8 trend');
    expect(val('percentiles', 't80d').short).toBe('80th / 20th');
    expect(val('hold', 't80d').short).toBe('24 h');
    expect(val('stop', 't80d').short).toBe('2 x median TR');
    expect(val('entry-order', 't80d').short).toBe('post-only, 15m');
    expect(val('info-exit', 't80d').short).toBe('60th / 40th');
    expect(val('target', 't80d').short).toBe('none');
    expect(val('trail', 't80d').short).toBe('none');
    expect(val('episode', 't80d')).toEqual({ short: 'none', full: 'none' });
    expect(val('gate', 'control')).toEqual({ short: 'n/a', full: 'n/a' });

    // MT90 books carry the momentum gate; T80 episode books the re-arm filter; the v9 books a take-profit.
    expect(val('gate', 'mt90').short).toBe('v8 momentum vs median');
    expect(val('gate', 't80')).toEqual({ short: 'none', full: 'none' });
    expect(val('episode', 't80e').short).toBe('re-arm 0.2, 180b');
    expect(val('episode', 't80ep').short).toBe('re-arm 0.2, 180b');
    expect(val('trail', 't80t').short).toBe('2u from 2u');
    expect(val('target', 'pc90p').short).toBe('at 2u');
    expect(val('info-exit', 'stfd').short).toBe('direction');
  });

  it('the weights row names the composite only for the price4 books', () => {
    const weights = settings.rows.find((r) => r.key === 'weights')!;
    for (const book of ['pc90', 'pc90d', 'pc90p'] as const) {
      expect(weights.values[book]).toEqual({ short: '3/7 2/7 1/7 1/7', full: '3/7 trend, 2/7 momentum, 1/7 volume, 1/7 volatility' });
    }
    expect(weights.values.t80).toEqual({ short: 'not used', full: 'not used' });
    expect(weights.values.stf).toEqual({ short: 'not used', full: 'not used' });
  });

  it('row groups and count are fixed', () => {
    expect(settings.rows.map((r) => `${r.group}:${r.key}`)).toEqual([
      'signal:signal',
      'signal:reading',
      'signal:lookback',
      'signal:percentiles',
      'signal:min-readings',
      'signal:gate',
      'signal:episode',
      'exit:hold',
      'exit:stop',
      'exit:trail',
      'exit:target',
      'exit:info-exit',
      'order:entry-order',
      'order:size',
      'order:leverage',
      'weights:weights',
    ]);
    expect(Object.keys(PAIR_SIGNALS)).toHaveLength(9);
    expect(PAIR_MIN_N).toBe(100);
  });
});
