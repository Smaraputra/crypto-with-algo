"""Tests for sandbox.t1_signals: the five entry families on hand-built bars, the triggers and the point-in-time rule."""

from __future__ import annotations

import math

import numpy as np
import pytest

from sandbox import episodes
from sandbox import t1_signals as sig

ENTRY_IDS = (
    "ma10-50",
    "ma20-100",
    "ma50-200",
    "don20",
    "don55",
    "don100",
    "tsm30",
    "tsm90",
    "zs20-2",
    "zs20-3",
    "zs50-2",
    "zs50-3",
    "rsi14-20",
    "rsi14-30",
)
FIRST_DEFINED_ON_A_RAMP = {
    "ma10-50": 49,
    "ma20-100": 99,
    "ma50-200": 199,
    "don20": 20,
    "don55": 55,
    "don100": 100,
    "tsm30": 30,
    "tsm90": 90,
    "zs20-2": 19,
    "zs20-3": 19,
    "zs50-2": 49,
    "zs50-3": 49,
    "rsi14-20": 14,
    "rsi14-30": 14,
}


def idx(*positions: int, size: int) -> np.ndarray:
    out = np.zeros(size, dtype=bool)
    out[list(positions)] = True
    return out


def span(first: int, size: int) -> np.ndarray:
    out = np.zeros(size, dtype=bool)
    out[first:] = True
    return out


def bars_from(close: list[float] | np.ndarray, half_range: float = 0.5) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    c = np.asarray(close, dtype=np.float64)
    return c + half_range, c - half_range, c


def assert_state(
    state: sig.EntryState,
    *,
    defined: np.ndarray,
    long: np.ndarray,
    short: np.ndarray,
    exit_long: np.ndarray,
    exit_short: np.ndarray,
    first_defined: int | None,
) -> None:
    assert state.defined.dtype == bool
    np.testing.assert_array_equal(state.defined, defined)
    np.testing.assert_array_equal(state.long, long)
    np.testing.assert_array_equal(state.short, short)
    np.testing.assert_array_equal(state.exit_long, exit_long)
    np.testing.assert_array_equal(state.exit_short, exit_short)
    assert state.first_defined == first_defined


# 1. The ids and the families


def test_the_declared_ids_and_their_families() -> None:
    families = sig.entry_ids_by_family()
    assert tuple(families) == ENTRY_IDS
    assert [families[e] for e in ENTRY_IDS[:8]] == ["trend"] * 8
    assert [families[e] for e in ENTRY_IDS[8:]] == ["mean_reversion"] * 6
    families["ma10-50"] = "x"
    assert sig.entry_ids_by_family()["ma10-50"] == "trend"


def test_parse_entry_returns_the_family_and_the_parameters() -> None:
    assert sig.parse_entry("ma20-100").params == (20, 100)
    assert sig.parse_entry("ma20-100").family == "trend"
    assert sig.parse_entry("don55").params == (55,)
    assert sig.parse_entry("tsm90").kind == "tsm"
    assert sig.parse_entry("zs50-3").params == (50, 3)
    assert sig.parse_entry("zs50-3").family == "mean_reversion"
    assert sig.parse_entry("rsi14-30").params == (14, 30)
    for entry_id, family in sig.entry_ids_by_family().items():
        assert sig.parse_entry(entry_id).family == family


@pytest.mark.parametrize(
    "entry_id",
    ["", "ma", "ma10", "ma50-10", "ma10-10", "ma1-5", "ma010-50", "don", "don0", "don-5", "tsm", "zs20", "zs1-2",
     "rsi14", "rsi14-0", "rsi14-50", "rsi1-30", "bb20-2", "MA10-50", "ma10-50 ", "don20x"],
)  # fmt: skip
def test_parse_entry_refuses_an_unknown_or_malformed_id(entry_id: str) -> None:
    with pytest.raises(ValueError):
        sig.parse_entry(entry_id)
    with pytest.raises(ValueError):
        sig.entry_state(entry_id, [1.0], [1.0], [1.0])


