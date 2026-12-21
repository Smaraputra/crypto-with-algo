"""Tests for sandbox.as1_cells: the book part of the AS1 cell engine (build brief 62e, draft 4).

Every file and every array here is synthetic: panels and score matrices drawn in this file, no file under `data/`, no
pull, no network, nothing dated 2025-01-01 or later except the frames that test the refusal of it. No test asserts any
count or value of the real data. The seeds of this file are the literals of `SEEDS` (49111 to 49149), each at least
`decl.TEST_SEED_FLOOR` and none reserved (test 38). Each test carries the number of the brief's table (1 to 38) in its
name and its docstring. The helpers `make_market`, `funding_frames`, `same_value` and `assert_same_result` are the C1m
test file's (`ct`), whose own seeds are never used here: every call passes its seed.

The patches of tests 36 and 37 act in the test process only, so the patched tests run `workers=1`. The two-worker path
is covered by test 31 and by the source test 33.
"""

from __future__ import annotations

import ast
import dataclasses
import functools
import inspect
import pickle  # a round trip of this test's own object, never untrusted data
from pathlib import Path
from types import MappingProxyType

import numpy as np
import pytest
import test_sandbox_c1m_cells as ct

from sandbox import EXPLORE_END_MS, as1_cells, as1_features, book, synth, x1_cells, xs2_cells
from sandbox import as1_declaration as decl
from sandbox import xs2_declaration as xs2_decl
from sandbox.as1_cells import (
    CONTROL_IDS,
    N_MATRICES,
    AS1Prepared,
    plan_tasks,
    prepare_as1,
    score_all,
    score_book_cell,
    score_control,
)
from sandbox.as1_features import ActivityScores
from sandbox.x1_cells import CellResult, ControlResult

# The seeds of this file (build brief 62e section 8). Every literal is in 49111 to 49149 and none is reserved.
MODULE_SEED_T = 49111
SIGN_SEED_T = 49112
MARKET_SEEDS = (49121, 49122, 49123, 49124, 49125, 49126, 49127, 49128, 49129)
FUNDING_SEED = 49130
MATRIX_SEEDS = (49131, 49132, 49133, 49134, 49135, 49136, 49137, 49138, 49139)
TRADES_SEED = 49141
FIGURE_SEED = 49142
SEEDS = (MODULE_SEED_T, SIGN_SEED_T, *MARKET_SEEDS, FUNDING_SEED, *MATRIX_SEEDS, TRADES_SEED, FIGURE_SEED)

DRAWS = 40
SIGN_DRAWS = 40
MEAN_BLOCK = decl.NULL_MEAN_BLOCK
SOURCE = Path(as1_cells.__file__)
TEST_SOURCE = Path(__file__)


# Synthetic markets and scores


def market(n_days: int, n_coins: int, k: int, gap_prob: float = 0.0) -> book.Panel:
    """The panel of market seed number `k` (1 to 9): `ct.make_market` with an explicit seed of this file."""
    return ct.make_market(n_days, n_coins, seed=MARKET_SEEDS[k - 1], gap_prob=gap_prob)


def random_matrices(panel: book.Panel, seed: int) -> dict[tuple[str, int], np.ndarray]:
    """One float64 (T, N) matrix of noise for each `(signal, L)` of the AS1 grid (13), NaN on the first L + 59 rows (the
    first finite row of a real score is L + 59) and where the coin has no bar."""
    rng = np.random.default_rng(seed)
    bar = book.has_bar(panel)
    out: dict[tuple[str, int], np.ndarray] = {}
    for signal, lookbacks in decl.LOOKBACKS_BY_SIGNAL.items():
        for length in lookbacks:
            matrix = rng.standard_normal(panel.open.shape)
            matrix[: length + 59] = np.nan
            out[(signal, length)] = np.where(bar, matrix, np.nan)
    return out


def to_scores(matrices: dict[tuple[str, int], np.ndarray]) -> ActivityScores:
    return ActivityScores(MappingProxyType(matrices))


def prep_from(panel: book.Panel, matrices: dict[tuple[str, int], np.ndarray]) -> AS1Prepared:
    funding = ct.funding_frames(panel, seed=FUNDING_SEED)
    return prepare_as1(panel, funding, to_scores(matrices), scores_panel=panel)


def make_prep(n_days: int = 260, n_coins: int = 40, *, k: int, gap_prob: float = 0.0) -> AS1Prepared:
    panel = market(n_days, n_coins, k, gap_prob)
    return prep_from(panel, random_matrices(panel, MATRIX_SEEDS[k - 1]))


def cell(
    signal: str = "avol",
    L: int = 7,
    direction: str = "mom",
    H: int = 7,
    U: int = 30,
    weights: str = "q5",
    delay: int = 0,
) -> decl.AS1Cell:
    return decl.AS1Cell(signal, L, direction, H, U, weights, delay)


def signs_for(prep: AS1Prepared) -> tuple[np.ndarray, np.ndarray]:
    return x1_cells.sign_matrix(prep.panel.days, SIGN_SEED_T, SIGN_DRAWS)


def score(prep: AS1Prepared, line: decl.AS1Cell, *, start: int | None = None, draws: int = DRAWS) -> CellResult:
    signs, blocks = signs_for(prep)
    return score_book_cell(
        prep, line, module_seed=MODULE_SEED_T, sign_signs=signs, sign_blocks=blocks, draws=draws, start=start
    )


def run_all(
    prep: AS1Prepared, lines: list[decl.AS1Cell], controls: tuple[str, ...], workers: int
) -> list[CellResult | ControlResult]:
    return score_all(
        prep,
        lines,
        controls,
        module_seed=MODULE_SEED_T,
        sign_seed=SIGN_SEED_T,
        workers=workers,
        draws=DRAWS,
        sign_draws=SIGN_DRAWS,
    )


def trades_for(panel: book.Panel) -> np.ndarray:
    """A float64 array of the panel's shape: a positive, varying trade count on every bar and NaN elsewhere."""
    rng = np.random.default_rng(TRADES_SEED)
    counts = 1000.0 + rng.integers(0, 500, size=panel.open.shape)
    return np.where(book.has_bar(panel), counts, np.nan)


@functools.cache
def tie_world() -> tuple[book.Panel, dict, x1_cells.Prepared]:
    """The 360-day, 40-coin, gap-free panel of the ties to X1, its funding frames and X1's prepared object.

    A gap-free panel, because a `res` score needs L + 60 bars with no gap and the three stale lags need that again, up
    to 240 days of windows at L = 30.
    """
    panel = ct.make_market(360, 40, seed=49121, gap_prob=0.0)
    funding = ct.funding_frames(panel, seed=FUNDING_SEED)
    return panel, funding, x1_cells.prepare_panel(panel, funding)


def x1_cell_of(line: decl.AS1Cell) -> book.Cell:
    """The X1 cell that has the carrier of `line`: a `res` cell at S = 0."""
    return decl.carrier(line)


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
    """Test 1: `base` equals `x1_cells.prepare_panel(panel, funding)` array by array, `scores` is the object given, the
    panel is the one given and the costs are `book.cost_of_side` at the declaration's fee and tails."""
    panel = market(120, 20, 2)
    funding = ct.funding_frames(panel, seed=FUNDING_SEED)
    scores = to_scores(random_matrices(panel, MATRIX_SEEDS[0]))
    prep = prepare_as1(panel, funding, scores, scores_panel=panel)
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
    as1_cells.check_shared_constants()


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
    """Test 2 (second half): a monkeypatched difference of each constant makes `prepare_as1` raise and the message
    names the constant."""
    panel = market(120, 20, 2)
    scores = to_scores(random_matrices(panel, MATRIX_SEEDS[0]))
    monkeypatch.setattr(x1_cells, name, value)
    with pytest.raises(ValueError, match=name):
        prepare_as1(panel, ct.funding_frames(panel, seed=FUNDING_SEED), scores, scores_panel=panel)


# Test 3


def test_03_prepare_refuses_a_panel_that_reaches_the_sealed_span() -> None:
    """Test 3: a panel whose last day is 2025-01-01 is refused and one whose last day is 2024-12-31 is accepted."""
    panel = market(120, 20, 2)
    last_ok = EXPLORE_END_MS - book.DAY_MS
    shifted_ok = dataclasses.replace(panel, days=last_ok + (np.arange(120, dtype=np.int64) - 119) * book.DAY_MS)
    scores = to_scores(random_matrices(shifted_ok, MATRIX_SEEDS[0]))
    funding_ok = ct.funding_frames(shifted_ok, seed=FUNDING_SEED)
    accepted = prepare_as1(shifted_ok, funding_ok, scores, scores_panel=shifted_ok)
    assert accepted.panel.days[-1] == last_ok
    sealed = dataclasses.replace(shifted_ok, days=shifted_ok.days + book.DAY_MS)
    assert int(sealed.days[-1]) == EXPLORE_END_MS
    with pytest.raises(ValueError, match="sealed"):
        prepare_as1(sealed, ct.funding_frames(sealed, seed=FUNDING_SEED), scores, scores_panel=sealed)


