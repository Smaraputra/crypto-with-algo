"""horizon-f1 synthetic tape (rule 9): the planted link is where R9.4 puts it, the canary is invisible to a correct
pipeline and visible one second later, and the files read back through the span reader as the arrays they came from.
"""

from __future__ import annotations

import ast
import datetime as dt
import json
from pathlib import Path

import numpy as np
import pytest

from horizon.f1 import data, features, grid, lock, readings, synth

N = grid.N_TICKS
S = lock.DAY_S
DAY = lock.READ_FIRST_DATE + dt.timedelta(days=2)
D0 = data.day_start_ms(DAY)
NAMES = readings.FEATURE_NAMES


def quote_pattern(rng, claimed_until: int = N, holes: bool = True) -> synth.QuotePattern:
    claimed = np.zeros(N, dtype=bool)
    claimed[:claimed_until] = True
    present = claimed & (rng.random(N) > 0.03)
    if holes:
        for at in rng.integers(0, N, 20):
            present[at : at + int(rng.integers(5, 200))] = False
    dst = rng.integers(0, 40, N).astype(np.int32)
    dexch = (dst - rng.integers(100, 200, N)).astype(np.int32)
    dexch[rng.random(N) < 0.01] = synth.NO_TIME
    return synth.QuotePattern(claimed=claimed, present=present, dst=dst, dexch=dexch, drecv=(dst - 20).astype(np.int32))


def pattern_day(seed: int, claimed_until: int = N, n_prints: int = 20_000, holes: bool = True) -> synth.PatternDay:
    rng = np.random.default_rng(seed)
    lighter, binance, prints = {}, {}, {}
    for coin in lock.COINS:
        lighter[coin] = quote_pattern(rng, claimed_until, holes)
        binance[coin] = quote_pattern(rng, claimed_until, holes)
        t_rel = np.sort(rng.integers(0, 100 * claimed_until, n_prints)).astype(np.int64)
        prints[coin] = synth.PrintPattern(
            t_rel=t_rel,
            recv_rel=t_rel + rng.integers(20, 300, n_prints),
            liq=rng.random(n_prints) < 0.05,
            has_tfee=rng.random(n_prints) < 0.3,
        )
    gaps = [
        {"t": 3_601_000, "venue": "lighter", "coin": None, "reason": "disconnect", "from": 3_600_000, "to": 3_601_000}
    ]
    return synth.PatternDay(lighter=lighter, binance=binance, prints=prints, gaps=gaps)


@pytest.fixture(scope="module")
def pattern():
    return pattern_day(1)


@pytest.fixture(scope="module")
def planted(pattern):
    return synth.build_coin_day(DAY, "ETH", pattern, True)


def log_mid(g: grid.VenueGrid, coin: str) -> np.ndarray:
    return 10_000.0 * np.log(((g.bid + g.ask) / 2.0) / synth.BASE_PRICE[coin])


def r2_of(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.corrcoef(a, b)[0, 1] ** 2)


def test_constants_and_beta():
    assert synth.JUMP_TICK == 7 and synth.CANARY_TICK == 8 and synth.CANARY_ROW_TICK == 1
    assert (synth.LOOK_TICK, synth.ANCHOR_TICK) == (1, 3)
    assert (synth.CANARY_SCALE, synth.LOOK_SCALE, synth.ANCHOR_SCALE) == (1.5, 1.0, 0.5)
    assert synth.SEEDS == (synth.SEED, synth.SEED + 1)
    assert readings.PLANTED_R2 == 0.01  # the value synth.beta_bps uses
    v = synth.Z_MAX**2 / 3.0
    beta = synth.beta_bps()
    # the 10-second window by hand: z 1 + 9 x 1.5^2 + 0.25, q 1 + 9 x 2^2 + 1, canary 10 x 2.25
    m = 1 + 9 * 2.25 + 0.25 + 1 + 9 * 4.0 + 1 + 10 * 2.25
    assert m == 82.0
    var_y10 = 100 * synth.SIGMA_TICK_BPS**2 + beta**2 * v * m
    assert beta**2 * v / var_y10 == pytest.approx(readings.PLANTED_R2, rel=1e-12)
    # the look and anchor ticks lie after t and before the fill tick, outside every correct target window
    assert 0 < synth.LOOK_TICK < synth.ANCHOR_TICK <= lock.FILL_DELAY_MS // 100
    # the jump of second k lies inside every target window that starts at t + FILL_DELAY_MS, and after tick t
    assert lock.FILL_DELAY_MS // 100 < synth.JUMP_TICK < synth.CANARY_TICK <= lock.FILL_DELAY_MS // 100 + 10
    assert readings.PLANTED_FEATURE == "l_imb"


