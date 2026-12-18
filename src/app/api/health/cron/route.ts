import { NextRequest, NextResponse } from 'next/server';

import { verifyCronSecret } from '@/lib/cron-auth';
import { connectDB } from '@/lib/mongodb';
import { DERIVED_JOBS, HEARTBEAT_JOBS, SERVICE_JOBS } from '@/lib/cron-jobs';
import { classifyJob, isAllHealthy, summarize, type JobHealth, type JobState } from '@/lib/cron-health';
import { JobHeartbeat, type IJobHeartbeat } from '@/lib/models/job-heartbeat';
import { getEngineState } from '@/lib/trader/store';
import { getDemoState } from '@/lib/trader/demo/store';
import { getSignalState } from '@/lib/trader/signals/store';
import { getLiveState } from '@/lib/trader/live/state-store';

export const dynamic = 'force-dynamic';

/**
 * One call that answers "is everything still running?".
 *
 * WHY NOT AN EXTENSION OF /api/health: that route is the container
 * HEALTHCHECK target in the Dockerfile. If it went 503 because a cron job is
 * late, the app container would go unhealthy and anything keyed on
 * `service_healthy` would restart a perfectly good web app because a different
 * container's scheduler is behind. Liveness and freshness must not share a
 * status code, and /api/health must stay the cheap readyState check it is.
 *
 * This is inspection, not alerting: nothing here notifies anybody.
 */
export async function GET(req: NextRequest) {
  if (!verifyCronSecret(req)) {
    return NextResponse.json({ error: 'Unauthorized' }, { status: 401 });
  }

  const now = Date.now();

  try {
    await connectDB();

    const heartbeats = (await JobHeartbeat.find({}).lean()) as unknown as IJobHeartbeat[];
    const byJob = new Map(heartbeats.map((h) => [h.job, h]));

    // The earliest moment this deployment could have recorded a run. A job with
    // no heartbeat is only a fault once a full interval has passed since then;
    // before that its silence means the container was recreated, not that the
    // job is broken. Heartbeats live in Mongo and survive a recreate, so the
    // oldest one is the honest anchor rather than process start.
    const observedSinceMs = heartbeats.reduce<number | null>((oldest, heartbeat) => {
      const created = heartbeat.createdAt?.getTime();
      if (created == null || !Number.isFinite(created)) return oldest;
      return oldest == null || created < oldest ? created : oldest;
    }, null);

    const jobs: JobHealth[] = HEARTBEAT_JOBS.map((spec) =>
      classifyJob(spec, (byJob.get(spec.job) as JobState | undefined) ?? null, now, observedSinceMs)
    );

    // Long-running services write the same heartbeat row a cron route does, so
    // they are classified the same way: overdue once the row stops moving.
    for (const spec of SERVICE_JOBS) {
      jobs.push(classifyJob(spec, (byJob.get(spec.job) as JobState | undefined) ?? null, now, observedSinceMs));
    }

    for (const spec of DERIVED_JOBS) {
      jobs.push(classifyJob(spec, await derivedState(spec.job), now, observedSinceMs));
    }

    const summary = summarize(jobs);
    const healthy = isAllHealthy(summary);

    return NextResponse.json(
      {
        status: healthy ? 'ok' : 'degraded',
        checkedAt: new Date(now).toISOString(),
        // Distinguishes "nothing is running" from "nothing can authenticate":
        // an unset CRON_SECRET makes every crontab line send `Bearer ` and
        // every job 401 forever, which otherwise looks identical to silence.
        cronSecretConfigured: Boolean(process.env.CRON_SECRET),
        summary,
        jobs: jobs.sort((a, b) => a.job.localeCompare(b.job)),
      },
      { status: healthy ? 200 : 503 }
    );
  } catch (error) {
    console.error('Error building cron health:', error instanceof Error ? error.message : 'Unknown error');
    return NextResponse.json({ error: 'Internal server error' }, { status: 500 });
  }
}

