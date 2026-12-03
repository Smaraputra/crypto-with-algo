"""How the scan reads study X1 (build brief 28d). SANDBOX, exploration, no claim.

X1 is a book study (Amendment 2 to the confirmation rule): a cell holds weights on many coins, and its series is the
book's daily net return on capital 1, not a mean over coins of per-coin trades. It writes no `trades.parquet`. It
writes three hashed artifacts (`daily.parquet`, `weights.parquet`, `funding.parquet`), from which this module rebuilds
the series of every cell the scan needs: the cell, its one-day delay arm and the flat baseline.

`sandbox.scan` imports this module on use (the `reader` of the study's registry entry). The module computes the series
of A2.1 and nothing else. It does not change a condition, an exclusion or the order of the scan.

What the builder does for a cell:

- Reloads the panel, the funding frames and the point-in-time ranks with the study's own loader, and checks each line
  against the stored books with the study's own rebuild (`x1_cross_section._rebuild_line`): gross from the stored
  weights and the bars, cost from the traded notional and the cost of a side, funding from the stored charges AND from
  the raw settlements of the pull, the tested series from the twin books. Every figure of `daily.parquet` must be
  reproduced to the study's own tolerance (`x1_cross_section.CONSISTENCY_TOL`), or the scan stops with a one-line
  `ScanError` that names the cell and the column and shows no value.
- Reads the series from `daily.parquet`: `values` is the book's `net`, `drift_free` its `testedNet` (the stale-score
  twin of point 9 of the study brief), both verified by the rebuild for a delay-0 cell.
- Counts held coin-days and the uncovered ones from the gaps of the funding data (Amendment 1, A1.1, through
  `scan.funding_gaps`), with the coin's first and last `um-1d` bar as the reference bars of kinds (b) and (c).
  A delay-0 cell is judged over the union of the (coin, day) pairs of its own book and its twin books, each pair once;
  a delay-1 arm has no twin books stored and is judged over its own book.

The config: X1's report prints none (M1's does), so `config_of` reads `config.json` from the run folder when the
report has no Config section. The scan checks it by the run's `configHash` and the dataset fingerprints, like any
config (see `config_of`).

Memory: the panel, the funding frames and the ranks are loaded once (a few hundred MB on the real panel). Each
artifact is read one row group at a time (one group per cell and book), so a cell costs at most its own book and its
three twins, as stored rows (about 1,800 days times the coins held) and as dense arrays of the panel's shape (about
7 MB each, four per book): a few hundred MB at most, freed when the cell is done. What the scan keeps per record is
three arrays of one value per day. The memory grows with the number of records read (1,680 cells, 1,680 arms and the
baseline) times the days of the panel, about 45 KB each, and not with the size of the artifact files.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from r4 import data as r4_data
from sandbox import book, scan, x1_cells, x1_declaration
from sandbox.bars import DAY_MS
from sandbox.studies import x1_cross_section as x1

SCAN_LABEL = "perp"  # the label of a cell's figure that the scan reads
TIMEFRAME = "1d"
CONFIG_FILE = "config.json"
CONFIG_MARK = "## Config"
CELL_COLUMNS = ("day", "symbol", "weight", "traded", "cost")
FUNDING_COLUMNS = ("day", "symbol", "funding")
EMPTY_FUNDING = pd.DataFrame(
    {"time": np.empty(0, dtype=np.int64), "rate": np.empty(0, dtype=np.float64), "intervalHours": np.empty(0)}
)

__all__ = [
    "BookMarket",
    "BookSeries",
    "config_of",
    "judged_rows",
    "load",
    "series_reader",
    "verify_artifacts",
]


@dataclass(frozen=True)
class BookMarket(scan.Market):
    """The `Market` of an X1 run, with the prepared panel that the rebuild reads.

    `bars` and `costs` hold the one timeframe with no per-coin frames: the scan reads X1's prices through `prepared`.
    `funding` holds the frames of the coins that have a funding file, `hour_span` the first open and the last close
    of each coin's `um-1d` bars (the reference bars of kinds (b) and (c)).
    """

    prepared: x1_cells.Prepared


def config_of(run_dir: Path) -> dict[str, Any]:
    """The config that the run was given: the Config section of its report if it has one, else `config.json`.

    X1's report prints no Config section (M1's does), so a person copies the config file that was given to the runner
    into the run folder as `config.json` before the scan. Nothing here trusts it: `scan.evaluate_run` checks that the
    config hashes to the run's `configHash` and that the datasets it names have the fingerprints the run logged.
    """
    report = run_dir / "report.md"
    if report.is_file() and CONFIG_MARK in report.read_text(encoding="utf-8"):
        return scan._report_config(run_dir)
    path = run_dir / CONFIG_FILE
    if not path.is_file():
        raise scan.ScanError(
            f"the report of the run prints no config and {path} does not exist: copy the config file that the "
            f"runner was given into the run folder as {CONFIG_FILE}"
        )
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise scan.ScanError(f"{path} is unreadable: {exc}") from exc
    if not isinstance(config, dict):
        raise scan.ScanError(f"{path} is not a JSON object")
    return config


def load(config: dict[str, Any], row: Mapping[str, Any]) -> BookMarket:
    """Reload the universe of the run with the study's own loader and prepare it as the study did."""
    try:
        x1.parse_config(config)
    except x1.ConfigError as exc:
        raise scan.ScanError(f"the config of the X1 run is refused by the study: {exc}") from exc
    paths = {str(entry["id"]): Path(entry["path"]) for entry in config["datasets"]}
    universe = x1.load_market(paths)
    prepared = x1_cells.prepare(universe)
    span = {
        symbol: (int(info.first_open_ms), int(info.last_open_ms) + DAY_MS)
        for symbol, info in universe.coins.items()
        if info.first_open_ms is not None and info.last_open_ms is not None
    }
    return BookMarket(
        bars={TIMEFRAME: {}},
        costs={TIMEFRAME: {}},
        funding=dict(universe.funding),
        hour_span=span,
        prepared=prepared,
    )


