"""Tests of the data clauses, the verdict and the judged leg of horizon.zf1.estimate (Part B)."""

from __future__ import annotations

import itertools
import math
from fractions import Fraction
from typing import Any

import numpy as np
import pytest

from horizon.zf1 import estimate as est
from horizon.zf1 import lock
from tests.test_horizon_zf1_b_support import loop_week_values, make_sums, row, uniform_weeks, week
from tests.test_horizon_zf1_b_weeks import three_markets_eight_weeks

LINE = lock.LINE

# ---------------------------------------------------------------- clauses


def counted_rows(weeks: int, a: tuple[int, int] = (100, 0), b: tuple[int, int] = (100, 0)) -> list[dict[str, Any]]:
    """One row per week with the given (defined, undefined) unit counts of the classes a and b."""
    return [
        row(week(k), 1, sum_wd=1.0, sum_w=1.0, cells=1, n_def_a=a[0], n_undef_a=a[1], n_def_b=b[0], n_undef_b=b[1])
        for k in range(weeks)
    ]


def kept(weeks: int) -> list[int]:
    return [week(k) for k in range(weeks)]


def test_clause_x_at_eleven_and_twelve_weeks() -> None:
    eleven = est.clauses(make_sums(counted_rows(11)), kept(11), 1.0)
    twelve = est.clauses(make_sums(counted_rows(12)), kept(12), 1.0)
    assert (eleven.x.figure, eleven.x.held, eleven.x.applied) == (11, False, True)
    assert (twelve.x.figure, twelve.x.held, twelve.x.applied) == (12, True, True)
    assert eleven.failed == ("x",)
    assert twelve.failed == ()


def test_clause_y_holds_at_exactly_one_fifth_and_fails_one_unit_more() -> None:
    at_limit = est.clauses(make_sums(counted_rows(12, a=(80, 20), b=(80, 20))), kept(12), 1.0)
    assert at_limit.y.held is True
    assert at_limit.y.figure == (Fraction(1, 5), Fraction(1, 5), Fraction(0))
    over = est.clauses(make_sums(counted_rows(12, a=(79, 21), b=(80, 20))), kept(12), 1.0)
    assert over.y.held is False
    assert over.failed == ("y",)


def test_clause_y_holds_at_a_gap_of_exactly_one_twentieth_and_fails_one_unit_more() -> None:
    at_limit = est.clauses(make_sums(counted_rows(12, a=(80, 20), b=(85, 15))), kept(12), 1.0)
    assert at_limit.y.held is True
    assert at_limit.y.figure == (Fraction(1, 5), Fraction(3, 20), Fraction(1, 20))
    over = est.clauses(make_sums(counted_rows(12, a=(80, 20), b=(86, 14))), kept(12), 1.0)
    assert over.y.held is False
    assert over.y.figure[2] == Fraction(3, 50)


def test_clause_y_counts_the_shares_of_both_classes_over_all_rows_of_the_kept_weeks() -> None:
    rows = [
        row(week(0), 1, sum_wd=1.0, sum_w=1.0, cells=1, n_def_a=90, n_undef_a=10, n_def_b=100),
        row(week(0), 2, sum_wd=1.0, sum_w=1.0, cells=1, n_def_a=70, n_undef_a=30, n_def_b=100),
    ]
    result = est.clauses(make_sums(rows), [week(0)], None)
    assert result.y.figure == (Fraction(40, 200), Fraction(0), Fraction(1, 5))
    assert result.y.held is False


def test_clause_y_ignores_the_rows_of_weeks_that_are_not_kept() -> None:
    rows = counted_rows(12, a=(80, 20), b=(80, 20))
    rows.append(row(week(12), 1, sum_wd=1.0, sum_w=1.0, cells=1, n_def_a=0, n_undef_a=1000, n_def_b=0, n_undef_b=0))
    result = est.clauses(make_sums(rows), kept(12), 1.0)
    assert result.y.held is True
    assert result.y.figure == (Fraction(1, 5), Fraction(1, 5), Fraction(0))


def test_clause_y_fails_for_a_class_with_no_unit_in_the_kept_weeks() -> None:
    result = est.clauses(make_sums(counted_rows(12, a=(100, 0), b=(0, 0))), kept(12), 1.0)
    assert result.y.held is False
    assert result.y.figure == (Fraction(0), None, None)
    assert "y" in result.failed


