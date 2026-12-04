"""Study C1m, the core: carry and positioning on Binance perps. SANDBOX, exploration, no claim.

This module plugs the C1m engines into the runner: config, declaration, market, plan, look-ahead cases, run, results,
report and a preflight command. It adds no statistic, no book rule and no state rule. The feature builder is
`sandbox.c1m_features`, the book part is `sandbox.c1m_cells` (X1's book with the C1m scores), the single-coin part is
`sandbox.c1m_single` (M1's trade machinery), the grid is `sandbox.c1m_declaration`. The words of the study brief
(`briefs/C1m-carry-positioning-draft5.md`, with "Fixing after Stage 0" and "Corrections found at the build reviews")
and of build brief 31d1 govern.

The data are the `um-1d`, `um-funding`, `um-metrics` and `spot-1d` pulls, the classes file (`x1-classes`) and the
committed list of pairs. The `um-1h` pull is fingerprinted and never read here (the scan reads the open times of its
first and last bar). Every reader returns nothing from 2025-01-01 onward: the span from there to the end of history is
sealed (owner, 2026-12-02), and no figure of this module is a sealed read.

NOT in this module (brief 31d2): the artifacts (`trades.parquet`, `daily.parquet`, `weights.parquet`,
`funding.parquet`, `features.parquet`) and their check. `StudyOutput.artifacts` is empty here. The two family-wide
views of X1 (the family-wise share and the label permutation) are not part of this module either: the specification
decides later whether C1m has them. There is no `--timing` command.

`sandbox.runner` runs the study. Look at the inputs first, from `scripts/research/py`. `--preflight` prints the counts
of the declaration, of the universe and of the data (per month and universe the coins with a rank and with each
signal, the first day with 10 candidates, the funding gaps by kind, the off-grid metrics rows, the pairs with no
overlap, the days with no basis because of the bound) and the declaration hash that the config must hold, and exits 1
when the config's hash is another. It loads the market as `plan` does (so it reads the metrics and the spot pull,
about as long as `plan`), computes no position and no return, and prints no price:

    python -m sandbox.studies.c1m_carry_positioning --preflight --config CONFIG.json

The environment variable C1M_WORKERS (default 1, at most 6) sets the number of worker processes of the book part. The
config has no key for it, and it changes no result. The registered study itself is only run by the runner.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import re
import signal
import sys
import threading
import zipfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd

from sandbox import (
    EXPLORE_END,
    EXPLORE_END_MS,
    book,
    c1m_cells,
    c1m_single,
    costs,
    pulls,
    runner,
)
from sandbox import c1m_declaration as decl
from sandbox import c1m_features as feat
from sandbox.calibrate_x1 import code_digest
from sandbox.causality import CausalCase
from sandbox.checks.c1m_coverage import LOCKED_METRICS_FILES
from sandbox.runlog import MARK
from sandbox.runner import Context, Planned, Result, Segment, StudyOutput, Year
from sandbox.x1_cells import MAX_WORKERS, STATUS_OK, CellResult, ControlResult
from sandbox.x1_cells import causal_cases as book_causal_cases
from sandbox.x1_universe import (
    ReaderError,
    UniverseData,
    UniverseError,
    iso_day,
    load_classes,
    load_universe,
)

STUDY_ID = "c1m-carry-positioning"
CONFIG_KEYS = ("include_holdout_a", "include_lockbox", "seed", "sign_seed", "datasets", "declarationHash")
CLASSES_ID = "x1-classes"
BARS_ID = "um-1d"
FUNDING_ID = "um-funding"
METRICS_ID = "um-metrics"
SPOT_ID = "spot-1d"
HOURLY_ID = "um-1h"
DATASET_KINDS = {
    CLASSES_ID: "file",
    SPOT_ID: "sums",
    BARS_ID: "sums",
    HOURLY_ID: "sums",
    FUNDING_ID: "sums",
    METRICS_ID: "sums",
}
BOOK_NULL_NAME = "studentized-block-bootstrap"
SINGLE_NULL_NAME = c1m_single.NULL_NAME
BOOK_LABEL = "book"
# M1's segment label of a perp segment: `scan._figure_of` reads the figure with this label.
SINGLE_LABEL = "perp"
SINGLE_UNIVERSE = "signal-coins-10"
NO_UNIVERSE = "none"
# CHOICE: the single-coin nulls draw `c1m_single.DRAWS` (200) surrogates each, the brief's "at least 200". The
# declaration holds no constant for it. A test can lower it (the runner needs 100 at least).
SINGLE_DRAWS = c1m_single.DRAWS
# CHOICE: the nulls are called with the declaration's constants through these module names, so that a test cuts them.
NULL_RESAMPLES = decl.NULL_RESAMPLES
SIGN_DRAWS = decl.SIGN_DRAWS
# CHOICE: M1's SIGNIFICANCE (the level at which `nullsDisagree` is set). Copied, not imported: this module does not
# import from `sandbox.studies`. A test ties it to M1's.
SIGNIFICANCE = 0.05
WORKERS_ENV = "C1M_WORKERS"
TERMINATE_CODE = 128 + int(signal.SIGTERM)
DAY_MS = book.DAY_MS
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_WORKERS_RE = re.compile(r"[1-9][0-9]*")
_EQW_RE = re.compile(r"c1m-eqw-H([1-9][0-9]*)-U([1-9][0-9]*)")

# CHOICE: the runner takes `input` from a closed list (`runner.INPUTS`), which has none of the brief's family words
# (`funding`, `basis`, `open-interest`, `positioning`, `taker-flow`). The funding level, its change and the perp-spot
# gap (the premium) are `funding-premium`, open interest and the two long/short ratios are `open-interest-positioning`
# and the taker ratio is `volume-taker-flow`. Every signal name of the grid maps.
INPUT_OF_SIGNAL: Mapping[str, str] = MappingProxyType(
    {
        "fund": "funding-premium",
        "fdelta": "funding-premium",
        "basis": "funding-premium",
        "bchg": "funding-premium",
        "doi": "open-interest-positioning",
        "oipx": "open-interest-positioning",
        "lsrTop": "open-interest-positioning",
        "lsrGlobal": "open-interest-positioning",
        "taker": "volume-taker-flow",
    }
)
CONTROL_INPUT = "price-ohlcv"
HEADER_LINES = (
    f"{MARK}.",
    "History ends 2025-01-01 (exploration end, exclusive). No figure here is a sealed read.",
)
# The look-ahead case: a frame of 4 coins and 120 days whose columns are the daily inputs of layer 2.
CAUSAL_DAYS = 120
CAUSAL_COINS = 4
CAUSAL_SEED = 20_260_904
CAUSAL_START_DAY = 18_993  # 2022-01-01 as a day number since 1970-01-01
# The look-ahead case of the single-coin part: a frame of 3 coins and 600 days (the bands need 250 finite values of the
# previous 365), one signal column per coin, a late listing and holes among the bars.
SINGLE_CAUSAL_DAYS = 600
SINGLE_CAUSAL_COINS = 3
SINGLE_CAUSAL_COST = 0.001
SINGLE_CAUSAL_CELLS = (
    ("follow0", decl.C1mSingleCell("fund", 7, 80, "follow", 0)),
    ("fade1", decl.C1mSingleCell("fund", 7, 80, "fade", 1)),
)
# The look-ahead case of layer 1: 5-minute metrics rows over 11 panel days. The rows start 1 hour before the first panel
# day, so that the cut-off of panel day j (D(j) less the lag, 1 hour) is row 288 * (j + 1). The number of rows makes the
# first cut of the check (half the rows) fall one row after the cut-off of day 4, so that a leak of a single row past a
# cut-off is separated from the rows it feeds.
METRICS_CAUSAL_DAYS = 11
METRICS_CAUSAL_CUT_DAY = 4
# CHOICE: the preflight names the 5 coins with the most off-grid metrics rows (brief 31d1b: "top 5 by count").
OFF_GRID_TOP = 5

__all__ = [
    "BARS_ID",
    "BOOK_LABEL",
    "CLASSES_ID",
    "CONFIG_KEYS",
    "DATASET_KINDS",
    "FUNDING_ID",
    "HOURLY_ID",
    "INPUT_OF_SIGNAL",
    "METRICS_ID",
    "SINGLE_LABEL",
    "SPOT_ID",
    "STUDY_ID",
    "C1mMarket",
    "ConfigError",
    "Settings",
    "Terminated",
    "assemble_market",
    "build_market",
    "causal_cases",
    "controls",
    "cost_text",
    "load_market",
    "load_universe_data",
    "main",
    "parse_config",
    "plan",
    "preflight_facts",
    "read_metrics_frames",
    "rebuild_declaration",
    "run",
    "run_preflight",
    "score_book_part",
    "score_single_part",
    "signal_inputs",
    "signal_panel",
    "to_result",
    "without_locked_files",
    "worker_count",
]


class ConfigError(ValueError):
    """The config or the declaration it names is refused."""


# 1. Config


@dataclass(frozen=True)
class Settings:
    """The validated config. The number of workers is not a key: it comes from `C1M_WORKERS` only."""

    module_seed: int
    sign_seed: int
    declaration_hash: str


def _plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def parse_config(config: object) -> Settings:
    """Validate every key of this study's config and return it. Unknown or missing keys are refused, nothing is coerced.

    `seed` is the module seed and `sign_seed` the sign-draw seed: both must equal the declared constants, so no config
    can change the grid or a null. `include_holdout_a` and `include_lockbox` must be true: the study reads the whole
    history before 2025-01-01. `datasets` holds exactly the classes file (`x1-classes`, kind file) and the five pulls
    (`um-1d`, `um-funding`, `um-metrics`, `spot-1d` and `um-1h`, kind sums), each once. A key that is not listed here,
    `workers` included, is refused.
    """
    if not isinstance(config, dict):
        raise ConfigError(f"config must be a dict, got {type(config).__name__}")
    missing = [key for key in CONFIG_KEYS if key not in config]
    unknown = sorted(set(config) - set(CONFIG_KEYS))
    if missing or unknown:
        raise ConfigError(f"config keys: missing {missing}, unknown {unknown}")
    for flag in ("include_holdout_a", "include_lockbox"):
        if config[flag] is not True:
            raise ConfigError(f"config[{flag!r}] must be true: C1m reads the whole history before 2025-01-01")
    if not _plain_int(config["seed"]) or config["seed"] != decl.MODULE_SEED:
        raise ConfigError(f"config['seed'] must be the module seed {decl.MODULE_SEED}")
    if not _plain_int(config["sign_seed"]) or config["sign_seed"] != decl.SIGN_SEED:
        raise ConfigError(f"config['sign_seed'] must be the sign seed {decl.SIGN_SEED}")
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
    return Settings(module_seed=decl.MODULE_SEED, sign_seed=decl.SIGN_SEED, declaration_hash=declared)


def worker_count() -> int:
    """The number of worker processes: the environment variable `C1M_WORKERS` (a positive integer without a sign or
    leading zero, at most 6), default 1. Anything else is a ValueError. No result depends on it.

    # CHOICE: copy of `x1_cells.worker_count` with the name of this study's variable (the original reads `X1_WORKERS`
    # at a fixed name). A test ties the two.
    """
    raw = os.environ.get(WORKERS_ENV)
    if raw is None:
        return 1
    if not _WORKERS_RE.fullmatch(raw):
        raise ValueError(f"{WORKERS_ENV} must be a positive integer, got {raw!r}")
    count = int(raw)
    if count > MAX_WORKERS:
        raise ValueError(f"{WORKERS_ENV} must be at most {MAX_WORKERS}, got {count}")
    return count


def lines() -> tuple[decl.C1mCell | decl.C1mSingleCell, ...]:
    """The charged trial lines in declaration order. A function so that a test can shorten the run."""
    return decl.trial_lines()


def controls() -> tuple[str, ...]:
    """The control lines. A function so that a test can shorten the run."""
    return decl.control_ids()


def _line_ids(line_list: Sequence[decl.C1mCell | decl.C1mSingleCell], control_list: Sequence[str]) -> list[str]:
    return [decl.line_id(line) for line in line_list] + list(control_list)


# 2. Declaration


def rebuild_declaration(
    paths: Mapping[str, Path], datasets: Sequence[Mapping[str, str]]
) -> tuple[decl.Declaration, str]:
    """The declaration of the grid for the classes file and the fingerprints of this run, and its hash.

    `datasets` is the runner's `[{id, sha256}]`. The classes file is hashed again and must equal its fingerprint. The
    `code_digest` field is `calibrate_x1.code_digest()` (every `*.py` of `sandbox/` except the tests, and `r4`), as
    X1's.
    """
    classes = load_classes(paths[CLASSES_ID])
    sha = {str(d["id"]): str(d["sha256"]) for d in datasets}
    if sha.get(CLASSES_ID) != classes.file_sha256:
        raise ConfigError("the classes file changed after the runner fingerprinted it")
    absent = [name for name in decl.FINGERPRINT_NAMES if name not in sha]
    if absent:
        raise ConfigError(f"no fingerprint for the datasets {absent}")
    declaration = decl.build_declaration(classes, {name: sha[name] for name in decl.FINGERPRINT_NAMES}, code_digest())
    return declaration, decl.declaration_hash(declaration)


# 3. Market


@dataclass(frozen=True, eq=False)
class C1mMarket:
    """Everything the run reads, loaded once.

    - `universe`: X1's universe (the panel of the included symbols, their funding frames and the reader counters).
    - `pairs`: the committed list of pairs by perp symbol.
    - `inputs`, `scores`: the daily inputs of the whole panel and the scores built from them (the book part's).
    - `signal_inputs`, `signal_scores`: the same for the ten signal coins alone, built on their own sub-panel (the
      single-coin part's).
    - `metrics_counts`: the layer-1 counts summed over the coins (`rows`, `offGridRows`, `lockedDays`) and the number
      of named locked files removed from the pull's file list (`lockedFilesRemoved`).
    - `funding_gaps`: the gaps of Amendment 1 by symbol and kind, with the first and last `um-1d` bar as reference bars.
    - `metrics_off_grid`: the metrics rows dropped as off-grid by symbol (only the symbols with at least one).
    """

    universe: UniverseData
    pairs: Mapping[str, feat.Pair]
    inputs: feat.DailyInputs
    scores: feat.Scores
    signal_inputs: feat.DailyInputs
    signal_scores: feat.Scores
    metrics_counts: Mapping[str, int]
    funding_gaps: Mapping[str, Mapping[str, int]]
    metrics_off_grid: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))


def signal_panel(panel: book.Panel, symbols: Sequence[str] | None = None) -> book.Panel:
    """The sub-panel of the ten signal coins (`book.COIN_SLIPPAGE_BPS`), with the panel's days and its columns in order.

    Refused with a ValueError when one of them is not a column of the panel.
    """
    wanted = tuple(sorted(book.COIN_SLIPPAGE_BPS if symbols is None else symbols))
    absent = [s for s in wanted if s not in panel.symbols]
    if absent:
        raise ValueError(f"the signal coins {absent} are not in the universe")
    at = [panel.symbols.index(s) for s in wanted]
    return book.Panel(
        days=panel.days.copy(),
        symbols=wanted,
        open=panel.open[:, at].copy(),
        high=panel.high[:, at].copy(),
        low=panel.low[:, at].copy(),
        close=panel.close[:, at].copy(),
        volume=panel.volume[:, at].copy(),
        quote_volume=panel.quote_volume[:, at].copy(),
    )


def signal_inputs(inputs: feat.DailyInputs, symbols: Sequence[str] | None = None) -> feat.DailyInputs:
    """The daily inputs of the signal coins alone: the columns of `inputs` of the sub-panel `signal_panel` gives.

    Every input of layer 2 is read coin by coin, so a score built on these columns equals the same columns of the score
    built on the whole panel (a test pins that).
    """
    sub = signal_panel(inputs.panel, symbols)
    at = [inputs.panel.symbols.index(s) for s in sub.symbols]
    return feat.DailyInputs(
        panel=sub,
        spot_close=inputs.spot_close[:, at].copy(),
        multiplier=inputs.multiplier[at].copy(),
        oi=inputs.oi[:, at].copy(),
        lnsum={c: inputs.lnsum[c][:, at].copy() for c in feat.RATIO_COLUMNS},
        lncount={c: inputs.lncount[c][:, at].copy() for c in feat.RATIO_COLUMNS},
        funding_sum=inputs.funding_sum[:, at].copy(),
        funding_ok=inputs.funding_ok[:, at].copy(),
    )


def assemble_market(
    universe: UniverseData,
    pairs: Mapping[str, feat.Pair],
    inputs: feat.DailyInputs,
    metrics_counts: Mapping[str, int],
    funding_gaps: Mapping[str, Mapping[str, int]],
    metrics_off_grid: Mapping[str, int] | None = None,
) -> C1mMarket:
    """The market from its pieces: the scores of the whole panel and of the signal coins' sub-panel are built here.

    Refused with a ValueError: a panel that reaches 2025-01-01, and `inputs` built on another panel than the
    universe's.
    """
    panel = universe.panel
    if int(panel.days[-1]) >= EXPLORE_END_MS:
        raise ValueError("the panel reaches 2025-01-01 or later: the sealed span is not read")
    if inputs.panel.symbols != panel.symbols or not np.array_equal(inputs.panel.days, panel.days):
        raise ValueError("the daily inputs were built on another panel than the universe's")
    scores = feat.scores_from_daily(inputs)
    sub_inputs = signal_inputs(inputs)
    return C1mMarket(
        universe=universe,
        pairs=pairs,
        inputs=inputs,
        scores=scores,
        signal_inputs=sub_inputs,
        signal_scores=feat.scores_from_daily(sub_inputs),
        metrics_counts=MappingProxyType(dict(metrics_counts)),
        funding_gaps=MappingProxyType({s: MappingProxyType(dict(c)) for s, c in funding_gaps.items()}),
        metrics_off_grid=MappingProxyType({s: int(n) for s, n in (metrics_off_grid or {}).items() if n > 0}),
    )


def build_market(
    universe: UniverseData,
    pairs: Mapping[str, feat.Pair],
    spot_frames: Mapping[str, pd.DataFrame],
    metrics_frames: Mapping[str, pd.DataFrame],
    *,
    locked_removed: int = 0,
) -> C1mMarket:
    """The market from loaded frames: the three loaders of `c1m_features` and then `assemble_market`.

    `spot_frames` holds one daily frame per SPOT symbol, `metrics_frames` one 5-minute frame per perp symbol (only
    `.get` is used, so a lazy mapping that loads a frame on demand works). The funding gaps are those of Amendment 1
    with the coin's first and last `um-1d` bar as reference bars: `funding_daily` is called WITHOUT `gap_info`, so its
    default is the panel's first and last bar, which is X1's rule. Nothing here reads a 1h bar. The three locked
    metrics files are treated as missing by `daily_metrics`'s named list, a second guard behind their removal from the
    pull's file list.
    """
    panel = universe.panel
    spot = feat.spot_close_matrix(spot_frames, pairs, panel)
    multiplier = feat.multiplier_vector(pairs, panel.symbols)
    metrics, per_coin = feat.daily_metrics(metrics_frames, panel.symbols, panel.days, LOCKED_METRICS_FILES)
    funding = feat.funding_daily(universe.funding, panel)
    inputs = feat.daily_inputs(panel, spot, multiplier, metrics, funding)
    counts = {key: sum(c[key] for c in per_coin.values()) for key in ("rows", "offGridRows", "lockedDays")} | {
        "lockedFilesRemoved": int(locked_removed)
    }
    off_grid = {symbol: int(c["offGridRows"]) for symbol, c in per_coin.items()}
    return assemble_market(universe, pairs, inputs, counts, funding.gaps, off_grid)


def without_locked_files(
    pull: pulls.Pull, locked: Sequence[tuple[str, str]] = LOCKED_METRICS_FILES
) -> tuple[pulls.Pull, int]:
    """The pull with the named (symbol, period) entries removed from its file list, and how many were removed.

    A symbol left with no file is dropped from the list. The reader works from this list, so it never opens a removed
    file (spec correction 4: those files are root-only on the research server).
    """
    drop = set(locked)
    files: dict[str, tuple[tuple[str, str], ...]] = {}
    removed = 0
    for symbol, entries in pull.files.items():
        kept = tuple(entry for entry in entries if (symbol, entry[0]) not in drop)
        removed += len(entries) - len(kept)
        if kept:
            files[symbol] = kept
    return replace(pull, files=files), removed


def _read(reader: Callable[[pulls.Pull, str], pd.DataFrame], pull: pulls.Pull, symbol: str) -> pd.DataFrame:
    """A reader's frame. A failing reader raises `ReaderError` with the exception class and the pull's path only.

    # CHOICE: copy of `x1_universe._read`, which is private.
    """
    try:
        return reader(pull, symbol)
    except (zipfile.BadZipFile, ValueError) as exc:
        raise ReaderError(f"{type(exc).__name__} {pull.directory}") from exc


class _MetricsFrames(Mapping[str, pd.DataFrame]):
    """A lazy mapping over a metrics pull: a symbol's frame is read when asked for and kept by nobody here.

    `feat.daily_metrics` asks for each coin once, in order, and keeps only daily values, so one coin's 5-minute rows are
    in memory at a time.
    """

    def __init__(self, pull: pulls.Pull) -> None:
        self._pull = pull

    def __getitem__(self, symbol: str) -> pd.DataFrame:
        if symbol not in self._pull.files:
            raise KeyError(symbol)
        return _read(pulls.load_metrics, self._pull, symbol)

    def __iter__(self) -> Iterator[str]:
        return iter(self._pull.files)

    def __len__(self) -> int:
        return len(self._pull.files)


def read_metrics_frames(pull: pulls.Pull) -> tuple[Mapping[str, pd.DataFrame], int]:
    """The lazy frames of a metrics pull after the named locked entries are removed from its file list, and the count
    removed. The pull's dataset must be `um-metrics`."""
    if pull.dataset != METRICS_ID:
        raise UniverseError(f"the metrics pull must be {METRICS_ID!r}, got {pull.dataset!r}")
    cleaned, removed = without_locked_files(pull)
    return _MetricsFrames(cleaned), removed


def _read_spot(
    spot_pull: pulls.Pull, pairs: Mapping[str, feat.Pair], symbols: Sequence[str]
) -> dict[str, pd.DataFrame]:
    if spot_pull.dataset != SPOT_ID:
        raise UniverseError(f"the spot pull must be {SPOT_ID!r}, got {spot_pull.dataset!r}")
    frames: dict[str, pd.DataFrame] = {}
    for symbol in symbols:
        pair = pairs.get(symbol)
        if pair is not None and pair.spot not in frames and pair.spot in spot_pull.files:
            frames[pair.spot] = _read(pulls.load_bars, spot_pull, pair.spot)
    return frames


_MARKET: dict[str, C1mMarket] = {}


def load_universe_data(paths: Mapping[str, Path]) -> UniverseData:
    """X1's universe: the `um-1d` and `um-funding` pulls under the classes file. Reads files."""
    return load_universe(
        pulls.open_pull(paths[BARS_ID]), pulls.open_pull(paths[FUNDING_ID]), load_classes(paths[CLASSES_ID])
    )


def load_market(paths: Mapping[str, Path]) -> C1mMarket:
    """The market of a run from the pulls. Reads files."""
    universe = load_universe_data(paths)
    pairs = feat.read_pairs()
    spot = _read_spot(pulls.open_pull(paths[SPOT_ID]), pairs, universe.panel.symbols)
    metrics, removed = read_metrics_frames(pulls.open_pull(paths[METRICS_ID]))
    return build_market(universe, pairs, spot, metrics, locked_removed=removed)


def _market_key(context: Context) -> str:
    return f"{context.config_hash}:{context.commit}"


# 4. Plan, look-ahead cases


def _book_universe(U: int) -> str:
    return f"top-{U}-by-quote-volume"


def _control_universe(control_id: str) -> str:
    match = _EQW_RE.fullmatch(control_id)
    if match is not None:
        return _book_universe(int(match.group(2)))
    # CHOICE: the flat baseline holds no coin ("none"), the single-coin baseline holds the ten signal coins.
    return SINGLE_UNIVERSE if control_id == decl.SINGLE_BASELINE_ID else NO_UNIVERSE


def _planned_line(line: decl.C1mCell | decl.C1mSingleCell, span: tuple[int, int]) -> Planned:
    if isinstance(line, decl.C1mCell):
        universe, target = _book_universe(line.U), "relative-rank"
    else:
        # CHOICE: the brief says target `rule-state`, which `runner.TARGETS` does not have. M1 plans a state rule on
        # single coins as `direction`, so does this.
        universe, target = SINGLE_UNIVERSE, "direction"
    return Planned(
        record_id=decl.line_id(line),
        kind="trial",
        universe=universe,
        span=span,
        input=INPUT_OF_SIGNAL[line.signal],
        horizon="1d",
        target=target,
        configurations=1,
    )


def plan(context: Context) -> list[Planned]:
    """The trial lines (1,264), then the controls (8), each of configurations 1, 1,272 charged in all.

    Refused: a config that `parse_config` refuses, a bad `C1M_WORKERS`, and a declaration hash that differs from the one
    rebuilt here from the classes file, the fingerprints of the pulls and the code of `sandbox/`. The market is read
    here (and cached for `run`), so the span of every record is the panel's first day to the end of its last day, which
    cannot pass the end of exploration.
    """
    settings = parse_config(context.config)
    worker_count()  # a bad C1M_WORKERS is refused before the runner charges the run
    _, rebuilt = rebuild_declaration(context.paths, context.datasets)
    if rebuilt != settings.declaration_hash:
        raise ConfigError(
            f"the declaration hash of the config ({settings.declaration_hash}) differs from the rebuilt one ({rebuilt})"
        )
    # The runner has just reset its count of refused rows, so this run has to read the files itself.
    _MARKET.clear()
    market = load_market(context.paths)
    _MARKET[_market_key(context)] = market
    panel = market.universe.panel
    span = (int(panel.days[0]), int(panel.days[-1]) + DAY_MS)
    planned = [_planned_line(line, span) for line in lines()]
    planned.extend(
        Planned(
            record_id=control_id,
            kind="control",
            universe=_control_universe(control_id),
            span=span,
            input=CONTROL_INPUT,
            horizon="1d",
            target="control",
            configurations=1,
        )
        for control_id in controls()
    )
    return planned


def _causal_frame() -> pd.DataFrame:
    """A wide frame of daily inputs for the look-ahead check, one row per day.

    Column `dayTime` (ms, never altered by the check) and, per coin i, `open_i`, `high_i`, `low_i`, `close_i`,
    `spot_i`, `oi_i`, `fund_i` (the sum of the day's settlements), `fok_i` (a bool, the coverage flag) and, for each of
    the three ratio columns k, `lnsum_k_i` and `lncount_k_i` (an integer). Every coin has a bar on every day.
    """
    rng = np.random.default_rng(CAUSAL_SEED)
    t_len, n = CAUSAL_DAYS, CAUSAL_COINS
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.02, (t_len, n)), axis=0))
    opens = np.vstack([np.full((1, n), 100.0), close[:-1]])
    columns: dict[str, np.ndarray] = {"dayTime": (CAUSAL_START_DAY + np.arange(t_len, dtype=np.int64)) * DAY_MS}
    spot = close * np.exp(rng.normal(0.0, 0.003, (t_len, n)))
    oi = 1_000.0 * np.exp(np.cumsum(rng.normal(0.0, 0.05, (t_len, n)), axis=0))
    fund = rng.normal(0.0003, 0.0004, (t_len, n))
    for i in range(n):
        columns[f"open_{i}"] = opens[:, i]
        columns[f"high_{i}"] = np.maximum(opens[:, i], close[:, i]) * 1.01
        columns[f"low_{i}"] = np.minimum(opens[:, i], close[:, i]) * 0.99
        columns[f"close_{i}"] = close[:, i]
        columns[f"spot_{i}"] = spot[:, i]
        columns[f"oi_{i}"] = oi[:, i]
        columns[f"fund_{i}"] = fund[:, i]
        columns[f"fok_{i}"] = np.ones(t_len, dtype=bool)
        for k in range(len(feat.RATIO_COLUMNS)):
            columns[f"lnsum_{k}_{i}"] = rng.normal(0.0, 0.3, t_len) * 288.0
            columns[f"lncount_{k}_{i}"] = np.full(t_len, 288, dtype=np.int64)
    return pd.DataFrame(columns)


