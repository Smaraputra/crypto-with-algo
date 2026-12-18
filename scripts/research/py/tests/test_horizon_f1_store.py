"""horizon-f1 ingest and feature store: a small synthetic tape read through the store against a direct computation.

The synthetic tape has rows only in the last and the first twelve minutes of each day, so the files stay small while
the carry over midnight (the previous day's last rows and prints) is exercised in full.
"""

from __future__ import annotations

import ast
import datetime as dt
import gzip
import json
from pathlib import Path

import numpy as np
import pytest

from horizon.f1 import data, features, gate, grid, lock, store

D0 = lock.READ_FIRST_DATE
D1 = D0 + dt.timedelta(days=1)
D2 = D0 + dt.timedelta(days=2)
N = grid.N_TICKS
WINDOW = 7_200  # ticks: twelve minutes
BASE = {"BTC": 60_000.0, "ETH": 1_800.0, "SOL": 75.0}


def _quote_lines(rng, day_start: int, ticks: np.ndarray, coin: str, shift: float) -> list[str]:
    n = len(ticks)
    mid = BASE[coin] * (1.0 + shift) * np.exp(np.cumsum(rng.normal(0.0, 2e-5, n)))
    half = BASE[coin] * rng.integers(1, 4, n) * 1e-5
    present = rng.random(n) > 0.03
    out = []
    for i in range(n):
        t = day_start + 100 * int(ticks[i])
        st = t + int(rng.integers(0, 40))
        row = {"t": t, "st": st, "coin": coin, "exch": st - 150, "recv": st - 20}
        if present[i]:
            row.update(
                ok=True,
                bid=round(float(mid[i] - half[i]), 4),
                ask=round(float(mid[i] + half[i]), 4),
                bidSz=round(float(rng.uniform(0.05, 4.0)), 4),
                askSz=round(float(rng.uniform(0.05, 4.0)), 4),
                rt100=round(float(rng.uniform(0.5, 3.0)), 3),
            )
        else:
            row.update(ok=False, bid=None, ask=None, bidSz=None, askSz=None, rt100=None, reason="late")
        out.append(json.dumps(row))
    return out


def _print_lines(rng, day_start: int, lo_tick: int, hi_tick: int, coin: str, n: int) -> list[str]:
    out = []
    for t in np.sort(rng.integers(day_start + 100 * lo_tick, day_start + 100 * hi_tick, n)):
        late = rng.random() < 0.1
        row = {
            "t": int(t),
            "recv": int(t) + int(rng.integers(600, 2_500) if late else rng.integers(20, 300)),
            "coin": coin,
            "px": BASE[coin],
            "sz": 1.0,
            "usd": round(float(rng.uniform(5.0, 4_000.0)), 2),
            "buy": bool(rng.random() < 0.5),
            "type": "liquidation" if rng.random() < 0.05 else "trade",
        }
        out.append(json.dumps(row))
    return out


def _write(tape: Path, day: dt.date, name: str, lines: list[str]) -> None:
    path = tape / day.isoformat() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt") as fh:
        fh.write("".join(line + "\n" for line in lines))


def build_tape(tape: Path, days: list[dt.date], seed: int = 3) -> dict[str, str]:
    """Rows in the first and the last twelve minutes of each day. Returns the expect map (rel name -> sha256)."""
    rng = np.random.default_rng(seed)
    for day in days:
        d0 = data.day_start_ms(day)
        for hour, ticks in ((0, np.arange(0, WINDOW)), (23, np.arange(N - WINDOW, N))):
            for stream, shift in (("lighter-100ms", 0.0), ("binance-100ms", 3e-4)):
                lines: list[str] = []
                for coin in lock.COINS:
                    lines += _quote_lines(rng, d0, ticks, coin, shift)
                order = rng.permutation(len(lines)) if hour == 23 else np.arange(len(lines))
                _write(tape, day, f"{stream}-{hour:02d}.jsonl.gz", [lines[i] for i in order])
            prints: list[str] = []
            for coin in lock.COINS:
                prints += _print_lines(rng, d0, int(ticks[0]), int(ticks[-1]) + 1, coin, 900)
            _write(tape, day, f"lighter-trades-{hour:02d}.jsonl.gz", prints)
    expect = {}
    for day in days:
        for stream in lock.STREAMS:
            for f in data.stream_files(tape, day, stream):
                expect[f.rel] = data.sha256_file(f.path)
    return expect


