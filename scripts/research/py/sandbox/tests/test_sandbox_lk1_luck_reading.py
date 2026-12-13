"""Tests for `sandbox.checks.lk1_luck_reading`, the whole-set luck reading of the four closed modules (build brief 43).

SANDBOX, exploration, no claim. Three kinds of test. The arithmetic (`reading` and its helpers) runs on panels built
here from hand-made figures and from seeded draws, and is compared with figures worked by hand or computed in the test
with `numpy`. The loader runs on the cut X1 run of `test_sandbox_scan_x1.py` (its fixtures are imported) and on a hand
registry. The command runs with `load_panel` replaced by a synthetic panel, and on the cut X1 run for one refusal.

Seeds: 43,000 to 43,999 only, each written out as a literal (no seed is ever the result of an arithmetic operation),
and no seed of `sandbox/k1_seeds.py` or `sandbox/ab1_declaration.py`. The command's own four seeds are asserted in one
plain comparison and never used by a test: every test that reaches `main` replaces all four first. The map:

    43,001  the ten-cell set whose actual summaries are compared with numpy
    43,102  the values of the resample moments
    43,002  the day positions rebuilt beside the function's
    43,003  two resamples and two block lengths
    43,004  the cells that fall under the floors
    43,006  the units of the nesting of edge sets
    43,061  the permutations of that test
    43,007  restAsSeen against restAtZero on random t
    43,081 to 43,090  the ten pure noise panels
    43,009  the planted edge, one seed
    43,091 to 43,100  the ten panels with a planted edge
    43,010  the worlds on noise, and the family draw
    43,011  power and cleared lines on a noise panel
    43,012  the panel of the determinism test
    43,013  the keys of the result
    43,014  the report on a hand registry
    43,017  the series of the two refusals of the loader
    43,018  the synthetic panel of the command
    43,023  the book cells
    43,026, 43,261 and 43,262  the planted common drift
    43,028  the book cells outside the table
    43,030  the series of the hand registry
    43,031  the threshold against the luck share
    43,062  the panel of the count of edge masks
    43,111  the panel of the power test with planted thresholds
    43,141 to 43,146  determinism
    43,181 to 43,184  the seeds of the command in the success path
    43,900 to 43,903  the seeds of `small_reading`, 43,910 to 43,913 those of `fix_seeds`
"""

from __future__ import annotations

import ast
import dataclasses
import json
import math
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pyarrow.parquet as pq
import pytest
import test_sandbox_scan_x1 as sx
from test_sandbox_scan_x1 import cut_registry, planted_run, root

from r4 import stats
from sandbox import EXPLORE_END_MS, ab1_declaration, scan
from sandbox.checks import a3_implied_count as a3
from sandbox.checks import lk1_luck_reading as lk1

# The fixtures of the cut X1 run, imported by name so that pytest finds them here (`root` is a fresh copy of the run's
# output root for each test). Naming them once keeps the imports used.
X1_RUN_FIXTURES = (cut_registry, planted_run, root)

DAY_MS = 86_400_000
FIRST_DAY_MS = 19_000 * DAY_MS
STUDY = sx.STUDY
ONE_STUDY = ("x1_cross_section",)
TWO_STUDIES = ("x1_cross_section", "xs2_flow_activity")
SUMMARY_KEYS = ["p01", "p05", "p10", "p25", "p50", "p75", "p90", "p95", "p99", "max", "shareAbove2", "shareAbove3"]
CONTINUOUS = SUMMARY_KEYS[:10]
POINTS = [0.01, 0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95, 0.99]
RESULT_KEYS = ["used", "part1", "part2", "power", "cleared", "verdicts", "part3", "notes"]
USED_KEYS = ["part1Resamples", "part2Resamples", "meanBlocks"]
SET_KEYS = ["presentCells", "summaries"]
PRESENT_KEYS = ["min", "median", "max"]
SUMMARY_FIELDS = ["actual", "mean", "p05", "p95", "luckShare"]
PART2_KEYS = ["reached", "q"]
VERDICT_KEYS = ["aboveLuck", "ruledOut"]
PART3_KEYS = ["label", "cells", "shareOfX1", "dayCounts", "dropped", "outsideTable", "blocks"]
REPORT_KEYS = [
    "mark",
    "what",
    "briefSha256",
    "runs",
    "skippedCells",
    "droppedCells",
    "cells",
    "shareOfLargestStudy",
    "shareOfX1",
    "days",
    "dayCounts",
    "parameters",
    "part1",
    "part2",
    "power",
    "cleared",
    "verdicts",
    "part3",
    "notes",
]
PARAMETER_KEYS = [
    "minDays",
    "minValues",
    "meanBlocks",
    "part1Resamples",
    "part2Resamples",
    "shares",
    "sharpes",
    "familyShares",
    "percentiles",
    "summaries",
    "judged",
    "level",
    "lines",
    "moduleMinCells",
    "daysPerYear",
    "versions",
    "draws",
    "daySeed",
    "groupSeed",
    "cellSeed",
    "familySeed",
]
DAY_COUNT_KEYS = ["min", "p05", "p25", "p50", "p75", "p95", "max"]
NOTES = [
    "descriptive and in sample, history before 2025-01-01",
    "one judged figure: the 99th percentile of t on the set of all cells",
    "every per-module figure: description, about one in twenty such shares falls under 5 percent by luck",
    "part 3 is description: no world, no line and no verdict is formed on the books' own net return",
    "no cell, family or group is named, no configuration is charged",
    "cleared lines: the mean is over the resamples that hold at least one present edge-carrying cell, the count of the "
    "others is beside it",
]
PART3_NOTE = "part 3 not computed: fewer than two book cells"
PART3_LABEL = "description, about one in twenty such shares falls under 5 percent by luck"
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
SEED_NAMES = ("DAY_SEED", "GROUP_SEED", "CELL_SEED", "FAMILY_SEED")
# The one place of this file that reads the four seeds of the command (the seed tests count the attribute reads).
COMMAND_SEEDS = (lk1.DAY_SEED, lk1.GROUP_SEED, lk1.CELL_SEED, lk1.FAMILY_SEED)


# Builders


def calendar(days: int, first: int = 0) -> np.ndarray:
    return FIRST_DAY_MS + (first + np.arange(days, dtype=np.int64)) * DAY_MS


def make_books(values: Any, *, study: Any, studies: tuple[str, ...] = ONE_STUDY) -> lk1.Books:
    """Book cells held on every day of the table."""
    array = np.asarray(values, dtype=np.float64)
    return lk1.Books(
        values=array,
        held=np.ones(array.shape, dtype=bool),
        study=np.asarray(study, dtype=np.int64),
        dropped={name: dict.fromkeys(a3.DROP_REASONS, 0) for name in studies},
        outside_table=dict.fromkeys(studies, 0),
    )


def make_panel(
    values: Any,
    *,
    held: Any = None,
    study: Any = None,
    family: Any = None,
    group: Any = None,
    studies: tuple[str, ...] = ONE_STUDY,
    books: lk1.Books | None = None,
) -> lk1.Panel:
    """A panel from arrays: every cell its own group and all cells one family unless the arrays say otherwise."""
    array = np.asarray(values, dtype=np.float64)
    cells, days = array.shape
    mask = np.ones((cells, days), dtype=bool) if held is None else np.asarray(held, dtype=bool)
    return lk1.Panel(
        days=calendar(days),
        values=np.where(mask, array, 0.0),
        held=mask,
        study=np.zeros(cells, dtype=np.int64) if study is None else np.asarray(study, dtype=np.int64),
        family=np.zeros(cells, dtype=np.int64) if family is None else np.asarray(family, dtype=np.int64),
        group=np.arange(cells, dtype=np.int64) if group is None else np.asarray(group, dtype=np.int64),
        studies=studies,
        skipped={name: dict.fromkeys(a3.SKIP_REASONS, 0) for name in studies},
        dropped={name: dict.fromkeys(a3.DROP_REASONS, 0) for name in studies},
        books=books,
    )


def small_reading(panel: lk1.Panel, *, part1: int = 40, part2: int = 20, **extra: Any) -> dict[str, Any]:
    """`reading` with small counts of resamples and test seeds that are written out here."""
    return lk1.reading(
        panel,
        day_seed=43_900,
        group_seed=43_901,
        cell_seed=43_902,
        family_seed=43_903,
        part1_resamples=part1,
        part2_resamples=part2,
        **extra,
    )


