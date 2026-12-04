"""Tests for sandbox.calibrate_c1m (Part 1: the design, the settings, one panel, the lines), on synthetic panels only.

No test here computes anything on the registered seed. An autouse fixture replaces the panel functions with guards that
raise for the registered seed or for `registered=True`, an AST test shows that no call of the registered mode lies
outside a refusal check and that no `default_rng` call draws from the registered seed, and every trial seed below is
outside every register. Most panels use the `tiny_shapes` of this file (40 coins, about 400 days) so that the tests
stay fast. One test runs a real sealed panel of the registered shape with 20 draws.
"""

from __future__ import annotations

import ast
import contextlib
import json
import math
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from sandbox import book, c1m_cells, c1m_declaration, calibrate_c1m, calibrate_x1, synth, x1_cells
from sandbox.c1m_features import RATIO_COLUMNS, funding_daily, scores_from_daily, signal_matrix
from sandbox.calibrate_c1m import CALIBRATION_SEED, CalibrationError

_REAL_COMBO = calibrate_c1m.compute_combo
_REAL_INPUTS = calibrate_c1m.synthetic_inputs
_REAL_VIEW = calibrate_c1m.compute_view
_REAL_VIEW_PANEL = calibrate_c1m.view_panel
REGISTERED_LITERAL = 20_261_210
TRIAL_SEED = 4_711
OTHER_SEED = 9_173
DRAWS = 30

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
COMBO_FIELDS = ("a_p_boot", "a_p_sign", "a_stat", "b_p_boot", "b_p_sign", "b_stat", "b_t_funding", "b_t_gross")


class RegisteredRunBlocked(AssertionError):
    """Raised by the guard when a test reaches a panel of the registered design."""


