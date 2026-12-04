"""Tests for sandbox.x1_cells: one scored line, the controls, the sign draws, the workers and the causal wrapper.

Synthetic data only: panels drawn here, and the panels of `sandbox.synth` for the causal frame. No file under `data/`,
no pull, no network.
"""

from __future__ import annotations

import builtins
import dataclasses
import os
import pickle  # a round trip of this test's own object, never untrusted data
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from r4.stats import p_value
from sandbox import book, causality, synth, x1_cells
from sandbox import x1_declaration as decl
from sandbox.x1_cells import CellResult, ControlResult, Prepared
from sandbox.x1_universe import universe_from_frames

MODULE_SEED = 31_415
SIGN_SEED = 27_182
DRAWS = 100
SIGN_DRAWS = 100


# Synthetic markets


def make_market(
    n_days: int = 260,
    n_coins: int = 30,
    *,
    phi: float = 0.0,
    seed: int = 1,
    gap_prob: float = 0.0,
    late: dict[int, int] | None = None,
) -> book.Panel:
    """A panel of `n_coins` coins whose daily log return is an AR(1) with coefficient `phi` and sd 0.02.

    `late` maps a coin index to its first day. `gap_prob` is the chance that a bar of a coin other than BTC is absent.
    The quote volume is the price times a size and a noise, so that ranks follow volume.
    """
    rng = np.random.default_rng(seed)
    z = rng.standard_normal((n_days, n_coins)) * 0.02
    lr = np.empty_like(z)
    lr[0] = z[0]
    for d in range(1, n_days):
        lr[d] = phi * lr[d - 1] + z[d]
    close = np.exp(np.cumsum(lr, axis=0))
    opens = np.vstack([np.ones((1, n_coins)), close[:-1]])
    top = np.maximum(opens, close) * (1.0 + np.abs(rng.normal(0.0, 0.01, (n_days, n_coins))))
    bottom = np.minimum(opens, close) * (1.0 - np.abs(rng.normal(0.0, 0.01, (n_days, n_coins))))
    size = np.exp(1.5 * rng.standard_normal(n_coins))
    quote = close * size[None, :] * np.exp(0.5 * rng.standard_normal((n_days, n_coins)))
    present = np.ones((n_days, n_coins), dtype=bool)
    for coin, first in (late or {}).items():
        present[:first, coin] = False
    if gap_prob > 0.0:
        present &= ~(rng.random((n_days, n_coins)) < gap_prob)
        present[:, 0] = True if not late or 0 not in late else present[:, 0]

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


def make_prep(**kwargs: Any) -> Prepared:
    panel = make_market(**kwargs)
    return x1_cells.prepare_panel(panel, funding_frames(panel))


def signs_for(prep: Prepared) -> tuple[np.ndarray, np.ndarray]:
    return x1_cells.sign_matrix(prep.panel.days, SIGN_SEED, SIGN_DRAWS)


def score(prep: Prepared, cell: book.Cell, draws: int = DRAWS) -> CellResult:
    signs, blocks = signs_for(prep)
    return x1_cells.score_cell(prep, cell, module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks, draws=draws)


def q5(signal: str = "ret", L: int = 3, S: int = 0, direction: str = "mom", H: int = 1, U: int = 30, delay: int = 0):
    return book.Cell(signal, L, S, direction, H, U, "q5", delay)


def hand_series(prep: Prepared, cell: book.Cell, start: int | None = None) -> tuple[book.Series, float, float]:
    """The series, the observed t and the registered p of a `ret` cell from the book functions alone."""
    panel = prep.panel
    returns, last_bar = book.daily_returns(panel)
    rank = book.decision_ranks(panel)
    cost = book.cost_of_side(panel, rank)
    funding = funding_frames(panel)
    rate_open, rate_intraday = book.funding_arrays(panel, funding)
    sig = book.signal(panel, cell.signal, cell.L, cell.S)
    cell_book, twins = book.twin_books(panel, returns, last_bar, sig, rank, cost, rate_open, rate_intraday, cell=cell)
    series = book.build_series(cell_book, twins, start=start)
    indices = book.bootstrap_indices(
        len(series.tested_net), DRAWS, book.cell_rng(MODULE_SEED, book.cell_id(cell)), mean_block=5.0
    )
    p, observed = book.bootstrap_p(series.tested_net, indices)
    assert observed == book.t_stat(series.tested_net)
    return series, float(observed), float(p)


def same_value(a: Any, b: Any) -> bool:
    if isinstance(a, np.ndarray) or isinstance(b, np.ndarray):
        return isinstance(a, np.ndarray) and isinstance(b, np.ndarray) and np.array_equal(a, b, equal_nan=True)
    return bool(a == b)


def assert_same_result(a: Any, b: Any) -> None:
    assert type(a) is type(b)
    for f in dataclasses.fields(a):
        assert same_value(getattr(a, f.name), getattr(b, f.name)), f.name


# 1. Prepared


def test_prepare_holds_what_the_book_functions_return() -> None:
    panel = make_market()
    funding = funding_frames(panel)
    prep = x1_cells.prepare_panel(panel, funding)
    returns, last_bar = book.daily_returns(panel)
    rank = book.decision_ranks(panel)
    assert prep.panel is panel
    assert np.array_equal(prep.R, returns, equal_nan=True)
    assert np.array_equal(prep.last_bar, last_bar)
    assert np.array_equal(prep.rank, rank, equal_nan=True)
    for name, tail in (("cost50", 50.0), ("cost25", 25.0), ("cost10", 10.0)):
        assert np.array_equal(getattr(prep, name), book.cost_of_side(panel, rank, tail_bps=tail))
    rate_open, rate_intraday = book.funding_arrays(panel, funding)
    assert np.array_equal(prep.rate_open, rate_open)
    assert np.array_equal(prep.rate_intraday, rate_intraday)
    assert np.array_equal(prep.residuals, book.residual_returns(panel), equal_nan=True)
    assert prep.first_day == int(panel.days[0])
    assert prep.last_day == int(panel.days[-1])
    assert prep.scores == {}


def test_prepare_takes_the_panel_and_funding_of_a_universe() -> None:
    panel = make_market(n_days=120, n_coins=14, gap_prob=0.02)
    bars: dict[str, pd.DataFrame] = {}
    for j, symbol in enumerate(panel.symbols):
        have = book.has_bar(panel)[:, j]
        bars[symbol] = pd.DataFrame(
            {
                "openTime": panel.days[have],
                "open": panel.open[have, j],
                "high": panel.high[have, j],
                "low": panel.low[have, j],
                "close": panel.close[have, j],
                "volume": panel.volume[have, j],
                "quoteVolume": panel.quote_volume[have, j],
            }
        )
    universe = universe_from_frames(bars, funding_frames(panel), classes_sha256="a" * 64, exchange_info_sha256="b" * 64)
    prep = x1_cells.prepare(universe)
    direct = x1_cells.prepare_panel(universe.panel, universe.funding)
    for f in dataclasses.fields(Prepared):
        if f.name not in ("panel", "scores"):
            assert np.array_equal(getattr(prep, f.name), getattr(direct, f.name), equal_nan=True), f.name
    assert prep.first_day == int(universe.panel.days[0])


