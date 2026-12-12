"""Tests for sandbox.calibrate_k1, Part 1a: the design, the shared machinery and the X1 block. SANDBOX, exploration, no
claim.

Synthetic panels only. The only seed value any test builds a generator from, or hands to a function of another
calibration, is 20261201, either as the purpose `Purpose.TEST` or as the first element of a list. The registered,
trial and timing purposes are named in test 1 only, which compares the seed table as integers and computes nothing
(test 32 checks this file with `ast`). Panels are expensive, so each is built once in a module-scoped fixture.
"""

from __future__ import annotations

import ast
import copy
import dataclasses
import io
import json
import re
import tokenize
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from sandbox import book, calibrate_c1m, calibrate_k1, calibrate_x1, calibrate_xs2, k1_rules, k1_seeds, synth
from sandbox.calibrate_k1 import CalibrationError, Purpose

T = Purpose.TEST
DRAWS = 20
X1 = calibrate_k1.BLOCK_OF["x1"]
SEALED_JUDGE_FROM = synth.SHAPE_TABLE["sealed"]["judge_from"]
RESULT_FIELDS = tuple(f.name for f in dataclasses.fields(calibrate_k1.BlockResult))
KINDS_TWO = ("independent", "stressed")


# Fixtures


@pytest.fixture(scope="module")
def block_0() -> calibrate_k1.BlockSeries:
    return calibrate_k1.x1_block_series(T, 0, 1, 0)


@pytest.fixture(scope="module")
def block_2() -> calibrate_k1.BlockSeries:
    return calibrate_k1.x1_block_series(T, 2, 1, 0)


@pytest.fixture(scope="module")
def figures_0(block_0: calibrate_k1.BlockSeries) -> calibrate_k1.BlockResult:
    return calibrate_k1.block_figures(block_0, DRAWS, np.random.default_rng([20261201, 0, 1, 0, 2, 0, 0]))


@pytest.fixture(scope="module")
def figures_2(block_2: calibrate_k1.BlockSeries) -> calibrate_k1.BlockResult:
    return calibrate_k1.block_figures(block_2, DRAWS, np.random.default_rng([20261201, 2, 1, 0, 2, 0, 0]))


@pytest.fixture(scope="module")
def combo_0() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    return calibrate_x1.compute_combo(20261201, 0, 1, 0, 2)


@pytest.fixture(scope="module")
def combo_2() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    return calibrate_x1.compute_combo(20261201, 2, 1, 0, 2)


@pytest.fixture(scope="module")
def ctx0() -> SimpleNamespace:
    """The panel (T, 0, 1, 0) rebuilt by the test itself from its own generator, with the shared panel context."""
    rng = np.random.default_rng([20261201, 0, 1, 0])
    sp = synth.make_panel(rng, "independent", "sealed")
    panel = sp.panel
    returns, last_bar = book.daily_returns(panel)
    rate_open, rate_intraday = book.zero_funding(panel)
    return SimpleNamespace(
        sp=sp,
        panel=panel,
        returns=returns,
        last_bar=last_bar,
        rank=book.decision_ranks(panel),
        cost=book.zero_cost(panel),
        rate_open=rate_open,
        rate_intraday=rate_intraday,
    )


def _baseline(panels: int) -> dict[str, dict[str, Any]]:
    """Summaries of `panels` panels in which nothing fails: no rejection, a mean t of 0.1, a figure everywhere."""
    out: dict[str, dict[str, Any]] = {}
    for name in calibrate_k1.BLOCKS:
        shape = (
            len(calibrate_k1.BLOCK_OF[name].kinds) * len(calibrate_k1.SHAPES),
            panels,
            len(calibrate_k1.LINES_OF[name]),
        )
        out[name] = calibrate_k1.summarize_block(name, np.full(shape, 0.5), np.full(shape, 0.5), np.full(shape, 0.1))
    return out


@pytest.fixture(scope="module")
def baseline_3000() -> dict[str, dict[str, Any]]:
    return _baseline(3000)


@pytest.fixture(scope="module")
def baseline_500() -> dict[str, dict[str, Any]]:
    return _baseline(500)


# Helpers


def _put(
    summaries: dict[str, dict[str, Any]],
    block: str,
    combo: int,
    line: int,
    field: str,
    value: float,
    *,
    null: str | None = None,
    level: float | None = None,
) -> None:
    """Set one entry of one summary in place: a per-null count (`field` "counts") or another array of the summary."""
    if field == "counts":
        assert null is not None and level is not None
        summaries[block]["counts"][null][level][combo, line] = value
    else:
        summaries[block][field][combo, line] = value


def _find(
    block: str,
    kind: str,
    shape: str,
    line_id: str,
    check: str,
    null: str | None = None,
    level: float | None = None,
) -> calibrate_k1.Check:
    hits = [
        c
        for c in calibrate_k1.CHECKS
        if (c.block, c.kind, c.shape, c.line_id, c.check, c.null, c.level)
        == (block, kind, shape, line_id, check, null, level)
    ]
    assert len(hits) == 1
    return hits[0]


def _series(i: int, n: int, *, tested: bool = True, constant: bool = False, start: int = 0) -> book.Series:
    """A hand-made series of n days whose identities hold."""
    rng = np.random.default_rng([20261201, i])
    gross = rng.standard_normal(n) * 0.01
    cost = np.zeros(n)
    funding = np.zeros(n)
    tested_gross = None
    tested_funding = None
    tested_net = None
    if tested:
        tested_gross = np.full(n, 0.001) if constant else rng.standard_normal(n) * 0.01
        tested_funding = np.zeros(n)
        tested_net = tested_gross - tested_funding - cost
    return book.Series(
        start=start,
        gross=gross,
        cost=cost,
        funding=funding,
        net_ex_funding=gross - cost,
        net=gross - cost - funding,
        tested_gross=tested_gross,
        tested_funding=tested_funding,
        tested_net=tested_net,
        held_per_day=np.ones(n, dtype=np.int64),
    )


def _assert_series_equal(a: book.Series, b: book.Series) -> None:
    assert a.start == b.start
    for name in ("gross", "cost", "funding", "net_ex_funding", "net", "held_per_day"):
        assert np.array_equal(getattr(a, name), getattr(b, name)), name
    for name in ("tested_gross", "tested_funding", "tested_net"):
        x, y = getattr(a, name), getattr(b, name)
        if x is None or y is None:
            assert x is None and y is None, name
        else:
            assert np.array_equal(x, y), name


def _assert_same_result(a: calibrate_k1.BlockResult, b: calibrate_k1.BlockResult) -> None:
    assert len(RESULT_FIELDS) == 7
    for name in RESULT_FIELDS:
        np.testing.assert_array_equal(getattr(a, name), getattr(b, name), err_msg=name)


def _x1_line(block: calibrate_k1.BlockSeries, index: int, *, start: int | None = None) -> k1_rules.Line:
    """The family line of calibration line `index` of the X1 block, built by the test from `k1_rules` directly."""
    members = calibrate_k1.LINES_OF["x1"][index].members
    comps = [
        k1_rules.component_of_series(block.series[j]) if k1_rules.figure_rule(block.series[j].tested_net) else None
        for j in members
    ]
    line = k1_rules.family_line(comps, t_len=len(block.panel_days), start=start)
    assert line is not None
    return line


def _setting_index(signal: str, L: int, H: int, U: int, weights: str, direction: str) -> int:
    hits = [
        j
        for j, s in enumerate(X1.settings)
        if (s.signal, s.L, s.H, s.U, s.weights, s.direction) == (signal, L, H, U, weights, direction)
    ]
    assert len(hits) == 1
    return hits[0]


def _is_purpose(node: ast.AST) -> bool:
    return (isinstance(node, ast.Name) and node.id == "Purpose") or (
        isinstance(node, ast.Attribute) and node.attr == "Purpose"
    )