def fix_seeds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the four seeds of the command, so that no test reaches `main` with one of them."""
    monkeypatch.setattr(lk1, "DAY_SEED", 43_910)
    monkeypatch.setattr(lk1, "GROUP_SEED", 43_911)
    monkeypatch.setattr(lk1, "CELL_SEED", 43_912)
    monkeypatch.setattr(lk1, "FAMILY_SEED", 43_913)


def leaves(value: Any) -> list[Any]:
    if isinstance(value, dict):
        return [leaf for item in value.values() for leaf in leaves(item)]
    if isinstance(value, (list, tuple)):
        return [leaf for item in value for leaf in leaves(item)]
    return [value]


def strings_of(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for key, item in value.items() for text in (*strings_of(key), *strings_of(item))]
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in strings_of(item)]
    return []


def keys_at_any_depth(value: Any) -> set[str]:
    if isinstance(value, dict):
        found = {str(key) for key in value}
        for item in value.values():
            found |= keys_at_any_depth(item)
        return found
    if isinstance(value, (list, tuple)):
        return {key for item in value for key in keys_at_any_depth(item)}
    return set()


def direct_t(values: np.ndarray) -> list[float]:
    """The t of each row of a fully held array, computed directly with numpy."""
    return [float(row.mean() / (row.std(ddof=1) / math.sqrt(len(row)))) for row in values]


# 1. The statistics of the cells, by hand


def test_cell_statistics_of_three_cells_with_different_held_days_equal_the_hand_figures() -> None:
    values = np.zeros((3, 7))
    held = np.zeros((3, 7), dtype=bool)
    values[0, 0:4] = [1.0, 2.0, 3.0, 6.0]
    held[0, 0:4] = True
    values[1, 2:7] = [2.0, 4.0, 4.0, 4.0, 6.0]
    held[1, 2:7] = True
    values[2, [0, 3, 5]] = [-1.0, 0.0, 1.0]
    held[2, [0, 3, 5]] = True

    out = lk1.cell_statistics(values, held)

    # Cell 0: n = 4, sum 12, m = 3, deviations -2 -1 0 3 give 4 + 1 + 0 + 9 = 14, variance 14 / 3, s = 2.1602469,
    # t = 3 / (s / 2) = 6 * sqrt(3 / 14) = 2.7774603.
    # Cell 1: n = 5, sum 20, m = 4, deviations -2 0 0 0 2 give 8, variance 2, s = 1.4142136,
    # t = 4 / (1.4142136 / 2.2360680) = 4 * sqrt(2.5) = 6.3245553.
    # Cell 2: n = 3, sum 0, m = 0, deviations -1 0 1 give 2, variance 1, s = 1, t = 0.
    assert out.n.tolist() == [4.0, 5.0, 3.0]
    assert out.mean == pytest.approx([3.0, 4.0, 0.0], abs=1e-12)
    assert out.sd == pytest.approx([math.sqrt(14.0 / 3.0), math.sqrt(2.0), 1.0], abs=1e-12)
    assert out.t == pytest.approx([6.0 * math.sqrt(3.0 / 14.0), 4.0 * math.sqrt(2.5), 0.0], abs=1e-12)
    assert out.centred[0].tolist() == [-2.0, -1.0, 0.0, 3.0, 0.0, 0.0, 0.0]
    assert out.centred[1].tolist() == [0.0, 0.0, -2.0, 0.0, 0.0, 0.0, 2.0]
    assert out.centred[2].tolist() == [-1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0]


def test_cell_statistics_refuses_a_cell_with_one_day_or_no_variance_or_an_array_of_another_shape() -> None:
    held = np.ones((2, 5), dtype=bool)
    flat = np.array([[1.0, 2.0, 4.0, 3.0, 9.0], [0.5, 0.5, 0.5, 0.5, 0.5]])
    one_day = np.zeros((2, 5), dtype=bool)
    one_day[:, 0] = True

    with pytest.raises(scan.ScanError, match="no variance"):
        lk1.cell_statistics(flat, held)
    with pytest.raises(scan.ScanError, match="fewer than two days"):
        lk1.cell_statistics(flat, one_day)
    with pytest.raises(scan.ScanError, match="different shape"):
        lk1.cell_statistics(flat, held[:, :4])


def test_the_summaries_of_ten_t_values_equal_the_hand_percentiles_the_maximum_and_the_two_shares() -> None:
    out = lk1.summarise(np.arange(1.0, 11.0))

    # Sorted 1 to 10, the value at position x (0 to 9) is 1 + x. The percentile p sits at x = 9p: 0.09, 0.45, 0.9,
    # 2.25, 4.5, 6.75, 8.1, 8.55, 8.91. Above 2 are 3 to 10 (8 of 10), above 3 are 4 to 10 (7 of 10).
    expected = [1.09, 1.45, 1.9, 3.25, 5.5, 7.75, 9.1, 9.55, 9.91, 10.0, 0.8, 0.7]
    assert len(out) == len(SUMMARY_KEYS) == 12
    assert out.tolist() == pytest.approx(expected, abs=1e-12)
    with pytest.raises(scan.ScanError, match="no present cell"):
        lk1.summarise(np.empty(0))


def test_the_actual_summaries_of_a_ten_cell_set_equal_numpy_quantiles_of_the_cells_t() -> None:
    rng = np.random.default_rng(43_001)
    values = rng.normal(0.0, 1.0, (10, 200)) + 0.05

    result = small_reading(make_panel(values))

    t = np.array(direct_t(values))
    expected = np.quantile(t, POINTS, method="linear")
    summaries = result["part1"]["20"]["all"]["summaries"]
    for name, value in zip(CONTINUOUS[:9], expected, strict=True):
        assert summaries[name]["actual"] == pytest.approx(float(value), abs=1e-9)
    assert summaries["max"]["actual"] == pytest.approx(float(t.max()), abs=1e-9)
    assert summaries["shareAbove2"]["actual"] == pytest.approx(float(np.mean(t > 2.0)), abs=1e-12)
    assert summaries["shareAbove3"]["actual"] == pytest.approx(float(np.mean(t > 3.0)), abs=1e-12)
    assert result["part1"]["60"]["all"]["summaries"]["p50"]["actual"] == summaries["p50"]["actual"]


# 2. The stored sums against a direct computation


def test_the_moments_of_a_resample_equal_the_direct_computation_on_the_gathered_values() -> None:
    values = np.random.default_rng(43_102).normal(0.0, 1.0, (6, 80))
    held = np.random.default_rng(43_102).random((6, 80)) < 0.85
    statistics = lk1.cell_statistics(np.where(held, values, 0.0), held)
    arrays = lk1.luck_arrays(held, statistics)
    indices = next(iter(lk1.day_indices(80, 20.0, 1, 43_002)))
    rebuilt = stats.stationary_bootstrap_indices(80, 20.0, np.random.default_rng(43_002))

    moments = lk1.resample_moments(arrays, indices)

    assert np.array_equal(indices, rebuilt)
    assert moments.present.all()
    for cell in range(6):
        gathered = statistics.centred[cell, indices][held[cell, indices]]
        count = len(gathered)
        mean = float(gathered.mean())
        se = float(gathered.std(ddof=1)) / math.sqrt(count)
        assert moments.count[cell] == count
        assert moments.mean[cell] == pytest.approx(mean, abs=1e-12)
        assert moments.se[cell] == pytest.approx(se, abs=1e-12)
        assert moments.mean[cell] / moments.se[cell] == pytest.approx(mean / se, abs=1e-12)


# 3. The day positions


def test_two_resamples_differ_and_both_block_lengths_start_from_the_same_generator_state() -> None:
    first_20 = list(lk1.day_indices(200, 20.0, 2, 43_003))
    first_60 = list(lk1.day_indices(200, 60.0, 2, 43_003))

    assert not np.array_equal(first_20[0], first_20[1])
    assert not np.array_equal(first_60[0], first_60[1])
    start = int(np.random.default_rng(43_003).integers(0, 200))
    assert int(first_20[0][0]) == int(first_60[0][0]) == start
    assert not np.array_equal(first_20[0], first_60[0])
    assert len(first_20[0]) == 200 and first_20[0].dtype == np.int64


def test_the_module_never_gives_the_bootstrap_an_integer_or_a_seed_name_as_its_generator() -> None:
    tree = ast.parse(Path(lk1.__file__).read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _call_name(node) == "stationary_bootstrap_indices"
    ]

    assert calls
    for call in calls:
        assert len(call.args) == 3 and not call.keywords
        third = call.args[2]
        assert not isinstance(third, ast.Constant)
        assert not (isinstance(third, ast.Name) and third.id.endswith("_seed"))
        assert isinstance(third, ast.Name) and third.id == "generator"


# 4. The floors of a resample


def test_a_cell_with_29_values_in_a_resample_is_absent_and_one_with_30_is_present() -> None:
    rng = np.random.default_rng(43_004)
    values = np.zeros((4, 100))
    held = np.zeros((4, 100), dtype=bool)
    held[0, :29] = True
    values[0, :29] = rng.standard_normal(29)
    held[1, :30] = True
    values[1, :30] = rng.standard_normal(30)
    held[2, :40] = True
    values[2, :10] = 10.0
    held[3, :] = True
    values[3, :] = rng.standard_normal(100)
    arrays = lk1.luck_arrays(held, lk1.cell_statistics(values, held))

    first = lk1.resample_moments(arrays, np.arange(0, 40))
    second = lk1.resample_moments(arrays, np.arange(10, 40))

    # Days 0 to 39 each once: cell 0 holds 29 of them (absent), cell 1 holds 30 (present), cell 2 holds all 40 and its
    # luck series is not constant (+7.5 on ten days, -2.5 on thirty), cell 3 holds 40.
    assert first.count.tolist() == [29.0, 30.0, 40.0, 40.0]
    assert first.present.tolist() == [False, True, True, True]
    assert int(first.present.sum()) == 3
    assert np.isnan(first.mean[0]) and np.isnan(first.se[0])
    # Days 10 to 39 each once: cell 2 holds 30 of them and all with the luck value -2.5, so its sum of squares is
    # 30 * 6.25 = 187.5 and total * total / count = 75 * 75 / 30 = 187.5, a variance of zero.
    # Cells 0 and 1 hold 19 and 20 of those days.
    assert second.count.tolist() == [19.0, 20.0, 30.0, 30.0]
    assert second.present.tolist() == [False, False, False, True]


# 5. The stop rule, exact


def test_the_stop_rule_takes_the_unit_that_ends_nearer_the_target_and_never_splits_a_unit() -> None:
    target = 0.01 * 2808
    # A target of 28.08 cells: the unit of 36 ends 7.92 from it and nothing taken is 28.08 from it, so it is taken.
    assert lk1.stop_rule([36, 3, 3], target) == 1
    # Nine units of 3 reach 27 (1.08 under). The unit of 36 would reach 63 (34.92 over), so it is not taken.
    assert lk1.stop_rule([3] * 9 + [36], target) == 9
    # Sizes that land on the target exactly stop there: 4 + 6 = 10, the unit of 5 is not taken.
    assert lk1.stop_rule([4, 6, 5], 10.0) == 2
    # Units that run out stop the walk.
    assert lk1.stop_rule([2, 2], 10.0) == 2
    # A tie is taken: 4 is 2 over 2.0 and 0 taken is 2 under it.
    assert lk1.stop_rule([4, 1], 2.0) == 1
    # A target of zero takes nothing, and a unit of 1 against 0.3 is further (0.7) than nothing (0.3).
    assert lk1.stop_rule([1, 1, 1], 0.0) == 0
    assert lk1.stop_rule([1, 1, 1], 0.3) == 0


def test_an_edge_set_is_made_of_whole_units_in_the_order_of_the_permutation() -> None:
    unit_of_cell = np.array([0, 0, 0, 1, 1, 2, 2, 2, 2, 3])  # unit sizes 3, 2, 4, 1

    masks = lk1.edge_masks(unit_of_cell, [np.array([1, 3, 0, 2])], (0.5,))

    # Order of sizes 2, 1, 3, 4 and a target of 5.0: 2 is taken, 3 is taken, then 3 would reach 6 (1 over) against
    # 3 taken (2 under), so it is taken too and the walk stops. Units 1, 3 and 0 are taken: cells 0 to 4 and 9.
    assert masks[0.5][0].tolist() == [True, True, True, True, True, False, False, False, False, True]
    with pytest.raises(scan.ScanError, match="number of units"):
        lk1.edge_masks(unit_of_cell, [np.array([0, 1, 2])], (0.5,))


# 6. The edge sets nest, and do not depend on the block length


def test_the_edge_set_at_a_smaller_share_is_inside_the_one_at_a_larger_share_in_every_resample() -> None:
    sizes = np.random.default_rng(43_006).integers(1, 12, size=30)
    unit_of_cell = np.repeat(np.arange(30), sizes)
    permutations = lk1.draw_permutations(30, np.random.default_rng(43_061), 25)

    masks = lk1.edge_masks(unit_of_cell, permutations, (0.01, 0.05, 0.20))

    for small, large in ((0.01, 0.05), (0.05, 0.20)):
        assert bool(np.all(~masks[small] | masks[large]))
    assert masks[0.20].any()
    assert masks[0.20].shape == (25, len(unit_of_cell))


def test_the_edge_sets_do_not_depend_on_the_block_length() -> None:
    values = np.random.default_rng(43_061).normal(0.0, 1.0, (40, 120))
    group = np.repeat(np.arange(10), 4)

    one = small_reading(make_panel(values, group=group), mean_blocks=(20.0, 60.0))
    other = small_reading(make_panel(values, group=group), mean_blocks=(5.0, 7.0))

    assert one["part2"]["reached"] == other["part2"]["reached"]
    assert list(other["part1"]) == ["5", "7"]


# 7. The shifts of a world


def test_in_a_world_an_edge_cell_gets_the_annual_shift_and_another_cell_none_or_its_negative_mean() -> None:
    sd = np.array([0.02, 0.04, 0.05])
    mean = np.array([[0.001, 0.002, 0.003]])
    se = np.array([[0.01, 0.02, 0.03]])
    edge = np.array([[True, False, False]])
    actual_mean = np.array([0.0, -0.01, 0.03])

    shift = lk1.edge_shifts(sd, 1.5)
    at_zero = lk1.shifted_t(mean, se, edge, shift, lk1.other_shifts(actual_mean, "restAtZero"))
    as_seen = lk1.shifted_t(mean, se, edge, shift, lk1.other_shifts(actual_mean, "restAsSeen"))

    # The edge cell: 1.5 * 0.02 / sqrt(365) = 0.03 / 19.104973 = 0.0015702, so t = (0.001 + 0.0015702) / 0.01 = 0.25702.
    expected_edge = (0.001 + 1.5 * 0.02 / math.sqrt(365.0)) / 0.01
    assert shift[0] == pytest.approx(1.5 * 0.02 / math.sqrt(365.0), abs=1e-15)
    assert at_zero[0, 0] == pytest.approx(expected_edge, abs=1e-12)
    assert as_seen[0, 0] == pytest.approx(expected_edge, abs=1e-12)
    # Another cell under restAtZero: 0.002 / 0.02 = 0.1 and 0.003 / 0.03 = 0.1.
    assert at_zero[0, 1:].tolist() == pytest.approx([0.1, 0.1], abs=1e-12)
    # Under restAsSeen the cell with the mean -0.01 gets (0.002 - 0.01) / 0.02 = -0.4 and the one with +0.03 gets 0.
    assert as_seen[0, 1:].tolist() == pytest.approx([-0.4, 0.1], abs=1e-12)
    with pytest.raises(scan.ScanError, match="version"):
        lk1.other_shifts(actual_mean, "restAtOne")


def test_the_judged_summary_under_rest_as_seen_never_exceeds_the_one_under_rest_at_zero() -> None:
    rng = np.random.default_rng(43_007)
    index = lk1.SUMMARIES.index(lk1.JUDGED)
    for _ in range(5):
        mean = rng.normal(0.0, 0.01, 300)
        se = rng.uniform(0.005, 0.02, 300)
        luck_t = rng.normal(0.0, 1.0, 300)
        as_seen = luck_t + np.minimum(mean, 0.0) / se

        seen_summary, zero_summary = lk1.summarise(as_seen), lk1.summarise(luck_t)

        assert bool(np.all(seen_summary <= zero_summary + 1e-12))
        assert seen_summary[index] <= zero_summary[index] + 1e-12


# 8 and 9. Noise and a planted edge


def test_on_ten_pure_noise_panels_the_luck_shares_sit_near_one_half_and_few_panels_are_above_luck() -> None:
    panels = [
        make_panel(np.random.default_rng(43_081).standard_normal((200, 600))),
        make_panel(np.random.default_rng(43_082).standard_normal((200, 600))),
        make_panel(np.random.default_rng(43_083).standard_normal((200, 600))),
        make_panel(np.random.default_rng(43_084).standard_normal((200, 600))),
        make_panel(np.random.default_rng(43_085).standard_normal((200, 600))),
        make_panel(np.random.default_rng(43_086).standard_normal((200, 600))),
        make_panel(np.random.default_rng(43_087).standard_normal((200, 600))),
        make_panel(np.random.default_rng(43_088).standard_normal((200, 600))),
        make_panel(np.random.default_rng(43_089).standard_normal((200, 600))),
        make_panel(np.random.default_rng(43_090).standard_normal((200, 600))),
    ]

    results = [small_reading(panel, part1=200, part2=2) for panel in panels]

    # Under luck a luck share is about uniform, so the mean of ten has a standard deviation of about 0.09 (0.29 over the
    # square root of ten) and the band 0.2 to 0.8 is about 3.3 of them wide on each side. The panel is above luck when
    # the luck share of p99 is under 0.05 at both block lengths: about one panel in twenty or fewer.
    assert len(results) == 10
    for key in ("20", "60"):
        for name in ("p50", "p99"):
            shares = [result["part1"][key]["all"]["summaries"][name]["luckShare"] for result in results]
            assert 0.2 <= sum(shares) / 10 <= 0.8, (key, name)
    assert sum(1 for result in results if result["verdicts"]["aboveLuck"]) <= 2


def test_a_planted_edge_in_twenty_cells_is_noticed_by_the_99th_percentile_and_the_maximum() -> None:
    rng = np.random.default_rng(43_009)
    values = rng.standard_normal((200, 600))
    values[:20] += 0.15

    result = small_reading(make_panel(values), part1=200, part2=40)

    for key in ("20", "60"):
        summaries = result["part1"][key]["all"]["summaries"]
        assert summaries["p99"]["luckShare"] <= 0.02
        assert summaries["max"]["luckShare"] <= 0.02
    assert result["verdicts"]["aboveLuck"] is True


def with_planted_edge(values: np.ndarray) -> np.ndarray:
    """The values with 0.15 added to the first twenty cells."""
    values[:20] += 0.15
    return values


def test_a_planted_edge_is_noticed_in_at_least_nine_of_ten_panels() -> None:
    panels = [
        make_panel(with_planted_edge(np.random.default_rng(43_091).standard_normal((200, 600)))),
        make_panel(with_planted_edge(np.random.default_rng(43_092).standard_normal((200, 600)))),
        make_panel(with_planted_edge(np.random.default_rng(43_093).standard_normal((200, 600)))),
        make_panel(with_planted_edge(np.random.default_rng(43_094).standard_normal((200, 600)))),
        make_panel(with_planted_edge(np.random.default_rng(43_095).standard_normal((200, 600)))),
        make_panel(with_planted_edge(np.random.default_rng(43_096).standard_normal((200, 600)))),
        make_panel(with_planted_edge(np.random.default_rng(43_097).standard_normal((200, 600)))),
        make_panel(with_planted_edge(np.random.default_rng(43_098).standard_normal((200, 600)))),
        make_panel(with_planted_edge(np.random.default_rng(43_099).standard_normal((200, 600)))),
        make_panel(with_planted_edge(np.random.default_rng(43_100).standard_normal((200, 600)))),
    ]

    results = [small_reading(panel, part1=200, part2=2) for panel in panels]

    # An edge of 0.15 standard deviations a day over 600 days is a t of about 3.7 in each of 20 cells, far above the
    # 99th percentile of 200 luck cells, so the expected rate is near one.
    assert len(results) == 10
    assert sum(1 for result in results if result["verdicts"]["aboveLuck"]) >= 9


# 10. Worlds against noise


def test_a_world_with_a_strong_edge_is_ruled_out_by_the_group_draw_and_not_when_the_family_draw_cannot_place_it() -> (
    None
):
    rng = np.random.default_rng(43_010)
    family = np.r_[np.zeros(110, dtype=np.int64), np.ones(90, dtype=np.int64)]
    panel = make_panel(rng.standard_normal((200, 600)), family=family)

    result = small_reading(panel, part1=100, part2=50)

    q = result["part2"]["q"]
    group_q = [q["group"]["0.2"]["1.5"]["restAsSeen"][key]["all"]["p99"] for key in ("20", "60")]
    assert all(value < 0.05 for value in group_q)
    # Families of 110 and 90 cells against a target of 40: the first unit of either ends 70 or 50 cells over, further
    # than nothing (40), so the family draw never gives an edge set and its world is the noise itself.
    assert result["part2"]["reached"]["family"]["0.2"] == {"min": 0.0, "median": 0.0, "max": 0.0}
    assert result["part2"]["reached"]["group"]["0.2"] == {"min": 0.2, "median": 0.2, "max": 0.2}
    assert lk1.rule_out(group_q, None) is True
    assert result["verdicts"]["ruledOut"]["0.2"]["1.5"] is False
    assert list(result["verdicts"]["ruledOut"]) == ["0.01", "0.05", "0.2"]
    assert list(result["verdicts"]["ruledOut"]["0.2"]) == ["0.5", "1.0", "1.5"]


def test_rule_out_needs_the_group_q_under_the_level_at_every_block_and_the_family_q_too_when_given() -> None:
    assert lk1.rule_out([0.01, 0.02], None) is True
    assert lk1.rule_out([0.01, 0.06], None) is False
    assert lk1.rule_out([0.05, 0.01], None) is False
    assert lk1.rule_out([0.01, 0.02], [0.01, 0.02]) is True
    assert lk1.rule_out([0.01, 0.02], [0.5, 0.01]) is False


# 11. Power


def test_power_counts_the_resamples_above_both_thresholds_and_the_stated_power_is_the_smaller() -> None:
    values = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0])

    # Above 3.5 are 4, 5 and 6: 3 of 6. A value equal to a threshold is not above it.
    assert lk1.power_share(values, (2.5, 3.5)) == 0.5
    assert lk1.power_share(values, (3.5, 2.5)) == 0.5
    assert lk1.power_share(np.array([3.0, 3.0, 3.0, 3.0]), (3.0, 2.0)) == 0.0
    assert lk1.power_share(values, (0.0, 0.5)) == 1.0


def test_power_in_a_reading_is_the_smaller_of_the_block_lengths_and_restasseen_does_not_exceed_restatzero() -> None:
    rng = np.random.default_rng(43_011)
    result = small_reading(make_panel(rng.standard_normal((100, 300))), part1=40, part2=20)

    assert list(result["power"]) == ["0.01", "0.05", "0.2"]
    for share in result["power"].values():
        assert list(share) == ["0.5", "1.0", "1.5"]
        for world in share.values():
            assert list(world) == ["restAtZero", "restAsSeen"]
            for version in world.values():
                assert list(version) == ["20", "60", "powerStated"]
                assert version["powerStated"] == min(version["20"], version["60"])
                assert 0.0 <= version["powerStated"] <= 1.0
            for key in ("20", "60"):
                assert world["restAsSeen"][key] <= world["restAtZero"][key]


@pytest.mark.parametrize(
    ("planted", "expected"),
    [([-1e9, 1e9], 0.0), ([1e9, -1e9], 0.0), ([-1e9, -1e9], 1.0)],
)
def test_power_needs_the_judged_summary_above_both_thresholds_in_a_reading(
    planted: list[float], expected: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel = make_panel(np.random.default_rng(43_111).standard_normal((60, 150)))
    original = lk1.luck_table
    values = iter(planted)
    threshold_calls: list[dict[str, Any]] = []

    def wrapper(*args: Any, **kwargs: Any) -> Any:
        table = original(*args, **kwargs)
        if kwargs["threshold"] is True:
            threshold_calls.append(kwargs)
            table["summaries"]["p99"]["threshold"] = next(values)
        return table

    monkeypatch.setattr(lk1, "luck_table", wrapper)

    result = small_reading(panel)

    # The thresholds are planted in order: the one of block 20, then the one of block 60. A threshold of 1e9 is out of
    # reach of a judged summary and one of -1e9 is always passed, so every figure is 0.0 unless both are low.
    assert len(threshold_calls) == 2
    figures = leaves(result["power"])
    assert len(figures) == 54
    assert all(figure == expected for figure in figures)


def test_the_edge_masks_are_built_once_per_draw_and_serve_both_block_lengths_and_versions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    panel = make_panel(np.random.default_rng(43_062).standard_normal((40, 120)))
    original = lk1.edge_masks
    cells_of_calls: list[int] = []

    def counting(*args: Any, **kwargs: Any) -> Any:
        cells_of_calls.append(len(args[0]))
        return original(*args, **kwargs)

    monkeypatch.setattr(lk1, "edge_masks", counting)

    small_reading(panel)

    assert len(cells_of_calls) == len(lk1.DRAWS) == 3
    assert cells_of_calls == [40, 40, 40]


# 12. Cleared lines


def test_cleared_is_the_mean_over_resamples_of_the_share_of_present_edge_cells_at_or_above_the_line() -> None:
    lines = dict(lk1.LINES)
    assert lines == {"signedItem2": 5.38, "moduleLineM200": 3.48}
    t = np.array(
        [
            [5.5, 1.0, 6.0, 0.0],
            [2.0, 3.0, 9.0, 9.0],
            [lines["moduleLineM200"], 3.0, 4.0, 4.0],
        ]
    )
    edge = np.array([[True, True, False, False], [False] * 4, [True, True, True, False]])
    present = np.array([[True] * 4, [True] * 4, [True, True, False, True]])

    low, low_without = lk1.cleared_mean(t, edge, present, lines["moduleLineM200"])
    high, high_without = lk1.cleared_mean(t, edge, present, lines["signedItem2"])

    # Line 3.48. Resample 0: edge cells 0 and 1 with t 5.5 and 1.0, one of two at or above: 0.5. Resample 1 has no edge
    # cell. Resample 2: cell 2 is not present, edge cells 0 and 1 with t 3.48 (at the line) and 3.0: 0.5. Mean 0.5.
    # Line 5.38. Resample 0: 5.5 only: 0.5. Resample 2: none: 0.0. Mean 0.25. One resample has no edge cell.
    assert low == 0.5 and low_without == 1
    assert high == 0.25 and high_without == 1
    none, all_without = lk1.cleared_mean(t, np.zeros((3, 4), dtype=bool), present, 3.48)
    assert none is None and all_without == 3


def test_the_cleared_range_is_the_smaller_and_then_the_larger_of_the_block_lengths() -> None:
    assert lk1.cleared_range([0.4, 0.1]) == [0.1, 0.4]
    assert lk1.cleared_range([0.1, 0.4]) == [0.1, 0.4]
    assert lk1.cleared_range([None, 0.3]) == [0.3, 0.3]
    assert lk1.cleared_range([None, None]) is None


def test_a_reading_with_no_edge_cell_at_a_share_reports_the_resamples_without_one_and_no_share() -> None:
    rng = np.random.default_rng(43_011)
    result = small_reading(make_panel(rng.standard_normal((30, 120))), part1=40, part2=20)

    # 30 cells at a share of 0.01 is a target of 0.3 cell: a unit of one cell is 0.7 over, further than nothing.
    world = result["cleared"]["0.01"]["0.5"]
    assert list(world) == ["20", "60", "clearedRange"]
    assert world["20"]["signedItem2"] == {"share": None, "resamplesWithoutEdgeCell": 20}
    assert world["clearedRange"] == {"signedItem2": None, "moduleLineM200": None}
    # At a share of 0.20 the target is 6 cells and each resample has six edge cells: the range is the blocks' pair.
    shares = result["cleared"]["0.2"]["1.5"]
    for name in ("signedItem2", "moduleLineM200"):
        pair = [shares["20"][name]["share"], shares["60"][name]["share"]]
        assert shares["clearedRange"][name] == [min(pair), max(pair)]
        assert shares["20"][name]["resamplesWithoutEdgeCell"] == 0


# 13. Reached


def test_reached_equals_the_hand_computation_for_fixed_permutations() -> None:
    unit_of_cell = np.array([0, 0, 0, 1, 1, 1, 2, 2, 3, 3])  # sizes 3, 3, 2, 2 of 10 cells
    permutations = [np.array([2, 0, 3, 1]), np.array([1, 3, 0, 2])]

    masks = lk1.edge_masks(unit_of_cell, permutations, (0.05, 0.20, 0.50))

    # First order, sizes 2, 3, 2, 3. Share 0.05 (target 0.5): a unit of 2 is 1.5 over, further than 0.5 under: none.
    # Share 0.20 (target 2): the unit of 2 lands on it: 2 cells, unit 2 (cells 6 and 7).
    # Share 0.50 (target 5): 2 then 3.
    # Second order, sizes 3, 2, 3, 2. Share 0.05: none. Share 0.20: 3 is 1 over, nearer than 2 under: 3 cells.
    # Share 0.50: 3, then 2 lands on 5.
    assert masks[0.05].sum(axis=1).tolist() == [0, 0]
    assert masks[0.20].sum(axis=1).tolist() == [2, 3]
    assert masks[0.50].sum(axis=1).tolist() == [5, 5]
    assert np.flatnonzero(masks[0.20][0]).tolist() == [6, 7]
    assert lk1.reached_figures(masks[0.05]) == {"min": 0.0, "median": 0.0, "max": 0.0}
    got = lk1.reached_figures(masks[0.20])
    assert got["min"] == pytest.approx(0.2, abs=1e-12)
    assert got["median"] == pytest.approx(0.25, abs=1e-12)
    assert got["max"] == pytest.approx(0.3, abs=1e-12)
    assert lk1.reached_figures(masks[0.50]) == {"min": 0.5, "median": 0.5, "max": 0.5}


# 14. Determinism


def test_the_same_seeds_give_the_same_result_twice_and_another_seed_gives_another() -> None:
    values = np.random.default_rng(43_012).standard_normal((60, 150))
    panel = make_panel(values, group=np.repeat(np.arange(15), 4))

    one = lk1.reading(
        panel,
        day_seed=43_141,
        group_seed=43_142,
        cell_seed=43_143,
        family_seed=43_144,
        part1_resamples=40,
        part2_resamples=20,
    )
    again = lk1.reading(
        panel,
        day_seed=43_141,
        group_seed=43_142,
        cell_seed=43_143,
        family_seed=43_144,
        part1_resamples=40,
        part2_resamples=20,
    )
    other_day = lk1.reading(
        panel,
        day_seed=43_145,
        group_seed=43_142,
        cell_seed=43_143,
        family_seed=43_144,
        part1_resamples=40,
        part2_resamples=20,
    )
    other_group = lk1.reading(
        panel,
        day_seed=43_141,
        group_seed=43_146,
        cell_seed=43_143,
        family_seed=43_144,
        part1_resamples=40,
        part2_resamples=20,
    )

    assert one == again
    assert other_day["part1"] != one["part1"]
    assert other_group["part2"]["q"]["group"] != one["part2"]["q"]["group"]
    assert other_group["part1"] == one["part1"]


# 15. The keys and the strings


def test_the_keys_of_the_result_are_literal_lists_and_the_part_3_keys_hold_no_verdict() -> None:
    rng = np.random.default_rng(43_013)
    books = make_books(rng.standard_normal((6, 150)), study=[0, 0, 0, 1, 1, 1], studies=TWO_STUDIES)
    panel = make_panel(rng.standard_normal((30, 150)), study=np.arange(30) % 2, studies=TWO_STUDIES, books=books)

    result = small_reading(panel)

    assert list(result) == RESULT_KEYS
    assert list(result["used"]) == USED_KEYS
    assert result["used"] == {"part1Resamples": 40, "part2Resamples": 20, "meanBlocks": [20.0, 60.0]}
    assert list(result["part1"]) == ["20", "60"]
    one_set = result["part1"]["20"]["all"]
    assert list(result["part1"]["20"]) == ["all"]
    assert list(one_set) == SET_KEYS
    assert list(one_set["presentCells"]) == PRESENT_KEYS
    assert list(one_set["summaries"]) == SUMMARY_KEYS
    assert list(one_set["summaries"]["p50"]) == SUMMARY_FIELDS
    assert list(one_set["summaries"]["p99"]) == [*SUMMARY_FIELDS, "threshold"]
    assert one_set["presentCells"] == {"min": 30, "median": 30.0, "max": 30}
    assert list(result["part2"]) == PART2_KEYS
    assert list(result["part2"]["reached"]) == ["group", "cell", "family"]
    assert list(result["part2"]["reached"]["group"]) == ["0.01", "0.05", "0.2"]
    assert list(result["part2"]["reached"]["family"]) == ["0.2"]
    assert list(result["part2"]["reached"]["cell"]["0.05"]) == PRESENT_KEYS
    q = result["part2"]["q"]
    assert list(q) == ["group", "cell", "family"]
    assert list(q["group"]) == ["0.01", "0.05", "0.2"] and list(q["family"]) == ["0.2"]
    assert list(q["group"]["0.05"]) == ["0.5", "1.0", "1.5"]
    assert list(q["group"]["0.05"]["1.0"]) == ["restAtZero", "restAsSeen"]
    assert list(q["group"]["0.05"]["1.0"]["restAsSeen"]) == ["20", "60"]
    assert list(q["group"]["0.05"]["1.0"]["restAsSeen"]["20"]) == ["all"]
    assert list(q["group"]["0.05"]["1.0"]["restAsSeen"]["20"]["all"]) == SUMMARY_KEYS
    assert list(result["verdicts"]) == VERDICT_KEYS
    assert list(result["part3"]) == PART3_KEYS
    assert list(result["part3"]["blocks"]) == ["20", "60"]
    assert list(result["part3"]["blocks"]["20"]) == ["books"]
    assert list(result["part3"]["blocks"]["20"]["books"]["summaries"]["p99"]) == SUMMARY_FIELDS
    assert result["notes"] == []
    for leaf in leaves(result):
        assert leaf is None or type(leaf) in (int, float, str, bool)
    assert json.dumps(result, allow_nan=False)


def _report_of(panel: lk1.Panel) -> dict[str, Any]:
    result = small_reading(panel)
    seeds = {"day": 43_900, "group": 43_901, "cell": 43_902, "family": 43_903}
    return lk1.build_report(panel, result, seeds=seeds)


def test_the_report_has_its_keys_in_order_serialises_and_holds_no_record_id_family_name_or_parameter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    panel, _ = registry_panel(monkeypatch, np.random.default_rng(43_014))
    names = ["zz-secret-id", "zz-secret-family"]
    books = make_books(
        np.random.default_rng(43_014).standard_normal((7, len(panel.days))),
        study=[0, 0, 0, 0, 1, 1, 1],
        studies=panel.studies,
    )

    report = _report_of(dataclasses.replace(panel, books=books))

    assert list(report) == REPORT_KEYS
    assert report["mark"] == "SANDBOX, exploration, no claim" and report["what"] == "LK1, whole-set luck reading"
    assert report["briefSha256"] == "eff608d65b497a4000c07dc1d446afdfa5ea4bb933593c62512237fe5f5d9ca3"
    assert list(report["parameters"]) == PARAMETER_KEYS
    assert list(report["dayCounts"]) == DAY_COUNT_KEYS
    assert report["notes"] == NOTES
    assert report["part3"] is not None and list(report["part3"]) == PART3_KEYS
    assert list(report["cells"]) == [*panel.studies, "all"]
    assert report["cells"] == {"zz_study_a": 3, "zz_study_b": 2, "all": 5}
    assert report["shareOfLargestStudy"] == pytest.approx(3 / 5, abs=1e-12)
    # The hand registry has no study named for X1, so the share of X1 is no value, in the report and in Part 3.
    assert report["shareOfX1"] is None and report["part3"]["shareOfX1"] is None
    assert report["days"] == 310
    assert json.dumps(report, allow_nan=False)
    for text in strings_of(report):
        assert not any(name in text for name in names)
        assert "31337" not in text
    for leaf in leaves(report):
        assert leaf is None or type(leaf) in (int, float, str, bool)
        assert not isinstance(leaf, float) or math.isfinite(leaf)


# 16. The loader on the cut X1 run


def _run_id(out_root: Path) -> str:
    return sx._run_dir(out_root).name


def _is_ok(days: np.ndarray, values: np.ndarray, floor: int) -> bool:
    return len(days) >= floor and bool(np.all(np.isfinite(values))) and values.max() != values.min()


def test_load_panel_on_the_cut_x1_run_holds_the_cells_of_load_series_with_the_codes_of_the_registry(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lk1, "MIN_DAYS", 100)
    run_id = _run_id(root)
    kept, skipped = a3.load_series(root, STUDY, run_id)

    panel = lk1.load_panel(root, {STUDY: run_id})

    registered = [cell for cell in scan.STUDIES[STUDY].cells if cell.record_id in kept]
    entered = [
        cell for cell in registered if _is_ok(kept[cell.record_id]["days"], kept[cell.record_id]["drift_free"], 100)
    ]
    assert len(entered) >= 2 and panel.studies == (STUDY,)
    assert panel.values.shape == (len(entered), len(panel.days)) == panel.held.shape
    assert panel.skipped == {STUDY: skipped}
    assert sum(panel.dropped[STUDY].values()) == len(registered) - len(entered)
    families: dict[str, int] = {}
    groups: dict[tuple[str, int], int] = {}
    for row, cell in enumerate(entered):
        series = kept[cell.record_id]
        assert np.array_equal(panel.days[panel.held[row]], series["days"])
        assert np.array_equal(panel.values[row][panel.held[row]], series["drift_free"])
        assert bool(np.all(panel.values[row][~panel.held[row]] == 0.0))
        assert panel.study[row] == 0
        assert panel.family[row] == families.setdefault(cell.family, len(families))
        assert panel.group[row] == groups.setdefault((cell.family, cell.parameter), len(groups))
    assert panel.days.dtype == np.int64 and bool(np.all(np.diff(panel.days) > 0))


# 17. A day at the end of exploration


def valid_records() -> list[dict[str, Any]]:
    return [{"study": study, "runId": run_id, "cells": []} for study, run_id in lk1.RUN_IDS.items()]


def _command(
    out_root: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    records: list[dict[str, Any]] | None = None,
    report: Path | None = None,
) -> tuple[int, str, str, Path]:
    chosen = valid_records() if records is None else records
    argv = ["--out-root", str(out_root)]
    for position, record in enumerate(chosen):
        path = tmp_path / f"scan-{position}.json"
        path.write_text(json.dumps(record) + "\n", encoding="utf-8")
        argv += ["--scan-json", str(path)]
    target = report if report is not None else tmp_path / "reading.json"
    argv += ["--report", str(target)]
    code = lk1.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err, target


def _refused(code: int, out: str, err: str) -> None:
    assert code == 2 and out == ""
    assert err.startswith("reading refused: ") and err.count("\n") == 1 and err.endswith("\n")


def _must_not_load(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("the run was loaded")


def test_a_series_with_a_day_at_or_after_the_end_of_exploration_is_refused_before_any_figure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fix_seeds(monkeypatch)
    rng = np.random.default_rng(43_017)
    days = EXPLORE_END_MS + (np.arange(300, dtype=np.int64) - 299) * DAY_MS
    late = {"timeframe": "1d", "days": days, "drift_free": rng.standard_normal(300)}
    skipped = dict.fromkeys(a3.SKIP_REASONS, 0)
    monkeypatch.setattr(a3, "load_series", lambda *args, **kwargs: ({"zz-secret-id-late": late}, skipped))
    out_root = tmp_path / "out"
    out_root.mkdir()

    code, out, err, report = _command(out_root, tmp_path, capsys)

    _refused(code, out, err)
    assert err == "reading refused: a day at or after the end of exploration\n"
    assert not report.exists()
    assert int(days[-1]) == EXPLORE_END_MS


def test_days_that_do_not_increase_and_a_series_of_another_length_are_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rng = np.random.default_rng(43_017)
    skipped = dict.fromkeys(a3.SKIP_REASONS, 0)
    repeated = calendar(300)
    repeated[5] = repeated[4]
    series = {"timeframe": "1d", "days": repeated, "drift_free": rng.standard_normal(300)}
    shorter = {"timeframe": "1d", "days": calendar(300), "drift_free": rng.standard_normal(200)}

    for bad, reason in ((series, "increasing"), (shorter, "shape")):
        monkeypatch.setattr(a3, "load_series", lambda *args, bad=bad, **kwargs: ({"zz-id": bad}, skipped))
        with pytest.raises(scan.ScanError, match=reason):
            lk1.load_panel(Path("unused"), {"zz_study": "zz-run"})


def test_a_stored_day_at_the_end_of_exploration_is_refused_and_the_earlier_days_give_their_net() -> None:
    days = calendar(5)
    stored_days = np.concatenate([days, np.array([EXPLORE_END_MS], dtype=np.int64)])
    stored_net = np.array([0.1, 0.2, 0.3, 0.4, 0.5, 0.6])

    with pytest.raises(scan.ScanError, match="end of exploration"):
        lk1._net_on_days(days, stored_days, stored_net)

    assert lk1._net_on_days(days, stored_days[:5], stored_net[:5]).tolist() == [0.1, 0.2, 0.3, 0.4, 0.5]


# 18. The command, success path


def synthetic_panel(rng: np.random.Generator) -> lk1.Panel:
    return make_panel(rng.standard_normal((30, 120)), study=np.arange(30) % 4, studies=tuple(lk1.RUN_IDS))


def test_the_command_writes_a_report_with_mode_600_and_prints_the_path_and_one_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    panel = synthetic_panel(np.random.default_rng(43_018))
    monkeypatch.setattr(lk1, "load_panel", lambda *args, **kwargs: panel)
    monkeypatch.setattr(lk1, "DAY_SEED", 43_181)
    monkeypatch.setattr(lk1, "GROUP_SEED", 43_182)
    monkeypatch.setattr(lk1, "CELL_SEED", 43_183)
    monkeypatch.setattr(lk1, "FAMILY_SEED", 43_184)
    monkeypatch.setattr(lk1, "PART1_RESAMPLES", 40)
    monkeypatch.setattr(lk1, "PART2_RESAMPLES", 20)
    out_root = tmp_path / "out"
    out_root.mkdir()

    code, out, err, report = _command(out_root, tmp_path, capsys)

    assert code == 0 and err == ""
    assert out == f"{report}\nreading written\n"
    assert stat.S_IMODE(report.stat().st_mode) == 0o600
    text = report.read_text(encoding="utf-8")
    payload = json.loads(text)
    assert text.startswith('{\n  "mark": "SANDBOX, exploration, no claim"') and text.endswith("}\n")
    assert list(payload) == REPORT_KEYS
    assert list(payload["parameters"]) == PARAMETER_KEYS
    parameters = payload["parameters"]
    assert (parameters["daySeed"], parameters["groupSeed"], parameters["cellSeed"], parameters["familySeed"]) == (
        43_181,
        43_182,
        43_183,
        43_184,
    )
    assert (parameters["part1Resamples"], parameters["part2Resamples"]) == (40, 20)
    assert payload["runs"] == lk1.RUN_IDS
    assert payload["cells"] == {
        "x1_cross_section": 8,
        "xs2_flow_activity": 8,
        "t1_time_series": 7,
        "c1m_carry_positioning": 7,
        "all": 30,
    }
    assert payload["shareOfX1"] == pytest.approx(8 / 30, abs=1e-12)
    assert payload["part3"] is None and payload["notes"] == [*NOTES, PART3_NOTE]
    assert list(payload["parameters"]["lines"]) == ["signedItem2", "moduleLineM200"]
    for number in (leaf for leaf in leaves(payload["part1"]) if isinstance(leaf, float) and not leaf.is_integer()):
        assert repr(number) not in out and repr(number) not in err


# 19. Refusals


@pytest.mark.parametrize(
    "case",
    [
        "three records",
        "five records",
        "unknown study",
        "duplicate study",
        "other run id",
        "report inside out root",
        "existing report",
    ],
)
def test_a_command_that_is_not_as_declared_is_refused_with_one_line_and_loads_nothing(
    case: str, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fix_seeds(monkeypatch)
    monkeypatch.setattr(lk1, "load_panel", _must_not_load)
    out_root = tmp_path / "out"
    out_root.mkdir()
    records = valid_records()
    report = tmp_path / "reading.json"
    if case == "three records":
        records = records[:3]
    elif case == "five records":
        records = [*records, records[0]]
    elif case == "unknown study":
        records[1] = {**records[1], "study": "m1_atlas"}
    elif case == "duplicate study":
        records[1] = dict(records[0])
    elif case == "other run id":
        records[2] = {**records[2], "runId": "20261213T000000Z-other"}
    elif case == "report inside out root":
        report = out_root / "reading.json"
    else:
        report.write_text("kept\n", encoding="utf-8")

    code, out, err, _ = _command(out_root, tmp_path, capsys, records=records, report=report)

    _refused(code, out, err)
    if case == "existing report":
        assert report.read_text(encoding="utf-8") == "kept\n"
    else:
        assert not report.exists()


# 20. Any other error names its type only


def test_an_unexpected_error_prints_the_type_of_the_error_and_nothing_of_its_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("0.123456")

    fix_seeds(monkeypatch)
    monkeypatch.setattr(lk1, "load_panel", explode)
    out_root = tmp_path / "out"
    out_root.mkdir()

    code, out, err, report = _command(out_root, tmp_path, capsys)

    assert code == 2 and out == ""
    assert err == "reading failed: ValueError\n"
    assert "0.123456" not in out + err and "Traceback" not in out + err
    assert not report.exists()


# 21. Seeds


DRAWING_CALLS = {"default_rng", "RandomState", "seed", "SeedSequence", "Generator"}
SEED_KEYWORDS = ("day_seed", "group_seed", "cell_seed", "family_seed")


def _call_name(call: ast.Call) -> str:
    return str(getattr(call.func, "attr", getattr(call.func, "id", "")))


def _is_seed_literal(node: ast.expr, low: int, high: int) -> bool:
    return isinstance(node, ast.Constant) and type(node.value) is int and low <= node.value <= high


def seed_problems(source: str, low: int, high: int) -> list[str]:
    """Every seed argument of a call that draws must be an integer literal from `low` to `high`: no name, no sum.

    A call of `reading` must carry the four seed keywords as such literals. A call of `permutation` draws from a
    Generator that an earlier scanned call made and has no seed argument of its own. Every keyword whose name ends in
    `_seed` is such a literal, in any call. A call of `day_indices` has four positional arguments and no keyword, and
    its fourth is such a literal. A call of `stationary_bootstrap_indices` has a call of `default_rng` as its third
    argument.
    """
    problems = []
    for call in ast.walk(ast.parse(source)):
        if not isinstance(call, ast.Call):
            continue
        name = _call_name(call)
        for keyword in call.keywords:
            if keyword.arg is not None and keyword.arg.endswith("_seed"):
                if not _is_seed_literal(keyword.value, low, high):
                    problems.append(f"line {keyword.value.lineno}: the keyword {keyword.arg} is not a literal seed")
        if name == "day_indices":
            fourth_is_literal = len(call.args) == 4 and _is_seed_literal(call.args[3], low, high)
            if call.keywords or not fourth_is_literal:
                problems.append(f"line {call.lineno}: day_indices needs four positional arguments and a literal seed")
        if name == "stationary_bootstrap_indices":
            third = call.args[2] if len(call.args) >= 3 else None
            if not (isinstance(third, ast.Call) and _call_name(third) == "default_rng"):
                problems.append(f"line {call.lineno}: the bootstrap needs a call of default_rng as its third argument")
        if name in DRAWING_CALLS:
            arguments = [*call.args, *(keyword.value for keyword in call.keywords)]
        elif name == "reading":
            arguments = [keyword.value for keyword in call.keywords if keyword.arg in SEED_KEYWORDS]
            if len(arguments) != len(SEED_KEYWORDS):
                problems.append(f"line {call.lineno}: reading is called without the four seed keywords")
        else:
            continue
        for argument in arguments:
            literal = isinstance(argument, ast.Constant) and type(argument.value) is int
            if not literal or not low <= argument.value <= high:
                problems.append(f"line {argument.lineno}: the seed of {name} is not a literal from {low} to {high}")
    return problems


def _replaced_lines(function: ast.FunctionDef, low: int, high: int) -> dict[str, int]:
    """The first line of each call that sets one of the four seeds of the command to a literal in range."""
    found: dict[str, int] = {}
    for call in (node for node in ast.walk(function) if isinstance(node, ast.Call)):
        if (
            _call_name(call) == "setattr"
            and len(call.args) == 3
            and isinstance(call.args[0], ast.Name)
            and call.args[0].id == "lk1"
            and isinstance(call.args[1], ast.Constant)
            and call.args[1].value in SEED_NAMES
            and isinstance(call.args[2], ast.Constant)
            and type(call.args[2].value) is int
            and low <= call.args[2].value <= high
        ):
            found[call.args[1].value] = min(found.get(call.args[1].value, call.lineno), call.lineno)
    return found


def command_seed_problems(source: str, low: int, high: int) -> list[str]:
    """Every test that reaches the command (`_command` or `main`) first replaces all four seeds by literals, directly
    or through `fix_seeds`, whose own body does so."""
    functions = {node.name: node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)}
    helper = functions.get("fix_seeds")
    helper_ok = helper is not None and set(_replaced_lines(helper, low, high)) == set(SEED_NAMES)
    problems = []
    for function in functions.values():
        if not function.name.startswith("test_"):
            continue
        calls = [node for node in ast.walk(function) if isinstance(node, ast.Call)]
        reached = [call.lineno for call in calls if _call_name(call) in ("_command", "main")]
        if not reached:
            continue
        direct = _replaced_lines(function, low, high)
        ready = [max(direct.values())] if set(direct) == set(SEED_NAMES) else []
        if helper_ok:
            ready += [call.lineno for call in calls if _call_name(call) == "fix_seeds"]
        if not ready or min(ready) > min(reached):
            problems.append(f"{function.name} reaches the command before it replaces the command's seeds")
    return problems


def int_literals(source: str) -> list[int]:
    return [
        node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Constant) and type(node.value) is int
    ]


def seed_attribute_reads(source: str) -> int:
    """The number of attribute reads of one of the four names of the command's seeds."""
    return sum(1 for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Attribute) and node.attr in SEED_NAMES)


