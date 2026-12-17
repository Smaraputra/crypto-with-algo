"""Tests for horizon-v1 stream, basket, filtered stream and Sharpe (rules 6, 7 and 12)."""

from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pytest

from horizon.v1 import data as data_mod
from horizon.v1 import null as null_mod
from horizon.v1 import state as state_mod
from horizon.v1 import stream as stream_mod

_EPOCH_DT = dt.datetime(1970, 1, 1, 0, 0, 0, tzinfo=dt.UTC)


def _day_num(year: int, month: int, day: int) -> int:
    cur = dt.datetime(year, month, day, 0, 0, 0, tzinfo=dt.UTC)
    return int((cur - _EPOCH_DT).total_seconds()) // state_mod.SECONDS_PER_DAY


def _make_bars_at_marks(day_open_vol: list[tuple[int, float, float]]) -> data_mod.Bars:
    t_vals = [d * data_mod.MS_PER_DAY + state_mod.MARK_OFFSET_MS for d, _, _ in day_open_vol]
    o_vals = [o for _, o, _ in day_open_vol]
    v_vals = [v for _, _, v in day_open_vol]
    return data_mod.Bars(
        t=np.array(t_vals, dtype=np.int64),
        o=np.array(o_vals, dtype=np.float64),
        h=np.array(o_vals, dtype=np.float64),
        l=np.array(o_vals, dtype=np.float64),
        c=np.array(o_vals, dtype=np.float64),
        v=np.array(v_vals, dtype=np.float64),
    )


# ---------------------------------------------------------------------------
# Rule 6a: marks
# ---------------------------------------------------------------------------


def test_marks_valid_and_invalid_boundaries() -> None:
    d0 = _day_num(2024, 1, 1)
    # Bar at d0 has valid open=105.5 and v=1e-9 (strictly > 0).
    # Bar at d0+1 has v=0.0 (invalid).
    # Bar at d0+2 has o=0.0 (invalid).
    # Bar at d0+3 has o=NaN (invalid).
    # Bar at d0+4 has v=inf (invalid).
    # Bar at d0+5 is absent; only bar at T(d0+5) exists (not MARK).
    t_arr = np.array(
        [
            d0 * data_mod.MS_PER_DAY + state_mod.MARK_OFFSET_MS,
            (d0 + 1) * data_mod.MS_PER_DAY + state_mod.MARK_OFFSET_MS,
            (d0 + 2) * data_mod.MS_PER_DAY + state_mod.MARK_OFFSET_MS,
            (d0 + 3) * data_mod.MS_PER_DAY + state_mod.MARK_OFFSET_MS,
            (d0 + 4) * data_mod.MS_PER_DAY + state_mod.MARK_OFFSET_MS,
            (d0 + 5) * data_mod.MS_PER_DAY,
        ],
        dtype=np.int64,
    )
    o_arr = np.array([105.5, 100.0, 0.0, float("nan"), 100.0, 100.0], dtype=np.float64)
    v_arr = np.array([1e-9, 0.0, 5.0, 5.0, float("inf"), 5.0], dtype=np.float64)
    bars = data_mod.Bars(t=t_arr, o=o_arr, h=o_arr, l=o_arr, c=o_arr, v=v_arr)

    assert stream_mod.marks(bars, d0) == pytest.approx(105.5)
    assert stream_mod.marks(bars, d0 + 1) is None
    assert stream_mod.marks(bars, d0 + 2) is None
    assert stream_mod.marks(bars, d0 + 3) is None
    assert stream_mod.marks(bars, d0 + 4) is None
    assert stream_mod.marks(bars, d0 + 5) is None
    assert stream_mod.marks(data_mod.Bars.empty(), d0) is None


# ---------------------------------------------------------------------------
# Rule 6b: coin_day_returns and (MARK(D), MARK(D+1)] settlement window
# ---------------------------------------------------------------------------


