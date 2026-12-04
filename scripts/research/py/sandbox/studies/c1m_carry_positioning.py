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

Artifacts (brief 31d2, spec correction 7). The book lines and the single-coin lines cannot share one `daily.parquet`
(X1's and M1's daily schemas differ), so six files are written, in this order:

- BOOK, X1's schemas byte for byte: `daily.parquet` (every book line with a figure and the book controls),
  `weights.parquet` (with the `book` column) and `funding.parquet` (with the `book` column).
- SINGLE-COIN, M1's schemas byte for byte: `single-daily.parquet` and `single-trades.parquet` (the single-coin lines
  with a figure and the single-coin baseline).
- `features.parquet`: coin, day and one column per signal and window (`<name>_<L>`), the score as used. It is a hashed
  artifact for readers. The scan does NOT need it: the study checks it against the score matrices, nothing reads it.

Each group is written under a `.partial` name, read back and checked, then renamed. `write_artifacts` writes all six
as the last step that can fail, and any failure (a SIGTERM included) removes every partial and final file. The two
family-wide views of X1 (the family-wise share and the label permutation) are not part of this module: the
specification decides later whether C1m has them.

The column `exitSignalIdx` of `single-trades.parquet` (M1's column, written as it comes from `measures.rule_trades`)
is the bar row of the day the exit signal fired. When that day has no bar it holds the run's last in-state row instead
(spec correction 6b). The scan builder does not read it: the scan reads the fills and the series only.

`sandbox.runner` runs the study. Look at the inputs first, from `scripts/research/py`. `--preflight` prints the counts
of the declaration, of the universe and of the data (per month and universe the coins with a rank and with each
signal, the first day with 10 candidates, the funding gaps by kind, the off-grid metrics rows, the pairs with no
overlap, the days with no basis because of the bound) and the declaration hash that the config must hold, and exits 1
when the config's hash is another. It loads the market as `plan` does (so it reads the metrics and the spot pull,
about as long as `plan`), computes no position and no return, and prints no price:

    python -m sandbox.studies.c1m_carry_positioning --preflight --config CONFIG.json

The environment variable C1M_WORKERS (default 1, at most 6) sets the number of worker processes of the book part. The
config has no key for it, and it changes no result. The registered study itself is only run by the runner.

`--timing` scores a sample of lines on a SYNTHETIC panel of the real panel's shape (it starts on 2017-01-01, so that
2,900 days end before 2025-01-01), writes the six artifacts of the sample into an empty folder, prints the seconds of
each part, the peak memory and the projected size of the six files of the whole run on 1,827 and on 3,000 days, and
deletes the artifacts. It reads no pull and prints no figure of a cell. The daily inputs of layer 2 are built directly
from arrays (open interest, log-ratio sums and counts, spot closes), so the 5-minute rows of layer 1 are not read or
aggregated by it (see `timing_inputs`). Its last line is `PROJECTED_TOTAL_BYTES <n>`, the projection on the real span:

    python -m sandbox.studies.c1m_carry_positioning --timing --out TEMP_DIR [--lines N] [--days D] [--coins C]
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import re
import resource
import signal
import sys
import threading
import time
import zipfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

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
from sandbox.atlas import bar_returns
from sandbox.calibrate_x1 import code_digest
from sandbox.causality import CausalCase
from sandbox.checks.c1m_coverage import LOCKED_METRICS_FILES
from sandbox.measures import trade_funding
from sandbox.runlog import MARK
from sandbox.runner import Context, Planned, Result, Segment, StudyOutput, Year
from sandbox.studies.m1_atlas import CONSISTENCY_ABS_TOL, CONSISTENCY_REL_TOL
from sandbox.studies.m1_atlas import DAILY_SCHEMA as SINGLE_DAILY_SCHEMA
from sandbox.studies.m1_atlas import TRADES_SCHEMA as SINGLE_TRADES_SCHEMA
from sandbox.studies.x1_cross_section import DAILY_SCHEMA as BOOK_DAILY_SCHEMA
from sandbox.studies.x1_cross_section import FUNDING_SCHEMA as BOOK_FUNDING_SCHEMA
from sandbox.studies.x1_cross_section import WEIGHTS_SCHEMA as BOOK_WEIGHTS_SCHEMA
from sandbox.studies.x1_cross_section import ArtifactReport, BookRows, CheckSummary
from sandbox.studies.x1_cross_section import expected_books as x1_expected_books
from sandbox.x1_cells import MAX_WORKERS, STATUS_OK, CellResult, ControlResult, Prepared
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
# CHOICE: M1's SIGNIFICANCE (the level at which `nullsDisagree` is set). Copied, not imported: the imports from
# `sandbox.studies` are the schemas and the public classes of the artifact section, and a helper or a constant stays a
# copy. A test ties it to M1's.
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

# The artifacts (brief 31d2, spec correction 7). The three book names are X1's (a test ties them), the two single-coin
# names and the features name are C1m's own, because the two kinds of line cannot share one `daily.parquet`.
DAILY_FILE = "daily.parquet"
WEIGHTS_FILE = "weights.parquet"
FUNDING_FILE = "funding.parquet"
SINGLE_DAILY_FILE = "single-daily.parquet"
SINGLE_TRADES_FILE = "single-trades.parquet"
FEATURES_FILE = "features.parquet"
BOOK_FILES = (DAILY_FILE, WEIGHTS_FILE, FUNDING_FILE)
SINGLE_FILES = (SINGLE_DAILY_FILE, SINGLE_TRADES_FILE)
ARTIFACT_FILES = (*BOOK_FILES, *SINGLE_FILES, FEATURES_FILE)
BOOK_CELL = "cell"  # the `book` value of a cell's own book in weights.parquet and funding.parquet
TWIN_PREFIX = "twin-"  # the `book` value of a twin is `twin-<lag>`, the lags being those of `decl.stale_lags`
PARTIAL_SUFFIX = ".partial"
PARQUET_COMPRESSION = "zstd"
CONSISTENCY_TOL = 1e-12
# CHOICE: copies of X1's constants of the artifact check (`x1_cross_section.PARTIAL_SUFFIX`, `PARQUET_COMPRESSION`,
# `CONSISTENCY_TOL`, `FUNDING_CHECK_STRIDE`, `FUNDING_CHECK_SEED` and `FUNDING_CHECK_LIMIT_SECONDS`, `HOUR_MS`). The
# stride is 1: every line with a figure is checked against the raw settlements of the pull. The timing command prints
# the seconds of that check, scaled to the whole run, and notes it above 300 s (X1 moved to a seeded sample of one line
# in 10 then): the stride stays 1 until the research lead decides, the sample code (`_funding_sample`) is kept, and a
# test ties each constant to X1's.
FUNDING_CHECK_STRIDE = 1
FUNDING_CHECK_SEED = 5_150_707
FUNDING_CHECK_LIMIT_SECONDS = 300
HOUR_MS = feat.HOUR_MS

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
    "ARTIFACT_FILES",
    "BOOK_FILES",
    "FEATURES_FILE",
    "SINGLE_FILES",
    "ArtifactError",
    "ArtifactsReport",
    "C1mMarket",
    "ConfigError",
    "FeaturesReport",
    "Settings",
    "SingleArtifactReport",
    "SingleCheckSummary",
    "Terminated",
    "assemble_market",
    "book_line_rows",
    "book_prepared",
    "build_market",
    "causal_cases",
    "check_book_artifacts",
    "check_features",
    "check_single_artifacts",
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
    "write_artifacts",
    "write_book_artifacts",
    "write_features",
    "write_single_artifacts",
]


class ConfigError(ValueError):
    """The config or the declaration it names is refused."""


class ArtifactError(ValueError):
    """The artifacts do not add up to the figures of the run, or hold something the run may not write."""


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
    prep = book_prepared(market)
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


# 6b. Artifacts (brief 31d2, spec correction 7)


def book_prepared(market: C1mMarket) -> c1m_cells.C1mPrepared:
    """The book part's `C1mPrepared`: X1's prepared panel and the market's scores, with `scores_panel` the panel the
    scores were built on (spec correction 6e: the guard is the caller's word)."""
    return c1m_cells.prepare_c1m(
        market.universe.panel, market.universe.funding, market.scores, scores_panel=market.inputs.panel
    )


def expected_books(line: decl.C1mCell) -> tuple[str, ...]:
    """The `book` values written for a book line: a delay-0 cell holds its own book and its twins (`twin-<lag>`, the
    lags of D14 through the carrier cell), a delay-1 cell its own book. X1's rule (`x1_cross_section.expected_books`) on
    the carrier."""
    return x1_expected_books(decl.carrier(line))


# CHOICE: the helpers below are copies of X1's underscore helpers (`x1_cross_section._growth`, `_funding_dense`,
# `_trade_split`, `_cost_matrix`, `_rows_of`, `_table`, `_daily_table`, `_group_keys`, `_unique_groups`,
# `_bytes_by_cell`, `_same`, `_close`, `_Grid`, `_dense`, `_settlement_funding`, `_refuse_early_rows`,
# `_check_cost_column`, `_rebuild_line`, `_funding_sample`, `_columns`): an underscore name of another module is not
# imported. They differ
# from the originals in one way only: the score of a cell is the C1m matrix and the cell handed to the book is the
# carrier (`decl.carrier`), so no score cache of X1 is read and the id of a line is `decl.line_id`. Tests tie them to
# the originals (`tests/test_sandbox_c1m_artifacts.py`): the three files of the C1m writer equal X1's writer's
# files value for value on a panel where a C1m cell's score is X1's `ret` score, and each helper is called beside its
# original.


def _growth(base: Prepared) -> np.ndarray:
    return 1.0 + np.where(np.isfinite(base.R), base.R, 0.0)


def _funding_dense(base: Prepared, W: np.ndarray) -> np.ndarray:
    """The funding charged per day and coin from the weights alone (the writer's; the check does not use it).

    A settlement at 00:00 UTC of day d is charged on the notional held at the close of day d - 1 (the weight of that day
    times its growth), any other settlement of day d on the weight of day d (study brief, "The book", point 6).
    """
    arriving = np.zeros_like(W)
    arriving[1:] = W[:-1] * _growth(base)[:-1]
    return base.rate_open * arriving + base.rate_intraday * W


def _own_book(base: Prepared, score: np.ndarray, carrier: book.Cell) -> book.Book:
    """The cell's own book, as `book.twin_books` builds it (the twins are not needed here)."""
    fresh = book.restrict(score, book.stale_lags(carrier))
    built = book.run_book(
        base.panel,
        base.R,
        base.last_bar,
        fresh,
        base.rank,
        base.cost50,
        base.rate_open,
        base.rate_intraday,
        H=carrier.H,
        U=carrier.U,
        weights=carrier.weights,
        delay=carrier.delay,
    )
    return book.mirror(built) if carrier.direction == "rev" else built


def _trade_split(base: Prepared, score: np.ndarray, carrier: book.Cell) -> tuple[np.ndarray, np.ndarray]:
    """The notional traded per day and coin split in two: the rebuild trades and the missing-bar exits.

    `book.run_book` only returns their sum (`Book.traded`) and its cost per day, but a rebuild trade pays the cost of
    the decision, `delay` days before the fill, and an exit the cost of the day before it, so for a delay of 1 the
    cost of a coin-day needs the split. This is the tranche accounting of `run_book` for the trades alone, scaled by
    1 / H. The caller refuses a split whose sum differs from `Book.traded` or whose cost differs from `Book.cost`.

    # CHOICE: the loop repeats the trade accounting of `book.run_book` (the book file is certified and not edited here).
    # A drift between the two shows as an `ArtifactError` when the artifacts are written.
    """
    panel = base.panel
    t_len, n_coins = panel.open.shape
    fresh = book.restrict(score, book.stale_lags(carrier))
    bar = book.has_bar(panel)
    target = book.target_weights(fresh, base.rank, bar, U=carrier.U, weights=carrier.weights)
    day_number = panel.days // DAY_MS
    growth = _growth(base)
    rebuilt = np.zeros((t_len, n_coins))
    leaving = np.zeros((t_len, n_coins))
    carried: dict[int, np.ndarray] = {}
    H, delay = carrier.H, carrier.delay
    for t in range(t_len - 1 - delay):
        f = t + 1 + delay
        k = int(day_number[t] % H)
        e = min(f + H - 1, t_len - 1)
        m = e - f + 1
        arriving = carried.pop(k, None)
        goal = np.where(bar[f], target[t], 0.0)
        rebuilt[f] += np.abs(goal) if arriving is None else np.abs(goal - arriving)
        if not goal.any():
            continue
        steps = np.empty((m, n_coins))
        steps[0] = goal
        if m > 1:
            steps[1:] = growth[f:e]
        w = np.cumprod(steps, axis=0)
        left = base.last_bar[f : e + 1]
        if m > 1:
            w[1:][np.logical_or.accumulate(left[:-1], axis=0)] = 0.0
        end_notional = w * growth[f : e + 1]
        exiting = (w != 0.0) & left
        if e == t_len - 1:
            exiting[-1] = False
        if exiting.any():
            leaving[f : e + 1] += np.where(exiting, np.abs(end_notional), 0.0)
        if e < t_len - 1:
            carried[k] = np.where(left[-1], 0.0, end_notional[-1])
    return rebuilt / H, leaving / H


def _cost_matrix(
    base: Prepared, score: np.ndarray, carrier: book.Cell, cell_book: book.Book, line_name: str
) -> np.ndarray:
    """The cost of a side paid per day and coin by the cell's own book (the sum over the coins is `Book.cost`).

    A delay of 0: the traded notional times the cost of the day before the fill (the decision and the exit read the same
    row). A delay of 1: a rebuild trade pays the cost of two days before the fill and an exit that of the day before it.
    """
    c = base.cost50
    cost = np.zeros_like(cell_book.traded)
    if carrier.delay == 0:
        cost[1:] = cell_book.traded[1:] * c[:-1]
    else:
        rebuilt, leaving = _trade_split(base, score, carrier)
        if np.max(np.abs(rebuilt + leaving - cell_book.traded), initial=0.0) > CONSISTENCY_TOL:
            raise ArtifactError(f"{line_name}: the trade split does not add up to the traded notional")
        cost[2:] += rebuilt[2:] * c[:-2]
        cost[1:] += leaving[1:] * c[:-1]
    if np.max(np.abs(cost.sum(axis=1) - cell_book.cost), initial=0.0) > CONSISTENCY_TOL:
        raise ArtifactError(f"{line_name}: the cost per coin does not add up to the cost of the book")
    return cost


