"""Tests for sandbox.calibrate_xs2 (Part 1: the design, the settings, the synthetic flow, one panel, the view, the
counts and the lines), on synthetic panels only.

No test here computes anything on a reserved seed. An autouse fixture replaces the four panel functions with guards that
raise for any of the five reserved seeds (`CALIBRATION_SEED`, `MODULE_SEED`, `SIGN_SEED`, `TIMING_SEED`, `TRIAL_SEED`
of `xs2_declaration`) and for `registered=True`, two AST tests show that no call of the registered mode lies outside a
refusal check and that no call at all holds one of the five names or literals in its arguments except inside a
`pytest.raises` block, and every seed handed to a function below is a member of `TEST_SEEDS`. Most panels use the
`tiny_shapes` of this file (40 coins, about 400 days) so that the tests stay fast. One test runs a real sealed panel of
the registered shape with 20 draws.
"""

from __future__ import annotations

import ast
import contextlib
import dataclasses
import json
import math
import re
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from sandbox import book, calibrate_c1m, calibrate_x1, synth, x1_cells, xs2_cells, xs2_declaration, xs2_features
from sandbox import calibrate_xs2 as cal
from sandbox.calibrate_xs2 import CalibrationError
from sandbox.xs2_declaration import XS2Cell

TEST_SEEDS = (4_711, 9_173, 3_141, 2_718)
# The five reserved seeds, by name (the names are not handed to any call below).
FIVE_SEEDS = (
    xs2_declaration.CALIBRATION_SEED,
    xs2_declaration.MODULE_SEED,
    xs2_declaration.SIGN_SEED,
    xs2_declaration.TIMING_SEED,
    xs2_declaration.TRIAL_SEED,
)
FIVE_NAMES = ("CALIBRATION_SEED", "MODULE_SEED", "SIGN_SEED", "TIMING_SEED", "TRIAL_SEED")
FIVE_LITERALS = (20_270_111, 20_270_112, 20_270_113, 20_270_114, 60_341)
DRAWS = 30

_REAL_FLOW = cal.synthetic_flow
_REAL_COMBO = cal.compute_combo
_REAL_VIEW_PANEL = cal.view_panel
_REAL_VIEW = cal.compute_view

TINY_SHAPES = {
    "explore": {
        "days": 400,
        "judge_from": 0,
        "early_count": 12,
        "early_start_max": 0,
        "late_count": 28,
        "late_lo": 0,
        "late_hi": 400 - 151,
    },
    "sealed": {
        "days": 420,
        "judge_from": 150,
        "early_count": 14,
        "early_start_max": 5,
        "late_count": 26,
        "late_lo": 150,
        "late_hi": 420 - 31,
    },
}


class RegisteredRunBlocked(AssertionError):
    """Raised by the guard when a test reaches a panel of a reserved seed or of the registered mode."""


@pytest.fixture(autouse=True)
def _block_the_reserved_seeds(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(seed: int, registered: bool) -> bool:
        return bool(registered or seed in FIVE_SEEDS)

    def flow(seed: int, kind_index: int, shape_index: int, panel_index: int, *, registered: bool = False) -> Any:
        if blocked(seed, registered):
            raise RegisteredRunBlocked("a test reached the flow of a reserved seed")
        return _REAL_FLOW(seed, kind_index, shape_index, panel_index, registered=False)

    def combo(
        seed: int, kind_index: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False
    ) -> Any:
        if blocked(seed, registered):
            raise RegisteredRunBlocked("a test reached a panel of a reserved seed")
        return _REAL_COMBO(seed, kind_index, shape_index, panel_index, draws, registered=False)

    def view_panel(seed: int, shape_index: int, panel_index: int, *, registered: bool = False) -> Any:
        if blocked(seed, registered):
            raise RegisteredRunBlocked("a test reached a view panel of a reserved seed")
        return _REAL_VIEW_PANEL(seed, shape_index, panel_index, registered=False)

    def view(seed: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False) -> Any:
        if blocked(seed, registered):
            raise RegisteredRunBlocked("a test reached a view panel of a reserved seed")
        return _REAL_VIEW(seed, shape_index, panel_index, draws, registered=False)

    monkeypatch.setattr(cal, "synthetic_flow", flow)
    monkeypatch.setattr(cal, "compute_combo", combo)
    monkeypatch.setattr(cal, "view_panel", view_panel)
    monkeypatch.setattr(cal, "compute_view", view)


@contextlib.contextmanager
def tiny_shapes() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        for name, row in TINY_SHAPES.items():
            patch.setitem(synth.SHAPE_TABLE, name, dict(row))
        yield


@pytest.fixture
def tiny() -> Iterator[None]:
    with tiny_shapes():
        yield


def _find(signal: str, direction: str = "mom", L: int = 1, H: int = 1, U: int = 100, delay: int = 0) -> tuple[int, Any]:
    for j, s in enumerate(cal.SETTINGS):
        if (s.signal, s.direction, s.L, s.H, s.U, s.delay) == (signal, direction, L, H, U, delay):
            return j, s
    raise KeyError(signal)


def _books_equal(a: book.Book, b: book.Book) -> bool:
    return (
        np.array_equal(a.gross, b.gross)
        and np.array_equal(a.cost, b.cost)
        and np.array_equal(a.funding, b.funding)
        and np.array_equal(a.W, b.W)
        and np.array_equal(a.traded, b.traded)
        and np.array_equal(a.exits, b.exits)
        and a.first_invested == b.first_invested
    )


def _same(a: np.ndarray, b: np.ndarray) -> bool:
    return bool(np.array_equal(a, b, equal_nan=True))


def _by_hand_ar1(sp: synth.SynthPanel, innov: np.ndarray, start: np.ndarray, phi: float, sd: float, mean: float):
    """The AR(1) of the stated formula, written out day by day on the days of each coin's life."""
    out = np.full(innov.shape, np.nan)
    step = sd * math.sqrt(1.0 - phi * phi)
    for i in range(innov.shape[1]):
        for d in range(int(sp.start[i]), int(sp.end[i])):
            dev = sd * start[i] if d == sp.start[i] else phi * (out[d - 1, i] - mean) + step * innov[d, i]
            out[d, i] = mean + dev
    return out


# Shared results (module scoped, computed with the real functions on test seeds)


def _build(flow: Any) -> SimpleNamespace:
    scores = cal.flow_scores(flow)
    ctx = cal.panel_context(flow.panel, flow.sp.judge_from)
    matrices = cal.group_matrices(flow, scores)
    series = cal.setting_series(ctx, matrices)
    return SimpleNamespace(flow=flow, scores=scores, ctx=ctx, matrices=matrices, series=series)


@pytest.fixture(scope="module")
def tiny_run() -> Iterator[SimpleNamespace]:
    """Independent kind, explore shape, tiny: the combo twice, the flow, the scores and the series."""
    with tiny_shapes():
        first = _REAL_COMBO(TEST_SEEDS[0], 0, 0, 0, DRAWS)
        repeat = _REAL_COMBO(TEST_SEEDS[0], 0, 0, 0, DRAWS)
        flow = _REAL_FLOW(TEST_SEEDS[0], 0, 0, 0)
    yield SimpleNamespace(first=first, repeat=repeat, key=[TEST_SEEDS[0], 0, 0, 0], **vars(_build(flow)))


@pytest.fixture(scope="module")
def sealed_run() -> Iterator[SimpleNamespace]:
    """Stressed kind, sealed shape, tiny (judge_from 150): the combo, the flow, the scores and the series."""
    with tiny_shapes():
        combo = _REAL_COMBO(TEST_SEEDS[1], 1, 1, 0, DRAWS)
        flow = _REAL_FLOW(TEST_SEEDS[1], 1, 1, 0)
    yield SimpleNamespace(combo=combo, key=[TEST_SEEDS[1], 1, 1, 0], **vars(_build(flow)))


@pytest.fixture(scope="module")
def real_run() -> Iterator[Any]:
    """One real sealed panel (1,189 days, 370 coins) with 20 draws."""
    yield _REAL_COMBO(TEST_SEEDS[0], 0, 1, 0, 20)


# 1. The imported constants


def test_the_imported_constants_and_the_seeds_of_the_declaration() -> None:
    c = cal
    assert (c.REGISTERED_PANELS, c.VIEW_PANELS, c.REGISTERED_DRAWS) == (3_000, 500, 500)
    assert c.MEAN_BLOCK == 5.0 and c.LEVELS == (0.01, 0.05) and c.LINES == {0.01: 74, 0.05: 285}
    assert (c.JOINT_LINE, c.GROSS_JOINT_LINE, c.MEAN_T_BOUND, c.NO_FIGURE_LINE) == (51, 90, 0.40, 300)
    assert c.GROSS_JOINT_LINE == calibrate_x1.STRESSED_REAL_JOINT_LINE and c.JOINT_LINE == calibrate_x1.JOINT_LINE
    assert c.NULLS == calibrate_x1.NULLS == ("bootstrap", "sign")
    assert c.NULL_NAMES is calibrate_x1.NULL_NAMES and c.CalibrationError is calibrate_x1.CalibrationError
    assert c.KINDS == synth.KINDS == ("independent", "stressed") and c.SHAPES == synth.SHAPES == ("explore", "sealed")
    assert "drifting" not in c.KINDS
    assert c.STUDY == "xs2-calibration" and c.LOOKBACKS == (1, 30) and c.PLACEBO_LS == (1, 30) and c.HOLDS == (1, 28)
    assert c.VIEW_SIZES == (0.10, 0.02) and c.VIEW_STREAM_CODE == 9
    assert c.VIEW_SETTING == {"L": 1, "H": 1, "U": 50, "weights": "q5", "direction": "mom", "delay": 0}
    assert c.BANNER == "SANDBOX, calibration of study XS2 on synthetic data, no market data read, nothing charged"
    assert c.VIEW_TITLE == calibrate_x1.VIEW_TITLE == "View, no line"
    assert c.Ar1 is calibrate_c1m.Ar1 and c.ar1_matrix is calibrate_c1m.ar1_matrix
    assert c.scaled_line is calibrate_x1.scaled_line and c.count_at_most is calibrate_x1.count_at_most
    assert c.combos is calibrate_x1.combos
    assert c.VOLUME_FACTOR == c.Ar1(0.95, 0.0, 0.4) and c.SHARE_PROCESS == c.Ar1(0.5, 0.0, 0.04)
    assert (c.LISTING_BOOST, c.LISTING_DECAY_DAYS) == (1.5, 20.0)
    assert (c.SHARE_CENTRE, c.SHARE_CLIP) == (0.5, (0.02, 0.98))
    assert (c.TIE_MOVE_SCALE, c.TIE_MOVE_CAP, c.SHARE_TIE, c.SHARE_TIE_SCALE) == (0.05, 4.0, 0.15, 0.03)
    # The three seeds are the declaration's objects, and the values are the declaration's.
    assert c.CALIBRATION_SEED is xs2_declaration.CALIBRATION_SEED and c.CALIBRATION_SEED == 20_270_111
    assert c.TIMING_SEED is xs2_declaration.TIMING_SEED and c.TIMING_SEED == 20_270_114
    assert c.TRIAL_SEED is xs2_declaration.TRIAL_SEED and c.TRIAL_SEED == 60_341


def test_the_test_seeds_are_outside_every_register() -> None:
    assert len(set(TEST_SEEDS)) == len(TEST_SEEDS)
    assert not set(TEST_SEEDS) & set(xs2_declaration.SEEDS_IN_USE)
    assert not set(TEST_SEEDS) & set(FIVE_SEEDS)
    assert {777, 778, 779} <= set(xs2_declaration.SEEDS_IN_USE)
    assert not set(TEST_SEEDS) & {777, 778, 779}


# 2. The settings


def test_the_36_settings_in_the_stated_order_with_hand_lags() -> None:
    settings = cal.SETTINGS
    assert len(settings) == cal.N_SETTINGS == 36
    real = [(sig, d, L, H) for sig in ("tbi", "clv") for d in ("mom", "rev") for L in (1, 30) for H in (1, 28)]
    assert [(s.signal, s.direction, s.L, s.H) for s in settings[:16]] == real
    assert all((s.U, s.weights, s.delay) == (100, "q5", 0) for s in settings[:16])
    delay = [(sig, d) for sig in ("tbi", "clv") for d in ("mom", "rev")]
    assert [(s.signal, s.direction) for s in settings[16:20]] == delay
    assert all((s.L, s.H, s.U, s.weights, s.delay) == (1, 1, 100, "q5", 1) for s in settings[16:20])
    placebo = [(d, L, H, U) for d in ("mom", "rev") for L in (1, 30) for H in (1, 28) for U in (30, 100)]
    assert [(s.direction, s.L, s.H, s.U) for s in settings[20:]] == placebo
    assert all(s.is_placebo and (s.weights, s.delay) == ("q5", 0) for s in settings[20:])
    assert not any(s.is_placebo for s in settings[:20])
    ids = [s.setting_id for s in settings]
    assert len(set(ids)) == 36
    pattern = re.compile(r"^xs2cal-(tbi|clv|placebo)-L(1|30)-(mom|rev)-H(1|28)-U(30|100)-q5-d[01]$")
    assert all(pattern.fullmatch(i) for i in ids)
    assert ids[0] == "xs2cal-tbi-L1-mom-H1-U100-q5-d0" and ids[16] == "xs2cal-tbi-L1-mom-H1-U100-q5-d1"
    assert ids[-1] == "xs2cal-placebo-L30-rev-H28-U100-q5-d0"
    for s in settings:
        assert s.book_cell == book.Cell("placebo", s.L, 0, s.direction, s.H, s.U, "q5", s.delay)
        assert s.mom_cell.direction == "mom" and dataclasses.replace(s.mom_cell, direction=s.direction) == s.book_cell
        assert s.stale_lags == book.stale_lags(s.book_cell)
    assert _find("tbi", L=1, H=1)[1].stale_lags == (3, 4, 5)
    assert _find("tbi", L=30, H=28)[1].stale_lags == (59, 89, 119)
    assert _find("tbi", L=1, H=1, delay=1)[1].stale_lags == (4, 5, 6)
    assert _find("clv", "rev", L=30, H=1)[1].stale_lags == (32, 62, 92)
    rows = cal.design()["settings"]
    assert [r["id"] for r in rows] == ids and [r["staleLags"] for r in rows] == [list(s.stale_lags) for s in settings]


# 3. Settings outside the grid


def test_the_settings_outside_the_grid_are_refused_by_the_cell_and_the_others_equal_the_carrier() -> None:
    real = [s for s in cal.SETTINGS if not s.is_placebo]
    refused = [s for s in real if s.H == 1 and s.U == 100]
    assert len(refused) == 12
    for s in refused:
        with pytest.raises(ValueError, match="excluded"):
            XS2Cell(s.signal, s.L, s.direction, s.H, s.U, s.weights, s.delay)
    grid = [s for s in real if s.H == 28]
    assert len(grid) == 8 and len(real) == 20
    for s in grid:
        cell = XS2Cell(s.signal, s.L, s.direction, s.H, s.U, s.weights, s.delay)
        assert s.book_cell == xs2_declaration.carrier(cell)
        assert s.stale_lags == xs2_declaration.stale_lags(cell)


# 4. Groups and keys


def test_groups_are_keyed_by_the_signal_name_and_never_by_the_book_cell() -> None:
    groups = cal.GROUPS
    assert len(groups) == 18
    assert sorted(j for members in groups.values() for j in members) == list(range(36))
    for key, members in groups.items():
        first = cal.SETTINGS[members[0]]
        assert key == (first.signal, first.L, first.H, first.U, first.weights, first.delay)
        assert {cal.SETTINGS[j].group_key for j in members} == {key}
        assert not any(isinstance(part, book.Cell) for part in key)
        assert not any(isinstance(part, str) and part.startswith(("x1-", "xs2")) for part in key)
        assert (
            first.direction == "mom" and [cal.SETTINGS[j].direction for j in members] == ["mom", "rev"][: len(members)]
        )
    assert sum(1 for k in groups if k[0] == "placebo") == 8
    assert sum(1 for k in groups if k[0] != "placebo" and k[5] == 0) == 8
    assert sum(1 for k in groups if k[5] == 1) == 2
    # Three settings with one book cell are in three groups.
    one = [_find(sig, L=1, H=1)[1] for sig in ("tbi", "clv", "placebo")]
    assert one[0].book_cell == one[1].book_cell == one[2].book_cell
    assert len({s.group_key for s in one}) == 3
    # The module's source never calls or names `cell_id`.
    tree = ast.parse(Path(cal.__file__).read_text(encoding="utf-8"))
    names = [n.id for n in ast.walk(tree) if isinstance(n, ast.Name)]
    attrs = [n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)]
    assert "cell_id" not in names and "cell_id" not in attrs


