"""Study M1, run A: an atlas of trend and momentum episodes. SANDBOX, exploration, no claim.

The signal coins: their perp bars, and their spot bars from before each perp existed. The bars come from the
pulled folders (`um-1h`, `um-1d`, `spot-1h`, `spot-1d`), and wherever the research export holds a perp bar for the
same time, the export's repaired bar replaces the pulled one. Spot bars come from the pulls only: the export's
spot starts after every coin's first perp bar, so it never reaches a spot era. The perp funding comes from the
pulled `um-funding` folder. The 4h bars are built from the 1h bars.
Each coin's spot era ends at the earlier of its first perp bar and the `perp_start` of the config (its listing
time, with the source in `perp_start_source`), so the months between a listing and the first pulled bar belong to
neither era. A coin is tested in an era and timeframe only with at least `MIN_SEGMENT_BARS` bars there.
Rules and figures follow study brief M1 and its clarifications 1 to 29. `sandbox.runner` runs the study.
Every bar and every funding row ends before `EXPLORE_END` (2025-01-01 00:00 UTC): the span from there to the end of
history is sealed (owner, 2026-12-02) and is neither read nor summarised here.
Look at the inputs first, from `scripts/research/py`. `preflight` prints counts of the loaded bars and the segment
table. It makes no surrogate draw and computes no return, position or episode:

    python -m sandbox.studies.m1_atlas preflight --config CONFIG.json

Its block after the overlay counts lists the spot bars whose open time is off the grid of their timeframe. Such bars
are dropped on loading and never moved (perp bars are not filtered: an off-grid perp bar stops the load), and the
count and the first and last dropped time are printed in the report header, by `time` and by `preflight`.

The config key `vol_split` (a boolean) switches the volatility tercile split. False withholds it: the catalogue holds
no tercile, Table 2 holds its year rows only, and no volatility state of any coin is computed. Nothing else depends
on it, so the charged lines, the nulls, the daily series and the trades are the same in both modes.

Then time one surrogate draw per era and timeframe:

    python -m sandbox.studies.m1_atlas time --config CONFIG.json

The environment variable M1_WORKERS (default 1) sets the number of worker processes. It is not part of the
config, so it changes neither the config hash nor the ledger charge, and no result depends on it.
"""

from __future__ import annotations

import argparse
import json
import math
import multiprocessing
import os
import re
import sys
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r4 import stats as r4_stats
from sandbox import EXPLORE_END, EXPLORE_END_MS, HISTORY_END, costs, runner
from sandbox.atlas import (
    against_band,
    bar_returns,
    catalogue,
    lateness_summary,
    outside_share_consistent,
    pooled_per_bar,
    shape_stats,
    table1,
    table2_full,
    table3_lateness,
    table3_overlap,
)
from sandbox.bars import BAR_COLUMNS, DAY_MS, INTERVAL_MS, WEEK_MS, load_export_bars, resample
from sandbox.causality import CausalCase
from sandbox.episodes import (
    D1_K,
    D2_N,
    D4_N,
    D5_W,
    channel_breakout,
    directional_change,
    known_states,
    momentum_burst,
    slope_state,
    trend_scan,
)
from sandbox.measures import baseline_episodes, net_of_cost, rule_trades, trade_funding, vol_tercile
from sandbox.pulls import Pull, load_bars, load_funding, open_pull
from sandbox.runlog import MARK
from sandbox.runner import MIN_NULL_DRAWS, Context, Planned, Result, Segment, StudyOutput, Year
from sandbox.surrogates import BLOCK_BARS, joint_sign_surrogates, joint_surrogates

STUDY_RECORD = "m1-atlas"
CONFIG_KEYS = (
    "include_holdout_a",
    "include_lockbox",
    "seed",
    "datasets",
    "symbols",
    "timeframes",
    "draws",
    "d3_draws_1h",
    "nulls",
    "perp_start",
    "perp_start_source",
    "vol_split",
)
TIMEFRAMES = ("1h", "4h", "1d", "1w")
VOL_TIMEFRAMES = ("1h", "1d")  # loaded even when not listed: the volatility tercile reads them
HORIZONS = {"1h": "1h", "4h": "4h-8h", "1d": "1d", "1w": "ge-1w"}
ERAS = ("perp", "spot")
# Part of every surrogate seed. Changing a code changes every draw.
ERA_CODES = {"perp": 0, "spot": 1}
TIMEFRAME_CODES = {"1h": 0, "4h": 1, "1d": 2, "1w": 3}
LAGS = (0, 1)
BASELINE = "baseline"
D3_COLUMN = "D3_0"
NULL_NAME = "joint-block-shuffle"  # the tested null of every charged line
SIGN_NULL_NAME = "joint-sign-flip"
NULLS = (NULL_NAME, SIGN_NULL_NAME)
SIGN_SEED_TAG = 1  # the last number of a sign draw's seed, so that it never repeats a block shuffle seed
SIGNIFICANCE = 0.05
WORKERS_ENV = "M1_WORKERS"
# Below 250 bars D5 has no threshold and D4's 200-bar average has under 50 bars of defined state.
MIN_SEGMENT_BARS = 250
PERP_START_MIN_MS = 1_546_300_800_000  # 2019-01-01 00:00 UTC
SKIPPED_BLOCKS_FLAG = 0.25
FUNDING_RULE_PERCENT = 1
CASE_BARS = 4_000
TERCILE_CASE_BARS = 10_000
NO_OFF_GRID = "No spot bar is off its grid."
VOL_WITHHELD = (
    "The volatility tercile is withheld in this run (owner, 2026-12-02: the hold on volatility states of the ten "
    "signal coins until the result of `horizon-v1` is committed covers this split). `volTercile` is empty in the "
    "catalogue, Table 2 has its year rows only, and no volatility state of any coin was computed."
)
VOL_SOURCE_WITHHELD = "withheld"
SPOT_NOTE = "perp cost applied to spot prices, no funding, short side not tradable at the time"

FUNDING_COLUMNS = ("time", "rate", "intervalHours")
# The five pulled folders, by dataset id, that a config must list beside the export. Each folder's own dataset
# name in plan.json is checked against the same name.
FUNDING_PULL = "um-funding"
PERP_PULLS = {"1h": "um-1h", "1d": "um-1d"}
SPOT_PULLS = {"1h": "spot-1h", "1d": "spot-1d"}
PULL_IDS = (FUNDING_PULL, *PERP_PULLS.values(), *SPOT_PULLS.values())
COMPARED_COLUMNS = ["open", "high", "low", "close", "volume"]

CATALOGUE_FILE = "catalogue.parquet"
DAILY_FILE = "daily.parquet"
TRADES_FILE = "trades.parquet"
DAILY_SCHEMA = pa.schema(
    [
        ("recordId", pa.string()),
        ("era", pa.string()),
        ("timeframe", pa.string()),
        ("symbol", pa.string()),
        ("day", pa.int64()),
        ("bars", pa.int32()),
        ("gross", pa.float64()),
        ("cost", pa.float64()),
        ("net", pa.float64()),
        ("longNet", pa.float64()),
        ("shortNet", pa.float64()),
    ]
)
# The columns of `measures.rule_trades` and of `measures.trade_funding`, in the order they come back.
TRADE_SOURCE_SCHEMA = pa.schema(
    [
        ("sign", pa.int64()),
        ("signalIdx", pa.int64()),
        ("exitSignalIdx", pa.int64()),
        ("entryIdx", pa.int64()),
        ("exitIdx", pa.int64()),
        ("entryTime", pa.int64()),
        ("exitTime", pa.int64()),
        ("entryPrice", pa.float64()),
        ("exitPrice", pa.float64()),
        ("gross", pa.float64()),
        ("markedOpen", pa.bool_()),
        ("year", pa.int64()),
    ]
)
TRADE_FUNDING_SCHEMA = pa.schema(
    [("fundingPaid", pa.float64()), ("covered", pa.bool_()), ("atIntervalChange", pa.bool_())]
)
TRADES_SCHEMA = pa.schema(
    [
        ("recordId", pa.string()),
        ("era", pa.string()),
        ("timeframe", pa.string()),
        ("symbol", pa.string()),
        *TRADE_SOURCE_SCHEMA,
        ("net", pa.float64()),
        *TRADE_FUNDING_SCHEMA,
    ]
)
CONSISTENCY_REL_TOL = 1e-9
CONSISTENCY_ABS_TOL = 1e-15
TRADE_KEYS = ("bars", "trades", "openAtEnd", "meanNetPerTrade", "longNetPerBar", "shortNetPerBar")
FUNDING_KEYS = (
    "fundingCovered",
    "fundingUncovered",
    "fundingUncoveredAtChange",
    "coveredNetPerTrade",
    "coveredNetPerTradeWithFunding",
)
RECORD_COLUMNS = (
    "recordId",
    "kind",
    "family",
    "parameter",
    "lag",
    "timeframe",
    "era",
    "coins",
    "observed",
    "p",
    "pSign",
    "nullsDisagree",
    "nullDraws",
    "gross",
    "net",
    *TRADE_KEYS,
    *FUNDING_KEYS,
    "cost",
    "note",
)

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_WORKERS_RE = re.compile(r"[1-9][0-9]*")
_WORKER_STATE: dict[str, Any] = {}


@dataclass(frozen=True)
class Settings:
    """The validated config. `timeframes` is in the fixed order, `first_timeframe` as the config lists it."""

    dataset_id: str
    funding_dataset_id: str
    perp_1h_dataset_id: str
    perp_1d_dataset_id: str
    spot_1h_dataset_id: str
    spot_1d_dataset_id: str
    symbols: tuple[str, ...]
    timeframes: tuple[str, ...]
    first_timeframe: str
    seed: int
    draws: int
    d3_draws_1h: int
    nulls: tuple[str, ...]
    perp_start: tuple[tuple[str, int], ...]  # (symbol, ms) in symbol order, hashable so that it can key a cache
    perp_start_source: str
    vol_split: bool  # False withholds the volatility tercile: nothing of it is computed


@dataclass(frozen=True)
class Rule:
    """One scored rule on one timeframe's bars: D2 or D4 with a parameter and a fill lag, or the baseline."""

    family: str
    parameter: int
    lag: int

    @property
    def episode_key(self) -> str:
        return BASELINE if self.family == BASELINE else f"{self.family}_{self.parameter}"

    def record_id(self, timeframe: str) -> str:
        if self.family == BASELINE:
            return f"m1-{BASELINE}-{timeframe}"
        return f"m1-{self.family.lower()}-{self.parameter}-{timeframe}-lag{self.lag}"


RULES = (
    *(Rule("D2", n, lag) for n in D2_N for lag in LAGS),
    *(Rule("D4", n, lag) for n in D4_N for lag in LAGS),
    Rule(BASELINE, 0, 0),
)


@dataclass(frozen=True)
class OverlayCounts:
    """One coin's perp series: pulled bars, how many have a bar at the same time in the export, how many differ."""

    pulled: int
    replaced: int
    differ: int


@dataclass(frozen=True)
class OffGrid:
    """One spot series: the bars dropped because their open time is not a whole multiple of the interval.

    `first` and `last` are the open times of the first and the last dropped bar, None when none was dropped.
    """

    dropped: int
    first: int | None
    last: int | None


