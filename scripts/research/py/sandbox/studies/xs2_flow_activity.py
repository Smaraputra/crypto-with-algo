"""Study XS2, the core: flow and activity signals as a cross-sectional book. SANDBOX, exploration, no claim.

This module plugs the XS2 engines into the runner: config, declaration, market, plan, look-ahead cases, run, results,
report sections, a preflight command and a timing command. It adds no statistic, no book rule and no signal. The score
builder is `sandbox.xs2_features`, the book part is `sandbox.xs2_cells` (X1's book with the XS2 score matrices), the
grid and the declaration are `sandbox.xs2_declaration`. The words of the study brief
(`briefs/XS2-flow-activity-draft4.md`) and of build brief 32e1 govern.

The data are the `um-1d` and `um-funding` pulls, the classes file (`x1-classes`) and the two return-free verdict files
of Stage 0 (`xs2-input-rule`) and of the `clv` price test (`xs2-price-test`). Every reader returns nothing from
2025-01-01 onward: the span from there to the end of history is sealed (owner, 2026-12-02), and no figure of this module
is a sealed read.

The artifacts are written by part 32e2: `daily.parquet`, `weights.parquet` and `funding.parquet` (X1's schemas, from
which the scan rebuilds every series) and `features.parquet` (the scores, a hashed artifact the scan does not read).
They are the last step of the run that can fail. The timing command and the size projection are build brief 32e3
(section "10. Timing command"). The two family-wide views of X1 (the family-wise share and the label permutation) are
not built (ruling A89).

`sandbox.runner` runs the study. Look at the inputs first, from `scripts/research/py`. `--preflight` prints the counts
of the declaration, of the universe and of the data and the declaration hash that the config must hold, and exits 1 when
the config's hash is another. It computes no position and no return, and prints no price:

    python -m sandbox.studies.xs2_flow_activity --preflight --config CONFIG.json

`--timing` times a sample of lines on a synthetic panel of the real panel's shape and projects the size of the four
artifacts of the whole run. It reads no data file, scores on its own seeds and never on a declared one, and prints
seconds, bytes and counts and no figure of a cell. It deletes the files it writes:

    python -m sandbox.studies.xs2_flow_activity --timing --out DIR [--lines 64] [--days 2900] [--coins 400]

The environment variable XS2_WORKERS (default 1, at most 6) sets the number of worker processes of the book part. The
config has no key for it, and it changes no result. The registered study itself is only run by the runner.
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
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from sandbox import EXPLORE_END, EXPLORE_END_MS, book, costs, runner, x1_cells, xs2_cells
from sandbox import xs2_declaration as decl
from sandbox import xs2_features as feat
from sandbox.calibrate_x1 import code_digest
from sandbox.causality import CausalCase
from sandbox.runlog import MARK
from sandbox.runner import Context, Planned, Result, Segment, StudyOutput, Year
from sandbox.studies.x1_cross_section import DAILY_SCHEMA as BOOK_DAILY_SCHEMA
from sandbox.studies.x1_cross_section import FUNDING_SCHEMA as BOOK_FUNDING_SCHEMA
from sandbox.studies.x1_cross_section import WEIGHTS_SCHEMA as BOOK_WEIGHTS_SCHEMA
from sandbox.studies.x1_cross_section import ArtifactReport, BookRows, CheckSummary
from sandbox.studies.x1_cross_section import expected_books as x1_expected_books
from sandbox.x1_cells import MAX_WORKERS, STATUS_OK, CellResult, ControlResult, Prepared
from sandbox.x1_universe import UniverseData, iso_day, load_classes

STUDY_ID = decl.STUDY_ID
CONFIG_KEYS = ("include_holdout_a", "include_lockbox", "seed", "sign_seed", "datasets", "declarationHash")
CLASSES_ID = "x1-classes"
INPUT_RULE_ID = "xs2-input-rule"
PRICE_TEST_ID = "xs2-price-test"
BARS_ID = "um-1d"
FUNDING_ID = "um-funding"
# Ruling A87: the three verdict and classes files are datasets of kind file, the two pulls of kind sums.
DATASET_KINDS = {
    CLASSES_ID: "file",
    INPUT_RULE_ID: "file",
    PRICE_TEST_ID: "file",
    BARS_ID: "sums",
    FUNDING_ID: "sums",
}
NULL_NAME = "studentized-block-bootstrap"
SEGMENT_LABEL = "book"
NO_UNIVERSE = "none"
WORKERS_ENV = "XS2_WORKERS"
TERMINATE_CODE = 128 + int(signal.SIGTERM)
DAY_MS = book.DAY_MS
# CHOICE: the nulls are called with the declaration's constants through these module names, so that a test can lower
# them (the runner needs at least `runner.MIN_NULL_DRAWS` draws). The registered run reads the declared values.
NULL_RESAMPLES = decl.NULL_RESAMPLES
SIGN_DRAWS = decl.SIGN_DRAWS
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_WORKERS_RE = re.compile(r"[1-9][0-9]*")
_EQW_RE = re.compile(r"xs2-eqw-H([1-9][0-9]*)-U([1-9][0-9]*)")

# Ruling A91: the runner's input label of a signal. The runner takes `input` from a closed list (`runner.INPUTS`): the
# taker-buy imbalance reads the taker volume of the bar, the close location reads the bar's prices.
INPUT_OF_SIGNAL: Mapping[str, str] = MappingProxyType({"tbi": "volume-taker-flow", "clv": "price-ohlcv"})
CONTROL_INPUT = "price-ohlcv"
HEADER_LINES = (
    f"{MARK}.",
    "History ends 2025-01-01 (exploration end, exclusive). No figure here is a sealed read.",
)
# The look-ahead case of the scores: a frame of 4 coins and 120 days of daily bars with the taker-buy volume.
CAUSAL_DAYS = 120
CAUSAL_COINS = 4
# Not a registered seed (a test refuses a collision with `decl.SEEDS_IN_USE`): the frame only has to look like bars.
CAUSAL_SEED = 4_117
CAUSAL_START_DAY = 18_993  # 2022-01-01 as a day number since 1970-01-01

DAILY_FILE = "daily.parquet"
WEIGHTS_FILE = "weights.parquet"
FUNDING_FILE = "funding.parquet"
FEATURES_FILE = "features.parquet"
BOOK_FILES = (DAILY_FILE, WEIGHTS_FILE, FUNDING_FILE)
ARTIFACT_FILES = (*BOOK_FILES, FEATURES_FILE)
BOOK_CELL = "cell"  # the `book` value of a line's own book in weights.parquet and funding.parquet
TWIN_PREFIX = "twin-"  # the `book` value of a twin is `twin-<lag>`, the lags being those of `decl.stale_lags`
PARTIAL_SUFFIX = ".partial"
PARQUET_COMPRESSION = "zstd"
CONSISTENCY_TOL = 1e-12
# CHOICE: copies of X1's constants of the artifact check (`x1_cross_section.PARTIAL_SUFFIX`, `PARQUET_COMPRESSION`,
# `CONSISTENCY_TOL`, `FUNDING_CHECK_STRIDE`, `FUNDING_CHECK_SEED`, `FUNDING_CHECK_LIMIT_SECONDS`, `HOUR_MS`), through
# C1m's copies (`c1m_carry_positioning`, which the module does not import). The stride is 1 (ruling A94): every line
# with a figure is checked against the raw settlements of the pull. The timing command of part 32e3 prints the seconds
# of that check, scaled to the whole run, and a change of the stride is the research lead's. `FUNDING_CHECK_SEED` is
# X1's fixed check seed and not a reserved study seed (it is the sample seed of a stride above 1, never drawn at stride
# 1). A test ties each constant to X1's. `xs2_features` holds no `HOUR_MS`, so the number is written here.
FUNDING_CHECK_STRIDE = 1
FUNDING_CHECK_SEED = 5_150_707
FUNDING_CHECK_LIMIT_SECONDS = 300
HOUR_MS = 3_600_000

__all__ = [
    "ARTIFACT_FILES",
    "BARS_ID",
    "BOOK_FILES",
    "CLASSES_ID",
    "CONFIG_KEYS",
    "DATASET_KINDS",
    "FEATURES_FILE",
    "FUNDING_ID",
    "INPUT_OF_SIGNAL",
    "INPUT_RULE_ID",
    "PRICE_TEST_ID",
    "PROJECTED_DAYS",
    "REAL_DAYS",
    "SIZE_LIMIT_BYTES",
    "STUDY_ID",
    "TIMING_COINS",
    "TIMING_DAYS",
    "TIMING_MODULE_SEED",
    "TIMING_SEED",
    "TIMING_SIGN_SEED",
    "TIMING_START_DAY",
    "ArtifactError",
    "ArtifactsReport",
    "BookSample",
    "ConfigError",
    "FeaturesReport",
    "FileRates",
    "GridCounts",
    "Projection",
    "Settings",
    "Terminated",
    "XS2Market",
    "book_line_rows",
    "book_prepared",
    "book_samples",
    "build_market",
    "build_parser",
    "causal_cases",
    "check_book_artifacts",
    "check_features",
    "controls",
    "cost_text",
    "expected_books",
    "grid_counts",
    "grid_groups",
    "lines",
    "load_flow",
    "load_market",
    "main",
    "parse_config",
    "plan",
    "project_bytes",
    "projection_is_estimate",
    "rebuild_declaration",
    "run",
    "run_preflight",
    "run_timing",
    "score_part",
    "size_sample_cells",
    "timing_flow",
    "timing_market",
    "timing_panel",
    "timing_sample",
    "to_result",
    "worker_count",
    "write_artifacts",
    "write_book_artifacts",
    "write_features",
]


class ConfigError(ValueError):
    """The config or the declaration it names is refused."""


class ArtifactError(ValueError):
    """An artifact file is refused: a name that exists, a day in the sealed span, or a file the check does not
    reproduce."""


# 1. Config


@dataclass(frozen=True)
class Settings:
    """The validated config. The number of workers is not a key: it comes from `XS2_WORKERS` only."""

    module_seed: int
    sign_seed: int
    declaration_hash: str


def _plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def parse_config(config: object) -> Settings:
    """Validate every key of this study's config and return it. Unknown or missing keys are refused, nothing is coerced.

    `seed` is the module seed and `sign_seed` the sign-draw seed: both must equal the declared constants, read from the
    declaration module at the time of the call, so no config can change the grid or a null. `include_holdout_a` and
    `include_lockbox` must be true: the study reads the whole history before 2025-01-01. `datasets` holds exactly the
    classes file, the two verdict files (kind file) and the two pulls (kind sums), each once. A key that is not listed
    here, `workers` included, is refused.
    """
    if not isinstance(config, dict):
        raise ConfigError(f"config must be a dict, got {type(config).__name__}")
    missing = [key for key in CONFIG_KEYS if key not in config]
    unknown = sorted(set(config) - set(CONFIG_KEYS))
    if missing or unknown:
        raise ConfigError(f"config keys: missing {missing}, unknown {unknown}")
    for flag in ("include_holdout_a", "include_lockbox"):
        if config[flag] is not True:
            raise ConfigError(f"config[{flag!r}] must be true: XS2 reads the whole history before 2025-01-01")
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
    """The number of worker processes: the environment variable `XS2_WORKERS` (a positive integer without a sign or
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


def lines(kept: Sequence[str]) -> tuple[decl.XS2Cell, ...]:
    """The charged trial lines of the kept signals in declaration order. A function so that a test can shorten the
    run."""
    return decl.trial_lines(kept)


def controls() -> tuple[str, ...]:
    """The control lines. A function so that a test can shorten the run."""
    return decl.control_ids()


def _line_ids(line_list: Sequence[decl.XS2Cell], control_list: Sequence[str]) -> list[str]:
    # CHOICE: copy of C1m's `_line_ids` for book lines: the XS2 line id of each line, then the control ids.
    return [decl.line_id(line) for line in line_list] + list(control_list)


# 2. Declaration


def rebuild_declaration(
    paths: Mapping[str, Path], datasets: Sequence[Mapping[str, str]]
) -> tuple[decl.Declaration, str]:
    """The declaration for the files and the fingerprints of this run, and its hash.

    `datasets` is the runner's `[{id, sha256}]`. The classes file is hashed again and must equal its fingerprint, and so
    must the input rule file (which `decl.load_input_rule` also holds to its pinned hash: no run can use other pins
    than `decl.STAGE0_PINS`, ruling A76, so no pin is passed here). The hash of the price test file that enters the
    declaration is the runner's fingerprint of that file. The `code_digest` field is `calibrate_x1.code_digest()`
    (every `*.py` of `sandbox/` except the tests, and `r4`), as X1's.
    """
    sha = {str(d["id"]): str(d["sha256"]) for d in datasets}
    absent = [name for name in DATASET_KINDS if name not in sha]
    if absent:
        raise ConfigError(f"no fingerprint for the datasets {absent}")
    classes = load_classes(paths[CLASSES_ID])
    if sha[CLASSES_ID] != classes.file_sha256:
        raise ConfigError("the classes file changed after the runner fingerprinted it")
    rule = decl.load_input_rule(paths[INPUT_RULE_ID])
    if sha[INPUT_RULE_ID] != rule.file_sha256:
        raise ConfigError("the input rule file changed after the runner fingerprinted it")
    price = decl.load_price_test(paths[PRICE_TEST_ID], sha[PRICE_TEST_ID])
    declaration = decl.build_declaration(
        classes, rule, price, {name: sha[name] for name in decl.FINGERPRINT_NAMES}, code_digest()
    )
    return declaration, decl.declaration_hash(declaration)


# 3. Market


@dataclass(frozen=True, eq=False)
class XS2Market:
    """Everything the run reads, loaded once.

    - `flow`: the X1 universe object (panel, funding frames, reader counters) and the daily taker-buy volume.
    - `scores`: the score matrices of the kept signals at the declared lookbacks, with the declared months masked.
    - `kept`: the kept signals of the declaration.
    - `windows`: per kept signal its first month and masked months (`decl.effective_windows`).
    """

    flow: feat.FlowMarket
    scores: feat.FlowScores
    kept: tuple[str, ...]
    windows: Mapping[str, tuple[str, tuple[str, ...]]]

    @property
    def universe(self) -> Any:
        return self.flow.universe

    @property
    def panel(self) -> book.Panel:
        return self.flow.panel


_MARKET: dict[str, XS2Market] = {}


def build_market(flow: feat.FlowMarket, declaration: decl.Declaration) -> XS2Market:
    """The scores of the kept signals for a loaded market, with the declaration's masked months.

    This is the call `feat.preflight_xs2` makes, so the study scores what the preflight counted. The lookbacks are the
    default, `decl.LOOKBACKS`.
    """
    kept = declaration.kept
    windows = decl.effective_windows(declaration.input_rule, declaration.price_test)
    scores = feat.scores_from_flow(
        flow.panel, flow.taker_buy, masked_months={s: windows[s][1] for s in kept}, signals=kept
    )
    return XS2Market(flow=flow, scores=scores, kept=kept, windows=windows)


def load_flow(paths: Mapping[str, Path]) -> feat.FlowMarket:
    """The two pulls under the classes file. Reads files. It takes no declaration, because the scan's reader reloads the
    universe through it and needs neither the declaration nor a score. The loader's refusals propagate."""
    return feat.open_market(paths[BARS_ID], paths[FUNDING_ID], load_classes(paths[CLASSES_ID]))


def load_market(paths: Mapping[str, Path], declaration: decl.Declaration) -> XS2Market:
    """The market of this run: the pulls, then the scores of the declaration."""
    return build_market(load_flow(paths), declaration)


def book_prepared(market: XS2Market) -> xs2_cells.XS2Prepared:
    """The book part's `XS2Prepared`: X1's prepared panel and the market's scores.

    # CHOICE: `scores_panel` is `market.flow.panel`, the panel the scores were built on (`build_market` passes
    # `flow.panel` to `scores_from_flow`), and `market.panel` is that same object, so the panel comparison of
    # `prepare_xs2` cannot fail through this function. Its shape check of the score matrices can.
    """
    return xs2_cells.prepare_xs2(market.panel, market.universe.funding, market.scores, scores_panel=market.flow.panel)


def _market_key(context: Context) -> str:
    return f"{context.config_hash}:{context.commit}"


# 4. Plan, look-ahead cases


def _book_universe(U: int) -> str:
    return f"top-{U}-by-quote-volume"


def _control_universe(control_id: str) -> str:
    match = _EQW_RE.fullmatch(control_id)
    if match is not None:
        return _book_universe(int(match.group(2)))
    # CHOICE: the flat baseline holds no coin ("none").
    if control_id == decl.BASELINE_FLAT_ID:
        return NO_UNIVERSE
    raise ValueError(f"a control that is neither an equal-weight id nor the flat baseline: {control_id!r}")


def plan(context: Context) -> list[Planned]:
    """The trial lines (320 with both signals kept), then the controls (9), each of configurations 1.

    Refused: a config that `parse_config` refuses, a bad `XS2_WORKERS`, and a declaration hash that differs from the
    one rebuilt here from the files, the fingerprints of the pulls and the code of `sandbox/`. The market is read here
    (and cached for `run`), so the span of every record is the panel's first day to the end of its last day, which
    cannot pass the end of exploration.
    """
    settings = parse_config(context.config)
    worker_count()  # a bad XS2_WORKERS is refused before the runner charges the run
    declaration, rebuilt = rebuild_declaration(context.paths, context.datasets)
    if rebuilt != settings.declaration_hash:
        raise ConfigError(
            f"the declaration hash of the config ({settings.declaration_hash}) differs from the rebuilt one ({rebuilt})"
        )
    # The runner has just reset its count of refused rows, so this run has to read the files itself.
    _MARKET.clear()
    market = load_market(context.paths, declaration)
    _MARKET[_market_key(context)] = market
    panel = market.panel
    span = (int(panel.days[0]), int(panel.days[-1]) + DAY_MS)
    planned = [
        Planned(
            record_id=decl.line_id(line),
            kind="trial",
            universe=_book_universe(line.U),
            span=span,
            input=INPUT_OF_SIGNAL[line.signal],
            horizon="1d",
            target="relative-rank",
            configurations=1,
        )
        for line in lines(declaration.kept)
    ]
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
    """A wide frame of daily bars with the taker-buy volume for the look-ahead check, one row per day.

    Column `dayTime` (ms, never altered by the check) and, per coin i, `open_i`, `high_i`, `low_i`, `close_i`,
    `volume_i` and `taker_i`, with `low <= close <= high` and `0 < taker < volume` on every row as drawn.
    """
    rng = np.random.default_rng(CAUSAL_SEED)
    t_len, n = CAUSAL_DAYS, CAUSAL_COINS
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.02, (t_len, n)), axis=0))
    opens = np.vstack([np.full((1, n), 100.0), close[:-1]])
    high = np.maximum(opens, close) * (1.0 + rng.uniform(0.001, 0.02, (t_len, n)))
    low = np.minimum(opens, close) * (1.0 - rng.uniform(0.001, 0.02, (t_len, n)))
    volume = rng.uniform(100.0, 200.0, (t_len, n))
    taker = volume * rng.uniform(0.2, 0.8, (t_len, n))
    columns: dict[str, np.ndarray] = {"dayTime": (CAUSAL_START_DAY + np.arange(t_len, dtype=np.int64)) * DAY_MS}
    for i in range(n):
        columns[f"open_{i}"] = opens[:, i]
        columns[f"high_{i}"] = high[:, i]
        columns[f"low_{i}"] = low[:, i]
        columns[f"close_{i}"] = close[:, i]
        columns[f"volume_{i}"] = volume[:, i]
        columns[f"taker_{i}"] = taker[:, i]
    return pd.DataFrame(columns)