def test_inputs_are_checked() -> None:
    good = np.arange(1.0, 30.0)
    with pytest.raises(ValueError):
        sig.entry_state("don3", good, good[:-1], good)
    with pytest.raises(ValueError):
        sig.entry_state("don3", good.reshape(1, -1), good.reshape(1, -1), good.reshape(1, -1))
    bad = good.copy()
    bad[5] = np.nan
    with pytest.raises(ValueError):
        sig.entry_state("don3", good, good, bad)
    with pytest.raises(ValueError):
        sig.unit(good, good, bad)
    zero = good.copy()
    zero[3] = 0.0
    with pytest.raises(ValueError):
        sig.entry_state("tsm2", zero, zero, zero)


# 2. A clean ramp, rising and falling


def ramp_expectation(entry_id: str, rising: bool, size: int) -> dict[str, np.ndarray]:
    kind = sig.parse_entry(entry_id).kind
    first = FIRST_DEFINED_ON_A_RAMP[entry_id]
    defined = span(first, size)
    none = np.zeros(size, dtype=bool)
    if kind in ("ma", "don", "tsm"):
        # A rising ramp is long after its warm-up and never short. The signal exit of a long is the short condition.
        side = defined if rising else none
        other = none if rising else defined
        return {"long": side, "short": other, "exit_long": other, "exit_short": side}
    if kind == "zs":
        # The z of the last point of a straight line is +-1.65 (window 20) or +-1.70 (window 50): below 2, no trigger.
        return {
            "long": none,
            "short": none,
            "exit_long": defined if rising else none,
            "exit_short": none if rising else defined,
        }
    # RSI of an all-gain series is 100 (short, the overbought side), of an all-loss series 0 (long).
    return {
        "long": none if rising else defined,
        "short": defined if rising else none,
        "exit_long": defined if rising else none,
        "exit_short": none if rising else defined,
    }


@pytest.mark.parametrize("rising", [True, False])
@pytest.mark.parametrize("entry_id", ENTRY_IDS)
def test_a_clean_ramp(entry_id: str, rising: bool) -> None:
    size = 300
    t = np.arange(size, dtype=np.float64)
    close = 100.0 + t if rising else 400.0 - t
    h, lo, c = bars_from(close)
    state = sig.entry_state(entry_id, h, lo, c)
    expected = ramp_expectation(entry_id, rising, size)
    assert_state(
        state,
        defined=span(FIRST_DEFINED_ON_A_RAMP[entry_id], size),
        first_defined=FIRST_DEFINED_ON_A_RAMP[entry_id],
        **expected,
    )
    # A state that is true from its first defined bar never turns false then true: no fresh trigger at all.
    fresh_long, fresh_short = sig.fresh(state)
    assert not fresh_long.any() and not fresh_short.any()


def test_a_series_shorter_than_its_warm_up_is_never_defined() -> None:
    h, lo, c = bars_from(np.arange(100.0, 130.0))
    for entry_id in ("ma50-200", "don100", "tsm90", "zs50-2", "ma10-50"):
        state = sig.entry_state(entry_id, h, lo, c)
        needed = FIRST_DEFINED_ON_A_RAMP[entry_id]
        if needed >= len(c):
            assert not state.defined.any()
            assert state.first_defined is None
        assert not (state.long | state.short | state.exit_long | state.exit_short)[: min(needed, len(c))].any()


# 3. A zigzag, by hand


ZIGZAG = [10.0, 11.0, 10.0, 11.0, 12.0, 11.0, 10.0, 9.0, 10.0, 11.0]


def test_donchian_on_a_zigzag() -> None:
    h, lo, c = bars_from(ZIGZAG)
    state = sig.entry_state("don3", h, lo, c)
    n = len(ZIGZAG)
    # Bar 4: close 12 above the highest high of bars 1 to 3 (11.5). Bar 6: 10 below the lowest low of bars 3 to 5
    # (10.5). Bar 7: 9 below 9.5. Bar 9: 11 above 10.5. Bars 3, 5 and 8 are inside the channel.
    assert_state(
        state,
        defined=span(3, n),
        long=idx(4, 9, size=n),
        short=idx(6, 7, size=n),
        exit_long=idx(6, 7, size=n),
        exit_short=idx(4, 9, size=n),
        first_defined=3,
    )
    fresh_long, fresh_short = sig.fresh(state)
    np.testing.assert_array_equal(fresh_long, idx(4, 9, size=n))
    np.testing.assert_array_equal(fresh_short, idx(6, size=n))


