"""Tests for `sandbox.checks.t1_position_reading`, the descriptive reading of T1's stored positions (build brief 45).

SANDBOX, exploration, no claim. Two kinds of test. The arithmetic (`position_row`, `summarise`, `build_report`) runs on
arrays and rows built here by hand, and every expected figure is worked out in a comment next to it. The loader and
the command run on the cut T1 run of `test_sandbox_scan_t1.py`, whose fixtures are imported, and the refusals of the
loader run on hand-made tables that stand in for the two stored files. Nothing in this file draws a random number.
"""

from __future__ import annotations

import ast
import json
import math
import stat
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import pytest
import test_sandbox_scan_t1 as st1
from test_sandbox_scan_t1 import cut_registry, planted_run, root

from sandbox import scan, t1_declaration
from sandbox.checks import a3_implied_count as a3
from sandbox.checks import t1_position_reading as pos
from sandbox.studies import t1_time_series

# The fixtures of the cut T1 run, imported by name so that pytest finds them here (`root` is a fresh copy of the run's
# output root for each test). Naming them once keeps the imports used.
T1_RUN_FIXTURES = (cut_registry, planted_run, root)

STUDY = st1.STUDY
SKIPPED_KEYS = ["not a trial", "no row", "timeframe not loaded", "no series"]
GROUP_KEYS = ["all", "1h", "4h", "1d"]
POSITION_KEYS = [
    "coins",
    "coinBars",
    "heldShare",
    "longShare",
    "shortShare",
    "meanPosition",
    "positionMin",
    "positionMax",
    "coinsOverfull",
    "modelSpreadRatio",
]
SUMMARY_KEYS = ["cells", "alwaysIn", "ratioNone", "ratioBelow05", "ratio05to07", "ratio07to09", "ratioAtLeast09"]
CELL_KEYS = ["cell", "entry", "exit", "timeframe", "symbols", "bars", "long_bars", "short_bars", "trades"]
ROW_KEYS = ["cell", "timeframe", "entry", "exit", "trades", *POSITION_KEYS]
REPORT_KEYS = [
    "mark",
    "what",
    "study",
    "runId",
    "skippedCells",
    "keptCells",
    "alwaysInAtLeast",
    "notes",
    "summary",
    "cells",
]
NOTES = [
    "descriptive, no candidate named, no configuration charged, no return read",
    "modelSpreadRatio is the root of 1 - sum(q_c^2) / sum(f_c) over the coins, a one-coin model taken with equal "
    "weights: it is not a measured spread",
    "bars held are counted as the K13 reading counts them, so a bar with an intrabar exit and a new entry counts "
    "twice (coinsOverfull)",
    "this reading cannot revive, re-score or nominate a cell of the closed run",
]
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
# The twelve column names that build brief 45 forbids the module to name.
BRIEF_FORBIDDEN = frozenset(
    {
        "gross",
        "net",
        "cost",
        "longNet",
        "shortNet",
        "entryPrice",
        "exitPrice",
        "fundingPaid",
        "drift_free",
        "stopLevel",
        "targetLevel",
        "unit",
    }
)


def ints(*values: int) -> np.ndarray:
    return np.array(values, dtype=np.int64)


# 1. position_row on two coins


def test_position_row_of_two_coins_equals_the_figures_computed_by_hand() -> None:
    row = pos.position_row(ints(100, 200), ints(50, 0), ints(10, 200))

    # Coin 1: f = (50 + 10) / 100 = 0.6 and q = (50 - 10) / 100 = 0.4. Coin 2: f = (0 + 200) / 200 = 1.0 and
    # q = (0 - 200) / 200 = -1.0. N = 100 + 200 = 300, L = 50 + 0 = 50, S = 10 + 200 = 210, L + S = 260.
    assert list(row) == POSITION_KEYS
    assert row["coins"] == 2 and type(row["coins"]) is int
    assert row["coinBars"] == 300 and type(row["coinBars"]) is int
    assert row["heldShare"] == 260 / 300
    assert row["longShare"] == 50 / 300
    assert row["shortShare"] == 210 / 300
    assert row["meanPosition"] == -160 / 300  # (50 - 210) / 300
    assert row["positionMin"] == -1.0 and row["positionMax"] == 0.4
    assert row["coinsOverfull"] == 0 and type(row["coinsOverfull"]) is int
    # A = 0.4^2 + (-1)^2 = 0.16 + 1 = 1.16 and B = 0.6 + 1.0 = 1.6, so 1 - A / B = 1 - 0.725 = 0.275 and the root of
    # 0.275 is 0.524404...
    assert row["modelSpreadRatio"] == pytest.approx(math.sqrt(0.275), abs=1e-12)
    for key in ("heldShare", "longShare", "shortShare", "meanPosition", "positionMin", "positionMax"):
        assert type(row[key]) is float
    assert type(row["modelSpreadRatio"]) is float


