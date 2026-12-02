"""Tests for horizon-v1 verdict boundaries and rule 12 reporting (rules 9 to 12)."""

from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pytest

from horizon.v1 import data as data_mod
from horizon.v1 import judge as judge_mod
from horizon.v1 import null as null_mod
from horizon.v1 import state as state_mod
from horizon.v1 import stream as stream_mod

_EPOCH_DT = dt.datetime(1970, 1, 1, 0, 0, 0, tzinfo=dt.UTC)


def _day_num(year: int, month: int, day: int) -> int:
    cur = dt.datetime(year, month, day, 0, 0, 0, tzinfo=dt.UTC)
    return int((cur - _EPOCH_DT).total_seconds()) // state_mod.SECONDS_PER_DAY


# ---------------------------------------------------------------------------
# Rules 9, 10, 11: verdict and all strict vs non-strict boundaries
# ---------------------------------------------------------------------------


def test_verdict_pass_and_fail_p_boundary() -> None:
    v_pass = judge_mod.verdict(
        p=0.10,
        n_days=1400,
        k_spells=15,
        void_days=0,
        no_reading_days=0,
        high_days=140,
    )
    assert v_pass.status == judge_mod.VERDICT_PASS
    assert v_pass.reasons == ()

    v_fail = judge_mod.verdict(
        p=0.100001,
        n_days=1400,
        k_spells=15,
        void_days=0,
        no_reading_days=0,
        high_days=140,
    )
    assert v_fail.status == judge_mod.VERDICT_FAIL
    assert "rule_10_p_above_0.10" in v_fail.reasons


def test_verdict_rule_11a_k_spells_boundary() -> None:
    v_14 = judge_mod.verdict(p=0.001, n_days=1400, k_spells=14, void_days=0, no_reading_days=0, high_days=200)
    assert v_14.status == judge_mod.VERDICT_CANNOT_BE_DECIDED
    assert "rule_11a_k_under_15" in v_14.reasons

    v_15 = judge_mod.verdict(p=0.001, n_days=1400, k_spells=15, void_days=0, no_reading_days=0, high_days=200)
    assert v_15.status == judge_mod.VERDICT_PASS


def test_verdict_rule_11b_void_share_boundary() -> None:
    # 28 / 1400 = 0.02 exact (NOT > 0.02) -> PASS
    v_ok = judge_mod.verdict(p=0.05, n_days=1400, k_spells=15, void_days=28, no_reading_days=0, high_days=200)
    assert v_ok.status == judge_mod.VERDICT_PASS

    # 29 / 1400 > 0.02 -> CANNOT_BE_DECIDED
    v_bad = judge_mod.verdict(p=0.05, n_days=1400, k_spells=15, void_days=29, no_reading_days=0, high_days=200)
    assert v_bad.status == judge_mod.VERDICT_CANNOT_BE_DECIDED
    assert "rule_11b_void_over_2pct" in v_bad.reasons


def test_verdict_rule_11c_no_reading_share_boundary() -> None:
    # 28 / 1400 = 0.02 exact -> PASS
    v_ok = judge_mod.verdict(p=0.05, n_days=1400, k_spells=15, void_days=0, no_reading_days=28, high_days=200)
    assert v_ok.status == judge_mod.VERDICT_PASS

    # 29 / 1400 > 0.02 -> CANNOT_BE_DECIDED
    v_bad = judge_mod.verdict(p=0.05, n_days=1400, k_spells=15, void_days=0, no_reading_days=29, high_days=200)
    assert v_bad.status == judge_mod.VERDICT_CANNOT_BE_DECIDED
    assert "rule_11c_no_reading_over_2pct" in v_bad.reasons


def test_verdict_rule_11d_high_share_boundaries() -> None:
    # 139 / 1400 < 0.10 -> CANNOT_BE_DECIDED
    v_low = judge_mod.verdict(p=0.05, n_days=1400, k_spells=15, void_days=0, no_reading_days=0, high_days=139)
    assert v_low.status == judge_mod.VERDICT_CANNOT_BE_DECIDED
    assert "rule_11d_high_share_under_10pct" in v_low.reasons

    # 140 / 1400 == 0.10 -> PASS
    v_at_min = judge_mod.verdict(p=0.05, n_days=1400, k_spells=15, void_days=0, no_reading_days=0, high_days=140)
    assert v_at_min.status == judge_mod.VERDICT_PASS

    # 840 / 1400 == 0.60 -> PASS
    v_at_max = judge_mod.verdict(p=0.05, n_days=1400, k_spells=15, void_days=0, no_reading_days=0, high_days=840)
    assert v_at_max.status == judge_mod.VERDICT_PASS

    # 841 / 1400 > 0.60 -> CANNOT_BE_DECIDED
    v_high = judge_mod.verdict(p=0.05, n_days=1400, k_spells=15, void_days=0, no_reading_days=0, high_days=841)
    assert v_high.status == judge_mod.VERDICT_CANNOT_BE_DECIDED
    assert "rule_11d_high_share_over_60pct" in v_high.reasons