def test_donchian_excludes_the_bar_from_its_own_channel() -> None:
    high = np.array([10.0, 10.0, 10.0, 10.0])
    low = np.array([9.0, 9.0, 9.0, 9.0])
    for close, expect_long in ((10.0, False), (10.0001, True)):
        c = np.array([9.5, 9.5, 9.5, close])
        h = high.copy()
        h[3] = max(close, 10.0)  # bar 3's own high is never read by its own channel
        state = sig.entry_state("don3", h, low, c)
        assert bool(state.long[3]) is expect_long
        assert not state.short.any()
    # The lowest low: a close equal to the lowest low of the previous bars is not a breakdown, just below is.
    for close, expect_short in ((9.0, False), (8.9999, True)):
        c = np.array([9.5, 9.5, 9.5, close])
        lo = low.copy()
        lo[3] = min(close, 9.0)
        state = sig.entry_state("don3", high, lo, c)
        assert bool(state.short[3]) is expect_short
    # A breakout bar's own high does not widen its channel: a huge high on bar 3 changes nothing at bar 3.
    h = high.copy()
    h[3] = 1000.0
    assert not sig.entry_state("don3", h, low, np.array([9.5, 9.5, 9.5, 9.9])).long[3]


def test_time_series_momentum_on_a_zigzag() -> None:
    h, lo, c = bars_from(ZIGZAG)
    state = sig.entry_state("tsm2", h, lo, c)
    n = len(ZIGZAG)
    # ln(c[t] / c[t - 2]): zero at 2, 3, 5 and 8 (neither side), positive at 4 and 9, negative at 6 and 7.
    assert_state(
        state,
        defined=span(2, n),
        long=idx(4, 9, size=n),
        short=idx(6, 7, size=n),
        exit_long=idx(6, 7, size=n),
        exit_short=idx(4, 9, size=n),
        first_defined=2,
    )
    fresh_long, fresh_short = sig.fresh(state)
    np.testing.assert_array_equal(fresh_long, idx(4, 9, size=n))
    np.testing.assert_array_equal(fresh_short, idx(6, size=n))


def test_the_moving_average_cross_on_a_zigzag() -> None:
    h, lo, c = bars_from(ZIGZAG)
    state = sig.entry_state("ma2-4", h, lo, c)
    n = len(ZIGZAG)
    # Hand values. EMA(4), alpha 0.4, seed 10.5 at bar 3: 11.1, 11.06, 10.636, 9.9816, 9.98896, 10.393376.
    # EMA(2), alpha 2/3, seed 10.5 at bar 1: 10.1667, 10.7222, 11.5741, 11.1914, 10.3971, 9.4657, 9.8219, 10.6073.
    # Fast above slow at bars 3, 4, 5 and 9, below at 6, 7 and 8.
    assert_state(
        state,
        defined=span(3, n),
        long=idx(3, 4, 5, 9, size=n),
        short=idx(6, 7, 8, size=n),
        exit_long=idx(6, 7, 8, size=n),
        exit_short=idx(3, 4, 5, 9, size=n),
        first_defined=3,
    )
    fresh_long, fresh_short = sig.fresh(state)
    np.testing.assert_array_equal(fresh_long, idx(9, size=n))
    np.testing.assert_array_equal(fresh_short, idx(6, size=n))


