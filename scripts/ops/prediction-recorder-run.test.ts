// @vitest-environment node
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

import { afterEach, beforeEach, describe, expect, it } from 'vitest';

const SCRIPT = path.join(__dirname, 'prediction-recorder-run.sh');
const GB_IN_KB = 1024 * 1024;

interface Harness {
  home: string;
  appReal: string;
  outDir: string;
  locksDir: string;
  binDir: string;
  dockerLog: string;
  flockLog: string;
  dfLog: string;
}

let tmpRoot: string;

beforeEach(() => {
  tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'prediction-run-'));
});

afterEach(() => {
  fs.rmSync(tmpRoot, { recursive: true, force: true });
});

function writeExecutable(filePath: string, content: string): void {
  fs.writeFileSync(filePath, content);
  fs.chmodSync(filePath, 0o755);
}

function setupHarness(): Harness {
  const caseDir = fs.mkdtempSync(path.join(tmpRoot, 'case-'));
  const home = path.join(caseDir, 'recorders');
  const appCommit = path.join(home, 'app-abc123def');
  const outDir = path.join(home, 'out');
  const locksDir = path.join(home, 'locks');
  const binDir = path.join(caseDir, 'bin');
  const dockerLog = path.join(caseDir, 'docker.log');
  const flockLog = path.join(caseDir, 'flock.log');
  const dfLog = path.join(caseDir, 'df.log');

  fs.mkdirSync(path.join(appCommit, 'scripts', 'research'), { recursive: true });
  fs.mkdirSync(path.join(appCommit, 'src'), { recursive: true });
  fs.mkdirSync(outDir, { recursive: true });
  fs.mkdirSync(locksDir, { recursive: true });
  fs.mkdirSync(binDir, { recursive: true });

  fs.writeFileSync(path.join(appCommit, 'scripts', 'research', 'prediction-recorder.ts'), '// stub\n');
  fs.writeFileSync(path.join(appCommit, 'tsconfig.json'), '{}\n');
  fs.writeFileSync(path.join(appCommit, 'REVISION'), 'abc123def\n');
  fs.symlinkSync('app-abc123def', path.join(home, 'app'));

  writeExecutable(
    path.join(binDir, 'docker'),
    [
      '#!/bin/bash',
      'for arg in "$@"; do',
      '  printf "%s\\n" "$arg" >> "$FAKE_DOCKER_LOG"',
      'done',
      'printf -- "--END--\\n" >> "$FAKE_DOCKER_LOG"',
      'exit "${FAKE_DOCKER_EXIT:-0}"',
      '',
    ].join('\n')
  );

  writeExecutable(
    path.join(binDir, 'flock'),
    [
      '#!/bin/bash',
      'for arg in "$@"; do',
      '  printf "%s\\n" "$arg" >> "$FAKE_FLOCK_LOG"',
      'done',
      'printf -- "--END--\\n" >> "$FAKE_FLOCK_LOG"',
      'exit "${FAKE_FLOCK_EXIT:-0}"',
      '',
    ].join('\n')
  );

  writeExecutable(
    path.join(binDir, 'df'),
    [
      '#!/bin/bash',
      'for arg in "$@"; do',
      '  printf "%s\\n" "$arg" >> "$FAKE_DF_LOG"',
      'done',
      'printf -- "--END--\\n" >> "$FAKE_DF_LOG"',
      'if [ "${FAKE_DF_EMPTY:-0}" = "1" ]; then',
      '  exit "${FAKE_DF_EXIT:-0}"',
      'fi',
      'if [ -n "${FAKE_DF_CUSTOM:-}" ]; then',
      '  printf "%s\\n" "$FAKE_DF_CUSTOM"',
      '  exit "${FAKE_DF_EXIT:-0}"',
      'fi',
      'free_kb="${FAKE_DF_FREE_KB:-104857600}"',
      'printf "Filesystem 1024-blocks Used Available Capacity Mounted on\\n"',
      'printf "/dev/disk1 209715200 104857600 %s 50%% /out\\n" "$free_kb"',
      '',
    ].join('\n')
  );

  return {
    home,
    appReal: fs.realpathSync(appCommit),
    outDir,
    locksDir,
    binDir,
    dockerLog,
    flockLog,
    dfLog,
  };
}

