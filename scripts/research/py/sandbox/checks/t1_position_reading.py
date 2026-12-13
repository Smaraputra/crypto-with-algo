"""The descriptive reading of T1's stored positions: how much of the time each cell held a position, and on which side.

SANDBOX, exploration, no claim. Build brief 45. The command scores no configuration, charges no trial, names no
candidate and prints no Sharpe figure and no p-value. It reads from the closed T1 run only the bars each trade holds,
the side of each trade and the bars each coin has, and it states no count of trials. Nothing in it can revive,
re-score or nominate a cell of the run, and no later code may read its report.

    python -m sandbox.checks.t1_position_reading --out-root PATH --scan-json PATH --report PATH

`--scan-json` is the stored scan record of T1: the command reads only its keys `study` and `runId` (strings) and
refuses a study other than `t1_time_series`. `--out-root` is the sandbox output root that holds
`runs/<logged name>/<run id>`. `--report` is the JSON file to write: the command refuses a path inside `--out-root` and
an existing file, and writes the file with mode 600 (the helpers of `a3_implied_count`).

Three parts. `load_positions` verifies the run through `a3_implied_count.load_series` and adds, per kept cell, the bars
of each coin and the bars its long and its short trades hold (the hold rule of `k13_t1_exit_reading.load_cells`).
`position_row` is pure arithmetic on those three arrays of one cell: the share of bars held, the mean signed position
and the model figure `modelSpreadRatio`. `summarise` counts the rows by timeframe. Nothing in it judges a cell.

The model figure. In a one-coin model (positions of size 1, equal volatility on held and unheld bars, a mean return
that does not depend on the position) the true spread of the mean of a drift-free series, over the spread that a rule
of the scan assumes, is the root of 1 - q^2 / f, with q the mean signed position and f the share of bars held. Here it
is taken over the coins with equal weights, as the root of 1 - sum(q_c^2) / sum(f_c). It is a description under that
model, not a measurement of the spread of any cell.

Value discipline. No figure goes to the terminal: the command prints the path of the report and the line
"reading written", nothing else. A refusal prints one line "reading refused: <reason>" to stderr and exits 2. Any other
error prints "reading failed: <type of the error>" with no message and no traceback, and exits 2.
"""

from __future__ import annotations

import argparse
import math
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq

from sandbox import scan, t1_declaration
from sandbox.checks import a3_implied_count as a3
from sandbox.studies import t1_time_series

MARK = "SANDBOX, exploration, no claim"
WHAT = "T1 positions, descriptive reading of the stored trades: share of bars held and mean signed position"
STUDY = "t1_time_series"
GROUPS = ("all", "1h", "4h", "1d")
REASONS = ("time", "signal", "stop", "target", "trail", "end")
KIND_END = "end"
# A cell counts as always in the market when it holds a position on at least this share of its bars.
ALWAYS_IN = 0.99
# The edges of the groups of the model ratio: below the first, between each pair, and at least the last.
RATIO_EDGES = (0.5, 0.7, 0.9)
NOTE_DESCRIPTIVE = "descriptive, no candidate named, no configuration charged, no return read"
NOTE_MODEL = (
    "modelSpreadRatio is the root of 1 - sum(q_c^2) / sum(f_c) over the coins, a one-coin model taken with equal "
    "weights: it is not a measured spread"
)
NOTE_HOLDS = (
    "bars held are counted as the K13 reading counts them, so a bar with an intrabar exit and a new entry counts "
    "twice (coinsOverfull)"
)
NOTE_LIMIT = "this reading cannot revive, re-score or nominate a cell of the closed run"
POSITION_KEYS = (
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
)
SUMMARY_KEYS = ("cells", "alwaysIn", "ratioNone", "ratioBelow05", "ratio05to07", "ratio07to09", "ratioAtLeast09")

if GROUPS[1:] != tuple(t1_declaration.TIMEFRAMES):
    raise RuntimeError("the timeframe groups of the reading are not the timeframes of the T1 declaration")


def _fail(reason: str) -> scan.ScanError:
    return scan.ScanError(reason)


