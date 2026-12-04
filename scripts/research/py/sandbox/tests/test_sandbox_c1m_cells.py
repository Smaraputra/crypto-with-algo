"""Tests for sandbox.c1m_cells: the book part of the C1m cell engine.

Synthetic data only: panels and score matrices drawn here. No file under `data/`, no pull, no network, nothing dated
2025-01-01 or later (the synthetic calendar starts on 2020-01-01 and runs 150 days).
"""

from __future__ import annotations

import dataclasses
import pickle  # a round trip of this test's own object, never untrusted data
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd
import pytest

from sandbox import EXPLORE_END_MS, book, synth, x1_cells
from sandbox import c1m_declaration as decl
from sandbox import c1m_features as feat
from sandbox.c1m_cells import (
    BOOK_CONTROL_IDS,
    N_MATRICES,
    C1mPrepared,
    plan_tasks,
    prepare_c1m,
    score_all,
    score_book_cell,
    score_control,
)
from sandbox.c1m_cells import _cell_books as c1m_cell_books
from sandbox.c1m_cells import _cost_series_at as c1m_cost_series_at
from sandbox.c1m_cells import _none_if_nan as c1m_none_if_nan
from sandbox.c1m_cells import _share as c1m_share
from sandbox.c1m_cells import _year_figures as c1m_year_figures
from sandbox.c1m_features import Scores
from sandbox.x1_cells import CellResult, ControlResult

MODULE_SEED = decl.MODULE_SEED
SIGN_SEED = decl.SIGN_SEED
DRAWS = 40
SIGN_DRAWS = 40
MEAN_BLOCK = decl.NULL_MEAN_BLOCK


# Synthetic markets and scores


def make_market(n_days: int = 150, n_coins: int = 40, *, seed: int = 1, gap_prob: float = 0.0) -> book.Panel:
    """A panel of `n_coins` coins whose daily log return has sd 0.02, from 2020-01-01. `gap_prob` is the chance that
    a bar of a coin other than BTC is absent. The quote volume is the price times a size and a noise."""
    rng = np.random.default_rng(seed)
    lr = rng.standard_normal((n_days, n_coins)) * 0.02
    close = np.exp(np.cumsum(lr, axis=0))
    opens = np.vstack([np.ones((1, n_coins)), close[:-1]])
    top = np.maximum(opens, close) * (1.0 + np.abs(rng.normal(0.0, 0.01, (n_days, n_coins))))
    bottom = np.minimum(opens, close) * (1.0 - np.abs(rng.normal(0.0, 0.01, (n_days, n_coins))))
    size = np.exp(1.5 * rng.standard_normal(n_coins))
    quote = close * size[None, :] * np.exp(0.5 * rng.standard_normal((n_days, n_coins)))
    present = np.ones((n_days, n_coins), dtype=bool)
    if gap_prob > 0.0:
        present &= ~(rng.random((n_days, n_coins)) < gap_prob)
        present[:, 0] = True

    def keep(a: np.ndarray) -> np.ndarray:
        return np.where(present, a, np.nan)

    return book.Panel(
        days=(synth.PANEL_START_DAY + np.arange(n_days, dtype=np.int64)) * book.DAY_MS,
        symbols=synth.symbol_names(n_coins),
        open=keep(opens),
        high=keep(top),
        low=keep(bottom),
        close=keep(close),
        volume=keep(quote / close),
        quote_volume=keep(quote),
    )


def funding_frames(panel: book.Panel, seed: int = 5) -> dict[str, pd.DataFrame]:
    """Three settlements a day per coin (00:00, 08:00, 16:00) with small positive and negative rates."""
    rng = np.random.default_rng(seed)
    out: dict[str, pd.DataFrame] = {}
    for symbol in panel.symbols:
        times = (panel.days[:, None] + np.array([0, 8, 16], dtype=np.int64)[None, :] * 3_600_000).ravel()
        out[symbol] = pd.DataFrame({"time": times, "rate": rng.normal(0.00005, 0.0002, len(times))})
    return out


def random_matrices(panel: book.Panel, seed: int = 9) -> dict[tuple[str, int], np.ndarray]:
    """One float64 (T, N) matrix per `(name, L)` of the book grid: noise, NaN on the first L rows and where the coin
    has no bar."""
    rng = np.random.default_rng(seed)
    bar = book.has_bar(panel)
    out: dict[tuple[str, int], np.ndarray] = {}
    for name in decl.BOOK_SIGNALS:
        for length in decl.BOOK_LOOKBACKS:
            matrix = rng.standard_normal(panel.open.shape)
            matrix[:length] = np.nan
            out[(name, length)] = np.where(bar, matrix, np.nan)
    return out


def to_scores(panel: book.Panel, matrices: dict[tuple[str, int], np.ndarray]) -> Scores:
    return Scores(MappingProxyType(matrices), np.zeros(len(panel.symbols), dtype=np.int64))


def make_prep(n_days: int = 150, n_coins: int = 40, *, seed: int = 1, gap_prob: float = 0.0) -> C1mPrepared:
    panel = make_market(n_days, n_coins, seed=seed, gap_prob=gap_prob)
    return prepare_c1m(
        panel, funding_frames(panel), to_scores(panel, random_matrices(panel, seed + 100)), scores_panel=panel
    )


