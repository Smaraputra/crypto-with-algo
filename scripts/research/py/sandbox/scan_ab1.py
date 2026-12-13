"""How the scan reads study AB1 (build brief 37i). SANDBOX, exploration, no claim.

AB1 writes T1's two artifacts, `trades.parquet` and `daily.parquet`, in T1's schemas, with T1's exits and T1's cell
engine, so the scan reads an AB1 run as it reads a T1 run: this module is `sandbox.scan_t1` with AB1's ids and AB1's
config, and nothing else. The ids (`ab1-<entry>-<exit>-<tf>-f-d<delay>` and `ab1-baseline-<tf>`) and the config (five
datasets and the seeds, checked by the study's own `parse_config`) are AB1's. The series builder, the exit recheck, the
artifact check and the config reader are T1's reader, imported and not copied: the only method of T1's `LineSeries` that
names T1's declaration is `_build`, and it is overridden with three names replaced. The entry signals are taken from
`trades.parquet` and not recomputed, so this reader opens no file of the `um-1m` pull: it reloads the bars and the
funding with T1's loader, which reads the `um-1h`, `um-1d` and `um-funding` pulls and the export and nothing else, and
which gives the same treated bars and funding rows as AB1's own loader (both call `t1_bars`).

The reader changes no condition, no exclusion and not the order of the scan. It judges nothing and selects nothing: it
only rebuilds the series of the lines that the study stored.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from sandbox import EXPLORE_END_MS, ab1_declaration, scan, scan_t1, t1_bars, t1_cells
from sandbox.bars import INTERVAL_MS
from sandbox.measures import HOUR_MS

# Every name taken from `sandbox.scan_t1`, unchanged and never copied: `SCAN_LABEL`, `config_of`, `verify_artifacts`,
# `_has_figure`, `_CoinLine`, and the class `LineSeries` (as the base class `scan_t1.LineSeries`: its `__init__`,
# `__call__`, `_groups`, `_table`, `_bars_for`, `_gaps_of`, `_flags_of` and `_coin` run unchanged, and through them
# `_bars_of`, `_held_bars` and `recheck_exits`).
# CHOICE: `_CoinLine` is not in the list of build brief 37i. The unchanged text of T1's `_build` annotates a local
# variable with it (`parts: dict[str, _CoinLine]`), and the linter reports a name that is not defined.
from sandbox.scan_t1 import SCAN_LABEL, _CoinLine, _has_figure, config_of, verify_artifacts
from sandbox.studies import ab1_absorption_retest as study
from sandbox.studies import t1_time_series as t1_study

__all__ = [
    "SCAN_LABEL",
    "LineSeries",
    "config_of",
    "judged_rows",
    "load",
    "series_reader",
    "verify_artifacts",
]


# 1. Market


def load(config: dict[str, Any], row: Mapping[str, Any]) -> scan.Market:
    """Reload the ten coins of the run with T1's loader: the treated bars of the three timeframes, the cost of a side,
    the raw funding rows and, per coin, the open of its first perp 1h bar and the close of its last.

    T1's `load` with two changes. The config is checked by AB1's `parse_config` (five datasets, AB1's seeds), and a
    `study.ConfigError` becomes the same `ScanError` text with "AB1" for "T1". The market is reloaded by
    `t1_study.load_market(paths)` on the paths of the config: it reads the `um-1h`, `um-1d` and `um-funding` pulls and
    the export and nothing else, so the folder of `um-1m` is never opened.

    Refuses, with a `ScanError`, a bar that closes after `EXPLORE_END_MS` and a funding row at or after it: the loader
    cuts them already, this is the guard of the reader.

    # CHOICE: the loader is T1's and not AB1's `load_market`, as build brief 37i says: AB1's loader reads the minutes
    # of `um-1m` to build profiles that the scan does not use. It gives the same bars and funding rows (a test ties the
    # two). It does not repeat AB1's refusal of a pull that lists a period at or after the end of history, nor its
    # refusal of a coin with no minutes: the bar and funding guards below still hold.
    """
    try:
        study.parse_config(config)
    except study.ConfigError as exc:
        raise scan.ScanError(f"the config of the AB1 run is refused by the study: {exc}") from exc
    paths = {str(entry["id"]): Path(entry["path"]) for entry in config["datasets"]}
    try:
        market = t1_study.load_market(paths)
    except (ValueError, OSError, KeyError) as exc:
        raise scan.ScanError(f"the AB1 market cannot be reloaded: {type(exc).__name__}: {exc}") from exc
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
        costs={timeframe: {symbol: study.cost_of(symbol) for symbol in market} for timeframe in bars},
        funding={symbol: coin.funding for symbol, coin in market.items()},
        hour_span={
            symbol: (
                int(coin.bars["1h"].frame["openTime"].iloc[0]),
                int(coin.bars["1h"].frame["openTime"].iloc[-1]) + HOUR_MS,
            )
            for symbol, coin in market.items()
        },
    )


# 2. Judged rows


def judged_rows(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """The rows as `scan._judge_cell` reads them: a line with a figure keeps it, with the label the scan reads.

    T1's `judged_rows` with the cell ids of `ab1_declaration.expand_cells()`. A cell with no figure keeps an empty list
    of figures (the scan then calls it ineligible: it holds no segment). Any other line with no figure is left out: a
    delay arm with no figure is an arm the run does not hold, so item 3 fails for its cell. `pSign` stays in the `extra`
    of the figure, where the study writes it, and `scan.item_5` reads it as it does for M1.
    """
    cell_ids = frozenset(ab1_declaration.cell_id(cell) for cell in ab1_declaration.expand_cells())
    out: dict[str, Mapping[str, Any]] = {}
    for record_id, row in rows.items():
        if _has_figure(row):
            figures = [
                {**fig, "label": SCAN_LABEL} for fig in row["figures"] if fig.get("label") == t1_study.SEGMENT_LABEL
            ]
            out[record_id] = {**row, "figures": figures}
        elif record_id in cell_ids:
            out[record_id] = {**row, "figures": []}
    return out


# 3. The series of a line


class LineSeries(scan_t1.LineSeries):
    """`series_of(record_id, timeframe)` for an AB1 run: the series of a cell, a delay arm or a baseline.

    T1's `LineSeries` with one method overridden, `_build`: its text is T1's `_build` with exactly three names
    replaced, `t1.traits_of` by `study.traits_of`, `t1_declaration.DeclarationError` by
    `ab1_declaration.DeclarationError` and `t1_declaration.parse_cell_id` by `ab1_declaration.parse_cell_id`. A test
    compares the two texts.
    """

    def _build(self, record_id: str, timeframe: str) -> scan.SeriesBuild:
        """T1's `_build` with exactly three names replaced (`t1.traits_of`, `t1_declaration.DeclarationError` and
        `t1_declaration.parse_cell_id`, see the class). Nothing else of its text changes."""
        try:
            traits = study.traits_of(record_id)
        except ab1_declaration.DeclarationError:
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
        rule = None if traits.control else t1_cells.exit_rule(ab1_declaration.parse_cell_id(record_id).exit)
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


def series_reader(run_dir: Path, market: scan.Market, rows: Mapping[str, Mapping[str, Any]]) -> LineSeries:
    """The `series_of` of an AB1 run. `market` is the `Market` that `load` returned."""
    return LineSeries(run_dir, market, rows)