def test_the_z_score_on_a_zigzag() -> None:
    h, lo, c = bars_from(ZIGZAG)
    state = sig.entry_state("zs3-1", h, lo, c)
    n = len(ZIGZAG)
    # z of the last close in each 3-bar window: -0.7071 at 2, +0.7071 at 3, +1.2247 at 4, -0.7071 at 5, -1.2247 at 6
    # and 7, +0.7071 at 8, +1.2247 at 9.
    z = sig.zscore(c, 3)
    np.testing.assert_allclose(z[2:], [-0.70710678, 0.70710678, 1.22474487, -0.70710678, -1.22474487, -1.22474487,
                                       0.70710678, 1.22474487], atol=1e-7)  # fmt: skip
    assert np.isnan(z[:2]).all()
    assert_state(
        state,
        defined=span(2, n),
        long=idx(6, 7, size=n),
        short=idx(4, 9, size=n),
        exit_long=idx(3, 4, 8, 9, size=n),
        exit_short=idx(2, 5, 6, 7, size=n),
        first_defined=2,
    )
    fresh_long, fresh_short = sig.fresh(state)
    np.testing.assert_array_equal(fresh_long, idx(6, size=n))
    np.testing.assert_array_equal(fresh_short, idx(4, 9, size=n))


def test_the_rsi_on_a_zigzag() -> None:
    h, lo, c = bars_from(ZIGZAG)
    n = len(ZIGZAG)
    r = sig.rsi(c, 3)
    # Wilder, period 3, hand values: seed at bar 3 from the mean of the first three gains (1, 0, 1) and losses
    # (0, 1, 0): 100 * (2/3) / 1 = 66.667, then 77.778, 51.852, 34.568, 23.045, 48.697, 65.798.
    expected = [100 * 2 / 3, 100 * 7 / 9, 100 * 14 / 27, 100 * 28 / 81, 100 * 56 / 243, 100 * 355 / 729,
                100 * 1439 / 2187]  # fmt: skip
    np.testing.assert_allclose(r[3:], expected, rtol=1e-12)
    assert np.isnan(r[:3]).all()
    state = sig.entry_state("rsi3-40", h, lo, c)
    assert_state(
        state,
        defined=span(3, n),
        long=idx(6, 7, size=n),
        short=idx(3, 4, 9, size=n),
        exit_long=idx(3, 4, 5, 9, size=n),
        exit_short=idx(6, 7, 8, size=n),
        first_defined=3,
    )
    fresh_long, fresh_short = sig.fresh(state)
    np.testing.assert_array_equal(fresh_long, idx(6, size=n))
    np.testing.assert_array_equal(fresh_short, idx(9, size=n))
    # At level 30 only bar 7 (23.0) is oversold (30) and only bar 4 (77.8) is overbought (70).
    state30 = sig.entry_state("rsi3-30", h, lo, c)
    np.testing.assert_array_equal(state30.long, idx(7, size=n))
    np.testing.assert_array_equal(state30.short, idx(4, size=n))


def test_the_rsi_of_a_flat_series_is_the_neutral_value_and_of_all_gains_is_100() -> None:
    flat = np.full(10, 100.0)
    r = sig.rsi(flat, 3)
    np.testing.assert_array_equal(r[3:], np.full(7, 50.0))
    h, lo, c = bars_from(flat)
    state = sig.entry_state("rsi3-30", h, lo, c)
    n = len(flat)
    assert_state(
        state,
        defined=span(3, n),
        long=np.zeros(n, dtype=bool),
        short=np.zeros(n, dtype=bool),
        exit_long=span(3, n),
        exit_short=span(3, n),
        first_defined=3,
    )
    np.testing.assert_array_equal(sig.rsi(np.arange(1.0, 9.0), 3)[3:], np.full(5, 100.0))
    np.testing.assert_array_equal(sig.rsi(np.arange(9.0, 1.0, -1.0), 3)[3:], np.zeros(5))


# 4. A flat series with one jump


