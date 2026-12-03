// @vitest-environment node
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

import { afterEach, beforeEach, describe, expect, it } from 'vitest';

const SCRIPT = path.join(__dirname, 'stream-recorders-run.sh');

interface Harness {
  home: string;
  appReal: string;
  outDir: string;
  binDir: string;
  logFile: string;
}

let tmpRoot: string;

beforeEach(() => {
  tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'stream-run-'));
});

afterEach(() => {
  fs.rmSync(tmpRoot, { recursive: true, force: true });
});

function setupHarness(): Harness {
  const home = path.join(tmpRoot, 'recorders');
  const appCommit = path.join(home, 'app-abc123');
  const outDir = path.join(home, 'out');
  const binDir = path.join(tmpRoot, 'bin');
  const logFile = path.join(tmpRoot, 'docker.log');

  fs.mkdirSync(path.join(appCommit, 'scripts', 'research'), { recursive: true });
  fs.mkdirSync(path.join(appCommit, 'src'), { recursive: true });
  fs.mkdirSync(outDir, { recursive: true });
  fs.mkdirSync(binDir, { recursive: true });

  fs.writeFileSync(path.join(appCommit, 'scripts', 'research', 'bybit-liquidation-recorder.ts'), '// stub\n');
  fs.writeFileSync(path.join(appCommit, 'tsconfig.json'), '{}\n');
  fs.writeFileSync(path.join(appCommit, 'REVISION'), 'abc123\n');
  fs.symlinkSync(appCommit, path.join(home, 'app'));

  const fakeDocker = [
    '#!/bin/bash',
    'for arg in "$@"; do',
    '  printf "%s\\n" "$arg" >> "$FAKE_DOCKER_LOG"',
    'done',
    'printf -- "--END--\\n" >> "$FAKE_DOCKER_LOG"',
    'if [ "${1:-}" = "container" ] && [ "${2:-}" = "inspect" ]; then',
    '  if [ "${3:-}" = "--format" ]; then',
    '    if [ -n "${FAKE_INSPECT_OUT+x}" ]; then printf "%s\\n" "$FAKE_INSPECT_OUT"; exit 0; fi',
    '    exit 1',
    '  fi',
    '  if [ "${FAKE_EXISTS:-0}" = "1" ]; then',
    '    exit 0',
    '  fi',
    '  exit 1',
    'fi',
    'exit 0',
    '',
  ].join('\n');
  const dockerPath = path.join(binDir, 'docker');
  fs.writeFileSync(dockerPath, fakeDocker);
  fs.chmodSync(dockerPath, 0o755);

  return {
    home,
    appReal: fs.realpathSync(appCommit),
    outDir,
    binDir,
    logFile,
  };
}

function readDockerCalls(logFile: string): string[][] {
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
      // Preserve empty string args if any occurred inside a call, ignoring only trailing newline after --END--.
      current.push(line);
    }
  }
  return calls;
}

function runScript(
  h: Harness,
  args: string[],
  extraEnv: Record<string, string> = {}
): { status: number | null; stdout: string; stderr: string; calls: string[][] } {
  const res = spawnSync('bash', [SCRIPT, ...args], {
    env: {
      ...process.env,
      PATH: `${h.binDir}:${process.env.PATH ?? ''}`,
      RECORDERS_HOME: h.home,
      STREAM_RECORDERS_MIN_FREE_GB: '0',
      FAKE_DOCKER_LOG: h.logFile,
      ...extraEnv,
    },
    encoding: 'utf8',
  });
  return {
    status: res.status,
    stdout: res.stdout,
    stderr: res.stderr,
    calls: readDockerCalls(h.logFile),
  };
}

