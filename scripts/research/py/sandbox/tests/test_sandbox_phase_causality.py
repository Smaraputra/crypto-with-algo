"""Phase tests and every-cut tests of the look-ahead check (build brief 35, Part C). Synthetic fixtures only.

`causality.check_causal` cuts a frame at three rows and `x1_cells.build_cell_case` reports every daily figure one row
late, so the check cannot see an order at the open of day k that reads day k's own close, high, low or volume, and it
cannot see a dependence on a row that none of its three cuts separates. The phase tests alter the high, low, close and
volume of one row, keep the open, and require the order at the open of that row unchanged. The every-cut tests run the
production builders at every cut position of a short frame. Two known hindsights of the day book are written down as
tests, so that a change of the rule has to touch them.

Every frame is built locally from numpy or from `x1_cells.causal_frame` and `t1_time_series.walk_frame` with a seed of
the range 35_000 to 35_999 passed explicitly. No declared seed of a study is used, by name or by value. No pull is read.
These tests change no existing file. They may call the private `x1_cells._panel_and_funding` (ruling L28).
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np
import pandas as pd
import pytest

from sandbox import book, causality, t1_cells, t1_signals, x1_cells
from sandbox.studies import t1_time_series

PHASE_SEED_WORD = 35_000
CHECK_SEED = 35_900
# The stride of the every-cut X1 test. The lead may set it to 2 after the first server run's time is known.
X1_CUT_STRIDE = 1
DAY_MS = 86_400_000
D0 = 1_704_067_200_000
T1_COST = 0.0005
WIDE_CASE_NAME = "x1-causal-ret-u30-of-40"


def every_cut_fractions(n: int) -> tuple[float, ...]:
    """(k + 0.5) / n for k in 1..n - 1: check_causal then cuts at every position k, since int(n * q) == k."""
    return tuple((k + 0.5) / n for k in range(1, n))


def run_every_cut(case: causality.CausalCase, stride: int = 1) -> None:
    """`causality.check_causal` at every cut position of the case's frame (every `stride`-th one)."""
    causality.check_causal(case, cuts=every_cut_fractions(len(case.frame))[::stride], seed=CHECK_SEED)


def same(a: np.ndarray, b: np.ndarray) -> bool:
    """Exact equality of two arrays, NaN equal to NaN."""
    return bool(np.array_equal(a, b, equal_nan=True))


# ---------------------------------------------------------------------------------------------------------------------
# The X1 world and the alteration of one row
# ---------------------------------------------------------------------------------------------------------------------


@dataclass
class World:
    """A synthetic X1 panel, its prepared arrays and a cache of the prepared arrays after the alteration of row k."""

    panel: book.Panel
    funding: dict[str, pd.DataFrame]
    prep: x1_cells.Prepared
    altered: dict[int, x1_cells.Prepared]

    def altered_prep(self, k: int) -> x1_cells.Prepared:
        """The prepared arrays of the panel with the high, low, close and volume of row k altered (cached)."""
        if k not in self.altered:
            panel = alter_row(self.panel, k)
            assert_valid_alteration(self.panel, panel, k)
            self.altered[k] = x1_cells.prepare_panel(panel, self.funding)
        return self.altered[k]


def alter_row(panel: book.Panel, k: int) -> book.Panel:
    """A copy of the panel whose row k has other VALID values of high, low, close, volume and quote volume.

    The open of row k is kept. The new close is the open times a factor between 0.85 and 1.15, the high is at least the
    larger of open and close, the low at most the smaller, and the volumes are positive. A day with no bar stays empty.
    """
    rng = np.random.default_rng([PHASE_SEED_WORD, k + 1])
    n = len(panel.symbols)
    bar = np.isfinite(panel.open[k])
    o = panel.open[k]
    close = o * rng.uniform(0.85, 1.15, n)
    high = np.maximum(o, close) * rng.uniform(1.0, 1.1, n)
    low = np.minimum(o, close) * rng.uniform(0.9, 1.0, n)
    volume = np.where(panel.volume[k] > 0.0, panel.volume[k], 1.0) * rng.uniform(0.4, 2.5, n)
    quote = np.where(panel.quote_volume[k] > 0.0, panel.quote_volume[k], 1.0) * rng.uniform(0.4, 2.5, n)
    fields: dict[str, np.ndarray] = {}
    for name, new in (("high", high), ("low", low), ("close", close), ("volume", volume), ("quote_volume", quote)):
        arr = getattr(panel, name).copy()
        arr[k] = np.where(bar, new, np.nan)
        fields[name] = arr
    return replace(panel, **fields)


