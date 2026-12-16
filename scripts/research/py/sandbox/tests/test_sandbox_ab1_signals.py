"""Tests for sandbox.ab1_signals, AB1's signals. SANDBOX, exploration, no claim.

Every array is built here with `numpy.random.default_rng(seed)` (seeds 37,100 to 37,199 only) or by hand. No test reads
a pull, an export or any file. Expected numbers are worked by hand in the comment next to them. The two plain
reference implementations (`ref_flow_flags` and `ref_retest`) are written from the words of the study brief, as slow
loops, and share no code with the module.
"""

from __future__ import annotations

import math
from collections.abc import Iterable

import numpy as np
import pytest

from sandbox import ab1_profile, t1_cells, t1_signals
from sandbox.ab1_signals import (
    ENTRY_IDS,
    LOOKBACKS,
    M_REFERENCE,
    RETEST_WINDOW,
    CoinEvents,
    FlowFlags,
    SignalBars,
    _retest_setups,
    entry_states,
    events,
    flow_flags,
    retest_triggers,
)

HOUR = 3_600_000
T0 = 1_500_000_000_000
SEED0 = 37_100
NAN = float("nan")
H48 = float(np.exp(4.8))  # ln H = 4.8, so a bar from 1.0 to H48 has 48 buckets of width 0.1 in log price


def _rng(i: int) -> np.random.Generator:
    assert 0 <= i < 100
    return np.random.default_rng(SEED0 + i)


# 1. Builders


def _bars(
    rows: list[tuple[float, float, float]],
    *,
    unit: np.ndarray | None = None,
    volume: np.ndarray | None = None,
    taker: np.ndarray | None = None,
    usable: np.ndarray | None = None,
    step: int = HOUR,
) -> SignalBars:
    """Bars from rows of (high, low, close), a unit of 1.0 everywhere unless given."""
    arr = np.asarray(rows, dtype=np.float64)
    m = len(arr)
    return SignalBars(
        open_time=T0 + np.arange(m, dtype=np.int64) * step,
        high=arr[:, 0].copy(),
        low=arr[:, 1].copy(),
        close=arr[:, 2].copy(),
        unit=np.ones(m) if unit is None else unit,
        volume=volume,
        taker=taker,
        usable=usable,
    )


def _walk(rng: np.random.Generator, m: int, vol: float = 0.01) -> tuple[np.ndarray, ...]:
    """A random walk of bars: open, high, low, close. The open is the previous close, the range holds open and close."""
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, vol, m)))
    open_ = np.concatenate(([100.0], close[:-1]))
    high = np.maximum(open_, close) * np.exp(np.abs(rng.normal(0.0, vol / 2, m)))
    low = np.minimum(open_, close) * np.exp(-np.abs(rng.normal(0.0, vol / 2, m)))
    return open_, high, low, close


def _unit_with_holes(rng: np.random.Generator, high: np.ndarray, low: np.ndarray, close: np.ndarray) -> np.ndarray:
    unit = t1_signals.unit(high, low, close)
    unit[rng.random(len(unit)) < 0.03] = np.nan
    return unit


def _profile(rng: np.random.Generator, m: int, usable_share: float = 0.9) -> dict[str, np.ndarray]:
    volume = rng.uniform(1.0, 5.0, (m, ab1_profile.K))
    taker = volume * rng.uniform(0.0, 1.0, (m, ab1_profile.K))
    usable = rng.random(m) < usable_share
    volume[~usable] = np.nan
    taker[~usable] = np.nan
    return {"volume": volume, "taker": taker, "usable": usable}


def _market(i: int, coins: int = 6, m: int = 260) -> tuple[dict[str, SignalBars], dict[str, np.ndarray]]:
    """Random coins on one grid with profiles, and their opens."""
    rng = _rng(i)
    out: dict[str, SignalBars] = {}
    opens: dict[str, np.ndarray] = {}
    for c in range(coins):
        open_, high, low, close = _walk(rng, m)
        out[f"c{c}"] = SignalBars(
            open_time=T0 + np.arange(m, dtype=np.int64) * HOUR,
            high=high,
            low=low,
            close=close,
            unit=_unit_with_holes(rng, high, low, close),
            **_profile(rng, m),
        )
        opens[f"c{c}"] = open_
    return out, opens


def _cut(coin: SignalBars, k: int) -> SignalBars:
    return SignalBars(
        open_time=coin.open_time[:k],
        high=coin.high[:k],
        low=coin.low[:k],
        close=coin.close[:k],
        unit=coin.unit[:k],
        volume=None if coin.volume is None else coin.volume[:k],
        taker=None if coin.taker is None else coin.taker[:k],
        usable=None if coin.usable is None else coin.usable[:k],
    )


def _ev(
    m: int,
    up: Iterable[int] = (),
    down: Iterable[int] = (),
    s: dict[int, float] | None = None,
    r: dict[int, float] | None = None,
) -> CoinEvents:
    """CoinEvents of m bars with events at the given indices and measures at the given indices, NaN elsewhere."""
    u = np.zeros(m, dtype=bool)
    d = np.zeros(m, dtype=bool)
    u[list(up)] = True
    d[list(down)] = True
    s_arr = np.full(m, np.nan)
    r_arr = np.full(m, np.nan)
    for arr, given in ((s_arr, s), (r_arr, r)):
        for index, value in (given or {}).items():
            arr[index] = value
    nan = np.full(m, np.nan)
    return CoinEvents(up=u, down=d, level=nan.copy(), s=s_arr, r=r_arr, g=nan.copy())


def _random_events(
    rng: np.random.Generator, coins: int = 10
) -> tuple[dict[str, CoinEvents], dict[str, np.ndarray], int]:
    """Ten coins of events on a shared grid with gaps, discrete measures (many ties) and some undefined ones."""
    step = HOUR * int(rng.integers(1, 3))
    all_events: dict[str, CoinEvents] = {}
    times: dict[str, np.ndarray] = {}
    for c in range(coins):
        m = int(rng.integers(40, 80))
        slots = np.sort(rng.choice(150, size=m, replace=False))
        up = rng.random(m) < 0.25
        down = (rng.random(m) < 0.25) & ~up
        event = up | down
        s = np.where(event & (rng.random(m) > 0.1), rng.integers(0, 8, m) / 8.0, np.nan)
        r = np.where(event & (rng.random(m) > 0.2), rng.integers(0, 8, m) / 8.0, np.nan)
        nan = np.full(m, np.nan)
        all_events[f"c{c}"] = CoinEvents(up=up, down=down, level=nan.copy(), s=s, r=r, g=nan.copy())
        times[f"c{c}"] = T0 + slots.astype(np.int64) * HOUR
    return all_events, times, step


# 2. Plain reference implementations


def ref_events(high: np.ndarray, low: np.ndarray, close: np.ndarray, unit: np.ndarray, n: int) -> tuple[list, list]:
    """Failed pushes straight from the words: up when high > HH and close < HH, down when low < LL and close > LL, a
    bar that is both is no event, an event needs n bars before it and a finite unit."""
    m = len(close)
    up = [False] * m
    down = [False] * m
    for t in range(n, m):
        if not math.isfinite(float(unit[t])):
            continue
        hh = max(high[t - n : t].tolist())
        ll = min(low[t - n : t].tolist())
        is_up = high[t] > hh and close[t] < hh
        is_down = low[t] < ll and close[t] > ll
        up[t] = bool(is_up and not is_down)
        down[t] = bool(is_down and not is_up)
    return up, down