def test_prepared_is_picklable_and_keeps_its_arrays() -> None:
    prep = make_prep(n_days=120, n_coins=14)
    prep.score("ret", 3, 0)
    again = pickle.loads(pickle.dumps(prep))
    for f in dataclasses.fields(Prepared):
        if f.name == "panel":
            assert again.panel.symbols == prep.panel.symbols and np.array_equal(again.panel.days, prep.panel.days)
            for name in ("open", "high", "low", "close", "volume", "quote_volume"):
                assert np.array_equal(getattr(again.panel, name), getattr(prep.panel, name), equal_nan=True), name
        elif f.name == "scores":
            assert set(again.scores) == set(prep.scores)
        else:
            assert np.array_equal(getattr(again, f.name), getattr(prep, f.name), equal_nan=True), f.name
    assert again.first_day == prep.first_day and again.last_day == prep.last_day


def test_the_score_cache_is_lazy_keyed_and_gets_the_residuals_once(monkeypatch: pytest.MonkeyPatch) -> None:
    prep = make_prep(n_days=120, n_coins=14)
    seen: list[tuple[str, int, int, Any]] = []
    real = book.signal

    def spy(panel: book.Panel, kind: str, L: int, S: int, **kw: Any) -> np.ndarray:
        seen.append((kind, L, S, kw.get("residuals")))
        return real(panel, kind, L, S, **kw)

    monkeypatch.setattr(book, "signal", spy)
    first = prep.score("res", 3, 1)
    assert prep.score("res", 3, 1) is first
    prep.score("ret", 3, 1)
    prep.score("ret", 3, 0)
    assert [(k, L, S) for k, L, S, _ in seen] == [("res", 3, 1), ("ret", 3, 1), ("ret", 3, 0)]
    assert seen[0][3] is prep.residuals
    assert seen[1][3] is None and seen[2][3] is None
    assert set(prep.scores) == {("res", 3, 1), ("ret", 3, 1), ("ret", 3, 0)}
    with pytest.raises(ValueError):
        prep.score("placebo", 3, 0)


# 2. score_cell


def test_score_cell_equals_a_hand_call_of_the_book_functions() -> None:
    panel = make_market(n_days=300, n_coins=30, phi=0.1, seed=3)
    funding = funding_frames(panel)
    prep = x1_cells.prepare_panel(panel, funding)
    cell = q5("ret", 3, 1, "mom", 7, 30)
    got = score(prep, cell)

    returns, last_bar = book.daily_returns(panel)
    rank = book.decision_ranks(panel)
    cost = book.cost_of_side(panel, rank)
    rate_open, rate_intraday = book.funding_arrays(panel, funding)
    sig = book.signal(panel, "ret", 3, 1)
    cell_book, twins = book.twin_books(panel, returns, last_bar, sig, rank, cost, rate_open, rate_intraday, cell=cell)
    series = book.build_series(cell_book, twins)
    rng = book.cell_rng(MODULE_SEED, book.cell_id(cell))
    indices = book.bootstrap_indices(len(series.tested_net), DRAWS, rng, mean_block=5.0)
    p, observed = book.bootstrap_p(series.tested_net, indices)
    signs, _ = x1_cells.sign_matrix(panel.days, SIGN_SEED, SIGN_DRAWS)
    series_blocks = (book.sign_blocks(panel.days) - book.sign_blocks(panel.days)[0])[series.start :]
    p_sign = book.sign_flip_p(series.tested_gross, series.cost, series.tested_funding, series_blocks, signs)[0]

    assert got.status == x1_cells.STATUS_OK
    assert got.cell_id == book.cell_id(cell) and got.cell == cell
    assert got.start == series.start and got.n_days == len(series.gross)
    assert np.array_equal(got.days, panel.days[series.start :])
    for name in (
        "gross",
        "cost",
        "funding",
        "net_ex_funding",
        "net",
        "tested_gross",
        "tested_funding",
        "tested_net",
        "held_per_day",
    ):
        assert np.array_equal(getattr(got, name), getattr(series, name)), name
    assert got.observed == observed and got.p == p and got.p_sign == p_sign
    assert got.gross_sum == series.gross.sum() and got.net_sum == series.net.sum()
    assert got.raw_t == book.t_stat(series.net)
    assert got.net_ex_funding_sum == series.net_ex_funding.sum()
    assert len(got.twin_raw_t) == len(twins) == 3
    for t_value, twin in zip(got.twin_raw_t, twins, strict=True):
        assert t_value == book.t_stat(twin.gross[series.start :] - twin.funding[series.start :])


def test_the_null_draws_are_finite_and_p_value_gives_p_back_on_20_cells() -> None:
    prep = make_prep(n_days=300, n_coins=30, phi=0.1, seed=4, gap_prob=0.01)
    cells = [
        q5(signal, L, S, direction, H, U)
        for signal in ("ret", "res", "high")
        for (L, S, direction, H, U) in (
            (3, 0, "mom", 1, 30),
            (7, 1, "rev", 7, 30),
            (14, 0, "mom", 7, 50),
            (3, 1, "rev", 1, 30),
        )
    ] + [book.Cell("ret", 3, 0, "mom", 7, 30, "rk", 0), book.Cell("high", 7, 0, "rev", 1, 30, "rk", 0)]
    cells += [q5("ret", 1, 0, "mom", 1, 30, 1), q5("res", 3, 0, "mom", 7, 30, 1)]
    cells += [q5("ret", 7, 1, "mom", 1, 50), q5("high", 3, 1, "mom", 7, 30), q5("ret", 14, 1, "rev", 7, 30)]
    cells += [q5("res", 7, 0, "rev", 7, 30)]
    assert len(cells) == 20
    figures = 0
    for cell in cells:
        got = score(prep, cell)
        if got.status != x1_cells.STATUS_OK:
            continue
        figures += 1
        assert got.null_draws.dtype == np.float64 and got.null_draws.shape == (DRAWS,)
        assert np.isfinite(got.null_draws).all()
        assert p_value(got.observed, got.null_draws) == got.p
        assert 1.0 / (DRAWS + 1) <= got.p <= 1.0
    assert figures >= 15


def test_a_nan_resample_statistic_becomes_the_largest_float_and_keeps_p(monkeypatch: pytest.MonkeyPatch) -> None:
    prep = make_prep(n_days=260, n_coins=30, phi=0.1, seed=4)
    real = book.t_stat_rows

    def with_nans(X: np.ndarray) -> np.ndarray:
        out = real(X)
        out[::7] = np.nan
        return out

    monkeypatch.setattr(book, "t_stat_rows", with_nans)
    got = score(prep, q5("ret", 3, 0, "mom", 1, 30))
    assert got.status == x1_cells.STATUS_OK
    assert (got.null_draws == np.finfo(np.float64).max).sum() == len(range(0, DRAWS, 7))
    assert np.isfinite(got.null_draws).all()
    assert p_value(got.observed, got.null_draws) == got.p


