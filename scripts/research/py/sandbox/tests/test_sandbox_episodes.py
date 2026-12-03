"""Tests for sandbox.episodes definitions D1 to D5."""

from __future__ import annotations

import math
import warnings
from collections.abc import Sequence

import numpy as np
import pandas as pd
import pytest

from sandbox.causality import CausalCase, check_causal
from sandbox.episodes import (
    D1_K,
    D2_N,
    D4_N,
    D5_W,
    EPISODE_COLUMNS,
    NO_BAR,
    all_episodes,
    atr_prev,
    channel_breakout,
    directional_change,
    known_states,
    momentum_burst,
    slope_state,
    trend_scan,
    validate_bars,
    wilder_atr,
)

T0 = 1_704_067_200_000
HOUR_MS = 3_600_000


def _make_bars(
    closes: Sequence[float] | np.ndarray,
    *,
    high_offset: float = 0.5,
    low_offset: float = 0.5,
) -> pd.DataFrame:
    c = np.asarray(closes, dtype=np.float64)
    n = len(c)
    open_time = T0 + np.arange(n, dtype=np.int64) * HOUR_MS
    return pd.DataFrame(
        {
            "openTime": open_time,
            "open": c.copy(),
            "high": c + high_offset,
            "low": c - low_offset,
            "close": c.copy(),
        }
    )


def _d1_test2_bars() -> pd.DataFrame:
    closes = [100.0] * 30 + [105.0, 110.0, 104.0, 98.0, 105.0, 112.0]
    return _make_bars(closes)


def _assert_episode_dtypes(df: pd.DataFrame) -> None:
    assert tuple(df.columns) == EPISODE_COLUMNS
    assert pd.api.types.is_string_dtype(df["definition"].dtype)
    assert df["definition"].dtype != np.dtype("object")
    int_cols = ("parameter", "sign", "startIdx", "knownIdx", "endIdx", "tStart", "tKnown", "tEnd", "bars", "year")
    for col in int_cols:
        assert df[col].dtype == np.dtype("int64")
    assert df["complete"].dtype == np.dtype("bool")
    for col in ("sizeLog", "sizeAtr", "mfeAtr", "maeAtr"):
        assert df[col].dtype == np.dtype("float64")


def test_wilder_atr_and_atr_prev() -> None:
    high = np.array([12.0, 15.0, 14.0, 16.0, 16.0], dtype=np.float64)
    low = np.array([10.0, 12.0, 8.0, 11.0, 14.0], dtype=np.float64)
    close = np.array([11.0, 14.0, 9.0, 15.0, 15.0], dtype=np.float64)

    # True ranges are [2.0, 4.0, 6.0, 7.0, 2.0], giving exact Wilder ATR values [nan, nan, 4.0, 5.0, 4.0].
    atr = wilder_atr(high, low, close, n=3)
    assert np.isnan(atr[:2]).all()
    np.testing.assert_allclose(atr[2:], np.array([4.0, 5.0, 4.0]), rtol=0.0, atol=1e-15)

    bars = pd.DataFrame(
        {
            "openTime": T0 + np.arange(5, dtype=np.int64) * HOUR_MS,
            "open": close.copy(),
            "high": high,
            "low": low,
            "close": close,
        }
    )
    prev = atr_prev(bars, n=3)
    assert np.isnan(prev[:3]).all()
    np.testing.assert_allclose(prev[3:], np.array([4.0, 5.0]), rtol=0.0, atol=1e-15)

    short_atr = wilder_atr(high[:2], low[:2], close[:2], n=3)
    assert len(short_atr) == 2
    assert np.isnan(short_atr).all()


def test_d1_directional_change_legs() -> None:
    bars = _d1_test2_bars()
    df = directional_change(bars, HOUR_MS, k=2)
    rows = [tuple(row) for row in df[["sign", "startIdx", "knownIdx", "endIdx", "complete"]].itertuples(index=False)]
    assert rows == [
        (1, 20, 30, 31, True),
        (-1, 31, 32, 33, True),
        (1, 33, 34, 35, False),
    ]
    assert list(df["definition"]) == ["D1", "D1", "D1"]
    assert list(df["parameter"]) == [2, 2, 2]
    assert list(df["tStart"]) == [T0 + 20 * HOUR_MS, T0 + 31 * HOUR_MS, T0 + 33 * HOUR_MS]
    assert list(df["tKnown"]) == [T0 + 31 * HOUR_MS, T0 + 33 * HOUR_MS, T0 + 35 * HOUR_MS]
    assert list(df["tEnd"]) == [T0 + 31 * HOUR_MS, T0 + 33 * HOUR_MS, T0 + 35 * HOUR_MS]
    assert list(df["bars"]) == [12, 3, 3]
    assert list(df["year"]) == [2024, 2024, 2024]