def assert_valid_alteration(base: book.Panel, alt: book.Panel, k: int) -> None:
    """The altered row is still a real bar (no bad range, no flat bar), the open is fixed, nothing else moved."""
    bar = np.isfinite(base.open[k])
    assert same(base.open, alt.open)
    assert same(np.isfinite(alt.close), np.isfinite(base.close))
    o, h, lo, c = (getattr(alt, name)[k][bar] for name in ("open", "high", "low", "close"))
    assert (o > 0.0).all()
    assert (c > 0.0).all()
    assert (lo > 0.0).all()
    assert (h >= np.maximum(o, c)).all()
    assert (lo <= np.minimum(o, c)).all()
    assert (alt.volume[k][bar] > 0.0).all()
    assert (alt.quote_volume[k][bar] > 0.0).all()
    others = np.ones(len(base.days), dtype=bool)
    others[k] = False
    for name in ("high", "low", "close", "volume", "quote_volume"):
        assert same(getattr(base, name)[others], getattr(alt, name)[others])
    assert (alt.close[k][bar] != base.close[k][bar]).any()


@pytest.fixture(scope="module")
def x1_world() -> World:
    frame = x1_cells.causal_frame(n_days=160, n_coins=14, n_partial=0, n_gaps=0, seed=35_001)
    panel, funding = x1_cells._panel_and_funding(frame)
    return World(panel, funding, x1_cells.prepare_panel(panel, funding), {})


def make_cell(signal: str, S: int, H: int, delay: int, weights: str) -> book.Cell:
    return book.Cell(signal, 3, S, "mom", H, 30, weights, delay)


# CHOICE: the brief names "one ret, one res and one high cell (L 3, H 1 and 7, delay 0 and 1, q5 and rk)" as axes, not
# as a product. The product is 24 cells, and a `res` cell with H 7 starts too late on 160 days to give three
# non-vacuous rows (its restricted score is first finite near row 144). So `ret` and `high` run four cells that cover
# both holds, both delays and both weights, and `res` runs the two cells with H 1.
_PRODUCT = ((1, 0, "q5"), (7, 1, "rk"), (1, 1, "rk"), (7, 0, "q5"))
PHASE_CELLS = (
    *(make_cell("ret", 0, H, d, w) for H, d, w in _PRODUCT),
    *(make_cell("high", 0, H, d, w) for H, d, w in _PRODUCT),
    make_cell("res", 1, 1, 0, "q5"),
    make_cell("res", 1, 1, 1, "rk"),
)
# DEVIATION: the converse test (test 2) needs a signal that reads the close of the decision day itself. `res` with S 1
# skips that day by construction, so the converse runs a `res` cell with S 0 instead of the production-like S 1.
CONVERSE_CELLS = (make_cell("ret", 0, 1, 0, "q5"), make_cell("high", 0, 1, 0, "q5"), make_cell("res", 0, 1, 0, "q5"))


def phase_rows(prep: x1_cells.Prepared, c: book.Cell) -> list[int]:
    """Up to 12 rows, every 5th from the first, where the cell's restricted score is finite for at least 5 coins."""
    fresh = book.restrict(prep.score(c.signal, c.L, c.S), book.stale_lags(c))
    rows = np.flatnonzero(np.isfinite(fresh).sum(axis=1) >= 5)
    return [int(r) for r in rows[::5][:12]]


