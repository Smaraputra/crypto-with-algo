"""Tests of the pure arithmetic of the second build of the book series. SANDBOX, exploration, no claim.

No fixture of the sandbox and no engine. Small hand panels only, every expected figure is worked out in a
comment next to it. Weights and returns are dyadic where a test depends on an exact zero, so the arithmetic
of a rebuild trade is exact in float64.
"""

from __future__ import annotations

import ast
from pathlib import Path

import numpy as np
import pytest

from sandbox.checks import book_series_core as core

NAN = float("nan")
INF = float("inf")
ATOL = 1e-12

COUNT_KEYS = ["tradedMismatch", "weightWithoutBar", "exitBelowHeld", "exitAboveHeld"]


def _arr(rows) -> np.ndarray:
    return np.array(rows, dtype=np.float64)


def _close(actual, expected) -> None:
    np.testing.assert_allclose(actual, _arr(expected), rtol=0.0, atol=ATOL)


def _panel(open_rows, close_rows):
    open_ = _arr(open_rows)
    close = _arr(close_rows)
    return core.panel_terms(open_, close), open_, close


def _zero_counts() -> dict[str, int]:
    return dict.fromkeys(COUNT_KEYS, 0)


# ---------------------------------------------------------------------------------------------------------
# Group 1: panel_terms
# ---------------------------------------------------------------------------------------------------------


def _late_hole_early_panel():
    # T = 7, N = 3.
    # coin 0 is listed late: no bar on days 0 and 1, bars on days 2 to 6.
    # coin 1 has a hole of two days inside its life: bars on days 0, 1, 2, none on 3 and 4, bars on 5 and 6.
    # coin 2 ends early: bars on days 0 to 3, none on days 4 to 6.
    open_rows = [
        [NAN, 100.0, 50.0],
        [NAN, 110.0, 40.0],
        [10.0, 121.0, 60.0],
        [12.0, NAN, 30.0],
        [15.0, NAN, NAN],
        [15.0, 100.0, NAN],
        [18.0, 150.0, NAN],
    ]
    close_rows = [
        [NAN, 105.0, 45.0],
        [NAN, 115.0, 55.0],
        [11.0, 120.0, 66.0],
        [13.0, NAN, 36.0],
        [14.0, NAN, NAN],
        [16.0, 110.0, NAN],
        [20.0, 160.0, NAN],
    ]
    return _panel(open_rows, close_rows)


def test_panel_terms_flags_bars_where_the_open_is_finite_and_returns_the_declared_dtypes():
    panel, _, _ = _late_hole_early_panel()
    expected = np.array(
        [
            [False, True, True],
            [False, True, True],
            [True, True, True],
            [True, False, True],
            [True, False, False],
            [True, True, False],
            [True, True, False],
        ]
    )
    assert panel.has_bar.dtype == np.bool_
    assert panel.sale.dtype == np.bool_
    assert panel.ret.dtype == np.float64
    assert panel.later.dtype == np.int64
    assert panel.has_bar.shape == (7, 3)
    np.testing.assert_array_equal(panel.has_bar, expected)


def test_panel_terms_return_is_next_open_over_open_with_a_next_bar_and_close_over_open_without_one():
    panel, _, _ = _late_hole_early_panel()
    # coin 0 (no bar on days 0 and 1: return 0):
    #   day 2: bar on day 3 -> 12 / 10 - 1 = 0.2
    #   day 3: bar on day 4 -> 15 / 12 - 1 = 0.25
    #   day 4: bar on day 5 -> 15 / 15 - 1 = 0
    #   day 5: bar on day 6 -> 18 / 15 - 1 = 0.2
    #   day 6: the last day -> close / open - 1 = 20 / 18 - 1 = 1 / 9
    # coin 1:
    #   day 0: 110 / 100 - 1 = 0.1, day 1: 121 / 110 - 1 = 0.1
    #   day 2: no bar on day 3 -> close / open - 1 = 120 / 121 - 1 = -1 / 121
    #   days 3 and 4: no bar -> 0
    #   day 5: bar on day 6 -> 150 / 100 - 1 = 0.5
    #   day 6: the last day -> 160 / 150 - 1 = 1 / 15
    # coin 2:
    #   day 0: 40 / 50 - 1 = -0.2, day 1: 60 / 40 - 1 = 0.5, day 2: 30 / 60 - 1 = -0.5
    #   day 3: no bar on day 4 -> 36 / 30 - 1 = 0.2
    #   days 4 to 6: no bar -> 0
    expected = [
        [0.0, 0.1, -0.2],
        [0.0, 0.1, 0.5],
        [0.2, -1.0 / 121.0, -0.5],
        [0.25, 0.0, 0.2],
        [0.0, 0.0, 0.0],
        [0.2, 0.5, 0.0],
        [1.0 / 9.0, 1.0 / 15.0, 0.0],
    ]
    _close(panel.ret, expected)


def test_panel_terms_sale_and_later_mark_only_the_day_before_a_hole_or_an_end_and_never_the_last_day():
    panel, _, _ = _late_hole_early_panel()
    # Sale pairs: a bar on d, d not the last day, no bar on d + 1.
    #   coin 0: bars to the last day, day 6 is last and never a sale -> none.
    #   coin 1: bar on day 2 and none on day 3 -> sale (2, 1). Day 6 is last -> not a sale.
    #   coin 2: bar on day 3 and none on day 4 -> sale (3, 2).
    expected_sale = np.zeros((7, 3), dtype=bool)
    expected_sale[2, 1] = True
    expected_sale[3, 2] = True
    np.testing.assert_array_equal(panel.sale, expected_sale)
    # later: the first day after d with a bar again.
    #   (2, 1): days 3 and 4 hold no bar, day 5 does -> 5.
    #   (3, 2): no bar on any later day -> -1. Every other pair is -1.
    expected_later = np.full((7, 3), -1, dtype=np.int64)
    expected_later[2, 1] = 5
    np.testing.assert_array_equal(panel.later, expected_later)


def test_panel_terms_the_last_day_is_never_a_sale_day_even_when_its_coin_has_a_bar():
    panel, _, _ = _panel([[10.0], [10.0], [10.0]], [[10.0], [10.0], [12.0]])
    assert not panel.sale.any()
    assert (panel.later == -1).all()
    # last day: 12 / 10 - 1 = 0.2, day 0 and day 1 have a next bar: 10 / 10 - 1 = 0.
    _close(panel.ret, [[0.0], [0.0], [0.2]])


def test_panel_terms_accepts_a_close_that_is_not_finite_where_the_coin_has_no_bar():
    panel, _, _ = _panel([[10.0, NAN], [10.0, NAN]], [[10.0, NAN], [10.0, 5.0]])
    assert panel.has_bar.tolist() == [[True, False], [True, False]]


# ---------------------------------------------------------------------------------------------------------
# Group 2: funding_rates
# ---------------------------------------------------------------------------------------------------------

DAY0 = 10 * core.DAY_MS
HOUR = core.HOUR_MS
DAY = core.DAY_MS
HALF = HOUR // 2  # 1_800_000 ms