def _score_columns(frame: pd.DataFrame) -> pd.DataFrame:
    """The scores of layer 2 of the frame's daily inputs, one column per coin, signal name and lookback."""
    n = CAUSAL_COINS
    t_len = len(frame)

    def stack(prefix: str, dtype: Any) -> np.ndarray:
        return np.column_stack([frame[f"{prefix}_{i}"].to_numpy(dtype=dtype) for i in range(n)])

    panel = book.Panel(
        days=frame["dayTime"].to_numpy(dtype=np.int64),
        symbols=tuple(f"C{i}USDT" for i in range(n)),
        open=stack("open", np.float64),
        high=stack("high", np.float64),
        low=stack("low", np.float64),
        close=stack("close", np.float64),
        volume=np.full((t_len, n), 1_000.0),
        quote_volume=np.full((t_len, n), 1_000_000.0),
    )
    inputs = feat.DailyInputs(
        panel=panel,
        spot_close=stack("spot", np.float64),
        multiplier=np.ones(n, dtype=np.float64),
        oi=stack("oi", np.float64),
        lnsum={c: stack(f"lnsum_{k}", np.float64) for k, c in enumerate(feat.RATIO_COLUMNS)},
        lncount={c: stack(f"lncount_{k}", np.int64) for k, c in enumerate(feat.RATIO_COLUMNS)},
        funding_sum=stack("fund", np.float64),
        funding_ok=stack("fok", bool),
    )
    with np.errstate(all="ignore"):
        scores = feat.scores_from_daily(inputs)
    out: dict[str, np.ndarray] = {}
    for (name, length), matrix in sorted(scores.matrices.items()):
        for i in range(n):
            out[f"{name}_L{length}_{i}"] = matrix[:, i]
    return pd.DataFrame(out, index=frame.index)


