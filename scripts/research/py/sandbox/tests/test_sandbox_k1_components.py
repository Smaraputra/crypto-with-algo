"""Tests for sandbox.k1_components: the K1 families, the run binding, the daily columns and the family weights.

SANDBOX, exploration, no claim. Hand-made files under pytest's `tmp_path` only: no study is run, no panel is built and
no real data is read. Every random generator of this file is built from the test seed with a small integer of its own
(see `_rng`). The numbers of the tests follow build brief 33d, section 7.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import inspect
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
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
    k1_rules,
    k1_seeds,
    runlog,
    scan,
    scan_x1,
    x1_declaration,
    xs2_declaration,
)
from sandbox.bars import DAY_MS
from sandbox.k1_components import CellDaily, ComponentError, ComponentStore, Family, FamilyWeights
from sandbox.studies import c1m_carry_positioning as c1m
from sandbox.studies import x1_cross_section as x1
from sandbox.studies import xs2_flow_activity as xs2

MODULES = ("x1", "c1m", "xs2")
STUDIES: dict[str, Any] = {"x1": x1, "c1m": c1m, "xs2": xs2}
REGISTRY = {"x1": "x1_cross_section", "c1m": "c1m_carry_positioning", "xs2": "xs2_flow_activity"}
DAILY_SCHEMAS = {"x1": x1.DAILY_SCHEMA, "c1m": c1m.BOOK_DAILY_SCHEMA, "xs2": xs2.BOOK_DAILY_SCHEMA}
WEIGHTS_SCHEMAS = {"x1": x1.WEIGHTS_SCHEMA, "c1m": c1m.BOOK_WEIGHTS_SCHEMA, "xs2": xs2.BOOK_WEIGHTS_SCHEMA}
MARK = {b"mark": runlog.MARK.encode("utf-8")}
DAY0 = 18_262 * DAY_MS  # 2020-01-01 00:00 UTC
PLANTED = 0.123456789
PLANTED_TEXT = "123456789"
FLOAT_COLUMNS = ("gross", "cost", "funding", "netExFunding", "net", "testedGross", "testedNet")
ATTRIBUTE = {
    "gross": "gross",
    "cost": "cost",
    "funding": "funding",
    "netExFunding": "net_ex_funding",
    "net": "net",
    "testedGross": "tested_gross",
    "testedNet": "tested_net",
}
HOUR_MS = 3_600_000
T_W = 6  # the grid of the weights tests
SYMBOLS = ("AAA", "BBB", "CCC", "DDD")
FAMILY3 = Family(
    module="x1",
    signal="ret",
    direction="mom",
    cells=("c0", "c1", "c2"),
    arms=("a0", "a1", "a2"),
    books=(("cell", "twin-3"), ("cell",), ("cell", "twin-3", "twin-5")),
)


def _rng(i: int) -> np.random.Generator:
    return np.random.default_rng([20261201, i])


def _grid(n: int) -> np.ndarray:
    return DAY0 + np.arange(n, dtype=np.int64) * DAY_MS


def _series(rng: np.random.Generator, n: int, *, planted: bool = False) -> dict[str, Any]:
    """Stored daily columns whose book identities hold exactly: net_ex_funding = gross - cost, net = that - funding."""
    gross = rng.standard_normal(n) * 0.01
    cost = np.abs(rng.standard_normal(n)) * 0.001 + 0.0005
    funding = rng.standard_normal(n) * 0.0005
    tested_gross = rng.standard_normal(n) * 0.01
    tested_net = rng.standard_normal(n) * 0.01
    if planted:
        gross = np.full(n, PLANTED)
        tested_gross = np.full(n, PLANTED)
    return {
        "gross": gross,
        "cost": cost,
        "funding": funding,
        "netExFunding": gross - cost,
        "net": gross - cost - funding,
        "testedGross": tested_gross,
        "testedNet": tested_net,
        "held": rng.integers(0, 6, size=n).astype(np.int32),
    }


def _table(schema: pa.Schema, columns: dict[str, Any]) -> pa.Table:
    return pa.table({field.name: pa.array(columns[field.name], field.type) for field in schema}, schema=schema)


def _write(path: Path, schema: pa.Schema, tables: list[pa.Table]) -> None:
    """One `write_table` call per row group, zstd, the `mark` entry in the schema metadata as the writers write it."""
    with pq.ParquetWriter(path, schema.with_metadata(MARK), compression="zstd") as writer:
        for table in tables:
            writer.write_table(table)


def _daily_table(schema: pa.Schema, line: str, columns: dict[str, Any]) -> pa.Table:
    return _table(schema, {"cell": [line] * len(columns["day"]), **columns})


def _w(grid: np.ndarray, index: int, symbol: str | None, weight: float | None, traded: float = 0.0) -> tuple:
    """A weight row (day, symbol, weight, traded, cost) on the day with the given index of the grid."""
    return (int(grid[index]), symbol, weight, traded, 0.0)


def _weights_columns(line: str, book_name: str, rows: list[tuple]) -> dict[str, Any]:
    n = len(rows)
    return {
        "book": [book_name] * n,
        "cell": [line] * n,
        "day": [row[0] for row in rows],
        "symbol": [row[1] for row in rows],
        "weight": [row[2] for row in rows],
        "traded": [row[3] for row in rows],
        "cost": [row[4] for row in rows],
    }


def _make_run(
    tmp_path: Path,
    tag: str,
    module: str = "x1",
    daily: list[tuple[str, dict[str, Any]]] | tuple = (),
    weights: list[tuple[str, str, list[tuple]]] | tuple = (),
) -> Path:
    """A component run folder with `daily.parquet` and `weights.parquet`, one row group per entry."""
    run_dir = tmp_path / tag
    run_dir.mkdir()
    study = STUDIES[module]
    daily_schema, weights_schema = DAILY_SCHEMAS[module], WEIGHTS_SCHEMAS[module]
    _write(
        run_dir / study.DAILY_FILE,
        daily_schema,
        [_daily_table(daily_schema, line, columns) for line, columns in daily],
    )
    _write(
        run_dir / study.WEIGHTS_FILE,
        weights_schema,
        [_table(weights_schema, _weights_columns(line, name, rows)) for line, name, rows in weights],
    )
    return run_dir


def _message(function: Callable[..., object], *args: object, **kwargs: object) -> str:
    """The text of the `ComponentError` that the call must raise."""
    with pytest.raises(ComponentError) as info:
        function(*args, **kwargs)
    return str(info.value)


def _declared(module: str) -> tuple[Any, Callable[[Any], str]]:
    if module == "x1":
        return x1_declaration.expand_cells(), book.cell_id
    if module == "c1m":
        return c1m_declaration.expand_book_cells(), c1m_declaration.cell_id
    return xs2_declaration.expand_cells(), xs2_declaration.line_id


def _daily_store(
    tmp_path: Path, tag: str, days: Any, series: dict[str, Any], module: str = "x1", line: str = "L1"
) -> ComponentStore:
    run_dir = _make_run(tmp_path, tag, module, daily=[(line, {"day": days, **series})])
    return ComponentStore(module, run_dir)


# 1 to 6: the families


def test_01_x1_has_six_families_of_280_in_the_declared_order() -> None:
    result = k1_components.families("x1")
    assert [(f.signal, f.direction) for f in result] == [
        (signal, direction) for signal in ("ret", "res", "high") for direction in ("mom", "rev")
    ]
    assert all(f.module == "x1" and f.n == 280 for f in result)
    declared = x1_declaration.expand_cells()
    declared_ids = [book.cell_id(cell) for cell in declared]
    all_ids = [cell_id for f in result for cell_id in f.cells]
    assert len(all_ids) == 1_680 and len(set(all_ids)) == 1_680
    assert sorted(all_ids) == sorted(declared_ids)
    for f in result:
        expected = [book.cell_id(c) for c in declared if c.signal == f.signal and c.direction == f.direction]
        assert list(f.cells) == expected


def test_02_c1m_has_sixteen_families_of_36_and_no_single_coin_id() -> None:
    result = k1_components.families("c1m")
    assert [(f.signal, f.direction) for f in result] == [
        (signal, direction) for signal in c1m_declaration.BOOK_SIGNALS for direction in ("mom", "rev")
    ]
    assert len(result) == 16 and all(f.n == 36 and f.module == "c1m" for f in result)
    declared_ids = {c1m_declaration.cell_id(cell) for cell in c1m_declaration.expand_book_cells()}
    all_ids = [cell_id for f in result for cell_id in f.cells]
    assert len(all_ids) == len(set(all_ids)) == 576
    assert set(all_ids) == declared_ids
    assert not any(cell_id.startswith("c1m1-") for cell_id in all_ids)
    assert not any(arm.startswith("c1m1-") for f in result for arm in f.arms)


def test_03_xs2_families_follow_the_kept_signals_in_declared_order() -> None:
    result = k1_components.families("xs2")
    assert [(f.signal, f.direction) for f in result] == [
        ("tbi", "mom"),
        ("tbi", "rev"),
        ("clv", "mom"),
        ("clv", "rev"),
    ]
    assert all(f.n == 40 for f in result)
    declared_ids = {xs2_declaration.line_id(cell) for cell in xs2_declaration.expand_cells()}
    assert len(declared_ids) == 160
    assert {cell_id for f in result for cell_id in f.cells} == declared_ids
    only = k1_components.families("xs2", xs2_signals=("clv",))
    assert [(f.signal, f.direction) for f in only] == [("clv", "mom"), ("clv", "rev")]
    assert only == result[2:]
    both = k1_components.families("xs2", xs2_signals=("clv", "tbi"))
    assert [(f.signal, f.direction) for f in both] == [(f.signal, f.direction) for f in result]
    assert both == result


@pytest.mark.parametrize("module", MODULES)
def test_04_arms_are_the_delay_one_ids_and_books_are_the_studys(module: str) -> None:
    cells, ident = _declared(module)
    by_id = {ident(cell): cell for cell in cells}
    for f in k1_components.families(module):
        assert len(f.cells) == len(f.arms) == len(f.books)
        for cell_id, arm_id, books in zip(f.cells, f.arms, f.books, strict=True):
            assert cell_id.endswith("d0")
            assert arm_id == cell_id[:-2] + "d1"
            assert books == tuple(STUDIES[module].expected_books(by_id[cell_id]))
            assert books[0] == "cell"


def test_05_family_line_ids_are_k1_seeds_line_ids_and_parse_back() -> None:
    for module in MODULES:
        for f in k1_components.families(module):
            for delay in (0, 1):
                text = f.line_id(delay)
                assert text == k1_seeds.line_id(f.module, f.signal, f.direction, delay)
                assert k1_seeds.parse_line_id(text) == (f.module, f.signal, f.direction, delay)


def test_06_families_refuses_what_it_cannot_trust(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ComponentError):
        k1_components.families("t1")
    with pytest.raises(ComponentError):
        k1_components.families("x1", xs2_signals=("clv",))
    with pytest.raises(ComponentError):
        k1_components.families("c1m", xs2_signals=("clv",))
    with pytest.raises(ComponentError):
        k1_components.families("xs2", xs2_signals=("avol",))
    with pytest.raises(ComponentError):
        k1_components.families("xs2", xs2_signals=())
    with pytest.raises(ComponentError):
        k1_components.families("xs2", xs2_signals="clv")
    with monkeypatch.context() as patch:
        patch.setitem(k1_components.EXPECTED_N, "x1", 279)
        with pytest.raises(ComponentError):
            k1_components.families("x1")
    real = x1_declaration.expand_cells()
    twice = (real[0], real[0], *real[2:])
    assert len(twice) == len(real)
    with monkeypatch.context() as patch:
        patch.setattr(x1_declaration, "expand_cells", lambda: twice)
        with pytest.raises(ComponentError):
            k1_components.families("x1")
    with monkeypatch.context() as patch:
        patch.setattr(k1_seeds, "DIRECTIONS", ("mom",))  # the cells of `rev` fall in no family
        with pytest.raises(ComponentError, match="no family"):
            k1_components.families("x1")
    assert len(k1_components.families("x1")) == 6  # every patch is gone

    ok = {
        "module": "x1",
        "signal": "ret",
        "direction": "mom",
        "cells": ("a", "b"),
        "arms": ("c", "d"),
        "books": (("cell",), ("cell", "twin-1")),
    }
    assert Family(**ok).n == 2  # type: ignore[arg-type]
    with pytest.raises(ComponentError):
        Family(**{**ok, "arms": ("c",)})  # type: ignore[arg-type]
    with pytest.raises(ComponentError):
        Family(**{**ok, "books": (("cell",),)})  # type: ignore[arg-type]
    with pytest.raises(ComponentError):
        Family(**{**ok, "cells": (), "arms": (), "books": ()})  # type: ignore[arg-type]
    with pytest.raises(ComponentError):
        Family(**{**ok, "books": (("twin-1", "cell"), ("cell",))})  # type: ignore[arg-type]
    with pytest.raises(ComponentError):
        Family(**{**ok, "books": ((), ("cell",))})  # type: ignore[arg-type]
    with pytest.raises(ComponentError):
        Family(**{**ok, "module": "t1"})  # type: ignore[arg-type]
    with pytest.raises(ComponentError):
        Family(**{**ok, "signal": "re-t"}).line_id(0)  # type: ignore[arg-type]


# 7 to 15: the daily columns


@pytest.mark.parametrize("module", MODULES)
def test_07_a_written_group_comes_back_bit_for_bit(tmp_path: Path, module: str) -> None:
    grid = _grid(8)
    before = grid.copy()
    start, n = 2, 6
    series = _series(_rng(1), n)
    series["testedGross"][0] = -0.0
    store = _daily_store(tmp_path, "run", grid[start:], series, module)
    got = store.daily("L1", grid)
    assert isinstance(got, CellDaily)
    for stored in FLOAT_COLUMNS:
        have = getattr(got.component, ATTRIBUTE[stored])
        want = series[stored]
        assert have.dtype == np.float64 and have.flags.c_contiguous and have.flags.owndata
        assert np.array_equal(have, want)
        assert np.array_equal(np.signbit(have), np.signbit(want))
    assert np.signbit(got.component.tested_gross[0])  # type: ignore[index]
    assert got.held.dtype == np.int64 and got.held.flags.c_contiguous and got.held.flags.owndata
    assert np.array_equal(got.held, series["held"])
    assert type(got.component.start) is int and got.component.start == start
    assert type(got.first_day) is int and got.first_day == int(grid[start])
    assert np.array_equal(grid, before)
    again = store.daily("L1", grid)
    assert again is not None and again.component.gross is not got.component.gross  # a new copy on every call


def test_08_the_loaded_component_feeds_the_family_book(tmp_path: Path) -> None:
    grid = _grid(8)
    t_len = 8
    first, second = _series(_rng(2), t_len - 1), _series(_rng(3), t_len - 3)
    run_dir = _make_run(
        tmp_path,
        "run",
        daily=[("A", {"day": grid[1:], **first}), ("B", {"day": grid[3:], **second})],
    )
    store = ComponentStore("x1", run_dir)
    a, b = store.daily("A", grid), store.daily("B", grid)
    assert a is not None and b is not None
    k1_rules.check_component(a.component, t_len)
    k1_rules.check_component(b.component, t_len)
    line = k1_rules.family_line([a.component, None, b.component], t_len=t_len)
    assert line is not None and line.start == 1 and line.n == 3 and line.with_figure == 2
    for stored in FLOAT_COLUMNS:
        expected = np.zeros(t_len - 1)
        expected[0:] += first[stored]
        expected[2:] += second[stored]
        expected = expected / 3
        assert np.array_equal(getattr(line, ATTRIBUTE[stored]), expected), stored


def test_09_a_line_with_no_row_group_has_no_figure(tmp_path: Path) -> None:
    grid = _grid(8)
    run_dir = _make_run(
        tmp_path,
        "run",
        daily=[("L1", {"day": grid[2:], **_series(_rng(4), 6)})],
        weights=[("L3", "cell", [_w(grid, 3, "AAA", 0.5)])],
    )
    store = ComponentStore("x1", run_dir)
    assert store.has_figure("L1") is True
    assert store.has_figure("L2") is False
    assert store.daily("L2", grid) is None
    assert store.has_figure("L3") is False  # weights alone give no figure
    assert store.daily("L3", grid) is None
    assert store.daily("L1", grid) is not None


DAY_CASES: dict[str, tuple[Callable[[np.ndarray], list], str]] = {
    "first day off the grid": (lambda g: (g[2:] + HOUR_MS).tolist(), "other days than the grid"),
    "a hole of one day": (lambda g: np.delete(g[2:], 2).tolist(), "other days than the grid"),
    "ends one day early": (lambda g: g[2:-1].tolist(), "other days than the grid"),
    "a day after the grid": (lambda g: [*g[2:].tolist(), int(g[-1]) + DAY_MS], "other days than the grid"),
    "a null day": (lambda g: [int(g[2]), None, *g[4:].tolist()], "null"),
}


@pytest.mark.parametrize("name", list(DAY_CASES))
def test_10_stored_days_that_are_not_the_grid_are_refused(tmp_path: Path, name: str) -> None:
    grid = _grid(8)
    make, text = DAY_CASES[name]
    days = make(grid)
    store = _daily_store(tmp_path, "run", days, _series(_rng(5), len(days)))
    with pytest.raises(ComponentError, match=text) as info:
        store.daily("L1", grid)
    assert "L1" in str(info.value) and "daily.parquet" in str(info.value)


def _defective(series: dict[str, Any], column: str, defect: str) -> dict[str, Any]:
    values = np.asarray(series[column]).tolist()
    values[2] = {"nan": float("nan"), "inf": float("inf"), "null": None}[defect]
    return {**series, column: values}


@pytest.mark.parametrize("defect", ["nan", "inf", "null"])
@pytest.mark.parametrize("column", FLOAT_COLUMNS)
def test_11_a_float_column_with_a_defect_is_refused_by_name(tmp_path: Path, column: str, defect: str) -> None:
    grid = _grid(8)
    series = _defective(_series(_rng(6), 6), column, defect)
    store = _daily_store(tmp_path, "run", grid[2:], series)
    with pytest.raises(ComponentError, match="null" if defect == "null" else "not finite") as info:
        store.daily("L1", grid)
    message = str(info.value)
    assert column in message and "L1" in message and "daily.parquet" in message


def test_11_b_held_refuses_a_null_and_a_negative_count(tmp_path: Path) -> None:
    grid = _grid(8)
    series = _series(_rng(7), 6)
    nulled = {**series, "held": [1, 2, None, 3, 4, 5]}
    message = _message(_daily_store(tmp_path, "one", grid[2:], nulled).daily, "L1", grid)
    assert "held" in message and "null" in message
    negative = {**series, "held": np.array([1, 2, -1, 3, 4, 5], dtype=np.int32)}
    message = _message(_daily_store(tmp_path, "two", grid[2:], negative).daily, "L1", grid)
    assert "held" in message and "L1" in message and "daily.parquet" in message


def test_12_columns_that_break_a_book_identity_are_refused(tmp_path: Path) -> None:
    grid = _grid(8)
    series = _series(_rng(8), 6)
    broken_net = {**series, "net": series["net"] + 1e-6}
    message = _message(_daily_store(tmp_path, "one", grid[2:], broken_net).daily, "L1", grid)
    assert "identity" in message and "L1" in message and "daily.parquet" in message
    broken_ex = {**series, "netExFunding": series["netExFunding"] - 1e-6}
    message = _message(_daily_store(tmp_path, "two", grid[2:], broken_ex).daily, "L1", grid)
    assert "identity" in message and "L1" in message and "daily.parquet" in message
    nearly = {**series, "net": series["net"] + 1e-14}  # inside the tolerance of 1e-12
    assert _daily_store(tmp_path, "three", grid[2:], nearly).daily("L1", grid) is not None


BAD_GRIDS: dict[str, Callable[[], Any]] = {
    "a float array": lambda: _grid(8).astype(np.float64),
    "a 2-D array": lambda: _grid(8).reshape(1, 8),
    "an empty array": lambda: np.empty(0, dtype=np.int64),
    "a step of two days": lambda: DAY0 + np.arange(8, dtype=np.int64) * 2 * DAY_MS,
    "a last day at the end of exploration": lambda: EXPLORE_END_MS - 7 * DAY_MS + np.arange(8, dtype=np.int64) * DAY_MS,
    "a first day one hour after midnight": lambda: _grid(8) + HOUR_MS,
    "a list": lambda: _grid(8).tolist(),
}


@pytest.mark.parametrize("name", list(BAD_GRIDS))
def test_13_a_bad_day_grid_is_refused(tmp_path: Path, name: str) -> None:
    grid = _grid(8)
    store = _daily_store(tmp_path, "run", grid[2:], _series(_rng(9), 6))
    assert store.daily("L1", grid) is not None
    with pytest.raises(ComponentError):
        store.daily("L1", BAD_GRIDS[name]())
    with pytest.raises(ComponentError):
        store.daily("L2", BAD_GRIDS[name]())  # refused before the lookup, so a missing line does not hide it
    closing = EXPLORE_END_MS - 8 * DAY_MS + np.arange(8, dtype=np.int64) * DAY_MS
    assert store.daily("L2", closing) is None  # a last day that closes at the end of exploration is accepted


STORE_CASES = (
    "a daily file that lacks a column",
    "a weights file with a column of another type",
    "two row groups for one cell",
    "a missing weights file",
    "a row group with no row",
    "a daily file that is not a parquet file",
)


@pytest.mark.parametrize("case", STORE_CASES)
@pytest.mark.parametrize("module", MODULES)
def test_14_a_bad_file_is_refused_when_the_store_is_built(tmp_path: Path, module: str, case: str) -> None:
    grid = _grid(8)
    study = STUDIES[module]
    daily_schema, weights_schema = DAILY_SCHEMAS[module], WEIGHTS_SCHEMAS[module]
    columns = {"day": grid[2:], **_series(_rng(10), 6)}
    daily_tables = [_daily_table(daily_schema, "L1", columns)]
    weights_tables = [_table(weights_schema, _weights_columns("L1", "cell", [_w(grid, 2, "AAA", 0.5)]))]
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    daily_path, weights_path = run_dir / study.DAILY_FILE, run_dir / study.WEIGHTS_FILE
    if case == "a daily file that lacks a column":
        slim = daily_schema.remove(daily_schema.get_field_index("held"))
        _write(daily_path, slim, [_table(slim, {"cell": ["L1"] * 6, **columns})])
        _write(weights_path, weights_schema, weights_tables)
    elif case == "a weights file with a column of another type":
        other = weights_schema.set(weights_schema.get_field_index("weight"), pa.field("weight", pa.float32()))
        _write(daily_path, daily_schema, daily_tables)
        _write(weights_path, other, [_table(other, _weights_columns("L1", "cell", [_w(grid, 2, "AAA", 0.5)]))])
    elif case == "two row groups for one cell":
        _write(daily_path, daily_schema, [*daily_tables, *daily_tables])
        _write(weights_path, weights_schema, weights_tables)
    elif case == "a missing weights file":
        _write(daily_path, daily_schema, daily_tables)
    elif case == "a row group with no row":
        _write(daily_path, daily_schema, [*daily_tables, daily_schema.empty_table()])
        _write(weights_path, weights_schema, weights_tables)
    else:
        daily_path.write_bytes(b"this is not a parquet file")
        _write(weights_path, weights_schema, weights_tables)
    with pytest.raises(ComponentError) as info:
        ComponentStore(module, run_dir)
    assert module in str(info.value)
    # and the same files without the defect are accepted
    good = tmp_path / "good"
    good.mkdir()
    _write(good / study.DAILY_FILE, daily_schema, daily_tables)
    _write(good / study.WEIGHTS_FILE, weights_schema, weights_tables)
    assert ComponentStore(module, good).has_figure("L1")


ROW_CASES: dict[str, Callable[[np.ndarray], list[tuple]]] = {
    "a NaN weight": lambda g: [_w(g, 1, "AAA", PLANTED), _w(g, 2, "BBB", float("nan"))],
    "an infinite weight": lambda g: [_w(g, 1, "AAA", PLANTED), _w(g, 2, "BBB", float("inf"))],
    "a null weight": lambda g: [_w(g, 1, "AAA", PLANTED), _w(g, 2, "BBB", None)],
    "a null day": lambda g: [_w(g, 1, "AAA", PLANTED), (None, "BBB", PLANTED, 0.0, 0.0)],
    "a null symbol": lambda g: [_w(g, 1, "AAA", PLANTED), _w(g, 2, None, PLANTED)],
    "a day at the end of exploration": lambda g: [_w(g, 1, "AAA", PLANTED), (EXPLORE_END_MS, "BBB", PLANTED, 0.0, 0.0)],
    "the same coin-day twice": lambda g: [_w(g, 1, "AAA", PLANTED), _w(g, 1, "AAA", 0.25)],
}


def _rows_store(tmp_path: Path, tag: str, rows: list[tuple]) -> ComponentStore:
    return ComponentStore("x1", _make_run(tmp_path, tag, weights=[("L1", "cell", rows)]))


def test_15_no_message_shows_a_value_of_the_data(tmp_path: Path) -> None:
    grid = _grid(8)
    found: list[tuple[str, str, str]] = []  # (message, line id, file name)
    forbidden = {str(int(day)) for day in grid} | {str(EXPLORE_END_MS), str(int(grid[-1]) + DAY_MS), PLANTED_TEXT}
    count = 0

    def tag() -> str:
        nonlocal count
        count += 1
        return f"run{count}"

    for make, _ in DAY_CASES.values():
        days = make(grid)
        forbidden |= {str(day) for day in days if day is not None}
        store = _daily_store(tmp_path, tag(), days, _series(_rng(11), len(days), planted=True))
        found.append((_message(store.daily, "L1", grid), "L1", "daily.parquet"))
    for column, defect in (("gross", "nan"), ("cost", "inf"), ("testedNet", "null"), ("netExFunding", "nan")):
        series = _defective(_series(_rng(12), 6, planted=True), column, defect)
        store = _daily_store(tmp_path, tag(), grid[2:], series)
        found.append((_message(store.daily, "L1", grid), "L1", "daily.parquet"))
    planted = _series(_rng(13), 6, planted=True)
    store = _daily_store(tmp_path, tag(), grid[2:], {**planted, "net": planted["net"] + 1e-6})
    found.append((_message(store.daily, "L1", grid), "L1", "daily.parquet"))
    negative = {**planted, "held": np.array([1, 2, -1, 3, 4, 5], dtype=np.int32)}
    found.append((_message(_daily_store(tmp_path, tag(), grid[2:], negative).daily, "L1", grid), "L1", "daily.parquet"))
    for make_rows in ROW_CASES.values():
        rows = make_rows(grid)
        forbidden |= {str(row[0]) for row in rows if row[0] is not None}
        found.append((_message(_rows_store(tmp_path, tag(), rows).book_rows, "L1", "cell"), "L1", "weights.parquet"))
    for kind in ("unknown coin", "own off grid", "twin off grid", "after the grid"):
        store, bad_grid, dailies = _bad_weights_world(tmp_path, tag(), kind)
        message = _message(
            k1_components.family_weights,
            store,
            FAMILY3,
            dailies,
            bad_grid,
            SYMBOLS,
            delay=0,
            line_start=0,
        )
        found.append((message, "c0", "weights.parquet"))
    forbidden.add(str(int(_grid(T_W)[2]) + HOUR_MS))  # the off-grid day of `_bad_weights_world`
    store, grid_w = _world_25(tmp_path)
    zero = k1_components.family_dailies(store, FAMILY3, grid_w, delay=0)
    shifted = (dataclasses.replace(zero[0], first_day=int(grid_w[0])), *zero[1:])
    for dailies, line_start in ((shifted, 2), (zero, 3), (zero[:2], 2), ((zero[0], zero[1], None), 2)):
        message = _message(
            k1_components.family_weights, store, FAMILY3, dailies, grid_w, SYMBOLS, delay=0, line_start=line_start
        )
        found.append((message, "", ""))
    for message, line, file_name in found:
        assert line in message and file_name in message, message
        for text in forbidden:
            assert text not in message, (message, text)
        assert "ZZZ" not in message


# 16 and 17: the book rows


def test_16_book_rows_come_back_in_the_stored_order(tmp_path: Path) -> None:
    grid = _grid(8)
    rows = [
        _w(grid, 3, "ZZZ", 0.1),
        _w(grid, 1, "AAA", -0.5),
        (int(grid[1]), "MMM", 0.125, 0.3, 0.0007),
        _w(grid, 2, "AAA", 0.2),
    ]
    run_dir = _make_run(tmp_path, "run", weights=[("L1", "cell", rows), ("L1", "twin-3", rows[:1])])
    store = ComponentStore("x1", run_dir)
    got = store.book_rows("L1", "cell")
    assert got is not None
    assert got.day.dtype == np.int64 and got.weight.dtype == np.float64 and got.symbol.dtype == object
    assert got.day.tolist() == [int(grid[3]), int(grid[1]), int(grid[1]), int(grid[2])]
    assert got.symbol.tolist() == ["ZZZ", "AAA", "MMM", "AAA"]
    assert all(type(symbol) is str for symbol in got.symbol)
    assert got.weight.tobytes() == np.array([0.1, -0.5, 0.125, 0.2], dtype=np.float64).tobytes()
    assert {field.name for field in dataclasses.fields(got)} == {"day", "symbol", "weight"}
    twin = store.book_rows("L1", "twin-3")
    assert twin is not None and twin.symbol.tolist() == ["ZZZ"]
    assert store.book_rows("L1", "twin-5") is None
    assert store.book_rows("L2", "cell") is None


@pytest.mark.parametrize("name", list(ROW_CASES))
def test_17_book_rows_refuses_a_bad_group(tmp_path: Path, name: str) -> None:
    grid = _grid(8)
    store = _rows_store(tmp_path, "run", ROW_CASES[name](grid))
    message = _message(store.book_rows, "L1", "cell")
    assert "L1" in message and "weights.parquet" in message


def test_17_b_book_rows_refuses_a_group_without_statistics(tmp_path: Path) -> None:
    grid = _grid(8)
    run_dir = _make_run(tmp_path, "run")
    schema = WEIGHTS_SCHEMAS["x1"]
    table = _table(schema, _weights_columns("L1", "cell", [_w(grid, 1, "AAA", 0.5)]))
    # statistics for the key columns only: the store is built, and `day`, `symbol` and `weight` have none
    with pq.ParquetWriter(
        run_dir / x1.WEIGHTS_FILE, schema.with_metadata(MARK), compression="zstd", write_statistics=["book", "cell"]
    ) as writer:
        writer.write_table(table)
    store = ComponentStore("x1", run_dir)
    message = _message(store.book_rows, "L1", "cell")
    assert "statistics" in message and "L1" in message and "weights.parquet" in message


# 18 and 19: the cells of a family


def _five_cell_family() -> Family:
    return Family(
        module="x1",
        signal="ret",
        direction="mom",
        cells=tuple(f"c{i}" for i in range(5)),
        arms=tuple(f"a{i}" for i in range(5)),
        books=(("cell",),) * 5,
    )


def _groups(grid: np.ndarray, starts: dict[str, int], offset: int) -> list[tuple[str, dict[str, Any]]]:
    """Daily groups with one random series per line, each from its own start index to the end of the grid."""
    return [
        (line, {"day": grid[start:], **_series(_rng(offset + k), len(grid) - start)})
        for k, (line, start) in enumerate(starts.items())
    ]


def test_18_family_dailies_gives_one_entry_per_declared_cell(tmp_path: Path) -> None:
    grid = _grid(8)
    family = _five_cell_family()
    daily = _groups(grid, {"c0": 1, "c2": 2, "c3": 4, "a0": 2, "a1": 3, "a3": 5}, 20)
    run_dir = _make_run(tmp_path, "run", daily=daily)
    store = ComponentStore("x1", run_dir)
    zero = k1_components.family_dailies(store, family, grid, delay=0)
    assert len(zero) == 5 and [d is None for d in zero] == [False, True, False, False, True]
    arms = k1_components.family_dailies(store, family, grid, delay=1)
    assert len(arms) == 5 and [d is None for d in arms] == [False, False, True, False, True]
    columns = dict(daily)
    for entries, ids in ((zero, ("c0", "c2", "c3")), (arms, ("a0", "a1", "a3"))):
        got = [entry for entry in entries if entry is not None]
        assert len(got) == 3
        for entry, line in zip(got, ids, strict=True):
            assert np.array_equal(entry.component.net, columns[line]["net"])
            assert entry.first_day == columns[line]["day"][0]
    assert [e.component.start for e in zero if e is not None] == [1, 2, 4]
    assert [e.component.start for e in arms if e is not None] == [2, 3, 5]
    other = ComponentStore("c1m", run_dir)
    with pytest.raises(ComponentError):
        k1_components.family_dailies(other, family, grid, delay=0)
    for delay in (2, True, 0.0, np.int64(0), None):
        with pytest.raises(ComponentError):
            k1_components.family_dailies(store, family, grid, delay=delay)  # type: ignore[arg-type]


def test_19_row_groups_of_other_ids_change_nothing(tmp_path: Path) -> None:
    grid = _grid(8)
    family = _five_cell_family()
    base = _groups(grid, {"c0": 1, "c2": 2, "c3": 4, "a0": 2, "a1": 3, "a3": 5}, 30)
    nulls = [None] * 8
    flat = {**_series(_rng(36), 8), "testedGross": nulls, "testedNet": nulls}
    control = {**_series(_rng(37), 8), "testedGross": nulls, "testedNet": nulls}
    extras = [
        ("z9", {"day": grid, **_series(_rng(38), 8)}),
        ("x1-ew-H1-U30", {"day": grid, **control}),
        ("x1-baseline-flat", {"day": grid, **flat}),
    ]
    plain = ComponentStore("x1", _make_run(tmp_path, "plain", daily=base))
    mixed = ComponentStore("x1", _make_run(tmp_path, "mixed", daily=[*extras, *base]))
    assert mixed.has_figure("x1-baseline-flat") and not plain.has_figure("x1-baseline-flat")
    for delay in (0, 1):
        want = k1_components.family_dailies(plain, family, grid, delay=delay)
        have = k1_components.family_dailies(mixed, family, grid, delay=delay)
        assert len(want) == len(have) == 5
        for one, two in zip(want, have, strict=True):
            assert (one is None) == (two is None)
            if one is not None and two is not None:
                assert one.component.start == two.component.start and one.first_day == two.first_day
                for stored in FLOAT_COLUMNS:
                    assert np.array_equal(
                        getattr(one.component, ATTRIBUTE[stored]), getattr(two.component, ATTRIBUTE[stored])
                    )
                assert np.array_equal(one.held, two.held)
    with pytest.raises(ComponentError):  # a control with null tested columns is no component of K1
        mixed.daily("x1-baseline-flat", grid)


# 20 to 28: the weights of a family


def _world(
    tmp_path: Path, tag: str, starts: dict[str, int], rows: dict[tuple[str, str], list[tuple]]
) -> tuple[ComponentStore, np.ndarray]:
    grid = _grid(T_W)
    daily = _groups(grid, starts, 50)
    weights = [(line, name, group) for (line, name), group in rows.items()]
    return ComponentStore("x1", _make_run(tmp_path, tag, daily=daily, weights=weights)), grid


def _spec_rows(grid: np.ndarray, spec: list[tuple[str, str, int, str, float]]) -> dict[tuple[str, str], list[tuple]]:
    """Weight rows per (line, book) from entries (line, book, day index, coin, weight), in the given order."""
    out: dict[tuple[str, str], list[tuple]] = {}
    for line, name, index, symbol, weight in spec:
        out.setdefault((line, name), []).append(_w(grid, index, symbol, weight))
    return out


def _weights_of(
    store: ComponentStore,
    grid: np.ndarray,
    *,
    delay: int = 0,
    line_start: int = 0,
    family: Family = FAMILY3,
    symbols: tuple[str, ...] = SYMBOLS,
) -> FamilyWeights:
    dailies = k1_components.family_dailies(store, family, grid, delay=delay)
    return k1_components.family_weights(store, family, dailies, grid, symbols, delay=delay, line_start=line_start)


def _expected(
    own: list[tuple[int, str, float]], twin: list[tuple[int, str, float]], n: int, line_start: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """The arrays by plain loops: `own` and `twin` hold the rows that the test itself says are kept."""
    size = T_W - line_start
    net = np.zeros((size, len(SYMBOLS)))
    absolute = np.zeros((size, len(SYMBOLS)))
    pairs = np.zeros((size, len(SYMBOLS)), dtype=bool)
    for index, symbol, weight in own:
        d, s = index - line_start, SYMBOLS.index(symbol)
        net[d, s] += weight
        absolute[d, s] += abs(weight)
        pairs[d, s] = True
    for index, symbol, _ in twin:
        pairs[index - line_start, SYMBOLS.index(symbol)] = True
    net = net / n
    absolute = absolute / n
    return net, absolute, pairs, (net != 0.0).sum(axis=1)


def _assert_weights(got: FamilyWeights, expected: tuple[np.ndarray, ...], symbols: tuple[str, ...] = SYMBOLS) -> None:
    net, absolute, pairs, held = expected
    assert got.symbols == symbols
    assert got.net_weight.dtype == absolute.dtype == np.float64 and got.abs_weight.dtype == np.float64
    assert got.pairs.dtype == np.bool_ and got.held.dtype == np.int64
    assert np.array_equal(got.net_weight, net)
    assert np.array_equal(got.abs_weight, absolute)
    assert np.array_equal(got.pairs, pairs)
    assert np.array_equal(got.held, held)


SPEC_20 = [
    ("c0", "cell", 0, "AAA", 0.5),
    ("c0", "cell", 1, "AAA", 0.5),
    ("c0", "cell", 1, "BBB", -0.25),
    ("c0", "cell", 4, "CCC", 0.125),
    ("c0", "twin-3", 2, "DDD", 0.5),
    ("c0", "twin-3", 1, "AAA", 0.25),
    ("c1", "cell", 1, "AAA", 0.25),
    ("c1", "cell", 2, "BBB", 0.5),
    ("c2", "cell", 2, "CCC", 1.0),
    ("c2", "cell", 3, "AAA", -0.5),
    ("c2", "twin-3", 3, "BBB", 0.25),
    ("c2", "twin-5", 5, "DDD", -0.125),
]


def test_20_the_arrays_equal_a_plain_numpy_sum_over_the_cells(tmp_path: Path) -> None:
    grid = _grid(T_W)
    store, grid = _world(tmp_path, "run", {"c0": 0, "c1": 1, "c2": 2}, _spec_rows(grid, SPEC_20))
    got = _weights_of(store, grid)
    own = [(i, s, w) for _, name, i, s, w in SPEC_20 if name == "cell"]
    twin = [(i, s, w) for _, name, i, s, w in SPEC_20 if name != "cell"]
    _assert_weights(got, _expected(own, twin, 3, 0))
    assert got.line_start == 0 and got.net_weight.shape == (T_W, 4)
    # the twin-only coin-day (day 2, DDD) is a pair, holds no weight and is not held
    assert got.pairs[2, 3] and got.net_weight[2, 3] == 0.0 and got.abs_weight[2, 3] == 0.0
    assert got.held[2] == 2  # BBB and CCC


def test_21_opposite_weights_cancel_in_net_but_not_in_abs_or_pairs(tmp_path: Path) -> None:
    weight = 0.3
    spec = [
        ("c0", "cell", 2, "BBB", weight),
        ("c1", "cell", 2, "BBB", -weight),
        ("c2", "cell", 3, "AAA", 0.5),
    ]
    store, grid = _world(tmp_path, "run", {"c0": 0, "c1": 1, "c2": 2}, _spec_rows(_grid(T_W), spec))
    got = _weights_of(store, grid)
    assert got.net_weight[2, 1] == 0.0
    assert got.held[2] == 0 and got.held[3] == 1
    assert bool(got.pairs[2, 1])
    assert got.abs_weight[2, 1] == 2 * abs(weight) / 3


def test_22_the_row_before_a_cells_first_day_is_no_day_of_the_series(tmp_path: Path) -> None:
    spec = [
        ("c0", "cell", 0, "DDD", 0.125),
        ("c1", "cell", 2, "AAA", 0.5),  # the day before c1's first day: dropped
        ("c1", "cell", 3, "AAA", 0.5),  # c1's first day: kept
        ("c2", "cell", 3, "CCC", 1.0),  # dropped
        ("c2", "twin-3", 3, "BBB", 0.25),  # dropped
        ("c2", "cell", 4, "CCC", 1.0),  # kept
        ("c2", "twin-3", 4, "BBB", 0.25),  # kept
    ]
    store, grid = _world(tmp_path, "run", {"c0": 0, "c1": 3, "c2": 4}, _spec_rows(_grid(T_W), spec))
    got = _weights_of(store, grid)
    own = [(0, "DDD", 0.125), (3, "AAA", 0.5), (4, "CCC", 1.0)]
    twin = [(4, "BBB", 0.25)]
    _assert_weights(got, _expected(own, twin, 3, 0))
    assert got.net_weight[2, 0] == 0.0 and got.abs_weight[2, 0] == 0.0 and not got.pairs[2, 0]
    assert not got.pairs[3, 2] and not got.pairs[3, 1]
    assert got.net_weight[3, 0] == 0.5 / 3 and got.pairs[4, 1]


def test_23_a_cell_with_no_figure_contributes_nothing_and_stays_in_the_divisor(tmp_path: Path) -> None:
    spec = [
        ("c0", "cell", 1, "AAA", 0.25),
        ("c1", "cell", 1, "AAA", 0.5),  # c1 has no row group in the daily file
        ("c1", "cell", 2, "BBB", 0.25),
        ("c2", "cell", 2, "CCC", 0.5),
    ]
    store, grid = _world(tmp_path, "run", {"c0": 0, "c2": 2}, _spec_rows(_grid(T_W), spec))
    assert not store.has_figure("c1") and store.book_rows("c1", "cell") is not None
    dailies = k1_components.family_dailies(store, FAMILY3, grid, delay=0)
    assert dailies[1] is None
    got = k1_components.family_weights(store, FAMILY3, dailies, grid, SYMBOLS, delay=0, line_start=0)
    _assert_weights(got, _expected([(1, "AAA", 0.25), (2, "CCC", 0.5)], [], 3, 0))
    assert got.net_weight[1, 0] == 0.25 / 3 and not got.pairs[2, 1]


def test_24_a_zero_weight_with_a_traded_notional_is_no_pair(tmp_path: Path) -> None:
    grid = _grid(T_W)
    rows = {
        ("c0", "cell"): [_w(grid, 1, "AAA", 0.0, traded=0.5), _w(grid, 1, "BBB", 0.5)],
        ("c0", "twin-3"): [_w(grid, 2, "CCC", 0.0, traded=0.25)],
    }
    store, grid = _world(tmp_path, "run", {"c0": 0}, rows)
    got = _weights_of(store, grid)
    assert not got.pairs[1, 0] and got.net_weight[1, 0] == 0.0 and got.abs_weight[1, 0] == 0.0
    assert got.pairs[1, 1] and got.net_weight[1, 1] == 0.5 / 3
    assert not got.pairs[2, 2]
    assert int(got.pairs.sum()) == 1


SPEC_25 = [
    ("a0", "cell", 1, "AAA", 0.5),  # before the line's first day: dropped
    ("a0", "cell", 2, "AAA", 0.5),
    ("a0", "cell", 4, "BBB", -0.25),
    ("a0", "twin-3", 2, "CCC", 1.0),  # a twin group of an arm id is never read
    ("a1", "cell", 2, "DDD", 0.5),  # the day before a1's first day: dropped
    ("a1", "cell", 3, "DDD", 0.25),
    ("a2", "cell", 3, "BBB", 0.5),  # a2 has no figure
    ("c0", "cell", 2, "AAA", 0.125),  # delay-0 ids with other weights change nothing
    ("c0", "twin-3", 3, "BBB", 0.25),
    ("c1", "cell", 3, "CCC", 0.5),
    ("c2", "cell", 4, "DDD", 1.0),
]


def _world_25(tmp_path: Path) -> tuple[ComponentStore, np.ndarray]:
    starts = {"c0": 2, "c1": 3, "c2": 4, "a0": 1, "a1": 3}
    return _world(tmp_path, "run", starts, _spec_rows(_grid(T_W), SPEC_25))


def test_25_the_delay_one_arm_reads_its_own_book_from_the_lines_first_day(tmp_path: Path) -> None:
    store, grid = _world_25(tmp_path)
    dailies = k1_components.family_dailies(store, FAMILY3, grid, delay=1)
    assert [d is None for d in dailies] == [False, False, True]
    assert dailies[0] is not None and dailies[0].first_day == int(grid[1])
    got = k1_components.family_weights(store, FAMILY3, dailies, grid, SYMBOLS, delay=1, line_start=2)
    assert got.line_start == 2 and got.net_weight.shape == (T_W - 2, 4)
    own = [(2, "AAA", 0.5), (4, "BBB", -0.25), (3, "DDD", 0.25)]
    _assert_weights(got, _expected(own, [], 3, 2))
    assert not got.pairs[0, 2]  # the twin row of a0 and the row of a2 are not read
    assert got.net_weight[1, 3] == 0.25 / 3 and got.net_weight[0, 3] == 0.0


def test_26_family_weights_refuses_what_does_not_fit(tmp_path: Path) -> None:
    store, grid = _world_25(tmp_path)
    zero = k1_components.family_dailies(store, FAMILY3, grid, delay=0)
    one = k1_components.family_dailies(store, FAMILY3, grid, delay=1)

    def call(**changes: Any) -> Any:
        arguments: dict[str, Any] = {
            "dailies": zero,
            "grid_days": grid,
            "symbols": SYMBOLS,
            "delay": 0,
            "line_start": 2,
            "store": store,
        }
        arguments.update(changes)
        return k1_components.family_weights(
            arguments["store"],
            FAMILY3,
            arguments["dailies"],
            arguments["grid_days"],
            arguments["symbols"],
            delay=arguments["delay"],
            line_start=arguments["line_start"],
        )

    assert call().line_start == 2  # the baseline call is accepted
    assert call(dailies=one, delay=1).line_start == 2
    refused = {
        "dailies of another length": {"dailies": zero[:2]},
        "delay-0 dailies passed with delay 1": {"dailies": zero, "delay": 1},
        "delay-1 dailies passed with delay 0": {"dailies": one},
        "an entry that is not a CellDaily": {"dailies": (zero[0], zero[1], "x")},
        "an entry on another first day": {"dailies": (dataclasses.replace(zero[0], first_day=int(grid[0])), *zero[1:])},
        "a name twice in symbols": {"symbols": ("AAA", "AAA", "BBB")},
        "an empty symbols": {"symbols": ()},
        "symbols as one string": {"symbols": "AAAB"},
        "a symbol that is not a string": {"symbols": ("AAA", 2)},
        "line_start of -1": {"line_start": -1},
        "line_start of T": {"line_start": T_W},
        "line_start as a bool": {"line_start": True},
        "line_start one more than the smallest start": {"line_start": 3},
        "delay 2": {"delay": 2},
        "delay as a bool": {"delay": True},
        "line_start of -1 with delay-1 dailies": {"dailies": one, "delay": 1, "line_start": -1},
        "line_start of T with delay-1 dailies": {"dailies": one, "delay": 1, "line_start": T_W},
        "line_start as a bool with delay-1 dailies": {"dailies": one, "delay": 1, "line_start": True},
        "delay 2 with delay-1 dailies": {"dailies": one, "delay": 2},
        "delay as a bool with delay-1 dailies": {"dailies": one, "delay": True},
        "a store of another module": {"store": ComponentStore("c1m", store.run_dir)},
        "a bad grid": {"grid_days": grid.astype(np.float64)},
    }
    for name, changes in refused.items():
        try:
            call(**changes)
        except ComponentError:
            continue
        pytest.fail(f"not refused: {name}")
    # An entry whose first day is the stored line's but whose start points at another day of the grid: the stored-line
    # check cannot see it, only the grid check can.
    moved = (zero[0], dataclasses.replace(zero[1], component=dataclasses.replace(zero[1].component, start=4)), zero[2])
    with pytest.raises(ComponentError, match="not on the day grid"):
        call(dailies=moved)
    # Dailies built on a grid that starts one day earlier: every first day is the stored line's, every start is one
    # more, and the smallest start (3) is given as `line_start`.
    early = np.concatenate((np.array([int(grid[0]) - DAY_MS], dtype=np.int64), grid))
    on_early = k1_components.family_dailies(store, FAMILY3, early, delay=0)
    assert on_early[0] is not None and on_early[0].component.start == 3 and on_early[0].first_day == int(grid[2])
    with pytest.raises(ComponentError, match="not on the day grid"):
        call(dailies=on_early, line_start=3)
    empty = ComponentStore("x1", _make_run(tmp_path, "empty", daily=_groups(grid, {"z9": 0}, 60)))
    nothing = k1_components.family_dailies(empty, FAMILY3, grid, delay=0)
    assert nothing == (None, None, None)
    with pytest.raises(ComponentError, match="no figure"):
        k1_components.family_weights(empty, FAMILY3, nothing, grid, SYMBOLS, delay=0, line_start=0)
    for kind in ("unknown coin", "own off grid", "twin off grid", "after the grid"):
        bad_store, bad_grid, bad_dailies = _bad_weights_world(tmp_path, f"bad-{kind.replace(' ', '-')}", kind)
        with pytest.raises(ComponentError):
            k1_components.family_weights(bad_store, FAMILY3, bad_dailies, bad_grid, SYMBOLS, delay=0, line_start=0)


def _bad_weights_world(
    tmp_path: Path, tag: str, kind: str
) -> tuple[ComponentStore, np.ndarray, tuple[CellDaily | None, ...]]:
    """One cell whose only weight row is bad in the way `kind` says (the planted weight holds the digits 123456789)."""
    grid = _grid(T_W)
    off = int(grid[2]) + HOUR_MS
    line, name, rows = {
        "unknown coin": ("c0", "cell", [_w(grid, 1, "ZZZ", PLANTED)]),
        "own off grid": ("c0", "cell", [(off, "AAA", PLANTED, 0.0, 0.0)]),
        "twin off grid": ("c0", "twin-3", [(off, "AAA", PLANTED, 0.0, 0.0)]),
        "after the grid": ("c0", "cell", [(int(grid[-1]) + DAY_MS, "AAA", PLANTED, 0.0, 0.0)]),
    }[kind]
    store = ComponentStore(
        "x1", _make_run(tmp_path, tag, daily=_groups(grid, {"c0": 0}, 70), weights=[(line, name, rows)])
    )
    return store, grid, k1_components.family_dailies(store, FAMILY3, grid, delay=0)


def test_26_b_dailies_of_the_other_delay_are_refused_when_every_line_has_a_figure(tmp_path: Path) -> None:
    starts = {"c0": 1, "c1": 2, "c2": 3, "a0": 2, "a1": 3, "a2": 4}
    store, grid = _world(tmp_path, "run", starts, {})
    zero = k1_components.family_dailies(store, FAMILY3, grid, delay=0)
    one = k1_components.family_dailies(store, FAMILY3, grid, delay=1)
    assert k1_components.family_weights(store, FAMILY3, one, grid, SYMBOLS, delay=1, line_start=1).line_start == 1
    with pytest.raises(ComponentError, match="stored line"):
        k1_components.family_weights(store, FAMILY3, zero, grid, SYMBOLS, delay=1, line_start=1)
    with pytest.raises(ComponentError, match="stored line"):
        k1_components.family_weights(store, FAMILY3, one, grid, SYMBOLS, delay=0, line_start=2)


def test_27_the_sums_are_bit_for_bit_and_follow_the_declared_order(tmp_path: Path) -> None:
    store, grid = _world(tmp_path, "run", {"c0": 0, "c1": 1, "c2": 2}, _spec_rows(_grid(T_W), SPEC_20))
    first, second = _weights_of(store, grid), _weights_of(store, grid)
    for name in ("net_weight", "abs_weight", "pairs", "held"):
        assert getattr(first, name).tobytes() == getattr(second, name).tobytes()
    pinned = [("c0", "cell", 3, "AAA", 0.1), ("c1", "cell", 3, "AAA", 0.2), ("c2", "cell", 3, "AAA", 0.3)]
    store, grid = _world(tmp_path, "pinned", {"c0": 0, "c1": 0, "c2": 0}, _spec_rows(_grid(T_W), pinned))
    got = _weights_of(store, grid)
    in_order = (((0.0 + 0.1) + 0.2) + 0.3) / 3
    reversed_order = (((0.0 + 0.3) + 0.2) + 0.1) / 3
    assert in_order != reversed_order  # the pinned case can tell the two orders apart
    assert got.net_weight[3, 0].tobytes() == np.float64(in_order).tobytes()
    assert got.abs_weight[3, 0].tobytes() == np.float64(in_order).tobytes()
    assert got.held[3] == 1


def test_28_pairs_of_lists_each_true_pair_once_in_row_major_order() -> None:
    grid = _grid(T_W)
    pairs = np.zeros((5, 3), dtype=bool)
    for d, s in ((0, 2), (0, 1), (3, 0), (4, 2)):
        pairs[d, s] = True
    zeros = np.zeros((5, 3))
    weights = FamilyWeights(
        line_start=1,
        symbols=("AAA", "BBB", "CCC"),
        net_weight=zeros,
        abs_weight=zeros,
        pairs=pairs,
        held=np.zeros(5, dtype=np.int64),
    )
    days, names = k1_components.pairs_of(weights, grid)
    assert days.dtype == np.int64 and names.dtype == object
    assert days.tolist() == [int(grid[1]), int(grid[1]), int(grid[4]), int(grid[5])]
    assert names.tolist() == ["BBB", "CCC", "AAA", "CCC"]
    assert all(type(name) is str for name in names)
    none = dataclasses.replace(weights, pairs=np.zeros((5, 3), dtype=bool))
    days, names = k1_components.pairs_of(none, grid)
    assert len(days) == 0 and len(names) == 0 and days.dtype == np.int64 and names.dtype == object
    with pytest.raises(ComponentError):
        k1_components.pairs_of(weights, _grid(T_W + 1))
    with pytest.raises(ComponentError):
        k1_components.pairs_of(weights, grid.astype(np.float64))


# 29 to 31: binding a run


def _make_out(
    tmp_path: Path,
    module: str,
    run_ids: tuple[str, ...] = ("run-1",),
    *,
    omit: tuple[str, ...] = (),
    payloads: dict[str, bytes] | None = None,
) -> Path:
    """A hand-made out root: the two run logs and, per run, a folder with its artifacts and a `result.json`.

    Keys the fixture needed. `runs.jsonl` row: study (the logged name), runId, recordId, status "ok", commit and
    configHash. `intents.jsonl` line: study, runId and planned, a list of {kind "trial", recordId}. `result.json`:
    runId, rows (the run's rows of the log) and artifacts, a list of {path, sha256}.
    """
    study = STUDIES[module]
    logged = scan.STUDIES[REGISTRY[module]].logged_name
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    runs: list[dict[str, Any]] = []
    intents: list[dict[str, Any]] = []
    for run_id in run_ids:
        record = f"rec-{run_id}"
        row = {
            "study": logged,
            "runId": run_id,
            "recordId": record,
            "status": "ok",
            "commit": "abc1234",
            "configHash": f"cfg-{run_id}",
        }
        runs.append(row)
        intents.append({"study": logged, "runId": run_id, "planned": [{"kind": "trial", "recordId": record}]})
        run_dir = out / "runs" / logged / run_id
        run_dir.mkdir(parents=True)
        listed = []
        for name in study.ARTIFACT_FILES:
            data = (payloads or {}).get(name, f"{module}/{run_id}/{name}".encode())
            (run_dir / name).write_bytes(data)
            if name not in omit:
                listed.append({"path": name, "sha256": hashlib.sha256(data).hexdigest()})
        payload = {"runId": run_id, "rows": [row], "artifacts": listed}
        (run_dir / "result.json").write_text(json.dumps(payload), encoding="utf-8")
    (out / "runs.jsonl").write_text("".join(json.dumps(row) + "\n" for row in runs), encoding="utf-8")
    (out / "intents.jsonl").write_text("".join(json.dumps(line) + "\n" for line in intents), encoding="utf-8")
    return out


@pytest.mark.parametrize("module", MODULES)
def test_29_a_complete_run_is_bound_with_every_hash(tmp_path: Path, module: str) -> None:
    out = _make_out(tmp_path, module)
    study = STUDIES[module]
    logged = scan.STUDIES[REGISTRY[module]].logged_name
    bound = k1_components.bind_run(out, module)
    assert bound.module == module and bound.run_id == "run-1"
    assert bound.run_dir == out / "runs" / logged / "run-1"
    assert bound.commit == "abc1234" and bound.config_hash == "cfg-run-1"
    assert [name for name, _ in bound.artifacts] == list(study.ARTIFACT_FILES)
    for name, digest in bound.artifacts:
        assert digest == hashlib.sha256((bound.run_dir / name).read_bytes()).hexdigest()
    assert bound == k1_components.bind_run(out, module, "run-1")


TAMPER_CASES = [(module, name) for module in MODULES for name in STUDIES[module].ARTIFACT_FILES]


@pytest.mark.parametrize(("module", "name"), TAMPER_CASES)
def test_30_a_changed_artifact_is_refused_by_name(tmp_path: Path, module: str, name: str) -> None:
    out = _make_out(tmp_path, module)
    run_dir = out / "runs" / scan.STUDIES[REGISTRY[module]].logged_name / "run-1"
    digest = hashlib.sha256((run_dir / name).read_bytes()).hexdigest()
    with (run_dir / name).open("ab") as handle:
        handle.write(b"!")
    message = _message(k1_components.bind_run, out, module)
    assert name in message and module in message and digest not in message


@pytest.mark.parametrize("module", MODULES)
def test_30_b_the_other_refusals_of_bind_run(tmp_path: Path, module: str) -> None:
    logged = scan.STUDIES[REGISTRY[module]].logged_name
    empty = tmp_path / "empty"
    empty.mkdir()
    assert "complete run" in _message(k1_components.bind_run, empty, module)
    out = _make_out(tmp_path, module, ("run-1", "run-2"), payloads=None)
    assert "name the run" in _message(k1_components.bind_run, out, module)
    assert "run-9" in _message(k1_components.bind_run, out, module, "run-9")
    second = k1_components.bind_run(out, module, "run-2")
    assert second.run_id == "run-2" and second.config_hash == "cfg-run-2" and second.run_dir.name == "run-2"
    first = k1_components.bind_run(out, module, "run-1")
    assert first.run_id == "run-1" and first.artifacts != second.artifacts
    for bad in (1, b"run-1"):
        with pytest.raises(ComponentError):
            k1_components.bind_run(out, module, bad)  # type: ignore[arg-type]
    # a result.json whose rows differ from the log
    path = out / "runs" / logged / "run-1" / "result.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["rows"][0]["commit"] = "other"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert "run-1" in _message(k1_components.bind_run, out, module, "run-1")
    assert k1_components.bind_run(out, module, "run-2").run_id == "run-2"


@pytest.mark.parametrize("module", ["c1m", "xs2"])
def test_30_c_a_result_that_lists_no_features_file_is_refused(tmp_path: Path, module: str) -> None:
    out = _make_out(tmp_path, module, omit=("features.parquet",))
    assert "features.parquet" in _message(k1_components.bind_run, out, module)
    logged = scan.STUDIES[REGISTRY[module]].logged_name
    run = scan.complete_runs(out, logged)[0]
    checked = scan_x1.verify_artifacts(out / "runs" / logged / run.run_id, run)  # X1's reader would accept it
    assert [entry["path"] for entry in checked] == [
        name for name in STUDIES[module].ARTIFACT_FILES if name != "features.parquet"
    ]


@pytest.mark.parametrize("module", MODULES)
def test_30_d_a_run_row_without_its_commit_is_refused(tmp_path: Path, module: str) -> None:
    out = _make_out(tmp_path, module)
    logged = scan.STUDIES[REGISTRY[module]].logged_name
    rows = [json.loads(text) for text in (out / "runs.jsonl").read_text(encoding="utf-8").splitlines()]
    for row in rows:
        del row["commit"]
    (out / "runs.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    path = out / "runs" / logged / "run-1" / "result.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["rows"] = rows
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert [run.run_id for run in scan.complete_runs(out, logged)] == ["run-1"]  # the log still calls it complete
    message = _message(k1_components.bind_run, out, module)
    assert module in message and "run-1" in message and "malformed" in message


@pytest.mark.parametrize("module", MODULES)
def test_31_check_hashes_compares_the_recorded_hashes(tmp_path: Path, module: str) -> None:
    bound = k1_components.bind_run(_make_out(tmp_path, module), module)
    recorded = dict(bound.artifacts)
    k1_components.check_hashes(bound, recorded)
    k1_components.check_hashes(bound, {"daily.parquet": recorded["daily.parquet"]})
    wrong = {**recorded, "daily.parquet": "0" * 64}
    message = _message(k1_components.check_hashes, bound, wrong)
    assert "daily.parquet" in message and module in message
    assert "0" * 64 not in message and recorded["daily.parquet"] not in message
    message = _message(k1_components.check_hashes, bound, {"nothing.parquet": recorded["daily.parquet"]})
    assert "nothing.parquet" in message and recorded["daily.parquet"] not in message
    with pytest.raises(ComponentError):
        k1_components.check_hashes(bound, {})


# 32 to 35: the module


@pytest.mark.parametrize(
    "first",
    [
        "import sandbox.k1_components",
        "import sandbox.scan; import sandbox.k1_components",
        "import sandbox.k1_components; import sandbox.scan",
    ],
)
def test_32_the_module_imports_in_any_order_in_a_fresh_interpreter(first: str) -> None:
    code = f"{first}; assert len(sandbox.k1_components.families('x1')) == 6"
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(k1_components.__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr.strip().splitlines()[-1:]


PLAIN_IMPORTS = {
    "__future__",
    "dataclasses",
    "pathlib",
    "collections.abc",
    "typing",
    "numpy",
    "pyarrow",
    "pyarrow.parquet",
}
SANDBOX_IMPORTS = {
    "sandbox": {
        "EXPLORE_END_MS",
        "book",
        "c1m_declaration",
        "k1_rules",
        "k1_seeds",
        "scan",
        "scan_c1m",
        "scan_x1",
        "scan_xs2",
        "x1_declaration",
        "xs2_declaration",
    },
    "sandbox.bars": {"DAY_MS"},
    "sandbox.studies": {"c1m_carry_positioning", "x1_cross_section", "xs2_flow_activity"},
}


def test_33_the_source_imports_little_and_does_nothing_but_read() -> None:
    tree = ast.parse(Path(inspect.getfile(k1_components)).read_text(encoding="utf-8"))
    top = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
    everywhere = [node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))]
    assert len(top) == len(everywhere), "an import stands inside a function or a class"
    for node in top:
        if isinstance(node, ast.Import):
            assert all(alias.name in PLAIN_IMPORTS for alias in node.names), ast.dump(node)
        else:
            assert node.level == 0 and node.module is not None
            if node.module not in PLAIN_IMPORTS:
                assert node.module in SANDBOX_IMPORTS, node.module
                assert {alias.name for alias in node.names} <= SANDBOX_IMPORTS[node.module], node.module
    forbidden_attributes = {"random", "write_text", "write_bytes", "mkdir", "unlink", "default_rng"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in {"print", "open"}, node.func.id
        if isinstance(node, ast.Name):
            assert node.id != "default_rng"
        if isinstance(node, ast.Attribute):
            assert node.attr not in forbidden_attributes, node.attr
        if isinstance(node, ast.Constant) and type(node.value) is int:
            assert abs(node.value) < 10_000_000, node.value


def test_34_the_loader_changes_no_file_of_the_out_root(tmp_path: Path) -> None:
    grid = _grid(T_W)
    family = Family("x1", "ret", "mom", ("c0",), ("a0",), (("cell", "twin-3"),))
    scratch = _make_run(
        tmp_path,
        "scratch",
        daily=_groups(grid, {"c0": 1, "a0": 2}, 80),
        weights=[
            ("c0", "cell", [_w(grid, 1, "AAA", 0.5), _w(grid, 2, "BBB", 0.25)]),
            ("c0", "twin-3", [_w(grid, 3, "CCC", 0.5)]),
            ("a0", "cell", [_w(grid, 2, "AAA", 0.5)]),
        ],
    )
    payloads = {name: (scratch / name).read_bytes() for name in ("daily.parquet", "weights.parquet")}
    out = _make_out(tmp_path, "x1", payloads=payloads)

    def snapshot() -> dict[str, str]:
        return {
            str(path.relative_to(out)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(out.rglob("*"))
            if path.is_file()
        }

    before = snapshot()
    assert "runs.jsonl" in before and "intents.jsonl" in before and len(before) == 2 + 4
    bound = k1_components.bind_run(out, "x1")
    store = ComponentStore("x1", bound.run_dir)
    assert store.daily("c0", grid) is not None and store.book_rows("c0", "twin-3") is not None
    for delay, line_start in ((0, 1), (1, 1)):
        dailies = k1_components.family_dailies(store, family, grid, delay=delay)
        got = k1_components.family_weights(store, family, dailies, grid, SYMBOLS, delay=delay, line_start=line_start)
        assert got.net_weight.shape == (T_W - 1, 4)
    k1_components.check_hashes(bound, dict(bound.artifacts))
    assert snapshot() == before
    assert sorted(path.name for path in tmp_path.iterdir()) == ["out", "scratch"]


def _top_level_names(module: object) -> set[str]:
    tree = ast.parse(Path(inspect.getfile(module)).read_text(encoding="utf-8"))  # type: ignore[arg-type]
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return {name for name in names if not name.startswith("_")}


def test_35_the_docstring_is_marked_and_all_lists_every_public_name() -> None:
    doc = inspect.getdoc(k1_components)
    assert doc is not None
    first = " ".join(doc.split("\n\n")[0].split())
    assert first.endswith("SANDBOX, exploration, no claim.")
    assert set(k1_components.__all__) == {
        "EXPECTED_N",
        "BookRows",
        "BoundRun",
        "CellDaily",
        "ComponentError",
        "ComponentStore",
        "Family",
        "FamilyWeights",
        "bind_run",
        "check_hashes",
        "families",
        "family_dailies",
        "family_weights",
        "pairs_of",
    }
    assert len(k1_components.__all__) == len(set(k1_components.__all__))
    assert _top_level_names(k1_components) == set(k1_components.__all__)
    assert k1_components.EXPECTED_N == {"x1": 280, "c1m": 36, "xs2": 40}
