"""Study AS1, the core: activity states as a cross-sectional book. SANDBOX, exploration, no claim.

This module plugs the AS1 engines into the runner: config, declaration, market, plan, look-ahead cases, run, results and
report sections. It adds no statistic, no book rule, no signal and no seed. The score builder is `sandbox.as1_features`,
the book part is `sandbox.as1_cells` (X1's book with the AS1 score matrices), the grid and the declaration are
`sandbox.as1_declaration`. The words of the study brief (`briefs/AS1-activity-states-draft7.md`) and of build brief 62f1
govern.

The data are the `um-1d` and `um-funding` pulls, the classes file (`x1-classes`), the return-free verdict file of
Stage 0 (`as1-input-rule`), the declaration file that the lead wrote and signed (`as1-declaration`) and the preflight
file (`as1-preflight`). Every reader returns nothing from 2025-01-01 onward: the span from there to the end of history
is sealed (owner, 2026-12-02), and no figure of this module is a sealed read. The study reads the preflight file and
imports no code of the preflight.

A run scores every line and returns the results and the report sections. It writes the four artifacts last, through
`sandbox.as1_artifacts` (build part 62f2). The timing command with the size projection is build part 62f3. The two
family-wide views of X1 (the family-wise share and the label permutation) are not built (ruling A89 of XS2). One gap is
stated here for the scan and calibration parts: no look-ahead case passes a score of `scores_from_activity` through
`AS1Prepared` and the book engine of `as1_cells`.

The environment variable AS1_WORKERS (default 1, at most 6) sets the number of worker processes of the book part. The
config has no key for it, and it changes no result. The registered study itself is only run by the runner
(`sandbox.runner`).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import signal
import threading
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd

from sandbox import EXPLORE_END_MS, as1_artifacts, as1_cells, book, costs, runner, x1_cells
from sandbox import as1_declaration as decl
from sandbox import as1_features as feat
from sandbox.calibrate_x1 import code_digest
from sandbox.causality import CausalCase
from sandbox.runlog import MARK
from sandbox.runner import Context, Planned, Result, Segment, StudyOutput, Year
from sandbox.x1_cells import MAX_WORKERS, STATUS_OK, CellResult, ControlResult
from sandbox.x1_universe import iso_day, load_classes

STUDY_ID = decl.STUDY_ID
CONFIG_KEYS = ("include_holdout_a", "include_lockbox", "seed", "sign_seed", "datasets", "declarationHash")
CLASSES_ID = "x1-classes"
INPUT_RULE_ID = "as1-input-rule"
DECLARATION_ID = "as1-declaration"
PREFLIGHT_ID = "as1-preflight"
BARS_ID = "um-1d"
FUNDING_ID = "um-funding"
# The three verdict, declaration and preflight files and the classes file are datasets of kind file, the two pulls of
# kind sums.
DATASET_KINDS = {
    CLASSES_ID: "file",
    INPUT_RULE_ID: "file",
    DECLARATION_ID: "file",
    PREFLIGHT_ID: "file",
    BARS_ID: "sums",
    FUNDING_ID: "sums",
}
NULL_NAME = "studentized-block-bootstrap"
SEGMENT_LABEL = "book"
NO_UNIVERSE = "none"
WORKERS_ENV = "AS1_WORKERS"
TERMINATE_CODE = 128 + int(signal.SIGTERM)
DAY_MS = book.DAY_MS
# CHOICE: as XS2's, the nulls are called with the declaration's constants through these module names, so that a test
# can lower them (the runner needs at least `runner.MIN_NULL_DRAWS` draws). The registered run reads the declared
# values.
NULL_RESAMPLES = decl.NULL_RESAMPLES
SIGN_DRAWS = decl.SIGN_DRAWS
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_WORKERS_RE = re.compile(r"[1-9][0-9]*")
_EQW_RE = re.compile(r"as1-eqw-H([1-9][0-9]*)-U([1-9][0-9]*)")

# The runner's input label of a signal. The runner takes `input` from a closed list (`runner.INPUTS`). Every AS1
# input is a column of the daily kline row, so the three signals and the controls carry the price label. A mapping, so
# that a later ruling on the label is a one-line change.
INPUT_OF_SIGNAL: Mapping[str, str] = MappingProxyType(
    {"avol": "price-ohlcv", "ats": "price-ohlcv", "vret": "price-ohlcv"}
)
CONTROL_INPUT = "price-ohlcv"
HEADER_LINES = (
    f"{MARK}.",
    "History ends 2025-01-01 (exploration end, exclusive). No figure here is a sealed read.",
)
# The look-ahead case of the scores: a frame of 4 coins and 160 days of daily bars in closed form, with no draw.
CAUSAL_DAYS = 160
CAUSAL_COINS = 4
CAUSAL_START_DAY = 18_993  # 2022-01-01 as a day number since 1970-01-01, not a seed

# The keys that the preflight file must hold, checked by `read_preflight`.
_PREFLIGHT_BASE_KEYS = ("summary", "fundingGaps", "missingBars", "reader")
_PREFLIGHT_NESTED = {"fundingGaps": ("totals", "coinsWithGaps", "noFundingFile"), "missingBars": ("total", "perCoin")}
_PREFLIGHT_AS1_KEYS = (
    "keptSignals",
    "windows",
    "usable",
    "defects",
    "blockedWindows",
    "availability",
    "availabilityNote",
)

__all__ = [
    "BARS_ID",
    "CLASSES_ID",
    "CONFIG_KEYS",
    "CONTROL_INPUT",
    "DATASET_KINDS",
    "DECLARATION_ID",
    "FUNDING_ID",
    "INPUT_OF_SIGNAL",
    "INPUT_RULE_ID",
    "PREFLIGHT_ID",
    "STUDY_ID",
    "AS1Market",
    "ConfigError",
    "Settings",
    "StartsReport",
    "Terminated",
    "book_prepared",
    "build_market",
    "causal_cases",
    "check_charged",
    "check_preflight",
    "check_starts",
    "controls",
    "cost_text",
    "lines",
    "load_activity",
    "load_market",
    "parse_config",
    "plan",
    "read_preflight",
    "rebuild_declaration",
    "run",
    "score_part",
    "to_result",
    "worker_count",
]


class ConfigError(ValueError):
    """The config or the declaration it names is refused."""


# 1. Config


@dataclass(frozen=True)
class Settings:
    """The validated config. The number of workers is not a key: it comes from `AS1_WORKERS` only."""

    module_seed: int
    sign_seed: int
    declaration_hash: str


def _plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


# CHOICE: copy of XS2's `parse_config` (`xs2_flow_activity.py`) with the datasets of AS1 and the messages of the build
# brief. The seed values are read from the declaration module at the time of the call, here and nowhere else.
def parse_config(config: object) -> Settings:
    """Validate every key of this study's config and return it. Unknown or missing keys are refused, nothing is coerced.

    `seed` is the module seed and `sign_seed` the sign-draw seed: both must equal the declared constants, read from the
    declaration module at the time of the call, so no config can change the grid or a null. `include_holdout_a` and
    `include_lockbox` must be true: the study reads the whole history before 2025-01-01. `datasets` holds exactly the
    classes file, the verdict file, the declaration file and the preflight file (kind file) and the two pulls (kind
    sums), each once. A key that is not listed here, `workers` included, is refused.
    """
    if not isinstance(config, dict):
        raise ConfigError(f"config must be a dict, got {type(config).__name__}")
    missing = [key for key in CONFIG_KEYS if key not in config]
    unknown = sorted(set(config) - set(CONFIG_KEYS))
    if missing or unknown:
        raise ConfigError(f"config keys: missing {missing}, unknown {unknown}")
    for flag in ("include_holdout_a", "include_lockbox"):
        if config[flag] is not True:
            raise ConfigError(f"config[{flag!r}] must be true: AS1 reads the whole history before 2025-01-01")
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


# CHOICE: copy of X1's `x1_cells.worker_count` with the name of this study's variable (the original reads `X1_WORKERS`
# at a fixed name). A test ties the two.
def worker_count() -> int:
    """The number of worker processes: the environment variable `AS1_WORKERS` (a positive integer without a sign or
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


def lines(kept: Sequence[str]) -> tuple[decl.AS1Cell, ...]:
    """The charged trial lines of the kept signals in declaration order. A function so that a test can shorten the
    run."""
    return decl.trial_lines(kept)


def controls() -> tuple[str, ...]:
    """The control lines. A function so that a test can shorten the run."""
    return decl.control_ids()


# CHOICE: copy of XS2's `_line_ids` (itself C1m's): the AS1 line id of each line, then the control ids.
def _line_ids(line_list: Sequence[decl.AS1Cell], control_list: Sequence[str]) -> list[str]:
    return [decl.line_id(line) for line in line_list] + list(control_list)


# 2. Declaration


def _sha_of(datasets: Sequence[Mapping[str, str]], name: str) -> str:
    """The runner's fingerprint of one dataset of the run."""
    for entry in datasets:
        if entry["id"] == name:
            return str(entry["sha256"])
    raise ConfigError(f"no fingerprint for the datasets {[name]}")


def rebuild_declaration(
    paths: Mapping[str, Path], datasets: Sequence[Mapping[str, str]]
) -> tuple[decl.Declaration, str]:
    """The declaration for the files and the fingerprints of this run, and its hash.

    `datasets` is the runner's `[{id, sha256}]`. The classes file is hashed again and must equal its fingerprint, and so
    must the input rule file (which `decl.load_input_rule` also holds to the declared pins: no run can use other pins,
    so none is passed here). The `code_digest` field is `calibrate_x1.code_digest()` (every `*.py` of `sandbox/` except
    the tests, and `r4`), so the digest covers this module. The rebuilt hash must also equal the fingerprint of the
    declaration file: the file that the lead signed is then proven to be the declaration this run uses.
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
    declaration = decl.build_declaration(
        classes, rule, {name: sha[name] for name in decl.FINGERPRINT_NAMES}, code_digest()
    )
    digest = decl.declaration_hash(declaration)
    if sha[DECLARATION_ID] != digest:
        raise ConfigError(
            f"the declaration file ({sha[DECLARATION_ID]}) is not the declaration rebuilt here ({digest})"
        )
    return declaration, digest


# 3. Market


@dataclass(frozen=True, eq=False)
class AS1Market:
    """Everything the run reads, loaded once.

    - `activity`: the X1 universe object (panel, funding frames, reader counters) and the daily trade count.
    - `scores`: the score matrices of the kept signals at the declared lookbacks, with the declared months masked.
    - `kept`: the kept signals of the declaration.
    - `windows`: per kept signal its first month and masked months (`decl.effective_windows`).
    """

    activity: feat.ActivityMarket
    scores: feat.ActivityScores
    kept: tuple[str, ...]
    windows: Mapping[str, tuple[str, tuple[str, ...]]]

    @property
    def universe(self) -> Any:
        return self.activity.universe

    @property
    def panel(self) -> book.Panel:
        return self.activity.panel

    @property
    def trades(self) -> np.ndarray:
        return self.activity.trades


_MARKET: dict[str, AS1Market] = {}


def build_market(activity: feat.ActivityMarket, declaration: decl.Declaration) -> AS1Market:
    """The scores of the kept signals for a loaded market, with the declaration's masked months.

    The lookbacks are the default of the declaration (`decl.LOOKBACKS_BY_SIGNAL`). A panel with a day in the sealed span
    is refused here, a second refusal independent of the readers and of `as1_cells.prepare_as1`: the test is strictly
    above, so a last day of 2024-12-31 (which ends exactly at the end of exploration) is valid.
    """
    panel = activity.panel
    if int(panel.days[-1]) + DAY_MS > EXPLORE_END_MS:
        raise ValueError("the panel holds a day in the sealed span")
    kept = declaration.kept
    windows = decl.effective_windows(declaration.input_rule)
    scores = feat.scores_from_activity(
        panel, activity.trades, masked_months={name: windows[name][1] for name in kept}, signals=kept
    )
    return AS1Market(activity=activity, scores=scores, kept=kept, windows=windows)


def load_activity(paths: Mapping[str, Path]) -> feat.ActivityMarket:
    """The two pulls under the classes file. Reads files. It takes no declaration. The loader's refusals propagate."""
    return feat.open_market(paths[BARS_ID], paths[FUNDING_ID], load_classes(paths[CLASSES_ID]))


def load_market(paths: Mapping[str, Path], declaration: decl.Declaration) -> AS1Market:
    """The market of this run: the pulls, then the scores of the declaration."""
    return build_market(load_activity(paths), declaration)


def book_prepared(market: AS1Market) -> as1_cells.AS1Prepared:
    """The book part's `AS1Prepared`: X1's prepared panel and the market's scores.

    `scores_panel` is `market.panel`, the panel the scores were built on, so the panel comparison of `prepare_as1`
    cannot fail through this function. Its shape and sealed-span checks can.
    """
    return as1_cells.prepare_as1(market.panel, market.universe.funding, market.scores, scores_panel=market.panel)


def _market_key(context: Context) -> str:
    return f"{context.config_hash}:{context.commit}"


# 3b. The preflight file


def read_preflight(path: str | Path, expected_sha256: str) -> dict[str, Any]:
    """The preflight file of 62e2, read once. Its bytes must hash to `expected_sha256` (the runner's fingerprint).

    The structure is checked here and the tie to the declaration and to the market in `check_preflight`. A refusal says
    what is missing and never prints a value of the file.
    """
    data = Path(path).read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        raise ConfigError("the preflight file changed after the runner fingerprinted it")
    try:
        facts = json.loads(data.decode("utf-8"))
    except ValueError as exc:
        raise ConfigError("the preflight file: not valid JSON") from exc
    if not isinstance(facts, dict) or "base" not in facts or "as1" not in facts:
        raise ConfigError("the preflight file: the keys base and as1 are missing")
    base, as1 = facts["base"], facts["as1"]
    if not isinstance(base, dict) or not isinstance(as1, dict):
        raise ConfigError("the preflight file: base and as1 must be objects")
    absent = [f"base.{key}" for key in _PREFLIGHT_BASE_KEYS if key not in base]
    absent += [f"as1.{key}" for key in _PREFLIGHT_AS1_KEYS if key not in as1]
    for name, keys in _PREFLIGHT_NESTED.items():
        if name in base and not isinstance(base[name], dict):
            absent.append(f"base.{name} (not an object)")
        elif name in base:
            absent += [f"base.{name}.{key}" for key in keys if key not in base[name]]
    if absent:
        raise ConfigError(f"the preflight file: missing {absent}")
    return facts


def _expected_groups() -> dict[str, tuple[str, ...]]:
    """The groups `H<H>-d<delay>` of the candidate entries and, for each, its universes (the excluded pair has none)."""
    return {
        f"H{H}-d{delay}": tuple(
            str(U) for U in decl.UNIVERSES if not (U == decl.EXCLUDED_UNIVERSE and H == decl.EXCLUDED_HOLD)
        )
        for H in decl.HOLDS
        for delay in decl.DELAYS
    }


def _candidate_error(name: str, length: int, group: str, universe: str) -> ConfigError:
    return ConfigError(
        f"the preflight file: candidate entry {name} L{length} {group} U{universe} "
        "is missing or names no day of the panel"
    )


def check_preflight(facts: Mapping[str, Any], declaration: decl.Declaration, market: AS1Market) -> None:
    """The structure of the preflight file and its tie to the declaration and the market. No figure of a cell.

    Refused: kept signals or windows that differ from the declaration, a candidate entry that is missing, extra or names
    a day that the panel does not hold, a summary that differs from the universe of this run, and a file from which the
    report section of the study cannot be built. Its last statement builds that section, so that a malformed file is
    refused here, before any artifact is written.
    """
    as1 = facts["as1"]
    if as1["keptSignals"] != list(declaration.kept):
        raise ConfigError("the preflight file: kept signals differ from the declaration")
    wanted_windows = {
        name: {"firstMonth": first, "maskedMonths": list(masked)} for name, (first, masked) in market.windows.items()
    }
    if as1["windows"] != wanted_windows:
        raise ConfigError("the preflight file: windows differ from the declaration")
    day_names = {iso_day(int(day)) for day in market.panel.days}
    expected = _expected_groups()
    for name in declaration.kept:
        for length in decl.LOOKBACKS_BY_SIGNAL[name]:
            try:
                groups = as1["availability"][name][str(length)]["firstDayWith10Candidates"]
            except (KeyError, TypeError) as exc:
                raise _candidate_error(name, length, "any", "any") from exc
            seen = groups if isinstance(groups, dict) else {}
            for group in sorted(set(seen) | set(expected)):
                if group not in expected:
                    raise _candidate_error(name, length, group, "any")
                entry = seen[group] if isinstance(seen.get(group), dict) else {}
                different = sorted(set(entry) ^ set(expected[group]))
                if different:
                    raise _candidate_error(name, length, group, different[0])
                for universe in expected[group]:
                    value = entry[universe]
                    if value is not None and not (isinstance(value, str) and value in day_names):
                        raise _candidate_error(name, length, group, universe)
    if facts["base"]["summary"] != json.loads(json.dumps(market.universe.summary())):
        raise ConfigError("the preflight file: the universe summary differs from the market of this run")
    # Ruling 13.3 of build brief 62f2: the report section is built from the same facts after the artifacts are written,
    # so a file it cannot be built from is refused here. The five classes are those a malformed file can raise, and a
    # Terminated or a KeyboardInterrupt is not among them.
    try:
        _preflight_section(facts)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise ConfigError("the preflight file: the report section cannot be built from it") from exc


# 4. Plan, look-ahead cases


def _book_universe(U: int) -> str:
    return f"top-{U}-by-quote-volume"


def _control_universe(control_id: str) -> str:
    match = _EQW_RE.fullmatch(control_id)
    if match is not None:
        return _book_universe(int(match.group(2)))
    # CHOICE: as XS2's `_control_universe`, the flat baseline holds no coin ("none").
    if control_id == decl.BASELINE_FLAT_ID:
        return NO_UNIVERSE
    raise ValueError(f"a control that is neither an equal-weight id nor the flat baseline: {control_id!r}")


def check_charged(planned: Sequence[Planned], declaration: decl.Declaration) -> None:
    """The tie of the run-log entry to the declaration: the plan charges what the declaration charges, and the
    declaration charges what the scan's registry plans."""
    total = sum(p.configurations for p in planned)
    charged = declaration.counts["charged"]
    if total != charged:
        raise ConfigError(f"the plan charges {total} configurations, the declaration charges {charged}")
    if charged != decl.PLANNED_CHARGED:
        raise ConfigError(f"the declaration charges {charged}, the registry plans {decl.PLANNED_CHARGED}")


def plan(context: Context) -> list[Planned]:
    """The trial lines (416 with all three signals kept), then the controls (9), each of configurations 1.

    Refused: a config that `parse_config` refuses, a bad `AS1_WORKERS`, a declaration that is not the one the files, the
    fingerprints and the code of `sandbox/` rebuild (the config's hash and the declaration file's), a preflight file
    that is malformed or does not tie to the declaration, and a plan that does not charge what the declaration
    charges. The preflight file is
    read before the pulls. The market is read here (and cached for `run`), so the span of every record is the panel's
    first day to the end of its last day, which cannot pass the end of exploration.
    """
    settings = parse_config(context.config)
    worker_count()  # a bad AS1_WORKERS is refused before the runner charges the run
    declaration, rebuilt = rebuild_declaration(context.paths, context.datasets)
    if rebuilt != settings.declaration_hash:
        raise ConfigError(
            f"the declaration hash of the config ({settings.declaration_hash}) differs from the rebuilt one ({rebuilt})"
        )
    # The runner has just reset its count of refused rows, so this run has to read the files itself.
    _MARKET.clear()
    facts = read_preflight(context.paths[PREFLIGHT_ID], _sha_of(context.datasets, PREFLIGHT_ID))
    market = load_market(context.paths, declaration)
    check_preflight(facts, declaration, market)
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
    check_charged(planned, declaration)
    return planned


def _causal_frame() -> pd.DataFrame:
    """A wide frame of daily bars for the look-ahead check, one row per day, in closed form (no generator, no seed).

    Column `dayTime` (ms, never altered by the check) and, per coin i, `open_i`, `high_i`, `low_i`, `close_i`,
    `volume_i`, `quote_volume_i` and `trades_i`, with `low <= min(open, close)`, `max(open, close) <= high`, a positive
    volume and a whole positive trade count on every row as built. The frame has 160 rows so that the scores at L = 30
    (first finite row 89) have finite rows in the prefixes of the cuts at 0.75 and 0.9.
    """
    t = np.arange(CAUSAL_DAYS, dtype=np.float64)
    columns: dict[str, np.ndarray] = {"dayTime": (CAUSAL_START_DAY + np.arange(CAUSAL_DAYS, dtype=np.int64)) * DAY_MS}
    for i in range(CAUSAL_COINS):
        close = 100 + 10 * i + 5 * np.sin(0.3 * (i + 1) * (t + 1)) + 0.05 * t
        opens = np.concatenate(([100.0 + 10 * i], close[:-1]))
        high = np.maximum(opens, close) * 1.01
        low = np.minimum(opens, close) * 0.99
        volume = 1000 + 100 * i + 50 * np.cos(0.7 * t + i)
        columns[f"open_{i}"] = opens
        columns[f"high_{i}"] = high
        columns[f"low_{i}"] = low
        columns[f"close_{i}"] = close
        columns[f"volume_{i}"] = volume
        columns[f"quote_volume_{i}"] = volume * close
        columns[f"trades_{i}"] = np.floor(500 + 20 * i + 30 * np.sin(0.5 * t + 2 * i)) + 1.0
    return pd.DataFrame(columns)


def _score_columns(frame: pd.DataFrame) -> pd.DataFrame:
    """The scores of `feat.scores_from_activity` on the frame's bars, one column per coin, signal and lookback.

    The check alters later rows by scaling and shifting them, which can give a non-positive price, a negative volume or
    a trade count that is not positive: the score code reads each as an unusable day and does not raise.
    """
    n = CAUSAL_COINS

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
        quote_volume=stack("quote_volume"),
    )
    trades = stack("trades")
    # As `feat.market_from_frames` does: a day without a bar has no trade count either.
    trades[~book.has_bar(panel)] = np.nan
    with np.errstate(all="ignore"):
        scores = feat.scores_from_activity(panel, trades)
    out: dict[str, np.ndarray] = {}
    for (name, length), matrix in sorted(scores.matrices.items()):
        for i in range(n):
            out[f"{name}_L{length}_{i}"] = matrix[:, i]
    return pd.DataFrame(out, index=frame.index)


