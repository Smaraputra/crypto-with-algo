"""Study T1: time-series rules with exits on the ten signal coins. SANDBOX, exploration, no claim.

Part 1 holds the config, the plan, the look-ahead cases, the real pass of every line (`score_real`) and the preflight.
Part 2 holds the two nulls (200 draws each of the block shuffle and the sign flip, the exit logic re-run on every
surrogate), the results for the runner, the artifacts (`trades.parquet`, `daily.parquet`) and their consistency check,
the report and the timing command. The words of the study brief (`briefs/T1-time-series-exits-draft4.md`, draft 4) and
of the build briefs 30c1 and 30c2 govern.

The data are the `um-1h`, `um-1d` and `um-funding` pulls and the export `research-p3c`, read through `sandbox.t1_bars`.
Every bar and every funding row ends before `EXPLORE_END` (2025-01-01 00:00 UTC): the span from there to the end of
history is sealed (owner, 2026-12-02), and nothing here reads or prints a row of it.

`sandbox.runner` runs the study. Look at the inputs first, from `scripts/research/py`. `--preflight` prints plain counts
and the declaration hash that the config must hold, and exits 1 when the config's hash is another. It prints no price,
no return and no figure of a line, and no date from 2025-01-01 on:

    python -m sandbox.studies.t1_time_series --preflight --config CONFIG.json

The environment variable T1_WORKERS (default 1, at most 6) sets the number of worker processes that draw the nulls.
The config has no key for it, and it changes no result. The registered study has no way to change the grid or the draw
counts: `DRAWS` and `SIGN_DRAWS` are module constants that only a test replaces.

`--timing --out DIR` times one pass of every line and one draw of each null on a synthetic ten-coin panel of the real
panel's shape, with one worker, and prints the projection of the whole run and of the artifact size. It reads no real
data, writes no figure of a line and deletes its files:

    python -m sandbox.studies.t1_time_series --timing --out DIR
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import multiprocessing
import os
import re
import resource
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r4 import stats as r4_stats
from sandbox import EXPLORE_END, EXPLORE_END_MS, costs, pulls, runner, t1_bars, t1_cells, t1_declaration, t1_signals
from sandbox.atlas import bar_returns, pooled_per_bar
from sandbox.bars import BAR_COLUMNS, DAY_MS, INTERVAL_MS, resample
from sandbox.calibrate_x1 import code_digest
from sandbox.causality import CausalCase
from sandbox.measures import baseline_episodes, rule_trades, trade_funding
from sandbox.runlog import MARK
from sandbox.runner import Context, Planned, Result, Segment, StudyOutput, Year
from sandbox.surrogates import BLOCK_BARS, joint_sign_surrogates, joint_surrogates
from sandbox.t1_declaration import Cell, Declaration, build_declaration, declaration_hash

STUDY_ID = "t1-time-series"
# The ten signal coins (the study brief, "Data"). `r4.costs.COIN_SLIPPAGE_BPS` prices exactly these. The declaration
# does not hold the list, a test ties it to the costs.
SIGNAL_COINS = (
    "BTCUSDT",
    "ETHUSDT",
    "BNBUSDT",
    "SOLUSDT",
    "XRPUSDT",
    "ADAUSDT",
    "DOGEUSDT",
    "AVAXUSDT",
    "DOTUSDT",
    "LINKUSDT",
)
CONFIG_KEYS = ("include_holdout_a", "include_lockbox", "seed", "sign_seed", "datasets", "declarationHash")
# CHOICE: the config's dataset ids are the declaration's fingerprint names, and the export is the one `research-p3c`.
DATASET_KINDS = {"um-1h": "sums", "um-1d": "sums", "um-funding": "sums", "research-p3c": "export"}
EXPORT_ID = "research-p3c"
HORIZONS = {"1h": "1h", "4h": "4h-8h", "1d": "1d"}
WORKERS_ENV = "T1_WORKERS"
MAX_WORKERS = 6
# CHOICE: M1's floor (`MIN_SEGMENT_BARS`): below it D5-like thresholds and the 200-bar averages have too few bars. T1
# pools ten coins, so a coin under the floor is refused and not left out.
MIN_COIN_BARS = 250
# The extra figure of the views: 5 bps more on every exit that fires inside a bar, as a log return (study brief,
# "Figures and nulls").
STOP_PENALTY = 0.0005
# CHOICE: the look-ahead cases use 1,000 synthetic bars from a fixed seed, with the exit and the delay below for the
# position case: a stop, a signal exit, a flip and the delay arm in one run.
CASE_BARS = 1_000
# The seed register of T1: module 20261220 (`t1_declaration.MODULE_SEED`), sign 20261221 (`SIGN_SEED`), calibration
# 20261222 (`CALIBRATION_SEED`), and this one, 20261230, the fourth: the synthetic frame of the
# causal cases. The draw streams are not seeds of their own: they are `[module or sign seed, 0, timeframe, draw]`
# (`draw_stream`). `TIMING_SEED` below is the timing run's, outside the register.
CASE_SEED = 20261230
CASE_COST = 0.0005
POSITION_ENTRY = "ma10-50"
POSITION_EXIT = "s2sig"
POSITION_DELAY = 1
EXIT_CODES = {kind: code for code, kind in enumerate(t1_cells.EXIT_KINDS, start=1)}

# Part 2. The nulls.
# The trial lines that the study plans and scores: the 672 of the declaration. Like the two draw counts below, no config
# key reaches it and the registered run never changes it. A test replaces it to run a few lines on a tiny panel.
TRIAL_LINES = t1_declaration.trial_lines()
# The number of draws of each null for every trial line (study brief, "Figures and nulls"). The registered run never
# changes them: no config key reaches them, and a test replaces them to run a few draws on a tiny panel.
DRAWS = 200
SIGN_DRAWS = 200
NULL_NAME = "joint-block-shuffle"  # the tested null of every trial line
SIGN_NULL_NAME = "joint-sign-flip"  # `pSign` in the extras, not tested by the runner
# The seed streams of the brief's "Seeds" bullet: `[seed, era code, timeframe code, draw]`. T1 has the perp era only.
ERA_CODE_PERP = 0
TIMEFRAME_CODES = {"1h": 0, "4h": 1, "1d": 2}
SEGMENT_LABEL = "perp"
ERA = "perp"
SKIPPED_BLOCKS_FLAG = 0.25
# CHOICE: the values of M1's tolerances (`m1_atlas.CONSISTENCY_REL_TOL` and `CONSISTENCY_ABS_TOL`), copied.
CONSISTENCY_REL_TOL = 1e-9
CONSISTENCY_ABS_TOL = 1e-15
ROLLING_DAYS = 365
# Part 2. The artifacts.
TRADES_FILE = "trades.parquet"
DAILY_FILE = "daily.parquet"
ARTIFACT_FILES = (TRADES_FILE, DAILY_FILE)
PARTIAL_SUFFIX = ".partial"
PARQUET_COMPRESSION = "zstd"
# Part 2. Timing and size. The panel of the real run: ten coins, the bars of each timeframe, the 675 records.
REAL_BARS = {"1h": 413_500, "4h": 103_400, "1d": 17_200}
REAL_DAYS = 1_827
SIZE_LIMIT_BYTES = 20 * 10**9
HOURS_LIMIT = 12.0
TIMING_WORKERS = 6
# A seed that is none of the three registered ones (20261220, 20261221, 20261222), for the timing draws only.
TIMING_SEED = 515_152
TIMING_START_MS = 1_577_836_800_000  # 2020-01-01 00:00 UTC
TIMING_MIN_DAYS = 30
TERMINATE_CODE = 128 + int(signal.SIGTERM)
HEADER_LINES = (
    f"{MARK}.",
    "History ends 2025-01-01 (exploration end, exclusive). No figure here is a sealed read.",
)

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_WORKERS_RE = re.compile(r"[1-9][0-9]*")
_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})")
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_FIRST_SEALED_YEAR = 2025

__all__ = [
    "ARTIFACT_FILES",
    "CONFIG_KEYS",
    "DRAWS",
    "NULL_NAME",
    "SIGNAL_COINS",
    "SIGN_DRAWS",
    "SIGN_NULL_NAME",
    "ArtifactError",
    "ArtifactReport",
    "Basis",
    "ConfigError",
    "Coin",
    "DrawInput",
    "DrawResult",
    "DrawTask",
    "LineResult",
    "Prepared",
    "Row",
    "Scored",
    "Settings",
    "Terminated",
    "causal_cases",
    "check_files",
    "check_line",
    "cost_of",
    "cost_text",
    "daily_of",
    "daily_table",
    "draw_stream",
    "draw_tasks",
    "load_market",
    "main",
    "parse_config",
    "plan",
    "prepare",
    "project_artifact_bytes",
    "rebuild_declaration",
    "rebuild_returns",
    "rolling_sums",
    "run",
    "run_draws",
    "run_preflight",
    "run_timing",
    "score_baseline",
    "score_line",
    "score_real",
    "score_timeframe",
    "surrogate_draw",
    "surrogate_frames",
    "timing_frames",
    "trades_table",
    "worker_count",
    "write_artifacts",
]


class ConfigError(ValueError):
    """The config or the declaration it names is refused."""


# 1. Config


@dataclass(frozen=True)
class Settings:
    """The validated config. The number of workers is not a key: it comes from `T1_WORKERS` only."""

    module_seed: int
    sign_seed: int
    declaration_hash: str


def _plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def parse_config(config: object) -> Settings:
    """Validate every key of this study's config and return it. Unknown or missing keys are refused, nothing is coerced.

    `seed` is the module seed and `sign_seed` the sign-draw seed: both must equal the declared constants, so no config
    can change the grid or a null. `include_holdout_a` and `include_lockbox` must be true: the study reads the whole
    history before 2025-01-01. `datasets` holds exactly the four datasets of `DATASET_KINDS` (id and kind), each once,
    each with a path. A key that is not listed here is refused, `workers` included.

    # CHOICE: the brief lists an optional `workers` among the config keys and also fixes the worker count by the
    # environment variable `T1_WORKERS`. A config key would enter the config hash and change what the ledger charges for
    # the same study, as M1 and X1 avoid. So `workers` is refused here and only the environment sets it (a test pins
    # this).
    """
    if not isinstance(config, dict):
        raise ConfigError(f"config must be a dict, got {type(config).__name__}")
    missing = [key for key in CONFIG_KEYS if key not in config]
    unknown = sorted(set(config) - set(CONFIG_KEYS))
    if missing or unknown:
        raise ConfigError(f"config keys: missing {missing}, unknown {unknown}")
    for flag in ("include_holdout_a", "include_lockbox"):
        if config[flag] is not True:
            raise ConfigError(f"config[{flag!r}] must be true: T1 reads the whole history before 2025-01-01")
    module_seed = t1_declaration.MODULE_SEED
    sign_seed = t1_declaration.SIGN_SEED
    if not _plain_int(config["seed"]) or config["seed"] != module_seed:
        raise ConfigError(f"config['seed'] must be the module seed {module_seed}")
    if not _plain_int(config["sign_seed"]) or config["sign_seed"] != sign_seed:
        raise ConfigError(f"config['sign_seed'] must be the sign seed {sign_seed}")
    datasets = config["datasets"]
    if not (
        isinstance(datasets, list)
        and len(datasets) == len(DATASET_KINDS)
        and all(isinstance(d, dict) and isinstance(d.get("id"), str) for d in datasets)
        and {d["id"]: d.get("kind") for d in datasets} == DATASET_KINDS
    ):
        raise ConfigError(
            f"config['datasets'] must hold exactly the datasets {DATASET_KINDS} (id and kind), each once, "
            "each with a path"
        )
    declared = config["declarationHash"]
    if not isinstance(declared, str) or not _HEX64.fullmatch(declared):
        raise ConfigError("config['declarationHash'] must be 64 lowercase hex characters")
    return Settings(module_seed=module_seed, sign_seed=sign_seed, declaration_hash=declared)


def worker_count() -> int:
    """The number of worker processes: the environment variable `T1_WORKERS` (a positive integer without a sign or
    leading zero, at most 6), default 1. Anything else is a ValueError. No result depends on it."""
    raw = os.environ.get(WORKERS_ENV)
    if raw is None:
        return 1
    if not _WORKERS_RE.fullmatch(raw):
        raise ValueError(f"{WORKERS_ENV} must be a positive integer, got {raw!r}")
    count = int(raw)
    if count > MAX_WORKERS:
        raise ValueError(f"{WORKERS_ENV} must be at most {MAX_WORKERS}, got {count}")
    return count


def cost_of(symbol: str) -> float:
    """The cost of a side of a coin: the taker fee of `r4/costs.py` plus the coin's slippage there, as a fraction.

    # CHOICE: a copy of the one line of `m1_atlas._cost` (a private name, so not imported). A test ties it to the
    # constants of `r4.costs` and to the costs M1 gives its inputs.
    """
    return costs.cost_per_side(symbol, None, fee=costs.BINANCE_FUTURES_TAKER_FEE, tail_bps=None)


# 2. Declaration and market


def rebuild_declaration(datasets: Sequence[Mapping[str, str]]) -> tuple[Declaration, str]:
    """The declaration of the grid for the fingerprints of this run and the code of `sandbox/`, and its hash.

    `datasets` is the runner's `[{id, sha256}]`. `code_digest` is the function of `calibrate_x1` that X1 uses, imported
    and not copied (CHOICE): it hashes every `*.py` of the `sandbox` folder except `tests`, then the `r4` package.
    """
    sha = {str(d["id"]): str(d["sha256"]) for d in datasets}
    missing = [name for name in t1_declaration.FINGERPRINT_NAMES if name not in sha]
    if missing:
        raise ConfigError(f"the datasets hold no fingerprint for {missing}")
    declaration = build_declaration({name: sha[name] for name in t1_declaration.FINGERPRINT_NAMES}, code_digest())
    return declaration, declaration_hash(declaration)


@dataclass(frozen=True)
class Coin:
    """One coin: its treated bars by timeframe (with their counts) and its raw funding rows."""

    bars: dict[str, t1_bars.CoinBars]
    funding: pd.DataFrame


def _open_expected(directory: Path, expected: str) -> pulls.Pull:
    """Open a pulled folder and check that it holds the dataset the config id says."""
    pull = pulls.open_pull(directory)
    if pull.dataset != expected:
        raise ValueError(f"the folder {directory} holds the dataset {pull.dataset!r}, the config says {expected!r}")
    return pull


def load_market(paths: Mapping[str, Path]) -> dict[str, Coin]:
    """The ten coins in `SIGNAL_COINS` order: every timeframe's treated bars and the funding rows. Reads files."""
    hourly = _open_expected(Path(paths["um-1h"]), "um-1h")
    daily = _open_expected(Path(paths["um-1d"]), "um-1d")
    funding = _open_expected(Path(paths["um-funding"]), "um-funding")
    export = Path(paths[EXPORT_ID])
    market: dict[str, Coin] = {}
    for symbol in SIGNAL_COINS:
        by_timeframe = {
            timeframe: t1_bars.load_coin_bars(daily if timeframe == "1d" else hourly, export, symbol, timeframe)
            for timeframe in t1_bars.TIMEFRAMES
        }
        market[symbol] = Coin(bars=by_timeframe, funding=t1_bars.load_funding_rows(funding, symbol))
    return market


