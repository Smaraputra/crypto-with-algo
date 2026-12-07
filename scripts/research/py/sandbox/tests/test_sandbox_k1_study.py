"""Tests for sandbox.studies.k1_combinations, the core of the K1 study (build brief 33f1, section 17).

SANDBOX, exploration, no claim. The fixtures of Groups A to E are hand-made files under pytest's `tmp_path`: the
daily columns are deterministic sine and cosine arrays and no generator is built by this file except the ones of the
tests that name their seed. Group F runs the real writers of the three component studies on small synthetic worlds
and reads their output with the loader of `sandbox.k1_components`.

Seeds: the only seed literals of this file are 4101 to 4108, 4111 to 4113 and 4115 (the values of section 17.4 of the
brief), beside XS2's 3101 and 3102 inside the helper `st.patch_seeds` that it imports. None of them is in
`k1_seeds.RESERVED_SEEDS` (asserted at import). No test makes a registered run. Every patch of a seed is
active from before a component run is made until the last reader call of the test (the module scoped fixture `seeds`).

The numbering follows section 17.3 of the brief. The tests T1 to T57 are `test_NN_...`, with sub-tests lettered.
Fixtures copied from `tests/test_sandbox_k1_declaration.py` are changed as section 17.2 says, and each change is marked
"K1's" where it is made.
"""

from __future__ import annotations

import ast
import concurrent.futures
import copy
import dataclasses
import functools
import hashlib
import inspect
import json
import math
import multiprocessing
import re
import subprocess
import sys
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import test_sandbox_scan_c1m as sc
import test_sandbox_scan_x1 as sx
import test_sandbox_scan_xs2 as sxs
import test_sandbox_x1_study as xt
import test_sandbox_xs2_study as st

from r4.stats import p_value
from sandbox import (
    book,
    c1m_declaration,
    calibrate_k1,
    causality,
    k1_components,
    k1_declaration,
    k1_rules,
    k1_seeds,
    runlog,
    runner,
    scan,
    scan_x1,
    x1_cells,
    x1_declaration,
    xs2_declaration,
)
from sandbox.bars import DAY_MS
from sandbox.runner import Context
from sandbox.studies import c1m_carry_positioning as c1m_study
from sandbox.studies import k1_combinations as k1
from sandbox.studies import x1_cross_section as x1_study
from sandbox.studies import xs2_flow_activity as xs2_study

# Seeds (section 17.4 of the brief)

K1_MODULE_SEED, K1_SIGN_SEED = 4101, 4102
X1_MODULE_SEED, X1_SIGN_SEED = 4103, 4104
C1M_MODULE_SEED, C1M_SIGN_SEED = 4105, 4106
X1_PERMUTATION_SEED = 4107
BOOK_CAUSAL_SEED = 4108
C1M_CAUSAL_SEED = 4111  # the C1m study also draws on this value plus one and plus two, 4112 and 4113
XS2_CAUSAL_SEED = 4115
TEST_SEEDS = (
    K1_MODULE_SEED,
    K1_SIGN_SEED,
    X1_MODULE_SEED,
    X1_SIGN_SEED,
    C1M_MODULE_SEED,
    C1M_SIGN_SEED,
    X1_PERMUTATION_SEED,
    BOOK_CAUSAL_SEED,
    C1M_CAUSAL_SEED,
    C1M_CAUSAL_SEED + 1,
    C1M_CAUSAL_SEED + 2,
    XS2_CAUSAL_SEED,
)
assert len(set(TEST_SEEDS)) == len(TEST_SEEDS)
assert not set(TEST_SEEDS) & set(k1_seeds.RESERVED_SEEDS)
for _seed in TEST_SEEDS:
    k1_seeds.refuse_reserved(_seed)

# The real causal frame of the book engine, kept before any patch (the default seed is bound when it is defined).
REAL_CAUSAL_FRAME = x1_cells.causal_frame
# The real hash function of the declaration, kept before `rewrite` patches it.
REAL_DECLARATION_HASH = k1_declaration.declaration_hash


def apply_seeds(patch: pytest.MonkeyPatch) -> None:
    """Every seed that a test of this file can reach, set to a test value, in the declarations and in the studies that
    imported them by name."""
    patch.setattr(k1_seeds, "MODULE_SEED", K1_MODULE_SEED)
    patch.setattr(k1_seeds, "SIGN_SEED", K1_SIGN_SEED)
    for owner in (x1_declaration, x1_study):
        patch.setattr(owner, "MODULE_SEED", X1_MODULE_SEED)
        patch.setattr(owner, "SIGN_SEED", X1_SIGN_SEED)
    patch.setattr(x1_study, "PERMUTATION_SEED", X1_PERMUTATION_SEED)
    patch.setattr(c1m_declaration, "MODULE_SEED", C1M_MODULE_SEED)
    patch.setattr(c1m_declaration, "SIGN_SEED", C1M_SIGN_SEED)
    patch.setattr(c1m_study, "CAUSAL_SEED", C1M_CAUSAL_SEED)
    patch.setattr(xs2_study, "CAUSAL_SEED", XS2_CAUSAL_SEED)
    st.patch_seeds(patch)  # XS2's declaration seeds, 3101 and 3102
    patch.setattr(x1_cells, "causal_frame", functools.partial(REAL_CAUSAL_FRAME, seed=BOOK_CAUSAL_SEED))


@pytest.fixture(scope="module", autouse=True)
def seeds() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        apply_seeds(patch)
        yield


@pytest.fixture(autouse=True)
def clean_state() -> Iterator[None]:
    k1._STATE.clear()
    yield
    k1._STATE.clear()


# Constants of the fixtures

