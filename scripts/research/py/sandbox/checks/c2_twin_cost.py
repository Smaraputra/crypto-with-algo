"""The twin cost of the book cells of a closed run, audit case C2 (build brief 47, draft 2).

SANDBOX, exploration, no claim. The command scores nothing, charges no trial, draws no random number, names no cell and
cannot revive or nominate one.

    python -m sandbox.checks.c2_twin_cost --out-root PATH --scan-json PATH --report PATH [--line-counts]

In the closed book modules a delay-0 cell paid its own trading cost and was compared with stale-score twin books that
paid none. For such a cell the tested series of the scan (column `testedNet` of `daily.parquet`) is, day by day:

    testedNet = (cell gross - cell funding - cell cost) - mean over twin books of (twin gross - twin funding)

Had the twins paid the cost of their own trades, the series would be `testedNet + mean twin cost`. Had neither side
paid, it would be `testedNet + cell cost`. The command measures both terms per cell, from the stored rows of the run,
and reports their distribution over the cells of one run.

`--scan-json` is the stored scan record of the module: the command reads `study` and `runId`, and for each cell its
`recordId` and the figures `observedSharpe`, `probability` and `numTrials` of item 2. `--out-root` is the sandbox output
root that holds `runs/<logged name>/<run id>`. `--report` is the JSON file to write: the command refuses a path inside
`--out-root` and an existing file, and writes the file with mode 600 through a temporary file in the same folder and a
rename. `--line-counts` adds the counts of the cells that reach the deflated Sharpe line under each view.

Value discipline. No figure goes to the terminal: on success the command prints the path of the report and the line
"twin cost written". A refusal prints one line "twin cost refused: <reason>" to stderr and exits 2. Any other error
prints "twin cost failed: <type of the error>" with no message and no traceback, and exits 2. The report holds no record
id and no value of a series on a day.
"""

from __future__ import annotations

import argparse
import importlib
import json
import math
import os
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from r4 import stats as r4_stats
from sandbox import runner, scan
from sandbox.checks.a3_implied_count import check_report_path, read_scan_record

MARK = "SANDBOX, exploration, no claim"
WHAT = "twin cost of the book cells of a closed run, audit case C2"
DAY_MS = 86_400_000
DAILY_FILE = "daily.parquet"
WEIGHTS_FILE = "weights.parquet"
BOOK_CELL = "cell"
TWIN_PREFIX = "twin-"
TOLERANCE = 1e-9
LINE = 0.95
ANNUAL = math.sqrt(365)
REPORT_MODE = 0o600
SKIP_REASONS = ("not a trial", "no row", "timeframe not loaded", "no twin books", "no series")
QUANTILE_POINTS = (0.1, 0.25, 0.5, 0.75, 0.9)
QUANTILE_KEYS = ("q10", "q25", "median", "q75", "q90")
# A list of fewer values than this has no summary (None): with numpy's linear method the five points give back every
# value of a list of up to five cells.
SUMMARY_FLOOR = 11
# The readers that have book cells with twin books, each with the study module whose `expected_books` names the books
# of a line, the declaration module that holds the lines and the function of that module that gives a line its record
# id: the three things the scan's own reader uses (`scan_x1`, `scan_xs2`, `scan_c1m`).
STUDY_MODULES = {
    scan.X1_READER: ("sandbox.studies.x1_cross_section", "sandbox.x1_declaration", "sandbox.book", "cell_id"),
    scan.XS2_READER: (
        "sandbox.studies.xs2_flow_activity",
        "sandbox.xs2_declaration",
        "sandbox.xs2_declaration",
        "line_id",
    ),
    scan.C1M_READER: (
        "sandbox.studies.c1m_carry_positioning",
        "sandbox.c1m_declaration",
        "sandbox.c1m_declaration",
        "line_id",
    ),
}
NOTES = (
    "Description of a closed run. It scores no cell again as a verdict, charges no trial, names no cell and cannot "
    "revive or nominate one.",
    "A twin's cost here is its stored traded notional times the cost of a side of the day before the fill, the rate "
    "the cell's own book paid. The run's own rebuild checks a twin's weights and that its cost column is zero. "
    "A twin's stored traded notional is checked by the bound and by the exact count under checks, the exact count "
    "on every coin-day except the day of a missing-bar exit that is not on the last day of the panel.",
    "Both pay: the tested series plus the mean twin cost. Neither pays: the tested series plus the cell's cost.",
    "A summary over fewer than 11 cells is not written (None). A point whose position p(n - 1) is a whole number "
    "(for 11 values q10, the median and q90) is still one unnamed cell's figure, and no cell is named.",
)
NOTE_LINE_COUNTS = (
    "The counts at the line are the deflated Sharpe arithmetic on a changed series at the stored trial count. A cell "
    "is counted only when the mean of its stored net, after its own costs, is above zero, in every view. They decide "
    "nothing: the closed verdicts stand."
)