def _callee(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


# Part 1a, seeds and constants


def test_01_seed_table() -> None:
    table = {
        ("x1", Purpose.REGISTERED): 20270125,
        ("x1", Purpose.TRIAL): 60351,
        ("x1", Purpose.TIMING): 20270128,
        ("x1", Purpose.TEST): 20261201,
        ("c1m", Purpose.REGISTERED): 20270129,
        ("c1m", Purpose.TRIAL): 60353,
        ("c1m", Purpose.TIMING): 20270128,
        ("c1m", Purpose.TEST): 20261201,
        ("xs2", Purpose.REGISTERED): 20270131,
        ("xs2", Purpose.TRIAL): 60355,
        ("xs2", Purpose.TIMING): 20270128,
        ("xs2", Purpose.TEST): 20261201,
    }
    assert len(table) == 12
    for (part, purpose), seed in table.items():
        assert calibrate_k1.seed_of(part, purpose) == seed
    assert calibrate_k1.PARTS == ("x1", "c1m", "xs2")
    assert calibrate_k1.TEST_SEED == 20261201


def test_02_seed_of_refusals() -> None:
    with pytest.raises(ValueError):
        calibrate_k1.seed_of("t1", T)
    with pytest.raises(ValueError):
        calibrate_k1.seed_of("x1", "test")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        calibrate_k1.seed_of("x1", 1)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        calibrate_k1.seed_of(1, T)  # type: ignore[arg-type]
    assert calibrate_k1.seed_of("x1", T) == calibrate_k1.TEST_SEED


def test_03_imported_constants() -> None:
    k1 = calibrate_k1
    assert (k1.REGISTERED_PANELS, k1.REGISTERED_DRAWS, k1.MEAN_BLOCK) == (3000, 500, 5.0)
    assert k1.LEVELS == (0.01, 0.05)
    assert k1.LINES == {0.01: 74, 0.05: 285}
    assert (k1.JOINT_LINE, k1.GROSS_JOINT_LINE, k1.MEAN_T_BOUND, k1.NO_FIGURE_LINE) == (51, 90, 0.40, 300)
    assert k1.TRIAL_PANELS == 500
    assert k1.CalibrationError is calibrate_x1.CalibrationError
    assert k1.DESIGN_TEXTS["x1"] == (
        "K1-combinations-draft8.md",
        "3c6ca1138b2a842f74d33722af085bb9f842985b33a04eadfe3446e1b9b8f00f",
    )
    assert k1.DESIGN_TEXTS["c1m"] == k1.DESIGN_TEXTS["x1"]
    assert k1.DESIGN_TEXTS["xs2"] == (
        "K1-combinations-draft8-addendum-1-xs2-part.md",
        "dedb5b46cac716a985d77ac431077e4f457d0dd3fbbccac675ff57019d6944b9",
    )


# Blocks, lines, scope


def test_04_blocks() -> None:
    table = {
        "x1": ("x1", ("independent", "stressed", "drifting"), (0, 0), True, 94),
        "c1m-A": ("c1m", KINDS_TWO, (0, 0), True, 96),
        "c1m-B0": ("c1m", KINDS_TWO, (1, 0), False, 40),
        "c1m-B1": ("c1m", KINDS_TWO, (1, 1), False, 40),
        "xs2": ("xs2", KINDS_TWO, (0, 0), True, 32),
    }
    assert calibrate_k1.BLOCKS == tuple(table)
    assert tuple(calibrate_k1.BLOCK_OF) == tuple(table)
    for name, (part, kinds, null_key, has_arm, n_settings) in table.items():
        block = calibrate_k1.BLOCK_OF[name]
        assert block.name == name
        assert block.part == part
        assert block.kinds == kinds
        assert block.null_key == null_key
        assert block.has_arm is has_arm
        assert len(block.settings) == n_settings
        assert all(s.delay == 0 for s in block.settings)
    assert all(s.funding_kind == 0 for s in calibrate_k1.BLOCK_OF["c1m-B0"].settings)
    assert all(s.funding_kind == 1 for s in calibrate_k1.BLOCK_OF["c1m-B1"].settings)
    assert all(s.funding_kind is None for s in calibrate_k1.BLOCK_OF["c1m-A"].settings)


def test_05_lines() -> None:
    signals = {
        "x1": ("ret", "res", "high", "placebo"),
        "c1m-A": ("fdelta", "basis", "bchg", "doi", "oipx", "lsrTop", "lsrGlobal", "taker", "placebo"),
        "c1m-B0": ("placebo", "fdelta"),
        "c1m-B1": ("placebo", "fdelta"),
        "xs2": ("tbi", "clv", "placebo"),
    }
    sizes = {
        "x1": (13, 13, 13, 8),
        "c1m-A": (5, 5, 5, 5, 5, 5, 5, 5, 8),
        "c1m-B0": (8, 12),
        "c1m-B1": (8, 12),
        "xs2": (4, 4, 8),
    }
    counts = {"x1": 8, "c1m-A": 18, "c1m-B0": 4, "c1m-B1": 4, "xs2": 6}
    ids: list[str] = []
    for name in calibrate_k1.BLOCKS:
        lines = calibrate_k1.LINES_OF[name]
        block = calibrate_k1.BLOCK_OF[name]
        assert len(lines) == counts[name]
        assert [(ln.signal, ln.direction) for ln in lines] == [(s, d) for s in signals[name] for d in ("mom", "rev")]
        assert [ln.n for ln in lines] == [n for n in sizes[name] for _ in range(2)]
        for ln in lines:
            assert ln.block == name
            assert ln.line_id == f"k1cal-{name}-{ln.signal}-{ln.direction}"
            assert not ln.line_id.startswith("k1-fam-")
            assert list(ln.members) == sorted(set(ln.members))
            assert ln.n == len(ln.members)
            for j in ln.members:
                assert (block.settings[j].signal, block.settings[j].direction) == (ln.signal, ln.direction)
            ids.append(ln.line_id)
        covered = sorted(j for ln in lines for j in ln.members)
        assert covered == list(range(len(block.settings)))
    assert len(ids) == 40 == calibrate_k1.N_LINES
    assert len(set(ids)) == 40


def test_06_line_members() -> None:
    line = calibrate_k1.LINES_OF["x1"][0]
    assert line.line_id == "k1cal-x1-ret-mom"
    chosen = [X1.settings[j] for j in line.members]
    expected = [s for s in calibrate_x1.SETTINGS if s.delay == 0 and s.signal == "ret" and s.direction == "mom"]
    assert chosen == expected
    assert sum(s.weights == "q5" for s in chosen) == 12
    assert sum(s.weights == "rk" for s in chosen) == 1
    xs2 = calibrate_k1.BLOCK_OF["xs2"]
    tbi_rev = next(ln for ln in calibrate_k1.LINES_OF["xs2"] if ln.line_id == "k1cal-xs2-tbi-rev")
    corners = [xs2.settings[j] for j in tbi_rev.members]
    assert all((s.signal, s.direction, s.weights, s.delay) == ("tbi", "rev", "q5", 0) for s in corners)
    assert {(s.L, s.H, s.U) for s in corners} == {(1, 1, 100), (1, 28, 100), (30, 1, 100), (30, 28, 100)}
    assert len(corners) == 4


def _expected_scopes() -> dict[tuple[str, str], list[str]]:
    funded = ["level", "level", "none", "none"]
    return {
        ("x1", "independent"): ["level"] * 8,
        ("x1", "stressed"): ["gross"] * 6 + ["level"] * 2,
        ("x1", "drifting"): ["notRun"] * 6 + ["level"] * 2,
        ("c1m-A", "independent"): ["level"] * 18,
        ("c1m-A", "stressed"): ["level"] * 8 + ["gross"] * 2 + ["level"] * 8,
        ("c1m-B0", "independent"): funded,
        ("c1m-B0", "stressed"): funded,
        ("c1m-B1", "independent"): funded,
        ("c1m-B1", "stressed"): funded,
        ("xs2", "independent"): ["level"] * 6,
        ("xs2", "stressed"): ["gross"] * 4 + ["level"] * 2,
    }


def test_07_scope_table() -> None:
    expected = _expected_scopes()
    seen = 0
    for name in calibrate_k1.BLOCKS:
        for kind in calibrate_k1.BLOCK_OF[name].kinds:
            got = [calibrate_k1.scope_of(ln, kind) for ln in calibrate_k1.LINES_OF[name]]
            assert got == expected[(name, kind)], (name, kind)
            seen += 1
    assert seen == len(expected) == 11
    with pytest.raises(ValueError):
        calibrate_k1.scope_of(calibrate_k1.LINES_OF["xs2"][0], "drifting")
    with pytest.raises(ValueError):
        calibrate_k1.scope_of(calibrate_k1.LINES_OF["c1m-A"][0], "drifting")
    with pytest.raises(ValueError):
        calibrate_k1.scope_of(calibrate_k1.LINES_OF["x1"][0], "other")


def test_08_line_kinds_per_part() -> None:
    def line_kinds(scope: str) -> dict[str, int]:
        counts: Counter[str] = Counter()
        for name in calibrate_k1.BLOCKS:
            block = calibrate_k1.BLOCK_OF[name]
            for ln in calibrate_k1.LINES_OF[name]:
                for kind in block.kinds:
                    if calibrate_k1.scope_of(ln, kind) == scope:
                        counts[block.part] += 1
        return dict(counts)

    assert line_kinds("level") == {"x1": 12, "c1m": 42, "xs2": 8}
    assert line_kinds("gross") == {"x1": 6, "c1m": 2, "xs2": 4}


# The table of checks


def test_09_check_counts() -> None:
    table = {
        "x1": {"level": 96, "joint": 12, "grossJoint": 6, "meanT": 12, "noFigure": 36},
        "c1m": {"level": 336, "joint": 42, "grossJoint": 2, "meanT": 4, "noFigure": 104},
        "xs2": {"level": 64, "joint": 8, "grossJoint": 4, "meanT": 8, "noFigure": 24},
    }
    assert len(calibrate_k1.CHECKS) == 758 == calibrate_k1.N_CHECKS
    seen = Counter((c.part, c.check) for c in calibrate_k1.CHECKS)
    for part, row in table.items():
        for check, count in row.items():
            assert seen[(part, check)] == count, (part, check)
            assert calibrate_k1.CHECK_COUNTS[part][check] == count
    assert sum(sum(row.values()) for row in table.values()) == 758
    assert sum(seen.values()) == 758


def test_10_check_order_and_content() -> None:
    first = calibrate_k1.CHECKS[:5]
    assert all(
        (c.part, c.block, c.kind, c.shape, c.line_id) == ("x1", "x1", "independent", "explore", "k1cal-x1-ret-mom")
        for c in first
    )
    assert [(c.check, c.null, c.level) for c in first] == [
        ("level", "bootstrap", 0.01),
        ("level", "bootstrap", 0.05),
        ("level", "sign", 0.01),
        ("level", "sign", 0.05),
        ("noFigure", None, None),
    ]
    for c in calibrate_k1.CHECKS:
        ln = calibrate_k1.LINES_OF[c.block][c.line_index]
        assert ln.line_id == c.line_id
        scope = calibrate_k1.scope_of(ln, c.kind)
        assert scope != "notRun"
        if c.check in ("joint", "grossJoint"):
            assert c.shape == "sealed"
        if c.check in ("level", "joint"):
            assert scope == "level"
        if c.check in ("grossJoint", "meanT"):
            assert scope == "gross"
        if c.check == "level":
            assert c.bound == {0.01: 74, 0.05: 285}[c.level]
            assert c.null in ("bootstrap", "sign")
        elif c.check == "joint":
            assert (c.bound, c.level, c.null) == (51, 0.01, None)
        elif c.check == "grossJoint":
            assert (c.bound, c.level, c.null) == (90, 0.01, None)
        elif c.check == "meanT":
            assert (c.bound, c.level, c.null) == (0.40, None, None)
        else:
            assert (c.check, c.bound, c.level, c.null) == ("noFigure", 300, None, None)
    assert not any(c.check in ("joint", "grossJoint") and c.shape == "explore" for c in calibrate_k1.CHECKS)
    # every run line has one noFigure check per kind and shape, and no line of scope none has a level check
    runs = sum(
        1
        for name in calibrate_k1.BLOCKS
        for kind in calibrate_k1.BLOCK_OF[name].kinds
        for ln in calibrate_k1.LINES_OF[name]
        if calibrate_k1.scope_of(ln, kind) != "notRun"
    )
    assert sum(c.check == "noFigure" for c in calibrate_k1.CHECKS) == runs * 2
    none_ids = {
        ln.line_id for name in ("c1m-B0", "c1m-B1") for ln in calibrate_k1.LINES_OF[name] if ln.signal == "fdelta"
    }
    assert len(none_ids) == 4
    assert not any(c.line_id in none_ids and c.check != "noFigure" for c in calibrate_k1.CHECKS)
    # the whole table, rebuilt row by row from the order rules of section 5.4 of the brief
    rebuilt: list[tuple[Any, ...]] = []
    for name in calibrate_k1.BLOCKS:
        block = calibrate_k1.BLOCK_OF[name]
        for kind in block.kinds:
            for shape in ("explore", "sealed"):
                for index, ln in enumerate(calibrate_k1.LINES_OF[name]):
                    scope = calibrate_k1.scope_of(ln, kind)
                    if scope == "notRun":
                        continue
                    rows: list[tuple[Any, ...]] = []
                    if scope == "level":
                        for null in ("bootstrap", "sign"):
                            rows += [("level", null, 0.01, 74), ("level", null, 0.05, 285)]
                        if shape == "sealed":
                            rows.append(("joint", None, 0.01, 51))
                    elif scope == "gross":
                        if shape == "sealed":
                            rows.append(("grossJoint", None, 0.01, 90))
                        rows.append(("meanT", None, None, 0.40))
                    rows.append(("noFigure", None, None, 300))
                    rebuilt += [(block.part, name, kind, shape, index, ln.line_id, *row) for row in rows]
    table = [
        (c.part, c.block, c.kind, c.shape, c.line_index, c.line_id, c.check, c.null, c.level, c.bound)
        for c in calibrate_k1.CHECKS
    ]
    assert table == rebuilt


def test_11_design() -> None:
    d = calibrate_k1.design()
    text = synth.canonical_json(d)
    assert json.loads(text)["study"] == calibrate_k1.STUDY
    assert d["designTexts"]["x1"] == list(calibrate_k1.DESIGN_TEXTS["x1"])
    assert d["designTexts"]["xs2"][1] == "dedb5b46cac716a985d77ac431077e4f457d0dd3fbbccac675ff57019d6944b9"
    assert d["sourceDesigns"] == {
        "synth": synth.design_hash(),
        "x1": calibrate_x1.design_hash(),
        "c1m": calibrate_c1m.design_hash(),
        "xs2": calibrate_xs2.design_hash(),
    }
    assert sum(len(b["lines"]) for b in d["blocks"]) == 40
    assert [b["name"] for b in d["blocks"]] == list(calibrate_k1.BLOCKS)
    assert d["checks"]["total"] == 758
    assert d["checks"]["counts"] == {
        "x1": {"level": 96, "joint": 12, "grossJoint": 6, "meanT": 12, "noFigure": 36},
        "c1m": {"level": 336, "joint": 42, "grossJoint": 2, "meanT": 4, "noFigure": 104},
        "xs2": {"level": 64, "joint": 8, "grossJoint": 4, "meanT": 8, "noFigure": 24},
    }
    assert d["designTexts"]["c1m"] == list(calibrate_k1.DESIGN_TEXTS["c1m"])
    assert d["drawOrder"] == list(calibrate_k1.DRAW_ORDER)
    assert d["rulings"] == list(calibrate_k1.RULINGS)
    assert d["lines"] == {"0.01": 74, "0.05": 285}
    assert (d["jointLine"], d["grossJointLine"], d["meanTBound"], d["noFigureLine"]) == (51, 90, 0.40, 300)
    assert (d["registeredPanels"], d["trialPanels"], d["meanBlock"], d["minStatDays"]) == (3000, 500, 5.0, 30)
    scopes = _expected_scopes()
    for row in d["blocks"]:
        block = calibrate_k1.BLOCK_OF[row["name"]]
        lines = calibrate_k1.LINES_OF[row["name"]]
        assert row["part"] == block.part
        assert row["kinds"] == list(block.kinds)
        assert row["nullKey"] == list(block.null_key)
        assert row["hasArm"] is block.has_arm
        assert row["settings"] == [s.setting_id for s in block.settings]
        assert [ln["id"] for ln in row["lines"]] == [ln.line_id for ln in lines]
        for i, ln in enumerate(row["lines"]):
            assert ln["members"] == list(lines[i].members)
            assert ln["n"] == len(ln["members"])
            assert ln["scope"] == {kind: scopes[(row["name"], kind)][i] for kind in block.kinds}
    assert d["draws"] == 500
    assert d["seeds"]["timing"] == k1_seeds.CALIBRATION_TIMING_SEED
    assert d["seeds"]["registered"]["x1"] == k1_seeds.CALIBRATION_SEED_X1
    assert d["seeds"]["trial"]["xs2"] == k1_seeds.TRIAL_SEED_XS2
    assert d["rulings"][0].startswith("99") and len(d["rulings"]) == 9
    # The three pinned design hashes of the component calibrations. If one differs, stop and report it: never change
    # a pinned value.
    assert calibrate_xs2.design_hash() == "51e48e8057b6795b55be11c2a2bc828f754de92b846dfaae6b57f7a3b9118eab"
    assert calibrate_c1m.design_hash() == "fe09349337d2901bf2214ad219d898e12360af8821f883b3228037bce8814f0b"
    assert calibrate_x1.design_hash() == "cff36d01ddfc3bda5ce55060b98731f30de796783baa1d3010ebd0678acca9ae"


def test_12_design_hash() -> None:
    h = calibrate_k1.design_hash()
    assert re.fullmatch(r"[0-9a-f]{64}", h)
    assert h == calibrate_k1.design_hash()
    assert calibrate_k1.design_hash(20) != h
    with pytest.raises(ValueError):
        calibrate_k1.design(0)


# The shared machinery


def test_13_own_book_equals_twin_cell_book(ctx0: SimpleNamespace) -> None:
    cell = book.Cell("ret", 1, 0, "mom", 1, 100, "q5", 1)
    score = book.signal(ctx0.panel, "ret", 1, 0)
    args = (ctx0.panel, ctx0.returns, ctx0.last_bar, score, ctx0.rank, ctx0.cost, ctx0.rate_open, ctx0.rate_intraday)
    own = calibrate_k1.own_book(*args, cell=cell)
    expected, _ = book.twin_books(*args, cell=cell)
    assert np.any(own.gross != 0.0)
    for name in ("gross", "cost", "funding", "W"):
        assert np.array_equal(getattr(own, name), getattr(expected, name)), name
    with pytest.raises(ValueError):
        calibrate_k1.own_book(*args, cell=dataclasses.replace(cell, direction="rev"))


def _four_lines(block: calibrate_k1.BlockSeries) -> list[k1_rules.Line]:
    lines = [
        _x1_line(block, 0),
        _x1_line(block, 1, start=SEALED_JUDGE_FROM + 40),
        _x1_line(block, 2, start=SEALED_JUDGE_FROM + 100),
        _x1_line(block, 3),
    ]
    # In the sealed shape every series very likely starts on `judge_from`, so only the explicit starts give three
    # distinct lengths.
    assert len({len(line.tested_net) for line in lines if line.tested_net is not None}) >= 3
    return lines


def test_14_run_line_nulls_ties_to_xs2(block_0: calibrate_k1.BlockSeries) -> None:
    lines = _four_lines(block_0)
    days = block_0.panel_days
    ours = calibrate_k1.run_line_nulls(days, lines, DRAWS, np.random.default_rng([20261201, 7]))
    theirs = calibrate_xs2.run_nulls(days, lines, DRAWS, np.random.default_rng([20261201, 7]))  # type: ignore[arg-type]
    for a, b in zip(ours, theirs, strict=True):
        np.testing.assert_array_equal(a, b)
    assert np.isfinite(ours[0]).sum() >= 2
    # a None entry and an entry with no tested arrays are skipped and draw nothing
    no_tested = dataclasses.replace(lines[0], tested_gross=None, tested_funding=None, tested_net=None)
    mixed = [lines[0], None, no_tested, lines[1], lines[2], lines[3]]
    extra = calibrate_k1.run_line_nulls(days, mixed, DRAWS, np.random.default_rng([20261201, 7]))
    for a, b in zip(ours, extra, strict=True):
        assert np.isnan(b[[1, 2]]).all()
        np.testing.assert_array_equal(b[[0, 3, 4, 5]], a)


def test_15_run_line_nulls_draw_order(block_0: calibrate_k1.BlockSeries) -> None:
    lines = _four_lines(block_0)
    days = block_0.panel_days
    got_boot, got_sign, got_stat = calibrate_k1.run_line_nulls(days, lines, DRAWS, np.random.default_rng([20261201, 7]))
    rng = np.random.default_rng([20261201, 7])
    all_blocks = book.sign_blocks(days)
    first = int(all_blocks[0])
    n_blocks = int(all_blocks[-1]) - first + 1
    signs = np.where(rng.random((DRAWS, n_blocks)) < 0.5, -1.0, 1.0)
    lengths = sorted({len(line.tested_net) for line in lines})
    indices = {
        length: book.bootstrap_indices_fast(length, DRAWS, rng, mean_block=calibrate_k1.MEAN_BLOCK)
        for length in lengths
    }
    want_boot, want_sign, want_stat = (np.full(len(lines), np.nan) for _ in range(3))
    for j, line in enumerate(lines):
        p_b, t_obs = book.bootstrap_p(line.tested_net, indices[len(line.tested_net)])
        if np.isnan(t_obs):
            continue
        blocks = all_blocks[line.start :] - first
        p_s, _ = book.sign_flip_p(line.tested_gross, line.cost, line.tested_funding, blocks, signs)
        want_boot[j], want_sign[j], want_stat[j] = p_b, p_s, t_obs
    np.testing.assert_array_equal(got_boot, want_boot)
    np.testing.assert_array_equal(got_sign, want_sign)
    np.testing.assert_array_equal(got_stat, want_stat)
    assert np.isfinite(got_stat).all()


def test_16_family_components() -> None:
    short = _series(1, 29)
    constant = _series(2, 40, constant=True)
    good = _series(3, 40)
    no_tested = _series(4, 40, tested=False)
    out = calibrate_k1.family_components([short, constant, good, no_tested], [0, 1, 2, 3])
    assert out[0] is None and out[1] is None and out[3] is None
    comp = out[2]
    assert comp is not None
    assert comp.start == good.start
    for name in ("gross", "cost", "funding", "net_ex_funding", "net", "tested_gross", "tested_net"):
        assert getattr(comp, name) is getattr(good, name), name
    # members select by index and keep the declared order, one entry per member
    again = calibrate_k1.family_components([short, constant, good, no_tested], [2, 0, 2])
    assert [c is None for c in again] == [False, True, False]
    with pytest.raises(CalibrationError):
        calibrate_k1.family_components([good, None], [0, 1])


def test_17_arm_components() -> None:
    short = _series(5, 29, tested=False)
    exact = _series(6, 30, tested=False)
    flat = dataclasses.replace(_series(7, 30, tested=False), net=np.full(30, 0.002))
    out = calibrate_k1.arm_components([short, exact, flat], [0, 1, 2])
    assert out[0] is None
    assert out[1] is not None and out[1].tested_gross is None and out[1].tested_net is None
    assert out[1].gross is exact.gross
    # only the length is tested: a constant net of 30 days is a component
    assert out[2] is not None
    with pytest.raises(CalibrationError):
        calibrate_k1.arm_components([exact, None], [0, 1])


# The X1 block


def test_18_x1_block_ties_to_calibrate_x1(
    block_0: calibrate_k1.BlockSeries, combo_0: tuple[np.ndarray, np.ndarray, np.ndarray]
) -> None:
    assert (block_0.block, block_0.kind) == ("x1", "independent")
    assert len(block_0.series) == 94 and all(s is not None for s in block_0.series)
    assert block_0.arm_series is not None
    assert len(block_0.arm_series) == 94 and all(s is not None for s in block_0.arm_series)
    assert len(block_0.panel_days) == 1189
    positions = [calibrate_x1.SETTINGS.index(s) for s in X1.settings]
    expected = combo_0[2][positions]
    actual = np.array([book.t_stat(s.tested_net) for s in block_0.series])  # type: ignore[union-attr]
    assert np.isfinite(actual).sum() > 50
    np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-12, equal_nan=True)


