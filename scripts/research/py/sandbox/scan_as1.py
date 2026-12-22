"""How the scan reads study AS1 (build brief 62g). SANDBOX, exploration, no claim.

AS1 is a book study in the sense of Amendment 2 to the confirmation rule, on the engine of X1 and XS2: a line holds
weights on many coins, and its series is the book's daily net return on capital 1, not a mean over coins of per-coin
trades. It writes no `trades.parquet`. It writes four hashed artifacts, of which the scan reads three:

- `daily.parquet`, `weights.parquet`, `funding.parquet`: X1's schemas, one row group per line (daily) and per line and
  book (weights, funding).
- `features.parquet` is hashed with the others by `verify_artifacts` and never read: the scan reads no score, the
  weights are stored.

`sandbox.scan` imports this module on use (the `reader` of the study's registry entry). The module computes the series
of A2.1 for a line from the study's own stored files, and nothing else. It changes no condition, no exclusion and not
the order of the scan.

What the builder does for a line:

- A line (a cell, its delay arm) or `as1-baseline-flat`: the series is read from `daily.parquet` after the engine's own
  rebuild (`as1_artifacts._rebuild_line`, with the stale lags of the line's carrier) has held every figure to the
  stored books and to the raw settlements of the pull. `values` is the book's `net`, `drift_free` its `testedNet`.
  Coverage is judged over the union of the (coin, day) pairs of the line's own book and its twin books, each pair
  once, with the coin's first and last `um-1d` bar as the reference bars of kinds (b) and (c) (A2.1). A delay-1 arm
  has no twin books and is judged over its own book. The class is a subclass of `scan_x1.BookSeries`, which supplies
  the series, the held pairs, the gaps and the flat baseline as they were gated for X1.
- The eight equal-weight controls have no series.

Every key of the reader is the AS1 line id. Nothing is keyed by the carrier or by the carrier's id: lines of the three
signals with equal other fields share one carrier and have their own books under their own ids.

The universe is the study's own loader of the open market (`as1_activity_states.load_activity`: the `um-1d` and
`um-funding` pulls under the classes file) and nothing else of the study's market. This module does not call the
study's `load_market` or `build_market`, builds no score, and opens neither the input rule file nor the declaration
file nor the preflight file: the scan reads no score.

The config: AS1's report prints none, so `config_of` reads `config.json` from the run folder when the report has no
Config section (`scan_x1.config_of`, reused). The scan checks it by the run's `configHash` and the dataset
fingerprints, like any config. Every failure is a one-line `ScanError` that names the line (and the coin and the
column where there is one) and shows no value of a data file.

Memory: the panel, the prepared arrays, the funding frames and the daily trade-count array that `load_activity`
returns are loaded at once, and the reader drops the trade-count array as soon as `load` returns (it keeps the universe
only). A line costs its own books and its three twins as stored rows and as dense arrays of the panel's shape. What the
scan keeps per record is three arrays of one value per day. The memory grows with the number of records read (at most
416 lines and the baseline) times that, and not with the size of the artifact files.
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
from sandbox import EXPLORE_END_MS, as1_artifacts, as1_declaration, scan, scan_x1, x1_cells
from sandbox.bars import DAY_MS
from sandbox.studies import as1_activity_states as as1

SCAN_LABEL = "perp"  # the label of a line's figure that the scan reads
TIMEFRAME = "1d"
BOOK_FILE_SCHEMAS = (
    (as1_artifacts.DAILY_FILE, as1_artifacts.BOOK_DAILY_SCHEMA),
    (as1_artifacts.WEIGHTS_FILE, as1_artifacts.BOOK_WEIGHTS_SCHEMA),
    (as1_artifacts.FUNDING_FILE, as1_artifacts.BOOK_FUNDING_SCHEMA),
)

__all__ = [
    "AS1BookSeries",
    "AS1ScanMarket",
    "config_of",
    "judged_rows",
    "load",
    "series_reader",
    "verify_artifacts",
]


# 1. Config, market, artifacts


def config_of(run_dir: Path) -> dict[str, Any]:
    """The config that the run was given: the Config section of its report if it has one, else `config.json`.

    # CHOICE: `scan_x1.config_of` reused (a public function whose text does not depend on the study), not copied, as
    # XS2's `scan_xs2.config_of` does. The tests tie this function to it on the same folders.
    """
    return scan_x1.config_of(run_dir)


@dataclass(frozen=True)
class AS1ScanMarket(scan_x1.BookMarket):
    """The `Market` of an AS1 run: X1's `BookMarket` with no field of its own.

    `bars` and `costs` hold the one timeframe `1d` with no per-coin frames (the scan reads the prices through
    `prepared`). `funding` holds the funding frame of every coin of the universe, `hour_span` the open of each coin's
    first `um-1d` bar and the close of its last (A2.1's reference bars), `prepared` the `x1_cells.Prepared` of the
    panel, as `as1_cells.prepare_as1(...).base` builds it.

    # CHOICE: a subclass and not `BookMarket` itself, so that `series_reader` refuses the market of another study, as
    # `scan_xs2.XS2ScanMarket` does.
    """


def load(config: dict[str, Any], row: Mapping[str, Any]) -> AS1ScanMarket:
    """Reload what the run read for the scan, with the study's own loader of the open market, and nothing else.

    The universe is `as1_activity_states.load_activity(paths).universe` (the `um-1d` and `um-funding` pulls under the
    classes file). The prepared panel is `x1_cells.prepare_panel` on it, as `as1_cells.prepare_as1` builds its `base`.
    Nothing builds a score or opens the input rule file, the declaration file or the preflight file.

    Refuses, with a `ScanError`, a bar that closes after `EXPLORE_END_MS` and a funding row at or after it: the readers
    cut them already, this is the guard of the reader.
    """
    try:
        as1.parse_config(config)
    except as1.ConfigError as exc:
        raise scan.ScanError(f"the config of the AS1 run is refused by the study: {exc}") from exc
    try:
        paths = {str(entry["id"]): Path(entry["path"]) for entry in config["datasets"]}
        universe = as1.load_activity(paths).universe
    except (ValueError, OSError, KeyError) as exc:
        raise scan.ScanError(f"the AS1 universe cannot be reloaded: {type(exc).__name__}: {exc}") from exc
    panel = universe.panel
    if int(panel.days[-1]) + DAY_MS > EXPLORE_END_MS:
        raise scan.ScanError("the reloaded um-1d bars close after the end of exploration")
    for symbol, frame in universe.funding.items():
        if len(frame) and int(frame["time"].max()) >= EXPLORE_END_MS:
            raise scan.ScanError(f"the reloaded funding of {symbol} holds a row at or after the end of exploration")
    try:
        prepared = x1_cells.prepare_panel(panel, universe.funding)
    except ValueError as exc:
        raise scan.ScanError(f"the AS1 market cannot be prepared: {exc}") from exc
    span = {
        symbol: (int(info.first_open_ms), int(info.last_open_ms) + DAY_MS)
        for symbol, info in universe.coins.items()
        if info.first_open_ms is not None and info.last_open_ms is not None
    }
    return AS1ScanMarket(
        bars={TIMEFRAME: {}},
        costs={TIMEFRAME: {}},
        funding=dict(universe.funding),
        hour_span=span,
        prepared=prepared,
    )


def verify_artifacts(run_dir: Path, run: scan.RunPick) -> list[dict[str, Any]]:
    """Check `result.json` against the run log and every artifact against its hash, as `scan.verify_artifacts` does,
    and require the four artifacts of AS1 where that function requires M1's two. `features.parquet` is hashed with the
    others and never read.

    # CHOICE: `scan.verify_artifacts` names `trades.parquet`, which AS1 does not write, and its body may not be edited
    # under build brief 62g. This is the same check (the same messages and order) as XS2's `scan_xs2.verify_artifacts`
    # with the required names of this study. A test compares the two on the same fixtures.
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
    for name in as1_artifacts.ARTIFACT_FILES:
        if name not in listed:
            raise scan.ScanError(f"run {run.run_id} lists no artifact {name}")
    return checked


# 2. Rows as the scan judges them


def _has_figure(row: Mapping[str, Any]) -> bool:
    """A line has a figure when its segment holds a net sum: `to_result` gives a line with none an empty segment."""
    return any(fig.get("label") == as1.SEGMENT_LABEL and fig.get("net") is not None for fig in row.get("figures", []))


def _cell_ids() -> frozenset[str]:
    return frozenset(as1_declaration.line_id(cell) for cell in as1_declaration.expand_cells())


def judged_rows(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """The rows as `scan._judge_cell` reads them: the study's `book` figure carries the label the scan reads.

    A line with no figure keeps an empty list of figures if it is a delay-0 cell (the scan then calls it ineligible: it
    holds no segment) and is left out if it is not (a delay arm with no figure is an arm the run does not hold, so item
    3 fails for its cell). A line with a figure is read only through `daily.parquet`, which holds rows for exactly the
    lines that have one. `pSign` stays in the `extra` of the figure, where the study writes it.
    """
    cell_ids = _cell_ids()
    out: dict[str, Mapping[str, Any]] = {}
    for record_id, row in rows.items():
        if _has_figure(row):
            figures = [{**fig, "label": SCAN_LABEL} for fig in row["figures"] if fig.get("label") == as1.SEGMENT_LABEL]
            out[record_id] = {**row, "figures": figures}
        elif record_id in cell_ids:
            out[record_id] = {**row, "figures": []}
    return out


# 3. The lines


class AS1BookSeries(scan_x1.BookSeries):
    """`series_of` for an AS1 run: the cell, its delay arm and `as1-baseline-flat`.

    Subclass of `scan_x1.BookSeries`, which supplies `__call__`, `_daily_of`, `_start_of`, `_held`, `_funding_of`,
    `_gaps_of`, `_flags_of`, `_series` and `_flat` unchanged. This class overrides `__init__` (the files, groups and
    names of AS1) and `_build` (the line object, the books of the carrier's lags, the engine's own rebuild).

    # CHOICE: `__call__` is inherited, so a timeframe other than `1d` gives X1's wording of the error ("X1 has no
    # series ..."), as in `scan_xs2.XS2BookSeries`. AS1 has no wrapper in front of this class. The scan asks for `1d`
    # only.
    """

    def __init__(self, run_dir: Path, market: AS1ScanMarket, rows: Mapping[str, Mapping[str, Any]]) -> None:
        self._prep = market.prepared
        self._frames = market.funding
        self._span = market.hour_span
        panel = self._prep.panel
        self._grid = as1_artifacts._Grid(day0=int(panel.days[0]), shape=panel.open.shape, coins=pd.Index(panel.symbols))
        self._cells = {as1_declaration.line_id(line): line for line in as1_declaration.trial_lines()}
        try:
            self._daily = pq.ParquetFile(run_dir / as1_artifacts.DAILY_FILE)
            self._weights = pq.ParquetFile(run_dir / as1_artifacts.WEIGHTS_FILE)
            self._funding = pq.ParquetFile(run_dir / as1_artifacts.FUNDING_FILE)
        except OSError as exc:
            raise scan.ScanError(f"reconstruction: a book artifact of the run is unreadable: {exc}") from exc
        try:
            for file, (name, schema) in zip(
                (self._daily, self._weights, self._funding), BOOK_FILE_SCHEMAS, strict=True
            ):
                as1_artifacts._check_schema(file, schema, name)
            self._d_groups = as1_artifacts._unique_groups(self._daily, ("cell",), as1_artifacts.DAILY_FILE)
            self._w_groups = as1_artifacts._unique_groups(self._weights, ("cell", "book"), as1_artifacts.WEIGHTS_FILE)
            self._f_groups = as1_artifacts._unique_groups(self._funding, ("cell", "book"), as1_artifacts.FUNDING_FILE)
        except as1_artifacts.ArtifactError as exc:
            raise scan.ScanError(f"reconstruction: {exc}".splitlines()[0]) from exc
        with_figure = {record_id for record_id, row in rows.items() if _has_figure(row)}
        in_daily = {key[0] for key in self._d_groups}
        if in_daily != with_figure:
            raise scan.ScanError(
                f"reconstruction: {as1_artifacts.DAILY_FILE} holds rows for {len(in_daily - with_figure)} line(s) that "
                f"the run log gives no figure, and none for {len(with_figure - in_daily)} line(s) that it does"
            )
        self._built: dict[str, scan.SeriesBuild] = {}
        self._gaps: dict[str, list[scan.Gap]] = {}
        self._flags: dict[str, dict[str, int]] = {}

    def _build(self, record_id: str) -> scan.SeriesBuild:
        daily = self._daily_of(record_id)
        days = np.asarray(daily["day"], dtype=np.int64)
        start = self._start_of(record_id, days)
        if record_id == as1_declaration.BASELINE_FLAT_ID:
            return self._flat(record_id, days, daily)
        line = self._cells.get(record_id)
        if line is None:
            raise scan.ScanError(f"reconstruction: the scan reads no series of {record_id}")
        parts = {
            name: (
                as1_artifacts._group_columns(
                    self._weights, self._w_groups.get((record_id, name)), scan_x1.CELL_COLUMNS
                ),
                as1_artifacts._group_columns(
                    self._funding, self._f_groups.get((record_id, name)), scan_x1.FUNDING_COLUMNS
                ),
            )
            for name in as1_artifacts.expected_books(line)
        }
        try:
            as1_artifacts._rebuild_line(
                self._prep,
                self._frames,
                self._grid,
                line,
                cast(Any, SimpleNamespace(cell_id=record_id, start=start)),
                daily,
                parts,
                settlements=True,
                daily_name=as1_artifacts.DAILY_FILE,
            )
        except as1_artifacts.ArtifactError as exc:
            # The engine's messages name the line and the column and hold no figure.
            raise scan.ScanError(f"reconstruction: {exc}".splitlines()[0]) from exc
        # The tested series subtracts the twin books' funding, so a coin-day is judged for coverage when the line's book
        # or any of its twin books holds the coin that day (a delay-1 arm has no twin books stored: its own book only).
        # A pair held by several books is counted once (`_series` takes the unique days of each coin).
        held = [self._held(weights, int(days[0])) for weights, _ in parts.values()]
        held_days = np.concatenate([day for day, _ in held])
        held_symbols = np.concatenate([symbol for _, symbol in held])
        return self._series(days, daily, held_days, held_symbols)


# 4. The reader the scan holds


def series_reader(run_dir: Path, market: scan.Market, rows: Mapping[str, Mapping[str, Any]]) -> AS1BookSeries:
    """The `series_of` of an AS1 run. `market` is the `AS1ScanMarket` that `load` returned."""
    if not isinstance(market, AS1ScanMarket):
        raise scan.ScanError("reconstruction: the market of an AS1 run is not an AS1ScanMarket")
    return AS1BookSeries(run_dir, market, rows)