def cell(
    signal: str = "doi",
    L: int = 7,
    direction: str = "mom",
    H: int = 7,
    U: int = 30,
    weights: str = "q5",
    delay: int = 0,
) -> decl.C1mCell:
    return decl.C1mCell(signal, L, direction, H, U, weights, delay)


def signs_for(prep: C1mPrepared) -> tuple[np.ndarray, np.ndarray]:
    return x1_cells.sign_matrix(prep.panel.days, SIGN_SEED, SIGN_DRAWS)


def score(prep: C1mPrepared, line: decl.C1mCell, *, start: int | None = None, draws: int = DRAWS) -> CellResult:
    signs, blocks = signs_for(prep)
    return score_book_cell(
        prep, line, module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks, draws=draws, start=start
    )


def same_value(a: Any, b: Any) -> bool:
    if isinstance(a, np.ndarray) or isinstance(b, np.ndarray):
        return isinstance(a, np.ndarray) and isinstance(b, np.ndarray) and np.array_equal(a, b, equal_nan=True)
    return bool(a == b)


def assert_same_result(a: Any, b: Any, *, skip: tuple[str, ...] = ()) -> None:
    assert type(a) is type(b)
    for f in dataclasses.fields(a):
        if f.name not in skip:
            assert same_value(getattr(a, f.name), getattr(b, f.name)), f.name


# 1. Prepared


def test_prepare_c1m_holds_xone_prepared_and_the_scores() -> None:
    panel = make_market(120, 20)
    funding = funding_frames(panel)
    scores = to_scores(panel, random_matrices(panel))
    prep = prepare_c1m(panel, funding, scores, scores_panel=panel)
    direct = x1_cells.prepare_panel(panel, funding)
    assert prep.scores is scores
    assert prep.panel is panel
    for f in dataclasses.fields(x1_cells.Prepared):
        if f.name not in ("panel", "scores"):
            assert np.array_equal(getattr(prep.base, f.name), getattr(direct, f.name), equal_nan=True), f.name
    assert prep.base.scores == {}
    # The cost is the declaration's fee and tail through `book.cost_of_side`.
    rank = book.decision_ranks(panel)
    assert np.array_equal(prep.base.cost50, book.cost_of_side(panel, rank, fee=decl.FEE, tail_bps=decl.TAIL_BPS))
    assert np.array_equal(prep.base.cost10, book.cost_of_side(panel, rank, fee=decl.FEE, tail_bps=10.0))
    assert np.array_equal(prep.base.cost25, book.cost_of_side(panel, rank, fee=decl.FEE, tail_bps=25.0))


def test_the_constants_x1_reads_equal_the_declarations() -> None:
    assert x1_cells.FEE == decl.FEE
    assert x1_cells.TAIL_BPS == decl.TAIL_BPS
    assert tuple(x1_cells.VIEW_TAIL_BPS) == tuple(decl.VIEW_TAIL_BPS)
    assert x1_cells.NULL_MEAN_BLOCK == decl.NULL_MEAN_BLOCK
    assert x1_cells.NULL_RESAMPLES == decl.NULL_RESAMPLES
    assert x1_cells.SIGN_DRAWS == decl.SIGN_DRAWS


@pytest.mark.parametrize(
    ("name", "value"),
    [("FEE", 0.001), ("TAIL_BPS", 40.0), ("VIEW_TAIL_BPS", (5.0, 25.0)), ("NULL_MEAN_BLOCK", 7.0)],
)
def test_prepare_refuses_a_constant_of_x1_that_differs(
    monkeypatch: pytest.MonkeyPatch, name: str, value: object
) -> None:
    panel = make_market(120, 20)
    scores = to_scores(panel, random_matrices(panel))
    monkeypatch.setattr(x1_cells, name, value)
    with pytest.raises(ValueError, match=name):
        prepare_c1m(panel, funding_frames(panel), scores, scores_panel=panel)


def test_prepare_refuses_a_panel_that_reaches_the_sealed_span() -> None:
    panel = make_market(120, 20)
    last_ok = EXPLORE_END_MS - book.DAY_MS
    shifted_ok = book.Panel(
        days=last_ok + (np.arange(120, dtype=np.int64) - 119) * book.DAY_MS,
        symbols=panel.symbols,
        open=panel.open,
        high=panel.high,
        low=panel.low,
        close=panel.close,
        volume=panel.volume,
        quote_volume=panel.quote_volume,
    )
    scores = to_scores(shifted_ok, random_matrices(shifted_ok))
    assert (
        prepare_c1m(shifted_ok, funding_frames(shifted_ok), scores, scores_panel=shifted_ok).panel.days[-1] == last_ok
    )
    sealed = dataclasses.replace(shifted_ok, days=shifted_ok.days + book.DAY_MS)
    assert int(sealed.days[-1]) == EXPLORE_END_MS
    with pytest.raises(ValueError, match="sealed"):
        prepare_c1m(sealed, funding_frames(sealed), scores, scores_panel=sealed)


