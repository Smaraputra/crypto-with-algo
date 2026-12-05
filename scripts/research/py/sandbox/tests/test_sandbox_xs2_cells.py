"""Tests for sandbox.xs2_cells: the book part of the XS2 cell engine (build brief 32d, draft 3).

Synthetic and hand-made data only: panels and score matrices drawn here, no file under `data/`, no pull, no network,
nothing dated 2025-01-01 or later except the frames that test the refusal of it. The seeds are small literals of this
file, none of them in `xs2_declaration.SEEDS_IN_USE`. Each test carries the number of the brief's table (1 to 34) in its
name and its docstring. The helpers `make_market`, `funding_frames`, `same_value` and `assert_same_result` are the
C1m test file's (`ct`), whose own seeds are not used here.
"""

from __future__ import annotations

import ast
import dataclasses
import functools
import pickle  # a round trip of this test's own object, never untrusted data
from pathlib import Path
from types import MappingProxyType

import numpy as np
import pytest
import test_sandbox_c1m_cells as ct

from sandbox import EXPLORE_END_MS, book, c1m_cells, c1m_features, synth, x1_cells, xs2_cells, xs2_features
from sandbox import c1m_declaration as c1m_decl
from sandbox import xs2_declaration as decl
from sandbox.x1_cells import CellResult, ControlResult
from sandbox.xs2_cells import (
    CONTROL_IDS,
    N_MATRICES,
    XS2Prepared,
    plan_tasks,
    prepare_xs2,
    score_all,
    score_book_cell,
    score_control,
)
from sandbox.xs2_cells import _cell_books as xs2_cell_books
from sandbox.xs2_cells import _cost_series_at as xs2_cost_series_at
from sandbox.xs2_cells import _none_if_nan as xs2_none_if_nan
from sandbox.xs2_cells import _share as xs2_share
from sandbox.xs2_cells import _year_figures as xs2_year_figures
from sandbox.xs2_features import FlowScores

MODULE_SEED = 11
SIGN_SEED = 12
DRAWS = 40
SIGN_DRAWS = 40
MEAN_BLOCK = decl.NULL_MEAN_BLOCK
SOURCE = Path(xs2_cells.__file__)

assert MODULE_SEED not in decl.SEEDS_IN_USE and SIGN_SEED not in decl.SEEDS_IN_USE


# Synthetic markets and scores


def random_matrices(panel: book.Panel, seed: int = 9) -> dict[tuple[str, int], np.ndarray]:
    """One float64 (T, N) matrix per `(signal, L)` of the XS2 grid: noise, NaN on the first L rows and where the coin
    has no bar."""
    rng = np.random.default_rng(seed)
    bar = book.has_bar(panel)
    out: dict[tuple[str, int], np.ndarray] = {}
    for signal in decl.SIGNALS:
        for length in decl.LOOKBACKS:
            matrix = rng.standard_normal(panel.open.shape)
            matrix[:length] = np.nan
            out[(signal, length)] = np.where(bar, matrix, np.nan)
    return out


def to_scores(matrices: dict[tuple[str, int], np.ndarray]) -> FlowScores:
    return FlowScores(MappingProxyType(matrices))


def prep_from(panel: book.Panel, matrices: dict[tuple[str, int], np.ndarray]) -> XS2Prepared:
    return prepare_xs2(panel, ct.funding_frames(panel), to_scores(matrices), scores_panel=panel)


def make_prep(n_days: int = 150, n_coins: int = 40, *, seed: int = 1, gap_prob: float = 0.0) -> XS2Prepared:
    panel = ct.make_market(n_days, n_coins, seed=seed, gap_prob=gap_prob)
    return prep_from(panel, random_matrices(panel, seed + 100))


def cell(
    signal: str = "tbi",
    L: int = 7,
    direction: str = "mom",
    H: int = 7,
    U: int = 30,
    weights: str = "q5",
    delay: int = 0,
) -> decl.XS2Cell:
    return decl.XS2Cell(signal, L, direction, H, U, weights, delay)


def signs_for(prep: XS2Prepared) -> tuple[np.ndarray, np.ndarray]:
    return x1_cells.sign_matrix(prep.panel.days, SIGN_SEED, SIGN_DRAWS)


def score(prep: XS2Prepared, line: decl.XS2Cell, *, start: int | None = None, draws: int = DRAWS) -> CellResult:
    signs, blocks = signs_for(prep)
    return score_book_cell(
        prep, line, module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks, draws=draws, start=start
    )


def run_all(
    prep: XS2Prepared, lines: list[decl.XS2Cell], controls: tuple[str, ...], workers: int
) -> list[CellResult | ControlResult]:
    return score_all(
        prep,
        lines,
        controls,
        module_seed=MODULE_SEED,
        sign_seed=SIGN_SEED,
        workers=workers,
        draws=DRAWS,
        sign_draws=SIGN_DRAWS,
    )


@functools.cache
def tie_world() -> tuple[book.Panel, dict, x1_cells.Prepared]:
    """The 260-day, 40-coin panel of the ties to X1 and C1m, its funding frames and X1's prepared object."""
    panel = ct.make_market(260, 40, seed=3, gap_prob=0.01)
    funding = ct.funding_frames(panel)
    return panel, funding, x1_cells.prepare_panel(panel, funding)


def x1_cell_of(line: decl.XS2Cell) -> book.Cell:
    """The X1 cell that has the carrier of `line`: a `ret` cell at S = 0."""
    return book.Cell("ret", line.L, 0, line.direction, line.H, line.U, line.weights, line.delay)


def patch_rng(monkeypatch: pytest.MonkeyPatch, mapping: dict[str, str]) -> None:
    """`book.cell_rng` answers the generator of the mapped id for the key it is asked for (the others unchanged)."""
    original = book.cell_rng
    monkeypatch.setattr(book, "cell_rng", lambda seed, key: original(seed, mapping.get(key, key)))


def forbid_sign_matrix(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("sign_matrix called")

    monkeypatch.setattr(x1_cells, "sign_matrix", boom)


# Test 1


def test_01_prepared_holds_x1_prepared_and_the_scores() -> None:
    """Test 1: `base` equals `x1_cells.prepare_panel(panel, funding)` array by array, `scores` is the object given."""
    panel = ct.make_market(120, 20)
    funding = ct.funding_frames(panel)
    scores = to_scores(random_matrices(panel))
    prep = prepare_xs2(panel, funding, scores, scores_panel=panel)
    direct = x1_cells.prepare_panel(panel, funding)
    assert prep.scores is scores
    assert prep.panel is panel
    for f in dataclasses.fields(x1_cells.Prepared):
        if f.name not in ("panel", "scores"):
            assert np.array_equal(getattr(prep.base, f.name), getattr(direct, f.name), equal_nan=True), f.name
    assert prep.base.scores == {}
    rank = book.decision_ranks(panel)
    assert np.array_equal(prep.base.cost50, book.cost_of_side(panel, rank, fee=decl.FEE, tail_bps=decl.TAIL_BPS))
    assert np.array_equal(prep.base.cost10, book.cost_of_side(panel, rank, fee=decl.FEE, tail_bps=10.0))
    assert np.array_equal(prep.base.cost25, book.cost_of_side(panel, rank, fee=decl.FEE, tail_bps=25.0))


# Test 2


def test_02_the_constants_x1_reads_equal_the_declarations() -> None:
    """Test 2 (first half): the six constants of `x1_cells` equal the declaration's."""
    assert x1_cells.FEE == decl.FEE
    assert x1_cells.TAIL_BPS == decl.TAIL_BPS
    assert tuple(x1_cells.VIEW_TAIL_BPS) == tuple(decl.VIEW_TAIL_BPS)
    assert x1_cells.NULL_MEAN_BLOCK == decl.NULL_MEAN_BLOCK
    assert x1_cells.NULL_RESAMPLES == decl.NULL_RESAMPLES
    assert x1_cells.SIGN_DRAWS == decl.SIGN_DRAWS
    xs2_cells.check_shared_constants()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("FEE", 0.001),
        ("TAIL_BPS", 40.0),
        ("VIEW_TAIL_BPS", (5.0, 25.0)),
        ("NULL_MEAN_BLOCK", 7.0),
        ("NULL_RESAMPLES", 1000),
        ("SIGN_DRAWS", 1000),
    ],
)
def test_02_prepare_refuses_a_constant_of_x1_that_differs(
    monkeypatch: pytest.MonkeyPatch, name: str, value: object
) -> None:
    """Test 2 (second half): a monkeypatched difference of each constant makes `prepare_xs2` raise and the message
    names the constant."""
    panel = ct.make_market(120, 20)
    scores = to_scores(random_matrices(panel))
    monkeypatch.setattr(x1_cells, name, value)
    with pytest.raises(ValueError, match=name):
        prepare_xs2(panel, ct.funding_frames(panel), scores, scores_panel=panel)


