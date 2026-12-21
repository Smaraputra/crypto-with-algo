"""Tests of horizon.zf1.lock and of the input types `Sums` and `Hist` of horizon.zf1.estimate (Part B)."""

from __future__ import annotations

import dataclasses
from fractions import Fraction

import numpy as np
import pytest

from horizon.zf1 import estimate as est
from horizon.zf1 import lock, spread
from tests.test_horizon_zf1_b_support import make_sums, row, week

# ---------------------------------------------------------------- lock


def test_the_three_re_exports_are_the_spread_objects_themselves() -> None:
    assert lock.LINE is spread.SIZE_LINE_BPS
    assert lock.FLOOR_FACTOR is spread.FLOOR_FACTOR
    assert lock.CAP_FACTOR is spread.CAP_FACTOR


def test_every_constant_of_the_table_has_its_value() -> None:
    assert lock.LINE == 0.10
    assert lock.FLOOR_FACTOR == 0.5
    assert lock.CAP_FACTOR == 10.0
    assert lock.MIN_CELLS_WEEK == 5_000
    assert lock.MIN_WEEKS == 12
    assert lock.CLIP == 50
    assert lock.R_PLUS_MAX == 0.8
    assert lock.FAMILY_ALPHA == 0.05
    assert lock.INTERVAL_SPLIT == 4
    assert lock.UNDEFINED_SHARE_MAX == Fraction(1, 5)
    assert lock.UNDEFINED_GAP_MAX == Fraction(1, 20)
    assert lock.RECOVERY_MIN == 0.5
    assert lock.MEDIAN_BIN_BPS == Fraction(1, 100)
    assert lock.LEGS == ("M", "T")


# ---------------------------------------------------------------- Sums


def valid_sums() -> est.Sums:
    return make_sums(
        [
            row(week(0), 1, sum_wd=2.0, sum_w=4.0, cells=2, s_star=1.5, n_def_a=3, n_def_b=3),
            row(week(0), 2, sum_wd=0.0, sum_w=0.0, cells=0, s_star=2.5),
            row(week(1), 1, sum_wd=1.0, sum_w=2.0, cells=1, s_star=1.5),
        ]
    )


def refusal(**changes: np.ndarray) -> str:
    """The text of the ValueError that `Sums` raises for the valid sums with some columns replaced."""
    with pytest.raises(ValueError) as caught:
        dataclasses.replace(valid_sums(), **changes)
    return str(caught.value)


def assert_named_and_digit_free(message: str, field: str) -> None:
    assert field in message
    assert not any(ch.isdigit() for ch in message), message


def test_the_valid_sums_are_accepted() -> None:
    assert valid_sums().week.size == 3


def test_an_empty_sums_is_accepted() -> None:
    assert make_sums([]).week.size == 0


@pytest.mark.parametrize("field", ["market", "sum_wd", "sum_w", "cells", "s_star", "n_def_a", "sum_clip_b"])
def test_arrays_of_unequal_length_are_refused(field: str) -> None:
    short = getattr(valid_sums(), field)[:2]
    assert_named_and_digit_free(refusal(**{field: short}), field)


@pytest.mark.parametrize("field", ["week", "market", "cells", "n_undef_b"])
def test_an_integer_column_of_the_wrong_dtype_is_refused(field: str) -> None:
    column = getattr(valid_sums(), field).astype(np.float64)
    assert_named_and_digit_free(refusal(**{field: column}), field)


@pytest.mark.parametrize("field", ["sum_wd", "s_star", "sum_clip_a"])
def test_a_float_column_of_the_wrong_dtype_is_refused(field: str) -> None:
    column = getattr(valid_sums(), field).astype(np.float32)
    assert_named_and_digit_free(refusal(**{field: column}), field)


@pytest.mark.parametrize("field", ["week", "sum_w"])
def test_a_column_that_is_not_one_dimensional_is_refused(field: str) -> None:
    column = getattr(valid_sums(), field)
    assert_named_and_digit_free(refusal(**{field: np.stack([column, column])}), field)


@pytest.mark.parametrize("field", ["cells", "n_def_a", "n_def_b", "n_undef_a", "n_undef_b"])
def test_a_negative_count_is_refused(field: str) -> None:
    column = getattr(valid_sums(), field).copy()
    column[2] = -7777
    assert_named_and_digit_free(refusal(**{field: column}), field)