@pytest.fixture(autouse=True)
def _block_the_registered_design(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(seed: int, registered: bool) -> bool:
        return bool(registered or seed == CALIBRATION_SEED)

    def combo(
        seed: int, kind_index: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False
    ) -> Any:
        if blocked(seed, registered):
            raise RegisteredRunBlocked("a test reached a panel of the registered design")
        return _REAL_COMBO(seed, kind_index, shape_index, panel_index, draws, registered=False)

    def inputs(seed: int, kind_index: int, shape_index: int, panel_index: int, *, registered: bool = False) -> Any:
        if blocked(seed, registered):
            raise RegisteredRunBlocked("a test reached the inputs of the registered design")
        return _REAL_INPUTS(seed, kind_index, shape_index, panel_index, registered=False)

    def view(seed: int, shape_index: int, panel_index: int, draws: int, *, registered: bool = False) -> Any:
        if blocked(seed, registered):
            raise RegisteredRunBlocked("a test reached a view panel of the registered design")
        return _REAL_VIEW(seed, shape_index, panel_index, draws, registered=False)

    def view_panel(seed: int, shape_index: int, panel_index: int, *, registered: bool = False) -> Any:
        if blocked(seed, registered):
            raise RegisteredRunBlocked("a test reached a view panel of the registered design")
        return _REAL_VIEW_PANEL(seed, shape_index, panel_index, registered=False)

    monkeypatch.setattr(calibrate_c1m, "compute_combo", combo)
    monkeypatch.setattr(calibrate_c1m, "synthetic_inputs", inputs)
    monkeypatch.setattr(calibrate_c1m, "compute_view", view)
    monkeypatch.setattr(calibrate_c1m, "view_panel", view_panel)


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


def _a(signal: str, direction: str = "mom", L: int = 1, H: int = 1, U: int = 100, weights: str = "q5", delay: int = 0):
    for j, s in enumerate(calibrate_c1m.SETTINGS_A):
        if (s.signal, s.direction, s.L, s.H, s.U, s.weights, s.delay) == (signal, direction, L, H, U, weights, delay):
            return j, s
    raise KeyError(signal)


def _b(signal: str, funding_kind: int, direction: str = "mom", L: int = 1, H: int = 1, U: int = 30):
    for j, s in enumerate(calibrate_c1m.SETTINGS_B):
        if (s.signal, s.funding_kind, s.direction, s.L, s.H, s.U) == (signal, funding_kind, direction, L, H, U):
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


# Shared results (module scoped, computed with the real functions on trial seeds)


def _build_series(si: Any) -> SimpleNamespace:
    """The scores, the context, the funding frames and the series of both parts of one set of synthetic inputs, built
    by the module's own functions (the series are what `compute_combo` builds before its nulls)."""
    scores = calibrate_c1m.score_set(si)
    ctx = calibrate_c1m.panel_context(si.sp)
    zero = {None: book.zero_funding(ctx.panel)}
    series_a = calibrate_c1m.part_series(
        ctx,
        calibrate_c1m.SETTINGS_A,
        calibrate_c1m.GROUPS_A,
        calibrate_c1m.group_matrices(calibrate_c1m.SETTINGS_A, calibrate_c1m.GROUPS_A, si, scores),
        zero,
    )
    frames = {fk: calibrate_c1m.funding_frames(ctx.panel, si.bar, si.f_daily[fk]) for fk in (0, 1)}
    charged = {fk: book.funding_arrays(ctx.panel, frames[fk]) for fk in (0, 1)}
    series_b = calibrate_c1m.part_series(
        ctx,
        calibrate_c1m.SETTINGS_B,
        calibrate_c1m.GROUPS_B,
        calibrate_c1m.group_matrices(calibrate_c1m.SETTINGS_B, calibrate_c1m.GROUPS_B, si, scores),
        charged,
    )
    return SimpleNamespace(
        si=si, scores=scores, ctx=ctx, series_a=series_a, series_b=series_b, frames=frames, charged=charged
    )


@pytest.fixture(scope="module")
def tiny_run() -> Iterator[SimpleNamespace]:
    """Independent kind, explore shape, tiny: the combo twice, the inputs, scores, and the series of both parts."""
    with tiny_shapes():
        first = _REAL_COMBO(TRIAL_SEED, 0, 0, 0, DRAWS)
        repeat = _REAL_COMBO(TRIAL_SEED, 0, 0, 0, DRAWS)
        si = _REAL_INPUTS(TRIAL_SEED, 0, 0, 0)
    built = _build_series(si)
    yield SimpleNamespace(first=first, repeat=repeat, **vars(built))


@pytest.fixture(scope="module")
def stressed_run() -> Iterator[SimpleNamespace]:
    """Stressed kind, sealed shape, tiny (judge_from 150): the combo, the inputs and the series of both parts."""
    with tiny_shapes():
        combo = _REAL_COMBO(OTHER_SEED, 1, 1, 0, DRAWS)
        si = _REAL_INPUTS(OTHER_SEED, 1, 1, 0)
    built = _build_series(si)
    yield SimpleNamespace(combo=combo, **vars(built))


@pytest.fixture(scope="module")
def real_run() -> Iterator[Any]:
    """One real sealed panel (1,189 days, 370 coins) with 20 draws."""
    yield _REAL_COMBO(TRIAL_SEED, 0, 1, 0, 20)


# 1. The settings


def test_part_a_settings_in_the_stated_order() -> None:
    settings = calibrate_c1m.SETTINGS_A
    assert len(settings) == calibrate_c1m.N_A == 112
    assert all(s.part == "A" and s.funding_kind is None for s in settings)
    signals = c1m_declaration.BOOK_SIGNALS
    q5 = [(sig, d, L, H) for sig in signals for d in ("mom", "rev") for L in (1, 30) for H in (1, 28)]
    assert [(s.signal, s.direction, s.L, s.H) for s in settings[:64]] == q5
    assert all((s.U, s.weights, s.delay) == (100, "q5", 0) for s in settings[:64])
    assert [(s.signal, s.direction) for s in settings[64:80]] == [(g, d) for g in signals for d in ("mom", "rev")]
    assert all((s.L, s.H, s.U, s.weights, s.delay) == (30, 28, 100, "rk", 0) for s in settings[64:80])
    assert [(s.signal, s.direction) for s in settings[80:96]] == [(g, d) for g in signals for d in ("mom", "rev")]
    assert all((s.L, s.H, s.U, s.weights, s.delay) == (1, 1, 100, "q5", 1) for s in settings[80:96])
    placebo = [(d, L, H, U) for d in ("mom", "rev") for L in (1, 30) for H in (1, 28) for U in (30, 100)]
    assert [(s.direction, s.L, s.H, s.U) for s in settings[96:]] == placebo
    assert all(s.is_placebo and (s.weights, s.delay) == ("q5", 0) for s in settings[96:])
    assert not any(s.is_placebo for s in settings[:96])


def test_part_b_settings_in_the_stated_order() -> None:
    settings = calibrate_c1m.SETTINGS_B
    assert len(settings) == calibrate_c1m.N_B == 80
    assert all(s.part == "B" for s in settings)
    placebo = [(d, L, H, U) for d in ("mom", "rev") for L in (1, 30) for H in (1, 28) for U in (30, 100)]
    assert [(s.direction, s.L, s.H, s.U, s.funding_kind) for s in settings[:16]] == [(*p, 0) for p in placebo]
    assert [(s.direction, s.L, s.H, s.U, s.funding_kind) for s in settings[16:32]] == [(*p, 1) for p in placebo]
    assert all(s.is_placebo for s in settings[:32])
    fdelta = [(d, L, H, U) for d in ("mom", "rev") for L in (1, 7, 30) for H in (1, 28) for U in (30, 100)]
    assert [(s.direction, s.L, s.H, s.U, s.funding_kind) for s in settings[32:56]] == [(*p, 0) for p in fdelta]
    assert [(s.direction, s.L, s.H, s.U, s.funding_kind) for s in settings[56:]] == [(*p, 1) for p in fdelta]
    assert all(s.signal == "fdelta" and (s.weights, s.delay) == ("q5", 0) for s in settings[32:])


def test_ids_are_distinct_and_part_b_ids_carry_the_funding_kind() -> None:
    a, b = calibrate_c1m.SETTINGS_A, calibrate_c1m.SETTINGS_B
    ids = [s.setting_id for s in (*a, *b)]
    assert len(set(ids)) == 192
    assert not any("@" in s.setting_id for s in a)
    assert all(s.setting_id.endswith(f"@fund{s.funding_kind}") for s in b)
    for s in (*a, *b):
        cell = s.c1m_cell
        if s.is_placebo:
            assert cell is None
            assert s.setting_id.startswith(book.cell_id(s.cell))
            assert s.setting_id.startswith("x1-placebo-")
            assert s.cell == book.Cell("placebo", s.L, 0, s.direction, s.H, s.U, "q5", 0)
        else:
            assert cell is not None
            assert s.setting_id.startswith(c1m_declaration.line_id(cell))
            assert s.cell == c1m_declaration.carrier(cell)
        assert s.mom_cell.direction == "mom" and replace(s.mom_cell, direction=s.direction) == s.cell


def test_stale_lags_hand_values_and_the_declaration() -> None:
    assert _a("fdelta", L=1, H=1)[1].stale_lags == (4, 6, 8)
    assert _a("bchg", L=1, H=1)[1].stale_lags == (4, 6, 8)
    assert _a("doi", L=30, H=28)[1].stale_lags == (59, 89, 119)
    assert _a("fdelta", L=30, H=1)[1].stale_lags == (62,)
    assert _a("bchg", L=30, H=28)[1].stale_lags == (89,)
    assert _a("basis", L=1, H=1, delay=1)[1].stale_lags == (4, 5, 6)
    assert _a("taker", L=30, H=28, weights="rk")[1].stale_lags == (59, 89, 119)
    for s in (*calibrate_c1m.SETTINGS_A, *calibrate_c1m.SETTINGS_B):
        if s.c1m_cell is not None:
            assert s.stale_lags == c1m_declaration.stale_lags(s.c1m_cell)
        assert s.stale_lags == book.stale_lags(s.cell)
    rows = calibrate_c1m.design()["settingsA"] + calibrate_c1m.design()["settingsB"]
    all_settings = (*calibrate_c1m.SETTINGS_A, *calibrate_c1m.SETTINGS_B)
    assert [r["staleLags"] for r in rows] == [list(s.stale_lags) for s in all_settings]
    assert [r["id"] for r in rows] == [s.setting_id for s in all_settings]


def test_groups_share_a_book_only_when_they_share_the_score_source() -> None:
    assert len(calibrate_c1m.GROUPS_A) == 56 and len(calibrate_c1m.GROUPS_B) == 40
    for part, groups in (("A", calibrate_c1m.GROUPS_A), ("B", calibrate_c1m.GROUPS_B)):
        settings = calibrate_c1m.settings_of(part)
        assert calibrate_c1m.groups_of(part) is groups
        assert sorted(j for members in groups.values() for j in members) == list(range(len(settings)))
        for key, members in groups.items():
            assert [settings[j].direction for j in members] == ["mom", "rev"]
            assert {settings[j].group_key for j in members} == {key}
            assert key == (
                part,
                settings[members[0]].funding_kind,
                settings[members[0]].signal,
                settings[members[0]].L,
                settings[members[0]].H,
                settings[members[0]].U,
                settings[members[0]].weights,
                settings[members[0]].delay,
            )
    assert sum(k[6] == "q5" and k[7] == 0 and k[2] != "placebo" for k in calibrate_c1m.GROUPS_A) == 32
    assert sum(k[6] == "rk" for k in calibrate_c1m.GROUPS_A) == 8
    assert sum(k[7] == 1 for k in calibrate_c1m.GROUPS_A) == 8
    assert sum(k[2] == "placebo" for k in calibrate_c1m.GROUPS_A) == 8
    assert sum(k[2] == "placebo" for k in calibrate_c1m.GROUPS_B) == 16
    assert sum(k[2] == "fdelta" for k in calibrate_c1m.GROUPS_B) == 24
    # Settings with different signals share one carrier cell and still never share a group.
    doi, oipx = _a("doi")[1], _a("oipx")[1]
    assert doi.cell == oipx.cell and doi.group_key != oipx.group_key


def test_one_score_object_per_group_and_the_funding_kind_of_the_fdelta_score(tiny_run: SimpleNamespace) -> None:
    si, scores = tiny_run.si, tiny_run.scores
    for part in ("A", "B"):
        settings = calibrate_c1m.settings_of(part)
        groups = calibrate_c1m.groups_of(part)
        matrices = calibrate_c1m.group_matrices(settings, groups, si, scores)
        assert set(matrices) == set(groups)
        for key, members in groups.items():
            for j in members:
                assert calibrate_c1m.score_of(settings[j], si, scores) is matrices[key]
    a_doi, a_oipx = _a("doi")[1], _a("oipx")[1]
    assert calibrate_c1m.score_of(a_doi, si, scores) is not calibrate_c1m.score_of(a_oipx, si, scores)
    # R1: Part A reads the base funding, Part B kind 0 the same matrix, Part B kind 1 its own funding.
    fd_a = calibrate_c1m.score_of(_a("fdelta", L=30)[1], si, scores)
    fd_b0 = calibrate_c1m.score_of(_b("fdelta", 0, L=30, U=30)[1], si, scores)
    fd_b1 = calibrate_c1m.score_of(_b("fdelta", 1, L=30, U=30)[1], si, scores)
    assert fd_a is fd_b0 and fd_b1 is not fd_a and not np.array_equal(fd_a, fd_b1, equal_nan=True)
    again = scores_from_daily(si.daily[1], lookbacks=(1, 7, 30), names=("fdelta",))
    assert np.array_equal(fd_b1, signal_matrix(again, "fdelta", 30), equal_nan=True)


def test_the_check_counts_of_both_parts() -> None:
    assert calibrate_c1m.N_LEVEL_CHECKS_A == 212 * 2 * 2 * 2 == 1_696
    assert calibrate_c1m.N_JOINT_CHECKS_A == 212
    assert calibrate_c1m.N_GROSS_JOINT_CHECKS_A == 12
    assert calibrate_c1m.N_MEAN_T_CHECKS_A == 24
    assert calibrate_c1m.N_NO_FIGURE_CHECKS_A == 448
    assert calibrate_c1m.N_LEVEL_CHECKS_B == 512 and calibrate_c1m.N_JOINT_CHECKS_B == 64
    assert calibrate_c1m.N_LEVEL_SETTINGS_A == 212 and calibrate_c1m.N_GROSS_SETTINGS_A == 12
    assert calibrate_c1m.N_LEVEL_SETTINGS_B == 64


def test_the_scope_functions_on_each_family() -> None:
    for s in calibrate_c1m.SETTINGS_A:
        assert calibrate_c1m.is_level_checked("independent", s) and not calibrate_c1m.is_gross_checked("independent", s)
        assert calibrate_c1m.is_level_checked("stressed", s) == (s.signal != "oipx")
        assert calibrate_c1m.is_gross_checked("stressed", s) == (s.signal == "oipx")
        assert not calibrate_c1m.is_level_checked("drifting", s) and not calibrate_c1m.is_gross_checked("drifting", s)
        assert calibrate_c1m.scope_of("independent", s) == "level"
        assert calibrate_c1m.scope_of("stressed", s) == ("gross" if s.signal == "oipx" else "level")
        assert calibrate_c1m.scope_of("drifting", s) is None
    for s in calibrate_c1m.SETTINGS_B:
        for kind in ("independent", "stressed"):
            assert calibrate_c1m.is_level_checked(kind, s) == s.is_placebo
            assert not calibrate_c1m.is_gross_checked(kind, s)
            assert calibrate_c1m.scope_of(kind, s) == ("level" if s.is_placebo else None)
    assert sum(s.signal == "oipx" for s in calibrate_c1m.SETTINGS_A) == 12


# 2. Constants, the design and its hash, the seeds


def test_the_constants_of_the_registered_design() -> None:
    c = calibrate_c1m
    assert c.CALIBRATION_SEED == c1m_declaration.CALIBRATION_SEED == REGISTERED_LITERAL
    assert c.TIMING_SEED == 20_261_213
    assert (calibrate_x1.REGISTERED_PANELS, calibrate_x1.VIEW_PANELS) == (3_000, 500)
    assert c.REGISTERED_PANELS == 3_000 and c.VIEW_PANELS == 500 and c.REGISTERED_DRAWS == 500
    assert c.MEAN_BLOCK == 5.0 and c.LEVELS == (0.01, 0.05) and c.LINES == {0.01: 74, 0.05: 285}
    assert (c.JOINT_LINE, c.GROSS_JOINT_LINE, c.MEAN_T_BOUND, c.NO_FIGURE_LINE) == (51, 90, 0.40, 300)
    assert c.GROSS_JOINT_LINE == calibrate_x1.STRESSED_REAL_JOINT_LINE and c.JOINT_LINE == calibrate_x1.JOINT_LINE
    assert c.KINDS == ("independent", "stressed") and c.SHAPES == ("explore", "sealed")
    assert "drifting" not in c.KINDS and c.PLACEBO_LS == (1, 30)
    assert c.STUDY == "c1m-calibration" and "C1m" in c.BANNER and "synthetic" in c.BANNER
    assert (c.B_PROCESS.coefficient, c.B_PROCESS.mean, c.B_PROCESS.sd) == (0.9, 0.0, 0.003)
    assert (c.OI_START_LOG, c.OI_STEP_SD) == (13.8, 0.05)
    assert [(p.coefficient, p.mean, p.sd) for p in c.RATIO_PROCESSES.values()] == [
        (0.9, 0.0, 0.3),
        (0.9, 0.0, 0.3),
        (0.3, 0.0, 0.1),
    ]
    assert (
        tuple(c.RATIO_PROCESSES)
        == RATIO_COLUMNS
        == (
            "topTraderPositionRatio",
            "globalAccountRatio",
            "takerLongShortRatio",
        )
    )
    assert [(k.mu_mean_bps, k.mu_sd_bps, k.x_coefficient, k.x_sd_bps) for k in c.FUNDING_KINDS] == [
        (3.0, 3.0, 0.97, 3.0),
        (3.0, 10.0, 0.97, 30.0),
    ]
    assert c.BPS == 1e-4 and c.VIEW_CORRELATION == 0.5 and c.INTERVAL_HOURS == 8.0
    assert c.SETTLEMENT_OFFSETS_MS == (0, 28_800_000, 57_600_000)


def test_the_design_holds_every_constant() -> None:
    d = calibrate_c1m.design()
    assert d["study"] == "c1m-calibration" and d["seed"] == CALIBRATION_SEED and d["timingSeed"] == 20_261_213
    assert d["synthHash"] == synth.design_hash() and d["synth"] == synth.design()
    assert len(d["settingsA"]) == 112 and len(d["settingsB"]) == 80 and d["groups"] == {"A": 56, "B": 40}
    assert d["lines"] == {"0.01": 74, "0.05": 285} and d["jointLine"] == 51 and d["grossJointLine"] == 90
    assert d["meanTBound"] == 0.40 and d["noFigureLine"] == 300 and d["registeredPanels"] == 3_000
    assert d["viewPanels"] == 500 and d["draws"] == 500 and d["meanBlock"] == 5.0
    assert d["checksA"] == {"level": 1_696, "joint": 212, "grossJoint": 12, "meanT": 24, "noFigure": 448}
    assert d["checksB"] == {"level": 512, "joint": 64}
    assert d["scopeRule"] == calibrate_c1m.SCOPE_RULE and len(d["rulings"]) == 3 and len(d["drawOrder"]) == 4
    assert d["rulings"][0].startswith("R1") and d["rulings"][1].startswith("R2") and d["rulings"][2].startswith("R3")
    assert [e["name"] for e in d["inputs"]["funding"]] == ["base", "stressed"]
    assert d["view"]["setting"] == {"L": 1, "H": 1, "U": 100, "weights": "q5", "direction": "mom", "delay": 0}
    assert d["view"]["rho"] == 0.5 and d["view"]["scoreMeanBps"] == 3.0
    assert d["view"]["scoreSdBps"] == pytest.approx(math.sqrt(18.0))
    json.loads(synth.canonical_json(d))
    assert calibrate_c1m.design_hash() == calibrate_c1m.design_hash()
    assert calibrate_c1m.design_hash(100) != calibrate_c1m.design_hash(500)


def test_each_constant_moves_the_design_hash(monkeypatch: pytest.MonkeyPatch) -> None:
    c = calibrate_c1m
    base = c.design_hash()
    changes: list[tuple[Any, str, Any]] = [
        (c, "LINES", {0.01: 75, 0.05: 285}),
        (c, "LINES", {0.01: 74, 0.05: 286}),
        (c, "JOINT_LINE", 52),
        (c, "GROSS_JOINT_LINE", 91),
        (c, "MEAN_T_BOUND", 0.41),
        (c, "NO_FIGURE_LINE", 301),
        (c, "SCOPE_RULE", c.SCOPE_RULE + " (changed)"),
        (c, "TIMING_SEED", 20_261_214),
        (c, "B_PROCESS", replace(c.B_PROCESS, coefficient=0.8)),
        (c, "B_PROCESS", replace(c.B_PROCESS, mean=0.001)),
        (c, "B_PROCESS", replace(c.B_PROCESS, sd=0.004)),
        (c, "OI_START_LOG", 13.9),
        (c, "OI_STEP_SD", 0.06),
        (c, "VIEW_CORRELATION", 0.6),
        (c, "INTERVAL_HOURS", 4.0),
        (c, "BPS", 1e-5),
        (c, "PLACEBO_LS", (1, 31)),
        (c, "SETTLEMENT_OFFSETS_MS", (0, 8 * 3_600_000, 15 * 3_600_000)),
        (c, "VIEW_STREAM_CODE", 8),
        (c, "VIEW_SETTING", {**c.VIEW_SETTING, "H": 2}),
        (c, "VIEW_SETTING", {**c.VIEW_SETTING, "direction": "rev"}),
        (c, "MEAN_BLOCK", 6.0),
        (c, "LOOKBACKS", (1, 7, 31)),
        (c, "RATIO_COLUMNS", tuple(reversed(RATIO_COLUMNS))),
        (book, "MIN_STAT_DAYS", 31),
        (book, "MIN_CANDIDATES", 11),
        (book, "LAM_LAGS", 11),
    ]
    for column, process in c.RATIO_PROCESSES.items():
        for field, value in (("coefficient", process.coefficient + 0.05), ("mean", 0.1), ("sd", process.sd * 1.1)):
            changes.append(
                (
                    c,
                    "RATIO_PROCESSES",
                    MappingProxyType({**c.RATIO_PROCESSES, column: replace(process, **{field: value})}),
                )
            )
    for k, kind in enumerate(c.FUNDING_KINDS):
        for field, value in (
            ("mu_mean_bps", kind.mu_mean_bps + 1.0),
            ("mu_sd_bps", kind.mu_sd_bps + 1.0),
            ("x_coefficient", 0.96),
            ("x_sd_bps", kind.x_sd_bps + 1.0),
        ):
            edited = list(c.FUNDING_KINDS)
            edited[k] = replace(kind, **{field: value})
            changes.append((c, "FUNDING_KINDS", tuple(edited)))
    seen = {base}
    for target, name, value in changes:
        with monkeypatch.context() as patch:
            patch.setattr(target, name, value)
            moved = c.design_hash()
        assert moved != base, (name, value)
        assert moved not in seen, (name, value)
        seen.add(moved)
    assert c.design_hash() == base


def test_the_design_names_the_ratio_order_the_statistic_constants_and_one_lookback_constant() -> None:
    d = calibrate_c1m.design()
    assert d["ratioOrder"] == list(RATIO_COLUMNS) == list(calibrate_c1m.RATIO_PROCESSES)
    assert (d["minStatDays"], d["minCandidates"], d["lamLags"]) == (30, 10, 10)
    assert (book.MIN_STAT_DAYS, book.MIN_CANDIDATES, book.LAM_LAGS) == (30, 10, 10)
    assert calibrate_c1m.LOOKBACKS == (1, 7, 30) and d["lookbacks"] == [1, 7, 30]


def test_the_seed_rules_of_r2() -> None:
    c = calibrate_c1m
    assert c.TIMING_SEED not in c1m_declaration.SEEDS_IN_USE
    assert c.TIMING_SEED not in (c.CALIBRATION_SEED, c1m_declaration.MODULE_SEED, c1m_declaration.SIGN_SEED)
    assert set(c.RESERVED_SEEDS) == {
        c.CALIBRATION_SEED,
        c1m_declaration.MODULE_SEED,
        c1m_declaration.SIGN_SEED,
        c.TIMING_SEED,
        *c1m_declaration.SEEDS_IN_USE,
    }
    assert (c1m_declaration.MODULE_SEED, c1m_declaration.SIGN_SEED) == (20_261_211, 20_261_212)
    for seed in c.RESERVED_SEEDS:
        with pytest.raises(CalibrationError):
            c.check_trial_seed(seed)
    with pytest.raises(CalibrationError, match="registered seed"):
        c.check_trial_seed(c.CALIBRATION_SEED)
    with pytest.raises(CalibrationError, match="timing seed"):
        c.check_trial_seed(c.TIMING_SEED)
    for seed in (TRIAL_SEED, OTHER_SEED, 1):
        c.check_trial_seed(seed)
    assert TRIAL_SEED not in c.RESERVED_SEEDS and OTHER_SEED not in c.RESERVED_SEEDS


# 3. The guard tests of the registered seed


def test_the_guard_of_this_file_stops_a_registered_panel() -> None:
    with pytest.raises(RegisteredRunBlocked):
        calibrate_c1m.compute_combo(CALIBRATION_SEED, 0, 0, 0, 10)
    with pytest.raises(RegisteredRunBlocked):
        calibrate_c1m.compute_combo(5, 0, 0, 0, 10, registered=True)
    with pytest.raises(RegisteredRunBlocked):
        calibrate_c1m.synthetic_inputs(CALIBRATION_SEED, 0, 0, 0)
    with pytest.raises(RegisteredRunBlocked):
        calibrate_c1m.synthetic_inputs(5, 0, 0, 0, registered=True)
    with pytest.raises(RegisteredRunBlocked):
        calibrate_c1m.compute_view(CALIBRATION_SEED, 0, 0, 10)
    with pytest.raises(RegisteredRunBlocked):
        calibrate_c1m.compute_view(5, 0, 0, 10, registered=True)
    with pytest.raises(RegisteredRunBlocked):
        calibrate_c1m.view_panel(CALIBRATION_SEED, 0, 0)


def test_the_real_functions_refuse_the_registered_seed_before_any_draw(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(calibrate_c1m, "view_panel", _REAL_VIEW_PANEL)
    with pytest.raises(CalibrationError, match="registered seed"):
        _REAL_COMBO(CALIBRATION_SEED, 0, 0, 0, 10)
    with pytest.raises(CalibrationError, match="registered seed"):
        _REAL_INPUTS(CALIBRATION_SEED, 0, 0, 0)
    with pytest.raises(CalibrationError, match="registered seed"):
        _REAL_VIEW(CALIBRATION_SEED, 0, 0, 10)
    with pytest.raises(CalibrationError, match="registered seed"):
        _REAL_VIEW_PANEL(CALIBRATION_SEED, 0, 0)


def test_no_test_in_this_file_calls_the_registered_mode_or_draws_from_the_registered_seed() -> None:
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    inside_raises: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.With) and any(
            isinstance(item.context_expr, ast.Call)
            and isinstance(item.context_expr.func, ast.Attribute)
            and item.context_expr.func.attr == "raises"
            for item in node.items
        ):
            inside_raises.update(id(inner) for stmt in node.body for inner in ast.walk(stmt))
    registered_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and any(
            kw.arg == "registered" and not (isinstance(kw.value, ast.Constant) and kw.value.value is False)
            for kw in node.keywords
        )
    ]
    assert len(registered_calls) >= 3
    for call in registered_calls:
        assert id(call) in inside_raises, f"line {call.lineno} uses the registered mode outside a refusal check"
    rng_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Attribute) and node.func.attr == "default_rng")
            or (isinstance(node.func, ast.Name) and node.func.id == "default_rng")
        )
    ]
    assert len(rng_calls) >= 3
    for call in rng_calls:
        for part in ast.walk(call):
            named = (isinstance(part, ast.Name) and part.id == "CALIBRATION_SEED") or (
                isinstance(part, ast.Attribute) and part.attr == "CALIBRATION_SEED"
            )
            literal = isinstance(part, ast.Constant) and part.value == REGISTERED_LITERAL
            assert not named and not literal, f"line {call.lineno} draws from the registered seed"