def test_the_same_inputs_give_the_same_day(pattern, planted):
    again = synth.build_coin_day(DAY, "ETH", pattern, True)
    assert np.array_equal(again.lighter.bid, planted.lighter.bid, equal_nan=True)
    assert np.array_equal(again.z, planted.z) and np.array_equal(again.prints.usd, planted.prints.usd)
    other_coin = synth.build_coin_day(DAY, "SOL", pattern, True)
    other_day = synth.build_coin_day(DAY + dt.timedelta(days=1), "ETH", pattern, True)
    assert not np.array_equal(other_coin.z, planted.z) and not np.array_equal(other_day.z, planted.z)
    repeat = synth.build_coin_day(DAY, "ETH", pattern, True, seed=synth.SEED + 1)  # R9.6's one repeat
    assert not np.array_equal(repeat.z, planted.z) and np.array_equal(repeat.lighter.present, planted.lighter.present)
    for bad in (lock.READ_FIRST_DATE - dt.timedelta(days=1), lock.HARD_LAST_DATE + dt.timedelta(days=1)):
        with pytest.raises(ValueError):
            synth.build_coin_day(bad, "ETH", pattern, True)


def test_jumps_sit_where_the_reading_puts_them():
    full = pattern_day(2, holes=False)
    for coin in lock.COINS:
        full.lighter[coin].present[:] = True
        full.binance[coin].present[:] = True
    on = synth.build_coin_day(DAY, "BTC", full, True, start_log_mid=12.5)
    off = synth.build_coin_day(DAY, "BTC", full, False, start_log_mid=12.5)
    assert on.beta == synth.beta_bps() and off.beta == 0.0
    # the same random numbers in both tapes
    assert np.array_equal(on.z, off.z) and np.array_equal(on.c, off.c) and np.array_equal(on.q, off.q)
    x_on, x_off = log_mid(on.lighter, "BTC"), log_mid(off.lighter, "BTC")
    extra = np.diff(np.concatenate([[12.5], x_on])) - np.diff(np.concatenate([[12.5], x_off]))
    want = np.zeros(N)
    want[10 * np.arange(S) + synth.JUMP_TICK] = synth.beta_bps() * on.z
    assert np.allclose(extra, want, atol=1e-7)  # the planted jumps and nothing else differ between the tapes
    # the canary keeps its jump in the unplanted tape too
    eps = np.random.default_rng([synth.SEED, (DAY - lock.READ_FIRST_DATE).days, 0, 0]).normal(
        0.0, synth.SIGMA_TICK_BPS, N
    )
    rest = np.diff(np.concatenate([[12.5], x_off])) - eps
    traps = np.zeros(N)
    b = synth.beta_bps()
    traps[10 * np.arange(S) + synth.CANARY_TICK] += 1.5 * b * off.c
    traps[10 * np.arange(S) + synth.LOOK_TICK] += b * off.q
    traps[10 * np.arange(S) + synth.JUMP_TICK] += b * off.q
    traps[10 * np.arange(S) + synth.ANCHOR_TICK] += 0.5 * b * off.z
    assert np.allclose(rest, traps, atol=1e-7)  # the traps stay in the unplanted tape
    assert on.end_log_mid == pytest.approx(float(x_on[-1]), abs=1e-7)
    # both venues share the latent mid: the Binance mid differs only by its small noise
    assert np.abs(log_mid(on.binance, "BTC") - x_on).max() < 10 * synth.BINANCE_NOISE_BPS
    # true R2 at 10 seconds is 1% for the planted factor, 2.25% (hidden) for the canary, 1% for the look factor
    k = np.arange(S - 11)
    y10_on = x_on[10 * k + 106] - x_on[10 * k + 6]
    y10_off = x_off[10 * k + 106] - x_off[10 * k + 6]
    assert 0.008 < r2_of(on.z[k], y10_on) < 0.012 and 0.019 < r2_of(on.c[k], y10_on) < 0.026
    assert 0.008 < r2_of(on.q[k], y10_on) < 0.012
    assert r2_of(off.z[k], y10_off) < 0.0005
    # without the link, returns read after t still find the look factor: 100 ms one tick late, 500 ms 200 ms late,
    # 1 s 600 ms late, each well above the dry run's band DRY_R2_ABOVE
    kk = k[1:]
    for late, width, floor in ((1, 1, 0.007), (2, 5, 0.002), (6, 10, 0.0013)):
        ret = x_off[10 * kk + late] - x_off[10 * kk + late - width]
        assert r2_of(ret, y10_off[1:]) > floor, (late, width)
    # a target measured from t in place of the fill tick holds the anchor too: z explains about twice as much
    y10_anchored = x_on[10 * k + 100] - x_on[10 * k]
    assert r2_of(on.z[k], y10_anchored) > 0.017
    slope = float(np.cov(on.z[k], y10_on)[0, 1] / np.var(on.z[k]))
    assert slope == pytest.approx(synth.beta_bps(), rel=0.15)


