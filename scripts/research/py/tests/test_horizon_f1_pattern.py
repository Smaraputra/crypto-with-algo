"""Tests for horizon-f1 pattern module."""

from __future__ import annotations

import ast
import datetime as dt
import gzip
import json
from pathlib import Path

import numpy as np
import pytest

from horizon.f1 import data, grid, lock, pattern, synth

PRE = lock.READ_FIRST_DATE - dt.timedelta(days=2)
D0 = data.day_start_ms(PRE)
N = grid.N_TICKS


def write(tape: Path, day: dt.date, name: str, rows: list[dict]) -> None:
    path = tape / day.isoformat() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        fh.write("".join(json.dumps(r) + "\n" for r in rows))


def quote(t: int, coin: str = "BTC", **kw: object) -> dict:
    base: dict[str, object] = {
        "t": t,
        "st": t + 7,
        "coin": coin,
        "exch": t - 130,
        "recv": t - 9,
        "ok": True,
        "bid": 100.0,
        "ask": 100.5,
        "bidSz": 2.0,
        "askSz": 3.0,
        "rt100": 1.5,
    }
    base.update(kw)
    return base


def test_place_first_row_claims(tmp_path: Path) -> None:
    tape = tmp_path / "tape"
    rows_data = [
        quote(D0),
        quote(D0 + 100, ok=False, bid=None, ask=None, bidSz=None, askSz=None),
        quote(D0 + 100),
        quote(D0 + 300, exch=None),
        quote(D0 + 500, st=D0 + 500 + 45, recv=D0 + 500 - 3_000_000_000),
    ]
    write(tape, PRE, "lighter-100ms-00.jsonl.gz", rows_data)
    rows = data.read_pattern_day(tape, PRE, "lighter-100ms", data.ReadLog())["BTC"]
    q = pattern.place(rows, PRE)

    assert q.claimed[:6].tolist() == [True, True, False, True, False, True]
    assert q.present[:6].tolist() == [True, False, False, True, False, False]
    assert q.dst[0] == 7 and q.dst[5] == 45
    assert q.dexch[0] == -130 and q.dexch[3] == synth.NO_TIME
    assert q.drecv[0] == -9 and q.drecv[5] == -2_000_000_000
    assert q.dexch[2] == synth.NO_TIME and q.dst[2] == 0
    assert len(q.claimed) == N
    assert len(q.present) == N
    assert len(q.dst) == N
    assert len(q.dexch) == N
    assert len(q.drecv) == N
    assert q.claimed.dtype == bool
    assert q.present.dtype == bool
    assert q.dst.dtype == np.int32
    assert q.dexch.dtype == np.int32
    assert q.drecv.dtype == np.int32
    assert q.claimed.sum() == 4


def test_extract_day(tmp_path: Path) -> None:
    tape = tmp_path / "tape"
    rows_data = [
        quote(D0),
        quote(D0 + 100, ok=False, bid=None, ask=None, bidSz=None, askSz=None),
        quote(D0 + 100),
        quote(D0 + 300, exch=None),
        quote(D0 + 500, st=D0 + 500 + 45, recv=D0 + 500 - 3_000_000_000),
    ]
    write(tape, PRE, "lighter-100ms-00.jsonl.gz", rows_data)
    write(tape, PRE, "binance-100ms-00.jsonl.gz", [quote(D0, coin="ETH")])
    write(
        tape,
        PRE,
        "lighter-trades-00.jsonl.gz",
        [
            {
                "t": D0 + 1_000,
                "recv": D0 + 1_120,
                "coin": "SOL",
                "px": 75.0,
                "sz": 1.0,
                "usd": 75.0,
                "buy": True,
                "type": "liquidation",
                "tfee": 0.02,
            },
            {
                "t": D0 + 2_000,
                "recv": D0 + 2_090,
                "coin": "SOL",
                "px": 75.0,
                "sz": 2.0,
                "usd": 150.0,
                "buy": False,
                "type": "trade",
            },
        ],
    )

    gaps = [
        {
            "t": D0 + 5_000,
            "venue": "lighter",
            "coin": None,
            "reason": "disconnect",
            "from": D0 + 4_000,
            "to": D0 + 5_000,
        },
        {"venue": "tape", "from": D0 - 10_000, "to": D0 - 1},
        {"venue": "tape", "from": D0 + lock.DAY_MS, "to": D0 + lock.DAY_MS + 5},
        {"venue": "lighter", "from": "x", "to": D0},
        {"venue": "binance", "coin": "ETH", "from": D0 - 500, "to": D0},
    ]

    p = pattern.extract_day(tape, PRE, gaps, data.ReadLog())

    assert set(p.lighter) == set(p.binance) == set(p.prints) == set(lock.COINS)
    assert p.lighter["BTC"].claimed.sum() == 4
    assert p.binance["ETH"].present.sum() == 1
    assert p.lighter["SOL"].claimed.sum() == 0
    assert p.prints["SOL"].t_rel.tolist() == [1_000, 2_000]
    assert p.prints["SOL"].recv_rel.tolist() == [1_120, 2_090]
    assert p.prints["SOL"].liq.tolist() == [True, False]
    assert p.prints["SOL"].has_tfee.tolist() == [True, False]
    assert len(p.prints["BTC"].t_rel) == 0
    assert p.gaps == [
        {"t": 5_000, "venue": "lighter", "coin": None, "reason": "disconnect", "from": 4_000, "to": 5_000},
        {"venue": "binance", "coin": "ETH", "from": -500, "to": 0},
    ]
    assert gaps[0]["from"] == D0 + 4_000

    with pytest.raises(data.GuardError):
        pattern.extract_day(tape, lock.READ_FIRST_DATE, gaps, data.ReadLog())
    with pytest.raises(data.GuardError):
        pattern.extract_day(tape, lock.JUDGE_FIRST_DATE, gaps, data.ReadLog())


