"""Tests for `sandbox.checks.t1_series_rebuild`, the command that sets a second build of T1's daily series beside the
scan's own (build brief 46).

SANDBOX, exploration, no claim. Two kinds of test. The arithmetic (`compare`, `summarise`, `stored_figures`,
`build_report`, `rebuild` on hand-made tables) runs on values built here by hand, and every expected figure is worked
out in a comment next to it. The loader, the central comparison and the command run on the cut T1 run of
`test_sandbox_scan_t1.py`, whose fixtures are imported. Nothing in this file draws a random number.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import json
import math
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest
import test_sandbox_scan_t1 as st1
from test_sandbox_scan_t1 import cut_registry, planted_run, root

from r4 import stats
from sandbox import scan
from sandbox.checks import a3_implied_count as a3
from sandbox.checks import t1_series_core as core
from sandbox.checks import t1_series_rebuild as rb
from sandbox.studies import t1_time_series

# The fixtures of the cut T1 run, imported by name so that pytest finds them here (`root` is a fresh copy of the run's
# output root for each test). Naming them once keeps the imports used.
T1_RUN_FIXTURES = (cut_registry, planted_run, root)

STUDY = st1.STUDY
DAY = core.DAY_MS
HOUR = core.HOUR_MS
D0 = 19_000 * DAY
D1 = D0 + DAY
D2 = D0 + 2 * DAY
SKIPPED_KEYS = ["no figure", "timeframe not loaded"]
GROUP_KEYS = ["all", "cell", "delayArm", "baseline"]
COMPARE_KEYS = [
    "days",
    "daysRebuilt",
    "daysEqual",
    "maxAbsDiffValues",
    "maxAbsDiffFree",
    "meanDiffValues",
    "meanDiffFree",
    "sharpeDiffAnnual",
    "heldCoinDaysDiff",
    "trades",
    "emptyTrades",
    "overlapBars",
    "entryPriceMismatch",
    "exitPriceMismatch",
]
ROW_KEYS = ["line", "timeframe", "kind", *COMPARE_KEYS, "storedMeanDiff", "storedSharpeDiffAnnual"]
SUMMARY_KEYS = [
    "lines",
    "daysUnequal",
    "heldCoinDaysUnequal",
    "maxAbsDiffValues",
    "maxAbsDiffFree",
    "valuesAbove1e12",
    "valuesAbove1e9",
    "freeAbove1e12",
    "freeAbove1e9",
    "maxAbsMeanDiffValues",
    "maxAbsMeanDiffFree",
    "maxAbsSharpeDiffAnnual",
    "trades",
    "emptyTrades",
    "overlapBars",
    "entryPriceMismatch",
    "exitPriceMismatch",
    "storedCompared",
    "maxAbsStoredMeanDiff",
    "maxAbsStoredSharpeDiffAnnual",
]
REPORT_KEYS = ["mark", "what", "study", "runId", "skippedLines", "lines", "sizes", "notes", "summary", "rows"]
COUNT_KEYS = ["trades", "emptyTrades", "overlapBars", "entryPriceMismatch", "exitPriceMismatch"]
TRADE_COLUMNS = ["symbol", "sign", "entryTime", "exitTime", "entryPrice", "exitPrice", "intrabar", "exitKind"]
NOTES = [
    "differences are the second build less the scan's own build of the same line, and counts are those of the "
    "second build",
    "the second build was written from its brief alone: positions from a difference array over times, returns from "
    "the bars alone, no stored index and no stored entry price",
    "not independent: the stored trades (entries and exits are not recomputed), the loaders of the bars, the funding "
    "and the costs, and the brief's author, who has read the scan's builder",
    "storedMeanDiff and storedSharpeDiffAnnual tie the scan's build of today to the figures of the stored scan record",
    "a check of a closed run: it cannot revive, re-score or nominate a cell",
]
# The names of the K13 test file that no code of a reading may refer to. Part 3 of the brief makes the command call
# `per_period_sharpe` (the annual Sharpe difference), so that one name is the single expected hit.
FORBIDDEN_NAMES = frozenset(
    {
        "item_1",
        "item_2",
        "item_3",
        "item_4",
        "item_5",
        "item_6",
        "item_7",
        "item_2_module",
        "_judge_cell",
        "evaluate_run",
        "run_scan",
        "ordered_qualifying",
        "combine",
        "per_period_sharpe",
        "probabilistic_sharpe",
        "deflated_sharpe",
        "expected_max_sharpe",
    }
)
# The fourteen columns of the trades file that brief 46 forbids the command to name.
BRIEF_FORBIDDEN = frozenset(
    {
        "entryIdx",
        "exitIdx",
        "signalIdx",
        "exitSignalIdx",
        "gross",
        "net",
        "fundingPaid",
        "covered",
        "atIntervalChange",
        "unit",
        "stopLevel",
        "targetLevel",
        "markedOpen",
        "year",
    }
)


def hand_reference(days: list[int], values: list[float], free: list[float], held: int = 1) -> dict[str, Any]:
    return {
        "timeframe": "1d",
        "kind": "cell",
        "control": False,
        "days": np.array(days, dtype=np.int64),
        "values": np.array(values, dtype=np.float64),
        "drift_free": np.array(free, dtype=np.float64),
        "heldCoinDays": held,
    }


def hand_line(
    days: list[int],
    values: list[float],
    free: list[float],
    held: int = 1,
    counts: tuple[int, int, int, int, int] = (1, 0, 0, 0, 0),
) -> core.LineSeries:
    return core.LineSeries(
        days=np.array(days, dtype=np.int64),
        values=np.array(values, dtype=np.float64),
        drift_free=np.array(free, dtype=np.float64),
        held_coin_days=held,
        counts=dict(zip(COUNT_KEYS, counts, strict=True)),
    )


# 1. compare


def test_two_equal_series_give_equal_days_and_every_difference_zero_in_the_order_of_the_brief() -> None:
    reference = hand_reference([D0, D1], [0.02, 0.04], [0.01, 0.03])
    rebuilt = hand_line([D0, D1], [0.02, 0.04], [0.01, 0.03], counts=(7, 1, 2, 3, 4))

    result = rb.compare(reference, rebuilt)

    assert list(result) == COMPARE_KEYS and list(rb.COMPARE_KEYS) == COMPARE_KEYS
    # The days are the same two days, every difference is 0.0 (the arrays are equal), the held coin-days differ by
    # 1 - 1 = 0 and the five counts are those of the second build.
    assert result["days"] == 2 and result["daysRebuilt"] == 2 and result["daysEqual"] is True
    for key in ("maxAbsDiffValues", "maxAbsDiffFree", "meanDiffValues", "meanDiffFree", "sharpeDiffAnnual"):
        assert result[key] == 0.0 and type(result[key]) is float
    assert result["heldCoinDaysDiff"] == 0 and type(result["heldCoinDaysDiff"]) is int
    assert [result[key] for key in COUNT_KEYS] == [7, 1, 2, 3, 4]


def test_a_difference_of_one_millionth_on_one_day_shows_in_the_maximum_the_mean_and_the_sharpe_difference() -> None:
    reference = hand_reference([D0, D1], [0.02, 0.04], [0.01, 0.03])
    rebuilt = hand_line([D0, D1], [0.02, 0.04], [0.01, 0.03 + 1e-6], held=3)

    result = rb.compare(reference, rebuilt)

    # drift_free differs by 1e-6 on the second day only. The maximum is 1e-6, the means differ by (0 + 1e-6) / 2 =
    # 5e-7, and `values` is the same. The held coin-days are 3 - 1 = 2 apart.
    assert result["maxAbsDiffFree"] == pytest.approx(1e-6, abs=1e-15)
    assert result["meanDiffFree"] == pytest.approx(5e-7, abs=1e-15)
    assert result["maxAbsDiffValues"] == 0.0 and result["meanDiffValues"] == 0.0
    after = stats.per_period_sharpe(np.array([0.01, 0.03 + 1e-6]))
    before = stats.per_period_sharpe(np.array([0.01, 0.03]))
    expected = (after - before) * math.sqrt(365)
    assert result["sharpeDiffAnnual"] == pytest.approx(expected, abs=1e-12) and result["sharpeDiffAnnual"] != 0.0
    assert result["heldCoinDaysDiff"] == 2


def test_unequal_days_give_none_for_the_two_maxima_and_a_series_without_a_day_or_a_bad_figure_raises() -> None:
    reference = hand_reference([D0, D1], [0.02, 0.04], [0.01, 0.03], held=2)

    other_day = rb.compare(reference, hand_line([D0, D2], [0.02, 0.04], [0.01, 0.03]))
    longer = rb.compare(reference, hand_line([D0, D1, D2], [0.02, 0.04, 0.0], [0.01, 0.03, 0.0], held=1))

    # Same length with another day, and a longer series: the days are not equal, so no day by day maximum exists. The
    # means are still taken over each series' own days. Held coin-days: 1 - 2 = -1.
    assert other_day["daysEqual"] is False and other_day["days"] == 2 and other_day["daysRebuilt"] == 2
    assert other_day["maxAbsDiffValues"] is None and other_day["maxAbsDiffFree"] is None
    assert other_day["meanDiffValues"] == 0.0 and other_day["heldCoinDaysDiff"] == -1
    assert longer["daysEqual"] is False and longer["daysRebuilt"] == 3 and longer["maxAbsDiffFree"] is None
    # mean of (0.01, 0.03, 0.0) less mean of (0.01, 0.03) = 0.04 / 3 - 0.02 = -0.0066666...
    assert longer["meanDiffFree"] == pytest.approx(0.04 / 3 - 0.02, abs=1e-15)

    with pytest.raises(ValueError):
        rb.compare(reference, hand_line([], [], []))
    with pytest.raises(ValueError):
        rb.compare(hand_reference([], [], []), hand_line([D0], [0.0], [0.0]))
    with pytest.raises(ValueError):
        rb.compare(reference, hand_line([D0, D1], [0.02, float("nan")], [0.01, 0.03]))
    with pytest.raises(ValueError):
        rb.compare(reference, hand_line([D0, D1], [0.02, 0.04], [0.01, float("inf")]))


# 2. summarise


def hand_row(
    kind: str,
    *,
    equal: bool = True,
    held: int = 0,
    max_values: float | None = 0.0,
    max_free: float | None = 0.0,
    mean_values: float = 0.0,
    mean_free: float = 0.0,
    sharpe: float = 0.0,
    counts: tuple[int, int, int, int, int] = (0, 0, 0, 0, 0),
    stored_mean: float | None = None,
    stored_sharpe: float | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {"line": f"line-{kind}", "timeframe": "1d", "kind": kind}
    row.update(
        {
            "days": 10,
            "daysRebuilt": 10,
            "daysEqual": equal,
            "maxAbsDiffValues": max_values,
            "maxAbsDiffFree": max_free,
            "meanDiffValues": mean_values,
            "meanDiffFree": mean_free,
            "sharpeDiffAnnual": sharpe,
            "heldCoinDaysDiff": held,
        }
    )
    row.update(zip(COUNT_KEYS, counts, strict=True))
    row["storedMeanDiff"] = stored_mean
    row["storedSharpeDiffAnnual"] = stored_sharpe
    return row


FIVE_ROWS = [
    hand_row("cell", counts=(3, 0, 1, 0, 0), stored_mean=1e-4, stored_sharpe=0.5),
    hand_row(
        "cell",
        held=1,
        max_values=5e-13,
        max_free=2e-12,
        mean_values=-3e-13,
        mean_free=-4e-12,
        sharpe=-0.2,
        counts=(4, 1, 0, 2, 0),
    ),
    hand_row(
        "delayArm",
        max_values=3e-10,
        max_free=4e-10,
        mean_values=2e-10,
        mean_free=1e-10,
        sharpe=0.1,
        counts=(5, 0, 2, 0, 1),
        stored_mean=-2e-4,
    ),
    hand_row(
        "baseline",
        max_values=2e-6,
        max_free=1e-6,
        mean_values=1e-6,
        mean_free=-5e-7,
        sharpe=0.3,
        counts=(6, 0, 0, 0, 0),
        stored_mean=0.0,
        stored_sharpe=-0.4,
    ),
    hand_row(
        "baseline",
        equal=False,
        held=-2,
        max_values=None,
        max_free=None,
        sharpe=-0.6,
        counts=(7, 2, 1, 1, 1),
    ),
]


def test_summarise_counts_five_hand_made_rows_for_all_of_them_and_for_each_kind_of_line() -> None:
    result = rb.summarise(FIVE_ROWS)

    assert list(result) == GROUP_KEYS and list(rb.GROUPS) == GROUP_KEYS
    assert list(rb.SUMMARY_KEYS) == SUMMARY_KEYS
    for group in result.values():
        assert list(group) == SUMMARY_KEYS
    # all: five lines. Only the last row has unequal days (1). Held coin-days differ on the second row (1) and the
    # last (-2), so 2. Maxima of the values over the four rows that have one: max(0.0, 5e-13, 3e-10, 2e-6) = 2e-6, and
    # of the free series: max(0.0, 2e-12, 4e-10, 1e-6) = 1e-6. Above 1e-12: values 3e-10 and 2e-6 (2), free 2e-12,
    # 4e-10 and 1e-6 (3). Above 1e-9: values 2e-6 (1), free 1e-6 (1). The largest absolute mean differences:
    # values max(0, 3e-13, 2e-10, 1e-6, 0) = 1e-6 and free max(0, 4e-12, 1e-10, 5e-7, 0) = 5e-7. Sharpe: the largest
    # of 0, 0.2, 0.1, 0.3, 0.6 is 0.6. Counts: trades 3 + 4 + 5 + 6 + 7 = 25, empty 0 + 1 + 0 + 0 + 2 = 3, overlap
    # 1 + 0 + 2 + 0 + 1 = 4, entry 0 + 2 + 0 + 0 + 1 = 3, exit 0 + 0 + 1 + 0 + 1 = 2. Stored: three rows (the first,
    # the third and the fourth) have a stored mean difference, the largest absolute one is max(1e-4, 2e-4, 0.0) = 2e-4,
    # and two have a stored Sharpe difference, max(0.5, 0.4) = 0.5.
    assert result["all"] == {
        "lines": 5,
        "daysUnequal": 1,
        "heldCoinDaysUnequal": 2,
        "maxAbsDiffValues": 2e-6,
        "maxAbsDiffFree": 1e-6,
        "valuesAbove1e12": 2,
        "valuesAbove1e9": 1,
        "freeAbove1e12": 3,
        "freeAbove1e9": 1,
        "maxAbsMeanDiffValues": 1e-6,
        "maxAbsMeanDiffFree": 5e-7,
        "maxAbsSharpeDiffAnnual": 0.6,
        "trades": 25,
        "emptyTrades": 3,
        "overlapBars": 4,
        "entryPriceMismatch": 3,
        "exitPriceMismatch": 2,
        "storedCompared": 3,
        "maxAbsStoredMeanDiff": 2e-4,
        "maxAbsStoredSharpeDiffAnnual": 0.5,
    }
    # cell: the first two rows. Held differs on the second (1). Maxima 5e-13 and 2e-12, none of the values above
    # 1e-12 and the free series 2e-12 above it (1) and none above 1e-9. Mean differences 3e-13 and 4e-12, Sharpe 0.2.
    # Counts: trades 3 + 4 = 7, empty 1, overlap 1, entry 2, exit 0. Stored: one row, 1e-4 and 0.5.
    assert result["cell"] == {
        "lines": 2,
        "daysUnequal": 0,
        "heldCoinDaysUnequal": 1,
        "maxAbsDiffValues": 5e-13,
        "maxAbsDiffFree": 2e-12,
        "valuesAbove1e12": 0,
        "valuesAbove1e9": 0,
        "freeAbove1e12": 1,
        "freeAbove1e9": 0,
        "maxAbsMeanDiffValues": 3e-13,
        "maxAbsMeanDiffFree": 4e-12,
        "maxAbsSharpeDiffAnnual": 0.2,
        "trades": 7,
        "emptyTrades": 1,
        "overlapBars": 1,
        "entryPriceMismatch": 2,
        "exitPriceMismatch": 0,
        "storedCompared": 1,
        "maxAbsStoredMeanDiff": 1e-4,
        "maxAbsStoredSharpeDiffAnnual": 0.5,
    }
    # delayArm: the third row. Its maxima 3e-10 and 4e-10 lie between 1e-12 and 1e-9 (above 1e-12 once each, above
    # 1e-9 never). Stored: a mean difference of -2e-4 (absolute 2e-4) and no stored Sharpe difference, so None.
    assert result["delayArm"] == {
        "lines": 1,
        "daysUnequal": 0,
        "heldCoinDaysUnequal": 0,
        "maxAbsDiffValues": 3e-10,
        "maxAbsDiffFree": 4e-10,
        "valuesAbove1e12": 1,
        "valuesAbove1e9": 0,
        "freeAbove1e12": 1,
        "freeAbove1e9": 0,
        "maxAbsMeanDiffValues": 2e-10,
        "maxAbsMeanDiffFree": 1e-10,
        "maxAbsSharpeDiffAnnual": 0.1,
        "trades": 5,
        "emptyTrades": 0,
        "overlapBars": 2,
        "entryPriceMismatch": 0,
        "exitPriceMismatch": 1,
        "storedCompared": 1,
        "maxAbsStoredMeanDiff": 2e-4,
        "maxAbsStoredSharpeDiffAnnual": None,
    }
    # baseline: the last two rows. The last has unequal days (1), a held difference of -2 (1) and maxima of None, which
    # count in none of the four bounds and leave the maxima at 2e-6 and 1e-6 (both above 1e-12 and above 1e-9). Mean
    # differences max(1e-6, 0) = 1e-6 and max(5e-7, 0) = 5e-7, Sharpe max(0.3, 0.6) = 0.6. Counts: trades 13, empty 2,
    # overlap 1, entry 1, exit 1. Stored: one row, a mean difference of 0.0 and a Sharpe difference of 0.4 in size.
    assert result["baseline"] == {
        "lines": 2,
        "daysUnequal": 1,
        "heldCoinDaysUnequal": 1,
        "maxAbsDiffValues": 2e-6,
        "maxAbsDiffFree": 1e-6,
        "valuesAbove1e12": 1,
        "valuesAbove1e9": 1,
        "freeAbove1e12": 1,
        "freeAbove1e9": 1,
        "maxAbsMeanDiffValues": 1e-6,
        "maxAbsMeanDiffFree": 5e-7,
        "maxAbsSharpeDiffAnnual": 0.6,
        "trades": 13,
        "emptyTrades": 2,
        "overlapBars": 1,
        "entryPriceMismatch": 1,
        "exitPriceMismatch": 1,
        "storedCompared": 1,
        "maxAbsStoredMeanDiff": 0.0,
        "maxAbsStoredSharpeDiffAnnual": 0.4,
    }
    for group in result.values():
        for key in SUMMARY_KEYS:
            if key.startswith("maxAbs"):
                assert group[key] is None or type(group[key]) is float
            else:
                assert type(group[key]) is int


def test_summarise_of_no_row_has_none_maxima_and_it_refuses_a_row_of_another_kind_or_without_a_key() -> None:
    result = rb.summarise([])

    # No row: every count is 0 and every maximum is None.
    for group in result.values():
        assert list(group) == SUMMARY_KEYS
        assert all(group[key] == 0 for key in SUMMARY_KEYS if not key.startswith("maxAbs"))
        assert all(group[key] is None for key in SUMMARY_KEYS if key.startswith("maxAbs"))
    # Only a row of maxima None: the maxima of the group stay None and the row is counted in none of the bounds.
    only_none = rb.summarise([hand_row("cell", equal=False, max_values=None, max_free=None)])
    assert only_none["cell"]["maxAbsDiffValues"] is None and only_none["cell"]["valuesAbove1e12"] == 0
    assert only_none["cell"]["daysUnequal"] == 1 and only_none["delayArm"]["lines"] == 0
    with pytest.raises(ValueError):
        rb.summarise([hand_row("arm")])
    broken = hand_row("cell")
    del broken["storedMeanDiff"]
    with pytest.raises(ValueError):
        rb.summarise([broken])


# 3. stored_figures


def write_record(tmp_path: Path, payload: dict[str, Any], name: str = "scan.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    return path


def hand_record(cells: Any) -> dict[str, Any]:
    return {"study": STUDY, "runId": "some-run", "cells": cells}


STORED_CELLS = [
    {  # all figures: the cell, its arm and its baseline
        "recordId": "cell-a",
        "series": {"mean": 0.001},
        "items": {"2": {"figure": {"observedSharpe": 1.5}}},
        "delayArm": "arm-a",
        "delayArmSeries": {"mean": 0.002},
        "baseline": "base-1",
        "baselineSeries": {"mean": 0.003},
    },
    {  # no item 2, an arm without a series, and the same baseline with the same mean
        "recordId": "cell-b",
        "series": {"mean": -0.001},
        "items": {"1": {}},
        "delayArm": "arm-b",
        "baseline": "base-1",
        "baselineSeries": {"mean": 0.003},
    },
    {  # a true in place of every number
        "recordId": "cell-c",
        "series": {"mean": True},
        "items": {"2": {"figure": {"observedSharpe": True}}},
        "delayArm": "arm-c",
        "delayArmSeries": {"mean": True},
    },
    {"recordId": "cell-d", "series": {}, "items": {"2": {}}},
    {"recordId": "cell-e", "items": {"2": {"figure": {"observedSharpe": 0.25}}}},
    "not a cell",
    {"noRecordId": 1, "series": {"mean": 9.0}},
    {"recordId": 5, "series": {"mean": 9.0}},
]


def test_stored_figures_reads_the_mean_the_sharpe_and_the_series_of_the_arm_and_the_baseline(tmp_path: Path) -> None:
    result = rb.stored_figures(write_record(tmp_path, hand_record(STORED_CELLS)))

    # cell-a: its own mean and sharpe, its arm's mean 0.002 and the baseline's mean 0.003. cell-b: a mean only (it has
    # no item 2), no entry for its arm (no series), and its baseline is named again with the same mean, so kept once.
    # cell-c holds true in place of every number, so nothing is kept for it or for its arm. cell-d and cell-e keep what
    # exists: nothing, and a sharpe of 0.25. The three entries that are no cell with a text record id add nothing.
    assert result == {
        "cell-a": {"mean": 0.001, "sharpe": 1.5},
        "arm-a": {"mean": 0.002},
        "base-1": {"mean": 0.003},
        "cell-b": {"mean": -0.001},
        "cell-e": {"sharpe": 0.25},
    }
    assert list(result["cell-a"]) == ["mean", "sharpe"]


def test_two_cells_that_give_one_baseline_two_different_means_are_refused(tmp_path: Path) -> None:
    clash = [
        {"recordId": "cell-a", "baseline": "base-1", "baselineSeries": {"mean": 0.003}},
        {"recordId": "cell-b", "baseline": "base-1", "baselineSeries": {"mean": 0.004}},
    ]

    with pytest.raises(scan.ScanError, match="two different figures"):
        rb.stored_figures(write_record(tmp_path, hand_record(clash)))


def test_a_record_without_a_cells_list_gives_no_figure_and_a_record_that_is_not_a_scan_record_is_refused(
    tmp_path: Path,
) -> None:
    assert rb.stored_figures(write_record(tmp_path, {"study": STUDY, "runId": "r"})) == {}
    assert rb.stored_figures(write_record(tmp_path, hand_record({"recordId": "cell-a"}), "other.json")) == {}
    with pytest.raises(scan.ScanError):
        rb.stored_figures(write_record(tmp_path, {"study": STUDY}, "third.json"))
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(scan.ScanError):
        rb.stored_figures(broken)


# 4. load_reference on the cut run


@pytest.fixture
def reference(root: Path) -> tuple[Path, str, tuple[Any, Path, dict[str, dict[str, Any]], dict[str, int]]]:
    run_id = st1._run_dir(root).name
    return root, run_id, rb.load_reference(root, STUDY, run_id)


def expected_lines(out_root: Path, run_id: str) -> tuple[list[str], int]:
    """The record ids of the run's rows that the study's own reader judges with a figure, in the order of the run, and
    the number of rows of the run."""
    spec = scan.STUDIES[STUDY]
    (run,) = [one for one in scan.complete_runs(out_root, spec.logged_name) if one.run_id == run_id]
    reader = importlib.import_module(spec.reader)
    judged = reader.judged_rows({str(row["recordId"]): row for row in run.rows})
    ids = [str(row["recordId"]) for row in run.rows]
    with_figure = [rid for rid in ids if judged.get(rid) is not None and judged[rid].get("figures")]
    return with_figure, len(ids)


def test_load_reference_keeps_the_lines_with_a_figure_in_run_order_and_the_series_of_the_scan_loader(
    reference: Any,
) -> None:
    out_root, run_id, (market, run_dir, lines, skipped) = reference
    kept, _ = a3.load_series(out_root, STUDY, run_id)
    expected, row_count = expected_lines(out_root, run_id)

    assert list(lines) == expected and expected
    assert list(skipped) == SKIPPED_KEYS and skipped["timeframe not loaded"] == 0
    assert run_dir == out_root / "runs" / scan.STUDIES[STUDY].logged_name / run_id
    assert market.bars and set(market.bars) <= {"1h", "4h", "1d"}
    for record_id, line in lines.items():
        assert list(line) == ["timeframe", "kind", "control", "days", "values", "drift_free", "heldCoinDays"]
        assert line["timeframe"] == t1_time_series.traits_of(record_id).timeframe
        # The id says the kind: a baseline is `t1-baseline-<tf>`, a delay arm ends in -d1 and a cell in -d0.
        if record_id.startswith("t1-baseline-"):
            want = "baseline"
        elif record_id.endswith("-d1"):
            want = "delayArm"
        else:
            want = "cell"
        assert line["kind"] == want and line["control"] is (want == "baseline")
        assert line["days"].dtype == np.int64 and line["values"].dtype == np.float64
        assert line["drift_free"].dtype == np.float64
        assert len(line["days"]) == len(line["values"]) == len(line["drift_free"]) > 0
        assert type(line["heldCoinDays"]) is int
    # The cells that the scan's own series loader keeps have the same days and drift-free values here, exactly.
    assert kept and set(kept) <= set(lines)
    for record_id, entry in kept.items():
        assert np.array_equal(lines[record_id]["days"], entry["days"])
        assert np.array_equal(lines[record_id]["drift_free"], entry["drift_free"])
    kinds = {line["kind"] for line in lines.values()}
    lacking = sorted({"cell", "delayArm", "baseline"} - kinds)
    if lacking:
        print(f"the cut run holds no line of the kinds {lacking}")
    assert "cell" in kinds and kinds <= {"cell", "delayArm", "baseline"}
    for kind in kinds:
        assert any(line["kind"] == kind for line in lines.values())
    assert skipped["no figure"] == row_count - len(lines)


# 5. The central test
#
# If this test fails on the server, that is a finding for the research lead, not a reason to loosen a bound.


def test_the_second_build_equals_the_scan_s_own_series_of_every_line_of_the_cut_run(reference: Any) -> None:
    _, _, (market, run_dir, lines, _) = reference

    assert lines
    for record_id, line in lines.items():
        rebuilt = rb.rebuild(market, run_dir, record_id, line["timeframe"], line["control"])
        result = rb.compare(line, rebuilt)

        assert result["daysEqual"] is True, record_id
        assert result["maxAbsDiffValues"] <= 1e-12, record_id
        assert result["maxAbsDiffFree"] <= 1e-12, record_id
        assert result["heldCoinDaysDiff"] == 0, record_id
        assert result["emptyTrades"] == 0, record_id
        assert result["entryPriceMismatch"] == 0, record_id
        assert result["exitPriceMismatch"] == 0, record_id
    assert any(
        rb.compare(line, rb.rebuild(market, run_dir, rid, line["timeframe"], line["control"]))["trades"] > 0
        for rid, line in lines.items()
    )


# 6. A planted fault is seen


def test_a_planted_fault_in_one_coin_and_a_doubled_cost_show_in_the_differences(
    reference: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, (market, run_dir, lines, _) = reference
    real = core.rebuild_coin
    state = {"calls": 0}

    def faulty(**kwargs: Any) -> core.CoinSeries:
        result = real(**kwargs)
        state["calls"] += 1
        if state["calls"] != 1:
            return result
        free = result.net_free.copy()
        free[0] += 1e-6
        return dataclasses.replace(result, net_free=free)

    monkeypatch.setattr(rb.t1_series_core, "rebuild_coin", faulty)
    record_id = next(iter(lines))
    line = lines[record_id]
    rebuilt = rb.rebuild(market, run_dir, record_id, line["timeframe"], line["control"])
    result = rb.compare(line, rebuilt)

    # One coin's first day is 1e-6 higher in the drift-free series, so the line's mean over N coins moves by 1e-6 / N on
    # that day. The net series is untouched.
    coins = len(market.bars[line["timeframe"]])
    assert result["maxAbsDiffFree"] == pytest.approx(1e-6 / coins, abs=1e-12)
    assert result["maxAbsDiffValues"] <= 1e-12

    def doubled(**kwargs: Any) -> core.CoinSeries:
        kwargs["cost"] = 2 * kwargs["cost"]
        return real(**kwargs)

    monkeypatch.setattr(rb.t1_series_core, "rebuild_coin", doubled)
    seen = 0
    for record_id, line in lines.items():
        result = rb.compare(line, rb.rebuild(market, run_dir, record_id, line["timeframe"], line["control"]))
        if result["trades"] > 0:
            seen += 1
            # Each side of a trade is charged twice as much, so the net series moves on the day of every trade.
            assert result["maxAbsDiffValues"] > 1e-9, record_id
    assert seen > 0


# 7. rebuild on hand-made tables

HAND_TIMEFRAME = "1d"
HAND_RECORD = "t1-hand-line"


def hand_market(symbols: tuple[str, ...] = ("AAA", "BBB"), funding: bool = True) -> SimpleNamespace:
    bars = pd.DataFrame(
        {
            "openTime": np.array([D0, D1, D2], dtype=np.int64),
            "open": np.array([100.0, 110.0, 121.0]),
            "close": np.array([110.0, 121.0, 133.1]),
        }
    )
    pays = pd.DataFrame({"time": np.array([D0 + 8 * HOUR], dtype=np.int64), "rate": np.array([0.0002])})
    return SimpleNamespace(
        bars={HAND_TIMEFRAME: {symbol: bars for symbol in symbols}},
        costs={HAND_TIMEFRAME: dict.fromkeys(symbols, 0.001)},
        funding={symbol: pays for symbol in symbols} if funding else {},
    )


def trade_table(rows: list[tuple[str, int, int, int, float, float, bool, str]]) -> pa.Table:
    return pa.table(
        {
            "recordId": pa.array([HAND_RECORD] * len(rows), pa.string()),
            "symbol": pa.array([row[0] for row in rows], pa.string()),
            "sign": pa.array([row[1] for row in rows], pa.int64()),
            "entryTime": pa.array([row[2] for row in rows], pa.int64()),
            "exitTime": pa.array([row[3] for row in rows], pa.int64()),
            "entryPrice": pa.array([row[4] for row in rows], pa.float64()),
            "exitPrice": pa.array([row[5] for row in rows], pa.float64()),
            "intrabar": pa.array([row[6] for row in rows], pa.bool_()),
            "exitKind": pa.array([row[7] for row in rows], pa.string()),
        }
    )


def serve(monkeypatch: pytest.MonkeyPatch, table: pa.Table) -> list[tuple[str, list[str], Any]]:
    """Stands in for the trades file: `pq.read_table` serves the table and records what the module asked for."""
    asked: list[tuple[str, list[str], Any]] = []

    def read_table(path: Any, columns: list[str] | None = None, filters: Any = None) -> pa.Table:
        assert columns is not None
        asked.append((Path(path).name, list(columns), filters))
        return table.select(columns)

    monkeypatch.setattr(rb.pq, "read_table", read_table)
    return asked


def test_rebuild_reads_the_eight_columns_of_one_line_and_builds_the_mean_over_the_coins_of_the_bars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = trade_table([("AAA", 1, D0, D2, 100.0, 121.0, False, "signal")])
    asked = serve(monkeypatch, table)

    line = rb.rebuild(hand_market(), tmp_path, HAND_RECORD, HAND_TIMEFRAME, False)

    # Daily bars with own returns 110 / 100 - 1 = 0.1, 121 / 110 - 1 = 0.1 and 133.1 / 121 - 1 = 0.1, so m = 0.1. AAA
    # goes long at D0 and exits at the open of D2 (not intrabar), so it holds bars 0 and 1 and pays 0.001 on bars 0 and
    # 2. The row at D0 08:00 (0.0002) is after the entry and before the exit, so AAA pays it on D0.
    # AAA: D0 net = 0.1 - 0.001 - 0.0002 = 0.0988, D1 net = 0.1, D2 net = -0.001. Free: D0 = 0.1 - 0.1 - 0.001 -
    # 0.0002 = -0.0012, D1 = 0.0, D2 = -0.001. BBB has no trade: zeros. The line is the mean over N = 2 coins:
    # values (0.0494, 0.05, -0.0005) and drift-free (-0.0006, 0.0, -0.0005). AAA holds two days (D0, D1).
    assert line.days.tolist() == [D0, D1, D2]
    np.testing.assert_allclose(line.values, [0.0494, 0.05, -0.0005], rtol=0.0, atol=1e-12)
    np.testing.assert_allclose(line.drift_free, [-0.0006, 0.0, -0.0005], rtol=0.0, atol=1e-12)
    assert line.held_coin_days == 2
    assert list(line.counts.values()) == [1, 0, 0, 0, 0]
    # Only the eight named columns of the trades file are read, filtered on the line's record id.
    assert asked == [(t1_time_series.TRADES_FILE, TRADE_COLUMNS, [("recordId", "=", HAND_RECORD)])]
    assert list(rb.TRADE_COLUMNS) == TRADE_COLUMNS


def test_rebuild_refuses_a_trade_on_a_coin_without_bars_a_coin_without_funding_and_a_line_the_core_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve(monkeypatch, trade_table([("ZZZ", 1, D0, D2, 100.0, 121.0, False, "signal")]))
    with pytest.raises(scan.ScanError, match="no bars"):
        rb.rebuild(hand_market(), tmp_path, HAND_RECORD, HAND_TIMEFRAME, False)

    serve(monkeypatch, trade_table([("AAA", 1, D0, D2, 100.0, 121.0, False, "signal")]))
    with pytest.raises(scan.ScanError, match="no funding rows"):
        rb.rebuild(hand_market(funding=False), tmp_path, HAND_RECORD, HAND_TIMEFRAME, False)

    # A sign of 2 is a core refusal, which the command turns into a refusal of its own and keeps the core's words.
    serve(monkeypatch, trade_table([("AAA", 2, D0, D2, 100.0, 121.0, False, "signal")]))
    with pytest.raises(scan.ScanError, match=r"the second build refuses a line \(a sign is not plus or minus one\)"):
        rb.rebuild(hand_market(), tmp_path, HAND_RECORD, HAND_TIMEFRAME, False)

    def refuse(**kwargs: Any) -> Any:
        raise ValueError("the core refused")

    serve(monkeypatch, trade_table([]))
    monkeypatch.setattr(rb.t1_series_core, "rebuild_coin", refuse)
    with pytest.raises(scan.ScanError, match=r"the second build refuses a line \(the core refused\)"):
        rb.rebuild(hand_market(), tmp_path, HAND_RECORD, HAND_TIMEFRAME, False)


# 8. build_report


def test_build_report_has_the_keys_the_notes_the_sizes_and_the_summary_of_its_rows() -> None:
    rows = [hand_row("cell", counts=(2, 0, 0, 0, 0), stored_mean=1e-5), hand_row("baseline", max_values=1e-13)]
    skipped = {"no figure": 3, "timeframe not loaded": 0}

    report = rb.build_report(STUDY, "run-1", rows, skipped)

    assert list(report) == REPORT_KEYS
    assert report["mark"] == "SANDBOX, exploration, no claim"
    assert report["what"] == "T1 daily series, a second build beside the scan's own: differences and counts only"
    assert report["study"] == STUDY and report["runId"] == "run-1"
    assert report["skippedLines"] == skipped and list(report["skippedLines"]) == SKIPPED_KEYS
    assert report["lines"] == 2
    assert report["sizes"] == {"meanADay": 0.0009, "annualSharpe": 0.2251}
    assert report["notes"] == NOTES
    assert [rb.NOTE_WHAT, rb.NOTE_INDEPENDENT, rb.NOTE_SAME, rb.NOTE_STORED, rb.NOTE_LIMIT] == NOTES
    assert report["summary"] == rb.summarise(rows)
    assert report["rows"] == rows
    assert all(list(row) == ROW_KEYS for row in report["rows"]) and list(rb.ROW_KEYS) == ROW_KEYS
    json.dumps(report, allow_nan=False)
    # The report carries no word of judgement against the sizes: it holds the sizes and the differences only.
    assert not any(word in json.dumps(report).lower() for word in scan.FORBIDDEN_WORDS)


# 9. The command on the cut run


def _command(
    out_root: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    record: dict[str, Any] | None = None,
    report: Path | None = None,
) -> tuple[int, str, str, Path]:
    if record is None:
        record = {"study": STUDY, "runId": "some-run", "cells": []}
    target = report if report is not None else tmp_path / "rebuild.json"
    code = rb.main(
        [
            "--out-root",
            str(out_root),
            "--scan-json",
            str(write_record(tmp_path, record)),
            "--report",
            str(target),
        ]
    )
    captured = capsys.readouterr()
    return code, captured.out, captured.err, target


def test_the_command_on_the_cut_run_writes_a_report_with_mode_600_and_prints_the_path_and_one_line(
    reference: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_root, run_id, (_, _, lines, skipped) = reference
    record = {"study": STUDY, "runId": run_id}

    code, out, err, report = _command(out_root, tmp_path, capsys, record=record)

    assert code == 0 and err == ""
    assert out == f"{report}\nrebuild written\n"
    assert stat.S_IMODE(report.stat().st_mode) == 0o600
    text = report.read_text(encoding="utf-8")
    payload = json.loads(text)
    assert text.startswith('{\n  "mark": "SANDBOX, exploration, no claim"') and text.endswith("}\n")
    assert list(payload) == REPORT_KEYS
    assert payload["study"] == STUDY and payload["runId"] == run_id and payload["lines"] == len(lines)
    assert payload["skippedLines"] == skipped
    assert payload["notes"] == NOTES
    assert [row["line"] for row in payload["rows"]] == list(lines)
    assert all(list(row) == ROW_KEYS for row in payload["rows"])
    # The scan record holds no cells here, so no row is tied to a stored figure.
    assert all(row["storedMeanDiff"] is None and row["storedSharpeDiffAnnual"] is None for row in payload["rows"])
    assert payload["summary"]["all"]["lines"] == len(lines) and payload["summary"]["all"]["storedCompared"] == 0
    assert sorted(path.name for path in tmp_path.iterdir()) == ["out", "rebuild.json", "scan.json"]


def test_a_stored_figure_of_the_scan_record_is_tied_to_the_reference_series_of_its_line(
    reference: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_root, run_id, (_, _, lines, _) = reference
    record_id = next(rid for rid, line in lines.items() if line["kind"] == "cell")
    cells = [{"recordId": record_id, "series": {"mean": 0.001}, "items": {"2": {"figure": {"observedSharpe": 0.5}}}}]

    record = {"study": STUDY, "runId": run_id, "cells": cells}

    code, _, err, report = _command(out_root, tmp_path, capsys, record=record)

    assert code == 0 and err == ""
    payload = json.loads(report.read_text(encoding="utf-8"))
    row = next(one for one in payload["rows"] if one["line"] == record_id)
    reference_line = lines[record_id]
    # The stored mean difference is the mean of the reference values less 0.001, and the stored Sharpe difference is
    # (the per-period Sharpe of the reference drift-free series less 0.5) times the square root of 365.
    assert row["storedMeanDiff"] == pytest.approx(float(np.mean(reference_line["values"])) - 0.001, abs=1e-15)
    expected = (stats.per_period_sharpe(reference_line["drift_free"]) - 0.5) * math.sqrt(365)
    assert row["storedSharpeDiffAnnual"] == pytest.approx(expected, abs=1e-12)
    others = [one for one in payload["rows"] if one["line"] != record_id]
    assert all(one["storedMeanDiff"] is None and one["storedSharpeDiffAnnual"] is None for one in others)
    assert payload["summary"]["all"]["storedCompared"] == 1


# 10. The refusals of the command


def _must_not_load(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("the run was loaded")


def _refused(code: int, out: str, err: str) -> None:
    assert code == 2 and out == ""
    assert err.startswith("rebuild refused: ") and err.count("\n") == 1 and err.endswith("\n")


def test_a_scan_record_of_another_study_a_report_inside_the_out_root_and_an_existing_report_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rb, "load_reference", _must_not_load)
    out_root = tmp_path / "out"
    out_root.mkdir()

    code, out, err, report = _command(out_root, tmp_path, capsys, record={"study": "m1_atlas", "runId": "x"})
    _refused(code, out, err)
    assert not report.exists()

    code, out, err, report = _command(out_root, tmp_path, capsys, report=out_root / "rebuild.json")
    _refused(code, out, err)
    assert not report.exists()

    existing = tmp_path / "existing.json"
    existing.write_text("kept\n", encoding="utf-8")
    code, out, err, _ = _command(out_root, tmp_path, capsys, report=existing)
    _refused(code, out, err)
    assert existing.read_text(encoding="utf-8") == "kept\n"

    code, out, err, report = _command(out_root, tmp_path, capsys, record={"study": STUDY})
    _refused(code, out, err)
    assert not report.exists()


def test_a_refusal_of_the_reader_is_printed_in_its_own_words_on_one_line_and_nothing_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise scan.ScanError("the stored lines\n  do not agree")

    monkeypatch.setattr(rb, "load_reference", refuse)
    out_root = tmp_path / "out"
    out_root.mkdir()

    code, out, err, report = _command(out_root, tmp_path, capsys)

    _refused(code, out, err)
    assert err == "rebuild refused: the stored lines do not agree\n"
    assert not report.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["out", "scan.json"]


def test_an_unexpected_error_prints_the_type_of_the_error_and_nothing_of_its_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("0.123456")

    monkeypatch.setattr(rb, "load_reference", explode)
    out_root = tmp_path / "out"
    out_root.mkdir()

    code, out, err, report = _command(out_root, tmp_path, capsys)

    assert code == 2 and out == ""
    assert err == "rebuild failed: ValueError\n"
    assert "0.123456" not in out + err and "Traceback" not in out + err
    assert not report.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["out", "scan.json"]


# 11. Source tests


def names_used(source: str) -> set[str]:
    """Every name that the source refers to: names, attributes, imports, definitions, keywords and string constants."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.alias):
            found.update(part for part in (node.name, node.asname) if part)
            found.update(node.name.split("."))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.add(node.name)
        elif isinstance(node, ast.keyword) and node.arg:
            found.add(node.arg)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.add(node.value)
    return found


