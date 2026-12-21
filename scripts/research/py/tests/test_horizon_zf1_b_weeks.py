"""Tests of the cells, the scaling, the week values, the estimate and the harm sign of horizon.zf1.estimate (Part B)."""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any

import numpy as np
import pytest
from scipy import stats

from horizon.zf1 import estimate as est
from horizon.zf1 import lock
from tests.test_horizon_zf1_b_support import (
    loop_estimate,
    loop_week_values,
    make_sums,
    row,
    uniform_weeks,
    week,
)

# ---------------------------------------------------------------- cells and scaling


def test_cell_values_on_four_cells() -> None:
    n_z = [1, 2, 3, 4]
    sum_z = [2.0, 3.0, 9.0, 10.0]
    n_p = [1, 1, 2, 5]
    sum_p = [1.0, 4.0, 5.0, 20.0]
    d, w = est.cell_values(
        np.array(n_z, dtype=np.int64),
        np.array(sum_z),
        np.array(n_p, dtype=np.int64),
        np.array(sum_p),
    )
    for i in range(4):
        expected_d = Fraction(sum_z[i]) / n_z[i] - Fraction(sum_p[i]) / n_p[i]
        expected_w = Fraction(n_z[i] * n_p[i], n_z[i] + n_p[i])
        assert d[i] == pytest.approx(float(expected_d), rel=1e-12)
        assert w[i] == pytest.approx(float(expected_w), rel=1e-12)


@pytest.mark.parametrize(("n_z", "n_p"), [(0, 3), (3, 0), (0, 0)])
def test_cell_values_refuses_a_cell_that_is_not_usable(n_z: int, n_p: int) -> None:
    with pytest.raises(ValueError):
        est.cell_values(np.array([2, n_z]), np.array([1.0, 0.0]), np.array([2, n_p]), np.array([1.0, 0.0]))


def test_scaling_per_cell_and_per_market_week_agree_in_three_markets() -> None:
    s_ref = 1.5
    # market -> (S*_kv, cells as (n_z, sum_z, n_p, sum_p)), every difference far from zero
    markets = {
        1: (0.5, [(2, 10.0, 1, 4.0), (3, 12.0, 2, 3.0)]),
        2: (2.0, [(1, 9.0, 1, 2.0), (4, 20.0, 2, 4.0)]),
        3: (5.0, [(2, 14.0, 3, 6.0)]),
    }
    rows = []
    per_cell = {}
    for market, (s_star, cells) in markets.items():
        sum_wd = Fraction(0)
        sum_w = Fraction(0)
        sum_we = Fraction(0)
        for n_z, sum_z, n_p, sum_p in cells:
            d = Fraction(sum_z) / n_z - Fraction(sum_p) / n_p
            w = Fraction(n_z * n_p, n_z + n_p)
            e = d * Fraction(s_ref) / Fraction(s_star)
            sum_wd += w * d
            sum_w += w
            sum_we += w * e
        per_cell[market] = float(sum_we)
        rows.append(row(week(0), market, sum_wd=float(sum_wd), sum_w=float(sum_w), cells=len(cells), s_star=s_star))
    scaled = est.scaled_week_market(make_sums(rows), s_ref)
    for i, market in enumerate(markets):
        assert scaled[i] == pytest.approx(per_cell[market], rel=1e-12)


@pytest.mark.parametrize("bad", [0.0, -1.0, math.nan, math.inf])
def test_scaling_refuses_an_s_ref_that_is_not_finite_and_above_zero(bad: float) -> None:
    with pytest.raises(ValueError):
        est.scaled_week_market(make_sums([row(week(0), 1, sum_wd=1.0, sum_w=1.0, cells=1)]), bad)


# ---------------------------------------------------------------- week values


def test_a_week_with_4999_usable_cells_is_not_kept_and_one_with_5000_is() -> None:
    rows = [
        row(week(0), 1, sum_wd=2499.5, sum_w=4999.0, cells=4999),
        row(week(1), 1, sum_wd=5000.0, sum_w=5000.0, cells=5000),
    ]
    series = est.week_values(make_sums(rows), 1.0)
    assert series.weeks.tolist() == [week(1)]
    assert series.u.tolist() == [1.0]
    assert series.left_out.tolist() == []