def _single_causal_frame() -> pd.DataFrame:
    """A wide frame for the single-coin case, one row per day.

    Column `dayTime` (ms, never altered by the check) and, per coin i, `open_i`, `high_i`, `low_i`, `close_i` and
    `sig_i` (an independent signal with about 1% of its values missing). Coin 2 is listed on day 40, coin 1 has two
    runs of missing bars and one lone missing bar, so that the case runs the missing-bar paths of the states and the
    trades.
    """
    rng = np.random.default_rng(CAUSAL_SEED + 1)
    t_len, n = SINGLE_CAUSAL_DAYS, SINGLE_CAUSAL_COINS
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.02, (t_len, n)), axis=0))
    opens = np.vstack([np.full((1, n), 100.0), close[:-1]])
    signal_values = rng.normal(0.0, 1.0, (t_len, n))
    signal_values[rng.random((t_len, n)) < 0.01] = np.nan
    gone = np.zeros((t_len, n), dtype=bool)
    gone[:40, 2] = True
    gone[200:203, 1] = True
    gone[400, 1] = True
    gone[455:458, 1] = True
    columns: dict[str, np.ndarray] = {"dayTime": (CAUSAL_START_DAY + np.arange(t_len, dtype=np.int64)) * DAY_MS}
    for i in range(n):
        high = np.maximum(opens[:, i], close[:, i]) * 1.01
        low = np.minimum(opens[:, i], close[:, i]) * 0.99
        for name, values in (("open", opens[:, i]), ("high", high), ("low", low), ("close", close[:, i])):
            columns[f"{name}_{i}"] = np.where(gone[:, i], np.nan, values)
        columns[f"sig_{i}"] = signal_values[:, i]
    return pd.DataFrame(columns)