def test_a_flat_series_with_one_jump() -> None:
    size = 60
    close = np.full(size, 100.0)
    close[30] = 110.0
    h, lo, c = bars_from(close)
    for entry_id in ("zs20-2", "zs20-3"):
        state = sig.entry_state(entry_id, h, lo, c)
        # The std is 0 while the window is flat (bars 19 to 29 and from bar 50), so z is undefined there. The window
        # holds the jump from bar 30 to bar 49: z is +4.36 at the jump, -0.229 after it.
        assert_state(
            state,
            defined=idx(*range(30, 50), size=size),
            long=np.zeros(size, dtype=bool),
            short=idx(30, size=size),
            exit_long=idx(30, size=size),
            exit_short=idx(*range(31, 50), size=size),
            first_defined=30,
        )
        z = sig.zscore(c, 20)
        assert z[30] == pytest.approx(9.5 / math.sqrt(4.75))
        assert z[31] == pytest.approx(-0.5 / math.sqrt(4.75))
        assert np.isnan(z[:30]).all() and np.isnan(z[50:]).all()
        # The first bar at which the std exists is also the first bar of the trigger: it is defined at 30 and not at
        # 29, so it is not a FRESH trigger (the condition was not defined on the bar before).
        fresh_long, fresh_short = sig.fresh(state)
        assert not fresh_long.any() and not fresh_short.any()


def test_a_jump_inside_a_series_that_has_a_std_gives_one_fresh_trigger() -> None:
    size = 60
    close = 100.0 + (np.arange(size) % 2).astype(np.float64)
    close[40] = 110.0
    h, lo, c = bars_from(close)
    z = sig.zscore(c, 20)
    assert z[40] == pytest.approx(9.0 / math.sqrt(4.5))
    for entry_id in ("zs20-2", "zs20-3"):
        state = sig.entry_state(entry_id, h, lo, c)
        assert state.first_defined == 19
        np.testing.assert_array_equal(state.short, idx(40, size=size))
        assert not state.long.any()
        fresh_long, fresh_short = sig.fresh(state)
        np.testing.assert_array_equal(fresh_short, idx(40, size=size))
        assert not fresh_long.any()


# 5. fresh triggers


def test_a_state_that_stays_true_gives_one_trigger_and_one_that_returns_gives_two() -> None:
    n = 9
    defined = np.ones(n, dtype=bool)
    long = np.array([1, 1, 0, 1, 1, 1, 0, 0, 1], dtype=bool)
    short = np.array([0, 0, 1, 0, 0, 0, 1, 1, 0], dtype=bool)
    state = sig.EntryState(defined, long, short, short, long, 0)
    fresh_long, fresh_short = sig.fresh(state)
    # Bar 0 is never a trigger. A long that stays true (bar 1, bars 4 and 5) gives none. It returns at 3 and 8.
    np.testing.assert_array_equal(fresh_long, idx(3, 8, size=n))
    np.testing.assert_array_equal(fresh_short, idx(2, 6, size=n))


def test_a_trigger_needs_both_bars_defined() -> None:
    long = np.array([0, 1, 1, 0, 1], dtype=bool)
    defined = np.array([1, 0, 1, 1, 1], dtype=bool)
    state = sig.EntryState(defined, long & defined, np.zeros(5, dtype=bool), np.zeros(5, dtype=bool), long, 0)
    fresh_long, fresh_short = sig.fresh(state)
    # Bar 2 is true but bar 1 is undefined: no trigger. Bar 4 is true after a defined false at bar 3: a trigger.
    np.testing.assert_array_equal(fresh_long, idx(4, size=5))
    assert not fresh_short.any()


# 6. Seeds, hand values


def test_the_ema_is_seeded_with_the_simple_mean_of_its_first_n_closes() -> None:
    out = sig.ema([1.0, 2.0, 3.0, 4.0, 5.0], 4)
    assert np.isnan(out[:3]).all()
    assert out[3] == 2.5
    assert out[4] == pytest.approx(0.4 * 5.0 + 0.6 * 2.5)
    short = sig.ema([1.0, 2.0], 4)
    assert np.isnan(short).all()
    # The seed decides the state: closes 5, 1, 1, 3 with EMA(2) and EMA(4). Seeded with the mean of 5, 1, 1, 3 (2.5)
    # the slow EMA is below the fast one (2.5556) at bar 3, so the state is long. An EMA that starts at the first
    # close (5) would give 2.664 and a short.
    c = np.array([5.0, 1.0, 1.0, 3.0])
    state = sig.entry_state("ma2-4", c + 0.5, c - 0.5, c)
    np.testing.assert_array_equal(state.long, idx(3, size=4))
    assert not state.short.any()
    assert state.first_defined == 3