def test_the_cells_of_two_markets_of_one_week_are_added_before_the_threshold() -> None:
    rows = [
        row(week(0), 1, sum_wd=1.0, sum_w=2.0, cells=2500),
        row(week(0), 2, sum_wd=1.0, sum_w=2.0, cells=2500),
    ]
    assert est.week_values(make_sums(rows), 1.0).weeks.tolist() == [week(0)]


def test_a_given_set_of_weeks_leaves_out_a_kept_week_with_no_usable_cell_and_counts_it() -> None:
    rows = [
        row(week(0), 1, sum_wd=3.0, sum_w=2.0, cells=2),
        row(week(1), 1, sum_wd=0.0, sum_w=0.0, cells=0),
        row(week(2), 1, sum_wd=5.0, sum_w=4.0, cells=3),
    ]
    kept = {week(0), week(1), week(2), week(3)}
    series = est.week_values(make_sums(rows), 1.0, kept)
    assert series.weeks.tolist() == [week(0), week(2)]
    assert series.u.tolist() == [1.5, 1.25]
    assert series.left_out.tolist() == [week(1), week(3)]


def test_a_given_set_of_weeks_ignores_the_weeks_that_are_not_in_it() -> None:
    rows = [row(week(0), 1, sum_wd=3.0, sum_w=2.0, cells=2), row(week(1), 1, sum_wd=5.0, sum_w=4.0, cells=3)]
    series = est.week_values(make_sums(rows), 1.0, [week(1)])
    assert series.weeks.tolist() == [week(1)]
    assert series.left_out.tolist() == []


def test_rows_without_usable_cells_leave_the_week_value_unchanged() -> None:
    base = [
        row(week(0), 1, sum_wd=3.0, sum_w=2.0, cells=6000, s_star=1.25),
        row(week(0), 2, sum_wd=7.0, sum_w=5.0, cells=1, s_star=2.5),
    ]
    extra = [row(week(0), 3, sum_wd=0.0, sum_w=0.0, cells=0, s_star=9.0)]
    plain = est.week_values(make_sums(base), 1.5)
    padded = est.week_values(make_sums(base + extra), 1.5)
    assert padded.weeks.tolist() == plain.weeks.tolist()
    assert padded.u.tolist() == plain.u.tolist()


def three_markets_eight_weeks() -> list[dict]:
    rows = []
    for k in range(8):
        for market, s_star in ((1, 0.75), (2, 1.75), (3, 4.5)):
            rows.append(
                row(
                    week(k),
                    market,
                    sum_wd=2000.0 + 137.0 * k + 11.0 * market,
                    sum_w=2000.0 + 13.0 * k * market,
                    cells=2000,
                    s_star=s_star,
                )
            )
    return rows


def test_week_values_match_a_loop_and_do_not_depend_on_the_order_of_the_rows() -> None:
    rows = three_markets_eight_weeks()
    expected = loop_week_values(rows, 1.5)
    sorted_series = est.week_values(make_sums(rows), 1.5)
    assert sorted_series.u.tolist() == pytest.approx(expected, rel=1e-12)
    orders = [rows[::-1], rows[1::2] + rows[0::2], rows[5:] + rows[:5]]
    for shuffled in orders:
        series = est.week_values(make_sums(shuffled), 1.5)
        assert series.weeks.tolist() == sorted_series.weeks.tolist()
        assert series.u.tolist() == sorted_series.u.tolist()
        assert est.estimate(series.u).r == est.estimate(sorted_series.u).r


# ---------------------------------------------------------------- estimate


def assert_matches_loop(u: list[float]) -> est.Estimate:
    result = est.estimate(u)
    expected = loop_estimate(u)
    n = len(u)
    t = stats.t.ppf(1 - 0.05 / 4, n - 1)
    assert result.n == n
    assert result.theta == pytest.approx(expected["theta"], rel=1e-12)
    assert result.sd == pytest.approx(expected["sd"], rel=1e-12)
    assert result.r == pytest.approx(expected["r"], rel=1e-9, abs=1e-12)
    assert result.r_plus == pytest.approx(expected["r_plus"], rel=1e-9, abs=1e-12)
    assert result.se == pytest.approx(expected["se"], rel=1e-9)
    assert result.t == pytest.approx(t, rel=1e-12)
    assert result.lo == pytest.approx(expected["theta"] - t * expected["se"], rel=1e-9)
    assert result.hi == pytest.approx(expected["theta"] + t * expected["se"], rel=1e-9)
    return result