def day_book(prep: x1_cells.Prepared, c: book.Cell) -> tuple[np.ndarray, np.ndarray, np.ndarray, book.Book]:
    """The raw score, the restricted score, the target weights and the cell's book, built as `x1_cells` builds them."""
    score = prep.score(c.signal, c.L, c.S)
    fresh = book.restrict(score, book.stale_lags(c))
    target = book.target_weights(fresh, prep.rank, book.has_bar(prep.panel), U=c.U, weights=c.weights)
    run = book.run_book(
        prep.panel,
        prep.R,
        prep.last_bar,
        fresh,
        prep.rank,
        prep.cost50,
        prep.rate_open,
        prep.rate_intraday,
        H=c.H,
        U=c.U,
        weights=c.weights,
        delay=c.delay,
    )
    return score, fresh, target, run


# ---------------------------------------------------------------------------------------------------------------------
# 1 and 2: the X1 day book
# ---------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("c", PHASE_CELLS, ids=[book.cell_id(c) for c in PHASE_CELLS])
def test_phase_x1_book_orders_at_the_open_of_k_do_not_read_k_high_low_close_volume(
    c: book.Cell, x1_world: World
) -> None:
    base = x1_world.prep
    ks = phase_rows(base, c)
    assert len(ks) >= 3, book.cell_id(c)
    b_score, b_fresh, b_target, b_run = day_book(base, c)
    held = sum(1 for k in ks if (b_run.W[k] != 0.0).any())
    assert held >= 3, book.cell_id(c)
    for k in ks:
        alt = x1_world.altered_prep(k)
        a_score, a_fresh, a_target, a_run = day_book(alt, c)
        t = k - 1 - c.delay
        assert t >= 0
        assert same(base.rank[t], alt.rank[t]), (book.cell_id(c), k)
        assert same(b_score[t], a_score[t]), (book.cell_id(c), k)
        assert same(b_fresh[t], a_fresh[t]), (book.cell_id(c), k)
        assert same(b_target[t], a_target[t]), (book.cell_id(c), k)
        assert same(b_run.W[k], a_run.W[k]), (book.cell_id(c), k)
        # The exit charge of a coin with no bar on day k + 1 reads the close of k: the documented hindsight of test 5.
        keep = ~base.last_bar[k]
        assert same(b_run.traded[k][keep], a_run.traded[k][keep]), (book.cell_id(c), k)


@pytest.mark.parametrize("c", CONVERSE_CELLS, ids=[book.cell_id(c) for c in CONVERSE_CELLS])
def test_phase_x1_the_decision_at_the_close_of_k_does_change_with_row_k(c: book.Cell, x1_world: World) -> None:
    base = x1_world.prep
    ks = phase_rows(base, c)
    assert len(ks) >= 3, book.cell_id(c)
    for k in ks:
        alt = x1_world.altered_prep(k)
        before = base.score(c.signal, c.L, c.S)[k]
        after = alt.score(c.signal, c.L, c.S)[k]
        assert np.isfinite(before).any()
        assert not same(before, after), (book.cell_id(c), k)


# ---------------------------------------------------------------------------------------------------------------------
# 3 and 4: the T1 bars
# ---------------------------------------------------------------------------------------------------------------------

Bars = tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]
ENTRY_COLUMNS = ["sign", "signalIdx", "entryIdx", "entryPrice", "unit"]


def bars_of(seed: int, n: int) -> Bars:
    """Open, high, low and close arrays of `t1_time_series.walk_frame(seed, n)`."""
    frame = t1_time_series.walk_frame(seed, n)
    return tuple(frame[name].to_numpy(dtype=np.float64).copy() for name in ("open", "high", "low", "close"))  # type: ignore[return-value]


