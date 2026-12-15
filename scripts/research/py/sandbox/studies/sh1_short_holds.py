"""Study SH1: short holds and dynamic exits on 5-minute bars of the ten signal coins. SANDBOX, exploration, no claim.

Part 1 (brief 57d1) holds the config and its refusals, the declaration with its canonical JSON and sha256, the market
(the ten coins' 5-minute frames, their funding rows and settlements, and the `Prepared` of `sandbox.sh1_scoring` built
from them), `plan`, the look-ahead cases (`causal_cases`) and the preflight. Part 2 (brief 57d2) holds the real pass
written line by line (`_real_pass`, called by `_run`, and by the timing command of brief 57f), the draws, the results
for the runner, the artifacts and their check, the report and `run`. The words of the study brief
(`briefs/SH1-short-holds-draft8.md`, draft 8) and of briefs 57d1 and 57d2 govern.

`run` scores one line at a time (`sh1_scoring.score_real`), builds the line's two tables, checks them at once, appends
them to `trades.parquet.partial` and `daily.parquet.partial`, keeps a small `Summary` and drops the line. Both files are
closed and read back and checked whole before any draw, and renamed only at the very end. A failure of any kind (a
SIGTERM included) removes both partial files and both final names. There is no shard, no resume and no done marker.

The data are the `um-5m` and `um-funding` pulls and the list of bars that Stage 0 treated as missing, read through
`sandbox.sh1_frames` and `sandbox.t1_bars`. Every bar and every funding row ends before the end of exploration: the span
from there to the end of history is sealed (owner, 2026-12-02), and nothing here reads or prints a row of it.

Look at the inputs first, from `scripts/research/py`. `--preflight` prints plain counts and the declaration hash that
the config must hold, and exits 1 when the config's hash is another. It prints no price, no return and no figure of a
line, and no date from 2025-01-01 on:

    python -m sandbox.studies.sh1_short_holds --preflight --config CONFIG.json

The environment variable SH1_WORKERS (default 1, at most 6) sets the number of worker processes that draw the nulls.
The config has no key for it and it changes no result.

Seed record. Every seed of the study is a constant of `sandbox.sh1_declaration`, and this file types none of them. The
registered null seed and the sign null seed are the config's `seed` and `sign_seed` (`parse_config` compares them to
the constants, and the draws of part 2 use them). The shift view seed is read at call time from `sh1_declaration` by
`_run`, which makes the one generator of the shift offsets from it (step 3 of the run, the one call of `default_rng` in
that function). The causal cases seed (`CASE_SEED`) is the other seed drawn from here: `walk_frame` and that one step of
`_run` are the only places of this module that draw, `walk_frame` from the seed it is given, and `causal_cases` hands it
`CASE_SEED`. The timing seed belongs to the timing command (brief 57f). The runner draws the tail changes of
`causality.check_causal` from the config seed, which is the registered null seed, in its own stream (existing runner
behaviour, as for T1). The tests of part 1 use the seeds 45,400 to 45,499 only, those of part 2 the seeds 45,500 to
45,599.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import os
import re
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r4 import stats as r4_stats
from sandbox import (
    EXPLORE_END_MS,
    HISTORY_END_MS,
    calibrate_x1,
    pulls,
    runner,
    sh1_declaration,
    sh1_frames,
    sh1_scoring,
    sh1_signals,
    t1_bars,
    t1_cells,
)
from sandbox import costs as cost_model
from sandbox.bars import BAR_COLUMNS
from sandbox.causality import CausalCase
from sandbox.runner import Context, Planned, Result, Segment, StudyOutput, Year
from sandbox.studies import t1_time_series

STUDY_ID = "sh1-short-holds"
# The ten signal coins of T1, imported and never typed here (the study brief, "Data"). A test replaces the name to run a
# panel of two coins, so every function below reads it at call time.
COINS = t1_time_series.SIGNAL_COINS
STEP_MS = sh1_scoring.STEP_MS
CONFIG_KEYS = ("include_holdout_a", "include_lockbox", "seed", "sign_seed", "datasets", "declarationHash")
BARS_ID = sh1_frames.DATASET_5M
FUNDING_ID = t1_bars.FUNDING_DATASET
MISSING_ID = "sh1-treated-missing"
# The three fingerprint names of the declaration, in this order.
DATASET_KINDS = {BARS_ID: "sums", FUNDING_ID: "sums", MISSING_ID: "file"}
FINGERPRINT_NAMES = tuple(DATASET_KINDS)
WORKERS_ENV = "SH1_WORKERS"
MAX_WORKERS = sh1_scoring.MAX_WORKERS
# Stage 0 confirmed field 9 (the taker-buy volume) on the 5-minute bars, so the four flow entries run. No config key
# reaches this constant.
FLOW_RUN = True
# The 286 trial lines, in the order of the declaration. No config key reaches it, and a test replaces it to plan a few
# lines on a tiny panel. The declaration below never follows it: its `lines` come from `sh1_declaration.lines`.
TRIAL_LINES = sh1_declaration.lines(FLOW_RUN)
CONTROL_IDS = (sh1_declaration.BASELINE_ID,)
# The lead's floor: a coin holds at least 1,008 bars whose flow window of 2,016 is complete, since the quantiles of the
# taker-buy share leave row t undefined while t is below the window.
MIN_COIN_BARS = sh1_declaration.FLOW_WINDOW + sh1_declaration.FLOW_MIN_DEFINED

INPUT_PRICE = "price-ohlcv"
INPUT_FLOW = "volume-taker-flow"
# The smallest bucket of the runner that is not shorter than the hold: no bucket lies between `1h` and `4h-8h`, so a
# 2-hour hold is `4h-8h`. Every dynamic exit and the control are `mixed`.
EXIT_HORIZONS = {"t1": "1m-15m", "t3": "1m-15m", "t12": "1h", "t24": "4h-8h", "t48": "4h-8h"}
HORIZON_MIXED = "mixed"

# The look-ahead cases: 6,000 synthetic bars, so that the first half (the earliest cut of `check_causal`) holds about
# 984 bars with a defined flow quantile at the declared window.
CASE_BARS = 6_000
CASE_SEED = sh1_declaration.CAUSAL_CASES_SEED
CASE_COST = 0.0005
CASE_COIN = "CASE"
CASE_START_MS = 1_577_836_800_000  # 2020-01-01 00:00 UTC
POSITION_CASES = (("tsm12", "t3", 1), ("don12", "s2sig", 1), ("tb1c", "sig", 0))
EXIT_CODES = {kind: code for code, kind in enumerate(t1_cells.EXIT_KINDS, start=1)}

# Part 2. The number of draws of each null and of shift offsets: the declared counts, read from `sh1_declaration` and
# passed explicitly (the defaults of `run_draws` and `shift_offsets` are bound when `sh1_scoring` is imported, so a
# replaced default would not reach them). No config key reaches them, and a test replaces them to run a tiny panel.
DRAWS = sh1_declaration.N_NULL_DRAWS
SHIFT_COUNT = sh1_declaration.N_SHIFT_OFFSETS
# Part 2. The artifacts.
ERA = "perp"
SEGMENT_LABEL = "perp"
TRADES_FILE = "trades.parquet"
DAILY_FILE = "daily.parquet"
ARTIFACT_FILES = (TRADES_FILE, DAILY_FILE)
PARTIAL_SUFFIX = ".partial"
PARQUET_COMPRESSION = "zstd"
# The rows of a row group of both files. None leaves pyarrow's own default, so a line may span several consecutive row
# groups when the writer caps their length; a test makes it small.
ROW_GROUP_ROWS: int | None = None
HASH_CHUNK_BYTES = 1_048_576
# CHOICE: the values of T1's tolerances (`t1_time_series.CONSISTENCY_REL_TOL` and `CONSISTENCY_ABS_TOL`), copied.
CONSISTENCY_REL_TOL = 1e-9
CONSISTENCY_ABS_TOL = 1e-15
TERMINATE_CODE = 128 + int(signal.SIGTERM)
# The header names the end of exploration by its constant and never writes the date.
HEADER_LINES = (
    f"{sh1_scoring.MARKING}.",
    f"Study {STUDY_ID}: 5-minute bars of the ten signal coins. History ends at the end of exploration "
    "(`EXPLORE_END`, exclusive). No figure here is a sealed read.",
)

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_WORKERS_RE = re.compile(r"[1-9][0-9]*")
_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})")
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_FIRST_SEALED_YEAR = 2025

__all__ = [
    "ARTIFACT_FILES",
    "BARS_ID",
    "CASE_BARS",
    "CASE_COIN",
    "CASE_COST",
    "CASE_SEED",
    "COINS",
    "CONFIG_KEYS",
    "CONTROL_IDS",
    "DAILY_FILE",
    "DAILY_SCHEMA",
    "DATASET_KINDS",
    "DRAWS",
    "FINGERPRINT_NAMES",
    "FLOW_RUN",
    "FUNDING_ID",
    "MAX_WORKERS",
    "MIN_COIN_BARS",
    "MISSING_ID",
    "POSITION_CASES",
    "ROW_GROUP_ROWS",
    "SHIFT_COUNT",
    "STUDY_ID",
    "TRADES_FILE",
    "TRADES_SCHEMA",
    "TRIAL_LINES",
    "WORKERS_ENV",
    "ArtifactError",
    "ArtifactReport",
    "Basis",
    "ConfigError",
    "Coin",
    "Declaration",
    "Loaded",
    "Row",
    "Settings",
    "Summary",
    "Terminated",
    "basis_of",
    "build_declaration",
    "build_parser",
    "causal_cases",
    "check_files",
    "check_line",
    "cost_of",
    "cost_text",
    "daily_table",
    "declaration_hash",
    "declaration_json",
    "first_defined",
    "guarded_writer",
    "horizon_of",
    "load_market",
    "main",
    "parse_config",
    "plan",
    "planned_records",
    "prepare",
    "preflight_lines",
    "rebuild_declaration",
    "run",
    "run_preflight",
    "summary_of",
    "to_result",
    "trades_table",
    "walk_frame",
    "worker_count",
]


class ConfigError(ValueError):
    """The config, the declaration it names or the loaded market is refused."""


# 1. Config


@dataclass(frozen=True)
class Settings:
    """The validated config. The number of workers is not a key: it comes from `SH1_WORKERS` only."""

    seed: int
    sign_seed: int
    declaration_hash: str


def _plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def parse_config(config: object) -> Settings:
    """Validate every key of this study's config and return it. Unknown or missing keys are refused, nothing is coerced.

    `seed` is the registered null seed and `sign_seed` the sign null seed: both must equal the constants of
    `sh1_declaration`, so no config can change the grid or a null. `include_holdout_a` and `include_lockbox` must be
    true: the study reads the whole history before 2025-01-01. `datasets` holds exactly the three datasets of
    `DATASET_KINDS` (id and kind), each once, each with a path. A key that is not listed here is refused, `workers`
    included.

    # CHOICE: each dataset entry must also hold a non-empty text `path` (the brief says "each with a path"), although
    # the runner's own validation checks it too.
    """
    if not isinstance(config, dict):
        raise ConfigError(f"config must be a dict, got {type(config).__name__}")
    missing = [key for key in CONFIG_KEYS if key not in config]
    unknown = sorted(str(key) for key in set(config) - set(CONFIG_KEYS))
    if missing or unknown:
        raise ConfigError(f"config keys: missing {missing}, unknown {unknown}")
    for flag in ("include_holdout_a", "include_lockbox"):
        if config[flag] is not True:
            raise ConfigError(f"config[{flag!r}] must be true: SH1 reads the whole history before 2025-01-01")
    registered = sh1_declaration.REGISTERED_NULL_SEED
    sign = sh1_declaration.SIGN_NULL_SEED
    if not _plain_int(config["seed"]) or config["seed"] != registered:
        raise ConfigError("config['seed'] must be the registered null seed of the declaration")
    if not _plain_int(config["sign_seed"]) or config["sign_seed"] != sign:
        raise ConfigError("config['sign_seed'] must be the sign null seed of the declaration")
    datasets = config["datasets"]
    if not (
        isinstance(datasets, list)
        and len(datasets) == len(DATASET_KINDS)
        and all(
            isinstance(d, dict) and isinstance(d.get("id"), str) and isinstance(d.get("path"), str) and d["path"]
            for d in datasets
        )
        and {d["id"]: d.get("kind") for d in datasets} == DATASET_KINDS
    ):
        raise ConfigError(
            f"config['datasets'] must hold exactly the datasets {DATASET_KINDS} (id and kind), each once, "
            "each with a path"
        )
    declared = config["declarationHash"]
    if not isinstance(declared, str) or not _HEX64.fullmatch(declared):
        raise ConfigError("config['declarationHash'] must be 64 lowercase hex characters")
    return Settings(seed=registered, sign_seed=sign, declaration_hash=declared)


def worker_count() -> int:
    """The number of worker processes: the environment variable `SH1_WORKERS` (a positive integer without a sign or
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


# The cost of a side of a coin (the taker fee of `r4/costs.py` plus the coin's slippage there), as T1 has it.
cost_of = t1_time_series.cost_of


# 2. The declaration


def _hex64(value: object, what: str) -> str:
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        raise sh1_declaration.DeclarationError(f"{what} must be 64 lowercase hex characters")
    return value


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(v) for v in value)
    return value