def test_the_ema_cross_is_strict_equal_is_neither() -> None:
    c = np.full(12, 7.0)
    state = sig.entry_state("ma2-4", c + 1, c - 1, c)
    assert state.defined.sum() == 9
    assert not (state.long | state.short | state.exit_long | state.exit_short).any()


# 7. unit


def test_unit_is_the_wilder_atr_of_the_episodes_module() -> None:
    rng = np.random.default_rng(5)
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.01, 120)))
    high = close * (1.0 + np.abs(rng.normal(0.0, 0.005, 120)))
    low = close * (1.0 - np.abs(rng.normal(0.0, 0.005, 120)))
    np.testing.assert_array_equal(sig.unit(high, low, close), episodes.wilder_atr(high, low, close, episodes.ATR_BARS))
    flat = np.full(40, 100.0)
    u = sig.unit(flat + 1.0, flat - 1.0, flat)
    assert np.isnan(u[:19]).all()
    np.testing.assert_allclose(u[19:], 2.0)


# 8. Independent reference and the point-in-time rule


def random_walk(size: int, seed: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.01, size)))
    high = close * (1.0 + np.abs(rng.normal(0.0, 0.004, size)))
    low = close * (1.0 - np.abs(rng.normal(0.0, 0.004, size)))
    return high, low, close


def reference(entry_id: str, high: np.ndarray, low: np.ndarray, close: np.ndarray) -> dict[str, list[bool]]:
    """A plain-Python implementation written from the specification, bar by bar, sharing no code with the module."""
    h, lo, c = high.tolist(), low.tolist(), close.tolist()
    m = len(c)
    out = {k: [False] * m for k in ("defined", "long", "short", "exit_long", "exit_short")}
    if entry_id.startswith("ma"):
        f, s = (int(x) for x in entry_id[2:].split("-"))
        ema_f: dict[int, float] = {}
        ema_s: dict[int, float] = {}
        for n, store in ((f, ema_f), (s, ema_s)):
            value = sum(c[:n]) / n
            if m >= n:
                store[n - 1] = value
            for t in range(n, m):
                value = (2.0 / (n + 1)) * c[t] + (1.0 - 2.0 / (n + 1)) * value
                store[t] = value
        for t in range(s - 1, m):
            out["defined"][t] = True
            out["long"][t] = ema_f[t] > ema_s[t]
            out["short"][t] = ema_f[t] < ema_s[t]
        out["exit_long"], out["exit_short"] = list(out["short"]), list(out["long"])
    elif entry_id.startswith("don"):
        n = int(entry_id[3:])
        for t in range(n, m):
            out["defined"][t] = True
            out["long"][t] = c[t] > max(h[t - n : t])
            out["short"][t] = c[t] < min(lo[t - n : t])
        out["exit_long"], out["exit_short"] = list(out["short"]), list(out["long"])
    elif entry_id.startswith("tsm"):
        k = int(entry_id[3:])
        for t in range(k, m):
            out["defined"][t] = True
            out["long"][t] = math.log(c[t] / c[t - k]) > 0
            out["short"][t] = math.log(c[t] / c[t - k]) < 0
        out["exit_long"], out["exit_short"] = list(out["short"]), list(out["long"])
    elif entry_id.startswith("zs"):
        window, k = (int(x) for x in entry_id[2:].split("-"))
        for t in range(window - 1, m):
            part = c[t - window + 1 : t + 1]
            mean = math.fsum(part) / window
            std = math.sqrt(math.fsum((x - mean) ** 2 for x in part) / window)
            if std == 0.0:
                continue
            z = (c[t] - mean) / std
            out["defined"][t] = True
            out["long"][t] = z <= -k
            out["short"][t] = z >= k
            out["exit_long"][t] = z >= 0
            out["exit_short"][t] = z <= 0
    else:
        period, lo_level = (int(x) for x in entry_id[3:].split("-"))
        diffs = [c[i] - c[i - 1] for i in range(1, m)]
        gain = sum(max(d, 0.0) for d in diffs[:period]) / period
        loss = sum(max(-d, 0.0) for d in diffs[:period]) / period
        for t in range(period, m):
            if t > period:
                d = diffs[t - 1]
                gain = (gain * (period - 1) + max(d, 0.0)) / period
                loss = (loss * (period - 1) + max(-d, 0.0)) / period
            value = 50.0 if gain + loss == 0 else 100.0 - 100.0 / (1.0 + gain / loss) if loss else 100.0
            out["defined"][t] = True
            out["long"][t] = value <= lo_level
            out["short"][t] = value >= 100 - lo_level
            out["exit_long"][t] = value >= 50
            out["exit_short"][t] = value <= 50
    return out


