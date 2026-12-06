"""The K1 declaration: what K1 reads, fixed before any K1 line is scored. SANDBOX, exploration, no claim.

K1 scores no new signal. A K1 line is the fixed-divisor average of the stored daily series of the delay-0 book cells of
one module, signal and direction (a family), its arm is the same average over the delay-1 cells, and its one control is
the flat baseline `k1-baseline-flat`. This file builds ONE JSON document that names the component runs K1 reads (X1 and
C1m always, XS2 by the date rule of ruling 2), the families with each declared cell's status in its module's scan and
whether it has a figure, the counts, the seeds, the fingerprints, the day grid, the extra charged ids and the code
digest. Its sha256 is written into the handover before any K1 line is scored. The registered K1 study will rebuild it at
its own commit and refuse to run on a different hash: this file builds the document, its hash, its reader and its
command, and not that rebuild.

    python -m sandbox.k1_declaration --out-root DIR --run MODULE=RUNID ... --scan-commit MODULE=HEX40 ...
        --module-declaration MODULE=PATH ... --code-digest HEX --calibration-merge-sha256 HEX
        --reads-spent 0 --owner-declines 0 --out FILE

The program reads no return and prints no figure. Of a component's `scan.json` it reads only `study`, `runId`,
`configHash`, `time`, and the `recordId` and `status` of each cell and the `recordId` of each qualifying element
(`read_status`). Of a component run it reads the run logs, the hashes of its artifacts and, through
`ComponentStore.has_figure`, whether `daily.parquet` holds a row group for a cell. The output of the command is counts
only and comes to the research lead first and alone (ruling 236).

Import rule (rulings 216 and 162, brief 33d section 6): at the top of this file only the standard library, `numpy`, the
package, `sandbox.bars` and the declaration and seed modules are imported. `k1_components`, `scan`, `runner`, `runlog`
and `calibrate_k1` are imported on use through the small helpers below, so that the later `scan.py` registry entry can
import this file at the top of `scan.py` without a cycle.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import re
import sys
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np

from sandbox import EXPLORE_END_MS, c1m_declaration, k1_seeds, x1_declaration, xs2_declaration
from sandbox.bars import DAY_MS

__all__ = [
    "BASELINE_ID",
    "CELL_FIELDS_READ",
    "DECLARATION_KEYS",
    "DIRECTIONS",
    "EXTRA_REASONS",
    "LABEL",
    "MIN_FIGURES",
    "MODULES",
    "MODULE_STUDY",
    "PLANNED_HELD",
    "PLANNED_KEY",
    "QUALIFYING_FIELDS_READ",
    "SCAN_FIELDS_READ",
    "SCHEMA",
    "SEEDS_IN_USE",
    "STATUS_NAMES",
    "STUDY_ID",
    "UNRUN_KEY",
    "Declaration",
    "DeclarationError",
    "StatusRead",
    "build_declaration",
    "build_parser",
    "charged_count",
    "common_grid",
    "counts_for",
    "declaration_hash",
    "declaration_json",
    "decide_xs2",
    "family_entry",
    "family_keys",
    "line_ids",
    "main",
    "read_declaration",
    "read_status",
    "status_counts",
]

# 1. Constants

STUDY_ID = "k1-combinations"
SCHEMA = "k1-declaration-1"
LABEL = "SANDBOX, exploration, no claim"
PLANNED_KEY = "k1_combinations"  # the key of scan.PLANNED_BRIEFS (value 61)
UNRUN_KEY = "k1_combinations_unrun"  # the key that holds the held count minus the declared count
PLANNED_HELD = 61  # ruling 127: held, never lowered, never raised
MODULES = k1_seeds.MODULES
DIRECTIONS = k1_seeds.DIRECTIONS
BASELINE_ID = k1_seeds.BASELINE_ID
MIN_FIGURES = 8  # Amendment 3 draft 11, definition paragraph: fewer than 8 cells with a figure is not eligible
MODULE_STUDY = {"x1": "x1_cross_section", "c1m": "c1m_carry_positioning", "xs2": "xs2_flow_activity"}
STATUS_NAMES = ("excluded", "eligible", "ineligible")
EXTRA_REASONS = ("qualifyingCell", "fewFigures", "otherDirection")
SEEDS_IN_USE = k1_seeds.RESERVED_SEEDS  # ruling 162: re-exported so the study brief's name resolves

# What `read_status` reads of a scan record, and nothing else.
SCAN_FIELDS_READ = ("study", "runId", "configHash", "time", "cells", "qualifying")
CELL_FIELDS_READ = ("recordId", "status")
QUALIFYING_FIELDS_READ = ("recordId",)

DECLARATION_KEYS = tuple(
    sorted(
        (
            "calibration",
            "codeDigest",
            "counts",
            "dayGrid",
            "declined",
            "extraChargedIds",
            "families",
            "label",
            "lines",
            "modules",
            "parameters",
            "schema",
            "seeds",
            "study",
            "xs2",
        )
    )
)

_XS2_RULE = "XS2 is in when its registered study run ended on or before the day C1m's scan ended, never added later"
_TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", re.ASCII)
_HEX64_RE = re.compile(r"[0-9a-f]{64}", re.ASCII)
_COMMIT_RE = re.compile(r"[0-9a-f]{40}", re.ASCII)
_PARTS = ("x1", "c1m", "xs2")


class DeclarationError(ValueError):
    """A refusal of the K1 declaration. The message is one line and shows no value of the data."""


def _is_plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _first_line(exc: BaseException) -> str:
    lines = str(exc).splitlines()
    return lines[0] if lines else type(exc).__name__


def _check_hex64(value: object, what: str) -> str:
    if not isinstance(value, str) or _HEX64_RE.fullmatch(value) is None:
        raise DeclarationError(f"{what} must be 64 lowercase hex characters")
    return value


def _check_time(value: object, what: str) -> str:
    if not isinstance(value, str) or _TIME_RE.fullmatch(value) is None:
        raise DeclarationError(f"{what} is not a time of the form YYYY-MM-DDTHH:MM:SSZ")
    return value


# 2. Modules imported on use (the cycle rule)


def _components() -> Any:
    """`sandbox.k1_components`, imported on use: it imports `sandbox.scan`, which will import this file."""
    return importlib.import_module("sandbox.k1_components")


def _scan() -> Any:
    return importlib.import_module("sandbox.scan")


def _runner() -> Any:
    return importlib.import_module("sandbox.runner")


def _runlog() -> Any:
    return importlib.import_module("sandbox.runlog")


def _calibrate() -> Any:
    return importlib.import_module("sandbox.calibrate_k1")


def _foreign_errors() -> tuple[type[BaseException], ...]:
    """The refusals of the other modules that this file re-raises as `DeclarationError`."""
    return (
        _components().ComponentError,
        _scan().ScanError,
        _runner().RunnerError,
        k1_seeds.SeedError,
        xs2_declaration.DeclarationError,
    )


def _refusal(exc: BaseException, module: str | None) -> DeclarationError:
    text = _first_line(exc)
    if module is not None and not text.startswith(f"{module}:"):
        text = f"{module}: {text}"
    return DeclarationError(text)


def _call(module: str | None, function: Callable[..., Any], *args: Any) -> Any:
    """Call a function of another module and re-raise its refusals as a one-line `DeclarationError`."""
    errors = _foreign_errors()
    try:
        return function(*args)
    except errors as exc:
        raise _refusal(exc, module) from exc


# 3. Pure functions


def _check_kept(xs2_signals: object) -> tuple[str, ...]:
    if isinstance(xs2_signals, str) or not isinstance(xs2_signals, Sequence):
        raise DeclarationError("xs2_signals must be a sequence of signal names")
    names = list(xs2_signals)
    declared = tuple(xs2_declaration.SIGNALS)
    if any(not isinstance(name, str) for name in names):
        raise DeclarationError("xs2_signals must hold signal names")
    if any(name not in declared for name in names):
        raise DeclarationError("xs2_signals names a signal that XS2 does not declare")
    if len(set(names)) != len(names):
        raise DeclarationError("xs2_signals repeats a signal")
    if names != [name for name in declared if name in names]:
        raise DeclarationError("xs2_signals must follow the order of the declared signals")
    return tuple(names)


def family_keys(xs2_signals: Sequence[str] = ()) -> tuple[tuple[str, str, str], ...]:
    """`(module, signal, direction)` of every family in the declared order: X1, C1m, then the kept signals of XS2.

    `xs2_signals` is the kept signals of XS2's declaration of record, `()` means XS2 is out.
    """
    kept = _check_kept(xs2_signals)
    out: list[tuple[str, str, str]] = []
    for module, signals in (
        ("x1", tuple(x1_declaration.SIGNALS)),
        ("c1m", tuple(c1m_declaration.BOOK_SIGNALS)),
        ("xs2", kept),
    ):
        for signal in signals:
            for direction in DIRECTIONS:
                out.append((module, signal, direction))
    return tuple(out)


def line_ids(xs2_signals: Sequence[str] = ()) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """`(delay-0 ids, arm ids)` in the order of `family_keys`."""
    keys = family_keys(xs2_signals)
    try:
        zero = tuple(k1_seeds.line_id(module, signal, direction, 0) for module, signal, direction in keys)
        arms = tuple(k1_seeds.line_id(module, signal, direction, 1) for module, signal, direction in keys)
    except ValueError as exc:
        raise DeclarationError(f"a family key is refused as a line id ({_first_line(exc)})") from exc
    return zero, arms


def charged_count(f: int) -> int:
    """`4 * f + 1`: two delay-0 lines and two arms for each of the f (module, signal) pairs, and the baseline."""
    if not _is_plain_int(f) or f < 1:
        raise DeclarationError("f must be a plain int of at least 1")
    return 4 * f + 1


def counts_for(xs2_signals: Sequence[str] = ()) -> dict[str, int]:
    f = len(family_keys(xs2_signals)) // 2
    charged = charged_count(f)
    if charged > PLANNED_HELD:
        raise DeclarationError("the charged count would exceed the held planned count, which is never raised")
    return {
        "f": f,
        "delay0Lines": 2 * f,
        "armLines": 2 * f,
        "baselines": 1,
        "charged": charged,
        "planned": PLANNED_HELD,
        "unrun": PLANNED_HELD - charged,
    }


def decide_xs2(c1m_scan_end: str, xs2_run_ends: Sequence[str]) -> bool:
    """XS2 is in if and only if some complete run of XS2 ended on or before the UTC day on which C1m's scan ended."""
    _check_time(c1m_scan_end, "the end of C1m's scan")
    if isinstance(xs2_run_ends, str) or not isinstance(xs2_run_ends, Sequence):
        raise DeclarationError("the XS2 run ends must be a sequence of times")
    day = c1m_scan_end[:10]
    result = False
    for end in xs2_run_ends:
        _check_time(end, "the end of an XS2 run")
        if end[:10] <= day:
            result = True
    return result


