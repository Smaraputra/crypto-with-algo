"""Study XS2, the core: flow and activity signals as a cross-sectional book. SANDBOX, exploration, no claim.

This module plugs the XS2 engines into the runner: config, declaration, market, plan, look-ahead cases, run, results,
report sections and a preflight command. It adds no statistic, no book rule and no signal. The score builder is
`sandbox.xs2_features`, the book part is `sandbox.xs2_cells` (X1's book with the XS2 score matrices), the grid and the
declaration are `sandbox.xs2_declaration`. The words of the study brief (`briefs/XS2-flow-activity-draft4.md`) and of
build brief 32e1 govern.

The data are the `um-1d` and `um-funding` pulls, the classes file (`x1-classes`) and the two return-free verdict files
of Stage 0 (`xs2-input-rule`) and of the `clv` price test (`xs2-price-test`). Every reader returns nothing from
2025-01-01 onward: the span from there to the end of history is sealed (owner, 2026-12-02), and no figure of this module
is a sealed read.

This part holds no artifacts and no timing command (build briefs 32e2 and 32e3). The two family-wide views of X1 (the
family-wise share and the label permutation) are not built (ruling A89). The registered run returns the results and the
report sections only.

`sandbox.runner` runs the study. Look at the inputs first, from `scripts/research/py`. `--preflight` prints the counts
of the declaration, of the universe and of the data and the declaration hash that the config must hold, and exits 1 when
the config's hash is another. It computes no position and no return, and prints no price:

    python -m sandbox.studies.xs2_flow_activity --preflight --config CONFIG.json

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
import signal
import sys
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd

from sandbox import EXPLORE_END, book, costs, runner, x1_cells, xs2_cells
from sandbox import xs2_declaration as decl
from sandbox import xs2_features as feat
from sandbox.calibrate_x1 import code_digest
from sandbox.causality import CausalCase
from sandbox.runlog import MARK
from sandbox.runner import Context, Planned, Result, Segment, StudyOutput, Year
from sandbox.x1_cells import MAX_WORKERS, STATUS_OK, CellResult, ControlResult
from sandbox.x1_universe import iso_day, load_classes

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

__all__ = [
    "BARS_ID",
    "CLASSES_ID",
    "CONFIG_KEYS",
    "DATASET_KINDS",
    "FUNDING_ID",
    "INPUT_OF_SIGNAL",
    "INPUT_RULE_ID",
    "PRICE_TEST_ID",
    "STUDY_ID",
    "ConfigError",
    "Settings",
    "Terminated",
    "XS2Market",
    "book_prepared",
    "build_market",
    "build_parser",
    "causal_cases",
    "controls",
    "cost_text",
    "lines",
    "load_flow",
    "load_market",
    "main",
    "parse_config",
    "plan",
    "rebuild_declaration",
    "run",
    "run_preflight",
    "score_part",
    "to_result",
    "worker_count",
]


class ConfigError(ValueError):
    """The config or the declaration it names is refused."""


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
    """Score every line, map the results and build the report sections.

    All of the work (reading, scoring, mapping, validation of the results against the plan) happens in the order of the
    brief. The artifacts of build brief 32e2 are written after it as the last step that can fail.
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
    # CHOICE: part 32e2 writes the artifacts HERE, as the last step that can fail, and appends its section. Nothing is
    # written in this part, so `artifacts` is empty.
    return StudyOutput(results=results, sections=sections, artifacts=[], header=_header(declaration, digest))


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


# 10. Command line


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.studies.xs2_flow_activity")
    parser.add_argument("--preflight", action="store_true", required=True)
    parser.add_argument("--config", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """`--preflight --config FILE`. It runs neither the registered study nor writes a log.

    Exit 2 for a bad argument or config, 1 when the config's declaration hash differs from the rebuilt one (preflight
    prints everything first).

    # CHOICE: `runner.RunnerError` is caught beside `ValueError` and `OSError`, because `runner.validate_config` raises
    # it for a config of the wrong shape and C1m's `main` catches it too.
    """
    args = build_parser().parse_args(argv)
    try:
        return run_preflight(args.config, print)
    except (OSError, ValueError, runner.RunnerError) as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # `-m` runs this file as `__main__`: call the imported module so that one set of classes is in use.
    from sandbox.studies import xs2_flow_activity

    raise SystemExit(xs2_flow_activity.main())