def _score_columns(frame: pd.DataFrame) -> pd.DataFrame:
    """The scores of `feat.scores_from_flow` on the frame's bars, one column per coin, signal and lookback.

    The check alters later rows by scaling and shifting them, which can give a non-positive price, a negative volume or
    a taker value above the volume: the score code reads each as an unusable day and does not raise.
    """
    n = CAUSAL_COINS
    t_len = len(frame)

    def stack(prefix: str) -> np.ndarray:
        return np.column_stack([frame[f"{prefix}_{i}"].to_numpy(dtype=np.float64) for i in range(n)])

    panel = book.Panel(
        days=frame["dayTime"].to_numpy(dtype=np.int64),
        symbols=tuple(f"C{i}USDT" for i in range(n)),
        open=stack("open"),
        high=stack("high"),
        low=stack("low"),
        close=stack("close"),
        volume=stack("volume"),
        quote_volume=np.full((t_len, n), 1_000_000.0),
    )
    taker = stack("taker")
    # As `feat.market_from_frames` does: a day without a bar has no taker-buy volume either.
    taker[~book.has_bar(panel)] = np.nan
    with np.errstate(all="ignore"):
        scores = feat.scores_from_flow(panel, taker)
    out: dict[str, np.ndarray] = {}
    for (name, length), matrix in sorted(scores.matrices.items()):
        for i in range(n):
            out[f"{name}_L{length}_{i}"] = matrix[:, i]
    return pd.DataFrame(out, index=frame.index)