@pytest.mark.parametrize("field", ["sum_wd", "sum_w", "sum_clip_a", "sum_clip_b"])
@pytest.mark.parametrize("bad", [np.nan, np.inf, -np.inf])
def test_a_value_that_is_not_finite_is_refused(field: str, bad: float) -> None:
    column = getattr(valid_sums(), field).copy()
    column[2] = bad
    assert_named_and_digit_free(refusal(**{field: column}), field)


@pytest.mark.parametrize("bad", [np.nan, np.inf, 0.0, -1.5])
def test_an_s_star_that_is_not_finite_or_not_positive_is_refused(bad: float) -> None:
    column = valid_sums().s_star.copy()
    column[1] = bad
    assert_named_and_digit_free(refusal(s_star=column), "s_star")


def test_usable_cells_with_a_weight_that_is_not_positive_are_refused() -> None:
    column = valid_sums().sum_w.copy()
    column[0] = 0.0
    assert_named_and_digit_free(refusal(sum_w=column), "sum_w")


def test_no_usable_cell_with_a_nonzero_sum_wd_is_refused() -> None:
    column = valid_sums().sum_wd.copy()
    column[1] = 0.25
    assert_named_and_digit_free(refusal(sum_wd=column), "sum_wd")


def test_no_usable_cell_with_a_nonzero_sum_w_is_refused() -> None:
    column = valid_sums().sum_w.copy()
    column[1] = 0.25
    message = refusal(sum_w=column)
    assert_named_and_digit_free(message, "sum_w")
    assert "sum_wd" not in message


def test_a_duplicate_week_and_market_is_refused() -> None:
    market = valid_sums().market.copy()
    market[2] = 1
    week_column = valid_sums().week.copy()
    week_column[2] = week_column[0]
    message = refusal(market=market, week=week_column)
    assert "duplicate" in message
    assert not any(ch.isdigit() for ch in message)


def test_the_same_week_in_two_markets_is_not_a_duplicate() -> None:
    assert valid_sums().market.tolist() == [1, 2, 1]


# ---------------------------------------------------------------- Hist


def valid_hist() -> est.Hist:
    return est.Hist(
        week=np.array([week(0), week(1)], dtype=np.int64), counts=np.zeros((2, est.bin_count()), dtype=np.int64)
    )


def hist_refusal(**changes: np.ndarray) -> str:
    with pytest.raises(ValueError) as caught:
        dataclasses.replace(valid_hist(), **changes)
    return str(caught.value)


def test_the_valid_hist_is_accepted() -> None:
    assert valid_hist().counts.shape == (2, est.bin_count())


def test_a_hist_with_unequal_lengths_is_refused() -> None:
    message = hist_refusal(counts=np.zeros((3, est.bin_count()), dtype=np.int64))
    assert_named_and_digit_free(message, "Hist.counts")


def test_a_hist_with_a_wrong_bin_count_is_refused() -> None:
    message = hist_refusal(counts=np.zeros((2, 5), dtype=np.int64))
    assert_named_and_digit_free(message, "Hist.counts")


def test_a_hist_with_a_negative_count_is_refused() -> None:
    counts = np.zeros((2, est.bin_count()), dtype=np.int64)
    counts[1, 7] = -3
    assert_named_and_digit_free(hist_refusal(counts=counts), "Hist.counts")


def test_a_hist_with_a_duplicate_week_is_refused() -> None:
    message = hist_refusal(week=np.array([week(0), week(0)], dtype=np.int64))
    assert_named_and_digit_free(message, "Hist.week")


def test_a_hist_with_the_wrong_dtype_is_refused() -> None:
    assert_named_and_digit_free(hist_refusal(counts=np.zeros((2, est.bin_count()), dtype=np.float64)), "Hist.counts")
    assert_named_and_digit_free(hist_refusal(week=np.array([week(0), week(1)], dtype=np.float64)), "Hist.week")


def test_a_hist_with_a_week_column_that_is_not_one_dimensional_is_refused() -> None:
    message = hist_refusal(week=np.array([[week(0)], [week(1)]], dtype=np.int64))
    assert_named_and_digit_free(message, "Hist.week")