# Test 3


def test_03_prepare_refuses_a_panel_that_reaches_the_sealed_span() -> None:
    """Test 3: a panel whose last day is 2025-01-01 is refused and one whose last day is 2024-12-31 is accepted."""
    panel = ct.make_market(120, 20)
    last_ok = EXPLORE_END_MS - book.DAY_MS
    shifted_ok = dataclasses.replace(panel, days=last_ok + (np.arange(120, dtype=np.int64) - 119) * book.DAY_MS)
    scores = to_scores(random_matrices(shifted_ok))
    accepted = prepare_xs2(shifted_ok, ct.funding_frames(shifted_ok), scores, scores_panel=shifted_ok)
    assert accepted.panel.days[-1] == last_ok
    sealed = dataclasses.replace(shifted_ok, days=shifted_ok.days + book.DAY_MS)
    assert int(sealed.days[-1]) == EXPLORE_END_MS
    with pytest.raises(ValueError, match="sealed"):
        prepare_xs2(sealed, ct.funding_frames(sealed), scores, scores_panel=sealed)


# Test 4


def test_04_prepare_refuses_a_matrix_of_the_wrong_shape_or_dtype() -> None:
    """Test 4: a float32 matrix and a matrix with one row too few are refused, the message naming the matrix."""
    panel = ct.make_market(120, 20)
    funding = ct.funding_frames(panel)
    matrices = random_matrices(panel)
    matrices[("tbi", 7)] = matrices[("tbi", 7)][:-1]
    with pytest.raises(ValueError, match="tbi"):
        prepare_xs2(panel, funding, to_scores(matrices), scores_panel=panel)
    matrices = random_matrices(panel)
    matrices[("clv", 3)] = matrices[("clv", 3)].astype(np.float32)
    with pytest.raises(ValueError, match="clv"):
        prepare_xs2(panel, funding, to_scores(matrices), scores_panel=panel)


# Test 5


def test_05_prepare_refuses_scores_built_on_another_panel() -> None:
    """Test 5: scores built on a panel with other symbols (a shuffle cannot be built, see below), or with days shifted
    by one, are refused with a message naming the difference. The same panel passes."""
    panel = ct.make_market(120, 20)
    funding = ct.funding_frames(panel)
    scores = to_scores(random_matrices(panel))
    assert prepare_xs2(panel, funding, scores, scores_panel=panel).scores is scores
    # A `book.Panel` refuses symbols that are not ascending, so a shuffle cannot be built: the first column is renamed
    # to a name that keeps the order (the symbols of the scores' panel differ at column 0).
    shuffled = dataclasses.replace(panel, symbols=("ATCUSDT", *panel.symbols[1:]))
    with pytest.raises(ValueError, match=r"symbols differ.*column 0"):
        prepare_xs2(panel, funding, scores, scores_panel=shuffled)
    renamed = dataclasses.replace(panel, symbols=(*panel.symbols[:-1], panel.symbols[-1] + "X"))
    with pytest.raises(ValueError, match=r"symbols differ.*column 19"):
        prepare_xs2(panel, funding, scores, scores_panel=renamed)
    fewer = ct.make_market(120, 19)
    with pytest.raises(ValueError, match=r"symbols differ.*19 symbols against 20"):
        prepare_xs2(panel, funding, scores, scores_panel=fewer)
    shifted = dataclasses.replace(panel, days=panel.days + book.DAY_MS)
    with pytest.raises(ValueError, match=r"days differ.*row 0"):
        prepare_xs2(panel, funding, scores, scores_panel=shifted)
    shorter = ct.make_market(119, 20)
    with pytest.raises(ValueError, match=r"days differ.*119 days against 120"):
        prepare_xs2(panel, funding, scores, scores_panel=shorter)


# Test 6


def assert_round_trip(prep: XS2Prepared) -> None:
    again = pickle.loads(pickle.dumps(prep))
    assert isinstance(again, XS2Prepared)
    assert np.array_equal(again.panel.days, prep.panel.days)
    assert again.panel.symbols == prep.panel.symbols
    assert set(again.scores.matrices) == set(prep.scores.matrices)
    for key, matrix in prep.scores.matrices.items():
        assert np.array_equal(again.scores.matrices[key], matrix, equal_nan=True), key
    assert isinstance(again.scores.matrices, MappingProxyType)


def test_06_prepared_is_picklable() -> None:
    """Test 6: a `prep` whose scores come from `scores_from_flow` (taker buy of half the volume) and one whose scores
    are a `FlowScores(MappingProxyType(...))` built here both survive pickle, and the copy holds a mappingproxy."""
    panel = ct.make_market(120, 20)
    taker_buy = 0.5 * panel.volume
    from_flow = xs2_features.scores_from_flow(panel, taker_buy)
    assert isinstance(from_flow.matrices, MappingProxyType)
    assert_round_trip(prep_from(panel, dict(from_flow.matrices)))
    assert_round_trip(prepare_xs2(panel, ct.funding_frames(panel), from_flow, scores_panel=panel))
    assert_round_trip(make_prep(120, 20))


# Test 7


def test_07_a_run_holds_ten_matrices_and_its_bytes_follow_the_shape() -> None:
    """Test 7: `N_MATRICES` is 10, `scores_from_flow` at its defaults gives ten matrices, and the 57,002,400 bytes of
    the docstring are the measured size of ten arrays of 1,827 by 390 float64."""
    panel = ct.make_market(60, 12)
    scores = xs2_features.scores_from_flow(panel, 0.5 * panel.volume)
    assert N_MATRICES == 10 == len(scores.matrices) == len(decl.SIGNALS) * len(decl.LOOKBACKS)
    prep = prepare_xs2(panel, ct.funding_frames(panel), scores, scores_panel=panel)
    shipped = prep.__reduce__()[1][1]
    assert len(shipped) == N_MATRICES
    assert sum(m.nbytes for m in shipped.values()) == N_MATRICES * 60 * 12 * 8
    one = np.zeros((1827, 390), dtype=np.float64)
    assert 10 * 1827 * 390 * 8 == 57_002_400 == N_MATRICES * one.nbytes
    assert "57,002,400" in (xs2_cells.__doc__ or "")


# Test 8 and 9


TIE_CASES = [
    # (signal, L, direction, H, U, delay)
    ("tbi", 1, "mom", 1, 30, 0),
    ("clv", 1, "rev", 7, 100, 0),
    ("tbi", 3, "mom", 7, 30, 1),
    ("clv", 3, "rev", 1, 30, 1),
    ("tbi", 7, "rev", 7, 100, 1),
    ("clv", 7, "mom", 1, 30, 0),
    ("tbi", 14, "mom", 7, 100, 0),
    ("clv", 14, "rev", 1, 30, 1),
    ("tbi", 30, "rev", 7, 30, 0),
    ("clv", 30, "mom", 7, 100, 1),
    ("tbi", 30, "mom", 1, 30, 1),
    ("clv", 14, "mom", 7, 30, 0),
]