MODULES = ("x1", "c1m", "xs2")
DAY0 = 18_262 * DAY_MS  # 2020-01-01 00:00 UTC
N_DAYS = 40
SHORT_DAYS = 20  # a cell with a row group that is shorter than `book.MIN_STAT_DAYS`
DRAWS = 100  # the runner's minimum number of null draws
SYMBOLS = ("AAAUSDT", "BBBUSDT", "CCCUSDT")
SIGNAL = {"x1": "ret", "c1m": "fdelta"}
KEPT_TWO = ("tbi", "clv")
STARTS = (0, 4, 9)
COLUMN_NAMES = ("gross", "cost", "funding", "net")
FINISHED = {"x1": "2026-12-03T10:00:00Z", "c1m": "2026-12-05T10:00:00Z", "xs2": "2026-12-10T03:00:00Z"}
SCAN_TIME = {"x1": "2026-12-04T05:00:00Z", "c1m": "2026-12-10T05:00:00Z", "xs2": "2026-12-11T05:00:00Z"}
COMMITS = {"x1": "1" * 40, "c1m": "2" * 40, "xs2": "3" * 40}
RUN_COMMIT = "a" * 40
COMMIT = "e" * 40  # the commit of the K1 run (the revision file the runner reads)
CODE_DIGEST = "c" * 64
MERGE_SHA = "d" * 64
HEX_A, HEX_B, HEX_C, HEX_D = "a1" * 32, "b2" * 32, "c3" * 32, "d4" * 32
MARK = {b"mark": runlog.MARK.encode("utf-8")}
STUDIES: dict[str, Any] = {"x1": x1_study, "c1m": c1m_study, "xs2": xs2_study}
REGISTRY = {"x1": "x1_cross_section", "c1m": "c1m_carry_positioning", "xs2": "xs2_flow_activity"}
LOGGED = {module: scan.STUDIES[REGISTRY[module]].logged_name for module in MODULES}
DAILY_SCHEMAS = {"x1": x1_study.DAILY_SCHEMA, "c1m": c1m_study.BOOK_DAILY_SCHEMA, "xs2": xs2_study.BOOK_DAILY_SCHEMA}
WEIGHTS_SCHEMAS = {
    "x1": x1_study.WEIGHTS_SCHEMA,
    "c1m": c1m_study.BOOK_WEIGHTS_SCHEMA,
    "xs2": xs2_study.BOOK_WEIGHTS_SCHEMA,
}
RUN_ID = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{8}")
HEX16 = re.compile(r"[0-9a-f]{16}")
DIGITS4 = re.compile(r"\d{4,}")
EXPECTED_ALL = [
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


# Fixture helpers: parquet files (K1's changes are marked)


def _grid(n: int) -> np.ndarray:
    return DAY0 + np.arange(n, dtype=np.int64) * DAY_MS


def _columns(n: int, i: int, first: int = 0) -> dict[str, Any]:
    """K1's change 1 (section 17.2): deterministic VARYING daily columns of the cell with index `i`, so that the tested
    t of every cell is a number. The identities of a book hold exactly. The columns run from day `first` to the end of
    the grid (`first` is the cell's start, one more for its arm)."""
    r = np.arange(n, dtype=np.float64)
    gross = 0.01 * np.sin(0.7 * r + i)
    cost = 0.0002 + 0.0001 * np.cos(0.3 * r + i) ** 2
    funding = 0.00005 * np.sin(0.11 * r + i)
    net_ex_funding = gross - cost
    full: dict[str, Any] = {
        "day": _grid(n),
        "gross": gross,
        "cost": cost,
        "funding": funding,
        "netExFunding": net_ex_funding,
        "net": net_ex_funding - funding,
        "testedGross": gross,
        "testedNet": net_ex_funding,
        "held": np.ones(n, dtype=np.int32),
    }
    return {name: values[first:] for name, values in full.items()}


def weight_rule(i: int, d: int, s: int) -> float:
    """Section 15.1 of build brief 33f2: the weight of the cell with world index `i` on grid day `d` in coin `s`. Zero
    on a quarter of the coin-days, else plus or minus 0.05 (consecutive cell indexes have opposite signs on one coin
    and day, so a coin that two cells hold can cancel exactly)."""
    if (i + d + s * s) % 4 == 0:
        return 0.0
    return 0.05 if (i + s) % 2 == 0 else -0.05


def _weight_rows(line: str, i: int, first: int) -> dict[str, Any]:
    """The weight rows of one row group of the own book of `line`: every day from `first - 1` (the row of the day before
    the first day stays in the file on purpose, the loader must drop it) to the end, in every coin, zero weights
    included (the loader must drop them too)."""
    grid = _grid(N_DAYS)
    days: list[int] = []
    symbols: list[str] = []
    weights: list[float] = []
    for d in range(max(first - 1, 0), N_DAYS):
        for s, symbol in enumerate(SYMBOLS):
            days.append(int(grid[d]))
            symbols.append(symbol)
            weights.append(weight_rule(i, d, s))
    n = len(days)
    return {
        "book": ["cell"] * n,
        "cell": [line] * n,
        "day": days,
        "symbol": symbols,
        "weight": weights,
        "traded": [0.0] * n,
        "cost": [0.0] * n,
    }


def _table(schema: pa.Schema, columns: dict[str, Any]) -> pa.Table:
    return pa.table({field.name: pa.array(columns[field.name], field.type) for field in schema}, schema=schema)


def _write(path: Path, schema: pa.Schema, tables: list[pa.Table]) -> None:
    with pq.ParquetWriter(path, schema.with_metadata(MARK), compression="zstd") as writer:
        for table in tables:
            writer.write_table(table)


def _daily_table(schema: pa.Schema, line: str, columns: dict[str, Any]) -> pa.Table:
    return _table(schema, {"cell": [line] * len(columns["day"]), **columns})


# Fixture helpers: families, runs, scan records


def fake_family(module: str, signal: str, direction: str, n: int) -> k1_components.Family:
    """K1's change 3: a REAL `Family` (the loader's `family_weights` reads `family.books`), each cell with its own book
    only (the name of the own book is "cell", `k1_components._OWN_BOOK`)."""
    cells = tuple(f"{module}-{signal}-{direction}-c{i:03d}" for i in range(n))
    return k1_components.Family(
        module, signal, direction, cells, tuple(f"{cell}-d1" for cell in cells), tuple(("cell",) for _ in cells)
    )


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def scan_record(
    rows: list[tuple[str, str]], qualifying: list[str], *, study: str, run_id: str, config_hash: str, time: str
) -> dict[str, Any]:
    return {
        "study": study,
        "runId": run_id,
        "configHash": config_hash,
        "time": time,
        "cells": [{"recordId": record_id, "status": status} for record_id, status in rows],
        "qualifying": [{"recordId": record_id} for record_id in qualifying],
    }


def write_scan(
    path: Path,
    rows: list[tuple[str, str]],
    qualifying: list[str],
    *,
    study: str,
    run_id: str,
    config_hash: str,
    time: str,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    record = scan_record(rows, qualifying, study=study, run_id=run_id, config_hash=config_hash, time=time)
    path.write_text(json.dumps(record), encoding="utf-8")


def write_run(
    tmp_path: Path,
    out_root: Path,
    module: str,
    run_id: str,
    *,
    cells: list[str],
    daily: list[tuple[str, dict[str, Any]]],
    finished: str,
    declaration: dict[str, Any],
    weights: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """A hand-made run that the real functions accept: the run log lines, `config.json`, real parquet files with the
    module's schemas, the other artifacts as a few bytes, and `result.json`. K1's change 2: the daily row groups come
    as a list of `(line id, columns)`, so that a delay-1 arm has its own row group. Build brief 33f2, section 15.1: with
    `weights` given the weights file holds one row group per entry (the columns of the weights schema, one value of
    `cell` and of `book` in each), and with None it is empty as before."""
    study = STUDIES[module]
    logged = LOGGED[module]
    data_file = tmp_path / f"data-{module}-{run_id}.bin"
    data_file.write_bytes(f"dataset of {module} {run_id}".encode())
    dataset = {"id": f"pull-{module}", "path": str(data_file), "kind": "file"}
    declaration_path = tmp_path / f"declaration-{module}-{run_id}.json"
    declaration_text = json.dumps(declaration, sort_keys=True, separators=(",", ":"))
    declaration_path.write_text(declaration_text, encoding="utf-8")
    declaration_sha = _sha(declaration_text.encode("utf-8"))
    config = {
        "include_holdout_a": False,
        "include_lockbox": False,
        "seed": 0,
        "datasets": [dataset],
        "declarationHash": declaration_sha,
    }
    config_hash = runner.config_hash(config)
    run_dir = out_root / "runs" / logged / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")
    daily_schema = DAILY_SCHEMAS[module]
    _write(
        run_dir / study.DAILY_FILE,
        daily_schema,
        [_daily_table(daily_schema, line, columns) for line, columns in daily],
    )
    weight_tables = [] if weights is None else [_table(WEIGHTS_SCHEMAS[module], columns) for columns in weights]
    _write(run_dir / study.WEIGHTS_FILE, WEIGHTS_SCHEMAS[module], weight_tables)
    for name in study.ARTIFACT_FILES:
        if name not in (study.DAILY_FILE, study.WEIGHTS_FILE):
            (run_dir / name).write_bytes(f"{module}/{run_id}/{name}".encode())
    fingerprint = _sha(data_file.read_bytes())
    rows = [
        {
            "study": logged,
            "runId": run_id,
            "recordId": cell,
            "status": "ok",
            "kind": "trial",
            "commit": RUN_COMMIT,
            "configHash": config_hash,
            "finished": finished,
            "datasets": [{"id": dataset["id"], "sha256": fingerprint}],
        }
        for cell in cells
    ]
    intent = {
        "study": logged,
        "runId": run_id,
        "planned": [{"kind": "trial", "recordId": cell, "configurations": 1} for cell in cells],
    }
    with (out_root / "runs.jsonl").open("a", encoding="utf-8") as handle:
        handle.write("".join(json.dumps(row) + "\n" for row in rows))
    with (out_root / "intents.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(intent) + "\n")
    artifacts = [{"path": name, "sha256": _sha((run_dir / name).read_bytes())} for name in study.ARTIFACT_FILES]
    result = {"runId": run_id, "rows": rows, "artifacts": artifacts}
    (run_dir / "result.json").write_text(json.dumps(result), encoding="utf-8")
    return {
        "run_id": run_id,
        "run_dir": run_dir,
        "config": config,
        "config_hash": config_hash,
        "declaration_path": declaration_path,
        "rows": rows,
        "artifacts": artifacts,
    }


def default_declaration(module: str, kept: Sequence[str]) -> dict[str, Any]:
    """The mapping of a module declaration of record, with the three keys the K1 declaration reads. K1's change: the
    kept signals of XS2 are a parameter (the 33e file has the fixed pair)."""
    common = {
        "codeDigest": HEX_A,
        "exclusion": {"classesSha256": HEX_B, "exchangeInfoSha256": HEX_C},
        "fingerprints": {"um-1d": HEX_D, "um-funding": HEX_A},
    }
    if module != "xs2":
        return {"module": module, **common}
    body: dict[str, Any] = {key: {} for key in xs2_declaration._DECLARATION_KEYS}
    body.update(common)
    body["study"] = xs2_declaration.STUDY_ID
    body["axes"] = {"keptSignals": list(kept)}
    return body


@dataclasses.dataclass
class World:
    out: Path
    families: dict[str, tuple[k1_components.Family, ...]]
    info: dict[str, dict[str, Any]]
    runs: dict[str, str]
    commits: dict[str, str]
    declarations: dict[str, Path]
    index: dict[str, int]  # the index `i` of each delay-0 cell id (the cell's columns are `_columns(N_DAYS, i, ...)`)
    starts: dict[str, int]  # the first day of each delay-0 cell id; its arm starts one day later


def make_world(
    tmp_path: Path,
    *,
    kept: Sequence[str] = (),
    starts: Sequence[int] = STARTS,
    figureless: Sequence[str] = (),
    short_cells: Sequence[str] = (),
    arms: bool = True,
    statuses: dict[str, str] | None = None,
    declarations: dict[str, dict[str, Any]] | None = None,
    weights: bool = False,
) -> World:
    """K1's changes 2 and 3 and the `kept` parameter: three cells per family at the given starts, a row group for the
    delay-0 cell and one for its arm (from one day later), `figureless` cells with no row group at all, `short_cells`
    whose row groups are shorter than `book.MIN_STAT_DAYS`, and `arms=False` for a world whose arms have no row
    group. With `weights=True` every row group of a cell or an arm also has a weight row group of its own book by the
    rule `weight_rule` (an arm uses the index of its cell)."""
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    n = len(starts)
    families: dict[str, tuple[k1_components.Family, ...]] = {
        module: tuple(fake_family(module, SIGNAL[module], direction, n) for direction in k1_seeds.DIRECTIONS)
        for module in ("x1", "c1m")
    }
    if kept:
        families["xs2"] = tuple(
            fake_family("xs2", signal, direction, n) for signal in kept for direction in k1_seeds.DIRECTIONS
        )
    index: dict[str, int] = {}
    first_day: dict[str, int] = {}
    info: dict[str, dict[str, Any]] = {}
    counter = 0
    for module, module_families in families.items():
        daily: list[tuple[str, dict[str, Any]]] = []
        weight_groups: list[dict[str, Any]] = []
        cells = [cell for family in module_families for cell in family.cells]
        for family in module_families:
            for position, (cell, arm) in enumerate(zip(family.cells, family.arms, strict=True)):
                index[cell] = counter
                start = N_DAYS - SHORT_DAYS if cell in short_cells else starts[position]
                first_day[cell] = start
                if cell not in figureless:
                    daily.append((cell, _columns(N_DAYS, counter, first=start)))
                    if weights:
                        weight_groups.append(_weight_rows(cell, counter, start))
                    if arms:
                        daily.append((arm, _columns(N_DAYS, counter, first=start + 1)))
                        if weights:
                            weight_groups.append(_weight_rows(arm, counter, start + 1))
                counter += 1
        run_cells = sorted(scan.STUDIES[REGISTRY["xs2"]].charged_ids) if module == "xs2" else cells
        record = write_run(
            tmp_path,
            out,
            module,
            f"run-{module}",
            cells=run_cells,
            daily=daily,
            finished=FINISHED[module],
            declaration=(declarations or {}).get(module, default_declaration(module, kept)),
            weights=weight_groups if weights else None,
        )
        record["scan_rows"] = [(cell, (statuses or {}).get(cell, "ineligible")) for cell in cells]
        record["scan_time"] = SCAN_TIME[module]
        record["scan_path"] = out / "scans" / REGISTRY[module] / "scan.json"
        info[module] = record
        write_scan(
            record["scan_path"],
            record["scan_rows"],
            [],
            study=REGISTRY[module],
            run_id=record["run_id"],
            config_hash=record["config_hash"],
            time=record["scan_time"],
        )
    return World(
        out=out,
        families=families,
        info=info,
        runs={module: info[module]["run_id"] for module in info},
        commits={module: COMMITS[module] for module in info},
        declarations={module: info[module]["declaration_path"] for module in info},
        index=index,
        starts=first_day,
    )


def _stub_grid(module: str, config: dict[str, Any], row0: Any) -> np.ndarray:
    return _grid(N_DAYS)


def _stub_view(module: str, config: dict[str, Any], row0: Any) -> tuple[np.ndarray, tuple[str, ...]]:
    """The study's `_market_view` on the world: the day grid of the world and a non-empty tuple of symbols."""
    return _grid(N_DAYS), SYMBOLS


def patch_world(monkeypatch: pytest.MonkeyPatch, world: World, *, min_figures: int | None = 2) -> None:
    """Families of 3 cells instead of 280, the keys that go with them, and a MIN_FIGURES the families can meet."""

    def fake_keys(xs2_signals: Any = ()) -> tuple[tuple[str, str, str], ...]:
        keys = [(module, SIGNAL[module], direction) for module in ("x1", "c1m") for direction in ("mom", "rev")]
        keys += [("xs2", signal, direction) for signal in xs2_signals for direction in ("mom", "rev")]
        return tuple(keys)

    kept = tuple(dict.fromkeys(family.signal for family in world.families.get("xs2", ())))

    def fake_families(module: str, *, xs2_signals: Any = None) -> tuple[k1_components.Family, ...]:
        # The study and the declaration hand the kept signals for XS2 and nothing for the other modules.
        if module == "xs2":
            assert xs2_signals is not None and tuple(xs2_signals) == kept, xs2_signals
        else:
            assert xs2_signals is None, (module, xs2_signals)
        return world.families[module]

    monkeypatch.setattr(k1_declaration, "family_keys", fake_keys)
    monkeypatch.setattr(k1_components, "families", fake_families)
    if min_figures is not None:
        monkeypatch.setattr(k1_declaration, "MIN_FIGURES", min_figures)


def build(world: World, **over: Any) -> k1_declaration.Declaration:
    kwargs: dict[str, Any] = {
        "code_digest": CODE_DIGEST,
        "calibration_merge_sha256": MERGE_SHA,
        "sealed_reads_spent": 0,
        "owner_declines": 0,
        "grid_of": _stub_grid,
    }
    kwargs.update(over)
    return k1_declaration.build_declaration(world.out, world.runs, world.commits, world.declarations, **kwargs)


# The K1 environment: a world, its K1 declaration, a config and a context


@dataclasses.dataclass
class Env:
    root: Path
    world: World
    out: Path
    k1_path: Path
    document: dict[str, Any]
    declaration_hash: str
    config: dict[str, Any]
    context: Context
    kept: tuple[str, ...]


def make_config(world: World, k1_path: Path, declaration_hash: str) -> dict[str, Any]:
    datasets = [{"id": k1.K1_DECLARATION_ID, "path": str(k1_path), "kind": "file"}]
    datasets += [
        {"id": k1.MODULE_DECLARATION_IDS[module], "path": str(world.declarations[module]), "kind": "file"}
        for module in world.runs
    ]
    return {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": k1_seeds.MODULE_SEED,
        "datasets": datasets,
        "declarationHash": declaration_hash,
    }


def make_context(config: dict[str, Any], out: Path) -> Context:
    """The runner's `Context` of a K1 run below `out`: `run_dir` is `<out>/runs/<study>/<run id>`, so the out root is
    `run_dir.parents[2]`."""
    return Context(
        config=copy.deepcopy(config),
        study=k1.LOGGED_NAME,
        commit=COMMIT,
        config_hash=runner.config_hash(config),
        datasets=(),
        paths={entry["id"]: Path(entry["path"]) for entry in config["datasets"]},
        include_holdout_a=True,
        include_lockbox=True,
        seed=int(config["seed"]),
        run_dir=out / "runs" / k1.LOGGED_NAME / "20261206T120000Z-0a1b2c3d",
    )


def make_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, kept: Sequence[str] = (), min_figures: int | None = 2, **kw: Any
) -> Env:
    """A world, its K1 declaration written to a file, the config that names it and the context. The draw counts are
    patched BEFORE the declaration is built (it records them), the study's `_market_view` and `code_digest` are patched
    (K1's change 4 and 6). A test that makes several environments gets the real hash function back each time
    (`rewrite` patches it)."""
    monkeypatch.setattr(k1_declaration, "declaration_hash", REAL_DECLARATION_HASH)
    monkeypatch.setattr(x1_declaration, "NULL_RESAMPLES", DRAWS)
    monkeypatch.setattr(x1_declaration, "SIGN_DRAWS", DRAWS)
    world = make_world(tmp_path, kept=kept, **kw)
    patch_world(monkeypatch, world, min_figures=min_figures)
    monkeypatch.setattr(k1, "_market_view", _stub_view)
    monkeypatch.setattr(k1, "code_digest", lambda: CODE_DIGEST)
    declaration = build(world)
    text = k1_declaration.declaration_json(declaration)
    k1_path = tmp_path / "k1-declaration.json"
    k1_path.write_text(text, encoding="utf-8")
    sha = k1_declaration.declaration_hash(declaration)
    assert sha == _sha(text.encode("utf-8"))
    config = make_config(world, k1_path, sha)
    return Env(
        root=tmp_path,
        world=world,
        out=world.out,
        k1_path=k1_path,
        document=json.loads(text),
        declaration_hash=sha,
        config=config,
        context=make_context(config, world.out),
        kept=tuple(kept),
    )


def rewrite(
    env: Env, monkeypatch: pytest.MonkeyPatch, mutate: Callable[[dict[str, Any]], None], name: str = "k1-changed.json"
) -> Env:
    """A copy of the environment whose K1 declaration file holds a changed document, with its own hash in the config.
    The study's rebuild is made to pass by patching `k1_declaration.declaration_hash` to return that hash (the rebuild
    gives the unchanged document's hash otherwise), so that the tests reach the checks after the rebuild."""
    document = copy.deepcopy(env.document)
    mutate(document)
    text = json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False)
    path = env.root / name
    path.write_text(text, encoding="utf-8")
    sha = _sha(text.encode("utf-8"))
    monkeypatch.setattr(k1_declaration, "declaration_hash", lambda _declaration: sha)
    config = copy.deepcopy(env.config)
    for entry in config["datasets"]:
        if entry["id"] == k1.K1_DECLARATION_ID:
            entry["path"] = str(path)
    config["declarationHash"] = sha
    return dataclasses.replace(
        env, k1_path=path, document=document, declaration_hash=sha, config=config, context=make_context(config, env.out)
    )


def check_plain(text: str, root: Path) -> None:
    """T26's check: after the run ids and the paths of the test's folder are removed, a message holds no 16 hex
    characters in a row and no digit run of 4 or more."""
    cleaned = RUN_ID.sub("", text.replace(str(root), ""))
    assert HEX16.search(cleaned) is None, text
    assert DIGITS4.search(cleaned) is None, text


def refused(
    call: Callable[..., object],
    *args: Any,
    root: Path,
    match: str | None = None,
    error: type[Exception] = k1.StudyError,
    **kwargs: Any,
) -> str:
    """The text of the error that the call must raise, checked for T26 and for the wording `match`."""
    with pytest.raises(error) as info:
        call(*args, **kwargs)
    text = str(info.value)
    check_plain(text, root)
    if match is not None:
        assert re.search(match, text) is not None, text
    return text


def synthetic_components(
    starts: Sequence[int | None], *, delay: int = 0, first_index: int = 0
) -> list[k1_rules.Component | None]:
    """Components built from the same `_columns` as the world, without any file (a start of None is a cell with no
    figure). Cell `j` has the index `first_index + j`."""
    out: list[k1_rules.Component | None] = []
    for j, start in enumerate(starts):
        if start is None:
            out.append(None)
            continue
        first = start + delay
        cols = _columns(N_DAYS, first_index + j, first=first)
        out.append(
            k1_rules.Component(
                start=first,
                gross=cols["gross"],
                cost=cols["cost"],
                funding=cols["funding"],
                net_ex_funding=cols["netExFunding"],
                net=cols["net"],
                tested_gross=cols["testedGross"],
                tested_net=cols["testedNet"],
            )
        )
    return out


def hand_line(world: World, cells: Sequence[str], *, delay: int = 0, skip: Sequence[str] = ()) -> tuple[int, dict]:
    """The family line by hand, with numpy only: each present cell's columns added onto zeros on its own days, in the
    declared order, and the sum divided ONCE by the number of declared cells. Returns the line start and the columns."""
    present = [cell for cell in cells if cell not in skip]
    line_start = min(world.starts[cell] for cell in present)
    acc = {name: np.zeros(N_DAYS - line_start) for name in COLUMN_NAMES}
    for cell in present:
        first = world.starts[cell] + delay
        cols = _columns(N_DAYS, world.index[cell], first=first)
        for name in COLUMN_NAMES:
            acc[name][first - line_start :] += cols[name]
    return line_start, {name: values / len(cells) for name, values in acc.items()}


def hand_held(
    world: World, cells: Sequence[str], *, delay: int, line_start: int, skip: Sequence[str] = ()
) -> np.ndarray:
    """Build brief 33f2, section 15.1: the held count of a family by hand, for the days from `line_start` on. A coin is
    held on a day when the sum of the rule's weights of the present cells (in the declared order, those with no stored
    entry in `skip` add nothing) divided by the number of declared cells is not zero. A cell contributes from its own
    first day (`start + delay`). The sums are exact: the weights are 0.0 and plus or minus 0.05."""
    out = np.zeros(N_DAYS - line_start, dtype=np.int64)
    for d in range(line_start, N_DAYS):
        count = 0
        for s in range(len(SYMBOLS)):
            total = 0.0
            for cell in cells:
                if cell in skip or d < world.starts[cell] + delay:
                    continue
                total += weight_rule(world.index[cell], d, s)
            if total / len(cells) != 0.0:
                count += 1
        out[d - line_start] = count
    return out


def sign_pair(rebuilt: k1.Rebuilt) -> tuple[np.ndarray, np.ndarray]:
    return x1_cells.sign_matrix(rebuilt.grid, k1_seeds.SIGN_SEED, DRAWS)


def scored_env(env: Env) -> tuple[k1.Rebuilt, k1.ScoredRun]:
    rebuilt = k1.rebuild_check(env.context)
    return rebuilt, k1.score_run(env.context, rebuilt)


def boom(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("this call must not happen")


def good_config() -> dict[str, Any]:
    ids = (k1.K1_DECLARATION_ID, k1.MODULE_DECLARATION_IDS["x1"], k1.MODULE_DECLARATION_IDS["c1m"])
    return {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": k1_seeds.MODULE_SEED,
        "datasets": [{"id": name, "path": f"/{name}.json", "kind": "file"} for name in ids],
        "declarationHash": HEX_A,
    }


def package_dir() -> Path:
    return Path(k1_declaration.__file__).resolve().parents[1]


def run_python(code: str) -> subprocess.CompletedProcess[str]:
    """A fresh interpreter in the folder that holds the package, WITHOUT `-I` (it leaves the current folder off
    `sys.path`, and the package is found only through it)."""
    return subprocess.run(
        [sys.executable, "-c", code], cwd=package_dir(), capture_output=True, text=True, check=False, timeout=300
    )


# Group A: imports and API


@pytest.mark.parametrize(
    "code",
    [
        "import sys; import sandbox.studies.k1_combinations; "
        "assert 'sandbox.k1_components' not in sys.modules; assert 'sandbox.scan' not in sys.modules",
        "import sandbox.scan; import sandbox.studies.k1_combinations",
        "import sandbox.studies.k1_combinations; import sandbox.k1_components",
    ],
)
def test_01_the_module_imports_in_any_order_in_a_fresh_interpreter(code: str) -> None:
    done = run_python(code)
    assert done.returncode == 0, done.stderr.strip().splitlines()[-1:]


def test_02_all_lists_exactly_the_public_names() -> None:
    assert k1.__all__ == EXPECTED_ALL
    for name in EXPECTED_ALL:
        assert hasattr(k1, name), name


def test_03_the_logged_name_is_the_module_s_own_and_the_study_id_is_the_declaration_s() -> None:
    assert k1.LOGGED_NAME == "sandbox.studies." + Path(k1.__file__).stem
    assert k1.STUDY_ID == k1_declaration.STUDY_ID
    assert k1.ARTIFACTS_BUILT is True


FORBIDDEN = {"k1_components", "scan", "scan_x1", "scan_c1m", "scan_xs2"}


def _import_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    if isinstance(node, ast.Import):
        for alias in node.names:
            names.update(alias.name.split("."))
    elif isinstance(node, ast.ImportFrom):
        names.update((node.module or "").split("."))
        names.update(alias.name for alias in node.names)
    return names


def test_04_the_module_has_no_top_level_import_of_the_scan_or_the_loader() -> None:
    tree = ast.parse(Path(k1.__file__).read_text(encoding="utf-8"))
    top: list[ast.AST] = []
    for node in tree.body:
        if isinstance(node, ast.If):
            # The block `if TYPE_CHECKING:` is allowed. Any other module-level `if` is read like the module body.
            is_checking = isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING"
            if not is_checking:
                top.extend(ast.walk(node))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            top.append(node)
    for node in top:
        assert not (_import_names(node) & FORBIDDEN), ast.dump(node)
    # Inside a function there is no import statement at all: the on-use helpers go through `importlib`.
    for function in (n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        for inner in ast.walk(function):
            assert not isinstance(inner, (ast.Import, ast.ImportFrom)), function.name
    constant_imports = {
        function.name
        for function in ast.walk(tree)
        if isinstance(function, ast.FunctionDef)
        for call in ast.walk(function)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "import_module"
        and call.args
        and isinstance(call.args[0], ast.Constant)
    }
    assert constant_imports == {"_components", "_scan"}


# Group B: config


def test_05_a_good_config_parses_and_settings_hold_the_hash_and_the_flags() -> None:
    settings = k1.parse_config(good_config())
    assert isinstance(settings, k1.Settings)
    assert settings.declaration_hash == HEX_A and settings.include_holdout_a and settings.include_lockbox
    with_xs2 = good_config()
    with_xs2["datasets"].append({"id": k1.MODULE_DECLARATION_IDS["xs2"], "path": "/xs2.json", "kind": "file"})
    assert k1.parse_config(with_xs2) == settings
    with pytest.raises(dataclasses.FrozenInstanceError):
        settings.declaration_hash = HEX_B  # type: ignore[misc]


def test_06_a_config_that_is_not_a_mapping_is_refused(tmp_path: Path) -> None:
    for value in ([], "config", None, 4101):
        refused(k1.parse_config, value, root=tmp_path, error=k1.ConfigError, match="config must be a mapping")


@pytest.mark.parametrize("key", k1.CONFIG_KEYS)
def test_07_a_missing_key_is_refused_by_name(key: str, tmp_path: Path) -> None:
    config = good_config()
    del config[key]
    refused(k1.parse_config, config, root=tmp_path, error=k1.ConfigError, match=f"config key missing: {key}$")


def test_08_an_unknown_key_is_refused_by_name(tmp_path: Path) -> None:
    config = good_config()
    config["workers"] = 2
    refused(k1.parse_config, config, root=tmp_path, error=k1.ConfigError, match="unknown config key: workers$")
    # CHOICE: when several keys are unknown the message names all of them, sorted and joined by a comma.
    config["draws"] = 5
    refused(k1.parse_config, config, root=tmp_path, error=k1.ConfigError, match="unknown config key: draws, workers$")


@pytest.mark.parametrize("flag", ["include_holdout_a", "include_lockbox"])
@pytest.mark.parametrize("value", [False, 1, "true", None])
def test_09_both_flags_must_be_true(flag: str, value: Any, tmp_path: Path) -> None:
    config = good_config()
    config[flag] = value
    refused(k1.parse_config, config, root=tmp_path, error=k1.ConfigError, match=f"{flag} must be true")


# CHOICE: the brief's T15 reads "checks `seed` is refused for a bool", but the seed is item 5 of section 6.2, so with
# one test per item in the order of the module's refusals it is test 10 here (the other items keep their order).
def test_10_the_seed_must_be_the_declared_module_seed_read_at_call_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for bad in (True, K1_MODULE_SEED + 1, float(K1_MODULE_SEED), str(K1_MODULE_SEED), K1_SIGN_SEED):
        config = good_config()
        config["seed"] = bad
        refused(k1.parse_config, config, root=tmp_path, error=k1.ConfigError, match="seed is not the declared module")
    assert k1.parse_config(good_config()).declaration_hash == HEX_A
    # The module seed is read when the function is called: a config built on the old value is refused after a patch.
    old = good_config()
    monkeypatch.setattr(k1_seeds, "MODULE_SEED", K1_SIGN_SEED)
    refused(k1.parse_config, old, root=tmp_path, error=k1.ConfigError, match="seed is not the declared module")
    assert k1.parse_config(good_config()).declaration_hash == HEX_A


@pytest.mark.parametrize("value", [HEX_A.upper(), HEX_A[:-1], HEX_A + "a", 12, None, "g" * 64])
def test_11_the_declaration_hash_must_be_64_lowercase_hex(value: Any, tmp_path: Path) -> None:
    config = good_config()
    config["declarationHash"] = value
    refused(k1.parse_config, config, root=tmp_path, error=k1.ConfigError, match="declarationHash must be 64 lowercase")


def test_12_the_datasets_must_be_a_list_of_id_path_kind_entries(tmp_path: Path) -> None:
    good = good_config()["datasets"]
    cases: list[Any] = [
        "datasets",
        tuple(good),
        [*good, "entry"],
        [*good, {"id": "a", "path": "/a"}],
        [*good, {"id": "a", "path": "/a", "kind": "file", "extra": "x"}],
        [*good, {"id": "a", "path": 5, "kind": "file"}],
    ]
    for datasets in cases:
        config = good_config()
        config["datasets"] = datasets
        refused(
            k1.parse_config, config, root=tmp_path, error=k1.ConfigError, match="datasets must be a list of id, path"
        )


def test_13_a_dataset_kind_other_than_file_is_refused_by_id(tmp_path: Path) -> None:
    for kind in ("dir", "export", "sums"):
        config = good_config()
        config["datasets"][1]["kind"] = kind
        refused(
            k1.parse_config,
            config,
            root=tmp_path,
            error=k1.ConfigError,
            match=f"dataset kind must be file: {k1.MODULE_DECLARATION_IDS['x1']}$",
        )


def test_14_dataset_ids_must_be_unique(tmp_path: Path) -> None:
    config = good_config()
    config["datasets"].append(dict(config["datasets"][0]))
    refused(k1.parse_config, config, root=tmp_path, error=k1.ConfigError, match="dataset ids must be unique")


def test_15_an_unknown_dataset_id_is_refused_by_name(tmp_path: Path) -> None:
    config = good_config()
    config["datasets"].append({"id": "other", "path": "/other.json", "kind": "file"})
    refused(k1.parse_config, config, root=tmp_path, error=k1.ConfigError, match="unknown dataset id: other$")


def test_16_a_missing_declaration_dataset_is_refused_by_name_in_the_order_of_the_ids(tmp_path: Path) -> None:
    for name in (k1.K1_DECLARATION_ID, k1.MODULE_DECLARATION_IDS["x1"], k1.MODULE_DECLARATION_IDS["c1m"]):
        config = good_config()
        config["datasets"] = [entry for entry in config["datasets"] if entry["id"] != name]
        refused(k1.parse_config, config, root=tmp_path, error=k1.ConfigError, match=f"dataset missing: {name}$")
    # With all three missing the K1 declaration is named first.
    config = good_config()
    config["datasets"] = [{"id": k1.MODULE_DECLARATION_IDS["xs2"], "path": "/xs2.json", "kind": "file"}]
    refused(
        k1.parse_config, config, root=tmp_path, error=k1.ConfigError, match=f"dataset missing: {k1.K1_DECLARATION_ID}$"
    )


def test_17_the_config_hash_ignores_dataset_paths_and_follows_the_declaration_hash() -> None:
    first = good_config()
    second = good_config()
    for entry in second["datasets"]:
        entry["path"] = "/elsewhere/" + entry["id"]
    assert runner.config_hash(first) == runner.config_hash(second)
    third = good_config()
    third["declarationHash"] = HEX_B
    assert runner.config_hash(first) != runner.config_hash(third)


def test_18_no_config_key_names_a_worker_a_draw_count_or_another_seed() -> None:
    assert set(k1.CONFIG_KEYS) == {"include_holdout_a", "include_lockbox", "seed", "datasets", "declarationHash"}
    for key in k1.CONFIG_KEYS:
        assert not any(word in key for word in ("worker", "draw", "resample", "sign"))


# Group C: the rebuild check


@pytest.mark.parametrize("kept", [(), KEPT_TWO])
def test_19_the_same_inputs_give_the_same_hash_and_the_world_s_grid(
    kept: tuple[str, ...], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path, monkeypatch, kept=kept)
    rebuilt = k1.rebuild_check(env.context)
    assert isinstance(rebuilt, k1.Rebuilt)
    assert rebuilt.declaration_hash == env.declaration_hash
    assert np.array_equal(rebuilt.grid, _grid(N_DAYS)) and rebuilt.grid.dtype == np.int64
    assert rebuilt.kept == kept
    assert set(rebuilt.symbols) == set(env.world.runs)
    assert all(symbols == SYMBOLS for symbols in rebuilt.symbols.values())
    assert rebuilt.document == env.document


def test_20_run_refuses_first_when_the_guard_is_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(k1_components, "bind_run", boom)  # nothing may be bound before the guard
    env.context.run_dir.mkdir(parents=True)
    monkeypatch.setattr(k1, "ARTIFACTS_BUILT", False)
    assert k1.ARTIFACTS_BUILT is False
    refused(k1.run, env.context, [], root=tmp_path, match="artifact writers are not built$")
    assert list(env.context.run_dir.iterdir()) == []


def test_21_a_changed_input_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = make_env(tmp_path / "a", monkeypatch) if (tmp_path / "a").mkdir() is None else None
    assert env is not None
    study = x1_study
    artifact = next(name for name in study.ARTIFACT_FILES if name not in (study.DAILY_FILE, study.WEIGHTS_FILE))
    path = env.world.info["x1"]["run_dir"] / artifact
    path.write_bytes(path.read_bytes() + b"x")
    refused(k1.rebuild_check, env.context, root=tmp_path, match="^x1: ")
    other = (tmp_path / "b").mkdir() or tmp_path / "b"
    second = make_env(other, monkeypatch)
    declaration = second.world.declarations["x1"]
    declaration.write_text(declaration.read_text(encoding="utf-8") + " ", encoding="utf-8")
    refused(k1.rebuild_check, second.context, root=tmp_path, match="^x1: .*module declaration file differs")


def test_22_a_wrong_declaration_hash_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = make_env(tmp_path, monkeypatch)
    config = copy.deepcopy(env.config)
    config["declarationHash"] = HEX_A
    context = make_context(config, env.out)
    refused(k1.rebuild_check, context, root=tmp_path, match="declaration file hash differs from declarationHash$")
    config["datasets"][0]["path"] = str(tmp_path / "missing.json")
    refused(
        k1.rebuild_check,
        make_context(config, env.out),
        root=tmp_path,
        match="declaration file cannot be read$",
    )


def test_23_a_dataset_set_that_does_not_match_the_document_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out_env = make_env(tmp_path / "out-case", monkeypatch) if (tmp_path / "out-case").mkdir() is None else None
    assert out_env is not None
    # XS2 is out of the document, but its declaration file is in the config.
    config = copy.deepcopy(out_env.config)
    config["datasets"].append(
        {"id": k1.MODULE_DECLARATION_IDS["xs2"], "path": str(out_env.world.declarations["x1"]), "kind": "file"}
    )
    refused(
        k1.rebuild_check,
        make_context(config, out_env.out),
        root=tmp_path,
        match="module declaration datasets do not match the declaration$",
    )
    in_dir = tmp_path / "in-case"
    in_dir.mkdir()
    in_env = make_env(in_dir, monkeypatch, kept=KEPT_TWO)
    # XS2 is in the document, but its declaration file is not in the config.
    config = copy.deepcopy(in_env.config)
    config["datasets"] = [e for e in config["datasets"] if e["id"] != k1.MODULE_DECLARATION_IDS["xs2"]]
    refused(
        k1.rebuild_check,
        make_context(config, in_env.out),
        root=tmp_path,
        match="module declaration datasets do not match the declaration$",
    )


def test_24_the_code_digest_is_checked_before_anything_is_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path, monkeypatch)
    # With the digest of the world the rebuild gives the same hash.
    assert k1.rebuild_check(env.context).declaration_hash == env.declaration_hash
    # With another digest it is refused, and no run is bound first.
    monkeypatch.setattr(k1, "code_digest", lambda: "e" * 64)
    monkeypatch.setattr(k1_components, "bind_run", boom)
    refused(k1.rebuild_check, env.context, root=tmp_path, match="code digest of the run differs from the declaration$")


def test_24b_the_calibration_merge_hash_is_given_in_and_copied_from_the_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path, monkeypatch)
    other = build(env.world, calibration_merge_sha256=HEX_B)
    text = k1_declaration.declaration_json(other)
    path = tmp_path / "k1-other-merge.json"
    path.write_text(text, encoding="utf-8")
    sha = k1_declaration.declaration_hash(other)
    assert sha != env.declaration_hash
    config = copy.deepcopy(env.config)
    config["datasets"][0]["path"] = str(path)
    config["declarationHash"] = sha
    rebuilt = k1.rebuild_check(make_context(config, env.out))
    assert rebuilt.declaration_hash == sha
    assert rebuilt.document["calibration"]["mergeSha256GivenIn"] == HEX_B


def test_25_a_day_grid_other_than_the_declared_one_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(k1, "_market_view", lambda module, config, row0: (_grid(N_DAYS) + DAY_MS, SYMBOLS))
    text = refused(
        k1.rebuild_check, env.context, root=tmp_path, match="^rebuilt declaration hash differs from declarationHash$"
    )
    # The document holds the grid's hash, so the rebuild stops on the hash before the guard of the last step.
    assert "day grid differs from the declaration" not in text


def test_26_no_refusal_of_the_rebuild_holds_a_hash_a_date_or_a_figure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path, monkeypatch)
    texts: list[str] = []
    config = copy.deepcopy(env.config)
    config["declarationHash"] = HEX_A
    texts.append(refused(k1.rebuild_check, make_context(config, env.out), root=tmp_path))
    monkeypatch.setattr(k1, "code_digest", lambda: "e" * 64)
    texts.append(refused(k1.rebuild_check, env.context, root=tmp_path))
    monkeypatch.setattr(k1, "code_digest", lambda: CODE_DIGEST)
    artifact = next(
        name for name in x1_study.ARTIFACT_FILES if name not in (x1_study.DAILY_FILE, x1_study.WEIGHTS_FILE)
    )
    path = env.world.info["x1"]["run_dir"] / artifact
    path.write_bytes(path.read_bytes() + b"x")
    texts.append(refused(k1.rebuild_check, env.context, root=tmp_path))
    assert len(texts) == 3 and all(text for text in texts)
    for text in texts:
        assert "\n" not in text


def test_27_a_store_is_made_once_and_only_on_a_bound_run_that_passed_its_hashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = Path(k1.__file__).read_text(encoding="utf-8")
    # run_timing opens a store on its own synthetic files only (part 33f3). Every store on a component run is made in
    # _open_store (ruling 220).
    assert source.count("ComponentStore(") == 2
    tree = ast.parse(source)
    owners = {
        function.name
        for function in ast.walk(tree)
        if isinstance(function, ast.FunctionDef)
        for call in ast.walk(function)
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "ComponentStore"
    }
    assert owners == {"_open_store", "run_timing"}
    env = make_env(tmp_path, monkeypatch)
    entry = copy.deepcopy(env.document["modules"][0])
    bound, store = k1._open_store(env.out, entry)
    assert isinstance(store, k1_components.ComponentStore) and bound.module == "x1"
    entry["artifacts"][0]["sha256"] = HEX_A
    # The loader's message already starts with the module, and the study does not name it a second time.
    refused(k1._open_store, env.out, entry, root=tmp_path, match="^x1: (?!x1: ).*does not match its recorded hash$")


def test_27b_the_study_binds_each_run_twice_and_never_per_family(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Once in the rebuild (the declaration builder) and once in `score_run`, ruling 245. A third bind would mean that a
    # run was rebuilt in `run` or that a bind was made per family.
    env = make_env(tmp_path, monkeypatch)
    calls: list[str] = []
    real = k1_components.bind_run

    def counting(out_root: Path, module: str, run_id: str | None = None) -> k1_components.BoundRun:
        calls.append(module)
        return real(out_root, module, run_id)

    monkeypatch.setattr(k1_components, "bind_run", counting)
    planned = k1.plan(env.context)
    k1.run(env.context, planned)
    assert sorted(calls) == ["c1m", "c1m", "x1", "x1"]


# Group D: the plan


@pytest.mark.parametrize(("kept", "families"), [((), 2), (("tbi",), 3), (KEPT_TWO, 4)])
def test_28_the_plan_counts_follow_the_declared_families(
    kept: tuple[str, ...], families: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path, monkeypatch, kept=kept)
    planned = k1.plan(env.context)
    entries = len(env.document["families"])
    assert entries == 2 * families
    assert len(planned) == 2 * entries + 1
    trials = [row for row in planned if row.kind == "trial"]
    assert len(trials) == 2 * entries
    assert env.document["counts"]["f"] == families
    assert env.document["counts"]["charged"] == 4 * families + 1 == len(planned)


def test_29_the_real_counts_are_45_49_and_53_and_the_held_count_is_61() -> None:
    assert k1_declaration.counts_for(())["charged"] == 45
    assert k1_declaration.counts_for(("tbi",))["charged"] == 49
    assert k1_declaration.counts_for(("clv",))["charged"] == 49
    assert k1_declaration.counts_for(("tbi", "clv"))["charged"] == 53
    assert k1_declaration.PLANNED_HELD == 61
    with pytest.raises(k1_declaration.DeclarationError):
        k1_declaration.counts_for(("zzz",))


def test_30_the_ids_the_order_and_the_kinds_of_the_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = make_env(tmp_path, monkeypatch, kept=("tbi",))
    planned = k1.plan(env.context)
    entries = env.document["families"]
    for position, entry in enumerate(entries):
        first, second = planned[2 * position], planned[2 * position + 1]
        assert first.record_id == k1_seeds.line_id(entry["module"], entry["signal"], entry["direction"], 0)
        assert second.record_id == k1_seeds.line_id(entry["module"], entry["signal"], entry["direction"], 1)
        for row in (first, second):
            assert row.kind == "trial" and row.configurations == 1 and row.target == "relative-rank"
            assert row.universe == f"{entry['module']}-cells" and row.input == k1.LINE_INPUT and row.horizon == "1d"
    last = planned[-1]
    assert last.record_id == k1_seeds.BASELINE_ID and last.kind == "control" and last.target == "control"
    assert last.input == k1.BASELINE_INPUT and last.universe == "none"
    ids = [row.record_id for row in planned]
    assert len(set(ids)) == len(ids)
    assert all(row.span == (int(_grid(N_DAYS)[0]), int(_grid(N_DAYS)[-1]) + DAY_MS) for row in planned)
    # The names the rows use are names of the runner's own tables.
    assert all(row.input in runner.INPUTS and row.horizon in runner.HORIZONS for row in planned)
    assert all(row.target in runner.TARGETS for row in planned)


def test_31_the_runner_accepts_the_plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = make_env(tmp_path, monkeypatch)
    runner.validate_plan(k1.plan(env.context))


def test_32_a_changed_family_count_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = make_env(tmp_path, monkeypatch)

    def change(document: dict[str, Any]) -> None:
        document["counts"]["f"] += 1

    changed = rewrite(env, monkeypatch, change)
    refused(k1.plan, changed.context, root=tmp_path, match="family count differs from the declaration$")


def test_33_the_look_ahead_case_passes_and_a_build_that_peeks_fails() -> None:
    cases = k1.causal_cases()
    assert len(cases) == 1
    case = cases[0]
    causality.check_causal(case, seed=K1_MODULE_SEED)
    assert causality.check_all(k1.causal_cases(None), seed=K1_MODULE_SEED) >= 1

    def peeking(frame: Any) -> Any:
        out = case.build(frame)
        out["line_gross"] = out["line_gross"] + frame["c0_gross"].shift(-1).fillna(0.0).to_numpy()
        return out

    bad = dataclasses.replace(case, build=peeking)
    with pytest.raises(causality.CausalityError):
        causality.check_causal(bad, seed=K1_MODULE_SEED)


# Group E: scoring


def test_34_the_family_line_is_the_hand_computed_sum_over_the_fixed_divisor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path, monkeypatch)
    _, scored = scored_env(env)
    family = env.world.families["x1"][0]
    line, arm = scored.lines[0], scored.lines[1]
    assert line.line_id == family.line_id(0) and arm.line_id == family.line_id(1)
    assert line.line is not None and arm.line is not None
    start, hand = hand_line(env.world, family.cells)
    assert line.line.n == 3 and line.line.with_figure == 3 and line.line.start == start == 0
    for name in COLUMN_NAMES:
        assert np.array_equal(getattr(line.line, name), hand[name]), name
    assert np.allclose(line.line.net, line.line.gross - line.line.cost - line.line.funding, rtol=0.0, atol=1e-12)
    # The arm: the same cells one day later, on the days of the line.
    arm_start, arm_hand = hand_line(env.world, family.cells, delay=1)
    assert arm_start == arm.line.start == line.line.start
    for name in COLUMN_NAMES:
        assert np.array_equal(getattr(arm.line, name), arm_hand[name]), name


def test_35_a_cell_with_no_figure_stays_in_the_divisor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    family = fake_family("x1", SIGNAL["x1"], "mom", len(STARTS))
    env = make_env(tmp_path, monkeypatch, figureless=(family.cells[1],))
    _, scored = scored_env(env)
    line = scored.lines[0].line
    assert line is not None
    start, hand = hand_line(env.world, family.cells, skip=(family.cells[1],))
    assert line.n == 3 and line.with_figure == 2 and line.start == start
    for name in COLUMN_NAMES:
        assert np.array_equal(getattr(line, name), hand[name]), name
    # The divisor is 3, not 2: the line is smaller than the average of the two present cells.
    two = k1_rules.family_line(synthetic_components([0, None, 9]), t_len=N_DAYS)
    assert two is not None and two.n == 3 and two.with_figure == 2


def test_35b_a_stored_cell_that_fails_the_figure_rule_stops_the_family_and_a_short_arm_leaves_the_arm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    family = fake_family("x1", SIGNAL["x1"], "mom", len(STARTS))
    short_dir = tmp_path / "short"
    short_dir.mkdir()
    env = make_env(short_dir, monkeypatch, short_cells=(family.cells[1],))
    rebuilt = k1.rebuild_check(env.context)
    with monkeypatch.context() as inner:
        inner.setattr(book, "cell_rng", boom)
        refused(
            k1.score_run,
            env.context,
            rebuilt,
            root=tmp_path,
            match=f"^family with-figure count differs from the declaration: {re.escape(family.line_id(0))}$",
        )
    late_dir = tmp_path / "late"
    late_dir.mkdir()
    env = make_env(late_dir, monkeypatch, starts=(0, 4, N_DAYS - book.MIN_STAT_DAYS))
    _, scored = scored_env(env)
    line, arm = scored.lines[0].line, scored.lines[1].line
    assert line is not None and arm is not None and line.n == 3 and line.with_figure == 3
    arm_start, arm_hand = hand_line(env.world, family.cells, delay=1, skip=(family.cells[2],))
    assert arm.n == 3 and arm.start == arm_start == line.start == 0
    for name in COLUMN_NAMES:
        assert np.array_equal(getattr(arm, name), arm_hand[name]), name


def test_36_the_generator_of_a_line_is_keyed_by_its_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = make_env(tmp_path, monkeypatch)
    rebuilt, scored = scored_env(env)
    signs, blocks = sign_pair(rebuilt)
    line, arm = scored.lines[0], scored.lines[1]
    assert line.line is not None and arm.line is not None
    first = book.cell_rng(k1_seeds.MODULE_SEED, line.line_id).random(4)
    second = book.cell_rng(k1_seeds.MODULE_SEED, arm.line_id).random(4)
    other = book.cell_rng(k1_seeds.MODULE_SEED, scored.lines[2].line_id).random(4)
    assert not np.array_equal(first, second) and not np.array_equal(first, other)
    # CHOICE: `_figures_of` is a private name of the module, read here because the generator is not a public value.
    again = k1._figures_of(line.line, line.line_id, DRAWS, signs, blocks)
    indices = book.bootstrap_indices(
        len(line.line.tested_net), DRAWS, book.cell_rng(k1_seeds.MODULE_SEED, line.line_id), mean_block=5.0
    )
    expected = k1.line_figures(line.line, indices=indices, signs=signs, blocks=blocks)
    assert line.figures is not None and arm.figures is not None
    assert np.array_equal(again.null_draws, line.figures.null_draws)
    assert np.array_equal(expected.null_draws, line.figures.null_draws)
    assert expected.p == line.figures.p and expected.p_sign == line.figures.p_sign
    assert not np.array_equal(line.figures.null_draws, arm.figures.null_draws)
    assert arm.line.tested_net is not None
    arm_indices = book.bootstrap_indices(
        len(arm.line.tested_net), DRAWS, book.cell_rng(k1_seeds.MODULE_SEED, arm.line_id), mean_block=5.0
    )
    arm_expected = k1.line_figures(arm.line, indices=arm_indices, signs=signs, blocks=blocks)
    assert np.array_equal(arm_expected.null_draws, arm.figures.null_draws)
    assert arm_expected.p == arm.figures.p and arm_expected.p_sign == arm.figures.p_sign


def test_37_scoring_families_in_either_order_gives_the_same_figures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path, monkeypatch)
    rebuilt = k1.rebuild_check(env.context)
    signs, blocks = sign_pair(rebuilt)
    entry = env.document["modules"][0]
    _, store = k1._open_store(env.out, entry)
    families = env.world.families["x1"]
    by_key = {(f["module"], f["signal"], f["direction"]): f for f in env.document["families"]}

    def score(family: k1_components.Family) -> tuple[k1.ScoredLine, k1.ScoredLine]:
        key = (family.module, family.signal, family.direction)
        return k1.score_family(store, family, by_key[key], rebuilt.grid, SYMBOLS, signs, blocks, draws=DRAWS)

    forward = [score(family) for family in families]
    backward = [score(family) for family in reversed(families)][::-1]
    for left, right in zip(forward, backward, strict=True):
        for one, two in zip(left, right, strict=True):
            assert one.figures is not None and two.figures is not None
            assert one.figures.observed == two.figures.observed
            assert one.figures.p == two.figures.p and one.figures.p_sign == two.figures.p_sign
            assert np.array_equal(one.figures.null_draws, two.figures.null_draws)


