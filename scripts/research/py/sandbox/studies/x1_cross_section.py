"""Study X1: cross-sectional momentum and reversal on every perp. SANDBOX, exploration, no claim.

This module plugs the cell engine (`sandbox.x1_cells`) into the runner: config, plan, look-ahead cases, run, artifacts,
report, and a timing and preflight command. It adds no statistic and no book rule. The book, the twin, the nulls and the
signals are the code the registered calibration certified (`book.py`, `costs.py`, `synth.py`), called through
`x1_cells`. The words of the study brief (`briefs/X1-cross-section.md`, draft 6) and of build briefs 28a to 28b2 govern.

The data are the `um-1d` and `um-funding` pulls and a classes file (the `x1-classes` dataset), read through
`sandbox.x1_universe`. Every bar and every funding row ends before `EXPLORE_END` (2025-01-01 00:00 UTC): the span from
there to the end of history is sealed (owner, 2026-12-02), and no figure of this module is a sealed read.

`sandbox.runner` runs the study. Look at the inputs first, from `scripts/research/py`. `--preflight` prints the counts
of the declaration and of the universe and the declaration hash that the config must hold, and exits 1 when the
config's hash is another. It computes no position, no return and no score:

    python -m sandbox.studies.x1_cross_section --preflight --config CONFIG.json

`--timing` scores a sample of lines on a synthetic panel of the real panel's shape (it starts on 2017-01-01, so that
2,900 days end before 2025-01-01), writes their artifacts into a folder that must be empty or absent, prints elapsed
seconds, the peak memory, the time of the monthly label permutation view on 4 representatives with 10 draws each and its
extrapolation to the registered 6 x 200, and the projection of the size of the artifacts of the whole run (on the real
span of 1,827 days and on 3,000), and deletes the artifacts. It prints no figure of a cell:

    python -m sandbox.studies.x1_cross_section --timing --out TEMP_DIR [--lines N] [--days D] [--coins C]

The environment variable X1_WORKERS (default 1, at most 6) sets the number of worker processes. The config has no key
for it, and it changes no result. The registered study itself is only run by the runner.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import re
import resource
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from sandbox import EXPLORE_END, EXPLORE_END_MS, book, costs, pulls, runner, synth, x1_cells, x1_preflight
from sandbox.calibrate_x1 import code_digest
from sandbox.causality import CausalCase
from sandbox.runlog import MARK
from sandbox.runner import Context, Planned, Result, Segment, StudyOutput, Year
from sandbox.x1_cells import ControlResult
from sandbox.x1_declaration import (
    FEE,
    FINGERPRINT_NAMES,
    MODULE_SEED,
    N_CELLS,
    N_CONTROLS,
    N_TRIAL_LINES,
    NULL_RESAMPLES,
    SIGN_DRAWS,
    SIGN_SEED,
    TAIL_BPS,
    VIEW_TAIL_BPS,
    Declaration,
    build_declaration,
    control_ids,
    declaration_hash,
    expand_cells,
    skip_values,
    trial_lines,
)
from sandbox.x1_universe import UniverseData, iso_day, load_classes, load_universe

STUDY_ID = "x1-cross-section"
CONFIG_KEYS = ("include_holdout_a", "include_lockbox", "seed", "sign_seed", "datasets", "declarationHash")
CLASSES_ID = "x1-classes"
BARS_ID = "um-1d"
FUNDING_ID = "um-funding"
DATASET_KINDS = {CLASSES_ID: "file", BARS_ID: "sums", FUNDING_ID: "sums"}
NULL_NAME = "studentized-block-bootstrap"
SEGMENT_LABEL = "book"
BOOK_CELL = "cell"  # the `book` value of a cell's own book in weights.parquet and funding.parquet
TWIN_PREFIX = "twin-"  # the `book` value of a twin is `twin-<lag>`, the lags being those of `book.stale_lags`
DAY_MS = book.DAY_MS
DAILY_FILE = "daily.parquet"
WEIGHTS_FILE = "weights.parquet"
FUNDING_FILE = "funding.parquet"
ARTIFACT_FILES = (DAILY_FILE, WEIGHTS_FILE, FUNDING_FILE)
PARTIAL_SUFFIX = ".partial"
CONSISTENCY_TOL = 1e-12
ROLLING_DAYS = 365
# The size check of build brief 28b2: above this the study does not run and the format goes back to the research lead.
SIZE_LIMIT_BYTES = 40 * 10**9
# The real panel, 2020-01-01 to 2024-12-31 inclusive, holds 366 + 365 + 365 + 365 + 366 days. The stop rule is judged on
# it. The brief's "about 3,000 days" is projected too, as a second figure.
REAL_DAYS = 1_827
PROJECTED_DAYS = (REAL_DAYS, 3_000)
PARQUET_COMPRESSION = "zstd"
# The per-coin funding check (build brief 28b2b, S2b): every cell's books are checked against the raw settlements when
# the stride is 1, a seeded sample of one cell in `stride` otherwise. Not a registered seed.
# CHOICE: the stride is 1 (every line with a figure). The timing command prints the seconds of the whole check: above
# 300 s on the timing panel the stride is to be set to 10, as the brief says.
FUNDING_CHECK_STRIDE = 1
FUNDING_CHECK_SEED = 5_150_707
FUNDING_CHECK_LIMIT_SECONDS = 300
HOUR_MS = 3_600_000
# The monthly label permutation (brief 28c, view 2): six declared representatives of the grid at delay 0, 200 draws
# each.
# PERMUTATION_SEED is this view's own seed. It is NOT a registered seed of any other study or of this one's nulls (the
# scan 20261202, the calibration 20261203, E2 20261204 and 20261205, X1's module seed 20261206 and sign seed 20261207).
PERMUTATION_SEED = 20261208
PERMUTATION_DRAWS = 200
PERMUTATION_L = 30
PERMUTATION_H = 7
PERMUTATION_U = 100
PERMUTATION_WEIGHTS = "q5"
# CHOICE: `skip_values(30)` gives two skips, (0, 7). The brief says "the skip value that `skip_values(30)` gives", and a
# skip of 0 needs no lookup, so the representatives take the second one, 7 (the momentum that skips the last week).
PERMUTATION_SKIP = skip_values(PERMUTATION_L)[1]
# The timing command times the view on 4 of the 6 representatives with 10 draws each.
TIMING_VIEW_CELLS = 4
TIMING_VIEW_DRAWS = 10
# The statistic of a sign draw that this module reads is the engine's: see `x1_cells.CellResult.sign_t`.
TERMINATE_CODE = 128 + int(signal.SIGTERM)
# A day number since 1970-01-01: 2017-01-01. 2,900 days from it end on 2024-12-09, before the end of exploration.
TIMING_START_DAY = 17_167
# Not a registered seed (the scan 20261202, the calibration 20261203, E2 20261204 and 20261205, X1 20261206 and
# 20261207): the timing panel only has to have the shape of the real one.
TIMING_SEED = 515_151
TIMING_DAYS = 2_900
# The lookbacks of the cells that size the artifacts (`ret`, no skip): the shortest and the longest with three twins.
# A group whose grid drops L = 1 (U = 100 with H = 1) also samples `SIZE_SAMPLE_FALLBACK`, so that its figure is still
# a bound over the lookbacks the group holds.
SIZE_SAMPLE_LOOKBACKS = (1, 30)
SIZE_SAMPLE_FALLBACK = 7
TIMING_COINS = 400
SHARDS = 6
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_CONTROL_RE = re.compile(r"x1-ew-H([1-9][0-9]*)-U([1-9][0-9]*)")

DAILY_SCHEMA = pa.schema(
    [
        ("cell", pa.string()),
        ("day", pa.int64()),
        ("gross", pa.float64()),
        ("cost", pa.float64()),
        ("funding", pa.float64()),
        ("netExFunding", pa.float64()),
        ("net", pa.float64()),
        ("testedGross", pa.float64()),
        ("testedNet", pa.float64()),
        ("held", pa.int32()),
    ]
)
WEIGHTS_SCHEMA = pa.schema(
    [
        ("book", pa.string()),
        ("cell", pa.string()),
        ("day", pa.int64()),
        ("symbol", pa.string()),
        ("weight", pa.float64()),
        ("traded", pa.float64()),
        ("cost", pa.float64()),
    ]
)
FUNDING_SCHEMA = pa.schema(
    [
        ("book", pa.string()),
        ("cell", pa.string()),
        ("day", pa.int64()),
        ("symbol", pa.string()),
        ("funding", pa.float64()),
    ]
)

HEADER_LINES = (
    f"{MARK}.",
    "History ends 2025-01-01 (exploration end, exclusive). No figure here is a sealed read.",
)

__all__ = [
    "ARTIFACT_FILES",
    "ArtifactReport",
    "BARS_ID",
    "BookRows",
    "CLASSES_ID",
    "CONFIG_KEYS",
    "FUNDING_ID",
    "NULL_NAME",
    "PERMUTATION_DRAWS",
    "PERMUTATION_SEED",
    "SIZE_LIMIT_BYTES",
    "ArtifactError",
    "CheckSummary",
    "ConfigError",
    "FamilyShare",
    "PermutationFigure",
    "Settings",
    "SizeSample",
    "Terminated",
    "book_rows",
    "causal_cases",
    "check_artifacts",
    "controls",
    "cost_text",
    "expected_books",
    "family_wise_share",
    "funding_from_index",
    "funding_index",
    "funding_of",
    "label_permutation_view",
    "lines",
    "main",
    "parse_config",
    "permutation_cells",
    "permute_scores",
    "plan",
    "project_artifact_bytes",
    "rebuild_declaration",
    "rolling_sums",
    "run",
    "size_sample_cells",
    "to_result",
    "write_artifacts",
]


class ConfigError(ValueError):
    """The config or the declaration it names is refused."""


class ArtifactError(ValueError):
    """The artifacts do not add up to the figures of the run."""


# 1. Config


@dataclass(frozen=True)
class Settings:
    """The validated config. The number of workers is not a key: it comes from `X1_WORKERS` only."""

    module_seed: int
    sign_seed: int
    declaration_hash: str
    classes_id: str
    bars_id: str
    funding_id: str


def _plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def parse_config(config: object) -> Settings:
    """Validate every key of this study's config and return it. Unknown or missing keys are refused, nothing is coerced.

    `seed` is the module seed and `sign_seed` the sign-draw seed: both must equal the declared constants, so no config
    can change the grid or a null. `include_holdout_a` and `include_lockbox` must be true: the study reads the whole
    history before 2025-01-01. `datasets` holds exactly the classes file (`x1-classes`, kind file) and the two pulls
    (`um-1d` and `um-funding`, kind sums). A key that is not listed here, `workers` included, is refused.
    """
    if not isinstance(config, dict):
        raise ConfigError(f"config must be a dict, got {type(config).__name__}")
    missing = [key for key in CONFIG_KEYS if key not in config]
    unknown = sorted(set(config) - set(CONFIG_KEYS))
    if missing or unknown:
        raise ConfigError(f"config keys: missing {missing}, unknown {unknown}")
    for flag in ("include_holdout_a", "include_lockbox"):
        if config[flag] is not True:
            raise ConfigError(f"config[{flag!r}] must be true: X1 reads the whole history before 2025-01-01")
    if not _plain_int(config["seed"]) or config["seed"] != MODULE_SEED:
        raise ConfigError(f"config['seed'] must be the module seed {MODULE_SEED}")
    if not _plain_int(config["sign_seed"]) or config["sign_seed"] != SIGN_SEED:
        raise ConfigError(f"config['sign_seed'] must be the sign seed {SIGN_SEED}")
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
    return Settings(
        module_seed=MODULE_SEED,
        sign_seed=SIGN_SEED,
        declaration_hash=declared,
        classes_id=CLASSES_ID,
        bars_id=BARS_ID,
        funding_id=FUNDING_ID,
    )


def lines() -> tuple[book.Cell, ...]:
    """The charged trial lines in declaration order. A function so that a test can shorten the run."""
    return trial_lines()


def controls() -> tuple[str, ...]:
    """The control lines. A function so that a test can shorten the run."""
    return control_ids()


# 2. Declaration and universe


def rebuild_declaration(paths: Mapping[str, Path], datasets: Sequence[Mapping[str, str]]) -> tuple[Declaration, str]:
    """The declaration of the grid for the classes file and the fingerprints of this run, and its hash.

    `datasets` is the runner's `[{id, sha256}]`. The classes file is hashed again and must equal its fingerprint.
    """
    classes = load_classes(paths[CLASSES_ID])
    sha = {str(d["id"]): str(d["sha256"]) for d in datasets}
    if sha.get(CLASSES_ID) != classes.file_sha256:
        raise ConfigError("the classes file changed after the runner fingerprinted it")
    declaration = build_declaration(classes, {name: sha[name] for name in FINGERPRINT_NAMES}, code_digest())
    return declaration, declaration_hash(declaration)


_MARKET: dict[str, UniverseData] = {}


def load_market(paths: Mapping[str, Path]) -> UniverseData:
    """The universe of the `um-1d` and `um-funding` pulls under the classes file. Reads files."""
    return load_universe(
        pulls.open_pull(paths[BARS_ID]), pulls.open_pull(paths[FUNDING_ID]), load_classes(paths[CLASSES_ID])
    )


def _market_key(context: Context) -> str:
    return f"{context.config_hash}:{context.commit}"


def _universe_label(U: int) -> str:
    return f"top-{U}-by-quote-volume"


def _line_universe(control_id: str) -> str:
    match = _CONTROL_RE.fullmatch(control_id)
    # CHOICE: the flat baseline holds no coin, so its universe reads "none".
    return "none" if match is None else _universe_label(int(match.group(2)))


# 3. Plan, look-ahead cases


def plan(context: Context) -> list[Planned]:
    """The trial lines (3,360), then the controls (10), each of configurations 1.

    Refused: a config that `parse_config` refuses, and a declaration hash that differs from the one rebuilt here from
    the classes file, the fingerprints of the two pulls and the code of `sandbox/`. The universe is read here, so the
    span of every record is the panel's first day to the end of its last day, which cannot pass the end of exploration.
    """
    settings = parse_config(context.config)
    x1_cells.worker_count()  # a bad X1_WORKERS is refused before the runner charges the run
    _, rebuilt = rebuild_declaration(context.paths, context.datasets)
    if rebuilt != settings.declaration_hash:
        raise ConfigError(
            f"the declaration hash of the config ({settings.declaration_hash}) differs from the rebuilt one ({rebuilt})"
        )
    # The runner has just reset its count of refused rows, so this run has to read the files itself.
    _MARKET.clear()
    universe = load_market(context.paths)
    _MARKET[_market_key(context)] = universe
    span = (int(universe.panel.days[0]), int(universe.panel.days[-1]) + DAY_MS)
    planned = [
        Planned(
            record_id=book.cell_id(cell),
            kind="trial",
            universe=_universe_label(cell.U),
            span=span,
            input="price-ohlcv",
            horizon="1d",
            target="relative-rank",
            configurations=1,
        )
        for cell in lines()
    ]
    planned.extend(
        Planned(
            record_id=control_id,
            kind="control",
            universe=_line_universe(control_id),
            span=span,
            input="price-ohlcv",
            horizon="1d",
            target="control",
            configurations=1,
        )
        for control_id in controls()
    )
    return planned


def causal_cases(context: Context | None = None) -> list[CausalCase]:
    """The eight look-ahead cases of `x1_cells.causal_cases`, on synthetic frames."""
    return x1_cells.causal_cases()


# 4. Results


def cost_text() -> str:
    """The cost model of every line, as the runner records it."""
    tiers = ", ".join(f"{bps:g} bps up to rank {upper}" for upper, bps in costs.SLIPPAGE_TIERS)
    return (
        f"taker fee {FEE * 1e4:g} bps a side plus slippage by volume rank ({tiers}, {TAIL_BPS:g} bps beyond rank "
        f"{costs.SLIPPAGE_TIERS[-1][0]} or unranked; the ten signal coins pay the larger of that tier and their own "
        "figure), funding from every settlement of the pull; views at tails of "
        f"{VIEW_TAIL_BPS[1]:g} and {VIEW_TAIL_BPS[0]:g} bps"
    )


def _finite_or_none(value: float | None) -> float | None:
    return None if value is None or not math.isfinite(value) else float(value)


def _years(figures: Sequence[Any]) -> tuple[Year, ...]:
    return tuple(Year(year=y.year, n=y.n, gross=y.gross, net=y.net) for y in figures)


def to_result(record_id: str, scored: x1_cells.CellResult | ControlResult) -> Result:
    """The runner's `Result` of one scored line: one segment `book`.

    A trial has the observed tested t, its bootstrap draws (finite, so that the runner's p equals the engine's) and the
    extras `pSign`, `tail25Net`, `tail10Net` and `exits` (the number of missing-bar exits on the series' days).
    A control has its raw sums and years and no null. A line with no figure has a segment with no years and every
    figure None.
    """
    cost = cost_text()
    if scored.status != x1_cells.STATUS_OK:
        note = (
            f"no figure: the series has {scored.n_days} days, fewer than {book.MIN_STAT_DAYS}, "
            "or a constant tested series"
        )
        return Result(record_id=record_id, cost=cost, segments=(Segment(label=SEGMENT_LABEL),), notes=note)
    if isinstance(scored, ControlResult):
        segment = Segment(
            label=SEGMENT_LABEL, years=_years(scored.years or ()), gross=scored.gross_sum, net=scored.net_sum
        )
        return Result(record_id=record_id, cost=cost, segments=(segment,))
    extra = {
        "pSign": _finite_or_none(scored.p_sign),
        "tail25Net": _finite_or_none(scored.net_tail25),
        "tail10Net": _finite_or_none(scored.net_tail10),
        "exits": _finite_or_none(scored.exits),
    }
    segment = Segment(
        label=SEGMENT_LABEL,
        years=_years(scored.years or ()),
        gross=scored.gross_sum,
        net=scored.net_sum,
        observed=scored.observed,
        null_draws=scored.null_draws,
        null_name=NULL_NAME,
        extra=extra,
    )
    return Result(record_id=record_id, cost=cost, segments=(segment,))


# 5. Artifacts


def expected_books(cell: book.Cell) -> tuple[str, ...]:
    """The `book` values written for a line: a delay-0 cell holds its own book and its twins, a delay-1 cell its own."""
    if cell.delay == 1:
        return (BOOK_CELL,)
    return (BOOK_CELL, *(f"{TWIN_PREFIX}{lag}" for lag in book.stale_lags(cell)))


def _cell_book(prep: x1_cells.Prepared, cell: book.Cell) -> book.Book:
    """The cell's own book, as `book.twin_books` builds it (the twins are not needed here)."""
    fresh = book.restrict(prep.score(cell.signal, cell.L, cell.S), book.stale_lags(cell))
    built = book.run_book(
        prep.panel,
        prep.R,
        prep.last_bar,
        fresh,
        prep.rank,
        prep.cost50,
        prep.rate_open,
        prep.rate_intraday,
        H=cell.H,
        U=cell.U,
        weights=cell.weights,
        delay=cell.delay,
    )
    return book.mirror(built) if cell.direction == "rev" else built


def _growth(prep: x1_cells.Prepared) -> np.ndarray:
    return 1.0 + np.where(np.isfinite(prep.R), prep.R, 0.0)


def _funding_dense(prep: x1_cells.Prepared, W: np.ndarray) -> np.ndarray:
    """The funding charged per day and coin from the weights alone (the writer's; the check does not use it).

    A settlement at 00:00 UTC of day d is charged on the notional held at the close of day d - 1 (the weight of that day
    times its growth), any other settlement of day d on the weight of day d (study brief, "The book", point 6).
    """
    arriving = np.zeros_like(W)
    arriving[1:] = W[:-1] * _growth(prep)[:-1]
    return prep.rate_open * arriving + prep.rate_intraday * W


def _trade_split(prep: x1_cells.Prepared, cell: book.Cell) -> tuple[np.ndarray, np.ndarray]:
    """The notional traded per day and coin split in two: the rebuild trades and the missing-bar exits.

    `book.run_book` only returns their sum (`Book.traded`) and its cost per day, but a rebuild trade pays the cost of
    the decision, `delay` days before the fill, and an exit the cost of the day before it, so for a delay of 1 the
    cost of a coin-day needs the split. This is the tranche accounting of `run_book` for the trades alone, scaled by
    1 / H. The caller refuses a split whose sum differs from `Book.traded` or whose cost differs from `Book.cost`.

    # CHOICE: the loop repeats the trade accounting of `book.run_book` (the book file is certified and not edited here).
    # A drift between the two shows as an `ArtifactError` when the artifacts are written.
    """
    panel = prep.panel
    t_len, n_coins = panel.open.shape
    fresh = book.restrict(prep.score(cell.signal, cell.L, cell.S), book.stale_lags(cell))
    bar = book.has_bar(panel)
    target = book.target_weights(fresh, prep.rank, bar, U=cell.U, weights=cell.weights)
    day_number = panel.days // DAY_MS
    growth = _growth(prep)
    rebuilt = np.zeros((t_len, n_coins))
    leaving = np.zeros((t_len, n_coins))
    carried: dict[int, np.ndarray] = {}
    H, delay = cell.H, cell.delay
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
        left = prep.last_bar[f : e + 1]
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


def _cost_matrix(prep: x1_cells.Prepared, cell: book.Cell, cell_book: book.Book) -> np.ndarray:
    """The cost of a side paid per day and coin by the cell's own book (the sum over the coins is `Book.cost`).

    A delay of 0: the traded notional times the cost of the day before the fill (the decision and the exit read the same
    row). A delay of 1: a rebuild trade pays the cost of two days before the fill and an exit that of the day before it.
    """
    c = prep.cost50
    cost = np.zeros_like(cell_book.traded)
    if cell.delay == 0:
        cost[1:] = cell_book.traded[1:] * c[:-1]
    else:
        rebuilt, leaving = _trade_split(prep, cell)
        if np.max(np.abs(rebuilt + leaving - cell_book.traded), initial=0.0) > CONSISTENCY_TOL:
            raise ArtifactError(f"{book.cell_id(cell)}: the trade split does not add up to the traded notional")
        cost[2:] += rebuilt[2:] * c[:-2]
        cost[1:] += leaving[1:] * c[:-1]
    if np.max(np.abs(cost.sum(axis=1) - cell_book.cost), initial=0.0) > CONSISTENCY_TOL:
        raise ArtifactError(f"{book.cell_id(cell)}: the cost per coin does not add up to the cost of the book")
    return cost


@dataclass(frozen=True)
class BookRows:
    """The rows of one book of one line, as columns of arrays: its weights rows and its funding rows."""

    book: str
    weights: dict[str, np.ndarray]
    funding: dict[str, np.ndarray]


def _rows_of(
    prep: x1_cells.Prepared, name: str, built: book.Book, cost_matrix: np.ndarray | None, start: int
) -> BookRows:
    """Weights: a row per day and coin with a weight held after the day's open or a notional traded at it, from the day
    before the series starts (the funding of the first day needs the weight held before it). Funding: a row per day of
    the series and coin with a charge. `cost_matrix` None means a book that pays no cost (a twin)."""
    W, traded = built.W, built.traded
    first = max(start - 1, 0)
    day_idx, coin_idx = np.nonzero((W[first:] != 0.0) | (traded[first:] != 0.0))
    day_idx = day_idx + first
    days = prep.panel.days
    symbols = np.asarray(prep.panel.symbols)
    weights = {
        "day": days[day_idx],
        "symbol": symbols[coin_idx],
        "weight": W[day_idx, coin_idx],
        "traded": traded[day_idx, coin_idx],
        "cost": np.zeros(len(day_idx)) if cost_matrix is None else cost_matrix[day_idx, coin_idx],
    }
    fund = _funding_dense(prep, W)
    f_day, f_coin = np.nonzero(fund[start:] != 0.0)
    f_day = f_day + start
    funding = {"day": days[f_day], "symbol": symbols[f_coin], "funding": fund[f_day, f_coin]}
    return BookRows(name, weights, funding)


def book_rows(prep: x1_cells.Prepared, cell: book.Cell, result: x1_cells.CellResult) -> list[BookRows]:
    """The books written for one cell with a figure, from the day before its series starts.

    A delay-0 cell: its own book (`book` value `cell`) and every twin book (`twin-<lag>`), as `book.twin_books` builds
    them. A delay-1 cell: its own book only. The scan's series builder reads these rows (study brief, "What the scan
    reads"): `daily.parquet`'s tested columns of a delay-0 cell come from its cell and twin books alone.
    """
    start = int(result.start or 0)
    if cell.delay == 1:
        own = _cell_book(prep, cell)
        return [_rows_of(prep, BOOK_CELL, own, _cost_matrix(prep, cell, own), start)]
    own, twins = book.twin_books(
        prep.panel,
        prep.R,
        prep.last_bar,
        prep.score(cell.signal, cell.L, cell.S),
        prep.rank,
        prep.cost50,
        prep.rate_open,
        prep.rate_intraday,
        cell=cell,
    )
    out = [_rows_of(prep, BOOK_CELL, own, _cost_matrix(prep, cell, own), start)]
    for lag, twin in zip(book.stale_lags(cell), twins, strict=True):
        out.append(_rows_of(prep, f"{TWIN_PREFIX}{lag}", twin, None, start))
    return out


def _table(schema: pa.Schema, cell_id: str, book_name: str, columns: Mapping[str, np.ndarray]) -> pa.Table:
    n = len(next(iter(columns.values())))
    data: dict[str, Any] = {}
    for field in schema:
        if field.name == "cell":
            data["cell"] = pa.array([cell_id] * n, pa.string())
        elif field.name == "book":
            data["book"] = pa.array([book_name] * n, pa.string())
        else:
            data[field.name] = pa.array(columns[field.name], field.type)
    return pa.table(data, schema=schema)


def _daily_table(line_id: str, scored: x1_cells.CellResult | ControlResult) -> pa.Table:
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
    table = _table(DAILY_SCHEMA, line_id, BOOK_CELL, columns)
    if tested_gross is None:
        # A control has no tested series: the two columns hold nulls and not NaN.
        nulls = pa.nulls(n, pa.float64())
        for name in ("testedGross", "testedNet"):
            table = table.set_column(DAILY_SCHEMA.get_field_index(name), name, nulls)
    return table


def _line_ids(cells: Sequence[book.Cell], control_list: Sequence[str]) -> list[str]:
    return [*(book.cell_id(c) for c in cells), *control_list]


def _is_written_cell(result: x1_cells.CellResult | ControlResult) -> bool:
    """A cell with a figure, of either delay, has its books in `weights.parquet` and `funding.parquet`."""
    return isinstance(result, x1_cells.CellResult) and result.status == x1_cells.STATUS_OK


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


@dataclass(frozen=True)
class CheckSummary:
    """What `check_artifacts` verified, for the report's artifact section: counts and the funding sample."""

    lines: int
    cells_rebuilt: int
    books_rebuilt: int
    funding_stride: int
    funding_seed: int
    funding_cells_checked: int


@dataclass(frozen=True)
class ArtifactReport:
    """What `write_artifacts` wrote: the names, the rows of each file, the compressed bytes per cell and the check."""

    names: tuple[str, ...]
    rows: Mapping[str, int]
    weights_bytes: Mapping[str, int]
    funding_bytes: Mapping[str, int]
    daily_bytes: int
    file_bytes: Mapping[str, int]
    check: CheckSummary
    write_seconds: float
    check_seconds: float


def write_artifacts(
    prep: x1_cells.Prepared,
    funding_frames: Mapping[str, pd.DataFrame],
    cells: Sequence[book.Cell],
    control_list: Sequence[str],
    scored: Sequence[x1_cells.CellResult | ControlResult],
    run_dir: Path,
    *,
    keep: bool = True,
) -> ArtifactReport:
    """Write `daily.parquet` (every line with a figure), `weights.parquet` and `funding.parquet` (the books of every
    cell with a figure, both delays), once, and check that they reproduce the figures of the run.

    A delay-0 cell writes its own book (`book` value `cell`) and its twin books (`twin-<lag>`), a delay-1 cell its own
    book, so that the scan can rebuild `testedGross` and `testedNet` of every delay-0 cell and the net of every delay-1
    line from the stored books alone. One row group per line in `daily.parquet`, one per cell and book in the two
    others.

    The files are written under a `.partial` name, read back and checked with `check_artifacts` (which needs the raw
    funding frames of the pull), and only then renamed. On any failure (an interrupt or a SIGTERM
    included) every partial file and every final name is removed and the error is raised again, so a failed run leaves
    no artifact. The caller builds every
    section of the report that does not describe the artifacts BEFORE this call: it is the last step that can fail.

    # CHOICE: `daily.parquet` holds the controls too (their `testedGross` and `testedNet` are null), and the flat
    # baseline a row for every day of the panel. `funding.parquet` carries a `book` column like `weights.parquet`, which
    # the spec's column list does not name, because the twin books pay funding too.
    With `keep` false the three files are deleted after the check (the timing command measures their size and leaves
    nothing behind).
    """
    ids = _line_ids(cells, control_list)
    if len(ids) != len(scored):
        raise ValueError("one result is needed for every line")
    run_dir.mkdir(parents=True, exist_ok=True)
    partial = {name: run_dir / f"{name}{PARTIAL_SUFFIX}" for name in ARTIFACT_FILES}
    final = {name: run_dir / name for name in ARTIFACT_FILES}
    for path in (*partial.values(), *final.values()):
        if path.exists():
            raise ArtifactError(f"{path.name} exists already: the artifacts are written once")
    schemas = {
        name: schema.with_metadata({b"mark": MARK.encode("utf-8")})
        for name, schema in ((DAILY_FILE, DAILY_SCHEMA), (WEIGHTS_FILE, WEIGHTS_SCHEMA), (FUNDING_FILE, FUNDING_SCHEMA))
    }
    rows = dict.fromkeys(ARTIFACT_FILES, 0)
    try:
        started = time.perf_counter()
        with (
            pq.ParquetWriter(partial[DAILY_FILE], schemas[DAILY_FILE], compression=PARQUET_COMPRESSION) as daily,
            pq.ParquetWriter(partial[WEIGHTS_FILE], schemas[WEIGHTS_FILE], compression=PARQUET_COMPRESSION) as weights,
            pq.ParquetWriter(partial[FUNDING_FILE], schemas[FUNDING_FILE], compression=PARQUET_COMPRESSION) as funding,
        ):
            for k, result in enumerate(scored):
                if result.status != x1_cells.STATUS_OK:
                    continue
                table = _daily_table(ids[k], result)
                daily.write_table(table)
                rows[DAILY_FILE] += table.num_rows
                if k < len(cells) and _is_written_cell(result):
                    for part in book_rows(prep, cells[k], result):  # type: ignore[arg-type]
                        if len(part.weights["day"]):
                            wt = _table(WEIGHTS_SCHEMA, ids[k], part.book, part.weights)
                            weights.write_table(wt)
                            rows[WEIGHTS_FILE] += wt.num_rows
                        if len(part.funding["day"]):
                            ft = _table(FUNDING_SCHEMA, ids[k], part.book, part.funding)
                            funding.write_table(ft)
                            rows[FUNDING_FILE] += ft.num_rows
        write_seconds = time.perf_counter() - started
        started = time.perf_counter()
        summary = check_artifacts(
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
            names=ARTIFACT_FILES,
            rows=rows,
            weights_bytes=_bytes_by_cell(partial[WEIGHTS_FILE]) if rows[WEIGHTS_FILE] else {},
            funding_bytes=_bytes_by_cell(partial[FUNDING_FILE]) if rows[FUNDING_FILE] else {},
            daily_bytes=partial[DAILY_FILE].stat().st_size,
            file_bytes={name: partial[name].stat().st_size for name in ARTIFACT_FILES},
            check=summary,
            write_seconds=write_seconds,
            check_seconds=check_seconds,
        )
        if keep:
            # CHOICE: the three renames cannot be one step of the operating system. Any failure from here on removes
            # all three final names, whether or not the rename of each had happened (an interrupt can land between a
            # rename and the bookkeeping of it): their absence was checked at entry and the run folder is unique to this
            # run, so every final file that exists then is this call's.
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


# 5b. The consistency check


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


def _settlement_funding(
    prep: x1_cells.Prepared, frames: Mapping[str, pd.DataFrame], W: np.ndarray, start: int
) -> np.ndarray:
    """The funding of a book per day and coin from the RAW settlements of the pull, written apart from the writer's.

    Each settlement time is rounded to the hour as the engine rounds it. One at 00:00 UTC of day d is charged on the
    previous day's weight times its growth, any other on the weight of its own day, a long paying a positive rate. A
    settlement outside the panel's days is ignored. Coins the book never holds are skipped (their funding is zero).
    """
    t_len = W.shape[0]
    day0 = int(prep.panel.days[0])
    growth = _growth(prep)
    out = np.zeros_like(W)
    for j in np.flatnonzero((W != 0.0).any(axis=0)):
        frame = frames.get(prep.panel.symbols[j])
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
    prep: x1_cells.Prepared, cell: book.Cell, name: str, traded: np.ndarray, cost_col: np.ndarray, where: str
) -> None:
    """A twin pays no cost. A delay-0 cell's cost column is its traded notional times the cost of the day before the
    fill. A delay-1 cell's lies between that notional times the cost of one day before and of two days before the fill
    (the split of rebuild trades and exits is the writer's, and the sum over coins is checked by the rebuilt net)."""
    c = prep.cost50
    if name != BOOK_CELL:
        if np.any(cost_col != 0.0):
            raise ArtifactError(f"{where}: the cost column of a twin book must be zero")
        return
    newer = np.zeros_like(c)
    newer[1:] = c[:-1]
    if cell.delay == 0:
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
    prep: x1_cells.Prepared,
    frames: Mapping[str, pd.DataFrame],
    grid: _Grid,
    cell: book.Cell,
    result: x1_cells.CellResult,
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
    r_fill = np.where(np.isfinite(prep.R), prep.R, 0.0)
    names = expected_books(cell)
    built: dict[str, book.Book] = {}
    for name in names:
        w_cols, f_cols = parts[name]
        where = f"{line_id} {name}"
        _refuse_early_rows(grid, w_cols, start - 1, where, "weights")
        _refuse_early_rows(grid, f_cols, start, where, "funding")
        w = _dense(grid, w_cols, ("weight", "traded", "cost"), where)
        f = _dense(grid, f_cols, ("funding",), where)
        W, traded, cost_col, fund = w["weight"], w["traded"], w["cost"], f["funding"]
        _check_cost_column(prep, cell, name, traded, cost_col, where)
        if settlements and not _close(fund[start:], _settlement_funding(prep, frames, W, start)):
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
    if cell.delay == 0:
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


