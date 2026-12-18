// @vitest-environment node
// The test gate's server script, against a stub docker and a stub df (scripts/ops/__fixtures__/gate-docker-stub.sh). Linux only:
// the script needs sha256sum, flock and GNU tar, as on the research server and the CI runner.
import { spawn, spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { chmodSync, copyFileSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';

const SCRIPT = join(__dirname, 'gate-run.sh');
const SENDER = join(__dirname, 'gate-send.sh');
const STUB = join(__dirname, '__fixtures__', 'gate-docker-stub.sh');
const CI = readFileSync(join(__dirname, '../../.github/workflows/ci.yml'), 'utf8');
const ID = 'a'.repeat(40);
const PW = '1.58.2';
const TAG = `crypto-ops:gate-node20-pw${PW}`;
const GiB = 1024 * 1024;

const sha256 = (b: Buffer | string) => createHash('sha256').update(b).digest('hex');

interface World {
  dir: string;
  root: string;
  gate: string;
  stub: string;
  env: NodeJS.ProcessEnv;
}

const dirs: string[] = [];
afterEach(() => {
  for (const d of dirs.splice(0)) rmSync(d, { recursive: true, force: true });
});

function lag(w: World, recorder: string, value: string) {
  mkdirSync(join(w.dir, 'rec', recorder), { recursive: true });
  writeFileSync(join(w.dir, 'rec', recorder, 'heartbeat.json'), `{"recorder":"${recorder}","lagMsP99":${value},"rowsRefused":0}\n`);
}

function meminfo(w: World, totalKb: number, availKb: number) {
  writeFileSync(join(w.dir, 'meminfo'), `MemTotal:       ${totalKb} kB\nMemFree:        1 kB\nMemAvailable:   ${availKb} kB\n`);
}

function affinity(w: World, cpus: string) {
  writeFileSync(join(w.dir, 'status'), `Name:\tbash\nCpus_allowed:\t3f\nCpus_allowed_list:\t${cpus}\n`);
}

function freeKb(w: World, kb: number) {
  writeFileSync(join(w.stub, 'df-kb'), `${kb}\n`);
}

function container(w: World, name: string, cpuset: string, memory: number) {
  writeFileSync(join(w.stub, 'running'), `${readFileSync(join(w.stub, 'running'), 'utf8')}${name}\n`);
  writeFileSync(join(w.stub, 'c', `${name}.cpuset`), `${cpuset}\n`);
  writeFileSync(join(w.stub, 'c', `${name}.memory`), `${memory}\n`);
}

function image(w: World, tag: string, label: string | null) {
  const safe = tag.replace(/[/:]/g, '_');
  writeFileSync(join(w.stub, 'images', safe), `sha256:${sha256(tag)}\n`);
  if (label !== null) writeFileSync(join(w.stub, 'labels', safe), label);
}

/** The research server in a folder: the two recorders on core 7, numeric lags, 24 GB, 200 GiB free, both images. */
function world(): World {
  const dir = mkdtempSync(join(tmpdir(), 'gate-run-'));
  dirs.push(dir);
  const stub = join(dir, 'stub');
  for (const d of ['bin', 'home', 'root', 'stub/c', 'stub/images', 'stub/labels']) mkdirSync(join(dir, d), { recursive: true });
  copyFileSync(STUB, join(dir, 'bin/docker'));
  writeFileSync(
    join(dir, 'bin/df'),
    `#!/usr/bin/env bash\necho "Filesystem 1024-blocks Used Available Capacity Mounted on"\necho "/dev/sda1 300000000 1 $(cat "$GATE_STUB/df-kb") 50% /"\n`,
  );
  chmodSync(join(dir, 'bin/docker'), 0o755);
  chmodSync(join(dir, 'bin/df'), 0o755);
  writeFileSync(join(stub, 'running'), '');
  const w: World = {
    dir,
    root: join(dir, 'root'),
    gate: join(dir, 'root', 'gate'),
    stub,
    env: {
      PATH: `${join(dir, 'bin')}:${process.env.PATH}`,
      HOME: join(dir, 'home'),
      GATE_ROOT: join(dir, 'root'),
      GATE_RECORDERS: join(dir, 'rec'),
      GATE_MEMINFO: join(dir, 'meminfo'),
      GATE_PROC_STATUS: join(dir, 'status'),
      GATE_STUB: stub,
    },
  };
  affinity(w, '0-5');
  lag(w, 'bybit-liquidation', '812');
  lag(w, 'hyperliquid-trades', '95');
  meminfo(w, 24608548, 20000000);
  freeKb(w, 200 * GiB);
  container(w, 'stream-recorder-bybit-liquidation', '7', 536870912);
  container(w, 'stream-recorder-hyperliquid-trades', '7', 536870912);
  image(w, TAG, PW);
  image(w, 'mongo:7', null);
  image(w, 'node:20-bookworm', null);
  return w;
}

/** The tar gate-send.sh would place, from a small repository; returns its sha256. */
function placeTar(w: World, opts: { playwright?: string; link?: boolean } = {}): string {
  const src = join(w.dir, 'export');
  mkdirSync(join(src, 'src'), { recursive: true });
  writeFileSync(join(src, 'package.json'), '{"name":"cryptowithalgo","scripts":{"test":"vitest run"}}\n');
  writeFileSync(
    join(src, 'package-lock.json'),
    `{\n  "packages": {\n    "node_modules/playwright": {\n      "version": "9.9.9"\n    },\n    "node_modules/playwright-core": {\n      "version": "${opts.playwright ?? PW}",\n      "dev": true\n    }\n  }\n}\n`,
  );
  writeFileSync(join(src, 'src', 'a.ts'), 'export const a = 1;\n');
  if (opts.link) symlinkSync('/etc/passwd', join(src, 'src', 'link'));
  mkdirSync(join(w.gate, 'incoming'), { recursive: true });
  const tar = join(w.gate, 'incoming', `${ID}.tar`);
  const r = spawnSync('tar', ['-cf', tar, '-C', src, '.']);
  expect(r.status).toBe(0);
  return sha256(readFileSync(tar));
}

/** What the stages container does: write logs into $WORK/out, print stage lines, exit with `code`. */
function startScript(w: World, body: string) {
  writeFileSync(join(w.stub, 'start-script'), `set -u\nmkdir -p "$WORK/out"\n${body}\n`);
}

function gate(w: World, ...args: string[]) {
  const r = spawnSync('bash', [SCRIPT, ...args], { env: w.env, encoding: 'utf8' });
  const out = `${r.stdout}${r.stderr}`;
  const lines = r.stdout.trimEnd().split('\n');
  return { code: r.status, out, last: lines[lines.length - 1] };
}

/** The docker calls, each as its argument list. */
function calls(w: World): string[][] {
  const f = join(w.stub, 'docker.log');
  if (!existsSync(f)) return [];
  return readFileSync(f, 'utf8')
    .split('\x1e')
    .filter((c) => c.length > 0)
    .map((c) => c.split('\x1f').slice(0, -1));
}

const valuesOf = (args: string[], flag: string) => args.flatMap((a, i) => (args[i - 1] === flag ? [a] : []));
const callNamed = (w: World, verb: string, name: string) => calls(w).find((c) => c[0] === verb && valuesOf(c, '--name')[0] === name);

const GREEN = [
  'for s in install lint typecheck unit build assemble e2e; do echo "GATE_STAGE $s exit=0 seconds=1"; done',
  `printf ' Test Files  40 passed (40)\\n      Tests  900 passed (900)\\n' > "$WORK/out/unit.log"`,
  `printf '  100 passed (2.0m)\\n  34 skipped\\n' > "$WORK/out/e2e.log"`,
  'echo ok > "$WORK/out/install.log"',
  'mkdir -p "$WORK/app/node_modules/x" && echo m > "$WORK/app/node_modules/x/i.js"',
  'exit 0',
].join('\n');

describe.runIf(process.platform === 'linux')('gate-run.sh', { timeout: 30_000 }, () => {
  it('refuses an id that is not 40 hex characters, and GATE_EXIT is the last line', () => {
    const w = world();
    const r = gate(w, 'run', 'abc', 'f'.repeat(64));
    expect(r.code).toBe(2);
    expect(r.out).toContain('REFUSED: the commit or tree must be the full 40 character id');
    expect(r.last).toBe('GATE_EXIT 2');
  });

  it('refuses to run as root', () => {
    const w = world();
    writeFileSync(join(w.dir, 'bin/id'), '#!/usr/bin/env bash\necho 0\n');
    chmodSync(join(w.dir, 'bin/id'), 0o755);
    const r = gate(w, 'run', ID, placeTar(w));
    expect(r.out).toContain('REFUSED: run as smara, never as root');
    expect(r.last).toBe('GATE_EXIT 2');
    expect(calls(w)).toEqual([]);
  });

  it('refuses a CPU affinity other than 0-5 (core 6 or 7 open to the host side)', () => {
    const w = world();
    affinity(w, '0-7');
    const r = gate(w, 'run', ID, placeTar(w));
    expect(r.out).toContain("REFUSED: CPU affinity is '0-7', start it under taskset -c 0-5");
    expect(r.last).toBe('GATE_EXIT 2');
  });

  it('refuses LAG_NULL when a heartbeat file is missing', () => {
    const w = world();
    rmSync(join(w.dir, 'rec', 'hyperliquid-trades', 'heartbeat.json'));
    const r = gate(w, 'run', ID, placeTar(w));
    expect(r.out).toContain('REFUSED: LAG_NULL hyperliquid-trades (no heartbeat file)');
    expect(r.last).toBe('GATE_EXIT 2');
  });

  it('a refusal after the containers exist removes them, the networks and the work folder, GATE_EXIT last', () => {
    const w = world();
    writeFileSync(join(w.stub, 'connect-exit'), '1');
    const r = gate(w, 'run', ID, placeTar(w));
    expect(r.out).toContain('REFUSED: docker network connect failed');
    expect(r.last).toBe('GATE_EXIT 2');
    const id8 = ID.slice(0, 8);
    expect(calls(w).some((c) => c[0] === 'rm' && c.includes(`gate-app-${id8}`) && c.includes(`gate-mongo-${id8}`))).toBe(true);
    expect(calls(w).some((c) => c[0] === 'network' && c[1] === 'rm' && c.includes(`gate-int-${id8}`) && c.includes(`gate-ext-${id8}`))).toBe(true);
    const run = readdirSync(join(w.gate, 'runs'))[0];
    expect(existsSync(join(w.gate, 'runs', run, 'work'))).toBe(false);
  });

  it('a second extraction of the same id reuses src, and a changed src refuses', () => {
    const w = world();
    startScript(w, GREEN);
    const tarsha = placeTar(w);
    expect(gate(w, 'run', ID, tarsha).last).toBe('GATE_EXIT 0');
    expect(gate(w, 'run', ID, tarsha).last).toBe('GATE_EXIT 0');
    writeFileSync(join(w.gate, 'src', ID, 'app', 'src', 'a.ts'), 'export const a = 2;\n');
    expect(gate(w, 'run', ID, tarsha).out).toContain('REFUSED: the export differs from its MANIFEST.sha256');
  });

  it.each(['horizon-v1-run', 'lighter-e1'])('refuses while %s runs', (name) => {
    const w = world();
    container(w, name, '6', 1073741824);
    const r = gate(w, 'run', ID, placeTar(w));
    expect(r.out).toContain(`REFUSED: container ${name} runs`);
    expect(r.last).toBe('GATE_EXIT 2');
    expect(calls(w).some((c) => c[0] === 'create' || c[0] === 'run')).toBe(false);
  });

  it('refuses while a container named gate-* exists', () => {
    const w = world();
    writeFileSync(join(w.stub, 'stopped'), 'gate-app-12345678\n');
    const r = gate(w, 'run', ID, placeTar(w));
    expect(r.out).toContain('REFUSED: container gate-app-12345678 exists');
  });

  it('refuses while a running container holds a core of 0 to 5 (AB1 on 0-5)', () => {
    const w = world();
    container(w, 'ab1-cal-run-1h', '0-5', 10737418240);
    const r = gate(w, 'run', ID, placeTar(w));
    expect(r.out).toContain("REFUSED: container 'ab1-cal-run-1h' runs on cpus '0-5', which meet 0-5");
  });

  it('refuses a running container with no cpuset', () => {
    const w = world();
    container(w, 'loose', '', 1073741824);
    const r = gate(w, 'run', ID, placeTar(w));
    expect(r.out).toContain("REFUSED: container 'loose' has no cpuset");
  });

  it('accepts a container on core 6 (an E1 test run) beside it', () => {
    const w = world();
    container(w, 'e2-tests-65872d44', '6', 6442450944);
    startScript(w, GREEN);
    const r = gate(w, 'run', ID, placeTar(w));
    expect(r.last).toBe('GATE_EXIT 0');
  });

  it('refuses under 80 GiB free, the recorders floor of 60 GiB plus 20', () => {
    const w = world();
    freeKb(w, 79 * GiB);
    const r = gate(w, 'run', ID, placeTar(w));
    expect(r.out).toContain('REFUSED: under 80 GiB free');
  });

  it.each(['bybit-liquidation', 'hyperliquid-trades'])('refuses LAG_NULL when %s reads a null lagMsP99', (rec) => {
    const w = world();
    lag(w, rec, 'null');
    const r = gate(w, 'run', ID, placeTar(w));
    expect(r.out).toContain(`REFUSED: LAG_NULL ${rec} (read again)`);
    expect(calls(w).some((c) => c[0] === 'create' || c[0] === 'run')).toBe(false);
  });

  it('refuses the memory rule: running caps + 10g + 1g + 2 GB above MemTotal', () => {
    const w = world();
    container(w, 'e2-tests-65872d44', '6', 12 * 1024 * 1024 * 1024);
    const r = gate(w, 'run', ID, placeTar(w));
    expect(r.out).toContain('REFUSED: memory rule');
  });

  it('refuses MemAvailable under 10g + 1g + 2 GB', () => {
    const w = world();
    meminfo(w, 24608548, 12 * GiB);
    const r = gate(w, 'run', ID, placeTar(w));
    expect(r.out).toContain('REFUSED: MemAvailable under');
  });

  it('refuses a tar whose sha256 is not the one named', () => {
    const w = world();
    placeTar(w);
    const r = gate(w, 'run', ID, 'f'.repeat(64));
    expect(r.out).toContain("REFUSED: the tar's sha256 is not");
  });

  it('refuses a tar holding a link', () => {
    const w = world();
    const r = gate(w, 'run', ID, placeTar(w, { link: true }));
    expect(r.out).toContain('REFUSED: the tar holds an entry that is not a regular file or folder');
  });

  it('refuses when the image for the lock file Playwright version is missing, or carries another label', () => {
    const w = world();
    let r = gate(w, 'run', ID, placeTar(w, { playwright: '1.60.0' }));
    expect(r.out).toContain('REFUSED: no image crypto-ops:gate-node20-pw1.60.0 (gate-run.sh image 1.60.0 first)');
    const w2 = world();
    image(w2, TAG, '1.57.0');
    r = gate(w2, 'run', ID, placeTar(w2));
    expect(r.out).toContain("carries gate.playwright '1.57.0', not 1.58.2");
  });

  it('runs green: the containers, their limits and mounts, and the summary', () => {
    const w = world();
    startScript(w, GREEN);
    const tarsha = placeTar(w);
    const r = gate(w, 'run', ID, tarsha);
    expect(r.code).toBe(0);
    expect(r.last).toBe('GATE_EXIT 0');
    expect(r.out).toContain('GATE_UNIT Test Files  40 passed (40)');
    expect(r.out).toContain('GATE_UNIT Tests  900 passed (900)');
    expect(r.out).toContain('GATE_E2E 100 passed (2.0m)');
    expect(r.out).toContain('GATE_E2E 34 skipped');
    expect(r.out).not.toContain('GATE_FAILED');
    expect(r.out).toMatch(/FILE unit\.log [0-9a-f]{64} bytes \d+/);

    const net = `gate-int-${ID.slice(0, 8)}`;
    const mongo = callNamed(w, 'run', `gate-mongo-${ID.slice(0, 8)}`)!;
    expect(valuesOf(mongo, '--network')).toEqual([net]);
    expect(valuesOf(mongo, '--user')).toEqual(['999:999']);
    expect(valuesOf(mongo, '--cpuset-cpus')).toEqual(['0-5']);
    expect(valuesOf(mongo, '--memory')).toEqual(['1g']);
    expect(valuesOf(mongo, '--cap-drop')).toEqual(['ALL']);
    expect(valuesOf(mongo, '-v')).toEqual([]);
    const ext = `gate-ext-${ID.slice(0, 8)}`;
    expect(calls(w).filter((c) => c[0] === 'network' && c[1] === 'create')).toEqual([
      ['network', 'create', '--internal', net],
      ['network', 'create', ext],
    ]);

    const app = callNamed(w, 'create', `gate-app-${ID.slice(0, 8)}`)!;
    const run = readdirSync(join(w.gate, 'runs'))[0];
    expect(valuesOf(app, '--network')).toEqual([ext]);
    expect(valuesOf(app, '--user')[0]).toMatch(/^\d+:\d+$/);
    expect(valuesOf(app, '--user')[0]).not.toMatch(/^0:/);
    expect(valuesOf(app, '--cpuset-cpus')).toEqual(['0-5']);
    expect(valuesOf(app, '--memory')).toEqual(['10g']);
    expect(valuesOf(app, '--memory-swap')).toEqual(['10g']);
    expect(valuesOf(app, '--cap-drop')).toEqual(['ALL']);
    expect(valuesOf(app, '--security-opt')).toEqual(['no-new-privileges']);
    expect(app).toContain('--read-only');
    expect(valuesOf(app, '-v')).toEqual([`${join(w.gate, 'runs', run)}/work:/work`, `${w.gate}/cache:/cache`]);
    expect(valuesOf(app, '-e')).toEqual(expect.arrayContaining(['CI=true', 'NO_COLOR=1', 'NEXT_TELEMETRY_DISABLED=1']));
    expect(calls(w).some((c) => c[0] === 'network' && c[1] === 'connect' && c[2] === net)).toBe(true);

    // cleanup: containers, network and the work folder go, the logs stay
    expect(calls(w).some((c) => c[0] === 'rm' && c.includes(`gate-app-${ID.slice(0, 8)}`))).toBe(true);
    expect(calls(w).some((c) => c[0] === 'network' && c[1] === 'rm' && c[2] === net)).toBe(true);
    expect(existsSync(join(w.gate, 'runs', run, 'work'))).toBe(false);
    expect(readFileSync(join(w.gate, 'runs', run, 'out', 'unit.log'), 'utf8')).toContain('900 passed');
    expect(readFileSync(join(w.gate, 'attempts.log'), 'utf8')).toContain(`id ${ID}, tar ${tarsha}`);
    expect(readFileSync(join(w.gate, 'src', ID, 'SOURCE'), 'utf8').trim()).toBe(`${ID} ${tarsha}`);
  });

  it('reports a failed unit test by name with the tail of its log, and exits 1', () => {
    const w = world();
    startScript(
      w,
      [
        'echo "GATE_STAGE install exit=0 seconds=1"',
        'echo "GATE_STAGE lint exit=0 seconds=1"',
        'echo "GATE_STAGE typecheck exit=0 seconds=1"',
        `printf ' FAIL  src/lib/gate-planted.test.ts > planted > fails on purpose\\n Test Files  1 failed | 39 passed (40)\\n' > "$WORK/out/unit.log"`,
        'echo "GATE_STAGE unit exit=1 seconds=1"',
        'echo "GATE_STAGE build skipped (lint, typecheck or unit failed)"',
        'exit 1',
      ].join('\n'),
    );
    const r = gate(w, 'run', ID, placeTar(w));
    expect(r.code).toBe(1);
    expect(r.out).toContain('GATE_FAILED unit src/lib/gate-planted.test.ts > planted > fails on purpose');
    expect(r.out).toContain('GATE_TAIL_BEGIN unit');
    expect(r.last).toBe('GATE_EXIT 1');
  });

  it('TERM during the run stops and removes the containers, the networks and the work folder, then GATE_EXIT 143', async () => {
    const w = world();
    startScript(w, 'echo "GATE_STAGE_BEGIN install"\nsleep 3\nexit 0');
    const tarsha = placeTar(w);
    const child = spawn('bash', [SCRIPT, 'run', ID, tarsha], { env: w.env });
    let out = '';
    let sent = false;
    child.stdout.on('data', (d: Buffer) => {
      out += d.toString();
      if (!sent && out.includes('GATE_START')) {
        sent = true;
        setTimeout(() => child.kill('SIGTERM'), 300);
      }
    });
    const code = await new Promise<number | null>((resolve) => child.on('close', resolve));
    expect(sent).toBe(true);
    expect(code).toBe(143);
    expect(out.trimEnd().split('\n').pop()).toBe('GATE_EXIT 143');
    const id8 = ID.slice(0, 8);
    expect(calls(w).some((c) => c[0] === 'rm' && c.includes(`gate-app-${id8}`))).toBe(true);
    expect(calls(w).some((c) => c[0] === 'network' && c[1] === 'rm' && c.includes(`gate-ext-${id8}`))).toBe(true);
    const run = readdirSync(join(w.gate, 'runs'))[0];
    expect(existsSync(join(w.gate, 'runs', run, 'work'))).toBe(false);
  });

  it('the stages run what ci.yml runs', () => {
    const script = readFileSync(SCRIPT, 'utf8');
    for (const cmd of ['npm ci --legacy-peer-deps', 'npm run lint', 'npm run typecheck', 'npm test', 'npm run build', 'npm run test:e2e']) {
      expect(CI).toContain(`run: ${cmd}`);
      expect(script).toContain(cmd);
    }
    for (const line of ['cp -r public .next/standalone/', 'cp -r .next/static .next/standalone/.next/']) {
      expect(CI).toContain(line);
      expect(script).toContain(line);
    }
    for (const env of [
      'NEXTAUTH_SECRET: ci-test-secret-key-for-e2e',
      'NEXTAUTH_URL: http://localhost:3000',
      'BINANCE_API_URL: https://api.binance.com/api/v3',
      'CRON_SECRET: ci-cron-secret',
      'ADMIN_EMAIL: ci-admin@example.invalid',
      'NEXT_PUBLIC_TURNSTILE_SITE_KEY: 1x00000000000000000000AA',
    ]) {
      expect(CI).toContain(env);
      expect(script).toContain(env.replace(': ', '='));
    }
    expect(CI).toMatch(/node-version: 20/);
    expect(script).toContain('BASE=node:20-bookworm');
  });

  it('image: builds in a pinned container with no mount and commits it with the label', () => {
    const w = world();
    rmSync(join(w.stub, 'images', TAG.replace(/[/:]/g, '_')));
    const r = gate(w, 'image', PW);
    expect(r.last).toBe('GATE_EXIT 0');
    const build = callNamed(w, 'run', 'gate-image-build')!;
    expect(valuesOf(build, '--cpuset-cpus')).toEqual(['0-5']);
    expect(valuesOf(build, '--memory')).toEqual(['4g']);
    expect(valuesOf(build, '-v')).toEqual([]);
    expect(build.join(' ')).toContain(`npx -y playwright@${PW} install --with-deps chromium`);
    const commit = calls(w).find((c) => c[0] === 'commit')!;
    expect(commit).toContain(`LABEL gate.playwright=${PW}`);
    expect(commit[commit.length - 1]).toBe(TAG);
    expect(r.out).toContain(`GATE_IMAGE ${TAG}`);
  });

  it('image: refuses an existing tag, and a failed install commits nothing', () => {
    const w = world();
    expect(gate(w, 'image', PW).out).toContain(`REFUSED: image ${TAG} exists`);
    const w2 = world();
    rmSync(join(w2.stub, 'images', TAG.replace(/[/:]/g, '_')));
    writeFileSync(join(w2.stub, 'image-exit'), '100');
    const r = gate(w2, 'image', PW);
    expect(r.last).toBe('GATE_EXIT 100');
    expect(calls(w2).some((c) => c[0] === 'commit')).toBe(false);
  });
});

describe('gate-send.sh', () => {
  it('pins the sha256 of gate-run.sh', () => {
    const m = /^HELPER_SHA256=([0-9a-f]{64})$/m.exec(readFileSync(SENDER, 'utf8'));
    expect(m?.[1]).toBe(sha256(readFileSync(SCRIPT)));
  });
});
