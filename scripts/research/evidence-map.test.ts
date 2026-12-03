// @vitest-environment node
import { createHash } from 'node:crypto';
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
  'options-flow',
];
const HORIZONS = ['lt-1m', '1m-15m', '1h', '4h-8h', '1d', 'ge-1w', 'mixed'];
const TARGETS = ['direction', 'relative-rank', 'volatility-state', 'carry-spread', 'event-return', 'execution-cost', 'control'];
const CONFIDENCE = ['code', 'record', 'judgement', 'unattributed'];

/** The horizon bucket of a hold in minutes, by the rule in the note of evidence-map.json. */
const holdBucket = (minutes: number) =>
  minutes <= 15 ? '1m-15m' : minutes < 240 ? '1h' : minutes <= 480 ? '4h-8h' : minutes < 7 * 1440 ? '1d' : 'ge-1w';

/** Every fixed hold a cell's evidence states in words, in minutes. A "max" hold and a hold counted in bars are not read. */
const statedHolds = (evidence: string) => {
  const minutes = (value: string, unit: string) => Number(value) * (unit === 'h' ? 60 : 1);
  return [
    ...[...evidence.matchAll(/(?<!max )\b(\d+)(m|h) hold\b/g)].map((m) => minutes(m[1], m[2])),
    ...[...evidence.matchAll(/\bhold (\d+)(m|h)\b/g)].map((m) => minutes(m[1], m[2])),
    ...[...evidence.matchAll(/(\d+)-day holds?/g)].map((m) => Number(m[1]) * 1440),
    ...[...evidence.matchAll(/\bexit (?:at )?(\d+)(m|h)\b/g)].map((m) => minutes(m[1], m[2])),
  ];
};

/**
 * Every cell of every entry as written out from the file: input, horizon, target, trials, confidence, the first
 * eight hex digits of the sha256 of its evidence string and, where the cell has one, its also_reads. A swap of two cells, a move of trials, a changed label or a
 * changed citation fails here. An intended edit of the map must edit this table in the same commit.
 */