def test_19_mirror_in_the_block(block_0: calibrate_k1.BlockSeries) -> None:
    j_mom = _setting_index("high", 30, 28, 30, "q5", "mom")
    j_rev = _setting_index("high", 30, 28, 30, "q5", "rev")
    mom, rev = block_0.series[j_mom], block_0.series[j_rev]
    assert mom is not None and rev is not None
    assert mom.start == rev.start
    assert np.array_equal(rev.gross, -mom.gross)
    assert np.array_equal(rev.tested_gross, -mom.tested_gross)  # type: ignore[arg-type]
    assert np.array_equal(rev.cost, mom.cost)
    assert np.any(mom.gross != 0.0)


def test_20_arm_series_is_the_delay_1_cell_book(block_0: calibrate_k1.BlockSeries, ctx0: SimpleNamespace) -> None:
    cell = book.Cell("ret", 1, 0, "mom", 1, 100, "q5", 1)
    score = book.signal(ctx0.panel, "ret", 1, 0)
    cell_book, _ = book.twin_books(
        ctx0.panel,
        ctx0.returns,
        ctx0.last_bar,
        score,
        ctx0.rank,
        ctx0.cost,
        ctx0.rate_open,
        ctx0.rate_intraday,
        cell=cell,
    )
    expected = book.build_series(cell_book, (), judge_from=ctx0.sp.judge_from)
    assert block_0.arm_series is not None
    j_mom = _setting_index("ret", 1, 1, 100, "q5", "mom")
    j_rev = _setting_index("ret", 1, 1, 100, "q5", "rev")
    arm_mom, arm_rev = block_0.arm_series[j_mom], block_0.arm_series[j_rev]
    assert arm_mom is not None and arm_rev is not None
    _assert_series_equal(arm_mom, expected)
    assert arm_mom.tested_net is None
    assert np.array_equal(arm_rev.gross, -expected.gross)
    assert np.array_equal(arm_rev.cost, expected.cost)
    assert np.any(expected.gross != 0.0)