def test_estimate_on_six_week_values_matches_a_loop() -> None:
    result = assert_matches_loop([0.30, 0.10, 0.45, 0.25, 0.60, 0.35])
    assert result.n == 6


def test_r_is_about_theta_over_all_weeks_and_not_a_correlation_coefficient() -> None:
    u = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6]
    result = est.estimate(u)
    assert result.r == pytest.approx(0.5, rel=1e-9)
    assert result.r_plus == pytest.approx(0.5, rel=1e-9)
    corr = float(np.corrcoef(u[1:], u[:-1])[0, 1])
    assert corr == pytest.approx(1.0, rel=1e-9)
    assert abs(result.r - corr) > 0.1


def test_r_plus_is_zero_for_a_negative_r_and_capped_at_the_maximum_for_a_large_one() -> None:
    low = est.estimate([1.0, -1.0, 1.0, -1.0])
    assert low.r == pytest.approx(-0.75)
    assert low.r_plus == 0.0
    high = est.estimate([0.0] * 10 + [1.0] * 10)
    assert high.r == pytest.approx(0.85)
    assert high.r_plus == lock.R_PLUS_MAX
    assert high.se == pytest.approx(high.sd / math.sqrt(20) * math.sqrt((1 + 0.8) / (1 - 0.8)), rel=1e-12)


def test_the_t_quantile_at_twelve_weeks_is_the_table_value() -> None:
    result = est.estimate([float(k) for k in range(12)])
    assert round(result.t, 3) == 2.593


def test_estimate_gives_nan_for_what_cannot_be_formed() -> None:
    empty = est.estimate([])
    assert empty.n == 0
    for value in (empty.theta, empty.sd, empty.r, empty.r_plus, empty.se, empty.t, empty.lo, empty.hi):
        assert math.isnan(value)
    one = est.estimate([0.7])
    assert one.n == 1
    assert one.theta == 0.7
    for value in (one.sd, one.r, one.r_plus, one.se, one.t, one.lo, one.hi):
        assert math.isnan(value)


@pytest.mark.parametrize("count", [2, 3, 5])
def test_exact_equal_week_values_have_no_r(count: int) -> None:
    result = est.estimate([0.5] * count)
    assert result.theta == 0.5
    assert result.sd == 0.0
    for value in (result.r, result.r_plus, result.se, result.lo, result.hi):
        assert math.isnan(value)


def test_three_weeks_of_a_value_that_is_not_exact_still_give_a_finite_r() -> None:
    result = est.estimate([0.1, 0.1, 0.1])
    assert math.isfinite(result.r)
    assert result.r == pytest.approx(2 / 3, rel=1e-9)


def test_exact_equal_week_values_through_sums_stop_the_estimate_at_r() -> None:
    series = est.week_values(make_sums(uniform_weeks([0.5, 0.5, 0.5])), 1.0)
    assert series.u.tolist() == [0.5, 0.5, 0.5]
    assert math.isnan(est.estimate(series.u).r)


def test_estimate_refuses_values_that_are_not_one_dimensional() -> None:
    with pytest.raises(ValueError):
        est.estimate(np.zeros((2, 2)))


# ---------------------------------------------------------------- harm


def fixed_estimate() -> est.Estimate:
    return est.Estimate(n=12, theta=0.2, sd=0.1, r=0.0, r_plus=0.0, se=0.03, t=2.6, lo=0.1, hi=0.3)


def test_harm_of_leg_t_is_the_estimate_itself() -> None:
    result = est.harm("T", fixed_estimate())
    assert (result.leg, result.h, result.h_lo, result.h_hi) == ("T", 0.2, 0.1, 0.3)


def test_harm_of_leg_m_swaps_and_negates_the_ends() -> None:
    result = est.harm("M", fixed_estimate())
    assert (result.leg, result.h, result.h_lo, result.h_hi) == ("M", -0.2, -0.3, -0.1)