def _canon(value: Any) -> str:
    """The canonical JSON text of a value. Two values are the same field when their texts are the same, so that a bool
    is not an int and an int is not a float."""
    try:
        return json.dumps(_plain(value), sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        raise sh1_declaration.DeclarationError("a field of the declaration cannot be written as JSON") from None


def _constants() -> dict[str, Any]:
    """Every field of the declaration that is a constant of the grid, from the constants of `sh1_declaration`. The lines
    come from `sh1_declaration.lines`, never from this module's `TRIAL_LINES`."""
    lines = sh1_declaration.lines(FLOW_RUN)
    return {
        "study": STUDY_ID,
        "timeframe": sh1_declaration.TIMEFRAME,
        "entries": sh1_declaration.ENTRIES,
        "exits": sh1_declaration.EXITS,
        "time_stop_bars": dict(sh1_declaration.TIME_STOP_BARS),
        "delays": sh1_declaration.DELAYS,
        "flow_run": FLOW_RUN,
        "flow": {
            "window": sh1_declaration.FLOW_WINDOW,
            "minDefined": sh1_declaration.FLOW_MIN_DEFINED,
            "levels": sh1_declaration.FLOW_LEVELS,
        },
        "lines": lines,
        "baseline": sh1_declaration.BASELINE_ID,
        "seeds": {
            "registeredNull": sh1_declaration.REGISTERED_NULL_SEED,
            "signNull": sh1_declaration.SIGN_NULL_SEED,
            "shiftView": sh1_declaration.SHIFT_VIEW_SEED,
            "causalCases": sh1_declaration.CAUSAL_CASES_SEED,
        },
        "draws": sh1_declaration.N_NULL_DRAWS,
        "shift_offsets": sh1_declaration.N_SHIFT_OFFSETS,
        "counts": {"trialLines": len(lines), "controls": len(CONTROL_IDS), "charged": sh1_declaration.charged()},
    }


@dataclass(frozen=True, eq=False)
class Declaration:
    """The declaration of the grid: its axes, counts and seeds (constants of `sh1_declaration`), the fingerprints of the
    three datasets and the code digest. Hashed as `declaration_json`.

    The parameters of the dynamic exits are not in it: `code_digest` covers them through the source. Construction
    refuses a missing or extra fingerprint, a malformed hex, and any field that differs from the constant it is built
    from.

    # CHOICE: a field is the same as its constant when their canonical JSON texts are the same (`_canon`), so a bool
    # is not an int and the order of a list counts. The refusal is `sh1_declaration.DeclarationError`.
    """

    study: str
    timeframe: str
    entries: tuple[str, ...]
    exits: tuple[str, ...]
    time_stop_bars: Mapping[str, int]
    delays: tuple[int, ...]
    flow_run: bool
    flow: Mapping[str, Any]
    lines: tuple[str, ...]
    baseline: str
    seeds: Mapping[str, int]
    draws: int
    shift_offsets: int
    counts: Mapping[str, int]
    fingerprints: Mapping[str, str]
    code_digest: str

    def __post_init__(self) -> None:
        constants = _constants()
        for name, wanted in constants.items():
            if _canon(getattr(self, name)) != _canon(wanted):
                raise sh1_declaration.DeclarationError(f"{name} differs from the constants of the grid")
        _hex64(self.code_digest, "code_digest")
        if not isinstance(self.fingerprints, Mapping):
            raise sh1_declaration.DeclarationError("fingerprints must be a mapping")
        absent = [name for name in FINGERPRINT_NAMES if name not in self.fingerprints]
        if absent:
            raise sh1_declaration.DeclarationError(f"missing fingerprints {absent}")
        extra = sorted(str(name) for name in set(self.fingerprints) - set(FINGERPRINT_NAMES))
        if extra:
            raise sh1_declaration.DeclarationError(f"unexpected fingerprints {extra}")
        for name in FINGERPRINT_NAMES:
            _hex64(self.fingerprints[name], f"fingerprint {name}")
        for name in constants:
            object.__setattr__(self, name, _freeze(getattr(self, name)))
        object.__setattr__(self, "fingerprints", MappingProxyType({n: self.fingerprints[n] for n in FINGERPRINT_NAMES}))

    def as_mapping(self) -> dict[str, Any]:
        """Everything that is hashed, as plain JSON types."""
        return {
            "study": self.study,
            "timeframe": self.timeframe,
            "entries": list(self.entries),
            "exits": list(self.exits),
            "timeStopBars": _plain(self.time_stop_bars),
            "delays": list(self.delays),
            "flowRun": self.flow_run,
            "flow": _plain(self.flow),
            "lines": list(self.lines),
            "baseline": self.baseline,
            "seeds": _plain(self.seeds),
            "draws": self.draws,
            "shiftOffsets": self.shift_offsets,
            "counts": _plain(self.counts),
            "fingerprints": _plain(self.fingerprints),
            "codeDigest": self.code_digest,
        }


def build_declaration(fingerprints: Mapping[str, str], code_digest: str) -> Declaration:
    """The declaration of the grid for the datasets' fingerprints and the code digest."""
    return Declaration(**_constants(), fingerprints=dict(fingerprints), code_digest=code_digest)


def declaration_json(declaration: Declaration) -> str:
    """The canonical JSON: sorted keys, no spaces, `allow_nan=False`."""
    return json.dumps(declaration.as_mapping(), sort_keys=True, separators=(",", ":"), allow_nan=False)


def declaration_hash(declaration: Declaration) -> str:
    """The sha256 of `declaration_json`, as lowercase hex."""
    return hashlib.sha256(declaration_json(declaration).encode("utf-8")).hexdigest()


def rebuild_declaration(datasets: Sequence[Mapping[str, str]]) -> tuple[Declaration, str]:
    """The declaration of the grid for the fingerprints of this run and the code of `sandbox/`, and its hash.

    `datasets` is the runner's `[{id, sha256}]`. `calibrate_x1.code_digest` is imported and not copied: it hashes every
    `*.py` of the `sandbox` folder except `tests`, then the `r4` package.
    """
    sha = {str(d["id"]): str(d["sha256"]) for d in datasets}
    missing = [name for name in FINGERPRINT_NAMES if name not in sha]
    if missing:
        raise ConfigError(f"the datasets hold no fingerprint for {missing}")
    declaration = build_declaration({name: sha[name] for name in FINGERPRINT_NAMES}, calibrate_x1.code_digest())
    return declaration, declaration_hash(declaration)


# 3. The market


@dataclass(frozen=True, eq=False)
class Coin:
    """One coin: its 5-minute frame with the counts of the loader, and its raw funding rows."""

    frame: sh1_frames.CoinFrame
    funding: pd.DataFrame


@dataclass(frozen=True, eq=False)
class Loaded:
    """What `plan` keeps for `run`: the market and the `Prepared` built from it.

    # CHOICE: a small class and not a tuple, so that `run` (brief 57d2) names what it takes.
    """

    market: dict[str, Coin]
    prepared: sh1_scoring.Prepared


def _open_expected(directory: Path, expected: str) -> pulls.Pull:
    """Open a pulled folder and check that it holds the dataset the config id says."""
    pull = pulls.open_pull(directory)
    if pull.dataset != expected:
        raise ValueError(f"the folder {directory} holds the dataset {pull.dataset!r}, the config says {expected!r}")
    return pull


def _refuse_late_funding(pull: pulls.Pull, symbol: str) -> None:
    """Refuse a coin whose funding manifest lists a period that starts at or after the end of the sandbox's history.

    `pulls` leaves only the span from the end of exploration to that end unopened, so a later period would be opened
    before its rows were cut. The message names the coin only.

    # CHOICE: a copy of the late-period test of `sh1_frames.load_coin_frame` for the funding pull, with the same error.
    """
    try:
        files = pull.files
        entries = tuple(files[symbol]) if symbol in files else ()
    except (AttributeError, TypeError, KeyError):
        raise sh1_frames.FramesError("the funding pull holds no file list") from None
    for entry in entries:
        try:
            period, _key = entry
            late = pulls._period_start_ms(period) >= HISTORY_END_MS
        except (TypeError, ValueError):
            raise sh1_frames.FramesError(f"{symbol}: the funding manifest lists a period of a wrong shape") from None
        if late:
            raise sh1_frames.FramesError(
                f"{symbol}: the funding manifest lists a period at or after the end of the sandbox's history"
            )


def load_market(paths: Mapping[str, Path]) -> dict[str, Coin]:
    """The ten coins in `COINS` order: the 5-minute frame of each (cut, tied to the list of Stage 0, with the treated
    bars dropped) and its funding rows. Reads files.

    Refused here, as `sh1_frames.FramesError`: a coin whose bars the loader refuses, and a coin whose funding manifest
    lists a period at or after the end of the sandbox's history (checked before `t1_bars.load_funding_rows` is called).
    No other pull is opened.
    """
    bars_pull = _open_expected(Path(paths[BARS_ID]), BARS_ID)
    funding_pull = _open_expected(Path(paths[FUNDING_ID]), FUNDING_ID)
    missing = sh1_frames.read_treated_missing(paths[MISSING_ID])
    market: dict[str, Coin] = {}
    for symbol in COINS:
        frame = sh1_frames.load_coin_frame(bars_pull, missing, symbol)
        _refuse_late_funding(funding_pull, symbol)
        market[symbol] = Coin(frame=frame, funding=t1_bars.load_funding_rows(funding_pull, symbol))
    return market


def prepare(market: Mapping[str, Coin]) -> sh1_scoring.Prepared:
    """The `Prepared` of the market in coin order: the frames, the cost of a side of each coin and its settlements."""
    return sh1_scoring.Prepared(
        {symbol: market[symbol].frame.frame for symbol in COINS},
        {symbol: cost_of(symbol) for symbol in COINS},
        {symbol: t1_bars.settlements(market[symbol].funding) for symbol in COINS},
    )


# The market that `plan` loaded, for `run` of the same context to take instead of reading the pulls twice.
_MARKET: dict[str, Loaded] = {}


def _market_key(context: Context) -> str:
    return f"{context.config_hash}:{context.commit}"


def _span(frames: Sequence[pd.DataFrame], step: int) -> tuple[int, int]:
    """First open and last close over the frames.

    # CHOICE: a copy of `studies.t1_time_series._span` (a private name), as T1 copies `m1_atlas._span`.
    """
    filled = [frame["openTime"] for frame in frames if len(frame)]
    return min(int(times.iloc[0]) for times in filled), max(int(times.iloc[-1]) + step for times in filled)


# 4. Plan


def _check_coin(symbol: str, coin: Coin) -> None:
    """The refusals of `plan` for one coin, in order. Each names the coin and the reason and no value.

    # CHOICE: `t1_bars.bad_range_mask` is called once: it marks a price that is not finite or not above 0 and a range
    # that the engine refuses (a high below the low included), which are the refusals the brief lists in two parts.
    # CHOICE: these refusals are `ConfigError`, as T1's refusal of a torn bar is.
    """
    frame = coin.frame.frame
    if len(frame) < MIN_COIN_BARS:
        raise ConfigError(f"{symbol}: the coin has fewer than {MIN_COIN_BARS} bars")
    if t1_bars.bad_range_mask(frame).any():
        raise ConfigError(f"{symbol}: the coin holds a bar that the cell engine refuses")
    times = frame["openTime"].to_numpy(dtype=np.int64)
    if (times > EXPLORE_END_MS - STEP_MS).any():
        raise ConfigError(f"{symbol}: the coin holds a bar that closes after the end of exploration")
    raw = coin.funding["time"].to_numpy(dtype=np.int64)
    if (raw >= EXPLORE_END_MS).any():
        raise ConfigError(f"{symbol}: the coin holds a funding row at or after the end of exploration")
    rounded = t1_bars.settlements(coin.funding)["settleTime"].to_numpy(dtype=np.int64)
    if (rounded >= EXPLORE_END_MS).any():
        raise ConfigError(f"{symbol}: the coin holds a funding settlement at or after the end of exploration (hour)")


def horizon_of(exit_id: str) -> str:
    """The runner's horizon bucket of an exit: the smallest bucket that is not shorter than a time stop, `mixed` for
    every dynamic exit."""
    return EXIT_HORIZONS.get(exit_id, HORIZON_MIXED)


def planned_records(spans: tuple[int, int]) -> list[Planned]:
    """The planned records: one per line of `TRIAL_LINES` in order, then the control, each of configurations 1.

    `spans` is the pair (first open, last close) of the ten coins' frames, and it is the span of every record. The input
    is `volume-taker-flow` for a `tb` entry and `price-ohlcv` for the others and the control, the target `direction` for
    a trial line and `control` for the control, the horizon `horizon_of` of its exit.

    # CHOICE: the argument is the one pair that the name `spans` stands for, not one pair per record.
    """
    span = (int(spans[0]), int(spans[1]))
    universe = ",".join(sorted(COINS))
    records = []
    for line in TRIAL_LINES:
        parts = sh1_declaration.parse_cell_id(line)
        records.append(
            Planned(
                record_id=line,
                kind="trial",
                universe=universe,
                span=span,
                input=INPUT_FLOW if parts.entry in sh1_declaration.FLOW_ENTRIES else INPUT_PRICE,
                horizon=horizon_of(parts.exit),
                target="direction",
                configurations=1,
            )
        )
    records.extend(
        Planned(
            record_id=control_id,
            kind="control",
            universe=universe,
            span=span,
            input=INPUT_PRICE,
            horizon=HORIZON_MIXED,
            target="control",
            configurations=1,
        )
        for control_id in CONTROL_IDS
    )
    return records


def plan(context: Context) -> list[Planned]:
    """The 286 trial lines, then the 1 control, each of configurations 1.

    Refused, in this order and before anything is charged: a config that `parse_config` refuses, a bad `SH1_WORKERS`, a
    declaration hash that differs from the one rebuilt here from the fingerprints of the datasets and the code of
    `sandbox/`, the market (`load_market`), a market that does not hold the coins in order, then per coin: fewer than
    `MIN_COIN_BARS` bars, a bar the cell engine refuses, a bar that closes after the end of exploration, and a funding
    row or settlement at or after it. Then `prepare` is built once and kept beside the market for `run`, so that a
    refusal of `Prepared` comes before the charge too. The span of a record is the first open to the last close of the
    ten coins' frames, which cannot pass the end of exploration.
    """
    settings = parse_config(context.config)
    worker_count()  # a bad value is refused here, before the runner writes the line that charges the run
    _, rebuilt = rebuild_declaration(context.datasets)
    if rebuilt != settings.declaration_hash:
        raise ConfigError(
            f"the declaration hash of the config ({settings.declaration_hash}) differs from the rebuilt one ({rebuilt})"
        )
    market = load_market(context.paths)
    if tuple(market) != tuple(COINS):
        raise ConfigError("the market does not hold the signal coins in order")
    for symbol in COINS:
        _check_coin(symbol, market[symbol])
    span = _span([market[symbol].frame.frame for symbol in COINS], STEP_MS)
    prepared = prepare(market)
    _MARKET.clear()
    _MARKET[_market_key(context)] = Loaded(market=market, prepared=prepared)
    return planned_records(span)


# 5. Look-ahead cases


def walk_frame(seed: int, n: int = CASE_BARS) -> pd.DataFrame:
    """A random-walk frame of 5-minute bars from 2020-01-01 00:00 UTC, with every column of `BAR_COLUMNS`.

    Open, high, low and close follow T1's walk (regimes of drift, fat tails). After the prices, from the same generator,
    `volume` is uniform from 1 to 10 and `takerBuyVolume` is the volume times a share uniform from 0.05 to 0.95. The
    `quoteVolume` and `trades` columns come from the same generator and are of no use. This is the only place of the
    module that draws, and it draws from the seed it is given.

    # CHOICE: the constants of the price walk are T1's (`studies.t1_time_series.walk_frame`).
    """
    rng = np.random.default_rng(seed)
    drift = np.repeat(rng.normal(0.0, 0.002, n // 60 + 1), 60)[:n]
    ret = drift + 0.008 * rng.standard_t(4, n)
    log_close = np.log(100.0) + np.cumsum(ret)
    close = np.exp(log_close)
    open_ = np.exp(log_close - ret)
    high = np.maximum(open_, close) * np.exp(np.abs(rng.normal(0.0, 0.006, n)))
    low = np.minimum(open_, close) * np.exp(-np.abs(rng.normal(0.0, 0.006, n)))
    volume = rng.uniform(1.0, 10.0, n)
    taker_buy = volume * rng.uniform(0.05, 0.95, n)
    quote_volume = volume * rng.uniform(50.0, 150.0, n)
    trades = rng.uniform(1.0, 100.0, n)
    frame = pd.DataFrame(
        {
            "openTime": CASE_START_MS + np.arange(n, dtype=np.int64) * STEP_MS,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "quoteVolume": quote_volume,
            "trades": trades,
            "takerBuyVolume": taker_buy,
        }
    )
    return frame[list(BAR_COLUMNS)]


def _repaired_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """The frame with every bar made valid from its own row only.

    # CHOICE: T1's `_repaired`, extended to the volume columns. The look-ahead check perturbs later rows at random, to
    # prices below zero, highs under lows, negative volumes and taker-buy volumes above the volume. Each row is made
    # valid from itself alone (a price that is not finite or not above 0 becomes 1, the high is the largest and the low
    # the smallest of the four prices, a volume or taker-buy volume that is not finite or below 0 becomes 0, a
    # taker-buy volume above the volume becomes the volume), so the repair cannot carry information between rows and the
    # check still tests the builders.
    """
    prices = []
    for name in ("open", "high", "low", "close"):
        values = frame[name].to_numpy(dtype=np.float64)
        prices.append(np.where(np.isfinite(values) & (values > 0.0), values, 1.0))
    stack = np.column_stack(prices)
    volume = frame["volume"].to_numpy(dtype=np.float64)
    volume = np.where(np.isfinite(volume) & (volume >= 0.0), volume, 0.0)
    taker_buy = frame["takerBuyVolume"].to_numpy(dtype=np.float64)
    taker_buy = np.where(np.isfinite(taker_buy) & (taker_buy >= 0.0), taker_buy, 0.0)
    taker_buy = np.where(taker_buy > volume, volume, taker_buy)
    return pd.DataFrame(
        {
            "openTime": frame["openTime"].to_numpy(dtype=np.int64),
            "open": stack[:, 0],
            "high": stack.max(axis=1),
            "low": stack.min(axis=1),
            "close": stack[:, 3],
            "volume": volume,
            "quoteVolume": frame["quoteVolume"].to_numpy(dtype=np.float64),
            "trades": frame["trades"].to_numpy(dtype=np.float64),
            "takerBuyVolume": taker_buy,
        }
    )


def _case_prepared(frame: pd.DataFrame) -> sh1_scoring.Prepared:
    """A fresh `Prepared` of one repaired frame. It is built inside the build function on every call: a `Prepared`
    shared across calls would return its cached signals for the cut and the altered frames, and the check would pass
    with nothing tested."""
    return sh1_scoring.Prepared({CASE_COIN: _repaired_frame(frame)}, {CASE_COIN: CASE_COST})


def _entry_case_builder(entry_id: str) -> Callable[[pd.DataFrame], pd.DataFrame]:
    parts = sh1_declaration.parse_entry(entry_id)

    def build(frame: pd.DataFrame) -> pd.DataFrame:
        prep = _case_prepared(frame)
        state, fresh_long, fresh_short = prep.signals(CASE_COIN, entry_id)
        columns: dict[str, np.ndarray] = {
            "defined": state.defined,
            "long": state.long,
            "short": state.short,
            "exitLong": state.exit_long,
            "exitShort": state.exit_short,
            "freshLong": fresh_long,
            "freshShort": fresh_short,
        }
        if parts.family == "tb":
            # The share b of its k and its three quantiles, as float64 columns, so that the exact comparison sees a
            # moved quantile and not only a flipped trigger. The calls are those of `Prepared.signals`, through the
            # module, on the repaired arrays.
            (k,) = parts.params
            arrays = prep.arrays[CASE_COIN]
            share = sh1_signals.flow_share(arrays.open_time, arrays.volume, arrays.taker_buy, k, STEP_MS)
            quantiles = sh1_signals.flow_quantiles(
                share, sh1_declaration.FLOW_WINDOW, sh1_declaration.FLOW_MIN_DEFINED, sh1_declaration.FLOW_LEVELS
            )
            columns["flowShare"] = share
            for j, level in enumerate(sh1_declaration.FLOW_LEVELS):
                columns[f"flowQ{round(level * 100):02d}"] = quantiles[:, j]
        return pd.DataFrame(columns, index=frame.index)

    return build


def _position_case_builder(entry_id: str, exit_id: str, delay: int) -> Callable[[pd.DataFrame], pd.DataFrame]:
    def build(frame: pd.DataFrame) -> pd.DataFrame:
        """The unit `u` at every bar, the position at the open of every bar, and every completed trade on its exit bar.

        A trade marked open at the end of the frame is not completed: the end of the frame is not an exit of the rule,
        so it is left out, and a frame cut shorter must reproduce every earlier row. Two trades that complete on one bar
        are both in its row (`exitCount` and the columns summed over its trades, weighted by their place in the bar).
        """
        prep = _case_prepared(frame)
        state, fresh_long, fresh_short = prep.signals(CASE_COIN, entry_id)
        arrays = prep.arrays[CASE_COIN]
        run = t1_cells.run_cell(
            arrays.open,
            arrays.high,
            arrays.low,
            arrays.close,
            arrays.unit,
            state,
            fresh_long,
            fresh_short,
            sh1_declaration.exit_rule(exit_id),
            delay,
            CASE_COST,
            flip=sh1_declaration.flips(entry_id),
        )
        n = len(frame)
        done = run.trades[run.trades["exitKind"] != t1_cells.KIND_END]
        done = done.iloc[np.argsort(done["exitIdx"].to_numpy(dtype=np.int64), kind="stable")]
        at = done["exitIdx"].to_numpy(dtype=np.int64)
        # Two completed trades can share an exit bar (a flip whose new trade is stopped inside its own bar). Every trade
        # is folded into its bar's row: the count of trades and, for each column, the sum over the trades of the bar of
        # the value times its place in the bar (1 for the first, 2 for the second), so a change of either trade changes
        # the row.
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
                "unit": arrays.unit,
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

    return build


def causal_cases(context: Context | None = None) -> list[CausalCase]:
    """16 look-ahead cases on synthetic 5-minute bars: one per entry id (13, named `sh1-entry-<id>`) and three position
    cases (`sh1-position-<entry>-<exit>-d<delay>`).

    An entry case rebuilds the five fields of the entry state after the unit mask and the two fresh triggers, through
    `Prepared.signals`. For a `tb` entry it also returns the share b of its k and the three quantiles of
    `FLOW_LEVELS`. A position case rebuilds `u`, the position at the open of every bar and every completed trade through
    `t1_cells.run_cell`, with the exit and the delay of the case. The frame is built once, from `CASE_SEED` read at call
    time, and copied into each case. No file is read.
    """
    frame = walk_frame(CASE_SEED)
    cases = [
        CausalCase(name=f"sh1-entry-{entry_id}", build=_entry_case_builder(entry_id), frame=frame.copy())
        for entry_id in sh1_declaration.ENTRIES
    ]
    cases.extend(
        CausalCase(
            name=f"sh1-position-{entry_id}-{exit_id}-d{delay}",
            build=_position_case_builder(entry_id, exit_id, delay),
            frame=frame.copy(),
        )
        for entry_id, exit_id, delay in POSITION_CASES
    )
    return cases


# 6. Preflight: the inputs of a run, counted. No draw, no score, no return, position or episode.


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
    """The first bar index at which each of the 13 entry rules is defined, the unit mask included (end of warm-up).

    It depends on the number of bars each formula reads and on a finite `u`, and on no trigger. A rule that is never
    defined has None. The states come from `Prepared.signals` of the one frame, and each entry's cache is released
    before the next, which bounds the memory on a real coin.

    # CHOICE: the `Prepared` of this function holds the one frame under a fixed name and the cost 0, which no state
    # reads.
    """
    prep = sh1_scoring.Prepared({CASE_COIN: frame}, {CASE_COIN: 0.0})
    entries = sh1_declaration.ENTRIES
    found: dict[str, int | None] = {}
    for index, entry_id in enumerate(entries):
        found[entry_id] = prep.signals(CASE_COIN, entry_id)[0].first_defined
        prep.release(entry_id, entries[index + 1 :])
    return found


def preflight_lines(market: Mapping[str, Coin], digest: str, matches: bool) -> list[str]:
    """The lines of the preflight for a loaded market: the declaration hash, the counts of the grid, then per coin the
    counts of `sh1_frames.counts_of`, the first and last open, the end of each entry's warm-up, the funding rows and the
    settlements that do not fall on a 4-hour bar open. No price, no return, no figure of a line.

    # CHOICE: `off_grid_4h` is T1's label. It counts the settlements that are not on a 4-hour open (a count of
    # `t1_bars.off_grid_settlements`), not the brief's property that a settlement falls on a 5-minute bar open.
    """
    lines = [
        f"declaration hash {digest}",
        f"config declarationHash {'matches' if matches else 'DIFFERS'}",
        f"entries {len(sh1_declaration.ENTRIES)}",
        f"exits {len(sh1_declaration.EXITS)}",
        f"cells {sh1_declaration.cell_count(FLOW_RUN)}",
        f"trial_lines {len(sh1_declaration.lines(FLOW_RUN))}",
        f"controls {len(CONTROL_IDS)}",
        f"charged {sh1_declaration.charged()}",
        f"coins {len(market)}",
    ]
    counts: dict[str, Any] = sh1_frames.counts_of({symbol: coin.frame for symbol, coin in market.items()})
    for symbol, coin in market.items():
        found = counts["perCoin"][symbol]
        dropped = " ".join(f"dropped_{reason} {found['dropped'][reason]}" for reason in sh1_frames.REASONS)
        lines.append(
            f"{symbol} 5m bars {found['rows']} first_open {_iso(int(coin.frame.first_open))} "
            f"last_open {_iso(int(coin.frame.last_open))} raw_rows {found['rawRows']} cut_rows {found['cutRows']} "
            f"dropped_rows {found['droppedRows']} missing_steps {found['missingSteps']} {dropped}"
        )
        defined = first_defined(coin.frame.frame)
        names = " ".join(f"{entry}={'none' if at is None else at}" for entry, at in defined.items())
        lines.append(f"{symbol} 5m first_defined_bar {names}")
        lines.append(
            f"{symbol} funding_rows {len(coin.funding)} off_grid_4h {t1_bars.off_grid_settlements(coin.funding)}"
        )
    pooled = counts["pooled"]
    lines.append(
        f"pooled bars {pooled['rows']} raw_rows {pooled['rawRows']} cut_rows {pooled['cutRows']} "
        f"dropped_rows {pooled['droppedRows']} missing_steps {pooled['missingSteps']}"
    )
    return lines


def run_preflight(config_path: str, write: Callable[[str], None]) -> int:
    """Counts of the declaration and of the loaded bars, and the declaration hash for the config. No figure of a line.

    Prints the declaration hash and whether the config's hash matches, the counts of the grid, then for every coin the
    counts of its frame, the first and last bar open, the bar index at which each entry rule is first defined, the
    funding rows and the settlements that do not fall on a 4-hour bar open. Returns 1 (after printing everything) when
    the hash of the config differs from the rebuilt one.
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


# 7. The artifacts: `trades.parquet` and `daily.parquet`, and the check that rebuilds one from the other.

# CHOICE: T1's `TRADES_SCHEMA` without `covered` and `atIntervalChange`. SH1 judges the coverage of the funding per
# coin-day in the scan (Amendment 1), and `sh1_scoring.trade_charges` gives the charge of a trade only.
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
        ("unit", pa.float64()),
        ("exitKind", pa.string()),
        ("intrabar", pa.bool_()),
        ("stopLevel", pa.float64()),
        ("targetLevel", pa.float64()),
    ]
)
# T1's `DAILY_SCHEMA`, unchanged.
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
    """An artifact does not reproduce the figures of the run, or a file of the run folder is not as expected.

    # CHOICE: SH1's own class (T1's is not imported), a subclass of ValueError as T1's is.
    """


@dataclass(frozen=True)
class Basis:
    """What a line is rebuilt from: the treated bars of each coin, the cost of a side of each coin and its settlements
    (the `settleTime` and `rate` arrays of `t1_bars.settlements`), all in `COINS` order."""

    frames: Mapping[str, pd.DataFrame]
    costs: Mapping[str, float]
    settlements: Mapping[str, tuple[np.ndarray, np.ndarray]]


def basis_of(market: Mapping[str, Coin]) -> Basis:
    """The `Basis` of a market, in `COINS` order. The settlements are those of `t1_bars.settlements(coin.funding)`."""
    found = {symbol: t1_bars.settlements(market[symbol].funding) for symbol in COINS}
    return Basis(
        frames={symbol: market[symbol].frame.frame for symbol in COINS},
        costs={symbol: cost_of(symbol) for symbol in COINS},
        settlements={
            symbol: (frame["settleTime"].to_numpy(dtype=np.int64), frame["rate"].to_numpy(dtype=np.float64))
            for symbol, frame in found.items()
        },
    )


def _repeat(value: str, count: int) -> pa.Array:
    return pa.repeat(pa.scalar(value, type=pa.string()), count)


def _nullable(values: np.ndarray, type_: pa.DataType) -> pa.Array:
    """A float column where NaN is a null (a stop level that an exit does not have)."""
    return pa.array(values, type=type_, mask=np.isnan(values))


def trades_table(result: sh1_scoring.LineResult, basis: Basis) -> pa.Table:
    """The trades of one line: every coin in `COINS` order, each coin's trades in the order of its trade frame, in
    `TRADES_SCHEMA`.

    `entryTime` is the open of the entry bar. `exitTime` is the open of the exit bar, and for a trade marked open at the
    end (`exitKind` `end`) the close of its last bar, `open_time[exitIdx] + STEP_MS`, the time that
    `sh1_scoring.trade_charges` charges to. `gross`, `net` and `year` are T1's: the gross is `sign * ln(exitPrice /
    entryPrice)`, the net is the gross less the cost of the trade's fills, and a trade marked open at the end pays its
    entry only, in every line, the baseline included. `fundingPaid` is the line's charge of each trade
    (`LineResult.funding`). There is no weight column and no coverage flag.

    # CHOICE: copied from T1's `trades_table`, adapted. `exitSignalIdx` is the engine's column and is not refused when
    # it differs from `exitIdx - 1 - delay` (T1 refuses it), because the brief names no such rule for SH1.
    """
    parts: list[pa.Table] = []
    for symbol in basis.frames:
        frame = result.trades[symbol]
        count = len(frame)
        if count == 0:
            continue
        if list(frame.columns) != list(t1_cells.TRADE_COLUMNS):
            raise ValueError(f"the trades of {symbol} have columns {list(frame.columns)}")
        charges = result.funding.get(symbol)
        if charges is None or len(charges) != count:
            raise ValueError(f"{result.record_id} {symbol}: the funding of the trades was not computed")
        open_time = basis.frames[symbol]["openTime"].to_numpy(dtype=np.int64)
        sign = frame["sign"].to_numpy(dtype=np.int64)
        entry = frame["entryIdx"].to_numpy(dtype=np.int64)
        leave = frame["exitIdx"].to_numpy(dtype=np.int64)
        kind = frame["exitKind"].to_numpy(dtype=object)
        ended = kind == t1_cells.KIND_END
        entry_price = frame["entryPrice"].to_numpy(dtype=np.float64)
        exit_price = frame["exitPrice"].to_numpy(dtype=np.float64)
        entry_time = open_time[entry]
        exit_time = np.where(ended, open_time[leave] + STEP_MS, open_time[leave])
        gross = sign * np.log(exit_price / entry_price)
        fills = 2.0 - ended.astype(np.float64)
        net = gross - fills * basis.costs[symbol]
        year = entry_time.astype("datetime64[ms]").astype("datetime64[Y]").astype(np.int64) + 1970
        columns: dict[str, pa.Array] = {
            "recordId": _repeat(result.record_id, count),
            "era": _repeat(ERA, count),
            "timeframe": _repeat(sh1_declaration.TIMEFRAME, count),
            "symbol": _repeat(symbol, count),
            "sign": pa.array(sign, type=pa.int64()),
            "signalIdx": pa.array(frame["signalIdx"].to_numpy(dtype=np.int64), type=pa.int64()),
            "exitSignalIdx": pa.array(frame["exitSignalIdx"].to_numpy(dtype=np.int64), type=pa.int64()),
            "entryIdx": pa.array(entry, type=pa.int64()),
            "exitIdx": pa.array(leave, type=pa.int64()),
            "entryTime": pa.array(entry_time, type=pa.int64()),
            "exitTime": pa.array(exit_time, type=pa.int64()),
            "entryPrice": pa.array(entry_price, type=pa.float64()),
            "exitPrice": pa.array(exit_price, type=pa.float64()),
            "gross": pa.array(gross, type=pa.float64()),
            "markedOpen": pa.array(frame["markedOpen"].to_numpy(dtype=bool), type=pa.bool_()),
            "year": pa.array(year, type=pa.int64()),
            "net": pa.array(net, type=pa.float64()),
            "fundingPaid": pa.array(np.asarray(charges, dtype=np.float64), type=pa.float64()),
            "unit": _nullable(frame["unit"].to_numpy(dtype=np.float64), pa.float64()),
            "exitKind": pa.array(kind.tolist(), type=pa.string()),
            "intrabar": pa.array(frame["intrabar"].to_numpy(dtype=bool), type=pa.bool_()),
            "stopLevel": _nullable(frame["stopLevel"].to_numpy(dtype=np.float64), pa.float64()),
            "targetLevel": _nullable(frame["targetLevel"].to_numpy(dtype=np.float64), pa.float64()),
        }
        parts.append(pa.table(columns, schema=TRADES_SCHEMA))
    return pa.concat_tables(parts) if parts else TRADES_SCHEMA.empty_table()


def daily_table(result: sh1_scoring.LineResult) -> pa.Table:
    """The daily rows of one line: every coin in `COINS` order, each coin's days in order, flat days included.

    # CHOICE: copied from T1's `daily_table`, with the timeframe of SH1 and the coins in `COINS` order.
    """
    frames = [result.daily[symbol].assign(symbol=symbol) for symbol in COINS]
    frame = pd.concat(frames, ignore_index=True)
    count = len(frame)
    columns: dict[str, pa.Array] = {
        "recordId": _repeat(result.record_id, count),
        "era": _repeat(ERA, count),
        "timeframe": _repeat(sh1_declaration.TIMEFRAME, count),
    }
    for field_ in DAILY_SCHEMA:
        if field_.name not in columns:
            columns[field_.name] = pa.array(frame[field_.name].to_numpy(), type=field_.type)
    return pa.table(columns, schema=DAILY_SCHEMA)


def _expect(ok: bool, message: str) -> None:
    if not ok:
        raise ArtifactError(message)


def check_line(basis: Basis, record_id: str, trades: pa.Table, daily: pa.Table, figure: float | None = None) -> None:
    """Refuse the tables of a line that do not reproduce each other, the treated bars and the funding of the pull.

    Per coin: the daily rows are rebuilt from the trades and the bars (`t1_time_series.rebuild_returns` with a trade
    marked open at the end paying its entry only, in every line, then `daily_of`) and must equal the stored `day` and
    `bars` and, within `CONSISTENCY_REL_TOL` and `CONSISTENCY_ABS_TOL`, `gross`, `cost`, `net`, `longNet` and
    `shortNet`. The entry and exit times must be the open times that the indices name (the close of the last bar for a
    trade marked open), and `fundingPaid` must equal `sh1_scoring.trade_charges` of the stored trades and the
    settlements, bit for bit. With a `figure` the pooled sum of the daily `gross` over all coins, divided by the bars,
    must equal it within the same tolerances. A coin that the daily rows hold and the bars do not, or the reverse, is
    refused, and so is every other schema or record id.

    # CHOICE: the `figure` is an optional argument, so that `check_files` can run the same check from the files with
    # the figures that `run` kept.
    """
    _expect(trades.schema.names == TRADES_SCHEMA.names, "trades.parquet holds other columns than TRADES_SCHEMA")
    _expect(daily.schema.names == DAILY_SCHEMA.names, "daily.parquet holds other columns than DAILY_SCHEMA")
    stored_trades = trades.to_pandas()
    stored_daily = daily.to_pandas()
    for name, frame in (("trades", stored_trades), ("daily", stored_daily)):
        _expect(bool((frame["recordId"] == record_id).all()), f"{record_id}: a {name} row belongs to another line")
        _expect(
            bool((frame["timeframe"] == sh1_declaration.TIMEFRAME).all()),
            f"{record_id}: a {name} row has another timeframe",
        )
        _expect(bool((frame["era"] == ERA).all()), f"{record_id}: a {name} row has another era")
    frames = basis.frames
    _expect(
        sorted(stored_daily["symbol"].unique().tolist()) == sorted(frames),
        f"{record_id}: the daily rows do not hold exactly the coins of the bars",
    )
    _expect(set(stored_trades["symbol"]) <= set(frames), f"{record_id}: a trade belongs to a coin that has no bars")
    for symbol, bars in frames.items():
        open_time = bars["openTime"].to_numpy(dtype=np.int64)
        mine = stored_trades[stored_trades["symbol"] == symbol].reset_index(drop=True)
        rebuilt = t1_time_series.daily_of(
            t1_time_series.rebuild_returns(mine, bars, basis.costs[symbol], end_pays_exit=False)
        )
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
                mine["exitTime"].to_numpy(dtype=np.int64), np.where(ended, open_time[leave] + STEP_MS, open_time[leave])
            ),
            f"{where}: an exitTime is not the open of its exit bar (the close of the last bar for a trade marked open)",
        )
        settle_time, rate = basis.settlements[symbol]
        charges = sh1_scoring.trade_charges(mine, open_time, settle_time, rate)
        _expect(
            np.array_equal(mine["fundingPaid"].to_numpy(dtype=np.float64), charges),
            f"{where}: the funding of a trade is not what the settlements of the pull give",
        )
    if figure is not None:
        bars_total = int(stored_daily["bars"].to_numpy(dtype=np.int64).sum())
        _expect(
            bars_total == sum(len(coin_bars) for coin_bars in frames.values()),
            f"{record_id}: the daily rows do not hold every bar of the coins",
        )
        pooled = float(stored_daily["gross"].to_numpy(dtype=np.float64).sum()) / bars_total
        _expect(
            math.isclose(pooled, figure, rel_tol=CONSISTENCY_REL_TOL, abs_tol=CONSISTENCY_ABS_TOL),
            f"{record_id}: the daily gross over the bars is not the figure of the line",
        )


def _runs(file: pq.ParquetFile) -> list[tuple[str, list[int]]]:
    """The record ids of the row groups of a file written here, as runs of consecutive row groups that hold one id.

    A row group must hold exactly one record id (its statistics have equal minimum and maximum). A line may span several
    consecutive row groups, so that a writer may cap their length.
    """
    meta = file.metadata
    column = file.schema_arrow.get_field_index("recordId")
    runs: list[tuple[str, list[int]]] = []
    for group in range(meta.num_row_groups):
        stats = meta.row_group(group).column(column).statistics
        if stats is None or not stats.has_min_max or stats.min != stats.max:
            raise ArtifactError("a row group must hold exactly one record id")
        if runs and runs[-1][0] == stats.min:
            runs[-1][1].append(group)
        else:
            runs.append((stats.min, [group]))
    return runs


def check_files(
    basis: Basis,
    record_ids: Sequence[str],
    trades_path: Path,
    daily_path: Path,
    figures: Mapping[str, float] | None = None,
) -> int:
    """Read both files back, one line at a time, and run `check_line` on every record id, in the order given. Returns
    the lines checked.

    A line is the run of consecutive row groups that hold its record id. `daily.parquet` holds every planned line and
    `trades.parquet` only those with a trade, each in the order of `record_ids`. A record id in two runs that are not
    adjacent, a line missing from `daily.parquet`, a line that is not in `record_ids` and a file out of that order are
    refused. Neither file is read whole: each line's row groups are read, checked and dropped in turn. With `figures`
    (by record id) every line is also checked against its figure.
    """
    planned = list(record_ids)
    with pq.ParquetFile(trades_path) as trades_file, pq.ParquetFile(daily_path) as daily_file:
        daily_runs = _runs(daily_file)
        trade_runs = _runs(trades_file)
        for label, runs in (("daily", daily_runs), ("trades", trade_runs)):
            names = [name for name, _ in runs]
            _expect(len(set(names)) == len(names), f"{label}.parquet holds a line in more than one run of row groups")
        daily_ids = [name for name, _ in daily_runs]
        trade_ids = [name for name, _ in trade_runs]
        _expect(daily_ids == planned, "daily.parquet does not hold every line, in the order planned")
        _expect(set(trade_ids) <= set(planned), "trades.parquet holds a line that is not planned")
        with_trades = set(trade_ids)
        in_order = [name for name in planned if name in with_trades]
        _expect(trade_ids == in_order, "trades.parquet is not in the order planned")
        daily_groups = dict(daily_runs)
        trade_groups = dict(trade_runs)
        for record_id in planned:
            daily = daily_file.read_row_groups(daily_groups[record_id])
            groups = trade_groups.get(record_id)
            trades = trades_file.read_row_groups(groups) if groups else TRADES_SCHEMA.empty_table()
            check_line(basis, record_id, trades, daily, None if figures is None else figures[record_id])
            del trades, daily
    return len(planned)


@dataclass(frozen=True)
class ArtifactReport:
    """What the run wrote: the names, rows, bytes and sha256 of each file and the lines that the read-back rebuilt."""

    names: tuple[str, ...]
    rows: Mapping[str, int]
    file_bytes: Mapping[str, int]
    sha256: Mapping[str, str]
    lines_checked: int


def file_sha256(path: Path) -> str:
    """The sha256 of a file, hashed in chunks of `HASH_CHUNK_BYTES` (1 MiB)."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(HASH_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _artifact_report(final: Mapping[str, Path], rows: Mapping[str, int], lines_checked: int) -> ArtifactReport:
    """The report of the renamed files. The rows that each file holds must be those that were written to it."""
    for name in ARTIFACT_FILES:
        with pq.ParquetFile(final[name]) as handle:
            found = handle.metadata.num_rows
        _expect(found == rows[name], f"{name} holds {found} rows, and {rows[name]} were written")
    return ArtifactReport(
        names=ARTIFACT_FILES,
        rows=dict(rows),
        file_bytes={name: final[name].stat().st_size for name in ARTIFACT_FILES},
        sha256={name: file_sha256(final[name]) for name in ARTIFACT_FILES},
        lines_checked=lines_checked,
    )


# 8. What is kept of a line, and the results for the runner


@dataclass(frozen=True, eq=False)
class Summary:
    """All that is kept of a line after its iteration of the real pass (the lead's rule, E6): no trade frame, no daily
    frame and no array of bar length."""

    record_id: str
    kind: str
    bars: int
    figure: float
    net: float
    net_funding: float | None
    trades_count: int
    years: tuple[tuple[Any, ...], ...]
    extras: dict[str, float | None]
    views: dict[str, float]


def summary_of(result: sh1_scoring.LineResult) -> Summary:
    """The `Summary` of a line: plain numbers and small dicts only."""
    return Summary(
        record_id=result.record_id,
        kind=result.kind,
        bars=result.bars,
        figure=result.figure,
        net=result.net,
        net_funding=result.net_funding,
        trades_count=result.trades_count,
        years=result.years,
        extras=dict(result.extras),
        views=dict(result.views),
    )


def cost_text(symbols: Sequence[str] | None = None) -> str:
    """The cost model in words: T1's wording, changed to say that neither the cost nor the funding is in the tested
    figure, which is gross, and that a trade marked open at the end pays its entry only in every line, the baseline
    included."""
    names = COINS if symbols is None else symbols
    slippage = ", ".join(f"{s} {cost_model.slippage_bps(s, None, tail_bps=None):g} bps" for s in sorted(names))
    fee_bps = cost_model.BINANCE_FUTURES_TAKER_FEE * 10_000
    return (
        f"Per side: taker fee {fee_bps:g} bps plus slippage ({slippage}), charged "
        "at every fill. The tested figure is gross: neither the cost nor the funding is in it, and they enter the net "
        "figures beside it only. A trade marked open at the end pays its entry only, in every line, the baseline "
        "included."
    )


def to_result(
    item: Planned,
    summary: Summary,
    outcomes: Mapping[str, Sequence[sh1_scoring.DrawResult]] | None,
    cost: str,
) -> tuple[Result, float | None, float | None]:
    """The runner's result of one planned line, and its p under the registered null and under the sign flip.

    A trial line has one segment: `gross` and `observed` are the tested figure (the GROSS figure), `net` the net per
    bar, `null_draws` the figures of the registered null in draw order and `null_name` its name. `p` (returned beside
    the result, not put into `extra`, which the runner recomputes) and `pSign` use `r4.stats.p_value`. `extra` holds
    every key of the line's `extras` and `views`, `pSign`, the mean trade count of the draws of each null beside
    `trades`, and `netFundingPerBar` as None when `extras` has none. The control has its figures, no null and no p.

    # CHOICE: the draws come in as `outcomes`, the dict that `sh1_scoring.run_draws` returns, keyed by null name.
    """
    extra: dict[str, float | None] = dict(summary.extras)
    extra.update(summary.views)
    extra.setdefault("netFundingPerBar", None)
    p: float | None = None
    p_sign: float | None = None
    draws: np.ndarray | None = None
    trial = item.kind == "trial"
    if trial:
        if outcomes is None:
            raise ValueError(f"{item.record_id}: a trial line needs both nulls")
        registered = outcomes[sh1_scoring.REGISTERED_NULL]
        signed = outcomes[sh1_scoring.SIGN_NULL]
        draws = np.array([draw.figures[item.record_id] for draw in registered], dtype=np.float64)
        sign_draws = np.array([draw.figures[item.record_id] for draw in signed], dtype=np.float64)
        p = float(r4_stats.p_value(summary.figure, draws))
        p_sign = float(r4_stats.p_value(summary.figure, sign_draws))
        extra["pSign"] = p_sign
        extra["meanDrawTradesRegistered"] = sh1_scoring.mean_draw_trades(registered, item.record_id)
        extra["meanDrawTradesSign"] = sh1_scoring.mean_draw_trades(signed, item.record_id)
    segment = Segment(
        label=SEGMENT_LABEL,
        years=tuple(Year(year=int(row[0]), n=int(row[1]), gross=row[2], net=row[3]) for row in summary.years),
        gross=summary.figure,
        net=summary.net,
        observed=summary.figure if trial else None,
        null_draws=draws,
        null_name=sh1_scoring.REGISTERED_NULL if trial else None,
        extra=extra,
    )
    return Result(record_id=item.record_id, cost=cost, segments=(segment,), notes=""), p, p_sign


# 9. The report. Every table lists the lines in the order of the declaration. Nothing here ranks lines, and no view
# decides anything.

# The two paragraphs of the study brief on the tested figure (section "Figures and nulls"), quoted and not reworded.
_TESTED_FIGURE_TEXT = (
    "**Tested figure of a line (gate B2, the lead's choice, third question for the owner):** the mean GROSS log "
    "return per bar of the segment, pooled over the ten coins' bars, flat bars counted as zero, with no fee, "
    "no slippage and no funding. Costs and funding enter the series that checks 2 to 6 read, unchanged. Why "
    "not the net figure that T1 tested: every draw re-runs the signals, and on sign-flipped data a rule "
    "triggers at another rate than on real data, because real 5-minute returns and real taker flow depend "
    "on their own past. A round trip costs about as much as many of these holds move, so with costs inside "
    "the figure check 1 would compare trade counts and not direction: a rule that only trades less often on "
    "real data would pass, and its mirror with it. T1 and AB1 answered the same mechanism with a recorded "
    "calibration on synthetic panels. At 5 minutes such a calibration is out of reach (T1's own 1h part was "
    "estimated at 80 to 1,600 core-hours, and a 5-minute panel holds twelve times the bars). Each line prints "
    "its trade count beside the mean trade count of the draws of each null, so the size of the difference is "
    "on the page. The stops add a second way for real data and draws to differ, the rate at which a level is "
    "touched inside a bar, which T1's calibration also looked for. A gross figure does not remove that one. "
    "Under the null the sign flip tests, a flipped bar with its mirrored high and low is as likely as the "
    "real one, so `pSign` stays exact there. For the registered null, which flips around the drift, that holds "
    "approximately, to the size of the drift of a bar."
)
_SEALED_READ_TEXT = (
    "**What that choice means for a sealed read (clause C4).** C4's judged figure is the cell's tested figure, "
    "so a sealed read of an SH1 nominee would judge the gross figure against the nulls, and the costs would "
    "decide through C4's first condition (the mean of the series after fee, slippage and funding above zero) "
    "and through checks 2 to 6 before it. For a rule whose cost is the same on the real data and on every draw, "
    "the net figure's p equals the gross figure's p, because the same cost is taken from both sides. Where the "
    "costs differ the two part: a rule that trades less often on real data than on its draws passes a net figure "
    "by paying fewer fees, which the gross figure removes, and a rule that trades more often on real data fails "
    "a net figure for its extra fees, which the gross figure no longer asks. So the choice removes one bias and "
    "drops one hurdle: at check 1 and at a sealed read costs enter only through the other conditions, and at a "
    "sealed read only through C4's condition that the mean after costs is above zero. The third owner question "
    "says so."
)


@dataclass(frozen=True, eq=False)
class Row:
    """A line of the report: its summary, its two p values (None for the control) and the mean trade counts of the
    draws of each null (None for the control)."""

    summary: Summary
    p: float | None
    p_sign: float | None
    mean_registered: float | None
    mean_sign: float | None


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


def _mix(extras: Mapping[str, float | None]) -> str:
    return " ".join(f"{kind} {_fmt(extras.get(f'exitShare_{kind}'))}" for kind in t1_cells.EXIT_KINDS)


def _declaration_section(declaration: Declaration, digest: str) -> str:
    fingerprints = ", ".join(f"{name} {sha}" for name, sha in sorted(declaration.fingerprints.items()))
    counts = declaration.counts
    seeds = declaration.seeds
    return (
        "## Declaration\n\n"
        f"Declaration hash {digest}. Code digest {declaration.code_digest}. Fingerprints: {fingerprints}.\n\n"
        f"Counts: {sh1_declaration.cell_count(declaration.flow_run)} cells, {counts['trialLines']} trial lines (every "
        f"cell at delay 0 and at delay 1), {counts['controls']} control, {counts['charged']} charged.\n\n"
        f"Seeds: registered null {seeds['registeredNull']}, sign null {seeds['signNull']}, shift view "
        f"{seeds['shiftView']}, causal cases {seeds['causalCases']}. Draws: {DRAWS} of each null for every trial "
        f"line, the exit logic re-run on every surrogate, and {SHIFT_COUNT} offsets of the shift view. Draw d of the "
        "registered null comes from the stream [registered seed, d], draw d of the sign null from [sign seed, d], "
        "and the offsets from one generator on [shift view seed]."
    )


def _preflight_section(lines: Sequence[str]) -> str:
    return "## Preflight\n\nCounts of the inputs, as the preflight prints them (no price, no return).\n\n```text\n" + (
        "\n".join(lines) + "\n```"
    )


def _line_table(rows: Sequence[Row]) -> str:
    headers = (
        "line",
        "trades",
        "meanDrawTradesRegistered",
        "meanDrawTradesSign",
        "figure",
        "net",
        "netFunding",
        "p",
        "pSign",
        "pShift",
        "clockFigure",
        "grossMinusClock",
    )
    ordered = [r for r in rows if r.summary.kind == "trial"] + [r for r in rows if r.summary.kind != "trial"]
    body = [
        (
            r.summary.record_id,
            r.summary.trades_count,
            r.mean_registered,
            r.mean_sign,
            r.summary.figure,
            r.summary.net,
            r.summary.net_funding,
            r.p,
            r.p_sign,
            r.summary.views["pShift"],
            r.summary.views["clockFigure"],
            r.summary.views["grossMinusClock"],
        )
        for r in ordered
    ]
    return (
        "## Lines\n\nOne row per line in the order of the declaration, no row ordered by a figure, the baseline "
        "`sh1-baseline-5m` in the last row. `figure` is the tested figure (the mean GROSS log return per bar, flat "
        "bars counted as zero, no cost and no funding), `net` the same with the cost of every fill, `netFunding` also "
        "with the funding. `p` is the one-sided p of the figure under the registered null, `pSign` under the sign "
        "flip, `pShift` the share of moved paths at or above the real one, and `clockFigure` and `grossMinusClock` "
        "the clock view. `meanDrawTradesRegistered` and `meanDrawTradesSign` are the mean trade counts of the draws "
        "of each null, beside `trades`. `pShift` and the clock view decide nothing. A value that is not there reads "
        "n/a.\n\n" + _md_table(headers, body)
    )


def _year_table(rows: Sequence[Row]) -> str:
    body = [(r.summary.record_id, *year_row) for r in rows for year_row in r.summary.years]
    return (
        "## Per calendar year\n\nOne row per line and UTC calendar year of the bar's open, each figure a mean per bar "
        "of that year: the gross figure, the net figure with costs, and with costs and funding, and the long and the "
        "short side apart (the `YEAR_COLUMNS` rows).\n\n" + _md_table(("line", *sh1_scoring.YEAR_COLUMNS), body)
    )


def _holding_table(rows: Sequence[Row]) -> str:
    headers = (
        "line",
        "trades",
        "meanGrossPerTrade",
        "meanRoundTripCost",
        "meanNetPerTrade",
        "holdMedian",
        "holdP90",
        "holdShareAbove48",
        "exitMix",
    )
    body = [
        (
            r.summary.record_id,
            r.summary.trades_count,
            r.summary.extras["meanGrossPerTrade"],
            r.summary.extras["meanRoundTripCost"],
            r.summary.extras["meanNetPerTrade"],
            r.summary.extras["holdMedian"],
            r.summary.extras["holdP90"],
            r.summary.extras["holdShareAbove48"],
            _mix(r.summary.extras),
        )
        for r in rows
    ]
    return (
        "## Holding\n\nPer line, the mean gross return per trade beside the mean cost of a round trip, the mean net "
        "return per trade, the median and the 90th percentile of the holding time in 5-minute bars, the share of "
        "trades held longer than 48 bars and the share of each exit kind. A mean over no trade is n/a.\n\n"
        + _md_table(headers, body)
    )


def _notes_section() -> str:
    return (
        "## Notes\n\n"
        f"- {sh1_scoring.MARKING}. Every figure here is on history before the end of exploration (`EXPLORE_END`, "
        "exclusive) and none is a sealed read. A cell is a nomination at most, and only the scan of the confirmation "
        "rule can name one.\n"
        "- The tested figure of every line is gross. The two paragraphs of the study brief on it, quoted:\n\n"
        f"> {_TESTED_FIGURE_TEXT}\n\n"
        f"> {_SEALED_READ_TEXT}\n\n"
        "- `pShift` (the same holds on other days) and the clock view (`clockFigure`, `grossMinusClock`) decide "
        "nothing.\n"
        "- The lines are listed in the order of the declaration in every table. No table is ordered by a figure.\n"
        "- The baseline `sh1-baseline-5m` is a control, and has no p. A trade marked open at the end pays its entry "
        "only, in every line, the baseline included.\n"
        "- Nothing here is a claim."
    )


def _artifact_section(report: ArtifactReport) -> str:
    """Built after the rename, from the values of the files: it calls nothing on the market."""
    rows = [(name, report.rows[name], report.file_bytes[name], report.sha256[name]) for name in report.names]
    return (
        "## Artifacts\n\n"
        f"{TRADES_FILE}: one row per trade of every line and coin (the engine's columns, `unit`, `exitKind`, "
        "`intrabar`, `stopLevel`, `targetLevel`, `exitSignalIdx`, the funding paid by `sh1_scoring.trade_charges`, no "
        "weight column and no coverage flag), one run of row groups for every line that has a trade. "
        f"{DAILY_FILE}: one row per line, coin and UTC day with a bar, flat days included, with the day's bars, gross, "
        "cost, net, long net and short net, one run of row groups for every line. Both files were read back one line "
        "at a time, and every line's daily rows were rebuilt from its trades and the treated bars, and its funding "
        f"from the settlements of the pull, within {CONSISTENCY_REL_TOL:g} relative and {CONSISTENCY_ABS_TOL:g} "
        f"absolute. {report.lines_checked} lines were rebuilt. The files were renamed after that check and before "
        "this section was written. A trade marked open at the end pays its entry only, in every line, the baseline "
        "included.\n\n" + _md_table(("file", "rows", "bytes", "sha256"), rows)
    )


def _header(declaration: Declaration, digest: str) -> list[str]:
    fingerprints = ", ".join(f"{name} {sha}" for name, sha in sorted(declaration.fingerprints.items()))
    return [
        *HEADER_LINES,
        f"Cost model: {cost_text()}",
        f"Data fingerprints: {fingerprints}. Declaration {digest}.",
        f"Two nulls, {DRAWS} draws each for every trial line: {sh1_scoring.REGISTERED_NULL} is the tested null (`p`), "
        f"{sh1_scoring.SIGN_NULL} is the second null (`pSign`).",
    ]


# 10. Run


class Terminated(SystemExit):
    """The run was ended by SIGTERM. A `SystemExit` with code 143, so that the runner's own `except BaseException` logs
    it and the process ends with that code."""


@contextlib.contextmanager
def _sigterm_raises() -> Iterator[None]:
    """Turn a SIGTERM into an exception (`Terminated`) for the life of the block, so that a terminated run unwinds
    through `_run` and removes its files. The old handler is restored on the way out. Outside the main thread signals
    cannot be set, and the block runs with them as they are.

    # CHOICE: a copy of `studies.t1_time_series._sigterm_raises` (a private name).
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
    """Score every line one at a time and write its rows, check both files, draw the nulls, map the results, build the
    report and rename the files.

    The order is the lead's (brief 57d2, E1): the refusals, the market, the shift offsets, the real pass written line
    by line, both files closed and checked whole, the draws, the results, the sections that do not describe the
    artifacts, and last the rename of the two checked files and the artifact section. A failure, a SIGTERM included
    (`docker stop`), removes both partial files and both final names. A SIGKILL, an out-of-memory kill or a reboot can
    leave `.partial` files: they mark a failed run, the runner never lists them and the run folder is never reused.
    """
    with _sigterm_raises():
        return _run(context, planned)


def _market_and_prepared(context: Context) -> tuple[dict[str, Coin], sh1_scoring.Prepared]:
    """The market and the `Prepared` that `plan` kept for this context (taken out of `_MARKET`), or the market loaded
    again, its coins refused as `plan` refuses them, and prepared.

    # CHOICE: the order of the coins is checked on a reload too, as `plan` checks it.
    """
    loaded = _MARKET.pop(_market_key(context), None)
    if loaded is not None:
        return loaded.market, loaded.prepared
    market = load_market(context.paths)
    if tuple(market) != tuple(COINS):
        raise ConfigError("the market does not hold the signal coins in order")
    for symbol in COINS:
        _check_coin(symbol, market[symbol])
    return market, prepare(market)


def _real_pass(
    prep: sh1_scoring.Prepared,
    basis: Basis,
    offsets: np.ndarray,
    expected: Sequence[str],
    trades_writer: pq.ParquetWriter,
    daily_writer: pq.ParquetWriter,
    rows: dict[str, int],
    summaries: list[Summary],
    on_line: Callable[[str, float, float, Summary, int, int], None] | None,
) -> None:
    """The real pass written line by line (steps 4 and 5 of the run, brief 57d2 E1), shared by `run` and by the timing
    command (brief 57f, ruling T2).

    Every line of `sh1_scoring.score_real` is checked against the next planned id, turned into its two tables, checked
    (`check_line`), appended to the two open writers, summarised and dropped. `rows` counts the rows written to each
    file and `summaries` takes one `Summary` a line. With `on_line` not None it is called after each line, before the
    line's tables are dropped, with the record id, the seconds of scoring (from the request of the line to its yield),
    the seconds of its tables, check and writing, its `Summary` and its row counts in `trades.parquet` and
    `daily.parquet`. `run` passes None.

    # CHOICE (brief 57f, T2): the loop is the loop that `_run` held, moved unchanged. The two `time.perf_counter` calls
    # around each line and the call of `on_line` are the one addition. The request clock restarts after the call of
    # `on_line` and after the drop, so the timing command's own bookkeeping is in no line's seconds.
    """
    requested = time.perf_counter()
    # CHOICE: no `enumerate` here. Its result tuple is reused and keeps the previous item (the line's result)
    # until the next item has been scored, which would break the memory rule (E9).
    position = 0
    for record_id, result in sh1_scoring.score_real(prep, TRIAL_LINES, offsets=offsets):
        scored = time.perf_counter()
        if position >= len(expected) or record_id != expected[position]:
            raise ArtifactError("the real pass gave a line that is not the next one of the declaration")
        position += 1
        trades = trades_table(result, basis)
        daily = daily_table(result)
        check_line(basis, record_id, trades, daily, result.figure)
        if trades.num_rows:
            trades_writer.write_table(trades, row_group_size=ROW_GROUP_ROWS)
            rows[TRADES_FILE] += trades.num_rows
        daily_writer.write_table(daily, row_group_size=ROW_GROUP_ROWS)
        rows[DAILY_FILE] += daily.num_rows
        summaries.append(summary_of(result))
        if on_line is not None:
            on_line(
                record_id,
                scored - requested,
                time.perf_counter() - scored,
                summaries[-1],
                trades.num_rows,
                daily.num_rows,
            )
        # Only the summary survives the iteration: nothing of the line's tables or frames is kept.
        del trades, daily, result
        requested = time.perf_counter()


def _run(context: Context, planned: list[Planned]) -> StudyOutput:
    settings = parse_config(context.config)
    workers = worker_count()
    declaration, digest = rebuild_declaration(context.datasets)
    if digest != settings.declaration_hash:
        raise ConfigError("the declaration hash of the config differs from the rebuilt one")
    expected = [*TRIAL_LINES, sh1_declaration.BASELINE_ID]
    if [item.record_id for item in planned] != expected:
        raise ValueError("the planned records are not the lines of the declaration")
    # The run folder must hold neither a final file nor a partial one. This is checked before the cleanup below is
    # armed, so that a refused run removes nothing that it did not create.
    partial = {name: context.run_dir / f"{name}{PARTIAL_SUFFIX}" for name in ARTIFACT_FILES}
    final = {name: context.run_dir / name for name in ARTIFACT_FILES}
    for path in (*partial.values(), *final.values()):
        if path.exists():
            raise ArtifactError(f"{path.name} exists already: the artifacts are written once")
    context.run_dir.mkdir(parents=True, exist_ok=True)

    market, prep = _market_and_prepared(context)
    basis = basis_of(market)
    # Step 3, the one draw of this function: the shift offsets, from one generator on the shift view seed (read at call
    # time through the declaration), `SHIFT_COUNT` of them.
    offsets = sh1_scoring.shift_offsets(
        prep.calendar_length, np.random.default_rng([sh1_declaration.SHIFT_VIEW_SEED]), count=SHIFT_COUNT
    )
    mark = {b"mark": sh1_scoring.MARKING.encode("utf-8")}
    summaries: list[Summary] = []
    rows = dict.fromkeys(ARTIFACT_FILES, 0)
    try:
        with contextlib.ExitStack() as writers:
            trades_writer = writers.enter_context(
                pq.ParquetWriter(
                    partial[TRADES_FILE], TRADES_SCHEMA.with_metadata(mark), compression=PARQUET_COMPRESSION
                )
            )
            daily_writer = writers.enter_context(
                pq.ParquetWriter(partial[DAILY_FILE], DAILY_SCHEMA.with_metadata(mark), compression=PARQUET_COMPRESSION)
            )
            _real_pass(prep, basis, offsets, expected, trades_writer, daily_writer, rows, summaries, None)
        # Both writers are closed. Both files are read back and checked whole before anything else is computed.
        checked = check_files(
            basis,
            expected,
            partial[TRADES_FILE],
            partial[DAILY_FILE],
            {summary.record_id: summary.figure for summary in summaries},
        )
        # The `Prepared` and everything built on it are dropped before the draws.
        del prep, basis
        outcomes = sh1_scoring.run_draws(
            sh1_scoring.DrawInput(
                bars={coin: market[coin].frame.frame for coin in COINS},
                costs={coin: cost_of(coin) for coin in COINS},
                lines=tuple(TRIAL_LINES),
            ),
            settings.seed,
            settings.sign_seed,
            workers,
            draws=DRAWS,
        )
        cost = cost_text()
        by_id = {summary.record_id: summary for summary in summaries}
        results: list[Result] = []
        report_rows: list[Row] = []
        for item in planned:
            summary = by_id[item.record_id]
            built, p, p_sign = to_result(item, summary, outcomes if item.kind == "trial" else None, cost)
            results.append(built)
            extra = built.segments[0].extra
            report_rows.append(
                Row(summary, p, p_sign, extra.get("meanDrawTradesRegistered"), extra.get("meanDrawTradesSign"))
            )
        runner.validate_results(planned, results)

        preflight: list[str] = []
        emit = guarded_writer(preflight.append)
        for text in preflight_lines(market, digest, True):
            emit(text)
        sections = [
            _declaration_section(declaration, digest),
            _preflight_section(preflight),
            _line_table(report_rows),
            _year_table(report_rows),
            _holding_table(report_rows),
            _notes_section(),
        ]
        # CHOICE: any failure from here on removes both final names, whether or not the rename of each had happened:
        # their absence was checked at entry, and the run folder is unique to this run.
        for name in ARTIFACT_FILES:
            partial[name].rename(final[name])
        report = _artifact_report(final, rows, checked)
        sections.append(_artifact_section(report))
        # Gate 101 (rule A hunt), finding 1: the output is built inside the cleanup, so that a SIGTERM while it is
        # built still removes both final names.
        return StudyOutput(
            results=results, sections=sections, artifacts=list(report.names), header=_header(declaration, digest)
        )
    except BaseException:
        for path in (*partial.values(), *final.values()):
            path.unlink(missing_ok=True)
        raise


# 11. Command line


def build_parser() -> argparse.ArgumentParser:
    """The command line: `--preflight --config FILE`. Part 2 adds no flag. The registered run is
    `run(context, planned)`, called by `sandbox.runner`, and the timing command is a module of its own (brief 57f).

    # CHOICE: `--preflight` is a required flag, as the one mode of this command line. Brief 57d2 names no flag to add
    # to it, and the tests of part 1 pin its flags.
    """
    parser = argparse.ArgumentParser(prog="python -m sandbox.studies.sh1_short_holds")
    parser.add_argument("--preflight", action="store_true", required=True)
    parser.add_argument("--config")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """`--preflight --config FILE`. It does not run the registered study or write a log.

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
    from sandbox.studies import sh1_short_holds

    raise SystemExit(sh1_short_holds.main())