def run_t1(bars: Bars, entry: str, exit_id: str, delay: int) -> t1_cells.CellRun:
    """One T1 cell on one coin, built the way `t1_time_series.score_line` builds it."""
    o, h, lo, c = bars
    unit = t1_signals.unit(h, lo, c)
    state = t1_signals.with_unit(t1_signals.entry_state(entry, h, lo, c), unit)
    fresh_long, fresh_short = t1_signals.fresh(state)
    return t1_cells.run_cell(
        o,
        h,
        lo,
        c,
        unit,
        state,
        fresh_long,
        fresh_short,
        t1_cells.exit_rule(exit_id),
        delay,
        T1_COST,
        flip=t1_cells.flips(entry),
    )


def alter_bar(bars: Bars, k: int) -> Bars:
    """The bars with the high, low and close of row k replaced by other VALID values and the open kept."""
    o, h, lo, c = (a.copy() for a in bars)
    rng = np.random.default_rng([PHASE_SEED_WORD, k + 1])
    new_close = o[k] * rng.uniform(0.92, 1.08)
    new_high = max(o[k], new_close) * rng.uniform(1.0, 1.05)
    new_low = min(o[k], new_close) * rng.uniform(0.95, 1.0)
    assert new_close > 0.0
    assert new_low > 0.0
    assert new_high >= max(o[k], new_close)
    assert new_low <= min(o[k], new_close)
    assert new_close != c[k]
    c[k], h[k], lo[k] = new_close, new_high, new_low
    return o, h, lo, c


def test_phase_t1_orders_at_the_open_of_k_do_not_read_k_high_low_close_volume() -> None:
    bars = bars_of(35_003, 150)
    ks = list(range(25, 149, 7))
    trades_total = 0
    nonzero_by_exit = {"t10": 0, "s2sig": 0, "tr2": 0}
    for exit_id in nonzero_by_exit:
        for delay in (0, 1):
            base = run_t1(bars, "don20", exit_id, delay)
            trades_total += len(base.trades)
            nonzero_by_exit[exit_id] += int((base.position_at_open != 0).sum())
            for k in ks:
                alt = run_t1(alter_bar(bars, k), "don20", exit_id, delay)
                label = (exit_id, delay, k)
                assert np.array_equal(base.position_at_open[: k + 1], alt.position_at_open[: k + 1]), label
                done_b = base.trades[base.trades["exitIdx"] < k][list(t1_cells.TRADE_COLUMNS)].reset_index(drop=True)
                done_a = alt.trades[alt.trades["exitIdx"] < k][list(t1_cells.TRADE_COLUMNS)].reset_index(drop=True)
                pd.testing.assert_frame_equal(done_b, done_a, check_exact=True)
                in_b = base.trades[base.trades["entryIdx"] <= k][ENTRY_COLUMNS].reset_index(drop=True)
                in_a = alt.trades[alt.trades["entryIdx"] <= k][ENTRY_COLUMNS].reset_index(drop=True)
                pd.testing.assert_frame_equal(in_b, in_a, check_exact=True)
    # CHOICE: non-vacuity is asserted over the two delays of each exit and over all six runs, not run by run, because a
    # single run on 150 bars of one seed may hold few trades. The exit columns of a trade open at k are NOT compared:
    # a stop, a target or a trail reads the high and low of k and a signal exit its close, by design.
    assert trades_total >= 3
    assert all(count >= 5 for count in nonzero_by_exit.values()), nonzero_by_exit


def test_phase_t1_signal_exit_fills_at_the_open_after_the_signal_bar() -> None:
    bars = bars_of(35_004, 300)
    columns = list(t1_cells.TRADE_COLUMNS)
    checked = 0
    for entry in ("don20", "ma10-50"):
        for delay in (0, 1):
            base = run_t1(bars, entry, "sig", delay)
            signal_exits = base.trades[base.trades["exitKind"] == t1_cells.KIND_SIGNAL]
            for index, row in signal_exits.iterrows():
                exit_row = int(row["exitIdx"])
                assert exit_row == int(row["exitSignalIdx"]) + 1 + delay
                alt = run_t1(alter_bar(bars, exit_row), entry, "sig", delay)
                mine = alt.trades[alt.trades["entryIdx"] == row["entryIdx"]]
                assert len(mine) == 1
                pd.testing.assert_frame_equal(
                    base.trades.loc[[index]][columns].reset_index(drop=True),
                    mine[columns].reset_index(drop=True),
                    check_exact=True,
                )
                checked += 1
    assert checked >= 2