def _single_causal_columns(frame: pd.DataFrame) -> pd.DataFrame:
    """What the single-coin part knows on each day of the frame, for `causality.check_causal`.

    The panel is cut from the wide frame (a coin-day whose four prices are not all finite and positive is a missing
    bar, as in `x1_cells`: the check alters later rows into such values). The signal is the one column of a stand-in
    `Scores`, and for each of the two cells of `SINGLE_CAUSAL_CELLS` (follow at delay 0, fade at delay 1) the rows are
    run through `c1m_single.single_states` and `c1m_single.line_from_states` (episodes, trades, the per bar returns)
    exactly as a real line is. Columns, per cell and coin i: `<cell>_state_i` (the state of the day, no lag),
    `<cell>_pos_i` (the position held over the day, which depends on the states of earlier days only, NaN with no
    bar) and `<cell>_gross_i`, `<cell>_cost_i`, `<cell>_net_i`. The last three are the coin's figures of the bar of
    the day, reported on the day of the NEXT bar of the coin: the figure of a bar is its position times the return
    from its open to the open of the next bar, so the first row that holds everything it needs is the row of that next
    bar (NaN before it and on a day with no bar).
    """
    # CHOICE: the per bar figures are reported on the day of the coin's next bar (the lag X1's case uses for its daily
    # figures, here per coin because a coin can miss days), and the state and the position are not lagged.
    n = SINGLE_CAUSAL_COINS
    days = frame["dayTime"].to_numpy(dtype=np.int64)
    symbols = tuple(f"C{i}USDT" for i in range(n))
    raw = {
        name: np.column_stack([frame[f"{name}_{i}"].to_numpy(dtype=np.float64) for i in range(n)])
        for name in ("open", "high", "low", "close")
    }
    valid = np.ones((len(days), n), dtype=bool)
    for values in raw.values():
        with np.errstate(invalid="ignore"):
            valid &= np.isfinite(values) & (values > 0.0)

    def keep(values: np.ndarray, fill: float | None = None) -> np.ndarray:
        return np.where(valid, values if fill is None else fill, np.nan)

    panel = book.Panel(
        days=days,
        symbols=symbols,
        open=keep(raw["open"]),
        high=keep(raw["high"]),
        low=keep(raw["low"]),
        close=keep(raw["close"]),
        volume=keep(raw["open"], 1_000.0),
        quote_volume=keep(raw["open"], 1_000_000.0),
    )
    segment = c1m_single.prepare_segment(panel, dict.fromkeys(symbols), dict.fromkeys(symbols, SINGLE_CAUSAL_COST))
    length = SINGLE_CAUSAL_CELLS[0][1].L
    name = SINGLE_CAUSAL_CELLS[0][1].signal
    signal_matrix = np.column_stack([frame[f"sig_{i}"].to_numpy(dtype=np.float64) for i in range(n)])
    scores = feat.Scores(MappingProxyType({(name, length): signal_matrix}), np.zeros(n, dtype=np.int64))
    out: dict[str, np.ndarray] = {}
    for tag, cell in SINGLE_CAUSAL_CELLS:
        states = c1m_single.single_states(scores, panel, cell, scores_panel=panel)
        line = c1m_single.line_from_states(segment, f"causal-{tag}", states, cell.delay, cell)
        for i, symbol in enumerate(symbols):
            rows = segment.row_of_day[symbol]
            present = np.flatnonzero(rows >= 0)
            position = np.full(len(days), np.nan, dtype=np.float64)
            position[present] = line.positions[symbol][rows[present]]
            out[f"{tag}_state_{i}"] = states[:, i].astype(np.float64)
            out[f"{tag}_pos_{i}"] = position
            coin = line.daily[line.daily["symbol"] == symbol]
            for figure in ("gross", "cost", "net"):
                reported = np.full(len(days), np.nan, dtype=np.float64)
                reported[present[1:]] = coin[figure].to_numpy(dtype=np.float64)[:-1]
                out[f"{tag}_{figure}_{i}"] = reported
    return pd.DataFrame(out, index=frame.index)


def _metrics_causal_days() -> np.ndarray:
    return (CAUSAL_START_DAY + np.arange(METRICS_CAUSAL_DAYS, dtype=np.int64)) * DAY_MS


def _metrics_causal_frame() -> pd.DataFrame:
    """A frame of 5-minute metrics rows for layer 1: `time`, `openInterest` and the three ratio columns.

    The rows start 1 hour before the first panel day and run on the 5-minute grid, so row `288 * (j + 1)` is the row at
    the cut-off of panel day j. A run of 15 rows before the cut-off of day 6 is missing (the open interest of that day
    is older than 1 hour and so missing), three rows are off the grid, about 2% of the ratios are missing and the
    number of rows is `2 * (288 * (METRICS_CAUSAL_CUT_DAY + 1) + 1)`: the first cut of the look-ahead check (half of the
    rows) ends the frame one row after the cut-off of day `METRICS_CAUSAL_CUT_DAY`.
    """
    rng = np.random.default_rng(CAUSAL_SEED + 2)
    per_day = decl.METRICS_ROWS_PER_DAY
    cut_row = per_day * (METRICS_CAUSAL_CUT_DAY + 1)
    total = 2 * (cut_row + 1)
    gone = np.arange(per_day * 7 - 14, per_day * 7 + 1)
    off_grid = np.array([per_day * 8 + 3, per_day * 8 + 140, per_day * 9 + 77], dtype=np.int64)
    grid_rows = total + len(gone) - len(off_grid)
    start = int(_metrics_causal_days()[0]) - feat.HOUR_MS
    times = start + feat.FIVE_MIN_MS * np.arange(grid_rows, dtype=np.int64)
    times = np.sort(np.concatenate([np.delete(times, gone), times[off_grid] + 7 * 60_000 + 11]))
    if len(times) != total:
        raise ValueError(f"the metrics case frame has {len(times)} rows, expected {total}")
    columns: dict[str, np.ndarray] = {
        "time": times,
        feat.OI_COLUMN: 1_000.0 * np.exp(np.cumsum(rng.normal(0.0, 0.01, total))),
    }
    for column in feat.RATIO_COLUMNS:
        ratio = np.exp(rng.normal(0.0, 0.3, total))
        ratio[rng.random(total) < 0.02] = np.nan
        columns[column] = ratio
    return pd.DataFrame(columns)