@dataclass(frozen=True)
class CoinData:
    """One coin: bars by era and timeframe, the timeframes without a spot pull, the perp funding, the overlay counts.

    `overlay` is keyed by the perp timeframe that is read from a pull and the export, "1h" and "1d".
    `perp_start_configured` is the config's start of the perp and `first_perp_bar` the open time of the first perp
    1h bar. `unread_perp_ms` is the time between them when the configured start is earlier, else 0: those
    months belong to neither era. `off_grid` is keyed by each spot timeframe that is read from a pull, "1h" and "1d".
    """

    bars: dict[str, dict[str, pd.DataFrame]]
    spot_missing: frozenset[str]
    funding: pd.DataFrame
    overlay: dict[str, OverlayCounts]
    perp_start_configured: int
    first_perp_bar: int
    unread_perp_ms: int
    off_grid: dict[str, OffGrid]


class Directories(NamedTuple):
    """The folders of a config, as strings so that they can key a cache."""

    export: str
    funding: str
    perp_1h: str
    perp_1d: str
    spot_1h: str
    spot_1d: str


@dataclass(frozen=True)
class OpenPulls:
    """The five pulled folders, opened once."""

    funding: Pull
    perp: dict[str, Pull]
    spot: dict[str, Pull]


@dataclass(frozen=True)
class EraInput:
    """The coins of one era and timeframe that have enough bars, in symbol order, with their cost per side."""

    bars: dict[str, pd.DataFrame]
    costs: dict[str, float]


@dataclass(frozen=True)
class DrawTask:
    """One surrogate draw to compute, of the block shuffle unless `null` says otherwise."""

    era: str
    timeframe: str
    draw: int
    with_d3: bool
    null: str = NULL_NAME


@dataclass(frozen=True)
class DrawResult:
    """What one surrogate draw contributes, and how long its D3 labels took (for the timing tool only)."""

    nets: dict[Rule, float]
    shapes: pd.DataFrame
    skipped: dict[str, float]
    d3_seconds: float


Inputs = dict[tuple[str, str], EraInput]


# Config.


def _whole(value: object, name: str, minimum: int, maximum: int | None = None) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"config[{name!r}] must be an integer, got {type(value).__name__}")
    if value < minimum or (maximum is not None and value > maximum):
        limit = f"at least {minimum}" if maximum is None else f"in {minimum} .. {maximum}"
        raise ValueError(f"config[{name!r}] must be {limit}, got {value}")
    return value


def _names(value: object, name: str, allowed: Sequence[str]) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"config[{name!r}] must be a non-empty list")
    unknown = [item for item in value if not isinstance(item, str) or item not in allowed]
    if unknown:
        raise ValueError(f"config[{name!r}] holds {unknown}, allowed are {list(allowed)}")
    if len(set(value)) != len(value):
        raise ValueError(f"config[{name!r}] must not repeat a value")
    return tuple(value)


def _dataset_of_kind(datasets: list[dict[str, Any]], kind: str) -> dict[str, Any]:
    """The one dataset entry of a kind, in a `datasets` list that `parse_config` has validated."""
    return next(entry for entry in datasets if entry["kind"] == kind)


def _datasets_valid(datasets: object) -> bool:
    """One export and the five pulled folders, each of the five once under its own id, all ids distinct."""
    if not (
        isinstance(datasets, list)
        and len(datasets) == 1 + len(PULL_IDS)
        and all(isinstance(entry, dict) and isinstance(entry.get("id"), str) for entry in datasets)
    ):
        return False
    kinds = sorted(str(entry.get("kind")) for entry in datasets)
    pulls = sorted(entry["id"] for entry in datasets if entry.get("kind") == "sums")
    return (
        kinds == ["export", *["sums"] * len(PULL_IDS)]
        and pulls == sorted(PULL_IDS)
        and len({entry["id"] for entry in datasets}) == len(datasets)
    )


def _directories(settings: Settings, paths: Mapping[str, Any]) -> Directories:
    """The export folder and the five pulled folders, by the dataset ids of `settings`."""
    return Directories(
        export=str(paths[settings.dataset_id]),
        funding=str(paths[settings.funding_dataset_id]),
        perp_1h=str(paths[settings.perp_1h_dataset_id]),
        perp_1d=str(paths[settings.perp_1d_dataset_id]),
        spot_1h=str(paths[settings.spot_1h_dataset_id]),
        spot_1d=str(paths[settings.spot_1d_dataset_id]),
    )


def data_directories(config: dict[str, Any]) -> Directories:
    """The export directory and the five pulled directories of a config that `parse_config` accepts."""
    settings = parse_config(config)
    return _directories(settings, {entry["id"]: Path(entry["path"]) for entry in config["datasets"]})


def _perp_starts(value: object, symbols: tuple[str, ...]) -> tuple[tuple[str, int], ...]:
    """The perp start of every configured symbol, in symbol order, each a whole number of ms in the allowed range."""
    if not isinstance(value, dict):
        raise ValueError(f"config['perp_start'] must be an object with one entry per configured symbol, got {value!r}")
    missing = sorted(set(symbols) - set(value))
    extra = sorted(set(value) - set(symbols))
    if missing or extra:
        raise ValueError(
            f"config['perp_start'] must hold exactly the configured symbols: missing {missing}, extra {extra}"
        )
    starts: list[tuple[str, int]] = []
    for symbol in sorted(symbols):
        start = value[symbol]
        if not isinstance(start, int) or isinstance(start, bool):
            raise ValueError(
                f"config['perp_start'][{symbol!r}] must be a whole number of milliseconds, got {type(start).__name__}"
            )
        if not PERP_START_MIN_MS <= start < EXPLORE_END_MS:
            raise ValueError(
                f"config['perp_start'][{symbol!r}] must be at or after 2019-01-01 ({PERP_START_MIN_MS}) and before "
                f"the end of exploration ({EXPLORE_END_MS}), got {start}"
            )
        starts.append((symbol, start))
    return tuple(starts)


def parse_config(config: object) -> Settings:
    """Validate every field of this study's config and return it."""
    if not isinstance(config, dict):
        raise ValueError(f"config must be a dict, got {type(config).__name__}")
    missing = [key for key in CONFIG_KEYS if key not in config]
    unknown = sorted(set(config) - set(CONFIG_KEYS))
    if missing or unknown:
        raise ValueError(f"config keys: missing {missing}, unknown {unknown}")
    for flag in ("include_holdout_a", "include_lockbox"):
        if config[flag] is not True:
            raise ValueError(f"config[{flag!r}] must be true: run A reads the whole history")

    if not isinstance(config["vol_split"], bool):
        raise ValueError(
            f"config['vol_split'] must be true or false, got {config['vol_split']!r}: true splits Table 2 and the "
            "catalogue by volatility tercile, false withholds the split"
        )

    datasets = config["datasets"]
    if not _datasets_valid(datasets):
        raise ValueError(
            f"config['datasets'] must hold exactly {1 + len(PULL_IDS)} datasets with distinct ids: one of kind "
            f"'export' (the repaired bars) and one of kind 'sums' for each pulled folder, with the ids {list(PULL_IDS)}"
        )

    if config["nulls"] != list(NULLS):
        raise ValueError(f"config['nulls'] must be {list(NULLS)} in that order: M1 runs both nulls (clarification 25)")

    timeframes = _names(config["timeframes"], "timeframes", TIMEFRAMES)
    draws = _whole(config["draws"], "draws", MIN_NULL_DRAWS)
    # Only the coins with a per coin slippage figure can be priced.
    symbols = _names(config["symbols"], "symbols", tuple(costs.COIN_SLIPPAGE_BPS))
    perp_start = _perp_starts(config["perp_start"], symbols)
    source = config["perp_start_source"]
    if not isinstance(source, str) or not source.strip():
        raise ValueError("config['perp_start_source'] must be a non-empty string: where the perp start times come from")
    return Settings(
        dataset_id=_dataset_of_kind(datasets, "export")["id"],
        funding_dataset_id=FUNDING_PULL,
        perp_1h_dataset_id=PERP_PULLS["1h"],
        perp_1d_dataset_id=PERP_PULLS["1d"],
        spot_1h_dataset_id=SPOT_PULLS["1h"],
        spot_1d_dataset_id=SPOT_PULLS["1d"],
        symbols=symbols,
        timeframes=tuple(tf for tf in TIMEFRAMES if tf in timeframes),
        first_timeframe=timeframes[0],
        seed=_whole(config["seed"], "seed", 0),
        draws=draws,
        d3_draws_1h=_whole(config["d3_draws_1h"], "d3_draws_1h", 0, draws),
        nulls=NULLS,
        perp_start=perp_start,
        perp_start_source=source,
        vol_split=config["vol_split"],
    )


def worker_count() -> int:
    """The number of worker processes from the environment, 1 when unset."""
    text = os.environ.get(WORKERS_ENV, "1")
    if not _WORKERS_RE.fullmatch(text):
        raise ValueError(f"{WORKERS_ENV} must be a whole number of at least 1, got {text!r}")
    return int(text)


def include_d3(timeframe: str, draw: int, settings: Settings) -> bool:
    """D3 is a label, not a trial, so at 1h only the first `d3_draws_1h` draws compute it."""
    return timeframe != "1h" or draw < settings.d3_draws_1h


# Data.