GAPS = [
    {
        "venue": "lighter",
        "coin": None,
        "reason": "disconnect",
        "from": data.day_start_ms(D1) + 400_000,
        "to": data.day_start_ms(D1) + 401_000,
    },
    {
        "venue": "tape",
        "coin": "ETH",
        "reason": "sampler-skip",
        "from": data.day_start_ms(D0) + 500_000,
        "to": data.day_start_ms(D0) + 500_500,
    },
    {
        "venue": "binance",
        "coin": None,
        "reason": "disconnect",
        "from": data.day_start_ms(D1),
        "to": data.day_start_ms(D1) + 60_000,
    },
]


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("f1store")
    tape, work = root / "tape", root / "work"
    expect = build_tape(tape, [D0, D1, D2])
    log = data.ReadLog()
    seen = []
    store.ingest(
        tape,
        expect,
        GAPS,
        work,
        log,
        on_day=lambda g, f: seen.append((g.day, len(g.lighter["BTC"]), set(f))),
        days=[D0, D1],
    )
    return {"tape": tape, "work": work, "expect": expect, "log": log, "seen": seen}


def direct(tape: Path, expect, day: dt.date, prev: dt.date | None):
    """The features of a day straight from the readers, with the previous day's FULL grids and prints."""
    log = data.ReadLog()

    def day_parts(d):
        lit = data.read_quote_day(tape, d, "lighter-100ms", log, expect)
        bnc = data.read_quote_day(tape, d, "binance-100ms", log, expect)
        prn = data.read_print_day(tape, d, log, expect)
        return lit, bnc, prn

    lit, bnc, prn = day_parts(day)
    before = day_parts(prev) if prev is not None else None
    out = {}
    for coin in lock.COINS:
        mask = data.gap_seconds(data.gap_spans(GAPS, coin), day)
        args = [day, grid.build_grid(lit[coin], day), grid.build_grid(bnc[coin], day), prn[coin], mask]
        if before is not None:
            args += [grid.build_grid(before[0][coin], prev), grid.build_grid(before[1][coin], prev), before[2][coin]]
        out[coin] = features.compute_day(features.make_inputs(*args))
    return out


def test_ingest_equals_a_direct_computation(world):
    for day, prev in ((D0, None), (D1, D0)):
        want = direct(world["tape"], world["expect"], day, prev)
        for coin in lock.COINS:
            block = store.load_block(world["work"], day, coin)
            w = want[coin]
            assert isinstance(block, gate.CoinDay)
            assert np.array_equal(block.x, w.x, equal_nan=True) and np.array_equal(block.y, w.y, equal_nan=True)
            assert np.array_equal(block.usable, w.usable) and np.array_equal(block.lighter_ok, w.lighter_ok)
            assert np.array_equal(block.binance_ok, w.binance_ok)
            st, spread, usable = store.load_decisions(world["work"], day, coin)
            assert np.array_equal(st, w.st) and np.array_equal(spread, w.spread, equal_nan=True)
            assert np.array_equal(usable, w.usable) and st.dtype == np.int64
            assert np.array_equal(store.load_reason(world["work"], day, coin), w.reason)
            again = store.make_provider(world["work"])(day, coin)
            assert np.array_equal(again.x, block.x, equal_nan=True)


