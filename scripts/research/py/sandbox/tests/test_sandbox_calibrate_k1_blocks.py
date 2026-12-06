"""Tests for sandbox.calibrate_k1, Part 1b: the C1m and XS2 blocks. SANDBOX, exploration, no claim.

Synthetic panels only. The only seed value any test builds a generator from, or hands to a function of another
calibration, is 20261201, either as the purpose `Purpose.TEST` or as the first element of a list. The other purposes of
`Purpose` do not occur in this file at all (test 41 checks this with `ast`). Panels are expensive, so each is built once
in a module-scoped fixture and shared.
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from sandbox import book, calibrate_c1m, calibrate_k1, calibrate_xs2, k1_rules
from sandbox.calibrate_k1 import Purpose

T = Purpose.TEST
DRAWS = 20
RESULT_FIELDS = tuple(f.name for f in dataclasses.fields(calibrate_k1.BlockResult))
C1M_BLOCKS = ("c1m-A", "c1m-B0", "c1m-B1")
C1M_NULL_KEYS = {"c1m-A": (0, 0), "c1m-B0": (1, 0), "c1m-B1": (1, 1)}


# Fixtures


@pytest.fixture(scope="module")
def c1m_blocks() -> dict[str, calibrate_k1.BlockSeries]:
    return calibrate_k1.c1m_block_series(T, 0, 1, 0)


@pytest.fixture(scope="module")
def c1m_combo() -> calibrate_c1m.ComboResult:
    return calibrate_c1m.compute_combo(20261201, 0, 1, 0, 2)


@pytest.fixture(scope="module")
def c1m_inputs() -> SimpleNamespace:
    """The panel (T, 0, 1, 0) of C1m rebuilt by the test with C1m's own functions, for the arm check of test 46."""
    si = calibrate_c1m.synthetic_inputs(20261201, 0, 1, 0)
    return SimpleNamespace(si=si, scores=calibrate_c1m.score_set(si), ctx=calibrate_c1m.panel_context(si.sp))


@pytest.fixture(scope="module")
def c1m_panel() -> dict[str, calibrate_k1.BlockResult]:
    return calibrate_k1.panel_c1m(T, 0, 1, 0, DRAWS)


@pytest.fixture(scope="module")
def xs2_block() -> calibrate_k1.BlockSeries:
    return calibrate_k1.xs2_block_series(T, 1, 1, 0)


@pytest.fixture(scope="module")
def xs2_combo() -> calibrate_xs2.ComboResult:
    return calibrate_xs2.compute_combo(20261201, 1, 1, 0, 2)


@pytest.fixture(scope="module")
def xs2_inputs() -> SimpleNamespace:
    """The panel (T, 1, 1, 0) of XS2 rebuilt by the test with XS2's own functions, for the arm check of test 51."""
    flow = calibrate_xs2.synthetic_flow(20261201, 1, 1, 0)
    scores = calibrate_xs2.flow_scores(flow)
    return SimpleNamespace(flow=flow, scores=scores, ctx=calibrate_xs2.panel_context(flow.panel, flow.sp.judge_from))


@pytest.fixture(scope="module")
def xs2_panel() -> calibrate_k1.BlockResult:
    return calibrate_k1.panel_xs2(T, 1, 1, 0, DRAWS)


# Helpers


def _assert_same_result(a: calibrate_k1.BlockResult, b: calibrate_k1.BlockResult) -> None:
    assert len(RESULT_FIELDS) == 7
    for name in RESULT_FIELDS:
        np.testing.assert_array_equal(getattr(a, name), getattr(b, name), err_msg=name)


def _line_of(bs: calibrate_k1.BlockSeries, index: int) -> k1_rules.Line:
    """The family line of calibration line `index` of the block, built by the test from `k1_rules` directly."""
    members = calibrate_k1.LINES_OF[bs.block][index].members
    comps = [
        k1_rules.component_of_series(bs.series[j]) if k1_rules.figure_rule(bs.series[j].tested_net) else None
        for j in members
    ]
    line = k1_rules.family_line(comps, t_len=len(bs.panel_days))
    assert line is not None
    return line


def _index_of(block: str, **want: Any) -> int:
    hits = [
        j
        for j, setting in enumerate(calibrate_k1.BLOCK_OF[block].settings)
        if all(getattr(setting, name) == value for name, value in want.items())
    ]
    assert len(hits) == 1
    return hits[0]