def test_books_carry_the_planted_imbalance_and_the_canary(pattern, planted):
    lit, bnc = planted.lighter, planted.binance
    k = np.arange(S)
    for g, ticks, values in ((lit, 10 * k, planted.z), (lit, 10 * k + 1, planted.c), (bnc, 10 * k + 1, planted.c)):
        ok = g.present[ticks]
        imb = (g.bid_sz[ticks] - g.ask_sz[ticks]) / (g.bid_sz[ticks] + g.ask_sz[ticks])
        assert np.allclose(imb[ok], values[ok], atol=1e-12) and ok.sum() > 80_000
    pat = pattern.lighter["ETH"]
    assert np.array_equal(lit.present, pat.present) and np.array_equal(lit.claimed, pat.claimed)
    t = D0 + 100 * np.arange(N, dtype=np.int64)
    assert np.array_equal(lit.st[pat.claimed], (t + pat.dst)[pat.claimed])
    no_exch = pat.claimed & (pat.dexch == synth.NO_TIME)
    assert no_exch.sum() > 1_000 and (lit.exch[no_exch] == data.MISSING_TIME).all()
    assert np.isnan(lit.bid[~pat.present]).all() and not np.isnan(lit.bid[pat.present]).any()
    mid = (lit.bid + lit.ask) / 2.0
    spread = 10_000.0 * (lit.ask - lit.bid) / mid
    assert np.allclose(spread[pat.present], 2 * synth.LIGHTER_HALF_SPREAD_BPS, rtol=1e-9)
    worth = (lit.bid_sz + lit.ask_sz) * mid
    assert np.allclose(worth[pat.present], synth.BOOK_USD, rtol=1e-9)
    assert (np.minimum(lit.bid_sz, lit.ask_sz) * lit.bid)[pat.present].min() > lock.BET_USD  # the size rule never fires


def test_prints_and_the_canary_prints(pattern, planted):
    pp = pattern.prints["ETH"]
    n = len(pp.t_rel)
    pr = planted.prints
    assert np.array_equal(pr.t[:n], D0 + pp.t_rel) and np.array_equal(pr.recv[:n], D0 + pp.recv_rel)
    assert np.array_equal(pr.liq[:n], pp.liq) and np.array_equal(planted.print_tfee[:n], pp.has_tfee)
    assert np.array_equal(pr.fee_class[:n], pp.has_tfee.astype(np.int8)) and np.array_equal(pr.trade, ~pr.liq)
    assert (pr.usd > 0).all() and len(planted.print_px) == len(pr.t) == len(planted.print_tfee)
    # one canary print for every second from 1 on whose decision row is present
    rows = planted.lighter.present[10 * np.arange(S)]
    ks = np.flatnonzero(rows)
    ks = ks[ks >= 1]
    ct, crecv, cbuy, cusd = pr.t[n:], pr.recv[n:], pr.buy[n:], pr.usd[n:]
    assert len(ct) == len(ks) and np.array_equal(ct, D0 + 1_000 * ks - 50)
    assert np.array_equal(crecv, planted.lighter.st[10 * ks] + 1)  # one millisecond after the decision instant
    assert np.array_equal(cbuy, planted.c[ks] > 0) and np.allclose(cusd, 1.0 + 1_000.0 * np.abs(planted.c[ks]))
    assert not pr.liq[n:].any() and not planted.print_tfee[n:].any()


def test_a_correct_pipeline_sees_the_planted_feature_and_not_the_canary(pattern, planted):
    gap_mask = np.zeros(S, dtype=bool)
    inp = features.make_inputs(DAY, planted.lighter, planted.binance, planted.prints, gap_mask)
    out = features.compute_day(inp)
    u = out.usable.copy()
    assert u.sum() > 60_000
    assert np.allclose(out.x[u, NAMES.index("l_imb")], planted.z[u], atol=1e-9)
    col10 = features.HORIZONS_S.index(readings.PLANTED_HORIZON_S)
    both = u & np.isfinite(out.y[:, col10])
    y = out.y[both, col10]
    assert 0.006 < r2_of(planted.z[both], y) < 0.014  # the oracle's fit on the pipeline's own rows
    assert 0.018 < r2_of(planted.c[both], y) < 0.027  # the canary moves the target 2.25 times as much
    assert 0.006 < r2_of(planted.q[both], y) < 0.014  # the look factor as much as z
    for j, name in enumerate(NAMES):
        col = out.x[both, j]
        if np.ptp(col) == 0.0:
            continue
        for trap in (planted.c, planted.q):  # and no feature of second t shows a trap
            assert abs(np.corrcoef(trap[both], col)[0, 1]) < 0.02, name
    # a return read one tick after t sees the look factor's first jump
    lit = planted.lighter
    mid = np.log((lit.bid + lit.ask) / 2.0) * 10_000.0
    ks = np.flatnonzero(both & lit.present[10 * np.arange(S)] & lit.present[10 * np.arange(S) + 1])
    peek = mid[10 * ks + 1] - mid[10 * ks]
    assert np.corrcoef(planted.q[ks], peek)[0, 1] > 0.8
    # one second later it is in the data: the canary's print has arrived
    nxt = np.flatnonzero(both[:-1] & u[1:])
    flow = out.x[nxt + 1, NAMES.index("l_flow_5000")]
    assert np.corrcoef(planted.c[nxt], flow)[0, 1] > 0.2