# 2. position_row on one coin


def test_position_row_of_one_coin_in_the_four_hand_made_cases() -> None:
    # Bars 10, long 10, short 0: f = 10 / 10 = 1.0 and q = 1.0, so 1 - 1 / 1 = 0 and the ratio is 0.0 exactly.
    always_long = pos.position_row(ints(10), ints(10), ints(0))
    assert always_long["heldShare"] == 1.0 and always_long["meanPosition"] == 1.0
    assert always_long["modelSpreadRatio"] == 0.0

    # Bars 10, long 5, short 5: f = 10 / 10 = 1.0 and q = (5 - 5) / 10 = 0.0, so 1 - 0 / 1 = 1 and the ratio is 1.0.
    balanced = pos.position_row(ints(10), ints(5), ints(5))
    assert balanced["heldShare"] == 1.0 and balanced["meanPosition"] == 0.0
    assert balanced["modelSpreadRatio"] == 1.0

    # Bars 10, long 9, short 0: f = 0.9 and q = 0.9, so 1 - 0.81 / 0.9 = 1 - 0.9 = 0.1 and the root is 0.316227...
    mostly_long = pos.position_row(ints(10), ints(9), ints(0))
    assert mostly_long["heldShare"] == 0.9 and mostly_long["meanPosition"] == 0.9
    assert mostly_long["modelSpreadRatio"] == pytest.approx(math.sqrt(0.1), abs=1e-12)

    # Bars 10, long 0, short 9: f = 0.9 and q = -0.9, q squared is 0.81 again, so the same ratio.
    mostly_short = pos.position_row(ints(10), ints(0), ints(9))
    assert mostly_short["heldShare"] == 0.9 and mostly_short["meanPosition"] == -0.9
    assert mostly_short["positionMin"] == mostly_short["positionMax"] == -0.9
    assert mostly_short["modelSpreadRatio"] == pytest.approx(math.sqrt(0.1), abs=1e-12)


# 3. No trade


def test_position_row_with_no_trade_has_a_held_share_of_zero_and_no_ratio() -> None:
    row = pos.position_row(ints(10), ints(0), ints(0))

    # f = 0 / 10 = 0.0, so the sum of f is 0 and the ratio is None. q = 0 / 10 = 0.0.
    assert row["heldShare"] == 0.0 and row["meanPosition"] == 0.0
    assert row["longShare"] == 0.0 and row["shortShare"] == 0.0
    assert row["positionMin"] == 0.0 and row["positionMax"] == 0.0
    assert row["coinsOverfull"] == 0 and row["modelSpreadRatio"] is None


# 4. Overfull coins


def test_an_overfull_coin_is_counted_and_not_clipped_and_a_negative_root_reads_none() -> None:
    # Bars 10, long 8, short 4: f = 12 / 10 = 1.2 and q = (8 - 4) / 10 = 0.4. 12 > 10, so one coin is overfull.
    # 1 - 0.16 / 1.2 = 1 - 0.1333... = 0.8666... and the root is 0.9309...
    over = pos.position_row(ints(10), ints(8), ints(4))
    assert over["coinsOverfull"] == 1
    assert over["heldShare"] == 12 / 10 and over["longShare"] == 8 / 10 and over["shortShare"] == 4 / 10
    assert over["meanPosition"] == 4 / 10 and over["positionMin"] == over["positionMax"] == 0.4
    assert over["modelSpreadRatio"] == pytest.approx(math.sqrt(1 - 0.16 / 1.2), abs=1e-12)

    # Bars 10, long 15, short 0: f = 1.5 and q = 1.5, so 1 - 2.25 / 1.5 = 1 - 1.5 = -0.5, below 0, so None.
    deep = pos.position_row(ints(10), ints(15), ints(0))
    assert deep["coinsOverfull"] == 1 and deep["heldShare"] == 1.5 and deep["meanPosition"] == 1.5
    assert deep["modelSpreadRatio"] is None

    # A coin that is exactly full is not overfull: bars 10, long 6, short 4 give 10 > 10 false.
    assert pos.position_row(ints(10), ints(6), ints(4))["coinsOverfull"] == 0