def _tail(s: book.Series, days: int, t_len: int) -> book.Series:
    """The last `days` days of a series, as a series that starts on day `t_len - days`."""
    names = [f.name for f in dataclasses.fields(book.Series) if f.name != "start"]
    skip = t_len - days - s.start
    assert skip >= 0
    cut = {name: None if getattr(s, name) is None else getattr(s, name)[skip:] for name in names}
    return dataclasses.replace(s, start=t_len - days, **cut)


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


# Source rules of this file


def test_41_source_rules_of_this_file() -> None:
    own = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    rng_calls = [n for n in ast.walk(own) if isinstance(n, ast.Call) and _callee(n) == "default_rng"]
    assert rng_calls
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
    other_purposes = [
        n
        for n in ast.walk(own)
        if isinstance(n, ast.Attribute) and n.attr in ("REGISTERED", "TRIAL", "TIMING") and _is_purpose(n.value)
    ]
    assert other_purposes == []
    big = {
        n.value
        for n in ast.walk(own)
        if isinstance(n, ast.Constant) and type(n.value) is int and len(str(abs(n.value))) >= 5
    }
    assert big == {20261201}


# The C1m part


def test_42_c1m_groups() -> None:
    block = calibrate_k1.BLOCK_OF["c1m-A"]
    groups = calibrate_k1._C1M_A_GROUPS
    assert len(groups) == 48
    assert sorted(j for members in groups.values() for j in members) == list(range(96))
    for key, members in groups.items():
        assert len(members) == 2
        assert sorted(block.settings[j].direction for j in members) == ["mom", "rev"]
        assert all(block.settings[j].group_key == key for j in members)
        assert key[-1] == 0
    firsts = [members[0] for members in groups.values()]
    assert firsts == sorted(firsts)
    # no key of a delay-1 setting: C1m's own delay-1 settings of Part A hold 8 keys of their own, none of them here
    delay_one = {s.group_key for s in calibrate_c1m.SETTINGS_A if s.delay == 1}
    assert len(delay_one) == 8
    assert not delay_one & set(groups)
    assert all(s.delay == 0 for s in block.settings)


def test_43_c1m_block_a_ties_to_c1m_calibration(
    c1m_blocks: dict[str, calibrate_k1.BlockSeries], c1m_combo: calibrate_c1m.ComboResult
) -> None:
    assert list(c1m_blocks) == list(C1M_BLOCKS)
    a = c1m_blocks["c1m-A"]
    assert (a.block, a.kind) == ("c1m-A", "independent")
    assert len(a.series) == 96 and all(s is not None for s in a.series)
    assert a.arm_series is not None
    assert len(a.arm_series) == 96 and all(s is not None for s in a.arm_series)
    positions = [calibrate_c1m.SETTINGS_A.index(s) for s in calibrate_k1.BLOCK_OF["c1m-A"].settings]
    expected = c1m_combo.a_stat[positions]
    actual = np.array([book.t_stat(s.tested_net) for s in a.series])  # type: ignore[union-attr]
    assert np.isfinite(actual).sum() > 40
    np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-12, equal_nan=True)


def test_44_c1m_funded_blocks_tie_to_c1m_calibration(
    c1m_blocks: dict[str, calibrate_k1.BlockSeries], c1m_combo: calibrate_c1m.ComboResult
) -> None:
    for name in ("c1m-B0", "c1m-B1"):
        bs = c1m_blocks[name]
        block = calibrate_k1.BLOCK_OF[name]
        assert (bs.block, bs.kind) == (name, "independent")
        assert bs.arm_series is None
        assert len(bs.series) == 40 and all(s is not None for s in bs.series)
        positions = [calibrate_c1m.SETTINGS_B.index(s) for s in block.settings]
        expected = c1m_combo.b_stat[positions]
        actual = np.array([book.t_stat(s.tested_net) for s in bs.series])  # type: ignore[union-attr]
        assert np.isfinite(actual).sum() > 15
        np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-12, equal_nan=True)
    # one panel holds the same days in the three blocks
    assert np.array_equal(c1m_blocks["c1m-A"].panel_days, c1m_blocks["c1m-B0"].panel_days)
    assert np.array_equal(c1m_blocks["c1m-A"].panel_days, c1m_blocks["c1m-B1"].panel_days)