def _funding_rows():
    # (time, rate, where the row lands). days = 3, so the panel ends at DAY0 + 3 * DAY.
    return [
        (DAY0 - DAY, 0.9, "ignored, before the panel"),
        # DAY0 - 1_800_000 plus a half hour is DAY0 exactly -> the open of day 0.
        (DAY0 - HALF, 0.0007, "open of day 0, rounded up from a half hour before"),
        (DAY0 + 8 * HOUR, 0.0001, "inside day 0"),
        # DAY0 + DAY - 1_800_001 plus 1_800_000 is DAY0 + DAY - 1, which floors to 23:00 -> inside day 0.
        (DAY0 + DAY - HALF - 1, 0.0005, "inside day 0, rounded down"),
        # DAY0 + DAY - 1_800_000 plus 1_800_000 is DAY0 + DAY -> the open of day 1.
        (DAY0 + DAY - HALF, 0.0003, "open of day 1, rounded up from a half hour"),
        (DAY0 + DAY + 5, 0.0002, "open of day 1, rounded down from 5 ms"),
        (DAY0 + DAY, 0.0004, "open of day 1, exact"),
        # 12:00 plus 1_799_999 plus 1_800_000 is 12:00 plus 3_599_999 -> floors to 12:00, inside day 2.
        (DAY0 + 2 * DAY + 12 * HOUR + HALF - 1, 0.0006, "inside day 2, 12:00"),
        # 12:00 plus 1_800_000 plus 1_800_000 is 13:00 exactly -> inside day 2, 13:00.
        (DAY0 + 2 * DAY + 12 * HOUR + HALF, 0.0009, "inside day 2, 13:00"),
        # 00:00 of the day after the last day, reached by rounding up from a half hour before -> ignored.
        (DAY0 + 3 * DAY - HALF, 0.7, "ignored, rounds to the end of the panel"),
        (DAY0 + 3 * DAY, 0.8, "ignored, 00:00 of the day after the last day"),
    ]


def _funding_inputs(extra=()):
    rows = _funding_rows() + list(extra)
    times = np.array([row[0] for row in rows], dtype=np.int64)
    rates = np.array([row[1] for row in rows], dtype=np.float64)
    return times, rates


def test_funding_rates_splits_settlements_at_the_open_from_those_inside_a_day_and_rounds_half_hours_up():
    times, rates = _funding_inputs()
    at_open, intraday = core.funding_rates(DAY0, 3, times, rates)
    assert at_open.shape == (3,) and intraday.shape == (3,)
    assert at_open.dtype == np.float64 and intraday.dtype == np.float64
    # at_open[0] = 0.0007 (the row of DAY0 - 1_800_000)
    # at_open[1] = 0.0003 + 0.0002 + 0.0004 = 0.0009
    # at_open[2] = 0
    _close(at_open, [0.0007, 0.0009, 0.0])
    # intraday[0] = 0.0001 + 0.0005 = 0.0006
    # intraday[1] = 0
    # intraday[2] = 0.0006 + 0.0009 = 0.0015
    _close(intraday, [0.0006, 0.0, 0.0015])


def test_funding_rates_ignores_a_row_before_the_panel_and_a_row_at_the_end_even_with_a_rate_that_is_not_finite():
    base_times, base_rates = _funding_inputs()
    expected_open, expected_intraday = core.funding_rates(DAY0, 3, base_times, base_rates)
    # Rows that round to a time before DAY0 or at or after DAY0 + 3 * DAY are ignored, so a nan or an inf
    # rate on them is accepted and changes nothing.
    extra = [(DAY0 - 2 * DAY, NAN, "before"), (DAY0 + 3 * DAY, INF, "end"), (DAY0 + 9 * DAY, -INF, "far after")]
    times, rates = _funding_inputs(extra)
    at_open, intraday = core.funding_rates(DAY0, 3, times, rates)
    np.testing.assert_array_equal(at_open, expected_open)
    np.testing.assert_array_equal(intraday, expected_intraday)


@pytest.mark.parametrize("bad", [NAN, INF, -INF])
def test_funding_rates_refuses_a_rate_that_is_not_finite_on_a_kept_row(bad):
    extra = [(DAY0 + DAY + 3 * HOUR, bad, "kept, inside day 1")]
    times, rates = _funding_inputs(extra)
    with pytest.raises(ValueError):
        core.funding_rates(DAY0, 3, times, rates)


def test_funding_rates_refuses_a_non_finite_rate_on_a_row_that_rounds_into_the_panel_from_before_it():
    # DAY0 - 1_800_000 rounds up to DAY0, so the row is kept although its raw time is before the panel.
    times = np.array([DAY0 - HALF], dtype=np.int64)
    with pytest.raises(ValueError):
        core.funding_rates(DAY0, 2, times, np.array([NAN]))


def test_funding_rates_of_no_rows_is_all_zero_of_the_length_of_days():
    at_open, intraday = core.funding_rates(DAY0, 4, np.array([], dtype=np.int64), np.array([], dtype=np.float64))
    np.testing.assert_array_equal(at_open, np.zeros(4))
    np.testing.assert_array_equal(intraday, np.zeros(4))


# ---------------------------------------------------------------------------------------------------------
# A book of one tranche on two coins, five days, used by groups 3, 4, 7 and 10
# ---------------------------------------------------------------------------------------------------------


def _tranche_case():
    # T = 5, N = 2, start = 2. Opens and closes (closes equal the opens except on the last day).
    #   coin 0 opens: 100, 150, 150, 187.5, 187.5, last close 281.25
    #   coin 1 opens:  80,  40,  60,  60,  45, last close 90
    # returns (every ratio is a dyadic number, so every product below is exact):
    #   coin 0: d0 150/100-1 = 0.5, d1 150/150-1 = 0, d2 187.5/150-1 = 0.25, d3 187.5/187.5-1 = 0,
    #           d4 281.25/187.5-1 = 0.5
    #   coin 1: d0 40/80-1 = -0.5, d1 60/40-1 = 0.5, d2 60/60-1 = 0, d3 45/60-1 = -0.25, d4 90/45-1 = 1.0
    open_rows = [[100.0, 80.0], [150.0, 40.0], [150.0, 60.0], [187.5, 60.0], [187.5, 45.0]]
    close_rows = [[100.0, 80.0], [150.0, 40.0], [150.0, 60.0], [187.5, 60.0], [281.25, 90.0]]
    panel, open_, close = _panel(open_rows, close_rows)

    # Weights. Row 1 is start - 1 and holds a non-zero weight, row 0 is zero (nothing is stored before it).
    weight = _arr([[0.0, 0.0], [0.5, -0.25], [0.75, -0.375], [0.9375, -0.5], [0.5, -0.375]])
    # end_notional = weight * (1 + ret):
    #   row 1: [0.5 * 1, -0.25 * 1.5] = [0.5, -0.375]
    #   row 2: [0.75 * 1.25, -0.375 * 1] = [0.9375, -0.375]
    #   row 3: [0.9375 * 1, -0.5 * 0.75] = [0.9375, -0.375]
    #   row 4: [0.5 * 1.5, -0.375 * 2] = [0.75, -0.75]
    # The rebuild trade |weight[d] - end_notional[d - 1]| (no sale day, so all arrive):
    #   d2: [|0.75 - 0.5|, |-0.375 + 0.375|] = [0.25, 0]
    #   d3: [|0.9375 - 0.9375|, |-0.5 + 0.375|] = [0, 0.125]
    #   d4: [|0.5 - 0.9375|, |-0.375 + 0.375|] = [0.4375, 0]
    # The stored traded equals it. Row 1 (start - 1) holds garbage that no check may judge.
    traded = _arr([[0.0, 0.0], [7.0, 7.0], [0.25, 0.0], [0.0, 0.125], [0.4375, 0.0]])

    rate_open = _arr([[0.5, 0.5], [0.5, 0.5], [0.01, 0.02], [0.04, 0.0], [0.0, -0.08]])
    rate_intraday = _arr([[0.5, 0.5], [0.5, 0.5], [0.08, 0.0], [0.0, 0.16], [0.04, 0.02]])

    # Cost of a side for delay 0. Only the cells the rebuild trades read are finite:
    #   d2 reads row 1 (coin 0 only), d3 reads row 2 (coin 1 only), d4 reads row 3 (coin 0 only).
    # Every other cell is nan, so a read of a pair with a rebuild of zero would fail.
    cost_delay0 = _arr([[NAN, NAN], [0.02, NAN], [NAN, 0.06], [0.04, NAN], [NAN, NAN]])
    # Cost of a side for delay 1: d2 reads row 0, d3 reads row 1, d4 reads row 2 (the row d - 2).
    # Rows 1, 2 and 3 hold different finite values where a read of the row d - 1 would land, so a code that
    # reads d - 1 gives a different figure on every day.
    cost_delay1 = _arr([[0.1, NAN], [0.7, 0.3], [0.5, 0.9], [9.0, NAN], [NAN, NAN]])
    return {
        "panel": panel,
        "open": open_,
        "close": close,
        "weight": weight,
        "traded": traded,
        "rate_open": rate_open,
        "rate_intraday": rate_intraday,
        "cost_delay0": cost_delay0,
        "cost_delay1": cost_delay1,
    }


