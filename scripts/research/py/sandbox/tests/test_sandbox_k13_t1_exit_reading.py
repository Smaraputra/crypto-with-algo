"""Tests for `sandbox.checks.k13_t1_exit_reading`, the descriptive reading of T1's stored trades by exit kind (build
brief 40).

SANDBOX, exploration, no claim. Two kinds of test. The arithmetic (`reading`, `build_report`) runs on cells built here
from hand-made series and from seeded draws, and is compared with values computed in the test. The loader and the
command run on the cut T1 run of `test_sandbox_scan_t1.py`, whose fixtures are imported.

Seeds: 40,000 to 40,999 only, each written out as a literal (no seed is ever the result of an arithmetic operation).
The command's own seed is asserted in one plain comparison and never used by a test: every test that reaches `main`
replaces it first. The map:

    40,001  the entry of the hand-made figures (draws of the filler series)
    40,003  the pooled differences and their interval
    40,004  the interval of one seed, twice
    40,005  the interval of another seed
    40,006  the keys of the result
    40,012  the command on synthetic cells
    40,013  the groups under a least number of entries
    40,014  the differences of exits that hold different days
    40,015  an exit with figures of one cell alone
    40,016  a pair with the difference of one entry alone
"""

from __future__ import annotations

import ast
import json
import stat
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq
import pytest
import test_sandbox_scan_t1 as st1
from test_sandbox_scan_t1 import cut_registry, planted_run, root

from r4 import stats
from sandbox import ab1_declaration, scan, t1_declaration
from sandbox.checks import a3_implied_count as a3
from sandbox.checks import k13_t1_exit_reading as k13
from sandbox.studies import t1_time_series

# The fixtures of the cut T1 run, imported by name so that pytest finds them here (`root` is a fresh copy of the run's
# output root for each test). Naming them once keeps the imports used.
T1_RUN_FIXTURES = (cut_registry, planted_run, root)

DAY_MS = 86_400_000
FIRST_DAY_MS = 19_000 * DAY_MS
STUDY = st1.STUDY
FAST = 50
SKIPPED_KEYS = ["not a trial", "no row", "timeframe not loaded", "no series"]
GROUP_KEYS = ["all", "1h", "4h", "1d"]
EXIT_KEYS = ["t10", "t40", "sig", "tr2", "tr4", "s2sig", "s2tp4", "s2t40"]
PAIR_KEYS = ["sig-t40", "s2sig-s2t40"]
REASON_KEYS = ["time", "signal", "stop", "target", "trail", "end"]
GROUP_FIELDS = ["entries", "incompleteEntries", "byExit", "pairs"]
TABLE_1_KEYS = [
    "entries",
    "trades",
    "meanBarsHeld",
    "medianBarsHeld",
    "heldShare",
    "exitReasons",
    "grossBpsPerDay",
    "costBpsPerDay",
    "netBpsPerDay",
]
TABLE_2_KEYS = ["gross", "cost", "net"]
INTERVAL_KEYS = ["meanBpsPerDay", "lowBpsPerDay", "highBpsPerDay", "days"]
REPORT_KEYS = [
    "mark",
    "what",
    "study",
    "runId",
    "readingPlanSha256",
    "skippedCells",
    "keptCells",
    "declaredEntries",
    "minEntriesPerTable",
    "bootstrap",
    "gross",
    "notes",
    "groups",
]
CELL_KEYS = ["entry", "exit", "timeframe", "days", "f", "c", "coin_bars", "holds", "reasons"]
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


def mean_statistic(values: np.ndarray) -> float:
    return float(np.mean(values))


def make_cell(
    entry: str,
    exit_id: str,
    values: Any,
    costs: Any,
    *,
    timeframe: str = "1d",
    first: int = 0,
    holds: Any = (),
    reasons: Any = (),
    coin_bars: int = 0,
) -> dict[str, Any]:
    """A cell as `reading` takes it: consecutive days from day `first` of the test calendar."""
    f = np.asarray(values, dtype=np.float64)
    days = FIRST_DAY_MS + (first + np.arange(len(f), dtype=np.int64)) * DAY_MS
    return {
        "entry": entry,
        "exit": exit_id,
        "timeframe": timeframe,
        "days": days,
        "f": f,
        "c": np.asarray(costs, dtype=np.float64),
        "coin_bars": coin_bars,
        "holds": np.asarray(holds, dtype=np.int64),
        "reasons": [str(kind) for kind in reasons],
    }


