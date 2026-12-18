"""Tests of the views of rule 10 of horizon.zf1.estimate (Part B): the three kinds of view, the leave-one-out and market
estimates, the weights, the line in bps, the floor and the cap, and the histogram medians."""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any

import numpy as np
import pytest

from horizon.zf1 import estimate as est
from horizon.zf1 import lock
from tests.test_horizon_zf1_b_support import (
    KEPT_A,
    ROWS_A,
    S_REF_A,
    loop_estimate,
    loop_week_values,
    make_sums,
    row,
    uniform_weeks,
    week,
)

FIGURES = ("theta", "sd", "r", "r_plus", "se", "lo", "hi", "h", "h_lo", "h_hi")


def mean(values: list[float]) -> float:
    return sum(values) / len(values)


# ---------------------------------------------------------------- difference, equal weight, level


def test_difference_view_matches_a_loop_in_harm_sign_of_leg_t() -> None:
    expected = loop_estimate(loop_week_values(ROWS_A, S_REF_A))
    v = est.view(make_sums(ROWS_A), S_REF_A, KEPT_A, "T", "difference")
    assert (v.weeks_used, v.left_out, v.x_held, v.reasons) == (3, 0, False, {})
    assert v.theta == pytest.approx(expected["theta"], rel=1e-12)
    assert v.h == pytest.approx(expected["theta"], rel=1e-12)
    assert v.sd == pytest.approx(expected["sd"], rel=1e-12)
    assert v.r == pytest.approx(expected["r"], rel=1e-9)
    assert v.r_plus == pytest.approx(expected["r_plus"], rel=1e-9, abs=1e-12)
    assert v.se == pytest.approx(expected["se"], rel=1e-9)
    assert v.h_lo == v.lo
    assert v.h_hi == v.hi


def test_leg_m_shows_the_negated_sign_against_leg_t_on_the_same_sums() -> None:
    sums = make_sums(ROWS_A)
    t_view = est.view(sums, S_REF_A, KEPT_A, "T", "difference")
    m_view = est.view(sums, S_REF_A, KEPT_A, "M", "difference")
    assert m_view.h == -t_view.h
    assert m_view.h_lo == -t_view.h_hi
    assert m_view.h_hi == -t_view.h_lo
    assert m_view.theta == t_view.theta


def test_equal_weight_view_weighs_every_market_with_a_usable_cell_the_same() -> None:
    u = loop_week_values(ROWS_A, S_REF_A, equal_weight=True)
    assert u == pytest.approx([2.25, 2.8125, 6.25 / 3], rel=1e-12)
    v = est.view(make_sums(ROWS_A), S_REF_A, KEPT_A, "T", "equal_weight")
    assert v.theta == pytest.approx(mean(u), rel=1e-12)
    assert v.h == pytest.approx(mean(u), rel=1e-12)
    assert v.sd == pytest.approx(loop_estimate(u)["sd"], rel=1e-12)
    m = est.view(make_sums(ROWS_A), S_REF_A, KEPT_A, "M", "equal_weight")
    assert m.h == -v.h


def test_plain_bps_route_uses_no_scaling() -> None:
    u = loop_week_values(ROWS_A, S_REF_A, plain=True)
    assert u == pytest.approx([2.5, 18 / 7, 32 / 13], rel=1e-12)
    v = est.view(make_sums(ROWS_A), S_REF_A, KEPT_A, "T", "difference", plain_bps=True)
    assert v.theta == pytest.approx(mean(u), rel=1e-12)
    assert v.sd == pytest.approx(loop_estimate(u)["sd"], rel=1e-12)
    scaled = est.view(make_sums(ROWS_A), S_REF_A, KEPT_A, "T", "difference")
    assert v.theta != pytest.approx(scaled.theta, rel=1e-3)


