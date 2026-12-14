"""A second build of the daily series of the book studies and the size of the missing-bar sale (build brief 48).

SANDBOX, exploration, no claim. The command scores no configuration, charges no trial, draws no random number, names no
candidate and cannot revive, re-score or nominate a cell. No later code may read its report.

    python -m sandbox.checks.book_series_rebuild --out-root PATH --scan-json PATH --report PATH

For a closed run of a book study (X1, XS2 or C1m) the command rebuilds, for every book line, the daily series that the
scan reads (gross, cost, funding, net, and the tested columns of a line with twin books) from the stored weight of each
day alone, with the arithmetic of `book_series_core`, and prints how far the second build lies from the stored columns.
It also measures how much weight the books held on the days of a missing-bar sale: a held coin that is sold at the
close of day d because day d + 1 has no bar.

`--scan-json` is the stored scan record of the module: the command reads only its keys `study` and `runId`.
`--out-root` is the sandbox output root that holds `runs/<logged name>/<run id>`. `--report` is the JSON file to write:
the command refuses a path inside `--out-root` and an existing file, and writes the file with mode 600 through a
temporary file in the same folder and a rename.

Value discipline. No figure goes to the terminal: on success the command prints the path of the report and the line
"book rebuild written". A refusal prints one line "book rebuild refused: <reason>" to stderr and exits 2. Any other
error prints "book rebuild failed: <type of the error>" with no message and no traceback, and exits 2. A difference
between the two builds is a finding in the report, not an error: the exit code is 0.

Ruling 1 of the brief: the report holds differences, exposures and counts only. It holds no mean, no Sharpe figure and
no return of any line, of either build.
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
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq

from r4 import stats as r4_stats
from sandbox import EXPLORE_END_MS, scan
from sandbox.checks import book_series_core as core
from sandbox.checks import c2_twin_cost as c2
from sandbox.checks.a3_implied_count import check_report_path, read_scan_record
from sandbox.series import as_ms

MARK = "SANDBOX, exploration, no claim"
WHAT = (
    "book studies' daily series, a second build beside the stored one, and the size of the missing-bar sale: "
    "differences, exposures and counts only"
)
DAY_MS = core.DAY_MS
DAILY_FILE = c2.DAILY_FILE
WEIGHTS_FILE = c2.WEIGHTS_FILE
FUNDING_FILE = "funding.parquet"
BOOK_CELL = c2.BOOK_CELL
TWIN_PREFIX = c2.TWIN_PREFIX
THRESHOLD = 1e-9
ANNUAL = math.sqrt(365)
REPORT_MODE = 0o600
SKIP_REASONS = ("no row", "not a trial", "timeframe not loaded", "no series", "not a book line")
# CHOICE: the brief names a line that is not a book line by "the declaration of the study has no line of that id". The
# declaration of C1m also holds its single-coin lines, which have a record id and a series but no book of the shape of
# this command (the brief lists them as outside it), so a line of that class is counted under "not a book line" too.
NOT_BOOK_LINES = ("C1mSingleCell",)
DIFF_KEYS = (
    "maxAbsDiffGross",
    "maxAbsDiffCost",
    "maxAbsDiffFunding",
    "maxAbsDiffNet",
    "maxAbsDiffTestedGross",
    "maxAbsDiffTestedNet",
    "maxAbsDiffCoinFunding",
)
COUNT_KEYS = core.COUNT_KEYS
NOTE_WHAT = (
    "This command rebuilds, by a second and separately written route, the daily series that the scan reads for every "
    "book line of a closed run (the net series and the tested series), prints how far the second build lies from the "
    "stored one, and measures how much weight the books held on the days of a missing-bar sale. It scores no "
    "configuration, names no candidate, prints no Sharpe figure of a line and no p-value, states no count of trials "
    "and counts nothing toward N. It prints differences, exposures and counts only."
)
NOTE_INDEPENDENT = (
    "The arithmetic of the second build was written from a brief by an implementer who did not open the engine. It "
    "takes a different route from the engine: it knows no tranche, no signal and no target, and starts from the stored "
    "weight of each day alone."
)
NOTE_SAME = (
    "The second build is not independent in six ways. (1) It reads the same stored weights, so the path from a signal "
    "to a weight (candidates, targets, tranches, the fill day) is not rebuilt here. (2) On the coin-days of a "
    "missing-bar sale it takes the sold notional from the stored traded column, because the net weight of a book does "
    "not determine it when tranches hold a coin with opposite signs. (3) The panel, the cost of a side and the "
    "funding rows come from the study's own loaders. (4) The run's own check already rebuilt each series from the "
    "same stored books through the engine's series builder. (5) The first day of a series is taken from the stored "
    "rows. (6) The lead who wrote the brief has read the engine."
)
NOTE_WEIGHTS = (
    "A second build from the stored weights can see a series built wrongly from right weights: the profit, the cost, "
    "the funding, the twins and the tested series. It cannot see wrong weights. The path from a signal to a weight is "
    "covered elsewhere, by the replay of the first and last declared cell of each signal in brief 35 and by the "
    "defect hunt before a new module scans, and not by this command."
)
NOTE_OUTSIDE = (
    "The cells of M1 and the single-coin cells of C1m are outside this command and in no rebuild brief. Their series "
    "are an open identity check, owed before a later module only if it reuses the code that built them."
)
NOTE_SALE = (
    "finalExposureADay is the change of the mean of the series per day if every finally sold position had moved by "
    "100 percent after its last close, and finalSharpePerUnitMoveAnnual is that change over the sample standard "
    "deviation of the stored series, scaled to a year. It is an exposure and not a measured loss, because no price "
    "after a final sale exists before 2025 and none is read. insideSharpeShiftAnnual is the change of the annual "
    "Sharpe figure of the stored series if every position held across a hole inside a coin's life had been carried "
    "through the hole and sold at the first open after it. It holds to first order only: no funding is charged in "
    "the hole, and the exit cost is moved and not removed. The count exitAboveHeld is a case of the engine and not an "
    "error: on such a day two tranches held the coin with opposite signs, so more notional left the book than its net "
    "weight shows. The two keys finalExposureADay and finalSharpePerUnitMoveAnnual of a row together give the "
    "day-to-day spread of that line's stored series, which is not a figure of its return."
)
NOTE_LIMIT = (
    "This is a check of closed runs. Whatever it shows cannot revive, re-score or nominate a cell, and no later code "
    "may read its report. A difference it finds comes to the research lead and then to the coordinator, never to a "
    "scan."
)
NOTES = (NOTE_WHAT, NOTE_INDEPENDENT, NOTE_SAME, NOTE_WEIGHTS, NOTE_OUTSIDE, NOTE_SALE, NOTE_LIMIT)


# 1. The panel and its funding


@dataclass(frozen=True)
class Inputs:
    """What the second build reads from the study's own loaders, as arrays on the grid (days, coins)."""

    days: np.ndarray
    symbols: tuple[str, ...]
    open_: np.ndarray
    close: np.ndarray
    cost: np.ndarray
    open_rate: np.ndarray
    day_rate: np.ndarray
    panel: core.PanelTerms