# ---------------------------------------------------------------------------------------------------------------------
# 5 to 7: known hindsights of the day book and the flat-bar rule
# ---------------------------------------------------------------------------------------------------------------------

N_TINY = 10
T_TINY = 10
HELD_COIN = 9


def tiny_panel(missing: set[tuple[int, int]]) -> book.Panel:
    """Ten coins on ten days with a real bar everywhere except the (day, coin) pairs of `missing`."""
    t = np.arange(T_TINY, dtype=np.float64)[:, None]
    i = np.arange(N_TINY, dtype=np.float64)[None, :]
    base = 100.0 + i + t
    fields = {
        "open": base.copy(),
        "high": base + 1.0,
        "low": base - 1.0,
        "close": base + 0.5,
        "volume": np.full((T_TINY, N_TINY), 1000.0),
        "quote_volume": 1000.0 * base,
    }
    for arr in fields.values():
        for day, coin in missing:
            arr[day, coin] = np.nan
    return book.Panel(
        days=D0 + np.arange(T_TINY, dtype=np.int64) * DAY_MS,
        symbols=tuple(f"C{j:02d}" for j in range(N_TINY)),
        **fields,
    )


def tiny_inputs() -> tuple[np.ndarray, np.ndarray]:
    """A constant score (coin j scores j) and a constant rank (coin j has rank j + 1), so coin 9 is always a long."""
    score = np.tile(np.arange(N_TINY, dtype=np.float64), (T_TINY, 1))
    rank = np.tile(np.arange(1, N_TINY + 1, dtype=np.float64), (T_TINY, 1))
    return score, rank


def run_tiny(panel: book.Panel) -> book.Book:
    """`book.run_book` of H 1, U 30, q5 and delay 0 with no cost and no funding."""
    r, last_bar = book.daily_returns(panel)
    score, rank = tiny_inputs()
    zeros = np.zeros((T_TINY, N_TINY))
    return book.run_book(panel, r, last_bar, score, rank, zeros, zeros, zeros, H=1, U=30, weights="q5", delay=0)


def test_known_hindsight_the_book_sells_at_the_close_of_d_when_d_plus_1_has_no_bar() -> None:
    # KNOWN HINDSIGHT of the present rule (`book.py` 602-615), documented so that a rule change has to touch this test.
    # `run_book` zeroes a coin's weight after its `last_bar` day and charges the exit on that day's own row, and
    # `last_bar` needs the existence of day d + 1. The existence of the next bar is not known at the close of d, so the
    # order at the close of d differs between two panels that are the same up to d and differ only in day d + 1.
    d = 5
    gone = {(day, HELD_COIN) for day in range(d + 1, T_TINY)}
    stops = tiny_panel(gone)
    reopens = tiny_panel(gone - {(d + 1, HELD_COIN)})
    for name in ("open", "high", "low", "close", "volume", "quote_volume"):
        assert same(getattr(stops, name)[: d + 1], getattr(reopens, name)[: d + 1])
    sale = run_tiny(stops)
    kept = run_tiny(reopens)
    assert sale.traded[d, HELD_COIN] > 0.2
    assert kept.traded[d, HELD_COIN] < 0.2
    assert sale.W[d + 1, HELD_COIN] == 0.0
    assert kept.W[d + 1, HELD_COIN] == pytest.approx(0.25)
    assert sale.exits[d] == 1
    assert kept.exits[d] == 0


