"""Tests for sandbox.k1_declaration: the K1 declaration, its status read, its hash and its command.

SANDBOX, exploration, no claim. Hand-made files under pytest's `tmp_path` only: no study is run, no panel is built and
no real data is read. This file builds no random generator and holds no seed: the daily columns of a fixture are fixed
arrays and the declaration reads no value of them. The numbers of the tests follow build brief 33e, section 11.2.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import importlib
import inspect
import json
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sandbox import (
    EXPLORE_END_MS,
    book,
    c1m_declaration,
    k1_components,
    k1_declaration,
    k1_seeds,
    runlog,
    runner,
    scan,
    x1_declaration,
    xs2_declaration,
)
from sandbox.bars import DAY_MS
from sandbox.k1_components import ComponentStore
from sandbox.k1_declaration import DeclarationError, StatusRead
from sandbox.studies import c1m_carry_positioning as c1m
from sandbox.studies import x1_cross_section as x1
from sandbox.studies import xs2_flow_activity as xs2

MODULES = ("x1", "c1m", "xs2")
STUDIES: dict[str, Any] = {"x1": x1, "c1m": c1m, "xs2": xs2}
REGISTRY = {"x1": "x1_cross_section", "c1m": "c1m_carry_positioning", "xs2": "xs2_flow_activity"}
LOGGED = {module: scan.STUDIES[REGISTRY[module]].logged_name for module in MODULES}
DAILY_SCHEMAS = {"x1": x1.DAILY_SCHEMA, "c1m": c1m.BOOK_DAILY_SCHEMA, "xs2": xs2.BOOK_DAILY_SCHEMA}
WEIGHTS_SCHEMAS = {"x1": x1.WEIGHTS_SCHEMA, "c1m": c1m.BOOK_WEIGHTS_SCHEMA, "xs2": xs2.BOOK_WEIGHTS_SCHEMA}
MARK = {b"mark": runlog.MARK.encode("utf-8")}
DAY0 = 18_262 * DAY_MS  # 2020-01-01 00:00 UTC
N_DAYS = 40
KEPT = ("tbi", "clv")
SIGNAL = {"x1": "ret", "c1m": "fdelta"}
FINISHED = {"x1": "2026-12-03T10:00:00Z", "c1m": "2026-12-05T10:00:00Z", "xs2": "2026-12-10T03:00:00Z"}
SCAN_TIME = {"x1": "2026-12-04T05:00:00Z", "c1m": "2026-12-10T05:00:00Z", "xs2": "2026-12-11T05:00:00Z"}
COMMITS = {"x1": "1" * 40, "c1m": "2" * 40, "xs2": "3" * 40}
RUN_COMMIT = "a" * 40
CODE_DIGEST = "c" * 64
MERGE_SHA = "d" * 64
HEX_A, HEX_B, HEX_C, HEX_D = "a1" * 32, "b2" * 32, "c3" * 32, "d4" * 32
MARKER_TEXT = "FIG-MARKER"
MARKER_DIGITS = ("123456789012", "987654321098")

EXPECTED_ALL = [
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


# Fixture helpers: parquet files


def _grid(n: int) -> np.ndarray:
    return DAY0 + np.arange(n, dtype=np.int64) * DAY_MS


def _columns(n: int) -> dict[str, Any]:
    """Fixed daily columns whose book identities hold exactly. The declaration reads no value of them."""
    gross = np.full(n, 0.001)
    cost = np.full(n, 0.0002)
    funding = np.zeros(n)
    net_ex_funding = gross - cost
    return {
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


def _table(schema: pa.Schema, columns: dict[str, Any]) -> pa.Table:
    return pa.table({field.name: pa.array(columns[field.name], field.type) for field in schema}, schema=schema)


def _write(path: Path, schema: pa.Schema, tables: list[pa.Table]) -> None:
    """One `write_table` call per row group, zstd, the `mark` entry in the schema metadata as the writers write it.
    An empty list gives a file with zero row groups."""
    with pq.ParquetWriter(path, schema.with_metadata(MARK), compression="zstd") as writer:
        for table in tables:
            writer.write_table(table)


def _daily_table(schema: pa.Schema, line: str, columns: dict[str, Any]) -> pa.Table:
    return _table(schema, {"cell": [line] * len(columns["day"]), **columns})


# Fixture helpers: families, runs, scan records


@dataclasses.dataclass(frozen=True)
class FakeFamily:
    module: str
    signal: str
    direction: str
    cells: tuple[str, ...]
    arms: tuple[str, ...]
    n: int

    def line_id(self, delay: int) -> str:
        return k1_seeds.line_id(self.module, self.signal, self.direction, delay)


def fake_family(module: str, signal: str, direction: str, n: int) -> FakeFamily:
    cells = tuple(f"{module}-{signal}-{direction}-c{i:03d}" for i in range(n))
    return FakeFamily(module, signal, direction, cells, tuple(f"{cell}-d1" for cell in cells), n)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def scan_record(
    rows: list[tuple[str, str]],
    qualifying: list[str],
    *,
    study: str,
    run_id: str,
    config_hash: str,
    time: str,
) -> dict[str, Any]:
    """A hand-made scan record: the six fields the status read needs, and figure-like fields that it must never touch.
    The marker strings and the long digit runs must appear nowhere in a declaration or in the command's output."""
    return {
        "study": study,
        "runId": run_id,
        "configHash": config_hash,
        "time": time,
        "cells": [
            {
                "recordId": record_id,
                "status": status,
                "series": f"{MARKER_TEXT}-series",
                "items": [f"{MARKER_TEXT}-items"],
                "sharpeMinusBenchmark": 0.123456789012,
                "reason": f"{MARKER_TEXT}-reason",
                "qualifies": True,
            }
            for record_id, status in rows
        ],
        "qualifying": [
            {"recordId": record_id, "rank": 1, "sharpeMinusBenchmark": 0.123456789012} for record_id in qualifying
        ],
        "nominee": f"{MARKER_TEXT}-nominee",
        "counts": {f"{MARKER_TEXT}-counts": 987654321098},
        "trials": 987654321098,
        "seed": 987654321098,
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
    cells_with_figure: list[str],
    finished: str,
    declaration: dict[str, Any],
) -> dict[str, Any]:
    """A hand-made run that the real functions accept: the run log lines, `config.json`, real parquet files with the
    module's schemas, the other artifacts as a few bytes, and `result.json`."""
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
        [_daily_table(daily_schema, cell, _columns(N_DAYS)) for cell in cells_with_figure],
    )
    _write(run_dir / study.WEIGHTS_FILE, WEIGHTS_SCHEMAS[module], [])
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
        "declaration_sha": declaration_sha,
        "rows": rows,
        "intent": intent,
        "artifacts": artifacts,
        "finished": finished,
    }


def default_declaration(module: str) -> dict[str, Any]:
    """The mapping of a module declaration of record, with the three keys the K1 declaration reads."""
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
    body["axes"] = {"keptSignals": list(KEPT)}
    return body


@dataclasses.dataclass
class World:
    out: Path
    families: dict[str, tuple[FakeFamily, ...]]
    info: dict[str, dict[str, Any]]
    runs: dict[str, str]
    commits: dict[str, str]
    declarations: dict[str, Path]


def make_world(
    tmp_path: Path,
    *,
    xs2_in: bool = False,
    xs2_registered: bool = True,
    n: int = 3,
    figureless: tuple[str, ...] = (),
    statuses: dict[str, str] | None = None,
    qualifying: tuple[str, ...] = (),
    xs2_finished: str = FINISHED["xs2"],
    declarations: dict[str, dict[str, Any]] | None = None,
    tag: str = "",
) -> World:
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    families: dict[str, tuple[FakeFamily, ...]] = {
        module: tuple(fake_family(module, SIGNAL[module], direction, n) for direction in k1_seeds.DIRECTIONS)
        for module in ("x1", "c1m")
    }
    if xs2_in:
        families["xs2"] = tuple(
            fake_family("xs2", signal, direction, n) for signal in KEPT for direction in k1_seeds.DIRECTIONS
        )
    info: dict[str, dict[str, Any]] = {}
    for module, module_families in families.items():
        cells = [cell for family in module_families for cell in family.cells]
        with_figure = [cell for cell in cells if cell not in figureless]
        if module == "xs2":
            run_cells = sorted(scan.STUDIES[REGISTRY["xs2"]].charged_ids) if xs2_registered else ["xs2-a", "xs2-b"]
        else:
            run_cells = cells
        record = write_run(
            tmp_path,
            out,
            module,
            f"run-{module}{tag}",
            cells=run_cells,
            cells_with_figure=with_figure,
            finished=xs2_finished if module == "xs2" else FINISHED[module],
            declaration=(declarations or {}).get(module, default_declaration(module)),
        )
        record["scan_rows"] = [(cell, (statuses or {}).get(cell, "ineligible")) for cell in cells]
        record["qualifying"] = [cell for cell in qualifying if cell in cells]
        record["scan_time"] = SCAN_TIME[module]
        record["scan_path"] = out / "scans" / REGISTRY[module] / "scan.json"
        info[module] = record
        write_scan(
            record["scan_path"],
            record["scan_rows"],
            record["qualifying"],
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
    )


def rewrite_scan(world: World, module: str, **override: Any) -> None:
    record = world.info[module]
    values = {
        "rows": record["scan_rows"],
        "qualifying": record["qualifying"],
        "study": REGISTRY[module],
        "run_id": record["run_id"],
        "config_hash": record["config_hash"],
        "time": record["scan_time"],
    }
    values.update(override)
    write_scan(
        record["scan_path"],
        values.pop("rows"),
        values.pop("qualifying"),
        **values,
    )


def _stub_grid(module: str, config: dict[str, Any], row0: Any) -> np.ndarray:
    return _grid(N_DAYS)


def patch_world(monkeypatch: pytest.MonkeyPatch, world: World, *, min_figures: int | None = 2) -> None:
    """Families of 2 or 3 cells instead of 280, the keys that go with them, and a MIN_FIGURES the families can meet."""

    def fake_keys(xs2_signals: Any = ()) -> tuple[tuple[str, str, str], ...]:
        keys = [(module, SIGNAL[module], direction) for module in ("x1", "c1m") for direction in ("mom", "rev")]
        keys += [("xs2", signal, direction) for signal in xs2_signals for direction in ("mom", "rev")]
        return tuple(keys)

    def fake_families(module: str, *, xs2_signals: Any = None) -> tuple[FakeFamily, ...]:
        return world.families[module]

    monkeypatch.setattr(k1_declaration, "family_keys", fake_keys)
    monkeypatch.setattr(k1_components, "families", fake_families)
    if min_figures is not None:
        monkeypatch.setattr(k1_declaration, "MIN_FIGURES", min_figures)