def seed_tuple_problems(source: str) -> list[str]:
    """`COMMAND_SEEDS` may be compared or iterated over, never handed to a call, whole or by subscript or starred."""
    problems = []
    for call in (node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Call)):
        for argument in [*call.args, *(keyword.value for keyword in call.keywords)]:
            held = argument.value if isinstance(argument, ast.Starred) else argument
            held = held.value if isinstance(held, ast.Subscript) else held
            if isinstance(held, ast.Name) and held.id == "COMMAND_SEEDS":
                problems.append(f"line {call.lineno}: COMMAND_SEEDS is an argument of a call")
    return problems


def test_the_four_seeds_of_the_command_are_asserted_here_once_and_this_file_draws_on_its_own_seeds_only() -> None:
    forbidden = set(ab1_declaration.OWN_SEEDS) | set(ab1_declaration.SEEDS_OF_OTHERS)
    source = Path(__file__).read_text(encoding="utf-8")

    assert COMMAND_SEEDS == (20270241, 20270242, 20270243, 20270244)
    for seed in COMMAND_SEEDS:
        assert int_literals(source).count(seed) == 1
    assert seed_problems(source, 43_000, 43_999) == []
    assert {n for n in int_literals(source) if 43_000 <= n <= 43_999}.isdisjoint(forbidden)
    assert "default_rng" in source and "reading(" in source
    # The four seeds of the command are read as attributes in one place only, and that tuple is never an argument.
    assert seed_attribute_reads(source) == 4
    assert seed_tuple_problems(source) == []
    assert seed_attribute_reads("a = (lk1.DAY_SEED, lk1.GROUP_SEED)") == 2
    assert seed_attribute_reads("m.setattr(lk1, 'DAY_SEED', 43_001)") == 0
    for breach in ("f(COMMAND_SEEDS)", "f(COMMAND_SEEDS[0])", "f(x=COMMAND_SEEDS[1])", "f(*COMMAND_SEEDS)"):
        assert seed_tuple_problems(breach) != [], breach
    assert seed_tuple_problems("for s in COMMAND_SEEDS:\n    pass\nassert COMMAND_SEEDS == (1,)\n") == []
    # The scan itself sees a planted breach of the seed keywords, of `day_indices` and of the bootstrap.
    breaches = (
        "lk1.day_indices(80, 20.0, 1, lk1.DAY_SEED)",
        "lk1.day_indices(80, 20.0, 1, day_seed=43_002)",
        "lk1.luck_pass(a, m, block=20.0, day_seed=lk1.DAY_SEED, resamples=4, keep=2)",
        "f(p, day_seed=seed)",
        "stats.stationary_bootstrap_indices(80, 20.0, 43_002)",
        "stats.stationary_bootstrap_indices(80, 20.0, generator)",
    )
    for breach in breaches:
        assert seed_problems(breach, 43_000, 43_999) != [], breach
    clean = (
        "lk1.day_indices(80, 20.0, 1, 43_002)",
        "lk1.luck_pass(a, m, block=20.0, day_seed=43_002, resamples=4, keep=2)",
        "stats.stationary_bootstrap_indices(80, 20.0, np.random.default_rng(43_002))",
    )
    for text in clean:
        assert seed_problems(text, 43_000, 43_999) == [], text
    assert seed_problems("np.random.default_rng(12345)", 43_000, 43_999) != []
    assert seed_problems("np.random.default_rng(seed)", 43_000, 43_999) != []
    assert seed_problems("np.random.default_rng(43_000 + 1)", 43_000, 43_999) != []
    assert seed_problems("np.random.default_rng(42_999)", 43_000, 43_999) != []
    assert seed_problems("np.random.default_rng(43_500)", 43_000, 43_999) == []
    good = (
        "lk1.reading(p, day_seed=43_001, group_seed=43_002, cell_seed=43_003, family_seed=43_004, part1_resamples=40)"
    )
    assert seed_problems(good, 43_000, 43_999) == []
    assert seed_problems("lk1.reading(p, day_seed=43_001, part1_resamples=40)", 43_000, 43_999) != []
    assert seed_problems(good.replace("43_003", "SEED"), 43_000, 43_999) != []
    assert seed_problems(good.replace("43_004", "lk1.FAMILY_SEED"), 43_000, 43_999) != []
    # No test reaches the command with the command's own seeds.
    assert command_seed_problems(source, 43_000, 43_999) == []
    direct = "\n".join(f"    m.setattr(lk1, '{name}', 43_001)" for name in SEED_NAMES)
    helper = "def fix_seeds(m):\n" + direct + "\n"
    assert command_seed_problems("def test_x(m):\n" + direct + "\n    _command(a, b, c)\n", 43_000, 43_999) == []
    assert command_seed_problems("def test_x(m):\n    _command(a, b, c)\n", 43_000, 43_999) != []
    assert command_seed_problems("def test_x(m):\n    lk1.main([])\n" + direct + "\n", 43_000, 43_999) != []
    named = "def test_x(m):\n" + direct.replace("43_001", "SEED") + "\n    _command(a)\n"
    assert command_seed_problems(named, 43_000, 43_999) != []
    assert command_seed_problems(helper + "def test_x(m):\n    fix_seeds(m)\n    _command(a)\n", 43_000, 43_999) == []
    assert command_seed_problems(helper + "def test_x(m):\n    _command(a)\n    fix_seeds(m)\n", 43_000, 43_999) != []
    broken = helper.replace("'FAMILY_SEED', 43_001", "'FAMILY_SEED', SEED")
    assert command_seed_problems(broken + "def test_x(m):\n    fix_seeds(m)\n    _command(a)\n", 43_000, 43_999) != []