# 5. Scope and counts


def test_the_scope_functions_on_each_family_and_the_counts() -> None:
    for s in cal.SETTINGS:
        assert cal.is_level_checked("independent", s) and not cal.is_gross_checked("independent", s)
        assert cal.is_level_checked("stressed", s) == s.is_placebo
        assert cal.is_gross_checked("stressed", s) == (not s.is_placebo)
        assert not cal.is_level_checked("drifting", s) and not cal.is_gross_checked("drifting", s)
    assert sum(s.is_placebo for s in cal.SETTINGS) == 16 and sum(not s.is_placebo for s in cal.SETTINGS) == 20
    assert cal.N_SETTINGS == 36 and cal.N_LEVEL_SETTINGS == 52 and cal.N_GROSS_SETTINGS == 20
    assert cal.N_LEVEL_CHECKS == 52 * 2 * 2 * 2 == 416
    assert cal.N_JOINT_CHECKS == 52 and cal.N_GROSS_JOINT_CHECKS == 20 and cal.N_MEAN_T_CHECKS == 40
    assert cal.N_NO_FIGURE_CHECKS == 36 * 2 * 2 == 144 and cal.N_ALL_CHECKS == 672
    assert cal.N_COMBOS == 4 and cal.combos() == [(0, 0), (0, 1), (1, 0), (1, 1)]


# 6. The design hash


def test_the_design_holds_every_constant() -> None:
    d = cal.design()
    assert d["study"] == "xs2-calibration" and d["seed"] == xs2_declaration.CALIBRATION_SEED
    assert d["synthHash"] == synth.design_hash() and d["synth"] == synth.design()
    assert len(d["settings"]) == 36 and d["groups"] == 18 and d["keptSignals"] == ["tbi", "clv"]
    assert d["lookbacks"] == [1, 30] and d["placeboLs"] == [1, 30] and d["holds"] == [1, 28]
    assert d["lines"] == {"0.01": 74, "0.05": 285} and d["jointLine"] == 51 and d["grossJointLine"] == 90
    assert d["meanTBound"] == 0.40 and d["noFigureLine"] == 300 and d["registeredPanels"] == 3_000
    assert d["viewPanels"] == 500 and d["draws"] == 500 and d["meanBlock"] == 5.0 and d["levels"] == [0.01, 0.05]
    assert d["checks"] == {"level": 416, "joint": 52, "grossJoint": 20, "meanT": 40, "noFigure": 144}
    assert d["scopeRule"] == cal.SCOPE_RULE and len(d["rulings"]) == 6 and len(d["drawOrder"]) == 3
    assert [r[:2] for r in d["rulings"]] == ["R1", "R2", "R3", "R4", "R5", "R6"]
    assert d["minStatDays"] == 30 and d["minCandidates"] == 10 and d["lamLags"] == 10 and d["signBlockDays"] == 5
    assert d["tolerance"] == calibrate_x1.TOLERANCE
    assert d["view"]["sizes"] == [0.10, 0.02] and d["view"]["streamCode"] == 9 and d["view"]["line"] == "none"
    assert d["view"]["setting"] == cal.VIEW_SETTING
    flow = d["flow"]
    assert flow["volumeFactor"]["coefficient"] == 0.95 and flow["volumeFactor"]["sd"] == 0.4
    assert flow["listing"]["boost"] == 1.5 and flow["listing"]["decayDays"] == 20.0
    assert flow["share"]["coefficient"] == 0.5 and flow["share"]["sd"] == 0.04 and flow["share"]["clip"] == [0.02, 0.98]
    assert flow["tie"]["moveScale"] == 0.05 and flow["tie"]["moveCap"] == 4.0
    assert flow["tie"]["shareTie"] == 0.15 and flow["tie"]["shareTieScale"] == 0.03
    json.loads(synth.canonical_json(d))
    assert cal.design_hash() == cal.design_hash() and cal.design_hash(100) != cal.design_hash(500)
    assert re.fullmatch(r"[0-9a-f]{64}", cal.design_hash())


