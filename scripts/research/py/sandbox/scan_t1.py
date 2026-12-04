"""How the scan reads study T1 (build brief 30e). SANDBOX, exploration, no claim.

T1 is a per-coin study with exits (the study brief `briefs/T1-time-series-exits-draft4.md`, "What the scan reads"). A
cell is one entry rule with one exit rule on one timeframe, run on each of the ten signal coins. It is not a book study:
every weight is 1, there is no weight column, and the scan applies M1's treatment of `pSign` (a missing `pSign` reads
n/a, no `book` flag). The study writes two hashed artifacts, `trades.parquet` (one row per trade, with the exit and its
levels) and `daily.parquet` (one row per coin and day, for all 675 records). This module rebuilds the series of every
line the scan needs (the cell, its one-bar delay arm and the baseline of its timeframe) from those two files, the bars
and the funding pull, and does nothing else. It changes no condition, no exclusion and not the order of the scan.

`sandbox.scan` imports this module on use (the `reader` of the study's registry entry). `build_series` and
`_coin_days` of the scan cannot rebuild T1's series: they hold a trade up to the bar before `exitIdx`, and an intrabar
exit of T1 holds its exit bar, and T1's bar frame has no flat zero-volume bar, which M1's loader keeps.

What the builder does for a line:

- Reloads the treated bars (`t1_bars.load_coin_bars`: the overlay of the repaired export, the cut at `EXPLORE_END_MS`,
  the drop of flat zero-volume bars), the funding frames, the cost of a side and the reference bars of Amendment 1's gap
  kinds, with the study's own loader (`t1_time_series.load_market`). It refuses any bar or funding row dated at or after
  2025-01-01.
- Holds the trade of each coin on its bars: from `entryIdx` through `exitIdx - 1` for an open-based exit, through
  `exitIdx` for an intrabar exit, and through the last bar for a trade marked open. A held bar returns
  `sign x ln(P_end / P_start)` with `P_start` the open of the bar (the entry price on the entry bar) and `P_end` the
  open of the next bar (the exit price on the last held bar). The cost of a side falls on `entryIdx` and on `exitIdx`.
  THE COST OF A TRADE MARKED OPEN AT THE END (research lead's ruling of 2026-12-04, finding N1 of the review of the
  T1 stack):
  the cell engine charges no exit cost for a trade of `exitKind` `end` (it is never closed), while the baseline controls
  `t1-baseline-<tf>` are scored by M1's `atlas.bar_returns`, which charges the exit side also for a trade marked at the
  end. So every record that is not a baseline pays the entry cost only for an `end` trade, and a baseline record (keyed
  on its record id, `t1_declaration.control_ids()`, not on `exitKind`) pays both sides, as the study writes them. The
  difference is one side's cost per coin per line, and the nulls use the same convention.
- Requires the sums by UTC day of the bar open to equal `bars`, `gross`, `cost` and `net` of `daily.parquet` to the
  study's own tolerance (`CONSISTENCY_REL_TOL`, `CONSISTENCY_ABS_TOL`), the stored entry and exit times to be the opens
  of the bars they name, and the funding of every trade to be what the settlements of the pull give
  (`scan._funding_matches`, the check that M1's builder makes). A failure is a one-line `ScanError` that names the line,
  the coin and the column and shows no value.
- Rechecks every trade against the bars (`recheck_exits`): the stored levels equal the levels recomputed from the entry
  price, the unit and the cell's exit rule, no level is touched before the exit bar, the exit bar touches the level that
  `exitKind` names (a stop or trailing level at equality, a target only when the bar trades beyond it, the stop first on
  a tie, a gap through the stop filling at the open), the exit price is that fill, and a time stop exits at
  `entryIdx + h`. The entry signals and the signal exits are NOT recomputed: they are taken from the file. The recheck
  selects nothing and can only stop the scan.
- Produces the `SeriesBuild` the scan reads: `values` is the sum over the ten coins of 1/N times the coin's net simple
  return of the day (N = 10, a coin with no bar contributing zero, funding by settlement day as in Amendment 1),
  `drift_free` the same with `sign x (exp(r) - 1 - m)` per held bar, `m` the mean of `exp(r) - 1` over all of the coin's
  bars of the timeframe (r open to open, the last bar open to close), the held coin-days and the coin-days inside a gap
  of the funding data (Amendment 1, through `scan.funding_gaps`). The exit bar of an intrabar exit counts as held for
  coverage.

Memory: the bars, the funding frames and the units of the ten coins at three timeframes are loaded once (the real
panel is a few hundred thousand bars per timeframe in all: a few tens of MB). An artifact is read one record at a time
(the study writes one row group per line), and a line costs its own trades (at most about the number of bars of a coin
over two, as rows) and a few arrays of the length of a coin's bars. What the scan keeps per record is two arrays of one
value per day (about 1,800 days, 30 KB) and a few counts. The memory therefore grows with the number of records read
(at most 675) times that, and not with the size of the artifact files.

The config: T1's report prints none (M1's does), so `config_of` reads `config.json` from the run folder when the report
has no Config section. The scan checks it by the run's `configHash` and the dataset fingerprints, like any config.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from r4 import data as r4_data
from sandbox import EXPLORE_END_MS, scan, t1_bars, t1_cells, t1_declaration, t1_signals
from sandbox.bars import DAY_MS, INTERVAL_MS
from sandbox.measures import HOUR_MS
from sandbox.studies import t1_time_series as t1

SCAN_LABEL = "perp"  # the label of a line's figure that the scan reads
CONFIG_FILE = "config.json"
CONFIG_MARK = "## Config"
WEIGHT_COLUMNS = ("weight", "weights", "w")
LEVEL_KINDS = (t1_cells.KIND_STOP, t1_cells.KIND_TRAIL, t1_cells.KIND_TARGET)

__all__ = [
    "SCAN_LABEL",
    "LineSeries",
    "config_of",
    "judged_rows",
    "load",
    "recheck_exits",
    "series_reader",
    "verify_artifacts",
]


def _fail(where: str, what: str) -> NoReturn:
    """The one-line error of the reconstruction: it names the line (and the coin) and the column, and shows no value."""
    raise scan.ScanError(f"reconstruction: {where}: {what}")


# 1. Config, market, artifacts


def config_of(run_dir: Path) -> dict[str, Any]:
    """The config that the run was given: the Config section of its report if it has one, else `config.json`.

    T1's report prints no Config section, so a person copies the config file that was given to the runner into the run
    folder as `config.json` before the scan. Nothing here trusts it: `scan.evaluate_run` checks that the config hashes
    to the run's `configHash` and that the datasets it names have the fingerprints the run logged.

    # CHOICE: the same text as `scan_x1.config_of`, written again so that this reader does not import X1's.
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