# 1. The run


def load_run(out_root: Path, study: str, run_id: str) -> tuple[Any, Path, Any, list[Any], dict[str, Mapping[str, Any]]]:
    """The market, the run folder, the series reader, the cells and the judged rows of one complete run.

    It does what the first half of the scan's run evaluation does, call for call and in the same order, with the same
    refusals, after the two checks the scan makes on the run it picks. It judges no cell.
    """
    spec = scan.STUDIES.get(study)
    if spec is None:
        raise scan.ScanError("the study is not registered in the scan")
    if not spec.reader:
        raise scan.ScanError("the study has no reader, and this command reads only the studies that have one")
    picked = [run for run in scan.complete_runs(out_root, spec.logged_name) if run.run_id == run_id]
    if len(picked) != 1:
        raise scan.ScanError("the run id is not the id of exactly one complete run of the study")
    run = picked[0]
    if run.planned_configurations != spec.planned_cells or run.planned_ids != spec.charged_ids:
        raise scan.ScanError("the run did not plan the charged records of the registry, so the scan would refuse it")

    run_dir = out_root / "runs" / spec.logged_name / run.run_id
    reader = importlib.import_module(spec.reader)
    reader.verify_artifacts(run_dir, run)

    config = spec.config_of(run_dir)
    try:
        hashed = runner.config_hash(config)
    except runner.RunnerError as exc:
        raise scan.ScanError(f"the config of run {run.run_id} is not a valid config ({type(exc).__name__})") from exc
    if hashed != run.config_hash:
        raise scan.ScanError(f"the config printed in the report of run {run.run_id} does not give its configHash")
    try:
        datasets = runner.fingerprint(config["datasets"])
    except runner.RunnerError as exc:
        raise scan.ScanError(f"dataset fingerprint of run {run.run_id} failed ({type(exc).__name__})") from exc
    recorded = [dict(entry) for entry in run.rows[0]["datasets"]]
    if datasets != recorded:
        changed = sorted({d["id"] for d in datasets} ^ {d["id"] for d in recorded}) or [
            d["id"] for d, r in zip(datasets, recorded, strict=True) if d != r
        ]
        raise scan.ScanError(f"the datasets {changed} do not have the fingerprints that run {run.run_id} recorded")

    market = spec.load(config, run.rows[0])
    rows = {str(row["recordId"]): row for row in run.rows}
    series_of = reader.series_reader(run_dir, market, rows)
    if any(cell.record_id not in rows for cell in spec.cells):
        raise scan.ScanError(f"run {run.run_id} has no row for a cell of the registry")
    judged = reader.judged_rows(rows)

    prepared = getattr(market, "prepared", None)
    if prepared is None or any(not hasattr(prepared, name) for name in ("cost50", "R", "panel")):
        raise scan.ScanError(
            "the market of the study holds no prepared panel, so the study has no book cell this command reads"
        )
    return market, run_dir, series_of, list(spec.cells), judged


# 2. The stored rows