def ref_flow_flags(
    all_events: dict[str, CoinEvents], open_times: dict[str, np.ndarray], step_ms: int, measure: str
) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """For every event with the measure defined, a direct scan of all events of all coins with T_e + step <= T_t."""
    pool: list[tuple[int, float]] = []
    for name, ev in all_events.items():
        values = ev.r if measure == "abs" else ev.s
        for j in range(len(values)):
            if (ev.up[j] or ev.down[j]) and not math.isnan(float(values[j])):
                pool.append((int(open_times[name][j]), float(values[j])))
    out: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for name, ev in all_events.items():
        values = ev.r if measure == "abs" else ev.s
        m = len(values)
        holds = np.zeros(m, dtype=bool)
        n_ref = np.full(m, -1, dtype=np.int64)
        for j in range(m):
            if not ((ev.up[j] or ev.down[j]) and not math.isnan(float(values[j]))):
                continue
            t_now = int(open_times[name][j])
            value = float(values[j])
            refs = [x for (t_e, x) in pool if t_e + step_ms <= t_now]
            n_ref[j] = len(refs)
            if len(refs) >= 30:
                if measure == "abs":
                    below = sum(1 for x in refs if x < value)
                    holds[j] = 3 * below > 2 * len(refs)
                else:
                    above = sum(1 for x in refs if x > value)
                    holds[j] = 3 * above > 2 * len(refs)
        out[name] = (holds, n_ref)
    return out


def ref_retest(
    high: np.ndarray, low: np.ndarray, close: np.ndarray, unit: np.ndarray, n: int
) -> tuple[np.ndarray, np.ndarray]:
    """A bar-by-bar state machine straight from the study brief: a fresh break of don<n> (the condition holds at t and
    not at t - 1, both bars defined: n earlier bars and a finite unit) starts a setup unless one is still pending
    after bar t has been processed. A pending setup with level Lv and break bar s0 is advanced on every later bar: void
    at a close at or on the wrong side of Lv, trigger at a touch of Lv with a close back on the right side, spent
    after bar s0 + 12."""
    m = len(close)
    results: list[np.ndarray] = []
    for long_side in (True, False):
        trigger = [False] * m
        pending: tuple[float, int] | None = None
        prev_defined = False
        prev_cond = False
        for t in range(m):
            defined = t >= n and math.isfinite(float(unit[t]))
            cond = False
            level = 0.0
            if defined:
                if long_side:
                    level = max(high[t - n : t].tolist())
                    cond = bool(close[t] > level)
                else:
                    level = min(low[t - n : t].tolist())
                    cond = bool(close[t] < level)
            fresh = defined and prev_defined and cond and not prev_cond
            if pending is not None:
                lv, s0 = pending
                if long_side:
                    void = close[t] <= lv
                    touch = low[t] <= lv and close[t] > lv
                else:
                    void = close[t] >= lv
                    touch = high[t] >= lv and close[t] < lv
                if void:
                    pending = None
                elif touch:
                    trigger[t] = True
                    pending = None
                elif t == s0 + 12:
                    pending = None
            if fresh and pending is None:
                pending = (level, t)
            prev_defined, prev_cond = defined, cond
        results.append(np.asarray(trigger, dtype=bool))
    return results[0], results[1]


def ref_measures(
    vol: np.ndarray, tak: np.ndarray, low: float, high: float, level: float, side: str
) -> tuple[float, float, float]:
    """`(s, r, near_share)` of one event in pure Python floats, from the words of the study brief. The share of each of
    the 48 log-price buckets that lies on the beyond side of the level is computed bucket by bucket, and the rest of
    the bar is the plain subtraction `total - beyond` of sums this function takes itself, so it shares no code with
    the module. `near_share` is the rest's share of the bar's volume (the near-side volume, the quantity whose
    smallness makes the subtraction lose digits)."""
    ln_l, ln_h, ln_x = math.log(low), math.log(high), math.log(level)
    width = (ln_h - ln_l) / 48
    vb = 0.0
    bb = 0.0
    for j in range(48):
        lo_edge = ln_l + j * width
        hi_edge = ln_l + (j + 1) * width
        part = hi_edge - max(lo_edge, ln_x) if side == "up" else min(hi_edge, ln_x) - lo_edge
        share = max(part, 0.0) / width
        vb += float(vol[j]) * share
        bb += float(tak[j]) * share
    total_v = sum(float(v) for v in vol)
    total_b = sum(float(b) for b in tak)
    rest = total_v - vb
    s = vb / total_v
    if vb <= 0.0 or rest <= 0.0:
        return s, math.nan, rest / total_v
    if side == "up":
        ab, ar = bb / vb, (total_b - bb) / rest
    else:
        ab, ar = (vb - bb) / vb, ((total_v - total_b) - (vb - bb)) / rest
    return s, ab - ar, rest / total_v


# 3. Constants


def test_00_constants() -> None:
    assert LOOKBACKS == (20, 55)
    assert ENTRY_IDS == ("fp20", "fp55", "abs20", "abs55", "exh20", "exh55", "rt20", "rt55")
    assert M_REFERENCE == 30
    assert RETEST_WINDOW == 12


# 4. Failed pushes


# Rows of (high, low, close), n = 3. HH[t] is the highest high and LL[t] the lowest low of bars t-3 to t-1.
EVENT_ROWS = [
    (10.0, 8.0, 9.0),  # 0
    (11.0, 9.0, 10.0),  # 1
    (12.0, 9.0, 10.5),  # 2: against bars 0 and 1 alone (n = 2) HH = 11, high 12 > 11 and close 10.5 < 11, an up push
    (13.0, 10.0, 11.5),  # 3: HH = max(10, 11, 12) = 12, LL = min(8, 9, 9) = 8. high 13 > 12, close 11.5 < 12: UP
    (12.5, 8.5, 10.0),  # 4: HH = 13, LL = min(9, 9, 10) = 9. low 8.5 < 9, close 10 > 9, high 12.5 < 13: DOWN
    (14.0, 8.0, 11.0),  # 5: HH = 13, LL = min(9, 10, 8.5) = 8.5. high 14 > 13 and low 8 < 8.5, close inside both: BOTH
    (15.0, 9.0, 14.0),  # 6: HH = 14, LL = 8. high 15 > 14 but close 14 is not below 14: close at the level, no event
    (16.0, 9.0, 14.0),  # 7: HH = 15, up push (16 > 15, 14 < 15), but its unit is NaN: no event
    (16.5, 9.0, 15.0),  # 8: HH = max(14, 15, 16) = 16, LL = 8. high 16.5 > 16, close 15 < 16: UP
]


def _event_coin(rows: list[tuple[float, float, float]] = EVENT_ROWS, nan_bar: int | None = 7) -> SignalBars:
    unit = np.ones(len(rows))
    if nan_bar is not None:
        unit[nan_bar] = np.nan
    return _bars(rows, unit=unit)


