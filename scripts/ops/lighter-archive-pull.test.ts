// @vitest-environment node
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import {
  chmodSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  realpathSync,
  rmSync,
  statSync,
  symlinkSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';

const SCRIPT = join(__dirname, 'lighter-archive-pull.sh');
const DAYS_TSV = join(__dirname, 'lighter-archive-days.tsv');

interface TestEnv {
  root: string;
  home: string;
  binDir: string;
  srcDir: string;
  destDir: string;
  daysFile: string;
  curlLog: string;
  cleanup: () => void;
}

const activeRoots: string[] = [];

afterEach(() => {
  while (activeRoots.length > 0) {
    const dir = activeRoots.pop();
    if (dir) {
      rmSync(dir, { recursive: true, force: true });
    }
  }
});

function sha256Hex(data: Buffer | string): string {
  return createHash('sha256').update(data).digest('hex');
}

function setupEnv(days: Array<{ date: string; bytes: number }>): TestEnv {
  // The real path: the script works on the real path of its destination (on macOS /var is a link to /private/var).
  const root = realpathSync(mkdtempSync(join(tmpdir(), 'lighter-pull-test-')));
  activeRoots.push(root);
  const home = join(root, 'home');
  const binDir = join(root, 'bin');
  const srcDir = join(root, 'src');
  // The agreed place: $HOME/lighter-archive/<name>. HOME is set to the temp folder by runScript.
  const destDir = join(home, 'lighter-archive', 'e1-2025-01-17_2026-06-30');
  const daysFile = join(root, 'days.tsv');
  const curlLog = join(root, 'curl.log');

  mkdirSync(binDir, { recursive: true });
  mkdirSync(srcDir, { recursive: true });

  const curlStub = `#!${process.execPath}
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');

const args = process.argv.slice(2);
const logFile = process.env.STUB_CURL_LOG;
if (logFile) {
  fs.appendFileSync(logFile, JSON.stringify(args) + '\\n');
  // Is fd 9 the lock file of the run? (an orphaned curl must keep the flock)
  let holdsLock = 0;
  try {
    if (process.env.STUB_LOCK_FILE) {
      holdsLock = fs.fstatSync(9).ino === fs.statSync(process.env.STUB_LOCK_FILE).ino ? 1 : 0;
    }
  } catch (e) {
    holdsLock = 0;
  }
  fs.appendFileSync(logFile + '.lockfd', String(holdsLock) + '\\n');
}

let outPath = '';
let resume = false;
let etagFile = '';
let hdrFile = '';
let ifMatch = '';
let maxFilesize = Infinity;
let head = false;
for (let i = 0; i < args.length; i += 1) {
  if (args[i] === '-o' && i + 1 < args.length) {
    outPath = args[i + 1];
    i += 1;
  } else if (args[i] === '-C' && i + 1 < args.length && args[i + 1] === '-') {
    resume = true;
    i += 1;
  } else if (args[i] === '--etag-save' && i + 1 < args.length) {
    etagFile = args[i + 1];
    i += 1;
  } else if (args[i] === '-D' && i + 1 < args.length) {
    hdrFile = args[i + 1];
    i += 1;
  } else if (args[i] === '-I') {
    head = true;
  } else if (args[i] === '-H' && i + 1 < args.length) {
    const m2 = /^If-Match: (.*)$/.exec(args[i + 1]);
    if (m2) ifMatch = m2[1];
    i += 1;
  } else if (args[i] === '--max-filesize' && i + 1 < args.length) {
    maxFilesize = Number(args[i + 1]);
    i += 1;
  }
}

const url = args[args.length - 1] || '';
const m = /date=(\\d{4}-\\d{2}-\\d{2})\\/trades\\.parquet$/.exec(url);
if (!m) {
  process.stderr.write('stub curl: unexpected URL ' + url + '\\n');
  process.exit(22);
}

const date = m[1];
const srcDir = process.env.STUB_SOURCE_DIR || '';
const srcPath = path.join(srcDir, 'date=' + date + '.trades.parquet');
if (!fs.existsSync(srcPath)) {
  process.stderr.write('stub curl: 404 for ' + date + '\\n');
  process.exit(22);
}

const srcBuf = fs.readFileSync(srcPath);
const etagOverride = path.join(srcDir, 'date=' + date + '.etag');
const md5 = crypto.createHash('md5').update(srcBuf).digest('hex');
const etag = fs.existsSync(etagOverride) ? fs.readFileSync(etagOverride, 'utf8') : '"' + md5 + '"';
const lastModified = 'Wed, 01 Jan 2025 00:00:00 GMT';

function block(status, lines) {
  return 'HTTP/1.1 ' + status + '\\r\\n' + lines.join('\\r\\n') + '\\r\\n\\r\\n';
}
const redirect = process.env.STUB_REDIRECT
  ? block('302 Found', ['Location: https://example.invalid/x', 'Content-Length: 0'])
  : '';

if (head) {
  const lenFile = path.join(srcDir, 'date=' + date + '.headlen');
  const len = fs.existsSync(lenFile) ? Number(fs.readFileSync(lenFile, 'utf8')) : srcBuf.length;
  process.stdout.write(
    redirect +
      block('200 OK', ['Content-Length: ' + len, 'ETag: ' + etag, 'Last-Modified: ' + lastModified]),
  );
  process.exit(0);
}

if (ifMatch && ifMatch !== etag) {
  process.stderr.write('stub curl: 412 precondition failed\\n');
  process.exit(22);
}
if (srcBuf.length > maxFilesize && !process.env.STUB_IGNORE_MAX) {
  process.stderr.write('stub curl: maximum file size exceeded\\n');
  process.exit(63);
}
if (etagFile) fs.writeFileSync(etagFile, etag);
if (!outPath) {
  process.stderr.write('stub curl: missing -o\\n');
  process.exit(2);
}

if (resume && fs.existsSync(outPath)) {
  const curSize = fs.statSync(outPath).size;
  if (curSize > srcBuf.length) {
    process.exit(33);
  }
  fs.appendFileSync(outPath, srcBuf.subarray(curSize));
  if (hdrFile) {
    fs.writeFileSync(
      hdrFile,
      redirect +
        block('206 Partial Content', [
          'Content-Length: ' + (srcBuf.length - curSize),
          'Content-Range: bytes ' + curSize + '-' + (srcBuf.length - 1) + '/' + srcBuf.length,
          'ETag: ' + etag,
          'Last-Modified: ' + lastModified,
        ]),
    );
  }
} else {
  fs.writeFileSync(outPath, srcBuf);
  if (hdrFile) {
    fs.writeFileSync(
      hdrFile,
      redirect +
        block('200 OK', [
          'Content-Length: ' + srcBuf.length,
          'ETag: ' + etag,
          'Last-Modified: ' + lastModified,
        ]),
    );
  }
}
`;

  const dfStub = `#!/bin/sh
echo "Filesystem 1024-blocks Used Available Capacity Mounted on"
echo "/dev/stub 104857600 0 \${STUB_FREE_KB:-10485760} 1% /"
`;

  writeFileSync(join(binDir, 'curl'), curlStub, 'utf8');
  chmodSync(join(binDir, 'curl'), 0o755);
  writeFileSync(join(binDir, 'df'), dfStub, 'utf8');
  chmodSync(join(binDir, 'df'), 0o755);

  const lines = ['# test days', ...days.map((d) => `${d.date}\t${d.bytes}`)];
  writeFileSync(daysFile, `${lines.join('\n')}\n`, 'utf8');

  return {
    root,
    home,
    binDir,
    srcDir,
    destDir,
    daysFile,
    curlLog,
    cleanup: () => rmSync(root, { recursive: true, force: true }),
  };
}

function writeSourceDay(srcDir: string, date: string, content: Buffer): void {
  writeFileSync(join(srcDir, `date=${date}.trades.parquet`), content);
}

function makePayload(tag: string, size: number): Buffer {
  const buf = Buffer.alloc(size);
  const pattern = Buffer.from(`PAR1-${tag}-`);
  for (let i = 0; i < size; i += pattern.length) {
    pattern.copy(buf, i, 0, Math.min(pattern.length, size - i));
  }
  return buf;
}

function runScript(
  env: TestEnv,
  mode: string,
  dest: string,
  extraEnv: Record<string, string> = {},
  opts: { umask?: string } = {},
): { status: number | null; stdout: string; stderr: string; out: string } {
  // A permissive umask for the whole process is set through sh, to show that the script sets its own.
  const cmd = opts.umask ? 'sh' : 'bash';
  const argv = opts.umask
    ? ['-c', `umask ${opts.umask}; exec bash "$@"`, 'sh', SCRIPT, mode, dest]
    : [SCRIPT, mode, dest];
  const res = spawnSync(cmd, argv, {
    env: {
      ...process.env,
      HOME: env.home,
      PATH: `${env.binDir}:${process.env.PATH ?? ''}`,
      DAYS_FILE: env.daysFile,
      MIN_FREE_GB: '1',
      LIGHTER_ARCHIVE_LOCK: 'mkdir',
      STUB_CURL_LOG: env.curlLog,
      STUB_SOURCE_DIR: env.srcDir,
      STUB_FREE_KB: '10485760',
      ...extraEnv,
    },
    encoding: 'utf8',
  });
  const stdout = res.stdout ?? '';
  const stderr = res.stderr ?? '';
  return {
    status: res.status,
    stdout,
    stderr,
    out: `${stdout}${stderr}`,
  };
}

function readCurlCalls(curlLog: string): string[][] {
  if (!existsSync(curlLog)) return [];
  const raw = readFileSync(curlLog, 'utf8').trim();
  if (!raw) return [];
  return raw.split('\n').map((line) => JSON.parse(line) as string[]);
}

function readCurlLockFlags(curlLog: string): string[] {
  const file = `${curlLog}.lockfd`;
  if (!existsSync(file)) return [];
  return readFileSync(file, 'utf8').trim().split('\n');
}

// Final files are mode 400: replace one the way an attacker or a disk fault would, by removing it first.
function rewrite(path: string, data: Buffer | string): void {
  rmSync(path, { force: true });
  writeFileSync(path, data);
}

function modeOf(path: string): number {
  return statSync(path).mode & 0o777;
}

function sourceHeaderRows(destDir: string): string[][] {
  const file = join(destDir, 'SOURCE-HEADERS.tsv');
  if (!existsSync(file)) return [];
  return readFileSync(file, 'utf8')
    .trim()
    .split('\n')
    .filter((l) => l.length > 0)
    .map((l) => l.split('\t'));
}

function md5Hex(data: Buffer): string {
  return createHash('md5').update(data).digest('hex');
}

function stageSources(env: TestEnv, days = THREE_DAYS): Map<string, Buffer> {
  const sources = new Map<string, Buffer>();
  for (const d of days) {
    const buf = makePayload(d.date, d.bytes);
    sources.set(d.date, buf);
    writeSourceDay(env.srcDir, d.date, buf);
  }
  return sources;
}

function lastNonEmptyLine(text: string): string {
  const lines = text.trim().split('\n');
  return lines[lines.length - 1] ?? '';
}

const THREE_DAYS = [
  { date: '2025-01-17', bytes: 1024 },
  { date: '2025-01-18', bytes: 2500 },
  { date: '2025-01-19', bytes: 4096 },
];

describe('lighter-archive-pull.sh', { timeout: 30_000 }, () => {
  it('1. pull downloads every day, writes matching SHA256SUMS, uses expected curl flags, and leaves no lock or part', () => {
    const env = setupEnv(THREE_DAYS);
    const sources = new Map<string, Buffer>();
    for (const d of THREE_DAYS) {
      const buf = makePayload(d.date, d.bytes);
      sources.set(d.date, buf);
      writeSourceDay(env.srcDir, d.date, buf);
    }

    const res = runScript(env, 'pull', env.destDir);
    expect(res.status).toBe(0);
    expect(res.stdout).toContain('days=3 present=0 downloaded=3 failed=0 free_gib=10');
    expect(lastNonEmptyLine(res.stdout)).toBe('PULL_EXIT 0');

    for (const d of THREE_DAYS) {
      const fpath = join(env.destDir, `date=${d.date}.trades.parquet`);
      expect(existsSync(fpath)).toBe(true);
      expect(readFileSync(fpath)).toEqual(sources.get(d.date));
      expect(existsSync(`${fpath}.part`)).toBe(false);
    }
    expect(existsSync(join(env.destDir, '.lock'))).toBe(false);

    const sumsLines = readFileSync(join(env.destDir, 'SHA256SUMS'), 'utf8')
      .trim()
      .split('\n');
    expect(sumsLines).toHaveLength(3);
    for (let i = 0; i < THREE_DAYS.length; i += 1) {
      const d = THREE_DAYS[i];
      const expectedHash = sha256Hex(sources.get(d.date)!);
      expect(sumsLines[i]).toBe(`${expectedHash}  date=${d.date}.trades.parquet`);
    }

    const calls = readCurlCalls(env.curlLog);
    expect(calls).toHaveLength(3);
    for (let i = 0; i < THREE_DAYS.length; i += 1) {
      const d = THREE_DAYS[i];
      const args = calls[i];
      expect(args).toContain('--fail');
      expect(args).toContain('--silent');
      expect(args).toContain('--show-error');
      expect(args).toContain('--location');
      expect(args).not.toContain('-C');
      expect(args).not.toContain('-H');
      expect(args[args.indexOf('--max-filesize') + 1]).toBe(String(d.bytes));
      expect(args[args.indexOf('--etag-save') + 1]).toBe(
        join(env.destDir, `date=${d.date}.trades.parquet.part.etag`),
      );
      const oIdx = args.indexOf('-o');
      expect(args[oIdx + 1]).toBe(join(env.destDir, `date=${d.date}.trades.parquet.part`));
      expect(args[args.length - 1]).toBe(
        `https://aws-public-blockchain.s3.amazonaws.com/v1.1/lighter/core/mainnet/trades/date=${d.date}/trades.parquet`,
      );
    }
  });

  it('2. a second pull makes no curl call and exits 0', () => {
    const env = setupEnv(THREE_DAYS);
    for (const d of THREE_DAYS) {
      writeSourceDay(env.srcDir, d.date, makePayload(d.date, d.bytes));
    }

    const first = runScript(env, 'pull', env.destDir);
    expect(first.status).toBe(0);
    rmSync(env.curlLog, { force: true });

    const second = runScript(env, 'pull', env.destDir);
    expect(second.status).toBe(0);
    expect(second.stdout).toContain('days=3 present=3 downloaded=0 failed=0 free_gib=10');
    expect(lastNonEmptyLine(second.stdout)).toBe('PULL_EXIT 0');
    expect(readCurlCalls(env.curlLog)).toHaveLength(0);
  });

  it('3. a half-written .part is resumed and the final file equals the source', () => {
    const env = setupEnv(THREE_DAYS);
    const sources = new Map<string, Buffer>();
    for (const d of THREE_DAYS) {
      const buf = makePayload(d.date, d.bytes);
      sources.set(d.date, buf);
      writeSourceDay(env.srcDir, d.date, buf);
    }

    mkdirSync(env.destDir, { recursive: true });
    const firstBuf = sources.get(THREE_DAYS[0].date)!;
    writeFileSync(
      join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet.part`),
      firstBuf.subarray(0, 500),
    );
    const etag0 = `"${md5Hex(firstBuf)}"`;
    writeFileSync(join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet.part.etag`), etag0);

    const res = runScript(env, 'pull', env.destDir);
    expect(res.status).toBe(0);
    expect(lastNonEmptyLine(res.stdout)).toBe('PULL_EXIT 0');

    const finalFirst = readFileSync(join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet`));
    expect(finalFirst).toEqual(firstBuf);
    expect(existsSync(join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet.part`))).toBe(false);
    const calls = readCurlCalls(env.curlLog);
    expect(calls[0]).toContain('-C');
    expect(calls[0][calls[0].indexOf('-H') + 1]).toBe(`If-Match: ${etag0}`);
    expect(calls).toHaveLength(3);
  });

  it('4. a short source emits SIZE MISMATCH and keeps its part, a long source is refused by --max-filesize, still download third day, and exit 1', () => {
    const env = setupEnv(THREE_DAYS);
    writeSourceDay(env.srcDir, THREE_DAYS[0].date, makePayload(THREE_DAYS[0].date, 900));
    writeSourceDay(env.srcDir, THREE_DAYS[1].date, makePayload(THREE_DAYS[1].date, 2800));
    const day3Buf = makePayload(THREE_DAYS[2].date, THREE_DAYS[2].bytes);
    writeSourceDay(env.srcDir, THREE_DAYS[2].date, day3Buf);

    const res = runScript(env, 'pull', env.destDir);
    expect(res.status).toBe(1);
    expect(res.out).toContain(`SIZE MISMATCH ${THREE_DAYS[0].date} expected 1024 got 900`);
    // The longer source is refused by --max-filesize before a byte is kept.
    expect(res.out).toContain(`curl failed ${THREE_DAYS[1].date} exit=63`);
    expect(res.stdout).toContain('days=3 present=0 downloaded=1 failed=2');
    expect(lastNonEmptyLine(res.stdout)).toBe('PULL_EXIT 1');

    expect(existsSync(join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet`))).toBe(false);
    expect(existsSync(join(env.destDir, `date=${THREE_DAYS[1].date}.trades.parquet`))).toBe(false);
    expect(existsSync(join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet.part`))).toBe(true);
    expect(
      readFileSync(join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet.part`)).length,
    ).toBe(900);
    expect(existsSync(join(env.destDir, `date=${THREE_DAYS[1].date}.trades.parquet.part`))).toBe(false);
    expect(readFileSync(join(env.destDir, `date=${THREE_DAYS[2].date}.trades.parquet`))).toEqual(
      day3Buf,
    );
  });

  it('5. a failing curl allows other days to complete (exit 1); five consecutive failures stop before the sixth', () => {
    const envOne = setupEnv(THREE_DAYS);
    writeSourceDay(envOne.srcDir, THREE_DAYS[0].date, makePayload(THREE_DAYS[0].date, THREE_DAYS[0].bytes));
    // Day 2 intentionally missing from srcDir -> curl exits 22.
    writeSourceDay(envOne.srcDir, THREE_DAYS[2].date, makePayload(THREE_DAYS[2].date, THREE_DAYS[2].bytes));

    const resOne = runScript(envOne, 'pull', envOne.destDir);
    expect(resOne.status).toBe(1);
    expect(resOne.out).toContain(THREE_DAYS[1].date);
    expect(resOne.out).toContain('22');
    expect(resOne.stdout).toContain('days=3 present=0 downloaded=2 failed=1');
    expect(lastNonEmptyLine(resOne.stdout)).toBe('PULL_EXIT 1');
    expect(existsSync(join(envOne.destDir, `date=${THREE_DAYS[0].date}.trades.parquet`))).toBe(true);
    expect(existsSync(join(envOne.destDir, `date=${THREE_DAYS[1].date}.trades.parquet`))).toBe(false);
    expect(existsSync(join(envOne.destDir, `date=${THREE_DAYS[2].date}.trades.parquet`))).toBe(true);

    const sixDays = [
      { date: '2025-02-01', bytes: 1024 },
      { date: '2025-02-02', bytes: 1024 },
      { date: '2025-02-03', bytes: 1024 },
      { date: '2025-02-04', bytes: 1024 },
      { date: '2025-02-05', bytes: 1024 },
      { date: '2025-02-06', bytes: 1024 },
    ];
    const envSix = setupEnv(sixDays);
    // Only the 6th day exists; the first 5 fail with 22.
    writeSourceDay(envSix.srcDir, sixDays[5].date, makePayload(sixDays[5].date, 1024));

    const resSix = runScript(envSix, 'pull', envSix.destDir);
    expect(resSix.status).toBe(1);
    expect(lastNonEmptyLine(resSix.stdout)).toBe('PULL_EXIT 1');
    const calls = readCurlCalls(envSix.curlLog);
    expect(calls).toHaveLength(5);
    expect(existsSync(join(envSix.destDir, `date=${sixDays[5].date}.trades.parquet`))).toBe(false);
  });

  it('6. disk floor exits 4 with no curl call when free space minus fetch size is below MIN_FREE_GB', () => {
    const env = setupEnv(THREE_DAYS);
    for (const d of THREE_DAYS) {
      writeSourceDay(env.srcDir, d.date, makePayload(d.date, d.bytes));
    }

    // MIN_FREE_GB=2 -> floor = 2097152 KB. Free = 2097152 KB, rem_kb = 1 KB -> projected 2097151 < 2097152.
    const res = runScript(env, 'pull', env.destDir, {
      MIN_FREE_GB: '2',
      STUB_FREE_KB: '2097152',
    });
    expect(res.status).toBe(4);
    expect(res.out).toContain('disk floor');
    expect(res.out).toContain('2097152');
    expect(lastNonEmptyLine(res.stdout)).toBe('PULL_EXIT 4');
    expect(readCurlCalls(env.curlLog)).toHaveLength(0);
    expect(existsSync(join(env.destDir, '.lock'))).toBe(false);
  });

  it('7. day list validation rejects out-of-range, malformed, duplicate, and empty lists with exit 2, no curl call, no dest', () => {
    const invalidCases: Array<{ name: string; content: string }> = [
      { name: 'after LAST_DATE', content: '2026-07-01\t100\n' },
      { name: 'before FIRST_DATE', content: '2025-01-16\t100\n' },
      { name: 'malformed line', content: '2025-01-17 bad\n' },
      { name: 'repeated date', content: '2025-01-17\t100\n2025-01-17\t200\n' },
      { name: 'a third column (rows) is malformed now', content: '2025-01-17\t100\t10\n' },
      { name: 'size zero', content: '2025-01-17\t0\n' },
      { name: 'empty list', content: '# comment only\n' },
    ];

    for (const c of invalidCases) {
      const env = setupEnv(THREE_DAYS);
      writeFileSync(env.daysFile, c.content, 'utf8');
      const res = runScript(env, 'pull', env.destDir);
      expect(res.status, c.name).toBe(2);
      expect(lastNonEmptyLine(res.stdout), c.name).toBe('PULL_EXIT 2');
      expect(readCurlCalls(env.curlLog), c.name).toHaveLength(0);
      expect(existsSync(env.destDir), c.name).toBe(false);

      const vRes = runScript(env, 'verify', env.destDir);
      expect(vRes.status, `${c.name} verify`).toBe(2);
      expect(readCurlCalls(env.curlLog), `${c.name} verify`).toHaveLength(0);
      expect(existsSync(env.destDir), `${c.name} verify`).toBe(false);
    }
  });

  it('8. existing lock exits 3, makes no curl call, and leaves the lock intact', () => {
    const env = setupEnv(THREE_DAYS);
    for (const d of THREE_DAYS) {
      writeSourceDay(env.srcDir, d.date, makePayload(d.date, d.bytes));
    }
    const lockDir = join(env.destDir, '.lock');
    mkdirSync(lockDir, { recursive: true });

    const res = runScript(env, 'pull', env.destDir);
    expect(res.status).toBe(3);
    expect(res.out).toContain(lockDir);
    expect(lastNonEmptyLine(res.stdout)).toBe('PULL_EXIT 3');
    expect(readCurlCalls(env.curlLog)).toHaveLength(0);
    expect(existsSync(lockDir)).toBe(true);
  });

  it('9. wrong-size final file moves to .bad and re-fetches; complete unrecorded file is hashed without curl', () => {
    const env = setupEnv(THREE_DAYS);
    const sources = new Map<string, Buffer>();
    for (const d of THREE_DAYS) {
      const buf = makePayload(d.date, d.bytes);
      sources.set(d.date, buf);
      writeSourceDay(env.srcDir, d.date, buf);
    }

    mkdirSync(env.destDir, { recursive: true });
    // Day 1: wrong-size final file + stale SHA256SUMS entry
    const badDay1 = Buffer.from('corrupt-short');
    writeFileSync(join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet`), badDay1);
    writeFileSync(
      join(env.destDir, 'SHA256SUMS'),
      `${'0'.repeat(64)}  date=${THREE_DAYS[0].date}.trades.parquet\n`,
    );
    // Day 2: complete file with exact bytes, no SHA256SUMS line
    writeFileSync(
      join(env.destDir, `date=${THREE_DAYS[1].date}.trades.parquet`),
      sources.get(THREE_DAYS[1].date)!,
    );
    // Day 3: absent

    const res = runScript(env, 'pull', env.destDir);
    expect(res.status).toBe(0);
    expect(res.stdout).toContain('days=3 present=1 downloaded=2 failed=0');
    expect(lastNonEmptyLine(res.stdout)).toBe('PULL_EXIT 0');

    // The refused file is evidence: it stays after the successful re-fetch.
    expect(readFileSync(join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet.bad`))).toEqual(badDay1);
    expect(readFileSync(join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet`))).toEqual(
      sources.get(THREE_DAYS[0].date),
    );
    expect(readFileSync(join(env.destDir, `date=${THREE_DAYS[2].date}.trades.parquet`))).toEqual(
      sources.get(THREE_DAYS[2].date),
    );

    const calls = readCurlCalls(env.curlLog);
    expect(calls).toHaveLength(2);
    expect(calls.map((a) => a[a.length - 1])).toEqual([
      `https://aws-public-blockchain.s3.amazonaws.com/v1.1/lighter/core/mainnet/trades/date=${THREE_DAYS[0].date}/trades.parquet`,
      `https://aws-public-blockchain.s3.amazonaws.com/v1.1/lighter/core/mainnet/trades/date=${THREE_DAYS[2].date}/trades.parquet`,
    ]);

    const sumsText = readFileSync(join(env.destDir, 'SHA256SUMS'), 'utf8');
    for (const d of THREE_DAYS) {
      const h = sha256Hex(sources.get(d.date)!);
      expect(sumsText).toContain(`${h}  date=${d.date}.trades.parquet`);
    }
    expect(sumsText).not.toContain('0'.repeat(64));
  });

  it('10. verify passes on pulled folder without calling curl, and reports HASH, MISSING, UNRECORDED, and EXTRA with VERIFY_EXIT 1', () => {
    const env = setupEnv(THREE_DAYS);
    const sources = new Map<string, Buffer>();
    for (const d of THREE_DAYS) {
      const buf = makePayload(d.date, d.bytes);
      sources.set(d.date, buf);
      writeSourceDay(env.srcDir, d.date, buf);
    }

    expect(runScript(env, 'pull', env.destDir).status).toBe(0);
    rmSync(env.curlLog, { force: true });

    const sumsPath = join(env.destDir, 'SHA256SUMS');
    const origSums = readFileSync(sumsPath, 'utf8');
    const totalBytes = THREE_DAYS.reduce((acc, d) => acc + d.bytes, 0);

    const ok = runScript(env, 'verify', env.destDir);
    expect(ok.status).toBe(0);
    expect(ok.stdout).toContain(`files=3 bytes=${totalBytes} free_gib=10 days_sha256=`);
    expect(ok.stdout).not.toContain('sums_sha256=');
    expect(lastNonEmptyLine(ok.stdout)).toBe('VERIFY_EXIT 0');
    expect(readCurlCalls(env.curlLog)).toHaveLength(0);

    // HASH: flip 1 byte in day 1 while keeping exact size
    const day1Path = join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet`);
    const mutated = Buffer.from(sources.get(THREE_DAYS[0].date)!);
    mutated[0] = mutated[0] ^ 0xff;
    rewrite(day1Path, mutated);
    const hashRes = runScript(env, 'verify', env.destDir);
    expect(hashRes.status).toBe(1);
    expect(hashRes.stdout).toContain(`HASH date=${THREE_DAYS[0].date}.trades.parquet`);
    expect(lastNonEmptyLine(hashRes.stdout)).toBe('VERIFY_EXIT 1');
    rewrite(day1Path, sources.get(THREE_DAYS[0].date)!);

    // MISSING: delete day 2
    const day2Path = join(env.destDir, `date=${THREE_DAYS[1].date}.trades.parquet`);
    rmSync(day2Path);
    const missingRes = runScript(env, 'verify', env.destDir);
    expect(missingRes.status).toBe(1);
    expect(missingRes.stdout).toContain(`MISSING date=${THREE_DAYS[1].date}.trades.parquet`);
    expect(lastNonEmptyLine(missingRes.stdout)).toBe('VERIFY_EXIT 1');
    rewrite(day2Path, sources.get(THREE_DAYS[1].date)!);

    // UNRECORDED: drop day 3 line from SHA256SUMS
    const filteredSums = origSums
      .split('\n')
      .filter((l) => !l.includes(THREE_DAYS[2].date))
      .join('\n');
    writeFileSync(sumsPath, filteredSums);
    const unrecRes = runScript(env, 'verify', env.destDir);
    expect(unrecRes.status).toBe(1);
    expect(unrecRes.stdout).toContain(`UNRECORDED date=${THREE_DAYS[2].date}.trades.parquet`);
    expect(lastNonEmptyLine(unrecRes.stdout)).toBe('VERIFY_EXIT 1');
    writeFileSync(sumsPath, origSums);

    // EXTRA: add a later-dated parquet file
    const extraPath = join(env.destDir, 'date=2026-07-01.trades.parquet');
    writeFileSync(extraPath, Buffer.from('extra'));
    const extraRes = runScript(env, 'verify', env.destDir);
    expect(extraRes.status).toBe(1);
    expect(extraRes.stdout).toContain('EXTRA date=2026-07-01.trades.parquet');
    expect(lastNonEmptyLine(extraRes.stdout)).toBe('VERIFY_EXIT 1');
    expect(readCurlCalls(env.curlLog)).toHaveLength(0);
  });

  it('11. lighter-archive-days.tsv has 530 consecutive days from 2025-01-17 to 2026-06-30 summing to 86579660244 bytes', () => {
    const raw = readFileSync(DAYS_TSV, 'utf8');
    const entries = raw
      .split('\n')
      .filter((line) => line.length > 0 && !line.startsWith('#'))
      .map((line) => {
        const parts = line.split('\t');
        expect(parts).toHaveLength(2);
        return {
          date: parts[0],
          bytes: Number(parts[1]),
        };
      });

    expect(entries).toHaveLength(530);
    expect(entries[0].date).toBe('2025-01-17');
    expect(entries[entries.length - 1].date).toBe('2026-06-30');

    for (let i = 1; i < entries.length; i += 1) {
      const prevMs = Date.parse(`${entries[i - 1].date}T00:00:00Z`);
      const curMs = Date.parse(`${entries[i].date}T00:00:00Z`);
      expect(curMs - prevMs).toBe(86_400_000);
    }

    const byteSum = entries.reduce((acc, e) => acc + e.bytes, 0);
    expect(byteSum).toBe(86_579_660_244);
  });

  it('12. checks syntax, usage errors, MIN_FREE_GB validation, LIMIT_RATE, oversized/complete .part handling, and verify SIZE mismatch', () => {
    const syntax = spawnSync('bash', ['-n', SCRIPT], { encoding: 'utf8' });
    expect(syntax.status).toBe(0);

    const env = setupEnv(THREE_DAYS);
    const sources = new Map<string, Buffer>();
    for (const d of THREE_DAYS) {
      const buf = makePayload(d.date, d.bytes);
      sources.set(d.date, buf);
      writeSourceDay(env.srcDir, d.date, buf);
    }

    const badMode = spawnSync('bash', [SCRIPT, 'bogus', env.destDir], { encoding: 'utf8' });
    expect(badMode.status).toBe(2);
    expect(badMode.stderr).toContain('Usage: lighter-archive-pull.sh pull|verify|head');

    const badArgs = spawnSync('bash', [SCRIPT, 'pull'], { encoding: 'utf8' });
    expect(badArgs.status).toBe(2);
    expect(badArgs.stderr).toContain('Usage:');

    const badMinFree = runScript(env, 'pull', env.destDir, { MIN_FREE_GB: 'abc' });
    expect(badMinFree.status).toBe(2);
    expect(lastNonEmptyLine(badMinFree.stdout)).toBe('PULL_EXIT 2');

    // Day 1 has oversized .part (deleted and re-fetched); Day 2 has exact-sized .part (not curled); Day 3 fetched with LIMIT_RATE.
    mkdirSync(env.destDir, { recursive: true });
    writeFileSync(
      join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet.part`),
      makePayload('oversize', THREE_DAYS[0].bytes + 500),
    );
    writeFileSync(
      join(env.destDir, `date=${THREE_DAYS[1].date}.trades.parquet.part`),
      sources.get(THREE_DAYS[1].date)!,
    );

    const res = runScript(env, 'pull', env.destDir, { LIMIT_RATE: '500k' });
    expect(res.status).toBe(0);
    expect(lastNonEmptyLine(res.stdout)).toBe('PULL_EXIT 0');
    const calls = readCurlCalls(env.curlLog);
    expect(calls).toHaveLength(2);
    for (const args of calls) {
      const idx = args.indexOf('--limit-rate');
      expect(idx).toBeGreaterThan(-1);
      expect(args[idx + 1]).toBe('500k');
    }

    // Truncate Day 1 and check verify reports SIZE mismatch.
    rewrite(
      join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet`),
      sources.get(THREE_DAYS[0].date)!.subarray(0, 100),
    );
    const vSize = runScript(env, 'verify', env.destDir);
    expect(vSize.status).toBe(1);
    expect(vSize.stdout).toContain(`SIZE date=${THREE_DAYS[0].date}.trades.parquet expected 1024 got 100`);
    expect(lastNonEmptyLine(vSize.stdout)).toBe('VERIFY_EXIT 1');
  });

  it('13. a partial file without its saved ETag is thrown away and the day is fetched from zero', () => {
    const env = setupEnv(THREE_DAYS);
    for (const d of THREE_DAYS) writeSourceDay(env.srcDir, d.date, makePayload(d.date, d.bytes));
    mkdirSync(env.destDir, { recursive: true });
    const part = join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet.part`);
    writeFileSync(part, makePayload('other-version', 400));

    const res = runScript(env, 'pull', env.destDir);
    expect(res.status).toBe(0);
    const calls = readCurlCalls(env.curlLog);
    expect(calls[0]).not.toContain('-C');
    expect(readFileSync(join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet`))).toEqual(
      makePayload(THREE_DAYS[0].date, THREE_DAYS[0].bytes),
    );
  });

  it('14. a partial file of an object that has since changed is not spliced: refused, refetched whole', () => {
    const env = setupEnv(THREE_DAYS);
    const v1 = makePayload('version-1', THREE_DAYS[0].bytes);
    const v2 = makePayload('version-2', THREE_DAYS[0].bytes);
    writeSourceDay(env.srcDir, THREE_DAYS[0].date, v2);
    for (const d of THREE_DAYS.slice(1)) writeSourceDay(env.srcDir, d.date, makePayload(d.date, d.bytes));
    mkdirSync(env.destDir, { recursive: true });
    const base = join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet.part`);
    writeFileSync(base, v1.subarray(0, 500));
    writeFileSync(`${base}.etag`, `"${md5Hex(v1)}"`);

    const res = runScript(env, 'pull', env.destDir);
    expect(res.status).toBe(0);
    expect(readFileSync(join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet`))).toEqual(v2);
    const calls = readCurlCalls(env.curlLog);
    expect(calls[0]).toContain('-C');
    expect(calls[1]).not.toContain('-C');
    expect(existsSync(`${base}.etag`)).toBe(false);
  });

  it('15. verify reports leftovers, a locked folder and every kind of SHA256SUMS fault', () => {
    const env = setupEnv(THREE_DAYS);
    const sources = new Map<string, Buffer>();
    for (const d of THREE_DAYS) {
      sources.set(d.date, makePayload(d.date, d.bytes));
      writeSourceDay(env.srcDir, d.date, sources.get(d.date)!);
    }
    expect(runScript(env, 'pull', env.destDir).status).toBe(0);
    expect(runScript(env, 'verify', env.destDir).status).toBe(0);

    const d0 = `date=${THREE_DAYS[0].date}.trades.parquet`;
    writeFileSync(join(env.destDir, `${d0}.part`), 'x');
    writeFileSync(join(env.destDir, `${d0}.bad`), 'x');
    writeFileSync(join(env.destDir, '.SHA256SUMS.tmp.99'), 'x');
    mkdirSync(join(env.destDir, '.lock'));
    const sumsPath = join(env.destDir, 'SHA256SUMS');
    const good = readFileSync(sumsPath, 'utf8');
    writeFileSync(sumsPath, `${'0'.repeat(64)}  ${d0}\n${good}not a sums line\n${'1'.repeat(64)}  date=2030-01-01.trades.parquet\n`);

    const res = runScript(env, 'verify', env.destDir);
    expect(res.status).toBe(1);
    for (const word of ['PART ', 'TEMP ', 'LOCKED', 'SUMS_DUPLICATE', 'SUMS_MALFORMED', 'SUMS_EXTRA']) {
      expect(res.stdout, word).toContain(word);
    }
    // A kept .bad file is a note, not a problem.
    expect(res.stdout).toContain(`NOTE kept refused file ${d0}.bad`);
    expect(res.stdout).not.toMatch(/^BAD /m);
    expect(res.stdout).toContain('bad_files_kept=1');
    expect(lastNonEmptyLine(res.stdout)).toBe('VERIFY_EXIT 1');
  });

  it('16. a pull never ends in success on a folder whose content differs from its recorded hash', () => {
    const env = setupEnv(THREE_DAYS);
    for (const d of THREE_DAYS) writeSourceDay(env.srcDir, d.date, makePayload(d.date, d.bytes));
    expect(runScript(env, 'pull', env.destDir).status).toBe(0);
    const f = join(env.destDir, `date=${THREE_DAYS[1].date}.trades.parquet`);
    const damaged = Buffer.from(readFileSync(f));
    damaged[7] = damaged[7] ^ 0xff;
    rewrite(f, damaged);

    const res = runScript(env, 'pull', env.destDir);
    expect(res.status).toBe(1);
    expect(res.stdout).toContain('HASH ');
    expect(lastNonEmptyLine(res.stdout)).toBe('PULL_EXIT 1');
  });

  it('17. day lists with a gap, a leading zero or an impossible date exit 2 before any work', () => {
    const cases: Array<[string, string, string]> = [
      ['gap', '2025-01-17\t1024\n2025-01-19\t1024\n', 'a day is missing'],
      ['leading zero', '2025-01-17\t01024\n', 'malformed line'],
      ['impossible date', '2025-02-30\t1024\n', 'not a calendar date'],
      ['out of order', '2025-01-18\t1024\n2025-01-17\t1024\n', 'does not follow'],
    ];
    for (const [label, body, message] of cases) {
      const env = setupEnv(THREE_DAYS);
      writeFileSync(env.daysFile, body);
      const res = runScript(env, 'pull', env.destDir);
      expect(res.status, label).toBe(2);
      expect(res.stderr, label).toContain(message);
      expect(readCurlCalls(env.curlLog), label).toHaveLength(0);
    }
    // A month change is a valid sequence: verify accepts the list (nothing is in the folder, so every day is
    // MISSING and the exit is 1, not 2) and the "does not follow" message is on stderr, not stdout.
    const env = setupEnv(THREE_DAYS);
    writeFileSync(env.daysFile, '2025-02-28\t1024\n2025-03-01\t1024\n');
    const ok = runScript(env, 'verify', env.destDir);
    expect(ok.status).toBe(1);
    expect(ok.stdout).toContain('MISSING date=2025-03-01.trades.parquet');
    expect(ok.stderr).not.toContain('does not follow');
    writeFileSync(env.daysFile, '2025-02-27\t1\n2025-02-28\t1\n2025-03-01\t1\n');
    const ok3 = runScript(env, 'verify', env.destDir);
    expect(ok3.status).toBe(1);
    expect(ok3.stdout).toContain('MISSING date=2025-02-27.trades.parquet');
    expect(ok3.stderr).not.toContain('does not follow');
  });

  it('18. a lock of a dead process is taken over, a lock of a live process is respected (mkdir lock)', () => {
    const env = setupEnv(THREE_DAYS);
    for (const d of THREE_DAYS) writeSourceDay(env.srcDir, d.date, makePayload(d.date, d.bytes));
    mkdirSync(join(env.destDir, '.lock'), { recursive: true });
    writeFileSync(join(env.destDir, '.lock', 'pid'), String(process.pid));
    const live = runScript(env, 'pull', env.destDir);
    expect(live.status).toBe(3);
    expect(readCurlCalls(env.curlLog)).toHaveLength(0);

    // A pid that really belonged to a process that has ended.
    const deadPid = spawnSync(process.execPath, ['-e', '0']).pid;
    expect(deadPid).toBeGreaterThan(0);
    expect(() => process.kill(deadPid, 0)).toThrow();
    writeFileSync(join(env.destDir, '.lock', 'pid'), String(deadPid));
    const dead = runScript(env, 'pull', env.destDir);
    expect(dead.status).toBe(0);
    expect(dead.out).toContain(`taking over the lock of process ${deadPid}`);
    expect(existsSync(join(env.destDir, '.lock'))).toBe(false);
  });

  it('19. an object longer than recorded that curl lets through is caught by the size rule and deleted', () => {
    const env = setupEnv(THREE_DAYS);
    writeSourceDay(env.srcDir, THREE_DAYS[0].date, makePayload(THREE_DAYS[0].date, 1300));
    for (const d of THREE_DAYS.slice(1)) writeSourceDay(env.srcDir, d.date, makePayload(d.date, d.bytes));
    const res = runScript(env, 'pull', env.destDir, { STUB_IGNORE_MAX: '1' });
    expect(res.status).toBe(1);
    expect(res.out).toContain(`SIZE MISMATCH ${THREE_DAYS[0].date} expected 1024 got 1300`);
    expect(existsSync(join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet`))).toBe(false);
    expect(existsSync(join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet.part`))).toBe(false);
  });

  it('20. a wrong-size final file stays as .bad when its replacement cannot be fetched', () => {
    const env = setupEnv(THREE_DAYS);
    for (const d of THREE_DAYS.slice(1)) writeSourceDay(env.srcDir, d.date, makePayload(d.date, d.bytes));
    mkdirSync(env.destDir, { recursive: true });
    const f = join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet`);
    writeFileSync(f, 'short');
    const res = runScript(env, 'pull', env.destDir);
    expect(res.status).toBe(1);
    expect(existsSync(f)).toBe(false);
    expect(readFileSync(`${f}.bad`, 'utf8')).toBe('short');
  });
});