def test_the_command_names_nothing_the_scan_judges_with_and_none_of_the_forbidden_columns() -> None:
    source = Path(rb.__file__).read_text(encoding="utf-8")

    assert source.isascii()
    # Part 3 of the brief makes the command call `per_period_sharpe`, which is also in the copied set: it is the one
    # name of the set that the command may use, and no other name of the set appears.
    assert names_used(source) & FORBIDDEN_NAMES == {"per_period_sharpe"}
    assert names_used(source) & BRIEF_FORBIDDEN == set()
    assert not any(word in source.lower() for word in scan.FORBIDDEN_WORDS)
    assert len(BRIEF_FORBIDDEN) == 14
    # The reading itself sees a planted breach.
    assert names_used("scan.evaluate_run(1)") & FORBIDDEN_NAMES == {"evaluate_run"}
    assert names_used("from sandbox.scan import item_3") & FORBIDDEN_NAMES == {"item_3"}
    assert names_used("getattr(scan, 'combine')") & FORBIDDEN_NAMES == {"combine"}
    assert names_used("x = deflated_sharpe(1)") & FORBIDDEN_NAMES == {"deflated_sharpe"}
    assert names_used("run_scan = 1") & FORBIDDEN_NAMES == {"run_scan"}
    assert names_used("row['entryIdx']") & BRIEF_FORBIDDEN == {"entryIdx"}
    assert names_used("frame.exitSignalIdx") & BRIEF_FORBIDDEN == {"exitSignalIdx"}
    assert names_used("pq.read_table(p, columns=['unit', 'net', 'year'])") & BRIEF_FORBIDDEN == {"unit", "net", "year"}


