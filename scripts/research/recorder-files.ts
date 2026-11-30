/**
 * Shared file output of the keyless forward recorders (deribit-recorder, okx-recorder).
 *
 * One snapshot is one gzipped JSON Lines file that is written once and never changed. The bytes go
 * to a private temp file that is synced, then a hard link publishes it under its final name. A link
 * fails when the name exists, so an existing snapshot is never replaced, also when two writers
 * race. A leftover `<name>.<pid>.tmp` beside a snapshot is an interrupted run, not a snapshot.
 * The folder is synced after the link, and after the first file of a new folder so are the folders
 * created for it and the one that holds them, best effort, so the new names survive a host crash
 * where the filesystem allows it.
 */

import { closeSync, fsyncSync, linkSync, mkdirSync, openSync, unlinkSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { gzipSync } from 'node:zlib';

/** `<folder>/<YYYY-MM-DD>/<YYYY-MM-DD>T<HH>-<MM>-<SS>Z.jsonl.gz` in UTC. */
export function snapshotRelPathIn(folder: string, ts: number): string {
  const iso = new Date(ts).toISOString();
  const date = iso.slice(0, 10);
  const time = iso.slice(11, 19).replace(/:/g, '-');
  return `${folder}/${date}/${date}T${time}Z.jsonl.gz`;
}

/** Syncs a folder so a new name in it survives a crash. Best effort: not every system allows it. */
export function syncDir(dir: string): void {
  let fd: number;
  try {
    fd = openSync(dir, 'r');
  } catch {
    return;
  }
  try {
    fsyncSync(fd);
  } catch {
    // Some filesystems refuse to sync a folder. The file itself is synced.
  } finally {
    closeSync(fd);
  }
}

/**
 * Writes `lines` (one JSON text each) as a new gzipped JSON Lines file at `finalPath`. Folders are
 * created private (0o700) and the file is private (0o600). Throws `snapshot exists: <path>` when
 * the file is already there, and leaves that file and no temp file behind.
 */
export function publishGzipLines(finalPath: string, lines: string[]): void {
  // Absolute, so the walk up to the first created folder below always ends.
  const folder = resolve(dirname(finalPath));
  const firstCreated = mkdirSync(folder, { recursive: true, mode: 0o700 });
  const compressed = gzipSync(lines.join('\n') + '\n');
  const tmpPath = `${finalPath}.${process.pid}.tmp`;

  const fd = openSync(tmpPath, 'wx', 0o600);
  try {
    try {
      writeFileSync(fd, compressed);
      fsyncSync(fd);
    } finally {
      closeSync(fd);
    }
    linkSync(tmpPath, finalPath);
  } catch (error: unknown) {
    unlinkSync(tmpPath);
    if ((error as NodeJS.ErrnoException).code === 'EEXIST') throw new Error('snapshot exists: ' + finalPath);
    throw error;
  }
  unlinkSync(tmpPath);
  syncDir(folder);
  if (firstCreated === undefined) return;
  for (let made = folder; made.length >= firstCreated.length; made = dirname(made)) syncDir(dirname(made));
}