def test_the_module_holds_each_seed_once_and_reads_them_in_main_only() -> None:
    source = Path(lk1.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)

    for seed in COMMAND_SEEDS:
        assert int_literals(source).count(seed) == 1
    readers = set()
    for function in (node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)):
        for node in ast.walk(function):
            if isinstance(node, ast.Name) and node.id in SEED_NAMES and isinstance(node.ctx, ast.Load):
                readers.add(function.name)
    assert readers == {"main"}
    for function in (node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)):
        for default in [*function.args.defaults, *function.args.kw_defaults]:
            assert default is None or not any(name in ast.dump(default) for name in SEED_NAMES)


def test_the_constants_of_the_reading_are_the_declared_ones() -> None:
    assert (lk1.MIN_DAYS, lk1.MIN_VALUES, lk1.MEAN_BLOCKS) == (250, 30, (20.0, 60.0))
    assert (lk1.PART1_RESAMPLES, lk1.PART2_RESAMPLES) == (2000, 1000)
    assert (lk1.SHARES, lk1.SHARPES, lk1.FAMILY_SHARES) == ((0.01, 0.05, 0.20), (0.5, 1.0, 1.5), (0.20,))
    assert lk1.PERCENTILES == (1, 5, 10, 25, 50, 75, 90, 95, 99)
    assert list(lk1.SUMMARIES) == SUMMARY_KEYS and lk1.JUDGED == "p99" and lk1.LEVEL == 0.05
    assert lk1.LINES == (("signedItem2", 5.38), ("moduleLineM200", 3.48))
    assert (lk1.MODULE_MIN_CELLS, lk1.DAYS_PER_YEAR) == (300, 365.0)
    assert lk1.VERSIONS == ("restAtZero", "restAsSeen") and lk1.DRAWS == ("group", "cell", "family")
    assert lk1.RUN_IDS == {
        "x1_cross_section": "20261204T001602Z-9321b8f9",
        "xs2_flow_activity": "20261207T201235Z-eb1e978f",
        "t1_time_series": "20261210T023303Z-1daa887a",
        "c1m_carry_positioning": "20261210T052017Z-04a16806",
    }
    assert list(lk1.RUN_IDS) == ["x1_cross_section", "xs2_flow_activity", "t1_time_series", "c1m_carry_positioning"]
    assert list(lk1.BOOK_STUDIES) == ["x1_cross_section", "xs2_flow_activity", "c1m_carry_positioning"]
    assert lk1.BRIEF_SHA256 == "eff608d65b497a4000c07dc1d446afdfa5ea4bb933593c62512237fe5f5d9ca3"
    assert lk1.MARK == "SANDBOX, exploration, no claim"
    assert list(lk1.NOTES) == NOTES and lk1.PART3_LABEL == PART3_LABEL
    # At 2,000 resamples the threshold is the 100th largest value (0-based index 99).
    assert lk1.threshold_index(2000) == 99
    with pytest.raises(scan.ScanError, match="too few resamples"):
        lk1.threshold_index(19)


