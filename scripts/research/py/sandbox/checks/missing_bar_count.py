"""Part A of build brief 35: a count of the days on which the day book sells a coin because the next day has no bar.

SANDBOX, exploration, no claim.

The sandbox's day book sells a coin at the close of day d when the coin has a bar on d and none on d + 1
(`book.daily_returns` marks that day `last_bar`, and `book.run_book` zeroes the weight and charges the exit on the
same day's row). For a coin that stops for good this sits near its settlement. For a hole inside a coin's life it is a
sale before a gap that nobody could know. This command counts how often that happens on the production panel of X1,
and nothing else. It changes no rule of any study.

    python -m sandbox.checks.missing_bar_count count --pulls DIR --out DIR --classes FILE

This is not a trial. The command charges no ledger line, computes no statistic and no p value, scores no cell, draws
nothing and uses no seed. Its output is never used to choose, change or drop a cell, a signal, a universe or a rule
of a later module.

Value discipline. Counts only. Nothing printed, written or put in an error message holds a price, a return, a ratio
of prices, a volume, a weight, a size of a reopening gap, a score, a position or a side. What may appear: coin symbols,
calendar years, day counts, hole lengths in days, band names, the sha256 of the output files and elapsed seconds. An
error prints the name of the exception class and nothing of its message, except the fixed messages of `CountError`.
The panel's volumes are read only through `book.decision_ranks`, which turns them into ranks inside the process.

Definitions, for a coin on the panel's day grid of T days. A SALE DAY is a day d with a bar on d and none on d + 1,
for d up to T - 2. The panel's last day is never a sale day: its `last_bar` flag is the end of the data. A sale is
FINAL when the explored span holds no later bar of the coin and INSIDE otherwise, and the HOLE of an inside sale is
the run of days up to the day before the coin's next bar. A FINAL sale late in December 2024 may be a hole that goes
on into the span that nobody reads, so FINAL means "no later bar in the explored span" and not "the coin was delisted".
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import sys
import time
import zipfile
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from sandbox import EXPLORE_END_MS, book, pulls
from sandbox.series import as_ms
from sandbox.x1_universe import UniverseData, load_classes, load_universe

SCHEMA = "missing-bar-count-1"
MARKING = "SANDBOX, exploration, no claim"
BANDS: tuple[tuple[str, int | None], ...] = (("all", None), ("u30", 30), ("u50", 50), ("u100", 100))
HOLE_BUCKETS = ("1", "2-3", "4-7", "gt7")
COUNT_COLUMNS = (
    "symbol",
    "year",
    "band",
    "coinDaysWithBar",
    "saleDays",
    "finalDays",
    "insideDays",
    "hole1",
    "hole2to3",
    "hole4to7",
    "holeOver7",
    "holeAbsent",
    "holeFlat",
    "holeMixed",
)
VALUE_COLUMNS = COUNT_COLUMNS[3:]
OUTPUT_NAMES = ("missing_bar_by_coin.csv", "missing_bar_by_year.csv", "missing_bar_total.json")
BARS_ID = "um-1d"
FUNDING_ID = "um-funding"
ALL = "ALL"
# The two file names that mark a run-log folder, typed in here because this module imports neither `runner` nor
# `runlog` (they are the values of `runlog.RUNS_FILE` and `runlog.INTENTS_FILE`).
LOG_FILE_NAMES = ("runs.jsonl", "intents.jsonl")
DAY_MS = book.DAY_MS
_INDEX = {name: i for i, name in enumerate(VALUE_COLUMNS)}
_BUCKET_COLUMN = {"1": "hole1", "2-3": "hole2to3", "4-7": "hole4to7", "gt7": "holeOver7"}


class CountError(ValueError):
    """Raised for a bad input. The message holds a class name, a file key or a number, never a data value."""


@dataclass(frozen=True)
class CountRow:
    """One row of a count table: a symbol or "ALL", a calendar year or "ALL", a band name and the integer columns."""

    symbol: str
    year: int | str
    band: str
    values: Mapping[str, int]


def bucket_of(length: int) -> str:
    """The hole length bucket: 1 gives '1', 2 and 3 give '2-3', 4 to 7 give '4-7', more give 'gt7'.

    Refuses a length below 1 (a hole has at least one day) and a length that is not an integer.
    """
    if isinstance(length, bool) or not isinstance(length, int | np.integer):
        raise CountError("a hole length must be an integer")
    if length < 1:
        raise CountError("a hole has at least one day")
    if length == 1:
        return "1"
    if length <= 3:
        return "2-3"
    if length <= 7:
        return "4-7"
    return "gt7"


def _years_of(days: np.ndarray) -> np.ndarray:
    """The calendar year (UTC) of each day open in milliseconds."""
    return days.astype("datetime64[ms]").astype("datetime64[Y]").astype(np.int64) + 1970


def _validate_arrays(
    bar: np.ndarray, present: np.ndarray, rank: np.ndarray, days: np.ndarray, symbols: Sequence[str]
) -> None:
    """Refuse shapes that differ, a bar day that is not present, bad days and an unsorted symbol list."""
    if bar.ndim != 2 or bar.dtype != np.bool_ or present.dtype != np.bool_:
        raise CountError("bar and present must be 2-D bool arrays")
    if present.shape != bar.shape or rank.shape != bar.shape:
        raise CountError("bar, present and rank must have one shape")
    if days.ndim != 1 or days.dtype != np.int64 or len(days) != bar.shape[0] or len(days) == 0:
        raise CountError("days must be a 1-D int64 array with one entry per row")
    if (days % DAY_MS != 0).any() or (np.diff(days) != DAY_MS).any():
        raise CountError("days must be consecutive whole UTC days")
    names = list(symbols)
    if len(names) != bar.shape[1] or names != sorted(set(names)):
        raise CountError("symbols must be ascending, unique and one per column")
    if (bar & ~present).any():
        raise CountError("a bar day is not present in the coin's file")


def _band_mask(column_rank: np.ndarray, limit: int | None) -> np.ndarray:
    """True where the rank is inside the band. A NaN rank is outside every band and inside only `all`."""
    if limit is None:
        return np.ones(len(column_rank), dtype=np.bool_)
    with np.errstate(invalid="ignore"):
        return np.asarray(column_rank <= limit, dtype=np.bool_)


def _row(symbol: str, year: int | str, band: str, vector: np.ndarray) -> CountRow:
    return CountRow(symbol, year, band, {name: int(v) for name, v in zip(VALUE_COLUMNS, vector, strict=True)})


def count_from_arrays(
    bar: np.ndarray,
    present: np.ndarray,
    rank: np.ndarray,
    days: np.ndarray,
    symbols: Sequence[str],
) -> list[CountRow]:
    """Every row of the three tables (per coin per band, per year per band, total per band) from arrays only.

    `bar` is (T, N) bool (the panel's `has_bar`), `present` is (T, N) bool (a row exists in the coin's file for that
    day, a superset of `bar`), `rank` is (T, N) float (the decision rank, NaN where none), `days` the (T,) int64 day
    opens in milliseconds. A sale day d has a bar on d and none on d + 1, d at most T - 2. It is FINAL when the coin
    has no bar after d, INSIDE otherwise, with a hole of at least one day whose days are classified by `present`
    (all absent, all flat or mixed). A sale is in a band when the rank read at the decision of day d is at or below the
    band's limit, NaN counting as outside. The year is the calendar year of the sale day. Refuses shapes that differ, a
    bar day that is not present, days that are not consecutive UTC days and an unsorted symbol list. Reads no file.
    """
    bar = np.asarray(bar)
    present = np.asarray(present)
    rank = np.asarray(rank, dtype=np.float64)
    days = np.asarray(days)
    _validate_arrays(bar, present, rank, days, symbols)
    t_len, n_coins = bar.shape
    years = _years_of(days)
    year_list = sorted({int(y) for y in years})
    year_index = np.searchsorted(np.array(year_list, dtype=np.int64), years)
    n_years, n_bands = len(year_list), len(BANDS)
    table = np.zeros((n_coins, n_years, n_bands, len(VALUE_COLUMNS)), dtype=np.int64)
    for j in range(n_coins):
        column = bar[:, j]
        in_band = [_band_mask(rank[:, j], limit) for _name, limit in BANDS]
        for b in range(n_bands):
            counted = column & in_band[b]
            table[j, :, b, _INDEX["coinDaysWithBar"]] = np.bincount(year_index[counted], minlength=n_years)
        bar_days = np.flatnonzero(column)
        sales = np.flatnonzero(column[:-1] & ~column[1:]) if t_len > 1 else np.empty(0, dtype=np.int64)
        for d in sales.tolist():
            later = bar_days[bar_days > d]
            final = len(later) == 0
            bucket = ""
            kind = ""
            if not final:
                reopening = int(later[0])
                bucket = bucket_of(reopening - d - 1)
                hole_rows = present[d + 1 : reopening, j]
                kind = "holeAbsent" if not hole_rows.any() else ("holeFlat" if hole_rows.all() else "holeMixed")
            for b in range(n_bands):
                if not in_band[b][d]:
                    continue
                cells = table[j, year_index[d], b]
                cells[_INDEX["saleDays"]] += 1
                if final:
                    cells[_INDEX["finalDays"]] += 1
                else:
                    cells[_INDEX["insideDays"]] += 1
                    cells[_INDEX[_BUCKET_COLUMN[bucket]]] += 1
                    cells[_INDEX[kind]] += 1
    rows: list[CountRow] = []
    for j, symbol in enumerate(symbols):
        for b, (band, _limit) in enumerate(BANDS):
            rows.append(_row(symbol, ALL, band, table[j, :, b].sum(axis=0)))
    for y, year in enumerate(year_list):
        for b, (band, _limit) in enumerate(BANDS):
            rows.append(_row(ALL, year, band, table[:, y, b].sum(axis=0)))
    for b, (band, _limit) in enumerate(BANDS):
        rows.append(_row(ALL, ALL, band, table[:, :, b].sum(axis=(0, 1))))
    return rows


def check_identities(rows: Sequence[CountRow]) -> None:
    """Refuse a table that breaks an identity of the brief (5.2). The message holds no count.

    Every row: sale days are final plus inside, inside days are the four buckets and also the three kinds, sale days do
    not exceed the coin-days with a bar. Within one (symbol, year), no column of u30 exceeds u50, which does not exceed
    u100, which does not exceed all. The per-coin rows sum to the total row of their band, and so do the per-year rows.
    """
    by_key: dict[tuple[str, int | str], dict[str, Mapping[str, int]]] = {}
    for row in rows:
        v = row.values
        if v["saleDays"] != v["finalDays"] + v["insideDays"]:
            raise CountError("identity broken: sale days")
        if v["insideDays"] != v["hole1"] + v["hole2to3"] + v["hole4to7"] + v["holeOver7"]:
            raise CountError("identity broken: hole buckets")
        if v["insideDays"] != v["holeAbsent"] + v["holeFlat"] + v["holeMixed"]:
            raise CountError("identity broken: hole kinds")
        if v["saleDays"] > v["coinDaysWithBar"]:
            raise CountError("identity broken: sales exceed bar days")
        by_key.setdefault((row.symbol, row.year), {})[row.band] = v
    order = ("u30", "u50", "u100", "all")
    for bands in by_key.values():
        for narrow, wide in zip(order, order[1:], strict=False):
            if narrow in bands and wide in bands and any(bands[narrow][c] > bands[wide][c] for c in VALUE_COLUMNS):
                raise CountError("identity broken: bands are not nested")
    for band, _limit in BANDS:
        total = next((r.values for r in rows if r.symbol == ALL and r.year == ALL and r.band == band), None)
        if total is None:
            raise CountError("a total row is missing")
        per_coin = [r.values for r in rows if r.symbol != ALL and r.year == ALL and r.band == band]
        per_year = [r.values for r in rows if r.symbol == ALL and r.year != ALL and r.band == band]
        for parts in (per_coin, per_year):
            if any(sum(p[c] for p in parts) != total[c] for c in VALUE_COLUMNS):
                raise CountError("identity broken: parts do not sum to the total")


def check_panel_equals_frames(panel: book.Panel, frames: Mapping[str, pd.DataFrame]) -> None:
    """Raise CountError('panel differs') unless `book.panel_from_frames(frames)` equals `panel` array for array.

    The comparison covers the days, the symbols and every field, NaN equal to NaN. A zero-row frame is left out, as
    `x1_universe.universe_from_frames` leaves it out. The message holds no number from the frames.
    """
    kept = {s: f for s, f in frames.items() if len(f) > 0}
    try:
        rebuilt = book.panel_from_frames(kept)
    except ValueError:
        raise CountError("panel differs") from None
    same = rebuilt.symbols == panel.symbols and np.array_equal(rebuilt.days, panel.days)
    if same:
        for name in ("open", "high", "low", "close", "volume", "quote_volume"):
            if not np.array_equal(getattr(rebuilt, name), getattr(panel, name), equal_nan=True):
                same = False
                break
    if not same:
        raise CountError("panel differs")


def check_out_dir(out_dir: Path, *inputs: Path) -> Path:
    """The resolved output folder, or CountError for each refusal of the `--out` rule.

    Refused: a folder that exists, a folder whose parent does not exist, a folder that lies inside one of `inputs`
    (the pulls folder), and a folder that holds, or whose ancestor holds, an entry named `runs.jsonl` or
    `intents.jsonl`, checked with `exists()` and never opened. The classes file is not part of the rule.
    """
    out = Path(out_dir).resolve()
    if out.exists():
        raise CountError("--out already exists")
    if not out.parent.exists():
        raise CountError("--out has no parent folder")
    for item in inputs:
        base = Path(item).resolve()
        if out == base or base in out.parents:
            raise CountError("--out lies inside an input folder")
    for folder in (out, *out.parents):
        if any((folder / name).exists() for name in LOG_FILE_NAMES):
            raise CountError("--out lies in or under a run-log folder")
    return out


def read_inputs(pulls_dir: Path, classes_path: Path) -> tuple[UniverseData, dict[str, pd.DataFrame]]:
    """The production universe (`x1_universe.load_universe`) and the frame of each symbol of its panel.

    The frames come from `pulls.load_bars`, the production reader. Reads files. A failing reader raises CountError with
    the exception class name and nothing else. Then `check_panel_equals_frames` runs, because the count must run on the
    production panel.

    # CHOICE: the frames are read again with `pulls.load_bars` and compared with the production panel, instead of
    # copying the private reader of `x1_universe`. Each daily file is read twice. A frame row that `panel_from_frames`
    # removed is visible only in the frame, which is why the frames are needed at all.
    """
    try:
        classes = load_classes(classes_path)
        bars_pull = pulls.open_pull(Path(pulls_dir) / BARS_ID)
        funding_pull = pulls.open_pull(Path(pulls_dir) / FUNDING_ID)
        universe = load_universe(bars_pull, funding_pull, classes)
        frames = {s: pulls.load_bars(bars_pull, s) for s in universe.panel.symbols}
    except CountError:
        raise
    except (ValueError, OSError, KeyError, zipfile.BadZipFile, zlib.error, EOFError) as exc:
        raise CountError(type(exc).__name__) from None
    check_panel_equals_frames(universe.panel, frames)
    return universe, frames


def present_matrix(panel: book.Panel, frames: Mapping[str, pd.DataFrame]) -> np.ndarray:
    """(T, N) bool: True where the frame of the column's symbol has a row on that day.

    Refuses a symbol of the panel with no frame, a row at or after the end of exploration (the loaders cut them) and a
    row outside the panel's day grid.
    """
    out = np.zeros(panel.open.shape, dtype=np.bool_)
    for j, symbol in enumerate(panel.symbols):
        if symbol not in frames:
            raise CountError("a symbol of the panel has no frame")
        times = as_ms(frames[symbol]["openTime"], "openTime")
        if (times >= EXPLORE_END_MS).any():
            raise CountError("a frame row lies at or after the end of exploration")
        if len(times) == 0:
            continue
        index = (times - int(panel.days[0])) // DAY_MS
        if (index < 0).any() or (index >= len(panel.days)).any():
            raise CountError("a frame row lies outside the panel's day grid")
        out[index, j] = True
    return out


def _csv_bytes(rows: Sequence[CountRow], *, keep: str) -> bytes:
    """The CSV of the rows of one table: `coin` rows (symbol set, year ALL) or `year` rows (symbol ALL, year set)."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(COUNT_COLUMNS)
    for row in rows:
        is_coin = row.symbol != ALL and row.year == ALL
        is_year = row.symbol == ALL and row.year != ALL
        if (keep == "coin" and is_coin) or (keep == "year" and is_year):
            writer.writerow([row.symbol, row.year, row.band, *(row.values[c] for c in VALUE_COLUMNS)])
    return buffer.getvalue().encode("utf-8")