def _tranche_kwargs(case, delay=0, start=2):
    return {
        "weight": case["weight"].copy(),
        "traded": case["traded"].copy(),
        "panel": case["panel"],
        "cost_of_side": (case["cost_delay0"] if delay == 0 else case["cost_delay1"]).copy(),
        "rate_open": case["rate_open"].copy(),
        "rate_intraday": case["rate_intraday"].copy(),
        "delay": delay,
        "start": start,
    }


# ---------------------------------------------------------------------------------------------------------
# Group 3: book_terms, one tranche, delay 0
# ---------------------------------------------------------------------------------------------------------


def test_book_terms_one_tranche_delay_zero_gross_is_the_sum_of_weight_times_return_from_start_on():
    terms = core.book_terms(**_tranche_kwargs(_tranche_case()))
    # gross[d] = sum over coins of weight[d] * ret[d]
    #   d2: 0.75 * 0.25 + (-0.375) * 0 = 0.1875
    #   d3: 0.9375 * 0 + (-0.5) * (-0.25) = 0.125
    #   d4: 0.5 * 0.5 + (-0.375) * 1.0 = -0.125
    # Rows 0 and 1 are zero although row 1 holds a non-zero weight.
    _close(terms.gross, [0.0, 0.0, 0.1875, 0.125, -0.125])
    assert terms.gross.shape == (5,)


def test_book_terms_one_tranche_funding_charges_open_rate_on_arrived_notional_and_intraday_rate_on_weight():
    terms = core.book_terms(**_tranche_kwargs(_tranche_case()))
    # coin_funding[d, i] = rate_open[d, i] * end_notional[d - 1, i] + rate_intraday[d, i] * weight[d, i]
    #   d2 coin 0: 0.01 * 0.5 + 0.08 * 0.75 = 0.005 + 0.06 = 0.065
    #   d2 coin 1: 0.02 * (-0.375) + 0.0 * (-0.375) = -0.0075
    #   d3 coin 0: 0.04 * 0.9375 + 0.0 * 0.9375 = 0.0375
    #   d3 coin 1: 0.0 * (-0.375) + 0.16 * (-0.5) = -0.08
    #   d4 coin 0: 0.0 * 0.9375 + 0.04 * 0.5 = 0.02
    #   d4 coin 1: (-0.08) * (-0.375) + 0.02 * (-0.375) = 0.03 - 0.0075 = 0.0225
    _close(
        terms.coin_funding,
        [[0.0, 0.0], [0.0, 0.0], [0.065, -0.0075], [0.0375, -0.08], [0.02, 0.0225]],
    )
    # funding[d] = the sum over the coins, a long pays a positive rate:
    #   d2: 0.065 - 0.0075 = 0.0575, d3: 0.0375 - 0.08 = -0.0425, d4: 0.02 + 0.0225 = 0.0425
    # Row 1 holds rates of 0.5 and a weight, and is not read (it is before start).
    _close(terms.funding, [0.0, 0.0, 0.0575, -0.0425, 0.0425])


def test_book_terms_one_tranche_end_notional_is_weight_times_one_plus_return_on_every_row():
    terms = core.book_terms(**_tranche_kwargs(_tranche_case()))
    # See the case: row 0 is zero, then [0.5, -0.375], [0.9375, -0.375], [0.9375, -0.375], [0.75, -0.75].
    _close(terms.end_notional, [[0.0, 0.0], [0.5, -0.375], [0.9375, -0.375], [0.9375, -0.375], [0.75, -0.75]])


def test_book_terms_one_tranche_delay_zero_cost_is_the_rebuild_trade_times_the_cost_of_side_at_the_row_d_minus_1():
    terms = core.book_terms(**_tranche_kwargs(_tranche_case()))
    # cost[d] = sum over coins of rebuild[d] * cost_of_side[d - 1]:
    #   d2: 0.25 * cost[1, 0] = 0.25 * 0.02 = 0.005 (coin 1 rebuild 0: cost[1, 1] is nan and is not read)
    #   d3: 0.125 * cost[2, 1] = 0.125 * 0.06 = 0.0075 (coin 0 rebuild 0: cost[2, 0] is nan and is not read)
    #   d4: 0.4375 * cost[3, 0] = 0.4375 * 0.04 = 0.0175 (coin 1 rebuild 0: cost[3, 1] is nan)
    _close(terms.cost, [0.0, 0.0, 0.005, 0.0075, 0.0175])


def test_book_terms_one_tranche_every_count_is_zero_and_the_row_before_start_is_not_judged():
    terms = core.book_terms(**_tranche_kwargs(_tranche_case()))
    # The traded of rows 2 to 4 equals the rebuild trade, no weight lacks a bar, no pair is a sale.
    # Row 1 holds a traded of 7 against a rebuild trade of 0.5 (arriving 0 from row 0): it would count
    # as one mismatch per coin if the second build judged it.
    assert terms.counts == _zero_counts()
    assert list(terms.counts) == COUNT_KEYS
    assert all(type(value) is int for value in terms.counts.values())


def test_book_terms_rows_before_start_of_gross_funding_cost_coin_funding_and_exit_notional_are_zero():
    terms = core.book_terms(**_tranche_kwargs(_tranche_case()))
    assert terms.gross[:2].tolist() == [0.0, 0.0]
    assert terms.funding[:2].tolist() == [0.0, 0.0]
    assert terms.cost[:2].tolist() == [0.0, 0.0]
    assert not terms.coin_funding[:2].any()
    assert not terms.exit_notional.any()
    assert terms.coin_funding.shape == (5, 2)
    assert terms.exit_notional.shape == (5, 2)
    assert terms.end_notional.shape == (5, 2)


def test_book_terms_does_not_read_the_funding_rates_of_the_rows_before_start():
    kwargs = _tranche_kwargs(_tranche_case())
    kwargs["rate_open"][0, 0] = NAN
    kwargs["rate_intraday"][1, 1] = INF
    expected = core.book_terms(**_tranche_kwargs(_tranche_case()))
    terms = core.book_terms(**kwargs)
    np.testing.assert_array_equal(terms.funding, expected.funding)
    np.testing.assert_array_equal(terms.coin_funding, expected.coin_funding)


# ---------------------------------------------------------------------------------------------------------
# Group 4: delay 1 reads the cost at the row d - 2
# ---------------------------------------------------------------------------------------------------------


def test_book_terms_delay_one_reads_the_rebuild_cost_at_the_row_d_minus_2_and_not_at_d_minus_1():
    terms = core.book_terms(**_tranche_kwargs(_tranche_case(), delay=1))
    # Same book, delay 1: cost[d] = sum over coins of rebuild[d] * cost_of_side[d - 2]:
    #   d2: 0.25 * cost[0, 0] = 0.25 * 0.1 = 0.025
    #   d3: 0.125 * cost[1, 1] = 0.125 * 0.3 = 0.0375
    #   d4: 0.4375 * cost[2, 0] = 0.4375 * 0.5 = 0.21875
    # A read at the row d - 1 would give 0.25 * 0.7 = 0.175, 0.125 * 0.9 = 0.1125 and 0.4375 * 9.0 = 3.9375.
    _close(terms.cost, [0.0, 0.0, 0.025, 0.0375, 0.21875])
    assert not np.allclose(terms.cost[2:], [0.175, 0.1125, 3.9375])