def _columns(file: pq.ParquetFile, group: int | None, names: Sequence[str]) -> dict[str, np.ndarray] | None:
    if group is None:
        return None
    table = file.read_row_group(group)
    out = {name: table.column(name).to_numpy() for name in names if name != "symbol"}
    out["symbol"] = np.asarray(table.column("symbol").to_pandas())
    return out


DAILY_COLUMNS = ("day", "gross", "cost", "funding", "netExFunding", "net", "held")


def check_artifacts(
    prep: x1_cells.Prepared,
    funding_frames: Mapping[str, pd.DataFrame],
    cells: Sequence[book.Cell],
    control_list: Sequence[str],
    scored: Sequence[x1_cells.CellResult | ControlResult],
    daily_path: Path,
    weights_path: Path,
    funding_path: Path,
) -> CheckSummary:
    """Read the three files back and refuse (ArtifactError) anything they do not reproduce.

    Groups: `daily.parquet` holds exactly one row group for every line with a figure, a planned line and no other, and
    `weights.parquet` and `funding.parquet` at most one per cell and book of a cell with a figure (a missing group is an
    empty book, which the rebuild then tests). A duplicate group, an id that is not a planned line, a control or a line
    with no figure in the weights, and a book that the cell does not write are refused.

    Lines: the rows of every line must equal the arrays of its result exactly, and `netExFunding` and `net` must be
    gross less cost, less funding (within 1e-12). Every cell with a figure is rebuilt from its stored books with
    `_rebuild_line` (the delay-0 cells' tested columns from their twin books too), and a delay-1 line must start on the
    day of its delay-0 line. The funding rows of every book are re-derived from the raw settlements of the pull for
    every line (`FUNDING_CHECK_STRIDE` 1) or a seeded sample of one in the stride.
    """
    ids = _line_ids(cells, control_list)
    if len(ids) != len(scored):
        raise ValueError("one result is needed for every line")
    n_cells = len(cells)
    panel = prep.panel
    grid = _Grid(day0=int(panel.days[0]), shape=panel.open.shape, coins=pd.Index(panel.symbols))
    daily_file = pq.ParquetFile(daily_path)
    w_file = pq.ParquetFile(weights_path)
    f_file = pq.ParquetFile(funding_path)
    planned = set(ids)
    with_figure = {ids[k] for k, r in enumerate(scored) if r.status == x1_cells.STATUS_OK}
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
        if result.status != x1_cells.STATUS_OK:
            continue
        table = daily_file.read_row_group(d_groups[(line_id,)])
        daily = {name: table.column(name).to_numpy() for name in DAILY_COLUMNS}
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
        cell = written[line_id]
        if cell.delay == 1:
            partner = position.get(book.cell_id(replace(cell, delay=0)))
            if partner is not None:
                other = scored[partner]
                if other.status == x1_cells.STATUS_OK and other.start != result.start:  # type: ignore[union-attr]
                    raise ArtifactError(f"{line_id}: a delay-1 line must start on the day of its delay-0 line")
        parts = {
            name: (
                _columns(w_file, w_groups.get((line_id, name)), ("day", "symbol", "weight", "traded", "cost")),
                _columns(f_file, f_groups.get((line_id, name)), ("day", "symbol", "funding")),
            )
            for name in expected_books(cell)
        }
        settlements = line_id in sample
        books_rebuilt += _rebuild_line(
            prep,
            funding_frames,
            grid,
            cell,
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


FundingIndex = dict[tuple[str, str, str], tuple[np.ndarray, np.ndarray]]


def funding_index(table: pd.DataFrame) -> FundingIndex:
    """`funding.parquet` read into a frame (columns `book`, `cell`, `day`, `symbol`, `funding`), grouped once: each
    `(cell, book, symbol)` to its days (ascending) and the funding charged on them."""
    index: FundingIndex = {}
    for (cell, book_name, symbol), part in table.groupby(["cell", "book", "symbol"], sort=False):
        ordered = part.sort_values("day")
        index[(str(cell), str(book_name), str(symbol))] = (
            ordered["day"].to_numpy(dtype=np.int64),
            ordered["funding"].to_numpy(dtype=np.float64),
        )
    return index


def funding_from_index(index: FundingIndex, cell: str, symbol: str, day: int, *, book_name: str = BOOK_CELL) -> float:
    """The funding charged to a cell's book on a coin and a UTC day (ms) by binary search in `funding_index`; 0.0 if no
    row. The scan must read the funding through this and not through `funding_of`."""
    got = index.get((cell, book_name, symbol))
    if got is None:
        return 0.0
    days, values = got
    i = int(np.searchsorted(days, day))
    return float(values[i]) if i < len(days) and days[i] == day else 0.0


def funding_of(table: pd.DataFrame, cell: str, symbol: str, day: int, *, book_name: str = BOOK_CELL) -> float:
    """The funding charged to a cell's book on a coin and a UTC day (ms), from `funding.parquet`; 0.0 if no row.

    `table` is `funding.parquet` read into a frame. A row exists only for a coin-day with a charge, so an absent row is
    a zero charge. This scans the whole frame on every call: a scan over many coin-days must build `funding_index` once
    and call `funding_from_index`.
    """
    pick = (table["cell"] == cell) & (table["book"] == book_name) & (table["symbol"] == symbol) & (table["day"] == day)
    return float(table.loc[pick, "funding"].sum())


# 6. Size projection


@dataclass(frozen=True)
class SizeSample:
    """The compressed bytes written for one cell (all its books, both files) in a group `(weights, H, U)`, and the days
    of its series."""

    group: tuple[str, int, int]
    delay: int
    cell_id: str
    bytes: int
    days: int


def grid_group_counts() -> dict[tuple[str, int, int], int]:
    """The delay-0 cells of the grid per group `(weights, H, U)`. Every one has a delay-1 partner in the grid."""
    counts: dict[tuple[str, int, int], int] = {}
    for cell in expand_cells():
        key = (cell.weights, cell.H, cell.U)
        counts[key] = counts.get(key, 0) + 1
    return counts


def size_sample_cells() -> tuple[book.Cell, ...]:
    """The lines that size the artifacts of a group: `ret` with no skip, L in `SIZE_SAMPLE_LOOKBACKS`, both directions
    and both delays, those of them that the grid holds. A group in which L = 1 is dropped from the grid (U = 100 with
    H = 1) also samples L = `SIZE_SAMPLE_FALLBACK`, so that it is sized by a lookback it really holds.

    # CHOICE: the brief names "L = 1 and L = 30 for the `ret` signal, S 0, and the highest-turnover direction". A `rev`
    # book is the mirror of the `mom` book, with the same rows, so both are sampled and the larger bytes decide.
    """
    wanted = {
        (c.weights, c.H, c.U, c.signal, c.L, c.S, c.direction, c.delay): c
        for c in trial_lines()
        if c.signal == "ret" and c.S == 0 and c.L in (*SIZE_SAMPLE_LOOKBACKS, SIZE_SAMPLE_FALLBACK)
    }
    out: list[book.Cell] = []
    for weights, H, U in sorted(grid_group_counts()):
        lookbacks = SIZE_SAMPLE_LOOKBACKS
        if (weights, H, U, "ret", SIZE_SAMPLE_LOOKBACKS[0], 0, "mom", 0) not in wanted:
            lookbacks = (*lookbacks, SIZE_SAMPLE_FALLBACK)
        for L in lookbacks:
            for direction in book.DIRECTIONS:
                for delay in (0, 1):
                    cell = wanted.get((weights, H, U, "ret", L, 0, direction, delay))
                    if cell is not None:
                        out.append(cell)
    return tuple(out)


def project_artifact_bytes(
    samples: Sequence[SizeSample],
    group_counts: Mapping[tuple[str, int, int], int],
    *,
    daily_bytes_per_line_day: float,
    n_lines: int,
    days: int,
) -> tuple[int, list[str]]:
    """The projected size in bytes of the three files of the whole run, and the lines that show the arithmetic.

    A bound, not a mean: for every group of the grid and every delay, the cell of the samples with the MOST bytes per
    cell-day sets the figure (its id is printed). The group's bytes are the sum of the two delays' figures times the
    cells of the group times `days`. A group or a delay with no sample is refused. Plus `daily_bytes_per_line_day` times
    `n_lines` times `days` for `daily.parquet`.
    """
    best: dict[tuple[tuple[str, int, int], int], SizeSample] = {}
    for sample in samples:
        key = (sample.group, sample.delay)
        if key not in best or sample.bytes / sample.days > best[key].bytes / best[key].days:
            best[key] = sample
    missing = sorted(g for g in group_counts if (g, 0) not in best or (g, 1) not in best)
    if missing:
        raise ValueError(f"no sample for the groups {missing}")
    total = 0.0
    out: list[str] = []
    for group in sorted(group_counts):
        first, second = best[(group, 0)], best[(group, 1)]
        per_day = first.bytes / first.days + second.bytes / second.days
        projected = per_day * group_counts[group] * days
        total += projected
        out.append(
            f"weights {group[0]} H={group[1]} U={group[2]}: delay 0 {first.bytes / first.days:.1f} bytes per cell-day "
            f"(set by {first.cell_id}), delay 1 {second.bytes / second.days:.1f} (set by {second.cell_id}) x "
            f"{group_counts[group]} cells x {days} days = {projected / 1e9:.3f} GB"
        )
    daily = daily_bytes_per_line_day * n_lines * days
    out.append(
        f"daily: {daily_bytes_per_line_day:.1f} bytes per line-day x {n_lines} lines x {days} days "
        f"= {daily / 1e9:.3f} GB"
    )
    total += daily
    out.append(f"total on {days} days: {total / 1e9:.3f} GB (limit {SIZE_LIMIT_BYTES / 1e9:.0f} GB)")
    return int(round(total)), out


# 7. Report


def rolling_sums(net: np.ndarray, window: int = ROLLING_DAYS) -> np.ndarray:
    """The sums of `net` over every window of `window` consecutive days (empty if the series is shorter)."""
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


def _declaration_section(declaration: Declaration, digest: str) -> str:
    rows = [
        ("declaration hash", digest),
        ("cells (delay 0)", declaration.counts["cells"]),
        ("trial lines (charged)", declaration.counts["trialLines"]),
        ("controls", declaration.counts["controls"]),
        ("combinations before the drop", declaration.counts["combinations"]),
        ("dropped (U = 100, H = 1, L at most 3)", declaration.counts["dropped"]),
        ("module seed", declaration.module_seed),
        ("sign seed", declaration.sign_seed),
        ("classes file sha256", declaration.classes_sha256),
        ("exchangeInfo sha256", declaration.exchange_info_sha256),
        ("constants source sha256", declaration.constants_source_sha256),
        *((f"fingerprint {name}", sha) for name, sha in sorted(declaration.fingerprints.items())),
        ("code digest", declaration.code_digest),
    ]
    return "## Declaration\n\n" + _md_table(("field", "value"), rows)


def _preflight_section(universe: UniverseData) -> str:
    result = x1_preflight.preflight(universe)
    summary = result["summary"]
    reader = result["reader"]
    gaps = result["fundingGaps"]
    rows = [
        *((key, value) for key, value in summary.items()),
        ("months", len(result["months"])),
        ("universeDiffMonth U50", result["universeDiffMonth"]["U50"] or "n/a"),
        ("universeDiffMonth U100", result["universeDiffMonth"]["U100"] or "n/a"),
        ("missing bars, all coins", result["missingBars"]["total"]),
        *((f"funding gaps kind {kind}", n) for kind, n in sorted(gaps["totals"].items())),
        ("coins with a funding gap", gaps["coinsWithGaps"]),
        ("coins with no funding file", len(gaps["noFundingFile"])),
        *((f"bars reader {key}", value) for key, value in reader["bars"].items()),
        *((f"funding reader {key}", value) for key, value in reader["funding"].items()),
    ]
    first = [
        (name, avail["firstDayWith10"]["30"] or "n/a", avail["firstDayWith10"]["100"] or "n/a")
        for name, avail in result["signalAvailability"].items()
    ]
    return "\n\n".join(
        [
            "## Universe preflight (return free)",
            *result["notes"],
            _md_table(("field", "value"), rows),
            "First day on which a universe holds 10 coins with a signal:",
            _md_table(("signal", "U = 30", "U = 100"), first),
        ]
    )


def _twin_text(values: Sequence[float | None] | None) -> str:
    return "n/a" if not values else " / ".join(_fmt(v) for v in values)


def _cell_table(cells: Sequence[book.Cell], scored: Sequence[x1_cells.CellResult | ControlResult]) -> str:
    rows: list[list[object]] = []
    for r in scored[: len(cells)]:
        assert isinstance(r, x1_cells.CellResult)
        if r.status != x1_cells.STATUS_OK:
            rows.append([r.cell_id, "no figure", *([None] * 16)])
            continue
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
                _twin_text(r.twin_raw_t),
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
        "## Cells\n\nOne row per charged line in declaration order (not ranked). Sums are simple sums of daily "
        "returns on capital 1, nothing compounded. `exits` is the number of missing-bar exits on the days of the "
        "series (it is also an extra of the line's figure in the result).\n\n" + _md_table(headers, rows)
    )