# Test 4


def test_04_prepare_refuses_a_matrix_of_the_wrong_shape_or_dtype() -> None:
    """Test 4: a matrix with one row too few for `("avol", 7)` and a float32 matrix for `("vret", 14)` are refused, the
    message naming the matrix. The scores plus an undeclared `("avol", 60)` float64 matrix of the panel's shape pass."""
    panel = market(120, 20, 2)
    funding = ct.funding_frames(panel, seed=FUNDING_SEED)
    matrices = random_matrices(panel, MATRIX_SEEDS[0])
    matrices[("avol", 7)] = matrices[("avol", 7)][:-1]
    with pytest.raises(ValueError, match="avol"):
        prepare_as1(panel, funding, to_scores(matrices), scores_panel=panel)
    matrices = random_matrices(panel, MATRIX_SEEDS[0])
    matrices[("vret", 14)] = matrices[("vret", 14)].astype(np.float32)
    with pytest.raises(ValueError, match="vret"):
        prepare_as1(panel, funding, to_scores(matrices), scores_panel=panel)
    matrices = random_matrices(panel, MATRIX_SEEDS[0])
    matrices[("avol", 60)] = np.full(panel.open.shape, np.nan, dtype=np.float64)
    accepted = prepare_as1(panel, funding, to_scores(matrices), scores_panel=panel)
    assert ("avol", 60) in accepted.scores.matrices


# Test 5


def test_05_prepare_refuses_scores_built_on_another_panel() -> None:
    """Test 5: scores built on a panel with another first symbol, another last symbol, fewer symbols, days shifted by
    one or one day fewer are refused with a message naming the difference. The same panel passes."""
    panel = market(120, 20, 2)
    funding = ct.funding_frames(panel, seed=FUNDING_SEED)
    scores = to_scores(random_matrices(panel, MATRIX_SEEDS[0]))
    assert prepare_as1(panel, funding, scores, scores_panel=panel).scores is scores
    # A `book.Panel` refuses symbols that are not ascending, so a shuffle cannot be built: the first column is renamed
    # to a name that keeps the order (the symbols of the scores' panel differ at column 0).
    first_renamed = dataclasses.replace(panel, symbols=("ATCUSDT", *panel.symbols[1:]))
    with pytest.raises(ValueError, match=r"symbols differ.*column 0"):
        prepare_as1(panel, funding, scores, scores_panel=first_renamed)
    last_renamed = dataclasses.replace(panel, symbols=(*panel.symbols[:-1], panel.symbols[-1] + "X"))
    with pytest.raises(ValueError, match=r"symbols differ.*column 19"):
        prepare_as1(panel, funding, scores, scores_panel=last_renamed)
    fewer = market(120, 19, 2)
    with pytest.raises(ValueError, match=r"symbols differ.*19 symbols against 20"):
        prepare_as1(panel, funding, scores, scores_panel=fewer)
    shifted = dataclasses.replace(panel, days=panel.days + book.DAY_MS)
    with pytest.raises(ValueError, match=r"days differ.*row 0"):
        prepare_as1(panel, funding, scores, scores_panel=shifted)
    shorter = market(119, 20, 2)
    with pytest.raises(ValueError, match=r"days differ.*119 days against 120"):
        prepare_as1(panel, funding, scores, scores_panel=shorter)


# Test 6


def assert_round_trip(prep: AS1Prepared) -> None:
    again = pickle.loads(pickle.dumps(prep))
    assert isinstance(again, AS1Prepared)
    assert np.array_equal(again.panel.days, prep.panel.days)
    assert again.panel.symbols == prep.panel.symbols
    assert set(again.scores.matrices) == set(prep.scores.matrices)
    for key, matrix in prep.scores.matrices.items():
        assert np.array_equal(again.scores.matrices[key], matrix, equal_nan=True), key
    assert isinstance(again.scores.matrices, MappingProxyType)


def test_06_prepared_is_picklable() -> None:
    """Test 6: a `prep` whose scores come from `scores_from_activity` and one whose scores are an
    `ActivityScores(MappingProxyType(...))` built here both survive pickle, and the copy holds a mappingproxy."""
    panel = market(120, 20, 2)
    from_activity = as1_features.scores_from_activity(panel, trades_for(panel))
    assert isinstance(from_activity.matrices, MappingProxyType)
    funding = ct.funding_frames(panel, seed=FUNDING_SEED)
    assert_round_trip(prepare_as1(panel, funding, from_activity, scores_panel=panel))
    assert_round_trip(prep_from(panel, random_matrices(panel, MATRIX_SEEDS[0])))
    assert_round_trip(make_prep(120, 20, k=2))


# Test 7


def test_07_a_run_holds_thirteen_matrices_and_its_bytes_follow_the_shape() -> None:
    """Test 7: `N_MATRICES` is 13 (not 15), `scores_from_activity` at its defaults gives thirteen matrices, and the
    74,103,120 bytes of the docstring are the measured size of thirteen arrays of 1,827 by 390 float64."""
    panel = market(120, 12, 2)
    scores = as1_features.scores_from_activity(panel, trades_for(panel))
    assert N_MATRICES == 13 == len(scores.matrices)
    assert N_MATRICES != len(decl.SIGNALS) * max(len(v) for v in decl.LOOKBACKS_BY_SIGNAL.values())
    prep = prepare_as1(panel, ct.funding_frames(panel, seed=FUNDING_SEED), scores, scores_panel=panel)
    shipped = prep.__reduce__()[1][1]
    assert len(shipped) == N_MATRICES
    assert sum(m.nbytes for m in shipped.values()) == N_MATRICES * 120 * 12 * 8
    one = np.zeros((1827, 390), dtype=np.float64)
    assert 13 * 1827 * 390 * 8 == 74_103_120 == N_MATRICES * one.nbytes
    assert "74,103,120" in (as1_cells.__doc__ or "")


# Tests 8 to 11


TIE_CASES = [
    # (signal, L, direction, H, U, delay)
    ("avol", 1, "mom", 1, 30, 0),
    ("avol", 3, "rev", 7, 100, 0),
    ("avol", 7, "mom", 7, 30, 1),
    ("avol", 14, "rev", 1, 30, 1),
    ("avol", 30, "mom", 7, 100, 0),
    ("ats", 1, "rev", 7, 30, 0),
    ("ats", 3, "mom", 1, 30, 1),
    ("ats", 7, "rev", 7, 100, 1),
    ("ats", 14, "mom", 7, 30, 0),
    ("ats", 30, "rev", 1, 30, 0),
    ("vret", 7, "mom", 1, 30, 0),
    ("vret", 14, "rev", 7, 100, 1),
    ("vret", 30, "mom", 7, 30, 1),
    ("avol", 7, "mom", 28, 50, 0),
    ("vret", 30, "rev", 28, 100, 1),
]


@pytest.mark.parametrize(("signal", "L", "direction", "H", "U", "delay"), TIE_CASES)
def test_08_a_book_cell_equals_the_x1_cell_with_the_same_score(
    monkeypatch: pytest.MonkeyPatch, signal: str, L: int, direction: str, H: int, U: int, delay: int
) -> None:
    """Test 8 (the main guard): with the matrix of `(signal, L)` set to X1's `res` score, `score_book_cell` equals
    `x1_cells.score_cell` on the `res` cell at S = 0 in every field but `cell_id` and `cell`, `p` and `null_draws`
    included. By hand the latest start is case 15 (L 30, H 28, delay 1: lags 120, 150, 180, first decision day 269,
    first fill day 271), which leaves 89 days of 360.

    This test calls X1's own engine on a cell equal to the carrier and computes X1's own `res` score as the matrix. That
    is X1 checking X1, the only way to tie the lags and the book to X1, and it never runs under the patches of tests 36
    and 37.

    # CHOICE: the generator is matched, not worked around. The two ids differ by design, so the X1 call runs with
    # `book.cell_rng` patched to answer the generator of the AS1 line id for the X1 id of this cell (the route of the
    # XS2 test).
    """
    panel, _, x1_prep = tie_world()
    matrices = random_matrices(panel, MATRIX_SEEDS[0])
    matrices[(signal, L)] = x1_prep.score("res", L, 0)
    prep = prep_from(panel, matrices)
    line = cell(signal, L, direction, H, U, "q5", delay)
    x1_cell = x1_cell_of(line)
    assert x1_cell == book.Cell("res", L, 0, direction, H, U, "q5", delay)
    signs, blocks = signs_for(prep)
    mine = score_book_cell(
        prep, line, module_seed=MODULE_SEED_T, sign_signs=signs, sign_blocks=blocks, draws=DRAWS, start=None
    )
    patch_rng(monkeypatch, {book.cell_id(x1_cell): decl.line_id(line)})
    theirs = x1_cells.score_cell(
        x1_prep, x1_cell, module_seed=MODULE_SEED_T, sign_signs=signs, sign_blocks=blocks, draws=DRAWS
    )
    assert mine.status == theirs.status == x1_cells.STATUS_OK
    assert mine.cell_id == decl.line_id(line) and theirs.cell_id == book.cell_id(x1_cell)
    assert mine.cell == decl.carrier(line) and mine.cell.signal == "res"
    ct.assert_same_result(mine, theirs, skip=("cell_id", "cell"))
    assert (mine.sign_t is None) == (delay == 1)