def test_38_the_arm_starts_with_its_line_and_a_forced_mismatch_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path, monkeypatch)
    rebuilt, scored = scored_env(env)
    for position in range(0, len(scored.lines), 2):
        line, arm = scored.lines[position].line, scored.lines[position + 1].line
        assert line is not None and arm is not None and arm.start == line.start
    real = k1_components.family_weights

    def shifted(*args: Any, **kwargs: Any) -> k1_components.FamilyWeights:
        out = real(*args, **kwargs)
        if kwargs["delay"] == 1:
            return dataclasses.replace(out, line_start=out.line_start + 1)
        return out

    monkeypatch.setattr(k1_components, "family_weights", shifted)
    family_id = env.world.families["x1"][0].line_id(0)
    refused(
        k1.score_run,
        env.context,
        rebuilt,
        root=tmp_path,
        match=f"arm start differs from its line start: {re.escape(family_id)}$",
    )


def test_39_the_mean_block_of_the_declaration_is_the_calibration_s() -> None:
    assert x1_declaration.NULL_MEAN_BLOCK == calibrate_k1.MEAN_BLOCK


def test_40_line_figures_is_pure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    line = k1_rules.family_line(synthetic_components([0, 4, 9]), t_len=N_DAYS)
    assert line is not None and line.tested_net is not None
    signs, blocks = x1_cells.sign_matrix(_grid(N_DAYS), K1_SIGN_SEED, DRAWS)
    indices = book.bootstrap_indices(
        len(line.tested_net), DRAWS, np.random.default_rng(X1_MODULE_SEED), mean_block=x1_declaration.NULL_MEAN_BLOCK
    )
    monkeypatch.setattr(np.random, "default_rng", boom)
    one = k1.line_figures(line, indices=indices, signs=signs, blocks=blocks)
    two = k1.line_figures(line, indices=indices, signs=signs, blocks=blocks)
    assert one.observed == two.observed and one.p == two.p and one.p_sign == two.p_sign
    assert np.array_equal(one.null_draws, two.null_draws)
    assert np.isfinite(one.null_draws).all() and len(one.null_draws) == DRAWS


