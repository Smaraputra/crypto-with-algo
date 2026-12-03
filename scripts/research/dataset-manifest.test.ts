// @vitest-environment node
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

import { describe, expect, it } from 'vitest';

import manifest from './dataset-manifest.json';
import { LEDGER } from './ledger';

const KINDS = ['export', 'archive', 'live-record', 'collection', 'derived'];
const HOSTS = ['production', 'research', 'public-source', 'repo', 'workstation'];
const STATUSES = ['held', 'recording', 'planned', 'unknown'];
const datasets = manifest.datasets;
const root = join(__dirname, '..', '..');

/** True when a text names a personal file, an address, a home folder or the folder or name of a private tool. */
const leaks = (text: string) =>
  /Downloads|\/Users\/|\.cl[a]ude|memory\/|cl[a]ude|[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}|\b\d{1,3}(\.\d{1,3}){3}\b/i.test(text);

describe('dataset manifest', () => {
  it('names every dataset once', () => {
    const ids = datasets.map((d) => d.id);
    expect(ids.length).toBeGreaterThan(50);
    expect(new Set(ids).size).toBe(ids.length);
    for (const d of datasets) expect(d.name.length, d.id).toBeGreaterThan(3);
  });

  it('uses only the fixed vocabulary', () => {
    for (const d of datasets) {
      expect(KINDS, d.id).toContain(d.kind);
      expect(STATUSES, d.id).toContain(d.status);
      if (d.location) expect(HOSTS, d.id).toContain(d.location.host);
      expect([true, false, 'partly', null], d.id).toContain(d.rebuildable);
      expect(d.evidence.length, d.id).toBeGreaterThan(0);
    }
  });

  it('says where every held dataset is', () => {
    for (const d of datasets.filter((d) => d.status === 'held')) {
      expect(typeof d.location?.path === 'string' && d.location.path.length > 0, d.id).toBe(true);
    }
  });

  it('links only trial ledger entries that exist', () => {
    const known = new Set(LEDGER.map((e) => e.id));
    for (const d of datasets) for (const id of d.ledgerIds) expect(known.has(id), `${d.id}: ${id}`).toBe(true);
  });

  it('gives a hash with its algorithm, value and coverage, or none', () => {
    for (const d of datasets) {
      if (d.hash === null) continue;
      expect(d.hash.algo.length, d.id).toBeGreaterThan(0);
      expect(d.hash.value, d.id).toMatch(/^[0-9a-f]{8,128}$/);
      expect(d.hash.over.length, d.id).toBeGreaterThan(0);
    }
    const values = datasets.flatMap((d) => (d.hash ? [d.hash.value] : []));
    // The exports that signed locks and the current research name.
    for (const prefix of ['e84cd66dbe01', 'b4c1a0461ca5', '11c87b9c8a97']) {
      expect(values.some((v) => v.startsWith(prefix)), prefix).toBe(true);
    }
  });

  it('holds no personal file, address, home folder or private tool folder, in either research JSON file', () => {
    for (const file of ['dataset-manifest.json', 'evidence-map.json']) {
      expect(leaks(readFileSync(join(__dirname, file), 'utf8')), file).toBe(false);
    }
    // The check itself: each of these must be flagged. The tool name is spelled in two parts so that this file
    // does not carry it.
    const tool = ['cl', 'aude'].join('');
    for (const sample of [
      `~/.${tool}-2/projects/-Users-x-y/memory/note.md:3`,
      '/Users/someone/Documents/GitHub/project/file.ts:1',
      'a folder named memory/ in a project',
      `written by ${tool}`,
      'person@example.com',
      '203.0.113.9',
      '~/Downloads/file.csv',
    ]) {
      expect(leaks(sample), sample).toBe(true);
    }
  });

  it('cites only lines that exist in the tracked files it names', () => {
    // Notes, plans, sessions and files on another branch ("PR 232 branch: ...") are not in this tree.
    let checked = 0;
    for (const d of datasets) {
      for (const evidence of d.evidence) {
        const cited = /^((?:scripts|src|changelogs)\/[A-Za-z0-9_./-]+\.[a-z]+|docker-compose\.server\.yml):(\d+)/.exec(evidence);
        if (!cited) continue;
        checked += 1;
        const path = join(root, cited[1]);
        expect(existsSync(path), `${d.id}: ${cited[1]}`).toBe(true);
        expect(readFileSync(path, 'utf8').split('\n').length, `${d.id}: ${cited[1]}:${cited[2]}`).toBeGreaterThanOrEqual(Number(cited[2]));
      }
    }
    expect(checked).toBeGreaterThan(80);
  });

  it('cites a changelog entry by a heading that exists', () => {
    // A changelog gains lines, so an entry is cited by its heading text, which the line-number check above does not read.
    const changelog = readFileSync(join(root, 'changelogs/CHANGELOG.md'), 'utf8').split('\n');
    let checked = 0;
    for (const d of datasets) {
      for (const evidence of d.evidence) {
        const cited = /^changelogs\/CHANGELOG\.md heading "([^"]+)"/.exec(evidence);
        if (!cited) continue;
        checked += 1;
        expect(changelog, `${d.id}: ${cited[1]}`).toContain(`### ${cited[1]}`);
      }
    }
    expect(checked).toBe(2);
    expect(JSON.stringify(datasets)).not.toMatch(/changelogs\/CHANGELOG\.md:\d+/);
  });

  it('keeps the counts the changelog states', () => {
    const count = (status: string) => datasets.filter((d) => d.status === status).length;
    expect(datasets).toHaveLength(104);
    expect([count('held'), count('recording'), count('planned'), count('unknown')]).toEqual([51, 22, 13, 18]);
    expect(datasets.filter((d) => d.status === 'held' && d.hash === null)).toHaveLength(15);
    const backup = datasets.filter((d) => d.location?.path?.includes('2026-11-22-housekeeping'));
    expect(backup).toHaveLength(12);
    expect(backup.filter((d) => 'was' in (d.location ?? {}))).toHaveLength(7);
  });
});