def test_09_the_grid_of_cases_covers_what_the_brief_asks() -> None:
    """Test 9: the fifteen cases cover all thirteen `(signal, L)` pairs of the declaration, both directions, H of 1, 7
    and 28, U of 30, 50 and 100, both delays, and no case has H = 1 with U = 100."""
    assert len(TIE_CASES) == 15
    pairs = {(signal, length) for signal, lookbacks in decl.LOOKBACKS_BY_SIGNAL.items() for length in lookbacks}
    assert len(pairs) == 13
    assert {(c[0], c[1]) for c in TIE_CASES} == pairs
    assert {c[2] for c in TIE_CASES} == {"mom", "rev"}
    assert {c[3] for c in TIE_CASES} == {1, 7, 28} == set(decl.HOLDS)
    assert {c[4] for c in TIE_CASES} == {30, 50, 100} == set(decl.UNIVERSES)
    assert {c[5] for c in TIE_CASES} == {0, 1}
    assert not any(c[3] == 1 and c[4] == 100 for c in TIE_CASES)


def test_10_the_tail_views_equal_x1_on_a_panel_with_coins_beyond_rank_50(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test 10 (the two tail views): on 70 coins, where coins beyond rank 50 pay the tail, `net_tail25` and `net_tail10`
    differ from each other and the result equals X1's in every field but `cell_id` and `cell`, so a swapped or missing
    tail is caught (the 40-coin panel has no coin beyond rank 50 and cannot show it)."""
    panel = market(360, 70, 5)
    funding = ct.funding_frames(panel, seed=FUNDING_SEED)
    x1_prep = x1_cells.prepare_panel(panel, funding)
    matrices = random_matrices(panel, MATRIX_SEEDS[4])
    matrices[("ats", 3)] = x1_prep.score("res", 3, 0)
    prep = prep_from(panel, matrices)
    line = cell("ats", 3, "mom", 7, 100, "q5", 0)
    x1_cell = x1_cell_of(line)
    signs, blocks = signs_for(prep)
    mine = score_book_cell(
        prep, line, module_seed=MODULE_SEED_T, sign_signs=signs, sign_blocks=blocks, draws=DRAWS, start=None
    )
    patch_rng(monkeypatch, {book.cell_id(x1_cell): decl.line_id(line)})
    theirs = x1_cells.score_cell(
        x1_prep, x1_cell, module_seed=MODULE_SEED_T, sign_signs=signs, sign_blocks=blocks, draws=DRAWS
    )
    assert mine.status == theirs.status == x1_cells.STATUS_OK
    assert mine.net_tail25 != mine.net_tail10
    assert mine.share_beyond_50 is not None and mine.share_beyond_50 != 0.0
    ct.assert_same_result(mine, theirs, skip=("cell_id", "cell"))


def test_11_the_unpatched_x1_call_differs_in_its_null_only_and_p_is_the_as1_key() -> None:
    """Test 11: without the patch every field but `cell_id`, `cell`, `p` and `null_draws` equals X1's, `null_draws`
    differ, and `p`, `observed` and `null_draws` equal `book.bootstrap_p` and `book.t_stat_rows` recomputed from the
    tested series with the generator of the AS1 line id."""
    panel, _, x1_prep = tie_world()
    matrices = random_matrices(panel, MATRIX_SEEDS[0])
    matrices[("vret", 7)] = x1_prep.score("res", 7, 0)
    prep = prep_from(panel, matrices)
    line = cell("vret", 7, "mom", 7, 30, "q5", 0)
    signs, blocks = signs_for(prep)
    mine = score(prep, line)
    theirs = x1_cells.score_cell(
        x1_prep,
        x1_cell_of(line),
        module_seed=MODULE_SEED_T,
        sign_signs=signs,
        sign_blocks=blocks,
        draws=DRAWS,
    )
    assert mine.status == theirs.status == x1_cells.STATUS_OK
    ct.assert_same_result(mine, theirs, skip=("cell_id", "cell", "null_draws", "p"))
    assert not np.array_equal(mine.null_draws, theirs.null_draws)
    indices = book.bootstrap_indices(
        len(mine.tested_net), DRAWS, book.cell_rng(MODULE_SEED_T, decl.line_id(line)), mean_block=MEAN_BLOCK
    )
    p, observed = book.bootstrap_p(mine.tested_net, indices)
    assert mine.p == p
    assert mine.observed == observed == book.t_stat(mine.tested_net)
    assert np.array_equal(mine.null_draws, book.t_stat_rows((mine.tested_net - mine.tested_net.mean())[indices]))


# Tests 12 and 13


def test_12_one_carrier_three_signals_with_different_scores() -> None:
    """Test 12 (the pin of the key rule): an `avol`, an `ats` and a `vret` line with equal other fields and different
    matrices share the carrier, have three different ids and pairwise different gross series, each equals the same line
    scored alone in a fresh prepared object, and a dict keyed by the line id has three keys."""
    panel = market(260, 40, 4)
    matrices = random_matrices(panel, MATRIX_SEEDS[3])
    prep = prep_from(panel, matrices)
    lines = [cell("avol"), cell("ats"), cell("vret")]
    results = [score(prep, line) for line in lines]
    assert all(r.status == x1_cells.STATUS_OK for r in results)
    assert results[0].cell == results[1].cell == results[2].cell == decl.carrier(lines[0])
    assert [r.cell_id for r in results] == [
        "as1-avol-L7-mom-H7-U30-q5-d0",
        "as1-ats-L7-mom-H7-U30-q5-d0",
        "as1-vret-L7-mom-H7-U30-q5-d0",
    ]
    assert len({r.cell_id for r in results}) == 3
    for a, b in ((0, 1), (0, 2), (1, 2)):
        assert not np.array_equal(results[a].gross, results[b].gross)
    for line, result in zip(lines, results, strict=True):
        fresh = prep_from(panel, {key: matrix.copy() for key, matrix in matrices.items()})
        ct.assert_same_result(score(fresh, line), result)
    assert len({r.cell_id: r for r in results}) == 3


def test_13_one_carrier_signals_with_equal_scores() -> None:
    """Test 13: with equal matrices for `avol` and `ats` at L 7 the two lines agree on every field but `cell_id`, `p`
    and `null_draws` (the `vret` line has its own matrix and is compared for `null_draws` only), and the `null_draws`
    differ for every pair of the three."""
    panel = market(260, 40, 4)
    matrices = random_matrices(panel, MATRIX_SEEDS[3])
    matrices[("ats", 7)] = matrices[("avol", 7)].copy()
    prep = prep_from(panel, matrices)
    a, b, c = score(prep, cell("avol")), score(prep, cell("ats")), score(prep, cell("vret"))
    assert a.cell_id == "as1-avol-L7-mom-H7-U30-q5-d0" and b.cell_id == "as1-ats-L7-mom-H7-U30-q5-d0"
    assert a.status == b.status == c.status == x1_cells.STATUS_OK
    ct.assert_same_result(a, b, skip=("cell_id", "null_draws", "p"))
    for x, y in ((a, b), (a, c), (b, c)):
        assert not np.array_equal(x.null_draws, y.null_draws)


# Tests 14 and 15


def test_14_the_result_does_not_depend_on_the_other_lines_scored() -> None:
    """Test 14: a line scored alone equals the same line among other lines, in either order, and scored directly, and no
    score matrix of `prep` is changed by any run."""
    prep = make_prep(260, 40, k=5)
    snapshot = {key: matrix.copy() for key, matrix in prep.scores.matrices.items()}
    line = cell("ats", 3, "rev", 7, 100)
    others = [cell("avol"), cell("avol", 1, "mom", 1), cell("vret", 14, "mom", 28, 100, "q5", 1), line]
    (alone,) = run_all(prep, [line], (), 1)
    crowd = run_all(prep, others, ("as1-eqw-H7-U30",), 1)
    backwards = run_all(prep, others[::-1], ("as1-baseline-flat", "as1-eqw-H7-U30"), 1)
    assert alone.status == x1_cells.STATUS_OK
    ct.assert_same_result(alone, crowd[3])
    ct.assert_same_result(alone, backwards[0])
    ct.assert_same_result(alone, score(prep, line))
    for key, matrix in snapshot.items():
        assert np.array_equal(prep.scores.matrices[key], matrix, equal_nan=True), key


def test_15_a_delay_one_line_can_start_on_the_day_of_its_delay_zero_line() -> None:
    """Test 15: a delay-1 line scored with the `start` of its delay-0 line has that start and a series of the same
    length, the delay-0 line has a `sign_t` and the forced arm has none, and the delay-1 line scored alone starts no
    earlier."""
    prep = make_prep(260, 40, k=5)
    zero = score(prep, cell("avol", 7, "mom", 7, 30, "q5", 0))
    own = score(prep, cell("avol", 7, "mom", 7, 30, "q5", 1))
    forced = score(prep, cell("avol", 7, "mom", 7, 30, "q5", 1), start=zero.start)
    assert zero.status == own.status == forced.status == x1_cells.STATUS_OK
    assert own.start >= zero.start
    assert forced.start == zero.start and forced.n_days == zero.n_days
    assert len(forced.gross) == len(zero.gross)
    assert zero.sign_t is not None and forced.sign_t is None


# Test 16


EXPECTED_LAGS = {1: (69, 70, 71), 3: (71, 74, 77), 7: (75, 82, 89), 14: (82, 96, 110), 30: (98, 128, 158)}
PAIRS = [(signal, length) for signal, lookbacks in decl.LOOKBACKS_BY_SIGNAL.items() for length in lookbacks]


@functools.cache
def lag_world() -> AS1Prepared:
    panel = market(360, 40, 3)
    return prep_from(panel, random_matrices(panel, MATRIX_SEEDS[2]))


@pytest.mark.parametrize(("signal", "L"), PAIRS)
def test_16_three_lags_at_every_pair_of_the_grid(signal: str, L: int) -> None:
    """Test 16: at each of the 13 pairs, with H = 7 and delay 0, the line has a figure, three twin statistics and the
    lags `(L + 68, 2 L + 68, 3 L + 68)` (k = L + 7 + 0 + 1 + 60), written out as literals per L, from `book.stale_lags`
    of the carrier, from the declaration and from the declaration's independent formula."""
    line = cell(signal, L, "mom", 7, 30, "q5", 0)
    expected = EXPECTED_LAGS[L]
    assert expected == (L + 68, 2 * L + 68, 3 * L + 68)
    assert book.stale_lags(decl.carrier(line)) == expected
    assert decl.stale_lags(line) == expected
    assert decl.stale_lag_values(line) == expected
    if L == 1:
        assert expected[0] == 69  # 62 of the study brief's table plus H of 7
    result = score(lag_world(), line)
    assert result.status == x1_cells.STATUS_OK
    assert len(result.twin_raw_t) == 3


# Tests 17 and 18


def test_17_rev_is_the_mirror_of_mom_as_x1_defines_it() -> None:
    """Test 17: `rev` is the exact mirror of `mom` in gross, funding and legs, and shares the cost and the days."""
    prep = make_prep(260, 40, k=7)
    mom = score(prep, cell("ats", 1, "mom", 7, 100))
    rev = score(prep, cell("ats", 1, "rev", 7, 100))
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


def test_18_a_hand_made_score_gives_the_hand_made_book() -> None:
    """Test 18: coin j has the constant daily log return `0.01 z_j` with z from -1 to 1 and the `("avol", 7)` score is z
    on every row (NaN on the first 66 rows, L + 59). All 40 coins are candidates, so a tranche holds `+0.5 / 8` in each
    of the 8 highest z and `-0.5 / 8` in each of the 8 lowest, with `R_j = exp(0.01 z_j) - 1`. By hand the lags are 75,
    82 and 89, so the first decision day is 66 + 89 = 155 and the series starts on day 156. Both legs earn, `rev` is the
    mirror and the tested gross (against a constant score) is zero.

    # CHOICE: the brief's line has H 7 and U 100 directly (all 40 coins stay candidates), because the excluded
    # combination H = 1 with U = 100 is refused by `AS1Cell`, as the XS2 test's own choice says. The expected gross is
    # the hand formula carried over seven tranches: on series day i the tranches of age 0 to min(i, 6) are live and the
    # gross is `(1 / 7) * (0.5 / 8) * sum over those ages a of the sum over the 16 coins of sign_j (1 + R_j) ** a *
    # R_j`, within 1e-12.
    """
    base = market(260, 40, 8)
    n_days, n_coins = base.open.shape
    z = np.linspace(-1.0, 1.0, n_coins)
    close = np.exp(0.01 * z[None, :] * (np.arange(n_days)[:, None] + 1.0))
    opens = np.vstack([np.ones((1, n_coins)), close[:-1]])
    panel = dataclasses.replace(
        base, open=opens, high=np.maximum(opens, close), low=np.minimum(opens, close), close=close
    )
    matrices = random_matrices(panel, MATRIX_SEEDS[7])
    top = np.tile(z[None, :], (n_days, 1))
    top[:66] = np.nan
    matrices[("avol", 7)] = top
    prep = prep_from(panel, matrices)
    mom = score(prep, cell("avol", 7, "mom", 7, 100, "q5", 0))
    rev = score(prep, cell("avol", 7, "rev", 7, 100, "q5", 0))
    assert mom.status == rev.status == x1_cells.STATUS_OK
    assert mom.start == 156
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


# Tests 19 to 21


def test_19_a_thin_or_empty_cell_has_no_figure_and_no_exception() -> None:
    """Test 19 (a, b): a panel shorter than the lags plus `book.MIN_STAT_DAYS`, and an all-NaN matrix, give status
    `no-figure` with every statistic None and no exception. By hand the series of (a) starts on day 156 and has 24
    days."""
    panel = market(180, 30, 6)
    prep = prep_from(panel, random_matrices(panel, MATRIX_SEEDS[5]))
    line = cell("avol", 7, "mom", 7, 30, "q5", 0)
    thin = score(prep, line)
    assert thin.status == x1_cells.STATUS_NO_FIGURE
    assert 0 < thin.n_days < book.MIN_STAT_DAYS
    assert thin.n_days == 24
    assert thin.cell_id == decl.line_id(line) and thin.cell == decl.carrier(line)
    panel = market(260, 40, 2)
    matrices = random_matrices(panel, MATRIX_SEEDS[1])
    matrices[("avol", 7)] = np.full(panel.open.shape, np.nan)
    empty = score(prep_from(panel, matrices), cell("avol", 7))
    assert empty.status == x1_cells.STATUS_NO_FIGURE
    assert empty.n_days == 0 and empty.start is None
    for result in (thin, empty):
        for f in dataclasses.fields(result):
            if f.name not in ("cell_id", "cell", "status", "n_days"):
                assert getattr(result, f.name) is None, f.name


def test_19_a_line_whose_observed_statistic_is_nan_has_no_figure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test 19 (c): a line of 30 days or more whose observed statistic is NaN (a constant tested series) gets status
    `no-figure`, every statistic None, no exception. `book.t_stat` is patched to answer NaN, because a constant tested
    net cannot be built on a panel that pays fees."""
    prep = make_prep(260, 40, k=6)
    line = cell()
    assert score(prep, line).status == x1_cells.STATUS_OK
    monkeypatch.setattr(book, "t_stat", lambda x: float("nan"))
    result = score(prep, line)
    assert result.status == x1_cells.STATUS_NO_FIGURE and result.n_days >= book.MIN_STAT_DAYS
    assert result.cell_id == decl.line_id(line) and result.cell == decl.carrier(line)
    for f in dataclasses.fields(result):
        if f.name not in ("cell_id", "cell", "status", "n_days"):
            assert getattr(result, f.name) is None, f.name


def test_20_a_missing_matrix_raises_and_is_refused_at_the_door(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test 20: a line whose `(signal, L)` was not computed raises ValueError from `score_book_cell` and, through
    `score_all` with one or two workers, at the door with the line id in the message and without
    `x1_cells.sign_matrix` being called."""
    panel = market(260, 40, 2)
    partial = {key: matrix for key, matrix in random_matrices(panel, MATRIX_SEEDS[1]).items() if key != ("ats", 7)}
    prep = prep_from(panel, partial)
    missing = cell("ats", 7)
    present = cell("avol", 7)
    with pytest.raises(ValueError, match="not computed"):
        score(prep, missing)
    forbid_sign_matrix(monkeypatch)
    with pytest.raises(AssertionError, match="sign_matrix called"):
        run_all(prep, [present], (), 1)
    for workers in (1, 2):
        with pytest.raises(ValueError, match=r"as1-ats-L7-mom-H7-U30-q5-d0.*not computed"):
            run_all(prep, [present, missing], (), workers)


def test_21_bad_arguments_are_refused() -> None:
    """Test 21: on a line that has a figure, `draws` of 0, -1, True and 1.5, `sign_blocks` of the wrong length, a 1-D
    `sign_signs` and a block index outside the signs matrix each raise ValueError."""
    prep = make_prep(260, 40, k=6)
    signs, blocks = signs_for(prep)
    line = cell()
    valid = score_book_cell(
        prep, line, module_seed=MODULE_SEED_T, sign_signs=signs, sign_blocks=blocks, draws=5, start=None
    )
    assert valid.status == x1_cells.STATUS_OK
    for draws in (0, -1, True, 1.5):
        with pytest.raises(ValueError, match="draws"):
            score_book_cell(
                prep,
                line,
                module_seed=MODULE_SEED_T,
                sign_signs=signs,
                sign_blocks=blocks,
                draws=draws,  # type: ignore[arg-type]
            )
    with pytest.raises(ValueError, match="sign_blocks"):
        score_book_cell(prep, line, module_seed=MODULE_SEED_T, sign_signs=signs, sign_blocks=blocks[:-1], draws=5)
    with pytest.raises(ValueError, match="2-D"):
        score_book_cell(prep, line, module_seed=MODULE_SEED_T, sign_signs=signs[0], sign_blocks=blocks, draws=5)
    assert blocks.max() >= 2
    with pytest.raises(ValueError, match="outside"):
        score_book_cell(prep, line, module_seed=MODULE_SEED_T, sign_signs=signs[:, :2], sign_blocks=blocks, draws=5)


# Tests 22 to 25


EQW_IDS = [i for i in decl.control_ids() if i.startswith("as1-eqw-")]


@functools.cache
def eqw_prep() -> AS1Prepared:
    """A 120-coin, 150-day panel with gaps, so that the universes 30, 50 and 100 hold different coins and a mapped id of
    another U shows."""
    return make_prep(150, 120, k=2, gap_prob=0.01)


@pytest.mark.parametrize("ident", EQW_IDS)
def test_22_an_equal_weight_control_equals_the_x1_control(ident: str) -> None:
    """Test 22: each of the eight equal-weight ids equals X1's control of the same hold and universe in every field
    but `control_id`."""
    prep = eqw_prep()
    h_part, u_part = ident[len("as1-eqw-") :].split("-")
    mine = score_control(prep, ident)
    theirs = x1_cells.score_control(prep.base, f"x1-ew-{h_part}-{u_part}")
    assert isinstance(mine, ControlResult) and mine.control_id == ident
    assert mine.status == theirs.status == x1_cells.STATUS_OK
    ct.assert_same_result(mine, theirs, skip=("control_id",))


def test_22_there_are_eight_equal_weight_ids() -> None:
    """Test 22 (coverage): the parametrisation holds the eight ids of the declaration."""
    assert len(EQW_IDS) == 8


def test_23_an_equal_weight_control_is_a_hand_made_book() -> None:
    """Test 23: `as1-eqw-H7-U30` equals a book built by hand with `book.run_book` on an ignored score and weights
    `ew`."""
    prep = make_prep(150, 40, k=2)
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
    mine = score_control(prep, "as1-eqw-H7-U30")
    assert mine.start == hand.start
    assert np.array_equal(mine.gross, hand.gross) and np.array_equal(mine.net, hand.net)
    assert np.array_equal(mine.cost, hand.cost) and np.array_equal(mine.funding, hand.funding)


def test_24_the_flat_baseline_is_zeros() -> None:
    """Test 24: `as1-baseline-flat` is zeros over the whole panel with no raw t and its own id."""
    prep = make_prep(120, 20, k=3)
    flat = score_control(prep, "as1-baseline-flat")
    assert flat.control_id == "as1-baseline-flat" == decl.BASELINE_FLAT_ID and flat.status == x1_cells.STATUS_OK
    assert flat.n_days == len(prep.panel.days) and flat.start == 0
    for name in ("gross", "cost", "funding", "net_ex_funding", "net"):
        assert not getattr(flat, name).any(), name
    assert flat.gross_sum == 0.0 and flat.net_sum == 0.0 and flat.raw_t is None


def test_25_control_ids_are_the_nine_of_the_declaration() -> None:
    """Test 25: `CONTROL_IDS` equals `decl.control_ids()`, has nine entries, and the excluded combination, the X1, XS2
    and C1m ids and the empty string each raise ValueError."""
    assert CONTROL_IDS == decl.control_ids()
    assert len(CONTROL_IDS) == 9
    prep = make_prep(120, 20, k=3)
    for bad in (
        "as1-eqw-H1-U100",
        "xs2-eqw-H7-U30",
        "x1-ew-H7-U30",
        "x1-baseline-flat",
        "c1m-eqw-H7-U30",
        "",
    ):
        with pytest.raises(ValueError, match="unknown"):
            score_control(prep, bad)


# Tests 26 and 27


def test_26_the_copied_figure_helpers_equal_the_originals() -> None:
    """Test 26: `_none_if_nan`, `_share` and `_year_figures` equal X1's, and the XS2 copies, on NaN, zero, infinities
    and three calendar years. Ties the copies of `x1_cells._none_if_nan`, `_share` and `_year_figures`."""
    nan, inf = float("nan"), float("inf")
    for value in (0.5, -3.0, nan, 0.0, inf, -inf):
        mine = as1_cells._none_if_nan(value)
        for theirs in (x1_cells._none_if_nan(value), xs2_cells._none_if_nan(value)):
            assert (mine is None) == (theirs is None) and (mine is None or mine == theirs)
    assert as1_cells._none_if_nan(nan) is None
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
        assert as1_cells._share(part, whole) == x1_cells._share(part, whole) == xs2_cells._share(part, whole)
    days = (synth.PANEL_START_DAY + np.arange(900, dtype=np.int64)) * book.DAY_MS
    rng = np.random.default_rng(FIGURE_SEED)
    gross, net = rng.standard_normal(900), rng.standard_normal(900)
    mine_years = as1_cells._year_figures(days, gross, net)
    assert mine_years == x1_cells._year_figures(days, gross, net) == xs2_cells._year_figures(days, gross, net)
    assert len(mine_years) >= 3


def test_27_the_copied_book_builders_equal_the_originals() -> None:
    """Test 27: `_cell_books` and `_cost_series_at` equal X1's on a `res` score, the copies taking the score as an
    argument with the carrier as the cell. Ties the copies of `x1_cells._cell_books` and `_cost_series_at`.

    The panel has a gap rate of 0.002, so that missing-bar exits occur. By hand the longest window is 157 days and
    0.998 ** 157 is about 0.73, so about 44 of the 60 coins have no gap over it. Like test 8, this test calls X1's own
    engine on a cell equal to the carrier and never runs under the patches of tests 36 and 37.
    """
    panel = market(360, 60, 7, gap_prob=0.002)
    x1_prep = x1_cells.prepare_panel(panel, ct.funding_frames(panel, seed=FUNDING_SEED))
    cases = [
        (1, "mom", 1, 30, 0),
        (1, "rev", 7, 100, 0),
        (7, "mom", 7, 30, 1),
        (7, "rev", 1, 30, 0),
    ]
    exits_seen = 0
    for length, direction, H, U, delay in cases:
        x1_cell = book.Cell("res", length, 0, direction, H, U, "q5", delay)
        score_x1, book_x1, twins_x1 = x1_cells._cell_books(x1_prep, x1_cell)
        score_mine, book_mine, twins_mine = as1_cells._cell_books(x1_prep, x1_prep.score("res", length, 0), x1_cell)
        assert np.array_equal(score_x1, score_mine, equal_nan=True)
        assert len(twins_x1) == len(twins_mine) == 3
        for a, b in zip((book_x1, *twins_x1), (book_mine, *twins_mine), strict=True):
            for f in dataclasses.fields(book.Book):
                assert ct.same_value(getattr(a, f.name), getattr(b, f.name)), f.name
        exits_seen += int(book_x1.exits.sum())
        start = book_x1.first_invested
        assert start is not None
        for cost in (x1_prep.cost25, x1_prep.cost10):
            assert np.array_equal(
                x1_cells._cost_series_at(x1_prep, score_x1, x1_cell, cost, start),
                as1_cells._cost_series_at(x1_prep, score_mine, x1_cell, cost, start),
            )
    assert exits_seen > 0


# Tests 28 to 30


def pair_set(tasks: list) -> list[tuple[int, ...]]:
    return sorted(tuple(index for index, _ in task) for task in tasks if len(task) == 2)


# The three carriers of test 28: (L, direction, H, U).
CARRIERS = {"A": (7, "mom", 7, 30), "B": (14, "rev", 7, 100), "C": (30, "mom", 1, 30)}

# The eighteen lines of test 28 in the order of the brief's table: (carrier, signal, delay).
LINE_ORDER = [
    ("A", "vret", 0),  # 0
    ("B", "ats", 1),  # 1
    ("A", "avol", 1),  # 2
    ("C", "vret", 0),  # 3
    ("A", "avol", 0),  # 4
    ("B", "vret", 1),  # 5
    ("C", "ats", 1),  # 6
    ("B", "avol", 0),  # 7
    ("A", "ats", 0),  # 8
    ("C", "avol", 1),  # 9
    ("B", "ats", 0),  # 10
    ("A", "vret", 1),  # 11
    ("C", "avol", 0),  # 12
    ("B", "vret", 0),  # 13
    ("C", "vret", 1),  # 14
    ("A", "ats", 1),  # 15
    ("B", "avol", 1),  # 16
    ("C", "ats", 0),  # 17
]


def test_28_the_task_plan_pairs_as_x1_and_never_across_signals() -> None:
    """Test 28: eighteen shuffled lines (nine delay-0 and nine delay-1 lines over three carriers with three signals
    each) give the pairs that `x1_cells._plan_tasks` forms on the matching X1 images, the pairs written out by hand,
    and every pair holds one signal. The image of a line is a `ret`, `high` or `placebo` cell of the same other fields,
    so that no two images share a `book.cell_id` and no image is a scored `res` carrier (`_plan_tasks` only reads
    ids)."""
    lines = []
    for carrier_name, signal, delay in LINE_ORDER:
        length, direction, hold, universe = CARRIERS[carrier_name]
        lines.append(cell(signal, length, direction, hold, universe, "q5", delay))
    assert len(lines) == 18 and len({decl.line_id(c) for c in lines}) == 18
    assert sum(c.delay == 0 for c in lines) == 9
    image = {"avol": "ret", "ats": "high", "vret": "placebo"}
    images = [book.Cell(image[c.signal], c.L, 0, c.direction, c.H, c.U, c.weights, c.delay) for c in lines]
    assert len({book.cell_id(i) for i in images}) == 18
    mine = plan_tasks(lines, ())
    theirs = x1_cells._plan_tasks(images, ())
    assert pair_set(mine) == pair_set(theirs)
    assert pair_set(mine) == [(0, 11), (3, 14), (4, 2), (7, 16), (8, 15), (10, 1), (12, 9), (13, 5), (17, 6)]
    for task in mine:
        assert len({line.signal for _, line in task}) == 1
    assert sorted(i for task in mine for i, _ in task) == list(range(18))
    # The `vret` delay-0 line comes before the `avol` delay-0 line of the same carrier for at least two carriers.
    before = 0
    for carrier_name in CARRIERS:
        positions = {s: LINE_ORDER.index((carrier_name, s, 0)) for s in ("avol", "vret")}
        before += positions["vret"] < positions["avol"]
    assert before >= 2


def test_29_an_arm_without_a_partner_is_a_task_of_its_own_and_a_partner_is_used_once() -> None:
    """Test 29: a lone delay-1 line is one task of one line, a partner serves one arm only, and the order of the
    tasks is by the first line's `(signal, L)` and then its input index."""
    one = cell("avol", 3, "mom", 1, 30, "q5", 1)
    zero = dataclasses.replace(one, delay=0)
    assert plan_tasks([one], ()) == [((0, one),)]
    assert [tuple(i for i, _ in task) for task in plan_tasks([one, one, zero], ())] == [(1,), (2, 0)]
    assert [tuple(i for i, _ in task) for task in plan_tasks([zero, zero, one], ())] == [(0, 2), (1,)]


def test_30_the_task_plan_of_the_real_grid_covers_every_line_and_control_once() -> None:
    """Test 30: 416 lines and nine controls give 208 two-line tasks (delay 0 then its own delay 1, the delay-1 index the
    delay-0 index plus 208) and nine control tasks, every index once, the first lines in non-decreasing `(signal, L)`.
    Nothing is scored."""
    lines = list(decl.trial_lines(decl.SIGNALS))
    assert len(lines) == 416
    tasks = plan_tasks(lines, CONTROL_IDS)
    assert len(tasks) == 208 + 9
    seen = [index for task in tasks for index, _ in task]
    assert sorted(seen) == list(range(416 + 9))
    line_tasks, control_tasks = tasks[:208], tasks[208:]
    for task in line_tasks:
        assert len(task) == 2
        (zero_index, zero), (one_index, one) = task
        assert zero.delay == 0 and one.delay == 1 and one_index == zero_index + 208
        assert dataclasses.replace(one, delay=0) == zero
    firsts = [(task[0][1].signal, task[0][1].L) for task in line_tasks]
    assert firsts == sorted(firsts)
    assert [task[0][1] for task in control_tasks] == list(CONTROL_IDS)
    assert [task[0][0] for task in control_tasks] == list(range(416, 425))
    assert all(len(task) == 1 for task in control_tasks)


# Tests 31 and 32


def eight_items() -> tuple[list[decl.AS1Cell], tuple[str, ...]]:
    a = cell("avol", 1, "mom", 1, 30, "q5", 0)
    d = cell("vret", 7, "mom", 7, 100, "q5", 0)
    lines = [
        a,
        dataclasses.replace(a, delay=1),
        cell("ats", 7, "rev", 7, 30, "q5", 0),
        d,
        dataclasses.replace(d, delay=1),
        cell("avol", 7, "mom", 7, 30, "q5", 1),
        cell("ats", 1, "mom", 1, 30, "q5", 1),
        cell("vret", 7, "rev", 7, 30, "q5", 0),
    ]
    return lines, ("as1-eqw-H7-U30", "as1-baseline-flat")


def test_31_one_worker_equals_two_and_each_line_equals_its_own_scoring() -> None:
    """Test 31: `score_all` on eight lines and two controls gives the same results with one and two workers, in input
    order. By hand every line has a figure at 260 days (the latest first fill day is 158). A delay-1 line with its
    delay-0 line in the run has that line's `start` (later when scored alone), and every other line and control equals
    its single scoring."""
    lines, controls = eight_items()
    one = run_all(make_prep(260, 40, k=9, gap_prob=0.01), lines, controls, 1)
    two = run_all(make_prep(260, 40, k=9, gap_prob=0.01), lines, controls, 2)
    assert len(one) == len(two) == 10
    assert all(isinstance(r, CellResult) for r in one[:8]) and all(isinstance(r, ControlResult) for r in one[8:])
    assert [r.cell_id for r in one[:8]] == [decl.line_id(c) for c in lines]
    assert [r.control_id for r in one[8:]] == list(controls)
    assert all(r.status == x1_cells.STATUS_OK for r in one)
    for a, b in zip(one, two, strict=True):
        ct.assert_same_result(a, b)
    prep = make_prep(260, 40, k=9, gap_prob=0.01)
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


def test_32_refusals_at_the_door(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test 32: `workers` of 0, 7, True and 1.5, a `book.Cell`, an `XS2Cell` and a string among the lines (message
    naming type and position, with one and two workers) and a control outside `CONTROL_IDS` are each refused before
    `x1_cells.sign_matrix` is called. A valid call reaches the patch."""
    prep = make_prep(120, 20, k=3)
    lines, controls = eight_items()
    forbid_sign_matrix(monkeypatch)
    with pytest.raises(AssertionError, match="sign_matrix called"):
        run_all(prep, lines, controls, 1)
    for bad in (0, 7, True, 1.5):
        with pytest.raises(ValueError, match="workers"):
            run_all(prep, lines, controls, bad)  # type: ignore[arg-type]
    wrong = (
        (book.Cell("res", 7, 0, "mom", 7, 30, "q5", 0), "Cell"),
        (xs2_decl.XS2Cell("tbi", 7, "mom", 7, 30, "q5", 0), "XS2Cell"),
        ("as1-avol-L7-mom-H7-U30-q5-d0", "str"),
    )
    for item, type_name in wrong:
        for workers in (1, 2):
            with pytest.raises(ValueError, match=rf"lines\[2\] is a {type_name}"):
                run_all(prep, [*lines[:2], item, *lines[2:]], controls, workers)  # type: ignore[list-item]
    for bad_control in ("as1-eqw-H1-U100", "x1-baseline-flat", "c1m-eqw-H7-U30", ""):
        for workers in (1, 2):
            with pytest.raises(ValueError, match="unknown control"):
                run_all(prep, lines[:1], (bad_control,), workers)


# Test 33


X1_IMPORT_NAMES = (
    "MAX_WORKERS",
    "STATUS_NO_FIGURE",
    "STATUS_OK",
    "THREAD_VARS",
    "CellResult",
    "ControlResult",
    "Prepared",
    "YearFigure",
)
# The fixed list of the import statements of `as1_cells.py` (test 33 (a)): module -> the (name, alias) pairs a statement
# of that module may hold. A statement may leave out a name the module does not need, except the entry of `x1_cells`.
ALLOWED_PLAIN_IMPORTS = {
    ("contextlib", ""),
    ("math", ""),
    ("multiprocessing", ""),
    ("os", ""),
    ("numpy", "np"),
    ("pandas", "pd"),
}
ALLOWED_FROM_IMPORTS = {
    "__future__": {("annotations", "")},
    "collections.abc": {("Iterator", ""), ("Mapping", ""), ("Sequence", "")},
    "concurrent.futures": {("ProcessPoolExecutor", "")},
    "dataclasses": {("dataclass", ""), ("replace", "")},
    "types": {("MappingProxyType", "")},
    "typing": {("Any", "")},
    "r4.stats": {("p_value", "")},
    "sandbox": {("EXPLORE_END_MS", ""), ("book", ""), ("x1_cells", ""), ("as1_declaration", "decl")},
    "sandbox.as1_features": {("ActivityScores", ""), ("signal_matrix", "")},
    "sandbox.x1_cells": {(name, "") for name in X1_IMPORT_NAMES},
}
ALLOWED_X1_ATTRIBUTES = {
    "prepare_panel",
    "score_control",
    "sign_matrix",
    "FEE",
    "TAIL_BPS",
    "VIEW_TAIL_BPS",
    "NULL_MEAN_BLOCK",
    "NULL_RESAMPLES",
    "SIGN_DRAWS",
    "RANK_TIER_END",
    "BASELINE_FLAT_ID",
}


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
    """The problems of rules (a) to (f) of the brief's test 33 in `source`, one string each.

    What it proves: no carrier, carrier id or line id other than the one that comes from `decl.line_id` is used as a
    key or a lookup (a subscript, a dict key, a set element, the first argument of `get`, `setdefault`, `pop` or `add`,
    the left side of `in` or `not in`), no `.cell_id` is read, every import is one of the fixed list, the generator's
    key is that line id, and no scoring entry point of X1 is reachable from this module's source (no `Attribute`
    `score` or `residuals`, no `book.signal` or `book.residual_returns`, only the listed attributes of `x1_cells`), and
    no integer constant is a reserved seed or an own seed of AS1 and no `MODULE_SEED` or `SIGN_SEED` attribute is read.

    What it does not prove: a key built from the carrier's fields under another name (a tuple of `cell.L` and
    `cell.H`, say), which tests 12, 13 and 35 catch by behaviour, and a call through an alias that the fixed import list
    of (a) does not already forbid, which test 36 catches by behaviour.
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
    banned = ("c1m", "sandbox.c1m", "studies", "sandbox.studies", "xs2", "sandbox.xs2")
    # (a) imports
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(banned):
                    problems.append(f"(a) import {alias.name}")
                if alias.name.startswith("_") or (alias.asname or "").startswith("_"):
                    problems.append(f"(a) underscore import {alias.name}")
                if (alias.name, alias.asname or "") not in ALLOWED_PLAIN_IMPORTS:
                    problems.append(f"(a) import {alias.name} is not in the fixed list")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            names = {(alias.name, alias.asname or "") for alias in node.names}
            if module.startswith(banned):
                problems.append(f"(a) import from {module}")
            for alias in node.names:
                if module == "sandbox" and alias.name.startswith(("c1m", "studies", "xs2")):
                    problems.append(f"(a) import {alias.name} from sandbox")
                if alias.name.startswith("_") or (alias.asname or "").startswith("_"):
                    problems.append(f"(a) underscore import {alias.name}")
            allowed = ALLOWED_FROM_IMPORTS.get(module)
            if node.level or allowed is None or not names <= allowed:
                problems.append(f"(a) import from {module} is not in the fixed list")
            elif module == "sandbox.x1_cells" and names != allowed:
                problems.append("(a) the names imported from sandbox.x1_cells are not the exact eight")
    # (b) no read of a cell_id attribute, no x1-res or x1-placebo string outside a docstring
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "cell_id":
            problems.append(f"(b) attribute cell_id at line {node.lineno}")
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
            and ("x1-placebo" in node.value or "x1-res" in node.value)
        ):
            problems.append(f"(b) string x1-res or x1-placebo at line {node.lineno}")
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
    # (e) the carrier guard
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        if node.attr in ("score", "residuals"):
            problems.append(f"(e) attribute {node.attr} at line {node.lineno}")
        if isinstance(node.value, ast.Name):
            if node.value.id == "book" and node.attr in ("signal", "residual_returns"):
                problems.append(f"(e) book.{node.attr} at line {node.lineno}")
            if node.value.id == "x1_cells" and node.attr not in ALLOWED_X1_ATTRIBUTES:
                problems.append(f"(e) x1_cells.{node.attr} at line {node.lineno}")
    # (f) seeds
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            if decl.seed_is_reserved(node.value) or node.value in decl.OWN_SEEDS:
                problems.append(f"(f) integer constant {node.value} at line {node.lineno}")
        if isinstance(node, ast.Attribute) and node.attr in ("MODULE_SEED", "SIGN_SEED"):
            problems.append(f"(f) attribute {node.attr} at line {node.lineno}")
    return problems