def test_a_planted_effect_has_a_small_p_and_pure_noise_does_not() -> None:
    cell = q5("ret", 1, 0, "mom", 1, 30)
    planted = score(make_prep(n_days=600, n_coins=40, phi=0.3, seed=11), cell)
    noise = score(make_prep(n_days=600, n_coins=40, phi=0.0, seed=12), cell)
    assert planted.status == noise.status == x1_cells.STATUS_OK
    assert planted.p <= 3.0 / (DRAWS + 1)
    assert planted.p_sign <= 3.0 / (DRAWS + 1)
    assert planted.observed > 5.0
    assert noise.p > 0.02
    assert noise.observed < 3.0


def test_rev_is_the_mirror_of_mom() -> None:
    prep = make_prep(n_days=300, n_coins=70, phi=0.1, seed=6)
    mom = score(prep, q5("ret", 3, 1, "mom", 7, 100))
    rev = score(prep, q5("ret", 3, 1, "rev", 7, 100))
    assert mom.status == rev.status == x1_cells.STATUS_OK
    assert rev.start == mom.start and np.array_equal(rev.days, mom.days)
    assert np.array_equal(rev.gross, -mom.gross)
    assert np.array_equal(rev.funding, -mom.funding)
    assert np.array_equal(rev.cost, mom.cost)
    assert np.array_equal(rev.tested_gross, -mom.tested_gross)
    assert np.array_equal(rev.tested_funding, -mom.tested_funding)
    assert np.allclose(rev.tested_net, -mom.tested_gross + mom.tested_funding - mom.cost, rtol=0, atol=1e-15)
    assert np.array_equal(rev.held_per_day, mom.held_per_day)
    assert rev.gross_sum == -mom.gross_sum
    assert rev.long_gross == pytest.approx(-mom.short_gross, abs=1e-15)
    assert rev.short_gross == pytest.approx(-mom.long_gross, abs=1e-15)
    assert rev.turnover == mom.turnover and rev.mean_held == mom.mean_held and rev.exits == mom.exits
    _, hand_mom, _ = hand_series(prep, q5("ret", 3, 1, "mom", 7, 100))
    _, hand_rev, _ = hand_series(prep, q5("ret", 3, 1, "rev", 7, 100))
    assert mom.observed == hand_mom and rev.observed == hand_rev and rev.observed != mom.observed
    # The tail cost is the same for both directions and lies between zero and the study's cost.
    tail_cost = mom.gross_sum - mom.funding.sum() - mom.net_tail25
    assert 0.0 < tail_cost < mom.cost.sum()
    assert rev.net_tail25 == pytest.approx(-mom.gross_sum + mom.funding.sum() - tail_cost, abs=1e-12)


def test_the_delay_one_line_is_its_own_call() -> None:
    prep = make_prep(n_days=300, n_coins=30, phi=0.1, seed=7)
    cell0, cell1 = q5("ret", 3, 0, "mom", 7, 30, 0), q5("ret", 3, 0, "mom", 7, 30, 1)
    d0 = score(prep, cell0)
    d1 = score(prep, cell1)
    assert d0.cell_id != d1.cell_id and d0.cell_id.endswith("-d0") and d1.cell_id.endswith("-d1")
    assert d0.cell.delay == 0 and d1.cell.delay == 1
    assert not np.array_equal(d0.gross, d1.gross)
    assert d0.p != d1.p
    for got, cell in ((d0, cell0), (d1, cell1)):
        series, observed, p = hand_series(prep, cell)
        assert got.start == series.start and np.array_equal(got.gross, series.gross)
        assert np.array_equal(got.tested_net, series.tested_net)
        assert got.observed == observed and got.p == p


# F1: the delay-1 line is scored on the days of the delay-0 line


def pair_lines() -> list[book.Cell]:
    cells = [
        q5("ret", 3, 0, "mom", 7, 30),
        q5("ret", 3, 1, "rev", 1, 30),
        q5("high", 3, 1, "mom", 1, 30),
        q5("high", 7, 0, "mom", 7, 30),
        q5("ret", 7, 0, "rev", 7, 50),
    ]
    return [*cells, *(dataclasses.replace(c, delay=1) for c in cells)]


def run_all(prep: Prepared, lines: list[book.Cell], controls: tuple[str, ...], workers: int):
    return x1_cells.score_all(
        prep,
        lines,
        controls,
        module_seed=MODULE_SEED,
        sign_seed=SIGN_SEED,
        workers=workers,
        draws=DRAWS,
        sign_draws=SIGN_DRAWS,
    )


def test_a_delay_one_line_starts_on_the_day_of_its_delay_zero_line() -> None:
    prep = make_prep(n_days=300, n_coins=30, phi=0.1, seed=7, gap_prob=0.01)
    lines = pair_lines()
    results = run_all(prep, lines, (), 1)
    assert [r.cell_id for r in results] == [book.cell_id(c) for c in lines]
    differs = 0
    for k in range(5):
        d0, d1 = results[k], results[k + 5]
        assert d0.cell.delay == 0 and d1.cell.delay == 1
        assert d0.status == d1.status == x1_cells.STATUS_OK
        assert d1.start == d0.start and d1.n_days >= d0.n_days
        assert d1.n_days == d0.n_days  # both end on the last day of the panel
        assert np.array_equal(d1.days, d0.days)
        alone = score(prep, lines[k + 5])
        differs += alone.start != d0.start
        # The delay-0 line is a plain call, the delay-1 line is the plain call with the delay-0 start.
        assert_same_result(d0, score(prep, lines[k]))
        series, observed, p = hand_series(prep, lines[k + 5], start=d0.start)
        assert np.array_equal(d1.gross, series.gross) and np.array_equal(d1.tested_net, series.tested_net)
        assert d1.observed == observed and d1.p == p
        assert_same_result(d1, x1_cells.score_cell(
            prep, lines[k + 5], module_seed=MODULE_SEED, sign_signs=signs_for(prep)[0],
            sign_blocks=signs_for(prep)[1], draws=DRAWS, start=d0.start,
        ))  # fmt: skip
    # Without the pairing at least one delay-1 line would have started on a later day.
    assert differs >= 1


