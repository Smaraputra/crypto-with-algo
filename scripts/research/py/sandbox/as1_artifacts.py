"""AS1 artifacts: the four files of the study, written and read back. SANDBOX, exploration, no claim.

This is build part 62f2 of study AS1. The study module (`sandbox.studies.as1_activity_states`) scores every line and
then calls `write_artifacts`, which is the last step of the run that can fail. The four files are:

- `daily.parquet`: one row group per line with a figure and per control, one row per day of its series (X1's schema).
- `weights.parquet` and `funding.parquet`: the books of every line with a figure (X1's schemas), from which a reader
  rebuilds every series through `book.build_series`. A delay-0 line writes its own book and its twin books, a delay-1
  line its own book.
- `features.parquet`: one row per coin and day of the panel, one float64 column per score matrix (`<signal>_<L>`).

Every record is keyed by the AS1 line id (`as1_declaration.line_id`) and never by the id of the carrier cell, because
the lines of three signals share one carrier (gate 290, question 4). The carrier is used only to build the books of a
line from its score matrix. Nothing here computes a score from a carrier.

The files are written under a `.partial` name, read back and checked, then renamed. Any failure, a SIGTERM included,
removes every partial and final name of the four. The seal has three layers: a day on or after 2025-01-01 is refused
before the write (`_refuse_sealed_days`), at the read-back (the stored days equal the result and panel arrays) and in
the written files themselves (`_refuse_sealed_files` reads the row-group statistics of the `day` column).

The module is a copy of XS2's artifact code (itself C1m's, itself X1's) with the changes listed in the CHOICE comments.
It reads no data file and makes no draw: the funding check re-derives every line from the raw settlements.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from sandbox import EXPLORE_END_MS, as1_cells, book
from sandbox import as1_declaration as decl
from sandbox import as1_features as feat
from sandbox.runlog import MARK
from sandbox.studies.x1_cross_section import DAILY_SCHEMA as BOOK_DAILY_SCHEMA
from sandbox.studies.x1_cross_section import FUNDING_SCHEMA as BOOK_FUNDING_SCHEMA
from sandbox.studies.x1_cross_section import WEIGHTS_SCHEMA as BOOK_WEIGHTS_SCHEMA
from sandbox.studies.x1_cross_section import ArtifactReport, BookRows, CheckSummary
from sandbox.studies.x1_cross_section import expected_books as x1_expected_books
from sandbox.x1_cells import STATUS_OK, CellResult, ControlResult, Prepared

# CHOICE: copy of XS2's artifact code (itself C1m's, itself X1's), with these changes only. A line is `decl.AS1Cell`
# and the prepared object is `as1_cells.AS1Prepared`. The score is `feat.signal_matrix` of `as1_features` and
# `_feature_keys` orders by `decl.SIGNALS`. Every record is keyed by the AS1 line id and never by the carrier's id. The
# funding check has no sampler: the stride is fixed at 1, so XS2's sampler and its three constants of the funding check
# are not copied. `write_artifacts` takes the funding frames, the scores and the panel and not the study's market. A
# third layer of the seal, `_refuse_sealed_files`, reads the row-group statistics of the written files.
# `remove_artifacts` is added. The constants below are tied to X1's by value in a test.
DAY_MS = book.DAY_MS
DAILY_FILE = "daily.parquet"
WEIGHTS_FILE = "weights.parquet"
FUNDING_FILE = "funding.parquet"
FEATURES_FILE = "features.parquet"
BOOK_FILES = (DAILY_FILE, WEIGHTS_FILE, FUNDING_FILE)
ARTIFACT_FILES = (*BOOK_FILES, FEATURES_FILE)
BOOK_CELL = "cell"  # the `book` value of a line's own book in weights.parquet and funding.parquet
TWIN_PREFIX = "twin-"  # the `book` value of a twin is `twin-<lag>`, the lags being those of `book.stale_lags`
PARTIAL_SUFFIX = ".partial"
PARQUET_COMPRESSION = "zstd"
CONSISTENCY_TOL = 1e-12
# CHOICE: the scalar constants above and `HOUR_MS` below are copies of the ones XS2 copies (`xs2_flow_activity.py`,
# themselves copies of X1's `x1_cross_section`). XS2's three constants of the funding sample
# (a stride, a seed and a time limit) are not copied: the stride is fixed at 1 (ruling A94), so no sample is drawn
# and no seed exists. The three schemas and the three classes are imported from X1 as XS2 imports them.
# A test ties each copy to X1's by value.
HOUR_MS = 3_600_000

__all__ = [
    "ARTIFACT_FILES",
    "BOOK_DAILY_COLUMNS",
    "BOOK_FILES",
    "DAILY_FILE",
    "FEATURES_FILE",
    "FUNDING_FILE",
    "WEIGHTS_FILE",
    "ArtifactError",
    "ArtifactsReport",
    "FeaturesReport",
    "book_line_rows",
    "check_book_artifacts",
    "check_features",
    "expected_books",
    "remove_artifacts",
    "write_artifacts",
    "write_book_artifacts",
    "write_features",
]


class ArtifactError(ValueError):
    """An artifact file is refused: a name that exists, a day in the sealed span, or a file the check does not
    reproduce."""


# 1. Ids and the books of a line


def _line_ids(line_list: Sequence[decl.AS1Cell], control_list: Sequence[str]) -> list[str]:
    # CHOICE: copy of XS2's `_line_ids` (itself C1m's): the AS1 line id of each line, then the control ids.
    return [decl.line_id(line) for line in line_list] + list(control_list)


def _result_id(result: CellResult | ControlResult) -> str:
    """The id a book engine gave a result: the AS1 line id of a line (`cell_id`, never the carrier `cell`), the control
    id of a control."""
    return result.cell_id if isinstance(result, CellResult) else result.control_id


def expected_books(line: decl.AS1Cell) -> tuple[str, ...]:
    """The `book` values written for a line: a delay-0 line holds its own book and its twins (`twin-<lag>`, the lags of
    the carrier), a delay-1 line its own book. X1's rule (`x1_cross_section.expected_books`) on the carrier."""
    return x1_expected_books(decl.carrier(line))


def _growth(base: Prepared) -> np.ndarray:
    return 1.0 + np.where(np.isfinite(base.R), base.R, 0.0)


