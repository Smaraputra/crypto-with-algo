"""Tests for sandbox.scan_as1 and the AS1 entry of sandbox.scan (build brief 62g), on synthetic data only.

A synthetic universe (the one of the AS1 study tests: 45 coins over 260 days that start on 2024-04-16 and end on
2024-12-31, with a sealed file of 2025-01 per symbol that nothing may open) is written to disk as fake `um-1d` and
`um-funding` pulls, and a cut AS1 study (six lines, an `avol`, an `ats` and a `vret` line with equal other fields at
both delays, one equal-weight control and the flat baseline, 100 draws) is run once through the runner. The scan reads
the run back from its files only. A second run on the same world, with no funding settlement on panel days 180 to 199
for any coin, serves the coverage tests.

Every test that builds a config or runs patches the declaration's two seeds to the small test seeds of the study test
file (`st.patch_seeds`, module scoped), because the scan's reader asks the study to parse the config and the study
compares its seeds with the declared ones at call time. No reserved seed is passed to anything. Each test name carries
the number of the test table of the brief (`test_NN_...`).
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import inspect
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import test_sandbox_as1_study as st

from r4 import stats as r4_stats
from sandbox import (
    EXPLORE_END_MS,
    as1_artifacts,
    as1_cells,
    briefcount,
    pulls,
    runlog,
    runner,
    scan,
    scan_as1,
    scan_c1m,
    scan_x1,
    scan_xs2,
    x1_cells,
)
from sandbox import as1_declaration as decl
from sandbox import as1_features as feat
from sandbox.studies import as1_activity_states as m
from sandbox.x1_universe import REQUIRED_COINS

STUDY = "as1_activity_states"
LOGGED = "sandbox.studies.as1_activity_states"
SCAN_NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC)
DAY_MS = st.DAY
FAST_RESAMPLES = 100
START = "2024-04-16"
N_DAYS = 260
HOLE = (180, 200)  # panel days with no funding settlement, in the gap world
FLAT = decl.BASELINE_FLAT_ID
EQW = "as1-eqw-H7-U30"
EQW_SHORT = "as1-eqw-H1-U30"
LINES = st.CUT_LINES  # avol, ats and vret at delay 0 and 1: one carrier per delay for the three signals
CONTROLS = st.CUT_CONTROLS
GAP_LINES = (st.CUT_LINES[0], st.CUT_LINES[1])
AVOL_ID, AVOL_ARM, ATS_ID, ATS_ARM, VRET_ID, VRET_ARM = (decl.line_id(line) for line in LINES)
BUMP = 0.37  # added to a stored value by the tests that corrupt a file
FULL_SPEC = scan.STUDIES[STUDY]  # the entry as the registry holds it, before any test cuts it
NEIGHBOURS = (
    "ab1_absorption_retest",
    "c1m_carry_positioning",
    "k1_combinations",
    "m1_atlas",
    "sh1_short_holds",
    "t1_time_series",
    "x1_cross_section",
    "xs2_flow_activity",
)
# The eight other entries as they were: the planned cells of each.
OTHERS = {
    "m1_atlas": 52,
    "x1_cross_section": 3_370,
    "t1_time_series": 675,
    "c1m_carry_positioning": 1_272,
    "xs2_flow_activity": 329,
    "k1_combinations": 53,
    "ab1_absorption_retest": 195,
    "sh1_short_holds": 287,
}
BRIEFS = {
    "k1_combinations_unrun": 8,
    "dr1_depth_rank": 4,
    "t1_time_series_drafts": 867,
    "c1m_carry_positioning_drafts": 144,
    "xs2_flow_activity_drafts": 416,
    "k1_combinations_drafts": 32,
    "m2_formation": 78,
    "m3_reaction": 380,
    "m4_models": 260,
    "dr2_depth_fade_banded": 4,
    "pz1_positioning_fade_banded": 6,
    "pm1_positioning_module": 13,
    "pm1_positioning_module_unrun": 12,
    "tf1_taker_flow_checks": 7,
    "tf1_charged_sharpe_extra": 1,
    "tf2_taker_flow_spot": 3,
    "edge_audit_scores": 14_528,
}


# A disk world


def _punch(patch: pytest.MonkeyPatch, hole: tuple[int, int]) -> None:
    """Make the study tests' world write no funding settlement on panel days `hole` (for every coin)."""
    real = st.funding_lines
    low, high = (st.ms_of(START) + day * DAY_MS for day in hole)

    def holed(first_ms: int, n_days: int) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for month, lines in real(first_ms, n_days).items():
            kept = [line for line in lines if not low <= int(line.split(",")[0]) < high]
            if kept:
                out[month] = kept
        return out

    patch.setattr(st, "funding_lines", holed)


@dataclasses.dataclass(frozen=True)
class Fx:
    base: Path
    out: Path
    world: st.W
    record: runner.RunRecord
    config: dict[str, Any]
    study_market: m.AS1Market
    market: scan_as1.AS1ScanMarket
    rows: dict[str, dict[str, Any]]
    lines: tuple[decl.AS1Cell, ...]
    controls: tuple[str, ...]
    scored: dict[str, x1_cells.CellResult]

    @property
    def run_dir(self) -> Path:
        return self.record.run_dir


def run_cut(
    base: Path, lines: tuple[decl.AS1Cell, ...], controls: tuple[str, ...], *, hole: tuple[int, int] | None = None
) -> Fx:
    seen: dict[str, Any] = {}
    real = m.score_part

    def recording(market: Any, *args: Any, **kwargs: Any) -> Any:
        scored = real(market, *args, **kwargs)
        seen["scored"] = scored
        return scored

    with pytest.MonkeyPatch.context() as patch:
        if hole is not None:
            _punch(patch, hole)
        world = st.build_world(base, start=START, n_days=N_DAYS)
        st.activate(patch, world)
        st.finish_world(world)
        m._MARKET.clear()
        patch.setattr(m, "lines", lambda kept: lines)
        patch.setattr(m, "controls", lambda: controls)
        patch.setattr(m, "NULL_RESAMPLES", st.DRAWS)
        patch.setattr(m, "SIGN_DRAWS", st.SIGN_DRAWS_CUT)
        patch.setattr(m, "check_charged", lambda planned, declaration: None)
        patch.setattr(m, "score_part", recording)
        config = st.make_config(world)
        declaration, _ = m.rebuild_declaration(world.paths, runner.fingerprint(config["datasets"]))
        study_market = m.load_market(world.paths, declaration)
        revision = base / "REVISION"
        revision.write_text(st.COMMIT + "\n", encoding="utf-8")
        record = runner.run_study(
            m,
            LOGGED,
            config,
            base / "out",
            revision_file=revision,
            now=lambda: datetime(2026, 12, 6, 11, 0, tzinfo=UTC),
        )
        m._MARKET.clear()
    (record.run_dir / scan_x1.CONFIG_FILE).write_text(json.dumps(config), encoding="utf-8")
    rows = {str(row["recordId"]): row for row in record.rows}
    scan_market = scan_as1.load(scan_as1.config_of(record.run_dir), record.rows[0])
    scored = {r.cell_id: r for r in seen["scored"] if isinstance(r, x1_cells.CellResult)}
    assert set(scored) == {decl.line_id(line) for line in lines}
    return Fx(base, base / "out", world, record, config, study_market, scan_market, rows, lines, controls, scored)


@pytest.fixture(scope="module", autouse=True)
def seeds() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        st.patch_seeds(patch)
        yield


@pytest.fixture(scope="module")
def fx(seeds: None, tmp_path_factory: pytest.TempPathFactory) -> Fx:
    return run_cut(tmp_path_factory.mktemp("scan-as1"), LINES, CONTROLS)


@pytest.fixture(scope="module")
def gap_fx(seeds: None, tmp_path_factory: pytest.TempPathFactory) -> Fx:
    """An `avol` delay-0 line with its delay-1 arm and the flat baseline, on a world with no funding settlement on panel
    days 180 to 199 for any coin."""
    return run_cut(tmp_path_factory.mktemp("scan-as1-gap"), GAP_LINES, (FLAT,), hole=HOLE)


def series_of(
    fx_: Fx,
    run_dir: Path | None = None,
    market: scan_as1.AS1ScanMarket | None = None,
    rows: dict[str, dict[str, Any]] | None = None,
) -> Any:
    return scan_as1.series_reader(run_dir or fx_.run_dir, market or fx_.market, fx_.rows if rows is None else rows)