class Stored:
    """The stored rows of one run: `daily.parquet` by cell, `weights.parquet` by cell and book, one row group each."""

    def __init__(self, run_dir: Path) -> None:
        self._daily_file = self._open(run_dir, DAILY_FILE)
        self._weights_file = self._open(run_dir, WEIGHTS_FILE)
        self._daily_groups = self._index(self._daily_file, ("cell",), DAILY_FILE)
        self._weight_groups = self._index(self._weights_file, ("cell", "book"), WEIGHTS_FILE)
        self._books: dict[str, list[str]] = {}
        for cell, name in self._weight_groups:
            self._books.setdefault(cell, []).append(name)

    @staticmethod
    def _open(run_dir: Path, name: str) -> pq.ParquetFile:
        path = run_dir / name
        if not path.is_file():
            raise scan.ScanError(f"the run holds no {name}")
        return pq.ParquetFile(path)

    @staticmethod
    def _index(file: pq.ParquetFile, names: Sequence[str], label: str) -> dict[tuple[str, ...], int]:
        """Key of each row group to its index, from the column statistics of the group."""
        meta = file.metadata
        columns = [file.schema_arrow.get_field_index(name) for name in names]
        out: dict[tuple[str, ...], int] = {}
        for group in range(meta.num_row_groups):
            key: list[str] = []
            for column in columns:
                stats = meta.row_group(group).column(column).statistics
                if stats is None or not stats.has_min_max or stats.min != stats.max:
                    raise scan.ScanError(f"a row group of {label} does not hold exactly one value of each key column")
                key.append(stats.min)
            if tuple(key) in out:
                raise scan.ScanError(f"{label} holds more than one row group for a key")
            out[tuple(key)] = group
        return out

    def twin_names(self, record_id: str) -> tuple[str, ...]:
        """The twin books of a line, sorted by the whole number after the prefix."""
        lags: list[tuple[int, str]] = []
        for name in self._books.get(record_id, ()):
            if not name.startswith(TWIN_PREFIX):
                continue
            suffix = name[len(TWIN_PREFIX) :]
            if not (suffix.isascii() and suffix.isdigit()):
                raise scan.ScanError("a twin book of the run has no whole-number lag")
            lags.append((int(suffix), name))
        return tuple(name for _, name in sorted(lags))

    def daily(self, record_id: str) -> dict[str, np.ndarray]:
        group = self._daily_groups.get((record_id,))
        if group is None:
            raise scan.ScanError("daily.parquet holds no row of a cell that has twin books")
        table = self._daily_file.read_row_group(group, columns=["day", "cost", "net", "testedNet"])
        out = {"day": np.asarray(table.column("day").to_numpy(), dtype=np.int64)}
        for name in ("cost", "net", "testedNet"):
            out[name] = np.asarray(table.column(name).to_numpy(), dtype=np.float64)
        return out

    def book(self, record_id: str, name: str) -> dict[str, np.ndarray]:
        group = self._weight_groups.get((record_id, name))
        if group is None:
            raise scan.ScanError("weights.parquet holds no own book of a cell that has twin books")
        table = self._weights_file.read_row_group(group, columns=["day", "symbol", "weight", "traded", "cost"])
        out: dict[str, np.ndarray] = {
            "day": np.asarray(table.column("day").to_numpy(), dtype=np.int64),
            "symbol": np.asarray(table.column("symbol").to_numpy(zero_copy_only=False), dtype=object),
        }
        for column in ("weight", "traded", "cost"):
            out[column] = np.asarray(table.column(column).to_numpy(), dtype=np.float64)
        return out


# 3. Pure arithmetic