def test_01_failed_pushes_by_hand() -> None:
    ev = events(_event_coin(), 3)
    assert np.flatnonzero(ev.up).tolist() == [3, 8]
    assert np.flatnonzero(ev.down).tolist() == [4]
    assert not ev.up[5] and not ev.down[5]  # both sides on one bar: no event
    assert not ev.up[6] and not ev.down[6]  # a close exactly at the level: no failed push
    assert not ev.up[2] and not ev.down[2]  # fewer than n bars before it
    assert not ev.up[7] and not ev.down[7]  # a NaN unit
    # The levels: HH at an up event, LL at a down event, NaN elsewhere.
    assert ev.level[3] == 12.0 and ev.level[4] == 9.0 and ev.level[8] == 16.0
    assert int(np.isnan(ev.level).sum()) == 9 - 3
    # No profile, so no flow measure anywhere.
    assert np.isnan(ev.s).all() and np.isnan(ev.r).all() and np.isnan(ev.g).all()


def test_01b_each_exclusion_is_the_only_reason() -> None:
    # Bar 7 is an up event once its unit is finite (HH = 15, high 16 > 15, close 14 < 15).
    ev = events(_event_coin(nan_bar=None), 3)
    assert ev.up[7] and ev.level[7] == 15.0
    # Bar 2 is an up event for n = 2 (HH = max(10, 11) = 11, high 12 > 11, close 10.5 < 11), and with n = 3 it is
    # before the first defined bar.
    assert events(_event_coin(), 2).up[2]
    assert not events(_event_coin(), 3).up[2]
    # Bar 6 with the close one tick below the level (14 to 13.999) is an up event: 15 > 14 and 13.999 < 14.
    rows = list(EVENT_ROWS)
    rows[6] = (15.0, 9.0, 13.999)
    assert events(_event_coin(rows), 3).up[6]


def test_02_levels_use_the_bars_before_t() -> None:
    # Raising high[3] alone to 100: HH[3] is still 12, bar 3 is still an up event at the level 12.
    rows = list(EVENT_ROWS)
    rows[3] = (100.0, 10.0, 11.5)
    ev = events(_event_coin(rows), 3)
    assert ev.up[3] and ev.level[3] == 12.0
    # Lowering low[4] alone to 0.1: LL[4] is still min(9, 9, 10) = 9, bar 4 is still a down event at the level 9.
    rows = list(EVENT_ROWS)
    rows[4] = (12.5, 0.1, 10.0)
    ev = events(_event_coin(rows), 3)
    assert ev.down[4] and ev.level[4] == 9.0


def test_02b_events_equal_a_plain_loop() -> None:
    for i in range(20):
        rng = _rng(i)
        n = (3, 5, 20)[i % 3]
        _, high, low, close = _walk(rng, 200)
        unit = _unit_with_holes(rng, high, low, close)
        ev = events(SignalBars(T0 + np.arange(200, dtype=np.int64) * HOUR, high, low, close, unit, None, None, None), n)
        up, down = ref_events(high, low, close, unit, n)
        assert ev.up.tolist() == up
        assert ev.down.tolist() == down


# 5. Flow measures


def _flow_coin(ln_x: float, vol_row: np.ndarray, tak_row: np.ndarray, usable: bool = True) -> SignalBars:
    """Four bars, n = 3. Bar 3 is an up failed push: high H48 (ln 4.8), low 1.0 (ln 0), close 3.0, against
    HH = max(X, 5, 5) = X with X = exp(ln_x) (11.0 or more, above the close 3). Its low 1.0 is above the lowest prior
    low 0.5, so it is no down event. The bar has the profile given, the earlier bars have no usable profile."""
    x = float(np.exp(ln_x))
    rows = [(x, 0.5, 4.0), (5.0, 0.5, 4.0), (5.0, 0.5, 4.0), (H48, 1.0, 3.0)]
    volume = np.full((4, ab1_profile.K), np.nan)
    taker = np.full((4, ab1_profile.K), np.nan)
    if usable:
        volume[3] = vol_row
        taker[3] = tak_row
    return _bars(rows, volume=volume, taker=taker, usable=np.array([False, False, False, usable]))


def _mirror_coin(coin: SignalBars) -> SignalBars:
    """The coin mirrored about the price 3 in log space: every price p becomes 9 / p (high and low swap), every
    profile is mirrored by `ab1_profile.mirror`. Event bar 3 becomes a down failed push."""
    rows = [
        (9.0 / low, 9.0 / high, 9.0 / close) for high, low, close in zip(coin.high, coin.low, coin.close, strict=True)
    ]
    volume = np.full_like(coin.volume, np.nan)
    taker = np.full_like(coin.taker, np.nan)
    for k in np.flatnonzero(coin.usable):
        volume[k], taker[k] = ab1_profile.mirror(coin.volume[k], coin.taker[k])
    return _bars(rows, volume=volume, taker=taker, usable=coin.usable.copy())


# The profile of the hand tests: volume 1 in each of the 24 buckets below ln 2.4 and 2 in each of the 24 above,
# taker-buy 0.25 in each of the lower 24 and 1.5 in each of the upper 24.
VOL_ROW = np.array([1.0] * 24 + [2.0] * 24)
TAK_ROW = np.array([0.25] * 24 + [1.5] * 24)


def test_03_flow_measures_by_hand_at_a_bucket_edge() -> None:
    # ln X = 2.4 is the edge between buckets 23 and 24 (w = 0.1).
    # V = 24 * 1 + 24 * 2 = 72. B = 24 * 0.25 + 24 * 1.5 = 6 + 36 = 42.
    # Beyond the level (buckets 24 to 47): Vb = 24 * 2 = 48, Bb = 24 * 1.5 = 36.
    # s = 48 / 72 = 2/3. ab = 36 / 48 = 0.75. ar = (42 - 36) / (72 - 48) = 6 / 24 = 0.25. r = 0.75 - 0.25 = 0.5.
    # g = (ln H - ln X) / (ln H - ln L) = (4.8 - 2.4) / (4.8 - 0) = 0.5.
    coin = _flow_coin(2.4, VOL_ROW, TAK_ROW)
    ev = events(coin, 3)
    assert np.flatnonzero(ev.up).tolist() == [3] and not ev.down.any()
    assert ev.s[3] == pytest.approx(2.0 / 3.0, rel=1e-12)
    assert ev.r[3] == pytest.approx(0.5, rel=1e-12)
    assert ev.g[3] == pytest.approx(0.5, rel=1e-12)
    assert np.isnan(ev.s[:3]).all() and np.isnan(ev.r[:3]).all() and np.isnan(ev.g[:3]).all()


def test_03b_flow_measures_by_hand_inside_a_bucket() -> None:
    # ln X = 2.45 is the middle of bucket 24 (edges 2.4 and 2.5), so half of bucket 24 and all of 25 to 47 are beyond.
    # Vb = 0.5 * 2 + 23 * 2 = 47. Bb = 0.5 * 1.5 + 23 * 1.5 = 0.75 + 34.5 = 35.25. V = 72, B = 42.
    # s = 47 / 72. ab = 35.25 / 47 = 0.75. ar = (42 - 35.25) / (72 - 47) = 6.75 / 25 = 0.27. r = 0.75 - 0.27 = 0.48.
    # g = (4.8 - 2.45) / 4.8 = 2.35 / 4.8.
    ev = events(_flow_coin(2.45, VOL_ROW, TAK_ROW), 3)
    assert ev.up[3]
    assert ev.s[3] == pytest.approx(47.0 / 72.0, rel=1e-12)
    assert ev.r[3] == pytest.approx(0.48, rel=1e-12)
    assert ev.g[3] == pytest.approx(2.35 / 4.8, rel=1e-12)