def test_a_view_restricted_to_two_of_three_markets() -> None:
    u = loop_week_values(ROWS_A, S_REF_A, markets=[1, 2])
    v = est.view(make_sums(ROWS_A), S_REF_A, KEPT_A, "T", "difference", markets=[1, 2])
    assert v.theta == pytest.approx(mean(u), rel=1e-12)
    assert v.weeks_used == 3
    combined = est.view(make_sums(ROWS_A), S_REF_A, KEPT_A, "T", "equal_weight", markets=np.array([1, 2]))
    assert combined.theta == pytest.approx(
        mean(loop_week_values(ROWS_A, S_REF_A, [1, 2], equal_weight=True)), rel=1e-12
    )


def test_a_kept_week_in_which_the_view_has_no_usable_cell_is_left_out_and_counted() -> None:
    v = est.view(make_sums(ROWS_A), S_REF_A, KEPT_A, "T", "difference", markets=[3])
    assert (v.weeks_used, v.left_out) == (2, 1)
    assert v.h == pytest.approx(mean(loop_week_values(ROWS_A, S_REF_A, markets=[3])), rel=1e-12)
    extra = est.view(make_sums(ROWS_A), S_REF_A, [*KEPT_A, week(3)], "T", "difference")
    assert (extra.weeks_used, extra.left_out) == (3, 1)


LEVEL_ROWS: list[dict[str, Any]] = [
    row(week(0), 1, n_def_a=10, sum_clip_a=5.0),
    row(week(0), 2, n_def_a=5, sum_clip_a=5.0),
    row(week(0), 3, n_def_a=5, sum_clip_a=-5.0),
    row(week(1), 1, n_def_a=10, sum_clip_a=20.0),
    row(week(1), 2, n_def_a=0, n_undef_a=3),
    row(week(1), 3, n_def_a=10, sum_clip_a=0.0),
    row(week(2), 1, n_undef_a=7),
    row(week(2), 2, n_undef_a=2),
]


def test_a_level_view_is_in_plain_bps_and_not_in_harm_sign() -> None:
    clip: dict[int, float] = {}
    count: dict[int, int] = {}
    for r in LEVEL_ROWS:
        clip[r["week"]] = clip.get(r["week"], 0.0) + r.get("sum_clip_a", 0.0)
        count[r["week"]] = count.get(r["week"], 0) + r.get("n_def_a", 0)
    u = [clip[w] / count[w] for w in sorted(count) if count[w] > 0]
    assert u == [0.25, 1.0]
    for leg in ("M", "T"):
        v = est.view(make_sums(LEVEL_ROWS), 1.0, KEPT_A, leg, "level")
        assert v.theta == pytest.approx(0.625, rel=1e-12)
        assert (v.h, v.h_lo, v.h_hi) == (v.theta, v.lo, v.hi)
        assert v.sd == pytest.approx(loop_estimate(u)["sd"], rel=1e-12)


def test_a_level_view_leaves_out_a_kept_week_that_has_only_undefined_units() -> None:
    v = est.view(make_sums(LEVEL_ROWS), 1.0, KEPT_A, "T", "level")
    assert (v.weeks_used, v.left_out) == (2, 1)


def test_exact_equal_week_values_report_theta_h_and_sd_and_no_interval() -> None:
    sums = make_sums(uniform_weeks([0.5, 0.5, 0.5]))
    kept = [week(0), week(1), week(2)]
    v = est.view(sums, 1.0, kept, "T", "difference")
    assert (v.theta, v.h, v.sd) == (0.5, 0.5, 0.0)
    for name in ("r", "r_plus", "se", "lo", "hi", "h_lo", "h_hi"):
        assert getattr(v, name) is est.NA, name
        assert v.reasons[name] == est.REASON_NOT_FINITE
    assert set(v.reasons) == {"r", "r_plus", "se", "lo", "hi", "h_lo", "h_hi"}
    m = est.view(sums, 1.0, kept, "M", "difference")
    assert (m.theta, m.h, m.sd) == (0.5, -0.5, 0.0)