def dense(
    panel_days: np.ndarray, symbols: Sequence[str], columns: Mapping[str, np.ndarray], names: Sequence[str]
) -> dict[str, np.ndarray]:
    """Stored rows (columns `day`, `symbol` and `names`) as arrays of the panel's shape (days, coins), else zero."""
    t_len, n_coins = len(panel_days), len(symbols)
    out = {name: np.zeros((t_len, n_coins), dtype=np.float64) for name in names}
    days = np.asarray(columns["day"], dtype=np.int64)
    if len(days) == 0:
        return out
    offset = days - int(panel_days[0])
    if bool(np.any(offset % DAY_MS != 0)) or bool(np.any(offset < 0)) or bool(np.any(offset >= t_len * DAY_MS)):
        raise scan.ScanError("a stored row names a day outside the panel")
    coin = np.asarray(pd.Index(list(symbols)).get_indexer(columns["symbol"]), dtype=np.int64)
    if bool(np.any(coin < 0)):
        raise scan.ScanError("a stored row names a coin outside the panel")
    day = offset // DAY_MS
    flat = day * n_coins + coin
    if len(np.unique(flat)) != len(flat):
        raise scan.ScanError("a coin and day appear twice in a stored book")
    for name in names:
        out[name][day, coin] = np.asarray(columns[name], dtype=np.float64)
    return out


def cost_had_it_paid(traded: np.ndarray, cost_of_side: np.ndarray) -> np.ndarray:
    """The cost per day of a delay-0 book from its traded notional, shape (days,).

    Day 0 pays nothing. Day d pays the sum over the coins with a notional traded of `traded[d, j]` times the cost of a
    side of day d - 1, the rule of the study's cost matrix for a delay of 0.
    """
    out = np.zeros(traded.shape[0], dtype=np.float64)
    if traded.shape[0] < 2:
        return out
    moved = traded[1:] != 0.0
    products = np.zeros(moved.shape, dtype=np.float64)
    products[moved] = traded[1:][moved] * cost_of_side[:-1][moved]
    if not bool(np.all(np.isfinite(products[moved]))):
        raise scan.ScanError("the cost of a side is not finite where a book traded")
    out[1:] = products.sum(axis=1)
    return out


def below_bound(weight: np.ndarray, traded: np.ndarray, growth: np.ndarray) -> int:
    """The number of (day, coin) pairs from day 1 on whose weight moves by more than a trade can explain.

    A book's weight changes only by the growth of the day, by a trade at the open (booked on that day) and by a
    missing-bar exit (booked on the day of the coin's last bar, the day before the weight is gone). `growth` is `1 + R`
    with every non-finite `R` replaced by 0.
    """
    change = np.abs(weight[1:] - weight[:-1] * growth[:-1])
    bound = traded[1:] + traded[:-1] + TOLERANCE
    return int(np.count_nonzero(change > bound))


def exact_mismatch(
    weight: np.ndarray, traded: np.ndarray, growth: np.ndarray, last_bar: np.ndarray, *, ends_panel: bool
) -> int:
    """The number of (day, coin) pairs from day 1 on whose traded notional is not what the book's rules give.

    In `book.run_book` only one tranche rebuilds on a fill day and every other tranche moves by the growth of the day
    before, so the traded notional is exactly the weight change that the growth does not explain. `last_bar[d, j]`
    marks the day whose booking holds the missing-bar exit of coin j: that exit is traded on day d and the weight is
    gone from day d + 1. Three cases, by pair (d, j):

    - `last_bar[d - 1, j]`: the coin has no bar on day d and nothing is booked for it, so the pair is a mismatch when
      |traded[d, j]| is more than TOLERANCE.
    - else `last_bar[d, j]` and day d is not the last row of the panel: the exit is booked on day d, and the pair is
      left out.
    - else: a mismatch when traded[d, j] differs from |weight[d, j] - weight[d - 1, j] * growth[d - 1, j]| by more
      than TOLERANCE. On the last row of the panel no exit is booked, so this holds there too.

    `ends_panel` is True when the slice runs to the last row of the full panel (it always does in `cell_terms`). When
    it is False the last row of the slice is not the last row of the panel and its exit is left out.
    """
    flagged = np.asarray(last_bar, dtype=bool)
    after_exit = flagged[:-1]
    exit_day = flagged[1:].copy()
    if ends_panel and exit_day.shape[0] > 0:
        exit_day[-1] = False
    change = np.abs(weight[1:] - weight[:-1] * growth[:-1])
    differs_from_zero = np.abs(traded[1:]) > TOLERANCE
    differs_from_change = np.abs(traded[1:] - change) > TOLERANCE
    counted = np.where(after_exit, differs_from_zero, np.where(exit_day, False, differs_from_change))
    return int(np.count_nonzero(counted))