def _write_new(path: Path, data: bytes) -> None:
    with path.open("xb") as handle:
        handle.write(data)


def write_outputs(out_dir: Path, rows: Sequence[CountRow], summary: Mapping[str, Any]) -> dict[str, str]:
    """Create `out_dir` (mode 0o700, refused if it exists), the three files exclusively, return name -> sha256."""
    out_dir = Path(out_dir)
    out_dir.mkdir(mode=0o700)
    os.chmod(out_dir, 0o700)
    totals = {r.band: {c: r.values[c] for c in VALUE_COLUMNS} for r in rows if r.symbol == ALL and r.year == ALL}
    document = dict(summary)
    document["bands"] = totals
    texts = {
        OUTPUT_NAMES[0]: _csv_bytes(rows, keep="coin"),
        OUTPUT_NAMES[1]: _csv_bytes(rows, keep="year"),
        OUTPUT_NAMES[2]: (json.dumps(document, sort_keys=True, indent=1, allow_nan=False) + "\n").encode("utf-8"),
    }
    hashes: dict[str, str] = {}
    for name in OUTPUT_NAMES:
        _write_new(out_dir / name, texts[name])
        hashes[name] = hashlib.sha256(texts[name]).hexdigest()
    return hashes


def _summary(panel: book.Panel) -> dict[str, Any]:
    """The fixed part of the total file: schema, marking, the number of coins and days and the statements."""
    return {
        "schema": SCHEMA,
        "marking": MARKING,
        "coins": len(panel.symbols),
        "days": len(panel.days),
        "notes": [
            "A sale day is a day with a bar followed by a day with no bar. The last day of the panel is never one.",
            "FINAL means no later bar of the coin in the explored span. A final day late in December 2024 may be a "
            "hole that goes on into the span that nobody reads.",
            "The band is the rank read at the decision of the sale day, not the rank at which a coin was bought.",
            "No price, return, weight or side is held in this file.",
            "This is not a trial, and the counts are never an input of a design.",
        ],
    }