def test_score_all_keeps_the_input_order_and_ignores_the_worker_count_for_pairs() -> None:
    lines = pair_lines()
    order = np.random.default_rng(5).permutation(len(lines))
    shuffled = [lines[i] for i in order]
    controls = ("x1-ew-H7-U30", "x1-baseline-flat")
    one = run_all(make_prep(n_days=300, n_coins=30, phi=0.1, seed=7, gap_prob=0.01), shuffled, controls, 1)
    three = run_all(make_prep(n_days=300, n_coins=30, phi=0.1, seed=7, gap_prob=0.01), shuffled, controls, 3)
    assert [r.cell_id for r in one[:-2]] == [book.cell_id(c) for c in shuffled]
    assert [r.control_id for r in one[-2:]] == list(controls)
    assert len(one) == len(three) == 12
    for a, b in zip(one, three, strict=True):
        assert_same_result(a, b)
    for k, cell in enumerate(shuffled):
        if cell.delay == 1:
            partner = one[[book.cell_id(c) for c in shuffled].index(book.cell_id(dataclasses.replace(cell, delay=0)))]
            assert one[k].start == partner.start


def test_a_delay_one_line_without_a_delay_zero_figure_starts_on_its_own_day(monkeypatch: pytest.MonkeyPatch) -> None:
    prep = make_prep(n_days=260, n_coins=30, phi=0.1, seed=15)
    real = x1_cells.score_cell
    starts: dict[str, int | None] = {}

    def spy(prep_: Prepared, cell: book.Cell, **kw: Any) -> CellResult:
        starts[book.cell_id(cell)] = kw.get("start")
        if cell.delay == 0 and cell.signal == "ret" and cell.L == 3:
            return x1_cells._no_figure_cell(cell, 0)
        return real(prep_, cell, **kw)

    monkeypatch.setattr(x1_cells, "score_cell", spy)
    no_figure0 = q5("ret", 3, 0, "mom", 7, 30)
    with_figure0 = q5("ret", 7, 0, "mom", 7, 30)
    lone1 = q5("ret", 7, 1, "rev", 7, 30)  # its delay-0 line is not among the lines
    lines = [
        dataclasses.replace(no_figure0, delay=1),
        no_figure0,
        with_figure0,
        dataclasses.replace(with_figure0, delay=1),
        lone1,
    ]
    results = run_all(prep, lines, (), 1)
    assert starts[book.cell_id(dataclasses.replace(no_figure0, delay=1))] is None
    assert starts[book.cell_id(no_figure0)] is None and starts[book.cell_id(with_figure0)] is None
    assert starts[book.cell_id(lone1)] is None
    assert starts[book.cell_id(dataclasses.replace(with_figure0, delay=1))] == results[2].start is not None
    assert [r.cell_id for r in results] == [book.cell_id(c) for c in lines]


def test_a_cell_with_fewer_than_30_days_has_no_figure() -> None:
    cell = q5("ret", 3, 0, "mom", 1, 30)
    short = score(make_prep(n_days=45, n_coins=30, seed=2), cell)
    assert short.status == x1_cells.STATUS_NO_FIGURE and 0 < short.n_days < book.MIN_STAT_DAYS
    # With 20 days no month has closed, so no coin has a rank and no day is invested.
    never = score(make_prep(n_days=20, n_coins=30, seed=2), cell)
    assert never.status == x1_cells.STATUS_NO_FIGURE and never.n_days == 0
    for result in (short, never):
        assert result.cell == cell and result.cell_id == book.cell_id(cell)
        for f in dataclasses.fields(CellResult):
            if f.name not in ("cell_id", "cell", "status", "n_days"):
                assert getattr(result, f.name) is None, f.name


def test_the_series_figures_the_years_and_the_views_are_consistent() -> None:
    prep = make_prep(n_days=700, n_coins=60, phi=0.1, seed=8, gap_prob=0.01)
    cell = q5("ret", 3, 0, "mom", 7, 100)
    got = score(prep, cell)
    assert got.status == x1_cells.STATUS_OK
    assert [y.year for y in got.years] == [2020, 2021] and sum(y.n for y in got.years) == got.n_days
    assert sum(y.gross for y in got.years) == pytest.approx(got.gross_sum, abs=1e-12)
    assert sum(y.net for y in got.years) == pytest.approx(got.net_sum, abs=1e-12)
    assert got.net_sum == pytest.approx(got.gross_sum - got.cost.sum() - got.funding.sum(), abs=1e-12)
    assert got.net_ex_funding_sum == pytest.approx(got.gross_sum - got.cost.sum(), abs=1e-12)
    assert got.long_gross + got.short_gross == pytest.approx(got.gross_sum, abs=1e-12)
    assert got.turnover > 0.0 and 0.0 < got.mean_held <= 60.0
    assert got.mean_held == got.held_per_day.mean()
    assert got.exits >= 1
    assert got.share_beyond_50 is not None and np.isfinite(got.share_beyond_50)
    # The share, recomputed coin by coin with plain loops.
    returns, _ = book.daily_returns(prep.panel)
    cell_book, _ = book.twin_books(
        prep.panel, returns, prep.last_bar, prep.score("ret", 3, 0), prep.rank, prep.cost50,
        prep.rate_open, prep.rate_intraday, cell=cell,
    )  # fmt: skip
    beyond = 0.0
    for d in range(got.start, len(prep.panel.days)):
        for i in range(len(prep.panel.symbols)):
            r = returns[d, i]
            earlier = prep.rank[d - 1, i]
            if cell_book.W[d, i] != 0.0 and np.isfinite(r) and not earlier <= 50:
                beyond += cell_book.W[d, i] * r
    assert got.share_beyond_50 == pytest.approx(beyond / got.gross_sum, rel=1e-9, abs=1e-12)
    assert got.turnover == pytest.approx(np.mean([np.abs(cell_book.traded[d]).sum() for d in range(got.start, 700)]))


def test_the_share_beyond_rank_50_is_none_when_the_gross_is_zero() -> None:
    assert x1_cells._share(0.0, 0.0) is None
    assert x1_cells._share(1.0, float("nan")) is None
    assert x1_cells._share(float("nan"), 2.0) is None
    assert x1_cells._share(1.0, 4.0) == 0.25


@pytest.mark.parametrize("delay", [0, 1])
def test_the_tail_nets_equal_a_direct_rebuild(delay: int) -> None:
    prep = make_prep(n_days=300, n_coins=70, phi=0.1, seed=9, gap_prob=0.02)
    cell = q5("ret", 3, 1, "rev", 7, 100, delay)
    got = score(prep, cell)
    assert got.status == x1_cells.STATUS_OK
    for cost, value in ((prep.cost25, got.net_tail25), (prep.cost10, got.net_tail10)):
        cell_book, twins = book.twin_books(
            prep.panel, prep.R, prep.last_bar, prep.score("ret", 3, 1), prep.rank, cost,
            prep.rate_open, prep.rate_intraday, cell=cell,
        )  # fmt: skip
        direct = book.build_series(cell_book, twins)
        assert direct.start == got.start
        assert value == direct.net.sum()
    # The tails are cheaper than the study's 50 bps, and the three differ.
    assert got.net_tail25 != got.net_sum and got.net_tail10 != got.net_tail25
    assert got.net_tail10 >= got.net_tail25 >= got.net_sum


# 3. Controls


