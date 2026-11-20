// @vitest-environment node
import { spawn } from 'node:child_process';
import { join } from 'node:path';
import { Writable } from 'node:stream';
import { describe, expect, it } from 'vitest';
import { writeFully } from './write-fully';

describe('writeFully', () => {
  it(
    'delivers 4 MiB through a pipe to a process that exits at once',
    async () => {
      const repoRoot = join(__dirname, '../..');
      const tsxPath = join(repoRoot, 'node_modules/.bin/tsx');
      const fixturePath = join(__dirname, '../__fixtures__/write-fully-exit.ts');

      const child = spawn(tsxPath, [fixturePath, String(4 * 1024 * 1024)], {
        cwd: repoRoot,
        stdio: ['ignore', 'pipe', 'inherit'],
      });

      const chunks: Buffer[] = [];
      child.stdout.on('data', (chunk: Buffer) => {
        chunks.push(chunk);
      });

      const exitCode = await new Promise<number | null>((resolve) => {
        child.on('close', (code) => {
          resolve(code);
        });
      });

      const output = Buffer.concat(chunks);
      expect(exitCode).toBe(0);
      expect(output.length).toBe(4 * 1024 * 1024);
      expect(output.subarray(-4).toString('utf8')).toBe('END\n');
    },
    30000
  );

  it('resolves only after the stream has called back', async () => {
    let release: () => void = () => {};
    const slow = new Writable({
      write(_chunk, _encoding, callback) {
        release = () => callback();
      },
    });

    let resolved = false;
    const promise = writeFully('abc', slow).then(() => {
      resolved = true;
    });

    await new Promise((r) => setTimeout(r, 20));
    expect(resolved).toBe(false);

    release();
    await promise;
    expect(resolved).toBe(true);
  });

  it('rejects on a stream error and absorbs the error event that follows', async () => {
    const broken = new Writable({
      write(_chunk, _encoding, callback) {
        callback(Object.assign(new Error('EPIPE'), { code: 'EPIPE' }));
      },
    });

    await expect(writeFully('abc', broken)).rejects.toThrow('EPIPE');

    // Wait so the stream's own 'error' event has fired (an 'error' event with no listener would make Vitest report an unhandled error and fail the run).
    await new Promise((r) => setTimeout(r, 50));
  });
});