def test_each_constant_moves_the_design_hash() -> None:
    c = cal
    base = c.design_hash()
    changes: list[tuple[Any, str, Any]] = [
        (c, "LINES", {0.01: 75, 0.05: 285}),
        (c, "LINES", {0.01: 74, 0.05: 286}),
        (c, "JOINT_LINE", 52),
        (c, "GROSS_JOINT_LINE", 91),
        (c, "MEAN_T_BOUND", 0.41),
        (c, "NO_FIGURE_LINE", 301),
        (c, "SCOPE_RULE", c.SCOPE_RULE + " (changed)"),
        (c, "VOLUME_FACTOR", dataclasses.replace(c.VOLUME_FACTOR, coefficient=0.9)),
        (c, "VOLUME_FACTOR", dataclasses.replace(c.VOLUME_FACTOR, mean=0.1)),
        (c, "VOLUME_FACTOR", dataclasses.replace(c.VOLUME_FACTOR, sd=0.5)),
        (c, "LISTING_BOOST", 1.6),
        (c, "LISTING_DECAY_DAYS", 21.0),
        (c, "SHARE_PROCESS", dataclasses.replace(c.SHARE_PROCESS, coefficient=0.4)),
        (c, "SHARE_PROCESS", dataclasses.replace(c.SHARE_PROCESS, mean=0.01)),
        (c, "SHARE_PROCESS", dataclasses.replace(c.SHARE_PROCESS, sd=0.05)),
        (c, "SHARE_CENTRE", 0.51),
        (c, "SHARE_CLIP", (0.03, 0.98)),
        (c, "SHARE_CLIP", (0.02, 0.97)),
        (c, "TIE_MOVE_SCALE", 0.06),
        (c, "TIE_MOVE_CAP", 5.0),
        (c, "SHARE_TIE", 0.16),
        (c, "SHARE_TIE_SCALE", 0.04),
        (c, "LOOKBACKS", (1, 31)),
        (c, "PLACEBO_LS", (1, 31)),
        (c, "HOLDS", (1, 27)),
        (c, "VIEW_SIZES", (0.10, 0.03)),
        (c, "VIEW_SETTING", {**c.VIEW_SETTING, "U": 40}),
        (c, "VIEW_SETTING", {**c.VIEW_SETTING, "H": 2}),
        (c, "VIEW_STREAM_CODE", 8),
        (c, "MEAN_BLOCK", 6.0),
        (c, "TIMING_SEED", 5),
        (c, "CALIBRATION_SEED", 6),
        (calibrate_x1, "TOLERANCE", 1e-11),
        (book, "SIGN_BLOCK_DAYS", 6),
        (book, "MIN_STAT_DAYS", 31),
        (book, "MIN_CANDIDATES", 11),
        (book, "LAM_LAGS", 11),
    ]
    seen = {base}
    for obj, name, value in changes:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(obj, name, value)
            moved = c.design_hash()
        assert moved != base, f"{name} does not move the design hash"
        seen.add(moved)
    assert c.design_hash() == base
    assert len(seen) > 20


# 7. The flow, by hand


def _hand_panel(start: np.ndarray, end: np.ndarray, t_len: int, rng: np.random.Generator) -> book.Panel:
    n = len(start)
    day = np.arange(t_len)[:, None]
    life = (day >= start[None, :]) & (day < end[None, :])
    opens = 100.0 * np.exp(rng.normal(0.0, 0.02, (t_len, n)))
    move = rng.normal(0.0, 0.04, (t_len, n))
    closes = opens * np.exp(move)
    volume = rng.uniform(10.0, 100.0, (t_len, n))
    nan = np.nan

    def keep(a: np.ndarray) -> np.ndarray:
        return np.where(life, a, nan)

    return book.Panel(
        days=(18_262 + np.arange(t_len, dtype=np.int64)) * book.DAY_MS,
        symbols=tuple(f"{chr(65 + i)}USDT" for i in range(n)),
        open=keep(opens),
        high=keep(np.maximum(opens, closes) * 1.01),
        low=keep(np.minimum(opens, closes) * 0.99),
        close=keep(closes),
        volume=keep(volume),
        quote_volume=keep(volume * closes),
    )


def test_the_flow_arithmetic_by_hand_on_a_late_listing_and_an_early_end() -> None:
    rng = np.random.default_rng(TEST_SEEDS[2])
    t_len = 16
    start = np.array([0, 5, 0], dtype=np.int64)
    end = np.array([16, 16, 9], dtype=np.int64)
    # Coin B lists on day 5 with open equal to close on its first day. Coin A has a move of +35 percent on day 7 and
    # coin C one of -35 percent on day 3, both above the cap of the volume tie (4 * 0.05 = 0.2).
    base = _hand_panel(start, end, t_len, rng)
    o, h, lo, c = (a.copy() for a in (base.open, base.high, base.low, base.close))
    c[5, 1] = o[5, 1]
    c[7, 0] = o[7, 0] * math.exp(0.35)
    c[3, 2] = o[3, 2] * math.exp(-0.35)
    panel = dataclasses.replace(base, close=c, high=np.maximum(h, c), low=np.minimum(lo, c))
    log_factor = rng.normal(0.0, 0.4, (t_len, 3))
    y = rng.normal(0.0, 0.04, (t_len, 3))
    y[1, 0], y[2, 0] = 0.9, -0.9
    out = cal.flow_from_draws(panel, start, end, log_factor, y)
    bar = book.has_bar(panel)
    assert np.array_equal(out.bar, bar) and bar.sum() == 16 + 11 + 9
    for name in ("multiplier", "volume", "quote_volume", "share", "taker_buy"):
        arr = getattr(out, name)
        assert arr.dtype == np.float64 and arr.shape == bar.shape
        assert np.isnan(arr[~bar]).all() and np.isfinite(arr[bar]).all(), name
    age = np.arange(t_len)[:, None] - start[None, :]
    move = np.log(panel.close / panel.open)
    expected = (
        np.exp(log_factor)
        * np.exp(1.5 * np.exp(-np.where(bar, age, 0) / 20))
        * np.exp(np.minimum(np.abs(move) / 0.05, 4))
    )
    np.testing.assert_allclose(out.multiplier[bar], expected[bar], rtol=1e-12, atol=0)
    # The first day of the late listing: zero move, age 0.
    assert move[5, 1] == 0.0
    np.testing.assert_allclose(out.multiplier[5, 1], math.exp(log_factor[5, 1]) * math.exp(1.5), rtol=1e-12)
    # The cap: a move of 35 percent in either direction takes exp(4), not exp(7).
    age7 = 7 - start[0]
    np.testing.assert_allclose(
        out.multiplier[7, 0],
        math.exp(log_factor[7, 0]) * math.exp(1.5 * math.exp(-age7 / 20)) * math.exp(4.0),
        rtol=1e-12,
    )
    np.testing.assert_allclose(
        out.multiplier[3, 2],
        math.exp(log_factor[3, 2]) * math.exp(1.5 * math.exp(-3 / 20)) * math.exp(4.0),
        rtol=1e-12,
    )
    np.testing.assert_allclose(out.volume[bar], (panel.volume * out.multiplier)[bar], rtol=1e-15, atol=0)
    np.testing.assert_allclose(out.quote_volume[bar], (panel.quote_volume * out.multiplier)[bar], rtol=1e-15, atol=0)
    np.testing.assert_allclose(out.taker_buy[bar] / out.volume[bar], out.share[bar], rtol=0, atol=1e-15)
    assert out.share[bar].min() >= 0.02 and out.share[bar].max() <= 0.98
    assert out.share[1, 0] == 0.98 and out.share[2, 0] == 0.02
    tie = 0.15 * np.tanh(move / 0.03)
    inside = bar & (np.abs(0.5 + y + tie - 0.5) < 0.4)
    np.testing.assert_allclose(out.share[inside], (0.5 + y + tie)[inside], rtol=0, atol=1e-15)
    with pytest.raises(ValueError, match="shape"):
        cal.flow_from_draws(panel, start, end, log_factor[:-1], y)
    with pytest.raises(ValueError, match="one day per coin"):
        cal.flow_from_draws(panel, start[:2], end, log_factor, y)