def test_41_the_figures_tie_to_the_calibration_s_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    components = synthetic_components([0, 4, 9])
    line = k1_rules.family_line(components, t_len=N_DAYS)
    assert line is not None and line.tested_net is not None and line.tested_gross is not None
    assert line.tested_funding is not None
    signs, blocks = x1_cells.sign_matrix(_grid(N_DAYS), K1_SIGN_SEED, DRAWS)
    indices = book.bootstrap_indices(len(line.tested_net), DRAWS, np.random.default_rng(X1_MODULE_SEED), mean_block=5.0)
    figures = k1.line_figures(line, indices=indices, signs=signs, blocks=blocks)
    # The calibration's calls (`calibrate_k1.run_line_nulls`), made by hand on the same arrays.
    p_boot, t_obs = book.bootstrap_p(line.tested_net, indices)
    p_sign, _ = book.sign_flip_p(line.tested_gross, line.cost, line.tested_funding, blocks[line.start :], signs)
    assert figures.p == p_boot and figures.p_sign == p_sign and figures.observed == t_obs
    assert p_value(figures.observed, figures.null_draws) == figures.p
    # The line the study builds from the stored files is the line `k1_rules.family_line` gives on the same components.
    env = make_env(tmp_path, monkeypatch)
    _, scored = scored_env(env)
    study_line = scored.lines[0].line
    assert study_line is not None
    assert study_line.n == line.n and study_line.with_figure == line.with_figure and study_line.start == line.start
    for name in ("gross", "cost", "funding", "net_ex_funding", "net", "tested_gross", "tested_funding", "tested_net"):
        assert np.array_equal(getattr(study_line, name), getattr(line, name)), name