def causal_cases(context: Context | None = None) -> list[CausalCase]:
    """The look-ahead cases of the registered run: nine in all.

    - `xs2-causal-scores`: `feat.scores_from_flow` on a wide frame, a score at row t must not change when later rows
      are removed or altered.
    - the eight cases of `x1_cells.causal_cases()`: the book engine that `xs2_cells` calls (ranks, targets, series).

    # CHOICE: the book cases are X1's, on X1's three signals: `xs2_cells` reuses the same book code and adds only the
    # score source and the carrier cell, which the first case covers on the scores. Four limits. A look-ahead that only
    # real bars trigger is not exercised, because the check alters later rows into values that the code reads as
    # missing. A dependence that lies inside one row is not seen: the score of day d is read from the bars up to day
    # d, so a position over day d that used the score of day d is one row of one day and no cut separates it from the
    # row it feeds. The month masks are calendar labels of the day and are not exercised by this case (it passes
    # none). And no case passes a score of `scores_from_flow` through `XS2Prepared` and `xs2_cells.score_book_cell`,
    # so a look-ahead between the score matrices and the book is not exercised here (the book engine is X1's, tied
    # cell by cell in `test_sandbox_xs2_cells.py`).
    """
    return [CausalCase("xs2-causal-scores", _score_columns, _causal_frame()), *x1_cells.causal_cases()]


# 5. Results


def cost_text() -> str:
    """The cost model of every line, as the runner records it."""
    tiers = ", ".join(f"{bps:g} bps up to rank {upper}" for upper, bps in costs.SLIPPAGE_TIERS)
    return (
        f"taker fee {decl.FEE * 1e4:g} bps a side plus slippage by volume rank ({tiers}, {decl.TAIL_BPS:g} bps beyond "
        f"rank {costs.SLIPPAGE_TIERS[-1][0]} or unranked; the ten signal coins pay the larger of that tier and their "
        "own figure), funding from every settlement of the pull; book views at tails of "
        f"{decl.VIEW_TAIL_BPS[1]:g} and {decl.VIEW_TAIL_BPS[0]:g} bps"
    )


def _finite_or_none(value: float | None) -> float | None:
    return None if value is None or not math.isfinite(value) else float(value)


def _years(figures: Sequence[Any]) -> tuple[Year, ...]:
    return tuple(Year(year=y.year, n=y.n, gross=y.gross, net=y.net) for y in figures)


def to_result(record_id: str, scored: CellResult | ControlResult) -> Result:
    """The runner's `Result` of one scored line: one segment `book`.

    A trial has the observed tested t, its bootstrap draws (finite, so that the runner's p equals the engine's) and the
    extras `pSign`, `tail25Net`, `tail10Net` and `exits` (the number of missing-bar exits on the series' days). A
    control has its raw sums and years and no null. A line with no figure has a segment with no years and every
    figure None.

    # CHOICE: copy of C1m's `_book_to_result` (an underscore name is not imported), which is X1's `to_result` with the
    # cost text of this study. A test ties it to X1's in every field of `Result` except `cost`.
    """
    cost = cost_text()
    if scored.status != STATUS_OK:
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


# 6. Scoring


def score_part(
    market: XS2Market,
    line_list: Sequence[decl.XS2Cell],
    control_list: Sequence[str],
    *,
    module_seed: int,
    sign_seed: int,
    workers: int,
    draws: int,
    sign_draws: int,
) -> list[CellResult | ControlResult]:
    """The lines, then the controls, scored on the universe's panel with the market's scores.

    The engine refuses a market whose score matrices are not of the panel's shape (`book_prepared`).
    """
    return xs2_cells.score_all(
        book_prepared(market),
        line_list,
        control_list,
        module_seed=module_seed,
        sign_seed=sign_seed,
        workers=workers,
        draws=draws,
        sign_draws=sign_draws,
    )


# 6b. Artifacts (build brief 32e2)


# CHOICE: the book and features code of this section is a copy of C1m's (`c1m_carry_positioning`, sections 6b, 6c and
# 6e), which the module does not import (ruling A88): `expected_books`, `_growth`, `_funding_dense`,
# `_own_book`, `_trade_split`, `_cost_matrix`, `_rows_of`, `book_line_rows`, `_book_table`, `_book_daily_table`,
# `_is_written_cell`, `_group_keys`, `_unique_groups`, `_bytes_by_cell`, `_marked_schema`, `_refuse_existing`,
# `_refuse_sealed_days`, `write_book_artifacts`, `_same`, `_close`, `_Grid`, `_dense`, `_settlement_funding`,
# `_refuse_early_rows`, `_check_cost_column`, `_rebuild_line`, `_funding_sample`, `_group_columns`,
# `BOOK_DAILY_COLUMNS`, `_check_schema`, `check_book_artifacts`, `FeaturesReport`, `_feature_keys`, `_feature_schema`,
# `write_features`, `check_features` (C1m's copies are themselves copies of X1's underscore helpers, ruling A93). They
# differ from C1m's in the substitutions of build brief 32e2 section 4 only: a line is `decl.XS2Cell`, the prepared
# object is `xs2_cells.XS2Prepared`, the score is `feat.signal_matrix` of `xs2_features`, `_feature_keys` orders by
# `decl.SIGNALS`, `ArtifactsReport` holds the book and features reports (no single-coin file) and `write_artifacts`
# takes no single-coin argument. The id of a line is `decl.line_id` and never the carrier's. Tests tie each copy to
# C1m's (`tests/test_sandbox_xs2_artifacts.py`): the three files equal C1m's writer's value for value on a panel where
# an XS2 score is a C1m score, and each helper is called beside its original.