def verify_artifacts(run_dir: Path, run: scan.RunPick) -> list[dict[str, Any]]:
    """Check `result.json` against the run log and every artifact against its hash, as `scan.verify_artifacts` does,
    and require the three artifacts of X1 where that function requires M1's two.

    # CHOICE: `scan.verify_artifacts` names `trades.parquet`, which a book study does not write, and its body may not be
    # edited under build brief 28d. This is the same check with the required names of this study. Its tests compare the
    # two on the same fixtures.
    """
    path = run_dir / scan.RESULT_FILE
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise scan.ScanError(f"{path} is unreadable: {exc}") from exc
    if payload.get("runId") != run.run_id or payload.get("rows") != list(run.rows):
        raise scan.ScanError(f"{path} disagrees with the rows of run {run.run_id} in runs.jsonl")
    artifacts = payload.get("artifacts")
    if not isinstance(artifacts, list):
        raise scan.ScanError(f"{path} lists no artifacts")
    root = run_dir.resolve()
    checked = []
    for entry in artifacts:
        target = (run_dir / str(entry["path"])).resolve()
        if root not in target.parents or not target.is_file():
            raise scan.ScanError(f"artifact {entry['path']} of run {run.run_id} is missing from {run_dir}")
        if r4_data.sha256_file(target) != entry["sha256"]:
            raise scan.ScanError(
                f"artifact {entry['path']} of run {run.run_id} does not match its hash in {scan.RESULT_FILE}"
            )
        checked.append({"path": entry["path"], "sha256": entry["sha256"]})
    listed = {entry["path"] for entry in checked}
    for name in x1.ARTIFACT_FILES:
        if name not in listed:
            raise scan.ScanError(f"run {run.run_id} lists no artifact {name}")
    return checked


def _has_figure(row: Mapping[str, Any]) -> bool:
    """A line has a figure when its segment holds a net sum: `to_result` gives a line with none an empty segment."""
    return any(fig.get("label") == x1.SEGMENT_LABEL and fig.get("net") is not None for fig in row.get("figures", []))