def test_41b_a_line_that_starts_late_reads_the_blocks_from_its_own_start() -> None:
    line = k1_rules.family_line(synthetic_components([3, 5, 9]), t_len=N_DAYS)
    assert line is not None and line.start == 3 and line.tested_net is not None
    assert line.tested_gross is not None and line.tested_funding is not None
    signs, blocks = x1_cells.sign_matrix(_grid(N_DAYS), K1_SIGN_SEED, DRAWS)
    indices = book.bootstrap_indices(len(line.tested_net), DRAWS, np.random.default_rng(X1_MODULE_SEED), mean_block=5.0)
    figures = k1.line_figures(line, indices=indices, signs=signs, blocks=blocks)
    p_sign, _ = book.sign_flip_p(line.tested_gross, line.cost, line.tested_funding, blocks[line.start :], signs)
    assert figures.p_sign == p_sign


def test_41c_the_null_draws_are_the_centred_bootstrap_statistics() -> None:
    # The world's lines have a tested mean near zero, so a null that is not centred moves no count of `p_value`.
    # The line gets a drift in its tested net (the only column the bootstrap null reads), so that the centring
    # shows in every draw.
    base = k1_rules.family_line(synthetic_components([0, 4, 9]), t_len=N_DAYS)
    assert base is not None and base.tested_net is not None
    line = dataclasses.replace(base, tested_net=base.tested_net + 0.004)
    assert line.tested_net is not None
    signs, blocks = x1_cells.sign_matrix(_grid(N_DAYS), K1_SIGN_SEED, DRAWS)
    indices = book.bootstrap_indices(len(line.tested_net), DRAWS, np.random.default_rng(X1_MODULE_SEED), mean_block=5.0)
    figures = k1.line_figures(line, indices=indices, signs=signs, blocks=blocks)
    x = line.tested_net
    centred = book.t_stat_rows((x - x.mean())[indices])
    hand = np.where(np.isnan(centred), np.finfo(np.float64).max, centred)
    assert figures.observed > 3.0
    assert np.array_equal(figures.null_draws, hand)
    assert not np.array_equal(figures.null_draws, book.t_stat_rows(x[indices]))
    assert p_value(figures.observed, figures.null_draws) == figures.p


