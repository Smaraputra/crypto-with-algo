/**
 * The status line of /trader: one item per service, red ('down') when something needs the owner, with the
 * cause named. Pure: the view assembler reads the state rows and passes them in.
 */

/** The engine's lease is taken over after 3 minutes without a heartbeat, so a heartbeat older than that is a stopped engine. */
export const ENGINE_STALE_MS = 180_000;
/** The other services beat every 60 s; cron-health gives a 60 s job 180 s of grace (60 + 180). */
export const SERVICE_STALE_MS = 240_000;

export type HealthLevel = 'ok' | 'warn' | 'down' | 'off';

export interface HealthItem {
  service: 'engine' | 'demo' | 'signals' | 'live';
  level: HealthLevel;
  label: string;
  cause: string | null;
  /** A muted line under the label for a non-down item (for a held halt, why it is kept). */
  note?: string;
}

export interface LiveVenueHealth {
  venue: 'demo' | 'live';
  halted: boolean;
  haltReason: string | null;
  haltedAt: number | null;
  enabled: boolean | null;
  heartbeatAt: number | null;
  lastReconcileOk: boolean | null;
  nakedSymbols: string[];
}

export interface HealthInput {
  engine: { paused: boolean; killed: boolean; engineVersion: number | null; heartbeatAgeMs: number | null };
  demo: { halted: boolean; haltReason: string | null; enabled: boolean | null; heartbeatAt: number | null; lastReconcileOk: boolean | null };
  signals: { mode: 'live' | 'dry_run' | 'bad_credentials' | null; muted: boolean; lastError: string | null; heartbeatAt: number | null };
  live: LiveVenueHealth[];
}

function age(ms: number): string {
  const s = Math.floor(ms / 1000);
  return `${Math.floor(s / 60)}m ${s % 60}s`;
}

function staleCause(heartbeatAt: number | null, nowMs: number, limitMs: number): string | null {
  if (heartbeatAt === null) return 'no heartbeat';
  const ageMs = nowMs - heartbeatAt;
  return ageMs > limitMs ? `heartbeat ${age(ageMs)} old` : null;
}

function engineItem(e: HealthInput['engine']): HealthItem {
  const label = e.engineVersion === null ? 'engine' : `v${e.engineVersion}`;
  let cause: string | null = null;
  if (e.killed) cause = 'killed';
  else if (e.paused) cause = 'paused';
  else if (e.heartbeatAgeMs === null) cause = 'no heartbeat';
  else if (e.heartbeatAgeMs > ENGINE_STALE_MS) cause = `heartbeat ${age(e.heartbeatAgeMs)} old`;
  return { service: 'engine', level: cause ? 'down' : 'ok', label, cause };
}

function demoItem(d: HealthInput['demo'], nowMs: number): HealthItem {
  let cause: string | null = null;
  if (d.halted) cause = `halted: ${d.haltReason ?? 'no reason recorded'}`;
  else if (d.lastReconcileOk === false) cause = 'last reconcile failed';
  else cause = staleCause(d.heartbeatAt, nowMs, SERVICE_STALE_MS);
  if (cause) return { service: 'demo', level: 'down', label: 'demo', cause };
  if (d.enabled === false) return { service: 'demo', level: 'warn', label: 'dry run', cause: null };
  return { service: 'demo', level: 'ok', label: 'sending', cause: null };
}

function signalsItem(s: HealthInput['signals'], nowMs: number): HealthItem {
  let cause: string | null = null;
  if (s.mode === 'bad_credentials') cause = 'bad credentials';
  else if (s.muted) cause = 'muted';
  else if (s.lastError) cause = `last error: ${s.lastError}`;
  else cause = staleCause(s.heartbeatAt, nowMs, SERVICE_STALE_MS);
  if (cause) return { service: 'signals', level: 'down', label: 'signals', cause };
  if (s.mode === 'dry_run') return { service: 'signals', level: 'warn', label: 'dry run', cause: null };
  return { service: 'signals', level: 'ok', label: 'live', cause: null };
}

/**
 * Halts the owner keeps on purpose. Matched on venue, reason and the exact halt time, so any later halt
 * reads as down again. Remove an entry when the follower is unhalted.
 */
export const HELD_LIVE_HALTS: readonly { venue: 'demo' | 'live'; haltReason: string; haltedAt: number; until: string }[] = [
  // Owner 2026-11-28 and 2026-12-14: stays halted until a rule passes a registered test.
  { venue: 'demo', haltReason: 'position_mismatch', haltedAt: 1_795_801_581_861, until: 'a registered pass' },
];

export function heldLiveHalt(v: {
  venue: 'demo' | 'live';
  halted: boolean;
  haltReason: string | null;
  haltedAt: number | null;
}): (typeof HELD_LIVE_HALTS)[number] | null {
  if (!v.halted) return null;
  return (
    HELD_LIVE_HALTS.find((h) => h.venue === v.venue && h.haltReason === v.haltReason && h.haltedAt === v.haltedAt) ?? null
  );
}

function liveItem(venues: LiveVenueHealth[], nowMs: number): HealthItem {
  const started = venues.filter((v) => v.heartbeatAt !== null || v.enabled !== null);
  if (started.length === 0) return { service: 'live', level: 'off', label: 'not running', cause: null };
  // One follower process runs one venue. A halt or a coin without a stop matters on any venue (a stopped
  // venue can still hold a position); staleness and reconcile are judged on the venue that runs, the one with
  // the newest heartbeat, so a venue left behind after a switch does not read as down for good.
  for (const v of started) {
    if (v.nakedSymbols.length > 0) return { service: 'live', level: 'down', label: 'live', cause: `${v.venue}: coins without a stop: ${v.nakedSymbols.join(', ')}` };
  }
  let held: { venue: LiveVenueHealth; entry: (typeof HELD_LIVE_HALTS)[number] } | null = null;
  for (const v of started) {
    if (!v.halted) continue;
    const entry = heldLiveHalt(v);
    if (!entry) return { service: 'live', level: 'down', label: 'live', cause: `${v.venue}: halted: ${v.haltReason ?? 'no reason recorded'}` };
    held = { venue: v, entry };
  }
  const running = [...started].sort((a, b) => (b.heartbeatAt ?? -Infinity) - (a.heartbeatAt ?? -Infinity))[0];
  const cause = running.lastReconcileOk === false ? 'last reconcile failed' : staleCause(running.heartbeatAt, nowMs, SERVICE_STALE_MS);
  if (cause) return { service: 'live', level: 'down', label: 'live', cause: `${running.venue}: ${cause}` };
  if (held) {
    const since = new Date(held.entry.haltedAt).toISOString().slice(0, 16).replace('T', ' ');
    return {
      service: 'live',
      level: 'warn',
      label: `halted on ${held.venue.venue}, held`,
      cause: null,
      note: `Held by the owner until ${held.entry.until}: ${held.venue.haltReason} since ${since} UTC`,
    };
  }
  if (running.enabled === true) return { service: 'live', level: 'ok', label: `sending on ${running.venue}`, cause: null };
  return { service: 'live', level: 'warn', label: `dry run on ${running.venue}`, cause: null };
}

export function buildHealth(input: HealthInput, nowMs: number): HealthItem[] {
  return [engineItem(input.engine), demoItem(input.demo, nowMs), signalsItem(input.signals, nowMs), liveItem(input.live, nowMs)];
}