def test_33_no_carrier_or_carrier_id_is_a_key_and_no_scoring_entry_point_of_x1_is_reachable() -> None:
    """Test 33: the checker fails the nine bad snippets, passes the good one, finds nothing in `as1_cells.py`, and fails
    the mutated copies of the module (the generator keyed by the carrier's id, an import of `xs2_declaration`, a call of
    `book.signal`, an attribute `score`, an own seed of AS1)."""
    bad_snippets = (
        "cache[carrier] = 1",
        "seen.setdefault(book.cell_id(carrier), [])",
        "key = cell_id",
        'prep.base.score("res", 7, 0)',
        'book.signal(panel, "res", 7, 0)',
        "x1_cells.score_cell(prep.base, carrier, a=1)",
        "x1_cells._cell_books(prep.base, carrier)",
        "from sandbox.book import signal",
        "x = 20270302",
    )
    for bad in bad_snippets:
        assert source_problems(bad), bad
    assert source_problems("cell_id = decl.line_id(cell)\nrng = book.cell_rng(module_seed, cell_id)") == []
    source = SOURCE.read_text()
    assert source_problems(source) == []
    assert "from sandbox.x1_cells import (" in source
    mutated = source.replace(
        "rng = book.cell_rng(module_seed, cell_id)", "rng = book.cell_rng(module_seed, book.cell_id(carrier))"
    )
    assert mutated != source and source_problems(mutated)
    imported = source.replace(
        "from sandbox import as1_declaration as decl", "from sandbox import xs2_declaration as decl"
    )
    assert imported != source and source_problems(imported)
    assert source_problems(source + '\nscores = book.signal(panel, "res", 7, 0)\n')
    assert source_problems(source + '\nscores = prep.base.score("res", 7, 0)\n')
    assert source_problems(source + "\nseed = 20270302\n")
    assert source_problems("from sandbox.c1m_cells import score_all") and source_problems("import sandbox.studies.x")
    assert source_problems("from sandbox.x1_cells import _share") and source_problems("seen = {book.cell_id}")