def test_20b_the_arm_restricts_a_long_lookback_score(block_0: calibrate_k1.BlockSeries, ctx0: SimpleNamespace) -> None:
    """The arm of `high`, L 180, H 28, U 100 is the delay-1 cell book on the restricted score. Its stale lag is 210
    days, so the restriction removes every coin for its first 210 scored days, which for the coins listed after day 520
    lies in the judged span. The test first asserts that the restriction changes the score and the judged book on this
    panel, so it cannot pass with an unrestricted score (test 20's cell, with lags of 4 to 6 days, cannot tell)."""
    cell = book.Cell("high", 180, 0, "mom", 28, 100, "q5", 1)
    assert book.stale_lags(cell) == (210,)
    score = book.signal(ctx0.panel, "high", 180, 0)
    args = (ctx0.panel, ctx0.returns, ctx0.last_bar, score, ctx0.rank, ctx0.cost, ctx0.rate_open, ctx0.rate_intraday)
    cell_book, twins = book.twin_books(*args, cell=cell)
    assert len(twins) == 1
    expected = book.build_series(cell_book, (), judge_from=ctx0.sp.judge_from)
    assert expected.gross.size > 0 and np.any(expected.gross != 0.0)
    # the restriction is not a no-op on this input: not on the score, and not on the judged book
    fresh = book.restrict(score, book.stale_lags(cell))
    assert not np.array_equal(fresh, score, equal_nan=True)
    loose_book = book.run_book(*args, H=cell.H, U=cell.U, weights=cell.weights, delay=cell.delay)
    loose = book.build_series(loose_book, (), judge_from=ctx0.sp.judge_from)
    assert not (loose.start == expected.start and np.array_equal(loose.gross, expected.gross))
    # the arm of the block, mom and its mirror
    assert block_0.arm_series is not None
    j_mom = _setting_index("high", 180, 28, 100, "q5", "mom")
    j_rev = _setting_index("high", 180, 28, 100, "q5", "rev")
    arm_mom, arm_rev = block_0.arm_series[j_mom], block_0.arm_series[j_rev]
    assert arm_mom is not None and arm_rev is not None
    _assert_series_equal(arm_mom, expected)
    assert arm_mom.tested_net is None
    assert arm_rev.start == expected.start
    assert np.array_equal(arm_rev.gross, -expected.gross)
    assert np.array_equal(arm_rev.cost, expected.cost)
    # own_book alone
    own = calibrate_k1.own_book(*args, cell=cell)
    for name in ("gross", "cost", "funding", "W"):
        assert np.array_equal(getattr(own, name), getattr(cell_book, name)), name


