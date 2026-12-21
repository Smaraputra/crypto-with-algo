"""Tests for horizon-v1 verdict boundaries and rule 12 reporting (rules 9 to 12)."""

from __future__ import annotations

import datetime as dt
import math
import statistics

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


# ---------------------------------------------------------------------------
# Rule 10: the circular-shift condition
# ---------------------------------------------------------------------------


def _verdict_with_circular(
    p: float, circular_p: float | None, *, required: bool = True, k: int = 15
) -> judge_mod.Verdict:
    return judge_mod.verdict(
        p=p,
        n_days=1400,
        k_spells=k,
        void_days=0,
        no_reading_days=0,
        high_days=200,
        circular_required=required,
        circular_p=circular_p,
    )


def test_verdict_circular_required_table() -> None:
    passed = _verdict_with_circular(0.05, 0.10)
    assert passed.status == judge_mod.VERDICT_PASS
    assert passed.circular_p == 0.10

    failed = _verdict_with_circular(0.05, 0.100001)
    assert failed.status == judge_mod.VERDICT_FAIL
    assert "rule_10_circular_p_above_0.10" in failed.reasons
    assert "rule_10_p_above_0.10" not in failed.reasons

    # p above 0.10 fails whatever the circular p is.
    for circ in (0.01, 0.5):
        v = _verdict_with_circular(0.100001, circ)
        assert v.status == judge_mod.VERDICT_FAIL
        assert "rule_10_p_above_0.10" in v.reasons

    # Rule 11 comes first, whatever p and the circular p are.
    cbd = _verdict_with_circular(0.001, 0.5, k=14)
    assert cbd.status == judge_mod.VERDICT_CANNOT_BE_DECIDED
    assert "rule_11a_k_under_15" in cbd.reasons
    cbd_p = _verdict_with_circular(float("nan"), 0.01)
    assert cbd_p.status == judge_mod.VERDICT_CANNOT_BE_DECIDED
    cbd_circ = _verdict_with_circular(0.05, float("nan"))
    assert cbd_circ.status == judge_mod.VERDICT_CANNOT_BE_DECIDED
    assert "non_finite_circular_p" in cbd_circ.reasons

    # circular_required without a circular p raises.
    with pytest.raises(ValueError):
        _verdict_with_circular(0.05, None)

    # With the defaults a circular p is recorded but changes nothing.
    ignored = _verdict_with_circular(0.05, 0.9, required=False)
    assert ignored.status == judge_mod.VERDICT_PASS
    default_call = judge_mod.verdict(0.05, 1400, 15, 0, 0, 200)
    assert default_call.status == judge_mod.VERDICT_PASS
    assert default_call.circular_p is None


# ---------------------------------------------------------------------------
# Rule 12: reported for trial F
# ---------------------------------------------------------------------------


def _flat_bars_for(d0: int, n_days: int, prices: list[float]) -> dict[str, data_mod.Bars]:
    coins = data_mod.SIGNAL_COINS
    t_arr = np.array([stream_mod.mark_ms(d0 + k) for k in range(n_days + 1)], dtype=np.int64)
    o_arr = np.array(prices, dtype=np.float64)
    v_arr = np.full(n_days + 1, 10.0, dtype=np.float64)
    bars = data_mod.Bars(t=t_arr, o=o_arr, h=o_arr, l=o_arr, c=o_arr, v=v_arr)
    return {c: bars for c in coins}