def expected_books(line: decl.XS2Cell) -> tuple[str, ...]:
    """The `book` values written for a book line: a delay-0 cell holds its own book and its twins (`twin-<lag>`, the
    lags of the carrier cell), a delay-1 cell its own book. X1's rule (`x1_cross_section.expected_books`) on
    the carrier."""
    return x1_expected_books(decl.carrier(line))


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


def book_line_rows(prep: xs2_cells.XS2Prepared, line: decl.XS2Cell, result: CellResult) -> list[BookRows]:
    """The books written for one book line with a figure, from the day before its series starts.

    A delay-0 cell: its own book (`book` value `cell`) and every twin book (`twin-<lag>`), as `book.twin_books` builds
    them from the XS2 signal matrix through the carrier cell. A delay-1 cell: its own book only. The scan's series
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
    """What `write_artifacts` wrote: the report of each group, in the order of the four files."""

    book: ArtifactReport
    features: FeaturesReport

    @property
    def names(self) -> tuple[str, ...]:
        """The four file names in the order daily, weights, funding, features."""
        return (*self.book.names, *self.features.names)


def write_book_artifacts(
    prep: xs2_cells.XS2Prepared,
    funding_frames: Mapping[str, pd.DataFrame],
    cells: Sequence[decl.XS2Cell],
    control_list: Sequence[str],
    scored: Sequence[CellResult | ControlResult],
    run_dir: Path,
    *,
    keep: bool = True,
) -> ArtifactReport:
    """Write `daily.parquet` (every book line with a figure, the book controls and the flat baseline),
    `weights.parquet` and `funding.parquet` (the books of every cell with a figure, both delays), once, and check that
    they reproduce the figures of the run. X1's rules (`x1_cross_section.write_artifacts`) with the XS2 line ids.

    A delay-0 cell writes its own book (`book` value `cell`) and its twin books (`twin-<lag>`), a delay-1 cell its own
    book, so that the scan can rebuild `testedGross` and `testedNet` of every delay-0 cell and the net of every delay-1
    line from the stored books alone. The controls and the flat baseline write rows in `daily.parquet` only and a line
    with no figure writes nothing. One row group per line in `daily.parquet`, one per cell and book in the other two.
    The weights of a cell are rebuilt from the XS2 signal matrix through the carrier cell and its stale lags.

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
    line: decl.XS2Cell,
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
    prep: xs2_cells.XS2Prepared,
    funding_frames: Mapping[str, pd.DataFrame],
    cells: Sequence[decl.XS2Cell],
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
    which the scorer made by a separate path (`xs2_cells.score_book_cell`).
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


def _feature_keys(scores: feat.FlowScores) -> list[tuple[str, int]]:
    """The `(name, L)` of every matrix, in the order of `decl.SIGNALS` then L."""
    order = {name: i for i, name in enumerate(decl.SIGNALS)}
    return sorted(scores.matrices, key=lambda key: (order[key[0]], key[1]))


def _feature_schema(keys: Sequence[tuple[str, int]]) -> pa.Schema:
    return pa.schema(
        [("coin", pa.string()), ("day", pa.int64()), *((f"{name}_{length}", pa.float64()) for name, length in keys)]
    )