def test_clause_z_at_the_minimum_below_it_and_not_applied() -> None:
    sums = make_sums(counted_rows(12))
    at = est.clauses(sums, kept(12), lock.RECOVERY_MIN)
    assert (at.z.held, at.z.applied, at.z.figure) == (True, True, lock.RECOVERY_MIN)
    below = est.clauses(sums, kept(12), 0.4999)
    assert (below.z.held, below.z.applied) == (False, True)
    assert below.failed == ("z",)
    none = est.clauses(sums, kept(12), None)
    assert (none.z.held, none.z.applied, none.z.figure) == (None, False, None)
    assert none.failed == ()


def test_failed_clauses_are_named_in_the_order_x_y_z() -> None:
    result = est.clauses(make_sums(counted_rows(11, a=(50, 50), b=(100, 0))), kept(11), 0.1)
    assert result.failed == ("x", "y", "z")
    without_z = est.clauses(make_sums(counted_rows(11, a=(50, 50), b=(100, 0))), kept(11), None)
    assert without_z.failed == ("x", "y")


# ---------------------------------------------------------------- verdict


def passing_clauses() -> est.ClauseResult:
    held = est.Clause(figure=None, held=True, applied=True)
    return est.ClauseResult(x=held, y=held, z=held, failed=())


def verdict_of(h: float, lo: float, hi: float) -> est.Verdict:
    return est.verdict(est.Harm("T", h, lo, hi), passing_clauses())


def test_pass_with_a_measured_cost() -> None:
    result = verdict_of(0.03, 0.01, 0.05)
    assert (result.outcome, result.form, result.kill_line_contains_zero) == ("PASS", "with a measured cost", False)
    assert result.failed_clauses == ()


def test_pass_when_the_interval_holds_zero_has_no_measured_cost_form() -> None:
    result = verdict_of(-0.01, -0.03, 0.05)
    assert (result.outcome, result.form, result.kill_line_contains_zero) == ("PASS", None, True)


def test_an_upper_end_equal_to_the_line_is_not_a_pass() -> None:
    result = verdict_of(0.05, 0.01, LINE)
    assert (result.outcome, result.form) == ("CANNOT BE DECIDED", "shown, size unresolved")
    assert verdict_of(0.05, 0.01, 0.0999).outcome == "PASS"


def test_a_lower_end_equal_to_zero_is_not_a_fail() -> None:
    result = verdict_of(LINE, 0.0, 0.2)
    assert (result.outcome, result.form, result.kill_line_contains_zero) == ("CANNOT BE DECIDED", "too wide", True)


def test_fail_needs_a_positive_lower_end_and_a_point_at_or_above_the_line() -> None:
    result = verdict_of(0.12, 0.11, 0.2)
    assert (result.outcome, result.form) == ("FAIL", None)
    assert verdict_of(LINE, 0.05, 0.2).outcome == "FAIL"


def test_too_wide_and_size_unresolved() -> None:
    assert verdict_of(0.05, -0.05, 0.2).form == "too wide"
    assert verdict_of(0.05, 0.02, 0.2).form == "shown, size unresolved"


def test_a_failed_clause_gives_cannot_be_decided_with_the_clauses_named() -> None:
    failed = est.ClauseResult(
        x=est.Clause(figure=11, held=False, applied=True),
        y=est.Clause(figure=None, held=False, applied=True),
        z=est.Clause(figure=1.0, held=True, applied=True),
        failed=("x", "y"),
    )
    result = est.verdict(est.Harm("T", 0.03, 0.01, 0.05), failed)
    assert (result.outcome, result.form, result.failed_clauses) == ("CANNOT BE DECIDED", "data clause", ("x", "y"))


def test_verdict_refuses_a_value_that_is_not_finite_and_an_interval_that_does_not_hold_the_point() -> None:
    for bad in (math.nan, math.inf):
        with pytest.raises(ValueError):
            est.verdict(est.Harm("T", bad, 0.0, 1.0), passing_clauses())
        with pytest.raises(ValueError):
            est.verdict(est.Harm("T", 0.5, bad, 1.0), passing_clauses())
        with pytest.raises(ValueError):
            est.verdict(est.Harm("T", 0.5, 0.0, bad), passing_clauses())
    with pytest.raises(ValueError):
        est.verdict(est.Harm("T", 0.5, 0.6, 1.0), passing_clauses())
    with pytest.raises(ValueError):
        est.verdict(est.Harm("T", 0.5, 0.0, 0.4), passing_clauses())