def _funding_dense(base: Prepared, W: np.ndarray) -> np.ndarray:
    """The funding charged per day and coin from the weights alone (the writer's, the check does not use it).

    A settlement at 00:00 UTC of day d is charged on the notional held at the close of day d - 1 (the weight of that day
    times its growth), any other settlement of day d on the weight of day d (study brief, "The book", point 6).
    """
    arriving = np.zeros_like(W)
    arriving[1:] = W[:-1] * _growth(base)[:-1]
    return base.rate_open * arriving + base.rate_intraday * W


def _own_book(base: Prepared, score: np.ndarray, carrier: book.Cell) -> book.Book:
    """The line's own book, as `book.twin_books` builds it (the twins are not needed here)."""
    fresh = book.restrict(score, book.stale_lags(carrier))
    built = book.run_book(
        base.panel,
        base.R,
        base.last_bar,
        fresh,
        base.rank,
        base.cost50,
        base.rate_open,
        base.rate_intraday,
        H=carrier.H,
        U=carrier.U,
        weights=carrier.weights,
        delay=carrier.delay,
    )
    return book.mirror(built) if carrier.direction == "rev" else built


def _trade_split(base: Prepared, score: np.ndarray, carrier: book.Cell) -> tuple[np.ndarray, np.ndarray]:
    """The notional traded per day and coin split in two: the rebuild trades and the missing-bar exits.

    `book.run_book` only returns their sum (`Book.traded`) and its cost per day, but a rebuild trade pays the cost of
    the decision, `delay` days before the fill, and an exit the cost of the day before it, so for a delay of 1 the
    cost of a coin-day needs the split. This is the tranche accounting of `run_book` for the trades alone, scaled by
    1 / H. The caller refuses a split whose sum differs from `Book.traded` or whose cost differs from `Book.cost`.
    """
    # CHOICE: the loop repeats the trade accounting of `book.run_book` as XS2's and X1's copies do (the book file is
    # certified and not edited here). A drift between the two shows as an `ArtifactError` when the artifacts are
    # written.
    panel = base.panel
    t_len, n_coins = panel.open.shape
    fresh = book.restrict(score, book.stale_lags(carrier))
    bar = book.has_bar(panel)
    target = book.target_weights(fresh, base.rank, bar, U=carrier.U, weights=carrier.weights)
    day_number = panel.days // DAY_MS
    growth = _growth(base)
    rebuilt = np.zeros((t_len, n_coins))
    leaving = np.zeros((t_len, n_coins))
    carried: dict[int, np.ndarray] = {}
    H, delay = carrier.H, carrier.delay
    for t in range(t_len - 1 - delay):
        f = t + 1 + delay
        k = int(day_number[t] % H)
        e = min(f + H - 1, t_len - 1)
        m = e - f + 1
        arriving = carried.pop(k, None)
        goal = np.where(bar[f], target[t], 0.0)
        rebuilt[f] += np.abs(goal) if arriving is None else np.abs(goal - arriving)
        if not goal.any():
            continue
        steps = np.empty((m, n_coins))
        steps[0] = goal
        if m > 1:
            steps[1:] = growth[f:e]
        w = np.cumprod(steps, axis=0)
        left = base.last_bar[f : e + 1]
        if m > 1:
            w[1:][np.logical_or.accumulate(left[:-1], axis=0)] = 0.0
        end_notional = w * growth[f : e + 1]
        exiting = (w != 0.0) & left
        if e == t_len - 1:
            exiting[-1] = False
        if exiting.any():
            leaving[f : e + 1] += np.where(exiting, np.abs(end_notional), 0.0)
        if e < t_len - 1:
            carried[k] = np.where(left[-1], 0.0, end_notional[-1])
    return rebuilt / H, leaving / H


def _cost_matrix(
    base: Prepared, score: np.ndarray, carrier: book.Cell, cell_book: book.Book, line_name: str
) -> np.ndarray:
    """The cost of a side paid per day and coin by the line's own book (the sum over the coins is `Book.cost`).

    A delay of 0: the traded notional times the cost of the day before the fill (the decision and the exit read the same
    row). A delay of 1: a rebuild trade pays the cost of two days before the fill and an exit that of the day before it.
    """
    c = base.cost50
    cost = np.zeros_like(cell_book.traded)
    if carrier.delay == 0:
        cost[1:] = cell_book.traded[1:] * c[:-1]
    else:
        rebuilt, leaving = _trade_split(base, score, carrier)
        if np.max(np.abs(rebuilt + leaving - cell_book.traded), initial=0.0) > CONSISTENCY_TOL:
            raise ArtifactError(f"{line_name}: the trade split does not add up to the traded notional")
        cost[2:] += rebuilt[2:] * c[:-2]
        cost[1:] += leaving[1:] * c[:-1]
    if np.max(np.abs(cost.sum(axis=1) - cell_book.cost), initial=0.0) > CONSISTENCY_TOL:
        raise ArtifactError(f"{line_name}: the cost per coin does not add up to the cost of the book")
    return cost


def _rows_of(base: Prepared, name: str, built: book.Book, cost_matrix: np.ndarray | None, start: int) -> BookRows:
    """Weights: a row per day and coin with a weight held after the day's open or a notional traded at it, from the day
    before the series starts (the funding of the first day needs the weight held before it). Funding: a row per day of
    the series and coin with a charge. `cost_matrix` None means a book that pays no cost (a twin)."""
    W, traded = built.W, built.traded
    first = max(start - 1, 0)
    day_idx, coin_idx = np.nonzero((W[first:] != 0.0) | (traded[first:] != 0.0))
    day_idx = day_idx + first
    days = base.panel.days
    symbols = np.asarray(base.panel.symbols)
    weights = {
        "day": days[day_idx],
        "symbol": symbols[coin_idx],
        "weight": W[day_idx, coin_idx],
        "traded": traded[day_idx, coin_idx],
        "cost": np.zeros(len(day_idx)) if cost_matrix is None else cost_matrix[day_idx, coin_idx],
    }
    fund = _funding_dense(base, W)
    f_day, f_coin = np.nonzero(fund[start:] != 0.0)
    f_day = f_day + start
    funding = {"day": days[f_day], "symbol": symbols[f_coin], "funding": fund[f_day, f_coin]}
    return BookRows(name, weights, funding)


