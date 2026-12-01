"""Tests for sandbox.causality look-ahead checks."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from sandbox.causality import CausalCase, CausalityError, check_all, check_causal

T0 = 1_700_000_000_000
HOUR_MS = 3_600_000


def _make_frame() -> pd.DataFrame:
    rng = np.random.default_rng(123)
    n = 40
    open_time = T0 + np.arange(n, dtype=np.int64) * HOUR_MS
    close = 100.0 + np.cumsum(rng.normal(0.0, 1.0, size=n))
    volume = rng.uniform(10.0, 500.0, size=n)
    trades = rng.integers(5, 100, size=n, dtype=np.int64)
    flag = rng.integers(0, 2, size=n).astype(bool)
    return pd.DataFrame(
        {
            "openTime": open_time,
            "close": close,
            "volume": volume,
            "trades": trades,
            "flag": flag,
        },
        index=pd.RangeIndex(100, 100 + n),
    )


def test_passing_causal_builders_and_frame_unchanged() -> None:
    frame = _make_frame()
    before = frame.copy(deep=True)
    cases = [
        CausalCase(
            "rolling_mean",
            lambda f: pd.DataFrame({"rm5": f["close"].rolling(5).mean()}, index=f.index),
            frame,
        ),
        CausalCase(
            "expanding_max",
            lambda f: pd.DataFrame({"emax": f["close"].expanding().max()}, index=f.index),
            frame,
        ),
        CausalCase(
            "shift_back",
            lambda f: pd.DataFrame({"prev": f["close"].shift(1)}, index=f.index),
            frame,
        ),
        CausalCase(
            "trades_cumsum",
            lambda f: pd.DataFrame({"tcum": f["trades"].cumsum()}, index=f.index),
            frame,
        ),
    ]

    ran = check_all(cases)

    assert ran == 4
    pd.testing.assert_frame_equal(frame, before, check_exact=True)


def test_future_shift_raises_with_case_name() -> None:
    frame = _make_frame()
    case = CausalCase(
        "future_close_shift",
        lambda f: pd.DataFrame({"next_close": f["close"].shift(-1)}, index=f.index),
        frame,
    )
    with pytest.raises(CausalityError) as exc_info:
        check_causal(case)
    assert "future_close_shift" in str(exc_info.value)


def test_full_sample_statistic_raises() -> None:
    frame = _make_frame()
    case = CausalCase(
        "centered_close",
        lambda f: pd.DataFrame({"centered": f["close"] - f["close"].mean()}, index=f.index),
        frame,
    )
    with pytest.raises(CausalityError):
        check_causal(case)


def test_integer_and_boolean_future_peeks_raise() -> None:
    frame = _make_frame()
    int_case = CausalCase(
        "future_trades",
        lambda f: pd.DataFrame({"rev_trades": f["trades"].iloc[::-1].cumsum().iloc[::-1]}, index=f.index),
        frame,
    )
    bool_case = CausalCase(
        "future_flag",
        lambda f: pd.DataFrame({"next_flag": f["flag"].shift(-1, fill_value=False)}, index=f.index),
        frame,
    )
    with pytest.raises(CausalityError):
        check_causal(int_case)
    with pytest.raises(CausalityError):
        check_causal(bool_case)


def test_length_only_builder_raises_with_removed() -> None:
    frame = _make_frame()
    case = CausalCase(
        "row_count",
        lambda f: pd.DataFrame({"x": np.full(len(f), len(f))}, index=f.index),
        frame,
    )
    with pytest.raises(CausalityError) as exc_info:
        check_causal(case)
    assert "removed" in str(exc_info.value)


def test_a_peek_that_only_altered_rows_reveal_raises() -> None:
    frame = _make_frame()
    assert frame["trades"].max() < 150

    def build(f: pd.DataFrame) -> pd.DataFrame:
        # Whether any later row traded more than 150 times. No real row does, so removing the later rows
        # changes nothing and only altering them shows that the builder reads them.
        later_max = f["trades"].iloc[::-1].cummax().iloc[::-1].shift(-1, fill_value=0)
        return pd.DataFrame({"x": (later_max > 150).astype(np.float64)}, index=f.index)

    with pytest.raises(CausalityError, match="altered"):
        check_causal(CausalCase("later_burst", build, frame))


def test_time_column_is_not_altered() -> None:
    frame = _make_frame()
    check_causal(CausalCase("open_time_only", lambda f: f[["openTime"]], frame))


def test_output_and_short_frame_refusals() -> None:
    frame = _make_frame()

    with pytest.raises(CausalityError):
        check_causal(CausalCase("returns_series", lambda f: f["close"], frame))

    with pytest.raises(CausalityError):
        check_causal(CausalCase("reset_index", lambda f: f[["close"]].reset_index(drop=True), frame))

    with pytest.raises(CausalityError):
        check_causal(CausalCase("fewer_rows", lambda f: f[["close"]].iloc[1:], frame))

    with pytest.raises(CausalityError):
        check_causal(CausalCase("too_short", lambda f: f[["close"]], frame.iloc[:3].copy()))


def test_invalid_cuts_and_duplicate_names_raise_value_error() -> None:
    frame = _make_frame()

    with pytest.raises(ValueError):
        check_causal(CausalCase("empty_cuts", lambda f: f[["close"]], frame), cuts=())

    with pytest.raises(ValueError):
        check_causal(CausalCase("zero_cut", lambda f: f[["close"]], frame), cuts=(0.0,))

    calls = 0

    def counting_build(f: pd.DataFrame) -> pd.DataFrame:
        nonlocal calls
        calls += 1
        return f[["close"]]

    with pytest.raises(ValueError):
        check_all(
            [
                CausalCase("dup", counting_build, frame),
                CausalCase("dup", counting_build, frame),
            ]
        )
    assert calls == 0


def test_nan_before_and_after_cuts_does_not_fail_causal_builder() -> None:
    frame = _make_frame()
    frame.iloc[5, frame.columns.get_loc("close")] = np.nan
    frame.iloc[38, frame.columns.get_loc("close")] = np.nan

    case = CausalCase(
        "nan_rolling",
        lambda f: pd.DataFrame({"rm5": f["close"].rolling(5).mean()}, index=f.index),
        frame,
    )
    check_causal(case)