def test_files_read_back_as_the_arrays(tmp_path):
    short = pattern_day(3, claimed_until=18_000, n_prints=3_000)  # rows in the first thirty minutes only
    coins = {c: synth.build_coin_day(DAY, c, short, True) for c in lock.COINS}
    tape = tmp_path / "tape"
    expect = synth.write_day(tape, DAY, coins)
    names = sorted(p.name for p in (tape / DAY.isoformat()).iterdir())
    assert names == ["binance-100ms-00.jsonl.gz", "lighter-100ms-00.jsonl.gz", "lighter-trades-00.jsonl.gz"]
    assert set(expect) == {f"{DAY.isoformat()}/{n}" for n in names}
    assert all(expect[f.rel] == data.sha256_file(f.path) for s in lock.STREAMS for f in data.stream_files(tape, DAY, s))
    log = data.ReadLog()
    for stream, attr in (("lighter-100ms", "lighter"), ("binance-100ms", "binance")):
        rows = data.read_quote_day(tape, DAY, stream, log, expect)
        for coin in lock.COINS:
            got, want = grid.build_grid(rows[coin], DAY), getattr(coins[coin], attr)
            assert got.duplicates == 0
            for field in ("claimed", "present", "st", "exch", "recv"):
                assert np.array_equal(getattr(got, field), getattr(want, field)), (stream, coin, field)
            for field in ("bid", "ask", "bid_sz", "ask_sz", "rt100"):
                assert np.array_equal(getattr(got, field), getattr(want, field), equal_nan=True), (stream, coin, field)
    prints = data.read_print_day(tape, DAY, log, expect)
    for coin in lock.COINS:
        want = coins[coin].prints
        keep = want.t >= D0
        order = np.argsort(want.t[keep], kind="stable")
        got = prints[coin]
        assert np.array_equal(got.t, want.t[keep][order]) and np.array_equal(got.recv, want.recv[keep][order])
        assert np.array_equal(got.usd, want.usd[keep][order]) and np.array_equal(got.buy, want.buy[keep][order])
        assert np.array_equal(got.liq, want.liq[keep][order]) and np.array_equal(
            got.fee_class, want.fee_class[keep][order]
        )
    assert log.counts["prints_ignored"] == 0 and log.counts["quote_rows_without_tick"] == 0 and log.truncated == []
    with pytest.raises(ValueError):
        synth.write_day(tape, DAY, coins)  # the day folder exists


def test_gaps_and_oracle_files(tmp_path, pattern, planted):
    moved = synth.shift_gaps(pattern.gaps, DAY)
    assert moved == [
        {
            "t": D0 + 3_601_000,
            "venue": "lighter",
            "coin": None,
            "reason": "disconnect",
            "from": D0 + 3_600_000,
            "to": D0 + 3_601_000,
        }
    ]
    assert pattern.gaps[0]["from"] == 3_600_000  # the pattern is not changed
    path = tmp_path / "gaps.jsonl"
    synth.write_gaps(path, moved)
    assert [json.loads(line) for line in path.read_text().splitlines()] == moved
    assert data.read_gap_lines(path, data.ReadLog()) == moved
    with pytest.raises(ValueError):
        synth.write_gaps(path, moved)
    opath = tmp_path / "oracle.npz"
    synth.write_oracle(opath, {"ETH": planted})
    with np.load(opath) as f:
        assert np.array_equal(f["ETH_z"], planted.z) and np.array_equal(f["ETH_c"], planted.c)
        assert np.array_equal(f["ETH_q"], planted.q)
        assert float(f["ETH_beta"]) == planted.beta
    with pytest.raises(ValueError):
        synth.write_oracle(opath, {"ETH": planted})


def test_imports_stay_inside_the_package():
    text = Path(synth.__file__).read_text(encoding="utf-8")
    tree = ast.parse(text)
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
    assert seen <= {
        "__future__",
        "collections.abc",
        "dataclasses",
        "datetime",
        "gzip",
        "json",
        "math",
        "pathlib",
        "typing",
        "numpy",
    }, seen
    assert (
        "read_quote_day" not in text and "read_pattern" not in text and "read_print_day" not in text
    )  # it reads no tape
