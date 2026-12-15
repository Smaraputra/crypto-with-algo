"""Tests for sandbox.sh1_signals: the taker-buy share and its quantiles, the flow state, the z-score, the entry point.

Small arrays are written by hand and every expectation is worked in a comment (nothing here was run when it was
written). Drawn arrays use seeds 45,100 to 45,199 only, each written as an integer literal at its call.
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import numpy as np
import pytest

from sandbox import sh1_declaration, sh1_signals, t1_signals

STEP = 300_000
NAN = float("nan")
LEVELS = (0.1, 0.5, 0.9)
STATE_FIELDS = ("defined", "long", "short", "exit_long", "exit_short")


def grid(*steps: int) -> np.ndarray:
    """Open times on the 5-minute grid: bar number i opens at i * STEP."""
    return np.array(steps, dtype=np.int64) * STEP


def consecutive(n: int) -> np.ndarray:
    return np.arange(n, dtype=np.int64) * STEP


def flags(text: str) -> np.ndarray:
    """A bool array from a string of T and F."""
    return np.array([c == "T" for c in text], dtype=bool)


def assert_same_state(got: t1_signals.EntryState, want: t1_signals.EntryState) -> None:
    for name in STATE_FIELDS:
        a, b = getattr(got, name), getattr(want, name)
        assert a.dtype == bool
        assert a.shape == b.shape
        np.testing.assert_array_equal(a, b)
    assert got.first_defined == want.first_defined


def drawn_frame(rng: np.random.Generator, n: int, gaps: tuple[int, ...] = ()) -> dict[str, np.ndarray]:
    """A frame of n bars: each row in `gaps` follows 3 missing bars. Prices are positive and every range is valid."""
    steps = np.ones(n, dtype=np.int64)
    steps[0] = 0
    for row in gaps:
        steps[row] += 3
    close = 100.0 * np.exp(np.cumsum(0.01 * rng.standard_normal(n)))
    open_ = np.concatenate(([100.0], close[:-1]))
    high = np.maximum(open_, close) * (1.0 + 0.002 * np.abs(rng.standard_normal(n)))
    low = np.minimum(open_, close) * (1.0 - 0.002 * np.abs(rng.standard_normal(n)))
    volume = rng.uniform(1.0, 10.0, n)
    taker_buy = volume * rng.uniform(0.05, 0.95, n)
    return {
        "open_time": (1000 + np.cumsum(steps)) * STEP,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
        "taker_buy": taker_buy,
    }


# 6. flow_share


def test_06_flow_share_a_plain_window_at_k1_and_k3() -> None:
    # k = 1: b is the row's own share. volume 2, 4, 8, 10 and taker-buy 1, 1, 6, 5 give 1/2, 1/4, 6/8, 5/10.
    b1 = sh1_signals.flow_share(consecutive(4), [2.0, 4.0, 8.0, 10.0], [1.0, 1.0, 6.0, 5.0], 1, STEP)
    np.testing.assert_array_equal(b1, [0.5, 0.25, 0.75, 0.5])
    # k = 3: volume 4, 4, 8, 4, 4 and taker-buy 2, 1, 4, 1, 3. The first two bars have no window (t < k - 1 = 2).
    # t = 2: rows 0 to 2, volume 4 + 4 + 8 = 16, taker-buy 2 + 1 + 4 = 7, b = 7/16 = 0.4375.
    # t = 3: rows 1 to 3, volume 4 + 8 + 4 = 16, taker-buy 1 + 4 + 1 = 6, b = 6/16 = 0.375.
    # t = 4: rows 2 to 4, volume 8 + 4 + 4 = 16, taker-buy 4 + 1 + 3 = 8, b = 8/16 = 0.5.
    b3 = sh1_signals.flow_share(consecutive(5), [4.0, 4.0, 8.0, 4.0, 4.0], [2.0, 1.0, 4.0, 1.0, 3.0], 3, STEP)
    np.testing.assert_array_equal(b3, [NAN, NAN, 0.4375, 0.375, 0.5])
    assert b3.dtype == np.float64
    # A frame shorter than k has no window at all.
    np.testing.assert_array_equal(sh1_signals.flow_share(consecutive(2), [4.0, 4.0], [2.0, 2.0], 3, STEP), [NAN, NAN])


def test_06b_a_gap_in_open_time_leaves_the_windows_across_it_undefined() -> None:
    # Bars 0, 1, 2, 4, 5, 6 (bar 3 is missing from the frame), k = 3, volume 4, 4, 8, 4, 4, 8,
    # taker-buy 2, 1, 4, 1, 2, 4.
    # t = 2: times 0, 1, 2 span 2 steps = (k - 1) * step, volume 16, taker-buy 7, b = 0.4375.
    # t = 3: rows 1 to 3 are times 1, 2, 4, which span 3 steps, not 2: undefined.
    # t = 4: rows 2 to 4 are times 2, 4, 5, which span 3 steps: undefined.
    # t = 5: rows 3 to 5 are times 4, 5, 6, which span 2 steps, volume 4 + 4 + 8 = 16, taker-buy 1 + 2 + 4 = 7,
    #   b = 0.4375.
    b = sh1_signals.flow_share(
        grid(0, 1, 2, 4, 5, 6), [4.0, 4.0, 8.0, 4.0, 4.0, 8.0], [2.0, 1.0, 4.0, 1.0, 2.0, 4.0], 3, STEP
    )
    np.testing.assert_array_equal(b, [NAN, NAN, 0.4375, NAN, NAN, 0.4375])
    # At k = 1 a gap does not matter: every row is its own window.
    b1 = sh1_signals.flow_share(
        grid(0, 1, 2, 4, 5, 6), [4.0, 4.0, 8.0, 4.0, 4.0, 8.0], [2.0, 1.0, 4.0, 1.0, 2.0, 4.0], 1, STEP
    )
    np.testing.assert_array_equal(b1, [0.5, 0.25, 0.5, 0.25, 0.5, 0.5])


def test_06c_a_window_of_zero_volume_is_undefined() -> None:
    # k = 3, volume 4, 0, 0, 0, 4, 4, 4 and taker-buy 2, 0, 0, 0, 2, 1, 3 (zero volume rows are valid rows).
    # t = 2: rows 0 to 2, volume 4, taker-buy 2, b = 0.5.
    # t = 3: rows 1 to 3, volume 0: the sum is not above 0, undefined.
    # t = 4: rows 2 to 4, volume 4, taker-buy 2, b = 0.5.
    # t = 5: rows 3 to 5, volume 8, taker-buy 3, b = 0.375.
    # t = 6: rows 4 to 6, volume 12, taker-buy 6, b = 0.5.
    b = sh1_signals.flow_share(
        consecutive(7), [4.0, 0.0, 0.0, 0.0, 4.0, 4.0, 4.0], [2.0, 0.0, 0.0, 0.0, 2.0, 1.0, 3.0], 3, STEP
    )
    np.testing.assert_array_equal(b, [NAN, NAN, 0.5, NAN, 0.5, 0.375, 0.5])
    # k = 1: the zero-volume rows 1 to 3 are undefined, the others are their own share.
    b1 = sh1_signals.flow_share(
        consecutive(7), [4.0, 0.0, 0.0, 0.0, 4.0, 4.0, 4.0], [2.0, 0.0, 0.0, 0.0, 2.0, 1.0, 3.0], 1, STEP
    )
    np.testing.assert_array_equal(b1, [0.5, NAN, NAN, NAN, 0.5, 0.25, 0.75])


@pytest.mark.parametrize(
    ("column", "bad_value"),
    [
        ("taker_buy", NAN),
        ("volume", NAN),
        ("taker_buy", -1.0),
        ("taker_buy", 5.0),
        ("taker_buy", float("inf")),
        ("volume", float("inf")),
    ],
)
def test_06d_a_bad_row_spoils_every_window_that_holds_it_and_no_other(column: str, bad_value: float) -> None:
    # Volume 4 and taker-buy 2 on every row (b = 0.5), except row 2 whose `column` is set to `bad_value`
    # (NaN, a negative taker-buy, a taker-buy of 5 above the volume of 4, or an infinity).
    def build(n: int) -> tuple[np.ndarray, np.ndarray]:
        volume, buy = np.full(n, 4.0), np.full(n, 2.0)
        (volume if column == "volume" else buy)[2] = bad_value
        return volume, buy

    # k = 3 on 7 rows: t = 0 and 1 have no window, t = 2, 3, 4 hold row 2, t = 5 (rows 3 to 5) and t = 6 are defined
    # again with volume 12 and taker-buy 6, b = 0.5.
    volume, buy = build(7)
    b = sh1_signals.flow_share(consecutive(7), volume, buy, 3, STEP)
    np.testing.assert_array_equal(b, [NAN, NAN, NAN, NAN, NAN, 0.5, 0.5])
    # k = 1 on 5 rows: only row 2 itself is undefined.
    volume, buy = build(5)
    b1 = sh1_signals.flow_share(consecutive(5), volume, buy, 1, STEP)
    np.testing.assert_array_equal(b1, [0.5, 0.5, NAN, 0.5, 0.5])


def test_06e_open_time_that_goes_back_or_is_off_the_grid_is_refused() -> None:
    volume, buy = [4.0, 4.0, 4.0], [2.0, 2.0, 2.0]
    with pytest.raises(ValueError):  # time goes back: 0, 2, 1 steps
        sh1_signals.flow_share(grid(0, 2, 1), volume, buy, 1, STEP)
    with pytest.raises(ValueError):  # a repeated time is not strictly increasing
        sh1_signals.flow_share(grid(0, 1, 1), volume, buy, 1, STEP)
    with pytest.raises(ValueError):  # 2 steps plus 1 ms is off the grid
        sh1_signals.flow_share(np.array([0, STEP, 2 * STEP + 1], dtype=np.int64), volume, buy, 1, STEP)
    with pytest.raises(ValueError):  # times that are not integers
        sh1_signals.flow_share(np.array([0.0, 1.0, 2.0]) * STEP, volume, buy, 1, STEP)
    with pytest.raises(ValueError):  # a length that differs
        sh1_signals.flow_share(consecutive(3), [4.0, 4.0], buy, 1, STEP)
    for bad_k in (0, -1, True):
        with pytest.raises(ValueError):
            sh1_signals.flow_share(consecutive(3), volume, buy, bad_k, STEP)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        sh1_signals.flow_share(consecutive(3), volume, buy, 1, 0)


# 7. flow_quantiles_reference


def test_07_reference_quantiles_by_hand_on_a_window_of_4_with_a_minimum_of_2() -> None:
    b = np.array([8.0, 0.0, 12.0, 4.0, 100.0, NAN, NAN, NAN, 20.0, NAN])
    got = sh1_signals.flow_quantiles_reference(b, 4, 2, LEVELS)
    assert got.shape == (10, 3)
    # The linear rule: for m sorted values x0 to x(m-1) and a level q, h = q * (m - 1), the value is
    # x(floor h) + (h - floor h) * (x(floor h + 1) - x(floor h)).
    # t = 0 to 3: t is below the window of 4, undefined.
    # t = 4: window b0 to b3 = 8, 0, 12, 4, sorted 0, 4, 8, 12 (m = 4, h = 0.3, 1.5, 2.7):
    #   q10 = 0 + 0.3 * (4 - 0) = 1.2, q50 = 4 + 0.5 * (8 - 4) = 6, q90 = 8 + 0.7 * (12 - 8) = 10.8.
    #   b4 = 100 is far above every earlier value and is NOT in its own window, so these do not move.
    # t = 5: window b1 to b4 = 0, 12, 4, 100, sorted 0, 4, 12, 100:
    #   q10 = 0 + 0.3 * 4 = 1.2, q50 = 4 + 0.5 * (12 - 4) = 8, q90 = 12 + 0.7 * (100 - 12) = 73.6.
    # t = 6: window b2 to b5 = 12, 4, 100, NaN: one NaN, defined 4, 12, 100 (m = 3, h = 0.2, 1.0, 1.8):
    #   q10 = 4 + 0.2 * 8 = 5.6, q50 = 12, q90 = 12 + 0.8 * 88 = 82.4.
    # t = 7: window b3 to b6 = 4, 100, NaN, NaN: exactly two defined, which is at least 2 (m = 2, h = 0.1, 0.5, 0.9):
    #   q10 = 4 + 0.1 * 96 = 13.6, q50 = 4 + 0.5 * 96 = 52, q90 = 4 + 0.9 * 96 = 90.4.
    # t = 8: window b4 to b7 = 100, NaN, NaN, NaN: three NaN, one defined value, below 2, undefined.
    # t = 9: window b5 to b8 = NaN, NaN, NaN, 20: three NaN, one defined value, undefined.
    expected = np.array(
        [
            [NAN, NAN, NAN],
            [NAN, NAN, NAN],
            [NAN, NAN, NAN],
            [NAN, NAN, NAN],
            [1.2, 6.0, 10.8],
            [1.2, 8.0, 73.6],
            [5.6, 12.0, 82.4],
            [13.6, 52.0, 90.4],
            [NAN, NAN, NAN],
            [NAN, NAN, NAN],
        ]
    )
    np.testing.assert_allclose(got, expected, rtol=1e-12, atol=0.0)
    np.testing.assert_array_equal(np.isnan(got), np.isnan(expected))


def test_07b_the_value_of_the_bar_itself_is_not_in_its_own_window() -> None:
    base = np.array([8.0, 0.0, 12.0, 4.0, 100.0, NAN, NAN, NAN, 20.0, NAN])
    moved = base.copy()
    moved[4] = 1e9  # the row t = 4 reads b0 to b3 only
    a = sh1_signals.flow_quantiles_reference(base, 4, 2, LEVELS)
    c = sh1_signals.flow_quantiles_reference(moved, 4, 2, LEVELS)
    np.testing.assert_array_equal(a[4], c[4])
    np.testing.assert_array_equal(a[:5], c[:5])
    # The next row reads b4 and does move: its q90 is 12 + 0.7 * (1e9 - 12) against 73.6.
    assert c[5, 2] > 1e8
    assert a[5, 2] == pytest.approx(73.6)
    # The q90 of row 4 is below the largest earlier value (12), whatever b4 is.
    assert a[4, 2] < 12.0


def test_07c_the_reference_refuses_bad_arguments() -> None:
    b = np.arange(10, dtype=np.float64)
    with pytest.raises(ValueError):
        sh1_signals.flow_quantiles_reference(b, 4, 5, LEVELS)  # minimum above the window
    with pytest.raises(ValueError):
        sh1_signals.flow_quantiles_reference(b, 4, 0, LEVELS)
    with pytest.raises(ValueError):
        sh1_signals.flow_quantiles_reference(b, 0, 1, LEVELS)
    with pytest.raises(ValueError):
        sh1_signals.flow_quantiles_reference(b, 4, 2, (0.1, 1.5))
    with pytest.raises(ValueError):
        sh1_signals.flow_quantiles_reference(b, 4, 2, ())
    with pytest.raises(ValueError):
        sh1_signals.flow_quantiles_reference(np.array([1.0, float("inf"), 2.0]), 1, 1, LEVELS)
    with pytest.raises(ValueError):
        sh1_signals.flow_quantiles_reference(b.reshape(2, 5), 4, 2, LEVELS)


def test_07d_levels_that_are_not_strictly_increasing_are_refused() -> None:
    # (0.9, 0.5, 0.1) would swap the long and the short side of a flow entry without an error, and (0.1, 0.1, 0.9)
    # repeats a level.
    b = np.arange(40, dtype=np.float64)
    frame = drawn_frame(np.random.default_rng(45112), 100)
    for levels in ((0.9, 0.5, 0.1), (0.1, 0.1, 0.9), (0.5, 0.1)):
        with pytest.raises(ValueError, match="strictly increasing"):
            sh1_signals.flow_quantiles(b, 16, 8, levels)
        with pytest.raises(ValueError, match="strictly increasing"):
            sh1_signals.flow_quantiles_reference(b, 16, 8, levels)
        with pytest.raises(ValueError, match="strictly increasing"):
            sh1_signals.entry_state("tb1c", step_ms=STEP, window=16, min_defined=8, levels=levels, **frame)
    # The declared levels and a single level are still accepted.
    assert sh1_signals.flow_quantiles(b, 16, 8, LEVELS).shape == (40, 3)
    assert sh1_signals.flow_quantiles(b, 16, 8, (0.5,)).shape == (40, 1)


# 8. flow_quantiles against the reference, bit for bit


def drawn_share(rng: np.random.Generator, n: int) -> np.ndarray:
    """A share in (0, 1) with about 7 to 8 percent NaN, in runs of 2 to 9 rows and in single rows, and two blocks."""
    b = rng.uniform(0.0, 1.0, n)
    starts = rng.integers(0, n - 10, size=25)
    lengths = rng.integers(2, 10, size=25)
    for start, length in zip(starts, lengths, strict=True):
        b[start : start + length] = NAN
    b[rng.random(n) < 0.015] = NAN
    # Two blocks that leave a window of 16 with 12 NaN of 16 (undefined at a minimum of 8) and a window of 64 with
    # 40 NaN of 64 (undefined at a minimum of 32), whatever the draw gave.
    b[1000:1012] = NAN
    b[2000:2040] = NAN
    return b


@pytest.mark.parametrize(
    ("window", "chunk_rows"),
    [
        (16, 5),  # smaller than the window
        (16, 7),
        (16, 16),  # equal to the window
        (16, 17),  # not a divisor of the 2,984 rows
        (16, 1000),
        (16, 1),  # every row is its own chunk
        (16, 2983),  # 2,984 rows: the last chunk holds one row
        (64, 7),
        (64, 33),
        (64, 64),  # equal to the window
        (64, 100),
        (64, 2935),  # 2,936 rows: the last chunk holds one row
        (64, 5000),  # larger than the frame
    ],
)
def test_08_fast_quantiles_equal_the_reference_bit_for_bit(window: int, chunk_rows: int) -> None:
    n = 3000
    b = drawn_share(np.random.default_rng(45101), n)
    minimum = window // 2
    ref = sh1_signals.flow_quantiles_reference(b, window, minimum, LEVELS)
    fast = sh1_signals.flow_quantiles(b, window, minimum, LEVELS, chunk_rows=chunk_rows)
    assert fast.shape == (n, 3)
    assert fast.dtype == np.float64
    assert np.array_equal(fast, ref, equal_nan=True)
    # The comparison is not vacuous: rows with a NaN in the window that are still defined, and rows left undefined.
    nan_in_window = [int(np.isnan(b[t - window : t]).sum()) for t in range(window, n)]
    assert sum(1 for c in nan_in_window if 0 < c <= window - minimum) > 10
    assert sum(1 for c in nan_in_window if c > window - minimum) > 0
    assert np.isnan(fast[:window]).all()
    assert np.isfinite(fast[window:, 0]).sum() > 1000


def test_08b_fast_quantiles_with_no_nan_and_with_nothing_but_nan() -> None:
    n = 3000
    clean = np.random.default_rng(45102).uniform(0.0, 1.0, n)
    for window in (16, 64):
        for chunk_rows in (5, window, 17, 4096):
            ref = sh1_signals.flow_quantiles_reference(clean, window, window // 2, LEVELS)
            fast = sh1_signals.flow_quantiles(clean, window, window // 2, LEVELS, chunk_rows=chunk_rows)
            assert np.array_equal(fast, ref, equal_nan=True)
            assert np.isfinite(fast[window:]).all()
    everything_missing = np.full(n, NAN)
    fast = sh1_signals.flow_quantiles(everything_missing, 16, 8, LEVELS, chunk_rows=9)
    assert fast.shape == (n, 3)
    assert np.isnan(fast).all()
    assert np.array_equal(fast, sh1_signals.flow_quantiles_reference(everything_missing, 16, 8, LEVELS), equal_nan=True)


def test_08c_fast_quantiles_with_ties_and_with_short_frames() -> None:
    rng = np.random.default_rng(45103)
    ties = rng.integers(0, 4, size=600).astype(np.float64)  # only the values 0, 1, 2, 3
    ties[rng.random(600) < 0.05] = NAN
    ref = sh1_signals.flow_quantiles_reference(ties, 16, 8, LEVELS)
    fast = sh1_signals.flow_quantiles(ties, 16, 8, LEVELS, chunk_rows=50)
    assert np.array_equal(fast, ref, equal_nan=True)
    # A frame no longer than the window has no defined row: t < window for every t.
    for n in (0, 1, 15, 16):
        short = np.linspace(0.0, 1.0, n)
        out = sh1_signals.flow_quantiles(short, 16, 8, LEVELS)
        assert out.shape == (n, 3)
        assert np.isnan(out).all()
    # One row more than the window: only the last row is defined.
    b = np.arange(17, dtype=np.float64)
    out = sh1_signals.flow_quantiles(b, 16, 8, LEVELS)
    # t = 16 reads b0 to b15 = 0 to 15 (m = 16, h = q * 15 = 1.5, 7.5, 13.5, and the value x(i) is i), so
    # q10 = 1.5, q50 = 7.5, q90 = 13.5.
    np.testing.assert_allclose(out[16], [1.5, 7.5, 13.5], rtol=1e-12)
    assert np.isnan(out[:16]).all()


def test_08d_fast_quantiles_at_the_declared_window_with_no_nan_and_with_a_run_of_20_nan() -> None:
    window, minimum = sh1_declaration.FLOW_WINDOW, sh1_declaration.FLOW_MIN_DEFINED
    b = np.random.default_rng(45104).uniform(0.0, 1.0, 5000)
    ref = sh1_signals.flow_quantiles_reference(b, window, minimum, LEVELS)
    for chunk_rows in (sh1_signals.QUANTILE_CHUNK_ROWS, 1000):
        fast = sh1_signals.flow_quantiles(b, window, minimum, LEVELS, chunk_rows=chunk_rows)
        assert np.array_equal(fast, ref, equal_nan=True)
    assert np.isnan(ref[:window]).all()
    assert np.isfinite(ref[window:]).all()
    # One run of 20 NaN: 20 of 2,016 is far below the 1,008 needed, so every row stays defined, and the rows whose
    # window holds the run go through the per-row call.
    holed = b.copy()
    holed[3000:3020] = NAN
    ref = sh1_signals.flow_quantiles_reference(holed, window, minimum, LEVELS)
    for chunk_rows in (sh1_signals.QUANTILE_CHUNK_ROWS, 1000):
        fast = sh1_signals.flow_quantiles(holed, window, minimum, LEVELS, chunk_rows=chunk_rows)
        assert np.array_equal(fast, ref, equal_nan=True)
    assert np.isfinite(ref[window:]).all()
    # The row 3020 reads b1004 to b3019: it holds the whole run, so it differs from the row of the clean array.
    clean_ref = sh1_signals.flow_quantiles_reference(b, window, minimum, LEVELS)
    assert not np.array_equal(ref[3020], clean_ref[3020])


def test_08e_flow_quantiles_refuses_a_bad_chunk() -> None:
    b = np.arange(40, dtype=np.float64)
    for bad in (0, -3, True, 2.5):
        with pytest.raises(ValueError):
            sh1_signals.flow_quantiles(b, 16, 8, LEVELS, chunk_rows=bad)  # type: ignore[arg-type]


# 9. flow_state


def test_09_flow_state_conditions_strictness_and_the_fade_mirror() -> None:
    # Eight bars, q10 = 0.2, q50 = 0.5, q90 = 0.8 on every bar except row 6, whose q90 is NaN.
    #   row  b     what it tests
    #   0    0.9   above q90
    #   1    0.8   equal to q90: strict, so not above it
    #   2    0.5   equal to q50: an exit holds with <= and >=
    #   3    0.2   equal to q10: strict, so not below it
    #   4    0.1   below q10
    #   5    NaN   no b: nothing is defined
    #   6    0.9   a quantile is NaN: nothing is defined, although b >= q50 would hold
    #   7    0.6   between q50 and q90
    b = np.array([0.9, 0.8, 0.5, 0.2, 0.1, NAN, 0.9, 0.6])
    q = np.tile(np.array([0.2, 0.5, 0.8]), (8, 1))
    q[6, 2] = NAN
    # Continuation (tb1c): long b > q90, short b < q10, exit_long b <= q50, exit_short b >= q50.
    #   long:       row 0 only (0.9 > 0.8)                           -> TFFFFFFF
    #   short:      row 4 only (0.1 < 0.2)                           -> FFFFTFFF
    #   exit_long:  rows 2, 3, 4 (0.5, 0.2, 0.1 are <= 0.5)          -> FFTTTFFF
    #   exit_short: rows 0, 1, 2, 7 (0.9, 0.8, 0.5, 0.6 are >= 0.5)  -> TTTFFFFT
    cont = sh1_signals.flow_state("tb1c", b, q)
    np.testing.assert_array_equal(cont.defined, flags("TTTTTFFT"))
    np.testing.assert_array_equal(cont.long, flags("TFFFFFFF"))
    np.testing.assert_array_equal(cont.short, flags("FFFFTFFF"))
    np.testing.assert_array_equal(cont.exit_long, flags("FFTTTFFF"))
    np.testing.assert_array_equal(cont.exit_short, flags("TTTFFFFT"))
    assert cont.first_defined == 0
    # Fade (tb1f): long b < q10, short b > q90, exit_long b >= q50, exit_short b <= q50.
    #   long:       row 4                -> FFFFTFFF (the continuation's short)
    #   short:      row 0                -> TFFFFFFF (the continuation's long)
    #   exit_long:  rows 0, 1, 2, 7      -> TTTFFFFT (the continuation's exit_short)
    #   exit_short: rows 2, 3, 4         -> FFTTTFFF (the continuation's exit_long)
    fade = sh1_signals.flow_state("tb1f", b, q)
    np.testing.assert_array_equal(fade.defined, flags("TTTTTFFT"))
    np.testing.assert_array_equal(fade.long, flags("FFFFTFFF"))
    np.testing.assert_array_equal(fade.short, flags("TFFFFFFF"))
    np.testing.assert_array_equal(fade.exit_long, flags("TTTFFFFT"))
    np.testing.assert_array_equal(fade.exit_short, flags("FFTTTFFF"))
    # The fade's exits are the continuation's exits swapped between long and short, whatever k is.
    np.testing.assert_array_equal(fade.exit_long, cont.exit_short)
    np.testing.assert_array_equal(fade.exit_short, cont.exit_long)
    other = sh1_signals.flow_state("tb12f", b, q)
    for name in STATE_FIELDS:
        np.testing.assert_array_equal(getattr(other, name), getattr(fade, name))
    for state in (cont, fade):
        for name in STATE_FIELDS:
            assert getattr(state, name).dtype == bool
        for name in ("long", "short", "exit_long", "exit_short"):
            assert not (getattr(state, name) & ~state.defined).any()


def test_09b_first_defined_and_refusals() -> None:
    q = np.tile(np.array([0.2, 0.5, 0.8]), (3, 1))
    # Row 0 has no b, so the first defined row is 1.
    assert sh1_signals.flow_state("tb1c", np.array([NAN, 0.5, 0.5]), q).first_defined == 1
    # Nothing is defined: first_defined is None.
    nothing = sh1_signals.flow_state("tb1c", np.array([NAN, NAN, NAN]), q)
    assert nothing.first_defined is None
    assert not nothing.defined.any()
    with pytest.raises(ValueError):
        sh1_signals.flow_state("tsm3", np.array([0.5, 0.5, 0.5]), q)
    with pytest.raises(ValueError):
        sh1_signals.flow_state("tb1c", np.array([0.5, 0.5, 0.5]), q[:, :2])  # two columns, not three
    with pytest.raises(ValueError):
        sh1_signals.flow_state("tb1c", np.array([0.5, 0.5]), q)  # a different length


# 10. zscore_chunked


@pytest.mark.parametrize("window", [48, 288])
def test_10_chunked_zscore_equals_t1_bit_for_bit(window: int) -> None:
    close = 100.0 * np.exp(np.cumsum(0.01 * np.random.default_rng(45105).standard_normal(5000)))
    close[1000:1400] = 50.0  # a constant stretch of 400 rows, longer than either window
    expected = t1_signals.zscore(close, window)
    # Rows whose whole window lies in the stretch are NaN: t - (window - 1) >= 1000 up to row 1399.
    assert np.isnan(expected[1300:1400]).all()
    assert np.isfinite(expected[2000:]).all()
    # Chunks are counted from row 0: with 4,999 the last chunk fills one row, with 1 every row is its own chunk.
    for chunk_rows in (1, 100, 288, 1000, 4999, 16384):
        got = sh1_signals.zscore_chunked(close, window, chunk_rows)
        assert got.shape == expected.shape
        assert np.array_equal(got, expected, equal_nan=True), chunk_rows
    assert np.array_equal(sh1_signals.zscore_chunked(close, window), expected, equal_nan=True)


def test_10b_chunked_zscore_on_short_series_and_bad_arguments() -> None:
    rng = np.random.default_rng(45106)
    # A series shorter than the window: every row is NaN, as in T1.
    short = 100.0 + rng.standard_normal(30)
    got = sh1_signals.zscore_chunked(short, 48, 7)
    assert got.shape == (30,)
    assert np.isnan(got).all()
    assert np.array_equal(got, t1_signals.zscore(short, 48), equal_nan=True)
    # Exactly one window: only the last row is defined.
    exact = 100.0 + rng.standard_normal(48)
    got = sh1_signals.zscore_chunked(exact, 48, 10)
    assert np.isnan(got[:47]).all()
    assert np.isfinite(got[47])
    assert np.array_equal(got, t1_signals.zscore(exact, 48), equal_nan=True)
    assert sh1_signals.ZSCORE_CHUNK_ROWS == 16384
    assert inspect.signature(sh1_signals.zscore_chunked).parameters["chunk_rows"].default == 16384
    for bad_chunk in (0, -1, True):
        with pytest.raises(ValueError):
            sh1_signals.zscore_chunked(exact, 48, bad_chunk)  # type: ignore[arg-type]
    for bad_window in (1, 0, True):
        with pytest.raises(ValueError):
            sh1_signals.zscore_chunked(exact, bad_window, 10)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        sh1_signals.zscore_chunked(np.array([1.0, NAN, 3.0]), 2, 10)


# 11. entry_state


def test_11_price_entries_equal_t1_array_by_array() -> None:
    frame = drawn_frame(np.random.default_rng(45107), 400)
    for entry_id in ("tsm12", "don48", "zs48-2"):
        got = sh1_signals.entry_state(entry_id, step_ms=STEP, **frame)
        want = t1_signals.entry_state(entry_id, frame["high"], frame["low"], frame["close"])
        assert_same_state(got, want)
        assert got.defined.any()
    # Not vacuous: a 12-bar return has both signs and a z-score crosses zero in 400 bars of a random walk, and the
    # momentum and the breakout trigger on at least one side.
    for entry_id in ("tsm12", "zs48-2"):
        state = sh1_signals.entry_state(entry_id, step_ms=STEP, **frame)
        assert state.exit_long.any()
        assert state.exit_short.any()
    for entry_id in ("tsm12", "don48"):
        state = sh1_signals.entry_state(entry_id, step_ms=STEP, **frame)
        assert (state.long | state.short).any()
    # The first defined rows are the warm-ups of T1: tsm12 from 12, don48 from 48, zs48-2 from 47.
    assert sh1_signals.entry_state("tsm12", step_ms=STEP, **frame).first_defined == 12
    assert sh1_signals.entry_state("don48", step_ms=STEP, **frame).first_defined == 48
    assert sh1_signals.entry_state("zs48-2", step_ms=STEP, **frame).first_defined == 47


@pytest.mark.parametrize(("entry_id", "k"), [("tb1c", 1), ("tb12c", 12), ("tb1f", 1), ("tb12f", 12)])
def test_11b_flow_entries_equal_flow_state_of_quantiles_of_share(entry_id: str, k: int) -> None:
    # A frame of 400 rows with two gaps in open_time (3 missing bars before rows 120 and 260), window 16, minimum 8.
    frame = drawn_frame(np.random.default_rng(45108), 400, gaps=(120, 260))
    got = sh1_signals.entry_state(entry_id, step_ms=STEP, window=16, min_defined=8, **frame)
    share = sh1_signals.flow_share(frame["open_time"], frame["volume"], frame["taker_buy"], k, STEP)
    quantiles = sh1_signals.flow_quantiles(share, 16, 8, sh1_declaration.FLOW_LEVELS)
    want = sh1_signals.flow_state(entry_id, share, quantiles)
    assert_same_state(got, want)
    assert got.long.any()
    assert got.short.any()
    assert got.exit_long.any()
    assert got.exit_short.any()
    # The k of the id is the k of the share: the same call at the other k gives another state.
    other_k = 12 if k == 1 else 1
    other_share = sh1_signals.flow_share(frame["open_time"], frame["volume"], frame["taker_buy"], other_k, STEP)
    other = sh1_signals.flow_state(
        entry_id, other_share, sh1_signals.flow_quantiles(other_share, 16, 8, sh1_declaration.FLOW_LEVELS)
    )
    assert not all(np.array_equal(getattr(got, name), getattr(other, name)) for name in STATE_FIELDS)


def test_11c_defaults_of_the_entry_point_are_the_declaration() -> None:
    assert sh1_declaration.FLOW_WINDOW == 2016
    assert sh1_declaration.FLOW_MIN_DEFINED == 1008
    assert sh1_declaration.FLOW_LEVELS == (0.1, 0.5, 0.9)
    params = inspect.signature(sh1_signals.entry_state).parameters
    assert params["window"].default == sh1_declaration.FLOW_WINDOW
    assert params["min_defined"].default == sh1_declaration.FLOW_MIN_DEFINED
    assert params["levels"].default == sh1_declaration.FLOW_LEVELS
    assert params["quantile_chunk_rows"].default == sh1_signals.QUANTILE_CHUNK_ROWS
    assert params["zscore_chunk_rows"].default == sh1_signals.ZSCORE_CHUNK_ROWS
    # The chunk of the quantiles: 2,048 windows of 2,016 float64 values are 2,048 * 2,016 * 8 = 33,030,144 bytes, and
    # three such arrays are 99,090,432 bytes, below 128 MB = 134,217,728 bytes.
    assert sh1_signals.QUANTILE_CHUNK_ROWS * sh1_declaration.FLOW_WINDOW * 8 * 3 == 99_090_432
    assert sh1_signals.QUANTILE_CHUNK_ROWS * sh1_declaration.FLOW_WINDOW * 8 * 3 < 128 * 1024 * 1024


def test_11d_entry_point_refuses_other_ids_and_unequal_arrays() -> None:
    frame = drawn_frame(np.random.default_rng(45109), 100)
    for bad in ("ma10-50", "rsi14-20", "xyz", "tb0c", "tb3x", ""):
        with pytest.raises(ValueError):
            sh1_signals.entry_state(bad, step_ms=STEP, **frame)
    short = dict(frame)
    short["volume"] = frame["volume"][:99]
    with pytest.raises(ValueError):
        sh1_signals.entry_state("tb1c", step_ms=STEP, window=16, min_defined=8, **short)
    # A flow id passed with a quantile array of another width is refused by flow_state.
    with pytest.raises(ValueError):
        sh1_signals.entry_state("tb1c", step_ms=STEP, window=16, min_defined=8, levels=(0.1, 0.9), **frame)


# 12. Point in time


@pytest.mark.parametrize(
    ("entry_id", "options"),
    [
        ("tsm3", {}),
        ("don12", {}),
        ("zs48-2", {"zscore_chunk_rows": 64}),
        ("tb1c", {"window": 16, "min_defined": 8, "quantile_chunk_rows": 50}),
        ("tb12f", {"window": 16, "min_defined": 8, "quantile_chunk_rows": 50}),
    ],
)
def test_12_nothing_from_row_300_on_moves_a_row_before_it(entry_id: str, options: dict[str, int]) -> None:
    before = drawn_frame(np.random.default_rng(45110), 400, gaps=(100, 200))
    other = drawn_frame(np.random.default_rng(45111), 400, gaps=(350,))
    after = {name: values.copy() for name, values in before.items()}
    for name in ("high", "low", "close", "volume", "taker_buy"):
        after[name][300:] = other[name][300:]
    # The times from row 300 on move later by 7, 14, 21, ... bars: still strictly increasing multiples of the step.
    after["open_time"][300:] = before["open_time"][300:] + STEP * 7 * (np.arange(100) + 1)
    state_before = sh1_signals.entry_state(entry_id, step_ms=STEP, **options, **before)
    state_after = sh1_signals.entry_state(entry_id, step_ms=STEP, **options, **after)
    for name in STATE_FIELDS:
        np.testing.assert_array_equal(getattr(state_before, name)[:300], getattr(state_after, name)[:300])
    # Not vacuous: the first 300 rows are defined and hold conditions, and the rows from 300 on do change.
    assert state_before.defined[:300].any()
    assert any(getattr(state_before, name)[:300].any() for name in STATE_FIELDS[1:])
    assert any(
        not np.array_equal(getattr(state_before, name)[300:], getattr(state_after, name)[300:]) for name in STATE_FIELDS
    )


# 13. The sources


TESTS_DIR = Path(__file__).resolve().parent
MODULE_FILES = (Path(sh1_declaration.__file__), Path(sh1_signals.__file__))
TEST_FILES = (TESTS_DIR / "test_sandbox_sh1_declaration.py", TESTS_DIR / "test_sandbox_sh1_signals.py")
# Pieces are joined so that this file does not hold the text it looks for.
FORBIDDEN_IN_MODULES = ("default" + "_rng", "random" + ".", "np" + ".random", "open" + "(", "read" + "_", "Path" + "(")
RESERVED_SEEDS = re.compile(r"2027026[1-4]|51519[1]")
RNG_CALL = re.compile("default" + "_rng" + r"\(([^()]*)\)")


def test_13_modules_draw_nothing_and_read_no_file() -> None:
    for path in MODULE_FILES:
        source = path.read_text(encoding="utf-8")
        for token in FORBIDDEN_IN_MODULES:
            assert token not in source, (path.name, token)
        # The reserved seeds live as named constants in the declaration module only.
        if path.name == "sh1_signals.py":
            assert RESERVED_SEEDS.search(source) is None


def test_13b_test_seeds_are_45100_to_45199_and_the_reserved_ones_are_only_compared() -> None:
    calls = 0
    for path in TEST_FILES:
        source = path.read_text(encoding="utf-8")
        for match in RNG_CALL.finditer(source):
            argument = match.group(1).strip()
            assert re.fullmatch(r"[0-9]+", argument), (path.name, argument)
            assert 45100 <= int(argument) <= 45199, (path.name, argument)
            calls += 1
    assert calls >= 10
    signals_source = TEST_FILES[1].read_text(encoding="utf-8")
    assert RESERVED_SEEDS.search(signals_source) is None
    # In the declaration test each of the five literals sits on a line that is only a comparison with a named constant.
    declaration_source = TEST_FILES[0].read_text(encoding="utf-8")
    lines_with_a_reserved_seed = [line for line in declaration_source.splitlines() if RESERVED_SEEDS.search(line)]
    assert len(lines_with_a_reserved_seed) == 5
    for line in lines_with_a_reserved_seed:
        assert re.fullmatch(r"\s*assert [a-z_]+\.[A-Z_]+ == [0-9]+", line), line


def test_14_modules_carry_the_sandbox_marking() -> None:
    for module in (sh1_declaration, sh1_signals):
        assert module.__doc__ is not None
        assert "SANDBOX, exploration, no claim" in module.__doc__