# 5. Refusals of position_row

REFUSED_ARRAYS = {
    "empty": (ints(), ints(), ints()),
    "bars longer than long": (ints(10, 10), ints(1), ints(1, 1)),
    "short longer than bars": (ints(10), ints(1), ints(1, 1)),
    "zero bars": (ints(10, 0), ints(1, 0), ints(0, 0)),
    "negative bars": (ints(10, -5), ints(1, 0), ints(0, 0)),
    "negative long": (ints(10), ints(-1), ints(0)),
    "negative short": (ints(10), ints(1), ints(-1)),
    "float bars": (np.array([10.0]), ints(1), ints(1)),
    "float long": (ints(10), np.array([1.0]), ints(1)),
    "float short": (ints(10), ints(1), np.array([1.5])),
    "two dimensions": (np.array([[10]], dtype=np.int64), ints(1), ints(1)),
}


@pytest.mark.parametrize("arrays", list(REFUSED_ARRAYS.values()), ids=list(REFUSED_ARRAYS))
def test_position_row_refuses_arrays_that_are_not_one_whole_number_array_per_side(
    arrays: tuple[np.ndarray, np.ndarray, np.ndarray],
) -> None:
    with pytest.raises(ValueError):
        pos.position_row(*arrays)


# 6. summarise

SIX_ROWS = [
    {"timeframe": "1h", "heldShare": 0.99, "modelSpreadRatio": 0.5},
    {"timeframe": "1h", "heldShare": 0.989, "modelSpreadRatio": 0.4999},
    {"timeframe": "4h", "heldShare": 1.0, "modelSpreadRatio": 0.7},
    {"timeframe": "4h", "heldShare": 0.5, "modelSpreadRatio": 0.9},
    {"timeframe": "1d", "heldShare": 0.0, "modelSpreadRatio": None},
    {"timeframe": "1d", "heldShare": 1.2, "modelSpreadRatio": 0.0},
]


def test_summarise_counts_six_hand_made_rows_by_timeframe_and_by_ratio_group() -> None:
    result = pos.summarise(SIX_ROWS)

    assert list(result) == GROUP_KEYS and list(pos.GROUPS) == GROUP_KEYS
    for group in result.values():
        assert list(group) == SUMMARY_KEYS and all(type(count) is int for count in group.values())
    # all: alwaysIn is 0.99, 1.0 and 1.2 (3). ratioNone is the 1d row with a held share of 0.0 (1). Below 0.5 are
    # 0.4999 and 0.0 (2). 0.5 is the only one from 0.5 to below 0.7 (1). 0.7 is the only one from 0.7 to below 0.9
    # (1). 0.9 is the only one at least 0.9 (1). The six rows are all counted once: 1 + 2 + 1 + 1 + 1 = 6.
    assert result["all"] == {
        "cells": 6,
        "alwaysIn": 3,
        "ratioNone": 1,
        "ratioBelow05": 2,
        "ratio05to07": 1,
        "ratio07to09": 1,
        "ratioAtLeast09": 1,
    }
    # 1h: 0.99 is always in (1 of 2). Ratios 0.5 (from 0.5 to below 0.7) and 0.4999 (below 0.5).
    assert result["1h"] == {
        "cells": 2,
        "alwaysIn": 1,
        "ratioNone": 0,
        "ratioBelow05": 1,
        "ratio05to07": 1,
        "ratio07to09": 0,
        "ratioAtLeast09": 0,
    }
    # 4h: 1.0 is always in, 0.5 is not (1 of 2). Ratios 0.7 (0.7 to below 0.9) and 0.9 (at least 0.9).
    assert result["4h"] == {
        "cells": 2,
        "alwaysIn": 1,
        "ratioNone": 0,
        "ratioBelow05": 0,
        "ratio05to07": 0,
        "ratio07to09": 1,
        "ratioAtLeast09": 1,
    }
    # 1d: 1.2 is always in, 0.0 is not (1 of 2). Ratios None and 0.0 (below 0.5).
    assert result["1d"] == {
        "cells": 2,
        "alwaysIn": 1,
        "ratioNone": 1,
        "ratioBelow05": 1,
        "ratio05to07": 0,
        "ratio07to09": 0,
        "ratioAtLeast09": 0,
    }


