"""Tests for horizon.f1.data (rule 1)."""

from __future__ import annotations

import ast
import dataclasses
import datetime as dt
import gzip
import inspect
import json
import math
from pathlib import Path

import numpy as np
import pytest

from horizon import f1_stream_measure as m
from horizon.f1 import data, lock

D0 = lock.READ_FIRST_DATE
PRE = lock.READ_FIRST_DATE - dt.timedelta(days=3)


def write_gz(path: Path, rows: list[object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt") as fh:
        fh.write("".join(json.dumps(r) + "\n" if not isinstance(r, str) else r + "\n" for r in rows))


def quote(t: int, coin: str = "BTC", **kw: object) -> dict:
    base: dict = {
        "t": t,
        "st": t + 3,
        "coin": coin,
        "exch": t - 120,
        "recv": t - 5,
        "ok": True,
        "bid": 100.0,
        "ask": 100.5,
        "bidSz": 2.0,
        "askSz": 3.0,
        "rt100": 1.5,
    }
    base.update(kw)
    return base


def expect_of(tape: Path, day: dt.date, stream: str) -> dict[str, str]:
    return {f.rel: data.sha256_file(f.path) for f in data.stream_files(tape, day, stream)}


def test_stream_files_order_and_filter(tmp_path: Path) -> None:
    day_folder = tmp_path / D0.isoformat()
    day_folder.mkdir(parents=True, exist_ok=True)
    names = [
        "lighter-100ms-01.jsonl.gz",
        "lighter-100ms-00.part10.jsonl.gz",
        "lighter-100ms-00.part2.jsonl.gz",
        "lighter-100ms-00.jsonl.gz",
        "lighter-100ms-00.jsonl.gz.123.tmp",
        "lighter-100ms-00.jsonl.gz.crashed-5",
        "lighter-100ms-02.jsonl.gz.failed-7",
        "lighter-100ms-24.jsonl.gz",
        "binance-100ms-00.jsonl.gz",
        "lighter-1s-00.jsonl.gz",
        "lighter-100ms-burst-00.jsonl.gz",
    ]
    for n in names:
        (day_folder / n).touch()

    files = data.stream_files(tmp_path, D0, "lighter-100ms")
    assert [(f.hour, f.part, f.name) for f in files] == [
        (0, 1, "lighter-100ms-00.jsonl.gz"),
        (0, 2, "lighter-100ms-00.part2.jsonl.gz"),
        (0, 10, "lighter-100ms-00.part10.jsonl.gz"),
        (1, 1, "lighter-100ms-01.jsonl.gz"),
    ]
    assert files[0].rel == f"{D0.isoformat()}/lighter-100ms-00.jsonl.gz"
    assert data.stream_files(tmp_path, D0 - dt.timedelta(days=100), "lighter-100ms") == []

    with pytest.raises(data.GuardError):
        data.stream_files(tmp_path, D0, "unknown-stream")

    like_names = data.stream_like_names(tmp_path, D0)
    for expected in [
        "lighter-100ms-00.jsonl.gz.123.tmp",
        "lighter-100ms-00.jsonl.gz.crashed-5",
        "lighter-100ms-02.jsonl.gz.failed-7",
        "lighter-100ms-24.jsonl.gz",
        "binance-100ms-00.jsonl.gz",
    ]:
        assert expected in like_names
    assert "lighter-1s-00.jsonl.gz" not in like_names


def test_is_present_cases() -> None:
    assert data.is_present(quote(1000))
    failing_cases = [
        {"ok": False},
        {"ok": 1},
        {"bid": 0.0},
        {"bid": -1.0},
        {"ask": None},
        {"bidSz": float("nan")},
        {"askSz": float("inf")},
        {"bid": True},
        {"bid": "100"},
        {"bid": 100.5},
        {"bid": 101.0},
        {"st": None},
        {"recv": None},
        {"recv": 1000.0},
        {"st": 1003.0},
        {"recv": 1000 + 3 - 2001},
    ]
    for kw in failing_cases:
        assert not data.is_present(quote(1000, **kw))

    assert data.is_present(quote(1000, recv=1000 + 3 - 2000))
    assert data.is_present(quote(1000, recv=1000 + 50))
    assert data.is_present(quote(1000, exch=None))
    assert data.is_present(quote(1000, rt100=None))


def test_is_present_agrees_with_the_measurement() -> None:
    rng = np.random.default_rng(20261121)
    values = [None, True, False, 0, -1.0, 1.0, 100.0, 100.5, 101.0, float("nan"), "x", 5_000, 1000.0]
    fields = ["ok", "bid", "ask", "bidSz", "askSz"]
    true_count = 0
    false_count = 0
    for _ in range(3000):
        r = quote(1000)
        k = int(rng.integers(1, 4))
        chosen_fields = rng.choice(fields, size=k, replace=False)
        for f in chosen_fields:
            idx = int(rng.integers(0, len(values)))
            r[f] = values[idx]
        d_val = data.is_present(r)
        m_val = m.is_present(r)
        assert d_val == m_val
        if d_val:
            true_count += 1
        else:
            false_count += 1
    assert true_count >= 100
    assert false_count >= 100


def test_iter_lines_blank_non_object_and_broken(tmp_path: Path) -> None:
    day0 = data.day_start_ms(D0)
    p1 = tmp_path / "f1.jsonl.gz"
    write_gz(p1, [quote(day0), "", "[1, 2]", quote(day0 + 100), "{broken", quote(day0 + 200)])
    sf1 = data.StreamFile(D0, "lighter-100ms", 0, 1, "lighter-100ms-00.jsonl.gz", p1)
    log = data.ReadLog()
    yielded = list(data.iter_lines(sf1, log))
    assert yielded == [quote(day0), quote(day0 + 100)]
    assert log.files[sf1.rel] == 3
    assert log.counts["non_object_lines"] == 1
    assert log.truncated == [sf1.rel]

    p2 = tmp_path / "f2.jsonl.gz"
    write_gz(p2, [quote(day0), quote(day0 + 100)])
    sf2 = data.StreamFile(D0, "lighter-100ms", 0, 2, "lighter-100ms-00.part2.jsonl.gz", p2)
    list(data.iter_lines(sf2, log))
    assert sf2.rel not in log.truncated

    p3 = tmp_path / "f3.jsonl.gz"
    write_gz(p3, [quote(day0 + i * 100) for i in range(2000)])
    raw = p3.read_bytes()
    p3.write_bytes(raw[: int(len(raw) * 0.6)])
    sf3 = data.StreamFile(D0, "lighter-100ms", 1, 1, "lighter-100ms-01.jsonl.gz", p3)
    yielded3 = list(data.iter_lines(sf3, log))
    assert len(yielded3) < 2000
    assert sf3.rel in log.truncated


def test_read_quote_day_rows_and_counters(tmp_path: Path) -> None:
    day0 = data.day_start_ms(D0)
    file_path = tmp_path / D0.isoformat() / "lighter-100ms-00.jsonl.gz"
    rows = [
        quote(day0),
        quote(day0, bid=99.0),
        quote(day0 + 100, coin="ETH", ok=False, bid=None, ask=None, bidSz=None, askSz=None, rt100=None),
        quote(day0 + 150),
        quote(day0 + 200, st=None),
        quote(day0 + 300, coin="DOGE"),
        quote(day0 - 100),
        quote(day0 + lock.DAY_MS),
        quote(day0 + 400, exch=None, recv=day0 + 400 - 5, rt100=True),
        quote(day0 + 500, coin="SOL", rt100=float("nan")),
    ]
    write_gz(file_path, rows)
    expect = expect_of(tmp_path, D0, "lighter-100ms")
    log = data.ReadLog()
    res = data.read_quote_day(tmp_path, D0, "lighter-100ms", log, expect)

    btc = res["BTC"]
    assert btc.t.tolist() == [day0, day0, day0 + 400]
    assert btc.present.tolist() == [True, True, True]
    assert btc.bid.tolist() == [100.0, 99.0, 100.0]
    assert btc.exch[2] == data.MISSING_TIME
    assert btc.rt100[0] == 1.5
    assert btc.rt100[1] == 1.5
    assert math.isnan(btc.rt100[2])

    eth = res["ETH"]
    assert len(eth.t) == 1
    assert not bool(eth.present[0])
    assert math.isnan(eth.bid[0])
    assert math.isnan(eth.ask[0])
    assert math.isnan(eth.bid_sz[0])
    assert math.isnan(eth.ask_sz[0])
    assert math.isnan(eth.rt100[0])
    assert eth.st[0] == day0 + 103

    sol = res["SOL"]
    assert len(sol.t) == 1
    assert math.isnan(sol.rt100[0])
    assert bool(sol.present[0]) is True

    assert log.counts["quote_rows_without_tick"] == 2
    assert log.counts["quote_rows_outside_day"] == 2

    for c in lock.COINS:
        assert res[c].t.dtype == np.int64
        assert res[c].st.dtype == np.int64
        assert res[c].exch.dtype == np.int64
        assert res[c].recv.dtype == np.int64
        assert res[c].present.dtype == bool
        assert res[c].bid.dtype == np.float64
        assert res[c].ask.dtype == np.float64
        assert res[c].bid_sz.dtype == np.float64
        assert res[c].ask_sz.dtype == np.float64
        assert res[c].rt100.dtype == np.float64

    empty_day = lock.HARD_LAST_DATE
    empty_res = data.read_quote_day(tmp_path, empty_day, "lighter-100ms", data.ReadLog(), {})
    for c in lock.COINS:
        assert len(empty_res[c].t) == 0
        assert empty_res[c].t.dtype == np.int64
        assert empty_res[c].present.dtype == bool
        assert empty_res[c].bid.dtype == np.float64


def test_read_quote_day_reads_parts_in_order(tmp_path: Path) -> None:
    day0 = data.day_start_ms(D0)
    day_folder = tmp_path / D0.isoformat()
    write_gz(day_folder / "lighter-100ms-00.part2.jsonl.gz", [quote(day0 + 100)])
    write_gz(day_folder / "lighter-100ms-00.jsonl.gz", [quote(day0 + 200)])
    write_gz(day_folder / "lighter-100ms-01.jsonl.gz", [quote(day0 + 3_600_000)])

    expect = expect_of(tmp_path, D0, "lighter-100ms")
    log = data.ReadLog()
    res = data.read_quote_day(tmp_path, D0, "lighter-100ms", log, expect)
    assert res["BTC"].t.tolist() == [day0 + 200, day0 + 100, day0 + 3_600_000]


def test_span_guard_has_no_override(tmp_path: Path) -> None:
    nonexistent = tmp_path / "nonexistent_tape"
    log = data.ReadLog()

    with pytest.raises(data.GuardError):
        data.read_quote_day(nonexistent, lock.READ_FIRST_DATE - dt.timedelta(days=1), "lighter-100ms", log, {})
    with pytest.raises(data.GuardError):
        data.read_quote_day(nonexistent, lock.HARD_LAST_DATE + dt.timedelta(days=1), "lighter-100ms", log, {})
    with pytest.raises(data.GuardError):
        data.read_quote_day(nonexistent, D0, "lighter-trades", log, {})

    with pytest.raises(data.GuardError):
        data.read_print_day(nonexistent, lock.READ_FIRST_DATE - dt.timedelta(days=1), log, {})
    with pytest.raises(data.GuardError):
        data.read_print_day(nonexistent, lock.HARD_LAST_DATE + dt.timedelta(days=1), log, {})

    assert list(inspect.signature(data.read_quote_day).parameters.keys()) == [
        "tape",
        "day",
        "stream",
        "log",
        "expect",
    ]
    assert list(inspect.signature(data.read_print_day).parameters.keys()) == [
        "tape",
        "day",
        "log",
        "expect",
    ]


def test_expect_is_checked_before_parsing(tmp_path: Path) -> None:
    day0 = data.day_start_ms(D0)
    file_path = tmp_path / D0.isoformat() / "lighter-100ms-00.jsonl.gz"
    write_gz(file_path, [quote(day0)])
    sf = data.stream_files(tmp_path, D0, "lighter-100ms")[0]

    log1 = data.ReadLog()
    with pytest.raises(data.GuardError):
        data.read_quote_day(tmp_path, D0, "lighter-100ms", log1, {})
    assert log1.files == {}

    log2 = data.ReadLog()
    with pytest.raises(data.GuardError):
        data.read_quote_day(tmp_path, D0, "lighter-100ms", log2, {sf.rel: "0" * 64})
    assert log2.files == {}

    log3 = data.ReadLog()
    expect = {sf.rel: data.sha256_file(sf.path)}
    res = data.read_quote_day(tmp_path, D0, "lighter-100ms", log3, expect)
    assert len(res["BTC"].t) == 1
    assert log3.files[sf.rel] == 1


def test_pattern_reader_is_pre_span_only_and_returns_no_price(tmp_path: Path) -> None:
    pre_ms = data.day_start_ms(PRE)
    file_path = tmp_path / PRE.isoformat() / "lighter-100ms-00.jsonl.gz"
    write_gz(file_path, [quote(pre_ms)])

    log = data.ReadLog()
    res = data.read_pattern_day(tmp_path, PRE, "lighter-100ms", log)
    assert [f.name for f in dataclasses.fields(data.PatternRows)] == [
        "t",
        "st",
        "exch",
        "recv",
        "present",
    ]
    btc = res["BTC"]
    assert btc.t.tolist() == [pre_ms]
    assert btc.st.tolist() == [pre_ms + 3]
    assert btc.exch.tolist() == [pre_ms - 120]
    assert btc.recv.tolist() == [pre_ms - 5]
    assert btc.present.tolist() == [True]

    with pytest.raises(data.GuardError):
        data.read_pattern_day(tmp_path, lock.READ_FIRST_DATE, "lighter-100ms", log)
    with pytest.raises(data.GuardError):
        data.read_pattern_day(tmp_path, lock.HARD_LAST_DATE, "lighter-100ms", log)

    trade_path = tmp_path / PRE.isoformat() / "lighter-trades-00.jsonl.gz"
    write_gz(
        trade_path,
        [
            {
                "t": pre_ms + 5,
                "recv": pre_ms + 10,
                "coin": "BTC",
                "px": 100.0,
                "sz": 1.0,
                "usd": 100.0,
                "buy": True,
                "type": "trade",
            }
        ],
    )
    p_res = data.read_pattern_prints(tmp_path, PRE, log)
    assert np.isnan(p_res["BTC"].usd).all()
    assert len(p_res["BTC"].usd) == 1

    with pytest.raises(data.GuardError):
        data.read_pattern_prints(tmp_path, lock.READ_FIRST_DATE, log)


def test_read_print_day(tmp_path: Path) -> None:
    day0 = data.day_start_ms(D0)
    file_path = tmp_path / D0.isoformat() / "lighter-trades-00.jsonl.gz"
    rows = [
        {
            "t": day0 + 5,
            "recv": day0 + 130,
            "coin": "BTC",
            "px": 100.0,
            "sz": 1.0,
            "usd": 100.0,
            "buy": True,
            "type": "trade",
        },
        {
            "t": day0 + 5,
            "recv": day0 + 130,
            "coin": "BTC",
            "px": 100.0,
            "sz": 1.0,
            "usd": 100.0,
            "buy": True,
            "type": "trade",
        },
        {
            "t": day0 + 10,
            "recv": day0 + 140,
            "coin": "BTC",
            "px": 100.0,
            "sz": 2.5,
            "usd": 250.0,
            "buy": False,
            "type": "liquidation",
            "tfee": 0,
        },
        {
            "t": day0 + 15,
            "recv": day0 + 150,
            "coin": "BTC",
            "px": 100.0,
            "sz": 1.0,
            "usd": 100.0,
            "buy": True,
            "type": "trade",
            "tfee": 0.02,
        },
        {
            "t": day0 + 20,
            "recv": day0 + 160,
            "coin": "BTC",
            "px": 100.0,
            "sz": 1.0,
            "usd": 100.0,
            "buy": True,
            "type": "trade",
            "tfee": None,
        },
        {
            "t": day0 + 25,
            "recv": day0 + 170,
            "coin": "BTC",
            "px": 100.0,
            "sz": 1.0,
            "usd": 100.0,
            "buy": True,
            "type": "trade",
            "tfee": -1,
        },
        {"t": day0 + 30, "recv": day0 + 180, "coin": "BTC", "usd": 0, "buy": True, "type": "trade"},
        {"t": day0 + 35, "recv": day0 + 190, "coin": "BTC", "usd": None, "buy": True, "type": "trade"},
        {"t": day0 + 40, "recv": day0 + 200, "coin": "BTC", "usd": 100.0, "buy": 1, "type": "trade"},
        {"t": day0 + 45, "recv": None, "coin": "BTC", "usd": 100.0, "buy": True, "type": "trade"},
        {"t": 5.5, "recv": day0 + 210, "coin": "BTC", "usd": 100.0, "buy": True, "type": "trade"},
        {"t": day0 + 50, "recv": day0 + 220, "coin": "DOGE", "usd": 100.0, "buy": True, "type": "trade"},
        {"t": day0 - 1, "recv": day0 + 230, "coin": "BTC", "usd": 100.0, "buy": True, "type": "trade"},
    ]
    write_gz(file_path, rows)
    expect = expect_of(tmp_path, D0, data.TRADE_STREAM)
    log = data.ReadLog()
    res = data.read_print_day(tmp_path, D0, log, expect)

    btc = res["BTC"]
    assert len(btc.t) == 6
    assert btc.usd.tolist() == [100.0, 100.0, 250.0, 100.0, 100.0, 100.0]
    assert btc.buy.tolist() == [True, True, False, True, True, True]
    assert btc.liq.tolist() == [False, False, True, False, False, False]
    assert btc.trade.tolist() == [True, True, False, True, True, True]
    assert btc.fee_class.tolist() == [0, 0, 1, 2, 0, 0]
    assert log.counts["prints_ignored"] == 5
    assert log.counts["prints_outside_day"] == 1

    for c in ("ETH", "SOL"):
        assert len(res[c].t) == 0
        assert res[c].fee_class.dtype == np.int8
        assert res[c].usd.dtype == np.float64
        assert res[c].buy.dtype == bool


def test_gap_lines_and_spans(tmp_path: Path) -> None:
    lines = [
        {"venue": "lighter", "coin": None, "reason": "disconnect", "from": 1000, "to": 2000},
        {"venue": "tape", "coin": "BTC", "from": 3000.0, "to": 3000.0},
        {"venue": "binance", "coin": None, "from": 1, "to": 2},
        {"venue": "lighter", "coin": "ETH", "from": 5, "to": 6},
        {"venue": "lighter", "coin": "BTC", "stream": "lighter-100ms", "from": 7, "to": 8},
        {"venue": "lighter", "coin": "BTC", "stream": "lighter-trades", "from": 9, "to": 10},
        {"venue": "lighter", "from": 20, "to": 10},
        {"venue": "lighter", "from": "a", "to": 10},
        {"venue": "lighter", "from": True, "to": 10},
        "not json",
        "",
        "[1]",
    ]
    p = tmp_path / "gaps.jsonl"
    with open(p, "w", encoding="utf-8") as fh:
        for r in lines:
            if isinstance(r, str):
                fh.write(r + "\n")
            else:
                fh.write(json.dumps(r) + "\n")

    log = data.ReadLog()
    parsed = data.read_gap_lines(p, log)
    assert len(parsed) == 9
    assert log.counts["gap_lines_unreadable"] == 2

    btc_spans = data.gap_spans(parsed, "BTC", log)
    assert btc_spans.tolist() == [[1000.0, 2000.0], [3000.0, 3000.0], [9.0, 10.0]]
    assert log.counts["gap_lines_ignored"] == 3

    eth_spans = data.gap_spans(parsed, "ETH", log)
    assert eth_spans.tolist() == [[1000.0, 2000.0], [5.0, 6.0]]

    with pytest.raises(data.GuardError):
        data.read_gap_lines(tmp_path / "missing_gaps.jsonl", log)


def test_gap_seconds_bounds() -> None:
    d0 = data.day_start_ms(D0)

    span1 = np.array([[d0 + 10_000.0, d0 + 12_000.0]])
    res1 = data.gap_seconds(span1, D0)
    assert res1.dtype == bool
    assert len(res1) == lock.DAY_S
    assert res1[10:43].all()
    assert not res1[:10].any()
    assert not res1[43:].any()

    span2 = np.array([[d0 + 10_001.0, d0 + 10_001.0]])
    res2 = data.gap_seconds(span2, D0)
    assert res2[11:41].all()
    assert not res2[:11].any()
    assert not res2[41:].any()

    span3 = np.array([[d0 + 10_000.0, d0 + 10_000.0]])
    res3 = data.gap_seconds(span3, D0)
    assert res3[10:41].all()
    assert not res3[:10].any()
    assert not res3[41:].any()

    span4 = np.array([[d0 - 60_000.0, d0 - 30_001.0]])
    res4 = data.gap_seconds(span4, D0)
    assert not res4.any()

    span5 = np.array([[d0 - 5_000.0, d0 - 1.0]])
    res5 = data.gap_seconds(span5, D0)
    assert res5[0:30].all()
    assert not res5[30:].any()

    span6 = np.array([[d0 + 0.0, d0 + float(lock.DAY_MS)]])
    res6 = data.gap_seconds(span6, D0)
    assert res6.all()

    span_empty = np.zeros((0, 2), dtype=np.float64)
    res_empty = data.gap_seconds(span_empty, D0)
    assert not res_empty.any()


def test_gap_seconds_agree_with_the_measurement() -> None:
    rng = np.random.default_rng(20261121)
    venues = ["lighter", "tape", "binance"]
    coins = [None, "BTC", "ETH"]
    streams = [None, "lighter-trades", "lighter-100ms"]
    d0 = data.day_start_ms(D0)

    lines: list[dict] = []
    for _ in range(200):
        venue = venues[int(rng.integers(0, len(venues)))]
        coin = coins[int(rng.integers(0, len(coins)))]
        stream = streams[int(rng.integers(0, len(streams)))]
        lo = int(rng.integers(d0 - 100_000, d0 + lock.DAY_MS + 100_000 + 1))
        to = lo + int(rng.integers(0, 120_000 + 1))
        lines.append({"venue": venue, "coin": coin, "stream": stream, "from": lo, "to": to})

    spans = data.gap_spans(lines, "BTC")
    data_res = data.gap_seconds(spans, D0)
    m_res = m.gap_seconds(lines, "BTC", D0)
    assert np.array_equal(data_res, m_res)


def test_stale_test_is_signed() -> None:
    # R1.4: the difference st - recv is signed, so a receipt stamped far after the sampling time still passes
    assert data.is_present(quote(1000, recv=1003 + 3_000))
    assert data.is_present(quote(1000, recv=1003 + 2_001))
    assert not data.is_present(quote(1000, recv=1003 - 2_001))


def test_rt100_must_be_finite(tmp_path: Path) -> None:
    day0 = data.day_start_ms(D0)
    path = tmp_path / D0.isoformat() / "lighter-100ms-00.jsonl.gz"
    write_gz(
        path, [quote(day0, rt100=float("inf")), quote(day0 + 100, rt100=float("-inf")), quote(day0 + 200, rt100=2)]
    )
    out = data.read_quote_day(tmp_path, D0, "lighter-100ms", data.ReadLog(), expect_of(tmp_path, D0, "lighter-100ms"))
    assert out["BTC"].present.tolist() == [True, True, True]
    assert math.isnan(out["BTC"].rt100[0]) and math.isnan(out["BTC"].rt100[1])
    assert out["BTC"].rt100[2] == 2.0


def _print(t: int, **kw: object) -> dict:
    base: dict = {
        "t": t,
        "recv": t + 125,
        "coin": "BTC",
        "px": 100.0,
        "sz": 1.0,
        "usd": 100.0,
        "buy": True,
        "type": "trade",
    }
    base.update(kw)
    return base


def test_print_reader_checks_expect_before_parsing(tmp_path: Path) -> None:
    day0 = data.day_start_ms(D0)
    path = tmp_path / D0.isoformat() / "lighter-trades-00.jsonl.gz"
    write_gz(path, [_print(day0 + 5)])
    good = expect_of(tmp_path, D0, "lighter-trades")
    assert len(good) == 1
    for bad in ({}, {k: "0" * 64 for k in good}):
        log = data.ReadLog()
        with pytest.raises(data.GuardError):
            data.read_print_day(tmp_path, D0, log, bad)
        assert log.files == {}
    assert len(data.read_print_day(tmp_path, D0, data.ReadLog(), good)["BTC"].t) == 1


def test_a_folder_keeps_the_late_prints_of_the_day_before(tmp_path: Path) -> None:
    # R1.2: the recorder files a print by its receipt, so the last prints of a day lie in the next day's folder
    carry = data.PRINT_CARRY_MS
    assert carry == 30_000
    for day, kept_before in ((D0, False), (D0 + dt.timedelta(days=1), True)):
        d0 = data.day_start_ms(day)
        d1 = d0 + lock.DAY_MS
        path = tmp_path / day.isoformat() / "lighter-trades-00.jsonl.gz"
        times = [d0 - carry - 1, d0 - carry, d0 - 1, d0, d1 - 1, d1]
        write_gz(path, [_print(t) for t in times])
        log = data.ReadLog()
        res = data.read_print_day(tmp_path, day, log, expect_of(tmp_path, day, "lighter-trades"))
        want = [d0 - carry, d0 - 1, d0, d1 - 1] if kept_before else [d0, d1 - 1]
        assert res["BTC"].t.tolist() == want
        assert log.counts["prints_outside_day"] == len(times) - len(want)
    # the reader of the days before the span keeps the day's own prints only
    pre0 = data.day_start_ms(PRE)
    write_gz(tmp_path / PRE.isoformat() / "lighter-trades-00.jsonl.gz", [_print(pre0 - 1), _print(pre0)])
    assert data.read_pattern_prints(tmp_path, PRE, data.ReadLog())["BTC"].t.tolist() == [pre0]


def test_the_bytes_parsed_are_the_bytes_hashed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    day0 = data.day_start_ms(D0)
    path = tmp_path / D0.isoformat() / "lighter-trades-00.jsonl.gz"
    write_gz(path, [_print(day0 + 5)])
    expect = expect_of(tmp_path, D0, "lighter-trades")
    sf = data.stream_files(tmp_path, D0, "lighter-trades")[0]
    log = data.ReadLog()
    with pytest.raises(data.GuardError):
        list(data.iter_lines(sf, log, "0" * 64))
    assert log.files == {} and log.truncated == []
    assert len(list(data.iter_lines(sf, log, expect[sf.rel]))) == 1
    # a file replaced after the check of the whole day and before its own parse is refused
    real_sha = data.sha256_file
    swapped = tmp_path / "swap.jsonl.gz"
    write_gz(swapped, [_print(day0 + 6)])

    def check_then_swap(p: Path) -> str:
        out = real_sha(p)
        if Path(p) == path:
            path.write_bytes(swapped.read_bytes())
        return out

    monkeypatch.setattr(data, "sha256_file", check_then_swap)
    with pytest.raises(data.GuardError):
        data.read_print_day(tmp_path, D0, data.ReadLog(), expect)
    monkeypatch.undo()
    # a file replaced right after its bytes were read and hashed: the parse reads those bytes, not the new file
    write_gz(path, [_print(day0 + 5)])
    expect = expect_of(tmp_path, D0, "lighter-trades")
    real_read = Path.read_bytes

    def read_then_swap(self: Path) -> bytes:
        out = real_read(self)
        if self == path:
            path.write_bytes(real_read(swapped))
        return out

    monkeypatch.setattr(Path, "read_bytes", read_then_swap)
    sf = data.stream_files(tmp_path, D0, "lighter-trades")[0]
    rows = list(data.iter_lines(sf, data.ReadLog(), expect[sf.rel]))
    assert [r["t"] for r in rows] == [day0 + 5]


def test_print_types_and_fee_classes(tmp_path: Path) -> None:
    day0 = data.day_start_ms(D0)
    path = tmp_path / D0.isoformat() / "lighter-trades-00.jsonl.gz"
    write_gz(
        path,
        [
            _print(day0 + 1, type="deleverage"),
            _print(day0 + 2, type=None),
            _print(day0 + 3, tfee=True),
            _print(day0 + 4, tfee="0.02"),
            _print(day0 + 5, tfee=float("nan")),
            _print(day0 + 6, tfee=0.0),
            _print(day0 + 7, tfee=1),
        ],
    )
    out = data.read_print_day(tmp_path, D0, data.ReadLog(), expect_of(tmp_path, D0, "lighter-trades"))["BTC"]
    assert out.liq.tolist() == [False] * 7
    assert out.trade.tolist() == [False, False, True, True, True, True, True]
    assert out.fee_class.tolist() == [0, 0, 0, 0, 0, 1, 2]


def test_imports_stay_inside_the_package() -> None:
    allowed = {
        "__future__",
        "collections",
        "collections.abc",
        "dataclasses",
        "datetime",
        "gzip",
        "hashlib",
        "json",
        "math",
        "numpy",
        "io",
        "pathlib",
        "re",
        "zlib",
    }
    tree = ast.parse(Path(data.__file__).read_text(encoding="utf-8"))
    seen = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            seen.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            if node.module == "horizon.f1":
                assert [alias.name for alias in node.names] == ["lock"]
            else:
                seen.add(node.module)
    assert seen <= allowed, seen - allowed
    assert "numpy" in seen