def test_verdict_rule_11e_n_days_boundary_and_nan_p() -> None:
    v_1399 = judge_mod.verdict(p=0.01, n_days=1399, k_spells=15, void_days=0, no_reading_days=0, high_days=200)
    assert v_1399.status == judge_mod.VERDICT_CANNOT_BE_DECIDED
    assert "rule_11e_n_under_1400" in v_1399.reasons

    v_1400 = judge_mod.verdict(p=0.01, n_days=1400, k_spells=15, void_days=0, no_reading_days=0, high_days=200)
    assert v_1400.status == judge_mod.VERDICT_PASS

    v_nan = judge_mod.verdict(p=float("nan"), n_days=1400, k_spells=15, void_days=0, no_reading_days=0, high_days=200)
    assert v_nan.status == judge_mod.VERDICT_CANNOT_BE_DECIDED
    assert "non_finite_p" in v_nan.reasons


# ---------------------------------------------------------------------------
# Rule 12: episodes and settlement gap boundaries
# ---------------------------------------------------------------------------


def test_count_episodes_gap_29_vs_30_normal_days() -> None:
    assert judge_mod.count_episodes([]) == 0
    assert judge_mod.count_episodes([(10, 5)]) == 1
    # Spell 1 occupies 10..14; spell 2 at 44 leaves 44 - 15 = 29 NORMAL days (< 30) -> merged (1 episode).
    assert judge_mod.count_episodes([(10, 5), (44, 3)]) == 1
    # Spell 2 at 45 leaves 45 - 15 = 30 NORMAL days (not < 30) -> 2 episodes.
    assert judge_mod.count_episodes([(10, 5), (45, 3)]) == 2
    # Chained merge across 3 spells: gaps 29 and 10 -> 1 episode.
    assert judge_mod.count_episodes([(10, 5), (44, 3), (57, 2)]) == 1


def test_count_settlement_gaps_8h1m_boundary() -> None:
    d0 = _day_num(2025, 1, 1)
    start_ms = stream_mod.mark_ms(d0)
    end_ms = stream_mod.mark_ms(d0 + 2)
    max_gap = judge_mod.MAX_SETTLEMENT_GAP_MS
    assert max_gap == 28_860_000

    # Exact 8 h 1 min gap (28_860_000 ms) is NOT > 8 h 1 min -> 0 gaps.
    sett_at_limit = data_mod.Settlements(
        t=np.array([start_ms + 1_000, start_ms + 1_000 + max_gap], dtype=np.int64),
        rate=np.array([0.0001, 0.0001], dtype=np.float64),
        interval_hours=np.array([8.0, 8.0], dtype=np.float64),
    )
    assert judge_mod.count_settlement_gaps(sett_at_limit, start_ms, end_ms) == 0

    # 8 h 1 min + 1 ms -> 1 gap.
    sett_over_limit = data_mod.Settlements(
        t=np.array([start_ms + 1_000, start_ms + 1_000 + max_gap + 1], dtype=np.int64),
        rate=np.array([0.0001, 0.0001], dtype=np.float64),
        interval_hours=np.array([8.0, 8.0], dtype=np.float64),
    )
    assert judge_mod.count_settlement_gaps(sett_over_limit, start_ms, end_ms) == 1

    # Missing 08:00 UTC settlement between 00:00 (<= start_ms) and 16:00 (> start_ms) -> 1 gap.
    t_00 = d0 * data_mod.MS_PER_DAY
    t_16 = t_00 + 16 * 3_600_000
    sett_missing_08 = data_mod.Settlements(
        t=np.array([t_00, t_16], dtype=np.int64),
        rate=np.array([0.0001, 0.0001], dtype=np.float64),
        interval_hours=np.array([8.0, 8.0], dtype=np.float64),
    )
    assert judge_mod.count_settlement_gaps(sett_missing_08, start_ms, end_ms) == 1


# ---------------------------------------------------------------------------
# Rule 12: reported end-to-end hand-computed synthetic test
# ---------------------------------------------------------------------------