def test_known_hindsight_a_goal_is_zeroed_when_the_fill_day_has_no_bar() -> None:
    # KNOWN HINDSIGHT of the present rule (`book.py` 587): `goal = np.where(bar[f], target[t], 0.0)` zeroes the order of
    # the decision at the close of f - 1 when the coin has no bar at the fill open f. Whether the open of f exists is
    # not known at that close. The two panels differ only in the bar of the fill day, and the decision does not differ.
    f = 6
    without = tiny_panel({(f, HELD_COIN)})
    with_bar = tiny_panel(set())
    score, rank = tiny_inputs()
    for panel in (without, with_bar):
        target = book.target_weights(score, rank, book.has_bar(panel), U=30, weights="q5")
        assert target[f - 1, HELD_COIN] == pytest.approx(0.25)
    assert run_tiny(without).W[f, HELD_COIN] == 0.0
    assert run_tiny(with_bar).W[f, HELD_COIN] == pytest.approx(0.25)


def test_the_flat_bar_rule_is_row_local() -> None:
    rows = [
        (D0, 10.0, 11.0, 9.0, 10.5, 100.0, 1050.0),
        (D0 + DAY_MS, 10.0, 10.0, 10.0, 10.0, 0.0, 0.0),
        (D0 + 2 * DAY_MS, 10.0, 11.0, 9.0, 10.5, 0.0, 0.0),
        (D0 + 3 * DAY_MS, 10.0, 10.0, 10.0, 10.0, 5.0, 50.0),
    ]
    frame = pd.DataFrame(rows, columns=["openTime", "open", "high", "low", "close", "volume", "quoteVolume"])
    frame = frame.astype({"openTime": "int64"})
    has = book.has_bar(book.panel_from_frames({"A": frame}))[:, 0]
    # zero volume with open = high = low = close is no bar, a range with zero volume and a flat bar with volume are bars
    assert has.tolist() == [True, False, True, True]
    two = frame.iloc[[1, 3]].reset_index(drop=True)
    alone = book.has_bar(book.panel_from_frames({"A": two}))[:, 0]
    assert alone.tolist() == [False, False, True]


# ---------------------------------------------------------------------------------------------------------------------
# 8 to 13: every-cut tests
# ---------------------------------------------------------------------------------------------------------------------


def test_every_cut_fraction_maps_to_its_own_position() -> None:
    for n in (4, 7, 60, 61, 120):
        fractions = every_cut_fractions(n)
        assert all(0.0 < q < 1.0 for q in fractions)
        assert {max(1, min(n - 1, int(n * q))) for q in fractions} == set(range(1, n))


def test_every_cut_x1_cases_on_160_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    frame = x1_cells.causal_frame(n_days=160, n_coins=14, n_partial=0, n_gaps=0, seed=35_009)
    # `causal_cases` builds its two frames on the declared `CAUSAL_SEED` (a default argument of `causal_frame`). Only
    # the names and the builders of its cases are used here, so its frame builder is replaced while it runs and no
    # generator is built on that seed.
    stand_in_calls: list[int] = []

    def stand_in(*_args: object, **_kwargs: object) -> pd.DataFrame:
        stand_in_calls.append(1)
        return frame.copy()

    monkeypatch.setattr(x1_cells, "causal_frame", stand_in)
    cases = [case for case in x1_cells.causal_cases() if case.name != WIDE_CASE_NAME]
    monkeypatch.undo()
    assert len(stand_in_calls) == 2
    assert len(cases) == 7
    for case in cases:
        full = case.build(frame.copy())
        target_columns = [name for name in full.columns if name.startswith("target_")]
        score_columns = [name for name in full.columns if name.startswith("score_")]
        nonzero_rows = int((full[target_columns].to_numpy() != 0.0).any(axis=1).sum())
        if nonzero_rows < 15:
            finite = np.isfinite(full[score_columns].to_numpy()).any(axis=1) if score_columns else np.array([])
            first = int(np.argmax(finite)) if finite.any() else None
            pytest.fail(f"{case.name}: only {nonzero_rows} rows with a non-zero target, first finite score row {first}")
        run_every_cut(causality.CausalCase(case.name, case.build, frame.copy()), stride=X1_CUT_STRIDE)


