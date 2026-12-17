import { describe, expect, it } from 'vitest';
import { ENGINE_STALE_MS, SERVICE_STALE_MS, buildHealth, type HealthInput } from './health';

const NOW = 1795265000000;

function input(over: Partial<{ engine: Partial<HealthInput['engine']>; demo: Partial<HealthInput['demo']>; signals: Partial<HealthInput['signals']>; live: HealthInput['live'] }> = {}): HealthInput {
  return {
    engine: { paused: false, killed: false, engineVersion: 7, heartbeatAgeMs: 12_000, ...over.engine },
    demo: { halted: false, haltReason: null, enabled: true, heartbeatAt: NOW - 10_000, lastReconcileOk: true, ...over.demo },
    signals: { mode: 'live', muted: false, lastError: null, heartbeatAt: NOW - 10_000, ...over.signals },
    live: over.live ?? [
      { venue: 'demo', halted: false, haltReason: null, haltedAt: null, enabled: false, heartbeatAt: NOW - 10_000, lastReconcileOk: true, nakedSymbols: [] },
      { venue: 'live', halted: false, haltReason: null, haltedAt: null, enabled: null, heartbeatAt: null, lastReconcileOk: null, nakedSymbols: [] },
    ],
  };
}

const by = (items: ReturnType<typeof buildHealth>, service: string) => items.find((i) => i.service === service)!;