def _metrics_causal_columns(frame: pd.DataFrame) -> pd.DataFrame:
    """The daily values of layer 1 of the frame's rows, reported on the rows that have them, for the check.

    `feat.coin_daily_metrics` reads the 5-minute rows of one coin and returns daily values for the panel days. The
    value of panel day j is built from the rows up to its cut-off T(j) = D(j) less `decl.METRICS_LAG_HOURS` hours and
    nothing later. So row r of the output holds the values of the last day whose cut-off is at or before the time of row
    r (NaN before the first cut-off): every one of those rows has been read by then. The cut-offs used here are written
    out from the declaration's lag, not taken from `feat.metrics_cutoffs`, so that a change of the feature builder's
    cut-off is not copied into the case.
    """
    days = _metrics_causal_days()
    daily, _ = feat.coin_daily_metrics(frame, days)
    cutoff = days + DAY_MS - decl.METRICS_LAG_HOURS * feat.HOUR_MS
    at = np.searchsorted(cutoff, frame["time"].to_numpy(dtype=np.int64), side="right") - 1
    seen = at >= 0

    def on_rows(values: np.ndarray) -> np.ndarray:
        out = np.full(len(frame), np.nan, dtype=np.float64)
        out[seen] = np.asarray(values, dtype=np.float64)[at[seen]]
        return out

    out = {"oi": on_rows(daily.oi)}
    for column in feat.RATIO_COLUMNS:
        out[f"lnsum_{column}"] = on_rows(daily.lnsum[column])
        out[f"lncount_{column}"] = on_rows(daily.lncount[column])
    return pd.DataFrame(out, index=frame.index)


def causal_cases(context: Context | None = None) -> list[CausalCase]:
    """The look-ahead cases of the registered run: eleven in all.

    - `c1m-causal-metrics`: layer 1, `feat.coin_daily_metrics` on 5-minute rows (the windows `(T - 1 day, T]` and the
      1-hour age of the open interest), a row of a later day or after the cut-off of a day never changes that day.
    - `c1m-causal-scores`: layer 2, `feat.scores_from_daily` on a wide frame of daily inputs (a score at row t must not
      change when later rows are removed or altered).
    - `c1m-causal-single`: the single-coin part, `c1m_single.single_states` (the percentile bands of the previous 365
      values) and `c1m_single.line_from_states` (episodes, trades, per bar figures) for a follow cell at delay 0 and a
      fade cell at delay 1, on a stand-in `Scores` with a late listing and missing bars.
    - the eight cases of `x1_cells.causal_cases()`: the book engine that `c1m_cells` calls (ranks, targets, series).

    # CHOICE: the book cases are X1's, on X1's three signals (`ret`, `res`, `high`): `c1m_cells` reuses the same book
    # code (`book.target_weights`, `book.build_series`, the ranks) and adds only the score source and the carrier cell,
    # which the layer 2 case covers. The check alters later rows by scaling and shifting them, which can turn a price
    # non-positive: the code reads such a value as missing, as it does a real missing bar. Three limits. A look-ahead
    # that only real bars trigger is not exercised. A dependence that lies inside one row is not seen: the state of
    # day d is read from the close of day d, so a position over day d that used the state of day d (the close of the
    # day it opens on) is one row of one day and no cut separates it from the row it feeds. And a dependence on a row
    # that no cut separates from the rows it feeds is not seen; the first cut of `c1m-causal-metrics` is placed so that
    # the rows after a cut-off are separated.
    """
    return [
        CausalCase("c1m-causal-metrics", _metrics_causal_columns, _metrics_causal_frame()),
        CausalCase("c1m-causal-scores", _score_columns, _causal_frame()),
        CausalCase("c1m-causal-single", _single_causal_columns, _single_causal_frame()),
        *book_causal_cases(),
    ]


# 5. Results


def cost_text() -> str:
    """The cost model of every line, as the runner records it."""
    tiers = ", ".join(f"{bps:g} bps up to rank {upper}" for upper, bps in costs.SLIPPAGE_TIERS)
    return (
        f"taker fee {decl.FEE * 1e4:g} bps a side plus slippage by volume rank ({tiers}, {decl.TAIL_BPS:g} bps beyond "
        f"rank {costs.SLIPPAGE_TIERS[-1][0]} or unranked; in a book cell the ten signal coins pay the larger of that "
        "tier and their own figure, in a single-coin cell each coin pays its own figure of `sandbox/costs.py`), "
        "funding from every settlement of the pull; book views at tails of "
        f"{decl.VIEW_TAIL_BPS[1]:g} and {decl.VIEW_TAIL_BPS[0]:g} bps"
    )


def _finite_or_none(value: float | None) -> float | None:
    return None if value is None or not math.isfinite(value) else float(value)


def _years(figures: Sequence[Any]) -> tuple[Year, ...]:
    return tuple(Year(year=y.year, n=y.n, gross=y.gross, net=y.net) for y in figures)


def _series_years(days: np.ndarray, gross: np.ndarray, net: np.ndarray) -> tuple[Year, ...]:
    """Per calendar year (UTC) of `days`: the number of days and the sums of gross and net.

    # CHOICE: copy of `c1m_cells._year_figures` (an underscore name is not imported) giving `runner.Year`. A test ties
    # it to the original.
    """
    years = days.astype("datetime64[ms]").astype("datetime64[Y]").astype(np.int64) + 1970
    out: list[Year] = []
    for year in np.unique(years):
        pick = years == year
        out.append(Year(year=int(year), n=int(pick.sum()), gross=float(gross[pick].sum()), net=float(net[pick].sum())))
    return tuple(out)


def _book_to_result(record_id: str, scored: CellResult | ControlResult) -> Result:
    cost = cost_text()
    if scored.status != STATUS_OK:
        note = (
            f"no figure: the series has {scored.n_days} days, fewer than {book.MIN_STAT_DAYS}, "
            "or a constant tested series"
        )
        return Result(record_id=record_id, cost=cost, segments=(Segment(label=BOOK_LABEL),), notes=note)
    if isinstance(scored, ControlResult):
        segment = Segment(
            label=BOOK_LABEL, years=_years(scored.years or ()), gross=scored.gross_sum, net=scored.net_sum
        )
        return Result(record_id=record_id, cost=cost, segments=(segment,))
    extra = {
        "pSign": _finite_or_none(scored.p_sign),
        "tail25Net": _finite_or_none(scored.net_tail25),
        "tail10Net": _finite_or_none(scored.net_tail10),
        "exits": _finite_or_none(scored.exits),
    }
    segment = Segment(
        label=BOOK_LABEL,
        years=_years(scored.years or ()),
        gross=scored.gross_sum,
        net=scored.net_sum,
        observed=scored.observed,
        null_draws=scored.null_draws,
        null_name=BOOK_NULL_NAME,
        extra=extra,
    )
    return Result(record_id=record_id, cost=cost, segments=(segment,))


def _line_segment(line: c1m_single.SingleLine) -> Segment:
    series = line.series
    years = _series_years(series.days, series.gross, series.net)
    if not years:
        return Segment(label=SINGLE_LABEL)
    return Segment(label=SINGLE_LABEL, years=years, gross=line.gross, net=line.net)


def single_extras(result: c1m_single.SingleResult, *, bars: int) -> dict[str, float | None]:
    """The untested figures of a single-coin segment: M1's keys where the line has them, then C1m's.

    `pSign` is the p-value against the second null (the key `scan.item_5` reads), `nullsDisagree` is 1.0 where exactly
    one of `p` and `pSign` is at or below `SIGNIFICANCE`. `bars`, `trades`, `openAtEnd`, `meanNetPerTrade`,
    `fundingCovered`, `fundingUncovered` and `fundingUncoveredAtChange` are M1's names. `fundingPaidPerTrade`,
    `netExFunding`, `funding` and `zeroExposure` are C1m's (the funding the rule paid or collected, and the runs that
    were no trade because entry and exit fall on one open).
    """
    line = result.line
    disagree = (result.p <= SIGNIFICANCE) != (result.p_sign <= SIGNIFICANCE)
    return {
        "pSign": _finite_or_none(result.p_sign),
        "nullsDisagree": float(disagree),
        "bars": float(bars),
        "trades": float(line.n_trades),
        "openAtEnd": float(line.open_at_end),
        "meanNetPerTrade": _finite_or_none(line.mean_net_per_trade),
        "fundingCovered": float(line.covered),
        "fundingUncovered": float(line.uncovered),
        "fundingUncoveredAtChange": float(line.uncovered_at_change),
        "fundingPaidPerTrade": _finite_or_none(line.funding_paid_per_trade),
        "netExFunding": _finite_or_none(line.net_ex_funding),
        "funding": _finite_or_none(line.funding),
        "zeroExposure": float(line.zero_exposure),
    }


def to_result(
    record_id: str,
    scored: CellResult | ControlResult | c1m_single.SingleResult | c1m_single.SingleLine,
    *,
    bars: int = 0,
) -> Result:
    """The runner's `Result` of one scored line.

    A book line (`CellResult`) has the segment `book`: the observed tested t, its bootstrap draws (finite, so that the
    runner's p equals the engine's) and the extras `pSign`, `tail25Net`, `tail10Net` and `exits`. A book control has its
    raw sums and years and no null. A single-coin line (`SingleResult`) has the segment `perp` (the label the scan's M1
    path reads), the observed mean net log return per bar, the draws of `joint-block-shuffle`, and the extras of
    `single_extras` (`pSign` is the p-value against `joint-sign-flip`). The single-coin baseline (`SingleLine`) has its
    sums and years and no null. A line with no figure has a segment with no years and every figure None. `bars` is the
    number of bar rows of the single-coin segment, for the extra of that name.
    """
    if isinstance(scored, (CellResult, ControlResult)):
        return _book_to_result(record_id, scored)
    cost = cost_text()
    if isinstance(scored, c1m_single.SingleLine):
        return Result(record_id=record_id, cost=cost, segments=(_line_segment(scored),))
    base = _line_segment(scored.line)
    if not base.years:
        return Result(record_id=record_id, cost=cost, segments=(base,), notes="no figure: the series holds no day")
    segment = replace(
        base,
        observed=scored.observed,
        null_draws=scored.null_draws,
        null_name=SINGLE_NULL_NAME,
        extra=single_extras(scored, bars=bars),
    )
    return Result(record_id=record_id, cost=cost, segments=(segment,))