def quantiles(values: Sequence[float]) -> dict[str, float] | None:
    """The five points of `QUANTILE_POINTS` (the 10th, 25th, 50th, 75th and 90th percentile) of the values, as plain
    floats. An empty list gives None. The summary of a list under `SUMMARY_FLOOR` values is None (see `summarise`),
    because with fewer than 11 values a point from q10 to q90 can equal one cell's figure exactly. At 11 values or
    more, a point whose position p(n - 1) is a whole number (for 11 values q10, the median and q90, for 21 all five)
    is still one unnamed cell's figure."""
    if len(values) == 0:
        return None
    points = np.quantile(np.asarray(values, dtype=np.float64), QUANTILE_POINTS)
    return {key: float(point) for key, point in zip(QUANTILE_KEYS, points, strict=True)}


@dataclass(frozen=True)
class CellTerms:
    days: int
    positive_net: bool
    own_cost: np.ndarray
    twin_cost: np.ndarray
    own_cost_diff: float
    own_traded: float
    twin_traded: float
    own_below_bound: int
    twin_below_bound: int
    own_exact_mismatch: int
    twin_exact_mismatch: int
    twins: int
    sharpe_stored: float
    sharpe_both: float
    sharpe_neither: float
    tested: np.ndarray


def cell_terms(
    series_days: np.ndarray,
    panel_days: np.ndarray,
    symbols: Sequence[str],
    cost_of_side: np.ndarray,
    growth: np.ndarray,
    last_bar: np.ndarray,
    daily: Mapping[str, np.ndarray],
    own: Mapping[str, np.ndarray],
    twins: Sequence[Mapping[str, np.ndarray]],
) -> CellTerms:
    """The own cost and the twin cost of one delay-0 cell, with the checks that the stored rows hold together."""
    if not np.array_equal(np.asarray(daily["day"]), np.asarray(series_days)):
        raise scan.ScanError("daily.parquet and the scan's series of a cell hold other days")
    if len(series_days) == 0:
        raise scan.ScanError("a cell with twin books has no day in its series")
    index = (np.asarray(series_days, dtype=np.int64) - int(panel_days[0])) // DAY_MS
    first = int(index[0])

    if len(twins) == 0:
        raise scan.ScanError("a cell with twin books has none")
    for twin in twins:
        if bool(np.any(np.asarray(twin["cost"]) != 0.0)):
            raise scan.ScanError("the cost column of a twin book is not zero")

    o = dense(panel_days, symbols, own, ("weight", "traded"))
    own_by_day = cost_had_it_paid(o["traded"], cost_of_side)[index]
    own_cost = np.asarray(daily["cost"], dtype=np.float64)
    own_cost_diff = float(np.max(np.abs(own_by_day - own_cost)))

    low = max(first - 1, 0)
    own_below = below_bound(o["weight"][low:], o["traded"][low:], growth[low:])
    # The slice always runs to the last row of the panel, where no exit is booked.
    own_exact = exact_mismatch(o["weight"][low:], o["traded"][low:], growth[low:], last_bar[low:], ends_panel=True)
    twin_costs: list[np.ndarray] = []
    twin_traded: list[float] = []
    twin_below = 0
    twin_exact = 0
    for twin in twins:
        t = dense(panel_days, symbols, twin, ("weight", "traded"))
        twin_costs.append(cost_had_it_paid(t["traded"], cost_of_side)[index])
        twin_traded.append(float(np.mean(t["traded"][index].sum(axis=1))))
        twin_below += below_bound(t["weight"][low:], t["traded"][low:], growth[low:])
        twin_exact += exact_mismatch(
            t["weight"][low:], t["traded"][low:], growth[low:], last_bar[low:], ends_panel=True
        )
    twin_cost = np.mean(np.vstack(twin_costs), axis=0)

    tested = np.asarray(daily["testedNet"], dtype=np.float64)
    return CellTerms(
        days=len(series_days),
        positive_net=bool(np.mean(np.asarray(daily["net"], dtype=np.float64)) > 0),
        own_cost=own_cost,
        twin_cost=twin_cost,
        own_cost_diff=own_cost_diff,
        own_traded=float(np.mean(o["traded"][index].sum(axis=1))),
        twin_traded=float(np.mean(twin_traded)),
        own_below_bound=own_below,
        twin_below_bound=twin_below,
        own_exact_mismatch=own_exact,
        twin_exact_mismatch=twin_exact,
        twins=len(twins),
        sharpe_stored=r4_stats.per_period_sharpe(tested),
        sharpe_both=r4_stats.per_period_sharpe(tested + twin_cost),
        sharpe_neither=r4_stats.per_period_sharpe(tested + own_cost),
        tested=tested,
    )