def _control_table(scored: Sequence[x1_cells.CellResult | ControlResult], n_cells: int) -> str:
    rows = []
    for r in scored[n_cells:]:
        assert isinstance(r, ControlResult)
        rows.append([r.control_id, r.status, r.n_days, r.gross_sum, r.net_sum, r.raw_t])
    return "## Controls\n\nRaw figures only: no twin, no p.\n\n" + _md_table(
        ("control", "status", "days", "gross sum", "net sum", "raw t"), rows
    )


def _year_table(scored: Sequence[x1_cells.CellResult | ControlResult], cells: Sequence[book.Cell]) -> str:
    totals: dict[int, list[float]] = {}
    for cell, r in zip(cells, scored[: len(cells)], strict=True):
        if cell.delay != 0 or not isinstance(r, x1_cells.CellResult) or r.years is None:
            continue
        for y in r.years:
            t = totals.setdefault(y.year, [0.0, 0.0, 0.0, 0.0, 0.0])
            t[0] += 1
            t[1] += y.gross
            t[2] += y.net
            t[3] += 1.0 if y.net > 0.0 else 0.0
            t[4] += y.n
    rows = [
        [str(year), int(t[0]), t[4] / t[0], t[1] / t[0], t[2] / t[0], int(t[3])] for year, t in sorted(totals.items())
    ]
    return (
        "## Calendar years\n\nOver the delay-0 cells with a figure, per UTC calendar year: the mean of the cells' "
        "gross and net sums in that year and how many cells had a positive net sum. No cell is ranked. The year rows "
        "of every line are in the record tables.\n\n"
        + _md_table(("year", "cells", "mean days", "mean gross sum", "mean net sum", "cells with net > 0"), rows)
    )