def test_d1_sizes() -> None:
    bars = _d1_test2_bars()
    df = directional_change(bars, HOUR_MS, k=2)
    prev = atr_prev(bars)
    a31 = prev[31]
    leg = df.iloc[1]

    assert leg["sizeLog"] == pytest.approx(math.log(98.0 / 110.0), rel=0.0, abs=1e-15)
    assert leg["sizeAtr"] == pytest.approx((98.0 - 110.0) / a31, rel=0.0, abs=1e-15)
    assert leg["mfeAtr"] == pytest.approx((104.0 - 97.5) / a31, rel=0.0, abs=1e-15)
    assert leg["maeAtr"] == pytest.approx((98.5 - 104.0) / a31, rel=0.0, abs=1e-15)


def test_d2_channel_breakout() -> None:
    closes = [100.0 + i for i in range(41)] + [100.0] * 10
    bars = _make_bars(closes)
    df = channel_breakout(bars, HOUR_MS, n=20)
    rows = [tuple(row) for row in df[["sign", "startIdx", "knownIdx", "endIdx", "complete"]].itertuples(index=False)]
    assert rows == [
        (1, 20, 20, 41, True),
        (-1, 41, 41, 50, False),
    ]

    df_prefix = channel_breakout(bars.iloc[:41].copy(), HOUR_MS, n=20)
    prefix_rows = [
        tuple(row) for row in df_prefix[["sign", "startIdx", "knownIdx", "endIdx", "complete"]].itertuples(index=False)
    ]
    assert prefix_rows == [(1, 20, 20, 40, False)]


def test_d3_trend_scan() -> None:
    bars = _make_bars([100.0 * (1.01**i) for i in range(60)])
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        df = trend_scan(bars, HOUR_MS)

    assert len(df) == 1
    row = df.iloc[0]
    assert row["definition"] == "D3"
    assert row["parameter"] == 0
    assert row["sign"] == 1
    assert row["startIdx"] == 0
    assert row["endIdx"] == 50
    assert row["knownIdx"] == NO_BAR
    assert row["tKnown"] == NO_BAR
    assert bool(row["complete"]) is False
    assert row["bars"] == 51
    assert np.isnan(row["mfeAtr"])
    assert np.isnan(row["maeAtr"])

    flat_bars = _make_bars([100.0] * 60)
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        flat_df = trend_scan(flat_bars, HOUR_MS)
    assert flat_df.empty
    _assert_episode_dtypes(flat_df)


def test_d4_slope_state() -> None:
    bars = _make_bars([100.0 + i for i in range(60)])
    df = slope_state(bars, HOUR_MS, n=20)
    rows = [tuple(row) for row in df[["sign", "startIdx", "knownIdx", "endIdx", "complete"]].itertuples(index=False)]
    assert rows == [(1, 24, 24, 59, False)]


def test_d5_momentum_burst_single_jump() -> None:
    bars = _make_bars([100.0] * 280 + [110.0] * 20)

    df1, missing1 = momentum_burst(bars, HOUR_MS, w=1)
    assert missing1 == 251
    rows1 = [tuple(row) for row in df1[["sign", "startIdx", "knownIdx", "endIdx", "complete"]].itertuples(index=False)]
    assert rows1 == [(1, 280, 280, 280, True)]
    assert df1.iloc[0]["sizeLog"] == pytest.approx(math.log(1.1), rel=0.0, abs=1e-15)

    df3, missing3 = momentum_burst(bars, HOUR_MS, w=3)
    assert missing3 == 253
    rows3 = [tuple(row) for row in df3[["sign", "startIdx", "knownIdx", "endIdx", "complete"]].itertuples(index=False)]
    assert rows3 == [(1, 278, 280, 282, True)]
    assert df3.iloc[0]["sizeLog"] == pytest.approx(math.log(1.1), rel=0.0, abs=1e-15)


def test_d5_consecutive_triggers_chained() -> None:
    bars = _make_bars([100.0] * 280 + [110.0] + [121.0] * 19)
    df, _ = momentum_burst(bars, HOUR_MS, w=1)
    rows = [tuple(row) for row in df[["sign", "startIdx", "knownIdx", "endIdx", "complete"]].itertuples(index=False)]
    assert rows == [(1, 280, 280, 281, True)]