def _check_one_grid(grid: object, who: str) -> np.ndarray:
    if not isinstance(grid, np.ndarray) or grid.dtype != np.int64 or grid.ndim != 1 or grid.shape[0] < 1:
        raise DeclarationError(f"{who}: the day grid must be a non-empty 1-D int64 array")
    if int(grid[0]) % DAY_MS != 0:
        raise DeclarationError(f"{who}: the first day of the grid must be a UTC midnight")
    if not bool(np.all(np.diff(grid) == DAY_MS)):
        raise DeclarationError(f"{who}: the grid must hold consecutive days")
    if int(grid[-1]) + DAY_MS > EXPLORE_END_MS:
        raise DeclarationError(f"{who}: the last day of the grid must close at or before the end of exploration")
    return grid


def common_grid(grids: Mapping[str, np.ndarray]) -> np.ndarray:
    """The one day grid of the modules in (a copy). The checks are those of `k1_components._check_grid`."""
    if not isinstance(grids, Mapping) or len(grids) == 0:
        raise DeclarationError("common_grid needs the day grid of at least one module")
    first_name: str | None = None
    first: np.ndarray | None = None
    for module, grid in grids.items():
        checked = _check_one_grid(grid, str(module))
        if first is None:
            first_name, first = str(module), checked
        elif not np.array_equal(first, checked):
            raise DeclarationError(f"{first_name} and {module}: the day grids differ")
    assert first is not None
    return first.copy()