@pytest.mark.parametrize("ln_x", [2.4, 2.45])
def test_03c_the_mirrored_event_has_the_same_s_r_and_g(ln_x: float) -> None:
    coin = _flow_coin(ln_x, VOL_ROW, TAK_ROW)
    mirrored = _mirror_coin(coin)
    ev = events(coin, 3)
    mv = events(mirrored, 3)
    # In the mirror the event bar is a down failed push: its low 9 / H48 is below LL = 9 / X and its close 3 is above.
    assert np.flatnonzero(mv.down).tolist() == [3] and not mv.up.any()
    assert mv.level[3] == pytest.approx(9.0 / np.exp(ln_x), rel=1e-12)
    # The mirrored profile: volume reversed, taker-buy = volume - taker, reversed. The down event counts taker-sell
    # volume, which is the original taker array reversed, so ab, ar and r come out as the original's.
    # (ln X' - ln L') = (ln 9 - ln_x) - (ln 9 - 4.8) = 4.8 - ln_x, so s and g repeat the original, as does r.
    assert mv.s[3] == pytest.approx(ev.s[3], rel=1e-12)
    assert mv.r[3] == pytest.approx(ev.r[3], rel=1e-12)
    assert mv.g[3] == pytest.approx(ev.g[3], rel=1e-12)


def test_04_undefined_cases() -> None:
    zeros = np.zeros(ab1_profile.K)
    # A bar that is not flow-usable: the event stays an event, all three measures are NaN.
    ev = events(_flow_coin(2.45, VOL_ROW, TAK_ROW, usable=False), 3)
    assert ev.up[3] and np.isnan(ev.s[3]) and np.isnan(ev.r[3]) and np.isnan(ev.g[3])
    # V == 0: s and r are undefined. g needs no volume (CHOICE of the module): (4.8 - 2.45) / 4.8.
    ev = events(_flow_coin(2.45, zeros, zeros), 3)
    assert ev.up[3] and np.isnan(ev.s[3]) and np.isnan(ev.r[3])
    assert ev.g[3] == pytest.approx(2.35 / 4.8, rel=1e-12)
    # Vb == 0: volume 1 and taker 0.5 only in buckets 0 to 23, the level in the middle of bucket 24. V = 24, and no
    # volume is beyond the level (bucket 23 lies wholly below it, bucket 24 holds none): Vb = 0, s = 0 / 24 = 0, r NaN.
    low_only = np.array([1.0] * 24 + [0.0] * 24)
    ev = events(_flow_coin(2.45, low_only, low_only * 0.5), 3)
    assert ev.s[3] == 0.0 and np.isnan(ev.r[3]) and np.isfinite(ev.g[3])
    # V - Vb == 0: volume 1 and taker 0.5 only in buckets 25 to 47, all beyond the level at 2.45. V = 23 = Vb, so
    # s = 1 and V - Vb = 0, r NaN.
    high_only = np.array([0.0] * 25 + [1.0] * 23)
    ev = events(_flow_coin(2.45, high_only, high_only * 0.5), 3)
    assert ev.s[3] == 1.0 and np.isnan(ev.r[3]) and np.isfinite(ev.g[3])


def test_04c_all_volume_beyond_the_level_gives_s_one_and_no_r() -> None:
    # Volume 1 in buckets 25 to 47 only, the level in the middle of bucket 24 (ln X = 2.45): every bucket with volume
    # lies wholly above the level. V = 23, Vb = 23 (each share is exactly 1), so s = 1. The near side (below the level)
    # holds no volume and every share there is exactly 0, so Vr = 0 exactly and r is NaN, not noise over noise.
    high_only = np.array([0.0] * 25 + [1.0] * 23)
    coin = _flow_coin(2.45, high_only, high_only * 0.5)
    ev = events(coin, 3)
    assert ev.up[3]
    assert ev.s[3] == pytest.approx(1.0, rel=1e-12) and np.isnan(ev.r[3])
    # The down-side twin: the mirrored coin holds the volume in buckets 0 to 22, wholly below its level (position 23.5).
    mv = events(_mirror_coin(coin), 3)
    assert mv.down[3] and not mv.up.any()
    assert mv.s[3] == pytest.approx(1.0, rel=1e-12) and np.isnan(mv.r[3])


@pytest.mark.parametrize(
    ("beyond_share", "near_share", "expected"),
    [(1.0, 0.0, 1.0), (0.0, 1.0, -1.0)],
)
def test_04d_a_taker_share_of_one_beyond_and_zero_near_gives_r_of_plus_or_minus_one(
    beyond_share: float, near_share: float, expected: float
) -> None:
    # Volume 1 in every bucket except 24, the level in the middle of bucket 24. Beyond (buckets 25 to 47): Vb = 23 and
    # Bb = 23 * beyond_share. Near (buckets 0 to 23): Vr = 24 and Br = 24 * near_share. Up event: ab = beyond_share,
    # ar = near_share, r = beyond_share - near_share = +1 or -1 (every share is exactly 1 or 0, so this is exact up to
    # the last bit).
    vol = np.ones(ab1_profile.K)
    vol[24] = 0.0
    tak = np.zeros(ab1_profile.K)
    tak[25:] = beyond_share
    tak[:24] = near_share
    coin = _flow_coin(2.45, vol, tak)
    assert events(coin, 3).r[3] == pytest.approx(expected, abs=1e-12)
    # The mirrored profile (taker-buy = volume - taker, reversed) is a down event that counts taker-sell volume: the
    # taker-sell volume of the mirrored bar is the original taker array reversed, so ab and ar, and r, repeat.
    mv = events(_mirror_coin(coin), 3)
    assert mv.down[3]
    assert mv.r[3] == pytest.approx(expected, abs=1e-12)


def test_04e_measures_stay_in_range_and_equal_a_plain_reference() -> None:
    # Random profiles with 0 <= taker <= volume in every bucket (`_profile`). Pooled over 12 markets of six coins, at
    # least 200 usable events on each side. Every defined r lies in [-1, 1], every s in [0, 1], every g strictly in
    # (0, 1). Where the near side holds at least 1% of the bar's volume, s and r equal the plain reference (which takes
    # the rest by subtraction) within 1e-9.
    counts = {"up": 0, "down": 0}
    compared = 0
    for i in range(12):
        market, _ = _market(i)
        for coin in market.values():
            ev = events(coin, 20)
            for side, mask in (("up", ev.up), ("down", ev.down)):
                for t in np.flatnonzero(mask & coin.usable).tolist():
                    counts[side] += 1
                    s, r, g = float(ev.s[t]), float(ev.r[t]), float(ev.g[t])
                    assert 0.0 < g < 1.0
                    assert 0.0 <= s <= 1.0 + 1e-12
                    if not math.isnan(r):
                        assert -1.0 - 1e-12 <= r <= 1.0 + 1e-12
                    ref_s, ref_r, near = ref_measures(
                        coin.volume[t], coin.taker[t], float(coin.low[t]), float(coin.high[t]), float(ev.level[t]), side
                    )
                    if near >= 0.01:
                        compared += 1
                        assert s == pytest.approx(ref_s, abs=1e-9)
                        assert r == pytest.approx(ref_r, abs=1e-9)
    assert counts["up"] >= 200 and counts["down"] >= 200
    assert compared >= 200