def test_verdict_takes_its_harm_by_the_keyword_harm() -> None:
    by_keyword = est.verdict(harm=est.Harm("T", 0.03, 0.01, 0.05), clause_result=passing_clauses())
    by_position = est.verdict(est.Harm("T", 0.03, 0.01, 0.05), passing_clauses())
    assert by_keyword == by_position
    assert (by_keyword.outcome, by_keyword.form) == ("PASS", "with a measured cost")


def test_the_cases_are_exhaustive_and_exclusive_on_a_grid_around_zero_and_the_line() -> None:
    grid = [-0.05, 0.0, 0.05, LINE, 0.15]
    seen = set()
    for h, lo, hi in itertools.product(grid, repeat=3):
        if not lo <= h <= hi:
            continue
        cases = {
            ("PASS", "with a measured cost" if lo > 0 else None): hi < LINE,
            ("FAIL", None): lo > 0 and h >= LINE,
            ("CANNOT BE DECIDED", "too wide"): lo <= 0 and hi >= LINE,
            ("CANNOT BE DECIDED", "shown, size unresolved"): lo > 0 and h < LINE <= hi,
        }
        true_cases = [case for case, holds in cases.items() if holds]
        assert len(true_cases) == 1, (h, lo, hi)
        result = verdict_of(h, lo, hi)
        assert (result.outcome, result.form) == true_cases[0], (h, lo, hi)
        assert result.kill_line_contains_zero is (lo <= 0 <= hi)
        seen.add(true_cases[0])
    assert len(seen) == 5


def test_a_leg_with_a_not_applied_clause_z_and_held_x_and_y_gets_a_normal_verdict() -> None:
    sums = make_sums(counted_rows(12))
    clause_result = est.clauses(sums, kept(12), None)
    result = est.verdict(est.Harm("T", 0.03, 0.01, 0.05), clause_result)
    assert result.outcome == "PASS"


# ---------------------------------------------------------------- judge_leg


def assert_stop(excinfo: pytest.ExceptionInfo[est.NonFiniteStop], word: str) -> None:
    message = str(excinfo.value)
    assert message.endswith(f": {word}")
    assert not any(ch.isdigit() for ch in message)