def _rolling_table(cells: Sequence[book.Cell], scored: Sequence[x1_cells.CellResult | ControlResult]) -> str:
    rows: list[list[object]] = []
    for cell, r in zip(cells, scored[: len(cells)], strict=True):
        if cell.delay != 0 or not isinstance(r, x1_cells.CellResult) or r.net is None:
            continue
        sums = rolling_sums(r.net)
        rows.append(
            [
                r.cell_id,
                len(sums),
                *([float(sums.min()), float(sums.max()), float(sums[-1])] if len(sums) else [None] * 3),
            ]
        )
    for r in scored[len(cells) :]:
        assert isinstance(r, ControlResult)
        sums = rolling_sums(r.net) if r.net is not None else np.empty(0)
        rows.append(
            [
                r.control_id,
                len(sums),
                *([float(sums.min()), float(sums.max()), float(sums[-1])] if len(sums) else [None] * 3),
            ]
        )
    return (
        f"## Rolling {ROLLING_DAYS}-day windows\n\nWindow sums of the daily net, derived from the daily series and no "
        "new statistic: the number of windows, the lowest, the highest and the last window sum of each delay-0 cell "
        "and control.\n\n" + _md_table(("line", "windows", "lowest", "highest", "last"), rows)
    )


def _artifact_section(report: ArtifactReport) -> str:
    """Built after the write, from the values the write returns: it calls nothing on the universe."""
    rows = [(name, report.rows[name], report.file_bytes[name]) for name in report.names]
    check = report.check
    if check.funding_stride <= 1:
        funding = "every line with a figure"
    else:
        funding = (
            f"{check.funding_cells_checked} of the {check.cells_rebuilt} lines with a figure, a seeded sample of one "
            f"in {check.funding_stride} (seed {check.funding_seed})"
        )
    return (
        "## Artifacts\n\n"
        f"{DAILY_FILE}: one row per charged line and day of its series (cell, day, gross, cost, funding, netExFunding, "
        "net, testedGross, testedNet, held), the controls included. "
        f"{WEIGHTS_FILE} and {FUNDING_FILE}: the books of every delay-0 cell and delay-1 cell with a figure, one row "
        "group per cell and book (`cell` for its own book, `twin-<lag>` for each twin book of a delay-0 cell): the "
        "weight held after the day's open, the notional traded and its cost; the funding charged per coin and day. "
        "They were read back and the series of every delay-0 cell's and delay-1 cell's with a figure, and its twins, "
        f"was rebuilt from them through the series builder of the engine within 1e-12 of {DAILY_FILE}: gross, cost, "
        "funding, netExFunding, net and the coins held, and for a delay-0 cell testedGross and testedNet. The twins of "
        "a delay-1 line are not stored, so its tested columns are not rebuilt. "
        f"{check.cells_rebuilt} cells and {check.books_rebuilt} books were rebuilt. The funding rows were also "
        f"re-derived from the raw settlements of the pull for {funding}.\n\n"
        + _md_table(("file", "rows", "bytes"), rows)
    )