def test_45_funded_blocks_carry_funding(c1m_blocks: dict[str, calibrate_k1.BlockSeries]) -> None:
    a = c1m_blocks["c1m-A"]
    assert len(calibrate_k1.LINES_OF["c1m-A"]) == 18
    for i in range(18):
        line = _line_of(a, i)
        assert np.all(line.funding == 0.0), i
        assert np.all(line.cost == 0.0), i
    for name in ("c1m-B0", "c1m-B1"):
        bs = c1m_blocks[name]
        for i in (0, 1):
            assert calibrate_k1.LINES_OF[name][i].signal == "placebo"
            line = _line_of(bs, i)
            assert np.any(line.funding != 0.0), (name, i)
            assert np.all(line.cost == 0.0), (name, i)
        # the settings' own series carry the charged funding too
        assert any(np.any(s.funding != 0.0) for s in bs.series)  # type: ignore[union-attr]


def test_46_c1m_arm_is_c1m_delay_1_cell_book(
    c1m_blocks: dict[str, calibrate_k1.BlockSeries], c1m_inputs: SimpleNamespace
) -> None:
    """Ruling 144: the 8 shared keys of the arm equal C1m's own delay-1 cell books.

    C1m's own series of a delay-1 setting holds its twin books too, so it starts on the latest first invested day of its
    cell book and its twins, never before the arm's start (the arm has no twin book and the cell books are the same).
    The two are compared on their common days, which start on C1m's own start."""
    ctx = c1m_inputs.ctx
    a = c1m_blocks["c1m-A"]
    assert a.arm_series is not None
    # all 8 shared keys (one delay-1 setting per signal, L 1, H 1, U 100, q5), not only the first key of the block
    own_settings = [s for s in calibrate_c1m.SETTINGS_A if s.delay == 1 and s.direction == "mom"]
    assert len(own_settings) == 8
    with_gross = 0
    for own_setting in own_settings:
        signal = own_setting.signal
        assert (own_setting.L, own_setting.H, own_setting.U, own_setting.weights) == (1, 1, 100, "q5")
        key = own_setting.group_key
        # CHOICE: the series of a setting depends on its own group only, so C1m's `part_series` runs on the one
        # delay-1 setting and its group (a call on all of `SETTINGS_A` and `GROUPS_A` would run 56 groups).
        own = calibrate_c1m.part_series(
            ctx,
            [own_setting],
            {key: [0]},
            {key: calibrate_c1m.score_of(own_setting, c1m_inputs.si, c1m_inputs.scores)},
            {None: book.zero_funding(ctx.panel)},
        )[0]
        j_mom = _index_of("c1m-A", signal=signal, direction="mom", L=1, H=1, U=100, weights="q5")
        j_rev = _index_of("c1m-A", signal=signal, direction="rev", L=1, H=1, U=100, weights="q5")
        arm = a.arm_series[j_mom]
        arm_rev = a.arm_series[j_rev]
        assert arm is not None and arm_rev is not None
        assert arm.start >= ctx.judge_from, signal
        assert own.start >= arm.start, signal
        offset = own.start - arm.start
        assert len(arm.gross) - offset == len(own.gross), signal
        if signal == "fdelta":
            assert np.any(own.gross != 0.0)
        with_gross += bool(np.any(own.gross != 0.0))
        for field in ("gross", "cost", "funding", "net"):
            assert np.array_equal(getattr(arm, field)[offset:], getattr(own, field)), (signal, field)
        assert np.all(arm.funding == 0.0) and np.all(arm.cost == 0.0), signal
        assert np.array_equal(arm_rev.gross, -arm.gross), signal
        assert np.array_equal(arm_rev.net, -arm.net), signal
        assert arm.tested_net is None
    assert with_gross >= 2


def _delay_1_book_series(ctx: Any, rates: tuple[np.ndarray, np.ndarray], score: np.ndarray, cell: book.Cell) -> Any:
    """The series of the `mom` book of `cell` on `score` as given (no twin book), built by the test from `book`."""
    one = book.run_book(
        ctx.panel,
        ctx.returns,
        ctx.last_bar,
        score,
        ctx.rank,
        ctx.cost,
        *rates,
        H=cell.H,
        U=cell.U,
        weights=cell.weights,
        delay=cell.delay,
    )
    return book.build_series(one, (), judge_from=ctx.judge_from)


