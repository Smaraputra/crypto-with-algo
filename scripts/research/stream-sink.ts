import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import type { Writable } from 'node:stream';
import zlib from 'node:zlib';

import { syncDir } from './recorder-files';

/**
 * Venue-neutral port of the tape sink (`TapeSink`) for the research stream
 * recorders. Writes hourly gzip JSON Lines files under
 * `<dir>/YYYY-MM-DD/<stream>-HH.jsonl.gz` (UTC), plus append-only `.jsonl`
 * files via `appendLine` and the rewritten `heartbeat.json` in `<dir>`.
 *
 * FILES. A file is written as `<final>.<bootMs>.<seq>.tmp` and published when
 * its hour closes (`lateGraceMs` after the hour ends, so a row stamped just
 * before the hour boundary and produced a moment later still lands in that
 * hour) or on `closeAll`. Publishing never overwrites or modifies an existing
 * file: it hard-links the tmp file to the first free name of
 * `<stream>-HH.jsonl.gz`, `<stream>-HH.part2.jsonl.gz`, `.part3`, ... (a
 * restart inside the hour makes part 2), falling back to a checked rename on
 * filesystems without hard links, then removes the tmp name. Each part is a
 * complete gzip stream. Rows are handed to gzip in batches (every `pushEveryMs`
 * or `pushBytes`), which keeps the number of zlib jobs per second low, and the
 * gzip stream gets a sync flush every `flushEveryMs`, so a crash loses seconds,
 * not the hour. `.tmp` files left by a crash are renamed `<name>.crashed-<ms>`
 * at start, in every dated folder; they are truncated gzip streams.
 *
 * WRITE ERRORS. A write, close, flush-to-disk or publish error marks the
 * stream failed. It is destroyed and closed at once, its tmp file is renamed
 * `<final>.failed-<ms>` (never published, never merged into a good file) and a
 * `write-error` gap is reported from its first row. The stream name is then
 * refused for `retryAfterFailureMs`, after which a second `write-error` gap
 * covers that wait and the next row opens a new part. `closeAll` always
 * resolves. At start, a leftover `.tmp` (a crash) is reported as a
 * `crashed-file` gap and only then renamed `.crashed-<ms>`, so a crash between
 * the two repeats the report rather than losing it. A tmp file with a link
 * count above 1 means a crash between link and unlink: the data is already
 * published and the leftover name is just removed.
 * A failed file is renamed only after its first gap line is on disk. If that
 * line cannot be written it keeps its `.tmp` name, and the next start reports it.
 * Once a file is linked under its published name the data is published: a tmp name that then cannot be
 * removed is only logged (`tmp-unlink-error`), and the next start removes it.
 *
 * HOURS. A row goes to the file of its own hour. When that hour was already
 * published (a backward clock step, or a row stamped before a slow call
 * ended), it opens a new part. Publishing never overwrites, so nothing is
 * dropped for being late.
 *
 * DURABILITY. A file is flushed to disk before it is published, every appended
 * line and every heartbeat is flushed to disk, and a torn last line left by a
 * crash is ended before the next append. A line that cannot be written is
 * passed to `onLineError`.
 *
 * BACKPRESSURE. Rows are only queued in memory while a stream can take them.
 * Once the bytes buffered for a stream reach `maxBufferBytes`, rows for that
 * stream are refused and counted in `dropped` (other streams are unaffected).
 * A drop episode is reported once, when rows are accepted again or when the
 * stream closes, as a `backpressure` gap naming the `stream`.
 *
 * DISK FLOOR. The volume may be shared with other services. Free space is
 * read with `statfs` before the first write, once a minute and when a new hour
 * file opens. Below `minFreeBytes` no row is written, and when space returns
 * (5% above the floor) one `disk-floor` gap is reported for the span.
 *
 * ONE WRITER. `claimFolder` writes `writer.json` (host name, pid, start) before
 * anything else touches the folder, and refuses to start while another live
 * writer holds it, so a second process (a smoke test, a second container) can
 * never rename the first one's open hour files. Recovery also leaves alone a
 * `.tmp` file that is still growing. See `claimFolder` for how a stale claim of a
 * dead container is told from a live one.
 *
 * UNSETTLED. `unsettledSince` is the start of the earliest span whose rows are
 * being lost and that no gap line covers yet. A caller that records how far it
 * vouches for the data must not go past it.
 */

const HOUR_MS = 3_600_000;

export const STREAM_NAME = /^[a-z0-9]+(-[a-z0-9]+)*$/;
const LINE_FILE_NAME = /^[a-z0-9-]+\.jsonl$/;
const STREAM_FILE = /^([a-z0-9]+(?:-[a-z0-9]+)*)-(\d{2})\.jsonl\.gz\b/;

export type SinkGapReason = 'backpressure' | 'write-error' | 'disk-floor' | 'crashed-file';