def test_04b_a_down_event_with_no_profile_given_has_no_measure() -> None:
    # A coin without a profile gives NaN measures on every event, up or down.
    ev = events(_event_coin(), 3)
    assert ev.down[4] and np.isnan(ev.s[4]) and np.isnan(ev.r[4]) and np.isnan(ev.g[4])


# 6. The reference set and the flow condition


@pytest.mark.parametrize("measure", ["abs", "exh"])
def test_05_flow_flags_equal_the_reference(measure: str) -> None:
    for i in range(50):
        all_events, times, step = _random_events(_rng(i))
        got = flow_flags(all_events, times, step, measure)
        want = ref_flow_flags(all_events, times, step, measure)
        assert set(got) == set(want)
        for name in want:
            assert isinstance(got[name], FlowFlags)
            np.testing.assert_array_equal(got[name].holds, want[name][0])
            np.testing.assert_array_equal(got[name].n_ref, want[name][1])
    # Not vacuous: the first case has reference sets of 30 or more values, and some flags hold.
    all_events, times, step = _random_events(_rng(0))
    flags = flow_flags(all_events, times, step, measure)
    assert max(int(f.n_ref.max()) for f in flags.values()) >= M_REFERENCE
    assert any(f.holds.any() for f in flags.values())


def test_06_the_cut_off_in_open_time() -> None:
    t_t = T0 + 100 * HOUR
    # A: the event under test at T_t. B: one step earlier. C: another coin at T_t. D: two steps earlier (a gap).
    # E: one step later.
    times = {
        "A": np.array([t_t]),
        "B": np.array([t_t - HOUR]),
        "C": np.array([t_t]),
        "D": np.array([t_t - 2 * HOUR]),
        "E": np.array([t_t + HOUR]),
    }
    all_events = {name: _ev(1, up=[0], s={0: 0.5}, r={0: 0.5}) for name in times}
    for measure in ("abs", "exh"):
        flags = flow_flags(all_events, times, HOUR, measure)
        # An event counts when T_e + step <= T_t:
        # A at T_t: B (T_t - 1h + 1h = T_t, in), D (in), C (T_t + 1h > T_t, out), E (out): 2.
        assert flags["A"].n_ref.tolist() == [2]
        # C at T_t: the same as A: 2.
        assert flags["C"].n_ref.tolist() == [2]
        # B at T_t - 1h: only D (T_t - 2h + 1h = T_t - 1h, in): 1.
        assert flags["B"].n_ref.tolist() == [1]
        # D at T_t - 2h: none: 0.
        assert flags["D"].n_ref.tolist() == [0]
        # E at T_t + 1h: A, B, C and D (A and C at T_t: T_t + 1h <= T_t + 1h, in): 4.
        assert flags["E"].n_ref.tolist() == [4]
        assert not any(f.holds.any() for f in flags.values())


def _ref_and_query(measure: str, ref_values: list[float], query_value: float) -> dict[str, FlowFlags]:
    """A coin R with one up event on each of len(ref_values) consecutive bars and a coin Q with one event one bar after
    them, so that every event of R is in the reference set of Q's event (T_e + 1h <= T_t). The flags of both coins."""
    k = len(ref_values)
    field = "r" if measure == "abs" else "s"
    ref = _ev(k, up=range(k), **{field: dict(enumerate(ref_values))})
    query = _ev(1, up=[0], **{field: {0: query_value}})
    times = {"R": T0 + np.arange(k, dtype=np.int64) * HOUR, "Q": np.array([T0 + k * HOUR], dtype=np.int64)}
    return flow_flags({"R": ref, "Q": query}, times, HOUR, measure)


@pytest.mark.parametrize("measure", ["abs", "exh"])
@pytest.mark.parametrize("count", [29, 30])
def test_07_thirty_reference_values_are_needed(measure: str, count: int) -> None:
    # Every reference value is strictly beyond the query's in the favourable direction (abs: the reference r is below
    # the query's 1.0, exh: the reference s is above the query's 0.0), so the rank is the best possible.
    ref_values = [0.0] * count if measure == "abs" else [1.0] * count
    query = 1.0 if measure == "abs" else 0.0
    flags = _ref_and_query(measure, ref_values, query)
    assert flags["Q"].n_ref.tolist() == [count]
    # 29: 3 * 29 = 87 > 58 would hold, but n_ref < 30 gives no flag. 30: 3 * 30 = 90 > 60 holds.
    assert bool(flags["Q"].holds[0]) is (count >= 30)
    # No reference event itself reaches 30 values, so none is flagged.
    assert not flags["R"].holds.any()


@pytest.mark.parametrize("measure", ["abs", "exh"])
@pytest.mark.parametrize(
    ("n_better", "n_equal", "expected"),
    [
        (20, 0, False),  # 3 * 20 = 60 is not above 2 * 30 = 60
        (21, 0, True),  # 3 * 21 = 63 > 60
        (20, 10, False),  # ties are neither below nor above: still 20
        (21, 9, True),  # 63 > 60 with nine ties
        (19, 11, False),  # 57 > 60 is false, and counting ties as better would give 30
        (0, 30, False),  # all equal: no value is below
        (30, 0, True),  # 90 > 60
    ],
)
def test_08_the_thirds_by_hand(measure: str, n_better: int, n_equal: int, expected: bool) -> None:
    # The query's value is 1.0. For "abs" a reference value is better when strictly below it (0.5), for "exh" when
    # strictly above it (1.5). The rest are worse (abs: 1.5, exh: 0.5), the ties are 1.0.
    better, worse = (0.5, 1.5) if measure == "abs" else (1.5, 0.5)
    ref_values = [better] * n_better + [1.0] * n_equal + [worse] * (30 - n_better - n_equal)
    flags = _ref_and_query(measure, ref_values, 1.0)
    assert flags["Q"].n_ref.tolist() == [30]
    assert bool(flags["Q"].holds[0]) is expected


def test_09_the_order_of_the_coins_does_not_matter() -> None:
    for i in range(20):
        rng = _rng(i)
        all_events, times, step = _random_events(rng)
        order = [str(x) for x in rng.permutation(list(all_events))]
        shuffled_events = {name: all_events[name] for name in order}
        shuffled_times = {name: times[name] for name in order}
        for measure in ("abs", "exh"):
            a = flow_flags(all_events, times, step, measure)
            b = flow_flags(shuffled_events, shuffled_times, step, measure)
            for name in all_events:
                np.testing.assert_array_equal(a[name].holds, b[name].holds)
                np.testing.assert_array_equal(a[name].n_ref, b[name].n_ref)


# 7. Point in time


def _truncate(ev: CoinEvents, k: int) -> CoinEvents:
    return CoinEvents(ev.up[:k], ev.down[:k], ev.level[:k], ev.s[:k], ev.r[:k], ev.g[:k])


def test_10_flags_at_early_bars_do_not_depend_on_later_bars_of_any_coin() -> None:
    for i in range(30):
        rng = _rng(i)
        all_events, times, step = _random_events(rng)
        cut = T0 + int(rng.integers(20, 120)) * HOUR
        keep = {name: int(np.searchsorted(times[name], cut, side="left")) for name in times}
        only = str(rng.choice(list(times)))
        for measure in ("abs", "exh"):
            full = flow_flags(all_events, times, step, measure)
            # Everything after the cut removed from every coin, then from one coin only.
            for removed in (list(times), [only]):
                part_events = {
                    name: _truncate(all_events[name], keep[name]) if name in removed else all_events[name]
                    for name in times
                }
                part_times = {name: times[name][: keep[name]] if name in removed else times[name] for name in times}
                part = flow_flags(part_events, part_times, step, measure)
                for name in times:
                    k = keep[name]
                    np.testing.assert_array_equal(part[name].holds[:k], full[name].holds[:k])
                    np.testing.assert_array_equal(part[name].n_ref[:k], full[name].n_ref[:k])