def test_book_terms_delay_one_leaves_gross_funding_and_counts_as_they_are_for_delay_zero():
    delay_zero = core.book_terms(**_tranche_kwargs(_tranche_case(), delay=0))
    delay_one = core.book_terms(**_tranche_kwargs(_tranche_case(), delay=1))
    np.testing.assert_array_equal(delay_one.gross, delay_zero.gross)
    np.testing.assert_array_equal(delay_one.funding, delay_zero.funding)
    assert delay_one.counts == _zero_counts()


def test_book_terms_delay_one_accepts_the_smallest_start_two_and_refuses_start_one():
    core.book_terms(**_tranche_kwargs(_tranche_case(), delay=1, start=2))
    with pytest.raises(ValueError):
        core.book_terms(**_tranche_kwargs(_tranche_case(), delay=1, start=1))


# ---------------------------------------------------------------------------------------------------------
# A book with a missing-bar sale, used by groups 5, 6, 7 and 9
# ---------------------------------------------------------------------------------------------------------


def _sale_case():
    # T = 6, N = 2, start = 2. Coin 0 has bars on days 0 to 3 and none on days 4 and 5: day 3 is its sale day.
    # Coin 1 is flat at 50 with a weight of zero all along.
    #   coin 0 opens:  100, 200, 100, 150 and closes 100, 200, 100, 225
    #   ret: d0 200/100-1 = 1.0, d1 100/200-1 = -0.5, d2 150/100-1 = 0.5, d3 (sale) 225/150-1 = 0.5
    open_rows = [[100.0, 50.0], [200.0, 50.0], [100.0, 50.0], [150.0, 50.0], [NAN, 50.0], [NAN, 50.0]]
    close_rows = [[100.0, 50.0], [200.0, 50.0], [100.0, 50.0], [225.0, 50.0], [NAN, 50.0], [NAN, 50.0]]
    panel, open_, close = _panel(open_rows, close_rows)

    weight = np.zeros((6, 2))
    weight[1, 0] = 0.25
    weight[2, 0] = 0.25
    weight[3, 0] = 0.5
    # end_notional of coin 0: row 1 = 0.25 * (1 - 0.5) = 0.125, row 2 = 0.25 * 1.5 = 0.375, row 3 = 0.5 * 1.5 = 0.75.
    # rebuild: d2 = |0.25 - 0.125| = 0.125, d3 = |0.5 - 0.375| = 0.125.
    # d3 is the sale day: the stored traded holds the rebuild 0.125 plus the exit of the whole held 0.75 = 0.875.
    # d4: day 3 is a sale day, so nothing arrives, weight 0, rebuild 0, traded 0. d5: end_notional[4] = 0, rebuild 0.
    traded = np.zeros((6, 2))
    traded[1, :] = 3.0
    traded[2, 0] = 0.125
    traded[3, 0] = 0.875

    rate_open = np.zeros((6, 2))
    rate_intraday = np.zeros((6, 2))
    rate_open[1, 0] = 0.6  # before start, never read
    rate_open[2, 0] = 0.02
    rate_open[3, 0] = 0.08
    rate_open[4, 0] = 0.04  # the settlement at the open of the day after the sale
    rate_open[5, 0] = 0.9  # nothing is held at the end of day 4, so it charges nothing
    rate_intraday[2, 0] = 0.04
    rate_intraday[4, 0] = 0.5  # weight is zero on day 4

    # cost_of_side of coin 0 by row: 0.001, 0.002, 0.004 and then nan (never read), coin 1 all nan.
    cost = np.full((6, 2), NAN)
    cost[0, 0] = 0.001
    cost[1, 0] = 0.002
    cost[2, 0] = 0.004
    return {
        "panel": panel,
        "open": open_,
        "close": close,
        "weight": weight,
        "traded": traded,
        "rate_open": rate_open,
        "rate_intraday": rate_intraday,
        "cost": cost,
    }


def _sale_kwargs(case, delay=0, start=2):
    return {
        "weight": case["weight"].copy(),
        "traded": case["traded"].copy(),
        "panel": case["panel"],
        "cost_of_side": case["cost"].copy(),
        "rate_open": case["rate_open"].copy(),
        "rate_intraday": case["rate_intraday"].copy(),
        "delay": delay,
        "start": start,
    }


# ---------------------------------------------------------------------------------------------------------
# Group 5: a sale day
# ---------------------------------------------------------------------------------------------------------


def test_the_sale_case_panel_marks_day_three_of_coin_zero_as_its_only_sale_day_and_final():
    case = _sale_case()
    expected = np.zeros((6, 2), dtype=bool)
    expected[3, 0] = True
    np.testing.assert_array_equal(case["panel"].sale, expected)
    assert case["panel"].later[3, 0] == -1


def test_book_terms_sale_day_exit_notional_is_traded_less_the_rebuild_trade():
    terms = core.book_terms(**_sale_kwargs(_sale_case()))
    # exit_notional[3, 0] = traded - rebuild = 0.875 - 0.125 = 0.75 (the held notional 0.5 * 1.5). Zero elsewhere.
    expected = np.zeros((6, 2))
    expected[3, 0] = 0.75
    _close(terms.exit_notional, expected)
    assert terms.end_notional[3, 0] == pytest.approx(0.75, abs=ATOL)
    assert terms.counts == _zero_counts()


@pytest.mark.parametrize(
    ("delay", "expected_cost"),
    [
        # delay 0: cost[2] = 0.125 * cost[1, 0] = 0.125 * 0.002 = 0.00025
        #          cost[3] = 0.125 * cost[2, 0] + 0.75 * cost[2, 0] = 0.875 * 0.004 = 0.0035
        (0, [0.0, 0.0, 0.00025, 0.0035, 0.0, 0.0]),
        # delay 1: cost[2] = 0.125 * cost[0, 0] = 0.125 * 0.001 = 0.000125
        #          cost[3] = 0.125 * cost[1, 0] + 0.75 * cost[2, 0] = 0.125 * 0.002 + 0.75 * 0.004 = 0.00025 + 0.003
        #                  = 0.00325 (the exit is read at the row d - 1 = 2 whatever the delay)
        (1, [0.0, 0.0, 0.000125, 0.00325, 0.0, 0.0]),
    ],
)
def test_book_terms_sale_day_exit_cost_is_read_at_the_row_d_minus_1_whatever_the_delay(delay, expected_cost):
    terms = core.book_terms(**_sale_kwargs(_sale_case(), delay=delay))
    # Days 4 and 5 trade nothing, so their cost rows (nan) are not read and the cost there is zero.
    _close(terms.cost, expected_cost)


def test_book_terms_after_a_sale_the_weight_is_gone_and_nothing_arrives_so_no_trade_or_mismatch_is_seen():
    terms = core.book_terms(**_sale_kwargs(_sale_case()))
    # Day 4: weight 0, the coin was sold at the close of day 3, so arriving is 0 and rebuild is 0.
    # If arriving were the sold notional 0.75, rebuild would be 0.75 against a traded of 0.
    assert terms.counts["tradedMismatch"] == 0
    assert terms.counts["weightWithoutBar"] == 0
    assert terms.cost[4] == 0.0
    assert terms.cost[5] == 0.0
    assert terms.exit_notional[4, 0] == 0.0


def test_book_terms_the_settlement_at_the_open_of_the_day_after_a_sale_is_charged_on_the_sold_notional():
    terms = core.book_terms(**_sale_kwargs(_sale_case()))
    # coin_funding[d, 0] = rate_open * end_notional[d - 1] + rate_intraday * weight:
    #   d2: 0.02 * 0.125 + 0.04 * 0.25 = 0.0025 + 0.01 = 0.0125
    #   d3: 0.08 * 0.375 + 0.0 * 0.5 = 0.03
    #   d4: 0.04 * 0.75 + 0.5 * 0 = 0.03 (the sold notional of day 3, weight 0 on day 4)
    #   d5: 0.9 * end_notional[4] = 0.9 * 0 = 0 (nothing is held at the end of day 4)
    _close(terms.funding, [0.0, 0.0, 0.0125, 0.03, 0.03, 0.0])
    # gross: d2 = 0.25 * 0.5 = 0.125, d3 = 0.5 * 0.5 = 0.25, d4 and d5 = 0.
    _close(terms.gross, [0.0, 0.0, 0.125, 0.25, 0.0, 0.0])


