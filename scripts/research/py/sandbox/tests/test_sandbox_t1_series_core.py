"""Tests for `sandbox.checks.t1_series_core`, the second build of T1's daily series (build brief 46).

SANDBOX, exploration, no claim. Every array is built here by hand, and every expected figure is worked out in a comment
next to it. The common bars of most tests are five bars of 12 hours: they open at D0 00:00, D0 12:00, D1 00:00, D1 12:00
and D2 00:00, with D0 = 19,000 days. The opens are 100, 110, 121, 121 and 133.1 and the last close is 146.41, so the own
returns of the bars are 0.1, 0.1, 0.0, 0.1 and 0.1 (open to the next open, the last one open to close) and their mean
is m = 0.4 / 5 = 0.08. The cost of one side is 0.001. Nothing in this file draws a random number.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from sandbox.checks import t1_series_core as core

ATOL = 1e-12
DAY = core.DAY_MS
HOUR = core.HOUR_MS
HALF = 43_200_000
D0 = 19_000 * DAY
D1 = D0 + DAY
D2 = D0 + 2 * DAY
D3 = D0 + 3 * DAY
OPEN_TIMES = np.array([D0, D0 + HALF, D1, D1 + HALF, D2], dtype=np.int64)
OPENS = np.array([100.0, 110.0, 121.0, 121.0, 133.1])
CLOSES = np.array([110.0, 121.0, 121.0, 133.1, 146.41])
COST = 0.001
COUNT_KEYS = ["trades", "emptyTrades", "overlapBars", "entryPriceMismatch", "exitPriceMismatch"]
ALLOWED_IMPORTS = {"__future__", "collections.abc", "dataclasses", "math", "typing", "numpy"}

# A trade is (sign, entry time, exit time, entry price, exit price, intrabar, kind).
Trade = tuple[int, int, int, float, float, bool, str]


def kwargs_of(
    trades: list[Trade] | None = None,
    *,
    times: np.ndarray = OPEN_TIMES,
    opens: np.ndarray = OPENS,
    closes: np.ndarray = CLOSES,
    step: int = HALF,
    cost: float = COST,
    control: bool = False,
    funding: list[tuple[int, float]] | None = None,
) -> dict[str, Any]:
    trades = trades or []
    funding = funding or []
    return {
        "open_time": times.copy(),
        "opens": opens.copy(),
        "closes": closes.copy(),
        "step_ms": step,
        "sign": np.array([t[0] for t in trades], dtype=np.int64),
        "entry_time": np.array([t[1] for t in trades], dtype=np.int64),
        "exit_time": np.array([t[2] for t in trades], dtype=np.int64),
        "entry_price": np.array([t[3] for t in trades], dtype=np.float64),
        "exit_price": np.array([t[4] for t in trades], dtype=np.float64),
        "intrabar": np.array([t[5] for t in trades], dtype=bool),
        "kind": [t[6] for t in trades],
        "cost": cost,
        "control": control,
        "funding_time": np.array([f[0] for f in funding], dtype=np.int64),
        "funding_rate": np.array([f[1] for f in funding], dtype=np.float64),
    }


def build(trades: list[Trade] | None = None, **edits: Any) -> core.CoinSeries:
    return core.rebuild_coin(**kwargs_of(trades, **edits))


def assert_series(
    series: core.CoinSeries, days: list[int], net: list[float], free: list[float], held: list[int]
) -> None:
    assert series.days.dtype == np.int64 and series.days.tolist() == days
    assert series.held_days.dtype == np.int64 and series.held_days.tolist() == held
    assert series.net.dtype == np.float64 and series.net_free.dtype == np.float64
    np.testing.assert_allclose(series.net, net, rtol=0.0, atol=ATOL)
    np.testing.assert_allclose(series.net_free, free, rtol=0.0, atol=ATOL)


def assert_counts(series: core.CoinSeries, *counts: int) -> None:
    assert list(series.counts) == COUNT_KEYS
    assert list(series.counts.values()) == list(counts)
    assert all(type(value) is int for value in series.counts.values())


# The long trade of test 1: it enters at the open of bar 0 (D0 00:00) and exits at the open of bar 2 (D1 00:00).
LONG_ONE: Trade = (1, D0, D1, 100.0, 121.0, False, "time")


# 1. A long trade held over two bars


def test_a_long_trade_over_two_bars_earns_its_bars_less_its_two_costs_and_drifts_free_by_the_mean() -> None:
    series = build([LONG_ONE])

    # Not intrabar, so the last held bar is the bar before the exit bar: bars 0 and 1. pos = (1, 1, 0, 0, 0) and the
    # terms are 1 * 0.1 and 1 * 0.1 on bars 0 and 1. Costs: entry on bar 0 and exit on bar 2, 0.001 each.
    # D0 holds bars 0 and 1: net = 0.1 + 0.1 - 0.001 = 0.199 and net_free = 0.199 - 0.08 * (1 + 1) = 0.039.
    # D1 holds bars 2 and 3: terms 0 and 0, the exit cost 0.001 on bar 2, so net = -0.001 and net_free = -0.001.
    # D2 holds bar 4: nothing, so 0.0 and 0.0. Only D0 has a held bar.
    assert_series(series, [D0, D1, D2], [0.199, -0.001, 0.0], [0.039, -0.001, 0.0], [D0])
    assert_counts(series, 1, 0, 0, 0, 0)


# 2. A short trade with an exit inside a bar


def test_a_short_trade_with_an_intrabar_exit_earns_the_exit_price_on_its_exit_bar() -> None:
    trade: Trade = (-1, D1 + HALF, D2, 121.0, 126.445, True, "target")

    series = build([trade])

    # Entry on bar 3, exit on bar 4 and intrabar, so it holds bars 3 and 4 (the last held bar is the exit bar).
    # Bar 3: -1 * 0.1 = -0.1. Bar 4: the own return is replaced, -1 * (126.445 / 133.1 - 1) = -1 * (0.95 - 1) = +0.05
    # (126.445 = 133.1 * 0.95). Costs: entry on bar 3 (D1) and exit on bar 4 (D2), 0.001 each.
    # D0: nothing, 0.0. D1 holds bars 2 and 3: net = -0.1 - 0.001 = -0.101 and net_free = (-0.1 + 0.08) - 0.001 =
    # -0.021 (the term drifts free by -m * pos = +0.08). D2 holds bar 4: net = 0.05 - 0.001 = 0.049 and
    # net_free = (0.05 + 0.08) - 0.001 = 0.129.
    assert_series(series, [D0, D1, D2], [0.0, -0.101, 0.049], [0.0, -0.021, 0.129], [D1, D2])
    assert_counts(series, 1, 0, 0, 0, 0)


# 3. A trade marked open at the end


def test_a_trade_of_the_kind_end_pays_its_entry_only_in_a_cell_and_both_sides_on_a_baseline() -> None:
    trade: Trade = (1, D2, D2 + HALF, 133.1, 146.41, False, "end")

    cell = build([trade], control=False)
    baseline = build([trade], control=True)

    # The exit time is the last open plus the step (D2 12:00). It holds bar 4 and is marked at the last close, so its
    # term is 1 * (146.41 / 133.1 - 1) = 0.1.
    # In a cell: cost 0.001 on bar 4 once. D2: net = 0.1 - 0.001 = 0.099 and net_free = 0.099 - 0.08 = 0.019.
    # On a baseline: a second 0.001 on bar 4. D2: net = 0.1 - 0.002 = 0.098 and net_free = 0.098 - 0.08 = 0.018.
    assert_series(cell, [D0, D1, D2], [0.0, 0.0, 0.099], [0.0, 0.0, 0.019], [D2])
    assert_series(baseline, [D0, D1, D2], [0.0, 0.0, 0.098], [0.0, 0.0, 0.018], [D2])
    assert_counts(cell, 1, 0, 0, 0, 0)
    assert_counts(baseline, 1, 0, 0, 0, 0)


# 4. Funding


FUNDING_ROWS = [
    (D0, 0.0005),  # at the entry, not after it
    (D0 + 8 * HOUR, 0.0001),  # after the entry, before the exit
    (D1, 0.0002),  # at the exit
    (D1 + 20 * 60_000, 0.0003),  # 00:20 rounds down to D1 00:00
    (D1 + 30 * 60_000, 0.0004),  # 00:30 rounds up to D1 01:00, after the exit
    (D1 + HALF, 0.0009),  # after the exit
]


def test_funding_is_paid_after_the_entry_and_up_to_the_exit_with_times_rounded_to_the_hour_half_hours_up() -> None:
    series = build([LONG_ONE], funding=FUNDING_ROWS)

    # The long pays +1 * rate for each row whose rounded time lies in (D0 00:00, D1 00:00]. The row at D0 00:00 is at
    # the entry, so not paid. D0 08:00 is paid (0.0001, booked on D0). D1 00:00 is paid (0.0002) and D1 00:20 rounds
    # to D1 00:00 and is paid (0.0003), both booked on D1. D1 00:30 rounds up to D1 01:00 and D1 12:00 lies after the
    # exit, so neither is paid. D0: net = 0.199 - 0.0001 = 0.1989, net_free = 0.039 - 0.0001 = 0.0389.
    # D1: net = -0.001 - (0.0002 + 0.0003) = -0.0015 and the same for net_free. D2: 0.0.
    assert_series(series, [D0, D1, D2], [0.1989, -0.0015, 0.0], [0.0389, -0.0015, 0.0], [D0])


def test_funding_on_a_short_trade_of_the_same_times_is_charged_with_the_other_sign() -> None:
    short: Trade = (-1, D0, D1, 100.0, 121.0, False, "time")

    series = build([short], funding=FUNDING_ROWS)

    # The short holds bars 0 and 1 with pos -1, so its terms are -0.1 and -0.1, and it pays the same two costs of
    # 0.001 on bars 0 and 2. It is charged -1 * rate: -0.0001 on D0 and -(0.0002 + 0.0003) = -0.0005 on D1.
    # D0: net = -0.2 - 0.001 - (-0.0001) = -0.2009. net_free: each term drifts free by -m * pos = +0.08, so
    # (-0.1 + 0.08) * 2 = -0.04 and -0.04 - 0.001 + 0.0001 = -0.0409.
    # D1: net = 0 - 0.001 - (-0.0005) = -0.0005 and the same for net_free (pos is 0 on bars 2 and 3). D2: 0.0.
    assert_series(series, [D0, D1, D2], [-0.2009, -0.0005, 0.0], [-0.0409, -0.0005, 0.0], [D0])


def test_a_funding_row_that_no_trade_covers_is_never_read_for_its_rate() -> None:
    rows = [(D0 + 8 * HOUR, 0.0001), (D1 + HALF, float("nan")), (D0 - HOUR, float("inf"))]

    series = build([LONG_ONE], funding=rows)

    # Only D0 08:00 is covered. The row at D1 12:00 lies after the exit and the row before the entry lies before it,
    # so their rates (not finite) are not read and they add no day. The series is that of test 1 with 0.0001 off D0:
    # net = 0.199 - 0.0001 = 0.1989 and net_free = 0.039 - 0.0001 = 0.0389.
    assert_series(series, [D0, D1, D2], [0.1989, -0.001, 0.0], [0.0389, -0.001, 0.0], [D0])


# 5. A day with a charge and no bar


THREE_BARS = {
    "times": np.array([D0, D0 + HALF, D2], dtype=np.int64),
    "opens": np.array([100.0, 110.0, 121.0]),
    "closes": np.array([110.0, 121.0, 133.1]),
}
# Own returns: 110 / 100 - 1 = 0.1, 121 / 110 - 1 = 0.1 and 133.1 / 121 - 1 = 0.1, so m = 0.1.
END_FROM_D0: Trade = (1, D0, D2 + HALF, 100.0, 133.1, False, "end")


def test_a_funding_charge_on_a_day_without_a_bar_adds_that_day_and_books_the_negative_of_the_charge() -> None:
    series = build([END_FROM_D0], funding=[(D1 + 8 * HOUR, 0.0002)], **THREE_BARS)

    # The trade holds all three bars (kind end) and pays the entry cost on bar 0 only. D0 holds bars 0 and 1:
    # net = 0.1 + 0.1 - 0.001 = 0.199 and net_free = 0.199 - 0.1 * 2 = -0.001. D1 has no bar, only the charge
    # +1 * 0.0002 from the row at D1 08:00, so net = net_free = -0.0002. D2 holds bar 2: net = 0.1 and
    # net_free = 0.1 - 0.1 = 0.0. Held days: D0 and D2.
    assert_series(series, [D0, D1, D2], [0.199, -0.0002, 0.1], [-0.001, -0.0002, 0.0], [D0, D2])


def test_a_covered_row_with_a_charge_of_zero_adds_its_day_and_a_second_row_on_a_day_changes_nothing() -> None:
    zero = build([END_FROM_D0], funding=[(D1 + 16 * HOUR, 0.0)], **THREE_BARS)
    both = build([END_FROM_D0], funding=[(D1 + 8 * HOUR, 0.0002), (D1 + 16 * HOUR, 0.0)], **THREE_BARS)

    # The row at D1 16:00 is covered with a rate of 0.0, so a charge of 0.0: it still adds D1, with net = -0.0 = 0.0.
    assert_series(zero, [D0, D1, D2], [0.199, 0.0, 0.1], [-0.001, 0.0, 0.0], [D0, D2])
    # With both rows D1 is there once, charged 0.0002 + 0.0 = 0.0002 as in the first case.
    assert_series(both, [D0, D1, D2], [0.199, -0.0002, 0.1], [-0.001, -0.0002, 0.0], [D0, D2])


def test_funding_rows_with_no_trade_at_all_add_no_day() -> None:
    series = build([], funding=[(D1 + 8 * HOUR, 0.0002), (D1 + 16 * HOUR, 0.0)], **THREE_BARS)

    # No trade covers any row, so both rows are left out: the days are those of the bars, D0 and D2, and every figure
    # is 0.0 (no position, no cost).
    assert_series(series, [D0, D2], [0.0, 0.0], [0.0, 0.0], [])
    assert_counts(series, 0, 0, 0, 0, 0)


# 6. Two trades on one bar


def test_two_trades_on_one_bar_are_additive_and_counted_as_an_overlap() -> None:
    long_stop: Trade = (1, D0, D1, 100.0, 115.0, True, "stop")
    short_time: Trade = (-1, D1, D1 + HALF, 121.0, 121.0, False, "time")

    series = build([long_stop, short_time])

    # A holds bars 0, 1 and 2 (intrabar exit on bar 2, so the last held bar is the exit bar). B enters on bar 2 and
    # exits at the open of bar 3 (not intrabar), so it holds bar 2 only. Bar 2 is held by both: overlapBars = 1.
    # pos = (1, 1, 1 - 1, 0, 0) = (1, 1, 0, 0, 0). Terms: bars 0 and 1: 0.1 each. Bar 2: 0 * 0.0 = 0 plus the
    # correction of A, 1 * (115 / 121 - 1 - 0.0) = -6 / 121 = -0.04958677..., and B earns -1 * 0.0 = 0.
    # Costs: A enters on bar 0 and exits on bar 2, B enters on bar 2 and exits on bar 3, so 0.001 on bar 0, 0.002 on
    # bar 2 and 0.001 on bar 3.
    # D0 (bars 0, 1): net = 0.2 - 0.001 = 0.199 and net_free = 0.199 - 0.08 * 2 = 0.039.
    # D1 (bars 2, 3): net = -6 / 121 - (0.002 + 0.001) = -6 / 121 - 0.003 and net_free the same (pos is 0 there).
    # D2: 0.0. Held days: bars 0, 1 and 2 hold a trade, so D0 and D1.
    expected = -6.0 / 121.0 - 0.003
    assert_series(series, [D0, D1, D2], [0.199, expected, 0.0], [0.039, expected, 0.0], [D0, D1])
    assert_counts(series, 2, 0, 1, 0, 0)


def test_a_flip_at_the_open_of_one_bar_is_not_an_overlap_and_pays_two_costs_on_that_bar() -> None:
    first: Trade = (1, D0, D1, 100.0, 121.0, False, "signal")
    second: Trade = (-1, D1, D1 + HALF, 121.0, 121.0, False, "time")

    series = build([first, second])

    # A exits at the open of bar 2 (not intrabar), so it holds bars 0 and 1. B holds bar 2 only. No bar is held twice.
    # Costs: bar 0 once, bar 2 twice (A's exit and B's entry) and bar 3 once.
    # D0: net = 0.2 - 0.001 = 0.199 and net_free = 0.199 - 0.16 = 0.039.
    # D1: bar 2 earns -1 * 0.0 = 0 and bar 3 nothing, costs 0.002 + 0.001, so net = -0.003. For net_free bar 2 drifts
    # free by -m * pos = -0.08 * -1 = +0.08, so net_free = 0.08 - 0.003 = 0.077. D2: 0.0.
    assert_series(series, [D0, D1, D2], [0.199, -0.003, 0.0], [0.039, 0.077, 0.0], [D0, D1])
    assert_counts(series, 2, 0, 0, 0, 0)


# 7. An empty trade


def test_an_empty_trade_pays_its_costs_earns_nothing_and_is_not_charged_funding() -> None:
    trade: Trade = (1, D1, D1, 121.0, 121.0, False, "signal")

    series = build([trade], funding=[(D1, 0.001), (D1 + HALF, 0.001)])

    # The exit is on the entry bar and not intrabar, so the last held bar is bar 1, one before the entry bar 2: the
    # trade holds nothing. It pays 0.001 on bar 2 for its entry and 0.001 on bar 2 for its exit. No funding row lies in
    # (D1, D1], so both rows are left out. D1: net = net_free = -0.002. D0 and D2: 0.0. No held day.
    assert_series(series, [D0, D1, D2], [0.0, -0.002, 0.0], [0.0, -0.002, 0.0], [])
    assert_counts(series, 1, 1, 0, 0, 0)


# 8. The price counts


def test_an_entry_price_that_is_not_the_bar_open_is_counted_and_changes_nothing_in_the_series() -> None:
    plain = build([LONG_ONE])
    off: Trade = (1, D0, D1, 100.5, 121.0, False, "time")

    series = build([off])

    # |100.5 - 100| = 0.5 is above 1e-12 * 100, so one entry mismatch. The entry fills at the bar's open in any case.
    assert_counts(series, 1, 0, 0, 1, 0)
    np.testing.assert_array_equal(series.net, plain.net)
    np.testing.assert_array_equal(series.net_free, plain.net_free)


def test_an_exit_price_that_is_not_the_open_of_the_exit_bar_is_counted_but_an_intrabar_exit_never_is() -> None:
    plain = build([LONG_ONE])
    off: Trade = (1, D0, D1, 100.0, 120.0, False, "time")

    series = build([off])

    # The exit fills at the open of bar 2, 121. |120 - 121| = 1 is above 1e-12 * 121, so one exit mismatch.
    assert_counts(series, 1, 0, 0, 0, 1)
    np.testing.assert_array_equal(series.net, plain.net)

    # An intrabar exit at 126.445 is not at the open 133.1 of its bar, and it is not counted.
    intrabar: Trade = (-1, D1 + HALF, D2, 121.0, 126.445, True, "target")
    assert_counts(build([intrabar]), 1, 0, 0, 0, 0)

    # An exit of the kind end is compared with the last close 146.41: the price 146.41 fits, 146.0 does not.
    fits: Trade = (1, D2, D2 + HALF, 133.1, 146.41, False, "end")
    off_end: Trade = (1, D2, D2 + HALF, 133.1, 146.0, False, "end")
    assert_counts(build([fits]), 1, 0, 0, 0, 0)
    assert_counts(build([off_end]), 1, 0, 0, 0, 1)


# 9. One bar only


def test_one_bar_gives_the_close_over_the_open_and_a_drift_free_end_trade_loses_only_its_cost() -> None:
    day = DAY
    trade: Trade = (1, D0, D0 + day, 100.0, 105.0, False, "end")

    series = core.rebuild_coin(
        **kwargs_of(
            [trade],
            times=np.array([D0], dtype=np.int64),
            opens=np.array([100.0]),
            closes=np.array([105.0]),
            step=day,
        )
    )

    # n = 1: the own return is 105 / 100 - 1 = 0.05 and m is that same value. The trade of kind end holds the bar
    # and pays the entry cost only. net = 0.05 - 0.001 = 0.049 and net_free = 0.05 - 0.05 * 1 - 0.001 = -0.001.
    assert_series(series, [D0], [0.049], [-0.001], [D0])
    assert series.net_free[0] == pytest.approx(-COST, abs=ATOL)


# 10. Refusals

NAN = float("nan")
INF = float("inf")
BASE_FUNDING = [(D0 + 8 * HOUR, 0.0001)]


def refused(**edits: Any) -> dict[str, Any]:
    """The arguments of a valid call (test 1 with one covered funding row) with the given edits."""
    kwargs = kwargs_of([LONG_ONE], funding=BASE_FUNDING)
    kwargs.update(edits)
    return kwargs


REFUSALS = {
    "no bars": refused(open_time=np.empty(0, dtype=np.int64), opens=np.empty(0), closes=np.empty(0)),
    "opens shorter": refused(opens=OPENS[:4]),
    "closes longer": refused(closes=np.append(CLOSES, 1.0)),
    "bars in two dimensions": refused(opens=np.array([OPENS])),
    "trade arrays unequal": refused(exit_price=np.array([121.0, 122.0])),
    "sign longer": refused(sign=np.array([1, -1], dtype=np.int64)),
    "kind longer": refused(kind=["time", "time"]),
    "intrabar longer": refused(intrabar=np.array([False, False])),
    "funding unequal": refused(funding_rate=np.array([0.0001, 0.0002])),
    "open times repeat": refused(open_time=np.array([D0, D0 + HALF, D0 + HALF, D1 + HALF, D2], dtype=np.int64)),
    "open times descend": refused(open_time=OPEN_TIMES[::-1].copy()),
    "open not finite": refused(opens=np.array([100.0, 110.0, 121.0, NAN, 133.1])),
    "open zero": refused(opens=np.array([100.0, 110.0, 0.0, 121.0, 133.1])),
    "open negative": refused(opens=np.array([100.0, -110.0, 121.0, 121.0, 133.1])),
    "close infinite": refused(closes=np.array([110.0, 121.0, 121.0, 133.1, INF])),
    "close zero": refused(closes=np.array([110.0, 121.0, 0.0, 133.1, 146.41])),
    "step zero": refused(step_ms=0),
    "step negative": refused(step_ms=-HALF),
    "sign zero": refused(sign=np.array([0], dtype=np.int64)),
    "sign two": refused(sign=np.array([2], dtype=np.int64)),
    "kind unknown": refused(kind=["bogus"]),
    "entry is no open": refused(entry_time=np.array([D0 + 1], dtype=np.int64)),
    "entry after the last bar": refused(entry_time=np.array([D2 + HALF], dtype=np.int64)),
    "exit is no open": refused(exit_time=np.array([D1 + 1], dtype=np.int64)),
    "exit after the end": refused(exit_time=np.array([D2 + DAY], dtype=np.int64)),
    "end exit is the last open": refused(kind=["end"], exit_time=np.array([D2], dtype=np.int64)),
    "end exit is a later time": refused(kind=["end"], exit_time=np.array([D2 + HALF + 1], dtype=np.int64)),
    "entry price not finite": refused(entry_price=np.array([NAN])),
    "entry price zero": refused(entry_price=np.array([0.0])),
    "entry price negative": refused(entry_price=np.array([-100.0])),
    "exit price infinite": refused(exit_price=np.array([INF])),
    "exit price zero": refused(exit_price=np.array([0.0])),
    "cost not finite": refused(cost=NAN),
    "cost infinite": refused(cost=INF),
    "cost negative": refused(cost=-0.001),
    "covered funding rate not finite": refused(funding_rate=np.array([NAN])),
    "intrabar trade of the kind end": refused(
        kind=["end"], intrabar=np.array([True]), exit_time=np.array([D2 + HALF], dtype=np.int64)
    ),
    "exit before the entry": refused(
        entry_time=np.array([D1], dtype=np.int64), exit_time=np.array([D0], dtype=np.int64)
    ),
}


@pytest.mark.parametrize("kwargs", list(REFUSALS.values()), ids=list(REFUSALS))
def test_every_input_the_brief_refuses_raises_a_value_error_that_shows_no_value(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError) as caught:
        core.rebuild_coin(**kwargs)

    assert not any(character.isdigit() for character in str(caught.value))


def test_the_valid_call_the_refusals_start_from_is_accepted() -> None:
    series = core.rebuild_coin(**refused())

    # Test 1 with the row at D0 08:00 paid: D0 net = 0.199 - 0.0001 = 0.1989.
    assert_series(series, [D0, D1, D2], [0.1989, -0.001, 0.0], [0.0389, -0.001, 0.0], [D0])


# 11. rebuild_line


def test_a_line_is_the_mean_over_its_coins_on_the_union_of_their_days() -> None:
    one = build([LONG_ONE])
    other = core.rebuild_coin(
        **kwargs_of(
            [],
            times=np.array([D1, D3], dtype=np.int64),
            opens=np.array([50.0, 55.0]),
            closes=np.array([55.0, 60.0]),
        )
    )

    line = core.rebuild_line({"AAA": one, "BBB": other})

    # The second coin has bars on D1 and D3 and no trade, so its days are D1 and D3 with 0.0. The union is
    # D0, D1, D2, D3 and N = 2. values = (0.199 / 2, -0.001 / 2 + 0, 0 + 0, 0) = (0.0995, -0.0005, 0.0, 0.0) and
    # drift_free = (0.039 / 2, -0.001 / 2, 0, 0) = (0.0195, -0.0005, 0.0, 0.0). The first coin holds one day (D0).
    assert line.days.dtype == np.int64 and line.days.tolist() == [D0, D1, D2, D3]
    np.testing.assert_allclose(line.values, [0.0995, -0.0005, 0.0, 0.0], rtol=0.0, atol=ATOL)
    np.testing.assert_allclose(line.drift_free, [0.0195, -0.0005, 0.0, 0.0], rtol=0.0, atol=ATOL)
    assert line.held_coin_days == 1 and type(line.held_coin_days) is int
    assert list(line.counts) == COUNT_KEYS and list(line.counts.values()) == [1, 0, 0, 0, 0]


def test_the_number_of_coins_is_the_size_of_the_mapping_and_the_counts_are_summed() -> None:
    one = build([LONG_ONE])
    off = build([(1, D0, D1, 100.5, 121.0, False, "time")])

    line = core.rebuild_line({"AAA": one, "BBB": off, "CCC": one})

    # Three coins on the same days: values = (3 * 0.199 / 3, 3 * -0.001 / 3, 0) = (0.199, -0.001, 0.0). Held days: one
    # each, 3. Counts: trades 1 + 1 + 1 = 3, entry mismatch 0 + 1 + 0 = 1, the rest 0.
    np.testing.assert_allclose(line.values, [0.199, -0.001, 0.0], rtol=0.0, atol=ATOL)
    np.testing.assert_allclose(line.drift_free, [0.039, -0.001, 0.0], rtol=0.0, atol=ATOL)
    assert line.held_coin_days == 3
    assert list(line.counts.values()) == [3, 0, 0, 1, 0]


def test_a_line_of_no_coin_is_refused() -> None:
    with pytest.raises(ValueError):
        core.rebuild_line({})


# 12. The module is arithmetic on arrays and draws nothing


def test_the_module_imports_only_numpy_and_the_standard_library_and_calls_no_logarithm_or_exponential() -> None:
    source = Path(core.__file__).read_text(encoding="utf-8")
    imported: set[str] = set()
    called: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Call):
            func = node.func
            called.add(func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", ""))

    assert source.isascii()
    assert imported and imported <= ALLOWED_IMPORTS
    assert called & {"log", "log1p", "expm1", "exp", "log2", "log10", "default_rng"} == set()
    assert "random" not in imported
