"""Tests for `sandbox.checks.c2_twin_cost`, the twin cost of the book cells of a closed run (build brief 47, draft 2).

SANDBOX, exploration, no claim. Two kinds of test. The arithmetic (`dense`, `cost_had_it_paid`, `below_bound`,
`exact_mismatch`, `cell_terms`, `quantiles`, `summarise`, `line_counts`) runs on fixed arrays written out here, with
the expected values as literals and the arithmetic in a comment. The loader and the command run on the synthetic X1
run of `test_sandbox_scan_x1.py`, whose fixtures are imported. No test draws a random number and none uses a seed.
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import stat
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import test_sandbox_scan_x1 as sx
from test_sandbox_a3_implied_count import FORBIDDEN_NAMES, names_used
from test_sandbox_scan_x1 import cut_registry, planted_run, root

from r4 import stats as r4_stats
from sandbox import book, scan, synth, x1_cells
from sandbox.checks import c2_twin_cost as c2

# The fixtures of the cut X1 run, imported by name so that pytest finds them here (`root` is a fresh copy of the run's
# output root for each test). Naming them once keeps the imports used.
X1_RUN_FIXTURES = (cut_registry, planted_run, root)

DAY_MS = 86_400_000
BASE = 19_000 * DAY_MS
STUDY = sx.STUDY
LOGGED = sx.LOGGED
IDS = (sx.ID_UP, sx.ID_DOWN)
ANNUAL = math.sqrt(365)
REPORT_KEYS = [
    "mark",
    "what",
    "study",
    "runId",
    "skippedCells",
    "cells",
    "twinBooks",
    "checks",
    "all",
    "positiveNet",
    "notes",
]
CHECK_KEYS = [
    "ownCostMaxAbsDiff",
    "ownTradedBelowBound",
    "twinTradedBelowBound",
    "ownTradedExactMismatch",
    "twinTradedExactMismatch",
    "cellsInScanRecord",
    "observedSharpeMaxAbsDiff",
]
SUMMARY_KEYS = [
    "cells",
    "ownCostADayBp",
    "twinCostADayBp",
    "twinOverOwnCost",
    "twinOverOwnTraded",
    "sharpeStoredAnnual",
    "sharpeBothPayAnnual",
    "sharpeNeitherPaysAnnual",
    "shiftBothPayAnnual",
    "shiftNeitherPaysAnnual",
]
LINE_KEYS = [
    "line",
    "cellsRead",
    "cellsWithoutStoredFigure",
    "probabilityMaxAbsDiff",
    "stored",
    "bothPay",
    "neitherPays",
]
NOTE_4 = (
    "The counts at the line are the deflated Sharpe arithmetic on a changed series at the stored trial count. A cell "
    "is counted only when the mean of its stored net, after its own costs, is above zero, in every view. They decide "
    "nothing: the closed verdicts stand."
)
DRAWING_CALLS = {"default_rng", "RandomState", "seed", "SeedSequence", "Generator"}


def _days(count: int, first: int = 0) -> np.ndarray:
    return BASE + (first + np.arange(count, dtype=np.int64)) * DAY_MS


def _rows(entries: list[tuple[int, str, float, float]]) -> dict[str, np.ndarray]:
    """Stored rows of one book from (day index, symbol, weight, traded), with a cost column of zeros."""
    return {
        "day": np.array([BASE + entry[0] * DAY_MS for entry in entries], dtype=np.int64),
        "symbol": np.array([entry[1] for entry in entries], dtype=object),
        "weight": np.array([entry[2] for entry in entries], dtype=np.float64),
        "traded": np.array([entry[3] for entry in entries], dtype=np.float64),
        "cost": np.zeros(len(entries), dtype=np.float64),
    }


# 1. and 2. dense


def test_dense_places_rows_on_the_grid_and_leaves_the_rest_zero() -> None:
    panel_days = _days(3)
    columns = {
        "day": np.array([BASE, BASE + 2 * DAY_MS], dtype=np.int64),
        "symbol": np.array(["BBB", "AAA"], dtype=object),
        "weight": np.array([0.5, -0.25]),
        "traded": np.array([0.5, 0.125]),
    }

    out = c2.dense(panel_days, ("AAA", "BBB"), columns, ("weight", "traded"))

    # Row 1: day 0, coin BBB (column 1). Row 2: day 2, coin AAA (column 0).
    assert list(out) == ["weight", "traded"]
    assert np.array_equal(out["weight"], np.array([[0.0, 0.5], [0.0, 0.0], [-0.25, 0.0]]))
    assert np.array_equal(out["traded"], np.array([[0.0, 0.5], [0.0, 0.0], [0.125, 0.0]]))
    assert out["weight"].shape == (3, 2)


def test_dense_refuses_a_day_off_the_grid_a_day_outside_the_panel_an_unknown_coin_and_a_repeated_pair() -> None:
    panel_days = _days(3)

    def columns(days: list[int], symbols: list[str]) -> dict[str, np.ndarray]:
        return {
            "day": np.array(days, dtype=np.int64),
            "symbol": np.array(symbols, dtype=object),
            "weight": np.ones(len(days)),
        }

    off_grid = columns([BASE + DAY_MS // 2], ["AAA"])
    after = columns([BASE + 3 * DAY_MS], ["AAA"])
    before = columns([BASE - DAY_MS], ["AAA"])
    unknown = columns([BASE], ["CCC"])
    repeated = columns([BASE + DAY_MS, BASE + DAY_MS], ["BBB", "BBB"])

    for bad in (off_grid, after, before):
        with pytest.raises(scan.ScanError, match="a stored row names a day outside the panel"):
            c2.dense(panel_days, ("AAA", "BBB"), bad, ("weight",))
    with pytest.raises(scan.ScanError, match="a stored row names a coin outside the panel"):
        c2.dense(panel_days, ("AAA", "BBB"), unknown, ("weight",))
    with pytest.raises(scan.ScanError, match="a coin and day appear twice in a stored book"):
        c2.dense(panel_days, ("AAA", "BBB"), repeated, ("weight",))


# 3. and 4. cost_had_it_paid


def test_cost_had_it_paid_pays_nothing_on_day_0_and_the_rate_of_the_day_before_after_it() -> None:
    traded = np.array([[0.5, 0.25], [0.2, 0.0], [0.0, 0.4]])
    cost_of_side = np.array([[0.001, 0.002], [0.003, 0.004], [0.5, 0.6]])

    out = c2.cost_had_it_paid(traded, cost_of_side)

    # Day 0: 0 whatever was traded. Day 1: 0.2 * 0.001 (coin 0, rate of day 0) = 0.0002, coin 1 traded nothing.
    # Day 2: 0.4 * 0.004 (coin 1, rate of day 1) = 0.0016, the rates of day 2 are never used.
    assert out.shape == (3,)
    assert out == pytest.approx([0.0, 0.0002, 0.0016], abs=1e-15, rel=0)


def test_cost_had_it_paid_ignores_a_non_finite_rate_where_nothing_traded_and_refuses_one_where_a_book_traded() -> None:
    traded = np.array([[0.5, 0.25], [0.2, 0.0], [0.0, 0.4]])
    quiet = np.array([[0.001, np.nan], [0.003, 0.004], [0.5, 0.6]])
    loud = np.array([[0.001, 0.002], [0.003, np.inf], [0.5, 0.6]])

    # Coin 1 trades nothing on day 1, so the NaN rate of day 0 for coin 1 is never read.
    assert c2.cost_had_it_paid(traded, quiet) == pytest.approx([0.0, 0.0002, 0.0016], abs=1e-15, rel=0)
    # Coin 1 trades 0.4 on day 2 at the rate of day 1, which is infinite.
    with pytest.raises(scan.ScanError, match="the cost of a side is not finite where a book traded"):
        c2.cost_had_it_paid(traded, loud)


# 5. below_bound


def test_below_bound_counts_a_weight_move_that_no_trade_explains() -> None:
    growth = np.full((4, 1), 1.1)

    grows = c2.below_bound(
        np.array([[1.0], [1.1], [1.21], [1.331]]),
        np.zeros((4, 1)),
        growth,
    )
    # A trade booked on the day: 0.5 comes in on day 1, then grows by 1.1 (0.5 * 1.1 = 0.55).
    booked = c2.below_bound(
        np.array([[0.0], [0.5], [0.55]]),
        np.array([[0.0], [0.5], [0.0]]),
        growth[:3],
    )
    # An exit booked the day before: 0.55 grows to 0.605 at the close of day 1 and is traded away, weight 0 on day 2.
    exited = c2.below_bound(
        np.array([[0.5], [0.55], [0.0]]),
        np.array([[0.0], [0.605], [0.0]]),
        growth[:3],
    )
    # A weight that moves from 0.5 to 0.7 with no notional traded on that day or the day before, then stays.
    unexplained = c2.below_bound(
        np.array([[0.5], [0.7], [0.7]]),
        np.zeros((3, 1)),
        np.ones((3, 1)),
    )

    assert grows == 0
    assert booked == 0
    assert exited == 0
    assert unexplained == 1


def test_exact_mismatch_counts_a_traded_notional_that_differs_from_the_weight_change_by_the_three_cases() -> None:
    ones = np.ones((3, 1))
    flat = np.array([[0.5], [0.5], [0.5]])
    none = np.zeros((3, 1), bool)
    # Day 1 trades 0.3 while the weight stays at 0.5: the change is 0, the traded notional is too large by 0.3.
    too_large = np.array([[0.0], [0.3], [0.0]])
    quiet = np.zeros((3, 1))
    # Day 2 (the last row of the panel) trades 0.3 while the weight stays at 0.5.
    large_on_last = np.array([[0.0], [0.0], [0.3]])
    bar_on_day_1 = np.array([[False], [True], [False]])
    bar_on_day_0 = np.array([[True], [False], [False]])
    bar_on_day_2 = np.array([[False], [False], [True]])
    # Growth of 1.1 on day 0: 0.5 becomes 0.55 on day 1, so the unexplained change is |0.55 - 0.55| = 0.
    grown = c2.exact_mismatch(
        np.array([[0.5], [0.55], [0.55]]), quiet, np.array([[1.1], [1.0], [1.0]]), none, ends_panel=True
    )
    # The same book with 0.1 traded on day 1: |0.1 - 0| = 0.1 is more than the tolerance.
    traded_for_nothing = c2.exact_mismatch(
        np.array([[0.5], [0.55], [0.55]]),
        np.array([[0.0], [0.1], [0.0]]),
        np.array([[1.1], [1.0], [1.0]]),
        none,
        ends_panel=True,
    )

    # No exit: day 1 differs by 0.3 (one pair), day 2 trades 0 against a change of 0.
    assert c2.exact_mismatch(flat, too_large, ones, none, ends_panel=True) == 1
    # The bound cannot see it: 0.3 traded is above the zero change.
    assert c2.below_bound(flat, too_large, ones) == 0
    # Case 2, an exit on day 1 (not the last row): day 1 is left out. Case 1 on day 2 (last_bar on day 1): 0 traded.
    assert c2.exact_mismatch(flat, too_large, ones, bar_on_day_1, ends_panel=True) == 0
    # Case 1, last_bar on day 0: the coin has no bar on day 1, so the 0.3 traded on it is a mismatch. With nothing
    # traded the same pair is clear, and day 2 passes the identity (0 against |0.5 - 0.5| = 0).
    assert c2.exact_mismatch(flat, too_large, ones, bar_on_day_0, ends_panel=True) == 1
    assert c2.exact_mismatch(flat, quiet, ones, bar_on_day_0, ends_panel=True) == 0
    # The last row: last_bar on day 2 is no exit when the slice ends the panel, so the identity applies there (0.3
    # against 0 is one mismatch), and it is an exit that is left out when the slice does not end the panel.
    assert c2.exact_mismatch(flat, large_on_last, ones, bar_on_day_2, ends_panel=True) == 1
    assert c2.exact_mismatch(flat, large_on_last, ones, bar_on_day_2, ends_panel=False) == 0
    assert grown == 0
    assert traded_for_nothing == 1


# 6. cell_terms on a hand case

# Four panel days, two coins. The series is the last three days (indices 1 to 3), so the books are stored from day 0.
SYMBOLS = ("AAA", "BBB")
PANEL_DAYS = _days(4)
SERIES_DAYS = _days(3, 1)
COST_OF_SIDE = np.array([[0.001, 0.002], [0.0015, 0.0025], [0.002, 0.003], [0.0025, 0.0035]])
GROWTH = np.ones((4, 2))
LAST_BAR = np.zeros((4, 2), dtype=bool)
OWN = _rows(
    [
        (0, "AAA", 0.5, 0.5),
        (0, "BBB", -0.5, 0.5),
        (1, "AAA", 0.6, 0.1),
        (1, "BBB", -0.5, 0.0),
        (2, "AAA", 0.3, 0.3),
        (2, "BBB", -0.25, 0.25),
        (3, "AAA", 0.3, 0.0),
        (3, "BBB", -0.05, 0.2),
    ]
)
TWIN_A = _rows(
    [
        (0, "AAA", 0.4, 0.4),
        (0, "BBB", -0.4, 0.4),
        (1, "AAA", 0.4, 0.0),
        (1, "BBB", -0.4, 0.0),
        (2, "AAA", 0.2, 0.2),
        (2, "BBB", -0.4, 0.0),
        (3, "AAA", 0.2, 0.0),
        (3, "BBB", -0.4, 0.0),
    ]
)
TWIN_B = _rows(
    [
        (0, "AAA", 0.5, 0.5),
        (0, "BBB", -0.5, 0.5),
        (1, "AAA", 0.5, 0.0),
        (1, "BBB", -0.5, 0.0),
        (2, "AAA", 0.5, 0.0),
        (2, "BBB", -0.3, 0.2),
        (3, "AAA", 0.45, 0.05),
        (3, "BBB", -0.3, 0.0),
    ]
)
# The cell's own cost on days 1 to 3, the rate of the day before the fill:
#   day 1: 0.1 * 0.001 (AAA, rate of day 0)                              = 0.0001
#   day 2: 0.3 * 0.0015 (AAA) + 0.25 * 0.0025 (BBB, rates of day 1)      = 0.00045 + 0.000625 = 0.001075
#   day 3: 0.2 * 0.003 (BBB, rate of day 2)                              = 0.0006
OWN_COST = [0.0001, 0.001075, 0.0006]
# The twins' cost, by day 1 to 3:
#   twin A: day 2: 0.2 * 0.0015 (AAA)                                    -> [0, 0.0003, 0]
#   twin B: day 2: 0.2 * 0.0025 (BBB), day 3: 0.05 * 0.002 (AAA)         -> [0, 0.0005, 0.0001]
# The mean of the two: [0, 0.0004, 0.00005].
TWIN_COST = [0.0, 0.0004, 0.00005]
TESTED = [0.004, -0.002, 0.003]


def _daily(net: list[float]) -> dict[str, np.ndarray]:
    return {
        "day": SERIES_DAYS.copy(),
        "cost": np.array(OWN_COST),
        "net": np.array(net),
        "testedNet": np.array(TESTED),
    }


def _terms_of_hand_case(net: list[float]) -> c2.CellTerms:
    return c2.cell_terms(
        SERIES_DAYS, PANEL_DAYS, SYMBOLS, COST_OF_SIDE, GROWTH, LAST_BAR, _daily(net), OWN, [TWIN_A, TWIN_B]
    )


def test_cell_terms_on_a_hand_case_gives_the_cost_the_cell_paid_the_twin_cost_and_the_three_sharpes() -> None:
    out = _terms_of_hand_case([0.002, -0.001, 0.003])

    assert out.days == 3 and out.twins == 2
    assert out.own_cost_diff == pytest.approx(0.0, abs=1e-15)
    assert out.own_cost == pytest.approx(OWN_COST, abs=1e-15, rel=0)
    assert out.twin_cost == pytest.approx(TWIN_COST, abs=1e-15, rel=0)
    # Traded, mean over days 1 to 3 of the sum over coins: the cell (0.1 + 0.55 + 0.2) / 3, twin A 0.2 / 3, twin B
    # (0.2 + 0.05) / 3, and the mean of the twins (0.2 / 3 + 0.25 / 3) / 2 = 0.075.
    assert out.own_traded == pytest.approx(0.85 / 3, abs=1e-15)
    assert out.twin_traded == pytest.approx(0.075, abs=1e-15)
    # Every weight move is explained by a trade booked that day or the day before.
    assert out.own_below_bound == 0 and out.twin_below_bound == 0
    # With growth 1 the weight change of each coin-day equals its traded notional, for the cell and for both twins
    # (day 1 to 3: cell AAA 0.1, 0.3, 0 and BBB 0, 0.25, 0.2 against the weights 0.5, 0.6, 0.3, 0.3 and -0.5, -0.5,
    # -0.25, -0.05, and likewise for the twins).
    assert out.own_exact_mismatch == 0 and out.twin_exact_mismatch == 0
    # The series: the stored tested series, plus the twin cost, plus the cell's own cost.
    assert out.tested == pytest.approx(TESTED, abs=1e-15, rel=0)
    assert out.sharpe_stored == pytest.approx(r4_stats.per_period_sharpe([0.004, -0.002, 0.003]), abs=1e-12)
    # 0.004 + 0, -0.002 + 0.0004, 0.003 + 0.00005
    assert out.sharpe_both == pytest.approx(r4_stats.per_period_sharpe([0.004, -0.0016, 0.00305]), abs=1e-12)
    # 0.004 + 0.0001, -0.002 + 0.001075, 0.003 + 0.0006
    assert out.sharpe_neither == pytest.approx(r4_stats.per_period_sharpe([0.0041, -0.000925, 0.0036]), abs=1e-12)
    # The mean net is 0.004 / 3 above 0, so the cell has a positive net. A negative mean net gives False.
    assert out.positive_net is True
    assert _terms_of_hand_case([-0.002, -0.001, 0.001]).positive_net is False


def test_cell_terms_refuses_a_twin_with_a_cost_other_days_and_an_empty_list_of_twins() -> None:
    paying = {**TWIN_B, "cost": np.full(len(TWIN_B["day"]), 0.01)}
    other_days = {**_daily([0.002, -0.001, 0.003]), "day": SERIES_DAYS + DAY_MS}
    good = _daily([0.002, -0.001, 0.003])

    with pytest.raises(scan.ScanError, match="the cost column of a twin book is not zero"):
        c2.cell_terms(SERIES_DAYS, PANEL_DAYS, SYMBOLS, COST_OF_SIDE, GROWTH, LAST_BAR, good, OWN, [TWIN_A, paying])
    with pytest.raises(scan.ScanError, match="hold other days"):
        c2.cell_terms(
            SERIES_DAYS, PANEL_DAYS, SYMBOLS, COST_OF_SIDE, GROWTH, LAST_BAR, other_days, OWN, [TWIN_A, TWIN_B]
        )
    with pytest.raises(scan.ScanError, match="a cell with twin books has none"):
        c2.cell_terms(SERIES_DAYS, PANEL_DAYS, SYMBOLS, COST_OF_SIDE, GROWTH, LAST_BAR, good, OWN, [])


# 8. quantiles


def test_quantiles_of_an_empty_list_is_none_and_of_one_to_five_the_five_points() -> None:
    assert c2.quantiles([]) is None
    # Linear interpolation at position p * (n - 1) = 4 p of the sorted values 1 to 5, whose value at position i is
    # i + 1: p = 0.1 gives position 0.4 and 1.4, 0.25 gives position 1 and 2, 0.5 gives 3, 0.75 gives position 3 and
    # 4, 0.9 gives position 3.6 and 4.6. No minimum and no maximum is among the keys.
    points = c2.quantiles([1, 2, 3, 4, 5])
    assert list(points or {}) == ["q10", "q25", "median", "q75", "q90"] == list(c2.QUANTILE_KEYS)
    assert points == pytest.approx({"q10": 1.4, "q25": 2.0, "median": 3.0, "q75": 4.0, "q90": 4.6})
    assert all(type(value) is float for value in c2.quantiles([1, 2, 3, 4, 5]).values())  # type: ignore[union-attr]


# 9. summarise


def _terms(
    *,
    own_cost: Any,
    twin_cost: Any,
    own_traded: float = 0.5,
    twin_traded: float = 1.0,
    stored: float = 0.0,
    both: float = 0.0,
    neither: float = 0.0,
    positive: bool = True,
    tested: Any = None,
) -> c2.CellTerms:
    return c2.CellTerms(
        days=len(own_cost),
        positive_net=positive,
        own_cost=np.asarray(own_cost, dtype=np.float64),
        twin_cost=np.asarray(twin_cost, dtype=np.float64),
        own_cost_diff=0.0,
        own_traded=own_traded,
        twin_traded=twin_traded,
        own_below_bound=0,
        twin_below_bound=0,
        own_exact_mismatch=0,
        twin_exact_mismatch=0,
        twins=3,
        sharpe_stored=stored,
        sharpe_both=both,
        sharpe_neither=neither,
        tested=np.zeros(len(own_cost)) if tested is None else np.asarray(tested, dtype=np.float64),
    )


def _twelve_cells() -> list[c2.CellTerms]:
    """Cell i (0 to 11) has an own cost of i basis points a day and, for i from 1, a twin cost of 2 i basis points, own
    traded 0.5 and twin traded 1.0, a stored Sharpe of 0.01 i, both-pay 0.01 more and neither-pays 0.01 less. Cell 0 is
    free: no own cost, no own traded, a twin cost of 10 basis points and twin traded 0.2."""
    cells = []
    for i in range(12):
        free = i == 0
        cells.append(
            _terms(
                own_cost=[i * 1e-4, i * 1e-4],
                twin_cost=[1e-3, 1e-3] if free else [2 * i * 1e-4, 2 * i * 1e-4],
                own_traded=0.0 if free else 0.5,
                twin_traded=0.2 if free else 1.0,
                stored=0.01 * i,
                both=0.01 * i + 0.01,
                neither=0.01 * i - 0.01,
            )
        )
    return cells


def test_summarise_leaves_a_cell_with_zero_own_cost_out_of_the_ratio_and_keeps_it_elsewhere() -> None:
    cells = _twelve_cells()

    out = c2.summarise(cells)

    assert list(out) == SUMMARY_KEYS and out["cells"] == 12
    # 12 values a_0 < ... < a_11: the point p is read at position p * 11, so q10 at 1.1, q25 at 2.75, the median at 5.5,
    # q75 at 8.25 and q90 at 9.9, interpolated linearly between the two values around it.
    # Own cost a day in basis points: i * 1e-4 * 1e4 = i, so the value at position x is x: 1.1, 2.75, 5.5, 8.25, 9.9.
    assert out["ownCostADayBp"] == pytest.approx({"q10": 1.1, "q25": 2.75, "median": 5.5, "q75": 8.25, "q90": 9.9})
    # Twin: 2 i for i from 1 and 10 for cell 0, sorted 2, 4, 6, 8, 10, 10, 12, 14, 16, 18, 20, 22 (values at positions 0
    # to 11). Position 1.1: 4 + 0.1 * 2 = 4.2. Position 2.75: 6 + 0.75 * 2 = 7.5. Position 5.5: 10 + 0.5 * 2 = 11.0.
    # Position 8.25: 16 + 0.25 * 2 = 16.5. Position 9.9: 18 + 0.9 * 2 = 19.8.
    assert out["twinCostADayBp"] == pytest.approx({"q10": 4.2, "q25": 7.5, "median": 11.0, "q75": 16.5, "q90": 19.8})
    assert not {"min", "max"} & set(out["ownCostADayBp"])
    # The free cell has no own cost and no own traded: its ratios are left out, the other 11 are all 2 (twin 2 i over
    # own i, and 1.0 over 0.5), so 11 values are enough for a summary.
    assert out["twinOverOwnCost"] == pytest.approx(dict.fromkeys(c2.QUANTILE_KEYS, 2.0))
    assert out["twinOverOwnTraded"] == pytest.approx(dict.fromkeys(c2.QUANTILE_KEYS, 2.0))
    # Sharpe figures keep all 12 cells, annual factor sqrt(365). Stored: 0.01 i, so the value at position x is 0.01 x:
    # q10 at 1.1 is 0.011 and q90 at 9.9 is 0.099. Both pay: 0.01 i + 0.01, so q10 is 0.021. Neither pays:
    # 0.01 i - 0.01, so q90 is 0.089.
    assert out["sharpeStoredAnnual"]["q10"] == pytest.approx(0.011 * ANNUAL)
    assert out["sharpeStoredAnnual"]["q90"] == pytest.approx(0.099 * ANNUAL)
    assert out["sharpeBothPayAnnual"]["q10"] == pytest.approx(0.021 * ANNUAL)
    assert out["sharpeNeitherPaysAnnual"]["q90"] == pytest.approx(0.089 * ANNUAL)
    # Shifts: (0.01 i + 0.01) - 0.01 i is 0.01 and (0.01 i - 0.01) - 0.01 i is -0.01 for every cell.
    assert out["shiftBothPayAnnual"] == pytest.approx(dict.fromkeys(c2.QUANTILE_KEYS, 0.01 * ANNUAL))
    assert out["shiftNeitherPaysAnnual"] == pytest.approx(dict.fromkeys(c2.QUANTILE_KEYS, -0.01 * ANNUAL))


def test_summarise_writes_none_for_a_list_of_fewer_than_eleven_values_and_the_cells_all_the_same() -> None:
    cells = _twelve_cells()

    # Eleven cells (1 to 11) give eleven values everywhere: a summary of each. Eleven cells (0 to 10) give eleven
    # values everywhere but the two ratios, whose list leaves out the free cell 0 (10 own-cost ratios) and cell 0's
    # own traded of 0 (10 traded ratios): those two are None, the rest are written.
    eleven = c2.summarise(cells[1:])
    assert eleven["cells"] == 11 and all(eleven[key] is not None for key in SUMMARY_KEYS[1:])
    with_free = c2.summarise(cells[:11])
    assert with_free["cells"] == 11
    assert with_free["twinOverOwnCost"] is None and with_free["twinOverOwnTraded"] is None
    assert all(with_free[key] is not None for key in SUMMARY_KEYS[1:] if not key.startswith("twinOverOwn"))
    # Ten cells: every summary is None and the number of cells is still written. So are one cell and none.
    ten = c2.summarise(cells[1:11])
    assert ten["cells"] == 10 and all(ten[key] is None for key in SUMMARY_KEYS[1:])
    assert list(ten) == SUMMARY_KEYS
    alone = c2.summarise([cells[0]])
    assert alone["cells"] == 1 and all(alone[key] is None for key in SUMMARY_KEYS[1:])
    empty = c2.summarise([])
    assert empty["cells"] == 0 and all(empty[key] is None for key in SUMMARY_KEYS[1:])


# 10. line_counts

WAVE = 0.002 * np.sin(1.7 * np.arange(400))


def _line_cell(level: float, twin: float, own: float, positive: bool) -> c2.CellTerms:
    return _terms(
        own_cost=np.full(400, own),
        twin_cost=np.full(400, twin),
        positive=positive,
        tested=level + WAVE,
    )


def _figure_of(series: np.ndarray, trials: int) -> dict[str, float]:
    sharpe = r4_stats.per_period_sharpe(series)
    lam = r4_stats.long_run_variance_factor(series)
    _, probability = r4_stats.deflated_sharpe(
        observed_sharpe=sharpe,
        num_trials=trials,
        variance_of_trial_sharpes=lam / (len(series) - 1),
        n_observations=len(series),
        skewness=r4_stats.sample_skewness(series),
        kurtosis=r4_stats.sample_kurtosis(series),
        lam=lam,
    )
    return {"observedSharpe": sharpe, "probability": probability, "numTrials": float(trials)}


def test_line_counts_counts_the_positive_net_cells_that_reach_the_line_under_each_series() -> None:
    cells = {
        # Far above the line under all three series.
        "a": _line_cell(0.01, 0.0001, 0.0001, True),
        # Far below the line stored, far above once the twins pay (-0.01 + 0.02).
        "b": _line_cell(-0.01, 0.02, 0.0, True),
        # Far below the line stored, far above once neither side pays (-0.01 + 0.02).
        "c": _line_cell(-0.01, 0.0, 0.02, True),
        # Far above the line, but a negative net: no count includes it.
        "d": _line_cell(0.01, 0.0001, 0.0001, False),
        # Far above the line with a positive net, but the scan record holds no figure of it.
        "e": _line_cell(0.01, 0.0001, 0.0001, True),
    }
    figures = {name: _figure_of(cells[name].tested, 100) for name in ("a", "b", "c", "d")}

    out = c2.line_counts(cells, figures)

    assert list(out) == LINE_KEYS
    assert out["line"] == 0.95 == c2.LINE
    assert out["cellsRead"] == 4
    # Cell "e" has no entry in the figures: it is counted apart and read nowhere else.
    assert out["cellsWithoutStoredFigure"] == 1
    assert out["probabilityMaxAbsDiff"] is not None and out["probabilityMaxAbsDiff"] <= 1e-12
    assert figures["a"]["probability"] >= 0.95 > figures["c"]["probability"]
    # stored: a. bothPay: a and b. neitherPays: a and c.
    assert (out["stored"], out["bothPay"], out["neitherPays"]) == (1, 2, 2)
    assert c2.line_counts(cells, {}) == {
        "line": 0.95,
        "cellsRead": 0,
        "cellsWithoutStoredFigure": 5,
        "probabilityMaxAbsDiff": None,
        "stored": 0,
        "bothPay": 0,
        "neitherPays": 0,
    }


# The scan record and the report on hand figures


def test_stored_figures_keeps_the_entries_that_hold_the_three_numbers_and_leaves_the_others_out(tmp_path: Path) -> None:
    def entry(name: str, **figure: Any) -> dict[str, Any]:
        return {"recordId": name, "items": {"2": {"figure": figure}}}

    record = {
        "study": "s",
        "runId": "r",
        "cells": [
            entry("a", observedSharpe=0.1, probability=0.5, numTrials=10),
            entry("b", observedSharpe=True, probability=0.5, numTrials=10),
            entry("c", observedSharpe=0.1, probability=None, numTrials=10),
            entry("d", observedSharpe=0.1, probability=0.5),
            {"recordId": "e", "items": {}},
        ],
    }
    path = tmp_path / "scan.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    bare = tmp_path / "bare.json"
    bare.write_text(json.dumps({"study": "s", "runId": "r"}), encoding="utf-8")

    assert c2.stored_figures(path) == {"a": {"observedSharpe": 0.1, "probability": 0.5, "numTrials": 10.0}}
    assert c2.stored_figures(bare) == {}


def test_build_report_with_no_cell_has_the_keys_in_order_and_empty_checks() -> None:
    skipped = dict.fromkeys(c2.SKIP_REASONS, 0)

    report = c2.build_report("some_study", "some-run", {}, skipped, {}, False)

    assert list(report) == REPORT_KEYS
    assert list(report["skippedCells"]) == list(c2.SKIP_REASONS)
    assert report["cells"] == 0 and report["twinBooks"] == 0
    assert report["checks"] == {
        "ownCostMaxAbsDiff": 0.0,
        "ownTradedBelowBound": 0,
        "twinTradedBelowBound": 0,
        "ownTradedExactMismatch": 0,
        "twinTradedExactMismatch": 0,
        "cellsInScanRecord": 0,
        "observedSharpeMaxAbsDiff": None,
    }
    assert list(report["checks"]) == CHECK_KEYS
    assert report["all"] == c2.summarise([]) == report["positiveNet"]
    assert len(report["notes"]) == 4 and report["notes"] == list(c2.NOTES)
    assert report["notes"][1].endswith(
        "on every coin-day except the day of a missing-bar exit that is not on the last day of the panel."
    )
    assert report["notes"][3] == (
        "A summary over fewer than 11 cells is not written (None). A point whose position p(n - 1) is a whole number "
        "(for 11 values q10, the median and q90) is still one unnamed cell's figure, and no cell is named."
    )


# On the planted X1 run


@pytest.fixture(scope="module")
def prep() -> x1_cells.Prepared:
    return x1_cells.prepare(sx.planted_universe())


def _run_id(out_root: Path) -> str:
    return sx._run_dir(out_root).name


def _daily_of(out_root: Path, record_id: str) -> dict[str, np.ndarray]:
    table = pq.read_table(sx._run_dir(out_root) / "daily.parquet", columns=["cell", "net", "testedNet"])
    keep = np.array([name == record_id for name in table.column("cell").to_pylist()])
    return {name: np.asarray(table.column(name).to_numpy(), dtype=np.float64)[keep] for name in ("net", "testedNet")}


def _scan_record(out_root: Path) -> dict[str, Any]:
    """A scan record as the scan writes it, with item 2 computed here from the run's own stored `testedNet`."""
    cells = []
    for record_id in IDS:
        item, _ = scan.item_2(_daily_of(out_root, record_id)["testedNet"], 5_759, 4_535)
        cells.append({"recordId": record_id, "items": {"2": item.as_json()}})
    return {"study": STUDY, "runId": _run_id(out_root), "cells": cells}