# CHOICE: the book cases are X1's, as in XS2 and C1m, and the first case is the AS1 scores case. The limits are in the
# docstring of `causal_cases`.
def causal_cases(context: Context | None = None) -> list[CausalCase]:
    """The look-ahead cases of the registered run: nine in all.

    - `as1-causal-scores`: `feat.scores_from_activity` on a wide frame, a score at row t must not change when later rows
      are removed or altered.
    - the eight cases of `x1_cells.causal_cases()`: the book engine that `as1_cells` calls (ranks, targets, series).

    Four limits. A look-ahead that only real bars trigger is not exercised, because the check alters later rows into
    values that the code reads as missing. A dependence that lies inside one row is not seen: the score of day d is read
    from the bars up to day d, so a position over day d that used the score of day d is one row of one day and no cut
    separates it from the row it feeds. The month masks are calendar labels of the day and are not exercised by this
    case (it passes none). And no case passes a score of `scores_from_activity` through `AS1Prepared` and
    `as1_cells.score_book_cell`, so a look-ahead between the score matrices and the book is not exercised here (the
    book engine is X1's, tied cell by cell in `test_sandbox_as1_cells.py`).

    Three statements are carried. `x1-causal-res-mom` scores a real `res` through `book.signal` on X1's engine and is
    not a carrier use: `res` is in `x1_cells.SCORED_SIGNALS`, so X1's engine can compute it. `x1_cells.causal_cases()`
    is never run under the patches of tests 36 and 37 of the cells test file: seven of the eight X1 cases compute an X1
    score and raise under either patch, all but `x1-causal-ew-h7`, which runs through `_control_book` and computes no
    score. Any case that a later part adds which passes an AS1 line through `as1_cells` runs under both patches
    (`book.signal` and `x1_cells.Prepared.score` patched to raise), and this part builds no such case.

    `x1_cells.causal_cases()` draws X1's look-ahead check seed inside `x1_cells.causal_frame()`, and this module adds no
    draw of its own. The runner's own check draws its tail alteration from the config's `seed`.
    """
    return [CausalCase("as1-causal-scores", _score_columns, _causal_frame()), *x1_cells.causal_cases()]