@pytest.mark.parametrize(("signal", "L", "direction", "H", "U", "delay"), TIE_CASES)
def test_08_a_book_cell_equals_the_x1_cell_with_the_same_score(
    monkeypatch: pytest.MonkeyPatch, signal: str, L: int, direction: str, H: int, U: int, delay: int
) -> None:
    """Test 8 (the main guard): with the matrix of `(signal, L)` set to X1's `ret` score, `score_book_cell` equals
    `x1_cells.score_cell` on the `ret` cell at S = 0 in every field but `cell_id` and `cell`, `p` and `null_draws`
    included.

    # CHOICE: the generator is matched, not worked around. The two ids differ by design, so the X1 call runs with
    # `book.cell_rng` patched to answer the generator of the XS2 line id for the X1 id of this cell (the route of the
    # C1m test).
    """
    panel, funding, x1_prep = tie_world()
    matrices = random_matrices(panel)
    matrices[(signal, L)] = x1_prep.score("ret", L, 0)
    prep = prep_from(panel, matrices)
    line = cell(signal, L, direction, H, U, "q5", delay)
    x1_cell = x1_cell_of(line)
    signs, blocks = signs_for(prep)
    mine = score_book_cell(
        prep, line, module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks, draws=DRAWS, start=None
    )
    patch_rng(monkeypatch, {book.cell_id(x1_cell): decl.line_id(line)})
    theirs = x1_cells.score_cell(
        x1_prep, x1_cell, module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks, draws=DRAWS
    )
    assert mine.status == theirs.status == x1_cells.STATUS_OK
    assert mine.cell_id == decl.line_id(line) and theirs.cell_id == book.cell_id(x1_cell)
    assert mine.cell == decl.carrier(line) and mine.cell.signal == "placebo"
    ct.assert_same_result(mine, theirs, skip=("cell_id", "cell"))
    assert (mine.sign_t is None) == (delay == 1)


def test_08_the_grid_of_cases_covers_what_the_brief_asks() -> None:
    """Test 8 (coverage of the cases): at least ten cases, both signals, every L, both directions, H of 1 and 7, U of
    30 and 100, both delays, and no case with H = 1 and U = 100."""
    assert len(TIE_CASES) >= 10
    assert {c[0] for c in TIE_CASES} == set(decl.SIGNALS)
    assert {c[1] for c in TIE_CASES} == set(decl.LOOKBACKS)
    assert {c[2] for c in TIE_CASES} == {"mom", "rev"}
    assert {c[3] for c in TIE_CASES} == {1, 7}
    assert {c[4] for c in TIE_CASES} == {30, 100}
    assert {c[5] for c in TIE_CASES} == {0, 1}
    assert not any(c[3] == 1 and c[4] == 100 for c in TIE_CASES)