def make_inputs(
    days: Any, symbols: Sequence[str], open_: Any, close: Any, cost: Any, funding: Mapping[str, Any]
) -> Inputs:
    """The panel terms and the funding columns of a panel. A coin without a funding frame has no funding row."""
    day_ms = np.asarray(days, dtype=np.int64)
    names = tuple(str(symbol) for symbol in symbols)
    opens = np.asarray(open_, dtype=np.float64)
    closes = np.asarray(close, dtype=np.float64)
    costs = np.asarray(cost, dtype=np.float64)
    # CHOICE: the core reads day d as the bar that opens at day0 + d * DAY_MS, so a panel whose days are not one bar a
    # day in a row is refused here. The brief does not list this refusal.
    if day_ms.ndim != 1 or len(day_ms) < 2 or bool(np.any(np.diff(day_ms) != DAY_MS)):
        raise scan.ScanError("the days of the panel are not one bar a day without a hole")
    shape = (len(day_ms), len(names))
    if opens.shape != shape or closes.shape != shape or costs.shape != shape:
        raise scan.ScanError("the panel, its closes and the cost of a side do not have one shape")
    open_rate = np.zeros(shape, dtype=np.float64)
    day_rate = np.zeros(shape, dtype=np.float64)
    for column, symbol in enumerate(names):
        frame = funding.get(symbol)
        if frame is None or len(frame) == 0:
            continue
        times = as_ms(frame["time"].to_numpy(), "funding time")
        rates = np.asarray(frame["rate"].to_numpy(), dtype=np.float64)
        open_rate[:, column], day_rate[:, column] = core.funding_rates(int(day_ms[0]), len(day_ms), times, rates)
    return Inputs(
        days=day_ms,
        symbols=names,
        open_=opens,
        close=closes,
        cost=costs,
        open_rate=open_rate,
        day_rate=day_rate,
        panel=core.panel_terms(opens, closes),
    )