def _check_flow_of_a_panel(flow: Any) -> None:
    sp, panel = flow.sp, flow.panel
    bar = book.has_bar(sp.panel)
    assert np.array_equal(flow.bar, bar) and np.array_equal(book.has_bar(panel), bar)
    for arr in (flow.multiplier, flow.share, flow.taker_buy, panel.volume, panel.quote_volume):
        assert np.isnan(arr[~bar]).all() and np.isfinite(arr[bar]).all()
    age = np.arange(bar.shape[0])[:, None] - sp.start[None, :]
    move = np.log(sp.panel.close / sp.panel.open)
    expected = (
        np.exp(flow.log_factor)
        * np.exp(1.5 * np.exp(-np.where(bar, age, 0) / 20))
        * np.exp(np.minimum(np.abs(np.where(bar, move, 0.0)) / 0.05, 4))
    )
    np.testing.assert_allclose(flow.multiplier[bar], expected[bar], rtol=1e-12, atol=0)
    np.testing.assert_allclose(panel.volume[bar], (sp.panel.volume * flow.multiplier)[bar], rtol=1e-15, atol=0)
    np.testing.assert_allclose(
        panel.quote_volume[bar], (sp.panel.quote_volume * flow.multiplier)[bar], rtol=1e-15, atol=0
    )
    np.testing.assert_allclose(flow.taker_buy[bar] / panel.volume[bar], flow.share[bar], rtol=0, atol=1e-15)
    assert flow.share[bar].min() >= 0.02 and flow.share[bar].max() <= 0.98
    for name in ("open", "high", "low", "close"):
        assert _same(getattr(panel, name), getattr(sp.panel, name))
    assert np.array_equal(panel.days, sp.panel.days) and panel.symbols == sp.panel.symbols
    first_days = sp.start[sp.start > 0]
    assert len(first_days) > 0
    cols = np.flatnonzero(sp.start > 0)
    # On a coin's first day the listing term is at its largest: exp(1.5) times the factor and the tie.
    day0 = flow.multiplier[sp.start[cols], cols]
    assert (day0 >= np.exp(flow.log_factor[sp.start[cols], cols]) * math.exp(1.5) * (1 - 1e-12)).all()


def test_the_flow_of_a_tiny_synthetic_panel_follows_the_table(
    tiny_run: SimpleNamespace, sealed_run: SimpleNamespace
) -> None:
    for run in (tiny_run, sealed_run):
        _check_flow_of_a_panel(run.flow)
    assert not np.array_equal(tiny_run.flow.panel.volume, tiny_run.flow.sp.panel.volume, equal_nan=True)


# 8. The flow's moments


def test_moments_of_the_pieces_on_a_large_hand_panel() -> None:
    rng = np.random.default_rng(TEST_SEEDS[3])
    t_len, n = 1_500, 150
    start = np.zeros(n, dtype=np.int64)
    end = np.full(n, t_len, dtype=np.int64)
    opens = np.full((t_len, n), 100.0)
    closes = opens * np.exp(rng.normal(0.0, 0.04, (t_len, n)))
    ones = np.ones((t_len, n))
    panel = book.Panel(
        days=(18_262 + np.arange(t_len, dtype=np.int64)) * book.DAY_MS,
        symbols=tuple(f"S{i:04d}USDT" for i in range(n)),
        open=opens,
        high=np.maximum(opens, closes),
        low=np.minimum(opens, closes),
        close=closes,
        volume=ones,
        quote_volume=ones,
    )
    log_factor = cal.ar1_matrix(rng, t_len, start, cal.VOLUME_FACTOR)
    y = cal.ar1_matrix(rng, t_len, start, cal.SHARE_PROCESS)
    out = cal.flow_from_draws(panel, start, end, log_factor, y)
    assert abs(log_factor.std() / 0.4 - 1.0) < 0.05
    lag1 = np.corrcoef(y[:-1].ravel(), y[1:].ravel())[0, 1]
    assert abs(lag1 - 0.5) < 0.05
    move = np.log(closes / opens)
    up, down = move > 0.03, move < -0.03
    assert up.sum() > 1_000 and down.sum() > 1_000
    assert out.share[up].mean() > out.share[down].mean() + 0.1


# 9. Every bar day is usable


def test_every_bar_day_of_a_synthetic_panel_is_usable_for_both_signals(
    tiny_run: SimpleNamespace, sealed_run: SimpleNamespace
) -> None:
    for run in (tiny_run, sealed_run):
        flow = run.flow
        usable = xs2_features.usable_days(flow.panel, flow.taker_buy, None)
        assert set(usable) == {"tbi", "clv"}
        for signal in ("tbi", "clv"):
            assert usable[signal][flow.bar].all(), signal
            assert np.array_equal(usable[signal], flow.bar), signal


# 10. The scores are the study's


def test_the_scores_handed_to_the_books_are_the_study_scores(tiny: None, monkeypatch: pytest.MonkeyPatch) -> None:
    seen_scores: list[Any] = []
    seen_flows: list[Any] = []
    captured: list[tuple[np.ndarray, book.Cell]] = []
    real_scores, real_twin, guarded_flow = cal.flow_scores, book.twin_books, cal.synthetic_flow

    def spy_scores(flow: Any) -> Any:
        out = real_scores(flow)
        seen_scores.append(out)
        return out

    def spy_flow(*args: Any, **kwargs: Any) -> Any:
        out = guarded_flow(*args, **kwargs)
        seen_flows.append(out)
        return out

    def spy_twin(panel: Any, R: Any, last_bar: Any, score: Any, rank: Any, cost: Any, ro: Any, ri: Any, *, cell: Any):
        captured.append((score, cell))
        return real_twin(panel, R, last_bar, score, rank, cost, ro, ri, cell=cell)

    monkeypatch.setattr(cal, "flow_scores", spy_scores)
    monkeypatch.setattr(cal, "synthetic_flow", spy_flow)
    monkeypatch.setattr(book, "twin_books", spy_twin)
    result = cal.compute_combo(TEST_SEEDS[0], 0, 0, 0, DRAWS)
    assert len(seen_scores) == 1 and len(seen_flows) == 1 and len(captured) == 18
    scores, flow = seen_scores[0], seen_flows[0]
    fresh = xs2_features.scores_from_flow(
        flow.panel, flow.taker_buy, signals=xs2_declaration.SIGNALS, lookbacks=cal.LOOKBACKS
    )
    assert set(fresh.matrices) == set(scores.matrices) == {(s, L) for s in ("tbi", "clv") for L in (1, 30)}
    for key in fresh.matrices:
        assert _same(fresh.matrices[key], scores.matrices[key]), key
    by_group = dict(zip(cal.GROUPS, captured, strict=True))
    assert all(cell.direction == "mom" for _, cell in captured)
    for signal, L in (("tbi", 1), ("tbi", 30), ("clv", 1), ("clv", 30), ("placebo", 1), ("placebo", 30)):
        key = (signal, L, 1, 100, "q5", 0)
        score, cell = by_group[key]
        want = flow.placebo[L] if signal == "placebo" else xs2_features.signal_matrix(scores, signal, L)
        assert score is want, (signal, L)
        assert cell == dataclasses.replace(_find(signal, "mom", L, 1)[1].book_cell, direction="mom")
    assert _same(by_group[("placebo", 30, 1, 100, "q5", 0)][0], flow.placebo[30])
    tbi1 = xs2_features.signal_matrix(scores, "tbi", 1)
    np.testing.assert_allclose(tbi1[flow.bar], flow.share[flow.bar] - 0.5, rtol=0, atol=1e-12)
    # Three settings with one book cell read three different matrix objects and have three different figures.
    triple = [_find(sig, L=1, H=1)[0] for sig in ("tbi", "clv", "placebo")]
    objects = [by_group[cal.SETTINGS[j].group_key][0] for j in triple]
    assert len({id(o) for o in objects}) == 3
    stats = result.stat[triple]
    assert np.isfinite(stats).all() and len(set(stats.tolist())) == 3
    # Every member of a group reads the same score matrix object.
    matrices = cal.group_matrices(flow, scores)
    for key, members in cal.GROUPS.items():
        for j in members:
            assert cal.score_of(cal.SETTINGS[j], flow, scores) is matrices[key]


# 11. The draw order


def test_two_calls_on_a_test_seed_give_identical_arrays(tiny_run: SimpleNamespace) -> None:
    for name in ("p_boot", "p_sign", "stat"):
        a, b = getattr(tiny_run.first, name), getattr(tiny_run.repeat, name)
        assert a.dtype == np.float64 and a.shape == (36,) and _same(a, b), name
    assert set(tiny_run.first.seconds) == {"flow_and_scores", "books", "nulls"}
    assert all(v >= 0.0 for v in tiny_run.first.seconds.values())


def test_the_main_stream_follows_the_stated_order(tiny: None, tiny_run: SimpleNamespace) -> None:
    flow = tiny_run.flow
    rng = np.random.default_rng(tiny_run.key)
    sp = synth.make_panel(rng, "independent", "explore")
    placebo = {L: synth.placebo_scores(rng, sp, L) for L in (1, 30)}
    for L in (1, 30):
        assert _same(flow.placebo[L], placebo[L])
    assert _same(flow.sp.panel.close, sp.panel.close)
    t_len, n = sp.panel.open.shape
    innov = rng.standard_normal((t_len, n))
    first = rng.standard_normal(n)
    factor = _by_hand_ar1(sp, innov, first, 0.95, 0.4, 0.0)
    bar = book.has_bar(sp.panel)
    np.testing.assert_allclose(flow.log_factor[bar], factor[bar], rtol=0, atol=1e-12)
    np.testing.assert_allclose(flow.log_factor[sp.start, np.arange(n)], 0.4 * first, rtol=0, atol=1e-15)
    innov = rng.standard_normal((t_len, n))
    first = rng.standard_normal(n)
    share_y = _by_hand_ar1(sp, innov, first, 0.5, 0.04, 0.0)
    np.testing.assert_allclose(flow.y[bar], share_y[bar], rtol=0, atol=1e-13)
    # The same draws through the module's own helper, whole arrays.
    again = np.random.default_rng(tiny_run.key)
    sp2 = synth.make_panel(again, "independent", "explore")
    for L in (1, 30):
        synth.placebo_scores(again, sp2, L)
    assert _same(flow.log_factor, cal.ar1_matrix(again, t_len, sp2.start, cal.VOLUME_FACTOR))
    assert _same(flow.y, cal.ar1_matrix(again, t_len, sp2.start, cal.SHARE_PROCESS))


# 12. The null stream


LENGTHS_SEEN: dict[str, list[int]] = {}


