"""Study T1, part 1: time-series rules with exits on the ten signal coins. SANDBOX, exploration, no claim.

This part holds the config, the plan, the look-ahead cases, the real pass of every line (`score_real`) and the
preflight. It draws no surrogate, runs no null and writes no artifact: those are part 2 of the build (brief 30c2). The
words of the study brief (`briefs/T1-time-series-exits-draft4.md`, draft 4) and of build brief 30c1 govern.

The data are the `um-1h`, `um-1d` and `um-funding` pulls and the export `research-p3c`, read through `sandbox.t1_bars`.
Every bar and every funding row ends before `EXPLORE_END` (2025-01-01 00:00 UTC): the span from there to the end of
history is sealed (owner, 2026-12-02), and nothing here reads or prints a row of it.

`sandbox.runner` runs the study. Look at the inputs first, from `scripts/research/py`. `--preflight` prints plain counts
and the declaration hash that the config must hold, and exits 1 when the config's hash is another. It prints no price,
no return and no figure of a line, and no date from 2025-01-01 on:

    python -m sandbox.studies.t1_time_series --preflight --config CONFIG.json

The environment variable T1_WORKERS (default 1, at most 6) sets the number of worker processes of part 2. The config has
no key for it, and it changes no result.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from sandbox import costs, pulls, runner, t1_bars, t1_cells, t1_declaration, t1_signals
from sandbox.atlas import bar_returns, pooled_per_bar
from sandbox.bars import DAY_MS, INTERVAL_MS
from sandbox.calibrate_x1 import code_digest
from sandbox.causality import CausalCase
from sandbox.measures import baseline_episodes, rule_trades, trade_funding
from sandbox.runner import Context, Planned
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
CASE_SEED = 20261230
CASE_COST = 0.0005
POSITION_ENTRY = "ma10-50"
POSITION_EXIT = "s2sig"
POSITION_DELAY = 1
EXIT_CODES = {kind: code for code, kind in enumerate(t1_cells.EXIT_KINDS, start=1)}

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_WORKERS_RE = re.compile(r"[1-9][0-9]*")
_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})")
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_FIRST_SEALED_YEAR = 2025

__all__ = [
    "CONFIG_KEYS",
    "ConfigError",
    "Coin",
    "LineResult",
    "Prepared",
    "SIGNAL_COINS",
    "Settings",
    "causal_cases",
    "cost_of",
    "daily_of",
    "load_market",
    "main",
    "parse_config",
    "plan",
    "prepare",
    "rebuild_declaration",
    "run_preflight",
    "score_baseline",
    "score_line",
    "score_real",
    "worker_count",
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
    `MIN_COIN_BARS` bars at a timeframe. The span of a record is the first open to the last close of the ten coins'
    treated bars at its timeframe, which cannot pass the end of exploration.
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
        spans[timeframe] = _span(list(frames.values()), INTERVAL_MS[timeframe])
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
        for line in t1_declaration.trial_lines()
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
    it is left out, and a frame cut shorter must reproduce every earlier row.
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
    at = done["exitIdx"].to_numpy(dtype=np.int64)
    code = np.zeros(n, dtype=np.int64)
    price = np.full(n, np.nan)
    entry_idx = np.full(n, -1, dtype=np.int64)
    entry_price = np.full(n, np.nan)
    side = np.zeros(n, dtype=np.int64)
    code[at] = [EXIT_CODES[kind] for kind in done["exitKind"]]
    price[at] = done["exitPrice"].to_numpy(dtype=np.float64)
    entry_idx[at] = done["entryIdx"].to_numpy(dtype=np.int64)
    entry_price[at] = done["entryPrice"].to_numpy(dtype=np.float64)
    side[at] = done["sign"].to_numpy(dtype=np.int64)
    return pd.DataFrame(
        {
            "unit": unit,
            "positionAtOpen": run.position_at_open.astype(np.int64),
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
    each coin's trades in the engine's columns. `extras` holds only finite numbers or None.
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
) -> dict[str, float | None]:
    """The untested figures of one line, pooled over the coins.

    A trade's net is its gross log return less the cost of its fills. A trade marked open at the end pays no exit cost
    in the engine (`end_pays_exit` False) and pays it in M1's baseline (`end_pays_exit` True), as each scores it per
    bar.
    Funding: every settlement in (entryTime, exitTime] is charged, `exitTime` being the open time of the exit bar
    and, for
    a trade marked open at the end, the close of the last bar (study brief, "Rules of one cell", item 9). It is only
    computed when the funding rows were given.
    """
    nets: list[np.ndarray] = []
    kinds: list[np.ndarray] = []
    holds: list[np.ndarray] = []
    intrabar: list[np.ndarray] = []
    paid: list[np.ndarray] = []
    covered: list[np.ndarray] = []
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
    return extra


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
    return LineResult(
        record_id=record_id,
        kind=kind,
        timeframe=prep.timeframe,
        bars=int(pooled["bars"]),
        figure=pooled["net"],
        gross=pooled["gross"],
        years=tuple((int(y), int(n), float(g), float(v)) for y, n, g, v in pooled["years"]),
        extras=_extras(prep, pooled, trades, dropped_entries, end_pays_exit),
        daily={symbol: daily_of(returns[symbol]) for symbol in prep.symbols},
        trades=dict(trades),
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


# 5. Preflight: the inputs of a run, counted. No draw, no score, no return, position or episode.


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


def run_preflight(config_path: str, write: Callable[[str], None]) -> int:
    """Counts of the declaration and of the loaded bars, and the declaration hash for the config. No figure of a line.

    Prints the declaration hash and whether the config's hash matches, the four counts of the grid, then for every coin
    and timeframe the bar count, the first and last bar open, the flat zero-volume bars dropped, the missing steps and
    the days they touch, the overlay counts, and for each entry rule the bar index at which its signal is first defined;
    then per coin the funding rows and the settlements that do not fall on a 4h bar open. Returns 1 (after printing
    everything) when the hash of the config differs from the rebuilt one.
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
    emit(f"declaration hash {digest}")
    emit(f"config declarationHash {'matches' if matches else 'DIFFERS'}")
    emit(f"cells {t1_declaration.N_CELLS}")
    emit(f"trial_lines {t1_declaration.N_TRIAL_LINES}")
    emit(f"controls {t1_declaration.N_CONTROLS}")
    emit(f"charged {t1_declaration.N_CHARGED}")
    emit(f"coins {len(market)}")
    for symbol, coin in market.items():
        for timeframe in t1_bars.TIMEFRAMES:
            found = coin.bars[timeframe]
            frame = found.frame
            first = _iso(int(frame["openTime"].iloc[0])) if len(frame) else "n/a"
            last = _iso(int(frame["openTime"].iloc[-1])) if len(frame) else "n/a"
            emit(
                f"{symbol} {timeframe} bars {len(frame)} first_open {first} last_open {last} "
                f"dropped_flat {found.dropped_flat} missing_steps {found.missing_steps} "
                f"missing_days {found.missing_days} overlay_pulled {found.overlay.pulled} "
                f"overlay_replaced {found.overlay.replaced} overlay_differ {found.overlay.differ}"
            )
            defined = first_defined(frame) if len(frame) else {}
            names = " ".join(f"{entry}={'none' if at is None else at}" for entry, at in defined.items())
            emit(f"{symbol} {timeframe} first_defined_bar {names}")
        emit(f"{symbol} funding_rows {len(coin.funding)} off_grid_4h {t1_bars.off_grid_settlements(coin.funding)}")
    return 0 if matches else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.studies.t1_time_series")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true")
    parser.add_argument("--config")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """`--preflight --config FILE`. It does not run the registered study (the runner does) and writes no file or log.

    Exit 2 for a bad argument or config, 1 when the config's declaration hash differs from the rebuilt one (preflight
    prints everything first).
    """
    args = build_parser().parse_args(argv)
    try:
        if not args.config:
            raise ValueError("--preflight needs --config")
        return run_preflight(args.config, print)
    except (OSError, ValueError, runner.RunnerError) as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # `-m` runs this file as `__main__`: call the imported module so that one set of classes is in use.
    from sandbox.studies import t1_time_series

    raise SystemExit(t1_time_series.main())
