"""Tests for sandbox.book, the book library of study X1, on synthetic arrays only.

The tests share no code with the library. The reference book is plain loops over days, tranches and coins with
dictionaries for holdings, written from the sentences of build brief 21. Hand cases write every number out.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd
import pytest

from r4 import stats as r4_stats
from r4.costs import COIN_SLIPPAGE_BPS
from sandbox import book, costs
from sandbox.measures import HOUR_MS

DAY_MS = 86_400_000
START_DAY = 18_262  # 2020-01-01, an even day number


def _ms(day_number: int) -> int:
    return day_number * DAY_MS


def _panel_from_arrays(
    symbols: list[str],
    o: np.ndarray,
    c: np.ndarray,
    *,
    h: np.ndarray | None = None,
    low: np.ndarray | None = None,
    v: np.ndarray | None = None,
    qv: np.ndarray | None = None,
    start_day: int = START_DAY,
) -> book.Panel:
    t_len = o.shape[0]
    present = np.isfinite(o)
    h = np.fmax(o, c) if h is None else h
    low = np.fmin(o, c) if low is None else low
    v = np.where(present, 1.0, np.nan) if v is None else v
    qv = v * o if qv is None else qv
    return book.Panel(
        days=(start_day + np.arange(t_len, dtype=np.int64)) * DAY_MS,
        symbols=tuple(symbols),
        open=o,
        high=h,
        low=low,
        close=c,
        volume=v,
        quote_volume=qv,
    )


def _hand_panel(
    symbols: list[str], opens: list[list[float | None]], closes: list[list[float | None]], start_day: int = START_DAY
) -> book.Panel:
    t_len = len(opens[0])
    o = np.full((t_len, len(symbols)), np.nan)
    c = np.full((t_len, len(symbols)), np.nan)
    for j in range(len(symbols)):
        for d in range(t_len):
            if opens[j][d] is not None:
                o[d, j] = opens[j][d]
                c[d, j] = closes[j][d]
    return _panel_from_arrays(symbols, o, c, start_day=start_day)


def _run(
    panel: book.Panel,
    score: np.ndarray,
    rank: np.ndarray,
    cost: np.ndarray,
    ro: np.ndarray | None = None,
    ri: np.ndarray | None = None,
    **kw: Any,
) -> book.Book:
    r, last = book.daily_returns(panel)
    zero = np.zeros(panel.open.shape)
    return book.run_book(
        panel, r, last, score, rank, cost, zero if ro is None else ro, zero if ri is None else ri, **kw
    )


def _same(actual: np.ndarray, expected: np.ndarray, atol: float = 1e-12) -> None:
    """Same shape, same NaN pattern, same values to `atol`."""
    actual = np.asarray(actual, dtype=np.float64)
    expected = np.asarray(expected, dtype=np.float64)
    assert actual.shape == expected.shape
    assert (np.isnan(actual) == np.isnan(expected)).all()
    np.testing.assert_allclose(actual[~np.isnan(actual)], expected[~np.isnan(expected)], rtol=0.0, atol=atol)


# The slow reference book: plain loops, dictionaries for holdings.


def _ref_return(o: list[list[float]], c: list[list[float]], d: int, i: int) -> tuple[float, bool]:
    """R(d) and last_bar: open to open when the next day has a bar, close over open otherwise."""
    if not math.isfinite(o[d][i]):
        return math.nan, False
    if d + 1 < len(o) and math.isfinite(o[d + 1][i]):
        return o[d + 1][i] / o[d][i] - 1.0, False
    return c[d][i] / o[d][i] - 1.0, True


def _ref_target(
    t: int,
    o: list[list[float]],
    score: list[list[float]],
    rank: list[list[float]],
    symbols: list[str],
    u: int,
    weights: str,
) -> dict[int, float]:
    n_coins = len(symbols)
    if weights == "ew":
        cands = [i for i in range(n_coins) if rank[t][i] <= u and math.isfinite(o[t][i])]
        return {i: 1.0 / len(cands) for i in cands}
    cands = [i for i in range(n_coins) if rank[t][i] <= u and math.isfinite(score[t][i])]
    n = len(cands)
    if n < 10:
        return {}
    cands.sort(key=lambda i: (-score[t][i], symbols[i]))
    out: dict[int, float] = {}
    if weights == "q5":
        k = math.ceil(n / 5)
        for position, i in enumerate(cands):
            if position < k:
                out[i] = 0.5 / k
            elif position >= n - k:
                out[i] = -0.5 / k
        return out
    raw = {i: (n + 1) / 2 - (position + 1) for position, i in enumerate(cands)}
    total = sum(abs(v) for v in raw.values())
    return {i: v / total for i, v in raw.items() if v != 0.0}


def _ref_book(
    o: np.ndarray,
    c: np.ndarray,
    score: np.ndarray,
    rank: np.ndarray,
    cost: np.ndarray,
    rate_open: np.ndarray,
    rate_intraday: np.ndarray,
    day_number: np.ndarray,
    symbols: list[str],
    *,
    h: int,
    u: int,
    weights: str,
    delay: int,
) -> dict[str, Any]:
    t_len, n_coins = o.shape
    ol, cl, sl, rl = o.tolist(), c.tolist(), score.tolist(), rank.tolist()
    kl, rol, ril = cost.tolist(), rate_open.tolist(), rate_intraday.tolist()
    gross = [0.0] * t_len
    cost_out = [0.0] * t_len
    funding = [0.0] * t_len
    exits = [0] * t_len
    w_book = [[0.0] * n_coins for _ in range(t_len)]
    traded = [[0.0] * n_coins for _ in range(t_len)]
    first: int | None = None
    for k in range(h):
        w_prev: dict[int, float] = {}
        left_prev: set[int] = set()
        for d in range(t_len):
            before_exit: dict[int, float] = {}
            if d > 0:
                for i, weight in w_prev.items():
                    r_prev, _ = _ref_return(ol, cl, d - 1, i)
                    before_exit[i] = weight * (1.0 + r_prev)
            arriving = {i: v for i, v in before_exit.items() if i not in left_prev}
            t = d - 1 - delay
            if t >= 0 and int(day_number[t]) % h == k:
                target = _ref_target(t, ol, sl, rl, symbols, u, weights)
                target = {i: v for i, v in target.items() if math.isfinite(ol[d][i]) and v != 0.0}
                for i in set(target) | set(arriving):
                    amount = abs(target.get(i, 0.0) - arriving.get(i, 0.0))
                    traded[d][i] += amount
                    cost_out[d] += amount * kl[t][i]
                w = dict(target)
            else:
                w = dict(arriving)
            for i, notional in before_exit.items():
                funding[d] += rol[d][i] * notional
            for i, weight in w.items():
                funding[d] += ril[d][i] * weight
            if w and (first is None or d < first):
                first = d
            left_now: set[int] = set()
            for i, weight in w.items():
                r, is_last = _ref_return(ol, cl, d, i)
                gross[d] += weight * r
                w_book[d][i] += weight
                if is_last and d != t_len - 1:
                    notional = abs(weight * (1.0 + r))
                    cost_out[d] += notional * kl[max(d - 1, 0)][i]
                    traded[d][i] += notional
                    exits[d] += 1
                    left_now.add(i)
            w_prev, left_prev = w, left_now
    return {
        "gross": np.array(gross) / h,
        "cost": np.array(cost_out) / h,
        "funding": np.array(funding) / h,
        "W": np.array(w_book) / h,
        "traded": np.array(traded) / h,
        "exits": np.array(exits),
        "first_invested": first,
    }


# Random ragged markets for the comparison with the reference.


def _random_market(rng: np.random.Generator) -> dict[str, Any]:
    t_len = int(rng.integers(5, 13)) + int(rng.integers(60, 121))
    n_coins = int(rng.integers(12, 31))
    steps = rng.normal(0.0, 0.03, (t_len, n_coins))
    o = 100.0 * np.exp(np.cumsum(steps, axis=0))
    c = o * np.exp(rng.normal(0.0, 0.02, (t_len, n_coins)))
    alive = np.ones((t_len, n_coins), dtype=bool)
    for i in range(n_coins):
        if rng.random() < 0.4:
            alive[: int(rng.integers(1, max(2, t_len // 2))), i] = False
        if rng.random() < 0.3:
            alive[int(rng.integers(t_len // 2, t_len)) :, i] = False
    alive &= rng.random((t_len, n_coins)) > 0.04
    flat = alive & (rng.random((t_len, n_coins)) < 0.02)
    present = alive & ~flat
    return {
        "o": np.where(present, o, np.nan),
        "c": np.where(present, c, np.nan),
        "alive": alive,
        "flat": flat,
        "raw_o": o,
        "raw_c": c,
        "t_len": t_len,
        "n_coins": n_coins,
    }


def _random_inputs(rng: np.random.Generator, t_len: int, n_coins: int) -> dict[str, np.ndarray]:
    score = np.round(rng.normal(0.0, 1.0, (t_len, n_coins)), 1)
    score[rng.random((t_len, n_coins)) < 0.12] = np.nan
    ties = rng.random(t_len) < 0.2
    score[ties] = np.round(score[ties], 0)
    rank = np.array([rng.permutation(n_coins) + 1.0 for _ in range(t_len)])
    rank[rng.random((t_len, n_coins)) < 0.08] = np.nan
    cost = rng.uniform(0.0005, 0.004, (t_len, n_coins))
    rate_open = np.where(rng.random((t_len, n_coins)) < 0.3, 0.0, rng.normal(0.0, 0.001, (t_len, n_coins)))
    rate_intraday = np.where(rng.random((t_len, n_coins)) < 0.3, 0.0, rng.normal(0.0, 0.0005, (t_len, n_coins)))
    return {"score": score, "rank": rank, "cost": cost, "ro": rate_open, "ri": rate_intraday}


def test_book_equals_the_slow_reference_on_random_ragged_panels() -> None:
    rng = np.random.default_rng(20261203)
    investing = 0
    exited = 0
    flat_days = 0
    for case in range(40):
        market = _random_market(rng)
        t_len, n_coins = market["t_len"], market["n_coins"]
        symbols = [f"C{i:02d}USDT" for i in range(n_coins)]
        inputs = _random_inputs(rng, t_len, n_coins)
        panel = _panel_from_arrays(symbols, market["o"], market["c"])
        r, last = book.daily_returns(panel)
        for d in range(t_len):
            for i in range(n_coins):
                ref_r, ref_last = _ref_return(market["o"].tolist(), market["c"].tolist(), d, i)
                assert (math.isnan(ref_r) and math.isnan(r[d, i])) or r[d, i] == pytest.approx(ref_r, abs=1e-15)
                assert bool(last[d, i]) == ref_last
        u = [12, 20, 100][case % 3]
        day_number = panel.days // DAY_MS
        for h in (1, 7, 28):
            for weights in ("q5", "rk", "ew"):
                for delay in (0, 1):
                    got = book.run_book(
                        panel,
                        r,
                        last,
                        inputs["score"],
                        inputs["rank"],
                        inputs["cost"],
                        inputs["ro"],
                        inputs["ri"],
                        H=h,
                        U=u,
                        weights=weights,
                        delay=delay,
                    )
                    ref = _ref_book(
                        market["o"],
                        market["c"],
                        inputs["score"],
                        inputs["rank"],
                        inputs["cost"],
                        inputs["ro"],
                        inputs["ri"],
                        day_number,
                        symbols,
                        h=h,
                        u=u,
                        weights=weights,
                        delay=delay,
                    )
                    label = (case, h, weights, delay)
                    for name in ("gross", "cost", "funding", "W", "traded"):
                        np.testing.assert_allclose(
                            getattr(got, name), ref[name], rtol=0.0, atol=1e-12, err_msg=str(label)
                        )
                    assert got.exits.tolist() == ref["exits"].tolist(), label
                    assert got.first_invested == ref["first_invested"], label
                    investing += got.first_invested is not None
                    exited += int(got.exits.sum() > 0)
                    flat_days += int((np.abs(got.W).sum(axis=1) == 0).sum())
    # The comparison must not be vacuous: books invest, coins leave by the missing-bar rule, some days are flat.
    assert investing > 500
    assert exited > 300
    assert flat_days > 1000


# By hand: the daily returns.


def test_daily_returns_by_hand() -> None:
    panel = _hand_panel(
        ["A", "B"],
        [[100.0, 110.0, 99.0, 99.0], [50.0, 60.0, None, 70.0]],
        [[101.0, 108.0, 100.0, 90.0], [55.0, 66.0, None, 63.0]],
    )
    r, last = book.daily_returns(panel)
    # A: open to open on days 0 to 2 (110 / 100, 99 / 110, 99 / 99), close over open on its last day (90 / 99).
    assert r[:, 0].tolist() == pytest.approx([0.1, -0.1, 0.0, 90.0 / 99.0 - 1.0], abs=1e-12)
    assert last[:, 0].tolist() == [False, False, False, True]
    # B: open to open on day 0 (60 / 50), no bar on day 2 so day 1 earns close over open (66 / 60), day 2 has no
    # value, day 3 is the last day (63 / 70 - 1).
    assert r[0, 1] == pytest.approx(0.2, abs=1e-12)
    assert r[1, 1] == pytest.approx(0.1, abs=1e-12)
    assert math.isnan(r[2, 1])
    assert r[3, 1] == pytest.approx(-0.1, abs=1e-12)
    assert last[:, 1].tolist() == [False, True, False, True]


# By hand: a target coin with no bar at the fill.


def test_target_coin_without_a_bar_at_the_fill_gets_weight_zero_and_the_rest_are_not_rescaled() -> None:
    panel = _hand_panel(
        ["A", "B", "C"],
        [[100.0, 100.0, 110.0], [50.0, 50.0, 50.0], [200.0, None, 200.0]],
        [[100.0, 100.0, 110.0], [50.0, 50.0, 50.0], [240.0, None, 200.0]],
    )
    t_len = 3
    score = np.zeros((t_len, 3))
    rank = np.tile([1.0, 2.0, 3.0], (t_len, 1))
    cost = np.array([[0.001, 0.002, 0.003], [0.01, 0.02, 0.03], [0.0, 0.0, 0.0]])
    got = _run(panel, score, rank, cost, H=1, U=10, weights="ew", delay=0)
    # Decision day 0: A, B, C each 1 / 3. C has no bar on day 1, so on day 1 the book is A 1 / 3, B 1 / 3, C 0.
    # Decision day 1: only A and B have a bar, so 1 / 2 each, filled on day 2.
    np.testing.assert_allclose(got.W[1], [1 / 3, 1 / 3, 0.0], atol=1e-15)
    np.testing.assert_allclose(got.W[2], [0.5, 0.5, 0.0], atol=1e-15)
    # Day 1 gross: A earns 110 / 100 - 1 = 0.1 on 1 / 3. C (R 0.2 on day 0) is not held.
    assert got.gross.tolist() == pytest.approx([0.0, 0.1 / 3.0, 0.0], abs=1e-15)
    # Day 1 cost: (1 / 3) of A at the day 0 cost 0.001 plus (1 / 3) of B at 0.002.
    # Day 2 cost: A trades |1 / 2 - (1 / 3) 1.1| = 2 / 15 at 0.01, B trades |1 / 2 - 1 / 3| = 1 / 6 at 0.02.
    assert got.cost.tolist() == pytest.approx(
        [0.0, (1 / 3) * 0.001 + (1 / 3) * 0.002, (2 / 15) * 0.01 + (1 / 6) * 0.02], abs=1e-15
    )
    np.testing.assert_allclose(got.traded[1], [1 / 3, 1 / 3, 0.0], atol=1e-15)
    np.testing.assert_allclose(got.traded[2], [2 / 15, 1 / 6, 0.0], atol=1e-15)
    assert got.exits.tolist() == [0, 0, 0]
    assert got.first_invested == 1


# By hand: a missing-bar exit, its cost, the zero notional until the next rebuild, the last day.


def test_missing_bar_exit_cost_zero_notional_until_rebuild_and_the_last_day() -> None:
    # H = 2, ew, delay 0, day 0 has an even day number, so tranche 0 decides on days 0, 2, 4 and tranche 1 on 1, 3.
    panel = _hand_panel(
        ["A", "B"],
        [[100.0] * 6, [100.0, 100.0, 100.0, None, 100.0, 100.0]],
        [[100.0] * 6, [100.0, 100.0, 120.0, None, 100.0, 110.0]],
    )
    rank = np.tile([1.0, 2.0], (6, 1))
    cost = np.tile([0.01, 0.02], (6, 1))
    got = _run(panel, np.zeros((6, 2)), rank, cost, H=2, U=10, weights="ew", delay=0)
    # B: R(2) = 120 / 100 - 1 = 0.2 on its last bar (no bar on day 3), R(5) = 110 / 100 - 1 = 0.1 on the last day.
    # Tranche 0 holds A and B at 1 / 2 from day 1. Tranche 1 buys them at the open of day 2.
    # Day 2: both tranches earn 0.5 * 0.2 = 0.1 from B. Each sells B at the close: notional 0.5 * 1.2 = 0.6 at the
    # cost 0.02 of day 1, 0.012, counted once per tranche (2 exits). Tranche 1 also pays 0.5 * 0.01 + 0.5 * 0.02.
    # Day 3: tranche 0 rebuilds, B has no bar so B is 0, A is 1 / 2 and trades 0. B arrives at zero.
    # Day 4: tranche 1 rebuilds with only A as a candidate (B had no bar on day 3): A 1, trades 1 / 2 at 0.01.
    # Day 5: tranche 0 rebuilds, B arrives at zero and is bought at 1 / 2 (cost 0.01). Day 5 is the last day, so
    # B's last bar there pays no exit cost and is not counted.
    np.testing.assert_allclose(got.gross, [0.0, 0.0, 0.1, 0.0, 0.0, 0.025], atol=1e-15)
    np.testing.assert_allclose(
        got.cost, [0.0, 0.015 / 2, (0.012 + 0.015 + 0.012) / 2, 0.0, 0.005 / 2, 0.01 / 2], atol=1e-15
    )
    np.testing.assert_allclose(
        got.W, [[0, 0], [0.25, 0.25], [0.5, 0.5], [0.5, 0.0], [0.75, 0.0], [0.75, 0.25]], atol=1e-15
    )
    np.testing.assert_allclose(
        got.traded,
        [[0, 0], [0.25, 0.25], [0.25, (0.6 + 0.5 + 0.6) / 2], [0, 0], [0.25, 0], [0, 0.25]],
        atol=1e-15,
    )
    assert got.exits.tolist() == [0, 0, 2, 0, 0, 0]
    assert got.first_invested == 1


def test_a_coin_that_left_stays_out_until_the_tranches_next_rebuild_even_with_a_bar() -> None:
    # H = 3, day 0 has a day number divisible by 3. B has a bar on days 0, 1, 3, 4 and none on day 2.
    panel = _hand_panel(
        ["A", "B"],
        [[100.0] * 5, [100.0, 100.0, None, 100.0, 105.0]],
        [[100.0] * 5, [100.0, 110.0, None, 100.0, 105.0]],
        start_day=18_261,
    )
    rank = np.tile([1.0, 2.0], (5, 1))
    cost = np.tile([0.01, 0.02], (5, 1))
    got = _run(panel, np.zeros((5, 2)), rank, cost, H=3, U=10, weights="ew", delay=0)
    # Tranche 0 buys A and B at 1 / 2 on day 1, B earns 110 / 100 - 1 = 0.1 and leaves at the close of day 1
    # (notional 0.5 * 1.1 = 0.55, cost 0.55 * 0.02). B has a bar again on day 3 (R = 105 / 100 - 1 = 0.05) but
    # tranche 0 does not hold it until its rebuild on day 4, where it buys B at 1 / 2 (cost 0.01) with no exit cost
    # on the last day. Tranche 1 fills on day 2 (B has no bar) with A 1 / 2. Tranche 2 fills on day 3 with A alone
    # (B had no bar on day 2) at 1.
    np.testing.assert_allclose(got.gross, [0.0, 0.05 / 3, 0.0, 0.0, 0.0], atol=1e-15)
    np.testing.assert_allclose(got.cost, [0.0, (0.015 + 0.011) / 3, 0.005 / 3, 0.01 / 3, 0.01 / 3], atol=1e-15)
    np.testing.assert_allclose(
        got.W,
        [[0, 0], [0.5 / 3, 0.5 / 3], [1 / 3, 0.0], [2 / 3, 0.0], [2 / 3, 0.5 / 3]],
        atol=1e-15,
    )
    np.testing.assert_allclose(
        got.traded,
        [[0, 0], [0.5 / 3, 1.05 / 3], [0.5 / 3, 0.0], [1 / 3, 0.0], [0.0, 0.5 / 3]],
        atol=1e-15,
    )
    assert got.exits.tolist() == [0, 1, 0, 0, 0]
    assert got.first_invested == 1


# By hand: funding.


def test_funding_at_midnight_on_the_notional_before_the_trade_and_intraday_on_the_weight_after_it() -> None:
    panel = _hand_panel(
        ["A", "B"],
        [[100.0, 100.0, 120.0, 120.0], [50.0, 50.0, None, 50.0]],
        [[100.0, 100.0, 120.0, 120.0], [50.0, 60.0, None, 50.0]],
    )
    rank = np.tile([1.0, 2.0], (4, 1))
    ro = np.array([[0.1, 0.1], [0.001, 0.002], [0.003, 0.004], [0.005, 0.006]])
    ri = np.array([[0.2, 0.2], [0.01, 0.02], [0.03, 0.04], [0.05, 0.06]])
    got = _run(panel, np.zeros((4, 2)), rank, np.zeros((4, 2)), ro, ri, H=1, U=10, weights="ew", delay=0)
    # Day 0 holds nothing, so no rate is paid. Day 1: nothing arrives, the weights after the trade are 1 / 2 and
    # 1 / 2, so 0.5 * 0.01 + 0.5 * 0.02.
    # Day 2: A arrives at 0.5 * 1.2 = 0.6 and B at 0.5 * 1.2 = 0.6 (B leaves at the close of day 1 but the 00:00
    # settlement still sees it): 0.003 * 0.6 + 0.004 * 0.6. After the trade only A remains, at 0.5: 0.03 * 0.5.
    # Day 3: A arrives at 0.5 * (1 + 0) = 0.5, B at zero: 0.005 * 0.5. Only A is a candidate (B had no bar on day
    # 2), so A is 1: 0.05 * 1.
    np.testing.assert_allclose(
        got.funding,
        [0.0, 0.5 * 0.01 + 0.5 * 0.02, 0.003 * 0.6 + 0.004 * 0.6 + 0.03 * 0.5, 0.005 * 0.5 + 0.05 * 1.0],
        atol=1e-15,
    )
    np.testing.assert_allclose(got.gross, [0.0, 0.5 * 0.2 + 0.5 * 0.2, 0.0, 0.0], atol=1e-15)


def test_a_short_pays_a_negative_rate_as_a_receipt_sign() -> None:
    # A long pays a positive rate, so a short notional receives it: notional times rate keeps its sign.
    symbols = [f"C{i:02d}USDT" for i in range(10)]
    panel = _panel_from_arrays(symbols, np.full((3, 10), 100.0), np.full((3, 10), 100.0))
    score = np.tile(np.arange(10.0, 0.0, -1.0), (3, 1))
    rank = np.tile(np.arange(1.0, 11.0), (3, 1))
    ri = np.zeros((3, 10))
    ri[1, 0] = 0.01
    ri[1, 9] = 0.01
    got = _run(panel, score, rank, np.zeros((3, 10)), None, ri, H=1, U=10, weights="q5", delay=0)
    # n = 10, k = 2: coin 0 is long 0.25 and coin 9 is short 0.25 (rank-weight q5 puts 0.25 on each of 2 coins).
    # Day 1: 0.25 * 0.01 for the long and -0.25 * 0.01 for the short, net zero.
    assert got.funding[1] == pytest.approx(0.0, abs=1e-15)
    ri[1, 9] = 0.0
    got = _run(panel, score, rank, np.zeros((3, 10)), None, ri, H=1, U=10, weights="q5", delay=0)
    assert got.funding[1] == pytest.approx(0.25 * 0.01, abs=1e-15)


# By hand: the weights.


def _ranked_panel(n_coins: int, t_len: int) -> tuple[book.Panel, np.ndarray]:
    symbols = [f"C{i:02d}USDT" for i in range(n_coins)]
    panel = _panel_from_arrays(symbols, np.full((t_len, n_coins), 100.0), np.full((t_len, n_coins), 100.0))
    return panel, np.tile(np.arange(1.0, n_coins + 1.0), (t_len, 1))


def test_q5_with_eleven_candidates_and_ties_broken_by_symbol() -> None:
    panel, rank = _ranked_panel(11, 3)
    score = np.full((3, 11), np.nan)
    # Sorted by score descending with ties by symbol: c0 9, c1 8, c2 7, c3 7 (tie), c4 5, c5 4, c6 3, c7 0, c8 0
    # (tie), c9 -1, c10 -2. n = 11 so k = ceil(11 / 5) = 3: top c0, c1, c2 (c2 beats c3 by symbol), bottom the last
    # three positions 9 to 11 = c8 (c7 is ahead of c8 by symbol), c9, c10.
    score[0] = [9, 8, 7, 7, 5, 4, 3, 0, 0, -1, -2]
    cost = np.full((3, 11), 0.001)
    got = _run(panel, score, rank, cost, H=1, U=100, weights="q5", delay=0)
    expected = np.array([1, 1, 1, 0, 0, 0, 0, 0, -1, -1, -1]) * (0.5 / 3)
    np.testing.assert_allclose(got.W[1], expected, atol=1e-15)
    assert got.W[1].sum() == pytest.approx(0.0, abs=1e-15)
    assert np.abs(got.W[1]).sum() == pytest.approx(1.0, abs=1e-15)
    # The next day's scores are all missing: zero candidates, the tranche goes flat at the fill and sells.
    np.testing.assert_allclose(got.W[2], 0.0, atol=1e-15)
    np.testing.assert_allclose(got.traded[2], np.abs(expected), atol=1e-15)
    assert got.cost.tolist() == pytest.approx([0.0, 0.001, 0.001], abs=1e-15)


def test_rk_weights_of_ten_candidates_and_fewer_than_ten_candidates_is_flat() -> None:
    panel, rank = _ranked_panel(10, 4)
    score = np.tile(np.arange(10.0, 0.0, -1.0), (4, 1))
    score[1, 9] = np.nan  # nine candidates on the second decision day
    cost = np.full((4, 10), 0.001)
    got = _run(panel, score, rank, cost, H=1, U=10, weights="rk", delay=0)
    # n = 10: raw (11 / 2) - position = 4.5, 3.5, ..., -4.5 with an absolute sum of 25.
    expected = np.array([4.5, 3.5, 2.5, 1.5, 0.5, -0.5, -1.5, -2.5, -3.5, -4.5]) / 25.0
    np.testing.assert_allclose(got.W[1], expected, atol=1e-15)
    # Nine candidates: flat tranche, the old weights are sold at the cost 0.001 of the decision day.
    np.testing.assert_allclose(got.W[2], 0.0, atol=1e-15)
    np.testing.assert_allclose(got.traded[2], np.abs(expected), atol=1e-15)
    assert got.cost[2] == pytest.approx(0.001, abs=1e-15)
    np.testing.assert_allclose(got.W[3], expected, atol=1e-15)


def test_rk_weights_of_five_candidates() -> None:
    # The target rule alone, with the minimum lowered (a run_book book needs 10 candidates).
    score = np.array([[5.0, 4.0, 3.0, 2.0, 1.0]])
    rank = np.array([[1.0, 2.0, 3.0, 4.0, 5.0]])
    out = book.target_weights(score, rank, np.ones((1, 5), dtype=bool), U=5, weights="rk", min_candidates=2)
    # raw = 3 - position = 2, 1, 0, -1, -2, absolute sum 6.
    np.testing.assert_allclose(out[0], [1 / 3, 1 / 6, 0.0, -1 / 6, -1 / 3], atol=1e-15)
    flat = book.target_weights(score, rank, np.ones((1, 5), dtype=bool), U=5, weights="rk")
    assert (flat == 0.0).all()


def test_ew_has_no_minimum_and_ignores_the_score() -> None:
    score = np.array([[np.nan, 3.0, np.nan]])
    rank = np.array([[1.0, 2.0, 3.0]])
    bar = np.array([[True, True, False]])
    out = book.target_weights(score, rank, bar, U=3, weights="ew")
    np.testing.assert_allclose(out[0], [0.5, 0.5, 0.0], atol=1e-15)
    out = book.target_weights(score, rank, bar, U=1, weights="ew")
    np.testing.assert_allclose(out[0], [1.0, 0.0, 0.0], atol=1e-15)


def test_drift_without_renormalisation_over_three_days_and_mirror() -> None:
    # H = 4 with day 0 divisible by 4: tranche k decides on day k. Tranche 0 buys A and B at 1 / 2 on day 1 and
    # keeps its units through days 2, 3 and 4 (no rebuild fits in the panel).
    panel = _hand_panel(
        ["A", "B"],
        [[100.0, 100.0, 110.0, 132.0, 66.0], [100.0] * 5],
        [[100.0, 100.0, 110.0, 132.0, 66.0], [100.0] * 5],
        start_day=18_260,
    )
    rank = np.tile([1.0, 2.0], (5, 1))
    got = _run(panel, np.zeros((5, 2)), rank, np.zeros((5, 2)), H=4, U=10, weights="ew", delay=0)
    # R_A = 0, 0.1 (110 / 100), 0.2 (132 / 110), -0.5 (66 / 132), 0. A's weights per tranche:
    # day 1 [0.5], day 2 [0.55, 0.5], day 3 [0.66, 0.6, 0.5], day 4 [0.33, 0.3, 0.25, 0.5] (each times 1 / 4).
    np.testing.assert_allclose(got.W[:, 0], [0.0, 0.5 / 4, 1.05 / 4, 1.76 / 4, 1.38 / 4], atol=1e-14)
    np.testing.assert_allclose(got.W[:, 1], [0.0, 0.5 / 4, 1.0 / 4, 1.5 / 4, 2.0 / 4], atol=1e-14)
    np.testing.assert_allclose(got.gross, [0.0, 0.5 * 0.1 / 4, 1.05 * 0.2 / 4, -1.76 * 0.5 / 4, 0.0], atol=1e-14)
    flipped = book.mirror(got)
    np.testing.assert_allclose(flipped.gross, -got.gross, atol=0.0)
    np.testing.assert_allclose(flipped.funding, -got.funding, atol=0.0)
    np.testing.assert_allclose(flipped.W, -got.W, atol=0.0)
    assert (flipped.cost == got.cost).all()
    assert (flipped.traded == got.traded).all()
    assert (flipped.exits == got.exits).all()
    assert flipped.first_invested == got.first_invested


def test_run_book_refuses_bad_arguments() -> None:
    panel, rank = _ranked_panel(10, 4)
    score = np.zeros((4, 10))
    cost = np.zeros((4, 10))
    for kw in ({"H": 0}, {"U": 0}, {"weights": "x"}, {"delay": 2}):
        args: dict[str, Any] = {"H": 1, "U": 10, "weights": "ew", "delay": 0}
        args.update(kw)
        with pytest.raises(ValueError):
            _run(panel, score, rank, cost, **args)
    with pytest.raises(ValueError):
        _run(panel, score[:, :5], rank, cost, H=1, U=10, weights="ew", delay=0)
    bad_cost = cost.copy()
    bad_cost[0, 0] = np.nan
    with pytest.raises(ValueError):
        _run(panel, score, rank, bad_cost, H=1, U=10, weights="ew", delay=0)


# Panel.


def _frame(rows: list[tuple[int, float, float, float, float, float, float]]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["openTime", "open", "high", "low", "close", "volume", "quoteVolume"])


def test_panel_from_frames_builds_the_grid_and_treats_flat_zero_volume_bars_as_missing() -> None:
    d0 = _ms(START_DAY)
    frames = {
        "BBBUSDT": _frame(
            [(d0 + DAY_MS, 5.0, 6.0, 4.0, 5.5, 10.0, 55.0), (d0 + 2 * DAY_MS, 5.0, 5.0, 5.0, 5.0, 0.0, 0.0)]
        ),
        "AAAUSDT": _frame(
            [
                (d0, 1.0, 2.0, 0.5, 1.5, 3.0, 4.5),
                (d0 + DAY_MS, 1.5, 2.5, 1.0, 2.0, 4.0, 8.0),
                (d0 + 3 * DAY_MS, 2.0, 2.0, 2.0, 2.0, 1.0, 2.0),
            ]
        ),
    }
    panel = book.panel_from_frames(frames)
    assert panel.symbols == ("AAAUSDT", "BBBUSDT")
    assert panel.days.tolist() == [d0 + k * DAY_MS for k in range(4)]
    nan = math.nan
    np.testing.assert_array_equal(panel.open, np.array([[1.0, nan], [1.5, 5.0], [nan, nan], [2.0, nan]]), strict=False)
    assert np.isnan(panel.high[2, 1]) and np.isnan(panel.volume[2, 1]) and np.isnan(panel.quote_volume[2, 1])
    assert panel.close[1, 1] == 5.5 and panel.low[1, 1] == 4.0 and panel.quote_volume[1, 1] == 55.0
    assert book.has_bar(panel).tolist() == [[True, False], [True, True], [False, False], [True, False]]


def test_panel_from_frames_refuses_bad_input() -> None:
    d0 = _ms(START_DAY)
    good = [(d0, 1.0, 2.0, 0.5, 1.5, 3.0, 4.5)]
    with pytest.raises(ValueError):
        book.panel_from_frames({})
    with pytest.raises(ValueError):
        book.panel_from_frames({"A": _frame([(d0 + HOUR_MS, 1.0, 2.0, 0.5, 1.5, 3.0, 4.5)])})
    with pytest.raises(ValueError):
        book.panel_from_frames({"A": _frame([*good, *good])})
    with pytest.raises(ValueError):
        book.panel_from_frames({"A": _frame([(d0, 0.0, 2.0, 0.5, 1.5, 3.0, 4.5)])})
    with pytest.raises(ValueError):
        book.panel_from_frames({"A": _frame([(d0, 1.0, math.nan, 0.5, 1.5, 3.0, 4.5)])})
    with pytest.raises(ValueError):
        book.panel_from_frames({"A": _frame([(d0, 1.0, math.inf, 0.5, 1.5, 3.0, 4.5)])})
    with pytest.raises(ValueError):
        book.panel_from_frames({"A": pd.DataFrame({"openTime": [d0]})})
    with pytest.raises(ValueError):
        book.panel_from_frames({"A": _frame([])})


def test_panel_from_frames_matches_the_generator_on_random_markets() -> None:
    rng = np.random.default_rng(7)
    for _ in range(5):
        market = _random_market(rng)
        t_len, n_coins = market["t_len"], market["n_coins"]
        frames = {}
        for i in range(n_coins):
            rows = []
            for d in range(t_len):
                if market["alive"][d, i]:
                    o, c = float(market["raw_o"][d, i]), float(market["raw_c"][d, i])
                    if market["flat"][d, i]:
                        rows.append((_ms(START_DAY + d), o, o, o, o, 0.0, 0.0))
                    else:
                        rows.append((_ms(START_DAY + d), o, max(o, c), min(o, c), c, 2.0, 2.0 * o))
            frames[f"C{i:02d}USDT"] = _frame(rows) if rows else _frame([])
        used = [name for name, frame in frames.items() if len(frame)]
        panel = book.panel_from_frames({name: frames[name] for name in used})
        first = min(int(frames[name]["openTime"].min()) for name in used)
        offset = (first - _ms(START_DAY)) // DAY_MS
        last = max(int(frames[name]["openTime"].max()) for name in used)
        span = (last - first) // DAY_MS + 1
        assert len(panel.days) == span
        for j, name in enumerate(panel.symbols):
            i = int(name[1:3])
            expected = market["o"][offset : offset + span, i]
            np.testing.assert_array_equal(panel.open[:, j], expected, strict=False)


# Signals against loops.


def _signal_market(rng: np.random.Generator, *, flat_btc: bool = False) -> book.Panel:
    t_len, n_coins = 300, 6
    steps = rng.normal(0.0, 0.02, (t_len, n_coins))
    o = 100.0 * np.exp(np.cumsum(steps, axis=0))
    c = o * np.exp(rng.normal(0.0, 0.015, (t_len, n_coins)))
    h = np.fmax(o, c) * (1.0 + rng.uniform(0.0, 0.01, (t_len, n_coins)))
    low = np.fmin(o, c) * (1.0 - rng.uniform(0.0, 0.01, (t_len, n_coins)))
    if flat_btc:
        o[150:216, 0] = 100.0
        c[150:216, 0] = 100.0
        h[150:216, 0] = 100.0
        low[150:216, 0] = 100.0
    o[100, 1] = c[100, 1] = h[100, 1] = low[100, 1] = np.nan  # a bar missing inside a window
    o[240, 2] = c[240, 2] = h[240, 2] = low[240, 2] = np.nan  # inside the skip days of later days
    o[70, 0] = c[70, 0] = h[70, 0] = low[70, 0] = np.nan  # BTC missing
    o[20:23, 3] = c[20:23, 3] = h[20:23, 3] = low[20:23, 3] = np.nan  # inside a beta window
    o[:30, 4] = c[:30, 4] = h[:30, 4] = low[:30, 4] = np.nan  # a late listing
    symbols = ["BTCUSDT", "C01USDT", "C02USDT", "C03USDT", "C04USDT", "C05USDT"]
    panel = _panel_from_arrays(symbols, o, c, h=h, low=low)
    return panel


def _ref_signal(panel: book.Panel, kind: str, length: int, skip: int) -> np.ndarray:
    o, c, h = panel.open.tolist(), panel.close.tolist(), panel.high.tolist()
    t_len, n_coins = panel.open.shape
    b = panel.symbols.index("BTCUSDT")
    out = np.full((t_len, n_coins), np.nan)

    def has(d: int, i: int) -> bool:
        return math.isfinite(o[d][i])

    def lr(d: int, i: int) -> float:
        return math.log(c[d][i] / o[d][i])

    beta_cache: dict[tuple[int, int], float | None] = {}

    def beta(i: int, j: int) -> float | None:
        if (i, j) not in beta_cache:
            xs = [lr(d, b) for d in range(j - 60, j)]
            ys = [lr(d, i) for d in range(j - 60, j)]
            if max(xs) == min(xs):
                beta_cache[(i, j)] = None
            else:
                mx, my = sum(xs) / 60, sum(ys) / 60
                sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
                sxx = sum((x - mx) ** 2 for x in xs)
                beta_cache[(i, j)] = sxy / sxx
        return beta_cache[(i, j)]

    need = length + skip + (60 if kind == "res" else 0)
    for t in range(need - 1, t_len):
        first = t - need + 1
        for i in range(n_coins):
            if kind == "res" and i == b:
                continue
            if not all(has(d, i) for d in range(first, t + 1)):
                continue
            if kind == "res" and not all(has(d, b) for d in range(first, t + 1)):
                continue
            window = range(t - skip - length + 1, t - skip + 1)
            if kind == "ret":
                out[t, i] = sum(lr(j, i) for j in window)
            elif kind == "high":
                out[t, i] = math.log(c[t - skip][i] / max(h[j][i] for j in window))
            else:
                total = 0.0
                for j in window:
                    be = beta(i, j)
                    if be is None:
                        total = math.nan
                        break
                    total += lr(j, i) - be * lr(j, b)
                out[t, i] = total
    return out


@pytest.mark.parametrize("flat_btc", [False, True])
def test_signals_equal_a_loop_including_the_nan_pattern(flat_btc: bool) -> None:
    panel = _signal_market(np.random.default_rng(11), flat_btc=flat_btc)
    finite_counts = {}
    for kind in ("ret", "res", "high"):
        for length in (1, 3, 30):
            for skip in (0, 1, 7):
                got = book.signal(panel, kind, length, skip)
                _same(got, _ref_signal(panel, kind, length, skip))
                finite_counts[(kind, length, skip)] = int(np.isfinite(got).sum())
    assert all(count > (50 if key[0] == "res" else 300) for key, count in finite_counts.items())
    # A bar missing in the window or in the skip days removes the signal of that coin on the affected days
    # (L + S = 4 days of reach: the missing day and the three after it).
    ret = book.signal(panel, "ret", 3, 1)
    assert np.isnan(ret[100:104, 1]).all() and np.isfinite(ret[104, 1]) and np.isfinite(ret[99, 1])
    assert np.isnan(ret[240:244, 2]).all() and np.isfinite(ret[244, 2])
    res = book.signal(panel, "res", 3, 0)
    assert np.isnan(res[70:133, 5]).all() and np.isfinite(res[133, 5])  # BTC missing on day 70, reach 63 days
    assert np.isnan(res[:, 0]).all()  # BTC has no res signal
    if flat_btc:
        # BTC's r is constant on days 150 to 215, so the beta of days 210 to 216 does not exist.
        assert np.isnan(res[210:219, 5]).all() and np.isfinite(res[219, 5]) and np.isfinite(res[209, 5])
    else:
        assert np.isfinite(res[210:219, 5]).all()


def test_res_needs_the_btc_column_and_signal_validates_its_arguments() -> None:
    panel = _signal_market(np.random.default_rng(5))
    no_btc = book.Panel(
        days=panel.days,
        symbols=panel.symbols[1:],
        open=panel.open[:, 1:],
        high=panel.high[:, 1:],
        low=panel.low[:, 1:],
        close=panel.close[:, 1:],
        volume=panel.volume[:, 1:],
        quote_volume=panel.quote_volume[:, 1:],
    )
    with pytest.raises(ValueError):
        book.signal(no_btc, "res", 3, 0)
    assert np.isfinite(book.signal(no_btc, "ret", 3, 0)).any()
    for kind, length, skip in (("placebo", 3, 0), ("ret", 0, 0), ("ret", 3, -1)):
        with pytest.raises(ValueError):
            book.signal(panel, kind, length, skip)
    # Reusing the residuals gives the same score.
    residuals = book.residual_returns(panel)
    _same(book.signal(panel, "res", 30, 7, residuals=residuals), book.signal(panel, "res", 30, 7))


# Ranks and cost.


def test_decision_ranks_equal_rank_at_called_by_hand_at_the_close_of_the_day() -> None:
    n_coins, t_len = 8, 100
    symbols = [f"C{i:02d}USDT" for i in range(n_coins)]
    rng = np.random.default_rng(3)
    o = 100.0 * np.exp(np.cumsum(rng.normal(0, 0.01, (t_len, n_coins)), axis=0))
    c = o * 1.001
    volume = np.tile(1000.0 * (np.arange(n_coins) + 1.0), (t_len, 1)) * rng.uniform(0.9, 1.1, (t_len, n_coins))
    o[:, 7] = np.where(np.arange(t_len) < 20, np.nan, o[:, 7])  # a late coin, too few bars in the January window
    c[np.isnan(o)] = np.nan
    volume = np.where(np.isfinite(o), volume, np.nan)
    panel = _panel_from_arrays(symbols, o, c, v=volume, qv=volume * 10.0)
    got = book.decision_ranks(panel)
    rows = []
    for d in range(t_len):
        for i in range(n_coins):
            if np.isfinite(o[d, i]):
                rows.append((symbols[i], int(panel.days[d]), volume[d, i], volume[d, i] * 10.0))
    ranks = costs.monthly_volume_ranks(pd.DataFrame(rows, columns=["symbol", "openTime", "volume", "quoteVolume"]))
    for i, symbol in enumerate(symbols):
        expected = costs.rank_at(ranks, symbol, panel.days + DAY_MS)
        _same(got[:, i], expected, atol=0.0)
    # 2020-01-31 (day 30) closes at 2020-02-01 00:00, the first ranking: it is read on that day and not before.
    assert np.isnan(got[29]).all()
    assert np.isfinite(got[30, :7]).all() and np.isnan(got[30, 7])
    # The volume order decides the ranks: the largest column is rank 1.
    assert got[30, :7].tolist() == list(range(7, 0, -1))


def test_cost_of_side_takes_the_larger_of_the_tier_and_the_table_value_for_the_ten_signal_coins() -> None:
    names = ["ADAUSDT", "AVAXUSDT", "BTCUSDT", "DOGEUSDT", "ETHUSDT", "XXXUSDT", "YYYUSDT"]
    n = len(names)
    panel = _panel_from_arrays(names, np.full((6, n), 1.0), np.full((6, n), 1.0))
    rank = np.full((6, n), np.nan)
    rank[0] = 3.0  # tier 2 bps
    rank[1] = 40.0  # tier 10 bps
    rank[2] = 15.0  # tier 5 bps
    rank[3] = 51.0  # beyond rank 50: the tail
    # rank[4] unranked: the tail. rank[5] is rank 10, the edge of the first tier.
    rank[5] = 10.0
    got = book.cost_of_side(panel, rank)
    fee = 0.0005
    table = {s: float(b) for s, b in COIN_SLIPPAGE_BPS.items()}
    # Row 0, rank 3: tier 2 bps. ADA 5 (table larger), AVAX 3 (larger), BTC 1 (tier larger), DOGE 2 (equal), ETH 1
    # (tier larger), and two coins outside the table at the tier 2.
    assert got[0].tolist() == pytest.approx(
        [fee + 5e-4, fee + 3e-4, fee + 2e-4, fee + 2e-4, fee + 2e-4, fee + 2e-4, fee + 2e-4], abs=1e-15
    )
    # Row 1, rank 40: tier 10 bps, larger than every table value.
    assert got[1].tolist() == pytest.approx([fee + 10e-4] * n, abs=1e-15)
    # Row 2, rank 15: tier 5 bps. ADA 5 (equal), the rest take 5 as the larger.
    assert got[2].tolist() == pytest.approx([fee + 5e-4] * n, abs=1e-15)
    # Row 3, rank 51: the tail of 50 bps. Row 4 unranked: the same.
    assert got[3].tolist() == pytest.approx([fee + 50e-4] * n, abs=1e-15)
    assert got[4].tolist() == pytest.approx([fee + 50e-4] * n, abs=1e-15)
    assert got[5].tolist() == pytest.approx(
        [fee + 5e-4, fee + 3e-4, fee + 2e-4, fee + 2e-4, fee + 2e-4] + [fee + 2e-4] * 2, abs=1e-15
    )
    assert table["BTCUSDT"] == 1.0
    tail25 = book.cost_of_side(panel, rank, tail_bps=25.0)
    assert tail25[4].tolist() == pytest.approx([fee + 25e-4] * n, abs=1e-15)
    assert book.zero_cost(panel).shape == panel.open.shape and not book.zero_cost(panel).any()
    with pytest.raises(ValueError):
        book.cost_of_side(panel, rank, tail_bps=5.0)
    with pytest.raises(ValueError):
        book.cost_of_side(panel, rank[:, :3])


# The leave-window-out mean.


def _ref_lwo(r: np.ndarray, j: int, judge_from: int, floor: int) -> tuple[np.ndarray, np.ndarray]:
    t_len, n = r.shape
    m = np.full((t_len, n), np.nan)
    enough = np.zeros((t_len, n), dtype=bool)
    for d in range(t_len):
        for i in range(n):
            days = [k for k in range(judge_from, t_len) if math.isfinite(r[k, i]) and not (d - j <= k <= d)]
            if len(days) >= floor and len(days) > 0:
                enough[d, i] = True
                m[d, i] = sum(r[k, i] for k in days) / len(days)
    return m, enough


def test_leave_window_out_mean_equals_a_loop() -> None:
    rng = np.random.default_rng(13)
    t_len = 120
    r = rng.normal(0.0, 0.05, (t_len, 4))
    r[rng.random((t_len, 4)) < 0.1] = np.nan
    r[:80, 3] = np.nan  # a coin with few days
    for j in (0, 1, 7, 61, 119, 400):
        for judge_from in (0, 25):
            for floor in (1, 30, 250):
                got_m, got_enough = book.leave_window_out_mean(r, j, judge_from=judge_from, floor=floor)
                ref_m, ref_enough = _ref_lwo(r, j, judge_from, floor)
                assert (got_enough == ref_enough).all()
                _same(got_m, ref_m, atol=1e-12)
    # Coins with fewer than the floor of days have none; the others do.
    _, enough = book.leave_window_out_mean(r, 5, floor=60)
    assert not enough[:, 3].any() and enough[:, 0].any()


def test_a_coin_day_below_the_floor_adds_zero_to_the_drift_free_gross_but_keeps_cost_and_funding() -> None:
    # Six days from 2020-12-30. R of coin 0 is 0.1 .. 0.6. J = 1 and floor = 5 leave only day 0 with enough days:
    # its mean is that of days 1 to 5, (0.2 + 0.3 + 0.4 + 0.5 + 0.6) / 5 = 0.4. Coin 1 has too few days everywhere.
    t_len = 6
    r = np.full((t_len, 2), np.nan)
    r[:, 0] = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6]
    r[:, 1] = [np.nan, np.nan, 0.1, 0.1, 0.1, 0.1]
    w = np.zeros((t_len, 2))
    w[:, 0] = 0.5
    w[2:, 1] = -0.25
    gross = np.array([0.0, 0.01, 0.02, 0.03, 0.04, 0.05])
    cost = np.array([0.0, 0.001, 0.002, 0.003, 0.004, 0.005])
    funding = np.array([0.0, 0.0001, 0.0002, 0.0003, 0.0004, 0.0005])
    bk = book.Book(
        gross=gross,
        cost=cost,
        funding=funding,
        W=w,
        traded=np.zeros((t_len, 2)),
        exits=np.zeros(t_len, dtype=np.int64),
        first_invested=0,
    )
    ser = book.build_series(bk, r, 1, floor=5)
    # Only day 0 of coin 0 is above the floor: 0.5 * (0.1 - 0.4) = -0.15. Every other coin-day adds exactly zero.
    np.testing.assert_allclose(ser.drift_free_gross, [-0.15, 0, 0, 0, 0, 0], atol=1e-15)
    np.testing.assert_allclose(ser.drift_free_net, ser.drift_free_gross - cost - funding, atol=1e-15)
    assert ser.drift_free_net[3] == pytest.approx(-0.003 - 0.0003, abs=1e-15)
    np.testing.assert_allclose(ser.gross, gross)
    np.testing.assert_allclose(ser.net_ex_funding, gross - cost, atol=1e-15)
    np.testing.assert_allclose(ser.net, gross - cost - funding, atol=1e-15)
    # Held coin-days: coin 0 on all 6 days, coin 1 on days 2 to 5. Floor coin-days: every held day but day 0.
    # 2020 holds days 0 and 1 of coin 0 (2 held, 1 under the floor), 2021 holds days 2 to 5 of both coins.
    assert ser.held_coin_days == 10
    assert ser.floor_coin_days == 9
    days = (np.arange(t_len, dtype=np.int64) + 18_626) * DAY_MS  # 2020-12-30 .. 2021-01-04
    assert pd.Timestamp(int(days[0]), unit="ms").strftime("%Y-%m-%d") == "2020-12-30"
    assert book.coin_days_by_year(ser, days) == {2020: (2, 1), 2021: (4 + 4, 4 + 4)}


def test_build_series_start_judge_from_and_never_invested() -> None:
    t_len = 8
    r = np.full((t_len, 1), 0.01)
    base = {
        "gross": np.arange(t_len, dtype=float),
        "cost": np.zeros(t_len),
        "funding": np.zeros(t_len),
        "W": np.ones((t_len, 1)),
        "traded": np.zeros((t_len, 1)),
        "exits": np.zeros(t_len, dtype=np.int64),
    }
    bk = book.Book(first_invested=3, **base)
    assert book.build_series(bk, r, 1, floor=1).start == 3
    assert book.build_series(bk, r, 1, floor=1, judge_from=5).start == 5
    ser = book.build_series(bk, r, 1, floor=1, start=1)
    assert ser.start == 1 and len(ser.gross) == 7
    # A series from a start earlier than the first invested day counts the flat days as the book's own zeros.
    never = book.build_series(book.Book(first_invested=None, **base), r, 1, floor=1)
    assert len(never.gross) == 0 and never.held_coin_days == 0
    assert len(book.build_series(book.Book(first_invested=None, **base), r, 1, floor=1, start=2).gross) == 6
    with pytest.raises(ValueError):
        book.build_series(bk, r, 1, start=9)


# Funding arrays.


def test_funding_arrays_equal_a_loop_and_ignore_the_sealed_settlement() -> None:
    d0 = _ms(START_DAY)
    panel = _hand_panel(["AAAUSDT", "BBBUSDT", "CCCUSDT"], [[100.0] * 3] * 3, [[100.0] * 3] * 3)
    h = HOUR_MS
    times = [
        d0 - 8 * h,  # before the panel: ignored
        d0 + 400,  # 00:00:00.400 rounds to 00:00 of day 0 -> rate_open[0]
        d0 + 8 * h - 5,  # rounds to 08:00 -> intraday day 0
        d0 + 16 * h + 1_000,  # 16:00 -> intraday day 0
        d0 + 23 * h + 30 * 60 * 1000,  # 23:30 rounds up to 00:00 of day 1 -> rate_open[1]
        d0 + DAY_MS + 8 * h,  # intraday day 1
        d0 + 3 * DAY_MS,  # 00:00 of the day after the last day: charged nowhere
        d0 + 3 * DAY_MS + 8 * h,  # beyond
    ]
    rates = [0.5, 0.001, 0.002, 0.004, 0.008, 0.016, 0.032, 0.064]
    frame = pd.DataFrame({"time": times, "rate": rates})
    twice = pd.DataFrame({"time": [d0 + 2 * DAY_MS, d0 + 2 * DAY_MS + 1_000], "rate": [0.1, 0.2]})
    got_open, got_intra = book.funding_arrays(panel, {"AAAUSDT": frame, "BBBUSDT": twice, "ZZZUSDT": frame})
    expected_open = np.zeros((3, 3))
    expected_intra = np.zeros((3, 3))
    expected_open[0, 0] = 0.001
    expected_open[1, 0] = 0.008
    expected_intra[0, 0] = 0.002 + 0.004
    expected_intra[1, 0] = 0.016
    expected_open[2, 1] = 0.1 + 0.2  # two settlements in the same rounded hour add
    np.testing.assert_allclose(got_open, expected_open, atol=1e-15)
    np.testing.assert_allclose(got_intra, expected_intra, atol=1e-15)
    zero_open, zero_intra = book.zero_funding(panel)
    assert not zero_open.any() and not zero_intra.any()
    with pytest.raises(ValueError):
        book.funding_arrays(panel, {"AAAUSDT": pd.DataFrame({"time": [d0], "rate": [math.nan]})})


# The statistic and the nulls.


def _formula_t(x: np.ndarray) -> float:
    lam = r4_stats.long_run_variance_factor(x, lags=10)
    return float(np.mean(x) / math.sqrt(lam * np.var(x, ddof=1) / len(x)))


def _ar_series(rng: np.random.Generator, n: int, phi: float) -> np.ndarray:
    x = np.zeros(n)
    for k in range(1, n):
        x[k] = phi * x[k - 1] + rng.normal()
    return x + 0.05


def test_t_stat_equals_the_formula_with_the_r4_variance_factor() -> None:
    rng = np.random.default_rng(21)
    for phi in (0.0, 0.5, 0.9, -0.4):
        x = _ar_series(rng, 400, phi)
        assert book.t_stat(x) == pytest.approx(_formula_t(x), rel=1e-12)
    assert math.isnan(book.t_stat(rng.normal(size=29)))
    assert not math.isnan(book.t_stat(rng.normal(size=30)))
    assert math.isnan(book.t_stat(np.full(100, 0.01)))
    assert math.isnan(book.t_stat(np.zeros(100)))


def test_t_stat_rows_equals_t_stat_row_by_row() -> None:
    rng = np.random.default_rng(22)
    t_len = 250
    rows = np.vstack([_ar_series(rng, t_len, float(rng.choice([0.0, 0.3, 0.8, -0.3]))) for _ in range(199)])
    rows = np.vstack([rows, np.full(t_len, 0.37)])
    got = book.t_stat_rows(rows)
    assert math.isnan(got[-1])
    for b in range(200):
        expected = book.t_stat(rows[b])
        if math.isnan(expected):
            assert math.isnan(got[b])
        else:
            assert got[b] == pytest.approx(expected, rel=1e-10, abs=1e-12)
    assert np.isnan(book.t_stat_rows(rng.normal(size=(3, 29)))).all()
    assert book.t_stat_rows(np.empty((0, 40))).shape == (0,)
    with_nan = rows[:2].copy()
    with_nan[0, 5] = np.nan
    out = book.t_stat_rows(with_nan)
    assert math.isnan(out[0]) and not math.isnan(out[1])


def _loop_p(null: list[float], observed: float) -> float:
    count = sum(1 for v in null if math.isnan(v) or v >= observed)
    return (1 + count) / (1 + len(null))


def test_bootstrap_indices_follow_the_r4_function_in_order_and_bootstrap_p_equals_a_loop() -> None:
    t_len, n_resamples = 120, 60
    rng = np.random.default_rng(31)
    x = _ar_series(rng, t_len, 0.2)
    indices = book.bootstrap_indices(t_len, n_resamples, np.random.default_rng(99))
    assert indices.shape == (n_resamples, t_len) and indices.dtype == np.int64
    generator = np.random.default_rng(99)
    for b in range(n_resamples):
        assert (indices[b] == r4_stats.stationary_bootstrap_indices(t_len, 20.0, generator)).all()
    p, t_obs = book.bootstrap_p(x, indices)
    centred = x - x.mean()
    null = [_formula_t(centred[indices[b]]) for b in range(n_resamples)]
    assert t_obs == pytest.approx(_formula_t(x), rel=1e-12)
    assert p == _loop_p(null, t_obs)
    # A shifted series is detected, a constant series has no p.
    p_shift, _ = book.bootstrap_p(x + 3.0, indices)
    assert p_shift == pytest.approx(1.0 / (n_resamples + 1))
    assert all(math.isnan(v) for v in book.bootstrap_p(np.full(t_len, 0.5), indices))
    # A resample with a NaN statistic counts as at or above the observed one.
    flat_resample = np.zeros((1, t_len), dtype=np.int64)
    p_nan, _ = book.bootstrap_p(x, flat_resample)
    assert p_nan == 1.0
    with pytest.raises(ValueError):
        book.bootstrap_p(x, indices[:, :50])


def test_bootstrap_indices_fast_has_the_stationary_bootstrap_law() -> None:
    t_len, n_resamples, block = 400, 600, 20.0
    fast = book.bootstrap_indices_fast(t_len, n_resamples, np.random.default_rng(5), mean_block=block)
    slow = book.bootstrap_indices(t_len, n_resamples, np.random.default_rng(5), mean_block=block)
    assert fast.shape == slow.shape == (n_resamples, t_len)
    assert fast.dtype == np.int64 and fast.min() >= 0 and fast.max() < t_len
    expected_continue = (1.0 - 1.0 / block) + (1.0 / block) / t_len
    for sample in (fast, slow):
        step = (sample[:, 1:] == (sample[:, :-1] + 1) % t_len).mean()
        assert step == pytest.approx(expected_continue, abs=0.004)
        assert sample.mean() == pytest.approx((t_len - 1) / 2.0, abs=4.0)
    assert not (fast == slow).all()


def test_sign_blocks_sign_flip_p_equals_a_loop_and_cell_rng() -> None:
    days = np.array([_ms(d) for d in (18_260, 18_261, 18_264, 18_265, 18_269, 18_270)], dtype=np.int64)
    assert book.sign_blocks(days).tolist() == [3652, 3652, 3652, 3653, 3653, 3654]
    rng = np.random.default_rng(41)
    n = 90
    start = 18_300
    block_ids = book.sign_blocks(np.array([_ms(start + k) for k in range(n)], dtype=np.int64))
    g = rng.normal(0.0004, 0.01, n)
    cost = np.full(n, 0.0002)
    funding = rng.normal(0.0, 0.00005, n)
    signs = rng.choice([-1, 1], size=(80, int(block_ids.max()) + 1)).astype(np.int8)
    p, t_obs = book.sign_flip_p(g, cost, funding, block_ids, signs)
    assert t_obs == pytest.approx(_formula_t(g - cost - funding), rel=1e-12)
    null = [_formula_t(signs[b, block_ids] * g - cost - funding) for b in range(80)]
    assert p == _loop_p(null, t_obs)
    # Plus one at every sign gives the observed statistic itself, so p is at least 1 / (B + 1).
    ones = np.ones((3, int(block_ids.max()) + 1), dtype=np.int8)
    assert book.sign_flip_p(g, cost, funding, block_ids, ones)[0] == 1.0
    with pytest.raises(ValueError):
        book.sign_flip_p(g, cost, funding, block_ids, signs[:, :3])
    # cell_rng: the same stream twice, different streams for two cell ids.
    a = book.cell_rng(7, "x1-ret-L1-S0-mom-H1-U30-q5-d0").random(5)
    b = book.cell_rng(7, "x1-ret-L1-S0-mom-H1-U30-q5-d0").random(5)
    c = book.cell_rng(7, "x1-ret-L1-S0-mom-H1-U30-q5-d1").random(5)
    d = book.cell_rng(8, "x1-ret-L1-S0-mom-H1-U30-q5-d0").random(5)
    assert (a == b).all() and not (a == c).all() and not (a == d).all()


# The level of the drift-free statistic under no edge.


def test_level_of_the_drift_free_gross_leave_window_out_against_the_whole_span_mean() -> None:
    rng = np.random.default_rng(2026)
    t_len, n_coins = 700, 40
    cell = book.Cell("ret", 60, 0, "mom", 7, 30, "q5", 0)
    rank = np.tile(np.arange(1.0, n_coins + 1.0), (t_len, 1))
    zero = np.zeros((t_len, n_coins))
    symbols = [f"C{i:02d}USDT" for i in range(n_coins)]
    t_lwo = []
    t_whole = []
    for _ in range(120):
        mu = rng.normal(0.0, 0.002, n_coins)
        logp = np.vstack([np.zeros(n_coins), np.cumsum(mu + 0.05 * rng.standard_normal((t_len, n_coins)), axis=0)])
        o, c = np.exp(logp[:-1]), np.exp(logp[1:])
        panel = _panel_from_arrays(symbols, o, c)
        r, last = book.daily_returns(panel)
        score = book.signal(panel, "ret", 60, 0)
        bk = book.run_book(panel, r, last, score, rank, zero, zero, zero, H=7, U=30, weights="q5", delay=0)
        ser = book.build_series(bk, r, book.window_j(cell))
        t_lwo.append(book.t_stat(ser.drift_free_gross))
        whole_mean = r.mean(axis=0)
        t_whole.append(book.t_stat((bk.W[ser.start :] * (r[ser.start :] - whole_mean)).sum(axis=1)))
    assert abs(float(np.mean(t_lwo))) < 0.30
    assert float(np.mean(t_whole)) < -0.5


# Cell, id and J.


def test_cell_id_and_window_j() -> None:
    res = book.Cell("res", 30, 7, "rev", 28, 100, "rk", 1)
    assert book.cell_id(res) == "x1-res-L30-S7-rev-H28-U100-rk-d1"
    assert book.window_j(res) == max(30 + 7 + 60, 61) + 28 + 1 + 1
    ret = book.Cell("ret", 90, 0, "mom", 7, 30, "q5", 0)
    assert book.cell_id(ret) == "x1-ret-L90-S0-mom-H7-U30-q5-d0"
    assert book.window_j(ret) == max(90, 61) + 7 + 0 + 1
    short = book.Cell("high", 1, 0, "mom", 1, 30, "q5", 0)
    assert book.window_j(short) == 61 + 1 + 0 + 1
    assert book.window_j(book.Cell("placebo", 1, 0, "mom", 28, 30, "ew", 1)) == 61 + 28 + 1 + 1
    with pytest.raises(ValueError):
        book.Cell("x", 1, 0, "mom", 1, 30, "q5", 0)
    with pytest.raises(ValueError):
        book.Cell("ret", 1, 0, "mom", 1, 30, "q5", 2)
