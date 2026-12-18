import { describe, expect, it } from 'vitest';
import { DEPLOY_LEAD_MS, DEPLOY_QUIET_MS, deployWindow } from './deploy-window';
import { versionSegments, versionWindow } from './version-window';

const H4 = 4 * 3_600_000;
const DAY = 24 * 3_600_000;
const T0 = 1795219200000; // 2026-11-21 00:00 UTC, a 4h close

describe('versionWindow', () => {
  const starts = [
    { t: 1000, engineVersion: 5 },
    { t: 2000, engineVersion: 6 },
    { t: 2500, engineVersion: 6 }, // a restart of version 6
    { t: 3000, engineVersion: 7 },
    { t: 3500, engineVersion: 7 },
  ];

  it('1. a version runs from its first start to the first start of a higher version', () => {
    expect(versionWindow(starts, 6, 9999)).toEqual({ fromMs: 2000, toMs: 3000 });
  });

  it('2. the newest version runs to now', () => {
    expect(versionWindow(starts, 7, 9999)).toEqual({ fromMs: 3000, toMs: 9999 });
  });

  it('3. the order of the rows does not matter', () => {
    expect(versionWindow([...starts].reverse(), 6, 9999)).toEqual({ fromMs: 2000, toMs: 3000 });
  });

  it('4. a version without a start row has no window', () => {
    expect(versionWindow(starts, 4, 9999)).toBeNull();
    expect(versionWindow([], 7, 9999)).toBeNull();
  });

  it('5. "all" runs from 0 to now', () => {
    expect(versionWindow(starts, 'all', 9999)).toEqual({ fromMs: 0, toMs: 9999 });
    expect(versionWindow([], 'all', 9999)).toEqual({ fromMs: 0, toMs: 9999 });
  });

  it('6. a rollback ends the segment of the newer version: its pairs, counted by time, are not mixed in', () => {
    const rolled = [...starts, { t: 4000, engineVersion: 6 }];
    expect(versionSegments(rolled, 7, 9999)).toEqual([{ fromMs: 3000, toMs: 4000 }]);
    expect(versionSegments(rolled, 6, 9999)).toEqual([{ fromMs: 2000, toMs: 3000 }, { fromMs: 4000, toMs: 9999 }]);
  });

  it('7. a rollback and a return give the version two segments, and the rollback span belongs to the older version only', () => {
    const back = [...starts, { t: 4000, engineVersion: 6 }, { t: 5000, engineVersion: 7 }, { t: 5500, engineVersion: 7 }];
    expect(versionSegments(back, 7, 9999)).toEqual([{ fromMs: 3000, toMs: 4000 }, { fromMs: 5000, toMs: 9999 }]);
    expect(versionWindow(back, 7, 9999)).toEqual({ fromMs: 3000, toMs: 9999 });
    expect(versionSegments(back, 6, 9999)).toEqual([{ fromMs: 2000, toMs: 3000 }, { fromMs: 4000, toMs: 5000 }]);
    expect(versionSegments(back, 4, 9999)).toEqual([]);
  });
});

describe('deployWindow', () => {
  it('1. the quiet period is 20 minutes', () => {
    expect(DEPLOY_QUIET_MS).toBe(20 * 60_000);
  });

  it('2. exactly at a 4h close the window is closed until 20 minutes later', () => {
    expect(deployWindow(T0, 0)).toEqual({ state: 'closed', nextCloseMs: T0 + H4, opensAtMs: T0 + DEPLOY_QUIET_MS });
  });

  it('3. one millisecond before the 20 minutes end it is still closed, at the 20 minutes it is open', () => {
    expect(deployWindow(T0 + DEPLOY_QUIET_MS - 1, 0).state).toBe('closed');
    expect(deployWindow(T0 + DEPLOY_QUIET_MS, 0)).toEqual({ state: 'open', nextCloseMs: T0 + H4, opensAtMs: null });
  });

  it('4. within 15 minutes of the next close it reads closing, opening 20 minutes after that close; just before that it is open', () => {
    expect(DEPLOY_LEAD_MS).toBe(15 * 60_000);
    expect(deployWindow(T0 + H4 - 1, 0)).toEqual({ state: 'closing', nextCloseMs: T0 + H4, opensAtMs: T0 + H4 + DEPLOY_QUIET_MS });
    expect(deployWindow(T0 + H4 - DEPLOY_LEAD_MS, 0).state).toBe('closing');
    expect(deployWindow(T0 + H4 - DEPLOY_LEAD_MS - 1, 0)).toEqual({ state: 'open', nextCloseMs: T0 + H4, opensAtMs: null });
  });

  it('5. resting orders block the window even when the quiet period is over', () => {
    expect(deployWindow(T0 + DEPLOY_QUIET_MS + 1, 2)).toEqual({ state: 'blocked', nextCloseMs: T0 + H4, opensAtMs: null });
  });

  it('6. inside the quiet period the window reads closed, also with resting orders', () => {
    expect(deployWindow(T0 + 60_000, 3).state).toBe('closed');
  });

  it('7. the 04:00 and 00:00 closes of the next day line up on the 4h grid', () => {
    expect(deployWindow(T0 + H4 + 5 * 60_000, 0).nextCloseMs).toBe(T0 + 2 * H4);
    expect(deployWindow(T0 + DAY - 1, 0).nextCloseMs).toBe(T0 + DAY);
    expect(deployWindow(T0 + DAY - 1, 0).state).toBe('closing');
  });
});