def test_a_leg_that_is_not_registered_computes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def spy(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("week_values must not be called")

    monkeypatch.setattr(est, "week_values", spy)
    result = est.judge_leg("T", make_sums(uniform_weeks([0.5] * 3)), 1.0, 1.0, ["M"])
    assert result.registered is False
    assert result.leg == "T"
    assert (result.series, result.estimate, result.harm, result.clauses, result.verdict) == (None,) * 5


def test_judge_leg_refuses_an_empty_registration_and_an_unknown_leg() -> None:
    sums = make_sums(uniform_weeks([0.1, 0.2]))
    with pytest.raises(ValueError):
        est.judge_leg("M", sums, 1.0, 1.0, [])
    with pytest.raises(ValueError):
        est.judge_leg("X", sums, 1.0, 1.0, ["M"])
    with pytest.raises(ValueError):
        est.judge_leg("M", sums, 1.0, 1.0, ["M", "X"])
    with pytest.raises(ValueError):
        est.judge_leg("M", sums, 1.0, 1.0, ["X"])


def test_no_kept_week_stops_on_theta() -> None:
    sums = make_sums([row(week(0), 1, sum_wd=5.0, sum_w=10.0, cells=10)])
    with pytest.raises(est.NonFiniteStop) as caught:
        est.judge_leg("M", sums, 1.0, 1.0, ["M", "T"])
    assert_stop(caught, "theta")


def test_one_kept_week_stops_on_r() -> None:
    with pytest.raises(est.NonFiniteStop) as caught:
        est.judge_leg("T", make_sums(uniform_weeks([0.5])), 1.0, 1.0, ["T"])
    assert_stop(caught, "r")


@pytest.mark.parametrize("count", [2, 3, 12])
def test_exact_equal_week_values_stop_on_r(count: int) -> None:
    with pytest.raises(est.NonFiniteStop) as caught:
        est.judge_leg("T", make_sums(uniform_weeks([0.5] * count)), 1.0, 1.0, ["T"])
    assert_stop(caught, "r")


def test_the_stop_is_raised_before_the_clauses_and_the_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("clauses and verdict must not run")

    monkeypatch.setattr(est, "clauses", refuse)
    monkeypatch.setattr(est, "verdict", refuse)
    with pytest.raises(est.NonFiniteStop):
        est.judge_leg("T", make_sums(uniform_weeks([0.5] * 3)), 1.0, 1.0, ["T"])


def test_judge_leg_on_three_markets_over_eight_weeks_matches_a_loop_at_a_s_ref_of_one_and_a_half() -> None:
    rows = three_markets_eight_weeks()
    result = est.judge_leg("T", make_sums(rows), 1.5, None, ["M", "T"])
    assert result.registered is True
    assert result.series is not None
    expected = loop_week_values(rows, 1.5)
    assert len(expected) == 8
    assert result.series.weeks.tolist() == [week(k) for k in range(8)]
    assert result.series.u.tolist() == pytest.approx(expected, rel=1e-12)
    assert result.estimate is not None
    assert result.estimate.theta == pytest.approx(sum(expected) / 8, rel=1e-12)


def test_an_infinite_week_value_stops_on_u_v_and_not_on_theta() -> None:
    rows = [row(week(0), 1, sum_wd=1e300, sum_w=1.0, cells=lock.MIN_CELLS_WEEK, s_star=1.0)]
    with np.errstate(over="ignore"), pytest.raises(est.NonFiniteStop) as caught:
        est.judge_leg("T", make_sums(rows), 1e10, None, ["T"])
    assert_stop(caught, "U_v")
    assert str(caught.value).endswith(": U_v")
    assert not str(caught.value).endswith(": theta")


def cyclic_weeks(count: int) -> list[dict[str, Any]]:
    return uniform_weeks([0.01 * (k % 3) for k in range(count)])


def test_eleven_kept_weeks_with_finite_values_give_a_data_clause_and_no_stop() -> None:
    result = est.judge_leg("T", make_sums(cyclic_weeks(11)), 1.0, 1.0, ["M", "T"])
    assert result.registered is True
    assert result.series is not None
    assert result.series.weeks.size == 11
    assert result.verdict is not None
    assert (result.verdict.outcome, result.verdict.form) == ("CANNOT BE DECIDED", "data clause")
    assert result.verdict.failed_clauses == ("x",)
    assert result.clauses is not None
    assert result.clauses.failed == ("x",)


def test_twelve_kept_weeks_give_a_verdict_for_each_leg_in_its_harm_sign() -> None:
    sums = make_sums(cyclic_weeks(12))
    t_leg = est.judge_leg("T", sums, 1.0, 1.0, ["M", "T"])
    m_leg = est.judge_leg("M", sums, 1.0, 1.0, ["M", "T"])
    assert t_leg.harm is not None
    assert m_leg.harm is not None
    assert t_leg.harm.h == pytest.approx(0.01, abs=1e-12)
    assert m_leg.harm.h == pytest.approx(-0.01, abs=1e-12)
    assert m_leg.harm.h_lo == -t_leg.harm.h_hi
    assert m_leg.harm.h_hi == -t_leg.harm.h_lo
    assert t_leg.verdict is not None
    assert m_leg.verdict is not None
    assert (t_leg.verdict.outcome, t_leg.verdict.form, t_leg.verdict.kill_line_contains_zero) == (
        "PASS",
        "with a measured cost",
        False,
    )
    assert (m_leg.verdict.outcome, m_leg.verdict.form, m_leg.verdict.kill_line_contains_zero) == ("PASS", None, False)


def test_judge_leg_without_a_recovery_applies_no_clause_z() -> None:
    result = est.judge_leg("T", make_sums(cyclic_weeks(12)), 1.0, None, ["T"])
    assert result.clauses is not None
    assert result.clauses.z.applied is False
    assert result.verdict is not None
    assert result.verdict.outcome == "PASS"
    assert result.estimate is not None
    assert math.isfinite(result.estimate.theta)