# 4. The loop


def expected_twin_names(study: str) -> Callable[[str], tuple[str, ...]]:
    """A function from the record id of a line to the twin books that its study expects, sorted by lag.

    It calls `expected_books` of the study module that goes with the reader of the registered study, on the line that
    the declaration of the study gives the record id: the function and the lines the scan's own reader uses.
    """
    spec = scan.STUDIES.get(study)
    entry = STUDY_MODULES.get(spec.reader) if spec is not None and spec.reader else None
    if entry is None:
        raise scan.ScanError("the study has no list of expected books, and this command reads only the studies that do")
    study_module, declaration_module, id_module, id_name = entry
    expected_books = importlib.import_module(study_module).expected_books
    id_of = getattr(importlib.import_module(id_module), id_name)
    lines = {id_of(line): line for line in importlib.import_module(declaration_module).trial_lines()}

    def twins_of(record_id: str) -> tuple[str, ...]:
        line = lines.get(record_id)
        if line is None:
            raise scan.ScanError("a cell with twin books is not a line of its study")
        names = [name for name in expected_books(line) if name.startswith(TWIN_PREFIX)]
        return tuple(sorted(names, key=lambda name: int(name[len(TWIN_PREFIX) :])))

    return twins_of


def collect(
    market: Any,
    run_dir: Path,
    series_of: Any,
    cells: Sequence[Any],
    judged: Mapping[str, Mapping[str, Any]],
    study: str,
) -> tuple[dict[str, CellTerms], dict[str, int]]:
    """The terms of every delay-0 cell that has twin books, by record id, and the counts of the skipped cells."""
    prepared = market.prepared
    panel = prepared.panel
    growth = 1.0 + np.where(np.isfinite(prepared.R), prepared.R, 0.0)
    stored = Stored(run_dir)
    twins_expected = expected_twin_names(study)
    terms: dict[str, CellTerms] = {}
    skipped = dict.fromkeys(SKIP_REASONS, 0)
    for cell in cells:
        row = judged.get(cell.record_id)
        if row is None:
            skipped["no row"] += 1
            continue
        if row.get("kind") != "trial":
            skipped["not a trial"] += 1
            continue
        if cell.timeframe not in market.bars:
            skipped["timeframe not loaded"] += 1
            continue
        names = stored.twin_names(cell.record_id)
        if not names:
            skipped["no twin books"] += 1
            continue
        # The study treats a missing twin group as an empty book, which cannot occur for a twin of a cell whose own book
        # is not empty, because a twin is invested exactly when the cell is (`book.twin_books`).
        if names != twins_expected(cell.record_id):
            raise scan.ScanError("the twin books of a cell are not the ones its study expects")
        series = series_of(cell.record_id, cell.timeframe)
        if not series.has_series:
            skipped["no series"] += 1
            continue
        daily = stored.daily(cell.record_id)
        if not np.array_equal(np.asarray(series.drift_free, dtype=np.float64), daily["testedNet"]):
            raise scan.ScanError("the scan's tested series of a cell is not the stored column")
        terms[cell.record_id] = cell_terms(
            np.asarray(series.days, dtype=np.int64),
            panel.days,
            panel.symbols,
            prepared.cost50,
            growth,
            prepared.last_bar,
            daily,
            stored.book(cell.record_id, BOOK_CELL),
            [stored.book(cell.record_id, name) for name in names],
        )
    return terms, skipped