function readCalls(logFile: string): string[][] {
  if (!fs.existsSync(logFile)) return [];
  const raw = fs.readFileSync(logFile, 'utf8');
  const lines = raw.split('\n');
  const calls: string[][] = [];
  let current: string[] = [];
  for (const line of lines) {
    if (line === '--END--') {
      calls.push(current);
      current = [];
    } else if (line !== '' || current.length > 0) {
      current.push(line);
    }
  }
  return calls;
}

function runScript(
  h: Harness,
  args: string[] = [],
  extraEnv: Record<string, string> = {}
): {
  status: number | null;
  pid: number;
  stdout: string;
  stderr: string;
  dockerCalls: string[][];
  flockCalls: string[][];
  dfCalls: string[][];
} {
  const res = spawnSync('bash', [SCRIPT, ...args], {
    env: {
      ...process.env,
      PATH: `${h.binDir}:${process.env.PATH ?? ''}`,
      RECORDERS_HOME: h.home,
      FAKE_DOCKER_LOG: h.dockerLog,
      FAKE_FLOCK_LOG: h.flockLog,
      FAKE_DF_LOG: h.dfLog,
      ...extraEnv,
    },
    encoding: 'utf8',
  });
  return {
    status: res.status,
    pid: res.pid,
    stdout: res.stdout,
    stderr: res.stderr,
    dockerCalls: readCalls(h.dockerLog),
    flockCalls: readCalls(h.flockLog),
    dfCalls: readCalls(h.dfLog),
  };
}