def test_reported_trial_f_counts_flag_readings_and_flag_ranks() -> None:
    d0 = _day_num(2025, 1, 1)
    n_days = 20
    states_list = [0, 0, 1, 0, 1, 1, 0, 0, 1, 0, 0, 1, 0, 1, 0, 0, 1, 1, 0, 0]
    states = {d0 + i: s for i, s in enumerate(states_list)}
    # The flag has no reading on days 3 and 4 and 11 (three days).
    readings = {d0 + i: (0.9 if states_list[i] == 1 else 0.3) for i in range(n_days) if i not in (3, 4, 11)}
    prices = [100.0]
    for s in states_list:
        prices.append(prices[-1] * (0.97 if s == 1 else 1.01))
    bars_by_coin = _flat_bars_for(d0, n_days, prices)
    coins = data_mod.SIGNAL_COINS
    sett = {c: data_mod.Settlements.empty() for c in coins}
    rv_by_coin = {c: {d0 + i: 0.001 for i in range(n_days)} for c in coins}
    # Flag ranks passed in place of forecasts: coin 0 lacks days 5 and 6, coin 4 lacks day 19.
    ranks_by_coin: dict[str, dict[int, float]] = {c: {d0 + i: 0.5 for i in range(n_days)} for c in coins}
    del ranks_by_coin[coins[0]][d0 + 5]
    del ranks_by_coin[coins[0]][d0 + 6]
    del ranks_by_coin[coins[4]][d0 + 19]

    rng = np.random.default_rng(null_mod.SEED_F)
    rep = judge_mod.reported(
        bars_by_coin,
        sett,
        states,
        readings,
        rng,
        rv_by_coin=rv_by_coin,
        forecasts_by_coin=ranks_by_coin,
        draws=40,
        circular_draws=15,
        trial="F",
    )
    assert rep.trial == "F"
    assert rep.days_without_reading == 3
    assert rep.days_without_flag_rank_per_coin == {c: {0: 2, 4: 1}.get(i, 0) for i, c in enumerate(coins)}
    assert rep.days_without_forecast_per_coin == {}
    assert rep.n_days == 20
    assert rep.k_spells == 6
    assert rep.high_days == 8

    # The caller's generator is used as given: same draws as calling the null functions on SEED_F directly.
    expected_b = np.array([-0.03 if s == 1 else 0.01 for s in states_list], dtype=np.float64)
    rng2 = np.random.default_rng(null_mod.SEED_F)
    null_s = null_mod.null_sharpes(expected_b, states_list, rng2, draws=40)
    assert rep.p == null_mod.p_value(rep.s, null_s)
    assert rep.circular_shift_p == null_mod.circular_shift_p(expected_b, states_list, rng2, draws=15)

    # Trial M leaves the new field empty and fills the old one.
    rep_m = judge_mod.reported(
        bars_by_coin,
        sett,
        states,
        readings,
        np.random.default_rng(null_mod.SEED),
        rv_by_coin=rv_by_coin,
        forecasts_by_coin=ranks_by_coin,
        draws=40,
        circular_draws=15,
    )
    assert rep_m.trial == "M"
    assert rep_m.days_without_flag_rank_per_coin == {}
    assert rep_m.days_without_forecast_per_coin == rep.days_without_flag_rank_per_coin


def test_reported_trial_f_computes_flag_ranks_from_rv_when_not_given() -> None:
    d0 = _day_num(2025, 1, 1)
    n_days = 12
    states_list = [0, 0, 1, 0, 1, 1, 0, 0, 1, 0, 0, 1]
    states = {d0 + i: s for i, s in enumerate(states_list)}
    readings = {d0 + i: 0.5 for i in range(n_days)}
    prices = [100.0]
    for s in states_list:
        prices.append(prices[-1] * (0.97 if s == 1 else 1.01))
    bars_by_coin = _flat_bars_for(d0, n_days, prices)
    coins = data_mod.SIGNAL_COINS
    sett = {c: data_mod.Settlements.empty() for c in coins}
    # 12 days of RV can never give 330 window days, so no coin has a flag rank on any judged day.
    rv_by_coin = {c: {d0 + i: 0.001 + 0.0001 * i for i in range(n_days)} for c in coins}
    rep = judge_mod.reported(
        bars_by_coin,
        sett,
        states,
        readings,
        np.random.default_rng(null_mod.SEED_F),
        rv_by_coin=rv_by_coin,
        draws=10,
        circular_draws=10,
        trial="F",
    )
    assert rep.days_without_flag_rank_per_coin == {c: 12 for c in coins}

    with pytest.raises(ValueError):
        judge_mod.reported(
            bars_by_coin, sett, states, readings, np.random.default_rng(1), rv_by_coin=rv_by_coin, trial="X"
        )