# 5. The scan record and the report


def stored_figures(scan_json: Path) -> dict[str, dict[str, float]]:
    """Record id to the three figures of item 2 that the scan record holds, for the entries that hold all three."""
    try:
        payload = json.loads(scan_json.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise scan.ScanError(f"the scan record cannot be read as JSON ({type(exc).__name__})") from exc
    entries = payload.get("cells") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return {}
    out: dict[str, dict[str, float]] = {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("recordId"), str):
            continue
        items = entry.get("items")
        item = items.get("2") if isinstance(items, dict) else None
        figure = item.get("figure") if isinstance(item, dict) else None
        if not isinstance(figure, dict):
            continue
        values = [figure.get(key) for key in ("observedSharpe", "probability", "numTrials")]
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in values):
            out[entry["recordId"]] = {
                "observedSharpe": float(values[0]),
                "probability": float(values[1]),
                "numTrials": float(values[2]),
            }
    return out


def summarise(group: Sequence[CellTerms]) -> dict[str, Any]:
    """The distribution over the cells of a group of the terms of the report, as the points of `QUANTILE_POINTS`.

    An entry whose list of values is shorter than `SUMMARY_FLOOR` is None, whatever the number of cells of the group:
    `cells` is written for every group."""
    own = [float(np.mean(one.own_cost)) for one in group]
    twin = [float(np.mean(one.twin_cost)) for one in group]
    entries: dict[str, list[float]] = {
        "ownCostADayBp": [value * 1e4 for value in own],
        "twinCostADayBp": [value * 1e4 for value in twin],
        "twinOverOwnCost": [t / o for o, t in zip(own, twin, strict=True) if o > 0],
        "twinOverOwnTraded": [one.twin_traded / one.own_traded for one in group if one.own_traded > 0],
        "sharpeStoredAnnual": [one.sharpe_stored * ANNUAL for one in group],
        "sharpeBothPayAnnual": [one.sharpe_both * ANNUAL for one in group],
        "sharpeNeitherPaysAnnual": [one.sharpe_neither * ANNUAL for one in group],
        "shiftBothPayAnnual": [(one.sharpe_both - one.sharpe_stored) * ANNUAL for one in group],
        "shiftNeitherPaysAnnual": [(one.sharpe_neither - one.sharpe_stored) * ANNUAL for one in group],
    }
    return {
        "cells": len(group),
        **{key: quantiles(values) if len(values) >= SUMMARY_FLOOR else None for key, values in entries.items()},
    }


# 6. The counts at the line


def _probability(series: np.ndarray, trials: int) -> float:
    """The deflated Sharpe probability of a daily series at `trials` trials, NaN when it cannot be formed."""
    if len(series) < 2:
        return math.nan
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
    return float(probability)


def line_counts(terms: Mapping[str, CellTerms], figures: Mapping[str, Mapping[str, float]]) -> dict[str, Any]:
    """Counts of the cells with a positive net that reach the line under the stored series and the two changed ones.

    A cell has a positive net when the mean of its stored `net`, after its own costs, is above zero. That holds in all
    three views, because item 6 of the signed rule needs a positive mean after costs: a cell that loses after its own
    costs is no candidate in any view. A cell with no entry in `figures` is counted apart.
    """
    reached = {"stored": 0, "bothPay": 0, "neitherPays": 0}
    read = 0
    without = 0
    worst: float | None = None
    for record_id, one in terms.items():
        figure = figures.get(record_id)
        if figure is None:
            without += 1
            continue
        read += 1
        trials = int(figure["numTrials"])
        views = {
            "stored": one.tested,
            "bothPay": one.tested + one.twin_cost,
            "neitherPays": one.tested + one.own_cost,
        }
        for key, series in views.items():
            probability = _probability(series, trials)
            if key == "stored":
                if math.isnan(probability):
                    raise scan.ScanError("the deflated Sharpe arithmetic gives no probability for a stored figure")
                gap = abs(probability - figure["probability"])
                worst = gap if worst is None else max(worst, gap)
            if one.positive_net and not math.isnan(probability) and probability >= LINE:
                reached[key] += 1
    return {
        "line": LINE,
        "cellsRead": read,
        "cellsWithoutStoredFigure": without,
        "probabilityMaxAbsDiff": worst,
        **reached,
    }