def test_save_and_load_round_trip(tmp_path: Path) -> None:
    tape = tmp_path / "tape"
    rows_data = [
        quote(D0),
        quote(D0 + 100, ok=False, bid=None, ask=None, bidSz=None, askSz=None),
        quote(D0 + 100),
        quote(D0 + 300, exch=None),
        quote(D0 + 500, st=D0 + 500 + 45, recv=D0 + 500 - 3_000_000_000),
    ]
    write(tape, PRE, "lighter-100ms-00.jsonl.gz", rows_data)
    write(tape, PRE, "binance-100ms-00.jsonl.gz", [quote(D0, coin="ETH")])
    write(
        tape,
        PRE,
        "lighter-trades-00.jsonl.gz",
        [
            {
                "t": D0 + 1_000,
                "recv": D0 + 1_120,
                "coin": "SOL",
                "px": 75.0,
                "sz": 1.0,
                "usd": 75.0,
                "buy": True,
                "type": "liquidation",
                "tfee": 0.02,
            },
        ],
    )
    gaps = [
        {
            "t": D0 + 5_000,
            "venue": "lighter",
            "coin": None,
            "reason": "disconnect",
            "from": D0 + 4_000,
            "to": D0 + 5_000,
        },
    ]
    p = pattern.extract_day(tape, PRE, gaps, data.ReadLog())

    path = tmp_path / "pattern.npz"
    pattern.save_day(path, p)
    q = pattern.load_day(path)

    for coin in lock.COINS:
        for field in pattern.QUOTE_FIELDS:
            arr_pl = getattr(p.lighter[coin], field)
            arr_ql = getattr(q.lighter[coin], field)
            assert np.array_equal(arr_ql, arr_pl)
            assert arr_ql.dtype == arr_pl.dtype

            arr_pb = getattr(p.binance[coin], field)
            arr_qb = getattr(q.binance[coin], field)
            assert np.array_equal(arr_qb, arr_pb)
            assert arr_qb.dtype == arr_pb.dtype

        for field in pattern.PRINT_FIELDS:
            arr_pp = getattr(p.prints[coin], field)
            arr_qp = getattr(q.prints[coin], field)
            assert np.array_equal(arr_qp, arr_pp)
            assert arr_qp.dtype == arr_pp.dtype

    assert q.gaps == p.gaps

    with pytest.raises(data.GuardError):
        pattern.save_day(path, p)