# Test 34


def test_34_public_names_and_no_seed_default() -> None:
    """Test 34: `__all__` is the list of the brief's section 5.1 and every name exists, the normalised docstring starts
    with the sentence of the brief, and `module_seed` and `sign_seed` have no default."""
    expected = [
        "CONTROL_IDS",
        "N_MATRICES",
        "AS1Prepared",
        "Task",
        "check_shared_constants",
        "plan_tasks",
        "prepare_as1",
        "score_all",
        "score_book_cell",
        "score_control",
    ]
    assert sorted(as1_cells.__all__) == sorted(expected) and len(as1_cells.__all__) == len(expected)
    for name in expected:
        assert hasattr(as1_cells, name), name
    normalized = " ".join((as1_cells.__doc__ or "").split())
    assert normalized.startswith("The book part of the cell engine of study AS1")
    assert "the run. SANDBOX, exploration, no claim." in normalized[:200]
    empty = inspect.Parameter.empty
    assert inspect.signature(as1_cells.score_book_cell).parameters["module_seed"].default is empty
    for name in ("module_seed", "sign_seed"):
        assert inspect.signature(as1_cells.score_all).parameters[name].default is empty


# Test 35


def test_35_pairing_by_line_id_when_three_lines_share_a_carrier() -> None:
    """Test 35: six lines of one carrier (L 7, `mom`, H 7, U 30) pair by signal, `(2, 3)`, `(1, 4)` and `(0, 5)` in the
    order `ats`, `avol`, `vret`, and `score_all` gives each delay-1 line the `start` of its own signal's delay-0 line.
    By hand the three delay-0 starts are 156, 161 and 166 (NaN on the first 66, 71 and 76 rows), so the check is not
    vacuous. A pairing keyed by the carrier would give `(0, 3)` and `(2, 5)`."""
    vret_d0, avol_d0, ats_d0 = cell("vret"), cell("avol"), cell("ats")
    ats_d1, avol_d1, vret_d1 = (dataclasses.replace(c, delay=1) for c in (ats_d0, avol_d0, vret_d0))
    lines = [vret_d0, avol_d0, ats_d0, ats_d1, avol_d1, vret_d1]
    assert len({decl.carrier(c) for c in lines if c.delay == 0}) == 1
    tasks = plan_tasks(lines, ())
    assert [tuple(i for i, _ in task) for task in tasks] == [(2, 3), (1, 4), (0, 5)]
    for task in tasks:
        assert len({line.signal for _, line in task}) == 1
    panel = market(260, 40, 9)
    matrices = random_matrices(panel, MATRIX_SEEDS[8])
    matrices[("avol", 7)][:66] = np.nan
    matrices[("ats", 7)][:71] = np.nan
    matrices[("vret", 7)][:76] = np.nan
    prep = prep_from(panel, matrices)
    results = run_all(prep, lines, (), 1)
    assert all(r.status == x1_cells.STATUS_OK for r in results)
    assert [results[1].start, results[2].start, results[0].start] == [156, 161, 166]
    assert results[3].start == results[2].start
    assert results[4].start == results[1].start
    assert results[5].start == results[0].start