def book_line_rows(prep: as1_cells.AS1Prepared, line: decl.AS1Cell, result: CellResult) -> list[BookRows]:
    """The books written for one line with a figure, from the day before its series starts.

    A delay-0 line: its own book (`book` value `cell`) and every twin book (`twin-<lag>`), as `book.twin_books` builds
    them from the AS1 score matrix through the carrier of the line. A delay-1 line: its own book only. A reader's series
    builder uses these rows: the tested columns of `daily.parquet` for a delay-0 line come from its own and its twin
    books alone.
    """
    base = prep.base
    carrier = decl.carrier(line)
    score = feat.signal_matrix(prep.scores, line.signal, line.L)
    start = int(result.start or 0)
    name = decl.line_id(line)
    if line.delay == 1:
        own = _own_book(base, score, carrier)
        return [_rows_of(base, BOOK_CELL, own, _cost_matrix(base, score, carrier, own, name), start)]
    own, twins = book.twin_books(
        base.panel,
        base.R,
        base.last_bar,
        score,
        base.rank,
        base.cost50,
        base.rate_open,
        base.rate_intraday,
        cell=carrier,
    )
    out = [_rows_of(base, BOOK_CELL, own, _cost_matrix(base, score, carrier, own, name), start)]
    for lag, twin in zip(book.stale_lags(carrier), twins, strict=True):
        out.append(_rows_of(base, f"{TWIN_PREFIX}{lag}", twin, None, start))
    return out


# 2. Tables, groups and the seal


def _book_table(schema: pa.Schema, line_id: str, book_name: str, columns: Mapping[str, np.ndarray]) -> pa.Table:
    n = len(next(iter(columns.values())))
    data: dict[str, Any] = {}
    for field_ in schema:
        if field_.name == "cell":
            data["cell"] = pa.array([line_id] * n, pa.string())
        elif field_.name == "book":
            data["book"] = pa.array([book_name] * n, pa.string())
        else:
            data[field_.name] = pa.array(columns[field_.name], field_.type)
    return pa.table(data, schema=schema)


def _book_daily_table(line_id: str, scored: CellResult | ControlResult) -> pa.Table:
    n = len(scored.gross)  # type: ignore[arg-type]
    nan = np.full(n, np.nan)
    tested_gross = getattr(scored, "tested_gross", None)
    tested_net = getattr(scored, "tested_net", None)
    columns = {
        "day": scored.days,
        "gross": scored.gross,
        "cost": scored.cost,
        "funding": scored.funding,
        "netExFunding": scored.net_ex_funding,
        "net": scored.net,
        "testedGross": nan if tested_gross is None else tested_gross,
        "testedNet": nan if tested_net is None else tested_net,
        "held": scored.held_per_day,
    }
    table = _book_table(BOOK_DAILY_SCHEMA, line_id, BOOK_CELL, columns)  # type: ignore[arg-type]
    if tested_gross is None:
        # A control has no tested series: the two columns hold nulls and not NaN.
        nulls = pa.nulls(n, pa.float64())
        for name in ("testedGross", "testedNet"):
            table = table.set_column(BOOK_DAILY_SCHEMA.get_field_index(name), name, nulls)
    return table


def _is_written_cell(result: CellResult | ControlResult) -> bool:
    """A line with a figure, of either delay, has its books in `weights.parquet` and `funding.parquet`."""
    return isinstance(result, CellResult) and result.status == STATUS_OK


def _group_keys(file: pq.ParquetFile, names: Sequence[str]) -> list[tuple[str, ...]]:
    """The values of the key columns of every row group of a file written here (each group holds one value of each)."""
    meta = file.metadata
    columns = [file.schema_arrow.get_field_index(name) for name in names]
    out: list[tuple[str, ...]] = []
    for g in range(meta.num_row_groups):
        key: list[str] = []
        for column in columns:
            stats = meta.row_group(g).column(column).statistics
            if stats is None or stats.min != stats.max:
                raise ArtifactError("a row group must hold exactly one value of each key column")
            key.append(stats.min)
        out.append(tuple(key))
    return out


def _unique_groups(file: pq.ParquetFile, names: Sequence[str], label: str) -> dict[tuple[str, ...], int]:
    """Key of each row group to its index. More than one group for a key is refused."""
    out: dict[tuple[str, ...], int] = {}
    for g, key in enumerate(_group_keys(file, names)):
        if key in out:
            raise ArtifactError(f"{label}: more than one row group for {key}")
        out[key] = g
    return out


def _bytes_by_cell(path: Path) -> dict[str, int]:
    """The compressed bytes of the row groups of a file written here, summed per line id (one group per book)."""
    file = pq.ParquetFile(path)
    meta = file.metadata
    out: dict[str, int] = {}
    for g, key in enumerate(_group_keys(file, ("cell",))):
        rg = meta.row_group(g)
        out[key[0]] = out.get(key[0], 0) + sum(rg.column(c).total_compressed_size for c in range(rg.num_columns))
    return out


def _marked_schema(schema: pa.Schema) -> pa.Schema:
    return schema.with_metadata({b"mark": MARK.encode("utf-8")})


def _refuse_existing(run_dir: Path, names: Sequence[str]) -> None:
    for name in names:
        for path in (run_dir / name, run_dir / f"{name}{PARTIAL_SUFFIX}"):
            if path.exists():
                raise ArtifactError(f"{path.name} exists already: the artifacts are written once")


def _refuse_sealed_days(days: np.ndarray, where: str) -> None:
    """Refuse a frame that holds a day at or after 2025-01-01 (the sealed span is not written)."""
    if len(days) and int(np.max(days)) >= EXPLORE_END_MS:
        raise ArtifactError(f"{where}: a day lies on or after 2025-01-01, the sealed span is not written")