# 6. Scoring


def score_book_part(
    market: C1mMarket,
    book_lines: Sequence[decl.C1mCell],
    book_controls: Sequence[str],
    *,
    module_seed: int,
    sign_seed: int,
    workers: int,
    draws: int,
    sign_draws: int,
) -> list[CellResult | ControlResult]:
    """The book lines, then the book controls, scored on the universe's panel with the market's scores.

    `scores_panel` is the market's `inputs.panel`, the panel the scores were built on, and the engine compares it with
    the universe's panel (spec correction 6e: the guard is the caller's word). A market whose inputs sit on another
    panel is refused with a ValueError.
    """
    prep = c1m_cells.prepare_c1m(
        market.universe.panel, market.universe.funding, market.scores, scores_panel=market.inputs.panel
    )
    return c1m_cells.score_all(
        prep,
        book_lines,
        book_controls,
        module_seed=module_seed,
        sign_seed=sign_seed,
        workers=workers,
        draws=draws,
        sign_draws=sign_draws,
    )


def single_segment(market: C1mMarket) -> c1m_single.Segment:
    """The segment of the ten signal coins: their sub-panel cut from the universe's panel, their funding frames and the
    cost per side of `sandbox/costs.py` (M1's)."""
    panel = signal_panel(market.universe.panel)
    return c1m_single.prepare_segment(panel, {s: market.universe.funding.get(s) for s in panel.symbols})


def score_single_part(
    market: C1mMarket,
    single_lines: Sequence[decl.C1mSingleCell],
    *,
    with_baseline: bool,
    module_seed: int,
    draws: int,
) -> tuple[list[c1m_single.SingleResult], c1m_single.SingleLine | None, c1m_single.Segment]:
    """The single-coin lines on the real inputs and their two nulls, the baseline line, and the segment they ran on.

    `scores_panel` is the panel of `market.signal_inputs`, the sub-panel the single-coin scores were built on, and the
    segment's panel is cut anew from the universe's panel: a market whose signal inputs sit on another panel is refused
    with a ValueError by `c1m_single`.
    """
    segment = single_segment(market)
    results = (
        c1m_single.score_single_cells(
            segment,
            market.signal_scores,
            single_lines,
            scores_panel=market.signal_inputs.panel,
            draws=draws,
            module_seed=module_seed,
        )
        if single_lines
        else []
    )
    baseline = c1m_single.baseline_line(segment) if with_baseline else None
    return results, baseline, segment


# 7. Report sections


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


def _declaration_section(declaration: decl.Declaration, digest: str) -> str:
    counts = declaration.counts
    rows = [
        ("declaration hash", digest),
        ("book cells (delay 0)", counts["bookCells"]),
        ("single-coin cells (delay 0)", counts["singleCells"]),
        ("cells (delay 0)", counts["cells"]),
        ("trial lines (charged)", counts["trialLines"]),
        ("controls", counts["controls"]),
        ("charged in all", counts["charged"]),
        ("module seed", declaration.module_seed),
        ("sign seed", declaration.sign_seed),
        ("calibration seed", declaration.calibration_seed),
        ("pairs file sha256", declaration.pairs_sha256),
        ("classes file sha256", declaration.classes_sha256),
        ("exchangeInfo sha256", declaration.exchange_info_sha256),
        ("constants source sha256", declaration.constants_source_sha256),
        *((f"fingerprint {name}", sha) for name, sha in sorted(declaration.fingerprints.items())),
        ("code digest", declaration.code_digest),
    ]
    return "## Declaration\n\n" + _md_table(("field", "value"), rows)


def _month_ends(days: np.ndarray) -> tuple[list[str], np.ndarray]:
    """The `YYYY-MM` of every calendar month in the panel and the index of its last panel day."""
    months = days.astype("datetime64[ms]").astype("datetime64[M]")
    uniq, first = np.unique(months, return_index=True)
    last = np.append(first[1:], len(days)) - 1
    return [str(m) for m in uniq], last


def _signal_keys() -> list[tuple[str, int]]:
    return [(name, length) for name in decl.BOOK_SIGNALS for length in decl.BOOK_LOOKBACKS]


def preflight_facts(market: C1mMarket) -> dict[str, Any]:
    """The return-free counts of the preflight, as plain values (counts, dates and symbol names, no price or rate).

    - `months`, `coins`: per universe U, one entry per calendar month of the panel with the number of coins that have a
      volume rank at most U and a bar on the month's last day (`ranked`) and, of them, the number with each signal
      (`signals`, keyed `name-L<length>`).
    - `firstDay`: per signal and universe the first day on which at least `book.MIN_CANDIDATES` coins of the universe
      have a score (None when there is none). A printed fact: no universe or signal is dropped.
    - `fundingGaps`: gaps of Amendment 1 by kind over all coins, `fundingGapCoins` the coins with at least one gap of
      each kind and `coinsWithFundingGap` the coins with any.
    - `metricsRows`, `metricsOffGridRows`, `metricsOffGridTop`: the metrics rows read, the rows dropped as off-grid and
      the `OFF_GRID_TOP` coins with the most of them (count descending, then name).
    - `pairsNoOverlap`: the perps of the panel with a pair and no day on which both the perp and its spot have a bar.
    - `basisBoundDays`, `basisBoundDaysTotal`: per pair the days with no basis because |b| passed the bound of ln 2.
    """
    panel = market.universe.panel
    bar = book.has_bar(panel)
    rank = book.decision_ranks(panel)
    month_names, month_last = _month_ends(panel.days)
    keys = _signal_keys()
    labels = [f"{name}-L{length}" for name, length in keys]
    finite = {key: np.isfinite(feat.signal_matrix(market.scores, *key)) for key in keys}
    day_names = [iso_day(int(d)) for d in panel.days]

    coins: dict[int, list[dict[str, Any]]] = {}
    first_day: dict[str, dict[int, str | None]] = {label: {} for label in labels}
    for U in decl.UNIVERSES:
        member = bar & (rank <= U)
        coins[U] = [
            {
                "month": name,
                "ranked": int(member[d].sum()),
                "signals": {
                    label: int((member[d] & finite[key][d]).sum()) for label, key in zip(labels, keys, strict=True)
                },
            }
            for name, d in zip(month_names, month_last, strict=True)
        ]
        for label, key in zip(labels, keys, strict=True):
            hit = np.flatnonzero((member & finite[key]).sum(axis=1) >= book.MIN_CANDIDATES)
            first_day[label][U] = day_names[int(hit[0])] if len(hit) else None

    gap_totals = dict.fromkeys(("a", "b", "c"), 0)
    gap_coins = dict.fromkeys(("a", "b", "c"), 0)
    coins_with_gap = 0
    for per_kind in market.funding_gaps.values():
        for kind, count in per_kind.items():
            gap_totals[kind] += count
            gap_coins[kind] += int(count > 0)
        coins_with_gap += int(any(per_kind.values()))

    in_panel = [s for s in panel.symbols if s in market.pairs]
    overlap = np.isfinite(market.inputs.spot_close) & bar
    no_overlap = [s for s in in_panel if not overlap[:, panel.symbols.index(s)].any()]
    bound = market.scores.basis_bound_days
    off_grid = sorted(
        ((s, int(n)) for s, n in market.metrics_off_grid.items() if n > 0), key=lambda item: (-item[1], item[0])
    )
    return {
        "months": month_names,
        "coins": coins,
        "labels": labels,
        "firstDay": first_day,
        "fundingGaps": gap_totals,
        "fundingGapCoins": gap_coins,
        "coinsWithFundingGap": coins_with_gap,
        "metricsRows": int(market.metrics_counts["rows"]),
        "metricsOffGridRows": int(market.metrics_counts["offGridRows"]),
        "metricsOffGridTop": off_grid[:OFF_GRID_TOP],
        "pairsNoOverlap": no_overlap,
        "symbolsWithPair": len(in_panel),
        "basisBoundDays": {s: int(bound[j]) for j, s in enumerate(panel.symbols) if bound[j] > 0},
        "basisBoundDaysTotal": int(bound.sum()),
    }