# ---------------------------------------------------------------------------------------------------------
# Group 6: two tranches with opposite signs on a sale day
# ---------------------------------------------------------------------------------------------------------


def test_book_terms_sale_day_with_opposite_tranches_counts_exit_above_held_and_costs_the_stored_notional():
    case = _sale_case()
    # Two tranches hold coin 0 with opposite signs: +0.375 and -0.25, so the book weight is +0.125
    # (dyadic stand-ins for +0.3 and -0.2, so +0.1 net). The book weight is 0.125 on days 1, 2 and 3.
    #   end_notional: row 1 = 0.125 * 0.5 = 0.0625, row 2 = 0.125 * 1.5 = 0.1875, row 3 = 0.125 * 1.5 = 0.1875
    #   rebuild: d2 = |0.125 - 0.0625| = 0.0625, d3 = |0.125 - 0.1875| = 0.0625
    # On the sale day each tranche is sold at its own notional: (0.375 + 0.25) * 1.5 = 0.9375, that is 0.625 times
    # the growth of 1.5. So the stored traded of day 3 is the rebuild 0.0625 plus 0.9375 = 1.0.
    weight = np.zeros((6, 2))
    weight[1:4, 0] = 0.125
    traded = np.zeros((6, 2))
    traded[1, :] = 3.0
    traded[2, 0] = 0.0625
    traded[3, 0] = 1.0
    kwargs = _sale_kwargs(case)
    kwargs["weight"] = weight
    kwargs["traded"] = traded
    kwargs["rate_open"] = np.zeros((6, 2))
    kwargs["rate_intraday"] = np.zeros((6, 2))
    terms = core.book_terms(**kwargs)
    # exit_notional[3, 0] = 1.0 - 0.0625 = 0.9375 against a held notional of 0.1875: above held by far.
    assert terms.exit_notional[3, 0] == pytest.approx(0.9375, abs=ATOL)
    assert terms.end_notional[3, 0] == pytest.approx(0.1875, abs=ATOL)
    assert terms.counts == {"tradedMismatch": 0, "weightWithoutBar": 0, "exitBelowHeld": 0, "exitAboveHeld": 1}
    # cost[2] = 0.0625 * cost[1, 0] = 0.0625 * 0.002 = 0.000125
    # cost[3] = 0.0625 * cost[2, 0] + 0.9375 * cost[2, 0] = (0.0625 + 0.9375) * 0.004 = 0.004
    # (with the held notional instead it would be (0.0625 + 0.1875) * 0.004 = 0.001)
    _close(terms.cost, [0.0, 0.0, 0.000125, 0.004, 0.0, 0.0])


# ---------------------------------------------------------------------------------------------------------
# Group 7: each count on its own
# ---------------------------------------------------------------------------------------------------------


def _count_kwargs(delay=0, start=2):
    # The sale case with a finite cost of side everywhere, so any trade can be costed.
    kwargs = _sale_kwargs(_sale_case(), delay=delay, start=start)
    kwargs["cost_of_side"] = np.full((6, 2), 0.001)
    kwargs["rate_open"] = np.zeros((6, 2))
    kwargs["rate_intraday"] = np.zeros((6, 2))
    return kwargs


def test_count_base_case_has_every_count_zero():
    assert core.book_terms(**_count_kwargs()).counts == _zero_counts()


def test_count_traded_mismatch_alone_counts_a_traded_that_differs_from_the_rebuild_trade_on_a_non_sale_pair():
    kwargs = _count_kwargs()
    # rebuild[2, 0] = 0.125, a stored traded of 0.625 differs by 0.5.
    kwargs["traded"][2, 0] = 0.625
    counts = core.book_terms(**kwargs).counts
    assert counts == {"tradedMismatch": 1, "weightWithoutBar": 0, "exitBelowHeld": 0, "exitAboveHeld": 0}


def test_count_traded_mismatch_uses_the_tolerance_of_one_billionth():
    # A difference of 5e-10 is below the tolerance of 1e-9 and a difference of 2e-9 is above it.
    below = _count_kwargs()
    below["traded"][2, 0] = 0.125 + 5e-10
    assert core.book_terms(**below).counts == _zero_counts()
    above = _count_kwargs()
    above["traded"][2, 0] = 0.125 + 2e-9
    assert core.book_terms(**above).counts["tradedMismatch"] == 1


def test_count_weight_without_bar_alone_counts_a_non_zero_weight_on_a_day_the_coin_has_no_bar():
    kwargs = _count_kwargs()
    # Coin 0 has no bar on day 4. A weight of 0.5 there arrives from nothing (day 3 is a sale day), so the
    # rebuild trade of day 4 is 0.5, and its stored traded is 0.5. On day 5 the held notional is
    # 0.5 * (1 + 0) = 0.5 (no bar, return 0) and the weight is 0, so the rebuild trade is 0.5 and so is the traded.
    kwargs["weight"][4, 0] = 0.5
    kwargs["traded"][4, 0] = 0.5
    kwargs["traded"][5, 0] = 0.5
    counts = core.book_terms(**kwargs).counts
    assert counts == {"tradedMismatch": 0, "weightWithoutBar": 1, "exitBelowHeld": 0, "exitAboveHeld": 0}


def test_count_exit_below_held_alone_counts_a_sale_pair_whose_exit_is_less_than_the_held_notional():
    kwargs = _count_kwargs()
    # exit = traded - rebuild = 0.625 - 0.125 = 0.5 against a held notional of 0.75.
    kwargs["traded"][3, 0] = 0.625
    counts = core.book_terms(**kwargs).counts
    assert counts == {"tradedMismatch": 0, "weightWithoutBar": 0, "exitBelowHeld": 1, "exitAboveHeld": 0}


def test_count_exit_above_held_alone_counts_a_sale_pair_whose_exit_is_more_than_the_held_notional():
    kwargs = _count_kwargs()
    # exit = traded - rebuild = 1.125 - 0.125 = 1.0 against a held notional of 0.75.
    kwargs["traded"][3, 0] = 1.125
    counts = core.book_terms(**kwargs).counts
    assert counts == {"tradedMismatch": 0, "weightWithoutBar": 0, "exitBelowHeld": 0, "exitAboveHeld": 1}


def test_count_exit_counts_use_the_tolerance_of_one_billionth_on_both_sides():
    # Held notional 0.75, rebuild 0.125, so a traded of 0.875 means an exit equal to the held notional.
    inside = _count_kwargs()
    inside["traded"][3, 0] = 0.875 + 5e-10
    assert core.book_terms(**inside).counts == _zero_counts()
    above = _count_kwargs()
    above["traded"][3, 0] = 0.875 + 2e-9
    assert core.book_terms(**above).counts["exitAboveHeld"] == 1
    assert core.book_terms(**above).counts["exitBelowHeld"] == 0
    below = _count_kwargs()
    below["traded"][3, 0] = 0.875 - 2e-9
    assert core.book_terms(**below).counts["exitBelowHeld"] == 1
    assert core.book_terms(**below).counts["exitAboveHeld"] == 0


def test_counts_leave_out_the_sale_pair_before_start_even_when_its_stored_traded_is_garbage():
    kwargs = _count_kwargs(start=4)
    # start = 4: row 3 is start - 1 and holds the weight 0.5 of coin 0 and a garbage traded.
    # The sale pair (3, 0) is before start, so no count and no exit notional looks at it.
    kwargs["weight"] = np.zeros((6, 2))
    kwargs["weight"][3, 0] = 0.5
    kwargs["traded"] = np.zeros((6, 2))
    kwargs["traded"][3, :] = 123.0
    kwargs["rate_open"][4, 0] = 0.04
    terms = core.book_terms(**kwargs)
    assert terms.counts == _zero_counts()
    assert not terms.exit_notional.any()
    # Day 3 is a sale day, so nothing arrives on day 4: rebuild is 0 and so is the cost. The settlement of
    # day 4 is charged on the notional that left at the close of day 3: 0.04 * (0.5 * 1.5) = 0.03.
    _close(terms.cost, [0.0] * 6)
    _close(terms.funding, [0.0, 0.0, 0.0, 0.0, 0.03, 0.0])