# Tests 36 and 37


def boom(*args: object, **kwargs: object) -> None:
    raise AssertionError("a score was computed")


def guard_lines() -> list[decl.AS1Cell]:
    """The six lines of test 35 and three more, all with a figure on the panel of `guard_prep`."""
    vret_d0, avol_d0, ats_d0 = cell("vret"), cell("avol"), cell("ats")
    ats_d1, avol_d1, vret_d1 = (dataclasses.replace(c, delay=1) for c in (ats_d0, avol_d0, vret_d0))
    return [
        vret_d0,
        avol_d0,
        ats_d0,
        ats_d1,
        avol_d1,
        vret_d1,
        cell("avol", 7, "rev", 1, 30, "q5", 0),
        cell("ats", 14, "mom", 28, 50, "q5", 1),
        cell("vret", 30, "mom", 7, 100, "q5", 0),
    ]


def guard_prep() -> AS1Prepared:
    """A fresh prepared object from the same seeds every time (so that its arrays equal those of an earlier one)."""
    panel = market(360, 40, 3)
    return prep_from(panel, random_matrices(panel, MATRIX_SEEDS[2]))


def run_everything(
    prep: AS1Prepared, lines: list[decl.AS1Cell]
) -> tuple[list[CellResult], list[ControlResult], list[CellResult | ControlResult]]:
    """Every entry point of the module that touches a line: each line alone, each control, the plan, the whole run."""
    singles = [score(prep, line) for line in lines]
    controls = [score_control(prep, ident) for ident in CONTROL_IDS]
    # Three delay-0 and delay-1 pairs, three lines alone and the nine controls: fifteen tasks.
    assert len(plan_tasks(lines, CONTROL_IDS)) == 3 + 3 + 9
    return singles, controls, run_all(prep, lines, CONTROL_IDS, 1)