# 5. Results


# CHOICE: copy of XS2's `cost_text` with the AS1 declaration (`decl.FEE`, `decl.TAIL_BPS`, `decl.VIEW_TAIL_BPS`).
def cost_text() -> str:
    """The cost model of every line, as the runner records it."""
    tiers = ", ".join(f"{bps:g} bps up to rank {upper}" for upper, bps in costs.SLIPPAGE_TIERS)
    return (
        f"taker fee {decl.FEE * 1e4:g} bps a side plus slippage by volume rank ({tiers}, {decl.TAIL_BPS:g} bps beyond "
        f"rank {costs.SLIPPAGE_TIERS[-1][0]} or unranked; the ten signal coins pay the larger of that tier and their "
        "own figure), funding from every settlement of the pull; book views at tails of "
        f"{decl.VIEW_TAIL_BPS[1]:g} and {decl.VIEW_TAIL_BPS[0]:g} bps"
    )


# CHOICE: copy of XS2's `_finite_or_none`.
def _finite_or_none(value: float | None) -> float | None:
    return None if value is None or not math.isfinite(value) else float(value)


# CHOICE: copy of XS2's `_years`.
def _years(figures: Sequence[Any]) -> tuple[Year, ...]:
    return tuple(Year(year=y.year, n=y.n, gross=y.gross, net=y.net) for y in figures)