def _refuse_sealed_files(paths: Sequence[Path]) -> None:
    """Refuse a written file whose row-group statistics of the `day` column are missing or reach 2025-01-01.

    The third layer of the seal: it reads the files as they lie on disk (under their partial names, before the rename)
    and does not trust the arrays that were written. A group with no usable minimum and maximum is refused as well,
    because a day in it could not be seen.
    """
    # CHOICE: the name in the message is the final name of the file, so that a refusal under the partial name reads
    # as the refusals of XS2's and X1's check of the written files do.
    for path in paths:
        name = path.name.removesuffix(PARTIAL_SUFFIX)
        meta = pq.read_metadata(path)
        day = pq.read_schema(path).get_field_index("day")
        if day < 0:
            raise ArtifactError(f"{name}: the file has no day column")
        for group in range(meta.num_row_groups):
            stats = meta.row_group(group).column(day).statistics
            if stats is None or not stats.has_min_max or int(stats.max) >= EXPLORE_END_MS:
                raise ArtifactError(f"{name}: a day lies on or after 2025-01-01, the sealed span is not written")


def remove_artifacts(run_dir: Path) -> None:
    """Remove every final and partial name of the four files from `run_dir`. A name that is not there is skipped."""
    for name in ARTIFACT_FILES:
        (run_dir / name).unlink(missing_ok=True)
        (run_dir / f"{name}{PARTIAL_SUFFIX}").unlink(missing_ok=True)


# 3. The three book files


@dataclass(frozen=True)
class FeaturesReport:
    """What `write_features` wrote: the name, the rows and columns, the matrices, the bytes and the check."""

    names: tuple[str, ...]
    rows: Mapping[str, int]
    columns: int
    matrices: int
    file_bytes: Mapping[str, int]
    values_checked: int
    write_seconds: float
    check_seconds: float


@dataclass(frozen=True)
class ArtifactsReport:
    """What `write_artifacts` wrote: the report of each group, in the order of the four files."""

    book: ArtifactReport
    features: FeaturesReport

    @property
    def names(self) -> tuple[str, ...]:
        """The four file names in the order daily, weights, funding, features."""
        return (*self.book.names, *self.features.names)


def write_book_artifacts(
    prep: as1_cells.AS1Prepared,
    funding_frames: Mapping[str, pd.DataFrame],
    cells: Sequence[decl.AS1Cell],
    control_list: Sequence[str],
    scored: Sequence[CellResult | ControlResult],
    run_dir: Path,
    *,
    keep: bool = True,
) -> ArtifactReport:
    """Write `daily.parquet` (every line with a figure, the book controls and the flat baseline),
    `weights.parquet` and `funding.parquet` (the books of every line with a figure, both delays), once, and check that
    they reproduce the figures of the run. X1's rules (`x1_cross_section.write_artifacts`) with the AS1 line ids.

    A delay-0 line writes its own book (`book` value `cell`) and its twin books (`twin-<lag>`), a delay-1 line its own
    book, so that a reader can rebuild `testedGross` and `testedNet` of every delay-0 line and the net of every delay-1
    line from the stored books alone. The controls and the flat baseline write rows in `daily.parquet` only and a line
    with no figure writes nothing. One row group per line in `daily.parquet`, one per line and book in the other two.
    The weights of a line are rebuilt from the AS1 score matrix through the carrier and its stale lags.

    The files are written under a `.partial` name, read back and checked with `check_book_artifacts` (which needs the
    raw funding frames of the pull), then their written days are read from the file statistics, and only then renamed.
    On any failure (an interrupt or a SIGTERM included) every partial file and every final name of the three is removed
    and the error is raised again. The caller builds every section of the report that does not describe the artifacts
    BEFORE this call: it is the last step that can fail. With `keep` false the three files are deleted after the check.
    """
    # CHOICE: as XS2's and X1's writers, `daily.parquet` holds the controls too (their `testedGross` and `testedNet`
    # are null), and the flat baseline a row for every day of the panel. `funding.parquet` carries a `book` column like
    # `weights.parquet`, because the twin books pay funding too.
    ids = _line_ids(cells, control_list)
    if len(ids) != len(scored):
        raise ValueError("one result is needed for every line")
    for k, result in enumerate(scored):
        if _result_id(result) != ids[k]:
            raise ValueError(f"result {k} is {_result_id(result)!r}, the line is {ids[k]!r}")
    run_dir.mkdir(parents=True, exist_ok=True)
    _refuse_existing(run_dir, BOOK_FILES)
    for k, result in enumerate(scored):
        if result.status == STATUS_OK:
            _refuse_sealed_days(np.asarray(result.days), ids[k])
    _refuse_sealed_days(prep.panel.days, "the panel")
    partial = {name: run_dir / f"{name}{PARTIAL_SUFFIX}" for name in BOOK_FILES}
    final = {name: run_dir / name for name in BOOK_FILES}
    schemas = {
        DAILY_FILE: _marked_schema(BOOK_DAILY_SCHEMA),
        WEIGHTS_FILE: _marked_schema(BOOK_WEIGHTS_SCHEMA),
        FUNDING_FILE: _marked_schema(BOOK_FUNDING_SCHEMA),
    }
    rows = dict.fromkeys(BOOK_FILES, 0)
    try:
        started = time.perf_counter()
        with (
            pq.ParquetWriter(partial[DAILY_FILE], schemas[DAILY_FILE], compression=PARQUET_COMPRESSION) as daily,
            pq.ParquetWriter(partial[WEIGHTS_FILE], schemas[WEIGHTS_FILE], compression=PARQUET_COMPRESSION) as weights,
            pq.ParquetWriter(partial[FUNDING_FILE], schemas[FUNDING_FILE], compression=PARQUET_COMPRESSION) as funding,
        ):
            for k, result in enumerate(scored):
                if result.status != STATUS_OK:
                    continue
                table = _book_daily_table(ids[k], result)
                daily.write_table(table)
                rows[DAILY_FILE] += table.num_rows
                if k < len(cells) and _is_written_cell(result):
                    for part in book_line_rows(prep, cells[k], result):  # type: ignore[arg-type]
                        if len(part.weights["day"]):
                            wt = _book_table(BOOK_WEIGHTS_SCHEMA, ids[k], part.book, part.weights)
                            weights.write_table(wt)
                            rows[WEIGHTS_FILE] += wt.num_rows
                        if len(part.funding["day"]):
                            ft = _book_table(BOOK_FUNDING_SCHEMA, ids[k], part.book, part.funding)
                            funding.write_table(ft)
                            rows[FUNDING_FILE] += ft.num_rows
        write_seconds = time.perf_counter() - started
        started = time.perf_counter()
        summary = check_book_artifacts(
            prep,
            funding_frames,
            cells,
            control_list,
            scored,
            partial[DAILY_FILE],
            partial[WEIGHTS_FILE],
            partial[FUNDING_FILE],
        )
        _refuse_sealed_files(tuple(partial.values()))
        check_seconds = time.perf_counter() - started
        report = ArtifactReport(
            names=BOOK_FILES,
            rows=rows,
            weights_bytes=_bytes_by_cell(partial[WEIGHTS_FILE]) if rows[WEIGHTS_FILE] else {},
            funding_bytes=_bytes_by_cell(partial[FUNDING_FILE]) if rows[FUNDING_FILE] else {},
            daily_bytes=partial[DAILY_FILE].stat().st_size,
            file_bytes={name: partial[name].stat().st_size for name in BOOK_FILES},
            check=summary,
            write_seconds=write_seconds,
            check_seconds=check_seconds,
        )
        if keep:
            # CHOICE: as XS2's and X1's writers, the three renames cannot be one step of the operating system. Any
            # failure from here on removes all three final names, whether or not the rename of each had happened (an
            # interrupt can land between a rename and the bookkeeping of it): their absence was checked at entry and the
            # run folder is unique to this run, so every final file that exists then is this call's.
            for name in BOOK_FILES:
                partial[name].rename(final[name])
        else:
            for name in BOOK_FILES:
                partial[name].unlink()
        return report
    except BaseException:
        for path in (*partial.values(), *final.values()):
            path.unlink(missing_ok=True)
        raise