def test_prepare_refuses_a_matrix_of_the_wrong_shape_or_dtype() -> None:
    panel = make_market(120, 20)
    matrices = random_matrices(panel)
    matrices[("doi", 7)] = matrices[("doi", 7)][:-1]
    with pytest.raises(ValueError, match="doi"):
        prepare_c1m(panel, funding_frames(panel), to_scores(panel, matrices), scores_panel=panel)
    matrices = random_matrices(panel)
    matrices[("taker", 1)] = matrices[("taker", 1)].astype(np.float32)
    with pytest.raises(ValueError, match="taker"):
        prepare_c1m(panel, funding_frames(panel), to_scores(panel, matrices), scores_panel=panel)


def test_prepared_is_picklable() -> None:
    prep = make_prep(120, 20)
    again = pickle.loads(pickle.dumps(prep))
    assert again.panel.symbols == prep.panel.symbols
    assert set(again.scores.matrices) == set(prep.scores.matrices)
    for key, matrix in prep.scores.matrices.items():
        assert np.array_equal(again.scores.matrices[key], matrix, equal_nan=True)


def daily_inputs_for(panel: book.Panel) -> feat.DailyInputs:
    """Daily inputs of a panel with every optional input missing or flat: enough for `scores_from_daily` to build every
    matrix of its defaults (the values do not matter here, the number and the shape of the matrices do)."""
    t_len, n = panel.open.shape
    return feat.DailyInputs(
        panel=panel,
        spot_close=np.full((t_len, n), np.nan),
        multiplier=np.full(n, np.nan),
        oi=np.full((t_len, n), np.nan),
        lnsum={c: np.zeros((t_len, n)) for c in feat.RATIO_COLUMNS},
        lncount={c: np.full((t_len, n), 288, dtype=np.int64) for c in feat.RATIO_COLUMNS},
        funding_sum=np.zeros((t_len, n)),
        funding_ok=np.ones((t_len, n), dtype=bool),
    )


def test_a_run_holds_27_matrices_and_its_bytes_follow_the_shape() -> None:
    """The count is that of a real `scores_from_daily` at its defaults (`fund` included, which the book never reads),
    and every one of them goes to each worker."""
    panel = make_market(60, 12)
    inputs = daily_inputs_for(panel)
    scores = feat.scores_from_daily(inputs)
    assert N_MATRICES == 27 == len(scores.matrices) == len(feat.SIGNAL_NAMES) * 3
    assert {name for name, _ in scores.matrices} == set(feat.SIGNAL_NAMES) and "fund" in {n for n, _ in scores.matrices}
    prep = prepare_c1m(panel, funding_frames(panel), scores, scores_panel=inputs.panel)
    shipped = prep.__reduce__()[1][1]
    assert len(shipped) == N_MATRICES
    assert sum(m.nbytes for m in shipped.values()) == N_MATRICES * 60 * 12 * 8
    # 1,827 days by 300 coins of float64 for each of the 27 matrices (the figure the study module plans workers with).
    assert N_MATRICES * 1827 * 300 * 8 == 118_389_600


def test_prepare_refuses_scores_built_on_another_panel() -> None:
    panel = make_market(120, 20)
    funding = funding_frames(panel)
    scores = to_scores(panel, random_matrices(panel))
    assert prepare_c1m(panel, funding, scores, scores_panel=panel).scores is scores
    renamed = dataclasses.replace(panel, symbols=(*panel.symbols[:-1], panel.symbols[-1] + "X"))
    with pytest.raises(ValueError, match=r"symbols differ.*column 19"):
        prepare_c1m(panel, funding, scores, scores_panel=renamed)
    fewer = make_market(120, 19)
    with pytest.raises(ValueError, match=r"symbols differ.*19 symbols against 20"):
        prepare_c1m(panel, funding, scores, scores_panel=fewer)
    shifted = dataclasses.replace(panel, days=panel.days + book.DAY_MS)
    with pytest.raises(ValueError, match=r"days differ.*row 0"):
        prepare_c1m(panel, funding, scores, scores_panel=shifted)
    shorter = make_market(119, 20)
    with pytest.raises(ValueError, match=r"days differ.*119 days against 120"):
        prepare_c1m(panel, funding, scores, scores_panel=shorter)


# 2. The tie to X1


TIE_CASES = [
    # (L, direction, H, U, weights, delay)
    (1, "mom", 1, 30, "q5", 0),
    (1, "rev", 7, 100, "rk", 0),
    (7, "mom", 7, 30, "q5", 0),
    (7, "mom", 7, 100, "rk", 1),
    (7, "rev", 1, 30, "rk", 0),
    (7, "rev", 7, 30, "q5", 1),
    (1, "mom", 7, 100, "q5", 1),
    (7, "mom", 1, 100, "q5", 0),
]


