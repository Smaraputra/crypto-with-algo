"""Tests for sandbox.calibrate_as1 (part 1: the settings, the synthetic activity panel, one panel, the view, the counts
and the lines), on synthetic panels only.

No test here computes anything on a reserved seed. An autouse fixture replaces the four panel functions with guards that
raise for any seed of `as1_declaration.OWN_SEEDS` or `as1_declaration.SEEDS_IN_USE` and for `registered=True`, a second
autouse fixture of module scope refuses any generator whose first seed is reserved, and an AST test shows that no call
of the registered mode lies outside a refusal check. Every seed this file hands to a function lies in its own block
(`SEED_BLOCKS`). Most panels use the `tiny_shapes` of this file (50 coins, 520 and 560 days) so that the tests stay
fast. The rules file holds the tests of the counts, the order of the settings, the seeds, the real-data guard and the
source rules.
"""

from __future__ import annotations

import ast
import contextlib
import dataclasses
import hashlib
import json
import math
import re
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from sandbox import as1_cells, as1_features, book, calibrate_c1m, calibrate_x1, calibrate_xs2, synth, x1_cells
from sandbox import as1_declaration as decl
from sandbox import calibrate_as1 as cal
from sandbox.as1_declaration import AS1Cell

# The seed blocks of the Part 1 test files (R4). Both Part 1 files hold the same table.
SEED_BLOCKS = {
    "test_sandbox_calibrate_as1.py": (49290, 49309),
    "test_sandbox_calibrate_as1_rules.py": (49310, 49319),
}
SEED_RUN = 49290
SEED_SIGN = 49291
SEED_PATCHED = 49292
SEED_ATS = (49293, 49294)
SEED_FLOW = (49295, 49296)
SEED_ORDER = 49297
SEED_VIEW_ORDER = 49298
SEED_DESIGN = 49299
SEED_FOUR = 49300
SEED_VIEW = 49302
SEED_NULLS = 49303
SEED_LAW_DATA = 49305
SEED_LAW_NULLS = 49306
SEED_SUMMARY = 49307
SEED_HAND = 49308
SEED_VIEW_TIE = 49309
DRAWS = 12
RESERVED_FIRST = frozenset((*decl.OWN_SEEDS, *decl.SEEDS_IN_USE))

_REAL_FLOW = cal.synthetic_flow
_REAL_COMBO = cal.compute_combo
_REAL_VIEW_PANEL = cal.view_panel
_REAL_VIEW = cal.compute_view

# G1: the two tiny rows of the shape table. Explore has judge_from 0 as the registered explore shape has.
TINY_SHAPES = {
    "explore": {
        "days": 520,
        "judge_from": 0,
        "early_count": 30,
        "early_start_max": 0,
        "late_count": 20,
        "late_lo": 0,
        "late_hi": 520 - 151,
    },
    "sealed": {
        "days": 560,
        "judge_from": 300,
        "early_count": 30,
        "early_start_max": 5,
        "late_count": 20,
        "late_lo": 300,
        "late_hi": 560 - 31,
    },
}


class RegisteredRunBlocked(AssertionError):
    """Raised by the guard when a test reaches a panel of a reserved seed or of the registered mode."""


