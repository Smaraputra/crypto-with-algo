// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { signalFreshness, type EpisodeReading } from './episode';

describe('episode', () => {
  const barMs = 14_400_000;
  const currentBarT = 1_000 * barMs;
  const upper = 30;
  const lower = -30;
  const rearmUpper = 10;
  const rearmLower = -10;

  it('1. a short signal right after a signal bar is not fresh', () => {
    const k1BarT = currentBarT - 1 * barMs;
    const history: EpisodeReading[] = [{ barT: k1BarT, value: -35 }];

    const result = signalFreshness({
      side: 'short',
      barT: currentBarT,
      barMs,
      maxBars: 5,
      history,
      upper,
      lower,
      rearmUpper,
      rearmLower,
    });

    expect(result).toEqual({
      fresh: false,
      why: 'still_on',
      decidedAtBarT: k1BarT,
    });
  });

  it('2. a short signal after the reading went back inside the re-arm line is fresh', () => {
    const k1BarT = currentBarT - 1 * barMs;

    // The bar before is -10 (exactly on the line): fresh, why: 'rearmed'
    const resOnLine = signalFreshness({
      side: 'short',
      barT: currentBarT,
      barMs,
      maxBars: 5,
      history: [{ barT: k1BarT, value: -10 }],
      upper,
      lower,
      rearmUpper,
      rearmLower,
    });
    expect(resOnLine).toEqual({
      fresh: true,
      why: 'rearmed',
      decidedAtBarT: k1BarT,
    });

    // At -10.01: skipped, and with nothing else in the window no_rearm_in_window
    const resSkipped = signalFreshness({
      side: 'short',
      barT: currentBarT,
      barMs,
      maxBars: 5,
      history: [{ barT: k1BarT, value: -10.01 }],
      upper,
      lower,
      rearmUpper,
      rearmLower,
    });
    expect(resSkipped).toEqual({
      fresh: false,
      why: 'no_rearm_in_window',
      decidedAtBarT: null,
    });
  });

  it('3. bars between the two lines are skipped until a decisive one is found', () => {
    // Bars back: -20, -25, -15, then -40: not fresh (still_on, decided at the -40 bar)
    const history1: EpisodeReading[] = [
      { barT: currentBarT - 1 * barMs, value: -20 },
      { barT: currentBarT - 2 * barMs, value: -25 },
      { barT: currentBarT - 3 * barMs, value: -15 },
      { barT: currentBarT - 4 * barMs, value: -40 },
    ];
    const res1 = signalFreshness({
      side: 'short',
      barT: currentBarT,
      barMs,
      maxBars: 5,
      history: history1,
      upper,
      lower,
      rearmUpper,
      rearmLower,
    });
    expect(res1).toEqual({
      fresh: false,
      why: 'still_on',
      decidedAtBarT: currentBarT - 4 * barMs,
    });

    // Bars back: -20, -25, then -5: fresh, decided at the -5 bar
    const history2: EpisodeReading[] = [
      { barT: currentBarT - 1 * barMs, value: -20 },
      { barT: currentBarT - 2 * barMs, value: -25 },
      { barT: currentBarT - 3 * barMs, value: -5 },
    ];
    const res2 = signalFreshness({
      side: 'short',
      barT: currentBarT,
      barMs,
      maxBars: 5,
      history: history2,
      upper,
      lower,
      rearmUpper,
      rearmLower,
    });
    expect(res2).toEqual({
      fresh: true,
      why: 'rearmed',
      decidedAtBarT: currentBarT - 3 * barMs,
    });
  });

  it('4. a reading that crossed 0 re-arms a short whatever the percentile line says', () => {
    // A rising market: both lines of the short side sit ABOVE 0. A short signal still needs a
    // reading below 0, so a reading at or above 0 ends the episode although it is below the
    // re-arm line.
    const base = {
      side: 'short' as const,
      barT: currentBarT,
      barMs,
      maxBars: 5,
      upper: 60,
      lower: 2,
      rearmUpper: 40,
      rearmLower: 8,
    };
    const k1BarT = currentBarT - 1 * barMs;

    // +0.01 is below the re-arm line (8) and not below 0: the zero rule alone re-arms.
    expect(signalFreshness({ ...base, history: [{ barT: k1BarT, value: 0.01 }] })).toEqual({ fresh: true, why: 'rearmed', decidedAtBarT: k1BarT });
    // Exactly 0 re-arms too.
    expect(signalFreshness({ ...base, history: [{ barT: k1BarT, value: 0 }] })).toEqual({ fresh: true, why: 'rearmed', decidedAtBarT: k1BarT });
    // Just below 0 (and below the entry line 2) is still a short signal bar.
    expect(signalFreshness({ ...base, history: [{ barT: k1BarT, value: -0.01 }] })).toEqual({ fresh: false, why: 'still_on', decidedAtBarT: k1BarT });

    // The long side, mirrored, in a falling market: both lines sit BELOW 0.
    const long = { ...base, side: 'long' as const, upper: -2, lower: -60, rearmUpper: -8, rearmLower: -40 };
    expect(signalFreshness({ ...long, history: [{ barT: k1BarT, value: -0.01 }] })).toEqual({ fresh: true, why: 'rearmed', decidedAtBarT: k1BarT });
    expect(signalFreshness({ ...long, history: [{ barT: k1BarT, value: 0 }] })).toEqual({ fresh: true, why: 'rearmed', decidedAtBarT: k1BarT });
    expect(signalFreshness({ ...long, history: [{ barT: k1BarT, value: 0.01 }] })).toEqual({ fresh: false, why: 'still_on', decidedAtBarT: k1BarT });
  });

  it('5. a long signal is the mirror', () => {
    const k1BarT = currentBarT - 1 * barMs;

    // 35 before: still_on
    const res1 = signalFreshness({
      side: 'long',
      barT: currentBarT,
      barMs,
      maxBars: 5,
      history: [{ barT: k1BarT, value: 35 }],
      upper,
      lower,
      rearmUpper,
      rearmLower,
    });
    expect(res1).toEqual({
      fresh: false,
      why: 'still_on',
      decidedAtBarT: k1BarT,
    });

    // 10 before: fresh
    const res2 = signalFreshness({
      side: 'long',
      barT: currentBarT,
      barMs,
      maxBars: 5,
      history: [{ barT: k1BarT, value: 10 }],
      upper,
      lower,
      rearmUpper,
      rearmLower,
    });
    expect(res2).toEqual({
      fresh: true,
      why: 'rearmed',
      decidedAtBarT: k1BarT,
    });

    // 10.01 before: skipped
    const res3 = signalFreshness({
      side: 'long',
      barT: currentBarT,
      barMs,
      maxBars: 5,
      history: [{ barT: k1BarT, value: 10.01 }],
      upper,
      lower,
      rearmUpper,
      rearmLower,
    });
    expect(res3).toEqual({
      fresh: false,
      why: 'no_rearm_in_window',
      decidedAtBarT: null,
    });

    // -0.01 before: fresh
    const res4 = signalFreshness({
      side: 'long',
      barT: currentBarT,
      barMs,
      maxBars: 5,
      history: [{ barT: k1BarT, value: -0.01 }],
      upper,
      lower,
      rearmUpper,
      rearmLower,
    });
    expect(res4).toEqual({
      fresh: true,
      why: 'rearmed',
      decidedAtBarT: k1BarT,
    });

    // 0 before: fresh
    const res5 = signalFreshness({
      side: 'long',
      barT: currentBarT,
      barMs,
      maxBars: 5,
      history: [{ barT: k1BarT, value: 0 }],
      upper,
      lower,
      rearmUpper,
      rearmLower,
    });
    expect(res5).toEqual({
      fresh: true,
      why: 'rearmed',
      decidedAtBarT: k1BarT,
    });
  });

  it('6. a signal bar is never read as a re-arm bar', () => {
    // Short side with lower -30 and a strange rearmLower -30 (equal to lower)
    const k1BarT = currentBarT - 1 * barMs;

    // a bar at -31 is still_on
    const res1 = signalFreshness({
      side: 'short',
      barT: currentBarT,
      barMs,
      maxBars: 5,
      history: [{ barT: k1BarT, value: -31 }],
      upper,
      lower: -30,
      rearmUpper,
      rearmLower: -30,
    });
    expect(res1).toEqual({
      fresh: false,
      why: 'still_on',
      decidedAtBarT: k1BarT,
    });

    // a bar at -30 is fresh (it is not below lower, and it is at or above the re-arm line)
    const res2 = signalFreshness({
      side: 'short',
      barT: currentBarT,
      barMs,
      maxBars: 5,
      history: [{ barT: k1BarT, value: -30 }],
      upper,
      lower: -30,
      rearmUpper,
      rearmLower: -30,
    });
    expect(res2).toEqual({
      fresh: true,
      why: 'rearmed',
      decidedAtBarT: k1BarT,
    });
  });

  it('7. missing bars, bars that are not numbers and bars off the grid are skipped', () => {
    // A gap of two bars (k=1 and k=2 missing), a NaN row at k=3, and a row whose barT is off the grid
    const k4BarT = currentBarT - 4 * barMs;
    const history: EpisodeReading[] = [
      { barT: currentBarT - 3 * barMs, value: NaN },
      { barT: currentBarT - 2.5 * barMs, value: -40 },
      { barT: k4BarT, value: -35 },
    ];

    const result = signalFreshness({
      side: 'short',
      barT: currentBarT,
      barMs,
      maxBars: 5,
      history,
      upper,
      lower,
      rearmUpper,
      rearmLower,
    });

    expect(result).toEqual({
      fresh: false,
      why: 'still_on',
      decidedAtBarT: k4BarT,
    });
  });

  it('8. the first row of a bar wins when a bar is stored twice', () => {
    // Two rows for the bar before, -40 first and -5 second: still_on
    const k1BarT = currentBarT - 1 * barMs;
    const history: EpisodeReading[] = [
      { barT: k1BarT, value: -40 },
      { barT: k1BarT, value: -5 },
    ];

    const result = signalFreshness({
      side: 'short',
      barT: currentBarT,
      barMs,
      maxBars: 5,
      history,
      upper,
      lower,
      rearmUpper,
      rearmLower,
    });

    expect(result).toEqual({
      fresh: false,
      why: 'still_on',
      decidedAtBarT: k1BarT,
    });
  });

  it('9. the window is counted in bars and is exact', () => {
    // maxBars: 3 with a re-arm bar at k = 3: fresh
    const k3BarT = currentBarT - 3 * barMs;
    const res1 = signalFreshness({
      side: 'short',
      barT: currentBarT,
      barMs,
      maxBars: 3,
      history: [{ barT: k3BarT, value: -10 }],
      upper,
      lower,
      rearmUpper,
      rearmLower,
    });
    expect(res1).toEqual({
      fresh: true,
      why: 'rearmed',
      decidedAtBarT: k3BarT,
    });

    // The same bar at k = 4: no_rearm_in_window with decidedAtBarT: null
    const k4BarT = currentBarT - 4 * barMs;
    const res2 = signalFreshness({
      side: 'short',
      barT: currentBarT,
      barMs,
      maxBars: 3,
      history: [{ barT: k4BarT, value: -10 }],
      upper,
      lower,
      rearmUpper,
      rearmLower,
    });
    expect(res2).toEqual({
      fresh: false,
      why: 'no_rearm_in_window',
      decidedAtBarT: null,
    });
  });

  it('10. the order of the history does not matter', () => {
    const history: EpisodeReading[] = [
      { barT: currentBarT - 1 * barMs, value: -20 },
      { barT: currentBarT - 2 * barMs, value: -25 },
      { barT: currentBarT - 3 * barMs, value: -5 },
    ];
    const shuffled: EpisodeReading[] = [
      { barT: currentBarT - 3 * barMs, value: -5 },
      { barT: currentBarT - 1 * barMs, value: -20 },
      { barT: currentBarT - 2 * barMs, value: -25 },
    ];

    const res1 = signalFreshness({
      side: 'short',
      barT: currentBarT,
      barMs,
      maxBars: 5,
      history,
      upper,
      lower,
      rearmUpper,
      rearmLower,
    });

    const res2 = signalFreshness({
      side: 'short',
      barT: currentBarT,
      barMs,
      maxBars: 5,
      history: shuffled,
      upper,
      lower,
      rearmUpper,
      rearmLower,
    });

    expect(res1).toEqual(res2);
    expect(res1).toEqual({
      fresh: true,
      why: 'rearmed',
      decidedAtBarT: currentBarT - 3 * barMs,
    });
  });

  it('11. bad arguments throw', () => {
    const baseArgs = {
      side: 'short' as const,
      barT: currentBarT,
      barMs,
      maxBars: 5,
      history: [],
      upper: 30,
      lower: -30,
      rearmUpper: 10,
      rearmLower: -10,
    };

    // maxBars 0 and 1.5
    expect(() => signalFreshness({ ...baseArgs, maxBars: 0 })).toThrow(RangeError);
    expect(() => signalFreshness({ ...baseArgs, maxBars: 1.5 })).toThrow(RangeError);
    expect(() => signalFreshness({ ...baseArgs, maxBars: -1 })).toThrow(RangeError);

    // barMs 0
    expect(() => signalFreshness({ ...baseArgs, barMs: 0 })).toThrow(RangeError);
    expect(() => signalFreshness({ ...baseArgs, barMs: -14_400_000 })).toThrow(RangeError);

    // a NaN cutoff
    expect(() => signalFreshness({ ...baseArgs, upper: NaN })).toThrow(RangeError);
    expect(() => signalFreshness({ ...baseArgs, lower: NaN })).toThrow(RangeError);
    expect(() => signalFreshness({ ...baseArgs, rearmUpper: NaN })).toThrow(RangeError);
    expect(() => signalFreshness({ ...baseArgs, rearmLower: NaN })).toThrow(RangeError);
    expect(() => signalFreshness({ ...baseArgs, barT: NaN })).toThrow(RangeError);

    // rearmUpper above upper
    expect(() => signalFreshness({ ...baseArgs, upper: 30, rearmUpper: 31 })).toThrow(RangeError);

    // rearmLower below lower
    expect(() => signalFreshness({ ...baseArgs, lower: -30, rearmLower: -31 })).toThrow(RangeError);

    // a side that is not one of the two words
    expect(() => signalFreshness({ ...baseArgs, side: 'invalid' as unknown as 'short' })).toThrow(RangeError);
  });

  // ---- Added by the reviewer. ----

  it('12. reviewer: the signal bar itself is never read, also when the history holds it', () => {
    const k1 = currentBarT - barMs;
    const res = signalFreshness({
      side: 'short',
      barT: currentBarT,
      barMs,
      maxBars: 5,
      history: [
        { barT: currentBarT, value: -40 },
        { barT: k1, value: -5 },
      ],
      upper,
      lower,
      rearmUpper,
      rearmLower,
    });
    expect(res).toEqual({ fresh: true, why: 'rearmed', decidedAtBarT: k1 });
  });

  it('13. reviewer: a reading exactly ON an entry line is not a signal bar: it is skipped', () => {
    const k1 = currentBarT - barMs;
    const k2 = currentBarT - 2 * barMs;
    const base = { barT: currentBarT, barMs, maxBars: 5, upper, lower, rearmUpper, rearmLower };
    // Long: 30 is not above the line 30, and not at or below the re-arm line 10. The bar behind it decides.
    expect(signalFreshness({ ...base, side: 'long', history: [{ barT: k1, value: 30 }, { barT: k2, value: 5 }] })).toEqual({ fresh: true, why: 'rearmed', decidedAtBarT: k2 });
    // Short: -30 is not below the line -30.
    expect(signalFreshness({ ...base, side: 'short', history: [{ barT: k1, value: -30 }, { barT: k2, value: -5 }] })).toEqual({ fresh: true, why: 'rearmed', decidedAtBarT: k2 });
  });

  it('14. review: an earlier bar is judged on its OWN cutoffs when they are given, so a drifted line never re-opens an episode', () => {
    const k1 = currentBarT - barMs;
    const k2 = currentBarT - 2 * barMs;
    const base = { side: 'long' as const, barT: currentBarT, barMs, maxBars: 5, upper: 29.85, lower: -30, rearmUpper: 10, rearmLower: -10 };
    const history = [
      { barT: k1, value: 29.84 }, // a signal on its own bar (its line was 29.83), "between" on today's line 29.85
      { barT: k2, value: 5 }, // a re-arm bar behind it
    ];
    // On today's cutoffs alone the drifted bar is skipped and the episode looks new: the fault.
    expect(signalFreshness({ ...base, history })).toEqual({ fresh: true, why: 'rearmed', decidedAtBarT: k2 });
    // On its own cutoffs it is the signal that opened this episode.
    const own = (t: number) => (t === k1 ? { upper: 29.83, lower: -30, rearmUpper: 10, rearmLower: -10 } : { upper: 29.85, lower: -30, rearmUpper: 10, rearmLower: -10 });
    expect(signalFreshness({ ...base, history, cutoffsAt: own })).toEqual({ fresh: false, why: 'still_on', decidedAtBarT: k1 });
    // A bar whose own cutoffs cannot be ranked (too few readings) is skipped.
    expect(signalFreshness({ ...base, history, cutoffsAt: (t) => (t === k1 ? null : own(t)) })).toEqual({ fresh: true, why: 'rearmed', decidedAtBarT: k2 });
    // The re-arm line is its own too.
    const short = { ...base, side: 'short' as const, upper: 30, lower: -30 };
    const rearmOwn = (t: number) => ({ upper: 30, lower: -30, rearmUpper: 10, rearmLower: t === k1 ? -12 : -8 });
    expect(signalFreshness({ ...short, history: [{ barT: k1, value: -11 }, { barT: k2, value: -40 }], cutoffsAt: rearmOwn })).toEqual({ fresh: true, why: 'rearmed', decidedAtBarT: k1 });
  });
});