def _assert_arm_is(arm: Any, arm_rev: Any, expected: Any, label: Any) -> None:
    assert arm.start == expected.start, label
    for field in ("gross", "cost", "funding", "net_ex_funding", "net", "held_per_day"):
        assert np.array_equal(getattr(arm, field), getattr(expected, field)), (label, field)
    assert arm.tested_net is None and arm_rev.tested_net is None, label
    assert arm_rev.start == expected.start, label
    assert np.array_equal(arm_rev.gross, -expected.gross), label
    assert np.array_equal(arm_rev.cost, expected.cost), label


def test_46b_c1m_arm_restricts_a_long_lookback_score(
    c1m_blocks: dict[str, calibrate_k1.BlockSeries], c1m_inputs: SimpleNamespace
) -> None:
    """Ruling 144 on the keys of block c1m-A with L 30 (q5 and rk of the 8 signals, and the placebo keys). The arm is
    the book of C1m's own delay-1 carrier cell on `restrict(score, stale_lags(cell))`, built here from `book` without
    `own_book`. Test 46's keys have stale lags of 4 to 9 days and cannot tell a restricted arm from an unrestricted one.
    These have 33 to 120 days, and the coins of this sealed-shape panel list from day 520 on, inside the judged span.
    The test asserts that the restriction changes the judged book of at least one double-window key (`fdelta`, `bchg`:
    carrier L 60) and one other key, so an arm on the unrestricted score, or on a carrier with the setting's own L,
    cannot pass."""
    ctx = c1m_inputs.ctx
    a = c1m_blocks["c1m-A"]
    assert a.arm_series is not None
    settings = calibrate_k1.BLOCK_OF["c1m-A"].settings
    rates = book.zero_funding(ctx.panel)
    keys = [s for s in settings if s.direction == "mom" and s.L == 30]
    assert len(keys) == 28
    bites = {True: 0, False: 0}
    for setting in keys:
        cell = dataclasses.replace(setting, delay=1).mom_cell
        assert (cell.S, cell.direction, cell.delay) == (0, "mom", 1)
        assert (cell.H, cell.U, cell.weights) == (setting.H, setting.U, setting.weights)
        double = cell.L != setting.L
        assert double == (setting.signal in ("fdelta", "bchg")), setting
        score = calibrate_c1m.score_of(setting, c1m_inputs.si, c1m_inputs.scores)
        expected = _delay_1_book_series(ctx, rates, book.restrict(score, book.stale_lags(cell)), cell)
        loose = _delay_1_book_series(ctx, rates, score, cell)
        if loose.start != expected.start or not np.array_equal(loose.gross, expected.gross):
            bites[double] += 1
        j_mom = settings.index(setting)
        j_rev = settings.index(dataclasses.replace(setting, direction="rev"))
        arm, arm_rev = a.arm_series[j_mom], a.arm_series[j_rev]
        assert arm is not None and arm_rev is not None
        _assert_arm_is(arm, arm_rev, expected, setting)
    assert bites[True] >= 1 and bites[False] >= 1, bites


def test_47_panel_c1m_figures(
    c1m_blocks: dict[str, calibrate_k1.BlockSeries], c1m_panel: dict[str, calibrate_k1.BlockResult]
) -> None:
    assert list(c1m_panel) == list(C1M_BLOCKS)
    sizes = {"c1m-A": 18, "c1m-B0": 4, "c1m-B1": 4}
    for name, n in sizes.items():
        assert len(calibrate_k1.LINES_OF[name]) == n
        result = c1m_panel[name]
        for field in RESULT_FIELDS:
            assert getattr(result, field).shape == (n,), (name, field)
        assert result.with_figure.dtype == np.int64 and result.arm_with_figure.dtype == np.int64
    a = c1m_panel["c1m-A"]
    assert np.isfinite(a.arm_mean).all()
    assert (a.arm_with_figure > 0).all()
    for name in ("c1m-B0", "c1m-B1"):
        assert np.isnan(c1m_panel[name].arm_mean).all(), name
        assert (c1m_panel[name].arm_with_figure == 0).all(), name
    chosen = {"c1m-A": (0,), "c1m-B0": (0, 2), "c1m-B1": (0, 2)}
    for name, indices in chosen.items():
        result = c1m_panel[name]
        for i in indices:
            line = _line_of(c1m_blocks[name], i)
            assert np.isfinite(result.stat[i]), (name, i)
            np.testing.assert_allclose(result.stat[i], book.t_stat(line.tested_net), rtol=0, atol=1e-12)
            assert result.line_mean[i] == float(np.mean(line.net))
            assert result.with_figure[i] == line.with_figure
            assert 0.0 < result.p_boot[i] <= 1.0 and 0.0 < result.p_sign[i] <= 1.0


