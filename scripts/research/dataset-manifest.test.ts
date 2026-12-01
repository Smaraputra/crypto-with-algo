// @vitest-environment node
import { describe, expect, it } from 'vitest';

import manifest from './dataset-manifest.json';
import { LEDGER } from './ledger';

const KINDS = ['export', 'archive', 'live-record', 'collection', 'derived'];
const HOSTS = ['production', 'research', 'public-source', 'repo', 'workstation'];
const STATUSES = ['held', 'recording', 'planned', 'unknown'];
const datasets = manifest.datasets;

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

  it('holds no personal file or address', () => {
    const text = JSON.stringify(manifest);
    expect(text).not.toMatch(/Downloads|[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}|\b\d{1,3}(\.\d{1,3}){3}\b/);
  });
});