def test_reported_hand_computed_end_to_end_synthetic() -> None:
    d0 = _day_num(2024, 12, 22)
    n_days = 20  # d0..d0+9 in 2024 (10 days), d0+10..d0+19 in 2025 (10 days)
    states_list = [
        0,
        0,
        0,
        0,  # 0..3 NORMAL
        1,
        1,
        1,  # 4..6 HIGH (spell 1)
        0,
        0,
        0,
        0,
        0,  # 7..11 NORMAL (5 < 30 gap -> merged into 1 episode)
        1,
        1,
        1,
        1,  # 12..15 HIGH (spell 2)
        0,
        0,
        0,
        0,  # 16..19 NORMAL
    ]
    states = {d0 + i: s for i, s in enumerate(states_list)}
    # Reading missing on d0 + 8 -> days_without_reading == 1.
    readings = {d0 + i: (0.85 if states_list[i] == 1 else 0.30) for i in range(n_days) if i != 8}

    # Construct prices for d0..d0+20: +2% on NORMAL days, -4% on HIGH days.
    daily_rets = [-0.04 if s == 1 else 0.02 for s in states_list]
    prices = [100.0]
    for r in daily_rets:
        prices.append(prices[-1] * (1.0 + r))

    coins = data_mod.SIGNAL_COINS
    bars_by_coin: dict[str, data_mod.Bars] = {}
    for idx, coin in enumerate(coins):
        # Drop mark at d0 (JUDGE_FIRST) for coins 7, 8, 9 -> d0 is a void day (7 valid < 8).
        mark_days = list(range(1, n_days + 1)) if idx >= 7 else list(range(n_days + 1))
        t_arr = np.array([stream_mod.mark_ms(d0 + k) for k in mark_days], dtype=np.int64)
        o_arr = np.array([prices[k] for k in mark_days], dtype=np.float64)
        v_arr = np.full(len(mark_days), 10.0, dtype=np.float64)
        bars_by_coin[coin] = data_mod.Bars(t=t_arr, o=o_arr, h=o_arr, l=o_arr, c=o_arr, v=v_arr)

    settlements_by_coin: dict[str, data_mod.Settlements] = {c: data_mod.Settlements.empty() for c in coins}
    # BTC has +0.01 funding on d0+1 -> R(BTC, d0+1) = 0.01 -> B[1] = 0.019.
    settlements_by_coin["BTCUSDT"] = data_mod.Settlements(
        t=np.array([stream_mod.mark_ms(d0 + 1) + 3_600_000], dtype=np.int64),
        rate=np.array([0.01], dtype=np.float64),
        interval_hours=np.array([8.0], dtype=np.float64),
    )
    # ETH has 2 zero-rate settlements 29,000,000 ms apart (> 8 h 1 min).
    eth_t0 = stream_mod.mark_ms(d0 + 3) + 1_000
    settlements_by_coin["ETHUSDT"] = data_mod.Settlements(
        t=np.array([eth_t0, eth_t0 + 29_000_000], dtype=np.int64),
        rate=np.array([0.0, 0.0], dtype=np.float64),
        interval_hours=np.array([8.0, 8.0], dtype=np.float64),
    )

    rv_by_coin = {c: {d0 + i: 0.001 for i in range(n_days)} for c in coins}
    # Remove 1 RV day on coin 0 for invalid_days check.
    del rv_by_coin[coins[0]][d0 + 5]
    fc_by_coin = {c: {d0 + i: 0.001 for i in range(n_days)} for c in coins}
    del fc_by_coin[coins[2]][d0 + 6]
    del fc_by_coin[coins[2]][d0 + 7]

    rng1 = np.random.default_rng(null_mod.SEED)
    rep = judge_mod.reported(
        bars_by_coin=bars_by_coin,
        settlements_by_coin=settlements_by_coin,
        states=states,
        readings=readings,
        rng=rng1,
        rv_by_coin=rv_by_coin,
        forecasts_by_coin=fc_by_coin,
        draws=50,
        circular_draws=20,
    )

    expected_b = np.array(
        [
            0.0,
            0.019,
            0.02,
            0.02,
            -0.04,
            -0.04,
            -0.04,
            0.02,
            0.02,
            0.02,
            0.02,
            0.02,
            -0.04,
            -0.04,
            -0.04,
            -0.04,
            0.02,
            0.02,
            0.02,
            0.02,
        ],
        dtype=np.float64,
    )
    expected_x = stream_mod.filtered_stream(expected_b, states_list)

    assert rep.n_days == 20
    assert rep.k_spells == 2
    assert rep.judge_first == d0
    assert rep.judge_last == d0 + 19
    assert rep.high_days == 7
    assert rep.high_share == pytest.approx(7 / 20, abs=1e-15)
    assert rep.high_run_lengths == (3, 4)
    assert rep.normal_run_lengths == (4, 5, 4)
    assert rep.episodes == 1

    assert rep.s == pytest.approx(stream_mod.sharpe(expected_x), rel=1e-12)
    assert rep.s_annual == pytest.approx(rep.s * math.sqrt(365), rel=1e-12)
    assert rep.unfiltered_s == pytest.approx(stream_mod.sharpe(expected_b), rel=1e-12)
    assert rep.unfiltered_s_annual == pytest.approx(rep.unfiltered_s * math.sqrt(365), rel=1e-12)

    assert rep.b_high_mean == pytest.approx(-0.04, abs=1e-15)
    assert rep.b_high_var == pytest.approx(0.0, abs=1e-15)
    b_norm = expected_b[np.array(states_list) == 0]
    assert rep.b_normal_mean == pytest.approx(float(np.mean(b_norm)), rel=1e-12)
    assert rep.b_normal_var == pytest.approx(float(np.var(b_norm, ddof=1)), rel=1e-12)

    assert rep.mean_log_wealth == pytest.approx(stream_mod.mean_log_wealth(expected_x), rel=1e-12)
    assert rep.max_drawdown == pytest.approx(stream_mod.max_drawdown(expected_x), rel=1e-12)
    assert rep.calmar == pytest.approx(stream_mod.calmar(expected_x), rel=1e-12)

    assert set(rep.by_year.keys()) == {2024, 2025}
    assert rep.by_year[2024].n_days == 10
    assert rep.by_year[2025].n_days == 10
    assert rep.by_year[2024].s == pytest.approx(stream_mod.sharpe(expected_x[:10]), rel=1e-12)
    assert rep.by_year[2025].s == pytest.approx(stream_mod.sharpe(expected_x[10:]), rel=1e-12)

    assert sum(rep.coin_shares.values()) == pytest.approx(1.0, abs=1e-12)
    assert rep.coin_shares["BTCUSDT"] < rep.coin_shares["SOLUSDT"]
    assert rep.top5_spells_share == pytest.approx(1.0, abs=1e-12)

    assert rep.void_days == 1
    assert rep.days_without_reading == 1
    assert rep.invalid_marks_per_coin == {c: (1 if i >= 7 else 0) for i, c in enumerate(coins)}
    assert rep.invalid_return_days_per_coin == {c: (1 if i >= 7 else 0) for i, c in enumerate(coins)}
    assert rep.invalid_days_per_coin == {c: (1 if i == 0 else 0) for i, c in enumerate(coins)}
    assert rep.days_without_forecast_per_coin == {c: (2 if i == 2 else 0) for i, c in enumerate(coins)}
    assert rep.settlement_gaps_per_coin == {c: (1 if c == "ETHUSDT" else 0) for c in coins}
    assert rep.verdict.status == judge_mod.VERDICT_CANNOT_BE_DECIDED

    # Bit-for-bit RNG equivalence with calling null_sharpes then circular_shift_p directly.
    rng2 = np.random.default_rng(null_mod.SEED)
    null_s = null_mod.null_sharpes(expected_b, states_list, rng2, draws=50)
    expected_p = null_mod.p_value(rep.s, null_s)
    expected_circ_p = null_mod.circular_shift_p(expected_b, states_list, rng2, draws=20)
    assert rep.p == expected_p
    assert rep.circular_shift_p == expected_circ_p