def _header(declaration: Declaration, digest: str) -> list[str]:
    fingerprints = ", ".join(f"{name} {sha}" for name, sha in sorted(declaration.fingerprints.items()))
    return [
        *HEADER_LINES,
        f"Cost model: {cost_text()}.",
        f"Data fingerprints: {fingerprints}, classes file {declaration.classes_sha256}. Declaration {digest}.",
    ]


# 7b. The two family-wide views (brief 28c). Neither decides anything and neither feeds the scan.


@dataclass(frozen=True)
class FamilyShare:
    """The family-wise share of sign draws: how many draws have a largest t at or above the observed largest t."""

    cells: int
    observed_max: float | None
    at_or_above: int
    draws: int


def family_wise_share(results: Sequence[x1_cells.CellResult | ControlResult]) -> FamilyShare:
    """Over the delay-0 cells with a figure, the share of the sign draws d for which the largest `sign_t[d]` over those
    cells is at or above the largest tested t observed over them.

    A NaN statistic is skipped, and a draw in which every cell is NaN is not at or above. The cell that holds the
    largest t is not named and nothing here ranks a cell.

    # CHOICE: the observed largest t is the largest `observed` (the tested t of the cell), and the draws are the
    # statistics of `x1_cells.CellResult.sign_t`, which share their blocks and signs across the cells.
    """
    picked = [
        r
        for r in results
        if isinstance(r, x1_cells.CellResult)
        and r.status == x1_cells.STATUS_OK
        and r.cell.delay == 0
        and r.sign_t is not None
        and r.observed is not None
        and math.isfinite(r.observed)
    ]
    if not picked:
        return FamilyShare(0, None, 0, 0)
    lengths = {len(r.sign_t) for r in picked}  # type: ignore[arg-type]
    if len(lengths) != 1:
        raise ValueError("every cell must carry the same number of sign draws")
    stack = np.vstack([r.sign_t for r in picked])
    largest = np.where(np.isnan(stack), -np.inf, stack).max(axis=0)
    observed_max = max(float(r.observed) for r in picked)  # type: ignore[arg-type]
    return FamilyShare(len(picked), observed_max, int((largest >= observed_max).sum()), stack.shape[1])