def load_positions(out_root: Path, study: str, run_id: str) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """The kept cells of one complete T1 run with their bar counts by coin and side, and the skipped counts.

    Returns `(cells, skipped)`, the cells in the order of the registry. Each cell is a dict with `cell` (the record
    id), `entry`, `exit`, `timeframe`, `symbols` (the coins of the cell in ascending order of their text), `bars`,
    `long_bars` and `short_bars` (three int64 arrays in the order of `symbols`) and `trades` (the number of trade
    rows). `skipped` is the dict of `a3_implied_count.load_series`, unchanged.
    """
    kept, skipped = a3.load_series(out_root, study, run_id)
    spec = scan.STUDIES[study]
    run_dir = out_root / "runs" / spec.logged_name / run_id
    daily_path = run_dir / t1_time_series.DAILY_FILE
    trades_path = run_dir / t1_time_series.TRADES_FILE
    cells: list[dict[str, Any]] = []
    for record_id, series in kept.items():
        try:
            parsed = t1_declaration.parse_cell_id(record_id)
        except t1_declaration.DeclarationError as exc:
            raise _fail("a kept record is not a cell of the T1 grid") from exc
        if parsed.delay != 0:
            raise _fail("a kept record is a cell of the delay arm")
        if parsed.timeframe != series["timeframe"]:
            raise _fail("a kept record has a timeframe other than the one in its id")

        daily = pq.read_table(
            daily_path, columns=["symbol", "bars"], filters=[("recordId", "=", record_id)]
        ).to_pandas()
        if len(daily) == 0:
            raise _fail("a kept cell has no daily row")
        daily["bars"] = daily["bars"].astype(np.int64)
        per_coin = daily.groupby("symbol", sort=True)["bars"].sum()
        symbols = [str(symbol) for symbol in per_coin.index]
        bars = per_coin.to_numpy(dtype=np.int64)
        if bool((bars <= 0).any()):
            raise _fail("a coin of a kept cell has no bars")
        index_of = {symbol: at for at, symbol in enumerate(symbols)}

        trades = pq.read_table(
            trades_path,
            columns=["symbol", "sign", "entryIdx", "exitIdx", "intrabar", "exitKind"],
            filters=[("recordId", "=", record_id)],
        ).to_pandas()
        sign = trades["sign"].to_numpy(dtype=np.int64)
        entry_idx = trades["entryIdx"].to_numpy(dtype=np.int64)
        exit_idx = trades["exitIdx"].to_numpy(dtype=np.int64)
        inside = trades["intrabar"].to_numpy(dtype=bool)
        kinds = [str(kind) for kind in trades["exitKind"].tolist()]
        if any(kind not in REASONS for kind in kinds):
            raise _fail("a trade has an exit kind that is not one of the six kinds")
        if bool((np.abs(sign) != 1).any()):
            raise _fail("a trade has a sign other than +1 or -1")
        at = np.array([index_of.get(str(symbol), -1) for symbol in trades["symbol"].tolist()], dtype=np.int64)
        if bool((at < 0).any()):
            raise _fail("a trade is on a coin that has no daily row")
        ended = np.array([kind == KIND_END for kind in kinds], dtype=bool)
        last = np.where(inside | ended, exit_idx, exit_idx - 1)
        holds = (last - entry_idx + 1).astype(np.int64)
        if bool((holds < 0).any()):
            raise _fail("a trade holds a negative number of bars")

        long_bars = np.zeros(len(symbols), dtype=np.int64)
        short_bars = np.zeros(len(symbols), dtype=np.int64)
        np.add.at(long_bars, at[sign == 1], holds[sign == 1])
        np.add.at(short_bars, at[sign == -1], holds[sign == -1])
        cells.append(
            {
                "cell": record_id,
                "entry": parsed.entry,
                "exit": parsed.exit,
                "timeframe": parsed.timeframe,
                "symbols": symbols,
                "bars": bars,
                "long_bars": long_bars,
                "short_bars": short_bars,
                "trades": int(len(trades)),
            }
        )
    return cells, skipped


def _whole(name: str, values: Any) -> np.ndarray:
    """A one-dimensional int64 array of whole numbers, else `ValueError`."""
    array = np.asarray(values)
    if array.ndim != 1 or array.dtype.kind not in "iu":
        raise ValueError(f"{name} must be a one-dimensional array of whole numbers")
    return array.astype(np.int64)


def _finite(value: float) -> float:
    """A Python float that is finite, else `ValueError`."""
    out = float(value)
    if not math.isfinite(out):
        raise ValueError("a figure of the reading is not finite")
    return out