def test_summarise_refuses_a_timeframe_outside_the_three_and_a_row_without_a_key() -> None:
    with pytest.raises(ValueError):
        pos.summarise([{"timeframe": "2h", "heldShare": 0.5, "modelSpreadRatio": 0.5}])
    with pytest.raises(ValueError):
        pos.summarise([{"timeframe": "1h", "heldShare": 0.5}])
    empty = pos.summarise([])
    assert list(empty) == GROUP_KEYS and all(group["cells"] == 0 for group in empty.values())


# 7. load_positions on the cut run


def _run_id(out_root: Path) -> str:
    return st1._run_dir(out_root).name


def test_load_positions_returns_one_cell_per_kept_cell_with_the_hold_figures_of_the_stored_files(root: Path) -> None:
    run_id = _run_id(root)
    kept, skipped_of_series = a3.load_series(root, STUDY, run_id)
    run_dir = st1._run_dir(root)
    daily_all = pq.read_table(run_dir / t1_time_series.DAILY_FILE).to_pandas()
    trades_all = pq.read_table(run_dir / t1_time_series.TRADES_FILE).to_pandas()

    cells, skipped = pos.load_positions(root, STUDY, run_id)

    assert kept and len(cells) == len(kept) and skipped == skipped_of_series
    assert any(cell["trades"] > 0 for cell in cells)
    for record_id, cell in zip(kept, cells, strict=True):
        parsed = t1_declaration.parse_cell_id(record_id)
        assert list(cell) == CELL_KEYS
        assert cell["cell"] == record_id
        assert (cell["entry"], cell["exit"], cell["timeframe"]) == (parsed.entry, parsed.exit, parsed.timeframe)

        daily = daily_all[daily_all["recordId"] == record_id]
        symbols = sorted(set(daily["symbol"]))
        assert cell["symbols"] == symbols and all(type(symbol) is str for symbol in cell["symbols"])
        bars = [int(daily.loc[daily["symbol"] == symbol, "bars"].sum()) for symbol in symbols]

        trades = trades_all[trades_all["recordId"] == record_id]
        last = np.where(trades["intrabar"] | (trades["exitKind"] == "end"), trades["exitIdx"], trades["exitIdx"] - 1)
        hold = last - trades["entryIdx"] + 1
        totals = hold.groupby([trades["symbol"], trades["sign"]]).sum().to_dict()
        longs = [int(totals.get((symbol, 1), 0)) for symbol in symbols]
        shorts = [int(totals.get((symbol, -1), 0)) for symbol in symbols]

        for key, expected in (("bars", bars), ("long_bars", longs), ("short_bars", shorts)):
            assert cell[key].dtype == np.int64 and cell[key].tolist() == expected
        assert cell["trades"] == len(trades) and type(cell["trades"]) is int
    assert any(int(cell["long_bars"].sum() + cell["short_bars"].sum()) > 0 for cell in cells)


# 7b. load_positions on hand-made tables

CELL_A = "t1-tsm30-t10-1d-f-d0"
CELL_B = "t1-ma10-50-sig-4h-f-d0"
DAILY_ROWS = [(CELL_A, "BBB", 50), (CELL_A, "AAA", 30), (CELL_A, "AAA", 70), (CELL_B, "AAA", 20)]
TRADE_ROWS = [
    (CELL_A, "AAA", 1, 0, 5, False, "time"),
    (CELL_A, "AAA", 1, 10, 12, True, "stop"),
    (CELL_A, "AAA", -1, 20, 30, False, "end"),
    (CELL_A, "AAA", -1, 40, 44, False, "signal"),
    (CELL_A, "BBB", -1, 3, 4, False, "trail"),
    (CELL_A, "BBB", 1, 8, 8, False, "time"),
]
TRADE_COLUMNS = ["symbol", "sign", "entryIdx", "exitIdx", "intrabar", "exitKind"]


