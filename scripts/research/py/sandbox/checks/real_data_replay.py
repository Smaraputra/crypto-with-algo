"""Part B of build brief 35: a replay of the orders of declared cells at cut instants, on the real explored history.

SANDBOX, exploration, no claim.

    python -m sandbox.checks.real_data_replay replay --pulls DIR --export DIR --classes FILE --out DIR [--path P]

For each production path (X1, XS2, the C1m books and single coins, T1) the command rebuilds the ORDERS of a fixed list
of declared cells twice, once from the full explored history and once from the history cut at an instant, and compares
every order at or before the cut for exact equality (`numpy.array_equal` semantics with NaN equal to NaN, no
tolerance). It writes counts of orders compared and orders that differ, and for a difference the day index and the
coin. It never prints or writes a value.

This is not a trial. The command charges no ledger line, scores no configuration, computes no statistic and no p value,
draws nothing and uses no seed. Its output is never used to choose, change or drop a cell, a signal, a universe or a
rule of a later module. `run_book` and `run_cell` compute returns inside the process, as every test does, and no return
leaves it.

What the replay can and cannot show (said again in the summary file and after the hashes):

1. A comparison of prefixes cannot see an order at the open of day d that reads day d's own close, high, low or
   volume. Both frames hold day d. That is the job of the phase tests.
2. Everything compared lies at or before the cut. The two hindsights of the day book (the exit at the close of d
   because d + 1 has no bar, and the zeroing of a goal because the fill day has no bar) concern the day AFTER the cut
   row. The first shows only at a cut where row k - 1 is the last bar before a hole: the cut frame leaves its exit
   uncharged and the full frame charges it. That difference sits in `traded` at row k - 1 and is reported under the kind
   `tradedEdge`, the signature of the sale and not a failure of the replay. It is the signature only for a coin with no
   bar on day k. Any other edge difference is `tradedEdgeUnexplained` and a finding. A cut where `edgeHeldNoNextBar`
   is 0 showed nothing about the sale.
3. A difference in any other kind is a finding for the lead. The command reports it and stops nothing.
4. The T1 replay cuts the final frames of `load_coin_bars`. By the code this equals loading a cut series, and the
   replay does not exercise it: equal by code, not exercised. A 4h bar exists only if all four hourly rows of its bucket
   exist, which no cut can show.
5. XS2 runs with no masked months, so the masking of unusable months is not exercised.
6. Funding enters no order, so funding rates are not compared. The C1m `fund` score reads funding and is compared as a
   score.
7. REACH OF A CUT. A dependence of row t on a later row s is seen only if a cut falls in (t, s]. A look-ahead that is
   active on some rows only is seen only where a cut lands on it. The replay has 32 fixed instants and the hole cuts.
   The every-cut tests close this on synthetic frames only.
8. A cut frame's last bar is the cut's last day, so anything computed from a coin's LAST bar on the panel differs near
   the cut by construction. `maxDepth` shows how far from the cut such differences reach.
9. NOT A TRIAL, AND NEVER AN INPUT OF A DESIGN.

Value discipline. Counts only: coin symbols, day or bar indices, calendar dates, counts, bucket names, sha256 of the
output files and elapsed seconds. An error prints the name of the exception class and nothing of its message, except
the fixed messages of `ReplayError`. The C1m metrics are read only through the production reader, for the ten signal
coins only.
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
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from sandbox import (
    EXPLORE_END_MS,
    book,
    c1m_cells,
    c1m_declaration,
    c1m_features,
    c1m_single,
    pulls,
    t1_bars,
    t1_cells,
    t1_declaration,
    x1_cells,
    x1_declaration,
    xs2_cells,
    xs2_declaration,
    xs2_features,
)
from sandbox.bars import INTERVAL_MS, funding_settlement_hour
from sandbox.series import as_ms
from sandbox.studies import c1m_carry_positioning, t1_time_series
from sandbox.x1_universe import UniverseData, iso_day, load_classes, load_universe, universe_from_frames

SCHEMA = "real-data-replay-1"
MARKING = "SANDBOX, exploration, no claim"
ORDER_KINDS = (
    "rank",
    "score",
    "target",
    "held",
    "traded",
    "exits",
    "tradedEdge",
    "tradedEdgeUnexplained",
    "states",
    "episodes",
    "positionAtOpen",
    "trades",
)
POSITION_KINDS = ("target", "held", "traded", "states", "positionAtOpen")
CUT_KINDS = ("quarter", "mid", "before_hole", "after_hole")
HOLE_KINDS = ("before_hole", "after_hole")
PATHS = ("x1", "xs2", "c1m", "t1")
OUTPUT_NAMES = ("replay_rows.csv", "replay_summary.json")
CSV_COLUMNS = (
    "path",
    "cell",
    "cutKind",
    "kind",
    "cuts",
    "ordersCompared",
    "ordersNonZero",
    "ordersDiffer",
    "maxDepth",
    "edgeHeldNoNextBar",
    "firstDiffDay",
    "firstDiffSymbol",
)
# The two file names that mark a run-log folder, typed in here because this module imports neither `runner` nor
# `runlog` (they are the values of `runlog.RUNS_FILE` and `runlog.INTENTS_FILE`).
LOG_FILE_NAMES = ("runs.jsonl", "intents.jsonl")
BARS_ID = "um-1d"
FUNDING_ID = "um-funding"
SPOT_ID = "spot-1d"
METRICS_ID = "um-metrics"
HOURLY_ID = "um-1h"
DAY_MS = book.DAY_MS
HOLE_COIN_COUNT = 5
STATEMENTS = (
    "A comparison of prefixes cannot see an order at the open of day d that reads day d's own close, high, low or "
    "volume. That is the job of the phase tests.",
    "The sale of a coin at the close of d because d + 1 has no bar shows only as tradedEdge at a cut before a hole. "
    "A cut where edgeHeldNoNextBar is 0 showed nothing about it.",
    "A difference in any kind other than tradedEdge is a finding for the lead. The command stops nothing.",
    "The T1 replay cuts the final frames of the loader: equal by code, not exercised.",
    "XS2 runs with no masked months. Funding rates are not compared.",
    "A dependence of row t on a later row s is seen only if a cut falls in (t, s]. 32 fixed instants and the hole cuts "
    "are used.",
    "Anything computed from a coin's last bar on the panel differs near the cut by construction. "
    "maxDepth shows how far.",
    "For the signals built from metrics the C1m book ranks the ten signal coins, which is not the study's book.",
    "The C1m path leaves out a hole cut before the close of the first day on which all ten signal coins have had a "
    "bar. holeCuts of c1m counts the hole cuts kept.",
    "This is not a trial, and the counts are never an input of a design.",
    "No price, return, weight, score or side is held in these files.",
)

ProgressFn = Callable[[str], None]


class ReplayError(ValueError):
    """Raised for a bad input or a refusal. The message holds a class name, a count or a fixed text, never a value."""


@dataclass(frozen=True)
class Cut:
    """One cut instant in UTC milliseconds and its kind (`quarter`, `mid`, `before_hole` or `after_hole`)."""

    kind: str
    ms: int

    def __post_init__(self) -> None:
        if self.kind not in CUT_KINDS:
            raise ReplayError("unknown cut kind")


@dataclass(frozen=True)
class Diff:
    """The first difference of a comparison: a day or bar index and a symbol, nothing else."""

    path: str
    cell: str
    cut_kind: str
    kind: str
    day: int
    symbol: str


@dataclass
class Tally:
    """Counts of one comparison: orders compared, orders non-zero in the full frame, orders that differ."""

    compared: int = 0
    differ: int = 0
    first: Diff | None = None
    nonzero: int = 0
    max_depth: int | None = None

    def merge(self, other: Tally) -> None:
        """Add another tally in: counts add, the deepest depth and the first difference of the earlier one are kept."""
        self.compared += other.compared
        self.differ += other.differ
        self.nonzero += other.nonzero
        if self.first is None:
            self.first = other.first
        if other.max_depth is not None:
            self.max_depth = other.max_depth if self.max_depth is None else max(self.max_depth, other.max_depth)


@dataclass
class ReplayRow:
    """One row of the replay table: counts summed over the cuts of one (path, cell, cut kind, order kind)."""

    path: str
    cell: str
    cut_kind: str
    kind: str
    cuts: int = 0
    compared: int = 0
    nonzero: int = 0
    differ: int = 0
    max_depth: int | None = None
    edge_held: int | None = None
    first: Diff | None = None


class Accumulator:
    """The rows of a run, keyed by (path, cell, cut kind, order kind), and the hole cuts found per path."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str, str, str], ReplayRow] = {}
        self.hole_cuts: dict[str, int] = {}

    def add(self, path: str, cell: str, cut_kind: str, kind: str, tally: Tally, edge_held: int | None = None) -> None:
        """Add one cut's tally to its row. A refusal: an unknown path, cut kind or order kind."""
        if path not in PATHS or cut_kind not in CUT_KINDS or kind not in ORDER_KINDS:
            raise ReplayError("unknown path, cut kind or order kind")
        key = (path, cell, cut_kind, kind)
        row = self._rows.setdefault(key, ReplayRow(path, cell, cut_kind, kind))
        row.cuts += 1
        row.compared += tally.compared
        row.nonzero += tally.nonzero
        row.differ += tally.differ
        if tally.max_depth is not None:
            row.max_depth = tally.max_depth if row.max_depth is None else max(row.max_depth, tally.max_depth)
        if edge_held is not None:
            row.edge_held = edge_held if row.edge_held is None else row.edge_held + edge_held
        if row.first is None:
            row.first = tally.first

    def rows(self, path: str | None = None) -> list[ReplayRow]:
        """The rows, of one path or of all, sorted by path, cell, cut kind and order kind."""
        chosen = [r for r in self._rows.values() if path is None or r.path == path]
        return sorted(
            chosen, key=lambda r: (PATHS.index(r.path), r.cell, CUT_KINDS.index(r.cut_kind), ORDER_KINDS.index(r.kind))
        )