const PINNED: Record<string, string[]> = {
  'baseline-2026-10-18': [
    'price-ohlcv 1h direction 84 judgement 4b519dad',
    'price-ohlcv 1h direction 230 record 15486466',
    'composite 1h direction 22 judgement 0c059db0',
    'price-ohlcv 4h-8h direction 60 judgement e8754fe6',
    'price-ohlcv 4h-8h direction 166 record 1042a898',
    'composite 4h-8h direction 8 judgement 385c51e6',
    'price-ohlcv 1m-15m direction 84 judgement 1acae4e5',
    'price-ohlcv 1m-15m direction 233 record c109ea97',
    'composite 1m-15m direction 21 judgement 12a86542',
    'composite 1h direction 1 judgement b0628194',
    'composite 4h-8h direction 1 judgement 78bc6b6b',
    'composite 1m-15m direction 1 judgement 1bdb14fa',
    'options-flow 1h direction 74 judgement ea73bbc2',
    'volatility 1h direction 62 record ec436847 also:options-flow',
    'volatility 1h direction 22 judgement 62d4ee6a also:options-flow',
    'composite 1h direction 24 record c3352db8 also:options-flow',
    'options-flow 4h-8h direction 74 judgement 8cb31172',
    'volatility 4h-8h direction 54 record 0a23ae4c also:options-flow',
    'volatility 4h-8h direction 18 judgement ccdc5769 also:options-flow',
    'composite 4h-8h direction 24 record 04a03e9e also:options-flow',
    'volatility 1m-15m direction 62 record 00ab9a21 also:options-flow',
    'composite 1m-15m direction 24 record 6e5da0b4 also:options-flow',
    'options-flow 1m-15m direction 56 judgement 19d2ae40',
    'volatility 1m-15m direction 22 judgement 2566ff17 also:options-flow',
    'composite mixed direction 485 unattributed 0c848423',
    'order-book-quotes 4h-8h direction 8 judgement a2a1e318',
    'open-interest-positioning 1d direction 8 judgement 589c4d64',
    'funding-premium ge-1w carry-spread 7 judgement fd7b4a90',
    'price-ohlcv ge-1w direction 4 code 2771c951',
    'price-ohlcv 1d direction 10 code 24d6b205',
    'volume-taker-flow 1d relative-rank 1 code 11ea6e7b',
    'volume-taker-flow ge-1w relative-rank 2 code b223417f',
    'composite 1h event-return 1 code 6ed83f1f',
    'funding-premium 1h event-return 1 code 70279c66',
    'volume-taker-flow 1h event-return 1 judgement e2a8eb82',
    'composite 4h-8h event-return 1 code 7fb7b3c3',
    'funding-premium 4h-8h event-return 1 code 7dad76cb',
    'volume-taker-flow 4h-8h event-return 1 judgement cd4116d7',
    'composite 1d event-return 1 code 774ebf2c',
    'funding-premium 1d event-return 1 code 9b2e3d10',
    'volume-taker-flow 1d event-return 1 judgement 78790f02',
    'trades-tape 1h direction 4 judgement 3cd096b8',
    'trades-tape 4h-8h direction 12 judgement e32fc775',
    'trades-tape 1d direction 6 judgement 26126e6c',
    'trades-tape 1h control 1 judgement 0dc95b44',
    'trades-tape 4h-8h control 4 judgement 532c473c',
    'trades-tape 1d control 2 judgement 2388783b',
    'volume-taker-flow 1m-15m direction 10 code cd0e0ccf',
    'funding-premium 1m-15m direction 17 code b430d747',
    'open-interest-positioning 1m-15m direction 20 code 4f446091',
    'volume-taker-flow 1h direction 8 code a97c61f9',
    'funding-premium 1h direction 16 code dc6f3138',
    'open-interest-positioning 1h direction 20 code 2bd17435',
    'composite 1h direction 27 record 4d50bf40',
    'composite 4h-8h direction 27 record 5d888b11',
    'composite 4h-8h relative-rank 13 record eeaac107',
    'composite 1d relative-rank 1 record 90bdb98d',
    'composite 4h-8h relative-rank 14 code 96b98dc4',
    'composite 1m-15m relative-rank 2 code fcaad760',
    'composite 1h relative-rank 1 code 0ec3051a',
    'composite 1d relative-rank 1 code 8594f157',
    'volatility 4h-8h relative-rank 1 code 732c5741',
    'open-interest-positioning 4h-8h relative-rank 1 code 93527c46',
  ],
  'next-version-r1': [
    'composite 1d direction 4 code 8e9b498a',
    'composite ge-1w relative-rank 12 code a69a79a6',
    'price-ohlcv 1d direction 4 judgement d1127701',
  ],
  'next-version-r2': [
    'funding-premium 1d relative-rank 2 judgement ccf3662a',
    'funding-premium ge-1w relative-rank 2 judgement 9b9c26e9',
    'price-ohlcv 1d relative-rank 3 code 3953206a',
    'price-ohlcv ge-1w relative-rank 3 code e82432ff',
  ],
  'round3-lab-v4-preview': [
    'composite 4h-8h direction 3 code 7cede2b0',
    'composite 4h-8h direction 2 judgement f01eee55',
  ],
  'scalp-s1-r': [
    'price-ohlcv 1m-15m direction 4 code 292d6d07',
    'composite 1m-15m direction 2 code aaa26898',
    'price-ohlcv 1h direction 4 code 3dc79d2a',
    'composite 1h direction 2 code aa570e1f',
  ],
  'round4-controls': [
    'synthetic-control 4h-8h control 44 code acf60e54',
    'synthetic-control 1d control 8 code 9da0fba6',
  ],
  'round4-retests': [
    'composite 4h-8h relative-rank 1 judgement 2962962a',
    'composite 4h-8h direction 3 judgement 2391a913',
    'composite 1d direction 1 judgement 3106d01e',
    'composite 1h direction 1 judgement b159b7cc',
  ],
  'round4-controls-c4': [
    'synthetic-control 4h-8h control 44 code 810de82d',
    'synthetic-control 1d control 8 code b01bddc0',
  ],
  'round4-retests-c4': [
    'composite 4h-8h relative-rank 1 judgement 2962962a',
    'composite 4h-8h direction 3 judgement 2391a913',
    'composite 1d direction 1 judgement 3106d01e',
    'composite 1h direction 1 judgement b159b7cc',
  ],
  'round4-family-a': [
    'composite 4h-8h direction 33 code e43471b3',
    'composite 1d direction 12 code 62920de4',
  ],
  'round4-family-c': [
    'volatility 1h volatility-state 2 code 93a29d1c',
    'composite 1h volatility-state 1 code 509b29a0',
    'volatility 4h-8h volatility-state 2 code d079d655',
    'composite 4h-8h volatility-state 1 code fdbc4cb5',
    'volatility 1d volatility-state 2 code 9725bc9d',
    'composite 1d volatility-state 1 code e262228c',
  ],
  'round4-family-c-twin': [
    'composite 1h volatility-state 1 record 46aad16a',
  ],
  'round4-family-d': [
    'composite 4h-8h relative-rank 6 code 592c8b23',
    'composite 1d relative-rank 3 code 9026c780',
  ],
  'round4-family-b': [
    'composite 4h-8h direction 9 code c22fc741',
    'composite 1d direction 3 code 90278a2b',
    'price-ohlcv 4h-8h direction 2 code c3c0886e',
    'trades-tape 4h-8h direction 1 judgement f720413a',
    'open-interest-positioning 4h-8h direction 1 code 28e7a3d9',
    'composite 4h-8h direction 2 judgement a5a31ceb',
  ],
  'round4-family-b-noise': [
    'synthetic-control 4h-8h control 8 code 09c6d291',
  ],
  'venue-spread-locked-read': [
    'funding-premium 4h-8h carry-spread 1 judgement 92951e2c also:cross-venue-spread',
  ],
  'lighter-l1': [
    'price-ohlcv 1m-15m direction 216 code 09a16713',
    'price-ohlcv 1h direction 324 code 1626ed0b',
    'price-ohlcv 4h-8h direction 108 code 0a0af425',
    'price-ohlcv 1m-15m direction 108 judgement dbcd853b',
    'price-ohlcv 1h direction 162 judgement 1101aba8',
    'price-ohlcv 4h-8h direction 54 judgement 35d4548d',
    'volume-taker-flow 1m-15m direction 96 code 619edbec',
    'volume-taker-flow 1h direction 144 code 182416d2',
    'volume-taker-flow 4h-8h direction 48 code 554134ec',
    'trades-tape 1m-15m direction 192 judgement 909db970',
    'trades-tape 1h direction 288 judgement dcd7f013',
    'trades-tape 4h-8h direction 96 judgement 45c0ff86',
    'cross-venue-spread 1m-15m direction 72 code 8c32fde3',
    'cross-venue-spread 1h direction 108 code 173bff6d',
    'cross-venue-spread 4h-8h direction 36 code 25a89e35',
    'funding-premium 1m-15m carry-spread 6 code 3720de3f',
    'funding-premium 1h carry-spread 6 code 65d098b0',
  ],
  'horizon-e1': [
    'events-news 4h-8h event-return 2 code ed83d3a4',
    'events-news 1d event-return 2 code a162832d',
  ],
  'horizon-l1': [
    'liquidations 1h event-return 6 code 4c3b9324',
  ],
  'horizon-l1c': [
    'liquidations 1h event-return 1 code 4f16de28',
  ],
  'v9-historical': [
    'price-ohlcv mixed direction 1 record 3aa088d1',
    'price-ohlcv 1h direction 4 judgement e5a41c9f',
    'composite 1h direction 2 judgement 529be323 also:volatility',
    'price-ohlcv 4h-8h direction 4 judgement 50899be7',
    'composite 4h-8h direction 2 judgement 42885302 also:volatility',
    'price-ohlcv 1h direction 1 record 4180280a',
  ],
  'pilot-p1': [
    'price-ohlcv 1d direction 1 code 22bb34fc',
    'composite 1d direction 1 code 464bf3f5',
  ],
  'horizon-f1': [
    'composite lt-1m direction 3 judgement 94064f68 also:order-book-quotes,trades-tape,liquidations',
  ],
  'fast-state-v1': [
    'price-ohlcv 4h-8h direction 10 judgement 1105d12d',
    'composite 4h-8h direction 8 judgement cda2a5f6',
  ],
};

