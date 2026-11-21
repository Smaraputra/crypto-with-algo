"""horizon-f1 fill rule: the module against a slow reference written from rule 6 of the lock, and hand cases."""

from __future__ import annotations

import ast
import math
from pathlib import Path

import numpy as np
import pytest

from horizon.f1 import data, fills, grid, lock, readings

START = data.day_start_ms(lock.READ_FIRST_DATE)


def flat_grid(n: int, bid: float = 100.0, ask: float = 100.02, size: float = 5.0) -> grid.VenueGrid:
    """n present rows with the same book, each frame 120 ms older than its tick."""
    t = START + 100 * np.arange(n, dtype=np.int64)
    return grid.VenueGrid(
        start_ms=START,
        claimed=np.ones(n, dtype=bool),
        present=np.ones(n, dtype=bool),
        st=t + 5,
        exch=t - 120,
        recv=t - 10,
        bid=np.full(n, bid),
        ask=np.full(n, ask),
        bid_sz=np.full(n, size),
        ask_sz=np.full(n, size),
        rt100=np.full(n, 1.0),
        duplicates=0,
    )


def random_grid(seed: int, n: int) -> grid.VenueGrid:
    rng = np.random.default_rng(seed)
    t = START + 100 * np.arange(n, dtype=np.int64)
    bid = np.round(100.0 * np.exp(np.cumsum(rng.normal(0.0, 1e-4, n))), 2)
    ask = bid + 0.01 * rng.integers(1, 6, n)
    present = rng.random(n) > 0.15
    for start in rng.integers(0, n, 12):
        present[start : start + int(rng.integers(5, 80))] = False
    exch = t - rng.integers(60, 400, n)
    exch = np.where(rng.random(n) < 0.25, t - rng.integers(400, 4_000, n), exch)  # old frames that cannot fill
    exch = np.where(rng.random(n) < 0.02, data.MISSING_TIME, exch)
    small = rng.random(n) < 0.3
    bid_sz = np.where(small, rng.uniform(0.001, 0.09, n), rng.uniform(0.2, 5.0, n))
    ask_sz = np.where(rng.random(n) < 0.3, rng.uniform(0.001, 0.09, n), rng.uniform(0.2, 5.0, n))
    rt = rng.uniform(0.5, 4.0, n)
    pick = rng.random(n)
    rt = np.where(pick < 0.1, np.nan, np.where(pick < 0.15, -1.0, np.where(pick < 0.2, np.inf, rt)))
    nan = np.nan
    return grid.VenueGrid(
        start_ms=START,
        claimed=np.ones(n, dtype=bool),
        present=present,
        st=t + 5,
        exch=np.where(present, exch, data.MISSING_TIME),
        recv=t - 10,
        bid=np.where(present, bid, nan),
        ask=np.where(present, ask, nan),
        bid_sz=np.where(present, bid_sz, nan),
        ask_sz=np.where(present, ask_sz, nan),
        rt100=np.where(present, rt, nan),
        duplicates=0,
    )


# ---------------------------------------------------------------- the reference, straight from rule 6


def ref_can(g: grid.VenueGrid, j: int, need: int) -> bool:
    return 0 <= j < len(g) and bool(g.present[j]) and int(g.exch[j]) != data.MISSING_TIME and int(g.exch[j]) >= need


def ref_row(g: grid.VenueGrid, j: int, buy: bool):
    """(price, sized, mid, spread in bps) of a present row, with the size rule."""
    bid, ask = float(g.bid[j]), float(g.ask[j])
    mid = (bid + ask) / 2.0
    spread = 10_000.0 * (ask - bid) / mid
    touched = ask if buy else bid
    size = float(g.ask_sz[j]) if buy else float(g.bid_sz[j])
    if size * touched < lock.BET_USD:
        rt = float(g.rt100[j])
        if math.isfinite(rt) and rt >= 0.0:
            price = mid * (1.0 + rt / 20_000.0) if buy else mid * (1.0 - rt / 20_000.0)
        else:
            price = touched * (1.0 + spread / 10_000.0) if buy else touched * (1.0 - spread / 10_000.0)
        return price, True, mid, spread
    return touched, False, mid, spread


