"""horizon-f1 trade rule: the module against a slow reference written from rule 6 of the lock, and hand cases.

The reference walks every second of the day and fills orders with its own tick-by-tick fill rule (ref_fill). It
shares no code with horizon/f1/trade.py or horizon/f1/fills.py.
"""

from __future__ import annotations

import ast
import datetime as dt
import math
from pathlib import Path

import numpy as np
import pytest

from horizon.f1 import data, fills, grid, lock, readings, trade

DAY = lock.READ_FIRST_DATE + dt.timedelta(days=9)
D0 = data.day_start_ms(DAY)
N = grid.N_TICKS
HOUR = 3_600_000


def flat_grid(n: int, start: int = D0) -> grid.VenueGrid:
    t = start + 100 * np.arange(n, dtype=np.int64)
    return grid.VenueGrid(
        start_ms=start,
        claimed=np.ones(n, dtype=bool),
        present=np.ones(n, dtype=bool),
        st=t + 5,
        exch=t - 120,
        recv=t - 10,
        bid=np.full(n, 100.0),
        ask=np.full(n, 100.02),
        bid_sz=np.full(n, 5.0),
        ask_sz=np.full(n, 5.0),
        rt100=np.full(n, 1.0),
        duplicates=0,
    )


def random_grid(seed: int, n: int, start: int = D0) -> grid.VenueGrid:
    rng = np.random.default_rng(seed)
    t = start + 100 * np.arange(n, dtype=np.int64)
    bid = np.round(100.0 * np.exp(np.cumsum(rng.normal(0.0, 2e-5, n))), 2)
    ask = bid + 0.01 * rng.integers(1, 4, n)
    present = rng.random(n) > 0.04
    for at in rng.integers(0, n, 40):
        present[at : at + int(rng.integers(10, 300))] = False
    exch = t - rng.integers(60, 300, n)
    exch = np.where(rng.random(n) < 0.12, t - rng.integers(300, 3_000, n), exch)
    exch = np.where(rng.random(n) < 0.01, data.MISSING_TIME, exch)
    bid_sz = np.where(rng.random(n) < 0.1, rng.uniform(0.001, 0.09, n), rng.uniform(0.2, 5.0, n))
    ask_sz = np.where(rng.random(n) < 0.1, rng.uniform(0.001, 0.09, n), rng.uniform(0.2, 5.0, n))
    pick = rng.random(n)
    rt = np.where(pick < 0.1, np.nan, rng.uniform(0.5, 4.0, n))
    nan = np.nan
    return grid.VenueGrid(
        start_ms=start,
        claimed=np.ones(n, dtype=bool),
        present=present,
        st=t + rng.integers(0, 50, n),
        exch=np.where(present, exch, data.MISSING_TIME),
        recv=t - 10,
        bid=np.where(present, bid, nan),
        ask=np.where(present, ask, nan),
        bid_sz=np.where(present, bid_sz, nan),
        ask_sz=np.where(present, ask_sz, nan),
        rt100=np.where(present, rt, nan),
        duplicates=0,
    )


def day_inputs(g: grid.VenueGrid, seed: int, sd: float = 1.0):
    """Forecast, cost, decision instants and usable flags of the day that starts the grid."""
    rng = np.random.default_rng(seed)
    idx = 10 * np.arange(lock.DAY_S)
    row = g.present[idx]
    with np.errstate(invalid="ignore"):
        cost = 10_000.0 * (g.ask[idx] - g.bid[idx]) / ((g.ask[idx] + g.bid[idx]) / 2.0)
    usable = row & (rng.random(lock.DAY_S) < 0.9)
    forecast = rng.normal(0.0, sd, lock.DAY_S)
    forecast[rng.random(lock.DAY_S) < 0.02] = np.nan
    st = np.where(row, g.st[idx], data.MISSING_TIME)
    return forecast, cost, st, usable


# ---------------------------------------------------------------- the reference, straight from rule 6


def ref_can(g, j, need):
    return 0 <= j < len(g) and bool(g.present[j]) and int(g.exch[j]) != data.MISSING_TIME and int(g.exch[j]) >= need