def test_47b_the_c1m_functions_ask_for_the_c1m_seed(
    monkeypatch: pytest.MonkeyPatch, c1m_blocks: dict[str, calibrate_k1.BlockSeries]
) -> None:
    # Every part's test seed is 20261201, so a part mix-up is invisible in the figures: record the part asked for.
    asked: list[str] = []
    real_seed_of = calibrate_k1.seed_of

    def recording_seed_of(part: str, purpose: Purpose) -> int:
        asked.append(part)
        return real_seed_of(part, purpose)

    class StopBuildError(Exception):
        pass

    def stop(*args: object, **kwargs: object) -> None:
        raise StopBuildError

    monkeypatch.setattr(calibrate_k1, "seed_of", recording_seed_of)
    monkeypatch.setattr(calibrate_k1.calibrate_c1m, "synthetic_inputs", stop)
    with pytest.raises(StopBuildError):
        calibrate_k1.c1m_block_series(T, 0, 1, 0)
    assert asked == ["c1m"]
    asked.clear()
    monkeypatch.setattr(calibrate_k1, "c1m_block_series", lambda *args: c1m_blocks)
    monkeypatch.setattr(calibrate_k1, "_null_generator", stop)
    with pytest.raises(StopBuildError):
        calibrate_k1.panel_c1m(T, 0, 1, 0, DRAWS)
    assert asked == ["c1m"]


def test_48_c1m_null_generators_are_those_of_the_draw_order(
    c1m_blocks: dict[str, calibrate_k1.BlockSeries], c1m_panel: dict[str, calibrate_k1.BlockResult]
) -> None:
    # Determinism is met by these equalities: the panel function and the fixture of the block series build the same
    # panel independently, so the panel function runs once for panel index 0 (and once for panel index 1 in test 53).
    for name, (a, f) in C1M_NULL_KEYS.items():
        assert calibrate_k1.BLOCK_OF[name].null_key == (a, f)
        rng = np.random.default_rng([20261201, 0, 1, 0, 2, a, f])
        expected = calibrate_k1.block_figures(c1m_blocks[name], DRAWS, rng)
        _assert_same_result(c1m_panel[name], expected)
    # the key of c1m-B1 is (1, 1): the key (1, 0) of c1m-B0 gives other draws on the very same series
    wrong = calibrate_k1.block_figures(c1m_blocks["c1m-B1"], DRAWS, np.random.default_rng([20261201, 0, 1, 0, 2, 1, 0]))
    got = c1m_panel["c1m-B1"]
    same = np.array_equal(wrong.p_boot, got.p_boot, equal_nan=True) and np.array_equal(
        wrong.p_sign, got.p_sign, equal_nan=True
    )
    assert not same
    np.testing.assert_array_equal(wrong.stat, got.stat)


# The XS2 part


def test_49_xs2_groups() -> None:
    block = calibrate_k1.BLOCK_OF["xs2"]
    groups = calibrate_k1._XS2_GROUPS
    assert len(groups) == 16
    assert sorted(j for members in groups.values() for j in members) == list(range(32))
    assert sum(key[0] == "placebo" for key in groups) == 8
    assert sum(key[0] in ("tbi", "clv") for key in groups) == 8
    for key, members in groups.items():
        assert len(members) == 2
        assert sorted(block.settings[j].direction for j in members) == ["mom", "rev"]
        assert all(block.settings[j].group_key == key for j in members)
        assert key[-1] == 0
    assert all(s.delay == 0 for s in block.settings)


def test_50_xs2_block_ties_to_xs2_calibration(
    xs2_block: calibrate_k1.BlockSeries, xs2_combo: calibrate_xs2.ComboResult
) -> None:
    assert (xs2_block.block, xs2_block.kind) == ("xs2", "stressed")
    assert len(xs2_block.series) == 32 and all(s is not None for s in xs2_block.series)
    assert xs2_block.arm_series is not None
    assert len(xs2_block.arm_series) == 32 and all(s is not None for s in xs2_block.arm_series)
    positions = [calibrate_xs2.SETTINGS.index(s) for s in calibrate_k1.BLOCK_OF["xs2"].settings]
    expected = xs2_combo.stat[positions]
    actual = np.array([book.t_stat(s.tested_net) for s in xs2_block.series])  # type: ignore[union-attr]
    assert np.isfinite(actual).sum() > 15
    np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-12, equal_nan=True)