# CHOICE: copy of XS2's `to_result` (itself C1m's `_book_to_result`, which is X1's `to_result` with the cost text of
# this study). A test ties it to X1's in every field of `Result` except `cost`, and to XS2's in every field.
def to_result(record_id: str, scored: CellResult | ControlResult) -> Result:
    """The runner's `Result` of one scored line: one segment `book`.

    A trial has the observed tested t, its bootstrap draws (finite, so that the runner's p equals the engine's) and the
    extras `pSign`, `tail25Net`, `tail10Net` and `exits` (the number of missing-bar exits on the series' days). A
    control has its raw sums and years and no null. A line with no figure has a segment with no years and every
    figure None.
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
    market: AS1Market,
    line_list: Sequence[decl.AS1Cell],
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
    return as1_cells.score_all(
        book_prepared(market),
        line_list,
        control_list,
        module_seed=module_seed,
        sign_seed=sign_seed,
        workers=workers,
        draws=draws,
        sign_draws=sign_draws,
    )


# 6b. The starts and the preflight


@dataclass(frozen=True)
class StartsReport:
    """What `check_starts` counted: delay-0 lines with a figure that it checked, lines with no figure, delay-1 lines
    with a figure (not checked), and the smallest and largest gap in days between the first row the preflight allows
    and the start of the line (None when no line was checked)."""

    checked: int
    no_figure: int
    delay_one: int
    min_gap: int | None
    max_gap: int | None


def check_starts(
    facts: Mapping[str, Any],
    line_list: Sequence[decl.AS1Cell],
    results: Sequence[CellResult],
    panel: book.Panel,
) -> StartsReport:
    """The consistency of the engine and the preflight: a delay-0 line with a figure starts on the row after its first
    day with 10 candidates, or later.

    `results` are the `CellResult` of `line_list` in the same order. A delay-1 line is scored from the start of its
    delay-0 partner when that partner has a figure, so its start is not the earliest day its own candidates allow and no
    claim is made about it. A line with no figure that has a day in the preflight is not an error: the preflight counts
    candidates and the engine needs 30 tested days on top. The gap is reported and never judged.
    """
    index_of = {iso_day(int(day)): i for i, day in enumerate(panel.days)}
    checked = no_figure = delay_one = 0
    min_gap: int | None = None
    max_gap: int | None = None
    for line, result in zip(line_list, results, strict=True):
        if result.status != STATUS_OK:
            no_figure += 1
            continue
        if line.delay == 1:
            delay_one += 1
            continue
        groups = facts["as1"]["availability"][line.signal][str(line.L)]["firstDayWith10Candidates"]
        entry = groups[f"H{line.H}-d0"][str(line.U)]
        if entry is None:
            raise ConfigError(
                f"{decl.line_id(line)} has a figure but the preflight names no day with 10 candidates for it"
            )
        earliest = index_of[entry] + 1
        if result.start is None or result.start < earliest:
            raise ConfigError(
                f"{decl.line_id(line)} starts at row {result.start}, before the first day the preflight allows "
                f"(row {earliest})"
            )
        gap = result.start - earliest
        min_gap = gap if min_gap is None else min(min_gap, gap)
        max_gap = gap if max_gap is None else max(max_gap, gap)
        checked += 1
    return StartsReport(checked=checked, no_figure=no_figure, delay_one=delay_one, min_gap=min_gap, max_gap=max_gap)


# 7. Report sections


# CHOICE: copy of XS2's `_fmt` (itself C1m's).
def _fmt(value: float | int | None) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, (int, np.integer)):
        return str(int(value))
    return f"{float(value):.6g}"


# CHOICE: copy of XS2's `_md_table` (itself C1m's).
def _md_table(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
    for row in rows:
        out.append("| " + " | ".join(r if isinstance(r, str) else _fmt(r) for r in row) + " |")  # type: ignore[arg-type]
    return "\n".join(out)


def _declaration_section(declaration: decl.Declaration, digest: str) -> str:
    counts = declaration.counts
    windows = decl.effective_windows(declaration.input_rule)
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
            ("classes file sha256", declaration.classes_sha256),
            ("exchangeInfo sha256", declaration.exchange_info_sha256),
            ("constants source sha256", declaration.constants_source_sha256),
            *((f"fingerprint {name}", sha) for name, sha in sorted(declaration.fingerprints.items())),
            ("code digest", declaration.code_digest),
        ]
    )
    return "## Declaration\n\n" + _md_table(("field", "value"), rows)


def _preflight_section(facts: Mapping[str, Any]) -> str:
    """Counts and day names only: what the data can support before anything is scored, from the preflight file.

    No symbol name is printed: the per-coin counts of the file stay in the file, and only their numbers of coins are
    shown. No price, rate or volume is printed.
    """
    base, as1 = facts["base"], facts["as1"]
    kept = list(as1["keptSignals"])
    availability = as1["availability"]
    gaps = base["fundingGaps"]
    missing = base["missingBars"]
    summary = list(base["summary"].items())
    usable = [
        [name, block["barDays"], block["defectDays"], block["maskedDays"], block["usableDays"]]
        for name, block in as1["usable"].items()
    ]
    defects = [[name, kind, count] for name, block in as1["defects"].items() for kind, count in block.items()]
    blocked = [
        [name, f"L{length}", count] for name, block in as1["blockedWindows"].items() for length, count in block.items()
    ]
    pairs = [(name, length) for name in kept for length in decl.LOOKBACKS_BY_SIGNAL[name]]
    fresh_rows = [
        [
            name,
            f"L{length}",
            *(availability[name][str(length)]["firstDayWith10Fresh"][str(U)] or "n/a" for U in decl.UNIVERSES),
        ]
        for name, length in pairs
    ]
    candidate_rows: list[list[object]] = []
    for name, length in pairs:
        groups = availability[name][str(length)]["firstDayWith10Candidates"]
        for H in decl.HOLDS:
            for delay in decl.DELAYS:
                entry = groups[f"H{H}-d{delay}"]
                cells = [
                    "n/a" if U == decl.EXCLUDED_UNIVERSE and H == decl.EXCLUDED_HOLD else entry[str(U)] or "n/a"
                    for U in decl.UNIVERSES
                ]
                candidate_rows.append([name, f"L{length}", f"H{H}", f"d{delay}", *cells])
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
            "First day on which a universe holds 10 coins with a fresh score:",
            _md_table(("signal", "lookback", *(f"U = {U}" for U in decl.UNIVERSES)), fresh_rows),
            "First decision day on which a universe holds 10 candidates (a fresh score on the day and on the stale "
            "lags of the line), per hold and delay:",
            _md_table(("signal", "lookback", "hold", "delay", *(f"U = {U}" for U in decl.UNIVERSES)), candidate_rows),
            "Funding gaps, missing bars and the reader's counts:",
            _md_table(("field", "value"), [*gap_rows, *reader_rows]),
            str(as1["availabilityNote"]),
        ]
    )


def _starts_section(report: StartsReport) -> str:
    rows = [
        ("delay-0 lines checked", report.checked),
        ("lines with no figure", report.no_figure),
        ("delay-1 lines with a figure (not checked)", report.delay_one),
        ("smallest gap in days", report.min_gap),
        ("largest gap in days", report.max_gap),
    ]
    return (
        "## Starts and the preflight\n\nA delay-0 line with a figure starts on the row after its first day with 10 "
        "candidates or later. The gap is the number of days between that row and the start of the line.\n\n"
        + _md_table(("field", "value"), rows)
    )


# CHOICE: copy of XS2's `_cell_table` (itself C1m's `_book_cell_table`) with a second column, `start day`: nineteen
# columns, one row per trial line.
def _cell_table(results: Sequence[CellResult], panel: book.Panel) -> str:
    rows: list[list[object]] = []
    for r in results:
        if r.status != STATUS_OK or r.start is None:
            rows.append([r.cell_id, "no figure", *([None] * 17)])
            continue
        twin = "n/a" if not r.twin_raw_t else " / ".join(_fmt(v) for v in r.twin_raw_t)
        rows.append(
            [
                r.cell_id,
                iso_day(int(panel.days[r.start])),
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
        "start day",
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
        "`start day` is the first day of the line's series. `exits` is the number of missing-bar exits on the days of "
        "the series.\n\n" + _md_table(headers, rows)
    )


# CHOICE: copy of XS2's `_control_table` (itself C1m's) without a single-coin baseline.
def _control_table(book_controls: Sequence[ControlResult]) -> str:
    rows: list[list[object]] = [
        [r.control_id, r.status, r.n_days, r.gross_sum, r.net_sum, r.raw_t] for r in book_controls
    ]
    return "## Controls\n\nRaw figures only: no twin, no p.\n\n" + _md_table(
        ("control", "status", "days", "gross sum", "net sum", "raw t"), rows
    )


# CHOICE: copy of XS2's `_year_table` for the book lines only. It differs in one place: the delay-0 test reads the
# `delay` of the `AS1Cell` at the same position, and the module never reads the carrier of a result.
def _year_table(line_list: Sequence[decl.AS1Cell], book_results: Sequence[CellResult]) -> str:
    totals: dict[int, list[float]] = {}
    for line, r in zip(line_list, book_results, strict=True):
        if r.status != STATUS_OK or line.delay != 0:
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


def _artifact_section(report: as1_artifacts.ArtifactsReport) -> str:
    """Built after the writes, from the values they return: it calls nothing on the market."""
    book_check = report.book.check
    files = {**report.book.rows, **report.features.rows}
    sizes = {**report.book.file_bytes, **report.features.file_bytes}
    rows = [(name, files[name], sizes[name]) for name in report.names]
    book_text = (
        f"Book lines (X1's schemas): {as1_artifacts.DAILY_FILE} holds one row per charged book line and day of its "
        "series (cell, day, gross, cost, funding, netExFunding, net, testedGross, testedNet, held), the book controls "
        f"included. {as1_artifacts.WEIGHTS_FILE} and {as1_artifacts.FUNDING_FILE} hold the books of every delay-0 and "
        "delay-1 book line with a figure, one row group per line and book (`cell` for its own book, `twin-<lag>` for "
        "each twin book of a delay-0 line): the weight held after the day's open, the notional traded and its cost, "
        "and the funding charged per coin and day. They were read back, and the series of every book line with a "
        "figure, and its twins, was rebuilt from them through the series builder of the engine within 1e-12 of "
        f"{as1_artifacts.DAILY_FILE}: gross, cost, funding, netExFunding, net and the coins held, and for a delay-0 "
        "line testedGross and testedNet. The twins of a delay-1 line are not stored, so its tested columns are not "
        f"rebuilt. {book_check.cells_rebuilt} lines and {book_check.books_rebuilt} books were rebuilt. The funding "
        "rows were also re-derived from the raw settlements of the pull for every line with a figure."
    )
    features_text = (
        f"{as1_artifacts.FEATURES_FILE}: one row per coin and day of the whole panel and one column per signal and "
        f"window ({report.features.matrices} matrices, {report.features.columns} columns with coin and day), a null "
        "where the score is missing, one row group per coin. It was read back and "
        f"{report.features.values_checked} values were compared with the score matrices exactly. The scan does not "
        "read it."
    )
    return f"## Artifacts\n\n{book_text}\n\n{features_text}\n\n" + _md_table(("file", "rows", "bytes"), rows)


def _header(declaration: decl.Declaration, digest: str, preflight_sha256: str) -> list[str]:
    fingerprints = ", ".join(f"{name} {sha}" for name, sha in sorted(declaration.fingerprints.items()))
    return [
        *HEADER_LINES,
        f"Cost model: {cost_text()}.",
        f"Data fingerprints: {fingerprints}, classes file {declaration.classes_sha256}, input rule file "
        f"{declaration.input_rule.file_sha256}, declaration file {digest}, preflight file {preflight_sha256}. "
        f"Declaration {digest}.",
    ]


# 8. Run


# CHOICE: copy of X1's `x1_cross_section._sigterm_raises` (an underscore name is not imported), as XS2's copy is. A test
# sends the same signal through both and compares what they raise and what they restore.
@contextlib.contextmanager
def _sigterm_raises() -> Iterator[None]:
    """Turn a SIGTERM into an exception (`Terminated`) for the life of the block, so that a terminated run unwinds. The
    old handler is restored on the way out. Outside the main thread signals cannot be set, and the block runs with them
    as they are."""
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


# CHOICE: copy of X1's `x1_cross_section.Terminated`, as XS2's copy is.
class Terminated(SystemExit):
    """The run was ended by SIGTERM. A `SystemExit` with code 143, so that the runner's own `except BaseException`
    logs it and the process ends with that code."""


def run(context: Context, planned: list[Planned]) -> StudyOutput:
    """Score every line, map the results, check the starts against the preflight and build the report sections.

    All of the work (reading, scoring, mapping, validation of the results against the plan, the check of the starts)
    happens here and the four artifacts are written last: a failure of the artifact section after them removes them. A
    SIGTERM (while the run is in the main thread) ends the run with `Terminated`.
    """
    with _sigterm_raises():
        return _run(context, planned)


def _result_id(result: CellResult | ControlResult) -> str:
    """The id a book engine gave a result: the AS1 line id of a line, the control id of a control."""
    return result.cell_id if isinstance(result, CellResult) else result.control_id


# CHOICE: copy of XS2's `_same_ids` (itself C1m's): refuse results whose ids are not the planned ids at the same
# positions, naming the first difference.
def _same_ids(what: str, planned_ids: Sequence[str], got_ids: Sequence[str]) -> None:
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
    preflight_sha256 = _sha_of(context.datasets, PREFLIGHT_ID)
    facts = read_preflight(context.paths[PREFLIGHT_ID], preflight_sha256)
    market = _MARKET.pop(_market_key(context), None) or load_market(context.paths, declaration)
    if market.universe.classes_sha256 != declaration.classes_sha256:
        raise ConfigError(
            f"the universe was built with the classes file {market.universe.classes_sha256}, "
            f"the declaration names {declaration.classes_sha256}"
        )
    if market.kept != declaration.kept:
        raise ConfigError(f"the market holds the signals {market.kept}, the declaration keeps {declaration.kept}")
    check_preflight(facts, declaration, market)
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
    if len(line_results) != len(line_list):
        raise ValueError("book part: a line result is not a CellResult")
    starts = check_starts(facts, line_list, line_results, market.panel)
    sections = [
        _declaration_section(declaration, digest),
        _preflight_section(facts),
        _starts_section(starts),
        _cell_table(line_results, market.panel),
        _control_table(control_results),
        _year_table(line_list, line_results),
    ]
    header = _header(declaration, digest, preflight_sha256)
    prep = book_prepared(market)
    # CHOICE: as XS2's `_run` (itself C1m's), the artifacts are written here, last, with a second prepared object built
    # as XS2 builds it: the writer reads the book engine's own prepared object, never the scorer's.
    report = as1_artifacts.write_artifacts(
        prep, market.universe.funding, market.scores, market.panel, line_list, control_list, scored, context.run_dir
    )
    try:
        sections.append(_artifact_section(report))
    except BaseException:
        as1_artifacts.remove_artifacts(context.run_dir)
        raise
    return StudyOutput(results=results, sections=sections, artifacts=list(report.names), header=header)
