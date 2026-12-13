"""Study AB1: failed pushes with an intrabar flow condition, and break-and-retest entries, on the ten signal coins.
SANDBOX, exploration, no claim.

Part 1 holds the config, the market with the intrabar profile of every bar, the plan, the real pass of every line
(`score_real`), the look-ahead cases and the preflight. Part 2 holds the two nulls (200 draws each of the block shuffle
and the sign flip, every line re-scored on every surrogate, each surrogate bar with the profile of the real bar it was
rebuilt from, mirrored on a flipped bar), the results for the runner, the artifacts (`trades.parquet`, `daily.parquet`)
and their consistency check, the two views of the flow entries, the report, `run` and the timing command. The words of
the study brief (`briefs/AB1-absorption-and-retest-draft4.md`, final) and of the build briefs 37g1 and 37g2 govern. The
cells are T1's cell engine (`t1_cells.run_cell`, unchanged) fed by AB1's own triggers (`ab1_signals`), and everything
that is not specific to AB1's grid is T1's own code, imported from `sandbox.studies.t1_time_series` and not copied. The
four functions that call `traits_of` or each other (`check_line`, `check_files`, `write_artifacts`,
`scored_from_results`) are copied from T1's study without a change of their text, and a test compares the two.

The data are the `um-1h`, `um-1d`, `um-1m` and `um-funding` pulls and the export `research-p3c`. The bars are read as
T1 reads them (`sandbox.t1_bars`) and the minutes through `sandbox.ab1_profile`, which builds the 48-bucket profile of
every bar. Every bar, minute and funding row ends before `EXPLORE_END` (2025-01-01 00:00 UTC): the span from there to
the end of history is sealed (owner, 2026-12-02), and nothing here reads or prints a row of it.

`--preflight` prints plain counts and the declaration hash that the config must hold, and exits 1 when the config's hash
is another. It prints no price, no return and no figure of a line, and no date from 2025-01-01 on. Run it from
`scripts/research/py`:

    python -m sandbox.studies.ab1_absorption_retest --preflight --config CONFIG.json

The environment variable AB1_WORKERS (default 1, at most 6) sets the number of worker processes that draw the nulls.
The config has no key for it, and it changes no result. The registered study has no way to change the grid or the draw
counts: `DRAWS` and `SIGN_DRAWS` are module constants that only a test replaces.

`--timing --out DIR [--days N]` times one pass of every line and one draw of each null on a synthetic ten-coin panel
with profiles, of the real panel's shape, with one worker, and prints the projection of the whole run and of the
artifact size. It reads no real data, writes no figure of a line and deletes its files. It draws on the study timing
seed of the declaration:

    python -m sandbox.studies.ab1_absorption_retest --timing --out DIR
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
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, NoReturn

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from sandbox import (
    EXPLORE_END,
    EXPLORE_END_MS,
    ab1_declaration,
    ab1_profile,
    ab1_signals,
    ab1_synth,
    runner,
    t1_bars,
    t1_cells,
    t1_signals,
    t1_synth,
)
from sandbox.bars import BAR_COLUMNS, DAY_MS, INTERVAL_MS
from sandbox.calibrate_x1 import code_digest
from sandbox.causality import CausalCase
from sandbox.checks import ab1_stage0
from sandbox.measures import trade_funding
from sandbox.runlog import MARK
from sandbox.runner import Context, Planned, Result, StudyOutput
from sandbox.studies import t1_time_series as t1_study

# The same code path as T1, on the lead's instruction, brief 37g1: its private names are imported on purpose.
from sandbox.studies.t1_time_series import (
    _HEX64,
    _RETURN_FLOATS,
    _WORKERS_RE,
    ARTIFACT_FILES,
    CASE_BARS,
    CASE_COST,
    CONSISTENCY_ABS_TOL,
    CONSISTENCY_REL_TOL,
    DAILY_FILE,
    DAILY_SCHEMA,
    ERA,
    ERA_CODE_PERP,
    EXIT_CODES,
    EXPORT_ID,
    HEADER_LINES,
    HORIZONS,
    HOURS_LIMIT,
    MAX_WORKERS,
    MIN_COIN_BARS,
    NULL_NAME,
    PARQUET_COMPRESSION,
    PARTIAL_SUFFIX,
    REAL_BARS,
    REAL_DAYS,
    SIGN_NULL_NAME,
    SIGNAL_COINS,
    SIZE_LIMIT_BYTES,
    SKIPPED_BLOCKS_FLAG,
    TIMEFRAME_CODES,
    TIMING_MIN_DAYS,
    TIMING_WORKERS,
    TRADES_FILE,
    TRADES_SCHEMA,
    ArtifactError,
    ArtifactReport,
    Basis,
    DrawResult,
    DrawTask,
    LineResult,
    LineTraits,
    Row,
    Scored,
    Terminated,
    _artifact_section,
    _cell_table,
    _control_table,
    _daily_view_section,
    _engine_returns,
    _expect,
    _finish,
    _group_ids,
    _iso,
    _md_table,
    _open_expected,
    _peak_memory_mb,
    _plain_int,
    _preflight_section,
    _repaired,
    _rolling_table,
    _sigterm_raises,
    _span,
    _usage_section,
    _year_table,
    bytes_by_record,
    cost_of,
    cost_text,
    daily_of,
    daily_table,
    draw_stream,
    exit_bar_funding,
    guarded_writer,
    pooled_daily_net,
    project_artifact_bytes,
    rebuild_returns,
    skipped_shares,
    to_result,
    trades_table,
)
from sandbox.surrogates import BLOCK_BARS, BarSource, joint_sign_surrogates, joint_surrogates

STUDY_ID = "ab1-absorption-retest"
CONFIG_KEYS = ("include_holdout_a", "include_lockbox", "seed", "sign_seed", "datasets", "declarationHash")
# CHOICE: the config's dataset ids are the declaration's fingerprint names (`ab1_declaration.FINGERPRINT_NAMES`), and
# the export is the one `research-p3c`.
DATASET_KINDS = {"um-1h": "sums", "um-1d": "sums", "um-1m": "sums", "um-funding": "sums", "research-p3c": "export"}
WORKERS_ENV = "AB1_WORKERS"
# The runner input of each entry: the failed push and the retest read prices only, the absorption and the exhaustion
# read the volume and the taker-buy volume inside the bar. Both ids are in `runner.INPUTS`.
_INPUT_OF_FAMILY = {
    "failed_push": "price-ohlcv",
    "retest": "price-ohlcv",
    "absorption": "volume-taker-flow",
    "exhaustion": "volume-taker-flow",
}
INPUT_OF_ENTRY = {entry_id: _INPUT_OF_FAMILY[family] for entry_id, family in ab1_declaration.ENTRIES}
CONTROL_INPUT = "price-ohlcv"
# The 192 trial lines of the declaration. A test replaces it to run a few lines on a tiny panel.
TRIAL_LINES = ab1_declaration.trial_lines()

# The look-ahead cases. The seed of the registered run is `ab1_declaration.CASE_SEED`: this module writes no seed.
CASE_COINS = 3
CASE_LOOKBACK = 20
# 60 whole hourly bars and 37 minutes, so that no cut of the checker (50, 75 and 90 percent of the rows) falls on a bar
# edge.
CASE_MINUTE_ROWS = 3_637
POSITION_ENTRY = "fp20"
POSITION_EXIT = "s2tp4"
POSITION_DELAY = 1
ENTRY_CASE_IDS = ("fp20", "abs20", "exh20", "rt20")
CASE_START_MS = 1_577_836_800_000  # 2020-01-01 00:00 UTC
HOUR_MS = INTERVAL_MS["1h"]
MINUTE_MS = ab1_profile.MINUTE_MS
# The law of the synthetic minutes is the law of the synthetic hours at a tenth of the scale.
MINUTE_SCALE = 0.1
_OPEN_COLUMN = re.compile(r"^open(\d+)$")

__all__ = [
    "CASE_COINS",
    "CASE_LOOKBACK",
    "CASE_MINUTE_ROWS",
    "CONFIG_KEYS",
    "CONTROL_INPUT",
    "DATASET_KINDS",
    "INPUT_OF_ENTRY",
    "POSITION_DELAY",
    "POSITION_ENTRY",
    "POSITION_EXIT",
    "SIGNAL_COINS",
    "STUDY_ID",
    "TRIAL_LINES",
    "WORKERS_ENV",
    "ConfigError",
    "Coin",
    "LineResult",
    "Prepared",
    "Settings",
    "bars_of",
    "build_parser",
    "case_trigger_counts",
    "cases_for",
    "causal_cases",
    "cost_of",
    "daily_of",
    "first_defined",
    "guarded_writer",
    "load_market",
    "main",
    "minute_frame",
    "panel_frame",
    "parse_config",
    "plan",
    "prepare",
    "preflight_lines",
    "profiles_of_market",
    "rebuild_declaration",
    "run_preflight",
    "score_baseline",
    "score_line",
    "score_prepared",
    "score_real",
    "worker_count",
]
# CHOICE: part 2 adds its names to `__all__` here and leaves part 1's list as committed. The names that are T1's own and
# only re-exported (the constants and classes below that this module does not use itself) are listed too, so that they
# count as used.
__all__ += [
    "ARTIFACT_FILES",
    "DAILY_FILE",
    "DAILY_SCHEMA",
    "DRAWS",
    "ERA_CODE_PERP",
    "NULL_NAME",
    "SIGN_DRAWS",
    "SIGN_NULL_NAME",
    "SKIPPED_BLOCKS_FLAG",
    "TIMEFRAME_CODES",
    "TRADES_FILE",
    "TRADES_SCHEMA",
    "ArtifactError",
    "ArtifactReport",
    "Basis",
    "DrawInput",
    "DrawResult",
    "DrawTask",
    "LineTraits",
    "Row",
    "Scored",
    "Terminated",
    "carry_profiles",
    "check_files",
    "check_line",
    "draw_inputs",
    "draw_stream",
    "draw_tasks",
    "event_view",
    "flow_view",
    "run",
    "run_draws",
    "run_timing",
    "score_timeframe",
    "scored_from_results",
    "skipped_shares",
    "surrogate_draw",
    "surrogate_frames",
    "timing_market",
    "trade_net",
    "traits_of",
    "write_artifacts",
]


class ConfigError(ValueError):
    """The config or the declaration it names is refused."""


# 1. Config


@dataclass(frozen=True)
class Settings:
    """The validated config. The number of workers is not a key: it comes from `AB1_WORKERS` only."""

    module_seed: int
    sign_seed: int
    declaration_hash: str


def parse_config(config: object) -> Settings:
    """Validate every key of this study's config and return it. Unknown or missing keys are refused, nothing is coerced.

    `seed` is the module seed and `sign_seed` the sign-draw seed: both must equal the declared constants of
    `ab1_declaration`, so no config can change the grid or a null. `include_holdout_a` and `include_lockbox` must be
    true: the study reads the whole history before 2025-01-01. `datasets` holds exactly the five datasets of
    `DATASET_KINDS` (id and kind), each once, each with a path. A key that is not listed here is refused, `workers`
    included: only the environment variable sets the number of workers, as in T1.
    """
    if not isinstance(config, dict):
        raise ConfigError(f"config must be a dict, got {type(config).__name__}")
    missing = [key for key in CONFIG_KEYS if key not in config]
    unknown = sorted(set(config) - set(CONFIG_KEYS))
    if missing or unknown:
        raise ConfigError(f"config keys: missing {missing}, unknown {unknown}")
    for flag in ("include_holdout_a", "include_lockbox"):
        if config[flag] is not True:
            raise ConfigError(f"config[{flag!r}] must be true: AB1 reads the whole history before 2025-01-01")
    module_seed = ab1_declaration.MODULE_SEED
    sign_seed = ab1_declaration.SIGN_SEED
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
    """The number of worker processes: the environment variable `AB1_WORKERS` (a positive integer without a sign or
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


# 2. Declaration and market


def rebuild_declaration(datasets: Sequence[Mapping[str, str]]) -> tuple[ab1_declaration.Declaration, str]:
    """The declaration of the grid for the fingerprints of this run and the code of `sandbox/`, and its hash.

    `datasets` is the runner's `[{id, sha256}]`. `code_digest` is the function of `calibrate_x1` that T1 uses too: it
    hashes every `*.py` of the `sandbox` folder except `tests`, then the `r4` package.
    """
    sha = {str(d["id"]): str(d["sha256"]) for d in datasets}
    missing = [name for name in ab1_declaration.FINGERPRINT_NAMES if name not in sha]
    if missing:
        raise ConfigError(f"the datasets hold no fingerprint for {missing}")
    declaration = ab1_declaration.build_declaration(
        {name: sha[name] for name in ab1_declaration.FINGERPRINT_NAMES}, code_digest()
    )
    return declaration, ab1_declaration.declaration_hash(declaration)


@dataclass(frozen=True)
class Coin:
    """One coin: its treated bars by timeframe (with their counts), its raw funding rows, the intrabar profiles of its
    bars by timeframe (in the order of `bars[timeframe].frame`) and the count and the first and last open time of its
    1m rows (None when it has none). The minutes themselves are not kept."""

    bars: dict[str, t1_bars.CoinBars]
    funding: pd.DataFrame
    profiles: dict[str, ab1_profile.Profiles]
    minute_rows: int
    minute_first: int | None
    minute_last: int | None


def load_market(paths: Mapping[str, Path]) -> dict[str, Coin]:
    """The ten coins in `SIGNAL_COINS` order: every timeframe's treated bars, the funding rows and the profiles. Reads
    files.

    A pull whose manifest lists a period at or after the end of the sandbox's history is refused before any coin is
    read (`ab1_stage0._refuse_late_periods`, as Stage 0 does). The profiles are built by Stage 0's own function
    (`ab1_stage0.profiles_of`) so that the study builds exactly what Stage 0 counted. A coin's minutes frame, the large
    object, is released before the next coin is read.

    # CHOICE: a coin that the `um-1m` pull does not list is refused with a ValueError, as T1 refuses a coin that the bar
    # pull does not list. Stage 0 counts such an absence instead, because it only counts.
    """
    hourly = _open_expected(Path(paths["um-1h"]), "um-1h")
    daily = _open_expected(Path(paths["um-1d"]), "um-1d")
    minute_pull = _open_expected(Path(paths["um-1m"]), "um-1m")
    for name, pull in (("um-1h", hourly), ("um-1d", daily), ("um-1m", minute_pull)):
        ab1_stage0._refuse_late_periods(pull, name)
    funding = _open_expected(Path(paths["um-funding"]), "um-funding")
    export = Path(paths[EXPORT_ID])
    market: dict[str, Coin] = {}
    for symbol in SIGNAL_COINS:
        by_timeframe = {
            timeframe: t1_bars.load_coin_bars(daily if timeframe == "1d" else hourly, export, symbol, timeframe)
            for timeframe in t1_bars.TIMEFRAMES
        }
        funding_rows = t1_bars.load_funding_rows(funding, symbol)
        try:
            minutes = ab1_profile.load_minutes(minute_pull, symbol)
        except KeyError:
            raise ValueError(f"{symbol}: no 1m bars in the pull {minute_pull.directory}") from None
        profiles = {
            timeframe: ab1_stage0.profiles_of(by_timeframe[timeframe].frame, timeframe, minutes)
            for timeframe in t1_bars.TIMEFRAMES
        }
        rows = len(minutes)
        market[symbol] = Coin(
            bars=by_timeframe,
            funding=funding_rows,
            profiles=profiles,
            minute_rows=rows,
            minute_first=int(minutes["openTime"].iloc[0]) if rows else None,
            minute_last=int(minutes["openTime"].iloc[-1]) if rows else None,
        )
        del minutes
    return market


# The market that `plan` loaded, for `run` of the same context to take instead of reading the pulls twice.
_MARKET: dict[str, dict[str, Coin]] = {}


def _market_key(context: Context) -> str:
    return f"{context.config_hash}:{context.commit}"


def bars_of(market: Mapping[str, Coin], timeframe: str) -> dict[str, pd.DataFrame]:
    """The treated frames of every coin at one timeframe, in coin order."""
    return {symbol: coin.bars[timeframe].frame for symbol, coin in market.items()}


def profiles_of_market(market: Mapping[str, Coin], timeframe: str) -> dict[str, ab1_profile.Profiles]:
    """The profiles of every coin at one timeframe, in coin order."""
    return {symbol: coin.profiles[timeframe] for symbol, coin in market.items()}


# 3. Plan


def _one_row_per_bar(profiles: ab1_profile.Profiles, bars: int) -> bool:
    return len(profiles.volume) == bars and len(profiles.taker) == bars and len(profiles.usable) == bars


def plan(context: Context) -> list[Planned]:
    """The 192 trial lines, then the 3 controls, each of configurations 1.

    Refused: a config that `parse_config` refuses, a bad `AB1_WORKERS`, a declaration hash that differs from the one
    rebuilt here from the fingerprints of the datasets and the code of `sandbox/`, a coin with fewer than
    `MIN_COIN_BARS` bars at a timeframe, a coin and timeframe that hold a bar the cell engine would refuse (a range that
    does not hold its open and close, or a price that is not finite and above 0), and a coin and timeframe whose
    profiles do not have exactly one row per bar. Each is refused here naming the coin and the timeframe and no value,
    so that nothing is charged for a run that would stop at scoring. The span of a record is the first open to the last
    close of the ten coins' treated bars at its timeframe, which cannot pass the end of exploration.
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
        uneven = sorted(
            symbol
            for symbol, coin in market.items()
            if not _one_row_per_bar(coin.profiles[timeframe], len(frames[symbol]))
        )
        if uneven:
            raise ConfigError(f"at {timeframe} these coins hold profiles without one row per bar: {uneven}")
        spans[timeframe] = _span(list(frames.values()), INTERVAL_MS[timeframe])
    _MARKET.clear()
    _MARKET[_market_key(context)] = market
    universe = ",".join(sorted(SIGNAL_COINS))
    planned = [
        Planned(
            record_id=ab1_declaration.cell_id(line),
            kind="trial",
            universe=universe,
            span=spans[line.timeframe],
            input=INPUT_OF_ENTRY[line.entry],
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
            input=CONTROL_INPUT,
            horizon=HORIZONS[timeframe],
            target="control",
            configurations=1,
        )
        for timeframe, control_id in zip(ab1_declaration.TIMEFRAMES, ab1_declaration.control_ids(), strict=True)
    )
    return planned


# 4. The real pass of a line, with no null and no surrogate


class Prepared(t1_study.Prepared):
    """T1's `Prepared` with AB1's triggers: the bars of one timeframe ready to score, and the profiles of every bar.

    `profiles_by_symbol` is None for price-only use (an `abs` or `exh` entry then raises a ValueError from `signals`) or
    a mapping with exactly the coins of `bars_by_symbol`, each value holding the arrays `volume` and `taker` of shape
    `(len(frame), 48)` and `usable` of shape `(len(frame),)` and bool dtype. The entry states of an entry id are made
    once for all coins together (every coin feeds the reference set of the flow entries) and shared by the exits and
    both delay arms. Nothing here changes a frame or an array it was given.
    """

    def __init__(
        self,
        bars_by_symbol: Mapping[str, pd.DataFrame],
        timeframe: str,
        costs_by_symbol: Mapping[str, float],
        funding_by_symbol: Mapping[str, pd.DataFrame] | None,
        profiles_by_symbol: Mapping[str, ab1_profile.Profiles] | None,
    ) -> None:
        super().__init__(bars_by_symbol, timeframe, costs_by_symbol, funding_by_symbol)
        self.profiles: dict[str, ab1_profile.Profiles] | None = None
        if profiles_by_symbol is not None:
            self._check_profiles(profiles_by_symbol)
            self.profiles = dict(profiles_by_symbol)
        self._signal_bars: dict[str, ab1_signals.SignalBars] | None = None
        self._states: dict[str, dict[str, t1_signals.EntryState]] = {}
        self._events: dict[int, dict[str, ab1_signals.CoinEvents]] = {}
        self._flows: dict[tuple[int, str], dict[str, ab1_signals.FlowFlags]] = {}

    def _check_profiles(self, profiles_by_symbol: Mapping[str, ab1_profile.Profiles]) -> None:
        if not isinstance(profiles_by_symbol, Mapping) or set(profiles_by_symbol) != set(self.bars):
            given = set(profiles_by_symbol) if isinstance(profiles_by_symbol, Mapping) else set()
            raise ValueError(
                "profiles_by_symbol must be None or hold exactly the coins of bars_by_symbol, "
                f"these differ: {sorted(given ^ set(self.bars))}"
            )
        for symbol, frame in self.bars.items():
            profile = profiles_by_symbol[symbol]
            rows = len(frame)
            volume = np.asarray(getattr(profile, "volume", None))
            taker = np.asarray(getattr(profile, "taker", None))
            usable = np.asarray(getattr(profile, "usable", None))
            if not (
                volume.shape == (rows, ab1_profile.K)
                and taker.shape == (rows, ab1_profile.K)
                and usable.shape == (rows,)
                and usable.dtype == np.bool_
            ):
                raise ValueError(
                    f"{symbol}: the profile must hold volume and taker of {ab1_profile.K} columns and a bool usable, "
                    "one row per bar"
                )

    def signal_bars(self) -> dict[str, ab1_signals.SignalBars]:
        """Every coin's bars for `ab1_signals`, in coin order, built once. All three profile fields are None when this
        `Prepared` was given no profiles."""
        if self._signal_bars is None:
            built: dict[str, ab1_signals.SignalBars] = {}
            for symbol in self.symbols:
                a = self.arrays[symbol]
                profile = None if self.profiles is None else self.profiles[symbol]
                built[symbol] = ab1_signals.SignalBars(
                    open_time=a.open_time,
                    high=a.high,
                    low=a.low,
                    close=a.close,
                    unit=a.unit,
                    volume=None if profile is None else profile.volume,
                    taker=None if profile is None else profile.taker,
                    usable=None if profile is None else profile.usable,
                )
            self._signal_bars = built
        return self._signal_bars

    def states(self, entry_id: str) -> dict[str, t1_signals.EntryState]:
        """The entry state of every coin for one entry id, after the unit mask and the tie rule, computed once for all
        coins together.

        An entry id outside `ab1_signals.ENTRY_IDS` is not refused here: `ab1_signals` accepts any `<kind><n>`, and the
        tests use short lookbacks.
        """
        if entry_id not in self._states:
            self._states[entry_id] = ab1_signals.entry_states(entry_id, self.signal_bars(), self.step)
        return self._states[entry_id]

    def signals(self, symbol: str, entry_id: str) -> tuple[t1_signals.EntryState, np.ndarray, np.ndarray]:
        """The entry state of a coin and an entry id, and its long and short triggers.

        `t1_signals.fresh` is NOT applied: every trigger of AB1 is a one-bar event, and two triggers on consecutive bars
        are two events (study brief, "Into the engine"). `ab1_signals.entry_states` has applied `with_unit` and the tie
        rule already.
        """
        state = self.states(entry_id)[symbol]
        return state, state.long, state.short

    def events(self, n: int) -> dict[str, ab1_signals.CoinEvents]:
        """The failed pushes of every coin at lookback n, in coin order, computed once."""
        if n not in self._events:
            self._events[n] = {symbol: ab1_signals.events(bars, n) for symbol, bars in self.signal_bars().items()}
        return self._events[n]

    def flow(self, n: int, measure: str) -> dict[str, ab1_signals.FlowFlags]:
        """The flow condition of every event of every coin at lookback n for the measure "abs" or "exh", computed once.
        It needs profiles: without them this raises a ValueError."""
        if self.profiles is None:
            raise ValueError("the flow condition needs profiles, and this Prepared was given none")
        key = (n, measure)
        if key not in self._flows:
            times = {symbol: bars.open_time for symbol, bars in self.signal_bars().items()}
            self._flows[key] = ab1_signals.flow_flags(self.events(n), times, self.step, measure)
        return self._flows[key]


def prepare(
    bars_by_symbol: Mapping[str, pd.DataFrame],
    timeframe: str,
    costs_by_symbol: Mapping[str, float],
    funding_by_symbol: Mapping[str, pd.DataFrame] | None = None,
    *,
    profiles_by_symbol: Mapping[str, ab1_profile.Profiles] | None,
) -> Prepared:
    """The bars of one timeframe, the cost of a side per coin, optionally the funding rows and the profiles, ready for
    `score_line`."""
    return Prepared(bars_by_symbol, timeframe, costs_by_symbol, funding_by_symbol, profiles_by_symbol)


def score_line(prep: Prepared, line: ab1_declaration.Cell) -> LineResult:
    """The real pass of one trial line: every coin's cell on its own bars, pooled.

    No surrogate and no null. A line that makes no trade has a figure of 0.0 (its bars are counted as flat), as T1's
    lines do. `flip` is False for every AB1 entry, and `t1_cells.flips` is not called (it cannot parse an AB1 id).
    """
    if line.timeframe != prep.timeframe:
        raise ValueError(
            f"the line {ab1_declaration.cell_id(line)} is for {line.timeframe}, the bars are {prep.timeframe}"
        )
    if line.size not in ab1_declaration.SIZES:
        raise ValueError(f"size {line.size!r} is not declared")
    rule = t1_cells.exit_rule(line.exit)
    returns: dict[str, pd.DataFrame] = {}
    trades: dict[str, pd.DataFrame] = {}
    dropped = 0
    for symbol in prep.symbols:
        a = prep.arrays[symbol]
        state, long, short = prep.signals(symbol, line.entry)
        run = t1_cells.run_cell(
            a.open,
            a.high,
            a.low,
            a.close,
            a.unit,
            state,
            long,
            short,
            rule,
            line.delay,
            prep.costs[symbol],
            flip=False,
        )
        returns[symbol] = _engine_returns(run, a.open_time, prep.costs[symbol])
        trades[symbol] = run.trades
        dropped += run.dropped_entries
    return _finish(prep, ab1_declaration.cell_id(line), "trial", returns, trades, dropped, end_pays_exit=False)


def score_baseline(prep: Prepared) -> LineResult:
    """The baseline control `ab1-baseline-<tf>`: T1's control on the same bars (hold the direction of the sign of the
    expanding mean return so far), with AB1's record id.

    # CHOICE: the control is T1's function and not a copy, so that its arithmetic is T1's own. The record id is stored
    # nowhere but in `LineResult.record_id` (`_finish` puts it there and `_extras` does not read it), so replacing that
    # one field is all that differs.
    """
    result = t1_study.score_baseline(prep)
    return replace(result, record_id=ab1_declaration.BASELINE_ID_FORM.format(tf=prep.timeframe))


def score_prepared(
    prep: Prepared, *, lines: Sequence[ab1_declaration.Cell] | None = None, baseline: bool = True
) -> dict[str, LineResult]:
    """The real pass of every line of the timeframe of `prep`, by record id, then the control when `baseline` is True.
    `lines` defaults to the trial lines of the timeframe in declaration order."""
    chosen = (
        tuple(line for line in ab1_declaration.trial_lines() if line.timeframe == prep.timeframe)
        if lines is None
        else lines
    )
    out: dict[str, LineResult] = {}
    for line in chosen:
        result = score_line(prep, line)
        out[result.record_id] = result
    if baseline:
        control = score_baseline(prep)
        out[control.record_id] = control
    return out


def score_real(
    bars_by_symbol: Mapping[str, pd.DataFrame],
    timeframe: str,
    costs_by_symbol: Mapping[str, float],
    funding_by_symbol: Mapping[str, pd.DataFrame] | None = None,
    *,
    profiles_by_symbol: Mapping[str, ab1_profile.Profiles] | None,
    lines: Sequence[ab1_declaration.Cell] | None = None,
    baseline: bool = True,
) -> dict[str, LineResult]:
    """The real pass of every line of one timeframe, by record id: no null, no surrogate.

    A pure function of its arguments: nothing is modified, and part 2 calls it on surrogate frames with the profiles
    carried through the surrogate, the seam between the real pass and the draws (a sealed package would call it
    unchanged). `profiles_by_symbol` is None for price-only use. `lines` defaults to the 64 trial lines of the
    timeframe, and `baseline` adds the control line. `funding_by_symbol` holds each coin's raw funding rows, or None to
    skip the funding extras. No `score_from` argument exists: as in T1 it stays at the engine.
    """
    prep = prepare(
        bars_by_symbol,
        timeframe,
        costs_by_symbol,
        funding_by_symbol,
        profiles_by_symbol=profiles_by_symbol,
    )
    return score_prepared(prep, lines=lines, baseline=baseline)


# 5. Look-ahead cases


_Prices = tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]


def _walk(rng: np.random.Generator, n: int, scale: float = 1.0) -> _Prices:
    """Open, high, low and close of a random walk of `n` bars with regimes of drift and fat tails: the law of
    `t1_study.walk_frame`, drawn on the generator given. `scale` shrinks every volatility of it (1.0 is T1's law)."""
    drift = np.repeat(rng.normal(0.0, 0.002 * scale, n // 60 + 1), 60)[:n]
    ret = drift + 0.008 * scale * rng.standard_t(4, n)
    log_close = np.log(100.0) + np.cumsum(ret)
    close = np.exp(log_close)
    open_ = np.exp(log_close - ret)
    high = np.maximum(open_, close) * np.exp(np.abs(rng.normal(0.0, 0.006 * scale, n)))
    low = np.minimum(open_, close) * np.exp(-np.abs(rng.normal(0.0, 0.006 * scale, n)))
    return open_, high, low, close


def panel_frame(seed: int, n: int = CASE_BARS, coins: int = CASE_COINS) -> pd.DataFrame:
    """Hourly rows of `coins` synthetic coins from 2020-01-01 00:00 UTC: `openTime`, and for coin `i` the columns
    `open{i}`, `high{i}`, `low{i}`, `close{i}`, `usable{i}` (bool, True with probability 0.9), and the 48 volume
    buckets `v{i}_{k:02d}` (gamma, shape 2) and the 48 taker-buy buckets `b{i}_{k:02d}` (the volume bucket times a
    uniform on [0, 1)).

    The prices of coin `i` come from `default_rng([seed, 0, i])` and the flags and buckets from
    `default_rng([seed, 1, i])`, in that order. No column other than `openTime` ends in `Time` or `_time`, so the
    look-ahead checker alters every one of them.
    """
    data: dict[str, np.ndarray] = {"openTime": CASE_START_MS + np.arange(n, dtype=np.int64) * HOUR_MS}
    for i in range(coins):
        open_, high, low, close = _walk(np.random.default_rng([seed, 0, i]), n)
        flow = np.random.default_rng([seed, 1, i])
        usable = flow.random(n) < 0.9
        volume = flow.gamma(2.0, 1.0, size=(n, ab1_profile.K))
        taker = volume * flow.random((n, ab1_profile.K))
        data[f"open{i}"] = open_
        data[f"high{i}"] = high
        data[f"low{i}"] = low
        data[f"close{i}"] = close
        data[f"usable{i}"] = usable
        for k in range(ab1_profile.K):
            data[f"v{i}_{k:02d}"] = volume[:, k]
            data[f"b{i}_{k:02d}"] = taker[:, k]
    return pd.DataFrame(data)


def _coin_indices(frame: pd.DataFrame) -> list[int]:
    return sorted(int(match.group(1)) for name in frame.columns if (match := _OPEN_COLUMN.fullmatch(str(name))))


def _panel_bars(frame: pd.DataFrame) -> tuple[dict[str, ab1_signals.SignalBars], dict[str, np.ndarray]]:
    """The coins `c0`, `c1` and so on of a panel frame as `SignalBars`, and each coin's repaired open array.

    Every row is made valid FROM ITS OWN ROW ONLY, because the look-ahead check perturbs later rows at random: the
    prices by `_repaired` (a non-positive price becomes 1, the high is the largest and the low the smallest of the
    four), a volume bucket is the absolute value of its cell and 0.0 when it is not finite, a taker bucket the same and
    never above its volume bucket, and a row whose `usable{i}` is False holds NaN in all 96 buckets. The unit is
    `t1_signals.unit(high, low, close)`.
    """
    bars: dict[str, ab1_signals.SignalBars] = {}
    opens: dict[str, np.ndarray] = {}
    times = frame["openTime"].to_numpy(dtype=np.int64)
    for i in _coin_indices(frame):
        prices = pd.DataFrame(
            {
                "open": frame[f"open{i}"].to_numpy(dtype=np.float64),
                "high": frame[f"high{i}"].to_numpy(dtype=np.float64),
                "low": frame[f"low{i}"].to_numpy(dtype=np.float64),
                "close": frame[f"close{i}"].to_numpy(dtype=np.float64),
            }
        )
        open_, high, low, close = _repaired(prices)
        raw_volume = frame[[f"v{i}_{k:02d}" for k in range(ab1_profile.K)]].to_numpy(dtype=np.float64)
        raw_taker = frame[[f"b{i}_{k:02d}" for k in range(ab1_profile.K)]].to_numpy(dtype=np.float64)
        volume = np.where(np.isfinite(raw_volume), np.abs(raw_volume), 0.0)
        taker = np.minimum(np.where(np.isfinite(raw_taker), np.abs(raw_taker), 0.0), volume)
        usable = frame[f"usable{i}"].to_numpy(dtype=bool)
        volume[~usable] = np.nan
        taker[~usable] = np.nan
        bars[f"c{i}"] = ab1_signals.SignalBars(
            open_time=times,
            high=high,
            low=low,
            close=close,
            unit=t1_signals.unit(high, low, close),
            volume=volume,
            taker=taker,
            usable=usable,
        )
        opens[f"c{i}"] = open_
    return bars, opens


def _entry_case_builder(entry_id: str) -> Callable[[pd.DataFrame], pd.DataFrame]:
    def build(frame: pd.DataFrame) -> pd.DataFrame:
        coins, _ = _panel_bars(frame)
        states = ab1_signals.entry_states(entry_id, coins, HOUR_MS)
        columns: dict[str, np.ndarray] = {}
        for i in _coin_indices(frame):
            state = states[f"c{i}"]
            columns[f"defined{i}"] = state.defined
            columns[f"long{i}"] = state.long
            columns[f"short{i}"] = state.short
        return pd.DataFrame(columns, index=frame.index)

    return build


def _flow_case_build(frame: pd.DataFrame) -> pd.DataFrame:
    """The failed pushes of every coin with their three flow measures, and the flow condition of both measures with its
    reference count. The checker alters and removes the later rows of ALL coins at once, so this is the case that
    shows that a later bar or event of any coin never changes an earlier rank."""
    coins, _ = _panel_bars(frame)
    found = {name: ab1_signals.events(bars, CASE_LOOKBACK) for name, bars in coins.items()}
    times = {name: bars.open_time for name, bars in coins.items()}
    absorption = ab1_signals.flow_flags(found, times, HOUR_MS, "abs")
    exhaustion = ab1_signals.flow_flags(found, times, HOUR_MS, "exh")
    columns: dict[str, np.ndarray] = {}
    for i in _coin_indices(frame):
        events = found[f"c{i}"]
        columns[f"up{i}"] = events.up
        columns[f"down{i}"] = events.down
        columns[f"level{i}"] = events.level
        columns[f"s{i}"] = events.s
        columns[f"r{i}"] = events.r
        columns[f"g{i}"] = events.g
        columns[f"absHolds{i}"] = absorption[f"c{i}"].holds
        columns[f"absRef{i}"] = absorption[f"c{i}"].n_ref
        columns[f"exhHolds{i}"] = exhaustion[f"c{i}"].holds
        columns[f"exhRef{i}"] = exhaustion[f"c{i}"].n_ref
    return pd.DataFrame(columns, index=frame.index)


def minute_frame(seed: int, rows: int = CASE_MINUTE_ROWS) -> pd.DataFrame:
    """One coin's 1m rows from 2020-01-01 00:00 UTC with every column of `BAR_COLUMNS`: prices by the walk law at a
    minute scale, `volume` gamma (shape 2), `takerBuyVolume` the volume times a uniform on [0, 1), `quoteVolume` the
    volume times the close and `trades` a constant. Drawn on `default_rng([seed, 2])`."""
    rng = np.random.default_rng([seed, 2])
    open_, high, low, close = _walk(rng, rows, MINUTE_SCALE)
    volume = rng.gamma(2.0, 1.0, size=rows)
    taker = volume * rng.random(rows)
    return pd.DataFrame(
        {
            "openTime": CASE_START_MS + np.arange(rows, dtype=np.int64) * MINUTE_MS,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "quoteVolume": volume * close,
            "trades": np.full(rows, 100.0),
            "takerBuyVolume": taker,
        }
    )[list(BAR_COLUMNS)]


def _profile_case_build(frame: pd.DataFrame) -> pd.DataFrame:
    """The profile of every hourly bar of a 1m frame, one row per minute: the columns `v_{k:02d}` and `b_{k:02d}` (48
    each) and `usable`, holding the bar's profile and flag ON THE ROW OF THE LAST MINUTE of every bar that has all 60
    minutes in the frame, and 0.0 and False on every other row. So a row depends on minutes at or before it only.

    Each minute is repaired from its own row only (prices as `_repaired`, volume absolute and finite, taker between 0
    and the volume). The hourly bars come from the minutes present: open time `floor(openTime / 3_600_000) *
    3_600_000`, high the largest minute high, low the smallest minute low, volume `numpy.sum` of the minute volumes in
    time order.

    # CHOICE: a complete bar that is not flow-usable has NaN in its profile, and a NaN would make the comparison of two
    # runs depend on where the NaN falls: its row holds 0.0 and False, as the rows of a bar that is cut short do.
    """
    open_, high, low, close = _repaired(frame)
    raw_volume = frame["volume"].to_numpy(dtype=np.float64)
    volume = np.where(np.isfinite(raw_volume), np.abs(raw_volume), 0.0)
    raw_taker = frame["takerBuyVolume"].to_numpy(dtype=np.float64)
    taker = np.minimum(np.where(np.isfinite(raw_taker), np.abs(raw_taker), 0.0), volume)
    times = frame["openTime"].to_numpy(dtype=np.int64)
    rows = len(frame)
    minutes = pd.DataFrame(
        {
            "openTime": times,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "quoteVolume": volume * close,
            "trades": np.zeros(rows),
            "takerBuyVolume": taker,
        }
    )
    hour = times // HOUR_MS * HOUR_MS
    starts = np.flatnonzero(np.concatenate(([True], hour[1:] != hour[:-1])))
    stops = np.append(starts[1:], rows)
    bar_volume = np.array([float(np.sum(volume[s:e])) for s, e in zip(starts, stops, strict=True)])
    profiles = ab1_profile.build_profiles(
        hour[starts],
        np.array([float(high[s:e].max()) for s, e in zip(starts, stops, strict=True)]),
        np.array([float(low[s:e].min()) for s, e in zip(starts, stops, strict=True)]),
        bar_volume,
        HOUR_MS,
        minutes,
    )
    volume_out = np.zeros((rows, ab1_profile.K))
    taker_out = np.zeros((rows, ab1_profile.K))
    flag = np.zeros(rows, dtype=bool)
    per_bar = HOUR_MS // MINUTE_MS
    for j, (start, stop) in enumerate(zip(starts.tolist(), stops.tolist(), strict=True)):
        if stop - start != per_bar or not profiles.usable[j]:
            continue
        volume_out[stop - 1] = profiles.volume[j]
        taker_out[stop - 1] = profiles.taker[j]
        flag[stop - 1] = True
    columns: dict[str, np.ndarray] = {}
    for k in range(ab1_profile.K):
        columns[f"v_{k:02d}"] = volume_out[:, k]
    for k in range(ab1_profile.K):
        columns[f"b_{k:02d}"] = taker_out[:, k]
    columns["usable"] = flag
    return pd.DataFrame(columns, index=frame.index)


def _position_case_build(frame: pd.DataFrame) -> pd.DataFrame:
    """The unit `u` at every bar of coin 0, the position at the open of every bar, and every completed trade on its exit
    bar, for the entry `POSITION_ENTRY` run by the unchanged engine.

    A trade marked open at the end of the frame is not completed: the end of the frame is not an exit of the rule, so
    it is left out, and a frame cut shorter must reproduce every earlier row. Two trades that complete on one bar are
    both in its row (`exitCount` and the columns summed over its trades, weighted by their place in the bar).

    # CHOICE: the folding of the completed trades into rows is a copy of `t1_study._position_case_build`, lines 520 to
    # 558 of `sandbox/studies/t1_time_series.py` at the commit this branch started from, because that function is tied
    # to T1's entry rule and its fresh triggers. The triggers here are the one-bar events of `ab1_signals`, and `flip`
    # is False.
    """
    coins, opens = _panel_bars(frame)
    bars = coins["c0"]
    state = ab1_signals.entry_states(POSITION_ENTRY, coins, HOUR_MS)["c0"]
    unit = bars.unit
    run = t1_cells.run_cell(
        opens["c0"],
        bars.high,
        bars.low,
        bars.close,
        unit,
        state,
        state.long,
        state.short,
        t1_cells.exit_rule(POSITION_EXIT),
        POSITION_DELAY,
        CASE_COST,
        flip=False,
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


def cases_for(seed: int) -> list[CausalCase]:
    """The seven look-ahead cases on the synthetic frames of `seed`, each with its own copy of its frame: one entry case
    for the first entry of each family at lookback 20 (`ab1-entry-fp20`, `-abs20`, `-exh20` and `-rt20`), the flow case
    `ab1-flow-20`, the profile case `ab1-profile` (on 1m rows) and the unit and position case. No file is read. A
    function that draws takes its seed as an argument so that a test can give its own."""
    frame = panel_frame(seed)
    cases = [
        CausalCase(name=f"ab1-entry-{entry_id}", build=_entry_case_builder(entry_id), frame=frame.copy())
        for entry_id in ENTRY_CASE_IDS
    ]
    cases.append(CausalCase(name=f"ab1-flow-{CASE_LOOKBACK}", build=_flow_case_build, frame=frame.copy()))
    cases.append(CausalCase(name="ab1-profile", build=_profile_case_build, frame=minute_frame(seed)))
    cases.append(CausalCase(name="ab1-unit-and-position", build=_position_case_build, frame=frame.copy()))
    return cases


def causal_cases(context: Context | None = None) -> list[CausalCase]:
    """The seven cases on the registered case seed, `ab1_declaration.CASE_SEED`. No file is read."""
    return cases_for(ab1_declaration.CASE_SEED)


def case_trigger_counts(cases: Sequence[CausalCase]) -> dict[str, int]:
    """For every case, the count of True cells in the bool columns of its base output over the rows before
    `len(frame) // 2` (for the position case: the rows before it with `exitCount > 0`). The preflight prints it, so that
    a case with nothing to check on the registered case seed is seen before the run.

    # CHOICE: the `defined{i}` columns of the entry cases are left out of the count. They are True from the end of the
    # warm-up on whatever the triggers do, so counting them would show a case with no trigger as full.
    """
    counts: dict[str, int] = {}
    for case in cases:
        base = case.build(case.frame.copy())
        half = len(case.frame) // 2
        if "exitCount" in base.columns:
            counts[case.name] = int((base["exitCount"].iloc[:half] > 0).sum())
            continue
        total = 0
        for name in base.columns:
            if str(name).startswith("defined") or not pd.api.types.is_bool_dtype(base[name]):
                continue
            total += int(base[name].iloc[:half].sum())
        counts[case.name] = total
    return counts


# 6. Preflight: the inputs of a run, counted. No draw, no score, no return, position or episode.


def first_defined(prep: Prepared) -> dict[str, dict[str, int | None]]:
    """The first bar index at which each entry rule's state is defined after the unit mask, by coin and entry id (the
    eight ids of the declaration), None for a rule that is never defined. It depends on the number of bars each formula
    reads and on a finite `u`, and on no trigger."""
    found: dict[str, dict[str, int | None]] = {symbol: {} for symbol in prep.symbols}
    for entry_id, _family in ab1_declaration.ENTRIES:
        for symbol, state in prep.states(entry_id).items():
            found[symbol][entry_id] = state.first_defined
    return found


def preflight_lines(market: Mapping[str, Coin], digest: str, matches: bool) -> list[str]:
    """The lines of the preflight for a loaded market, in this order: the declaration hash and the four counts of the
    grid, the 1m rows of every coin, then for every coin and timeframe the bar line, the flow-usable counts and the end
    of the warm-up of each entry, then the funding line of every coin, the pooled counts of events and triggers per
    timeframe and lookback, and the trigger count of every look-ahead case. No figure of a line, no price, no return.

    # CHOICE: the funding lines follow the lines of all coins and timeframes (the study brief's list gives them as a
    # step of their own), where T1's preflight puts each coin's funding line after that coin's bar lines.
    # CHOICE: the bar line and the funding line are copies of T1's, which builds them inline in its `preflight_lines`.
    """
    lines = [
        f"declaration hash {digest}",
        f"config declarationHash {'matches' if matches else 'DIFFERS'}",
        f"cells {ab1_declaration.N_CELLS}",
        f"trial_lines {ab1_declaration.N_TRIAL_LINES}",
        f"controls {ab1_declaration.N_CONTROLS}",
        f"charged {ab1_declaration.N_CHARGED}",
        f"coins {len(market)}",
    ]
    for symbol, coin in market.items():
        first = _iso(coin.minute_first) if coin.minute_first is not None else "n/a"
        last = _iso(coin.minute_last) if coin.minute_last is not None else "n/a"
        lines.append(f"{symbol} um-1m rows {coin.minute_rows} first_open {first} last_open {last}")
    costs = {symbol: cost_of(symbol) for symbol in market}
    preps = {
        timeframe: prepare(
            bars_of(market, timeframe),
            timeframe,
            costs,
            None,
            profiles_by_symbol=profiles_of_market(market, timeframe),
        )
        for timeframe in t1_bars.TIMEFRAMES
    }
    defined = {timeframe: first_defined(prep) for timeframe, prep in preps.items()}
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
            profile = coin.profiles[timeframe]
            reasons = " ".join(
                f"{name} {int((profile.reason == index).sum())}" for index, name in enumerate(ab1_profile.REASONS)
            )
            lines.append(
                f"{symbol} {timeframe} flow_usable {int(profile.usable.sum())} of {len(profile.usable)} {reasons}"
            )
            names = " ".join(
                f"{entry}={'none' if at is None else at}" for entry, at in defined[timeframe][symbol].items()
            )
            lines.append(f"{symbol} {timeframe} first_defined_bar {names}")
    for symbol, coin in market.items():
        lines.append(
            f"{symbol} funding_rows {len(coin.funding)} off_grid_4h {t1_bars.off_grid_settlements(coin.funding)}"
        )
    for timeframe in t1_bars.TIMEFRAMES:
        prep = preps[timeframe]
        for n in ab1_signals.LOOKBACKS:
            c = ab1_stage0.pooled_event_counts(prep.signal_bars(), prep.step, n)
            lines.append(
                f"{timeframe} n{n} events {c['events']} up {c['up']} down {c['down']} flow_usable {c['flowUsable']} "
                f"abs_defined {c['abs']['defined']} abs_under_m {c['abs']['underM']} "
                f"exh_defined {c['exh']['defined']} exh_under_m {c['exh']['underM']} "
                f"triggers fp={c['triggers']['fp']} abs={c['triggers']['abs']} exh={c['triggers']['exh']} "
                f"rt={c['triggers']['rt']}"
            )
    cases = causal_cases()
    triggers = case_trigger_counts(cases)
    for case in cases:
        lines.append(f"causal_case {case.name} rows {len(case.frame)} first_half_true {triggers[case.name]}")
    return lines


def run_preflight(config_path: str, write: Callable[[str], None]) -> int:
    """Counts of the declaration and of the loaded bars, minutes and profiles, and the declaration hash for the config.
    No figure of a line.

    Prints the lines of `preflight_lines`, every one through `guarded_writer` (which refuses a date from 2025-01-01 on).
    Returns 1 (after printing everything) when the hash of the config differs from the rebuilt one.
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


# 7. The nulls: surrogate draws. Every line of the timeframe is scored again on every surrogate: the signals, the flow
# measures and the reference ranks are recomputed from the surrogate's own bars and the profiles they carry. Nothing of
# the real pass is reused in a draw.

# The number of draws of each null for every trial line (study brief, "Figures and nulls"). The registered run never
# changes them: no config key reaches them, and a test replaces them to run a few draws on a tiny panel.
DRAWS = 200
SIGN_DRAWS = 200
# What one row of a view holds: text, whole numbers, floats, or None for a value that does not exist.
ViewRow = tuple[str | int | float | None, ...]
_WORKER_STATE: dict[str, Any] = {}


def carry_profiles(profiles: ab1_profile.Profiles, source: BarSource) -> ab1_profile.Profiles:
    """The profiles of a surrogate series: each surrogate bar takes the profile of the real bar it was rebuilt from.

    `source.index` names, for every surrogate bar, the row of the real bars it comes from, and `source.flipped` is True
    where the sign surrogate mirrored the bar. `volume`, `taker`, `usable` and `reason` are taken at `source.index`, as
    new arrays, and the inputs are not changed. On a flipped bar `volume` and `taker` are the mirror of that real row
    (`ab1_profile.mirror`), and a NaN row stays a NaN row. `usable` and `reason` are carried as they are: mirroring a
    bar does not change whether its minutes were sound. A ValueError, quoting no value, when `source.index` and
    `source.flipped` do not have one length or an index lies outside the rows of the profile.

    # CHOICE: `source.index` must hold integers and `source.flipped` booleans, else a ValueError: a mask of another type
    # would be read as a list of row numbers.
    """
    index = np.asarray(source.index)
    flipped = np.asarray(source.flipped)
    if index.ndim != 1 or flipped.shape != index.shape:
        raise ValueError("source.index and source.flipped must be 1-D arrays of one length")
    if index.dtype.kind not in "iu" or flipped.dtype != np.bool_:
        raise ValueError("source.index must hold integers and source.flipped booleans")
    rows = len(profiles.usable)
    if index.size and (int(index.min()) < 0 or int(index.max()) >= rows):
        raise ValueError("source.index holds a row outside the profile")
    volume = profiles.volume[index]
    taker = profiles.taker[index]
    if flipped.any():
        volume[flipped], taker[flipped] = ab1_profile.mirror(volume[flipped], taker[flipped])
    return ab1_profile.Profiles(
        volume=volume, taker=taker, usable=profiles.usable[index], reason=profiles.reason[index]
    )


@dataclass(frozen=True)
class DrawInput:
    """One timeframe's inputs to a draw: the treated bars of the ten coins, the profile of every bar, their cost per
    side and the trial lines."""

    bars: dict[str, pd.DataFrame]
    profiles: dict[str, ab1_profile.Profiles]
    costs: dict[str, float]
    lines: tuple[ab1_declaration.Cell, ...]


def surrogate_frames(
    bars: Mapping[str, pd.DataFrame],
    profiles: Mapping[str, ab1_profile.Profiles],
    task: DrawTask,
    seed: int,
    sign_seed: int,
) -> tuple[dict[str, pd.DataFrame], dict[str, ab1_profile.Profiles], dict[str, float]]:
    """The surrogate bars of one draw, the profile carried by each surrogate bar, and the share of blocks each coin
    skipped (block shuffle only, empty for a sign draw).

    The block shuffle is `joint_surrogates` with `BLOCK_BARS` of the timeframe and the sign flip is
    `joint_sign_surrogates`, both with the default `from_idx` (1) and with `with_source` on, so that the bars are T1's
    bars for the same stream. The block shuffle draws on the stream `draw_stream(seed, ...)` and the sign flip on
    `draw_stream(sign_seed, ...)`. The frames and the profiles are returned in the order of `bars`, where the surrogate
    functions return the coins sorted by name.
    """
    step = INTERVAL_MS[task.timeframe]
    if task.null == NULL_NAME:
        rng = np.random.default_rng(draw_stream(seed, task.timeframe, task.draw))
        frames, usage, sources = joint_surrogates(dict(bars), step, BLOCK_BARS[task.timeframe], rng, with_source=True)
        skipped = {symbol: 1.0 - used.blocks_used / used.blocks_total for symbol, used in usage.items()}
    elif task.null == SIGN_NULL_NAME:
        rng = np.random.default_rng(draw_stream(sign_seed, task.timeframe, task.draw))
        frames, sources = joint_sign_surrogates(dict(bars), step, rng, with_source=True)
        skipped = {}
    else:
        raise ValueError(f"unknown null {task.null!r}, AB1 runs {[NULL_NAME, SIGN_NULL_NAME]}")
    order = list(bars)
    carried = {symbol: carry_profiles(profiles[symbol], sources[symbol]) for symbol in order}
    return {symbol: frames[symbol] for symbol in order}, carried, skipped


def surrogate_draw(inputs: Mapping[str, DrawInput], seed: int, sign_seed: int, task: DrawTask) -> DrawResult:
    """One draw: the surrogate bars with their carried profiles, then the real pass `score_real` on them for every line
    of the timeframe.

    The figure of a line is the tested figure of the real pass (the mean net log return per bar, no funding). A line
    that makes no trade on a draw has a figure of 0.0, as on the real bars, so no draw is left out of a p, and a figure
    that is not finite is an error and not a missing value. The coins reach the scoring in the order of the real pass,
    so that the pooling adds in the same order, bit for bit.

    # CHOICE: T1's treatment, which is M1's: every line has a figure on every draw (a flat bar counts as zero), so
    # nothing is left out of the p, and the runner's validation, which refuses a non-finite draw, is never reached by a
    # missing one.
    """
    segment = inputs[task.timeframe]
    frames, carried, skipped = surrogate_frames(segment.bars, segment.profiles, task, seed, sign_seed)
    scored = score_real(
        frames,
        task.timeframe,
        segment.costs,
        None,
        profiles_by_symbol=carried,
        lines=segment.lines,
        baseline=False,
    )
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
        for timeframe in ab1_declaration.TIMEFRAMES
        for null, count in ((NULL_NAME, DRAWS), (SIGN_NULL_NAME, SIGN_DRAWS))
        for draw in range(count)
    ]


def run_draws(
    inputs: Mapping[str, DrawInput], seed: int, sign_seed: int, workers: int
) -> dict[tuple[str, str], list[DrawResult]]:
    """Every draw of both nulls on every timeframe, split by draw number over `workers` processes.

    A draw depends on its seed stream, the bars and their profiles only, so the number of workers changes no figure.
    The result is keyed by (timeframe, null) and holds the draws in draw order.
    """
    tasks = draw_tasks()
    if workers == 1:
        results = [surrogate_draw(inputs, seed, sign_seed, task) for task in tasks]
    else:
        # Spawn, not fork: this process may already hold numeric library threads. Each worker receives the bars and the
        # profiles once, when it starts, and reads no file.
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
    profiles_by_timeframe: Mapping[str, Mapping[str, ab1_profile.Profiles]],
    costs_by_symbol: Mapping[str, float],
    lines: Sequence[ab1_declaration.Cell],
) -> dict[str, DrawInput]:
    """The draw inputs of the three timeframes: their bars, their profiles, the cost of a side and the trial lines of
    each."""
    return {
        timeframe: DrawInput(
            bars=dict(frames_by_timeframe[timeframe]),
            profiles=dict(profiles_by_timeframe[timeframe]),
            costs=dict(costs_by_symbol),
            lines=tuple(line for line in lines if line.timeframe == timeframe),
        )
        for timeframe in ab1_declaration.TIMEFRAMES
    }


# 8. The artifacts: `trades.parquet` and `daily.parquet`, and the check that rebuilds one from the other. The schemas,
# the tables and the rebuild are T1's own objects (imported). The four functions below that call `traits_of` or each
# other are T1's text, character for character, so that inside this module the same text resolves `traits_of`,
# `check_line` and `check_files` to AB1's own. A test compares their source with T1's.


def traits_of(record_id: str) -> LineTraits:
    """The traits of a trial line's id (`ab1-<entry>-<exit>-<tf>-f-d<delay>`) or a baseline's (`ab1-baseline-<tf>`).
    Any other id, a T1 id included, is refused with a ValueError."""
    for timeframe in ab1_declaration.TIMEFRAMES:
        if record_id == ab1_declaration.BASELINE_ID_FORM.format(tf=timeframe):
            return LineTraits(timeframe, 0, True)
    cell = ab1_declaration.parse_cell_id(record_id)
    return LineTraits(cell.timeframe, cell.delay, False)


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


# 9. The scored lines of a timeframe, and the two views of the flow entries. The views read the real pass only, none of
# them decides anything and none is a cell.


def score_timeframe(
    basis: Basis,
    profiles: Mapping[str, ab1_profile.Profiles],
    timeframe: str,
    lines: Sequence[ab1_declaration.Cell],
    *,
    check: bool = True,
) -> tuple[list[Scored], Prepared, dict[str, LineResult]]:
    """The real pass of the trial `lines` of one timeframe and its baseline, each as a `Scored`: the trial lines first
    in the order given, then the baseline. `profiles` are the timeframe's profiles by coin.

    The prepared bars and the line results are returned as well, because the views read them.
    """
    prep = prepare(basis.frames[timeframe], timeframe, basis.costs, basis.funding, profiles_by_symbol=profiles)
    results = score_prepared(prep, lines=lines)
    return scored_from_results(basis, timeframe, results, check=check), prep, results


def trade_net(trades: pd.DataFrame, cost_of_side: float) -> np.ndarray:
    """The net log return of every trade of one coin: `sign * ln(exitPrice / entryPrice)` less the cost of a side once
    for the entry and once more for the exit, unless the trade is marked open at the end (`exitKind` `end`), which pays
    its entry only. The arithmetic of the engine's own extras (`t1_study._extras`)."""
    sign = trades["sign"].to_numpy(dtype=np.float64)
    entry_price = trades["entryPrice"].to_numpy(dtype=np.float64)
    exit_price = trades["exitPrice"].to_numpy(dtype=np.float64)
    ended = trades["exitKind"].to_numpy(dtype=object) == t1_cells.KIND_END
    fills = 2.0 - ended.astype(np.float64)
    return sign * np.log(exit_price / entry_price) - fills * cost_of_side


def _trade_count(result: LineResult) -> int:
    return sum(len(frame) for frame in result.trades.values())


def event_view(prep: Prepared) -> list[ViewRow]:
    """The events and the flow coverage of one timeframe on the real bars, one row per lookback of
    `ab1_signals.LOOKBACKS`. Plain rows, a value that does not exist is None.

    A row holds the timeframe, n, the events (up plus down, pooled over the coins), the events on a flow-usable bar and
    their share, the text `under 90%` when the share is below the floor of Stage 0 and an empty text otherwise, then for
    each of `fp`, `abs` and `exh` the number of bars with a long or a short trigger (pooled) and the mean poke share
    `g` over those trigger bars that have a finite `g` (None when none has), then the number of `rt` trigger bars. The
    share is None when there is no event. Everything is read from `prep.events(n)`, `prep.states(...)` and the profile
    flags.
    """
    if prep.profiles is None:
        raise ValueError("the events view needs the profiles, and this Prepared was given none")
    bars = prep.signal_bars()
    rows: list[ViewRow] = []
    for n in ab1_signals.LOOKBACKS:
        found = prep.events(n)
        events = sum(int(ev.up.sum()) + int(ev.down.sum()) for ev in found.values())
        usable = sum(int(((ev.up | ev.down) & bars[symbol].usable).sum()) for symbol, ev in found.items())
        share = usable / events if events else None
        under = share is not None and usable * 100 < ab1_stage0.FLOOR_FLAG_PERCENT * events
        row: list[str | int | float | None] = [
            prep.timeframe,
            n,
            events,
            usable,
            share,
            f"under {ab1_stage0.FLOOR_FLAG_PERCENT}%" if under else "",
        ]
        for kind in ("fp", "abs", "exh"):
            count = 0
            pokes: list[np.ndarray] = []
            for symbol, state in prep.states(f"{kind}{n}").items():
                hit = state.long | state.short
                count += int(hit.sum())
                poke = found[symbol].g[hit]
                pokes.append(poke[np.isfinite(poke)])
            joined = np.concatenate(pokes)
            row.extend((count, float(joined.mean()) if joined.size else None))
        row.append(sum(int((state.long | state.short).sum()) for state in prep.states(f"rt{n}").values()))
        rows.append(tuple(row))
    return rows


def _result_of(results: Mapping[str, LineResult], kind: str, n: int, exit_id: str, timeframe: str) -> LineResult:
    """The real-pass result of the line of entry `<kind><n>` at one exit, delay 0, on one timeframe."""
    cell = ab1_declaration.Cell(f"{kind}{n}", exit_id, timeframe, "f", 0)
    record_id = ab1_declaration.cell_id(cell)
    if record_id not in results:
        raise ValueError(f"the flow view needs the line {record_id}, and the results hold none")
    return results[record_id]


def _subset_of_failed_pushes(prep: Prepared, failed_push: LineResult, n: int, measure: str) -> tuple[int, float]:
    """The trades of the `fp` line whose signal bar has at least `ab1_signals.M_REFERENCE` reference values for
    `measure` ("abs" reads r, "exh" reads s): their count, and the sum of their net log returns over the bars of the
    `fp` line. The signal bar of a trade is its `signalIdx`, a bar index of its coin."""
    flags = prep.flow(n, measure)
    count = 0
    nets: list[float] = []
    for symbol in prep.symbols:
        trades = failed_push.trades[symbol]
        if len(trades) == 0:
            continue
        signal_bar = trades["signalIdx"].to_numpy(dtype=np.int64)
        keep = flags[symbol].n_ref[signal_bar] >= ab1_signals.M_REFERENCE
        count += int(keep.sum())
        nets.extend(trade_net(trades, prep.costs[symbol])[keep].tolist())
    return count, math.fsum(nets) / failed_push.bars


def flow_view(prep: Prepared, results: Mapping[str, LineResult]) -> list[ViewRow]:
    """The flow entries against the price-only failed push on one timeframe, one row per lookback n of
    `ab1_signals.LOOKBACKS` and exit of `ab1_declaration.EXITS`, delay 0 only. Plain rows.

    With F, A and E the results of `fp<n>`, `abs<n>` and `exh<n>` at that exit, a row holds the timeframe, n, the exit,
    the tested figure and the trade count (the rows of the line's trades, pooled over the coins) of F, A and E, `A - F`
    and `E - F` in the figure and in the count, then for each measure (`abs` reads r, `exh` reads s) the SUBSET of F's
    own trades whose signal bar has at least `ab1_signals.M_REFERENCE` reference values for it: its count, its figure
    (the sum over the subset of the net log return of each trade, divided by the bars of F), and A less the subset
    (E less the subset for `exh`) in the figure and in the count. The subset is a view of F's own trades and not a
    cell.
    """
    rows: list[ViewRow] = []
    for n in ab1_signals.LOOKBACKS:
        for exit_id in ab1_declaration.EXITS:
            f = _result_of(results, "fp", n, exit_id, prep.timeframe)
            a = _result_of(results, "abs", n, exit_id, prep.timeframe)
            e = _result_of(results, "exh", n, exit_id, prep.timeframe)
            f_count, a_count, e_count = _trade_count(f), _trade_count(a), _trade_count(e)
            a_sub_count, a_sub_figure = _subset_of_failed_pushes(prep, f, n, "abs")
            e_sub_count, e_sub_figure = _subset_of_failed_pushes(prep, f, n, "exh")
            rows.append(
                (
                    prep.timeframe,
                    n,
                    exit_id,
                    f.figure,
                    f_count,
                    a.figure,
                    a_count,
                    e.figure,
                    e_count,
                    a.figure - f.figure,
                    a_count - f_count,
                    e.figure - f.figure,
                    e_count - f_count,
                    a_sub_count,
                    a_sub_figure,
                    a.figure - a_sub_figure,
                    a_count - a_sub_count,
                    e_sub_count,
                    e_sub_figure,
                    e.figure - e_sub_figure,
                    e_count - e_sub_count,
                )
            )
    return rows


# 10. The report and the run. Every table lists the lines in the order of the declaration. Nothing here ranks lines, and
# no view decides anything.

_EVENT_VIEW_HEADERS = (
    "timeframe",
    "n",
    "events",
    "flowUsableEvents",
    "flowUsableShare",
    "flag",
    "fpTriggerBars",
    "fpMeanPoke",
    "absTriggerBars",
    "absMeanPoke",
    "exhTriggerBars",
    "exhMeanPoke",
    "rtTriggerBars",
)
_FLOW_VIEW_HEADERS = (
    "timeframe",
    "n",
    "exit",
    "fpFigure",
    "fpTrades",
    "absFigure",
    "absTrades",
    "exhFigure",
    "exhTrades",
    "absLessFpFigure",
    "absLessFpTrades",
    "exhLessFpFigure",
    "exhLessFpTrades",
    "absSubsetTrades",
    "absSubsetFigure",
    "absLessSubsetFigure",
    "absLessSubsetTrades",
    "exhSubsetTrades",
    "exhSubsetFigure",
    "exhLessSubsetFigure",
    "exhLessSubsetTrades",
)


def _declaration_section(declaration: ab1_declaration.Declaration, digest: str) -> str:
    fingerprints = ", ".join(f"{name} {sha}" for name, sha in sorted(declaration.fingerprints.items()))
    codes = ", ".join(f"{timeframe} {code}" for timeframe, code in TIMEFRAME_CODES.items())
    counts = declaration.counts
    return (
        "## Declaration\n\n"
        f"Declaration hash {digest}. Code digest {declaration.code_digest}. Fingerprints: {fingerprints}.\n\n"
        f"Counts: {counts['cells']} cells, {counts['trialLines']} trial lines (every cell at delay 0 and at delay 1), "
        f"{counts['controls']} controls, {counts['charged']} charged.\n\n"
        f"Seeds: module {declaration.module_seed} (the block shuffle), sign {declaration.sign_seed} (the sign flip), "
        f"calibration {declaration.calibration_seed} (not used by the study), case {declaration.case_seed} (the "
        f"synthetic frames of the look-ahead cases), study timing {declaration.study_timing_seed} (the timing run), "
        f"calibration timing {declaration.calibration_timing_seed} (the calibration's timing run), calibration smoke "
        f"{declaration.calibration_smoke_seed} (the calibration's smoke run). Draws: {DRAWS} of the block shuffle "
        f"(`p`, the tested null) and {SIGN_DRAWS} of the sign flip (`pSign`, not tested) for every trial line, on "
        "every timeframe, the signals and the exit logic re-run on every surrogate, each surrogate bar with the "
        "profile of the real bar it was rebuilt from (mirrored on a flipped bar). The seed streams are "
        f"`[seed, 0, timeframe code, draw]` with the timeframe codes {codes}.\n\n"
        "Stage 0 removed no entry, so the grid is the whole grid of the final brief. The hash of the brief "
        f"({ab1_declaration.BRIEF_SHA256}), of the Stage 0 record ({ab1_declaration.STAGE0_SHA256}) and of its verdict "
        f"({ab1_declaration.STAGE0_VERDICT_SHA256}) are in the declaration."
    )


def _notes_section() -> str:
    return (
        "## Notes\n\n"
        "- Every figure here is on history before 2025-01-01 and none is a sealed read. A cell is a nomination at "
        "most, and only the scan of the confirmation rule can name one.\n"
        "- The lines are listed in the order of the declaration in every table. No table is ordered by a figure.\n"
        "- The surrogates rebuild open, high and low from their ratios to the close, so a stop fires on a rebuilt "
        "bar's own high and low. The block shuffle keeps the drift and the volatility inside a block, the sign flip "
        "keeps every absolute size and removes the direction.\n"
        "- The profile travels with its bar through a surrogate and is mirrored on a bar that the sign flip flips.\n"
        "- The retest entry is a market order at the next open after the bounce close, so it measures selection and "
        "not a better price.\n"
        '- "Absorption" here is aggressive volume that did not move price, from 1m bars, not an order book.\n'
        "- A low beyond share is partly a small poke, and the poke share is printed.\n"
        "- Nothing here is a claim."
    )


def _header(declaration: ab1_declaration.Declaration, digest: str) -> list[str]:
    fingerprints = ", ".join(f"{name} {sha}" for name, sha in sorted(declaration.fingerprints.items()))
    return [
        *HEADER_LINES,
        f"Cost model: {cost_text()}",
        f"Data fingerprints: {fingerprints}. Declaration {digest}.",
        f"Two nulls, {DRAWS} and {SIGN_DRAWS} draws for every trial line: {NULL_NAME} is the tested null (`p`), "
        f"{SIGN_NULL_NAME} is the second null (`pSign`, not tested).",
    ]


def _event_view_section(rows: Sequence[ViewRow]) -> str:
    return (
        "## Events and flow coverage\n\n"
        "Per timeframe and lookback n, the failed pushes of the ten coins pooled, how many of them sit on a "
        "flow-usable bar and that share (flagged `under 90%` where it is below 90 percent), then for each entry "
        "family the bars "
        "with a long or a short trigger and the mean poke share `g` over the trigger bars that have one, n/a where "
        "there is none. It is a view of the real bars and not a cell, and no view here decides anything.\n\n"
        + _md_table(_EVENT_VIEW_HEADERS, rows)
    )


def _flow_view_section(rows: Sequence[ViewRow]) -> str:
    return (
        "## Flow entries against the price-only failed push\n\n"
        "Per timeframe, lookback n and exit at delay 0, the tested figure and the trade count of the `fp` line, of the "
        "`abs` line and of the `exh` line, their differences from the `fp` line, and for each flow measure the subset "
        "of the `fp` line's own trades whose signal bar has at least "
        f"{ab1_signals.M_REFERENCE} reference values for it: the subset's count, its figure (its net log returns "
        "summed over the bars of the `fp` line) and the line less the subset. The subset is a view of `fp`'s own "
        "trades and not a cell, and no view here decides anything.\n\n" + _md_table(_FLOW_VIEW_HEADERS, rows)
    )


# 11. Run


def run(context: Context, planned: list[Planned]) -> StudyOutput:
    """Score every line, draw the nulls, map the results, build the report, then write the artifacts and check them.

    All of the real-data work happens before the first file is written: the load, the real pass of every line with
    its tables and their consistency check, the two views, the draws of both nulls, the results, their validation
    against the plan and every section of the report that does not describe the artifacts. The artifacts are the last
    step that can fail: they are written under a partial name, read back, rebuilt and checked, and only then renamed. A
    failure, a SIGTERM included (`docker stop -t 300`), leaves no artifact. There is no shard, no done marker and no
    resume: a crash reruns the whole study.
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
    expected = [ab1_declaration.cell_id(line) for line in trial] + list(ab1_declaration.control_ids())
    if [item.record_id for item in planned] != expected:
        raise ValueError("the planned records are not the lines of the declaration")
    market = _MARKET.pop(_market_key(context), None) or load_market(context.paths)
    basis = Basis(
        frames={timeframe: bars_of(market, timeframe) for timeframe in t1_bars.TIMEFRAMES},
        funding={symbol: coin.funding for symbol, coin in market.items()},
        costs={symbol: cost_of(symbol) for symbol in market},
    )
    profiles = {timeframe: profiles_of_market(market, timeframe) for timeframe in t1_bars.TIMEFRAMES}

    # The real pass first, with the tables and their check, so that a line that its own trades do not reproduce does
    # not cost the draws. The two views are read from each timeframe's prepared bars and results at once, and those are
    # let go before the next timeframe.
    #
    # CHOICE: the views are computed right after the real pass of their timeframe and the `Prepared` and the line
    # results are released, so that one timeframe's trades and profile flags are not held through the draws.
    scored: dict[str, Scored] = {}
    event_rows: list[ViewRow] = []
    flow_rows: list[ViewRow] = []
    for timeframe in t1_bars.TIMEFRAMES:
        lines = [line for line in trial if line.timeframe == timeframe]
        found, prep, results = score_timeframe(basis, profiles[timeframe], timeframe, lines)
        for line in found:
            scored[line.record_id] = line
        event_rows.extend(event_view(prep))
        flow_rows.extend(flow_view(prep, results))
        del prep, results
    outcomes = run_draws(
        draw_inputs(basis.frames, profiles, basis.costs, trial), settings.module_seed, settings.sign_seed, workers
    )
    usage = skipped_shares(outcomes)

    cost = cost_text(list(basis.costs))
    results_out: list[Result] = []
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
        results_out.append(result)
        rows.append(Row(line, p, p_sign))
    runner.validate_results(planned, results_out)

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
        _event_view_section(event_rows),
        _flow_view_section(flow_rows),
        _notes_section(),
    ]
    report = write_artifacts([scored[item.record_id] for item in planned], basis, context.run_dir)
    sections.append(_artifact_section(report))
    return StudyOutput(
        results=results_out, sections=sections, artifacts=list(report.names), header=_header(declaration, digest)
    )


# 12. Timing and size


def timing_market(
    n_days: int, seed: int
) -> tuple[dict[str, dict[str, pd.DataFrame]], dict[str, dict[str, ab1_profile.Profiles]], dict[str, pd.DataFrame]]:
    """A synthetic market of the ten signal coins in the shape of the real panel, for timing only: the treated bars of
    the three timeframes, the profile of every bar, and the funding rows. Nothing here is a market and no real value is
    read. Returns the frames by timeframe, the profiles by timeframe and the funding by coin.

    The 1h panel is `t1_synth.make_panel` on `t1_synth.panel_rng(seed, 0, 0)` (kind 0, setting 1), its symbols renamed
    to `SIGNAL_COINS` in order if they differ. The profiles are `ab1_synth.draw_profiles_1h` ("plain" law) on
    `ab1_synth.profile_rng(seed, 0, 0)`, and the 4h and 1d panels are `t1_synth.panels_for` of the panel that call
    returns. The 4h and 1d profiles are `ab1_synth.coarse_profiles`, and the not-usable flags of each timeframe are
    `ab1_synth.draw_flags` on `ab1_synth.flag_rng(seed, 0, 0, TIMEFRAME_CODES[tf])`. Funding is three settlements a day
    at 8-hour steps from the panel's first bar, with rates `normal(0.00005, 0.0002)` on
    `default_rng([seed, 3, i])` for coin number i. A ValueError when a bar of the panel would open at or after
    `EXPLORE_END`.
    """
    if n_days < 1:
        raise ValueError("n_days must be at least 1")
    last_open = t1_synth.PANEL_START_MS + (n_days * t1_synth.BARS_PER_DAY - 1) * HOUR_MS
    if last_open >= EXPLORE_END_MS:
        raise ValueError(f"the panel would hold a bar that opens at or after {EXPLORE_END}")
    panel = t1_synth.make_panel(t1_synth.panel_rng(seed, 0, 0), 0, 1, days=n_days, coins=len(SIGNAL_COINS))
    if list(panel) != list(SIGNAL_COINS):
        panel = dict(zip(SIGNAL_COINS, panel.values(), strict=True))
    panel, buckets = ab1_synth.draw_profiles_1h(ab1_synth.profile_rng(seed, 0, 0), panel, "plain")
    panels = t1_synth.panels_for(panel)
    frames = {timeframe: dict(panels[timeframe]) for timeframe in t1_bars.TIMEFRAMES}
    profiles: dict[str, dict[str, ab1_profile.Profiles]] = {}
    for timeframe in t1_bars.TIMEFRAMES:
        symbols = list(frames[timeframe])
        n_bars = len(frames[timeframe][symbols[0]])
        flags = ab1_synth.draw_flags(ab1_synth.flag_rng(seed, 0, 0, TIMEFRAME_CODES[timeframe]), n_bars, len(symbols))
        by_coin: dict[str, ab1_profile.Profiles] = {}
        for j, symbol in enumerate(symbols):
            volume, taker = buckets[symbol]
            if timeframe != "1h":
                volume, taker = ab1_synth.coarse_profiles(
                    panel[symbol], volume, taker, frames[timeframe][symbol], INTERVAL_MS[timeframe]
                )
            by_coin[symbol] = ab1_synth.as_profiles(volume, taker, flags[:, j])
        profiles[timeframe] = by_coin
    settlements = 3 * n_days
    times = t1_synth.PANEL_START_MS + np.arange(settlements, dtype=np.int64) * 8 * HOUR_MS
    funding: dict[str, pd.DataFrame] = {}
    for i, symbol in enumerate(SIGNAL_COINS):
        rng = np.random.default_rng([seed, 3, i])
        funding[symbol] = pd.DataFrame(
            {
                "time": times,
                "rate": rng.normal(0.00005, 0.0002, settlements),
                "intervalHours": np.full(settlements, 8.0),
            }
        )[list(t1_bars.FUNDING_COLUMNS)]
    return frames, profiles, funding


def run_timing(
    out: Path, n_days: int, write: Callable[[str], None], *, seed: int = ab1_declaration.STUDY_TIMING_SEED
) -> int:
    """Time one pass of every line and one draw of each null on a synthetic panel, and project the whole run.

    One worker, whatever `AB1_WORKERS` says. No real data is read and no figure of a line is printed: only seconds,
    counts of lines, bytes and projections. The artifacts are written under `out`, read back and checked, measured and
    deleted. Both nulls draw on `seed`, which by default is the study timing seed of the declaration, none of the seeds
    of the registered run. The next number is never used: it is the calibration's timing seed. Everything is scaled
    to the real panel by the ratio of its bars to the panel's, per timeframe. Returns 1 when the projection exceeds
    `HOURS_LIMIT` hours on `TIMING_WORKERS` workers or the artifacts exceed `SIZE_LIMIT_BYTES`: the study does not
    decide what happens then, the research lead does.

    # CHOICE: `seed` is an argument so that a test can pass its own. The registered call (`main`) passes none.
    """
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("--out must be an empty folder or one that does not exist")
    if n_days < TIMING_MIN_DAYS:
        raise ValueError(f"--days must be at least {TIMING_MIN_DAYS}")
    if t1_synth.PANEL_START_MS + n_days * DAY_MS > EXPLORE_END_MS:
        most = (EXPLORE_END_MS - t1_synth.PANEL_START_MS) // DAY_MS
        raise ValueError(f"--days must be at most {most}: the panel ends before {EXPLORE_END}")
    frames, profiles, funding = timing_market(n_days, seed)
    basis = Basis(frames=frames, funding=funding, costs={symbol: cost_of(symbol) for symbol in SIGNAL_COINS})
    trial = TRIAL_LINES
    inputs = draw_inputs(frames, profiles, basis.costs, trial)
    panel_bars = {
        timeframe: sum(len(frame) for frame in frames[timeframe].values()) for timeframe in t1_bars.TIMEFRAMES
    }
    factor = {timeframe: REAL_BARS[timeframe] / panel_bars[timeframe] for timeframe in t1_bars.TIMEFRAMES}
    write(
        f"timing panel: {len(SIGNAL_COINS)} synthetic coins, {n_days} days, bars {panel_bars} "
        f"(the real panel: {REAL_BARS}), 1 worker. Draws use the seed {seed}, none of the "
        f"registered seeds {ab1_declaration.MODULE_SEED}, {ab1_declaration.SIGN_SEED}, "
        f"{ab1_declaration.CALIBRATION_SEED}, {ab1_declaration.CASE_SEED}."
    )
    held = {
        timeframe: sum(int(p.volume.nbytes + p.taker.nbytes) for p in profiles[timeframe].values())
        for timeframe in t1_bars.TIMEFRAMES
    }
    write(
        "profile arrays held per timeframe (volume and taker, each worker holds a copy): "
        + ", ".join(
            f"{timeframe} {held[timeframe] / 1e6:.0f} MB on this panel, "
            f"{held[timeframe] * factor[timeframe] / 1e6:.0f} MB on the real panel"
            for timeframe in t1_bars.TIMEFRAMES
        )
    )

    pass_seconds: dict[str, float] = {}
    lines_of: dict[str, int] = {}
    scored: list[Scored] = []
    build_seconds = 0.0
    for timeframe in t1_bars.TIMEFRAMES:
        lines = [line for line in trial if line.timeframe == timeframe]
        started = time.perf_counter()
        prep = prepare(frames[timeframe], timeframe, basis.costs, funding, profiles_by_symbol=profiles[timeframe])
        results = score_prepared(prep, lines=lines)
        pass_seconds[timeframe] = time.perf_counter() - started
        lines_of[timeframe] = len(results)
        started = time.perf_counter()
        scored.extend(scored_from_results(basis, timeframe, results))
        event_view(prep)
        flow_view(prep, results)
        build_seconds += time.perf_counter() - started
        del prep, results
        write(
            f"real pass {timeframe}: {pass_seconds[timeframe]:.1f} s for {lines_of[timeframe]} lines "
            f"({pass_seconds[timeframe] / lines_of[timeframe]:.3f} s a line pass)"
        )
    write(f"tables, their check and the two views, serial: {build_seconds:.1f} s")

    draw_seconds: dict[tuple[str, str], float] = {}
    for timeframe in t1_bars.TIMEFRAMES:
        for null in (NULL_NAME, SIGN_NULL_NAME):
            started = time.perf_counter()
            surrogate_draw(inputs, seed, seed, DrawTask(timeframe, null, 0))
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
    write(f"artifact size projection ({TRADES_FILE} and {DAILY_FILE}, {len(scored)} records):")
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


# 13. Command line


class _OneLineParser(argparse.ArgumentParser):
    """An argument parser whose error is a ValueError, so that `main` prints one line and exits 2 for any bad argument,
    where argparse prints its usage text.

    # CHOICE: the brief says that `main` refuses anything but `--preflight --config` with exit 2 and one line.
    """

    def error(self, message: str) -> NoReturn:
        raise ValueError(message)


def build_parser() -> argparse.ArgumentParser:
    parser = _OneLineParser(prog="python -m sandbox.studies.ab1_absorption_retest")
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--timing", action="store_true")
    parser.add_argument("--config")
    parser.add_argument("--out")
    parser.add_argument("--days", type=int, default=REAL_DAYS)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """`--preflight --config FILE` and `--timing --out DIR [--days N]`. Neither runs the registered study or writes a
    log, and the timing reads no real data.

    Exit 2 for any other call, a bad argument or config or a refused pull (one line on stderr), 1 when the config's
    declaration hash differs from the rebuilt one (the preflight prints everything first) or when the timing projects
    more than 12 hours on six cores or more than 20 GB of artifacts (it prints everything first and says that nothing
    starts until the research lead decides).

    # CHOICE: a pull that lists a period at or after the end of the sandbox's history (`ab1_stage0.RefusedInput`) is a
    # bad input like the others: exit 2 and one line.
    # CHOICE: exactly one of `--preflight` and `--timing` is the command, `--config` belongs to the preflight and
    # `--out` and `--days` to the timing, and a call that mixes them is refused. An artifact consistency failure prints
    # its own message without the failure's text, which can hold a figure of a line.
    """
    try:
        args = build_parser().parse_args(argv)
        if args.preflight == args.timing:
            raise ValueError("exactly one of --preflight and --timing is the command")
        if args.preflight:
            if not args.config:
                raise ValueError("--preflight needs --config")
            if args.out:
                raise ValueError("--out belongs to --timing")
            return run_preflight(args.config, print)
        if not args.out:
            raise ValueError("--timing needs --out")
        if args.config:
            raise ValueError("--config belongs to --preflight")
        return run_timing(Path(args.out), args.days, print)
    except ArtifactError:
        print("artifact consistency check failed", file=sys.stderr)
        return 2
    except (OSError, ValueError, runner.RunnerError, ab1_stage0.RefusedInput) as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # `-m` runs this file as `__main__`: call the imported module so that one set of classes is in use.
    from sandbox.studies import ab1_absorption_retest

    raise SystemExit(ab1_absorption_retest.main())
