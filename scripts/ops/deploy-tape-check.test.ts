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
const render = (values) => args[2].replace(/\\{\\{(\\.[A-Za-z.]+)\\}\\}/g, (_, key) => {
  if (!(key in values)) throw new Error('unknown field ' + key);
  return String(values[key]);
});
if (args[0] === 'compose') {
  if (args.includes('up') && world.tape) {
    Object.assign(world.tape, world.duringDeploy);
    fs.writeFileSync(process.env.WORLD, JSON.stringify(world));
  }
  if (args.includes('ps')) console.log('app1\\n' + (world.tape ? 'tapeid' : ''));
  if (args.includes('config')) console.log('app\\n' + (world.profileActive ? 'tape' : 'db'));
} else if (args[0] === 'image') {
  if (args[1] === 'inspect') console.log('sha256:img1');
} else if (args[0] === 'inspect' && args[3] === 'tapeid') {
  console.log(render({ '.Name': '/crypto-tape', '.State.Status': 'running', '.Config.Image': 'crypto-tape', '.Image': 'sha256:rebuilt' }));
} else if (args[0] === 'inspect' && args[3] === 'app1') {
  console.log(render({ '.Name': '/crypto-app', '.State.Status': 'running', '.Config.Image': 'crypto-app', '.Image': 'sha256:img1' }));
} else if (args[0] === 'inspect' && args[3] === 'crypto-tape' && world.tape) {
  const t = world.tape;
  console.log(render({ '.State.Status': t.status, '.State.Running': t.running, '.State.StartedAt': t.startedAt, '.Id': t.id }));
} else {
  console.log('');
  console.error('Error: No such object');
  process.exit(1);
}
`;

const healthy: Tape = { status: 'running', running: true, startedAt: '2026-11-28T17:00:00.1Z', id: 'tape1' };
const LATER = '2026-12-05T02:00:00.2Z';

const dirs: string[] = [];
afterEach(() => {
  for (const d of dirs.splice(0)) rmSync(d, { recursive: true, force: true });
});

function deploy(
  tape: Tape | null,
  duringDeploy: Partial<Tape> = {},
  profileActive = false,
): { code: number | null; out: string } {
  const dir = mkdtempSync(join(tmpdir(), 'deploy-tape-'));
  dirs.push(dir);
  const stub = (name: string, body: string) => {
    writeFileSync(join(dir, name), body);
    chmodSync(join(dir, name), 0o755);
  };
  stub('docker', DOCKER_STUB);
  stub('git', '#!/bin/sh\necho abc1234\n');
  stub('df', '#!/bin/sh\nprintf "Avail\\n 100G\\n"\n');
  writeFileSync(join(dir, 'world.json'), JSON.stringify({ tape, duringDeploy, profileActive }));
  // The server folder does not exist here, so the script's `cd` does nothing.
  const run = spawnSync('bash', ['-c', `cd() { :; }\n${deployScript()}`], {
    encoding: 'utf8',
    env: { ...process.env, PATH: `${dir}${delimiter}${process.env.PATH}`, WORLD: join(dir, 'world.json') },
  });
  return { code: run.status, out: `${run.stdout}${run.stderr}` };
}

describe('deploy workflow: the tape recorder check', { timeout: 30_000 }, () => {
  it('passes when the tape ran through the deploy untouched', () => {
    const { code, out } = deploy(healthy);
    expect(out).toContain('/crypto-app running crypto-app');
    expect(out).not.toMatch(/NOT RUNNING|RESTARTED/);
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
    const { code, out } = deploy(healthy, {}, true);
    expect(out).toContain('the tape profile is active');
    expect(out).not.toContain('free disk after the build');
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
});