def test_21_drifting_block(
    block_2: calibrate_k1.BlockSeries, combo_2: tuple[np.ndarray, np.ndarray, np.ndarray]
) -> None:
    assert (block_2.block, block_2.kind) == ("x1", "drifting")
    assert block_2.arm_series is None
    placebo = [j for j, s in enumerate(X1.settings) if s.signal == "placebo"]
    assert len(placebo) == 16
    for j, s in enumerate(block_2.series):
        assert (s is not None) == (j in placebo), j
    positions = [calibrate_x1.SETTINGS.index(X1.settings[j]) for j in placebo]
    actual = np.array([book.t_stat(block_2.series[j].tested_net) for j in placebo])  # type: ignore[union-attr]
    assert np.isfinite(actual).all()
    np.testing.assert_allclose(actual, combo_2[2][positions], rtol=0, atol=1e-12, equal_nan=True)


def test_22_figures_of_the_independent_panel(
    block_0: calibrate_k1.BlockSeries, figures_0: calibrate_k1.BlockResult
) -> None:
    for name in RESULT_FIELDS:
        assert getattr(figures_0, name).shape == (8,), name
    assert figures_0.with_figure.dtype == np.int64 and figures_0.arm_with_figure.dtype == np.int64
    for i in range(8):
        members = calibrate_k1.LINES_OF["x1"][i].members
        line = _x1_line(block_0, i)
        n_figure = sum(k1_rules.figure_rule(block_0.series[j].tested_net) for j in members)  # type: ignore[union-attr]
        assert figures_0.with_figure[i] == line.with_figure == n_figure
        if n_figure == len(members):
            assert figures_0.with_figure[i] == calibrate_k1.LINES_OF["x1"][i].n
        np.testing.assert_allclose(figures_0.stat[i], book.t_stat(line.tested_net), rtol=0, atol=1e-12, equal_nan=True)
        assert figures_0.line_mean[i] == float(np.mean(line.net))
    assert np.isfinite(figures_0.stat).all()
    assert np.isfinite(figures_0.arm_mean).all()
    assert (figures_0.arm_with_figure > 0).all()
    for p in (figures_0.p_boot, figures_0.p_sign):
        assert ((p > 0.0) & (p <= 1.0)).all()
    # the arms and the nulls, rebuilt by the test from `k1_rules` and `run_line_nulls` with the block's null key
    arms = block_0.arm_series
    assert arms is not None
    lines = [_x1_line(block_0, i) for i in range(8)]
    for i, line in enumerate(lines):
        comps: list[k1_rules.Component | None] = []
        for j in calibrate_k1.LINES_OF["x1"][i].members:
            one = arms[j]
            assert one is not None
            comps.append(k1_rules.component_of_series(one) if len(one.net) >= 30 else None)
        arm = k1_rules.arm_line(comps, t_len=len(block_0.panel_days), line=line)
        assert arm is not None
        assert figures_0.arm_with_figure[i] == arm.with_figure
        assert figures_0.arm_mean[i] == float(np.mean(arm.net))
    p_boot, p_sign, stat = calibrate_k1.run_line_nulls(
        block_0.panel_days, lines, DRAWS, np.random.default_rng([20261201, 0, 1, 0, 2, 0, 0])
    )
    np.testing.assert_array_equal(figures_0.p_boot, p_boot)
    np.testing.assert_array_equal(figures_0.p_sign, p_sign)
    np.testing.assert_array_equal(figures_0.stat, stat)