def test_08_the_tail_views_equal_x1_on_a_panel_with_coins_beyond_rank_50(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test 8 (the two tail views): on 70 coins, where coins beyond rank 50 pay the tail, `net_tail25` and `net_tail10`
    differ from each other and equal X1's, so a swapped or missing tail is caught (the 40-coin panel has no coin
    beyond rank 50 and cannot show it)."""
    panel = ct.make_market(150, 70, seed=21)
    funding = ct.funding_frames(panel)
    x1_prep = x1_cells.prepare_panel(panel, funding)
    matrices = random_matrices(panel)
    matrices[("clv", 3)] = x1_prep.score("ret", 3, 0)
    prep = prep_from(panel, matrices)
    line = cell("clv", 3, "mom", 7, 100, "q5", 0)
    x1_cell = x1_cell_of(line)
    signs, blocks = signs_for(prep)
    mine = score_book_cell(
        prep, line, module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks, draws=DRAWS, start=None
    )
    patch_rng(monkeypatch, {book.cell_id(x1_cell): decl.line_id(line)})
    theirs = x1_cells.score_cell(
        x1_prep, x1_cell, module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks, draws=DRAWS
    )
    assert mine.status == theirs.status == x1_cells.STATUS_OK
    assert mine.net_tail25 != mine.net_tail10
    assert mine.share_beyond_50 is not None and mine.share_beyond_50 != 0.0
    ct.assert_same_result(mine, theirs, skip=("cell_id", "cell"))


def test_09_the_unpatched_x1_call_differs_in_its_null_only_and_p_is_the_xs2_key() -> None:
    """Test 9: without the patch every field but `cell_id`, `cell`, `p` and `null_draws` equals X1's, `null_draws`
    differ, and `p` equals `book.bootstrap_p` recomputed from the tested series with the generator of the XS2 id."""
    panel, _, x1_prep = tie_world()
    matrices = random_matrices(panel)
    matrices[("tbi", 7)] = x1_prep.score("ret", 7, 0)
    prep = prep_from(panel, matrices)
    line = cell("tbi", 7, "mom", 7, 30, "q5", 0)
    signs, blocks = signs_for(prep)
    mine = score(prep, line)
    theirs = x1_cells.score_cell(
        x1_prep,
        x1_cell_of(line),
        module_seed=MODULE_SEED,
        sign_signs=signs,
        sign_blocks=blocks,
        draws=DRAWS,
    )
    assert mine.status == theirs.status == x1_cells.STATUS_OK
    ct.assert_same_result(mine, theirs, skip=("cell_id", "cell", "null_draws", "p"))
    assert not np.array_equal(mine.null_draws, theirs.null_draws)
    indices = book.bootstrap_indices(
        len(mine.tested_net), DRAWS, book.cell_rng(MODULE_SEED, decl.line_id(line)), mean_block=MEAN_BLOCK
    )
    p, observed = book.bootstrap_p(mine.tested_net, indices)
    assert mine.p == p
    assert mine.observed == observed == book.t_stat(mine.tested_net)
    assert np.array_equal(mine.null_draws, book.t_stat_rows((mine.tested_net - mine.tested_net.mean())[indices]))


# Test 10


C1M_CASES = [
    # (L, direction, H, U, delay): the lookbacks, holds and universes that both grids hold
    (1, "mom", 1, 30, 0),
    (1, "rev", 7, 100, 1),
    (7, "mom", 7, 30, 0),
    (7, "rev", 1, 30, 1),
    (7, "mom", 7, 100, 0),
    (30, "rev", 7, 30, 0),
    (30, "mom", 1, 30, 1),
    (30, "rev", 7, 100, 1),
]


@pytest.mark.parametrize(("L", "direction", "H", "U", "delay"), C1M_CASES)
def test_10_the_xs2_book_cell_equals_c1ms_copy_with_the_same_matrix(
    monkeypatch: pytest.MonkeyPatch, L: int, direction: str, H: int, U: int, delay: int
) -> None:
    """Test 10: with one matrix M as the XS2 `(tbi, L)` matrix and as the C1m `(doi, L)` matrix, `score_book_cell`
    equals `c1m_cells.score_book_cell` in every field but `cell_id`, with the generator matched in the C1m call."""
    panel, funding, x1_prep = tie_world()
    matrix = x1_prep.score("ret", L, 0)
    matrices = random_matrices(panel)
    matrices[("tbi", L)] = matrix
    prep = prep_from(panel, matrices)
    line = cell("tbi", L, direction, H, U, "q5", delay)
    c1m_line = c1m_decl.C1mCell("doi", L, direction, H, U, "q5", delay)
    assert c1m_decl.carrier(c1m_line) == decl.carrier(line)
    c1m_scores = c1m_features.Scores(
        MappingProxyType({("doi", L): matrix}), np.zeros(len(panel.symbols), dtype=np.int64)
    )
    c1m_prep = c1m_cells.prepare_c1m(panel, funding, c1m_scores, scores_panel=panel)
    signs, blocks = signs_for(prep)
    mine = score_book_cell(
        prep, line, module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks, draws=DRAWS, start=None
    )
    patch_rng(monkeypatch, {c1m_decl.line_id(c1m_line): decl.line_id(line)})
    theirs = c1m_cells.score_book_cell(
        c1m_prep, c1m_line, module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks, draws=DRAWS, start=None
    )
    assert mine.status == theirs.status == x1_cells.STATUS_OK
    assert mine.cell_id == decl.line_id(line) and theirs.cell_id == c1m_decl.line_id(c1m_line)
    ct.assert_same_result(mine, theirs, skip=("cell_id",))


# Test 11 and 12


def test_11_one_carrier_two_signals_with_different_scores() -> None:
    """Test 11: a `tbi` line and a `clv` line with equal other fields and different matrices share the carrier, have
    different ids and gross series, and each equals the same line scored alone in a fresh prepared object."""
    panel = ct.make_market(150, 40, seed=4)
    matrices = random_matrices(panel)
    prep = prep_from(panel, matrices)
    tbi, clv = cell("tbi"), cell("clv")
    a, b = score(prep, tbi), score(prep, clv)
    assert a.status == b.status == x1_cells.STATUS_OK
    assert a.cell == b.cell == decl.carrier(tbi) == decl.carrier(clv)
    assert a.cell_id != b.cell_id and a.cell_id == decl.line_id(tbi) and b.cell_id == decl.line_id(clv)
    assert not np.array_equal(a.gross, b.gross)
    for line, result in ((tbi, a), (clv, b)):
        fresh = prep_from(panel, {key: matrix.copy() for key, matrix in matrices.items()})
        ct.assert_same_result(score(fresh, line), result)


def test_12_one_carrier_two_signals_with_equal_scores() -> None:
    """Test 12: with equal matrices the two lines agree on every field but `cell_id`, `p` and `null_draws`, and the
    `null_draws` differ."""
    panel = ct.make_market(150, 40, seed=4)
    matrices = random_matrices(panel)
    matrices[("clv", 7)] = matrices[("tbi", 7)].copy()
    prep = prep_from(panel, matrices)
    a, b = score(prep, cell("tbi")), score(prep, cell("clv"))
    assert a.cell_id == "xs2-tbi-L7-mom-H7-U30-q5-d0" and b.cell_id == "xs2-clv-L7-mom-H7-U30-q5-d0"
    assert a.status == b.status == x1_cells.STATUS_OK
    ct.assert_same_result(a, b, skip=("cell_id", "null_draws", "p"))
    assert not np.array_equal(a.null_draws, b.null_draws)


# Test 13 and 14


def test_13_the_result_does_not_depend_on_the_other_lines_scored() -> None:
    """Test 13: a line scored alone equals the same line among other lines, in either order, and no score matrix of
    `prep` is changed by any run."""
    prep = make_prep(150, 40, seed=5)
    snapshot = {key: matrix.copy() for key, matrix in prep.scores.matrices.items()}
    line = cell("clv", 3, "rev", 7, 100)
    others = [cell("tbi"), cell("clv", 1, "mom", 1), cell("tbi", 14, "mom", 28, 100, "q5", 1), line]
    (alone,) = run_all(prep, [line], (), 1)
    crowd = run_all(prep, others, ("xs2-eqw-H7-U30",), 1)
    backwards = run_all(prep, others[::-1], ("xs2-baseline-flat", "xs2-eqw-H7-U30"), 1)
    ct.assert_same_result(alone, crowd[3])
    ct.assert_same_result(alone, backwards[0])
    ct.assert_same_result(alone, score(prep, line))
    for key, matrix in snapshot.items():
        assert np.array_equal(prep.scores.matrices[key], matrix, equal_nan=True), key


def test_14_a_delay_one_line_can_start_on_the_day_of_its_delay_zero_line() -> None:
    """Test 14: a delay-1 line scored with the `start` of its delay-0 line has that start and a series of the same
    length."""
    prep = make_prep(150, 40, seed=5)
    zero = score(prep, cell("tbi", 7, "mom", 7, 30, "q5", 0))
    own = score(prep, cell("tbi", 7, "mom", 7, 30, "q5", 1))
    forced = score(prep, cell("tbi", 7, "mom", 7, 30, "q5", 1), start=zero.start)
    assert zero.status == own.status == forced.status == x1_cells.STATUS_OK
    assert own.start >= zero.start
    assert forced.start == zero.start and forced.n_days == zero.n_days
    assert len(forced.gross) == len(zero.gross)
    assert zero.sign_t is not None and forced.sign_t is None


# Test 15


@pytest.mark.parametrize("signal", decl.SIGNALS)
@pytest.mark.parametrize("L", decl.LOOKBACKS)
def test_15_three_lags_at_every_window(signal: str, L: int) -> None:
    """Test 15: at every L of the grid, for both signals, H = 7 and delay 0, the line has a figure, three twin
    statistics and the lags `(L + 8, 2 L + 8, 3 L + 8)` both from `book.stale_lags` and from the declaration."""
    panel = ct.make_market(260, 40, seed=3, gap_prob=0.01)
    prep = prep_from(panel, random_matrices(panel))
    line = cell(signal, L, "mom", 7, 30, "q5", 0)
    expected = (L + 8, 2 * L + 8, 3 * L + 8)
    assert book.stale_lags(decl.carrier(line)) == expected
    assert decl.stale_lag_values(line) == expected
    result = score(prep, line)
    assert result.status == x1_cells.STATUS_OK
    assert len(result.twin_raw_t) == 3


# Test 16 and 17


def test_16_rev_is_the_mirror_of_mom_as_x1_defines_it() -> None:
    """Test 16: `rev` is the exact mirror of `mom` in gross, funding and legs, and shares the cost and the days."""
    prep = make_prep(150, 40, seed=7)
    mom = score(prep, cell("clv", 1, "mom", 7, 100))
    rev = score(prep, cell("clv", 1, "rev", 7, 100))
    assert mom.status == rev.status == x1_cells.STATUS_OK
    assert rev.start == mom.start and np.array_equal(rev.days, mom.days)
    assert np.array_equal(rev.gross, -mom.gross)
    assert np.array_equal(rev.funding, -mom.funding)
    assert np.array_equal(rev.cost, mom.cost)
    assert np.allclose(rev.net, -mom.gross - mom.cost + mom.funding, rtol=0, atol=1e-15)
    assert np.array_equal(rev.tested_gross, -mom.tested_gross)
    assert np.array_equal(rev.tested_funding, -mom.tested_funding)
    assert np.allclose(rev.tested_net, -mom.tested_gross + mom.tested_funding - mom.cost, rtol=0, atol=1e-15)
    assert np.array_equal(rev.held_per_day, mom.held_per_day)
    assert rev.gross_sum == -mom.gross_sum
    assert rev.long_gross == -mom.short_gross and rev.short_gross == -mom.long_gross
    assert rev.cell.direction == "rev" and mom.cell.direction == "mom"
    assert rev.cell_id != mom.cell_id


def test_17_a_hand_made_score_gives_the_hand_made_book() -> None:
    """Test 17: coin j has the constant daily log return `0.01 z_j` with z from -1 to 1 and the score is z on every
    row (NaN on the first 7). All 40 coins are candidates, so k = 8 and a tranche holds `+0.5 / 8` in each of the 8
    highest z and `-0.5 / 8` in each of the 8 lowest, with `R_j = exp(0.01 z_j) - 1`. Both legs earn, `rev` is the
    mirror and the tested gross (against a constant score) is zero.

    # CHOICE: the brief names the line `tbi` L 7 `mom` H 1 U 100, which is the excluded combination of the grid
    # (`XS2Cell` refuses U = 100 with H = 1), and its formula `(0.5 / 8) * (sum of R_j over the 8 highest z less the
    # 8 lowest)` holds at H = 1 only (a coin keeps its units between rebuilds, so at H > 1 the weights drift). The
    # line here has H 7 and U 100 (all 40 coins stay candidates), and the expected gross is the same hand formula
    # carried over seven tranches: on series day i the tranches of age 0 to min(i, 6) are live and the gross is
    # `(1 / 7) * (0.5 / 8) * sum over those ages a of the sum over the 16 coins of sign_j (1 + R_j) ** a * R_j`,
    # within 1e-12. The line at H = 1 and U = 30 is not used because which 30 coins are candidates then depends on
    # the volume ranks.
    """
    base = ct.make_market(150, 40, seed=8)
    n_days, n_coins = base.open.shape
    z = np.linspace(-1.0, 1.0, n_coins)
    close = np.exp(0.01 * z[None, :] * (np.arange(n_days)[:, None] + 1.0))
    opens = np.vstack([np.ones((1, n_coins)), close[:-1]])
    panel = dataclasses.replace(
        base, open=opens, high=np.maximum(opens, close), low=np.minimum(opens, close), close=close
    )
    matrices = random_matrices(panel)
    top = np.tile(z[None, :], (n_days, 1))
    top[:7] = np.nan
    matrices[("tbi", 7)] = top
    prep = prep_from(panel, matrices)
    mom = score(prep, cell("tbi", 7, "mom", 7, 100, "q5", 0))
    rev = score(prep, cell("tbi", 7, "rev", 7, 100, "q5", 0))
    assert mom.status == rev.status == x1_cells.STATUS_OK
    assert (mom.held_per_day > 0).all()
    r = np.exp(0.01 * z) - 1.0
    order = np.argsort(z)
    sign = np.zeros(n_coins)
    sign[order[-8:]] = 1.0
    sign[order[:8]] = -1.0
    per_age = np.array([(0.5 / 8) * np.sum(sign * (1.0 + r) ** a * r) for a in range(7)])
    expected = np.array([per_age[: min(i, 6) + 1].sum() / 7.0 for i in range(len(mom.gross))])
    assert np.allclose(mom.gross, expected, rtol=0, atol=1e-12)
    assert np.allclose(rev.gross, -expected, rtol=0, atol=1e-12)
    assert (mom.gross > 0.0).all() and (rev.gross < 0.0).all()
    assert mom.long_gross > 0.0 and mom.short_gross > 0.0
    assert rev.long_gross < 0.0 and rev.short_gross < 0.0
    assert np.array_equal(rev.gross, -mom.gross)
    assert rev.long_gross == -mom.short_gross and rev.short_gross == -mom.long_gross
    assert np.allclose(mom.tested_gross, 0.0, atol=1e-12) and np.allclose(rev.tested_gross, 0.0, atol=1e-12)


# Test 18 to 20


def test_18_a_thin_or_empty_cell_has_no_figure_and_no_exception() -> None:
    """Test 18: a panel shorter than the lags plus `book.MIN_STAT_DAYS`, and an all-NaN matrix, give status
    `no-figure` with every statistic None and no exception."""
    prep = make_prep(40, 30, seed=10)
    line = cell("clv", 7, "mom", 7, 30, "q5", 0)
    thin = score(prep, line)
    assert thin.status == x1_cells.STATUS_NO_FIGURE
    assert thin.n_days < book.MIN_STAT_DAYS
    assert thin.cell_id == decl.line_id(line) and thin.cell == decl.carrier(line)
    panel = ct.make_market(150, 40, seed=11)
    matrices = random_matrices(panel)
    matrices[("tbi", 7)] = np.full(panel.open.shape, np.nan)
    empty = score(prep_from(panel, matrices), cell("tbi", 7))
    assert empty.status == x1_cells.STATUS_NO_FIGURE
    assert empty.n_days == 0 and empty.start is None
    for result in (thin, empty):
        for f in dataclasses.fields(result):
            if f.name not in ("cell_id", "cell", "status", "n_days"):
                assert getattr(result, f.name) is None, f.name


def test_18_a_line_whose_observed_statistic_is_nan_has_no_figure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test 18 (third case): a line of 30 days or more whose observed statistic is NaN (a constant tested series) gets
    status `no-figure`, every statistic None, no exception. `book.t_stat` is patched to answer NaN, because a constant
    tested net cannot be built on a panel that pays fees."""
    prep = make_prep(150, 40, seed=12)
    line = cell()
    assert score(prep, line).status == x1_cells.STATUS_OK
    monkeypatch.setattr(book, "t_stat", lambda x: float("nan"))
    result = score(prep, line)
    assert result.status == x1_cells.STATUS_NO_FIGURE and result.n_days >= book.MIN_STAT_DAYS
    assert result.cell_id == decl.line_id(line) and result.cell == decl.carrier(line)
    for f in dataclasses.fields(result):
        if f.name not in ("cell_id", "cell", "status", "n_days"):
            assert getattr(result, f.name) is None, f.name