def _command(
    out_root: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    record: dict[str, Any] | None = None,
    report: Path | None = None,
    flags: tuple[str, ...] = (),
) -> tuple[int, str, str, Path]:
    payload = _scan_record(out_root) if record is None else record
    scan_json = tmp_path / "scan.json"
    scan_json.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    target = report if report is not None else tmp_path / "twin.json"
    code = c2.main(["--out-root", str(out_root), "--scan-json", str(scan_json), "--report", str(target), *flags])
    captured = capsys.readouterr()
    return code, captured.out, captured.err, target


def test_the_command_writes_a_report_with_mode_600_and_prints_the_path_and_one_line(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err, report = _command(root, tmp_path, capsys)

    assert code == 0 and err == ""
    assert out == f"{report}\ntwin cost written\n"
    assert stat.S_IMODE(report.stat().st_mode) == 0o600
    text = report.read_text(encoding="utf-8")
    payload = json.loads(text)
    assert text.startswith('{\n  "mark": "SANDBOX, exploration, no claim"') and text.endswith("}\n")
    assert list(payload) == REPORT_KEYS
    assert payload["study"] == STUDY and payload["runId"] == _run_id(root)
    assert payload["cells"] == 2
    assert payload["twinBooks"] == sum(len(book.stale_lags(cell)) for cell in (sx.CELL_UP, sx.CELL_DOWN))
    assert payload["skippedCells"] == dict.fromkeys(c2.SKIP_REASONS, 0)
    assert list(payload["skippedCells"]) == list(c2.SKIP_REASONS)
    # Two cells are fewer than the floor of 11, so no entry has a summary, and the number of cells is still written.
    assert list(payload["all"]) == SUMMARY_KEYS and payload["all"]["cells"] == 2
    assert all(payload["all"][key] is None for key in SUMMARY_KEYS[1:])
    assert list(payload["positiveNet"]) == SUMMARY_KEYS
    assert all(payload["positiveNet"][key] is None for key in SUMMARY_KEYS[1:])
    assert sorted(path.name for path in tmp_path.iterdir()) == ["out", "scan.json", "twin.json"]


def test_the_checks_of_the_report_hold_on_the_planted_run(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, _, report = _command(root, tmp_path, capsys)

    checks = json.loads(report.read_text(encoding="utf-8"))["checks"]
    assert code == 0 and list(checks) == CHECK_KEYS
    assert checks["ownCostMaxAbsDiff"] <= 1e-12
    assert checks["ownTradedBelowBound"] == 0 and checks["twinTradedBelowBound"] == 0
    assert checks["ownTradedExactMismatch"] == 0 and checks["twinTradedExactMismatch"] == 0
    assert checks["cellsInScanRecord"] == 2
    assert checks["observedSharpeMaxAbsDiff"] is not None and checks["observedSharpeMaxAbsDiff"] <= 1e-12


def test_the_twin_cost_and_traded_notional_equal_what_the_engine_gives_a_twin_that_pays_the_cost(
    root: Path, prep: x1_cells.Prepared
) -> None:
    market, run_dir, series_of, cells, judged = c2.load_run(root, STUDY, _run_id(root))
    terms, skipped = c2.collect(market, run_dir, series_of, cells, judged, STUDY)
    stored = c2.Stored(run_dir)
    panel = prep.panel
    growth = 1.0 + np.where(np.isfinite(prep.R), prep.R, 0.0)

    assert sorted(terms) == sorted(IDS) and skipped == dict.fromkeys(c2.SKIP_REASONS, 0)
    for cell in (sx.CELL_UP, sx.CELL_DOWN):
        record_id = book.cell_id(cell)
        term = terms[record_id]
        start = len(panel.days) - term.days
        # `book.twin_books` with the cost of the study in place of the zero cost.
        score = prep.score(cell.signal, cell.L, cell.S)
        lags = book.stale_lags(cell)
        candidates = np.isfinite(book.restrict(score, lags))
        names = stored.twin_names(record_id)
        assert names == tuple(f"twin-{lag}" for lag in lags)
        built = []
        for lag in lags:
            one = book.run_book(
                panel,
                prep.R,
                prep.last_bar,
                np.where(candidates, book.lagged(score, lag), np.nan),
                prep.rank,
                prep.cost50,
                prep.rate_open,
                prep.rate_intraday,
                H=cell.H,
                U=cell.U,
                weights=cell.weights,
                delay=0,
            )
            built.append(book.mirror(one) if cell.direction == "rev" else one)

        expected = np.mean([one.cost[start:] for one in built], axis=0)
        assert np.any(expected > 0)
        np.testing.assert_allclose(term.twin_cost, expected, rtol=0, atol=1e-12)
        assert term.twins == len(lags)
        for name, one in zip(names, built, strict=True):
            traded = c2.dense(panel.days, panel.symbols, stored.book(record_id, name), ("traded",))["traded"]
            np.testing.assert_allclose(traded[start - 1 :], one.traded[start - 1 :], rtol=0, atol=1e-12)

        # The exact check holds on the engine's own books, the cell's and each twin's, on the slice the command uses
        # (from the day before the series on).
        low = max(start - 1, 0)
        own_built, twins_built = book.twin_books(
            panel,
            prep.R,
            prep.last_bar,
            score,
            prep.rank,
            prep.cost50,
            prep.rate_open,
            prep.rate_intraday,
            cell=cell,
        )
        assert len(twins_built) == len(lags)
        for engine_book in (own_built, *twins_built):
            assert (
                c2.exact_mismatch(
                    engine_book.W[low:],
                    engine_book.traded[low:],
                    growth[low:],
                    prep.last_bar[low:],
                    ends_panel=True,
                )
                == 0
            )


# A hand-made panel of 14 coins over 300 days from 2023-01-01 (day number 19,358), with no random number. Coin j has a
# daily log return of 0.002 (j - 6) + 0.01 sin(0.9 t + 1.3 j) from day t, open = the close of the day before, except
# that three coins are made extreme so that the `ret` score of L = 1 puts them in the first and last quintile of the
# book whenever they have a bar: the delisted coin (drift +0.06, the top), the late coin (+0.04, the second) and the
# gapped coin (-0.06, the bottom). The others reach at most 0.014 + 0.01 and at least -0.012 - 0.01, so no other coin
# is above 0.024 or below -0.022. Bars: the delisted coin has its last bar on day 199 (2023-07-19), the late coin its
# first on day 90 (2023-04-01, so it is ranked from 2023-05-01), the gapped coin has no bar on day 125 (2023-05-06).
HOLEY_DAYS = 300
HOLEY_COINS = 14
HOLEY_FIRST_DAY = 19_358
HOLEY_DELISTED, HOLEY_LAST_BAR = 3, 199
HOLEY_LATE, HOLEY_LISTED = 10, 90
HOLEY_GAPPED, HOLEY_GAP = 7, 125


def _holey_panel() -> book.Panel:
    shape = (HOLEY_DAYS, HOLEY_COINS)
    t = np.arange(HOLEY_DAYS, dtype=np.float64)[:, None]
    j = np.arange(HOLEY_COINS, dtype=np.float64)[None, :]
    drift = np.broadcast_to(0.002 * (j - 6.0), shape).copy()
    drift[:, HOLEY_DELISTED] = 0.06
    drift[:, HOLEY_LATE] = 0.04
    drift[:, HOLEY_GAPPED] = -0.06
    close = np.exp(np.cumsum(drift + 0.01 * np.sin(0.9 * t + 1.3 * j), axis=0))
    opens = np.vstack([np.ones((1, HOLEY_COINS)), close[:-1]])
    has = np.ones(shape, dtype=bool)
    has[HOLEY_LAST_BAR + 1 :, HOLEY_DELISTED] = False
    has[:HOLEY_LISTED, HOLEY_LATE] = False
    has[HOLEY_GAP, HOLEY_GAPPED] = False
    quote = np.tile(1000.0 * (1.0 + np.arange(HOLEY_COINS)), (HOLEY_DAYS, 1))

    def present(values: np.ndarray) -> np.ndarray:
        return np.where(has, values, np.nan)

    return book.Panel(
        days=(HOLEY_FIRST_DAY + np.arange(HOLEY_DAYS, dtype=np.int64)) * DAY_MS,
        symbols=synth.symbol_names(HOLEY_COINS),
        open=present(opens),
        high=present(np.maximum(opens, close) * 1.001),
        low=present(np.minimum(opens, close) * 0.999),
        close=present(close),
        volume=present(quote / close),
        quote_volume=present(quote),
    )


def test_the_exact_count_is_zero_on_engine_books_with_tranches_a_delisting_a_late_listing_and_a_gap() -> None:
    panel = _holey_panel()
    prep = x1_cells.prepare_panel(panel, {})
    cell = book.Cell("ret", 1, 0, "mom", 7, 30, "q5", 0)
    own, twins = book.twin_books(
        panel,
        prep.R,
        prep.last_bar,
        prep.score(cell.signal, cell.L, cell.S),
        prep.rank,
        prep.cost50,
        prep.rate_open,
        prep.rate_intraday,
        cell=cell,
    )
    growth = 1.0 + np.where(np.isfinite(prep.R), prep.R, 0.0)
    # The slice the command uses: from the day before the series starts, to the last row of the panel.
    low = max(book.build_series(own, twins).start - 1, 0)
    last_bar = prep.last_bar[low:]
    rows = len(panel.days) - low

    # More than one tranche (H = 7), three twin books, and a book that trades and pays a cost.
    assert cell.H == 7 and len(twins) == 3 and own.cost[low:].sum() > 0 and own.traded[low:].sum() > 0
    # The late coin has no bar before its day and is held after it. The delisted coin has its last bar on day 199, is
    # held on it (a long, weight above 0) and has no weight and nothing traded on day 200. The gapped coin is the same
    # on day 124 and day 125 (a short, weight below 0).
    assert not np.isfinite(panel.open[:HOLEY_LISTED, HOLEY_LATE]).any() and (own.W[:, HOLEY_LATE] != 0.0).any()
    assert own.W[HOLEY_LAST_BAR, HOLEY_DELISTED] > 0.0
    assert own.W[HOLEY_LAST_BAR + 1, HOLEY_DELISTED] == 0.0 and own.traded[HOLEY_LAST_BAR + 1, HOLEY_DELISTED] == 0.0
    assert own.W[HOLEY_GAP - 1, HOLEY_GAPPED] < 0.0
    assert own.W[HOLEY_GAP, HOLEY_GAPPED] == 0.0 and own.traded[HOLEY_GAP, HOLEY_GAPPED] == 0.0
    # Of the coin-days of the slice with `last_bar` that are not on the last row of the panel, the coins are exactly the
    # delisted one and the gapped one, and a later coin-day of each is in the slice (the rows after the day).
    marked = [(int(d), int(c)) for d, c in np.argwhere(last_bar) if d < rows - 1]
    assert {c for _, c in marked} == {HOLEY_DELISTED, HOLEY_GAPPED}
    assert (HOLEY_LAST_BAR - low, HOLEY_DELISTED) in marked and (HOLEY_GAP - 1 - low, HOLEY_GAPPED) in marked
    assert all(d + 1 < rows for d, _ in marked)

    for one in (own, *twins):
        # The engine booked a missing-bar exit inside the slice, which the identity alone cannot explain.
        assert one.exits[low:].sum() > 0
        args = (one.W[low:], one.traded[low:], growth[low:])
        assert c2.exact_mismatch(*args, last_bar, ends_panel=True) == 0
        # With no exit marked the same books do not satisfy the identity, so the exclusion is needed.
        assert c2.exact_mismatch(*args, np.zeros_like(last_bar), ends_panel=True) > 0


def test_with_line_counts_the_report_holds_the_counts_and_the_fourth_note_and_without_it_neither(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record = _scan_record(root)
    plain_code, _, _, plain = _command(root, tmp_path, capsys, record=record)
    other = tmp_path / "with-counts.json"
    code, out, err, with_counts = _command(
        root, tmp_path, capsys, record=record, report=other, flags=("--line-counts",)
    )

    assert plain_code == 0 and code == 0 and err == "" and out == f"{other}\ntwin cost written\n"
    without = json.loads(plain.read_text(encoding="utf-8"))
    payload = json.loads(with_counts.read_text(encoding="utf-8"))
    assert "lineCounts" not in without and len(without["notes"]) == 4 and NOTE_4 not in without["notes"]
    assert list(payload) == [*REPORT_KEYS[:-1], "lineCounts", "notes"]
    counts = payload["lineCounts"]
    assert list(counts) == LINE_KEYS
    assert counts["line"] == 0.95 and counts["cellsRead"] == 2
    assert counts["probabilityMaxAbsDiff"] is not None and counts["probabilityMaxAbsDiff"] <= 1e-12
    assert payload["notes"][4] == NOTE_4 and payload["notes"][:4] == without["notes"]
    # The stored count: the cells of the record with a positive mean net and a stored probability at the line or above.
    expected = 0
    for cell in record["cells"]:
        probability = cell["items"]["2"]["figure"]["probability"]
        positive = float(np.mean(_daily_of(root, cell["recordId"])["net"])) > 0
        expected += int(positive and probability is not None and probability >= scan.DEFLATED_MIN)
    assert counts["stored"] == expected
    assert all(isinstance(counts[key], int) for key in ("stored", "bothPay", "neitherPays"))


def test_the_report_text_holds_no_record_id_no_forbidden_word_and_only_ascii(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, _, report = _command(root, tmp_path, capsys, flags=("--line-counts",))

    text = report.read_text(encoding="utf-8")
    assert code == 0
    assert not any(record_id in text for record_id in IDS)
    assert not any(word in text.lower() for word in scan.FORBIDDEN_WORDS)
    assert text.isascii()


def test_a_twin_row_with_a_cost_makes_the_command_refuse_and_write_no_report(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record = _scan_record(root)
    twin = f"twin-{book.stale_lags(sx.CELL_UP)[0]}"

    def change(table: pa.Table) -> pa.Table:
        values = table.column("cost").to_numpy().copy()
        values[len(values) // 2] += 0.01
        return sx._set_column(table, "cost", values)

    _rewrite_group(root, sx.ID_UP, twin, change)

    code, out, err, report = _command(root, tmp_path, capsys, record=record)

    # The study's own rebuild refuses first, through `_check_cost_column`, so the command's own check of the cost
    # column of a twin is not reached through `main` in this case.
    assert code == 2 and out == ""
    assert err.startswith("twin cost refused: ") and err.count("\n") == 1
    assert "the cost column of a twin book" in err
    # The study's own message, not the command's ("is not zero"): this pins which check fired.
    assert "must be zero" in err
    assert "does not match its hash" not in err
    assert not report.exists()


def _rewrite_group(root: Path, record_id: str, name: str, change: Any) -> None:
    """Rewrite one (cell, book) group of `weights.parquet` with `change(table)` and keep the artifact hash of the file
    in the result file of the run in step with the new bytes, so that the run still verifies."""
    run_dir = sx._run_dir(root)
    path = run_dir / "weights.parquet"
    group = sx._group_of(path, record_id, name)

    sx._rewrite(path, lambda g, table: change(table) if g == group else table)
    result_path = run_dir / scan.RESULT_FILE
    result = json.loads(result_path.read_text(encoding="utf-8"))
    (entry,) = [one for one in result["artifacts"] if one["path"] == "weights.parquet"]
    entry["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    entry["bytes"] = path.stat().st_size
    result_path.write_text(json.dumps(result), encoding="utf-8")


def test_a_twin_with_a_doubled_traded_notional_is_seen_by_the_exact_count_and_not_by_the_bound(root: Path) -> None:
    market, run_dir, series_of, cells, judged = c2.load_run(root, STUDY, _run_id(root))
    twin = f"twin-{book.stale_lags(sx.CELL_UP)[0]}"
    panel, last_bar = market.prepared.panel, market.prepared.last_bar
    before, _ = c2.collect(market, run_dir, series_of, cells, judged, STUDY)
    assert before[sx.ID_UP].twin_exact_mismatch == 0
    start = len(panel.days) - before[sx.ID_UP].days
    rows = c2.Stored(run_dir).book(sx.ID_UP, twin)
    grid = c2.dense(panel.days, panel.symbols, rows, ("traded",))["traded"]
    # A coin-day of the twin that the command checks (from the day `start` on), that traded a clear amount, with no
    # missing-bar exit on it or on the day before. `clear[i]` is the pair of day i + 1.
    clear = (grid[1:] > 1e-6) & ~last_bar[1:] & ~last_bar[:-1]
    clear[: max(start - 1, 0)] = False
    assert clear.any()
    pick_day, pick_coin = (int(value) for value in np.argwhere(clear)[0])
    target_day = int(panel.days[pick_day + 1])
    target_symbol = str(panel.symbols[pick_coin])

    def change(table: pa.Table) -> pa.Table:
        hit = (np.asarray(table.column("day").to_numpy()) == target_day) & (
            np.asarray(table.column("symbol").to_numpy(zero_copy_only=False), dtype=object) == target_symbol
        )
        assert int(hit.sum()) == 1
        values = table.column("traded").to_numpy().copy()
        values[hit] *= 2.0
        return sx._set_column(table, "traded", values)

    _rewrite_group(root, sx.ID_UP, twin, change)
    market, run_dir, series_of, cells, judged = c2.load_run(root, STUDY, _run_id(root))

    after, _ = c2.collect(market, run_dir, series_of, cells, judged, STUDY)

    # The doubled notional is above the weight change, which the bound (a lower bound on the notional) cannot see.
    assert after[sx.ID_UP].twin_exact_mismatch >= 1
    assert after[sx.ID_UP].twin_below_bound == 0
    assert after[sx.ID_UP].own_exact_mismatch == 0


def test_a_cell_whose_twin_books_are_not_the_ones_its_study_expects_is_refused(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record = _scan_record(root)
    lags = book.stale_lags(sx.CELL_UP)
    twin = f"twin-{lags[0]}"
    assert c2.Stored(sx._run_dir(root)).twin_names(sx.ID_UP) == tuple(f"twin-{lag}" for lag in lags) and len(lags) > 1

    def other_name(table: pa.Table) -> pa.Table:
        return sx._set_column(table, "book", np.full(len(table), "twin-9999", dtype=object))

    # One twin group of the cell is stored under `twin-9999`, a whole-number lag that the study does not expect. The
    # artifact hash is kept in step, so the run still verifies and loads: the study's reader does not check the weights
    # groups against the expected books on load. The command's own check runs before `series_of`, so it is the one that
    # refuses.
    _rewrite_group(root, sx.ID_UP, twin, other_name)
    names = c2.Stored(sx._run_dir(root)).twin_names(sx.ID_UP)
    assert "twin-9999" in names and twin not in names

    code, out, err, report = _command(root, tmp_path, capsys, record=record)

    assert code == 2 and out == ""
    assert err == "twin cost refused: the twin books of a cell are not the ones its study expects\n"
    assert not report.exists()


def test_the_expected_twin_names_are_the_lags_of_the_cell_and_a_study_without_a_list_is_refused() -> None:
    expected = c2.expected_twin_names(STUDY)

    assert expected(sx.ID_UP) == tuple(f"twin-{lag}" for lag in book.stale_lags(sx.CELL_UP))
    with pytest.raises(scan.ScanError, match="is not a line of its study"):
        expected("no-such-line")
    # `m1_atlas` has no reader, `t1_time_series` has one but no entry in `STUDY_MODULES`: both are refused the same way.
    for study in ("m1_atlas", "t1_time_series"):
        with pytest.raises(scan.ScanError, match="the study has no list of expected books"):
            c2.expected_twin_names(study)


def _refused(code: int, out: str, err: str) -> None:
    assert code == 2 and out == ""
    assert err.startswith("twin cost refused: ") and err.count("\n") == 1 and err.endswith("\n")


def test_a_scan_record_without_a_run_id_a_report_inside_the_output_root_and_an_existing_report_are_refused(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err, report = _command(root, tmp_path, capsys, record={"study": STUDY, "cells": []})
    _refused(code, out, err)
    assert not report.exists()

    code, out, err, inside = _command(root, tmp_path, capsys, report=root / "twin.json")
    _refused(code, out, err)
    assert not inside.exists()

    existing = tmp_path / "existing.json"
    existing.write_text("kept\n", encoding="utf-8")
    code, out, err, _ = _command(root, tmp_path, capsys, report=existing)
    _refused(code, out, err)
    assert existing.read_text(encoding="utf-8") == "kept\n"


def test_an_error_that_is_not_a_refusal_prints_the_type_of_the_error_and_nothing_of_its_message(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("0.123")

    monkeypatch.setattr(c2, "collect", explode)

    code, out, err, report = _command(root, tmp_path, capsys)

    assert code == 2 and out == ""
    assert err == "twin cost failed: ValueError\n"
    assert "0.123" not in out + err and "Traceback" not in out + err
    assert not report.exists()


def test_a_cell_without_twin_groups_is_counted_apart_and_its_series_is_not_built(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = c2.Stored.twin_names

    def twin_names(self: c2.Stored, record_id: str) -> tuple[str, ...]:
        return () if record_id == sx.ID_DOWN else real(self, record_id)

    monkeypatch.setattr(c2.Stored, "twin_names", twin_names)
    market, run_dir, series_of, cells, judged = c2.load_run(root, STUDY, _run_id(root))
    built: list[str] = []

    def spy(record_id: str, timeframe: str) -> Any:
        built.append(record_id)
        return series_of(record_id, timeframe)

    terms, skipped = c2.collect(market, run_dir, spy, cells, judged, STUDY)

    assert built == [sx.ID_UP] and list(terms) == [sx.ID_UP]
    assert skipped == {**dict.fromkeys(c2.SKIP_REASONS, 0), "no twin books": 1}
    assert list(skipped) == list(c2.SKIP_REASONS)


# The source of the command


def test_the_source_of_the_command_uses_no_name_of_the_scan_that_judges_and_draws_no_random_number() -> None:
    source = Path(c2.__file__).read_text(encoding="utf-8")

    assert names_used(source) & FORBIDDEN_NAMES == set()
    assert names_used(source) & DRAWING_CALLS == set()
    called = {
        getattr(node.func, "attr", getattr(node.func, "id", ""))
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
    }
    assert called & DRAWING_CALLS == set()
    assert source.isascii()


def test_the_line_of_the_command_is_the_line_of_the_scan() -> None:
    assert c2.LINE == scan.DEFLATED_MIN