# The market that `plan` loaded, for `run` of the same context to take instead of reading the pulls twice.
_MARKET: dict[str, dict[str, Coin]] = {}


def _market_key(context: Context) -> str:
    return f"{context.config_hash}:{context.commit}"


def bars_of(market: Mapping[str, Coin], timeframe: str) -> dict[str, pd.DataFrame]:
    """The treated frames of every coin at one timeframe, in coin order."""
    return {symbol: coin.bars[timeframe].frame for symbol, coin in market.items()}


def _span(frames: Sequence[pd.DataFrame], step: int) -> tuple[int, int]:
    """First open and last close over the frames of one timeframe.

    # CHOICE: a copy of `m1_atlas._span` for one timeframe.
    """
    filled = [frame["openTime"] for frame in frames if len(frame)]
    return min(int(times.iloc[0]) for times in filled), max(int(times.iloc[-1]) + step for times in filled)


# 3. Plan and look-ahead cases


def plan(context: Context) -> list[Planned]:
    """The 672 trial lines, then the 3 controls, each of configurations 1.

    Refused: a config that `parse_config` refuses, a bad `T1_WORKERS`, a declaration hash that differs from the one
    rebuilt here from the fingerprints of the datasets and the code of `sandbox/`, and a coin with fewer than
    `MIN_COIN_BARS` bars at a timeframe, and a coin and timeframe that hold a bar the cell engine would refuse (a range
    that does not hold its open and close, or a price that is not finite and above 0): that is refused here, naming the
    coin and the timeframe and no value, so that nothing is charged for a run that would stop at scoring. The span of a
    record is the first open to the last close of the ten coins' treated bars at its timeframe, which cannot pass the
    end of exploration.
    """
    settings = parse_config(context.config)
    worker_count()  # a bad value is refused here, before the runner writes the line that charges the run
    _, rebuilt = rebuild_declaration(context.datasets)
    if rebuilt != settings.declaration_hash:
        raise ConfigError(
            f"the declaration hash of the config ({settings.declaration_hash}) differs from the rebuilt one ({rebuilt})"
        )
    market = load_market(context.paths)
    spans: dict[str, tuple[int, int]] = {}
    for timeframe in t1_bars.TIMEFRAMES:
        frames = bars_of(market, timeframe)
        short = {symbol: len(frame) for symbol, frame in frames.items() if len(frame) < MIN_COIN_BARS}
        if short:
            raise ValueError(f"at {timeframe} these coins have fewer than {MIN_COIN_BARS} bars: {short}")
        torn = sorted(symbol for symbol, coin in market.items() if coin.bars[timeframe].bad_bars)
        if torn:
            raise ConfigError(f"at {timeframe} these coins hold a bar that the cell engine refuses: {torn}")
        spans[timeframe] = _span(list(frames.values()), INTERVAL_MS[timeframe])
    _MARKET.clear()
    _MARKET[_market_key(context)] = market
    universe = ",".join(sorted(SIGNAL_COINS))
    planned = [
        Planned(
            record_id=t1_declaration.cell_id(line),
            kind="trial",
            universe=universe,
            span=spans[line.timeframe],
            input="price-ohlcv",
            horizon=HORIZONS[line.timeframe],
            target="direction",
            configurations=1,
        )
        for line in TRIAL_LINES
    ]
    planned.extend(
        Planned(
            record_id=control_id,
            kind="control",
            universe=universe,
            span=spans[timeframe],
            input="price-ohlcv",
            horizon=HORIZONS[timeframe],
            target="control",
            configurations=1,
        )
        for timeframe, control_id in zip(t1_declaration.TIMEFRAMES, t1_declaration.control_ids(), strict=True)
    )
    return planned