@pytest.mark.parametrize("resamples", [99, 199, 399])
def test_the_actual_value_exceeds_the_threshold_exactly_when_the_luck_share_is_under_the_level(resamples: int) -> None:
    rng = np.random.default_rng(43_031)
    continuous = rng.normal(0.0, 1.0, (resamples, 12))
    tied = np.round(continuous * 2.0) / 2.0
    counts = np.full(resamples, 5, dtype=np.int64)
    grids = (np.arange(-30, 31) / 10.0, np.arange(-6, 7) * 0.5)

    for sims, grid in zip((continuous, tied), grids, strict=True):
        for value in grid.tolist():
            table = lk1.luck_table(np.full(12, value), sims, counts, threshold=True)
            entry = table["summaries"][lk1.JUDGED]
            assert (value > entry["threshold"]) == (entry["luckShare"] < lk1.LEVEL), (value, resamples)
            assert "threshold" not in table["summaries"]["p50"]
    # The luck share is (1 + the count at or above) / (1 + resamples).
    table = lk1.luck_table(np.full(12, float(continuous[:, 0].max())), continuous, counts, threshold=False)
    assert table["summaries"]["p01"]["luckShare"] == pytest.approx(2.0 / (1 + resamples), abs=1e-15)
    assert "threshold" not in table["summaries"][lk1.JUDGED]