// Each case starts bash several times, which takes seconds on a loaded machine.
describe('prediction-recorder-run.sh', { timeout: 30_000 }, () => {
  it('passes bash -n syntax check and is executable', () => {
    const res = spawnSync('bash', ['-n', SCRIPT], { encoding: 'utf8' });
    expect(res.status).toBe(0);
    expect(fs.statSync(SCRIPT).mode & 0o111).not.toBe(0);
  });

  it('runs docker with the exact argument list and resolves the app symlink', () => {
    const h = setupHarness();
    const uid = process.getuid ? process.getuid() : 0;
    const gid = process.getgid ? process.getgid() : 0;
    const res = runScript(h);

    expect(res.status).toBe(0);
    expect(res.flockCalls).toEqual([['-n', '9']]);
    expect(res.dfCalls).toEqual([['-Pk', h.outDir]]);
    expect(res.dockerCalls).toEqual([
      [
        'run',
        '--rm',
        '--name',
        `prediction-recorder-${res.pid}`,
        '--cpuset-cpus',
        '6',
        '--memory',
        '512m',
        '--cpu-shares',
        '128',
        '--user',
        `${uid}:${gid}`,
        '--read-only',
        '--tmpfs',
        '/tmp:rw,noexec,nosuid,size=64m,mode=1777',
        '--cap-drop',
        'ALL',
        '--security-opt',
        'no-new-privileges',
        '--pids-limit',
        '128',
        '--init',
        '-e',
        'HOME=/tmp',
        '-e',
        'TMPDIR=/tmp',
        '-e',
        'XDG_CACHE_HOME=/tmp',
        '-e',
        'RECORDER_REV=abc123def',
        '-v',
        `${h.appReal}/scripts:/app/scripts:ro`,
        '-v',
        `${h.appReal}/src:/app/src:ro`,
        '-v',
        `${h.appReal}/tsconfig.json:/app/tsconfig.json:ro`,
        '-v',
        `${h.outDir}:/out`,
        'crypto-ops:stream-recorders',
        'node',
        '--import',
        'tsx',
        'scripts/research/prediction-recorder.ts',
        '--out',
        '/out',
      ],
    ]);
  });

  it('filters unsafe characters in REVISION and defaults to empty when absent', () => {
    const h1 = setupHarness();
    fs.writeFileSync(path.join(h1.appReal, 'REVISION'), 'abc123XYZ!@#\ndef456\n');
    const r1 = runScript(h1);
    expect(r1.status).toBe(0);
    expect(r1.dockerCalls[0]).toContain('RECORDER_REV=abc123');

    const h2 = setupHarness();
    fs.rmSync(path.join(h2.appReal, 'REVISION'));
    const r2 = runScript(h2);
    expect(r2.status).toBe(0);
    expect(r2.dockerCalls[0]).toContain('RECORDER_REV=');
  });

  it('exits 64 without calling docker when any layout item is missing', () => {
    const missingTargets: Array<{ label: string; remove: (h: Harness) => void }> = [
      {
        label: 'script',
        remove: (h) => fs.rmSync(path.join(h.appReal, 'scripts', 'research', 'prediction-recorder.ts')),
      },
      {
        label: 'src',
        remove: (h) => fs.rmSync(path.join(h.appReal, 'src'), { recursive: true }),
      },
      {
        label: 'tsconfig.json',
        remove: (h) => fs.rmSync(path.join(h.appReal, 'tsconfig.json')),
      },
      {
        label: 'out',
        remove: (h) => fs.rmSync(h.outDir, { recursive: true }),
      },
      {
        label: 'locks',
        remove: (h) => fs.rmSync(h.locksDir, { recursive: true }),
      },
      {
        label: 'app',
        remove: (h) => fs.rmSync(path.join(h.home, 'app')),
      },
    ];

    for (const target of missingTargets) {
      const h = setupHarness();
      target.remove(h);
      const res = runScript(h);
      expect(res.status, `missing ${target.label}`).toBe(64);
      expect(res.dockerCalls, `missing ${target.label}`).toEqual([]);
      expect(res.stderr, `missing ${target.label}`).toContain(`prediction: missing`);
      expect(res.stderr, `missing ${target.label}`).toContain(`under ${h.home}`);
    }
  });

  it('exits 75 without calling docker when the lock is held', () => {
    const h = setupHarness();
    const res = runScript(h, [], { FAKE_FLOCK_EXIT: '1' });

    expect(res.status).toBe(75);
    expect(res.dockerCalls).toEqual([]);
    expect(res.stderr).toContain('lock');
  });

  it('exits 64 naming the lock file, not "lock held", when the lock file cannot be opened', () => {
    const h = setupHarness();
    // A folder in the place of the lock file fails the redirection for any user, also root.
    fs.mkdirSync(path.join(h.locksDir, 'prediction.lock'));
    const res = runScript(h);

    expect(res.status).toBe(64);
    expect(res.stderr).toContain(`cannot open ${h.home}/locks/prediction.lock`);
    expect(res.stderr).not.toContain('still holds the lock');
    expect(res.flockCalls).toEqual([]);
    expect(res.dockerCalls).toEqual([]);
  });

  it('checks disk space floor, unreadable df output, and custom min free GB', () => {
    const belowDefault = setupHarness();
    const rBelow = runScript(belowDefault, [], { FAKE_DF_FREE_KB: String(60 * GB_IN_KB - 1) });
    expect(rBelow.status).toBe(75);
    expect(rBelow.dockerCalls).toEqual([]);
    expect(rBelow.stderr).toContain('less than 60 GB free');

    const exactDefault = setupHarness();
    const rExact = runScript(exactDefault, [], { FAKE_DF_FREE_KB: String(60 * GB_IN_KB) });
    expect(rExact.status).toBe(0);
    expect(rExact.dockerCalls).toHaveLength(1);

    const unreadableNonNumeric = setupHarness();
    const rUnreadable1 = runScript(unreadableNonNumeric, [], {
      FAKE_DF_CUSTOM: 'Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/disk1 100 50 N/A 50% /out',
    });
    expect(rUnreadable1.status).toBe(64);
    expect(rUnreadable1.dockerCalls).toEqual([]);

    const unreadableEmpty = setupHarness();
    const rUnreadable2 = runScript(unreadableEmpty, [], {
      FAKE_DF_EMPTY: '1',
      FAKE_DF_EXIT: '1',
    });
    expect(rUnreadable2.status).toBe(64);
    expect(rUnreadable2.dockerCalls).toEqual([]);

    const customBelow = setupHarness();
    const rCustomBelow = runScript(customBelow, [], {
      PREDICTION_RECORDER_MIN_FREE_GB: '15',
      FAKE_DF_FREE_KB: String(15 * GB_IN_KB - 1),
    });
    expect(rCustomBelow.status).toBe(75);
    expect(rCustomBelow.dockerCalls).toEqual([]);
    expect(rCustomBelow.stderr).toContain('less than 15 GB free');

    const customExact = setupHarness();
    const rCustomExact = runScript(customExact, [], {
      PREDICTION_RECORDER_MIN_FREE_GB: '15',
      FAKE_DF_FREE_KB: String(15 * GB_IN_KB),
    });
    expect(rCustomExact.status).toBe(0);
    expect(rCustomExact.dockerCalls).toHaveLength(1);
  });

  it('passes through the docker exit code', () => {
    const h = setupHarness();
    const res = runScript(h, [], { FAKE_DOCKER_EXIT: '2' });

    expect(res.status).toBe(2);
    expect(res.dockerCalls).toHaveLength(1);
  });

  it('exits 64 without calling docker when any argument is given', () => {
    const h = setupHarness();
    const res = runScript(h, ['unexpected']);

    expect(res.status).toBe(64);
    expect(res.dockerCalls).toEqual([]);
    expect(res.stderr).toContain(`usage: ${SCRIPT}`);
  });

  it('honours PREDICTION_RECORDER_IMAGE and a PREDICTION_RECORDER_CPUSET inside cores 6 to 7', () => {
    const h = setupHarness();
    const res = runScript(h, [], {
      PREDICTION_RECORDER_IMAGE: 'custom-repo:v1',
      PREDICTION_RECORDER_CPUSET: '6-7',
    });

    expect(res.status).toBe(0);
    expect(res.dockerCalls).toHaveLength(1);
    const args = res.dockerCalls[0];
    expect(args[args.indexOf('--cpuset-cpus') + 1]).toBe('6-7');
    expect(args).toContain('custom-repo:v1');
  });

  it('refuses a cpuset outside cores 6 to 7 before docker, unless PREDICTION_RECORDER_ANY_CPUSET=1', () => {
    for (const bad of ['0-6', '2-3', '5', '0', '6,2', 'all']) {
      const h = setupHarness();
      const res = runScript(h, [], { PREDICTION_RECORDER_CPUSET: bad });
      expect(res.status, bad).toBe(64);
      expect(res.dockerCalls, bad).toEqual([]);
      expect(res.stderr, bad).toContain('PREDICTION_RECORDER_CPUSET must be 6, 7 or 6-7');
      expect(res.stderr, bad).toContain(`got '${bad}'`);
    }

    const h = setupHarness();
    const res = runScript(h, [], { PREDICTION_RECORDER_CPUSET: '2-3', PREDICTION_RECORDER_ANY_CPUSET: '1' });
    expect(res.status).toBe(0);
    const args = res.dockerCalls[0];
    expect(args[args.indexOf('--cpuset-cpus') + 1]).toBe('2-3');
  });

  it('refuses an output folder the container user cannot write, before the lock and docker', () => {
    const h = setupHarness();
    fs.chmodSync(h.outDir, 0o555);
    try {
      // root passes -w for any mode, so the case only means something for another user.
      const isRoot = process.getuid?.() === 0;
      const res = runScript(h);
      if (isRoot) {
        expect(res.status).toBe(0);
      } else {
        expect(res.status).toBe(64);
        expect(res.stderr).toContain(`${h.outDir} is not writable by`);
        expect(res.flockCalls).toEqual([]);
        expect(res.dockerCalls).toEqual([]);
      }
    } finally {
      fs.chmodSync(h.outDir, 0o755);
    }
  });
  it('item 7. refuses the snapshot folder when it is a file or cannot be written, and passes when it is absent or writable', () => {
    // The recorder writes to out/prediction-snapshots: a folder out of reach there fails inside the container.
    const asFile = setupHarness();
    fs.writeFileSync(path.join(asFile.outDir, 'prediction-snapshots'), 'x');
    const fileRes = runScript(asFile);
    expect(fileRes.status).toBe(64);
    expect(fileRes.stderr).toContain(`${asFile.outDir}/prediction-snapshots exists and is not a directory`);
    expect(fileRes.flockCalls).toEqual([]);
    expect(fileRes.dockerCalls).toEqual([]);

    const locked = setupHarness();
    const folder = path.join(locked.outDir, 'prediction-snapshots');
    fs.mkdirSync(folder);
    fs.chmodSync(folder, 0o555);
    try {
      // root passes -w for any mode, so the case only means something for another user.
      const isRoot = process.getuid?.() === 0;
      const res = runScript(locked);
      if (isRoot) {
        expect(res.status).toBe(0);
      } else {
        expect(res.status).toBe(64);
        expect(res.stderr).toContain(`${folder} is not writable by`);
        expect(res.flockCalls).toEqual([]);
        expect(res.dockerCalls).toEqual([]);
      }
    } finally {
      fs.chmodSync(folder, 0o755);
    }

    // Absent (the container creates it in the writable out folder) and writable: both run.
    expect(runScript(setupHarness()).status).toBe(0);
    const ok = setupHarness();
    fs.mkdirSync(path.join(ok.outDir, 'prediction-snapshots'));
    expect(runScript(ok).status).toBe(0);
  });
});