@pytest.mark.parametrize(("L", "direction", "H", "U", "weights", "delay"), TIE_CASES)
def test_a_book_cell_equals_the_x1_cell_with_the_same_score(
    monkeypatch: pytest.MonkeyPatch, L: int, direction: str, H: int, U: int, weights: str, delay: int
) -> None:
    """The `doi` carrier has Lc = L and S = 0 like `ret`, so with the `ret` score as the `doi` matrix the two engines
    must give the same series and figures.

    # CHOICE: the rng is matched, not worked around. The two ids differ by design, so the X1 call runs with
    # `book.cell_rng` patched to answer the generator of the C1m id for the X1 id of this cell. Then every field,
    # `p` and `null_draws` included, is compared except `cell_id` and `cell`.
    """
    panel = make_market(150, 40, seed=3, gap_prob=0.01)
    funding = funding_frames(panel)
    x1_prep = x1_cells.prepare_panel(panel, funding)
    matrices = random_matrices(panel)
    matrices[("doi", L)] = x1_prep.score("ret", L, 0)
    prep = prepare_c1m(panel, funding, to_scores(panel, matrices), scores_panel=panel)
    line = cell("doi", L, direction, H, U, weights, delay)
    x1_cell = book.Cell("ret", L, 0, direction, H, U, weights, delay)
    signs, blocks = signs_for(prep)
    mine = score_book_cell(
        prep, line, module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks, draws=DRAWS, start=None
    )
    original = book.cell_rng
    ids = {book.cell_id(x1_cell): decl.line_id(line)}
    monkeypatch.setattr(book, "cell_rng", lambda seed, key: original(seed, ids.get(key, key)))
    theirs = x1_cells.score_cell(
        x1_prep, x1_cell, module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks, draws=DRAWS
    )
    assert mine.status == theirs.status == x1_cells.STATUS_OK
    assert mine.cell_id == decl.line_id(line) and theirs.cell_id == book.cell_id(x1_cell)
    assert mine.cell == decl.carrier(line) and mine.cell.signal == "placebo"
    assert_same_result(mine, theirs, skip=("cell_id", "cell"))
    assert (mine.sign_t is None) == (delay == 1)


def test_the_unpatched_x1_call_differs_in_its_null_only_and_p_is_the_c1m_key() -> None:
    """The route without the patch: everything but `null_draws` and `p` equals X1's, and `p` is recomputed from the
    tested series with the generator of the C1m key."""
    panel = make_market(150, 40, seed=3)
    funding = funding_frames(panel)
    x1_prep = x1_cells.prepare_panel(panel, funding)
    matrices = random_matrices(panel)
    matrices[("doi", 7)] = x1_prep.score("ret", 7, 0)
    prep = prepare_c1m(panel, funding, to_scores(panel, matrices), scores_panel=panel)
    line = cell("doi", 7, "mom", 7, 30, "q5", 0)
    signs, blocks = signs_for(prep)
    mine = score(prep, line)
    theirs = x1_cells.score_cell(
        x1_prep,
        book.Cell("ret", 7, 0, "mom", 7, 30, "q5", 0),
        module_seed=MODULE_SEED,
        sign_signs=signs,
        sign_blocks=blocks,
        draws=DRAWS,
    )
    assert_same_result(mine, theirs, skip=("cell_id", "cell", "null_draws", "p"))
    assert not np.array_equal(mine.null_draws, theirs.null_draws)
    indices = book.bootstrap_indices(
        len(mine.tested_net), DRAWS, book.cell_rng(MODULE_SEED, decl.line_id(line)), mean_block=MEAN_BLOCK
    )
    p, observed = book.bootstrap_p(mine.tested_net, indices)
    assert mine.p == p
    assert mine.observed == observed == book.t_stat(mine.tested_net)
    assert np.array_equal(mine.null_draws, book.t_stat_rows((mine.tested_net - mine.tested_net.mean())[indices]))


DOUBLE_TIE_CASES = [
    # (signal, L, direction, H, U, weights, delay)
    ("fdelta", 1, "mom", 1, 30, "q5", 0),
    ("fdelta", 7, "rev", 7, 100, "rk", 1),
    ("fdelta", 30, "mom", 7, 30, "q5", 0),
    ("bchg", 1, "rev", 28, 100, "rk", 0),
    ("bchg", 7, "mom", 7, 30, "q5", 1),
    ("bchg", 30, "rev", 1, 100, "rk", 1),
]


@pytest.mark.parametrize(("signal", "L", "direction", "H", "U", "weights", "delay"), DOUBLE_TIE_CASES)
def test_a_double_window_book_cell_equals_the_x1_ret_cell_at_twice_the_window(
    monkeypatch: pytest.MonkeyPatch, signal: str, L: int, direction: str, H: int, U: int, weights: str, delay: int
) -> None:
    """`fdelta` and `bchg` at L carry Lc = 2L, S = 0. Fed X1's `ret` score at 2L as the C1m matrix, the line must equal
    X1's `ret` cell at L = 2L, S = 0 in every field, `p` and `null_draws` included (the rng matched as in the `doi`
    tie), and the twin books are those of D14: three for L 1 and 7, one for L 30 (the one-lag branch)."""
    panel = make_market(200, 40, seed=3, gap_prob=0.01)
    funding = funding_frames(panel)
    x1_prep = x1_cells.prepare_panel(panel, funding)
    lc = 2 * L
    matrices = random_matrices(panel)
    matrices[(signal, L)] = x1_prep.score("ret", lc, 0)
    prep = prepare_c1m(panel, funding, to_scores(panel, matrices), scores_panel=panel)
    line = cell(signal, L, direction, H, U, weights, delay)
    x1_cell = book.Cell("ret", lc, 0, direction, H, U, weights, delay)
    assert decl.carrier(line).L == lc
    assert book.stale_lags(decl.carrier(line)) == book.stale_lags(x1_cell) == decl.stale_lag_values(line)
    signs, blocks = signs_for(prep)
    mine = score_book_cell(
        prep, line, module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks, draws=DRAWS, start=None
    )
    original = book.cell_rng
    ids = {book.cell_id(x1_cell): decl.line_id(line)}
    monkeypatch.setattr(book, "cell_rng", lambda seed, key: original(seed, ids.get(key, key)))
    theirs = x1_cells.score_cell(
        x1_prep, x1_cell, module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks, draws=DRAWS
    )
    assert mine.status == theirs.status == x1_cells.STATUS_OK
    assert len(mine.twin_raw_t) == len(theirs.twin_raw_t) == (1 if L == 30 else 3)
    assert mine.cell.signal == "placebo" and mine.cell.L == lc and mine.cell_id == decl.line_id(line)
    assert_same_result(mine, theirs, skip=("cell_id", "cell"))
    assert (mine.sign_t is None) == (delay == 1)