def _same(a: np.ndarray, b: np.ndarray) -> None:
    np.testing.assert_array_equal(a, b)  # NaN equals NaN here


def test_10b_events_retest_and_states_at_early_bars_do_not_depend_on_later_bars() -> None:
    for i in range(20):
        rng = _rng(i)
        m0 = int(rng.integers(100, 200))
        market, _ = _market(i, coins=6, m=240)
        for coin in market.values():
            full = events(coin, 20)
            part = events(_cut(coin, m0), 20)
            for field in ("up", "down", "level"):
                _same(getattr(part, field), getattr(full, field)[:m0])
            for field in ("s", "r", "g"):
                np.testing.assert_allclose(getattr(part, field), getattr(full, field)[:m0], rtol=1e-12, equal_nan=True)
            fl, fs = retest_triggers(coin, 20)
            pl, ps = retest_triggers(_cut(coin, m0), 20)
            # The retest looks up to 12 bars ahead, so compare the bars more than 12 bars before the cut.
            safe = m0 - RETEST_WINDOW - 1
            _same(pl[:safe], fl[:safe])
            _same(ps[:safe], fs[:safe])
        cut_market = {name: _cut(coin, m0) for name, coin in market.items()}
        for entry_id in ("fp20", "abs20", "exh20", "rt20"):
            full_states = entry_states(entry_id, market, HOUR)
            part_states = entry_states(entry_id, cut_market, HOUR)
            span = m0 - RETEST_WINDOW - 1 if entry_id == "rt20" else m0
            for name in market:
                _same(part_states[name].long[:span], full_states[name].long[:span])
                _same(part_states[name].short[:span], full_states[name].short[:span])


# 8. The retest


def test_11_retest_equals_the_reference_on_random_walks() -> None:
    totals = {20: 0, 55: 0}
    for i in range(100):
        rng = _rng(i)
        _, high, low, close = _walk(rng, 400)
        unit = _unit_with_holes(rng, high, low, close)
        coin = SignalBars(T0 + np.arange(400, dtype=np.int64) * HOUR, high, low, close, unit, None, None, None)
        for n in LOOKBACKS:
            long, short = retest_triggers(coin, n)
            ref_long, ref_short = ref_retest(high, low, close, unit, n)
            np.testing.assert_array_equal(long, ref_long)
            np.testing.assert_array_equal(short, ref_short)
            totals[n] += int(long.sum() + short.sum())
    # Not vacuous: random walks retest their breaks.
    assert totals[20] > 0 and totals[55] > 0


# Rows of (high, low, close), n = 3 (don3). Four flat bars first: bars 0 to 3 have high 10, low 8, close 9, so
# HH[3] = HH[4] = 10 and a fresh break needs t >= 4 (both bar t - 1 and bar t defined).
WARM = [(10.0, 8.0, 9.0)] * 4
BREAK = (11.5, 9.0, 11.0)  # bar 4: close 11 > HH[4] = 10 and bar 3 was not a break (9 < 10): a fresh break, Lv = 10
INSIDE = (11.4, 10.5, 11.0)  # touches nothing: low 10.5 > 10, close 11 > 10


def _triggers(rows: list[tuple[float, float, float]], n: int = 3) -> tuple[list[int], list[int]]:
    long, short = retest_triggers(_bars(rows), n)
    return np.flatnonzero(long).tolist(), np.flatnonzero(short).tolist()


def _mirrored(rows: list[tuple[float, float, float]]) -> list[tuple[float, float, float]]:
    """Every price p to 100 / p: the highs and lows swap, a long setup becomes the short setup."""
    return [(100.0 / low, 100.0 / high, 100.0 / close) for high, low, close in rows]


def _case_a() -> list[tuple[float, float, float]]:
    # Bar 4 breaks (Lv = 10). Bar 5: HH = max(10, 10, 11.5) = 11.5, close 11 no break, low 10.5 > 10 no touch, close
    # 11 > 10 no void. Bar 6: low 10 <= 10 and close 10.8 > 10: the trigger, at the first bar that touches and closes
    # back.
    return [*WARM, BREAK, (11.2, 10.5, 11.0), (11.0, 10.0, 10.8)]


def _case_b() -> list[tuple[float, float, float]]:
    # Bar 5 closes at 9.8 <= 10: the setup is void. Bar 6 touches (low 9.9 <= 10) and closes at 10.3 > 10, too late.
    return [*WARM, BREAK, (10.5, 9.5, 9.8), (10.5, 9.9, 10.3)]


def _case_c(touch_bar: int) -> list[tuple[float, float, float]]:
    # Bars 5 to 16 (twelve bars, s0 + 1 to s0 + 12) touch nothing (INSIDE). The one touching bar (low 10 <= 10, close
    # 10.8 > 10) is at index `touch_bar`: 16 replaces the last bar of the window, 17 is appended and is the 13th bar
    # after the break.
    rows = [*WARM, BREAK, *[INSIDE] * 12]
    touch = (11.4, 10.0, 10.8)
    if touch_bar < len(rows):
        rows[touch_bar] = touch
    else:
        rows.append(touch)
    return rows


def _case_d() -> list[tuple[float, float, float]]:
    return [
        *WARM,
        BREAK,  # 4: break, Lv = 10, window 5 to 16
        (11.2, 10.6, 11.0),  # 5: HH = 11.5, no break; low 10.6 > 10
        (
            13.0,
            11.0,
            12.5,
        ),  # 6: HH = max(10, 11.5, 11.2) = 11.5, close 12.5 > 11.5, bar 5 was not: a FRESH break, ignored
        (
            12.4,
            11.4,
            12.2,
        ),  # 7: HH = 13, no break. A setup started at 6 (Lv 11.5) would trigger here (11.4 <= 11.5, 12.2 > 11.5)
        (11.5, 10.0, 10.9),  # 8: HH = 13. low 10 <= 10 and close 10.9 > 10: the trigger of the setup of bar 4
    ]


def _case_e() -> list[tuple[float, float, float]]:
    return [
        *WARM,
        BREAK,  # 4: break, Lv = 10
        (10.5, 10.2, 10.4),  # 5: no break, no touch (10.2 > 10), no void
        (10.5, 10.2, 10.4),  # 6
        (10.5, 10.2, 10.4),  # 7
        (
            11.8,
            10.0,
            11.6,
        ),  # 8: HH = 10.5, close 11.6 > 10.5 and bar 7 was not: fresh. Also low 10 <= 10: TRIGGER, end bar
        (
            11.7,
            10.3,
            11.2,
        ),  # 9: the setup that the break at 8 started (Lv = HH[8] = 10.5): low 10.3 <= 10.5, close 11.2 > 10.5
    ]


def test_12a_trigger_on_the_first_bar_that_touches_and_closes_back() -> None:
    assert _triggers(_case_a()) == ([6], [])


def test_12b_a_void_before_the_touch_gives_no_trigger() -> None:
    assert _triggers(_case_b()) == ([], [])


