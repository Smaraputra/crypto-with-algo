// @vitest-environment node
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import {
  chmodSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';

const SCRIPT = join(__dirname, 'lighter-archive-pull.sh');
const DAYS_TSV = join(__dirname, 'lighter-archive-days.tsv');

interface TestEnv {
  root: string;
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

function setupEnv(days: Array<{ date: string; bytes: number; rows?: number }>): TestEnv {
  const root = mkdtempSync(join(tmpdir(), 'lighter-pull-test-'));
  activeRoots.push(root);
  const binDir = join(root, 'bin');
  const srcDir = join(root, 'src');
  const destDir = join(root, 'dest');
  const daysFile = join(root, 'days.tsv');
  const curlLog = join(root, 'curl.log');

  mkdirSync(binDir, { recursive: true });
  mkdirSync(srcDir, { recursive: true });

  const curlStub = `#!${process.execPath}
const fs = require('node:fs');
const path = require('node:path');

const args = process.argv.slice(2);
const logFile = process.env.STUB_CURL_LOG;
if (logFile) {
  fs.appendFileSync(logFile, JSON.stringify(args) + '\\n');
}

let outPath = '';
let resume = false;
let etagFile = '';
let ifMatch = '';
let maxFilesize = Infinity;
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
const srcPath = path.join(process.env.STUB_SOURCE_DIR || '', 'date=' + date + '.trades.parquet');
if (!fs.existsSync(srcPath)) {
  process.stderr.write('stub curl: 404 for ' + date + '\\n');
  process.exit(22);
}

const srcBuf = fs.readFileSync(srcPath);
const etag = '"' + require('node:crypto').createHash('sha1').update(srcBuf).digest('hex') + '"';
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
} else {
  fs.writeFileSync(outPath, srcBuf);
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

  const lines = ['# test days', ...days.map((d) => `${d.date}\t${d.bytes}\t${d.rows ?? 10}`)];
  writeFileSync(daysFile, `${lines.join('\n')}\n`, 'utf8');

  return {
    root,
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
): { status: number | null; stdout: string; stderr: string; out: string } {
  const res = spawnSync('bash', [SCRIPT, mode, dest], {
    env: {
      ...process.env,
      PATH: `${env.binDir}:${process.env.PATH ?? ''}`,
      DAYS_FILE: env.daysFile,
      MIN_FREE_GB: '1',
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
    expect(res.stdout).toContain('days=3 present=0 downloaded=3 failed=0 free_gb=10');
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
    expect(second.stdout).toContain('days=3 present=3 downloaded=0 failed=0 free_gb=10');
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
    const etag0 = `"${createHash('sha1').update(firstBuf).digest('hex')}"`;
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
      { name: 'after LAST_DATE', content: '2026-07-01\t100\t10\n' },
      { name: 'before FIRST_DATE', content: '2025-01-16\t100\t10\n' },
      { name: 'malformed line', content: '2025-01-17 bad 10\n' },
      { name: 'repeated date', content: '2025-01-17\t100\t10\n2025-01-17\t200\t20\n' },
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

    expect(existsSync(join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet.bad`))).toBe(false);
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
    const sortedSums = `${origSums.trimEnd().split('\n').sort().join('\n')}\n`;
    const expectedSumsSha = sha256Hex(sortedSums);
    const totalBytes = THREE_DAYS.reduce((acc, d) => acc + d.bytes, 0);

    const ok = runScript(env, 'verify', env.destDir);
    expect(ok.status).toBe(0);
    expect(ok.stdout).toContain(`files=3 bytes=${totalBytes} sums_sha256=${expectedSumsSha} free_gb=10`);
    expect(lastNonEmptyLine(ok.stdout)).toBe('VERIFY_EXIT 0');
    expect(readCurlCalls(env.curlLog)).toHaveLength(0);

    // HASH: flip 1 byte in day 1 while keeping exact size
    const day1Path = join(env.destDir, `date=${THREE_DAYS[0].date}.trades.parquet`);
    const mutated = Buffer.from(sources.get(THREE_DAYS[0].date)!);
    mutated[0] = mutated[0] ^ 0xff;
    writeFileSync(day1Path, mutated);
    const hashRes = runScript(env, 'verify', env.destDir);
    expect(hashRes.status).toBe(1);
    expect(hashRes.stdout).toContain(`HASH date=${THREE_DAYS[0].date}.trades.parquet`);
    expect(lastNonEmptyLine(hashRes.stdout)).toBe('VERIFY_EXIT 1');
    writeFileSync(day1Path, sources.get(THREE_DAYS[0].date)!);

    // MISSING: delete day 2
    const day2Path = join(env.destDir, `date=${THREE_DAYS[1].date}.trades.parquet`);
    rmSync(day2Path);
    const missingRes = runScript(env, 'verify', env.destDir);
    expect(missingRes.status).toBe(1);
    expect(missingRes.stdout).toContain(`MISSING date=${THREE_DAYS[1].date}.trades.parquet`);
    expect(lastNonEmptyLine(missingRes.stdout)).toBe('VERIFY_EXIT 1');
    writeFileSync(day2Path, sources.get(THREE_DAYS[1].date)!);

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
        expect(parts).toHaveLength(3);
        return {
          date: parts[0],
          bytes: Number(parts[1]),
          rows: Number(parts[2]),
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
    expect(badMode.stderr).toContain('Usage:');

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
    writeFileSync(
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
    writeFileSync(`${base}.etag`, `"${createHash('sha1').update(v1).digest('hex')}"`);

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
    for (const word of ['PART ', 'BAD ', 'TEMP ', 'LOCKED', 'SUMS_DUPLICATE', 'SUMS_MALFORMED', 'SUMS_EXTRA']) {
      expect(res.stdout, word).toContain(word);
    }
    expect(lastNonEmptyLine(res.stdout)).toBe('VERIFY_EXIT 1');
  });

  it('16. a pull never ends in success on a folder whose content differs from its recorded hash', () => {
    const env = setupEnv(THREE_DAYS);
    for (const d of THREE_DAYS) writeSourceDay(env.srcDir, d.date, makePayload(d.date, d.bytes));
    expect(runScript(env, 'pull', env.destDir).status).toBe(0);
    const f = join(env.destDir, `date=${THREE_DAYS[1].date}.trades.parquet`);
    const damaged = Buffer.from(readFileSync(f));
    damaged[7] = damaged[7] ^ 0xff;
    writeFileSync(f, damaged);

    const res = runScript(env, 'pull', env.destDir);
    expect(res.status).toBe(1);
    expect(res.stdout).toContain('HASH ');
    expect(lastNonEmptyLine(res.stdout)).toBe('PULL_EXIT 1');
  });

  it('17. day lists with a gap, a leading zero or an impossible date exit 2 before any work', () => {
    const cases: Array<[string, string]> = [
      ['gap', '2025-01-17\t1024\t1\n2025-01-19\t1024\t1\n'],
      ['leading zero', '2025-01-17\t01024\t1\n'],
      ['rows leading zero', '2025-01-17\t1024\t08\n'],
      ['impossible date', '2025-02-30\t1024\t1\n'],
      ['out of order', '2025-01-18\t1024\t1\n2025-01-17\t1024\t1\n'],
    ];
    for (const [label, body] of cases) {
      const env = setupEnv(THREE_DAYS);
      writeFileSync(env.daysFile, body);
      const res = runScript(env, 'pull', env.destDir);
      expect(res.status, label).toBe(2);
      expect(readCurlCalls(env.curlLog), label).toHaveLength(0);
    }
    const env = setupEnv(THREE_DAYS);
    writeFileSync(env.daysFile, '2025-02-28\t1024\t1\n2025-03-01\t1024\t1\n');
    expect(runScript(env, 'verify', env.destDir).status).toBe(0 | 1);
    writeFileSync(env.daysFile, '2025-02-27\t1\t1\n2025-02-28\t1\t1\n2025-03-01\t1\t1\n');
    expect(runScript(env, 'verify', env.destDir).stdout).not.toContain('does not follow');
  });

  it('18. a lock of a dead process is taken over, a lock of a live process is respected', () => {
    const env = setupEnv(THREE_DAYS);
    for (const d of THREE_DAYS) writeSourceDay(env.srcDir, d.date, makePayload(d.date, d.bytes));
    mkdirSync(join(env.destDir, '.lock'), { recursive: true });
    writeFileSync(join(env.destDir, '.lock', 'pid'), String(process.pid));
    const live = runScript(env, 'pull', env.destDir);
    expect(live.status).toBe(3);
    expect(readCurlCalls(env.curlLog)).toHaveLength(0);

    writeFileSync(join(env.destDir, '.lock', 'pid'), '999999');
    const dead = runScript(env, 'pull', env.destDir);
    expect(dead.status).toBe(0);
    expect(dead.out).toContain('taking over the lock of process 999999');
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