def daily_table(rows: list[tuple[str, str, int]]) -> pa.Table:
    return pa.table(
        {
            "recordId": pa.array([row[0] for row in rows], pa.string()),
            "symbol": pa.array([row[1] for row in rows], pa.string()),
            "bars": pa.array([row[2] for row in rows], pa.int32()),
        }
    )


def trade_table(rows: list[tuple[str, str, int, int, int, bool, str]]) -> pa.Table:
    return pa.table(
        {
            "recordId": pa.array([row[0] for row in rows], pa.string()),
            "symbol": pa.array([row[1] for row in rows], pa.string()),
            "sign": pa.array([row[2] for row in rows], pa.int64()),
            "entryIdx": pa.array([row[3] for row in rows], pa.int64()),
            "exitIdx": pa.array([row[4] for row in rows], pa.int64()),
            "intrabar": pa.array([row[5] for row in rows], pa.bool_()),
            "exitKind": pa.array([row[6] for row in rows], pa.string()),
        }
    )


def hand_files(
    monkeypatch: pytest.MonkeyPatch,
    daily: pa.Table,
    trades: pa.Table,
    timeframes: dict[str, str],
) -> list[tuple[str, list[str], Any]]:
    """Stands in for the run: `load_series` keeps the given records and `pq.read_table` serves the two tables.

    Returns the list of what the module asked for (file name, columns, filters), one entry per read.
    """
    kept = {record_id: {"timeframe": timeframe} for record_id, timeframe in timeframes.items()}
    monkeypatch.setattr(pos.a3, "load_series", lambda *args, **kwargs: (kept, dict.fromkeys(SKIPPED_KEYS, 0)))
    asked: list[tuple[str, list[str], Any]] = []

    def read_table(path: Any, columns: list[str] | None = None, filters: Any = None) -> pa.Table:
        name = Path(path).name
        assert columns is not None
        asked.append((name, list(columns), filters))
        table = daily if name == t1_time_series.DAILY_FILE else trades
        [(field, operator, value)] = filters
        assert (field, operator) == ("recordId", "=")
        return table.filter(pc.equal(table["recordId"], value)).select(columns)

    monkeypatch.setattr(pos.pq, "read_table", read_table)
    return asked


def test_load_positions_counts_the_bars_each_trade_holds_by_coin_and_side_on_hand_made_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = hand_files(monkeypatch, daily_table(DAILY_ROWS), trade_table(TRADE_ROWS), {CELL_A: "1d", CELL_B: "4h"})

    cells, skipped = pos.load_positions(tmp_path, STUDY, "hand-run")

    assert skipped == dict.fromkeys(SKIPPED_KEYS, 0)
    assert [cell["cell"] for cell in cells] == [CELL_A, CELL_B]
    first, second = cells
    assert list(first) == CELL_KEYS and list(second) == CELL_KEYS
    # Coins in ascending order of their text: AAA then BBB, though the rows list BBB first. Bars: AAA 30 + 70 = 100,
    # BBB 50. Holds, last = exitIdx for an intrabar or end trade and exitIdx - 1 otherwise, holds = last - entry + 1:
    #   AAA +1 time    0 to 5:  last 4,  hold 4 - 0 + 1 = 5
    #   AAA +1 stop    10 to 12 intrabar: last 12, hold 12 - 10 + 1 = 3
    #   AAA -1 end     20 to 30: last 30, hold 30 - 20 + 1 = 11
    #   AAA -1 signal  40 to 44: last 43, hold 43 - 40 + 1 = 4
    #   BBB -1 trail   3 to 4:   last 3,  hold 3 - 3 + 1 = 1
    #   BBB +1 time    8 to 8:   last 7,  hold 7 - 8 + 1 = 0
    # Long: AAA 5 + 3 = 8, BBB 0. Short: AAA 11 + 4 = 15, BBB 1.
    assert (first["entry"], first["exit"], first["timeframe"]) == ("tsm30", "t10", "1d")
    assert first["symbols"] == ["AAA", "BBB"] and first["trades"] == 6
    assert first["bars"].tolist() == [100, 50]
    assert first["long_bars"].tolist() == [8, 0]
    assert first["short_bars"].tolist() == [15, 1]
    # The second cell has one coin of 20 bars and no trade row.
    assert (second["entry"], second["exit"], second["timeframe"]) == ("ma10-50", "sig", "4h")
    assert second["symbols"] == ["AAA"] and second["trades"] == 0
    assert second["bars"].tolist() == [20]
    assert second["long_bars"].tolist() == [0] and second["short_bars"].tolist() == [0]
    for cell in cells:
        for key in ("bars", "long_bars", "short_bars"):
            assert cell[key].dtype == np.int64
    # Only the named columns are read, each with a filter on the record id.
    assert [(name, columns) for name, columns, _ in asked] == [
        (t1_time_series.DAILY_FILE, ["symbol", "bars"]),
        (t1_time_series.TRADES_FILE, TRADE_COLUMNS),
        (t1_time_series.DAILY_FILE, ["symbol", "bars"]),
        (t1_time_series.TRADES_FILE, TRADE_COLUMNS),
    ]
    assert [filters for _, _, filters in asked] == [
        [("recordId", "=", CELL_A)],
        [("recordId", "=", CELL_A)],
        [("recordId", "=", CELL_B)],
        [("recordId", "=", CELL_B)],
    ]