def test_counts_look_only_at_days_from_start_on_for_a_weight_without_a_bar_on_the_row_start_minus_1():
    # T = 4, one coin listed on day 2: no bar on days 0 and 1. Weight 0.5 on days 1, 2 and 3.
    panel, _, _ = _panel([[NAN], [NAN], [100.0], [100.0]], [[NAN], [NAN], [100.0], [110.0]])
    weight = _arr([[0.0], [0.5], [0.5], [0.5]])
    # Day 1 has no bar, so its return is 0 and end_notional[1] = 0.5. Day 2: nothing is a sale day, so arriving
    # is 0.5 and rebuild is 0. Day 3 likewise. The traded of row 1 is the rebuild trade 0.5 from nothing.
    traded = _arr([[0.0], [0.5], [0.0], [0.0]])
    cost = np.full((4, 1), 0.001)
    rates = np.zeros((4, 1))
    kwargs = {
        "weight": weight,
        "traded": traded,
        "panel": panel,
        "cost_of_side": cost,
        "rate_open": rates,
        "rate_intraday": rates,
        "delay": 0,
    }
    from_two = core.book_terms(start=2, **kwargs)
    assert from_two.counts == _zero_counts()
    # With start = 1 row 1 is a day of the series: a weight of 0.5 with no bar counts once, nothing else does.
    from_one = core.book_terms(start=1, **kwargs)
    assert from_one.counts == {"tradedMismatch": 0, "weightWithoutBar": 1, "exitBelowHeld": 0, "exitAboveHeld": 0}


# ---------------------------------------------------------------------------------------------------------
# Group 8: line_series
# ---------------------------------------------------------------------------------------------------------


def _hand_terms(gross, funding, cost):
    days = len(gross)
    zeros = np.zeros((days, 2))
    return core.BookTerms(
        gross=_arr(gross),
        funding=_arr(funding),
        cost=_arr(cost),
        coin_funding=zeros.copy(),
        end_notional=zeros.copy(),
        exit_notional=zeros.copy(),
        counts=_zero_counts(),
    )


def _line_inputs(twin_cost_a=9.0, twin_cost_b=7.0):
    cell = _hand_terms(
        [0.0, 0.0, 0.10, 0.20, -0.05],
        [0.0, 0.0, 0.01, -0.02, 0.03],
        [0.0, 0.0, 0.004, 0.006, 0.002],
    )
    twin_a = _hand_terms(
        [0.0, 0.0, 0.04, 0.10, 0.01],
        [0.0, 0.0, 0.005, 0.01, 0.01],
        [0.0, 0.0, twin_cost_a, twin_cost_a, twin_cost_a],
    )
    twin_b = _hand_terms(
        [0.0, 0.0, 0.02, 0.06, 0.03],
        [0.0, 0.0, 0.015, 0.0, 0.03],
        [0.0, 0.0, twin_cost_b, twin_cost_b, twin_cost_b],
    )
    return cell, [twin_a, twin_b]


def test_line_series_with_two_twins_gives_the_cell_columns_and_the_tested_columns_by_hand():
    cell, twins = _line_inputs()
    series = core.line_series(cell, twins, 2)
    # Days 2 to 4 only.
    _close(series.gross, [0.10, 0.20, -0.05])
    _close(series.cost, [0.004, 0.006, 0.002])
    _close(series.funding, [0.01, -0.02, 0.03])
    # net = gross - cost - funding:
    #   d2: 0.10 - 0.004 - 0.01 = 0.086, d3: 0.20 - 0.006 + 0.02 = 0.214, d4: -0.05 - 0.002 - 0.03 = -0.082
    _close(series.net, [0.086, 0.214, -0.082])
    # mean twin gross: d2 (0.04 + 0.02) / 2 = 0.03, d3 (0.10 + 0.06) / 2 = 0.08, d4 (0.01 + 0.03) / 2 = 0.02
    # tested_gross = gross - mean: [0.07, 0.12, -0.07]
    assert series.tested_gross is not None
    assert series.tested_net is not None
    _close(series.tested_gross, [0.07, 0.12, -0.07])
    # mean twin funding: d2 (0.005 + 0.015) / 2 = 0.01, d3 (0.01 + 0.0) / 2 = 0.005, d4 (0.01 + 0.03) / 2 = 0.02
    # cell funding less that mean: [0.0, -0.025, 0.01]
    # tested_net = tested_gross - (funding - mean funding) - cost:
    #   d2: 0.07 - 0.0 - 0.004 = 0.066, d3: 0.12 + 0.025 - 0.006 = 0.139, d4: -0.07 - 0.01 - 0.002 = -0.082
    _close(series.tested_net, [0.066, 0.139, -0.082])


def test_line_series_never_reads_the_cost_of_a_twin():
    cell, twins = _line_inputs(twin_cost_a=9.0, twin_cost_b=7.0)
    other_cell, other_twins = _line_inputs(twin_cost_a=0.0, twin_cost_b=NAN)
    first = core.line_series(cell, twins, 2)
    second = core.line_series(other_cell, other_twins, 2)
    np.testing.assert_array_equal(first.tested_net, second.tested_net)
    np.testing.assert_array_equal(first.tested_gross, second.tested_gross)
    np.testing.assert_array_equal(first.net, second.net)


def test_line_series_without_twins_has_no_tested_columns_and_the_same_net():
    cell, _ = _line_inputs()
    series = core.line_series(cell, [], 2)
    assert series.tested_gross is None
    assert series.tested_net is None
    _close(series.net, [0.086, 0.214, -0.082])


def test_line_series_with_one_twin_subtracts_that_twin_itself():
    cell, twins = _line_inputs()
    series = core.line_series(cell, twins[:1], 2)
    # tested_gross = [0.10 - 0.04, 0.20 - 0.10, -0.05 - 0.01] = [0.06, 0.10, -0.06]
    # tested_net = tested_gross - (funding - twin funding) - cost:
    #   d2: 0.06 - (0.01 - 0.005) - 0.004 = 0.051
    #   d3: 0.10 - (-0.02 - 0.01) - 0.006 = 0.124
    #   d4: -0.06 - (0.03 - 0.01) - 0.002 = -0.082
    _close(series.tested_gross, [0.06, 0.10, -0.06])
    _close(series.tested_net, [0.051, 0.124, -0.082])


# ---------------------------------------------------------------------------------------------------------
# Group 9: sale_terms
# ---------------------------------------------------------------------------------------------------------