def load(config: dict[str, Any], row: Mapping[str, Any]) -> scan.Market:
    """Reload the ten coins of the run with the study's own loader: the treated bars of the three timeframes, the
    cost of a side, the raw funding rows and, per coin, the open of its first perp 1h bar and the close of its last.

    Refuses, with a `ScanError`, a bar that closes after `EXPLORE_END_MS` and a funding row at or after it: the loader
    cuts them already, this is the guard of the reader.
    """
    try:
        t1.parse_config(config)
    except t1.ConfigError as exc:
        raise scan.ScanError(f"the config of the T1 run is refused by the study: {exc}") from exc
    paths = {str(entry["id"]): Path(entry["path"]) for entry in config["datasets"]}
    try:
        market = t1.load_market(paths)
    except (ValueError, OSError, KeyError) as exc:
        raise scan.ScanError(f"the T1 market cannot be reloaded: {type(exc).__name__}: {exc}") from exc
    bars: dict[str, dict[str, pd.DataFrame]] = {}
    for timeframe in t1_bars.TIMEFRAMES:
        step = INTERVAL_MS[timeframe]
        bars[timeframe] = {}
        for symbol, coin in market.items():
            frame = coin.bars[timeframe].frame
            if len(frame) and int(frame["openTime"].iloc[-1]) + step > EXPLORE_END_MS:
                raise scan.ScanError(f"the reloaded {timeframe} bars of {symbol} close after the end of exploration")
            bars[timeframe][symbol] = frame
    for symbol, coin in market.items():
        if len(coin.funding) and int(coin.funding["time"].max()) >= EXPLORE_END_MS:
            raise scan.ScanError(f"the reloaded funding of {symbol} holds a row at or after the end of exploration")
    return scan.Market(
        bars=bars,
        costs={timeframe: {symbol: t1.cost_of(symbol) for symbol in market} for timeframe in bars},
        funding={symbol: coin.funding for symbol, coin in market.items()},
        hour_span={
            symbol: (
                int(coin.bars["1h"].frame["openTime"].iloc[0]),
                int(coin.bars["1h"].frame["openTime"].iloc[-1]) + HOUR_MS,
            )
            for symbol, coin in market.items()
        },
    )


def _refuse_weights(path: Path) -> None:
    """A `trades.parquet` that has a weight column is not T1's (every T1 weight is 1, the reader holds no weight code),
    and one with other columns than the study's schema is not its file."""
    names = list(pq.ParquetFile(path).schema_arrow.names)
    if any(name.lower() in WEIGHT_COLUMNS for name in names):
        raise scan.ScanError(
            f"{t1.TRADES_FILE} holds a weight column: a T1 trade has weight 1 and the file stores none"
        )
    if names != list(t1.TRADES_SCHEMA.names):
        raise scan.ScanError(f"{t1.TRADES_FILE} holds other columns than the schema of the study")