export interface SinkGap {
  reason: SinkGapReason;
  from: number;
  to: number;
  stream?: string;
  file?: string;
}

export type SinkLogFn = (event: string, fields: Record<string, unknown>) => void;

export interface SinkConfig {
  lateGraceMs: number;
  flushEveryMs: number;
  pushEveryMs: number;
  pushBytes: number;
  maxBufferBytes: number;
  gzipLevel: number;
  minFreeBytes: number;
  diskCheckEveryMs: number;
  closeTimeoutMs: number;
  /** After a failed stream, how long its name is refused before a new file is tried. */
  retryAfterFailureMs: number;
  /**
   * A claim or heartbeat older than this is a dead writer's. Three heartbeat intervals (the
   * recorders write one a minute), so one late heartbeat does not hand the folder to a second writer.
   */
  claimStaleAfterMs: number;
  /**
   * Recovery leaves a `.tmp` file alone when it changes within this long: a live writer
   * sync-flushes every `flushEveryMs`, a dead one writes nothing. 0 turns the observation off.
   */
  liveFileWindowMs: number;
}

export const DEFAULT_SINK_CONFIG: SinkConfig = {
  lateGraceMs: 15_000,
  flushEveryMs: 10_000,
  pushEveryMs: 250,
  pushBytes: 64 * 1024,
  maxBufferBytes: 16 * 1024 * 1024,
  gzipLevel: 6,
  minFreeBytes: 60 * 1024 ** 3,
  diskCheckEveryMs: 60_000,
  closeTimeoutMs: 15_000,
  retryAfterFailureMs: 60_000,
  claimStaleAfterMs: 180_000,
  liveFileWindowMs: 15_000,
};

export interface StatfsResult {
  bavail: number | bigint;
  bsize: number | bigint;
}

export interface SinkDeps {
  dir: string;
  now: () => number;
  log: SinkLogFn;
  onGap(gap: SinkGap): void;
  /** A line of a `.jsonl` file could not be written. */
  onLineError?(fileName: string, row: object): void;
  config?: Partial<SinkConfig>;
  openFile?: (file: string) => Writable;
  statfs?: (dir: string) => Promise<StatfsResult>;
  /** Who this writer is, for `claimFolder`. Defaults to this machine's host name and this process. */
  identity?: WriterIdentity;
}

export interface WriterIdentity {
  host: string;
  pid: number;
  /** Whether a process of this host is alive. Defaults to a signal-0 probe. */
  isAlive?: (pid: number) => boolean;
}

/** The content of `writer.json`. */
export interface WriterClaim {
  host: string;
  pid: number;
  /** When this writer took the folder (the sink's clock). */
  t: number;
}

export const WRITER_FILE = 'writer.json';

function processAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    // EPERM: the process exists but belongs to someone else.
    return (err as NodeJS.ErrnoException).code === 'EPERM';
  }
}

interface OpenStream {
  name: string;
  hourStart: number;
  tmpPath: string;
  finalPath: string;
  gz: zlib.Gzip | null;
  out: Writable | null;
  pending: string;
  lastPushAt: number;
  ending: boolean;
  /** Timestamp of the earliest row accepted into this stream. */
  firstRowTs: number | null;
  failure: { at: number; message: string } | null;
  /** Resolves when the file is closed or the stream died. Created with the stream. */
  closed: Promise<void>;
  dropStart: number | null;
  dropped: number;
}

export function hourFilePath(dir: string, name: string, hourStart: number): string {
  const iso = new Date(hourStart).toISOString();
  return path.join(dir, iso.slice(0, 10), `${name}-${iso.slice(11, 13)}.jsonl.gz`);
}

/** `x-12.jsonl.gz` -> `x-12.part2.jsonl.gz`. */
export function partFilePath(finalPath: string, part: number): string {
  return part <= 1 ? finalPath : finalPath.replace(/\.jsonl\.gz$/, `.part${part}.jsonl.gz`);
}

export class HourlyGzipSink {
  private readonly cfg: SinkConfig;
  private readonly open = new Map<string, OpenStream>();
  private readonly closing = new Set<Promise<void>>();
  private readonly bootMs: number;
  private fileChain: Promise<void> = Promise.resolve();
  private lastFlushAt = 0;
  private errorsLogged = 0;
  private openSeq = 0;
  /** Failed streams whose rows no gap line covers yet. */
  private readonly failing = new Set<OpenStream>();
  /** Stream names refused after a failure: since when, and when the next file may be tried. */
  private readonly cooling = new Map<string, { since: number; retryAt: number }>();
  /** `.jsonl` files whose last byte this process knows to be a newline. */
  private readonly endedFiles = new Set<string>();
  private lineErrors = 0;

  private diskOk = true;
  private diskFloorSince: number | null = null;
  private freeBytes: number | null = null;
  private lastDiskCheckAt = -Infinity;
  private diskChecking: Promise<void> | null = null;