def test_the_carry_over_midnight_is_used(world):
    first = store.load_block(world["work"], D0, "BTC")
    second = store.load_block(world["work"], D1, "BTC")
    assert not first.usable[:300].any() and first.usable[300:700].any()  # the first day of the span has no past
    assert second.usable[:60].any()  # the next day starts with the previous day's last rows and prints
    assert second.usable[:700].sum() > first.usable[:700].sum()
    # the gap line of D1 (seconds 400 to 401, looked back 30 s) makes its seconds unusable for every coin
    for coin in lock.COINS:
        assert not store.load_block(world["work"], D1, coin).usable[400:432].any()
    eth = store.load_block(world["work"], D0, "ETH")
    assert not eth.usable[500:531].any() and store.load_block(world["work"], D0, "BTC").usable[500:531].any()


def test_on_day_and_the_log(world):
    assert world["seen"] == [(D0, N, set(lock.COINS)), (D1, N, set(lock.COINS))]
    files = world["log"].files
    assert len(files) == 12 and all(name.startswith((D0.isoformat(), D1.isoformat())) for name in files)
    assert files[f"{D0.isoformat()}/lighter-100ms-00.jsonl.gz"] == 3 * WINDOW
    assert world["log"].counts["duplicate_ticks"] == 0 and world["log"].truncated == []


def test_a_block_is_written_once(world):
    with pytest.raises(ValueError):
        store.ingest(world["tape"], world["expect"], GAPS, world["work"], data.ReadLog(), days=[D0])
    assert store.block_path(world["work"], D0, "BTC") == world["work"] / "features" / f"{D0.isoformat()}_BTC.npz"
    assert sorted(p.name for p in (world["work"] / "features").iterdir()) == sorted(
        f"{d.isoformat()}_{c}.npz" for d in (D0, D1) for c in lock.COINS
    )


def test_ingest_days_must_start_the_span_and_follow_one_another(world, tmp_path):
    for bad in ([D1], [D0, D2], [D1, D0]):
        with pytest.raises(ValueError):
            store.ingest(world["tape"], world["expect"], GAPS, tmp_path / "w", data.ReadLog(), days=bad)
    assert not (tmp_path / "w").exists() or not any((tmp_path / "w").rglob("*.npz"))


def test_day_features_guards(world):
    log = data.ReadLog()
    g0 = store.read_day(world["tape"], D0, world["expect"], log)
    g1 = store.read_day(world["tape"], D1, world["expect"], log)
    c0 = store.carry_of(g0)
    assert c0.day == D0 and len(c0.lighter["SOL"]) == features.PRE_TICKS == len(c0.binance["SOL"])
    assert c0.lighter["SOL"].start_ms == data.day_start_ms(D1) - 100 * features.PRE_TICKS
    end = data.day_start_ms(D1)
    assert (c0.prints["BTC"].t >= end - store.CARRY_PRINT_MS).all() and len(c0.prints["BTC"].t) > 0
    assert len(c0.prints["BTC"].t) == int((g0.prints["BTC"].t >= end - 30_000).sum())
    assert len(c0.prints["BTC"].usd) == len(c0.prints["BTC"].t) == len(c0.prints["BTC"].fee_class)
    with pytest.raises(ValueError):
        store.day_features(g1, None, GAPS, log)  # only the first day of the span has no carry
    with pytest.raises(ValueError):
        store.day_features(g0, c0, GAPS, log)  # the first day takes none
    with pytest.raises(ValueError):
        store.day_features(g1, store.carry_of(g1), GAPS, log)  # the carry of the wrong day
    assert store.CARRY_PRINT_MS == max(*lock.FLOW_WINDOWS_MS, lock.LIQ_WINDOW_MS)