def ref_fill(g, buy, need, fill_idx, first_idx, day_end_idx, is_entry):
    if ref_can(g, fill_idx, need):
        price, sized, mid, _ = ref_row(g, fill_idx, buy)
        return ("fill", price, fill_idx, mid, sized)
    earlier = None
    for j in range(fill_idx - 1, first_idx - 1, -1):
        if 0 <= j < len(g) and g.present[j]:
            earlier = j
            break
    later, kind = None, None
    for j in range(fill_idx + 1, fill_idx + 21):
        if ref_can(g, j, need):
            later, kind = j, "moved"
            break
    if later is None:
        for j in range(fill_idx + 21, min(day_end_idx, len(g))):
            if ref_can(g, j, need):
                later, kind = j, "fallback"
                break
    if later is None and is_entry:
        return ("lost", float("nan"), -1, float("nan"), False)

    def cand(j: int, moved_by_spread: bool):
        price, sized, mid, spread = ref_row(g, j, buy)
        if moved_by_spread:
            price = price * (1.0 + spread / 10_000.0) if buy else price * (1.0 - spread / 10_000.0)
        return price, mid, sized

    if later is None:
        if earlier is None:
            raise RuntimeError("an exit without an earlier row")
        price, mid, sized = cand(earlier, True)
        return ("alone", price, fill_idx, mid, sized)
    best = cand(later, kind == "fallback")
    if earlier is not None:
        other = cand(earlier, kind == "fallback")
        if (buy and other[0] > best[0]) or (not buy and other[0] < best[0]):
            best = other
    return (kind, best[0], later, best[1], best[2])


def as_tuple(f: fills.Fill):
    return (f.kind, f.price, f.idx, f.mid, f.sized)


def same(got, want) -> bool:
    if got[0] != want[0] or got[2] != want[2] or got[4] != want[4]:
        return False
    for a, b in ((got[1], want[1]), (got[3], want[3])):
        if math.isnan(b):
            if not math.isnan(a):
                return False
        elif a != pytest.approx(b, rel=1e-14, abs=0.0):
            return False
    return True


# ---------------------------------------------------------------- pieces


def test_constants():
    assert fills.SEARCH_TICKS == 20 and fills.KINDS == ("fill", "moved", "fallback", "alone", "lost")
    assert readings.EARLIEST_MATCH_MS == 429


def test_can_fill_needs_presence_and_a_frame_new_enough():
    g = flat_grid(10)
    need = START + 300 - 120
    assert fills.can_fill(g, 3, need) and fills.can_fill(g, 9, need)  # exch equal to the need counts
    assert not fills.can_fill(g, 2, need)
    assert not fills.can_fill(g, 10, need) and not fills.can_fill(g, -1, need)
    g.present[5] = False
    assert not fills.can_fill(g, 5, need)
    g.exch[6] = data.MISSING_TIME
    assert not fills.can_fill(g, 6, -5)  # a row without an integer exch never fills


def test_row_price_and_the_size_rule():
    g = flat_grid(4, bid=100.0, ask=100.02, size=5.0)
    assert fills.row_price(g, 0, True) == (100.02, False) and fills.row_price(g, 0, False) == (100.0, False)
    mid = 100.01
    spread = 10_000.0 * 0.02 / mid
    assert fills.spread_bps(g, 0) == pytest.approx(spread, rel=1e-13)
    # the ask side holds 0.0999 x 100.02 = 9.99 USD, below the 10 USD bet: the rt100 price for a buy only
    g.ask_sz[1] = 0.0999
    price, sized = fills.row_price(g, 1, True)
    assert sized and price == pytest.approx(mid * (1.0 + 1.0 / 20_000.0), rel=1e-15)
    assert fills.row_price(g, 1, False) == (100.0, False)
    # exactly 10 USD is enough (strict)
    g.bid_sz[2] = 0.1
    assert fills.row_price(g, 2, False) == (100.0, False)
    g.bid_sz[2] = 0.0999
    price, sized = fills.row_price(g, 2, False)
    assert sized and price == pytest.approx(mid * (1.0 - 1.0 / 20_000.0), rel=1e-15)
    # no usable rt100: the touched price moved against the trade by the row's spread
    for bad in (np.nan, np.inf, -0.5):
        g.rt100[2] = bad
        price, sized = fills.row_price(g, 2, False)
        assert sized and price == pytest.approx(100.0 * (1.0 - spread / 10_000.0), rel=1e-15)
        g.ask_sz[2] = 0.0999
        price, sized = fills.row_price(g, 2, True)
        assert sized and price == pytest.approx(100.02 * (1.0 + spread / 10_000.0), rel=1e-15)
    g.rt100[2] = 0.0
    assert fills.row_price(g, 2, True) == (pytest.approx(mid), True)
    g.present[3] = False
    with pytest.raises(ValueError):
        fills.row_price(g, 3, True)
    assert fills.move_by_spread(g, 0, 50.0, True) == pytest.approx(50.0 * (1.0 + spread / 10_000.0), rel=1e-15)
    assert fills.move_by_spread(g, 0, 50.0, False) == pytest.approx(50.0 * (1.0 - spread / 10_000.0), rel=1e-15)