def _independent_nulls(
    series_list: list[book.Series], key: list[int], days: np.ndarray, draws: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[int]]:
    """Both nulls of every series from a fresh `default_rng([*key, 2, 0, 0])`: the block signs, then one bootstrap
    index matrix per distinct length of at least `book.MIN_STAT_DAYS` in ascending order. Written here from the stated
    order, not by calling the module's null code. Returns the three arrays (NaN for no figure) and the lengths."""
    rng = np.random.default_rng([*key, 2, 0, 0])
    all_blocks = book.sign_blocks(days)
    first_block = int(all_blocks[0])
    n_blocks = int(all_blocks[-1]) - first_block + 1
    signs = np.where(rng.random((draws, n_blocks)) < 0.5, -1.0, 1.0)
    lengths = sorted({len(s.tested_net) for s in series_list if len(s.tested_net) >= book.MIN_STAT_DAYS})
    indices = {length: book.bootstrap_indices_fast(length, draws, rng, mean_block=5.0) for length in lengths}
    n = len(series_list)
    p_boot, p_sign, stat = (np.full(n, np.nan) for _ in range(3))
    for j, series in enumerate(series_list):
        if len(series.tested_net) < book.MIN_STAT_DAYS:
            continue
        p_b, t_obs = book.bootstrap_p(series.tested_net, indices[len(series.tested_net)])
        if math.isnan(t_obs):
            continue
        blocks = all_blocks[series.start :] - first_block
        p_s, _ = book.sign_flip_p(series.tested_gross, series.cost, series.tested_funding, blocks, signs)
        p_boot[j], p_sign[j], stat[j] = p_b, p_s, t_obs
    return p_boot, p_sign, stat, lengths


def test_the_null_streams_and_the_p_values_follow_the_stated_generators(
    tiny_run: SimpleNamespace, sealed_run: SimpleNamespace
) -> None:
    cases = (("explore", tiny_run, tiny_run.first), ("sealed", sealed_run, sealed_run.combo))
    for shape, run, result in cases:
        days = run.ctx.panel.days
        p_boot, p_sign, stat, lengths = _independent_nulls(run.series, run.key, days, DRAWS)
        LENGTHS_SEEN[shape] = lengths
        assert _same(p_boot, result.p_boot) and _same(p_sign, result.p_sign) and _same(stat, result.stat)
        assert np.isfinite(stat).sum() >= 30
        assert len(lengths) >= 2
        # One real and one placebo setting whose series lengths differ, by name.
        j_real = _find("tbi", "rev", L=1, H=1)[0]
        j_placebo = _find("placebo", "rev", L=30, H=28, U=100)[0]
        n_real, n_placebo = len(run.series[j_real].tested_net), len(run.series[j_placebo].tested_net)
        assert n_real != n_placebo, (shape, n_real, n_placebo)
        assert n_real in lengths and n_placebo in lengths
        for j in (j_real, j_placebo):
            assert np.isfinite(result.stat[j])
        if shape == "sealed":
            assert min(s.start for s in run.series) > 0
        else:
            assert lengths[0] < lengths[-1]
    # The order of the matrices matters: the shorter series do not read the first matrix drawn.
    assert LENGTHS_SEEN["explore"] != LENGTHS_SEEN["sealed"]


def test_the_view_follows_its_single_generator(tiny: None) -> None:
    for shape_index in (0, 1):
        vp = cal.view_panel(TEST_SEEDS[0], shape_index, 0)
        result = cal.compute_view(TEST_SEEDS[0], shape_index, 0, DRAWS)
        rng = np.random.default_rng([TEST_SEEDS[0], 9, shape_index, 0])
        sp = synth.make_panel(rng, "independent", synth.SHAPES[shape_index])
        t_len, n = sp.panel.open.shape
        panel = sp.panel
        returns, last_bar = book.daily_returns(panel)
        rank = book.decision_ranks(panel)
        zero = book.zero_funding(panel)
        sd = float(np.std(returns[np.isfinite(returns)]))
        series = []
        for c in (0.10, 0.02):
            noise = rng.standard_normal((t_len, n))
            nxt = np.full((t_len, n), np.nan)
            nxt[:-1] = returns[1:]
            score = np.where(np.isfinite(nxt), c * nxt / sd + math.sqrt(1.0 - c * c) * noise, np.nan)
            assert _same(vp.scores[len(series)], score)
            cell = book.Cell("placebo", 1, 0, "mom", 1, 50, "q5", 0)
            cb, tw = book.twin_books(panel, returns, last_bar, score, rank, book.zero_cost(panel), *zero, cell=cell)
            series.append(book.build_series(cb, tw, judge_from=sp.judge_from))
        assert book.stale_lags(cell) == (3, 4, 5)
        all_blocks = book.sign_blocks(panel.days)
        first_block = int(all_blocks[0])
        signs = np.where(rng.random((DRAWS, int(all_blocks[-1]) - first_block + 1)) < 0.5, -1.0, 1.0)
        lengths = sorted({len(s.tested_net) for s in series if len(s.tested_net) >= book.MIN_STAT_DAYS})
        matrices = {length: book.bootstrap_indices_fast(length, DRAWS, rng, mean_block=5.0) for length in lengths}
        want = np.full((3, 2), np.nan)
        for i, s in enumerate(series):
            if len(s.tested_net) < book.MIN_STAT_DAYS:
                continue
            p_b, t_obs = book.bootstrap_p(s.tested_net, matrices[len(s.tested_net)])
            blocks = all_blocks[s.start :] - first_block
            p_s, _ = book.sign_flip_p(s.tested_gross, s.cost, s.tested_funding, blocks, signs)
            want[:, i] = (p_b, p_s, t_obs)
        assert np.isfinite(want).all()
        assert result.p_boot.shape == result.p_sign.shape == result.stat.shape == (2,)
        assert _same(result.p_boot, want[0]) and _same(result.p_sign, want[1]) and _same(result.stat, want[2])
        LENGTHS_SEEN[f"view {synth.SHAPES[shape_index]}"] = [len(s.tested_net) for s in series]
    assert LENGTHS_SEEN["view sealed"][0] < LENGTHS_SEEN["view explore"][0]


def test_the_copied_null_helpers_equal_the_ones_of_c1m_on_the_same_input(tiny_run: SimpleNamespace) -> None:
    days = tiny_run.ctx.panel.days
    mine = cal.block_signs(np.random.default_rng(TEST_SEEDS[3]), days, 17)
    theirs = calibrate_c1m.block_signs(np.random.default_rng(TEST_SEEDS[3]), days, 17)
    assert _same(mine[0], theirs[0]) and _same(mine[1], theirs[1]) and mine[2] == theirs[2]
    got = cal.run_nulls(days, tiny_run.series, 25, np.random.default_rng(TEST_SEEDS[3]))
    want = calibrate_c1m.run_nulls(
        days, tiny_run.series, range(len(tiny_run.series)), 25, np.random.default_rng(TEST_SEEDS[3])
    )
    for a, b in zip(got, want, strict=True):
        assert _same(a, b)
    assert np.isfinite(got[2]).sum() >= 30


# 13. The sealed shape


def test_every_series_starts_at_the_larger_of_its_first_invested_day_and_judge_from(
    sealed_run: SimpleNamespace,
) -> None:
    run = sealed_run
    judge_from = run.flow.sp.judge_from
    assert judge_from == 150
    t_len = run.ctx.panel.open.shape[0]
    binding = 0
    for key, members in cal.GROUPS.items():
        cell_book, twins = cal.group_books(run.ctx, cal.SETTINGS[members[0]], run.matrices[key])
        firsts = [cell_book.first_invested, *(t.first_invested for t in twins)]
        latest = t_len if any(f is None for f in firsts) else max(f for f in firsts if f is not None)
        binding += latest < judge_from
        for j in members:
            assert run.series[j].start == min(max(latest, judge_from), t_len), cal.SETTINGS[j].setting_id
    assert binding > 0
    # In the sealed shape the figure is the t of the series judged from `judge_from`, which is not the t from day 0.
    equal_judged = differs = 0
    for j, setting in enumerate(cal.SETTINGS):
        if setting.direction != "mom" or not math.isfinite(run.combo.stat[j]):
            continue
        cell_book, twins = cal.group_books(run.ctx, setting, run.matrices[setting.group_key])
        judged = book.t_stat(book.build_series(cell_book, twins, judge_from=judge_from).tested_net)
        from_zero = book.t_stat(book.build_series(cell_book, twins, judge_from=0).tested_net)
        if run.combo.stat[j] == judged:
            equal_judged += 1
            differs += judged != from_zero
    assert equal_judged > 0 and differs > 0


# 14. The tie to the study's engine


def test_the_books_and_the_series_equal_those_of_the_study_cell_engine(tiny_run: SimpleNamespace) -> None:
    run = tiny_run
    flow, ctx = run.flow, run.ctx
    assert run.flow.sp.judge_from == 0
    base = dataclasses.replace(x1_cells.prepare_panel(flow.panel, {}), cost50=book.zero_cost(flow.panel))
    prep = xs2_cells.XS2Prepared(base=base, scores=run.scores)
    checked = 0
    for index, (signal, L) in enumerate((("tbi", 30), ("clv", 1))):
        for direction in ("mom", "rev"):
            j, setting = _find(signal, direction, L=L, H=28)
            cell = XS2Cell(signal, L, direction, 28, 100, "q5", 0)
            score = cal.score_of(setting, flow, run.scores)
            _, study_book, study_twins = xs2_cells._cell_books(base, score, xs2_declaration.carrier(cell))
            mom_book, mom_twins = cal.group_books(ctx, setting, score)
            if direction == "rev":
                mom_book, mom_twins = book.mirror(mom_book), tuple(book.mirror(b) for b in mom_twins)
            assert _books_equal(study_book, mom_book)
            assert len(study_twins) == len(mom_twins) == 3
            assert all(_books_equal(a, b) for a, b in zip(study_twins, mom_twins, strict=True))
            signs, blocks = x1_cells.sign_matrix(flow.panel.days, TEST_SEEDS[(index + 1) % 4], draws=20)
            result = xs2_cells.score_book_cell(
                prep, cell, module_seed=TEST_SEEDS[index], sign_signs=signs, sign_blocks=blocks, draws=20
            )
            assert result.status == x1_cells.STATUS_OK
            assert np.array_equal(result.tested_net, run.series[j].tested_net)
            assert result.observed == run.first.stat[j]
            assert result.start == run.series[j].start
            checked += 1
    assert checked == 4