def test_51_xs2_arm_is_the_delay_1_cell_book(xs2_block: calibrate_k1.BlockSeries, xs2_inputs: SimpleNamespace) -> None:
    """The arm of the real key with L 1 and H 1 of `tbi` equals XS2's own delay-1 cell book of that signal. XS2's own
    series holds its twin books too, so it starts on the latest first invested day of its cell book and its twins, never
    before the arm's start. The two are compared on their common days, which start on XS2's own start."""
    ctx = xs2_inputs.ctx
    assert xs2_block.arm_series is not None
    # both real delay-1 keys (tbi and clv), so an arm that reads the first key's score matrix is caught too
    for signal in ("tbi", "clv"):
        own_setting = next(
            s
            for s in calibrate_xs2.SETTINGS
            if (s.signal, s.direction, s.L, s.H, s.U, s.weights, s.delay) == (signal, "mom", 1, 1, 100, "q5", 1)
        )
        score = calibrate_xs2.score_of(own_setting, xs2_inputs.flow, xs2_inputs.scores)
        cell_book, twins = calibrate_xs2.group_books(ctx, own_setting, score)
        own = book.build_series(cell_book, twins, judge_from=ctx.judge_from)
        j_mom = _index_of("xs2", signal=signal, direction="mom", L=1, H=1, U=100, weights="q5")
        j_rev = _index_of("xs2", signal=signal, direction="rev", L=1, H=1, U=100, weights="q5")
        arm = xs2_block.arm_series[j_mom]
        arm_rev = xs2_block.arm_series[j_rev]
        assert arm is not None and arm_rev is not None
        assert arm.start >= ctx.judge_from, signal
        assert own.start >= arm.start, signal
        offset = own.start - arm.start
        assert len(arm.gross) - offset == len(own.gross), signal
        if signal == "tbi":
            assert np.any(own.gross != 0.0)
        for field in ("gross", "cost", "funding", "net"):
            assert np.array_equal(getattr(arm, field)[offset:], getattr(own, field)), (signal, field)
        assert np.array_equal(arm_rev.gross, -arm.gross), signal
        assert arm.tested_net is None


def test_51b_xs2_arm_restricts_a_long_lookback_score(
    xs2_block: calibrate_k1.BlockSeries, xs2_inputs: SimpleNamespace
) -> None:
    """The arm of the XS2 keys with L 30 is the book of XS2's own delay-1 carrier cell on `restrict(score,
    stale_lags(cell))`, built here from `book` without `own_book`. Test 51's keys have stale lags of 4 to 6 days and
    cannot tell a restricted arm from an unrestricted one, these have 33 to 120 days. The test asserts that the
    restriction changes the judged book of at least one key, so an arm on the unrestricted score cannot pass."""
    ctx = xs2_inputs.ctx
    block = calibrate_k1.BLOCK_OF["xs2"]
    assert xs2_block.arm_series is not None
    rates = (ctx.rate_open, ctx.rate_intraday)
    keys = [s for s in block.settings if s.direction == "mom" and s.L == 30]
    assert len(keys) == 8
    bites = 0
    for setting in keys:
        cell = dataclasses.replace(setting, delay=1).mom_cell
        assert (cell.L, cell.S, cell.direction, cell.delay) == (30, 0, "mom", 1)
        assert (cell.H, cell.U, cell.weights) == (setting.H, setting.U, setting.weights)
        score = calibrate_xs2.score_of(setting, xs2_inputs.flow, xs2_inputs.scores)
        expected = _delay_1_book_series(ctx, rates, book.restrict(score, book.stale_lags(cell)), cell)
        loose = _delay_1_book_series(ctx, rates, score, cell)
        if loose.start != expected.start or not np.array_equal(loose.gross, expected.gross):
            bites += 1
        j_mom = block.settings.index(setting)
        j_rev = block.settings.index(dataclasses.replace(setting, direction="rev"))
        arm, arm_rev = xs2_block.arm_series[j_mom], xs2_block.arm_series[j_rev]
        assert arm is not None and arm_rev is not None
        _assert_arm_is(arm, arm_rev, expected, setting)
    assert bites >= 1


