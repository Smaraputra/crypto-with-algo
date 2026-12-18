// @vitest-environment node
import { NextRequest } from 'next/server';
import { describe, it, expect, vi, beforeEach } from 'vitest';

import { GET } from './route';
import { DERIVED_JOBS, HEARTBEAT_JOBS, SERVICE_JOBS } from '@/lib/cron-jobs';

vi.mock('@/lib/mongodb', () => ({ connectDB: vi.fn() }));

const mocks = vi.hoisted(() => ({
  heartbeatFind: vi.fn(),
  cronRunFindOne: vi.fn(),
  getEngineState: vi.fn(),
  getDemoState: vi.fn(),
  getSignalState: vi.fn(),
  getLiveState: vi.fn(),
}));

vi.mock('@/lib/models/job-heartbeat', () => ({
  JobHeartbeat: { find: mocks.heartbeatFind },
}));
vi.mock('@/lib/models/cron-run', () => ({
  CronRun: { findOne: mocks.cronRunFindOne },
}));
vi.mock('@/lib/trader/store', () => ({
  getEngineState: mocks.getEngineState,
}));
vi.mock('@/lib/trader/demo/store', () => ({
  getDemoState: mocks.getDemoState,
}));
vi.mock('@/lib/trader/signals/store', () => ({
  getSignalState: mocks.getSignalState,
}));
vi.mock('@/lib/trader/live/state-store', () => ({
  getLiveState: mocks.getLiveState,
}));

const SECRET = 'test-secret';

function request(auth = `Bearer ${SECRET}`): NextRequest {
  return new NextRequest('http://localhost:3000/api/health/cron', {
    headers: auth ? { authorization: auth } : {},
  });
}

/** Mongoose chain stubs: find().lean() and findOne().sort().select().lean(). */
function findReturning(docs: unknown[]) {
  return { lean: vi.fn().mockResolvedValue(docs) };
}
function findOneReturning(doc: unknown) {
  return {
    sort: () => ({
      select: () => ({ lean: vi.fn().mockResolvedValue(doc) }),
      lean: vi.fn().mockResolvedValue(doc),
    }),
  };
}

const now = Date.now();
const agoSeconds = (s: number) => new Date(now - s * 1000);

/** A fresh heartbeat for every wrapped job and service, so the baseline is all-healthy. */
function allHealthyHeartbeats() {
  return [...HEARTBEAT_JOBS, ...SERVICE_JOBS].map((spec) => ({
    job: spec.job,
    lastRunAt: new Date(now),
    lastSuccessAt: new Date(now),
    lastStatus: 'success',
    lastDurationMs: 10,
    lastResult: { ok: true },
    consecutiveFailures: 0,
    // The observation anchor: how far back this deployment could have seen a
    // run at all. Old enough here that nothing is excused as pending.
    createdAt: new Date(now - 30 * 24 * 3600 * 1000),
  }));
}

beforeEach(() => {
  vi.clearAllMocks();
  process.env.CRON_SECRET = SECRET;
  mocks.heartbeatFind.mockReturnValue(findReturning(allHealthyHeartbeats()));
  mocks.cronRunFindOne.mockReturnValue(
    findOneReturning({ status: 'completed', completedAt: new Date(now), scheduledAt: new Date(now) })
  );
  mocks.getEngineState.mockResolvedValue({
    key: 'engine',
    heartbeatAt: now,
    engineVersion: 1,
    paused: false,
    killed: false,
    leaseOwner: 'engine-aaaaaaaa',
    changedBy: null,
    changedAt: null,
    evaluateNowRequestedAt: null,
    flattenRequestedAt: null,
    flattenHandledAt: null,
    lastEvaluatedBarT: null,
  });
  mocks.getDemoState.mockResolvedValue({
    key: 'demo',
    heartbeatAt: now,
    instanceId: 'demo-aaaaaaaa',
    enabled: true,
    halted: false,
  });
  mocks.getSignalState.mockResolvedValue({
    key: 'signals',
    heartbeatAt: now,
    instanceId: 'signals-aaaaaaaa',
    mode: 'live',
    muted: false,
    mutedBy: null,
    mutedAt: null,
    sinceT: null,
    legendMessageId: null,
    lastSendOkAt: null,
    lastError: null,
  });
  mocks.getLiveState.mockImplementation(async (venue: string) => ({
    key: `live-${venue}`,
    venue,
    heartbeatAt: now,
    instanceId: `live-${venue}-aaaaaaaa`,
    enabled: true,
    halted: false,
  }));
});