  accepted = 0;
  /** Rows refused by backpressure or because their stream failed. */
  dropped = 0;
  /** Rows refused while free space was below the floor. */
  diskDropped = 0;

  constructor(private readonly deps: SinkDeps) {
    this.cfg = { ...DEFAULT_SINK_CONFIG, ...deps.config };
    this.bootMs = deps.now();
    this.lastFlushAt = this.bootMs;
  }

  get diskFloorActive(): boolean {
    return !this.diskOk;
  }

  get freeGb(): number | null {
    return this.freeBytes === null ? null : Math.round((this.freeBytes / 1024 ** 3) * 100) / 100;
  }

  /** Rows refused for any reason. */
  get refused(): number {
    return this.dropped + this.diskDropped;
  }

  /** See UNSETTLED in the header. */
  unsettledSince(): number | null {
    const starts: number[] = [];
    if (this.diskFloorSince !== null) starts.push(this.diskFloorSince);
    for (const wait of this.cooling.values()) starts.push(wait.since);
    for (const stream of this.failing) starts.push(lostFrom(stream));
    for (const stream of this.open.values()) if (stream.dropStart !== null) starts.push(stream.dropStart);
    return starts.length > 0 ? Math.min(...starts) : null;
  }

  private relative(file: string): string {
    return path.relative(this.deps.dir, file).split(path.sep).join('/');
  }

  /**
   * Handles `.tmp` files a crashed process left behind, in every dated folder.
   * Call before any write. A tmp file that is the same file as a published one
   * in its folder is the remnant of a crash between link and unlink: its data is
   * published, so the name is removed and no gap is reported. A second link
   * alone proves nothing (a backup tool makes one too). Any other tmp file is renamed
   * `<name>.crashed-<ms>` and a `crashed-file` gap covers the hour it held:
   * from its first readable row (else the hour start) to the earlier of the
   * previous heartbeat and the hour end. Old `.merge` leftovers are renamed
   * without a gap.
   */
  async recoverStale(): Promise<string[]> {
    const now = this.deps.now();
    const recovered: string[] = [];
    let days: string[];
    try {
      days = (await fs.promises.readdir(this.deps.dir)).filter((n) => /^\d{4}-\d{2}-\d{2}$/.test(n));
    } catch {
      return recovered;
    }
    const previousBeat = days.length > 0 ? await this.readHeartbeat() : null;
    const growing = await this.findGrowingTmpFiles(days);
    for (const day of days) {
      const folder = path.join(this.deps.dir, day);
      let names: string[];
      try {
        names = await fs.promises.readdir(folder);
      } catch {
        continue;
      }
      for (const name of names) {
        const isTmp = name.endsWith('.tmp');
        if (!isTmp && !name.endsWith('.merge')) continue;
        const from = path.join(folder, name);
        if (isTmp && growing.has(from)) {
          // Not a crash leftover: some writer still appends to it. Its hour stays unpublished (rule 5).
          this.deps.log('recover-skipped-live', { file: from });
          continue;
        }
        try {
          if (isTmp && (await this.isPublished(folder, names, from))) {
            await fs.promises.unlink(from);
            this.deps.log('recover-unlinked-published', { file: from });
            continue;
          }
          const to = `${from.replace(/\.(tmp|merge)$/, '')}.crashed-${now}`;
          if (isTmp) {
            const errorsBefore = this.lineErrors;
            await this.reportCrashedFile(day, name, from, to, previousBeat?.t ?? null);
            await this.fileChain;
            if (this.lineErrors > errorsBefore) {
              this.deps.log('recover-deferred', { file: from });
              continue;
            }
          }
          await fs.promises.rename(from, to);
          recovered.push(to);
        } catch (err) {
          this.deps.log('recover-error', { file: from, error: errorText(err) });
        }
      }
    }
    return recovered;
  }

  /**
   * The `.tmp` files that a writer is still appending to. A file written to within `liveFileWindowMs` is
   * looked at again after that long: one that changed in size or time belongs to a live writer. A dead
   * writer's file does not change, so a recorder restarted within seconds of a crash waits this long
   * once and then recovers it as before.
   */
  private async findGrowingTmpFiles(days: readonly string[]): Promise<Set<string>> {
    const live = new Set<string>();
    const window = this.cfg.liveFileWindowMs;
    if (window <= 0) return live;
    const first = new Map<string, { size: number; mtimeMs: number }>();
    for (const day of days) {
      const folder = path.join(this.deps.dir, day);
      let names: string[];
      try {
        names = await fs.promises.readdir(folder);
      } catch {
        continue;
      }
      for (const name of names) {
        if (!name.endsWith('.tmp')) continue;
        const file = path.join(folder, name);
        try {
          const st = await fs.promises.stat(file);
          // The file system's clock is the real one: the injected `now` may be a test's.
          if (Date.now() - st.mtimeMs < window) first.set(file, { size: st.size, mtimeMs: st.mtimeMs });
        } catch {
          // Gone since the folder was listed.
        }
      }
    }
    if (first.size === 0) return live;
    await new Promise<void>((resolve) => setTimeout(resolve, window));
    for (const [file, before] of first) {
      try {
        const st = await fs.promises.stat(file);
        if (st.size !== before.size || st.mtimeMs !== before.mtimeMs) live.add(file);
      } catch {
        // Renamed or removed meanwhile: nothing left to recover under this name.
      }
    }
    return live;
  }