describe('lighter-archive-pull.sh destination, modes, head, lock, evidence', { timeout: 30_000 }, () => {
  const DAY1 = THREE_DAYS[0].date;
  const DAY2 = THREE_DAYS[1].date;
  const DAY3 = THREE_DAYS[2].date;

  function hasPair(args: string[], a: string, b: string): boolean {
    return args.some((arg, i) => arg === a && args[i + 1] === b);
  }

  it('21. B1: a relative destination is refused with exit 2 in every mode and nothing is created', () => {
    for (const mode of ['pull', 'verify', 'head']) {
      const env = setupEnv(THREE_DAYS);
      stageSources(env);
      const rel = `lighter-rel-${mode}-test-folder`;
      const res = runScript(env, mode, rel);
      expect(res.status, mode).toBe(2);
      expect(res.stderr, mode).toContain('destination must be an absolute path');
      expect(existsSync(join(process.cwd(), rel)), mode).toBe(false);
      expect(existsSync(env.home), mode).toBe(false);
      expect(readCurlCalls(env.curlLog), mode).toHaveLength(0);
      if (mode === 'pull') expect(lastNonEmptyLine(res.stdout)).toBe('PULL_EXIT 2');
    }
  });

  it('22. B1: HOME, a folder that contains HOME, "/" and every refused tree are refused and nothing is created', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    const refused = [
      env.home,
      env.root,
      '/',
      join(env.home, 'sandbox'),
      join(env.home, 'sandbox', 'data', 'pulls'),
      join(env.home, 'x1-calibration'),
      join(env.home, 'x1-calibration', 'out', 'registered', 'e1'),
      join(env.home, 'horizon-v1', 'out', 'e1'),
      join(env.home, 'lighter-track'),
      join(env.home, 'lighter-track', 'pilot', 'e1'),
    ];
    for (const mode of ['pull', 'verify', 'head']) {
      for (const dest of refused) {
        const res = runScript(env, mode, dest);
        expect(res.status, `${mode} ${dest}`).toBe(2);
        expect(res.stderr, `${mode} ${dest}`).toContain('destination refused');
      }
    }
    expect(readCurlCalls(env.curlLog)).toHaveLength(0);
    // Not even HOME was created by the refusals.
    expect(existsSync(env.home)).toBe(false);
  });

  it('23. B1: a symlink from the agreed place into a refused tree (or into HOME) is refused, nothing is written inside', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    const target = join(env.home, 'sandbox', 'data');
    mkdirSync(target, { recursive: true });
    const parent = join(env.home, 'lighter-archive');
    mkdirSync(parent, { recursive: true });
    symlinkSync(target, join(parent, 'link'));
    symlinkSync(env.home, join(parent, 'homelink'));

    for (const dest of [join(parent, 'link', 'e1'), join(parent, 'link'), join(parent, 'homelink')]) {
      const res = runScript(env, 'pull', dest);
      expect(res.status, dest).toBe(2);
      expect(res.stderr, dest).toContain('destination refused');
    }
    expect(readdirSync(target)).toEqual([]);
    expect(existsSync(join(target, 'e1'))).toBe(false);
    expect(readCurlCalls(env.curlLog)).toHaveLength(0);

    // HOME itself reached through a symlink: the lexical path under it is still refused, the agreed one works.
    const homeLink = join(env.root, 'homelink');
    symlinkSync(env.home, homeLink);
    const viaLink = runScript(env, 'pull', join(homeLink, 'sandbox', 'x'), { HOME: homeLink });
    expect(viaLink.status).toBe(2);
    // The destination named <HOME>/sandbox/x: that very folder must not have been created.
    expect(existsSync(join(env.home, 'sandbox', 'x'))).toBe(false);
    expect(existsSync(join(homeLink, 'sandbox', 'x'))).toBe(false);
    expect(readdirSync(join(env.home, 'sandbox')).sort()).toEqual(['data']);
    const okViaLink = runScript(env, 'pull', join(homeLink, 'lighter-archive', 'e1'), { HOME: homeLink });
    expect(okViaLink.status).toBe(0);
    expect(existsSync(join(env.home, 'lighter-archive', 'e1', `date=${DAY1}.trades.parquet`))).toBe(true);
  });

  it('24. B1: outside the agreed parent is refused unless the override names it, the override never lifts a refusal, the lists are overridable', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    const elsewhere = join(env.root, 'elsewhere', 'e1');

    const outside = runScript(env, 'pull', elsewhere);
    expect(outside.status).toBe(2);
    expect(outside.stderr).toContain('outside the agreed parent');
    expect(existsSync(join(env.root, 'elsewhere'))).toBe(false);

    const wrongName = runScript(env, 'pull', elsewhere, { LIGHTER_ARCHIVE_ALLOW_DEST: join(env.root, 'other') });
    expect(wrongName.status).toBe(2);

    const allowed = runScript(env, 'pull', elsewhere, { LIGHTER_ARCHIVE_ALLOW_DEST: elsewhere });
    expect(allowed.status).toBe(0);
    expect(modeOf(elsewhere)).toBe(0o700);

    // The override does not lift the refused list.
    const sandboxDest = join(env.home, 'sandbox', 'x');
    const noLift = runScript(env, 'pull', sandboxDest, { LIGHTER_ARCHIVE_ALLOW_DEST: sandboxDest });
    expect(noLift.status).toBe(2);
    expect(noLift.stderr).toContain('destination refused');
    expect(existsSync(join(env.home, 'sandbox'))).toBe(false);

    // The refused list can be extended: under it, equal to it, and containing it.
    const zone = join(env.root, 'zone');
    for (const dest of [join(zone, 'sub'), zone]) {
      const r = runScript(env, 'pull', dest, { LIGHTER_ARCHIVE_REFUSE: zone, LIGHTER_ARCHIVE_ALLOW_DEST: dest });
      expect(r.status, dest).toBe(2);
    }
    const contains = runScript(env, 'pull', zone, {
      LIGHTER_ARCHIVE_REFUSE: join(zone, 'inner'),
      LIGHTER_ARCHIVE_ALLOW_DEST: zone,
    });
    expect(contains.status).toBe(2);
    const badEntry = runScript(env, 'pull', env.destDir, { LIGHTER_ARCHIVE_REFUSE: 'relative/entry' });
    expect(badEntry.status).toBe(2);
    expect(badEntry.stderr).toContain('not an absolute path');
    expect(existsSync(zone)).toBe(false);

    // The agreed parent can be moved.
    const otherParent = join(env.root, 'other-parent');
    const moved = runScript(env, 'pull', join(otherParent, 'e1'), { LIGHTER_ARCHIVE_PARENT: otherParent });
    expect(moved.status).toBe(0);
    const oldPlaceNow = runScript(env, 'pull', env.destDir, { LIGHTER_ARCHIVE_PARENT: otherParent });
    expect(oldPlaceNow.status).toBe(2);
  });

  it('25. B1: the agreed folder works, a destination with .. or a file in the way is refused, the parent itself is refused', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    const parent = join(env.home, 'lighter-archive');

    const dotdot = runScript(env, 'pull', `${parent}/../sandbox/x`);
    expect(dotdot.status).toBe(2);
    expect(dotdot.stderr).toContain('.. components');
    expect(existsSync(join(env.home, 'sandbox'))).toBe(false);

    const parentItself = runScript(env, 'pull', parent);
    expect(parentItself.status).toBe(2);
    expect(parentItself.stderr).toContain('outside the agreed parent');

    mkdirSync(parent, { recursive: true });
    writeFileSync(join(parent, 'afile'), 'x');
    const fileInWay = runScript(env, 'pull', join(parent, 'afile', 'e1'));
    expect(fileInWay.status).toBe(2);

    const ok = runScript(env, 'pull', env.destDir);
    expect(ok.status).toBe(0);
    expect(env.destDir.endsWith(join('lighter-archive', 'e1-2025-01-17_2026-06-30'))).toBe(true);
    expect(existsSync(join(env.destDir, `date=${DAY1}.trades.parquet`))).toBe(true);
  });

  it('26. B2: folder and agreed parent 700, accepted files 400, SHA256SUMS and the sidecar 600, under a permissive umask', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    const parent = join(env.home, 'lighter-archive');
    mkdirSync(env.destDir, { recursive: true });
    chmodSync(parent, 0o755);
    chmodSync(env.destDir, 0o777);

    const res = runScript(env, 'pull', env.destDir, {}, { umask: '000' });
    expect(res.status).toBe(0);
    expect(modeOf(env.destDir)).toBe(0o700);
    expect(modeOf(parent)).toBe(0o700);
    for (const d of THREE_DAYS) {
      expect(modeOf(join(env.destDir, `date=${d.date}.trades.parquet`))).toBe(0o400);
    }
    expect(modeOf(join(env.destDir, 'SHA256SUMS'))).toBe(0o600);
    expect(modeOf(join(env.destDir, 'SOURCE-HEADERS.tsv'))).toBe(0o600);

    // Created fresh by the tool under the same umask.
    const fresh = setupEnv(THREE_DAYS);
    stageSources(fresh);
    const res2 = runScript(fresh, 'pull', fresh.destDir, {}, { umask: '000' });
    expect(res2.status).toBe(0);
    expect(modeOf(fresh.destDir)).toBe(0o700);
    expect(modeOf(join(fresh.home, 'lighter-archive'))).toBe(0o700);
    expect(modeOf(join(fresh.destDir, `date=${DAY1}.trades.parquet`))).toBe(0o400);

    // A re-run on 400 files works, also when the sums file is gone and the files must be hashed again.
    rmSync(join(env.destDir, 'SHA256SUMS'));
    rmSync(env.curlLog, { force: true });
    const again = runScript(env, 'pull', env.destDir, {}, { umask: '000' });
    expect(again.status).toBe(0);
    expect(again.stdout).toContain('present=3 downloaded=0');
    expect(readCurlCalls(env.curlLog)).toHaveLength(0);
    expect(modeOf(join(env.destDir, `date=${DAY2}.trades.parquet`))).toBe(0o400);
    expect(runScript(env, 'verify', env.destDir).status).toBe(0);
  });

  it('27. S2a: a size mismatch counts toward the five-in-a-row stop and a success resets the count', () => {
    const sixDays = [1, 2, 3, 4, 5, 6].map((n) => ({ date: `2025-02-0${n}`, bytes: 1024 }));
    const envSix = setupEnv(sixDays);
    for (const d of sixDays.slice(0, 5)) writeSourceDay(envSix.srcDir, d.date, makePayload(d.date, 900));
    writeSourceDay(envSix.srcDir, sixDays[5].date, makePayload(sixDays[5].date, 1024));
    const stop = runScript(envSix, 'pull', envSix.destDir);
    expect(stop.status).toBe(1);
    expect(stop.stdout.match(/SIZE MISMATCH/g)).toHaveLength(5);
    expect(readCurlCalls(envSix.curlLog)).toHaveLength(5);
    expect(existsSync(join(envSix.destDir, `date=${sixDays[5].date}.trades.parquet`))).toBe(false);
    expect(lastNonEmptyLine(stop.stdout)).toBe('PULL_EXIT 1');

    const nineDays = [1, 2, 3, 4, 5, 6, 7, 8, 9].map((n) => ({ date: `2025-02-0${n}`, bytes: 1024 }));
    const envNine = setupEnv(nineDays);
    nineDays.forEach((d, i) => writeSourceDay(envNine.srcDir, d.date, makePayload(d.date, i === 4 ? 1024 : 900)));
    const reset = runScript(envNine, 'pull', envNine.destDir);
    expect(reset.status).toBe(1);
    expect(readCurlCalls(envNine.curlLog)).toHaveLength(9);
    expect(reset.stdout).toContain('downloaded=1 failed=8');
  });

  it('28. S2b: head compares every day with ONE HEAD request, writes no data file, records the headers, exits 0 when all are equal', () => {
    const env = setupEnv(THREE_DAYS);
    const sources = stageSources(env);
    const res = runScript(env, 'head', env.destDir);
    expect(res.status).toBe(0);
    expect(res.stdout).toContain('head: days=3 checked=3 equal=3 different=0 errors=0');
    expect(lastNonEmptyLine(res.stdout)).toBe('HEAD_EXIT 0');

    const calls = readCurlCalls(env.curlLog);
    expect(calls).toHaveLength(3);
    for (const args of calls) {
      expect(args[0]).toBe('-q');
      expect(args).toContain('-I');
      expect(args).toContain('--fail');
      expect(args).not.toContain('-o');
      expect(args).not.toContain('-C');
      expect(args).toContain('--max-time');
    }
    // No data file, no part, no sums file: only the sidecar (and the lock leftovers are gone).
    const names = readdirSync(env.destDir).sort();
    expect(names).toEqual(['SOURCE-HEADERS.tsv']);
    expect(existsSync(join(env.destDir, '.lock'))).toBe(false);

    const rows = sourceHeaderRows(env.destDir);
    expect(rows).toHaveLength(3);
    THREE_DAYS.forEach((d, i) => {
      expect(rows[i]).toEqual([
        d.date,
        String(d.bytes),
        `"${md5Hex(sources.get(d.date)!)}"`,
        'Wed, 01 Jan 2025 00:00:00 GMT',
        'n/a-head-only',
      ]);
    });
  });

  it('29. S2b: head reports a different size, a request error, and exits 1', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    writeFileSync(join(env.srcDir, `date=${DAY2}.headlen`), '2400');
    const diff = runScript(env, 'head', env.destDir);
    expect(diff.status).toBe(1);
    expect(diff.stdout).toContain(`DIFFERENT ${DAY2} expected 2500 source 2400`);
    expect(diff.stdout).toContain('checked=3 equal=2 different=1 errors=0');
    expect(lastNonEmptyLine(diff.stdout)).toBe('HEAD_EXIT 1');
    expect(sourceHeaderRows(env.destDir).find((r) => r[0] === DAY2)?.[1]).toBe('2400');

    const env2 = setupEnv(THREE_DAYS);
    stageSources(env2);
    rmSync(join(env2.srcDir, `date=${DAY2}.trades.parquet`));
    const err = runScript(env2, 'head', env2.destDir);
    expect(err.status).toBe(1);
    expect(err.stdout).toContain(`ERROR ${DAY2} curl exit=22`);
    expect(err.stdout).toContain('checked=2 equal=2 different=0 errors=1');
    expect(sourceHeaderRows(env2.destDir)).toHaveLength(2);
    expect(readdirSync(env2.destDir).filter((n) => n.startsWith('date='))).toEqual([]);
  });

  it('30. S2b: head stops after five consecutive request failures', () => {
    const sixDays = [1, 2, 3, 4, 5, 6].map((n) => ({ date: `2025-02-0${n}`, bytes: 1024 }));
    const env = setupEnv(sixDays);
    writeSourceDay(env.srcDir, sixDays[5].date, makePayload(sixDays[5].date, 1024));
    const res = runScript(env, 'head', env.destDir);
    expect(res.status).toBe(1);
    expect(res.stdout).toContain('head stopped after 5 consecutive request failures');
    expect(readCurlCalls(env.curlLog)).toHaveLength(5);
    expect(lastNonEmptyLine(res.stdout)).toBe('HEAD_EXIT 1');
    expect(sourceHeaderRows(env.destDir)).toHaveLength(0);
  });

  it('31. S2b: head never replaces a line written by a pull', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    expect(runScript(env, 'pull', env.destDir).status).toBe(0);
    const before = readFileSync(join(env.destDir, 'SOURCE-HEADERS.tsv'), 'utf8');
    const res = runScript(env, 'head', env.destDir);
    expect(res.status).toBe(0);
    expect(res.stdout).toContain('kept_pull_lines=3');
    expect(readFileSync(join(env.destDir, 'SOURCE-HEADERS.tsv'), 'utf8')).toBe(before);
    expect(sourceHeaderRows(env.destDir).map((r) => r[4])).toEqual(['match', 'match', 'match']);
  });

  it('32. S3: with flock on the PATH the whole run holds flock -n 9, curl inherits the lock file, a busy lock is refused with exit 3', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    const flockLog = join(env.root, 'flock.log');
    writeFileSync(
      join(env.binDir, 'flock'),
      '#!/bin/sh\necho "$@" >> "$STUB_FLOCK_LOG"\nexit "${STUB_FLOCK_EXIT:-0}"\n',
      'utf8',
    );
    chmodSync(join(env.binDir, 'flock'), 0o755);
    const lockFile = join(env.destDir, '.lock.flock');
    const base = { LIGHTER_ARCHIVE_LOCK: 'auto', STUB_FLOCK_LOG: flockLog, STUB_LOCK_FILE: lockFile };

    const ok = runScript(env, 'pull', env.destDir, { ...base, STUB_FLOCK_EXIT: '0' });
    expect(ok.status).toBe(0);
    expect(ok.stdout).toContain(`lock: flock on ${lockFile}`);
    expect(readFileSync(flockLog, 'utf8').trim().split('\n')).toEqual(['-n 9']);
    expect(modeOf(lockFile)).toBe(0o600);
    expect(existsSync(join(env.destDir, '.lock'))).toBe(false);
    // Every curl had the lock file open as fd 9 (an orphaned curl therefore keeps the lock).
    expect(readCurlLockFlags(env.curlLog)).toEqual(['1', '1', '1']);

    rmSync(env.curlLog, { force: true });
    const busy = runScript(env, 'pull', env.destDir, { ...base, STUB_FLOCK_EXIT: '1' });
    expect(busy.status).toBe(3);
    expect(busy.stderr).toContain('another run holds lock');
    expect(lastNonEmptyLine(busy.stdout)).toBe('PULL_EXIT 3');
    expect(readCurlCalls(env.curlLog)).toHaveLength(0);

    // head takes the same lock.
    const headBusy = runScript(env, 'head', env.destDir, { ...base, STUB_FLOCK_EXIT: '1' });
    expect(headBusy.status).toBe(3);
    expect(readCurlCalls(env.curlLog)).toHaveLength(0);

    // The fallback is forced by LIGHTER_ARCHIVE_LOCK=mkdir and says so; flock is not called then.
    const before = readFileSync(flockLog, 'utf8');
    const forced = runScript(env, 'pull', env.destDir, { ...base, LIGHTER_ARCHIVE_LOCK: 'mkdir', STUB_FLOCK_EXIT: '1' });
    expect(forced.status).toBe(0);
    expect(forced.stdout).toContain('lock: mkdir');
    expect(forced.stdout).toContain('forced by LIGHTER_ARCHIVE_LOCK');
    expect(readFileSync(flockLog, 'utf8')).toBe(before);
  });

  it('33. S4: leftovers next to accepted files and a temporary sums file do not stop the next pull', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    expect(runScript(env, 'pull', env.destDir).status).toBe(0);
    rmSync(env.curlLog, { force: true });

    const f1 = join(env.destDir, `date=${DAY1}.trades.parquet`);
    writeFileSync(`${f1}.part.etag`, '"abc"');
    writeFileSync(`${f1}.part`, 'half');
    writeFileSync(`${f1}.part.hdr`, 'HTTP/1.1 200 OK\r\n\r\n');
    writeFileSync(`${f1}.bad`, 'old');
    writeFileSync(join(env.destDir, '.SHA256SUMS.tmp.4242'), 'x');
    writeFileSync(join(env.destDir, '.SOURCE-HEADERS.tsv.tmp.4242'), 'x');

    const before = runScript(env, 'verify', env.destDir);
    expect(before.status).toBe(1);
    expect(before.stdout).toContain(`PART date=${DAY1}.trades.parquet.part.hdr`);
    expect(before.stdout).not.toMatch(/^BAD /m);

    const res = runScript(env, 'pull', env.destDir);
    expect(res.status).toBe(0);
    expect(lastNonEmptyLine(res.stdout)).toBe('PULL_EXIT 0');
    expect(readCurlCalls(env.curlLog)).toHaveLength(0);
    expect(readdirSync(env.destDir).filter((n) => /\.(part|etag|hdr)$|\.tmp\./.test(n))).toEqual([]);
    // The .bad file is evidence and is kept, without failing the pull or the check.
    expect(readFileSync(`${f1}.bad`, 'utf8')).toBe('old');
    const after = runScript(env, 'verify', env.destDir);
    expect(after.status).toBe(0);
    expect(after.stdout).toContain(`NOTE kept refused file date=${DAY1}.trades.parquet.bad`);
    expect(after.stdout).toContain('bad_files_kept=1');
  });

  it('34. S5: every curl call (pull, resume, restart from zero, head) starts with -q and carries the protocol and proxy options', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    // Day 1: a partial file of an older version of the object (resume is refused, then restarted from zero).
    // Day 2: a partial file of the same object (a real resume).
    const old = makePayload('old-version', THREE_DAYS[0].bytes);
    const p1 = join(env.destDir, `date=${DAY1}.trades.parquet.part`);
    mkdirSync(env.destDir, { recursive: true });
    writeFileSync(p1, old.subarray(0, 300));
    writeFileSync(`${p1}.etag`, `"${md5Hex(old)}"`);
    const full2 = makePayload(DAY2, THREE_DAYS[1].bytes);
    const p2 = join(env.destDir, `date=${DAY2}.trades.parquet.part`);
    writeFileSync(p2, full2.subarray(0, 400));
    writeFileSync(`${p2}.etag`, `"${md5Hex(full2)}"`);

    expect(runScript(env, 'pull', env.destDir, { LIMIT_RATE: '1m' }).status).toBe(0);
    expect(runScript(env, 'head', env.destDir).status).toBe(0);

    const calls = readCurlCalls(env.curlLog);
    // day 1 refused resume, day 1 again from zero, day 2 resume, day 3 fresh, three head calls.
    expect(calls).toHaveLength(7);
    expect(calls.filter((a) => a.includes('-C'))).toHaveLength(2);
    expect(calls.filter((a) => a.includes('-I'))).toHaveLength(3);
    for (const args of calls) {
      expect(args[0]).toBe('-q');
      expect(hasPair(args, '--proto', '=https')).toBe(true);
      expect(hasPair(args, '--proto-redir', '=https')).toBe(true);
      expect(hasPair(args, '--noproxy', '*')).toBe(true);
    }
    expect(calls.filter((a) => a.includes('--limit-rate'))).toHaveLength(4);
  });

  it('35. S1: the pull keeps the ETag and headers of every accepted day, checks single-part MD5s, prints SUMS_SHA256, verify reports the counts', () => {
    const env = setupEnv(THREE_DAYS);
    const sources = stageSources(env);
    const res = runScript(env, 'pull', env.destDir);
    expect(res.status).toBe(0);

    const rows = sourceHeaderRows(env.destDir);
    expect(rows).toHaveLength(3);
    THREE_DAYS.forEach((d, i) => {
      expect(rows[i]).toEqual([
        d.date,
        String(d.bytes),
        `"${md5Hex(sources.get(d.date)!)}"`,
        'Wed, 01 Jan 2025 00:00:00 GMT',
        'match',
      ]);
    });
    expect(readdirSync(env.destDir).filter((n) => n.endsWith('.etag') || n.includes('.tmp.'))).toEqual([]);

    const sumsSha = sha256Hex(readFileSync(join(env.destDir, 'SHA256SUMS')));
    const lines = res.stdout.trim().split('\n');
    expect(lines[lines.length - 1]).toBe('PULL_EXIT 0');
    expect(lines[lines.length - 2]).toBe(`SUMS_SHA256 ${sumsSha}`);

    const ver = runScript(env, 'verify', env.destDir);
    expect(ver.status).toBe(0);
    expect(ver.stdout).toContain('source_headers lines=3 match=3 mismatch=0 multipart=0 preexisting=0 other_n_a=0');
    const vlines = ver.stdout.trim().split('\n');
    expect(vlines[vlines.length - 1]).toBe('VERIFY_EXIT 0');
    expect(vlines[vlines.length - 2]).toBe(`SUMS_SHA256 ${sumsSha}`);
  });

  it('36. S1 and S5b: an ETag that is a plain MD5 and does not match fails the day (.bad, failure, log line, reported), a retry fixes it and keeps both records', () => {
    const env = setupEnv(THREE_DAYS);
    const sources = stageSources(env);
    writeFileSync(join(env.srcDir, `date=${DAY2}.etag`), `"${'0'.repeat(32)}"`);
    const res = runScript(env, 'pull', env.destDir);
    expect(res.status).toBe(1);
    expect(res.stdout).toContain(`MD5 MISMATCH ${DAY2}`);
    expect(res.stdout).toContain('downloaded=2 failed=1');
    expect(existsSync(join(env.destDir, `date=${DAY2}.trades.parquet`))).toBe(false);
    expect(existsSync(join(env.destDir, `date=${DAY2}.trades.parquet.bad`))).toBe(true);
    expect(existsSync(join(env.destDir, `date=${DAY2}.trades.parquet.part`))).toBe(false);
    expect(readFileSync(join(env.destDir, 'SHA256SUMS'), 'utf8')).not.toContain(DAY2);
    expect(sourceHeaderRows(env.destDir).find((r) => r[0] === DAY2)?.[4]).toBe('MISMATCH');

    const ver = runScript(env, 'verify', env.destDir);
    expect(ver.status).toBe(1);
    expect(ver.stdout).toContain(`SOURCE_MISMATCH ${DAY2}`);
    expect(ver.stdout).toContain(`NOTE kept refused file date=${DAY2}.trades.parquet.bad`);
    expect(ver.stdout).toContain('mismatch=1');
    expect(ver.stdout).toContain('mismatch_log lines=1');

    rmSync(join(env.srcDir, `date=${DAY2}.etag`));
    const retry = runScript(env, 'pull', env.destDir);
    expect(retry.status).toBe(0);
    expect(existsSync(join(env.destDir, `date=${DAY2}.trades.parquet.bad`))).toBe(true);
    expect(sourceHeaderRows(env.destDir).find((r) => r[0] === DAY2)?.[4]).toBe('match');
    const log = readFileSync(join(env.destDir, 'MISMATCH-LOG.tsv'), 'utf8').trim().split('\n');
    expect(log).toHaveLength(1);
    const cols = log[0].split('\t');
    expect(cols).toHaveLength(6);
    expect(cols[0]).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/);
    expect(cols.slice(1, 5)).toEqual([DAY2, String(THREE_DAYS[1].bytes), String(THREE_DAYS[1].bytes), `"${'0'.repeat(32)}"`]);
    expect(cols[5]).toBe(md5Hex(sources.get(DAY2)!));
    expect(modeOf(join(env.destDir, 'MISMATCH-LOG.tsv'))).toBe(0o600);
    const verAfter = runScript(env, 'verify', env.destDir);
    expect(verAfter.status).toBe(0);
    expect(verAfter.stdout).toContain(`NOTE kept refused file date=${DAY2}.trades.parquet.bad`);
    expect(verAfter.stdout).toContain('mismatch_log lines=1');
  });

  it('37. S1: multipart and other ETags are recorded as n/a and do not fail the day or verify', () => {
    const env = setupEnv(THREE_DAYS);
    const sources = stageSources(env);
    writeFileSync(join(env.srcDir, `date=${DAY1}.etag`), `"${md5Hex(sources.get(DAY1)!)}-3"`);
    writeFileSync(join(env.srcDir, `date=${DAY2}.etag`), '"not-an-md5"');
    expect(runScript(env, 'pull', env.destDir).status).toBe(0);
    expect(sourceHeaderRows(env.destDir).map((r) => r[4])).toEqual(['n/a-multipart', 'n/a-etag-not-md5', 'match']);
    const ver = runScript(env, 'verify', env.destDir);
    expect(ver.status).toBe(0);
    expect(ver.stdout).toContain('lines=3 match=1 mismatch=0 multipart=1 preexisting=0 other_n_a=1');
  });

  it('38. S1: a file already in the folder and an exactly sized .part are accepted as n/a-preexisting, with no network check', () => {
    const env = setupEnv(THREE_DAYS);
    const sources = stageSources(env);
    mkdirSync(env.destDir, { recursive: true });
    writeFileSync(join(env.destDir, `date=${DAY1}.trades.parquet`), sources.get(DAY1)!);
    writeFileSync(join(env.destDir, `date=${DAY3}.trades.parquet.part`), sources.get(DAY3)!);
    const res = runScript(env, 'pull', env.destDir);
    expect(res.status).toBe(0);
    expect(readCurlCalls(env.curlLog)).toHaveLength(1);
    const rows = sourceHeaderRows(env.destDir);
    expect(rows.map((r) => r[4])).toEqual(['n/a-preexisting', 'match', 'n/a-preexisting']);
    expect(rows[0].slice(1, 4)).toEqual(['-', '-', '-']);
    expect(modeOf(join(env.destDir, `date=${DAY1}.trades.parquet`))).toBe(0o400);
    const ver = runScript(env, 'verify', env.destDir);
    expect(ver.status).toBe(0);
    expect(ver.stdout).toContain('lines=3 match=1 mismatch=0 multipart=0 preexisting=2 other_n_a=0');
  });

  it('39. S1: a resumed day records the total length from Content-Range, a redirect block does not hide the last answer, the sidecar is replaced by rename', () => {
    const env = setupEnv(THREE_DAYS);
    const sources = stageSources(env);
    mkdirSync(env.destDir, { recursive: true });
    const part = join(env.destDir, `date=${DAY1}.trades.parquet.part`);
    writeFileSync(part, sources.get(DAY1)!.subarray(0, 500));
    writeFileSync(`${part}.etag`, `"${md5Hex(sources.get(DAY1)!)}"`);
    const mvLog = join(env.root, 'mv.log');
    writeFileSync(join(env.binDir, 'mv'), '#!/bin/sh\necho "$@" >> "$STUB_MV_LOG"\nexec /bin/mv "$@"\n', 'utf8');
    chmodSync(join(env.binDir, 'mv'), 0o755);

    const res = runScript(env, 'pull', env.destDir, { STUB_REDIRECT: '1', STUB_MV_LOG: mvLog });
    expect(res.status).toBe(0);
    const rows = sourceHeaderRows(env.destDir);
    expect(rows[0].slice(0, 2)).toEqual([DAY1, String(THREE_DAYS[0].bytes)]);
    expect(rows[1][1]).toBe(String(THREE_DAYS[1].bytes));
    expect(rows.map((r) => r[4])).toEqual(['match', 'match', 'match']);

    const moves = readFileSync(mvLog, 'utf8')
      .trim()
      .split('\n')
      .filter((l) => l.endsWith(join(env.destDir, 'SOURCE-HEADERS.tsv')));
    expect(moves).toHaveLength(3);
    for (const line of moves) {
      expect(line).toMatch(/\/\.SOURCE-HEADERS\.tsv\.tmp\.\d+ /);
    }
    expect(readdirSync(env.destDir).filter((n) => n.includes('.tmp.'))).toEqual([]);
  });

  it('40. M1 and M7: MIN_FREE_GB is read in base 10 and named in GiB, a size of 0 in the day list is refused', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    const res = runScript(env, 'pull', env.destDir, { MIN_FREE_GB: '08', STUB_FREE_KB: String(10 * 1048576) });
    expect(res.status).toBe(0);
    expect(res.stdout).toContain('free_gib=10');
    const bad = runScript(env, 'pull', env.destDir, { MIN_FREE_GB: '6.5' });
    expect(bad.status).toBe(2);
    expect(bad.stderr).toContain('GiB');

    const zero = setupEnv(THREE_DAYS);
    writeFileSync(zero.daysFile, '2025-01-17\t0\n');
    const z = runScript(zero, 'pull', zero.destDir);
    expect(z.status).toBe(2);
    expect(z.stderr).toContain('size 0');
    expect(readCurlCalls(zero.curlLog)).toHaveLength(0);
  });

  it('41. rulings 3 and 4 and minor 11: the script header and the CHANGELOG state the integrity wording, the nice run line and the ETag rule, and name no assistant', () => {
    const header = readFileSync(SCRIPT, 'utf8').split('\n').slice(0, 90).join('\n').replace(/\n#\s*/g, ' ');
    expect(header).toContain('nice -n 19 ionice -c3 lighter-archive-pull.sh pull|verify|head <dest-dir>');
    expect(header).toContain(
      'sizes are checked against the production fold manifest of 2026-11-11 PLUS our own sha256 of the received bytes',
    );
    expect(header).toContain('NOT a hash against the source');
    expect(header).toContain('is recorded as n/a-etag-not-md5 and not checked');
    expect(header).toContain('the operator must read the ETag column of "head" before a pull');
    const changelog = readFileSync(join(dirname(dirname(__dirname)), 'changelogs', 'CHANGELOG.md'), 'utf8');
    const from = changelog.indexOf('a downloader for the public Lighter trade archive');
    const entry = changelog.slice(from, changelog.indexOf('\n### ', from + 10));
    expect(entry.slice(0, 9000)).toContain('nice -n 19 ionice -c3 lighter-archive-pull.sh pull');
    expect(entry.slice(0, 9000)).toContain('NOT a hash against the source');
    expect(entry.slice(0, 9000)).toContain('GiB');
    expect(entry).toContain('Independent review');
    expect(entry).toContain('n/a-etag-not-md5');
    expect(entry).toContain('the operator must read the ETag column of `head` before a pull');
    expect(entry).toContain('an exactly sized `.part`');
    expect(entry).toContain('MISMATCH-LOG.tsv');
    expect(entry).toContain('when no day failed');
    // No wording that names an assistant, an AI or a model.
    expect(entry).not.toMatch(/\b(Claude|assistant|AI|LLM|Opus|Sonnet|Codex|model)\b/i);
    expect(readFileSync(SCRIPT, 'utf8')).not.toMatch(/\b(Claude|assistant|LLM|Opus|Sonnet|Codex)\b/i);
  });

  it('42. S1: a link swapped in while the destination is created is caught, the new folder is removed and nothing stays in the refused tree', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    const parent = join(env.home, 'lighter-archive');
    const refusedTree = join(env.home, 'sandbox', 'data');
    mkdirSync(parent, { recursive: true });
    mkdirSync(refusedTree, { recursive: true });
    writeFileSync(
      join(env.binDir, 'mkdir'),
      [
        '#!/bin/sh',
        'for a; do last="$a"; done',
        'if [ "$last" = "$STUB_MKDIR_TRIGGER" ]; then',
        '  rmdir "$STUB_MKDIR_SWAP" && ln -s "$STUB_MKDIR_INTO" "$STUB_MKDIR_SWAP"',
        'fi',
        'exec /bin/mkdir "$@"',
        '',
      ].join('\n'),
      'utf8',
    );
    chmodSync(join(env.binDir, 'mkdir'), 0o755);

    const res = runScript(env, 'pull', env.destDir, {
      STUB_MKDIR_TRIGGER: env.destDir,
      STUB_MKDIR_SWAP: parent,
      STUB_MKDIR_INTO: refusedTree,
    });
    expect(res.status).toBe(2);
    expect(res.stderr).toContain('destination moved while it was created');
    expect(res.stderr).toContain('destination refused');
    expect(lastNonEmptyLine(res.stdout)).toBe('PULL_EXIT 2');
    expect(readdirSync(refusedTree)).toEqual([]);
    expect(readCurlCalls(env.curlLog)).toHaveLength(0);
  });

  it('43. S1: a link swapped in after the lock was taken is caught, the lock is removed again and nothing stays in the refused tree', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    const refusedTree = join(env.home, 'sandbox', 'data');
    mkdirSync(refusedTree, { recursive: true });
    mkdirSync(env.destDir, { recursive: true });
    writeFileSync(
      join(env.binDir, 'mkdir'),
      [
        '#!/bin/sh',
        'for a; do last="$a"; done',
        'if [ "$last" = "$STUB_MKDIR_TRIGGER" ]; then',
        '  /bin/mv "$STUB_MKDIR_SWAP" "$STUB_MKDIR_SWAP.moved" && ln -s "$STUB_MKDIR_INTO" "$STUB_MKDIR_SWAP"',
        'fi',
        'exec /bin/mkdir "$@"',
        '',
      ].join('\n'),
      'utf8',
    );
    chmodSync(join(env.binDir, 'mkdir'), 0o755);

    const res = runScript(env, 'pull', env.destDir, {
      STUB_MKDIR_TRIGGER: join(env.destDir, '.lock'),
      STUB_MKDIR_SWAP: env.destDir,
      STUB_MKDIR_INTO: refusedTree,
    });
    expect(res.status).toBe(2);
    expect(res.stderr).toContain('destination moved after it was approved');
    expect(res.stderr).toContain('destination refused');
    expect(readdirSync(refusedTree)).toEqual([]);
    expect(readCurlCalls(env.curlLog)).toHaveLength(0);
  });

  it('44. S2: the refused trees apply to the home of the account as well as to HOME, also with the override, and a line says so', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    const stubHome = join(env.root, 'stubhome');
    writeFileSync(
      join(env.binDir, 'getent'),
      '#!/bin/sh\necho "$STUB_GETENT_LINE"\n',
      'utf8',
    );
    chmodSync(join(env.binDir, 'getent'), 0o755);
    const base = { STUB_GETENT_LINE: `stub:x:1000:1000::${stubHome}:/bin/sh` };

    const dest = join(stubHome, 'sandbox', 'x');
    const res = runScript(env, 'pull', dest, { ...base, LIGHTER_ARCHIVE_ALLOW_DEST: dest });
    expect(res.status).toBe(2);
    expect(res.stderr).toContain('destination refused');
    expect(res.stdout).toContain(`note: HOME (${env.home}) is not the home folder of the account (${stubHome})`);
    expect(existsSync(stubHome)).toBe(false);

    // The home of the account itself, and a folder that contains it, are refused as well.
    for (const d of [stubHome, env.root]) {
      const r = runScript(env, 'pull', d, { ...base, LIGHTER_ARCHIVE_ALLOW_DEST: d });
      expect(r.status, d).toBe(2);
      expect(r.stderr, d).toContain('destination refused');
    }
    expect(existsSync(stubHome)).toBe(false);

    // The agreed parent stays under HOME, and the agreed place still works.
    const ok = runScript(env, 'pull', env.destDir, base);
    expect(ok.status).toBe(0);

    // When both homes are the same folder there is no note.
    const same = runScript(env, 'verify', env.destDir, { STUB_GETENT_LINE: `stub:x:1000:1000::${env.home}:/bin/sh` });
    expect(same.status).toBe(0);
    expect(same.stdout).not.toContain('note: HOME');
  });

  it('45. S3: a flock run does not delete the lock folder of a live mkdir-mode run, and still clears one of a dead process', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    writeFileSync(join(env.binDir, 'flock'), '#!/bin/sh\nexit 0\n', 'utf8');
    chmodSync(join(env.binDir, 'flock'), 0o755);
    const lockDir = join(env.destDir, '.lock');
    mkdirSync(lockDir, { recursive: true });
    writeFileSync(join(lockDir, 'pid'), String(process.pid));

    const live = runScript(env, 'pull', env.destDir, { LIGHTER_ARCHIVE_LOCK: 'auto' });
    expect(live.status).toBe(3);
    expect(live.stderr).toContain('another run holds lock');
    expect(lastNonEmptyLine(live.stdout)).toBe('PULL_EXIT 3');
    expect(readFileSync(join(lockDir, 'pid'), 'utf8')).toBe(String(process.pid));
    expect(readCurlCalls(env.curlLog)).toHaveLength(0);

    // The reverse order stays refused: the mkdir lock sees the same live pid.
    const reverse = runScript(env, 'pull', env.destDir, { LIGHTER_ARCHIVE_LOCK: 'mkdir' });
    expect(reverse.status).toBe(3);
    expect(reverse.stderr).toContain('another run holds lock');

    // A lock folder of a process that has ended is a leftover and is cleared.
    const deadPid = spawnSync(process.execPath, ['-e', '0']).pid;
    writeFileSync(join(lockDir, 'pid'), String(deadPid));
    const dead = runScript(env, 'pull', env.destDir, { LIGHTER_ARCHIVE_LOCK: 'auto' });
    expect(dead.status).toBe(0);
    expect(existsSync(lockDir)).toBe(false);
  });

  it('46. S4: pull and verify print one hash name, the sha256 of the raw SHA256SUMS file, whatever the order of its lines', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    expect(runScript(env, 'pull', env.destDir).status).toBe(0);
    const sumsPath = join(env.destDir, 'SHA256SUMS');
    // Acceptance order that differs from the sorted order.
    const lines = readFileSync(sumsPath, 'utf8').trim().split('\n');
    writeFileSync(sumsPath, `${[...lines].reverse().join('\n')}\n`);
    const raw = sha256Hex(readFileSync(sumsPath));
    const sorted = sha256Hex(`${[...lines].sort().join('\n')}\n`);
    expect(raw).not.toBe(sorted);

    const ver = runScript(env, 'verify', env.destDir);
    expect(ver.status).toBe(0);
    expect(ver.stdout).toContain(`SUMS_SHA256 ${raw}`);
    expect(ver.stdout).not.toContain(sorted);
    expect(ver.stdout.toLowerCase()).not.toContain('sums_sha256=');

    const again = runScript(env, 'pull', env.destDir);
    expect(again.status).toBe(0);
    expect(again.stdout).toContain(`SUMS_SHA256 ${raw}`);
    expect(again.stdout.toLowerCase()).not.toContain('sums_sha256=');
  });

  it('47. S5a: a run killed after the sums line, or after the sidecar line, loses no ETag: the next run records the day with it', () => {
    // Kill 1: the sidecar rename fails right after the sums line was written.
    const env = setupEnv(THREE_DAYS);
    const sources = stageSources(env);
    writeFileSync(
      join(env.binDir, 'mv'),
      [
        '#!/bin/sh',
        'for a; do last="$a"; done',
        'case "$last" in',
        '  *SOURCE-HEADERS.tsv) if [ -n "$STUB_MV_DIE" ]; then exit 1; fi ;;',
        'esac',
        'exec /bin/mv "$@"',
        '',
      ].join('\n'),
      'utf8',
    );
    chmodSync(join(env.binDir, 'mv'), 0o755);
    const killed = runScript(env, 'pull', env.destDir, { STUB_MV_DIE: '1' });
    expect(killed.status).toBe(1);
    const f1 = join(env.destDir, `date=${DAY1}.trades.parquet`);
    expect(existsSync(f1)).toBe(true);
    expect(readFileSync(join(env.destDir, 'SHA256SUMS'), 'utf8')).toContain(`date=${DAY1}.trades.parquet`);
    expect(sourceHeaderRows(env.destDir)).toHaveLength(0);
    expect(existsSync(`${f1}.part.etag`)).toBe(true);

    rmSync(env.curlLog, { force: true });
    const next = runScript(env, 'pull', env.destDir);
    expect(next.status).toBe(0);
    expect(lastNonEmptyLine(next.stdout)).toBe('PULL_EXIT 0');
    const rows = sourceHeaderRows(env.destDir);
    expect(rows.map((r) => r[4])).toEqual(['match', 'match', 'match']);
    expect(rows[0][2]).toBe(`"${md5Hex(sources.get(DAY1)!)}"`);
    expect(rows[0][1]).toBe(String(THREE_DAYS[0].bytes));
    expect(readdirSync(env.destDir).filter((n) => /\.(part|etag|hdr)$/.test(n))).toEqual([]);
    expect(runScript(env, 'verify', env.destDir).status).toBe(0);

    // Kill 2: the removal of the evidence files fails after both lines were written.
    const env2 = setupEnv(THREE_DAYS);
    stageSources(env2);
    writeFileSync(
      join(env2.binDir, 'rm'),
      [
        '#!/bin/sh',
        'for a; do',
        '  case "$a" in',
        '    *.part.etag) if [ -n "$STUB_RM_DIE" ]; then exit 1; fi ;;',
        '  esac',
        'done',
        'exec /bin/rm "$@"',
        '',
      ].join('\n'),
      'utf8',
    );
    chmodSync(join(env2.binDir, 'rm'), 0o755);
    const killed2 = runScript(env2, 'pull', env2.destDir, { STUB_RM_DIE: '1' });
    expect(killed2.status).toBe(1);
    const g1 = join(env2.destDir, `date=${DAY1}.trades.parquet`);
    expect(sourceHeaderRows(env2.destDir).map((r) => r[4])).toEqual(['match']);
    expect(existsSync(`${g1}.part.etag`)).toBe(true);
    const next2 = runScript(env2, 'pull', env2.destDir);
    expect(next2.status).toBe(0);
    expect(sourceHeaderRows(env2.destDir).map((r) => r[4])).toEqual(['match', 'match', 'match']);
    expect(readdirSync(env2.destDir).filter((n) => /\.(part|etag|hdr)$/.test(n))).toEqual([]);
  });

  it('48. S5b: a second mismatch of a day keeps both .bad files, the log is append only, verify counts both and still passes after a good retry', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    writeFileSync(join(env.srcDir, `date=${DAY2}.etag`), `"${'0'.repeat(32)}"`);
    expect(runScript(env, 'pull', env.destDir).status).toBe(1);
    expect(runScript(env, 'pull', env.destDir).status).toBe(1);
    const base = join(env.destDir, `date=${DAY2}.trades.parquet`);
    expect(existsSync(`${base}.bad`)).toBe(true);
    expect(existsSync(`${base}.bad.2`)).toBe(true);
    const log = readFileSync(join(env.destDir, 'MISMATCH-LOG.tsv'), 'utf8').trim().split('\n');
    expect(log).toHaveLength(2);

    rmSync(join(env.srcDir, `date=${DAY2}.etag`));
    expect(runScript(env, 'pull', env.destDir).status).toBe(0);
    expect(existsSync(`${base}.bad`)).toBe(true);
    expect(existsSync(`${base}.bad.2`)).toBe(true);
    expect(readFileSync(join(env.destDir, 'MISMATCH-LOG.tsv'), 'utf8').trim().split('\n')).toHaveLength(2);
    const ver = runScript(env, 'verify', env.destDir);
    expect(ver.status).toBe(0);
    expect(ver.stdout).toContain('bad_files_kept=2');
    expect(ver.stdout).toContain(`NOTE kept refused file date=${DAY2}.trades.parquet.bad.2`);
    expect(ver.stdout).toContain('mismatch_log lines=2');
  });

  it('49. S6: pull, verify and head print the sha256 of the day list, and another list gives another value', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    const want = sha256Hex(readFileSync(env.daysFile));
    const pull = runScript(env, 'pull', env.destDir);
    expect(pull.status).toBe(0);
    expect(pull.stdout).toContain(`days_sha256=${want}`);
    const ver = runScript(env, 'verify', env.destDir);
    expect(ver.stdout).toContain(`days_sha256=${want}`);
    const head = runScript(env, 'head', env.destDir);
    expect(head.stdout).toContain(`days_sha256=${want}`);

    const other = join(env.root, 'other-days.tsv');
    writeFileSync(other, `# other\n${THREE_DAYS.map((d) => `${d.date}\t${d.bytes + 1}`).join('\n')}\n`);
    const wantOther = sha256Hex(readFileSync(other));
    expect(wantOther).not.toBe(want);
    const v2 = runScript(env, 'verify', env.destDir, { DAYS_FILE: other });
    expect(v2.stdout).toContain(`days_sha256=${wantOther}`);
    expect(v2.stdout).not.toContain(want);
  });

  it('50. minor 1: the mode of a folder the tool did not create is left alone, except the agreed parent itself', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    // The parent is overridden to an existing folder (here HOME itself): its mode stays.
    mkdirSync(env.home, { recursive: true });
    chmodSync(env.home, 0o755);
    const dest = join(env.home, 'archive-x', 'e1');
    const res = runScript(env, 'pull', dest, { LIGHTER_ARCHIVE_PARENT: env.home });
    expect(res.status).toBe(0);
    expect(modeOf(env.home)).toBe(0o755);
    expect(modeOf(join(env.home, 'archive-x'))).toBe(0o700);
    expect(modeOf(dest)).toBe(0o700);

    // A pre-existing overridden parent that is not HOME.
    const parent = join(env.root, 'par');
    mkdirSync(parent);
    chmodSync(parent, 0o750);
    const res2 = runScript(env, 'pull', join(parent, 'e1'), { LIGHTER_ARCHIVE_PARENT: parent });
    expect(res2.status).toBe(0);
    expect(modeOf(parent)).toBe(0o750);

    // The agreed parent itself is still set to 700 when it existed.
    const agreed = join(env.home, 'lighter-archive');
    mkdirSync(agreed);
    chmodSync(agreed, 0o755);
    expect(runScript(env, 'pull', env.destDir).status).toBe(0);
    expect(modeOf(agreed)).toBe(0o700);
  });

  it('51. minor 2: a MIN_FREE_GB with more than 4 digits is refused with exit 2', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    for (const v of ['10000', '00060', '99999999999999999999']) {
      const res = runScript(env, 'pull', env.destDir, { MIN_FREE_GB: v });
      expect(res.status, v).toBe(2);
      expect(res.stderr, v).toContain('more than 4 digits');
      expect(lastNonEmptyLine(res.stdout), v).toBe('PULL_EXIT 2');
    }
    expect(readCurlCalls(env.curlLog)).toHaveLength(0);
    expect(existsSync(env.destDir)).toBe(false);
    expect(runScript(env, 'pull', env.destDir, { MIN_FREE_GB: '9999', STUB_FREE_KB: String(10000 * 1048576) }).status).toBe(0);
  });

  it('52. minor 3: head follows a redirect like the pull does, with the protocol options, and still starts with -q', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    expect(runScript(env, 'head', env.destDir).status).toBe(0);
    const calls = readCurlCalls(env.curlLog);
    expect(calls).toHaveLength(3);
    for (const args of calls) {
      expect(args[0]).toBe('-q');
      expect(args).toContain('-I');
      expect(args).toContain('--location');
      expect(hasPair(args, '--proto', '=https')).toBe(true);
      expect(hasPair(args, '--proto-redir', '=https')).toBe(true);
    }
  });

  it('53. minor 4: files of an earlier run are narrowed to mode 600 at start, the lock file too', () => {
    const env = setupEnv(THREE_DAYS);
    writeFileSync(join(env.binDir, 'flock'), '#!/bin/sh\nexit 0\n', 'utf8');
    chmodSync(join(env.binDir, 'flock'), 0o755);
    mkdirSync(env.destDir, { recursive: true });
    const names = ['SHA256SUMS', 'SOURCE-HEADERS.tsv', 'MISMATCH-LOG.tsv', '.lock.flock'];
    for (const n of names) {
      writeFileSync(join(env.destDir, n), '');
      chmodSync(join(env.destDir, n), 0o644);
    }
    // No source files: every day fails, so nothing rewrites these files and only the start can have narrowed them.
    const res = runScript(env, 'pull', env.destDir, { LIGHTER_ARCHIVE_LOCK: 'auto' });
    expect(res.status).toBe(1);
    for (const n of names) {
      expect(modeOf(join(env.destDir, n)), n).toBe(0o600);
    }
  });

  function installSidecarKillStub(env: TestEnv): void {
    // The rename of the sidecar fails while STUB_MV_DIE is set: a run killed right after the sums line.
    writeFileSync(
      join(env.binDir, 'mv'),
      [
        '#!/bin/sh',
        'for a; do last="$a"; done',
        'case "$last" in',
        '  *SOURCE-HEADERS.tsv) if [ -n "$STUB_MV_DIE" ]; then exit 1; fi ;;',
        'esac',
        'exec /bin/mv "$@"',
        '',
      ].join('\n'),
      'utf8',
    );
    chmodSync(join(env.binDir, 'mv'), 0o755);
  }

  it('54. round 4 item 1a: after head, a pull killed between the rename and the sidecar line still records the ETag as match', () => {
    const env = setupEnv(THREE_DAYS);
    const sources = stageSources(env);
    installSidecarKillStub(env);
    expect(runScript(env, 'head', env.destDir).status).toBe(0);
    expect(sourceHeaderRows(env.destDir).map((r) => r[4])).toEqual(['n/a-head-only', 'n/a-head-only', 'n/a-head-only']);

    const killed = runScript(env, 'pull', env.destDir, { STUB_MV_DIE: '1' });
    expect(killed.status).toBe(1);
    const f1 = join(env.destDir, `date=${DAY1}.trades.parquet`);
    expect(existsSync(f1)).toBe(true);
    expect(existsSync(`${f1}.part.etag`)).toBe(true);
    expect(sourceHeaderRows(env.destDir)[0][4]).toBe('n/a-head-only');

    const next = runScript(env, 'pull', env.destDir);
    expect(next.status).toBe(0);
    expect(lastNonEmptyLine(next.stdout)).toBe('PULL_EXIT 0');
    const rows = sourceHeaderRows(env.destDir);
    expect(rows[0][4]).toBe('match');
    expect(rows[0][2]).toBe(`"${md5Hex(sources.get(DAY1)!)}"`);
    expect(rows.map((r) => r[4])).toEqual(['match', 'match', 'match']);
    expect(readdirSync(env.destDir).filter((n) => /\.(part|etag|hdr)$/.test(n))).toEqual([]);
  });

  it('55. round 4 item 1b: a day that mismatched and was retried well, with the retry killed before the sidecar line, ends as match without SOURCE_MISMATCH, log and .bad kept', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    installSidecarKillStub(env);
    writeFileSync(join(env.srcDir, `date=${DAY2}.etag`), `"${'0'.repeat(32)}"`);
    expect(runScript(env, 'pull', env.destDir).status).toBe(1);
    const base = join(env.destDir, `date=${DAY2}.trades.parquet`);
    expect(existsSync(`${base}.bad`)).toBe(true);
    expect(sourceHeaderRows(env.destDir).find((r) => r[0] === DAY2)?.[4]).toBe('MISMATCH');

    rmSync(join(env.srcDir, `date=${DAY2}.etag`));
    const killed = runScript(env, 'pull', env.destDir, { STUB_MV_DIE: '1' });
    expect(killed.status).toBe(1);
    expect(existsSync(base)).toBe(true);
    expect(sourceHeaderRows(env.destDir).find((r) => r[0] === DAY2)?.[4]).toBe('MISMATCH');

    const next = runScript(env, 'pull', env.destDir);
    expect(next.status).toBe(0);
    expect(next.stdout).not.toContain('SOURCE_MISMATCH');
    expect(lastNonEmptyLine(next.stdout)).toBe('PULL_EXIT 0');
    expect(sourceHeaderRows(env.destDir).map((r) => r[4])).toEqual(['match', 'match', 'match']);
    const ver = runScript(env, 'verify', env.destDir);
    expect(ver.status).toBe(0);
    expect(ver.stdout).not.toContain('SOURCE_MISMATCH');
    expect(existsSync(`${base}.bad`)).toBe(true);
    expect(readFileSync(join(env.destDir, 'MISMATCH-LOG.tsv'), 'utf8').trim().split('\n')).toHaveLength(1);
    expect(readdirSync(env.destDir).filter((n) => /\.(part|etag|hdr)$/.test(n))).toEqual([]);
  });

  it('56. round 4 item 1c: with no evidence an existing line is kept and a day without a line gets n/a-preexisting', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    expect(runScript(env, 'pull', env.destDir).status).toBe(0);
    const file = join(env.destDir, 'SOURCE-HEADERS.tsv');
    const rows = sourceHeaderRows(env.destDir);
    rows[0][4] = 'n/a-head-only';
    const kept = rows.filter((r) => r[0] !== DAY2);
    writeFileSync(file, `${kept.map((r) => r.join('\t')).join('\n')}\n`, { mode: 0o600 });
    expect(readdirSync(env.destDir).filter((n) => /\.(part|etag|hdr)$/.test(n))).toEqual([]);

    const res = runScript(env, 'pull', env.destDir);
    expect(res.status).toBe(0);
    const after = sourceHeaderRows(env.destDir);
    expect(after.find((r) => r[0] === DAY1)?.[4]).toBe('n/a-head-only');
    expect(after.find((r) => r[0] === DAY2)?.[4]).toBe('n/a-preexisting');
    expect(after.find((r) => r[0] === DAY3)?.[4]).toBe('match');
  });

  it('57. round 4 item 2a: a destination swapped for a link into a refused tree before the chmod is caught before the chmod, the target mode stays', () => {
    const env = setupEnv(THREE_DAYS);
    stageSources(env);
    const refusedTree = join(env.home, 'sandbox', 'data');
    mkdirSync(refusedTree, { recursive: true });
    chmodSync(refusedTree, 0o755);
    mkdirSync(env.destDir, { recursive: true });
    // The account lookup runs after the destination was resolved and before anything is created or chmodded.
    writeFileSync(
      join(env.binDir, 'getent'),
      [
        '#!/bin/sh',
        'if [ ! -L "$STUB_SWAP" ]; then',
        '  /bin/mv "$STUB_SWAP" "$STUB_SWAP.moved" && ln -s "$STUB_INTO" "$STUB_SWAP"',
        'fi',
        'echo "stub:x:1000:1000::$STUB_HOME:/bin/sh"',
        '',
      ].join('\n'),
      'utf8',
    );
    chmodSync(join(env.binDir, 'getent'), 0o755);

    const res = runScript(env, 'pull', env.destDir, {
      STUB_SWAP: env.destDir,
      STUB_INTO: refusedTree,
      STUB_HOME: env.home,
    });
    expect(res.status).toBe(2);
    expect(res.stderr).toContain('destination moved after it was approved');
    expect(modeOf(refusedTree)).toBe(0o755);
    expect(readdirSync(refusedTree)).toEqual([]);
    expect(readCurlCalls(env.curlLog)).toHaveLength(0);
  });

  it('58. round 4 item 2b: a destination swapped for a link before the lock is caught first, no lock file is made and a lock folder in the refused tree is untouched, in both lock modes', () => {
    for (const lockMode of ['auto', 'mkdir']) {
      const env = setupEnv(THREE_DAYS);
      stageSources(env);
      writeFileSync(join(env.binDir, 'flock'), '#!/bin/sh\nexit 0\n', 'utf8');
      chmodSync(join(env.binDir, 'flock'), 0o755);
      const refusedTree = join(env.home, 'sandbox', 'data');
      mkdirSync(join(refusedTree, '.lock'), { recursive: true });
      const deadPid = String(spawnSync(process.execPath, ['-e', '0']).pid);
      writeFileSync(join(refusedTree, '.lock', 'pid'), deadPid);
      mkdirSync(env.destDir, { recursive: true });
      // The chmod of the agreed parent is the last step of the destination setup, right before the lock.
      writeFileSync(
        join(env.binDir, 'chmod'),
        [
          '#!/bin/sh',
          'for a; do last="$a"; done',
          'if [ "$last" = "$STUB_TRIGGER" ] && [ ! -L "$STUB_SWAP" ]; then',
          '  /bin/mv "$STUB_SWAP" "$STUB_SWAP.moved" && ln -s "$STUB_INTO" "$STUB_SWAP"',
          'fi',
          'exec /bin/chmod "$@"',
          '',
        ].join('\n'),
        'utf8',
      );
      chmodSync(join(env.binDir, 'chmod'), 0o755);

      const res = runScript(env, 'pull', env.destDir, {
        LIGHTER_ARCHIVE_LOCK: lockMode,
        STUB_TRIGGER: join(env.home, 'lighter-archive'),
        STUB_SWAP: env.destDir,
        STUB_INTO: refusedTree,
      });
      expect(res.status, lockMode).toBe(2);
      expect(res.stderr, lockMode).toContain('destination moved after it was approved');
      expect(existsSync(join(refusedTree, '.lock.flock')), lockMode).toBe(false);
      expect(readdirSync(refusedTree), lockMode).toEqual(['.lock']);
      expect(readFileSync(join(refusedTree, '.lock', 'pid'), 'utf8'), lockMode).toBe(deadPid);
      expect(readCurlCalls(env.curlLog), lockMode).toHaveLength(0);
    }
  });
});