# Helpers on the parquet files (as the XS2 scan tests)


def _read_groups(path: Path) -> tuple[pa.Schema, list[pa.Table]]:
    file = pq.ParquetFile(path)
    schema = file.schema_arrow
    tables = [file.read_row_group(g) for g in range(file.metadata.num_row_groups)]
    file.close()
    return schema, tables


def _write_groups(path: Path, schema: pa.Schema, tables: list[pa.Table]) -> None:
    with pq.ParquetWriter(path, schema, compression=as1_artifacts.PARQUET_COMPRESSION) as writer:
        for table in tables:
            writer.write_table(table)


def _rewrite(path: Path, edit: Callable[[int, pa.Table], pa.Table]) -> None:
    schema, tables = _read_groups(path)
    _write_groups(path, schema, [edit(g, table) for g, table in enumerate(tables)])


def _group_index(path: Path, names: tuple[str, ...], wanted: tuple[str, ...]) -> int:
    _, tables = _read_groups(path)
    for group, table in enumerate(tables):
        if tuple(str(table.column(n)[0].as_py()) for n in names) == wanted:
            return group
    raise AssertionError(f"no group {wanted} in {path.name}")


def _set_column(table: pa.Table, name: str, values: np.ndarray) -> pa.Table:
    index = table.schema.get_field_index(name)
    return table.set_column(index, name, pa.array(values, table.schema.field(name).type))


def _copy_run(fx_: Fx, base: Path) -> Path:
    target = base / "run"
    shutil.copytree(fx_.run_dir, target)
    return target


def _twin_of(fx_: Fx, record_id: str) -> str:
    _, tables = _read_groups(fx_.run_dir / as1_artifacts.WEIGHTS_FILE)
    names = [str(t.column("book")[0].as_py()) for t in tables if str(t.column("cell")[0].as_py()) == record_id]
    return next(name for name in names if name.startswith(as1_artifacts.TWIN_PREFIX))