def test_reported_refuses_anything_but_the_ten_signal_coins() -> None:
    d0 = _day_num(2025, 1, 1)
    n_days = 6
    states_list = [0, 1, 1, 0, 0, 1]
    states = {d0 + i: s for i, s in enumerate(states_list)}
    prices = [100.0 + i for i in range(n_days + 1)]
    bars_by_coin = _flat_bars_for(d0, n_days, prices)
    coins = data_mod.SIGNAL_COINS
    nine = {c: bars_by_coin[c] for c in coins[:9]}
    sett = {c: data_mod.Settlements.empty() for c in coins}
    with pytest.raises(ValueError):
        judge_mod.reported(nine, sett, states, {}, np.random.default_rng(1), rv_by_coin={}, forecasts_by_coin={})


# ---------------------------------------------------------------------------
# Rule 12: the two states side by side
# ---------------------------------------------------------------------------


def test_side_by_side_hand_made_twelve_days() -> None:
    b = [0.01, 0.03, -0.02, 0.00, 0.02, -0.01, 0.04, 0.01, -0.03, 0.02, 0.05, -0.04]
    m = [1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0]
    f = [1, 1, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0]
    # both HIGH: days 0, 1. only M: 2, 3. only F: 4, 5, 6. neither: 7 to 11.
    res = judge_mod.side_by_side(b, m, f)
    assert (res.both_high.n_days, res.only_model.n_days, res.only_flag.n_days, res.neither.n_days) == (2, 2, 3, 5)
    assert res.both_high.b_mean == pytest.approx(0.02, abs=1e-15)
    assert res.both_high.b_var == pytest.approx(statistics.variance([0.01, 0.03]), rel=1e-12)
    assert res.only_model.b_mean == pytest.approx(-0.01, abs=1e-15)
    assert res.only_model.b_var == pytest.approx(statistics.variance([-0.02, 0.00]), rel=1e-12)
    assert res.only_flag.b_mean == pytest.approx(statistics.mean([0.02, -0.01, 0.04]), rel=1e-12)
    assert res.only_flag.b_var == pytest.approx(statistics.variance([0.02, -0.01, 0.04]), rel=1e-12)
    neither = [0.01, -0.03, 0.02, 0.05, -0.04]
    assert res.neither.b_mean == pytest.approx(statistics.mean(neither), rel=1e-12)
    assert res.neither.b_var == pytest.approx(statistics.variance(neither), rel=1e-12)

    s_m = stream_mod.sharpe(stream_mod.filtered_stream(b, m))
    s_f = stream_mod.sharpe(stream_mod.filtered_stream(b, f))
    assert res.s_model == pytest.approx(s_m, rel=1e-15)
    assert res.s_flag == pytest.approx(s_f, rel=1e-15)
    assert res.s_difference == pytest.approx(s_m - s_f, rel=1e-12)
    assert res.s_annual_difference == pytest.approx((s_m - s_f) * math.sqrt(365), rel=1e-12)
    # Each trial pays its own position changes: M changes once, F changes four times.
    x_m = stream_mod.filtered_stream(b, m)
    assert x_m[4] == pytest.approx(0.02 - stream_mod.COST, abs=1e-15)
    x_f = stream_mod.filtered_stream(b, f)
    assert float(np.sum(b) - np.sum(x_f)) != float(np.sum(b) - np.sum(x_m))

    # Mappings by day give the same view.
    as_map = judge_mod.side_by_side(
        {100 + i: v for i, v in enumerate(b)},
        {100 + i: v for i, v in enumerate(m)},
        {100 + i: v for i, v in enumerate(f)},
    )
    assert as_map == res


def test_side_by_side_empty_and_single_day_sets() -> None:
    b = [0.01, 0.02, -0.01, 0.03, -0.02, 0.01]
    m = [1, 1, 0, 0, 0, 1]
    f = [1, 0, 0, 0, 0, 1]  # F is HIGH only where M is: the only-flag set is empty
    res = judge_mod.side_by_side(b, m, f)
    assert res.only_flag.n_days == 0
    assert math.isnan(res.only_flag.b_mean)
    assert math.isnan(res.only_flag.b_var)
    assert res.only_model.n_days == 1
    assert res.only_model.b_mean == pytest.approx(0.02, abs=1e-15)
    assert math.isnan(res.only_model.b_var)
    assert res.both_high.n_days == 2
    assert res.neither.n_days == 3

    with pytest.raises(ValueError):
        judge_mod.side_by_side(b, m, f[:-1])
    with pytest.raises(ValueError):
        judge_mod.side_by_side({1: 0.0, 2: 0.1}, {1: 0, 2: 1}, {2: 0, 3: 1})