def test_52_panel_xs2_figures_and_the_fixed_divisor(
    xs2_block: calibrate_k1.BlockSeries, xs2_panel: calibrate_k1.BlockResult
) -> None:
    lines = calibrate_k1.LINES_OF["xs2"]
    assert [ln.n for ln in lines] == [4, 4, 4, 4, 8, 8]
    for name in RESULT_FIELDS:
        assert getattr(xs2_panel, name).shape == (6,), name
    sizes = np.array([ln.n for ln in lines])
    assert (xs2_panel.with_figure <= sizes).all()
    assert (xs2_panel.arm_with_figure <= sizes).all()
    assert lines[0].line_id == "k1cal-xs2-tbi-mom"
    line = _line_of(xs2_block, 0)
    assert line.n == 4
    np.testing.assert_allclose(xs2_panel.stat[0], book.t_stat(line.tested_net), rtol=0, atol=1e-12)
    assert xs2_panel.line_mean[0] == float(np.mean(line.net))
    assert xs2_panel.with_figure[0] == line.with_figure

    # The divisor is the line's n (4) and not the number of members with a figure: one member is replaced by a 10-day
    # series (no figure), so the line is a quarter of the sum of the three others.
    t_len = len(xs2_block.panel_days)
    members = lines[0].members
    series = list(xs2_block.series)
    short = _tail(series[members[0]], 10, t_len)
    assert not k1_rules.figure_rule(short.tested_net)
    series[members[0]] = short
    hand = calibrate_k1.BlockSeries(
        block="xs2",
        kind=xs2_block.kind,
        panel_days=xs2_block.panel_days,
        series=tuple(series),
        arm_series=xs2_block.arm_series,
    )
    got = calibrate_k1.block_figures(hand, DRAWS, np.random.default_rng([20261201, 3]))
    present = [series[j] for j in members if k1_rules.figure_rule(series[j].tested_net)]  # type: ignore[union-attr]
    assert len(present) == 3
    first = min(s.start for s in present)
    total = np.zeros(t_len - first)
    for s in present:
        total[s.start - first :] += s.net
    assert abs(float(np.mean(total))) > 1e-9
    assert got.with_figure[0] == 3
    np.testing.assert_allclose(got.line_mean[0], float(np.mean(total / 4)), rtol=1e-12, atol=0.0)
    assert not np.isclose(got.line_mean[0], float(np.mean(total / 3)), rtol=1e-6, atol=0.0)
    comps = [
        k1_rules.component_of_series(series[j]) if k1_rules.figure_rule(series[j].tested_net) else None  # type: ignore[union-attr]
        for j in members
    ]
    assert comps[0] is None
    hand_line = k1_rules.family_line(comps, t_len=t_len)
    assert hand_line is not None and hand_line.n == 4 and hand_line.with_figure == 3
    np.testing.assert_allclose(got.stat[0], book.t_stat(hand_line.tested_net), rtol=0, atol=1e-12)


def test_52b_the_xs2_functions_ask_for_the_xs2_seed(
    monkeypatch: pytest.MonkeyPatch, xs2_block: calibrate_k1.BlockSeries
) -> None:
    # Every part's test seed is 20261201, so a part mix-up is invisible in the figures: record the part asked for.
    asked: list[str] = []
    real_seed_of = calibrate_k1.seed_of

    def recording_seed_of(part: str, purpose: Purpose) -> int:
        asked.append(part)
        return real_seed_of(part, purpose)

    class StopBuildError(Exception):
        pass

    def stop(*args: object, **kwargs: object) -> None:
        raise StopBuildError

    monkeypatch.setattr(calibrate_k1, "seed_of", recording_seed_of)
    monkeypatch.setattr(calibrate_k1.calibrate_xs2, "synthetic_flow", stop)
    with pytest.raises(StopBuildError):
        calibrate_k1.xs2_block_series(T, 1, 1, 0)
    assert asked == ["xs2"]
    asked.clear()
    monkeypatch.setattr(calibrate_k1, "xs2_block_series", lambda *args: xs2_block)
    monkeypatch.setattr(calibrate_k1, "_null_generator", stop)
    with pytest.raises(StopBuildError):
        calibrate_k1.panel_xs2(T, 1, 1, 0, DRAWS)
    assert asked == ["xs2"]


# Both parts