def _sale_terms_inputs():
    # T = 7, N = 4, start = 2.
    #   coin 0: bars on days 0 to 3, none on 4 and 5, a bar on day 6 -> an INSIDE pair (3, 0), later 6
    #   coin 1: bars on days 0 to 4, none on 5 and 6 -> a FINAL pair (4, 1)
    #   coin 2: a bar on day 0, none on days 1 and 2, bars on days 3 to 6 -> a pair (0, 2) before start
    #   coin 3: bars on days 0 to 2, none from day 3 -> a FINAL pair (2, 3), on day start itself
    open_rows = [
        [100.0, 50.0, 80.0, 10.0],
        [100.0, 50.0, NAN, 10.0],
        [100.0, 50.0, NAN, 10.0],
        [100.0, 50.0, 80.0, NAN],
        [NAN, 40.0, 80.0, NAN],
        [NAN, NAN, 80.0, NAN],
        [120.0, NAN, 80.0, NAN],
    ]
    close_rows = [
        [100.0, 50.0, 90.0, 10.0],
        [100.0, 50.0, NAN, 10.0],
        [100.0, 50.0, NAN, 12.0],
        [150.0, 50.0, 80.0, NAN],
        [NAN, 60.0, 80.0, NAN],
        [NAN, NAN, 80.0, NAN],
        [132.0, NAN, 80.0, NAN],
    ]
    panel, open_, close = _panel(open_rows, close_rows)

    def book(entries):
        end = np.zeros((7, 4))
        for (day, coin), value in entries.items():
            end[day, coin] = value
        return core.BookTerms(
            gross=np.zeros(7),
            funding=np.zeros(7),
            cost=np.zeros(7),
            coin_funding=np.zeros((7, 4)),
            end_notional=end,
            exit_notional=np.zeros((7, 4)),
            counts=_zero_counts(),
        )

    cell = book({(3, 0): 0.5, (4, 1): -0.25, (0, 2): 0.4})
    twin_a = book({(3, 0): 0.1, (4, 1): -0.05, (2, 3): 0.07})
    twin_b = book({(3, 0): 0.3, (4, 1): -0.15, (2, 3): 0.07})
    return panel, open_, close, cell, [twin_a, twin_b]


def test_sale_terms_inputs_panel_has_the_four_sale_pairs_that_the_tests_expect():
    panel, _, _, _, _ = _sale_terms_inputs()
    expected = np.zeros((7, 4), dtype=bool)
    for pair in [(0, 2), (2, 3), (3, 0), (4, 1)]:
        expected[pair] = True
    np.testing.assert_array_equal(panel.sale, expected)
    assert panel.later[3, 0] == 6
    assert panel.later[0, 2] == 3
    assert panel.later[4, 1] == -1
    assert panel.later[2, 3] == -1


def test_sale_terms_with_twins_counts_the_cell_book_only_and_sums_the_tested_notionals_of_final_and_inside_pairs():
    panel, open_, close, cell, twins = _sale_terms_inputs()
    terms = core.sale_terms(cell, twins, panel, open_, close, 2)
    # The pairs from start 2 on: (2, 3) final, (3, 0) inside, (4, 1) final. The pair (0, 2) is left out.
    # held counts the cell's own non-zero notionals: (4, 1) = -0.25 is final, (2, 3) is 0 in the cell (twins
    # hold 0.07 there) and does not count, (3, 0) = 0.5 is inside. The decoy (0, 2) = 0.4 is before start.
    assert terms.held_final == 1
    assert terms.held_inside == 1
    # final_abs_cell = |-0.25| + |0| = 0.25
    assert terms.final_abs_cell == pytest.approx(0.25, abs=ATOL)
    # twin means: (3, 0) (0.1 + 0.3) / 2 = 0.2, (4, 1) (-0.05 - 0.15) / 2 = -0.1, (2, 3) (0.07 + 0.07) / 2 = 0.07
    # n_tested: (3, 0) = 0.5 - 0.2 = 0.3, (4, 1) = -0.25 + 0.1 = -0.15, (2, 3) = 0 - 0.07 = -0.07
    # final_abs_tested = |-0.15| + |-0.07| = 0.22
    assert terms.final_abs_tested == pytest.approx(0.22, abs=ATOL)
    # inside_abs_tested = |0.3| = 0.3
    assert terms.inside_abs_tested == pytest.approx(0.3, abs=ATOL)
    assert isinstance(terms.held_final, int) and isinstance(terms.held_inside, int)
    assert isinstance(terms.final_abs_cell, float)
    assert isinstance(terms.final_abs_tested, float)
    assert isinstance(terms.inside_abs_tested, float)


def test_sale_terms_carry_is_booked_on_the_day_later_and_leaves_out_a_pair_before_start():
    panel, open_, close, cell, twins = _sale_terms_inputs()
    terms = core.sale_terms(cell, twins, panel, open_, close, 2)
    # The arrays run from start 2 to the last day 6: five entries, index = day - 2.
    assert terms.carry_cell.shape == (5,)
    assert terms.carry_tested.shape == (5,)
    # Inside pair (3, 0): gap return g = open[6, 0] / close[3, 0] - 1 = 120 / 150 - 1 = -0.2, booked on day 6
    # (index 4): carry_cell = 0.5 * (-0.2) = -0.1, carry_tested = 0.3 * (-0.2) = -0.06.
    # The pair (0, 2) is before start: it would have booked 0.4 * (80 / 90 - 1) on day 3 (index 1) and must not.
    _close(terms.carry_cell, [0.0, 0.0, 0.0, 0.0, -0.1])
    _close(terms.carry_tested, [0.0, 0.0, 0.0, 0.0, -0.06])


def test_sale_terms_without_twins_the_tested_notional_equals_the_cell_notional():
    panel, open_, close, cell, _ = _sale_terms_inputs()
    terms = core.sale_terms(cell, [], panel, open_, close, 2)
    # n_tested = n_cell: final_abs_tested = |-0.25| + |0| = 0.25, inside_abs_tested = |0.5| = 0.5,
    # carry_tested = carry_cell = 0.5 * (-0.2) = -0.1 on day 6.
    assert terms.final_abs_cell == pytest.approx(0.25, abs=ATOL)
    assert terms.final_abs_tested == pytest.approx(0.25, abs=ATOL)
    assert terms.inside_abs_tested == pytest.approx(0.5, abs=ATOL)
    _close(terms.carry_cell, [0.0, 0.0, 0.0, 0.0, -0.1])
    _close(terms.carry_tested, [0.0, 0.0, 0.0, 0.0, -0.1])
    assert terms.held_final == 1
    assert terms.held_inside == 1


def test_sale_terms_with_a_later_start_leaves_out_the_pairs_before_it():
    panel, open_, close, cell, twins = _sale_terms_inputs()
    terms = core.sale_terms(cell, twins, panel, open_, close, 4)
    # Only (4, 1) remains: final, held in the cell, n_tested = -0.15. The inside pair (3, 0) is before start 4.
    assert terms.held_final == 1
    assert terms.held_inside == 0
    assert terms.final_abs_cell == pytest.approx(0.25, abs=ATOL)
    assert terms.final_abs_tested == pytest.approx(0.15, abs=ATOL)
    assert terms.inside_abs_tested == 0.0
    # Days 4 to 6: three entries, all zero.
    _close(terms.carry_cell, [0.0, 0.0, 0.0])
    _close(terms.carry_tested, [0.0, 0.0, 0.0])


# ---------------------------------------------------------------------------------------------------------
# Group 10: every refusal of the core
# ---------------------------------------------------------------------------------------------------------


def test_panel_terms_refuses_an_open_and_a_close_of_unequal_shape():
    with pytest.raises(ValueError):
        core.panel_terms(np.ones((3, 2)), np.ones((3, 3)))


def test_panel_terms_refuses_a_matrix_that_is_not_two_dimensional():
    with pytest.raises(ValueError):
        core.panel_terms(np.ones(3), np.ones(3))


def test_panel_terms_refuses_a_close_that_is_not_finite_where_the_coin_has_a_bar():
    with pytest.raises(ValueError):
        core.panel_terms(_arr([[10.0], [10.0]]), _arr([[10.0], [NAN]]))


@pytest.mark.parametrize("bad", [0.0, -1.0])
def test_panel_terms_refuses_an_open_at_or_below_zero_where_the_coin_has_a_bar(bad):
    with pytest.raises(ValueError):
        core.panel_terms(_arr([[10.0], [bad]]), _arr([[10.0], [10.0]]))


@pytest.mark.parametrize("bad", [0.0, -1.0])
def test_panel_terms_refuses_a_close_at_or_below_zero_where_the_coin_has_a_bar(bad):
    with pytest.raises(ValueError):
        core.panel_terms(_arr([[10.0], [10.0]]), _arr([[10.0], [bad]]))


def test_funding_rates_refuses_times_and_rates_of_unequal_length():
    with pytest.raises(ValueError):
        core.funding_rates(DAY0, 2, np.array([DAY0], dtype=np.int64), np.array([0.1, 0.2]))


