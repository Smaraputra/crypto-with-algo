"""Tests for sandbox.calibrate_t1_lines, the lines of the calibration of study T1 recomputed from their definitions.

The figures asserted are the specification's (`briefs/T1-time-series-exits-draft4.md`, "Calibration before the run").
The tail lines are also checked against an independent exact sum of the binomial probabilities, not against scipy.
"""

from __future__ import annotations

import math

import pytest
from scipy import stats

from sandbox import calibrate_t1_lines as lines


def _binomial_upper(n: int, p: float, c: int) -> float:
    """P(Binomial(n, p) > c) by an exact sum of log-space terms, apart from scipy's survival function."""
    total = 0.0
    for k in range(c + 1, n + 1):
        log_term = (
            math.lgamma(n + 1)
            - math.lgamma(k + 1)
            - math.lgamma(n - k + 1)
            + k * math.log(p)
            + (n - k) * math.log1p(-p)
        )
        total += math.exp(log_term)
    return total


def test_the_registered_divisors_are_named_constants() -> None:
    assert lines.TAIL_CHECKS == 288
    assert lines.OFFSET_CHECKS == 144
    assert lines.ALPHA == 0.05
    assert lines.TOLERANCE_FACTOR == 1.5


def test_the_exact_score_variance_is_0_987_at_100_draws() -> None:
    value = lines.exact_score_variance(100)
    assert round(value, 3) == 0.987
    assert lines.exact_score_variance() == value
    # An independent sum from the standard library's normal quantile.
    from statistics import NormalDist

    scores = [NormalDist().inv_cdf((r - 0.5) / 101) for r in range(1, 102)]
    assert math.isclose(value, sum(s * s for s in scores) / 101, rel_tol=1e-9)
    assert abs(sum(scores)) < 1e-9
    # More draws approach the variance 1 of the normal itself, from below.
    assert lines.exact_score_variance(1_000) > value
    assert lines.exact_score_variance(1_000) < 1.0


def test_the_shift_that_turns_one_percent_into_one_and_a_half() -> None:
    shift = stats.norm.ppf(0.99) - stats.norm.ppf(1.0 - 0.015)
    assert round(float(shift), 3) == lines.SHIFT_FOR_1_5X == 0.156


def test_the_offset_lines_are_the_specs() -> None:
    assert round(lines.offset_line(300), 3) == 0.351
    assert round(lines.offset_line(600), 3) == 0.294
    assert round(lines.offset_line(1_000), 3) == 0.263


def test_the_offset_line_is_the_formula() -> None:
    z = stats.norm.ppf(1.0 - 0.05 / 144)
    assert math.isclose(lines.offset_line(500), 0.156 + z * math.sqrt(0.987 / 500), rel_tol=1e-12)
    # A line falls with the panels and rises with the number of checks.
    assert lines.offset_line(1_000) < lines.offset_line(600) < lines.offset_line(300)
    assert lines.offset_line(300, n_checks=240) > lines.offset_line(300, n_checks=120)
    assert lines.offset_line(300, n_checks=144) > lines.offset_line(300, n_checks=20)


def test_the_offset_line_takes_n_checks_as_given() -> None:
    z = stats.norm.ppf(1.0 - 0.05 / 120)
    assert math.isclose(lines.offset_line(300, n_checks=120), 0.156 + z * math.sqrt(0.987 / 300), rel_tol=1e-12)
    assert lines.offset_line(300, n_checks=120) != lines.offset_line(300)
    assert lines.offset_line(300) == lines.offset_line(300, n_checks=lines.OFFSET_CHECKS)


@pytest.mark.parametrize(
    ("panels", "level", "expected"),
    [(300, 0.01, 14), (300, 0.05, 40), (600, 0.01, 21), (600, 0.05, 70), (1_000, 0.01, 30), (1_000, 0.05, 106)],
)
def test_the_tail_lines_are_the_specs(panels: int, level: float, expected: int) -> None:
    assert lines.tail_line(panels, level) == expected


@pytest.mark.parametrize(("panels", "level"), [(300, 0.01), (300, 0.05), (600, 0.01), (1_000, 0.05), (137, 0.02)])
def test_the_tail_line_is_the_smallest_count_by_an_independent_sum(panels: int, level: float) -> None:
    c = lines.tail_line(panels, level)
    target = 0.05 / 288
    p = 1.5 * level
    assert _binomial_upper(panels, p, c) <= target
    assert c == 0 or _binomial_upper(panels, p, c - 1) > target