def _report_error(exc: Exception) -> None:
    """Print one line on stderr: the fixed message of a CountError, else only the exception class name."""
    if isinstance(exc, CountError):
        print(f"bad input: {exc}", file=sys.stderr)
    else:
        print(f"bad input: {type(exc).__name__}", file=sys.stderr)


def run_count(args: argparse.Namespace) -> int:
    """Run the command: exit 0 on success, 2 on a refusal or a data error."""
    started = time.monotonic()
    try:
        out = check_out_dir(Path(args.out), Path(args.pulls))
        universe, frames = read_inputs(Path(args.pulls), Path(args.classes))
        panel = universe.panel
        bar = book.has_bar(panel)
        present = present_matrix(panel, frames)
        rank = book.decision_ranks(panel)
        rows = count_from_arrays(bar, present, rank, panel.days, panel.symbols)
        check_identities(rows)
        hashes = write_outputs(out, rows, _summary(panel))
    except (ValueError, OSError, KeyError, ArithmeticError, RuntimeError) as exc:
        _report_error(exc)
        return 2
    lines: list[str] = []
    for row in rows:
        if row.symbol == ALL and row.year == ALL:
            v = row.values
            lines.append(
                f"{row.band}: coinDaysWithBar {v['coinDaysWithBar']}, saleDays {v['saleDays']}, "
                f"finalDays {v['finalDays']}, insideDays {v['insideDays']}, hole1 {v['hole1']}, "
                f"hole2to3 {v['hole2to3']}, hole4to7 {v['hole4to7']}, holeOver7 {v['holeOver7']}, "
                f"holeAbsent {v['holeAbsent']}, holeFlat {v['holeFlat']}, holeMixed {v['holeMixed']}"
            )
    lines.extend(f"{out / name} sha256 {hashes[name]}" for name in OUTPUT_NAMES)
    lines.append(f"elapsed {time.monotonic() - started:.1f}")
    print("\n".join(lines))
    return 0


def build_parser() -> argparse.ArgumentParser:
    """The parser: one subcommand, `count`."""
    parser = argparse.ArgumentParser(prog="python -m sandbox.checks.missing_bar_count")
    commands = parser.add_subparsers(dest="command", required=True)
    count = commands.add_parser("count", help="count the sale days of the day book on the um-1d pull")
    count.add_argument("--pulls", required=True, help="a folder that holds the um-1d and um-funding pull folders")
    count.add_argument("--out", required=True, help="a new folder for the three output files")
    count.add_argument("--classes", required=True, help="the X1 classes file")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse the command line and run the count."""
    args = build_parser().parse_args(argv)
    return run_count(args)


if __name__ == "__main__":
    raise SystemExit(main())