def test_funding_rates_refuses_times_that_are_not_whole_milliseconds():
    with pytest.raises(ValueError):
        core.funding_rates(DAY0, 2, np.array([float(DAY0)]), np.array([0.1]))


def test_funding_rates_refuses_a_negative_number_of_days():
    with pytest.raises(ValueError):
        core.funding_rates(DAY0, -1, np.array([], dtype=np.int64), np.array([]))


@pytest.mark.parametrize("name", ["weight", "traded", "cost_of_side", "rate_open", "rate_intraday"])
def test_book_terms_refuses_a_matrix_of_unequal_shape(name):
    kwargs = _tranche_kwargs(_tranche_case())
    kwargs[name] = np.zeros((4, 2))
    with pytest.raises(ValueError):
        core.book_terms(**kwargs)


@pytest.mark.parametrize("bad", [NAN, INF, -INF])
def test_book_terms_refuses_a_weight_that_is_not_finite(bad):
    kwargs = _tranche_kwargs(_tranche_case())
    kwargs["weight"][3, 0] = bad
    with pytest.raises(ValueError):
        core.book_terms(**kwargs)


@pytest.mark.parametrize("bad", [NAN, INF, -INF])
def test_book_terms_refuses_a_traded_notional_that_is_not_finite(bad):
    kwargs = _tranche_kwargs(_tranche_case())
    kwargs["traded"][3, 0] = bad
    with pytest.raises(ValueError):
        core.book_terms(**kwargs)


def test_book_terms_refuses_a_negative_traded_notional():
    kwargs = _tranche_kwargs(_tranche_case())
    kwargs["traded"][3, 0] = -0.125
    with pytest.raises(ValueError) as caught:
        core.book_terms(**kwargs)
    assert "0.125" not in str(caught.value)


@pytest.mark.parametrize("delay", [2, -1])
def test_book_terms_refuses_a_delay_other_than_zero_or_one(delay):
    kwargs = _tranche_kwargs(_tranche_case())
    kwargs["delay"] = delay
    with pytest.raises(ValueError):
        core.book_terms(**kwargs)


@pytest.mark.parametrize(("delay", "start"), [(0, 0), (0, -1), (1, 1), (0, 5), (1, 5), (0, 9)])
def test_book_terms_refuses_a_start_below_one_plus_delay_or_at_or_beyond_the_number_of_days(delay, start):
    kwargs = _tranche_kwargs(_tranche_case(), delay=delay)
    kwargs["start"] = start
    with pytest.raises(ValueError):
        core.book_terms(**kwargs)


def test_book_terms_accepts_the_last_day_as_start():
    # T = 5, so start 4 is the last day and is allowed.
    terms = core.book_terms(**_tranche_kwargs(_tranche_case(), start=4))
    assert terms.gross[:4].tolist() == [0.0, 0.0, 0.0, 0.0]
    _close(terms.gross[4:], [-0.125])


@pytest.mark.parametrize("bad", [NAN, -0.5])
def test_book_terms_refuses_a_cost_of_side_that_is_read_and_is_not_finite_or_is_negative(bad):
    kwargs = _tranche_kwargs(_tranche_case())
    kwargs["cost_of_side"][1, 0] = bad  # read on day 2, where coin 0 trades 0.25
    with pytest.raises(ValueError) as caught:
        core.book_terms(**kwargs)
    assert "0.5" not in str(caught.value)
    assert "nan" not in str(caught.value).lower()


@pytest.mark.parametrize("bad", [NAN, -0.004])
def test_book_terms_refuses_an_exit_cost_not_finite_or_negative_where_only_the_exit_reads_it(bad):
    # With delay 1 the rebuild of day 3 reads the row 1 and the exit reads the row 2. Only row 2 is made bad.
    kwargs = _sale_kwargs(_sale_case(), delay=1)
    kwargs["cost_of_side"][2, 0] = bad
    with pytest.raises(ValueError):
        core.book_terms(**kwargs)


@pytest.mark.parametrize("name", ["rate_open", "rate_intraday"])
@pytest.mark.parametrize("bad", [NAN, INF])
def test_book_terms_refuses_a_funding_rate_that_is_not_finite_on_a_day_of_the_series(name, bad):
    kwargs = _tranche_kwargs(_tranche_case())
    kwargs[name][3, 1] = bad
    with pytest.raises(ValueError):
        core.book_terms(**kwargs)


def test_line_series_refuses_a_twin_of_another_shape():
    cell, twins = _line_inputs()
    other = _hand_terms([0.0, 0.0, 0.1, 0.1], [0.0] * 4, [0.0] * 4)
    with pytest.raises(ValueError):
        core.line_series(cell, [*twins, other], 2)


@pytest.mark.parametrize("start", [0, -1, 5, 8])
def test_line_series_refuses_a_start_below_one_or_at_or_beyond_the_number_of_days(start):
    cell, twins = _line_inputs()
    with pytest.raises(ValueError):
        core.line_series(cell, twins, start)


def test_sale_terms_refuses_an_open_of_another_shape():
    panel, open_, close, cell, twins = _sale_terms_inputs()
    with pytest.raises(ValueError):
        core.sale_terms(cell, twins, panel, open_[:-1], close, 2)


def test_sale_terms_refuses_a_close_of_another_shape():
    panel, open_, close, cell, twins = _sale_terms_inputs()
    with pytest.raises(ValueError):
        core.sale_terms(cell, twins, panel, open_, close[:, :3], 2)


def test_sale_terms_refuses_a_twin_book_of_another_shape():
    panel, open_, close, cell, twins = _sale_terms_inputs()
    other = core.BookTerms(
        gross=np.zeros(6),
        funding=np.zeros(6),
        cost=np.zeros(6),
        coin_funding=np.zeros((6, 4)),
        end_notional=np.zeros((6, 4)),
        exit_notional=np.zeros((6, 4)),
        counts=_zero_counts(),
    )
    with pytest.raises(ValueError):
        core.sale_terms(cell, [*twins, other], panel, open_, close, 2)


@pytest.mark.parametrize("start", [0, 7, 9])
def test_sale_terms_refuses_a_start_below_one_or_at_or_beyond_the_number_of_days(start):
    panel, open_, close, cell, twins = _sale_terms_inputs()
    with pytest.raises(ValueError):
        core.sale_terms(cell, twins, panel, open_, close, start)


def test_sale_terms_refuses_a_gap_return_that_is_not_finite():
    panel, open_, close, cell, twins = _sale_terms_inputs()
    broken = open_.copy()
    broken[6, 0] = NAN  # the first open after the hole of coin 0 is not finite
    with pytest.raises(ValueError):
        core.sale_terms(cell, twins, panel, broken, close, 2)


# ---------------------------------------------------------------------------------------------------------
# Group 11: the import test
# ---------------------------------------------------------------------------------------------------------

ALLOWED_IMPORTS = {"__future__", "collections.abc", "dataclasses", "math", "typing", "numpy"}


def test_the_source_of_the_core_imports_nothing_beyond_the_allowed_list():
    source = Path(core.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "a relative import"
            imported.add(node.module or "")
    assert imported, "the source imports nothing at all, the walk is broken"
    assert imported <= ALLOWED_IMPORTS, sorted(imported - ALLOWED_IMPORTS)
    # No dynamic import either.
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert "__import__" not in names
    assert "importlib" not in names


def test_the_source_of_the_core_is_ascii_and_holds_no_dash_or_semicolon_in_a_comment():
    source = Path(core.__file__).read_text(encoding="utf-8")
    assert source.isascii()
    for line in source.splitlines():
        assert len(line) <= 120, line
        assert "#" not in line or ";" not in line.split("#", 1)[1], line


def test_the_core_constants_are_those_of_the_brief():
    assert core.DAY_MS == 86_400_000
    assert core.HOUR_MS == 3_600_000
    assert core.TOLERANCE == 1e-9