@pytest.mark.parametrize(("count", "held"), [(11, False), (12, True)])
def test_clause_x_of_a_view_counts_the_weeks_the_view_used(count: int, held: bool) -> None:
    sums = make_sums(uniform_weeks([0.01 * (k % 5) for k in range(count)]))
    v = est.view(sums, 1.0, [week(k) for k in range(count)], "T", "difference")
    assert v.weeks_used == count
    assert v.x_held is held


def test_a_view_of_one_week_reports_every_figure_as_too_few_weeks() -> None:
    sums = make_sums(uniform_weeks([0.5]))
    v = est.view(sums, 1.0, [week(0)], "T", "difference")
    assert v.weeks_used == 1
    for name in FIGURES:
        assert getattr(v, name) is est.NA, name
        assert v.reasons[name] == est.REASON_TOO_FEW_WEEKS
    empty = est.view(make_sums([]), 1.0, [week(0)], "T", "level")
    assert (empty.weeks_used, empty.left_out) == (0, 1)
    assert empty.h is est.NA


def test_a_call_error_is_a_value_error() -> None:
    sums = make_sums(ROWS_A)
    with pytest.raises(ValueError):
        est.view(sums, S_REF_A, KEPT_A, "T", "level", plain_bps=True)
    with pytest.raises(ValueError):
        est.view(sums, S_REF_A, KEPT_A, "T", "equal_weight", plain_bps=True)
    with pytest.raises(ValueError):
        est.view(sums, S_REF_A, KEPT_A, "T", "ratio")
    with pytest.raises(ValueError):
        est.view(sums, S_REF_A, KEPT_A, "X", "difference")
    with pytest.raises(ValueError):
        est.view(sums, 0.0, KEPT_A, "T", "difference")


def test_view_gives_the_same_figures_on_any_row_order() -> None:
    a = est.view(make_sums(ROWS_A), S_REF_A, KEPT_A, "T", "equal_weight")
    b = est.view(make_sums(ROWS_A[::-1]), S_REF_A, KEPT_A, "T", "equal_weight")
    assert a == b


# ---------------------------------------------------------------- leave one market out, market estimates

# Market 1 in three weeks, market 2 in the first week only.
ROWS_B = [r for r in ROWS_A if r["market"] == 1] + [r for r in ROWS_A if r["market"] == 2 and r["week"] == week(0)]


def test_leave_one_market_out_on_three_markets() -> None:
    result = est.leave_one_market_out(make_sums(ROWS_A), S_REF_A, KEPT_A, "T")
    left_out = [
        mean(loop_week_values(ROWS_A, S_REF_A, markets=[m for m in (1, 2, 3) if m != gone])) for gone in (1, 2, 3)
    ]
    assert result.markets == 3
    assert result.na_count == 0
    assert result.reasons == {}
    assert result.lowest == pytest.approx(min(left_out), rel=1e-12)
    assert result.highest == pytest.approx(max(left_out), rel=1e-12)


def test_a_left_out_view_with_fewer_than_two_weeks_is_counted_and_not_in_the_extremes() -> None:
    result = est.leave_one_market_out(make_sums(ROWS_B), S_REF_A, KEPT_A, "T")
    only_market_one = mean(loop_week_values(ROWS_B, S_REF_A, markets=[1]))
    assert (result.markets, result.na_count) == (2, 1)
    assert result.lowest == pytest.approx(only_market_one, rel=1e-12)
    assert result.highest == pytest.approx(only_market_one, rel=1e-12)


def test_leave_one_market_out_with_every_view_n_a_is_too_few_weeks() -> None:
    result = est.leave_one_market_out(make_sums([r for r in ROWS_A if r["market"] == 1]), S_REF_A, KEPT_A, "T")
    assert (result.markets, result.na_count) == (1, 1)
    assert result.lowest is est.NA
    assert result.highest is est.NA
    assert result.reasons == {"lowest": est.REASON_TOO_FEW_WEEKS, "highest": est.REASON_TOO_FEW_WEEKS}