# `build_report` has a parameter of the same name as the function above.
_count_lines = line_counts


def build_report(
    study: str,
    run_id: str,
    terms: Mapping[str, CellTerms],
    skipped: Mapping[str, int],
    figures: Mapping[str, Mapping[str, float]],
    line_counts: bool,
) -> dict[str, Any]:
    """The report of one run, with the keys in the order of the brief. `line_counts` adds the counts at the line."""
    cells = list(terms.values())
    in_record = [record_id for record_id in terms if record_id in figures]
    gaps = [abs(terms[record_id].sharpe_stored - figures[record_id]["observedSharpe"]) for record_id in in_record]
    report: dict[str, Any] = {
        "mark": MARK,
        "what": WHAT,
        "study": study,
        "runId": run_id,
        "skippedCells": {reason: int(skipped[reason]) for reason in SKIP_REASONS},
        "cells": len(cells),
        "twinBooks": sum(one.twins for one in cells),
        "checks": {
            "ownCostMaxAbsDiff": max((one.own_cost_diff for one in cells), default=0.0),
            "ownTradedBelowBound": sum(one.own_below_bound for one in cells),
            "twinTradedBelowBound": sum(one.twin_below_bound for one in cells),
            "ownTradedExactMismatch": sum(one.own_exact_mismatch for one in cells),
            "twinTradedExactMismatch": sum(one.twin_exact_mismatch for one in cells),
            "cellsInScanRecord": len(in_record),
            "observedSharpeMaxAbsDiff": max(gaps) if gaps else None,
        },
        "all": summarise(cells),
        "positiveNet": summarise([one for one in cells if one.positive_net]),
    }
    notes = list(NOTES)
    if line_counts:
        report["lineCounts"] = _count_lines(terms, figures)
        notes.append(NOTE_LINE_COUNTS)
    report["notes"] = notes
    return report


def write_report(report: Path, payload: Mapping[str, Any]) -> None:
    """Writes the report with mode 600 through a temporary file in its folder and a rename."""
    text = json.dumps(payload, indent=2, allow_nan=False) + "\n"
    if report.exists() or report.is_symlink():
        raise scan.ScanError("the report file exists already")
    handle, name = tempfile.mkstemp(dir=report.parent, prefix=".c2_twin_cost_", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.chmod(name, REPORT_MODE)
        os.replace(name, report)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.checks.c2_twin_cost")
    parser.add_argument("--out-root", required=True, metavar="PATH")
    parser.add_argument("--scan-json", required=True, metavar="PATH")
    parser.add_argument("--report", required=True, metavar="PATH")
    parser.add_argument("--line-counts", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    out_root, report, scan_json = Path(args.out_root), Path(args.report), Path(args.scan_json)
    try:
        study, run_id = read_scan_record(scan_json)
        check_report_path(out_root, report)
        market, run_dir, series_of, cells, judged = load_run(out_root, study, run_id)
        terms, skipped = collect(market, run_dir, series_of, cells, judged, study)
        figures = stored_figures(scan_json)
        payload = build_report(study, run_id, terms, skipped, figures, args.line_counts)
        write_report(report, payload)
    except scan.ScanError as exc:
        print(f"twin cost refused: {' '.join(str(exc).split())}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"twin cost failed: {type(exc).__name__}", file=sys.stderr)
        return 2
    print(args.report)
    print("twin cost written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