def _preflight_section(market: C1mMarket) -> str:
    """Counts only: what the data can support before anything is scored (`preflight_facts` as tables).

    Per month and universe the coins with a rank and with each signal (read on the month's last day), the first day on
    which each universe and signal holds 10 coins with a score (a printed fact, no universe is dropped; the count is of
    FRESH scores and does not need the stale scores a candidate needs), the funding gaps by kind, the metrics rows
    dropped as off-grid (all and the five coins with most), the pairs of the list with no overlap of perp and spot bars,
    and the days per pair with no basis because of the bound. No price and no return is printed.
    """
    facts = preflight_facts(market)
    panel = market.universe.panel
    counts = market.metrics_counts
    tables: list[str] = []
    for U in decl.UNIVERSES:
        rows = [[entry["month"], entry["ranked"], *entry["signals"].values()] for entry in facts["coins"][U]]
        tables.append(f"Coins with a rank at most {U} on the month's last day, and of them those with each signal:")
        tables.append(_md_table(("month", "coins with a rank", *facts["labels"]), rows))
    first = [[label, *(facts["firstDay"][label][U] or "n/a" for U in decl.UNIVERSES)] for label in facts["labels"]]
    bound_rows = [[s, n] for s, n in facts["basisBoundDays"].items()]
    summary = [
        ("symbols in the panel", len(panel.symbols)),
        ("days in the panel", len(panel.days)),
        ("pairs of the list", len(market.pairs)),
        ("symbols in the panel with a pair", facts["symbolsWithPair"]),
        ("symbols in the panel with no pair", len(panel.symbols) - facts["symbolsWithPair"]),
        ("pairs in the panel with no overlap of perp and spot bars", len(facts["pairsNoOverlap"])),
        ("pairs with a day of no basis because of the bound", len(bound_rows)),
        ("days with no basis because of the bound, all pairs", facts["basisBoundDaysTotal"]),
        *((f"funding gaps kind {kind}", n) for kind, n in sorted(facts["fundingGaps"].items())),
        *((f"coins with a funding gap of kind {kind}", n) for kind, n in sorted(facts["fundingGapCoins"].items())),
        ("coins with a funding gap", facts["coinsWithFundingGap"]),
        ("metrics rows read", counts["rows"]),
        ("metrics rows dropped as off-grid", counts["offGridRows"]),
        ("metrics days of the named locked files treated as missing", counts["lockedDays"]),
        ("named locked files removed from the file list", counts["lockedFilesRemoved"]),
    ]
    return "\n\n".join(
        [
            "## Preflight (return free)",
            "A coin listed or delisted during a day shows one funding gap of kind b or c against the daily reference "
            "bars. This is expected and is not a data defect. Counts only: no price, rate or ratio is printed.",
            _md_table(("field", "value"), summary),
            *tables,
            "First day on which a universe holds 10 coins with a score:",
            _md_table(("signal", *(f"U = {U}" for U in decl.UNIVERSES)), first),
            f"Metrics rows dropped as off-grid, the {OFF_GRID_TOP} coins with the most (none if no coin has one):",
            _md_table(("symbol", "rows"), [[s, n] for s, n in facts["metricsOffGridTop"]])
            if facts["metricsOffGridTop"]
            else "none",
            "Pairs of the panel with no day on which both the perp and the spot have a bar:",
            _md_table(("symbol",), [[s] for s in facts["pairsNoOverlap"]]) if facts["pairsNoOverlap"] else "none",
            "Days per pair with no basis because of the bound of ln 2 (pairs with at least one):",
            _md_table(("symbol", "days"), bound_rows) if bound_rows else "none",
        ]
    )


def _book_cell_table(results: Sequence[CellResult]) -> str:
    rows: list[list[object]] = []
    for r in results:
        if r.status != STATUS_OK:
            rows.append([r.cell_id, "no figure", *([None] * 16)])
            continue
        twin = "n/a" if not r.twin_raw_t else " / ".join(_fmt(v) for v in r.twin_raw_t)
        rows.append(
            [
                r.cell_id,
                r.n_days,
                r.observed,
                r.p,
                r.p_sign,
                r.gross_sum,
                r.net_sum,
                r.turnover,
                r.mean_held,
                r.share_beyond_50,
                r.long_gross,
                r.short_gross,
                r.net_ex_funding_sum,
                r.raw_t,
                twin,
                r.net_tail25,
                r.net_tail10,
                r.exits,
            ]
        )
    headers = (
        "cell",
        "days",
        "observed t",
        "p",
        "pSign",
        "gross sum",
        "net sum",
        "turnover a day",
        "mean held",
        "share beyond rank 50",
        "long gross",
        "short gross",
        "net without funding",
        "raw t",
        "twin raw t",
        "net tail 25",
        "net tail 10",
        "exits",
    )
    return (
        "## Book cells\n\nOne row per charged book line in declaration order (not ranked). Sums are simple sums of "
        "daily returns on capital 1, nothing compounded. `net sum` is after funding and `net without funding` is not. "
        "`exits` is the number of missing-bar exits on the days of the series.\n\n" + _md_table(headers, rows)
    )


def _single_cell_table(results: Sequence[c1m_single.SingleResult]) -> str:
    rows = []
    for r in results:
        line = r.line
        rows.append(
            [
                line.line_id,
                len(line.series.days),
                r.observed,
                r.p,
                r.p_sign,
                line.gross,
                line.net,
                line.net_ex_funding,
                line.funding,
                line.n_trades,
                line.open_at_end,
                line.mean_net_per_trade,
                line.funding_paid_per_trade,
                line.covered,
                line.uncovered,
                line.uncovered_at_change,
            ]
        )
    headers = (
        "cell",
        "days",
        "observed (mean net log return per bar)",
        f"p ({c1m_single.NULL_NAME})",
        f"pSign ({c1m_single.SIGN_NULL_NAME})",
        "gross sum",
        "net sum",
        "net without funding",
        "funding sum",
        "trades",
        "open at end",
        "mean net per trade",
        "funding paid per trade",
        "funding covered",
        "funding uncovered",
        "uncovered at interval change",
    )
    return (
        "## Single-coin cells\n\nOne row per charged single-coin line in declaration order (not ranked), on the ten "
        "signal coins. Sums are simple sums of the rule's daily series (the sum over the coins of 1 / 10 times the "
        "coin's net simple return that day), nothing compounded, and the tested figure is the mean net log return per "
        "bar without funding.\n\n" + _md_table(headers, rows)
    )


def _control_table(book_controls: Sequence[ControlResult], baseline: c1m_single.SingleLine | None) -> str:
    rows: list[list[object]] = [
        [r.control_id, r.status, r.n_days, r.gross_sum, r.net_sum, r.raw_t] for r in book_controls
    ]
    if baseline is not None:
        rows.append([baseline.line_id, "ok", len(baseline.series.days), baseline.gross, baseline.net, None])
    return "## Controls\n\nRaw figures only: no twin, no p.\n\n" + _md_table(
        ("control", "status", "days", "gross sum", "net sum", "raw t"), rows
    )


def _year_table(book_results: Sequence[CellResult], single_results: Sequence[c1m_single.SingleResult]) -> str:
    def totals_of(years_by_line: Sequence[Sequence[Any]]) -> list[list[object]]:
        totals: dict[int, list[float]] = {}
        for years in years_by_line:
            for y in years:
                t = totals.setdefault(y.year, [0.0, 0.0, 0.0, 0.0, 0.0])
                t[0] += 1
                t[1] += y.gross
                t[2] += y.net
                t[3] += 1.0 if y.net > 0.0 else 0.0
                t[4] += y.n
        return [
            [str(year), int(t[0]), t[4] / t[0], t[1] / t[0], t[2] / t[0], int(t[3])]
            for year, t in sorted(totals.items())
        ]

    book_years = [r.years or () for r in book_results if r.cell.delay == 0 and r.status == STATUS_OK]
    single_years = [
        _series_years(r.line.series.days, r.line.series.gross, r.line.series.net)
        for r in single_results
        if r.line.delay == 0
    ]
    headers = ("year", "cells", "mean days", "mean gross sum", "mean net sum", "cells with net > 0")
    return (
        "## Calendar years\n\nOver the delay-0 cells with a figure, per UTC calendar year: the mean of the cells' "
        "gross and net sums in that year and how many cells had a positive net sum. No cell is ranked. The year rows "
        "of every line are in the record tables.\n\nBook cells:\n\n"
        + _md_table(headers, totals_of(book_years))
        + "\n\nSingle-coin cells:\n\n"
        + _md_table(headers, totals_of(single_years))
    )


def _zero_exposure_section(
    single_results: Sequence[c1m_single.SingleResult], baseline: c1m_single.SingleLine | None
) -> str:
    """The runs that were no trade (spec correction 6c), per single-coin line."""
    counted = [(r.line.line_id, r.line.zero_exposure) for r in single_results]
    if baseline is not None:
        counted.append((baseline.line_id, baseline.zero_exposure))
    nonzero = [(name, n) for name, n in counted if n > 0]
    total = sum(n for _, n in counted)
    body = _md_table(("line", "runs with no exposure"), nonzero) if nonzero else "No single-coin line has such a run."
    return (
        "## Zero-exposure runs\n\nA run whose entry and exit fall on the same open (a one-day run followed by a day "
        "with no bar) has no exposure and is no trade: it pays no cost. "
        f"{len(nonzero)} of {len(counted)} single-coin lines have such runs, {total} in all.\n\n{body}"
    )


def _header(declaration: decl.Declaration, digest: str) -> list[str]:
    fingerprints = ", ".join(f"{name} {sha}" for name, sha in sorted(declaration.fingerprints.items()))
    return [
        *HEADER_LINES,
        f"Cost model: {cost_text()}.",
        f"Data fingerprints: {fingerprints}, classes file {declaration.classes_sha256}, list of pairs "
        f"{declaration.pairs_sha256}. Declaration {digest}.",
    ]


# 8. Run