# 22. The reading judges nothing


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


def test_the_command_references_no_name_of_the_scan_that_judges_and_no_word_the_scan_forbids() -> None:
    source = Path(lk1.__file__).read_text(encoding="utf-8")

    assert names_used(source) & FORBIDDEN_NAMES == set()
    assert not any(word in source.lower() for word in scan.FORBIDDEN_WORDS)
    assert source.isascii()
    # The reading itself sees a planted breach.
    assert names_used("scan.evaluate_run(1)") & FORBIDDEN_NAMES == {"evaluate_run"}
    assert names_used("from sandbox.scan import item_3") & FORBIDDEN_NAMES == {"item_3"}
    assert names_used("getattr(scan, 'combine')") & FORBIDDEN_NAMES == {"combine"}
    assert names_used("x = deflated_sharpe(1)") & FORBIDDEN_NAMES == {"deflated_sharpe"}
    assert names_used("run_scan = 1") & FORBIDDEN_NAMES == {"run_scan"}


# 23 to 29. Part 3, the books' own net return


def books_panel(rng: np.random.Generator) -> tuple[lk1.Panel, np.ndarray]:
    """Thirty cells on 150 days in two studies, and twenty book cells (12 of the first study, 8 of the second)."""
    net = rng.normal(0.05, 1.0, (20, 150))
    books = make_books(net, study=[0] * 12 + [1] * 8, studies=TWO_STUDIES)
    panel = make_panel(rng.standard_normal((30, 150)), study=[0] * 15 + [1] * 15, studies=TWO_STUDIES, books=books)
    return panel, net