def position_row(bars: Any, long_bars: Any, short_bars: Any) -> dict[str, Any]:
    """The position figures of one cell from three whole-number arrays of one length, one entry per coin.

    With N the sum of `bars`, L the sum of `long_bars` and S the sum of `short_bars`, and per coin
    `f_c = (long + short) / bars` and `q_c = (long - short) / bars`: the share held (L + S) / N, the long and the short
    share, the mean signed position (L - S) / N, the smallest and the largest q_c, the number of coins that hold more
    bars than they have, and `modelSpreadRatio`, the root of 1 - sum(q_c^2) / sum(f_c) (None when sum(f_c) is 0 or the
    term under the root is below 0). The shares pool the bars of the coins. Raises `ValueError` on an empty array,
    arrays of unequal lengths, a `bars` entry that is not above zero, a negative entry or an array that does not hold
    whole numbers.
    """
    bars_a = _whole("bars", bars)
    long_a = _whole("long_bars", long_bars)
    short_a = _whole("short_bars", short_bars)
    if len(bars_a) == 0:
        raise ValueError("the arrays are empty")
    if len(long_a) != len(bars_a) or len(short_a) != len(bars_a):
        raise ValueError("the arrays have different lengths")
    if bool((bars_a <= 0).any()):
        raise ValueError("a bars entry is not above zero")
    if bool((long_a < 0).any()) or bool((short_a < 0).any()):
        raise ValueError("a bars-held entry is negative")

    total = int(bars_a.sum())
    longs = int(long_a.sum())
    shorts = int(short_a.sum())
    held = (long_a + short_a) / bars_a
    signed = (long_a - short_a) / bars_a
    squares = float(np.sum(signed * signed))
    held_sum = float(np.sum(held))
    ratio: float | None = None
    if held_sum != 0.0:
        inner = 1.0 - squares / held_sum
        if inner >= 0.0:
            ratio = _finite(math.sqrt(inner))
    return {
        "coins": int(len(bars_a)),
        "coinBars": total,
        "heldShare": _finite((longs + shorts) / total),
        "longShare": _finite(longs / total),
        "shortShare": _finite(shorts / total),
        "meanPosition": _finite((longs - shorts) / total),
        "positionMin": _finite(np.min(signed)),
        "positionMax": _finite(np.max(signed)),
        "coinsOverfull": int(np.count_nonzero(long_a + short_a > bars_a)),
        "modelSpreadRatio": ratio,
    }


def summarise(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The counts of the rows, for all of them and for each timeframe.

    Each row needs `timeframe`, `heldShare` and `modelSpreadRatio`. For each of the groups of `GROUPS` the result holds
    `cells`, `alwaysIn` (the rows with `heldShare >= ALWAYS_IN`), `ratioNone` and the rows whose ratio lies below 0.5,
    from 0.5 to below 0.7, from 0.7 to below 0.9 and at least 0.9. A row with a timeframe other than 1h, 4h or 1d
    raises `ValueError`.
    """
    for row in rows:
        if any(key not in row for key in ("timeframe", "heldShare", "modelSpreadRatio")):
            raise ValueError("a row lacks a key the summary reads")
        if row["timeframe"] not in GROUPS[1:]:
            raise ValueError("a row has a timeframe that is not 1h, 4h or 1d")
    low, middle, high = RATIO_EDGES
    out: dict[str, Any] = {}
    for group in GROUPS:
        part = [row for row in rows if group == "all" or row["timeframe"] == group]
        ratios = [row["modelSpreadRatio"] for row in part if row["modelSpreadRatio"] is not None]
        counts = (
            len(part),
            sum(1 for row in part if row["heldShare"] >= ALWAYS_IN),
            sum(1 for row in part if row["modelSpreadRatio"] is None),
            sum(1 for ratio in ratios if ratio < low),
            sum(1 for ratio in ratios if low <= ratio < middle),
            sum(1 for ratio in ratios if middle <= ratio < high),
            sum(1 for ratio in ratios if ratio >= high),
        )
        out[group] = dict(zip(SUMMARY_KEYS, counts, strict=True))
    return out


def build_report(
    study: str, run_id: str, cells: Sequence[Mapping[str, Any]], skipped: Mapping[str, int]
) -> dict[str, Any]:
    """The report of one run: one row per cell in the order of `cells`, and the counts by timeframe."""
    rows: list[dict[str, Any]] = []
    for cell in cells:
        row: dict[str, Any] = {
            "cell": str(cell["cell"]),
            "timeframe": str(cell["timeframe"]),
            "entry": str(cell["entry"]),
            "exit": str(cell["exit"]),
            "trades": int(cell["trades"]),
        }
        row.update(position_row(cell["bars"], cell["long_bars"], cell["short_bars"]))
        rows.append(row)
    return {
        "mark": MARK,
        "what": WHAT,
        "study": study,
        "runId": run_id,
        "skippedCells": {reason: int(count) for reason, count in skipped.items()},
        "keptCells": len(cells),
        "alwaysInAtLeast": ALWAYS_IN,
        "notes": [NOTE_DESCRIPTIVE, NOTE_MODEL, NOTE_HOLDS, NOTE_LIMIT],
        "summary": summarise(rows),
        "cells": rows,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.checks.t1_position_reading")
    parser.add_argument("--out-root", required=True, metavar="PATH")
    parser.add_argument("--scan-json", required=True, metavar="PATH")
    parser.add_argument("--report", required=True, metavar="PATH")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    out_root, report = Path(args.out_root), Path(args.report)
    try:
        study, run_id = a3.read_scan_record(Path(args.scan_json))
        if study != STUDY:
            raise _fail(f"the scan record is not the record of the study {STUDY}")
        a3.check_report_path(out_root, report)
        cells, skipped = load_positions(out_root, study, run_id)
        payload = build_report(study, run_id, cells, skipped)
        a3.write_report(report, payload)
    except scan.ScanError as exc:
        print(f"reading refused: {' '.join(str(exc).split())}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"reading failed: {type(exc).__name__}", file=sys.stderr)
        return 2
    print(args.report)
    print("reading written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