@pytest.mark.parametrize("seed", [1, 2])
@pytest.mark.parametrize("entry_id", ENTRY_IDS)
def test_the_module_equals_an_independent_loop_on_a_random_walk(entry_id: str, seed: int) -> None:
    h, lo, c = random_walk(400, seed)
    state = sig.entry_state(entry_id, h, lo, c)
    expected = reference(entry_id, h, lo, c)
    for name in ("defined", "long", "short", "exit_long", "exit_short"):
        np.testing.assert_array_equal(getattr(state, name), np.array(expected[name]), err_msg=name)
    assert state.first_defined == expected["defined"].index(True)
    # No condition is true where the rule is undefined.
    for name in ("long", "short", "exit_long", "exit_short"):
        assert not (getattr(state, name) & ~state.defined).any()


@pytest.mark.parametrize("entry_id", ENTRY_IDS)
def test_appending_bars_changes_nothing_earlier(entry_id: str) -> None:
    h, lo, c = random_walk(400, 11)
    full = sig.entry_state(entry_id, h, lo, c)
    cut = sig.entry_state(entry_id, h[:300], lo[:300], c[:300])
    for name in ("defined", "long", "short", "exit_long", "exit_short"):
        np.testing.assert_array_equal(getattr(cut, name), getattr(full, name)[:300], err_msg=name)
    assert cut.first_defined == full.first_defined
    cut_fresh, full_fresh = sig.fresh(cut), sig.fresh(full)
    for a, b in zip(cut_fresh, full_fresh, strict=True):
        np.testing.assert_array_equal(a, b[:300])


def test_unit_and_the_helpers_are_point_in_time() -> None:
    h, lo, c = random_walk(400, 12)
    np.testing.assert_array_equal(sig.unit(h[:300], lo[:300], c[:300]), sig.unit(h, lo, c)[:300])
    np.testing.assert_array_equal(sig.ema(c[:300], 50), sig.ema(c, 50)[:300])
    np.testing.assert_array_equal(sig.rsi(c[:300], 14), sig.rsi(c, 14)[:300])
    np.testing.assert_array_equal(sig.zscore(c[:300], 20), sig.zscore(c, 20)[:300])
    # Changing a bar after t changes nothing at or before t.
    h2, lo2, c2 = h.copy(), lo.copy(), c.copy()
    c2[350:] *= 1.5
    h2[350:] *= 1.5
    lo2[350:] *= 1.5
    for entry_id in ENTRY_IDS:
        a = sig.entry_state(entry_id, h, lo, c)
        b = sig.entry_state(entry_id, h2, lo2, c2)
        for name in ("defined", "long", "short", "exit_long", "exit_short"):
            np.testing.assert_array_equal(getattr(a, name)[:350], getattr(b, name)[:350], err_msg=entry_id)


# 9. The unit mask


def copy_of(state: sig.EntryState) -> dict[str, np.ndarray | int | None]:
    return {
        "defined": state.defined.copy(),
        "long": state.long.copy(),
        "short": state.short.copy(),
        "exit_long": state.exit_long.copy(),
        "exit_short": state.exit_short.copy(),
        "first_defined": state.first_defined,
    }