def permutation_cells() -> tuple[book.Cell, ...]:
    """The six declared representatives of view 2: signal `ret`, `res`, `high` times `mom`, `rev` at delay 0, L = 30,
    skip `PERMUTATION_SKIP`, H = 7, U = 100, `q5`. A representative that the declared grid does not hold is refused."""
    cells = tuple(
        book.Cell(
            signal, PERMUTATION_L, PERMUTATION_SKIP, direction, PERMUTATION_H, PERMUTATION_U, PERMUTATION_WEIGHTS, 0
        )
        for signal in x1_cells.SCORED_SIGNALS
        for direction in book.DIRECTIONS
    )
    declared = set(expand_cells())
    missing = [book.cell_id(c) for c in cells if c not in declared]
    if missing:
        raise ValueError(f"the declared grid holds no cell {missing}")
    return cells


def permute_scores(
    score: np.ndarray, rank: np.ndarray, days: np.ndarray, U: int, rng: np.random.Generator
) -> np.ndarray:
    """The score matrix with the labels of the coins permuted once per calendar month (UTC).

    For each month, the coins whose rank is at most `U` at the month's first decision day (its first row) are the
    permutation set. One permutation of that set is drawn per month and applied to the columns of the set for every row
    of the month. A copy is returned.

    # CHOICE: a coin that enters the universe later in the month keeps its own scores. A coin of the set that leaves
    # keeps the permuted scores until it drops out (they simply stop where the label's own scores stop). A coin of the
    # set takes the whole column of another coin of the set, a missing score included, so the permutation moves the
    # candidates too. The rank and the cost stay with the coin that is held. Ties in a score are broken by the symbol
    # of the column, as in the book. A month with fewer than two coins in the set is left as it is.
    # CHOICE: the next month draws a new permutation of its own set, and the stale lags of a cell read the permuted
    # matrix as a whole, so across a month boundary a coin's fresh and stale scores can carry different labels.
    """
    out = score.copy()
    month = np.asarray(days, dtype=np.int64).astype("datetime64[ms]").astype("datetime64[M]")
    edges = np.concatenate([[0], np.flatnonzero(month[1:] != month[:-1]) + 1, [len(month)]])
    with np.errstate(invalid="ignore"):
        inside = rank <= U
    for a, b in zip(edges[:-1], edges[1:], strict=True):
        members = np.flatnonzero(inside[a])
        if len(members) < 2:
            continue
        out[a:b, members] = score[a:b][:, members[rng.permutation(len(members))]]
    return out


def _permuted_t(prep: x1_cells.Prepared, task: tuple[book.Cell, int]) -> float:
    """The tested t of one cell on one draw of the monthly label permutation (NaN when the series gives no figure).

    The generator of a draw depends on the seed, the cell id and the draw number only, so no result depends on the
    process that runs it. The book and the tested series are `x1_cells.score_cell`'s (the cell's book and its twin books
    on the permuted score, the same cost and funding, `book.build_series` with the book's own start).
    """
    cell, draw = task
    key = int.from_bytes(hashlib.sha256(book.cell_id(cell).encode()).digest()[:8], "big")
    rng = np.random.default_rng([PERMUTATION_SEED, key, draw])
    score = permute_scores(prep.score(cell.signal, cell.L, cell.S), prep.rank, prep.panel.days, cell.U, rng)
    cell_book, twins = book.twin_books(
        prep.panel,
        prep.R,
        prep.last_bar,
        score,
        prep.rank,
        prep.cost50,
        prep.rate_open,
        prep.rate_intraday,
        cell=cell,
    )
    series = book.build_series(cell_book, twins)
    if len(series.gross) < book.MIN_STAT_DAYS or series.tested_net is None:
        return math.nan
    return float(book.t_stat(series.tested_net))