def test_a_sell_into_an_empty_book_gets_the_floor_and_not_a_crash():
    # R6.12: a price at or below zero is no price; the floor is a near-total loss
    assert readings.SELL_PRICE_FLOOR == 1e-4
    g = flat_grid(3, bid=100.0, ask=100.02, size=5.0)
    mid = 100.01
    g.bid_sz[0] = 0.0999  # the bid side is too small for the bet: rt100 decides
    for rt in (20_000.0, 30_000.0):
        g.rt100[0] = rt
        assert fills.row_price(g, 0, False) == (pytest.approx(1e-4 * mid, rel=1e-15), True)
    g.rt100[0] = 19_999.0  # a price above zero stays as the formula gives it, even below the floor
    assert fills.row_price(g, 0, False)[0] == pytest.approx(mid * 0.5e-4, rel=1e-9)
    g.rt100[0] = 10_000.0
    assert fills.row_price(g, 0, False)[0] == pytest.approx(mid * 0.5, rel=1e-15)
    # a spread of 100% or more moves a sell to zero: floored too (bid 1, ask 3: spread 10,000 bps)
    g.bid[1], g.ask[1] = 1.0, 3.0
    assert fills.spread_bps(g, 1) == pytest.approx(10_000.0)
    assert fills.move_by_spread(g, 1, 1.0, False) == pytest.approx(1e-4 * 2.0, rel=1e-15)
    g.bid[2], g.ask[2] = 1.0, 2.9  # spread just under 10,000 bps: the moved price stays positive and is kept
    assert fills.move_by_spread(g, 2, 1.0, False) == pytest.approx(1.0 - fills.spread_bps(g, 2) / 10_000.0, rel=1e-12)
    assert fills.move_by_spread(g, 1, 3.0, True) == pytest.approx(6.0, rel=1e-15)  # a buy has no floor


# ---------------------------------------------------------------- the four cases by hand


def order(g, **kw):
    args = {"buy": True, "need_exch_ms": 0, "fill_idx": 0, "first_idx": 0, "day_end_idx": len(g), "is_entry": True}
    args.update(kw)
    return fills.fill_order(g, grid.last_present(g.present), **args)


def test_case_i_the_row_at_the_fill_tick():
    g = flat_grid(60)
    need = int(g.exch[20])
    f = order(g, fill_idx=20, first_idx=14, need_exch_ms=need)
    assert as_tuple(f) == ("fill", 100.02, 20, pytest.approx(100.01), False)
    f = order(g, fill_idx=20, first_idx=14, need_exch_ms=need, buy=False)
    assert as_tuple(f) == ("fill", 100.0, 20, pytest.approx(100.01), False)