def test_53_determinism_and_the_panel_index(
    c1m_panel: dict[str, calibrate_k1.BlockResult],
    xs2_block: calibrate_k1.BlockSeries,
    xs2_panel: calibrate_k1.BlockResult,
) -> None:
    # Determinism is met by the equalities of tests 48 and 53 (the panel function against the block series of the
    # fixture, two independent builds of the same panel), so each panel function runs once for panel index 0 and once
    # for panel index 1.
    expected = calibrate_k1.block_figures(xs2_block, DRAWS, np.random.default_rng([20261201, 1, 1, 0, 2, 0, 0]))
    _assert_same_result(xs2_panel, expected)
    xs2_next = calibrate_k1.panel_xs2(T, 1, 1, 1, DRAWS)
    assert not np.array_equal(xs2_next.stat, xs2_panel.stat, equal_nan=True)
    c1m_next = calibrate_k1.panel_c1m(T, 0, 1, 1, DRAWS)
    assert list(c1m_next) == list(C1M_BLOCKS)
    assert not np.array_equal(c1m_next["c1m-A"].stat, c1m_panel["c1m-A"].stat, equal_nan=True)
    # the null generator is the one of section 5.6: another key or another shape gives other p values on one series
    other_key = calibrate_k1.block_figures(xs2_block, DRAWS, np.random.default_rng([20261201, 1, 1, 0, 2, 1, 0]))
    other_shape = calibrate_k1.block_figures(xs2_block, DRAWS, np.random.default_rng([20261201, 1, 0, 0, 2, 0, 0]))
    for other in (other_key, other_shape):
        same = np.array_equal(other.p_boot, xs2_panel.p_boot, equal_nan=True) and np.array_equal(
            other.p_sign, xs2_panel.p_sign, equal_nan=True
        )
        assert not same
        np.testing.assert_array_equal(other.stat, xs2_panel.stat)


def test_53b_refusals_build_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    # The first build step of each part raises an error that is not a ValueError, so a refusal that came only after a
    # build (or from inside the other calibration's own checks) fails here instead of passing after a panel was built.
    class BuildAttemptError(Exception):
        pass

    def no_build(*args: object, **kwargs: object) -> None:
        raise BuildAttemptError

    monkeypatch.setattr(calibrate_k1.calibrate_c1m, "synthetic_inputs", no_build)
    monkeypatch.setattr(calibrate_k1.calibrate_xs2, "synthetic_flow", no_build)
    # the stop is reached by a valid call of each part
    with pytest.raises(BuildAttemptError):
        calibrate_k1.panel_c1m(T, 0, 1, 0, DRAWS)
    with pytest.raises(BuildAttemptError):
        calibrate_k1.xs2_block_series(T, 1, 1, 0)
    for function, kind in ((calibrate_k1.panel_c1m, 0), (calibrate_k1.panel_xs2, 1)):
        with pytest.raises(ValueError):
            function(T, kind, True, 0, DRAWS)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            function(T, kind, 1, 0, 2.0)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            function(T, 2, 1, 0, DRAWS)
        with pytest.raises(ValueError):
            function(T, kind, 2, 0, DRAWS)
        with pytest.raises(ValueError):
            function(T, kind, 1, -1, DRAWS)
        with pytest.raises(ValueError):
            function(T, True, 1, 0, DRAWS)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            function(T, kind, 1, 0, 0)
        with pytest.raises(ValueError):
            function(T, kind, 1, 0, True)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            function("test", kind, 1, 0, DRAWS)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            function(T, kind, 1, np.int64(0), DRAWS)  # type: ignore[arg-type]
    for series_function in (calibrate_k1.c1m_block_series, calibrate_k1.xs2_block_series):
        with pytest.raises(ValueError):
            series_function(T, 2, 1, 0)
        with pytest.raises(ValueError):
            series_function(T, 0, 2, 0)
        with pytest.raises(ValueError):
            series_function(T, 0, 1, -1)
        with pytest.raises(ValueError):
            series_function(T, 0, 1, np.int64(0))  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            series_function("test", 0, 1, 0)  # type: ignore[arg-type]


def test_54_no_function_takes_a_seed() -> None:
    names = ("x1_block_series", "c1m_block_series", "xs2_block_series")
    for name in names:
        params = list(inspect.signature(getattr(calibrate_k1, name)).parameters)
        assert params == ["purpose", "kind_index", "shape_index", "panel_index"], name
    for name in ("panel_x1", "panel_c1m", "panel_xs2"):
        params = list(inspect.signature(getattr(calibrate_k1, name)).parameters)
        assert params == ["purpose", "kind_index", "shape_index", "panel_index", "draws"], name
    for name in names + ("panel_x1", "panel_c1m", "panel_xs2"):
        assert not any("seed" in p for p in inspect.signature(getattr(calibrate_k1, name)).parameters), name