def test_the_equal_weight_controls_have_a_raw_figure_and_no_p() -> None:
    prep = make_prep(n_days=300, n_coins=40, phi=0.0, seed=10)
    for control_id in decl.control_ids()[:-1]:
        result = x1_cells.score_control(prep, control_id)
        assert isinstance(result, ControlResult) and result.control_id == control_id
        assert result.status == x1_cells.STATUS_OK and result.n_days >= book.MIN_STAT_DAYS
        names = {f.name for f in dataclasses.fields(ControlResult)}
        assert not names & {"p", "p_sign", "null_draws", "twin_raw_t", "tested_net", "tested_gross", "observed"}
        assert result.raw_t is not None and np.isfinite(result.raw_t)
    ew = x1_cells.score_control(prep, "x1-ew-H7-U30")
    returns, last_bar = book.daily_returns(prep.panel)
    direct = book.build_series(
        book.run_book(
            prep.panel, returns, last_bar, np.full(prep.panel.open.shape, np.nan), prep.rank, prep.cost50,
            prep.rate_open, prep.rate_intraday, H=7, U=30, weights="ew", delay=0,
        ),
        (),
    )  # fmt: skip
    assert ew.start == direct.start
    assert np.array_equal(ew.net, direct.net) and np.array_equal(ew.gross, direct.gross)
    assert np.array_equal(ew.held_per_day, direct.held_per_day)
    assert ew.raw_t == book.t_stat(direct.net)
    assert ew.gross_sum == direct.gross.sum() and ew.net_sum == direct.net.sum()
    assert sum(y.n for y in ew.years) == ew.n_days
    # H tranches may hold different coins when the ranks move, so more than U coins can be held, never more than exist.
    assert ew.held_per_day.min() >= 20 and ew.held_per_day.max() <= 40 and ew.gross_sum != 0.0


def test_the_flat_baseline_is_zeros_over_the_panels_span() -> None:
    prep = make_prep(n_days=100, n_coins=14, seed=3)
    flat = x1_cells.score_control(prep, "x1-baseline-flat")
    assert flat.status == x1_cells.STATUS_OK and flat.n_days == 100 and flat.start == 0
    assert np.array_equal(flat.days, prep.panel.days)
    for name in ("gross", "cost", "funding", "net_ex_funding", "net"):
        assert not getattr(flat, name).any() and len(getattr(flat, name)) == 100
    assert flat.gross_sum == 0.0 and flat.net_sum == 0.0 and flat.raw_t is None
    assert not flat.held_per_day.any()
    assert sum(y.n for y in flat.years) == 100


def test_a_short_control_has_no_figure_and_an_unknown_id_is_refused() -> None:
    short = x1_cells.score_control(make_prep(n_days=40, n_coins=30, seed=2), "x1-ew-H7-U30")
    assert short.status == x1_cells.STATUS_NO_FIGURE
    assert short.raw_t is None and short.net is None
    prep = make_prep(n_days=100, n_coins=14, seed=3)
    for bad in ("x1-ew-H2-U30", "x1-ew-H7-U31", "x1-ret-L3-S0-mom-H1-U30-q5-d0", ""):
        with pytest.raises(ValueError):
            x1_cells.score_control(prep, bad)


# 4. Sign draws, the whole run and the workers


def test_the_sign_matrix_follows_the_calibration_draw() -> None:
    days = (synth.PANEL_START_DAY + 3 + np.arange(400, dtype=np.int64)) * book.DAY_MS
    signs, blocks = x1_cells.sign_matrix(days, SIGN_SEED, 50)
    all_blocks = book.sign_blocks(days)
    n_blocks = int(all_blocks[-1] - all_blocks[0]) + 1
    assert signs.shape == (50, n_blocks) and signs.dtype == np.float64
    assert set(np.unique(signs)) == {-1.0, 1.0}
    expected = np.where(np.random.default_rng([SIGN_SEED]).random((50, n_blocks)) < 0.5, -1.0, 1.0)
    assert np.array_equal(signs, expected)
    assert np.array_equal(blocks, all_blocks - all_blocks[0]) and blocks[0] == 0 and blocks.max() == n_blocks - 1
    again, _ = x1_cells.sign_matrix(days, SIGN_SEED, 50)
    assert np.array_equal(again, signs)
    other, _ = x1_cells.sign_matrix(days, SIGN_SEED + 1, 50)
    assert not np.array_equal(other, signs)
    assert x1_cells.sign_matrix(days, SIGN_SEED)[0].shape[0] == decl.SIGN_DRAWS == 2000
    with pytest.raises(ValueError):
        x1_cells.sign_matrix(days, SIGN_SEED, 0)


def test_sign_t_is_kept_for_a_delay_zero_line_and_p_sign_is_read_from_it(monkeypatch: pytest.MonkeyPatch) -> None:
    prep = make_prep(n_days=300, n_coins=40, phi=0.1, seed=21)
    signs, blocks = signs_for(prep)

    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the sign draws are computed once in score_cell, not by book.sign_flip_p")

    monkeypatch.setattr(book, "sign_flip_p", forbidden)
    delay0 = [score(prep, q5("ret", 3, 0, "mom", 7, 30)), score(prep, q5("high", 7, 0, "rev", 1, 30))]
    delay1 = score(prep, q5("ret", 3, 0, "mom", 7, 30, 1))
    monkeypatch.undo()
    for result in (*delay0, delay1):
        assert result.status == x1_cells.STATUS_OK and result.p_sign is not None
        observed = book.t_stat(result.tested_gross - result.cost - result.tested_funding)
        # The engine's own rule: p = (1 + draws at or above) / (1 + draws), a NaN draw counting as at or above.
        if result.sign_t is not None:
            assert result.sign_t.dtype == np.float64 and result.sign_t.shape == (SIGN_DRAWS,)
            assert result.p_sign == p_value(observed, np.where(np.isnan(result.sign_t), np.inf, result.sign_t))
        # And it is the p of the book's own function on the same series.
        book_p = book.sign_flip_p(
            result.tested_gross, result.cost, result.tested_funding, blocks[result.start :], signs
        )[0]
        assert result.p_sign == book_p
    assert delay0[0].sign_t is not None and delay0[1].sign_t is not None
    # A delay-1 line keeps no draws (only the delay-0 cells enter the family-wise view).
    assert delay1.sign_t is None


def test_a_nan_sign_draw_is_kept_as_nan_and_counts_as_at_or_above(monkeypatch: pytest.MonkeyPatch) -> None:
    prep = make_prep(n_days=300, n_coins=40, phi=0.1, seed=22)
    cell = q5("ret", 3, 0, "mom", 7, 30)
    clean = score(prep, cell)
    real = book.t_stat_rows
    calls: list[int] = []

    def with_nan(matrix: np.ndarray) -> np.ndarray:
        out = real(matrix)
        calls.append(1)
        if len(calls) == 3:  # the null (1), the one inside bootstrap_p (2), the sign draws (3)
            out = out.copy()
            out[0] = np.nan
        return out

    monkeypatch.setattr(book, "t_stat_rows", with_nan)
    got = score(prep, cell)
    monkeypatch.undo()
    assert len(calls) == 3 and np.isnan(got.sign_t[0]) and np.isfinite(got.sign_t[1:]).all()
    assert np.array_equal(got.sign_t[1:], clean.sign_t[1:])
    observed = book.t_stat(got.tested_gross - got.cost - got.tested_funding)
    assert got.p_sign == p_value(observed, np.where(np.isnan(got.sign_t), np.inf, got.sign_t))
    assert got.p_sign >= clean.p_sign