# 3. Identity, the rng key and independence


def test_two_signals_with_equal_matrices_differ_in_their_null_only() -> None:
    panel = make_market(150, 40, seed=4)
    matrices = random_matrices(panel)
    matrices[("oipx", 7)] = matrices[("doi", 7)].copy()
    prep = prepare_c1m(panel, funding_frames(panel), to_scores(panel, matrices), scores_panel=panel)
    a = score(prep, cell("doi"))
    b = score(prep, cell("oipx"))
    assert a.cell_id == "c1m-doi-L7-mom-H7-U30-q5-d0" and b.cell_id == "c1m-oipx-L7-mom-H7-U30-q5-d0"
    assert a.status == b.status == x1_cells.STATUS_OK
    assert_same_result(a, b, skip=("cell_id", "null_draws", "p"))
    assert not np.array_equal(a.null_draws, b.null_draws)


def test_the_result_does_not_depend_on_the_other_cells_scored() -> None:
    """One process, one `prep`: a line scored alone by `score_all` equals the same line scored among other lines, and
    no score matrix of `prep` is changed by either run (the one state the runs share)."""
    prep = make_prep(150, 40, seed=5)
    snapshot = {key: matrix.copy() for key, matrix in prep.scores.matrices.items()}
    line = cell("lsrTop", 1, "rev", 7, 100, "rk")
    others = [cell("taker"), cell("fdelta", 1, "mom", 1), cell("basis", 30, "mom", 28, 100, "rk", 1), line]
    (alone,) = run_all(prep, [line], (), 1)
    crowd = run_all(prep, others, ("c1m-eqw-H7-U30",), 1)
    assert_same_result(alone, crowd[3])
    assert_same_result(alone, score(prep, line))
    for key, matrix in snapshot.items():
        assert np.array_equal(prep.scores.matrices[key], matrix, equal_nan=True), key


def test_a_delay_one_line_can_start_on_the_day_of_its_delay_zero_line() -> None:
    prep = make_prep(150, 40, seed=5)
    zero = score(prep, cell("doi", 7, "mom", 7, 30, "q5", 0))
    own = score(prep, cell("doi", 7, "mom", 7, 30, "q5", 1))
    forced = score(prep, cell("doi", 7, "mom", 7, 30, "q5", 1), start=zero.start)
    assert own.start >= zero.start
    assert forced.start == zero.start and forced.n_days == zero.n_days
    assert zero.sign_t is not None and forced.sign_t is None


# 4. The stale-score twin


def test_a_double_window_signal_uses_the_lags_of_d14_and_one_lag_at_l_30() -> None:
    prep = make_prep(150, 40, seed=6)
    short = cell("fdelta", 1, "mom", 1, 30, "q5", 0)
    assert book.stale_lags(decl.carrier(short)) == (3 + 1, 5 + 1, 7 + 1)
    assert decl.stale_lag_values(short) == (4, 6, 8)
    assert len(score(prep, short).twin_raw_t) == 3
    delayed = dataclasses.replace(short, delay=1)
    assert book.stale_lags(decl.carrier(delayed)) == (3 + 1 + 1, 5 + 1 + 1, 7 + 1 + 1)
    assert len(score(prep, delayed).twin_raw_t) == 3
    long = cell("fdelta", 30, "mom", 1, 30, "q5", 0)
    assert book.stale_lags(decl.carrier(long)) == (61 + 1,)
    assert decl.stale_lag_values(long) == (62,)
    long_result = score(prep, long)
    assert long_result.status == x1_cells.STATUS_OK and len(long_result.twin_raw_t) == 1
    assert long_result.start >= 62


def test_a_single_window_signal_has_three_lags_at_every_window() -> None:
    prep = make_prep(150, 40, seed=6)
    for signal, length, lags in (("doi", 1, (2, 3, 4)), ("doi", 7, (8, 15, 22)), ("taker", 30, (31, 61, 91))):
        line = cell(signal, length, "mom", 7, 30, "q5", 0)
        assert book.stale_lags(decl.carrier(line)) == tuple(k + 7 for k in lags)
        assert decl.stale_lag_values(line) == tuple(k + 7 for k in lags)
    assert len(score(prep, cell("doi", 7)).twin_raw_t) == 3


