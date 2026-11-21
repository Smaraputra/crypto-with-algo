"""horizon-f1 features: the vectorised module against a slow reference written straight from rules 2 to 4 of the lock.

The reference (ref_second) follows the text one second at a time with plain loops. It is the lead's independent
reading of the rules and shares no code with horizon/f1/features.py.
"""

from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pytest

from horizon import f1_stream_measure as m
from horizon.f1 import data, features, grid, lock, readings

PRE = features.PRE_TICKS
N = grid.N_TICKS
LATER_DAY = lock.READ_FIRST_DATE + dt.timedelta(days=3)
NAMES = readings.FEATURE_NAMES


def synth_grid(rng: np.random.Generator, start_ms: int, n: int, base: float, holes: bool = True) -> grid.VenueGrid:
    """A venue grid with sticky prices (so the equality branches of the order-flow term occur) and missing rows."""
    t = start_ms + 100 * np.arange(n, dtype=np.int64)
    walk = base * np.exp(np.cumsum(rng.normal(0.0, 1.5e-5, n)))
    bid = np.round(walk, 2)
    ask = bid + 0.01 * rng.integers(1, 4, n)
    bid_sz = np.round(rng.uniform(0.01, 5.0, n), 3)
    ask_sz = np.round(rng.uniform(0.01, 5.0, n), 3)
    present = rng.random(n) > 0.03
    if holes:
        for start in rng.integers(0, n, 60):
            present[start : start + int(rng.integers(3, 400))] = False
        big = int(rng.integers(n // 4, n // 2))
        present[big : big + 4_500] = False  # 450 s without a row
    claimed = present | (rng.random(n) < 0.01)
    st = t + rng.integers(0, 50, n)
    recv = st - rng.integers(1, 200, n)
    exch = recv - rng.integers(80, 200, n)
    nan = np.nan
    return grid.VenueGrid(
        start_ms=start_ms,
        claimed=claimed,
        present=present,
        st=np.where(claimed, st, data.MISSING_TIME),
        exch=np.where(claimed, exch, data.MISSING_TIME),
        recv=np.where(claimed, recv, data.MISSING_TIME),
        bid=np.where(present, bid, nan),
        ask=np.where(present, ask, nan),
        bid_sz=np.where(present, bid_sz, nan),
        ask_sz=np.where(present, ask_sz, nan),
        rt100=np.where(present, rng.uniform(0.1, 3.0, n), nan),
        duplicates=0,
    )


def synth_prints(rng: np.random.Generator, lo_ms: int, hi_ms: int, n: int) -> data.PrintRows:
    pt = rng.integers(lo_ms, hi_ms, n).astype(np.int64)
    delay = rng.integers(20, 400, n)
    late = rng.random(n) < 0.05
    delay = np.where(late, rng.integers(500, 3_500, n), delay)
    liq = rng.random(n) < 0.04
    return data.PrintRows(
        t=pt,
        recv=pt + delay,
        usd=np.round(rng.uniform(1.0, 5_000.0, n), 2),
        buy=rng.random(n) < 0.5,
        liq=liq,
        trade=~liq,
        fee_class=np.zeros(n, dtype=np.int8),
    )


def make_day(seed: int, day: dt.date, with_prev: bool, n_prints: int = 60_000):
    rng = np.random.default_rng(seed)
    d0 = data.day_start_ms(day)
    lit = synth_grid(rng, d0, N, 100.0)
    bnc = synth_grid(rng, d0, N, 100.03)
    prints = synth_prints(rng, d0, d0 + lock.DAY_MS, n_prints)
    gap_mask = np.zeros(lock.DAY_S, dtype=bool)
    gap_mask[5_000:5_040] = True
    gap_mask[70_000] = True
    if not with_prev:
        return features.make_inputs(day, lit, bnc, prints, gap_mask)
    p0 = d0 - lock.DAY_MS
    prev_l = synth_grid(rng, p0, N, 100.0, holes=False)
    prev_b = synth_grid(rng, p0, N, 100.03, holes=False)
    prev_p = synth_prints(rng, p0, p0 + lock.DAY_MS, n_prints)
    return features.make_inputs(day, lit, bnc, prints, gap_mask, prev_l, prev_b, prev_p)


def _state(g: grid.VenueGrid, idx: int) -> int:
    for j in (idx, idx - 1, idx - 2):
        if j >= 0 and g.present[j]:
            return j
    return -1


def _mid(g: grid.VenueGrid, j: int) -> float:
    return (float(g.bid[j]) + float(g.ask[j])) / 2.0


def _clip(v: float, lo: float, hi: float) -> float:
    return min(max(v, lo), hi)


def _ofi(g: grid.VenueGrid, i: int, w: int):
    width = w // 100
    s0, s1 = _state(g, i - width), _state(g, i)
    rows = [n for n in range(i - width + 1, i + 1) if g.present[n]]
    if s0 < 0 or s1 < 0 or 10 * len(rows) < 9 * width:
        return None
    seq = [s0, *rows]
    total = 0.0
    for p, n in zip(seq[:-1], seq[1:], strict=True):
        total += (
            (g.bid[n] >= g.bid[p]) * g.bid_sz[n]
            - (g.bid[n] <= g.bid[p]) * g.bid_sz[p]
            - (g.ask[n] <= g.ask[p]) * g.ask_sz[n]
            + (g.ask[n] >= g.ask[p]) * g.ask_sz[p]
        )
    depth = sum(float(g.bid_sz[n] + g.ask_sz[n]) for n in rows) / len(rows)
    return _clip(float(total) / depth, -lock.OFI_CLIP, lock.OFI_CLIP)


def ref_second(inp: features.DayInputs, k: int) -> dict:
    """Rules 2 to 4 for one second, one loop at a time. None is an undefined feature."""
    lit, bnc, pr = inp.lighter, inp.binance, inp.prints
    d0 = data.day_start_ms(inp.day)
    t = d0 + 1_000 * k
    i = PRE + 10 * k
    x: dict[str, float | None] = {}
    row = bool(lit.present[i])

    # Lighter features: the row at tick t itself is the state, and its st is the decision instant
    if row:
        x["l_imb"] = float((lit.bid_sz[i] - lit.ask_sz[i]) / (lit.bid_sz[i] + lit.ask_sz[i]))
        raw_spread = 10_000.0 * float(lit.ask[i] - lit.bid[i]) / _mid(lit, i)
        x["l_spread"] = _clip(raw_spread, 0.0, lock.SPREAD_CLIP)
        for w in lock.RET_WINDOWS_MS:
            j = _state(lit, i - w // 100)
            x[f"l_ret_{w}"] = (
                None
                if j < 0
                else _clip(10_000.0 * math.log(_mid(lit, i) / _mid(lit, j)), -lock.RET_CLIP, lock.RET_CLIP)
            )
        for w in lock.OFI_WINDOWS_MS:
            x[f"l_ofi_{w}"] = _ofi(lit, i, w)
        st = int(lit.st[i])
        for name, w, only_liq in [(f"l_flow_{w}", w, False) for w in lock.FLOW_WINDOWS_MS] + [
            ("l_liq", lock.LIQ_WINDOW_MS, True)
        ]:
            if t - w < lock.READ_START_MS:
                x[name] = None
                continue
            sel = (pr.t >= t - w) & (pr.t < t) & (pr.recv <= st)
            if only_liq:
                sel &= pr.liq
            buy = float(sum(pr.usd[sel & pr.buy].tolist()))
            sell = float(sum(pr.usd[sel & ~pr.buy].tolist()))
            x[name] = (buy - sell) / (buy + sell) if int(sel.sum()) > 0 else 0.0
    else:
        raw_spread = float("nan")
        st = data.MISSING_TIME
        for name in readings.LIGHTER_FEATURE_NAMES:
            x[name] = None

    # Binance features from the Binance state at t
    b = _state(bnc, i)
    if b >= 0:
        x["b_imb"] = float((bnc.bid_sz[b] - bnc.ask_sz[b]) / (bnc.bid_sz[b] + bnc.ask_sz[b]))
        x["b_spread"] = _clip(10_000.0 * float(bnc.ask[b] - bnc.bid[b]) / _mid(bnc, b), 0.0, lock.SPREAD_CLIP)
        for w in lock.RET_WINDOWS_MS:
            j = _state(bnc, i - w // 100)
            x[f"b_ret_{w}"] = (
                None
                if j < 0
                else _clip(10_000.0 * math.log(_mid(bnc, b) / _mid(bnc, j)), -lock.RET_CLIP, lock.RET_CLIP)
            )
        for w in lock.OFI_WINDOWS_MS:
            x[f"b_ofi_{w}"] = _ofi(bnc, i, w)
        gap = None
        sl = _state(lit, i)
        if sl >= 0 and t - 1_000 * lock.GAP_WINDOW_S >= lock.READ_START_MS:
            past = []
            for u in range(k - lock.GAP_WINDOW_S, k):
                iu = PRE + 10 * u
                a, c = _state(lit, iu), _state(bnc, iu)
                if a >= 0 and c >= 0:
                    past.append(10_000.0 * math.log(_mid(bnc, c) / _mid(lit, a)))
            if len(past) >= lock.GAP_MIN_POINTS:
                now = 10_000.0 * math.log(_mid(bnc, b) / _mid(lit, sl))
                gap = _clip(now - sum(past) / len(past), -lock.GAP_CLIP, lock.GAP_CLIP)
        x["b_gap"] = gap
    else:
        for name in readings.BINANCE_FEATURE_NAMES:
            x[name] = None

    lighter_ok = all(x[n] is not None for n in readings.LIGHTER_FEATURE_NAMES)
    binance_ok = all(x[n] is not None for n in readings.BINANCE_FEATURE_NAMES)
    usable = row and b >= 0 and lighter_ok and binance_ok and not bool(inp.gap_mask[k])
    if not row:
        reason = 1
    elif b < 0:
        reason = 2
    elif not lighter_ok:
        reason = 3
    elif any(x[n] is None for n in readings.BINANCE_FEATURE_NAMES[:-1]):
        reason = 4
    elif x["b_gap"] is None:
        reason = 5
    elif inp.gap_mask[k]:
        reason = 6
    else:
        reason = 0

    y = []
    for h in features.HORIZONS_S:
        a = i + lock.FILL_DELAY_MS // 100
        c = a + 10 * h
        if c < PRE + N and lit.present[a] and lit.present[c]:
            y.append(10_000.0 * math.log(_mid(lit, c) / _mid(lit, a)))
        else:
            y.append(None)
    return {
        "x": [x[n] for n in NAMES],
        "usable": usable,
        "reason": reason,
        "lighter_ok": lighter_ok,
        "binance_ok": binance_ok,
        "st": st,
        "spread": raw_spread,
        "y": y,
    }


def assert_second(out: features.DayFeatures, inp: features.DayInputs, k: int) -> None:
    ref = ref_second(inp, k)
    for col, (name, want) in enumerate(zip(NAMES, ref["x"], strict=True)):
        got = float(out.x[k, col])
        if want is None:
            assert math.isnan(got), (k, name, got)
        else:
            assert got == pytest.approx(want, rel=1e-9, abs=1e-9), (k, name)
    assert bool(out.usable[k]) == ref["usable"], k
    assert int(out.reason[k]) == ref["reason"], k
    assert bool(out.lighter_ok[k]) == ref["lighter_ok"], k
    assert bool(out.binance_ok[k]) == ref["binance_ok"], k
    assert int(out.st[k]) == ref["st"], k
    if math.isnan(ref["spread"]):
        assert math.isnan(float(out.spread[k])), k
    else:
        assert float(out.spread[k]) == pytest.approx(ref["spread"], rel=1e-12), k
    for col, want in enumerate(ref["y"]):
        got = float(out.y[k, col])
        if want is None:
            assert math.isnan(got), (k, "y", col)
        else:
            assert got == pytest.approx(want, rel=1e-9, abs=1e-12), (k, "y", col)


def sample_seconds(inp: features.DayInputs, seed: int, n: int) -> list[int]:
    """Edge seconds, seconds right after late prints, seconds around holes, and random ones."""
    rng = np.random.default_rng(seed)
    d0 = data.day_start_ms(inp.day)
    ks = {0, 1, 2, 4, 5, 6, 29, 30, 31, 149, 150, 151, 299, 300, 301, 4_999, 5_000, 5_039, 5_040, 70_000}
    ks |= {lock.DAY_S - 1, lock.DAY_S - 2, lock.DAY_S - 31, lock.DAY_S - 61, lock.DAY_S - 62}
    late = np.flatnonzero(inp.prints.recv - inp.prints.t > 900)[:60]
    for p in late:
        k1 = int((inp.prints.t[p] - d0) // 1_000) + 1
        ks |= {k1, k1 + 1, k1 + 2, k1 + 3}
    edges = np.flatnonzero(np.diff(inp.lighter.present[PRE:].astype(np.int8)) != 0)[:40]
    for e in edges:
        ks |= {int(e) // 10, int(e) // 10 + 1, int(e) // 10 + 30}
    ks |= {int(v) for v in rng.integers(0, lock.DAY_S, n)}
    return sorted(k for k in ks if 0 <= k < lock.DAY_S)


@pytest.fixture(scope="module")
def later_day():
    inp = make_day(20261122, LATER_DAY, with_prev=True)
    return inp, features.compute_day(inp)


@pytest.fixture(scope="module")
def first_day():
    inp = make_day(20261123, lock.READ_FIRST_DATE, with_prev=False)
    return inp, features.compute_day(inp)


def test_shapes_and_dtypes(later_day):
    inp, out = later_day
    assert len(inp.lighter) == len(inp.binance) == PRE + N
    assert inp.lighter.start_ms == data.day_start_ms(LATER_DAY) - 100 * PRE
    assert out.x.shape == (lock.DAY_S, lock.FEATURES) and out.x.dtype == np.float64
    assert out.y.shape == (lock.DAY_S, 6) and out.y.dtype == np.float64
    assert features.HORIZONS_S == (5, 10, 30, 1, 2, 60)
    for arr, kind in ((out.usable, bool), (out.lighter_ok, bool), (out.binance_ok, bool)):
        assert arr.shape == (lock.DAY_S,) and arr.dtype == kind
    assert out.reason.dtype == np.int8 and out.st.dtype == np.int64 and out.spread.dtype == np.float64
    assert features.REASONS[0] == "usable" and len(features.REASONS) == 7


def test_matches_the_reference_on_a_later_day(later_day):
    inp, out = later_day
    ks = set(sample_seconds(inp, 1, 260))
    # every reason must occur on this day, and the reference is asked about seconds of each
    assert set(np.unique(out.reason).tolist()) == set(range(7))
    for r in range(7):
        hits = np.flatnonzero(out.reason == r)
        ks |= {int(v) for v in hits[:: max(1, len(hits) // 8)][:8]}
    assert len(ks) > 300
    for k in sorted(ks):
        assert_second(out, inp, k)
    assert 0.3 < out.usable.mean() < 0.999


def test_matches_the_reference_on_the_first_day(first_day):
    inp, out = first_day
    ks = sorted(set(range(0, 340)) | set(sample_seconds(inp, 2, 120)))
    for k in ks:
        assert_second(out, inp, k)


def test_first_day_rule(first_day):
    inp, out = first_day
    col = {n: i for i, n in enumerate(NAMES)}
    assert not inp.lighter.present[:PRE].any() and not inp.binance.present[:PRE].any()
    assert np.isnan(out.x[:30, col["l_flow_30000"]]).all() and np.isnan(out.x[:30, col["l_liq"]]).all()
    assert np.isnan(out.x[:5, col["l_flow_5000"]]).all() and np.isnan(out.x[:1, col["l_flow_1000"]]).all()
    assert np.isnan(out.x[:300, col["b_gap"]]).all()
    assert not out.usable[:300].any()
    rows = inp.lighter.present[PRE + 10 * np.arange(1, 5)]
    assert (~np.isnan(out.x[1:5, col["l_flow_1000"]]) == rows).all()
    assert out.usable[300:2_000].any()


def test_a_later_day_has_no_first_day_rule(later_day):
    inp, out = later_day
    col = {n: i for i, n in enumerate(NAMES)}
    rows = inp.lighter.present[PRE + 10 * np.arange(0, 30)]
    assert (~np.isnan(out.x[:30, col["l_flow_30000"]]) == rows).all()
    assert out.usable[:300].any()


def test_reason_zero_exactly_when_usable(later_day):
    _, out = later_day
    assert ((out.reason == 0) == out.usable).all()
    assert out.reason.min() >= 0 and out.reason.max() <= 6
    assert (out.usable <= (out.lighter_ok & out.binance_ok)).all()
    assert not np.isnan(out.x[out.usable]).any()
    assert not out.usable[5_000:5_040].any() and not out.usable[70_000]


def test_targets_stay_inside_the_day(later_day):
    inp, out = later_day
    for col, h in enumerate(features.HORIZONS_S):
        last_tick = 10 * np.arange(lock.DAY_S) + lock.FILL_DELAY_MS // 100 + 10 * h
        assert np.isnan(out.y[last_tick >= N, col]).all()
        inside = np.flatnonzero(last_tick < N)
        a = PRE + 10 * inside + lock.FILL_DELAY_MS // 100
        both = inp.lighter.present[a] & inp.lighter.present[a + 10 * h]
        assert (~np.isnan(out.y[inside, col]) == both).all()
        assert (last_tick >= N).sum() == h


def test_usable_agrees_with_the_measurement(later_day):
    inp, out = later_day

    def arr(g: grid.VenueGrid) -> m.Arr:
        a = m.Arr()
        lo = m.PRE - PRE
        a.seen[lo : lo + PRE + N] = g.claimed
        a.pres[lo : lo + PRE + N] = g.present
        a.ok[lo : lo + PRE + N] = g.present
        a.st[lo : lo + PRE + N] = g.st
        return a

    usable, _ = m.usable_flags(arr(inp.lighter), arr(inp.binance), inp.gap_mask)
    assert np.array_equal(usable, out.usable)


def test_nothing_after_the_decision_instant_is_read(later_day):
    """Scramble every quote row after a cut tick and every print the cut second may not see: the features of every
    second up to the cut stay bit for bit the same."""
    inp, out = later_day
    cut = 40_000
    i_cut = PRE + 10 * cut
    st_cut = int(inp.lighter.st[i_cut]) if inp.lighter.present[i_cut] else data.day_start_ms(LATER_DAY) + 1_000 * cut
    rng = np.random.default_rng(99)

    def scramble(g: grid.VenueGrid) -> grid.VenueGrid:
        other = synth_grid(rng, g.start_ms, len(g), 250.0)
        keep = np.arange(len(g)) <= i_cut
        pick = lambda a, b: np.where(keep, a, b)  # noqa: E731
        return grid.VenueGrid(
            start_ms=g.start_ms,
            claimed=pick(g.claimed, other.claimed),
            present=pick(g.present, other.present),
            st=pick(g.st, other.st),
            exch=pick(g.exch, other.exch),
            recv=pick(g.recv, other.recv),
            bid=pick(g.bid, other.bid),
            ask=pick(g.ask, other.ask),
            bid_sz=pick(g.bid_sz, other.bid_sz),
            ask_sz=pick(g.ask_sz, other.ask_sz),
            rt100=pick(g.rt100, other.rt100),
            duplicates=0,
        )

    pr = inp.prints
    t_cut = data.day_start_ms(LATER_DAY) + 1_000 * cut
    hidden = (pr.t >= t_cut) | (pr.recv > st_cut)
    assert hidden.any() and (~hidden).any()
    prints2 = data.PrintRows(
        t=pr.t,
        recv=pr.recv,
        usd=np.where(hidden, pr.usd * 7.0 + 1.0, pr.usd),
        buy=np.where(hidden, ~pr.buy, pr.buy),
        liq=np.where(hidden, ~pr.liq, pr.liq),
        trade=pr.trade,
        fee_class=pr.fee_class,
    )
    inp2 = features.DayInputs(
        day=inp.day, lighter=scramble(inp.lighter), binance=scramble(inp.binance), prints=prints2, gap_mask=inp.gap_mask
    )
    out2 = features.compute_day(inp2)
    upto = cut + 1
    assert np.array_equal(out.x[:upto], out2.x[:upto], equal_nan=True)
    assert np.array_equal(out.usable[:upto], out2.usable[:upto])
    assert np.array_equal(out.st[:upto], out2.st[:upto])
    assert np.array_equal(out.spread[:upto], out2.spread[:upto], equal_nan=True)
    # and the scramble did change what comes after
    assert not np.array_equal(out.x[upto : upto + 500], out2.x[upto : upto + 500], equal_nan=True)


def test_make_inputs_guards():
    day = LATER_DAY
    d0 = data.day_start_ms(day)
    g = grid.empty_grid(d0, N)
    none = data.PrintRows(*(np.zeros(0, dtype=t) for t in (np.int64, np.int64, np.float64, bool, bool, bool, np.int8)))
    mask = np.zeros(lock.DAY_S, dtype=bool)
    inp = features.make_inputs(day, g, g, none, mask)
    assert len(inp.lighter) == PRE + N and not features.compute_day(inp).usable.any()
    with pytest.raises(ValueError):
        features.make_inputs(day, grid.empty_grid(d0 + 100, N), g, none, mask)
    with pytest.raises(ValueError):
        features.make_inputs(day, grid.empty_grid(d0, N - 1), g, none, mask)
    with pytest.raises(ValueError):
        features.make_inputs(day, g, g, none, np.zeros(lock.DAY_S - 1, dtype=bool))
    with pytest.raises(ValueError):
        features.make_inputs(day, g, g, none, np.zeros(lock.DAY_S, dtype=np.int8))
    first = lock.READ_FIRST_DATE
    f0 = data.day_start_ms(first)
    with pytest.raises(ValueError):
        features.make_inputs(
            first,
            grid.empty_grid(f0, N),
            grid.empty_grid(f0, N),
            none,
            mask,
            prev_lighter=grid.empty_grid(f0 - lock.DAY_MS, N),
        )


def test_prints_of_the_previous_day_reach_the_first_seconds():
    """A print 10 s before midnight counts in the 30 s flow of the first seconds of the next day."""
    day = LATER_DAY
    d0 = data.day_start_ms(day)
    rng = np.random.default_rng(5)
    lit = synth_grid(rng, d0, N, 100.0, holes=False)
    bnc = synth_grid(rng, d0, N, 100.03, holes=False)
    prev_l = synth_grid(rng, d0 - lock.DAY_MS, N, 100.0, holes=False)
    prev_b = synth_grid(rng, d0 - lock.DAY_MS, N, 100.03, holes=False)
    one = lambda t, recv, buy: data.PrintRows(  # noqa: E731
        t=np.array([t], dtype=np.int64),
        recv=np.array([recv], dtype=np.int64),
        usd=np.array([100.0]),
        buy=np.array([buy]),
        liq=np.array([False]),
        trade=np.array([True]),
        fee_class=np.zeros(1, dtype=np.int8),
    )
    none = data.PrintRows(*(np.zeros(0, dtype=t) for t in (np.int64, np.int64, np.float64, bool, bool, bool, np.int8)))
    mask = np.zeros(lock.DAY_S, dtype=bool)
    inp = features.make_inputs(day, lit, bnc, none, mask, prev_l, prev_b, one(d0 - 10_000, d0 - 9_900, True))
    out = features.compute_day(inp)
    col = NAMES.index("l_flow_30000")
    rows = inp.lighter.present[PRE + 10 * np.arange(0, 40)]
    want = np.where(np.arange(40) <= 20, 1.0, 0.0)  # in [t - 30 s, t) for t up to 20 s after midnight
    assert np.array_equal(out.x[:40, col][rows], want[rows])
    assert rows.sum() > 30


def test_imports_stay_inside_the_package():
    import ast
    from pathlib import Path

    tree = ast.parse(Path(features.__file__).read_text(encoding="utf-8"))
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
    assert seen <= {"__future__", "dataclasses", "datetime", "numpy", "numpy.lib.stride_tricks"}, seen


def _quiet_day(seed: int):
    """A later day with no holes, so that single planted rows and prints decide the outcome."""
    rng = np.random.default_rng(seed)
    d0 = data.day_start_ms(LATER_DAY)
    lit = synth_grid(rng, d0, N, 100.0, holes=False)
    bnc = synth_grid(rng, d0, N, 100.03, holes=False)
    prev_l = synth_grid(rng, d0 - lock.DAY_MS, N, 100.0, holes=False)
    prev_b = synth_grid(rng, d0 - lock.DAY_MS, N, 100.03, holes=False)
    return d0, lit, bnc, prev_l, prev_b


def _prints(rows: list[tuple[int, int, bool]]) -> data.PrintRows:
    n = len(rows)
    return data.PrintRows(
        t=np.array([r[0] for r in rows], dtype=np.int64),
        recv=np.array([r[1] for r in rows], dtype=np.int64),
        usd=np.full(n, 100.0),
        buy=np.array([r[2] for r in rows], dtype=bool),
        liq=np.zeros(n, dtype=bool),
        trade=np.ones(n, dtype=bool),
        fee_class=np.zeros(n, dtype=np.int8),
    )


def test_the_front_of_the_grid_reaches_the_gap_window_and_its_carry():
    assert features.PRE_TICKS >= 10 * lock.GAP_WINDOW_S + grid.CARRY_TICKS
    assert features.PRE_TICKS >= max(lock.OFI_WINDOWS_MS) // lock.TICK_MS + grid.CARRY_TICKS


def test_the_spread_feature_is_clipped_and_the_cost_is_not():
    d0, lit, bnc, prev_l, prev_b = _quiet_day(31)
    k = 1_000
    i = 10 * k
    for g in (lit, bnc):
        g.present[i] = True
        g.claimed[i] = True
        g.st[i] = d0 + 100 * i + 7
        g.bid[i], g.ask[i], g.bid_sz[i], g.ask_sz[i] = 100.0, 101.0, 1.0, 1.0  # about 99.5 bps wide
    none = _prints([])
    inp = features.make_inputs(LATER_DAY, lit, bnc, none, np.zeros(lock.DAY_S, dtype=bool), prev_l, prev_b, none)
    out = features.compute_day(inp)
    wide = 10_000.0 * 1.0 / 100.5
    assert out.x[k, NAMES.index("l_spread")] == lock.SPREAD_CLIP
    assert out.x[k, NAMES.index("b_spread")] == lock.SPREAD_CLIP
    assert out.spread[k] == pytest.approx(wide, rel=1e-12) and out.spread[k] > lock.SPREAD_CLIP
    assert_second(out, inp, k)


def test_a_print_received_exactly_at_the_decision_instant_counts():
    d0, lit, bnc, prev_l, prev_b = _quiet_day(32)
    col = NAMES.index("l_flow_1000")
    ka, kb, kc = 2_000, 3_000, 4_000
    for k in (ka, kb, kc):
        lit.present[10 * k] = True
        lit.claimed[10 * k] = True
        lit.st[10 * k] = d0 + 1_000 * k + 20
        lit.bid[10 * k], lit.ask[10 * k], lit.bid_sz[10 * k], lit.ask_sz[10 * k] = 100.0, 100.02, 1.0, 1.0
    st = {k: d0 + 1_000 * k + 20 for k in (ka, kb, kc)}
    prints = _prints(
        [
            # second ka: a buy received exactly at the decision instant counts, a sell one millisecond later does not
            (d0 + 1_000 * ka - 500, st[ka], True),
            (d0 + 1_000 * ka - 400, st[ka] + 1, False),
            # second kb: the same buy alone (no late print beside it)
            (d0 + 1_000 * kb - 500, st[kb], True),
            # second kc: only a late sell, so nothing counts and the flow is exactly zero
            (d0 + 1_000 * kc - 300, st[kc] + 1, False),
        ]
    )
    none = _prints([])
    inp = features.make_inputs(LATER_DAY, lit, bnc, prints, np.zeros(lock.DAY_S, dtype=bool), prev_l, prev_b, none)
    out = features.compute_day(inp)
    assert out.x[ka, col] == 1.0 and out.x[kb, col] == 1.0 and out.x[kc, col] == 0.0
    # one second later the late prints have arrived and are still inside the 5 s and 30 s windows
    col5 = NAMES.index("l_flow_5000")
    if inp.lighter.present[features.PRE_TICKS + 10 * (ka + 1)]:
        assert out.x[ka + 1, col5] == 0.0  # one buy and one sell of 100 USD
    if inp.lighter.present[features.PRE_TICKS + 10 * (kc + 1)]:
        assert out.x[kc + 1, col5] == -1.0
    for k in (ka, ka + 1, kb, kb + 1, kc, kc + 1):
        assert_second(out, inp, k)


def test_the_edges_of_the_print_windows():
    """Four edges by hand: a liquidation stamped exactly at t, a print received seconds late, a print received a
    few milliseconds after a whole second, and a print of the day before more than 15 s before midnight."""
    d0, lit, bnc, prev_l, prev_b = _quiet_day(33)
    k_liq, k_late, k_ms = 5_000, 6_000, 7_000
    seconds = [*range(0, 12), *range(k_liq, k_liq + 2), *range(k_late, k_late + 12), *range(k_ms, k_ms + 2)]
    for k in seconds:
        i = 10 * k
        lit.present[i] = lit.claimed[i] = True
        lit.st[i] = d0 + 1_000 * k + 20
        lit.bid[i], lit.ask[i], lit.bid_sz[i], lit.ask_sz[i] = 100.0, 100.02, 1.0, 1.0
    lit.st[10 * k_ms] = d0 + 1_000 * k_ms + 1  # this row was sampled 1 ms after its tick
    rows = [
        # a liquidation stamped exactly at the whole second k_liq is not in [t - 30 s, t) of that second
        (d0 + 1_000 * k_liq, d0 + 1_000 * k_liq + 5, True, True),
        # a buy received 8 s after its exchange time counts only from the first second whose row was sampled later
        (d0 + 1_000 * k_late + 100, d0 + 1_000 * k_late + 8_100, True, False),
        # a buy received 3 ms after the whole second, after that second's row was sampled
        (d0 + 1_000 * k_ms - 200, d0 + 1_000 * k_ms + 3, True, False),
    ]
    prints = data.PrintRows(
        t=np.array([r[0] for r in rows], dtype=np.int64),
        recv=np.array([r[1] for r in rows], dtype=np.int64),
        usd=np.full(len(rows), 100.0),
        buy=np.array([r[2] for r in rows]),
        liq=np.array([r[3] for r in rows]),
        trade=np.array([not r[3] for r in rows]),
        fee_class=np.zeros(len(rows), dtype=np.int8),
    )
    before = _prints([(d0 - 20_000, d0 - 19_900, False)])  # a sell 20 s before midnight
    inp = features.make_inputs(LATER_DAY, lit, bnc, prints, np.zeros(lock.DAY_S, dtype=bool), prev_l, prev_b, before)
    out = features.compute_day(inp)
    liq, f1, f5, f30 = (NAMES.index(n) for n in ("l_liq", "l_flow_1000", "l_flow_5000", "l_flow_30000"))
    assert out.x[k_liq, liq] == 0.0 and out.x[k_liq + 1, liq] == 1.0
    for k in range(k_late + 1, k_late + 9):  # received at k_late + 8.1 s: no row up to k_late + 8 sees it
        assert out.x[k, f30] == 0.0, k
    assert out.x[k_late + 9, f30] == 1.0 and out.x[k_late + 11, f30] == 1.0
    assert out.x[k_ms, f1] == 0.0 and out.x[k_ms, f5] == 0.0 and out.x[k_ms + 1, f5] == 1.0
    for k in range(0, 11):  # the sell of the day before is in the 30 s window up to second 10
        assert out.x[k, f30] == -1.0, k
    assert out.x[11, f30] == 0.0
    for k in seconds:
        assert_second(out, inp, k)