# 4. The synthetic inputs and the draw order


def test_two_calls_on_a_trial_seed_give_identical_arrays(tiny_run: SimpleNamespace) -> None:
    for name in COMBO_FIELDS:
        a, b = getattr(tiny_run.first, name), getattr(tiny_run.repeat, name)
        assert a.dtype == np.float64 and np.array_equal(a, b, equal_nan=True), name


def _by_hand_ar1(sp: synth.SynthPanel, innov: np.ndarray, start: np.ndarray, phi: float, sd: float, mean: float):
    out = np.full(innov.shape, np.nan)
    step = sd * math.sqrt(1.0 - phi * phi)
    for i in range(innov.shape[1]):
        for d in range(int(sp.start[i]), int(sp.end[i])):
            dev = sd * start[i] if d == sp.start[i] else phi * (out[d - 1, i] - mean) + step * innov[d, i]
            out[d, i] = mean + dev
    return out


def test_the_main_stream_follows_the_stated_order(tiny: None) -> None:
    si = _REAL_INPUTS(TRIAL_SEED, 0, 0, 0)
    rng = np.random.default_rng([TRIAL_SEED, 0, 0, 0])
    sp = synth.make_panel(rng, "independent", "explore")
    placebo = {L: synth.placebo_scores(rng, sp, L) for L in (1, 30)}
    for L in (1, 30):
        assert np.array_equal(si.placebo[L], placebo[L], equal_nan=True)
    assert np.array_equal(si.sp.panel.close, sp.panel.close, equal_nan=True)
    t_len, n = sp.panel.open.shape
    innov = rng.standard_normal((t_len, n))
    start = rng.standard_normal(n)
    b = _by_hand_ar1(sp, innov, start, 0.9, 0.003, 0.0)
    np.testing.assert_allclose(si.b, b, rtol=0, atol=1e-15, equal_nan=True)
    # On the coin's first bar day the value is s times the starting value, the innovation of that row is not used.
    np.testing.assert_allclose(si.b[sp.start, np.arange(n)], 0.003 * start, rtol=0, atol=1e-18)
    steps = rng.standard_normal((t_len, n))
    ln_oi = np.full((t_len, n), np.nan)
    for i in range(n):
        for d in range(int(sp.start[i]), int(sp.end[i])):
            ln_oi[d, i] = 13.8 if d == sp.start[i] else ln_oi[d - 1, i] + 0.05 * steps[d, i]
    np.testing.assert_allclose(si.ln_oi, ln_oi, rtol=0, atol=1e-12, equal_nan=True)
    for column, (phi, sd) in zip(RATIO_COLUMNS, ((0.9, 0.3), (0.9, 0.3), (0.3, 0.1)), strict=True):
        innov = rng.standard_normal((t_len, n))
        start = rng.standard_normal(n)
        np.testing.assert_allclose(
            si.ln_ratio[column], _by_hand_ar1(sp, innov, start, phi, sd, 0.0), rtol=0, atol=1e-14, equal_nan=True
        )
    for k, (mu_sd, x_sd) in enumerate(((3.0, 3.0), (10.0, 30.0))):
        frng = np.random.default_rng([TRIAL_SEED, 0, 0, 0, 1, k])
        mu = (3.0 + mu_sd * frng.standard_normal(n)) * 1e-4
        innov = frng.standard_normal((t_len, n))
        start = frng.standard_normal(n)
        x = _by_hand_ar1(sp, innov, start, 0.97, x_sd * 1e-4, 0.0)
        np.testing.assert_allclose(si.f_daily[k], mu[None, :] + x, rtol=0, atol=1e-14, equal_nan=True)