@dataclass(frozen=True)
class PermutationFigure:
    """One representative of view 2: its observed tested t (None when it has none), the number of draws and how many
    gave a figure, the mean and standard deviation (ddof 1) of the permuted t, and how many are at or above the
    observed."""

    cell_id: str
    observed: float | None
    draws: int
    with_figure: int
    mean: float | None
    sd: float | None
    at_or_above: int | None


def label_permutation_view(
    prep: x1_cells.Prepared,
    observed: Mapping[str, float | None],
    *,
    cells: Sequence[book.Cell] | None = None,
    draws: int | None = None,
    workers: int = 1,
) -> list[PermutationFigure]:
    """View 2: for each representative, `draws` permuted tested t against its observed tested t (`observed` maps a cell
    id to its t, a missing or None entry gives no comparison).

    A view of whether the choice of coin matters: it keeps no level as a test (gate review 1, B1), adds no ledger line
    and writes no artifact. `draws` defaults to `PERMUTATION_DRAWS`, read at the call.

    # CHOICE: a draw with no figure is left out of the mean and the standard deviation and does not count as at or above
    # the observed t, and the share is a count over all `draws` draws.
    """
    chosen = permutation_cells() if cells is None else tuple(cells)
    count = PERMUTATION_DRAWS if draws is None else draws
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError("draws must be a positive integer")
    tasks = [(cell, draw) for cell in chosen for draw in range(count)]
    values = np.asarray(x1_cells.map_prepared(prep, _permuted_t, tasks, workers), dtype=np.float64)
    figures: list[PermutationFigure] = []
    for row, cell in zip(values.reshape(len(chosen), count), chosen, strict=True):
        cell_id = book.cell_id(cell)
        seen = row[np.isfinite(row)]
        t_obs = observed.get(cell_id)
        figures.append(
            PermutationFigure(
                cell_id=cell_id,
                observed=t_obs,
                draws=count,
                with_figure=len(seen),
                mean=float(seen.mean()) if len(seen) else None,
                sd=float(seen.std(ddof=1)) if len(seen) > 1 else None,
                at_or_above=None if t_obs is None else int((seen >= t_obs).sum()),
            )
        )
    return figures


def _family_section(share: FamilyShare) -> str:
    rows: list[Sequence[object]] = [
        ("delay-0 cells with a figure", share.cells),
        ("observed largest tested t", share.observed_max),
        (
            "sign draws whose largest t is at or above it",
            "n/a" if not share.draws else f"{share.at_or_above} of {share.draws}",
        ),
    ]
    return (
        "## Family-wise share of sign draws\n\n"
        "Over every delay-0 cell with a figure: the share of the sign draws (the signs of the second null, shared by "
        "all cells) whose largest t over those cells is at or above the observed largest tested t. A view, it decides "
        "nothing, and it ranks no cell. The cell that holds the largest t is not named.\n\n"
        + _md_table(("quantity", "value"), rows)
    )


def _permutation_section(figures: Sequence[PermutationFigure]) -> str:
    rows = [
        [
            f.cell_id,
            f.observed,
            f"{f.with_figure} of {f.draws}",
            f.mean,
            f.sd,
            "n/a" if f.at_or_above is None else f"{f.at_or_above} of {f.draws}",
        ]
        for f in figures
    ]
    return (
        "## Monthly label permutation\n\n"
        "A view of whether the choice of coin matters: the six declared representatives (signal `ret`, `res`, `high` "
        f"times `mom`, `rev`, delay 0, L = {PERMUTATION_L}, skip {PERMUTATION_SKIP}, H = {PERMUTATION_H}, "
        f"U = {PERMUTATION_U}, `{PERMUTATION_WEIGHTS}`), each run with the labels of the coins in its universe "
        "permuted once per calendar month (the same permutation for every day of the month, drawn on the month's "
        "first decision day). The book, the twin books, the cost and the funding are the cell's own. The columns are "
        "the observed tested t, the draws that gave a figure, the mean and standard deviation of the permuted tested "
        "t, and the draws at or above the observed t. "
        f"Seed {PERMUTATION_SEED} (this view's own constant, not a registered seed of any other study). It keeps no "
        "level as a test (gate review 1, B1), it decides nothing, and it adds no ledger line and no artifact.\n\n"
        + _md_table(
            (
                "cell",
                "observed t",
                "permuted draws with a figure",
                "permuted mean",
                "permuted sd",
                "at or above observed",
            ),
            rows,
        )
    )