def _rows_of(base: Prepared, name: str, built: book.Book, cost_matrix: np.ndarray | None, start: int) -> BookRows:
    """Weights: a row per day and coin with a weight held after the day's open or a notional traded at it, from the day
    before the series starts (the funding of the first day needs the weight held before it). Funding: a row per day of
    the series and coin with a charge. `cost_matrix` None means a book that pays no cost (a twin)."""
    W, traded = built.W, built.traded
    first = max(start - 1, 0)
    day_idx, coin_idx = np.nonzero((W[first:] != 0.0) | (traded[first:] != 0.0))
    day_idx = day_idx + first
    days = base.panel.days
    symbols = np.asarray(base.panel.symbols)
    weights = {
        "day": days[day_idx],
        "symbol": symbols[coin_idx],
        "weight": W[day_idx, coin_idx],
        "traded": traded[day_idx, coin_idx],
        "cost": np.zeros(len(day_idx)) if cost_matrix is None else cost_matrix[day_idx, coin_idx],
    }
    fund = _funding_dense(base, W)
    f_day, f_coin = np.nonzero(fund[start:] != 0.0)
    f_day = f_day + start
    funding = {"day": days[f_day], "symbol": symbols[f_coin], "funding": fund[f_day, f_coin]}
    return BookRows(name, weights, funding)


def book_line_rows(prep: c1m_cells.C1mPrepared, line: decl.C1mCell, result: CellResult) -> list[BookRows]:
    """The books written for one book line with a figure, from the day before its series starts.

    A delay-0 cell: its own book (`book` value `cell`) and every twin book (`twin-<lag>`), as `book.twin_books` builds
    them from the C1m signal matrix through the carrier cell. A delay-1 cell: its own book only. The scan's series
    builder reads these rows: `daily.parquet`'s tested columns of a delay-0 cell come from its cell and twin books
    alone.
    """
    base = prep.base
    carrier = decl.carrier(line)
    score = feat.signal_matrix(prep.scores, line.signal, line.L)
    start = int(result.start or 0)
    name = decl.line_id(line)
    if line.delay == 1:
        own = _own_book(base, score, carrier)
        return [_rows_of(base, BOOK_CELL, own, _cost_matrix(base, score, carrier, own, name), start)]
    own, twins = book.twin_books(
        base.panel,
        base.R,
        base.last_bar,
        score,
        base.rank,
        base.cost50,
        base.rate_open,
        base.rate_intraday,
        cell=carrier,
    )
    out = [_rows_of(base, BOOK_CELL, own, _cost_matrix(base, score, carrier, own, name), start)]
    for lag, twin in zip(book.stale_lags(carrier), twins, strict=True):
        out.append(_rows_of(base, f"{TWIN_PREFIX}{lag}", twin, None, start))
    return out


def _book_table(schema: pa.Schema, line_id: str, book_name: str, columns: Mapping[str, np.ndarray]) -> pa.Table:
    n = len(next(iter(columns.values())))
    data: dict[str, Any] = {}
    for field_ in schema:
        if field_.name == "cell":
            data["cell"] = pa.array([line_id] * n, pa.string())
        elif field_.name == "book":
            data["book"] = pa.array([book_name] * n, pa.string())
        else:
            data[field_.name] = pa.array(columns[field_.name], field_.type)
    return pa.table(data, schema=schema)


def _book_daily_table(line_id: str, scored: CellResult | ControlResult) -> pa.Table:
    n = len(scored.gross)  # type: ignore[arg-type]
    nan = np.full(n, np.nan)
    tested_gross = getattr(scored, "tested_gross", None)
    tested_net = getattr(scored, "tested_net", None)
    columns = {
        "day": scored.days,
        "gross": scored.gross,
        "cost": scored.cost,
        "funding": scored.funding,
        "netExFunding": scored.net_ex_funding,
        "net": scored.net,
        "testedGross": nan if tested_gross is None else tested_gross,
        "testedNet": nan if tested_net is None else tested_net,
        "held": scored.held_per_day,
    }
    table = _book_table(BOOK_DAILY_SCHEMA, line_id, BOOK_CELL, columns)  # type: ignore[arg-type]
    if tested_gross is None:
        # A control has no tested series: the two columns hold nulls and not NaN.
        nulls = pa.nulls(n, pa.float64())
        for name in ("testedGross", "testedNet"):
            table = table.set_column(BOOK_DAILY_SCHEMA.get_field_index(name), name, nulls)
    return table


def _is_written_cell(result: CellResult | ControlResult) -> bool:
    """A cell with a figure, of either delay, has its books in `weights.parquet` and `funding.parquet`."""
    return isinstance(result, CellResult) and result.status == STATUS_OK


def _group_keys(file: pq.ParquetFile, names: Sequence[str]) -> list[tuple[str, ...]]:
    """The values of the key columns of every row group of a file written here (each group holds one value of each)."""
    meta = file.metadata
    columns = [file.schema_arrow.get_field_index(name) for name in names]
    out: list[tuple[str, ...]] = []
    for g in range(meta.num_row_groups):
        key: list[str] = []
        for column in columns:
            stats = meta.row_group(g).column(column).statistics
            if stats is None or stats.min != stats.max:
                raise ArtifactError("a row group must hold exactly one value of each key column")
            key.append(stats.min)
        out.append(tuple(key))
    return out


def _unique_groups(file: pq.ParquetFile, names: Sequence[str], label: str) -> dict[tuple[str, ...], int]:
    """Key of each row group to its index. More than one group for a key is refused."""
    out: dict[tuple[str, ...], int] = {}
    for g, key in enumerate(_group_keys(file, names)):
        if key in out:
            raise ArtifactError(f"{label}: more than one row group for {key}")
        out[key] = g
    return out


def _bytes_by_cell(path: Path) -> dict[str, int]:
    """The compressed bytes of the row groups of a file written here, summed per cell id (one group per book)."""
    file = pq.ParquetFile(path)
    meta = file.metadata
    out: dict[str, int] = {}
    for g, key in enumerate(_group_keys(file, ("cell",))):
        rg = meta.row_group(g)
        out[key[0]] = out.get(key[0], 0) + sum(rg.column(c).total_compressed_size for c in range(rg.num_columns))
    return out


def _marked_schema(schema: pa.Schema) -> pa.Schema:
    return schema.with_metadata({b"mark": MARK.encode("utf-8")})


def _refuse_existing(run_dir: Path, names: Sequence[str]) -> None:
    for name in names:
        for path in (run_dir / name, run_dir / f"{name}{PARTIAL_SUFFIX}"):
            if path.exists():
                raise ArtifactError(f"{path.name} exists already: the artifacts are written once")


def _refuse_sealed_days(days: np.ndarray, where: str) -> None:
    """Refuse a frame that holds a day at or after 2025-01-01 (the sealed span is not written)."""
    if len(days) and int(np.max(days)) >= EXPLORE_END_MS:
        raise ArtifactError(f"{where}: a day lies on or after 2025-01-01, the sealed span is not written")


@dataclass(frozen=True)
class ArtifactsReport:
    """What `write_artifacts` wrote: the report of each group, in the order of the six files."""

    book: ArtifactReport
    single: SingleArtifactReport
    features: FeaturesReport

    @property
    def names(self) -> tuple[str, ...]:
        """The six file names in the order daily, weights, funding, single-daily, single-trades, features."""
        return (*self.book.names, *self.single.names, *self.features.names)


def write_book_artifacts(
    prep: c1m_cells.C1mPrepared,
    funding_frames: Mapping[str, pd.DataFrame],
    cells: Sequence[decl.C1mCell],
    control_list: Sequence[str],
    scored: Sequence[CellResult | ControlResult],
    run_dir: Path,
    *,
    keep: bool = True,
) -> ArtifactReport:
    """Write `daily.parquet` (every book line with a figure, the book controls and the flat baseline),
    `weights.parquet` and `funding.parquet` (the books of every cell with a figure, both delays), once, and check that
    they reproduce the figures of the run. X1's rules (`x1_cross_section.write_artifacts`) with the C1m line ids.

    A delay-0 cell writes its own book (`book` value `cell`) and its twin books (`twin-<lag>`), a delay-1 cell its own
    book, so that the scan can rebuild `testedGross` and `testedNet` of every delay-0 cell and the net of every delay-1
    line from the stored books alone. The controls and the flat baseline write rows in `daily.parquet` only and a line
    with no figure writes nothing. One row group per line in `daily.parquet`, one per cell and book in the other two.
    The weights of a cell are rebuilt from the C1m signal matrix through the carrier cell and its stale lags.

    The files are written under a `.partial` name, read back and checked with `check_book_artifacts` (which needs the
    raw funding frames of the pull), and only then renamed. On any failure (an interrupt or a SIGTERM included) every
    partial file and every final name of the three is removed and the error is raised again. The caller builds every
    section of the report that does not describe the artifacts BEFORE this call: it is the last step that can fail.

    # CHOICE: `daily.parquet` holds the controls too (their `testedGross` and `testedNet` are null), and the flat
    # baseline a row for every day of the panel, as X1's. `funding.parquet` carries a `book` column like
    # `weights.parquet`, because the twin books pay funding too.
    With `keep` false the three files are deleted after the check.
    """
    ids = _line_ids(cells, control_list)
    if len(ids) != len(scored):
        raise ValueError("one result is needed for every line")
    for k, result in enumerate(scored):
        if _result_id(result) != ids[k]:
            raise ValueError(f"result {k} is {_result_id(result)!r}, the line is {ids[k]!r}")
    run_dir.mkdir(parents=True, exist_ok=True)
    _refuse_existing(run_dir, BOOK_FILES)
    for k, result in enumerate(scored):
        if result.status == STATUS_OK:
            _refuse_sealed_days(np.asarray(result.days), ids[k])
    _refuse_sealed_days(prep.panel.days, "the panel")
    partial = {name: run_dir / f"{name}{PARTIAL_SUFFIX}" for name in BOOK_FILES}
    final = {name: run_dir / name for name in BOOK_FILES}
    schemas = {
        DAILY_FILE: _marked_schema(BOOK_DAILY_SCHEMA),
        WEIGHTS_FILE: _marked_schema(BOOK_WEIGHTS_SCHEMA),
        FUNDING_FILE: _marked_schema(BOOK_FUNDING_SCHEMA),
    }
    rows = dict.fromkeys(BOOK_FILES, 0)
    try:
        started = time.perf_counter()
        with (
            pq.ParquetWriter(partial[DAILY_FILE], schemas[DAILY_FILE], compression=PARQUET_COMPRESSION) as daily,
            pq.ParquetWriter(partial[WEIGHTS_FILE], schemas[WEIGHTS_FILE], compression=PARQUET_COMPRESSION) as weights,
            pq.ParquetWriter(partial[FUNDING_FILE], schemas[FUNDING_FILE], compression=PARQUET_COMPRESSION) as funding,
        ):
            for k, result in enumerate(scored):
                if result.status != STATUS_OK:
                    continue
                table = _book_daily_table(ids[k], result)
                daily.write_table(table)
                rows[DAILY_FILE] += table.num_rows
                if k < len(cells) and _is_written_cell(result):
                    for part in book_line_rows(prep, cells[k], result):  # type: ignore[arg-type]
                        if len(part.weights["day"]):
                            wt = _book_table(BOOK_WEIGHTS_SCHEMA, ids[k], part.book, part.weights)
                            weights.write_table(wt)
                            rows[WEIGHTS_FILE] += wt.num_rows
                        if len(part.funding["day"]):
                            ft = _book_table(BOOK_FUNDING_SCHEMA, ids[k], part.book, part.funding)
                            funding.write_table(ft)
                            rows[FUNDING_FILE] += ft.num_rows
        write_seconds = time.perf_counter() - started
        started = time.perf_counter()
        summary = check_book_artifacts(
            prep,
            funding_frames,
            cells,
            control_list,
            scored,
            partial[DAILY_FILE],
            partial[WEIGHTS_FILE],
            partial[FUNDING_FILE],
        )
        check_seconds = time.perf_counter() - started
        report = ArtifactReport(
            names=BOOK_FILES,
            rows=rows,
            weights_bytes=_bytes_by_cell(partial[WEIGHTS_FILE]) if rows[WEIGHTS_FILE] else {},
            funding_bytes=_bytes_by_cell(partial[FUNDING_FILE]) if rows[FUNDING_FILE] else {},
            daily_bytes=partial[DAILY_FILE].stat().st_size,
            file_bytes={name: partial[name].stat().st_size for name in BOOK_FILES},
            check=summary,
            write_seconds=write_seconds,
            check_seconds=check_seconds,
        )
        if keep:
            # CHOICE: the three renames cannot be one step of the operating system. Any failure from here on removes
            # all three final names, whether or not the rename of each had happened (an interrupt can land between a
            # rename and the bookkeeping of it): their absence was checked at entry and the run folder is unique to this
            # run, so every final file that exists then is this call's.
            for name in BOOK_FILES:
                partial[name].rename(final[name])
        else:
            for name in BOOK_FILES:
                partial[name].unlink()
        return report
    except BaseException:
        for path in (*partial.values(), *final.values()):
            path.unlink(missing_ok=True)
        raise


# 6c. The consistency check of the book files


def _same(a: np.ndarray, b: np.ndarray) -> bool:
    return bool(np.array_equal(a, b, equal_nan=True))


def _close(a: np.ndarray, b: np.ndarray) -> bool:
    return a.shape == b.shape and bool(np.all(np.abs(a - b) <= CONSISTENCY_TOL))


@dataclass(frozen=True)
class _Grid:
    """The panel's day grid and coin index, to turn stored rows back into (day, coin) arrays."""

    day0: int
    shape: tuple[int, int]
    coins: pd.Index