def family_entry(
    family: Any,
    status: Mapping[str, str],
    figures: Mapping[str, bool],
    qualifying: Collection[str],
) -> dict[str, Any]:
    """One family of the document (section 4.4).

    `family` is a `k1_components.Family`, read only through its attributes `module`, `signal`, `direction`, `cells`,
    `arms` and `n`, plus its method `line_id(delay)`. `status` maps a cell id to its status in its module's scan,
    `figures` maps it to whether `daily.parquet` holds a row group for it, `qualifying` holds the ids of the cells that
    qualified. The function does not decide the reason `otherDirection`: `build_declaration` applies it to the pair.
    """
    module = family.module
    cells: list[dict[str, Any]] = []
    with_figure = 0
    qualifying_cells = 0
    for cell_id, arm_id in zip(family.cells, family.arms, strict=True):
        if cell_id not in status or status[cell_id] not in STATUS_NAMES:
            raise DeclarationError(f"{module}: a declared cell has no status in its module's scan record")
        if cell_id not in figures or not isinstance(figures[cell_id], bool):
            raise DeclarationError(f"{module}: a declared cell has no figure flag")
        cell_status = status[cell_id]
        figure = figures[cell_id]
        if cell_status == "eligible" and not figure:
            raise DeclarationError(
                f"{module}: the scan record and the stored run disagree: a cell is eligible and has no figure"
            )
        if figure:
            with_figure += 1
        if cell_id in qualifying:
            qualifying_cells += 1
        cells.append({"id": cell_id, "arm": arm_id, "status": cell_status, "figure": figure})
    reasons: list[str] = []
    if qualifying_cells > 0:
        reasons.append("qualifyingCell")
    if with_figure < MIN_FIGURES:
        reasons.append("fewFigures")
    return {
        "module": module,
        "signal": family.signal,
        "direction": family.direction,
        "n": int(family.n),
        "lineId": family.line_id(0),
        "armId": family.line_id(1),
        "cells": cells,
        "withFigure": with_figure,
        "qualifyingCells": qualifying_cells,
        "extra": len(reasons) > 0,
        "extraReasons": reasons,
    }


def status_counts(entries: Sequence[Mapping[str, Any]], qualifying: Collection[str]) -> dict[str, int]:
    """Counts over the cells of the given family entries (all of one module). No id is returned."""
    counts = {
        "cells": 0,
        "excluded": 0,
        "eligible": 0,
        "ineligibleNoFigure": 0,
        "ineligibleFigure": 0,
        "qualifying": 0,
    }
    for entry in entries:
        for cell in entry["cells"]:
            counts["cells"] += 1
            if cell["status"] == "excluded":
                counts["excluded"] += 1
            elif cell["status"] == "eligible":
                counts["eligible"] += 1
            elif cell["figure"]:
                counts["ineligibleFigure"] += 1
            else:
                counts["ineligibleNoFigure"] += 1
            if cell["id"] in qualifying:
                counts["qualifying"] += 1
    return counts


# 4. The status read (rulings 76, 88, 99, 226, 231, 237)


@dataclass(frozen=True)
class StatusRead:
    study: str
    run_id: str
    config_hash: str
    scan_end: str
    record_sha256: str
    cell_status: Mapping[str, str] = field(repr=False)  # a MappingProxyType, recordId to status
    qualifying_ids: frozenset[str] = field(repr=False)  # the recordIds of the `qualifying` list, nothing beside them