# ---------------------------------------------------------------------------------------------------------------------
# 1. Cut instants and cut frames
# ---------------------------------------------------------------------------------------------------------------------


def _utc_ms(year: int, month: int, day: int) -> int:
    return int(datetime(year, month, day, tzinfo=UTC).timestamp()) * 1000


def quarter_cuts() -> tuple[int, ...]:
    """The 16 instants 2021-01-01, 2021-04-01 ... 2024-10-01, 00:00 UTC, in milliseconds, from the calendar."""
    return tuple(_utc_ms(year, month, 1) for year in range(2021, 2025) for month in (1, 4, 7, 10))


def mid_cuts() -> tuple[int, ...]:
    """The 16 instants 2021-02-17, 2021-05-17 ... 2024-11-17, 00:00 UTC, in milliseconds, from the calendar."""
    return tuple(_utc_ms(year, month, 17) for year in range(2021, 2025) for month in (2, 5, 8, 11))


QUARTER_CUTS = quarter_cuts()
MID_CUTS = mid_cuts()
ALL_CUTS = tuple(Cut("quarter", ms) for ms in QUARTER_CUTS) + tuple(Cut("mid", ms) for ms in MID_CUTS)


def check_cut_ms(cut_ms: int) -> int:
    """The cut instant, or ReplayError for an instant at or after the end of exploration or not a positive integer."""
    if isinstance(cut_ms, bool) or not isinstance(cut_ms, int | np.integer) or cut_ms <= 0:
        raise ReplayError("a cut must be a positive integer number of milliseconds")
    if cut_ms >= EXPLORE_END_MS:
        raise ReplayError("a cut lies at or after the end of exploration")
    return int(cut_ms)


def cut_day_frames(frames: Mapping[str, pd.DataFrame], cut_ms: int) -> dict[str, pd.DataFrame]:
    """The rows whose open plus one day is at or before `cut_ms`, index reset, for every key (a coin with no row before
    the cut gets an empty frame). Refuses a cut at or after the end of exploration."""
    cut = check_cut_ms(cut_ms)
    out: dict[str, pd.DataFrame] = {}
    for symbol, frame in frames.items():
        opens = as_ms(frame["openTime"], "openTime")
        out[symbol] = frame[opens + DAY_MS <= cut].reset_index(drop=True)
    return out


def cut_time_frames(frames: Mapping[str, pd.DataFrame], cut_ms: int, column: str = "time") -> dict[str, pd.DataFrame]:
    """The rows whose `column` is before `cut_ms` (metrics), index reset. Refuses a cut at or after the end of
    exploration."""
    cut = check_cut_ms(cut_ms)
    out: dict[str, pd.DataFrame] = {}
    for symbol, frame in frames.items():
        times = as_ms(frame[column], column)
        out[symbol] = frame[times < cut].reset_index(drop=True)
    return out


def cut_funding_frames(frames: Mapping[str, pd.DataFrame], cut_ms: int) -> dict[str, pd.DataFrame]:
    """The funding rows whose time rounded to the hour (as the production reader assigns it) is before `cut_ms`.

    A plain `time < cut` would keep a settlement whose raw time is before the cut and whose rounded hour is the cut.
    """
    cut = check_cut_ms(cut_ms)
    out: dict[str, pd.DataFrame] = {}
    for symbol, frame in frames.items():
        times = as_ms(frame["time"], "time")
        out[symbol] = frame[funding_settlement_hour(times) < cut].reset_index(drop=True)
    return out


def largest_hole(open_times: Sequence[int] | np.ndarray, step: int) -> tuple[int, int, int] | None:
    """(index of the last bar before the largest hole, index of the first bar after it, length in steps), from bar
    times only, or None when there is no hole. Ties go to the earliest hole. Reads no price. Refuses times that do not
    increase."""
    times = np.asarray(open_times, dtype=np.int64)
    if times.ndim != 1 or isinstance(step, bool) or not isinstance(step, int | np.integer) or step < 1:
        raise ReplayError("open times must be 1-D and the step a positive integer")
    if len(times) < 2:
        return None
    gaps = np.diff(times)
    if (gaps <= 0).any():
        raise ReplayError("open times must increase")
    missing = gaps // int(step) - 1
    i = int(np.argmax(missing))
    if missing[i] <= 0:
        return None
    return i, i + 1, int(missing[i])


def day_hole_cuts(panel: book.Panel, count: int = HOLE_COIN_COUNT) -> tuple[Cut, ...]:
    """The two hole cuts (`before_hole`, `after_hole`) of the `count` coins with the longest INSIDE holes on the panel,
    ties by symbol ascending. Read from bar existence only. A cut at or after the end of exploration is left out."""
    bar = book.has_bar(panel)
    holes: list[tuple[int, str, int, int]] = []
    for j, symbol in enumerate(panel.symbols):
        times = panel.days[bar[:, j]]
        found = largest_hole(times, DAY_MS)
        if found is not None:
            before, after, length = found
            holes.append((-length, symbol, int(times[before]), int(times[after])))
    holes.sort()
    cuts: list[Cut] = []
    for _neg, _symbol, t_before, t_after in holes[:count]:
        for kind, open_time in (("before_hole", t_before), ("after_hole", t_after)):
            if open_time + DAY_MS < EXPLORE_END_MS:
                cuts.append(Cut(kind, open_time + DAY_MS))
    return tuple(dict.fromkeys(cuts))


# ---------------------------------------------------------------------------------------------------------------------
# 2. The comparison
# ---------------------------------------------------------------------------------------------------------------------


def _as_matrix(values: object) -> np.ndarray:
    arr = np.asarray(values)
    if arr.ndim == 1:
        return arr[:, None]
    if arr.ndim != 2:
        raise ReplayError("orders must be 1-D or 2-D arrays")
    return arr