def test_case_ii_moved_takes_the_worse_of_two_rows():
    g = flat_grid(60)
    need = int(g.exch[20]) + 250  # the rows at 20, 21, 22 are too old; row 23 is the first that can fill
    g.ask[23], g.bid[23] = 100.10, 100.08  # the later row is dearer for a buy and better for a sell
    f = order(g, fill_idx=20, first_idx=14, need_exch_ms=need)
    assert as_tuple(f) == ("moved", 100.10, 23, pytest.approx(100.09), False)
    f = order(g, fill_idx=20, first_idx=14, need_exch_ms=need, buy=False)
    assert as_tuple(f) == ("moved", 100.0, 23, pytest.approx(100.01), False)  # the earlier row's bid is the worse one
    # the earlier row is the LAST present row before T inside [first, T): row 19 here, whether or not it can fill
    g.ask[19] = 100.50
    assert order(g, fill_idx=20, first_idx=14, need_exch_ms=need).price == 100.50
    g.present[19] = False
    g.ask[18] = 100.30
    assert order(g, fill_idx=20, first_idx=14, need_exch_ms=need).price == 100.30
    # no earlier row inside the range: the later row alone
    assert order(g, fill_idx=20, first_idx=19, need_exch_ms=need).price == 100.10
    # the row at T itself is never the earlier row
    g.ask[20] = 999.0
    assert order(g, fill_idx=20, first_idx=19, need_exch_ms=need).price == 100.10
    # the search is 2 seconds, inclusive: a first able row at T + 20 is MOVED, at T + 21 it is not
    late = flat_grid(80)
    assert order(late, fill_idx=20, first_idx=14, need_exch_ms=int(late.exch[40])).kind == "moved"
    assert order(late, fill_idx=20, first_idx=14, need_exch_ms=int(late.exch[41])).kind == "fallback"


def test_case_iii_fallback_moves_each_price_by_its_own_spread_first():
    g = flat_grid(200)
    need = int(g.exch[100])  # the first able row is 100, far beyond T + 20
    g.bid[100], g.ask[100] = 100.00, 100.04  # later row: wider spread
    g.bid[19], g.ask[19] = 100.04, 100.05  # earlier row: dearer touch, narrower spread
    f = order(g, fill_idx=20, first_idx=14, need_exch_ms=need)
    later = 100.04 * (1.0 + (10_000.0 * 0.04 / 100.02) / 10_000.0)
    earlier = 100.05 * (1.0 + (10_000.0 * 0.01 / 100.045) / 10_000.0)
    # unmoved the earlier ask (100.05) is the worse price for a buy; each moved by its own spread, the later one is
    assert later > earlier > 100.05 > 100.04
    assert f.kind == "fallback" and f.idx == 100 and f.price == pytest.approx(later, rel=1e-14)
    f = order(g, fill_idx=20, first_idx=14, need_exch_ms=need, buy=False)
    later_s = 100.00 * (1.0 - (10_000.0 * 0.04 / 100.02) / 10_000.0)
    assert f.kind == "fallback" and f.price == pytest.approx(later_s, rel=1e-14)
    # "later in the same UTC day": a row at or after day_end_idx does not count
    assert order(g, fill_idx=20, first_idx=14, need_exch_ms=need, day_end_idx=100).kind == "lost"
    assert order(g, fill_idx=20, first_idx=14, need_exch_ms=need, day_end_idx=101).kind == "fallback"
    # but the 2 seconds of case (ii) are not cut by the day
    near = flat_grid(60)
    assert order(near, fill_idx=20, first_idx=14, need_exch_ms=int(near.exch[23]), day_end_idx=21).kind == "moved"


def test_case_iv_entry_lost_and_exit_alone():
    g = flat_grid(60)
    need = int(g.exch[59]) + 1  # nothing can fill
    f = order(g, fill_idx=20, first_idx=14, need_exch_ms=need)
    assert f.kind == "lost" and math.isnan(f.price) and f.idx == -1 and math.isnan(f.mid) and not f.sized
    g.bid[19], g.ask[19] = 100.02, 100.03
    f = order(g, fill_idx=20, first_idx=14, need_exch_ms=need, buy=False, is_entry=False)
    want = 100.02 * (1.0 - (10_000.0 * 0.01 / 100.025) / 10_000.0)
    assert f.kind == "alone" and f.idx == 20 and f.price == pytest.approx(want, rel=1e-14)
    assert f.mid == pytest.approx(100.025)
    g.present[:20] = False
    with pytest.raises(RuntimeError):
        order(g, fill_idx=20, first_idx=14, need_exch_ms=need, buy=False, is_entry=False)