# 15. Mirror


def test_a_rev_setting_has_minus_the_figure_of_its_mom_setting(tiny_run: SimpleNamespace) -> None:
    stat = tiny_run.first.stat
    pairs = 0
    for j, s in enumerate(cal.SETTINGS):
        if s.direction != "mom":
            continue
        k, rev = _find(s.signal, "rev", s.L, s.H, s.U, s.delay)
        assert np.isfinite(stat[j]) == np.isfinite(stat[k])
        assert len(tiny_run.series[j].tested_net) == len(tiny_run.series[k].tested_net)
        if np.isfinite(stat[j]):
            assert stat[k] == -stat[j], s.setting_id
            pairs += 1
    assert pairs >= 15


# 16. The view


def test_the_view_score_on_a_hand_made_return_matrix_with_missing_entries() -> None:
    rng = np.random.default_rng(TEST_SEEDS[2])
    returns = rng.normal(0.0, 0.03, (50, 8))
    returns[rng.random(returns.shape) < 0.2] = np.nan
    returns[0, 0] = np.nan
    noise = rng.standard_normal(returns.shape)
    sd = np.std(returns[np.isfinite(returns)])
    for c in cal.VIEW_SIZES:
        score = cal.view_score(returns, noise, c)
        assert score.shape == returns.shape
        assert not np.isfinite(score[-1]).any()
        want = c * returns[1:] / sd + math.sqrt(1 - c * c) * noise[:-1]
        np.testing.assert_allclose(score[:-1], want, rtol=0, atol=1e-15, equal_nan=True)
        assert np.array_equal(np.isfinite(score[:-1]), np.isfinite(returns[1:]))


def test_the_view_score_has_the_stated_correlation_with_the_next_return() -> None:
    rng = np.random.default_rng(TEST_SEEDS[3])
    returns = rng.standard_t(4, (1_500, 200)) * 0.03
    returns[rng.random(returns.shape) < 0.05] = np.nan
    for c in cal.VIEW_SIZES:
        score = cal.view_score(returns, rng.standard_normal(returns.shape), c)
        ok = np.isfinite(score[:-1]) & np.isfinite(returns[1:])
        corr = np.corrcoef(score[:-1][ok], returns[1:][ok])[0, 1]
        assert abs(corr - c) < 0.01, (c, corr)