def _same(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    if a.dtype.kind in "fc" or b.dtype.kind in "fc":
        x = a.astype(np.float64)
        y = b.astype(np.float64)
        return (x == y) | (np.isnan(x) & np.isnan(y))
    return a == b


def _nonzero(a: np.ndarray) -> np.ndarray:
    if a.dtype.kind in "fc":
        return ~np.isnan(a) & (a != 0.0)
    return a != 0


def compare_prefix(
    full: object,
    cut: object,
    full_symbols: Sequence[str],
    cut_symbols: Sequence[str],
    rows: int,
    *,
    path: str,
    cell: str,
    cut_kind: str,
    kind: str,
    days: np.ndarray,
    first_row: int = 0,
) -> Tally:
    """Compare rows `first_row` to `rows - 1` of two order matrices by SYMBOL.

    Counts one order per (row, symbol of the cut) and one per column of the full matrix that the cut lacks (such a
    column must hold no bar and no weight: it differs if it holds a finite non-zero value). NaN equals NaN, nothing
    else is tolerated. The tally carries the first difference as (row index, symbol) and the largest distance in rows
    between a difference and the last compared row. Prints nothing and holds no value. Refuses a cut symbol that the
    full matrix lacks, shapes that do not match their symbols and rows beyond the matrices or `days`.
    """
    a = _as_matrix(full)
    b = _as_matrix(cut)
    if a.shape[1] != len(full_symbols) or b.shape[1] != len(cut_symbols):
        raise ReplayError("a matrix does not match its symbols")
    if first_row < 0 or rows < first_row or rows > len(days) or rows > a.shape[0] or rows > b.shape[0]:
        raise ReplayError("rows lie beyond the matrices")
    index = {s: j for j, s in enumerate(full_symbols)}
    if any(s not in index for s in cut_symbols):
        raise ReplayError("a cut symbol is not in the full frame")
    tally = Tally()
    cols = [index[s] for s in cut_symbols]
    left = a[first_row:rows][:, cols]
    right = b[first_row:rows]
    bad = ~_same(left, right)
    tally.compared += int(bad.size)
    tally.nonzero += int(_nonzero(left).sum())
    candidates: list[tuple[int, str]] = []
    if bad.any():
        tally.differ += int(bad.sum())
        found = np.argwhere(bad)
        r0, c0 = int(found[0][0]), int(found[0][1])
        candidates.append((first_row + r0, cut_symbols[c0]))
        candidates.append((first_row + int(found[:, 0].min()), cut_symbols[int(found[found[:, 0].argmin()][1])]))
    cut_set = set(cut_symbols)
    lacking = [j for j, s in enumerate(full_symbols) if s not in cut_set]
    for j in lacking:
        tally.compared += 1
        column = _nonzero(a[first_row:rows, j])
        if column.any():
            tally.differ += 1
            candidates.append((first_row + int(np.argmax(column)), full_symbols[j]))
    if candidates:
        row, symbol = min(candidates)
        tally.first = Diff(path, cell, cut_kind, kind, int(row), symbol)
        tally.max_depth = int(rows - 1 - min(r for r, _s in candidates))
    return tally


def _relabel(tally: Tally, cell: str) -> Tally:
    first = None if tally.first is None else replace(tally.first, cell=cell)
    return Tally(tally.compared, tally.differ, first, tally.nonzero, tally.max_depth)


# ---------------------------------------------------------------------------------------------------------------------
# 3. The orders of a day book cell
# ---------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DayOrders:
    """The orders of one `mom` cell of a day path: rank, raw score, target, held weight, traded notional and exits."""

    rank: np.ndarray
    score: np.ndarray
    target: np.ndarray
    held: np.ndarray
    traded: np.ndarray
    exits: np.ndarray


def day_orders(
    prep: Any, score: np.ndarray, carrier: book.Cell, *, H: int, U: int, weights: str, delay: int
) -> DayOrders:
    """The orders of one `mom` cell of a day path (rank, score, target, W, traded, exits).

    `prep` is the path's prepared panel: `x1_cells.Prepared`, or the result of `prepare_xs2` or `prepare_c1m` (which
    carry the same fields under `.base`). The book is built as the production cell book is: `book.restrict(score,
    book.stale_lags(carrier))`, then `book.run_book` with the panel, the returns, the last-bar flags, the rank, the cost
    array at the study's tail and the funding arrays, as the production cell book does. Refuses a `H`,
    `U`, `weights` or `delay` that differs from the carrier's. Only `mom` cells are passed: the production
    `rev` book is the mirror of the `mom` book.
    """
    if (H, U, weights, delay) != (carrier.H, carrier.U, carrier.weights, carrier.delay):
        raise ReplayError("the cell parameters differ from the carrier's")
    base = getattr(prep, "base", prep)
    fresh = book.restrict(score, book.stale_lags(carrier))
    bar = book.has_bar(base.panel)
    target = book.target_weights(fresh, base.rank, bar, U=U, weights=weights)
    run = book.run_book(
        base.panel,
        base.R,
        base.last_bar,
        fresh,
        base.rank,
        base.cost50,
        base.rate_open,
        base.rate_intraday,
        H=H,
        U=U,
        weights=weights,
        delay=delay,
    )
    return DayOrders(base.rank, score, target, run.W, run.traded, run.exits)


@dataclass(frozen=True)
class CellSpec:
    """One replayed line: its id, the carrier `book.Cell` and the signal name, lookback and skip of its score."""

    cell_id: str
    carrier: book.Cell
    signal: str
    L: int
    S: int


@dataclass
class DayState:
    """A path's inputs at one instant: the panel, the prepared arrays, a score reader and an optional extra."""

    panel: book.Panel
    prep: Any
    score_of: Callable[[CellSpec], np.ndarray]
    extra: Any = None


def _first_and_last(cells: Sequence[Any]) -> tuple[Any, ...]:
    return tuple(dict.fromkeys((cells[0], cells[-1])))


def x1_cell_list() -> tuple[book.Cell, ...]:
    """The first and the last declared `mom` cell of each X1 signal (6 cells, delay 0)."""
    out: list[book.Cell] = []
    every = x1_declaration.expand_cells()
    for signal in x1_declaration.SIGNALS:
        own = [c for c in every if c.signal == signal and c.direction == "mom"]
        out.extend(_first_and_last(own))
    return tuple(out)


def xs2_cell_list() -> tuple[xs2_declaration.XS2Cell, ...]:
    """The first and the last declared `mom` cell of each XS2 signal (4 cells, delay 0)."""
    out: list[xs2_declaration.XS2Cell] = []
    every = xs2_declaration.expand_cells()
    for signal in xs2_declaration.SIGNALS:
        own = [c for c in every if c.signal == signal and c.direction == "mom"]
        out.extend(_first_and_last(own))
    return tuple(out)


def c1m_book_cell_list() -> tuple[c1m_declaration.C1mCell, ...]:
    """The first and the last declared `mom` book cell of each C1m book signal (16 cells, delay 0)."""
    out: list[c1m_declaration.C1mCell] = []
    every = c1m_declaration.expand_book_cells()
    for signal in c1m_declaration.BOOK_SIGNALS:
        own = [c for c in every if c.signal == signal and c.direction == "mom"]
        out.extend(_first_and_last(own))
    return tuple(out)


def c1m_single_cell_list() -> tuple[c1m_declaration.C1mSingleCell, ...]:
    """The first and the last declared single-coin cell of each (signal, direction), both directions (28 cells)."""
    out: list[c1m_declaration.C1mSingleCell] = []
    every = c1m_declaration.expand_single_cells()
    for signal in c1m_declaration.SINGLE_SIGNALS:
        for direction in c1m_declaration.SINGLE_DIRECTIONS:
            own = [c for c in every if c.signal == signal and c.direction == direction]
            out.extend(_first_and_last(own))
    return tuple(out)


def t1_cell_list() -> tuple[t1_declaration.Cell, ...]:
    """The 36 delay-0 T1 cells: per timeframe, the first declared entry of each family crossed with the first declared
    exit of each exit kind."""
    entries: list[str] = []
    seen_families: set[str] = set()
    for entry, family in t1_declaration.ENTRIES:
        if family not in seen_families:
            seen_families.add(family)
            entries.append(entry)
    exits: list[str] = []
    seen_kinds: set[str] = set()
    for exit_id, row in t1_declaration.EXITS.items():
        if row["kind"] not in seen_kinds:
            seen_kinds.add(row["kind"])
            exits.append(exit_id)
    return tuple(c for c in t1_declaration.expand_cells() if c.entry in entries and c.exit in exits)


def x1_specs(cells: Sequence[book.Cell] | None = None) -> tuple[CellSpec, ...]:
    """The X1 lines (each cell at delay 0 and 1) as specs."""
    out: list[CellSpec] = []
    for base_cell in x1_cell_list() if cells is None else cells:
        for delay in (0, 1):
            cell = replace(base_cell, delay=delay)
            out.append(CellSpec(book.cell_id(cell), cell, cell.signal, cell.L, cell.S))
    return tuple(out)


def xs2_specs(cells: Sequence[xs2_declaration.XS2Cell] | None = None) -> tuple[CellSpec, ...]:
    """The XS2 lines (each cell at delay 0 and 1) as specs, with the carrier cell of the engine."""
    out: list[CellSpec] = []
    for base_cell in xs2_cell_list() if cells is None else cells:
        for delay in (0, 1):
            cell = replace(base_cell, delay=delay)
            out.append(CellSpec(xs2_declaration.line_id(cell), xs2_declaration.carrier(cell), cell.signal, cell.L, 0))
    return tuple(out)


def c1m_specs(cells: Sequence[c1m_declaration.C1mCell] | None = None) -> tuple[CellSpec, ...]:
    """The C1m book lines (each cell at delay 0 and 1) as specs, with the carrier cell of the engine."""
    out: list[CellSpec] = []
    for base_cell in c1m_book_cell_list() if cells is None else cells:
        for delay in (0, 1):
            cell = replace(base_cell, delay=delay)
            out.append(CellSpec(c1m_declaration.cell_id(cell), c1m_declaration.carrier(cell), cell.signal, cell.L, 0))
    return tuple(out)


def compare_day_cell(
    acc: Accumulator,
    path: str,
    cell_id: str,
    cut_kind: str,
    full: DayOrders,
    cut: DayOrders,
    full_panel: book.Panel,
    cut_panel: book.Panel,
) -> None:
    """Compare one cell's orders of the full and the cut frame and add the tallies to `acc`.

    k is the number of rows of the cut panel. `rank`, `score`, `target` and `held` rows 0 to k - 1, `traded` and
    `exits` rows 0 to k - 2. Row k - 1 of `traded` is reported separately: `tradedEdge` for the coins with no bar on day
    k in the full frame (the signature of the missing-bar sale), `tradedEdgeUnexplained` for the others.
    """
    k = len(cut_panel.days)
    fs, cs = full_panel.symbols, cut_panel.symbols
    days = full_panel.days
    common = {"path": path, "cell": cell_id, "cut_kind": cut_kind, "days": days}
    steps = (
        ("rank", full.rank, cut.rank, k),
        ("score", full.score, cut.score, k),
        ("target", full.target, cut.target, k),
        ("held", full.held, cut.held, k),
        ("traded", full.traded, cut.traded, k - 1),
    )
    for kind, a, b, rows in steps:
        acc.add(path, cell_id, cut_kind, kind, compare_prefix(a, b, fs, cs, rows, kind=kind, **common))
    acc.add(
        path,
        cell_id,
        cut_kind,
        "exits",
        compare_prefix(full.exits, cut.exits, ("ALL",), ("ALL",), k - 1, kind="exits", **common),
    )
    if k >= len(days):
        return
    no_next = ~book.has_bar(full_panel)[k]
    held_edge = int(((full.held[k - 1] != 0.0) & no_next).sum())
    for kind, wanted in (("tradedEdge", True), ("tradedEdgeUnexplained", False)):
        pick = [j for j in range(len(fs)) if bool(no_next[j]) is wanted]
        names = tuple(fs[j] for j in pick)
        cut_pick = [j for j, s in enumerate(cs) if s in set(names)]
        tally = compare_prefix(
            full.traded[:, pick],
            cut.traded[:, cut_pick],
            names,
            tuple(cs[j] for j in cut_pick),
            k,
            kind=kind,
            first_row=k - 1,
            **common,
        )
        acc.add(path, cell_id, cut_kind, kind, tally, edge_held=held_edge if wanted else None)


def _check_prefix(full: book.Panel, cut: book.Panel) -> None:
    k = len(cut.days)
    if k > len(full.days) or not np.array_equal(cut.days, full.days[:k]):
        raise ReplayError("the cut day grid is not a prefix of the full one")


def _line(path: str, cut: Cut, n: int, total: int, started: float) -> str:
    return f"{path} {cut.kind} {iso_day(cut.ms)} {n}/{total} elapsed {time.monotonic() - started:.1f}"


def _print_line(line: str) -> None:
    print(line, flush=True)


def replay_day_path(
    path: str,
    state_of: Callable[[int | None], DayState],
    specs: Sequence[CellSpec],
    cuts: Sequence[Cut],
    acc: Accumulator,
    *,
    progress: ProgressFn | None = None,
    on_cut: Callable[[Cut, DayState, DayState], None] | None = None,
) -> None:
    """Replay the lines of one day path at each cut. `state_of(None)` is the full state, `state_of(ms)` the cut state.

    Refuses a cut day grid that is not the prefix of the full one. Prints one progress line per finished cut.
    """
    say = _print_line if progress is None else progress
    started = time.monotonic()
    acc.hole_cuts[path] = sum(1 for c in cuts if c.kind in HOLE_KINDS)
    full = state_of(None)
    cache: dict[str, DayOrders] = {}
    for n, cut in enumerate(cuts, start=1):
        state = state_of(check_cut_ms(cut.ms))
        _check_prefix(full.panel, state.panel)
        for spec in specs:
            c = spec.carrier
            if spec.cell_id not in cache:
                cache[spec.cell_id] = day_orders(
                    full.prep, full.score_of(spec), c, H=c.H, U=c.U, weights=c.weights, delay=c.delay
                )
            there = day_orders(state.prep, state.score_of(spec), c, H=c.H, U=c.U, weights=c.weights, delay=c.delay)
            compare_day_cell(acc, path, spec.cell_id, cut.kind, cache[spec.cell_id], there, full.panel, state.panel)
        if on_cut is not None:
            on_cut(cut, full, state)
        say(_line(path, cut, n, len(cuts), started))


# ---------------------------------------------------------------------------------------------------------------------
# 4. X1 and XS2
# ---------------------------------------------------------------------------------------------------------------------


def cut_inputs(
    universe: UniverseData, bars: Mapping[str, pd.DataFrame], cut_ms: int
) -> tuple[dict[str, pd.DataFrame], dict[str, pd.DataFrame]]:
    """The bar and funding frames at a cut: zero-row bar frames dropped, a funding frame kept only for a symbol whose
    cut bar frame has a row and only if it has a row."""
    cut_bars = cut_day_frames(bars, cut_ms)
    kept = {s: f for s, f in cut_bars.items() if len(f)}
    cut_funding = cut_funding_frames(universe.funding, cut_ms)
    return kept, {s: f for s, f in cut_funding.items() if s in kept and len(f)}


def _universe_of(
    full: UniverseData, bars: Mapping[str, pd.DataFrame], funding: Mapping[str, pd.DataFrame]
) -> UniverseData:
    return universe_from_frames(
        bars,
        funding,
        classes_sha256=full.classes_sha256,
        exchange_info_sha256=full.exchange_info_sha256,
        missing_bars=full.missing_bars,
        unclassified_sealed_only=full.unclassified_sealed_only,
    )


def x1_state(universe: UniverseData, bars: Mapping[str, pd.DataFrame], cut_ms: int | None) -> DayState:
    """The X1 state of the full history (`cut_ms` None) or of the history cut at `cut_ms`."""
    if cut_ms is None:
        there = universe
    else:
        kept, funding = cut_inputs(universe, bars, cut_ms)
        there = _universe_of(universe, kept, funding)
    prep = x1_cells.prepare(there)
    return DayState(there.panel, prep, lambda spec: prep.score(spec.signal, spec.L, spec.S))


def xs2_state(
    universe: UniverseData, bars: Mapping[str, pd.DataFrame], cut_ms: int | None, specs: Sequence[CellSpec]
) -> DayState:
    """The XS2 state (flow scores with no masked month) of the full history or of the history cut at `cut_ms`."""
    if cut_ms is None:
        kept, funding = dict(bars), dict(universe.funding)
    else:
        kept, funding = cut_inputs(universe, bars, cut_ms)
    market = xs2_features.market_from_frames(
        kept,
        funding,
        classes_sha256=universe.classes_sha256,
        exchange_info_sha256=universe.exchange_info_sha256,
        missing_bars=universe.missing_bars,
        unclassified_sealed_only=universe.unclassified_sealed_only,
    )
    signals = tuple(dict.fromkeys(s.signal for s in specs))
    lookbacks = tuple(sorted({s.L for s in specs}))
    scores = xs2_features.scores_from_flow(
        market.panel, market.taker_buy, masked_months=None, signals=signals, lookbacks=lookbacks
    )
    prep = xs2_cells.prepare_xs2(market.panel, market.universe.funding, scores, scores_panel=market.panel)
    return DayState(market.panel, prep, lambda spec: xs2_features.signal_matrix(prep.scores, spec.signal, spec.L))


def replay_x1(
    universe: UniverseData,
    bars: Mapping[str, pd.DataFrame],
    cuts: Sequence[Cut],
    *,
    specs: Sequence[CellSpec] | None = None,
    acc: Accumulator | None = None,
    progress: ProgressFn | None = None,
) -> list[ReplayRow]:
    """Replay the X1 lines at each cut. `bars` holds one daily frame per symbol of the universe's panel."""
    acc = Accumulator() if acc is None else acc
    chosen = x1_specs() if specs is None else tuple(specs)
    replay_day_path("x1", lambda ms: x1_state(universe, bars, ms), chosen, cuts, acc, progress=progress)
    return acc.rows("x1")


def replay_xs2(
    universe: UniverseData,
    bars: Mapping[str, pd.DataFrame],
    cuts: Sequence[Cut],
    *,
    specs: Sequence[CellSpec] | None = None,
    acc: Accumulator | None = None,
    progress: ProgressFn | None = None,
) -> list[ReplayRow]:
    """Replay the XS2 lines at each cut. `bars` must hold the `takerBuyVolume` column."""
    acc = Accumulator() if acc is None else acc
    chosen = xs2_specs() if specs is None else tuple(specs)
    replay_day_path("xs2", lambda ms: xs2_state(universe, bars, ms, chosen), chosen, cuts, acc, progress=progress)
    return acc.rows("xs2")


# ---------------------------------------------------------------------------------------------------------------------
# 5. C1m
# ---------------------------------------------------------------------------------------------------------------------


@dataclass
class C1mInputs:
    """What the C1m path reads: the X1 universe and bars, the pairs, the spot frames and the ten coins' metrics."""

    universe: UniverseData
    bars: Mapping[str, pd.DataFrame]
    pairs: Mapping[str, Any]
    spot: Mapping[str, pd.DataFrame]
    metrics: Mapping[str, pd.DataFrame]
    removed: int = 0


def c1m_state(inputs: C1mInputs, cut_ms: int | None) -> DayState:
    """The C1m state of the full history or of the history cut at `cut_ms`.

    The market is `build_market` of the study, given plain dicts of frames (never the lazy metrics mapping).
    """
    if cut_ms is None:
        universe = inputs.universe
        spot = dict(inputs.spot)
        metrics = dict(inputs.metrics)
    else:
        kept, funding = cut_inputs(inputs.universe, inputs.bars, cut_ms)
        universe = _universe_of(inputs.universe, kept, funding)
        spot = cut_day_frames(inputs.spot, cut_ms)
        metrics = cut_time_frames(inputs.metrics, cut_ms)
    market = c1m_carry_positioning.build_market(universe, inputs.pairs, spot, metrics, locked_removed=inputs.removed)
    prep = c1m_cells.prepare_c1m(
        market.universe.panel, market.universe.funding, market.scores, scores_panel=market.inputs.panel
    )
    return DayState(
        market.universe.panel,
        prep,
        lambda spec: c1m_features.signal_matrix(prep.scores, spec.signal, spec.L),
        extra=market,
    )


@dataclass(frozen=True)
class SingleOrders:
    """The orders of one single-coin cell: the int8 states of the signal coins and their episodes."""

    symbols: tuple[str, ...]
    states: np.ndarray
    episodes: dict[str, pd.DataFrame]
    bars: dict[str, int]


def single_orders(scores: Any, panel: book.Panel, cell: c1m_declaration.C1mSingleCell) -> SingleOrders:
    """The states of a single-coin cell on the signal panel and the episodes of each coin.

    # CHOICE: the row of each day in the coin's own bar frame is computed here from the panel's bar flags, because
    # `c1m_single.prepare_segment` needs funding and costs and at least two bars per coin.
    """
    states = c1m_single.single_states(scores, panel, cell, scores_panel=panel)
    bar = book.has_bar(panel)
    episodes: dict[str, pd.DataFrame] = {}
    counts: dict[str, int] = {}
    for j, symbol in enumerate(panel.symbols):
        present = bar[:, j]
        rows = np.where(present, np.cumsum(present) - 1, -1).astype(np.int64)
        episodes[symbol], _zero = c1m_single.episodes_from_states(states[:, j], rows)
        counts[symbol] = int(present.sum())
    return SingleOrders(tuple(panel.symbols), states, episodes, counts)


def compare_episodes(full: SingleOrders, cut: SingleOrders, *, path: str, cell: str, cut_kind: str) -> Tally:
    """Compare the COMPLETE episodes of the cut with the same episodes of the full frame, by coin and `knownIdx`.

    An orders is one complete cut episode, one incomplete cut episode (its sign must match the full one) or one full
    episode that starts before the cut and is absent from the cut. A difference carries the bar index and the symbol.
    """
    tally = Tally()
    for symbol in cut.symbols:
        theirs = {
            int(r.knownIdx): (int(r.sign), int(r.endIdx), bool(r.complete))
            for r in full.episodes[symbol].itertuples(index=False)
        }
        mine = {
            int(r.knownIdx): (int(r.sign), int(r.endIdx), bool(r.complete))
            for r in cut.episodes[symbol].itertuples(index=False)
        }
        for known, (sign, end, complete) in mine.items():
            tally.compared += 1
            tally.nonzero += 1
            other = theirs.get(known)
            same = other is not None and other[0] == sign and (not complete or other[1:] == (end, True))
            if not same:
                _note(tally, path, cell, cut_kind, "episodes", known, symbol, cut.bars[symbol] - 1 - end)
        for known, (_sign, end, _complete) in theirs.items():
            if known < cut.bars[symbol] and known not in mine:
                tally.compared += 1
                tally.nonzero += 1
                _note(tally, path, cell, cut_kind, "episodes", known, symbol, cut.bars[symbol] - 1 - min(end, known))
    return tally


def _note(tally: Tally, path: str, cell: str, cut_kind: str, kind: str, day: int, symbol: str, depth: int) -> None:
    tally.differ += 1
    depth = max(int(depth), 0)
    tally.max_depth = depth if tally.max_depth is None else max(tally.max_depth, depth)
    if tally.first is None:
        tally.first = Diff(path, cell, cut_kind, kind, int(day), symbol)


def replay_c1m_states(
    state_of: Callable[[int | None], DayState],
    cuts: Sequence[Cut],
    *,
    book_specs: Sequence[CellSpec] | None = None,
    single_cells: Sequence[c1m_declaration.C1mSingleCell] | None = None,
    acc: Accumulator | None = None,
    progress: ProgressFn | None = None,
) -> list[ReplayRow]:
    """Replay the C1m book lines and single-coin cells at each cut, from a function that gives the market state.

    `state_of(None)` is the full state, `state_of(ms)` the cut state. The `extra` of a state is the market, which holds
    `signal_scores` and `signal_inputs.panel` for the single-coin cells. A single cell's states do not depend on the
    delay, so they are computed once and rows are written for both delays.
    """
    acc = Accumulator() if acc is None else acc
    specs = c1m_specs() if book_specs is None else tuple(book_specs)
    cells = c1m_single_cell_list() if single_cells is None else tuple(single_cells)
    full_singles: dict[Any, SingleOrders] = {}

    def singles_at_cut(cut: Cut, full: DayState, state: DayState) -> None:
        for cell in cells:
            key = (cell.signal, cell.L, cell.q, cell.direction)
            if key not in full_singles:
                market = full.extra
                full_singles[key] = single_orders(market.signal_scores, market.signal_inputs.panel, cell)
            market = state.extra
            there = single_orders(market.signal_scores, market.signal_inputs.panel, cell)
            before = full_singles[key]
            # The signal panel has its own day grid: the rows compared are the cut signal panel's rows.
            k = int(there.states.shape[0])
            signal_days = full.extra.signal_inputs.panel.days
            if k > len(signal_days) or not np.array_equal(market.signal_inputs.panel.days, signal_days[:k]):
                raise ReplayError("the cut day grid is not a prefix of the full one")
            first_id = c1m_declaration.single_cell_id(replace(cell, delay=0))
            states = compare_prefix(
                before.states,
                there.states,
                before.symbols,
                there.symbols,
                k,
                path="c1m",
                cell=first_id,
                cut_kind=cut.kind,
                kind="states",
                days=signal_days,
            )
            episodes = compare_episodes(before, there, path="c1m", cell=first_id, cut_kind=cut.kind)
            for delay in (0, 1):
                cell_id = c1m_declaration.single_cell_id(replace(cell, delay=delay))
                acc.add("c1m", cell_id, cut.kind, "states", _relabel(states, cell_id))
                acc.add("c1m", cell_id, cut.kind, "episodes", _relabel(episodes, cell_id))

    replay_day_path("c1m", state_of, specs, cuts, acc, progress=progress, on_cut=singles_at_cut)
    return acc.rows("c1m")


def c1m_usable_cuts(panel: book.Panel, cuts: Sequence[Cut]) -> tuple[Cut, ...]:
    """The cuts at or after the close of the first day on which every one of the ten signal coins has had a bar.

    An earlier cut (a hole cut early in the panel) gives a cut universe without one of them, which the study's
    `signal_panel` refuses. Such a cut is left out of the C1m path and never fails the run. When a signal coin has no
    bar on the panel at all, no cut is kept. Read from bar existence only.
    """
    bar = book.has_bar(panel)
    firsts: list[int] = []
    for symbol in sorted(book.COIN_SLIPPAGE_BPS):
        if symbol not in panel.symbols:
            return ()
        rows = np.flatnonzero(bar[:, panel.symbols.index(symbol)])
        if len(rows) == 0:
            return ()
        firsts.append(int(panel.days[int(rows[0])]))
    ready = max(firsts) + DAY_MS
    return tuple(c for c in cuts if c.ms >= ready)


def replay_c1m(
    inputs: C1mInputs,
    cuts: Sequence[Cut],
    *,
    acc: Accumulator | None = None,
    progress: ProgressFn | None = None,
) -> list[ReplayRow]:
    """Replay the C1m book lines and single-coin cells from loaded inputs, at the cuts `c1m_usable_cuts` keeps."""
    usable = c1m_usable_cuts(inputs.universe.panel, cuts)
    return replay_c1m_states(lambda ms: c1m_state(inputs, ms), usable, acc=acc, progress=progress)


def load_c1m_metrics(pull: pulls.Pull) -> tuple[dict[str, pd.DataFrame], int]:
    """The 5-minute metrics of the ten signal coins as a plain dict, read once each through the production reader.

    `read_metrics_frames` removes the locked files from the pull's file list before any read. Membership is tested on
    that list (`set(iter(mapping))`), never with `in` on the lazy mapping, whose `__contains__` reads the file. Returns
    the dict and the number of locked entries removed.
    """
    lazy, removed = c1m_carry_positioning.read_metrics_frames(pull)
    listed = set(iter(lazy))
    frames = {s: lazy[s] for s in sorted(book.COIN_SLIPPAGE_BPS) if s in listed}
    return frames, int(removed)


# ---------------------------------------------------------------------------------------------------------------------
# 6. T1
# ---------------------------------------------------------------------------------------------------------------------

T1Frames = Mapping[str, Mapping[str, pd.DataFrame]]


def compare_trades(
    full_trades: pd.DataFrame, cut_trades: pd.DataFrame, m: int, *, path: str, cell: str, cut_kind: str, symbol: str
) -> Tally:
    """Compare the completed trades (exit kind not `end`, exit bar at or before bar m - 1) in every trade column, in
    order. A trade that is still open at the cut is not compared. A difference carries the entry bar and the symbol.

    A trade that leaves on the last bar of the cut (bar m - 1) IS compared. `t1_cells.run_cell` labels an exit `end`
    only when no rule exit was found up to the last bar (its intrabar scan and its open exits both reach bar n - 1), so
    a rule exit on bar m - 1 carries the same label in the cut run. Leaving that bar out would hide an intrabar exit
    that reads the next bar: the full run would exit on bar m - 1 and the cut run could not.
    """

    def done(t: pd.DataFrame) -> pd.DataFrame:
        return t[(t["exitKind"] != t1_cells.KIND_END) & (t["exitIdx"] <= m - 1)].reset_index(drop=True)

    f, c = done(full_trades), done(cut_trades)
    tally = Tally(compared=max(len(f), len(c)), nonzero=len(f))
    for i in range(tally.compared):
        if i >= len(f) or i >= len(c):
            there = f if i < len(f) else c
            _note(
                tally,
                path,
                cell,
                cut_kind,
                "trades",
                int(there.loc[i, "entryIdx"]),
                symbol,
                m - 1 - int(there.loc[i, "exitIdx"]),
            )
            continue
        for column in t1_cells.TRADE_COLUMNS:
            a = f.loc[i, column]
            b = c.loc[i, column]
            equal = (a == b) or (isinstance(a, float) and isinstance(b, float) and np.isnan(a) and np.isnan(b))
            if not equal:
                _note(
                    tally,
                    path,
                    cell,
                    cut_kind,
                    "trades",
                    int(f.loc[i, "entryIdx"]),
                    symbol,
                    m - 1 - int(f.loc[i, "exitIdx"]),
                )
                break
    return tally


def _t1_run(prep: Any, symbol: str, cell: t1_declaration.Cell, delay: int) -> t1_cells.CellRun:
    a = prep.arrays[symbol]
    state, fresh_long, fresh_short = prep.signals(symbol, cell.entry)
    return t1_cells.run_cell(
        a.open,
        a.high,
        a.low,
        a.close,
        a.unit,
        state,
        fresh_long,
        fresh_short,
        t1_cells.exit_rule(cell.exit),
        delay,
        prep.costs[symbol],
        flip=t1_cells.flips(cell.entry),
    )


def t1_hole_cuts(frames: T1Frames) -> dict[tuple[str, str], tuple[Cut, ...]]:
    """For each (timeframe, coin) with a hole in its final bar frame, the two cuts `before_hole` and `after_hole` (the
    close of the last bar before the largest hole and of the first bar after it). A coin with no hole has none."""
    out: dict[tuple[str, str], tuple[Cut, ...]] = {}
    for tf, by_symbol in frames.items():
        step = INTERVAL_MS[tf]
        for symbol, frame in by_symbol.items():
            times = as_ms(frame["openTime"], "openTime")
            found = largest_hole(times, step)
            if found is None:
                continue
            before, after, _length = found
            cuts = [
                Cut(kind, int(times[idx]) + step)
                for kind, idx in (("before_hole", before), ("after_hole", after))
                if int(times[idx]) + step < EXPLORE_END_MS
            ]
            if cuts:
                out[(tf, symbol)] = tuple(cuts)
    return out


def replay_t1(
    frames: T1Frames,
    cuts: Sequence[Cut],
    *,
    cells: Sequence[t1_declaration.Cell] | None = None,
    acc: Accumulator | None = None,
    progress: ProgressFn | None = None,
) -> list[ReplayRow]:
    """Replay the T1 runs (each delay-0 cell at delay 0 and 1) on each coin at each cut.

    `frames[timeframe][symbol]` is the final bar frame of `t1_bars.load_coin_bars`. A cut keeps the rows that close by
    the cut. The orders are `position_at_open` rows 0 to m - 1 and the completed trades. The hole cuts of a coin apply
    to that coin alone. Prints one progress line per finished cut.
    """
    acc = Accumulator() if acc is None else acc
    say = _print_line if progress is None else progress
    chosen = t1_cell_list() if cells is None else tuple(cells)
    started = time.monotonic()
    holes = t1_hole_cuts(frames)
    acc.hole_cuts["t1"] = sum(len(v) for v in holes.values())
    total = len(cuts) + acc.hole_cuts["t1"]
    full_cache: dict[tuple[str, str], dict[tuple[str, int], tuple[np.ndarray, pd.DataFrame]]] = {}

    def prepared(tf: str, symbol: str, frame: pd.DataFrame) -> Any:
        return t1_time_series.prepare({symbol: frame}, tf, {symbol: t1_time_series.cost_of(symbol)})

    def full_runs(tf: str, symbol: str) -> dict[tuple[str, int], tuple[np.ndarray, pd.DataFrame]]:
        if (tf, symbol) not in full_cache:
            prep = prepared(tf, symbol, frames[tf][symbol])
            runs: dict[tuple[str, int], tuple[np.ndarray, pd.DataFrame]] = {}
            for cell in (c for c in chosen if c.timeframe == tf):
                for delay in (0, 1):
                    run = _t1_run(prep, symbol, cell, delay)
                    runs[(t1_declaration.cell_id(replace(cell, delay=delay)), delay)] = (
                        run.position_at_open.copy(),
                        run.trades,
                    )
            full_cache[(tf, symbol)] = runs
        return full_cache[(tf, symbol)]

    def one_cut(cut: Cut, only: tuple[str, str] | None) -> None:
        totals: dict[tuple[str, str], Tally] = {}
        for tf, by_symbol in frames.items():
            step = INTERVAL_MS[tf]
            for symbol, frame in by_symbol.items():
                if only is not None and (tf, symbol) != only:
                    continue
                opens = as_ms(frame["openTime"], "openTime")
                keep = opens + step <= check_cut_ms(cut.ms)
                m = int(keep.sum())
                if m == 0:
                    continue
                prep = prepared(tf, symbol, frame[keep].reset_index(drop=True))
                for cell in (c for c in chosen if c.timeframe == tf):
                    for delay in (0, 1):
                        cell_id = t1_declaration.cell_id(replace(cell, delay=delay))
                        position, trades = full_runs(tf, symbol)[(cell_id, delay)]
                        run = _t1_run(prep, symbol, cell, delay)
                        pos = compare_prefix(
                            position,
                            run.position_at_open,
                            (symbol,),
                            (symbol,),
                            m,
                            path="t1",
                            cell=cell_id,
                            cut_kind=cut.kind,
                            kind="positionAtOpen",
                            days=np.arange(len(position)),
                        )
                        totals.setdefault((cell_id, "positionAtOpen"), Tally()).merge(pos)
                        done = compare_trades(
                            trades, run.trades, m, path="t1", cell=cell_id, cut_kind=cut.kind, symbol=symbol
                        )
                        totals.setdefault((cell_id, "trades"), Tally()).merge(done)
        for (cell_id, kind), tally in totals.items():
            acc.add("t1", cell_id, cut.kind, kind, tally)

    n = 0
    for cut in cuts:
        n += 1
        one_cut(cut, None)
        say(_line("t1", cut, n, total, started))
    for key, hole_cuts in holes.items():
        for cut in hole_cuts:
            n += 1
            one_cut(cut, key)
            say(_line("t1", cut, n, total, started))
    return acc.rows("t1")


# ---------------------------------------------------------------------------------------------------------------------
# 7. Inputs from the pulls
# ---------------------------------------------------------------------------------------------------------------------


@dataclass
class DayInputs:
    """The production universe of X1 and one daily bar frame per symbol of its panel."""

    universe: UniverseData
    bars: dict[str, pd.DataFrame]


def load_day_inputs(pulls_dir: Path, classes_path: Path) -> DayInputs:
    """The production universe (`load_universe`) and the frames of each symbol of its panel, read with the production
    reader. Reads files."""
    classes = load_classes(classes_path)
    bars_pull = pulls.open_pull(Path(pulls_dir) / BARS_ID)
    funding_pull = pulls.open_pull(Path(pulls_dir) / FUNDING_ID)
    universe = load_universe(bars_pull, funding_pull, classes)
    return DayInputs(universe, {s: pulls.load_bars(bars_pull, s) for s in universe.panel.symbols})


def load_c1m_inputs(pulls_dir: Path, day: DayInputs) -> C1mInputs:
    """The pairs, the spot frames of the panel's coins and the ten coins' metrics. Reads files."""
    pairs = c1m_features.read_pairs()
    spot_pull = pulls.open_pull(Path(pulls_dir) / SPOT_ID)
    if spot_pull.dataset != SPOT_ID:
        raise ReplayError("the spot pull is not the spot-1d pull")
    spot: dict[str, pd.DataFrame] = {}
    for symbol in day.universe.panel.symbols:
        pair = pairs.get(symbol)
        if pair is not None and pair.spot not in spot and pair.spot in spot_pull.files:
            spot[pair.spot] = pulls.load_bars(spot_pull, pair.spot)
    metrics, removed = load_c1m_metrics(pulls.open_pull(Path(pulls_dir) / METRICS_ID))
    return C1mInputs(day.universe, day.bars, pairs, spot, metrics, removed)


def load_t1_inputs(pulls_dir: Path, export_dir: Path) -> dict[str, dict[str, pd.DataFrame]]:
    """The final bar frame of each signal coin at each timeframe, from `t1_bars.load_coin_bars`. Reads files."""
    pull_hourly = pulls.open_pull(Path(pulls_dir) / HOURLY_ID)
    pull_daily = pulls.open_pull(Path(pulls_dir) / BARS_ID)
    out: dict[str, dict[str, pd.DataFrame]] = {}
    for tf in t1_bars.TIMEFRAMES:
        pull = pull_daily if tf == "1d" else pull_hourly
        out[tf] = {
            symbol: t1_bars.load_coin_bars(pull, export_dir, symbol, tf).frame for symbol in t1_time_series.SIGNAL_COINS
        }
    return out


# ---------------------------------------------------------------------------------------------------------------------
# 8. Output
# ---------------------------------------------------------------------------------------------------------------------


def check_out_dir(out_dir: Path, *inputs: Path) -> Path:
    """The resolved output folder, or ReplayError for each refusal of the `--out` rule.

    Refused: a folder that exists, a folder whose parent does not exist, a folder that lies inside one of `inputs` (the
    pulls and the export folders), and a folder that holds, or whose ancestor holds, an entry named `runs.jsonl` or
    `intents.jsonl`, checked with `exists()` and never opened. The classes file is not part of the rule.
    """
    out = Path(out_dir).resolve()
    if out.exists():
        raise ReplayError("--out already exists")
    if not out.parent.exists():
        raise ReplayError("--out has no parent folder")
    for item in inputs:
        base = Path(item).resolve()
        if out == base or base in out.parents:
            raise ReplayError("--out lies inside an input folder")
    for folder in (out, *out.parents):
        if any((folder / name).exists() for name in LOG_FILE_NAMES):
            raise ReplayError("--out lies in or under a run-log folder")
    return out


def showed_nothing(rows: Sequence[ReplayRow]) -> list[tuple[str, str]]:
    """The (path, cell) pairs whose `ordersNonZero` summed over the kinds that hold a position is 0."""
    sums: dict[tuple[str, str], int] = {}
    for row in rows:
        key = (row.path, row.cell)
        sums.setdefault(key, 0)
        if row.kind in POSITION_KINDS:
            sums[key] += row.nonzero
    return sorted(key for key, total in sums.items() if total == 0)


def _csv_bytes(rows: Sequence[ReplayRow]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for r in rows:
        diff = r.differ > 0 and r.first is not None
        writer.writerow(
            [
                r.path,
                r.cell,
                r.cut_kind,
                r.kind,
                r.cuts,
                r.compared,
                r.nonzero,
                r.differ,
                "" if r.max_depth is None or r.differ == 0 else r.max_depth,
                "" if r.edge_held is None else r.edge_held,
                r.first.day if diff and r.first is not None else "",
                r.first.symbol if diff and r.first is not None else "",
            ]
        )
    return buffer.getvalue().encode("utf-8")


def build_summary(
    rows: Sequence[ReplayRow],
    cuts: Sequence[Cut],
    hole_cuts: Mapping[str, int],
    cell_ids: Mapping[str, Sequence[str]],
) -> dict[str, Any]:
    """The summary document: schema, marking, cell ids by path, the cut instants as dates, totals per path and kind,
    hole cuts found per path, the pairs that showed nothing and the statements. Integers and strings only."""
    totals: dict[str, dict[str, dict[str, int]]] = {}
    for r in rows:
        cell = totals.setdefault(r.path, {}).setdefault(r.kind, {"compared": 0, "nonzero": 0, "differ": 0})
        cell["compared"] += r.compared
        cell["nonzero"] += r.nonzero
        cell["differ"] += r.differ
    instants: dict[str, list[str]] = {}
    for cut in cuts:
        instants.setdefault(cut.kind, []).append(iso_day(cut.ms))
    return {
        "schema": SCHEMA,
        "marking": MARKING,
        "cells": {path: list(ids) for path, ids in cell_ids.items()},
        "cutInstants": instants,
        "totals": totals,
        "holeCuts": {path: int(n) for path, n in hole_cuts.items()},
        "showedNothing": [{"path": p, "cell": c} for p, c in showed_nothing(rows)],
        "statements": list(STATEMENTS),
        "notATrial": "This is not a trial. The counts are never an input of a design.",
    }


def _write_new(path: Path, data: bytes) -> None:
    with path.open("xb") as handle:
        handle.write(data)


def write_outputs(out_dir: Path, rows: Sequence[ReplayRow], summary: Mapping[str, Any]) -> dict[str, str]:
    """Create `out_dir` (mode 0o700, refused if it exists), write the two files exclusively, return name -> sha256."""
    out_dir = Path(out_dir)
    out_dir.mkdir(mode=0o700)
    os.chmod(out_dir, 0o700)
    texts = {
        OUTPUT_NAMES[0]: _csv_bytes(rows),
        OUTPUT_NAMES[1]: (json.dumps(dict(summary), sort_keys=True, indent=1, allow_nan=False) + "\n").encode("utf-8"),
    }
    hashes: dict[str, str] = {}
    for name in OUTPUT_NAMES:
        _write_new(out_dir / name, texts[name])
        hashes[name] = hashlib.sha256(texts[name]).hexdigest()
    return hashes


def _report_error(exc: Exception) -> None:
    """Print one line on stderr: the fixed message of a ReplayError, else only the exception class name."""
    if isinstance(exc, ReplayError):
        print(f"bad input: {exc}", file=sys.stderr)
    else:
        print(f"bad input: {type(exc).__name__}", file=sys.stderr)


_REFUSALS = (ValueError, OSError, KeyError, ArithmeticError, RuntimeError, zipfile.BadZipFile, zlib.error, EOFError)


def _cell_ids(paths: Sequence[str]) -> dict[str, list[str]]:
    ids: dict[str, list[str]] = {}
    for path in paths:
        if path == "x1":
            ids[path] = [s.cell_id for s in x1_specs()]
        elif path == "xs2":
            ids[path] = [s.cell_id for s in xs2_specs()]
        elif path == "c1m":
            ids[path] = [s.cell_id for s in c1m_specs()] + [
                c1m_declaration.single_cell_id(replace(c, delay=d)) for c in c1m_single_cell_list() for d in (0, 1)
            ]
        else:
            ids[path] = [t1_declaration.cell_id(replace(c, delay=d)) for c in t1_cell_list() for d in (0, 1)]
    return ids


def run_replay(args: argparse.Namespace) -> int:
    """Run the command: exit 0 when it ran to its end whatever it found, 2 on a refusal or a data error."""
    started = time.monotonic()
    paths = PATHS if args.path == "all" else (args.path,)
    try:
        out = check_out_dir(Path(args.out), Path(args.pulls), Path(args.export))
        cuts = tuple(ALL_CUTS)
        for cut in cuts:
            check_cut_ms(cut.ms)
        acc = Accumulator()
        if any(p != "t1" for p in paths):
            day = load_day_inputs(Path(args.pulls), Path(args.classes))
            day_cuts = cuts + day_hole_cuts(day.universe.panel)
            if "x1" in paths:
                replay_x1(day.universe, day.bars, day_cuts, acc=acc)
            if "xs2" in paths:
                replay_xs2(day.universe, day.bars, day_cuts, acc=acc)
            if "c1m" in paths:
                replay_c1m(load_c1m_inputs(Path(args.pulls), day), day_cuts, acc=acc)
        if "t1" in paths:
            replay_t1(load_t1_inputs(Path(args.pulls), Path(args.export)), cuts, acc=acc)
        rows = acc.rows()
        summary = build_summary(rows, cuts, acc.hole_cuts, _cell_ids(paths))
        hashes = write_outputs(out, rows, summary)
    except _REFUSALS as exc:
        _report_error(exc)
        return 2
    lines = [f"{out / name} sha256 {hashes[name]}" for name in OUTPUT_NAMES]
    for path, kinds in summary["totals"].items():
        for kind in ORDER_KINDS:
            if kind in kinds:
                v = kinds[kind]
                lines.append(f"{path} {kind}: compared {v['compared']}, nonzero {v['nonzero']}, differ {v['differ']}")
    for row in rows:
        if row.differ and row.first is not None:
            d = row.first
            lines.append(f"DIFF {d.path} {d.cell} {d.cut_kind} {d.kind} index {d.day} symbol {d.symbol}")
    lines.extend(f"showed nothing: {p} {c}" for p, c in showed_nothing(rows))
    lines.extend(f"note: {text}" for text in STATEMENTS)
    lines.append(f"elapsed {time.monotonic() - started:.1f}")
    print("\n".join(lines))
    return 0


def build_parser() -> argparse.ArgumentParser:
    """The parser: one subcommand, `replay`."""
    parser = argparse.ArgumentParser(prog="python -m sandbox.checks.real_data_replay")
    commands = parser.add_subparsers(dest="command", required=True)
    replay = commands.add_parser("replay", help="rebuild the orders of declared cells at cut instants and compare them")
    replay.add_argument("--pulls", required=True, help="a folder that holds the pull folders by id")
    replay.add_argument("--export", required=True, help="the copy of the repaired export that the T1 study run read")
    replay.add_argument("--classes", required=True, help="the X1 classes file")
    replay.add_argument("--out", required=True, help="a new folder for the two output files")
    replay.add_argument("--path", choices=(*PATHS, "all"), default="all", help="one path or all of them")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse the command line and run the replay."""
    args = build_parser().parse_args(argv)
    return run_replay(args)


if __name__ == "__main__":
    raise SystemExit(main())