type Cell = {
  input: string;
  horizon: string;
  target: string;
  trials: number;
  confidence: string;
  evidence: string;
  also_reads?: string[];
};
type MapShape = { note: string; entries: { ledgerId: string; trials: number; cells: Cell[] }[] };

const root = join(__dirname, '..', '..');
const sum = (values: number[]) => values.reduce((total, v) => total + v, 0);
const typedMap = map as unknown as MapShape;
const cells = typedMap.entries.flatMap((entry) => entry.cells.map((cell) => ({ ledgerId: entry.ledgerId, ...cell })));

/** The pinned row of a cell: see PINNED. */
const rowOf = (c: Cell) =>
  `${c.input} ${c.horizon} ${c.target} ${c.trials} ${c.confidence} ${createHash('sha256').update(c.evidence).digest('hex').slice(0, 8)}` +
  (c.also_reads && c.also_reads.length > 0 ? ` also:${c.also_reads.join(',')}` : '');

/** The sum of all cells and the sum per entry, from the cells alone (the trials field of an entry is not read). */
const cellTotals = (m: MapShape) => ({
  total: sum(m.entries.flatMap((e) => e.cells.map((c) => c.trials))),
  perEntry: Object.fromEntries(m.entries.map((e) => [e.ledgerId, sum(e.cells.map((c) => c.trials))])),
});