def test_market_estimates_in_scaled_bps_parts_of_s_ref_and_plain_bps() -> None:
    results = est.market_estimates(make_sums(ROWS_A), S_REF_A, KEPT_A, "T")
    assert [m.market for m in results] == [1, 2, 3]
    assert [m.weeks_used for m in results] == [3, 3, 2]
    for m in results:
        scaled = mean(loop_week_values(ROWS_A, S_REF_A, markets=[m.market]))
        plain = mean(loop_week_values(ROWS_A, S_REF_A, markets=[m.market], plain=True))
        assert m.h == pytest.approx(scaled, rel=1e-12)
        assert m.h_part == pytest.approx(scaled / S_REF_A, rel=1e-12)
        assert m.h_plain == pytest.approx(plain, rel=1e-12)
        assert m.h_lo_part == pytest.approx(m.h_lo / S_REF_A, rel=1e-12)
        assert m.h_hi_part == pytest.approx(m.h_hi / S_REF_A, rel=1e-12)


def test_a_market_of_one_week_has_every_figure_n_a_with_its_reason() -> None:
    results = est.market_estimates(make_sums(ROWS_B), S_REF_A, KEPT_A, "T")
    single = results[1]
    assert (single.market, single.weeks_used) == (2, 1)
    names = ("h", "h_lo", "h_hi", "h_part", "h_lo_part", "h_hi_part", "h_plain")
    for name in names:
        assert getattr(single, name) is est.NA, name
    assert single.reasons == dict.fromkeys(names, est.REASON_TOO_FEW_WEEKS)
    assert est.at_or_above_line(results) == est.LineCount(at_or_above=1, na_count=1)


def market(number: int, weeks_used: int, h: est.Figure) -> est.MarketEstimate:
    return est.MarketEstimate(
        market=number,
        weeks_used=weeks_used,
        h=h,
        h_lo=h,
        h_hi=h,
        h_part=h,
        h_lo_part=h,
        h_hi_part=h,
        h_plain=h,
        reasons={},
    )


def test_at_or_above_line_counts_the_markets_at_or_above_and_the_n_a_ones() -> None:
    results = [
        market(1, 5, 0.2),
        market(2, 5, 0.05),
        market(3, 1, est.NA),
        market(4, 5, lock.LINE),
        market(5, 3, est.NA),
    ]
    assert est.at_or_above_line(results) == est.LineCount(at_or_above=2, na_count=2)


# ---------------------------------------------------------------- weights and lines


def test_most_weight_orders_by_share_with_the_smaller_market_id_first_on_a_tie() -> None:
    result = est.most_weight(make_sums(ROWS_A), KEPT_A, 3)
    assert [m for m, _ in result] == [1, 2, 3]
    assert [s for _, s in result] == pytest.approx([16 / 30, 7 / 30, 7 / 30], rel=1e-12)
    assert [m for m, _ in est.most_weight(make_sums(ROWS_A), KEPT_A, 2)] == [1, 2]
    assert est.most_weight(make_sums(ROWS_A), KEPT_A, 0) == ()


def test_most_weight_tie_goes_to_the_smaller_id_when_the_markets_are_given_in_descending_id_order() -> None:
    """Gate 180 found that `most_weight` orders the markets through `_ordered` and `numpy.unique` before its sort, so
    this test cannot fail on a sort with no tie key today: it guards a refactor that drops that ordering. The rows are
    given with the markets in descending id order (markets 2 and 3 tie at 7/30)."""
    descending = ROWS_A[::-1]
    assert [r["market"] for r in descending[:3]] == [3, 2, 1]
    result = est.most_weight(make_sums(descending), KEPT_A, 3)
    assert [m for m, _ in result] == [1, 2, 3]
    assert [s for _, s in result] == pytest.approx([16 / 30, 7 / 30, 7 / 30], rel=1e-12)
    assert [m for m, _ in est.most_weight(make_sums(descending), KEPT_A, 2)] == [1, 2]