def test_part_3_holds_the_sets_of_the_books_and_of_each_study_with_enough_book_cells(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lk1, "MODULE_MIN_CELLS", 10)
    panel, net = books_panel(np.random.default_rng(43_023))

    result = small_reading(panel)

    part3 = result["part3"]
    assert list(part3["blocks"]["20"]) == ["books", "x1_cross_section"]
    assert list(part3["blocks"]["60"]) == ["books", "x1_cross_section"]
    assert list(result["part1"]["20"]) == ["all", "x1_cross_section", "xs2_flow_activity"]
    assert part3["cells"] == {"x1_cross_section": 12, "xs2_flow_activity": 8, "all": 20}
    # 12 of the 20 book cells are cells of X1.
    assert part3["shareOfX1"] == pytest.approx(0.6, abs=1e-12)
    t = np.array(direct_t(net))
    expected = np.quantile(t, POINTS, method="linear")
    books_summaries = part3["blocks"]["20"]["books"]["summaries"]
    for name, value in zip(CONTINUOUS[:9], expected, strict=True):
        assert books_summaries[name]["actual"] == pytest.approx(float(value), abs=1e-9)
    assert books_summaries["max"]["actual"] == pytest.approx(float(t.max()), abs=1e-9)
    only_x1 = np.array(direct_t(net[:12]))
    assert part3["blocks"]["60"]["x1_cross_section"]["summaries"]["p50"]["actual"] == pytest.approx(
        float(np.quantile(only_x1, 0.5, method="linear")), abs=1e-9
    )
    assert part3["dropped"] == {
        "x1_cross_section": dict.fromkeys(a3.DROP_REASONS, 0),
        "xs2_flow_activity": dict.fromkeys(a3.DROP_REASONS, 0),
    }
    assert part3["outsideTable"] == {"x1_cross_section": 0, "xs2_flow_activity": 0}


def test_part_3_draws_the_same_day_positions_as_part_1_for_the_same_seed_and_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    panel, _ = books_panel(np.random.default_rng(43_023))
    original = lk1.day_indices
    calls: list[tuple[int, float, int, int, list[np.ndarray]]] = []

    def recorder(days: int, block: float, resamples: int, day_seed: int) -> Any:
        drawn = list(original(days, block, resamples, day_seed))
        calls.append((days, block, resamples, day_seed, drawn))
        return iter(drawn)

    monkeypatch.setattr(lk1, "day_indices", recorder)

    small_reading(panel)

    # Part 1 draws the two block lengths, then Part 3 draws them again.
    assert len(calls) == 4
    for first, second in zip(calls[:2], calls[2:], strict=True):
        assert first[:4] == second[:4] == (150, first[1], 40, 43_900)
        assert len(first[4]) == len(second[4]) == 40
        assert all(np.array_equal(a, b) for a, b in zip(first[4], second[4], strict=True))
    assert [call[1] for call in calls] == [20.0, 60.0, 20.0, 60.0]


def test_part_3_forms_no_threshold_verdict_world_power_or_line_and_carries_its_label() -> None:
    panel, _ = books_panel(np.random.default_rng(43_023))

    result = small_reading(panel)

    assert keys_at_any_depth(result["part3"]).isdisjoint({"threshold", "aboveLuck", "ruledOut", "power", "cleared"})
    assert result["part3"]["label"] == "description, about one in twenty such shares falls under 5 percent by luck"
    assert result["part3"]["label"] == PART3_LABEL
    # The same keys are found in the parts that do form them, so the scan of keys sees them.
    assert {"threshold"} <= keys_at_any_depth(result["part1"])
    assert {"aboveLuck", "ruledOut"} <= keys_at_any_depth(result["verdicts"])


def test_every_per_module_table_carries_the_label_first_and_the_tables_of_all_carry_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lk1, "MODULE_MIN_CELLS", 10)
    panel, _ = books_panel(np.random.default_rng(43_023))
    modules = ["x1_cross_section", "xs2_flow_activity"]

    result = small_reading(panel)

    assert lk1.TABLE_LABEL == PART3_LABEL
    for key in ("20", "60"):
        tables = result["part1"][key]
        assert list(tables) == ["all", *modules]
        assert list(tables["all"]) == SET_KEYS
        for name in modules:
            assert list(tables[name]) == ["label", *SET_KEYS]
            assert tables[name]["label"] == PART3_LABEL
    for draw in lk1.DRAWS:
        world = result["part2"]["q"][draw]["0.2"]["1.5"]["restAsSeen"]
        for key in ("20", "60"):
            assert list(world[key]) == ["all", *modules]
            assert list(world[key]["all"]) == SUMMARY_KEYS
            for name in modules:
                assert list(world[key][name]) == ["label", *SUMMARY_KEYS]
                assert world[key][name]["label"] == PART3_LABEL
    part3 = result["part3"]
    assert part3["label"] == PART3_LABEL
    for key in ("20", "60"):
        tables = part3["blocks"][key]
        assert list(tables) == ["books", "x1_cross_section"]
        for name in tables:
            assert list(tables[name]) == ["label", *SET_KEYS]
            assert tables[name]["label"] == PART3_LABEL
    for part in ("power", "cleared", "verdicts"):
        assert "label" not in keys_at_any_depth(result[part])


def test_part_3_holds_the_day_counts_of_the_book_cells_and_the_report_those_of_the_panel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lk1, "MIN_VALUES", 2)
    values = np.zeros((4, 12))
    held = np.zeros((4, 12), dtype=bool)
    values[0, :] = [1.0, 3.0, 2.0, 5.0, 4.0, 6.0, 5.0, 8.0, 7.0, 9.0, 8.0, 11.0]
    held[0, :] = True
    values[1, 0:10] = [2.0, 1.0, 4.0, 3.0, 6.0, 5.0, 8.0, 7.0, 9.0, 10.0]
    held[1, 0:10] = True
    values[2, 2:10] = [1.0, 4.0, 2.0, 6.0, 3.0, 7.0, 5.0, 9.0]
    held[2, 2:10] = True
    values[3, 3:9] = [2.0, 1.0, 4.0, 3.0, 6.0, 5.0]
    held[3, 3:9] = True
    books = dataclasses.replace(make_books(values, study=[0, 0, 0, 0]), held=held)
    # The cells of the panel are held on all 12 days, the book cells on 12, 10, 8 and 6 of them, so the two day counts
    # differ and a Part 3 that counted the held days of the panel would be seen.
    panel = make_panel(values, books=books)

    report = _report_of(panel)

    # The held days of the four book cells number 12, 10, 8 and 6, so sorted 6, 8, 10, 12. The linear rule puts the
    # percentile p at position 3p: 0.15 gives 6 + 0.15 * 2 = 6.3, 0.75 gives 6 + 0.75 * 2 = 7.5, 1.5 gives
    # 8 + 0.5 * 2 = 9.0, 2.25 gives 10 + 0.25 * 2 = 10.5 and 2.85 gives 10 + 0.85 * 2 = 11.7.
    day = report["part3"]["dayCounts"]
    assert list(day) == DAY_COUNT_KEYS
    assert day["min"] == 6 and day["max"] == 12
    assert [day["p05"], day["p25"], day["p50"], day["p75"], day["p95"]] == pytest.approx(
        [6.3, 7.5, 9.0, 10.5, 11.7], abs=1e-12
    )
    # Every cell of the panel holds 12 days, so each figure of the report's own day counts is 12.
    assert list(report["dayCounts"]) == DAY_COUNT_KEYS
    assert list(report["dayCounts"].values()) == [12, 12.0, 12.0, 12.0, 12.0, 12.0, 12]