def test_42_a_family_with_no_figure_and_an_arm_with_no_figure_are_refused_before_any_draw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # CHOICE: K1's own worlds (section 17.2 change 2 and the test's text): `short_cells` gives a family whose stored
    # series are shorter than `book.MIN_STAT_DAYS` (a row group that starts at day 20), `arms=False` a world whose
    # delay-0 cells have row groups and whose arms have none.
    first = fake_family("x1", SIGNAL["x1"], "mom", len(STARTS))
    short_dir = tmp_path / "short"
    short_dir.mkdir()
    env = make_env(short_dir, monkeypatch, short_cells=first.cells)
    rebuilt = k1.rebuild_check(env.context)
    monkeypatch.setattr(book, "cell_rng", boom)
    refused(
        k1.score_run,
        env.context,
        rebuilt,
        root=tmp_path,
        match=f"family with-figure count differs from the declaration: {re.escape(first.line_id(0))}$",
    )
    monkeypatch.undo()
    # monkeypatch.undo() also undid the seeds of the module scoped patch only if it had made them: it did not.
    arm_dir = tmp_path / "arms"
    arm_dir.mkdir()
    env = make_env(arm_dir, monkeypatch, arms=False)
    rebuilt = k1.rebuild_check(env.context)
    monkeypatch.setattr(book, "cell_rng", boom)
    refused(
        k1.score_run,
        env.context,
        rebuilt,
        root=tmp_path,
        match=f"arm has no figure: {re.escape(first.line_id(1))}$",
    )


def test_43_a_with_figure_count_that_differs_from_the_document_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path, monkeypatch)
    rebuilt = k1.rebuild_check(env.context)
    signs, blocks = sign_pair(rebuilt)
    _, store = k1._open_store(env.out, env.document["modules"][0])
    family = env.world.families["x1"][0]
    entry = copy.deepcopy(env.document["families"][0])
    entry["withFigure"] += 1
    refused(
        k1.score_family,
        store,
        family,
        entry,
        rebuilt.grid,
        SYMBOLS,
        signs,
        blocks,
        draws=DRAWS,
        root=tmp_path,
        match=f"^family with-figure count differs from the declaration: {re.escape(family.line_id(0))}$",
    )


def test_44_to_result_maps_a_line_with_and_without_a_figure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    grid = _grid(N_DAYS)
    empty = k1.ScoredLine("k1-fam-x1-ret-mom-d0", "x1", "ret", "mom", 0, None, None, None)
    result = k1.to_result(empty, grid)
    (segment,) = result.segments
    assert segment.label == k1.SEGMENT_LABEL and segment.years == ()
    assert segment.gross is None and segment.net is None and segment.observed is None
    assert segment.null_draws is None and segment.null_name is None and segment.extra == {}
    env = make_env(tmp_path, monkeypatch)
    rebuilt, scored = scored_env(env)
    one = scored.lines[0]
    assert one.line is not None and one.figures is not None
    result = k1.to_result(one, rebuilt.grid)
    assert result.record_id == one.line_id and result.cost == k1.cost_text()
    (segment,) = result.segments
    assert sum(year.n for year in segment.years) == len(one.line.gross)
    assert segment.null_draws is not None and np.isfinite(segment.null_draws).all()
    assert len(segment.null_draws) >= runner.MIN_NULL_DRAWS
    assert segment.observed is not None and p_value(segment.observed, segment.null_draws) == one.figures.p
    assert segment.null_name == k1.NULL_NAME and segment.extra == {"pSign": one.figures.p_sign}
    assert segment.gross == float(np.sum(one.line.gross)) and segment.net == float(np.sum(one.line.net))


def test_44b_the_years_of_a_line_that_crosses_a_year_end_tie_to_a_hand_sum() -> None:
    days = (18_262 + 360 + np.arange(N_DAYS, dtype=np.int64)) * DAY_MS  # 2020-12-26 on, the year ends on day index 6
    line = k1_rules.family_line(synthetic_components([3, 5]), t_len=N_DAYS)
    assert line is not None and line.start == 3
    figures = k1.LineFigures(observed=1.0, p=0.5, p_sign=0.25, null_draws=np.linspace(-1.0, 1.0, 120))
    scored = k1.ScoredLine("k1-fam-x1-ret-mom-d0", "x1", "ret", "mom", 0, line, None, figures)
    (segment,) = k1.to_result(scored, days).segments
    assert [(year.year, year.n) for year in segment.years] == [(2020, 3), (2021, 34)]
    assert math.isclose(segment.years[0].gross, float(np.sum(line.gross[:3])), rel_tol=1e-12, abs_tol=1e-15)
    assert math.isclose(segment.years[1].gross, float(np.sum(line.gross[3:])), rel_tol=1e-12, abs_tol=1e-15)
    assert math.isclose(segment.years[0].net, float(np.sum(line.net[:3])), rel_tol=1e-12, abs_tol=1e-15)
    assert math.isclose(segment.years[1].net, float(np.sum(line.net[3:])), rel_tol=1e-12, abs_tol=1e-15)
    assert sum(year.n for year in segment.years) == len(line.gross)
    nan_p = dataclasses.replace(figures, p_sign=float("nan"))
    nan_scored = dataclasses.replace(scored, figures=nan_p)
    assert k1.to_result(nan_scored, days).segments[0].extra == {"pSign": None}


def test_45_the_baseline_is_flat_and_the_runner_accepts_every_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    grid = _grid(N_DAYS)
    result = k1.baseline_result(grid)
    assert result.record_id == k1_seeds.BASELINE_ID
    (segment,) = result.segments
    assert segment.gross == 0.0 and segment.net == 0.0 and segment.observed is None and segment.null_draws is None
    assert sum(year.n for year in segment.years) == N_DAYS
    assert all(year.gross == 0.0 and year.net == 0.0 for year in segment.years)
    env = make_env(tmp_path, monkeypatch)
    planned = k1.plan(env.context)
    _, scored = scored_env(env)
    results = k1.results_of(scored)
    assert [r.record_id for r in results[:-1]] == [row.record_id for row in planned[:-1]]
    assert results[-1].record_id == k1_seeds.BASELINE_ID and scored.baseline.line_id == k1_seeds.BASELINE_ID
    runner.validate_results(planned, results)


@pytest.mark.parametrize("kept", [("tbi",), KEPT_TWO])
def test_45b_a_run_with_xs2_scores_every_declared_family_in_the_document_s_order(
    kept: tuple[str, ...], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path, monkeypatch, kept=kept)
    planned = k1.plan(env.context)
    _, scored = scored_env(env)
    assert [one.line_id for one in scored.lines] == [row.record_id for row in planned[:-1]]
    assert {one.module for one in scored.lines} == {"x1", "c1m", "xs2"}
    assert all(one.line is not None and one.figures is not None for one in scored.lines)
    runner.validate_results(planned, k1.results_of(scored))