def write_features(scores: feat.FlowScores, panel: book.Panel, run_dir: Path, *, keep: bool = True) -> FeaturesReport:
    """Write `features.parquet`: one row per (coin, day) of the whole panel, one float64 column per matrix of `scores`
    (`<name>_<L>`, NaN written as null), `coin` (string) and `day` (int64, ms) first, one row group per coin, zstd. Then
    read it back and require every value to equal `xs2_features.signal_matrix` exactly.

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


def check_features(scores: feat.FlowScores, panel: book.Panel, path: Path) -> int:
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


# 6d. All four files


def write_artifacts(
    prep: xs2_cells.XS2Prepared,
    market: XS2Market,
    cells: Sequence[decl.XS2Cell],
    control_list: Sequence[str],
    scored: Sequence[CellResult | ControlResult],
    run_dir: Path,
    *,
    keep: bool = True,
) -> ArtifactsReport:
    """Write the four files, in the order daily, weights, funding, features, and check them.

    Each group is written under partial names, checked and renamed by its own writer (`write_book_artifacts`,
    `write_features`). Any failure of either group, a SIGTERM (`Terminated`) included, removes every partial and final
    file of the four, so a failed run leaves no artifact of this study: the file names are checked first and a name that
    exists is refused before anything is written, and nothing already there is removed.
    """
    run_dir.mkdir(parents=True, exist_ok=True)
    _refuse_existing(run_dir, ARTIFACT_FILES)
    try:
        book_report = write_book_artifacts(
            prep, market.universe.funding, cells, control_list, scored, run_dir, keep=keep
        )
        features_report = write_features(market.scores, market.panel, run_dir, keep=keep)
    except BaseException:
        for name in ARTIFACT_FILES:
            (run_dir / name).unlink(missing_ok=True)
            (run_dir / f"{name}{PARTIAL_SUFFIX}").unlink(missing_ok=True)
        raise
    return ArtifactsReport(book=book_report, features=features_report)


# 7. Report sections


def _fmt(value: float | int | None) -> str:
    # CHOICE: copy of C1m's `_fmt`.
    if value is None:
        return "n/a"
    if isinstance(value, (int, np.integer)):
        return str(int(value))
    return f"{float(value):.6g}"


def _md_table(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> str:
    # CHOICE: copy of C1m's `_md_table`.
    out = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
    for row in rows:
        out.append("| " + " | ".join(r if isinstance(r, str) else _fmt(r) for r in row) + " |")  # type: ignore[arg-type]
    return "\n".join(out)


def _declaration_section(declaration: decl.Declaration, digest: str) -> str:
    counts = declaration.counts
    windows = decl.effective_windows(declaration.input_rule, declaration.price_test)
    rows: list[tuple[str, object]] = [
        ("declaration hash", digest),
        ("kept signals", ", ".join(declaration.kept)),
    ]
    for name in declaration.kept:
        rows.append((f"first month {name}", windows[name][0]))
        rows.append((f"masked months {name}", len(windows[name][1])))
    rows.extend(
        [
            ("pairs", counts["pairs"]),
            ("cells (delay 0)", counts["cells"]),
            ("trial lines (charged)", counts["trialLines"]),
            ("controls", counts["controls"]),
            ("charged in all", counts["charged"]),
            ("planned", counts["planned"]),
            ("unrun", counts["unrun"]),
            ("module seed", declaration.module_seed),
            ("sign seed", declaration.sign_seed),
            ("calibration seed", declaration.calibration_seed),
            ("input rule file sha256", declaration.input_rule.file_sha256),
            ("price test file sha256", declaration.price_test.file_sha256),
            ("classes file sha256", declaration.classes_sha256),
            ("exchangeInfo sha256", declaration.exchange_info_sha256),
            ("constants source sha256", declaration.constants_source_sha256),
            *((f"fingerprint {name}", sha) for name, sha in sorted(declaration.fingerprints.items())),
            ("code digest", declaration.code_digest),
        ]
    )
    return "## Declaration\n\n" + _md_table(("field", "value"), rows)


def _preflight_section(facts: Mapping[str, Any]) -> str:
    """Counts and day names only: what the data can support before anything is scored (`feat.preflight_xs2` as tables).

    No symbol name is printed: `xs2.perCoin`, `base.fundingGaps.perCoin` and the per-coin missing bars stay in the
    preflight file, and only their numbers of coins are shown. No price, rate or volume is printed.
    """
    base, xs2 = facts["base"], facts["xs2"]
    kept = list(xs2["keptSignals"])
    lookbacks = [str(length) for length in decl.LOOKBACKS]
    columns = [(name, length) for name in kept for length in lookbacks]
    availability = xs2["availability"]
    months = list(availability[kept[0]][lookbacks[0]]["monthEnd"])
    gaps = base["fundingGaps"]
    missing = base["missingBars"]
    summary = list(base["summary"].items())
    usable = [
        [name, block["barDays"], block["defectDays"], block["maskedDays"], block["usableDays"]]
        for name, block in xs2["usable"].items()
    ]
    defects = [[name, kind, count] for name, block in xs2["defects"].items() for kind, count in block.items()]
    blocked = [
        [name, f"L{length}", count] for name, block in xs2["blockedWindows"].items() for length, count in block.items()
    ]
    month_rows = [
        [month, *(availability[name][length]["monthEnd"][month] for name, length in columns)] for month in months
    ]
    first_rows = [
        [
            name,
            f"L{length}",
            *(availability[name][length]["firstDayWith10Fresh"][str(U)] or "n/a" for U in decl.UNIVERSES),
        ]
        for name, length in columns
    ]
    gap_rows = [
        *((f"funding gaps kind {kind}", count) for kind, count in sorted(gaps["totals"].items())),
        ("coins with a funding gap", gaps["coinsWithGaps"]),
        ("coins with no funding file", len(gaps["noFundingFile"])),
        ("missing bars inside a coin's life, all coins", missing["total"]),
        ("coins with a missing bar inside their life", sum(1 for count in missing["perCoin"].values() if count > 0)),
    ]
    reader_rows = [
        (f"{pull} {key}", count) for pull, block in base["reader"].items() for key, count in sorted(block.items())
    ]
    return "\n\n".join(
        [
            "## Preflight (return free)",
            "Counts and day names only: no symbol name, price, rate or volume is printed. The per-coin counts stay "
            "in the preflight file.",
            _md_table(("field", "value"), summary),
            "Days per kept signal (all coins):",
            _md_table(("signal", "bar days", "defect days", "masked days", "usable days"), usable),
            "Defect classes per kept signal:",
            _md_table(("signal", "class", "days"), defects),
            "Windows with every day a bar and at least one day unusable, per kept signal and lookback:",
            _md_table(("signal", "lookback", "windows"), blocked),
            "Coins with a fresh score on each month's last day:",
            _md_table(("month", *(f"{name} L{length}" for name, length in columns)), month_rows),
            "First day on which a universe holds 10 coins with a fresh score:",
            _md_table(("signal", "lookback", *(f"U = {U}" for U in decl.UNIVERSES)), first_rows),
            "Funding gaps, missing bars and the reader's counts:",
            _md_table(("field", "value"), [*gap_rows, *reader_rows]),
            str(xs2["availabilityNote"]),
        ]
    )


def _cell_table(results: Sequence[CellResult]) -> str:
    # CHOICE: copy of C1m's `_book_cell_table`, the same eighteen columns in the same order, one row per trial line.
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
        "## Cells\n\nOne row per charged trial line in declaration order (not ranked). Sums are simple sums of "
        "daily returns on capital 1, nothing compounded. `net sum` is after funding and `net without funding` is not. "
        "`exits` is the number of missing-bar exits on the days of the series.\n\n" + _md_table(headers, rows)
    )


def _control_table(book_controls: Sequence[ControlResult]) -> str:
    # CHOICE: copy of C1m's `_control_table` without its single-coin baseline.
    rows: list[list[object]] = [
        [r.control_id, r.status, r.n_days, r.gross_sum, r.net_sum, r.raw_t] for r in book_controls
    ]
    return "## Controls\n\nRaw figures only: no twin, no p.\n\n" + _md_table(
        ("control", "status", "days", "gross sum", "net sum", "raw t"), rows
    )


def _year_table(book_results: Sequence[CellResult]) -> str:
    # CHOICE: copy of C1m's `_year_table` for the book cells only: the delay-0 cells with a figure.
    totals: dict[int, list[float]] = {}
    for r in book_results:
        if r.status != STATUS_OK or r.cell.delay != 0:
            continue
        for y in r.years or ():
            t = totals.setdefault(y.year, [0.0, 0.0, 0.0, 0.0, 0.0])
            t[0] += 1
            t[1] += y.gross
            t[2] += y.net
            t[3] += 1.0 if y.net > 0.0 else 0.0
            t[4] += y.n
    rows = [
        [str(year), int(t[0]), t[4] / t[0], t[1] / t[0], t[2] / t[0], int(t[3])] for year, t in sorted(totals.items())
    ]
    headers = ("year", "cells", "mean days", "mean gross sum", "mean net sum", "cells with net > 0")
    return (
        "## Calendar years\n\nOver the delay-0 cells with a figure, per UTC calendar year: the mean of the cells' "
        "gross and net sums in that year and how many cells had a positive net sum. No cell is ranked. The year rows "
        "of every line are in the record tables.\n\n" + _md_table(headers, rows)
    )


def _artifact_section(report: ArtifactsReport) -> str:
    """Built after the writes, from the values they return: it calls nothing on the market."""
    book_check = report.book.check
    if book_check.funding_stride <= 1:
        funding = "every line with a figure"
    else:
        funding = (
            f"{book_check.funding_cells_checked} of the {book_check.cells_rebuilt} lines with a figure, "
            f"a seeded sample of one in {book_check.funding_stride} (seed {book_check.funding_seed})"
        )
    files = {**report.book.rows, **report.features.rows}
    sizes = {**report.book.file_bytes, **report.features.file_bytes}
    rows = [(name, files[name], sizes[name]) for name in report.names]
    book_text = (
        f"Book lines (X1's schemas): {DAILY_FILE} holds one row per charged book line and day of its series "
        "(cell, day, gross, cost, funding, netExFunding, net, testedGross, testedNet, held), the book controls "
        f"included. {WEIGHTS_FILE} and {FUNDING_FILE} hold the books of every delay-0 and delay-1 book line with a "
        "figure, one row group per line and book (`cell` for its own book, `twin-<lag>` for each twin book of a "
        "delay-0 line): the weight held after the day's open, the notional traded and its cost, and the funding "
        "charged per coin and day. They were read back, and the series of every book line with a figure, and its "
        f"twins, was rebuilt from them through the series builder of the engine within 1e-12 of {DAILY_FILE}: gross, "
        "cost, funding, netExFunding, net and the coins held, and for a delay-0 line testedGross and testedNet. The "
        f"twins of a delay-1 line are not stored, so its tested columns are not rebuilt. {book_check.cells_rebuilt} "
        f"cells and {book_check.books_rebuilt} books were rebuilt. The funding rows were also re-derived from the "
        f"raw settlements of the pull for {funding}."
    )
    features_text = (
        f"{FEATURES_FILE}: one row per coin and day of the whole panel and one column per signal and window "
        f"({report.features.matrices} matrices, {report.features.columns} columns with coin and day), a null where "
        "the score is missing, one row group per coin. It was read back and "
        f"{report.features.values_checked} values were compared with the score matrices exactly. The scan does not "
        "read it."
    )
    return f"## Artifacts\n\n{book_text}\n\n{features_text}\n\n" + _md_table(("file", "rows", "bytes"), rows)


def _header(declaration: decl.Declaration, digest: str) -> list[str]:
    fingerprints = ", ".join(f"{name} {sha}" for name, sha in sorted(declaration.fingerprints.items()))
    return [
        *HEADER_LINES,
        f"Cost model: {cost_text()}.",
        f"Data fingerprints: {fingerprints}, classes file {declaration.classes_sha256}, input rule file "
        f"{declaration.input_rule.file_sha256}, price test file {declaration.price_test.file_sha256}. "
        f"Declaration {digest}.",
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
    """Score every line, map the results, build the report sections, then write the four artifacts and check them.

    All of the real-data work (reading, scoring, mapping, validation of the results against the plan) and every section
    of the report that does not describe the artifacts happen in the order the brief gives, before the first file is
    written. The artifacts are the last step that can fail: each group is written under a partial name, read back,
    checked and renamed, the artifact section is built from the values the writes return, and `StudyOutput.artifacts`
    lists the four names in the order daily, weights, funding, features. A failure, a SIGTERM (while the run is in the
    main thread) included, leaves no artifact.
    """
    with _sigterm_raises():
        return _run(context, planned)


def _result_id(result: CellResult | ControlResult) -> str:
    """The id a book engine gave a result: the XS2 line id of a line, the control id of a control."""
    return result.cell_id if isinstance(result, CellResult) else result.control_id


def _same_ids(what: str, planned_ids: Sequence[str], got_ids: Sequence[str]) -> None:
    """Refuse results whose ids are not the planned ids at the same positions, naming the first difference.

    # CHOICE: copy of C1m's `_same_ids`.
    """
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
    line_list, control_list = lines(declaration.kept), controls()
    ids = _line_ids(line_list, control_list)
    if [p.record_id for p in planned] != ids:
        raise ValueError("the planned records are not the lines of the declaration")
    market = _MARKET.pop(_market_key(context), None) or load_market(context.paths, declaration)
    if market.universe.classes_sha256 != declaration.classes_sha256:
        raise ConfigError(
            f"the universe was built with the classes file {market.universe.classes_sha256}, "
            f"the declaration names {declaration.classes_sha256}"
        )
    if market.kept != declaration.kept:
        raise ConfigError(f"the market holds the signals {market.kept}, the declaration keeps {declaration.kept}")
    scored = score_part(
        market,
        line_list,
        control_list,
        module_seed=settings.module_seed,
        sign_seed=settings.sign_seed,
        workers=worker_count(),
        draws=NULL_RESAMPLES,
        sign_draws=SIGN_DRAWS,
    )
    # The results are mapped to the plan by position, so each id is checked against the planned one first: a reordering
    # in the engine is a loud error and never transposed figures.
    if len(scored) != len(ids):
        raise ValueError(f"book part: {len(scored)} results for {len(ids)} planned")
    _same_ids("lines and controls", ids, [_result_id(r) for r in scored])
    scored_by_id: dict[str, CellResult | ControlResult] = dict(zip(ids, scored, strict=True))
    results = [to_result(record_id, scored_by_id[record_id]) for record_id in ids]
    runner.validate_results(planned, results)

    line_results = [r for r in scored[: len(line_list)] if isinstance(r, CellResult)]
    control_results = [r for r in scored[len(line_list) :] if isinstance(r, ControlResult)]
    facts = feat.preflight_xs2(market.flow, market.windows, market.kept)
    sections = [
        _declaration_section(declaration, digest),
        _preflight_section(facts),
        _cell_table(line_results),
        _control_table(control_results),
        _year_table(line_results),
    ]
    # The artifacts come last: nothing after them can fail. CHOICE: the book part's `XS2Prepared` is built a second time
    # here, after the scoring (`score_part` keeps its signature and builds its own), which costs one more
    # `prepare_panel` and no result.
    prep = book_prepared(market)
    report = write_artifacts(prep, market, line_list, control_list, scored, context.run_dir)
    sections.append(_artifact_section(report))
    return StudyOutput(
        results=results, sections=sections, artifacts=list(report.names), header=_header(declaration, digest)
    )


# 9. Preflight command


def run_preflight(config_path: str, write: Callable[[str], None]) -> int:
    """Counts of the declaration, the universe and the data, and the declaration hash for the config. No position, no
    return, no price, no symbol name.

    Returns 1 (after printing everything) when the hash of the config differs from the rebuilt one. The market is loaded
    as `plan` loads it. It computes no score beyond what `feat.preflight_xs2` computes for its counts.
    """
    with open(config_path, encoding="utf-8") as handle:
        config = json.load(handle)
    runner.validate_config(config)
    settings = parse_config(config)
    datasets = runner.fingerprint(config["datasets"])
    paths = {entry["id"]: Path(entry["path"]) for entry in config["datasets"]}
    declaration, digest = rebuild_declaration(paths, datasets)
    market = load_market(paths, declaration)
    facts = feat.preflight_xs2(market.flow, market.windows, market.kept)
    matches = digest == settings.declaration_hash
    counts = declaration.counts
    write(f"declaration hash {digest}")
    write(f"config declarationHash {'matches' if matches else 'DIFFERS'}")
    write(f"signals {','.join(declaration.kept)}")
    for key in ("pairs", "cells"):
        write(f"{key} {counts[key]}")
    write(f"trial_lines {counts['trialLines']}")
    for key in ("controls", "charged", "planned", "unrun"):
        write(f"{key} {counts[key]}")
    for key, value in market.universe.summary().items():
        write(f"{key} {value}")
    write(f"firstDay {iso_day(int(market.panel.days[0]))}")
    write(f"explore end {EXPLORE_END}")
    for name, block in facts["xs2"]["usable"].items():
        write(
            f"usable {name} barDays={block['barDays']} defectDays={block['defectDays']} "
            f"maskedDays={block['maskedDays']} usableDays={block['usableDays']}"
        )
    for name in market.kept:
        for length in decl.LOOKBACKS:
            first = facts["xs2"]["availability"][name][str(length)]["firstDayWith10Fresh"]
            days = " ".join(f"U{U}={first[str(U)] or 'n/a'}" for U in decl.UNIVERSES)
            write(f"firstDayWith10Fresh {name} L{length} {days}")
    return 0 if matches else 1


# 10. Timing command (build brief 32e3, study brief "Size and run time" and engine part 5)

# CHOICE: the copies of this section and their sources. The constants `SIZE_LIMIT_BYTES`, `REAL_DAYS`,
# `PROJECTED_DAYS`, `TIMING_START_DAY`, `TIMING_DAYS` and `TIMING_COINS` are X1's values (`x1_cross_section`), tied by a
# test. Every function and class below is the BOOK half of C1m's timing section (`c1m_carry_positioning`, section 10,
# which this module does not import, ruling A88) without anything that names a single-coin cell, tied to it by tests:
# `_peak_memory_mb` (itself a copy of X1's), `timing_panel`, `grid_groups`, `size_sample_cells`, `timing_sample`,
# `GridCounts`, `grid_counts`, `BookSample`, `FileRates`, `Projection`, `_group_sizes`, `book_samples`, `_largest`,
# `project_bytes`, `projection_is_estimate` and `run_timing`. What differs from C1m's: a line is `decl.XS2Cell`, the
# market is `timing_market` below (a flow array and the XS2 scores in place of C1m's inputs), the scoring seeds are the
# two timing seeds and never a declared one (ruling A120), the files are the four of this study, and the preflight is
# not timed.
SIZE_LIMIT_BYTES = 40 * 10**9
# The real panel, 2020-01-01 to 2024-12-31 inclusive, holds 1,827 days. The limit is judged on it, and the brief's
# "about 3,000 days" is projected too, as a second figure.
REAL_DAYS = 1_827
PROJECTED_DAYS = (REAL_DAYS, 3_000)
# A day number since 1970-01-01: 2017-01-01. 2,900 days from it end on 2024-12-09, before the end of exploration.
TIMING_START_DAY = 17_167
TIMING_DAYS = 2_900
TIMING_COINS = 400
# Not a declared, registered or reserved seed (none is in `decl.SEEDS_IN_USE`, a test refuses a collision): the timing
# panel and its flow array draw from `TIMING_SEED`, the scoring of the sample from the two others. The seconds and the
# bytes do not depend on the value of a seed, and the declared module and sign seeds are drawn from only by the
# registered run (ruling A120).
TIMING_SEED = 515_155
TIMING_MODULE_SEED = 515_156
TIMING_SIGN_SEED = 515_157
# CHOICE: the shortest panel and the fewest coins the command accepts. The ten signal coins are always in the panel, so
# 11 coins is the least that leaves a coin outside them, and 40 days is the least on which a one-day book can hold. The
# fewest lines are one delay pair.
TIMING_MIN_DAYS = 40
TIMING_MIN_COINS = len(book.COIN_SLIPPAGE_BPS) + 1
TIMING_MIN_LINES = 2
# CHOICE: the lookbacks that size the book artifacts: the shortest turns the book over fastest and the longest is the
# other end. A `rev` book has the rows of its `mom` book (test 21 of build brief 32e2), so only `mom` is sampled. The
# lookbacks 3, 7 and 14 and `rev` are estimated from the sampled lines and not measured.
SIZE_SAMPLE_LOOKBACKS = (1, 30)
SIGNAL_COINS = tuple(sorted(book.COIN_SLIPPAGE_BPS))
NOT_TIMED = (
    "the readers of the um-1d and um-funding pulls with the classes file (feat.open_market), the rebuild of the "
    "declaration (code_digest included), feat.preflight_xs2, to_result and runner.validate_results, the report "
    "tables, and the runner's own steps (dataset fingerprints, the look-ahead check of causal_cases, the sha256 of "
    "the four artifacts, the log)"
)

BookKind = tuple[str, int, int, int]  # (weights, H, U, delay)
GroupKind = tuple[str, int, int]  # (weights, H, U)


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

    # CHOICE: copy of C1m's `timing_panel` (the draws are the same, so a test ties it to C1m's on equal arguments),
    # because `x1_cross_section.timing_panel` draws a panel whose only whole-life coin is BTC and so cannot hold the ten
    # signal coins as columns.
    """
    if n_coins < TIMING_MIN_COINS:
        raise ValueError(f"the panel needs at least {TIMING_MIN_COINS} coins: the ten signal coins and one other")
    rng = np.random.default_rng(seed)
    others = tuple(f"S{i:04d}USDT" for i in range(1, n_coins - len(SIGNAL_COINS) + 1))
    symbols = tuple(sorted((*SIGNAL_COINS, *others)))
    is_signal = np.array([s in SIGNAL_COINS for s in symbols])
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