def cases_of_t1(monkeypatch: pytest.MonkeyPatch) -> list[causality.CausalCase]:
    """`t1_time_series.causal_cases()` with its frame builder replaced while it runs, so that no generator is built on
    the declared `CASE_SEED` it passes. Only the names and the builders of the cases are used."""
    stand_in_frame = t1_time_series.walk_frame(35_014, 60)
    calls: list[int] = []

    def stand_in(*_args: object, **_kwargs: object) -> pd.DataFrame:
        calls.append(1)
        return stand_in_frame.copy()

    monkeypatch.setattr(t1_time_series, "walk_frame", stand_in)
    cases = t1_time_series.causal_cases()
    monkeypatch.undo()
    assert calls == [1]
    return cases


def test_every_cut_t1_entry_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    cases = {case.name: case for case in cases_of_t1(monkeypatch)}
    specs = (("don20", 60), ("zs20-2", 60), ("rsi14-20", 60), ("ma10-50", 120), ("tsm30", 120))
    for entry, n in specs:
        case = cases[f"t1-entry-{entry}"]
        frame = t1_time_series.walk_frame(35_010, n)
        defined = int(case.build(frame.copy())["defined"].sum())
        assert defined >= (5 if n == 60 else 30), (entry, defined)
        run_every_cut(causality.CausalCase(case.name, case.build, frame))


def test_every_cut_t1_position_case_on_120_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    case = next(c for c in cases_of_t1(monkeypatch) if c.name == "t1-unit-and-position")
    chosen = None
    for seed in (35_011, 35_012, 35_013):
        frame = t1_time_series.walk_frame(seed, 120)
        if (case.build(frame.copy())["tradeEntryIdx"] >= 0).any():
            chosen = frame
            break
    assert chosen is not None, "none of the three seeds gives a trade on 120 rows"
    run_every_cut(causality.CausalCase(case.name, case.build, chosen))


def injected_case(r: int, s: int) -> causality.CausalCase:
    """A 40-row case whose row r depends on the later row s. A cut frame reads row s only if it still holds it."""
    rng = np.random.default_rng([PHASE_SEED_WORD, 12])
    frame = pd.DataFrame({"v": rng.uniform(1.0, 2.0, 40)})
    if s >= len(frame):
        raise ValueError("the row to read must lie inside the uncut frame")

    def build(f: pd.DataFrame) -> pd.DataFrame:
        values = f["v"].to_numpy(dtype=np.float64)
        out = values.copy()
        later = values[s] if s < len(values) else np.nan
        if r < len(values):
            out[r] = values[r] + later
        return pd.DataFrame({"x": out}, index=f.index)

    return causality.CausalCase("injected", build, frame)


def test_every_cut_catches_an_injected_look_ahead_that_three_cuts_miss() -> None:
    with pytest.raises(ValueError):
        injected_case(5, 40)
    # r 5 and s 12: the default cuts 20, 30 and 36 all lie after s, so they do not separate the two rows.
    missed = injected_case(5, 12)
    causality.check_causal(missed, cuts=(0.5, 0.75, 0.9), seed=CHECK_SEED)
    with pytest.raises(causality.CausalityError):
        run_every_cut(missed)
    # r 17 and s 25: the cut at 20 lies between them, so the three default cuts see this one too.
    seen = injected_case(17, 25)
    with pytest.raises(causality.CausalityError):
        causality.check_causal(seen, cuts=(0.5, 0.75, 0.9), seed=CHECK_SEED)
    with pytest.raises(causality.CausalityError):
        run_every_cut(seen)


def test_every_cut_x1_case_u30_of_40_is_not_run() -> None:
    # The 40-coin case needs 24 partial coins of at least 120 days, so at least 141 rows, and its every-cut run on such
    # a frame is left out for its cost (ruling L22). The floor of `causal_frame` of 100 days refuses 60 rows first.
    with pytest.raises(ValueError):
        x1_cells.causal_frame(n_days=60, n_coins=40, n_partial=24, seed=35_019)