def test_most_weight_counts_only_the_kept_weeks() -> None:
    result = est.most_weight(make_sums(ROWS_A), [week(0), week(1)], 3)
    assert [s for _, s in result] == pytest.approx([9 / 17, 5 / 17, 3 / 17], rel=1e-12)
    with pytest.raises(ValueError):
        est.most_weight(make_sums(ROWS_A), KEPT_A, -1)


def test_weight_shares_by_week_match_a_loop() -> None:
    result = est.weight_shares_by_week(make_sums(ROWS_A), KEPT_A, [1, 2])
    expected = []
    for w in KEPT_A:
        held = sum(r["sum_w"] for r in ROWS_A if r["week"] == w and r["market"] in (1, 2))
        total = sum(r["sum_w"] for r in ROWS_A if r["week"] == w)
        expected.append(held / total)
    assert result.weeks.tolist() == KEPT_A
    assert result.share.tolist() == pytest.approx(expected, rel=1e-12)
    assert expected == pytest.approx([0.7, 1.0, 9 / 13], rel=1e-12)


def test_weight_shares_by_week_lists_only_the_kept_weeks_that_hold_weight() -> None:
    result = est.weight_shares_by_week(make_sums(ROWS_A), [week(0), week(2), week(5)], [3])
    assert result.weeks.tolist() == [week(0), week(2)]
    assert result.share.tolist() == pytest.approx([3 / 10, 4 / 13], rel=1e-12)


def test_market_line_bps_uses_the_median_of_the_spreads() -> None:
    assert est.market_line_bps([0.5, 1.0, 2.0, 4.0], 0.5) == pytest.approx(0.75, rel=1e-12)
    assert est.market_line_bps([3.0, 1.0, 2.0], 0.1) == pytest.approx(0.2, rel=1e-12)
    with pytest.raises(ValueError):
        est.market_line_bps([], 0.5)


# ---------------------------------------------------------------- floor and cap


def test_floor_and_cap_count_a_value_exactly_at_a_bound_in_its_group() -> None:
    s_ref = 2.0
    s_kv = [0.9, 1.0, 1.1, 19.9, 20.0, 25.0]
    weight = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    result = est.floor_and_cap(np.array(s_kv), s_ref, np.array(weight))
    floor, cap = 0.5 * s_ref, 10.0 * s_ref
    assert result.at_floor == sum(1 for s in s_kv if s <= floor) == 2
    assert result.at_cap == sum(1 for s in s_kv if s >= cap) == 2
    assert result.weight_floor == 3.0
    assert result.weight_cap == 11.0
    assert result.share_floor == pytest.approx(3 / 21, rel=1e-12)
    assert result.share_cap == pytest.approx(11 / 21, rel=1e-12)


def test_floor_and_cap_with_no_weight_has_no_share() -> None:
    result = est.floor_and_cap(np.array([1.0, 30.0]), 2.0, np.array([0.0, 0.0]))
    assert (result.at_floor, result.at_cap) == (1, 1)
    assert result.share_floor is est.NA
    assert result.share_cap is est.NA


def test_floor_and_cap_refuses_bad_input() -> None:
    with pytest.raises(ValueError):
        est.floor_and_cap(np.array([1.0, 2.0]), 2.0, np.array([1.0]))
    with pytest.raises(ValueError):
        est.floor_and_cap(np.array([1.0, math.nan]), 2.0, np.array([1.0, 1.0]))
    with pytest.raises(ValueError):
        est.floor_and_cap(np.array([1.0, 2.0]), 2.0, np.array([1.0, -1.0]))
    with pytest.raises(ValueError):
        est.floor_and_cap(np.array([1.0, 2.0]), 0.0, np.array([1.0, 1.0]))


# ---------------------------------------------------------------- histograms and medians


def test_the_bin_count_is_ten_thousand() -> None:
    assert est.bin_count() == 10_000
    assert isinstance(est.bin_count(), int)