def _loaded_timeframes(timeframes: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(tf for tf in TIMEFRAMES if tf in timeframes or tf in VOL_TIMEFRAMES)


def _closed_by(frame: pd.DataFrame, step: int, time_ms: int) -> pd.DataFrame:
    """The bars that close at or before a time."""
    return frame[frame["openTime"] + step <= time_ms].reset_index(drop=True)


def _overlaid(pulled: pd.DataFrame, exported: pd.DataFrame | None) -> tuple[pd.DataFrame, OverlayCounts]:
    """The pulled bars with the export's bar wherever it has one for the same time, and the three counts.

    Rows only in one source are kept. A pulled bar and an export bar differ when any of open, high, low, close
    and volume is not close to the other (relative 1e-9, a NaN equals a NaN).
    """
    base = pulled[list(BAR_COLUMNS)]
    if exported is None or exported.empty:
        return base.reset_index(drop=True), OverlayCounts(pulled=len(base), replaced=0, differ=0)
    repaired = exported[list(BAR_COLUMNS)]
    shared = base["openTime"].isin(repaired["openTime"])
    replaced = int(shared.sum())
    differ = 0
    if replaced:
        mine = base[shared].set_index("openTime")[COMPARED_COLUMNS].to_numpy(dtype=np.float64)
        theirs = repaired.set_index("openTime").loc[base.loc[shared, "openTime"], COMPARED_COLUMNS]
        same = np.isclose(mine, theirs.to_numpy(dtype=np.float64), rtol=1e-9, atol=0.0, equal_nan=True)
        differ = int((~same.all(axis=1)).sum())
    kept = [frame for frame in (base[~shared], repaired) if len(frame)]
    merged = pd.concat(kept, ignore_index=True).sort_values("openTime", kind="mergesort").reset_index(drop=True)
    return merged, OverlayCounts(pulled=len(base), replaced=replaced, differ=differ)


def _perp_bars(directory: str, pull: Pull, symbol: str, timeframe: str) -> tuple[pd.DataFrame, OverlayCounts]:
    """A coin's perp bars at 1h or 1d: the pulled bars, the export's repaired bars winning."""
    try:
        pulled = load_bars(pull, symbol)
    except KeyError:
        raise ValueError(f"{symbol}: no perp {timeframe} bars in the pull {pull.directory}") from None
    if pulled.empty:
        raise ValueError(f"{symbol}: the pulled perp {timeframe} bars hold no bar, so the spot era has no end")
    try:
        exported: pd.DataFrame | None = load_export_bars(
            directory, symbol, timeframe, market="perp", include_holdout_a=True, include_lockbox=True
        ).frame
    except FileNotFoundError:
        exported = None  # the pulls alone then give this coin's bars
    return _overlaid(pulled, exported)


def _spot_bars(pull: Pull, symbol: str, timeframe: str) -> tuple[pd.DataFrame, OffGrid] | None:
    """A coin's pulled spot bars, None when the pull has no file for it.

    A bar whose open time is not a whole multiple of the interval is dropped and counted, never moved. The hour or
    day it leaves is then a missing step like any other.
    """
    try:
        found = load_bars(pull, symbol)
    except KeyError:
        return None
    off = (found["openTime"] % INTERVAL_MS[timeframe] != 0).to_numpy()
    if not off.any():
        return found, OffGrid(dropped=0, first=None, last=None)
    times = found.loc[off, "openTime"]
    return found[~off].reset_index(drop=True), OffGrid(
        dropped=int(off.sum()), first=int(times.min()), last=int(times.max())
    )


def _load_coin(
    directory: str, pulls: OpenPulls, symbol: str, timeframes: tuple[str, ...], configured_start: int
) -> CoinData:
    loaded = _loaded_timeframes(timeframes)
    perp: dict[str, pd.DataFrame] = {}
    overlay: dict[str, OverlayCounts] = {}
    for timeframe in PERP_PULLS:
        perp[timeframe], overlay[timeframe] = _perp_bars(directory, pulls.perp[timeframe], symbol, timeframe)
    if "4h" in loaded:
        perp["4h"] = resample(perp["1h"], "1h", "4h")[0]
        if perp["4h"].empty:
            raise ValueError(f"{symbol}: the perp 1h bars hold no complete 4h bar, so the spot era has no end")

    # Spot comes from the pulls only: the export's spot starts after every coin's first perp bar, so none of it
    # lies in a spot era.
    whole: dict[str, pd.DataFrame] = {}
    off_grid: dict[str, OffGrid] = {}
    missing: set[str] = set()
    for timeframe in SPOT_PULLS:
        found = _spot_bars(pulls.spot[timeframe], symbol, timeframe)
        if found is None:
            missing.add(timeframe)
        else:
            whole[timeframe], off_grid[timeframe] = found
    if "4h" in loaded:
        if "1h" in whole:
            whole["4h"] = resample(whole["1h"], "1h", "4h")[0]
        else:
            missing.add("4h")

    # The spot era of a timeframe ends at the coin's perp start: the first perp bar of that timeframe, or the
    # configured start when that is earlier (the archive begins at 2020-01-01, some perps were listed before).
    spot: dict[str, pd.DataFrame] = {}
    for timeframe in loaded:
        if timeframe == "1w":
            continue
        frame = whole.get(timeframe, perp[timeframe].iloc[:0])
        era_end = min(int(perp[timeframe]["openTime"].iloc[0]), configured_start)
        spot[timeframe] = _closed_by(frame, INTERVAL_MS[timeframe], era_end)

    if "1w" in timeframes:
        # Each era's weeks come from its own daily bars, so no week mixes the two markets.
        perp["1w"] = resample(perp["1d"], "1d", "1w")[0]
        weeks = resample(spot["1d"], "1d", "1w")[0]
        if len(perp["1w"]):
            weeks = _closed_by(weeks, WEEK_MS, min(int(perp["1w"]["openTime"].iloc[0]), configured_start))
        spot["1w"] = weeks
        if "1d" in missing:
            missing.add("1w")

    try:
        funding: pd.DataFrame | None = load_funding(pulls.funding, symbol)
    except KeyError:
        funding = None
    if funding is None or funding.empty:
        raise ValueError(f"{symbol}: no funding rows in the pull {pulls.funding.directory}")
    funding = funding[list(FUNDING_COLUMNS)].reset_index(drop=True)
    first_perp_bar = int(perp["1h"]["openTime"].iloc[0])
    return CoinData(
        bars={"perp": perp, "spot": spot},
        spot_missing=frozenset(missing),
        funding=funding,
        overlay=overlay,
        perp_start_configured=configured_start,
        first_perp_bar=first_perp_bar,
        unread_perp_ms=max(0, first_perp_bar - configured_start),
        off_grid=off_grid,
    )


def _open_expected(directory: str, expected: str) -> Pull:
    """Open a pulled folder and check that it holds the dataset the config id says."""
    pull = open_pull(directory)
    if pull.dataset != expected:
        raise ValueError(f"the folder {directory} holds the dataset {pull.dataset!r}, the config says {expected!r}")
    return pull


@lru_cache(maxsize=1)
def _load_coins(
    directories: Directories,
    timeframes: tuple[str, ...],
    symbols: tuple[str, ...],
    perp_starts: tuple[tuple[str, int], ...],
) -> dict[str, CoinData]:
    pulls = OpenPulls(
        funding=_open_expected(directories.funding, FUNDING_PULL),
        perp={
            "1h": _open_expected(directories.perp_1h, PERP_PULLS["1h"]),
            "1d": _open_expected(directories.perp_1d, PERP_PULLS["1d"]),
        },
        spot={
            "1h": _open_expected(directories.spot_1h, SPOT_PULLS["1h"]),
            "1d": _open_expected(directories.spot_1d, SPOT_PULLS["1d"]),
        },
    )
    start_of = dict(perp_starts)
    return {symbol: _load_coin(directories.export, pulls, symbol, timeframes, start_of[symbol]) for symbol in symbols}


def load_market(context: Context, settings: Settings) -> dict[str, CoinData]:
    """Every configured coin by symbol, in symbol order, read once and cached."""
    directories = _directories(settings, context.paths)
    return _load_coins(directories, settings.timeframes, tuple(sorted(settings.symbols)), settings.perp_start)


def _cost(symbol: str) -> float:
    return costs.cost_per_side(symbol, None, fee=costs.BINANCE_FUTURES_TAKER_FEE, tail_bps=None)


def _by_floor(frames: dict[str, pd.DataFrame]) -> tuple[dict[str, pd.DataFrame], dict[str, int]]:
    """The coins with at least `MIN_SEGMENT_BARS` bars, and the bar count of each coin under it, in symbol order."""
    kept = {symbol: frame for symbol, frame in frames.items() if len(frame) >= MIN_SEGMENT_BARS}
    return kept, {symbol: len(frame) for symbol, frame in frames.items() if symbol not in kept}


def draw_inputs(data: dict[str, CoinData], settings: Settings) -> Inputs:
    """The segments: every era and listed timeframe in which some coin has enough bars."""
    inputs: Inputs = {}
    for era in ERAS:
        for timeframe in settings.timeframes:
            frames = {symbol: coin.bars[era][timeframe] for symbol, coin in data.items()}
            kept, _ = _by_floor(frames)
            if kept:
                inputs[(era, timeframe)] = EraInput(bars=kept, costs={symbol: _cost(symbol) for symbol in kept})
    return inputs


def _spliced(coin: CoinData, timeframe: str) -> pd.DataFrame:
    """Spot-era bars followed by perp bars: the input of the volatility tercile and of nothing else."""
    return pd.concat([coin.bars["spot"][timeframe], coin.bars["perp"][timeframe]], ignore_index=True)


def _span(frames: list[tuple[pd.DataFrame, str]]) -> tuple[int, int]:
    """First open and last close over (bars, timeframe) pairs."""
    filled = [(frame["openTime"], INTERVAL_MS[timeframe]) for frame, timeframe in frames if len(frame)]
    return (
        min(int(times.iloc[0]) for times, _ in filled),
        max(int(times.iloc[-1]) + step for times, step in filled),
    )


# Plan and look-ahead cases.


def plan(context: Context) -> list[Planned]:
    """The descriptive record, then one record per rule and timeframe."""
    settings = parse_config(context.config)
    worker_count()  # a bad value is refused here, before the runner writes the line that charges the run
    # The runner has just reset its count of refused rows, so this run has to read the files itself.
    _load_coins.cache_clear()
    data = load_market(context, settings)
    inputs = draw_inputs(data, settings)

    by_timeframe: dict[str, list[tuple[str, EraInput]]] = {}
    for timeframe in settings.timeframes:
        by_timeframe[timeframe] = [(era, inputs[(era, timeframe)]) for era in ERAS if (era, timeframe) in inputs]
        if not by_timeframe[timeframe]:
            raise ValueError(f"no coin has at least {MIN_SEGMENT_BARS} bars at {timeframe} in either era")

    used = [(frame, timeframe) for (_, timeframe), segment in inputs.items() for frame in segment.bars.values()]
    tercile = [(_spliced(coin, timeframe), timeframe) for coin in data.values() for timeframe in VOL_TIMEFRAMES]
    everyone = sorted({symbol for segment in inputs.values() for symbol in segment.bars})
    planned = [
        Planned(
            record_id=STUDY_RECORD,
            kind="descriptive",
            universe=",".join(everyone),
            span=_span(used + tercile),
            input="price-ohlcv",
            horizon="mixed",
            target="direction",
            configurations=0,
        )
    ]
    for rule in RULES:
        control = rule.family == BASELINE
        for timeframe in settings.timeframes:
            segments = by_timeframe[timeframe]
            frames = [(frame, timeframe) for _, segment in segments for frame in segment.bars.values()]
            planned.append(
                Planned(
                    record_id=rule.record_id(timeframe),
                    kind="control" if control else "trial",
                    universe=",".join(sorted({symbol for _, segment in segments for symbol in segment.bars})),
                    span=_span(frames),
                    input="price-ohlcv",
                    horizon=HORIZONS[timeframe],
                    target="control" if control else "direction",
                    configurations=1,
                )
            )
    return planned


def _tercile_at_open(frame: pd.DataFrame) -> pd.DataFrame:
    # The check perturbs later prices, possibly below zero, which vol_tercile refuses. Real prices pass unchanged.
    safe = frame.assign(close=frame["close"].where(frame["close"] > 0.0, 1.0))
    out = vol_tercile(safe, None, safe["openTime"])
    out.index = frame.index
    return out


def causal_cases(context: Context) -> list[CausalCase]:
    """The causal definition states, and the volatility tercile unless `vol_split` is false, on the first coin."""
    settings = parse_config(context.config)
    coin = load_market(context, settings)[settings.symbols[0]]
    symbol = settings.symbols[0]
    timeframe = "4h" if "4h" in settings.timeframes else settings.first_timeframe
    step = INTERVAL_MS[timeframe]
    cases = [
        CausalCase(
            name=f"known_states-{symbol}-perp-{timeframe}",
            build=lambda frame: known_states(frame, step),
            frame=coin.bars["perp"][timeframe].tail(CASE_BARS).reset_index(drop=True),
        )
    ]
    if settings.vol_split:
        cases.append(
            CausalCase(
                name=f"vol_tercile-{symbol}-1h",
                build=_tercile_at_open,
                frame=_spliced(coin, "1h").tail(TERCILE_CASE_BARS).reset_index(drop=True),
            )
        )
    return cases


# Scoring, the same for the real bars and for a surrogate draw.


def _bars_of_rule(
    rule: Rule,
    episodes: dict[str, dict[str, pd.DataFrame]],
    bars_by_symbol: dict[str, pd.DataFrame],
    cost_by_symbol: dict[str, float],
    step: int,
) -> tuple[dict[str, pd.DataFrame], dict[str, pd.DataFrame]]:
    """The trades of one rule per coin, and the per bar returns of each coin."""
    trades = {
        symbol: rule_trades(episodes[symbol][rule.episode_key], bars, step, delay=rule.lag, mark_open_at_end=True)[0]
        for symbol, bars in bars_by_symbol.items()
    }
    returns = {
        symbol: bar_returns(trades[symbol], bars, cost_by_symbol[symbol]) for symbol, bars in bars_by_symbol.items()
    }
    return trades, returns


def _trade_rule(
    rule: Rule,
    episodes: dict[str, dict[str, pd.DataFrame]],
    bars_by_symbol: dict[str, pd.DataFrame],
    cost_by_symbol: dict[str, float],
    step: int,
) -> tuple[dict[str, pd.DataFrame], dict]:
    """The trades of one rule per coin, and the per bar figures pooled over the coins."""
    trades, returns = _bars_of_rule(rule, episodes, bars_by_symbol, cost_by_symbol, step)
    return trades, pooled_per_bar(list(returns.values()))


def _mean(values: np.ndarray) -> float | None:
    return float(values.mean()) if values.size else None


def _extras(
    trades: dict[str, pd.DataFrame],
    pooled: dict,
    cost_by_symbol: dict[str, float],
    settled: dict[str, pd.DataFrame] | None,
) -> dict[str, float | None]:
    """The untested figures of one segment. `settled` holds each coin's `trade_funding` frame, for perp only."""
    net = np.concatenate([net_of_cost(frame, cost_by_symbol[symbol]) for symbol, frame in trades.items()])
    extra: dict[str, float | None] = {
        "bars": float(pooled["bars"]),
        "trades": float(net.size),
        "openAtEnd": float(sum(int(frame["markedOpen"].sum()) for frame in trades.values())),
        "meanNetPerTrade": _mean(net),
        "longNetPerBar": pooled["longNet"],
        "shortNetPerBar": pooled["shortNet"],
    }
    if settled is None:
        return extra

    paid = np.concatenate([settled[symbol]["fundingPaid"].to_numpy(dtype=np.float64) for symbol in trades])
    covered = np.concatenate([settled[symbol]["covered"].to_numpy(dtype=bool) for symbol in trades])
    changed = np.concatenate([settled[symbol]["atIntervalChange"].to_numpy(dtype=bool) for symbol in trades])
    extra.update(
        {
            "fundingCovered": float(covered.sum()),
            "fundingUncovered": float((~covered).sum()),
            "fundingUncoveredAtChange": float((~covered & changed).sum()),
            "coveredNetPerTrade": _mean(net[covered]),
            "coveredNetPerTradeWithFunding": _mean(net[covered] - paid[covered]),
        }
    )
    return extra


def _daily_of(returns: pd.DataFrame) -> pd.DataFrame:
    """One coin's per bar returns summed by the UTC day of the bar's open time, in day order.

    The bars are strictly increasing in time, so each day is a run of rows and is summed in bar order.
    """
    columns = ("gross", "cost", "longNet", "shortNet")
    open_time = returns["openTime"].to_numpy(dtype=np.int64)
    day = open_time // DAY_MS * DAY_MS
    starts = np.flatnonzero(np.concatenate(([True], day[1:] != day[:-1]))) if len(day) else np.empty(0, np.int64)
    sums = {name: np.add.reduceat(returns[name].to_numpy(dtype=np.float64), starts) for name in columns}
    return pd.DataFrame(
        {
            "day": day[starts],
            "bars": np.diff(np.append(starts, len(day))).astype(np.int32),
            "gross": sums["gross"],
            "cost": sums["cost"],
            "net": sums["gross"] - sums["cost"],
            "longNet": sums["longNet"],
            "shortNet": sums["shortNet"],
        }
    )


def _daily_table(record_id: str, era: str, timeframe: str, returns: dict[str, pd.DataFrame]) -> pa.Table:
    """The daily rows of one line and segment: every coin in symbol order, each coin's days in order."""
    frames = [_daily_of(returns[symbol]).assign(symbol=symbol) for symbol in sorted(returns)]
    frame = pd.concat(frames, ignore_index=True)
    columns: dict[str, pa.Array] = {
        "recordId": pa.array([record_id] * len(frame), type=pa.string()),
        "era": pa.array([era] * len(frame), type=pa.string()),
        "timeframe": pa.array([timeframe] * len(frame), type=pa.string()),
    }
    for field in DAILY_SCHEMA:
        if field.name not in columns:
            columns[field.name] = pa.array(frame[field.name].to_numpy(), type=field.type)
    return pa.table(columns, schema=DAILY_SCHEMA)


def _trades_table(
    record_id: str,
    era: str,
    timeframe: str,
    trades: dict[str, pd.DataFrame],
    settled: dict[str, pd.DataFrame] | None,
    cost_by_symbol: dict[str, float],
) -> pa.Table:
    """The trades of one line and segment: every coin in symbol order, each coin's trades by entry time.

    A perp trade carries `fundingPaid`, `covered` and `atIntervalChange` as `trade_funding` returns them. A trade
    that the funding rows do not cover keeps its NaN `fundingPaid` and `covered` False. A spot trade has all three
    null: no funding was read for it.
    """
    source = [field.name for field in TRADE_SOURCE_SCHEMA]
    funding_names = [field.name for field in TRADE_FUNDING_SCHEMA]
    parts: list[pa.Table] = []
    for symbol in sorted(trades):
        frame = trades[symbol]
        if list(frame.columns) != source:
            raise ValueError(f"the trades of {symbol} have columns {list(frame.columns)}, expected {source}")
        order = np.argsort(frame["entryTime"].to_numpy(dtype=np.int64), kind="stable")
        frame = frame.iloc[order].reset_index(drop=True)
        count = len(frame)
        columns: dict[str, pa.Array] = {
            "recordId": pa.array([record_id] * count, type=pa.string()),
            "era": pa.array([era] * count, type=pa.string()),
            "timeframe": pa.array([timeframe] * count, type=pa.string()),
            "symbol": pa.array([symbol] * count, type=pa.string()),
        }
        for field in TRADE_SOURCE_SCHEMA:
            columns[field.name] = pa.array(frame[field.name].to_numpy(), type=field.type)
        columns["net"] = pa.array(net_of_cost(frame, cost_by_symbol[symbol]), type=pa.float64())
        if settled is None:
            for field in TRADE_FUNDING_SCHEMA:
                columns[field.name] = pa.nulls(count, type=field.type)
        else:
            funded = settled[symbol]
            if list(funded.columns) != funding_names:
                raise ValueError(
                    f"the funding of {symbol} has columns {list(funded.columns)}, expected {funding_names}"
                )
            for field in TRADE_FUNDING_SCHEMA:
                columns[field.name] = pa.array(funded[field.name].to_numpy()[order], type=field.type)
        parts.append(pa.table(columns, schema=TRADES_SCHEMA))
    return pa.concat_tables(parts) if parts else TRADES_SCHEMA.empty_table()


Kept = dict[tuple[str, str, Rule], tuple[pa.Table, pa.Table]]


def _score_real(
    data: dict[str, CoinData], inputs: Inputs
) -> tuple[dict[tuple[str, str], dict[Rule, tuple[dict, dict]]], Kept]:
    """Pooled figures and extras of every rule on the real bars of every segment, and the series behind them.

    The second result holds, by era, timeframe and rule, the daily table and the trades table of that line. Each
    coin's per bar returns are summed to days as soon as the line is scored and are not kept.
    """
    scored: dict[tuple[str, str], dict[Rule, tuple[dict, dict]]] = {}
    kept: Kept = {}
    for (era, timeframe), segment in inputs.items():
        step = INTERVAL_MS[timeframe]
        episodes = {
            symbol: {
                **{f"D2_{n}": channel_breakout(bars, step, n) for n in D2_N},
                **{f"D4_{n}": slope_state(bars, step, n) for n in D4_N},
                BASELINE: baseline_episodes(bars),
            }
            for symbol, bars in segment.bars.items()
        }
        of_segment: dict[Rule, tuple[dict, dict]] = {}
        for rule in RULES:
            record_id = rule.record_id(timeframe)
            trades, returns = _bars_of_rule(rule, episodes, segment.bars, segment.costs, step)
            pooled = pooled_per_bar(list(returns.values()))
            settled = (
                {symbol: trade_funding(frame, data[symbol].funding) for symbol, frame in trades.items()}
                if era == "perp"
                else None
            )
            of_segment[rule] = (pooled, _extras(trades, pooled, segment.costs, settled))
            kept[(era, timeframe, rule)] = (
                _daily_table(record_id, era, timeframe, returns),
                _trades_table(record_id, era, timeframe, trades, settled, segment.costs),
            )
        scored[(era, timeframe)] = of_segment
    return scored, kept


# Surrogate draws.


def _definition_frames(bars: pd.DataFrame, step: int, with_d3: bool) -> tuple[dict[str, pd.DataFrame], float]:
    """The episodes of every definition column, D3 only on request, and the seconds D3 took."""
    frames = {f"D1_{k}": directional_change(bars, step, k) for k in D1_K}
    frames.update({f"D2_{n}": channel_breakout(bars, step, n) for n in D2_N})
    d3_seconds = 0.0
    if with_d3:
        started = time.perf_counter()
        frames[D3_COLUMN] = trend_scan(bars, step)
        d3_seconds = time.perf_counter() - started
    frames.update({f"D4_{n}": slope_state(bars, step, n) for n in D4_N})
    frames.update({f"D5_{w}": momentum_burst(bars, step, w)[0] for w in D5_W})
    return frames, d3_seconds


def surrogate_draw(inputs: Inputs, seed: int, task: DrawTask) -> DrawResult:
    """One joint surrogate of one segment: every rule's net per bar, the episode shapes and the block usage.

    A sign draw skips no block, so its `skipped` is empty.
    """
    segment = inputs[(task.era, task.timeframe)]
    step = INTERVAL_MS[task.timeframe]
    stream = [seed, ERA_CODES[task.era], TIMEFRAME_CODES[task.timeframe], task.draw]
    skipped: dict[str, float] = {}
    if task.null == NULL_NAME:
        rng = np.random.default_rng(stream)
        surrogate, usage = joint_surrogates(segment.bars, step, BLOCK_BARS[task.timeframe], rng)
        skipped = {symbol: 1.0 - used.blocks_used / used.blocks_total for symbol, used in usage.items()}
    elif task.null == SIGN_NULL_NAME:
        rng = np.random.default_rng([*stream, SIGN_SEED_TAG])
        surrogate = joint_sign_surrogates(segment.bars, step, rng)
    else:
        raise ValueError(f"unknown null {task.null!r}, M1 runs {list(NULLS)}")

    episodes: dict[str, dict[str, pd.DataFrame]] = {}
    labelled: list[pd.DataFrame] = []
    d3_seconds = 0.0
    for symbol, bars in surrogate.items():
        definitions, seconds = _definition_frames(bars, step, task.with_d3)
        d3_seconds += seconds
        of_symbol = pd.concat(list(definitions.values()), ignore_index=True)
        of_symbol.insert(0, "symbol", pd.Series([symbol] * len(of_symbol), index=of_symbol.index, dtype="str"))
        labelled.append(of_symbol)
        episodes[symbol] = {**definitions, BASELINE: baseline_episodes(bars)}

    nets = {rule: _trade_rule(rule, episodes, surrogate, segment.costs, step)[1]["net"] for rule in RULES}
    shapes = shape_stats(pd.concat(labelled, ignore_index=True), symbols_expected=list(surrogate))
    if not task.with_d3:
        # shape_stats counts zero D3 episodes here. The draw did not compute them, so it holds no D3 row.
        shapes = shapes[shapes["definition"] != D3_COLUMN].reset_index(drop=True)
    return DrawResult(nets=nets, shapes=shapes, skipped=skipped, d3_seconds=d3_seconds)


def _init_worker(inputs: Inputs, seed: int) -> None:
    _WORKER_STATE.update(inputs=inputs, seed=seed)


def _worker_draw(task: DrawTask) -> DrawResult:
    return surrogate_draw(_WORKER_STATE["inputs"], _WORKER_STATE["seed"], task)


def _run_draws(inputs: Inputs, settings: Settings, workers: int) -> dict[tuple[str, str, str], list[DrawResult]]:
    """Every draw of every null and segment, in draw order, by (null, era, timeframe)."""
    keys = [(null, era, timeframe) for null in settings.nulls for era, timeframe in inputs]
    tasks = [
        DrawTask(era, timeframe, draw, include_d3(timeframe, draw, settings), null)
        for null, era, timeframe in keys
        for draw in range(settings.draws)
    ]
    if workers == 1:
        results = [surrogate_draw(inputs, settings.seed, task) for task in tasks]
    else:
        # Spawn, not fork: this process may already hold numeric library threads. Each worker receives the
        # bars once, when it starts, and reads no file.
        with ProcessPoolExecutor(
            max_workers=workers,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_init_worker,
            initargs=(inputs, settings.seed),
        ) as pool:
            results = list(pool.map(_worker_draw, tasks))
    return {key: results[i * settings.draws : (i + 1) * settings.draws] for i, key in enumerate(keys)}


# Tables.


def _stack(frames: list[pd.DataFrame]) -> pd.DataFrame:
    """Concatenate, leaving empty frames out so that they do not widen a column's type."""
    filled = [frame for frame in frames if len(frame)]
    return pd.concat(filled or frames[:1], ignore_index=True)


def _tag(frame: pd.DataFrame, era: str, timeframe: str) -> pd.DataFrame:
    """The frame with leading `era` and `timeframe` columns."""
    out = frame.drop(columns=["timeframe"], errors="ignore")
    for position, (name, value) in enumerate((("era", era), ("timeframe", timeframe))):
        out.insert(position, name, pd.Series([value] * len(out), index=out.index, dtype="str"))
    return out


def _tag_null(frame: pd.DataFrame, null: str) -> pd.DataFrame:
    """The frame with a leading `null` column."""
    out = frame.copy()
    out.insert(0, "null", pd.Series([null] * len(out), index=out.index, dtype="str"))
    return out


def _add_vol_tercile(episodes: pd.DataFrame, data: dict[str, CoinData], vol_split: bool) -> pd.DataFrame:
    """The volatility tercile known at each episode's start, from the coin's spot-era and perp bars.

    Without `vol_split` the columns stay, `volTercile` is NaN and `volSource` is "withheld" on every row, and no
    tercile is computed.
    """
    tercile = np.full(len(episodes), np.nan, dtype=np.float64)
    source = np.full(len(episodes), VOL_SOURCE_WITHHELD if not vol_split else "", dtype=object)
    if not vol_split:
        return episodes.assign(volTercile=tercile, volSource=pd.Series(source, index=episodes.index, dtype="str"))
    symbols = episodes["symbol"].to_numpy(dtype=object)
    starts = episodes["tStart"].to_numpy(dtype=np.int64)
    for symbol, coin in data.items():
        rows = np.flatnonzero(symbols == symbol)
        if rows.size == 0:
            continue
        found = vol_tercile(_spliced(coin, "1h"), _spliced(coin, "1d"), at_times=starts[rows])
        tercile[rows] = found["volTercile"].to_numpy(dtype=np.float64)
        source[rows] = found["volSource"].to_numpy(dtype=object)
    return episodes.assign(volTercile=tercile, volSource=pd.Series(source, index=episodes.index, dtype="str"))


def _bar_groups(coin: CoinData, bars: pd.DataFrame, vol_split: bool) -> dict[str, np.ndarray]:
    """The UTC year of every bar and the volatility tercile known at its open (-1 unknown), for Table 2.

    Without `vol_split` every tercile is -1 and none is computed.
    """
    open_time = bars["openTime"].to_numpy(dtype=np.int64)
    year = open_time.astype("datetime64[ms]").astype("datetime64[Y]").astype(np.int64) + 1970
    if not vol_split:
        return {"year": year, "volTercile": np.full(len(open_time), -1, dtype=np.int64)}
    found = vol_tercile(_spliced(coin, "1h"), _spliced(coin, "1d"), at_times=open_time)
    tercile = found["volTercile"].to_numpy(dtype=np.float64)
    return {"year": year, "volTercile": np.where(np.isnan(tercile), -1.0, tercile).astype(np.int64)}


def _check_table1(episodes: pd.DataFrame, first_table: pd.DataFrame, keys: Sequence[tuple[str, str]]) -> None:
    """The pooled episode counts of Table 1 must add up to the catalogue rows."""
    pooled = first_table[first_table["symbol"] == "ALL"]
    for era, timeframe in keys:
        counted = int(pooled[(pooled["era"] == era) & (pooled["timeframe"] == timeframe)]["episodes"].sum())
        rows = int(((episodes["era"] == era) & (episodes["timeframe"] == timeframe)).sum())
        if counted != rows:
            raise RuntimeError(f"Table 1 counts {counted} episodes for {era} {timeframe}, the catalogue holds {rows}")
    if int(pooled["episodes"].sum()) != len(episodes):
        raise RuntimeError(
            f"Table 1 counts {int(pooled['episodes'].sum())} episodes, the catalogue holds {len(episodes)}"
        )


def _describe(data: dict[str, CoinData], inputs: Inputs, vol_split: bool) -> dict[str, pd.DataFrame]:
    """The catalogue of the real bars with Tables 1 to 3 and the D5 bars without a threshold.

    Without `vol_split` Table 2 keeps its year rows only.
    """
    found: list[pd.DataFrame] = []
    thresholds: list[pd.DataFrame] = []
    for (era, timeframe), segment in inputs.items():
        episodes, without = catalogue(segment.bars, timeframe)
        episodes.insert(2, "era", pd.Series([era] * len(episodes), index=episodes.index, dtype="str"))
        found.append(episodes)
        thresholds.append(_tag(without, era, timeframe))
    everything = _add_vol_tercile(_stack(found), data, vol_split)

    tables: dict[str, list[pd.DataFrame]] = {
        name: [] for name in ("table1", "table2", "table3_overlap", "table3_lateness", "table3_summary")
    }
    for (era, timeframe), segment in inputs.items():
        episodes = everything[(everything["era"] == era) & (everything["timeframe"] == timeframe)]
        bar_counts = {symbol: len(bars) for symbol, bars in segment.bars.items()}
        tables["table1"].append(_tag(table1(episodes, bar_counts, timeframe), era, timeframe))
        tables["table3_overlap"].append(_tag(table3_overlap(episodes, bar_counts), era, timeframe))
        late = table3_lateness(episodes, segment.bars)
        tables["table3_lateness"].append(_tag(late, era, timeframe))
        bar_groups = {symbol: _bar_groups(data[symbol], bars, vol_split) for symbol, bars in segment.bars.items()}
        for symbol in ("ALL", *segment.bars):
            of_symbol = episodes if symbol == "ALL" else episodes[episodes["symbol"] == symbol]
            members = bar_groups if symbol == "ALL" else {symbol: bar_groups[symbol]}
            terciles = of_symbol["volTercile"].to_numpy(dtype=np.float64)
            by_group = table2_full(of_symbol, terciles, members, timeframe)
            if not vol_split:
                by_group = by_group[by_group["group"] == "year"].reset_index(drop=True)
            by_group.insert(0, "symbol", symbol)
            tables["table2"].append(_tag(by_group, era, timeframe))
            summary = lateness_summary(late if symbol == "ALL" else late[late["symbol"] == symbol])
            summary.insert(0, "symbol", symbol)
            tables["table3_summary"].append(_tag(summary, era, timeframe))

    out = {name: _stack(frames) for name, frames in tables.items()}
    _check_table1(everything, out["table1"], list(inputs))
    out["catalogue"] = everything
    out["thresholds"] = _stack(thresholds)
    return out


def _against_chance(
    episodes: pd.DataFrame,
    inputs: Inputs,
    outcomes: dict[tuple[str, str, str], list[DrawResult]],
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Table 4 and its share of rows outside the band under each null, and the share of blocks each coin skipped.

    `outcomes` is keyed by (null, era, timeframe). The skipped blocks come from the block shuffle draws only.
    """
    bands: list[pd.DataFrame] = []
    shares: list[dict[str, object]] = []
    usage: list[dict[str, object]] = []
    for (era, timeframe), segment in inputs.items():
        of_segment = episodes[(episodes["era"] == era) & (episodes["timeframe"] == timeframe)]
        real = shape_stats(of_segment, symbols_expected=list(segment.bars))
        for null in NULLS:
            band = against_band(real, [outcome.shapes for outcome in outcomes[(null, era, timeframe)]])
            bands.append(_tag_null(_tag(band, era, timeframe), null))

            compared = band["distance"].notna()
            n_rows = int(compared.sum())
            n_outside = int(band.loc[compared, "outside"].sum())
            consistent, p = outside_share_consistent(n_outside, n_rows) if n_rows else (None, None)
            shares.append(
                {
                    "null": null,
                    "era": era,
                    "timeframe": timeframe,
                    "rows": n_rows,
                    "outside": n_outside,
                    "share": n_outside / n_rows if n_rows else None,
                    "p": p,
                    "consistent": consistent,
                }
            )

        for symbol in segment.bars:
            skipped = [outcome.skipped[symbol] for outcome in outcomes[(NULL_NAME, era, timeframe)]]
            mean = math.fsum(skipped) / len(skipped)
            usage.append(
                {
                    "era": era,
                    "timeframe": timeframe,
                    "symbol": symbol,
                    "draws": len(skipped),
                    "meanSkippedShare": mean,
                    "flagged": era == "perp" and mean > SKIPPED_BLOCKS_FLAG,
                }
            )
    return _stack(bands), pd.DataFrame(shares), pd.DataFrame(usage)


def _utc(ms: int) -> str:
    return (_EPOCH_UTC + timedelta(milliseconds=ms)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _data_table(data: dict[str, CoinData], settings: Settings) -> pd.DataFrame:
    """Per coin, era and loaded timeframe: bars, first open, last close and funding rows.

    The perp rows also carry the coin's configured perp start, its first perp bar and the time between them. The
    spot rows of 1h and 1d carry `offGridDropped`, the spot bars dropped for an open time off the grid.
    """
    rows: list[dict[str, object]] = []
    for symbol, coin in data.items():
        for era in ERAS:
            for timeframe in _loaded_timeframes(settings.timeframes):
                frame = coin.bars[era][timeframe]
                first = int(frame["openTime"].iloc[0]) if len(frame) else None
                last = int(frame["openTime"].iloc[-1]) + INTERVAL_MS[timeframe] if len(frame) else None
                listed = timeframe in settings.timeframes
                is_perp = era == "perp"
                off_grid = coin.off_grid.get(timeframe) if era == "spot" else None
                rows.append(
                    {
                        "era": era,
                        "timeframe": timeframe,
                        "symbol": symbol,
                        "bars": len(frame),
                        "firstOpen": first,
                        "lastClose": last,
                        "firstOpenUtc": None if first is None else _utc(first),
                        "lastCloseUtc": None if last is None else _utc(last),
                        "fundingRows": len(coin.funding) if is_perp else None,
                        "perpStartConfigured": coin.perp_start_configured if is_perp else None,
                        "firstPerpBar": coin.first_perp_bar if is_perp else None,
                        "unreadPerpMs": coin.unread_perp_ms if is_perp else None,
                        "listed": listed,
                        "spotFileMissing": era == "spot" and timeframe in coin.spot_missing,
                        "inSegment": listed and len(frame) >= MIN_SEGMENT_BARS,
                        "offGridDropped": None if off_grid is None else off_grid.dropped,
                    }
                )
    out = pd.DataFrame(rows)
    return out.astype(
        {
            "firstOpen": "Int64",
            "lastClose": "Int64",
            "fundingRows": "Int64",
            "perpStartConfigured": "Int64",
            "firstPerpBar": "Int64",
            "unreadPerpMs": "Int64",
            "offGridDropped": "Int64",
        }
    )


# Report.


def funding_rule_flagged(uncovered_at_change: int, trades: int) -> bool:
    """Clarification 20: more than 1% of a row's trades are uncovered and sit at an interval change."""
    if not 0 <= uncovered_at_change <= trades:
        raise ValueError(f"need 0 <= uncovered_at_change <= trades, got {uncovered_at_change} and {trades}")
    # Whole numbers on both sides, so that exactly 1% never reads as more than 1%.
    return uncovered_at_change * 100 > trades * FUNDING_RULE_PERCENT


def _funding_section(records: pd.DataFrame) -> str:
    perp = records[records["era"] == "perp"]
    flagged = [
        record_id
        for record_id, changed, trades in zip(
            perp["recordId"], perp["fundingUncoveredAtChange"], perp["trades"], strict=True
        )
        if funding_rule_flagged(int(changed), int(trades))
    ]
    totals = (
        f"Summed over the {len(perp)} perp rows of records.csv: {int(perp['trades'].sum())} trades, "
        f"{int(perp['fundingUncovered'].sum())} read funding not included, "
        f"{int(perp['fundingUncoveredAtChange'].sum())} of those sit at a funding interval change. "
        "This is a sum over table rows, a trade can appear in more than one row, not a portfolio figure."
    )
    if flagged:
        warning = (
            "In each of these rows more than 1% of the trades are uncovered at a funding interval change. "
            "Their funding figures (fundingCovered, coveredNetPerTrade, coveredNetPerTradeWithFunding) must "
            "not be read before the coverage rule is looked at."
        )
        return "\n\n".join([f"FUNDING RULE CHECK: {', '.join(flagged)}", warning, totals])
    clear = "No perp row has more than 1% of its trades uncovered at a funding interval change."
    return "\n\n".join(["## Funding rule check", clear, totals])


def _text(value: object) -> str:
    if value is None or value is pd.NA:
        return "n/a"
    if isinstance(value, (float, np.floating)):
        return "n/a" if math.isnan(value) else f"{value:.6g}"
    return str(value)


def _markdown_table(frame: pd.DataFrame, columns: Sequence[str]) -> str:
    lines = [f"| {' | '.join(columns)} |", f"| {' | '.join('---' for _ in columns)} |"]
    for row in frame[list(columns)].itertuples(index=False, name=None):
        lines.append(f"| {' | '.join(_text(value) for value in row)} |")
    return "\n".join(lines)


def _furthest_section(band: pd.DataFrame) -> str:
    parts = [
        "## Table 4 rows furthest outside their band\n\n"
        f"Each null on its own: the band of the {NULL_NAME} draws, then the band of the {SIGN_NULL_NAME} draws."
    ]
    columns = ("era", "timeframe", "symbol", "definition", "feature", "real", "low", "high", "distance")
    for null in NULLS:
        of_null = band[band["null"] == null]
        outside = of_null[of_null["distance"] > 0.0].sort_values("distance", ascending=False, kind="mergesort").head(3)
        if outside.empty:
            parts.append(f"### Null {null}\n\nNo row of table4.csv lies outside its band under this null.")
        else:
            parts.append(f"### Null {null}\n\n{_markdown_table(outside, columns)}")
    return "\n\n".join(parts)


def _flagged_coins(usage: pd.DataFrame, timeframe: str) -> list[str]:
    of_timeframe = usage[usage["flagged"] & (usage["timeframe"] == timeframe)]
    return of_timeframe["symbol"].tolist()


def _share_section(shares: pd.DataFrame, usage: pd.DataFrame) -> str:
    beside = [
        (", ".join(_flagged_coins(usage, timeframe)) or "none") if era == "perp" and null == NULL_NAME else "n/a"
        for null, era, timeframe in zip(shares["null"], shares["era"], shares["timeframe"], strict=True)
    ]
    shown = shares.assign(perpCoinsOver25PercentSkipped=beside)
    return (
        "## Share of Table 4 rows outside the band\n\n"
        "From table4_share.csv, one row per null. The p value is a two sided binomial test against a share of "
        "10%, over the rows that have a distance. `consistent` means p above 0.01. Only the block shuffle skips "
        "blocks, so the sign surrogate rows read n/a in the last column.\n\n"
        + _markdown_table(shown, (*shares.columns, "perpCoinsOver25PercentSkipped"))
    )


def _lateness_section(summary: pd.DataFrame) -> str:
    title = "## BTCUSDT lateness at 1h and 1d"
    chosen = summary[(summary["symbol"] == "BTCUSDT") & summary["timeframe"].isin(["1h", "1d"])]
    if chosen.empty:
        return f"{title}\n\ntable3_summary.csv holds no BTCUSDT row at 1h or 1d."
    columns = ("era", "timeframe", "signal", "legs", "missed", "medianDelayBars", "medianShareAhead")
    return (
        f"{title}\n\nOver the complete D1 legs with k = 4. The share ahead uses the leg's end, a label, so it is "
        f"not a tradable result.\n\n{_markdown_table(chosen, columns)}"
    )


def _usage_section(usage: pd.DataFrame) -> str:
    title = "## Skipped surrogate blocks (block shuffle only)"
    flagged = usage[usage["flagged"]]
    if flagged.empty:
        return f"{title}\n\nNo perp coin skips more than 25% of the blocks on average. All shares are in usage.csv."
    columns = ("era", "timeframe", "symbol", "draws", "meanSkippedShare")
    return f"{title}\n\nPerp coins above 25% on average (usage.csv).\n\n{_markdown_table(flagged, columns)}"


def _left_out_section(table: pd.DataFrame) -> str:
    lines = [
        "## Coins left out of segments",
        "",
        f"A coin is tested in an era and timeframe only with at least {MIN_SEGMENT_BARS} bars there.",
        "",
    ]
    left_out = table[table["listed"] & ~table["inSegment"]]
    if left_out.empty:
        lines.append("Every coin is in every segment.")
    for row in left_out.itertuples(index=False):
        reason = "no spot file" if row.spotFileMissing else f"{row.bars} bars"
        lines.append(f"- {row.era} {row.timeframe} {row.symbol}: left out ({reason})")
    missing = table[table["spotFileMissing"]]
    if not missing.empty:
        lines.extend(["", "Spot files that are missing, so the coin has no spot era there:", ""])
        lines.extend(f"- {row.symbol} {row.timeframe}" for row in missing.itertuples(index=False))
    return "\n".join(lines)


def _days(ms: int) -> str:
    return f"{round(ms / DAY_MS, 2):g}"


def _perp_start_section(data: dict[str, CoinData], source: str) -> str:
    """The coins whose configured perp start is earlier than their first pulled bar, and where the starts come from."""
    lines = ["## Perp listings before the pulled bars", "", f"Source of the configured perp starts: {source}", ""]
    gaps = [(symbol, coin) for symbol, coin in data.items() if coin.unread_perp_ms > 0]
    if not gaps:
        lines.append("Every perp's bars start at its listing.")
    for symbol, coin in gaps:
        lines.append(
            f"- {symbol}: the perp was listed {_utc(coin.perp_start_configured)[:10]}, the pulled bars start "
            f"{_utc(coin.first_perp_bar)[:10]}, the {_days(coin.unread_perp_ms)} days between belong to neither era"
        )
    return "\n".join(lines)


def _spot_header(table: pd.DataFrame) -> str:
    """For the top of the report: the coins whose spot era a row does not hold, and why."""
    dropped = table[(table["era"] == "spot") & table["listed"] & ~table["inSegment"]]
    if dropped.empty:
        return "Spot era dropped for no coin: every spot row holds all the coins."
    items = [
        f"{row.symbol} {row.timeframe} "
        f"({'no spot file' if row.spotFileMissing else f'{row.bars} spot bars before the perp'})"
        for row in dropped.itertuples(index=False)
    ]
    return (
        "Spot era dropped, so these spot rows hold fewer coins and say nothing about the coins left out: "
        f"{'; '.join(items)}."
    )


def _counts_text(counts: OverlayCounts) -> str:
    return f"{counts.pulled} pulled, {counts.replaced} also in the export, {counts.differ} differ"


def _bars_header(data: dict[str, CoinData]) -> list[str]:
    """For the top of the report: per perp series, the bars summed over the coins and how many the export replaced.

    Lines for the spot bars dropped off their grid follow, none when no bar was dropped.
    """
    lines = []
    for timeframe in PERP_PULLS:
        total = OverlayCounts(
            pulled=sum(coin.overlay[timeframe].pulled for coin in data.values()),
            replaced=sum(coin.overlay[timeframe].replaced for coin in data.values()),
            differ=sum(coin.overlay[timeframe].differ for coin in data.values()),
        )
        lines.append(
            f"Perp {timeframe} bars from the pulls, summed over {len(data)} coins: {_counts_text(total)} "
            "(the export's bar is used where the two differ)."
        )
    return [*lines, *_off_grid_lines(data)]


def _nulls_header(settings: Settings) -> str:
    """For the top of the report: the two nulls and what each is used for."""
    return (
        f"Two nulls, {settings.draws} draws of each for every segment: {NULL_NAME} is the tested null of the "
        f"charged lines (`p`), {SIGN_NULL_NAME} is the second null (`pSign`, `nullsDisagree`, not tested). "
        "Table 4 shows the band of each."
    )


def _threshold_section(thresholds: pd.DataFrame) -> str:
    columns = ["era", "timeframe", "symbol"]
    rows = []
    for key, group in thresholds.groupby(columns, sort=False):
        counts = dict(zip(group["parameter"], group["barsWithoutThreshold"], strict=True))
        rows.append((*key, *(counts[w] for w in D5_W)))
    names = [*columns, *(f"w = {w}" for w in D5_W)]
    return "## D5 bars without a threshold\n\nFrom thresholds.csv.\n\n" + _markdown_table(
        pd.DataFrame(rows, columns=names), names
    )


def _limits_section(settings: Settings) -> str:
    return "\n".join(
        [
            "## What this cannot show",
            "",
            f"- Run A covers {len(settings.symbols)} signal coins that all survived. It says nothing about coins "
            "that failed or were delisted.",
            "- The D1 and D3 labels use the future. A D1 pivot and end, every D3 run and the end of a D5 run are "
            "known only later, and so is the share of a leg still ahead.",
            "- Spot-era trades were not tradable short at the time. They pay a perp cost on spot prices and no "
            "funding.",
            f"- The {NULL_NAME} surrogate keeps the drift and the order of returns only inside a block and breaks "
            "it across blocks, so it removes volatility clustering. It is the tested null of every charged line "
            "(`p`).",
            "- The sign surrogate keeps every bar's absolute return and gives each bar position one random sign "
            "shared by all coins. It removes drift, so a rule that is long most of the time in a rising market "
            "beats it by drift alone: read `pSign` of a rule line against `pSign` of the baseline line of the same "
            "timeframe and era.",
            "- `pSign` and `nullsDisagree` are extra figures and are not tested. `nullsDisagree` is set where "
            f"exactly one of `p` and `pSign` is at or below {SIGNIFICANCE}.",
            f"- A p value over {len(RULES) * len(settings.timeframes)} rows and two eras is not corrected for the "
            "number of rows.",
            "- Nothing here is a claim.",
        ]
    )


def _cost_text(symbols: Sequence[str]) -> str:
    slippage = ", ".join(f"{s} {costs.slippage_bps(s, None, tail_bps=None):g} bps" for s in sorted(symbols))
    return (
        f"Per side: taker fee {costs.BINANCE_FUTURES_TAKER_FEE * 10_000:g} bps plus slippage ({slippage}), "
        "charged at entry and at exit, also for a trade marked at the end of the data. Spot-era trades pay the "
        "same perp cost. Funding is not in the tested figure."
    )


def _write_csv(frame: pd.DataFrame, run_dir: Path, name: str) -> str:
    frame.assign(mark=MARK).to_csv(run_dir / name, index=False, lineterminator="\n")
    return name


def _write_catalogue(episodes: pd.DataFrame, run_dir: Path) -> str:
    table = pa.Table.from_pandas(episodes, preserve_index=False)
    metadata = {**(table.schema.metadata or {}), b"mark": MARK.encode("utf-8")}
    pq.write_table(table.replace_schema_metadata(metadata), run_dir / CATALOGUE_FILE)
    return CATALOGUE_FILE


def _write_parquet(tables: Sequence[pa.Table], schema: pa.Schema, run_dir: Path, name: str) -> str:
    """Write the tables in order under a fixed schema, one row group each. No table gives a valid empty file."""
    with pq.ParquetWriter(run_dir / name, schema.with_metadata({b"mark": MARK.encode("utf-8")})) as writer:
        for table in tables:
            writer.write_table(table)
    return name


def _check_daily(daily: pd.DataFrame, records: pd.DataFrame) -> None:
    """Refuse a daily series that does not add up to the figures the run reports.

    For every line and segment the days' `net` over their `bars` must equal the reported net per bar, and the
    days' `bars` the reported bar count.
    """
    sums = daily.groupby(["recordId", "era"], sort=True)[["net", "bars"]].sum()
    reported = records.set_index(["recordId", "era"])[["net", "bars"]]
    if set(sums.index) != set(reported.index):
        missing = sorted(set(reported.index) ^ set(sums.index))
        raise ValueError(f"daily.parquet and records.csv disagree on their lines and segments: {missing[:5]}")
    for key, row in sums.iterrows():
        expected = reported.loc[key]
        if int(row["bars"]) != int(expected["bars"]):
            raise ValueError(
                f"daily.parquet holds {int(row['bars'])} bars for {key}, the run reports {expected['bars']}"
            )
        if not math.isclose(
            row["net"] / row["bars"], expected["net"], rel_tol=CONSISTENCY_REL_TOL, abs_tol=CONSISTENCY_ABS_TOL
        ):
            raise ValueError(
                f"daily.parquet gives {row['net'] / row['bars']!r} net per bar for {key}, the run reports "
                f"{expected['net']!r}"
            )


def run(context: Context, planned: list[Planned]) -> StudyOutput:
    """Compute the atlas, the surrogate draws and every planned record, and write the table files."""
    settings = parse_config(context.config)
    workers = worker_count()
    data = load_market(context, settings)
    inputs = draw_inputs(data, settings)

    # Everything on the real bars first, so that a failed check does not cost the draws.
    tables = _describe(data, inputs, settings.vol_split)
    scored, kept = _score_real(data, inputs)
    outcomes = _run_draws(inputs, settings, workers)
    band, shares, usage = _against_chance(tables["catalogue"], inputs, outcomes)

    specs = {rule.record_id(timeframe): (rule, timeframe) for rule in RULES for timeframe in settings.timeframes}
    cost_text = _cost_text(settings.symbols)
    results: list[Result] = []
    record_rows: list[dict[str, object]] = []
    year_rows: list[dict[str, object]] = []
    null_frames: list[pd.DataFrame] = []
    for item in planned:
        if item.record_id == STUDY_RECORD:
            note = "The catalogue and Tables 1 to 4 are in the artifacts of this run."
            results.append(Result(record_id=item.record_id, notes=note))
            continue
        rule, timeframe = specs[item.record_id]
        segments: list[Segment] = []
        notes: list[str] = []
        for era in ERAS:
            if (era, timeframe) not in inputs:
                continue
            pooled, extra = scored[(era, timeframe)][rule]
            draws = np.array(
                [outcome.nets[rule] for outcome in outcomes[(NULL_NAME, era, timeframe)]], dtype=np.float64
            )
            sign_draws = np.array(
                [outcome.nets[rule] for outcome in outcomes[(SIGN_NULL_NAME, era, timeframe)]], dtype=np.float64
            )
            p = r4_stats.p_value(pooled["net"], draws)
            p_sign = r4_stats.p_value(pooled["net"], sign_draws)
            disagree = (p <= SIGNIFICANCE) != (p_sign <= SIGNIFICANCE)
            segments.append(
                Segment(
                    label=era,
                    years=tuple(Year(year=y, n=n, gross=g, net=v) for y, n, g, v in pooled["years"]),
                    gross=pooled["gross"],
                    net=pooled["net"],
                    observed=pooled["net"],
                    null_draws=draws,
                    null_name=NULL_NAME,
                    # The runner takes numbers only, so the flag is 1.0 or 0.0 here and a bool in records.csv.
                    extra={**extra, "pSign": p_sign, "nullsDisagree": float(disagree)},
                )
            )
            keys = {"recordId": item.record_id, "timeframe": timeframe, "era": era}
            record_rows.append(
                {
                    **keys,
                    "kind": item.kind,
                    "family": rule.family,
                    "parameter": rule.parameter,
                    "lag": rule.lag,
                    "coins": " ".join(inputs[(era, timeframe)].bars),
                    "observed": pooled["net"],
                    "p": p,
                    "pSign": p_sign,
                    "nullsDisagree": disagree,
                    "nullDraws": len(draws),
                    "gross": pooled["gross"],
                    "net": pooled["net"],
                    **extra,
                    "cost": cost_text,
                    "note": SPOT_NOTE if era == "spot" else "",
                }
            )
            year_rows.extend({**keys, "year": y, "n": n, "gross": g, "net": v} for y, n, g, v in pooled["years"])
            for null, values in ((NULL_NAME, draws), (SIGN_NULL_NAME, sign_draws)):
                null_frames.append(
                    pd.DataFrame({**keys, "null": null, "draw": np.arange(len(values)), "netPerBar": values})
                )
            if era == "spot":
                notes.append(f"Spot segment: {SPOT_NOTE}.")
        flagged = _flagged_coins(usage, timeframe)
        if flagged:
            notes.append(f"Perp segment: more than 25% of the surrogate blocks are skipped for {', '.join(flagged)}.")
        results.append(
            Result(record_id=item.record_id, cost=cost_text, segments=tuple(segments), notes=" ".join(notes))
        )

    records = pd.DataFrame(record_rows, columns=list(RECORD_COLUMNS))
    data_table = _data_table(data, settings)
    run_dir = context.run_dir
    run_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "table1.csv": tables["table1"],
        "table2.csv": tables["table2"],
        "table3_overlap.csv": tables["table3_overlap"],
        "table3_lateness.csv": tables["table3_lateness"],
        "table3_summary.csv": tables["table3_summary"],
        "table4.csv": band,
        "table4_share.csv": shares,
        "thresholds.csv": tables["thresholds"],
        "usage.csv": usage,
        "records.csv": records,
        "years.csv": pd.DataFrame(year_rows),
        "nulls.csv": pd.concat(null_frames, ignore_index=True),
        "data.csv": data_table,
    }
    # Lines in the order of the files: record id, then era. Each line's tables are already in symbol order.
    lines = sorted(kept, key=lambda key: (key[2].record_id(key[1]), key[0]))
    daily_tables = [kept[line][0] for line in lines]
    trade_tables = [kept[line][1] for line in lines]
    _check_daily(pa.concat_tables(daily_tables).to_pandas(), records)
    artifacts = [_write_catalogue(tables["catalogue"], run_dir)]
    artifacts.extend(_write_csv(frame, run_dir, name) for name, frame in files.items())
    artifacts.append(_write_parquet(daily_tables, DAILY_SCHEMA, run_dir, DAILY_FILE))
    artifacts.append(_write_parquet(trade_tables, TRADES_SCHEMA, run_dir, TRADES_FILE))

    tercile_text = (
        "The volatility tercile of an episode is read at its tStart from the coin's spot-era 1h and 1d bars "
        "followed by its perp bars: it splices spot before perp."
        if settings.vol_split
        else VOL_WITHHELD
    )
    catalogue_section = (
        f"## Catalogue\n\n{CATALOGUE_FILE} holds {len(tables['catalogue'])} episodes. The pooled rows of "
        "table1.csv add up to the same number, in every era and timeframe and in all.\n\n"
        f"{tercile_text} The perp era of a coin and timeframe starts at the firstOpen of its perp row in data.csv."
    )
    series_section = (
        "## Daily series and trades\n\n"
        f"{DAILY_FILE} holds {sum(table.num_rows for table in daily_tables)} rows. A row is one charged line, "
        "segment, coin and UTC day that holds at least one bar of the segment, with the sums of the day's per bar "
        "gross, cost, net, long net and short net. For 1w a bar is a week, so a row is the week's bar on the day "
        "it opens and `bars` is 1.\n\n"
        f"{TRADES_FILE} holds {sum(table.num_rows for table in trade_tables)} rows. A row is one trade of a charged "
        "line, segment and coin, as `rule_trades` built it, with its net of cost and, for perp, the funding columns "
        "of `trade_funding`. Spot trades hold no funding.\n\n"
        "The daily series and the trades are the run's own returns, written so that no later reading needs a "
        "second charged run. No figure is tested on them here."
    )
    config_section = f"## Config\n\n```json\n{json.dumps(context.config, indent=2, sort_keys=True)}\n```"
    sections = [
        _funding_section(records),
        catalogue_section,
        series_section,
        _furthest_section(band),
        _share_section(shares, usage),
        _lateness_section(tables["table3_summary"]),
        _usage_section(usage),
        _left_out_section(data_table),
        _perp_start_section(data, settings.perp_start_source),
        _threshold_section(tables["thresholds"]),
        config_section,
        _limits_section(settings),
    ]
    header = [_spot_header(data_table), *_bars_header(data), _nulls_header(settings)]
    if not settings.vol_split:
        header.append(VOL_WITHHELD)
    return StudyOutput(results=results, sections=sections, artifacts=artifacts, header=header)


# Timing tool (clarification 24).


def _time_draws(inputs: Inputs, settings: Settings, workers: int) -> None:
    """Time draw 0 of each null for every segment and print what the full number of draws would take.

    No figure is printed. A segment's line holds both nulls, and the total is the sum over both.
    """
    total = 0.0
    for era in ERAS:
        for timeframe in settings.timeframes:
            if (era, timeframe) not in inputs:
                print(f"{era} {timeframe}: no coin has at least {MIN_SEGMENT_BARS} bars, no draws")
                continue
            segment = inputs[(era, timeframe)]
            with_d3 = sum(include_d3(timeframe, draw, settings) for draw in range(settings.draws))
            projected = 0.0
            timed: list[str] = []
            for null in settings.nulls:
                started = time.perf_counter()
                outcome = surrogate_draw(inputs, settings.seed, DrawTask(era, timeframe, 0, True, null))
                seconds = time.perf_counter() - started
                work = with_d3 * seconds + (settings.draws - with_d3) * (seconds - outcome.d3_seconds)
                projected += work / min(workers, settings.draws)
                timed.append(f"{null} one draw {seconds:.2f} s (D3 {outcome.d3_seconds:.2f} s)")
            total += projected
            print(
                f"{era} {timeframe}: {len(segment.bars)} coins, {sum(map(len, segment.bars.values()))} bars, "
                f"{', '.join(timed)}, projected {projected:.0f} s for {settings.draws} draws of each null "
                f"with D3 in {with_d3}",
                flush=True,
            )
    print(
        f"total: {total / 3600:.2f} hours of surrogate draws of both nulls at {WORKERS_ENV}={workers}, "
        "assuming that the workers do not slow each other"
    )


# Preflight: the inputs of a run, counted. No draw, no score, no return, position or episode.

DAY_LAST_HOUR_MS = DAY_MS - INTERVAL_MS["1h"]  # the 23:00 UTC 1h bar opens this long after midnight


def missing_steps(frame: pd.DataFrame, step: int) -> int:
    """The bar times missing between the first and the last open of a frame: span / step + 1 minus the bar count."""
    if frame.empty:
        return 0
    times = frame["openTime"]
    return int((int(times.iloc[-1]) - int(times.iloc[0])) // step + 1 - len(frame))


def flat_zero_volume(frame: pd.DataFrame) -> int:
    """The bars with volume 0 and open = high = low = close."""
    flat = (frame["open"] == frame["high"]) & (frame["high"] == frame["low"]) & (frame["low"] == frame["close"])
    return int(((frame["volume"] == 0) & flat).sum())


def day_close_mismatches(daily: pd.DataFrame, hourly: pd.DataFrame) -> tuple[int, int]:
    """For the days with a 1d bar and a 1h bar opening at 23:00 UTC: how many closes differ, and the days compared.

    Closes are equal when `np.isclose` says so with a relative tolerance of 1e-9 and none absolute.
    """
    last_hour = hourly[hourly["openTime"] % DAY_MS == DAY_LAST_HOUR_MS]
    hour_close = pd.DataFrame({"openTime": last_hour["openTime"] - DAY_LAST_HOUR_MS, "hourClose": last_hour["close"]})
    joined = daily[["openTime", "close"]].merge(hour_close, on="openTime")
    if joined.empty:
        return 0, 0
    same = np.isclose(
        joined["close"].to_numpy(dtype=np.float64), joined["hourClose"].to_numpy(dtype=np.float64), rtol=1e-9, atol=0.0
    )
    return int((~same).sum()), len(joined)


def _membership(coin: CoinData, era: str, timeframe: str, settings: Settings) -> str:
    if timeframe not in settings.timeframes:
        return "not a configured timeframe"
    if era == "spot" and timeframe in coin.spot_missing:
        return "left out (no spot file)"
    bars = len(coin.bars[era][timeframe])
    return "in segment" if bars >= MIN_SEGMENT_BARS else f"left out ({bars} bars)"


def _bars_lines(data: dict[str, CoinData], settings: Settings) -> list[str]:
    lines = []
    for symbol, coin in data.items():
        for era in ERAS:
            for timeframe in _loaded_timeframes(settings.timeframes):
                frame = coin.bars[era][timeframe]
                step = INTERVAL_MS[timeframe]
                first = _utc(int(frame["openTime"].iloc[0])) if len(frame) else "n/a"
                last = _utc(int(frame["openTime"].iloc[-1]) + step) if len(frame) else "n/a"
                lines.append(
                    f"{symbol} {era} {timeframe}: {len(frame)} bars, first open {first}, last close {last}, "
                    f"{missing_steps(frame, step)} missing steps, {flat_zero_volume(frame)} flat zero-volume bars, "
                    f"{_membership(coin, era, timeframe, settings)}"
                )
    return lines


def _overlay_lines(data: dict[str, CoinData]) -> list[str]:
    """One line per coin and perp series: the pulled bars, those also in the export, those that differ."""
    return [
        f"{symbol} perp {timeframe}: {_counts_text(counts)} (the export's bar is used)"
        for symbol, coin in data.items()
        for timeframe, counts in coin.overlay.items()
    ]


def _off_grid_lines(data: dict[str, CoinData]) -> list[str]:
    """One line per coin and spot timeframe that dropped a bar for an open time off its grid, none otherwise."""
    return [
        f"{symbol} spot {timeframe}: {found.dropped} bars off the {timeframe} grid dropped, "
        f"{_utc(found.first)} to {_utc(found.last)}"
        for symbol, coin in data.items()
        for timeframe, found in coin.off_grid.items()
        if found.dropped and found.first is not None and found.last is not None
    ]


def _day_close_lines(data: dict[str, CoinData]) -> list[str]:
    lines = []
    for symbol, coin in data.items():
        for era in ERAS:
            differ, compared = day_close_mismatches(coin.bars[era]["1d"], coin.bars[era]["1h"])
            lines.append(
                f"{symbol} {era}: {differ} of {compared} days have a 1d close that differs from the close of the "
                "23:00 UTC 1h bar"
            )
    return lines


def _perp_start_lines(data: dict[str, CoinData]) -> list[str]:
    return [
        f"{symbol}: configured perp start {_utc(coin.perp_start_configured)}, first perp bar "
        f"{_utc(coin.first_perp_bar)}, {_days(coin.unread_perp_ms)} days between"
        for symbol, coin in data.items()
    ]


def _segment_lines(data: dict[str, CoinData], settings: Settings) -> list[str]:
    lines = []
    for era in ERAS:
        for timeframe in settings.timeframes:
            kept, under = _by_floor({symbol: coin.bars[era][timeframe] for symbol, coin in data.items()})
            left_out = ", ".join(f"{symbol} ({bars} bars)" for symbol, bars in under.items()) or "none"
            if not kept:
                lines.append(f"{era} {timeframe}: no segment, left out {left_out}")
                continue
            lines.append(
                f"{era} {timeframe}: in {', '.join(kept)}; left out {left_out}; "
                f"{sum(map(len, kept.values()))} bars of the coins in"
            )
    return lines


def preflight_report(data: dict[str, CoinData], settings: Settings) -> list[str]:
    """The sealed-span line, then the six blocks of `preflight`, each under a heading, set apart by a blank line."""
    blocks = (
        ("Bars per coin, market and timeframe", _bars_lines(data, settings)),
        ("Perp bars of the pulls and the export", _overlay_lines(data)),
        ("Spot bars off their grid, dropped", _off_grid_lines(data) or [NO_OFF_GRID]),
        ("1d closes against the 23:00 UTC 1h close of the same day", _day_close_lines(data)),
        ("Perp start per coin", _perp_start_lines(data)),
        (f"Segments, a coin is in with at least {MIN_SEGMENT_BARS} bars", _segment_lines(data, settings)),
    )
    lines: list[str] = [
        f"Exploration ends before {EXPLORE_END}. The span from there to {HISTORY_END} is sealed and not read.",
        "",
    ]
    for position, (heading, body) in enumerate(blocks):
        if position:
            lines.append("")
        lines.extend([heading, *body])
    return lines


def preflight_failures(data: dict[str, CoinData], settings: Settings) -> list[str]:
    """One line for each configured timeframe in which no coin reaches the floor in the perp era."""
    return [
        f"preflight: no coin reaches {MIN_SEGMENT_BARS} bars in perp {timeframe}"
        for timeframe in settings.timeframes
        if not _by_floor({symbol: coin.bars["perp"][timeframe] for symbol, coin in data.items()})[0]
    ]


def _read_inputs(path: str) -> tuple[Settings, dict[str, CoinData]]:
    """The validated config and the coins of a config file."""
    with open(path, encoding="utf-8") as handle:
        config = json.load(handle)
    runner.validate_config(config)
    settings = parse_config(config)
    data = _load_coins(
        data_directories(config), settings.timeframes, tuple(sorted(settings.symbols)), settings.perp_start
    )
    return settings, data


def main(argv: Sequence[str] | None = None) -> int:
    """`preflight --config FILE` prints counts of the loaded bars and the segment table, `time --config FILE` times the
    surrogate draws. Neither writes a file or a log, and `preflight` makes no draw. Exit 2 for a bad config. `preflight`
    exits 1 when a configured timeframe has no perp segment at the floor of `MIN_SEGMENT_BARS` bars. Its block after
    the perp overlay counts lists the spot bars dropped for an open time off the grid of their timeframe, or says that
    none is. `time` prints the same lines (none when no bar was dropped) after the overlay counts.

    The config also holds `perp_start` (a start time in ms for each symbol), `perp_start_source` and `vol_split`
    (false withholds the volatility tercile: no volatility state is computed, in any command).
    """
    parser = argparse.ArgumentParser(prog="python -m sandbox.studies.m1_atlas")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("preflight", "time"):
        commands.add_parser(name).add_argument("--config", required=True)
    args = parser.parse_args(argv)

    try:
        settings, data = _read_inputs(args.config)
        workers = worker_count() if args.command == "time" else 1
    except (OSError, ValueError, runner.RunnerError) as exc:
        print(f"bad config: {exc}", file=sys.stderr)
        return 2

    if args.command == "preflight":
        print("\n".join(preflight_report(data, settings)))
        failures = preflight_failures(data, settings)
        for line in failures:
            print(line, file=sys.stderr)
        return 1 if failures else 0

    for line in [*_overlay_lines(data), *_off_grid_lines(data)]:
        print(line)
    _time_draws(draw_inputs(data, settings), settings, workers)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
