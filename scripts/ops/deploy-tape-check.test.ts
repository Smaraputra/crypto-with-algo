// @vitest-environment node
import { spawnSync } from 'node:child_process';
import { chmodSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { delimiter, join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';

const WORKFLOW = join(__dirname, '../../.github/workflows/deploy.yml');

/** The shell script the Deploy workflow runs on the server: the block under `script: |`, its last key. */
function deployScript(): string {
  const lines = readFileSync(WORKFLOW, 'utf8').split('\n');
  const start = lines.findIndex((l) => l.trim() === 'script: |');
  if (start < 0) throw new Error('deploy.yml has no script block');
  return lines
    .slice(start + 1)
    .map((l) => l.slice(12))
    .join('\n');
}

interface Tape {
  status: string;
  running: boolean;
  startedAt: string;
  id: string;
}

/**
 * Stands in for docker on the server. It answers as Docker 28.1.1 did on 2026-12-01: a container in a
 * restart loop has Running=true, and every restart gives it a new StartedAt. `docker compose up` applies
 * `duringDeploy` to the tape, which is what happens to it while the deploy runs.
 */
const DOCKER_STUB = `#!/usr/bin/env node
const fs = require('node:fs');
let args = process.argv.slice(2);
if (args[0] === 'container') args = args.slice(1);
const world = JSON.parse(fs.readFileSync(process.env.WORLD, 'utf8'));
const save = () => fs.writeFileSync(process.env.WORLD, JSON.stringify(world));
const render = (values) => args[2].replace(/\\{\\{(\\.[A-Za-z.]+)\\}\\}/g, (_, key) => {
  if (!(key in values)) throw new Error('unknown field ' + key);
  return String(values[key]);
});
if (args[0] === 'compose') {
  if (args.includes('up')) {
    world.calls.push('up');
    world.upDone = true;
    if (world.tape) Object.assign(world.tape, world.duringDeploy);
    else if (world.appears) world.tape = world.appears;
    save();
  }
  if (args.includes('ps')) {
    if (world.psFail) {
      console.error('Error response from daemon: connection reset');
      process.exit(1);
    }
    if (!world.psEmpty) console.log('app1\\n' + (world.tape ? 'tapeid' : ''));
  }
  if (args.includes('config')) {
    if (world.configFail) {
      console.error('error while interpolating services.tape.environment: required variable is missing');
      process.exit(1);
    }
    if (world.configServices) {
      console.log(world.configServices.join('\\n'));
    } else if (world.configLong) {
      // Like the real docker, a writer that dies of SIGPIPE when its reader has gone: tape first, then
      // 5,000 long names, far more than a pipe holds.
      const run = require('node:child_process').spawnSync('sh', ['-c', 'echo tape; seq -f "service-%040.0f" 1 5000'], { stdio: 'inherit' });
      process.exit(run.status === null ? 141 : run.status);
    } else {
      console.log('app\\n' + (world.profileActive ? 'tape' : 'db'));
    }
  }
} else if (args[0] === 'image') {
  if (args[1] === 'inspect') console.log('sha256:img1');
} else if (args[0] === 'inspect' && args[3] === 'tapeid') {
  console.log(render({ '.Name': '/crypto-tape', '.State.Status': 'running', '.Config.Image': 'crypto-tape', '.Image': 'sha256:rebuilt' }));
} else if (args[0] === 'inspect' && args[3] === 'app1') {
  console.log(render({ '.Name': '/crypto-app', '.State.Status': 'running', '.Config.Image': 'crypto-app', '.Image': 'sha256:img1' }));
} else if (args[0] === 'inspect' && args[3] === 'crypto-tape') {
  const phase = world.upDone ? 'after' : 'before';
  world.calls.push('inspect-tape-' + phase);
  save();
  if (world.readFails && world.readFails[phase]) {
    console.error('Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?');
    process.exit(1);
  }
  if (!world.tape) {
    console.log('');
    console.error('Error response from daemon: No such container: crypto-tape');
    process.exit(1);
  }
  const t = world.tape;
  const warning = 'WARNING: Error loading config file: /root/.docker/config.json: permission denied';
  if (world.stderrNoise === 'before') console.error(warning);
  if (world.stdoutGarbage) console.log('not a record');
  else console.log(render({ '.State.Status': t.status, '.State.Running': t.running, '.State.StartedAt': t.startedAt, '.Id': t.id }));
  if (world.stderrNoise === 'after') console.error(warning);
} else {
  console.error('Error: the docker stub has no answer for: ' + args.join(' '));
  process.exit(1);
}
`;

const healthy: Tape = { status: 'running', running: true, startedAt: '2026-11-28T17:00:00.1Z', id: 'tape1' };
const LATER = '2026-12-05T02:00:00.2Z';

const dirs: string[] = [];
afterEach(() => {
  for (const d of dirs.splice(0)) rmSync(d, { recursive: true, force: true });
});

/** What the stub docker does besides answering for the tape. All off by default. */
interface World {
  profileActive: boolean;
  configFail: boolean;
  configLong: boolean;
  configServices: string[];
  appears: Tape;
  psFail: boolean;
  psEmpty: boolean;
  readFails: { before?: boolean; after?: boolean };
  stderrNoise: 'before' | 'after';
  stdoutGarbage: boolean;
}

function deploy(
  tape: Tape | null,
  duringDeploy: Partial<Tape> = {},
  profileActive = false,
  extra: Partial<World> = {},
): { code: number | null; out: string; calls: string[] } {
  const dir = mkdtempSync(join(tmpdir(), 'deploy-tape-'));
  dirs.push(dir);
  const stub = (name: string, body: string) => {
    writeFileSync(join(dir, name), body);
    chmodSync(join(dir, name), 0o755);
  };
  stub('docker', DOCKER_STUB);
  stub('git', '#!/bin/sh\necho abc1234\n');
  stub('df', '#!/bin/sh\nprintf "Avail\\n 100G\\n"\n');
  const worldFile = join(dir, 'world.json');
  writeFileSync(worldFile, JSON.stringify({ tape, duringDeploy, profileActive, calls: [], upDone: false, ...extra }));
  // The server folder does not exist here, so the script's `cd` does nothing.
  const run = spawnSync('bash', ['-c', `cd() { :; }\n${deployScript()}`], {
    encoding: 'utf8',
    env: { ...process.env, PATH: `${dir}${delimiter}${process.env.PATH}`, WORLD: worldFile },
  });
  const calls = (JSON.parse(readFileSync(worldFile, 'utf8')) as { calls: string[] }).calls;
  return { code: run.status, out: `${run.stdout}${run.stderr}`, calls };
}

describe('deploy workflow: the tape recorder check', { timeout: 30_000 }, () => {
  it('passes when the tape ran through the deploy untouched', () => {
    const { code, out, calls } = deploy(healthy);
    expect(out).toContain('/crypto-app running crypto-app');
    expect(out).not.toMatch(/NOT RUNNING|RESTARTED/);
    expect(calls.filter((c) => c === 'up')).toHaveLength(1);
    expect(code).toBe(0);
  });

  it('fails on a tape in a restart loop, which Docker reports as running', () => {
    const { code, out } = deploy({ ...healthy, status: 'restarting' }, { startedAt: LATER });
    expect(out).toContain('NOT RUNNING: crypto-tape is restarting');
    expect(code).toBe(1);
  });

  it.each(['exited', 'paused'])('fails on a tape that is %s', (status) => {
    const { code, out } = deploy({ ...healthy, status, running: status === 'paused' });
    expect(out).toContain(`NOT RUNNING: crypto-tape is ${status}`);
    expect(code).toBe(1);
  });

  it('fails on a tape that exited during the deploy with its start time and id unchanged', () => {
    const { code, out } = deploy(healthy, { status: 'exited', running: false });
    expect(out).toContain('NOT RUNNING: crypto-tape is exited');
    expect(out).not.toContain('RESTARTED');
    expect(code).toBe(1);
  });

  it('fails when there is no tape container', () => {
    const { code, out } = deploy(null);
    expect(out).toContain('NOT RUNNING: crypto-tape is absent');
    expect(code).toBe(1);
  });

  it('fails when the tape started again during the deploy and reads running', () => {
    const { code, out } = deploy(healthy, { startedAt: LATER });
    expect(out).toContain(`RESTARTED: crypto-tape (before: ${healthy.startedAt} tape1, now: ${LATER} tape1)`);
    expect(code).toBe(1);
  });

  it('fails when the tape container was replaced', () => {
    const { code, out } = deploy(healthy, { id: 'tape2' });
    expect(out).toContain('RESTARTED: crypto-tape');
    expect(code).toBe(1);
  });

  it('stops before building when the tape profile has been switched on', () => {
    const { code, out, calls } = deploy(healthy, {}, true);
    expect(out).toContain('the tape profile is active');
    expect(out).not.toContain('free disk after the build');
    expect(calls).toEqual([]);
    expect(code).toBe(1);
  });

  it('does not fail a deploy because the tape image tag moved while the tape itself is untouched', () => {
    const { code, out } = deploy(healthy);
    expect(out).not.toContain('NOT DEPLOYED: /crypto-tape');
    expect(code).toBe(0);
  });

  it('tells how to roll back before it tells how to start the tape again', () => {
    const { out } = deploy(null);
    expect(out.indexOf('docker tag crypto-tape crypto-tape:previous')).toBeGreaterThan(-1);
    expect(out.indexOf('docker tag crypto-tape')).toBeLessThan(out.indexOf('up -d --build tape'));
  });

  it('joins the rollback tag and the rebuild with && and tags with the time, so a second run keeps the good image', () => {
    const { out } = deploy(null);
    const line = out.split('\n').find((l) => l.startsWith('NOT RUNNING')) ?? '';
    expect(line).toMatch(
      /docker tag crypto-tape crypto-tape:previous-\$\(date -u \+%Y%m%dT%H%M%SZ\) && docker compose -f docker-compose\.server\.yml up -d --build tape/,
    );
    expect(line).not.toContain('crypto-tape:previous;');
    expect(line.indexOf('docker tag')).toBeLessThan(line.indexOf('&&'));
    expect(line.indexOf('&&')).toBeLessThan(line.indexOf('up -d --build tape'));
  });

  describe('the profile guard', () => {
    it('refuses when the profile is active even if tape is first of 5,000 service names', () => {
      const { code, out, calls } = deploy(healthy, {}, true, { configLong: true });
      expect(out).toContain('the tape profile is active');
      expect(calls).toEqual([]);
      expect(code).toBe(1);
    });

    it('fails before the build when the compose config cannot be read', () => {
      const { code, out, calls } = deploy(healthy, {}, false, { configFail: true });
      expect(out).toContain('the compose config could not be read: nothing was deployed');
      expect(calls).toEqual([]);
      expect(code).toBe(1);
    });

    it('does not mistake a service whose name only contains tape for the tape', () => {
      const { code, calls } = deploy(healthy, {}, false, { configServices: ['app', 'tapeworm', 'my-tape'] });
      expect(calls.filter((c) => c === 'up')).toHaveLength(1);
      expect(code).toBe(0);
    });
  });

  describe('the identity reads', () => {
    it.each(['before', 'after'] as const)('is not fooled by a docker warning on stderr %s the record of a good read', (noise) => {
      const { code, out } = deploy(healthy, {}, false, { stderrNoise: noise });
      expect(out).not.toMatch(/NOT RUNNING|RESTARTED|could not be read/);
      expect(code).toBe(0);
    });

    it('stops before the build when a successful read answers with no record', () => {
      const { code, out, calls } = deploy(healthy, {}, false, { stdoutGarbage: true });
      expect(out).toContain('the tape could not be read before the deploy');
      expect(calls).not.toContain('up');
      expect(code).toBe(1);
    });

    it('reads the tape once after the deploy, in one inspect', () => {
      const { calls } = deploy({ ...healthy, status: 'exited' });
      expect(calls.filter((c) => c === 'inspect-tape-after')).toHaveLength(1);
      expect(calls.filter((c) => c === 'inspect-tape-before')).toHaveLength(1);
    });

    it('fails before the build when the first read fails for a reason other than a missing container', () => {
      const { code, out, calls } = deploy(healthy, {}, false, { readFails: { before: true } });
      expect(out).toContain('the tape could not be read before the deploy');
      expect(calls).not.toContain('up');
      expect(code).toBe(1);
    });

    it('fails with a message when the second read fails', () => {
      const { code, out, calls } = deploy(healthy, {}, false, { readFails: { after: true } });
      expect(out).toContain('the tape could not be read after the deploy');
      expect(out).not.toMatch(/RESTARTED/);
      expect(calls).toContain('up');
      expect(code).toBe(1);
    });

    it('fails before the build when both reads fail', () => {
      const { code, out, calls } = deploy(healthy, {}, false, { readFails: { before: true, after: true } });
      expect(out).toContain('the tape could not be read before the deploy');
      expect(calls).not.toContain('up');
      expect(code).toBe(1);
    });

    it('reports RESTARTED with an empty before when the tape did not exist before and runs after', () => {
      const { code, out } = deploy(null, {}, false, { appears: healthy });
      expect(out).toContain(`RESTARTED: crypto-tape (before: , now: ${healthy.startedAt} tape1)`);
      expect(code).toBe(1);
    });

    it('reports a tape that is absent before and after as not running', () => {
      const { code, out } = deploy(null);
      expect(out).toContain('NOT RUNNING: crypto-tape is absent');
      expect(code).toBe(1);
    });
  });

  describe('the container list', () => {
    it('fails when `ps -aq` fails, instead of checking no container', () => {
      const { code, out } = deploy(healthy, {}, false, { psFail: true });
      expect(out).toContain('NOT DEPLOYED: docker compose ps failed');
      expect(code).toBe(1);
    });

    it('fails when `ps -aq` lists nothing', () => {
      const { code, out } = deploy(healthy, {}, false, { psEmpty: true });
      expect(out).toContain('NOT DEPLOYED: docker compose ps listed no container');
      expect(code).toBe(1);
    });
  });
});