def test_expect_is_enforced_and_duplicates_are_counted(world, tmp_path):
    bad = dict(world["expect"])
    key = f"{D0.isoformat()}/binance-100ms-23.jsonl.gz"
    bad[key] = "0" * 64
    with pytest.raises(data.GuardError):
        store.read_day(world["tape"], D0, bad, data.ReadLog())
    tape = tmp_path / "tape"
    d0 = data.day_start_ms(D0)
    row = {
        "t": d0,
        "st": d0 + 3,
        "coin": "BTC",
        "exch": d0 - 100,
        "recv": d0 - 5,
        "ok": True,
        "bid": 1.0,
        "ask": 1.1,
        "bidSz": 1.0,
        "askSz": 1.0,
        "rt100": 1.0,
    }
    _write(
        tape, D0, "lighter-100ms-00.jsonl.gz", [json.dumps(row), json.dumps(row), json.dumps({**row, "coin": "ETH"})]
    )
    expect = {f.rel: data.sha256_file(f.path) for f in data.stream_files(tape, D0, "lighter-100ms")}
    log = data.ReadLog()
    grids = store.read_day(tape, D0, expect, log)
    assert log.counts["duplicate_ticks"] == 1 and grids.lighter["BTC"].present.sum() == 1
    assert not grids.binance["BTC"].claimed.any() and len(grids.prints["SOL"].t) == 0  # streams without files are empty


def test_trade_grids_reads_each_lighter_day_once(world):
    log = data.ReadLog()
    got = list(store.trade_grids(world["tape"], world["expect"], log, days=[D0, D1]))
    assert [d for d, _ in got] == [D0, D1]
    for _, grids in got:
        assert set(grids) == set(lock.COINS) and all(len(g) == 2 * N for g in grids.values())
    a, b = got[0][1]["ETH"], got[1][1]["ETH"]
    assert a.start_ms == data.day_start_ms(D0) and b.start_ms == data.day_start_ms(D1)
    assert np.array_equal(a.present[N:], b.present[:N]) and np.array_equal(a.bid[N:], b.bid[:N], equal_nan=True)
    assert a.present[N : N + WINDOW].sum() > 6_000 and b.present[N : N + WINDOW].sum() > 6_000  # D2's first rows
    # only the Lighter stream, each file once (a second read would double its line count), D2 included
    assert set(log.files) == {f"{d.isoformat()}/lighter-100ms-{h}.jsonl.gz" for d in (D0, D1, D2) for h in ("00", "23")}
    assert all(n == 3 * WINDOW for n in log.files.values())
    last = list(store.trade_grids(world["tape"], world["expect"], data.ReadLog(), days=[lock.HARD_LAST_DATE]))
    assert len(last) == 1 and len(last[0][1]["BTC"]) == N and not last[0][1]["BTC"].claimed.any()
    # the day before HARD_LAST_DATE still gets the last day's rows joined; only the last day stands alone
    before_last = lock.HARD_LAST_DATE - dt.timedelta(days=1)
    tail_days = list(
        store.trade_grids(world["tape"], world["expect"], data.ReadLog(), days=[before_last, lock.HARD_LAST_DATE])
    )
    assert [d for d, _ in tail_days] == [before_last, lock.HARD_LAST_DATE]
    assert [len(g["SOL"]) for _, g in tail_days] == [2 * N, N]
    for bad in (
        [D0, D2],
        [D0 - dt.timedelta(days=1)],
        [lock.HARD_LAST_DATE, lock.HARD_LAST_DATE + dt.timedelta(days=1)],
    ):
        with pytest.raises(ValueError):
            list(store.trade_grids(world["tape"], world["expect"], data.ReadLog(), days=bad))


def test_imports_stay_inside_the_package():
    tree = ast.parse(Path(store.__file__).read_text(encoding="utf-8"))
    seen = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            seen.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            if node.module == "horizon.f1":
                assert {alias.name for alias in node.names} <= {"data", "features", "gate", "grid", "lock"}
            else:
                seen.add(node.module)
    assert seen <= {"__future__", "collections.abc", "dataclasses", "datetime", "os", "pathlib", "typing", "numpy"}, (
        seen
    )
    text = Path(store.__file__).read_text(encoding="utf-8")
    assert "read_pattern" not in text and "gzip" not in text  # the span readers only, and no file opened here
