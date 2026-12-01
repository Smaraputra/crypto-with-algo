"""Tests for sandbox.series point-in-time joins and event tables."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from sandbox.series import (
    MISSING_TIME,
    as_ms,
    asof,
    assert_point_in_time,
    join_series,
    last_known_event,
    make_events,
    make_series,
    next_known_event,
)

T0 = 1_700_000_000_000
H = 3_600_000


def _brute_force_asof(
    frame: pd.DataFrame, decision: np.ndarray, key: str, max_age_ms: int | None = None
) -> pd.DataFrame:
    rows = [
        (int(row.time), int(row.available_at), float(row.value))
        for row in frame.itertuples(index=False)
        if row.key == key
    ]
    out_val: list[float] = []
    out_time: list[int] = []
    out_avail: list[int] = []
    for t_val in decision.tolist():
        best_t = -1
        best_a = -1
        best_v = np.nan
        found = False
        for r_t, r_a, r_v in rows:
            if r_a <= t_val and r_t <= t_val:
                if not found or r_t > best_t or (r_t == best_t and r_a > best_a):
                    found = True
                    best_t = r_t
                    best_a = r_a
                    best_v = r_v
        if not found or (max_age_ms is not None and t_val - best_t > max_age_ms):
            out_val.append(np.nan)
            out_time.append(MISSING_TIME)
            out_avail.append(MISSING_TIME)
        else:
            out_val.append(best_v)
            out_time.append(best_t)
            out_avail.append(best_a)
    return pd.DataFrame(
        {
            "value": np.array(out_val, dtype=np.float64),
            "time": np.array(out_time, dtype=np.int64),
            "available_at": np.array(out_avail, dtype=np.int64),
        }
    )


def test_lag_makes_a_value_visible_exactly_at_its_publication() -> None:
    series = make_series("s", pd.DataFrame({"time": [T0], "key": ["A"], "value": [42.0]}), lag_ms=H)
    res = asof(series, [T0 + H - 1, T0 + H], "A")
    assert np.isnan(res.loc[0, "value"])
    assert res.loc[0, "time"] == MISSING_TIME
    assert res.loc[0, "available_at"] == MISSING_TIME
    assert res.loc[1, "value"] == 42.0
    assert res.loc[1, "time"] == T0
    assert res.loc[1, "available_at"] == T0 + H


def test_asof_matches_a_brute_force_reference() -> None:
    rng = np.random.default_rng(7)
    times = T0 + rng.integers(0, 500 * H, size=400, dtype=np.int64)
    avail = times + rng.integers(-24 * H, 48 * H + 1, size=400, dtype=np.int64)
    keys = rng.choice(["A", "B"], size=400)
    values = rng.normal(size=400)
    raw = (
        pd.DataFrame({"time": times, "key": keys, "value": values, "available_at": avail})
        .drop_duplicates(subset=["key", "time", "available_at"])
        .reset_index(drop=True)
    )
    series = make_series("rand", raw)
    dt = T0 + rng.integers(-24 * H, 550 * H, size=600, dtype=np.int64)

    for key in ("A", "B"):
        for max_age in (None, 36 * H):
            got = asof(series, dt, key, max_age_ms=max_age)
            expected = _brute_force_asof(series.frame, dt, key, max_age_ms=max_age)
            pd.testing.assert_frame_equal(got, expected)
            assert_point_in_time(dt, got["available_at"])


def test_a_leaked_join_is_refused() -> None:
    decision = np.array([T0, T0 + H], dtype=np.int64)
    assert_point_in_time(decision, [T0, MISSING_TIME])
    assert_point_in_time(decision, [T0, T0 + H])
    with pytest.raises(AssertionError, match="1"):
        assert_point_in_time(decision, [T0, T0 + H + 1])


def test_a_late_revision_does_not_replace_a_newer_observation() -> None:
    raw = pd.DataFrame(
        {
            "time": [T0, T0 + H, T0, T0 + H],
            "key": ["A", "A", "A", "A"],
            "value": [1.0, 2.0, 9.0, 5.0],
            "available_at": [T0, T0 + H, T0 + 2 * H, T0 + 4 * H],
        }
    )
    series = make_series("rev", raw)
    res = asof(series, [T0 + 3 * H, T0 + 4 * H - 1, T0 + 4 * H], "A")
    assert res["value"].tolist() == [2.0, 2.0, 5.0]
    assert res["time"].tolist() == [T0 + H, T0 + H, T0 + H]
    assert res["available_at"].tolist() == [T0 + H, T0 + H, T0 + 4 * H]


def test_a_row_dated_in_the_future_is_not_returned_before_its_time() -> None:
    raw = pd.DataFrame({"time": [T0 + 5 * H], "key": ["A"], "value": [7.0], "available_at": [T0]})
    series = make_series("sched", raw)
    res = asof(series, [T0 + H, T0 + 5 * H], "A")
    assert np.isnan(res.loc[0, "value"])
    assert res.loc[0, "time"] == MISSING_TIME
    assert res.loc[0, "available_at"] == MISSING_TIME
    assert res.loc[1, "value"] == 7.0
    assert res.loc[1, "time"] == T0 + 5 * H
    assert res.loc[1, "available_at"] == T0


def test_max_age() -> None:
    raw = pd.DataFrame({"time": [T0], "key": ["A"], "value": [3.0], "available_at": [T0]})
    series = make_series("age", raw)
    res = asof(series, [T0 + 2 * H, T0 + 2 * H + 1], "A", max_age_ms=2 * H)
    assert res.loc[0, "value"] == 3.0
    assert res.loc[0, "time"] == T0
    assert res.loc[0, "available_at"] == T0
    assert np.isnan(res.loc[1, "value"])
    assert res.loc[1, "time"] == MISSING_TIME
    assert res.loc[1, "available_at"] == MISSING_TIME


def test_appending_later_rows_changes_no_earlier_result() -> None:
    base_df = pd.DataFrame(
        {
            "time": [T0, T0 + H],
            "key": ["A", "A"],
            "value": [10.0, 20.0],
            "available_at": [T0, T0 + H],
        }
    )
    later_df = pd.DataFrame(
        {
            "time": [T0 + 2 * H, T0 + H],
            "key": ["A", "A"],
            "value": [30.0, 99.0],
            "available_at": [T0 + 2 * H + 1, T0 + 3 * H],
        }
    )
    dt = [T0, T0 + H, T0 + 2 * H]
    base_res = asof(make_series("s", base_df), dt, "A")
    ext_res = asof(make_series("s", pd.concat([base_df, later_df], ignore_index=True)), dt, "A")
    pd.testing.assert_frame_equal(base_res, ext_res)


@pytest.mark.parametrize(
    "bad",
    [
        [1_700_000_000],
        [T0 * 1000],
        [T0 + 0.5],
        [np.nan],
        ["1700000000000"],
        np.array([True, False]),
    ],
)
def test_bad_timestamps_are_refused(bad: object) -> None:
    with pytest.raises(ValueError, match="ts"):
        as_ms(bad, "ts")


@pytest.mark.parametrize(
    ("frame", "lag_ms"),
    [
        (pd.DataFrame({"time": [T0], "key": ["A"], "value": [1.0]}), -1),
        (pd.DataFrame({"time": [T0], "key": ["A"], "value": [1.0]}), True),
        (pd.DataFrame({"time": [T0], "key": ["A"], "value": [1.0], "available_at": [T0]}), 0),
        (pd.DataFrame({"time": [T0], "key": ["A"], "value": [1.0]}), None),
        (
            pd.DataFrame(
                {
                    "time": [T0, T0],
                    "key": ["A", "A"],
                    "value": [1.0, 2.0],
                    "available_at": [T0, T0],
                }
            ),
            None,
        ),
        (pd.DataFrame({"time": [T0], "key": [""], "value": [1.0]}), 0),
        (pd.DataFrame({"time": [T0], "key": ["A"], "value": [np.nan]}), 0),
        (pd.DataFrame({"time": [T0], "key": ["A"]}), 0),
    ],
)
def test_make_series_refusals(frame: pd.DataFrame, lag_ms: int | None) -> None:
    with pytest.raises(ValueError):
        make_series("bad", frame, lag_ms=lag_ms)


def test_join_series_uses_the_bar_close() -> None:
    bars = pd.DataFrame({"openTime": [T0, T0 + H], "close": [100.0, 101.0]}, index=[10, 11])
    bars_orig = bars.copy()
    series = make_series(
        "feat",
        pd.DataFrame({"time": [T0, T0 + H], "key": ["BTC", "BTC"], "value": [1.0, 2.0]}),
        lag_ms=H,
    )
    joined = join_series(bars, H, series, key="BTC", column="feat")
    pd.testing.assert_frame_equal(bars, bars_orig)
    assert list(joined.index) == [10, 11]
    assert joined["feat"].tolist() == [1.0, 2.0]
    assert joined["feat_time"].tolist() == [T0, T0 + H]
    assert joined["feat_available_at"].tolist() == [T0 + H, T0 + 2 * H]
    with pytest.raises(ValueError):
        join_series(joined, H, series, key="BTC", column="feat")


def test_next_known_event() -> None:
    events = make_events(
        pd.DataFrame(
            {
                "time": [T0 + 10 * H, T0 + 5 * H, T0 + 3 * H],
                "key": ["E", "E", "E"],
                "available_at": [T0, T0 + 2 * H, T0],
                "retracted_at": [None, None, T0 + H],
            }
        )
    )
    dt = [T0 + 2 * H, T0 + 10 * H, T0, T0 + 5 * H, T0 + H]
    res = next_known_event(events, dt)
    assert res["time"].tolist() == [T0 + 5 * H, MISSING_TIME, T0 + 3 * H, T0 + 10 * H, T0 + 10 * H]
    assert res.loc[2, "hours"] == 3.0
    assert np.isnan(res.loc[1, "hours"])


def test_last_known_event() -> None:
    base_events = pd.DataFrame(
        {
            "time": [T0 + 10 * H, T0 + 5 * H, T0 + 3 * H],
            "key": ["E", "E", "E"],
            "available_at": [T0, T0 + 2 * H, T0],
            "retracted_at": [None, None, T0 + H],
        }
    )
    dt = [T0 + 2 * H, T0 + 10 * H, T0, T0 + 5 * H, T0 + H]
    res = last_known_event(base_events, dt)
    assert res["time"].tolist() == [MISSING_TIME, T0 + 10 * H, MISSING_TIME, T0 + 5 * H, MISSING_TIME]
    assert np.isnan(res.loc[0, "hours"])
    assert res.loc[1, "hours"] == 0.0
    assert res.loc[3, "hours"] == 0.0

    with_d = pd.DataFrame(
        {
            "time": [T0 + 10 * H, T0 + 5 * H, T0 + 3 * H, T0 + H],
            "key": ["E", "E", "E", "E"],
            "available_at": [T0, T0 + 2 * H, T0, T0 + 2 * H],
            "retracted_at": [None, None, T0 + H, None],
        }
    )
    res_d = last_known_event(with_d, dt)
    assert res_d["time"].tolist() == [T0 + H, T0 + 10 * H, MISSING_TIME, T0 + 5 * H, MISSING_TIME]
    assert res_d.loc[0, "hours"] == 1.0


def test_event_key_filter() -> None:
    events = make_events(
        pd.DataFrame(
            {
                "time": [T0 + 2 * H, T0 + 4 * H],
                "key": ["FOMC", "CPI"],
                "available_at": [T0, T0],
            }
        )
    )
    nxt = next_known_event(events, [T0 + H, T0 + 3 * H], key="FOMC")
    assert nxt["time"].tolist() == [T0 + 2 * H, MISSING_TIME]

    prv = last_known_event(events, [T0 + 3 * H, T0 + 5 * H], key="CPI")
    assert prv["time"].tolist() == [MISSING_TIME, T0 + 4 * H]

    none_key = next_known_event(events, [T0 + H], key="UNKNOWN")
    assert none_key["time"].tolist() == [MISSING_TIME]
    assert np.isnan(none_key.loc[0, "hours"])


def test_next_known_event_ignores_an_event_listed_after_the_bar() -> None:
    events = make_events(
        pd.DataFrame(
            {
                "time": [T0 + 5 * H],
                "key": ["FOMC"],
                "available_at": [T0 + 2 * H],
                "retracted_at": [None],
            }
        )
    )
    res = next_known_event(events, [T0 + 2 * H - 1, T0 + 2 * H], key="FOMC")
    assert res["time"].tolist() == [MISSING_TIME, T0 + 5 * H]
    assert np.isnan(res.loc[0, "hours"])
    assert res.loc[1, "hours"] == 3.0