def test_map_prepared_keeps_the_order_and_refuses_bad_worker_counts() -> None:
    prep = make_prep(n_days=120, n_coins=20, seed=3)
    assert x1_cells.map_prepared(prep, lambda p, t: t * 2, [3, 1, 2], 1) == [6, 2, 4]
    assert x1_cells.map_prepared(prep, lambda p, t: t, [], 1) == []
    for bad in (0, 7, True, 1.5):
        with pytest.raises(ValueError, match="workers"):
            x1_cells.map_prepared(prep, lambda p, t: t, [1, 2], bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("value", ["", "0", "01", "7", "10", "-1", "+2", "2.5", " 2", "2 ", "2\n", "two", "٣"])
def test_worker_count_refuses_anything_but_one_to_six(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("X1_WORKERS", value)
    with pytest.raises(ValueError):
        x1_cells.worker_count()


@pytest.mark.parametrize("value", ["1", "2", "3", "6"])
def test_worker_count_reads_the_environment(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("X1_WORKERS", value)
    assert x1_cells.worker_count() == int(value)


def test_worker_count_defaults_to_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("X1_WORKERS", raising=False)
    assert x1_cells.worker_count() == 1


def twelve_lines() -> list[book.Cell]:
    return [
        q5("res", 3, 1, "mom", 7, 30),
        q5("ret", 3, 0, "mom", 1, 30),
        q5("high", 7, 0, "rev", 7, 30),
        q5("ret", 3, 0, "rev", 7, 30),
        q5("ret", 7, 1, "mom", 7, 50),
        book.Cell("ret", 3, 0, "mom", 7, 30, "rk", 0),
        q5("res", 3, 0, "mom", 1, 30, 1),
        q5("high", 3, 0, "mom", 1, 30),
        q5("ret", 7, 1, "rev", 1, 30),
        q5("res", 7, 0, "rev", 7, 30),
        q5("high", 7, 0, "mom", 7, 30),
        q5("ret", 1, 0, "mom", 1, 30, 1),
    ]


def test_score_all_order_and_independence_of_the_worker_count() -> None:
    prep_one = make_prep(n_days=260, n_coins=30, phi=0.1, seed=13, gap_prob=0.01)
    prep_two = make_prep(n_days=260, n_coins=30, phi=0.1, seed=13, gap_prob=0.01)
    lines = twelve_lines()
    controls = ("x1-ew-H7-U30", "x1-baseline-flat")
    kwargs: dict[str, Any] = {
        "module_seed": MODULE_SEED,
        "sign_seed": SIGN_SEED,
        "draws": DRAWS,
        "sign_draws": SIGN_DRAWS,
    }
    one = x1_cells.score_all(prep_one, lines, controls, workers=1, **kwargs)
    two = x1_cells.score_all(prep_two, lines, controls, workers=2, **kwargs)
    assert len(one) == len(two) == 14
    assert [getattr(r, "cell_id", None) or r.control_id for r in one] == [
        *(book.cell_id(c) for c in lines),
        *controls,
    ]
    assert all(isinstance(r, CellResult) for r in one[:12]) and all(isinstance(r, ControlResult) for r in one[12:])
    assert sum(r.status == x1_cells.STATUS_OK for r in one) >= 12
    for a, b in zip(one, two, strict=True):
        assert_same_result(a, b)
    # The same line scored alone gives the same result as inside the run.
    signs, blocks = signs_for(prep_one)
    alone = x1_cells.score_cell(
        prep_one, lines[4], module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks, draws=DRAWS
    )
    assert_same_result(alone, one[4])
    with pytest.raises(ValueError):
        x1_cells.score_all(prep_one, lines, controls, workers=0, **kwargs)
    with pytest.raises(ValueError):
        x1_cells.score_all(prep_one, lines, controls, workers=7, **kwargs)


def test_score_all_reads_no_file(monkeypatch: pytest.MonkeyPatch) -> None:
    prep = make_prep(n_days=200, n_coins=30, phi=0.1, seed=14)
    lines = [q5("ret", 3, 0, "mom", 7, 30), q5("res", 3, 1, "rev", 1, 30), q5("high", 7, 0, "mom", 7, 30)]

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a file was opened")

    with monkeypatch.context() as patch:
        patch.setattr(builtins, "open", refuse)
        patch.setattr(Path, "read_bytes", refuse)
        patch.setattr(Path, "read_text", refuse)
        patch.setattr(Path, "open", refuse)
        results = x1_cells.score_all(
            prep,
            lines,
            ("x1-ew-H1-U30", "x1-baseline-flat"),
            module_seed=MODULE_SEED,
            sign_seed=SIGN_SEED,
            workers=1,
            draws=DRAWS,
            sign_draws=SIGN_DRAWS,
        )
    assert len(results) == 5 and results[0].status == x1_cells.STATUS_OK


def test_score_all_reads_and_writes_no_file_with_two_workers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    prep = make_prep(n_days=200, n_coins=30, phi=0.1, seed=14)
    lines = [q5("ret", 3, 0, "mom", 7, 30), q5("res", 3, 1, "rev", 1, 30), q5("high", 7, 0, "mom", 7, 30)]
    monkeypatch.chdir(tmp_path)
    results = run_all(prep, lines, ("x1-ew-H1-U30", "x1-baseline-flat"), 2)
    assert len(results) == 5 and results[0].status == x1_cells.STATUS_OK
    assert list(tmp_path.iterdir()) == []


def test_a_constant_tested_series_of_30_days_or_more_has_no_figure(monkeypatch: pytest.MonkeyPatch) -> None:
    prep = make_prep(n_days=260, n_coins=30, phi=0.1, seed=4)
    real = book.build_series

    def constant(*args: Any, **kwargs: Any) -> book.Series:
        series = real(*args, **kwargs)
        return dataclasses.replace(series, tested_net=np.full_like(series.tested_net, 0.001))

    monkeypatch.setattr(book, "build_series", constant)
    cell = q5("ret", 3, 0, "mom", 7, 30)
    got = score(prep, cell)
    assert got.status == x1_cells.STATUS_NO_FIGURE and got.n_days >= book.MIN_STAT_DAYS
    for f in dataclasses.fields(CellResult):
        if f.name not in ("cell_id", "cell", "status", "n_days"):
            assert getattr(got, f.name) is None, f.name


def test_the_workers_get_a_prepared_with_an_empty_cache_and_one_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    prep = make_prep(n_days=200, n_coins=30, phi=0.1, seed=14)
    empty_size = len(pickle.dumps(dataclasses.replace(prep, scores={})))
    signs, blocks = signs_for(prep)
    x1_cells.score_cell(
        prep, q5("ret", 3, 0, "mom", 7, 30), module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks, draws=DRAWS
    )
    x1_cells.score_cell(
        prep, q5("res", 3, 1, "mom", 7, 30), module_seed=MODULE_SEED, sign_signs=signs, sign_blocks=blocks, draws=DRAWS
    )
    assert len(prep.scores) == 2 and len(pickle.dumps(prep)) > empty_size
    sent: list[Any] = []
    seen_env: list[dict[str, str | None]] = []
    real_pool = x1_cells.ProcessPoolExecutor

    def spy(*args: Any, **kwargs: Any) -> Any:
        sent.append(kwargs["initargs"][0])
        seen_env.append({name: os.environ.get(name) for name in x1_cells.THREAD_VARS})
        return real_pool(*args, **kwargs)

    for name in x1_cells.THREAD_VARS:
        monkeypatch.setenv(name, "8")
    monkeypatch.setattr(x1_cells, "ProcessPoolExecutor", spy)
    run_all(prep, [q5("ret", 3, 0, "mom", 7, 30), q5("high", 3, 0, "mom", 7, 30)], (), 2)
    assert len(sent) == 1 and sent[0].scores == {} and len(pickle.dumps(sent[0])) == empty_size
    assert len(prep.scores) == 2  # the parent's cache is untouched
    assert seen_env == [dict.fromkeys(x1_cells.THREAD_VARS, "1")]
    assert {name: os.environ.get(name) for name in x1_cells.THREAD_VARS} == dict.fromkeys(x1_cells.THREAD_VARS, "8")


def test_the_pool_initializer_sets_the_numeric_libraries_to_one_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in x1_cells.THREAD_VARS:
        monkeypatch.setenv(name, "8")
    assert x1_cells.THREAD_VARS == ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS")
    saved = dict(x1_cells._WORKER)
    try:
        x1_cells._init_worker(object(), np.zeros(1), np.zeros(1), 1, 1)  # type: ignore[arg-type]
        assert {name: os.environ[name] for name in x1_cells.THREAD_VARS} == dict.fromkeys(x1_cells.THREAD_VARS, "1")
    finally:
        x1_cells._WORKER.clear()
        x1_cells._WORKER.update(saved)


# 5. The causal wrapper


def test_the_causal_frame_is_a_wide_ragged_frame_that_never_changes_its_time_column() -> None:
    frame = x1_cells.causal_frame()
    assert frame.shape[0] == x1_cells.CAUSAL_DAYS == 426 and list(frame.index) == list(range(426))
    assert frame["dayTime"].dtype == np.int64 and (np.diff(frame["dayTime"]) == book.DAY_MS).all()
    for i in range(14):
        for name in ("open", "high", "low", "close", "volume", "quoteVolume", "funding", "fundingOpen"):
            assert f"{name}_{i}" in frame.columns
    assert "open_14" not in frame.columns
    opens = frame[[f"open_{i}" for i in range(14)]]
    assert opens.isna().any().any() and not opens.isna().all(axis=1).any()
    assert not opens["open_0"].isna().any()
    again = x1_cells.causal_frame()
    pd.testing.assert_frame_equal(frame, again, check_exact=True)
    assert x1_cells.CAUSAL_SEED not in (20261202, 20261203, 20261204, 20261205, decl.MODULE_SEED, decl.SIGN_SEED)


def test_there_are_eight_unique_cases_that_pass_the_look_ahead_check() -> None:
    cases = x1_cells.causal_cases()
    assert len(cases) == 8 and len({c.name for c in cases}) == 8
    assert causality.check_all(cases) == 8


def cut_rows(n: int) -> list[int]:
    return sorted({max(1, min(n - 1, int(n * q))) for q in (0.5, 0.75, 0.9)})


def test_causal_days_is_the_smallest_length_from_420_with_a_cut_on_the_first_day_of_a_month() -> None:
    frame = x1_cells.causal_frame()
    month_firsts = pd.to_datetime(frame["dayTime"], unit="ms").dt.day.eq(1).to_numpy()

    def hits(n: int) -> list[int]:
        return [k for k in cut_rows(n) if month_firsts[k]]

    assert x1_cells.CAUSAL_DAYS >= 420 and len(frame) == x1_cells.CAUSAL_DAYS
    assert hits(x1_cells.CAUSAL_DAYS)
    assert not any(hits(n) for n in range(420, x1_cells.CAUSAL_DAYS))
    assert str(pd.to_datetime(frame["dayTime"].iloc[hits(x1_cells.CAUSAL_DAYS)[0]], unit="ms").date()) == "2020-08-01"


def test_the_funding_times_carry_sub_hour_offsets_and_the_hour_rounding_runs() -> None:
    frame = x1_cells.causal_frame()
    panel, funding = x1_cells._panel_and_funding(frame)
    times = funding[panel.symbols[3]]["time"].to_numpy()
    assert (times % 3_600_000 != 0).sum() == 2 * len(frame) and (times % 3_600_000 == 0).sum() == len(frame)
    assert set((times % book.DAY_MS)[times % 3_600_000 != 0]) == {8 * 3_600_000 + 123, 16 * 3_600_000 + 456}
    assert (times[times % 3_600_000 == 0] % book.DAY_MS == 0).all()
    rate_open, rate_intraday = book.funding_arrays(panel, funding)
    for i in (0, 3, 9):
        assert np.array_equal(rate_open[:, i], frame[f"fundingOpen_{i}"].to_numpy())
        assert np.array_equal(rate_intraday[:, i], frame[f"funding_{i}"].to_numpy())


def test_the_wide_case_has_more_coins_than_the_universe_so_that_membership_by_rank_binds() -> None:
    case = next(c for c in x1_cells.causal_cases() if c.name == "x1-causal-ret-u30-of-40")
    assert x1_cells._frame_coins(case.frame) == 40
    out = case.build(case.frame.copy())
    ranks = out[[c for c in out.columns if c.startswith("rank_")]].to_numpy()
    targets = out[[c for c in out.columns if c.startswith("target_")]].to_numpy()
    ranked = np.isfinite(ranks).sum(axis=1)
    assert ranked.max() > 30
    # On a day with more than 30 ranked coins with a bar, a coin ranked 31 or worse is never held.
    busy = np.flatnonzero(ranked > 32)
    assert len(busy) > 20
    for d in busy:
        assert not (targets[d][ranks[d] > 30] != 0.0).any()
        assert (targets[d] != 0.0).sum() > 0


def test_the_causal_cases_are_not_vacuous() -> None:
    for case in x1_cells.causal_cases():
        out = case.build(case.frame.copy())
        gross = out["gross"].to_numpy()
        assert np.isnan(gross[0]) and (gross[1:] != 0.0).sum() > 150, case.name
        targets = out[[c for c in out.columns if c.startswith("target_")]].to_numpy()
        assert (np.abs(targets).sum(axis=1) > 0).sum() > 150, case.name
        assert out["exits"].sum() > 0, case.name
        assert out["cost"].iloc[1:].gt(0.0).sum() > 20, case.name
        assert out["funding"].iloc[1:].ne(0.0).sum() > 150, case.name
        if "tested_net" in out.columns:
            assert out["tested_net"].iloc[1:].nunique() > 100, case.name
        else:
            assert case.name.endswith("ew-h7")


def test_the_cases_cover_what_the_brief_lists() -> None:
    names = {c.name: c for c in x1_cells.causal_cases()}
    outputs = {n: c.build(c.frame.copy()) for n, c in names.items()}
    assert any(col.startswith("score_") for col in outputs["x1-causal-ret-mom"].columns)
    assert "tested_net" not in outputs["x1-causal-ew-h7"].columns
    # `rev` mirrors the targets: dollar neutral rows sum to zero either way, and the long side holds the lowest scores.
    rev = outputs["x1-causal-ret-rev"]
    targets = rev[[c for c in rev.columns if c.startswith("target_")]].to_numpy()
    scores = rev[[c for c in rev.columns if c.startswith("score_")]].to_numpy()
    row = int(np.flatnonzero(np.abs(targets).sum(axis=1) > 0)[50])
    held = targets[row] != 0.0
    assert abs(targets[row].sum()) < 1e-12 and held.sum() >= 2
    assert scores[row][targets[row] > 0].max() < scores[row][targets[row] < 0].min()


def test_the_first_injected_look_ahead_a_signal_of_the_next_day_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    real = book.signal

    def ahead(panel: book.Panel, kind: str, L: int, S: int, **kw: Any) -> np.ndarray:
        s = real(panel, kind, L, S, **kw)
        out = np.full_like(s, np.nan)
        out[:-1] = s[1:]
        return out

    monkeypatch.setattr(book, "signal", ahead)
    for case in x1_cells.causal_cases():
        if case.name.endswith("ew-h7"):
            continue  # an equal-weight control reads no score
        with pytest.raises(causality.CausalityError):
            causality.check_causal(case)


def ranks_with_the_volume_of_the_next_day(real: Any) -> Any:
    """`book.decision_ranks` on a panel whose volume of every day was moved one day earlier: the rank at the decision
    of day d then reads the volume of day d + 1."""

    def up(a: np.ndarray) -> np.ndarray:
        out = np.full_like(a, np.nan)
        out[:-1] = a[1:]
        return out

    def ahead(panel: book.Panel) -> np.ndarray:
        return real(dataclasses.replace(panel, volume=up(panel.volume), quote_volume=up(panel.quote_volume)))

    return ahead


def test_the_second_injected_look_ahead_ranks_with_the_volume_of_the_next_day_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(book, "decision_ranks", ranks_with_the_volume_of_the_next_day(book.decision_ranks))
    failed = []
    for case in x1_cells.causal_cases():
        try:
            causality.check_causal(case)
        except causality.CausalityError:
            failed.append(case.name)
    # The rank enters every case through the universe and the cost, and the rank columns show it.
    assert len(failed) >= 1


def tied_volume_panel() -> book.Panel:
    """A panel whose coins have nearly equal median volumes, so that one changed day can change a rank."""
    panel = make_market(n_days=120, n_coins=12, seed=21)
    day_noise = 1.0 + 0.01 * np.random.default_rng(3).random(len(panel.days))
    quote = np.outer(day_noise, 1.0 + 0.0001 * np.arange(12))
    return dataclasses.replace(panel, quote_volume=quote, volume=quote / panel.close)


def test_the_volume_of_the_first_day_of_a_month_never_reaches_the_rank_of_the_day_before() -> None:
    panel = tied_volume_panel()
    first = np.flatnonzero(pd.to_datetime(panel.days, unit="ms").day == 1)
    m = int(first[first >= 45][0])
    bumped_quote = panel.quote_volume.copy()
    bumped_quote[m, 3] *= 1.0e6
    bumped = dataclasses.replace(panel, quote_volume=bumped_quote, volume=bumped_quote / panel.close)
    same, moved = book.decision_ranks(panel), book.decision_ranks(bumped)
    assert np.isfinite(same[m - 1]).all()
    # Nothing up to and including the decision of the last day of the month before the first day changes.
    assert np.array_equal(same[:m], moved[:m], equal_nan=True)
    # The injected version, which reads one day ahead, does change the rank of that very decision.
    ahead = ranks_with_the_volume_of_the_next_day(book.decision_ranks)
    assert not np.array_equal(ahead(panel)[m - 1], ahead(bumped)[m - 1], equal_nan=True)


def test_the_third_injected_look_ahead_the_gross_of_day_t_on_row_t_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    assert x1_cells.REPORT_LAG == 1
    monkeypatch.setattr(x1_cells, "REPORT_LAG", 0)
    for case in x1_cells.causal_cases():
        with pytest.raises(causality.CausalityError):
            causality.check_causal(case)


def test_a_longer_lag_also_passes_so_one_row_is_the_smallest_lag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(x1_cells, "REPORT_LAG", 2)
    assert causality.check_all(x1_cells.causal_cases()) == 8


def test_the_causal_build_matches_score_cell_on_the_same_frame() -> None:
    """The wrapper runs the functions of `score_cell`: on the same bars, the same series."""
    frame = x1_cells.causal_frame()
    cell = q5("ret", 3, 0, "mom", 1, 30)
    case = x1_cells.build_cell_case(frame, cell)
    panel, funding = x1_cells._panel_and_funding(frame)
    prep = x1_cells.prepare_panel(panel, funding)
    _, cell_book, twins = x1_cells._cell_books(prep, cell)
    series = book.build_series(cell_book, twins, start=0)
    assert np.array_equal(case["gross"].to_numpy()[1:], series.gross[:-1])
    assert np.array_equal(case["tested_net"].to_numpy()[1:], series.tested_net[:-1])
    assert np.array_equal(case["cost"].to_numpy()[1:], series.cost[:-1])
    assert np.array_equal(case["funding"].to_numpy()[1:], series.funding[:-1])
    assert case.index.equals(pd.RangeIndex(len(frame)))


def test_an_altered_tail_with_negative_prices_makes_missing_bars() -> None:
    frame = x1_cells.causal_frame()
    altered = frame.copy()
    altered.loc[300:, "open_3"] = -1.0
    altered.loc[310:, "volume_4"] = -5.0
    panel, _ = x1_cells._panel_and_funding(altered)
    assert not np.isfinite(panel.open[300:, 3]).any()
    assert not np.isfinite(panel.close[310:, 4]).any()
    assert np.isfinite(panel.open[:300, 3]).any()
    assert causality.check_all([x1_cells.causal_cases()[0]]) == 1