def judged_rows(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """The rows as `scan._judge_cell` reads them: the study's `book` figure carries the label the scan reads.

    A line with no figure keeps an empty list of figures if it is a cell (the scan then calls it ineligible: it holds
    no segment) and is left out if it is not (a delay arm with no figure is an arm the run does not hold, so item 3
    fails for its cell). A line with a figure is read only through `daily.parquet`, which holds rows for exactly the
    lines that have one.
    """
    cell_ids = frozenset(book.cell_id(cell) for cell in x1_declaration.expand_cells())
    out: dict[str, Mapping[str, Any]] = {}
    for record_id, row in rows.items():
        if _has_figure(row):
            figures = [{**fig, "label": SCAN_LABEL} for fig in row["figures"] if fig.get("label") == x1.SEGMENT_LABEL]
            out[record_id] = {**row, "figures": figures}
        elif record_id in cell_ids:
            out[record_id] = {**row, "figures": []}
    return out


class BookSeries:
    """`series_of(record_id, timeframe)` for an X1 run: the series of a cell, a delay arm or the baseline."""

    def __init__(self, run_dir: Path, market: BookMarket, rows: Mapping[str, Mapping[str, Any]]) -> None:
        self._prep = market.prepared
        self._frames = market.funding
        self._span = market.hour_span
        panel = self._prep.panel
        self._grid = x1._Grid(day0=int(panel.days[0]), shape=panel.open.shape, coins=pd.Index(panel.symbols))
        self._cells = {book.cell_id(cell): cell for cell in x1_declaration.trial_lines()}
        self._daily = pq.ParquetFile(run_dir / x1.DAILY_FILE)
        self._weights = pq.ParquetFile(run_dir / x1.WEIGHTS_FILE)
        self._funding = pq.ParquetFile(run_dir / x1.FUNDING_FILE)
        try:
            self._d_groups = x1._unique_groups(self._daily, ("cell",), x1.DAILY_FILE)
            self._w_groups = x1._unique_groups(self._weights, ("cell", "book"), x1.WEIGHTS_FILE)
            self._f_groups = x1._unique_groups(self._funding, ("cell", "book"), x1.FUNDING_FILE)
        except x1.ArtifactError as exc:
            raise scan.ScanError(f"reconstruction: {exc}".splitlines()[0]) from exc
        with_figure = {record_id for record_id, row in rows.items() if _has_figure(row)}
        in_daily = {key[0] for key in self._d_groups}
        if in_daily != with_figure:
            raise scan.ScanError(
                f"reconstruction: daily.parquet holds rows for {len(in_daily - with_figure)} line(s) that the run log "
                f"gives no figure, and none for {len(with_figure - in_daily)} line(s) that it does"
            )
        self._built: dict[str, scan.SeriesBuild] = {}
        self._gaps: dict[str, list[scan.Gap]] = {}
        self._flags: dict[str, dict[str, int]] = {}

    def __call__(self, record_id: str, timeframe: str) -> scan.SeriesBuild:
        if timeframe != TIMEFRAME:
            raise scan.ScanError(f"reconstruction: X1 has no series on the timeframe {timeframe}")
        if record_id not in self._built:
            self._built[record_id] = self._build(record_id)
        return self._built[record_id]

    def _daily_of(self, record_id: str) -> dict[str, np.ndarray]:
        group = self._d_groups.get((record_id,))
        if group is None:
            raise scan.ScanError(f"reconstruction: daily.parquet holds no row of {record_id}")
        table = self._daily.read_row_group(group)
        return {name: table.column(name).to_numpy() for name in (*x1.DAILY_COLUMNS, "testedGross", "testedNet")}

    def _start_of(self, record_id: str, days: np.ndarray) -> int:
        """The panel index of the first day of the line, which must be followed by every later day of the panel."""
        panel_days = self._prep.panel.days
        if len(days) == 0:
            raise scan.ScanError(f"reconstruction: {record_id} has no day in daily.parquet")
        start = int((int(days[0]) - int(panel_days[0])) // DAY_MS)
        if (
            not 0 <= start < len(panel_days)
            or int(panel_days[start]) != int(days[0])
            or not np.array_equal(days, panel_days[start:])
        ):
            raise scan.ScanError(f"reconstruction: {record_id} has other days than the panel in daily.parquet")
        return start

    def _build(self, record_id: str) -> scan.SeriesBuild:
        daily = self._daily_of(record_id)
        days = np.asarray(daily["day"], dtype=np.int64)
        start = self._start_of(record_id, days)
        if record_id == x1_declaration.BASELINE_FLAT_ID:
            return self._flat(record_id, days, daily)
        cell = self._cells.get(record_id)
        if cell is None:
            raise scan.ScanError(f"reconstruction: the scan reads no series of {record_id}")
        parts = {
            name: (
                x1._columns(self._weights, self._w_groups.get((record_id, name)), CELL_COLUMNS),
                x1._columns(self._funding, self._f_groups.get((record_id, name)), FUNDING_COLUMNS),
            )
            for name in x1.expected_books(cell)
        }
        try:
            x1._rebuild_line(
                self._prep,
                self._frames,
                self._grid,
                cell,
                cast(Any, SimpleNamespace(cell_id=record_id, start=start)),
                daily,
                parts,
                settlements=True,
                daily_name=x1.DAILY_FILE,
            )
        except x1.ArtifactError as exc:
            # The study's messages name the line and the column and hold no figure.
            raise scan.ScanError(f"reconstruction: {exc}".splitlines()[0]) from exc
        # The tested series subtracts the twin books' funding, so a coin-day is judged for coverage when the cell's book
        # or any of its twin books holds the coin that day (a delay-1 arm has no twin books stored: its own book only).
        # A pair held by several books is counted once (`_series` takes the unique days of each coin).
        held = [self._held(weights, int(days[0])) for weights, _ in parts.values()]
        held_days = np.concatenate([day for day, _ in held])
        held_symbols = np.concatenate([symbol for _, symbol in held])
        return self._series(days, daily, held_days, held_symbols)

    @staticmethod
    def _held(weights: Mapping[str, np.ndarray] | None, first_day: int) -> tuple[np.ndarray, np.ndarray]:
        """The days and symbols of the coin-days one book holds: a weight held after the day's open, on a day of the
        series (the weights are stored from the day before it, for the funding of the first day)."""
        if weights is None:
            return np.empty(0, dtype=np.int64), np.empty(0, dtype=object)
        keep = (weights["weight"] != 0.0) & (weights["day"] >= first_day)
        return np.asarray(weights["day"][keep], dtype=np.int64), np.asarray(weights["symbol"][keep], dtype=object)

    def _funding_of(self, symbol: str) -> pd.DataFrame:
        frame = self._frames.get(symbol)
        return EMPTY_FUNDING if frame is None else frame

    def _gaps_of(self, symbol: str) -> list[scan.Gap]:
        if symbol not in self._gaps:
            first, last = self._span[symbol]
            self._gaps[symbol] = scan.funding_gaps(self._funding_of(symbol), first, last)
        return self._gaps[symbol]

    def _flags_of(self, symbol: str) -> dict[str, int]:
        if symbol not in self._flags:
            self._flags[symbol] = scan.funding_flags(self._funding_of(symbol))
        return self._flags[symbol]

    def _series(
        self, days: np.ndarray, daily: Mapping[str, np.ndarray], held_days: np.ndarray, held_symbols: np.ndarray
    ) -> scan.SeriesBuild:
        coins = sorted({str(symbol) for symbol in held_symbols.tolist()})
        held_total = 0
        by_kind = dict.fromkeys(scan.GAP_KINDS, 0)
        uncovered_total = 0
        flags: dict[str, dict[str, int]] = {}
        for symbol in coins:
            mine = np.unique(held_days[held_symbols == symbol])
            gap_days = scan._gap_days(self._gaps_of(symbol), mine, mine + DAY_MS, np.ones(len(mine), dtype=bool))
            held_total += len(mine)
            uncovered_total += len(np.unique(np.concatenate(list(gap_days.values()))))
            for kind in scan.GAP_KINDS:
                by_kind[kind] += len(gap_days[kind])
            counts = self._flags_of(symbol)
            if counts["noInterval"] or counts["tooClose"]:
                flags[symbol] = dict(counts)
        return scan.SeriesBuild(
            coins=tuple(coins),
            days=days,
            values=np.array(daily["net"], dtype=np.float64),
            drift_free=np.array(daily["testedNet"], dtype=np.float64),
            held_coin_days=held_total,
            uncovered_coin_days=uncovered_total,
            uncovered_by_kind=by_kind,
            funding_flags=flags,
        )

    @staticmethod
    def _flat(record_id: str, days: np.ndarray, daily: Mapping[str, np.ndarray]) -> scan.SeriesBuild:
        """The flat baseline: a series of zeros, no coin held, no gap. A day that is not zero is refused."""
        net = np.array(daily["net"], dtype=np.float64)
        if np.any(net != 0.0) or np.any(np.asarray(daily["held"]) != 0):
            raise scan.ScanError(f"reconstruction: {record_id} is not a flat series in daily.parquet")
        return scan.SeriesBuild(
            coins=(),
            days=days,
            values=net,
            drift_free=np.array(daily["testedNet"], dtype=np.float64),
            held_coin_days=0,
            uncovered_coin_days=0,
            uncovered_by_kind=dict.fromkeys(scan.GAP_KINDS, 0),
            funding_flags={},
        )


def series_reader(run_dir: Path, market: scan.Market, rows: Mapping[str, Mapping[str, Any]]) -> BookSeries:
    """The `series_of` of an X1 run. `market` is the `BookMarket` that `load` returned."""
    if not isinstance(market, BookMarket):
        raise scan.ScanError("reconstruction: the market of an X1 run is not a BookMarket")
    return BookSeries(run_dir, market, rows)