def test_the_pattern_file_holds_no_price(tmp_path: Path) -> None:
    tape = tmp_path / "tape"
    write(tape, PRE, "lighter-100ms-00.jsonl.gz", [quote(D0)])
    write(tape, PRE, "binance-100ms-00.jsonl.gz", [quote(D0, coin="ETH")])
    write(tape, PRE, "lighter-trades-00.jsonl.gz", [])
    p = pattern.extract_day(tape, PRE, [], data.ReadLog())

    path = tmp_path / "pattern.npz"
    pattern.save_day(path, p)

    with np.load(path) as loaded:
        assert set(loaded.files) == pattern.allowed_keys()
    assert len(pattern.allowed_keys()) == 2 * 3 * 5 + 3 * 4 + 1 == 43
    assert pattern.check_no_price(path) is None

    other_extra = tmp_path / "extra.npz"
    with np.load(path) as loaded:
        data_dict = dict(loaded)
    np.savez_compressed(other_extra, **data_dict, lighter_BTC_bid=np.ones(3))
    with pytest.raises(data.GuardError):
        pattern.check_no_price(other_extra)

    other_float = tmp_path / "float.npz"
    with np.load(path) as loaded:
        data_dict_float = dict(loaded)
    data_dict_float["lighter_BTC_dst"] = np.ones(grid.N_TICKS, dtype=np.float64)
    np.savez_compressed(other_float, **data_dict_float)
    with pytest.raises(data.GuardError):
        pattern.check_no_price(other_float)
    with pytest.raises(data.GuardError):
        pattern.load_day(other_float)


def test_a_synthetic_day_can_be_built_from_an_extracted_pattern(tmp_path: Path) -> None:
    tape = tmp_path / "tape"
    rows_data = [
        quote(D0),
        quote(D0 + 100, ok=False, bid=None, ask=None, bidSz=None, askSz=None),
        quote(D0 + 100),
        quote(D0 + 300, exch=None),
        quote(D0 + 500, st=D0 + 500 + 45, recv=D0 + 500 - 3_000_000_000),
    ]
    write(tape, PRE, "lighter-100ms-00.jsonl.gz", rows_data)
    write(tape, PRE, "binance-100ms-00.jsonl.gz", [quote(D0, coin="BTC")])
    write(tape, PRE, "lighter-trades-00.jsonl.gz", [])
    p = pattern.extract_day(tape, PRE, [], data.ReadLog())

    path = tmp_path / "pattern.npz"
    pattern.save_day(path, p)

    day = synth.build_coin_day(lock.READ_FIRST_DATE, "BTC", pattern.load_day(path), True)
    assert np.array_equal(day.lighter.claimed, p.lighter["BTC"].claimed)
    assert day.lighter.st[0] == data.day_start_ms(lock.READ_FIRST_DATE) + 7
    assert day.lighter.exch[3] == data.MISSING_TIME


def test_a_zero_tfee_counts_as_a_tfee_and_an_extra_integer_key_is_refused(tmp_path: Path) -> None:
    tape = tmp_path / "tape"
    base = {"coin": "ETH", "px": 1_800.0, "sz": 1.0, "usd": 1_800.0, "buy": True, "type": "trade"}
    write(
        tape,
        PRE,
        "lighter-trades-00.jsonl.gz",
        [
            {**base, "t": D0 + 10, "recv": D0 + 130, "tfee": 0},
            {**base, "t": D0 + 20, "recv": D0 + 140},
            {**base, "t": D0 + 30, "recv": D0 + 150, "tfee": 0.5},
        ],
    )
    p = pattern.extract_day(tape, PRE, [], data.ReadLog())
    assert p.prints["ETH"].has_tfee.tolist() == [True, False, True]
    path = tmp_path / "pattern.npz"
    pattern.save_day(path, p)
    other = tmp_path / "extra.npz"
    # an extra key is refused whatever its dtype (an integer array could hold a price in ticks)
    np.savez_compressed(other, **dict(np.load(path)), lighter_BTC_price_ticks=np.ones(3, dtype=np.int64))
    with pytest.raises(data.GuardError):
        pattern.check_no_price(other)
    with pytest.raises(data.GuardError):
        pattern.load_day(other)


def test_imports_stay_inside_the_package() -> None:
    path = Path(pattern.__file__)
    with open(path, encoding="utf-8") as fh:
        content = fh.read()

    assert "read_quote_day" not in content
    assert "read_print_day" not in content
    assert "gzip" not in content

    tree = ast.parse(content, filename=str(path))
    allowed_top = {
        "__future__",
        "collections.abc",
        "datetime",
        "json",
        "pathlib",
        "typing",
        "numpy",
    }
    allowed_horizon = {"data", "grid", "lock", "synth"}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_pkg = alias.name.split(".")[0]
                assert alias.name in allowed_top or root_pkg in allowed_top, f"unexpected import: {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            if node.module == "horizon.f1":
                for alias in node.names:
                    assert alias.name in allowed_horizon, f"unexpected horizon.f1 name: {alias.name}"
            else:
                assert node.module in allowed_top, f"unexpected import from: {node.module}"