/**
 * State for a job with no heartbeat row, read from whatever record it does
 * leave behind. See `DERIVED_JOBS` for why each one is here. For trader-engine,
 * liveness is read from traderstate.heartbeatAt; any unhandled derived job
 * reads as never_ran. For trader-signals, liveness is read from
 * tradersignalstate.heartbeatAt. For trader-live, liveness is read from the
 * newest heartbeatAt of the two venue rows.
 */
async function derivedState(job: string): Promise<JobState | null> {
  if (job === 'trader-engine') {
    try {
      const state = await getEngineState();
      if (state.heartbeatAt == null) {
        return null;
      }
      return {
        lastRunAt: new Date(state.heartbeatAt),
        lastSuccessAt: new Date(state.heartbeatAt),
        lastStatus: 'success',
        consecutiveFailures: 0,
        lastResult: {
          engineVersion: state.engineVersion,
          paused: state.paused,
          killed: state.killed,
        },
      };
    } catch (error) {
      console.error(
        'cron health: trader engine state unreadable:',
        error instanceof Error ? error.message : 'Unknown error'
      );
      return null;
    }
  }

  if (job === 'trader-demo') {
    try {
      const state = await getDemoState();
      if (state.heartbeatAt == null) {
        return null;
      }
      // A halted follower with a fresh heartbeat reads healthy: the halt is reported by the demo command, not by the health route.
      return {
        lastRunAt: new Date(state.heartbeatAt),
        lastSuccessAt: new Date(state.heartbeatAt),
        lastStatus: 'success',
        consecutiveFailures: 0,
        lastResult: {
          instanceId: state.instanceId,
          enabled: state.enabled,
          halted: state.halted,
        },
      };
    } catch (error) {
      console.error(
        'cron health: trader demo state unreadable:',
        error instanceof Error ? error.message : 'Unknown error'
      );
      return null;
    }
  }

  if (job === 'trader-signals') {
    try {
      const state = await getSignalState();
      if (state.heartbeatAt == null) {
        return null;
      }
      // A muted notifier and a dry run with a fresh heartbeat read healthy: the mute and the mode are reported by the signals command, not by the health route.
      return {
        lastRunAt: new Date(state.heartbeatAt),
        lastSuccessAt: new Date(state.heartbeatAt),
        lastStatus: 'success',
        consecutiveFailures: 0,
        lastResult: {
          instanceId: state.instanceId,
          mode: state.mode,
          muted: state.muted,
        },
      };
    } catch (error) {
      console.error(
        'cron health: trader signals state unreadable:',
        error instanceof Error ? error.message : 'Unknown error'
      );
      return null;
    }
  }

  if (job === 'trader-live') {
    try {
      const [demo, live] = await Promise.all([
        getLiveState('demo'),
        getLiveState('live'),
      ]);
      const demoHeartbeat = demo?.heartbeatAt ?? null;
      const liveHeartbeat = live?.heartbeatAt ?? null;
      const newestHeartbeat =
        demoHeartbeat == null && liveHeartbeat == null
          ? null
          : Math.max(demoHeartbeat ?? -Infinity, liveHeartbeat ?? -Infinity);

      if (newestHeartbeat == null || !Number.isFinite(newestHeartbeat)) {
        return null;
      }

      // A halted follower with a fresh heartbeat reads healthy: the halt is reported by the live command, not by the health route.
      return {
        lastRunAt: new Date(newestHeartbeat),
        lastSuccessAt: new Date(newestHeartbeat),
        lastStatus: 'success',
        consecutiveFailures: 0,
        lastResult: {
          demo: {
            instanceId: demo.instanceId,
            enabled: demo.enabled,
            halted: demo.halted,
          },
          live: {
            instanceId: live.instanceId,
            enabled: live.enabled,
            halted: live.halted,
          },
        },
      };
    } catch (error) {
      console.error(
        'cron health: trader live state unreadable:',
        error instanceof Error ? error.message : 'Unknown error'
      );
      return null;
    }
  }

  console.warn(`cron health: no state reader for derived job ${job}`);
  return null;
}
