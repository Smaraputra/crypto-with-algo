// @vitest-environment node
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, realpathSync, rmSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { gunzipSync } from 'node:zlib';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { publishGzipLines, snapshotRelPathIn, syncDir } from './recorder-files';

const linkFailure = vi.hoisted(() => ({ error: null as Error | null }));
/** Every path opened for reading, which is how a folder is opened to sync it. */
const opened = vi.hoisted(() => [] as string[]);
vi.mock('node:fs', async (importOriginal) => {
  const actual = await importOriginal<typeof import('node:fs')>();
  return {
    ...actual,
    openSync: (...args: Parameters<typeof actual.openSync>) => {
      if (args[1] === 'r') opened.push(String(args[0]));
      return actual.openSync(...args);
    },
    linkSync: (from: string, to: string) => {
      if (linkFailure.error) throw linkFailure.error;
      actual.linkSync(from, to);
    },
  };
});

const tempDirs: string[] = [];
function makeTempDir(): string {
  const dir = mkdtempSync(join(tmpdir(), 'recorder-files-'));
  tempDirs.push(dir);
  return dir;
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop();
    if (dir) rmSync(dir, { recursive: true, force: true });
  }
  linkFailure.error = null;
});

describe('recorder-files', () => {
  it('snapshotRelPathIn formats the UTC day folder and file name', () => {
    expect(snapshotRelPathIn('x-snapshots', Date.UTC(2026, 10, 29, 8, 52, 3))).toBe('x-snapshots/2026-11-29/2026-11-29T08-52-03Z.jsonl.gz');
    expect(snapshotRelPathIn('y', Date.UTC(2027, 0, 1, 0, 0, 0))).toBe('y/2027-01-01/2027-01-01T00-00-00Z.jsonl.gz');
  });

  it('publishGzipLines writes private gzipped lines and leaves no temp file', () => {
    const dir = makeTempDir();
    const path = join(dir, 'a', 'b', 'one.jsonl.gz');
    publishGzipLines(path, ['{"a":1}', '{"b":2}']);

    expect(gunzipSync(readFileSync(path)).toString('utf8')).toBe('{"a":1}\n{"b":2}\n');
    expect(statSync(path).mode & 0o777).toBe(0o600);
    expect(statSync(path).nlink).toBe(1);
    expect(statSync(dirname(path)).mode & 0o777).toBe(0o700);
    expect(statSync(join(dir, 'a')).mode & 0o777).toBe(0o700);
    expect(readdirSync(dirname(path))).toEqual(['one.jsonl.gz']);
  });

  it('publishGzipLines never replaces an existing file and cleans up after the refusal', () => {
    const dir = makeTempDir();
    const path = join(dir, 'one.jsonl.gz');
    publishGzipLines(path, ['first']);
    const before = readFileSync(path);

    expect(() => publishGzipLines(path, ['second', 'third'])).toThrow('snapshot exists: ' + path);
    expect(readFileSync(path).equals(before)).toBe(true);
    expect(gunzipSync(readFileSync(path)).toString('utf8')).toBe('first\n');
    expect(readdirSync(dir)).toEqual(['one.jsonl.gz']);
  });

  it('syncs every folder it created and the folder that holds the first of them', () => {
    const dir = makeTempDir();
    opened.length = 0;
    publishGzipLines(join(dir, 'a', 'b', 'one.jsonl.gz'), ['x']);
    expect([...new Set(opened)].sort()).toEqual([dir, join(dir, 'a'), join(dir, 'a', 'b')]);
    // Nothing new was created: only the file's own folder.
    opened.length = 0;
    publishGzipLines(join(dir, 'a', 'b', 'two.jsonl.gz'), ['y']);
    expect(opened).toEqual([join(dir, 'a', 'b')]);
  });

  // A wrong walk up from a relative path never ends, so this test hangs instead of failing.
  it('ends the folder sync for a relative path whose first new folder has a one letter name', () => {
    const dir = realpathSync(makeTempDir());
    const before = process.cwd();
    process.chdir(dir);
    try {
      opened.length = 0;
      publishGzipLines(join('o', 'p', 'one.jsonl.gz'), ['x']);
    } finally {
      process.chdir(before);
    }
    expect([...new Set(opened)].sort()).toEqual([dir, join(dir, 'o'), join(dir, 'o', 'p')]);
  });

  it('syncDir never throws, also for a folder that is not there', () => {
    const dir = makeTempDir();
    expect(() => syncDir(dir)).not.toThrow();
    expect(() => syncDir(join(dir, 'missing'))).not.toThrow();
  });

  it('publishGzipLines rethrows a failed publish and removes its temp file', () => {
    const dir = makeTempDir();
    const path = join(dir, 'one.jsonl.gz');
    linkFailure.error = Object.assign(new Error('no permission'), { code: 'EACCES' });
    expect(() => publishGzipLines(path, ['x'])).toThrow('no permission');
    expect(readdirSync(dir)).toEqual([]);

    // A folder in the place of the final name is refused too, and nothing is left behind.
    linkFailure.error = null;
    const taken = join(dir, 'taken');
    mkdirSync(taken);
    expect(() => publishGzipLines(taken, ['x'])).toThrow();
    expect(readdirSync(dir)).toEqual(['taken']);
    expect(readdirSync(taken)).toEqual([]);
  });
});