def test_a_change_of_the_funding_kind_1_constants_leaves_the_other_streams_alone(
    tiny: None, tiny_run: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _REAL_INPUTS(TRIAL_SEED, 0, 0, 0)
    changed = (calibrate_c1m.FUNDING_KINDS[0], replace(calibrate_c1m.FUNDING_KINDS[1], mu_mean_bps=4.0, x_sd_bps=31.0))
    monkeypatch.setattr(calibrate_c1m, "FUNDING_KINDS", changed)
    after = _REAL_INPUTS(TRIAL_SEED, 0, 0, 0)
    for name in ("open", "high", "low", "close", "volume", "quote_volume"):
        assert np.array_equal(getattr(before.sp.panel, name), getattr(after.sp.panel, name), equal_nan=True)
    for L in (1, 30):
        assert np.array_equal(before.placebo[L], after.placebo[L], equal_nan=True)
    assert np.array_equal(before.b, after.b, equal_nan=True) and np.array_equal(
        before.ln_oi, after.ln_oi, equal_nan=True
    )
    for column in RATIO_COLUMNS:
        assert np.array_equal(before.ln_ratio[column], after.ln_ratio[column], equal_nan=True)
    assert np.array_equal(before.f_daily[0], after.f_daily[0], equal_nan=True)
    assert np.array_equal(before.daily[0].funding_sum, after.daily[0].funding_sum)
    assert not np.array_equal(before.f_daily[1], after.f_daily[1], equal_nan=True)
    result = _REAL_COMBO(TRIAL_SEED, 0, 0, 0, DRAWS)
    for name in ("a_p_boot", "a_p_sign", "a_stat"):
        assert np.array_equal(getattr(result, name), getattr(tiny_run.first, name), equal_nan=True), name
    k0 = [j for j, s in enumerate(calibrate_c1m.SETTINGS_B) if s.funding_kind == 0]
    k1 = [j for j, s in enumerate(calibrate_c1m.SETTINGS_B) if s.funding_kind == 1]
    for name in ("b_p_boot", "b_p_sign", "b_stat", "b_t_funding", "b_t_gross"):
        assert np.array_equal(getattr(result, name)[k0], getattr(tiny_run.first, name)[k0], equal_nan=True), name
    assert not np.array_equal(result.b_stat[k1], tiny_run.first.b_stat[k1], equal_nan=True)


def test_the_synthetic_inputs_have_the_stated_form(tiny_run: SimpleNamespace, stressed_run: SimpleNamespace) -> None:
    for si in (tiny_run.si, stressed_run.si):
        sp, bar = si.sp, si.bar
        assert np.array_equal(bar, book.has_bar(sp.panel))
        first_day = sp.start
        for matrix in (si.b, si.ln_oi, *si.ln_ratio.values(), *si.f_daily):
            assert np.isnan(matrix[~bar]).all() and np.isfinite(matrix[bar]).all()
        assert (si.ln_oi[first_day, np.arange(len(first_day))] == 13.8).all()
        for d in si.daily:
            assert np.isnan(d.spot_close[~bar]).all() and np.isnan(d.oi[~bar]).all()
            assert (d.multiplier == 1.0).all() and d.multiplier.shape == (bar.shape[1],)
            np.testing.assert_allclose(d.spot_close[bar] * np.exp(si.b[bar]), sp.panel.close[bar], rtol=1e-12)
            np.testing.assert_allclose(d.oi[bar], np.exp(si.ln_oi[bar]), rtol=0, atol=0)
            assert np.array_equal(d.funding_ok, bar)
            assert (d.funding_sum[~bar] == 0.0).all()
            for column in RATIO_COLUMNS:
                assert d.lncount[column].dtype == np.int64
                assert set(np.unique(d.lncount[column])) <= {0, 288}
                assert (d.lncount[column][bar] == 288).all() and (d.lncount[column][~bar] == 0).all()
                assert (d.lnsum[column][~bar] == 0.0).all()
                np.testing.assert_allclose(d.lnsum[column][bar], 288.0 * si.ln_ratio[column][bar], rtol=1e-15)
        assert not np.array_equal(si.daily[0].funding_sum, si.daily[1].funding_sum)
        assert np.array_equal(si.daily[0].oi, si.daily[1].oi, equal_nan=True)
        np.testing.assert_allclose(si.daily[0].funding_sum[bar], si.f_daily[0][bar], rtol=1e-14)
    # The stressed panel has a coin that ends before the panel does (a delisted coin), and the mask follows it.
    sp = stressed_run.si.sp
    assert (sp.end < sp.panel.open.shape[0]).any() and sp.delisted.any()


def test_moments_of_the_pieces_on_a_large_fake_life_mask() -> None:
    rng = np.random.default_rng([OTHER_SEED, 5])
    first = np.zeros(400, dtype=np.int64)
    b = calibrate_c1m.ar1_matrix(rng, 2_000, first, calibrate_c1m.B_PROCESS)
    assert b.std() == pytest.approx(0.003, rel=0.05) and abs(b.mean()) < 3e-4
    taker = calibrate_c1m.ar1_matrix(rng, 2_000, first, calibrate_c1m.RATIO_PROCESSES["takerLongShortRatio"])
    rho = np.corrcoef(taker[1:].ravel(), taker[:-1].ravel())[0, 1]
    assert rho == pytest.approx(0.3, abs=0.05)
    assert taker.std() == pytest.approx(0.1, rel=0.05)
    key = [OTHER_SEED, 12]
    f = calibrate_c1m.funding_matrix(np.random.default_rng(key), 2_000, first, calibrate_c1m.FUNDING_KINDS[0])
    mu = (3.0 + 3.0 * np.random.default_rng(key).standard_normal(400)) * 1e-4
    assert mu.std() == pytest.approx(3e-4, rel=0.1) and mu.mean() == pytest.approx(3e-4, abs=0.3e-4)
    assert f.mean() == pytest.approx(3e-4, rel=0.1)
    assert (f.mean(axis=0) - mu).std() < 1e-4
    assert (f - f.mean(axis=0)).std() == pytest.approx(3e-4, rel=0.1)
    walk = calibrate_c1m.log_walk_matrix(rng, 2_000, np.full(400, 50), 13.8, 0.05)
    assert (walk[50] == 13.8).all() and (walk[51] != 13.8).all()
    assert np.diff(walk[50:], axis=0).std() == pytest.approx(0.05, rel=0.05)
    # A late first day: the value on that day is the starting value and the innovation of the row is not used.
    late = calibrate_c1m.ar1_matrix(np.random.default_rng([OTHER_SEED, 6]), 60, np.full(5, 20), calibrate_c1m.B_PROCESS)
    check = np.random.default_rng([OTHER_SEED, 6])
    check.standard_normal((60, 5))
    np.testing.assert_allclose(late[20], 0.003 * check.standard_normal(5), rtol=0, atol=1e-18)


def test_the_funding_frames_and_the_charged_arrays(tiny_run: SimpleNamespace) -> None:
    si, frames, charged = tiny_run.si, tiny_run.frames, tiny_run.charged
    panel = si.sp.panel
    for fk in (0, 1):
        for i, symbol in enumerate(panel.symbols):
            frame = frames[fk][symbol]
            assert list(frame.columns) == ["time", "rate", "intervalHours"]
            assert (frame["intervalHours"] == 8.0).all()
            days = np.flatnonzero(si.bar[:, i])
            assert len(frame) == 3 * len(days)
            times = frame["time"].to_numpy().reshape(-1, 3)
            assert (times % book.DAY_MS == np.array([0, 28_800_000, 57_600_000])).all()
            assert np.array_equal(times[:, 0], panel.days[days])
            rates = frame["rate"].to_numpy().reshape(-1, 3)
            np.testing.assert_allclose(rates.sum(axis=1), si.f_daily[fk][days, i], rtol=1e-14)
        rate_open, rate_intraday = charged[fk]
        third = np.where(si.bar, si.f_daily[fk] / 3.0, 0.0)
        np.testing.assert_allclose(rate_open, third, rtol=0, atol=1e-18)
        np.testing.assert_allclose(rate_intraday, third + third, rtol=0, atol=1e-18)


# 5. R3: the direct daily arrays against the study's first layer


def test_the_direct_funding_arrays_equal_the_study_funding_daily(
    tiny_run: SimpleNamespace, stressed_run: SimpleNamespace
) -> None:
    saw_early_end = False
    for si in (tiny_run.si, stressed_run.si):
        panel = si.sp.panel
        frames = calibrate_c1m.funding_frames(panel, si.bar, si.f_daily[0])
        fd = funding_daily(frames, panel)
        direct = si.daily[0]
        np.testing.assert_allclose(direct.funding_sum, fd.sums, rtol=0, atol=1e-15)
        assert np.array_equal(direct.funding_ok[si.bar], fd.ok[si.bar]) and fd.ok[si.bar].all()
        # The study's flag outside a coin's life: true, except False on the first day after the life of a coin that
        # ends before the panel's last day (the one gap of kind c at the close of the last bar).
        t_len = panel.open.shape[0]
        for i in range(panel.open.shape[1]):
            outside = np.flatnonzero(~si.bar[:, i])
            end = int(si.sp.end[i])
            expected = np.ones(len(outside), dtype=bool)
            if end < t_len:
                expected[outside == end] = False
                saw_early_end = True
            first_day = int(si.sp.start[i])
            before = outside[outside < first_day]
            assert fd.ok[before, i].all()
            assert np.array_equal(fd.ok[outside, i][outside >= end], expected[outside >= end])
        kinds = {k: sum(c[k] for c in fd.gaps.values()) for k in ("a", "b")}
        assert kinds == {"a": 0, "b": 0}
        # The scores built from the direct arrays are those built from the study's arrays, bit for bit.
        study = replace(direct, funding_sum=fd.sums, funding_ok=fd.ok)
        mine = scores_from_daily(direct, lookbacks=(1, 7, 30), names=("fund", "fdelta"))
        theirs = scores_from_daily(study, lookbacks=(1, 7, 30), names=("fund", "fdelta"))
        for name in ("fund", "fdelta"):
            for L in (1, 7, 30):
                assert np.array_equal(signal_matrix(mine, name, L), signal_matrix(theirs, name, L), equal_nan=True)
    assert saw_early_end


def test_a_00_settlement_lands_in_rate_open_and_the_others_in_rate_intraday() -> None:
    rng = np.random.default_rng([OTHER_SEED, 7])
    panel, hand = _hand_panel(rng)
    frames = _hand_frames(panel, hand)
    rate_open, rate_intraday = book.funding_arrays(panel, frames)
    np.testing.assert_allclose(rate_open, hand["r00"], rtol=0, atol=1e-18)
    np.testing.assert_allclose(rate_intraday, hand["r08"] + hand["r16"], rtol=0, atol=1e-18)


# 6. The scores are the study's


def test_the_scores_handed_to_the_books_are_the_study_scores(tiny_run: SimpleNamespace) -> None:
    si = tiny_run.si
    fresh = scores_from_daily(si.daily[0], lookbacks=(1, 7, 30))
    for signal in c1m_declaration.BOOK_SIGNALS:
        for L in (1, 30):
            _, setting = _a(signal, L=L, H=1)
            handed = calibrate_c1m.score_of(setting, si, tiny_run.scores)
            assert handed is signal_matrix(tiny_run.scores.base, signal, L)
            assert np.array_equal(handed, signal_matrix(fresh, signal, L), equal_nan=True)
    for L in (1, 30):
        doi = signal_matrix(fresh, "doi", L)
        direction = np.sign(book.signal(si.sp.panel, "ret", L, 0))
        assert np.array_equal(signal_matrix(fresh, "oipx", L), doi * direction, equal_nan=True)
        _, placebo = _a("placebo", L=L, H=1, U=30)
        assert calibrate_c1m.score_of(placebo, si, tiny_run.scores) is si.placebo[L]


# 7. The tie to the study's engine (explore panel, judge_from 0)


def _zero_cost_base(panel: book.Panel, funding: Any) -> x1_cells.Prepared:
    return replace(x1_cells.prepare_panel(panel, funding), cost50=book.zero_cost(panel))


def test_the_books_equal_those_of_the_study_cell_engine(tiny_run: SimpleNamespace) -> None:
    si, ctx = tiny_run.si, tiny_run.ctx
    base = _zero_cost_base(ctx.panel, {})
    matrices = calibrate_c1m.group_matrices(calibrate_c1m.SETTINGS_A, calibrate_c1m.GROUPS_A, si, tiny_run.scores)
    zero = book.zero_funding(ctx.panel)
    for signal, L, lags in (("fdelta", 30, 1), ("basis", 1, 3)):
        for direction in ("mom", "rev"):
            j, setting = _a(signal, direction, L=L, H=1)
            score = matrices[setting.group_key]
            _, theirs_book, theirs_twins = c1m_cells._cell_books(base, score, setting.cell)
            assert len(theirs_twins) == lags
            mom_book, mom_twins = calibrate_c1m.group_books(ctx, setting, score, *zero)
            if direction == "rev":
                mine_book, mine_twins = book.mirror(mom_book), tuple(book.mirror(b) for b in mom_twins)
            else:
                mine_book, mine_twins = mom_book, mom_twins
            assert _books_equal(mine_book, theirs_book)
            assert all(_books_equal(a, b) for a, b in zip(mine_twins, theirs_twins, strict=True))
            expected = book.build_series(theirs_book, theirs_twins)
            got = tiny_run.series_a[j]
            assert got.start == expected.start and np.array_equal(got.tested_net, expected.tested_net)
    # Part B, a placebo setting of funding kind 1: the same frames feed both paths.
    base1 = _zero_cost_base(ctx.panel, tiny_run.frames[1])
    for direction in ("mom", "rev"):
        j, setting = _b("placebo", 1, direction, L=30, H=28, U=100)
        score = calibrate_c1m.score_of(setting, si, tiny_run.scores)
        _, theirs_book, theirs_twins = c1m_cells._cell_books(base1, score, setting.cell)
        mom_book, mom_twins = calibrate_c1m.group_books(ctx, setting, score, *tiny_run.charged[1])
        mine_book = book.mirror(mom_book) if direction == "rev" else mom_book
        assert _books_equal(mine_book, theirs_book)
        expected = book.build_series(theirs_book, theirs_twins)
        assert np.array_equal(tiny_run.series_b[j].tested_net, expected.tested_net)


def test_a_c1m_setting_gives_the_tested_net_and_t_of_score_book_cell(tiny_run: SimpleNamespace) -> None:
    ctx = tiny_run.ctx
    prep = c1m_cells.prepare_c1m(ctx.panel, {}, tiny_run.scores.base, scores_panel=ctx.panel)
    prep = replace(prep, base=replace(prep.base, cost50=book.zero_cost(ctx.panel)))
    signs, blocks = x1_cells.sign_matrix(ctx.panel.days, 41_001, draws=20)
    checked = 0
    for signal, direction in (("basis", "mom"), ("doi", "rev"), ("fdelta", "mom")):
        j, setting = _a(signal, direction, L=1, H=1)
        cell = setting.c1m_cell
        assert cell is not None
        result = c1m_cells.score_book_cell(
            prep, cell, module_seed=31_337, sign_signs=signs, sign_blocks=blocks, draws=20
        )
        assert result.status == x1_cells.STATUS_OK and result.tested_net is not None
        assert np.array_equal(result.tested_net, tiny_run.series_a[j].tested_net)
        assert result.observed == tiny_run.first.a_stat[j]
        checked += 1
    assert checked == 3


# 8. Part B


def test_with_funding_forced_to_zero_a_part_b_placebo_series_equals_part_a(tiny_run: SimpleNamespace) -> None:
    si, ctx = tiny_run.si, tiny_run.ctx
    zero = {0: book.zero_funding(ctx.panel), 1: book.zero_funding(ctx.panel)}
    series = calibrate_c1m.part_series(
        ctx,
        calibrate_c1m.SETTINGS_B,
        calibrate_c1m.GROUPS_B,
        calibrate_c1m.group_matrices(calibrate_c1m.SETTINGS_B, calibrate_c1m.GROUPS_B, si, tiny_run.scores),
        zero,
    )
    checked = 0
    for j, setting in enumerate(calibrate_c1m.SETTINGS_B[:32]):
        ja, _ = _a("placebo", setting.direction, L=setting.L, H=setting.H, U=setting.U)
        assert np.array_equal(series[j].tested_net, tiny_run.series_a[ja].tested_net)
        assert series[j].start == tiny_run.series_a[ja].start
        checked += 1
    assert checked == 32
    # With the charged funding the series have the same start and length and differ in value.
    j, setting = _b("placebo", 1, "mom", L=1, H=1, U=100)
    ja, _ = _a("placebo", "mom", L=1, H=1, U=100)
    assert len(tiny_run.series_b[j].tested_net) == len(tiny_run.series_a[ja].tested_net)
    assert not np.array_equal(tiny_run.series_b[j].tested_net, tiny_run.series_a[ja].tested_net)


# CHOICE: 90 days instead of the brief's 40, because `book.decision_ranks` needs a history of quote volume before a coin
# has a rank, and on 40 days only 9 days have a book (a test asserts more than 20 days with a charge).
def _hand_panel(rng: np.random.Generator, n_coins: int = 12, n_days: int = 90) -> tuple[book.Panel, dict[str, Any]]:
    days = (synth.PANEL_START_DAY + np.arange(n_days, dtype=np.int64)) * book.DAY_MS
    ret = rng.normal(0.0, 0.02, (n_days, n_coins))
    close = 100.0 * np.cumprod(1.0 + ret, axis=0)
    opens = np.vstack([np.full((1, n_coins), 100.0), close[:-1]])
    volume = 10.0 + rng.random((n_days, n_coins))
    panel = book.Panel(
        days=days,
        symbols=tuple(f"C{i:02d}USDT" for i in range(n_coins)),
        open=opens,
        high=np.maximum(opens, close) * 1.01,
        low=np.minimum(opens, close) * 0.99,
        close=close,
        volume=volume,
        quote_volume=close * volume,
    )
    hand = {
        "r00": rng.normal(0.0, 1e-4, (n_days, n_coins)),
        "r08": rng.normal(0.0, 1e-4, (n_days, n_coins)),
        "r16": rng.normal(0.0, 1e-4, (n_days, n_coins)),
        "score": rng.standard_normal((n_days, n_coins)),
    }
    return panel, hand


def _hand_frames(panel: book.Panel, hand: dict[str, Any]) -> dict[str, pd.DataFrame]:
    frames = {}
    for i, symbol in enumerate(panel.symbols):
        times, rates = [], []
        for d, day in enumerate(panel.days):
            for offset, key in ((0, "r00"), (8 * 3_600_000, "r08"), (16 * 3_600_000, "r16")):
                times.append(int(day) + offset)
                rates.append(hand[key][d, i])
        frames[symbol] = pd.DataFrame({"time": times, "rate": rates, "intervalHours": 8.0})
    return frames


def test_the_cell_book_funding_equals_the_hand_sum_of_rate_times_weight() -> None:
    rng = np.random.default_rng([OTHER_SEED, 8])
    panel, hand = _hand_panel(rng)
    frames = _hand_frames(panel, hand)
    rate_open, rate_intraday = book.funding_arrays(panel, frames)
    returns, last_bar = book.daily_returns(panel)
    ctx = calibrate_c1m.PanelContext(
        panel=panel,
        judge_from=0,
        returns=returns,
        last_bar=last_bar,
        rank=book.decision_ranks(panel),
        cost=book.zero_cost(panel),
    )
    setting = calibrate_c1m.Setting("B", "placebo", "mom", 1, 1, 100, "q5", 0, 0)
    cell_book, twins = calibrate_c1m.group_books(ctx, setting, hand["score"], rate_open, rate_intraday)
    n_days = len(panel.days)
    weight, nonzero = cell_book.W, 0
    for f in range(1, n_days):
        before_trade = weight[f - 1] * (1.0 + returns[f - 1])
        expected = float((hand["r00"][f] * before_trade).sum() + ((hand["r08"][f] + hand["r16"][f]) * weight[f]).sum())
        assert cell_book.funding[f] == pytest.approx(expected, rel=1e-12, abs=1e-15)
        nonzero += expected != 0.0
    assert nonzero > 20
    # Each twin book is charged the same rates on its own holdings.
    for twin in twins:
        for f in range(1, n_days):
            before_trade = twin.W[f - 1] * (1.0 + returns[f - 1])
            expected = float(
                (hand["r00"][f] * before_trade).sum() + ((hand["r08"][f] + hand["r16"][f]) * twin.W[f]).sum()
            )
            assert twin.funding[f] == pytest.approx(expected, rel=1e-12, abs=1e-15)


# 9. The combo and the view


def test_the_combo_arrays_on_a_real_sealed_panel(real_run: Any) -> None:
    r = real_run
    for name in COMBO_FIELDS:
        assert getattr(r, name).dtype == np.float64
    assert r.a_p_boot.shape == r.a_p_sign.shape == r.a_stat.shape == (112,)
    for name in ("b_p_boot", "b_p_sign", "b_stat", "b_t_funding", "b_t_gross"):
        assert getattr(r, name).shape == (80,)
    assert np.isfinite(r.a_stat).sum() >= 100 and np.isfinite(r.b_stat).sum() >= 70
    for p, stat in ((r.a_p_boot, r.a_stat), (r.a_p_sign, r.a_stat), (r.b_p_boot, r.b_stat), (r.b_p_sign, r.b_stat)):
        assert np.array_equal(np.isfinite(p), np.isfinite(stat))
        assert ((p[np.isfinite(p)] > 0.0) & (p[np.isfinite(p)] <= 1.0)).all()
    # t_funding and t_gross follow the figure of the setting.
    assert not (np.isfinite(r.b_t_funding) & ~np.isfinite(r.b_stat)).any()
    assert not (np.isfinite(r.b_t_gross) & ~np.isfinite(r.b_stat)).any()
    assert set(r.seconds) == {"inputs", "scores", "a_books", "a_nulls", "b_books", "b_nulls"}
    assert all(v >= 0.0 for v in r.seconds.values())
    # A Part B placebo setting has a figure exactly when the same Part A placebo setting has one.
    for j, setting in enumerate(calibrate_c1m.SETTINGS_B[:32]):
        ja, _ = _a("placebo", setting.direction, L=setting.L, H=setting.H, U=setting.U)
        assert math.isnan(r.b_stat[j]) == math.isnan(r.a_stat[ja])


def test_a_stressed_panel_runs_and_the_placebo_figures_agree_between_parts(stressed_run: SimpleNamespace) -> None:
    r = stressed_run.combo
    assert np.isfinite(r.a_stat).sum() > 80
    for j, setting in enumerate(calibrate_c1m.SETTINGS_B[:32]):
        ja, _ = _a("placebo", setting.direction, L=setting.L, H=setting.H, U=setting.U)
        assert math.isnan(r.b_stat[j]) == math.isnan(r.a_stat[ja])
    assert not (np.isfinite(r.b_t_gross) & ~np.isfinite(r.b_stat)).any()


def test_compute_combo_checks_its_arguments(tiny: None) -> None:
    with pytest.raises(ValueError, match="draws"):
        _REAL_COMBO(TRIAL_SEED, 0, 0, 0, 0)
    with pytest.raises(ValueError, match="kind_index"):
        _REAL_COMBO(TRIAL_SEED, 2, 0, 0, 10)
    with pytest.raises(ValueError, match="kind_index"):
        _REAL_COMBO(TRIAL_SEED, 0, 2, 0, 10)


def test_the_view_score_has_the_stated_correlation_with_the_next_funding() -> None:
    rng = np.random.default_rng([OTHER_SEED, 9])
    f = calibrate_c1m.funding_matrix(rng, 1_000, np.zeros(300, dtype=np.int64), calibrate_c1m.FUNDING_KINDS[0])
    noise = rng.standard_normal(f.shape)
    score = calibrate_c1m.view_score(f, noise)
    mean, sd = calibrate_c1m.view_moments()
    assert mean == pytest.approx(3e-4) and sd == pytest.approx(math.sqrt(18.0) * 1e-4)
    z = (f - mean) / sd
    sample = np.corrcoef(score.ravel(), f.ravel())[0, 1]
    assert sample == pytest.approx(0.5 * z.std() / score.std(), abs=0.01)
    assert sample == pytest.approx(0.5, abs=0.05)
    assert score.std() == pytest.approx(math.sqrt(0.25 * z.var() + 0.75), abs=0.02)


def test_the_view_panel_score_is_finite_where_the_coin_has_a_bar_on_days_t_and_t_plus_1(tiny: None) -> None:
    vp = calibrate_c1m.view_panel(TRIAL_SEED, 0, 0)
    bar = vp.bar
    expected = np.zeros_like(bar)
    expected[:-1] = bar[:-1] & bar[1:]
    assert np.array_equal(np.isfinite(vp.score), expected)
    assert not np.isfinite(vp.score[-1]).any()
    ends_early = np.flatnonzero(vp.sp.end < bar.shape[0])
    assert len(ends_early) > 0
    for i in ends_early:
        assert not np.isfinite(vp.score[int(vp.sp.end[i]) - 1, i])
    again = calibrate_c1m.view_panel(TRIAL_SEED, 0, 0)
    assert np.array_equal(again.score, vp.score, equal_nan=True) and np.array_equal(
        again.f_daily, vp.f_daily, equal_nan=True
    )
    # The view stream is not the stream of a registered panel of kind 0 or 1.
    other = _REAL_INPUTS(TRIAL_SEED, 0, 0, 0)
    assert not np.array_equal(other.sp.panel.close, vp.sp.panel.close, equal_nan=True)


def test_compute_view_is_deterministic_and_has_five_figures(tiny: None) -> None:
    a = calibrate_c1m.compute_view(TRIAL_SEED, 0, 0, DRAWS)
    b = calibrate_c1m.compute_view(TRIAL_SEED, 0, 0, DRAWS)
    assert a == b
    for value in (a.p_boot, a.p_sign, a.stat, a.t_funding, a.t_gross):
        assert isinstance(value, float) and math.isfinite(value)
    assert 0.0 < a.p_boot <= 1.0 and 0.0 < a.p_sign <= 1.0
    sealed = calibrate_c1m.compute_view(TRIAL_SEED, 1, 0, DRAWS)
    assert math.isfinite(sealed.stat)
    with pytest.raises(ValueError, match="draws"):
        _REAL_VIEW(TRIAL_SEED, 0, 0, 0)


# 9b. The nulls and the figures, recomputed from fresh generators (step 0 of the Part 2 dispatch)

LENGTHS_SEEN: dict[str, list[int]] = {}


def _independent_nulls(
    series_list: list[book.Series],
    members: list[int],
    key: list[int],
    part_index: int,
    funding_kind: int,
    panel_days: np.ndarray,
    draws: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[int]]:
    """Both nulls of `members` from a fresh `default_rng([*key, 2, part index, funding kind])`: the block signs, then
    one bootstrap index matrix per distinct length of at least `book.MIN_STAT_DAYS` in ascending order. Written
    here from the stated order, not by calling the module's null code. Returns the three arrays (NaN for no figure)
    and the distinct lengths."""
    rng = np.random.default_rng([*key, 2, part_index, funding_kind])
    all_blocks = book.sign_blocks(panel_days)
    first_block = int(all_blocks[0])
    n_blocks = int(all_blocks[-1]) - first_block + 1
    signs = np.where(rng.random((draws, n_blocks)) < 0.5, -1.0, 1.0)
    lengths = sorted(
        {len(series_list[j].tested_net) for j in members if len(series_list[j].tested_net) >= book.MIN_STAT_DAYS}
    )
    indices: dict[int, np.ndarray] = {}
    for length in lengths:
        indices[length] = book.bootstrap_indices_fast(length, draws, rng, mean_block=5.0)
    n = len(series_list)
    p_boot, p_sign, stat = (np.full(n, np.nan) for _ in range(3))
    for j in members:
        series = series_list[j]
        if len(series.tested_net) < book.MIN_STAT_DAYS:
            continue
        p_b, t_obs = book.bootstrap_p(series.tested_net, indices[len(series.tested_net)])
        if math.isnan(t_obs):
            continue
        blocks = all_blocks[series.start :] - first_block
        p_s, _ = book.sign_flip_p(series.tested_gross, series.cost, series.tested_funding, blocks, signs)
        p_boot[j], p_sign[j], stat[j] = p_b, p_s, t_obs
    return p_boot, p_sign, stat, lengths


def _same(a: np.ndarray, b: np.ndarray) -> bool:
    return bool(np.array_equal(a, b, equal_nan=True))


def test_the_null_streams_and_the_p_values_follow_the_stated_generators(
    tiny_run: SimpleNamespace, stressed_run: SimpleNamespace
) -> None:
    cases = (
        ("explore", tiny_run, tiny_run.first, [TRIAL_SEED, 0, 0, 0]),
        ("sealed", stressed_run, stressed_run.combo, [OTHER_SEED, 1, 1, 0]),
    )
    for shape, run, result, key in cases:
        days = run.ctx.panel.days
        everyone = list(range(calibrate_c1m.N_A))
        p_boot, p_sign, stat, lengths = _independent_nulls(run.series_a, everyone, key, 0, 0, days, DRAWS)
        LENGTHS_SEEN[f"{shape} A"] = lengths
        assert _same(p_boot, result.a_p_boot) and _same(p_sign, result.a_p_sign) and _same(stat, result.a_stat)
        assert np.isfinite(stat).sum() > 80
        if shape == "explore":
            assert len(lengths) >= 2
        else:
            assert min(s.start for s in run.series_a) > 0
        for fk in (0, 1):
            members = [j for j, s in enumerate(calibrate_c1m.SETTINGS_B) if s.funding_kind == fk]
            p_boot, p_sign, stat, lengths = _independent_nulls(run.series_b, members, key, 1, fk, days, DRAWS)
            LENGTHS_SEEN[f"{shape} B{fk}"] = lengths
            for got, want in ((p_boot, result.b_p_boot), (p_sign, result.b_p_sign), (stat, result.b_stat)):
                assert _same(got[members], want[members])
            assert np.isfinite(stat[members]).sum() > 30
            if shape == "explore":
                assert len(lengths) >= 2
            else:
                assert min(run.series_b[j].start for j in members) > 0
    # The placebo settings named by the brief: one of Part A and one of each funding kind of Part B are among them.
    j_a, _ = _a("placebo", "rev", L=30, H=28, U=100)
    j_b0, _ = _b("placebo", 0, "mom", L=1, H=1, U=30)
    j_b1, _ = _b("placebo", 1, "rev", L=30, H=28, U=100)
    assert np.isfinite(tiny_run.first.a_stat[j_a]) and np.isfinite(tiny_run.first.b_stat[[j_b0, j_b1]]).all()


def _view_series(vp: Any) -> book.Series:
    panel = vp.sp.panel
    ctx = calibrate_c1m.panel_context(vp.sp)
    rate_open, rate_intraday = book.funding_arrays(panel, calibrate_c1m.funding_frames(panel, vp.bar, vp.f_daily))
    cell = book.Cell("placebo", 1, 0, "mom", 1, 100, "q5", 0)
    cell_book, twins = book.twin_books(
        panel, ctx.returns, ctx.last_bar, vp.score, ctx.rank, ctx.cost, rate_open, rate_intraday, cell=cell
    )
    return book.build_series(cell_book, twins, judge_from=ctx.judge_from)


def test_the_view_follows_its_single_generator(tiny: None) -> None:
    for shape_index in (0, 1):
        vp = calibrate_c1m.view_panel(TRIAL_SEED, shape_index, 0)
        result = calibrate_c1m.compute_view(TRIAL_SEED, shape_index, 0, DRAWS)
        rng = np.random.default_rng([TRIAL_SEED, 9, shape_index, 0])
        sp = synth.make_panel(rng, "independent", synth.SHAPES[shape_index])
        t_len, n = sp.panel.open.shape
        mu = (3.0 + 3.0 * rng.standard_normal(n)) * 1e-4
        innov = rng.standard_normal((t_len, n))
        start = rng.standard_normal(n)
        noise = rng.standard_normal((t_len, n))
        f_daily = np.where(vp.bar, mu[None, :] + _by_hand_ar1(sp, innov, start, 0.97, 3e-4, 0.0), np.nan)
        np.testing.assert_allclose(vp.f_daily, f_daily, rtol=0, atol=1e-14, equal_nan=True)
        f_next = np.full((t_len, n), np.nan)
        f_next[:-1] = f_daily[1:]
        score = np.where(
            vp.bar & np.isfinite(f_next),
            0.5 * (f_next - 3e-4) / (math.sqrt(18.0) * 1e-4) + math.sqrt(0.75) * noise,
            np.nan,
        )
        np.testing.assert_allclose(vp.score, score, rtol=0, atol=1e-12, equal_nan=True)
        series = _view_series(vp)
        all_blocks = book.sign_blocks(sp.panel.days)
        first_block = int(all_blocks[0])
        signs = np.where(rng.random((DRAWS, int(all_blocks[-1]) - first_block + 1)) < 0.5, -1.0, 1.0)
        indices = book.bootstrap_indices_fast(len(series.tested_net), DRAWS, rng, mean_block=5.0)
        p_b, t_obs = book.bootstrap_p(series.tested_net, indices)
        p_s, _ = book.sign_flip_p(
            series.tested_gross, series.cost, series.tested_funding, all_blocks[series.start :] - first_block, signs
        )
        assert math.isfinite(t_obs)
        assert (result.p_boot, result.p_sign, result.stat) == (p_b, p_s, t_obs)
        assert result.t_funding == book.t_stat(-series.tested_funding)
        assert result.t_gross == book.t_stat(series.tested_gross)
        LENGTHS_SEEN[f"view {synth.SHAPES[shape_index]}"] = [len(series.tested_net)]
    assert LENGTHS_SEEN["view sealed"][0] < LENGTHS_SEEN["view explore"][0]


def test_part_b_figures_are_the_t_of_the_stated_series(tiny_run: SimpleNamespace) -> None:
    first, series_b = tiny_run.first, tiny_run.series_b
    finite = [j for j in range(calibrate_c1m.N_B) if math.isfinite(first.b_stat[j])]
    assert len(finite) > 70
    funding_differs = gross_differs = 0
    for j in range(calibrate_c1m.N_B):
        series = series_b[j]
        t_net = book.t_stat(series.tested_net)
        t_funding = book.t_stat(-series.tested_funding)
        t_gross = book.t_stat(series.tested_gross)
        if j not in finite:
            assert math.isnan(first.b_stat[j]) and math.isnan(first.b_t_funding[j]) and math.isnan(first.b_t_gross[j])
            continue
        assert first.b_stat[j] == t_net
        for got, want in ((first.b_t_funding[j], t_funding), (first.b_t_gross[j], t_gross)):
            assert (math.isnan(got) and math.isnan(want)) or got == want
        funding_differs += math.isfinite(t_funding) and first.b_t_funding[j] != book.t_stat(series.tested_funding)
        gross_differs += math.isfinite(t_gross) and first.b_t_gross[j] != first.b_stat[j]
    assert funding_differs > 0 and gross_differs > 0
    for j, setting in enumerate(calibrate_c1m.SETTINGS_B):
        if setting.is_placebo:
            assert np.any(series_b[j].tested_funding != 0.0), setting.setting_id


def test_every_series_starts_at_the_larger_of_its_first_invested_day_and_judge_from(
    stressed_run: SimpleNamespace,
) -> None:
    run = stressed_run
    judge_from = run.si.sp.judge_from
    assert judge_from == 150
    t_len = run.ctx.panel.open.shape[0]
    zero = book.zero_funding(run.ctx.panel)
    binding = 0
    for part, series_list, funding in (
        ("A", run.series_a, {None: zero}),
        ("B", run.series_b, run.charged),
    ):
        settings = calibrate_c1m.settings_of(part)
        groups = calibrate_c1m.groups_of(part)
        matrices = calibrate_c1m.group_matrices(settings, groups, run.si, run.scores)
        for key, members in groups.items():
            first = settings[members[0]]
            cell_book, twins = calibrate_c1m.group_books(run.ctx, first, matrices[key], *funding[first.funding_kind])
            firsts = [cell_book.first_invested, *(t.first_invested for t in twins)]
            latest = t_len if any(f is None for f in firsts) else max(f for f in firsts if f is not None)
            binding += latest < judge_from
            for j in members:
                assert series_list[j].start == min(max(latest, judge_from), t_len), settings[j].setting_id
    assert binding > 0
    # In the sealed shape the figure is the t of the series judged from `judge_from`, which is not the t from day 0.
    j, setting = _a("basis", "mom", L=1, H=1)
    matrices = calibrate_c1m.group_matrices(calibrate_c1m.SETTINGS_A, calibrate_c1m.GROUPS_A, run.si, run.scores)
    cell_book, twins = calibrate_c1m.group_books(run.ctx, setting, matrices[setting.group_key], *zero)
    judged = book.t_stat(book.build_series(cell_book, twins, judge_from=judge_from).tested_net)
    from_zero = book.t_stat(book.build_series(cell_book, twins, judge_from=0).tested_net)
    assert math.isfinite(judged) and math.isfinite(from_zero)
    assert run.combo.a_stat[j] == judged and run.combo.a_stat[j] != from_zero


def test_a_shape_index_outside_the_registered_shapes_is_refused_before_any_draw(tiny: None) -> None:
    for bad in (2, -1, 7):
        with pytest.raises(ValueError, match="shape_index"):
            calibrate_c1m.view_panel(TRIAL_SEED, bad, 0)
        with pytest.raises(ValueError, match="shape_index"):
            calibrate_c1m.compute_view(TRIAL_SEED, bad, 0, 10)
        with pytest.raises(ValueError, match="shape_index"):
            _REAL_VIEW_PANEL(TRIAL_SEED, bad, 0)
    # The seed check comes first, and the registered shapes still run.
    with pytest.raises(CalibrationError, match="registered seed"):
        _REAL_VIEW_PANEL(CALIBRATION_SEED, 7, 0)
    assert calibrate_c1m.view_panel(TRIAL_SEED, 1, 0).sp.panel.open.shape[0] == 420


# 10. Counts and lines


LEVEL_A = _a("doi")[0]
OIPX_A = _a("oipx")[0]
PLACEBO_A = _a("placebo", U=30)[0]
PLACEBO_B0 = _b("placebo", 0)[0]
PLACEBO_B1 = _b("placebo", 1)[0]
FDELTA_B0 = _b("fdelta", 0, L=30)[0]
FDELTA_B1 = _b("fdelta", 1, L=7, U=100)[0]


def _arrays(width: int, panels: int = 3_000) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    shape = (4, panels, width)
    return np.full(shape, 0.5), np.full(shape, 0.5), np.zeros(shape, dtype=np.float64)


def _arrays_a(panels: int = 3_000) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    return _arrays(112, panels)


def _arrays_b(panels: int = 3_000) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    return _arrays(80, panels)


def _failed_a(pb: np.ndarray, ps: np.ndarray, st: np.ndarray) -> list[dict[str, Any]]:
    return calibrate_c1m.checks_above_lines(calibrate_c1m.summarize(pb, ps, st), "A")


def _failed_b(pb: np.ndarray, ps: np.ndarray, st: np.ndarray) -> list[dict[str, Any]]:
    return calibrate_c1m.checks_above_lines(calibrate_c1m.summarize(pb, ps, st), "B")


def _failed_all(a: tuple[np.ndarray, ...], b: tuple[np.ndarray, ...]) -> list[dict[str, Any]]:
    return calibrate_c1m.failed_checks(calibrate_c1m.summarize(*a), calibrate_c1m.summarize(*b))


def test_nothing_fails_on_clean_arrays_and_the_verdict_is_pass() -> None:
    failed = _failed_all(_arrays_a(), _arrays_b())
    assert failed == [] and calibrate_c1m.verdict_of(failed) == "PASS"
    assert calibrate_c1m.verdict_of([{"part": "A"}]) == "FAIL"


def test_the_001_line_of_a_level_checked_setting_is_74() -> None:
    pb, ps, st = _arrays_a()
    for null_array, null in ((pb, "studentized-block-bootstrap"), (ps, "book-sign-flip")):
        null_array[0, :74, LEVEL_A] = 0.005
        assert _failed_a(pb, ps, st) == []
        null_array[0, 74, LEVEL_A] = 0.005
        failed = _failed_a(pb, ps, st)
        assert len(failed) == 1
        entry = failed[0]
        assert (entry["part"], entry["check"], entry["null"], entry["level"]) == ("A", "level", null, 0.01)
        assert (entry["count"], entry["line"], entry["kind"], entry["shape"]) == (75, 74, "independent", "explore")
        assert entry["setting"] == calibrate_c1m.SETTINGS_A[LEVEL_A].setting_id
        null_array[0, :, LEVEL_A] = 0.5


def test_the_005_line_is_285_and_a_stressed_setting_that_is_not_oipx_has_it() -> None:
    pb, ps, st = _arrays_a()
    pb[3, :285, LEVEL_A] = 0.04
    assert _failed_a(pb, ps, st) == []
    pb[3, 285, LEVEL_A] = 0.04
    failed = _failed_a(pb, ps, st)
    assert [(f["kind"], f["shape"], f["level"], f["count"], f["line"]) for f in failed] == [
        ("stressed", "sealed", 0.05, 286, 285)
    ]
    ps[0, :286, PLACEBO_A] = 0.04
    assert [f["null"] for f in _failed_a(pb, ps, st)] == ["book-sign-flip", "studentized-block-bootstrap"]


def test_the_joint_line_is_51_in_the_sealed_shape_only() -> None:
    pb, ps, st = _arrays_a()
    pb[1, :51, LEVEL_A] = ps[1, :51, LEVEL_A] = 0.005
    pb[3, :51, PLACEBO_A] = ps[3, :51, PLACEBO_A] = 0.005
    assert _failed_a(pb, ps, st) == []
    pb[1, 51, LEVEL_A] = ps[1, 51, LEVEL_A] = 0.005
    failed = _failed_a(pb, ps, st)
    assert [(f["check"], f["null"], f["count"], f["line"], f["kind"], f["shape"]) for f in failed] == [
        ("joint", "both nulls", 52, 51, "independent", "sealed")
    ]
    assert failed[0]["reasons"] == ["count above the line"]
    pb[0, :60, LEVEL_A] = ps[0, :60, LEVEL_A] = 0.005
    pb[2, :60, PLACEBO_A] = ps[2, :60, PLACEBO_A] = 0.005
    assert len(_failed_a(pb, ps, st)) == 1
    pb2, ps2, st2 = _arrays_a()
    pb2[3, :70, LEVEL_A] = 0.005
    ps2[3, 70:140, LEVEL_A] = 0.005
    assert _failed_a(pb2, ps2, st2) == []
    assert calibrate_c1m.summarize(pb2, ps2, st2)["bothAt001"][3, LEVEL_A] == 0


def test_an_oipx_setting_is_level_checked_in_the_independent_kind_only() -> None:
    pb, ps, st = _arrays_a()
    for combo in (0, 1):
        pb[combo, :75, OIPX_A] = 0.005
    failed = _failed_a(pb, ps, st)
    assert [(f["kind"], f["shape"], f["check"], f["count"]) for f in failed] == [
        ("independent", "explore", "level", 75),
        ("independent", "sealed", "level", 75),
    ]
    pb3, ps3, st3 = _arrays_a()
    for combo in (2, 3):
        pb3[combo, :200, OIPX_A] = 0.005
        ps3[combo, :200, OIPX_A] = 0.005
        ps3[combo, 200:400, OIPX_A] = 0.04
    assert calibrate_c1m.summarize(pb3, ps3, st3)["counts"]["sign"][0.05][3, OIPX_A] == 400
    assert calibrate_c1m.summarize(pb3, ps3, st3)["counts"]["bootstrap"][0.01][3, OIPX_A] == 200
    assert [(f["kind"], f["shape"], f["check"], f["count"]) for f in _failed_a(pb3, ps3, st3)] == [
        ("stressed", "sealed", "grossJoint", 200)
    ]


def test_the_gross_joint_line_of_a_stressed_oipx_setting_is_90_in_the_sealed_shape() -> None:
    pb, ps, st = _arrays_a()
    pb[3, :90, OIPX_A] = ps[3, :90, OIPX_A] = 0.005
    assert _failed_a(pb, ps, st) == []
    pb[3, 90, OIPX_A] = ps[3, 90, OIPX_A] = 0.005
    failed = _failed_a(pb, ps, st)
    assert [(f["kind"], f["shape"], f["check"], f["null"], f["count"], f["line"]) for f in failed] == [
        ("stressed", "sealed", "grossJoint", "both nulls", 91, 90)
    ]
    assert failed[0]["reasons"] == ["joint above the gross line"]
    pb2, ps2, st2 = _arrays_a()
    pb2[2, :500, OIPX_A] = ps2[2, :500, OIPX_A] = 0.005
    assert _failed_a(pb2, ps2, st2) == []
    pb3, ps3, st3 = _arrays_a()
    pb3[1, :52, OIPX_A] = ps3[1, :52, OIPX_A] = 0.005
    assert [f["check"] for f in _failed_a(pb3, ps3, st3)] == ["joint"]


def test_the_mean_t_bound_of_a_stressed_oipx_setting_is_040() -> None:
    def with_mean(value: float, combo: int, j: int) -> list[dict[str, Any]]:
        pb, ps, st = _arrays_a()
        st[combo, :, j] = value
        return _failed_a(pb, ps, st)

    for combo in (2, 3):
        for value in (0.40, -0.40, 0.0):
            assert with_mean(value, combo, OIPX_A) == []
        for value in (0.41, -0.41):
            failed = with_mean(value, combo, OIPX_A)
            assert [(f["check"], f["null"], f["line"], f["reasons"]) for f in failed] == [
                ("meanT", "mean tested t", 0.40, ["mean t above the bound"])
            ]
            assert failed[0]["count"] == pytest.approx(value) and failed[0]["level"] is None
            assert failed[0]["shape"] == ("sealed" if combo == 3 else "explore")
    for combo, j in ((0, OIPX_A), (1, OIPX_A), (2, LEVEL_A), (3, PLACEBO_A), (0, LEVEL_A)):
        assert with_mean(0.6, combo, j) == []
    pb, ps, st = _arrays_a()
    summary = calibrate_c1m.summarize(pb, ps, st)
    summary["statMean"][2, OIPX_A] = np.nan
    failed = calibrate_c1m.checks_above_lines(summary, "A")
    assert len(failed) == 1 and failed[0]["check"] == "meanT" and failed[0]["count"] is None


def test_no_figure_above_300_fails_its_own_check_only() -> None:
    pb, ps, st = _arrays_a()
    for arr in (pb, ps, st):
        arr[2, :300, 5] = np.nan
    assert _failed_a(pb, ps, st) == []
    assert calibrate_c1m.summarize(pb, ps, st)["noFigure"][2, 5] == 300
    for arr in (pb, ps, st):
        arr[2, 300, 5] = np.nan
    failed = _failed_a(pb, ps, st)
    assert [(f["part"], f["check"], f["kind"], f["shape"], f["count"], f["line"]) for f in failed] == [
        ("A", "noFigure", "stressed", "explore", 301, 300)
    ]
    assert failed[0]["reasons"] == ["no figure above the line"]
    pb2, ps2, st2 = _arrays_a()
    for arr in (pb2, ps2, st2):
        arr[1, :301, OIPX_A] = np.nan
    assert [(f["kind"], f["check"]) for f in _failed_a(pb2, ps2, st2)] == [("independent", "noFigure")]


def test_a_panel_with_no_figure_is_no_rejection_and_is_left_out_of_the_mean() -> None:
    pb, ps, st = _arrays_a(10)
    pb[3, :4, 20] = ps[3, :4, 20] = 0.001
    pb[3, 4:6, 20] = ps[3, 4:6, 20] = np.nan
    st[3, 4:6, 20] = np.nan
    st[3, :4, 20] = 0.5
    st[3, 6:, 20] = 0.5
    pb[3, 8, 20] = ps[3, 8, 20] = 0.001
    st[3, 8, 20] = np.nan
    summary = calibrate_c1m.summarize(pb, ps, st)
    assert summary["noFigure"][3, 20] == 3
    assert summary["counts"]["bootstrap"][0.01][3, 20] == 4 and summary["counts"]["sign"][0.05][3, 20] == 4
    assert summary["bothAt001"][3, 20] == 4
    assert summary["statMean"][3, 20] == pytest.approx(0.5) and summary["statSd"][3, 20] == pytest.approx(0.0)


def test_part_b_placebo_settings_have_the_level_lines_in_both_kinds_and_both_funding_kinds() -> None:
    for j in (PLACEBO_B0, PLACEBO_B1):
        for combo in range(4):
            pb, ps, st = _arrays_b()
            pb[combo, :74, j] = 0.005
            assert _failed_b(pb, ps, st) == []
            pb[combo, 74, j] = 0.005
            failed = _failed_b(pb, ps, st)
            assert [(f["part"], f["check"], f["count"], f["line"]) for f in failed] == [("B", "level", 75, 74)]
    pb, ps, st = _arrays_b()
    ps[3, :286, PLACEBO_B1] = 0.04
    assert [(f["null"], f["level"], f["count"], f["line"]) for f in _failed_b(pb, ps, st)] == [
        ("book-sign-flip", 0.05, 286, 285)
    ]
    pb, ps, st = _arrays_b()
    pb[3, :51, PLACEBO_B0] = ps[3, :51, PLACEBO_B0] = 0.005
    pb[2, :200, PLACEBO_B0] = ps[2, :200, PLACEBO_B0] = 0.005
    failed = _failed_b(pb, ps, st)
    assert [(f["check"], f["kind"], f["shape"], f["count"]) for f in failed] == [
        ("level", "stressed", "explore", 200),
        ("level", "stressed", "explore", 200),
    ]
    pb[3, 51, PLACEBO_B0] = ps[3, 51, PLACEBO_B0] = 0.005
    assert [f["check"] for f in _failed_b(pb, ps, st) if f["shape"] == "sealed"] == ["joint"]


def test_part_b_fdelta_settings_have_no_line_at_any_count_and_no_figure_check_exists() -> None:
    pb, ps, st = _arrays_b()
    for j in (FDELTA_B0, FDELTA_B1):
        pb[:, :, j] = ps[:, :, j] = 0.0001
        st[:, :, j] = 5.0
    assert _failed_b(pb, ps, st) == []
    pb2, ps2, st2 = _arrays_b()
    for arr in (pb2, ps2, st2):
        arr[:, :, PLACEBO_B0] = np.nan
        arr[:, :, FDELTA_B1] = np.nan
    summary = calibrate_c1m.summarize(pb2, ps2, st2)
    assert (summary["noFigure"][:, PLACEBO_B0] == 3_000).all()
    assert _failed_b(pb2, ps2, st2) == []


def test_lines_scale_with_the_panel_count() -> None:
    c = calibrate_c1m
    assert c.scaled_line(74, 3_000) == 74 and c.scaled_line(51, 3_000) == 51
    assert [c.scaled_line(x, 500) for x in (74, 285, 51, 90, 300)] == [13, 48, 9, 15, 50]
    assert calibrate_x1.view_total(3_000) == 500 and calibrate_x1.view_total(20) == 20
    for part, make in (("A", _arrays_a), ("B", _arrays_b)):
        pb, ps, st = make(500)
        assert c.checks_above_lines(c.summarize(pb, ps, st), part, scaled=True) == []
        j = LEVEL_A if part == "A" else PLACEBO_B0
        for count, line in ((13, 13), (14, 13)):
            pb, ps, st = make(500)
            pb[0, :count, j] = 0.005
            found = c.checks_above_lines(c.summarize(pb, ps, st), part, scaled=True)
            assert [(f["count"], f["line"]) for f in found] == ([] if count == line else [(count, line)])
            if found:
                assert found[0]["reasons"] == ["count above the scaled line"]
        pb, ps, st = make(500)
        pb[0, :48, j] = 0.04
        assert c.checks_above_lines(c.summarize(pb, ps, st), part, scaled=True) == []
        pb[0, 48, j] = 0.04
        assert [
            (f["level"], f["count"], f["line"])
            for f in c.checks_above_lines(c.summarize(pb, ps, st), part, scaled=True)
        ] == [(0.05, 49, 48)]
        pb, ps, st = make(500)
        pb[1, :10, j] = ps[1, :10, j] = 0.005
        assert [
            (f["check"], f["count"], f["line"])
            for f in c.checks_above_lines(c.summarize(pb, ps, st), part, scaled=True)
        ] == [("joint", 10, 9)]
    pb, ps, st = _arrays_a(500)
    pb[3, :16, OIPX_A] = ps[3, :16, OIPX_A] = 0.005
    assert [
        (f["check"], f["count"], f["line"]) for f in c.checks_above_lines(c.summarize(pb, ps, st), "A", scaled=True)
    ] == [("grossJoint", 16, 15)]
    pb, ps, st = _arrays_a(500)
    for arr in (pb, ps, st):
        arr[2, :51, 3] = np.nan
    assert [
        (f["check"], f["count"], f["line"]) for f in c.checks_above_lines(c.summarize(pb, ps, st), "A", scaled=True)
    ] == [("noFigure", 51, 50)]
    pb, ps, st = _arrays_a(500)
    st[3, :, OIPX_A] = 0.41
    assert [(f["check"], f["line"]) for f in c.checks_above_lines(c.summarize(pb, ps, st), "A", scaled=True)] == [
        ("meanT", 0.40)
    ]


def test_the_lines_apply_to_three_thousand_panels_in_both_parts() -> None:
    a, b = _arrays_a(100), _arrays_b(100)
    with pytest.raises(ValueError, match="3000"):
        calibrate_c1m.failed_checks(calibrate_c1m.summarize(*a), calibrate_c1m.summarize(*_arrays_b()))
    with pytest.raises(ValueError, match="3000"):
        calibrate_c1m.failed_checks(calibrate_c1m.summarize(*_arrays_a()), calibrate_c1m.summarize(*b))
    with pytest.raises(ValueError, match="shape"):
        calibrate_c1m.summarize(a[0][:, :, :5], a[1], a[2], 112)
    with pytest.raises(ValueError, match="shape"):
        calibrate_c1m.summarize(*a, 80)
    with pytest.raises(ValueError, match="settings"):
        calibrate_c1m.checks_above_lines(calibrate_c1m.summarize(*b), "A")
    with pytest.raises(ValueError, match="settings"):
        calibrate_c1m.checks_above_lines(calibrate_c1m.summarize(*a), "B")
    with pytest.raises(ValueError, match="part"):
        calibrate_c1m.settings_of("C")


def test_a_failed_check_names_its_part_and_its_family() -> None:
    a, b = _arrays_a(), _arrays_b()
    a[0][1, :52, LEVEL_A] = a[1][1, :52, LEVEL_A] = 0.005
    b[0][0, :75, PLACEBO_B0] = 0.005
    failed = _failed_all(a, b)
    assert [(f["part"], f["check"]) for f in failed] == [("A", "joint"), ("B", "level")]
    assert calibrate_c1m.verdict_of(failed) == "FAIL"
    assert {
        "part",
        "kind",
        "shape",
        "setting",
        "check",
        "null",
        "level",
        "count",
        "line",
        "noFigure",
        "reasons",
    } == set(failed[0])


def test_the_printed_settings_and_the_view_never_enter_the_verdict() -> None:
    a, b = _arrays_a(), _arrays_b()
    for j in range(32, 80):
        b[0][:, :, j] = 0.0001
        b[1][:, :, j] = 0.0001
        b[2][:, :, j] = 9.0
    assert _failed_all(a, b) == []
    assert calibrate_c1m.view_definition()["line"] == "none"


def test_summarize_is_calibrate_x1_summarize_on_the_same_arrays() -> None:
    rng = np.random.default_rng([OTHER_SEED, 11])
    shape = (4, 60, 100)
    pb, ps = rng.random(shape), rng.random(shape)
    st = rng.standard_normal(shape)
    gone = rng.random(shape) < 0.1
    pb[gone] = ps[gone] = st[gone] = np.nan
    mine = calibrate_c1m.summarize(pb, ps, st, 100)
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
    assert calibrate_c1m.count_at_most is calibrate_x1.count_at_most
    p = np.array([[[5 / 501, 6 / 501, 25 / 501, 26 / 501, np.nan]]])
    assert calibrate_c1m.count_at_most(p, 0.01).tolist() == [[1, 0, 0, 0, 0]]
    assert calibrate_c1m.count_at_most(p, 0.05).tolist() == [[1, 1, 1, 0, 0]]
    assert calibrate_c1m.combos() == calibrate_x1.combos() == [(0, 0), (0, 1), (1, 0), (1, 1)]