def test_22b_a_member_without_figure_stays_in_the_divisor(block_0: calibrate_k1.BlockSeries) -> None:
    assert block_0.arm_series is not None
    t_len = len(block_0.panel_days)
    members = calibrate_k1.LINES_OF["x1"][0].members
    names = [f.name for f in dataclasses.fields(book.Series) if f.name != "start"]

    def tail(s: book.Series | None, days: int) -> book.Series:
        assert s is not None
        skip = t_len - days - s.start
        assert skip >= 0
        cut = {name: None if getattr(s, name) is None else getattr(s, name)[skip:] for name in names}
        return dataclasses.replace(s, start=t_len - days, **cut)

    series = list(block_0.series)
    arms = list(block_0.arm_series)
    series[members[0]] = tail(series[members[0]], 10)
    arms[members[1]] = tail(arms[members[1]], 29)
    hand = calibrate_k1.BlockSeries(
        block="x1", kind="independent", panel_days=block_0.panel_days, series=tuple(series), arm_series=tuple(arms)
    )
    got = calibrate_k1.block_figures(hand, DRAWS, np.random.default_rng([20261201, 9]))
    n = calibrate_k1.LINES_OF["x1"][0].n
    with_figure = 0
    arm_with_figure = 0
    for j in members:
        one, arm_one = series[j], arms[j]
        assert one is not None
        assert arm_one is not None
        with_figure += k1_rules.figure_rule(one.tested_net)
        arm_with_figure += len(arm_one.net) >= 30
    assert with_figure < n
    assert arm_with_figure < n
    assert got.with_figure[0] == with_figure
    assert got.arm_with_figure[0] == arm_with_figure
    line = _x1_line(hand, 0)
    assert line.n == n == 13
    assert got.line_mean[0] == float(np.mean(line.net))
    np.testing.assert_allclose(got.stat[0], book.t_stat(line.tested_net), rtol=0, atol=1e-12)


def test_23_figures_of_the_drifting_panel(figures_2: calibrate_k1.BlockResult) -> None:
    for name in ("p_boot", "p_sign", "stat", "line_mean", "arm_mean"):
        assert np.isnan(getattr(figures_2, name)[:6]).all(), name
    assert (figures_2.with_figure[:6] == 0).all() and (figures_2.arm_with_figure[:6] == 0).all()
    assert np.isfinite(figures_2.stat[6:]).all()
    assert np.isfinite(figures_2.line_mean[6:]).all()
    assert np.isnan(figures_2.arm_mean[6:]).all()
    assert (figures_2.arm_with_figure[6:] == 0).all()
    assert (figures_2.with_figure[6:] == 8).all()


def test_24_family_t_is_not_the_mean_of_member_t(block_0: calibrate_k1.BlockSeries) -> None:
    members = calibrate_k1.LINES_OF["x1"][0].members
    member_t = [book.t_stat(block_0.series[j].tested_net) for j in members]  # type: ignore[union-attr]
    assert np.isfinite(member_t).all()
    family_t = book.t_stat(_x1_line(block_0, 0).tested_net)  # type: ignore[arg-type]
    assert abs(family_t - float(np.mean(member_t))) > 1e-6


def test_25_panel_x1_determinism_and_null_keys(
    block_0: calibrate_k1.BlockSeries,
    figures_0: calibrate_k1.BlockResult,
    figures_2: calibrate_k1.BlockResult,
) -> None:
    # Determinism is met by the equality of two independent builds of the same panel (the fixtures against the panel
    # function), so the panel function runs three times in all.
    p0 = calibrate_k1.panel_x1(T, 0, 1, 0, DRAWS)
    p2 = calibrate_k1.panel_x1(T, 2, 1, 0, DRAWS)
    p1 = calibrate_k1.panel_x1(T, 0, 1, 1, DRAWS)
    _assert_same_result(p0, figures_0)
    _assert_same_result(p2, figures_2)
    assert not np.array_equal(p0.stat, p1.stat, equal_nan=True)
    other_key = calibrate_k1.block_figures(block_0, DRAWS, np.random.default_rng([20261201, 0, 1, 0, 2, 1, 0]))
    other_shape = calibrate_k1.block_figures(block_0, DRAWS, np.random.default_rng([20261201, 0, 0, 0, 2, 0, 0]))
    for other in (other_key, other_shape):
        same = np.array_equal(other.p_boot, p0.p_boot, equal_nan=True) and np.array_equal(
            other.p_sign, p0.p_sign, equal_nan=True
        )
        assert not same
        np.testing.assert_array_equal(other.stat, p0.stat)


def test_25b_the_x1_functions_ask_for_the_x1_seed(
    monkeypatch: pytest.MonkeyPatch, block_0: calibrate_k1.BlockSeries
) -> None:
    # Every part's test seed is 20261201, so a part mix-up is invisible in the figures: record the part asked for.
    asked: list[str] = []
    real_seed_of = calibrate_k1.seed_of

    def recording_seed_of(part: str, purpose: Purpose) -> int:
        asked.append(part)
        return real_seed_of(part, purpose)

    class StopBuildError(Exception):
        pass

    def stop(*args: object) -> None:
        raise StopBuildError

    monkeypatch.setattr(calibrate_k1, "seed_of", recording_seed_of)
    monkeypatch.setattr(calibrate_k1, "_main_generator", stop)
    with pytest.raises(StopBuildError):
        calibrate_k1.x1_block_series(T, 0, 1, 0)
    assert asked == ["x1"]
    asked.clear()
    monkeypatch.setattr(calibrate_k1, "x1_block_series", lambda *args: block_0)
    monkeypatch.setattr(calibrate_k1, "_null_generator", stop)
    with pytest.raises(StopBuildError):
        calibrate_k1.panel_x1(T, 0, 1, 0, DRAWS)
    assert asked == ["x1"]