def utc_date(ms: int) -> str:
    """A day start in milliseconds as `YYYY-MM-DD` in UTC."""
    return datetime.fromtimestamp(int(ms) // 1000, tz=UTC).strftime("%Y-%m-%d")


def check_sealed_span(inputs: Inputs) -> None:
    """Refuses a panel that reaches the sealed span, before any line is read.

    The open time of the last panel day plus one day must be at most the end of the explored history, and the day a
    coin returns after the hole of every inside sale pair must lie inside the panel. So the first open after a hole is
    a bar before 2025-01-01, and a final sale reads no later price.
    """
    if int(inputs.days[-1]) + DAY_MS > EXPLORE_END_MS:
        raise scan.ScanError("the panel reaches the sealed span")
    later = inputs.panel.later[inputs.panel.sale & (inputs.panel.later >= 0)]
    if bool(np.any(later >= len(inputs.days))):
        raise scan.ScanError("the panel reaches the sealed span")


def panel_sale(inputs: Inputs) -> dict[str, Any]:
    """The missing-bar sales of the whole panel, counts and dates only. The hole of an inside pair is later - d - 1."""
    terms = inputs.panel
    final = terms.sale & (terms.later < 0)
    inside = terms.sale & (terms.later >= 0)
    sale_day = np.nonzero(inside)[0]
    reopen = terms.later[inside]
    holes = reopen - sale_day - 1
    return {
        "salePairs": int(np.count_nonzero(terms.sale)),
        "final": int(np.count_nonzero(final)),
        "inside": int(np.count_nonzero(inside)),
        "insideHoleDaysMin": int(holes.min()) if holes.size else None,
        "lastPanelDay": utc_date(int(inputs.days[-1])),
        "insideLatestReopenDay": utc_date(int(inputs.days[int(reopen.max())])) if reopen.size else None,
        "daysFromExploreEnd": int(np.count_nonzero(inputs.days >= EXPLORE_END_MS)),
    }


# 2. The stored rows


def _group_index(file: pq.ParquetFile, names: Sequence[str], label: str) -> dict[tuple[str, ...], int]:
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


def _open(run_dir: Path, name: str) -> pq.ParquetFile:
    path = run_dir / name
    if not path.is_file():
        raise scan.ScanError(f"the run holds no {name}")
    return pq.ParquetFile(path)


class StoredRows:
    """The stored rows of a run: `daily.parquet` by cell, `weights.parquet` and `funding.parquet` by cell and book."""

    def __init__(self, run_dir: Path) -> None:
        self._daily_file = _open(run_dir, DAILY_FILE)
        self._weights_file = _open(run_dir, WEIGHTS_FILE)
        self._daily_groups = _group_index(self._daily_file, ("cell",), DAILY_FILE)
        self._weight_groups = _group_index(self._weights_file, ("cell", "book"), WEIGHTS_FILE)
        funding_path = run_dir / FUNDING_FILE
        self._funding_file = pq.ParquetFile(funding_path) if funding_path.is_file() else None
        self._funding_groups = (
            _group_index(self._funding_file, ("cell", "book"), FUNDING_FILE) if self._funding_file else {}
        )
        self._books: dict[str, list[str]] = {}
        for cell, name in self._weight_groups:
            self._books.setdefault(cell, []).append(name)

    def book_names(self, record_id: str) -> tuple[str, ...]:
        """The books stored for a cell, sorted by name."""
        return tuple(sorted(self._books.get(record_id, ())))

    def daily(self, record_id: str, tested: bool) -> dict[str, np.ndarray]:
        """The day, gross, cost, funding and net columns of a cell, and the tested columns when `tested` is true."""
        group = self._daily_groups.get((record_id,))
        if group is None:
            raise scan.ScanError("daily.parquet holds no row of a line that is read")
        names = ["gross", "cost", "funding", "net"] + (["testedGross", "testedNet"] if tested else [])
        table = self._daily_file.read_row_group(group, columns=["day", *names])
        out = {"day": np.asarray(table.column("day").to_numpy(), dtype=np.int64)}
        for name in names:
            values = np.asarray(table.column(name).to_numpy(), dtype=np.float64)
            # CHOICE: a stored column with a value that is not finite is refused here, the brief says nothing of it.
            if not bool(np.all(np.isfinite(values))):
                raise scan.ScanError("daily.parquet holds a value that is not finite")
            out[name] = values
        return out

    def book(self, record_id: str, name: str) -> dict[str, np.ndarray]:
        """The rows (day, symbol, weight, traded) of one book of a cell."""
        group = self._weight_groups.get((record_id, name))
        if group is None:
            raise scan.ScanError("weights.parquet holds no row group of a book that is read")
        table = self._weights_file.read_row_group(group, columns=["day", "symbol", "weight", "traded"])
        out: dict[str, np.ndarray] = {
            "day": np.asarray(table.column("day").to_numpy(), dtype=np.int64),
            "symbol": np.asarray(table.column("symbol").to_numpy(zero_copy_only=False), dtype=object),
        }
        for column in ("weight", "traded"):
            out[column] = np.asarray(table.column(column).to_numpy(), dtype=np.float64)
        return out

    def funding_book(self, record_id: str, name: str) -> dict[str, np.ndarray] | None:
        """The rows (day, symbol, funding) of one book, None when the run holds no such file or no such group."""
        if self._funding_file is None:
            return None
        group = self._funding_groups.get((record_id, name))
        if group is None:
            return None
        table = self._funding_file.read_row_group(group, columns=["day", "symbol", "funding"])
        return {
            "day": np.asarray(table.column("day").to_numpy(), dtype=np.int64),
            "symbol": np.asarray(table.column("symbol").to_numpy(zero_copy_only=False), dtype=object),
            "funding": np.asarray(table.column("funding").to_numpy(), dtype=np.float64),
        }


# 3. The comparison


def _plain(value: Any) -> float:
    """A plain finite Python float, else a `ValueError`."""
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("a figure of the report is not finite")
    return number


def _gap(stored: np.ndarray, rebuilt: np.ndarray) -> float:
    """The largest absolute difference, day by day, between the second build and a stored column."""
    if stored.shape != rebuilt.shape or stored.ndim != 1 or stored.size == 0:
        raise ValueError("a stored column and its rebuild do not have one shape")
    return _plain(np.max(np.abs(rebuilt - stored)))


def _sharpe_gap(rebuilt: np.ndarray, stored: np.ndarray) -> float:
    return _plain((r4_stats.per_period_sharpe(rebuilt) - r4_stats.per_period_sharpe(stored)) * ANNUAL)


def compare(
    stored: Mapping[str, np.ndarray | None],
    rebuilt: core.LineSeries,
    sale: core.SaleTerms,
    own_funding_stored: np.ndarray | None,
    cell_terms: Sequence[core.BookTerms],
    start: int,
) -> dict[str, Any]:
    """The differences, exposures and counts of one line, with the keys of the brief in its order.

    `stored` holds the columns `gross`, `cost`, `funding` and `net` of the line from its first day, and `testedGross`
    and `testedNet` for a line with twin books (None otherwise). `own_funding_stored` is the stored per-coin funding of
    the own book laid on the grid (days, coins), or None. CHOICE: `cell_terms` is the own book first and then the twin
    books, all of the line (a sequence of `BookTerms`), because the counts are those of the own book plus the twins.
    """
    books = list(cell_terms)
    if not books:
        raise ValueError("a line needs its own book")
    twins = len(books) - 1
    has_tested = twins > 0
    if (rebuilt.tested_net is not None) != has_tested or (rebuilt.tested_gross is not None) != has_tested:
        raise ValueError("the tested series and the twin books disagree")
    days = len(rebuilt.net)

    out: dict[str, Any] = {"days": int(days), "twins": int(twins)}
    out["maxAbsDiffGross"] = _gap(np.asarray(stored["gross"]), rebuilt.gross)
    out["maxAbsDiffCost"] = _gap(np.asarray(stored["cost"]), rebuilt.cost)
    out["maxAbsDiffFunding"] = _gap(np.asarray(stored["funding"]), rebuilt.funding)
    out["maxAbsDiffNet"] = _gap(np.asarray(stored["net"]), rebuilt.net)
    if rebuilt.tested_gross is not None and rebuilt.tested_net is not None:
        stored_tested_gross = np.asarray(stored["testedGross"])
        stored_tested_net = np.asarray(stored["testedNet"])
        out["maxAbsDiffTestedGross"] = _gap(stored_tested_gross, rebuilt.tested_gross)
        out["maxAbsDiffTestedNet"] = _gap(stored_tested_net, rebuilt.tested_net)
        rebuilt_series, stored_series = rebuilt.tested_net, stored_tested_net
    else:
        out["maxAbsDiffTestedGross"] = None
        out["maxAbsDiffTestedNet"] = None
        rebuilt_series, stored_series = rebuilt.net, np.asarray(stored["net"])
    if own_funding_stored is None:
        out["maxAbsDiffCoinFunding"] = None
    else:
        own = books[0].coin_funding[start:]
        grid = np.asarray(own_funding_stored, dtype=np.float64)[start:]
        if own.shape != grid.shape or own.size == 0:
            raise ValueError("the stored funding of the own book does not have the shape of its rebuild")
        out["maxAbsDiffCoinFunding"] = _plain(np.max(np.abs(own - grid)))

    out["meanDiffNet"] = _plain(np.mean(rebuilt.net) - np.mean(np.asarray(stored["net"])))
    out["meanDiffTestedNet"] = _plain(np.mean(rebuilt.tested_net) - np.mean(stored_tested_net)) if has_tested else None
    out["sharpeDiffAnnual"] = _sharpe_gap(rebuilt_series, stored_series)
    for key in COUNT_KEYS:
        out[key] = int(sum(book.counts[key] for book in books))
    out["heldFinal"] = int(sale.held_final)
    out["heldInside"] = int(sale.held_inside)
    final_exposure = _plain(sale.final_abs_tested / days)
    out["finalExposureADay"] = final_exposure
    deviation = float(np.std(stored_series, ddof=1)) if len(stored_series) >= 2 else 0.0
    out["finalSharpePerUnitMoveAnnual"] = None if deviation == 0.0 else _plain(final_exposure / deviation * ANNUAL)
    out["insideMeanShift"] = _plain(np.mean(sale.carry_tested))
    out["insideSharpeShiftAnnual"] = _sharpe_gap(stored_series + sale.carry_tested, stored_series)
    return out


# 4. The lines of a run


def declared_lines(study: str) -> tuple[dict[str, Any], Callable[[Any], Sequence[str]]]:
    """The declared lines of a study by record id, and the function of its module that names the books of a line.

    It finds the study module, the declaration and the id function as `c2_twin_cost.expected_twin_names` does.
    """
    spec = scan.STUDIES.get(study)
    entry = c2.STUDY_MODULES.get(spec.reader) if spec is not None and spec.reader else None
    if entry is None:
        raise scan.ScanError("the study has no list of expected books, and this command reads only the studies that do")
    study_module, declaration_module, id_module, id_name = entry
    expected_books = importlib.import_module(study_module).expected_books
    id_of = getattr(importlib.import_module(id_module), id_name)
    lines = {id_of(line): line for line in importlib.import_module(declaration_module).trial_lines()}
    return lines, expected_books


def _line_ids(cell: Any) -> list[str]:
    """The record id of a cell and then the id of its delay arm when it has one."""
    arm = getattr(cell, "arm_id", "")
    return [cell.record_id, arm] if arm else [cell.record_id]


def _delay_of(line: Any) -> int:
    delay = getattr(line, "delay", None)
    if isinstance(delay, bool) or not isinstance(delay, int) or delay not in (0, 1):
        raise scan.ScanError("the delay of a declared line is not 0 or 1")
    return delay


def rebuild_line(
    inputs: Inputs,
    stored: StoredRows,
    record_id: str,
    line: Any,
    expected_books: Callable[[Any], Sequence[str]],
    series: Any,
) -> dict[str, Any]:
    """The row of one line: the books, the second build, the sale and the comparison with the stored columns.

    `series` is the scan's own series of the line (its days, its net values and its tested values)."""
    expected = tuple(expected_books(line))
    if BOOK_CELL not in expected or tuple(sorted(expected)) != stored.book_names(record_id):
        raise scan.ScanError("the books of a line are not the ones its study expects")
    twin_names = tuple(
        sorted((n for n in expected if n.startswith(TWIN_PREFIX)), key=lambda n: int(n[len(TWIN_PREFIX) :]))
    )
    delay = _delay_of(line)

    daily = stored.daily(record_id, bool(twin_names))
    stored_days = daily["day"]
    count = len(stored_days)
    start = len(inputs.days) - count
    # CHOICE: an empty series, or a series that starts before the day the core can read (`1 + delay`), is refused here
    # with a message of the command and not left to the core, the brief says only that the core refuses a bad start.
    if count == 0 or start < 1 + delay:
        raise scan.ScanError("the series of a line does not leave the days before it that the rebuild reads")
    if not np.array_equal(stored_days, inputs.days[start:]):
        raise scan.ScanError("the days of daily.parquet are not the last days of the panel without a hole")
    if not np.array_equal(stored_days, np.asarray(series.days, dtype=np.int64)):
        raise scan.ScanError("daily.parquet and the scan's series of a line hold other days")
    # The scan reads the net column, and the tested net column for a line with twin books, from the stored rows. The
    # values must be those columns exactly, else this command would compare its rebuild with something the scan never
    # read.
    if not np.array_equal(np.asarray(series.values, dtype=np.float64), daily["net"]):
        raise scan.ScanError("the scan's series of a line is not the stored column")
    if twin_names and not np.array_equal(np.asarray(series.drift_free, dtype=np.float64), daily["testedNet"]):
        raise scan.ScanError("the scan's series of a line is not the stored column")

    def terms_of(name: str) -> core.BookTerms:
        rows = c2.dense(inputs.days, inputs.symbols, stored.book(record_id, name), ("weight", "traded"))
        return core.book_terms(
            rows["weight"],
            rows["traded"],
            inputs.panel,
            inputs.cost,
            inputs.open_rate,
            inputs.day_rate,
            delay,
            start,
        )

    own = terms_of(BOOK_CELL)
    twins = [terms_of(name) for name in twin_names]
    rebuilt = core.line_series(own, twins, start)
    sale = core.sale_terms(own, twins, inputs.panel, inputs.open_, inputs.close, start)
    funding_rows = stored.funding_book(record_id, BOOK_CELL)
    funding_grid = (
        None if funding_rows is None else c2.dense(inputs.days, inputs.symbols, funding_rows, ("funding",))["funding"]
    )
    return compare(daily, rebuilt, sale, funding_grid, [own, *twins], start)


def collect(
    market: Any,
    run_dir: Path,
    series_of: Any,
    cells: Sequence[Any],
    judged: Mapping[str, Mapping[str, Any]],
    study: str,
) -> tuple[list[dict[str, Any]], dict[str, int], dict[str, Any]]:
    """The row of every book line of the run, the counts of the lines skipped by reason and the sale of the panel."""
    prepared = market.prepared
    panel = prepared.panel
    inputs = make_inputs(panel.days, panel.symbols, panel.open, panel.close, prepared.cost50, market.funding)
    check_sealed_span(inputs)
    sale = panel_sale(inputs)
    lines, expected_books = declared_lines(study)
    stored = StoredRows(run_dir)
    rows: list[dict[str, Any]] = []
    skipped = dict.fromkeys(SKIP_REASONS, 0)
    for cell in cells:
        for record_id in _line_ids(cell):
            row = judged.get(record_id)
            if row is None:
                skipped["no row"] += 1
                continue
            if row.get("kind") != "trial":
                skipped["not a trial"] += 1
                continue
            if cell.timeframe not in market.bars:
                skipped["timeframe not loaded"] += 1
                continue
            series = series_of(record_id, cell.timeframe)
            if not series.has_series:
                skipped["no series"] += 1
                continue
            line = lines.get(record_id)
            if line is None or type(line).__name__ in NOT_BOOK_LINES:
                skipped["not a book line"] += 1
                continue
            body = rebuild_line(inputs, stored, record_id, line, expected_books, series)
            rows.append({"line": record_id, "delay": _delay_of(line), **body})
    return rows, skipped, sale


# 5. The report


def summarise(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Over the rows, without naming one.

    CHOICE: the brief lists what the summary holds and not its shape. Each `maxAbsDiff` key has the largest value over
    the rows that hold one and the number of rows above 1e-9, the other entries are one figure each.
    """
    out: dict[str, Any] = {}
    for key in DIFF_KEYS:
        values = [row[key] for row in rows if row[key] is not None]
        out[key] = {
            "largest": max(values) if values else None,
            "rowsAbove": sum(1 for value in values if value > THRESHOLD),
        }
    sharpe = [abs(row["sharpeDiffAnnual"]) for row in rows if row["sharpeDiffAnnual"] is not None]
    out["largestAbsSharpeDiffAnnual"] = max(sharpe) if sharpe else None
    for key in COUNT_KEYS:
        out[key] = int(sum(row[key] for row in rows))
    out["linesWithHeldFinal"] = sum(1 for row in rows if row["heldFinal"] > 0)
    out["linesWithHeldInside"] = sum(1 for row in rows if row["heldInside"] > 0)
    units = [row["finalSharpePerUnitMoveAnnual"] for row in rows if row["finalSharpePerUnitMoveAnnual"] is not None]
    out["largestFinalSharpePerUnitMoveAnnual"] = max(units) if units else None
    shifts = [abs(row["insideSharpeShiftAnnual"]) for row in rows if row["insideSharpeShiftAnnual"] is not None]
    out["largestAbsInsideSharpeShiftAnnual"] = max(shifts) if shifts else None
    return out


def build_report(
    study: str,
    run_id: str,
    rows: Sequence[Mapping[str, Any]],
    skipped: Mapping[str, int],
    panel_sale: Mapping[str, Any],
) -> dict[str, Any]:
    """The report of one run, with the keys in the order of the brief."""
    return {
        "mark": MARK,
        "what": WHAT,
        "study": study,
        "runId": run_id,
        "skippedLines": {reason: int(skipped[reason]) for reason in SKIP_REASONS},
        "lines": len(rows),
        "panelSale": dict(panel_sale),
        "notes": list(NOTES),
        "summary": summarise(rows),
        "rows": [dict(row) for row in rows],
    }


def write_report(report: Path, payload: Mapping[str, Any]) -> None:
    """Writes the report with mode 600 through a temporary file in its folder and a rename."""
    text = json.dumps(payload, indent=2, allow_nan=False) + "\n"
    if report.exists() or report.is_symlink():
        raise scan.ScanError("the report file exists already")
    handle, name = tempfile.mkstemp(dir=report.parent, prefix=".book_series_rebuild_", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.chmod(name, REPORT_MODE)
        os.replace(name, report)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.checks.book_series_rebuild")
    parser.add_argument("--out-root", required=True, metavar="PATH")
    parser.add_argument("--scan-json", required=True, metavar="PATH")
    parser.add_argument("--report", required=True, metavar="PATH")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    out_root, report, scan_json = Path(args.out_root), Path(args.report), Path(args.scan_json)
    try:
        study, run_id = read_scan_record(scan_json)
        check_report_path(out_root, report)
        market, run_dir, series_of, cells, judged = c2.load_run(out_root, study, run_id)
        rows, skipped, sale = collect(market, run_dir, series_of, cells, judged, study)
        write_report(report, build_report(study, run_id, rows, skipped, sale))
    except scan.ScanError as exc:
        print(f"book rebuild refused: {' '.join(str(exc).split())}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"book rebuild failed: {type(exc).__name__}", file=sys.stderr)
        return 2
    print(args.report)
    print("book rebuild written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