# 5. rev is the mirror of mom


def test_rev_is_the_mirror_of_mom_as_x1_defines_it() -> None:
    prep = make_prep(150, 40, seed=7)
    mom = score(prep, cell("bchg", 1, "mom", 7, 100, "rk"))
    rev = score(prep, cell("bchg", 1, "rev", 7, 100, "rk"))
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


def test_a_hand_made_score_gives_the_hand_made_book() -> None:
    """A hand panel: coin j has the constant daily log return `0.01 * z_j` with z rising from -1 to 1 along the
    columns, and the score is z_j on every day. Momentum is then long the high-z coins, which rise, and short the
    low-z coins, which fall, so its gross is positive on every invested day, both of its legs earn, and reversal is its
    exact mirror. The score is constant in time, so the stale twin holds the same book and the tested gross is zero."""
    base = make_market(150, 40, seed=8)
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
    matrices[("doi", 7)] = top
    prep = prepare_c1m(panel, funding_frames(panel), to_scores(panel, matrices), scores_panel=panel)
    mom = score(prep, cell("doi", 7, "mom", 1, 100, "q5"))
    rev = score(prep, cell("doi", 7, "rev", 1, 100, "q5"))
    assert mom.status == rev.status == x1_cells.STATUS_OK
    invested = mom.held_per_day > 0
    assert invested.any() and (mom.gross[invested] > 0.0).all() and (rev.gross[invested] < 0.0).all()
    assert mom.long_gross > 0.0 and mom.short_gross > 0.0
    assert rev.long_gross < 0.0 and rev.short_gross < 0.0
    assert np.array_equal(rev.gross, -mom.gross)
    assert rev.long_gross == -mom.short_gross and rev.short_gross == -mom.long_gross
    assert np.allclose(mom.tested_gross, 0.0, atol=1e-12) and np.allclose(rev.tested_gross, 0.0, atol=1e-12)


# 6. No figure


def test_a_cell_with_too_few_days_has_no_figure_and_no_exception() -> None:
    prep = make_prep(40, 30, seed=10)
    result = score(prep, cell("fdelta", 7, "mom", 7, 30, "q5"))
    assert result.status == x1_cells.STATUS_NO_FIGURE
    assert result.n_days < book.MIN_STAT_DAYS
    assert result.cell_id == decl.line_id(cell("fdelta", 7, "mom", 7, 30, "q5"))
    assert result.cell == decl.carrier(cell("fdelta", 7, "mom", 7, 30, "q5"))
    assert result.p is None and result.observed is None and result.null_draws is None and result.sign_t is None


def test_a_cell_with_every_score_missing_has_no_figure() -> None:
    panel = make_market(150, 40, seed=11)
    matrices = random_matrices(panel)
    matrices[("doi", 7)] = np.full(panel.open.shape, np.nan)
    prep = prepare_c1m(panel, funding_frames(panel), to_scores(panel, matrices), scores_panel=panel)
    result = score(prep, cell("doi", 7))
    assert result.status == x1_cells.STATUS_NO_FIGURE
    assert result.n_days == 0 and result.start is None and result.net is None


def test_bad_arguments_are_refused() -> None:
    prep = make_prep(120, 20, seed=12)
    signs, blocks = signs_for(prep)
    for draws in (0, -1, True, 2.5):
        with pytest.raises(ValueError, match="draws"):
            score_book_cell(
                prep,
                cell(),
                module_seed=MODULE_SEED,
                sign_signs=signs,
                sign_blocks=blocks,
                draws=draws,  # type: ignore[arg-type]
            )
    with pytest.raises(ValueError, match="sign_blocks"):
        score_book_cell(prep, cell(), module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks[:-1], draws=5)
    with pytest.raises(ValueError, match="2-D"):
        score_book_cell(prep, cell(), module_seed=MODULE_SEED, sign_signs=signs[0], sign_blocks=blocks, draws=5)
    with pytest.raises(ValueError, match="outside"):
        score_book_cell(prep, cell(), module_seed=MODULE_SEED, sign_signs=signs[:, :2], sign_blocks=blocks, draws=5)
    with pytest.raises(ValueError, match="not computed"):
        bare = C1mPrepared(base=prep.base, scores=Scores(MappingProxyType({}), np.zeros(20, dtype=np.int64)))
        score_book_cell(bare, cell(), module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks, draws=5)


# 7. Controls


@pytest.mark.parametrize("ident", [i for i in decl.control_ids() if i.startswith("c1m-eqw-")])
def test_an_equal_weight_control_equals_the_x1_control_of_the_same_hold_and_universe(ident: str) -> None:
    prep = make_prep(150, 40, seed=13, gap_prob=0.01)
    h_part, u_part = ident[len("c1m-eqw-") :].split("-")
    mine = score_control(prep, ident)
    theirs = x1_cells.score_control(prep.base, f"x1-ew-{h_part}-{u_part}")
    assert isinstance(mine, ControlResult) and mine.control_id == ident
    assert mine.status == x1_cells.STATUS_OK
    assert_same_result(mine, theirs, skip=("control_id",))