def entry_cells(
    entry: str,
    *,
    timeframe: str = "1d",
    first: int = 0,
    length: int = 5,
    over: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """The eight cells of one entry: flat series of zeros and no trade, except what `over` sets for an exit."""
    over = over or {}
    out = []
    for exit_id in k13.EXITS:
        spec = over.get(exit_id, {})
        values = np.asarray(spec.get("f", np.zeros(length)), dtype=np.float64)
        costs = spec.get("c", np.zeros(len(values)))
        out.append(
            make_cell(
                entry,
                exit_id,
                values,
                costs,
                timeframe=timeframe,
                first=first,
                holds=spec.get("holds", ()),
                reasons=spec.get("reasons", ()),
                coin_bars=spec.get("coin_bars", 0),
            )
        )
    return out


def padded(values: Any, first: int, total: int) -> np.ndarray:
    """`values` on days `first` onwards of a calendar of `total` days, zero elsewhere."""
    out = np.zeros(total)
    out[first : first + len(values)] = values
    return out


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


# 1. Table 1 on hand-made figures


def test_table_1_of_two_exits_equals_the_figures_computed_by_hand() -> None:
    rng = np.random.default_rng(40_001)
    filler = rng.normal(0.0, 0.001, 4)
    cells = entry_cells(
        "hand-entry",
        length=4,
        over={
            "sig": {
                "f": [0.001, -0.002, 0.003, 0.0],
                "c": [0.0001, 0.0002, 0.0001, 0.0],
                "holds": [3, 5, 10],
                "reasons": ["signal", "signal", "end"],
                "coin_bars": 40,
            },
            "t40": {
                "f": [0.002, 0.0, -0.001, 0.001],
                "c": [0.0002, 0.0002, 0.0002, 0.0002],
                "holds": [2, 2, 4, 4],
                "reasons": ["time", "time", "time", "stop"],
                "coin_bars": 20,
            },
            "t10": {"f": filler, "c": filler},
        },
    )

    out = k13.reading(cells, seed=40_001, resamples=FAST)

    sig = out["groups"]["all"]["byExit"]["sig"]
    assert sig["entries"] == 1 and sig["trades"] == 3
    assert sig["meanBarsHeld"] == pytest.approx(6.0, abs=1e-12)
    assert sig["medianBarsHeld"] == pytest.approx(5.0, abs=1e-12)
    assert sig["heldShare"] == pytest.approx(18 / 40, abs=1e-12)
    assert sig["exitReasons"] == pytest.approx(
        {"time": 0.0, "signal": 2 / 3, "stop": 0.0, "target": 0.0, "trail": 0.0, "end": 1 / 3}, abs=1e-12
    )
    assert sig["netBpsPerDay"] == pytest.approx(5.0, abs=1e-9)
    assert sig["costBpsPerDay"] == pytest.approx(1.0, abs=1e-9)
    assert sig["grossBpsPerDay"] == pytest.approx(6.0, abs=1e-9)
    t40 = out["groups"]["all"]["byExit"]["t40"]
    assert t40["entries"] == 1 and t40["trades"] == 4
    assert t40["meanBarsHeld"] == pytest.approx(3.0, abs=1e-12)
    assert t40["medianBarsHeld"] == pytest.approx(3.0, abs=1e-12)
    assert t40["heldShare"] == pytest.approx(12 / 20, abs=1e-12)
    assert t40["exitReasons"] == pytest.approx(
        {"time": 0.75, "signal": 0.0, "stop": 0.25, "target": 0.0, "trail": 0.0, "end": 0.0}, abs=1e-12
    )
    assert t40["netBpsPerDay"] == pytest.approx(5.0, abs=1e-9)
    assert t40["costBpsPerDay"] == pytest.approx(2.0, abs=1e-9)
    assert t40["grossBpsPerDay"] == pytest.approx(7.0, abs=1e-9)
    assert out["groups"]["1d"]["byExit"]["sig"] == sig


# 2. Pooling divides by the number of cells


def test_the_pooled_series_divides_by_the_number_of_cells_with_zero_on_a_missing_day() -> None:
    a = [0.001, 0.002, 0.003, 0.004]
    b = [0.010, 0.020, 0.030, 0.040]
    cells = entry_cells("entry-a", first=0, over={"sig": {"f": a}}) + entry_cells(
        "entry-b", first=2, over={"sig": {"f": b}}
    )

    out = k13.reading(cells, seed=40_002, resamples=FAST)

    pooled = (padded(a, 0, 6) + padded(b, 2, 6)) / 2
    expected = float(np.mean(pooled)) * 10_000.0
    naive = (float(np.mean(a)) + float(np.mean(b))) / 2 * 10_000.0
    row = out["groups"]["all"]["byExit"]["sig"]
    assert row["entries"] == 2
    assert row["netBpsPerDay"] == pytest.approx(expected, abs=1e-9)
    assert row["grossBpsPerDay"] == pytest.approx(expected, abs=1e-9)
    assert abs(expected - naive) > 1.0
    assert out["groups"]["1d"]["byExit"]["sig"] == row


# 3. Table 2 on hand-computed differences


def _random_over(rng: np.random.Generator, length: int) -> dict[str, dict[str, Any]]:
    return {
        exit_id: {"f": rng.normal(0.0, 0.01, length), "c": rng.uniform(0.0, 0.001, length)}
        for exit_id in ("sig", "t40", "s2sig", "s2t40")
    }


def _quantity(over: dict[str, dict[str, Any]], exit_id: str, key: str) -> np.ndarray:
    """The series `key` (`g` before cost, `c` the cost, `f` after cost) of one exit of a set of overrides."""
    f, c = np.asarray(over[exit_id]["f"]), np.asarray(over[exit_id]["c"])
    return {"g": f + c, "c": c, "f": f}[key]


def test_table_2_means_are_the_pooled_differences_and_the_interval_is_the_bootstrap_of_that_series() -> None:
    rng = np.random.default_rng(40_003)
    over_a, over_b = _random_over(rng, 30), _random_over(rng, 30)
    cells = entry_cells("entry-a", first=0, length=30, over=over_a) + entry_cells(
        "entry-b", first=10, length=30, over=over_b
    )

    out = k13.reading(cells, seed=40_003, resamples=FAST)

    for first, second in (("sig", "t40"), ("s2sig", "s2t40")):
        table = out["groups"]["all"]["pairs"][f"{first}-{second}"]
        assert list(table) == TABLE_2_KEYS
        for name, key in (("gross", "g"), ("cost", "c"), ("net", "f")):
            diff_a = _quantity(over_a, first, key) - _quantity(over_a, second, key)
            diff_b = _quantity(over_b, first, key) - _quantity(over_b, second, key)
            pooled = (padded(diff_a, 0, 40) + padded(diff_b, 10, 40)) / 2
            point, low, high = stats.bootstrap_ci(pooled, mean_statistic, FAST, 20.0, 40_003, 0.05)
            row = table[name]
            assert row["days"] == 40
            assert row["meanBpsPerDay"] == pytest.approx(float(np.mean(pooled)) * 10_000.0, abs=1e-9)
            assert row["meanBpsPerDay"] == pytest.approx(point * 10_000.0, abs=1e-9)
            assert row["lowBpsPerDay"] == pytest.approx(low * 10_000.0, abs=1e-9)
            assert row["highBpsPerDay"] == pytest.approx(high * 10_000.0, abs=1e-9)
        assert table["gross"]["meanBpsPerDay"] - table["cost"]["meanBpsPerDay"] == pytest.approx(
            table["net"]["meanBpsPerDay"], abs=1e-9
        )


def test_table_2_takes_the_union_of_the_days_of_the_two_exits_of_an_entry_with_zero_on_a_missing_day() -> None:
    rng = np.random.default_rng(40_014)
    over = _random_over(rng, 30)
    short = {"f": rng.normal(0.0, 0.01, 20), "c": rng.uniform(0.0, 0.001, 20)}
    late = {"f": rng.normal(0.0, 0.01, 30), "c": rng.uniform(0.0, 0.001, 30)}
    cells = [cell for cell in entry_cells("entry-a", length=30, over=over) if cell["exit"] not in ("t40", "s2t40")]
    cells.append(make_cell("entry-a", "t40", short["f"], short["c"], first=5))
    cells.append(make_cell("entry-a", "s2t40", late["f"], late["c"], first=12))

    out = k13.reading(cells, seed=40_014, resamples=FAST)

    pairs = out["groups"]["all"]["pairs"]
    for pair, first, other, start, total in (("sig-t40", "sig", short, 5, 30), ("s2sig-s2t40", "s2sig", late, 12, 42)):
        for name, key in (("gross", "g"), ("cost", "c"), ("net", "f")):
            second = {"g": other["f"] + other["c"], "c": other["c"], "f": other["f"]}[key]
            expected = padded(_quantity(over, first, key), 0, total) - padded(second, start, total)
            point, low, high = stats.bootstrap_ci(expected, mean_statistic, FAST, 20.0, 40_014, 0.05)
            row = pairs[pair][name]
            assert row["days"] == total
            assert row["meanBpsPerDay"] == pytest.approx(float(np.mean(expected)) * 10_000.0, abs=1e-9)
            assert row["meanBpsPerDay"] == pytest.approx(point * 10_000.0, abs=1e-9)
            assert row["lowBpsPerDay"] == pytest.approx(low * 10_000.0, abs=1e-9)
            assert row["highBpsPerDay"] == pytest.approx(high * 10_000.0, abs=1e-9)


# 4. The seed


def test_the_same_seed_gives_the_same_interval_twice_and_another_seed_gives_another() -> None:
    rng = np.random.default_rng(40_004)
    over = _random_over(rng, 150)
    cells = entry_cells("entry-a", length=150, over=over)

    one = k13.reading(cells, seed=40_004, resamples=200)
    again = k13.reading(cells, seed=40_004, resamples=200)
    other = k13.reading(cells, seed=40_005, resamples=200)

    assert one == again
    first, second = one["groups"]["all"]["pairs"]["sig-t40"]["net"], other["groups"]["all"]["pairs"]["sig-t40"]["net"]
    assert first["meanBpsPerDay"] == second["meanBpsPerDay"]
    assert (first["lowBpsPerDay"], first["highBpsPerDay"]) != (second["lowBpsPerDay"], second["highBpsPerDay"])


# 5. Entries above zero


def test_entries_above_zero_counts_the_entries_whose_own_difference_has_a_mean_above_zero() -> None:
    cells = (
        entry_cells(
            "e1",
            over={
                "sig": {"f": np.full(5, 0.002)},
                "t40": {"f": np.full(5, 0.001)},
                "s2t40": {"f": np.full(5, 0.001)},
            },
        )
        + entry_cells(
            "e2",
            over={"t40": {"f": np.full(5, 0.003)}, "s2sig": {"f": np.full(5, 0.002)}},
        )
        + entry_cells(
            "e3",
            over={
                "sig": {"f": np.full(5, 0.004)},
                "t40": {"f": np.zeros(5), "c": np.full(5, 0.005)},
            },
        )
    )

    out = k13.reading(cells, seed=40_006, resamples=FAST)

    first = out["groups"]["all"]["pairs"]["sig-t40"]
    assert first["net"]["entriesAboveZero"] == 2 and first["net"]["entries"] == 3
    assert first["gross"]["entriesAboveZero"] == 1 and first["gross"]["entries"] == 3
    assert "entriesAboveZero" not in first["cost"] and "entries" not in first["cost"]
    second = out["groups"]["all"]["pairs"]["s2sig-s2t40"]
    assert second["net"]["entriesAboveZero"] == 1 and second["net"]["entries"] == 3
    assert second["gross"]["entriesAboveZero"] == 1


# 6 and 7. Incomplete entries, refusals, a group without a complete entry


def _without(cells: list[dict[str, Any]], exit_id: str) -> list[dict[str, Any]]:
    return [cell for cell in cells if cell["exit"] != exit_id]


def test_incomplete_entries_are_left_out_and_counted_per_group_and_a_group_without_one_has_no_tables() -> None:
    cells = (
        entry_cells("whole", timeframe="1d")
        + _without(entry_cells("short-4h", timeframe="4h"), "tr4")
        + _without(entry_cells("short-1h", timeframe="1h"), "t10")
    )

    out = k13.reading(cells, seed=40_006, resamples=FAST)

    groups = out["groups"]
    assert (groups["all"]["entries"], groups["all"]["incompleteEntries"]) == (1, 2)
    assert (groups["1d"]["entries"], groups["1d"]["incompleteEntries"]) == (1, 0)
    for timeframe in ("1h", "4h"):
        assert groups[timeframe] == {"entries": 0, "incompleteEntries": 1, "byExit": {}, "pairs": {}}
    assert all(row["entries"] == 1 for row in groups["all"]["byExit"].values())


def test_a_timeframe_with_one_complete_entry_is_refused_and_so_is_a_reading_with_one_in_all() -> None:
    rng = np.random.default_rng(40_013)
    two = entry_cells("shared-entry", timeframe="1d", over=_random_over(rng, 5)) + entry_cells(
        "other-entry", timeframe="1d", over=_random_over(rng, 5)
    )
    lone = entry_cells("shared-entry", timeframe="4h", over=_random_over(rng, 5))
    alone = entry_cells("alone", over=_random_over(rng, 5))
    skipped = dict.fromkeys(SKIPPED_KEYS, 0)

    out = k13.reading(two, seed=40_013, resamples=FAST, min_entries=2)

    groups = out["groups"]
    for timeframe in ("1h", "4h"):
        assert groups[timeframe] == {"entries": 0, "incompleteEntries": 0, "byExit": {}, "pairs": {}}
    for group in ("all", "1d"):
        assert groups[group]["entries"] == 2
        assert list(groups[group]["byExit"]) == EXIT_KEYS and list(groups[group]["pairs"]) == PAIR_KEYS
        assert all(row["entries"] == 2 for row in groups[group]["byExit"].values())
    # The group `all` of three entries less the group `1d` of two would be the one 4h entry alone.
    with pytest.raises(scan.ScanError, match="a timeframe has too few complete entries"):
        k13.reading(two + lone, seed=40_013, resamples=FAST, min_entries=2)
    with pytest.raises(scan.ScanError, match="a timeframe has too few complete entries"):
        k13.build_report("some_study", "some-run", two + lone, skipped, seed=40_013)
    assert k13.reading(two + lone, seed=40_013, resamples=FAST)["groups"]["4h"]["entries"] == 1
    with pytest.raises(scan.ScanError, match="^too few complete entries"):
        k13.reading(alone, seed=40_013, resamples=FAST, min_entries=2)
    with pytest.raises(scan.ScanError, match="^too few complete entries"):
        k13.build_report("some_study", "some-run", alone, skipped, seed=40_013)
    assert k13.reading(alone, seed=40_013, resamples=FAST)["groups"]["all"]["entries"] == 1
    for bad in (0, -1, True, 1.5):
        with pytest.raises(scan.ScanError, match="least number of entries"):
            k13.reading(two, seed=40_013, resamples=FAST, min_entries=bad)


def test_an_exit_with_figures_of_one_cell_alone_is_refused_whether_they_are_trades_or_daily_values() -> None:
    rng = np.random.default_rng(40_015)
    traded = {"tr2": {"holds": [3, 5], "reasons": ["trail", "time"], "coin_bars": 40}}
    valued = {"tr4": {"f": rng.normal(0.0, 0.01, 5)}}
    costed = {"s2tp4": {"c": rng.uniform(0.0, 0.001, 5)}}
    quiet = entry_cells("quiet-entry")

    for over in (traded, valued, costed):
        one = entry_cells("busy-entry", over=over) + quiet
        with pytest.raises(scan.ScanError, match="figures of too few cells"):
            k13.reading(one, seed=40_015, resamples=FAST, min_entries=2)
        # The same exit with figures of both entries is a pool of two, and with one entry allowed it is shown.
        both = entry_cells("busy-entry", over=over) + entry_cells("second-busy-entry", over=over)
        assert k13.reading(both, seed=40_015, resamples=FAST, min_entries=2)["groups"]["1d"]["entries"] == 2
        assert k13.reading(one, seed=40_015, resamples=FAST)["groups"]["1d"]["entries"] == 2

    row = k13.reading(
        entry_cells("busy-entry", over=traded) + entry_cells("second-busy-entry", over=traded),
        seed=40_015,
        resamples=FAST,
        min_entries=2,
    )["groups"]["all"]["byExit"]["tr2"]
    assert (row["trades"], row["meanBarsHeld"], row["heldShare"]) == (4, 4.0, 16 / 80)
    # A lone cell in one timeframe is refused even when another timeframe would fill the row of `all`.
    mixed = (
        entry_cells("busy-entry", over=traded)
        + quiet
        + entry_cells("busy-entry", timeframe="4h", over=traded)
        + entry_cells("second-busy-entry", timeframe="4h", over=traded)
    )
    with pytest.raises(scan.ScanError, match="figures of too few cells"):
        k13.reading(mixed, seed=40_015, resamples=FAST, min_entries=2)
    # Two entries with no figure at all are shown: every row is the pool of no cell.
    flat = k13.reading(quiet + entry_cells("second-quiet-entry"), seed=40_015, resamples=FAST, min_entries=2)
    assert all(row["trades"] == 0 for row in flat["groups"]["all"]["byExit"].values())
    # One cell with trades only and one with daily values only: each figure of the row would come from one cell.
    split = entry_cells("busy-entry", over=traded) + entry_cells("second-busy-entry", over={"tr2": valued["tr4"]})
    with pytest.raises(scan.ScanError, match="figures of too few cells"):
        k13.reading(split, seed=40_015, resamples=FAST, min_entries=2)
    # A cost in one cell only is refused although both cells of the exit have an after-cost series.
    net_a, net_b = rng.normal(0.0, 0.01, 5), rng.normal(0.0, 0.01, 5)
    lone_cost = entry_cells("busy-entry", over={"tr4": {"f": net_a, "c": np.full(5, 0.0002)}}) + entry_cells(
        "second-busy-entry", over={"tr4": {"f": net_b}}
    )
    with pytest.raises(scan.ScanError, match="figures of too few cells"):
        k13.reading(lone_cost, seed=40_015, resamples=FAST, min_entries=2)


def test_a_pair_whose_difference_comes_from_one_entry_alone_is_refused() -> None:
    rng = np.random.default_rng(40_016)
    first, second, same = rng.normal(0.0, 0.01, 5), rng.normal(0.0, 0.01, 5), rng.normal(0.0, 0.01, 5)
    differs = {"sig": {"f": first}, "t40": {"f": second}}
    cancels = {"sig": {"f": same}, "t40": {"f": same}}

    # Every exit row has two cells with values, but the second entry's two exits are the same series.
    one = entry_cells("moving-entry", over=differs) + entry_cells("still-entry", over=cancels)
    with pytest.raises(scan.ScanError, match="differences of too few entries"):
        k13.reading(one, seed=40_016, resamples=FAST, min_entries=2)
    with pytest.raises(scan.ScanError, match="differences of too few entries"):
        k13.build_report("some_study", "some-run", one, dict.fromkeys(SKIPPED_KEYS, 0), seed=40_016)
    assert k13.reading(one, seed=40_016, resamples=FAST)["groups"]["all"]["pairs"]["sig-t40"]["net"]["entries"] == 2
    # With a difference in both entries the pair is a pool of two, and with none in either it is a pool of none.
    both = entry_cells("moving-entry", over=differs) + entry_cells("second-moving-entry", over=differs)
    pair = k13.reading(both, seed=40_016, resamples=FAST, min_entries=2)["groups"]["all"]["pairs"]["sig-t40"]
    assert pair["net"]["entries"] == 2 and pair["net"]["meanBpsPerDay"] == pytest.approx(
        float(np.mean(first - second)) * 10_000.0, rel=1e-12
    )
    none = entry_cells("still-entry", over=cancels) + entry_cells("second-still-entry", over=cancels)
    flat = k13.reading(none, seed=40_016, resamples=FAST, min_entries=2)["groups"]["all"]["pairs"]["sig-t40"]
    assert flat["net"]["meanBpsPerDay"] == 0.0 and flat["net"]["entriesAboveZero"] == 0


def test_the_report_counts_the_declared_entries_and_the_intervals_it_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(k13, "RESAMPLES", FAST)
    rng = np.random.default_rng(40_013)
    cells = (
        entry_cells("shared-entry", timeframe="1d", over=_random_over(rng, 5))
        + entry_cells("other-entry", timeframe="1d", over=_random_over(rng, 5))
        + entry_cells("shared-entry", timeframe="4h", over=_random_over(rng, 5))
        + entry_cells("other-entry", timeframe="4h", over=_random_over(rng, 5))
    )
    skipped = dict.fromkeys(SKIPPED_KEYS, 0)

    report = k13.build_report("some_study", "some-run", cells, skipped, seed=40_013)

    assert list(report) == REPORT_KEYS
    assert report["declaredEntries"] == {"all": 42, "1h": 14, "4h": 14, "1d": 14}
    assert report["minEntriesPerTable"] == 2 and report["keptCells"] == 32
    # Three groups with tables (all, 4h, 1d), two pairs, three quantities: 18 intervals, not the 24 of a full run.
    assert report["notes"] == [
        "descriptive, no candidate named, no configuration charged",
        "18 intervals at 95% each, not adjusted for their number",
        "bars held are counted in each trade's own timeframe: in the group all they are not elapsed time",
    ]
    assert report["groups"]["1h"] == {"entries": 0, "incompleteEntries": 0, "byExit": {}, "pairs": {}}
    bounds = [
        (row["lowBpsPerDay"], row["highBpsPerDay"])
        for group in report["groups"].values()
        for pair in group["pairs"].values()
        for row in pair.values()
    ]
    assert len(bounds) == 18 and all(low is not None and high is not None and low <= high for low, high in bounds)

    # A pair row on no day holds no interval, and the note counts the intervals that were computed.
    empty = entry_cells("empty-entry", length=0) + entry_cells("second-empty-entry", length=0)
    hollow = k13.build_report("some_study", "some-run", empty, skipped, seed=40_013)
    assert hollow["notes"][1] == "0 intervals at 95% each, not adjusted for their number"
    assert hollow["groups"]["all"]["pairs"]["sig-t40"]["gross"]["lowBpsPerDay"] is None


def test_no_complete_entry_raises_and_so_does_a_duplicate_cell_and_a_cell_that_is_not_as_declared() -> None:
    whole = entry_cells("whole")

    with pytest.raises(scan.ScanError, match="no complete entry"):
        k13.reading(_without(whole, "sig"), seed=40_006, resamples=FAST)
    with pytest.raises(scan.ScanError, match="no complete entry"):
        k13.reading([], seed=40_006, resamples=FAST)
    with pytest.raises(scan.ScanError, match="share an entry"):
        k13.reading([*whole, dict(whole[0])], seed=40_006, resamples=FAST)
    with pytest.raises(scan.ScanError, match="exit that is not"):
        k13.reading([*whole, make_cell("whole", "t99", np.zeros(5), np.zeros(5))], seed=40_006, resamples=FAST)
    with pytest.raises(scan.ScanError, match="timeframe"):
        k13.reading([make_cell("odd", "sig", np.zeros(5), np.zeros(5), timeframe="2h")], seed=40_006, resamples=FAST)
    with pytest.raises(scan.ScanError, match="not finite"):
        broken = [*whole[1:], make_cell("whole", "t10", [0.0, np.nan, 0.0, 0.0, 0.0], np.zeros(5))]
        k13.reading(broken, seed=40_006, resamples=FAST)
    with pytest.raises(scan.ScanError, match="different number"):
        broken = [*whole[1:], make_cell("whole", "t10", np.zeros(5), np.zeros(5), holds=[1, 2], reasons=["time"])]
        k13.reading(broken, seed=40_006, resamples=FAST)
    with pytest.raises(scan.ScanError, match="not one of the six"):
        broken = [*whole[1:], make_cell("whole", "t10", np.zeros(5), np.zeros(5), holds=[1], reasons=["gap"])]
        k13.reading(broken, seed=40_006, resamples=FAST)


# 8. An exit with no trade


def test_an_exit_with_no_trade_gives_none_for_the_hold_figures_and_the_report_still_serialises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(k13, "RESAMPLES", FAST)
    cells = entry_cells("flat-entry", over={"sig": {"f": np.full(5, 0.001)}})

    out = k13.reading(cells, seed=40_006, resamples=FAST)
    both = cells + entry_cells("second-flat-entry", over={"sig": {"f": np.full(5, 0.001)}})
    report = k13.build_report("some_study", "some-run", both, dict.fromkeys(SKIPPED_KEYS, 0), seed=40_006)

    row = out["groups"]["all"]["byExit"]["t10"]
    assert row["trades"] == 0 and row["entries"] == 1
    assert row["meanBarsHeld"] is None and row["medianBarsHeld"] is None and row["heldShare"] is None
    assert list(row["exitReasons"]) == REASON_KEYS
    assert all(share is None for share in row["exitReasons"].values())
    assert row["netBpsPerDay"] == 0.0
    assert json.dumps(out, allow_nan=False)
    assert json.dumps(report, allow_nan=False)
    assert report["groups"]["all"]["byExit"]["t10"]["meanBarsHeld"] is None
    assert not any(isinstance(leaf, np.generic) for leaf in leaves(out))
    assert not any(isinstance(leaf, np.generic) for leaf in leaves(report))


def test_a_trade_free_exit_with_coin_bars_has_a_held_share_of_zero() -> None:
    cells = entry_cells("flat-entry", over={"sig": {"coin_bars": 10}})

    out = k13.reading(cells, seed=40_006, resamples=FAST)

    row = out["groups"]["all"]["byExit"]["sig"]
    assert row["heldShare"] == 0.0 and row["meanBarsHeld"] is None


# 9. The keys, and no entry id


def test_the_keys_are_literal_lists_and_no_string_in_the_result_holds_an_entry_id() -> None:
    rng = np.random.default_rng(40_006)
    names = ["zz-secret-entry", "zz-secret-entry-two"]
    cells = entry_cells(names[0], timeframe="1d", over=_random_over(rng, 5)) + entry_cells(
        names[1], timeframe="4h", over=_random_over(rng, 5)
    )

    out = k13.reading(cells, seed=40_006, resamples=FAST)

    assert list(out) == ["groups"]
    assert list(out["groups"]) == GROUP_KEYS
    assert list(out["groups"]["all"]) == GROUP_FIELDS
    assert list(out["groups"]["all"]["byExit"]) == EXIT_KEYS
    assert list(out["groups"]["all"]["pairs"]) == PAIR_KEYS
    assert list(out["groups"]["all"]["byExit"]["sig"]) == TABLE_1_KEYS
    assert list(out["groups"]["all"]["byExit"]["sig"]["exitReasons"]) == REASON_KEYS
    pair = out["groups"]["all"]["pairs"]["sig-t40"]
    assert list(pair["gross"]) == [*INTERVAL_KEYS, "entriesAboveZero", "entries"]
    assert list(pair["net"]) == [*INTERVAL_KEYS, "entriesAboveZero", "entries"]
    assert list(pair["cost"]) == INTERVAL_KEYS
    assert (out["groups"]["all"]["entries"], out["groups"]["1d"]["entries"], out["groups"]["4h"]["entries"]) == (
        2,
        1,
        1,
    )
    for text in strings_of(out):
        assert not any(name in text for name in names)
    for leaf in leaves(out):
        assert leaf is None or type(leaf) in (int, float, str, bool)


def test_the_constants_of_the_reading_are_the_declared_ones() -> None:
    assert list(k13.EXITS) == EXIT_KEYS and set(k13.EXITS) == set(t1_declaration.EXITS)
    assert k13.PAIRS == (("sig", "t40"), ("s2sig", "s2t40"))
    assert list(k13.REASONS) == REASON_KEYS and list(k13.GROUPS) == GROUP_KEYS
    assert (k13.RESAMPLES, k13.MEAN_BLOCK_DAYS, k13.ALPHA, k13.BPS) == (2000, 20.0, 0.05, 10_000.0)
    assert k13.MIN_ENTRIES == 2 and len(t1_declaration.ENTRIES) == 14
    assert k13.MARK == "SANDBOX, exploration, no claim"
    assert k13.READING_PLAN_SHA256 == "1bd56054a4633b29fc4db5793280ab4d2578cffde79edbf2117408d10380570c"


# 10. The loader on the cut T1 run


def _run_id(out_root: Path) -> str:
    return st1._run_dir(out_root).name


def test_load_cells_returns_one_cell_per_kept_cell_with_the_figures_of_the_stored_files(root: Path) -> None:
    run_id = _run_id(root)
    kept, skipped_of_series = a3.load_series(root, STUDY, run_id)
    run_dir = st1._run_dir(root)
    daily_all = pq.read_table(run_dir / t1_time_series.DAILY_FILE).to_pandas()
    trades_all = pq.read_table(run_dir / t1_time_series.TRADES_FILE).to_pandas()

    cells, skipped = k13.load_cells(root, STUDY, run_id)

    assert kept and len(cells) == len(kept) and skipped == skipped_of_series
    assert any(len(cell["holds"]) for cell in cells)
    for (record_id, series), cell in zip(kept.items(), cells, strict=True):
        parsed = t1_declaration.parse_cell_id(record_id)
        assert list(cell) == CELL_KEYS
        assert (cell["entry"], cell["exit"], cell["timeframe"]) == (parsed.entry, parsed.exit, parsed.timeframe)
        assert np.array_equal(cell["days"], series["days"]) and cell["days"].dtype == np.int64
        assert np.array_equal(cell["f"], series["drift_free"]) and cell["f"].dtype == np.float64

        daily = daily_all[daily_all["recordId"] == record_id]
        per_day = daily.groupby("day")["cost"].sum() / daily["symbol"].nunique()
        expected_cost = per_day.reindex(series["days"], fill_value=0.0).to_numpy(dtype=np.float64)
        assert cell["c"].dtype == np.float64 and cell["c"].shape == cell["days"].shape
        assert np.allclose(cell["c"], expected_cost, rtol=1e-12, atol=1e-18)
        assert cell["coin_bars"] == int(daily["bars"].sum()) and type(cell["coin_bars"]) is int

        trades = trades_all[trades_all["recordId"] == record_id]
        holds = []
        for row in trades.itertuples():
            last = row.exitIdx if (row.intrabar or row.exitKind == "end") else row.exitIdx - 1
            holds.append(int(last - row.entryIdx + 1))
        assert cell["holds"].dtype == np.int64 and cell["holds"].tolist() == holds
        assert cell["reasons"] == [str(kind) for kind in trades["exitKind"]]
        assert not any("t1-" in text for text in strings_of(cell))


# 11 to 14. The command


def _write_record(path: Path, payload: dict[str, Any]) -> Path:
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    return path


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
    target = report if report is not None else tmp_path / "reading.json"
    code = k13.main(
        [
            "--out-root",
            str(out_root),
            "--scan-json",
            str(_write_record(tmp_path / "scan.json", record)),
            "--report",
            str(target),
        ]
    )
    captured = capsys.readouterr()
    return code, captured.out, captured.err, target


def _refused(code: int, out: str, err: str) -> None:
    assert code == 2 and out == ""
    assert err.startswith("reading refused: ") and err.count("\n") == 1 and err.endswith("\n")


def test_the_command_on_the_cut_run_is_refused_because_no_entry_has_all_eight_exits(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(k13, "BOOTSTRAP_SEED", 40_012)
    record = {"study": STUDY, "runId": _run_id(root), "cells": []}

    code, out, err, report = _command(root, tmp_path, capsys, record=record)

    _refused(code, out, err)
    assert "no complete entry" in err and not report.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["out", "scan.json"]


def test_the_command_writes_a_report_with_mode_600_and_prints_the_path_and_one_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = np.random.default_rng(40_012)
    cells = entry_cells("synthetic-entry", length=30, over=_random_over(rng, 30)) + entry_cells(
        "second-entry", length=30, over=_random_over(rng, 30)
    )
    skipped = dict.fromkeys(SKIPPED_KEYS, 0)
    monkeypatch.setattr(k13, "load_cells", lambda *args, **kwargs: (cells, skipped))
    monkeypatch.setattr(k13, "BOOTSTRAP_SEED", 40_012)
    monkeypatch.setattr(k13, "RESAMPLES", FAST)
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
    assert payload["study"] == STUDY and payload["runId"] == "some-run" and payload["keptCells"] == 16
    assert payload["declaredEntries"] == {"all": 42, "1h": 14, "4h": 14, "1d": 14}
    assert payload["minEntriesPerTable"] == 2
    assert payload["readingPlanSha256"] == k13.READING_PLAN_SHA256
    assert list(payload["skippedCells"]) == SKIPPED_KEYS
    assert payload["bootstrap"] == {
        "resamples": FAST,
        "meanBlockDays": 20.0,
        "alpha": 0.05,
        "seed": 40_012,
        "statistic": "mean",
    }
    assert payload["notes"] == [
        "descriptive, no candidate named, no configuration charged",
        "12 intervals at 95% each, not adjusted for their number",
        "bars held are counted in each trade's own timeframe: in the group all they are not elapsed time",
    ]
    assert list(payload["groups"]) == GROUP_KEYS and payload["groups"]["all"]["entries"] == 2
    for timeframe in ("1h", "4h"):
        assert payload["groups"][timeframe] == {"entries": 0, "incompleteEntries": 0, "byExit": {}, "pairs": {}}
    for number in (leaf for leaf in leaves(payload["groups"]) if isinstance(leaf, float) and not leaf.is_integer()):
        assert repr(number) not in out and repr(number) not in err
    assert sorted(path.name for path in tmp_path.iterdir()) == ["out", "reading.json", "scan.json"]


def test_the_command_refuses_a_run_with_one_complete_entry_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = np.random.default_rng(40_012)
    cells = entry_cells("synthetic-entry", length=30, over=_random_over(rng, 30))
    monkeypatch.setattr(k13, "load_cells", lambda *args, **kwargs: (cells, dict.fromkeys(SKIPPED_KEYS, 0)))
    monkeypatch.setattr(k13, "BOOTSTRAP_SEED", 40_012)
    monkeypatch.setattr(k13, "RESAMPLES", FAST)
    out_root = tmp_path / "out"
    out_root.mkdir()

    code, out, err, report = _command(out_root, tmp_path, capsys)

    _refused(code, out, err)
    assert err == "reading refused: too few complete entries for a reading that shows no entry alone\n"
    assert not report.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["out", "scan.json"]


def test_a_refusal_of_the_reader_is_printed_in_its_own_words_on_one_line_and_nothing_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise scan.ScanError("the stored lines\n  do not agree")

    monkeypatch.setattr(k13, "load_cells", refuse)
    monkeypatch.setattr(k13, "BOOTSTRAP_SEED", 40_012)
    out_root = tmp_path / "out"
    out_root.mkdir()

    code, out, err, report = _command(out_root, tmp_path, capsys)

    _refused(code, out, err)
    assert err == "reading refused: the stored lines do not agree\n"
    assert not report.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["out", "scan.json"]


def _must_not_load(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("the run was loaded")


def test_a_scan_record_of_another_study_a_report_inside_the_out_root_and_an_existing_report_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(k13, "load_cells", _must_not_load)
    monkeypatch.setattr(k13, "BOOTSTRAP_SEED", 40_012)
    out_root = tmp_path / "out"
    out_root.mkdir()

    code, out, err, report = _command(out_root, tmp_path, capsys, record={"study": "m1_atlas", "runId": "x"})
    _refused(code, out, err)
    assert not report.exists()

    code, out, err, report = _command(out_root, tmp_path, capsys, report=out_root / "reading.json")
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


def test_an_unexpected_error_prints_the_type_of_the_error_and_nothing_of_its_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("0.123456")

    monkeypatch.setattr(k13, "load_cells", explode)
    monkeypatch.setattr(k13, "BOOTSTRAP_SEED", 40_012)
    out_root = tmp_path / "out"
    out_root.mkdir()

    code, out, err, report = _command(out_root, tmp_path, capsys)

    assert code == 2 and out == ""
    assert err == "reading failed: ValueError\n"
    assert "0.123456" not in out + err and "Traceback" not in out + err
    assert not report.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["out", "scan.json"]


# 15. Seeds

DRAWING_CALLS = {"default_rng", "RandomState", "seed", "SeedSequence", "Generator"}


def _call_name(call: ast.Call) -> str:
    return str(getattr(call.func, "attr", getattr(call.func, "id", "")))


def seed_problems(source: str, low: int, high: int) -> list[str]:
    """Every seed argument of a call that draws must be an integer literal from `low` to `high`: no name, no sum."""
    problems = []
    for call in ast.walk(ast.parse(source)):
        if not isinstance(call, ast.Call):
            continue
        name = _call_name(call)
        keyword_seeds = [keyword.value for keyword in call.keywords if keyword.arg == "seed"]
        if name in DRAWING_CALLS:
            arguments = [*call.args, *(keyword.value for keyword in call.keywords)]
        elif name == "bootstrap_ci":
            arguments = [*call.args[4:5], *keyword_seeds]
            if not arguments:
                problems.append(f"line {call.lineno}: bootstrap_ci is called without a seed")
        elif name in ("reading", "build_report"):
            arguments = keyword_seeds
            if not arguments:
                problems.append(f"line {call.lineno}: {name} is called without a seed keyword")
        else:
            continue
        for argument in arguments:
            literal = isinstance(argument, ast.Constant) and type(argument.value) is int
            if not literal or not low <= argument.value <= high:
                problems.append(f"line {argument.lineno}: the seed of {name} is not a literal from {low} to {high}")
    return problems


def command_seed_problems(source: str, low: int, high: int) -> list[str]:
    """Every test that reaches the command (`_command` or `main`) first replaces the command's seed by a literal."""
    problems = []
    for function in ast.parse(source).body:
        if not isinstance(function, ast.FunctionDef) or not function.name.startswith("test_"):
            continue
        calls = [node for node in ast.walk(function) if isinstance(node, ast.Call)]
        reached = [call.lineno for call in calls if _call_name(call) in ("_command", "main")]
        if not reached:
            continue
        replaced = [
            call.lineno
            for call in calls
            if _call_name(call) == "setattr"
            and len(call.args) == 3
            and isinstance(call.args[0], ast.Name)
            and call.args[0].id == "k13"
            and isinstance(call.args[1], ast.Constant)
            and call.args[1].value == "BOOTSTRAP_SEED"
            and isinstance(call.args[2], ast.Constant)
            and type(call.args[2].value) is int
            and low <= call.args[2].value <= high
        ]
        if not replaced or min(replaced) > min(reached):
            problems.append(f"{function.name} reaches the command before it replaces the command's seed")
    return problems


def int_literals(source: str) -> list[int]:
    return [
        node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Constant) and type(node.value) is int
    ]


def test_the_command_seed_is_asserted_once_and_this_file_draws_on_its_own_seeds_only() -> None:
    forbidden = set(ab1_declaration.OWN_SEEDS) | set(ab1_declaration.SEEDS_OF_OTHERS)
    source = Path(__file__).read_text(encoding="utf-8")
    command_seed = k13.BOOTSTRAP_SEED

    assert k13.BOOTSTRAP_SEED == 20270221
    assert int_literals(source).count(command_seed) == 1
    assert seed_problems(source, 40_000, 40_999) == []
    assert {n for n in int_literals(source) if 40_000 <= n <= 40_999}.isdisjoint(forbidden)
    assert "default_rng" in source and "bootstrap_ci" in source
    # The scan itself sees a planted breach.
    assert seed_problems("np.random.default_rng(12345)", 40_000, 40_999) != []
    assert seed_problems("np.random.default_rng(seed)", 40_000, 40_999) != []
    assert seed_problems("np.random.default_rng(40_000 + 1)", 40_000, 40_999) != []
    assert seed_problems("np.random.default_rng(40_500)", 40_000, 40_999) == []
    assert seed_problems("stats.bootstrap_ci(d, f, 10, 20.0, 12345, 0.05)", 40_000, 40_999) != []
    assert seed_problems("stats.bootstrap_ci(d, f, 10, 20.0, 40_100, 0.05)", 40_000, 40_999) == []
    assert seed_problems("stats.bootstrap_ci(d, f, 10, 20.0)", 40_000, 40_999) != []
    assert seed_problems("k13.reading(cells, seed=BOOT)", 40_000, 40_999) != []
    assert seed_problems("k13.reading(cells)", 40_000, 40_999) != []
    assert seed_problems("k13.build_report(a, b, c, d, seed=40_900)", 40_000, 40_999) == []
    # No test reaches the command with the command's own seed.
    assert command_seed_problems(source, 40_000, 40_999) == []
    bare = "def test_x():\n    _command(a, b, c)\n"
    late = "def test_x(m):\n    k13.main([])\n    m.setattr(k13, 'BOOTSTRAP_SEED', 40_001)\n"
    named = "def test_x(m):\n    m.setattr(k13, 'BOOTSTRAP_SEED', SEED)\n    _command(a, b, c)\n"
    fine = "def test_x(m):\n    m.setattr(k13, 'BOOTSTRAP_SEED', 40_001)\n    _command(a, b, c)\n"
    assert command_seed_problems(bare, 40_000, 40_999) != []
    assert command_seed_problems(late, 40_000, 40_999) != []
    assert command_seed_problems(named, 40_000, 40_999) != []
    other = "def test_x(m):\n    m.setattr(a3, 'BOOTSTRAP_SEED', 40_001)\n    _command(a, b, c)\n"
    assert command_seed_problems(fine, 40_000, 40_999) == []
    assert command_seed_problems(other, 40_000, 40_999) != []


def test_the_module_holds_its_seed_once_and_reads_it_in_main_only() -> None:
    source = Path(k13.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)

    assert int_literals(source).count(k13.BOOTSTRAP_SEED) == 1
    readers = set()
    for function in (node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)):
        for node in ast.walk(function):
            if isinstance(node, ast.Name) and node.id == "BOOTSTRAP_SEED" and isinstance(node.ctx, ast.Load):
                readers.add(function.name)
    assert readers == {"main"}
    for function in (node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)):
        for default in [*function.args.defaults, *function.args.kw_defaults]:
            assert default is None or "BOOTSTRAP_SEED" not in ast.dump(default)


# 16. The reading judges nothing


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
    source = Path(k13.__file__).read_text(encoding="utf-8")

    assert names_used(source) & FORBIDDEN_NAMES == set()
    assert not any(word in source.lower() for word in scan.FORBIDDEN_WORDS)
    # The reading itself sees a planted breach.
    assert names_used("scan.evaluate_run(1)") & FORBIDDEN_NAMES == {"evaluate_run"}
    assert names_used("from sandbox.scan import item_3") & FORBIDDEN_NAMES == {"item_3"}
    assert names_used("getattr(scan, 'combine')") & FORBIDDEN_NAMES == {"combine"}
    assert names_used("x = deflated_sharpe(1)") & FORBIDDEN_NAMES == {"deflated_sharpe"}
    assert names_used("run_scan = 1") & FORBIDDEN_NAMES == {"run_scan"}