def _corrupt_weight(fx_: Fx, run_dir: Path, record_id: str, book_name: str) -> None:
    """Add BUMP to one stored weight in the middle of a book and rewrite that book's funding rows from the corrupted
    weights, so that the rows still equal the raw settlements of the pull and only the rebuild can refuse."""
    weights, funding = run_dir / as1_artifacts.WEIGHTS_FILE, run_dir / as1_artifacts.FUNDING_FILE
    w_at = _group_index(weights, ("cell", "book"), (record_id, book_name))

    def edit(g: int, table: pa.Table) -> pa.Table:
        if g != w_at:
            return table
        values = table.column("weight").to_numpy().copy()
        values[len(values) // 2] += BUMP
        return _set_column(table, "weight", values)

    _rewrite(weights, edit)
    file = pq.ParquetFile(weights)
    w_cols = as1_artifacts._group_columns(file, w_at, scan_x1.CELL_COLUMNS)
    file.close()
    assert w_cols is not None
    prep = fx_.market.prepared
    panel = prep.panel
    grid = as1_artifacts._Grid(day0=int(panel.days[0]), shape=panel.open.shape, coins=pd.Index(panel.symbols))
    weight = as1_artifacts._dense(grid, w_cols, ("weight", "traded", "cost"), "w")["weight"]
    start = int(fx_.scored[record_id].start)  # type: ignore[arg-type]
    fund = as1_artifacts._settlement_funding(prep, fx_.market.funding, weight, start)
    f_day, f_coin = np.nonzero(fund != 0.0)
    f_cols = {
        "day": panel.days[f_day + start],
        "symbol": np.asarray(panel.symbols)[f_coin],
        "funding": fund[f_day, f_coin],
    }
    table = as1_artifacts._book_table(as1_artifacts.BOOK_FUNDING_SCHEMA, record_id, book_name, f_cols)
    f_at = _group_index(funding, ("cell", "book"), (record_id, book_name))
    _rewrite(funding, lambda g, t: table if g == f_at else t)


def _bump_funding_row(run_dir: Path, record_id: str) -> None:
    """Change one stored funding row of the line's own book, so that no settlement of the pull gives it."""
    path = run_dir / as1_artifacts.FUNDING_FILE
    group = _group_index(path, ("cell", "book"), (record_id, as1_artifacts.BOOK_CELL))

    def edit(g: int, table: pa.Table) -> pa.Table:
        if g != group:
            return table
        values = table.column("funding").to_numpy().copy()
        values[len(values) // 2] += BUMP
        return _set_column(table, "funding", values)

    _rewrite(path, edit)


def _break_flat(run_dir: Path) -> None:
    path = run_dir / as1_artifacts.DAILY_FILE
    group = _group_index(path, ("cell",), (FLAT,))

    def edit(g: int, table: pa.Table) -> pa.Table:
        if g != group:
            return table
        values = table.column("net").to_numpy().copy()
        values[0] = 0.001
        return _set_column(table, "net", values)

    _rewrite(path, edit)


def _message_of(call: Callable[[], Any]) -> str:
    with pytest.raises(scan.ScanError) as caught:
        call()
    return str(caught.value)


# 1. The registry entry


def test_01_the_registry_entry_validates_and_names_the_study() -> None:
    spec = scan.STUDIES[STUDY]

    scan.check_registry_counts(scan.STUDIES)
    assert scan.check_selection(scan.STUDIES) is None
    assert scan.check_centered(scan.STUDIES) is None
    assert spec.name == STUDY and spec.logged_name == m.__name__ == LOGGED
    assert spec.planned_cells == 425 == decl.PLANNED_CHARGED
    assert (spec.fitted, spec.fitted_keys, spec.eras, spec.timeframes) == (False, (), ("perp",), ("1d",))
    assert spec.book is True and spec.reader == scan_as1.__name__ == scan.AS1_READER == "sandbox.scan_as1"
    assert spec.config_of is scan._as1_config and spec.load is scan._as1_load
    assert len(spec.cells) == 208 == len(decl.expand_cells())
    trial_ids = {decl.line_id(line) for line in decl.trial_lines()}
    assert len(trial_ids) == 416
    assert {cell.record_id for cell in spec.cells} | {cell.arm_id for cell in spec.cells} == trial_ids
    assert spec.charged_ids == set(decl.registry_ids()) and len(spec.charged_ids) == 425
    eight = tuple(i for i in decl.control_ids() if i != FLAT)
    assert len(eight) == 8 and all(i.startswith("as1-eqw-") for i in eight)
    assert spec.extra_charged_ids == eight
    assert set(eight) == {
        "as1-eqw-H1-U30",
        "as1-eqw-H7-U30",
        "as1-eqw-H28-U30",
        "as1-eqw-H1-U50",
        "as1-eqw-H7-U50",
        "as1-eqw-H28-U50",
        "as1-eqw-H7-U100",
        "as1-eqw-H28-U100",
    }
    assert f"as1-eqw-H{decl.EXCLUDED_HOLD}-U{decl.EXCLUDED_UNIVERSE}" not in eight
    assert all(cell.record_id.endswith("-d0") and cell.arm_id == cell.record_id[:-1] + "1" for cell in spec.cells)
    assert {cell.baseline_id for cell in spec.cells} == {FLAT} and {cell.timeframe for cell in spec.cells} == {"1d"}


# 2. N is unchanged


def test_02_the_planned_count_is_the_same_before_and_after_the_move_computed_from_the_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty-briefs"
    empty.mkdir()
    real_studies = scan.STUDIES
    registry, briefs = scan.planned_parts()

    assert registry == {**OTHERS, STUDY: 425}
    assert briefs == BRIEFS
    assert (sum(registry.values()), sum(briefs.values())) == (6_658, 16_763)  # UNVERIFIED hand sums
    after = sum(registry.values()) + sum(briefs.values())
    assert after == 23_421
    assert scan.trials_of(tmp_path) == (after, after, 0)
    assert briefcount.code_count(STUDY, registry, briefs) == 425
    assert briefcount.check(empty, registry, briefs)["codeTotal"] == 23_421
    with pytest.raises(scan.ScanError, match="both PLANNED_BRIEFS and STUDIES"):
        scan.check_briefs_not_registered({STUDY: 425}, real_studies)

    # The state before the move: the key is in the briefs and not in the registry.
    monkeypatch.setattr(scan, "STUDIES", MappingProxyType({n: s for n, s in real_studies.items() if n != STUDY}))
    monkeypatch.setattr(scan, "PLANNED_BRIEFS", {**scan.PLANNED_BRIEFS, decl.PLANNED_KEY: decl.PLANNED_CHARGED})
    before_registry, before_briefs = scan.planned_parts()
    before = sum(before_registry.values()) + sum(before_briefs.values())

    assert before == after
    assert scan.trials_of(tmp_path) == (after, after, 0)
    assert briefcount.code_count(STUDY, before_registry, before_briefs) == 425
    assert briefcount.check(empty, before_registry, before_briefs)["codeTotal"] == 23_421
    scan.check_briefs_not_registered(scan.PLANNED_BRIEFS, scan.STUDIES)


# 3. The other entries


def test_03_the_other_entries_are_what_they_were() -> None:
    assert list(scan.STUDIES) == [*OTHERS, STUDY]
    for name, planned in OTHERS.items():
        assert scan.STUDIES[name].planned_cells == planned, name
    m1 = scan.STUDIES["m1_atlas"]
    cells = [[c.record_id, c.family, c.parameter, c.timeframe, c.arm_id, c.baseline_id] for c in m1.cells]
    assert hashlib.sha256(json.dumps(cells).encode()).hexdigest() == (
        "ad86d0a00f427b4b0c0f7c6e83bfc4a2f67b180192f0ab0e403b807ad41e175c"
    )
    for name, want in {
        "x1_cross_section": (True, "sandbox.scan_x1", 1_680),
        "t1_time_series": (False, "sandbox.scan_t1", 336),
        "c1m_carry_positioning": (True, "sandbox.scan_c1m", 632),
        "xs2_flow_activity": (True, "sandbox.scan_xs2", 160),
        "sh1_short_holds": (False, "sandbox.scan_sh1", 143),
    }.items():
        other = scan.STUDIES[name]
        assert (other.book, other.reader, len(other.cells)) == want, name
    sh1 = scan.STUDIES["sh1_short_holds"]
    assert (sh1.selection, sh1.place, sh1.centered) == ("module", 1, True)
    assert sh1.neighbours == tuple(n for n in NEIGHBOURS if n != "sh1_short_holds")
    assert scan.module_count(sh1, scan.STUDIES) == 6_233
    for name in (n for n in OTHERS if n != "sh1_short_holds"):
        signed = scan.STUDIES[name]
        assert (signed.selection, signed.place, signed.neighbours, signed.centered) == ("signed", None, (), None), name


# 4. One carrier, three signals


def test_04_no_two_cells_share_an_id_and_an_avol_an_ats_and_a_vret_line_with_equal_other_fields_differ() -> None:
    spec = scan.STUDIES[STUDY]
    ids = [cell.record_id for cell in spec.cells]
    arms = [cell.arm_id for cell in spec.cells]
    assert len(set(ids)) == len(ids) == 208 and len(set(arms)) == len(arms) == 208 and not set(ids) & set(arms)
    avol, ats, vret = LINES[0], LINES[2], LINES[4]
    assert decl.carrier(avol) == decl.carrier(ats) == decl.carrier(vret)  # the trap: one carrier for the signals
    assert decl.carrier(LINES[1]) == decl.carrier(LINES[3]) == decl.carrier(LINES[5])
    by_id = {cell.record_id: cell for cell in spec.cells}
    one, two, three = by_id[AVOL_ID], by_id[ATS_ID], by_id[VRET_ID]
    assert len({one.record_id, two.record_id, three.record_id}) == 3
    assert len({one.arm_id, two.arm_id, three.arm_id}) == 3
    for cell, line in ((one, avol), (two, ats), (three, vret)):
        assert cell.arm_id == decl.line_id(dataclasses.replace(line, delay=1))
    assert [(c.family, c.parameter) for c in (one, two, three)] == [("avol-mom", 7), ("ats-mom", 7), ("vret-mom", 7)]
    assert AVOL_ID == "as1-avol-L7-mom-H7-U30-q5-d0"  # UNVERIFIED, from the id form


# 5. The module line of the entry


def test_05_the_module_line_of_the_entry() -> None:
    spec = scan.STUDIES[STUDY]

    assert spec.selection == scan.SELECTION_MODULE == "module"
    assert spec.place == 2 and spec.centered is False
    assert spec.neighbours == NEIGHBOURS == tuple(sorted(n for n in scan.STUDIES if n != STUDY))
    assert scan.module_count(spec, scan.STUDIES) == 6_658 == 425 + sum(OTHERS.values())  # UNVERIFIED hand sum
    line = scan.module_line(spec, scan.STUDIES)
    assert line is not None
    assert line.count == 6_658 and line.level == 0.05 and line.place == 2 and line.neighbours == NEIGHBOURS
    assert abs(r4_stats.normal_quantile(1 - 0.05 / 6_658) - 4.328) < 5e-4  # UNVERIFIED hand value
    assert scan.is_covered(spec) is False
    assert STUDY not in scan.SIGNED_ONLY and STUDY not in scan.NEVER_CENTERED

    def registry_with(**change: Any) -> dict[str, scan.StudySpec]:
        return {**scan.STUDIES, STUDY: dataclasses.replace(spec, **change)}

    with pytest.raises(scan.ScanError, match="is a book study and may not carry the corrected item 2"):
        scan.check_centered(registry_with(centered=True))
    with pytest.raises(scan.ScanError, match="carries no explicit `centered` value"):
        scan.check_centered(registry_with(centered=None))
    with pytest.raises(scan.ScanError, match="which sh1_short_holds holds already"):
        scan.check_selection(registry_with(place=1))
    with pytest.raises(scan.ScanError, match="lists itself as a neighbour"):
        scan.check_selection(registry_with(neighbours=(*NEIGHBOURS, STUDY)))
    with pytest.raises(scan.ScanError, match="runs under the signed line and lists neighbours"):
        scan.check_selection(registry_with(selection="signed"))


# 6. config_of


def test_06_config_of_is_x1s_on_a_folder_with_a_report_section_with_a_file_and_with_neither(tmp_path: Path) -> None:
    printed = tmp_path / "printed"
    printed.mkdir()
    (printed / "report.md").write_text('# Run\n\n## Config\n\n```json\n{"a": 1}\n```\n', encoding="utf-8")
    (printed / scan_x1.CONFIG_FILE).write_text('{"a": 2}', encoding="utf-8")
    filed = tmp_path / "filed"
    filed.mkdir()
    (filed / scan_x1.CONFIG_FILE).write_text('{"b": 3}', encoding="utf-8")
    neither = tmp_path / "neither"
    neither.mkdir()

    assert scan_as1.config_of(printed) == scan_x1.config_of(printed) == {"a": 1}
    assert scan_as1.config_of(filed) == scan_x1.config_of(filed) == {"b": 3}
    mine = _message_of(lambda: scan_as1.config_of(neither))
    assert mine == _message_of(lambda: scan_x1.config_of(neither))
    assert "prints no config" in mine and "\n" not in mine
    assert scan.STUDIES[STUDY].config_of(filed) == {"b": 3}


def test_06_a_the_config_of_the_fixture_is_the_one_the_run_was_given(fx: Fx) -> None:
    assert scan_as1.config_of(fx.run_dir) == fx.config
    assert runner.config_hash(scan_as1.config_of(fx.run_dir)) == fx.record.rows[0]["configHash"]


# 7. load and the study's prepared panel


def _same(left: Any, right: Any, where: str) -> None:
    """Field by field equality of two prepared objects (arrays bit for bit, NaN equal to NaN)."""
    if isinstance(left, np.ndarray):
        np.testing.assert_array_equal(left, right, err_msg=where)
    elif dataclasses.is_dataclass(left) or hasattr(left, "_fields"):
        names = [f.name for f in dataclasses.fields(left)] if dataclasses.is_dataclass(left) else list(left._fields)
        for name in names:
            _same(getattr(left, name), getattr(right, name), f"{where}.{name}")
    elif isinstance(left, dict):
        assert left.keys() == right.keys(), where
        for key in left:
            _same(left[key], right[key], f"{where}[{key}]")
    elif isinstance(left, tuple):
        assert len(left) == len(right), where
        for index, (a, b) in enumerate(zip(left, right, strict=True)):
            _same(a, b, f"{where}[{index}]")
    else:
        assert left == right, where


def _expected_span(world: st.W) -> dict[str, tuple[int, int]]:
    """The first open and the last close of each coin's daily bars, from the way the world writes them: a coin listed
    late starts `offset` days after the world and every coin ends with the world."""
    span = {}
    for i, symbol in enumerate(world.symbols):
        offset = 0 if i < len(REQUIRED_COINS) + 30 else 15 * (i - len(REQUIRED_COINS) - 29)
        span[symbol] = (world.start_ms + offset * DAY_MS, world.start_ms + world.n_days * DAY_MS)
    return span


def test_07_the_prepared_panel_equals_the_study_s_field_by_field_and_the_spans_are_the_daily_bars(fx: Fx) -> None:
    study = m.book_prepared(fx.study_market).base

    _same(fx.market.prepared, study, "prepared")
    assert isinstance(fx.market.prepared, x1_cells.Prepared)
    assert isinstance(fx.market, scan_as1.AS1ScanMarket) and isinstance(fx.market, scan_x1.BookMarket)
    assert {f.name for f in dataclasses.fields(scan_as1.AS1ScanMarket)} == {
        f.name for f in dataclasses.fields(scan_x1.BookMarket)
    }  # no field of its own, so the daily trade-count array is dropped
    assert tuple(fx.market.bars) == ("1d",) == tuple(fx.market.costs)
    assert fx.market.bars["1d"] == {} and fx.market.costs["1d"] == {}
    assert set(fx.market.funding) == set(fx.study_market.universe.funding)
    for symbol, frame in fx.market.funding.items():
        pd.testing.assert_frame_equal(frame, fx.study_market.universe.funding[symbol])
    assert dict(fx.market.hour_span) == _expected_span(fx.world)
    assert fx.world.start_ms + fx.world.n_days * DAY_MS == EXPLORE_END_MS  # the world ends on the cut
    assert max(close for _, close in fx.market.hour_span.values()) == EXPLORE_END_MS


# 8. What load opens


def test_08_load_opens_only_the_two_pulls_and_builds_no_score(fx: Fx, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []  # every path the pull module asks for, also of a file it then leaves unopened
    read: list[str] = []  # every file handed to a file reader: this is what "opened" means for the sealed month
    real = pulls._zip_path
    real_kline, real_funding = pulls.read_kline_file, pulls.read_funding_file

    def recording(directory: Path, key: str) -> Path:
        opened.append(f"{Path(directory).name}/{key}")
        return real(directory, key)

    def reading_kline(path: str | Path) -> pd.DataFrame:
        read.append(str(path))
        return real_kline(path)

    def reading_funding(path: str | Path) -> pd.DataFrame:
        read.append(str(path))
        return real_funding(path)

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the reader of the scan must not call this")

    monkeypatch.setattr(pulls, "_zip_path", recording)
    monkeypatch.setattr(pulls, "read_kline_file", reading_kline)
    monkeypatch.setattr(pulls, "read_funding_file", reading_funding)
    monkeypatch.setattr(m, "build_market", refuse)
    monkeypatch.setattr(m, "load_market", refuse)
    monkeypatch.setattr(m, "read_preflight", refuse)
    monkeypatch.setattr(feat, "scores_from_activity", refuse)
    monkeypatch.setattr(feat, "signal_matrix", refuse)
    monkeypatch.setattr(decl, "load_input_rule", refuse)
    monkeypatch.setattr(as1_cells, "prepare_as1", refuse)

    market = scan_as1.load(scan_as1.config_of(fx.run_dir), fx.record.rows[0])

    assert market.prepared is not None
    assert {entry.split("/")[0] for entry in opened} == {fx.world.bars_dir.name, fx.world.fund_dir.name}
    # `pulls._zip_path` only joins a path. The pull module asks for the path of every file its manifest lists and
    # then leaves a file of a sealed period unopened (`pulls._load_and_merge`), so the sealed month is judged on the
    # files handed to a reader. The fixture holds one sealed file per symbol in each pull, so the last line is a
    # real check: the lookups name them and no reader gets one.
    sealed_asked = [entry for entry in opened if "2025-01" in entry]
    assert {entry.split("/")[0] for entry in sealed_asked} == {fx.world.bars_dir.name, fx.world.fund_dir.name}
    assert read and not [path for path in read if "2025-01" in path]  # nothing of the sealed month is opened


# 9. The reader's guards


def test_09_the_guards_of_load(fx: Fx, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = scan_as1.config_of(fx.run_dir)
    real = m.load_activity(fx.world.paths)
    universe = real.universe

    late_panel = dataclasses.replace(universe.panel, days=universe.panel.days + 700 * DAY_MS)
    late = feat.ActivityMarket(universe=dataclasses.replace(universe, panel=late_panel), trades=real.trades)
    monkeypatch.setattr(m, "load_activity", lambda paths: late)
    with pytest.raises(scan.ScanError, match="um-1d bars close after the end of exploration"):
        scan_as1.load(config, fx.record.rows[0])

    # The edge of the guard: the fixture's last bar closes at the cut, so one day later its last bar opens on it.
    one_late = dataclasses.replace(universe.panel, days=universe.panel.days + DAY_MS)
    shifted = feat.ActivityMarket(universe=dataclasses.replace(universe, panel=one_late), trades=real.trades)
    monkeypatch.setattr(m, "load_activity", lambda paths: shifted)
    with pytest.raises(scan.ScanError, match="um-1d bars close after the end of exploration"):
        scan_as1.load(config, fx.record.rows[0])

    symbol = sorted(universe.funding)[0]
    funding = dict(universe.funding)
    last = funding[symbol].iloc[[-1]].copy()
    last["time"] = EXPLORE_END_MS
    funding[symbol] = pd.concat([funding[symbol], last], ignore_index=True)
    sealed = feat.ActivityMarket(universe=dataclasses.replace(universe, funding=funding), trades=real.trades)
    monkeypatch.setattr(m, "load_activity", lambda paths: sealed)
    with pytest.raises(scan.ScanError, match=f"funding of {symbol} holds a row at or after the end of exploration"):
        scan_as1.load(config, fx.record.rows[0])
    monkeypatch.undo()

    with pytest.raises(scan.ScanError, match="the config of the AS1 run is refused by the study"):
        scan_as1.load({**config, "seed": 1}, fx.record.rows[0])
    moved = [
        {**d, "path": str(tmp_path / "missing.json")} if d["id"] == m.CLASSES_ID else d for d in config["datasets"]
    ]
    message = _message_of(lambda: scan_as1.load({**config, "datasets": moved}, fx.record.rows[0]))
    assert message.startswith("the AS1 universe cannot be reloaded: ") and "\n" not in message


# 10. verify_artifacts


def _cut_root(fx_: Fx, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # The module line of the cut entry looks its neighbours up in `STUDIES`, so the cut entry joins the real registry.
    monkeypatch.setattr(scan, "STUDIES", {**scan.STUDIES, STUDY: cut_spec(fx_)})
    monkeypatch.setattr(scan, "PLANNED_BRIEFS", {})
    monkeypatch.setattr(scan, "RESAMPLES", FAST_RESAMPLES)
    target = tmp_path / "out"
    shutil.copytree(fx_.out, target)
    return target


def cut_spec(fx_: Fx) -> scan.StudySpec:
    """The AS1 entry cut to the cells of the fixture run: three cells, their arms, the baseline and the one control."""
    cell_ids = {decl.line_id(line) for line in fx_.lines if line.delay == 0}
    cells = tuple(cell for cell in FULL_SPEC.cells if cell.record_id in cell_ids)
    controls = tuple(c for c in fx_.controls if c != FLAT)
    spec = dataclasses.replace(
        FULL_SPEC, planned_cells=len(fx_.lines) + len(fx_.controls), cells=cells, extra_charged_ids=controls
    )
    # UNVERIFIED: three cells, three arms, the baseline and `EQW` make 8.
    assert len(cells) == 3 and len(spec.charged_ids) == spec.planned_cells == 8
    assert spec.extra_charged_ids == (EQW,)
    return spec


@pytest.fixture
def root(fx: Fx, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return _cut_root(fx, tmp_path, monkeypatch)


def test_10_verify_artifacts_requires_the_four_names_and_agrees_with_the_scan_where_both_apply(root: Path) -> None:
    run_dir = next((root / "runs" / LOGGED).iterdir())
    (pick,) = scan.complete_runs(root, LOGGED)

    checked = scan_as1.verify_artifacts(run_dir, pick)

    assert [entry["path"] for entry in checked] == list(as1_artifacts.ARTIFACT_FILES) and len(checked) == 4
    assert as1_artifacts.FEATURES_FILE in {entry["path"] for entry in checked}
    for other in (scan.verify_artifacts, scan_c1m.verify_artifacts):
        with pytest.raises(scan.ScanError, match="lists no artifact"):
            other(run_dir, pick)

    result_path = run_dir / scan.RESULT_FILE
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    for name in as1_artifacts.ARTIFACT_FILES:
        changed = {**payload, "artifacts": [a for a in payload["artifacts"] if a["path"] != name]}
        result_path.write_text(json.dumps(changed), encoding="utf-8")
        with pytest.raises(scan.ScanError, match=f"run .* lists no artifact {name}"):
            scan_as1.verify_artifacts(run_dir, pick)
    result_path.write_text(json.dumps({**payload, "artifacts": "none"}), encoding="utf-8")
    same = _message_of(lambda: scan_as1.verify_artifacts(run_dir, pick))
    assert same == _message_of(lambda: scan_c1m.verify_artifacts(run_dir, pick)) and "lists no artifacts" in same
    result_path.write_text("{", encoding="utf-8")
    assert "is unreadable" in _message_of(lambda: scan_as1.verify_artifacts(run_dir, pick))
    result_path.write_text(json.dumps(payload), encoding="utf-8")

    # An artifact that lies outside the run folder is refused although the file exists there with the right hash.
    outside = run_dir.parent / "outside.parquet"
    shutil.copyfile(run_dir / as1_artifacts.FEATURES_FILE, outside)
    moved = [
        {**a, "path": f"../{outside.name}"} if a["path"] == as1_artifacts.FEATURES_FILE else a
        for a in payload["artifacts"]
    ]
    result_path.write_text(json.dumps({**payload, "artifacts": moved}), encoding="utf-8")
    mine = _message_of(lambda: scan_as1.verify_artifacts(run_dir, pick))
    assert re.match(r"artifact \.\./outside\.parquet of run \S+ is missing from ", mine)
    assert mine == _message_of(lambda: scan_c1m.verify_artifacts(run_dir, pick))
    outside.unlink()
    result_path.write_text(json.dumps(payload), encoding="utf-8")

    # A wrong hash of features.parquet is refused although the scan never reads that file, and so is a missing one.
    with open(run_dir / as1_artifacts.FEATURES_FILE, "ab") as handle:
        handle.write(b"x")
    mine = _message_of(lambda: scan_as1.verify_artifacts(run_dir, pick))
    assert re.fullmatch(r"artifact features\.parquet of run \S+ does not match its hash in result\.json", mine)
    assert mine == _message_of(lambda: scan_c1m.verify_artifacts(run_dir, pick))
    assert mine == _message_of(lambda: scan.verify_artifacts(run_dir, pick))
    (run_dir / as1_artifacts.FEATURES_FILE).unlink()
    mine = _message_of(lambda: scan_as1.verify_artifacts(run_dir, pick))
    assert re.match(r"artifact features\.parquet of run \S+ is missing from ", mine)
    assert mine == _message_of(lambda: scan_c1m.verify_artifacts(run_dir, pick))
    assert mine == _message_of(lambda: scan.verify_artifacts(run_dir, pick))
    result_path.write_text(json.dumps({**payload, "rows": payload["rows"][:-1]}), encoding="utf-8")
    mine = _message_of(lambda: scan_as1.verify_artifacts(run_dir, pick))
    assert "disagrees with the rows of run" in mine
    assert mine == _message_of(lambda: scan_c1m.verify_artifacts(run_dir, pick))
    assert mine == _message_of(lambda: scan.verify_artifacts(run_dir, pick))


# 11. judged_rows


def test_11_judged_rows_relabel_a_book_figure_keep_a_cell_with_none_and_drop_an_arm_with_none() -> None:
    cells = decl.expand_cells()
    cell, other, third = cells[0], cells[1], cells[2]
    cell_id, other_id, third_id = (decl.line_id(c) for c in (cell, other, third))
    arm = decl.line_id(dataclasses.replace(cell, delay=1))
    other_arm = decl.line_id(dataclasses.replace(other, delay=1))
    figure = {"label": "book", "net": 0.1, "p": 0.5, "extra": {"pSign": 0.2}}
    perp = {**figure, "label": "perp"}
    empty = {"label": "book", "net": None, "p": None, "extra": {}}
    rows = {
        cell_id: {"kind": "trial", "figures": [figure]},
        other_id: {"kind": "trial", "figures": [empty]},
        third_id: {"kind": "trial", "figures": [perp]},  # a figure of another label is no figure of the study
        arm: {"kind": "trial", "figures": [empty]},
        other_arm: {"kind": "trial", "figures": [perp]},  # an arm whose only figure has another label holds none
        FLAT: {"kind": "control", "figures": [{"label": "book", "net": 0.0}]},
        EQW: {"kind": "control", "figures": [{"label": "book", "net": 0.3, "extra": {}}]},
        EQW_SHORT: {"kind": "control", "figures": [empty]},
    }

    judged = scan_as1.judged_rows(rows)

    assert judged[cell_id]["figures"] == [perp]
    assert judged[cell_id]["figures"][0]["extra"]["pSign"] == 0.2
    assert judged[other_id]["figures"] == [] and judged[third_id]["figures"] == []  # a cell with no figure stays
    assert arm not in judged and other_arm not in judged  # an arm with no figure of the study is left out
    assert judged[FLAT]["figures"][0]["label"] == "perp" and judged[EQW]["figures"][0]["label"] == "perp"
    assert EQW_SHORT not in judged
    assert rows[cell_id]["figures"][0]["label"] == "book"  # the rows of the run are not changed


# 12. The series of a line


def test_12_the_series_of_a_line_is_the_studys_own_net_and_tested_net(fx: Fx) -> None:
    reader = series_of(fx)
    figures = 0
    for line in fx.lines:
        record_id = decl.line_id(line)
        result = fx.scored[record_id]
        assert result.status == x1_cells.STATUS_OK
        figures += 1
        built = reader(record_id, "1d")
        assert np.array_equal(built.days, result.days) and np.array_equal(built.values, result.net)
        if line.delay == 0:
            assert result.tested_net is not None and np.array_equal(built.drift_free, result.tested_net)
        else:
            expected = np.full(len(result.net), np.nan) if result.tested_net is None else result.tested_net
            assert np.array_equal(built.drift_free, expected, equal_nan=True)
        assert built.n_coins == len(built.coins) > 0 and built.has_series and built.funding_flags == {}
        own = int(result.held_per_day.sum())  # type: ignore[union-attr]
        if line.delay == 0:
            assert built.held_coin_days >= own > 0  # the union of the line's and its twins' coin-days
        else:
            assert built.held_coin_days == own > 0  # a delay-1 arm: its own book only
    assert figures == 6
    first_day = int(fx.scored[AVOL_ID].days[0])  # type: ignore[index]
    weights = fx.run_dir / as1_artifacts.WEIGHTS_FILE
    table = pq.read_table(weights, filters=[("cell", "=", AVOL_ID)]).to_pandas()
    held = table[(table["weight"] != 0.0) & (table["day"] >= first_day)]
    own_book = held[held["book"] == as1_artifacts.BOOK_CELL]
    own_pairs = set(zip(own_book["day"], own_book["symbol"], strict=True))
    pairs = set(zip(held["day"], held["symbol"], strict=True))
    assert any(b.startswith(as1_artifacts.TWIN_PREFIX) for b in table["book"].unique())
    assert reader(AVOL_ID, "1d").held_coin_days == len(pairs) > len(own_pairs)  # a twin's coin-day counts


# 13. Three signals, one carrier


def test_13_three_signals_with_one_carrier_are_each_rebuilt_from_their_own_books(fx: Fx, tmp_path: Path) -> None:
    reader = series_of(fx)
    avol, ats, vret = reader(AVOL_ID, "1d"), reader(ATS_ID, "1d"), reader(VRET_ID, "1d")
    assert np.array_equal(avol.days, ats.days) and np.array_equal(ats.days, vret.days)
    for one, other in ((avol, ats), (avol, vret), (ats, vret)):
        assert not np.array_equal(one.values, other.values)
        assert not np.array_equal(one.drift_free, other.drift_free)
    for record_id, built in ((AVOL_ID, avol), (ATS_ID, ats), (VRET_ID, vret)):
        assert np.array_equal(built.values, fx.scored[record_id].net)
    arms = [reader(arm, "1d") for arm in (AVOL_ARM, ATS_ARM, VRET_ARM)]
    for one, other in ((arms[0], arms[1]), (arms[0], arms[2]), (arms[1], arms[2])):
        assert np.array_equal(one.days, other.days) and not np.array_equal(one.values, other.values)
    for arm_id, built in zip((AVOL_ARM, ATS_ARM, VRET_ARM), arms, strict=True):
        assert np.array_equal(built.values, fx.scored[arm_id].net)

    run_dir = _copy_run(fx, tmp_path / "avol-corrupted")
    _corrupt_weight(fx, run_dir, AVOL_ID, as1_artifacts.BOOK_CELL)
    corrupted = series_of(fx, run_dir)
    message = _message_of(lambda: corrupted(AVOL_ID, "1d"))
    assert AVOL_ID in message and ATS_ID not in message and VRET_ID not in message
    again = series_of(fx, run_dir)
    for record_id in (ATS_ID, ATS_ARM, VRET_ID, VRET_ARM):  # each of the others is read from its own books
        assert np.array_equal(again(record_id, "1d").values, fx.scored[record_id].net)


# 14. The flat baseline


def test_14_the_flat_baseline_is_a_series_of_zeros_with_no_coin_and_a_day_that_is_not_zero_is_refused(
    fx: Fx, tmp_path: Path
) -> None:
    built = series_of(fx)(FLAT, "1d")

    assert built.coins == () and built.held_coin_days == 0 and built.has_series
    assert built.uncovered_coin_days == 0 and dict(built.uncovered_by_kind) == {"a": 0, "b": 0, "c": 0}
    assert np.all(built.values == 0.0) and len(built.days) == len(fx.market.prepared.panel.days)

    run_dir = _copy_run(fx, tmp_path / "flat")
    _break_flat(run_dir)
    message = _message_of(lambda: series_of(fx, run_dir)(FLAT, "1d"))
    assert FLAT in message and "not a flat series" in message and "\n" not in message


# 15. Coverage by kind


def _inside_gap(fx_: Fx, days: np.ndarray) -> np.ndarray:
    first, stop = HOLE
    index = (days - int(fx_.market.prepared.panel.days[0])) // DAY_MS
    return (index >= first - 1) & (index <= stop - 1)


def _stored_pairs(fx_: Fx, record_id: str, first_day: int, *, twins: bool) -> set[tuple[int, str]]:
    table = pq.read_table(fx_.run_dir / as1_artifacts.WEIGHTS_FILE, filters=[("cell", "=", record_id)]).to_pandas()
    if not twins:
        table = table[table["book"] == as1_artifacts.BOOK_CELL]
    held = table[(table["weight"] != 0.0) & (table["day"] >= first_day)]
    return {(int(d), str(s)) for d, s in zip(held["day"], held["symbol"], strict=True)}


def test_15_held_coin_days_inside_a_gap_of_the_funding_data_are_counted_by_kind(gap_fx: Fx) -> None:
    result = gap_fx.scored[AVOL_ID]
    first_day = int(result.days[0])  # type: ignore[index]
    union = _stored_pairs(gap_fx, AVOL_ID, first_day, twins=True)
    own = _stored_pairs(gap_fx, AVOL_ID, first_day, twins=False)
    assert own < union  # the twin books hold coin-days that the line's own book does not

    def inside(pairs: set[tuple[int, str]]) -> int:
        return sum(1 for day, _ in pairs if _inside_gap(gap_fx, np.array([day]))[0])

    expected = inside(union)

    built = series_of(gap_fx)(AVOL_ID, "1d")

    assert expected > inside(own) > 0 and built.held_coin_days == len(union)
    # Kind c is zero here: the world's bars end at the end of exploration, so the instant C is no part of a gap and the
    # last settlement of each coin lies a whole interval before it. Kind b is zero: each coin's funding starts at its
    # first bar.
    assert dict(built.uncovered_by_kind) == {"a": expected, "b": 0, "c": 0}
    assert built.uncovered_coin_days == expected
    assert built.uncovered_share == expected / len(union) > 0.01 and not built.has_series


def test_15_a_a_delay_1_arm_is_judged_over_its_own_book_only(gap_fx: Fx) -> None:
    result = gap_fx.scored[AVOL_ARM]
    first_day = int(result.days[0])  # type: ignore[index]
    pairs = _stored_pairs(gap_fx, AVOL_ARM, first_day, twins=True)  # a delay-1 line stores its own book only
    expected = sum(1 for day, _ in pairs if _inside_gap(gap_fx, np.array([day]))[0])

    built = series_of(gap_fx)(AVOL_ARM, "1d")

    assert expected > 0 and built.held_coin_days == len(pairs) == int(result.held_per_day.sum())  # type: ignore[union-attr]
    assert dict(built.uncovered_by_kind) == {"a": expected, "b": 0, "c": 0}
    assert built.uncovered_coin_days == expected


# 16. A corrupted weight with consistent funding


@pytest.mark.parametrize(
    ("record_id", "twin", "column"),
    [(AVOL_ID, False, "gross"), (AVOL_ARM, False, "gross"), (AVOL_ID, True, "testedGross")],
)
def test_16_a_corrupted_weight_with_regenerated_funding_is_refused_naming_the_line(
    fx: Fx, tmp_path: Path, record_id: str, twin: bool, column: str
) -> None:
    run_dir = _copy_run(fx, tmp_path / "weight")
    book_name = _twin_of(fx, record_id) if twin else as1_artifacts.BOOK_CELL
    _corrupt_weight(fx, run_dir, record_id, book_name)

    message = _message_of(lambda: series_of(fx, run_dir)(record_id, "1d"))

    assert (
        message == f"reconstruction: {record_id}: the {column} rebuilt from the stored books differs from daily.parquet"
    )
    assert "\n" not in message and str(BUMP) not in message


# 17. Funding that is not the pull's


def test_17_funding_that_no_settlement_of_the_pull_gives_is_refused(fx: Fx, tmp_path: Path) -> None:
    run_dir = _copy_run(fx, tmp_path / "funding")
    _bump_funding_row(run_dir, AVOL_ID)

    message = _message_of(lambda: series_of(fx, run_dir)(AVOL_ID, "1d"))

    assert message.startswith(f"reconstruction: {AVOL_ID} {as1_artifacts.BOOK_CELL}: ")
    assert "settlements of the pull" in message
    assert "\n" not in message and str(BUMP) not in message

    cut = {s: f.iloc[: len(f) // 2].reset_index(drop=True) for s, f in fx.market.funding.items()}
    market = dataclasses.replace(fx.market, funding=cut)
    reloaded = _message_of(lambda: series_of(fx, market=market)(AVOL_ID, "1d"))
    assert "settlements of the pull" in reloaded and AVOL_ID in reloaded and "\n" not in reloaded


# 18. The cross-checks and the third layer of the seal


def test_18_a_file_that_disagrees_with_the_run_log_is_refused(fx: Fx, tmp_path: Path) -> None:
    rows = {k: v for k, v in fx.rows.items() if k != AVOL_ID}
    message = _message_of(lambda: series_of(fx, rows=rows))
    assert message == (
        "reconstruction: daily.parquet holds rows for 1 line(s) that the run log gives no figure, "
        "and none for 0 line(s) that it does"
    )
    assert AVOL_ID not in message

    run_dir = _copy_run(fx, tmp_path / "missing")
    schema, tables = _read_groups(run_dir / as1_artifacts.DAILY_FILE)
    kept = [t for t in tables if str(t.column("cell")[0].as_py()) != ATS_ARM]
    assert len(kept) == len(tables) - 1
    _write_groups(run_dir / as1_artifacts.DAILY_FILE, schema, kept)
    message = _message_of(lambda: series_of(fx, run_dir))
    assert message == (
        "reconstruction: daily.parquet holds rows for 0 line(s) that the run log gives no figure, "
        "and none for 1 line(s) that it does"
    )
    assert ATS_ARM not in message

    for name in (as1_artifacts.DAILY_FILE, as1_artifacts.WEIGHTS_FILE, as1_artifacts.FUNDING_FILE):
        twice = _copy_run(fx, tmp_path / f"twice-{name}")
        schema, tables = _read_groups(twice / name)
        _write_groups(twice / name, schema, [*tables, tables[0]])
        message = _message_of(lambda twice=twice: series_of(fx, twice))
        assert message.startswith(f"reconstruction: {name}: more than one row group for ") and "\n" not in message


def test_18_a_a_file_whose_columns_differ_from_the_expected_schema_is_refused(
    fx: Fx, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in (as1_artifacts.DAILY_FILE, as1_artifacts.WEIGHTS_FILE, as1_artifacts.FUNDING_FILE):
        run_dir = _copy_run(fx, tmp_path / f"schema-{name}")
        schema, tables = _read_groups(run_dir / name)
        last = len(schema.names) - 1
        _write_groups(run_dir / name, schema.remove(last), [table.remove_column(last) for table in tables])
        message = _message_of(lambda run_dir=run_dir: series_of(fx, run_dir))
        assert message == f"reconstruction: {name}: the columns or their types differ from the expected schema"

    def two_lines(file: pq.ParquetFile, schema: pa.Schema, name: str) -> None:
        raise as1_artifacts.ArtifactError("first line\nsecond line")

    monkeypatch.setattr(as1_artifacts, "_check_schema", two_lines)  # only a message's first line reaches the scan
    assert _message_of(lambda: series_of(fx)) == "reconstruction: first line"


def test_18_b_a_sealed_day_in_the_daily_file_is_refused_without_a_value(fx: Fx, tmp_path: Path) -> None:
    run_dir = _copy_run(fx, tmp_path / "sealed-day")
    path = run_dir / as1_artifacts.DAILY_FILE
    group = _group_index(path, ("cell",), (AVOL_ID,))

    def edit(g: int, table: pa.Table) -> pa.Table:
        if g != group:
            return table
        values = table.column("day").to_numpy().copy()
        values[-1] = EXPLORE_END_MS
        return _set_column(table, "day", values)

    _rewrite(path, edit)

    message = _message_of(lambda: series_of(fx, run_dir)(AVOL_ID, "1d"))

    assert message == f"reconstruction: {AVOL_ID} has other days than the panel in daily.parquet"
    assert str(EXPLORE_END_MS) not in message


# 19. Ids the reader does not serve


def _daily_keys(fx_: Fx) -> list[tuple[str]]:
    _, tables = _read_groups(fx_.run_dir / as1_artifacts.DAILY_FILE)
    return [(str(t.column("cell")[0].as_py()),) for t in tables]


def test_19_a_control_an_unknown_id_and_another_timeframe_are_refused(fx: Fx) -> None:
    assert EQW in fx.rows and EQW in {str(g[0]) for g in _daily_keys(fx)}
    assert _message_of(lambda: series_of(fx)(EQW, "1d")) == f"reconstruction: the scan reads no series of {EQW}"
    assert _message_of(lambda: series_of(fx)("as1-unknown", "1d")) == (
        "reconstruction: daily.parquet holds no row of as1-unknown"
    )
    assert "has no series on the timeframe 4h" in _message_of(lambda: series_of(fx)(AVOL_ID, "4h"))


# 20. The inherited methods


def test_20_the_book_series_inherits_x1s_methods_and_overrides_only_init_and_build() -> None:
    book_series, base = scan_as1.AS1BookSeries, scan_x1.BookSeries
    assert issubclass(book_series, base)
    for name in (
        "__call__",
        "_daily_of",
        "_start_of",
        "_held",
        "_funding_of",
        "_gaps_of",
        "_flags_of",
        "_series",
        "_flat",
    ):
        assert book_series.__dict__.get(name) is None, name
        assert getattr(book_series, name) is getattr(base, name)
    own = {name for name in book_series.__dict__ if not (name.startswith("__") and name.endswith("__"))}
    assert own == {"_build"} and "__init__" in book_series.__dict__
    # The private helpers of the engine are imported from `as1_artifacts` and never copied into the reader.
    tree = ast.parse(Path(scan_as1.__file__).read_text(encoding="utf-8"))
    defined = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
    assert not defined & {"_Grid", "_rebuild_line", "_unique_groups", "_group_columns", "_check_schema"}


# 21. series_reader


def test_21_series_reader_refuses_the_market_of_another_study(fx: Fx) -> None:
    fields = {
        "bars": fx.market.bars,
        "costs": fx.market.costs,
        "funding": fx.market.funding,
        "hour_span": fx.market.hour_span,
        "prepared": fx.market.prepared,
    }
    book_market = scan_x1.BookMarket(**fields)
    c1m_market = scan_c1m.C1mScanMarket(**fields, day_span=fx.market.hour_span)
    xs2_market = scan_xs2.XS2ScanMarket(**fields)
    plain = scan.Market(bars={}, costs={}, funding={}, hour_span={})

    assert isinstance(series_of(fx), scan_as1.AS1BookSeries)
    for other in (book_market, c1m_market, xs2_market, plain):
        message = _message_of(lambda other=other: scan_as1.series_reader(fx.run_dir, other, fx.rows))
        assert message == "reconstruction: the market of an AS1 run is not an AS1ScanMarket"


# 22. The scan end to end


def _scan_record(root_: Path) -> dict[str, Any]:
    paths = scan.run_scan(root_, STUDY, 4_500, now=lambda: SCAN_NOW)
    return json.loads(paths[0].read_text(encoding="utf-8"))


def test_22_every_cell_with_a_figure_is_judged_and_item_5_reads_its_p_sign(fx: Fx, root: Path) -> None:
    record = _scan_record(root)

    cells = {cell["recordId"]: cell for cell in record["cells"]}
    assert set(cells) == {AVOL_ID, ATS_ID, VRET_ID} and record["counts"]["cells"] == 3
    for cell in cells.values():
        assert "no perp segment" not in (cell["reason"] or "")
        assert any(f["net"] is not None for f in fx.rows[cell["recordId"]]["figures"])
        assert cell["status"] == "eligible", (cell["recordId"], cell["reason"])
        assert set(cell["items"]) == {"1", "2", "3", "4", "5", "6", "7"}
        assert cell["items"]["5"]["outcome"] in ("pass", "fail")  # a book study never reads n/a here
        p_sign = fx.rows[cell["recordId"]]["figures"][0]["extra"]["pSign"]
        assert cell["items"]["5"]["figure"]["pSign"] == pytest.approx(p_sign)
        assert cell["items"]["5"]["outcome"] == ("pass" if p_sign <= scan.SIGN_P_MAX else "fail")
    assert record["loggedStudy"] == LOGGED and record["fitted"] is False
    assert record["trials"]["plannedInRegistry"][STUDY] == 8  # UNVERIFIED: the cut entry's 8
    assert [a["path"] for a in record["artifactHashes"]["firstRun"]] == list(as1_artifacts.ARTIFACT_FILES)
    assert len(record["fundingRowChecks"]) == len(fx.market.funding)
    selection = record["selection"]
    assert selection["kind"] == "module" and selection["place"] == 2 and selection["neighbours"] == list(NEIGHBOURS)
    assert selection["level"] == 0.05 and selection["floor"] == 200 and selection["cap"] == 10
    assert selection["count"] == 6_241  # UNVERIFIED: 8 of the cut entry plus the 6,233 of its neighbours


def test_22_a_item_5_fails_without_the_p_sign_of_the_cell(fx: Fx, root: Path) -> None:
    rows = [json.loads(line) for line in (root / runlog.RUNS_FILE).read_text(encoding="utf-8").splitlines()]
    for row in rows:
        if row["recordId"] == AVOL_ID:
            del row["figures"][0]["extra"]["pSign"]
    (root / runlog.RUNS_FILE).write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    run_dir = next((root / "runs" / LOGGED).iterdir())
    result = json.loads((run_dir / scan.RESULT_FILE).read_text(encoding="utf-8"))
    result["rows"] = rows
    (run_dir / scan.RESULT_FILE).write_text(json.dumps(result), encoding="utf-8")

    changed = _scan_record(root)

    cell = next(c for c in changed["cells"] if c["recordId"] == AVOL_ID)
    assert cell["items"]["5"]["outcome"] == "fail" and "pSign" in cell["items"]["5"]["note"]
    assert changed["nominee"] is None or changed["nominee"]["recordId"] != AVOL_ID


def test_22_b_the_uncut_entry_finds_the_run_short_of_cells(fx: Fx, root: Path) -> None:
    (pick,) = scan.complete_runs(root, LOGGED)

    with pytest.raises(scan.ScanError, match=r"has no row for 205 cell\(s\) of the registry"):  # UNVERIFIED: 208 - 3
        scan.evaluate_run(root, FULL_SPEC, pick, trials=5_759, program_count=4_500, listed_before=set(), closed=[])


# 23. The reader's source


def test_23_the_reader_imports_no_c1m_or_xs2_module_keys_nothing_by_the_carrier_and_draws_nothing() -> None:
    source = Path(scan_as1.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    modules = [
        *(node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)),
        *(
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
            for alias in node.names
        ),
    ]
    assert modules and not [name for name in modules if "c1m" in name or "xs2" in name]
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | {
        node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    }
    assert not names & {"carrier", "cell_id", "book"}
    assert not names & {"default_rng", "RandomState", "seed", "random"} and "random" not in modules
    # Every `# CHOICE:` block (the comment lines that follow it, read from the raw source) names an original.
    lines = source.splitlines()
    blocks = []
    for at, text in enumerate(lines):
        if not text.strip().startswith("# CHOICE:"):
            continue
        joined = text.strip()
        for follow in lines[at + 1 :]:
            if not follow.strip().startswith("#"):
                break
            joined += " " + follow.strip()
        blocks.append(joined)
    assert len(blocks) >= 4  # config_of, AS1ScanMarket, verify_artifacts and AS1BookSeries
    assert all("XS2" in block or "X1" in block for block in blocks), blocks
    assert source.startswith('"""How the scan reads study AS1 (build brief 62g). SANDBOX, exploration, no claim.\n')
    for line in lines:
        if re.search(r"EXPLORE_END|explore_end|exploreEnd", line):
            assert not re.search(r"environ|getenv|argv|argparse|add_argument|config\[|\.get\(", line), line
    assert not re.search(r"^EXPLORE_END", source, re.MULTILINE)
    assert source.isascii() and "\u2014" not in source and "\u2013" not in source
    assert ";" not in source
    ints = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and type(n.value) is int]
    assert not [value for value in ints if decl.TEST_SEED_FLOOR <= value < 50_000]
    assert "scan_x1.config_of" in inspect.getsource(scan_as1.config_of)


# 24. The hunks of scan.py and the three builders


def _body_names(function: ast.FunctionDef) -> set[str]:
    """The `Name` nodes of the statements of a function body (not its arguments, annotations or docstring)."""
    return {node.id for statement in function.body for node in ast.walk(statement) if isinstance(node, ast.Name)}


def test_24_the_hunks_of_scan_py_and_the_three_builders() -> None:
    tree = ast.parse(Path(scan.__file__).read_text(encoding="utf-8"))
    functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    assert {"_as1_load", "_as1_config", "_as1_cells"} <= set(functions)
    assert scan.AS1_READER == "sandbox.scan_as1"
    # The rule of the C1m test, repeated so that this file fails first: the readers of `.family` and `.parameter`.
    readers = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and any(isinstance(sub, ast.Attribute) and sub.attr in ("family", "parameter") for sub in ast.walk(node))
    }
    assert readers == {"_m1_cells", "_cell_json"}
    cells = functions["_as1_cells"]
    allowed_names = {"CellSpec", "as1_declaration", "replace", "cells", "cell", "f", "tuple"}
    allowed_attributes = {"expand_cells", "line_id", "signal", "direction", "L", "BASELINE_FLAT_ID", "append"}
    assert {n.id for n in ast.walk(cells) if isinstance(n, ast.Name)} <= allowed_names
    assert {n.attr for n in ast.walk(cells) if isinstance(n, ast.Attribute)} <= allowed_attributes
    assert _body_names(functions["_as1_load"]) == {"importlib", "AS1_READER", "config", "row"}
    assert _body_names(functions["_as1_config"]) == {"importlib", "AS1_READER", "run_dir"}
    entries = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "StudySpec"
        and any(
            keyword.arg == "name" and isinstance(keyword.value, ast.Constant) and keyword.value.value == STUDY
            for keyword in node.keywords
        )
    ]
    assert len(entries) == 1
    assert [keyword.arg for keyword in entries[0].keywords] == [
        "name",
        "logged_name",
        "planned_cells",
        "fitted",
        "fitted_keys",
        "eras",
        "timeframes",
        "cells",
        "config_of",
        "load",
        "book",
        "extra_charged_ids",
        "reader",
        "selection",
        "neighbours",
        "place",
        "centered",
    ]
    imported = {alias.name for node in tree.body if isinstance(node, ast.ImportFrom) for alias in node.names}
    assert "as1_declaration" in imported
    assert STUDY not in scan.PLANNED_BRIEFS


# 25. No error shows a value


def test_25_no_error_of_the_reader_shows_a_value(fx: Fx, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    messages: dict[str, str] = {}

    flat = _copy_run(fx, tmp_path / "flat")
    _break_flat(flat)
    messages["flat"] = _message_of(lambda: series_of(fx, flat)(FLAT, "1d"))

    weight = _copy_run(fx, tmp_path / "weight")
    _corrupt_weight(fx, weight, AVOL_ID, as1_artifacts.BOOK_CELL)
    messages["weight"] = _message_of(lambda: series_of(fx, weight)(AVOL_ID, "1d"))

    funding = _copy_run(fx, tmp_path / "funding")
    _bump_funding_row(funding, AVOL_ID)
    messages["funding"] = _message_of(lambda: series_of(fx, funding)(AVOL_ID, "1d"))

    messages["cross"] = _message_of(lambda: series_of(fx, rows={k: v for k, v in fx.rows.items() if k != AVOL_ID}))

    real = m.load_activity(fx.world.paths)
    late_panel = dataclasses.replace(real.universe.panel, days=real.universe.panel.days + 700 * DAY_MS)
    late = feat.ActivityMarket(universe=dataclasses.replace(real.universe, panel=late_panel), trades=real.trades)
    monkeypatch.setattr(m, "load_activity", lambda paths: late)
    messages["guard"] = _message_of(lambda: scan_as1.load(scan_as1.config_of(fx.run_dir), fx.record.rows[0]))

    assert set(messages) == {"flat", "weight", "funding", "cross", "guard"}
    for name, message in messages.items():
        assert "\n" not in message, name
        assert not re.search(r"\d+\.\d+", message), (name, message)  # no number with a decimal point
        for value in (BUMP, 0.001, 0.02):
            assert str(value) not in message, (name, value)


# 26. The modules import in any order


@pytest.mark.parametrize(
    "first",
    [
        "sandbox.scan",
        "sandbox.as1_declaration",
        "sandbox.checks.as1_activity_coverage",
        "sandbox.scan_as1",
        "sandbox.studies.as1_activity_states",
        "sandbox.as1_artifacts",
        "sandbox.as1_features",
        "sandbox.as1_cells",
        "sandbox.scan_x1",
        "sandbox.scan_xs2",
    ],
)
def test_26_each_module_imports_first_in_a_fresh_interpreter(first: str) -> None:
    # `sandbox.scan` imports `as1_declaration` for the cells of its registry, Stage 0's module may import
    # `sandbox.scan`, and the declaration imports Stage 0's module on use (never at its top), so whichever of them is
    # imported first meets no half-initialised module.
    code = (
        f"import importlib; importlib.import_module({first!r}); "
        "import sandbox.scan as scan; import sandbox.as1_declaration as decl; "
        "assert len(scan.STUDIES['as1_activity_states'].cells) == 208; "
        "assert len(decl._stage0().MONTHS) == 60"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(scan.__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr.strip().splitlines()[-1:]


def test_26_a_the_declaration_imports_neither_the_checks_nor_the_scan_at_its_top() -> None:
    tree = ast.parse(Path(decl.__file__).read_text(encoding="utf-8"))
    top = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
    names = [
        *(node.module or "" for node in top if isinstance(node, ast.ImportFrom)),
        *(alias.name for node in top for alias in node.names),
    ]
    assert names and not [n for n in names if "checks" in n or "as1_activity_coverage" in n or "scan" in n]
    assert decl._stage0().__name__ == "sandbox.checks.as1_activity_coverage"


# 27. Seeds


def test_27_the_test_file_names_no_seed_and_the_block_of_this_part_stays_free() -> None:
    first = decl.TEST_SEED_FLOOR
    block = range(first + 160, first + 190)  # 30 values, taken by this part and left unused
    for seed in st.SEEDS:
        assert seed >= decl.TEST_SEED_FLOOR
        assert not decl.seed_is_reserved(seed) and seed not in decl.OWN_SEEDS
    for seed in block:
        assert not decl.seed_is_reserved(seed) and seed not in decl.OWN_SEEDS and seed not in st.SEEDS
    for path in (Path(__file__), Path(scan_as1.__file__), Path(scan.__file__)):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        ints = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and type(n.value) is int]
        assert not [value for value in ints if value in block], path.name
        if path == Path(__file__):
            assert not [value for value in ints if first <= value < 50_000], path.name