@contextlib.contextmanager
def _sigterm_raises() -> Iterator[None]:
    """Turn a SIGTERM into an exception (`Terminated`) for the life of the block, so that a terminated run unwinds
    through `write_artifacts` and removes its files. The old handler is restored on the way out. Outside the main
    thread signals cannot be set, and the block runs with them as they are."""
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
    logs it and the process ends with that code."""


# 8. Run


def run(context: Context, planned: list[Planned]) -> StudyOutput:
    """Score every line, map the results, build the report, then write the artifacts and check them.

    All of the real-data work (reading, scoring, mapping, validation of the results against the plan) and every section
    of the report that does not describe the artifacts, the universe preflight and the two family-wide views included,
    happen before the first file is written. The artifacts are the last step that can fail: they are written under a
    partial name, read back, checked and only then renamed, and the artifact section is built from the values the write
    returns. A failure, a SIGTERM (while the run is in the main thread) included, leaves no artifact. The two views add
    no ledger line and no artifact.
    """
    with _sigterm_raises():
        return _run(context, planned)


def _run(context: Context, planned: list[Planned]) -> StudyOutput:
    settings = parse_config(context.config)
    declaration, digest = rebuild_declaration(context.paths, context.datasets)
    if digest != settings.declaration_hash:
        raise ConfigError("the declaration hash of the config differs from the rebuilt one")
    cell_list, control_list = lines(), controls()
    if [p.record_id for p in planned] != _line_ids(cell_list, control_list):
        raise ValueError("the planned records are not the lines of the declaration")
    universe = _MARKET.pop(_market_key(context), None) or load_market(context.paths)
    if universe.classes_sha256 != declaration.classes_sha256:
        raise ConfigError(
            f"the universe was built with the classes file {universe.classes_sha256}, "
            f"the declaration names {declaration.classes_sha256}"
        )
    prep = x1_cells.prepare(universe)
    scored = x1_cells.score_all(
        prep,
        cell_list,
        control_list,
        module_seed=settings.module_seed,
        sign_seed=settings.sign_seed,
        workers=x1_cells.worker_count(),
        draws=NULL_RESAMPLES,
        sign_draws=SIGN_DRAWS,
    )
    ids = _line_ids(cell_list, control_list)
    results = [to_result(line_id, r) for line_id, r in zip(ids, scored, strict=True)]
    runner.validate_results(planned, results)

    # The two views come after the scoring and before the first file is written. Their observed t is the line's own,
    # when the line is among the scored ones (the cut studies of the tests score fewer lines than the grid has).
    observed = {
        r.cell_id: r.observed
        for r in scored[: len(cell_list)]
        if isinstance(r, x1_cells.CellResult) and r.cell.delay == 0
    }
    sections = [
        _declaration_section(declaration, digest),
        _preflight_section(universe),
        _cell_table(cell_list, scored),
        _control_table(scored, len(cell_list)),
        _year_table(scored, cell_list),
        _rolling_table(cell_list, scored),
        _family_section(family_wise_share(scored)),
        _permutation_section(
            label_permutation_view(prep, observed, draws=PERMUTATION_DRAWS, workers=x1_cells.worker_count())
        ),
    ]
    report = write_artifacts(prep, universe.funding, cell_list, control_list, scored, context.run_dir)
    sections.append(_artifact_section(report))
    return StudyOutput(
        results=results,
        sections=sections,
        artifacts=list(report.names),
        header=_header(declaration, digest),
    )


# 9. Preflight and timing


def _peak_memory_mb() -> tuple[float, float]:
    """The peak resident memory of this process and of its largest finished child, in MB."""
    # Linux reports kilobytes, macOS bytes.
    scale = 1.0 / (1024.0 * 1024.0) if sys.platform == "darwin" else 1.0 / 1024.0
    return (
        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale,
        resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * scale,
    )


def timing_panel(
    n_coins: int, n_days: int, seed: int = TIMING_SEED, start_day: int = TIMING_START_DAY
) -> tuple[book.Panel, dict[str, pd.DataFrame]]:
    """A synthetic panel of the real panel's shape: ragged listing dates and lives, a size and noise in the volume.

    The first day is `start_day` (a day number since 1970-01-01, 2017-01-01 by default, so that 2,900 days end before
    the end of exploration).

    Daily log returns are independent with a standard deviation of 0.03. BTC lives the whole panel. Another coin lists
    on a day drawn uniformly over the first four fifths of the panel and a third of them end after a life of 150 days or
    more. Funding is three settlements a day, with small rates. Timing only: nothing here is a market.
    """
    rng = np.random.default_rng(seed)
    z = rng.standard_normal((n_days, n_coins)) * 0.03
    close = np.exp(np.cumsum(z, axis=0))
    opens = np.vstack([np.ones((1, n_coins)), close[:-1]])
    top = np.maximum(opens, close) * (1.0 + np.abs(rng.normal(0.0, 0.01, (n_days, n_coins))))
    bottom = np.minimum(opens, close) * (1.0 - np.abs(rng.normal(0.0, 0.01, (n_days, n_coins))))
    size = np.exp(1.5 * rng.standard_normal(n_coins))
    quote = close * size[None, :] * np.exp(0.5 * rng.standard_normal((n_days, n_coins)))
    first = np.concatenate([[0], rng.integers(0, int(0.8 * n_days), n_coins - 1)])
    last = np.full(n_coins, n_days)
    ends = rng.random(n_coins) < 0.33
    ends[0] = False
    life = rng.integers(min(150, n_days // 2), n_days, n_coins)
    last[ends] = np.minimum(first[ends] + life[ends], n_days)
    day = np.arange(n_days)[:, None]
    present = (day >= first[None, :]) & (day < last[None, :])

    def keep(a: np.ndarray) -> np.ndarray:
        return np.where(present, a, np.nan)

    panel = book.Panel(
        days=(start_day + np.arange(n_days, dtype=np.int64)) * DAY_MS,
        symbols=synth.symbol_names(n_coins),
        open=keep(opens),
        high=keep(top),
        low=keep(bottom),
        close=keep(close),
        volume=keep(quote / close),
        quote_volume=keep(quote),
    )
    funding: dict[str, pd.DataFrame] = {}
    times = (panel.days[:, None] + np.array([0, 8, 16], dtype=np.int64)[None, :] * 3_600_000).ravel()
    for symbol in panel.symbols:
        funding[symbol] = pd.DataFrame({"time": times, "rate": rng.normal(0.00005, 0.0002, len(times))})
    return panel, funding


def timing_sample(n_lines: int) -> tuple[book.Cell, ...]:
    """`n_lines` lines of the grid: the cells that size the artifacts (`size_sample_cells`), then lines at a stride.

    Raises ValueError when `n_lines` is below the number of the sizing cells.
    """
    sizing = size_sample_cells()
    if n_lines < len(sizing):
        raise ValueError(f"--lines must be at least {len(sizing)}, the cells that size the artifacts")
    chosen = set(sizing)
    rest = [c for c in trial_lines() if c not in chosen]
    extra = n_lines - len(sizing)
    picked: list[book.Cell] = []
    if extra > 0:
        stride = max(1, len(rest) // extra)
        picked = rest[::stride][:extra]
    return (*sizing, *picked)


def run_timing(out: Path, n_lines: int, n_days: int, n_coins: int, workers: int, write: Callable[[str], None]) -> int:
    """Time a sample of lines on a synthetic panel and project the size of the artifacts. Prints no figure of a cell.

    Returns 1 when the projection on the real span (`REAL_DAYS`) exceeds `SIZE_LIMIT_BYTES`.
    """
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("--out must be an empty folder or one that does not exist")
    most_days = EXPLORE_END_MS // DAY_MS - TIMING_START_DAY
    if n_days > most_days:
        raise ValueError(f"--days must be at most {most_days}: the panel starts on 2017-01-01 and ends before 2025")
    sample = timing_sample(n_lines)
    panel, funding = timing_panel(n_coins, n_days)
    started = time.perf_counter()
    prep = x1_cells.prepare_panel(panel, funding)
    prepared_s = time.perf_counter() - started
    started = time.perf_counter()
    scored = x1_cells.score_all(
        prep,
        sample,
        (),
        module_seed=MODULE_SEED,
        sign_seed=SIGN_SEED,
        workers=workers,
        draws=NULL_RESAMPLES,
        sign_draws=SIGN_DRAWS,
    )
    scoring_s = time.perf_counter() - started
    report = write_artifacts(prep, funding, sample, (), scored, out, keep=False)

    figures = sum(1 for r in scored if r.status == x1_cells.STATUS_OK)
    per_line = scoring_s / len(sample)
    shard = math.ceil(N_TRIAL_LINES / SHARDS)
    write(
        f"timing panel: {n_coins} coins, {n_days} days, {len(sample)} lines ({figures} with a figure), "
        f"{workers} worker(s)"
    )
    write(f"prepare: {prepared_s:.1f} s")
    write(f"scoring: {scoring_s:.1f} s, {per_line:.2f} s a line")
    write(
        f"one shard of {shard} lines at this rate: {per_line * shard / 3600:.2f} hours on one worker "
        f"(the whole run of {N_TRIAL_LINES + N_CONTROLS} lines: {per_line * (N_TRIAL_LINES + N_CONTROLS) / 3600:.2f} "
        "hours on one worker)"
    )
    written = sum(1 for r in scored if _is_written_cell(r))
    write(
        f"artifact writing, serial: {report.write_seconds:.1f} s for {len(sample)} lines "
        f"({report.write_seconds / max(written, 1):.2f} s a cell with a figure)"
    )
    write(
        f"artifact read-back check, serial: {report.check_seconds:.1f} s (funding re-derived from the settlements for "
        f"{report.check.funding_cells_checked} lines, stride {report.check.funding_stride})"
    )
    if report.check_seconds > FUNDING_CHECK_LIMIT_SECONDS and report.check.funding_stride <= 1:
        write(f"NOTE: the check took more than {FUNDING_CHECK_LIMIT_SECONDS} s: set FUNDING_CHECK_STRIDE to 10")
    reps = permutation_cells()[:TIMING_VIEW_CELLS]
    started = time.perf_counter()
    label_permutation_view(prep, {}, cells=reps, draws=TIMING_VIEW_DRAWS, workers=workers)
    view_s = time.perf_counter() - started
    view_runs = len(reps) * TIMING_VIEW_DRAWS
    registered_runs = len(permutation_cells()) * PERMUTATION_DRAWS
    write(
        f"permutation view: {view_s:.1f} s for {len(reps)} cells x {TIMING_VIEW_DRAWS} draws on {workers} worker(s), "
        f"{view_s / view_runs:.2f} s a book run. The registered view of {registered_runs} runs at this rate: "
        f"{view_s / view_runs * registered_runs / 3600:.2f} hours"
    )
    own, children = _peak_memory_mb()
    write(f"peak memory: {own:.0f} MB in this process, {children:.0f} MB in the largest worker process")

    sizing = set(size_sample_cells())
    samples: list[SizeSample] = []
    for cell, r in zip(sample, scored, strict=True):
        if cell in sizing and isinstance(r, x1_cells.CellResult) and _is_written_cell(r):
            size = report.weights_bytes.get(r.cell_id, 0) + report.funding_bytes.get(r.cell_id, 0)
            samples.append(SizeSample((cell.weights, cell.H, cell.U), cell.delay, r.cell_id, size, r.n_days))
    line_days = sum(r.n_days for r in scored if r.status == x1_cells.STATUS_OK)
    daily_rate = report.daily_bytes / line_days
    stop = False
    for days in PROJECTED_DAYS:
        total, arithmetic = project_artifact_bytes(
            samples,
            grid_group_counts(),
            daily_bytes_per_line_day=daily_rate,
            n_lines=N_TRIAL_LINES + N_CONTROLS,
            days=days,
        )
        write(f"artifact size projection ({N_CELLS} delay-0 cells and their delay-1 partners, {days} days):")
        for line in arithmetic:
            write(f"  {line}")
        if days == REAL_DAYS and total > SIZE_LIMIT_BYTES:
            stop = True
    if stop:
        write(f"STOP: the projection on {REAL_DAYS} days exceeds {SIZE_LIMIT_BYTES / 1e9:.0f} GB")
        return 1
    return 0


def run_preflight(config_path: str, write: Callable[[str], None]) -> int:
    """Counts of the declaration and the universe, and the declaration hash for the config. No position, no return.

    Returns 1 (after printing everything) when the hash of the config differs from the rebuilt one.
    """
    with open(config_path, encoding="utf-8") as handle:
        config = json.load(handle)
    runner.validate_config(config)
    settings = parse_config(config)
    datasets = runner.fingerprint(config["datasets"])
    paths = {entry["id"]: Path(entry["path"]) for entry in config["datasets"]}
    _, digest = rebuild_declaration(paths, datasets)
    universe = load_market(paths)
    summary = universe.summary()
    result = x1_preflight.preflight(universe)
    matches = digest == settings.declaration_hash
    write(f"declaration hash {digest}")
    write(f"config declarationHash {'matches' if matches else 'DIFFERS'}")
    write(f"cells {N_CELLS}")
    write(f"trial_lines {N_TRIAL_LINES}")
    write(f"controls {N_CONTROLS}")
    for key, value in summary.items():
        write(f"{key} {value}")
    write(f"months {len(result['months'])}")
    write(f"universeDiffMonth {json.dumps(result['universeDiffMonth'], sort_keys=True)}")
    write(f"missingBars {result['missingBars']['total']}")
    write(f"fundingGaps {json.dumps(result['fundingGaps']['totals'], sort_keys=True)}")
    write(f"firstDay {iso_day(int(universe.panel.days[0]))}")
    write(f"explore end {EXPLORE_END}")
    return 0 if matches else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.studies.x1_cross_section")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--timing", action="store_true")
    parser.add_argument("--config")
    parser.add_argument("--out")
    parser.add_argument("--lines", type=int, default=math.ceil(N_TRIAL_LINES / SHARDS))
    parser.add_argument("--days", type=int, default=TIMING_DAYS)
    parser.add_argument("--coins", type=int, default=TIMING_COINS)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """`--preflight --config FILE` and `--timing --out DIR`. Neither runs the registered study or writes a log.

    Exit 2 for a bad argument or config, 1 when the size projection on the real span exceeds 40 GB or the config's
    declaration hash differs from the rebuilt one (preflight prints everything first).
    """
    args = build_parser().parse_args(argv)
    try:
        if args.preflight:
            if not args.config:
                raise ValueError("--preflight needs --config")
            return run_preflight(args.config, print)
        if not args.out:
            raise ValueError("--timing needs --out")
        if args.days < 400 or args.coins < 20:
            raise ValueError("--days must be at least 400 and --coins at least 20")
        return run_timing(Path(args.out), args.lines, args.days, args.coins, x1_cells.worker_count(), print)
    except (OSError, ValueError, runner.RunnerError) as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # `-m` runs this file as `__main__`: call the imported module so that one set of classes is in use.
    from sandbox.studies import x1_cross_section

    raise SystemExit(x1_cross_section.main())