describe('buildHealth', () => {
  it('1. the stale limits are 3 minutes for the engine (its lease) and 4 minutes for the 60 s services', () => {
    expect(ENGINE_STALE_MS).toBe(180_000);
    expect(SERVICE_STALE_MS).toBe(240_000);
  });

  it('2. a healthy setup: engine ok with its version, demo ok, signals ok, live a dry run', () => {
    const items = buildHealth(input(), NOW);
    expect(items.map((i) => i.service)).toEqual(['engine', 'demo', 'signals', 'live']);
    expect(by(items, 'engine')).toEqual({ service: 'engine', level: 'ok', label: 'v7', cause: null });
    expect(by(items, 'demo').level).toBe('ok');
    expect(by(items, 'signals')).toMatchObject({ level: 'ok', label: 'live' });
    expect(by(items, 'live')).toMatchObject({ level: 'warn', label: 'dry run on demo', cause: null });
  });

  it.each([
    [{ killed: true }, 'killed'],
    [{ paused: true }, 'paused'],
    [{ heartbeatAgeMs: ENGINE_STALE_MS + 1 }, 'heartbeat 3m 0s old'],
    [{ heartbeatAgeMs: null }, 'no heartbeat'],
  ])('3. engine %o is down with cause %s', (engine, cause) => {
    expect(by(buildHealth(input({ engine }), NOW), 'engine')).toMatchObject({ level: 'down', cause });
  });

  it('4. at exactly the stale limit the engine is still ok', () => {
    expect(by(buildHealth(input({ engine: { heartbeatAgeMs: ENGINE_STALE_MS } }), NOW), 'engine').level).toBe('ok');
  });

  it.each([
    [{ halted: true, haltReason: 'position_mismatch' }, 'halted: position_mismatch'],
    [{ lastReconcileOk: false }, 'last reconcile failed'],
    [{ heartbeatAt: NOW - SERVICE_STALE_MS - 1 }, 'heartbeat 4m 0s old'],
    [{ heartbeatAt: null }, 'no heartbeat'],
  ])('5. demo %o is down with cause %s', (demo, cause) => {
    expect(by(buildHealth(input({ demo }), NOW), 'demo')).toMatchObject({ level: 'down', cause });
  });

  it('6. a demo follower that is not enabled is a dry run (warn)', () => {
    expect(by(buildHealth(input({ demo: { enabled: false } }), NOW), 'demo')).toMatchObject({ level: 'warn', label: 'dry run' });
  });

  it.each([
    [{ muted: true }, 'muted'],
    [{ mode: 'bad_credentials' as const }, 'bad credentials'],
    [{ lastError: 'HTTP 400 chat not found' }, 'last error: HTTP 400 chat not found'],
    [{ heartbeatAt: null }, 'no heartbeat'],
  ])('7. signals %o is down with cause %s', (signals, cause) => {
    expect(by(buildHealth(input({ signals }), NOW), 'signals')).toMatchObject({ level: 'down', cause });
  });

  it('8. a notifier in dry run is warn', () => {
    expect(by(buildHealth(input({ signals: { mode: 'dry_run' } }), NOW), 'signals')).toMatchObject({ level: 'warn', label: 'dry run' });
  });

  it('9. live: coins without a stop are down and named, a halt is down with its reason, a stale heartbeat is down', () => {
    const base = input().live[0];
    expect(by(buildHealth(input({ live: [{ ...base, enabled: true, nakedSymbols: ['BTCUSDT', 'ETHUSDT'] }] }), NOW), 'live')).toMatchObject({
      level: 'down',
      cause: 'demo: coins without a stop: BTCUSDT, ETHUSDT',
    });
    expect(by(buildHealth(input({ live: [{ ...base, halted: true, haltReason: 'liquidated', haltedAt: null }] }), NOW), 'live')).toMatchObject({
      level: 'down',
      cause: 'demo: halted: liquidated',
    });
    expect(by(buildHealth(input({ live: [{ ...base, heartbeatAt: NOW - SERVICE_STALE_MS - 1 }] }), NOW), 'live')).toMatchObject({
      level: 'down',
      cause: 'demo: heartbeat 4m 0s old',
    });
  });

  it('10. live sending on the live venue is ok and says so', () => {
    const live = { venue: 'live' as const, halted: false, haltReason: null, haltedAt: null, enabled: true, heartbeatAt: NOW - 5_000, lastReconcileOk: true, nakedSymbols: [] };
    expect(by(buildHealth(input({ live: [live] }), NOW), 'live')).toMatchObject({ level: 'ok', label: 'sending on live' });
  });

  it('11. live with no venue ever started reads not running (off), never down', () => {
    const never = { venue: 'demo' as const, halted: false, haltReason: null, haltedAt: null, enabled: null, heartbeatAt: null, lastReconcileOk: null, nakedSymbols: [] };
    expect(by(buildHealth(input({ live: [never] }), NOW), 'live')).toEqual({ service: 'live', level: 'off', label: 'not running', cause: null });
  });

  it('12. after a switch to the live venue, a demo venue left behind with an old heartbeat does not read as down', () => {
    const oldDemo = { venue: 'demo' as const, halted: false, haltReason: null, haltedAt: null, enabled: false, heartbeatAt: NOW - 3 * 24 * 3_600_000, lastReconcileOk: true, nakedSymbols: [] };
    const live = { venue: 'live' as const, halted: false, haltReason: null, haltedAt: null, enabled: true, heartbeatAt: NOW - 5_000, lastReconcileOk: true, nakedSymbols: [] };
    expect(by(buildHealth(input({ live: [oldDemo, live] }), NOW), 'live')).toMatchObject({ level: 'ok', label: 'sending on live' });
  });

  it('13. a coin without a stop or a halt on a venue that no longer runs still reads as down', () => {
    const oldDemo = { venue: 'demo' as const, halted: false, haltReason: null, haltedAt: null, enabled: false, heartbeatAt: NOW - 3 * 24 * 3_600_000, lastReconcileOk: true, nakedSymbols: ['ETHUSDT'] };
    const live = { venue: 'live' as const, halted: false, haltReason: null, haltedAt: null, enabled: true, heartbeatAt: NOW - 5_000, lastReconcileOk: true, nakedSymbols: [] };
    expect(by(buildHealth(input({ live: [oldDemo, live] }), NOW), 'live')).toMatchObject({ level: 'down', cause: 'demo: coins without a stop: ETHUSDT' });
    expect(by(buildHealth(input({ live: [{ ...oldDemo, nakedSymbols: [], halted: true, haltReason: 'liquidated', haltedAt: null }, live] }), NOW), 'live')).toMatchObject({ level: 'down', cause: 'demo: halted: liquidated' });
  });

  it('14. the running venue going stale reads as down with its own name', () => {
    const oldDemo = { venue: 'demo' as const, halted: false, haltReason: null, haltedAt: null, enabled: false, heartbeatAt: NOW - 3 * 24 * 3_600_000, lastReconcileOk: true, nakedSymbols: [] };
    const live = { venue: 'live' as const, halted: false, haltReason: null, haltedAt: null, enabled: true, heartbeatAt: NOW - SERVICE_STALE_MS - 1, lastReconcileOk: true, nakedSymbols: [] };
    expect(by(buildHealth(input({ live: [oldDemo, live] }), NOW), 'live')).toMatchObject({ level: 'down', cause: 'live: heartbeat 4m 0s old' });
  });

  it('15. the owner-held halt (demo, position_mismatch, halted 2026-11-27 17:46:21.861 UTC) reads as a held warn, not down', () => {
    const held = { venue: 'demo' as const, halted: true, haltReason: 'position_mismatch', haltedAt: 1_795_801_581_861, enabled: false, heartbeatAt: NOW - 10_000, lastReconcileOk: true, nakedSymbols: [] };
    expect(by(buildHealth(input({ live: [held] }), NOW), 'live')).toEqual({
      service: 'live',
      level: 'warn',
      label: 'halted on demo, held',
      cause: null,
      note: 'Held by the owner until a registered pass: position_mismatch since 2026-11-27 17:46 UTC',
    });
  });

  it('16. a halt that differs from the held one in time or reason is still down', () => {
    const held = { venue: 'demo' as const, halted: true, haltReason: 'position_mismatch', haltedAt: 1_795_801_581_861, enabled: false, heartbeatAt: NOW - 10_000, lastReconcileOk: true, nakedSymbols: [] };
    expect(by(buildHealth(input({ live: [{ ...held, haltedAt: 1_795_801_581_862 }] }), NOW), 'live')).toMatchObject({
      level: 'down',
      cause: 'demo: halted: position_mismatch',
    });
    expect(by(buildHealth(input({ live: [{ ...held, haltReason: 'stop_refused' }] }), NOW), 'live')).toMatchObject({
      level: 'down',
      cause: 'demo: halted: stop_refused',
    });
  });

  it('17. a held halt with a stale heartbeat or a naked coin is still down with that cause', () => {
    const held = { venue: 'demo' as const, halted: true, haltReason: 'position_mismatch', haltedAt: 1_795_801_581_861, enabled: false, heartbeatAt: NOW - 10_000, lastReconcileOk: true, nakedSymbols: [] };
    expect(by(buildHealth(input({ live: [{ ...held, heartbeatAt: NOW - SERVICE_STALE_MS - 1 }] }), NOW), 'live')).toMatchObject({
      level: 'down',
      cause: 'demo: heartbeat 4m 0s old',
    });
    expect(by(buildHealth(input({ live: [{ ...held, nakedSymbols: ['AVAXUSDT'] }] }), NOW), 'live')).toMatchObject({
      level: 'down',
      cause: 'demo: coins without a stop: AVAXUSDT',
    });
  });

  it('18. a held halt on one venue does not cover a different halt on another', () => {
    const held = { venue: 'demo' as const, halted: true, haltReason: 'position_mismatch', haltedAt: 1_795_801_581_861, enabled: false, heartbeatAt: NOW - 10_000, lastReconcileOk: true, nakedSymbols: [] };
    const other = { venue: 'live' as const, halted: true, haltReason: 'liquidated', haltedAt: NOW - 1_000, enabled: true, heartbeatAt: NOW - 5_000, lastReconcileOk: true, nakedSymbols: [] };
    expect(by(buildHealth(input({ live: [held, other] }), NOW), 'live')).toMatchObject({
      level: 'down',
      cause: 'live: halted: liquidated',
    });
  });
});