def run_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[runner.RunRecord, k1.StudyOutput, Env]:
    """`runner.run_study` on a small world. The module's `run` is wrapped to keep its `StudyOutput` (a run record holds
    only the count of the null draws)."""
    env = make_env(tmp_path, monkeypatch)
    kept_outputs: list[k1.StudyOutput] = []
    real_run = k1.run

    def capture(context: Context, planned: Any) -> k1.StudyOutput:
        output = real_run(context, planned)
        kept_outputs.append(output)
        return output

    monkeypatch.setattr(k1, "run", capture)
    revision = tmp_path / "REVISION"
    revision.write_text(COMMIT + "\n", encoding="utf-8")
    record = runner.run_study(
        k1,
        k1.LOGGED_NAME,
        env.config,
        env.out,
        revision_file=revision,
        now=lambda: datetime(2026, 12, 6, 12, 0, tzinfo=UTC),
    )
    assert len(kept_outputs) == 1
    return record, kept_outputs[0], env


def test_46_end_to_end_through_the_runner_twice_gives_equal_figures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept: list[k1.StudyOutput] = []
    for tag in ("first", "second"):
        folder = tmp_path / tag
        folder.mkdir()
        record, output, env = run_end_to_end(folder, monkeypatch)
        families = env.document["counts"]["f"]
        assert len(output.results) == 2 * families + 1 or len(output.results) == 4 * families + 1
        assert len(record.rows) == len(output.results) == 4 * families + 1
        assert all(row["status"] == "ok" for row in record.rows)
        assert output.header == list(k1.HEADER_LINES)
        assert output.artifacts == [k1.DAILY_FILE] and len(output.sections) == 4
        kept.append(output)
    for left, right in zip(kept[0].results, kept[1].results, strict=True):
        assert left.record_id == right.record_id and left.cost == right.cost
        for one, two in zip(left.segments, right.segments, strict=True):
            assert one.years == two.years and one.extra == two.extra
            assert one.gross == two.gross and one.net == two.net and one.observed == two.observed
            if one.null_draws is None:
                assert two.null_draws is None
            else:
                assert np.array_equal(one.null_draws, two.null_draws)


def test_47_the_run_makes_no_process_and_no_function_takes_a_generator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(multiprocessing, "Pool", boom)
    monkeypatch.setattr(concurrent.futures, "ProcessPoolExecutor", boom)
    planned = k1.plan(env.context)
    assert len(k1.run(env.context, planned).results) == len(planned)
    assert "workers" not in k1.CONFIG_KEYS
    for name in k1.__all__:
        member = getattr(k1, name)
        if inspect.isfunction(member):
            assert not {"seed", "rng", "generator"} & set(inspect.signature(member).parameters), name


def test_48_nothing_is_printed_and_every_refusal_is_plain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "run"
    folder.mkdir()
    run_end_to_end(folder, monkeypatch)
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""
    # The refusals of this file all go through `refused`, which applies the check of T26 to each message.
    assert refused(k1.parse_config, [], root=tmp_path, error=k1.ConfigError)


def test_53_a_bound_run_that_differs_from_the_document_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for field, value in (("commit", "f" * 40), ("configHash", "f" * 64), ("runId", "run-other")):
        folder = tmp_path / field
        folder.mkdir()
        env = make_env(folder, monkeypatch)

        def change(document: dict[str, Any], field: str = field, value: str = value) -> None:
            document["modules"][0][field] = value

        changed = rewrite(env, monkeypatch, change)
        if field == "runId":
            # The rebuild binds the run the document names, so a run id that is not in the log stops the plan.
            refused(k1.plan, changed.context, root=tmp_path, match="^x1: ")
            continue
        planned = k1.plan(changed.context)
        refused(k1.run, changed.context, planned, root=tmp_path, match="^bound run differs from the declaration: x1$")


def test_54_the_id_and_count_checks_of_the_plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cases: list[tuple[Callable[[dict[str, Any]], None], str]] = [
        (lambda d: d["families"][0].__setitem__("lineId", "k1-fam-x1-other-mom-d0"), "planned id differs"),
        (lambda d: d["families"][1].__setitem__("armId", d["families"][0]["armId"]), "planned id differs"),
        (lambda d: d["families"][0].__setitem__("armId", "k1-fam-x1-other-mom-d1"), "planned id differs"),
        (lambda d: d["families"].__setitem__(1, copy.deepcopy(d["families"][0])), "planned id differs"),
        (lambda d: d["xs2"].__setitem__("keptSignals", ["tbi"]), "charged count differs"),
        (lambda d: d["families"].pop(), "family count differs"),
        (lambda d: d["counts"].__setitem__("charged", d["counts"]["charged"] + 1), "charged count differs"),
        (lambda d: d["parameters"].__setitem__("plannedHeld", 60), "held planned count differs"),
        (lambda d: d["counts"].__setitem__("planned", 60), "held planned count differs"),
        (lambda d: d["counts"].__setitem__("baselines", 2), "planned line count differs"),
        (lambda d: d["counts"].__setitem__("armLines", 3), "planned line count differs"),
    ]
    for number, (mutate, message) in enumerate(cases):
        folder = tmp_path / f"case{number}"
        folder.mkdir()
        env = make_env(folder, monkeypatch)
        changed = rewrite(env, monkeypatch, mutate)
        refused(k1.plan, changed.context, root=tmp_path, match=message)


def test_54b_a_refused_plan_leaves_no_kept_rebuild(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # CHOICE: `_STATE` is a private name of the module, read here because the kept rebuild is not a public value.
    env = make_env(tmp_path, monkeypatch)
    k1.plan(env.context)
    assert len(k1._STATE) == 1
    changed = rewrite(env, monkeypatch, lambda d: d["counts"].__setitem__("baselines", 2))
    refused(k1.plan, changed.context, root=tmp_path, match="planned line count differs")
    assert not k1._STATE


def test_55_the_draw_parameters_must_be_the_declaration_s(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for number, (key, value) in enumerate(
        (("nullResamples", DRAWS + 1), ("signDraws", DRAWS + 1), ("nullMeanBlock", "7.0"))
    ):
        folder = tmp_path / f"case{number}"
        folder.mkdir()
        env = make_env(folder, monkeypatch)

        def change(document: dict[str, Any], key: str = key, value: Any = value) -> None:
            document["parameters"][key] = value

        changed = rewrite(env, monkeypatch, change)
        rebuilt = k1.rebuild_check(changed.context)
        refused(
            k1.score_run, changed.context, rebuilt, root=tmp_path, match="draw parameters differ from the declaration$"
        )


def test_55b_the_bootstrap_draws_and_the_sign_draws_are_read_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path, monkeypatch)
    changed = rewrite(env, monkeypatch, lambda d: d["parameters"].__setitem__("signDraws", 2 * DRAWS))
    rebuilt = k1.rebuild_check(changed.context)
    monkeypatch.setattr(x1_declaration, "SIGN_DRAWS", 2 * DRAWS)
    scored = k1.score_run(changed.context, rebuilt)
    for one in scored.lines:
        assert one.figures is not None and len(one.figures.null_draws) == DRAWS, one.line_id


def test_56_a_planned_list_that_differs_from_the_document_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path, monkeypatch)
    planned = k1.plan(env.context)
    refused(k1.run, env.context, planned[:-1], root=tmp_path, match="planned rows differ from the declaration$")
    planned = k1.plan(env.context)
    swapped = list(planned)
    swapped[0], swapped[1] = swapped[1], swapped[0]
    refused(k1.run, env.context, swapped, root=tmp_path, match="planned rows differ from the declaration$")


def test_57_a_family_whose_cells_are_in_another_order_is_refused_before_any_draw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path, monkeypatch)

    def reverse_cells(document: dict[str, Any]) -> None:
        document["families"][0]["cells"].reverse()

    def swap_ids(document: dict[str, Any]) -> None:
        cells = document["families"][0]["cells"]
        cells[0]["id"], cells[1]["id"] = cells[1]["id"], cells[0]["id"]

    def swap_arms(document: dict[str, Any]) -> None:
        cells = document["families"][0]["cells"]
        cells[0]["arm"], cells[1]["arm"] = cells[1]["arm"], cells[0]["arm"]

    monkeypatch.setattr(book, "cell_rng", boom)
    family_id = env.world.families["x1"][0].line_id(0)
    for number, change in enumerate((reverse_cells, swap_ids, swap_arms)):
        changed = rewrite(env, monkeypatch, change, name=f"k1-changed-{number}.json")
        rebuilt = k1.rebuild_check(changed.context)
        refused(
            k1.score_run,
            changed.context,
            rebuilt,
            root=tmp_path,
            match=f"family differs from the declaration: {re.escape(family_id)}$",
        )


# Group F: the loader against the real writers of the three component studies


@dataclasses.dataclass(frozen=True)
class RealRun:
    module: str
    out: Path
    run_dir: Path
    run_id: str
    config: dict[str, Any]
    panel: book.Panel
    results: dict[str, x1_cells.CellResult]  # every line of the run with a figure, by line id
    pairs: tuple[tuple[Any, str, str], ...]  # (delay-0 cell, its id, its arm's id)
    books_of: Callable[[Any], tuple[str, ...]]
    patch: Callable[[pytest.MonkeyPatch], None]  # what a reader call needs patched, nothing of the K1 study's own


def real_family(real: RealRun, cell: Any, cell_id: str, arm_id: str) -> k1_components.Family:
    """A family of n = 1 built by hand with `books=(expected_books(cell),)`: it is NOT the loader's `families(module)`
    output (which has 280 or 36 or 40 cells), it only lets the real store be read through the real data structure."""
    return k1_components.Family(real.module, cell.signal, cell.direction, (cell_id,), (arm_id,), (real.books_of(cell),))


def open_real_store(real: RealRun) -> tuple[k1_components.BoundRun, k1_components.ComponentStore]:
    bound = k1_components.bind_run(real.out, real.module, real.run_id)
    listed = json.loads((bound.run_dir / "result.json").read_text(encoding="utf-8"))["artifacts"]
    k1_components.check_hashes(bound, {entry["path"]: entry["sha256"] for entry in listed})
    return bound, k1_components.ComponentStore(bound.module, bound.run_dir)


def check_loader_against_study(real: RealRun) -> None:
    """T49 to T51: the loader's columns, starts, held counts and tested columns equal the study's own results, the
    line of one component reproduces them and the parquet statistics of the `day` column hold."""
    bound, store = open_real_store(real)
    grid = np.asarray(real.panel.days, dtype=np.int64)
    study = STUDIES[real.module]
    # Every pair gives two lines with a figure (X1 and XS2 run two pairs, C1m one).
    assert len(real.results) >= 2 * len(real.pairs) >= 2
    for line_id, result in real.results.items():
        assert result.status == x1_cells.STATUS_OK and result.start is not None and result.days is not None
        daily = store.daily(line_id, grid)
        assert daily is not None
        component = daily.component
        assert component.start == result.start and daily.first_day == int(grid[result.start])
        assert np.array_equal(result.days, grid[result.start :])
        for name in ("gross", "cost", "funding", "net_ex_funding", "net"):
            assert np.array_equal(getattr(component, name), getattr(result, name)), (line_id, name)
        # Every OK result of the three writers holds its tested columns (each cell function asserts it).
        for name in ("tested_gross", "tested_net"):
            stored = getattr(result, name)
            assert stored is not None, (line_id, name)
            assert np.array_equal(getattr(component, name), stored), (line_id, name)
        assert result.held_per_day is not None and np.array_equal(daily.held, result.held_per_day)
    for _, cell_id, _ in real.pairs:
        result = real.results[cell_id]
        component = store.daily(cell_id, grid).component  # type: ignore[union-attr]
        line = k1_rules.family_line([component], t_len=len(grid))
        assert line is not None and line.n == 1 and line.with_figure == 1 and line.start == component.start
        for name in ("gross", "cost", "funding", "net_ex_funding", "net"):
            assert np.array_equal(getattr(line, name), getattr(result, name)), (cell_id, name)
        assert line.tested_net is not None and result.tested_net is not None
        assert np.array_equal(line.tested_net, result.tested_net)
    # The statistics of the `day` column (ruling 239): every row group of the daily file has a minimum that is the
    # open of the first day of its line.
    daily_file = pq.ParquetFile(bound.run_dir / study.DAILY_FILE)
    column = daily_file.schema_arrow.get_field_index("day")
    seen: set[str] = set()
    for group in range(daily_file.metadata.num_row_groups):
        cell = daily_file.read_row_group(group, columns=["cell"]).column("cell")[0].as_py()
        statistics = daily_file.metadata.row_group(group).column(column).statistics
        assert statistics is not None and statistics.has_min_max
        if cell in real.results:
            assert int(statistics.min) == int(grid[real.results[cell].start])
            seen.add(cell)
    assert seen == set(real.results)