def patch_main(monkeypatch: pytest.MonkeyPatch, world: World, **kwargs: Any) -> None:
    patch_world(monkeypatch, world, **kwargs)
    monkeypatch.setattr(k1_declaration, "_real_grid", _stub_grid)


def build(
    world: World,
    *,
    runs: dict[str, str] | None = None,
    commits: dict[str, str] | None = None,
    declarations: dict[str, Any] | None = None,
    out_root: Path | None = None,
    **over: Any,
) -> k1_declaration.Declaration:
    kwargs: dict[str, Any] = {
        "code_digest": CODE_DIGEST,
        "calibration_merge_sha256": MERGE_SHA,
        "sealed_reads_spent": 0,
        "owner_declines": 0,
        "grid_of": _stub_grid,
    }
    kwargs.update(over)
    return k1_declaration.build_declaration(
        world.out if out_root is None else out_root,
        world.runs if runs is None else runs,
        world.commits if commits is None else commits,
        world.declarations if declarations is None else declarations,
        **kwargs,
    )


def refusal(function: Callable[..., object], *args: Any, **kwargs: Any) -> str:
    """The text of the `DeclarationError` that the call must raise."""
    with pytest.raises(DeclarationError) as info:
        function(*args, **kwargs)
    return str(info.value)


def argv_of(world: World, out_file: Path, **over: str) -> list[str]:
    values = {"digest": CODE_DIGEST, "merge": MERGE_SHA, "sealed": "0", "declines": "0"}
    values.update(over)
    argv = ["--out-root", str(world.out)]
    for module in world.runs:
        argv += ["--run", f"{module}={world.runs[module]}"]
        argv += ["--scan-commit", f"{module}={world.commits[module]}"]
        argv += ["--module-declaration", f"{module}={world.declarations[module]}"]
    argv += ["--code-digest", values["digest"], "--calibration-merge-sha256", values["merge"]]
    argv += ["--reads-spent", values["sealed"], "--owner-declines", values["declines"]]
    argv += ["--out", str(out_file)]
    return argv


def write_declaration_file(path: Path, mapping: Any) -> str:
    text = json.dumps(mapping, sort_keys=True, separators=(",", ":"))
    path.write_text(text, encoding="utf-8")
    return _sha(text.encode("utf-8"))


def shell_document() -> dict[str, Any]:
    """A mapping with exactly the declaration keys, not a built declaration."""
    body: dict[str, Any] = {key: {} for key in k1_declaration.DECLARATION_KEYS}
    body["study"] = k1_declaration.STUDY_ID
    body["schema"] = k1_declaration.SCHEMA
    return body


# 1 to 5: constants and API


def test_01_all_lists_exactly_the_public_names_in_order() -> None:
    assert k1_declaration.__all__ == EXPECTED_ALL
    for name in EXPECTED_ALL:
        assert hasattr(k1_declaration, name), name


def test_02_the_constants_have_the_values_of_the_brief() -> None:
    assert k1_declaration.SCHEMA == "k1-declaration-1"
    assert k1_declaration.STUDY_ID == "k1-combinations"
    assert k1_declaration.LABEL == "SANDBOX, exploration, no claim"
    assert k1_declaration.PLANNED_KEY == "k1_combinations"
    assert k1_declaration.UNRUN_KEY == "k1_combinations_unrun"
    assert k1_declaration.PLANNED_HELD == 61
    assert k1_declaration.MIN_FIGURES == 8
    assert k1_declaration.STATUS_NAMES == ("excluded", "eligible", "ineligible")
    assert k1_declaration.EXTRA_REASONS == ("qualifyingCell", "fewFigures", "otherDirection")
    assert k1_declaration.SCAN_FIELDS_READ == ("study", "runId", "configHash", "time", "cells", "qualifying")
    assert k1_declaration.CELL_FIELDS_READ == ("recordId", "status")
    assert k1_declaration.QUALIFYING_FIELDS_READ == ("recordId",)
    assert k1_declaration.MODULES == k1_seeds.MODULES and k1_declaration.DIRECTIONS == k1_seeds.DIRECTIONS
    assert k1_declaration.BASELINE_ID == "k1-baseline-flat"
    assert list(k1_declaration.DECLARATION_KEYS) == sorted(k1_declaration.DECLARATION_KEYS)
    assert len(k1_declaration.DECLARATION_KEYS) == 15


def test_03_the_held_count_is_the_one_of_the_scan() -> None:
    assert k1_declaration.PLANNED_HELD == 61
    assert k1_declaration.PLANNED_KEY not in scan.PLANNED_BRIEFS
    assert (
        scan.STUDIES[k1_declaration.PLANNED_KEY].planned_cells + scan.PLANNED_BRIEFS[k1_declaration.UNRUN_KEY]
        == k1_declaration.PLANNED_HELD
    )


@pytest.mark.parametrize("module", MODULES)
def test_04_the_study_keys_are_the_registry_keys_of_the_loader(module: str) -> None:
    key = k1_declaration.MODULE_STUDY[module]
    assert key == k1_components._spec_of(module).registry_key
    assert key in scan.STUDIES


def test_05_the_error_is_a_value_error() -> None:
    assert issubclass(DeclarationError, ValueError)


# 6 to 14: family keys, line ids, counts


def test_06_family_keys_without_xs2_are_x1_then_c1m() -> None:
    keys = k1_declaration.family_keys()
    assert len(keys) == 22
    assert [key[0] for key in keys] == ["x1"] * 6 + ["c1m"] * 16
    assert list(x1_declaration.SIGNALS) == ["ret", "res", "high"]
    assert [(key[1], key[2]) for key in keys[:6]] == [
        (signal, direction) for signal in ("ret", "res", "high") for direction in ("mom", "rev")
    ]
    assert [(key[1], key[2]) for key in keys[6:]] == [
        (signal, direction) for signal in c1m_declaration.BOOK_SIGNALS for direction in ("mom", "rev")
    ]
    assert len(c1m_declaration.BOOK_SIGNALS) == 8


def test_07_family_keys_with_both_signals_end_with_xs2() -> None:
    keys = k1_declaration.family_keys(("tbi", "clv"))
    assert len(keys) == 26
    assert keys[-4:] == (
        ("xs2", "tbi", "mom"),
        ("xs2", "tbi", "rev"),
        ("xs2", "clv", "mom"),
        ("xs2", "clv", "rev"),
    )
    assert keys[:22] == k1_declaration.family_keys()


def test_08_family_keys_refuses_what_it_cannot_trust() -> None:
    for bad in ("tbi", ("nope",), ("tbi", "tbi"), ("clv", "tbi"), (1,), 5):
        refusal(k1_declaration.family_keys, bad)


def test_09_line_ids_are_the_seeds_ids_in_the_order_of_the_keys() -> None:
    zero, arms = k1_declaration.line_ids(("tbi", "clv"))
    keys = k1_declaration.family_keys(("tbi", "clv"))
    assert len(zero) == len(arms) == 26
    assert zero == tuple(k1_seeds.line_id(m, s, d, 0) for m, s, d in keys)
    assert arms == tuple(k1_seeds.line_id(m, s, d, 1) for m, s, d in keys)
    assert all(text.endswith("-d0") for text in zero) and all(text.endswith("-d1") for text in arms)
    for text, key in zip(zero, keys, strict=True):
        assert k1_seeds.parse_line_id(text) == (*key, 0)
    for text, key in zip(arms, keys, strict=True):
        assert k1_seeds.parse_line_id(text) == (*key, 1)


def test_10_charged_count_is_four_f_plus_one() -> None:
    assert k1_declaration.charged_count(13) == 53
    assert k1_declaration.charged_count(11) == 45
    for bad in (0, -1, True, 2.0):
        refusal(k1_declaration.charged_count, bad)


def test_11_counts_without_xs2() -> None:
    counts = k1_declaration.counts_for()
    assert counts == {
        "f": 11,
        "delay0Lines": 22,
        "armLines": 22,
        "baselines": 1,
        "charged": 45,
        "planned": 61,
        "unrun": 16,
    }
    assert list(counts) == ["f", "delay0Lines", "armLines", "baselines", "charged", "planned", "unrun"]


@pytest.mark.parametrize("kept", [("tbi",), ("clv",)])
def test_12_counts_with_one_kept_signal(kept: tuple[str, ...]) -> None:
    counts = k1_declaration.counts_for(kept)
    assert counts["f"] == 12 and counts["delay0Lines"] == 24 and counts["charged"] == 49 and counts["unrun"] == 12


def test_13_counts_with_both_signals() -> None:
    counts = k1_declaration.counts_for(("tbi", "clv"))
    assert counts["f"] == 13 and counts["delay0Lines"] == 26 and counts["charged"] == 53 and counts["unrun"] == 8


def test_14_counts_refuse_a_charged_count_above_the_held_count(monkeypatch: pytest.MonkeyPatch) -> None:
    six = ("aa", "bb", "cc", "dd", "ee", "ff")
    monkeypatch.setattr(xs2_declaration, "SIGNALS", six)
    # 11 pairs of X1 and C1m and six of XS2 give 4 * 17 + 1 = 69, above 61
    assert "held" in refusal(k1_declaration.counts_for, six)
    four = six[:4]
    monkeypatch.setattr(xs2_declaration, "SIGNALS", four)
    # 11 pairs of X1 and C1m and four of XS2 give 4 * 15 + 1 = 61, the held count itself
    at_the_limit = k1_declaration.counts_for(four)
    assert at_the_limit["charged"] == 61 and at_the_limit["unrun"] == 0


# 15: the common grid


