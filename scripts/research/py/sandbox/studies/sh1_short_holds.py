"""Study SH1: short holds and dynamic exits on 5-minute bars of the ten signal coins. SANDBOX, exploration, no claim.

Part 1 (brief 57d1, this file as it stands) holds the config and its refusals, the declaration with its canonical
JSON and sha256, the market (the ten coins' 5-minute frames, their funding rows and settlements, and the `Prepared` of
`sandbox.sh1_scoring` built from them), `plan`, the look-ahead cases (`causal_cases`) and the preflight. Part 2
(brief 57d2) adds the results for the runner, the artifacts and their check, the report and `run`. Nothing in this part
draws a null or scores a line. The words of the study brief (`briefs/SH1-short-holds-draft8.md`, draft 8) and of brief
57d1 govern.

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
the constants, and the draws of part 2 use them). The shift view seed is used by part 2 only. The causal cases seed
(`CASE_SEED`) is the one seed drawn from here: `walk_frame` is the only function of this module that draws, from the
seed it is given, and `causal_cases` hands it `CASE_SEED`. The timing seed belongs to the timing command (brief 57f).
The runner draws the tail changes of `causality.check_causal` from the config seed, which is the registered null seed,
in its own stream (existing runner behaviour, as for T1). The tests of this part use the seeds 45,400 to 45,499 only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd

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
from sandbox.bars import BAR_COLUMNS
from sandbox.causality import CausalCase
from sandbox.runner import Context, Planned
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

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_WORKERS_RE = re.compile(r"[1-9][0-9]*")
_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})")
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_FIRST_SEALED_YEAR = 2025

__all__ = [
    "BARS_ID",
    "CASE_BARS",
    "CASE_COIN",
    "CASE_COST",
    "CASE_SEED",
    "COINS",
    "CONFIG_KEYS",
    "CONTROL_IDS",
    "DATASET_KINDS",
    "FINGERPRINT_NAMES",
    "FLOW_RUN",
    "FUNDING_ID",
    "MAX_WORKERS",
    "MIN_COIN_BARS",
    "MISSING_ID",
    "POSITION_CASES",
    "STUDY_ID",
    "TRIAL_LINES",
    "WORKERS_ENV",
    "ConfigError",
    "Coin",
    "Declaration",
    "Loaded",
    "Settings",
    "build_declaration",
    "build_parser",
    "causal_cases",
    "cost_of",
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
    "run_preflight",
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


# 7. Command line


def build_parser() -> argparse.ArgumentParser:
    """The command line of this part: `--preflight --config FILE`. Part 2 adds the rest.

    # CHOICE: `--preflight` is a required flag, as the one mode of this part.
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
