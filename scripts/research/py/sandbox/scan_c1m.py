"""How the scan reads study C1m (build brief 31e). SANDBOX, exploration, no claim.

C1m is one study with two kinds of line (the study brief `briefs/C1m-carry-positioning-draft5.md`, "What the scan
reads", "Single-coin cells, universe and the series", "Corrections found at the build reviews" item 7). The 576 book
cells (B1 to B3) are book studies in the sense of Amendment 2: a cell holds weights on many coins and its series is the
book's daily net return on capital 1. The 56 single-coin cells (S1 to S3) are rules on the ten signal coins whose series
is the rule's own (rule C1). The study writes six hashed artifacts, of which the scan reads five:

- BOOK, X1's schemas: `daily.parquet`, `weights.parquet`, `funding.parquet` (one row group per line and book).
- SINGLE-COIN, M1's schemas: `single-daily.parquet`, `single-trades.parquet` (one row group per line).
- `features.parquet` is hashed with the others by `verify_artifacts` and never read: the scan reads no score, the
  weights and the trades are stored.

`sandbox.scan` imports this module on use (the `reader` of the study's registry entry). The module computes the series
of A2.1 for a book line and the series of rule C1 for a single-coin line, from the study's own stored files, and nothing
else. It changes no condition, no exclusion and not the order of the scan.

What the builder does for a line:

- BOOK line (a cell or its delay arm), `c1m-baseline-flat`: the series is read from `daily.parquet` after the study's
  own rebuild (`c1m_carry_positioning._rebuild_line`, with the carrier's lags, D14) has held every figure to the stored
  books and to the raw settlements of the pull. `values` is the book's `net`, `drift_free` its `testedNet`. Coverage is
  judged over the union of the (coin, day) pairs of the cell's own book and its twin books, each pair once, with the
  coin's first and last `um-1d` bar as the reference bars of kinds (b) and (c) (A2.1); a delay-1 arm has no twin books
  and is judged over its own book. The class is a subclass of `scan_x1.BookSeries`, which supplies the series, the held
  pairs, the gaps and the flat baseline as they were gated for X1.
- SINGLE-COIN line (a cell, its delay arm, the baseline `c1m1-baseline`): `scan.build_series` of M1, called and not
  copied. It rebuilds every coin's per-day figures from the stored trades, the reloaded bars and the settlements of the
  pull and refuses a mismatch with `single-daily.parquet`. Coverage uses Amendment 1's reference bars from the `um-1h`
  pull (the first open and the last open plus one hour of each of the ten coins), as M1's path does: the study never
  reads that pull, so the reader does, for the ten signal coins only.

The universe is the study's own loader (`c1m_carry_positioning.load_universe_data`: the `um-1d` and `um-funding` pulls
under the classes file) and nothing else of the study's market. This module does not call the study's `load_market` and
opens neither `um-metrics` nor `spot-1d`: the scan reads no score. Every failure is a one-line `ScanError` that names
the line (and the coin and the column where there is one) and shows no value.

The config: C1m's report prints none (M1's does), so `config_of` reads `config.json` from the run folder when the
report has no Config section (`scan_x1.config_of`, reused). The scan checks it by the run's `configHash` and the dataset
fingerprints, like any config.

Memory: the panel, the prepared arrays of the book part (about ten dense arrays of the panel's shape, 6 MB each on the
real shape) and the funding frames are loaded once, and so are the ten coins' daily frames and their 1h bar opens. A
book artifact is read one row group at a time (a cell and one book each), so a book line costs its own books and its
three twins as stored rows and as dense arrays of the panel's shape: a few hundred MB at most, freed when the line is
done. A single-coin line costs its two row groups (about ten coins times the days of the panel in daily rows, and its
trades). What the scan keeps per record is three arrays of one value per day (about 45 KB). The memory grows with the
number of records read (at most 1,264 lines and the baselines) times that, and not with the size of the artifact files.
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
from sandbox import EXPLORE_END_MS, c1m_declaration, c1m_single, pulls, scan, scan_x1, x1_cells
from sandbox.bars import DAY_MS
from sandbox.measures import HOUR_MS
from sandbox.studies import c1m_carry_positioning as c1m

SCAN_LABEL = "perp"  # the label of a line's figure that the scan reads
TIMEFRAME = "1d"
BOOK_FILE_SCHEMAS = (
    (c1m.DAILY_FILE, c1m.BOOK_DAILY_SCHEMA),
    (c1m.WEIGHTS_FILE, c1m.BOOK_WEIGHTS_SCHEMA),
    (c1m.FUNDING_FILE, c1m.BOOK_FUNDING_SCHEMA),
)
SINGLE_FILE_SCHEMAS = (
    (c1m.SINGLE_DAILY_FILE, c1m.SINGLE_DAILY_SCHEMA),
    (c1m.SINGLE_TRADES_FILE, c1m.SINGLE_TRADES_SCHEMA),
)

__all__ = [
    "C1mBookSeries",
    "C1mScanMarket",
    "C1mSeries",
    "C1mSingleSeries",
    "config_of",
    "judged_rows",
    "load",
    "series_reader",
    "verify_artifacts",
]


# 1. Config, market, artifacts


def config_of(run_dir: Path) -> dict[str, Any]:
    """The config that the run was given: the Config section of its report if it has one, else `config.json`.

    # CHOICE: `scan_x1.config_of` reused (a public function whose text does not depend on the study), not copied. The
    # tests tie this function to it on the same folders.
    """
    return scan_x1.config_of(run_dir)


@dataclass(frozen=True)
class C1mScanMarket(scan.Market):
    """The `Market` of a C1m run: the ten signal coins' daily frames for the single-coin part, and the book part's
    prepared panel.

    `bars` and `costs` hold the one timeframe `1d` with the ten signal coins' frames (so `scan._judge_cell` finds the
    timeframe, and `scan.build_series` rebuilds a single-coin line on them). `funding` holds the funding frame of every
    coin of the universe. `hour_span` holds, for each of the ten signal coins, the open of its first `um-1h` bar and the
    open of its last plus one hour (Amendment 1's reference bars for the single-coin cells). `day_span` holds, per coin
    of the universe, the open of its first `um-1d` bar and the close of its last (A2.1's reference bars for the book
    cells). `prepared` is the book part's `x1_cells.Prepared`, as `c1m_cells.prepare_c1m(...).base` builds it.
    """

    prepared: x1_cells.Prepared
    day_span: Mapping[str, tuple[int, int]]


def _hour_span(path: Path, symbols: tuple[str, ...]) -> dict[str, tuple[int, int]]:
    """The open of the first `um-1h` bar and the close of the last, for each of `symbols` and no other coin.

    Read through `pulls.load_bars`, which returns nothing from 2025-01-01. A coin with no file or no bar is refused.

    # CHOICE: the first and the last bar whose open is a whole hour. Binance's 1h klines open on the hour, so no
    # off-grid bar is expected (the three off-grid bars the project knows of are in the 2018 daily spot files, M1
    # clarification 27). A bar that is off the grid, should one occur, is left out of the choice of the two ends and
    # nothing else: it is neither counted nor an error, because it cannot move a gap of Amendment 1 by more than the
    # length of a bar.
    """
    try:
        pull = pulls.open_pull(path)
    except (ValueError, OSError, KeyError) as exc:
        raise scan.ScanError(f"the um-1h pull cannot be opened: {type(exc).__name__}: {exc}") from exc
    if pull.dataset != c1m.HOURLY_ID:
        raise scan.ScanError(f"the pull named {c1m.HOURLY_ID} is the pull {pull.dataset!r}")
    span: dict[str, tuple[int, int]] = {}
    for symbol in symbols:
        try:
            frame = pulls.load_bars(pull, symbol)
        except (ValueError, OSError, KeyError) as exc:
            raise scan.ScanError(f"the 1h bars of {symbol} cannot be read: {type(exc).__name__}") from exc
        opens = frame["openTime"].to_numpy(dtype=np.int64)
        opens = opens[opens % HOUR_MS == 0]
        if len(opens) == 0:
            raise scan.ScanError(f"{symbol} has no 1h bar before the end of exploration")
        first, last = int(opens.min()), int(opens.max())
        if last + HOUR_MS > EXPLORE_END_MS:
            raise scan.ScanError(f"the reloaded 1h bars of {symbol} close after the end of exploration")
        span[symbol] = (first, last + HOUR_MS)
    return span


def load(config: dict[str, Any], row: Mapping[str, Any]) -> C1mScanMarket:
    """Reload what the run read for the scan, with the study's own loader, and nothing else.

    The universe is `c1m_carry_positioning.load_universe_data` (the `um-1d` and `um-funding` pulls under the classes
    file). The book part's prepared panel is `x1_cells.prepare_panel` on it, the single-coin part's segment is
    `c1m_single.prepare_segment(signal_panel(panel), funding of the ten)` exactly as the study calls it. Nothing opens
    `um-metrics` or `spot-1d`, and only the ten signal coins' `um-1h` files are read.

    Refuses, with a `ScanError`, a bar that closes after `EXPLORE_END_MS` and a funding row at or after it: the readers
    cut them already, this is the guard of the reader.
    """
    try:
        c1m.parse_config(config)
    except c1m.ConfigError as exc:
        raise scan.ScanError(f"the config of the C1m run is refused by the study: {exc}") from exc
    try:
        paths = {str(entry["id"]): Path(entry["path"]) for entry in config["datasets"]}
        universe = c1m.load_universe_data(paths)
    except (ValueError, OSError, KeyError) as exc:
        raise scan.ScanError(f"the C1m universe cannot be reloaded: {type(exc).__name__}: {exc}") from exc
    panel = universe.panel
    if int(panel.days[-1]) + DAY_MS > EXPLORE_END_MS:
        raise scan.ScanError("the reloaded um-1d bars close after the end of exploration")
    for symbol, frame in universe.funding.items():
        if len(frame) and int(frame["time"].max()) >= EXPLORE_END_MS:
            raise scan.ScanError(f"the reloaded funding of {symbol} holds a row at or after the end of exploration")
    try:
        sub = c1m.signal_panel(panel)
        segment = c1m_single.prepare_segment(sub, {symbol: universe.funding.get(symbol) for symbol in sub.symbols})
        prepared = x1_cells.prepare_panel(panel, universe.funding)
    except ValueError as exc:
        raise scan.ScanError(f"the C1m market cannot be prepared: {exc}") from exc
    span = _hour_span(paths[c1m.HOURLY_ID], sub.symbols)
    day_span = {
        symbol: (int(info.first_open_ms), int(info.last_open_ms) + DAY_MS)
        for symbol, info in universe.coins.items()
        if info.first_open_ms is not None and info.last_open_ms is not None
    }
    return C1mScanMarket(
        bars={TIMEFRAME: dict(segment.frames)},
        costs={TIMEFRAME: dict(segment.costs)},
        funding=dict(universe.funding),
        hour_span=span,
        prepared=prepared,
        day_span=day_span,
    )


def verify_artifacts(run_dir: Path, run: scan.RunPick) -> list[dict[str, Any]]:
    """Check `result.json` against the run log and every artifact against its hash, as `scan.verify_artifacts` does,
    and require the six artifacts of C1m where that function requires M1's two. `features.parquet` is hashed with the
    others and never read.

    # CHOICE: `scan.verify_artifacts` names `trades.parquet`, which C1m does not write, and its body may not be edited
    # under build brief 31e. This is the same check (the same messages and order) with the required names of this
    # study, as `scan_x1` and `scan_t1` did. A test compares the two on the same fixtures.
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
    for name in c1m.ARTIFACT_FILES:
        if name not in listed:
            raise scan.ScanError(f"run {run.run_id} lists no artifact {name}")
    return checked


# 2. Rows as the scan judges them


def _has_figure(row: Mapping[str, Any], label: str) -> bool:
    """A line has a figure when its segment of that label holds a net sum: `to_result` gives a line with none an empty
    segment."""
    return any(fig.get("label") == label and fig.get("net") is not None for fig in row.get("figures", []))


def _cell_ids() -> frozenset[str]:
    return frozenset(
        c1m_declaration.line_id(cell)
        for cell in (*c1m_declaration.expand_book_cells(), *c1m_declaration.expand_single_cells())
    )


def judged_rows(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """The rows as `scan._judge_cell` reads them. One C1m run holds two segment labels, and each is kept as the scan
    reads it.

    A BOOK line with a figure has its `book` figure relabelled `perp` (as `scan_x1.judged_rows`). A SINGLE-COIN line
    with a figure already carries `perp` and is passed unchanged: a copy of X1's function that kept only `book` figures
    would give every single-coin cell an empty list and the scan would call each "ineligible: the run holds no perp
    segment" without an error (lead N3 of the review of build brief 31d1). A cell with no figure keeps an empty list of
    figures (the scan then calls it ineligible: it holds no segment). Any other line with no figure is left out: a
    delay arm with no figure is an arm the run does not hold, so item 3 fails for its cell. `pSign` stays in the
    `extra` of the figure, where the study writes it.
    """
    cell_ids = _cell_ids()
    out: dict[str, Mapping[str, Any]] = {}
    for record_id, row in rows.items():
        if _has_figure(row, c1m.BOOK_LABEL):
            figures = [{**fig, "label": SCAN_LABEL} for fig in row["figures"] if fig.get("label") == c1m.BOOK_LABEL]
            out[record_id] = {**row, "figures": figures}
        elif _has_figure(row, c1m.SINGLE_LABEL):
            figures = [fig for fig in row["figures"] if fig.get("label") == c1m.SINGLE_LABEL]
            out[record_id] = {**row, "figures": figures}
        elif record_id in cell_ids:
            out[record_id] = {**row, "figures": []}
    return out


# 3. The book lines


class C1mBookSeries(scan_x1.BookSeries):
    """`series_of` for the book lines of a C1m run: the cell, its delay arm and `c1m-baseline-flat`.

    Subclass of `scan_x1.BookSeries`, which supplies `__call__`, `_daily_of`, `_start_of`, `_held`, `_funding_of`,
    `_gaps_of`, `_flags_of`, `_series` and `_flat` unchanged. This class overrides `__init__` (the files, groups and
    names of C1m) and `_build` (the line object, the books of the carrier's lags, the study's own rebuild).

    # CHOICE: `__call__` is inherited, so a timeframe other than `1d` called on this class directly gives X1's wording
    # of the error ("X1 has no series ..."). `C1mSeries`, the object the scan holds, refuses the timeframe first with
    # its own message, so that text is not reached through the scan.
    """

    def __init__(self, run_dir: Path, market: C1mScanMarket, rows: Mapping[str, Mapping[str, Any]]) -> None:
        self._prep = market.prepared
        self._frames = market.funding
        self._span = market.day_span
        panel = self._prep.panel
        self._grid = c1m._Grid(day0=int(panel.days[0]), shape=panel.open.shape, coins=pd.Index(panel.symbols))
        self._cells = {
            c1m_declaration.line_id(line): line
            for line in c1m_declaration.trial_lines()
            if isinstance(line, c1m_declaration.C1mCell)
        }
        try:
            self._daily = pq.ParquetFile(run_dir / c1m.DAILY_FILE)
            self._weights = pq.ParquetFile(run_dir / c1m.WEIGHTS_FILE)
            self._funding = pq.ParquetFile(run_dir / c1m.FUNDING_FILE)
        except OSError as exc:
            raise scan.ScanError(f"reconstruction: a book artifact of the run is unreadable: {exc}") from exc
        try:
            for file, (name, schema) in zip(
                (self._daily, self._weights, self._funding), BOOK_FILE_SCHEMAS, strict=True
            ):
                c1m._check_schema(file, schema, name)
            self._d_groups = c1m._unique_groups(self._daily, ("cell",), c1m.DAILY_FILE)
            self._w_groups = c1m._unique_groups(self._weights, ("cell", "book"), c1m.WEIGHTS_FILE)
            self._f_groups = c1m._unique_groups(self._funding, ("cell", "book"), c1m.FUNDING_FILE)
        except c1m.ArtifactError as exc:
            raise scan.ScanError(f"reconstruction: {exc}".splitlines()[0]) from exc
        with_figure = {record_id for record_id, row in rows.items() if _has_figure(row, c1m.BOOK_LABEL)}
        in_daily = {key[0] for key in self._d_groups}
        if in_daily != with_figure:
            raise scan.ScanError(
                f"reconstruction: {c1m.DAILY_FILE} holds rows for {len(in_daily - with_figure)} line(s) that the run "
                f"log gives no figure as a book line, and none for {len(with_figure - in_daily)} line(s) that it does"
            )
        self._built: dict[str, scan.SeriesBuild] = {}
        self._gaps: dict[str, list[scan.Gap]] = {}
        self._flags: dict[str, dict[str, int]] = {}

    def _build(self, record_id: str) -> scan.SeriesBuild:
        daily = self._daily_of(record_id)
        days = np.asarray(daily["day"], dtype=np.int64)
        start = self._start_of(record_id, days)
        if record_id == c1m_declaration.BASELINE_FLAT_ID:
            return self._flat(record_id, days, daily)
        cell = self._cells.get(record_id)
        if cell is None:
            raise scan.ScanError(f"reconstruction: the scan reads no series of {record_id}")
        parts = {
            name: (
                c1m._group_columns(self._weights, self._w_groups.get((record_id, name)), scan_x1.CELL_COLUMNS),
                c1m._group_columns(self._funding, self._f_groups.get((record_id, name)), scan_x1.FUNDING_COLUMNS),
            )
            for name in c1m.expected_books(cell)
        }
        try:
            c1m._rebuild_line(
                self._prep,
                self._frames,
                self._grid,
                cell,
                cast(Any, SimpleNamespace(cell_id=record_id, start=start)),
                daily,
                parts,
                settlements=True,
                daily_name=c1m.DAILY_FILE,
            )
        except c1m.ArtifactError as exc:
            # The study's messages name the line and the column and hold no figure.
            raise scan.ScanError(f"reconstruction: {exc}".splitlines()[0]) from exc
        # The tested series subtracts the twin books' funding, so a coin-day is judged for coverage when the cell's book
        # or any of its twin books holds the coin that day (a delay-1 arm has no twin books stored: its own book only).
        # A pair held by several books is counted once (`_series` takes the unique days of each coin).
        held = [self._held(weights, int(days[0])) for weights, _ in parts.values()]
        held_days = np.concatenate([day for day, _ in held])
        held_symbols = np.concatenate([symbol for _, symbol in held])
        return self._series(days, daily, held_days, held_symbols)


# 4. The single-coin lines


class C1mSingleSeries:
    """`series_of(record_id, timeframe)` for the single-coin lines of a C1m run: a cell, its delay arm and the baseline
    `c1m1-baseline`. M1's own `scan.build_series` does the work, on one record at a time."""

    def __init__(self, run_dir: Path, market: C1mScanMarket, rows: Mapping[str, Mapping[str, Any]]) -> None:
        self._market = market
        self._ids = frozenset(
            c1m_declaration.line_id(line)
            for line in c1m_declaration.trial_lines()
            if isinstance(line, c1m_declaration.C1mSingleCell)
        ) | {c1m_declaration.SINGLE_BASELINE_ID}
        try:
            self._daily = pq.ParquetFile(run_dir / c1m.SINGLE_DAILY_FILE)
            self._trades = pq.ParquetFile(run_dir / c1m.SINGLE_TRADES_FILE)
        except OSError as exc:
            raise scan.ScanError(f"reconstruction: a single-coin artifact of the run is unreadable: {exc}") from exc
        try:
            for file, (name, schema) in zip((self._daily, self._trades), SINGLE_FILE_SCHEMAS, strict=True):
                c1m._check_schema(file, schema, name)
            self._d_groups = c1m._unique_groups(self._daily, ("recordId",), c1m.SINGLE_DAILY_FILE)
            self._t_groups = c1m._unique_groups(self._trades, ("recordId",), c1m.SINGLE_TRADES_FILE)
        except c1m.ArtifactError as exc:
            raise scan.ScanError(f"reconstruction: {exc}".splitlines()[0]) from exc
        with_figure = {record_id for record_id, row in rows.items() if _has_figure(row, c1m.SINGLE_LABEL)}
        in_daily = {key[0] for key in self._d_groups}
        if in_daily != with_figure:
            raise scan.ScanError(
                f"reconstruction: {c1m.SINGLE_DAILY_FILE} holds rows for {len(in_daily - with_figure)} line(s) that "
                f"the run log gives no figure as a single-coin line, and none for {len(with_figure - in_daily)} "
                "line(s) that it does"
            )
        if not {key[0] for key in self._t_groups} <= in_daily:
            raise scan.ScanError(
                f"reconstruction: {c1m.SINGLE_TRADES_FILE} holds a line that {c1m.SINGLE_DAILY_FILE} does not"
            )
        self._built: dict[str, scan.SeriesBuild] = {}

    def __call__(self, record_id: str, timeframe: str) -> scan.SeriesBuild:
        if timeframe != TIMEFRAME:
            raise scan.ScanError(f"reconstruction: C1m has no series on the timeframe {timeframe}")
        if record_id not in self._built:
            self._built[record_id] = self._build(record_id)
        return self._built[record_id]

    def _rows_of(self, file: pq.ParquetFile, groups: Mapping[tuple[str, ...], int], record_id: str) -> pd.DataFrame:
        """The one row group of a line (the study writes one per line), as a frame."""
        group = groups.get((record_id,))
        return file.read_row_group(group).to_pandas() if group is not None else pd.DataFrame()

    def _build(self, record_id: str) -> scan.SeriesBuild:
        if record_id not in self._ids:
            raise scan.ScanError(f"reconstruction: the scan reads no series of {record_id}")
        daily = self._rows_of(self._daily, self._d_groups, record_id)
        if daily.empty:
            raise scan.ScanError(f"reconstruction: {c1m.SINGLE_DAILY_FILE} holds no row of {record_id}")
        # A line with no trade has no group in the trades file: an empty frame with the schema's columns.
        trades = self._rows_of(self._trades, self._t_groups, record_id)
        if trades.empty:
            trades = c1m.SINGLE_TRADES_SCHEMA.empty_table().to_pandas()
        for frame, name in ((daily, c1m.SINGLE_DAILY_FILE), (trades, c1m.SINGLE_TRADES_FILE)):
            for column, wanted in (
                ("recordId", record_id),
                ("era", c1m_single.ERA),
                ("timeframe", c1m_single.TIMEFRAME),
            ):
                if len(frame) and not (frame[column] == wanted).all():
                    raise scan.ScanError(
                        f"reconstruction: {record_id}: {name} holds a row whose {column} is not its own"
                    )
        market = self._market
        return scan.build_series(
            record_id,
            market.bars[TIMEFRAME],
            market.costs[TIMEFRAME],
            market.funding,
            trades,
            daily,
            DAY_MS,
            market.hour_span,
        )


# 5. The reader the scan holds


class C1mSeries:
    """`series_of(record_id, timeframe)` for a C1m run: a book line or the flat baseline goes to `C1mBookSeries`, a
    single-coin line or its baseline to `C1mSingleSeries`. The six equal-weight controls have no series."""

    def __init__(self, run_dir: Path, market: C1mScanMarket, rows: Mapping[str, Mapping[str, Any]]) -> None:
        self._books = C1mBookSeries(run_dir, market, rows)
        self._singles = C1mSingleSeries(run_dir, market, rows)
        self._book_ids = frozenset(self._books._cells) | {c1m_declaration.BASELINE_FLAT_ID}

    def __call__(self, record_id: str, timeframe: str) -> scan.SeriesBuild:
        if timeframe != TIMEFRAME:
            raise scan.ScanError(f"reconstruction: C1m has no series on the timeframe {timeframe}")
        if record_id in self._book_ids:
            return self._books(record_id, timeframe)
        if record_id in self._singles._ids:
            return self._singles(record_id, timeframe)
        raise scan.ScanError(f"reconstruction: the scan reads no series of {record_id}")


def series_reader(run_dir: Path, market: scan.Market, rows: Mapping[str, Mapping[str, Any]]) -> C1mSeries:
    """The `series_of` of a C1m run. `market` is the `C1mScanMarket` that `load` returned."""
    if not isinstance(market, C1mScanMarket):
        raise scan.ScanError("reconstruction: the market of a C1m run is not a C1mScanMarket")
    return C1mSeries(run_dir, market, rows)