def test_15_common_grid_returns_a_copy_and_refuses_every_defect() -> None:
    grids = {module: _grid(5) for module in MODULES}
    first = k1_declaration.common_grid(grids)
    assert np.array_equal(first, _grid(5))
    first[0] = 0
    assert np.array_equal(grids["x1"], _grid(5))
    last_closes_late = EXPLORE_END_MS - 2 * DAY_MS + np.arange(3, dtype=np.int64) * DAY_MS
    bad: dict[str, Any] = {
        "empty mapping": {},
        "a list": {"x1": _grid(5).tolist()},
        "floats": {"x1": _grid(5).astype(np.float64)},
        "two dimensions": {"x1": _grid(4).reshape(2, 2)},
        "no day": {"x1": np.empty(0, dtype=np.int64)},
        "not a midnight": {"x1": _grid(5) + 3_600_000},
        "a hole": {"x1": np.array([DAY0, DAY0 + DAY_MS, DAY0 + 3 * DAY_MS], dtype=np.int64)},
        "closes after the end": {"x1": last_closes_late},
        "other length": {"x1": _grid(5), "c1m": _grid(6)},
        "shifted by a day": {"x1": _grid(5), "c1m": _grid(5) + DAY_MS},
    }
    for name, value in bad.items():
        message = refusal(k1_declaration.common_grid, value)
        assert re.search(r"\d{5,}", message) is None, name
    assert "x1" in refusal(k1_declaration.common_grid, bad["a hole"])
    both = refusal(k1_declaration.common_grid, bad["shifted by a day"])
    assert "x1" in both and "c1m" in both
    closes_at_the_end = EXPLORE_END_MS - 3 * DAY_MS + np.arange(3, dtype=np.int64) * DAY_MS
    assert np.array_equal(k1_declaration.common_grid({"x1": closes_at_the_end}), closes_at_the_end)
    assert np.array_equal(k1_declaration.common_grid({"x1": _grid(1)}), _grid(1))


# 16 to 18: the date rule


def test_16_a_run_that_ended_on_the_day_of_the_scan_is_in() -> None:
    assert k1_declaration.decide_xs2("2026-12-10T05:00:00Z", ["2026-12-10T23:59:59Z"]) is True
    assert k1_declaration.decide_xs2("2026-12-10T05:00:00Z", ["2026-12-11T00:00:00Z"]) is False


def test_17_no_run_is_out_and_one_run_in_time_is_enough() -> None:
    assert k1_declaration.decide_xs2("2026-12-10T05:00:00Z", []) is False
    assert k1_declaration.decide_xs2("2026-12-10T05:00:00Z", ["2026-12-09T01:00:00Z", "2026-12-12T01:00:00Z"]) is True


def test_18_decide_xs2_refuses_what_is_not_a_time() -> None:
    good = "2026-12-10T05:00:00Z"
    for bad in ("2026-12-10T05:00:00", "2026-12-10", 5, "2026-12-10T05:00:00Z\n", "٢٠٢٦-١٢-١٠T٠٥:٠٠:٠٠Z"):
        refusal(k1_declaration.decide_xs2, bad, [good])
        refusal(k1_declaration.decide_xs2, good, [bad])
    refusal(k1_declaration.decide_xs2, good, good)


# 19 to 22b: the status read


def _write_record(tmp_path: Path, name: str = "scan.json") -> tuple[Path, bytes]:
    path = tmp_path / name
    write_scan(
        path,
        [("a", "eligible"), ("b", "ineligible"), ("c", "ineligible")],
        ["a", "c"],
        study="x1_cross_section",
        run_id="run-1",
        config_hash=HEX_A,
        time="2026-12-04T05:00:00Z",
    )
    return path, path.read_bytes()


def test_19_read_status_returns_the_statuses_the_ids_and_the_head(tmp_path: Path) -> None:
    path, raw = _write_record(tmp_path)
    status = k1_declaration.read_status(path)
    assert isinstance(status, StatusRead)
    assert isinstance(status.cell_status, MappingProxyType)
    assert dict(status.cell_status) == {"a": "eligible", "b": "ineligible", "c": "ineligible"}
    assert status.qualifying_ids == frozenset({"a", "c"})
    assert (status.study, status.run_id, status.config_hash, status.scan_end) == (
        "x1_cross_section",
        "run-1",
        HEX_A,
        "2026-12-04T05:00:00Z",
    )
    assert status.record_sha256 == _sha(raw)


def test_20_a_missing_record_says_the_scan_has_not_ended(tmp_path: Path) -> None:
    path = tmp_path / "nowhere" / "scan.json"
    message = refusal(k1_declaration.read_status, path)
    assert "has not ended" in message and str(path) not in message and "nowhere" not in message


