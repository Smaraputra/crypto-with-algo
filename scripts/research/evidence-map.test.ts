// @vitest-environment node
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

import { describe, expect, it } from 'vitest';

import map from './evidence-map.json';
import { LEDGER, ledgerTotal } from './ledger';

const INPUTS = [
  'price-ohlcv',
  'volume-taker-flow',
  'funding-premium',
  'open-interest-positioning',
  'order-book-quotes',
  'trades-tape',
  'liquidations',
  'account-identity',
  'events-news',
  'volatility',
  'cross-venue-spread',
  'composite',
  'synthetic-control',
];
const HORIZONS = ['lt-1m', '1m-15m', '1h', '4h-8h', '1d', 'ge-1w', 'mixed'];
const TARGETS = ['direction', 'relative-rank', 'volatility-state', 'carry-spread', 'event-return', 'execution-cost', 'control'];
const CONFIDENCE = ['code', 'record', 'judgement', 'unattributed'];

const root = join(__dirname, '..', '..');
const sum = (values: number[]) => values.reduce((total, v) => total + v, 0);
const cells = map.entries.flatMap((entry) => entry.cells.map((cell) => ({ ledgerId: entry.ledgerId, ...cell })));

describe('evidence map', () => {
  it('has one entry for every ledger entry, in ledger order', () => {
    expect(map.entries.map((e) => e.ledgerId)).toEqual(LEDGER.map((e) => e.id));
  });

  it('places every trial of each ledger entry in a cell, no more and no fewer', () => {
    for (const [i, entry] of map.entries.entries()) {
      expect(entry.trials, entry.ledgerId).toBe(LEDGER[i].trials);
      expect(sum(entry.cells.map((c) => c.trials)), entry.ledgerId).toBe(LEDGER[i].trials);
    }
    expect(sum(cells.map((c) => c.trials))).toBe(ledgerTotal());
  });

  it('uses only the fixed vocabulary, whole positive counts and evidence', () => {
    for (const cell of cells) {
      const where = `${cell.ledgerId}: ${cell.evidence}`;
      expect(INPUTS, where).toContain(cell.input);
      expect(HORIZONS, where).toContain(cell.horizon);
      expect(TARGETS, where).toContain(cell.target);
      expect(CONFIDENCE, where).toContain(cell.confidence);
      expect(Number.isInteger(cell.trials) && cell.trials > 0, where).toBe(true);
      expect(cell.evidence.length, where).toBeGreaterThan(10);
    }
  });

  it('cites only lines that exist in the tracked files it names', () => {
    // Sessions and working notes are not tracked, so only source files can be checked here.
    const cited = cells.flatMap((c) => [...c.evidence.matchAll(/\b((?:scripts|src)\/[A-Za-z0-9_./-]+\.[a-z]+):(\d+)/g)]);
    expect(cited.length).toBeGreaterThan(50);
    for (const [, file, line] of cited) {
      const path = join(root, file);
      expect(existsSync(path), file).toBe(true);
      expect(readFileSync(path, 'utf8').split('\n').length, `${file}:${line}`).toBeGreaterThanOrEqual(Number(line));
    }
  });

  it('splits the Lighter grid as its lock builds it', () => {
    const lock = readFileSync(join(root, 'scripts/research/py/lighter/lock.py'), 'utf8');
    /** The values of one tuple constant of the lock. */
    const tuple = (name: string) => {
      const match = new RegExp(`^${name}: tuple\\[[^\\]]*\\] = \\(([^)]*)\\)`, 'm').exec(lock);
      expect(match, name).not.toBeNull();
      return (match as RegExpExecArray)[1]
        .split(',')
        .map((v) => v.trim().replace(/"/g, ''))
        .filter(Boolean);
    };
    const holds = tuple('HOLDS').map(Number);
    const perHold = tuple('EXITS').length * tuple('UNIVERSES').length;
    const reversal = tuple('KS_REVERSAL').length * tuple('THETAS').length;
    const flow = tuple('KS_FLOW').length * tuple('QS_FLOW').length * tuple('FLOW_DIRECTIONS').length;
    const gap = tuple('GAP_THETAS_BPS').length * tuple('GAP_VARIANTS').length;
    const bucket = (minutes: number) => (minutes <= 15 ? '1m-15m' : minutes < 240 ? '1h' : '4h-8h');

    const expected: Record<string, number> = {};
    const add = (key: string, n: number) => {
      expected[key] = (expected[key] ?? 0) + n;
    };
    for (const hold of holds) {
      // F1 to F3 read prices, F4 reads Binance volume or the Lighter prints by size, F5 the venue gap.
      add(`price-ohlcv ${bucket(hold)} direction`, 3 * reversal * perHold);
      add(`volume-taker-flow ${bucket(hold)} direction`, flow * perHold);
      add(`trades-tape ${bucket(hold)} direction`, 2 * flow * perHold);
      add(`cross-venue-spread ${bucket(hold)} direction`, gap * perHold);
    }
    // F6 holds the funding payment for a set number of minutes and has one exit.
    for (const exit of tuple('FUNDING_HOLDS').map(Number)) {
      add(`funding-premium ${bucket(exit)} carry-spread`, tuple('FUNDING_THETAS_BPS').length * tuple('UNIVERSES').length);
    }

    const actual: Record<string, number> = {};
    for (const c of cells.filter((c) => c.ledgerId === 'lighter-l1')) {
      const key = `${c.input} ${c.horizon} ${c.target}`;
      actual[key] = (actual[key] ?? 0) + c.trials;
    }
    expect(actual).toEqual(expected);
    expect(sum(Object.values(expected))).toBe(LEDGER.find((e) => e.id === 'lighter-l1')?.trials);
  });
});