@pytest.fixture(autouse=True)
def _block_the_reserved_seeds(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(seed: int, registered: bool) -> bool:
        return bool(registered or seed in RESERVED_FIRST)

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


@contextlib.contextmanager
def tiny_shapes() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        for name, row in TINY_SHAPES.items():
            patch.setitem(synth.SHAPE_TABLE, name, dict(row))
        yield


@contextlib.contextmanager
def recording_keys(keys: list[list[int]]) -> Iterator[None]:
    """Record every list handed to `np.random.default_rng` (the guard of this file stays under it)."""
    inner = np.random.default_rng

    def record(seed: Any = None, *args: Any, **kwargs: Any) -> np.random.Generator:
        if isinstance(seed, (list, tuple)):
            keys.append([int(v) for v in seed])
        return inner(seed, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(np.random, "default_rng", record)
        yield


@pytest.fixture
def tiny() -> Iterator[None]:
    with tiny_shapes():
        yield


def patch_seeds(
    monkeypatch: pytest.MonkeyPatch,
    *,
    calibration: int | None = None,
    view: int | None = None,
    timing: int | None = None,
) -> None:
    """G3: set the module's own seed names (never the declaration's) so that no real seed reaches a computation."""
    if calibration is not None:
        monkeypatch.setattr(cal, "CALIBRATION_SEED", calibration)
    if view is not None:
        monkeypatch.setattr(cal, "VIEW_SEED", view)
    if timing is not None:
        monkeypatch.setattr(cal, "CALIBRATION_TIMING_SEED", timing)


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


def _days(t_len: int) -> np.ndarray:
    return (synth.PANEL_START_DAY + np.arange(t_len, dtype=np.int64)) * book.DAY_MS


def _panel_of(open_: np.ndarray, close: np.ndarray, quote_volume: np.ndarray, volume: np.ndarray | None = None):
    """A hand panel from open, close and quote volume (NaN where the coin has no bar)."""
    t_len, n = open_.shape
    return book.Panel(
        days=_days(t_len),
        symbols=tuple(f"{chr(65 + i)}USDT" for i in range(n)),
        open=open_,
        high=np.fmax(open_, close),
        low=np.fmin(open_, close),
        close=close,
        volume=quote_volume if volume is None else volume,
        quote_volume=quote_volume,
    )


def _hand_panel(start: np.ndarray, end: np.ndarray, t_len: int, rng: np.random.Generator) -> book.Panel:
    n = len(start)
    day = np.arange(t_len)[:, None]
    life = (day >= start[None, :]) & (day < end[None, :])
    opens = 100.0 * np.exp(rng.normal(0.0, 0.02, (t_len, n)))
    closes = opens * np.exp(rng.normal(0.0, 0.04, (t_len, n)))
    volume = rng.uniform(10.0, 100.0, (t_len, n))

    def keep(a: np.ndarray) -> np.ndarray:
        return np.where(life, a, np.nan)

    return book.Panel(
        days=_days(t_len),
        symbols=tuple(f"{chr(65 + i)}USDT" for i in range(n)),
        open=keep(opens),
        high=keep(np.maximum(opens, closes) * 1.01),
        low=keep(np.minimum(opens, closes) * 0.99),
        close=keep(closes),
        volume=keep(volume),
        quote_volume=keep(volume * closes),
    )


def _build(flow: Any) -> SimpleNamespace:
    scores = cal.flow_scores(flow)
    ctx = cal.panel_context(flow.panel, flow.sp.judge_from)
    matrices = cal.group_matrices(flow, scores)
    series = cal.setting_series(ctx, matrices)
    return SimpleNamespace(flow=flow, scores=scores, ctx=ctx, matrices=matrices, series=series)


@pytest.fixture(scope="module")
def tiny_run() -> Iterator[SimpleNamespace]:
    """Independent kind, explore shape, tiny: the combo twice, the flow, the scores and the series, with the lists
    handed to `default_rng` while the combos ran."""
    keys: list[list[int]] = []
    with tiny_shapes(), recording_keys(keys):
        first = _REAL_COMBO(SEED_RUN, 0, 0, 0, DRAWS)
        repeat = _REAL_COMBO(SEED_RUN, 0, 0, 0, DRAWS)
        flow = _REAL_FLOW(SEED_RUN, 0, 0, 0)
    yield SimpleNamespace(first=first, repeat=repeat, keys=keys, key=[SEED_RUN, 0, 0, 0], **vars(_build(flow)))


@pytest.fixture(scope="module")
def sealed_run() -> Iterator[SimpleNamespace]:
    """Stressed kind, sealed shape, tiny (judge_from 300): the combo, the flow, the scores and the series."""
    with tiny_shapes():
        combo = _REAL_COMBO(SEED_FOUR, 1, 1, 0, DRAWS)
        flow = _REAL_FLOW(SEED_FOUR, 1, 1, 0)
    yield SimpleNamespace(combo=combo, key=[SEED_FOUR, 1, 1, 0], **vars(_build(flow)))


@pytest.fixture(scope="module")
def other_combos() -> dict[tuple[int, int], Any]:
    """The two combos the other fixtures do not hold: independent sealed and stressed explore."""
    with tiny_shapes():
        return {
            (0, 1): _REAL_COMBO(SEED_FOUR, 0, 1, 0, DRAWS),
            (1, 0): _REAL_COMBO(SEED_FOUR, 1, 0, 0, DRAWS),
        }


# 3. Carrier cells and lags


def test_every_setting_runs_on_the_res_carrier_with_hand_lags() -> None:
    for s in cal.SETTINGS:
        assert s.book_cell.signal == decl.CARRIER_SIGNAL and s.book_cell.S == 0 and s.book_cell.L == s.L
        assert s.mom_cell.direction == "mom" and dataclasses.replace(s.mom_cell, direction=s.direction) == s.book_cell
        assert s.stale_lags == book.stale_lags(s.book_cell)
    cases = (
        (cal.Setting("avol", "mom", 1, 1, 100, "q5", 0), (63, 64, 65)),
        (cal.Setting("avol", "mom", 1, 1, 100, "q5", 1), (64, 65, 66)),
        (cal.Setting("avol", "mom", 30, 28, 100, "q5", 0), (119, 149, 179)),
        (cal.Setting("vret", "mom", 7, 1, 100, "q5", 0), (69, 76, 83)),
        (cal.Setting("vret", "mom", 7, 1, 100, "q5", 1), (70, 77, 84)),
        (cal.Setting("vret", "mom", 7, 28, 100, "q5", 0), (96, 103, 110)),
        (cal.Setting(cal.PLACEBO, "mom", 1, 1, 100, "q5", 0), (63, 64, 65)),
    )
    for setting, lags in cases:
        assert book.stale_lags(setting.book_cell) == lags
        assert setting.stale_lags == lags
    rows = cal.design()["settings"]
    assert [r["staleLags"] for r in rows] == [list(s.stale_lags) for s in cal.SETTINGS]
    # The twelve grid settings (H 28 with U 100) are cells of the declaration, with its carrier and its lags.
    grid = [s for s in cal.SETTINGS if not s.is_placebo and s.H == 28]
    assert len(grid) == 12
    for s in grid:
        cell = AS1Cell(s.signal, s.L, s.direction, s.H, s.U, s.weights, s.delay)
        assert s.book_cell == decl.carrier(cell)
        assert s.stale_lags == decl.stale_lags(cell) == decl.stale_lag_values(cell)


# 4. Grid cells and the study's books


def test_the_books_of_the_real_settings_equal_the_study_books_and_the_grid_cells_tie(tiny_run: SimpleNamespace) -> None:
    run = tiny_run
    flow, ctx = run.flow, run.ctx
    assert flow.sp.judge_from == 0
    base = dataclasses.replace(x1_cells.prepare_panel(flow.panel, {}), cost50=book.zero_cost(flow.panel))
    prep = as1_cells.AS1Prepared(base=base, scores=run.scores)
    signs, blocks = x1_cells.sign_matrix(flow.panel.days, SEED_SIGN, draws=20)
    real = [(j, s) for j, s in enumerate(cal.SETTINGS) if not s.is_placebo]
    assert len(real) == 30
    refused = grid = 0
    for j, setting in real:
        # The score is handed to `_cell_books` and the carrier is the setting's own book cell.
        score = cal.score_of(setting, flow, run.scores)
        _, study_book, study_twins = as1_cells._cell_books(base, score, setting.book_cell)
        mom_book, mom_twins = cal.group_books(ctx, setting, score)
        if setting.direction == "rev":
            mom_book, mom_twins = book.mirror(mom_book), tuple(book.mirror(b) for b in mom_twins)
        assert _books_equal(study_book, mom_book), setting.setting_id
        assert len(study_twins) == len(mom_twins) == 3
        assert all(_books_equal(a, b) for a, b in zip(study_twins, mom_twins, strict=True)), setting.setting_id
        fields = (setting.signal, setting.L, setting.direction, setting.H, setting.U, setting.weights, setting.delay)
        if setting.H == 1 and setting.U == 100:
            with pytest.raises(ValueError, match="excluded"):
                AS1Cell(*fields)
            refused += 1
            continue
        cell = AS1Cell(*fields)
        result = as1_cells.score_book_cell(
            prep, cell, module_seed=SEED_RUN, sign_signs=signs, sign_blocks=blocks, draws=20
        )
        assert result.status == x1_cells.STATUS_OK, setting.setting_id
        assert np.array_equal(result.tested_net, run.series[j].tested_net), setting.setting_id
        assert result.observed == run.first.stat[j], setting.setting_id
        assert result.start == run.series[j].start, setting.setting_id
        grid += 1
    assert refused == 18 and grid == 12


# 5. A placebo is judged from its own signal and no res score is computed (gate 290)


def test_a_placebo_is_judged_from_its_own_signal_and_no_calibration_path_computes_res(
    tiny: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    for signal in ("avol", "ats", "vret"):
        assert not _find(signal, L=cal.LOOKBACKS_BY_SIGNAL[signal][0], H=1)[1].is_placebo
    placebo = _find("placebo", L=1, H=1)[1]
    assert placebo.is_placebo and placebo.signal == cal.PLACEBO and placebo.book_cell.signal == "res"
    assert placebo.book_cell == _find("avol", L=1, H=1)[1].book_cell == _find("ats", L=1, H=1)[1].book_cell
    kinds: list[str] = []
    real_signal = book.signal

    def spy_signal(*args: Any, **kwargs: Any) -> Any:
        kind = args[1] if len(args) > 1 else kwargs["kind"]
        kinds.append(kind)
        if kind != "ret":
            raise AssertionError(f"a calibration path computed the kind {kind}")
        return real_signal(*args, **kwargs)

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a calibration path called Prepared.score")

    monkeypatch.setattr(book, "signal", spy_signal)
    monkeypatch.setattr(x1_cells.Prepared, "score", boom)
    for k, s in ((0, 0), (1, 1)):
        kinds.clear()
        result = cal.compute_combo(SEED_PATCHED, k, s, 0, 8)
        assert result.p_boot.shape == result.p_sign.shape == result.stat.shape == (46,)
        assert len(kinds) >= 1 and "ret" in kinds and set(kinds) <= {"ret"}
    tree = ast.parse(Path(cal.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            on_book = isinstance(node.func.value, ast.Name) and node.func.value.id == "book"
            assert not (on_book and node.func.attr == "signal"), f"line {node.lineno} calls book.signal"
            assert node.func.attr not in {"score", "residual_returns", "prepare_panel", "prepare_as1"}, node.lineno
        if isinstance(node, ast.Import):
            assert not {"x1_cells", "as1_cells"} & {part for a in node.names for part in a.name.split(".")}
        if isinstance(node, ast.ImportFrom):
            assert not {"x1_cells", "as1_cells"} & set((node.module or "").split("."))
            assert not {"x1_cells", "as1_cells"} & {a.name for a in node.names}


# 6. Scores through the features


def test_the_scores_come_from_the_study_features_at_the_calibration_lookbacks(
    tiny_run: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    real = as1_features.scores_from_activity

    def spy(*args: Any, **kwargs: Any) -> Any:
        calls.append((args, kwargs))
        return real(*args, **kwargs)

    monkeypatch.setattr(as1_features, "scores_from_activity", spy)
    flow = tiny_run.flow
    scores = cal.flow_scores(flow)
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert len(args) == 2 and args[0] is flow.panel and args[1] is flow.trades
    assert kwargs["masked_months"] is None and tuple(kwargs["signals"]) == decl.SIGNALS
    assert dict(kwargs["lookbacks"]) == {"avol": (1, 30), "ats": (1, 30), "vret": (7, 30)}
    assert dict(kwargs["lookbacks"]) == dict(cal.LOOKBACKS_BY_SIGNAL)
    assert set(scores.matrices) == {("avol", 1), ("avol", 30), ("ats", 1), ("ats", 30), ("vret", 7), ("vret", 30)}
    with pytest.raises(ValueError):
        as1_features.signal_matrix(scores, "vret", 1)
    for signal in decl.SIGNALS:
        assert cal.LOOKBACKS_BY_SIGNAL[signal] == (min(decl.LOOKBACKS_BY_SIGNAL[signal]), 30)
        assert 30 in decl.LOOKBACKS_BY_SIGNAL[signal]
    for key, matrix in scores.matrices.items():
        assert _same(matrix, tiny_run.scores.matrices[key]), key


# 7. score_of


def test_score_of_returns_the_placebo_matrix_or_the_study_matrix(tiny_run: SimpleNamespace) -> None:
    flow, scores = tiny_run.flow, tiny_run.scores
    assert cal.score_of(_find("placebo", L=1, H=1, U=30)[1], flow, scores) is flow.placebo[1]
    assert cal.score_of(_find("placebo", "rev", L=30, H=28)[1], flow, scores) is flow.placebo[30]
    got = cal.score_of(_find("avol", L=30, H=28)[1], flow, scores)
    assert np.array_equal(got, as1_features.signal_matrix(scores, "avol", 30), equal_nan=True)
    for signal, L in (("ats", 1), ("vret", 7)):
        want = as1_features.signal_matrix(scores, signal, L)
        assert cal.score_of(_find(signal, L=L, H=1)[1], flow, scores) is want
    # Every member of a group reads the one score matrix object of its group.
    for key, members in cal.GROUPS.items():
        for j in members:
            assert cal.score_of(cal.SETTINGS[j], flow, scores) is tiny_run.matrices[key]
    # Three settings with one book cell read three different matrices.
    triple = [_find(signal, L=1, H=1)[1] for signal in ("avol", "ats", "placebo")]
    assert len({id(tiny_run.matrices[s.group_key]) for s in triple}) == 3


# 8. The B2 test


@pytest.mark.parametrize(("kind_index", "seed"), [(0, SEED_ATS[0]), (1, SEED_ATS[1])])
def test_ats_at_l_1_differs_from_avol_at_l_1_on_almost_every_coin_day(tiny: None, kind_index: int, seed: int) -> None:
    flow = cal.synthetic_flow(seed, kind_index, 0, 0)
    scores = cal.flow_scores(flow)
    a = as1_features.signal_matrix(scores, "ats", 1)
    v = as1_features.signal_matrix(scores, "avol", 1)
    both = np.isfinite(a) & np.isfinite(v)
    assert both.sum() > 0
    assert (np.abs(a - v)[both] > 1e-9).mean() >= 0.99


# 9. The trade-size law, by hand


def test_the_trade_size_law_by_hand() -> None:
    open_ = np.ones((2, 2))
    close = np.array([[math.exp(0.1), 1.0], [math.exp(0.5), 1.0]])
    quote = np.full((2, 2), 100.0)
    panel = _panel_of(open_, close, quote)
    bar = np.ones((2, 2), dtype=bool)
    e = np.array([0.0, 1.0])
    z = np.array([[0.5, 0.0], [0.0, 0.25]])
    out = cal.trades_from_draws(panel, bar, e, z)
    assert out.dtype == np.float64 and out.shape == (2, 2)
    # u is 2 in the first cell and capped at 4 in the third: ln s is 1.1, 0.8, 1.2 and 1.05.
    want = 100.0 * np.exp(-np.array([[1.1, 0.8], [1.2, 1.05]]))
    np.testing.assert_allclose(out, want, rtol=1e-12, atol=0)
    np.testing.assert_allclose(out, [[33.2871, 44.9329], [30.1194, 34.9938]], rtol=0, atol=5e-5)
    gone = bar.copy()
    gone[0, 1] = False
    with_gap = cal.trades_from_draws(panel, gone, e, z)
    assert np.isnan(with_gap[0, 1]) and np.isfinite(with_gap[[0, 1, 1], [0, 0, 1]]).all()
    # There is no floor: a quote volume of 1 and ln s of 1.2 gives about 0.3012, below 1.
    small = cal.trades_from_draws(_panel_of(open_, close, np.ones((2, 2))), bar, e, z)
    assert small[1, 0] < 1.0
    np.testing.assert_allclose(small[1, 0], math.exp(-1.2), rtol=1e-12)
    np.testing.assert_allclose(small[1, 0], 0.3012, rtol=0, atol=5e-5)
    with pytest.raises(ValueError, match="shape"):
        cal.trades_from_draws(panel, bar[:1], e, z)
    with pytest.raises(ValueError, match="one value per coin"):
        cal.trades_from_draws(panel, bar, e[:1], z)


# 10. The volume law is XS2's


def test_the_volume_law_is_the_one_of_xs2_and_no_share_is_drawn() -> None:
    rng = np.random.default_rng(SEED_HAND)
    t_len = 40
    start = np.array([0, 5, 0, 12], dtype=np.int64)
    end = np.array([40, 40, 25, 40], dtype=np.int64)
    panel = _hand_panel(start, end, t_len, rng)
    log_factor = rng.normal(0.0, 0.4, (t_len, 4))
    mine = cal.flow_from_draws(panel, start, end, log_factor)
    theirs = calibrate_xs2.flow_from_draws(panel, start, end, log_factor, np.zeros(panel.open.shape))
    for name in ("bar", "multiplier", "volume", "quote_volume"):
        assert np.array_equal(getattr(mine, name), getattr(theirs, name), equal_nan=True), name
    assert cal.FlowArrays._fields == ("bar", "multiplier", "volume", "quote_volume")
    assert {f.name for f in dataclasses.fields(cal.SyntheticFlow)} == {
        "sp",
        "panel",
        "trades",
        "placebo",
        "bar",
        "log_factor",
        "e",
        "z",
        "multiplier",
    }
    with pytest.raises(ValueError, match="shape"):
        cal.flow_from_draws(panel, start, end, log_factor[:-1])
    with pytest.raises(ValueError, match="one day per coin"):
        cal.flow_from_draws(panel, start[:2], end, log_factor)


# 11. The listing decay, by hand


def test_the_listing_decay_by_hand() -> None:
    t_len = 25
    open_ = np.full((t_len, 1), np.nan)
    open_[2:, 0] = 1.0
    quote = np.where(np.isfinite(open_), 1.0, np.nan)
    panel = _panel_of(open_, open_.copy(), quote)
    start, end = np.array([2], dtype=np.int64), np.array([t_len], dtype=np.int64)
    out = cal.flow_from_draws(panel, start, end, np.zeros((t_len, 1)))
    assert np.isnan(out.multiplier[:2, 0]).all() and np.isfinite(out.multiplier[2:, 0]).all()
    assert not out.bar[:2].any() and out.bar[2:].all()
    np.testing.assert_allclose(out.multiplier[2, 0], np.exp(1.5), rtol=1e-12)
    np.testing.assert_allclose(out.multiplier[22, 0], np.exp(1.5 * np.exp(-1.0)), rtol=1e-12)
    np.testing.assert_allclose(out.multiplier[2, 0], 4.481689, rtol=0, atol=5e-7)
    np.testing.assert_allclose(out.multiplier[22, 0], 1.73641, rtol=0, atol=5e-6)
    # The multiplier falls with the age of the coin.
    assert (np.diff(out.multiplier[2:, 0]) < 0).all()
    np.testing.assert_allclose(out.volume[2:, 0], out.multiplier[2:, 0], rtol=1e-15)


# 12. The same-day ties, in both kinds


def test_the_same_day_ties_by_hand_and_in_both_kinds_of_panel(tiny: None) -> None:
    t_len = 6
    open_ = np.ones((t_len, 2))
    open_[0, :] = np.nan
    close = open_.copy()
    close[3, 1] = math.exp(0.1)
    quote = np.where(np.isfinite(open_), 100.0, np.nan)
    panel = _panel_of(open_, close, quote)
    start, end = np.array([1, 1], dtype=np.int64), np.array([t_len, t_len], dtype=np.int64)
    arrays = cal.flow_from_draws(panel, start, end, np.zeros((t_len, 2)))
    new = dataclasses.replace(panel, volume=arrays.volume, quote_volume=arrays.quote_volume)
    trades = cal.trades_from_draws(new, arrays.bar, np.zeros(2), np.zeros((t_len, 2)))
    ratio_quote = new.quote_volume[:, 1] / new.quote_volume[:, 0]
    ratio_trades = trades[:, 1] / trades[:, 0]
    np.testing.assert_allclose(ratio_quote[3], math.exp(2), rtol=1e-12)
    np.testing.assert_allclose(ratio_quote[3], 7.389056, rtol=0, atol=5e-7)
    np.testing.assert_allclose(ratio_trades[3], math.exp(2) / math.exp(0.6), rtol=1e-12)
    np.testing.assert_allclose(ratio_trades[3], math.exp(1.4), rtol=1e-12)
    np.testing.assert_allclose(ratio_trades[3], 4.0552, rtol=0, atol=5e-5)
    other = [1, 2, 4, 5]
    np.testing.assert_allclose(ratio_quote[other], 1.0, rtol=1e-12)
    np.testing.assert_allclose(ratio_trades[other], 1.0, rtol=1e-12)
    # Through the synthetic flow of both kinds, the trades times exp(ln s) are the quote volume.
    for seed, kind_index in ((SEED_FLOW[0], 0), (SEED_FLOW[1], 1)):
        flow = cal.synthetic_flow(seed, kind_index, 0, 0)
        bar = flow.bar
        move = np.log(flow.panel.close[bar] / flow.panel.open[bar])
        u = np.minimum(np.abs(move) / 0.05, 4.0)
        e = np.broadcast_to(flow.e[None, :], bar.shape)[bar]
        ln_s = 0.8 * e + flow.z[bar] + 0.3 * u
        np.testing.assert_allclose(flow.trades[bar] * np.exp(ln_s), flow.panel.quote_volume[bar], rtol=1e-10, atol=0)
        assert np.isnan(flow.trades[~bar]).all() and (u > 0).any()


# 13. The draw order


def test_the_main_stream_follows_the_stated_order_and_the_trade_noise_is_by_hand(tiny: None) -> None:
    flow = cal.synthetic_flow(SEED_ORDER, 0, 0, 0)
    rng = np.random.default_rng([SEED_ORDER, 0, 0, 0])
    sp = synth.make_panel(rng, cal.KINDS[0], cal.SHAPES[0])
    placebo = {L: synth.placebo_scores(rng, sp, L) for L in (1, 30)}
    t_len, n = sp.panel.open.shape
    innov_v = rng.standard_normal((t_len, n))
    first_v = rng.standard_normal(n)
    e = rng.standard_normal(n)
    innov_z = rng.standard_normal((t_len, n))
    first_z = rng.standard_normal(n)
    for L in (1, 30):
        assert _same(flow.placebo[L], placebo[L])
    assert _same(flow.sp.panel.close, sp.panel.close)
    bar = book.has_bar(sp.panel)
    assert np.array_equal(flow.bar, bar)
    factor = _by_hand_ar1(sp, innov_v, first_v, 0.95, 0.4, 0.0)
    np.testing.assert_allclose(flow.log_factor[bar], factor[bar], rtol=0, atol=1e-12)
    assert np.array_equal(flow.e, e)
    # G7: z is the AR(1) with the STATIONARY standard deviation 0.15, written day by day.
    z = _by_hand_ar1(sp, innov_z, first_z, 0.9, 0.15, 0.0)
    np.testing.assert_allclose(flow.z[bar], z[bar], rtol=0, atol=1e-12)
    np.testing.assert_allclose(flow.z[sp.start, np.arange(n)], 0.15 * first_z, rtol=0, atol=1e-15)
    wrong = _by_hand_ar1(sp, innov_z, first_z, 0.9, 0.15 / math.sqrt(1.0 - 0.81), 0.0)
    assert not np.allclose(flow.z[bar], wrong[bar], rtol=0, atol=1e-6)
    # The whole arrays through the module's own helper, and the trades from the stored draws.
    again = np.random.default_rng([SEED_ORDER, 0, 0, 0])
    sp2 = synth.make_panel(again, "independent", "explore")
    for L in (1, 30):
        synth.placebo_scores(again, sp2, L)
    log_factor = calibrate_c1m.ar1_matrix(again, t_len, sp2.start, cal.VOLUME_FACTOR)
    assert _same(flow.log_factor, log_factor)
    assert np.array_equal(again.standard_normal(n), flow.e)
    assert _same(flow.z, calibrate_c1m.ar1_matrix(again, t_len, sp2.start, cal.TRADE_NOISE))
    assert _same(flow.trades, cal.trades_from_draws(flow.panel, flow.bar, flow.e, flow.z))
    # A generator that draws e before the volume factor gives another log factor, so the order is observable.
    swapped = np.random.default_rng([SEED_ORDER, 0, 0, 0])
    sp3 = synth.make_panel(swapped, "independent", "explore")
    for L in (1, 30):
        synth.placebo_scores(swapped, sp3, L)
    swapped.standard_normal(n)
    assert not _same(calibrate_c1m.ar1_matrix(swapped, t_len, sp3.start, cal.VOLUME_FACTOR), flow.log_factor)


def test_the_null_stream_key_and_the_view_stream_key_are_recorded(tiny: None, tiny_run: SimpleNamespace) -> None:
    assert [SEED_RUN, 0, 0, 0] in tiny_run.keys and [SEED_RUN, 0, 0, 0, 2, 0, 0] in tiny_run.keys
    keys: list[list[int]] = []
    with recording_keys(keys):
        for shape_index, panel_index in ((1, 3), (0, 2)):
            vp = cal.view_panel(SEED_VIEW_ORDER, shape_index, panel_index)
            assert [SEED_VIEW_ORDER, 9, shape_index, panel_index] in keys
            rng = np.random.default_rng([SEED_VIEW_ORDER, 9, shape_index, panel_index])
            sp = synth.make_panel(rng, "independent", synth.SHAPES[shape_index])
            assert _same(vp.sp.panel.close, sp.panel.close)
            rng.standard_normal(sp.panel.open.shape)
            rng.standard_normal(sp.panel.open.shape)
            assert vp.rng.bit_generator.state == rng.bit_generator.state
    # A flow of another kind, shape and panel index draws on its own key.
    flow_keys: list[list[int]] = []
    with recording_keys(flow_keys):
        cal.synthetic_flow(SEED_ORDER, 1, 1, 4)
    assert [SEED_ORDER, 1, 1, 4] in flow_keys


# 15. The design and its hash


def test_the_design_holds_every_constant(monkeypatch: pytest.MonkeyPatch) -> None:
    d = cal.design()
    keys = (
        "study synth synthHash kinds shapes flow settings groups signals lookbacksBySignal placeboLs holds "
        "carrierSignal referenceWindowDays view tested checks scopeRule draws meanBlock signBlockDays levels lines "
        "jointLine grossJointLine meanTBound noFigureLine registeredPanels viewPanels tolerance seeds minStatDays "
        "minCandidates lamLags drawOrder rulings"
    )
    assert set(d) == set(keys.split()) and len(d) == 36
    assert d["study"] == "as1-calibration" and d["synthHash"] == synth.design_hash() and d["synth"] == synth.design()
    assert len(d["settings"]) == 46 and d["groups"] == 23 and d["signals"] == list(decl.SIGNALS)
    assert d["lookbacksBySignal"] == {"avol": [1, 30], "ats": [1, 30], "vret": [7, 30]}
    assert d["placeboLs"] == [1, 30] and d["holds"] == [1, 28] and d["carrierSignal"] == "res"
    assert d["referenceWindowDays"] == decl.REFERENCE_WINDOW_DAYS
    assert d["lines"] == {"0.01": 74, "0.05": 285} and d["jointLine"] == 51 and d["grossJointLine"] == 90
    assert d["meanTBound"] == 0.40 and d["noFigureLine"] == 300 and d["registeredPanels"] == 3_000
    assert d["viewPanels"] == 500 and d["draws"] == 500 and d["meanBlock"] == 5.0 and d["levels"] == [0.01, 0.05]
    assert d["checks"] == {"level": 496, "joint": 62, "grossJoint": 30, "meanT": 60, "noFigure": 184}
    assert d["scopeRule"] == cal.SCOPE_RULE and len(d["rulings"]) == len(cal.RULINGS) and len(d["drawOrder"]) == 3
    assert d["minStatDays"] == 30 and d["minCandidates"] == 10 and d["lamLags"] == 10 and d["signBlockDays"] == 5
    assert d["tolerance"] == calibrate_x1.TOLERANCE
    assert d["seeds"] == {
        "calibration": cal.CALIBRATION_SEED,
        "view": cal.VIEW_SEED,
        "timing": cal.CALIBRATION_TIMING_SEED,
        "trial": cal.TRIAL_SEED,
        "module": decl.MODULE_SEED,
        "sign": decl.SIGN_SEED,
    }
    assert d["view"]["sizes"] == [0.10, 0.02] and d["view"]["streamCode"] == 9 and d["view"]["line"] == "none"
    assert d["view"]["setting"] == cal.VIEW_SETTING and "lags (3, 4, 5)" in d["view"]["scope"]
    assert "not what the settings of AS1 see" in d["view"]["scope"]
    flow = d["flow"]
    assert flow["volumeFactor"]["coefficient"] == 0.95 and flow["volumeFactor"]["sd"] == 0.4
    assert flow["listing"]["boost"] == 1.5 and flow["listing"]["decayDays"] == 20.0
    assert flow["tie"]["moveScale"] == 0.05 and flow["tie"]["moveCap"] == 4.0
    size = flow["tradeSize"]
    assert (size["coefficient"], size["mean"], size["sd"]) == (0.9, 0.0, 0.15)
    assert size["meanSlope"] == 0.8 and size["tie"] == 0.3 and "ln s" in size["rule"] and "no floor" in size["rule"]
    assert any("trade-size" in text for text in d["drawOrder"]) and "share" not in flow
    json.loads(synth.canonical_json(d))
    base = cal.design_hash()
    assert base == cal.design_hash() and re.fullmatch(r"[0-9a-f]{64}", base)
    assert base == hashlib.sha256(synth.canonical_json(cal.design()).encode("ascii")).hexdigest()
    assert cal.design_hash(100) != cal.design_hash(500)
    with monkeypatch.context() as patch:
        patch.setattr(cal, "TRADE_MEAN_SLOPE", 0.9)
        assert cal.design_hash() != base
    with monkeypatch.context() as patch:
        patch_seeds(patch, calibration=SEED_DESIGN)
        assert cal.design_hash() != base and cal.design()["seeds"]["calibration"] == SEED_DESIGN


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
        (c, "VOLUME_FACTOR", dataclasses.replace(c.VOLUME_FACTOR, sd=0.5)),
        (c, "LISTING_BOOST", 1.6),
        (c, "LISTING_DECAY_DAYS", 21.0),
        (c, "TIE_MOVE_SCALE", 0.06),
        (c, "TIE_MOVE_CAP", 5.0),
        (c, "TRADE_NOISE", dataclasses.replace(c.TRADE_NOISE, coefficient=0.8)),
        (c, "TRADE_NOISE", dataclasses.replace(c.TRADE_NOISE, mean=0.1)),
        (c, "TRADE_NOISE", dataclasses.replace(c.TRADE_NOISE, sd=0.16)),
        (c, "TRADE_MEAN_SLOPE", 0.9),
        (c, "TRADE_TIE", 0.4),
        (c, "LOOKBACKS_BY_SIGNAL", {"avol": (1, 31), "ats": (1, 30), "vret": (7, 30)}),
        (c, "PLACEBO_LS", (1, 31)),
        (c, "HOLDS", (1, 27)),
        (c, "VIEW_SIZES", (0.10, 0.03)),
        (c, "VIEW_SETTING", {**c.VIEW_SETTING, "U": 40}),
        (c, "VIEW_STREAM_CODE", 8),
        (c, "MEAN_BLOCK", 6.0),
        (c, "CALIBRATION_TIMING_SEED", SEED_DESIGN),
        (c, "VIEW_SEED", SEED_DESIGN),
        (c, "TRIAL_SEED", SEED_DESIGN),
        (c, "CALIBRATION_SEED", SEED_DESIGN),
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


# 16. Panel context and compute_combo


def test_two_calls_on_a_test_seed_give_identical_arrays(tiny_run: SimpleNamespace) -> None:
    ctx = tiny_run.ctx
    assert not ctx.cost.any() and not ctx.rate_open.any() and not ctx.rate_intraday.any()
    assert ctx.judge_from == 0 and ctx.panel is tiny_run.flow.panel
    for name in ("p_boot", "p_sign", "stat"):
        a, b = getattr(tiny_run.first, name), getattr(tiny_run.repeat, name)
        assert a.dtype == np.float64 and a.shape == (46,) and _same(a, b), name
    assert set(tiny_run.first.seconds) == {"flow_and_scores", "books", "nulls"}
    assert all(v >= 0.0 for v in tiny_run.first.seconds.values())
    result = tiny_run.first
    finite = np.isfinite(result.stat)
    assert finite.sum() >= 30
    assert np.array_equal(finite, np.isfinite(result.p_boot)) and np.array_equal(finite, np.isfinite(result.p_sign))
    assert ((result.p_boot[finite] > 0) & (result.p_boot[finite] <= 1)).all()
    assert ((result.p_sign[finite] > 0) & (result.p_sign[finite] <= 1)).all()
    for j in np.flatnonzero(~finite):
        assert len(tiny_run.series[j].tested_net) < book.MIN_STAT_DAYS or np.isnan(
            book.t_stat(tiny_run.series[j].tested_net)
        )


def test_a_series_of_exactly_30_days_has_a_figure_and_one_of_29_has_none() -> None:
    rng = np.random.default_rng(SEED_LAW_DATA)
    t_len = 60
    days = _days(t_len)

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

    p_boot, p_sign, stat = cal.run_nulls(days, [series(30), series(29)], 20, np.random.default_rng(SEED_LAW_NULLS))
    assert np.isfinite([p_boot[0], p_sign[0], stat[0]]).all() and np.isnan([p_boot[1], p_sign[1], stat[1]]).all()


def test_the_figures_follow_every_tiny_shape_in_each_kind(
    tiny_run: SimpleNamespace, sealed_run: SimpleNamespace, other_combos: dict[tuple[int, int], Any]
) -> None:
    # R6: a tiny shape too short to judge any day fails here by name.
    results = {(0, 0): tiny_run.first, (1, 1): sealed_run.combo, **other_combos}
    assert set(results) == set(cal.combos())
    real_h28 = [j for j, s in enumerate(cal.SETTINGS) if not s.is_placebo and s.H == 28]
    placebo = [j for j, s in enumerate(cal.SETTINGS) if s.is_placebo]
    assert len(real_h28) == 12 and len(placebo) == 16
    for key, result in results.items():
        assert result.stat.shape == (46,), key
        assert np.isfinite(result.stat[real_h28]).any(), f"no real H 28 setting has a figure in {key}"
        assert np.isfinite(result.stat[placebo]).any(), f"no placebo setting has a figure in {key}"
    # In the sealed shape every figure is read on the judged days from day 300.
    assert sealed_run.flow.sp.judge_from == 300
    finite = [j for j in range(46) if np.isfinite(sealed_run.combo.stat[j])]
    assert finite
    for j in finite:
        assert sealed_run.series[j].start >= 300 and len(sealed_run.series[j].tested_net) >= book.MIN_STAT_DAYS


def test_every_series_starts_at_the_larger_of_its_first_invested_day_and_judge_from(
    sealed_run: SimpleNamespace,
) -> None:
    run = sealed_run
    judge_from = run.flow.sp.judge_from
    assert judge_from == 300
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
    result = cal.compute_combo(SEED_PATCHED, 0, 0, 0, 8)
    assert len(seen_scores) == 1 and len(seen_flows) == 1 and len(captured) == 23
    scores, flow = seen_scores[0], seen_flows[0]
    by_group = dict(zip(cal.GROUPS, captured, strict=True))
    assert all(cell.direction == "mom" and cell.signal == "res" for _, cell in captured)
    for key, members in cal.GROUPS.items():
        setting = cal.SETTINGS[members[0]]
        score, cell = by_group[key]
        want = (
            flow.placebo[setting.L]
            if setting.is_placebo
            else as1_features.signal_matrix(scores, setting.signal, setting.L)
        )
        assert score is want, setting.setting_id
        assert cell == setting.mom_cell
    # Three settings with one book cell have three different figures.
    triple = [_find(signal, L=1, H=1)[0] for signal in ("avol", "ats", "placebo")]
    stats = result.stat[triple]
    assert np.isfinite(stats).all() and len(set(stats.tolist())) == 3


def test_the_ranks_read_the_new_panel(tiny_run: SimpleNamespace) -> None:
    flow = tiny_run.flow
    assert _same(tiny_run.ctx.rank, book.decision_ranks(flow.panel))
    assert not _same(tiny_run.ctx.rank, book.decision_ranks(flow.sp.panel))


# 17. The nulls are the ones of C1m


def test_the_null_streams_and_the_p_values_follow_the_stated_generators(
    tiny_run: SimpleNamespace, sealed_run: SimpleNamespace
) -> None:
    def independent_nulls(series_list: list[book.Series], key: list[int], days: np.ndarray, draws: int) -> Any:
        rng = np.random.default_rng([*key, 2, 0, 0])
        all_blocks = book.sign_blocks(days)
        first_block = int(all_blocks[0])
        n_blocks = int(all_blocks[-1]) - first_block + 1
        signs = np.where(rng.random((draws, n_blocks)) < 0.5, -1.0, 1.0)
        lengths = sorted({len(s.tested_net) for s in series_list if len(s.tested_net) >= book.MIN_STAT_DAYS})
        indices = {length: book.bootstrap_indices_fast(length, draws, rng, mean_block=5.0) for length in lengths}
        p_boot, p_sign, stat = (np.full(len(series_list), np.nan) for _ in range(3))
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

    for run, result in ((tiny_run, tiny_run.first), (sealed_run, sealed_run.combo)):
        p_boot, p_sign, stat, lengths = independent_nulls(run.series, run.key, run.ctx.panel.days, DRAWS)
        assert _same(p_boot, result.p_boot) and _same(p_sign, result.p_sign) and _same(stat, result.stat)
        assert np.isfinite(stat).sum() >= 30 and len(lengths) >= (2 if run is tiny_run else 1)


def test_the_copied_null_helpers_equal_the_ones_of_c1m_on_the_same_input(tiny_run: SimpleNamespace) -> None:
    days = tiny_run.ctx.panel.days
    mine = cal.block_signs(np.random.default_rng(SEED_NULLS), days, 17)
    theirs = calibrate_c1m.block_signs(np.random.default_rng(SEED_NULLS), days, 17)
    assert _same(mine[0], theirs[0]) and _same(mine[1], theirs[1]) and mine[2] == theirs[2]
    got = cal.run_nulls(days, tiny_run.series, 25, np.random.default_rng(SEED_NULLS))
    want = calibrate_c1m.run_nulls(
        days, tiny_run.series, range(len(tiny_run.series)), 25, np.random.default_rng(SEED_NULLS)
    )
    for a, b in zip(got, want, strict=True):
        assert _same(a, b)
    assert np.isfinite(got[2]).sum() >= 30


# 18. A rev setting is the mirror of its mom setting


def test_a_rev_setting_has_minus_the_figure_of_its_mom_setting(tiny_run: SimpleNamespace) -> None:
    stat = tiny_run.first.stat
    pairs = 0
    for j, s in enumerate(cal.SETTINGS):
        if s.direction != "mom":
            continue
        k, _ = _find(s.signal, "rev", s.L, s.H, s.U, s.delay)
        assert np.isfinite(stat[j]) == np.isfinite(stat[k])
        mom, rev = tiny_run.series[j], tiny_run.series[k]
        assert mom.start == rev.start and np.array_equal(rev.tested_net, -mom.tested_net), s.setting_id
        if np.isfinite(stat[j]):
            assert stat[k] == -stat[j], s.setting_id
            pairs += 1
    assert pairs >= 15


# 19. The view


def test_the_view_score_on_a_hand_made_return_matrix() -> None:
    nan = np.nan
    returns = np.array([[0.1, -0.1], [0.1, 0.1], [nan, nan]])
    sd = math.sqrt(0.0075)
    np.testing.assert_allclose(sd, 0.0866025, rtol=0, atol=5e-8)
    zeros = np.zeros((3, 2))
    big = cal.view_score(returns, zeros, 0.10)
    np.testing.assert_allclose(big[0], [0.115470, 0.115470], rtol=0, atol=5e-7)
    assert np.isnan(big[1:]).all()
    noisy = cal.view_score(returns, np.ones((3, 2)), 0.10)
    np.testing.assert_allclose(noisy[0], [1.110457, 1.110457], rtol=0, atol=5e-7)
    assert np.isnan(noisy[1:]).all()
    small = cal.view_score(returns, zeros, 0.02)
    np.testing.assert_allclose(small[0], [0.023094, 0.023094], rtol=0, atol=5e-7)
    np.testing.assert_allclose(big[0], 0.10 * 0.1 / sd, rtol=1e-12)


def test_the_view_score_is_the_one_of_xs2_and_has_the_stated_correlation() -> None:
    rng = np.random.default_rng(SEED_VIEW_TIE)
    returns = rng.normal(0.0, 0.03, (50, 8))
    returns[rng.random(returns.shape) < 0.2] = np.nan
    returns[0, 0] = np.nan
    noise = rng.standard_normal(returns.shape)
    for c in cal.VIEW_SIZES:
        assert np.array_equal(
            cal.view_score(returns, noise, c), calibrate_xs2.view_score(returns, noise, c), equal_nan=True
        )
        score = cal.view_score(returns, noise, c)
        assert not np.isfinite(score[-1]).any()
        assert np.array_equal(np.isfinite(score[:-1]), np.isfinite(returns[1:]))
    big = rng.standard_t(4, (1_500, 200)) * 0.03
    big[rng.random(big.shape) < 0.05] = np.nan
    for c in cal.VIEW_SIZES:
        score = cal.view_score(big, rng.standard_normal(big.shape), c)
        ok = np.isfinite(score[:-1]) & np.isfinite(big[1:])
        assert abs(np.corrcoef(score[:-1][ok], big[1:][ok])[0, 1] - c) < 0.01, c


def test_the_view_follows_its_single_generator_from_its_seed_argument(tiny: None) -> None:
    lengths: dict[int, list[int]] = {}
    for shape_index in (0, 1):
        vp = cal.view_panel(SEED_VIEW, shape_index, 0)
        result = cal.compute_view(SEED_VIEW, shape_index, 0, DRAWS)
        rng = np.random.default_rng([SEED_VIEW, 9, shape_index, 0])
        sp = synth.make_panel(rng, "independent", synth.SHAPES[shape_index])
        assert _same(vp.sp.panel.volume, sp.panel.volume) and vp.sp.kind == "independent"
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
        found = sorted({len(s.tested_net) for s in series if len(s.tested_net) >= book.MIN_STAT_DAYS})
        matrices = {length: book.bootstrap_indices_fast(length, DRAWS, rng, mean_block=5.0) for length in found}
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
        lengths[shape_index] = [len(s.tested_net) for s in series]
    assert lengths[1][0] < lengths[0][0]


def test_the_view_panel_reads_no_activity_layer_and_its_books_run_on_its_cell(
    tiny: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the view must not read the activity layer")

    cells: list[Any] = []
    real_twin = book.twin_books

    def spy(*args: Any, cell: Any) -> Any:
        cells.append(cell)
        return real_twin(*args, cell=cell)

    monkeypatch.setattr(cal, "synthetic_flow", boom)
    monkeypatch.setattr(cal, "flow_scores", boom)
    monkeypatch.setattr(as1_features, "scores_from_activity", boom)
    vp = cal.view_panel(SEED_VIEW, 1, 0)
    assert len(vp.scores) == 2 and vp.sp.kind == "independent"
    ret, _ = book.daily_returns(vp.sp.panel)
    for score in vp.scores:
        assert not np.isfinite(score[-1]).any()
        assert np.array_equal(np.isfinite(score[:-1]), np.isfinite(ret[1:]))
    assert not _same(vp.scores[0], vp.scores[1])
    monkeypatch.setattr(book, "twin_books", spy)
    result = cal.compute_view(SEED_VIEW, 0, 0, DRAWS)
    assert cells == [book.Cell("placebo", 1, 0, "mom", 1, 50, "q5", 0)] * 2
    assert result.p_boot.shape == result.p_sign.shape == result.stat.shape == (2,)
    assert np.isfinite(result.stat).all() and ((result.p_boot > 0) & (result.p_boot <= 1)).all()
    again = cal.compute_view(SEED_VIEW, 0, 0, DRAWS)
    assert _same(result.stat, again.stat) and _same(result.p_boot, again.p_boot) and _same(result.p_sign, again.p_sign)
    with pytest.raises(ValueError, match="draws"):
        _REAL_VIEW(SEED_VIEW, 0, 0, 0)


# The guards of this file and the refusals of the module


def test_the_guard_of_this_file_stops_a_reserved_panel() -> None:
    for seed in decl.OWN_SEEDS:
        with pytest.raises(RegisteredRunBlocked):
            cal.synthetic_flow(seed, 0, 0, 0)
        with pytest.raises(RegisteredRunBlocked):
            cal.compute_combo(seed, 0, 0, 0, 10)
        with pytest.raises(RegisteredRunBlocked):
            cal.view_panel(seed, 0, 0)
        with pytest.raises(RegisteredRunBlocked):
            cal.compute_view(seed, 0, 0, 10)
    with pytest.raises(RegisteredRunBlocked):
        cal.synthetic_flow(SEED_RUN, 0, 0, 0, registered=True)
    with pytest.raises(RegisteredRunBlocked):
        cal.compute_combo(SEED_RUN, 0, 0, 0, 10, registered=True)
    with pytest.raises(RegisteredRunBlocked):
        cal.view_panel(SEED_RUN, 0, 0, registered=True)
    with pytest.raises(RegisteredRunBlocked):
        cal.compute_view(SEED_RUN, 0, 0, 10, registered=True)


def test_the_generator_guard_refuses_a_reserved_seed() -> None:
    assert len(RESERVED_FIRST) > 50
    for seed in RESERVED_FIRST:
        with pytest.raises(RegisteredRunBlocked):
            np.random.default_rng([seed, 0, 0, 0])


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


def test_a_shape_index_outside_the_registered_shapes_is_refused_before_any_draw(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a draw was made before the refusal")

    monkeypatch.setattr(synth, "make_panel", boom)
    for bad in (2, -1, 7):
        with pytest.raises(ValueError, match="shape_index"):
            cal.view_panel(SEED_RUN, bad, 0)
        with pytest.raises(ValueError, match="shape_index"):
            cal.compute_view(SEED_RUN, bad, 0, 10)
        with pytest.raises(ValueError, match="shape_index"):
            cal.compute_combo(SEED_RUN, 0, bad, 0, 10)
        with pytest.raises(ValueError, match="shape_index"):
            cal.synthetic_flow(SEED_RUN, 0, bad, 0)
    with pytest.raises(ValueError, match="kind_index"):
        cal.compute_combo(SEED_RUN, 2, 0, 0, 10)
    with pytest.raises(ValueError, match="draws"):
        cal.compute_combo(SEED_RUN, 0, 0, 0, 0)
    with pytest.raises(ValueError, match="draws"):
        cal.compute_view(SEED_RUN, 0, 0, 0)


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
        _REAL_COMBO(SEED_RUN, 0, 0, 0, 10, registered=True)
    with pytest.raises(Stop):
        _REAL_VIEW(SEED_RUN, 0, 0, 10, registered=True)
    assert seen == [True, True]


# 20. Counts and lines

LEVEL = _find("avol", L=1, H=1)[0]
GROSS = _find("vret", "rev", L=30, H=28)[0]
GROSS_B = _find("avol", "mom", L=1, H=1, delay=1)[0]
PLACEBO_J = _find("placebo", "mom", L=1, H=1, U=30)[0]
SHAPE_OF = {2: "explore", 3: "sealed"}


def _arrays(panels: int = 3_000, width: int = 46) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    shape = (4, panels, width)
    return np.full(shape, 0.5), np.full(shape, 0.5), np.zeros(shape, dtype=np.float64)


def _failed(pb: np.ndarray, ps: np.ndarray, st: np.ndarray) -> list[dict[str, Any]]:
    return cal.checks_above_lines(cal.summarize(pb, ps, st))


def test_the_hand_count_of_a_known_number_of_rejecting_panels_is_returned() -> None:
    pb, ps, st = _arrays(6)
    pb[0, :3, 0] = 0.005
    summary = cal.summarize(pb, ps, st)
    assert summary["counts"]["bootstrap"][0.01][0, 0] == 3 and summary["counts"]["bootstrap"][0.05][0, 0] == 3
    assert summary["counts"]["sign"][0.01][0, 0] == 0 and summary["bothAt001"][0, 0] == 0
    assert summary["counts"]["bootstrap"][0.01][1, 0] == 0 and summary["panels"] == 6 and summary["combos"] == 4
    assert summary["noFigure"].shape == (4, 46) and not summary["noFigure"].any()
    for width in (45, 100):
        with pytest.raises(ValueError, match="shape"):
            cal.summarize(*_arrays(6, width))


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
    found = c.checks_above_lines(c.summarize(pb, ps, st), scaled=True)
    assert [(f["check"], f["count"], f["line"]) for f in found] == [("grossJoint", 16, 15)]
    assert found[0]["reasons"] == ["joint above the scaled gross line"]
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
        c.summarize(*_arrays(width=45))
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
    assert failed[0]["setting"] == "as1cal-avol-L1-mom-H1-U100-q5-d0"


def test_summarize_is_calibrate_x1_summarize_on_a_100_wide_array() -> None:
    rng = np.random.default_rng(SEED_SUMMARY)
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


def test_the_sd_of_a_setting_with_two_figures_is_finite() -> None:
    pb, ps, st = _arrays(10)
    st[0, :, 0] = np.nan
    st[0, 0, 0], st[0, 1, 0] = 0.1, 0.3
    st[0, :, 1] = np.nan
    st[0, 0, 1] = 0.2
    summary = cal.summarize(pb, ps, st)
    assert summary["statSd"][0, 0] == pytest.approx(math.sqrt(0.02)) and np.isnan(summary["statSd"][0, 1])


def test_the_copied_entry_equals_the_one_of_x1() -> None:
    setting = cal.SETTINGS[LEVEL]
    stub = SimpleNamespace(setting_id=setting.setting_id)
    tail = (3, "joint", "both nulls", 0.01, 52, 51, "count above the line")
    assert cal._entry("independent", "sealed", setting, *tail) == calibrate_x1._entry(
        "independent", "sealed", stub, *tail
    )