def test_21_an_unreadable_record_is_refused_without_its_bytes(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_bytes(b"\xff\xfe\x00{")
    assert refusal(k1_declaration.read_status, path) == "the scan record is not valid JSON"
    _, raw = _write_record(tmp_path, "full.json")
    path.write_bytes(raw[:60])
    message = refusal(k1_declaration.read_status, path)
    assert message == "the scan record is not valid JSON" and raw[:30].decode("utf-8") not in message


def test_22b_status_from_is_private_and_read_status_returns_what_it_returns(tmp_path: Path) -> None:
    assert "_status_from" not in k1_declaration.__all__
    path, raw = _write_record(tmp_path)
    via_file = k1_declaration.read_status(path)
    via_record = k1_declaration._status_from(json.loads(raw), _sha(raw))
    assert (via_file.study, via_file.run_id, via_file.config_hash, via_file.scan_end, via_file.record_sha256) == (
        via_record.study,
        via_record.run_id,
        via_record.config_hash,
        via_record.scan_end,
        via_record.record_sha256,
    )
    assert dict(via_file.cell_status) == dict(via_record.cell_status)
    assert via_file.qualifying_ids == via_record.qualifying_ids


def test_22_a_record_with_a_defect_is_refused_by_field_name_and_without_the_value(tmp_path: Path) -> None:
    _, raw = _write_record(tmp_path)

    def changed(edit: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
        record = json.loads(raw)
        edit(record)
        return record

    cases: list[tuple[dict[str, Any], str, str]] = [
        (changed(lambda r: r.pop("cells")), "cells", "no-such-text"),
        (changed(lambda r: r.update(cells={"a": "NOT-A-LIST"})), "cells", "NOT-A-LIST"),
        (changed(lambda r: r.update(time="2026-12-04 SHOWN-TIME")), "time", "SHOWN-TIME"),
        (changed(lambda r: r["cells"][0].update(status="qualified")), "status", "qualified"),
        (changed(lambda r: r["cells"][1].update(recordId="a")), "recordId", "no-such-text"),
        (changed(lambda r: r.update(qualifying={"x": 1})), "qualifying", "no-such-text"),
        (changed(lambda r: r["qualifying"][1].update(recordId="a")), "recordId", "no-such-text"),
        (changed(lambda r: r.update(runId=5)), "runId", "no-such-text"),
        (changed(lambda r: r.update(cells={})), "cells", "no-such-text"),
        (changed(lambda r: r.update(qualifying={})), "qualifying", "no-such-text"),
    ]
    for record, field_name, shown in cases:
        message = refusal(k1_declaration._status_from, record, _sha(raw))
        assert field_name in message and shown not in message
    refusal(k1_declaration._status_from, ["not", "an", "object"], _sha(raw))


# 23 to 26: entries, counts


def test_23_family_entry_of_three_cells() -> None:
    family = fake_family("x1", "ret", "mom", 3)
    a, b, c = family.cells
    entry = k1_declaration.family_entry(
        family,
        {a: "eligible", b: "ineligible", c: "ineligible"},
        {a: True, b: False, c: True},
        set(),
    )
    assert entry["module"] == "x1" and entry["signal"] == "ret" and entry["direction"] == "mom" and entry["n"] == 3
    assert entry["lineId"] == "k1-fam-x1-ret-mom-d0" and entry["armId"] == "k1-fam-x1-ret-mom-d1"
    assert entry["cells"] == [
        {"id": a, "arm": f"{a}-d1", "status": "eligible", "figure": True},
        {"id": b, "arm": f"{b}-d1", "status": "ineligible", "figure": False},
        {"id": c, "arm": f"{c}-d1", "status": "ineligible", "figure": True},
    ]
    assert entry["withFigure"] == 2 and entry["qualifyingCells"] == 0
    assert entry["extra"] is True and entry["extraReasons"] == ["fewFigures"]


def _all_figures(family: FakeFamily, status: str = "ineligible") -> tuple[dict[str, str], dict[str, bool]]:
    return {cell: status for cell in family.cells}, {cell: True for cell in family.cells}


def test_24_the_two_reasons_and_neither() -> None:
    big = fake_family("x1", "ret", "mom", k1_declaration.MIN_FIGURES)
    status, figures = _all_figures(big)
    one = k1_declaration.family_entry(big, status, figures, {big.cells[0]})
    assert one["qualifyingCells"] == 1 and one["extra"] is True and one["extraReasons"] == ["qualifyingCell"]
    none = k1_declaration.family_entry(big, status, figures, set())
    assert none["extra"] is False and none["extraReasons"] == []
    small = fake_family("x1", "ret", "rev", 3)
    status, figures = _all_figures(small)
    both = k1_declaration.family_entry(small, status, figures, {small.cells[1]})
    assert both["extraReasons"] == ["qualifyingCell", "fewFigures"]
    ids = both["cells"]
    assert "qualifyingCells" in both and all(set(cell) == {"id", "arm", "status", "figure"} for cell in ids)


def test_25_a_cell_with_no_figure_stays_and_the_inputs_are_checked() -> None:
    family = fake_family("c1m", "taker", "mom", 4)
    status, figures = _all_figures(family)
    figures[family.cells[2]] = False
    entry = k1_declaration.family_entry(family, status, figures, set())
    assert entry["n"] == 4 and [cell["id"] for cell in entry["cells"]] == list(family.cells)
    assert entry["cells"][2]["figure"] is False and entry["withFigure"] == 3 < entry["n"]
    missing = {cell: "ineligible" for cell in family.cells[:3]}
    assert "c1m" in refusal(k1_declaration.family_entry, family, missing, figures, set())
    refusal(k1_declaration.family_entry, family, {**status, family.cells[0]: "qualified"}, figures, set())
    refusal(k1_declaration.family_entry, family, status, {**figures, family.cells[0]: 1}, set())
    refusal(
        k1_declaration.family_entry, family, status, {k: v for k, v in figures.items() if k != family.cells[0]}, set()
    )


def test_25b_an_eligible_cell_with_no_figure_is_refused(tmp_path: Path) -> None:
    family = fake_family("x1", "ret", "mom", 3)
    a, b, c = family.cells
    status = {a: "ineligible", b: "eligible", c: "ineligible"}
    figures = {a: True, b: False, c: True}
    message = refusal(k1_declaration.family_entry, family, status, figures, set())
    assert (
        "x1" in message
        and "eligible and has no figure" in message
        and not any(cell in message for cell in family.cells)
    )
    status[b] = "ineligible"
    assert k1_declaration.family_entry(family, status, figures, set())["withFigure"] == 2
    # in the build the refusal comes before the grid is read
    world = make_world(tmp_path, figureless=("x1-ret-mom-c001",), statuses={"x1-ret-mom-c001": "eligible"})
    calls: list[str] = []

    def recording_grid(module: str, config: dict[str, Any], row0: Any) -> np.ndarray:
        calls.append(module)
        return _grid(N_DAYS)

    import pytest as _pytest

    with _pytest.MonkeyPatch.context() as patch:
        patch_world(patch, world)
        message = refusal(build, world, grid_of=recording_grid)
    assert "eligible and has no figure" in message and "x1-ret-mom-c001" not in message and calls == []


def test_26_status_counts_over_hand_made_entries() -> None:
    entries = [
        {
            "cells": [
                {"id": "a", "status": "excluded", "figure": False},
                {"id": "b", "status": "eligible", "figure": True},
                {"id": "c", "status": "ineligible", "figure": False},
                {"id": "d", "status": "ineligible", "figure": True},
                {"id": "e", "status": "ineligible", "figure": True},
            ]
        }
    ]
    counts = k1_declaration.status_counts(entries, {"b", "not-a-declared-cell"})
    assert counts == {
        "cells": 5,
        "excluded": 1,
        "eligible": 1,
        "ineligibleNoFigure": 1,
        "ineligibleFigure": 2,
        "qualifying": 1,
    }
    assert list(counts) == ["cells", "excluded", "eligible", "ineligibleNoFigure", "ineligibleFigure", "qualifying"]
    assert counts["excluded"] + counts["eligible"] + counts["ineligibleNoFigure"] + counts["ineligibleFigure"] == 5


# 27 to 35: build_declaration with stubs and tiny files


def test_27_the_real_expansions_agree_with_the_family_keys() -> None:
    for module in MODULES:
        kept = ("tbi", "clv") if module == "xs2" else ()
        families = (
            k1_components.families(module, xs2_signals=kept) if module == "xs2" else k1_components.families(module)
        )
        want = [key for key in k1_declaration.family_keys(("tbi", "clv")) if key[0] == module]
        assert [(f.module, f.signal, f.direction) for f in families] == want
        assert all(f.n == k1_components.EXPECTED_N[module] for f in families)


def test_28_the_arguments_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = make_world(tmp_path)
    patch_world(monkeypatch, world)
    assert k1_declaration.declaration_hash(build(world))  # the world is accepted as it is

    def boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a run was bound before the arguments were checked")

    monkeypatch.setattr(k1_components, "bind_run", boom)
    afile = tmp_path / "afile"
    afile.write_text("x", encoding="utf-8")
    keys = "must be a mapping whose keys are K1 modules"
    same = "scan_commits and module_declarations must have the modules of runs"
    commit_text = "a scan commit must be 40 lowercase hex characters"
    cases: dict[str, tuple[dict[str, Any], str]] = {
        "unknown module": ({"runs": {**world.runs, "t1": "r"}}, f"runs {keys}"),
        "runs not a mapping": ({"runs": [("x1", "r")]}, f"runs {keys}"),
        "unknown commit module": ({"commits": {**world.commits, "t1": "1" * 40}}, f"scan_commits {keys}"),
        "unknown declaration module": (
            {"declarations": {**world.declarations, "t1": "p"}},
            f"module_declarations {keys}",
        ),
        "no c1m": (
            {
                "runs": {"x1": world.runs["x1"]},
                "commits": {"x1": world.commits["x1"]},
                "declarations": {"x1": world.declarations["x1"]},
            },
            "runs must name a run of x1 and of c1m",
        ),
        "other commit key set": ({"commits": {**world.commits, "xs2": COMMITS["xs2"]}}, same),
        "other declaration key set": ({"declarations": {**world.declarations, "xs2": world.declarations["x1"]}}, same),
        "empty run id": ({"runs": {**world.runs, "x1": ""}}, "a run id must be a non-empty string"),
        "run id not text": ({"runs": {**world.runs, "x1": 5}}, "a run id must be a non-empty string"),
        "short commit": ({"commits": {**world.commits, "x1": "a" * 39}}, commit_text),
        "upper case commit": ({"commits": {**world.commits, "x1": "A" * 40}}, commit_text),
        "short digest": ({"code_digest": "a" * 63}, "code_digest must be 64 lowercase hex characters"),
        "bad merge hash": (
            {"calibration_merge_sha256": "g" * 64},
            "calibration_merge_sha256 must be 64 lowercase hex characters",
        ),
        "sealed read spent": ({"sealed_reads_spent": 1}, "sealed_reads_spent must be the plain int 0"),
        "sealed read as bool": ({"sealed_reads_spent": True}, "sealed_reads_spent must be the plain int 0"),
        "owner decline": ({"owner_declines": 1}, "owner_declines must be the plain int 0"),
        "owner decline as bool": ({"owner_declines": False}, "owner_declines must be the plain int 0"),
        "no folder": ({"out_root": tmp_path / "missing"}, "out_root must be an existing directory"),
        "a file": ({"out_root": afile}, "out_root must be an existing directory"),
    }
    for name, (over, expected) in cases.items():
        assert refusal(build, world, **over) == expected, name


@pytest.mark.parametrize("folder", ["x1_cross_section", "some_other_study"])
def test_28b_a_closed_neighbour_set_stops_the_build_before_any_run_is_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    world = make_world(tmp_path)
    patch_world(monkeypatch, world)
    assert k1_declaration.declaration_hash(build(world))  # no such file: the build goes on
    closed = world.out / "scans" / folder / "closed.json"
    closed.parent.mkdir(parents=True, exist_ok=True)
    closed.write_bytes(b"\xff\xfe\x00 not utf-8")

    def boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a run was bound")

    monkeypatch.setattr(k1_components, "bind_run", boom)
    assert "closed neighbour set" in refusal(build, world)


def test_29_a_seed_table_failure_is_refused_before_any_store_is_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = make_world(tmp_path)
    patch_world(monkeypatch, world)
    monkeypatch.setattr(k1_seeds, "SEEDS_OF_OTHERS", (*k1_seeds.SEEDS_OF_OTHERS, k1_seeds.OWN_SEEDS[0]))

    class NoStore:
        def __init__(self, *args: Any) -> None:
            raise AssertionError("a store was opened")

    monkeypatch.setattr(k1_components, "ComponentStore", NoStore)
    assert "share" in refusal(build, world)


def test_30_a_run_that_is_not_complete_is_refused_with_the_module_name(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    lines = (world.out / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    mine = [i for i, line in enumerate(lines) if json.loads(line)["study"] == LOGGED["x1"]]
    del lines[mine[-1]]
    (world.out / "runs.jsonl").write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    message = refusal(build, world)
    assert message.startswith("x1:") and world.runs["x1"] in message


def test_30b_the_intent_log_must_hold_exactly_one_line_of_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = make_world(tmp_path)
    patch_world(monkeypatch, world)
    build(world)  # the world is accepted before the intent line is repeated
    with (world.out / "intents.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(world.info["x1"]["intent"]) + "\n")
    message = refusal(build, world)
    assert message.startswith("x1:") and "intent log" in message


def test_31_a_changed_artifact_is_refused_by_name_and_not_by_hash(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    path = world.info["x1"]["run_dir"] / "daily.parquet"
    digest = _sha(path.read_bytes())
    with path.open("ab") as handle:
        handle.write(b"!")
    message = refusal(build, world)
    assert "x1" in message and "daily.parquet" in message and digest not in message


def test_32_a_config_that_does_not_hash_to_the_run_and_other_fingerprints_are_refused(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    config_path = world.info["x1"]["run_dir"] / "config.json"
    original = config_path.read_text(encoding="utf-8")
    other = json.loads(original)
    other["seed"] = 1
    config_path.write_text(json.dumps(other), encoding="utf-8")
    message = refusal(build, world)
    assert "x1" in message and "configHash" in message
    config_path.write_text(original, encoding="utf-8")
    message = refusal(build, world, fingerprint_of=lambda datasets: [{"id": "other", "sha256": "0" * 64}])
    assert "fingerprints" in message and "x1" in message


def test_33_the_module_declaration_must_match_its_hash_and_hold_three_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = make_world(tmp_path)
    patch_world(monkeypatch, world)
    path = world.declarations["x1"]
    path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    assert refusal(build, world) == "x1: the module declaration file differs from the declarationHash of the config"
    hex_text = "must be 64 lowercase hex characters"
    defects: dict[str, tuple[Callable[[dict[str, Any]], None], str]] = {
        "no exclusion": (lambda d: d.pop("exclusion"), "x1: the module declaration has no exclusion record"),
        "classes hash not hex": (
            lambda d: d["exclusion"].update(classesSha256="xyz"),
            f"x1: the module declaration's exclusion classesSha256 {hex_text}",
        ),
        "no exchange info hash": (
            lambda d: d["exclusion"].pop("exchangeInfoSha256"),
            f"x1: the module declaration's exclusion exchangeInfoSha256 {hex_text}",
        ),
        "no fingerprints": (lambda d: d.pop("fingerprints"), "x1: the module declaration has no fingerprints record"),
        "fingerprint not hex": (
            lambda d: d["fingerprints"].update({"um-1d": "nothex"}),
            f"x1: a fingerprint of the module declaration {hex_text}",
        ),
        "no code digest": (lambda d: d.pop("codeDigest"), f"x1: the module declaration's codeDigest {hex_text}"),
        "code digest not hex": (
            lambda d: d.update(codeDigest="12"),
            f"x1: the module declaration's codeDigest {hex_text}",
        ),
    }
    for index, (name, (defect, expected)) in enumerate(defects.items()):
        declaration = default_declaration("x1")
        defect(declaration)
        sub = tmp_path / f"case{index}"
        sub.mkdir()
        defective = make_world(sub, declarations={"x1": declaration})
        patch_world(monkeypatch, defective)
        assert refusal(build, defective) == expected, name
    sound_dir = tmp_path / "sound"
    sound_dir.mkdir()
    sound = make_world(sound_dir)
    patch_world(monkeypatch, sound)
    assert build(sound).as_mapping()["modules"][0]["declarationCodeDigest"] == HEX_A


def test_34_a_scan_record_must_belong_to_the_bound_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = make_world(tmp_path)
    patch_world(monkeypatch, world)
    for override, reason in (
        ({"run_id": "another-run"}, "does not belong to the bound run"),
        ({"config_hash": "f" * 64}, "does not belong to the bound run"),
        ({"study": "another_study"}, "does not belong to the bound run"),
        ({"time": "2026-12-01T00:00:00Z"}, "ends before its run"),
    ):
        rewrite_scan(world, "x1", **override)
        message = refusal(build, world)
        assert message.startswith("x1:") and reason in message, override
    rewrite_scan(world, "x1")
    assert build(world).as_mapping()["modules"][0]["scan"]["end"] == SCAN_TIME["x1"]


def test_34b_a_scan_that_ends_when_its_run_ended_is_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = make_world(tmp_path)
    patch_world(monkeypatch, world)
    rewrite_scan(world, "x1", time=FINISHED["x1"])
    assert build(world).as_mapping()["modules"][0]["scan"]["end"] == FINISHED["x1"]


def test_35_an_excluded_cell_stops_the_declaration_before_the_grid_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cell = "x1-ret-mom-c001"
    world = make_world(tmp_path, statuses={cell: "excluded"})
    patch_world(monkeypatch, world)
    calls: list[str] = []

    def recording_grid(module: str, config: dict[str, Any], row0: Any) -> np.ndarray:
        calls.append(module)
        return _grid(N_DAYS)

    message = refusal(build, world, grid_of=recording_grid)
    assert "1 cell" in message and "excluded" in message and cell not in message and calls == []


# 36 to 39: what the status read touches


def test_36_no_marker_of_the_scan_record_reaches_the_document_or_the_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = make_world(tmp_path, qualifying=("x1-ret-mom-c000",))
    patch_main(monkeypatch, world)
    raw = world.info["x1"]["scan_path"].read_text(encoding="utf-8")
    assert MARKER_TEXT in raw and all(digits in raw for digits in MARKER_DIGITS)
    declaration = build(world)
    text = k1_declaration.declaration_json(declaration)
    status = k1_declaration.read_status(world.info["x1"]["scan_path"])
    out_file = tmp_path / "declaration.json"
    assert k1_declaration.main(argv_of(world, out_file)) == 0
    captured = capsys.readouterr()
    for seen in (text, repr(status), captured.out, captured.err, out_file.read_text(encoding="utf-8")):
        assert MARKER_TEXT not in seen
        assert not any(digits in seen for digits in MARKER_DIGITS)
    assert "x1-ret-mom-c000" not in repr(status)


ALLOWED_FIELDS = set(
    k1_declaration.SCAN_FIELDS_READ + k1_declaration.CELL_FIELDS_READ + k1_declaration.QUALIFYING_FIELDS_READ
)
BANNED_ATTRIBUTES = {
    "keys",
    "values",
    "items",
    "get",
    "copy",
    "pop",
    "popitem",
    "setdefault",
    "update",
    "__getitem__",
    "__contains__",
}
BANNED_CALLS = {"dict", "vars", "reversed", "repr", "len"}


def test_37_status_from_touches_only_the_listed_keys_by_subscript_and_in() -> None:
    tree = ast.parse(inspect.getsource(k1_declaration._status_from))
    function = tree.body[0]
    assert isinstance(function, ast.FunctionDef) and function.name == "_status_from"
    loops_seen = 0
    for node in ast.walk(function):
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
            assert node.slice.value in ALLOWED_FIELDS, node.slice.value
        if isinstance(node, ast.Compare) and any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops):
            for operand in (node.left, *node.comparators):
                if isinstance(operand, ast.Constant) and isinstance(operand.value, str):
                    assert operand.value in ALLOWED_FIELDS, operand.value
        if isinstance(node, ast.Attribute):
            assert node.attr not in BANNED_ATTRIBUTES, node.attr
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                assert node.func.id not in BANNED_CALLS, node.func.id
            if isinstance(node.func, ast.Attribute) and node.func.attr == "get":
                raise AssertionError(".get is called")
        if isinstance(node, ast.Dict):
            assert all(key is not None for key in node.keys), "a ** unpacking in a dict"
        if isinstance(node, ast.keyword):
            assert node.arg is not None, "a ** unpacking in a call"
        if isinstance(node, ast.For):
            loops_seen += 1
            assert isinstance(node.iter, ast.Name) and node.iter.id in {"cells", "qualifying", "SCAN_FIELDS_READ"}
        assert not isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp))
    assert loops_seen == 3


def test_37b_status_from_calls_only_listed_functions_and_no_dunder() -> None:
    tree = ast.parse(inspect.getsource(k1_declaration._status_from))
    function = tree.body[0]
    assert isinstance(function, ast.FunctionDef) and function.name == "_status_from"
    allowed_names = {
        "isinstance",
        "_text_field",
        "DeclarationError",
        "StatusRead",
        "MappingProxyType",
        "frozenset",
        "set",
    }
    allowed_methods = {"_TIME_RE.fullmatch", "qualifying_ids.add"}
    for node in ast.walk(function):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                assert node.func.id in allowed_names, node.func.id
            else:
                assert ast.unparse(node.func) in allowed_methods, ast.unparse(node.func)
        if isinstance(node, ast.Attribute):
            assert not node.attr.startswith("__"), node.attr
        if isinstance(node, ast.FormattedValue):
            assert isinstance(node.value, ast.Name) and node.value.id == "name", ast.unparse(node.value)
        assert not isinstance(node, (ast.Lambda, ast.Starred, ast.NamedExpr)), type(node).__name__


def test_38_extra_fields_of_every_kind_change_nothing() -> None:
    plain = scan_record(
        [("a", "eligible"), ("b", "ineligible")], ["a"], study="s", run_id="r", config_hash=HEX_A, time=SCAN_TIME["x1"]
    )
    noisy = json.loads(json.dumps(plain))
    extras = {"list": [1, None, {"k": "v"}], "none": None, "nested": {"a": {"b": [1, 2]}}, "huge": "y" * 100_000}
    for cell in noisy["cells"]:
        cell.update(extras)
    for element in noisy["qualifying"]:
        element.update(extras)
    noisy.update(extras)
    plain_read = k1_declaration._status_from(plain, "0" * 64)
    noisy_read = k1_declaration._status_from(noisy, "0" * 64)
    for name in ("study", "run_id", "config_hash", "scan_end", "record_sha256", "qualifying_ids"):
        assert getattr(plain_read, name) == getattr(noisy_read, name)
    assert dict(plain_read.cell_status) == dict(noisy_read.cell_status)


def _recording_class(log: list[tuple[str, Any]]) -> type[dict[str, Any]]:
    class Rec(dict):  # type: ignore[type-arg]
        def __getitem__(self, key: Any) -> Any:
            log.append(("__getitem__", key))
            return super().__getitem__(key)

        def __contains__(self, key: object) -> bool:
            log.append(("__contains__", key))
            return super().__contains__(key)

        def get(self, key: Any, default: Any = None) -> Any:
            log.append(("get", key))
            return super().get(key, default)

        def keys(self) -> Any:
            log.append(("keys", None))
            return super().keys()

        def values(self) -> Any:
            log.append(("values", None))
            return super().values()

        def items(self) -> Any:
            log.append(("items", None))
            return super().items()

        def __iter__(self) -> Any:
            log.append(("__iter__", None))
            return super().__iter__()

        def __reversed__(self) -> Any:
            log.append(("__reversed__", None))
            return super().__reversed__()

        def __len__(self) -> int:
            log.append(("__len__", None))
            return super().__len__()

        def __repr__(self) -> str:
            log.append(("__repr__", None))
            return super().__repr__()

        def __str__(self) -> str:
            log.append(("__str__", None))
            return super().__str__()

        def __eq__(self, other: object) -> bool:
            log.append(("__eq__", None))
            return super().__eq__(other)

        def __ne__(self, other: object) -> bool:
            log.append(("__ne__", None))
            return super().__ne__(other)

        def __or__(self, other: Any) -> Any:
            log.append(("__or__", None))
            return super().__or__(other)

        def __ror__(self, other: Any) -> Any:
            log.append(("__ror__", None))
            return super().__ror__(other)

        def copy(self) -> Any:
            log.append(("copy", None))
            return super().copy()

        def pop(self, *args: Any) -> Any:
            log.append(("pop", None))
            return super().pop(*args)

        def popitem(self) -> Any:
            log.append(("popitem", None))
            return super().popitem()

        def setdefault(self, *args: Any) -> Any:
            log.append(("setdefault", None))
            return super().setdefault(*args)

        def update(self, *args: Any, **kwargs: Any) -> None:
            log.append(("update", None))
            super().update(*args, **kwargs)

        __hash__ = None  # type: ignore[assignment]

    return Rec


def test_38b_recording_mappings_show_that_only_the_listed_keys_are_read() -> None:
    top_log: list[tuple[str, Any]] = []
    cell_log: list[tuple[str, Any]] = []
    qualifying_log: list[tuple[str, Any]] = []
    top_class, cell_class, qualifying_class = (_recording_class(log) for log in (top_log, cell_log, qualifying_log))
    extras = {"list": [1, {"k": "v"}], "none": None}
    plain = scan_record(
        [("a", "eligible"), ("b", "ineligible")], ["a"], study="s", run_id="r", config_hash=HEX_A, time=SCAN_TIME["x1"]
    )
    record = top_class(
        {
            **{name: plain[name] for name in ("study", "runId", "configHash", "time", "nominee", "counts", "trials")},
            "cells": [cell_class({**cell, **extras}) for cell in plain["cells"]],
            "qualifying": [qualifying_class({**element, **extras}) for element in plain["qualifying"]],
        }
    )
    for log in (top_log, cell_log, qualifying_log):
        log.clear()
    result = k1_declaration._status_from(record, "0" * 64)
    expected = k1_declaration._status_from(json.loads(json.dumps(plain)), "0" * 64)
    for log, allowed in (
        (top_log, set(k1_declaration.SCAN_FIELDS_READ)),
        (cell_log, set(k1_declaration.CELL_FIELDS_READ)),
        (qualifying_log, set(k1_declaration.QUALIFYING_FIELDS_READ)),
    ):
        assert log, "a level of the record was never touched"
        assert {method for method, _ in log} <= {"__getitem__", "__contains__"}
        assert {key for _, key in log} <= allowed
    assert dict(result.cell_status) == dict(expected.cell_status)
    assert result.qualifying_ids == expected.qualifying_ids
    assert (result.study, result.run_id, result.config_hash, result.scan_end) == (
        expected.study,
        expected.run_id,
        expected.config_hash,
        expected.scan_end,
    )


def test_39_the_status_read_has_exactly_seven_fields() -> None:
    assert [f.name for f in dataclasses.fields(StatusRead)] == [
        "study",
        "run_id",
        "config_hash",
        "scan_end",
        "record_sha256",
        "cell_status",
        "qualifying_ids",
    ]
    assert dataclasses.is_dataclass(StatusRead) and StatusRead.__dataclass_params__.frozen  # type: ignore[attr-defined]


# 40 to 43: seeds and source


def test_40_the_document_holds_the_ten_seeds_by_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = make_world(tmp_path)
    patch_world(monkeypatch, world)
    seeds = json.loads(k1_declaration.declaration_json(build(world)))["seeds"]
    assert seeds == {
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
    }
    assert set(seeds.values()).isdisjoint(k1_seeds.SEEDS_OF_OTHERS)


def test_41_seeds_in_use_is_the_reserved_list() -> None:
    assert k1_declaration.SEEDS_IN_USE is k1_seeds.RESERVED_SEEDS
    assert all(value in k1_declaration.SEEDS_IN_USE for value in k1_seeds.OWN_SEEDS)


def _int_constants(tree: ast.AST) -> list[int]:
    return [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and type(node.value) is int]


def _names_and_attributes(tree: ast.AST) -> set[str]:
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    return names | {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}


def test_42_neither_file_holds_a_reserved_seed_or_builds_a_generator() -> None:
    for module in (k1_declaration, sys.modules[__name__]):
        tree = ast.parse(Path(inspect.getfile(module)).read_text(encoding="utf-8"))
        assert not set(_int_constants(tree)) & set(k1_seeds.RESERVED_SEEDS), module.__name__
        assert not _names_and_attributes(tree) & {"default_rng", "RandomState", "seed", "random"}, module.__name__
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(alias.name != "random" for alias in node.names)
            if isinstance(node, ast.ImportFrom):
                assert node.module != "random"


def test_43_the_only_store_is_opened_in_bind_module_on_the_bound_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = ast.parse(Path(inspect.getfile(k1_declaration)).read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] == "ComponentStore"
    ]
    assert len(calls) == 1
    store_call = calls[0]
    assert [ast.unparse(arg) for arg in store_call.args] == [
        "bound.module",
        "bound.run_dir",
    ] and not store_call.keywords
    functions = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_bind_module"]
    assert len(functions) == 1
    inside = [n for n in ast.walk(functions[0]) if n is store_call]
    assert inside == [store_call]
    binds = [
        n
        for n in ast.walk(functions[0])
        if isinstance(n, ast.Call) and ast.unparse(n.func).endswith("bind_run") and n.lineno < store_call.lineno
    ]
    assert binds
    # a run of the command opens a store on the run folder under the out root, for X1 and C1m
    world = make_world(tmp_path)
    patch_main(monkeypatch, world)
    seen: list[tuple[str, Path]] = []

    class Recording(ComponentStore):
        def __init__(self, module: str, run_dir: Path) -> None:
            seen.append((module, Path(run_dir)))
            super().__init__(module, run_dir)

    monkeypatch.setattr(k1_components, "ComponentStore", Recording)
    assert k1_declaration.main(argv_of(world, tmp_path / "declaration.json")) == 0
    assert seen == [
        ("x1", world.out / "runs" / LOGGED["x1"] / world.runs["x1"]),
        ("c1m", world.out / "runs" / LOGGED["c1m"] / world.runs["c1m"]),
    ]


# 44, 45: imports


def test_44_read_declaration_imports_nothing_on_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "declaration.json"
    digest = write_declaration_file(path, shell_document())

    def boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("an import on use")

    with monkeypatch.context() as patch:
        patch.setattr(importlib, "import_module", boom)
        assert k1_declaration.read_declaration(path, digest) == shell_document()
        refusal(k1_declaration.read_declaration, path, "0" * 64)


@pytest.mark.parametrize(
    "statements",
    [
        "import sandbox.k1_declaration; import sandbox.scan",
        "import sandbox.scan; import sandbox.k1_declaration",
        "import sandbox.k1_components; import sandbox.k1_declaration; import sandbox.scan",
    ],
)
def test_45_the_module_imports_in_any_order_in_a_fresh_interpreter(statements: str) -> None:
    done = subprocess.run(
        [sys.executable, "-c", statements],
        cwd=Path(k1_declaration.__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    assert done.returncode == 0, done.stderr.strip().splitlines()[-1:]


def test_45b_importing_the_module_alone_brings_none_of_the_heavy_modules() -> None:
    code = "import sys; import sandbox.k1_declaration; print(sorted(m for m in sys.modules if m.startswith('sandbox')))"
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(k1_declaration.__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    assert done.returncode == 0, done.stderr.strip().splitlines()[-1:]
    loaded = set(ast.literal_eval(done.stdout.strip().splitlines()[-1]))
    for name in ("k1_components", "scan", "calibrate_k1", "runner", "runlog"):
        assert f"sandbox.{name}" not in loaded, name


# 46 to 50: the document


def test_46_end_to_end_with_xs2_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sandbox import calibrate_k1

    figureless = "x1-ret-mom-c001"
    world = make_world(tmp_path, figureless=(figureless,))
    patch_world(monkeypatch, world)
    declaration = build(world)
    doc = declaration.as_mapping()
    assert sorted(doc) == list(k1_declaration.DECLARATION_KEYS)
    assert doc["counts"] == {
        "f": 2,
        "delay0Lines": 4,
        "armLines": 4,
        "baselines": 1,
        "charged": 9,
        "planned": 61,
        "unrun": 52,
        "cellLines": 4,
        "extraChargedIds": 0,
        "modulesIn": 2,
    }
    counts = doc["counts"]
    assert 2 * counts["cellLines"] + counts["extraChargedIds"] + counts["baselines"] == counts["charged"]
    assert doc["xs2"] == {
        "in": False,
        "rule": (
            "XS2 is in when its registered study run ended on or before the day C1m's scan ended, never added later"
        ),
        "c1mScanEnd": SCAN_TIME["c1m"],
        "runEnd": None,
        "keptSignals": [],
        "declarationSha256": None,
    }
    assert [item["module"] for item in doc["modules"]] == ["x1", "c1m"]
    assert [(f["module"], f["signal"], f["direction"]) for f in doc["families"]] == [
        ("x1", "ret", "mom"),
        ("x1", "ret", "rev"),
        ("c1m", "fdelta", "mom"),
        ("c1m", "fdelta", "rev"),
    ]
    assert doc["lines"]["cellLines"] == [
        "k1-fam-x1-ret-mom-d0",
        "k1-fam-x1-ret-rev-d0",
        "k1-fam-c1m-fdelta-mom-d0",
        "k1-fam-c1m-fdelta-rev-d0",
    ]
    assert doc["lines"]["armLines"] == [
        "k1-fam-x1-ret-mom-d1",
        "k1-fam-x1-ret-rev-d1",
        "k1-fam-c1m-fdelta-mom-d1",
        "k1-fam-c1m-fdelta-rev-d1",
    ]
    assert doc["extraChargedIds"] == []
    first = doc["families"][0]
    assert first["cells"][1] == {"id": figureless, "arm": f"{figureless}-d1", "status": "ineligible", "figure": False}
    assert first["withFigure"] == 2 and first["n"] == 3 and first["extra"] is False
    x1_entry = doc["modules"][0]
    assert x1_entry["statusCounts"] == {
        "cells": 6,
        "excluded": 0,
        "eligible": 0,
        "ineligibleNoFigure": 1,
        "ineligibleFigure": 5,
        "qualifying": 0,
    }
    info = world.info["x1"]
    assert x1_entry["studyKey"] == "x1_cross_section" and x1_entry["loggedName"] == LOGGED["x1"]
    assert x1_entry["runFolder"] == f"runs/{LOGGED['x1']}/{info['run_id']}"
    assert x1_entry["runId"] == info["run_id"] and x1_entry["commit"] == RUN_COMMIT
    assert x1_entry["configHash"] == info["config_hash"]
    assert x1_entry["runLogSha256"] == _sha(_canonical(info["rows"]).encode("utf-8"))
    assert x1_entry["intentSha256"] == _sha(_canonical(info["intent"]).encode("utf-8"))
    assert x1_entry["runEnd"] == FINISHED["x1"] and x1_entry["datasets"] == info["rows"][0]["datasets"]
    assert x1_entry["artifacts"] == info["artifacts"]
    assert [item["path"] for item in x1_entry["artifacts"]] == list(x1.ARTIFACT_FILES)
    assert x1_entry["declarationSha256"] == info["declaration_sha"] == info["config"]["declarationHash"]
    assert x1_entry["declarationCodeDigest"] == HEX_A
    assert x1_entry["exclusion"] == {"classesSha256": HEX_B, "exchangeInfoSha256": HEX_C}
    assert x1_entry["declarationFingerprints"] == {"um-1d": HEX_D, "um-funding": HEX_A}
    assert x1_entry["scan"] == {
        "studyKey": "x1_cross_section",
        "runId": info["run_id"],
        "configHash": info["config_hash"],
        "end": SCAN_TIME["x1"],
        "commitGivenIn": COMMITS["x1"],
        "recordSha256": _sha(info["scan_path"].read_bytes()),
    }
    assert x1_entry["dayGrid"] == {"first": DAY0, "last": DAY0 + (N_DAYS - 1) * DAY_MS, "days": N_DAYS}
    assert doc["dayGrid"]["sha256"] == _sha(_grid(N_DAYS).astype("<i8").tobytes())
    assert doc["lines"]["baseline"] == "k1-baseline-flat" and doc["lines"]["cellLines"] == [
        family["lineId"] for family in doc["families"]
    ]
    assert doc["declined"] == {"ownerDeclines": 0, "sealedReadsSpent": 0}
    assert doc["calibration"]["mergeSha256GivenIn"] == MERGE_SHA
    assert doc["calibration"]["designTexts"] == {part: list(entry) for part, entry in calibrate_k1.DESIGN_TEXTS.items()}
    assert doc["codeDigest"] == CODE_DIGEST and doc["label"] == k1_declaration.LABEL
    assert doc["study"] == k1_declaration.STUDY_ID and doc["schema"] == k1_declaration.SCHEMA


def test_46b_the_named_run_is_bound_when_the_study_has_two_complete_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = make_world(tmp_path)
    patch_world(monkeypatch, world)
    cells = [cell for family in world.families["x1"] for cell in family.cells]
    second = write_run(
        tmp_path,
        world.out,
        "x1",
        "run-x1-second",
        cells=cells,
        cells_with_figure=cells,
        finished=FINISHED["x1"],
        declaration=default_declaration("x1"),
    )
    rewrite_scan(world, "x1", run_id="run-x1-second", config_hash=second["config_hash"])
    doc = build(
        world,
        runs={**world.runs, "x1": "run-x1-second"},
        declarations={**world.declarations, "x1": second["declaration_path"]},
    ).as_mapping()
    entry = doc["modules"][0]
    assert entry["runId"] == "run-x1-second" and entry["scan"]["runId"] == "run-x1-second"
    assert entry["runFolder"] == f"runs/{LOGGED['x1']}/run-x1-second"
    assert entry["runLogSha256"] == _sha(_canonical(second["rows"]).encode("utf-8"))
    assert entry["intentSha256"] == _sha(_canonical(second["intent"]).encode("utf-8"))
    assert entry["datasets"] == second["rows"][0]["datasets"]
    assert entry["artifacts"] == second["artifacts"]


def test_47_xs2_in_is_decided_by_the_date_and_named_or_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sub = tmp_path / "in"
    sub.mkdir()
    world = make_world(sub, xs2_in=True)
    patch_world(monkeypatch, world)
    doc = build(world).as_mapping()
    assert [item["module"] for item in doc["modules"]] == ["x1", "c1m", "xs2"]
    assert doc["xs2"]["in"] is True and doc["xs2"]["keptSignals"] == ["tbi", "clv"]
    assert doc["xs2"]["runEnd"] == FINISHED["xs2"] and doc["xs2"]["c1mScanEnd"] == SCAN_TIME["c1m"]
    assert doc["xs2"]["declarationSha256"] == world.info["xs2"]["declaration_sha"]
    assert doc["counts"]["f"] == 4 and doc["counts"]["charged"] == 17 and doc["counts"]["modulesIn"] == 3
    assert len(doc["families"]) == 8 and len(world.info["xs2"]["rows"]) == 329
    # in time and not named
    without = {"runs": {k: v for k, v in world.runs.items() if k != "xs2"}}
    without["commits"] = {k: v for k, v in world.commits.items() if k != "xs2"}
    without["declarations"] = {k: v for k, v in world.declarations.items() if k != "xs2"}
    assert "date rule" in refusal(build, world, **without)
    # the XS2 scan has not ended
    world.info["xs2"]["scan_path"].unlink()
    message = refusal(build, world)
    assert message.startswith("xs2:") and "has not ended" in message
    # named while its run ended the day after C1m's scan: refused both ways
    late_dir = tmp_path / "late"
    late_dir.mkdir()
    late = make_world(late_dir, xs2_in=True, xs2_finished="2026-12-11T00:00:00Z")
    patch_world(monkeypatch, late)
    assert "after the day" in refusal(build, late)
    late_without = {
        k: {m: v for m, v in getattr(late, attr).items() if m != "xs2"}
        for k, attr in (("runs", "runs"), ("commits", "commits"), ("declarations", "declarations"))
    }
    assert build(late, **late_without).as_mapping()["xs2"]["in"] is False
    # a named run that does not follow the registered plan
    small_dir = tmp_path / "small"
    small_dir.mkdir()
    small = make_world(small_dir, xs2_in=True, xs2_registered=False)
    patch_world(monkeypatch, small)
    assert "registered" in refusal(build, small)
    small_without = {
        k: {m: v for m, v in getattr(small, attr).items() if m != "xs2"}
        for k, attr in (("runs", "runs"), ("commits", "commits"), ("declarations", "declarations"))
    }
    assert build(small, **small_without).as_mapping()["xs2"]["in"] is False
    # a run row with no finished time of the form
    odd_dir = tmp_path / "odd"
    odd_dir.mkdir()
    odd = make_world(odd_dir, xs2_in=True, xs2_finished="2026-12-10")
    patch_world(monkeypatch, odd)
    assert refusal(build, odd).startswith("xs2:")


def test_47b_the_date_rule_compares_days_and_counts_only_registered_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registered_ids = sorted(scan.STUDIES[REGISTRY["xs2"]].charged_ids)
    # an XS2 run that ended later in the day on which C1m's scan ended is in
    same_dir = tmp_path / "same"
    same_dir.mkdir()
    same = make_world(same_dir, xs2_in=True, xs2_finished="2026-12-10T23:00:00Z")
    patch_world(monkeypatch, same)
    assert build(same).as_mapping()["xs2"]["in"] is True
    # two registered runs, the first in time and the second after the day: naming the second is refused, naming none
    # is refused, naming the first is accepted
    two_dir = tmp_path / "two"
    two_dir.mkdir()
    two = make_world(two_dir, xs2_in=True)
    patch_world(monkeypatch, two)
    late = write_run(
        two_dir,
        two.out,
        "xs2",
        "run-xs2-late",
        cells=registered_ids,
        cells_with_figure=[cell for family in two.families["xs2"] for cell in family.cells],
        finished="2026-12-11T00:00:00Z",
        declaration=default_declaration("xs2"),
    )
    named_late = {**two.runs, "xs2": "run-xs2-late"}
    late_declarations = {**two.declarations, "xs2": late["declaration_path"]}
    assert "after the day" in refusal(build, two, runs=named_late, declarations=late_declarations)
    without = {
        k: {m: v for m, v in getattr(two, attr).items() if m != "xs2"}
        for k, attr in (("runs", "runs"), ("commits", "commits"), ("declarations", "declarations"))
    }
    assert "date rule" in refusal(build, two, **without)
    assert build(two).as_mapping()["xs2"]["runEnd"] == FINISHED["xs2"]
    # a complete XS2 run of the registered size whose planned ids are not the registry's does not count
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    other = make_world(other_dir)
    patch_world(monkeypatch, other)
    write_run(
        other_dir,
        other.out,
        "xs2",
        "run-xs2-other-plan",
        cells=[f"xs2-other-{i:03d}" for i in range(len(registered_ids))],
        cells_with_figure=[],
        finished="2026-12-09T00:00:00Z",
        declaration=default_declaration("xs2"),
    )
    assert build(other).as_mapping()["xs2"]["in"] is False


def test_47c_the_xs2_declaration_is_read_by_its_own_reader_and_its_kept_signals_bind_the_families(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other_study = default_declaration("xs2")
    other_study["study"] = "not-the-xs2-study"
    study_dir = tmp_path / "study"
    study_dir.mkdir()
    world = make_world(study_dir, xs2_in=True, declarations={"xs2": other_study})
    patch_world(monkeypatch, world)
    message = refusal(build, world)
    assert message.startswith("xs2:") and "study is not" in message
    one_kept = default_declaration("xs2")
    one_kept["axes"] = {"keptSignals": ["tbi"]}
    kept_dir = tmp_path / "kept"
    kept_dir.mkdir()
    world = make_world(kept_dir, xs2_in=True, declarations={"xs2": one_kept})
    patch_world(monkeypatch, world)
    assert refusal(build, world) == "xs2: the families of the loader differ from the declared family keys"


def test_48_extra_charged_ids_follow_the_pair_and_a_family_with_no_figure_stops_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sub = tmp_path / "extra"
    sub.mkdir()
    qualifying_cell = "x1-ret-mom-c000"
    world = make_world(sub, qualifying=(qualifying_cell,))
    patch_world(monkeypatch, world, min_figures=2)
    doc = build(world).as_mapping()
    mom, rev, c1m_mom, c1m_rev = doc["families"]
    assert mom["extraReasons"] == ["qualifyingCell"] and mom["qualifyingCells"] == 1 and mom["extra"] is True
    assert rev["extraReasons"] == ["otherDirection"] and rev["extra"] is True and rev["qualifyingCells"] == 0
    assert c1m_mom["extra"] is False and c1m_rev["extra"] is False and c1m_mom["extraReasons"] == []
    assert doc["extraChargedIds"] == [mom["lineId"], mom["armId"], rev["lineId"], rev["armId"]]
    assert doc["lines"]["cellLines"] == [c1m_mom["lineId"], c1m_rev["lineId"]]
    assert doc["lines"]["armLines"] == [c1m_mom["armId"], c1m_rev["armId"]]
    counts = doc["counts"]
    assert counts["cellLines"] == 2 and counts["extraChargedIds"] == 4
    assert 2 * counts["cellLines"] + counts["extraChargedIds"] + 1 == counts["charged"] == 9
    assert doc["modules"][0]["statusCounts"]["qualifying"] == 1
    # with the real MIN_FIGURES (8) every hand-made family of three cells has too few figures and is extra
    monkeypatch.setattr(k1_declaration, "MIN_FIGURES", 8)
    every = build(world).as_mapping()
    assert [family["extraReasons"] for family in every["families"]] == [
        ["qualifyingCell", "fewFigures"],
        ["fewFigures"],
        ["fewFigures"],
        ["fewFigures"],
    ]
    assert every["counts"]["cellLines"] == 0 and every["counts"]["extraChargedIds"] == 8
    assert every["lines"]["cellLines"] == [] and every["lines"]["armLines"] == []
    assert 2 * every["counts"]["cellLines"] + every["counts"]["extraChargedIds"] + 1 == every["counts"]["charged"]
    # a family with no cell with a figure stops the declaration
    none_dir = tmp_path / "none"
    none_dir.mkdir()
    cells = tuple(f"x1-ret-mom-c{i:03d}" for i in range(3))
    bare = make_world(none_dir, figureless=cells)
    patch_world(monkeypatch, bare, min_figures=2)
    message = refusal(build, bare)
    assert message == "x1: a family with no figure has no line: the lead rules"


def test_49_the_module_grids_must_be_equal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = make_world(tmp_path, xs2_in=True)
    patch_world(monkeypatch, world)

    def shifted(module: str, config: dict[str, Any], row0: Any) -> np.ndarray:
        return _grid(N_DAYS) + DAY_MS if module == "xs2" else _grid(N_DAYS)

    message = refusal(build, world, grid_of=shifted)
    assert "xs2" in message and re.search(r"\d{5,}", message) is None
    doc = build(world).as_mapping()
    grid = _grid(N_DAYS)
    assert doc["dayGrid"] == {
        "first": int(grid[0]),
        "last": int(grid[-1]),
        "days": N_DAYS,
        "sha256": _sha(grid.astype("<i8").tobytes()),
    }
    for item in doc["modules"]:
        assert item["dayGrid"] == {"first": int(grid[0]), "last": int(grid[-1]), "days": N_DAYS}


def test_50_the_text_is_canonical_and_the_hash_follows_every_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = make_world(tmp_path)
    patch_world(monkeypatch, world)
    declaration = build(world)
    text = k1_declaration.declaration_json(declaration)
    # CHOICE: the brief says the text has no space, but its strings (the label, the rule text) hold spaces, so the
    # test asserts the compact separators and no newline instead.
    assert "\n" not in text and "NaN" not in text
    parsed = json.loads(text)
    assert text == json.dumps(parsed, sort_keys=True, separators=(",", ":"), allow_nan=False)
    levels: list[list[str]] = []

    def hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        levels.append([key for key, _ in pairs])
        return dict(pairs)

    json.loads(text, object_pairs_hook=hook)
    assert levels and all(keys == sorted(keys) for keys in levels)
    assert parsed == declaration.as_mapping() and sorted(parsed) == list(k1_declaration.DECLARATION_KEYS)
    assert k1_declaration.declaration_hash(declaration) == _sha(text.encode("utf-8"))
    assert k1_declaration.declaration_json(build(world)) == text
    assert k1_declaration.declaration_hash(build(world)) == k1_declaration.declaration_hash(declaration)
    base = k1_declaration.declaration_hash(declaration)
    other_commit = {**world.commits, "x1": "9" * 40}
    assert k1_declaration.declaration_hash(build(world, commits=other_commit)) != base
    rewrite_scan(world, "x1", rows=[(cell, "eligible") for cell, _ in world.info["x1"]["scan_rows"]])
    assert k1_declaration.declaration_hash(build(world)) != base
    sub = tmp_path / "second"
    sub.mkdir()
    second = make_world(sub, tag="-2")
    patch_world(monkeypatch, second)
    assert k1_declaration.declaration_hash(build(second)) != base
    as_copy = declaration.as_mapping()
    as_copy["label"] = "changed"
    assert declaration.as_mapping()["label"] == k1_declaration.LABEL


# 51: reading back


def test_51_read_declaration_checks_the_hash_before_it_parses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = make_world(tmp_path)
    patch_world(monkeypatch, world)
    declaration = build(world)
    path = tmp_path / "declaration.json"
    path.write_text(k1_declaration.declaration_json(declaration), encoding="utf-8")
    digest = k1_declaration.declaration_hash(declaration)
    assert k1_declaration.read_declaration(path, digest) == declaration.as_mapping()
    assert "expected hash" in refusal(k1_declaration.read_declaration, path, "0" * 64)
    with monkeypatch.context() as patch:

        def broken(*args: Any, **kwargs: Any) -> None:
            raise AssertionError("the file was parsed before its hash was checked")

        patch.setattr(json, "loads", broken)
        assert "expected hash" in refusal(k1_declaration.read_declaration, path, "0" * 64)
    shell = tmp_path / "shell.json"
    cases: dict[str, Any] = {
        "extra key": {**shell_document(), "extra": 1},
        "missing key": {k: v for k, v in shell_document().items() if k != "counts"},
        "other study": {**shell_document(), "study": "xs2-flow-activity"},
        "other schema": {**shell_document(), "schema": "k1-declaration-2"},
        "not an object": [shell_document()],
    }
    for name, mapping in cases.items():
        shell_digest = write_declaration_file(shell, mapping)
        try:
            k1_declaration.read_declaration(shell, shell_digest)
        except DeclarationError:
            continue
        pytest.fail(f"the declaration defect '{name}' was accepted")
    ok_digest = write_declaration_file(shell, shell_document())
    assert k1_declaration.read_declaration(shell, ok_digest) == shell_document()
    for bad_hash in ("abc", "A" * 64, 5):
        refusal(k1_declaration.read_declaration, shell, bad_hash)


# 52 to 54: the command


def test_52_main_writes_the_declaration_and_prints_counts_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = make_world(tmp_path)
    patch_main(monkeypatch, world)
    out_file = tmp_path / "declaration.json"
    assert k1_declaration.main(argv_of(world, out_file)) == 0
    text = out_file.read_text(encoding="utf-8")
    assert text == k1_declaration.declaration_json(build(world))
    captured = capsys.readouterr()
    status_line = "cells 6 excluded 0 eligible 0 ineligible_no_figure 0 ineligible_figure 6 qualifying 0"
    assert captured.out.splitlines() == [
        f"sha256 {_sha(text.encode('utf-8'))}",
        "xs2 out",
        f"status x1 {status_line}",
        f"status c1m {status_line}",
        "f 2",
        "delay0_lines 4",
        "charged 9",
        "planned 61",
        "unrun 52",
        "cell_lines 4",
        "extra_charged_ids 0",
        f"day_grid first {DAY0} last {DAY0 + (N_DAYS - 1) * DAY_MS} days {N_DAYS}",
    ]
    assert captured.err == ""
    before = out_file.read_bytes()
    assert k1_declaration.main(argv_of(world, out_file)) == 2
    again = capsys.readouterr()
    assert again.err == "declaration refused: the output file exists\n" and again.out == ""
    assert out_file.read_bytes() == before


def test_53_main_refusals_leave_no_file_and_an_unexpected_error_shows_only_its_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cell = "x1-ret-mom-c001"
    excluded = make_world(tmp_path, statuses={cell: "excluded"})
    patch_main(monkeypatch, excluded)
    out_file = tmp_path / "refused.json"
    assert k1_declaration.main(argv_of(excluded, out_file)) == 2
    err = capsys.readouterr().err
    assert err.startswith("declaration refused: ") and "excluded" in err and not out_file.exists()
    sub = tmp_path / "second"
    sub.mkdir()
    missing = make_world(sub)
    patch_main(monkeypatch, missing)
    missing.info["x1"]["scan_path"].unlink()
    assert k1_declaration.main(argv_of(missing, out_file)) == 2
    assert "has not ended" in capsys.readouterr().err and not out_file.exists()
    assert k1_declaration.main(argv_of(missing, out_file, digest="zz")) == 2
    assert capsys.readouterr().err.startswith("declaration refused: ") and not out_file.exists()

    def raising(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("secret 0.123")

    monkeypatch.setattr(k1_declaration, "build_declaration", raising)
    assert k1_declaration.main(argv_of(missing, out_file)) == 2
    err = capsys.readouterr().err
    assert err == "declaration failed: RuntimeError\n" and "secret" not in err and "0.123" not in err
    assert not out_file.exists()


def test_54_main_refuses_a_spent_read_a_bad_module_and_has_no_seed_option(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_file = tmp_path / "none.json"
    base = [
        "--out-root",
        str(tmp_path),
        "--run",
        "x1=a",
        "--run",
        "c1m=b",
        "--scan-commit",
        f"x1={COMMITS['x1']}",
        "--scan-commit",
        f"c1m={COMMITS['c1m']}",
        "--module-declaration",
        "x1=p",
        "--module-declaration",
        "c1m=q",
        "--code-digest",
        CODE_DIGEST,
        "--calibration-merge-sha256",
        MERGE_SHA,
        "--owner-declines",
        "0",
        "--out",
        str(out_file),
    ]
    for extra, expected in (
        (["--reads-spent", "1"], "sealed_reads_spent must be the plain int 0"),
        (["--reads-spent", "0", "--owner-declines", "1"], "owner_declines must be the plain int 0"),
        (["--reads-spent", "0", "--run", "t1=z"], "--run names a module that is not a K1 module"),
        (["--reads-spent", "0", "--run", "x1=other"], "--run names a module twice"),
        (["--reads-spent", "0", "--run", "nothing"], "--run must read MODULE=VALUE"),
        (["--reads-spent", "0", "--scan-commit", "x1=" + "9" * 40], "--scan-commit names a module twice"),
        (["--reads-spent", "0", "--module-declaration", "=p"], "--module-declaration must read MODULE=VALUE"),
    ):
        assert k1_declaration.main([*base, *extra]) == 2, extra
        captured = capsys.readouterr()
        assert captured.err == f"declaration refused: {expected}\n" and captured.out == "", extra
    assert not out_file.exists()
    options = [text for action in k1_declaration.build_parser()._actions for text in action.option_strings]
    assert "--out-root" in options and not any("seed" in text for text in options)


# 55: the parameters block


def test_55_the_parameters_are_the_source_constants(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = make_world(tmp_path)
    patch_world(monkeypatch, world, min_figures=None)
    parameters = build(world).as_mapping()["parameters"]
    assert parameters == {
        "nullResamples": x1_declaration.NULL_RESAMPLES,
        "signDraws": x1_declaration.SIGN_DRAWS,
        "nullMeanBlock": "5.0",
        "minStatDays": book.MIN_STAT_DAYS,
        "signBlockDays": book.SIGN_BLOCK_DAYS,
        "tolerance": "1e-12",
        "minFigures": k1_declaration.MIN_FIGURES,
        "plannedHeld": k1_declaration.PLANNED_HELD,
    }
    assert x1_declaration.NULL_MEAN_BLOCK == 5.0
    assert all(type(value) in (int, str) for value in parameters.values())
    monkeypatch.setattr(x1_declaration, "NULL_RESAMPLES", "2000")
    assert "NULL_RESAMPLES" in refusal(build, world)
