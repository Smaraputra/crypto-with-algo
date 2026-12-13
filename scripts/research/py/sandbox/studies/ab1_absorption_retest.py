"""Study AB1: failed pushes with an intrabar flow condition, and break-and-retest entries, on the ten signal coins.
SANDBOX, exploration, no claim.

Part 1 holds the config, the market with the intrabar profile of every bar, the plan, the real pass of every line
(`score_real`), the look-ahead cases and the preflight. The words of the study brief (`briefs/AB1-absorption-and-retest-
draft4.md`, final) and of the build brief 37g1 govern. The cells are T1's cell engine (`t1_cells.run_cell`, unchanged)
fed by AB1's own triggers (`ab1_signals`), and everything that is not specific to AB1's grid is T1's own code, imported
from `sandbox.studies.t1_time_series` and not copied.

The data are the `um-1h`, `um-1d`, `um-1m` and `um-funding` pulls and the export `research-p3c`. The bars are read as
T1 reads them (`sandbox.t1_bars`) and the minutes through `sandbox.ab1_profile`, which builds the 48-bucket profile of
every bar. Every bar, minute and funding row ends before `EXPLORE_END` (2025-01-01 00:00 UTC): the span from there to
the end of history is sealed (owner, 2026-12-02), and nothing here reads or prints a row of it.

`--preflight` prints plain counts and the declaration hash that the config must hold, and exits 1 when the config's hash
is another. It prints no price, no return and no figure of a line, and no date from 2025-01-01 on. Run it from
`scripts/research/py`:

    python -m sandbox.studies.ab1_absorption_retest --preflight --config CONFIG.json

The environment variable AB1_WORKERS (default 1, at most 6) sets the number of worker processes that draw the nulls.
The config has no key for it, and it changes no result.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import NoReturn

import numpy as np
import pandas as pd

from sandbox import ab1_declaration, ab1_profile, ab1_signals, runner, t1_bars, t1_cells, t1_signals
from sandbox.bars import BAR_COLUMNS, INTERVAL_MS
from sandbox.calibrate_x1 import code_digest
from sandbox.causality import CausalCase
from sandbox.checks import ab1_stage0
from sandbox.runner import Context, Planned
from sandbox.studies import t1_time_series as t1_study

# The same code path as T1, on the lead's instruction, brief 37g1: its private names are imported on purpose.
from sandbox.studies.t1_time_series import (
    _HEX64,
    _WORKERS_RE,
    CASE_BARS,
    CASE_COST,
    EXIT_CODES,
    EXPORT_ID,
    HORIZONS,
    MAX_WORKERS,
    MIN_COIN_BARS,
    SIGNAL_COINS,
    LineResult,
    _engine_returns,
    _finish,
    _iso,
    _open_expected,
    _plain_int,
    _repaired,
    _span,
    cost_of,
    daily_of,
    guarded_writer,
)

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


# 7. Command line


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
    parser.add_argument("--config")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """`--preflight --config FILE`, the only command of part 1. It does not run the registered study or write a log.

    Exit 2 for any other argument, a bad config or a refused pull (one line on stderr), 1 when the config's declaration
    hash differs from the rebuilt one (the preflight prints everything first).

    # CHOICE: a pull that lists a period at or after the end of the sandbox's history (`ab1_stage0.RefusedInput`) is a
    # bad input like the others: exit 2 and one line.
    """
    try:
        args = build_parser().parse_args(argv)
        if not args.preflight:
            raise ValueError("--preflight with --config is the only command")
        if not args.config:
            raise ValueError("--preflight needs --config")
        return run_preflight(args.config, print)
    except (OSError, ValueError, runner.RunnerError, ab1_stage0.RefusedInput) as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # `-m` runs this file as `__main__`: call the imported module so that one set of classes is in use.
    from sandbox.studies import ab1_absorption_retest

    raise SystemExit(ab1_absorption_retest.main())