def test_coin_day_returns_settlement_window_and_absent_settlements() -> None:
    d0 = _day_num(2024, 2, 1)
    m0 = stream_mod.mark_ms(d0)
    m1 = stream_mod.mark_ms(d0 + 1)

    bars_btc = _make_bars_at_marks([(d0, 100.0, 10.0), (d0 + 1, 110.0, 10.0), (d0 + 2, 121.0, 10.0)])
    # Settlement at exact m0 must be excluded; m0+1, mid-day, and exact m1 must be included;
    # m1+1 must be excluded (belongs to d0+1).
    sett_btc = data_mod.Settlements(
        t=np.array([m0, m0 + 1, m0 + 28_800_000, m1, m1 + 1], dtype=np.int64),
        rate=np.array([0.5, 0.001, 0.002, 0.003, 0.9], dtype=np.float64),
        interval_hours=np.array([8.0, 8.0, 8.0, 8.0, 8.0], dtype=np.float64),
    )

    # ETH has valid marks but NO settlements on d0 (absent settlements add 0.0).
    bars_eth = _make_bars_at_marks([(d0, 200.0, 5.0), (d0 + 1, 190.0, 5.0)])
    sett_eth = data_mod.Settlements.empty()

    # SOL has invalid mark on d0 + 1.
    bars_sol = _make_bars_at_marks([(d0, 50.0, 5.0), (d0 + 1, 55.0, 0.0)])

    rets = stream_mod.coin_day_returns(
        {"BTCUSDT": bars_btc, "ETHUSDT": bars_eth, "SOLUSDT": bars_sol},
        {"BTCUSDT": sett_btc, "ETHUSDT": sett_eth},
        d0,
    )
    # BTC: 110 / 100 - 1 - (0.001 + 0.002 + 0.003) = 0.094
    assert rets["BTCUSDT"] == pytest.approx(0.094, abs=1e-15)
    # ETH: 190 / 200 - 1 - 0 = -0.05
    assert rets["ETHUSDT"] == pytest.approx(-0.05, abs=1e-15)
    assert rets["SOLUSDT"] is None


# ---------------------------------------------------------------------------
# Rule 6c: basket (void day < 8 valid coins vs >= 8 valid coins)
# ---------------------------------------------------------------------------


def test_basket_void_boundary_7_vs_8_and_10() -> None:
    coins = data_mod.SIGNAL_COINS
    # 7 valid coins -> void day, B(D) = 0.0
    rets_7: dict[str, float | None] = {c: (0.01 * (i + 1) if i < 7 else None) for i, c in enumerate(coins)}
    val_7, void_7 = stream_mod.basket(rets_7)
    assert void_7 is True
    assert val_7 == 0.0

    # 8 valid coins (7 + 1) -> non-void, exact mean of the 8 values
    rets_8: dict[str, float | None] = {c: (0.01 * (i + 1) if i < 8 else None) for i, c in enumerate(coins)}
    val_8, void_8 = stream_mod.basket(rets_8)
    assert void_8 is False
    expected_8 = sum(0.01 * (i + 1) for i in range(8)) / 8.0
    assert val_8 == pytest.approx(expected_8, abs=1e-15)

    # 10 valid coins -> non-void
    rets_10: dict[str, float | None] = {c: 0.02 for c in coins}
    val_10, void_10 = stream_mod.basket(rets_10)
    assert void_10 is False
    assert val_10 == pytest.approx(0.02, abs=1e-15)


# ---------------------------------------------------------------------------
# Rules 6d to 6f: filtered_stream
# ---------------------------------------------------------------------------


def test_filtered_stream_hand_computed_normal_and_high_start() -> None:
    assert stream_mod.COST == pytest.approx(0.00074, abs=1e-15)

    b_seq = [0.01, -0.02, 0.03, 0.04, -0.01]
    s_seq = [0, 1, 1, 0, 0]
    x = stream_mod.filtered_stream(b_seq, s_seq)
    expected = np.array(
        [
            0.01,  # day 0 (JUDGE_FIRST): NORMAL, k=0
            -0.00074,  # day 1: NORMAL -> HIGH, k=1, g=0
            0.0,  # day 2: HIGH -> HIGH, k=0, g=0
            0.04 - 0.00074,  # day 3: HIGH -> NORMAL, k=1, g=1
            -0.01,  # day 4: NORMAL -> NORMAL, k=0, g=1
        ],
        dtype=np.float64,
    )
    assert np.allclose(x, expected, rtol=0.0, atol=1e-15)

    # Mapping input keyed by UTC day numbers gives identical result.
    b_map = {100 + i: val for i, val in enumerate(b_seq)}
    s_map = {100 + i: val for i, val in enumerate(s_seq)}
    assert np.allclose(stream_mod.filtered_stream(b_map, s_map), expected, rtol=0.0, atol=1e-15)

    # Starting in HIGH at JUDGE_FIRST charges NO cost on day 0.
    x_high_start = stream_mod.filtered_stream([-0.05, 0.02, 0.01], [1, 0, 0])
    expected_high_start = np.array([0.0, 0.02 - 0.00074, 0.01], dtype=np.float64)
    assert np.allclose(x_high_start, expected_high_start, rtol=0.0, atol=1e-15)


# ---------------------------------------------------------------------------
# Rule 7 & 12: sharpe, mean_log_wealth, max_drawdown, calmar
# ---------------------------------------------------------------------------