# 8. The refusals of load_positions

GOOD_TRADE = (CELL_A, "AAA", 1, 0, 5, False, "time")
GOOD_DAILY = (CELL_A, "AAA", 100)


def _replace(row: tuple[Any, ...], index: int, value: Any) -> tuple[Any, ...]:
    return (*row[:index], value, *row[index + 1 :])


LOAD_REFUSALS = [
    pytest.param([GOOD_DAILY], [_replace(GOOD_TRADE, 2, 0)], CELL_A, "1d", "a sign other than", id="sign of zero"),
    pytest.param([GOOD_DAILY], [_replace(GOOD_TRADE, 2, 2)], CELL_A, "1d", "a sign other than", id="sign of two"),
    pytest.param(
        [GOOD_DAILY], [_replace(GOOD_TRADE, 1, "CCC")], CELL_A, "1d", "a trade is on a coin", id="trade on a coin"
    ),
    pytest.param(
        [GOOD_DAILY], [_replace(GOOD_TRADE, 6, "weird")], CELL_A, "1d", "not one of the six kinds", id="exit kind"
    ),
    pytest.param(
        [GOOD_DAILY],
        [(CELL_A, "AAA", 1, 10, 5, False, "time")],
        CELL_A,
        "1d",
        "negative number of bars",
        id="negative hold",
    ),
    pytest.param([], [GOOD_TRADE], CELL_A, "1d", "no daily row", id="no daily row"),
    pytest.param([(CELL_A, "AAA", 0)], [], CELL_A, "1d", "has no bars", id="coin without bars"),
    pytest.param(
        [(CELL_A, "AAA", 100), (CELL_A, "BBB", 0)], [], CELL_A, "1d", "has no bars", id="second coin without bars"
    ),
    pytest.param(
        [(CELL_A[:-1] + "1", "AAA", 100)], [], CELL_A[:-1] + "1", "1d", "delay arm", id="cell of the delay arm"
    ),
    pytest.param([GOOD_DAILY], [], "t1-not-a-cell", "1d", "not a cell of the T1 grid", id="record not on the grid"),
    pytest.param([GOOD_DAILY], [], CELL_A, "1h", "timeframe other than", id="timeframe not the id's"),
]