def test_an_equal_weight_control_is_a_hand_made_book() -> None:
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
    mine = score_control(prep, "c1m-eqw-H7-U30")
    assert mine.start == hand.start
    assert np.array_equal(mine.gross, hand.gross) and np.array_equal(mine.net, hand.net)
    assert np.array_equal(mine.cost, hand.cost) and np.array_equal(mine.funding, hand.funding)


def test_the_flat_baseline_is_zeros() -> None:
    prep = make_prep(120, 20, seed=14)
    flat = score_control(prep, "c1m-baseline-flat")
    assert flat.control_id == "c1m-baseline-flat" and flat.status == x1_cells.STATUS_OK
    assert flat.n_days == len(prep.panel.days) and flat.start == 0
    for name in ("gross", "cost", "funding", "net_ex_funding", "net"):
        assert not getattr(flat, name).any(), name
    assert flat.gross_sum == 0.0 and flat.net_sum == 0.0 and flat.raw_t is None


def test_the_single_coin_baseline_belongs_to_the_other_part() -> None:
    prep = make_prep(120, 20, seed=14)
    with pytest.raises(ValueError, match="single-coin"):
        score_control(prep, "c1m1-baseline")
    for bad in ("x1-ew-H7-U30", "c1m-eqw-H7-U50", "c1m-eqw-H2-U30", "nonsense"):
        with pytest.raises(ValueError, match="unknown"):
            score_control(prep, bad)


def test_the_book_controls_are_the_seven_of_the_declaration_without_the_single_coin_baseline() -> None:
    assert len(BOOK_CONTROL_IDS) == 7
    assert set(BOOK_CONTROL_IDS) == set(decl.control_ids()) - {decl.SINGLE_BASELINE_ID}
    assert BOOK_CONTROL_IDS[-1] == decl.BASELINE_FLAT_ID


# 8. The copies of X1's helpers are tied to the originals


def test_the_copied_figure_helpers_equal_the_originals() -> None:
    for value in (0.5, -3.0, float("nan"), 0.0):
        assert c1m_none_if_nan(value) == x1_cells._none_if_nan(value)
    assert c1m_none_if_nan(float("nan")) is None and x1_cells._none_if_nan(float("nan")) is None
    for part, whole in ((1.0, 2.0), (1.0, 0.0), (float("nan"), 1.0), (1.0, float("inf")), (-2.0, 4.0), (0.0, 3.0)):
        assert c1m_share(part, whole) == x1_cells._share(part, whole)
    days = (synth.PANEL_START_DAY + np.arange(900, dtype=np.int64)) * book.DAY_MS
    rng = np.random.default_rng(2)
    gross, net = rng.standard_normal(900), rng.standard_normal(900)
    assert c1m_year_figures(days, gross, net) == x1_cells._year_figures(days, gross, net)
    assert len(c1m_year_figures(days, gross, net)) >= 3


def test_the_copied_book_builders_equal_the_originals() -> None:
    panel = make_market(150, 40, seed=15, gap_prob=0.01)
    funding = funding_frames(panel)
    x1_prep = x1_cells.prepare_panel(panel, funding)
    for length, direction, H, U, weights, delay in TIE_CASES[:5]:
        x1_cell = book.Cell("ret", length, 0, direction, H, U, weights, delay)
        score_x1, book_x1, twins_x1 = x1_cells._cell_books(x1_prep, x1_cell)
        score_mine, book_mine, twins_mine = c1m_cell_books(x1_prep, x1_prep.score("ret", length, 0), x1_cell)
        assert np.array_equal(score_x1, score_mine, equal_nan=True)
        for a, b in zip((book_x1, *twins_x1), (book_mine, *twins_mine), strict=True):
            for f in dataclasses.fields(book.Book):
                assert same_value(getattr(a, f.name), getattr(b, f.name)), f.name
        start = book_x1.first_invested
        assert start is not None
        for cost in (x1_prep.cost25, x1_prep.cost10):
            assert np.array_equal(
                x1_cells._cost_series_at(x1_prep, score_x1, x1_cell, cost, start),
                c1m_cost_series_at(x1_prep, score_mine, x1_cell, cost, start),
            )


def test_the_task_plan_pairs_the_same_lines_as_x1() -> None:
    lines = [
        cell("doi", 7, "mom", 7, 30, "q5", 1),
        cell("doi", 7, "rev", 1, 100, "rk", 0),
        cell("doi", 1, "mom", 1, 30, "q5", 0),
        cell("doi", 7, "mom", 7, 30, "q5", 0),
        cell("doi", 1, "rev", 7, 30, "rk", 1),
        cell("doi", 1, "mom", 1, 30, "q5", 1),
        cell("doi", 7, "rev", 1, 100, "rk", 1),
    ]
    x1_lines = [book.Cell("ret", c.L, 0, c.direction, c.H, c.U, c.weights, c.delay) for c in lines]
    controls = ("c1m-eqw-H7-U30", "c1m-baseline-flat")
    mine = plan_tasks(lines, controls)
    theirs = x1_cells._plan_tasks(x1_lines, ("x1-ew-H7-U30", "x1-baseline-flat"))
    assert sorted(tuple(index for index, _ in task) for task in mine) == sorted(
        tuple(index for index, _ in task) for task in theirs
    )
    assert [task[0][0] for task in mine[-2:]] == [7, 8]
    paired = [tuple(i for i, _ in task) for task in mine if len(task) == 2]
    assert sorted(paired) == [(1, 6), (2, 5), (3, 0)]