def test_the_view_panel_has_two_scores_and_reads_no_flow(tiny: None, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the view must not read the flow")

    monkeypatch.setattr(cal, "synthetic_flow", boom)
    monkeypatch.setattr(cal, "flow_scores", boom)
    monkeypatch.setattr(xs2_features, "scores_from_flow", boom)
    vp = cal.view_panel(TEST_SEEDS[1], 1, 0)
    assert len(vp.scores) == 2 and vp.sp.kind == "independent"
    ret, _ = book.daily_returns(vp.sp.panel)
    for score in vp.scores:
        assert not np.isfinite(score[-1]).any()
        assert np.array_equal(np.isfinite(score[:-1]), np.isfinite(ret[1:]))
    assert not _same(vp.scores[0], vp.scores[1])
    result = cal.compute_view(TEST_SEEDS[1], 0, 0, DRAWS)
    assert result.p_boot.shape == result.p_sign.shape == result.stat.shape == (2,)
    assert np.isfinite(result.stat).all() and ((result.p_boot > 0) & (result.p_boot <= 1)).all()
    again = cal.compute_view(TEST_SEEDS[1], 0, 0, DRAWS)
    assert _same(result.stat, again.stat) and _same(result.p_boot, again.p_boot) and _same(result.p_sign, again.p_sign)
    with pytest.raises(ValueError, match="draws"):
        _REAL_VIEW(TEST_SEEDS[1], 0, 0, 0)


# 17. The guards


def test_the_guard_of_this_file_stops_a_reserved_panel() -> None:
    for seed in FIVE_SEEDS:
        with pytest.raises(RegisteredRunBlocked):
            cal.synthetic_flow(seed, 0, 0, 0)
        with pytest.raises(RegisteredRunBlocked):
            cal.compute_combo(seed, 0, 0, 0, 10)
        with pytest.raises(RegisteredRunBlocked):
            cal.view_panel(seed, 0, 0)
        with pytest.raises(RegisteredRunBlocked):
            cal.compute_view(seed, 0, 0, 10)
    with pytest.raises(RegisteredRunBlocked):
        cal.synthetic_flow(TEST_SEEDS[0], 0, 0, 0, registered=True)
    with pytest.raises(RegisteredRunBlocked):
        cal.compute_combo(TEST_SEEDS[0], 0, 0, 0, 10, registered=True)
    with pytest.raises(RegisteredRunBlocked):
        cal.view_panel(TEST_SEEDS[0], 0, 0, registered=True)
    with pytest.raises(RegisteredRunBlocked):
        cal.compute_view(TEST_SEEDS[0], 0, 0, 10, registered=True)


def test_the_real_functions_refuse_the_registered_seed_before_any_draw(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a draw was made before the refusal")

    monkeypatch.setattr(synth, "make_panel", boom)
    monkeypatch.setattr(np.random, "default_rng", boom)
    with pytest.raises(CalibrationError, match="registered seed"):
        _REAL_FLOW(xs2_declaration.CALIBRATION_SEED, 0, 0, 0)
    with pytest.raises(CalibrationError, match="registered seed"):
        _REAL_COMBO(xs2_declaration.CALIBRATION_SEED, 0, 0, 0, 10)
    with pytest.raises(CalibrationError, match="registered seed"):
        _REAL_VIEW_PANEL(xs2_declaration.CALIBRATION_SEED, 0, 0)
    with pytest.raises(CalibrationError, match="registered seed"):
        _REAL_VIEW(xs2_declaration.CALIBRATION_SEED, 0, 0, 10)
    # The seed check comes first, whatever the other arguments hold.
    with pytest.raises(CalibrationError, match="registered seed"):
        _REAL_VIEW_PANEL(xs2_declaration.CALIBRATION_SEED, 7, 0)
    with pytest.raises(CalibrationError, match="registered seed"):
        _REAL_COMBO(xs2_declaration.CALIBRATION_SEED, 7, 7, 0, 0)


def test_a_shape_index_outside_the_registered_shapes_is_refused_before_any_draw(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a draw was made before the refusal")

    monkeypatch.setattr(synth, "make_panel", boom)
    for bad in (2, -1, 7):
        with pytest.raises(ValueError, match="shape_index"):
            cal.view_panel(TEST_SEEDS[0], bad, 0)
        with pytest.raises(ValueError, match="shape_index"):
            cal.compute_view(TEST_SEEDS[0], bad, 0, 10)
        with pytest.raises(ValueError, match="shape_index"):
            _REAL_VIEW_PANEL(TEST_SEEDS[0], bad, 0)
        with pytest.raises(ValueError, match="shape_index"):
            _REAL_VIEW(TEST_SEEDS[0], bad, 0, 10)
        with pytest.raises(ValueError, match="shape_index"):
            _REAL_COMBO(TEST_SEEDS[0], 0, bad, 0, 10)
        with pytest.raises(ValueError, match="shape_index"):
            _REAL_FLOW(TEST_SEEDS[0], 0, bad, 0)
    with pytest.raises(ValueError, match="kind_index"):
        _REAL_COMBO(TEST_SEEDS[0], 2, 0, 0, 10)
    with pytest.raises(ValueError, match="draws"):
        _REAL_COMBO(TEST_SEEDS[0], 0, 0, 0, 0)


def test_the_trial_seed_refusals_of_r3() -> None:
    reserved = set(cal.RESERVED_SEEDS)
    assert reserved == {*FIVE_SEEDS[:4], *xs2_declaration.SEEDS_IN_USE}
    assert FIVE_SEEDS[4] not in reserved
    for seed in FIVE_SEEDS[:4]:
        with pytest.raises(CalibrationError):
            cal.check_trial_seed(seed)
    for seed in xs2_declaration.SEEDS_IN_USE:
        with pytest.raises(CalibrationError):
            cal.check_trial_seed(seed)
    with pytest.raises(CalibrationError, match="registered seed"):
        cal.check_trial_seed(FIVE_SEEDS[0])
    with pytest.raises(CalibrationError, match="timing seed"):
        cal.check_trial_seed(FIVE_SEEDS[3])
    for seed in TEST_SEEDS:
        cal.check_trial_seed(seed)


def _calls_inside_raises(tree: ast.AST) -> set[int]:
    inside: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.With) and any(
            isinstance(item.context_expr, ast.Call)
            and isinstance(item.context_expr.func, ast.Attribute)
            and item.context_expr.func.attr == "raises"
            for item in node.items
        ):
            inside.update(id(inner) for stmt in node.body for inner in ast.walk(stmt))
    return inside


def test_no_test_in_this_file_calls_the_registered_mode_outside_a_refusal_check() -> None:
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    inside = _calls_inside_raises(tree)
    registered_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and any(
            kw.arg == "registered" and not (isinstance(kw.value, ast.Constant) and kw.value.value is False)
            for kw in node.keywords
        )
    ]
    assert len(registered_calls) >= 4
    for call in registered_calls:
        assert id(call) in inside, f"line {call.lineno} uses the registered mode outside a refusal check"


def test_no_call_in_this_file_holds_a_reserved_seed_in_its_arguments_outside_a_refusal_check() -> None:
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    inside = _calls_inside_raises(tree)
    offenders: list[int] = []
    checked = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        checked += 1
        values = [*node.args, *(kw.value for kw in node.keywords)]
        for value in values:
            for part in ast.walk(value):
                named = (isinstance(part, ast.Name) and part.id in FIVE_NAMES) or (
                    isinstance(part, ast.Attribute) and part.attr in FIVE_NAMES
                )
                literal = isinstance(part, ast.Constant) and part.value in FIVE_LITERALS
                if (named or literal) and id(node) not in inside:
                    offenders.append(node.lineno)
    assert checked > 500
    assert offenders == [], f"calls with a reserved seed in their arguments at lines {offenders}"


# 18. Counts and lines


LEVEL = _find("tbi", L=1, H=1)[0]
GROSS = _find("clv", "rev", L=30, H=28)[0]
GROSS_B = _find("tbi", "mom", L=1, H=1, delay=1)[0]
PLACEBO_J = _find("placebo", "mom", L=1, H=1, U=30)[0]


def _arrays(panels: int = 3_000, width: int = 36) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    shape = (4, panels, width)
    return np.full(shape, 0.5), np.full(shape, 0.5), np.zeros(shape, dtype=np.float64)


def _failed(pb: np.ndarray, ps: np.ndarray, st: np.ndarray) -> list[dict[str, Any]]:
    return cal.checks_above_lines(cal.summarize(pb, ps, st))


def test_nothing_fails_on_clean_arrays_and_the_verdict_is_pass() -> None:
    failed = cal.failed_checks(cal.summarize(*_arrays()))
    assert failed == [] and cal.verdict_of(failed) == "PASS"
    assert cal.verdict_of([{"check": "level"}]) == "FAIL"


def test_the_001_line_of_a_level_checked_setting_is_74_and_the_005_line_is_285() -> None:
    pb, ps, st = _arrays()
    for array, null in ((pb, "studentized-block-bootstrap"), (ps, "book-sign-flip")):
        array[0, :74, LEVEL] = 0.005
        assert _failed(pb, ps, st) == []
        array[0, 74, LEVEL] = 0.005
        failed = _failed(pb, ps, st)
        assert len(failed) == 1
        entry = failed[0]
        assert (entry["check"], entry["null"], entry["level"]) == ("level", null, 0.01)
        assert (entry["count"], entry["line"], entry["kind"], entry["shape"]) == (75, 74, "independent", "explore")
        assert entry["setting"] == cal.SETTINGS[LEVEL].setting_id and entry["reasons"] == ["count above the line"]
        array[0, :, LEVEL] = 0.5
    pb, ps, st = _arrays()
    pb[3, :285, PLACEBO_J] = 0.04
    assert _failed(pb, ps, st) == []
    pb[3, 285, PLACEBO_J] = 0.04
    assert [(f["kind"], f["shape"], f["level"], f["count"], f["line"]) for f in _failed(pb, ps, st)] == [
        ("stressed", "sealed", 0.05, 286, 285)
    ]


def test_the_joint_line_is_51_in_the_sealed_shape_only() -> None:
    pb, ps, st = _arrays()
    pb[1, :51, LEVEL] = ps[1, :51, LEVEL] = 0.005
    pb[3, :51, PLACEBO_J] = ps[3, :51, PLACEBO_J] = 0.005
    assert _failed(pb, ps, st) == []
    pb[1, 51, LEVEL] = ps[1, 51, LEVEL] = 0.005
    failed = _failed(pb, ps, st)
    assert [(f["check"], f["null"], f["count"], f["line"], f["kind"], f["shape"]) for f in failed] == [
        ("joint", "both nulls", 52, 51, "independent", "sealed")
    ]
    pb[0, :60, LEVEL] = ps[0, :60, LEVEL] = 0.005
    pb[2, :60, PLACEBO_J] = ps[2, :60, PLACEBO_J] = 0.005
    assert len(_failed(pb, ps, st)) == 1
    # Each null alone at 0.01 in different panels is no joint rejection.
    pb2, ps2, st2 = _arrays()
    pb2[3, :70, LEVEL] = 0.005
    ps2[3, 70:140, LEVEL] = 0.005
    assert _failed(pb2, ps2, st2) == [] and cal.summarize(pb2, ps2, st2)["bothAt001"][3, LEVEL] == 0


def test_a_stressed_real_setting_has_no_per_null_line_and_the_gross_joint_line_and_the_mean_t_bound() -> None:
    pb, ps, st = _arrays()
    pb[2, :500, GROSS] = ps[2, :500, GROSS] = 0.005
    pb[3, :90, GROSS] = ps[3, :90, GROSS] = 0.005
    assert _failed(pb, ps, st) == []
    pb[3, 90, GROSS] = ps[3, 90, GROSS] = 0.005
    failed = _failed(pb, ps, st)
    assert [(f["kind"], f["shape"], f["check"], f["null"], f["count"], f["line"]) for f in failed] == [
        ("stressed", "sealed", "grossJoint", "both nulls", 91, 90)
    ]
    assert failed[0]["reasons"] == ["joint above the gross line"]
    # The same count in the independent kind is a level-checked count.
    pb3, ps3, st3 = _arrays()
    pb3[1, :52, GROSS] = ps3[1, :52, GROSS] = 0.005
    assert [f["check"] for f in _failed(pb3, ps3, st3)] == ["joint"]
    for combo in (2, 3):
        for value in (0.40, -0.40, 0.0):
            pb, ps, st = _arrays()
            st[combo, :, GROSS_B] = value
            assert _failed(pb, ps, st) == []
        for value in (0.41, -0.41):
            pb, ps, st = _arrays()
            st[combo, :, GROSS_B] = value
            failed = _failed(pb, ps, st)
            assert [(f["check"], f["null"], f["line"], f["reasons"]) for f in failed] == [
                ("meanT", "mean tested t", 0.40, ["mean t above the bound"])
            ]
            assert failed[0]["count"] == pytest.approx(value) and failed[0]["shape"] == SHAPE_OF[combo]
    for combo, j in ((0, GROSS_B), (1, GROSS_B), (2, PLACEBO_J), (3, PLACEBO_J), (0, LEVEL)):
        pb, ps, st = _arrays()
        st[combo, :, j] = 0.6
        assert _failed(pb, ps, st) == []
    pb, ps, st = _arrays()
    summary = cal.summarize(pb, ps, st)
    summary["statMean"][2, GROSS_B] = np.nan
    failed = cal.checks_above_lines(summary)
    assert len(failed) == 1 and failed[0]["check"] == "meanT" and failed[0]["count"] is None


SHAPE_OF = {2: "explore", 3: "sealed"}


def test_no_figure_above_300_fails_its_own_check_only() -> None:
    pb, ps, st = _arrays()
    for arr in (pb, ps, st):
        arr[2, :300, 5] = np.nan
    assert _failed(pb, ps, st) == [] and cal.summarize(pb, ps, st)["noFigure"][2, 5] == 300
    for arr in (pb, ps, st):
        arr[2, 300, 5] = np.nan
    failed = _failed(pb, ps, st)
    assert [(f["check"], f["kind"], f["shape"], f["count"], f["line"]) for f in failed] == [
        ("noFigure", "stressed", "explore", 301, 300)
    ]
    assert failed[0]["reasons"] == ["no figure above the line"]
    pb2, ps2, st2 = _arrays()
    for arr in (pb2, ps2, st2):
        arr[1, :301, GROSS] = np.nan
    assert [(f["kind"], f["check"]) for f in _failed(pb2, ps2, st2)] == [("independent", "noFigure")]


def test_a_panel_with_no_figure_is_no_rejection_and_is_left_out_of_the_mean() -> None:
    pb, ps, st = _arrays(10)
    pb[3, :4, 20] = ps[3, :4, 20] = 0.001
    pb[3, 4:6, 20] = ps[3, 4:6, 20] = np.nan
    st[3, 4:6, 20] = np.nan
    st[3, :4, 20] = 0.5
    st[3, 6:, 20] = 0.5
    pb[3, 8, 20] = ps[3, 8, 20] = 0.001
    st[3, 8, 20] = np.nan
    summary = cal.summarize(pb, ps, st)
    assert summary["noFigure"][3, 20] == 3
    assert summary["counts"]["bootstrap"][0.01][3, 20] == 4 and summary["counts"]["sign"][0.05][3, 20] == 4
    assert summary["bothAt001"][3, 20] == 4
    assert summary["statMean"][3, 20] == pytest.approx(0.5) and summary["statSd"][3, 20] == pytest.approx(0.0)


def test_lines_scale_with_the_panel_count_and_the_registered_lines_need_3000_panels() -> None:
    c = cal
    assert c.scaled_line(74, 3_000) == 74 and c.scaled_line(51, 3_000) == 51
    assert [c.scaled_line(x, 500) for x in (74, 285, 51, 90, 300)] == [13, 48, 9, 15, 50]
    pb, ps, st = _arrays(500)
    assert c.checks_above_lines(c.summarize(pb, ps, st), scaled=True) == []
    for count, line in ((13, 13), (14, 13)):
        pb, ps, st = _arrays(500)
        pb[0, :count, LEVEL] = 0.005
        found = c.checks_above_lines(c.summarize(pb, ps, st), scaled=True)
        assert [(f["count"], f["line"]) for f in found] == ([] if count == line else [(count, line)])
        if found:
            assert found[0]["reasons"] == ["count above the scaled line"]
    pb, ps, st = _arrays(500)
    pb[0, :49, LEVEL] = 0.04
    assert [
        (f["level"], f["count"], f["line"]) for f in c.checks_above_lines(c.summarize(pb, ps, st), scaled=True)
    ] == [(0.05, 49, 48)]
    pb, ps, st = _arrays(500)
    pb[1, :10, LEVEL] = ps[1, :10, LEVEL] = 0.005
    assert [
        (f["check"], f["count"], f["line"]) for f in c.checks_above_lines(c.summarize(pb, ps, st), scaled=True)
    ] == [("joint", 10, 9)]
    pb, ps, st = _arrays(500)
    pb[3, :16, GROSS] = ps[3, :16, GROSS] = 0.005
    assert [
        (f["check"], f["count"], f["line"]) for f in c.checks_above_lines(c.summarize(pb, ps, st), scaled=True)
    ] == [("grossJoint", 16, 15)]
    pb, ps, st = _arrays(500)
    for arr in (pb, ps, st):
        arr[2, :51, 3] = np.nan
    assert [
        (f["check"], f["count"], f["line"]) for f in c.checks_above_lines(c.summarize(pb, ps, st), scaled=True)
    ] == [("noFigure", 51, 50)]
    pb, ps, st = _arrays(500)
    st[3, :, GROSS_B] = 0.41
    assert [(f["check"], f["line"]) for f in c.checks_above_lines(c.summarize(pb, ps, st), scaled=True)] == [
        ("meanT", 0.40)
    ]
    with pytest.raises(ValueError, match="3000"):
        c.failed_checks(c.summarize(*_arrays(100)))
    with pytest.raises(ValueError, match="shape"):
        c.summarize(*_arrays(width=35))
    with pytest.raises(ValueError, match="settings"):
        c.checks_above_lines(c.summarize(*_arrays(width=100), 100))
    with pytest.raises(ValueError, match="combos"):
        c.checks_above_lines({**c.summarize(*_arrays(10)), "combos": 3})


def test_the_verdict_names_the_failed_family_and_the_setting() -> None:
    pb, ps, st = _arrays()
    pb[1, :52, LEVEL] = ps[1, :52, LEVEL] = 0.005
    failed = cal.failed_checks(cal.summarize(pb, ps, st))
    assert [f["check"] for f in failed] == ["joint"] and cal.verdict_of(failed) == "FAIL"
    assert {"kind", "shape", "setting", "check", "null", "level", "count", "line", "noFigure", "reasons"} == set(
        failed[0]
    )
    assert failed[0]["setting"] == "xs2cal-tbi-L1-mom-H1-U100-q5-d0"


def test_summarize_is_calibrate_x1_summarize_on_a_100_wide_array() -> None:
    rng = np.random.default_rng(TEST_SEEDS[1])
    shape = (4, 60, 100)
    pb, ps = rng.random(shape), rng.random(shape)
    st = rng.standard_normal(shape)
    gone = rng.random(shape) < 0.1
    pb[gone] = ps[gone] = st[gone] = np.nan
    mine = cal.summarize(pb, ps, st, 100)
    theirs = calibrate_x1.summarize(pb, ps, st)
    assert mine.keys() == theirs.keys()
    for key in mine:
        if key == "counts":
            for null in ("bootstrap", "sign"):
                for level in (0.01, 0.05):
                    assert np.array_equal(mine[key][null][level], theirs[key][null][level])
        elif isinstance(mine[key], np.ndarray):
            assert np.array_equal(mine[key], theirs[key], equal_nan=True), key
        else:
            assert mine[key] == theirs[key]
    p = np.array([[[5 / 501, 6 / 501, 25 / 501, 26 / 501, np.nan]]])
    assert cal.count_at_most(p, 0.01).tolist() == [[1, 0, 0, 0, 0]]
    assert cal.count_at_most(p, 0.05).tolist() == [[1, 1, 1, 0, 0]]


# 19. One real panel of the registered shape


def test_the_combo_arrays_on_a_real_sealed_panel(real_run: Any) -> None:
    assert real_run.p_boot.shape == real_run.p_sign.shape == real_run.stat.shape == (36,)
    finite = np.isfinite(real_run.stat)
    assert finite.sum() >= 30
    assert np.array_equal(finite, np.isfinite(real_run.p_boot)) and np.array_equal(finite, np.isfinite(real_run.p_sign))
    assert ((real_run.p_boot[finite] >= 1 / 21) & (real_run.p_boot[finite] <= 1)).all()
    assert ((real_run.p_sign[finite] >= 1 / 21) & (real_run.p_sign[finite] <= 1)).all()


# The tests added by the code review of Part 1 (edits E1 to E8 of its report).


def test_the_stream_keys_hold_the_kind_the_shape_and_the_panel_index(tiny: None) -> None:
    seed = TEST_SEEDS[2]
    for k, s, p in ((1, 0, 3), (0, 1, 2)):
        flow = cal.synthetic_flow(seed, k, s, p)
        rng = np.random.default_rng([seed, k, s, p])
        sp = synth.make_panel(rng, synth.KINDS[k], synth.SHAPES[s])
        assert _same(flow.sp.panel.close, sp.panel.close)
        for L in (1, 30):
            assert _same(flow.placebo[L], synth.placebo_scores(rng, sp, L))
        t_len = sp.panel.open.shape[0]
        assert _same(flow.log_factor, cal.ar1_matrix(rng, t_len, sp.start, cal.VOLUME_FACTOR))
        assert _same(flow.y, cal.ar1_matrix(rng, t_len, sp.start, cal.SHARE_PROCESS))
        result = cal.compute_combo(seed, k, s, p, DRAWS)
        run = _build(flow)
        p_boot, p_sign, stat, _ = _independent_nulls(run.series, [seed, k, s, p], run.ctx.panel.days, DRAWS)
        assert _same(p_boot, result.p_boot) and _same(p_sign, result.p_sign) and _same(stat, result.stat)
    for s, p in ((0, 4), (1, 5)):
        vp = cal.view_panel(seed, s, p)
        rng = np.random.default_rng([seed, 9, s, p])
        sp = synth.make_panel(rng, "independent", synth.SHAPES[s])
        assert _same(vp.sp.panel.close, sp.panel.close)
        rng.standard_normal(sp.panel.open.shape)
        rng.standard_normal(sp.panel.open.shape)
        assert vp.rng.bit_generator.state == rng.bit_generator.state


def test_the_ranks_read_the_new_panel(tiny_run: SimpleNamespace) -> None:
    flow = tiny_run.flow
    assert _same(tiny_run.ctx.rank, book.decision_ranks(flow.panel))
    assert not _same(tiny_run.ctx.rank, book.decision_ranks(flow.sp.panel))


def test_the_view_books_run_on_its_cell(tiny: None, monkeypatch: pytest.MonkeyPatch) -> None:
    cells: list[Any] = []
    real_twin = book.twin_books

    def spy(*args: Any, cell: Any) -> Any:
        cells.append(cell)
        return real_twin(*args, cell=cell)

    monkeypatch.setattr(book, "twin_books", spy)
    cal.compute_view(TEST_SEEDS[0], 0, 0, DRAWS)
    assert cells == [book.Cell("placebo", 1, 0, "mom", 1, 50, "q5", 0)] * 2


def test_the_registered_flag_reaches_the_flow_and_the_view_panel(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[bool] = []

    class Stop(Exception):
        pass

    def fake_flow(seed: int, k: int, s: int, p: int, *, registered: bool = False) -> Any:
        seen.append(registered)
        raise Stop

    def fake_view_panel(seed: int, s: int, p: int, *, registered: bool = False) -> Any:
        seen.append(registered)
        raise Stop

    monkeypatch.setattr(cal, "synthetic_flow", fake_flow)
    monkeypatch.setattr(cal, "view_panel", fake_view_panel)
    with pytest.raises(Stop):
        _REAL_COMBO(TEST_SEEDS[0], 0, 0, 0, 10, registered=True)
    with pytest.raises(Stop):
        _REAL_VIEW(TEST_SEEDS[0], 0, 0, 10, registered=True)
    assert seen == [True, True]


def test_a_series_of_exactly_30_days_has_a_figure_and_one_of_29_has_none() -> None:
    rng = np.random.default_rng(TEST_SEEDS[2])
    t_len = 60
    days = (18_262 + np.arange(t_len, dtype=np.int64)) * book.DAY_MS

    def series(n: int) -> book.Series:
        g = rng.normal(0.0, 0.01, n)
        z = np.zeros(n)
        return book.Series(
            start=t_len - n,
            gross=g,
            cost=z,
            funding=z,
            net_ex_funding=g,
            net=g,
            tested_gross=g,
            tested_funding=z,
            tested_net=g,
            held_per_day=np.ones(n, dtype=np.int64),
        )

    p_boot, p_sign, stat = cal.run_nulls(days, [series(30), series(29)], 20, np.random.default_rng(TEST_SEEDS[3]))
    assert np.isfinite([p_boot[0], p_sign[0], stat[0]]).all() and np.isnan([p_boot[1], p_sign[1], stat[1]]).all()


def test_the_sd_of_a_setting_with_two_figures_is_finite() -> None:
    pb, ps, st = _arrays(10)
    st[0, :, 0] = np.nan
    st[0, 0, 0], st[0, 1, 0] = 0.1, 0.3
    st[0, :, 1] = np.nan
    st[0, 0, 1] = 0.2
    summary = cal.summarize(pb, ps, st)
    assert summary["statSd"][0, 0] == pytest.approx(math.sqrt(0.02)) and np.isnan(summary["statSd"][0, 1])


RESERVED_FIRST = frozenset((*FIVE_LITERALS, *xs2_declaration.SEEDS_IN_USE))


@pytest.fixture(autouse=True, scope="module")
def _no_generator_on_a_reserved_seed() -> Iterator[None]:
    real = np.random.default_rng

    def guarded(seed: Any = None, *args: Any, **kwargs: Any) -> np.random.Generator:
        first = seed[0] if isinstance(seed, (list, tuple)) and len(seed) else seed
        if isinstance(first, (int, np.integer)) and int(first) in RESERVED_FIRST:
            raise RegisteredRunBlocked("a generator was built on a reserved seed")
        return real(seed, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(np.random, "default_rng", guarded)
        yield


def test_the_generator_guard_refuses_a_reserved_seed() -> None:
    for seed in RESERVED_FIRST:
        with pytest.raises(RegisteredRunBlocked):
            np.random.default_rng([seed, 0, 0, 0])


def test_the_copied_entry_equals_the_one_of_x1() -> None:
    setting = cal.SETTINGS[LEVEL]
    stub = SimpleNamespace(setting_id=setting.setting_id)
    tail = (3, "joint", "both nulls", 0.01, 52, 51, "count above the line")
    assert cal._entry("independent", "sealed", setting, *tail) == calibrate_x1._entry(
        "independent", "sealed", stub, *tail
    )