# 4. The consistency check of the book files


def _same(a: np.ndarray, b: np.ndarray) -> bool:
    return bool(np.array_equal(a, b, equal_nan=True))


def _close(a: np.ndarray, b: np.ndarray) -> bool:
    return a.shape == b.shape and bool(np.all(np.abs(a - b) <= CONSISTENCY_TOL))


@dataclass(frozen=True)
class _Grid:
    """The panel's day grid and coin index, to turn stored rows back into (day, coin) arrays."""

    day0: int
    shape: tuple[int, int]
    coins: pd.Index


def _dense(
    grid: _Grid, columns: Mapping[str, np.ndarray] | None, names: Sequence[str], where: str
) -> dict[str, np.ndarray]:
    """Stored rows (columns `day`, `symbol` and `names`) as arrays of the panel's shape. No group means no row."""
    out = {name: np.zeros(grid.shape) for name in names}
    if columns is None or len(columns["day"]) == 0:
        return out
    t_len, n_coins = grid.shape
    offset = np.asarray(columns["day"], dtype=np.int64) - grid.day0
    coin = grid.coins.get_indexer(columns["symbol"])
    if (coin < 0).any() or (offset % DAY_MS != 0).any() or (offset < 0).any() or (offset >= t_len * DAY_MS).any():
        raise ArtifactError(f"{where}: a row names a coin or a day outside the panel")
    day = offset // DAY_MS
    flat = day * n_coins + coin
    if len(np.unique(flat)) != len(flat):
        raise ArtifactError(f"{where}: a coin and day appear twice")
    for name in names:
        out[name][day, coin] = columns[name]
    return out


