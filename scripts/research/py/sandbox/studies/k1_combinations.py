"""Study K1, the core: family books of the stored daily series of the book modules. SANDBOX, exploration, no claim.

K1 scores no new signal. A K1 line is the fixed-divisor average of the stored daily series of the declared delay-0 book
cells of one module, signal and direction (a family), its arm is the same average over the delay-1 cells, and its one
control is the flat baseline `k1-baseline-flat`. This module is the core of the study (build brief 33f1): the config,
the rebuild of the K1 declaration, the plan, the look-ahead case, the scoring of one family and of the whole run, the
results and `run`. It reads the component runs only through `sandbox.k1_components` (a loader that recomputes nothing)
and it adds no statistic, no book rule and no signal.

Since build brief 33f2 it also writes the one artifact `daily.parquet` (one row group per line, arm and the
baseline), reads it back and checks it, and builds the four report sections. `ARTIFACTS_BUILT` is True and stays
the guard of `run`.

Since build brief 33f3 it also holds two commands (section 7 of this file): a preflight, which reads the real component
runs and prints counts, hashes, days and seconds, and a `--timing` command, which scores one synthetic family of real
size and projects the hours and the artifact size of the whole run. Neither prints a figure of a line, and the
study itself runs on no real data until the registered run.

Import rule (rulings 216 and 162): at the top of this file only the standard library, numpy, pandas and the package
modules that do not import the scan are imported. `sandbox.k1_components` (which imports `sandbox.scan`, the three scan
readers and the three component studies) and `sandbox.scan` are imported on use through `_components` and `_scan`, so
that the later registry entry of `scan.py` can import this module without a cycle.

The words of the study brief (`briefs/K1-combinations-draft8.md`) and of build brief 33f1 govern. Every error text holds
only a key name, a module name, a line id, a file name, a count or a rule, never a hash, a figure or a value of the
data.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib
import json
import math
import re
import resource
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from r4 import data as r4_data
from sandbox import EXPLORE_END_MS, book, k1_declaration, k1_rules, k1_seeds, runner, x1_cells, x1_declaration
from sandbox.bars import DAY_MS
from sandbox.calibrate_x1 import code_digest
from sandbox.causality import CausalCase
from sandbox.runlog import MARK
from sandbox.runner import Context, Planned, Result, Segment, StudyOutput, Year, validate_results

if TYPE_CHECKING:
    # CHOICE: `CellDaily` is named here as well as the four classes of the brief, because the signatures of
    # `components_of` and `arm_components_of` use it. Nothing is imported at run time.
    from sandbox.k1_components import BoundRun, CellDaily, ComponentStore, Family

__all__ = [
    "ARTIFACTS_BUILT",
    "ARTIFACT_FILES",
    "BASELINE_INPUT",
    "BINDS_PER_RUN",
    "COMPONENT_BYTES",
    "CONFIG_KEYS",
    "DAILY_FILE",
    "DAILY_SCHEMA",
    "HEADER_LINES",
    "K1_DECLARATION_ID",
    "LINE_INPUT",
    "LOGGED_NAME",
    "MODULE_DECLARATION_IDS",
    "NOT_TIMED",
    "NULL_NAME",
    "PARQUET_COMPRESSION",
    "PARTIAL_SUFFIX",
    "REAL_DAYS",
    "SEGMENT_LABEL",
    "SIZE_LIMIT_BYTES",
    "STUDY_ID",
    "TERMINATE_CODE",
    "TIMING_CELLS",
    "TIMING_COINS",
    "TIMING_MIN_CELLS",
    "TIMING_MIN_COINS",
    "TIMING_MIN_DAYS",
    "ArtifactError",
    "ArtifactReport",
    "CheckSummary",
    "ConfigError",
    "LineFigures",
    "Projection",
    "Rebuilt",
    "RunScale",
    "ScoredBaseline",
    "ScoredLine",
    "ScoredRun",
    "Settings",
    "StudyError",
    "Terminated",
    "TimingWorld",
    "arm_components_of",
    "baseline_result",
    "build_parser",
    "causal_cases",
    "check_artifacts",
    "components_of",
    "cost_text",
    "largest_case",
    "line_figures",
    "main",
    "parse_config",
    "plan",
    "project_run",
    "rebuild_check",
    "results_of",
    "run",
    "run_preflight",
    "run_timing",
    "score_family",
    "score_run",
    "timing_family",
    "timing_world",
    "to_result",
    "write_artifacts",
]

STUDY_ID = k1_declaration.STUDY_ID
LOGGED_NAME = "sandbox.studies.k1_combinations"
CONFIG_KEYS = ("include_holdout_a", "include_lockbox", "seed", "datasets", "declarationHash")
K1_DECLARATION_ID = "k1-declaration"
MODULE_DECLARATION_IDS = {"x1": "x1-declaration", "c1m": "c1m-declaration", "xs2": "xs2-declaration"}
NULL_NAME = "studentized-block-bootstrap"
SEGMENT_LABEL = "book"
LINE_INPUT = "composite"
BASELINE_INPUT = "price-ohlcv"
NO_UNIVERSE = "none"
HEADER_LINES = (
    "SANDBOX, exploration, no claim. K1 family books: fixed-divisor averages of the declared cells of each family.",
    "Every cell stays in its family's divisor, with or without a figure of its own.",
    "Nothing here is validated.",
)
# Part 33f2 built the artifact writers. The guard stays as the first line of run (test T20 patches the constant to
# False).
ARTIFACTS_BUILT = True
DAILY_FILE = "daily.parquet"
ARTIFACT_FILES = (DAILY_FILE,)
PARTIAL_SUFFIX = ".partial"
PARQUET_COMPRESSION = "zstd"
TERMINATE_CODE = 128 + int(signal.SIGTERM)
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

_HEX64 = re.compile(r"[0-9a-f]{64}", re.ASCII)
# The look-ahead case: a family of five cells over 40 days, starts fixed (a start of None is a cell with no figure).
_CAUSAL_DAYS = 40
_CAUSAL_STARTS: tuple[int | None, ...] = (0, 3, 7, None, 0)
_CAUSAL_DAY0 = 18_262  # 2020-01-01 as a day number since 1970-01-01
_CAUSAL_NAME = "k1-family-line"
_STATE: dict[tuple[str, str], Rebuilt] = {}
# Part 33f3: the preflight and the timing command. The size limit and the real panel are X1's values (a test ties them).
SIZE_LIMIT_BYTES = 40 * 10**9
REAL_DAYS = 1_827
# The sum of the three component studies' size projections (X1 21.8 GB, C1m 8.11 GB, XS2 1.84 GB, each an estimate of
# its own timing run and never a bound), rounded up. It is an assumed number, not read from any run.
COMPONENT_BYTES = 32 * 10**9
BINDS_PER_RUN = 2  # the rebuild and `score_run` each bind every component run once (ruling 245)
TIMING_CELLS = 14  # one twentieth of the largest family
TIMING_COINS = 400
TIMING_MIN_CELLS = 2
TIMING_MIN_DAYS = 40
TIMING_MIN_COINS = 10
NOT_TIMED = (
    "the rebuild of the declaration from the real runs beyond its binding (the fingerprints of the datasets, the "
    "market views, the code digest, its store open), the real size of the component files (the 32 GB is the sum of "
    "three size projections, not read from any run), cold-disk reads (the timing files are hashed warm), the weight "
    "files of C1m and XS2 (their row counts and twin books may differ from the X1 shape), weight rows that are zero, "
    "to_result and runner.validate_results, the report tables, and the runner's own steps (dataset fingerprints, the "
    "look-ahead check of causal_cases, the sha256 of the artifact, the log)"
)


class StudyError(ValueError):
    """A refusal of the K1 study. The message is one line and shows no value of the data."""


class ConfigError(StudyError):
    """A config that the study refuses. The message names the key and the rule only."""


def _plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _first_line(exc: BaseException) -> str:
    text = str(exc)
    return text.splitlines()[0] if text.splitlines() else type(exc).__name__


def _components() -> Any:
    """`sandbox.k1_components`, imported on use: it imports `sandbox.scan`, which will import this module."""
    return importlib.import_module("sandbox.k1_components")


def _scan() -> Any:
    return importlib.import_module("sandbox.scan")


@dataclass(frozen=True)
class Settings:
    declaration_hash: str  # 64 lowercase hex
    include_holdout_a: bool
    include_lockbox: bool


# CHOICE: the dataclasses that hold arrays or the document are `eq=False`, as `CellDaily` is: the generated comparison
# of a dataclass would compare arrays with `==` and raise.
@dataclass(frozen=True, eq=False)
class Rebuilt:
    document: dict[str, Any]  # read from the declaration file, never printed
    declaration_hash: str
    grid: np.ndarray  # int64 ms, the common day grid
    symbols: dict[str, tuple[str, ...]]  # per module, from the market view
    kept: tuple[str, ...]  # kept XS2 signals, () when XS2 is out


@dataclass(frozen=True, eq=False)
class LineFigures:
    observed: float  # tested t of the tested net
    p: float  # bootstrap p
    p_sign: float  # sign-flip p
    null_draws: np.ndarray  # float64, finite, one entry per resample


@dataclass(frozen=True, eq=False)
class ScoredLine:
    line_id: str
    module: str
    signal: str
    direction: str
    delay: int
    line: k1_rules.Line | None  # None: no figure
    held: np.ndarray | None  # int64 per day of the line, from `family_weights`
    figures: LineFigures | None  # None when line is None


@dataclass(frozen=True, eq=False)
class ScoredBaseline:
    line_id: str  # `k1_seeds.BASELINE_ID`
    days: np.ndarray


@dataclass(frozen=True, eq=False)
class ScoredRun:
    lines: tuple[ScoredLine, ...]  # plan order
    baseline: ScoredBaseline
    grid: np.ndarray


# 1. Config


def parse_config(config: Mapping[str, Any]) -> Settings:
    """The settings of a config, or a `ConfigError` that names the key and the rule (section 6.2 of the brief)."""
    if not isinstance(config, Mapping):
        raise ConfigError("config must be a mapping")
    for key in CONFIG_KEYS:
        if key not in config:
            raise ConfigError(f"config key missing: {key}")
    unknown = sorted(str(key) for key in config if key not in CONFIG_KEYS)
    if unknown:
        # CHOICE: when several keys are unknown the message names all of them, sorted, joined by a comma.
        raise ConfigError(f"unknown config key: {', '.join(unknown)}")
    for flag in ("include_holdout_a", "include_lockbox"):
        if config[flag] is not True:
            raise ConfigError(f"{flag} must be true")
    seed = config["seed"]
    if not _plain_int(seed) or seed != k1_seeds.MODULE_SEED:
        raise ConfigError("seed is not the declared module seed")
    declaration_hash = config["declarationHash"]
    if not isinstance(declaration_hash, str) or _HEX64.fullmatch(declaration_hash) is None:
        raise ConfigError("declarationHash must be 64 lowercase hex characters")
    datasets = config["datasets"]
    shape = "datasets must be a list of id, path, kind entries"
    if not isinstance(datasets, list):
        raise ConfigError(shape)
    for entry in datasets:
        if (
            not isinstance(entry, dict)
            or set(entry) != {"id", "path", "kind"}
            or any(not isinstance(entry[name], str) for name in ("id", "path", "kind"))
        ):
            raise ConfigError(shape)
    for entry in datasets:
        if entry["kind"] != "file":
            raise ConfigError(f"dataset kind must be file: {entry['id']}")
    ids = [entry["id"] for entry in datasets]
    if len(set(ids)) != len(ids):
        raise ConfigError("dataset ids must be unique")
    allowed = {K1_DECLARATION_ID, *MODULE_DECLARATION_IDS.values()}
    for dataset_id in ids:
        if dataset_id not in allowed:
            raise ConfigError(f"unknown dataset id: {dataset_id}")
    for dataset_id in (K1_DECLARATION_ID, MODULE_DECLARATION_IDS["x1"], MODULE_DECLARATION_IDS["c1m"]):
        if dataset_id not in ids:
            raise ConfigError(f"dataset missing: {dataset_id}")
    return Settings(
        declaration_hash=declaration_hash,
        include_holdout_a=True,
        include_lockbox=True,
    )


# 2. The rebuild check and the binding


def _market_view(module: str, config: dict[str, Any], row0: Mapping[str, Any]) -> tuple[np.ndarray, tuple[str, ...]]:
    """The module's day grid and the symbols of its panel, from its scan reader's market (a copy of both, so that the
    market is freed before the next module is bound, ruling 233). It is a module-level name so that tests patch it."""
    reader = importlib.import_module(_components()._spec_of(module).reader.__name__)
    try:
        market = reader.load(config, row0)
        days = np.asarray(market.prepared.panel.days, dtype=np.int64).copy()
        symbols = tuple(str(symbol) for symbol in market.prepared.panel.symbols)
    except Exception as exc:
        raise StudyError(f"{module}: the market of the run cannot be loaded ({type(exc).__name__})") from exc
    del market
    return days, symbols


def _foreign_errors() -> tuple[type[BaseException], ...]:
    """The refusals of the other modules that the rebuild re-raises as `StudyError`."""
    return (
        k1_declaration.DeclarationError,
        _components().ComponentError,
        k1_rules.RuleError,
        _scan().ScanError,
    )


def _malformed() -> StudyError:
    return StudyError("declaration document is malformed")


def _refused(module: str, exc: BaseException) -> StudyError:
    """A refusal of another module as a one-line `StudyError` that names the module once (the loader's messages
    already start with it, as `k1_declaration._refusal` assumes)."""
    text = _first_line(exc)
    return StudyError(text if text.startswith(f"{module}:") else f"{module}: {text}")


def rebuild_check(context: Context) -> Rebuilt:
    """Refuse to run unless the K1 declaration, rebuilt from the same files at this run, has the hash the config names.

    The rebuild takes every value from the document and nothing from the world, except the code digest of this run
    (ruling 244, computed here and compared with the document's before anything is bound) and the markets, whose day
    grids and symbols it reads through `_market_view`.
    """
    settings = parse_config(context.config)
    paths = {entry["id"]: Path(entry["path"]) for entry in context.config["datasets"]}
    k1_path = paths[K1_DECLARATION_ID]
    try:
        raw = k1_path.read_bytes()
    except OSError:
        raise StudyError("declaration file cannot be read") from None
    if hashlib.sha256(raw).hexdigest() != settings.declaration_hash:
        raise StudyError("declaration file hash differs from declarationHash")
    try:
        document = k1_declaration.read_declaration(k1_path, settings.declaration_hash)
    except k1_declaration.DeclarationError as exc:
        raise StudyError(_first_line(exc)) from None
    if document["study"] != STUDY_ID:
        raise StudyError("declaration is not a K1 declaration")
    try:
        modules = [entry["module"] for entry in document["modules"]]
        wanted = {MODULE_DECLARATION_IDS[module] for module in modules}
        if wanted != {dataset_id for dataset_id in paths if dataset_id != K1_DECLARATION_ID}:
            raise StudyError("module declaration datasets do not match the declaration")
        runs = {entry["module"]: entry["runId"] for entry in document["modules"]}
        scan_commits = {entry["module"]: entry["scan"]["commitGivenIn"] for entry in document["modules"]}
        module_declarations = {module: paths[MODULE_DECLARATION_IDS[module]] for module in modules}
        calibration_merge = document["calibration"]["mergeSha256GivenIn"]
        reads_spent = document["declined"]["sealedReadsSpent"]
        owner_declines = document["declined"]["ownerDeclines"]
        kept = tuple(document["xs2"]["keptSignals"])
        recorded_grid = document["dayGrid"]["sha256"]
        recorded_digest = document["codeDigest"]
    except (KeyError, TypeError):
        raise _malformed() from None
    try:
        out_root = context.run_dir.parents[2]
    except IndexError:
        raise StudyError("the run folder is not below an out root") from None
    digest = code_digest()
    if digest != recorded_digest:
        raise StudyError("code digest of the run differs from the declaration")
    days_of: dict[str, np.ndarray] = {}
    symbols_of: dict[str, tuple[str, ...]] = {}

    def capture(module: str, config: dict[str, Any], row0: Mapping[str, Any]) -> np.ndarray:
        days, symbols = _market_view(module, config, row0)
        days_of[module] = days
        symbols_of[module] = symbols
        return days

    try:
        declaration = k1_declaration.build_declaration(
            out_root,
            runs,
            scan_commits,
            module_declarations,
            code_digest=digest,
            calibration_merge_sha256=calibration_merge,
            sealed_reads_spent=reads_spent,
            owner_declines=owner_declines,
            grid_of=capture,
        )
        rebuilt_hash = k1_declaration.declaration_hash(declaration)
        grid = k1_declaration.common_grid(days_of)
    except _foreign_errors() as exc:
        raise StudyError(_first_line(exc)) from None
    if rebuilt_hash != settings.declaration_hash:
        raise StudyError("rebuilt declaration hash differs from declarationHash")
    # A guard that no test reaches: another grid changes the rebuilt hash (the document holds `dayGrid.sha256`), so the
    # comparison of the step before has already stopped the run.
    if hashlib.sha256(grid.astype("<i8").tobytes()).hexdigest() != recorded_grid:
        raise StudyError("day grid differs from the declaration")
    return Rebuilt(
        document=document,
        declaration_hash=rebuilt_hash,
        grid=grid,
        symbols=symbols_of,
        kept=kept,
    )


# CHOICE: the helper takes the module's entry of the document and not the four values of the sketch of section 8.4
# (module, run id, expected hashes and the out root), because it also holds the bound run to the entry's commit and
# config hash, and those two values are in the entry.
def _open_store(out_root: Path, entry: Mapping[str, Any]) -> tuple[BoundRun, ComponentStore]:
    """Bind one component run and open its store. The only place a store is made on a component run (ruling 220): on
    the `BoundRun` returned by `bind_run` in the same call, after `check_hashes`. `run_timing` opens one on its own
    synthetic files."""
    components = _components()
    try:
        module = str(entry["module"])
        run_id = entry["runId"]
        expected = {artifact["path"]: artifact["sha256"] for artifact in entry["artifacts"]}
        commit = entry["commit"]
        config_hash = entry["configHash"]
    except (KeyError, TypeError):
        raise _malformed() from None
    try:
        bound = components.bind_run(out_root, module, run_id)
        components.check_hashes(bound, expected)
        store = components.ComponentStore(bound.module, bound.run_dir)
    except components.ComponentError as exc:
        raise _refused(module, exc) from None
    if bound.run_id != run_id or bound.commit != commit or bound.config_hash != config_hash:
        raise StudyError(f"bound run differs from the declaration: {module}")
    return bound, store


# 3. The plan


def _planned_rows(rebuilt: Rebuilt) -> list[Planned]:
    """The rows the document implies, with the count checks of section 9.3 of the brief in their order."""
    document = rebuilt.document
    grid = rebuilt.grid
    try:
        counts = document["counts"]
        entries = document["families"]
        if len(entries) != counts["delay0Lines"] or counts["delay0Lines"] != 2 * counts["f"]:
            raise StudyError("family count differs from the declaration")
        span = (int(grid[0]), int(grid[-1]) + DAY_MS)
        rows: list[Planned] = []
        for entry in entries:
            for record_id in (entry["lineId"], entry["armId"]):
                rows.append(
                    Planned(
                        record_id=record_id,
                        kind="trial",
                        universe=f"{entry['module']}-cells",
                        span=span,
                        input=LINE_INPUT,
                        horizon="1d",
                        target="relative-rank",
                        configurations=1,
                    )
                )
        rows.append(
            Planned(
                record_id=k1_seeds.BASELINE_ID,
                kind="control",
                universe=NO_UNIVERSE,
                span=span,
                input=BASELINE_INPUT,
                horizon="1d",
                target="control",
                configurations=1,
            )
        )
        if len(rows) - 1 != counts["delay0Lines"] + counts["armLines"] or counts["baselines"] != 1:
            raise StudyError("planned line count differs from the declaration")
        ids = [row.record_id for row in rows]
        for entry in entries:
            for delay, record_id in ((0, entry["lineId"]), (1, entry["armId"])):
                try:
                    declared = k1_seeds.line_id(entry["module"], entry["signal"], entry["direction"], delay)
                except ValueError:
                    declared = None
                if record_id != declared:
                    raise StudyError("planned id differs from the declared id")
        if len(set(ids)) != len(ids):
            raise StudyError("planned id differs from the declared id")
        try:
            expected = k1_declaration.counts_for(tuple(document["xs2"]["keptSignals"]))
        except k1_declaration.DeclarationError as exc:
            raise StudyError(_first_line(exc)) from None
        if counts["charged"] != expected["charged"] or counts["charged"] != 4 * counts["f"] + 1:
            raise StudyError("charged count differs from the declaration")
        held = k1_declaration.PLANNED_HELD
        if document["parameters"]["plannedHeld"] != held or counts["planned"] != held:
            raise StudyError("held planned count differs from the declaration")
    except (KeyError, TypeError, IndexError):
        raise _malformed() from None
    return rows


def plan(context: Context) -> list[Planned]:
    """Every line, every arm and the flat baseline, after the rebuild check. The rebuild is cached for `run`."""
    _STATE.clear()
    rebuilt = rebuild_check(context)
    rows = _planned_rows(rebuilt)
    _STATE[(context.config_hash, context.commit)] = rebuilt
    return rows


# 4. The look-ahead case


def _causal_frame() -> pd.DataFrame:
    """A deterministic frame of the daily columns of five cells over 40 days, with no generator: column `dayTime` (ms,
    never altered by the check) and, for cell i, `c<i>_gross`, `c<i>_cost`, `c<i>_funding`, `c<i>_tested_gross` and
    `c<i>_tested_net`."""
    rows = np.arange(_CAUSAL_DAYS, dtype=np.float64)
    columns: dict[str, np.ndarray] = {"dayTime": (_CAUSAL_DAY0 + np.arange(_CAUSAL_DAYS, dtype=np.int64)) * DAY_MS}
    for i in range(len(_CAUSAL_STARTS)):
        tested_gross = 0.008 * np.cos(0.5 * rows + i)
        columns[f"c{i}_gross"] = 0.01 * np.sin(0.7 * rows + i)
        columns[f"c{i}_cost"] = 0.0002 + 0.0001 * np.cos(0.3 * rows + i) ** 2
        columns[f"c{i}_funding"] = 0.00005 * np.sin(0.11 * rows + i)
        columns[f"c{i}_tested_gross"] = tested_gross
        columns[f"c{i}_tested_net"] = tested_gross - 0.0002
    return pd.DataFrame(columns)


def _causal_components(frame: pd.DataFrame, delay: int) -> list[k1_rules.Component | None]:
    """The components of the five cells at a delay: a delay-1 cell starts one day later and has one row less."""
    out: list[k1_rules.Component | None] = []
    for i, start in enumerate(_CAUSAL_STARTS):
        if start is None:
            out.append(None)
            continue
        first = start + delay

        def column(name: str, first: int = first, i: int = i) -> np.ndarray:
            return frame[f"c{i}_{name}"].to_numpy(dtype=np.float64)[first:]

        gross, cost, funding = column("gross"), column("cost"), column("funding")
        net_ex_funding = gross - cost
        out.append(
            k1_rules.Component(
                start=first,
                gross=gross,
                cost=cost,
                funding=funding,
                net_ex_funding=net_ex_funding,
                net=net_ex_funding - funding,
                tested_gross=column("tested_gross"),
                tested_net=column("tested_net"),
            )
        )
    return out


def _causal_build(frame: pd.DataFrame) -> pd.DataFrame:
    """The line and its arm on the frame's days, padded with zeros before the line's start. Line arithmetic only: a
    value at day t is a sum over the cells at day t divided by the fixed n, so it cannot depend on a later day."""
    t_len = len(frame)
    line = k1_rules.family_line(_causal_components(frame, 0), t_len=t_len)
    arm = k1_rules.arm_line(_causal_components(frame, 1), t_len=t_len, line=line)
    out = pd.DataFrame({"dayTime": frame["dayTime"].to_numpy()}, index=frame.index)
    for label, one in (("line", line), ("arm", arm)):
        if one is None:
            raise StudyError("the look-ahead case has no figure")
        for name in ("gross", "cost", "funding", "net", "tested_gross", "tested_funding", "tested_net"):
            values = np.zeros(t_len, dtype=np.float64)
            source = getattr(one, name)
            if source is not None:
                values[one.start :] = source
            out[f"{label}_{name}"] = values
    return out


def causal_cases(context: Context | None = None) -> list[CausalCase]:
    """The one look-ahead case of the registered run: the family line and its arm on a small deterministic frame.

    A limit, stated once: the check alters the rows from each of three cuts on and compares the earlier rows, and the
    case builds the line from the five cells' columns of the frame, so it proves that the fixed-divisor average at a day
    does not read a later day. It does not exercise the loader or the stored files.
    """
    return [CausalCase(_CAUSAL_NAME, _causal_build, _causal_frame())]


# 5. Scoring one family


def components_of(dailies: Sequence[CellDaily | None]) -> list[k1_rules.Component | None]:
    """The delay-0 components of a family, one entry per declared cell: a cell with no daily row group, or whose stored
    tested net fails `k1_rules.figure_rule`, gives None and stays in the divisor (as `family_components` of the
    calibration does)."""
    out: list[k1_rules.Component | None] = []
    for daily in dailies:
        if daily is None:
            out.append(None)
            continue
        component = daily.component
        out.append(component if k1_rules.figure_rule(component.tested_net) else None)
    return out


def arm_components_of(dailies: Sequence[CellDaily | None]) -> list[k1_rules.Component | None]:
    """The delay-1 components of a family: only the length rule (as `arm_components` of the calibration does)."""
    out: list[k1_rules.Component | None] = []
    for daily in dailies:
        if daily is None:
            out.append(None)
            continue
        component = daily.component
        out.append(component if len(component.net) >= book.MIN_STAT_DAYS else None)
    return out


def line_figures(line: k1_rules.Line, *, indices: np.ndarray, signs: np.ndarray, blocks: np.ndarray) -> LineFigures:
    """The two nulls of a line from the resample indices and the sign matrix it is handed. Pure: it draws nothing.

    `blocks` is the block index of every day of the grid (the second value of `x1_cells.sign_matrix`), and the line
    reads its own days from `line.start`. `null_draws` is formed as X1 forms it: the resampled statistics of the
    bootstrap, with a NaN replaced by the largest float, so that `r4.stats.p_value(observed, null_draws)` equals `p`.
    """
    tested_net, tested_gross, tested_funding = line.tested_net, line.tested_gross, line.tested_funding
    if tested_net is None or tested_gross is None or tested_funding is None:
        raise StudyError("a line must hold its tested columns")
    p_boot, observed = book.bootstrap_p(tested_net, indices)
    p_sign, _ = book.sign_flip_p(tested_gross, line.cost, tested_funding, blocks[line.start :], signs)
    null = book.t_stat_rows((tested_net - tested_net.mean())[indices])
    null_draws = np.where(np.isnan(null), np.finfo(np.float64).max, null).astype(np.float64)
    return LineFigures(observed=observed, p=p_boot, p_sign=p_sign, null_draws=null_draws)


def _figures_of(line: k1_rules.Line, line_id: str, draws: int, signs: np.ndarray, blocks: np.ndarray) -> LineFigures:
    """The bootstrap indices of one line from its own generator, keyed by its id, and then `line_figures`. The seed is
    read here, at call time (section 7 of the brief). Nothing else is drawn from that generator."""
    if line.tested_net is None:
        raise StudyError(f"line has no figure: {line_id}")
    stream = book.cell_rng(k1_seeds.MODULE_SEED, line_id)
    indices = book.bootstrap_indices(len(line.tested_net), draws, stream, mean_block=x1_declaration.NULL_MEAN_BLOCK)
    return line_figures(line, indices=indices, signs=signs, blocks=blocks)


def _check_entry(family: Family, entry: Mapping[str, Any]) -> None:
    try:
        same = (
            entry["module"] == family.module
            and entry["signal"] == family.signal
            and entry["direction"] == family.direction
            and entry["lineId"] == family.line_id(0)
            and entry["armId"] == family.line_id(1)
            and [cell["id"] for cell in entry["cells"]] == list(family.cells)
            and [cell["arm"] for cell in entry["cells"]] == list(family.arms)
        )
    except (KeyError, TypeError):
        same = False
    if not same:
        raise StudyError(f"family differs from the declaration: {family.line_id(0)}")


def score_family(
    store: ComponentStore,
    family: Family,
    entry: Mapping[str, Any],
    grid: np.ndarray,
    symbols: Sequence[str],
    signs: np.ndarray,
    blocks: np.ndarray,
    *,
    draws: int,
) -> tuple[ScoredLine, ScoredLine]:
    """The delay-0 line and the delay-1 arm of one family of the document, scored. The only place that draws."""
    components = _components()
    line_id, arm_id = family.line_id(0), family.line_id(1)
    _check_entry(family, entry)
    t_len = int(len(grid))
    try:
        d0 = components.family_dailies(store, family, grid, delay=0)
        line = k1_rules.family_line(components_of(d0), t_len=t_len)
        if line is None or line.with_figure != entry["withFigure"]:
            raise StudyError(f"family with-figure count differs from the declaration: {line_id}")
        d1 = components.family_dailies(store, family, grid, delay=1)
        arm = k1_rules.arm_line(arm_components_of(d1), t_len=t_len, line=line)
        if arm is None:
            raise StudyError(f"arm has no figure: {arm_id}")
        if not k1_rules.figure_rule(line.tested_net):
            raise StudyError(f"line has no figure: {line_id}")
        if not k1_rules.figure_rule(arm.tested_net):
            raise StudyError(f"line has no figure: {arm_id}")
        if arm.n != line.n:
            raise StudyError(f"arm divisor differs from its line: {line_id}")
        weights0 = components.family_weights(store, family, d0, grid, symbols, delay=0, line_start=line.start)
        weights1 = components.family_weights(store, family, d1, grid, symbols, delay=1, line_start=arm.start)
        if not (weights1.line_start == arm.start == line.start):
            raise StudyError(f"arm start differs from its line start: {line_id}")
        held0, held1 = weights0.held, weights1.held
        del weights0, weights1
    except (components.ComponentError, k1_rules.RuleError) as exc:
        raise _refused(family.module, exc) from None
    figures0 = _figures_of(line, line_id, draws, signs, blocks)
    figures1 = _figures_of(arm, arm_id, draws, signs, blocks)
    scored0 = ScoredLine(line_id, family.module, family.signal, family.direction, 0, line, held0, figures0)
    scored1 = ScoredLine(arm_id, family.module, family.signal, family.direction, 1, arm, held1, figures1)
    return scored0, scored1


def _check_parameters(document: Mapping[str, Any]) -> None:
    """The draw counts and the mean block the study uses are the ones the declaration holds. The declaration stores the
    mean block as the string `repr(block)`, so the comparison is made on that text."""
    try:
        parameters = document["parameters"]
        same = (
            parameters["nullResamples"] == x1_declaration.NULL_RESAMPLES
            and parameters["signDraws"] == x1_declaration.SIGN_DRAWS
            and parameters["nullMeanBlock"] == repr(x1_declaration.NULL_MEAN_BLOCK)
        )
    except (KeyError, TypeError):
        same = False
    if not same:
        raise StudyError("draw parameters differ from the declaration")


def score_run(context: Context, rebuilt: Rebuilt) -> ScoredRun:
    """Every family of the document, scored one module at a time with one store open, and the baseline."""
    document = rebuilt.document
    _check_parameters(document)
    draws = x1_declaration.NULL_RESAMPLES
    sign_draws = x1_declaration.SIGN_DRAWS
    signs, blocks = x1_cells.sign_matrix(rebuilt.grid, k1_seeds.SIGN_SEED, sign_draws)
    try:
        out_root = context.run_dir.parents[2]
    except IndexError:
        raise StudyError("the run folder is not below an out root") from None
    components = _components()
    done: dict[tuple[str, str, str], tuple[ScoredLine, ScoredLine]] = {}
    try:
        module_entries = list(document["modules"])
        family_entries = list(document["families"])
    except (KeyError, TypeError):
        raise _malformed() from None
    for module_entry in module_entries:
        module = module_entry["module"]
        _, store = _open_store(out_root, module_entry)
        try:
            families = components.families(module, xs2_signals=rebuilt.kept if module == "xs2" else None)
        except components.ComponentError as exc:
            raise _refused(module, exc) from None
        by_key = {
            (entry["module"], entry["signal"], entry["direction"]): entry
            for entry in family_entries
            if entry["module"] == module
        }
        for family in families:
            key = (family.module, family.signal, family.direction)
            if key not in by_key:
                raise StudyError(f"family differs from the declaration: {family.line_id(0)}")
            done[key] = score_family(
                store, family, by_key[key], rebuilt.grid, rebuilt.symbols[module], signs, blocks, draws=draws
            )
        del store
    lines: list[ScoredLine] = []
    for entry in family_entries:
        key = (entry["module"], entry["signal"], entry["direction"])
        if key not in done:
            raise StudyError(f"family differs from the declaration: {entry['lineId']}")
        lines.extend(done[key])
    return ScoredRun(
        lines=tuple(lines),
        baseline=ScoredBaseline(line_id=k1_seeds.BASELINE_ID, days=rebuilt.grid.copy()),
        grid=rebuilt.grid,
    )


# 6. Results


def cost_text() -> str:
    """The cost model of every K1 line, the `cost` of every result. It holds no figure."""
    return (
        "Each K1 line charges the fixed-divisor average of its component cells' own costs and funding, as each "
        "component study charged them (the cost model of each module is in its own run log)."
        " Trades of two cells in opposite directions in one coin are not netted, so the cost of the combined position "
        "is overstated."
    )


def _finite_or_none(value: float | None) -> float | None:
    return None if value is None or not math.isfinite(value) else float(value)


def _years(days: np.ndarray, gross: np.ndarray, net: np.ndarray) -> tuple[Year, ...]:
    """The calendar years of a series, as X1 cuts them (`x1_cells._year_figures`, one definition for X1, K1 and the
    later K1 reader)."""
    return tuple(Year(year=y.year, n=y.n, gross=y.gross, net=y.net) for y in x1_cells._year_figures(days, gross, net))


def baseline_result(grid: np.ndarray) -> Result:
    """The flat baseline: zero gross and zero net over the grid, years from the grid, no null (as X1's control)."""
    zeros = np.zeros(len(grid), dtype=np.float64)
    segment = Segment(label=SEGMENT_LABEL, years=_years(grid, zeros, zeros), gross=0.0, net=0.0)
    return Result(record_id=k1_seeds.BASELINE_ID, cost=cost_text(), segments=(segment,))


def to_result(scored: ScoredLine | ScoredBaseline, grid: np.ndarray) -> Result:
    """The runner's `Result` of one scored line: one segment `book`. A line with no figure has a segment with no years
    and every figure None. A line with a figure has its observed tested t, its bootstrap draws (finite, so that the
    runner's p equals the study's) and the extra `pSign`."""
    if isinstance(scored, ScoredBaseline):
        return baseline_result(grid)
    cost = cost_text()
    line, figures = scored.line, scored.figures
    if line is None or figures is None:
        return Result(record_id=scored.line_id, cost=cost, segments=(Segment(label=SEGMENT_LABEL),))
    segment = Segment(
        label=SEGMENT_LABEL,
        years=_years(grid[line.start :], line.gross, line.net),
        gross=float(np.sum(line.gross)),
        net=float(np.sum(line.net)),
        observed=figures.observed,
        null_draws=figures.null_draws,
        null_name=NULL_NAME,
        # CHOICE: a p value that is not finite is left out as None (the runner refuses an extra that is not finite).
        extra={"pSign": _finite_or_none(figures.p_sign)},
    )
    return Result(record_id=scored.line_id, cost=cost, segments=(segment,))


def results_of(scored: ScoredRun) -> list[Result]:
    """One result per line in plan order, the baseline last."""
    return [*(to_result(line, scored.grid) for line in scored.lines), baseline_result(scored.grid)]


# 6b. The artifacts (part 33f2)


class ArtifactError(StudyError):
    """A refusal of the writer or of the check. One line, no value of the data."""


class Terminated(SystemExit):
    """The run was ended by SIGTERM. A `SystemExit` with code `TERMINATE_CODE`, so that the runner's own
    `except BaseException` logs it and the process ends with that code."""


@dataclass(frozen=True)
class CheckSummary:
    lines: int  # row groups checked: every line, every arm and the baseline
    rows: int  # rows checked in all


@dataclass(frozen=True)
class ArtifactReport:
    names: tuple[str, ...]  # ARTIFACT_FILES
    rows: Mapping[str, int]  # {DAILY_FILE: rows written}
    file_bytes: Mapping[str, int]  # {DAILY_FILE: size of the file as it was checked}
    check: CheckSummary


_SERIES_NAMES = ("gross", "cost", "funding", "netExFunding", "net", "testedGross", "testedNet")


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


def _same(a: np.ndarray, b: np.ndarray) -> bool:
    return bool(np.array_equal(a, b, equal_nan=True))


def _expected(scored: ScoredRun) -> list[tuple[str, dict[str, np.ndarray | None]]]:
    """The nine columns of every row group in file order, the baseline last. Nothing is copied and nothing is checked
    here: `_validated` checks the scored run first."""
    out: list[tuple[str, dict[str, np.ndarray | None]]] = []
    grid = scored.grid
    for one in scored.lines:
        line = one.line
        assert line is not None and one.held is not None
        out.append(
            (
                one.line_id,
                {
                    "day": grid[line.start :],
                    "gross": line.gross,
                    "cost": line.cost,
                    "funding": line.funding,
                    "netExFunding": line.net_ex_funding,
                    "net": line.net,
                    "testedGross": line.tested_gross,
                    "testedNet": line.tested_net,
                    "held": one.held,
                },
            )
        )
    zeros = np.zeros(len(grid), dtype=np.float64)
    out.append(
        (
            scored.baseline.line_id,
            {
                "day": grid,
                "gross": zeros,
                "cost": zeros,
                "funding": zeros,
                "netExFunding": zeros,
                "net": zeros,
                "testedGross": None,
                "testedNet": None,
                "held": np.zeros(len(grid), dtype=np.int64),
            },
        )
    )
    return out


def _validated(scored: ScoredRun) -> list[tuple[str, dict[str, np.ndarray | None]]]:
    """Refuse a scored run that cannot be written (the table R1 to R14 of the brief, in its order) and return the
    columns of every row group. It never changes an input."""
    if len(scored.lines) == 0:
        raise ArtifactError("scored run holds no line")
    grid = scored.grid
    if (
        not isinstance(grid, np.ndarray)
        or grid.dtype != np.int64
        or grid.ndim != 1
        or grid.shape[0] < 1
        or not bool(np.all(np.diff(grid) == DAY_MS))
    ):
        raise ArtifactError("the grid must be a non-empty one-dimensional int64 array of consecutive days")
    if int(grid[-1]) + DAY_MS > EXPLORE_END_MS:
        raise ArtifactError("the grid holds a day on or after the end of exploration, the sealed span is not written")
    if scored.baseline.line_id != k1_seeds.BASELINE_ID:
        raise ArtifactError("the baseline id differs from the declared baseline id")
    if not np.array_equal(scored.baseline.days, grid):
        raise ArtifactError("the baseline days differ from the grid")
    seen: set[str] = set()
    for line_id in (*(one.line_id for one in scored.lines), scored.baseline.line_id):
        if line_id in seen:
            raise ArtifactError(f"line id appears twice: {line_id}")
        seen.add(line_id)
    for one in scored.lines:
        line = one.line
        if line is None:
            raise ArtifactError(f"{one.line_id}: the line has no series")
        if one.held is None:
            raise ArtifactError(f"{one.line_id}: the line has no held counts")
        if line.tested_gross is None or line.tested_net is None:
            raise ArtifactError(f"{one.line_id}: the line has no tested series")
        if not _plain_int(line.start) or not 0 <= line.start < grid.shape[0]:
            raise ArtifactError(f"{one.line_id}: the line start must be a plain int inside the grid")
        length = grid.shape[0] - line.start
        series = (
            line.gross,
            line.cost,
            line.funding,
            line.net_ex_funding,
            line.net,
            line.tested_gross,
            line.tested_net,
        )
        for values in series:
            if (
                not isinstance(values, np.ndarray)
                or values.dtype != np.float64
                or values.ndim != 1
                or values.shape[0] != length
            ):
                raise ArtifactError(f"{one.line_id}: a series must hold one value per day of the line")
        held = one.held
        if (
            not isinstance(held, np.ndarray)
            or held.ndim != 1
            or not np.issubdtype(held.dtype, np.integer)
            or held.shape[0] != length
        ):
            raise ArtifactError(f"{one.line_id}: held must be an integer array with one count per day of the line")
        if int(held.min()) < 0 or int(held.max()) > 2**31 - 1:
            raise ArtifactError(f"{one.line_id}: held holds a count that is negative or too large")
        for name, values in zip(_SERIES_NAMES, series, strict=True):
            if not bool(np.isfinite(values).all()):
                raise ArtifactError(f"{one.line_id}: column {name} holds a value that is not finite")
    return _expected(scored)


def _daily_table(line_id: str, columns: Mapping[str, np.ndarray | None], n: int) -> pa.Table:
    """One row group: the nine columns and the line id on every row. A column of None (the baseline's two tested
    columns) holds nulls and not NaN, as X1's controls do."""
    data: dict[str, Any] = {}
    for field in DAILY_SCHEMA:
        if field.name == "cell":
            data["cell"] = pa.array([line_id] * n, pa.string())
            continue
        values = columns[field.name]
        if values is None:
            data[field.name] = pa.nulls(n, pa.float64())
        elif field.name == "held":
            data[field.name] = pa.array(values.astype(np.int32), field.type)
        else:
            data[field.name] = pa.array(values, field.type)
    return pa.table(data, schema=DAILY_SCHEMA)


def _refuse_existing(run_dir: Path) -> None:
    for name in ARTIFACT_FILES:
        for path in (run_dir / name, run_dir / f"{name}{PARTIAL_SUFFIX}"):
            if path.exists():
                raise ArtifactError(f"{path.name} exists already: the artifacts are written once")


def check_artifacts(scored: ScoredRun, path: Path) -> CheckSummary:
    """Read `daily.parquet` back and compare it with the in-memory run (the table C1 to C8 of the brief).

    It proves that the file is the in-memory series and that the series tie to each other. It does not re-derive a line
    from the component files, because the study did that when it scored, and it recomputes no tested t and no p.
    """
    expected = _validated(scored)
    name = Path(path).name.removesuffix(PARTIAL_SUFFIX)
    try:
        file = pq.ParquetFile(path)
    except (OSError, pa.ArrowException):
        # CHOICE: a file that cannot be opened is an `ArtifactError` too (the brief lists no refusal for it).
        raise ArtifactError(f"{name}: the file cannot be read") from None
    schema = file.schema_arrow
    if not schema.remove_metadata().equals(DAILY_SCHEMA):
        raise ArtifactError(f"{name}: the schema differs from the declared one")
    if schema.metadata is None or schema.metadata.get(b"mark") != MARK.encode("utf-8"):
        raise ArtifactError(f"{name}: the mark is missing or differs")
    _unique_groups(file, ("cell",), name)
    if [key[0] for key in _group_keys(file, ("cell",))] != [line_id for line_id, _ in expected]:
        raise ArtifactError(f"{name}: the row groups differ from the scored lines in number or order")
    day_column = schema.get_field_index("day")
    total = 0
    for g, (line_id, columns) in enumerate(expected):
        is_baseline = g == len(expected) - 1
        days = columns["day"]
        assert days is not None
        table = file.read_row_group(g)
        if table.num_rows != len(days):
            raise ArtifactError(f"{name}: {line_id}: the row count differs")
        for tested in ("testedGross", "testedNet"):
            nulls = table.column(tested).null_count
            if is_baseline and nulls != table.num_rows:
                raise ArtifactError(f"{name}: {line_id}: the tested columns must hold only nulls")
            if not is_baseline and nulls != 0:
                raise ArtifactError(f"{name}: {line_id}: the tested columns hold nulls where they must not")
        read: dict[str, np.ndarray] = {}
        for field in DAILY_SCHEMA:
            if field.name == "cell" or (is_baseline and field.name in ("testedGross", "testedNet")):
                continue
            wanted = columns[field.name]
            assert wanted is not None
            have = table.column(field.name).to_numpy()
            read[field.name] = have
            if not _same(have, wanted):
                raise ArtifactError(f"{name}: {line_id}: column {field.name} differs from the scored value")
        stats = file.metadata.row_group(g).column(day_column).statistics
        if stats is None or not stats.has_min_max or int(stats.min) != int(days[0]) or int(stats.max) != int(days[-1]):
            raise ArtifactError(f"{name}: {line_id}: the day statistics are missing or differ")
        gross, cost, funding = read["gross"], read["cost"], read["funding"]
        tie_ex = np.max(np.abs(read["netExFunding"] - (gross - cost)), initial=0.0)
        tie_net = np.max(np.abs(read["net"] - (gross - cost - funding)), initial=0.0)
        if not (tie_ex <= k1_rules.TOL and tie_net <= k1_rules.TOL):
            raise ArtifactError(f"{name}: {line_id}: the series do not tie to each other within the tolerance")
        total += table.num_rows
    return CheckSummary(lines=len(expected), rows=total)


def write_artifacts(scored: ScoredRun, run_dir: Path, *, keep: bool = True) -> ArtifactReport:
    """Write `daily.parquet` once under a `.partial` name, read it back with `check_artifacts`, and only then rename it.

    One row group per line and arm in plan order, then the baseline. A refusal of the scored run or of an existing file
    creates no file. A failure of any kind (an interrupt and a SIGTERM included, while the run is in the main thread)
    removes the partial and the final name and raises again. With `keep` false the file is deleted after the check (the
    later timing command measures the size and leaves nothing behind).

    The held count of a line is the loader's count of coins with a net weight over the family that is not zero, for
    the cells with a stored row group. For a delay-1 arm it also counts a stored arm that has fewer than
    `book.MIN_STAT_DAYS` days, which `arm_components_of` leaves out of the average. A real run cannot hold such an arm,
    because the three component writers store a series only with a tested t, which needs at least that many days. The
    difference is not refused in the core and a test pins it.
    """
    groups = _validated(scored)
    run_dir.mkdir(parents=True, exist_ok=True)
    _refuse_existing(run_dir)
    partial = run_dir / f"{DAILY_FILE}{PARTIAL_SUFFIX}"
    final = run_dir / DAILY_FILE
    rows = 0
    try:
        schema = DAILY_SCHEMA.with_metadata({b"mark": MARK.encode("utf-8")})
        with pq.ParquetWriter(partial, schema, compression=PARQUET_COMPRESSION) as writer:
            for line_id, columns in groups:
                days = columns["day"]
                assert days is not None
                table = _daily_table(line_id, columns, len(days))
                writer.write_table(table)
                rows += table.num_rows
        summary = check_artifacts(scored, partial)
        report = ArtifactReport(
            names=ARTIFACT_FILES,
            rows={DAILY_FILE: rows},
            file_bytes={DAILY_FILE: partial.stat().st_size},
            check=summary,
        )
        if keep:
            partial.rename(final)
        else:
            partial.unlink()
        return report
    except BaseException:
        # The folder is unique to this run and the names were absent at entry, so every file of these two names is
        # this call's.
        partial.unlink(missing_ok=True)
        final.unlink(missing_ok=True)
        raise


# 6c. The report (part 33f2)

# CHOICE: the sizes are a constant and not an import of `calibrate_k1`, which the study must not import at the top. A
# test ties them to `calibrate_k1._EXPECTED_N`.
_CALIBRATED_SIZES = {"x1": "13 and 8", "c1m": "5 and 8", "xs2": "4 and 8"}
_LIMIT_SENTENCES = (
    "Cost: each line charges the average of its cells' own costs and funding. Trades of two cells in opposite "
    "directions in one coin are not netted, so the cost of the combined position is overstated.",
    "Divisor: a cell with no figure stays in the divisor of its family and adds zero. A family with few figures is a "
    "diluted line.",
    "Dependence: a family line is an average of series that its component study already scored. It is not an "
    "independent test of those cells.",
    "Calibration: the calibration design of the K1 study brief (draft 8 and its addendum 1) builds, for each part, "
    "family books of the sizes in the table below. The real families are larger, so the level of the nulls for them is "
    "not calibrated and may be above nominal. This report does not say which parts of that design were registered, "
    "run or passed.",
    "Arms: the two p values of a delay-1 arm are not calibrated. The calibration design computes no null for an arm.",
    "Held: the coins held are the coins whose net weight over the family is not zero. This is not the coverage count "
    "that the scan judges.",
    "Twin: the tested series of a line is the average of its cells' tested series. It is a mixture of stale-score "
    "twins whose lags differ by cell, not one twin.",
    "Funding: the calibration design holds no family book of a real signal to a level line with funding that is not "
    "zero. A small p value of a line does not exclude that its tested mean comes from a persistent funding lean of its "
    "cells.",
)
_REPORT_MODULES = ("x1", "c1m", "xs2")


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


def _day_text(ms: int | np.integer) -> str:
    return str(np.datetime64(int(ms), "ms").astype("datetime64[D]"))


def _series_of(one: ScoredLine) -> tuple[k1_rules.Line, np.ndarray]:
    """The line and the held counts of a scored line, or a `StudyError` when it has none."""
    if one.line is None or one.held is None:
        raise StudyError(f"{one.line_id}: the line has no series")
    return one.line, one.held


def _module_rows(scored: ScoredRun) -> dict[str, list[k1_rules.Line]]:
    """The delay-0 lines of each module that is in, in the order x1, c1m, xs2."""
    out: dict[str, list[k1_rules.Line]] = {}
    for module in _REPORT_MODULES:
        lines = [_series_of(one)[0] for one in scored.lines if one.module == module and one.delay == 0]
        if any(one.module == module for one in scored.lines):
            out[module] = lines
    return out


def _declaration_section(rebuilt: Rebuilt, scored: ScoredRun) -> str:
    try:
        counts = rebuilt.document["counts"]
        modules = {one.module for one in scored.lines}
        rows: list[tuple[str, object]] = [
            ("declaration hash", rebuilt.declaration_hash),
            ("code digest", rebuilt.document["codeDigest"]),
            ("modules in", ", ".join(module for module in _REPORT_MODULES if module in modules)),
            ("kept XS2 signals", ", ".join(rebuilt.kept) if rebuilt.kept else "n/a"),
            ("families", counts["f"]),
            ("delay-0 lines", counts["delay0Lines"]),
            ("delay-1 arms", counts["armLines"]),
            ("baselines", counts["baselines"]),
            ("charged", counts["charged"]),
            ("held planned count", counts["planned"]),
            ("module seed", k1_seeds.MODULE_SEED),
            ("sign seed", k1_seeds.SIGN_SEED),
            ("bootstrap resamples", x1_declaration.NULL_RESAMPLES),
            ("sign draws", x1_declaration.SIGN_DRAWS),
            ("null mean block", repr(x1_declaration.NULL_MEAN_BLOCK)),
            ("days", len(rebuilt.grid)),
            ("first day", _day_text(rebuilt.grid[0])),
            ("last day", _day_text(rebuilt.grid[-1])),
        ]
    except (KeyError, TypeError):
        raise _malformed() from None
    runs = [
        (module, len(lines), sum(line.n for line in lines), sum(line.with_figure for line in lines))
        for module, lines in _module_rows(scored).items()
    ]
    return (
        "## Declaration\n\n"
        + _md_table(("field", "value"), rows)
        + "\n\n"
        + _md_table(("module", "delay-0 lines", "cells declared", "cells with a figure"), runs)
    )


def _lines_section(scored: ScoredRun) -> str:
    headers = (
        "line",
        "delay",
        "cells",
        "with figure",
        "start day",
        "days",
        "coins held first",
        "coins held last",
        "mean coins held",
        "net without funding",
    )
    rows: list[tuple[object, ...]] = []
    for one in scored.lines:
        line, held = _series_of(one)
        rows.append(
            (
                one.line_id,
                one.delay,
                line.n,
                line.with_figure,
                _day_text(scored.grid[line.start]),
                len(line.net),
                int(held[0]),
                int(held[-1]),
                float(np.mean(held)),
                float(np.sum(line.net_ex_funding)),
            )
        )
    rows.append(
        (
            k1_seeds.BASELINE_ID,
            "n/a",
            "n/a",
            "n/a",
            _day_text(scored.grid[0]),
            len(scored.grid),
            0,
            0,
            0.0,
            0.0,
        )
    )
    return "## Lines\n\n" + _md_table(headers, rows)


def _limits_section(scored: ScoredRun) -> str:
    rows = [
        (module, _CALIBRATED_SIZES[module], len(lines), min(line.n for line in lines), max(line.n for line in lines))
        for module, lines in _module_rows(scored).items()
    ]
    headers = ("module", "family sizes of the calibration design", "families", "smallest n", "largest n")
    return "## Limits\n\n" + "\n\n".join(_LIMIT_SENTENCES) + "\n\n" + _md_table(headers, rows)


def _artifact_section(report: ArtifactReport) -> str:
    return (
        "## Artifacts\n\n"
        f"{DAILY_FILE}: one row group per line, arm and the baseline, in plan order, one row per day of its series "
        "(cell, day, gross, cost, funding, netExFunding, net, testedGross, testedNet, held). The baseline's tested "
        "columns are null. It was read back and every column was compared bit for bit with the scored series (the "
        "baseline's two tested columns by their null count), the day statistics and the ties of the series to each "
        "other were checked. It was not rebuilt from the component files here: the study did that when it scored, "
        "and the K1 scan reader recomputes each line and arm from the component files before it judges them (the "
        "two tested columns of an arm excepted).\n\n"
        + _md_table(("file", "rows", "bytes"), [(DAILY_FILE, report.rows[DAILY_FILE], report.file_bytes[DAILY_FILE])])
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


# 7. Run


def run(context: Context, planned: Sequence[Planned]) -> StudyOutput:
    """Score every line, return the results, the report sections and the one artifact file. Refuses first of all while
    `ARTIFACTS_BUILT` is False. A SIGTERM during the run ends it as `Terminated` (code 143), and the writer removes its
    files on the way out."""
    if not ARTIFACTS_BUILT:
        raise StudyError("artifact writers are not built")
    with _sigterm_raises():
        return _run(context, planned)


def _run(context: Context, planned: Sequence[Planned]) -> StudyOutput:
    """The order of work: every draw and figure first, then the report sections (no file is touched yet), then the
    one write that can fail, the check inside it, and last the section that describes the file. A failure up to the
    write leaves no file. A failure after it leaves `daily.parquet` in the run folder, because the runner never deletes
    artifacts."""
    parse_config(context.config)
    rebuilt = _STATE.pop((context.config_hash, context.commit), None)
    if rebuilt is None:
        rebuilt = rebuild_check(context)
    if list(planned) != _planned_rows(rebuilt):
        raise StudyError("planned rows differ from the declaration")
    scored = score_run(context, rebuilt)
    results = results_of(scored)
    validate_results(list(planned), results)
    sections = [_declaration_section(rebuilt, scored), _lines_section(scored), _limits_section(scored)]
    report = write_artifacts(scored, context.run_dir)
    sections.append(_artifact_section(report))
    return StudyOutput(results=results, sections=sections, artifacts=list(report.names), header=list(HEADER_LINES))


# 7. Preflight and timing (part 33f3)


@dataclass(frozen=True, eq=False)
class TimingWorld:
    """One synthetic family of the X1 shape and the two files it was written to (build brief 33f3, section 6.1)."""

    family: Family  # the sample family, a real `k1_components.Family`
    entry: dict[str, Any]  # the declaration's entry for the family
    grid: np.ndarray  # int64 ms, n_days entries
    symbols: tuple[str, ...]  # n_coins names, "T0000USDT" and on
    folder: Path  # holds daily.parquet and weights.parquet
    files: tuple[Path, Path]  # (daily, weights)
    rows: int  # rows written to the weights file
    books: int  # row groups of the weights file
    file_bytes: int  # size of the two files together
    seconds: float  # wall seconds of the build


@dataclass(frozen=True)
class RunScale:
    """The size of the largest case of the registered run, counted from the loader's families."""

    families: int  # families of the largest case
    cells: int  # delay-0 cells of the largest case (sum of Family.n)
    books: int  # sum of len(books) over the cells, plus one own book per arm
    lines: int  # 2 * families (delay-0 lines and delay-1 arms)
    charged: int  # lines + 1


@dataclass(frozen=True)
class Projection:
    # keys in this order: binding, store_open, dailies, weights, draws, sign_matrix, artifacts
    seconds: Mapping[str, float]
    hours: float  # sum of seconds / 3600
    artifact_bytes: int
    over: bool  # artifact_bytes > SIZE_LIMIT_BYTES


def _peak_memory_mb() -> float:
    """The peak resident memory of this process, in MB (the units rule of `xs2_flow_activity._peak_memory_mb`)."""
    # Linux reports kilobytes, macOS bytes.
    scale = 1.0 / (1024.0 * 1024.0) if sys.platform == "darwin" else 1.0 / 1024.0
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale


def _mb(value: float) -> str:
    return f"{value / 10**6:.1f}"


def _held_per_day(n_coins: int) -> int:
    """The coins a book of the timing world holds on a day: the long and the short quintile, 40 percent of the coins
    (K1 ruling 275, a reading and not a bound)."""
    return min(n_coins, max(2, 2 * (n_coins // 5)))


def _sample_cells(total: int, n_cells: int) -> list[int]:
    """The positions of `n_cells` cells taken at an even step from the `total` cells of a family."""
    step = total // n_cells
    return list(range(0, total, step))[:n_cells]


def _declared_families(rebuilt: Rebuilt) -> list[tuple[Family, Mapping[str, Any]]]:
    """The pairing of the loader's families with the document's entries that `score_run` makes, without a store."""
    components = _components()
    document = rebuilt.document
    try:
        module_entries = list(document["modules"])
        family_entries = list(document["families"])
    except (KeyError, TypeError):
        raise _malformed() from None
    pairs: list[tuple[Family, Mapping[str, Any]]] = []
    matched: set[tuple[str, str, str]] = set()
    for module_entry in module_entries:
        module = module_entry["module"]
        try:
            families = components.families(module, xs2_signals=rebuilt.kept if module == "xs2" else None)
        except components.ComponentError as exc:
            raise _refused(module, exc) from None
        by_key = {
            (entry["module"], entry["signal"], entry["direction"]): entry
            for entry in family_entries
            if entry["module"] == module
        }
        for family in families:
            key = (family.module, family.signal, family.direction)
            if key not in by_key:
                raise StudyError(f"family differs from the declaration: {family.line_id(0)}")
            _check_entry(family, by_key[key])
            pairs.append((family, by_key[key]))
            matched.add(key)
    for entry in family_entries:
        if (entry["module"], entry["signal"], entry["direction"]) not in matched:
            raise StudyError(f"family differs from the declaration: {entry['lineId']}")
    return pairs


def _family_counts(
    store: ComponentStore, family: Family, entry: Mapping[str, Any], grid: np.ndarray, symbols: Sequence[str]
) -> tuple[int, int]:
    """`(with_figure_declared, with_figure_stored)` of one family, after the checks and the weight reads of
    `score_family` that come before its draws (`_check_entry` is made by `_declared_families`). When the two counts
    differ the function returns them at the place where `score_family` raises, so that no later refusal replaces the
    difference. It draws nothing, keeps nothing and calls neither `score_family` nor a generator."""
    components = _components()
    line_id, arm_id = family.line_id(0), family.line_id(1)
    t_len = int(len(grid))
    try:
        d0 = components.family_dailies(store, family, grid, delay=0)
        line = k1_rules.family_line(components_of(d0), t_len=t_len)
        if line is None:
            raise StudyError(f"family with-figure count differs from the declaration: {line_id}")
        try:
            declared = entry["withFigure"]
        except (KeyError, TypeError):
            raise _malformed() from None
        stored = line.with_figure
        if declared != stored:
            return declared, stored
        d1 = components.family_dailies(store, family, grid, delay=1)
        arm = k1_rules.arm_line(arm_components_of(d1), t_len=t_len, line=line)
        if arm is None:
            raise StudyError(f"arm has no figure: {arm_id}")
        if not k1_rules.figure_rule(line.tested_net):
            raise StudyError(f"line has no figure: {line_id}")
        if not k1_rules.figure_rule(arm.tested_net):
            raise StudyError(f"line has no figure: {arm_id}")
        if arm.n != line.n:
            raise StudyError(f"arm divisor differs from its line: {line_id}")
        weights0 = components.family_weights(store, family, d0, grid, symbols, delay=0, line_start=line.start)
        weights1 = components.family_weights(store, family, d1, grid, symbols, delay=1, line_start=arm.start)
        if not (weights1.line_start == arm.start == line.start):
            raise StudyError(f"arm start differs from its line start: {line_id}")
        del weights0, weights1
    except (components.ComponentError, k1_rules.RuleError) as exc:
        raise _refused(family.module, exc) from None
    return declared, stored


def _preflight_lines(rebuilt: Rebuilt) -> list[str]:
    """The `module` lines and then the `artifact` lines of the document (counts, ids and hashes only)."""
    try:
        modules = list(rebuilt.document["modules"])
        out = [
            f"module {item['module']} run {item['runId']} commit {item['commit']} config {item['configHash']}"
            for item in modules
        ]
        for item in modules:
            out.extend(
                f"artifact {item['module']} {artifact['path']} {artifact['sha256']}" for artifact in item["artifacts"]
            )
    except (KeyError, TypeError):
        raise _malformed() from None
    return out


def run_preflight(config_path: str, out_root: str, write: Callable[[str], None]) -> int:
    """Check, on the real component runs and the files as they are now, that the config and the K1 declaration hold.

    It makes the rebuild and the count checks of the registered run, opens each module's store as the run does, compares
    the with-figure count of every family with the declaration's and reads the stored weights of every family at both
    delays, keeping nothing. It prints counts, hashes, days, sizes and seconds only, through `write`. It starts no
    process, writes no file and draws nothing. Returns 1 when the rebuild refuses or a family is refused or differs.
    """
    with open(config_path, encoding="utf-8") as handle:
        config = json.load(handle)
    runner.validate_config(config)
    settings = parse_config(config)
    datasets = runner.fingerprint(config["datasets"])
    commit = runner.read_commit()
    root = Path(out_root)
    context = Context(
        config=config,
        study=LOGGED_NAME,
        commit=commit,
        config_hash=runner.config_hash(config),
        datasets=tuple(datasets),
        paths={entry["id"]: Path(entry["path"]) for entry in config["datasets"]},
        include_holdout_a=settings.include_holdout_a,
        include_lockbox=settings.include_lockbox,
        seed=int(config["seed"]),
        run_dir=root / "runs" / LOGGED_NAME / "preflight",
    )
    started = time.perf_counter()
    try:
        rebuilt = rebuild_check(context)
    except StudyError as exc:
        write(f"refused: {exc}")
        return 1
    rebuild_seconds = time.perf_counter() - started
    try:
        rows = _planned_rows(rebuilt)
        _check_parameters(rebuilt.document)
    except StudyError as exc:
        write(f"refused: {exc}")
        return 1
    try:
        header = [
            "SANDBOX, exploration, no claim. Preflight of the K1 study: counts, hashes, days and seconds, no return "
            "and no figure of a line.",
            "config declarationHash matches",
            *k1_declaration._output_lines(rebuilt.document, rebuilt.declaration_hash),
            f"kept xs2 signals {','.join(rebuilt.kept) if rebuilt.kept else 'none'}",
            *_preflight_lines(rebuilt),
            f"planned rows {len(rows)}",
        ]
        for line in header:
            write(line)
        pairs = _declared_families(rebuilt)
    except (StudyError, KeyError, TypeError) as exc:
        write(f"refused: {exc if isinstance(exc, StudyError) else _malformed()}")
        return 1
    write(f"families declared {len(pairs)}")
    failed = False
    for module_entry in rebuilt.document["modules"]:
        module = module_entry["module"]
        started = time.perf_counter()
        try:
            bound, store = _open_store(root, module_entry)
        except StudyError as exc:
            write(f"refused: {exc}")
            return 1
        opened = time.perf_counter() - started
        total = sum((bound.run_dir / path).stat().st_size for path, _ in bound.artifacts)
        write(f"bound {module} artifact_bytes {total} seconds {opened:.2f}")
        write(f"symbols {module} {len(rebuilt.symbols[module])}")
        started = time.perf_counter()
        for family, entry in pairs:
            if family.module != module:
                continue
            name = f"family {module} {family.signal} {family.direction}"
            try:
                declared, stored = _family_counts(store, family, entry, rebuilt.grid, rebuilt.symbols[module])
            except StudyError as exc:
                write(f"{name} refused: {exc}")
                failed = True
                continue
            verdict = "equal" if declared == stored else "DIFFERS"
            failed = failed or declared != stored
            write(f"{name} cells {family.n} with_figure_declared {declared} with_figure_stored {stored} {verdict}")
        write(f"families {module} seconds {time.perf_counter() - started:.2f}")
        del store
    write(
        f"rebuild seconds {rebuild_seconds:.2f} (declaration rebuilt from the real runs: the first binding of every "
        "artifact, the fingerprints, the market views, the code digest)"
    )
    return 1 if failed else 0


def largest_case() -> RunScale:
    """The families, cells, books and lines of the largest case of the registered run: the three modules with every
    declared signal of XS2 in (K1 ruling 79, charged 53)."""
    components = _components()
    families: list[Family] = []
    for module in k1_seeds.MODULES:
        families.extend(components.families(module))
    cells = sum(family.n for family in families)
    books = sum(len(names) for family in families for names in family.books) + cells
    return RunScale(
        families=len(families), cells=cells, books=books, lines=2 * len(families), charged=2 * len(families) + 1
    )


def timing_world(out: Path, n_cells: int, n_days: int, n_coins: int) -> TimingWorld:
    """Write one synthetic family of the X1 shape (a sample of the first real X1 family, its arms and its books) with
    the real X1 schemas into the empty or absent folder `out`. Every column comes from a generator keyed by
    `k1_seeds.STUDY_TIMING_SEED` and the id of the line, never from a declared seed. The weights hold no random
    value."""
    components = _components()
    limit = components.EXPECTED_N["x1"]
    if not _plain_int(n_cells) or not TIMING_MIN_CELLS <= n_cells <= limit:
        raise ValueError(f"cells must be between {TIMING_MIN_CELLS} and {limit}")
    if not _plain_int(n_days) or not TIMING_MIN_DAYS <= n_days <= REAL_DAYS:
        raise ValueError(f"days must be between {TIMING_MIN_DAYS} and {REAL_DAYS}")
    # CHOICE: the coin count is held to a plain int too (a bool or a float gives the same refusal as a small count).
    if not _plain_int(n_coins) or n_coins < TIMING_MIN_COINS:
        raise ValueError(f"coins must be at least {TIMING_MIN_COINS}")
    folder = Path(out)
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise ValueError("the folder is not empty")
    started = time.perf_counter()
    spec = components.x1
    real = components.families("x1")[0]
    picks = _sample_cells(len(real.cells), n_cells)
    family = components.Family(
        "x1",
        real.signal,
        real.direction,
        tuple(real.cells[i] for i in picks),
        tuple(real.arms[i] for i in picks),
        tuple(real.books[i] for i in picks),
    )
    grid = np.arange(_CAUSAL_DAY0, _CAUSAL_DAY0 + n_days, dtype=np.int64) * DAY_MS
    symbols = tuple(f"T{j:04d}USDT" for j in range(n_coins))
    entry: dict[str, Any] = {
        "module": family.module,
        "signal": family.signal,
        "direction": family.direction,
        "lineId": family.line_id(0),
        "armId": family.line_id(1),
        "cells": [{"id": cell, "arm": arm} for cell, arm in zip(family.cells, family.arms, strict=True)],
        "withFigure": family.n,
    }
    folder.mkdir(parents=True, exist_ok=True)
    held_per_day = _held_per_day(n_coins)
    daily_path = folder / spec.DAILY_FILE
    weights_path = folder / spec.WEIGHTS_FILE
    seed = k1_seeds.STUDY_TIMING_SEED
    schema = spec.DAILY_SCHEMA
    with pq.ParquetWriter(daily_path, schema, compression=PARQUET_COMPRESSION) as writer:
        for position, ident in enumerate([*family.cells, *family.arms]):
            first = 0 if position < family.n else 1
            stream = book.cell_rng(seed, "world|" + ident)
            gross = 0.01 * stream.standard_normal(n_days)
            cost = 0.0002 + 0.0001 * stream.random(n_days)
            funding = 0.00005 * stream.standard_normal(n_days)
            net_ex_funding = gross - cost
            full: dict[str, np.ndarray] = {
                "day": grid,
                "gross": gross,
                "cost": cost,
                "funding": funding,
                "netExFunding": net_ex_funding,
                "net": net_ex_funding - funding,
                "testedGross": gross,
                "testedNet": net_ex_funding,
                "held": np.full(n_days, held_per_day, dtype=np.int32),
            }
            rows = n_days - first
            data: dict[str, Any] = {}
            for field in schema:
                if field.name == "cell":
                    data["cell"] = pa.array([ident] * rows, pa.string())
                else:
                    data[field.name] = pa.array(full[field.name][first:], field.type)
            table = pa.table(data, schema=schema)
            writer.write_table(table, row_group_size=max(table.num_rows, 1))
    # One group per (cell, book) at delay 0, own book first, then one own-book group per arm.
    groups: list[tuple[str, str, int, int, int]] = []
    for i, cell in enumerate(family.cells):
        for b, name in enumerate(family.books[i]):
            groups.append((cell, name, b, i, 0))
    for i, arm in enumerate(family.arms):
        groups.append((arm, spec.BOOK_CELL, 0, i, 1))
    names = np.array(symbols)
    weights_schema = spec.WEIGHTS_SCHEMA
    rows_total = 0
    with pq.ParquetWriter(weights_path, weights_schema, compression=PARQUET_COMPRESSION) as writer:
        for ident, name, b, i, first in groups:
            day_index = np.repeat(np.arange(first, n_days, dtype=np.int64), held_per_day)
            k = np.tile(np.arange(held_per_day, dtype=np.int64), n_days - first)
            coin = (13 * i + 7 * day_index + 3 * b + k) % n_coins
            rows = int(day_index.shape[0])
            columns: dict[str, Any] = {
                "book": pa.repeat(pa.scalar(name, type=pa.string()), rows),
                "cell": pa.repeat(pa.scalar(ident, type=pa.string()), rows),
                "day": pa.array(grid[day_index], pa.int64()),
                "symbol": pa.array(names[coin], pa.string()),
                "weight": pa.array(np.where(k % 2 == 0, 0.05, -0.05), pa.float64()),
                "traded": pa.array(np.zeros(rows), pa.float64()),
                "cost": pa.array(np.zeros(rows), pa.float64()),
            }
            table = pa.table(columns, schema=weights_schema)
            writer.write_table(table, row_group_size=max(table.num_rows, 1))
            rows_total += rows
    return TimingWorld(
        family=family,
        entry=entry,
        grid=grid,
        symbols=symbols,
        folder=folder,
        files=(daily_path, weights_path),
        rows=rows_total,
        books=len(groups),
        file_bytes=daily_path.stat().st_size + weights_path.stat().st_size,
        seconds=time.perf_counter() - started,
    )


def timing_family(
    world: TimingWorld, store: ComponentStore, signs: np.ndarray, blocks: np.ndarray, draws: int
) -> tuple[tuple[ScoredLine, ScoredLine], dict[str, float]]:
    """The steps of `score_family` on the timing world, with the wall seconds of each phase. It draws on
    `k1_seeds.STUDY_TIMING_SEED`, read here, and never on a declared seed (XS2 ruling A120). It opens nothing and
    writes nothing.

    CHOICE (K1 ruling 274, choice 1): this repeats the steps of `score_family` and does not call it, because
    `score_family` reads the module seed. A test ties the two on equal seeds.
    """
    components = _components()
    family, entry, grid, symbols = world.family, world.entry, world.grid, world.symbols
    line_id, arm_id = family.line_id(0), family.line_id(1)
    _check_entry(family, entry)
    t_len = int(len(grid))
    phases: dict[str, float] = {}
    try:
        started = time.perf_counter()
        d0 = components.family_dailies(store, family, grid, delay=0)
        line = k1_rules.family_line(components_of(d0), t_len=t_len)
        phases["dailies0"] = time.perf_counter() - started
        if line is None or line.with_figure != entry["withFigure"]:
            raise StudyError(f"family with-figure count differs from the declaration: {line_id}")
        started = time.perf_counter()
        d1 = components.family_dailies(store, family, grid, delay=1)
        arm = k1_rules.arm_line(arm_components_of(d1), t_len=t_len, line=line)
        phases["dailies1"] = time.perf_counter() - started
        if arm is None:
            raise StudyError(f"arm has no figure: {arm_id}")
        if not k1_rules.figure_rule(line.tested_net):
            raise StudyError(f"line has no figure: {line_id}")
        if not k1_rules.figure_rule(arm.tested_net):
            raise StudyError(f"line has no figure: {arm_id}")
        if arm.n != line.n:
            raise StudyError(f"arm divisor differs from its line: {line_id}")
        started = time.perf_counter()
        weights0 = components.family_weights(store, family, d0, grid, symbols, delay=0, line_start=line.start)
        phases["weights0"] = time.perf_counter() - started
        started = time.perf_counter()
        weights1 = components.family_weights(store, family, d1, grid, symbols, delay=1, line_start=arm.start)
        phases["weights1"] = time.perf_counter() - started
        if not (weights1.line_start == arm.start == line.start):
            raise StudyError(f"arm start differs from its line start: {line_id}")
        held0, held1 = weights0.held, weights1.held
        del weights0, weights1
    except (components.ComponentError, k1_rules.RuleError) as exc:
        raise _refused(family.module, exc) from None
    started = time.perf_counter()
    seed = k1_seeds.STUDY_TIMING_SEED
    figures = []
    for one, one_id in ((line, line_id), (arm, arm_id)):
        stream = book.cell_rng(seed, one_id)
        indices = book.bootstrap_indices(len(one.tested_net), draws, stream, mean_block=x1_declaration.NULL_MEAN_BLOCK)
        figures.append(line_figures(one, indices=indices, signs=signs, blocks=blocks))
    phases["draws"] = time.perf_counter() - started
    scored0 = ScoredLine(line_id, family.module, family.signal, family.direction, 0, line, held0, figures[0])
    scored1 = ScoredLine(arm_id, family.module, family.signal, family.direction, 1, arm, held1, figures[1])
    return (scored0, scored1), phases


def project_run(
    *,
    world: TimingWorld,
    scale: RunScale,
    phases: Mapping[str, float],
    store_open: float,
    sign_matrix: float,
    artifacts: float,
    artifact_bytes: int,
    hash_rate: float,
) -> Projection:
    """The hours and the artifact bytes of the whole run, scaled from the timing sample. Pure: no clock, no file.

    A smaller sample than the real panel never lowers a figure (`max(1.0, ...)` on days and coins), the fixed costs of
    the sample are charged to every cell or book, and the draws are charged once per line. It is an ESTIMATE and never
    a bound: the binding term rests on the assumed `COMPONENT_BYTES`, and `NOT_TIMED` lists what is not covered.
    """
    n_days = len(world.grid)
    n_cells = world.family.n
    n_coins = len(world.symbols)
    days_scale = max(1.0, REAL_DAYS / n_days)
    coin_scale = max(1.0, TIMING_COINS / n_coins)
    cell_scale = scale.cells / n_cells
    book_scale = scale.books / world.books
    seconds = {
        "binding": BINDS_PER_RUN * COMPONENT_BYTES / hash_rate,
        "store_open": store_open * cell_scale,
        "dailies": (phases["dailies0"] + phases["dailies1"]) * cell_scale * days_scale,
        "weights": (phases["weights0"] + phases["weights1"]) * book_scale * days_scale * coin_scale,
        "draws": phases["draws"] / 2 * scale.lines * days_scale,
        "sign_matrix": sign_matrix * days_scale,
        "artifacts": artifacts * (scale.charged / 3) * days_scale,
    }
    total_bytes = math.ceil(artifact_bytes * days_scale * scale.charged / 3)
    return Projection(
        seconds=seconds,
        hours=sum(seconds.values()) / 3600,
        artifact_bytes=total_bytes,
        over=total_bytes > SIZE_LIMIT_BYTES,
    )


def run_timing(out: Path, n_cells: int, n_days: int, n_coins: int, write: Callable[[str], None]) -> int:
    """Build the timing world in `out`, score it with the real loader and the real draw code on the timing seed, write
    and check the artifacts of the two lines and the baseline, print the projection through `write`, and delete what it
    wrote. It reads no component run and no market. Returns 1 when the projected artifacts pass the size limit, else 0.
    A refusal of an argument is a `ValueError` (exit 2 of `main`)."""
    draws = x1_declaration.NULL_RESAMPLES
    sign_draws = x1_declaration.SIGN_DRAWS
    scale = largest_case()
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise ValueError("the folder is not empty")
    spec = _components().x1
    try:
        world = timing_world(out / "world", n_cells, n_days, n_coins)
        hashed_bytes, hashed_seconds = 0, 0.0
        for path in world.files:
            started = time.perf_counter()
            r4_data.sha256_file(path)
            hashed_seconds += time.perf_counter() - started
            hashed_bytes += path.stat().st_size
        hash_rate = hashed_bytes / max(hashed_seconds, 1e-9)
        started = time.perf_counter()
        store = _components().ComponentStore("x1", world.folder)
        store_open = time.perf_counter() - started
        started = time.perf_counter()
        signs, blocks = x1_cells.sign_matrix(world.grid, k1_seeds.STUDY_TIMING_SEED, sign_draws)
        sign_seconds = time.perf_counter() - started
        (scored0, scored1), phases = timing_family(world, store, signs, blocks, draws)
        del store
        scored = ScoredRun(
            lines=(scored0, scored1),
            baseline=ScoredBaseline(line_id=k1_seeds.BASELINE_ID, days=world.grid.copy()),
            grid=world.grid,
        )
        started = time.perf_counter()
        report = write_artifacts(scored, out / "artifacts", keep=False)
        artifact_seconds = time.perf_counter() - started
        artifact_bytes = report.file_bytes[DAILY_FILE]
        artifact_rows = report.rows[DAILY_FILE]
        peak = _peak_memory_mb()
        projection = project_run(
            world=world,
            scale=scale,
            phases=phases,
            store_open=store_open,
            sign_matrix=sign_seconds,
            artifacts=artifact_seconds,
            artifact_bytes=artifact_bytes,
            hash_rate=hash_rate,
        )
        terms = projection.seconds
        write(
            f"timing world: {world.family.n} cells and their arms of one family of the X1 shape, "
            f"{len(world.grid)} days, {len(world.symbols)} coins, {world.rows} weight rows in {world.books} books, "
            f"1 worker, seed {k1_seeds.STUDY_TIMING_SEED}, none of the declared seeds"
        )
        write(f"world build: {world.seconds:.2f} s, {_mb(world.file_bytes)} MB written (not part of the projection)")
        write(
            f"binding: {_mb(hashed_bytes)} MB hashed in {hashed_seconds:.2f} s, {_mb(hash_rate)} MB/s (the files were "
            "just written, the cache is warm, so the real rate on a cold disk is lower)"
        )
        write(f"store open: {store_open:.2f} s for {2 * world.family.n + world.books} row groups")
        write(f"sign matrix: {sign_seconds:.2f} s for {sign_draws} draws on {len(world.grid)} days")
        write(
            f"family dailies: {phases['dailies0']:.2f} s at delay 0, {phases['dailies1']:.2f} s at delay 1 "
            f"for {world.family.n} cells"
        )
        write(
            f"family weights: {phases['weights0']:.2f} s at delay 0, {phases['weights1']:.2f} s at delay 1 "
            f"for {world.books} books"
        )
        write(f"draws: {phases['draws']:.2f} s for 2 lines, {phases['draws'] / 2:.2f} s a line, {draws} resamples")
        write(
            f"artifacts: {artifact_seconds:.2f} s to write and check {artifact_rows} rows for 2 lines and the "
            f"baseline, {artifact_bytes / 10**6:.2f} MB"
        )
        write(f"peak memory: {peak:.0f} MB")
        write(
            f"largest case: {scale.families} families, {scale.cells} cells, {scale.books} books, {scale.lines} lines "
            f"and arms, charged {scale.charged}"
        )
        write(
            f"whole run terms: binding {terms['binding']:.0f} s, store open {terms['store_open']:.0f} s, "
            f"dailies {terms['dailies']:.0f} s, weights {terms['weights']:.0f} s, draws {terms['draws']:.0f} s, "
            f"sign matrix {terms['sign_matrix']:.0f} s, artifacts {terms['artifacts']:.0f} s"
        )
        write(
            f"whole run at this rate: {projection.hours:.2f} hours (binding of {COMPONENT_BYTES / 10**9:.0f} GB "
            f"assumed, {BINDS_PER_RUN} times, at the measured rate. Not timed: {NOT_TIMED}). "
            "This is an estimate and not a bound."
        )
        write(
            f"artifacts of the whole run at this rate: {projection.artifact_bytes / 10**6:.2f} MB on {REAL_DAYS} days"
        )
        verdict = "OVER" if projection.over else "UNDER"
        write(f"{verdict} the limit of {SIZE_LIMIT_BYTES // 10**9} GB on {REAL_DAYS} days (an estimate, not a bound)")
        if projection.over:
            write("STOP: the projected artifacts pass the limit. Do not start the registered run.")
        write(f"PROJECTED_TOTAL_BYTES {projection.artifact_bytes}")
        return 1 if projection.over else 0
    finally:
        for name in (spec.DAILY_FILE, spec.WEIGHTS_FILE):
            (out / "world" / name).unlink(missing_ok=True)
        for folder in (out / "world", out / "artifacts"):
            if folder.exists():
                folder.rmdir()


# 8. Command line


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.studies.k1_combinations")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--timing", action="store_true")
    parser.add_argument("--config")
    parser.add_argument("--out-root")
    parser.add_argument("--out")
    parser.add_argument("--cells", type=int, default=TIMING_CELLS)
    parser.add_argument("--days", type=int, default=REAL_DAYS)
    parser.add_argument("--coins", type=int, default=TIMING_COINS)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """`--preflight --config FILE --out-root DIR` and `--timing --out DIR`. Neither runs the registered study or writes
    a log. Exit 2 for a bad argument or input, 1 for a refusal of the preflight or a projection over the size limit."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.preflight:
            if not args.config:
                parser.error("--preflight needs --config")
            if not args.out_root:
                parser.error("--preflight needs --out-root")
            return run_preflight(args.config, args.out_root, print)
        if not args.out:
            parser.error("--timing needs --out")
        return run_timing(Path(args.out), args.cells, args.days, args.coins, print)
    except (OSError, ValueError, runner.RunnerError) as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    # `-m` runs this file as `__main__`: call the imported module so that one set of classes is in use.
    from sandbox.studies import k1_combinations

    raise SystemExit(k1_combinations.main())