# ---------------------------------------------------------------------------
# Trial M's numbers must not change (pinned at the head 2504f583, before brief 03)
# ---------------------------------------------------------------------------


def test_trial_m_permutation_p_and_circular_p_are_pinned() -> None:
    d0 = _day_num(2025, 1, 1)
    n = 300
    gen = np.random.default_rng(424242)
    readings = {d0 + i: float(gen.uniform()) for i in range(n)}
    states = state_mod.state_series(readings, d0, d0 + n - 1)
    coins = data_mod.SIGNAL_COINS
    bars_by_coin: dict[str, data_mod.Bars] = {}
    for coin in coins:
        steps = gen.normal(0.0004, 0.02, size=n)
        prices = 100.0 * np.concatenate(([1.0], np.cumprod(1.0 + steps)))
        t_arr = np.array([stream_mod.mark_ms(d0 + k) for k in range(n + 1)], dtype=np.int64)
        v_arr = np.full(n + 1, 10.0)
        bars_by_coin[coin] = data_mod.Bars(t=t_arr, o=prices, h=prices, l=prices, c=prices, v=v_arr)
    sett = {c: data_mod.Settlements.empty() for c in coins}

    rng = np.random.default_rng(null_mod.SEED)
    rep = judge_mod.reported(
        bars_by_coin,
        sett,
        states,
        readings,
        rng,
        rv_by_coin={c: {} for c in coins},
        forecasts_by_coin={c: {} for c in coins},
        draws=1000,
        circular_draws=300,
    )
    # Literals captured from the code at the head before brief 03 changed judge.py.
    assert rep.k_spells == 19
    assert rep.high_days == 100
    assert rep.s == pytest.approx(0.07901370916838349, rel=1e-12, abs=0.0)
    assert rep.p == 0.33266733266733267
    assert rep.circular_shift_p == 0.34551495016611294


def test_reported_passes_the_circular_condition_to_the_verdict() -> None:
    d0 = _day_num(2025, 1, 1)
    n_days = 20
    states_list = [0, 0, 1, 0, 1, 1, 0, 0, 1, 0, 0, 1, 0, 1, 0, 0, 1, 1, 0, 0]
    states = {d0 + i: s for i, s in enumerate(states_list)}
    readings = {d0 + i: (0.9 if s == 1 else 0.3) for i, s in enumerate(states_list)}
    prices = [100.0]
    for s in states_list:
        prices.append(prices[-1] * (0.97 if s == 1 else 1.01))
    bars_by_coin = _flat_bars_for(d0, n_days, prices)
    coins = data_mod.SIGNAL_COINS
    sett = {c: data_mod.Settlements.empty() for c in coins}
    rv_by_coin = {c: {d0 + i: 0.001 for i in range(n_days)} for c in coins}
    values = {c: {d0 + i: 0.5 for i in range(n_days)} for c in coins}

    def run(circular_required: bool) -> judge_mod.ReportedMetrics:
        return judge_mod.reported(
            bars_by_coin,
            sett,
            states,
            readings,
            np.random.default_rng(null_mod.SEED),
            rv_by_coin=rv_by_coin,
            forecasts_by_coin=values,
            draws=40,
            circular_draws=15,
            circular_required=circular_required,
        )

    plain = run(False)
    strict = run(True)
    # Rule 8: the draws do not depend on the condition, only the verdict reads the circular-shift p.
    assert strict.p == plain.p
    assert strict.circular_shift_p == plain.circular_shift_p
    assert plain.verdict.circular_p is None
    assert strict.verdict.circular_p == strict.circular_shift_p
    expected = judge_mod.verdict(
        p=strict.p,
        n_days=strict.n_days,
        k_spells=strict.k_spells,
        void_days=strict.void_days,
        no_reading_days=strict.days_without_reading,
        high_days=strict.high_days,
        circular_required=True,
        circular_p=strict.circular_shift_p,
    )
    assert strict.verdict == expected