def test_sharpe_hand_computed_and_degenerate_cases() -> None:
    x = [0.01, 0.03, 0.02, 0.04]
    # mean = 0.025, deviations = [-0.015, 0.005, -0.005, 0.015], sum_sq = 0.0005, sd(N-1) = sqrt(0.0005 / 3)
    expected = 0.025 / math.sqrt(0.0005 / 3.0)
    assert stream_mod.sharpe(x) == pytest.approx(expected, rel=1e-12)

    assert math.isnan(stream_mod.sharpe([0.01]))
    assert math.isnan(stream_mod.sharpe([]))
    assert math.isnan(stream_mod.sharpe([0.01, 0.01, 0.01]))


def test_log_wealth_drawdown_and_calmar_hand_computed() -> None:
    x = [0.10, -0.20, 0.25]
    expected_mlw = (math.log(1.10) + math.log(0.80) + math.log(1.25)) / 3.0
    # Equity: [1.0, 1.10, 0.88, 1.10] -> max drawdown = 1 - 0.88/1.10 = 0.20
    expected_mdd = 0.20
    expected_calmar = math.expm1(365 * expected_mlw) / expected_mdd

    assert stream_mod.mean_log_wealth(x) == pytest.approx(expected_mlw, rel=1e-12)
    assert stream_mod.max_drawdown(x) == pytest.approx(expected_mdd, abs=1e-15)
    assert stream_mod.calmar(x) == pytest.approx(expected_calmar, rel=1e-12)

    # Zero drawdown yields NaN Calmar.
    assert stream_mod.max_drawdown([0.01, 0.02]) == 0.0
    assert math.isnan(stream_mod.calmar([0.01, 0.02]))


# ---------------------------------------------------------------------------
# Rule 1 / 6c: the basket for a judged span holds exactly the ten signal coins
# ---------------------------------------------------------------------------


def test_exact_signal_coins_guard_nine_ten_eleven() -> None:
    coins = list(data_mod.SIGNAL_COINS)
    ten: dict[str, float | None] = {c: 0.01 for c in coins}
    val, void = stream_mod.basket(ten, exact_signal_coins=True)
    assert void is False
    assert val == pytest.approx(0.01, abs=1e-15)

    nine = {c: 0.01 for c in coins[:9]}
    with pytest.raises(ValueError):
        stream_mod.basket(nine, exact_signal_coins=True)
    # The default keeps rule 6c's own check: nine coins give a non-void basket (nine valid of nine).
    assert stream_mod.basket(nine)[1] is False

    eleven = {**ten, "XYZUSDT": 0.01}
    with pytest.raises(ValueError):
        stream_mod.basket(eleven, exact_signal_coins=True)

    # Ten coins with one wrong name.
    swapped = {**{c: 0.01 for c in coins[:9]}, "XYZUSDT": 0.01}
    with pytest.raises(ValueError):
        stream_mod.basket(swapped, exact_signal_coins=True)

    stream_mod.require_signal_coins(coins)
    with pytest.raises(ValueError):
        stream_mod.require_signal_coins(coins[:9])
    with pytest.raises(ValueError):
        stream_mod.require_signal_coins([*coins, "XYZUSDT"])


def test_constant_filtered_stream_never_gives_a_small_p() -> None:
    """Ruling E2-04d-2: with at least one HIGH run the only constant filtered streams are 0 and -COST, no small p."""
    cost = stream_mod.COST
    n = 60

    # Case 0: one HIGH run on days 0 to 4, so X is 0 on every day, the exit day included (basket COST less COST).
    states0 = np.zeros(n, dtype=np.int64)
    states0[0:5] = 1
    basket0 = np.zeros(n)
    basket0[0:5] = 0.01
    basket0[5] = cost
    x0 = stream_mod.filtered_stream(basket0, states0, cost=cost)
    assert np.all(x0 == 0.0)
    s0 = stream_mod.sharpe(x0)
    assert math.isnan(s0)
    nulls0 = null_mod.null_sharpes(basket0, states0, np.random.default_rng(7), draws=50)
    assert null_mod.p_value(s0, nulls0) == 1.0

    # Case 1: five HIGH runs of length one, every day of X equals -COST.
    high_days = [10, 20, 30, 40, 50]
    states1 = np.zeros(n, dtype=np.int64)
    states1[high_days] = 1
    basket1 = np.full(n, -cost)
    basket1[high_days] = 0.01
    basket1[[d + 1 for d in high_days]] = 0.0
    x1 = stream_mod.filtered_stream(basket1, states1, cost=cost)
    assert np.all(x1 == -cost)
    s1 = stream_mod.sharpe(x1)
    assert math.isnan(s1) or s1 < 0.0
    nulls1 = null_mod.null_sharpes(basket1, states1, np.random.default_rng(7), draws=50)
    assert null_mod.p_value(s1, nulls1) == 1.0

    # The documented float edge: the rounded mean of a constant 0.1 differs from 0.1, so sd is a tiny positive
    # number and S is finite and huge. A later change of `sharpe` has to be seen here.
    assert math.isfinite(stream_mod.sharpe(np.full(3, 0.1)))
