"""How the scan reads study SH1 (build brief 57e1, draft 2). SANDBOX, exploration, no claim.

SH1 writes `trades.parquet` and `daily.parquet` with T1's cell engine, but its trades schema is not T1's: it holds no
`covered` and no `atIntervalChange` column (`sh1_short_holds.TRADES_SCHEMA`). T1's reader (`scan_t1`) and the funding
check of the scan (`scan._funding_matches`) refuse such a file, so this module is a reader of its own. It imports the
helpers that do not depend on that schema (the bar arrays, the held bars, the exit recheck, the comparison of a stored
figure with its rebuild, the day sums, the settlement charges, the funding gaps and flags, and the centered series) and
never copies them. It changes no condition, no exclusion and not the order of the scan. It judges nothing and selects
nothing: it only rebuilds the series of the lines that the study stored, and stops the scan when a file does not
reproduce itself.

What the builder does for a line (a cell, its one-bar delay arm, or the baseline `sh1-baseline-5m`):

- Reloads the ten coins with the study's own loader (`sh1_short_holds.load_market`): the treated 5-minute bars and the
  funding rows. It refuses a bar that closes after `EXPLORE_END_MS` and a funding row at or after it. The reference span
  of the funding gaps of a coin is taken from its own 5-minute frame (first open, last open plus one step), because the
  run holds no 1h bar. Amendment 1 (b) names the first perp 1h bar, and the two spans give the same uncovered coin-days:
  a gap of kind (b) differs between them only before the first 5-minute bar, a gap of kind (c) only after the last
  close, and no held bar lies in either place.
- Holds the trade of each coin on its bars: from `entryIdx` through `exitIdx - 1` for an open-based exit, through
  `exitIdx` for an intrabar exit and for a trade marked open (`exitKind` `end`). A held bar returns
  `sign x ln(P_end / P_start)`, `P_start` the open of the bar (the entry price on the entry bar), `P_end` the open of
  the next bar (the exit price on the last held bar). The cost of a side falls on `entryIdx` and on `exitIdx`. A trade
  marked open at the end pays its entry only, in every line, the baseline included (the study writes it so).
- Rechecks every trade of a trial line against the bars (`scan_t1.recheck_exits`: entry, levels, touches, fills and
  time stops). The baseline cannot be read by that function (its signal index is minus one), so each coin of it is
  checked against its one long trade from the first open to the last close. The stored `entryTime`, `exitTime`,
  `gross`, `net` and `year` of every trade are rebuilt, and so are the daily `bars`, `gross`, `cost`, `net`, `longNet`
  and `shortNet`, with the study's own tolerances. A failure is a one-line `ScanError` that names the file, the line or
  the line and the coin, and shows no figure.
- Rebuilds the funding of every trade from the settlements of the pull (`scan.settlement_charges`) and requires it to
  equal the stored `fundingPaid`. A charge is booked on the UTC day of its settlement (Amendment 1), never on a bar, so
  a day with a settlement and no bar of the coin is a day of the coin. Coverage is judged per coin-day, from the gaps of
  the funding data, as the scan does for the closed studies.
- Produces the `SeriesBuild` the scan reads: `values` is the sum over the coins of 1/N times the coin's net simple
  return of the day, `drift_free` the same with `side x (exp(r) - 1 - m)` per held bar, `m` the mean of `exp(r) - 1`
  over all of the coin's bars (r open to open, the last bar open to close), and `centered` the centered series of
  Amendment 6 (A6.2), formed by `scan.centered_series` on the very day list that is returned as `centered_days`. Every
  line gets it: the cell, the delay arm and the baseline.

Amendment 6, A6.5 item 1, names two kinds of line that cannot occur in SH1. An entry inside a bar cannot occur because
every SH1 entry fills at the open of a bar, and `scan_t1.recheck_exits` refuses an entry price that is not that open.
Overlapping trades cannot occur because the same function refuses two trades of one coin that hold one bar. For SH1 the
planted runs of those two kinds are therefore two refusal tests, each of which must raise a `ScanError` that names the
line and the coin.

The config: SH1's report prints none, so `config_of` reads `config.json` from the run folder (copied there by hand), as
T1's does. The scan checks it by the run's `configHash` and the dataset fingerprints, like any config.

Memory: an artifact is read one record at a time, and a line costs its own trades and a few arrays of the length of a
coin's bars. What the scan keeps per record is a few arrays of one value per day and a few counts.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r4 import data as r4_data
from sandbox import EXPLORE_END_MS, scan, scan_t1, sh1_declaration, t1_cells
from sandbox.bars import DAY_MS
from sandbox.studies import sh1_short_holds as sh1

__all__ = [
    "LineSeries",
    "config_of",
    "judged_rows",
    "load",
    "series_reader",
    "verify_artifacts",
]


def _fail(where: str, what: str) -> NoReturn:
    """The one-line error of the reconstruction: it names the line (and the coin) and shows no figure."""
    raise scan.ScanError(f"reconstruction: {where}: {what}")


# 1. Config, market, artifacts


def config_of(run_dir: Path) -> dict[str, Any]:
    """The config that the run was given: the Config section of its report if it has one, else `config.json`.

    SH1's report prints no config, so a person copies the config file given to the runner into the run folder as
    `config.json` before the scan. T1's function is called unchanged. Nothing here trusts the file:
    `scan.evaluate_run` checks that the config hashes to the run's `configHash` and that the datasets it names have the
    fingerprints the run logged.
    """
    return scan_t1.config_of(run_dir)


def load(config: dict[str, Any], row: Mapping[str, Any]) -> scan.Market:
    """Reload the ten coins of the run with the study's own loader: the treated 5-minute bars, the cost of a side, the
    raw funding rows and, per coin, the reference span of the funding gaps.

    Refuses, with a `ScanError`, a bar that closes after `EXPLORE_END_MS` and a funding row at or after it: the loader
    cuts them already, this is the guard of the reader. `hour_span` is the first open of the coin's 5-minute frame and
    the close of its last bar (module docstring: the run has no 1h bar, and the two spans give the same uncovered
    coin-days).
    """
    try:
        sh1.parse_config(config)
    except sh1.ConfigError as exc:
        raise scan.ScanError(f"the config of the SH1 run is refused by the study: {exc}") from exc
    paths = {str(entry["id"]): Path(entry["path"]) for entry in config["datasets"]}
    try:
        market = sh1.load_market(paths)
    except (ValueError, OSError, KeyError) as exc:
        raise scan.ScanError(f"the SH1 market cannot be reloaded: {type(exc).__name__}: {exc}") from exc
    for symbol, coin in market.items():
        frame = coin.frame.frame
        if len(frame) and int(frame["openTime"].iloc[-1]) + sh1.STEP_MS > EXPLORE_END_MS:
            raise scan.ScanError(f"the reloaded bars of {symbol} close after the end of exploration")
        if len(coin.funding) and int(coin.funding["time"].max()) >= EXPLORE_END_MS:
            raise scan.ScanError(f"the reloaded funding of {symbol} holds a row at or after the end of exploration")
    timeframe = sh1_declaration.TIMEFRAME
    return scan.Market(
        bars={timeframe: {symbol: coin.frame.frame for symbol, coin in market.items()}},
        costs={timeframe: {symbol: sh1.cost_of(symbol) for symbol in market}},
        funding={symbol: coin.funding for symbol, coin in market.items()},
        hour_span={
            symbol: (int(coin.frame.first_open), int(coin.frame.last_open) + sh1.STEP_MS)
            for symbol, coin in market.items()
        },
    )


def _columns_problem(file: str, schema: pa.Schema, expected: pa.Schema) -> str | None:
    """What is wrong with the columns of an artifact, or None: a weight column (named as such), other column names, or
    other column types than the study's schema. The types are checked so that a value of another type (a `sign` of
    1.9 in a float column) is never cast into the type the reader reads it as."""
    names = list(schema.names)
    if any(name.lower() in scan_t1.WEIGHT_COLUMNS for name in names):
        return f"{file} holds a weight column: a trade of this study has the weight one and the file stores none"
    if names != list(expected.names):
        return f"{file} holds other columns than the schema of the study"
    if [schema.field(name).type for name in names] != [expected.field(name).type for name in names]:
        return f"{file} holds other column types than the schema of the study"
    return None


def verify_artifacts(run_dir: Path, run: scan.RunPick) -> list[dict[str, Any]]:
    """Check `result.json` against the run log and every artifact against its hash, as `scan.verify_artifacts` does,
    require the two artifacts of SH1, and refuse a file that has a weight column or other columns than the schema.

    # CHOICE: this is the body of `scan_t1.verify_artifacts` with the required names and the schemas of SH1
    # (`sh1_short_holds.ARTIFACT_FILES`, `TRADES_SCHEMA`, `DAILY_SCHEMA`), written again because T1's function refuses
    # a trades file that is not T1's. It calls the same helpers and gives the same messages and order.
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
    for name in sh1.ARTIFACT_FILES:
        if name not in listed:
            raise scan.ScanError(f"run {run.run_id} lists no artifact {name}")
    for name, schema in ((sh1.TRADES_FILE, sh1.TRADES_SCHEMA), (sh1.DAILY_FILE, sh1.DAILY_SCHEMA)):
        problem = _columns_problem(name, pq.ParquetFile(run_dir / name).schema_arrow, schema)
        if problem is not None:
            raise scan.ScanError(problem)
    return checked