@contextlib.contextmanager
def _sigterm_raises() -> Iterator[None]:
    """Turn a SIGTERM into an exception (`Terminated`) for the life of the block, so that a terminated run unwinds. The
    old handler is restored on the way out. Outside the main thread signals cannot be set, and the block runs with them
    as they are.

    # CHOICE: copy of `x1_cross_section._sigterm_raises` (an underscore name, and this module does not import X1's
    # study). A test sends the same signal through both and compares what they raise and what they restore.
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


class Terminated(SystemExit):
    """The run was ended by SIGTERM. A `SystemExit` with code 143, so that the runner's own `except BaseException`
    logs it and the process ends with that code.

    # CHOICE: copy of `x1_cross_section.Terminated`.
    """


def run(context: Context, planned: list[Planned]) -> StudyOutput:
    """Score every line, map the results and build the report.

    All of the real-data work (reading, scoring, mapping, validation of the results against the plan) happens in the
    order the brief gives: the book part, then the single-coin part. A SIGTERM (while the run is in the main thread)
    ends the run with `Terminated`. The artifacts are brief 31d2: `StudyOutput.artifacts` is empty here.
    """
    with _sigterm_raises():
        return _run(context, planned)


def _result_id(result: CellResult | ControlResult) -> str:
    """The id a book engine gave a result: `cell_id` of a line, `control_id` of a control."""
    return result.cell_id if isinstance(result, CellResult) else result.control_id


def _same_ids(what: str, planned_ids: Sequence[str], got_ids: Sequence[str]) -> None:
    """Refuse results whose ids are not the planned ids at the same positions, naming the first difference."""
    if len(planned_ids) != len(got_ids):
        raise ValueError(f"{what}: {len(got_ids)} results for {len(planned_ids)} planned ids")
    for at, (planned_id, got_id) in enumerate(zip(planned_ids, got_ids, strict=True)):
        if planned_id != got_id:
            raise ValueError(f"{what}: result {at} is {got_id!r}, the plan has {planned_id!r}")


def _run(context: Context, planned: list[Planned]) -> StudyOutput:
    settings = parse_config(context.config)
    declaration, digest = rebuild_declaration(context.paths, context.datasets)
    if digest != settings.declaration_hash:
        raise ConfigError("the declaration hash of the config differs from the rebuilt one")
    line_list, control_list = lines(), controls()
    ids = _line_ids(line_list, control_list)
    if [p.record_id for p in planned] != ids:
        raise ValueError("the planned records are not the lines of the declaration")
    market = _MARKET.pop(_market_key(context), None) or load_market(context.paths)
    if market.universe.classes_sha256 != declaration.classes_sha256:
        raise ConfigError(
            f"the universe was built with the classes file {market.universe.classes_sha256}, "
            f"the declaration names {declaration.classes_sha256}"
        )
    book_lines = [line for line in line_list if isinstance(line, decl.C1mCell)]
    single_lines = [line for line in line_list if isinstance(line, decl.C1mSingleCell)]
    book_controls = [c for c in control_list if c != decl.SINGLE_BASELINE_ID]

    # (a) the book part, (b) the single-coin part. Both read the market's scores and name the panel they were built on.
    book_ids = [decl.line_id(line) for line in book_lines]
    book_scored = score_book_part(
        market,
        book_lines,
        book_controls,
        module_seed=settings.module_seed,
        sign_seed=settings.sign_seed,
        workers=worker_count(),
        draws=NULL_RESAMPLES,
        sign_draws=SIGN_DRAWS,
    )
    single_scored, baseline, segment = score_single_part(
        market,
        single_lines,
        with_baseline=decl.SINGLE_BASELINE_ID in control_list,
        module_seed=settings.module_seed,
        draws=SINGLE_DRAWS,
    )
    n_bars = sum(len(frame) for frame in segment.frames.values())

    # The results are mapped to the plan by position, so each id is checked against the planned one first: a reordering
    # in an engine is a loud error and never transposed figures.
    if len(book_scored) != len(book_lines) + len(book_controls):
        raise ValueError(f"book part: {len(book_scored)} results for {len(book_lines) + len(book_controls)} planned")
    book_line_results = book_scored[: len(book_lines)]
    book_control_results = book_scored[len(book_lines) :]
    _same_ids("book lines", book_ids, [_result_id(r) for r in book_line_results])
    _same_ids("book controls", book_controls, [_result_id(r) for r in book_control_results])
    _same_ids(
        "single-coin lines", [decl.line_id(line) for line in single_lines], [r.line.line_id for r in single_scored]
    )
    if baseline is not None and baseline.line_id != decl.SINGLE_BASELINE_ID:
        raise ValueError(
            f"single-coin baseline: the result is {baseline.line_id!r}, the plan has {decl.SINGLE_BASELINE_ID!r}"
        )
    scored_by_id: dict[str, Any] = dict(zip(book_ids, book_line_results, strict=True))
    scored_by_id.update({r.line.line_id: r for r in single_scored})
    scored_by_id.update(zip(book_controls, book_control_results, strict=True))
    if baseline is not None:
        scored_by_id[decl.SINGLE_BASELINE_ID] = baseline
    results = [to_result(record_id, scored_by_id[record_id], bars=n_bars) for record_id in ids]
    runner.validate_results(planned, results)

    book_results = [r for r in book_line_results if isinstance(r, CellResult)]
    control_results = [r for r in book_control_results if isinstance(r, ControlResult)]
    sections = [
        _declaration_section(declaration, digest),
        _preflight_section(market),
        _book_cell_table(book_results),
        _single_cell_table(single_scored),
        _control_table(control_results, baseline),
        _year_table(book_results, single_scored),
        _zero_exposure_section(single_scored, baseline),
    ]
    # CHOICE: the artifacts (`trades.parquet`, `daily.parquet`, `weights.parquet`, `funding.parquet`,
    # `features.parquet`) and their check are brief 31d2. They plug in here, after the report sections and before the
    # return: write them under a partial name, read them back, check them, rename, and list the names.
    artifacts: list[str] = []
    return StudyOutput(results=results, sections=sections, artifacts=artifacts, header=_header(declaration, digest))


# 9. Preflight command


def run_preflight(config_path: str, write: Callable[[str], None]) -> int:
    """Counts of the declaration, the universe and the data, and the declaration hash for the config. No position, no
    return, no price.

    Returns 1 (after printing everything) when the hash of the config differs from the rebuilt one. The market is
    loaded as `plan` loads it (the four pulls, the locked metrics files never opened, no 1h file), because the counts
    of the signals, the funding gaps, the off-grid metrics rows, the pairs and the basis bound need the metrics and the
    spot pull. They are the lines of `preflight_facts`: `coins U<U> <month> ranked <n> <signal>=<n> ...` per
    universe and month, `firstDayWith10 <signal> U<U>=<day or n/a> ...`, `fundingGaps`, `fundingGapCoins`,
    `coinsWithFundingGap`, `metricsRows`, `metricsOffGridRows`, `metricsOffGridTop <symbol> <rows>`,
    `pairsNoOverlap <n>` and `pairNoOverlap <symbol>`, `basisBoundDays <total>` and `basisBoundPair <symbol> <days>`.
    """
    with open(config_path, encoding="utf-8") as handle:
        config = json.load(handle)
    runner.validate_config(config)
    settings = parse_config(config)
    datasets = runner.fingerprint(config["datasets"])
    paths = {entry["id"]: Path(entry["path"]) for entry in config["datasets"]}
    _, digest = rebuild_declaration(paths, datasets)
    # CHOICE: the command now loads the whole market (it used to load the universe only), because brief 31d1b asks for
    # counts of the signals, the funding gaps, the off-grid metrics rows, the pairs and the basis bound, which need the
    # metrics and the spot pull. The module docstring said it read neither: that sentence is replaced.
    market = load_market(paths)
    universe = market.universe
    facts = preflight_facts(market)
    matches = digest == settings.declaration_hash
    write(f"declaration hash {digest}")
    write(f"config declarationHash {'matches' if matches else 'DIFFERS'}")
    write(f"book_cells {decl.N_BOOK_CELLS}")
    write(f"single_cells {decl.N_SINGLE_CELLS}")
    write(f"cells {decl.N_CELLS}")
    write(f"trial_lines {decl.N_TRIAL_LINES}")
    write(f"controls {decl.N_CONTROLS}")
    write(f"charged {decl.N_CHARGED}")
    for key, value in universe.summary().items():
        write(f"{key} {value}")
    write(f"firstDay {iso_day(int(universe.panel.days[0]))}")
    write(f"explore end {EXPLORE_END}")
    write(f"months {len(facts['months'])}")
    for U in decl.UNIVERSES:
        for entry in facts["coins"][U]:
            signals = " ".join(f"{label}={n}" for label, n in entry["signals"].items())
            write(f"coins U{U} {entry['month']} ranked {entry['ranked']} {signals}")
    for label in facts["labels"]:
        days = " ".join(f"U{U}={facts['firstDay'][label][U] or 'n/a'}" for U in decl.UNIVERSES)
        write(f"firstDayWith10 {label} {days}")
    write(f"fundingGaps {json.dumps(facts['fundingGaps'], sort_keys=True)}")
    write(f"fundingGapCoins {json.dumps(facts['fundingGapCoins'], sort_keys=True)}")
    write(f"coinsWithFundingGap {facts['coinsWithFundingGap']}")
    write(f"metricsRows {facts['metricsRows']}")
    write(f"metricsOffGridRows {facts['metricsOffGridRows']}")
    for symbol, rows in facts["metricsOffGridTop"]:
        write(f"metricsOffGridTop {symbol} {rows}")
    write(f"pairsNoOverlap {len(facts['pairsNoOverlap'])}")
    for symbol in facts["pairsNoOverlap"]:
        write(f"pairNoOverlap {symbol}")
    write(f"basisBoundDays {facts['basisBoundDaysTotal']}")
    for symbol, days_count in facts["basisBoundDays"].items():
        write(f"basisBoundPair {symbol} {days_count}")
    return 0 if matches else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.studies.c1m_carry_positioning")
    parser.add_argument("--preflight", action="store_true", required=True)
    parser.add_argument("--config", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """`--preflight --config FILE`. It does not run the registered study and writes no log.

    Exit 2 for a bad argument or config, 1 when the config's declaration hash differs from the rebuilt one (preflight
    prints everything first).
    """
    args = build_parser().parse_args(argv)
    try:
        return run_preflight(args.config, print)
    except (OSError, ValueError, runner.RunnerError) as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # `-m` runs this file as `__main__`: call the imported module so that one set of classes is in use.
    from sandbox.studies import c1m_carry_positioning

    raise SystemExit(c1m_carry_positioning.main())