def test_12c_no_touch_in_twelve_bars_gives_no_trigger_and_a_touch_on_bar_thirteen_gives_none() -> None:
    # The window of the break at bar 4 is bars 5 to 16. Bar 17 is the 13th bar after the break.
    assert _triggers(_case_c(17)) == ([], [])
    assert len(_case_c(17)) == 18
    # A touch on bar 16 (the 12th bar after the break) is inside the window.
    assert _triggers(_case_c(16)) == ([16], [])
    # A window cut by the end of the series (the series ends at bar 8) gives no trigger and no error.
    assert _triggers(_case_c(16)[:9]) == ([], [])


def test_12d_a_fresh_break_inside_the_window_is_ignored() -> None:
    # Fresh breaks of don3 are bars 4 and 6, but the setup of 4 is still pending at 6. If a setup started at 6, it
    # would trigger at bar 7 (and the setup of 4 would be replaced or doubled). The expected trigger is bar 8 only.
    assert _triggers(_case_d()) == ([8], [])


def test_12e_a_fresh_break_on_the_end_bar_starts_a_new_setup() -> None:
    # Bar 8 is both the trigger bar of the setup of bar 4 (its end bar) and a fresh break: a new setup with the level
    # 10.5 whose window starts at bar 9, where it triggers.
    assert _triggers(_case_e()) == ([8, 9], [])


@pytest.mark.parametrize(
    "rows",
    [_case_a(), _case_b(), _case_c(17), _case_c(16), _case_d(), _case_e()],
    ids=["a", "b", "c17", "c16", "d", "e"],
)
def test_12f_the_short_side_is_the_exact_mirror(rows: list[tuple[float, float, float]]) -> None:
    long, short = _triggers(rows)
    mirrored_long, mirrored_short = _triggers(_mirrored(rows))
    assert mirrored_long == []
    assert mirrored_short == long
    assert short == []


def test_13_the_break_set_is_t1s() -> None:
    def fresh_breaks(rows: list[tuple[float, float, float]]) -> tuple[list[int], list[int]]:
        coin = _bars(rows)
        state = t1_signals.with_unit(t1_signals.entry_state("don3", coin.high, coin.low, coin.close), coin.unit)
        fl, fs = t1_signals.fresh(state)
        return np.flatnonzero(fl).tolist(), np.flatnonzero(fs).tolist()

    def starts(rows: list[tuple[float, float, float]]) -> tuple[list[int], list[int]]:
        sl, ss, _, _ = _retest_setups(_bars(rows), 3)
        return sl.tolist(), ss.tolist()

    # No overlap: a setup starts at every fresh break.
    assert fresh_breaks(_case_a()) == ([4], []) and starts(_case_a()) == ([4], [])
    # Overlap: bar 6 is a fresh break inside the window of bar 4, so the starts are a strict subset.
    assert fresh_breaks(_case_d()) == ([4, 6], []) and starts(_case_d()) == ([4], [])
    # A fresh break on the end bar of a setup is a start.
    assert fresh_breaks(_case_e()) == ([4, 8], []) and starts(_case_e()) == ([4, 8], [])
    # Two isolated breaks, the second at bar 17 after the first window (bars 5 to 16) with no touch.
    rows = [*WARM, BREAK, *[INSIDE] * 12, (12.5, 11.0, 12.0)]
    assert fresh_breaks(rows) == ([4, 17], []) and starts(rows) == ([4, 17], [])
    # The same on the short side.
    assert fresh_breaks(_mirrored(rows)) == ([], [4, 17]) and starts(_mirrored(rows)) == ([], [4, 17])


def test_13b_every_fresh_break_not_taken_lies_inside_an_earlier_window() -> None:
    for i in range(30):
        rng = _rng(i)
        _, high, low, close = _walk(rng, 400)
        unit = _unit_with_holes(rng, high, low, close)
        coin = SignalBars(T0 + np.arange(400, dtype=np.int64) * HOUR, high, low, close, unit, None, None, None)
        for n in LOOKBACKS:
            state = t1_signals.with_unit(t1_signals.entry_state(f"don{n}", high, low, close), unit)
            fresh_long, fresh_short = t1_signals.fresh(state)
            starts_long, starts_short, _, _ = _retest_setups(coin, n)
            for fresh, starts in ((fresh_long, starts_long), (fresh_short, starts_short)):
                breaks = np.flatnonzero(fresh).tolist()
                taken = set(starts.tolist())
                assert taken <= set(breaks)
                if breaks:
                    assert breaks[0] in taken
                for b in breaks:
                    if b not in taken:
                        # A setup ends at most at s0 + 12, so a break at s0 + 12 or later is never ignored.
                        earlier = max(s for s in taken if s < b)
                        assert b - earlier <= RETEST_WINDOW - 1


# 9. The entry states


def test_14_every_entry_has_the_contract_of_the_engine() -> None:
    market, _ = _market(0)
    fp_states = entry_states("fp20", market, HOUR)
    nonzero = {}
    for entry_id in ENTRY_IDS:
        states = entry_states(entry_id, market, HOUR)
        assert list(states) == list(market)
        for name, state in states.items():
            coin = market[name]
            assert isinstance(state, t1_signals.EntryState)
            assert not state.exit_long.any() and not state.exit_short.any()
            assert not (state.long & state.short).any()
            bad_unit = ~np.isfinite(coin.unit)
            assert not state.long[bad_unit].any() and not state.short[bad_unit].any()
            assert not state.defined[bad_unit].any()
            assert state.long.dtype == bool and state.short.dtype == bool
            if entry_id.startswith(("abs", "exh")):
                n = int(entry_id[3:])
                fp = entry_states(f"fp{n}", market, HOUR)[name]
                assert not (state.long & ~fp.long).any() and not (state.short & ~fp.short).any()
        nonzero[entry_id] = sum(int(s.long.sum() + s.short.sum()) for s in states.values())
    # fp: long is the down events and short the up events, exactly.
    for name, state in fp_states.items():
        ev = events(market[name], 20)
        np.testing.assert_array_equal(state.long, ev.down)
        np.testing.assert_array_equal(state.short, ev.up)
    # Not vacuous: failed pushes, flagged ones and retests exist on random walks, and the flags remove some events.
    assert nonzero["fp20"] > 0 and nonzero["abs20"] > 0 and nonzero["exh20"] > 0
    assert nonzero["abs20"] < nonzero["fp20"] and nonzero["exh20"] < nonzero["fp20"]


def test_14b_the_tie_rule_removes_a_bar_with_both_triggers() -> None:
    # n = 3, Lv of the long setup 10, Lv of the short setup 11 (a bar can close between them).
    # 4: (11.5, 9, 11): HH = 10, a fresh long break, Lv = 10, window bars 5 to 16.
    # 5, 6, 7: the price runs up with lows above 10 (11, 17, 18.6) and closes above 10: nothing happens to the setup.
    #    (Bar 5 and 6 are closes above HH too, but the long condition was already true at bar 4, so no fresh break.)
    # 8: (19.5, 10.2, 10.5): LL = min(11, 17, 18.6) = 11, close 10.5 < 11 and bar 7 (18.9 against LL = 9) was not: a
    #    fresh short break, Lv = 11, window from bar 9. For the long setup: low 10.2 > 10, close 10.5 > 10: pending.
    # 9: (12, 9.5, 10.5): long: low 9.5 <= 10 and close 10.5 > 10, a trigger. Short: high 12 >= 11 and close 10.5 < 11,
    #    a trigger too. Both on one bar: neither stays.
    rows = [
        *WARM,
        BREAK,
        (19.0, 11.0, 18.0),
        (20.0, 17.0, 19.5),
        (19.8, 18.6, 18.9),
        (19.5, 10.2, 10.5),
        (12.0, 9.5, 10.5),
    ]
    assert _triggers(rows) == ([9], [9])
    state = entry_states("rt3", {"a": _bars(rows)}, HOUR)["a"]
    assert not state.long.any() and not state.short.any()