def verify_artifacts(run_dir: Path, run: scan.RunPick) -> list[dict[str, Any]]:
    """Check `result.json` against the run log and every artifact against its hash, as `scan.verify_artifacts` does,
    require the two artifacts of T1, and refuse a `trades.parquet` that has a weight column.

    # CHOICE: `scan.verify_artifacts` names M1's `DAILY_FILE` and `TRADES_FILE`, whose names T1 shares, but its body may
    # not be edited under build brief 30e and it does not read the schema. This is the same check (the same messages
    # and order) with the required names of T1 and the schema check. A test compares the two on the same fixtures.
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
    for name in t1.ARTIFACT_FILES:
        if name not in listed:
            raise scan.ScanError(f"run {run.run_id} lists no artifact {name}")
    _refuse_weights(run_dir / t1.TRADES_FILE)
    return checked


def _has_figure(row: Mapping[str, Any]) -> bool:
    """A line has a figure when its segment holds a net: every T1 line that was scored has one."""
    return any(fig.get("label") == t1.SEGMENT_LABEL and fig.get("net") is not None for fig in row.get("figures", []))


def judged_rows(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """The rows as `scan._judge_cell` reads them: a line with a figure keeps it, with the label the scan reads.

    A cell with no figure keeps an empty list of figures (the scan then calls it ineligible: it holds no segment). Any
    other line with no figure is left out: a delay arm with no figure is an arm the run does not hold, so item 3 fails
    for its cell. `pSign` stays in the `extra` of the figure, where the study writes it, and `scan.item_5` reads it as
    it does for M1.
    """
    cell_ids = frozenset(t1_declaration.cell_id(cell) for cell in t1_declaration.expand_cells())
    out: dict[str, Mapping[str, Any]] = {}
    for record_id, row in rows.items():
        if _has_figure(row):
            figures = [{**fig, "label": SCAN_LABEL} for fig in row["figures"] if fig.get("label") == t1.SEGMENT_LABEL]
            out[record_id] = {**row, "figures": figures}
        elif record_id in cell_ids:
            out[record_id] = {**row, "figures": []}
    return out


# 2. One coin's bars and one trade table


@dataclass(frozen=True, eq=False)
class _Bars:
    """One coin's treated bars at one timeframe, as arrays, with what the series needs of them.

    `drift` is `m` of the series: the mean of `exp(r) - 1` over all of the coin's bars, r the log return open to open
    and, for the last bar, open to close. `bar_close` is the close of a bar for the funding gaps: the next open, or one
    step after its own open when bars are missing (Amendment 1, A1.1).
    """

    open_time: np.ndarray
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    unit: np.ndarray
    drift: float
    bar_close: np.ndarray
    day: np.ndarray

    @property
    def n(self) -> int:
        return len(self.open)


def _bars_of(frame: pd.DataFrame, step: int) -> _Bars:
    """The arrays of a treated frame.

    # CHOICE: the three lines of `r` and the mean, and the four of `bar_close`, are `scan._coin_days`'s inline text
    # (they have no name to import, and the brief asks for the same `m`). A test ties them to `_coin_days` on a coin
    # with a trade held on every bar, where the net less the drift-free net of a day is its bars times m.
    """
    open_time = frame["openTime"].to_numpy(dtype=np.int64)
    o, h, lo, c = (frame[name].to_numpy(dtype=np.float64) for name in ("open", "high", "low", "close"))
    r = np.empty(len(o), dtype=np.float64)
    r[:-1] = np.log(o[1:] / o[:-1])
    r[-1] = np.log(c[-1] / o[-1])
    bar_close = np.empty(len(o), dtype=np.int64)
    bar_close[:-1] = np.minimum(open_time[1:], open_time[:-1] + step)
    bar_close[-1] = open_time[-1] + step
    return _Bars(
        open_time=open_time,
        open=o,
        high=h,
        low=lo,
        close=c,
        unit=t1_signals.unit(h, lo, c),
        drift=float(np.mean(np.expm1(r))),
        bar_close=bar_close,
        day=open_time // DAY_MS * DAY_MS,
    )


@dataclass(frozen=True, eq=False)
class _Held:
    """The bars that the trades of one coin hold, laid end to end: for the element `i`, `trade[i]` is its trade,
    `pos[i]` its position in the trade and `bar[i]` its bar. `length` is the number of bars each trade holds and `last`
    the last of them (the engine's `last_held`)."""

    trade: np.ndarray
    pos: np.ndarray
    bar: np.ndarray
    start: np.ndarray
    length: np.ndarray
    last: np.ndarray


def _held_bars(where: str, bars: _Bars, trades: pd.DataFrame) -> _Held:
    """The bars each trade holds: `entryIdx` through `exitIdx - 1` for an open-based exit, through `exitIdx` for an
    intrabar exit and for a trade marked open (study brief, "What the scan reads")."""
    entry = trades["entryIdx"].to_numpy(dtype=np.int64)
    leave = trades["exitIdx"].to_numpy(dtype=np.int64)
    inside = trades["intrabar"].to_numpy(dtype=bool)
    ended = trades["exitKind"].to_numpy(dtype=object) == t1_cells.KIND_END
    last = np.where(inside | ended, leave, leave - 1)
    length = last - entry + 1
    if (entry < 0).any() or (last >= bars.n).any() or (length < 0).any():
        _fail(where, "a trade holds a bar outside the bars")
    start = np.cumsum(length) - length
    trade = np.repeat(np.arange(len(entry)), length)
    pos = np.arange(int(length.sum())) - np.repeat(start, length)
    return _Held(trade=trade, pos=pos, bar=entry[trade] + pos, start=start, length=length, last=last)


def recheck_exits(where: str, bars: _Bars, trades: pd.DataFrame, rule: t1_cells.ExitRule | None, delay: int) -> None:
    """Recheck every trade of one coin against the bars (study brief, "What the scan reads", "The exit recheck").

    `rule` is the cell's exit rule, or None for a baseline control (whose trades carry no level: M1's trades, with a
    signal exit or a mark at the end). Checked: the entry (`entryIdx` is the signal bar plus one plus the delay, the
    entry price is that bar's open, the unit is the ATR of the signal bar); the kinds the rule allows; the stored levels
    equal the levels recomputed from the entry price, the unit and the rule within the study's tolerance (the trailing
    level at the last bar the trade held); no level is touched before the exit bar (a stop or trailing level at equality
    or by a gap at the open, a target only when the bar trades beyond it); the exit bar of an intrabar exit touches what
    `exitKind` names, the stop first on a tie, and the exit price is that fill (the open on a gap through the stop, else
    the level); an open-based exit fills at its bar's open and a time stop exits at `entryIdx + h`; a trade marked open
    is the last trade, ends on the last bar at its close; trades do not overlap. Signals are not recomputed: the entry
    and the signal exits are taken from the file. Raises `scan.ScanError` and returns nothing otherwise.

    # CHOICE: the unit of a trade is rechecked against the ATR of the signal bar (`t1_signals.unit`, the function the
    # study calls), and `entryIdx == signalIdx + 1 + delay` is required. Neither is a signal: both follow from bars.
    # CHOICE: the tolerance of every comparison of a price or a level is `np.allclose` with the study's own constants.
    # CHOICE: a touch is judged on the stored stop and target levels (checked against the recomputed ones first), and on
    # the recomputed trailing levels with the engine's own order of operations (`best - sign * (trail * unit)`), so the
    # builder and the engine cannot disagree on a tie by rounding.
    """
    count = len(trades)
    if count == 0:
        return

    def close(stored: np.ndarray, expected: np.ndarray) -> bool:
        return bool(
            np.allclose(stored, expected, rtol=t1.CONSISTENCY_REL_TOL, atol=t1.CONSISTENCY_ABS_TOL, equal_nan=False)
        )

    sign = trades["sign"].to_numpy(dtype=np.int64)
    signal_bar = trades["signalIdx"].to_numpy(dtype=np.int64)
    entry = trades["entryIdx"].to_numpy(dtype=np.int64)
    leave = trades["exitIdx"].to_numpy(dtype=np.int64)
    entry_price = trades["entryPrice"].to_numpy(dtype=np.float64)
    exit_price = trades["exitPrice"].to_numpy(dtype=np.float64)
    unit = trades["unit"].to_numpy(dtype=np.float64)
    kind = trades["exitKind"].to_numpy(dtype=object)
    inside = trades["intrabar"].to_numpy(dtype=bool)
    stop_level = trades["stopLevel"].to_numpy(dtype=np.float64)
    target_level = trades["targetLevel"].to_numpy(dtype=np.float64)
    exit_signal = trades["exitSignalIdx"].to_numpy(dtype=np.int64)
    marked = trades["markedOpen"].to_numpy(dtype=bool)
    n = bars.n

    # Shape of the table.
    if not np.isin(kind, t1_cells.EXIT_KINDS).all():
        _fail(where, "an exitKind is not one of the kinds of the engine")
    ended = kind == t1_cells.KIND_END
    if not np.isin(sign, (-1, 1)).all() or (entry < 0).any() or (leave < entry).any() or (leave >= n).any():
        _fail(where, "a trade has a side that is neither long nor short, or a bar outside the bars")
    if not np.array_equal(marked, ended):
        _fail(where, "markedOpen is not the trades of kind end")
    if not np.array_equal(inside, np.isin(kind, LEVEL_KINDS)):
        _fail(where, "intrabar is not the trades that a stop, a trailing stop or a target ended")
    if (signal_bar < 0).any() or not np.array_equal(entry, signal_bar + 1 + delay):
        _fail(where, "entryIdx is not the signal bar plus one plus the delay")
    if not close(entry_price, bars.open[entry]):
        _fail(where, "an entryPrice is not the open of its entry bar")
    if (np.diff(entry) <= 0).any():
        _fail(where, "the trades are not in the order of their entry bars")
    if ended.any() and (np.flatnonzero(ended) != count - 1).any():
        _fail(where, "a trade marked open is not the last trade of the coin")
    if ended.any() and (
        (leave[ended] != n - 1).any() or not close(exit_price[ended], np.full(int(ended.sum()), bars.close[-1]))
    ):
        _fail(where, "a trade marked open does not end on the last bar at its close")
    signalled = kind == t1_cells.KIND_SIGNAL
    if not np.array_equal(exit_signal, np.where(signalled, leave - 1 - delay, -1)):
        _fail(where, "exitSignalIdx does not name the signal bar of a signal exit, or names one for another exit")
    if (signalled & (leave - 1 - delay < entry)).any():
        _fail(where, "a signal exit has a signal bar before the entry bar")
    opened = ~inside & ~ended  # an open-based exit fills at the open of its bar
    if (inside & (leave < entry)).any() or (opened & (leave <= entry)).any():
        _fail(where, "a trade exits on or before its entry bar")
    if not close(exit_price[opened], bars.open[leave[opened]]):
        _fail(where, "an exitPrice of an open-based exit is not the open of its exit bar")
    last_bar = np.where(inside | ended, leave, leave - 1)
    if count > 1 and (last_bar[:-1] >= entry[1:]).any():
        _fail(where, "two trades of the coin hold the same bar")

    if rule is None:
        # A baseline control: M1's trades, no level, no unit, a signal exit or a mark at the end.
        if (kind[~ended] != t1_cells.KIND_SIGNAL).any() or inside.any():
            _fail(where, "a baseline trade has an exit other than a signal exit or the end of the data")
        if not (np.isnan(unit).all() and np.isnan(stop_level).all() and np.isnan(target_level).all()):
            _fail(where, "a baseline trade carries a unit or a level")
        return

    # The kinds the rule allows, and the time stop.
    allowed = [t1_cells.KIND_END]
    allowed += [t1_cells.KIND_STOP] if rule.stop is not None else []
    allowed += [t1_cells.KIND_TRAIL] if rule.trail is not None else []
    allowed += [t1_cells.KIND_TARGET] if rule.target is not None else []
    allowed += [t1_cells.KIND_TIME] if rule.time is not None else []
    allowed += [t1_cells.KIND_SIGNAL] if rule.signal else []
    if not np.isin(kind, allowed).all():
        _fail(where, "an exitKind is not one the exit rule of the cell has")
    if rule.time is not None:
        timed = kind == t1_cells.KIND_TIME
        if (leave[timed] != entry[timed] + rule.time).any():
            _fail(where, "a time stop does not exit at entryIdx plus the bars of the stop")
        if (leave > entry + rule.time).any() or (inside & (leave >= entry + rule.time)).any():
            _fail(where, "a trade outlives its time stop")
        if (ended & (entry + rule.time <= n - 1)).any():
            _fail(where, "a trade is marked open although its time stop falls inside the data")

    # The unit is the ATR of the signal bar, fixed at the entry.
    if not np.isfinite(unit).all() or (unit < 0.0).any() or not close(unit, bars.unit[signal_bar]):
        _fail(where, "a unit is not the ATR of its signal bar")

    # The stored levels.
    has_levels = rule.stop is not None or rule.trail is not None or rule.target is not None
    if rule.stop is not None:
        if not close(stop_level, entry_price - sign * (rule.stop * unit)):
            _fail(where, "a stopLevel is not the entry price less the stop distance")
    elif rule.trail is None and not np.isnan(stop_level).all():
        _fail(where, "a stopLevel is stored for an exit rule that has no stop")
    if rule.target is not None:
        if not close(target_level, entry_price + sign * (rule.target * unit)):
            _fail(where, "a targetLevel is not the entry price plus the target distance")
    elif not np.isnan(target_level).all():
        _fail(where, "a targetLevel is stored for an exit rule that has no target")
    if not has_levels:
        return

    # The levels bar by bar over the bars each trade holds.
    held = _held_bars(where, bars, trades)
    trade, pos, bar = held.trade, held.pos, held.bar
    side = sign[trade]
    o, h, lo = bars.open[bar], bars.high[bar], bars.low[bar]
    adverse = np.where(side == 1, lo, h)
    favourable = np.where(side == 1, h, lo)
    event = np.zeros(len(bar), dtype=bool)
    level = np.full(len(bar), np.nan)
    stop_event = np.zeros(len(bar), dtype=bool)
    gap = np.zeros(len(bar), dtype=bool)
    if rule.stop is not None or rule.trail is not None:
        if rule.stop is not None:
            level = stop_level[trade]
        else:
            # The best price since the entry through the previous bar, starting at the entry price: the running maximum
            # of the highs of a long and, as the running maximum of the negated lows, the running minimum of a short.
            scaled = side * favourable
            previous = np.empty(len(bar), dtype=np.float64)
            previous[1:] = scaled[:-1]
            first = pos == 0
            previous[first] = (sign * entry_price)[trade][first]
            best = side * pd.Series(previous).groupby(trade).cummax().to_numpy()
            level = best - side * (rule.trail * unit[trade])
        gap = (pos > 0) & np.where(side == 1, o <= level, o >= level)
        stop_event = gap | np.where(side == 1, adverse <= level, adverse >= level)
        event |= stop_event
    target_event = np.zeros(len(bar), dtype=bool)
    if rule.target is not None:
        target = target_level[trade]
        target_event = np.where(side == 1, favourable > target, favourable < target)
        event |= target_event

    ends = held.start + held.length - 1
    if (held.length < 1).any():
        _fail(where, "a trade holds no bar")
    is_last = np.zeros(len(bar), dtype=bool)
    is_last[ends] = True
    exits_here = is_last & inside[trade]
    if (event & ~exits_here).any():
        _fail(where, "a level is touched before the exit bar of a trade")

    if rule.trail is not None and not close(stop_level, level[ends]):
        _fail(where, "a stopLevel is not the trailing level at the last bar the trade held")
    for name, wanted, kinds in (
        ("stop", rule.stop is not None, (t1_cells.KIND_STOP,)),
        ("trailing stop", rule.trail is not None, (t1_cells.KIND_TRAIL,)),
    ):
        if not wanted:
            continue
        mine = np.isin(kind, kinds)
        at = ends[mine]
        if not stop_event[at].all():
            _fail(where, f"the exit bar of a {name} exit does not touch the level")
        price = np.where(gap[at], o[at], level[at])
        if not close(exit_price[mine], price):
            _fail(where, f"an exitPrice of a {name} exit is not the fill of the level (the open on a gap)")
    if rule.target is not None:
        mine = kind == t1_cells.KIND_TARGET
        at = ends[mine]
        if stop_event[at].any() or not target_event[at].all():
            _fail(where, "the exit bar of a target exit does not trade beyond the target, or touches the stop first")
        if not close(exit_price[mine], target_level[mine]):
            _fail(where, "an exitPrice of a target exit is not the target level")


def _agree(stored: np.ndarray, rebuilt: np.ndarray) -> bool:
    """The study's own comparison of a stored figure with its rebuild (`t1_time_series.check_line`)."""
    return bool(np.allclose(stored, rebuilt, rtol=t1.CONSISTENCY_REL_TOL, atol=t1.CONSISTENCY_ABS_TOL))


@dataclass(frozen=True, eq=False)
class _CoinLine:
    """One coin on one line: its days, net and drift-free net per day, the days it holds a bar and the days of those
    that lie inside a gap of its funding data, by kind of gap."""

    days: np.ndarray
    net: np.ndarray
    net_free: np.ndarray
    held_days: np.ndarray
    uncovered_days: dict[str, np.ndarray]


class LineSeries:
    """`series_of(record_id, timeframe)` for a T1 run: the series of a cell, a delay arm or a baseline."""

    def __init__(self, run_dir: Path, market: scan.Market, rows: Mapping[str, Mapping[str, Any]]) -> None:
        self._market = market
        self._symbols = tuple(sorted(market.funding))
        try:
            self._trades = pq.ParquetFile(run_dir / t1.TRADES_FILE)
            self._daily = pq.ParquetFile(run_dir / t1.DAILY_FILE)
        except OSError as exc:
            raise scan.ScanError(f"reconstruction: an artifact of the run is unreadable: {exc}") from exc
        _refuse_weights(run_dir / t1.TRADES_FILE)
        if list(self._daily.schema_arrow.names) != list(t1.DAILY_SCHEMA.names):
            raise scan.ScanError(f"reconstruction: {t1.DAILY_FILE} holds other columns than the schema of the study")
        self._trade_groups = self._groups(self._trades, t1.TRADES_FILE)
        self._daily_groups = self._groups(self._daily, t1.DAILY_FILE)
        with_figure = {record_id for record_id, row in rows.items() if _has_figure(row)}
        in_daily = set(self._daily_groups)
        if in_daily != with_figure:
            raise scan.ScanError(
                f"reconstruction: daily.parquet holds rows for {len(in_daily - with_figure)} line(s) that the run log "
                f"gives no figure, and none for {len(with_figure - in_daily)} line(s) that it does"
            )
        if not set(self._trade_groups) <= in_daily:
            raise scan.ScanError("reconstruction: trades.parquet holds a line that daily.parquet does not")
        self._bars: dict[tuple[str, str], _Bars] = {}
        self._gaps: dict[str, list[scan.Gap]] = {}
        self._flags: dict[str, dict[str, int]] = {}
        self._built: dict[str, scan.SeriesBuild] = {}

    @staticmethod
    def _groups(file: pq.ParquetFile, name: str) -> dict[str, list[int]]:
        """The row groups of each record id of a file the study wrote (every group holds one record id)."""
        meta = file.metadata
        column = file.schema_arrow.get_field_index("recordId")
        out: dict[str, list[int]] = {}
        for g in range(meta.num_row_groups):
            stats = meta.row_group(g).column(column).statistics
            if stats is None or stats.min != stats.max:
                raise scan.ScanError(f"reconstruction: a row group of {name} does not hold exactly one record id")
            out.setdefault(str(stats.min), []).append(g)
        return out

    def __call__(self, record_id: str, timeframe: str) -> scan.SeriesBuild:
        if record_id not in self._built:
            self._built[record_id] = self._build(record_id, timeframe)
        return self._built[record_id]

    def _table(self, file: pq.ParquetFile, groups: Mapping[str, list[int]], record_id: str) -> pd.DataFrame:
        found = groups.get(record_id)
        if not found:
            return pd.DataFrame()
        return file.read_row_groups(found).to_pandas()

    def _bars_for(self, timeframe: str, symbol: str) -> _Bars:
        key = (timeframe, symbol)
        if key not in self._bars:
            self._bars[key] = _bars_of(self._market.bars[timeframe][symbol], INTERVAL_MS[timeframe])
        return self._bars[key]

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
        try:
            traits = t1.traits_of(record_id)
        except t1_declaration.DeclarationError:
            raise scan.ScanError(f"reconstruction: the scan reads no series of {record_id}") from None
        if traits.timeframe != timeframe or timeframe not in self._market.bars:
            raise scan.ScanError(f"reconstruction: {record_id} has no series on the timeframe {timeframe}")
        daily = self._table(self._daily, self._daily_groups, record_id)
        if daily.empty:
            raise scan.ScanError(f"reconstruction: daily.parquet holds no row of {record_id}")
        trades = self._table(self._trades, self._trade_groups, record_id)
        coins = tuple(sorted(str(symbol) for symbol in daily["symbol"].unique()))
        if coins != self._symbols or set(coins) != set(self._market.bars[timeframe]):
            raise scan.ScanError(
                f"reconstruction: the coins of {record_id} in daily.parquet are not the coins of the reloaded market"
            )
        if len(trades) and not set(trades["symbol"].unique()) <= set(coins):
            raise scan.ScanError(f"reconstruction: a trade of {record_id} belongs to a coin that has no bars")
        rule = None if traits.control else t1_cells.exit_rule(t1_declaration.parse_cell_id(record_id).exit)
        parts: dict[str, _CoinLine] = {}
        for symbol in coins:
            mine = trades[trades["symbol"] == symbol].reset_index(drop=True) if len(trades) else trades
            stored = daily[daily["symbol"] == symbol].reset_index(drop=True)
            parts[symbol] = self._coin(record_id, symbol, timeframe, mine, stored, rule, traits.delay, traits.control)
        days = np.unique(np.concatenate([part.days for part in parts.values()]))
        values = np.zeros(len(days), dtype=np.float64)
        free = np.zeros(len(days), dtype=np.float64)
        for part in parts.values():
            at = np.searchsorted(days, part.days)
            values[at] += part.net / len(coins)
            free[at] += part.net_free / len(coins)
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
        )

    def _coin(
        self,
        record_id: str,
        symbol: str,
        timeframe: str,
        trades: pd.DataFrame,
        stored: pd.DataFrame,
        rule: t1_cells.ExitRule | None,
        delay: int,
        control: bool,
    ) -> _CoinLine:
        where = f"{record_id} {symbol}"
        bars = self._bars_for(timeframe, symbol)
        cost = float(self._market.costs[timeframe][symbol])
        funding = self._market.funding[symbol]
        step = INTERVAL_MS[timeframe]
        n = bars.n
        if len(trades) and list(trades.columns) != list(t1.TRADES_SCHEMA.names):
            _fail(where, "the trades have other columns than the schema of the study")
        recheck_exits(where, bars, trades, rule, delay)

        side = np.zeros(n, dtype=np.int64)
        rel = np.ones(n, dtype=np.float64)
        side_cost = np.zeros(n, dtype=np.float64)
        held = np.zeros(n, dtype=bool)
        if len(trades):
            sign = trades["sign"].to_numpy(dtype=np.int64)
            entry = trades["entryIdx"].to_numpy(dtype=np.int64)
            leave = trades["exitIdx"].to_numpy(dtype=np.int64)
            ended = trades["exitKind"].to_numpy(dtype=object) == t1_cells.KIND_END
            span = _held_bars(where, bars, trades)
            begin = bars.open[span.bar]
            begin[span.start[span.length > 0]] = trades["entryPrice"].to_numpy(dtype=np.float64)[span.length > 0]
            finish = bars.open[np.minimum(span.bar + 1, n - 1)]
            ends = span.start + span.length - 1
            finish[ends] = trades["exitPrice"].to_numpy(dtype=np.float64)
            side[span.bar] = sign[span.trade]
            rel[span.bar] = finish / begin
            held[span.bar] = True
            # `end` pays its entry only in a cell and both sides in a baseline (module docstring).
            pays_exit = ~ended | control
            np.add.at(side_cost, entry, cost)
            np.add.at(side_cost, leave[pays_exit], cost)
            # The funding is the pull's: the stored times must be the opens of the bars the indices name.
            if not np.array_equal(trades["entryTime"].to_numpy(dtype=np.int64), bars.open_time[entry]):
                _fail(where, "an entryTime is not the open of its entry bar")
            exit_time = np.where(ended, bars.open_time[leave] + step, bars.open_time[leave])
            if not np.array_equal(trades["exitTime"].to_numpy(dtype=np.int64), exit_time):
                _fail(
                    where,
                    "an exitTime is not the open of its exit bar (the close of the last bar for a trade marked open)",
                )
        gross = side * np.log(rel)

        # The rebuild must equal the study's own daily rows: bars, gross, cost and net by day.
        days, (gross_sum, cost_sum, bar_count) = scan._sum_by_day(
            bars.day, gross, side_cost, np.ones(n, dtype=np.float64)
        )
        if len(stored) != len(days) or not np.array_equal(stored["day"].to_numpy(dtype=np.int64), days):
            _fail(where, "the days of daily.parquet are not the days of the bars")
        for name, mine in (
            ("bars", bar_count),
            ("gross", gross_sum),
            ("cost", cost_sum),
            ("net", gross_sum - cost_sum),
        ):
            if not _agree(stored[name].to_numpy(dtype=np.float64), np.asarray(mine, dtype=np.float64)):
                _fail(where, f"the daily {name} is not what the trades and the bars rebuild")

        # Funding by settlement day: the pull's settlements, checked against what the file stores.
        charge_day = np.empty(0, dtype=np.int64)
        charge = np.empty(0, dtype=np.float64)
        if len(trades):
            charges = scan._funding_matches(trades, funding, record_id, symbol)
            charge_day, charge = charges.time // DAY_MS * DAY_MS, charges.charge
        paid_days, inverse = np.unique(charge_day, return_inverse=True)
        paid = np.bincount(inverse, weights=charge, minlength=len(paid_days)).astype(np.float64)

        simple = np.expm1(np.log(rel))
        _, (term, term_free) = scan._sum_by_day(
            bars.day, side * simple - side_cost, side * (simple - bars.drift) - side_cost
        )
        coin_days = np.union1d(days, paid_days)
        net = np.zeros(len(coin_days), dtype=np.float64)
        net_free = np.zeros(len(coin_days), dtype=np.float64)
        at = np.searchsorted(coin_days, days)
        net[at] += term
        net_free[at] += term_free
        at_paid = np.searchsorted(coin_days, paid_days)
        net[at_paid] -= paid
        net_free[at_paid] -= paid
        return _CoinLine(
            coin_days,
            net,
            net_free,
            scan._held_days(bars.open_time, held),
            scan._gap_days(self._gaps_of(symbol), bars.open_time, bars.bar_close, held),
        )


def series_reader(run_dir: Path, market: scan.Market, rows: Mapping[str, Mapping[str, Any]]) -> LineSeries:
    """The `series_of` of a T1 run. `market` is the `Market` that `load` returned."""
    return LineSeries(run_dir, market, rows)