def timing_flow(panel: book.Panel, seed: int = TIMING_SEED) -> np.ndarray:
    """The daily taker-buy volume of a timing panel: float64 of the panel's shape, NaN where the panel has no bar.

    On every day with a bar the taker-buy share of the volume is drawn around one half and clipped to 0.02 to 0.98, so
    that `0 < taker < volume` and every such day is usable for both signals. Timing only: nothing here is a market.

    # CHOICE: the generator is seeded with the pair `[seed, 1]`. C1m's inputs draw from `seed + 1`, which here would be
    # the number of `TIMING_MODULE_SEED`, so the pair keeps every draw of the panel and of the flow array on the one
    # seed 515155, as ruling A120 words it.
    # CHOICE: a real panel has unusable days (a bar whose taker volume fails the day test) and masked months, so it has
    # fewer scores than this array gives. That is expected to make the synthetic sample the larger one: every coin-day
    # with a bar is usable here. It is not proven for the bytes.
    """
    rng = np.random.default_rng([seed, 1])
    share = np.clip(0.5 + 0.1 * rng.standard_normal(panel.open.shape), 0.02, 0.98)
    taker = np.asarray(panel.volume * share, dtype=np.float64)
    taker[~book.has_bar(panel)] = np.nan
    return taker


def timing_market(panel: book.Panel, funding: Mapping[str, pd.DataFrame]) -> tuple[XS2Market, float, float]:
    """The market of a timing panel, and the seconds of its flow array and of its scores.

    The universe is a stand-in with no classes and no reader counters (`score_part`, `book_prepared` and the writers
    read its panel and its funding only). The scores are `feat.scores_from_flow` on the whole panel, as `build_market`
    calls it, with every signal and the declared lookbacks.

    # CHOICE: this is the one place outside `build_market` that constructs an `XS2Market`, because `build_market` needs
    # a declaration and the timing has none. `run_timing` is its only caller, and test 18 (c) of the study test file
    # names both builders and keeps `plan`, `_run`, `load_market` and `run_preflight` at none.
    # CHOICE: `masked_months` is an empty tuple of months for each signal: `scores_from_flow` reads a mapping from a
    # signal to an iterable of months, and an empty iterable masks no day. A synthetic panel has no masked month. The
    # first month of each window is the panel's first month, 2017-01, and no part of the timing reads it.
    """
    started = time.perf_counter()
    taker = timing_flow(panel)
    flow_seconds = time.perf_counter() - started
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
    flow = feat.FlowMarket(universe, taker)
    started = time.perf_counter()
    scores = feat.scores_from_flow(panel, taker, masked_months={s: () for s in decl.SIGNALS}, signals=decl.SIGNALS)
    scores_seconds = time.perf_counter() - started
    market = XS2Market(flow=flow, scores=scores, kept=decl.SIGNALS, windows={s: ("2017-01", ()) for s in decl.SIGNALS})
    return market, flow_seconds, scores_seconds