def test_with_unit_masks_an_entry_that_is_defined_before_the_first_valid_unit() -> None:
    h, lo, c = bars_from(np.arange(100.0, 100.0 + 120.0))
    size = len(c)
    u = sig.unit(h, lo, c)
    assert int(np.argmax(np.isfinite(u))) == 19
    state = sig.entry_state("rsi14-30", h, lo, c)
    assert state.first_defined == 14
    before = copy_of(state)
    masked = sig.with_unit(state, u)
    # The input is not mutated.
    for name in ("defined", "long", "short", "exit_long", "exit_short"):
        np.testing.assert_array_equal(getattr(state, name), before[name])
    assert state.first_defined == 14
    assert masked is not state
    assert_state(
        masked,
        defined=span(19, size),
        long=np.zeros(size, dtype=bool),
        short=span(19, size),
        exit_long=span(19, size),
        exit_short=np.zeros(size, dtype=bool),
        first_defined=19,
    )
    # A condition that turns true inside the warm-up gap: RSI is overbought from 14 on a rising ramp, so after the
    # mask the first true bar is 19, where bar 18 is undefined: not fresh. The first trigger needs both bars defined.
    fresh_long, fresh_short = sig.fresh(masked)
    assert not fresh_long.any() and not fresh_short.any()
    # The unmasked state has no trigger before 19 either, and the same series with a drop then a rise gives one only
    # at or after 20.
    close = np.concatenate([np.arange(100.0, 140.0), np.arange(140.0, 100.0, -1.0), np.arange(100.0, 140.0)])
    h2, lo2, c2 = bars_from(close)
    masked2 = sig.with_unit(sig.entry_state("rsi14-30", h2, lo2, c2), sig.unit(h2, lo2, c2))
    for trigger in sig.fresh(masked2):
        assert not trigger[:20].any()
    assert sig.fresh(masked2)[0].any() or sig.fresh(masked2)[1].any()


def test_with_unit_changes_nothing_when_the_unit_is_valid_before_the_entry() -> None:
    h, lo, c = random_walk(300, 3)
    u = sig.unit(h, lo, c)
    state = sig.entry_state("ma10-50", h, lo, c)
    assert state.first_defined == 49
    masked = sig.with_unit(state, u)
    for name in ("defined", "long", "short", "exit_long", "exit_short"):
        np.testing.assert_array_equal(getattr(masked, name), getattr(state, name))
    assert masked.first_defined == 49


def test_with_unit_first_defined_is_recomputed_and_none_when_never_valid() -> None:
    h, lo, c = random_walk(60, 4)
    state = sig.entry_state("zs20-2", h, lo, c)
    assert state.first_defined == 19
    u = np.full(60, np.nan)
    u[30:] = 1.0
    assert sig.with_unit(state, u).first_defined == 30
    none = sig.with_unit(state, np.full(60, np.nan))
    assert none.first_defined is None
    assert not (none.defined | none.long | none.short | none.exit_long | none.exit_short).any()
    inf = np.full(60, np.inf)
    assert sig.with_unit(state, inf).first_defined is None


def test_a_nan_unit_in_the_middle_masks_that_bar_only() -> None:
    size = 300
    h, lo, c = bars_from(np.arange(100.0, 100.0 + size))
    u = sig.unit(h, lo, c)
    u[100] = np.nan
    state = sig.entry_state("don20", h, lo, c)
    masked = sig.with_unit(state, u)
    expected = span(20, size) & span(19, size)
    expected[100] = False
    np.testing.assert_array_equal(masked.defined, expected)
    np.testing.assert_array_equal(masked.long, expected)
    assert not masked.short.any()
    np.testing.assert_array_equal(masked.exit_short, expected)
    assert masked.first_defined == 20
    # Bar 101 is true but bar 100 is undefined after the mask, so it is not fresh (both bars must be defined).
    fresh_long, fresh_short = sig.fresh(masked)
    assert not fresh_long.any() and not fresh_short.any()


def test_with_unit_refuses_a_unit_of_the_wrong_shape() -> None:
    h, lo, c = random_walk(50, 5)
    state = sig.entry_state("tsm5", h, lo, c)
    with pytest.raises(ValueError):
        sig.with_unit(state, np.ones(49))
    with pytest.raises(ValueError):
        sig.with_unit(state, np.ones((1, 50)))