def check_grid_and_view(real: RealRun, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ruling 247: `k1_declaration._real_grid` and the study's `_market_view`, both UNPATCHED, on the real small run."""
    spec = scan.STUDIES[REGISTRY[real.module]]
    picks = [pick for pick in scan.complete_runs(real.out, spec.logged_name) if pick.run_id == real.run_id]
    assert len(picks) == 1
    row0 = picks[0].rows[0]
    config = spec.config_of(real.run_dir)
    real.patch(monkeypatch)
    days_declaration = k1_declaration._real_grid(real.module, config, row0)
    days_view, symbols_view = k1._market_view(real.module, config, row0)
    assert np.array_equal(days_declaration, days_view)
    assert np.array_equal(days_view, real.panel.days)
    assert days_view.dtype == np.int64 and symbols_view == tuple(real.panel.symbols)


def check_family_weights_of_one_cell(real: RealRun) -> None:
    """T52: the held count that the loader sums from the stored weights of a family of one cell is the study's own
    held count of the cell (K1's `family_weights` against the writer's `held_per_day`)."""
    _, store = open_real_store(real)
    grid = np.asarray(real.panel.days, dtype=np.int64)
    symbols = tuple(real.panel.symbols)
    for cell, cell_id, arm_id in real.pairs:
        family = real_family(real, cell, cell_id, arm_id)
        dailies = k1_components.family_dailies(store, family, grid, delay=0)
        entry = dailies[0]
        assert entry is not None
        weights = k1_components.family_weights(
            store, family, dailies, grid, symbols, delay=0, line_start=entry.component.start
        )
        result = real.results[cell_id]
        # If this fails, report it, do not change the module: the expectation is equality (brief 33f1, T49 and U6).
        assert np.array_equal(weights.held, result.held_per_day)
        arm_dailies = k1_components.family_dailies(store, family, grid, delay=1)
        assert arm_dailies[0] is not None and arm_dailies[0].component.start >= entry.component.start


@pytest.fixture(scope="module")
def real_x1(seeds: None, tmp_path_factory: pytest.TempPathFactory) -> RealRun:
    base = tmp_path_factory.mktemp("k1-real-x1")
    universe = sx.planted_universe()
    prep = x1_cells.prepare(universe)
    assert x1_study.FUNDING_CHECK_STRIDE == 1
    config = xt.make_config(base)  # reads the patched seeds of X1, so it is made after them
    revision = base / "REVISION"
    revision.write_text(xt.COMMIT + "\n", encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(x1_study, "lines", lambda: sx.LINES)
        patch.setattr(x1_study, "controls", lambda: sx.CONTROLS)
        patch.setattr(x1_study, "NULL_RESAMPLES", sx.DRAWS)
        patch.setattr(x1_study, "SIGN_DRAWS", sx.DRAWS)
        patch.setattr(x1_study, "PERMUTATION_DRAWS", 4)
        patch.setattr(x1_study, "load_market", lambda paths: sx._of_classes(universe, paths))
        record = runner.run_study(
            x1_study,
            sx.LOGGED,
            config,
            base / "out",
            revision_file=revision,
            now=lambda: datetime(2026, 12, 4, 11, 0, tzinfo=UTC),
        )
    (record.run_dir / scan_x1.CONFIG_FILE).write_text(json.dumps(config), encoding="utf-8")
    scored = x1_cells.score_all(
        prep,
        sx.LINES,
        sx.CONTROLS,
        module_seed=x1_declaration.MODULE_SEED,
        sign_seed=x1_declaration.SIGN_SEED,
        workers=1,
        draws=sx.DRAWS,
        sign_draws=sx.DRAWS,
    )
    results = {r.cell_id: r for r in scored if isinstance(r, x1_cells.CellResult) and r.status == x1_cells.STATUS_OK}
    pairs = tuple((cell, book.cell_id(cell), book.cell_id(dataclasses.replace(cell, delay=1))) for cell in sx.LINES[:2])

    def patch_loader(patch: pytest.MonkeyPatch) -> None:
        patch.setattr(x1_study, "load_market", lambda paths: sx._of_classes(universe, paths))

    return RealRun(
        "x1",
        base / "out",
        record.run_dir,
        record.run_id,
        config,
        prep.panel,
        results,
        pairs,
        x1_study.expected_books,
        patch_loader,
    )


@pytest.fixture(scope="module")
def real_c1m(seeds: None, tmp_path_factory: pytest.TempPathFactory) -> RealRun:
    assert c1m_study.FUNDING_CHECK_STRIDE == 1
    fx = sc.run_cut(tmp_path_factory.mktemp("k1-real-c1m"), sc.GAP_LINES, (sc.FLAT,))
    results = sc.scored_book(fx)
    prep = c1m_study.book_prepared(fx.study_market)
    delay0 = sc.GAP_LINES[0]
    pairs = ((delay0, c1m_declaration.line_id(delay0), c1m_declaration.line_id(sc.GAP_LINES[1])),)
    assert set(results) == {pairs[0][1], pairs[0][2]}
    return RealRun(
        "c1m",
        fx.out,
        fx.run_dir,
        fx.record.run_id,
        fx.config,
        prep.panel,
        results,
        pairs,
        c1m_study.expected_books,
        lambda patch: None,
    )


@pytest.fixture(scope="module")
def real_xs2(seeds: None, tmp_path_factory: pytest.TempPathFactory) -> RealRun:
    assert xs2_study.FUNDING_CHECK_STRIDE == 1
    fx = sxs.run_cut(tmp_path_factory.mktemp("k1-real-xs2"), sxs.LINES, sxs.CONTROLS)
    prep = xs2_study.book_prepared(fx.study_market)
    pairs = tuple(
        (fx.lines[i], xs2_declaration.line_id(fx.lines[i]), xs2_declaration.line_id(fx.lines[i + 1])) for i in (0, 2)
    )
    assert set(fx.scored) == {line_id for _, line_id, _ in pairs} | {arm for _, _, arm in pairs}
    return RealRun(
        "xs2",
        fx.out,
        fx.run_dir,
        fx.record.run_id,
        fx.config,
        prep.panel,
        dict(fx.scored),
        pairs,
        xs2_study.expected_books,
        lambda patch: None,
    )


def test_49_the_loader_reads_the_real_x1_run_as_the_study_wrote_it(
    real_x1: RealRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    check_loader_against_study(real_x1)
    check_grid_and_view(real_x1, monkeypatch)


def test_50_the_loader_reads_the_real_c1m_run_as_the_study_wrote_it(
    real_c1m: RealRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    check_loader_against_study(real_c1m)
    check_grid_and_view(real_c1m, monkeypatch)


def test_51_the_loader_reads_the_real_xs2_run_as_the_study_wrote_it(
    real_xs2: RealRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    check_loader_against_study(real_xs2)
    check_grid_and_view(real_xs2, monkeypatch)


# CHOICE: the `family_weights` assertion that the brief puts into T49 to T51 is made here for the three runs, in the
# test that builds the n = 1 family by hand (T52), so that it is stated once.
@pytest.mark.parametrize("name", ["real_x1", "real_c1m", "real_xs2"])
def test_52_the_held_count_of_a_family_of_one_cell_is_the_study_s_own(
    name: str, request: pytest.FixtureRequest
) -> None:
    real: RealRun = request.getfixturevalue(name)
    check_family_weights_of_one_cell(real)


def test_52b_every_test_seed_is_outside_the_reserved_list() -> None:
    for seed in TEST_SEEDS:
        assert seed not in k1_seeds.RESERVED_SEEDS
        k1_seeds.refuse_reserved(seed)
    assert k1_seeds.MODULE_SEED == K1_MODULE_SEED and k1_seeds.SIGN_SEED == K1_SIGN_SEED
    assert x1_study.FUNDING_CHECK_STRIDE == c1m_study.FUNDING_CHECK_STRIDE == xs2_study.FUNDING_CHECK_STRIDE == 1


# CHOICE: T83 of build brief 33f2 is here and not in `test_sandbox_k1_artifacts.py`, because it reuses the module scoped
# real-run fixtures of Group F.
@pytest.mark.parametrize("name", ["real_x1", "real_c1m", "real_xs2"])
def test_83_the_written_held_and_series_of_a_family_of_one_cell_are_the_real_run_s(
    name: str, request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> None:
    # No seed is computed on: the scored lines are built by hand with `figures=None` and nothing is drawn. If this
    # fails, report it and do not change the module (as T52 says). The expectation is equality, because adding onto
    # zeros and dividing by 1 are exact.
    real: RealRun = request.getfixturevalue(name)
    _, store = open_real_store(real)
    grid = np.asarray(real.panel.days, dtype=np.int64)
    symbols = tuple(real.panel.symbols)
    assert real.pairs
    for cell, cell_id, arm_id in real.pairs:
        family = real_family(real, cell, cell_id, arm_id)
        dailies0 = k1_components.family_dailies(store, family, grid, delay=0)
        dailies1 = k1_components.family_dailies(store, family, grid, delay=1)
        assert dailies0[0] is not None and dailies1[0] is not None
        line = k1_rules.family_line([dailies0[0].component], t_len=len(grid))
        assert line is not None
        arm = k1_rules.arm_line([dailies1[0].component], t_len=len(grid), line=line)
        assert arm is not None and arm.start == line.start
        held0 = k1_components.family_weights(
            store, family, dailies0, grid, symbols, delay=0, line_start=line.start
        ).held
        held1 = k1_components.family_weights(
            store, family, dailies1, grid, symbols, delay=1, line_start=line.start
        ).held
        scored = k1.ScoredRun(
            lines=(
                k1.ScoredLine(cell_id, real.module, cell.signal, cell.direction, 0, line, held0, None),
                k1.ScoredLine(arm_id, real.module, cell.signal, cell.direction, 1, arm, held1, None),
            ),
            baseline=k1.ScoredBaseline(k1_seeds.BASELINE_ID, grid.copy()),
            grid=grid,
        )
        run_dir = tmp_path_factory.mktemp("k1-real-write")
        k1.write_artifacts(scored, run_dir)
        file = pq.ParquetFile(run_dir / k1.DAILY_FILE)
        assert file.metadata.num_row_groups == 3
        line_table, arm_table = file.read_row_group(0), file.read_row_group(1)
        result = real.results[cell_id]
        for stored, attr in (
            ("day", "days"),
            ("gross", "gross"),
            ("cost", "cost"),
            ("funding", "funding"),
            ("netExFunding", "net_ex_funding"),
            ("net", "net"),
            ("testedGross", "tested_gross"),
            ("testedNet", "tested_net"),
        ):
            assert np.array_equal(line_table.column(stored).to_numpy(), getattr(result, attr)), (cell_id, stored)
        assert np.array_equal(line_table.column("held").to_numpy(), result.held_per_day), cell_id
        arm_result = real.results[arm_id]
        offset = dailies1[0].component.start - line.start
        assert offset >= 0
        assert np.array_equal(arm_table.column("day").to_numpy(), grid[line.start :])
        for stored, attr in (
            ("gross", "gross"),
            ("cost", "cost"),
            ("funding", "funding"),
            ("netExFunding", "net_ex_funding"),
            ("net", "net"),
        ):
            expected = np.concatenate([np.zeros(offset), getattr(arm_result, attr)])
            assert np.array_equal(arm_table.column(stored).to_numpy(), expected), (arm_id, stored)
        assert arm_result.held_per_day is not None
        expected_held = np.concatenate([np.zeros(offset, dtype=np.int64), arm_result.held_per_day])
        assert np.array_equal(arm_table.column("held").to_numpy(), expected_held), arm_id