  /**
   * Takes the folder for this writer, or throws when another live writer holds it. Call first, before
   * `recoverStale` or any write. The claim is `writer.json` (host, pid, time), made atomically (a hard link
   * of a finished temp file, so two first-ever claims cannot both succeed).
   *
   * Taking over is allowed when any of these holds, and refused otherwise:
   * - the holder is this very writer (same host and pid), which is a container that restarted with the
   *   same process numbers;
   * - the holder is neither alive by its heartbeat (a heartbeat of its own, not marked `stopped`, younger
   *   than `claimStaleAfterMs`) nor alive by its claim (a claim newer than its last heartbeat, which means
   *   it has not written a first heartbeat yet, and younger than `claimStaleAfterMs`);
   * - the holder is on this host and its pid is gone. A container keeps its host name over a restart, and
   *   the container name is fixed, so a crashed recorder is taken over at once, without waiting for its
   *   heartbeat to age. A stale claim of a dead container therefore never blocks the restart. A
   *   container that is replaced (new host name) after a crash is refused until its predecessor's
   *   heartbeat is `claimStaleAfterMs` old, and the refusal makes the process exit so Docker tries again.
   * A claim of a live writer on this host with another pid is refused: that is a second process.
   * A pid reused by an unrelated process makes a dead holder look alive only until its heartbeat ages out.
   */
  async claimFolder(): Promise<void> {
    const me = this.deps.identity ?? { host: os.hostname(), pid: process.pid };
    const isAlive = me.isAlive ?? processAlive;
    const file = path.join(this.deps.dir, WRITER_FILE);
    await fs.promises.mkdir(this.deps.dir, { recursive: true });
    for (let attempt = 0; attempt < 3; attempt++) {
      const seen = await this.readClaim(file);
      const holder = seen.kind === 'held' ? seen.claim : null;
      if (holder !== null && !(await this.mayTakeOver(holder, me, isAlive))) {
        throw new Error(`another recorder (${holder.host}, pid ${holder.pid}) is writing ${this.deps.dir}`);
      }
      const claim: WriterClaim = { host: me.host, pid: me.pid, t: this.deps.now() };
      const tmp = `${file}.${me.pid}.tmp`;
      const handle = await fs.promises.open(tmp, 'w');
      try {
        await handle.writeFile(JSON.stringify(claim));
        await handle.sync();
      } finally {
        await handle.close();
      }
      try {
        if (seen.kind === 'absent') {
          // Exclusive: of two first-ever claims at once exactly one link succeeds.
          await fs.promises.link(tmp, file);
          await fs.promises.unlink(tmp);
        } else {
          // A stale claim, or a file that cannot be read: replaced.
          await fs.promises.rename(tmp, file);
        }
      } catch (err) {
        await fs.promises.unlink(tmp).catch(() => undefined);
        if ((err as NodeJS.ErrnoException).code === 'EEXIST') continue; // Another writer claimed it first: look again.
        throw err;
      }
      syncDir(this.deps.dir);
      // Two writers that take over the same stale claim at the same moment both rename: the later one wins.
      const after = await this.readClaim(file);
      if (after.kind === 'held' && after.claim.host === claim.host && after.claim.pid === claim.pid && after.claim.t === claim.t) return;
      throw new Error(`another recorder took over ${this.deps.dir} at the same moment`);
    }
    throw new Error(`another recorder keeps claiming ${this.deps.dir}`);
  }