def test_a_delay_one_line_without_a_partner_is_a_task_of_its_own_and_a_partner_is_used_once() -> None:
    one = cell("doi", 1, "mom", 1, 30, "q5", 1)
    zero = dataclasses.replace(one, delay=0)
    tasks = plan_tasks([one, one, zero], ())
    assert sorted(tuple(i for i, _ in task) for task in tasks) == [(1,), (2, 0)]
    assert plan_tasks([one], ()) == [((0, one),)]


# 9. The task plan of the real grid


def test_the_task_plan_of_the_real_grid_covers_every_line_and_control_once_in_order() -> None:
    book_cells = decl.expand_book_cells()
    lines = [*book_cells, *(dataclasses.replace(c, delay=1) for c in book_cells)]
    assert len(lines) == 1152
    controls = BOOK_CONTROL_IDS
    tasks = plan_tasks(lines, controls)
    assert len(tasks) == 576 + 7
    seen = [index for task in tasks for index, _ in task]
    assert sorted(seen) == list(range(1152 + 7))
    line_tasks, control_tasks = tasks[:576], tasks[576:]
    for task in line_tasks:
        assert len(task) == 2
        (zero_index, zero), (one_index, one) = task
        assert zero.delay == 0 and one.delay == 1 and one_index == zero_index + 576
        assert dataclasses.replace(one, delay=0) == zero
    assert [(task[0][1].signal, task[0][1].L) for task in line_tasks] == sorted(
        (task[0][1].signal, task[0][1].L) for task in line_tasks
    )
    assert [task[0][1] for task in control_tasks] == list(controls)
    assert [task[0][0] for task in control_tasks] == list(range(1152, 1159))
    assert all(len(task) == 1 for task in control_tasks)


# 10. The whole run


def eight_items() -> tuple[list[decl.C1mCell], tuple[str, ...]]:
    a = cell("fdelta", 1, "mom", 1, 30, "q5", 0)
    d = cell("lsrTop", 1, "mom", 7, 100, "q5", 0)
    lines = [
        a,
        dataclasses.replace(a, delay=1),
        cell("doi", 7, "rev", 7, 30, "rk", 0),
        d,
        dataclasses.replace(d, delay=1),
        cell("taker", 7, "mom", 1, 30, "rk", 1),
    ]
    return lines, ("c1m-eqw-H7-U30", "c1m-baseline-flat")


def run_all(prep: C1mPrepared, lines: list[decl.C1mCell], controls: tuple[str, ...], workers: int) -> list[Any]:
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


def test_score_all_gives_the_same_results_for_one_and_two_workers_and_alone() -> None:
    lines, controls = eight_items()
    one = run_all(make_prep(150, 40, seed=16, gap_prob=0.01), lines, controls, 1)
    two = run_all(make_prep(150, 40, seed=16, gap_prob=0.01), lines, controls, 2)
    assert len(one) == len(two) == 8
    assert all(isinstance(r, CellResult) for r in one[:6]) and all(isinstance(r, ControlResult) for r in one[6:])
    assert [r.cell_id for r in one[:6]] == [decl.line_id(c) for c in lines]
    assert [r.control_id for r in one[6:]] == list(controls)
    assert sum(r.status == x1_cells.STATUS_OK for r in one) >= 6
    for a, b in zip(one, two, strict=True):
        assert_same_result(a, b)
    # A delay-1 line starts on the first day of its delay-0 line, and a line scored alone equals its place in the run.
    assert one[1].start == one[0].start and one[4].start == one[3].start
    prep = make_prep(150, 40, seed=16, gap_prob=0.01)
    for position in (0, 2, 3):
        assert_same_result(score(prep, lines[position]), one[position])
    assert_same_result(score_control(prep, controls[0]), one[6])
    assert_same_result(score_control(prep, controls[1]), one[7])


def test_score_all_refuses_a_single_coin_line_before_any_worker_starts() -> None:
    prep = make_prep(120, 20, seed=17)
    lines, controls = eight_items()
    single = decl.C1mSingleCell("doi", 7, decl.LEVELS[0], "follow", 0)
    for workers in (1, 2):
        with pytest.raises(ValueError, match=r"lines\[2\].*C1mSingleCell.*single-coin"):
            run_all(prep, [*lines[:2], single, *lines[2:]], controls, workers)


def test_score_all_refuses_bad_worker_counts_and_the_single_coin_baseline() -> None:
    prep = make_prep(120, 20, seed=17)
    lines, controls = eight_items()
    for bad in (0, 7, True, 1.5):
        with pytest.raises(ValueError, match="workers"):
            run_all(prep, lines, controls, bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="single-coin"):
        run_all(prep, lines[:1], ("c1m1-baseline",), 1)