def test_flat_zero_range_no_episodes() -> None:
    bars = _make_bars([100.0] * 300, high_offset=0.0, low_offset=0.0)
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        for k in D1_K:
            assert directional_change(bars, HOUR_MS, k).empty
        for n in D2_N:
            assert channel_breakout(bars, HOUR_MS, n).empty
        for n in D4_N:
            assert slope_state(bars, HOUR_MS, n).empty
        for w in D5_W:
            df, _ = momentum_burst(bars, HOUR_MS, w)
            assert df.empty


def test_causality() -> None:
    rng = np.random.default_rng(42)
    closes = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.015, size=700)))
    bars = _make_bars(closes)

    full_eps, _ = all_episodes(bars, HOUR_MS)
    causal_cols = ["definition", "parameter", "sign", "startIdx", "knownIdx"]

    for cut in (350, 525, 650):
        full_sub = full_eps[(full_eps["definition"] != "D3") & (full_eps["knownIdx"] < cut)]
        full_set = {tuple(row) for row in full_sub[causal_cols].itertuples(index=False)}

        cut_eps, _ = all_episodes(bars.iloc[:cut].copy(), HOUR_MS)
        cut_sub = cut_eps[(cut_eps["definition"] != "D3") & (cut_eps["knownIdx"] < cut)]
        cut_set = {tuple(row) for row in cut_sub[causal_cols].itertuples(index=False)}

        assert len(full_set) > 0
        assert full_set == cut_set

    check_causal(CausalCase("known_states", lambda frame: known_states(frame, HOUR_MS), bars))


def test_planted_trend() -> None:
    rng = np.random.default_rng(7)
    log_ret = rng.normal(0.0, 0.001, size=700)
    log_ret[450:510] += 0.01
    closes = 100.0 * np.exp(np.cumsum(log_ret))
    bars = _make_bars(closes)

    eps, _ = all_episodes(bars, HOUR_MS)
    targets = [("D1", 4), ("D2", 20), ("D3", 0), ("D4", 20), ("D5", 6)]
    for defn, param in targets:
        sub = eps[(eps["definition"] == defn) & (eps["parameter"] == param) & (eps["sign"] == 1)]
        overlaps = ((sub["startIdx"] <= 509) & (sub["endIdx"] >= 450)).any()
        assert overlaps, f"expected sign +1 overlap with [450, 509] for {(defn, param)}"


def test_all_episodes_schema_sorting_empty_and_validate_bars() -> None:
    rng = np.random.default_rng(7)
    log_ret = rng.normal(0.0, 0.001, size=700)
    log_ret[450:510] += 0.01
    bars = _make_bars(100.0 * np.exp(np.cumsum(log_ret)))

    df, missing = all_episodes(bars, HOUR_MS)
    assert not df.empty
    _assert_episode_dtypes(df)
    assert df.index.equals(pd.RangeIndex(len(df)))
    pairs = list(zip(df["definition"].tolist(), df["parameter"].tolist(), strict=True))
    assert pairs == sorted(pairs)
    assert set(df["definition"].unique()) == {"D1", "D2", "D3", "D4", "D5"}
    assert missing == {1: 251, 3: 253, 6: 256}

    empty_bars = _make_bars([])
    validate_bars(empty_bars)
    empty_df, empty_missing = all_episodes(empty_bars, HOUR_MS)
    assert empty_df.empty
    _assert_episode_dtypes(empty_df)
    assert empty_missing == {w: 0 for w in D5_W}

    bad_equal_time = _make_bars([100.0, 101.0])
    bad_equal_time.loc[1, "openTime"] = bad_equal_time.loc[0, "openTime"]
    with pytest.raises(ValueError):
        validate_bars(bad_equal_time)

    bad_decreasing_time = _make_bars([100.0, 101.0])
    bad_decreasing_time.loc[1, "openTime"] = bad_decreasing_time.loc[0, "openTime"] - HOUR_MS
    with pytest.raises(ValueError):
        validate_bars(bad_decreasing_time)

    bad_negative_price = _make_bars([100.0, 101.0])
    bad_negative_price.loc[1, "close"] = -1.0
    with pytest.raises(ValueError):
        validate_bars(bad_negative_price)

    bad_high_below_close = _make_bars([100.0, 101.0])
    bad_high_below_close.loc[1, "high"] = bad_high_below_close.loc[1, "close"] - 0.1
    with pytest.raises(ValueError):
        validate_bars(bad_high_below_close)