def _text_field(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise DeclarationError(f"the scan record lacks a field the status read needs: {name}")
    return value


def _status_from(record: dict[str, Any], record_sha256: str) -> StatusRead:
    """All the reading of a parsed scan record. It touches the keys of `SCAN_FIELDS_READ`, `CELL_FIELDS_READ` and
    `QUALIFYING_FIELDS_READ` by subscript after an `in` test, and nothing else of the record, a cell or a qualifying
    element (ruling 237). It shows no value of the record in a message."""
    if not isinstance(record, dict):
        raise DeclarationError("the scan record is not a JSON object")
    for name in SCAN_FIELDS_READ:
        if name not in record:
            raise DeclarationError(f"the scan record lacks a field the status read needs: {name}")
    study = _text_field(record["study"], "study")
    run_id = _text_field(record["runId"], "runId")
    config_hash = _text_field(record["configHash"], "configHash")
    scan_end = _text_field(record["time"], "time")
    if _TIME_RE.fullmatch(scan_end) is None:
        raise DeclarationError("the scan record lacks a field the status read needs: time")
    cells = record["cells"]
    qualifying = record["qualifying"]
    if not isinstance(cells, list):
        raise DeclarationError("the scan record lacks a field the status read needs: cells")
    if not isinstance(qualifying, list):
        raise DeclarationError("the scan record lacks a field the status read needs: qualifying")
    cell_status: dict[str, str] = {}
    for cell in cells:
        if not isinstance(cell, dict):
            raise DeclarationError("a cell of the scan record is not an object")
        if "recordId" not in cell or "status" not in cell:
            raise DeclarationError("a cell of the scan record lacks recordId or status")
        cell_id = cell["recordId"]
        cell_state = cell["status"]
        if not isinstance(cell_id, str) or not isinstance(cell_state, str):
            raise DeclarationError("a cell of the scan record has a recordId or status that is not text")
        if cell_state not in STATUS_NAMES:
            raise DeclarationError("a cell of the scan record has a status outside the three names")
        if cell_id in cell_status:
            raise DeclarationError("a recordId repeats in the cells of the scan record")
        cell_status[cell_id] = cell_state
    qualifying_ids: set[str] = set()
    for element in qualifying:
        if not isinstance(element, dict):
            raise DeclarationError("an element of the qualifying list is not an object")
        if "recordId" not in element:
            raise DeclarationError("an element of the qualifying list lacks recordId")
        element_id = element["recordId"]
        if not isinstance(element_id, str):
            raise DeclarationError("an element of the qualifying list has a recordId that is not text")
        if element_id in qualifying_ids:
            raise DeclarationError("a recordId repeats in the qualifying list of the scan record")
        qualifying_ids.add(element_id)
    return StatusRead(
        study=study,
        run_id=run_id,
        config_hash=config_hash,
        scan_end=scan_end,
        record_sha256=record_sha256,
        cell_status=MappingProxyType(cell_status),
        qualifying_ids=frozenset(qualifying_ids),
    )


def read_status(path: str | Path) -> StatusRead:
    """The one place where a K1 program opens a component's `scan.json`. See `_status_from` for what it reads."""
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError as exc:
        raise DeclarationError("the scan record does not exist: the scan has not ended") from exc
    except OSError as exc:
        raise DeclarationError("the scan record cannot be read") from exc
    record_sha256 = hashlib.sha256(raw).hexdigest()
    try:
        record = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DeclarationError("the scan record is not valid JSON") from exc
    return _status_from(record, record_sha256)


# 5. The document


@dataclass(frozen=True)
class Declaration:
    mapping: Mapping[str, Any]  # the document, already plain dict, list, str, int, bool, None

    def as_mapping(self) -> dict[str, Any]:
        """A deep copy of `mapping`."""
        copied = _plain_copy(self.mapping)
        assert isinstance(copied, dict)
        return copied


def _plain_copy(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _plain_copy(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_copy(item) for item in value]
    return value


def declaration_json(declaration: Declaration) -> str:
    """The canonical JSON: sorted keys, no spaces, `allow_nan=False`."""
    return json.dumps(declaration.as_mapping(), sort_keys=True, separators=(",", ":"), allow_nan=False)


def declaration_hash(declaration: Declaration) -> str:
    """The sha256 of `declaration_json`."""
    return hashlib.sha256(declaration_json(declaration).encode("utf-8")).hexdigest()


def read_declaration(path: str | Path, expected_sha256: str) -> dict[str, Any]:
    """Read a declaration file, refusing it before parsing unless its sha256 is `expected_sha256`. Imports nothing."""
    what = "the declaration file"
    _check_hex64(expected_sha256, "the expected hash")
    raw = Path(path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise DeclarationError(f"{what} differs from the expected hash")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DeclarationError(f"{what} is not valid JSON") from exc
    if not isinstance(data, dict) or set(data) != set(DECLARATION_KEYS):
        raise DeclarationError(f"{what} must be an object with exactly the declaration keys")
    if data["study"] != STUDY_ID:
        raise DeclarationError(f"{what}: study is not {STUDY_ID}")
    if data["schema"] != SCHEMA:
        raise DeclarationError(f"{what}: schema is not {SCHEMA}")
    return data


# 6. Binding one module


@dataclass(frozen=True, eq=False)
class _Module:
    module: str
    entry: dict[str, Any]  # the object of section 4.3
    entries: list[dict[str, Any]]  # the family entries of section 4.4
    grid: np.ndarray
    kept: tuple[str, ...]
    run_end: str
    scan_end: str


def _canonical_sha256(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _run_end(rows: Sequence[Mapping[str, Any]], module: str) -> str:
    """The largest `finished` string over the rows of a run."""
    ends: list[str] = []
    for row in rows:
        finished = row.get("finished")
        if not isinstance(finished, str) or _TIME_RE.fullmatch(finished) is None:
            raise DeclarationError(f"{module}: a row of the run has no finished time of the form YYYY-MM-DDTHH:MM:SSZ")
        ends.append(finished)
    return max(ends)


def _parse_object(raw: bytes, what: str) -> dict[str, Any]:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DeclarationError(f"{what} is not valid JSON") from exc
    if not isinstance(data, dict):
        raise DeclarationError(f"{what} is not a JSON object")
    return data


def _module_declaration(module: str, path: str | Path, expected: str) -> tuple[dict[str, Any], str]:
    """The module's declaration file: its bytes are hashed against the config's `declarationHash` and then parsed.

    The mappings of all three declarations hold `exclusion`, `fingerprints` and `codeDigest`. XS2's is read with its own
    reader, because that reader checks the keys and the study of its own document.
    """
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise DeclarationError(f"{module}: the module declaration file cannot be read") from exc
    digest = hashlib.sha256(raw).hexdigest()
    if digest != expected:
        raise DeclarationError(f"{module}: the module declaration file differs from the declarationHash of the config")
    if module == "xs2":
        mapping = _call(module, xs2_declaration.read_declaration, path, digest)
    else:
        mapping = _parse_object(raw, f"{module}: the module declaration file")
    exclusion = mapping.get("exclusion")
    if not isinstance(exclusion, dict):
        raise DeclarationError(f"{module}: the module declaration has no exclusion record")
    for name in ("classesSha256", "exchangeInfoSha256"):
        _check_hex64(exclusion.get(name), f"{module}: the module declaration's exclusion {name}")
    fingerprints = mapping.get("fingerprints")
    if not isinstance(fingerprints, dict):
        raise DeclarationError(f"{module}: the module declaration has no fingerprints record")
    for value in fingerprints.values():
        _check_hex64(value, f"{module}: a fingerprint of the module declaration")
    _check_hex64(mapping.get("codeDigest"), f"{module}: the module declaration's codeDigest")
    return mapping, digest


def _real_grid(module: str, config: dict[str, Any], row0: Mapping[str, Any]) -> np.ndarray:
    """The module's day grid, from its scan reader's market. Only a copy of the days is returned, so that the market is
    freed before the next module is bound (ruling 233). No test calls this function."""
    reader = importlib.import_module(_components()._spec_of(module).reader.__name__)
    try:
        market = reader.load(config, row0)
        days = np.asarray(market.prepared.panel.days, dtype=np.int64).copy()
    except Exception as exc:
        raise DeclarationError(f"{module}: the market of the run cannot be loaded ({type(exc).__name__})") from exc
    del market
    return days


def _intent_sha256(out_root: Path, logged: str, run_id: str, module: str) -> str:
    rows, _ = _runlog().read_jsonl(out_root / _runlog().INTENTS_FILE)
    lines = [line for line in rows if line.get("study") == logged and line.get("runId") == run_id]
    if len(lines) != 1:
        raise DeclarationError(f"{module}: the intent log does not hold exactly one line for the run")
    return _canonical_sha256(lines[0])


def _bind_module(
    out_root: Path,
    module: str,
    run_id: str,
    scan_commit: str,
    declaration_path: str | Path,
    *,
    grid_of: Callable[[str, dict[str, Any], Mapping[str, Any]], np.ndarray] | None,
    fingerprint_of: Callable[[Sequence[dict[str, Any]]], list[dict[str, str]]] | None,
) -> _Module:
    """Bind one module's run, scan record and declaration (section 5.5). The only place a store is opened."""
    errors = _foreign_errors()
    components = _components()
    scan_module = _scan()
    study_key = MODULE_STUDY[module]
    spec = scan_module.STUDIES[study_key]
    # 1. The run, checked against its run log and the hashes of its artifacts.
    try:
        bound = components.bind_run(out_root, module, run_id)
    except errors as exc:
        raise _refusal(exc, module) from exc
    # 2. The run pick.
    picks = [
        pick for pick in _call(module, scan_module.complete_runs, out_root, spec.logged_name) if pick.run_id == run_id
    ]
    if len(picks) != 1:
        raise DeclarationError(f"{module}: the run is not exactly one complete run in the run log")
    pick = picks[0]
    row0 = pick.rows[0]
    run_end = _run_end(pick.rows, module)
    # 3. The config, its hash and the fingerprints of its datasets.
    config = _call(module, spec.config_of, bound.run_dir)
    if not isinstance(config, dict):
        raise DeclarationError(f"{module}: the config of the run is not an object")
    runner = _runner()
    if _call(module, runner.config_hash, config) != bound.config_hash:
        raise DeclarationError(f"{module}: the config of the run does not give its configHash")
    fingerprint = fingerprint_of if fingerprint_of is not None else runner.fingerprint
    datasets = _call(module, fingerprint, config["datasets"])
    recorded = row0.get("datasets")
    if not isinstance(recorded, list) or any(not isinstance(entry, dict) for entry in recorded):
        raise DeclarationError(f"{module}: the run records no list of dataset fingerprints")
    if [dict(entry) for entry in datasets] != [dict(entry) for entry in recorded]:
        raise DeclarationError(f"{module}: the datasets do not have the fingerprints that the run recorded")
    # 4. The module declaration of record.
    config_declaration_hash = _check_hex64(
        config.get("declarationHash"), f"{module}: the declarationHash of the config"
    )
    declaration, declaration_sha = _module_declaration(module, declaration_path, config_declaration_hash)
    kept: tuple[str, ...] = ()
    if module == "xs2":
        kept = tuple(_call(module, xs2_declaration.declared_kept, declaration))
    # 5. The scan record.
    scan_path = out_root / scan_module.SCANS_DIR / study_key / scan_module.SCAN_JSON
    try:
        status = read_status(scan_path)
    except DeclarationError as exc:
        raise _refusal(exc, module) from exc
    if status.study != study_key or status.run_id != bound.run_id or status.config_hash != bound.config_hash:
        raise DeclarationError(f"{module}: the scan record does not belong to the bound run")
    if status.scan_end < run_end:
        raise DeclarationError(f"{module}: the scan record ends before its run")
    # 6. The families.
    if module == "xs2":
        families = _call(module, lambda: components.families(module, xs2_signals=kept))
    else:
        families = _call(module, components.families, module)
    got = [(family.module, family.signal, family.direction) for family in families]
    want = [key for key in family_keys(kept) if key[0] == module]
    if got != want:
        raise DeclarationError(f"{module}: the families of the loader differ from the declared family keys")
    # 7. The store: the only place one is opened, on the run bound above (ruling 220).
    try:
        store = components.ComponentStore(bound.module, bound.run_dir)
    except errors as exc:
        raise _refusal(exc, module) from exc
    # 8. The figures: whether the daily file holds a row group of the id, nothing else of the store.
    figures = {cell_id: bool(store.has_figure(cell_id)) for family in families for cell_id in family.cells}
    del store
    # 9. The entries.
    entries = [family_entry(family, status.cell_status, figures, status.qualifying_ids) for family in families]
    # 10. The statuses.
    excluded = sum(1 for entry in entries for cell in entry["cells"] if cell["status"] == "excluded")
    if excluded > 0:
        noun = "cell" if excluded == 1 else "cells"
        raise DeclarationError(
            f"{excluded} {noun} of module {module} are excluded in their scan: the declaration stops"
        )
    if any(entry["withFigure"] == 0 for entry in entries):
        raise DeclarationError(f"{module}: a family with no figure has no line: the lead rules")
    # 11. The module's day grid.
    grid_function = grid_of if grid_of is not None else _real_grid
    grid = _check_one_grid(grid_function(module, config, row0), module)
    entry = {
        "module": module,
        "studyKey": study_key,
        "loggedName": spec.logged_name,
        "runFolder": bound.run_dir.relative_to(out_root).as_posix(),
        "runId": bound.run_id,
        "commit": bound.commit,
        "configHash": bound.config_hash,
        "runLogSha256": _canonical_sha256([dict(row) for row in pick.rows]),
        "intentSha256": _intent_sha256(out_root, spec.logged_name, run_id, module),
        "runEnd": run_end,
        "datasets": [dict(item) for item in recorded],
        "artifacts": [{"path": path, "sha256": digest} for path, digest in bound.artifacts],
        "declarationSha256": declaration_sha,
        "declarationCodeDigest": declaration["codeDigest"],
        "exclusion": {
            "classesSha256": declaration["exclusion"]["classesSha256"],
            "exchangeInfoSha256": declaration["exclusion"]["exchangeInfoSha256"],
        },
        "declarationFingerprints": dict(declaration["fingerprints"]),
        "scan": {
            "studyKey": study_key,
            "runId": status.run_id,
            "configHash": status.config_hash,
            "end": status.scan_end,
            "commitGivenIn": scan_commit,
            "recordSha256": status.record_sha256,
        },
        "statusCounts": status_counts(entries, status.qualifying_ids),
        "dayGrid": {"first": int(grid[0]), "last": int(grid[-1]), "days": int(grid.shape[0])},
    }
    return _Module(module, entry, entries, grid, kept, run_end, status.scan_end)


# 7. Building the declaration


def _check_arguments(
    out_root: object,
    runs: object,
    scan_commits: object,
    module_declarations: object,
    code_digest: object,
    calibration_merge_sha256: object,
    sealed_reads_spent: object,
    owner_declines: object,
) -> Path:
    if not isinstance(out_root, (str, Path)) or not Path(out_root).is_dir():
        raise DeclarationError("out_root must be an existing directory")
    for name, mapping in (
        ("runs", runs),
        ("scan_commits", scan_commits),
        ("module_declarations", module_declarations),
    ):
        if not isinstance(mapping, Mapping) or any(key not in MODULES for key in mapping):
            raise DeclarationError(f"{name} must be a mapping whose keys are K1 modules")
    assert isinstance(runs, Mapping) and isinstance(scan_commits, Mapping)
    assert isinstance(module_declarations, Mapping)
    if "x1" not in runs or "c1m" not in runs:
        raise DeclarationError("runs must name a run of x1 and of c1m")
    if set(scan_commits) != set(runs) or set(module_declarations) != set(runs):
        raise DeclarationError("scan_commits and module_declarations must have the modules of runs")
    for value in runs.values():
        if not isinstance(value, str) or not value:
            raise DeclarationError("a run id must be a non-empty string")
    for value in scan_commits.values():
        if not isinstance(value, str) or _COMMIT_RE.fullmatch(value) is None:
            raise DeclarationError("a scan commit must be 40 lowercase hex characters")
    _check_hex64(code_digest, "code_digest")
    _check_hex64(calibration_merge_sha256, "calibration_merge_sha256")
    for name, value in (("sealed_reads_spent", sealed_reads_spent), ("owner_declines", owner_declines)):
        if not _is_plain_int(value) or value != 0:
            raise DeclarationError(f"{name} must be the plain int 0")
    root = Path(out_root)
    scan_module = _scan()
    if sorted((root / scan_module.SCANS_DIR).glob(f"*/{scan_module.CLOSED_FILE}")):
        raise DeclarationError(
            "a closed neighbour set exists under the scans folder: the lead rules before a declaration is written"
        )
    return root


def _parameters() -> dict[str, Any]:
    """The values the study uses, read at call time. A name that is absent or not of its type is refused."""
    out: dict[str, Any] = {}
    for key, source, name in (
        ("nullResamples", x1_declaration, "NULL_RESAMPLES"),
        ("signDraws", x1_declaration, "SIGN_DRAWS"),
    ):
        value = getattr(source, name, None)
        if not _is_plain_int(value):
            raise DeclarationError(f"{name} is absent or not an integer")
        out[key] = value
    block = getattr(x1_declaration, "NULL_MEAN_BLOCK", None)
    if isinstance(block, bool) or not isinstance(block, float):
        raise DeclarationError("NULL_MEAN_BLOCK is absent or not a float")
    out["nullMeanBlock"] = repr(block)
    book = importlib.import_module("sandbox.book")
    for key, name in (("minStatDays", "MIN_STAT_DAYS"), ("signBlockDays", "SIGN_BLOCK_DAYS")):
        value = getattr(book, name, None)
        if not _is_plain_int(value):
            raise DeclarationError(f"book.{name} is absent or not an integer")
        out[key] = value
    tolerance = getattr(importlib.import_module("sandbox.k1_rules"), "TOL", None)
    if isinstance(tolerance, bool) or not isinstance(tolerance, float):
        raise DeclarationError("k1_rules.TOL is absent or not a float")
    out["tolerance"] = repr(tolerance)
    out["minFigures"] = MIN_FIGURES
    out["plannedHeld"] = PLANNED_HELD
    return out


def _design_texts() -> dict[str, list[str]]:
    texts = _calibrate().DESIGN_TEXTS
    if not isinstance(texts, Mapping) or set(texts) != set(_PARTS):
        raise DeclarationError("the calibration's design texts must hold exactly the parts x1, c1m and xs2")
    out: dict[str, list[str]] = {}
    for part in _PARTS:
        entry = texts[part]
        if (
            not isinstance(entry, (tuple, list))
            or len(entry) != 2
            or not isinstance(entry[0], str)
            or not entry[0]
            or not isinstance(entry[1], str)
            or _HEX64_RE.fullmatch(entry[1]) is None
        ):
            raise DeclarationError("a design text of the calibration is not a file name and a sha256")
        out[part] = [entry[0], entry[1]]
    return out


def _registered_xs2_runs(root: Path) -> dict[str, str]:
    """The complete runs of XS2 that follow the registered plan, each with its end (run id to end), in log order."""
    scan_module = _scan()
    spec = scan_module.STUDIES[MODULE_STUDY["xs2"]]
    out: dict[str, str] = {}
    for pick in _call("xs2", scan_module.complete_runs, root, spec.logged_name):
        if pick.planned_configurations == spec.planned_cells and pick.planned_ids == spec.charged_ids:
            out[pick.run_id] = _run_end(pick.rows, "xs2")
    return out


def _mark_extra(entries: list[dict[str, Any]]) -> None:
    """Ruling 88, A3.1, A3.4: if either direction of a (module, signal) pair has a reason, both are extra."""
    if len(entries) % 2 != 0:
        raise DeclarationError("the families do not come in pairs of directions")
    for index in range(0, len(entries), 2):
        pair = entries[index : index + 2]
        if (
            pair[0]["module"] != pair[1]["module"]
            or pair[0]["signal"] != pair[1]["signal"]
            or (pair[0]["direction"], pair[1]["direction"]) != tuple(DIRECTIONS)
        ):
            raise DeclarationError("the families do not come in pairs of directions")
        if any(entry["extra"] for entry in pair):
            for entry in pair:
                if not entry["extra"]:
                    entry["extra"] = True
                    entry["extraReasons"] = ["otherDirection"]


def build_declaration(
    out_root: str | Path,
    runs: Mapping[str, str],
    scan_commits: Mapping[str, str],
    module_declarations: Mapping[str, str | Path],
    *,
    code_digest: str,
    calibration_merge_sha256: str,
    sealed_reads_spent: int,
    owner_declines: int,
    grid_of: Callable[[str, dict[str, Any], Mapping[str, Any]], np.ndarray] | None = None,
    fingerprint_of: Callable[[Sequence[dict[str, Any]]], list[dict[str, str]]] | None = None,
) -> Declaration:
    """Build the K1 declaration. It stops at the first refusal and writes nothing (the command writes the file)."""
    # 1. Arguments.
    root = _check_arguments(
        out_root,
        runs,
        scan_commits,
        module_declarations,
        code_digest,
        calibration_merge_sha256,
        sealed_reads_spent,
        owner_declines,
    )
    # 2. Seed table, the two tables read as attributes at call time.
    try:
        k1_seeds.check_seed_table(k1_seeds.OWN_SEEDS, k1_seeds.SEEDS_OF_OTHERS)
    except k1_seeds.SeedError as exc:
        raise DeclarationError(_first_line(exc)) from exc
    # 3. X1, then C1m.
    bound: dict[str, _Module] = {}
    for module in ("x1", "c1m"):
        bound[module] = _bind_module(
            root,
            module,
            runs[module],
            scan_commits[module],
            module_declarations[module],
            grid_of=grid_of,
            fingerprint_of=fingerprint_of,
        )
    # 4. The date rule.
    c1m_scan_end = bound["c1m"].scan_end
    registered = _registered_xs2_runs(root)
    must_be_in = decide_xs2(c1m_scan_end, list(registered.values()))
    if must_be_in and "xs2" not in runs:
        raise DeclarationError("XS2 is in by the date rule: name its run, its scan and its declaration")
    if "xs2" in runs:
        if runs["xs2"] not in registered:
            raise DeclarationError("the named XS2 run is not a complete registered run")
        if registered[runs["xs2"]][:10] > c1m_scan_end[:10]:
            raise DeclarationError("the named XS2 run ended after the day C1m's scan ended")
    # 5. XS2 when it is in.
    if "xs2" in runs:
        bound["xs2"] = _bind_module(
            root,
            "xs2",
            runs["xs2"],
            scan_commits["xs2"],
            module_declarations["xs2"],
            grid_of=grid_of,
            fingerprint_of=fingerprint_of,
        )
    kept = bound["xs2"].kept if "xs2" in bound else ()
    # 6. The common grid.
    grid = common_grid({module: item.grid for module, item in bound.items()})
    # 7. The extra charged ids.
    entries = [entry for module in MODULES if module in bound for entry in bound[module].entries]
    _mark_extra(entries)
    extra_ids = [identifier for entry in entries if entry["extra"] for identifier in (entry["lineId"], entry["armId"])]
    cell_lines = [entry["lineId"] for entry in entries if not entry["extra"]]
    arm_lines = [entry["armId"] for entry in entries if not entry["extra"]]
    # 8. The counts and their identity.
    counts = counts_for(kept)
    counts["cellLines"] = len(cell_lines)
    counts["extraChargedIds"] = len(extra_ids)
    counts["modulesIn"] = len(bound)
    if 2 * counts["cellLines"] + counts["extraChargedIds"] + counts["baselines"] != counts["charged"]:
        raise DeclarationError("the cell lines and the extra charged ids do not add up to the charged count")
    # 9. Parameters and design texts.
    parameters = _parameters()
    design_texts = _design_texts()
    xs2_in = "xs2" in bound
    document: dict[str, Any] = {
        "calibration": {"designTexts": design_texts, "mergeSha256GivenIn": calibration_merge_sha256},
        "codeDigest": code_digest,
        "counts": counts,
        "dayGrid": {
            "first": int(grid[0]),
            "last": int(grid[-1]),
            "days": int(grid.shape[0]),
            "sha256": hashlib.sha256(grid.astype("<i8").tobytes()).hexdigest(),
        },
        "declined": {"ownerDeclines": 0, "sealedReadsSpent": 0},
        "extraChargedIds": extra_ids,
        "families": entries,
        "label": LABEL,
        "lines": {"armLines": arm_lines, "baseline": BASELINE_ID, "cellLines": cell_lines},
        "modules": [bound[module].entry for module in MODULES if module in bound],
        "parameters": parameters,
        "schema": SCHEMA,
        "seeds": {
            "calibrationX1": k1_seeds.CALIBRATION_SEED_X1,
            "moduleSeed": k1_seeds.MODULE_SEED,
            "signSeed": k1_seeds.SIGN_SEED,
            "calibrationTiming": k1_seeds.CALIBRATION_TIMING_SEED,
            "calibrationC1m": k1_seeds.CALIBRATION_SEED_C1M,
            "calibrationXs2": k1_seeds.CALIBRATION_SEED_XS2,
            "trialX1": k1_seeds.TRIAL_SEED_X1,
            "trialC1m": k1_seeds.TRIAL_SEED_C1M,
            "trialXs2": k1_seeds.TRIAL_SEED_XS2,
            "studyTiming": k1_seeds.STUDY_TIMING_SEED,
        },
        "study": STUDY_ID,
        "xs2": {
            "in": xs2_in,
            "rule": _XS2_RULE,
            "c1mScanEnd": c1m_scan_end,
            "runEnd": bound["xs2"].run_end if xs2_in else None,
            "keptSignals": list(kept),
            "declarationSha256": bound["xs2"].entry["declarationSha256"] if xs2_in else None,
        },
    }
    return Declaration(mapping=document)


# 8. Command line


def _parse_pairs(items: Sequence[str], option: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items:
        module, separator, value = item.partition("=")
        if not separator or not module:
            raise DeclarationError(f"{option} must read MODULE=VALUE")
        if module not in MODULES:
            raise DeclarationError(f"{option} names a module that is not a K1 module")
        if module in out:
            raise DeclarationError(f"{option} names a module twice")
        out[module] = value
    return out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.k1_declaration")
    parser.add_argument("--out-root", required=True)
    parser.add_argument("--run", action="append", default=[], metavar="MODULE=RUNID")
    parser.add_argument("--scan-commit", action="append", default=[], metavar="MODULE=HEX40")
    parser.add_argument("--module-declaration", action="append", default=[], metavar="MODULE=PATH")
    parser.add_argument("--code-digest", required=True)
    parser.add_argument("--calibration-merge-sha256", required=True)
    # Named without the word the sealed guard test refuses in an option: no option of the sandbox names the seal.
    parser.add_argument("--reads-spent", required=True, type=int)
    parser.add_argument("--owner-declines", required=True, type=int)
    parser.add_argument("--out", required=True)
    return parser


def _output_lines(document: Mapping[str, Any], written_sha256: str) -> list[str]:
    counts = document["counts"]
    grid = document["dayGrid"]
    lines = [f"sha256 {written_sha256}", "xs2 in" if document["xs2"]["in"] else "xs2 out"]
    for item in document["modules"]:
        c = item["statusCounts"]
        lines.append(
            f"status {item['module']} cells {c['cells']} excluded {c['excluded']} eligible {c['eligible']} "
            f"ineligible_no_figure {c['ineligibleNoFigure']} ineligible_figure {c['ineligibleFigure']} "
            f"qualifying {c['qualifying']}"
        )
    lines += [
        f"f {counts['f']}",
        f"delay0_lines {counts['delay0Lines']}",
        f"charged {counts['charged']}",
        f"planned {counts['planned']}",
        f"unrun {counts['unrun']}",
        f"cell_lines {counts['cellLines']}",
        f"extra_charged_ids {counts['extraChargedIds']}",
        f"day_grid first {grid['first']} last {grid['last']} days {grid['days']}",
    ]
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        declaration = build_declaration(
            args.out_root,
            _parse_pairs(args.run, "--run"),
            _parse_pairs(args.scan_commit, "--scan-commit"),
            _parse_pairs(args.module_declaration, "--module-declaration"),
            code_digest=args.code_digest,
            calibration_merge_sha256=args.calibration_merge_sha256,
            sealed_reads_spent=args.reads_spent,
            owner_declines=args.owner_declines,
        )
        text = declaration_json(declaration)
        # The file is created exclusively and only after the declaration is built and serialised, so a refusal leaves
        # none and an existing file is never overwritten.
        with Path(args.out).open("x", encoding="utf-8", newline="") as handle:
            handle.write(text)
    except DeclarationError as exc:
        print(f"declaration refused: {_first_line(exc)}", file=sys.stderr)
        return 2
    except FileExistsError:
        print("declaration refused: the output file exists", file=sys.stderr)
        return 2
    except Exception as exc:
        # The message of a loader error can hold a value of the data: only the type is printed.
        print(f"declaration failed: {type(exc).__name__}", file=sys.stderr)
        return 2
    print("\n".join(_output_lines(declaration.as_mapping(), hashlib.sha256(text.encode("utf-8")).hexdigest())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