def test_15_the_states_run_through_the_engine_and_consecutive_events_are_both_triggers() -> None:
    market, opens = _market(1)
    rule = t1_cells.exit_rule("t10")
    for entry_id in ENTRY_IDS:
        states = entry_states(entry_id, market, HOUR)
        coin = market["c0"]
        state = states["c0"]
        result = t1_cells.run_cell(
            opens["c0"],
            coin.high,
            coin.low,
            coin.close,
            coin.unit,
            state,
            state.long,
            state.short,
            rule,
            0,
            0.0005,
            flip=False,
        )
        assert result.held.shape == coin.close.shape
    # Two failed pushes on consecutive bars (n = 3): bar 3 has HH = 12, high 13, close 11.5; bar 4 has HH = 13,
    # high 13.5, close 12. Both are up events, so both are short triggers, and `fresh` would have dropped the second.
    rows = [
        (10.0, 8.0, 9.0),
        (11.0, 9.0, 10.0),
        (12.0, 9.0, 10.5),
        (13.0, 10.0, 11.5),
        (13.5, 10.5, 12.0),
        (12.5, 11.0, 11.8),
        (12.5, 11.0, 11.8),
        (12.5, 11.0, 11.8),
        (12.5, 11.0, 11.8),
    ]
    coin = _bars(rows)
    state = entry_states("fp3", {"a": coin}, HOUR)["a"]
    assert np.flatnonzero(state.short).tolist() == [3, 4]
    assert not state.long.any()
    assert not t1_signals.fresh(state)[1][4]  # fresh drops the second one: it is not applied
    closes = np.array([r[2] for r in rows])
    result = t1_cells.run_cell(
        closes, coin.high, coin.low, closes, coin.unit, state, state.long, state.short, rule, 0, 0.0005, flip=False
    )
    # The first trigger is bar 3, a short, filled at the open of bar 4.
    assert bool(result.held[4]) and int(result.side[4]) == -1


# 10. Input errors


def _good_coin(m: int = 30) -> SignalBars:
    _, high, low, close = _walk(_rng(0), m)
    return SignalBars(T0 + np.arange(m, dtype=np.int64) * HOUR, high, low, close, np.ones(m), **_profile(_rng(1), m))


def test_16_input_errors() -> None:
    good = _good_coin()
    # Unknown entry ids: the message does not quote the id.
    for bad in ("xx20", "fp", "fp0", "fp20x", "FP20", "abs-20", ""):
        with pytest.raises(ValueError) as info:
            entry_states(bad, {"a": good}, HOUR)
        assert bad == "" or bad not in str(info.value)
    with pytest.raises(ValueError):
        entry_states(20, {"a": good}, HOUR)  # type: ignore[arg-type]
    # A missing profile for abs and exh, and none needed for fp and rt.
    bare = SignalBars(good.open_time, good.high, good.low, good.close, good.unit, None, None, None)
    for entry_id in ("abs20", "exh20"):
        with pytest.raises(ValueError):
            entry_states(entry_id, {"a": good, "b": bare}, HOUR)
    for entry_id in ("fp20", "rt20"):
        assert set(entry_states(entry_id, {"b": bare}, HOUR)) == {"b"}
    # A profile given in part.
    with pytest.raises(ValueError):
        events(SignalBars(good.open_time, good.high, good.low, good.close, good.unit, good.volume, None, None), 3)
    # Mismatched lengths.
    short = good.high[:-1]
    with pytest.raises(ValueError):
        events(SignalBars(good.open_time, short, good.low, good.close, good.unit, None, None, None), 3)
    with pytest.raises(ValueError):
        retest_triggers(
            SignalBars(good.open_time, good.high, good.low, good.close, good.unit[:-1], None, None, None), 3
        )
    with pytest.raises(ValueError):
        entry_states(
            "fp20",
            {"a": SignalBars(good.open_time[:-1], good.high, good.low, good.close, good.unit, None, None, None)},
            HOUR,
        )
    # A profile of the wrong shape or dtype.
    with pytest.raises(ValueError):
        events(
            SignalBars(
                good.open_time, good.high, good.low, good.close, good.unit, good.volume[:, :47], good.taker, good.usable
            ),
            3,
        )
    with pytest.raises(ValueError):
        events(
            SignalBars(
                good.open_time,
                good.high,
                good.low,
                good.close,
                good.unit,
                good.volume,
                good.taker,
                good.usable.astype(np.int64),
            ),
            3,
        )
    # Open times that do not increase, a non-integer open time, a bad price.
    times = good.open_time.copy()
    times[5] = times[4]
    with pytest.raises(ValueError):
        events(SignalBars(times, good.high, good.low, good.close, good.unit, None, None, None), 3)
    with pytest.raises(ValueError):
        events(
            SignalBars(good.open_time.astype(np.float64), good.high, good.low, good.close, good.unit, None, None, None),
            3,
        )
    bad_high = good.high.copy()
    bad_high[3] = np.nan
    with pytest.raises(ValueError):
        events(SignalBars(good.open_time, bad_high, good.low, good.close, good.unit, None, None, None), 3)
    # A bad lookback, a bad step, an empty coin mapping, something that is not a SignalBars.
    for bad_n in (0, -1, True, 2.5):
        with pytest.raises(ValueError):
            events(good, bad_n)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            retest_triggers(good, bad_n)  # type: ignore[arg-type]
    for bad_step in (0, -HOUR, True, 1.5):
        with pytest.raises(ValueError):
            entry_states("fp20", {"a": good}, bad_step)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        entry_states("fp20", {}, HOUR)
    with pytest.raises(ValueError):
        entry_states("fp20", {"a": object()}, HOUR)  # type: ignore[dict-item]


def test_16b_flow_flags_input_errors() -> None:
    all_events, times, step = _random_events(_rng(0), coins=3)
    with pytest.raises(ValueError):
        flow_flags(all_events, times, step, "other")
    with pytest.raises(ValueError):
        flow_flags(all_events, times, 0, "abs")
    with pytest.raises(ValueError):
        flow_flags(all_events, {"c0": times["c0"]}, step, "abs")
    short_times = {name: arr[:-1] for name, arr in times.items()}
    with pytest.raises(ValueError):
        flow_flags(all_events, short_times, step, "abs")
    float_times = {name: arr.astype(np.float64) for name, arr in times.items()}
    with pytest.raises(ValueError):
        flow_flags(all_events, float_times, step, "abs")
    with pytest.raises(ValueError):
        flow_flags({"c0": object(), "c1": all_events["c1"], "c2": all_events["c2"]}, times, step, "abs")  # type: ignore[dict-item]
    # No coin at all is an empty result, not an error.
    assert flow_flags({}, {}, step, "abs") == {}