/** Every way the cell sums of a map differ from the ledger: the total, and each entry against its ledger trials. */
const totalProblems = (m: MapShape) => {
  const totals = cellTotals(m);
  const problems: string[] = [];
  if (totals.total !== ledgerTotal()) problems.push(`total ${totals.total} against ${ledgerTotal()}`);
  for (const entry of LEDGER) {
    if (totals.perEntry[entry.id] !== entry.trials) problems.push(`${entry.id} ${totals.perEntry[entry.id]} against ${entry.trials}`);
  }
  return problems;
};

/** The pinned rows of a whole map, per entry. */
const pinnedRows = (m: MapShape) => Object.fromEntries(m.entries.map((e) => [e.ledgerId, e.cells.map(rowOf)]));
const copyOf = () => structuredClone(typedMap);

describe('evidence map', () => {
  it('has one entry for every ledger entry, in ledger order', () => {
    expect(typedMap.entries.map((e) => e.ledgerId)).toEqual(LEDGER.map((e) => e.id));
  });

  it('places every trial of each ledger entry in a cell, no more and no fewer', () => {
    for (const [i, entry] of typedMap.entries.entries()) {
      expect(entry.trials, entry.ledgerId).toBe(LEDGER[i].trials);
      expect(sum(entry.cells.map((c) => c.trials)), entry.ledgerId).toBe(LEDGER[i].trials);
    }
    expect(sum(cells.map((c) => c.trials))).toBe(ledgerTotal());
  });

  it('uses only the fixed vocabulary, whole positive counts and evidence', () => {
    for (const cell of cells) {
      const where = `${cell.ledgerId}: ${cell.evidence}`;
      expect(INPUTS, where).toContain(cell.input);
      for (const also of cell.also_reads ?? []) {
        expect(INPUTS, `${where} also_reads ${also}`).toContain(also);
        expect(also, `${where} also_reads names its own input`).not.toBe(cell.input);
      }
      expect(new Set(cell.also_reads ?? []).size, `${where} also_reads repeats a name`).toBe((cell.also_reads ?? []).length);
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

  it('sums the bracketed part counts of a cell to its trials', () => {
    let checked = 0;
    for (const cell of cells) {
      const parts = [...cell.evidence.matchAll(/(?:^|\| )\[(\d+)\] /g)].map((m) => Number(m[1]));
      if (parts.length === 0) continue;
      checked += 1;
      expect(sum(parts), `${cell.ledgerId}: ${cell.evidence.slice(0, 80)}`).toBe(cell.trials);
    }
    expect(checked).toBeGreaterThan(60);
  });

  it('files a hold stated in the evidence under the horizon the note gives it', () => {
    let checked = 0;
    for (const cell of cells) {
      const holds = statedHolds(cell.evidence);
      for (const [, literal] of cell.evidence.matchAll(/hold bucket (1m-15m|1h|4h-8h|1d|ge-1w)\b/g)) {
        expect(cell.horizon, cell.evidence).toBe(literal);
        checked += 1;
      }
      if (holds.length === 0) continue;
      checked += 1;
      expect([...new Set(holds.map(holdBucket))], `${cell.ledgerId}: ${cell.evidence.slice(0, 120)}`).toEqual([cell.horizon]);
    }
    expect(checked).toBeGreaterThan(30);
  });

  it('pins every cell of every entry', () => {
    expect(Object.keys(PINNED)).toEqual(typedMap.entries.map((e) => e.ledgerId));
    for (const entry of typedMap.entries) {
      expect(entry.cells.map(rowOf), entry.ledgerId).toEqual(PINNED[entry.ledgerId]);
    }
  });

  it('states the filing rules in the note and ties each listed hold to the code', () => {
    const note = typedMap.note;
    for (const phrase of [
      'also_reads',
      'a screen on any of them must count this cell as read',
      'options-flow',
      'Horizon is the decision bar for a family that closes by a time stop',
    ]) {
      expect(note, phrase).toContain(phrase);
    }
    // One row per family: its name, file, the line of its hold grid, and the hold values that line holds. The note must
    // carry exactly the phrase built from the row, so changing a value in the note without the table (or the code) fails.
    const holdFamilies: [string, string, number, number[]][] = [
      ['sweep-reclaim', 'families/sweep-reclaim.ts', 121, [8, 16]],
      ['bos-continuation', 'families/bos-continuation.ts', 103, [16, 32]],
      ['btc-leadlag-continuation', 'families/btc-leadlag-continuation.ts', 56, [2, 4, 8]],
      ['return-reversal', 'strategy-families.ts', 525, [4, 8, 16]],
      ['vwap-fade', 'families/vwap-fade.ts', 48, [8, 16]],
      ['value-area-rejection', 'families/value-area-rejection.ts', 65, [8, 16, 32]],
      ['delta-flow-continuation', 'families/delta-flow-continuation.ts', 47, [8, 16, 32]],
      ['dvol-spike-long', 'families/dvol-spike-long.ts', 42, [8, 16, 32]],
      ['skew-spike-long', 'families/skew-spike-long.ts', 46, [8, 16, 32]],
      ['gamma-regime-reversal', 'families/gamma-regime-reversal.ts', 138, [2, 4]],
    ];
    const words = (values: number[]) => (values.length === 1 ? `${values[0]}` : `${values.slice(0, -1).join(', ')} or ${values[values.length - 1]}`);
    const lineOf = (file: string, line: number) => readFileSync(join(root, 'scripts/research', file), 'utf8').split('\n')[line - 1];
    for (const [family, file, line, values] of holdFamilies) {
      expect(note, family).toContain(`${family} ${words(values)} (scripts/research/${file}:${line}`);
      expect(lineOf(file, line), `${file}:${line}`).toContain(`[${values.join(', ')}]`);
    }
    expect(note).toContain('scripts/research/families/sweep-reclaim.ts:121, and its limit variant at :146');
    expect(lineOf('families/sweep-reclaim.ts', 146)).toContain('[8, 16]');
    // The managed families fix one hold of their base family: (family, line of the fixed hold, hold, bar, line of the base grid).
    const managed: [string, number, number, string, number][] = [
      ['depth-imbalance-fade-managed', 1492, 32, '4h', 1390],
      ['positioning-fade-managed', 1525, 8, '1d', 1173],
    ];
    for (const [family, line, hold, bar, gridLine] of managed) {
      const file = 'scripts/research/strategy-families.ts';
      expect(note, family).toContain(
        `${family} fixed at hold ${hold} on ${bar} bars (${file}:${line}, base grid 8, 16 or 32 at ${file}:${gridLine})`,
      );
      expect(lineOf('strategy-families.ts', line), `${family} fixed hold`).toContain(`hold: ${hold},`);
      expect(lineOf('strategy-families.ts', gridLine), `${family} base grid`).toContain('[8, 16, 32]');
    }
    // control-managed has no time stop (its base rule sets timeStopBars null and exits on the score), so it is not listed.
    expect(note).not.toContain('control-managed');
    expect(readFileSync(join(root, 'src/lib/backtest/strategies/score-threshold.ts'), 'utf8')).toContain('timeStopBars: null');
    expect(note).toContain('scripts/research/trend-sim.ts:165');
    expect(lineOf('trend-sim.ts', 165)).toContain('18th bar after entry');
    expect(note).toContain('scripts/research/snipe.ts:343');
    expect(lineOf('snipe.ts', 343)).toContain("interval: '5m', maxHoldMs: 60 * 60_000");
    expect(note).toContain('scripts/research/snipe.ts:344');
    expect(lineOf('snipe.ts', 344)).toContain("interval: '1h', maxHoldMs: 24 * 60 * 60_000");
    // Every other file and line the note cites exists.
    for (const [, file, line] of note.matchAll(/\b((?:scripts|src)\/[A-Za-z0-9_./-]+\.[a-z]+):(\d+)/g)) {
      expect(readFileSync(join(root, file), 'utf8').split('\n').length, `${file}:${line}`).toBeGreaterThanOrEqual(Number(line));
    }
  });

  it('sums the cells to the ledger total and to each entry', () => {
    expect(totalProblems(typedMap)).toEqual([]);
    expect(cellTotals(typedMap).total).toBe(ledgerTotal());
  });

  it('catches a trial moved from an entry to another entry, removed, or added', () => {
    const moved = copyOf();
    moved.entries[0].cells[0].trials -= 1;
    moved.entries[1].cells[0].trials += 1;
    // The total is unchanged, so only the per-entry check can see it.
    expect(cellTotals(moved).total).toBe(ledgerTotal());
    expect(totalProblems(moved)).toHaveLength(2);

    const removed = copyOf();
    removed.entries[2].cells[0].trials -= 1;
    expect(totalProblems(removed).length).toBeGreaterThanOrEqual(2);

    const added = copyOf();
    added.entries[2].cells[0].trials += 1;
    expect(totalProblems(added).length).toBeGreaterThanOrEqual(2);
  });

  it('catches a trial moved between two cells of one entry through the pinned table', () => {
    const moved = copyOf();
    moved.entries[0].cells[0].trials -= 1;
    moved.entries[0].cells[1].trials += 1;
    // Both sums still equal the ledger, so only the pinned table can see it.
    expect(totalProblems(moved)).toEqual([]);
    expect(pinnedRows(moved)['baseline-2026-10-18']).not.toEqual(PINNED['baseline-2026-10-18']);
  });

  it('keeps cells of one entry with the same input, horizon and target apart by their evidence parts', () => {
    let groups = 0;
    for (const entry of typedMap.entries) {
      const byTriple = new Map<string, Cell[]>();
      for (const c of entry.cells) {
        const key = `${c.input} ${c.horizon} ${c.target}`;
        byTriple.set(key, [...(byTriple.get(key) ?? []), c]);
      }
      for (const [key, same] of byTriple) {
        if (same.length < 2) continue;
        groups += 1;
        const parts = same.flatMap((c) => c.evidence.split(' | ').map((part) => part.replace(/^\[\d+\] /, '')));
        expect(new Set(parts).size, `${entry.ledgerId}: ${key}`).toBe(parts.length);
      }
    }
    expect(groups).toBeGreaterThan(5);
  });

  it('counts the trials of each confidence', () => {
    const totals: Record<string, number> = {};
    for (const cell of cells) totals[cell.confidence] = (totals[cell.confidence] ?? 0) + cell.trials;
    // code: counted from code or a lock. record: stated by a record, including the session 19 run tables.
    expect(totals).toEqual({ code: 1538, record: 950, judgement: 1562, unattributed: 485 });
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