def test_harm_refuses_an_unknown_leg() -> None:
    with pytest.raises(ValueError):
        est.harm("X", fixed_estimate())


# ---------------------------------------------------------------- the mean share of the week weight (rule 10, draft 25)


def test_the_mean_week_share_counts_a_kept_week_without_a_row_of_the_market_as_zero() -> None:
    sums = make_sums(
        [
            row(week(0), 1, sum_w=3.0, cells=1),
            row(week(0), 2, sum_w=1.0, cells=1),  # week 0 total 4: shares 0.75 and 0.25
            row(week(1), 1, sum_w=1.0, cells=1),
            row(week(1), 3, sum_w=1.0, cells=1),  # week 1 total 2: shares 0.5 and 0.5
            row(week(2), 4, sum_w=5.0, cells=1),  # not a kept week
        ]
    )
    # market 1: (0.75 + 0.5) / 2, market 2: (0.25 + 0) / 2, market 3: (0 + 0.5) / 2, market 4 is in no kept week
    assert est.mean_week_shares(sums, [week(0), week(1)]) == ((1, 0.625), (3, 0.25), (2, 0.125))
    # the order of the kept weeks and a repeated week do not matter
    assert est.mean_week_shares(sums, [week(1), week(0), week(1)]) == ((1, 0.625), (3, 0.25), (2, 0.125))


def test_the_mean_week_share_breaks_a_tie_by_the_market_id_ascending() -> None:
    sums = make_sums(
        [row(week(0), 7, sum_w=1.0, cells=1), row(week(0), 2, sum_w=1.0, cells=1), row(week(0), 5, sum_w=2.0, cells=1)]
    )
    assert est.mean_week_shares(sums, [week(0)]) == ((5, 0.5), (2, 0.25), (7, 0.25))


def test_shares_that_are_equal_in_mathematics_and_differ_in_the_last_bits_are_a_tie() -> None:
    # Codex 4: market 1 holds 3000, 2000, 1000 and market 2 holds 1000, 2000, 3000 of the weekly weight 10,000 (market 3
    # holds 6000), so both mean shares are 0.2 in mathematics, but the float sums 0.3 + 0.2 + 0.1 and 0.1 + 0.2 + 0.3
    # need not give the same bits. The tie falls to the market id: 3, then 1, then 2.
    weekly = {1: (3000.0, 2000.0, 1000.0), 2: (1000.0, 2000.0, 3000.0), 3: (6000.0, 6000.0, 6000.0)}
    sums = make_sums(
        [row(week(k), market, sum_w=weights[k], cells=1) for market, weights in weekly.items() for k in range(3)]
    )
    pairs = est.mean_week_shares(sums, [week(0), week(1), week(2)])
    assert [market for market, _share in pairs] == [3, 1, 2]
    assert dict(pairs)[3] == pytest.approx(0.6, rel=1e-12)
    assert dict(pairs)[1] == pytest.approx(0.2, rel=1e-12)
    assert dict(pairs)[2] == pytest.approx(0.2, rel=1e-12)


def test_a_market_with_no_weight_in_any_kept_week_has_no_share() -> None:
    sums = make_sums([row(week(0), 1, sum_w=1.0, cells=1), row(week(0), 2, sum_w=0.0)])
    assert est.mean_week_shares(sums, [week(0)]) == ((1, 1.0),)


def test_no_kept_week_gives_no_share() -> None:
    sums = make_sums([row(week(0), 1, sum_w=1.0, cells=1)])
    assert est.mean_week_shares(sums, []) == ()


@pytest.mark.parametrize(
    "rows",
    [
        [row(week(0), 1, sum_w=1.0, cells=1)],  # week 1 has no row at all
        [row(week(0), 1, sum_w=1.0, cells=1), row(week(1), 1, sum_w=0.0)],  # week 1 holds rows of no weight
    ],
)
def test_a_kept_week_with_no_weight_is_refused_because_its_shares_are_not_defined(rows: list[dict[str, Any]]) -> None:
    with pytest.raises(ValueError, match="holds no weight"):
        est.mean_week_shares(make_sums(rows), [week(0), week(1)])