def test_the_tail_line_takes_n_checks_as_given() -> None:
    # The 8-cell fallback has 240 tail checks and keeps the same lines: the lines are those of the registered 288, and
    # a caller that passes 240 gets another number, which is why the registered divisor is a constant.
    assert lines.tail_line(1_000, 0.01, n_checks=lines.TAIL_CHECKS) == 30
    assert lines.tail_line(1_000, 0.01, n_checks=2) < lines.tail_line(1_000, 0.01, n_checks=2_000)
    assert lines.tail_line(1_000, 0.01, n_checks=240) <= lines.tail_line(1_000, 0.01)
    assert lines.tail_line(300, 0.01, n_checks=1) < lines.tail_line(300, 0.01)


def test_the_power_of_the_tail_line_is_the_specs() -> None:
    assert round(lines.power_of_tail_line(1_000, 0.01, 2.0), 3) == 0.013
    assert round(lines.power_of_tail_line(1_000, 0.01, 3.0), 2) == 0.45


def test_the_power_is_the_chance_above_the_line() -> None:
    line = lines.tail_line(600, 0.05)
    assert math.isclose(lines.power_of_tail_line(600, 0.05, 2.0), _binomial_upper(600, 0.10, line), rel_tol=1e-9)
    # At the tolerance (1.5 times) the chance is at most the per-check level, and at the nominal tail far below it.
    assert lines.power_of_tail_line(600, 0.05, 1.5) <= 0.05 / 288 + 1e-15
    assert lines.power_of_tail_line(600, 0.05, 1.0) < lines.power_of_tail_line(600, 0.05, 1.5)
    # More true tail, more power; more panels, more power at the same factor.
    assert lines.power_of_tail_line(600, 0.05, 3.0) > lines.power_of_tail_line(600, 0.05, 2.0)
    assert lines.power_of_tail_line(1_000, 0.05, 2.0) > lines.power_of_tail_line(300, 0.05, 2.0)


def test_the_table_has_the_three_panel_counts() -> None:
    table = lines.lines_table()
    assert [row["panels"] for row in table] == [300, 600, 1_000]
    assert [row["offset"] for row in table] == [0.351, 0.294, 0.263]
    assert [row["tail001"] for row in table] == [14, 21, 30]
    assert [row["tail005"] for row in table] == [40, 70, 106]
    # Every figure of the table equals the specification's.
    for row in table:
        panels = int(row["panels"])
        assert row["offset"] == lines.SPEC_OFFSET[panels]
        assert row["tail001"] == lines.SPEC_TAIL[(panels, 0.01)]
        assert row["tail005"] == lines.SPEC_TAIL[(panels, 0.05)]


def test_the_command_prints_the_table(capsys: pytest.CaptureFixture[str]) -> None:
    assert lines.main([]) == 0
    text = capsys.readouterr().out
    assert "0.351" in text and "0.294" in text and "0.263" in text
    assert "0.987433" in text
    for line in ("  300  ", "  600  ", " 1000  "):
        assert line in text
    assert "power of a tail line" in text


def test_the_command_takes_no_argument(capsys: pytest.CaptureFixture[str]) -> None:
    assert lines.main(["--panels", "10"]) == 2
    assert "takes no argument" in capsys.readouterr().err


def test_arguments_are_checked() -> None:
    with pytest.raises(ValueError):
        lines.offset_line(0)
    with pytest.raises(ValueError):
        lines.offset_line(True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        lines.offset_line(100, n_checks=0)
    with pytest.raises(ValueError):
        lines.offset_line(100, alpha=0.0)
    with pytest.raises(ValueError):
        lines.tail_line(0, 0.01)
    with pytest.raises(ValueError):
        lines.tail_line(100, 0.0)
    with pytest.raises(ValueError):
        lines.tail_line(100, 0.7)
    with pytest.raises(ValueError):
        lines.power_of_tail_line(100, 0.05, 0.0)
    with pytest.raises(ValueError):
        lines.power_of_tail_line(100, 0.05, 25.0)
    with pytest.raises(ValueError):
        lines.exact_score_variance(0)