// Each case starts bash several times, which takes seconds on a loaded machine.
describe('stream-recorders-run.sh', { timeout: 30_000 }, () => {
  it('start calls docker container inspect then docker run with the exact argument list', () => {
    const h = setupHarness();
    const uid = process.getuid ? process.getuid() : 0;
    const gid = process.getgid ? process.getgid() : 0;
    const res = runScript(h, ['bybit-liquidation', 'start']);

    expect(res.status).toBe(0);
    expect(res.calls).toEqual([
      ['container', 'inspect', 'stream-recorder-bybit-liquidation'],
      [
        'run',
        '-d',
        '--name',
        'stream-recorder-bybit-liquidation',
        '--restart',
        'unless-stopped',
        '--label',
        'stream-recorder=bybit-liquidation',
        '--cpuset-cpus',
        '7',
        '--memory',
        '512m',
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
        '--stop-timeout',
        '30',
        '--log-opt',
        'max-size=10m',
        '--log-opt',
        'max-file=3',
        '-e',
        'HOME=/tmp',
        '-e',
        'TMPDIR=/tmp',
        '-e',
        'XDG_CACHE_HOME=/tmp',
        '-e',
        'RECORDER_REV=abc123',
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
        'scripts/research/bybit-liquidation-recorder.ts',
        '--out',
        '/out',
        '--min-free-gb',
        '0',
      ],
    ]);
  });

  it('start when container already exists exits 64 and never calls docker run', () => {
    const h = setupHarness();
    const res = runScript(h, ['bybit-liquidation', 'start'], { FAKE_EXISTS: '1' });

    expect(res.status).toBe(64);
    expect(res.stderr).toContain('already exists, stop it first');
    expect(res.calls).toEqual([
      ['container', 'inspect', 'stream-recorder-bybit-liquidation'],
    ]);
  });

  it('start when free space is below floor exits 75 and never calls docker run', () => {
    const h = setupHarness();
    const res = runScript(h, ['bybit-liquidation', 'start'], {
      STREAM_RECORDERS_MIN_FREE_GB: '1000000',
    });

    expect(res.status).toBe(75);
    expect(res.calls.some((c) => c[0] === 'run')).toBe(false);
  });

  // A file mode does not stop root, so the case cannot be built there.
  const asRoot = process.getuid?.() === 0;

  it.skipIf(asRoot)('start when the out folder or the recorder folder is not writable exits 64 and never calls docker', () => {
    const h = setupHarness();
    fs.chmodSync(h.outDir, 0o555);
    try {
      const res = runScript(h, ['bybit-liquidation', 'start']);
      expect(res.status).toBe(64);
      expect(res.stderr).toContain(`${h.outDir} is not writable by`);
      expect(res.calls).toEqual([]);
    } finally {
      fs.chmodSync(h.outDir, 0o755);
    }

    // Left by an earlier run as another user: the folder exists and cannot be written.
    const folder = path.join(h.outDir, 'bybit-liquidation');
    fs.mkdirSync(folder);
    fs.chmodSync(folder, 0o555);
    try {
      const res = runScript(h, ['bybit-liquidation', 'start']);
      expect(res.status).toBe(64);
      expect(res.stderr).toContain(`${folder} is not writable by`);
      expect(res.calls).toEqual([]);
    } finally {
      fs.chmodSync(folder, 0o755);
    }

    // Writable again: it starts.
    expect(runScript(h, ['bybit-liquidation', 'start']).status).toBe(0);
  });

  it('missing recorder file exits 64 without calling docker', () => {
    const h = setupHarness();
    fs.rmSync(path.join(h.appReal, 'scripts', 'research', 'bybit-liquidation-recorder.ts'));

    const resStart = runScript(h, ['bybit-liquidation', 'start']);
    expect(resStart.status).toBe(64);
    expect(resStart.calls).toEqual([]);

    const resCheck = runScript(h, ['bybit-liquidation', 'check']);
    expect(resCheck.status).toBe(64);
    expect(resCheck.calls).toEqual([]);
  });

  it('passes bash -n syntax check', () => {
    const res = spawnSync('bash', ['-n', SCRIPT], { encoding: 'utf8' });
    expect(res.status).toBe(0);
  });

  const INSPECT = ['container', 'inspect', '--format', '{{.Name}}|{{ index .Config.Labels "stream-recorder" }}', 'stream-recorder-bybit-liquidation'];
  const OWN = { FAKE_INSPECT_OUT: '/stream-recorder-bybit-liquidation|bybit-liquidation' };

  it('stop checks the exact name and the label, then calls docker stop then docker rm, and does not call rm if stop fails', () => {
    const h = setupHarness();
    const res = runScript(h, ['bybit-liquidation', 'stop'], OWN);

    expect(res.status).toBe(0);
    expect(res.calls).toEqual([
      INSPECT,
      ['stop', '-t', '30', 'stream-recorder-bybit-liquidation'],
      ['rm', 'stream-recorder-bybit-liquidation'],
    ]);

    fs.rmSync(h.logFile, { force: true });
    fs.writeFileSync(
      path.join(h.binDir, 'docker'),
      [
        '#!/bin/bash',
        'for arg in "$@"; do printf "%s\\n" "$arg" >> "$FAKE_DOCKER_LOG"; done',
        'printf -- "--END--\\n" >> "$FAKE_DOCKER_LOG"',
        'if [ "${1:-}" = "container" ]; then printf "%s\\n" "$FAKE_INSPECT_OUT"; exit 0; fi',
        'if [ "${1:-}" = "stop" ]; then exit 42; fi',
        'exit 0',
        '',
      ].join('\n')
    );
    fs.chmodSync(path.join(h.binDir, 'docker'), 0o755);
    const resFail = runScript(h, ['bybit-liquidation', 'stop'], OWN);
    expect(resFail.status).toBe(42);
    expect(resFail.calls).toEqual([
      INSPECT,
      ['stop', '-t', '30', 'stream-recorder-bybit-liquidation'],
    ]);
  });

  it.each([
    ['a container without the label', '/stream-recorder-bybit-liquidation|'],
    ['a container with another label', '/stream-recorder-bybit-liquidation|hyperliquid-trades'],
    ['another container whose name only contains it', '/x-stream-recorder-bybit-liquidation|bybit-liquidation'],
  ])('stop refuses %s and stops and removes nothing', (_name, out) => {
    const h = setupHarness();
    const res = runScript(h, ['bybit-liquidation', 'stop'], { FAKE_INSPECT_OUT: out });
    expect(res.status).toBe(64);
    expect(res.stderr).toContain('nothing stopped');
    expect(res.calls).toEqual([INSPECT]);
  });

  it('stop refuses when there is no container of that name', () => {
    const h = setupHarness();
    const res = runScript(h, ['bybit-liquidation', 'stop']);
    expect(res.status).toBe(64);
    expect(res.calls).toEqual([INSPECT]);
  });

  it('start refuses an output path that is a file, and a floor that is negative or not a whole number, before any docker call', () => {
    const h = setupHarness();
    fs.writeFileSync(path.join(h.outDir, 'bybit-liquidation'), 'a file');
    const asFile = runScript(h, ['bybit-liquidation', 'start']);
    expect(asFile.status).toBe(64);
    expect(asFile.stderr).toContain('is not a directory');
    expect(asFile.calls).toEqual([]);
    fs.rmSync(path.join(h.outDir, 'bybit-liquidation'));

    for (const floor of ['-5', 'abc', '1.5', '10 GB']) {
      const res = runScript(h, ['bybit-liquidation', 'start'], { STREAM_RECORDERS_MIN_FREE_GB: floor });
      expect(res.status, `floor ${JSON.stringify(floor)}`).toBe(64);
      expect(res.stderr).toContain('whole number');
      expect(res.calls).toEqual([]);
    }
    expect(runScript(h, ['bybit-liquidation', 'start']).status).toBe(0);
  });

  it('status runs docker ps then docker logs', () => {
    const h = setupHarness();
    const res = runScript(h, ['bybit-liquidation', 'status']);
    expect(res.status).toBe(0);
    expect(res.calls).toEqual([
      [
        'ps',
        '-a',
        '--filter',
        'name=^/stream-recorder-bybit-liquidation$',
        '--format',
        '{{.Names}} | {{.Status}} | {{.Image}}',
      ],
      ['logs', '--tail', '5', 'stream-recorder-bybit-liquidation'],
    ]);
  });

  it('check without extra flags succeeds under set -u', () => {
    const h = setupHarness();
    const res = runScript(h, ['bybit-liquidation', 'check']);
    expect(res.status).toBe(0);
    expect(res.calls.length).toBe(1);
    expect(res.calls[0].slice(-6)).toEqual([
      'node',
      '--import',
      'tsx',
      'scripts/research/stream-check.ts',
      '--dir',
      '/out/bybit-liquidation',
    ]);
  });

  it('runs the Hyperliquid recorder and its report under their own names', () => {
    const h = setupHarness();
    fs.writeFileSync(path.join(h.appReal, 'scripts/research/hyperliquid-trades-recorder.ts'), '');
    const started = runScript(h, ['hyperliquid-trades', 'start']);
    expect(started.status).toBe(0);
    expect(started.calls[0]).toEqual(['container', 'inspect', 'stream-recorder-hyperliquid-trades']);
    expect(started.calls[1]).toContain('stream-recorder-hyperliquid-trades');
    expect(started.calls[1].slice(-8)).toEqual([
      'node',
      '--import',
      'tsx',
      'scripts/research/hyperliquid-trades-recorder.ts',
      '--out',
      '/out',
      '--min-free-gb',
      '0',
    ]);

    const checked = runScript(h, ['hyperliquid-trades', 'check']);
    expect(checked.status).toBe(0);
    expect(checked.calls.at(-1)?.slice(-6)).toEqual([
      'node',
      '--import',
      'tsx',
      'scripts/research/hyperliquid-trades-report.ts',
      '--dir',
      '/out/hyperliquid-trades',
    ]);
  });

  it('check --json passes --json last and uses one core, 6, and --network none', () => {
    const h = setupHarness();
    const res = runScript(h, ['bybit-liquidation', 'check', '--json']);

    expect(res.status).toBe(0);
    expect(res.calls.length).toBe(1);
    const call = res.calls[0];
    expect(call[0]).toBe('run');
    expect(call).toContain('--rm');
    expect(call).toContain('--network');
    expect(call[call.indexOf('--network') + 1]).toBe('none');
    expect(call).toContain('--cpuset-cpus');
    expect(call[call.indexOf('--cpuset-cpus') + 1]).toBe('6');
    expect(call).toContain(`${h.outDir}:/out:ro`);
    expect(call.slice(-7)).toEqual([
      'node',
      '--import',
      'tsx',
      'scripts/research/stream-check.ts',
      '--dir',
      '/out/bybit-liquidation',
      '--json',
    ]);
  });

  it('check accepts a cpuset override inside 6-7 and refuses any other unless STREAM_CHECK_ANY_CPUSET=1', () => {
    const h = setupHarness();
    const cpusOf = (res: ReturnType<typeof runScript>) => res.calls[0][res.calls[0].indexOf('--cpuset-cpus') + 1];
    for (const ok of ['6', '7', '6-7']) {
      const res = runScript(h, ['bybit-liquidation', 'check'], { STREAM_CHECK_CPUSET: ok });
      expect(res.status).toBe(0);
      expect(cpusOf(res)).toBe(ok);
      fs.rmSync(h.logFile, { force: true });
    }
    for (const bad of ['0-6', '0', '5', '0-7', '6,0']) {
      const res = runScript(h, ['bybit-liquidation', 'check'], { STREAM_CHECK_CPUSET: bad });
      expect(res.status, bad).toBe(64);
      expect(res.stderr).toContain('STREAM_CHECK_CPUSET must be 6, 7 or 6-7');
      expect(res.calls).toEqual([]);
    }
    const forced = runScript(h, ['bybit-liquidation', 'check'], { STREAM_CHECK_CPUSET: '0-6', STREAM_CHECK_ANY_CPUSET: '1' });
    expect(forced.status).toBe(0);
    expect(cpusOf(forced)).toBe('0-6');
  });

  it('item 10. start accepts the recorder core 7 (or 6-7) and refuses any other cpuset unless STREAM_RECORDERS_ANY_CPUSET=1', () => {
    const h = setupHarness();
    const cpusOf = (res: ReturnType<typeof runScript>) => {
      const run = res.calls.find((c) => c[0] === 'run') as string[];
      return run[run.indexOf('--cpuset-cpus') + 1];
    };
    for (const ok of ['7', '6-7']) {
      const res = runScript(h, ['bybit-liquidation', 'start'], { STREAM_RECORDERS_CPUSET: ok });
      expect(res.status, ok).toBe(0);
      expect(cpusOf(res)).toBe(ok);
      fs.rmSync(h.logFile, { force: true });
    }
    // Cores 0 to 5 belong to registered research jobs, core 6 to the checker: neither is the recorder's.
    for (const bad of ['0-6', '0', '5', '6', '0-7', '6,7', 'all']) {
      const res = runScript(h, ['bybit-liquidation', 'start'], { STREAM_RECORDERS_CPUSET: bad });
      expect(res.status, bad).toBe(64);
      expect(res.stderr, bad).toContain('STREAM_RECORDERS_CPUSET must be 7 or 6-7');
      expect(res.stderr, bad).toContain(`got '${bad}'`);
      expect(res.calls, bad).toEqual([]);
    }
    const forced = runScript(h, ['bybit-liquidation', 'start'], { STREAM_RECORDERS_CPUSET: '0-6', STREAM_RECORDERS_ANY_CPUSET: '1' });
    expect(forced.status).toBe(0);
    expect(cpusOf(forced)).toBe('0-6');
  });

  it('unknown name, unknown command, and start extra exit 64 without calling docker', () => {
    const h = setupHarness();

    const r1 = runScript(h, ['unknown-recorder', 'start']);
    expect(r1.status).toBe(64);
    expect(r1.calls).toEqual([]);

    const r2 = runScript(h, ['bybit-liquidation', 'restart']);
    expect(r2.status).toBe(64);
    expect(r2.calls).toEqual([]);

    const r3 = runScript(h, ['bybit-liquidation', 'start', 'extra']);
    expect(r3.status).toBe(64);
    expect(r3.calls).toEqual([]);
  });
});