def test_reported_top5_spells_share_with_seven_spells() -> None:
    d0 = _day_num(2025, 1, 1)
    # 7 spells of 1 HIGH day separated by 1 NORMAL day each (15 days total).
    # First 5 spells avoid -0.05 each; last 2 spells avoid -0.01 each.
    states_list = [0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0]
    b_list = [
        0.01,
        -0.05,
        0.01,
        -0.05,
        0.01,
        -0.05,
        0.01,
        -0.05,
        0.01,
        -0.05,
        0.01,
        -0.01,
        0.01,
        -0.01,
        0.01,
    ]
    prices = [100.0]
    for r in b_list:
        prices.append(prices[-1] * (1.0 + r))

    coins = data_mod.SIGNAL_COINS
    t_arr = np.array([stream_mod.mark_ms(d0 + k) for k in range(len(prices))], dtype=np.int64)
    o_arr = np.array(prices, dtype=np.float64)
    v_arr = np.full(len(prices), 10.0, dtype=np.float64)
    bars = data_mod.Bars(t=t_arr, o=o_arr, h=o_arr, l=o_arr, c=o_arr, v=v_arr)
    bars_by_coin = {c: bars for c in coins}
    sett_by_coin = {c: data_mod.Settlements.empty() for c in coins}
    states = {d0 + i: s for i, s in enumerate(states_list)}
    readings = {d0 + i: (0.9 if s == 1 else 0.2) for i, s in enumerate(states_list)}

    rng = np.random.default_rng(null_mod.SEED)
    rep = judge_mod.reported(bars_by_coin, sett_by_coin, states, readings, rng, draws=10, circular_draws=10)

    c = stream_mod.COST
    big = 0.05 - 2 * c
    small = 0.01 - 2 * c
    expected_share = (5 * big) / (5 * big + 2 * small)
    assert rep.k_spells == 7
    assert rep.top5_spells_share == pytest.approx(expected_share, rel=1e-12)