  private async readClaim(file: string): Promise<{ kind: 'absent' } | { kind: 'unreadable' } | { kind: 'held'; claim: WriterClaim }> {
    let text: string;
    try {
      text = await fs.promises.readFile(file, 'utf8');
    } catch (err) {
      return (err as NodeJS.ErrnoException).code === 'ENOENT' ? { kind: 'absent' } : { kind: 'unreadable' };
    }
    try {
      const parsed: unknown = JSON.parse(text);
      if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) return { kind: 'unreadable' };
      const { host, pid, t } = parsed as Record<string, unknown>;
      if (typeof host !== 'string' || typeof pid !== 'number' || typeof t !== 'number') return { kind: 'unreadable' };
      return { kind: 'held', claim: { host, pid, t } };
    } catch {
      return { kind: 'unreadable' };
    }
  }

  private async mayTakeOver(holder: WriterClaim, me: WriterIdentity, isAlive: (pid: number) => boolean): Promise<boolean> {
    if (holder.host === me.host && holder.pid === me.pid) return true;
    const now = this.deps.now();
    const stale = this.cfg.claimStaleAfterMs;
    const beat = await this.readHeartbeat<{ t: number; stopped?: unknown }>();
    const aliveByBeat = beat !== null && beat.stopped !== true && now - beat.t < stale;
    const aliveByClaim = (beat === null || beat.t < holder.t) && now - holder.t < stale;
    if (!aliveByBeat && !aliveByClaim) return true;
    return holder.host === me.host && !isAlive(holder.pid);
  }

  /** True when `tmp` is one file with a published name beside it. */
  private async isPublished(folder: string, names: readonly string[], tmp: string): Promise<boolean> {
    const own = await fs.promises.stat(tmp);
    if (own.nlink < 2) return false;
    for (const name of names) {
      if (!name.endsWith('.jsonl.gz')) continue;
      try {
        const other = await fs.promises.stat(path.join(folder, name));
        if (other.ino === own.ino && other.dev === own.dev) return true;
      } catch {
        // Gone since the folder was listed.
      }
    }
    return false;
  }

  private async reportCrashedFile(day: string, name: string, found: string, crashed: string, beatT: number | null): Promise<void> {
    const m = STREAM_FILE.exec(name);
    if (!m) return;
    const stream = m[1];
    const hourStart = Date.parse(`${day}T${m[2]}:00:00.000Z`);
    if (!Number.isFinite(hourStart)) return;
    const hourEnd = hourStart + HOUR_MS;
    const first = (await this.firstRowTime(found)) ?? hourStart;
    const from = Math.max(hourStart, Math.min(first, hourEnd));
    const to = Math.max(from, Math.min(beatT ?? hourEnd, hourEnd));
    this.deps.onGap({
      reason: 'crashed-file',
      from,
      to,
      stream,
      file: this.relative(crashed),
    });
  }

  /** The `t` of the first row of a (possibly truncated) gzip file, or null if it cannot be read cheaply. */
  private async firstRowTime(file: string): Promise<number | null> {
    let handle: fs.promises.FileHandle | null = null;
    try {
      handle = await fs.promises.open(file, 'r');
      const buf = Buffer.alloc(16 * 1024);
      const { bytesRead } = await handle.read(buf, 0, buf.length, 0);
      if (bytesRead === 0) return null;
      const text = zlib.gunzipSync(buf.subarray(0, bytesRead), { finishFlush: zlib.constants.Z_SYNC_FLUSH }).toString('utf8');
      const line = text.split('\n')[0];
      if (!line) return null;
      const t = (JSON.parse(line) as { t?: unknown }).t;
      return typeof t === 'number' && Number.isFinite(t) ? t : null;
    } catch {
      return null;
    } finally {
      await handle?.close().catch(() => undefined);
    }
  }

  /** Reads free space and updates the disk-floor state. Never throws. */
  checkDisk(): Promise<void> {
    if (this.diskChecking) return this.diskChecking;
    this.lastDiskCheckAt = this.deps.now();
    this.diskChecking = this.doCheckDisk().finally(() => {
      this.diskChecking = null;
    });
    return this.diskChecking;
  }

  private async doCheckDisk(): Promise<void> {
    if (this.cfg.minFreeBytes <= 0) return;
    let free: number;
    try {
      await fs.promises.mkdir(this.deps.dir, { recursive: true });
      const probe = this.deps.statfs ?? ((d: string) => fs.promises.statfs(d));
      const st = await probe(this.deps.dir);
      free = Number(st.bavail) * Number(st.bsize);
      if (!Number.isFinite(free)) throw new Error('statfs returned a non-number');
    } catch (err) {
      // Keep the previous state: a failed probe is not a reason to start or stop writing.
      this.logError('statfs-error', { error: errorText(err) });
      return;
    }
    const now = this.deps.now();
    this.freeBytes = free;
    if (this.diskOk && free < this.cfg.minFreeBytes) {
      this.diskOk = false;
      this.diskFloorSince = now;
      this.deps.log('disk-floor-start', { freeGb: this.freeGb, floorGb: this.cfg.minFreeBytes / 1024 ** 3 });
    } else if (!this.diskOk && free >= this.cfg.minFreeBytes * 1.05) {
      this.endDiskFloor(now);
    }
  }

  private endDiskFloor(now: number): void {
    const from = this.diskFloorSince ?? now;
    this.diskOk = true;
    this.diskFloorSince = null;
    this.deps.log('disk-floor-over', { freeGb: this.freeGb, rowsRefused: this.diskDropped });
    this.deps.onGap({ reason: 'disk-floor', from, to: now });
  }

  /**
   * Queues one row. `ts` picks the hour file. Returns false when the row was
   * refused. Throws if `stream` does not match `STREAM_NAME`.
   */
  write(stream: string, ts: number, row: object): boolean {
    if (!STREAM_NAME.test(stream)) throw new Error('invalid stream name: ' + stream);
    const now = this.deps.now();
    if (!this.diskOk) {
      this.diskDropped++;
      return false;
    }
    const wait = this.cooling.get(stream);
    if (wait) {
      if (now < wait.retryAt) {
        this.dropped++;
        return false;
      }
      this.settleCooling(stream, now);
    }
    const hourStart = Math.floor(ts / HOUR_MS) * HOUR_MS;
    const entry = this.openStream(stream, hourStart, now);
    if (entry.failure || !entry.gz || !entry.out) {
      this.dropped++;
      // A file that fails as it is opened loses this row too, stamped before the failure.
      const opened = this.cooling.get(stream);
      if (opened && ts < opened.since) opened.since = ts;
      return false;
    }
    const buffered =
      entry.pending.length + entry.gz.writableLength + entry.gz.readableLength + entry.out.writableLength;
    if (buffered >= this.cfg.maxBufferBytes) {
      this.dropped++;
      entry.dropped++;
      if (entry.dropStart === null) {
        entry.dropStart = Math.min(ts, now);
        this.deps.log('backpressure-start', { stream });
      }
      return false;
    }
    if (entry.dropStart !== null) {
      this.deps.onGap({ reason: 'backpressure', from: entry.dropStart, to: now, stream });
      this.deps.log('backpressure-over', { stream, dropped: entry.dropped });
      entry.dropStart = null;
      entry.dropped = 0;
    }
    entry.pending += `${JSON.stringify(row)}\n`;
    if (entry.firstRowTs === null || ts < entry.firstRowTs) entry.firstRowTs = ts;
    this.accepted++;
    if (entry.pending.length >= this.cfg.pushBytes) this.push(entry, now);
    return true;
  }

  /** Pushes due batches, closes streams whose hour is over, sync-flushes on a schedule, checks the disk. */
  tick(now: number): void {
    for (const stream of this.open.values()) {
      if (!stream.ending && stream.pending && now - stream.lastPushAt >= this.cfg.pushEveryMs) this.push(stream, now);
    }
    for (const stream of [...this.open.values()]) {
      if (!stream.ending && stream.hourStart + HOUR_MS + this.cfg.lateGraceMs <= now) this.beginClose(stream);
    }
    for (const [name, wait] of this.cooling) if (now >= wait.retryAt) this.settleCooling(name, now);
    if (now - this.lastFlushAt >= this.cfg.flushEveryMs) {
      this.lastFlushAt = now;
      for (const stream of this.open.values()) {
        if (!stream.ending && !stream.failure) stream.gz?.flush(zlib.constants.Z_SYNC_FLUSH);
      }
    }
    if (now - this.lastDiskCheckAt >= this.cfg.diskCheckEveryMs) void this.checkDisk();
  }

  /** Closes and publishes every open file, and waits for the line and heartbeat writes. Always resolves. */
  async closeAll(): Promise<void> {
    for (const stream of [...this.open.values()]) if (!stream.ending) this.beginClose(stream);
    await Promise.all([...this.closing]);
    for (const name of [...this.cooling.keys()]) this.settleCooling(name, this.deps.now());
    if (!this.diskOk && this.diskFloorSince !== null) {
      // The span is still open at shutdown: report it up to now.
      const now = this.deps.now();
      this.deps.onGap({ reason: 'disk-floor', from: this.diskFloorSince, to: now });
      this.diskFloorSince = now;
    }
    await this.fileChain;
  }

  /** Resolves when every line and heartbeat queued so far has been written or has failed. */
  drain(): Promise<void> {
    return this.fileChain;
  }

  /** Appends one JSON line to `<dir>/<fileName>` (not gzipped) through the serialised file chain. */
  appendLine(fileName: string, row: object): void {
    if (!LINE_FILE_NAME.test(fileName)) throw new Error('invalid line file name: ' + fileName);
    const file = path.join(this.deps.dir, fileName);
    this.enqueueFile(
      async () => {
        await fs.promises.mkdir(this.deps.dir, { recursive: true });
        const handle = await fs.promises.open(file, 'a+');
        try {
          if (!this.endedFiles.has(fileName)) {
            // A crash can leave a line without its newline: end it, so this row starts its own line.
            const { size } = await handle.stat();
            const last = Buffer.alloc(1);
            if (size > 0) await handle.read(last, 0, 1, size - 1);
            if (size > 0 && last[0] !== 0x0a) await handle.appendFile('\n');
          }
          await handle.appendFile(`${JSON.stringify(row)}\n`);
          await handle.sync();
          this.endedFiles.add(fileName);
        } finally {
          await handle.close();
        }
      },
      'line-write-error',
      () => {
        this.endedFiles.delete(fileName);
        this.lineErrors++;
        this.deps.onLineError?.(fileName, row);
      }
    );
  }

  /**
   * Rewrites heartbeat.json atomically. A function is called when its turn in
   * the file chain comes, so it can take into account whether earlier lines
   * were written. `onResult` is told whether this write reached the disk.
   */
  writeHeartbeat(heartbeat: { t: number } | (() => { t: number }), onResult?: (ok: boolean) => void): void {
    const file = path.join(this.deps.dir, 'heartbeat.json');
    this.enqueueFile(async () => {
      const value = typeof heartbeat === 'function' ? heartbeat() : heartbeat;
      await fs.promises.mkdir(this.deps.dir, { recursive: true });
      const tmp = `${file}.tmp`;
      const handle = await fs.promises.open(tmp, 'w');
      try {
        await handle.writeFile(JSON.stringify(value));
        await handle.sync();
      } finally {
        await handle.close();
      }
      await fs.promises.rename(tmp, file);
      syncDir(this.deps.dir);
      onResult?.(true);
    }, 'heartbeat-write-error', () => onResult?.(false));
  }

  /** The previous process's last heartbeat, or null when absent, unreadable, or lacking numeric `t`. */
  async readHeartbeat<T extends { t: number }>(): Promise<T | null> {
    try {
      const parsed: unknown = JSON.parse(await fs.promises.readFile(path.join(this.deps.dir, 'heartbeat.json'), 'utf8'));
      if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) return null;
      const t = (parsed as { t?: unknown }).t;
      return typeof t === 'number' && Number.isFinite(t) ? (parsed as T) : null;
    } catch {
      return null;
    }
  }

  // --- Internals -----------------------------------------------------------

  private enqueueFile(task: () => Promise<void>, event: string, onError?: () => void): void {
    this.fileChain = this.fileChain.then(task).catch((err) => {
      this.logError(event, { error: errorText(err) });
      onError?.();
    });
  }

  /** The first twenty errors are logged, then every hundredth, so a long failure stays visible. */
  private logError(event: string, fields: Record<string, unknown>): void {
    this.errorsLogged++;
    if (this.errorsLogged <= 20 || this.errorsLogged % 100 === 0) {
      this.deps.log(event, { ...fields, errorsSoFar: this.errorsLogged });
    }
  }

  /** Ends the wait after a failure: the rows refused during it are reported. */
  private settleCooling(name: string, now: number): void {
    const wait = this.cooling.get(name);
    if (!wait) return;
    this.cooling.delete(name);
    this.deps.onGap({ reason: 'write-error', from: wait.since, to: now, stream: name });
  }

  private push(stream: OpenStream, now: number): void {
    if (!stream.pending || !stream.gz || stream.failure) return;
    const text = stream.pending;
    stream.pending = '';
    stream.lastPushAt = now;
    stream.gz.write(text);
  }

  private openStream(name: string, hourStart: number, now: number): OpenStream {
    const key = `${name}|${hourStart}`;
    const existing = this.open.get(key);
    if (existing) return existing;
    // A new hour file: refresh the free-space reading (used from the next row on).
    if (now - this.lastDiskCheckAt > 5_000) void this.checkDisk();

    const finalPath = hourFilePath(this.deps.dir, name, hourStart);
    let resolveClosed: () => void = () => undefined;
    const stream: OpenStream = {
      name,
      hourStart,
      tmpPath: `${finalPath}.${this.bootMs}.${++this.openSeq}.tmp`,
      finalPath,
      gz: null,
      out: null,
      pending: '',
      lastPushAt: now,
      ending: false,
      firstRowTs: null,
      failure: null,
      closed: new Promise<void>((resolve) => {
        resolveClosed = resolve;
      }),
      dropStart: null,
      dropped: 0,
    };
    this.open.set(key, stream);
    try {
      fs.mkdirSync(path.dirname(finalPath), { recursive: true });
      const out = this.deps.openFile ? this.deps.openFile(stream.tmpPath) : fs.createWriteStream(stream.tmpPath);
      const gz = zlib.createGzip({ level: this.cfg.gzipLevel });
      // Listeners go on at creation, so an error or close at any moment is seen.
      const fail = (err: unknown) => this.fail(stream, err);
      out.on('error', fail);
      gz.on('error', fail);
      out.on('close', () => {
        if (!stream.ending && !stream.failure) this.fail(stream, new Error('output closed early'));
        resolveClosed();
      });
      gz.pipe(out);
      stream.out = out;
      stream.gz = gz;
    } catch (err) {
      this.fail(stream, err);
      resolveClosed();
    }
    return stream;
  }

  private fail(stream: OpenStream, err: unknown): void {
    if (!stream.failure) {
      stream.failure = { at: this.deps.now(), message: errorText(err) };
      stream.pending = '';
      this.failing.add(stream);
      this.logError('sink-error', { file: stream.tmpPath, error: stream.failure.message });
    }
    stream.gz?.unpipe();
    stream.gz?.destroy();
    stream.out?.destroy();
    // A stream that fails while it is being written is closed and reported at once, and its name waits.
    if (!stream.ending) {
      const { at } = stream.failure;
      if (!this.cooling.has(stream.name)) this.cooling.set(stream.name, { since: at, retryAt: at + this.cfg.retryAfterFailureMs });
      this.beginClose(stream);
    }
  }

  private beginClose(stream: OpenStream): void {
    this.open.delete(`${stream.name}|${stream.hourStart}`);
    stream.ending = true;
    const promise = this.finish(stream)
      .catch((err) => this.deps.log('sink-close-error', { file: stream.tmpPath, error: errorText(err) }))
      .finally(() => this.closing.delete(promise));
    this.closing.add(promise);
  }

  private async finish(stream: OpenStream): Promise<void> {
    if (stream.dropStart !== null) {
      this.deps.onGap({ reason: 'backpressure', from: stream.dropStart, to: this.deps.now(), stream: stream.name });
      stream.dropStart = null;
    }
    if (!stream.failure && stream.gz) {
      if (stream.pending) this.push(stream, this.deps.now());
      stream.gz.end();
    }
    let timer: ReturnType<typeof setTimeout> | undefined;
    const timeout = new Promise<'timeout'>((resolve) => {
      timer = setTimeout(() => resolve('timeout'), this.cfg.closeTimeoutMs);
    });
    const outcome = await Promise.race([stream.closed.then(() => 'closed' as const), timeout]);
    if (timer) clearTimeout(timer);
    if (outcome === 'timeout' && !stream.failure) this.fail(stream, new Error('close timed out'));

    if (stream.failure) {
      await this.quarantine(stream);
      return;
    }
    try {
      const target = await this.publish(stream);
      if (target !== stream.finalPath) this.deps.log('part-file', { file: target });
    } catch (err) {
      this.fail(stream, err);
      await this.quarantine(stream);
    }
  }

  /** A failed stream's file is never published: it is kept as `.failed-<ms>` and the span is reported. */
  private async quarantine(stream: OpenStream): Promise<void> {
    const now = this.deps.now();
    const failure = stream.failure as { at: number; message: string };
    const failed = `${stream.finalPath}.failed-${now}`;
    const errorsBefore = this.lineErrors;
    // None of this stream's rows are published, so the span starts at its first row, not at the failure.
    this.deps.onGap({
      reason: 'write-error',
      from: lostFrom(stream),
      to: now,
      stream: stream.name,
      file: this.relative(failed),
    });
    // The file keeps its .tmp name until the report is on disk, so a lost report is made again at the next start.
    await this.fileChain;
    let kept: string | null = null;
    if (this.lineErrors === errorsBefore) {
      try {
        await fs.promises.rename(stream.tmpPath, failed);
        kept = failed;
      } catch {
        // Nothing was written, or the file is gone.
      }
    }
    this.deps.log('stream-failed', { file: stream.finalPath, error: failure.message, kept });
    this.failing.delete(stream);
  }

  /** Hard-links tmp to the first free `-HH`, `-HH.part2`, ... name and removes the tmp name. Never overwrites. */
  private async publish(stream: OpenStream): Promise<string> {
    // Throws when the file has vanished, which is a failed publish like any other.
    const handle = await fs.promises.open(stream.tmpPath, 'r+');
    try {
      await handle.sync();
    } finally {
      await handle.close();
    }
    for (let part = 1; part < 1_000; part++) {
      const target = partFilePath(stream.finalPath, part);
      try {
        await fs.promises.link(stream.tmpPath, target);
      } catch (err) {
        const code = (err as NodeJS.ErrnoException).code;
        if (code === 'EEXIST') continue;
        // A filesystem without hard links: fall back to a checked rename.
        let exists = true;
        try {
          await fs.promises.stat(target);
        } catch {
          exists = false;
        }
        if (exists) continue;
        await fs.promises.rename(stream.tmpPath, target);
        syncDir(path.dirname(target));
        return target;
      }
      // The link made the data published. A tmp name that cannot be removed now is a log line, not a loss:
      // failing here would report a published hour as lost and rename the same file a second time.
      // The next start removes the leftover name, because it is one file with a published name.
      syncDir(path.dirname(target));
      await fs.promises
        .unlink(stream.tmpPath)
        .catch((err) => this.deps.log('tmp-unlink-error', { file: stream.tmpPath, error: errorText(err) }));
      return target;
    }
    throw new Error(`no free part name for ${stream.finalPath}`);
  }
}

/** The start of the span lost with a failed stream: its first row, or the failure when it had none. */
function lostFrom(stream: OpenStream): number {
  const at = stream.failure?.at ?? 0;
  return Math.min(stream.firstRowTs ?? at, at);
}

function errorText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}