def test_19_a_missing_matrix_raises_and_is_refused_at_the_door(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test 19: a line whose `(signal, L)` was not computed raises ValueError from `score_book_cell` and, through
    `score_all`, at the door with the line id in the message and without `x1_cells.sign_matrix` being called."""
    panel = ct.make_market(150, 40, seed=12)
    partial = {key: matrix for key, matrix in random_matrices(panel).items() if key != ("clv", 7)}
    prep = prep_from(panel, partial)
    missing = cell("clv", 7)
    present = cell("tbi", 7)
    with pytest.raises(ValueError, match="not computed"):
        score(prep, missing)
    forbid_sign_matrix(monkeypatch)
    with pytest.raises(AssertionError, match="sign_matrix called"):
        run_all(prep, [present], (), 1)
    for workers in (1, 2):
        with pytest.raises(ValueError, match=r"xs2-clv-L7-mom-H7-U30-q5-d0.*not computed"):
            run_all(prep, [present, missing], (), workers)


def test_20_bad_arguments_are_refused() -> None:
    """Test 20: on a line that has a figure, `draws` of 0, -1, True and 1.5, `sign_blocks` of the wrong length, a 1-D
    `sign_signs` and a block index outside the signs matrix each raise ValueError."""
    prep = make_prep(150, 40, seed=12)
    signs, blocks = signs_for(prep)
    line = cell()
    valid = score_book_cell(
        prep, line, module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks, draws=5, start=None
    )
    assert valid.status == x1_cells.STATUS_OK
    for draws in (0, -1, True, 1.5):
        with pytest.raises(ValueError, match="draws"):
            score_book_cell(
                prep,
                line,
                module_seed=MODULE_SEED,
                sign_signs=signs,
                sign_blocks=blocks,
                draws=draws,  # type: ignore[arg-type]
            )
    with pytest.raises(ValueError, match="sign_blocks"):
        score_book_cell(prep, line, module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks[:-1], draws=5)
    with pytest.raises(ValueError, match="2-D"):
        score_book_cell(prep, line, module_seed=MODULE_SEED, sign_signs=signs[0], sign_blocks=blocks, draws=5)
    assert blocks.max() >= 2
    with pytest.raises(ValueError, match="outside"):
        score_book_cell(prep, line, module_seed=MODULE_SEED, sign_signs=signs[:, :2], sign_blocks=blocks, draws=5)


# Test 21 to 24


EQW_IDS = [i for i in decl.control_ids() if i.startswith("xs2-eqw-")]


@pytest.mark.parametrize("ident", EQW_IDS)
def test_21_an_equal_weight_control_equals_the_x1_control(ident: str) -> None:
    """Test 21: each of the eight equal-weight ids equals X1's control of the same hold and universe in every field
    but `control_id`."""
    # 120 coins, so that the universes 30, 50 and 100 hold different coins and a mapped id of another U shows.
    prep = make_prep(150, 120, seed=13, gap_prob=0.01)
    h_part, u_part = ident[len("xs2-eqw-") :].split("-")
    mine = score_control(prep, ident)
    theirs = x1_cells.score_control(prep.base, f"x1-ew-{h_part}-{u_part}")
    assert isinstance(mine, ControlResult) and mine.control_id == ident
    assert mine.status == theirs.status == x1_cells.STATUS_OK
    ct.assert_same_result(mine, theirs, skip=("control_id",))


def test_21_there_are_eight_equal_weight_ids() -> None:
    """Test 21 (coverage): the parametrisation holds the eight ids of the declaration."""
    assert len(EQW_IDS) == 8


def test_22_an_equal_weight_control_is_a_hand_made_book() -> None:
    """Test 22: `xs2-eqw-H7-U30` equals a book built by hand with `book.run_book` on an ignored score and weights
    `ew`."""
    prep = make_prep(150, 40, seed=13)
    base = prep.base
    ignored = np.full(base.panel.open.shape, np.nan)
    hand = book.build_series(
        book.run_book(
            base.panel,
            base.R,
            base.last_bar,
            ignored,
            base.rank,
            base.cost50,
            base.rate_open,
            base.rate_intraday,
            H=7,
            U=30,
            weights="ew",
            delay=0,
        ),
        (),
    )
    mine = score_control(prep, "xs2-eqw-H7-U30")
    assert mine.start == hand.start
    assert np.array_equal(mine.gross, hand.gross) and np.array_equal(mine.net, hand.net)
    assert np.array_equal(mine.cost, hand.cost) and np.array_equal(mine.funding, hand.funding)


def test_23_the_flat_baseline_is_zeros() -> None:
    """Test 23: `xs2-baseline-flat` is zeros over the whole panel with no raw t and its own id."""
    prep = make_prep(120, 20, seed=14)
    flat = score_control(prep, "xs2-baseline-flat")
    assert flat.control_id == "xs2-baseline-flat" == decl.BASELINE_FLAT_ID and flat.status == x1_cells.STATUS_OK
    assert flat.n_days == len(prep.panel.days) and flat.start == 0
    for name in ("gross", "cost", "funding", "net_ex_funding", "net"):
        assert not getattr(flat, name).any(), name
    assert flat.gross_sum == 0.0 and flat.net_sum == 0.0 and flat.raw_t is None


def test_24_control_ids_are_the_nine_of_the_declaration() -> None:
    """Test 24: `CONTROL_IDS` equals `decl.control_ids()`, has nine entries, and the excluded combination, X1 and C1m
    ids and the empty string each raise ValueError."""
    assert CONTROL_IDS == decl.control_ids()
    assert len(CONTROL_IDS) == 9
    prep = make_prep(120, 20, seed=14)
    for bad in ("xs2-eqw-H1-U100", "x1-ew-H7-U30", "x1-baseline-flat", "c1m-eqw-H7-U30", ""):
        with pytest.raises(ValueError, match="unknown"):
            score_control(prep, bad)


# Test 25 and 26


def test_25_the_copied_figure_helpers_equal_the_originals() -> None:
    """Test 25: `_none_if_nan`, `_share` and `_year_figures` equal X1's on NaN, zero, infinities and three calendar
    years."""
    nan, inf = float("nan"), float("inf")
    for value in (0.5, -3.0, nan, 0.0, inf, -inf):
        mine, theirs = xs2_none_if_nan(value), x1_cells._none_if_nan(value)
        assert (mine is None) == (theirs is None) and (mine is None or mine == theirs)
    assert xs2_none_if_nan(nan) is None
    pairs = (
        (1.0, 2.0),
        (1.0, 0.0),
        (nan, 1.0),
        (1.0, inf),
        (inf, 1.0),
        (-2.0, 4.0),
        (0.0, 3.0),
        (0.0, 0.0),
        (1.0, nan),
    )
    for part, whole in pairs:
        assert xs2_share(part, whole) == x1_cells._share(part, whole)
    days = (synth.PANEL_START_DAY + np.arange(900, dtype=np.int64)) * book.DAY_MS
    rng = np.random.default_rng(2)
    gross, net = rng.standard_normal(900), rng.standard_normal(900)
    assert xs2_year_figures(days, gross, net) == x1_cells._year_figures(days, gross, net)
    assert len(xs2_year_figures(days, gross, net)) >= 3


def test_26_the_copied_book_builders_equal_the_originals() -> None:
    """Test 26: `_cell_books` and `_cost_series_at` equal X1's on a `ret` score, the copies taking the score as an
    argument."""
    panel = ct.make_market(150, 40, seed=15, gap_prob=0.01)
    x1_prep = x1_cells.prepare_panel(panel, ct.funding_frames(panel))
    cases = [
        (1, "mom", 1, 30, "q5", 0),
        (1, "rev", 7, 100, "q5", 0),
        (7, "mom", 7, 30, "q5", 1),
        (7, "rev", 1, 30, "q5", 0),
    ]
    for length, direction, H, U, weights, delay in cases:
        x1_cell = book.Cell("ret", length, 0, direction, H, U, weights, delay)
        score_x1, book_x1, twins_x1 = x1_cells._cell_books(x1_prep, x1_cell)
        score_mine, book_mine, twins_mine = xs2_cell_books(x1_prep, x1_prep.score("ret", length, 0), x1_cell)
        assert np.array_equal(score_x1, score_mine, equal_nan=True)
        assert len(twins_x1) == len(twins_mine) == 3
        for a, b in zip((book_x1, *twins_x1), (book_mine, *twins_mine), strict=True):
            for f in dataclasses.fields(book.Book):
                assert ct.same_value(getattr(a, f.name), getattr(b, f.name)), f.name
        start = book_x1.first_invested
        assert start is not None
        for cost in (x1_prep.cost25, x1_prep.cost10):
            assert np.array_equal(
                x1_cells._cost_series_at(x1_prep, score_x1, x1_cell, cost, start),
                xs2_cost_series_at(x1_prep, score_mine, x1_cell, cost, start),
            )


# Test 27 to 29


def pair_set(tasks: list) -> list[tuple[int, ...]]:
    return sorted(tuple(index for index, _ in task) for task in tasks if len(task) == 2)


def test_27_the_task_plan_pairs_as_x1_and_never_across_signals() -> None:
    """Test 27: twelve shuffled lines with their delay arms, three `tbi` and `clv` pairs with equal other fields, give
    the pairs that `x1_cells._plan_tasks` forms on the matching X1 images, and every pair holds one signal."""
    a_tbi, a_clv = cell("tbi", 7, "mom", 7, 30), cell("clv", 7, "mom", 7, 30)
    b_tbi, b_clv = cell("tbi", 3, "rev", 1, 30), cell("clv", 3, "rev", 1, 30)
    c_tbi, c_clv = cell("tbi", 14, "mom", 7, 100), cell("clv", 14, "mom", 7, 100)

    def one(line: decl.XS2Cell) -> decl.XS2Cell:
        return dataclasses.replace(line, delay=1)

    lines = [
        a_clv,  # 0
        one(b_tbi),  # 1
        one(a_tbi),  # 2
        one(c_clv),  # 3
        a_tbi,  # 4
        one(b_clv),  # 5
        c_tbi,  # 6
        b_clv,  # 7
        b_tbi,  # 8
        c_clv,  # 9
        one(a_clv),  # 10
        one(c_tbi),  # 11
    ]
    assert len(lines) == 12 and len({decl.line_id(c) for c in lines}) == 12
    # The `clv` delay-0 line comes before the `tbi` delay-0 line of the same carrier for at least two of the pairs.
    before = [lines.index(clv) < lines.index(tbi) for tbi, clv in ((a_tbi, a_clv), (b_tbi, b_clv), (c_tbi, c_clv))]
    assert sum(before) >= 2
    images = [
        book.Cell("ret" if c.signal == "tbi" else "high", c.L, 0, c.direction, c.H, c.U, c.weights, c.delay)
        for c in lines
    ]
    assert len({book.cell_id(i) for i in images}) == 12
    mine = plan_tasks(lines, ())
    theirs = x1_cells._plan_tasks(images, ())
    assert pair_set(mine) == pair_set(theirs)
    assert pair_set(mine) == sorted([(0, 10), (4, 2), (8, 1), (7, 5), (6, 11), (9, 3)])
    for task in mine:
        assert len({line.signal for _, line in task}) == 1
    assert sorted(i for task in mine for i, _ in task) == list(range(12))


def test_28_an_arm_without_a_partner_is_a_task_of_its_own_and_a_partner_is_used_once() -> None:
    """Test 28: a lone delay-1 line is one task of one line, a partner serves one arm only, and the order of the
    tasks is by the input index of the first line."""
    one = cell("tbi", 3, "mom", 1, 30, "q5", 1)
    zero = dataclasses.replace(one, delay=0)
    assert plan_tasks([one], ()) == [((0, one),)]
    assert [tuple(i for i, _ in task) for task in plan_tasks([one, one, zero], ())] == [(1,), (2, 0)]
    assert [tuple(i for i, _ in task) for task in plan_tasks([zero, zero, one], ())] == [(0, 2), (1,)]


def test_29_the_task_plan_of_the_real_grid_covers_every_line_and_control_once() -> None:
    """Test 29: 320 lines and nine controls give 160 two-line tasks (delay 0 then its own delay 1) and nine control
    tasks, every index once, the first lines in non-decreasing `(signal, L)`. Nothing is scored."""
    lines = list(decl.trial_lines(decl.SIGNALS))
    assert len(lines) == 320
    tasks = plan_tasks(lines, CONTROL_IDS)
    assert len(tasks) == 160 + 9
    seen = [index for task in tasks for index, _ in task]
    assert sorted(seen) == list(range(320 + 9))
    line_tasks, control_tasks = tasks[:160], tasks[160:]
    for task in line_tasks:
        assert len(task) == 2
        (zero_index, zero), (one_index, one) = task
        assert zero.delay == 0 and one.delay == 1 and one_index == zero_index + 160
        assert dataclasses.replace(one, delay=0) == zero
    firsts = [(task[0][1].signal, task[0][1].L) for task in line_tasks]
    assert firsts == sorted(firsts)
    assert [task[0][1] for task in control_tasks] == list(CONTROL_IDS)
    assert [task[0][0] for task in control_tasks] == list(range(320, 329))
    assert all(len(task) == 1 for task in control_tasks)


# Test 30 and 31


def eight_items() -> tuple[list[decl.XS2Cell], tuple[str, ...]]:
    a = cell("clv", 1, "mom", 1, 30, "q5", 0)
    d = cell("tbi", 7, "mom", 7, 100, "q5", 0)
    lines = [
        a,
        dataclasses.replace(a, delay=1),
        cell("tbi", 7, "rev", 7, 30, "q5", 0),
        d,
        dataclasses.replace(d, delay=1),
        cell("clv", 7, "mom", 7, 30, "q5", 1),
        cell("tbi", 1, "mom", 1, 30, "q5", 1),
        cell("clv", 7, "rev", 1, 30, "q5", 0),
    ]
    return lines, ("xs2-eqw-H7-U30", "xs2-baseline-flat")


def test_30_one_worker_equals_two_and_each_line_equals_its_own_scoring() -> None:
    """Test 30: `score_all` on eight lines and two controls gives the same results with one and two workers, in input
    order. A delay-1 line with its delay-0 line in the run has that line's `start` (later when scored alone), and every
    line and control equals its single scoring."""
    lines, controls = eight_items()
    one = run_all(make_prep(150, 40, seed=16, gap_prob=0.01), lines, controls, 1)
    two = run_all(make_prep(150, 40, seed=16, gap_prob=0.01), lines, controls, 2)
    assert len(one) == len(two) == 10
    assert all(isinstance(r, CellResult) for r in one[:8]) and all(isinstance(r, ControlResult) for r in one[8:])
    assert [r.cell_id for r in one[:8]] == [decl.line_id(c) for c in lines]
    assert [r.control_id for r in one[8:]] == list(controls)
    assert all(r.status == x1_cells.STATUS_OK for r in one)
    for a, b in zip(one, two, strict=True):
        ct.assert_same_result(a, b)
    prep = make_prep(150, 40, seed=16, gap_prob=0.01)
    partnered = {1: 0, 4: 3}
    for position, line in enumerate(lines):
        if position in partnered:
            partner = one[partnered[position]]
            assert one[position].start == partner.start
            alone = score(prep, line)
            assert alone.start > partner.start
            ct.assert_same_result(score(prep, line, start=partner.start), one[position])
        else:
            ct.assert_same_result(score(prep, line), one[position])
    ct.assert_same_result(score_control(prep, controls[0]), one[8])
    ct.assert_same_result(score_control(prep, controls[1]), one[9])


def test_31_refusals_at_the_door(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test 31: `workers` of 0, 7, True and 1.5, a `book.Cell`, a `C1mCell` and a string among the lines (message
    naming type and position) and a control outside `CONTROL_IDS` are each refused before `x1_cells.sign_matrix`."""
    prep = make_prep(120, 20, seed=17)
    lines, controls = eight_items()
    forbid_sign_matrix(monkeypatch)
    with pytest.raises(AssertionError, match="sign_matrix called"):
        run_all(prep, lines, controls, 1)
    for bad in (0, 7, True, 1.5):
        with pytest.raises(ValueError, match="workers"):
            run_all(prep, lines, controls, bad)  # type: ignore[arg-type]
    wrong = (
        (book.Cell("ret", 7, 0, "mom", 7, 30, "q5", 0), "Cell"),
        (c1m_decl.C1mCell("doi", 7, "mom", 7, 30, "q5", 0), "C1mCell"),
        ("xs2-tbi-L7-mom-H7-U30-q5-d0", "str"),
    )
    for item, type_name in wrong:
        for workers in (1, 2):
            with pytest.raises(ValueError, match=rf"lines\[2\] is a {type_name}"):
                run_all(prep, [*lines[:2], item, *lines[2:]], controls, workers)  # type: ignore[list-item]
    for bad_control in ("xs2-eqw-H1-U100", "x1-baseline-flat", "c1m-eqw-H7-U30", ""):
        for workers in (1, 2):
            with pytest.raises(ValueError, match="unknown control"):
                run_all(prep, lines[:1], (bad_control,), workers)


# Test 32


def _call_of(node: ast.AST, *, owner: str | None, attr: str) -> bool:
    """True when `node` is a call of `<owner>.<attr>` (or of the bare name `attr` when `owner` is None)."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if owner is None:
        return isinstance(func, ast.Name) and func.id == attr
    return (
        isinstance(func, ast.Attribute)
        and func.attr == attr
        and isinstance(func.value, ast.Name)
        and func.value.id == owner
    )


def _mentions_a_carrier_or_an_id(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and sub.id in ("carrier", "cell_id"):
            return True
        if isinstance(sub, ast.Attribute) and sub.attr == "cell":
            return True
        if isinstance(sub, ast.Call):
            func = sub.func
            if (isinstance(func, ast.Name) and func.id == "carrier") or (
                isinstance(func, ast.Attribute) and func.attr == "carrier"
            ):
                return True
    return False


def source_problems(source: str) -> list[str]:
    """The problems of rules (a) to (d) of the brief's test 32 in `source`, one string each.

    What it proves: no carrier, carrier id or line id other than the one that comes from `decl.line_id` is used as a
    key or a lookup (a subscript, a dict key, a set element, the first argument of `get`, `setdefault`, `pop` or `add`,
    the left side of `in`), no `.cell_id` is read, no C1m or `studies` module is imported, no underscore name is
    imported, and the generator's key is that line id. What it does not prove: a key built from the carrier's fields
    under another name (a tuple of `cell.L` and `cell.H`, say), which tests 11, 12 and 34 catch by behaviour.
    """
    tree = ast.parse(source)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    problems: list[str] = []
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                docstrings.add(id(first.value))
    banned = ("c1m", "sandbox.c1m", "studies", "sandbox.studies")
    # (a) imports
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(banned):
                    problems.append(f"(a) import {alias.name}")
                if alias.name.startswith("_") or (alias.asname or "").startswith("_"):
                    problems.append(f"(a) underscore import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module.startswith(banned):
                problems.append(f"(a) import from {module}")
            for alias in node.names:
                if module == "sandbox" and alias.name.startswith(("c1m", "studies")):
                    problems.append(f"(a) import {alias.name} from sandbox")
                if alias.name.startswith("_") or (alias.asname or "").startswith("_"):
                    problems.append(f"(a) underscore import {alias.name}")
    # (b) no read of a cell_id attribute, no x1-placebo string outside a docstring
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "cell_id":
            problems.append(f"(b) attribute cell_id at line {node.lineno}")
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
            and "x1-placebo" in node.value
        ):
            problems.append(f"(b) string x1-placebo at line {node.lineno}")
    # (c) where the name cell_id may stand
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "cell_id":
            parent = parents[node]
            ok = False
            if isinstance(parent, ast.Assign):
                ok = parent.targets == [node] and _call_of(parent.value, owner="decl", attr="line_id")
            elif isinstance(parent, ast.Call):
                ok = node in parent.args and (
                    _call_of(parent, owner="book", attr="cell_rng")
                    or _call_of(parent, owner=None, attr="_no_figure_cell")
                )
            elif isinstance(parent, ast.keyword):
                ok = (
                    parent.arg == "cell_id"
                    and parent.value is node
                    and _call_of(parents[parent], owner=None, attr="CellResult")
                )
            if not ok:
                problems.append(f"(c) name cell_id at line {node.lineno}")
        if isinstance(node, ast.arg) and node.arg == "cell_id":
            function = parents[parents[node]]
            if not (isinstance(function, ast.FunctionDef) and function.name == "_no_figure_cell"):
                problems.append(f"(c) argument cell_id at line {node.lineno}")
        if isinstance(node, ast.keyword) and node.arg == "cell_id":
            if not _call_of(parents[node], owner=None, attr="CellResult"):
                problems.append(f"(c) keyword cell_id at line {node.lineno}")
    # (d) keys and lookups
    for node in ast.walk(tree):
        spots: list[ast.AST] = []
        if isinstance(node, ast.Subscript):
            spots.append(node.slice)
        elif isinstance(node, ast.Dict):
            spots.extend(key for key in node.keys if key is not None)
        elif isinstance(node, ast.Set):
            spots.extend(node.elts)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in ("get", "setdefault", "pop", "add") and node.args:
                spots.append(node.args[0])
        elif isinstance(node, ast.Compare):
            operands = [node.left, *node.comparators]
            for i, op in enumerate(node.ops):
                if isinstance(op, ast.In | ast.NotIn):
                    spots.append(operands[i])
        for spot in spots:
            if _mentions_a_carrier_or_an_id(spot):
                problems.append(f"(d) a key or lookup built from a carrier or an id at line {node.lineno}")
    return problems


def test_32_no_carrier_or_carrier_id_is_a_key_and_no_c1m_import() -> None:
    """Test 32: the checker fails the three bad snippets, passes the good one, and finds nothing in `xs2_cells.py`.
    A mutated copy of the module (the generator keyed by the carrier's id) fails too."""
    for bad in (
        "cache[carrier] = 1",
        "seen.setdefault(book.cell_id(carrier), [])",
        "key = cell_id",
    ):
        assert source_problems(bad), bad
    assert source_problems("cell_id = decl.line_id(cell)\nrng = book.cell_rng(module_seed, cell_id)") == []
    source = SOURCE.read_text()
    assert source_problems(source) == []
    mutated = source.replace(
        "rng = book.cell_rng(module_seed, cell_id)", "rng = book.cell_rng(module_seed, book.cell_id(carrier))"
    )
    assert mutated != source and source_problems(mutated)
    imported = source.replace(
        "from sandbox import xs2_declaration as decl", "from sandbox import c1m_declaration as decl"
    )
    assert imported != source and source_problems(imported)
    assert source_problems("from sandbox.c1m_cells import score_all") and source_problems("import sandbox.studies.x")
    assert source_problems("from sandbox.x1_cells import _share") and source_problems("seen = {book.cell_id}")


# Test 33


def test_33_public_names() -> None:
    """Test 33: `__all__` is the list of the brief's section 5.1 and every name exists."""
    expected = [
        "CONTROL_IDS",
        "N_MATRICES",
        "XS2Prepared",
        "Task",
        "check_shared_constants",
        "plan_tasks",
        "prepare_xs2",
        "score_all",
        "score_book_cell",
        "score_control",
    ]
    assert sorted(xs2_cells.__all__) == sorted(expected) and len(xs2_cells.__all__) == len(expected)
    for name in expected:
        assert hasattr(xs2_cells, name), name
    normalized = " ".join((xs2_cells.__doc__ or "").split())
    assert normalized.startswith("The book part of the cell engine of study XS2")
    assert "the run. SANDBOX, exploration, no claim." in normalized[:200]


# Test 34


def test_34_pairing_by_line_id_when_two_lines_share_a_carrier() -> None:
    """Test 34: four lines of one carrier pair by signal, `(0, 3)` and `(1, 2)`, and `score_all` gives each delay-1
    line the `start` of its own signal's delay-0 line (the two delay-0 starts differ, so the check is not vacuous)."""
    clv_d0, tbi_d0 = cell("clv", 7, "mom", 7, 30, "q5", 0), cell("tbi", 7, "mom", 7, 30, "q5", 0)
    tbi_d1, clv_d1 = dataclasses.replace(tbi_d0, delay=1), dataclasses.replace(clv_d0, delay=1)
    lines = [clv_d0, tbi_d0, tbi_d1, clv_d1]
    assert decl.carrier(clv_d0) == decl.carrier(tbi_d0)
    tasks = plan_tasks(lines, ())
    assert [tuple(i for i, _ in task) for task in tasks] == [(0, 3), (1, 2)]
    for task in tasks:
        assert len({line.signal for _, line in task}) == 1
    panel = ct.make_market(150, 40, seed=18)
    matrices = random_matrices(panel, 19)
    matrices[("tbi", 7)][:7] = np.nan
    matrices[("clv", 7)][:12] = np.nan
    prep = prep_from(panel, matrices)
    results = run_all(prep, lines, (), 1)
    assert all(r.status == x1_cells.STATUS_OK for r in results)
    assert results[0].start != results[1].start
    assert results[3].start == results[0].start
    assert results[2].start == results[1].start