def _settlement_funding(base: Prepared, frames: Mapping[str, pd.DataFrame], W: np.ndarray, start: int) -> np.ndarray:
    """The funding of a book per day and coin from the RAW settlements of the pull, written apart from the writer's.

    Each settlement time is rounded to the hour as the engine rounds it. One at 00:00 UTC of day d is charged on the
    previous day's weight times its growth, any other on the weight of its own day, a long paying a positive rate. A
    settlement outside the panel's days is ignored. Coins the book never holds are skipped (their funding is zero).
    """
    t_len = W.shape[0]
    day0 = int(base.panel.days[0])
    growth = _growth(base)
    out = np.zeros_like(W)
    for j in np.flatnonzero((W != 0.0).any(axis=0)):
        frame = frames.get(base.panel.symbols[j])
        if frame is None or len(frame) == 0:
            continue
        times = np.asarray(frame["time"]).astype(np.int64)
        rates = np.asarray(frame["rate"], dtype=np.float64)
        rel = (times + HOUR_MS // 2) // HOUR_MS * HOUR_MS - day0
        day = rel // DAY_MS
        inside = (day >= 0) & (day < t_len)
        rel, day, rates = rel[inside], day[inside], rates[inside]
        previous = np.zeros(t_len)
        previous[1:] = W[:-1, j] * growth[:-1, j]
        notional = np.where(rel % DAY_MS == 0, previous[day], W[day, j])
        out[:, j] = np.bincount(day, weights=rates * notional, minlength=t_len)
    return out[start:]


def _refuse_early_rows(
    grid: _Grid, columns: Mapping[str, np.ndarray] | None, first_index: int, where: str, what: str
) -> None:
    """Refuse a stored row dated before the panel index `first_index` (the line's weights are written from the day
    before its series starts, its funding from its first day: an earlier row is not a row of this line)."""
    if columns is None or len(columns["day"]) == 0:
        return
    limit = grid.day0 + max(first_index, 0) * DAY_MS
    if int(np.min(columns["day"])) < limit:
        raise ArtifactError(f"{where}: a {what} row lies before the first day this line stores it")


def _check_cost_column(
    base: Prepared, delay: int, name: str, traded: np.ndarray, cost_col: np.ndarray, where: str
) -> None:
    """A twin pays no cost. A delay-0 line's cost column is its traded notional times the cost of the day before the
    fill. A delay-1 line's lies between that notional times the cost of one day before and of two days before the fill
    (the split of rebuild trades and exits is the writer's, and the sum over coins is checked by the rebuilt net)."""
    c = base.cost50
    if name != BOOK_CELL:
        if np.any(cost_col != 0.0):
            raise ArtifactError(f"{where}: the cost column of a twin book must be zero")
        return
    newer = np.zeros_like(c)
    newer[1:] = c[:-1]
    if delay == 0:
        if not _close(cost_col, traded * newer):
            raise ArtifactError(f"{where}: the cost column is not the traded notional times the cost of a side")
        return
    older = np.zeros_like(c)
    older[2:] = c[:-2]
    older[1] = c[0]
    low = traded * np.minimum(newer, older) - CONSISTENCY_TOL
    high = traded * np.maximum(newer, older) + CONSISTENCY_TOL
    if np.any(cost_col < low) or np.any(cost_col > high):
        raise ArtifactError(f"{where}: the cost column is outside what the cost of a side allows")


def _rebuild_line(
    base: Prepared,
    frames: Mapping[str, pd.DataFrame],
    grid: _Grid,
    line: decl.AS1Cell,
    result: CellResult,
    daily: Mapping[str, np.ndarray],
    parts: Mapping[str, tuple[Mapping[str, np.ndarray] | None, Mapping[str, np.ndarray] | None]],
    *,
    settlements: bool,
    daily_name: str,
) -> int:
    """Rebuild one line's series from its stored books through `book.build_series` and compare with `daily.parquet`.

    `line` is the AS1 line (the carrier is derived inside `expected_books`), and `result` needs only `cell_id` (the AS1
    line id, for the messages) and `start`. Every book (the line's own, and for a delay-0 line each twin) is rebuilt
    from its stored weights, traded notional, cost and funding rows: gross is the sum of weight times the day's return,
    cost and funding the sums of their columns. The series starts on `result.start`. Gross, cost, funding,
    `netExFunding`, net and the coins held must equal the daily columns within 1e-12, and for a delay-0 line so must
    `testedGross` and `testedNet` (the twin books are stored, the twins of a delay-1 line are not, so its tested
    columns are only compared with the result). With `settlements` the funding rows of every book must also equal the
    funding re-derived from the raw settlements. Returns the number of books rebuilt.
    """
    line_id = result.cell_id
    t_len = grid.shape[0]
    start = int(result.start)  # type: ignore[arg-type]
    r_fill = np.where(np.isfinite(base.R), base.R, 0.0)
    names = expected_books(line)
    built: dict[str, book.Book] = {}
    for name in names:
        w_cols, f_cols = parts[name]
        where = f"{line_id} {name}"
        _refuse_early_rows(grid, w_cols, start - 1, where, "weights")
        _refuse_early_rows(grid, f_cols, start, where, "funding")
        w = _dense(grid, w_cols, ("weight", "traded", "cost"), where)
        f = _dense(grid, f_cols, ("funding",), where)
        W, traded, cost_col, fund = w["weight"], w["traded"], w["cost"], f["funding"]
        _check_cost_column(base, line.delay, name, traded, cost_col, where)
        if settlements and not _close(fund[start:], _settlement_funding(base, frames, W, start)):
            raise ArtifactError(f"{where}: the funding differs from the funding of the settlements of the pull")
        built[name] = book.Book(
            gross=(W * r_fill).sum(axis=1),
            cost=cost_col.sum(axis=1),
            funding=fund.sum(axis=1),
            W=W,
            traded=traded,
            exits=np.zeros(t_len, dtype=np.int64),
            first_invested=start,
        )
    series = book.build_series(built[BOOK_CELL], tuple(built[n] for n in names[1:]), start=start)
    pairs = [
        ("gross", series.gross),
        ("cost", series.cost),
        ("funding", series.funding),
        ("netExFunding", series.net_ex_funding),
        ("net", series.net),
    ]
    if line.delay == 0:
        pairs += [("testedGross", series.tested_gross), ("testedNet", series.tested_net)]
    for name, rebuilt in pairs:
        if not _close(np.asarray(rebuilt), np.asarray(daily[name])):
            raise ArtifactError(f"{line_id}: the {name} rebuilt from the stored books differs from {daily_name}")
    if not np.array_equal(series.held_per_day, daily["held"]):
        raise ArtifactError(f"{line_id}: the coins held rebuilt from the stored books differ from {daily_name}")
    return len(names)


def _group_columns(file: pq.ParquetFile, group: int | None, names: Sequence[str]) -> dict[str, np.ndarray] | None:
    if group is None:
        return None
    table = file.read_row_group(group)
    out = {name: table.column(name).to_numpy() for name in names if name != "symbol"}
    out["symbol"] = np.asarray(table.column("symbol").to_pandas())
    return out


BOOK_DAILY_COLUMNS = ("day", "gross", "cost", "funding", "netExFunding", "net", "held")


def _check_schema(file: pq.ParquetFile, schema: pa.Schema, name: str) -> None:
    """The file's columns and types are the expected schema's, in its order."""
    if not file.schema_arrow.remove_metadata().equals(schema):
        raise ArtifactError(f"{name}: the columns or their types differ from the expected schema")


def check_book_artifacts(
    prep: as1_cells.AS1Prepared,
    funding_frames: Mapping[str, pd.DataFrame],
    cells: Sequence[decl.AS1Cell],
    control_list: Sequence[str],
    scored: Sequence[CellResult | ControlResult],
    daily_path: Path,
    weights_path: Path,
    funding_path: Path,
) -> CheckSummary:
    """Read the three book files back and refuse (ArtifactError) anything they do not reproduce.

    Groups: `daily.parquet` holds exactly one row group for every line with a figure, a planned line and no other, and
    `weights.parquet` and `funding.parquet` at most one per line and book of a line with a figure (a missing group is an
    empty book, which the rebuild then tests). A duplicate group, an id that is not a planned line, a control or a line
    with no figure in the weights, and a book that the line does not write are refused.

    Lines: the rows of every line must equal the arrays of its result exactly, and `netExFunding` and `net` must be
    gross less cost, less funding (within 1e-12). Every line with a figure is rebuilt from its stored books with
    `_rebuild_line` (the delay-0 lines' tested columns from their twin books too), and a delay-1 line must start on the
    day of its delay-0 line. The funding rows of every book are re-derived from the raw settlements of the pull for
    every line with a figure: the stride is fixed at 1 (ruling A94), no sample is drawn, so the field `funding_seed` of
    the summary holds 0, which marks that no draw is made, and `funding_cells_checked` equals `cells_rebuilt`.

    What this check does NOT do: it does not re-derive the stored weights from the scores (`run_book` of the restricted
    `signal_matrix`). An error shared by the scorer and the writer, in `decl.carrier` or in `signal_matrix` say, is the
    declaration tests' job (and `features.parquet` lets a reader re-derive the scores). A drift between the writer and
    the scorer is caught another way: the series rebuilt from the stored books must equal the arrays of the result,
    which the scorer made by a separate path (`as1_cells.score_book_cell`).
    """
    ids = _line_ids(cells, control_list)
    if len(ids) != len(scored):
        raise ValueError("one result is needed for every line")
    n_cells = len(cells)
    base = prep.base
    panel = base.panel
    grid = _Grid(day0=int(panel.days[0]), shape=panel.open.shape, coins=pd.Index(panel.symbols))
    daily_file = pq.ParquetFile(daily_path)
    w_file = pq.ParquetFile(weights_path)
    f_file = pq.ParquetFile(funding_path)
    for file, schema, path in (
        (daily_file, BOOK_DAILY_SCHEMA, daily_path),
        (w_file, BOOK_WEIGHTS_SCHEMA, weights_path),
        (f_file, BOOK_FUNDING_SCHEMA, funding_path),
    ):
        _check_schema(file, schema, path.name)
    planned = set(ids)
    with_figure = {ids[k] for k, r in enumerate(scored) if r.status == STATUS_OK}
    written = {ids[k]: cells[k] for k in range(n_cells) if _is_written_cell(scored[k])}
    d_groups = _unique_groups(daily_file, ("cell",), daily_path.name)
    w_groups = _unique_groups(w_file, ("cell", "book"), weights_path.name)
    f_groups = _unique_groups(f_file, ("cell", "book"), funding_path.name)
    for (line_id,) in d_groups:
        if line_id not in planned:
            raise ArtifactError(f"{daily_path.name}: rows for {line_id}, which is not a planned line")
        if line_id not in with_figure:
            raise ArtifactError(f"{line_id} has no figure but has rows in {daily_path.name}")
    for line_id in sorted(with_figure):
        if (line_id,) not in d_groups:
            raise ArtifactError(f"{line_id} has no rows in {daily_path.name}")
    for path, groups in ((weights_path, w_groups), (funding_path, f_groups)):
        for line_id, name in groups:
            if line_id not in planned:
                raise ArtifactError(f"{path.name}: rows for {line_id}, which is not a planned line")
            if line_id not in written:
                raise ArtifactError(f"{path.name}: rows for {line_id}, which is not a line with a figure")
            if name not in expected_books(written[line_id]):
                raise ArtifactError(f"{path.name}: {line_id} has a group for the book {name}, which it does not write")
    position = {line_id: k for k, line_id in enumerate(ids)}
    cells_rebuilt = books_rebuilt = 0
    for k, result in enumerate(scored):
        line_id = ids[k]
        if result.status != STATUS_OK:
            continue
        table = daily_file.read_row_group(d_groups[(line_id,)])
        daily = {name: table.column(name).to_numpy() for name in BOOK_DAILY_COLUMNS}
        _refuse_sealed_days(daily["day"], f"{daily_path.name} {line_id}")
        for name, expected in (
            ("day", result.days),
            ("gross", result.gross),
            ("cost", result.cost),
            ("funding", result.funding),
            ("netExFunding", result.net_ex_funding),
            ("net", result.net),
            ("held", result.held_per_day),
        ):
            if not _same(daily[name], np.asarray(expected)):
                raise ArtifactError(f"{daily_path.name}: column {name} of {line_id} differs from the result")
        for name, attr in (("testedGross", "tested_gross"), ("testedNet", "tested_net")):
            expected = getattr(result, attr, None)
            have = table.column(name).to_numpy()
            if expected is None:
                if table.column(name).null_count != len(have):
                    raise ArtifactError(f"{daily_path.name}: column {name} of control {line_id} must be null")
            else:
                daily[name] = have
                if not _same(have, np.asarray(expected)):
                    raise ArtifactError(f"{daily_path.name}: column {name} of {line_id} differs from the result")
        if not _close(daily["netExFunding"], daily["gross"] - daily["cost"]):
            raise ArtifactError(f"{line_id}: netExFunding is not gross less cost in {daily_path.name}")
        if not _close(daily["net"], daily["gross"] - daily["cost"] - daily["funding"]):
            raise ArtifactError(f"{line_id}: net is not gross less cost less funding in {daily_path.name}")
        if line_id not in written:
            continue
        line = written[line_id]
        if line.delay == 1:
            partner = position.get(decl.line_id(replace(line, delay=0)))
            if partner is not None:
                other = scored[partner]
                if other.status == STATUS_OK and other.start != result.start:  # type: ignore[union-attr]
                    raise ArtifactError(f"{line_id}: a delay-1 line must start on the day of its delay-0 line")
        parts = {
            name: (
                _group_columns(w_file, w_groups.get((line_id, name)), ("day", "symbol", "weight", "traded", "cost")),
                _group_columns(f_file, f_groups.get((line_id, name)), ("day", "symbol", "funding")),
            )
            for name in expected_books(line)
        }
        books_rebuilt += _rebuild_line(
            base,
            funding_frames,
            grid,
            line,
            result,  # type: ignore[arg-type]
            daily,
            parts,
            settlements=True,
            daily_name=daily_path.name,
        )
        cells_rebuilt += 1
    # CHOICE: as XS2's check at the stride 1, every line with a figure is checked against the raw settlements, so the
    # summary reports a stride of 1 and as many lines checked as rebuilt. The seed field holds 0 because no sample is
    # drawn (XS2 and X1 hold their fixed check seed there).
    return CheckSummary(
        lines=len(with_figure),
        cells_rebuilt=cells_rebuilt,
        books_rebuilt=books_rebuilt,
        funding_stride=1,
        funding_seed=0,
        funding_cells_checked=cells_rebuilt,
    )


# 5. The features artifact


def _feature_keys(scores: feat.ActivityScores) -> list[tuple[str, int]]:
    """The `(name, L)` of every matrix, in the order of `decl.SIGNALS` then L."""
    order = {name: i for i, name in enumerate(decl.SIGNALS)}
    return sorted(scores.matrices, key=lambda key: (order[key[0]], key[1]))


def _feature_schema(keys: Sequence[tuple[str, int]]) -> pa.Schema:
    return pa.schema(
        [("coin", pa.string()), ("day", pa.int64()), *((f"{name}_{length}", pa.float64()) for name, length in keys)]
    )


def write_features(
    scores: feat.ActivityScores, panel: book.Panel, run_dir: Path, *, keep: bool = True
) -> FeaturesReport:
    """Write `features.parquet`: one row per (coin, day) of the whole panel, one float64 column per matrix of `scores`
    (`<name>_<L>`, NaN written as null), `coin` (string) and `day` (int64, ms) first, one row group per coin, zstd. Then
    read it back and require every value to equal the score matrix exactly.

    A reader does not need this file to rebuild a series: it is a hashed artifact for a reader who wants the scores the
    weights came from. The same partial-name, check, seal and rename steps as the other files apply. With `keep` false
    the file is deleted.
    """
    keys = _feature_keys(scores)
    shape = panel.open.shape
    for key in keys:
        matrix = scores.matrices[key]
        if not isinstance(matrix, np.ndarray) or matrix.dtype != np.float64 or matrix.shape != shape:
            raise ArtifactError(f"the score {key} must be a float64 array of shape {shape}")
    _refuse_sealed_days(panel.days, "features")
    run_dir.mkdir(parents=True, exist_ok=True)
    _refuse_existing(run_dir, (FEATURES_FILE,))
    schema = _feature_schema(keys)
    partial = run_dir / f"{FEATURES_FILE}{PARTIAL_SUFFIX}"
    final = run_dir / FEATURES_FILE
    try:
        started = time.perf_counter()
        rows = 0
        with pq.ParquetWriter(partial, _marked_schema(schema), compression=PARQUET_COMPRESSION) as writer:
            for j, symbol in enumerate(panel.symbols):
                data: dict[str, pa.Array] = {
                    "coin": pa.array([symbol] * shape[0], pa.string()),
                    "day": pa.array(panel.days, pa.int64()),
                }
                for name, length in keys:
                    values = scores.matrices[(name, length)][:, j]
                    data[f"{name}_{length}"] = pa.array(values, pa.float64(), mask=np.isnan(values))
                writer.write_table(pa.table(data, schema=schema))
                rows += shape[0]
        write_seconds = time.perf_counter() - started
        started = time.perf_counter()
        checked = check_features(scores, panel, partial)
        _refuse_sealed_files((partial,))
        check_seconds = time.perf_counter() - started
        report = FeaturesReport(
            names=(FEATURES_FILE,),
            rows={FEATURES_FILE: rows},
            columns=len(schema),
            matrices=len(keys),
            file_bytes={FEATURES_FILE: partial.stat().st_size},
            values_checked=checked,
            write_seconds=write_seconds,
            check_seconds=check_seconds,
        )
        if keep:
            partial.rename(final)
        else:
            partial.unlink()
        return report
    except BaseException:
        partial.unlink(missing_ok=True)
        final.unlink(missing_ok=True)
        raise


def check_features(scores: feat.ActivityScores, panel: book.Panel, path: Path) -> int:
    """Read `features.parquet` back and refuse (ArtifactError) anything that is not the score matrices exactly.

    The schema, one row group per coin of the panel and no other, the `coin` and `day` columns, and for every matrix
    and coin: a null exactly where the score is NaN, no stored NaN, and the same value everywhere else. Returns the
    number of values compared.
    """
    keys = _feature_keys(scores)
    schema = _feature_schema(keys)
    file = pq.ParquetFile(path)
    _check_schema(file, schema, path.name)
    groups = _unique_groups(file, ("coin",), path.name)
    symbols = tuple(panel.symbols)
    if {key[0] for key in groups} != set(symbols):
        raise ArtifactError(f"{path.name}: the row groups are not the coins of the panel")
    t_len = panel.open.shape[0]
    compared = 0
    for j, symbol in enumerate(symbols):
        table = file.read_row_group(groups[(symbol,)])
        if table.num_rows != t_len:
            raise ArtifactError(f"{path.name}: {symbol} has {table.num_rows} rows, the panel {t_len} days")
        if table.column("coin").to_pylist() != [symbol] * t_len:
            raise ArtifactError(f"{path.name}: a row of the group of {symbol} names another coin")
        if not np.array_equal(table.column("day").to_numpy(), panel.days):
            raise ArtifactError(f"{path.name}: the days of {symbol} are not the panel's")
        _refuse_sealed_days(table.column("day").to_numpy(), f"{path.name} {symbol}")
        for name, length in keys:
            want = scores.matrices[(name, length)][:, j]
            column = table.column(f"{name}_{length}").combine_chunks()
            missing = np.isnan(want)
            if column.null_count != int(missing.sum()) or not np.array_equal(
                column.is_null().to_numpy(zero_copy_only=False), missing
            ):
                raise ArtifactError(f"{path.name}: {name}_{length} of {symbol} has nulls where the score is not NaN")
            valid = column.drop_null().to_numpy(zero_copy_only=False)
            if np.isnan(valid).any() or not np.array_equal(valid, want[~missing]):
                raise ArtifactError(f"{path.name}: {name}_{length} of {symbol} differs from the score matrix")
            compared += t_len
    return compared


# 6. All four files


def write_artifacts(
    prep: as1_cells.AS1Prepared,
    funding_frames: Mapping[str, pd.DataFrame],
    scores: feat.ActivityScores,
    panel: book.Panel,
    cells: Sequence[decl.AS1Cell],
    control_list: Sequence[str],
    scored: Sequence[CellResult | ControlResult],
    run_dir: Path,
    *,
    keep: bool = True,
) -> ArtifactsReport:
    """Write the four files, in the order daily, weights, funding, features, and check them.

    Each group is written under partial names, checked and renamed by its own writer (`write_book_artifacts`,
    `write_features`). Any failure of either group, a SIGTERM (`Terminated`) included, removes every partial and final
    file of the four, so a failed run leaves no artifact of this study: the file names are checked first and a name that
    exists is refused before anything is written, and nothing already there is removed.
    """
    # CHOICE: unlike XS2's writer, which takes its market, the funding frames, the scores and the panel are passed one
    # by one, because the study's market class lives in the study module and an engine module does not import a study
    # module (the brief of 62f2, section 5.1).
    run_dir.mkdir(parents=True, exist_ok=True)
    _refuse_existing(run_dir, ARTIFACT_FILES)
    try:
        book_report = write_book_artifacts(prep, funding_frames, cells, control_list, scored, run_dir, keep=keep)
        features_report = write_features(scores, panel, run_dir, keep=keep)
    except BaseException:
        remove_artifacts(run_dir)
        raise
    return ArtifactsReport(book=book_report, features=features_report)