def walk_frame(seed: int, n: int = CASE_BARS) -> pd.DataFrame:
    """A random-walk bar frame of hourly bars: open, high, low, close with regimes of drift and fat tails."""
    rng = np.random.default_rng(seed)
    drift = np.repeat(rng.normal(0.0, 0.002, n // 60 + 1), 60)[:n]
    ret = drift + 0.008 * rng.standard_t(4, n)
    log_close = np.log(100.0) + np.cumsum(ret)
    close = np.exp(log_close)
    open_ = np.exp(log_close - ret)
    high = np.maximum(open_, close) * np.exp(np.abs(rng.normal(0.0, 0.006, n)))
    low = np.minimum(open_, close) * np.exp(-np.abs(rng.normal(0.0, 0.006, n)))
    return pd.DataFrame(
        {
            "openTime": 1_577_836_800_000 + np.arange(n, dtype=np.int64) * INTERVAL_MS["1h"],
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
        }
    )


def _repaired(frame: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Open, high, low, close of a frame with every bar made valid from its own row only.

    # CHOICE: the look-ahead check perturbs later rows at random, to prices below zero and highs under lows. Each row is
    # made valid from itself alone (a non-positive price becomes 1, the high is the largest and the low the smallest of
    # the four prices), so the repair cannot carry information between rows and the check still tests the builders.
    """
    columns = []
    for name in ("open", "high", "low", "close"):
        values = frame[name].to_numpy(dtype=np.float64)
        columns.append(np.where(values > 0.0, values, 1.0))
    prices = np.column_stack(columns)
    return prices[:, 0], prices.max(axis=1), prices.min(axis=1), prices[:, 3]


def _entry_case_builder(entry_id: str) -> Callable[[pd.DataFrame], pd.DataFrame]:
    def build(frame: pd.DataFrame) -> pd.DataFrame:
        _, high, low, close = _repaired(frame)
        state = t1_signals.entry_state(entry_id, high, low, close)
        fresh_long, fresh_short = t1_signals.fresh(state)
        return pd.DataFrame(
            {
                "defined": state.defined,
                "long": state.long,
                "short": state.short,
                "exitLong": state.exit_long,
                "exitShort": state.exit_short,
                "freshLong": fresh_long,
                "freshShort": fresh_short,
            },
            index=frame.index,
        )

    return build


def _position_case_build(frame: pd.DataFrame) -> pd.DataFrame:
    """The unit `u` at every bar, the position at the open of every bar, and every completed trade on its exit bar.

    A trade marked open at the end of the frame is not completed: the end of the frame is not an exit of the rule, so
    it is left out, and a frame cut shorter must reproduce every earlier row. Two trades that complete on one bar are
    both in its row (`exitCount` and the columns summed over its trades, weighted by their place in the bar).
    """
    open_, high, low, close = _repaired(frame)
    unit = t1_signals.unit(high, low, close)
    state = t1_signals.with_unit(t1_signals.entry_state(POSITION_ENTRY, high, low, close), unit)
    fresh_long, fresh_short = t1_signals.fresh(state)
    run = t1_cells.run_cell(
        open_,
        high,
        low,
        close,
        unit,
        state,
        fresh_long,
        fresh_short,
        t1_cells.exit_rule(POSITION_EXIT),
        POSITION_DELAY,
        CASE_COST,
        flip=t1_cells.flips(POSITION_ENTRY),
    )
    n = len(frame)
    done = run.trades[run.trades["exitKind"] != t1_cells.KIND_END]
    done = done.iloc[np.argsort(done["exitIdx"].to_numpy(dtype=np.int64), kind="stable")]
    at = done["exitIdx"].to_numpy(dtype=np.int64)
    # Two completed trades can share an exit bar (a flip whose new trade is stopped inside its own bar). Every trade is
    # folded into its bar's row: the count of trades and, for each column, the sum over the trades of the bar of the
    # value times its place in the bar (1 for the first, 2 for the second), so a change of either trade changes the row.
    place = np.ones(len(at), dtype=np.int64)
    for i in range(1, len(at)):
        place[i] = place[i - 1] + 1 if at[i] == at[i - 1] else 1
    count = np.zeros(n, dtype=np.int64)
    code = np.zeros(n, dtype=np.int64)
    price = np.zeros(n)
    entry_idx = np.zeros(n, dtype=np.int64)
    entry_price = np.zeros(n)
    side = np.zeros(n, dtype=np.int64)
    np.add.at(count, at, 1)
    np.add.at(code, at, np.array([EXIT_CODES[kind] for kind in done["exitKind"]], dtype=np.int64) * place)
    np.add.at(price, at, done["exitPrice"].to_numpy(dtype=np.float64) * place)
    np.add.at(entry_idx, at, done["entryIdx"].to_numpy(dtype=np.int64) * place)
    np.add.at(entry_price, at, done["entryPrice"].to_numpy(dtype=np.float64) * place)
    np.add.at(side, at, done["sign"].to_numpy(dtype=np.int64) * place)
    none = count == 0
    price[none] = np.nan
    entry_price[none] = np.nan
    entry_idx[none] = -1
    return pd.DataFrame(
        {
            "unit": unit,
            "positionAtOpen": run.position_at_open.astype(np.int64),
            "exitCount": count,
            "exitCode": code,
            "exitPrice": price,
            "tradeEntryIdx": entry_idx,
            "tradeEntryPrice": entry_price,
            "tradeSide": side,
        },
        index=frame.index,
    )


def causal_cases(context: Context | None = None) -> list[CausalCase]:
    """One case for each entry family and one for `u` and the position at the open of each bar, on synthetic bars.

    The entry cases rebuild the five conditions and the two fresh triggers of the first declared entry of each family
    (`ma`, `don`, `tsm`, `zs`, `rsi`). The last case rebuilds `u`, the position at the open of every bar and every
    completed trade: appending bars changes none of the earlier rows. No file is read.
    """
    first_of_kind: dict[str, str] = {}
    for entry_id, _family in t1_declaration.ENTRIES:
        first_of_kind.setdefault(t1_signals.parse_entry(entry_id).kind, entry_id)
    frame = walk_frame(CASE_SEED)
    cases = [
        CausalCase(name=f"t1-entry-{entry_id}", build=_entry_case_builder(entry_id), frame=frame.copy())
        for entry_id in first_of_kind.values()
    ]
    cases.append(CausalCase(name="t1-unit-and-position", build=_position_case_build, frame=frame.copy()))
    return cases


# 4. The real pass of a line, with no null and no surrogate

# CHOICE: the engine's columns, with the dtypes of `t1_cells.TRADE_COLUMNS`, for the baseline's trades.
_BASELINE_DTYPES = {
    "sign": np.int8,
    "signalIdx": np.int64,
    "entryIdx": np.int64,
    "exitIdx": np.int64,
    "entryPrice": np.float64,
    "exitPrice": np.float64,
    "unit": np.float64,
    "exitKind": object,
    "intrabar": np.bool_,
    "stopLevel": np.float64,
    "targetLevel": np.float64,
    "exitSignalIdx": np.int64,
    "markedOpen": np.bool_,
    "carried": np.bool_,
}
_RETURN_COLUMNS = ("openTime", "gross", "cost", "longNet", "shortNet")
EXTRA_KEYS = (
    "bars",
    "trades",
    "openAtEnd",
    "openAtEndShare",
    "meanNetPerTrade",
    "longNetPerBar",
    "shortNetPerBar",
    "meanHoldBars",
    "droppedEntries",
    "stopPenaltyNetPerBar",
    *(f"exitShare_{kind}" for kind in t1_cells.EXIT_KINDS),
)
FUNDING_EXTRA_KEYS = (
    "fundingCovered",
    "fundingUncovered",
    "coveredNetPerTrade",
    "coveredNetPerTradeWithFunding",
    "netWithCoveredFundingPerBar",
)


@dataclass(frozen=True, eq=False)
class LineResult:
    """The real pass of one line: the tested figure, its parts, the untested extras and the tables behind them.

    `figure` is the mean net log return per bar of the segment, pooled over the coins' bars (gross log return of the
    held bars less the cost of a side at every fill, flat bars counted as zero, no funding). `years` holds (year, bars,
    gross per bar, net per bar). `daily` is each coin's bars summed by UTC day of the bar open (`daily_of`), `trades`
    each coin's trades in the engine's columns. `extras` holds only finite numbers or None. `settled` holds each coin's
    `trade_funding` frame (`fundingPaid`, `covered`, `atIntervalChange`, one row per trade) and is empty when no funding
    rows were given.
    """

    record_id: str
    kind: str
    timeframe: str
    bars: int
    figure: float
    gross: float
    years: tuple[tuple[int, int, float, float], ...]
    extras: dict[str, float | None]
    daily: dict[str, pd.DataFrame]
    trades: dict[str, pd.DataFrame]
    settled: dict[str, pd.DataFrame] = field(default_factory=dict)


class _CoinArrays:
    """One coin's bars as arrays, and its unit `u`."""

    def __init__(self, frame: pd.DataFrame) -> None:
        self.open_time = frame["openTime"].to_numpy(dtype=np.int64)
        self.open = frame["open"].to_numpy(dtype=np.float64)
        self.high = frame["high"].to_numpy(dtype=np.float64)
        self.low = frame["low"].to_numpy(dtype=np.float64)
        self.close = frame["close"].to_numpy(dtype=np.float64)
        self.unit = t1_signals.unit(self.high, self.low, self.close)


class Prepared:
    """The bars of one timeframe ready to score: arrays, `u` per coin, and the entry signals, each computed once.

    The entry state, with the unit mask, and its fresh triggers are made on first use for a coin and an entry rule and
    are shared by the eight exits and both delay arms. Nothing here changes the frames it was given.
    """

    def __init__(
        self,
        bars_by_symbol: Mapping[str, pd.DataFrame],
        timeframe: str,
        costs_by_symbol: Mapping[str, float],
        funding_by_symbol: Mapping[str, pd.DataFrame] | None,
    ) -> None:
        if timeframe not in t1_bars.TIMEFRAMES:
            raise ValueError(f"timeframe must be one of {list(t1_bars.TIMEFRAMES)}, got {timeframe!r}")
        if not bars_by_symbol:
            raise ValueError("bars_by_symbol must not be empty")
        if set(costs_by_symbol) != set(bars_by_symbol):
            raise ValueError("costs_by_symbol must hold exactly the coins of bars_by_symbol")
        if funding_by_symbol is not None and set(funding_by_symbol) != set(bars_by_symbol):
            raise ValueError("funding_by_symbol must be None or hold exactly the coins of bars_by_symbol")
        self.timeframe = timeframe
        self.step = INTERVAL_MS[timeframe]
        self.symbols = tuple(bars_by_symbol)
        self.bars = {symbol: frame.reset_index(drop=True) for symbol, frame in bars_by_symbol.items()}
        self.costs = {symbol: float(costs_by_symbol[symbol]) for symbol in self.symbols}
        self.funding = None if funding_by_symbol is None else dict(funding_by_symbol)
        for symbol, frame in self.bars.items():
            missing = [name for name in ("openTime", "open", "high", "low", "close") if name not in frame.columns]
            if missing:
                raise ValueError(f"{symbol}: the bars are missing the columns {missing}")
            if len(frame) == 0:
                raise ValueError(f"{symbol}: the bars are empty")
            if (np.diff(frame["openTime"].to_numpy(dtype=np.int64)) <= 0).any():
                raise ValueError(f"{symbol}: openTime must be strictly increasing")
        self.arrays = {symbol: _CoinArrays(frame) for symbol, frame in self.bars.items()}
        self._signals: dict[tuple[str, str], tuple[t1_signals.EntryState, np.ndarray, np.ndarray]] = {}

    def signals(self, symbol: str, entry_id: str) -> tuple[t1_signals.EntryState, np.ndarray, np.ndarray]:
        """The entry state of a coin and an entry rule after the unit mask, and its fresh long and short triggers."""
        key = (symbol, entry_id)
        if key not in self._signals:
            a = self.arrays[symbol]
            state = t1_signals.with_unit(t1_signals.entry_state(entry_id, a.high, a.low, a.close), a.unit)
            fresh_long, fresh_short = t1_signals.fresh(state)
            self._signals[key] = (state, fresh_long, fresh_short)
        return self._signals[key]


def prepare(
    bars_by_symbol: Mapping[str, pd.DataFrame],
    timeframe: str,
    costs_by_symbol: Mapping[str, float],
    funding_by_symbol: Mapping[str, pd.DataFrame] | None = None,
) -> Prepared:
    """The bars of one timeframe, the cost of a side per coin and optionally the funding rows, ready for
    `score_line`."""
    return Prepared(bars_by_symbol, timeframe, costs_by_symbol, funding_by_symbol)


def daily_of(returns: pd.DataFrame) -> pd.DataFrame:
    """One coin's per bar returns summed by the UTC day of the bar's open time, in day order.

    The bars are strictly increasing in time, so each day is a run of rows and is summed in bar order.

    # CHOICE: a copy of `m1_atlas._daily_of` (a private name, so not imported), tied to M1's `daily.parquet` by a test.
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


def _engine_returns(run: t1_cells.CellRun, open_time: np.ndarray, cost_of_side: float) -> pd.DataFrame:
    """The per bar gross, cost, long net and short net of one coin's run, in M1's `bar_returns` columns.

    The cost of a side is charged by the engine on the bar of each fill. The split by side is rebuilt from the trades
    and
    must add up to the engine's cost array.
    """
    gross = t1_cells.log_returns(run)
    n = len(gross)
    long_cost = np.zeros(n)
    short_cost = np.zeros(n)
    trades = run.trades
    if len(trades):
        sign = trades["sign"].to_numpy(dtype=np.int64)
        entry = trades["entryIdx"].to_numpy(dtype=np.int64)
        leave = trades["exitIdx"].to_numpy(dtype=np.int64)
        pays_exit = (trades["exitKind"] != t1_cells.KIND_END).to_numpy(dtype=bool)
        for side, array in ((1, long_cost), (-1, short_cost)):
            of_side = sign == side
            np.add.at(array, entry[of_side], cost_of_side)
            np.add.at(array, leave[of_side & pays_exit], cost_of_side)
    if not np.allclose(long_cost + short_cost, run.cost, rtol=1e-12, atol=1e-15):
        raise RuntimeError("the cost of the trades does not add up to the cost array of the engine")
    return pd.DataFrame(
        {
            "openTime": open_time.copy(),
            "gross": gross,
            "cost": run.cost.copy(),
            "longNet": np.where(run.side == 1, gross, 0.0) - long_cost,
            "shortNet": np.where(run.side == -1, gross, 0.0) - short_cost,
        }
    )


def _mean(values: np.ndarray) -> float | None:
    return float(values.mean()) if values.size else None


def _extras(
    prep: Prepared,
    pooled: dict,
    trades: Mapping[str, pd.DataFrame],
    dropped_entries: int,
    end_pays_exit: bool,
) -> tuple[dict[str, float | None], dict[str, pd.DataFrame]]:
    """The untested figures of one line, pooled over the coins, and each coin's `trade_funding` frame.

    A trade's net is its gross log return less the cost of its fills. A trade marked open at the end pays no exit cost
    in the engine (`end_pays_exit` False) and pays it in M1's baseline (`end_pays_exit` True), as each scores it per
    bar.
    Funding: every settlement in (entryTime, exitTime] is charged, `exitTime` being the open time of the exit bar
    and, for
    a trade marked open at the end, the close of the last bar (study brief, "Rules of one cell", item 9). It is only
    computed when the funding rows were given, and then the frames are the second result (empty otherwise).
    """
    nets: list[np.ndarray] = []
    kinds: list[np.ndarray] = []
    holds: list[np.ndarray] = []
    intrabar: list[np.ndarray] = []
    paid: list[np.ndarray] = []
    covered: list[np.ndarray] = []
    settled_by_symbol: dict[str, pd.DataFrame] = {}
    for symbol in prep.symbols:
        frame = trades[symbol]
        cost = prep.costs[symbol]
        sign = frame["sign"].to_numpy(dtype=np.int64)
        gross = sign * np.log(
            frame["exitPrice"].to_numpy(dtype=np.float64) / frame["entryPrice"].to_numpy(dtype=np.float64)
        )
        kind = frame["exitKind"].to_numpy(dtype=object)
        ended = kind == t1_cells.KIND_END
        fills = 1.0 + np.where(ended & (not end_pays_exit), 0.0, 1.0)
        nets.append(gross - fills * cost)
        kinds.append(kind)
        flags = frame["intrabar"].to_numpy(dtype=bool)
        intrabar.append(flags)
        entry = frame["entryIdx"].to_numpy(dtype=np.int64)
        leave = frame["exitIdx"].to_numpy(dtype=np.int64)
        holds.append((leave - entry + (flags | ended).astype(np.int64)).astype(np.float64))
        if prep.funding is not None:
            open_time = prep.arrays[symbol].open_time
            timed = pd.DataFrame(
                {
                    "sign": sign,
                    "entryTime": open_time[entry],
                    "exitTime": np.where(ended, open_time[leave] + prep.step, open_time[leave]),
                }
            )
            settled = trade_funding(timed, prep.funding[symbol])
            settled_by_symbol[symbol] = settled
            paid.append(settled["fundingPaid"].to_numpy(dtype=np.float64))
            covered.append(settled["covered"].to_numpy(dtype=bool))
    net = np.concatenate(nets)
    kind = np.concatenate(kinds)
    inside = np.concatenate(intrabar)
    count = int(net.size)
    bars = pooled["bars"]
    extra: dict[str, float | None] = {
        "bars": float(bars),
        "trades": float(count),
        "openAtEnd": float((kind == t1_cells.KIND_END).sum()),
        "openAtEndShare": float((kind == t1_cells.KIND_END).mean()) if count else None,
        "meanNetPerTrade": _mean(net),
        "longNetPerBar": pooled["longNet"],
        "shortNetPerBar": pooled["shortNet"],
        "meanHoldBars": _mean(np.concatenate(holds)),
        "droppedEntries": float(dropped_entries),
        "stopPenaltyNetPerBar": pooled["net"] - STOP_PENALTY * float(inside.sum()) / bars,
    }
    for name in t1_cells.EXIT_KINDS:
        extra[f"exitShare_{name}"] = float((kind == name).mean()) if count else None
    if prep.funding is not None:
        funding_paid = np.concatenate(paid)
        is_covered = np.concatenate(covered)
        extra.update(
            {
                "fundingCovered": float(is_covered.sum()),
                "fundingUncovered": float((~is_covered).sum()),
                "coveredNetPerTrade": _mean(net[is_covered]),
                "coveredNetPerTradeWithFunding": _mean(net[is_covered] - funding_paid[is_covered]),
                "netWithCoveredFundingPerBar": pooled["net"] - float(funding_paid[is_covered].sum()) / bars,
            }
        )
    return extra, settled_by_symbol


def _finish(
    prep: Prepared,
    record_id: str,
    kind: str,
    returns: Mapping[str, pd.DataFrame],
    trades: Mapping[str, pd.DataFrame],
    dropped_entries: int,
    end_pays_exit: bool,
) -> LineResult:
    pooled = pooled_per_bar([returns[symbol] for symbol in prep.symbols])
    extras, settled = _extras(prep, pooled, trades, dropped_entries, end_pays_exit)
    return LineResult(
        record_id=record_id,
        kind=kind,
        timeframe=prep.timeframe,
        bars=int(pooled["bars"]),
        figure=pooled["net"],
        gross=pooled["gross"],
        years=tuple((int(y), int(n), float(g), float(v)) for y, n, g, v in pooled["years"]),
        extras=extras,
        daily={symbol: daily_of(returns[symbol]) for symbol in prep.symbols},
        trades=dict(trades),
        settled=settled,
    )


def score_line(prep: Prepared, line: Cell) -> LineResult:
    """The real pass of one trial line: every coin's cell on its own bars, pooled.

    No surrogate and no null. A line that makes no trade has a figure of 0.0 (its bars are counted as flat), as M1's
    lines do, so the runner and part 2's nulls see a figure and not an empty segment.
    """
    if line.timeframe != prep.timeframe:
        raise ValueError(
            f"the line {t1_declaration.cell_id(line)} is for {line.timeframe}, the bars are {prep.timeframe}"
        )
    if line.size not in t1_declaration.SIZES:
        raise ValueError(f"size {line.size!r} is not declared")
    rule = t1_cells.exit_rule(line.exit)
    flip = t1_cells.flips(line.entry)
    returns: dict[str, pd.DataFrame] = {}
    trades: dict[str, pd.DataFrame] = {}
    dropped = 0
    for symbol in prep.symbols:
        a = prep.arrays[symbol]
        state, fresh_long, fresh_short = prep.signals(symbol, line.entry)
        run = t1_cells.run_cell(
            a.open,
            a.high,
            a.low,
            a.close,
            a.unit,
            state,
            fresh_long,
            fresh_short,
            rule,
            line.delay,
            prep.costs[symbol],
            flip=flip,
        )
        returns[symbol] = _engine_returns(run, a.open_time, prep.costs[symbol])
        trades[symbol] = run.trades
        dropped += run.dropped_entries
    return _finish(prep, t1_declaration.cell_id(line), "trial", returns, trades, dropped, end_pays_exit=False)


def _baseline_engine_trades(trades: pd.DataFrame) -> pd.DataFrame:
    """M1's trades of the baseline in the engine's columns. A marked trade is an `end`, the others a `signal` exit."""
    marked = trades["markedOpen"].to_numpy(dtype=bool)
    count = len(trades)
    columns = {
        "sign": trades["sign"].to_numpy(),
        "signalIdx": trades["signalIdx"].to_numpy(),
        "entryIdx": trades["entryIdx"].to_numpy(),
        "exitIdx": trades["exitIdx"].to_numpy(),
        "entryPrice": trades["entryPrice"].to_numpy(),
        "exitPrice": trades["exitPrice"].to_numpy(),
        "unit": np.full(count, np.nan),
        "exitKind": np.where(marked, t1_cells.KIND_END, t1_cells.KIND_SIGNAL).astype(object),
        "intrabar": np.zeros(count, dtype=bool),
        "stopLevel": np.full(count, np.nan),
        "targetLevel": np.full(count, np.nan),
        "exitSignalIdx": np.where(marked, -1, trades["exitSignalIdx"].to_numpy()),
        "markedOpen": marked,
        "carried": np.zeros(count, dtype=bool),
    }
    frame = pd.DataFrame(columns, columns=list(t1_cells.TRADE_COLUMNS))
    return frame.astype(_BASELINE_DTYPES)


def score_baseline(prep: Prepared) -> LineResult:
    """The baseline control `t1-baseline-<tf>`: hold the direction of the sign of the expanding mean return so far.

    Built as M1 builds its baseline (`measures.baseline_episodes`, `rule_trades` at delay 0 with the trades marked
    open at
    the end, weight 1) and scored per bar by `atlas.bar_returns`, so it equals M1's baseline arithmetic on the same
    bars.

    # CHOICE: the baseline pays the exit cost of its trade marked open at the end, as M1's `bar_returns` charges it,
    # while the engine's cells do not (an engine `end` trade pays its entry only). M1's own baseline is the model, and
    # it is one trade per coin, so the difference is one cost of a side per coin over thousands of bars.
    """
    returns: dict[str, pd.DataFrame] = {}
    trades: dict[str, pd.DataFrame] = {}
    for symbol in prep.symbols:
        frame = prep.bars[symbol]
        episodes = baseline_episodes(frame)
        held, _ = rule_trades(episodes, frame, prep.step, delay=0, mark_open_at_end=True)
        returns[symbol] = bar_returns(held, frame, prep.costs[symbol])
        trades[symbol] = _baseline_engine_trades(held)
    record_id = t1_declaration.BASELINE_ID_FORM.format(tf=prep.timeframe)
    return _finish(prep, record_id, "control", returns, trades, 0, end_pays_exit=True)


def score_real(
    bars_by_symbol: Mapping[str, pd.DataFrame],
    timeframe: str,
    costs_by_symbol: Mapping[str, float],
    funding_by_symbol: Mapping[str, pd.DataFrame] | None = None,
    *,
    lines: Sequence[Cell] | None = None,
    baseline: bool = True,
) -> dict[str, LineResult]:
    """The real pass of every line of one timeframe, by record id: no null, no surrogate.

    `bars_by_symbol` are the treated frames of the ten coins (a pure function of its arguments: nothing is modified, and
    part 2 calls it on surrogate frames unchanged, the seam between the real pass and the draws). `lines` defaults to
    the
    336 x 2 trial lines of the timeframe, 224 of them, and `baseline` adds the control line. `funding_by_symbol` holds
    each coin's raw funding rows, or None to skip the funding extras. Each entry rule's signals are computed once for a
    coin and shared by its eight exits and both delay arms.
    """
    prep = prepare(bars_by_symbol, timeframe, costs_by_symbol, funding_by_symbol)
    chosen = (
        tuple(line for line in t1_declaration.trial_lines() if line.timeframe == timeframe) if lines is None else lines
    )
    out: dict[str, LineResult] = {}
    for line in chosen:
        result = score_line(prep, line)
        out[result.record_id] = result
    if baseline:
        control = score_baseline(prep)
        out[control.record_id] = control
    return out


# 5. The nulls: surrogate draws. The exit logic is re-run on every surrogate: each draw rebuilds the bars, then scores
# every line of the timeframe on them (indicators, `u`, entries and exits included).

_WORKER_STATE: dict[str, Any] = {}


@dataclass(frozen=True)
class DrawInput:
    """One timeframe's inputs to a draw: the treated bars of the ten coins, their cost per side, the trial lines."""

    bars: dict[str, pd.DataFrame]
    costs: dict[str, float]
    lines: tuple[Cell, ...]


@dataclass(frozen=True)
class DrawTask:
    """One surrogate draw: a timeframe, a null (`NULL_NAME` or `SIGN_NULL_NAME`) and the draw number."""

    timeframe: str
    null: str
    draw: int


@dataclass(frozen=True)
class DrawResult:
    """What one draw gives: the tested figure of every trial line of the timeframe, by record id, and for a block
    shuffle the share of blocks each coin skipped (empty for a sign draw, which skips none)."""

    figures: dict[str, float]
    skipped: dict[str, float]


def draw_stream(seed: int, timeframe: str, draw: int) -> list[int]:
    """The seed sequence of one draw: `[seed, era code, timeframe code, draw]`. The block shuffle uses the module seed
    and the sign flip the sign seed (study brief, "Seeds"), so the two streams never meet. M1 differs: it appends a
    tag to its one seed."""
    return [seed, ERA_CODE_PERP, TIMEFRAME_CODES[timeframe], draw]


def surrogate_frames(
    bars: Mapping[str, pd.DataFrame], task: DrawTask, seed: int, sign_seed: int
) -> tuple[dict[str, pd.DataFrame], dict[str, float]]:
    """The surrogate bars of one draw and the share of blocks each coin skipped (block shuffle only).

    The block shuffle is `joint_surrogates` with `BLOCK_BARS` of the timeframe and the sign flip is
    `joint_sign_surrogates`, both with the default `from_idx` (1): the whole history is shuffled or signed.
    """
    step = INTERVAL_MS[task.timeframe]
    if task.null == NULL_NAME:
        rng = np.random.default_rng(draw_stream(seed, task.timeframe, task.draw))
        frames, usage = joint_surrogates(dict(bars), step, BLOCK_BARS[task.timeframe], rng)
        skipped = {symbol: 1.0 - used.blocks_used / used.blocks_total for symbol, used in usage.items()}
        return frames, skipped
    if task.null == SIGN_NULL_NAME:
        rng = np.random.default_rng(draw_stream(sign_seed, task.timeframe, task.draw))
        return joint_sign_surrogates(dict(bars), step, rng), {}
    raise ValueError(f"unknown null {task.null!r}, T1 runs {[NULL_NAME, SIGN_NULL_NAME]}")


def surrogate_draw(inputs: Mapping[str, DrawInput], seed: int, sign_seed: int, task: DrawTask) -> DrawResult:
    """One draw: the surrogate bars, then the real pass `score_real` on them for every line of the timeframe.

    The figure of a line is the tested figure of the real pass (the mean net log return per bar, no funding). A line
    that makes no trade on a draw has a figure of 0.0, as on the real bars, so no draw is left out of a p and a figure
    that is not finite is an error and not a missing value.

    # CHOICE: M1's treatment. Every line has a figure on every draw (a flat bar counts as zero), so nothing is left
    # out of the p, and the runner's validation, which refuses a non-finite draw, is never reached by a missing one.
    """
    segment = inputs[task.timeframe]
    frames, skipped = surrogate_frames(segment.bars, task, seed, sign_seed)
    # The surrogate functions return the coins sorted by name. The real pass sums the coins in the order of the bars
    # (`SIGNAL_COINS`), so a draw uses that order too and pools in the same order as the real pass, bit for bit.
    frames = {symbol: frames[symbol] for symbol in segment.bars}
    scored = score_real(frames, task.timeframe, segment.costs, None, lines=segment.lines, baseline=False)
    figures = {record_id: float(result.figure) for record_id, result in scored.items()}
    bad = sorted(record_id for record_id, value in figures.items() if not math.isfinite(value))
    if bad:
        raise ValueError(f"draw {task} gave a figure that is not finite for {bad[:3]}")
    return DrawResult(figures=figures, skipped=skipped)


def _init_worker(inputs: Mapping[str, DrawInput], seed: int, sign_seed: int) -> None:
    _WORKER_STATE.update(inputs=inputs, seed=seed, sign_seed=sign_seed)


def _worker_draw(task: DrawTask) -> DrawResult:
    return surrogate_draw(_WORKER_STATE["inputs"], _WORKER_STATE["seed"], _WORKER_STATE["sign_seed"], task)


def draw_tasks() -> list[DrawTask]:
    """Every draw, in the order timeframe (1h first, the slowest), null, draw number."""
    return [
        DrawTask(timeframe, null, draw)
        for timeframe in t1_bars.TIMEFRAMES
        for null, count in ((NULL_NAME, DRAWS), (SIGN_NULL_NAME, SIGN_DRAWS))
        for draw in range(count)
    ]


def run_draws(
    inputs: Mapping[str, DrawInput], seed: int, sign_seed: int, workers: int
) -> dict[tuple[str, str], list[DrawResult]]:
    """Every draw of both nulls on every timeframe, split by draw number over `workers` processes.

    A draw depends on its seed stream and the bars only, so the number of workers changes no figure. The result is
    keyed by (timeframe, null) and holds the draws in draw order.
    """
    tasks = draw_tasks()
    if workers == 1:
        results = [surrogate_draw(inputs, seed, sign_seed, task) for task in tasks]
    else:
        # Spawn, not fork: this process may already hold numeric library threads. Each worker receives the bars once,
        # when it starts, and reads no file.
        with ProcessPoolExecutor(
            max_workers=workers,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_init_worker,
            initargs=(inputs, seed, sign_seed),
        ) as pool:
            results = list(pool.map(_worker_draw, tasks))
    out: dict[tuple[str, str], list[DrawResult]] = {}
    for task, result in zip(tasks, results, strict=True):
        out.setdefault((task.timeframe, task.null), []).append(result)
    return out


def draw_inputs(
    frames_by_timeframe: Mapping[str, Mapping[str, pd.DataFrame]],
    costs_by_symbol: Mapping[str, float],
    lines: Sequence[Cell],
) -> dict[str, DrawInput]:
    """The draw inputs of the three timeframes: their bars, the cost of a side and the trial lines of each."""
    return {
        timeframe: DrawInput(
            bars=dict(frames_by_timeframe[timeframe]),
            costs=dict(costs_by_symbol),
            lines=tuple(line for line in lines if line.timeframe == timeframe),
        )
        for timeframe in t1_bars.TIMEFRAMES
    }


def skipped_shares(outcomes: Mapping[tuple[str, str], Sequence[DrawResult]]) -> pd.DataFrame:
    """Per timeframe and coin the mean share of blocks the block shuffle skipped, and whether it is above
    `SKIPPED_BLOCKS_FLAG`. A coin that skips more than a quarter of the blocks is a flag in the report."""
    rows: list[dict[str, object]] = []
    for timeframe in t1_bars.TIMEFRAMES:
        draws = outcomes[(timeframe, NULL_NAME)]
        for symbol in sorted(draws[0].skipped) if draws else []:
            shares = [draw.skipped[symbol] for draw in draws]
            mean = math.fsum(shares) / len(shares)
            rows.append(
                {
                    "timeframe": timeframe,
                    "symbol": symbol,
                    "draws": len(shares),
                    "meanSkippedShare": mean,
                    "flagged": mean > SKIPPED_BLOCKS_FLAG,
                }
            )
    return pd.DataFrame(rows, columns=["timeframe", "symbol", "draws", "meanSkippedShare", "flagged"])


# 6. The artifacts: `trades.parquet` and `daily.parquet`, and the check that rebuilds one from the other.

TRADES_SCHEMA = pa.schema(
    [
        ("recordId", pa.string()),
        ("era", pa.string()),
        ("timeframe", pa.string()),
        ("symbol", pa.string()),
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
        ("net", pa.float64()),
        ("fundingPaid", pa.float64()),
        ("covered", pa.bool_()),
        ("atIntervalChange", pa.bool_()),
        ("unit", pa.float64()),
        ("exitKind", pa.string()),
        ("intrabar", pa.bool_()),
        ("stopLevel", pa.float64()),
        ("targetLevel", pa.float64()),
    ]
)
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
_RETURN_FLOATS = ("gross", "cost", "net", "longNet", "shortNet")


class ArtifactError(ValueError):
    """An artifact does not reproduce the figures of the run, or a file of the run folder is not as expected."""


@dataclass(frozen=True)
class LineTraits:
    """What a record id says about its line: the timeframe, the delay arm and whether it is a control."""

    timeframe: str
    delay: int
    control: bool


def traits_of(record_id: str) -> LineTraits:
    """The traits of a trial line's id (`t1-<entry>-<exit>-<tf>-f-d<delay>`) or a baseline's (`t1-baseline-<tf>`)."""
    for timeframe in t1_declaration.TIMEFRAMES:
        if record_id == t1_declaration.BASELINE_ID_FORM.format(tf=timeframe):
            return LineTraits(timeframe, 0, True)
    cell = t1_declaration.parse_cell_id(record_id)
    return LineTraits(cell.timeframe, cell.delay, False)


@dataclass(frozen=True)
class Basis:
    """What a line is scored and rebuilt from: the treated bars of every timeframe by coin, the raw funding rows by coin
    and the cost of a side by coin."""

    frames: Mapping[str, Mapping[str, pd.DataFrame]]
    funding: Mapping[str, pd.DataFrame]
    costs: Mapping[str, float]


def _repeat(value: str, count: int) -> pa.Array:
    return pa.repeat(pa.scalar(value, type=pa.string()), count)


def _nullable(values: np.ndarray, type_: pa.DataType) -> pa.Array:
    """A float column where NaN is a null (a stop level that an exit does not have)."""
    return pa.array(values, type=type_, mask=np.isnan(values))


def trades_table(result: LineResult, delay: int, basis: Basis, end_pays_exit: bool) -> pa.Table:
    """The trades of one line: every coin in symbol order, each coin's trades by entry time, in `TRADES_SCHEMA`.

    `entryTime` is the open of the entry bar and `exitTime` the time the funding is charged to: the open of the exit
    bar, and for a trade marked open at the end the close of the last bar (study brief, "Rules of one cell", item 9).
    `net` is the trade's gross log return less the cost of its fills, where a trade marked open at the end pays no exit
    fill unless `end_pays_exit` (the baseline, which keeps M1's path). `exitSignalIdx` is `exitIdx - 1 - delay` for a
    signal exit and -1 otherwise, and a line whose engine column says another is refused. There is no weight column.
    The funding columns are the line's `trade_funding` frames.
    """
    step = INTERVAL_MS[result.timeframe]
    parts: list[pa.Table] = []
    for symbol in sorted(result.trades):
        frame = result.trades[symbol]
        count = len(frame)
        if count == 0:
            continue
        if list(frame.columns) != list(t1_cells.TRADE_COLUMNS):
            raise ValueError(f"the trades of {symbol} have columns {list(frame.columns)}")
        settled = result.settled.get(symbol)
        if settled is None or len(settled) != count:
            raise ValueError(f"{result.record_id} {symbol}: the funding of the trades was not computed")
        open_time = basis.frames[result.timeframe][symbol]["openTime"].to_numpy(dtype=np.int64)
        sign = frame["sign"].to_numpy(dtype=np.int64)
        entry = frame["entryIdx"].to_numpy(dtype=np.int64)
        leave = frame["exitIdx"].to_numpy(dtype=np.int64)
        kind = frame["exitKind"].to_numpy(dtype=object)
        ended = kind == t1_cells.KIND_END
        entry_price = frame["entryPrice"].to_numpy(dtype=np.float64)
        exit_price = frame["exitPrice"].to_numpy(dtype=np.float64)
        entry_time = open_time[entry]
        exit_time = np.where(ended, open_time[leave] + step, open_time[leave])
        gross = sign * np.log(exit_price / entry_price)
        fills = 2.0 - (ended & (not end_pays_exit)).astype(np.float64)
        net = gross - fills * basis.costs[symbol]
        exit_signal = frame["exitSignalIdx"].to_numpy(dtype=np.int64)
        if not np.array_equal(exit_signal, np.where(kind == t1_cells.KIND_SIGNAL, leave - 1 - delay, -1)):
            raise ValueError(f"{result.record_id} {symbol}: exitSignalIdx is not exitIdx - 1 - delay for a signal exit")
        year = entry_time.astype("datetime64[ms]").astype("datetime64[Y]").astype(np.int64) + 1970
        order = np.argsort(entry_time, kind="stable")
        columns: dict[str, pa.Array] = {
            "recordId": _repeat(result.record_id, count),
            "era": _repeat(ERA, count),
            "timeframe": _repeat(result.timeframe, count),
            "symbol": _repeat(symbol, count),
            "sign": pa.array(sign[order], type=pa.int64()),
            "signalIdx": pa.array(frame["signalIdx"].to_numpy(dtype=np.int64)[order], type=pa.int64()),
            "exitSignalIdx": pa.array(exit_signal[order], type=pa.int64()),
            "entryIdx": pa.array(entry[order], type=pa.int64()),
            "exitIdx": pa.array(leave[order], type=pa.int64()),
            "entryTime": pa.array(entry_time[order], type=pa.int64()),
            "exitTime": pa.array(exit_time[order], type=pa.int64()),
            "entryPrice": pa.array(entry_price[order], type=pa.float64()),
            "exitPrice": pa.array(exit_price[order], type=pa.float64()),
            "gross": pa.array(gross[order], type=pa.float64()),
            "markedOpen": pa.array(frame["markedOpen"].to_numpy(dtype=bool)[order], type=pa.bool_()),
            "year": pa.array(year[order], type=pa.int64()),
            "net": pa.array(net[order], type=pa.float64()),
            "fundingPaid": pa.array(settled["fundingPaid"].to_numpy(dtype=np.float64)[order], type=pa.float64()),
            "covered": pa.array(settled["covered"].to_numpy(dtype=bool)[order], type=pa.bool_()),
            "atIntervalChange": pa.array(settled["atIntervalChange"].to_numpy(dtype=bool)[order], type=pa.bool_()),
            "unit": _nullable(frame["unit"].to_numpy(dtype=np.float64)[order], pa.float64()),
            "exitKind": pa.array(kind[order].tolist(), type=pa.string()),
            "intrabar": pa.array(frame["intrabar"].to_numpy(dtype=bool)[order], type=pa.bool_()),
            "stopLevel": _nullable(frame["stopLevel"].to_numpy(dtype=np.float64)[order], pa.float64()),
            "targetLevel": _nullable(frame["targetLevel"].to_numpy(dtype=np.float64)[order], pa.float64()),
        }
        parts.append(pa.table(columns, schema=TRADES_SCHEMA))
    return pa.concat_tables(parts) if parts else TRADES_SCHEMA.empty_table()


def daily_table(result: LineResult) -> pa.Table:
    """The daily rows of one line: every coin in symbol order, each coin's days in order, flat days included."""
    frames = [result.daily[symbol].assign(symbol=symbol) for symbol in sorted(result.daily)]
    frame = pd.concat(frames, ignore_index=True)
    count = len(frame)
    columns: dict[str, pa.Array] = {
        "recordId": _repeat(result.record_id, count),
        "era": _repeat(ERA, count),
        "timeframe": _repeat(result.timeframe, count),
    }
    for field_ in DAILY_SCHEMA:
        if field_.name not in columns:
            columns[field_.name] = pa.array(frame[field_.name].to_numpy(), type=field_.type)
    return pa.table(columns, schema=DAILY_SCHEMA)


def rebuild_returns(trades: pd.DataFrame, bars: pd.DataFrame, cost_of_side: float, end_pays_exit: bool) -> pd.DataFrame:
    """One coin's per bar gross, cost, long net and short net rebuilt from its stored trades and its treated bars.

    The series as the scan's builder rebuilds it (study brief, "What the scan reads"): a trade holds the bars from
    `entryIdx` through `exitIdx - 1` for an open-based exit, through `exitIdx` for an intrabar exit and through the last
    bar for a trade marked open. A held bar returns `sign * ln(P_end / P_start)`, `P_start` the open of the bar (the
    entry price on the entry bar), `P_end` the open of the next bar (the exit price on the last held bar). The cost of a
    side falls on `entryIdx` and on `exitIdx`, and a trade marked open at the end pays no exit cost unless
    `end_pays_exit`.
    """
    open_time = bars["openTime"].to_numpy(dtype=np.int64)
    opens = bars["open"].to_numpy(dtype=np.float64)
    n = len(bars)
    gross_long = np.zeros(n)
    gross_short = np.zeros(n)
    cost_long = np.zeros(n)
    cost_short = np.zeros(n)
    if len(trades):
        sign = trades["sign"].to_numpy(dtype=np.int64)
        entry = trades["entryIdx"].to_numpy(dtype=np.int64)
        leave = trades["exitIdx"].to_numpy(dtype=np.int64)
        entry_price = trades["entryPrice"].to_numpy(dtype=np.float64)
        exit_price = trades["exitPrice"].to_numpy(dtype=np.float64)
        inside = trades["intrabar"].to_numpy(dtype=bool)
        ended = trades["exitKind"].to_numpy(dtype=object) == t1_cells.KIND_END
        last = np.where(inside | ended, leave, leave - 1)
        length = last - entry + 1
        if (entry < 0).any() or (last >= n).any() or (length < 1).any() or not np.isin(sign, (-1, 1)).all():
            raise ArtifactError("a trade holds a bar outside the bars, or no bar, or has a side other than +1 or -1")
        start = np.cumsum(length) - length
        bar = np.repeat(entry, length) + np.arange(int(length.sum())) - np.repeat(start, length)
        begin = opens[bar]
        begin[start] = entry_price
        finish = opens[np.minimum(bar + 1, n - 1)]
        finish[start + length - 1] = exit_price
        side = np.repeat(sign, length)
        log_return = side * np.log(finish / begin)
        np.add.at(gross_long, bar, np.where(side == 1, log_return, 0.0))
        np.add.at(gross_short, bar, np.where(side == -1, log_return, 0.0))
        pays_exit = ~ended | end_pays_exit
        for value, array in ((1, cost_long), (-1, cost_short)):
            of_side = sign == value
            np.add.at(array, entry[of_side], cost_of_side)
            np.add.at(array, leave[of_side & pays_exit], cost_of_side)
    return pd.DataFrame(
        {
            "openTime": open_time.copy(),
            "gross": gross_long + gross_short,
            "cost": cost_long + cost_short,
            "longNet": gross_long - cost_long,
            "shortNet": gross_short - cost_short,
        }
    )


def _expect(ok: bool, message: str) -> None:
    if not ok:
        raise ArtifactError(message)


def check_line(basis: Basis, record_id: str, trades: pa.Table, daily: pa.Table) -> None:
    """Refuse the tables of a line that do not reproduce each other, the treated bars and the funding of the pull.

    Per coin: the daily rows are rebuilt from the trades and the bars (`rebuild_returns`, then `daily_of`) and must
    equal the stored `day` and `bars` and, within `CONSISTENCY_REL_TOL` and `CONSISTENCY_ABS_TOL`, `gross`, `cost`,
    `net`, `longNet` and `shortNet`. The entry and exit times must be the open times of the bars the indices name, and
    the funding columns must equal `trade_funding` of the stored times and the funding rows of the pull. A coin that the
    daily rows hold and the bars do not, or the reverse, is refused, and so is every other schema or record id.
    """
    traits = traits_of(record_id)
    step = INTERVAL_MS[traits.timeframe]
    _expect(trades.schema.names == TRADES_SCHEMA.names, "trades.parquet holds other columns than TRADES_SCHEMA")
    _expect(daily.schema.names == DAILY_SCHEMA.names, "daily.parquet holds other columns than DAILY_SCHEMA")
    stored_trades = trades.to_pandas()
    stored_daily = daily.to_pandas()
    for name, frame in (("trades", stored_trades), ("daily", stored_daily)):
        _expect(bool((frame["recordId"] == record_id).all()), f"{record_id}: a {name} row belongs to another line")
        _expect(
            bool((frame["timeframe"] == traits.timeframe).all()), f"{record_id}: a {name} row has another timeframe"
        )
        _expect(bool((frame["era"] == ERA).all()), f"{record_id}: a {name} row has another era")
    frames = basis.frames[traits.timeframe]
    _expect(
        sorted(stored_daily["symbol"].unique().tolist()) == sorted(frames),
        f"{record_id}: the daily rows do not hold exactly the coins of the bars",
    )
    _expect(set(stored_trades["symbol"]) <= set(frames), f"{record_id}: a trade belongs to a coin that has no bars")
    for symbol in sorted(frames):
        bars = frames[symbol]
        open_time = bars["openTime"].to_numpy(dtype=np.int64)
        mine = stored_trades[stored_trades["symbol"] == symbol].reset_index(drop=True)
        rebuilt = daily_of(rebuild_returns(mine, bars, basis.costs[symbol], traits.control))
        stored = stored_daily[stored_daily["symbol"] == symbol].reset_index(drop=True)
        where = f"{record_id} {symbol}"
        _expect(
            len(stored) == len(rebuilt),
            f"{where}: {len(stored)} daily rows, the bars and trades rebuild {len(rebuilt)}",
        )
        _expect(np.array_equal(stored["day"].to_numpy(), rebuilt["day"].to_numpy()), f"{where}: the days differ")
        _expect(
            np.array_equal(stored["bars"].to_numpy(), rebuilt["bars"].to_numpy()),
            f"{where}: the bars of a day differ from the treated bars",
        )
        for name in _RETURN_FLOATS:
            close = np.allclose(
                stored[name].to_numpy(dtype=np.float64),
                rebuilt[name].to_numpy(dtype=np.float64),
                rtol=CONSISTENCY_REL_TOL,
                atol=CONSISTENCY_ABS_TOL,
            )
            _expect(bool(close), f"{where}: the daily {name} is not what the trades and the bars rebuild")
        if len(mine) == 0:
            continue
        entry = mine["entryIdx"].to_numpy(dtype=np.int64)
        leave = mine["exitIdx"].to_numpy(dtype=np.int64)
        ended = mine["exitKind"].to_numpy(dtype=object) == t1_cells.KIND_END
        _expect(
            np.array_equal(mine["entryTime"].to_numpy(dtype=np.int64), open_time[entry]),
            f"{where}: an entryTime is not the open of its entry bar",
        )
        _expect(
            np.array_equal(
                mine["exitTime"].to_numpy(dtype=np.int64), np.where(ended, open_time[leave] + step, open_time[leave])
            ),
            f"{where}: an exitTime is not the open of its exit bar (the close of the last bar for a trade marked open)",
        )
        settled = trade_funding(mine[["sign", "entryTime", "exitTime"]], basis.funding[symbol])
        same = (
            np.array_equal(
                mine["fundingPaid"].to_numpy(dtype=np.float64),
                settled["fundingPaid"].to_numpy(dtype=np.float64),
                equal_nan=True,
            )
            and np.array_equal(mine["covered"].to_numpy(dtype=bool), settled["covered"].to_numpy(dtype=bool))
            and np.array_equal(
                mine["atIntervalChange"].to_numpy(dtype=bool), settled["atIntervalChange"].to_numpy(dtype=bool)
            )
        )
        _expect(same, f"{where}: the funding of a trade is not what the settlements of the pull give")


def _group_ids(file: pq.ParquetFile) -> list[str]:
    """The record id of every row group of a file written here (each group holds one line)."""
    meta = file.metadata
    column = file.schema_arrow.get_field_index("recordId")
    out: list[str] = []
    for g in range(meta.num_row_groups):
        stats = meta.row_group(g).column(column).statistics
        if stats is None or stats.min != stats.max:
            raise ArtifactError("a row group must hold exactly one record id")
        out.append(stats.min)
    return out


def bytes_by_record(path: Path) -> dict[str, int]:
    """The compressed bytes of the row groups of a file written here, summed per record id."""
    file = pq.ParquetFile(path)
    meta = file.metadata
    out: dict[str, int] = {}
    for g, record_id in enumerate(_group_ids(file)):
        group = meta.row_group(g)
        size = sum(group.column(c).total_compressed_size for c in range(group.num_columns))
        out[record_id] = out.get(record_id, 0) + size
    return out


def check_files(basis: Basis, record_ids: Sequence[str], trades_path: Path, daily_path: Path) -> int:
    """Read both files back and run `check_line` on every record id, in the order given. Returns the lines checked.

    `daily.parquet` holds one row group for every line and `trades.parquet` one for every line that has a trade. A
    record id twice in a file, a line missing from `daily.parquet`, a line that is not in `record_ids`, and a file
    whose order is not the order of `record_ids` are refused.
    """
    trades_file = pq.ParquetFile(trades_path)
    daily_file = pq.ParquetFile(daily_path)
    daily_ids = _group_ids(daily_file)
    trade_ids = _group_ids(trades_file)
    planned = list(record_ids)
    _expect(daily_ids == planned, "daily.parquet does not hold one row group for every line, in the order planned")
    _expect(len(set(trade_ids)) == len(trade_ids), "trades.parquet holds a line in more than one row group")
    _expect(set(trade_ids) <= set(planned), "trades.parquet holds a line that is not planned")
    with_trades = set(trade_ids)
    _expect(trade_ids == [r for r in planned if r in with_trades], "trades.parquet is not in the order planned")
    group_of = {record_id: g for g, record_id in enumerate(trade_ids)}
    for g, record_id in enumerate(planned):
        daily = daily_file.read_row_group(g)
        trades = (
            trades_file.read_row_group(group_of[record_id]) if record_id in group_of else TRADES_SCHEMA.empty_table()
        )
        check_line(basis, record_id, trades, daily)
    return len(planned)


@dataclass(frozen=True)
class ArtifactReport:
    """What `write_artifacts` wrote: the names, the rows and bytes of each file, the compressed bytes per line, the
    lines that the read-back check rebuilt and the seconds it took to write and to check."""

    names: tuple[str, ...]
    rows: Mapping[str, int]
    file_bytes: Mapping[str, int]
    trades_bytes: Mapping[str, int]
    daily_bytes: Mapping[str, int]
    lines_checked: int
    write_seconds: float
    check_seconds: float


def write_artifacts(scored: Sequence[Scored], basis: Basis, run_dir: Path, *, keep: bool = True) -> ArtifactReport:
    """Write `trades.parquet` and `daily.parquet` once, one row group per line, then read them back and check them.

    The files are written under a `.partial` name, read back and rebuilt line by line with `check_files`, and only
    then renamed. On any failure (an interrupt or a SIGTERM included) every partial file and every final name is
    removed and the error is raised again, so a failed run leaves no artifact. A name that exists is refused: the
    artifacts are written once. With `keep` false the files are deleted after the check (the timing command measures
    their size and leaves nothing behind).
    """
    run_dir.mkdir(parents=True, exist_ok=True)
    partial = {name: run_dir / f"{name}{PARTIAL_SUFFIX}" for name in ARTIFACT_FILES}
    final = {name: run_dir / name for name in ARTIFACT_FILES}
    for path in (*partial.values(), *final.values()):
        if path.exists():
            raise ArtifactError(f"{path.name} exists already: the artifacts are written once")
    mark = {b"mark": MARK.encode("utf-8")}
    rows = dict.fromkeys(ARTIFACT_FILES, 0)
    try:
        started = time.perf_counter()
        with (
            pq.ParquetWriter(
                partial[TRADES_FILE], TRADES_SCHEMA.with_metadata(mark), compression=PARQUET_COMPRESSION
            ) as trades,
            pq.ParquetWriter(
                partial[DAILY_FILE], DAILY_SCHEMA.with_metadata(mark), compression=PARQUET_COMPRESSION
            ) as daily,
        ):
            for line in scored:
                if line.trades_table.num_rows:
                    trades.write_table(line.trades_table)
                    rows[TRADES_FILE] += line.trades_table.num_rows
                daily.write_table(line.daily_table)
                rows[DAILY_FILE] += line.daily_table.num_rows
        write_seconds = time.perf_counter() - started
        started = time.perf_counter()
        checked = check_files(basis, [line.record_id for line in scored], partial[TRADES_FILE], partial[DAILY_FILE])
        check_seconds = time.perf_counter() - started
        report = ArtifactReport(
            names=ARTIFACT_FILES,
            rows=rows,
            file_bytes={name: partial[name].stat().st_size for name in ARTIFACT_FILES},
            trades_bytes=bytes_by_record(partial[TRADES_FILE]) if rows[TRADES_FILE] else {},
            daily_bytes=bytes_by_record(partial[DAILY_FILE]),
            lines_checked=checked,
            write_seconds=write_seconds,
            check_seconds=check_seconds,
        )
        if keep:
            # CHOICE: the two renames cannot be one step of the operating system. Any failure from here on removes
            # both final names, whether or not the rename of each had happened: their absence was checked at entry and
            # the run folder is unique to this run, so every final file that exists then is this call's.
            for name in ARTIFACT_FILES:
                partial[name].rename(final[name])
        else:
            for name in ARTIFACT_FILES:
                partial[name].unlink()
        return report
    except BaseException:
        for path in (*partial.values(), *final.values()):
            path.unlink(missing_ok=True)
        raise


def project_artifact_bytes(
    bytes_by_timeframe: Mapping[str, int],
    panel_bars: Mapping[str, int],
    real_bars: Mapping[str, int] = REAL_BARS,
) -> tuple[int, list[str]]:
    """The projected size in bytes of `trades.parquet` and `daily.parquet` on the real panel, and the arithmetic.

    `bytes_by_timeframe` is the compressed bytes of both files for every line of a timeframe on a panel of
    `panel_bars` bars (ten coins), and the real panel has `real_bars` of them. Both files grow with the bars of a
    timeframe (trades with the bars, daily rows with the coin-days), so the projection of a timeframe is its bytes times
    `real_bars / panel_bars`. A timeframe with no bars is refused.
    """
    total = 0.0
    lines: list[str] = []
    for timeframe in t1_bars.TIMEFRAMES:
        if panel_bars[timeframe] <= 0:
            raise ValueError(f"the panel has no bars at {timeframe}")
        factor = real_bars[timeframe] / panel_bars[timeframe]
        projected = bytes_by_timeframe[timeframe] * factor
        total += projected
        lines.append(
            f"{timeframe}: {bytes_by_timeframe[timeframe]} bytes on {panel_bars[timeframe]} bars x "
            f"{real_bars[timeframe]} / {panel_bars[timeframe]} = {projected / 1e9:.3f} GB"
        )
    lines.append(f"total: {total / 1e9:.3f} GB (limit {SIZE_LIMIT_BYTES / 1e9:.0f} GB)")
    return int(round(total)), lines


# 7. The scored lines: the real pass of a timeframe with its tables, checked before anything is written.


@dataclass(frozen=True, eq=False)
class Scored:
    """A line after its real pass, in the form that the results, the report and the artifacts use.

    `first_day` and `net_by_day` are the mean over the ten coins of each coin's daily net (a coin with no bar that day
    counts zero), on every UTC day from the first day with a bar to the last, for the rolling view of the report. The
    two tables are the line's rows of `trades.parquet` and `daily.parquet`.
    """

    record_id: str
    kind: str
    timeframe: str
    delay: int
    bars: int
    figure: float
    gross: float
    years: tuple[tuple[int, int, float, float], ...]
    extras: dict[str, float | None]
    first_day: int
    net_by_day: np.ndarray
    trades_table: pa.Table
    daily_table: pa.Table


def pooled_daily_net(result: LineResult) -> tuple[int, np.ndarray]:
    """The mean over the coins of the daily net per UTC day, on every day from the first to the last with a bar."""
    frames = list(result.daily.values())
    first = min(int(frame["day"].iloc[0]) for frame in frames)
    last = max(int(frame["day"].iloc[-1]) for frame in frames)
    total = np.zeros((last - first) // DAY_MS + 1)
    for frame in frames:
        np.add.at(total, (frame["day"].to_numpy(dtype=np.int64) - first) // DAY_MS, frame["net"].to_numpy())
    return first, total / len(frames)


def exit_bar_funding(result: LineResult, basis: Basis) -> tuple[int, float]:
    """For a 1d line: the settlements inside the exit bars of its intrabar exits, which no trade is charged, and what
    charging all of them against the trades would cost.

    The settlements of a coin are those of `t1_bars.settlements` (rounded to the hour as `trade_funding` rounds them).
    An intrabar exit in the bar that opens at T has the settlements with T < time < T + 1 day inside its bar: the bar
    does not say whether the trade was still open then, and `exitTime` = T charges none of them (study brief, item 9).
    The count is over every intrabar exit. The amount is `sign * rate` summed over the settlements of the intrabar
    exits that the funding rows cover (the trades of `coveredNetPerTrade`), to subtract from the funding-net figure.
    """
    count = 0
    paid = 0.0
    for symbol, frame in result.trades.items():
        intrabar = frame["intrabar"].to_numpy(dtype=bool)
        if not intrabar.any():
            continue
        found = t1_bars.settlements(basis.funding[symbol])
        times = found["settleTime"].to_numpy(dtype=np.int64)
        cumulative = np.concatenate(([0.0], np.cumsum(found["rate"].to_numpy(dtype=np.float64))))
        open_time = basis.frames[result.timeframe][symbol]["openTime"].to_numpy(dtype=np.int64)
        at = open_time[frame["exitIdx"].to_numpy(dtype=np.int64)]
        low = np.searchsorted(times, at, side="right")
        high = np.searchsorted(times, at + DAY_MS, side="left")
        count += int((high - low)[intrabar].sum())
        covered = intrabar & result.settled[symbol]["covered"].to_numpy(dtype=bool)
        paid += float((frame["sign"].to_numpy(dtype=np.float64) * (cumulative[high] - cumulative[low]))[covered].sum())
    return count, paid


def scored_from_results(
    basis: Basis, timeframe: str, results: Mapping[str, LineResult], *, check: bool = True
) -> list[Scored]:
    """The `Scored` of every line of a real pass, in the order of `results`.

    Each line's tables are built here and, with `check`, run through `check_line` at once, so that a line that its own
    trades do not reproduce stops the run before a draw is made. A 1d trial line has the two extra figures of the 1d
    view (`exit_bar_funding`).
    """
    scored: list[Scored] = []
    for record_id, result in results.items():
        traits = traits_of(record_id)
        trades = trades_table(result, traits.delay, basis, traits.control)
        daily = daily_table(result)
        if check:
            check_line(basis, record_id, trades, daily)
        extras = dict(result.extras)
        if timeframe == "1d" and not traits.control:
            count, paid = exit_bar_funding(result, basis)
            extras["exitBarSettlements"] = float(count)
            extras["netWithAllExitBarFundingPerBar"] = float(extras["netWithCoveredFundingPerBar"]) - paid / result.bars
        first_day, net_by_day = pooled_daily_net(result)
        scored.append(
            Scored(
                record_id=record_id,
                kind=result.kind,
                timeframe=timeframe,
                delay=traits.delay,
                bars=result.bars,
                figure=result.figure,
                gross=result.gross,
                years=result.years,
                extras=extras,
                first_day=first_day,
                net_by_day=net_by_day,
                trades_table=trades,
                daily_table=daily,
            )
        )
    return scored


def score_timeframe(basis: Basis, timeframe: str, lines: Sequence[Cell], *, check: bool = True) -> list[Scored]:
    """The real pass of the trial `lines` of one timeframe and its baseline, each as a `Scored`: the trial lines first
    in the order given, then the baseline."""
    results = score_real(basis.frames[timeframe], timeframe, basis.costs, basis.funding, lines=lines)
    return scored_from_results(basis, timeframe, results, check=check)


# 8. The results for the runner


def cost_text(symbols: Sequence[str] = SIGNAL_COINS) -> str:
    slippage = ", ".join(f"{s} {costs.slippage_bps(s, None, tail_bps=None):g} bps" for s in sorted(symbols))
    return (
        f"Per side: taker fee {costs.BINANCE_FUTURES_TAKER_FEE * 10_000:g} bps plus slippage ({slippage}), charged at "
        "every fill. A trade marked open at the end pays its entry only in a trial line and both sides in the baseline "
        "(M1's path). Funding is not in the tested figure."
    )


def to_result(
    item: Planned,
    scored: Scored,
    block_draws: np.ndarray | None,
    sign_draws: np.ndarray | None,
    notes: str,
    cost: str,
) -> tuple[Result, float | None, float | None]:
    """The runner's result of one planned line, and its p under the block shuffle and under the sign flip.

    A trial line has one segment with the tested figure, its block-shuffle draws and the null name. `pSign`, the
    one-sided p of the sign flip by the same function (`r4.stats.p_value`), is an extra figure, so the sign draws are
    never the tested null. A control has its raw figures, no null and no p.
    """
    extra: dict[str, float | None] = dict(scored.extras)
    p: float | None = None
    p_sign: float | None = None
    if item.kind == "trial":
        if block_draws is None or sign_draws is None:
            raise ValueError(f"{item.record_id}: a trial line needs both nulls")
        p = float(r4_stats.p_value(scored.figure, block_draws))
        p_sign = float(r4_stats.p_value(scored.figure, sign_draws))
        extra["pSign"] = p_sign
    segment = Segment(
        label=SEGMENT_LABEL,
        years=tuple(Year(year=y, n=n, gross=g, net=v) for y, n, g, v in scored.years),
        gross=scored.gross,
        net=scored.figure,
        observed=scored.figure if item.kind == "trial" else None,
        null_draws=block_draws if item.kind == "trial" else None,
        null_name=NULL_NAME if item.kind == "trial" else None,
        extra=extra,
    )
    return Result(record_id=item.record_id, cost=cost, segments=(segment,), notes=notes), p, p_sign


# 9. The report. Every table lists the lines in the order of the declaration. Nothing here ranks lines, and no view
# decides anything.


@dataclass(frozen=True, eq=False)
class Row:
    """A line of the report: the scored line and its two p values (None for a control)."""

    scored: Scored
    p: float | None
    p_sign: float | None


def rolling_sums(net: np.ndarray, window: int = ROLLING_DAYS) -> np.ndarray:
    """The sums of `net` over every window of `window` consecutive days (empty if the series is shorter).

    # CHOICE: a copy of `x1_cross_section.rolling_sums`, so that this study does not import another study.
    """
    x = np.asarray(net, dtype=np.float64)
    if len(x) < window:
        return np.empty(0)
    c = np.concatenate([[0.0], np.cumsum(x)])
    return c[window:] - c[:-window]


def _fmt(value: float | int | None) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, (int, np.integer)):
        return str(int(value))
    return f"{float(value):.6g}"


def _md_table(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
    for row in rows:
        out.append("| " + " | ".join(r if isinstance(r, str) else _fmt(r) for r in row) + " |")  # type: ignore[arg-type]
    return "\n".join(out)


def _baseline_of(rows: Sequence[Row]) -> dict[str, float]:
    return {r.scored.timeframe: r.scored.figure for r in rows if r.scored.kind == "control"}


def _mix(extras: Mapping[str, float | None]) -> str:
    return " ".join(f"{kind} {_fmt(extras.get(f'exitShare_{kind}'))}" for kind in t1_cells.EXIT_KINDS)


def _declaration_section(declaration: Declaration, digest: str) -> str:
    fingerprints = ", ".join(f"{name} {sha}" for name, sha in sorted(declaration.fingerprints.items()))
    return (
        "## Declaration\n\n"
        f"Declaration hash {digest}. Code digest {declaration.code_digest}. Fingerprints: {fingerprints}.\n\n"
        f"Counts: {declaration.counts['cells']} cells, {declaration.counts['trialLines']} trial lines (every cell at "
        f"delay 0 and at delay 1), {declaration.counts['controls']} controls, "
        f"{declaration.counts['charged']} charged.\n\n"
        f"Seeds: module {declaration.module_seed} (the block shuffle), sign {declaration.sign_seed} (the sign flip), "
        f"calibration {declaration.calibration_seed} (not used by the study). Draws: {DRAWS} of the block shuffle "
        f"(`p`, the tested null) and {SIGN_DRAWS} of the sign flip (`pSign`, not tested) for every trial line, on "
        "every timeframe, the exit logic re-run on every surrogate. The seed streams are `[seed, 0, timeframe code, "
        "draw]` with the timeframe codes 1h 0, 4h 1, 1d 2.\n\n"
        "The held run (the compression breakouts and the volatility-scaled size) and T1-B (the wide universe) are not "
        "built here and not counted here."
    )


def _preflight_section(lines: Sequence[str]) -> str:
    return "## Preflight\n\nCounts of the inputs, as the preflight prints them (no price, no return).\n\n```text\n" + (
        "\n".join(lines) + "\n```"
    )


def _cell_table(rows: Sequence[Row]) -> str:
    baseline = _baseline_of(rows)
    headers = (
        "line",
        "observed",
        "p",
        "pSign",
        "meanNetPerTrade",
        "longNetPerBar",
        "shortNetPerBar",
        "trades",
        "openAtEndShare",
        "meanHoldBars",
        "exitMix",
        "netWithFundingPerBar",
        "extra5bpsOnIntrabarExitsPerBar",
        "baselinePerBar",
    )
    body = [
        (
            r.scored.record_id,
            r.scored.figure,
            r.p,
            r.p_sign,
            r.scored.extras["meanNetPerTrade"],
            r.scored.extras["longNetPerBar"],
            r.scored.extras["shortNetPerBar"],
            r.scored.extras["trades"],
            r.scored.extras["openAtEndShare"],
            r.scored.extras["meanHoldBars"],
            _mix(r.scored.extras),
            r.scored.extras["netWithCoveredFundingPerBar"],
            r.scored.extras["stopPenaltyNetPerBar"],
            baseline.get(r.scored.timeframe),
        )
        for r in rows
        if r.scored.kind == "trial"
    ]
    return (
        "## Cells\n\nOne row per trial line in the order of the declaration, no row ordered by a figure. `observed` is "
        "the tested figure (the mean net log return per bar, flat bars counted as zero, no funding), `p` its one-sided "
        "p under the block shuffle, `pSign` under the sign flip (not tested). The long and short figures are per bar "
        "of the whole segment and add up to `observed`. `netWithFundingPerBar` charges every settlement a trade held "
        "(trades the funding rows cover only). The 5 bps column takes 5 bps off every exit that fires inside a bar, a "
        "view and not a cell. It penalises the target fills inside a bar too, not only the stops, so it is a "
        "conservative view. `baselinePerBar` is the baseline of the same timeframe. A mean over no trade is n/a.\n\n"
        + _md_table(headers, body)
    )


def _control_table(rows: Sequence[Row]) -> str:
    headers = (
        "line",
        "netPerBar",
        "grossPerBar",
        "trades",
        "openAtEnd",
        "meanHoldBars",
        "longNetPerBar",
        "shortNetPerBar",
        "netWithFundingPerBar",
    )
    body = [
        (
            r.scored.record_id,
            r.scored.figure,
            r.scored.gross,
            r.scored.extras["trades"],
            r.scored.extras["openAtEnd"],
            r.scored.extras["meanHoldBars"],
            r.scored.extras["longNetPerBar"],
            r.scored.extras["shortNetPerBar"],
            r.scored.extras["netWithCoveredFundingPerBar"],
        )
        for r in rows
        if r.scored.kind == "control"
    ]
    return (
        "## Controls\n\nThe baseline of each timeframe holds the direction of the sign of the expanding mean return so "
        "far, trades marked open at the end, weight 1, delay 0. Raw figures, no null. The baseline pays the exit cost "
        "of its trade marked open at the end, as M1's baseline does, and a trial line's engine does not (an `end` exit "
        "pays its entry only), so the two differ by one side's cost per coin over thousands of bars.\n\n"
        + _md_table(headers, body)
    )


def _side_by_year(table: pa.Table, column: str) -> dict[int, float]:
    """One side's net per bar of each UTC year of the bar's open, from the `longNet` or `shortNet` column of a line's
    daily rows: the column summed over the coins' days of the year, over their bars. A window sum, no new statistic."""
    if table.num_rows == 0:
        return {}
    day = table.column("day").to_numpy()
    bars = table.column("bars").to_numpy().astype(np.int64)
    value = table.column(column).to_numpy()
    years = day.astype("datetime64[ms]").astype("datetime64[Y]").astype(np.int64) + 1970
    return {
        int(year): float(value[years == year].sum()) / int(bars[years == year].sum())
        for year in np.unique(years).tolist()
    }


def _side_daily_series(table: pa.Table, column: str) -> np.ndarray:
    """One side's daily net, the mean over the coins of each coin's day (a coin with no bar counts zero), on every UTC
    day from the first to the last with a bar: the series of `pooled_daily_net` for `longNet` or `shortNet`."""
    if table.num_rows == 0:
        return np.empty(0)
    day = table.column("day").to_numpy().astype(np.int64)
    coins = len(table.column("symbol").unique())
    first = int(day.min())
    total = np.zeros((int(day.max()) - first) // DAY_MS + 1)
    np.add.at(total, (day - first) // DAY_MS, table.column(column).to_numpy())
    return total / coins


def _year_table(rows: Sequence[Row]) -> str:
    years = sorted({y for r in rows for y, _, _, _ in r.scored.years})
    body = []
    for r in rows:
        by_year = {y: v for y, _, _, v in r.scored.years}
        body.append((r.scored.record_id, *(by_year.get(y) for y in years)))
    parts = [
        "## Per calendar year\n\nThe net log return per bar of each UTC year of the bar's open, per line, trial lines "
        "then controls. Below it the long net and the short net of the same years, apart (the `longNet` and "
        "`shortNet` columns of the daily rows, over the bars of the year).\n\n"
        + _md_table(("line", *(str(y) for y in years)), body)
    ]
    for label, column in (("Long net per bar", "longNet"), ("Short net per bar", "shortNet")):
        side = []
        for r in rows:
            by_year = _side_by_year(r.scored.daily_table, column)
            side.append((r.scored.record_id, *(by_year.get(y) for y in years)))
        parts.append(f"{label}\n\n" + _md_table(("line", *(str(y) for y in years)), side))
    return "\n\n".join(parts)


def _window_row(record_id: str, net: np.ndarray) -> tuple[object, ...]:
    windows = rolling_sums(net)
    if len(windows):
        return (
            record_id,
            len(windows),
            float(windows.min()),
            float(np.median(windows)),
            float(windows.max()),
            float((windows > 0).mean()),
        )
    return (record_id, 0, None, None, None, None)


def _rolling_table(rows: Sequence[Row]) -> str:
    headers = ("line", "windows", "lowest", "median", "highest", "shareAboveZero")
    body = [_window_row(r.scored.record_id, r.scored.net_by_day) for r in rows]
    parts = [
        f"## Rolling {ROLLING_DAYS}-day windows\n\nThe sum of the daily net over every window of {ROLLING_DAYS} "
        "consecutive UTC days, the daily net being the mean over the ten coins of each coin's net log return that day "
        "(a coin with no bar counts zero). Window sums of the series that the artifacts hold, no new statistic. "
        "Per line the number of windows and their lowest, middle and highest sum, and the share of windows above "
        "zero. Below it the same figures for the long net and the short net apart (the `longNet` and `shortNet` "
        "columns of the daily rows).\n\n" + _md_table(headers, body)
    ]
    for label, column in (("Long net", "longNet"), ("Short net", "shortNet")):
        side = [_window_row(r.scored.record_id, _side_daily_series(r.scored.daily_table, column)) for r in rows]
        parts.append(f"{label}\n\n" + _md_table(headers, side))
    return "\n\n".join(parts)


def _usage_section(usage: pd.DataFrame) -> str:
    rows = [
        (r.timeframe, r.symbol, int(r.draws), float(r.meanSkippedShare), "yes" if r.flagged else "no")
        for r in usage.itertuples()
    ]
    flagged = usage[usage["flagged"]]
    names = ", ".join(f"{r.symbol} at {r.timeframe}" for r in flagged.itertuples()) or "none"
    return (
        "## Skipped surrogate blocks (block shuffle only)\n\nThe mean share of the blocks of a block-shuffle draw that "
        f"a coin skipped, because it lacked a return inside the block. Flag: above {SKIPPED_BLOCKS_FLAG:.0%}. "
        f"Flagged: {names}.\n\n" + _md_table(("timeframe", "coin", "draws", "meanSkippedShare", "flagged"), rows)
    )


def _daily_view_section(rows: Sequence[Row]) -> str:
    body = [
        (
            r.scored.record_id,
            r.scored.extras["exitBarSettlements"],
            r.scored.extras["netWithCoveredFundingPerBar"],
            r.scored.extras["netWithAllExitBarFundingPerBar"],
        )
        for r in rows
        if r.scored.timeframe == "1d" and r.scored.kind == "trial"
    ]
    return (
        "## 1d funding view\n\nAt 1d the settlements inside an exit bar (08:00 and 16:00 UTC of the exit day) are not "
        "charged to an intrabar exit, because the bar does not say whether the trade was still open then (study "
        'brief, "Rules of one cell", item 9). Per 1d line the count of such settlements over every intrabar exit '
        "and the funding-net figure with all of them charged against the trade, beside the figure as booked (the "
        "trades the funding rows cover). A view, not a cell.\n\n"
        + _md_table(("line", "settlementsNotCharged", "netWithFundingPerBar", "netWithAllExitBarFundingPerBar"), body)
    )


def _notes_section() -> str:
    return (
        "## Notes\n\n"
        "- Every figure here is on history before 2025-01-01 and none is a sealed read. A cell is a nomination at "
        "most, and only the scan of the confirmation rule can name one.\n"
        "- The lines are listed in the order of the declaration in every table. No table is ordered by a figure.\n"
        "- The held run (the compression breakouts and the volatility-scaled size) and T1-B (the wide universe) are "
        "not built here.\n"
        "- The surrogates rebuild open, high and low from their ratios to the close, so a stop fires on a rebuilt "
        "bar's own high and low. The block shuffle keeps the drift and the volatility inside a block, the sign flip "
        "keeps every absolute size and removes the direction.\n"
        "- Nothing here is a claim."
    )


def _artifact_section(report: ArtifactReport) -> str:
    """Built after the write, from the values the write returns: it calls nothing on the market."""
    rows = [(name, report.rows[name], report.file_bytes[name]) for name in report.names]
    return (
        "## Artifacts\n\n"
        f"{TRADES_FILE}: one row per trade of every line and coin (the engine's columns, `unit`, `exitKind`, "
        "`intrabar`, `stopLevel`, `targetLevel`, `exitSignalIdx` equal to `exitIdx - 1 - delay` for a signal exit and "
        "-1 otherwise, the funding columns of `trade_funding`, no weight column), one row group per line that has a "
        f"trade. {DAILY_FILE}: one row per line, coin and UTC day with a bar, flat days included, with the day's bars, "
        "gross, cost, net, long net and short net, one row group per line. Both files were read back and every "
        "line's daily rows were rebuilt from its trades, the treated bars and the funding rows of the pull (held "
        "bars from `entryIdx` through `exitIdx - 1` for an open-based exit, through `exitIdx` for an intrabar exit and "
        "through the last bar for a trade marked open, cost on `entryIdx` and `exitIdx`) within "
        f"{CONSISTENCY_REL_TOL:g} relative and {CONSISTENCY_ABS_TOL:g} absolute. {report.lines_checked} lines were "
        "rebuilt. A trade marked open at the end of a trial line pays no exit cost, in the baseline it does.\n\n"
        + _md_table(("file", "rows", "bytes"), rows)
    )


def _header(declaration: Declaration, digest: str) -> list[str]:
    fingerprints = ", ".join(f"{name} {sha}" for name, sha in sorted(declaration.fingerprints.items()))
    return [
        *HEADER_LINES,
        f"Cost model: {cost_text()}",
        f"Data fingerprints: {fingerprints}. Declaration {digest}.",
        f"Two nulls, {DRAWS} and {SIGN_DRAWS} draws for every trial line: {NULL_NAME} is the tested null (`p`), "
        f"{SIGN_NULL_NAME} is the second null (`pSign`, not tested).",
    ]


# 9b. Preflight: the inputs of a run, counted. No draw, no score, no return, position or episode.


def _iso(ms: int) -> str:
    return (_EPOCH_UTC + timedelta(milliseconds=ms)).strftime("%Y-%m-%dT%H:%M:%SZ")


def guarded_writer(write: Callable[[str], None]) -> Callable[[str], None]:
    """A writer that refuses any line that holds a date of 2025-01-01 or later."""

    def out(line: str) -> None:
        for year, month, day in _DATE.findall(line):
            if (int(year), int(month), int(day)) >= (_FIRST_SEALED_YEAR, 1, 1):
                raise RuntimeError(f"the preflight refuses to print a date from the sealed span: {line!r}")
        write(line)

    return out


def first_defined(frame: pd.DataFrame) -> dict[str, int | None]:
    """The first bar index at which each entry rule's signal is defined, the unit mask included: the end of the warm-up.

    It depends on the number of bars each formula reads and on a finite `u`, and on no trigger. A rule that is never
    defined has None.
    """
    high = frame["high"].to_numpy(dtype=np.float64)
    low = frame["low"].to_numpy(dtype=np.float64)
    close = frame["close"].to_numpy(dtype=np.float64)
    unit = t1_signals.unit(high, low, close)
    return {
        entry_id: t1_signals.with_unit(t1_signals.entry_state(entry_id, high, low, close), unit).first_defined
        for entry_id, _family in t1_declaration.ENTRIES
    }


def preflight_lines(market: Mapping[str, Coin], digest: str, matches: bool) -> list[str]:
    """The lines of the preflight for a loaded market: the declaration hash, the four counts of the grid, the counts of
    every coin and timeframe and of every coin's funding. No figure of a line, no price, no return."""
    lines = [
        f"declaration hash {digest}",
        f"config declarationHash {'matches' if matches else 'DIFFERS'}",
        f"cells {t1_declaration.N_CELLS}",
        f"trial_lines {t1_declaration.N_TRIAL_LINES}",
        f"controls {t1_declaration.N_CONTROLS}",
        f"charged {t1_declaration.N_CHARGED}",
        f"coins {len(market)}",
    ]
    for symbol, coin in market.items():
        for timeframe in t1_bars.TIMEFRAMES:
            found = coin.bars[timeframe]
            frame = found.frame
            first = _iso(int(frame["openTime"].iloc[0])) if len(frame) else "n/a"
            last = _iso(int(frame["openTime"].iloc[-1])) if len(frame) else "n/a"
            lines.append(
                f"{symbol} {timeframe} bars {len(frame)} first_open {first} last_open {last} "
                f"dropped_flat {found.dropped_flat} missing_steps {found.missing_steps} "
                f"missing_days {found.missing_days} bad_bars {found.bad_bars} overlay_pulled {found.overlay.pulled} "
                f"overlay_replaced {found.overlay.replaced} overlay_differ {found.overlay.differ}"
            )
            defined = first_defined(frame) if len(frame) else {}
            names = " ".join(f"{entry}={'none' if at is None else at}" for entry, at in defined.items())
            lines.append(f"{symbol} {timeframe} first_defined_bar {names}")
        lines.append(
            f"{symbol} funding_rows {len(coin.funding)} off_grid_4h {t1_bars.off_grid_settlements(coin.funding)}"
        )
    return lines


def run_preflight(config_path: str, write: Callable[[str], None]) -> int:
    """Counts of the declaration and of the loaded bars, and the declaration hash for the config. No figure of a line.

    Prints the declaration hash and whether the config's hash matches, the four counts of the grid, then for every coin
    and timeframe the bar count, the first and last bar open, the flat zero-volume bars dropped, the missing steps and
    the days they touch, the bars that the cell engine would refuse, the overlay counts, and for each entry rule the
    bar index at which its signal is first defined; then per coin the funding rows and the settlements that do not fall
    on a 4h bar open. Returns 1 (after printing everything) when the hash of the config differs from the rebuilt one.
    """
    emit = guarded_writer(write)
    with open(config_path, encoding="utf-8") as handle:
        config = json.load(handle)
    runner.validate_config(config)
    settings = parse_config(config)
    datasets = runner.fingerprint(config["datasets"])
    paths = {entry["id"]: Path(entry["path"]) for entry in config["datasets"]}
    _, digest = rebuild_declaration(datasets)
    market = load_market(paths)
    matches = digest == settings.declaration_hash
    for line in preflight_lines(market, digest, matches):
        emit(line)
    return 0 if matches else 1


# 10. Run


class Terminated(SystemExit):
    """The run was ended by SIGTERM. A `SystemExit` with code 143, so that the runner's own `except BaseException` logs
    it and the process ends with that code."""


@contextlib.contextmanager
def _sigterm_raises() -> Iterator[None]:
    """Turn a SIGTERM into an exception (`Terminated`) for the life of the block, so that a terminated run unwinds
    through `write_artifacts` and removes its files. The old handler is restored on the way out. Outside the main
    thread signals cannot be set, and the block runs with them as they are.

    # CHOICE: a copy of `x1_cross_section._sigterm_raises`, so that this study does not import a private name.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def handler(signum: int, frame: Any) -> None:
        raise Terminated(TERMINATE_CODE)

    previous = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_DFL if previous is None else previous)


def run(context: Context, planned: list[Planned]) -> StudyOutput:
    """Score every line, draw the nulls, map the results, build the report, then write the artifacts and check them.

    All of the real-data work happens before the first file is written: the load, the real pass of every line with
    its tables and their consistency check, the draws of both nulls, the results, their validation against the plan and
    every section of the report that does not describe the artifacts. The artifacts are the last step that can fail:
    they are written under a partial name, read back, rebuilt and checked, and only then renamed. A failure, a SIGTERM
    included (`docker stop -t 300`), leaves no artifact. There is no shard, no done marker and no resume: a crash
    reruns the whole study.
    """
    with _sigterm_raises():
        return _run(context, planned)


def _run(context: Context, planned: list[Planned]) -> StudyOutput:
    settings = parse_config(context.config)
    workers = worker_count()
    declaration, digest = rebuild_declaration(context.datasets)
    if digest != settings.declaration_hash:
        raise ConfigError("the declaration hash of the config differs from the rebuilt one")
    trial = TRIAL_LINES
    expected = [t1_declaration.cell_id(line) for line in trial] + list(t1_declaration.control_ids())
    if [item.record_id for item in planned] != expected:
        raise ValueError("the planned records are not the lines of the declaration")
    market = _MARKET.pop(_market_key(context), None) or load_market(context.paths)
    basis = Basis(
        frames={timeframe: bars_of(market, timeframe) for timeframe in t1_bars.TIMEFRAMES},
        funding={symbol: coin.funding for symbol, coin in market.items()},
        costs={symbol: cost_of(symbol) for symbol in market},
    )

    # The real pass first, with the tables and their check, so that a line that its own trades do not reproduce does
    # not cost the draws.
    scored: dict[str, Scored] = {}
    for timeframe in t1_bars.TIMEFRAMES:
        lines = [line for line in trial if line.timeframe == timeframe]
        for line in score_timeframe(basis, timeframe, lines):
            scored[line.record_id] = line
    outcomes = run_draws(
        draw_inputs(basis.frames, basis.costs, trial), settings.module_seed, settings.sign_seed, workers
    )
    usage = skipped_shares(outcomes)

    cost = cost_text(list(basis.costs))
    results: list[Result] = []
    rows: list[Row] = []
    for item in planned:
        line = scored[item.record_id]
        block = sign = None
        notes = ""
        if item.kind == "trial":
            block = np.array([draw.figures[item.record_id] for draw in outcomes[(line.timeframe, NULL_NAME)]])
            sign = np.array([draw.figures[item.record_id] for draw in outcomes[(line.timeframe, SIGN_NULL_NAME)]])
            flagged = usage[usage["flagged"] & (usage["timeframe"] == line.timeframe)]["symbol"].tolist()
            if flagged:
                notes = f"More than 25% of the surrogate blocks are skipped for {', '.join(flagged)}."
        result, p, p_sign = to_result(item, line, block, sign, notes, cost)
        results.append(result)
        rows.append(Row(line, p, p_sign))
    runner.validate_results(planned, results)

    preflight: list[str] = []
    preflight_lines_out = guarded_writer(preflight.append)
    for text in preflight_lines(market, digest, True):
        preflight_lines_out(text)
    sections = [
        _declaration_section(declaration, digest),
        _preflight_section(preflight),
        _cell_table(rows),
        _control_table(rows),
        _year_table(rows),
        _rolling_table(rows),
        _usage_section(usage),
        _daily_view_section(rows),
        _notes_section(),
    ]
    report = write_artifacts([scored[item.record_id] for item in planned], basis, context.run_dir)
    sections.append(_artifact_section(report))
    return StudyOutput(
        results=results, sections=sections, artifacts=list(report.names), header=_header(declaration, digest)
    )


# 11. Timing and size


def _peak_memory_mb() -> tuple[float, float]:
    """The peak resident memory of this process and of its largest finished child, in MB."""
    # Linux reports kilobytes, macOS bytes.
    scale = 1.0 / (1024.0 * 1024.0) if sys.platform == "darwin" else 1.0 / 1024.0
    return (
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale,
        resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * scale,
    )


_HOUR_PATTERN = 1.0 + 0.4 * np.sin(2.0 * np.pi * (np.arange(24) - 8) / 24.0)


def timing_frames(
    n_days: int, seed: int = TIMING_SEED
) -> tuple[dict[str, dict[str, pd.DataFrame]], dict[str, pd.DataFrame]]:
    """Synthetic bars of the ten signal coins in the shape of the real panel, and their funding, for timing only.

    The 1h frame of a coin is a random walk with an hour-of-day pattern in its volatility. The first two coins (BTC and
    ETH in the real panel) start on the first day, the other eight on days spread evenly between day 5 and day 266 of
    1,827, scaled to `n_days`, so that the bar counts are those of the real panel when `n_days` is 1,827. The 4h and 1d
    frames are the resample of the 1h frame (`bars.resample`). Funding is three settlements a day with small rates.
    Nothing here is a market, and no real value is read.

    # CHOICE: GARCH-free, as the brief allows: independent normal hourly returns with a standard deviation of 0.5% times
    # a daily pattern of mean 1, and high and low excursions from absolute normals. Timing only.
    """
    hour_ms = INTERVAL_MS["1h"]
    offsets = [0, 0, *np.round(np.linspace(5, 266, 8) / REAL_DAYS * n_days).astype(int).tolist()]
    frames: dict[str, dict[str, pd.DataFrame]] = {timeframe: {} for timeframe in t1_bars.TIMEFRAMES}
    funding: dict[str, pd.DataFrame] = {}
    for i, symbol in enumerate(SIGNAL_COINS):
        rng = np.random.default_rng([seed, i])
        start_ms = TIMING_START_MS + offsets[i] * DAY_MS
        n = (n_days - offsets[i]) * 24
        hour = (start_ms // hour_ms + np.arange(n)) % 24
        scale = _HOUR_PATTERN[hour]
        price = 10.0 * (i + 1)
        close = price * np.exp(np.cumsum(0.005 * scale * rng.standard_normal(n)))
        opens = np.concatenate(([price], close[:-1]))
        high = np.maximum(opens, close) * np.exp(np.abs(rng.normal(0.0, 0.002, n)) * scale)
        low = np.minimum(opens, close) * np.exp(-np.abs(rng.normal(0.0, 0.002, n)) * scale)
        volume = np.exp(rng.normal(5.0, 0.5, n))
        hourly = pd.DataFrame(
            {
                "openTime": start_ms + np.arange(n, dtype=np.int64) * hour_ms,
                "open": opens,
                "high": high,
                "low": low,
                "close": close,
                "volume": volume,
                "quoteVolume": volume * close,
                "trades": np.full(n, 100.0),
                "takerBuyVolume": volume * 0.5,
            }
        )[list(BAR_COLUMNS)]
        frames["1h"][symbol] = hourly
        frames["4h"][symbol] = resample(hourly, "1h", "4h")[0]
        frames["1d"][symbol] = resample(hourly, "1h", "1d")[0]
        times = start_ms + np.arange(n // 8 + 1, dtype=np.int64) * 8 * hour_ms
        funding[symbol] = pd.DataFrame(
            {
                "time": times,
                "rate": rng.normal(0.00005, 0.0002, len(times)),
                "intervalHours": np.full(len(times), 8.0),
            }
        )
    return frames, funding


def run_timing(out: Path, n_days: int, write: Callable[[str], None]) -> int:
    """Time one pass of every line and one draw of each null on a synthetic panel, and project the whole run.

    One worker, whatever `T1_WORKERS` says. No real data is read and no figure of a line is printed: only seconds,
    counts of lines, bytes and projections. The artifacts are written under `out`, read back and checked, measured and
    deleted. The draws use `TIMING_SEED`, which is none of the three registered seeds. Everything is scaled to the real
    panel by the ratio of its bars to the panel's, per timeframe (the ratio is 1.0 on 1,827 days, up to the ragged
    starts). Returns 1 when the projection exceeds `HOURS_LIMIT` hours on six workers or the artifacts exceed
    `SIZE_LIMIT_BYTES`: the study does not decide what happens then, the research lead does.
    """
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("--out must be an empty folder or one that does not exist")
    if n_days < TIMING_MIN_DAYS:
        raise ValueError(f"--days must be at least {TIMING_MIN_DAYS}")
    if TIMING_START_MS + n_days * DAY_MS > EXPLORE_END_MS:
        most = (EXPLORE_END_MS - TIMING_START_MS) // DAY_MS
        raise ValueError(f"--days must be at most {most}: the panel ends before {EXPLORE_END}")
    frames, funding = timing_frames(n_days)
    basis = Basis(frames=frames, funding=funding, costs={symbol: cost_of(symbol) for symbol in SIGNAL_COINS})
    trial = TRIAL_LINES
    inputs = draw_inputs(frames, basis.costs, trial)
    panel_bars = {
        timeframe: sum(len(frame) for frame in frames[timeframe].values()) for timeframe in t1_bars.TIMEFRAMES
    }
    factor = {timeframe: REAL_BARS[timeframe] / panel_bars[timeframe] for timeframe in t1_bars.TIMEFRAMES}
    write(
        f"timing panel: {len(SIGNAL_COINS)} synthetic coins, {n_days} days, bars {panel_bars} "
        f"(the real panel: {REAL_BARS}), 1 worker. Draws use the seed {TIMING_SEED} and {TIMING_SEED + 1}, none of the "
        f"registered seeds {t1_declaration.MODULE_SEED}, {t1_declaration.SIGN_SEED}, {t1_declaration.CALIBRATION_SEED}."
    )

    pass_seconds: dict[str, float] = {}
    lines_of: dict[str, int] = {}
    scored: list[Scored] = []
    build_seconds = 0.0
    for timeframe in t1_bars.TIMEFRAMES:
        lines = [line for line in trial if line.timeframe == timeframe]
        started = time.perf_counter()
        results = score_real(frames[timeframe], timeframe, basis.costs, funding, lines=lines)
        pass_seconds[timeframe] = time.perf_counter() - started
        lines_of[timeframe] = len(results)
        started = time.perf_counter()
        scored.extend(scored_from_results(basis, timeframe, results))
        build_seconds += time.perf_counter() - started
        write(
            f"real pass {timeframe}: {pass_seconds[timeframe]:.1f} s for {lines_of[timeframe]} lines "
            f"({pass_seconds[timeframe] / lines_of[timeframe]:.3f} s a line pass)"
        )
    write(f"tables and their check, serial: {build_seconds:.1f} s")

    draw_seconds: dict[tuple[str, str], float] = {}
    for timeframe in t1_bars.TIMEFRAMES:
        for null in (NULL_NAME, SIGN_NULL_NAME):
            started = time.perf_counter()
            surrogate_draw(inputs, TIMING_SEED, TIMING_SEED + 1, DrawTask(timeframe, null, 0))
            draw_seconds[(timeframe, null)] = time.perf_counter() - started
        write(
            f"one draw {timeframe}: {draw_seconds[(timeframe, NULL_NAME)]:.2f} s {NULL_NAME}, "
            f"{draw_seconds[(timeframe, SIGN_NULL_NAME)]:.2f} s {SIGN_NULL_NAME}"
        )

    report = write_artifacts(scored, basis, out, keep=False)
    write(
        f"artifact writing, serial: {report.write_seconds:.1f} s; read-back check, serial: "
        f"{report.check_seconds:.1f} s ({report.lines_checked} lines rebuilt)"
    )
    own, children = _peak_memory_mb()
    write(f"peak memory: {own:.0f} MB in this process, {children:.0f} MB in the largest child process")

    draws_core = sum(
        factor[tf] * (DRAWS * draw_seconds[(tf, NULL_NAME)] + SIGN_DRAWS * draw_seconds[(tf, SIGN_NULL_NAME)])
        for tf in t1_bars.TIMEFRAMES
    )
    serial = sum(factor[tf] * pass_seconds[tf] for tf in t1_bars.TIMEFRAMES)
    serial += (
        (build_seconds + report.write_seconds + report.check_seconds)
        * sum(REAL_BARS.values())
        / sum(panel_bars.values())
    )
    hours = (draws_core / TIMING_WORKERS + serial) / 3600.0
    write(
        f"projection of {DRAWS} + {SIGN_DRAWS} draws of every timeframe: {draws_core / 3600:.2f} core-hours, "
        f"{draws_core / TIMING_WORKERS / 3600:.2f} hours on {TIMING_WORKERS} workers; real pass, tables, artifacts "
        f"and their check, one process: {serial / 3600:.2f} hours; the whole run: {hours:.2f} hours "
        "(assuming that the workers do not slow each other)"
    )
    by_timeframe = dict.fromkeys(t1_bars.TIMEFRAMES, 0)
    for record_id in {**report.trades_bytes, **report.daily_bytes}:
        by_timeframe[traits_of(record_id).timeframe] += report.trades_bytes.get(record_id, 0) + report.daily_bytes.get(
            record_id, 0
        )
    total, arithmetic = project_artifact_bytes(by_timeframe, panel_bars)
    write("artifact size projection (trades.parquet and daily.parquet, 675 records):")
    for line in arithmetic:
        write(f"  {line}")
    stop = False
    if hours > HOURS_LIMIT:
        write(
            f"STOP: the projection exceeds {HOURS_LIMIT:g} hours on {TIMING_WORKERS} cores. Nothing starts until the "
            "research lead decides."
        )
        stop = True
    if total > SIZE_LIMIT_BYTES:
        write(
            f"STOP: the projection exceeds {SIZE_LIMIT_BYTES / 1e9:.0f} GB. Nothing starts until the research lead "
            "decides."
        )
        stop = True
    return 1 if stop else 0


# 12. Command line


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.studies.t1_time_series")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--timing", action="store_true")
    parser.add_argument("--config")
    parser.add_argument("--out")
    parser.add_argument("--days", type=int, default=REAL_DAYS)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """`--preflight --config FILE` and `--timing --out DIR [--days N]`. Neither runs the registered study or writes a
    log, and the timing reads no real data.

    Exit 2 for a bad argument or config, 1 when the config's declaration hash differs from the rebuilt one (preflight
    prints everything first) or when the timing projects more than 12 hours on six cores or more than 20 GB of
    artifacts (it prints everything first and says that nothing starts until the research lead decides).
    """
    args = build_parser().parse_args(argv)
    try:
        if args.preflight:
            if not args.config:
                raise ValueError("--preflight needs --config")
            return run_preflight(args.config, print)
        if not args.out:
            raise ValueError("--timing needs --out")
        return run_timing(Path(args.out), args.days, print)
    except ArtifactError:
        # An artifact consistency failure is not a bad argument: its own message, without the value of the failure
        # (the message of the error can hold a figure of a line).
        print("artifact consistency check failed", file=sys.stderr)
        return 2
    except (OSError, ValueError, runner.RunnerError) as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # `-m` runs this file as `__main__`: call the imported module so that one set of classes is in use.
    from sandbox.studies import t1_time_series

    raise SystemExit(t1_time_series.main())