@pytest.mark.parametrize(("daily_rows", "trade_rows", "record_id", "timeframe", "reason"), LOAD_REFUSALS)
def test_load_positions_refuses_what_the_stored_rows_do_not_allow(
    daily_rows: list[tuple[str, str, int]],
    trade_rows: list[tuple[str, str, int, int, int, bool, str]],
    record_id: str,
    timeframe: str,
    reason: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The daily rows and trades of the record are served under the id the loader asks for.
    daily = [_replace(row, 0, record_id) for row in daily_rows]
    trades = [_replace(row, 0, record_id) for row in trade_rows]
    hand_files(monkeypatch, daily_table(daily), trade_table(trades), {record_id: timeframe})

    with pytest.raises(scan.ScanError, match=reason):
        pos.load_positions(tmp_path, STUDY, "hand-run")


# 9. build_report on hand-made cells


def hand_cell(
    record_id: str,
    entry: str,
    exit_id: str,
    timeframe: str,
    symbols: list[str],
    bars: np.ndarray,
    long_bars: np.ndarray,
    short_bars: np.ndarray,
    trades: int,
) -> dict[str, Any]:
    return {
        "cell": record_id,
        "entry": entry,
        "exit": exit_id,
        "timeframe": timeframe,
        "symbols": symbols,
        "bars": bars,
        "long_bars": long_bars,
        "short_bars": short_bars,
        "trades": trades,
    }


def test_build_report_has_the_keys_the_notes_and_the_summary_of_its_rows() -> None:
    first = hand_cell(
        "t1-tsm30-t10-1h-f-d0", "tsm30", "t10", "1h", ["AAA", "BBB"], ints(100, 200), ints(50, 0), ints(10, 200), 7
    )
    second = hand_cell("t1-ma10-50-sig-1d-f-d0", "ma10-50", "sig", "1d", ["AAA"], ints(10), ints(9), ints(0), 3)
    cells = [first, second]
    skipped = {"not a trial": 2, "no row": 0, "timeframe not loaded": 1, "no series": 0}

    report = pos.build_report(STUDY, "run-1", cells, skipped)

    assert list(report) == REPORT_KEYS
    assert report["mark"] == "SANDBOX, exploration, no claim"
    assert report["what"] == (
        "T1 positions, descriptive reading of the stored trades: share of bars held and mean signed position"
    )
    assert report["study"] == STUDY and report["runId"] == "run-1"
    assert report["skippedCells"] == skipped and report["keptCells"] == 2
    assert report["alwaysInAtLeast"] == 0.99
    assert report["notes"] == NOTES
    rows = report["cells"]
    assert len(rows) == 2 and all(list(row) == ROW_KEYS for row in rows)
    assert [row["cell"] for row in rows] == ["t1-tsm30-t10-1h-f-d0", "t1-ma10-50-sig-1d-f-d0"]
    assert [row["timeframe"] for row in rows] == ["1h", "1d"]
    assert [(row["entry"], row["exit"], row["trades"]) for row in rows] == [("tsm30", "t10", 7), ("ma10-50", "sig", 3)]
    # The figures of the rows are the figures of tests 1 and 2: 0.524404... for the first cell, 0.316227... for the
    # second.
    assert rows[0]["heldShare"] == 260 / 300 and rows[1]["heldShare"] == 0.9
    assert rows[0]["modelSpreadRatio"] == pytest.approx(math.sqrt(0.275), abs=1e-12)
    assert rows[1]["modelSpreadRatio"] == pytest.approx(math.sqrt(0.1), abs=1e-12)
    assert report["summary"] == pos.summarise(rows)
    # 1h: ratio 0.5244 lies from 0.5 to below 0.7. 1d: ratio 0.3162 lies below 0.5. Neither is held on 0.99 of bars.
    assert report["summary"]["all"]["cells"] == 2 and report["summary"]["all"]["alwaysIn"] == 0
    assert report["summary"]["1h"]["ratio05to07"] == 1 and report["summary"]["1d"]["ratioBelow05"] == 1
    assert report["summary"]["4h"]["cells"] == 0
    json.dumps(report, allow_nan=False)


def test_the_constants_of_the_reading_are_the_declared_ones() -> None:
    assert list(pos.GROUPS) == GROUP_KEYS and list(pos.GROUPS[1:]) == list(t1_declaration.TIMEFRAMES)
    assert list(pos.POSITION_KEYS) == POSITION_KEYS and list(pos.SUMMARY_KEYS) == SUMMARY_KEYS
    assert pos.ALWAYS_IN == 0.99 and pos.STUDY == STUDY
    assert pos.MARK == "SANDBOX, exploration, no claim"
    assert [pos.NOTE_DESCRIPTIVE, pos.NOTE_MODEL, pos.NOTE_HOLDS, pos.NOTE_LIMIT] == NOTES


# 10 and 11. The command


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
    target = report if report is not None else tmp_path / "positions.json"
    code = pos.main(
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


def test_the_command_on_the_cut_run_writes_a_report_with_mode_600_and_prints_the_path_and_one_line(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_id = _run_id(root)
    kept, _ = a3.load_series(root, STUDY, run_id)
    record = {"study": STUDY, "runId": run_id, "cells": []}

    code, out, err, report = _command(root, tmp_path, capsys, record=record)

    assert code == 0 and err == ""
    assert out == f"{report}\nreading written\n"
    assert stat.S_IMODE(report.stat().st_mode) == 0o600
    text = report.read_text(encoding="utf-8")
    payload = json.loads(text)
    assert text.startswith('{\n  "mark": "SANDBOX, exploration, no claim"') and text.endswith("}\n")
    assert list(payload) == REPORT_KEYS
    assert payload["study"] == STUDY and payload["runId"] == run_id and payload["keptCells"] == len(kept)
    assert list(payload["skippedCells"]) == SKIPPED_KEYS
    assert payload["notes"] == NOTES
    registry = [cell.record_id for cell in scan.STUDIES[STUDY].cells if cell.record_id in kept]
    assert [row["cell"] for row in payload["cells"]] == list(kept) == registry
    assert all(list(row) == ROW_KEYS for row in payload["cells"])
    assert payload["summary"]["all"]["cells"] == len(kept)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["out", "positions.json", "scan.json"]


def _must_not_load(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("the run was loaded")


def test_a_scan_record_of_another_study_a_report_inside_the_out_root_and_an_existing_report_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pos, "load_positions", _must_not_load)
    out_root = tmp_path / "out"
    out_root.mkdir()

    code, out, err, report = _command(out_root, tmp_path, capsys, record={"study": "m1_atlas", "runId": "x"})
    _refused(code, out, err)
    assert not report.exists()

    code, out, err, report = _command(out_root, tmp_path, capsys, report=out_root / "positions.json")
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

    monkeypatch.setattr(pos, "load_positions", refuse)
    out_root = tmp_path / "out"
    out_root.mkdir()

    code, out, err, report = _command(out_root, tmp_path, capsys)

    _refused(code, out, err)
    assert err == "reading refused: the stored lines do not agree\n"
    assert not report.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["out", "scan.json"]


def test_an_unexpected_error_prints_the_type_of_the_error_and_nothing_of_its_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("0.123456")

    monkeypatch.setattr(pos, "load_positions", explode)
    out_root = tmp_path / "out"
    out_root.mkdir()

    code, out, err, report = _command(out_root, tmp_path, capsys)

    assert code == 2 and out == ""
    assert err == "reading failed: ValueError\n"
    assert "0.123456" not in out + err and "Traceback" not in out + err
    assert not report.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["out", "scan.json"]


# 12. The reading judges nothing and draws nothing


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


def test_the_module_names_nothing_the_scan_judges_with_and_none_of_the_columns_the_brief_forbids() -> None:
    source = Path(pos.__file__).read_text(encoding="utf-8")

    assert source.isascii()
    assert names_used(source) & FORBIDDEN_NAMES == set()
    assert names_used(source) & BRIEF_FORBIDDEN == set()
    assert not any(word in source.lower() for word in scan.FORBIDDEN_WORDS)
    assert len(BRIEF_FORBIDDEN) == 12
    # The reading itself sees a planted breach.
    assert names_used("scan.evaluate_run(1)") & FORBIDDEN_NAMES == {"evaluate_run"}
    assert names_used("from sandbox.scan import item_3") & FORBIDDEN_NAMES == {"item_3"}
    assert names_used("getattr(scan, 'combine')") & FORBIDDEN_NAMES == {"combine"}
    assert names_used("x = deflated_sharpe(1)") & FORBIDDEN_NAMES == {"deflated_sharpe"}
    assert names_used("run_scan = 1") & FORBIDDEN_NAMES == {"run_scan"}
    assert names_used("row['gross']") & BRIEF_FORBIDDEN == {"gross"}
    assert names_used("frame.drift_free") & BRIEF_FORBIDDEN == {"drift_free"}
    assert names_used("pq.read_table(p, columns=['unit', 'net'])") & BRIEF_FORBIDDEN == {"unit", "net"}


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


def test_the_module_draws_nothing() -> None:
    source = Path(pos.__file__).read_text(encoding="utf-8")

    imported, called = imports_and_calls(source)

    assert "random" not in imported and "default_rng" not in called
    assert names_used(source) & {"default_rng", "random", "RandomState", "Generator"} == set()
    # The same reading sees a planted draw.
    planted_imports, planted_calls = imports_and_calls("import numpy.random\nrng = numpy.random.default_rng()")
    assert "random" in planted_imports and "default_rng" in planted_calls