def test_a_fill_tick_past_the_last_row():
    """After HARD_LAST_DATE no row exists (R6.10): an entry is lost and an exit fills from the earlier row alone."""
    g = flat_grid(30)
    assert order(g, fill_idx=45, first_idx=25, need_exch_ms=0).kind == "lost"
    f = order(g, fill_idx=45, first_idx=25, need_exch_ms=0, buy=False, is_entry=False)
    spread = 10_000.0 * 0.02 / 100.01
    assert f.kind == "alone" and f.idx == 45 and f.price == pytest.approx(100.0 * (1.0 - spread / 10_000.0), rel=1e-14)
    assert same(as_tuple(f), ref_fill(g, False, 0, 45, 25, 30, False))
    with pytest.raises(RuntimeError):
        order(g, fill_idx=45, first_idx=30, need_exch_ms=0, buy=False, is_entry=False)


def test_the_size_rule_applies_to_each_candidate_before_the_comparison():
    g = flat_grid(60)
    need = int(g.exch[23])
    g.ask_sz[23] = 0.01  # the later row is too small for a buy: its price is mid x (1 + rt100 / 20,000)
    g.rt100[23] = 40.0
    f = order(g, fill_idx=20, first_idx=14, need_exch_ms=need)
    assert f.kind == "moved" and f.sized and f.price == pytest.approx(100.01 * (1.0 + 40.0 / 20_000.0), rel=1e-14)
    g.rt100[23] = 0.5  # now the sized later row is cheaper than the earlier ask: the earlier row supplies the price
    f = order(g, fill_idx=20, first_idx=14, need_exch_ms=need)
    assert f.kind == "moved" and not f.sized and f.price == 100.02 and f.idx == 23


# ---------------------------------------------------------------- against the reference


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_fill_order_matches_the_reference(seed):
    g = random_grid(seed, 4_000)
    lp = grid.last_present(g.present)
    rng = np.random.default_rng(100 + seed)
    kinds: dict[str, int] = {}
    sized = 0
    for _ in range(2_500):
        fill_idx = int(rng.integers(1, len(g)))
        first_idx = max(0, fill_idx - int(rng.integers(1, 12)))
        buy = bool(rng.random() < 0.5)
        is_entry = bool(rng.random() < 0.5)
        send = START + 100 * fill_idx - int(rng.integers(0, 900))
        need = send + int(rng.choice([readings.EARLIEST_MATCH_MS, 129, 929, 5_000, 400_000]))
        day_end = int(rng.choice([len(g), len(g), fill_idx + 30, fill_idx + 300, 2_000]))
        kw = {
            "buy": buy,
            "need_exch_ms": need,
            "fill_idx": fill_idx,
            "first_idx": first_idx,
            "day_end_idx": day_end,
            "is_entry": is_entry,
        }
        try:
            want = ref_fill(g, buy, need, fill_idx, first_idx, day_end, is_entry)
        except RuntimeError:
            with pytest.raises(RuntimeError):
                fills.fill_order(g, lp, **kw)
            kinds["error"] = kinds.get("error", 0) + 1
            continue
        got = fills.fill_order(g, lp, **kw)
        assert same(as_tuple(got), want), (kw, as_tuple(got), want)
        kinds[want[0]] = kinds.get(want[0], 0) + 1
        sized += want[4]
    assert set(kinds) >= {"fill", "moved", "fallback", "alone", "lost"}, kinds
    assert min(kinds[k] for k in ("fill", "moved", "fallback", "alone", "lost")) >= 15, kinds
    assert sized >= 100


def test_imports_stay_inside_the_package():
    tree = ast.parse(Path(fills.__file__).read_text(encoding="utf-8"))
    seen = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            seen.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            if node.module == "horizon.f1":
                assert {alias.name for alias in node.names} <= {"data", "grid", "lock", "readings"}
            else:
                seen.add(node.module)
    assert seen <= {"__future__", "dataclasses", "math", "numpy"}, seen