def ref_row(g, j, buy):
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
    for j in range(min(fill_idx, len(g)) - 1, first_idx - 1, -1):
        if g.present[j]:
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

    def cand(j, moved):
        price, sized, mid, spread = ref_row(g, j, buy)
        if moved:
            price = price * (1.0 + spread / 10_000.0) if buy else price * (1.0 - spread / 10_000.0)
        return price, mid, sized

    if later is None:
        price, mid, sized = cand(earlier, True)
        return ("alone", price, fill_idx, mid, sized)
    best = cand(later, kind == "fallback")
    if earlier is not None:
        other = cand(earlier, kind == "fallback")
        if (buy and other[0] > best[0]) or (not buy and other[0] < best[0]):
            best = other
    return (kind, best[0], later, best[1], best[2])


def ref_day(g, day, forecast, cost, st, usable, h, delay, m, state):
    """Rule 6 for one coin and day, second by second. state = {"free": ms, "prev": ms or None}."""
    d0 = data.day_start_ms(day)
    match = delay - (lock.FILL_DELAY_MS - lock.VENUE_HOLD_MS - lock.LATENCY_P90_MS)
    rows, signals = [], 0
    for k in range(lock.DAY_S):
        f, c = float(forecast[k]), float(cost[k])
        if not usable[k] or not math.isfinite(f) or not math.isfinite(c):
            continue
        if f > m * c:
            side = 1
        elif f < -m * c:
            side = -1
        else:
            continue
        signals += 1
        t = d0 + 1_000 * k
        if t < state["free"]:
            continue
        if state["prev"] is not None and int(st[k]) - state["prev"] < 9_000:
            continue
        if t % HOUR > 3_480_000:
            continue
        send = int(st[k])
        fill_idx = (t + delay - g.start_ms) // 100
        first_idx = (t - g.start_ms) // 100
        ent = ref_fill(g, side > 0, send + match, fill_idx, first_idx, (fill_idx // N + 1) * N, True)
        state["prev"] = send
        row = {"k": k, "side": side, "forecast": f, "cost": c, "entry_send_ms": send, "entry_kind": ent[0]}
        if ent[0] == "lost":
            row.update(exit_kind=None, entry_idx=-1, exit_idx=-1, exit_send_ms=-1, net=None, gross=None, free_ms=t)
            row.update(entry_price=None, exit_price=None, entry_sized=False, exit_sized=False, crossed=False)
            rows.append(row)
            continue
        e_idx = ent[2]
        exit_send = g.start_ms + 100 * e_idx + 1_000 * h
        x_idx = (exit_send + delay - g.start_ms) // 100
        ext = ref_fill(g, side < 0, exit_send + match, x_idx, e_idx, (x_idx // N + 1) * N, False)
        free = g.start_ms + 100 * ext[2]
        state["free"] = free
        row.update(
            exit_kind=ext[0],
            entry_idx=e_idx,
            exit_idx=ext[2],
            exit_send_ms=exit_send,
            entry_price=ent[1],
            exit_price=ext[1],
            entry_sized=ent[4],
            exit_sized=ext[4],
            net=side * 10_000.0 * math.log(ext[1] / ent[1]),
            gross=side * 10_000.0 * math.log(ext[3] / ent[3]),
            crossed=free > (t // HOUR + 1) * HOUR,
            free_ms=free,
        )
        rows.append(row)
    return rows, signals


def assert_same(out: trade.DayOrders, rows: list[dict], signals: int) -> None:
    assert out.signals == signals
    assert len(out.k) == len(rows)
    for i, r in enumerate(rows):
        assert int(out.k[i]) == r["k"] and int(out.side[i]) == r["side"], i
        assert float(out.forecast[i]) == r["forecast"] and float(out.cost[i]) == r["cost"], i
        assert int(out.entry_send_ms[i]) == r["entry_send_ms"] and int(out.exit_send_ms[i]) == r["exit_send_ms"], i
        assert fills.KINDS[int(out.entry_kind[i])] == r["entry_kind"], i
        assert int(out.entry_idx[i]) == r["entry_idx"] and int(out.exit_idx[i]) == r["exit_idx"], i
        assert int(out.free_ms[i]) == r["free_ms"] and bool(out.crossed[i]) == r["crossed"], i
        assert bool(out.entry_sized[i]) == r["entry_sized"] and bool(out.exit_sized[i]) == r["exit_sized"], i
        if r["exit_kind"] is None:
            assert int(out.exit_kind[i]) == -1 and math.isnan(out.net_bps[i]) and math.isnan(out.gross_bps[i]), i
            assert math.isnan(out.entry_price[i]) and math.isnan(out.exit_price[i]), i
        else:
            assert fills.KINDS[int(out.exit_kind[i])] == r["exit_kind"], i
            assert float(out.entry_price[i]) == pytest.approx(r["entry_price"], rel=1e-14), i
            assert float(out.exit_price[i]) == pytest.approx(r["exit_price"], rel=1e-14), i
            assert float(out.net_bps[i]) == pytest.approx(r["net"], rel=1e-9, abs=1e-9), i
            assert float(out.gross_bps[i]) == pytest.approx(r["gross"], rel=1e-9, abs=1e-9), i


def run_both(g, day, inputs, h, delay=lock.FILL_DELAY_MS, m=1.0, state=None, ref_state=None):
    state = state if state is not None else trade.CoinState()
    ref_state = ref_state if ref_state is not None else {"free": trade.NEVER_MS, "prev": None}
    out = trade.simulate_day(g, day, *inputs, trade.Settings(h, delay, m), state)
    rows, signals = ref_day(g, day, *inputs, h, delay, m, ref_state)
    assert_same(out, rows, signals)
    assert state.free_ms == ref_state["free"] and state.prev_send_ms == ref_state["prev"]
    return out, state, ref_state


# ---------------------------------------------------------------- settings


def test_settings_and_constants():
    assert trade.HOUR_MS == HOUR and trade.NEVER_MS < -(10**18)
    s = trade.Settings(10)
    assert (s.horizon_s, s.fill_delay_ms, s.threshold) == (10, lock.FILL_DELAY_MS, 1.0)
    assert s.earliest_match_ms == readings.EARLIEST_MATCH_MS == 429
    assert trade.Settings(10, lock.LATE_FILL_MS).earliest_match_ms == 929
    assert [trade.Settings(5, d).earliest_match_ms for d in readings.DESCRIPTIVE_FILL_DELAYS_MS] == [
        129,
        229,
        329,
        529,
        829,
        1_329,
    ]
    st = trade.CoinState()
    assert st.free_ms == trade.NEVER_MS and st.prev_send_ms is None


# ---------------------------------------------------------------- against the reference


@pytest.fixture(scope="module")
def two_days():
    g = random_grid(41, 2 * N)
    return g, day_inputs(g, 42)


@pytest.mark.parametrize("h", [5, 10, 30])
def test_matches_the_reference(two_days, h):
    g, inputs = two_days
    out, _, _ = run_both(g, DAY, inputs, h)
    assert len(out.k) > 300 and out.signals > len(out.k)
    kinds = {fills.KINDS[int(v)] for v in out.entry_kind} | {fills.KINDS[int(v)] for v in out.exit_kind if v >= 0}
    assert {"fill", "moved"} <= kinds
    assert set(np.unique(out.side).tolist()) == {-1, 1}
    assert out.entry_sized.any() and out.exit_sized.any()


@pytest.mark.parametrize(("delay", "m"), [(lock.LATE_FILL_MS, 1.0), (300, 1.0), (1_500, 1.0), (600, 0.5), (600, 2.0)])
def test_other_delays_and_thresholds_match_the_reference(two_days, delay, m):
    g, inputs = two_days
    run_both(g, DAY, inputs, 10, delay, m)


def test_a_wider_threshold_gives_fewer_signals(two_days):
    g, inputs = two_days
    n = [
        trade.simulate_day(g, DAY, *inputs, trade.Settings(10, 600, m), trade.CoinState()).signals
        for m in (0.5, 1.0, 2.0)
    ]
    assert n[0] > n[1] > n[2] > 0


def test_the_state_carries_into_the_next_day():
    g1 = random_grid(51, 2 * N)
    g2 = grid.concat([grid.tail(g1, N), random_grid(52, N, D0 + 2 * lock.DAY_MS)])
    in1, in2 = day_inputs(g1, 53), day_inputs(g2, 54)
    _, state, ref_state = run_both(g1, DAY, in1, 30)
    assert state.prev_send_ms is not None and state.free_ms > D0
    next_day = DAY + dt.timedelta(days=1)
    carried, _, _ = run_both(g2, next_day, in2, 30, state=state, ref_state=ref_state)
    fresh = trade.simulate_day(g2, next_day, *in2, trade.Settings(30), trade.CoinState())
    assert len(carried.k) > 100 and len(fresh.k) > 100


def test_a_day_without_rows_of_the_next_day(two_days):
    g, inputs = two_days
    run_both(grid.head(g, N), DAY, inputs, 30)


# ---------------------------------------------------------------- hand cases on a flat book


def flat_case(seconds: dict[int, float], n: int = N, st_shift: dict[int, int] | None = None):
    """A flat book (bid 100.00, ask 100.02, 1.9998 bps wide) and a forecast only at the given seconds."""
    g = flat_grid(n)
    forecast = np.zeros(lock.DAY_S)
    for k, f in seconds.items():
        forecast[k] = f
    cost = np.full(lock.DAY_S, 10_000.0 * 0.02 / 100.01)
    st = D0 + 1_000 * np.arange(lock.DAY_S, dtype=np.int64) + 5
    for k, shift in (st_shift or {}).items():
        st[k] = D0 + 1_000 * k + shift
    return g, (forecast, cost, st, np.ones(lock.DAY_S, dtype=bool))


def test_one_long_and_one_short_on_a_flat_book():
    g, inputs = flat_case({100: 3.0, 200: -3.0})
    out, state, _ = run_both(g, DAY, inputs, 5)
    assert out.k.tolist() == [100, 200] and out.side.tolist() == [1, -1] and out.signals == 2
    spread = 10_000.0 * math.log(100.02 / 100.0)
    assert out.entry_price.tolist() == [100.02, 100.0] and out.exit_price.tolist() == [100.0, 100.02]
    assert out.net_bps.tolist() == pytest.approx([-spread, -spread], rel=1e-12)
    assert out.gross_bps.tolist() == pytest.approx([0.0, 0.0], abs=1e-12)
    # entry at t + 600 ms, exit sent 5 s after that tick and filled 600 ms later: free 6.2 s after t
    assert out.entry_idx.tolist() == [1_006, 2_006] and out.exit_idx.tolist() == [1_062, 2_062]
    assert out.free_ms.tolist() == [D0 + 106_200, D0 + 206_200] and state.free_ms == D0 + 206_200
    assert out.exit_send_ms.tolist() == [D0 + 105_600, D0 + 205_600]
    assert not out.crossed.any() and state.prev_send_ms == D0 + 200_005
    assert [fills.KINDS[int(v)] for v in out.entry_kind] == ["fill", "fill"]
    assert out.k.dtype == np.int32 and out.side.dtype == np.int8 and out.free_ms.dtype == np.int64
    assert out.crossed.dtype == bool and out.net_bps.dtype == np.float64 and out.entry_kind.dtype == np.int8


def test_a_signal_must_exceed_the_cost_strictly():
    c = 10_000.0 * 0.02 / 100.01
    g, inputs = flat_case({100: c, 200: -c, 300: np.nextafter(c, 10.0), 400: -np.nextafter(c, 10.0)})
    out, _, _ = run_both(g, DAY, inputs, 5)
    assert out.k.tolist() == [300, 400] and out.signals == 2


def test_no_entry_while_a_position_is_open():
    # the position of second 100 is free at 106.2 s: 106 is too early, 107 is free but inside the 9 s gap, 109 passes
    g, inputs = flat_case({100: 3.0, 106: 3.0, 107: 3.0, 109: 3.0})
    out, _, _ = run_both(g, DAY, inputs, 5)
    assert out.k.tolist() == [100, 109] and out.signals == 4
    # with a 30 s hold the coin is busy until 131.2 s
    g, inputs = flat_case({100: 3.0, 109: 3.0, 131: 3.0, 132: 3.0})
    out, _, _ = run_both(g, DAY, inputs, 30)
    assert out.k.tolist() == [100, 132]


def test_the_entry_gap_is_measured_between_sending_instants():
    # 9 s apart on the clock, but the second row was sampled 30 ms earlier in its tick: 8,970 ms between the sends
    g, inputs = flat_case({100: 3.0, 109: 3.0, 118: 3.0}, st_shift={100: 40, 109: 10, 118: 10})
    out, _, _ = run_both(g, DAY, inputs, 5)
    assert out.k.tolist() == [100, 118]
    g, inputs = flat_case({100: 3.0, 109: 3.0}, st_shift={100: 40, 109: 40})
    out, _, _ = run_both(g, DAY, inputs, 5)
    assert out.k.tolist() == [100, 109]  # exactly 9,000 ms passes


def test_the_last_two_minutes_of_an_hour_send_no_entry():
    g, inputs = flat_case({3_480: 3.0, 3_481 + 3_600: 3.0, 3_599 + 7_200: 3.0, 3_600 * 4: 3.0})
    out, _, _ = run_both(g, DAY, inputs, 5)
    assert out.k.tolist() == [3_480, 14_400] and out.signals == 4


def test_a_lost_order_leaves_the_coin_free_and_counts_for_the_gap():
    g, inputs = flat_case({100: 3.0, 105: 3.0, 109: 3.0})
    g.exch[1_000:] = data.MISSING_TIME  # rows are present but no frame time: nothing can fill from second 100 on
    out, state, _ = run_both(g, DAY, inputs, 5)
    assert out.k.tolist() == [100, 109]
    assert [fills.KINDS[int(v)] for v in out.entry_kind] == ["lost", "lost"] and out.exit_kind.tolist() == [-1, -1]
    assert out.free_ms.tolist() == [D0 + 100_000, D0 + 109_000] and state.free_ms == trade.NEVER_MS
    assert state.prev_send_ms == D0 + 109_005 and np.isnan(out.net_bps).all() and not out.crossed.any()


def test_a_fallback_entry_near_midnight_exits_in_the_next_day():
    k = lock.DAY_S - 122  # 23:57:58, the last second of its hour that may send
    hole = slice(10 * k + 4, 10 * (lock.DAY_S - 2))  # no row from just after t until 23:59:58
    for n in (2 * N, N):
        g, inputs = flat_case({k: 3.0}, n=n)
        g.present[hole] = False
        out, _, _ = run_both(g, DAY, inputs, 5)
        assert out.k.tolist() == [k] and fills.KINDS[int(out.entry_kind[0])] == "fallback"
        assert int(out.entry_idx[0]) == 10 * (lock.DAY_S - 2)
        assert int(out.exit_idx[0]) == 10 * (lock.DAY_S - 2) + 56 >= N  # 5.6 s after E: in the next UTC day
        assert bool(out.crossed[0])
        # with the next day's rows the exit fills there; without them (after HARD_LAST_DATE) from the earlier row alone
        assert fills.KINDS[int(out.exit_kind[0])] == ("fill" if n == 2 * N else "alone")


def test_an_exit_in_the_next_day_searches_that_day():
    """R6.10: the exit of a late fallback entry has its fill tick in the next UTC day and may fall back there."""
    k = lock.DAY_S - 122
    g, inputs = flat_case({k: 3.0}, n=2 * N)
    g.present[10 * k + 4 : 10 * (lock.DAY_S - 2)] = False
    g.present[N + 30 : N + 101] = False  # the exit's fill tick N + 36 and more than 2 s after it
    out, _, _ = run_both(g, DAY, inputs, 5)
    assert int(out.exit_idx[0]) == N + 101 and fills.KINDS[int(out.exit_kind[0])] == "fallback"
    assert int(out.free_ms[0]) == D0 + 100 * (N + 101)


def test_the_fill_tick_is_counted_from_the_decision_second_not_from_the_sending_instant():
    # a row sampled 150 ms after its tick (not expected from the recorder): T is still t + 600 ms
    g, inputs = flat_case({100: 3.0}, st_shift={100: 150})
    out, _, _ = run_both(g, DAY, inputs, 5)
    # the row at T = t + 600 ms holds a frame from t + 480 ms, older than the send at t + 150 ms plus 429 ms:
    # the order is MOVED to the next row, whose frame is from t + 580 ms
    assert fills.KINDS[int(out.entry_kind[0])] == "moved" and int(out.entry_idx[0]) == 1_007


def test_an_exit_that_ends_exactly_at_the_hour_is_not_crossed():
    # t = 3,480 s: E at 3,480.6 s, exit filled at 3,486.2 s (h = 5): inside the hour
    g, inputs = flat_case({3_480: 3.0})
    out, _, _ = run_both(g, DAY, inputs, 5)
    assert not out.crossed[0]
    # a hole pushes the exit fill to exactly the hour start (not crossed) and to one tick after it (crossed)
    for last_missing, want in ((35_999, False), (36_000, True)):
        g, inputs = flat_case({3_480: 3.0})
        g.present[34_862 : last_missing + 1] = False  # the exit's fill tick 34,862 and the rows up to the hour
        out, _, _ = run_both(g, DAY, inputs, 5)
        assert int(out.exit_idx[0]) == last_missing + 1 and bool(out.crossed[0]) == want


def test_refuses_wrong_shapes():
    g, inputs = flat_case({100: 3.0})
    ok = trade.Settings(5)
    with pytest.raises(ValueError):
        trade.simulate_day(g, DAY + dt.timedelta(days=1), *inputs, ok, trade.CoinState())
    with pytest.raises(ValueError):
        trade.simulate_day(grid.head(g, N - 1), DAY, *inputs, ok, trade.CoinState())
    f, c, st, u = inputs
    with pytest.raises(ValueError):
        trade.simulate_day(g, DAY, f[:-1], c, st, u, ok, trade.CoinState())
    empty = trade.simulate_day(g, DAY, np.zeros(lock.DAY_S), c, st, u, ok, trade.CoinState())
    assert len(empty.k) == 0 and empty.signals == 0 and empty.k.dtype == np.int32 and empty.net_bps.dtype == np.float64


def test_imports_stay_inside_the_package():
    tree = ast.parse(Path(trade.__file__).read_text(encoding="utf-8"))
    seen = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            seen.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            if node.module == "horizon.f1":
                assert {alias.name for alias in node.names} <= {"data", "fills", "grid", "lock", "readings"}
            else:
                seen.add(node.module)
    assert seen <= {"__future__", "dataclasses", "datetime", "math", "numpy"}, seen


def test_the_decision_row_and_the_entry_row_are_the_earlier_rows():
    # entry: no row from t + 100 ms to the fill tick, so the order is MOVED and the worse of the decision row and the
    # later row fills it; the decision row's ask is the higher one
    k = 100
    g, inputs = flat_case({k: 3.0})
    g.present[10 * k + 1 : 10 * k + 7] = False
    g.ask[10 * k] = 100.05
    out, _, _ = run_both(g, DAY, inputs, 5)
    assert fills.KINDS[int(out.entry_kind[0])] == "moved" and out.entry_price[0] == 100.05
    # exit of a long: no row from just after E to the exit's fill tick; the entry row E's bid is the lower one
    g, inputs = flat_case({k: 3.0})
    e = 10 * k + 6
    g.present[e + 1 : e + 57] = False
    g.bid[e] = 99.95
    out, _, _ = run_both(g, DAY, inputs, 5)
    assert int(out.entry_idx[0]) == e and fills.KINDS[int(out.exit_kind[0])] == "moved"
    assert out.exit_price[0] == 99.95


def test_a_fallback_never_reaches_into_the_next_day():
    # entry: every row from the fill tick to midnight is missing; the next day's rows do not rescue it
    k = lock.DAY_S - 122
    g, inputs = flat_case({k: 3.0}, n=2 * N)
    g.present[10 * k + 6 : N] = False
    out, _, _ = run_both(g, DAY, inputs, 5)
    assert fills.KINDS[int(out.entry_kind[0])] == "lost"
    # exit: its fill tick lies before midnight and every row from there to midnight is missing: it is filled from
    # the earlier row alone, not from the next day's rows
    k = lock.DAY_S - 200
    g, inputs = flat_case({k: 3.0}, n=2 * N)
    e = 10 * k + 6
    assert e + 56 < N
    g.present[e + 1 : N] = False
    out, _, _ = run_both(g, DAY, inputs, 5)
    assert int(out.entry_idx[0]) == e and fills.KINDS[int(out.exit_kind[0])] == "alone"
    assert int(out.exit_idx[0]) < N