def grid_groups() -> tuple[GroupKind, ...]:
    """The groups `(weights, H, U)` of the grid, in order: eight, the combination U = 100 with H = 1 being excluded."""
    return tuple(sorted({(c.weights, c.H, c.U) for c in decl.expand_cells()}))


def size_sample_cells() -> tuple[decl.XS2Cell, ...]:
    """The lines that size the artifacts, each at delay 0 followed by its delay-1 partner, in the order that makes any
    prefix cover the most kinds: by lookback (the shortest first), then signal, then group, the groups varying fastest.

    Every group `(weights, H, U)` x both signals x `SIZE_SAMPLE_LOOKBACKS` x `mom` x both delays, 8 x 2 x 2 x 2 = 64
    lines, so the first 16 lines hold every group. Every line is a line of the grid.
    """
    return tuple(
        decl.XS2Cell(signal_name, length, "mom", hold, universe, weights, delay)
        for length in SIZE_SAMPLE_LOOKBACKS
        for signal_name in decl.SIGNALS
        for weights, hold, universe in grid_groups()
        for delay in decl.DELAYS
    )


def timing_sample(n_lines: int) -> tuple[decl.XS2Cell, ...]:
    """The first `n_lines` lines of the sizing sample, delay pairs together. An odd `n_lines` is rounded down to a whole
    pair and more than the sample holds is cut to it.

    Raises ValueError when `n_lines` is below `TIMING_MIN_LINES` (one delay pair).
    """
    if n_lines < TIMING_MIN_LINES:
        raise ValueError(f"--lines must be at least {TIMING_MIN_LINES}: one delay pair")
    return size_sample_cells()[: n_lines - n_lines % 2]


@dataclass(frozen=True)
class GridCounts:
    """What the grid holds, to scale a sample to the whole run.

    - `book_lines`: lines per `(weights, H, U, delay)`.
    - `book_twins`: twin books per `(weights, H, U)` over the delay-0 lines (a delay-1 line has none).
    - `daily_lines`: lines and controls with rows in `daily.parquet` (every trial line, the equal-weight controls and
      the flat baseline).
    """

    book_lines: Mapping[BookKind, int]
    book_twins: Mapping[GroupKind, int]
    daily_lines: int


def grid_counts() -> GridCounts:
    """The `GridCounts` of the declaration (`decl.trial_lines` and `decl.control_ids`)."""
    book_lines: dict[BookKind, int] = {}
    book_twins: dict[GroupKind, int] = {}
    for line in decl.trial_lines():
        key = (line.weights, line.H, line.U, line.delay)
        book_lines[key] = book_lines.get(key, 0) + 1
        group = (line.weights, line.H, line.U)
        book_twins[group] = book_twins.get(group, 0) + len(expected_books(line)) - 1
    return GridCounts(book_lines, book_twins, len(decl.trial_lines()) + len(decl.control_ids()))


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
class FileRates:
    """The rates of the files that depend on the shape of the run and not on a kind of line, measured on the sample:
    `daily.parquet` bytes per line-day (all lines and controls), `features.parquet` bytes per coin-day and the number
    of coins of the timing panel."""

    daily_per_line_day: float
    features_per_coin_day: float
    coins: int