def test_bin_index_at_the_named_points() -> None:
    values = np.array([-lock.CLIP, -0.005, 0.0, 0.01, lock.CLIP], dtype=np.float64)
    assert est.bin_index(values).tolist() == [0, 4999, 5000, 5001, 9999]


@pytest.mark.parametrize("bad", [50.0001, -50.5, math.nan, math.inf, -math.inf])
def test_bin_index_refuses_a_value_outside_the_clip_and_one_that_is_not_finite(bad: float) -> None:
    with pytest.raises(ValueError) as caught:
        est.bin_index(np.array([0.0, bad]))
    assert not any(ch.isdigit() for ch in str(caught.value))


def hist_of(per_week: dict[int, list[float]]) -> est.Hist:
    counts = np.zeros((len(per_week), est.bin_count()), dtype=np.int64)
    for i, values in enumerate(per_week.values()):
        for v in values:
            counts[i, est.bin_index(np.array([v]))[0]] += 1
    return est.Hist(week=np.array(list(per_week), dtype=np.int64), counts=counts)


def expected_median(values: list[float]) -> float:
    """The bin centre of the value at sorted position (n - 1) // 2, by exact arithmetic on the decimal text."""
    ordered = sorted(values)
    v = ordered[(len(ordered) - 1) // 2]
    bin_ = min(math.floor((Fraction(str(v)) + 50) * 100), 9_999)
    return float(Fraction(-50) + (bin_ + Fraction(1, 2)) / 100)


def test_the_median_is_read_from_the_bin_where_the_half_count_falls_at_its_end() -> None:
    values = [0.005, 0.005, 0.025, 0.025]
    result = est.median_from_histogram(hist_of({week(0): values}), [week(0)])
    assert result.reason is None
    assert result.value == pytest.approx(expected_median(values), abs=1e-9)
    assert result.value == pytest.approx(0.005, abs=1e-9)


def test_the_median_of_an_odd_total() -> None:
    values = [-7.435, 0.005, 1.255, 1.255, 3.335]
    result = est.median_from_histogram(hist_of({week(0): values}), [week(0)])
    assert result.value == pytest.approx(expected_median(values), abs=1e-9)
    assert result.value == pytest.approx(1.255, abs=1e-9)


def test_the_median_is_pooled_over_the_kept_weeks_only() -> None:
    per_week = {
        week(0): [0.005, 0.025, 0.045],
        week(1): [0.025, 0.045],
        week(2): [-40.005] * 10,
    }
    hist = hist_of(per_week)
    pooled = per_week[week(0)] + per_week[week(1)]
    assert est.median_from_histogram(hist, [week(0), week(1)]).value == pytest.approx(expected_median(pooled), abs=1e-9)
    everything = pooled + per_week[week(2)]
    assert est.median_from_histogram(hist, list(per_week)).value == pytest.approx(expected_median(everything), abs=1e-9)
    assert expected_median(pooled) != pytest.approx(expected_median(everything), abs=1e-6)


def test_a_value_at_the_clip_is_in_the_top_bin_and_at_minus_the_clip_in_the_bottom_bin() -> None:
    top = est.median_from_histogram(hist_of({week(0): [50.0]}), [week(0)])
    bottom = est.median_from_histogram(hist_of({week(0): [-50.0]}), [week(0)])
    assert top.value == pytest.approx(expected_median([50.0]), abs=1e-9)
    assert top.value == pytest.approx(49.995, abs=1e-9)
    assert bottom.value == pytest.approx(-49.995, abs=1e-9)


def test_an_empty_histogram_gives_n_a_with_the_reason_empty() -> None:
    hist = est.Hist(week=np.array([week(0)], dtype=np.int64), counts=np.zeros((1, est.bin_count()), dtype=np.int64))
    result = est.median_from_histogram(hist, [week(0)])
    assert result.value is est.NA
    assert result.reason == est.REASON_EMPTY
    other = est.median_from_histogram(hist_of({week(0): [0.005]}), [week(9)])
    assert other.value is est.NA
    assert other.reason == "empty"