def drift_panel(rng: np.random.Generator) -> lk1.Panel:
    """150 book cells on 400 days with a common drift of 0.2, and the judged series less their common twin."""
    net = 0.2 + rng.standard_normal((150, 400))
    judged = net - net.mean(axis=0)
    return make_panel(judged, books=make_books(net, study=np.zeros(150)))


def test_a_common_positive_drift_in_the_books_is_seen_in_part_3_and_not_in_the_series_less_their_common_twin() -> None:
    panels = [
        drift_panel(np.random.default_rng(43_026)),
        drift_panel(np.random.default_rng(43_261)),
        drift_panel(np.random.default_rng(43_262)),
    ]

    results = [small_reading(panel, part1=100, part2=20) for panel in panels]

    # Part 3 sees the drift in all three panels. The series less their common twin are a luck event for the verdict,
    # with a chance of about one in twenty in each panel, so it is false in at least two of the three.
    assert len(results) == 3
    for result in results:
        for key in ("20", "60"):
            assert result["part3"]["blocks"][key]["books"]["summaries"]["p99"]["luckShare"] <= 0.02
    assert sum(1 for result in results if result["verdicts"]["aboveLuck"] is False) >= 2


def test_a_book_cell_with_a_day_outside_the_table_is_left_out_and_counted_and_the_floors_come_first() -> None:
    rng = np.random.default_rng(43_028)
    table = calendar(300)
    flat = np.full(300, 0.25)
    with_nan = rng.standard_normal(300)
    with_nan[5] = np.nan
    candidates = [
        (0, calendar(300), rng.standard_normal(300)),
        (0, calendar(300, 10), rng.standard_normal(300)),
        (1, calendar(100), rng.standard_normal(100)),
        (1, calendar(100, 400), rng.standard_normal(100)),
        (1, calendar(300), flat),
        (0, calendar(300), with_nan),
    ]

    books = lk1.build_books(candidates, table, ("a", "b"))

    # Candidate 1 holds days 10 to 309 and the table ends at day 299: it is outside. Candidate 3 is short and also
    # outside: the floor is counted first. Candidate 2 is short, 4 is constant and 5 holds a NaN.
    assert books.values.shape == (1, 300) and books.held.shape == (1, 300) and bool(books.held.all())
    assert books.study.tolist() == [0]
    assert books.values[0].tolist() == candidates[0][2].tolist()
    assert books.outside_table == {"a": 1, "b": 0}
    assert books.dropped == {
        "a": {"short": 0, "not finite": 1, "no variance": 0},
        "b": {"short": 2, "not finite": 0, "no variance": 1},
    }


def test_fewer_than_two_book_cells_give_no_part_3_and_a_note() -> None:
    rng = np.random.default_rng(43_028)
    one = make_panel(rng.standard_normal((30, 150)), books=make_books(rng.standard_normal((1, 150)), study=[0]))
    none = make_panel(rng.standard_normal((30, 150)))
    empty = dataclasses.replace(none, books=make_books(np.empty((0, 150)), study=[]))

    for panel in (one, none, empty):
        result = small_reading(panel)
        assert result["part3"] is None
        assert result["notes"] == [PART3_NOTE]
        report = lk1.build_report(
            panel, result, seeds={"day": 43_900, "group": 43_901, "cell": 43_902, "family": 43_903}
        )
        assert report["part3"] is None and report["notes"] == [*NOTES, PART3_NOTE]
        assert json.dumps(report, allow_nan=False)


# 27. The loader on the cut X1 run, books


def test_load_panel_on_the_cut_x1_run_holds_the_stored_net_of_every_kept_cell_on_the_judged_days(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lk1, "MIN_DAYS", 100)
    run_id = _run_id(root)
    kept, _ = a3.load_series(root, STUDY, run_id)

    panel = lk1.load_panel(root, {STUDY: run_id})

    books = panel.books
    assert books is not None and len(books.values) == len(kept) >= 2
    assert books.study.tolist() == [0] * len(kept)
    assert books.dropped == {STUDY: {"short": 0, "not finite": 0, "no variance": 0}}
    assert books.outside_table == {STUDY: 0}
    run_dir = sx._run_dir(root)
    differs = False
    for row, (record_id, series) in enumerate(kept.items()):
        stored = pq.read_table(
            run_dir / "daily.parquet", columns=["day", "net"], filters=[("cell", "=", record_id)]
        ).to_pandas()
        stored_days = stored["day"].to_numpy(dtype=np.int64)
        stored_net = stored["net"].to_numpy(dtype=np.float64)
        order = np.argsort(stored_days)
        at = np.searchsorted(stored_days[order], series["days"])
        expected = stored_net[order][at]
        assert np.array_equal(stored_days[order][at], series["days"])
        assert np.array_equal(panel.days[books.held[row]], series["days"])
        assert np.array_equal(books.values[row][books.held[row]], expected)
        differs = differs or not np.array_equal(expected, series["drift_free"])
    assert differs


def test_a_stored_file_that_lacks_a_judged_day_is_refused_by_the_command_with_one_line(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fix_seeds(monkeypatch)
    run_id = _run_id(root)
    monkeypatch.setattr(lk1, "RUN_IDS", {STUDY: run_id})
    monkeypatch.setattr(lk1, "MIN_DAYS", 100)
    real = lk1.read_stored_net

    def drop_the_first_day(*args: Any, **kwargs: Any) -> Any:
        return {record_id: (days[1:], net[1:]) for record_id, (days, net) in real(*args, **kwargs).items()}

    monkeypatch.setattr(lk1, "read_stored_net", drop_the_first_day)

    code, out, err, report = _command(root, tmp_path, capsys, records=[{"study": STUDY, "runId": run_id}])

    _refused(code, out, err)
    assert err == "reading refused: a judged day has no stored net\n"
    assert not report.exists()


# 30. The base order of the units, on a hand registry


def registry_panel(
    monkeypatch: pytest.MonkeyPatch, rng: np.random.Generator
) -> tuple[lk1.Panel, dict[str, dict[str, dict[str, Any]]]]:
    """Two studies on a hand registry. Study A lists a1, a2, a3, a4 and a1 is short, so it does not enter. Study B
    lists b1 and b2 on days shifted by ten. The kept records are handed over in reverse order of the registry."""
    cell = scan.CellSpec
    a_cells = (
        cell("zz-secret-id-a1", "zz-secret-family-1", 31337, "1d", "arm", "base"),
        cell("zz-secret-id-a2", "zz-secret-family-2", 31338, "1d", "arm", "base"),
        cell("zz-secret-id-a3", "zz-secret-family-1", 31337, "1d", "arm", "base"),
        cell("zz-secret-id-a4", "zz-secret-family-2", 31339, "1d", "arm", "base"),
    )
    b_cells = (
        cell("zz-secret-id-b1", "zz-secret-family-1", 31337, "1d", "arm", "base"),
        cell("zz-secret-id-b2", "zz-secret-family-1", 31337, "1d", "arm", "base"),
    )
    monkeypatch.setattr(
        scan,
        "STUDIES",
        {"zz_study_a": SimpleNamespace(cells=a_cells), "zz_study_b": SimpleNamespace(cells=b_cells)},
    )
    kept = {
        "zz_study_a": {
            "zz-secret-id-a1": {"timeframe": "1d", "days": calendar(100), "drift_free": rng.standard_normal(100)},
            "zz-secret-id-a2": {"timeframe": "1d", "days": calendar(300), "drift_free": rng.standard_normal(300)},
            "zz-secret-id-a3": {"timeframe": "1d", "days": calendar(300), "drift_free": rng.standard_normal(300)},
            "zz-secret-id-a4": {"timeframe": "1d", "days": calendar(300), "drift_free": rng.standard_normal(300)},
        },
        "zz_study_b": {
            "zz-secret-id-b1": {"timeframe": "1d", "days": calendar(300, 10), "drift_free": rng.standard_normal(300)},
            "zz-secret-id-b2": {"timeframe": "1d", "days": calendar(300, 10), "drift_free": rng.standard_normal(300)},
        },
    }
    skipped = dict.fromkeys(a3.SKIP_REASONS, 0)
    skipped["no series"] = 2

    def fake_load(out_root: Path, study: str, run_id: str) -> Any:
        return dict(reversed(list(kept[study].items()))), dict(skipped)

    monkeypatch.setattr(a3, "load_series", fake_load)
    panel = lk1.load_panel(Path("unused"), {"zz_study_a": "zz-run-a", "zz_study_b": "zz-run-b"})
    return panel, kept


def test_the_codes_follow_the_first_entered_cell_in_registry_order_and_a_fixed_permutation_picks_the_hand_units(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    panel, kept = registry_panel(monkeypatch, np.random.default_rng(43_030))

    # Entered cells in registry order: a2, a3, a4, b1, b2 (a1 is short). Families of first appearance: (A, family 2) is
    # 0, (A, family 1) is 1, (B, family 1) is 2. Groups: a2 is 0, a3 is 1, a4 is 2, b1 and b2 are 3. With a1 counted
    # first the families 0 and 1 and the groups 0 and 1 would swap.
    assert panel.studies == ("zz_study_a", "zz_study_b")
    assert panel.study.tolist() == [0, 0, 0, 1, 1]
    assert panel.family.tolist() == [0, 1, 0, 2, 2]
    assert panel.group.tolist() == [0, 1, 2, 3, 3]
    assert panel.dropped == {
        "zz_study_a": {"short": 1, "not finite": 0, "no variance": 0},
        "zz_study_b": {"short": 0, "not finite": 0, "no variance": 0},
    }
    assert panel.skipped["zz_study_a"]["no series"] == 2
    assert panel.values.shape == (5, 310) and len(panel.days) == 310
    for row, record_id in enumerate(
        ["zz-secret-id-a2", "zz-secret-id-a3", "zz-secret-id-a4", "zz-secret-id-b1", "zz-secret-id-b2"]
    ):
        series = kept["zz_study_a" if "-a" in record_id else "zz_study_b"][record_id]
        assert np.array_equal(panel.values[row][panel.held[row]], series["drift_free"])
        assert np.array_equal(panel.days[panel.held[row]], series["days"])
    assert panel.held[0].tolist() == [True] * 300 + [False] * 10
    assert panel.held[3].tolist() == [False] * 10 + [True] * 300

    # Unit sizes by group code: 1, 1, 1, 2. N = 5 and a share of 0.4 is a target of 2.0 cells.
    groups = lk1.edge_masks(
        panel.group, [np.array([3, 0, 2, 1]), np.array([1, 2, 0, 3]), np.array([0, 3, 1, 2])], (0.4,)
    )[0.4]
    # Order 3, 0, 2, 1: the unit of 2 lands on the target (cells 3 and 4).
    # Order 1, 2, 0, 3: units 1 and 2 take 2 cells (rows 1 and 2).
    # Order 0, 3, 1, 2: unit 0 takes 1, then the unit of 2 reaches 3, a tie with 1 (1 over, 1 under), so it is taken.
    assert groups.tolist() == [
        [False, False, False, True, True],
        [False, True, True, False, False],
        [True, False, False, True, True],
    ]
    # Family sizes by code: 2, 1, 2. Order 0, 2, 1: family 0 (rows 0 and 2) lands on the target of 2.
    families = lk1.edge_masks(panel.family, [np.array([0, 2, 1])], (0.4,))[0.4]
    assert families.tolist() == [[True, False, True, False, False]]