describe('GET /api/health/cron', () => {
  it('rejects a request without the cron secret', async () => {
    const res = await GET(request(''));

    expect(res.status).toBe(401);
    expect(mocks.heartbeatFind).not.toHaveBeenCalled();
    expect(mocks.getEngineState).not.toHaveBeenCalled();
  });

  it('returns 200 and ok when every job is healthy', async () => {
    const res = await GET(request());
    const body = await res.json();

    expect(res.status).toBe(200);
    expect(body.status).toBe('ok');
    expect(body.summary).toEqual({
      healthy: HEARTBEAT_JOBS.length + SERVICE_JOBS.length + DERIVED_JOBS.length,
      overdue: 0,
      failing: 0,
      never_ran: 0,
      pending: 0,
    });
  });

  it('reports every wrapped job, every service and every derived job', async () => {
    const body = await (await GET(request())).json();

    expect(body.jobs).toHaveLength(HEARTBEAT_JOBS.length + SERVICE_JOBS.length + DERIVED_JOBS.length);
    for (const spec of [...HEARTBEAT_JOBS, ...SERVICE_JOBS]) {
      expect(body.jobs.some((j: { job: string }) => j.job === spec.job)).toBe(true);
    }
    expect(body.jobs.some((j: { job: string }) => j.job === 'llm-panel')).toBe(false);
  });

  it('reports trader-engine with healthy state and only engineVersion, paused and killed in lastResult', async () => {
    const res = await GET(request());
    const body = await res.json();

    expect(res.status).toBe(200);
    expect(JSON.stringify(body)).not.toContain('leaseOwner');
    const traderJob = body.jobs.find((j: { job: string }) => j.job === 'trader-engine');
    expect(traderJob).toBeDefined();
    expect(traderJob.state).toBe('healthy');
    expect(traderJob.lastResult).toEqual({
      engineVersion: 1,
      paused: false,
      killed: false,
    });
  });

  it('flags trader-engine as overdue when heartbeat is 10 minutes old', async () => {
    mocks.getEngineState.mockResolvedValue({
      heartbeatAt: now - 10 * 60 * 1000,
      engineVersion: 1,
      paused: false,
      killed: false,
    });

    const res = await GET(request());
    const body = await res.json();

    expect(res.status).toBe(503);
    expect(body.status).toBe('degraded');
    const traderJob = body.jobs.find((j: { job: string }) => j.job === 'trader-engine');
    expect(traderJob.state).toBe('overdue');
  });

  it('flags trader-engine as never_ran when heartbeatAt is null with 30-day observation anchor', async () => {
    mocks.getEngineState.mockResolvedValue({
      heartbeatAt: null,
      engineVersion: 1,
      paused: false,
      killed: false,
    });

    const res = await GET(request());
    const body = await res.json();

    expect(res.status).toBe(503);
    expect(body.status).toBe('degraded');
    const traderJob = body.jobs.find((j: { job: string }) => j.job === 'trader-engine');
    expect(traderJob.state).toBe('never_ran');
  });

  it('reports trader-engine as healthy when paused and killed with fresh heartbeat', async () => {
    mocks.getEngineState.mockResolvedValue({
      heartbeatAt: now,
      engineVersion: 1,
      paused: true,
      killed: true,
    });

    const res = await GET(request());
    const body = await res.json();

    expect(res.status).toBe(200);
    expect(body.status).toBe('ok');
    const traderJob = body.jobs.find((j: { job: string }) => j.job === 'trader-engine');
    expect(traderJob.state).toBe('healthy');
    expect(traderJob.lastResult).toEqual({
      engineVersion: 1,
      paused: true,
      killed: true,
    });
  });

  it('returns 503 instead of 500 when getEngineState rejects, logging error', async () => {
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    mocks.getEngineState.mockRejectedValue(new Error('engine store unreachable'));

    const res = await GET(request());
    const body = await res.json();

    expect(res.status).toBe(503);
    expect(body.status).toBe('degraded');
    expect(body.jobs).toHaveLength(HEARTBEAT_JOBS.length + SERVICE_JOBS.length + DERIVED_JOBS.length);
    const traderJob = body.jobs.find((j: { job: string }) => j.job === 'trader-engine');
    expect(traderJob.state).toBe('never_ran');
    expect(errorSpy).toHaveBeenCalledWith(
      'cron health: trader engine state unreadable:',
      'engine store unreachable'
    );
    errorSpy.mockRestore();
  });

  it('stays 200 when a daily job has no heartbeat but recording only just began', async () => {
    // The real outage shape: the cron container was recreated an hour ago, so a
    // daily job has had no opportunity to run. Its absence is not a fault.
    const beats = allHealthyHeartbeats()
      .filter((b) => b.job !== 'ingest-archive')
      .map((b) => ({ ...b, createdAt: new Date(now - 3600 * 1000) }));
    mocks.heartbeatFind.mockReturnValue(findReturning(beats));

    const res = await GET(request());
    const body = await res.json();

    expect(res.status).toBe(200);
    expect(body.status).toBe('ok');
    expect(body.summary.pending).toBeGreaterThanOrEqual(1);
    expect(body.summary.never_ran).toBe(0);
    expect(body.jobs.find((j: { job: string }) => j.job === 'ingest-archive').state).toBe('pending');
  });

  it('returns 503 and degraded when a job has never run', async () => {
    mocks.heartbeatFind.mockReturnValue(findReturning([]));

    const res = await GET(request());
    const body = await res.json();

    expect(res.status).toBe(503);
    expect(body.status).toBe('degraded');
    expect(body.summary.never_ran).toBe(HEARTBEAT_JOBS.length + SERVICE_JOBS.length);
  });

  it('returns 503 when one job is failing', async () => {
    const beats = allHealthyHeartbeats();
    beats[0] = { ...beats[0], lastStatus: 'failure', lastError: 'boom' } as (typeof beats)[number];
    mocks.heartbeatFind.mockReturnValue(findReturning(beats));

    const res = await GET(request());
    const body = await res.json();

    expect(res.status).toBe(503);
    expect(body.summary.failing).toBe(1);
    expect(body.jobs.find((j: { job: string }) => j.job === beats[0].job).lastError).toBe('boom');
  });

  it('flags a market recorder whose heartbeat stopped as overdue', async () => {
    // The recorder is a long-running container, not a crontab line. A row that
    // stops moving means the process died, hung or lost Mongo.
    const beats = allHealthyHeartbeats().map((b) =>
      b.job === 'market-recorder' ? { ...b, lastRunAt: agoSeconds(600), lastSuccessAt: agoSeconds(600) } : b
    );
    mocks.heartbeatFind.mockReturnValue(findReturning(beats));

    const res = await GET(request());
    const body = await res.json();
    const recorder = body.jobs.find((j: { job: string }) => j.job === 'market-recorder');

    expect(res.status).toBe(503);
    expect(recorder.state).toBe('overdue');
    expect(recorder.schedule).toMatch(/continuous/);
  });

  it('reports a recorder that is alive but disconnected as failing', async () => {
    const beats = allHealthyHeartbeats().map((b) =>
      b.job === 'market-recorder'
        ? { ...b, lastStatus: 'failure', lastError: 'disconnected for 120 s', lastFailureAt: new Date(now) }
        : b
    );
    mocks.heartbeatFind.mockReturnValue(findReturning(beats));

    const body = await (await GET(request())).json();
    const recorder = body.jobs.find((j: { job: string }) => j.job === 'market-recorder');

    expect(recorder.state).toBe('failing');
    expect(recorder.lastError).toBe('disconnected for 120 s');
  });

  it('stays healthy with no LLM panel record, since the panel is retired', async () => {
    const res = await GET(request());
    const body = await res.json();

    expect(res.status).toBe(200);
    expect(body.status).toBe('ok');
    expect(body.jobs.some((j: { job: string }) => j.job === 'llm-panel')).toBe(false);
  });

  it('no longer lists the monthly optimization', async () => {
    const body = await (await GET(request())).json();

    expect(body.jobs.some((j: { job: string }) => j.job === 'monthly-optimization')).toBe(false);
  });

  it('reports whether the cron secret is configured at all', async () => {
    const configured = await (await GET(request())).json();
    expect(configured.cronSecretConfigured).toBe(true);

    // An unset secret 401s every job forever, which otherwise looks exactly
    // like cron not running. The flag separates the two.
    delete process.env.CRON_SECRET;
    const res = await GET(request());
    expect(res.status).toBe(401);
  });

  it('returns 500 when the heartbeat read throws', async () => {
    mocks.heartbeatFind.mockImplementation(() => {
      throw new Error('mongo down');
    });

    const res = await GET(request());

    expect(res.status).toBe(500);
    expect((await res.json()).error).toBe('Internal server error');
  });

  it('test 9: reports trader-demo with healthy state when heartbeat is 20 s old, overdue when 10 minutes old, and never_ran when null', async () => {
    // 20 s old heartbeat: healthy
    mocks.getDemoState.mockResolvedValue({
      key: 'demo',
      heartbeatAt: now - 20 * 1000,
      instanceId: 'demo-instance-1',
      enabled: true,
      halted: false,
    });
    const resHealthy = await GET(request());
    const bodyHealthy = await resHealthy.json();
    expect(resHealthy.status).toBe(200);
    const demoJobHealthy = bodyHealthy.jobs.find((j: { job: string }) => j.job === 'trader-demo');
    expect(demoJobHealthy).toBeDefined();
    expect(demoJobHealthy.state).toBe('healthy');

    // 10 minutes old heartbeat: overdue
    mocks.getDemoState.mockResolvedValue({
      key: 'demo',
      heartbeatAt: now - 10 * 60 * 1000,
      instanceId: 'demo-instance-1',
      enabled: true,
      halted: false,
    });
    const resOverdue = await GET(request());
    const bodyOverdue = await resOverdue.json();
    expect(resOverdue.status).toBe(503);
    const demoJobOverdue = bodyOverdue.jobs.find((j: { job: string }) => j.job === 'trader-demo');
    expect(demoJobOverdue).toBeDefined();
    expect(demoJobOverdue.state).toBe('overdue');

    // null heartbeat: never_ran (same state as trader-engine)
    mocks.getDemoState.mockResolvedValue({
      key: 'demo',
      heartbeatAt: null,
      instanceId: 'demo-instance-1',
      enabled: false,
      halted: false,
    });
    const resNull = await GET(request());
    const bodyNull = await resNull.json();
    expect(resNull.status).toBe(503);
    const demoJobNull = bodyNull.jobs.find((j: { job: string }) => j.job === 'trader-demo');
    expect(demoJobNull).toBeDefined();
    expect(demoJobNull.state).toBe('never_ran');
  });

  it('test 10: a demo state that cannot be read is never_ran, not healthy (review 2026-11-16)', async () => {
    mocks.getDemoState.mockRejectedValue(new Error('db down'));
    const res = await GET(request());
    const body = await res.json();
    expect(res.status).toBe(503);
    expect(body.jobs.find((j: { job: string }) => j.job === 'trader-demo').state).toBe('never_ran');
  });

  it('test 11: a halted follower with a fresh heartbeat is healthy, and the answer carries three fields of its state and no more', async () => {
    mocks.getDemoState.mockResolvedValue({
      key: 'demo',
      heartbeatAt: now - 5_000,
      instanceId: 'demo-instance-1',
      enabled: true,
      halted: true,
      haltReason: 'position_mismatch',
      haltedAt: now - 60_000,
      changedBy: 'owner',
      changedAt: now - 120_000,
      lastReconcileAt: now - 30_000,
      lastReconcileOk: false,
      lastMismatches: [{ symbol: 'XRPUSDT', expected: 1, actual: 0 }],
    });
    const res = await GET(request());
    const body = await res.json();
    expect(res.status).toBe(200);
    const job = body.jobs.find((j: { job: string }) => j.job === 'trader-demo');
    expect(job.state).toBe('healthy');
    expect(job.lastResult).toEqual({ instanceId: 'demo-instance-1', enabled: true, halted: true });
  });

  it('test 12: trader-signals is healthy with a heartbeat 20 s old, overdue (and the route answers 503) with one 10 minutes old, and never_ran with a null heartbeat', async () => {
    // 20 s old heartbeat: healthy
    mocks.getSignalState.mockResolvedValue({
      key: 'signals',
      heartbeatAt: now - 20 * 1000,
      instanceId: 'signals-instance-1',
      mode: 'live',
      muted: false,
    });
    const resHealthy = await GET(request());
    const bodyHealthy = await resHealthy.json();
    expect(resHealthy.status).toBe(200);
    const signalJobHealthy = bodyHealthy.jobs.find((j: { job: string }) => j.job === 'trader-signals');
    expect(signalJobHealthy).toBeDefined();
    expect(signalJobHealthy.state).toBe('healthy');

    // 10 minutes old heartbeat: overdue
    mocks.getSignalState.mockResolvedValue({
      key: 'signals',
      heartbeatAt: now - 10 * 60 * 1000,
      instanceId: 'signals-instance-1',
      mode: 'live',
      muted: false,
    });
    const resOverdue = await GET(request());
    const bodyOverdue = await resOverdue.json();
    expect(resOverdue.status).toBe(503);
    const signalJobOverdue = bodyOverdue.jobs.find((j: { job: string }) => j.job === 'trader-signals');
    expect(signalJobOverdue).toBeDefined();
    expect(signalJobOverdue.state).toBe('overdue');

    // null heartbeat: never_ran
    mocks.getSignalState.mockResolvedValue({
      key: 'signals',
      heartbeatAt: null,
      instanceId: 'signals-instance-1',
      mode: 'live',
      muted: false,
    });
    const resNull = await GET(request());
    const bodyNull = await resNull.json();
    expect(resNull.status).toBe(503);
    const signalJobNull = bodyNull.jobs.find((j: { job: string }) => j.job === 'trader-signals');
    expect(signalJobNull).toBeDefined();
    expect(signalJobNull.state).toBe('never_ran');
  });

  it('test 13: a signal state that cannot be read (getSignalState rejects) is never_ran, not healthy, and the route answers 503', async () => {
    mocks.getSignalState.mockRejectedValue(new Error('signal state db down'));
    const res = await GET(request());
    const body = await res.json();
    expect(res.status).toBe(503);
    const job = body.jobs.find((j: { job: string }) => j.job === 'trader-signals');
    expect(job).toBeDefined();
    expect(job.state).toBe('never_ran');
  });

  it('test 14: a muted notifier in a dry run with a fresh heartbeat is healthy, and lastResult equals { instanceId: "signals-instance-1", mode: "dry_run", muted: true } exactly, for a state that also carries mutedBy, mutedAt, sinceT, legendMessageId, lastSendOkAt and a lastError of "sendMessage refused: Unauthorized"', async () => {
    mocks.getSignalState.mockResolvedValue({
      key: 'signals',
      heartbeatAt: now - 5_000,
      instanceId: 'signals-instance-1',
      mode: 'dry_run',
      muted: true,
      mutedBy: 'operator',
      mutedAt: now - 60_000,
      sinceT: now - 120_000,
      legendMessageId: 12345,
      lastSendOkAt: now - 30_000,
      lastError: 'sendMessage refused: Unauthorized',
    });
    const res = await GET(request());
    const body = await res.json();
    expect(res.status).toBe(200);
    const job = body.jobs.find((j: { job: string }) => j.job === 'trader-signals');
    expect(job).toBeDefined();
    expect(job.state).toBe('healthy');
    expect(job.lastResult).toEqual({
      instanceId: 'signals-instance-1',
      mode: 'dry_run',
      muted: true,
    });
    expect(JSON.stringify(body)).not.toContain('Unauthorized');
  });

  it('11. the health route reads trader-live from the newest heartbeat of the two venues', async () => {
    // Demo heartbeat fresh and live null: healthy
    mocks.getLiveState.mockImplementation(async (venue: string) => {
      if (venue === 'demo') {
        return {
          key: 'live-demo',
          venue: 'demo',
          heartbeatAt: now - 20 * 1000,
          instanceId: 'live-demo-1',
          enabled: true,
          halted: false,
        };
      }
      return {
        key: 'live-live',
        venue: 'live',
        heartbeatAt: null,
        instanceId: null,
        enabled: null,
        halted: false,
      };
    });
    const resHealthy1 = await GET(request());
    const bodyHealthy1 = await resHealthy1.json();
    expect(resHealthy1.status).toBe(200);
    const liveJobHealthy1 = bodyHealthy1.jobs.find((j: { job: string }) => j.job === 'trader-live');
    expect(liveJobHealthy1).toBeDefined();
    expect(liveJobHealthy1.state).toBe('healthy');

    // Demo stale and live fresh: healthy
    mocks.getLiveState.mockImplementation(async (venue: string) => {
      if (venue === 'demo') {
        return {
          key: 'live-demo',
          venue: 'demo',
          heartbeatAt: now - 10 * 60 * 1000,
          instanceId: 'live-demo-1',
          enabled: true,
          halted: false,
        };
      }
      return {
        key: 'live-live',
        venue: 'live',
        heartbeatAt: now - 15 * 1000,
        instanceId: 'live-live-1',
        enabled: true,
        halted: false,
      };
    });
    const resHealthy2 = await GET(request());
    const bodyHealthy2 = await resHealthy2.json();
    expect(resHealthy2.status).toBe(200);
    const liveJobHealthy2 = bodyHealthy2.jobs.find((j: { job: string }) => j.job === 'trader-live');
    expect(liveJobHealthy2).toBeDefined();
    expect(liveJobHealthy2.state).toBe('healthy');

    // Both stale: overdue
    mocks.getLiveState.mockImplementation(async (venue: string) => {
      if (venue === 'demo') {
        return {
          key: 'live-demo',
          venue: 'demo',
          heartbeatAt: now - 10 * 60 * 1000,
          instanceId: 'live-demo-1',
          enabled: true,
          halted: false,
        };
      }
      return {
        key: 'live-live',
        venue: 'live',
        heartbeatAt: now - 12 * 60 * 1000,
        instanceId: 'live-live-1',
        enabled: true,
        halted: false,
      };
    });
    const resOverdue = await GET(request());
    const bodyOverdue = await resOverdue.json();
    expect(resOverdue.status).toBe(503);
    const liveJobOverdue = bodyOverdue.jobs.find((j: { job: string }) => j.job === 'trader-live');
    expect(liveJobOverdue).toBeDefined();
    expect(liveJobOverdue.state).toBe('overdue');

    // Both null: the never-ran answer
    mocks.getLiveState.mockImplementation(async (venue: string) => ({
      key: `live-${venue}`,
      venue,
      heartbeatAt: null,
      instanceId: null,
      enabled: null,
      halted: false,
    }));
    const resNull = await GET(request());
    const bodyNull = await resNull.json();
    expect(resNull.status).toBe(503);
    const liveJobNull = bodyNull.jobs.find((j: { job: string }) => j.job === 'trader-live');
    expect(liveJobNull).toBeDefined();
    expect(liveJobNull.state).toBe('never_ran');

    // A halted venue with a fresh heartbeat: healthy
    mocks.getLiveState.mockImplementation(async (venue: string) => {
      if (venue === 'demo') {
        return {
          key: 'live-demo',
          venue: 'demo',
          heartbeatAt: now - 5 * 1000,
          instanceId: 'live-demo-1',
          enabled: true,
          halted: true,
        };
      }
      return {
        key: 'live-live',
        venue: 'live',
        heartbeatAt: null,
        instanceId: null,
        enabled: null,
        halted: false,
      };
    });
    const resHalted = await GET(request());
    const bodyHalted = await resHalted.json();
    expect(resHalted.status).toBe(200);
    const liveJobHalted = bodyHalted.jobs.find((j: { job: string }) => j.job === 'trader-live');
    expect(liveJobHalted).toBeDefined();
    expect(liveJobHalted.state).toBe('healthy');
  });
});
