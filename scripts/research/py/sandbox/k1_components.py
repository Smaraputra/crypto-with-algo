"""The K1 components loader: stored daily columns and weights of the book modules. SANDBOX, exploration, no claim.

K1 scores no new signal and recomputes nothing of a component. A finished book module (X1, C1m's book part, XS2)
stored, for each of its cells, a daily series in `daily.parquet` and the weights of its books in `weights.parquet`.
This file lists the K1 families of a module (the delay-0 cells of one signal and direction, and the same cells at
delay 1 as the arm), binds a component run to its run log and its artifact hashes, loads the daily columns of a cell as
a `k1_rules.Component`, and adds up the stored weights of a family for K1's `held` and coverage. The later study
module and the later scan reader both call it, so that the K1 series that is written and the K1 series that the scan
rebuilds read the component files in one way.

The loader reads stored columns and rows only. It computes no return from a bar, no cost, no funding, no statistic and
no p value. Of a component run it reads `daily.parquet`, `weights.parquet`, `result.json` and, through
`scan.complete_runs`, the two run log files of the out root. It never reads a bar, a pull, a funding file or a scan
record. It holds no seed, builds no random generator, prints nothing and writes no file. Every refusal is a
`ComponentError` whose message names the module (and the file, the line id and the column where the refusal has one)
and shows no value of the data.

The weights of a family: the stored weight of a row is the weight held after the fill at the open of that day, and
rows exist from the day BEFORE a line's series starts (the funding of the first day needs the weight held before it).
That row is no day of the series, so it counts for neither `held` nor the coverage (rulings 101 and 213). `held` of a
day is the number of coins whose summed weight over the cells of the family, divided by n, is not zero (study brief,
"Part A"). Two cells that hold a coin with opposite weights of the same size cancel exactly and the coin is not held,
but the coin-day is a pair of the coverage and its absolute weights are in `abs_weight`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from sandbox import (
    EXPLORE_END_MS,
    book,
    c1m_declaration,
    k1_rules,
    k1_seeds,
    scan,
    scan_c1m,
    scan_x1,
    scan_xs2,
    x1_declaration,
    xs2_declaration,
)
from sandbox.bars import DAY_MS
from sandbox.studies import c1m_carry_positioning as c1m
from sandbox.studies import x1_cross_section as x1
from sandbox.studies import xs2_flow_activity as xs2

__all__ = [
    "EXPECTED_N",
    "BookRows",
    "BoundRun",
    "CellDaily",
    "ComponentError",
    "ComponentStore",
    "Family",
    "FamilyWeights",
    "bind_run",
    "check_hashes",
    "families",
    "family_dailies",
    "family_weights",
    "pairs_of",
]

EXPECTED_N = {"x1": 280, "c1m": 36, "xs2": 40}  # the declared delay-0 cells of one signal and direction

_OWN_BOOK = "cell"  # the `book` value of a line's own book in weights.parquet
_RUNS_DIR = "runs"  # the run folder is `<out root>/runs/<logged name>/<run id>`
_FLOAT_COLUMNS = (
    ("gross", "gross"),
    ("cost", "cost"),
    ("funding", "funding"),
    ("netExFunding", "net_ex_funding"),
    ("net", "net"),
    ("testedGross", "tested_gross"),
    ("testedNet", "tested_net"),
)
_DAILY_READ = ("day", *(stored for stored, _ in _FLOAT_COLUMNS), "held")
_WEIGHT_READ = ("day", "symbol", "weight")


class ComponentError(ValueError):
    """A component file, run or argument that the loader refuses. The message shows no value of the data."""


def _where(module: str, file: str | None = None, line: str | None = None, column: str | None = None) -> str:
    parts = [module]
    if file is not None:
        parts.append(file)
    if line is not None:
        parts.append(f"line {line}")
    if column is not None:
        parts.append(f"column {column}")
    return ", ".join(parts)


def _is_plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_index(value: object) -> bool:
    return isinstance(value, (int, np.integer)) and not isinstance(value, (bool, np.bool_))


@dataclass(frozen=True)
class _Spec:
    """What differs between the three modules: their study module, scan reader, schemas and group readers."""

    module: str
    study: Any
    reader: Any
    registry_key: str
    daily_schema: pa.Schema
    weights_schema: pa.Schema
    weights_columns: Callable[..., dict[str, np.ndarray] | None]
    check_schema: Callable[[pq.ParquetFile, pa.Schema, str], None] | None

    @property
    def daily_file(self) -> str:
        return str(self.study.DAILY_FILE)

    @property
    def weights_file(self) -> str:
        return str(self.study.WEIGHTS_FILE)

    @property
    def logged_name(self) -> str:
        return scan.STUDIES[self.registry_key].logged_name


def _spec_of(module: object) -> _Spec:
    if not isinstance(module, str) or module not in k1_seeds.MODULES:
        raise ComponentError("the module must be one of the K1 modules")
    if module == "x1":
        return _Spec(module, x1, scan_x1, "x1_cross_section", x1.DAILY_SCHEMA, x1.WEIGHTS_SCHEMA, x1._columns, None)
    if module == "c1m":
        return _Spec(
            module,
            c1m,
            scan_c1m,
            "c1m_carry_positioning",
            c1m.BOOK_DAILY_SCHEMA,
            c1m.BOOK_WEIGHTS_SCHEMA,
            c1m._group_columns,
            c1m._check_schema,
        )
    return _Spec(
        module,
        xs2,
        scan_xs2,
        "xs2_flow_activity",
        xs2.BOOK_DAILY_SCHEMA,
        xs2.BOOK_WEIGHTS_SCHEMA,
        xs2._group_columns,
        xs2._check_schema,
    )


def _check_grid(grid_days: object, module: str | None = None) -> np.ndarray:
    """The common day grid of K1: int64, 1-D, at least one day, UTC midnights a day apart, closed by the end of
    exploration."""
    who = module if module is not None else "grid_days"
    if (
        not isinstance(grid_days, np.ndarray)
        or grid_days.dtype != np.int64
        or grid_days.ndim != 1
        or grid_days.shape[0] < 1
    ):
        raise ComponentError(f"{who}: grid_days must be a non-empty 1-D int64 array")
    if int(grid_days[0]) % DAY_MS != 0:
        raise ComponentError(f"{who}: the first day of grid_days must be a UTC midnight")
    if grid_days.shape[0] > 1 and not bool(np.all(np.diff(grid_days) == DAY_MS)):
        raise ComponentError(f"{who}: grid_days must hold consecutive days")
    if int(grid_days[-1]) + DAY_MS > EXPLORE_END_MS:
        raise ComponentError(f"{who}: the last day of grid_days must close at or before the end of exploration")
    return grid_days


def _check_delay(delay: Any) -> int:
    if not _is_plain_int(delay) or delay not in (0, 1):
        raise ComponentError("delay must be the plain int 0 or 1")
    return int(delay)


# 1. Families


@dataclass(frozen=True)
class Family:
    """The delay-0 cells of one signal and direction of a module, and the same cells at delay 1 (the arm)."""

    module: str
    signal: str
    direction: str
    cells: tuple[str, ...]  # the ids of the declared delay-0 cells, in the declared order
    arms: tuple[str, ...]  # the ids of the same cells at delay 1, in the same order
    books: tuple[tuple[str, ...], ...]  # per delay-0 cell the names of its stored books, the own book first

    def __post_init__(self) -> None:
        # CHOICE: `__post_init__` also refuses a module that is not a K1 module (the brief lists the lengths, the empty
        # family and the own book only), because every later call looks the module up.
        if self.module not in k1_seeds.MODULES:
            raise ComponentError("the module of a family must be one of the K1 modules")
        if not (len(self.cells) == len(self.arms) == len(self.books)):
            raise ComponentError(f"{self.module}: cells, arms and books of a family must have the same length")
        if len(self.cells) == 0:
            raise ComponentError(f"{self.module}: a family needs at least one cell")
        for names in self.books:
            if len(names) == 0 or names[0] != _OWN_BOOK:
                raise ComponentError(f"{self.module}: the books of a cell must start with its own book")

    @property
    def n(self) -> int:
        """The FIXED divisor of the family: the number of declared cells."""
        return len(self.cells)

    def line_id(self, delay: int) -> str:
        try:
            return k1_seeds.line_id(self.module, self.signal, self.direction, delay)
        except ValueError as exc:
            raise ComponentError(f"{self.module}: {exc}") from exc


def families(module: str, *, xs2_signals: Sequence[str] | None = None) -> tuple[Family, ...]:
    """One `Family` per signal and direction of the module, in the declared order (nothing is sorted).

    `xs2_signals` is the kept signals of XS2's declaration of record (None means every declared signal of XS2) and is
    refused for another module. The expansion functions of the declarations are called at call time, and a family whose
    size is not `EXPECTED_N[module]`, an id that appears twice and a signal that `k1_seeds.line_id` refuses are refused.
    """
    spec = _spec_of(module)
    if xs2_signals is not None and module != "xs2":
        raise ComponentError(f"{module}: xs2_signals is given for a module other than xs2")
    try:
        if module == "x1":
            cells: Sequence[Any] = x1_declaration.expand_cells()
            signals: tuple[str, ...] = tuple(x1_declaration.SIGNALS)
            ident: Callable[[Any], str] = book.cell_id
        elif module == "c1m":
            cells = c1m_declaration.expand_book_cells()
            signals = tuple(c1m_declaration.BOOK_SIGNALS)
            ident = c1m_declaration.cell_id
        else:
            kept = xs2_declaration.SIGNALS if xs2_signals is None else xs2_signals
            cells = xs2_declaration.expand_cells(kept)
            present = {cell.signal for cell in cells}
            signals = tuple(name for name in xs2_declaration.SIGNALS if name in present)
            ident = xs2_declaration.line_id
    except (ValueError, TypeError) as exc:
        raise ComponentError(f"{module}: the declaration refuses the cells ({exc})") from exc
    # CHOICE: the expansion functions give delay-0 cells by their definition, and a cell with another delay is refused
    # because the delay-1 id of a family cell is built from it with `replace(cell, delay=1)`.
    if any(cell.delay != 0 for cell in cells):
        raise ComponentError(f"{module}: the expansion must give delay-0 cells only")
    expected = EXPECTED_N[module]
    out: list[Family] = []
    seen: set[str] = set()
    covered = 0
    for signal in signals:
        for direction in k1_seeds.DIRECTIONS:
            members = tuple(cell for cell in cells if cell.signal == signal and cell.direction == direction)
            if len(members) != expected:
                raise ComponentError(f"{module}: the family of {signal} {direction} has the wrong number of cells")
            ids = tuple(ident(cell) for cell in members)
            arms = tuple(ident(replace(cell, delay=1)) for cell in members)
            if len(set(ids)) != len(ids) or seen & set(ids):
                raise ComponentError(f"{module}: a cell id appears twice in the families of {signal} {direction}")
            seen.update(ids)
            covered += len(members)
            try:
                k1_seeds.line_id(module, signal, direction, 0)
            except ValueError as exc:
                raise ComponentError(f"{module}: the signal {signal} is refused as a line id ({exc})") from exc
            books = tuple(tuple(spec.study.expected_books(cell)) for cell in members)
            out.append(Family(module, signal, direction, ids, arms, books))
    # CHOICE: a cell that falls in no family of a declared signal and direction is refused, so no cell can be dropped
    # silently by a declaration that gains a signal.
    if covered != len(cells):
        raise ComponentError(f"{module}: some cells belong to no family of a declared signal and direction")
    return tuple(out)


# 2. Binding a component run


@dataclass(frozen=True)
class BoundRun:
    module: str
    run_dir: Path
    run_id: str
    commit: str
    config_hash: str
    artifacts: tuple[tuple[str, str], ...]  # (path, sha256) of every artifact result.json lists, each verified


def _first_line(exc: Exception) -> str:
    lines = str(exc).splitlines()
    return lines[0] if lines else type(exc).__name__


def bind_run(out_root: Path, module: str, run_id: str | None = None) -> BoundRun:
    """Bind a complete run of a component study to its run log and the hashes of its artifacts.

    With `run_id` None exactly one complete run must exist. It reads no config, fingerprints no dataset and loads no
    market: the later declaration and reader do that.
    """
    spec = _spec_of(module)
    # CHOICE: a `run_id` that is not a str or None is refused before the run log is read.
    if run_id is not None and not isinstance(run_id, str):
        raise ComponentError(f"{module}: run_id must be a string or None")
    root = Path(out_root)
    logged = spec.logged_name
    try:
        runs = scan.complete_runs(root, logged)
    except scan.ScanError as exc:
        raise ComponentError(f"{module}: {_first_line(exc)}") from exc
    if run_id is None:
        if len(runs) != 1:
            raise ComponentError(
                f"{module}: the declaration must name the run: {len(runs)} complete run(s) in the run log"
            )
        run = runs[0]
    else:
        picked = [candidate for candidate in runs if candidate.run_id == run_id]
        if len(picked) != 1:
            raise ComponentError(f"{module}: run {run_id} is not a complete run of the study in the run log")
        run = picked[0]
    run_dir = root / _RUNS_DIR / logged / run.run_id
    try:
        commit = run.commit
        config_hash = run.config_hash
        checked = spec.reader.verify_artifacts(run_dir, run)
        artifacts = tuple((str(entry["path"]), str(entry["sha256"])) for entry in checked)
    except scan.ScanError as exc:
        raise ComponentError(f"{module}: {_first_line(exc)}") from exc
    # CHOICE: an AttributeError (a `result.json` that is not an object) and an IndexError are refused in the same way as
    # the KeyError and TypeError of the brief, with a message that names the module and the run id and nothing else.
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ComponentError(f"{module}: run {run.run_id} has a malformed row or artifact entry") from exc
    return BoundRun(module, run_dir, run.run_id, commit, config_hash, artifacts)


def check_hashes(bound: BoundRun, expected: Mapping[str, str]) -> None:
    """Refuse unless every name of `expected` is an artifact of the bound run with the same sha256.

    The message names the file and the module and shows neither hash.
    """
    # CHOICE: a name of `expected` that is a subset of the artifacts passes (the declaration may record the hashes of
    # the files it names only), an empty mapping does not.
    if not isinstance(expected, Mapping) or len(expected) == 0:
        raise ComponentError(f"{bound.module}: the recorded hashes must be a non-empty mapping")
    have = dict(bound.artifacts)
    for name, digest in expected.items():
        if name not in have:
            raise ComponentError(f"{bound.module}: {name} is not an artifact of the bound run")
        if have[name] != digest:
            raise ComponentError(f"{bound.module}: {name} does not match its recorded hash")


# 3. The store and the daily columns of a cell


@dataclass(frozen=True, eq=False)
class CellDaily:
    component: k1_rules.Component
    held: np.ndarray  # int64, one value per day of the cell's series: the coins the cell holds, as stored
    first_day: int  # the open of the cell's first day, in ms


@dataclass(frozen=True, eq=False)
class BookRows:
    day: np.ndarray  # int64, ms
    symbol: np.ndarray  # object, str
    weight: np.ndarray  # float64


class ComponentStore:
    """The `daily.parquet` and `weights.parquet` of one component run, read one row group at a time."""

    module: str
    run_dir: Path

    def __init__(self, module: str, run_dir: Path) -> None:
        spec = _spec_of(module)
        self.module = module
        self.run_dir = Path(run_dir)
        self._spec = spec
        daily_file, weights_file = spec.daily_file, spec.weights_file
        try:
            self._daily = pq.ParquetFile(self.run_dir / daily_file)
            self._weights = pq.ParquetFile(self.run_dir / weights_file)
        except (OSError, pa.ArrowException) as exc:
            raise ComponentError(f"{module}: a component file cannot be opened ({type(exc).__name__})") from exc
        try:
            for file, schema, name in (
                (self._daily, spec.daily_schema, daily_file),
                (self._weights, spec.weights_schema, weights_file),
            ):
                if spec.check_schema is not None:
                    spec.check_schema(file, schema, name)
                elif not file.schema_arrow.remove_metadata().equals(schema):
                    raise ComponentError(f"{_where(module, name)}: the columns or their types differ from the schema")
            self._d_groups = spec.study._unique_groups(self._daily, ("cell",), daily_file)
            self._w_groups = spec.study._unique_groups(self._weights, ("cell", "book"), weights_file)
        except spec.study.ArtifactError as exc:
            raise ComponentError(f"{module}: {_first_line(exc)}") from exc
        except (OSError, pa.ArrowException) as exc:
            raise ComponentError(f"{module}: a component file cannot be read ({type(exc).__name__})") from exc
        for name, groups in ((daily_file, self._d_groups), (weights_file, self._w_groups)):
            if any(not isinstance(part, str) for key in groups for part in key):
                raise ComponentError(f"{_where(module, name)}: a row group key is not a string")

    def has_figure(self, line: str) -> bool:
        """Whether the daily file holds a row group of that id: membership follows the row group and nothing else."""
        return (line,) in self._d_groups

    def _first_day(self, line: str) -> int:
        """The first stored day of a line with a row group, from the statistics of its `day` column (no row is read)."""
        file = self._spec.daily_file
        index = self._daily.schema_arrow.get_field_index("day")
        stats = self._daily.metadata.row_group(self._d_groups[(line,)]).column(index).statistics
        if stats is None or not stats.has_min_max:
            raise ComponentError(f"{_where(self.module, file, line, 'day')}: has no statistics")
        return int(stats.min)

    def daily(self, line: str, grid_days: np.ndarray) -> CellDaily | None:
        """The daily columns of a line on the common day grid, or None when the line has no row group."""
        module = self.module
        file = self._spec.daily_file
        # CHOICE: the grid is checked before the lookup, so a bad grid is refused even for a line with no row group.
        grid = _check_grid(grid_days, module)
        group = self._d_groups.get((line,))
        if group is None:
            return None
        try:
            # CHOICE: only the nine columns the loader uses are read (the key column `cell` is not).
            table = self._daily.read_row_group(group, columns=list(_DAILY_READ))
        except (OSError, pa.ArrowException) as exc:
            raise ComponentError(f"{_where(module, file, line)}: cannot be read ({type(exc).__name__})") from exc
        day_column = table.column("day")
        if day_column.null_count > 0:
            raise ComponentError(f"{_where(module, file, line, 'day')}: holds a null")
        days = np.array(day_column.to_numpy(), dtype=np.int64)
        if days.shape[0] == 0:
            raise ComponentError(f"{_where(module, file, line)}: has no day")
        start = (int(days[0]) - int(grid[0])) // DAY_MS
        if not 0 <= start < grid.shape[0] or int(grid[start]) != int(days[0]) or not np.array_equal(days, grid[start:]):
            raise ComponentError(f"{_where(module, file, line)}: has other days than the grid")
        arrays: dict[str, np.ndarray] = {}
        for stored, name in _FLOAT_COLUMNS:
            column = table.column(stored)
            if column.null_count > 0:
                raise ComponentError(f"{_where(module, file, line, stored)}: holds a null")
            values = np.array(column.to_numpy(), dtype=np.float64)
            if not bool(np.isfinite(values).all()):
                raise ComponentError(f"{_where(module, file, line, stored)}: holds a value that is not finite")
            arrays[name] = values
        held_column = table.column("held")
        if held_column.null_count > 0:
            raise ComponentError(f"{_where(module, file, line, 'held')}: holds a null")
        held = np.array(held_column.to_numpy(), dtype=np.int64)
        if bool((held < 0).any()):
            raise ComponentError(f"{_where(module, file, line, 'held')}: holds a negative count")
        component = k1_rules.Component(start=int(start), **arrays)
        try:
            k1_rules.check_component(component, int(grid.shape[0]))
        except k1_rules.RuleError as exc:
            raise ComponentError(f"{_where(module, file, line)}: the stored columns are refused ({exc})") from exc
        return CellDaily(component=component, held=held, first_day=int(grid[start]))

    def book_rows(self, line: str, book_name: str) -> BookRows | None:
        """The weight rows of one book of a line in the stored order, or None when the file holds no such group."""
        module = self.module
        file_name = self._spec.weights_file
        group = self._w_groups.get((line, book_name))
        if group is None:
            return None
        where_line = f"{line} (book {book_name})"
        file = self._weights
        chunk = file.metadata.row_group(group)
        for name in _WEIGHT_READ:
            stats = chunk.column(file.schema_arrow.get_field_index(name)).statistics
            if stats is None or not stats.has_null_count:
                raise ComponentError(
                    f"{_where(module, file_name, where_line, name)}: has no null count in its statistics"
                )
            if stats.null_count > 0:
                raise ComponentError(f"{_where(module, file_name, where_line, name)}: holds a null")
        try:
            columns = self._spec.weights_columns(file, group, _WEIGHT_READ)
        except (OSError, pa.ArrowException) as exc:
            raise ComponentError(
                f"{_where(module, file_name, where_line)}: cannot be read ({type(exc).__name__})"
            ) from exc
        # CHOICE: the module's reader gives None only for a group index of None, which cannot happen here, so None is
        # passed on as "no group" and not refused.
        if columns is None:
            return None
        day = np.array(columns["day"], dtype=np.int64)
        weight = np.array(columns["weight"], dtype=np.float64)
        symbol = np.array(np.asarray(columns["symbol"]).tolist(), dtype=object)
        if not bool(np.isfinite(weight).all()):
            raise ComponentError(f"{_where(module, file_name, where_line, 'weight')}: holds a value that is not finite")
        if bool((day >= EXPLORE_END_MS).any()):
            raise ComponentError(
                f"{_where(module, file_name, where_line, 'day')}: holds a day at or after the end of exploration"
            )
        if len(set(zip(day.tolist(), symbol.tolist(), strict=True))) != day.shape[0]:
            raise ComponentError(f"{_where(module, file_name, where_line)}: holds one coin-day twice")
        return BookRows(day=day, symbol=symbol, weight=weight)


# 4. The cells of a family


def _check_store(store: ComponentStore, family: Family, delay: object) -> int:
    if not isinstance(store, ComponentStore):
        raise ComponentError(f"{family.module}: store must be a ComponentStore")
    if store.module != family.module:
        raise ComponentError(f"{family.module}: the store belongs to another module")
    return _check_delay(delay)


def family_dailies(
    store: ComponentStore, family: Family, grid_days: np.ndarray, *, delay: int
) -> tuple[CellDaily | None, ...]:
    """One entry per DECLARED cell in the declared order: its daily columns, or None for a cell with no figure.

    Nothing is filtered out and nothing is reordered (ruling 191). The caller builds the family line and the arm with
    `k1_rules.family_line` and `k1_rules.arm_line`.
    """
    chosen = _check_store(store, family, delay)
    ids = family.cells if chosen == 0 else family.arms
    return tuple(store.daily(line, grid_days) for line in ids)


# 5. The weights of a family


@dataclass(frozen=True, eq=False)
class FamilyWeights:
    """The summed stored weights of a family from `line_start` to the end of the grid.

    `held` is the number of coins of the day whose `net_weight` (the sum over the cells of the own-book weight, over
    n) is not zero. Two cells with opposite weights of the same size cancel exactly and the coin is not held, but the
    coin-day is a pair and its absolute weights are in `abs_weight`.
    """

    line_start: int
    symbols: tuple[str, ...]
    net_weight: np.ndarray  # float64 (T - line_start, N): the sum over the cells of the own-book weight, over n
    abs_weight: np.ndarray  # float64, same shape: the sum over the cells of the absolute own-book weight, over n
    pairs: np.ndarray  # bool, same shape: a coin-day that the own book or a twin book of any cell holds
    held: np.ndarray  # int64 (T - line_start,): the coins of the day whose `net_weight` is not zero


# CHOICE: `symbols` must be a `Sequence` that is not a str or bytes (a lone string would otherwise be read as one coin
# per letter), as `k1_rules` does for its components.
def _check_symbols(symbols: object, module: str) -> tuple[str, ...]:
    if isinstance(symbols, (str, bytes)) or not isinstance(symbols, Sequence):
        raise ComponentError(f"{module}: symbols must be a sequence of names")
    names = tuple(symbols)
    if len(names) == 0:
        raise ComponentError(f"{module}: symbols must hold at least one name")
    if any(not isinstance(name, str) for name in names):
        raise ComponentError(f"{module}: every symbol must be a string")
    if len(set(names)) != len(names):
        raise ComponentError(f"{module}: a symbol appears twice")
    return names


def family_weights(
    store: ComponentStore,
    family: Family,
    dailies: Sequence[CellDaily | None],
    grid_days: np.ndarray,
    symbols: Sequence[str],
    *,
    delay: int,
    line_start: int,
) -> FamilyWeights:
    """Add up the stored weights of the cells of a family on the days of the line that starts at `line_start`.

    `dailies` is what `family_dailies` returned for the same store, family, grid and delay: the presence and the
    first day of every entry are checked against the stored line of the delay that is read. Of each cell with a figure
    the own book (and, at delay 0, its twin books) is read and a row is kept only if its weight is not zero, its day is
    at or after the cell's own first day and at or after the line's first day. A cell with no figure is skipped whole
    and stays in the divisor. The sums are plain indexed additions in the declared order of the cells, divided ONCE
    by `family.n`.
    """
    module = family.module
    chosen = _check_store(store, family, delay)
    # CHOICE: the refusals of `family_weights` are raised in this order: store and delay, grid, symbols, `line_start`,
    # the entries of `dailies`, a family with no figure, `line_start` against the smallest start, then the rows. The
    # brief fixes the refusals and not their order.
    grid = _check_grid(grid_days, module)
    t_len = int(grid.shape[0])
    names = _check_symbols(symbols, module)
    if not _is_plain_int(line_start) or not 0 <= line_start < t_len:
        raise ComponentError(f"{module}: line_start must be a plain int inside the grid")
    ids = family.cells if chosen == 0 else family.arms
    if isinstance(dailies, (str, bytes)) or not isinstance(dailies, Sequence):
        raise ComponentError(f"{module}: dailies must be a sequence")
    entries = tuple(dailies)
    if len(entries) != family.n:
        raise ComponentError(f"{module}: dailies must hold one entry per cell of the family")
    for entry, line in zip(entries, ids, strict=True):
        if entry is not None and not isinstance(entry, CellDaily):
            raise ComponentError(f"{module}: line {line}: an entry of dailies is neither a CellDaily nor None")
        if (entry is not None) != store.has_figure(line):
            raise ComponentError(f"{module}: line {line}: the entry of dailies disagrees with the daily file")
        if entry is not None:
            first = entry.component.start
            if not _is_index(first) or not 0 <= first < t_len or entry.first_day != int(grid[first]):
                raise ComponentError(f"{module}: line {line}: the entry of dailies is not on the day grid")
            # An entry is used for its presence and its first day only. Both are held to the stored line here, so
            # dailies of the other delay, of another family or of another store cannot move rule 2 (ruling 224).
            if entry.first_day != store._first_day(line):
                raise ComponentError(f"{module}: line {line}: the entry of dailies is not the stored line")
    present = [entry for entry in entries if entry is not None]
    if not present:
        raise ComponentError(f"{module}: a family with no figure has no line")
    if chosen == 0 and line_start != min(int(entry.component.start) for entry in present):
        raise ComponentError(f"{module}: line_start is not the first day of the family line")

    size = t_len - line_start
    coin = {name: index for index, name in enumerate(names)}
    net_weight = np.zeros((size, len(names)), dtype=np.float64)
    abs_weight = np.zeros((size, len(names)), dtype=np.float64)
    pairs = np.zeros((size, len(names)), dtype=bool)
    floor_day = int(grid[line_start])
    first_grid_day = int(grid[0])
    for position, (entry, line) in enumerate(zip(entries, ids, strict=True)):
        if entry is None:
            continue
        wanted = family.books[position] if chosen == 0 else (_OWN_BOOK,)
        for book_position, book_name in enumerate(wanted):
            rows = store.book_rows(line, book_name)
            if rows is None:
                continue
            keep = (rows.weight != 0.0) & (rows.day >= entry.first_day) & (rows.day >= floor_day)
            if not bool(keep.any()):
                continue
            days = rows.day[keep]
            weights = rows.weight[keep]
            index = (days - first_grid_day) // DAY_MS
            where = _where(module, store._spec.weights_file, f"{line} (book {book_name})")
            if bool((index < 0).any()) or bool((index >= t_len).any()) or bool((grid[index] != days).any()):
                raise ComponentError(f"{where}: a weight row lies off the day grid")
            try:
                coins = np.fromiter(
                    (coin[str(symbol)] for symbol in rows.symbol[keep].tolist()), dtype=np.int64, count=len(days)
                )
            except KeyError as exc:
                raise ComponentError(f"{where}: a weight row names a coin that is not listed") from exc
            day_index = index - line_start
            if book_position == 0:
                net_weight[day_index, coins] += weights
                abs_weight[day_index, coins] += np.abs(weights)
            pairs[day_index, coins] = True
    net_weight = net_weight / family.n
    abs_weight = abs_weight / family.n
    held = np.count_nonzero(net_weight, axis=1).astype(np.int64)
    return FamilyWeights(
        line_start=line_start,
        symbols=names,
        net_weight=net_weight,
        abs_weight=abs_weight,
        pairs=pairs,
        held=held,
    )


def pairs_of(weights: FamilyWeights, grid_days: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The True pairs of `weights.pairs` in row-major order: the days in ms (int64) and the coin names (object, str)."""
    grid = _check_grid(grid_days)
    # CHOICE: the weights must end on the last day of the grid they are listed against, so a grid of another length is
    # refused and not read with a shifted index.
    if weights.line_start + weights.pairs.shape[0] != grid.shape[0]:
        raise ComponentError("pairs_of: the weights do not end on the last day of the grid")
    day_index, coin_index = np.nonzero(weights.pairs)
    days = np.array(grid[weights.line_start + day_index], dtype=np.int64)
    names = np.array([weights.symbols[int(i)] for i in coin_index.tolist()], dtype=object)
    return days, names