def imports_and_calls(source: str) -> tuple[set[str], set[str]]:
    """The parts of every imported module path and the names of every called function in the source."""
    imported: set[str] = set()
    called: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(part for alias in node.names for part in alias.name.split("."))
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.update(node.module.split("."))
        elif isinstance(node, ast.Call):
            func = node.func
            called.add(func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", ""))
    return imported, called


def test_neither_module_draws_anything_and_the_core_holds_no_word_the_scan_forbids() -> None:
    for module in (rb, core):
        source = Path(module.__file__).read_text(encoding="utf-8")
        imported, called = imports_and_calls(source)

        assert "random" not in imported and "default_rng" not in called
        assert names_used(source) & {"default_rng", "random", "RandomState", "Generator"} == set()
        assert not any(word in source.lower() for word in scan.FORBIDDEN_WORDS)
    # The same reading sees a planted draw.
    planted_imports, planted_calls = imports_and_calls("import numpy.random\nrng = numpy.random.default_rng()")
    assert "random" in planted_imports and "default_rng" in planted_calls


def test_the_module_reads_no_parquet_file_of_the_run_other_than_the_trades_file() -> None:
    source = Path(rb.__file__).read_text(encoding="utf-8")

    # The command does not open the daily file, and the trades file only through the named columns.
    assert "DAILY_FILE" not in names_used(source)
    assert "TRADES_FILE" in names_used(source)