@dataclass(frozen=True)
class Projection:
    """The projected bytes of each of the four files for the whole run on some days, their total, the lines that show
    the arithmetic and the kinds that had no sample (estimated with the largest figure of the same delay: not a
    bound)."""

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
    cells: Sequence[decl.XS2Cell],
    scored: Sequence[CellResult | ControlResult],
    weights_path: Path,
    funding_path: Path,
) -> list[BookSample]:
    """One `BookSample` per line with a figure, from the two files the writer wrote (own book `cell`, twins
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


def _largest(values: Mapping[Any, float], key: Any, fallback: Sequence[float]) -> tuple[float, bool]:
    """`values[key]` when there is one, else the largest of `fallback` (and False for "had a sample")."""
    if key in values:
        return values[key], True
    if not fallback:
        raise ValueError("no sample of the kind and none of the same delay to estimate it from")
    return max(fallback), False


def project_bytes(
    book_sample: Sequence[BookSample],
    counts: GridCounts,
    rates: FileRates,
    *,
    days: int,
) -> Projection:
    """The projected size in bytes of each of the four files of the whole run on `days` days, and the lines that show
    the arithmetic. The sample with the MOST bytes per day of its kind sets the figure, not a mean.

    - `weights.parquet` and `funding.parquet`: for each kind `(weights, H, U, delay)` the largest own-book bytes per
      line-day among the samples of the kind times the lines of the kind in the grid times `days`, plus, for each group,
      the largest twin bytes per twin-book-day among its delay-0 samples times the twin books of the group in the grid
      times `days`.
    - `daily.parquet`: `rates.daily_per_line_day` x `counts.daily_lines` x `days`.
    - `features.parquet`: `rates.features_per_coin_day` x the coins of the timing panel x `days`.

    This is an ESTIMATE and not a bound for the lookbacks 3, 7 and 14 and for `rev`, which the sample does not hold and
    which are assumed not larger than the sampled ones (the fastest turnover is at L = 1, and a `rev` book writes the
    rows of its `mom` book). A kind with no sample is estimated with the largest figure of the same delay (the largest
    of all twin figures for a group) and named in `Projection.missing`. A run with no sample at all, or with no delay-0
    book line, is refused with a ValueError.
    """
    if not book_sample:
        raise ValueError("no book line of the sample has a figure: use more days or more lines")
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
    files[FEATURES_FILE] = rates.features_per_coin_day * rates.coins * days
    text.append(
        f"{FEATURES_FILE}: {rates.features_per_coin_day:.1f} bytes per coin-day x {rates.coins} coins x {days} days "
        f"= {files[FEATURES_FILE] / 1e9:.3f} GB"
    )
    rounded = {name: int(round(value)) for name, value in files.items()}
    return Projection(days, rounded, sum(rounded.values()), tuple(text), tuple(missing))


def projection_is_estimate(missing_kinds: int, n_coins: int) -> bool:
    """Whether the size projection of a timing run is an estimate and not a bound.

    It is one when a kind of line had no sample, or when the panel has fewer coins than the real one (`TIMING_COINS`):
    such a panel holds smaller books (a universe of 100 cannot fill) and fewer feature rows, which the missing-kind
    count does not see.
    """
    return missing_kinds > 0 or n_coins < TIMING_COINS


def run_timing(out: Path, n_lines: int, n_days: int, n_coins: int, workers: int, write: Callable[[str], None]) -> int:
    """Time a sample of lines on a synthetic panel and project the size of the four artifacts. No figure of a cell.

    The folder `out` must be empty or absent. The sample is scored through `score_part` (the function `_run` calls, on
    the market `timing_market` builds, with the two timing seeds and the declared numbers of draws), its artifacts are
    written into `out` by `write_artifacts` and measured, and the four files are deleted before the command returns, a
    SIGTERM included. The prints: the seconds of the flow array and of the scores, the book scoring and its scale to the
    whole run, the artifacts (prepared, written and checked), the funding check scaled to the whole run, the whole run's
    artifact seconds and hours, the peak memory, and the projection of every file on the real span and on 3,000 days.
    The last line is `PROJECTED_TOTAL_BYTES <n>` (the real span).

    Not timed, and so not in any figure: the readers of the `um-1d` and `um-funding` pulls with the classes file
    (`feat.open_market`), the rebuild of the declaration (`code_digest` included), `feat.preflight_xs2` (it cannot run
    on the stand-in universe, which holds no per-coin reader record: it would raise a KeyError in
    `x1_preflight._funding_gaps`), `to_result` and `runner.validate_results`, the report tables, and the runner's own
    steps (the fingerprints of the datasets, the look-ahead check of `causal_cases`, the sha256 of the four artifacts
    and the log).

    Returns 1 when the projection on the real span exceeds `SIZE_LIMIT_BYTES`, else 0.

    # CHOICE: the whole-run book scoring is the seconds a line, with the controls and the prepared panel charged to the
    # lines, times the 320 lines of the whole run. That charges the nine controls and the one prepared panel `320 / n`
    # times, so the figure is above the real one and never below it (ruling A136). The artifact seconds of the whole run
    # are the prepare seconds once (the run prepares the panel once more, whatever the number of lines), the book write
    # seconds scaled by the lines with a figure, the funding check scaled by the lines it rebuilt, and the features
    # write and check, which depend on the panel and not on the lines. The whole-run hours also hold the seconds of the
    # scores of the whole panel, which the run computes once (the second time, inside the preflight counts, is in the
    # not-timed list).
    """
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("--out must be an empty folder or one that does not exist")
    most_days = EXPLORE_END_MS // DAY_MS - TIMING_START_DAY
    if not TIMING_MIN_DAYS <= n_days <= most_days:
        raise ValueError(f"--days must be from {TIMING_MIN_DAYS} to {most_days}: the panel starts on 2017-01-01")
    if n_coins < TIMING_MIN_COINS:
        raise ValueError(f"--coins must be at least {TIMING_MIN_COINS}: the ten signal coins and one other")
    cells = timing_sample(n_lines)
    control_list = list(controls())
    panel, funding = timing_panel(n_coins, n_days)
    market, flow_seconds, scores_seconds = timing_market(panel, funding)

    started = time.perf_counter()
    scored = score_part(
        market,
        cells,
        control_list,
        module_seed=TIMING_MODULE_SEED,
        sign_seed=TIMING_SIGN_SEED,
        workers=workers,
        draws=NULL_RESAMPLES,
        sign_draws=SIGN_DRAWS,
    )
    book_seconds = time.perf_counter() - started

    # `_run` builds the prepared object a second time before `write_artifacts`, after `score_part` has built its own
    # inside the scoring: the run pays both, so the timing counts both.
    started = time.perf_counter()
    prep = book_prepared(market)
    prepare_seconds = time.perf_counter() - started
    out.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    # A SIGTERM while the four files exist must unwind through the `finally` below, as in `run`: the timing run leaves
    # no file behind.
    with _sigterm_raises():
        try:
            report = write_artifacts(prep, market, cells, control_list, scored, out, keep=True)
            artifacts_seconds = time.perf_counter() - started
            book_sample = book_samples(cells, scored, out / WEIGHTS_FILE, out / FUNDING_FILE)
            sizes = {name: (out / name).stat().st_size for name in ARTIFACT_FILES}
            rows = {**report.book.rows, **report.features.rows}
        finally:
            for name in ARTIFACT_FILES:
                (out / name).unlink(missing_ok=True)
                (out / f"{name}{PARTIAL_SUFFIX}").unlink(missing_ok=True)
    own_peak, children_peak = _peak_memory_mb()

    whole_lines = len(decl.trial_lines())
    with_figure = sum(1 for r in scored[: len(cells)] if r.status == STATUS_OK)
    write(
        f"timing panel: {n_coins} coins, {n_days} days (synthetic), {len(cells)} lines ({with_figure} with a figure), "
        f"{len(control_list)} controls, {workers} worker(s)"
    )
    write(
        f"coverage: {len({s.group for s in book_sample})} of {len(grid_groups())} groups (weights, H, U) with a "
        f"figure, {len({c.signal for c in cells})} of {len(decl.SIGNALS)} signals, lookbacks "
        f"{sorted({c.L for c in cells})}, delays {sorted({c.delay for c in cells})}"
    )
    write(f"flow array: {flow_seconds:.1f} s")
    write(f"scores of the whole panel: {scores_seconds:.1f} s (the readers of the pulls are not run)")
    per_line = book_seconds / max(len(cells), 1)
    whole_book_seconds = per_line * whole_lines
    write(
        f"book scoring: {book_seconds:.1f} s for {len(cells)} lines and {len(control_list)} controls on {workers} "
        f"worker(s), {per_line:.2f} s a line with the controls and the prepared panel charged to the lines (the whole "
        f"run of {whole_lines} lines and {len(control_list)} controls at this rate on the same workers: "
        f"{whole_book_seconds / 3600:.2f} hours)"
    )
    write("preflight counts: not timed (the stand-in universe has no per-coin reader records)")
    parts = (report.book, report.features)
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
    whole_artifacts = (
        prepare_seconds
        + report.book.write_seconds / max(with_figure, 1) * whole_lines
        + whole_check
        + report.features.write_seconds
        + report.features.check_seconds
    )
    write(f"artifacts of the whole run at this rate: {whole_artifacts:.0f} s")
    write(
        f"whole run at this rate: {(scores_seconds + whole_book_seconds + whole_artifacts) / 3600:.2f} hours (scores, "
        f"book scoring, prepare, artifacts; not timed: {NOT_TIMED})"
    )
    write(f"peak memory: {own_peak:.0f} MB in this process, {children_peak:.0f} MB in the largest worker process")
    write(f"lines scored: {len(cells)}")

    counts = grid_counts()
    delay_zero = [s for s in book_sample if s.delay == 0]
    write(
        f"book own-book rows: {len(book_sample)} lines with a figure, {sum(s.own_weights for s in book_sample)} bytes "
        f"of weights and {sum(s.own_funding for s in book_sample)} bytes of funding"
    )
    write(
        f"book twin rows: {sum(s.n_twins for s in book_sample)} twin books of {len(delay_zero)} delay-0 lines, "
        f"{sum(s.twin_weights for s in book_sample)} bytes of weights and "
        f"{sum(s.twin_funding for s in book_sample)} bytes of funding"
    )
    rates = FileRates(
        daily_per_line_day=sizes[DAILY_FILE] / max(rows[DAILY_FILE], 1),
        features_per_coin_day=sizes[FEATURES_FILE] / max(rows[FEATURES_FILE], 1),
        coins=n_coins,
    )
    totals: dict[int, Projection] = {}
    for days in PROJECTED_DAYS:
        projection = project_bytes(book_sample, counts, rates, days=days)
        totals[days] = projection
        write(f"artifact size projection on {days} days ({len(decl.expand_cells())} cells with their delay arms):")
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
    write(
        "projection basis: the largest bytes per day of the sampled lines of each kind (lookbacks 1 and 30, mom only); "
        "lookbacks 3, 7, 14 and rev are estimated from them"
    )
    real = totals[REAL_DAYS]
    incomplete = projection_is_estimate(len(real.missing), n_coins)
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
    parser = argparse.ArgumentParser(prog="python -m sandbox.studies.xs2_flow_activity")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--timing", action="store_true")
    parser.add_argument("--config")
    parser.add_argument("--out")
    parser.add_argument("--lines", type=int, default=len(size_sample_cells()))
    parser.add_argument("--days", type=int, default=TIMING_DAYS)
    parser.add_argument("--coins", type=int, default=TIMING_COINS)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """`--preflight --config FILE` and `--timing --out DIR`. Neither runs the registered study or writes a log.

    Exit 2 for a bad argument or config (`--preflight` without `--config`, `--timing` without `--out`, a bad number of
    lines, days or coins, a folder that is not empty), 1 when the config's declaration hash differs from the rebuilt one
    (preflight prints everything first) or when the size projection on the real span exceeds 40 GB.

    # CHOICE: `runner.RunnerError` is caught beside `ValueError` and `OSError`, because `runner.validate_config` raises
    # it for a config of the wrong shape and C1m's `main` catches it too.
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
    from sandbox.studies import xs2_flow_activity

    raise SystemExit(xs2_flow_activity.main())
