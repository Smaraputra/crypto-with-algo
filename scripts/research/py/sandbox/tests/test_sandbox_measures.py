"""Tests for sandbox.measures (rule trades, costs, funding, baseline, surrogates, vol tercile)."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from sandbox.bars import BAR_COLUMNS
from sandbox.measures import (
    DAY_MS,
    HOUR_MS,
    TRADE_COLUMNS,
    baseline_episodes,
    net_of_cost,
    rule_trades,
    surrogate_bars,
    trade_funding,
    vol_tercile,
)

T0 = 1_704_067_200_000


def _gap_open_bars(n: int = 10) -> pd.DataFrame:
    idx = np.arange(n, dtype=np.int64)
    c = 100.0 + idx.astype(np.float64)
    return pd.DataFrame(
        {
            "openTime": T0 + idx * HOUR_MS,
            "open": c + 0.25,
            "close": c,
        }
    )


def _alternating_bars(n_days: int, interval_ms: int, switch_day: int = 450) -> pd.DataFrame:
    bars_per_day = DAY_MS // interval_ms
    n = n_days * bars_per_day
    switch_idx = switch_day * bars_per_day
    idx = np.arange(n, dtype=np.int64)
    rets = np.zeros(n, dtype=np.float64)
    if n > 1:
        step = np.where(idx[1:] < switch_idx, 0.001, 0.01)
        sign = np.where(idx[1:] % 2 == 1, 1.0, -1.0)
        rets[1:] = sign * step
    closes = 100.0 * np.exp(np.cumsum(rets))
    return pd.DataFrame(
        {
            "openTime": T0 + idx * interval_ms,
            "close": closes,
        }
    )


def test_1_rule_trades_next_open_delay_and_short() -> None:
    bars = _gap_open_bars(10)
    ep_long = pd.DataFrame({"sign": [1], "knownIdx": [2], "endIdx": [5], "complete": [True]})

    trades, dropped = rule_trades(ep_long, bars, HOUR_MS, mark_open_at_end=False)
    assert dropped == 0
    assert tuple(trades.columns) == TRADE_COLUMNS
    assert len(trades) == 1

    row = trades.iloc[0]
    assert int(row["sign"]) == 1
    assert int(row["signalIdx"]) == 2
    assert int(row["exitSignalIdx"]) == 5
    assert int(row["entryIdx"]) == 3
    assert int(row["exitIdx"]) == 6
    assert int(row["entryTime"]) == T0 + 3 * HOUR_MS
    assert int(row["exitTime"]) == T0 + 6 * HOUR_MS
    assert float(row["entryPrice"]) == pytest.approx(103.25, abs=1e-12)
    assert float(row["exitPrice"]) == pytest.approx(106.25, abs=1e-12)
    expected_gross = math.log(106.25 / 103.25)
    assert float(row["gross"]) == pytest.approx(expected_gross, abs=1e-12)
    assert float(row["gross"]) != pytest.approx(math.log(105.0 / 102.0), abs=1e-6)
    assert bool(row["markedOpen"]) is False
    assert int(row["year"]) == 2024

    delayed, dropped_d = rule_trades(ep_long, bars, HOUR_MS, delay=1, mark_open_at_end=False)
    assert dropped_d == 0
    assert len(delayed) == 1
    d_row = delayed.iloc[0]
    assert int(d_row["entryIdx"]) == 4
    assert int(d_row["exitIdx"]) == 7
    assert int(d_row["entryTime"]) == T0 + 4 * HOUR_MS
    assert int(d_row["exitTime"]) == T0 + 7 * HOUR_MS
    assert float(d_row["entryPrice"]) == pytest.approx(104.25, abs=1e-12)
    assert float(d_row["exitPrice"]) == pytest.approx(107.25, abs=1e-12)
    assert float(d_row["gross"]) == pytest.approx(math.log(107.25 / 104.25), abs=1e-12)

    ep_short = pd.DataFrame({"sign": [-1], "knownIdx": [2], "endIdx": [5], "complete": [True]})
    short_trades, dropped_s = rule_trades(ep_short, bars, HOUR_MS, mark_open_at_end=False)
    assert dropped_s == 0
    assert len(short_trades) == 1
    assert float(short_trades.iloc[0]["gross"]) == pytest.approx(-expected_gross, abs=1e-12)


def test_2_rule_trades_open_end_drops_and_validation() -> None:
    bars = _gap_open_bars(10)

    ep_incomplete = pd.DataFrame({"sign": [1], "knownIdx": [2], "endIdx": [9], "complete": [False]})
    t_drop, d_drop = rule_trades(ep_incomplete, bars, HOUR_MS, mark_open_at_end=False)
    assert len(t_drop) == 0
    assert d_drop == 1

    t_mark, d_mark = rule_trades(ep_incomplete, bars, HOUR_MS, mark_open_at_end=True)
    assert d_mark == 0
    assert len(t_mark) == 1
    row = t_mark.iloc[0]
    assert int(row["entryIdx"]) == 3
    assert int(row["exitIdx"]) == 9
    assert int(row["entryTime"]) == T0 + 3 * HOUR_MS
    assert int(row["exitTime"]) == T0 + 10 * HOUR_MS
    assert float(row["entryPrice"]) == pytest.approx(103.25, abs=1e-12)
    assert float(row["exitPrice"]) == pytest.approx(109.0, abs=1e-12)
    assert float(row["gross"]) == pytest.approx(math.log(109.0 / 103.25), abs=1e-12)
    assert bool(row["markedOpen"]) is True

    ep_exit_past = pd.DataFrame({"sign": [1], "knownIdx": [2], "endIdx": [9], "complete": [True]})
    t_past_drop, d_past_drop = rule_trades(ep_exit_past, bars, HOUR_MS, mark_open_at_end=False)
    assert len(t_past_drop) == 0
    assert d_past_drop == 1

    t_past_mark, d_past_mark = rule_trades(ep_exit_past, bars, HOUR_MS, mark_open_at_end=True)
    assert d_past_mark == 0
    assert len(t_past_mark) == 1
    assert int(t_past_mark.iloc[0]["exitIdx"]) == 9
    assert int(t_past_mark.iloc[0]["exitTime"]) == T0 + 10 * HOUR_MS
    assert float(t_past_mark.iloc[0]["exitPrice"]) == pytest.approx(109.0, abs=1e-12)
    assert bool(t_past_mark.iloc[0]["markedOpen"]) is True

    ep_entry_past = pd.DataFrame({"sign": [1], "knownIdx": [9], "endIdx": [9], "complete": [False]})
    t_ep_false, d_ep_false = rule_trades(ep_entry_past, bars, HOUR_MS, mark_open_at_end=False)
    assert len(t_ep_false) == 0
    assert d_ep_false == 1

    t_ep_true, d_ep_true = rule_trades(ep_entry_past, bars, HOUR_MS, mark_open_at_end=True)
    assert len(t_ep_true) == 0
    assert d_ep_true == 1

    bad_kwargs: dict[str, object] = {}
    with pytest.raises(TypeError):
        rule_trades(ep_incomplete, bars, HOUR_MS, **bad_kwargs)  # missing mark_open_at_end
    bad_bool: object = 1
    with pytest.raises(TypeError):
        rule_trades(ep_incomplete, bars, HOUR_MS, mark_open_at_end=bad_bool)  # non-bool

    with pytest.raises(ValueError):
        rule_trades(ep_incomplete, bars, HOUR_MS, delay=-1, mark_open_at_end=True)
    with pytest.raises(ValueError):
        rule_trades(
            pd.DataFrame({"sign": [1], "knownIdx": [-1], "endIdx": [5], "complete": [True]}),
            bars,
            HOUR_MS,
            mark_open_at_end=True,
        )
    with pytest.raises(ValueError):
        rule_trades(
            pd.DataFrame({"sign": [1], "knownIdx": [5], "endIdx": [3], "complete": [True]}),
            bars,
            HOUR_MS,
            mark_open_at_end=True,
        )


def test_3_net_of_cost_and_refusals() -> None:
    trades = pd.DataFrame({"gross": [0.05, -0.02], "markedOpen": [False, True]})

    net_scalar = net_of_cost(trades, 0.001)
    assert net_scalar.dtype == np.dtype("float64")
    assert net_scalar == pytest.approx(np.array([0.048, -0.022]), abs=1e-12)

    net_vec = net_of_cost(trades, np.array([0.001, 0.002]))
    assert net_vec.dtype == np.dtype("float64")
    assert net_vec == pytest.approx(np.array([0.048, -0.024]), abs=1e-12)

    net_zero = net_of_cost(trades, 0.0)
    assert net_zero == pytest.approx(np.array([0.05, -0.02]), abs=1e-12)

    bad_costs: list[object] = [
        -0.001,
        math.nan,
        math.inf,
        True,
        [True, False],
        [0.001],
        [0.001, 0.002, 0.003],
        [0.001, -0.001],
        [0.001, math.nan],
        [0.001, math.inf],
        [[0.001], [0.002]],
    ]
    for bad in bad_costs:
        with pytest.raises(ValueError):
            net_of_cost(trades, bad)


def test_4_trade_funding_settlements_coverage_and_errors() -> None:
    funding = pd.DataFrame(
        {
            "time": np.array(
                [
                    T0 + 8 * HOUR_MS + 5,
                    T0 + 16 * HOUR_MS + 5,
                    T0 + 24 * HOUR_MS + 5,
                    T0 + 40 * HOUR_MS + 5,
                    T0 + 56 * HOUR_MS + 5,
                ],
                dtype=np.int64,
            ),
            "rate": np.array([0.0001, 0.0003, 0.0002, 0.0005, 0.0007], dtype=np.float64),
            "intervalHours": np.array([8.0, 8.0, np.nan, 8.0, 16.0], dtype=np.float64),
        }
    )

    trades = pd.DataFrame(
        {
            "sign": np.array([1, -1, 1, 1, 1, 1], dtype=np.int64),
            "entryTime": np.array(
                [
                    T0 + 8 * HOUR_MS,
                    T0 + 8 * HOUR_MS,
                    T0,
                    T0 + 16 * HOUR_MS,
                    T0 + 40 * HOUR_MS,
                    T0 + 16 * HOUR_MS,
                ],
                dtype=np.int64,
            ),
            "exitTime": np.array(
                [
                    T0 + 16 * HOUR_MS,
                    T0 + 16 * HOUR_MS,
                    T0 + 16 * HOUR_MS,
                    T0 + 40 * HOUR_MS,
                    T0 + 56 * HOUR_MS,
                    T0 + 24 * HOUR_MS,
                ],
                dtype=np.int64,
            ),
        }
    )

    res = trade_funding(trades, funding)
    assert res["fundingPaid"].dtype == np.dtype("float64")
    assert res["covered"].dtype == np.dtype("bool")
    assert list(res["covered"]) == [True, True, False, False, True, True]
    assert float(res.loc[0, "fundingPaid"]) == pytest.approx(0.0003, abs=1e-12)
    assert float(res.loc[1, "fundingPaid"]) == pytest.approx(-0.0003, abs=1e-12)
    assert math.isnan(float(res.loc[2, "fundingPaid"]))
    assert math.isnan(float(res.loc[3, "fundingPaid"]))
    assert float(res.loc[4, "fundingPaid"]) == pytest.approx(0.0007, abs=1e-12)
    assert float(res.loc[5, "fundingPaid"]) == pytest.approx(0.0002, abs=1e-12)

    # Only the trade from 40h to 56h is bracketed by rows of two intervals (8h and 16h).
    assert res["atIntervalChange"].dtype == np.dtype("bool")
    assert list(res["atIntervalChange"]) == [False, False, False, False, True, False]

    res_none = trade_funding(trades, None)
    assert (~res_none["covered"]).all()
    assert np.isnan(res_none["fundingPaid"]).all()
    assert (~res_none["atIntervalChange"]).all()

    # A change to a shorter interval reads as a gap: uncovered, and flagged as sitting at the change.
    shortening = pd.DataFrame(
        {
            "time": np.array([T0, T0 + 8 * HOUR_MS, T0 + 12 * HOUR_MS], dtype=np.int64),
            "rate": np.array([0.0001, 0.0001, 0.0001], dtype=np.float64),
            "intervalHours": np.array([8.0, 4.0, 4.0], dtype=np.float64),
        }
    )
    across = pd.DataFrame(
        {
            "sign": np.array([1, 1], dtype=np.int64),
            "entryTime": np.array([T0, T0 + 8 * HOUR_MS], dtype=np.int64),
            "exitTime": np.array([T0 + 8 * HOUR_MS, T0 + 12 * HOUR_MS], dtype=np.int64),
        }
    )
    res_short = trade_funding(across, shortening)
    assert list(res_short["covered"]) == [False, True]
    assert list(res_short["atIntervalChange"]) == [True, False]

    empty_funding = pd.DataFrame(columns=["time", "rate", "intervalHours"])
    res_empty = trade_funding(trades, empty_funding)
    assert (~res_empty["covered"]).all()
    assert np.isnan(res_empty["fundingPaid"]).all()

    dup_funding = pd.DataFrame(
        {
            "time": np.array([T0 + 8 * HOUR_MS + 5, T0 + 8 * HOUR_MS + 100], dtype=np.int64),
            "rate": np.array([0.0001, 0.0002], dtype=np.float64),
            "intervalHours": np.array([8.0, 8.0], dtype=np.float64),
        }
    )
    with pytest.raises(ValueError):
        trade_funding(trades, dup_funding)


def test_5_baseline_episodes() -> None:
    rising_falling = pd.DataFrame({"close": [100.0, 102.0, 104.0, 106.0, 99.0, 97.0]})
    ep = baseline_episodes(rising_falling)
    assert list(ep.columns) == ["sign", "knownIdx", "endIdx", "complete"]
    assert ep["sign"].dtype == np.dtype("int64")
    assert ep["knownIdx"].dtype == np.dtype("int64")
    assert ep["endIdx"].dtype == np.dtype("int64")
    assert ep["complete"].dtype == np.dtype("bool")
    assert [tuple(r) for r in ep.itertuples(index=False)] == [
        (1, 1, 4, True),
        (-1, 4, 5, False),
    ]

    flat_start = pd.DataFrame({"close": [100.0, 100.0, 100.0, 103.0, 105.0]})
    ep_flat = baseline_episodes(flat_start)
    assert [tuple(r) for r in ep_flat.itertuples(index=False)] == [
        (-1, 1, 3, True),
        (1, 3, 4, False),
    ]

    assert len(baseline_episodes(pd.DataFrame({"close": [100.0]}))) == 0
    assert len(baseline_episodes(pd.DataFrame({"close": np.empty(0, dtype=np.float64)}))) == 0


def test_6_surrogate_bars() -> None:
    data_rng = np.random.default_rng(123)
    n = 200
    closes = 100.0 * np.exp(np.cumsum(data_rng.normal(0.0, 0.01, size=n)))
    opens = closes * np.exp(data_rng.normal(0.0, 0.002, size=n))
    highs = np.maximum(opens, closes) * (1.0 + data_rng.uniform(0.001, 0.01, size=n))
    lows = np.minimum(opens, closes) * (1.0 - data_rng.uniform(0.001, 0.01, size=n))
    volumes = data_rng.uniform(10.0, 1000.0, size=n)
    bars = pd.DataFrame(
        {
            "openTime": T0 + np.arange(n, dtype=np.int64) * HOUR_MS,
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": volumes,
            "quoteVolume": volumes * closes,
            "trades": data_rng.integers(10, 500, size=n).astype(np.float64),
            "takerBuyVolume": volumes * data_rng.uniform(0.3, 0.7, size=n),
        }
    )
    orig = bars.copy(deep=True)

    s1 = surrogate_bars(bars, block_len=10, rng=np.random.default_rng(3))
    s2 = surrogate_bars(bars, block_len=10, rng=np.random.default_rng(3))
    s3 = surrogate_bars(bars, block_len=10, rng=np.random.default_rng(4))

    assert tuple(s1.columns) == BAR_COLUMNS
    assert np.array_equal(s1["openTime"].to_numpy(), bars["openTime"].to_numpy())
    for col in ("open", "high", "low", "close", "volume", "takerBuyVolume"):
        assert float(s1.loc[0, col]) == pytest.approx(float(bars.loc[0, col]), abs=1e-12)

    orig_rets = np.sort(np.log(bars["close"].to_numpy()[1:] / bars["close"].to_numpy()[:-1]))
    surr_rets = np.sort(np.log(s1["close"].to_numpy()[1:] / s1["close"].to_numpy()[:-1]))
    assert surr_rets == pytest.approx(orig_rets, abs=1e-12)

    orig_hc = np.sort(bars["high"].to_numpy() / bars["close"].to_numpy())
    surr_hc = np.sort(s1["high"].to_numpy() / s1["close"].to_numpy())
    assert surr_hc == pytest.approx(orig_hc, abs=1e-12)

    assert np.isnan(s1["quoteVolume"]).all()
    assert np.isnan(s1["trades"]).all()

    pd.testing.assert_frame_equal(s1, s2)
    assert not np.allclose(s1["close"].to_numpy(), s3["close"].to_numpy())
    pd.testing.assert_frame_equal(bars, orig)


def test_7_vol_tercile_hourly_daily_fallback_and_staleness() -> None:
    hourly = _alternating_bars(500, HOUR_MS, switch_day=450)
    daily = _alternating_bars(500, DAY_MS, switch_day=450)

    q_before = T0 + 364 * DAY_MS
    q_day480 = T0 + 480 * DAY_MS
    q_stale = T0 + 502 * DAY_MS

    res_h = vol_tercile(hourly, None, [q_before, q_day480, q_stale])
    assert res_h["volTercile"].dtype == np.dtype("float64")
    assert math.isnan(float(res_h.loc[0, "volTercile"]))
    assert res_h.loc[0, "volSource"] == ""
    assert float(res_h.loc[1, "volTercile"]) == pytest.approx(3.0, abs=1e-12)
    assert res_h.loc[1, "volSource"] == "1h"
    assert math.isnan(float(res_h.loc[2, "volTercile"]))
    assert res_h.loc[2, "volSource"] == ""

    res_d = vol_tercile(None, daily, [q_before, q_day480])
    assert math.isnan(float(res_d.loc[0, "volTercile"]))
    assert res_d.loc[0, "volSource"] == ""
    assert float(res_d.loc[1, "volTercile"]) == pytest.approx(3.0, abs=1e-12)
    assert res_d.loc[1, "volSource"] == "1d"

    late_hourly = hourly.iloc[400 * 24 :].reset_index(drop=True)
    res_fallback = vol_tercile(late_hourly, daily, [q_day480])
    assert float(res_fallback.loc[0, "volTercile"]) == pytest.approx(3.0, abs=1e-12)
    assert res_fallback.loc[0, "volSource"] == "1d"