def test_26_panel_x1_refusals() -> None:
    with pytest.raises(ValueError):
        calibrate_k1.panel_x1(T, 0, 1, 0, 0)
    with pytest.raises(ValueError):
        calibrate_k1.panel_x1(T, 3, 1, 0, DRAWS)
    with pytest.raises(ValueError):
        calibrate_k1.panel_x1(T, 0, 2, 0, DRAWS)
    with pytest.raises(ValueError):
        calibrate_k1.panel_x1(T, 0, 1, -1, DRAWS)
    with pytest.raises(ValueError):
        calibrate_k1.panel_x1(T, True, 1, 0, DRAWS)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        calibrate_k1.panel_x1(T, 0, 1, 0, True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        calibrate_k1.panel_x1("test", 0, 1, 0, DRAWS)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        calibrate_k1.x1_block_series(T, 0, 1, np.int64(0))  # type: ignore[arg-type]


def test_26b_block_figures_refuses_a_wrong_arm(block_0: calibrate_k1.BlockSeries) -> None:
    rng = np.random.default_rng([20261201, 8])
    assert block_0.arm_series is not None
    short = dataclasses.replace(block_0, arm_series=block_0.arm_series[:-1])
    with pytest.raises(ValueError, match="arm series"):
        calibrate_k1.block_figures(short, DRAWS, rng)
    # a block without an arm is never given arm series, whatever their length
    n_funded = len(calibrate_k1.BLOCK_OF["c1m-B0"].settings)
    funded = dataclasses.replace(
        block_0, block="c1m-B0", series=block_0.series[:n_funded], arm_series=block_0.arm_series[:n_funded]
    )
    with pytest.raises(ValueError, match="arm series"):
        calibrate_k1.block_figures(funded, DRAWS, rng)
    # nothing was drawn by either refusal
    assert np.array_equal(rng.random(4), np.random.default_rng([20261201, 8]).random(4))


def test_27_arm_sign_differs() -> None:
    line = np.array([0.1, 0.1, np.nan, 0.1, 0.0, -0.3])
    arm = np.array([-0.2, 0.2, 0.3, np.nan, -0.5, -0.1])
    got = calibrate_k1.arm_sign_differs(line, arm)
    assert got.tolist() == [True, False, False, False, False, False]
    assert bool(calibrate_k1.arm_sign_differs(0.1, -0.2)) is True
    # an infinite mean is not finite
    assert bool(calibrate_k1.arm_sign_differs(np.inf, -0.2)) is False
    assert bool(calibrate_k1.arm_sign_differs(0.1, -np.inf)) is False


# Counts, lines and the verdict


def test_28_summarize_block_and_check_value() -> None:
    p_boot = np.full((4, 6, 6), 0.5)
    p_sign = np.full((4, 6, 6), 0.5)
    stat = np.full((4, 6, 6), 2.0)
    p_boot[1, 0:3, 0] = 0.005
    p_boot[1, 3, 0] = 0.04
    p_sign[1, 1:3, 0] = 0.005
    p_sign[1, 3:5, 0] = 0.03
    p_boot[3, 0:2, 0] = 0.005
    p_sign[3, 0:2, 0] = 0.005
    stat[3, :, 0] = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    stat[3, 5, 1] = np.nan
    summary = calibrate_k1.summarize_block("xs2", p_boot, p_sign, stat)
    summaries = {"xs2": summary}
    line = "k1cal-xs2-tbi-mom"

    def value(check: calibrate_k1.Check) -> float | int:
        return calibrate_k1.check_value(check, summaries)

    assert value(_find("xs2", "independent", "sealed", line, "level", "bootstrap", 0.01)) == 3
    assert value(_find("xs2", "independent", "sealed", line, "level", "bootstrap", 0.05)) == 4
    assert value(_find("xs2", "independent", "sealed", line, "level", "sign", 0.01)) == 2
    assert value(_find("xs2", "independent", "sealed", line, "level", "sign", 0.05)) == 4
    assert value(_find("xs2", "independent", "sealed", line, "joint", None, 0.01)) == 2
    assert value(_find("xs2", "independent", "sealed", line, "noFigure")) == 0
    assert value(_find("xs2", "stressed", "sealed", line, "grossJoint", None, 0.01)) == 2
    assert value(_find("xs2", "stressed", "sealed", line, "meanT")) == 3.5
    assert value(_find("xs2", "stressed", "sealed", "k1cal-xs2-tbi-rev", "noFigure")) == 1
    assert value(_find("xs2", "stressed", "sealed", "k1cal-xs2-tbi-rev", "meanT")) == 2.0
    assert summary["panels"] == 6 and summary["combos"] == 4
    with pytest.raises(ValueError):
        calibrate_k1.summarize_block("xs2", p_boot[:3], p_sign[:3], stat[:3])
    with pytest.raises(ValueError):
        calibrate_k1.summarize_block("x1", p_boot, p_sign, stat)
    with pytest.raises(ValueError):
        calibrate_k1.summarize_block("xs2", p_boot[0], p_sign[0], stat[0])
    with pytest.raises(ValueError):
        calibrate_k1.summarize_block("other", p_boot, p_sign, stat)


_CASES: list[tuple[str, dict[str, Any], dict[str, Any]]] = [
    (
        "level bootstrap 0.01",
        {"combo": 0, "field": "counts", "null": "bootstrap", "level": 0.01, "value": 75},
        {
            "kind": "independent",
            "shape": "explore",
            "check": "level",
            "line": 74,
            "count": 75,
            "null": "studentized-block-bootstrap",
            "level": 0.01,
            "noFigure": 0,
            "reasons": ["count above the line"],
        },
    ),
    (
        "level sign 0.05",
        {"combo": 1, "field": "counts", "null": "sign", "level": 0.05, "value": 286},
        {
            "kind": "independent",
            "shape": "sealed",
            "check": "level",
            "line": 285,
            "count": 286,
            "null": "book-sign-flip",
            "level": 0.05,
            "noFigure": 0,
            "reasons": ["count above the line"],
        },
    ),
    (
        "joint",
        {"combo": 1, "field": "bothAt001", "value": 52},
        {
            "kind": "independent",
            "shape": "sealed",
            "check": "joint",
            "line": 51,
            "count": 52,
            "null": "both nulls",
            "level": 0.01,
            "noFigure": 0,
            "reasons": ["count above the line"],
        },
    ),
    (
        "gross joint",
        {"combo": 3, "field": "bothAt001", "value": 91},
        {
            "kind": "stressed",
            "shape": "sealed",
            "check": "grossJoint",
            "line": 90,
            "count": 91,
            "null": "both nulls",
            "level": 0.01,
            "noFigure": 0,
            "reasons": ["joint above the gross line"],
        },
    ),
    (
        "mean t",
        {"combo": 3, "field": "statMean", "value": 0.41},
        {
            "kind": "stressed",
            "shape": "sealed",
            "check": "meanT",
            "line": 0.40,
            "count": 0.41,
            "null": "mean tested t",
            "level": None,
            "noFigure": 0,
            "reasons": ["mean t above the bound"],
        },
    ),
    (
        "mean t negative",
        {"combo": 3, "field": "statMean", "value": -0.41},
        {
            "kind": "stressed",
            "shape": "sealed",
            "check": "meanT",
            "line": 0.40,
            "count": -0.41,
            "null": "mean tested t",
            "level": None,
            "noFigure": 0,
            "reasons": ["mean t above the bound"],
        },
    ),
    (
        "mean t not a number",
        {"combo": 3, "field": "statMean", "value": float("nan")},
        {
            "kind": "stressed",
            "shape": "sealed",
            "check": "meanT",
            "line": 0.40,
            "count": None,
            "null": "mean tested t",
            "level": None,
            "noFigure": 0,
            "reasons": ["mean t above the bound"],
        },
    ),
    (
        "no figure",
        {"combo": 1, "field": "noFigure", "value": 301},
        {
            "kind": "independent",
            "shape": "sealed",
            "check": "noFigure",
            "line": 300,
            "count": 301,
            "null": "no figure",
            "level": None,
            "noFigure": 301,
            "reasons": ["no figure above the line"],
        },
    ),
]


@pytest.mark.parametrize(("name", "change", "want"), _CASES, ids=[c[0] for c in _CASES])
def test_29_each_failure_makes_one_entry(
    baseline_3000: dict[str, dict[str, Any]], name: str, change: dict[str, Any], want: dict[str, Any]
) -> None:
    assert calibrate_k1.checks_above_lines(baseline_3000) == []
    assert calibrate_k1.verdict_of([]) == "PASS"
    summaries = copy.deepcopy(baseline_3000)
    _put(
        summaries,
        "xs2",
        change["combo"],
        0,
        change["field"],
        change["value"],
        null=change.get("null"),
        level=change.get("level"),
    )
    entries = calibrate_k1.checks_above_lines(summaries)
    assert len(entries) == 1, name
    entry = entries[0]
    assert (entry["part"], entry["block"], entry["calLine"]) == ("xs2", "xs2", "k1cal-xs2-tbi-mom")
    for key, expected in want.items():
        assert entry[key] == expected, (name, key)
    assert isinstance(entry["reasons"], list) and len(entry["reasons"]) == 1
    assert "scaled" not in entry["reasons"][0]
    assert calibrate_k1.verdict_of(entries) == "FAIL"
    assert calibrate_k1.failed_checks(summaries) == entries


def test_29b_counts_exactly_on_the_lines_make_no_entry(baseline_3000: dict[str, dict[str, Any]]) -> None:
    summaries = copy.deepcopy(baseline_3000)
    _put(summaries, "xs2", 0, 0, "counts", 74, null="bootstrap", level=0.01)
    _put(summaries, "xs2", 1, 0, "counts", 285, null="sign", level=0.05)
    _put(summaries, "xs2", 1, 0, "bothAt001", 51)
    _put(summaries, "xs2", 3, 0, "bothAt001", 90)
    _put(summaries, "xs2", 3, 0, "statMean", 0.40)
    _put(summaries, "xs2", 1, 0, "noFigure", 300)
    assert calibrate_k1.checks_above_lines(summaries) == []
    assert calibrate_k1.verdict_of(calibrate_k1.failed_checks(summaries)) == "PASS"


def test_30_scope_is_honoured(baseline_3000: dict[str, dict[str, Any]]) -> None:
    summaries = copy.deepcopy(baseline_3000)
    # a level count on a gross line (xs2 stressed sealed, line 0)
    _put(summaries, "xs2", 3, 0, "counts", 2000, null="bootstrap", level=0.01)
    _put(summaries, "xs2", 3, 0, "counts", 2000, null="sign", level=0.05)
    # level counts on an fdelta line of a funded block, in both kinds
    for combo in (0, 1, 2, 3):
        _put(summaries, "c1m-B0", combo, 2, "counts", 2000, null="bootstrap", level=0.01)
        _put(summaries, "c1m-B1", combo, 3, "counts", 2000, null="sign", level=0.05)
        _put(summaries, "c1m-B1", combo, 3, "bothAt001", 2000)
    # a real X1 line in kind drifting (combos 4 and 5), with every count at its largest
    for combo in (4, 5):
        _put(summaries, "x1", combo, 0, "counts", 2000, null="bootstrap", level=0.01)
        _put(summaries, "x1", combo, 0, "bothAt001", 2000)
        _put(summaries, "x1", combo, 0, "noFigure", 3000)
        _put(summaries, "x1", combo, 0, "statMean", 5.0)
    # a joint count in the explore shape, independent and stressed
    _put(summaries, "xs2", 0, 0, "bothAt001", 2000)
    _put(summaries, "xs2", 2, 0, "bothAt001", 2000)
    assert calibrate_k1.checks_above_lines(summaries) == []
    # the same count on a line that is checked does fail, so the test can fail
    _put(summaries, "c1m-B0", 1, 0, "counts", 2000, null="bootstrap", level=0.01)
    assert len(calibrate_k1.checks_above_lines(summaries)) == 1


def test_31_scaled_lines(baseline_3000: dict[str, dict[str, Any]], baseline_500: dict[str, dict[str, Any]]) -> None:
    assert calibrate_x1.scaled_line(74, 500) == 13
    summaries = copy.deepcopy(baseline_500)
    _put(summaries, "xs2", 0, 0, "counts", 13, null="bootstrap", level=0.01)
    assert calibrate_k1.checks_above_lines(summaries, scaled=True) == []
    _put(summaries, "xs2", 0, 0, "counts", 14, null="bootstrap", level=0.01)
    entries = calibrate_k1.checks_above_lines(summaries, scaled=True)
    assert len(entries) == 1
    assert entries[0]["line"] == 13 and entries[0]["count"] == 14
    assert "scaled" in entries[0]["reasons"][0]
    _put(summaries, "xs2", 0, 0, "counts", 0, null="bootstrap", level=0.01)
    _put(summaries, "xs2", 3, 0, "statMean", 0.41)
    entries = calibrate_k1.checks_above_lines(summaries, scaled=True)
    assert len(entries) == 1 and entries[0]["check"] == "meanT" and entries[0]["line"] == 0.40
    _put(summaries, "xs2", 3, 0, "statMean", 0.40)
    assert calibrate_k1.checks_above_lines(summaries, scaled=True) == []
    with pytest.raises(ValueError):
        calibrate_k1.failed_checks(summaries)
    assert calibrate_k1.failed_checks(baseline_3000) == []
    # the `panels` argument scales the lines of summaries of another size
    big = copy.deepcopy(baseline_3000)
    _put(big, "xs2", 0, 0, "counts", 14, null="bootstrap", level=0.01)
    assert calibrate_k1.checks_above_lines(big) == []
    scaled = calibrate_k1.checks_above_lines(big, 500, scaled=True)
    assert len(scaled) == 1
    assert (scaled[0]["line"], scaled[0]["count"]) == (13, 14)
    mixed = dict(baseline_3000)
    mixed["xs2"] = baseline_500["xs2"]
    with pytest.raises(ValueError):
        calibrate_k1.checks_above_lines(mixed)
    with pytest.raises(ValueError):
        calibrate_k1.checks_above_lines(mixed, 3000)
    missing = {name: s for name, s in baseline_3000.items() if name != "xs2"}
    with pytest.raises(ValueError):
        calibrate_k1.checks_above_lines(missing)
    extra = dict(baseline_3000)
    extra["other"] = baseline_3000["xs2"]
    with pytest.raises(ValueError):
        calibrate_k1.checks_above_lines(extra)


# Source rules


def test_32_source_rules() -> None:
    src = Path(calibrate_k1.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    assert sum(_callee(c) == "default_rng" for c in calls) == 2
    for call in calls:
        for kw in call.keywords:
            assert not (kw.arg == "registered" and isinstance(kw.value, ast.Constant) and kw.value.value is True)
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    names |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not names & {"compute_combo", "setting_series", "compute_view"}
    numbers = [
        tok.string.replace("_", "")
        for tok in tokenize.generate_tokens(io.StringIO(src).readline)
        if tok.type == tokenize.NUMBER
        and tok.string.replace("_", "").isdigit()
        and len(tok.string.replace("_", "")) >= 5
    ]
    assert numbers == ["20261201"]

    # this test file
    own = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    test_one = next(n for n in own.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_01_"))
    inside_one = {id(n) for n in ast.walk(test_one)}
    rng_calls = [n for n in ast.walk(own) if isinstance(n, ast.Call) and _callee(n) == "default_rng"]
    assert len(rng_calls) >= 10
    for call in rng_calls:
        assert len(call.args) == 1 and not call.keywords
        arg = call.args[0]
        assert isinstance(arg, ast.List) and arg.elts
        first = arg.elts[0]
        assert isinstance(first, ast.Constant) and first.value == 20261201 and type(first.value) is int
    for call in (n for n in ast.walk(own) if isinstance(n, ast.Call)):
        for kw in call.keywords:
            assert not (kw.arg == "registered" and isinstance(kw.value, ast.Constant) and kw.value.value is True)
        assert not _is_purpose(call.func)
    assert not any(isinstance(n, ast.Subscript) and _is_purpose(n.value) for n in ast.walk(own))
    restricted = [
        n
        for n in ast.walk(own)
        if isinstance(n, ast.Attribute) and n.attr in ("REGISTERED", "TRIAL", "TIMING") and _is_purpose(n.value)
    ]
    assert len(restricted) == 9
    assert all(id(n) in inside_one for n in restricted)
    big = {
        n.value
        for n in ast.walk(own)
        if isinstance(n, ast.Constant)
        and type(n.value) is int
        and id(n) not in inside_one
        and len(str(abs(n.value))) >= 5
    }
    assert big == {20261201}


def test_33_docstring_and_all() -> None:
    src = Path(calibrate_k1.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    doc = ast.get_docstring(tree, clean=False)
    assert doc is not None
    first = " ".join(doc.split("\n\n")[0].split())
    assert first.endswith("SANDBOX, exploration, no claim.")
    collapsed = " ".join(doc.split())
    assert len(calibrate_k1.DRAW_ORDER) == 4
    for item in calibrate_k1.DRAW_ORDER:
        assert " ".join(item.split()) in collapsed
    bound: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                assert isinstance(target, ast.Name)
                bound.add(target.id)
        elif isinstance(node, ast.AnnAssign):
            assert isinstance(node.target, ast.Name)
            bound.add(node.target.id)
    public = {name for name in bound if not name.startswith("_")}
    assert len(calibrate_k1.__all__) == len(set(calibrate_k1.__all__))
    assert public == set(calibrate_k1.__all__)


def test_34_generator_helpers() -> None:
    seed = calibrate_k1.TEST_SEED
    main_args = [seed, 0, 1, 0]
    null_args = [seed, 0, 1, 0, 0, 0]
    for helper, args in ((calibrate_k1._main_generator, main_args), (calibrate_k1._null_generator, null_args)):
        for position in range(len(args)):
            for bad in (True, False, -1, 1.0, np.int64(1)):
                changed = list(args)
                changed[position] = bad
                with pytest.raises(ValueError):
                    helper(*changed)
        helper(*args)
    a = calibrate_k1._main_generator(seed, 0, 1, 0).random(10)
    assert np.array_equal(a, np.random.default_rng([20261201, 0, 1, 0]).random(10))
    b = calibrate_k1._null_generator(seed, 0, 1, 0, 0, 0).random(10)
    assert np.array_equal(b, np.random.default_rng([20261201, 0, 1, 0, 2, 0, 0]).random(10))
    c = calibrate_k1._null_generator(seed, 0, 1, 0, 1, 1).random(10)
    assert np.array_equal(c, np.random.default_rng([20261201, 0, 1, 0, 2, 1, 1]).random(10))
    # a and b in their places: (1, 0) is the key of block c1m-B0 and is not symmetric
    d = calibrate_k1._null_generator(seed, 0, 1, 0, 1, 0).random(10)
    assert np.array_equal(d, np.random.default_rng([20261201, 0, 1, 0, 2, 1, 0]).random(10))
    assert not np.array_equal(a, b)