def assert_same_everything(
    a: tuple[list[CellResult], list[ControlResult], list[CellResult | ControlResult]],
    b: tuple[list[CellResult], list[ControlResult], list[CellResult | ControlResult]],
) -> None:
    for first, second in zip(a, b, strict=True):
        assert len(first) == len(second)
        for x, y in zip(first, second, strict=True):
            ct.assert_same_result(x, y)


def test_36_no_carrier_score_is_ever_computed_or_used(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test 36 (gate 290, question 4): with `book.signal` and `x1_cells.Prepared.score` both patched to raise,
    `prepare_as1` on a fresh panel and funding (rebuilt from the same seeds), `score_book_cell` on each line,
    `score_control` on each of the nine ids, `plan_tasks` and `score_all` on all lines and controls all complete and
    equal an unpatched reference run. Then the residual matrix of the prepared object is replaced by NaN (with the
    patches still in place) and the results are still equal, which shows that the residual matrix is never read.
    `book.residual_returns` is NOT patched: `x1_cells.prepare_panel` calls it.

    The patches act in this process only (a patch made here does not reach a spawned worker), so this test runs
    `workers=1`. The two-worker path is covered by test 31 and by the source test 33, because a worker runs the same
    `_run_task`.

    By hand every line has a figure on 360 days (the latest first fill day is 248, the `vret` L 30 line, which leaves
    112 days).
    """
    lines = guard_lines()
    reference = run_everything(guard_prep(), lines)
    assert all(r.status == x1_cells.STATUS_OK for r in reference[0])
    assert all(r.status == x1_cells.STATUS_OK for r in reference[1])
    assert all(r.status == x1_cells.STATUS_OK for r in reference[2])
    monkeypatch.setattr(book, "signal", boom)
    monkeypatch.setattr(x1_cells.Prepared, "score", boom)
    prep = guard_prep()
    assert_same_everything(run_everything(prep, lines), reference)
    blank = np.full(prep.base.residuals.shape, np.nan)
    without_residuals = dataclasses.replace(prep, base=dataclasses.replace(prep.base, residuals=blank))
    assert_same_everything(run_everything(without_residuals, lines), reference)


@pytest.mark.parametrize("which", ["book.signal", "Prepared.score"])
def test_37_the_patch_bites(monkeypatch: pytest.MonkeyPatch, which: str) -> None:
    """Test 37 (gate 290): with either patch alone, and a fresh `x1_cells.prepare_panel` on the tie panel (so that its
    score cache is empty), `x1_cells.score_cell` on the carrier of a line and `fresh.score("res", 7, 0)` raise
    AssertionError. Without this test test 36 could pass with a patch that reaches nothing."""
    panel, funding, _ = tie_world()
    fresh = x1_cells.prepare_panel(panel, funding)
    line = cell()
    signs, blocks = x1_cells.sign_matrix(panel.days, SIGN_SEED_T, SIGN_DRAWS)
    if which == "book.signal":
        monkeypatch.setattr(book, "signal", boom)
    else:
        monkeypatch.setattr(x1_cells.Prepared, "score", boom)
    with pytest.raises(AssertionError, match="a score was computed"):
        x1_cells.score_cell(
            fresh, decl.carrier(line), module_seed=MODULE_SEED_T, sign_signs=signs, sign_blocks=blocks, draws=5
        )
    with pytest.raises(AssertionError, match="a score was computed"):
        fresh.score("res", 7, 0)


# Test 38


def test_38_the_seeds_of_the_test_file_are_taken_and_not_reserved() -> None:
    """Test 38: `SEEDS` holds integers in 49111 to 49149 only, each at least `decl.TEST_SEED_FLOOR`, none reserved or an
    own seed of AS1. An `ast` walk of this file finds every integer constant that is the value of a keyword `seed`,
    `module_seed` or `sign_seed`, or the default of a parameter named `seed`, and each lies in 49111 to 49149. No
    integer constant of the file is a reserved seed or an own seed of AS1, and no attribute names the declaration's
    seeds."""
    assert SEEDS and len(set(SEEDS)) == len(SEEDS)
    for seed in SEEDS:
        assert isinstance(seed, int) and 49111 <= seed <= 49149
        assert seed >= decl.TEST_SEED_FLOOR
        assert not decl.seed_is_reserved(seed)
        assert seed not in decl.OWN_SEEDS
    tree = ast.parse(TEST_SOURCE.read_text())
    named: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg in ("seed", "module_seed", "sign_seed"):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, int):
                named.append(node.value.value)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            positional = [*node.args.posonlyargs, *node.args.args]
            for arg, default in zip(reversed(positional), reversed(node.args.defaults), strict=False):
                if arg.arg == "seed" and isinstance(default, ast.Constant):
                    named.append(default.value)
            for arg, default in zip(node.args.kwonlyargs, node.args.kw_defaults, strict=True):
                if arg.arg == "seed" and isinstance(default, ast.Constant):
                    named.append(default.value)
    assert named
    assert all(isinstance(value, int) and 49111 <= value <= 49149 for value in named)
    own_names = {
        "MODULE_SEED",
        "SIGN_SEED",
        "CALIBRATION_SEED",
        "CALIBRATION_TIMING_SEED",
        "STUDY_TIMING_SEED",
        "VIEW_SEED",
        "TRIAL_SEED",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in own_names, node.attr
        if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
            assert not decl.seed_is_reserved(node.value), node.value
            assert node.value not in decl.OWN_SEEDS, node.value