def _dense(
    grid: _Grid, columns: Mapping[str, np.ndarray] | None, names: Sequence[str], where: str
) -> dict[str, np.ndarray]:
    """Stored rows (columns `day`, `symbol` and `names`) as arrays of the panel's shape. No group means no row."""
    out = {name: np.zeros(grid.shape) for name in names}
    if columns is None or len(columns["day"]) == 0:
        return out
    t_len, n_coins = grid.shape
    offset = np.asarray(columns["day"], dtype=np.int64) - grid.day0
    coin = grid.coins.get_indexer(columns["symbol"])
    if (coin < 0).any() or (offset % DAY_MS != 0).any() or (offset < 0).any() or (offset >= t_len * DAY_MS).any():
        raise ArtifactError(f"{where}: a row names a coin or a day outside the panel")
    day = offset // DAY_MS
    flat = day * n_coins + coin
    if len(np.unique(flat)) != len(flat):
        raise ArtifactError(f"{where}: a coin and day appear twice")
    for name in names:
        out[name][day, coin] = columns[name]
    return out


def _settlement_funding(base: Prepared, frames: Mapping[str, pd.DataFrame], W: np.ndarray, start: int) -> np.ndarray:
    """The funding of a book per day and coin from the RAW settlements of the pull, written apart from the writer's.

    Each settlement time is rounded to the hour as the engine rounds it. One at 00:00 UTC of day d is charged on the
    previous day's weight times its growth, any other on the weight of its own day, a long paying a positive rate. A
    settlement outside the panel's days is ignored. Coins the book never holds are skipped (their funding is zero).
    """
    t_len = W.shape[0]
    day0 = int(base.panel.days[0])
    growth = _growth(base)
    out = np.zeros_like(W)
    for j in np.flatnonzero((W != 0.0).any(axis=0)):
        frame = frames.get(base.panel.symbols[j])
        if frame is None or len(frame) == 0:
            continue
        times = np.asarray(frame["time"]).astype(np.int64)
        rates = np.asarray(frame["rate"], dtype=np.float64)
        rel = (times + HOUR_MS // 2) // HOUR_MS * HOUR_MS - day0
        day = rel // DAY_MS
        inside = (day >= 0) & (day < t_len)
        rel, day, rates = rel[inside], day[inside], rates[inside]
        previous = np.zeros(t_len)
        previous[1:] = W[:-1, j] * growth[:-1, j]
        notional = np.where(rel % DAY_MS == 0, previous[day], W[day, j])
        out[:, j] = np.bincount(day, weights=rates * notional, minlength=t_len)
    return out[start:]


def _refuse_early_rows(
    grid: _Grid, columns: Mapping[str, np.ndarray] | None, first_index: int, where: str, what: str
) -> None:
    """Refuse a stored row dated before the panel index `first_index` (the line's weights are written from the day
    before its series starts, its funding from its first day: an earlier row is not a row of this line)."""
    if columns is None or len(columns["day"]) == 0:
        return
    limit = grid.day0 + max(first_index, 0) * DAY_MS
    if int(np.min(columns["day"])) < limit:
        raise ArtifactError(f"{where}: a {what} row lies before the first day this line stores it")


def _check_cost_column(
    base: Prepared, delay: int, name: str, traded: np.ndarray, cost_col: np.ndarray, where: str
) -> None:
    """A twin pays no cost. A delay-0 cell's cost column is its traded notional times the cost of the day before the
    fill. A delay-1 cell's lies between that notional times the cost of one day before and of two days before the fill
    (the split of rebuild trades and exits is the writer's, and the sum over coins is checked by the rebuilt net)."""
    c = base.cost50
    if name != BOOK_CELL:
        if np.any(cost_col != 0.0):
            raise ArtifactError(f"{where}: the cost column of a twin book must be zero")
        return
    newer = np.zeros_like(c)
    newer[1:] = c[:-1]
    if delay == 0:
        if not _close(cost_col, traded * newer):
            raise ArtifactError(f"{where}: the cost column is not the traded notional times the cost of a side")
        return
    older = np.zeros_like(c)
    older[2:] = c[:-2]
    older[1] = c[0]
    low = traded * np.minimum(newer, older) - CONSISTENCY_TOL
    high = traded * np.maximum(newer, older) + CONSISTENCY_TOL
    if np.any(cost_col < low) or np.any(cost_col > high):
        raise ArtifactError(f"{where}: the cost column is outside what the cost of a side allows")


def _rebuild_line(
    base: Prepared,
    frames: Mapping[str, pd.DataFrame],
    grid: _Grid,
    line: decl.C1mCell,
    result: CellResult,
    daily: Mapping[str, np.ndarray],
    parts: Mapping[str, tuple[Mapping[str, np.ndarray] | None, Mapping[str, np.ndarray] | None]],
    *,
    settlements: bool,
    daily_name: str,
) -> int:
    """Rebuild one cell's series from its stored books through `book.build_series` and compare with `daily.parquet`.

    Every book (the cell's own, and for a delay-0 cell each twin) is rebuilt from its stored weights, traded notional,
    cost and funding rows: gross is the sum of weight times the day's return, cost and funding the sums of their
    columns. The series starts on `result.start`. Gross, cost, funding, `netExFunding`, net and the coins held must
    equal the daily columns within 1e-12, and for a delay-0 cell so must `testedGross` and `testedNet` (the twin books
    are stored; the twins of a delay-1 line are not, so its tested columns are only compared with the result). With
    `settlements` the funding rows of every book must also equal the funding re-derived from the raw settlements.
    Returns the number of books rebuilt.
    """
    line_id = result.cell_id
    t_len = grid.shape[0]
    start = int(result.start)  # type: ignore[arg-type]
    r_fill = np.where(np.isfinite(base.R), base.R, 0.0)
    names = expected_books(line)
    built: dict[str, book.Book] = {}
    for name in names:
        w_cols, f_cols = parts[name]
        where = f"{line_id} {name}"
        _refuse_early_rows(grid, w_cols, start - 1, where, "weights")
        _refuse_early_rows(grid, f_cols, start, where, "funding")
        w = _dense(grid, w_cols, ("weight", "traded", "cost"), where)
        f = _dense(grid, f_cols, ("funding",), where)
        W, traded, cost_col, fund = w["weight"], w["traded"], w["cost"], f["funding"]
        _check_cost_column(base, line.delay, name, traded, cost_col, where)
        if settlements and not _close(fund[start:], _settlement_funding(base, frames, W, start)):
            raise ArtifactError(f"{where}: the funding differs from the funding of the settlements of the pull")
        built[name] = book.Book(
            gross=(W * r_fill).sum(axis=1),
            cost=cost_col.sum(axis=1),
            funding=fund.sum(axis=1),
            W=W,
            traded=traded,
            exits=np.zeros(t_len, dtype=np.int64),
            first_invested=start,
        )
    series = book.build_series(built[BOOK_CELL], tuple(built[n] for n in names[1:]), start=start)
    pairs = [
        ("gross", series.gross),
        ("cost", series.cost),
        ("funding", series.funding),
        ("netExFunding", series.net_ex_funding),
        ("net", series.net),
    ]
    if line.delay == 0:
        pairs += [("testedGross", series.tested_gross), ("testedNet", series.tested_net)]
    for name, rebuilt in pairs:
        if not _close(np.asarray(rebuilt), np.asarray(daily[name])):
            raise ArtifactError(f"{line_id}: the {name} rebuilt from the stored books differs from {daily_name}")
    if not np.array_equal(series.held_per_day, daily["held"]):
        raise ArtifactError(f"{line_id}: the coins held rebuilt from the stored books differ from {daily_name}")
    return len(names)


def _funding_sample(cell_ids: Sequence[str], stride: int, seed: int) -> set[str]:
    """The lines whose books are checked against the raw settlements: all when the stride is 1, else a seeded sample of
    one line in `stride` (at least one)."""
    if stride <= 1 or not cell_ids:
        return set(cell_ids)
    rng = np.random.default_rng(seed)
    picked = rng.choice(len(cell_ids), size=max(1, math.ceil(len(cell_ids) / stride)), replace=False)
    return {cell_ids[int(i)] for i in picked}


def _group_columns(file: pq.ParquetFile, group: int | None, names: Sequence[str]) -> dict[str, np.ndarray] | None:
    if group is None:
        return None
    table = file.read_row_group(group)
    out = {name: table.column(name).to_numpy() for name in names if name != "symbol"}
    out["symbol"] = np.asarray(table.column("symbol").to_pandas())
    return out


BOOK_DAILY_COLUMNS = ("day", "gross", "cost", "funding", "netExFunding", "net", "held")


def _check_schema(file: pq.ParquetFile, schema: pa.Schema, name: str) -> None:
    """The file's columns and types are the expected schema's, in its order."""
    if not file.schema_arrow.remove_metadata().equals(schema):
        raise ArtifactError(f"{name}: the columns or their types differ from the expected schema")


def check_book_artifacts(
    prep: c1m_cells.C1mPrepared,
    funding_frames: Mapping[str, pd.DataFrame],
    cells: Sequence[decl.C1mCell],
    control_list: Sequence[str],
    scored: Sequence[CellResult | ControlResult],
    daily_path: Path,
    weights_path: Path,
    funding_path: Path,
) -> CheckSummary:
    """Read the three book files back and refuse (ArtifactError) anything they do not reproduce.

    Groups: `daily.parquet` holds exactly one row group for every line with a figure, a planned line and no other, and
    `weights.parquet` and `funding.parquet` at most one per cell and book of a cell with a figure (a missing group is an
    empty book, which the rebuild then tests). A duplicate group, an id that is not a planned line, a control or a line
    with no figure in the weights, and a book that the cell does not write are refused.

    Lines: the rows of every line must equal the arrays of its result exactly, and `netExFunding` and `net` must be
    gross less cost, less funding (within 1e-12). Every cell with a figure is rebuilt from its stored books with
    `_rebuild_line` (the delay-0 cells' tested columns from their twin books too), and a delay-1 line must start on the
    day of its delay-0 line. The funding rows of every book are re-derived from the raw settlements of the pull for
    every line (`FUNDING_CHECK_STRIDE` 1) or a seeded sample of one in the stride.

    What this check does NOT do: it does not re-derive the stored weights from the scores (`run_book` of the restricted
    `signal_matrix`). An error shared by the scorer and the writer, in `decl.carrier` or in `signal_matrix` say, is the
    declaration tests' job (and `features.parquet` lets a reader re-derive the scores). A drift between the writer and
    the scorer is caught another way: the series rebuilt from the stored books must equal the arrays of the result,
    which the scorer made by a separate path (`c1m_cells.score_book_cell`).
    """
    ids = _line_ids(cells, control_list)
    if len(ids) != len(scored):
        raise ValueError("one result is needed for every line")
    n_cells = len(cells)
    base = prep.base
    panel = base.panel
    grid = _Grid(day0=int(panel.days[0]), shape=panel.open.shape, coins=pd.Index(panel.symbols))
    daily_file = pq.ParquetFile(daily_path)
    w_file = pq.ParquetFile(weights_path)
    f_file = pq.ParquetFile(funding_path)
    for file, schema, path in (
        (daily_file, BOOK_DAILY_SCHEMA, daily_path),
        (w_file, BOOK_WEIGHTS_SCHEMA, weights_path),
        (f_file, BOOK_FUNDING_SCHEMA, funding_path),
    ):
        _check_schema(file, schema, path.name)
    planned = set(ids)
    with_figure = {ids[k] for k, r in enumerate(scored) if r.status == STATUS_OK}
    written = {ids[k]: cells[k] for k in range(n_cells) if _is_written_cell(scored[k])}
    d_groups = _unique_groups(daily_file, ("cell",), daily_path.name)
    w_groups = _unique_groups(w_file, ("cell", "book"), weights_path.name)
    f_groups = _unique_groups(f_file, ("cell", "book"), funding_path.name)
    for (line_id,) in d_groups:
        if line_id not in planned:
            raise ArtifactError(f"{daily_path.name}: rows for {line_id}, which is not a planned line")
        if line_id not in with_figure:
            raise ArtifactError(f"{line_id} has no figure but has rows in {daily_path.name}")
    for line_id in sorted(with_figure):
        if (line_id,) not in d_groups:
            raise ArtifactError(f"{line_id} has no rows in {daily_path.name}")
    for path, groups in ((weights_path, w_groups), (funding_path, f_groups)):
        for line_id, name in groups:
            if line_id not in planned:
                raise ArtifactError(f"{path.name}: rows for {line_id}, which is not a planned line")
            if line_id not in written:
                raise ArtifactError(f"{path.name}: rows for {line_id}, which is not a cell with a figure")
            if name not in expected_books(written[line_id]):
                raise ArtifactError(f"{path.name}: {line_id} has a group for the book {name}, which it does not write")
    position = {line_id: k for k, line_id in enumerate(ids)}
    sample = _funding_sample([i for i in ids[:n_cells] if i in written], FUNDING_CHECK_STRIDE, FUNDING_CHECK_SEED)
    cells_rebuilt = books_rebuilt = checked = 0
    for k, result in enumerate(scored):
        line_id = ids[k]
        if result.status != STATUS_OK:
            continue
        table = daily_file.read_row_group(d_groups[(line_id,)])
        daily = {name: table.column(name).to_numpy() for name in BOOK_DAILY_COLUMNS}
        _refuse_sealed_days(daily["day"], f"{daily_path.name} {line_id}")
        for name, expected in (
            ("day", result.days),
            ("gross", result.gross),
            ("cost", result.cost),
            ("funding", result.funding),
            ("netExFunding", result.net_ex_funding),
            ("net", result.net),
            ("held", result.held_per_day),
        ):
            if not _same(daily[name], np.asarray(expected)):
                raise ArtifactError(f"{daily_path.name}: column {name} of {line_id} differs from the result")
        for name, attr in (("testedGross", "tested_gross"), ("testedNet", "tested_net")):
            expected = getattr(result, attr, None)
            have = table.column(name).to_numpy()
            if expected is None:
                if table.column(name).null_count != len(have):
                    raise ArtifactError(f"{daily_path.name}: column {name} of control {line_id} must be null")
            else:
                daily[name] = have
                if not _same(have, np.asarray(expected)):
                    raise ArtifactError(f"{daily_path.name}: column {name} of {line_id} differs from the result")
        if not _close(daily["netExFunding"], daily["gross"] - daily["cost"]):
            raise ArtifactError(f"{line_id}: netExFunding is not gross less cost in {daily_path.name}")
        if not _close(daily["net"], daily["gross"] - daily["cost"] - daily["funding"]):
            raise ArtifactError(f"{line_id}: net is not gross less cost less funding in {daily_path.name}")
        if line_id not in written:
            continue
        line = written[line_id]
        if line.delay == 1:
            partner = position.get(decl.line_id(replace(line, delay=0)))
            if partner is not None:
                other = scored[partner]
                if other.status == STATUS_OK and other.start != result.start:  # type: ignore[union-attr]
                    raise ArtifactError(f"{line_id}: a delay-1 line must start on the day of its delay-0 line")
        parts = {
            name: (
                _group_columns(w_file, w_groups.get((line_id, name)), ("day", "symbol", "weight", "traded", "cost")),
                _group_columns(f_file, f_groups.get((line_id, name)), ("day", "symbol", "funding")),
            )
            for name in expected_books(line)
        }
        settlements = line_id in sample
        books_rebuilt += _rebuild_line(
            base,
            funding_frames,
            grid,
            line,
            result,  # type: ignore[arg-type]
            daily,
            parts,
            settlements=settlements,
            daily_name=daily_path.name,
        )
        cells_rebuilt += 1
        checked += 1 if settlements else 0
    return CheckSummary(
        lines=len(with_figure),
        cells_rebuilt=cells_rebuilt,
        books_rebuilt=books_rebuilt,
        funding_stride=FUNDING_CHECK_STRIDE,
        funding_seed=FUNDING_CHECK_SEED,
        funding_cells_checked=checked,
    )


# 6d. The single-coin artifacts: M1's two files


@dataclass(frozen=True)
class SingleCheckSummary:
    """What `check_single_artifacts` verified: counts of lines and rows, and how many trades had their funding
    re-derived from the raw settlements and how many lines were held to the reported net per bar."""

    lines: int
    daily_rows: int
    trade_rows: int
    funding_trades_rederived: int
    observed_checked: int


@dataclass(frozen=True)
class SingleArtifactReport:
    """What `write_single_artifacts` wrote: the names, the rows and bytes of each file and the check."""

    names: tuple[str, ...]
    rows: Mapping[str, int]
    file_bytes: Mapping[str, int]
    check: SingleCheckSummary
    write_seconds: float
    check_seconds: float


def _single_table(frame: pd.DataFrame, schema: pa.Schema, where: str) -> pa.Table:
    """One line's frame as a table of M1's schema: the coins in symbol order, each coin's rows in the frame's order.

    A frame whose columns are not the schema's columns in order is refused. The strings are written as strings, the
    numbers and flags with the schema's types, a NaN as a NaN (`fundingPaid` of an uncovered trade).
    """
    names = [field_.name for field_ in schema]
    if list(frame.columns) != names:
        raise ArtifactError(f"{where}: the columns {list(frame.columns)} are not {names}")
    ordered = frame.sort_values("symbol", kind="stable").reset_index(drop=True)
    columns: dict[str, pa.Array] = {}
    for field_ in schema:
        values = ordered[field_.name]
        if pa.types.is_string(field_.type):
            columns[field_.name] = pa.array(values.astype(object).tolist(), type=pa.string())
        else:
            columns[field_.name] = pa.array(values.to_numpy(), type=field_.type)
    return pa.table(columns, schema=schema)


def _refuse_sealed_single(line: c1m_single.SingleLine) -> None:
    """Refuse a line with a day, an entry or an exit in the sealed span. The exit of a trade marked open at the end is
    the close of the last bar, which is the end instant itself when the last bar is 2024-12-31, so an exit may equal
    `EXPLORE_END_MS` for a trade with `markedOpen` true and for no other trade, and no entry or day may."""
    _refuse_sealed_days(line.daily["day"].to_numpy(dtype=np.int64), f"{line.line_id} daily")
    if len(line.trades_frame):
        _refuse_sealed_days(line.trades_frame["entryTime"].to_numpy(dtype=np.int64), f"{line.line_id} trades")
        exits = line.trades_frame["exitTime"].to_numpy(dtype=np.int64)
        marked = line.trades_frame["markedOpen"].to_numpy(dtype=bool)
        if ((exits > EXPLORE_END_MS) | ((exits == EXPLORE_END_MS) & ~marked)).any():
            raise ArtifactError(f"{line.line_id} trades: an exit lies after 2025-01-01, the sealed span is not written")


def write_single_artifacts(
    segment: c1m_single.Segment,
    lines_scored: Sequence[c1m_single.SingleLine],
    run_dir: Path,
    *,
    keep: bool = True,
    observed: Mapping[str, float] | None = None,
) -> SingleArtifactReport:
    """Write `single-daily.parquet` and `single-trades.parquet` in M1's schemas, once, and check them.

    `lines_scored` are the single-coin lines (`SingleResult.line`, delay 0 and delay 1) and the baseline
    `c1m1-baseline`, in the order they are written. The `recordId` of a row is the line id (`c1m_declaration.line_id`),
    `era` is `perp`, `timeframe` is `1d` and `symbol` the coin, and the rows are those of the line's `daily` and
    `trades_frame` (`c1m_single` builds both with M1's columns and dtypes from `measures.rule_trades`, `net_of_cost`,
    `trade_funding` and `atlas.bar_returns`), the coins in symbol order. One row group per line in each file. A line
    with no daily row has no figure and writes nothing, a line with no trade writes no trade row. `observed` maps a line
    id to the reported mean net log return per bar (`SingleResult.observed`), which the check holds the daily rows to
    (M1's consistency rule).

    # CHOICE: `observed` is an optional keyword the brief's signature does not name: the baseline has no reported
    # figure, and the rows of a line are checked against the trades in any case.
    The trade column `exitSignalIdx` is written as `measures.rule_trades` gives it: the bar row of the day the exit
    signal fired, and when that day has no bar the run's last in-state row (spec correction 6b). The scan builder does
    not read it. The files are written under a `.partial` name, read back and checked with `check_single_artifacts`,
    and only then renamed. On any failure (an interrupt or a SIGTERM included) every partial and final name of the two
    is removed. With `keep` false the files are deleted after the check.
    """
    ids = [line.line_id for line in lines_scored]
    if len(set(ids)) != len(ids):
        raise ValueError("a line appears twice")
    run_dir.mkdir(parents=True, exist_ok=True)
    _refuse_existing(run_dir, SINGLE_FILES)
    for line in lines_scored:
        _refuse_sealed_single(line)
    partial = {name: run_dir / f"{name}{PARTIAL_SUFFIX}" for name in SINGLE_FILES}
    final = {name: run_dir / name for name in SINGLE_FILES}
    rows = dict.fromkeys(SINGLE_FILES, 0)
    try:
        started = time.perf_counter()
        with (
            pq.ParquetWriter(
                partial[SINGLE_DAILY_FILE], _marked_schema(SINGLE_DAILY_SCHEMA), compression=PARQUET_COMPRESSION
            ) as daily,
            pq.ParquetWriter(
                partial[SINGLE_TRADES_FILE], _marked_schema(SINGLE_TRADES_SCHEMA), compression=PARQUET_COMPRESSION
            ) as trades,
        ):
            for line in lines_scored:
                if not len(line.daily):
                    continue
                table = _single_table(line.daily, SINGLE_DAILY_SCHEMA, f"{line.line_id} daily")
                daily.write_table(table)
                rows[SINGLE_DAILY_FILE] += table.num_rows
                if len(line.trades_frame):
                    table = _single_table(line.trades_frame, SINGLE_TRADES_SCHEMA, f"{line.line_id} trades")
                    trades.write_table(table)
                    rows[SINGLE_TRADES_FILE] += table.num_rows
        write_seconds = time.perf_counter() - started
        started = time.perf_counter()
        summary = check_single_artifacts(
            segment, lines_scored, partial[SINGLE_DAILY_FILE], partial[SINGLE_TRADES_FILE], observed=observed
        )
        check_seconds = time.perf_counter() - started
        report = SingleArtifactReport(
            names=SINGLE_FILES,
            rows=rows,
            file_bytes={name: partial[name].stat().st_size for name in SINGLE_FILES},
            check=summary,
            write_seconds=write_seconds,
            check_seconds=check_seconds,
        )
        if keep:
            for name in SINGLE_FILES:
                partial[name].rename(final[name])
        else:
            for name in SINGLE_FILES:
                partial[name].unlink()
        return report
    except BaseException:
        for path in (*partial.values(), *final.values()):
            path.unlink(missing_ok=True)
        raise


def _daily_of(returns: pd.DataFrame) -> pd.DataFrame:
    """One coin's per bar returns summed by the UTC day of the bar's open time, in day order.

    # CHOICE: copy of `c1m_single._daily_of` (itself a copy of M1's), so that the check rebuilds the daily rows from
    # the STORED trades. A test ties it to the original.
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


def _frame_equals(table: pa.Table, frame: pd.DataFrame, schema: pa.Schema, where: str) -> None:
    """Every column of a stored line equals the line's frame (the coins in symbol order) exactly, NaN equal to NaN."""
    ordered = frame.sort_values("symbol", kind="stable").reset_index(drop=True)
    if table.num_rows != len(ordered):
        raise ArtifactError(f"{where}: {table.num_rows} rows, the line has {len(ordered)}")
    for field_ in schema:
        got = table.column(field_.name)
        want = ordered[field_.name]
        if pa.types.is_string(field_.type):
            same = got.to_pylist() == want.astype(object).tolist()
        else:
            same = _same(got.to_numpy(), want.to_numpy())
        if not same:
            raise ArtifactError(f"{where}: column {field_.name} differs from the result")


def _agree(mine: np.ndarray, theirs: np.ndarray) -> bool:
    """Every element pair passes `math.isclose` with M1's tolerances (`CONSISTENCY_REL_TOL`, `CONSISTENCY_ABS_TOL`), the
    rule of M1's `_check_daily` and of the scan: `|a - b| <= max(rel * max(|a|, |b|), abs)` for finite values, or
    `a == b` (two equal infinities are close, an infinity is not close to a finite value). A NaN is never close to
    anything, and shapes that differ are not close.

    # CHOICE: the elementwise vector form of `math.isclose` (the scan's `_agree`, which is private to the scan). A test
    # ties it to `math.isclose` pair by pair. `np.allclose` is not used: it measures against `|b|` alone and adds the
    # absolute tolerance, so it is not the same rule.
    """
    a = np.asarray(mine, dtype=np.float64)
    b = np.asarray(theirs, dtype=np.float64)
    if a.shape != b.shape:
        return False
    bound = np.maximum(CONSISTENCY_REL_TOL * np.maximum(np.abs(a), np.abs(b)), CONSISTENCY_ABS_TOL)
    with np.errstate(invalid="ignore"):
        close = np.isfinite(a) & np.isfinite(b) & (np.abs(a - b) <= bound)
    return bool(np.all((a == b) | close))


def _check_trades_on_bars(segment: c1m_single.Segment, symbol: str, rows: pd.DataFrame, where: str) -> None:
    """Rebuild what a coin's stored trades must say from its bars: the fills, the prices, the gross, and no run without
    exposure (an entry and an exit on the same open, spec correction 6c)."""
    frame = segment.frames[symbol]
    n = len(frame)
    open_time = frame["openTime"].to_numpy(dtype=np.int64)
    opens = frame["open"].to_numpy(dtype=np.float64)
    closes = frame["close"].to_numpy(dtype=np.float64)
    sign = rows["sign"].to_numpy(dtype=np.int64)
    entry = rows["entryIdx"].to_numpy(dtype=np.int64)
    leave = rows["exitIdx"].to_numpy(dtype=np.int64)
    marked = rows["markedOpen"].to_numpy(dtype=bool)
    if len(rows) == 0:
        return
    if not np.isin(sign, (-1, 1)).all():
        raise ArtifactError(f"{where}: a trade has a sign other than +1 or -1")
    if ((entry < 0) | (entry >= n) | (leave < entry) | (leave >= n)).any():
        raise ArtifactError(f"{where}: a trade has a fill row outside the coin's bars")
    if (entry[~marked] == leave[~marked]).any():
        raise ArtifactError(f"{where}: a trade enters and leaves on the same open (a run with no exposure is no trade)")
    if (leave[marked] != n - 1).any():
        raise ArtifactError(f"{where}: a trade marked open at the end must exit on the last bar")
    entry_time = rows["entryTime"].to_numpy(dtype=np.int64)
    exit_time = rows["exitTime"].to_numpy(dtype=np.int64)
    entry_price = rows["entryPrice"].to_numpy(dtype=np.float64)
    exit_price = rows["exitPrice"].to_numpy(dtype=np.float64)
    want_exit_time = np.where(marked, open_time[n - 1] + DAY_MS, open_time[leave])
    want_exit_price = np.where(marked, closes[n - 1], opens[leave])
    if (
        not np.array_equal(entry_time, open_time[entry])
        or not np.array_equal(entry_price, opens[entry])
        or not np.array_equal(exit_time, want_exit_time)
        or not np.array_equal(exit_price, want_exit_price)
    ):
        raise ArtifactError(f"{where}: the fills do not equal the coin's bars at the entry and exit rows")
    gross = rows["gross"].to_numpy(dtype=np.float64)
    if not _agree(gross, sign * np.log(exit_price / entry_price)):
        raise ArtifactError(f"{where}: the gross of a trade is not its sign times the log of exit over entry price")
    _refuse_sealed_days(entry_time, where)
    if int(exit_time.max()) > EXPLORE_END_MS or (exit_time[~marked] >= EXPLORE_END_MS).any():
        raise ArtifactError(f"{where}: an exit lies after 2025-01-01, the sealed span is not written")


def _settled_funding(trades: pd.DataFrame, funding: pd.DataFrame) -> np.ndarray:
    """The funding of each trade from the raw settlements, apart from `measures.trade_funding`: each time rounded to the
    hour, the settlements in (entryTime, exitTime], each charged the trade's sign times its rate."""
    rounded = (funding["time"].to_numpy(dtype=np.int64) + HOUR_MS // 2) // HOUR_MS * HOUR_MS
    order = np.argsort(rounded, kind="mergesort")
    times = rounded[order]
    rates = funding["rate"].to_numpy(dtype=np.float64)[order]
    cumulative = np.concatenate(([0.0], np.cumsum(rates)))
    first = np.searchsorted(times, trades["entryTime"].to_numpy(dtype=np.int64), side="right")
    stop = np.searchsorted(times, trades["exitTime"].to_numpy(dtype=np.int64), side="right")
    return trades["sign"].to_numpy(dtype=np.float64) * (cumulative[stop] - cumulative[first])


def check_single_artifacts(
    segment: c1m_single.Segment,
    lines_scored: Sequence[c1m_single.SingleLine],
    daily_path: Path,
    trades_path: Path,
    *,
    observed: Mapping[str, float] | None = None,
) -> SingleCheckSummary:
    """Read the two single-coin files back and refuse (ArtifactError) anything they do not reproduce.

    Groups: one row group per line with a daily row in `single-daily.parquet`, one per line with a trade in
    `single-trades.parquet`, a planned line and no other (a duplicate group is refused). Lines: every row of a line
    equals its result's frame exactly. The stored trades are held to the coin's bars (fills, prices, gross, no run with
    no exposure, nothing in the sealed span). The daily rows are rebuilt from the stored trades through
    `atlas.bar_returns`: `bars` exactly and `gross`, `cost`, `net`, `longNet` and `shortNet` within M1's consistency
    tolerances (`CONSISTENCY_REL_TOL`, `CONSISTENCY_ABS_TOL`), and when `observed` names the line its `net` per bar
    equals the reported figure by the same rule as M1's `_check_daily`. The funding of every trade is re-derived from
    the raw settlements of the segment (`trade_funding`, and the cumulative sum of the rounded settlements for a covered
    trade).
    """
    daily_file = pq.ParquetFile(daily_path)
    trades_file = pq.ParquetFile(trades_path)
    _check_schema(daily_file, SINGLE_DAILY_SCHEMA, daily_path.name)
    _check_schema(trades_file, SINGLE_TRADES_SCHEMA, trades_path.name)
    by_id = {line.line_id: line for line in lines_scored}
    if len(by_id) != len(lines_scored):
        raise ValueError("a line appears twice")
    d_groups = _unique_groups(daily_file, ("recordId",), daily_path.name)
    t_groups = _unique_groups(trades_file, ("recordId",), trades_path.name)
    for (line_id,) in d_groups:
        if line_id not in by_id:
            raise ArtifactError(f"{daily_path.name}: rows for {line_id}, which is not a planned line")
        if not len(by_id[line_id].daily):
            raise ArtifactError(f"{line_id} has no figure but has rows in {daily_path.name}")
    for (line_id,) in t_groups:
        if line_id not in by_id:
            raise ArtifactError(f"{trades_path.name}: rows for {line_id}, which is not a planned line")
        if not len(by_id[line_id].trades_frame):
            raise ArtifactError(f"{line_id} has no trade but has rows in {trades_path.name}")
    daily_rows = trade_rows = funding_trades = observed_checked = 0
    figured = 0
    for line_id, line in by_id.items():
        if len(line.daily):
            if (line_id,) not in d_groups:
                raise ArtifactError(f"{line_id} has no rows in {daily_path.name}")
            figured += 1
            d_table = daily_file.read_row_group(d_groups[(line_id,)])
            _frame_equals(d_table, line.daily, SINGLE_DAILY_SCHEMA, f"{daily_path.name} {line_id}")
        else:
            d_table = None
        if len(line.trades_frame):
            if (line_id,) not in t_groups:
                raise ArtifactError(f"{line_id} has no rows in {trades_path.name}")
            t_table = trades_file.read_row_group(t_groups[(line_id,)])
            _frame_equals(t_table, line.trades_frame, SINGLE_TRADES_SCHEMA, f"{trades_path.name} {line_id}")
            if t_table.num_rows != line.n_trades:
                raise ArtifactError(
                    f"{trades_path.name}: {line_id} holds {t_table.num_rows} trades, the line has {line.n_trades}"
                )
            stored_trades = t_table.to_pandas()
        else:
            stored_trades = pd.DataFrame({name: [] for name in SINGLE_TRADES_SCHEMA.names})
        if d_table is None:
            continue
        stored_daily = d_table.to_pandas()
        for column, want in (("recordId", line_id), ("era", c1m_single.ERA), ("timeframe", c1m_single.TIMEFRAME)):
            if not (stored_daily[column] == want).all() or (
                len(stored_trades) and not (stored_trades[column] == want).all()
            ):
                raise ArtifactError(f"{line_id}: column {column} must be {want!r} in every row")
        _refuse_sealed_days(stored_daily["day"].to_numpy(dtype=np.int64), f"{daily_path.name} {line_id}")
        for symbol in segment.symbols:
            where = f"{line_id} {symbol}"
            trades = stored_trades[stored_trades["symbol"] == symbol].reset_index(drop=True)
            _check_trades_on_bars(segment, symbol, trades, where)
            try:
                returns = bar_returns(trades, segment.frames[symbol], segment.costs[symbol])
            except ValueError as exc:
                raise ArtifactError(f"{where}: the stored trades cannot be turned into bar returns: {exc}") from exc
            rebuilt = _daily_of(returns)
            stored = stored_daily[stored_daily["symbol"] == symbol].reset_index(drop=True)
            if not np.array_equal(
                rebuilt["day"].to_numpy(), stored["day"].to_numpy(dtype=np.int64)
            ) or not np.array_equal(rebuilt["bars"].to_numpy(), stored["bars"].to_numpy(dtype=np.int32)):
                raise ArtifactError(f"{where}: the days or the bar counts of {daily_path.name} differ from the trades")
            for column in ("gross", "cost", "net", "longNet", "shortNet"):
                if not _agree(rebuilt[column].to_numpy(), stored[column].to_numpy(dtype=np.float64)):
                    raise ArtifactError(f"{where}: {column} of {daily_path.name} differs from the one the trades give")
            funding = segment.funding[symbol]
            core = trades[["sign", "entryTime", "exitTime"]]
            fresh = trade_funding(core, funding)
            covered = trades["covered"].to_numpy(dtype=bool)
            paid = trades["fundingPaid"].to_numpy(dtype=np.float64)
            if (
                not np.array_equal(fresh["covered"].to_numpy(dtype=bool), covered)
                or not np.array_equal(
                    fresh["atIntervalChange"].to_numpy(dtype=bool), trades["atIntervalChange"].to_numpy(dtype=bool)
                )
                or not _same(fresh["fundingPaid"].to_numpy(dtype=np.float64), paid)
            ):
                raise ArtifactError(f"{where}: the funding of a trade differs from the one the raw settlements give")
            if funding is not None and len(funding) and len(trades):
                own = _settled_funding(trades, funding)
                # CHOICE: not an M1 consistency comparison (`_agree`): the cumulative sum of the rounded settlements
                # differs from `trade_funding` by rounding of the order of 1e-14, which M1's absolute tolerance
                # (1e-15) would refuse.
                if not np.allclose(own[covered], paid[covered], rtol=1e-9, atol=1e-12):
                    raise ArtifactError(f"{where}: fundingPaid is not the sum of the settlements of the trade")
            funding_trades += len(trades)
            trade_rows += len(trades)
        daily_rows += len(stored_daily)
        if observed is not None and line_id in observed:
            per_bar = float(stored_daily["net"].sum()) / float(stored_daily["bars"].sum())
            if not math.isclose(per_bar, observed[line_id], rel_tol=CONSISTENCY_REL_TOL, abs_tol=CONSISTENCY_ABS_TOL):
                raise ArtifactError(
                    f"{daily_path.name} gives {per_bar!r} net per bar for {line_id}, "
                    f"the run reports {observed[line_id]!r}"
                )
            observed_checked += 1
    return SingleCheckSummary(
        lines=figured,
        daily_rows=daily_rows,
        trade_rows=trade_rows,
        funding_trades_rederived=funding_trades,
        observed_checked=observed_checked,
    )


# 6e. The features artifact


@dataclass(frozen=True)
class FeaturesReport:
    """What `write_features` wrote: the name, the rows and columns, the matrices, the bytes and the check."""

    names: tuple[str, ...]
    rows: Mapping[str, int]
    columns: int
    matrices: int
    file_bytes: Mapping[str, int]
    values_checked: int
    write_seconds: float
    check_seconds: float


def _feature_keys(scores: feat.Scores) -> list[tuple[str, int]]:
    """The `(name, L)` of every matrix, in the order of `c1m_features.SIGNAL_NAMES` then L."""
    order = {name: i for i, name in enumerate(feat.SIGNAL_NAMES)}
    return sorted(scores.matrices, key=lambda key: (order[key[0]], key[1]))


def _feature_schema(keys: Sequence[tuple[str, int]]) -> pa.Schema:
    return pa.schema(
        [("coin", pa.string()), ("day", pa.int64()), *((f"{name}_{length}", pa.float64()) for name, length in keys)]
    )


def write_features(scores: feat.Scores, panel: book.Panel, run_dir: Path, *, keep: bool = True) -> FeaturesReport:
    """Write `features.parquet`: one row per (coin, day) of the whole panel, one float64 column per matrix of `scores`
    (`<name>_<L>`, NaN written as null), `coin` (string) and `day` (int64, ms) first, one row group per coin, zstd. Then
    read it back and require every value to equal `c1m_features.signal_matrix` exactly.

    The scan does NOT read this file: it is a hashed artifact for a reader who wants the scores the weights came from.
    The same partial-name, check and rename steps as the other files apply. With `keep` false the file is deleted.
    """
    keys = _feature_keys(scores)
    shape = panel.open.shape
    for key in keys:
        matrix = scores.matrices[key]
        if not isinstance(matrix, np.ndarray) or matrix.dtype != np.float64 or matrix.shape != shape:
            raise ArtifactError(f"the score {key} must be a float64 array of shape {shape}")
    _refuse_sealed_days(panel.days, "features")
    run_dir.mkdir(parents=True, exist_ok=True)
    _refuse_existing(run_dir, (FEATURES_FILE,))
    schema = _feature_schema(keys)
    partial = run_dir / f"{FEATURES_FILE}{PARTIAL_SUFFIX}"
    final = run_dir / FEATURES_FILE
    try:
        started = time.perf_counter()
        rows = 0
        with pq.ParquetWriter(partial, _marked_schema(schema), compression=PARQUET_COMPRESSION) as writer:
            for j, symbol in enumerate(panel.symbols):
                data: dict[str, pa.Array] = {
                    "coin": pa.array([symbol] * shape[0], pa.string()),
                    "day": pa.array(panel.days, pa.int64()),
                }
                for name, length in keys:
                    values = scores.matrices[(name, length)][:, j]
                    data[f"{name}_{length}"] = pa.array(values, pa.float64(), mask=np.isnan(values))
                writer.write_table(pa.table(data, schema=schema))
                rows += shape[0]
        write_seconds = time.perf_counter() - started
        started = time.perf_counter()
        checked = check_features(scores, panel, partial)
        check_seconds = time.perf_counter() - started
        report = FeaturesReport(
            names=(FEATURES_FILE,),
            rows={FEATURES_FILE: rows},
            columns=len(schema),
            matrices=len(keys),
            file_bytes={FEATURES_FILE: partial.stat().st_size},
            values_checked=checked,
            write_seconds=write_seconds,
            check_seconds=check_seconds,
        )
        if keep:
            partial.rename(final)
        else:
            partial.unlink()
        return report
    except BaseException:
        partial.unlink(missing_ok=True)
        final.unlink(missing_ok=True)
        raise


def check_features(scores: feat.Scores, panel: book.Panel, path: Path) -> int:
    """Read `features.parquet` back and refuse (ArtifactError) anything that is not `signal_matrix` exactly.

    The schema, one row group per coin of the panel and no other, the `coin` and `day` columns, and for every matrix
    and coin: a null exactly where the score is NaN, no stored NaN, and the same value everywhere else. Returns the
    number of values compared.
    """
    keys = _feature_keys(scores)
    schema = _feature_schema(keys)
    file = pq.ParquetFile(path)
    _check_schema(file, schema, path.name)
    groups = _unique_groups(file, ("coin",), path.name)
    symbols = tuple(panel.symbols)
    if {key[0] for key in groups} != set(symbols):
        raise ArtifactError(f"{path.name}: the row groups are not the coins of the panel")
    t_len = panel.open.shape[0]
    compared = 0
    for j, symbol in enumerate(symbols):
        table = file.read_row_group(groups[(symbol,)])
        if table.num_rows != t_len:
            raise ArtifactError(f"{path.name}: {symbol} has {table.num_rows} rows, the panel {t_len} days")
        if table.column("coin").to_pylist() != [symbol] * t_len:
            raise ArtifactError(f"{path.name}: a row of the group of {symbol} names another coin")
        if not np.array_equal(table.column("day").to_numpy(), panel.days):
            raise ArtifactError(f"{path.name}: the days of {symbol} are not the panel's")
        _refuse_sealed_days(table.column("day").to_numpy(), f"{path.name} {symbol}")
        for name, length in keys:
            want = scores.matrices[(name, length)][:, j]
            column = table.column(f"{name}_{length}").combine_chunks()
            missing = np.isnan(want)
            if column.null_count != int(missing.sum()) or not np.array_equal(
                column.is_null().to_numpy(zero_copy_only=False), missing
            ):
                raise ArtifactError(f"{path.name}: {name}_{length} of {symbol} has nulls where the score is not NaN")
            valid = column.drop_null().to_numpy(zero_copy_only=False)
            if np.isnan(valid).any() or not np.array_equal(valid, want[~missing]):
                raise ArtifactError(f"{path.name}: {name}_{length} of {symbol} differs from the score matrix")
            compared += t_len
    return compared


# 6f. All six files


def write_artifacts(
    prep: c1m_cells.C1mPrepared,
    market: C1mMarket,
    cells: Sequence[decl.C1mCell],
    control_list: Sequence[str],
    scored: Sequence[CellResult | ControlResult],
    single_lines: Sequence[c1m_single.SingleLine],
    segment: c1m_single.Segment,
    run_dir: Path,
    *,
    keep: bool = True,
    observed: Mapping[str, float] | None = None,
) -> ArtifactsReport:
    """Write the six files, in the order daily, weights, funding, single-daily, single-trades, features, and check them.

    Each group is written under partial names, checked and renamed by its own writer (`write_book_artifacts`,
    `write_single_artifacts`, `write_features`). Any failure of any group, a SIGTERM (`Terminated`) included, removes
    every partial and final file of the six, so a failed run leaves no artifact of this study: the file names are
    checked first and a name that exists is refused before anything is written, and nothing already there is removed.
    """
    run_dir.mkdir(parents=True, exist_ok=True)
    _refuse_existing(run_dir, ARTIFACT_FILES)
    try:
        book_report = write_book_artifacts(
            prep, market.universe.funding, cells, control_list, scored, run_dir, keep=keep
        )
        single_report = write_single_artifacts(segment, single_lines, run_dir, keep=keep, observed=observed)
        features_report = write_features(market.scores, market.universe.panel, run_dir, keep=keep)
    except BaseException:
        for name in ARTIFACT_FILES:
            (run_dir / name).unlink(missing_ok=True)
            (run_dir / f"{name}{PARTIAL_SUFFIX}").unlink(missing_ok=True)
        raise
    return ArtifactsReport(book=book_report, single=single_report, features=features_report)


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


def _artifact_section(report: ArtifactsReport) -> str:
    """Built after the writes, from the values they return: it calls nothing on the market."""
    book_check, single_check = report.book.check, report.single.check
    if book_check.funding_stride <= 1:
        funding = "every line with a figure"
    else:
        funding = (
            f"{book_check.funding_cells_checked} of the {book_check.cells_rebuilt} lines with a figure, "
            f"a seeded sample of one in {book_check.funding_stride} (seed {book_check.funding_seed})"
        )
    files = {**report.book.rows, **report.single.rows, **report.features.rows}
    sizes = {**report.book.file_bytes, **report.single.file_bytes, **report.features.file_bytes}
    rows = [(name, files[name], sizes[name]) for name in report.names]
    book_text = (
        f"Book lines (X1's schemas): {DAILY_FILE} holds one row per charged book line and day of its series "
        "(cell, day, gross, cost, funding, netExFunding, net, testedGross, testedNet, held), the book controls "
        f"included. {WEIGHTS_FILE} and {FUNDING_FILE} hold the books of every delay-0 and delay-1 book cell with a "
        "figure, one row group per cell and book (`cell` for its own book, `twin-<lag>` for each twin book of a "
        "delay-0 cell): the weight held after the day's open, the notional traded and its cost, and the funding "
        "charged per coin and day. They were read back, and the series of every book cell with a figure, and its "
        f"twins, was rebuilt from them through the series builder of the engine within 1e-12 of {DAILY_FILE}: gross, "
        "cost, funding, netExFunding, net and the coins held, and for a delay-0 cell testedGross and testedNet. The "
        f"twins of a delay-1 line are not stored, so its tested columns are not rebuilt. {book_check.cells_rebuilt} "
        f"cells and {book_check.books_rebuilt} books were rebuilt. The funding rows were also re-derived from the "
        f"raw settlements of the pull for {funding}."
    )
    single_text = (
        f"Single-coin lines (M1's schemas): {SINGLE_DAILY_FILE} holds one row per line, coin and bar day "
        "(recordId, era, timeframe, symbol, day, bars, gross, cost, net, longNet, shortNet) and "
        f"{SINGLE_TRADES_FILE} one row per trade, with the fundingPaid, covered and atIntervalChange of "
        f"`trade_funding`. They were read back and {single_check.lines} lines were checked: every row equals the "
        "result, the trades equal the coin's bars at the fills, no run with no exposure is stored as a trade, the "
        "daily rows were rebuilt from the stored trades (M1's consistency tolerances), "
        f"{single_check.observed_checked} lines were held to their reported net per bar, and the funding of "
        f"{single_check.funding_trades_rederived} trades was re-derived from the raw settlements."
    )
    features_text = (
        f"{FEATURES_FILE}: one row per coin and day of the whole panel and one column per signal and window "
        f"({report.features.matrices} matrices, {report.features.columns} columns with coin and day), a null where "
        "the score is missing, one row group per coin. It was read back and "
        f"{report.features.values_checked} values were compared with the score matrices exactly. The scan does not "
        "read it."
    )
    return f"## Artifacts\n\n{book_text}\n\n{single_text}\n\n{features_text}\n\n" + _md_table(
        ("file", "rows", "bytes"), rows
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

    # CHOICE: copy of `x1_cross_section._sigterm_raises` (an underscore name is not imported). A test sends the same
    # signal through both and compares what they raise and what they restore.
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
    """Score every line, map the results, build the report, then write the six artifacts and check them.

    All of the real-data work (reading, scoring, mapping, validation of the results against the plan) and every section
    of the report that does not describe the artifacts happen in the order the brief gives, the book part and then the
    single-coin part, before the first file is written. The artifacts are the last step that can fail: each group is
    written under a partial name, read back, checked and renamed, the artifact section is built from the values the
    writes return, and `StudyOutput.artifacts` lists the six names in the order daily, weights, funding, single-daily,
    single-trades, features. A failure, a SIGTERM (while the run is in the main thread) included, leaves no artifact.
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
    # The artifacts come last: nothing after them can fail. CHOICE: the book part's `C1mPrepared` is built a second time
    # here, after the scoring (`score_book_part` keeps its signature and builds its own), which costs one more
    # `prepare_panel` and no result.
    prep = book_prepared(market)
    single_lines_scored = [r.line for r in single_scored]
    if baseline is not None:
        single_lines_scored.append(baseline)
    report = write_artifacts(
        prep,
        market,
        book_lines,
        book_controls,
        book_scored,
        single_lines_scored,
        segment,
        context.run_dir,
        observed={r.line.line_id: r.observed for r in single_scored},
    )
    sections.append(_artifact_section(report))
    return StudyOutput(
        results=results, sections=sections, artifacts=list(report.names), header=_header(declaration, digest)
    )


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


# 10. Timing command (build brief 31d3, spec "Size and run time" and engine part 9)

# CHOICE: copies of X1's constants (`x1_cross_section.SIZE_LIMIT_BYTES`, `REAL_DAYS`, `PROJECTED_DAYS`,
# `TIMING_START_DAY`, `TIMING_DAYS`, `TIMING_COINS`), tied to the originals by a test. The limit is the size check of
# build brief 28b2: above it the format goes back to the research lead.
SIZE_LIMIT_BYTES = 40 * 10**9
# The real panel, 2020-01-01 to 2024-12-31 inclusive, holds 1,827 days. The limit is judged on it, and the brief's
# "about 3,000 days" is projected too, as a second figure.
REAL_DAYS = 1_827
PROJECTED_DAYS = (REAL_DAYS, 3_000)
# A day number since 1970-01-01: 2017-01-01. 2,900 days from it end on 2024-12-09, before the end of exploration.
TIMING_START_DAY = 17_167
TIMING_DAYS = 2_900
TIMING_COINS = 400
# Not a registered seed (`decl.SEEDS_IN_USE`, the module and sign seeds, the calibration seed): the timing panel only
# has to have the shape of the real one. A test refuses a collision.
TIMING_SEED = 515_152
# CHOICE: the shortest panel and the fewest coins the command accepts. The ten signal coins are always in the panel, so
# 11 coins is the least that leaves a coin outside them, and 40 days is the least on which a one-day book can hold.
TIMING_MIN_DAYS = 40
TIMING_MIN_COINS = len(book.COIN_SLIPPAGE_BPS) + 1
TIMING_MIN_LINES = 4
# CHOICE: the lookbacks that size the book artifacts: the shortest (the fastest signal and so the largest turnover) and
# the longest (the one where `fdelta` and `bchg` take the one-lag branch of D14 and so hold two books, not four). A
# `rev` book is the mirror of the `mom` book with the same rows (a test shows it), so only `mom` is sampled.
SIZE_SAMPLE_LOOKBACKS = (1, 30)
# CHOICE: the single-coin cells that size its files: for each of the 7 signals one cell at L = 1, q = 80 following
# and one at L = 7, q = 90 fading, each at both delays, so both levels, both directions and both lookbacks are in the
# sample.
SINGLE_SAMPLE_CELLS = ((1, 80, "follow"), (7, 90, "fade"))
SINGLE_COINS = tuple(sorted(book.COIN_SLIPPAGE_BPS))

BookKind = tuple[str, int, int, int]  # (weights, H, U, delay)
GroupKind = tuple[str, int, int]  # (weights, H, U)
SingleKind = tuple[int, int]  # (q, delay)


def _peak_memory_mb() -> tuple[float, float]:
    """The peak resident memory of this process and of its largest finished child, in MB.

    # CHOICE: copy of `x1_cross_section._peak_memory_mb` (an underscore name is not imported). A test ties the two on
    # a faked `getrusage`.
    """
    # Linux reports kilobytes, macOS bytes.
    scale = 1.0 / (1024.0 * 1024.0) if sys.platform == "darwin" else 1.0 / 1024.0
    return (
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale,
        resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * scale,
    )


def timing_panel(
    n_coins: int, n_days: int, seed: int = TIMING_SEED, start_day: int = TIMING_START_DAY
) -> tuple[book.Panel, dict[str, pd.DataFrame]]:
    """A synthetic panel of the real panel's shape and one funding frame per coin (`time`, `rate`, `intervalHours`).

    The coins are the ten signal coins, which live the whole panel (as the real ones do), and `n_coins - 10` others
    named `S0001USDT` and on, with ragged listing dates: a listing day drawn uniformly over the first four fifths of the
    panel, and a third of them ending after a life of 150 days or more. The symbols are ascending. The first day is
    `start_day`. Daily log returns are independent with a standard deviation of 0.03. Funding is three settlements a
    day, with small rates. Timing only: nothing here is a market.

    # CHOICE: `x1_cross_section.timing_panel` draws a panel whose only whole-life coin is BTC and names its coins
    # `S0001USDT` and on, so the single-coin part (which needs the ten signal coins as columns) cannot run on it.
    """
    if n_coins < TIMING_MIN_COINS:
        raise ValueError(f"the panel needs at least {TIMING_MIN_COINS} coins: the ten signal coins and one other")
    rng = np.random.default_rng(seed)
    others = tuple(f"S{i:04d}USDT" for i in range(1, n_coins - len(SINGLE_COINS) + 1))
    symbols = tuple(sorted((*SINGLE_COINS, *others)))
    is_signal = np.array([s in SINGLE_COINS for s in symbols])
    z = rng.standard_normal((n_days, n_coins)) * 0.03
    close = np.exp(np.cumsum(z, axis=0))
    opens = np.vstack([np.ones((1, n_coins)), close[:-1]])
    top = np.maximum(opens, close) * (1.0 + np.abs(rng.normal(0.0, 0.01, (n_days, n_coins))))
    bottom = np.minimum(opens, close) * (1.0 - np.abs(rng.normal(0.0, 0.01, (n_days, n_coins))))
    size = np.exp(1.5 * rng.standard_normal(n_coins))
    quote = close * size[None, :] * np.exp(0.5 * rng.standard_normal((n_days, n_coins)))
    first = rng.integers(0, max(1, int(0.8 * n_days)), n_coins)
    last = np.full(n_coins, n_days)
    ends = rng.random(n_coins) < 0.33
    life = rng.integers(min(150, n_days // 2), n_days, n_coins)
    first[is_signal] = 0
    ends[is_signal] = False
    last[ends] = np.minimum(first[ends] + life[ends], n_days)
    day = np.arange(n_days)[:, None]
    present = (day >= first[None, :]) & (day < last[None, :])

    def keep(a: np.ndarray) -> np.ndarray:
        return np.where(present, a, np.nan)

    panel = book.Panel(
        days=(start_day + np.arange(n_days, dtype=np.int64)) * DAY_MS,
        symbols=symbols,
        open=keep(opens),
        high=keep(top),
        low=keep(bottom),
        close=keep(close),
        volume=keep(quote / close),
        quote_volume=keep(quote),
    )
    times = (panel.days[:, None] + np.array([0, 8, 16], dtype=np.int64)[None, :] * HOUR_MS).ravel()
    funding = {
        symbol: pd.DataFrame(
            {
                "time": times,
                "rate": rng.normal(0.00005, 0.0002, len(times)),
                "intervalHours": np.full(len(times), 8.0),
            }
        )
        for symbol in panel.symbols
    }
    return panel, funding


def timing_inputs(panel: book.Panel, funding: Mapping[str, pd.DataFrame], seed: int = TIMING_SEED) -> feat.DailyInputs:
    """The daily inputs of layer 2 for a timing panel, built from arrays.

    The spot close is the perp close times a small noise, the multiplier is 1, the open interest a positive random walk,
    each ratio column has 288 rows a day with a log-ratio sum of noise, and the funding sums and coverage come from
    `c1m_features.funding_daily` on the frames (so that function IS run). NOT run, and so not timed: the 5-minute
    metrics rows and their reader (`pulls.load_metrics`, `feat.coin_daily_metrics`, which turn 288 rows a day and coin
    into the arrays built here), the spot frames and `spot_close_matrix`, the pairs file, and the readers of the `um-1d`
    and `um-funding` pulls with `load_universe`. Layer 1 is Stage 0's and the preflight's work, and the registered run
    does it once before any scoring.
    """
    rng = np.random.default_rng(seed + 1)
    t_len, n = panel.open.shape
    spot = panel.close * np.exp(rng.normal(0.0, 0.003, (t_len, n)))
    oi = 1_000.0 * np.exp(np.cumsum(rng.normal(0.0, 0.05, (t_len, n)), axis=0))
    lnsum = {c: rng.normal(0.0, 0.3, (t_len, n)) * float(decl.METRICS_ROWS_PER_DAY) for c in feat.RATIO_COLUMNS}
    lncount = {c: np.full((t_len, n), decl.METRICS_ROWS_PER_DAY, dtype=np.int64) for c in feat.RATIO_COLUMNS}
    daily_funding = feat.funding_daily(funding, panel)
    return feat.DailyInputs(
        panel=panel,
        spot_close=spot,
        multiplier=np.ones(n, dtype=np.float64),
        oi=oi,
        lnsum=lnsum,
        lncount=lncount,
        funding_sum=daily_funding.sums,
        funding_ok=daily_funding.ok,
    )


def timing_market(panel: book.Panel, funding: Mapping[str, pd.DataFrame]) -> tuple[C1mMarket, float, float]:
    """The market of a timing panel through `assemble_market` (the scores of the whole panel and of the signal coins),
    and the seconds of the inputs and of the scores. The universe is a stand-in with no classes and no reader counters
    (`score_*`, `book_prepared`, `single_segment` and the writers read its panel and its funding only)."""
    started = time.perf_counter()
    inputs = timing_inputs(panel, funding)
    inputs_seconds = time.perf_counter() - started
    universe = UniverseData(
        panel=panel,
        funding=funding,
        coins={},
        missing_bars=(),
        no_rows_count=0,
        unclassified_sealed_only=0,
        reader_totals={},
        classes_sha256="0" * 64,
        exchange_info_sha256="0" * 64,
    )
    started = time.perf_counter()
    market = assemble_market(universe, {}, inputs, {"rows": 0, "offGridRows": 0, "lockedDays": 0}, {})
    return market, inputs_seconds, time.perf_counter() - started


def grid_groups() -> tuple[GroupKind, ...]:
    """The groups `(weights, H, U)` of the book grid, in order."""
    return tuple(sorted({(c.weights, c.H, c.U) for c in decl.expand_book_cells()}))


def size_sample_cells() -> tuple[tuple[decl.C1mCell, ...], tuple[decl.C1mSingleCell, ...]]:
    """The cells that size the artifacts, each at delay 0 followed by its delay-1 partner, in the order that makes any
    prefix cover the most kinds: the book cells vary by group first, then by signal, then by lookback (the shortest
    first), and the single-coin cells vary by signal, then by cell of `SINGLE_SAMPLE_CELLS`.

    Book: every group `(weights, H, U)` x every signal x `SIZE_SAMPLE_LOOKBACKS` x `mom` x both delays, 12 x 8 x 2 x 2 =
    384 lines. Single-coin: 7 signals x `SINGLE_SAMPLE_CELLS` x both delays, 28 lines. Every line is a line of the grid.
    """
    book_cells: list[decl.C1mCell] = []
    for length in SIZE_SAMPLE_LOOKBACKS:
        for signal_name in decl.BOOK_SIGNALS:
            for weights, hold, universe in grid_groups():
                for delay in decl.DELAYS:
                    book_cells.append(decl.C1mCell(signal_name, length, "mom", hold, universe, weights, delay))
    single_cells = [
        decl.C1mSingleCell(signal_name, length, level, direction, delay)
        for (length, level, direction) in SINGLE_SAMPLE_CELLS
        for signal_name in decl.SINGLE_SIGNALS
        for delay in decl.DELAYS
    ]
    return tuple(book_cells), tuple(single_cells)


def timing_sample(n_lines: int) -> tuple[tuple[decl.C1mCell, ...], tuple[decl.C1mSingleCell, ...]]:
    """The first `n_lines` lines of the sizing sample, delay pairs together: book pair, single-coin pair, book pair, ...
    until the single-coin pairs are used up, then the book pairs. An odd `n_lines` is rounded down to a whole pair.

    Raises ValueError when `n_lines` is below `TIMING_MIN_LINES` (a book pair and a single-coin pair).
    """
    if n_lines < TIMING_MIN_LINES:
        raise ValueError(f"--lines must be at least {TIMING_MIN_LINES}: a book pair and a single-coin pair")
    book_all, single_all = size_sample_cells()
    book_pairs = [book_all[i : i + 2] for i in range(0, len(book_all), 2)]
    single_pairs = [single_all[i : i + 2] for i in range(0, len(single_all), 2)]
    order: list[tuple[str, int]] = []
    for k in range(max(len(book_pairs), len(single_pairs))):
        if k < len(book_pairs):
            order.append(("book", k))
        if k < len(single_pairs):
            order.append(("single", k))
    book_out: list[decl.C1mCell] = []
    single_out: list[decl.C1mSingleCell] = []
    for kind, k in order[: n_lines // 2]:
        if kind == "book":
            book_out.extend(book_pairs[k])  # type: ignore[arg-type]
        else:
            single_out.extend(single_pairs[k])  # type: ignore[arg-type]
    return tuple(book_out), tuple(single_out)


@dataclass(frozen=True)
class GridCounts:
    """What the grid holds, to scale a sample to the whole run.

    - `book_lines`: lines per `(weights, H, U, delay)`.
    - `book_twins`: twin books per `(weights, H, U)` over the delay-0 lines (a delay-1 line has none).
    - `single_lines`: single-coin lines per `(q, delay)`.
    - `daily_lines`: lines and controls with rows in `daily.parquet` (every book line and every book control).
    - `single_daily_lines`: lines with rows in `single-daily.parquet` (every single-coin line and the baseline).
    """

    book_lines: Mapping[BookKind, int]
    book_twins: Mapping[GroupKind, int]
    single_lines: Mapping[SingleKind, int]
    daily_lines: int
    single_daily_lines: int


def grid_counts() -> GridCounts:
    """The `GridCounts` of the declaration (`decl.trial_lines` and `decl.control_ids`)."""
    book_lines: dict[BookKind, int] = {}
    book_twins: dict[GroupKind, int] = {}
    single_lines: dict[SingleKind, int] = {}
    n_book = n_single = 0
    for line in decl.trial_lines():
        if isinstance(line, decl.C1mCell):
            n_book += 1
            key = (line.weights, line.H, line.U, line.delay)
            book_lines[key] = book_lines.get(key, 0) + 1
            group = (line.weights, line.H, line.U)
            book_twins[group] = book_twins.get(group, 0) + len(expected_books(line)) - 1
        else:
            n_single += 1
            single_key = (line.q, line.delay)
            single_lines[single_key] = single_lines.get(single_key, 0) + 1
    n_controls = sum(1 for c in decl.control_ids() if c != decl.SINGLE_BASELINE_ID)
    return GridCounts(book_lines, book_twins, single_lines, n_book + n_controls, n_single + 1)


@dataclass(frozen=True)
class BookSample:
    """The compressed bytes written for one book line with a figure: its own book and its twins, in each of the two
    files, and the days of its series. `n_twins` is 0 for a delay-1 line."""

    line_id: str
    group: GroupKind
    delay: int
    n_twins: int
    days: int
    own_weights: int
    own_funding: int
    twin_weights: int
    twin_funding: int


@dataclass(frozen=True)
class SingleSample:
    """The bytes written for one single-coin line: its rows (line, coin and bar day) and bytes in the daily file, and
    its rows and bytes in the trades file (0 and 0 when the line has no trade)."""

    line_id: str
    kind: SingleKind
    daily_rows: int
    daily_bytes: int
    trade_rows: int
    trade_bytes: int


@dataclass(frozen=True)
class FileRates:
    """The rates of the files that depend on the shape of the run and not on a kind of line, measured on the sample:
    `daily.parquet` bytes per line-day (all book lines and controls), `single-daily.parquet` bytes per row,
    `features.parquet` bytes per coin-day, the bytes of the baseline's trades (a constant) and the number of coins of
    the timing panel."""

    daily_per_line_day: float
    single_daily_per_row: float
    features_per_coin_day: float
    baseline_trade_bytes: int
    coins: int


@dataclass(frozen=True)
class Projection:
    """The projected bytes of each of the six files for the whole run on some days, their total, the lines that show the
    arithmetic and the kinds that had no sample (estimated with the largest figure of the same delay: not a bound)."""

    days: int
    files: Mapping[str, int]
    total: int
    lines: tuple[str, ...]
    missing: tuple[str, ...]


def _group_sizes(path: Path, names: Sequence[str]) -> dict[tuple[str, ...], tuple[int, int]]:
    """Key of each row group of a file written here to its rows and compressed bytes (groups of one key are added)."""
    file = pq.ParquetFile(path)
    meta = file.metadata
    out: dict[tuple[str, ...], tuple[int, int]] = {}
    for g, key in enumerate(_group_keys(file, names)):
        rg = meta.row_group(g)
        size = sum(rg.column(c).total_compressed_size for c in range(rg.num_columns))
        rows, have = out.get(key, (0, 0))
        out[key] = (rows + rg.num_rows, have + size)
    return out


def book_samples(
    cells: Sequence[decl.C1mCell],
    scored: Sequence[CellResult | ControlResult],
    weights_path: Path,
    funding_path: Path,
) -> list[BookSample]:
    """One `BookSample` per book line with a figure, from the two files the writer wrote (own book `cell`, twins
    `twin-<lag>`). `scored` starts with the results of `cells`, in order."""
    weights = _group_sizes(weights_path, ("cell", "book"))
    funding = _group_sizes(funding_path, ("cell", "book"))
    out: list[BookSample] = []
    for cell, result in zip(cells, scored, strict=False):
        if not _is_written_cell(result):
            continue
        line_id = decl.line_id(cell)
        twins = expected_books(cell)[1:]
        out.append(
            BookSample(
                line_id=line_id,
                group=(cell.weights, cell.H, cell.U),
                delay=cell.delay,
                n_twins=len(twins),
                days=len(result.days),  # type: ignore[arg-type]
                own_weights=weights.get((line_id, BOOK_CELL), (0, 0))[1],
                own_funding=funding.get((line_id, BOOK_CELL), (0, 0))[1],
                twin_weights=sum(weights.get((line_id, name), (0, 0))[1] for name in twins),
                twin_funding=sum(funding.get((line_id, name), (0, 0))[1] for name in twins),
            )
        )
    return out


def single_samples(
    lines_scored: Sequence[c1m_single.SingleLine],
    cells: Sequence[decl.C1mSingleCell],
    daily_path: Path,
    trades_path: Path,
) -> list[SingleSample]:
    """One `SingleSample` per single-coin cell of the sample (the baseline is not a cell), from the two files written.
    `lines_scored` holds the lines of `cells` in order, then the baseline."""
    daily = _group_sizes(daily_path, ("recordId",))
    trades = _group_sizes(trades_path, ("recordId",))
    out: list[SingleSample] = []
    for cell, line in zip(cells, lines_scored, strict=False):
        rows, size = daily.get((line.line_id,), (0, 0))
        t_rows, t_size = trades.get((line.line_id,), (0, 0))
        out.append(SingleSample(line.line_id, (cell.q, cell.delay), rows, size, t_rows, t_size))
    return out


def _largest(values: Mapping[Any, float], key: Any, fallback: Sequence[float]) -> tuple[float, bool]:
    """`values[key]` when there is one, else the largest of `fallback` (and False for "had a sample")."""
    if key in values:
        return values[key], True
    if not fallback:
        raise ValueError("no sample of the kind and none of the same delay to estimate it from")
    return max(fallback), False


def project_bytes(
    book_sample: Sequence[BookSample],
    single_sample: Sequence[SingleSample],
    counts: GridCounts,
    rates: FileRates,
    *,
    days: int,
) -> Projection:
    """The projected size in bytes of each of the six files of the whole run on `days` days, and the lines that show the
    arithmetic. A bound by kind, not a mean: the sample with the MOST bytes per day of its kind sets the figure.

    - `weights.parquet` and `funding.parquet`: for each kind `(weights, H, U, delay)` the largest own-book bytes per
      line-day among the samples of the kind times the lines of the kind in the grid times `days`, plus, for each group,
      the largest twin bytes per twin-book-day among its delay-0 samples times the twin books of the group in the grid
      times `days`.
    - `daily.parquet`: `rates.daily_per_line_day` x `counts.daily_lines` x `days`.
    - `single-daily.parquet`: `rates.single_daily_per_row` x `counts.single_daily_lines` x the coins x `days`.
    - `single-trades.parquet`: for each kind `(q, delay)` the largest trade bytes per row of the daily file among the
      samples times the lines of the kind times the coins times `days`, plus the baseline's own bytes.
    - `features.parquet`: `rates.features_per_coin_day` x the coins of the timing panel x `days`.

    A kind with no sample is estimated with the largest figure of the same delay (the largest of all twin figures for a
    group) and named in `Projection.missing`: then the total is NOT a bound. A run with no sample at all of a delay or
    with no delay-0 book line is refused with a ValueError.
    """
    if not book_sample:
        raise ValueError("no book line of the sample has a figure: use more days or more lines")
    if not single_sample:
        raise ValueError("no single-coin line in the sample")
    missing: list[str] = []
    text: list[str] = []
    own: dict[str, dict[BookKind, float]] = {"w": {}, "f": {}}
    twin: dict[str, dict[GroupKind, float]] = {"w": {}, "f": {}}
    for s in book_sample:
        key: BookKind = (*s.group, s.delay)
        for part, bytes_ in (("w", s.own_weights), ("f", s.own_funding)):
            own[part][key] = max(own[part].get(key, 0.0), bytes_ / s.days)
        if s.delay == 0 and s.n_twins:
            for part, bytes_ in (("w", s.twin_weights), ("f", s.twin_funding)):
                twin[part][s.group] = max(twin[part].get(s.group, 0.0), bytes_ / (s.n_twins * s.days))
    files = {name: 0.0 for name in ARTIFACT_FILES}
    for part, name in (("w", WEIGHTS_FILE), ("f", FUNDING_FILE)):
        for kind in sorted(counts.book_lines):
            fallback = [v for k, v in own[part].items() if k[3] == kind[3]]
            rate, sampled = _largest(own[part], kind, fallback)
            if not sampled and f"book {kind}" not in missing:
                missing.append(f"book {kind}")
            files[name] += rate * counts.book_lines[kind] * days
        for group in sorted(counts.book_twins):
            rate, sampled = _largest(twin[part], group, list(twin[part].values()))
            if not sampled and f"twin {group}" not in missing:
                missing.append(f"twin {group}")
            files[name] += rate * counts.book_twins[group] * days
        text.append(
            f"{name}: {sum(counts.book_lines.values())} book lines and {sum(counts.book_twins.values())} twin books, "
            f"{days} days = {files[name] / 1e9:.3f} GB"
        )
    files[DAILY_FILE] = rates.daily_per_line_day * counts.daily_lines * days
    text.append(
        f"{DAILY_FILE}: {rates.daily_per_line_day:.1f} bytes per line-day x {counts.daily_lines} lines x {days} days "
        f"= {files[DAILY_FILE] / 1e9:.3f} GB"
    )
    coins = len(SINGLE_COINS)
    files[SINGLE_DAILY_FILE] = rates.single_daily_per_row * counts.single_daily_lines * coins * days
    text.append(
        f"{SINGLE_DAILY_FILE}: {rates.single_daily_per_row:.1f} bytes per row x {counts.single_daily_lines} lines x "
        f"{coins} coins x {days} days = {files[SINGLE_DAILY_FILE] / 1e9:.3f} GB"
    )
    per_row: dict[SingleKind, float] = {}
    for t in single_sample:
        if t.daily_rows:
            per_row[t.kind] = max(per_row.get(t.kind, 0.0), t.trade_bytes / t.daily_rows)
    trades = float(rates.baseline_trade_bytes)
    for kind in sorted(counts.single_lines):
        fallback = [v for k, v in per_row.items() if k[1] == kind[1]]
        rate, sampled = _largest(per_row, kind, fallback)
        if not sampled:
            missing.append(f"single {kind}")
        trades += rate * counts.single_lines[kind] * coins * days
    files[SINGLE_TRADES_FILE] = trades
    text.append(
        f"{SINGLE_TRADES_FILE}: {sum(counts.single_lines.values())} lines x {coins} coins x {days} days at the largest "
        f"bytes per daily row of each kind, plus {rates.baseline_trade_bytes} bytes of the baseline = "
        f"{trades / 1e9:.3f} GB"
    )
    files[FEATURES_FILE] = rates.features_per_coin_day * rates.coins * days
    text.append(
        f"{FEATURES_FILE}: {rates.features_per_coin_day:.1f} bytes per coin-day x {rates.coins} coins x {days} days "
        f"= {files[FEATURES_FILE] / 1e9:.3f} GB"
    )
    rounded = {name: int(round(value)) for name, value in files.items()}
    return Projection(days, rounded, sum(rounded.values()), tuple(text), tuple(missing))


def projection_is_estimate(missing_kinds: int, single_trade_rows: int, n_coins: int) -> bool:
    """Whether the size projection of a timing run is an estimate and not a bound.

    It is one when a kind of line had no sample, when the sample held no single-coin trade, or when the panel has fewer
    coins than the real one (`TIMING_COINS`): such a panel holds smaller books (a universe of 100 cannot fill) and fewer
    feature rows, which the missing-kind count does not see.
    """
    return missing_kinds > 0 or single_trade_rows == 0 or n_coins < TIMING_COINS


def run_timing(out: Path, n_lines: int, n_days: int, n_coins: int, workers: int, write: Callable[[str], None]) -> int:
    """Time a sample of lines on a synthetic panel and project the size of the six artifacts. No figure of a cell.

    The folder `out` must be empty or absent. The sample is scored through `score_book_part` and `score_single_part`
    (the functions `run` calls, on the market `timing_market` builds), its artifacts are written into `out` by
    `write_artifacts` and measured, and the six files are deleted before the command returns. The prints: the seconds
    of the inputs, the scores, the book part, the single-coin part and the artifacts (written and checked), the check
    scaled to the whole run, the peak memory, and the projection of every file on the real span and on 3,000 days.
    The last line is `PROJECTED_TOTAL_BYTES <n>` (the real span).

    Returns 1 when the projection on the real span exceeds `SIZE_LIMIT_BYTES`, else 0.
    """
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("--out must be an empty folder or one that does not exist")
    most_days = EXPLORE_END_MS // DAY_MS - TIMING_START_DAY
    if not TIMING_MIN_DAYS <= n_days <= most_days:
        raise ValueError(f"--days must be from {TIMING_MIN_DAYS} to {most_days}: the panel starts on 2017-01-01")
    if n_coins < TIMING_MIN_COINS:
        raise ValueError(f"--coins must be at least {TIMING_MIN_COINS}: the ten signal coins and one other")
    book_cells, single_cells = timing_sample(n_lines)
    book_controls = [c for c in controls() if c != decl.SINGLE_BASELINE_ID]
    panel, funding = timing_panel(n_coins, n_days)
    market, inputs_seconds, scores_seconds = timing_market(panel, funding)
    settings = {"module_seed": decl.MODULE_SEED, "sign_seed": decl.SIGN_SEED}

    started = time.perf_counter()
    book_scored = score_book_part(
        market,
        book_cells,
        book_controls,
        workers=workers,
        draws=NULL_RESAMPLES,
        sign_draws=SIGN_DRAWS,
        **settings,
    )
    book_seconds = time.perf_counter() - started
    started = time.perf_counter()
    single_scored, baseline, segment = score_single_part(
        market, single_cells, with_baseline=True, module_seed=decl.MODULE_SEED, draws=SINGLE_DRAWS
    )
    single_seconds = time.perf_counter() - started
    assert baseline is not None
    single_lines_scored = [r.line for r in single_scored] + [baseline]

    started = time.perf_counter()
    prep = book_prepared(market)
    prepare_seconds = time.perf_counter() - started
    out.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    # A SIGTERM while the six files exist must unwind through the `finally` below, as in `run`: the timing run leaves
    # no file behind.
    with _sigterm_raises():
        try:
            report = write_artifacts(
                prep,
                market,
                book_cells,
                book_controls,
                book_scored,
                single_lines_scored,
                segment,
                out,
                keep=True,
                observed={r.line.line_id: r.observed for r in single_scored},
            )
            artifacts_seconds = time.perf_counter() - started
            book_sample = book_samples(book_cells, book_scored, out / WEIGHTS_FILE, out / FUNDING_FILE)
            single_sample = single_samples(
                single_lines_scored, single_cells, out / SINGLE_DAILY_FILE, out / SINGLE_TRADES_FILE
            )
            sizes = {name: (out / name).stat().st_size for name in ARTIFACT_FILES}
            rows = {**report.book.rows, **report.single.rows, **report.features.rows}
            baseline_trades = _group_sizes(out / SINGLE_TRADES_FILE, ("recordId",)).get((baseline.line_id,), (0, 0))[1]
        finally:
            for name in ARTIFACT_FILES:
                (out / name).unlink(missing_ok=True)
                (out / f"{name}{PARTIAL_SUFFIX}").unlink(missing_ok=True)
    own_peak, children_peak = _peak_memory_mb()

    with_figure = sum(1 for r in book_scored[: len(book_cells)] if r.status == STATUS_OK)
    n_scored_lines = len(book_cells) + len(single_cells)
    whole_lines = grid_counts().daily_lines  # every book line and every book control of the whole run
    write(
        f"timing panel: {n_coins} coins, {n_days} days (synthetic), {len(book_cells)} book lines ({with_figure} with a "
        f"figure), {len(book_controls)} book controls, {len(single_cells)} single-coin lines and the baseline, "
        f"{workers} worker(s)"
    )
    covered_groups = {s.group for s in book_sample}
    covered_signals = {c.signal for c in book_cells}
    write(
        f"coverage: {len(covered_groups)} of {len(grid_groups())} groups (weights, H, U) with a figure, "
        f"{len(covered_signals)} of {len(decl.BOOK_SIGNALS)} book signals, "
        f"{len({c.signal for c in single_cells})} of {len(decl.SINGLE_SIGNALS)} single-coin signals, delays "
        f"{sorted({c.delay for c in (*book_cells, *single_cells)})}"
    )
    write(f"inputs from arrays and funding_daily: {inputs_seconds:.1f} s (the 5-minute rows of layer 1 are not read)")
    write(f"features, scores of the whole panel and of the signal coins: {scores_seconds:.1f} s")
    book_total = len(book_cells) + len(book_controls)
    per_line = book_seconds / max(book_total, 1)
    write(
        f"book scoring: {book_seconds:.1f} s for {len(book_cells)} lines and {len(book_controls)} controls on "
        f"{workers} worker(s), {per_line:.2f} s a line (the whole run of {whole_lines} lines at this rate on the "
        f"same workers: {per_line * whole_lines / 3600:.2f} hours)"
    )
    write(
        f"single-coin scoring: {single_seconds:.1f} s for {len(single_cells)} lines and the baseline, "
        f"{single_seconds / max(len(single_cells), 1):.2f} s a line"
    )
    parts = (report.book, report.single, report.features)
    write(
        f"artifacts: prepare {prepare_seconds:.1f} s, write {sum(r.write_seconds for r in parts):.1f} s, "
        f"check {sum(r.check_seconds for r in parts):.1f} s, {artifacts_seconds:.1f} s in all"
    )
    check = report.book.check
    per_cell_check = report.book.check_seconds / max(check.cells_rebuilt, 1)
    whole_check = per_cell_check * whole_lines
    write(
        f"book check, funding re-derived from the settlements for {check.funding_cells_checked} of "
        f"{check.cells_rebuilt} lines (stride {check.funding_stride}): {per_cell_check:.2f} s a line, "
        f"{whole_check:.0f} s for the whole run at this rate"
    )
    if whole_check > FUNDING_CHECK_LIMIT_SECONDS and check.funding_stride <= 1:
        write(
            f"NOTE: the book check of the whole run is over {FUNDING_CHECK_LIMIT_SECONDS} s at this rate: the research "
            "lead decides whether to set FUNDING_CHECK_STRIDE to 10"
        )
    write(f"peak memory: {own_peak:.0f} MB in this process, {children_peak:.0f} MB in the largest worker process")
    write(f"lines scored: {n_scored_lines}")

    counts = grid_counts()
    delay_zero = [s for s in book_sample if s.delay == 0]
    single_trade_rows = sum(t.trade_rows for t in single_sample)
    write(
        f"book own-book rows: {len(book_sample)} lines with a figure, {sum(s.own_weights for s in book_sample)} bytes "
        f"of weights and {sum(s.own_funding for s in book_sample)} bytes of funding"
    )
    write(
        f"book twin rows: {sum(s.n_twins for s in book_sample)} twin books of {len(delay_zero)} delay-0 lines, "
        f"{sum(s.twin_weights for s in book_sample)} bytes of weights and "
        f"{sum(s.twin_funding for s in book_sample)} bytes of funding"
    )
    write(
        f"single-coin daily rows: {rows[SINGLE_DAILY_FILE]} rows, {sizes[SINGLE_DAILY_FILE]} bytes; "
        f"single-coin trade rows: {single_trade_rows} trades, {sizes[SINGLE_TRADES_FILE]} bytes"
    )
    if single_trade_rows == 0:
        write(
            "NOTE: no single-coin trade in the sample (the percentile bands need 250 days of history): "
            f"{SINGLE_TRADES_FILE} is projected at the baseline's bytes only, NOT a bound"
        )
    rates = FileRates(
        daily_per_line_day=sizes[DAILY_FILE] / max(rows[DAILY_FILE], 1),
        single_daily_per_row=sizes[SINGLE_DAILY_FILE] / max(rows[SINGLE_DAILY_FILE], 1),
        features_per_coin_day=sizes[FEATURES_FILE] / max(rows[FEATURES_FILE], 1),
        baseline_trade_bytes=baseline_trades,
        coins=n_coins,
    )
    totals: dict[int, Projection] = {}
    for days in PROJECTED_DAYS:
        projection = project_bytes(book_sample, single_sample, counts, rates, days=days)
        totals[days] = projection
        write(f"artifact size projection on {days} days ({decl.N_BOOK_CELLS} book cells with their delay arms):")
        for line in projection.lines:
            write(f"  {line}")
        for name in ARTIFACT_FILES:
            write(f"  projected bytes of {name}: {projection.files[name]}")
        write(f"  total on {days} days: {projection.total / 1e9:.3f} GB (limit {SIZE_LIMIT_BYTES / 1e9:.0f} GB)")
        if projection.missing:
            shown = ", ".join(projection.missing[:4])
            write(
                f"  NOT SAMPLED: {len(projection.missing)} kinds (first: {shown}), estimated with the largest figure "
                "of the same delay"
            )
    real = totals[REAL_DAYS]
    incomplete = projection_is_estimate(len(real.missing), single_trade_rows, n_coins)
    over = real.total > SIZE_LIMIT_BYTES
    verdict = "OVER" if over else "UNDER"
    write(
        f"projection on {REAL_DAYS} days is {verdict} the limit of {SIZE_LIMIT_BYTES} bytes "
        f"({real.total / SIZE_LIMIT_BYTES:.1%} of it)"
        + (
            f": the sample is incomplete or the panel has fewer than {TIMING_COINS} coins, so this is an estimate and "
            "not a bound"
            if incomplete
            else ""
        )
    )
    if over:
        write(f"STOP: the projection on {REAL_DAYS} days exceeds {SIZE_LIMIT_BYTES / 1e9:.0f} GB")
    write(f"PROJECTED_TOTAL_BYTES {real.total}")
    return 1 if over else 0


# 11. Command line


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.studies.c1m_carry_positioning")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--timing", action="store_true")
    parser.add_argument("--config")
    parser.add_argument("--out")
    parser.add_argument("--lines", type=int, default=len(sum(size_sample_cells(), ())))
    parser.add_argument("--days", type=int, default=TIMING_DAYS)
    parser.add_argument("--coins", type=int, default=TIMING_COINS)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """`--preflight --config FILE` and `--timing --out DIR`. Neither runs the registered study or writes a log.

    Exit 2 for a bad argument or config (`--preflight` without `--config`, `--timing` without `--out`, a bad number of
    lines, days or coins, a folder that is not empty), 1 when the config's declaration hash differs from the rebuilt one
    (preflight prints everything first) or when the size projection on the real span exceeds 40 GB.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.preflight:
            if not args.config:
                parser.error("--preflight needs --config")
            return run_preflight(args.config, print)
        if not args.out:
            parser.error("--timing needs --out")
        return run_timing(Path(args.out), args.lines, args.days, args.coins, worker_count(), print)
    except (OSError, ValueError, runner.RunnerError) as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # `-m` runs this file as `__main__`: call the imported module so that one set of classes is in use.
    from sandbox.studies import c1m_carry_positioning

    raise SystemExit(c1m_carry_positioning.main())