def judged_rows(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """The rows as `scan._judge_cell` reads them: a line with a figure keeps it.

    The segment label of SH1 is already the one the scan reads (`sh1_short_holds.SEGMENT_LABEL` is `perp`), so no figure
    is relabelled. A line has a figure when `scan_t1._has_figure` holds. A cell with no figure keeps an empty list of
    figures (the scan then calls it ineligible: it holds no segment). Any other line with no figure is left out: a delay
    arm with no figure is an arm the run does not hold, so item 3 fails for its cell. The cells are all 13 entries
    times all 11 exits at delay 0, whatever `FLOW_RUN` is. `pSign` stays in the `extra` of the figure, where the study
    writes it.
    """
    cell_ids = frozenset(
        sh1_declaration.cell_id(entry, leave, 0) for entry in sh1_declaration.ENTRIES for leave in sh1_declaration.EXITS
    )
    out: dict[str, Mapping[str, Any]] = {}
    for record_id, row in rows.items():
        if scan_t1._has_figure(row):
            figures = [fig for fig in row["figures"] if fig.get("label") == sh1.SEGMENT_LABEL]
            out[record_id] = {**row, "figures": figures}
        elif record_id in cell_ids:
            out[record_id] = {**row, "figures": []}
    return out


# 2. The tables of one line


def _check_labels(record_id: str, file: str, table: pd.DataFrame) -> None:
    """Every row of a table of the line holds the era, the timeframe and the record id of the line."""
    wanted = (("era", sh1.ERA), ("timeframe", sh1_declaration.TIMEFRAME), ("recordId", record_id))
    for column, value in wanted:
        if not bool((table[column] == value).all()):
            _fail(record_id, f"a row of {file} has another {column}")


def _check_blocks(record_id: str, file: str, symbols: pd.Series) -> None:
    """The coins of a table come in the order of `sh1_short_holds.COINS`, each coin in one block of rows."""
    values = symbols.to_numpy(dtype=object)
    if len(values) == 0:
        return
    starts = np.concatenate(([0], np.flatnonzero(values[1:] != values[:-1]) + 1))
    blocks = [str(values[i]) for i in starts]
    if len(set(blocks)) != len(blocks):
        _fail(record_id, f"a coin of {file} is not in one block of rows")
    if blocks != [coin for coin in sh1.COINS if coin in set(blocks)]:
        _fail(record_id, f"the coins of {file} are not in the order of the study")


def _check_baseline(where: str, bars: scan_t1._Bars, trades: pd.DataFrame) -> None:
    """The baseline of a coin is one long trade from the first open to the last close, marked open, with no level.

    `scan_t1.recheck_exits` cannot read it (its signal index is minus one), so each field is compared with what the
    study writes. The prices are compared by exact equality: they are the first open and the last close of the frame,
    which the study copies unchanged.
    """
    if len(trades) != 1:
        _fail(where, "the baseline does not hold exactly one trade of the coin")
    last = bars.n - 1
    first = trades.iloc[0]
    fits = (
        int(first["sign"]) == 1
        and int(first["signalIdx"]) == -1
        and int(first["exitSignalIdx"]) == -1
        and int(first["entryIdx"]) == 0
        and int(first["exitIdx"]) == last
        and float(first["entryPrice"]) == float(bars.open[0])
        and float(first["exitPrice"]) == float(bars.close[last])
        and str(first["exitKind"]) == t1_cells.KIND_END
        and bool(first["markedOpen"])
        and not bool(first["intrabar"])
        and all(math.isnan(float(first[name])) for name in ("unit", "stopLevel", "targetLevel"))
    )
    if not fits:
        _fail(where, "the baseline trade is not the one long trade from the first open to the last close")


# 3. The series of a line


@dataclass(frozen=True, eq=False)
class _CoinSeries:
    """One coin on one line: its days, net and drift-free net per day, the days it holds a bar, the days of those that
    lie inside a gap of its funding data (by kind of gap) and its inputs of the centered series."""

    days: np.ndarray
    net: np.ndarray
    net_free: np.ndarray
    held_days: np.ndarray
    uncovered_days: dict[str, np.ndarray]
    terms: scan.CoinTerms


class LineSeries:
    """`series_of(record_id, timeframe)` for an SH1 run: the series of a cell, a delay arm or the baseline."""

    def __init__(self, run_dir: Path, market: scan.Market, rows: Mapping[str, Mapping[str, Any]]) -> None:
        self._market = market
        self._symbols = tuple(sorted(market.funding))
        try:
            self._trades = pq.ParquetFile(run_dir / sh1.TRADES_FILE)
            self._daily = pq.ParquetFile(run_dir / sh1.DAILY_FILE)
        except OSError as exc:
            raise scan.ScanError(f"reconstruction: an artifact of the run is unreadable: {exc}") from exc
        for name, file, schema in (
            (sh1.TRADES_FILE, self._trades, sh1.TRADES_SCHEMA),
            (sh1.DAILY_FILE, self._daily, sh1.DAILY_SCHEMA),
        ):
            problem = _columns_problem(name, file.schema_arrow, schema)
            if problem is not None:
                raise scan.ScanError(f"reconstruction: {problem}")
        self._trade_groups = scan_t1.LineSeries._groups(self._trades, sh1.TRADES_FILE)
        self._daily_groups = scan_t1.LineSeries._groups(self._daily, sh1.DAILY_FILE)
        with_figure = {record_id for record_id, row in rows.items() if scan_t1._has_figure(row)}
        in_daily = set(self._daily_groups)
        if in_daily != with_figure:
            raise scan.ScanError(
                f"reconstruction: daily.parquet holds rows for {len(in_daily - with_figure)} line(s) that the run log "
                f"gives no figure, and none for {len(with_figure - in_daily)} line(s) that it does"
            )
        if not set(self._trade_groups) <= in_daily:
            raise scan.ScanError("reconstruction: trades.parquet holds a line that daily.parquet does not")
        self._bars: dict[str, tuple[scan_t1._Bars, np.ndarray]] = {}
        self._gaps: dict[str, list[scan.Gap]] = {}
        self._flags: dict[str, dict[str, int]] = {}
        # Keyed by record id and timeframe, so that a call on another timeframe is refused, never served from the cache.
        self._built: dict[tuple[str, str], scan.SeriesBuild] = {}

    def __call__(self, record_id: str, timeframe: str) -> scan.SeriesBuild:
        key = (record_id, timeframe)
        if key not in self._built:
            self._built[key] = self._build(record_id, timeframe)
        return self._built[key]

    def _table(self, file: pq.ParquetFile, name: str, groups: Mapping[str, list[int]], record_id: str) -> pd.DataFrame:
        """The rows of the line in one artifact. A column that is not a float may hold no empty value: an empty index,
        sign, time, kind or flag is refused here, before any cast, and never reaches the rebuild as a raw error."""
        found = groups.get(record_id)
        if not found:
            return pd.DataFrame()
        table = file.read_row_groups(found)
        for field in table.schema:
            if not pa.types.is_floating(field.type) and table.column(field.name).null_count:
                _fail(record_id, f"{name} holds an empty value in its column {field.name}")
        return table.to_pandas()

    def _bars_for(self, symbol: str, where: str) -> tuple[scan_t1._Bars, np.ndarray]:
        """The bar arrays of a coin and `exp(r) - 1` of each bar, formed once.

        `r` is formed with the two expressions of `scan_t1._bars_of` (open to next open, the last bar open to close),
        because `_Bars` does not store it. The mean of `exp(r) - 1` must be `bars.drift` bit for bit, so that it is the
        same `r` whose mean gives the drift of the series.
        """
        if symbol not in self._bars:
            bars = scan_t1._bars_of(self._market.bars[sh1_declaration.TIMEFRAME][symbol], sh1.STEP_MS)
            r = np.empty(bars.n, dtype=np.float64)
            r[:-1] = np.log(bars.open[1:] / bars.open[:-1])
            r[-1] = np.log(bars.close[-1] / bars.open[-1])
            simple = np.expm1(r)
            if float(np.mean(simple)) != bars.drift:
                _fail(where, "the bar returns do not give the drift of the coin")
            self._bars[symbol] = (bars, simple)
        return self._bars[symbol]

    def _gaps_of(self, symbol: str) -> list[scan.Gap]:
        if symbol not in self._gaps:
            first, last = self._market.hour_span[symbol]
            self._gaps[symbol] = scan.funding_gaps(self._market.funding[symbol], first, last)
        return self._gaps[symbol]

    def _flags_of(self, symbol: str) -> dict[str, int]:
        if symbol not in self._flags:
            self._flags[symbol] = scan.funding_flags(self._market.funding[symbol])
        return self._flags[symbol]

    def _build(self, record_id: str, timeframe: str) -> scan.SeriesBuild:
        baseline = record_id == sh1_declaration.BASELINE_ID
        delay = 0
        rule = None
        if not baseline:
            try:
                cell = sh1_declaration.parse_cell_id(record_id)
            except sh1_declaration.DeclarationError:
                raise scan.ScanError(f"reconstruction: the scan reads no series of {record_id}") from None
            delay = cell.delay
            rule = sh1_declaration.exit_rule(cell.exit)
        if timeframe != sh1_declaration.TIMEFRAME or timeframe not in self._market.bars:
            raise scan.ScanError(f"reconstruction: {record_id} has no series on the timeframe {timeframe}")
        daily = self._table(self._daily, sh1.DAILY_FILE, self._daily_groups, record_id)
        if daily.empty:
            raise scan.ScanError(f"reconstruction: daily.parquet holds no row of {record_id}")
        trades = self._table(self._trades, sh1.TRADES_FILE, self._trade_groups, record_id)
        _check_labels(record_id, sh1.DAILY_FILE, daily)
        _check_blocks(record_id, sh1.DAILY_FILE, daily["symbol"])
        if len(trades):
            if list(trades.columns) != list(sh1.TRADES_SCHEMA.names):
                _fail(record_id, "the trades have other columns than the schema of the study")
            _check_labels(record_id, sh1.TRADES_FILE, trades)
            _check_blocks(record_id, sh1.TRADES_FILE, trades["symbol"])
        coins = tuple(sorted(str(symbol) for symbol in daily["symbol"].unique()))
        if coins != self._symbols or set(coins) != set(self._market.bars[timeframe]):
            raise scan.ScanError(
                f"reconstruction: the coins of {record_id} in daily.parquet are not the coins of the reloaded market"
            )
        if len(trades) and not set(trades["symbol"].unique()) <= set(coins):
            raise scan.ScanError(f"reconstruction: a trade of {record_id} belongs to a coin that has no bars")
        parts: dict[str, _CoinSeries] = {}
        for symbol in coins:
            mine = trades[trades["symbol"] == symbol].reset_index(drop=True) if len(trades) else trades
            stored = daily[daily["symbol"] == symbol].reset_index(drop=True)
            parts[symbol] = self._coin(record_id, symbol, mine, stored, rule, delay, baseline)
        days = np.unique(np.concatenate([part.days for part in parts.values()]))
        if type(days) is not np.ndarray or days.dtype != np.int64:
            raise scan.ScanError(f"reconstruction: the days of {record_id} are not a plain array of int64 values")
        values = np.zeros(len(days), dtype=np.float64)
        free = np.zeros(len(days), dtype=np.float64)
        for part in parts.values():
            at = np.searchsorted(days, part.days)
            values[at] += part.net / len(coins)
            free[at] += part.net_free / len(coins)
        centered = scan.centered_series(days, {symbol: part.terms for symbol, part in parts.items()}, len(coins))
        flags = {symbol: dict(self._flags_of(symbol)) for symbol in coins}
        return scan.SeriesBuild(
            coins=coins,
            days=days,
            values=values,
            drift_free=free,
            held_coin_days=sum(len(part.held_days) for part in parts.values()),
            uncovered_coin_days=sum(
                len(np.unique(np.concatenate(list(p.uncovered_days.values())))) for p in parts.values()
            ),
            uncovered_by_kind={
                kind: sum(len(p.uncovered_days[kind]) for p in parts.values()) for kind in scan.GAP_KINDS
            },
            funding_flags={s: f for s, f in flags.items() if f["noInterval"] or f["tooClose"]},
            centered=centered,
            centered_days=days,
        )

    def _coin(
        self,
        record_id: str,
        symbol: str,
        trades: pd.DataFrame,
        stored: pd.DataFrame,
        rule: t1_cells.ExitRule | None,
        delay: int,
        baseline: bool,
    ) -> _CoinSeries:
        where = f"{record_id} {symbol}"
        bars, simple_bar = self._bars_for(symbol, where)
        cost = float(self._market.costs[sh1_declaration.TIMEFRAME][symbol])
        funding = self._market.funding[symbol]
        n = bars.n
        count = len(trades)
        if count and list(trades.columns) != list(sh1.TRADES_SCHEMA.names):
            _fail(where, "the trades have other columns than the schema of the study")
        if count and (np.diff(trades["entryIdx"].to_numpy(dtype=np.int64)) <= 0).any():
            _fail(where, "the trades are not in the order of their entry bars")
        if baseline:
            _check_baseline(where, bars, trades)
        else:
            scan_t1.recheck_exits(where, bars, trades, rule, delay)

        side = np.zeros(n, dtype=np.int64)
        rel = np.ones(n, dtype=np.float64)
        long_cost = np.zeros(n, dtype=np.float64)
        short_cost = np.zeros(n, dtype=np.float64)
        held = np.zeros(n, dtype=bool)
        sign = np.empty(0, dtype=np.int64)
        if count:
            sign = trades["sign"].to_numpy(dtype=np.int64)
            entry = trades["entryIdx"].to_numpy(dtype=np.int64)
            leave = trades["exitIdx"].to_numpy(dtype=np.int64)
            entry_price = trades["entryPrice"].to_numpy(dtype=np.float64)
            exit_price = trades["exitPrice"].to_numpy(dtype=np.float64)
            ended = trades["exitKind"].to_numpy(dtype=object) == t1_cells.KIND_END
            # The stored fields of a trade, rebuilt from the bars and the prices.
            entry_time = bars.open_time[entry]
            if not np.array_equal(trades["entryTime"].to_numpy(dtype=np.int64), entry_time):
                _fail(where, "an entryTime is not the open of its entry bar")
            exit_time = np.where(ended, bars.open_time[leave] + sh1.STEP_MS, bars.open_time[leave])
            if not np.array_equal(trades["exitTime"].to_numpy(dtype=np.int64), exit_time):
                _fail(
                    where,
                    "an exitTime is not the open of its exit bar (the close of the last bar for a trade marked open)",
                )
            gross_rebuilt = sign * np.log(exit_price / entry_price)
            if not scan_t1._agree(trades["gross"].to_numpy(dtype=np.float64), gross_rebuilt):
                _fail(where, "a gross is not the log return of its prices")
            fills = 2.0 - ended.astype(np.float64)
            if not scan_t1._agree(trades["net"].to_numpy(dtype=np.float64), gross_rebuilt - fills * cost):
                _fail(where, "a net is not the gross less the cost of its fills")
            year = entry_time.astype("datetime64[ms]").astype("datetime64[Y]").astype(np.int64) + 1970
            if not np.array_equal(trades["year"].to_numpy(dtype=np.int64), year):
                _fail(where, "a year is not the calendar year of its entry")
            # The held bars. A trade marked open pays its entry only, in every line (the study writes it so).
            span = scan_t1._held_bars(where, bars, trades)
            if (span.length < 1).any():
                _fail(where, "a trade holds no bar")
            begin = bars.open[span.bar]
            begin[span.start] = entry_price
            finish = bars.open[np.minimum(span.bar + 1, n - 1)]
            finish[span.start + span.length - 1] = exit_price
            side[span.bar] = sign[span.trade]
            rel[span.bar] = finish / begin
            held[span.bar] = True
            pays_exit = ~ended
            for value, array in ((1, long_cost), (-1, short_cost)):
                of_side = sign == value
                np.add.at(array, entry[of_side], cost)
                np.add.at(array, leave[of_side & pays_exit], cost)
        log_gross = side * np.log(rel)
        side_cost = long_cost + short_cost
        # The long and short nets go by the sign of the trade, not of the bar: on a flip bar the exit cost of one trade
        # and the entry cost of the other fall on one bar.
        long_net = np.where(side == 1, log_gross, 0.0) - long_cost
        short_net = np.where(side == -1, log_gross, 0.0) - short_cost
        simple_held = np.expm1(np.log(rel))

        # The rebuild must equal the study's own daily rows.
        days, sums = scan._sum_by_day(
            bars.day,
            log_gross,
            side_cost,
            np.ones(n, dtype=np.float64),
            long_net,
            short_net,
            side * simple_held - side_cost,
            side * (simple_held - bars.drift) - side_cost,
            simple_bar,
        )
        gross_sum, cost_sum, bar_count, long_sum, short_sum, term, term_free, simple_sum = sums
        if len(stored) != len(days) or not np.array_equal(stored["day"].to_numpy(dtype=np.int64), days):
            _fail(where, "the days of daily.parquet are not the days of the bars")
        for name, mine in (
            ("bars", bar_count),
            ("gross", gross_sum),
            ("cost", cost_sum),
            ("net", gross_sum - cost_sum),
            ("longNet", long_sum),
            ("shortNet", short_sum),
        ):
            if not scan_t1._agree(stored[name].to_numpy(dtype=np.float64), np.asarray(mine, dtype=np.float64)):
                _fail(where, f"the daily {name} is not what the trades and the bars rebuild")

        # Funding by settlement day: the pull's settlements, checked against what the file stores.
        charge_day = np.empty(0, dtype=np.int64)
        charge = np.empty(0, dtype=np.float64)
        if count:
            charges = scan.settlement_charges(trades, funding)
            per_trade = np.bincount(charges.trade, weights=charges.charge, minlength=count)
            paid_stored = trades["fundingPaid"].to_numpy(dtype=np.float64)
            if not np.isfinite(paid_stored).all():
                _fail(where, "a fundingPaid is not a finite number")
            if not scan_t1._agree(paid_stored, per_trade):
                _fail(where, "a fundingPaid is not what the settlements of the pull give")
            charge_day, charge = charges.time // DAY_MS * DAY_MS, charges.charge
            if charge_day.size and int(charge_day.max()) >= EXPLORE_END_MS:
                _fail(where, "a funding settlement lies on or after the end of exploration")
        paid_days, inverse = np.unique(charge_day, return_inverse=True)
        paid = np.bincount(inverse, weights=charge, minlength=len(paid_days)).astype(np.float64)

        coin_days = np.union1d(days, paid_days)
        net = np.zeros(len(coin_days), dtype=np.float64)
        net_free = np.zeros(len(coin_days), dtype=np.float64)
        simple = np.zeros(len(coin_days), dtype=np.float64)
        at = np.searchsorted(coin_days, days)
        net[at] += term
        net_free[at] += term_free
        simple[at] += simple_sum
        at_paid = np.searchsorted(coin_days, paid_days)
        net[at_paid] -= paid
        net_free[at_paid] -= paid
        return _CoinSeries(
            days=coin_days,
            net=net,
            net_free=net_free,
            held_days=scan._held_days(bars.open_time, held),
            uncovered_days=scan._gap_days(self._gaps_of(symbol), bars.open_time, bars.bar_close, held),
            terms=scan.CoinTerms(days=coin_days, net=net, simple=simple, pbar=float(np.mean(side))),
        )


def series_reader(run_dir: Path, market: scan.Market, rows: Mapping[str, Mapping[str, Any]]) -> LineSeries:
    """The `series_of` of an SH1 run. `market` is the `Market` that `load` returned."""
    return LineSeries(run_dir, market, rows)
