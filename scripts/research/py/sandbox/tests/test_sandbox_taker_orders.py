"""Tests for sandbox.taker_orders: the trade file reader and the taker orders. SANDBOX, no claim."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from sandbox import EXPLORE_END_MS, HISTORY_END, HISTORY_END_MS, bars
from sandbox.quotes import (
    FUTURES_TRADES,
    LAYOUTS,
    QUOTES,
    SPOT_TRADES,
    SampleError,
    SampleFile,
    SealedRowsError,
    open_sample_pull,
    sample_days,
)
from sandbox.taker_orders import Orders, TradeRows, read_trades, taker_orders

DAY = "2023-06-15"
# 2023-06-15 is day 19,523 since 1970-01-01, and 19,523 x 86,400,000 ms = 1,686,787,200,000 ms
# (19,523 x 864 = 16,867,872, times 100,000).
DAY_START = 1_686_787_200_000
SYMBOL = "BTCUSDT"
FUTURES_HEADER = LAYOUTS[FUTURES_TRADES].header


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _zip_bytes(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def _row_times(text: str) -> list[int]:
    """The transaction time of every line of a CSV that can be read as a data row."""
    times: list[int] = []
    for line in text.splitlines():
        fields = line.split(",")
        if len(fields) > 5 and fields[0].strip().isdigit():
            try:
                times.append(int(fields[5]))
            except ValueError:
                continue
    return times


def _one_file(
    tmp_path: Path,
    dataset: str,
    text: str = "",
    *,
    name: str = "pull",
    line: dict[str, Any] | None = None,
    data: bytes | None = None,
) -> SampleFile:
    """A pull folder with one file, opened through `open_sample_pull`. `line` overrides manifest fields."""
    layout = LAYOUTS[dataset]
    root = tmp_path / name
    root.mkdir(parents=True)
    plan = {"dataset": dataset, "historyEnd": HISTORY_END, "dayList": list(sample_days(0)), "droppedStressed": 0}
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    key = f"{layout.prefix}{SYMBOL}/{SYMBOL}-{layout.word}-{DAY}.zip"
    content = _zip_bytes({"member.csv": text.encode("utf-8")}) if data is None else data
    path = root.joinpath("zips", *key.split("/"))
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    times = _row_times(text)
    manifest: dict[str, Any] = {
        "key": key,
        "symbol": SYMBOL,
        "period": DAY,
        "bytes": len(content),
        "sha256": _sha(content),
        "rows": len(times),
        "badRows": 0,
        "firstTime": min(times) if times else None,
        "lastTime": max(times) if times else None,
        "rowsAfterEnd": 0,
        "rowsOutsideDay": 0,
    }
    manifest.update(line or {})
    (root / "manifest.jsonl").write_text(json.dumps(manifest) + "\n", encoding="utf-8")
    return open_sample_pull(root, dataset).files[SYMBOL][0]


def _fline(agg_id: int, price: Any, qty: Any, offset: int, maker: bool) -> str:
    return f"{agg_id},{price},{qty},{agg_id},{agg_id},{DAY_START + offset},{str(maker).lower()}"


def _sline(agg_id: int, price: Any, qty: Any, offset: int, maker: bool) -> str:
    return f"{agg_id},{price},{qty},{agg_id},{agg_id},{DAY_START + offset},{maker},True"


def _futures_csv(rows: list[tuple[Any, ...]], *, header: bool = True) -> str:
    lines = [_fline(*row) for row in rows]
    if header:
        lines.insert(0, FUTURES_HEADER)
    return "\n".join(lines) + "\n"


def _spot_csv(rows: list[tuple[Any, ...]]) -> str:
    return "\n".join(_sline(*row) for row in rows) + "\n"


# (aggregate trade id, price, quantity, offset ms, is_buyer_maker)
ROWS_21: list[tuple[Any, ...]] = [
    (1, 100, 1, 10, False),
    (2, 101, 2, 10, False),
    (3, 103, 1, 10, False),
    (4, 103, 5, 10, False),
    (5, 102, 1, 10, True),
    (6, 101, 1, 10, True),
    (7, 101, 1, 11, True),
    (8, 50, 2, 20, False),
]


def _assert_orders(
    orders: Orders,
    *,
    first_id: list[int],
    offsets: list[int],
    side: list[int],
    fills: list[int],
    quantity: list[float],
    notional: list[float],
    first_price: list[float],
) -> None:
    np.testing.assert_array_equal(orders.first_id, np.array(first_id, dtype=np.int64))
    np.testing.assert_array_equal(orders.time, DAY_START + np.array(offsets, dtype=np.int64))
    np.testing.assert_array_equal(orders.side, np.array(side, dtype=np.int8))
    np.testing.assert_array_equal(orders.fills, np.array(fills, dtype=np.int64))
    np.testing.assert_array_equal(orders.quantity, np.array(quantity))
    np.testing.assert_array_equal(orders.notional, np.array(notional))
    np.testing.assert_array_equal(orders.first_price, np.array(first_price))
    np.testing.assert_array_equal(orders.vwap, np.array(notional) / np.array(quantity))
    assert orders.first_id.dtype == np.int64
    assert orders.side.dtype == np.int8
    assert orders.fills.dtype == np.int64


def _assert_orders_of_test_21(orders: Orders) -> None:
    # A: rows 1 to 3, buys at one time, each price above the last. Quantity 1 + 2 + 1 = 4 and notional
    #    100 x 1 + 101 x 2 + 103 x 1 = 100 + 202 + 103 = 405, so the vwap is 405 / 4 = 101.25.
    # B: row 4 alone. Its price 103 is not above 103 of row 3, so it is a cut. Notional 103 x 5 = 515.
    # C: rows 5 and 6, sells at one time. Row 6 at 101 is below 102. Quantity 1 + 1 = 2, notional 102 + 101 = 203,
    #    so the vwap is 203 / 2 = 101.5. Row 5 starts it because the side changes, which is no cut.
    # D: row 7, a sell at a new time, no cut. Notional 101 x 1 = 101.
    # E: row 8, a buy at a new time. Notional 50 x 2 = 100.
    _assert_orders(
        orders,
        first_id=[1, 4, 5, 7, 8],
        offsets=[10, 10, 10, 11, 20],
        side=[1, 1, -1, -1, 1],
        fills=[3, 1, 2, 1, 1],
        quantity=[4, 5, 2, 1, 2],
        notional=[405, 515, 203, 101, 100],
        first_price=[100, 103, 102, 101, 50],
    )
    np.testing.assert_array_equal(orders.vwap, np.array([101.25, 103.0, 101.5, 101.0, 50.0]))


def test_21_plain_futures_file(tmp_path: Path) -> None:
    rows = read_trades(_one_file(tmp_path, FUTURES_TRADES, _futures_csv(ROWS_21)))
    assert rows.opened is True
    assert rows.rows == 8
    assert (rows.out_of_day_rows, rows.bad_rows, rows.unordered_rows) == (0, 0, 0)
    assert rows.kept.all()
    assert list(rows.buy) == [True, True, True, True, False, False, False, True]
    orders = taker_orders(rows)
    _assert_orders_of_test_21(orders)
    assert orders.cuts == 1
    assert orders.broken == 0
    assert (orders.symbol, orders.day, orders.dataset) == (SYMBOL, DAY, FUTURES_TRADES)


def _single_time_file(tmp_path: Path, prices: list[float], makers: list[bool]) -> Orders:
    rows = [(index + 1, price, 1, 10, maker) for index, (price, maker) in enumerate(zip(prices, makers, strict=True))]
    return taker_orders(read_trades(_one_file(tmp_path, FUTURES_TRADES, _futures_csv(rows))))


def test_22_cuts(tmp_path: Path) -> None:
    # Sells at 10, 9, 9, 8: 9 is below 10 and goes on, the second 9 is not below 9 and cuts, 8 is below 9.
    sells = _single_time_file(tmp_path, [10, 9, 9, 8], [True] * 4)
    _assert_orders(
        sells,
        first_id=[1, 3],
        offsets=[10, 10],
        side=[-1, -1],
        fills=[2, 2],
        quantity=[2, 2],
        notional=[19, 17],
        first_price=[10, 9],
    )
    assert sells.cuts == 1
    # Buys at 10, 11, 10: 11 is above 10 and goes on, the last 10 is not above 11 and cuts.
    buys = _single_time_file(tmp_path / "buys", [10, 11, 10], [False] * 3)
    _assert_orders(
        buys,
        first_id=[1, 3],
        offsets=[10, 10],
        side=[1, 1],
        fills=[2, 1],
        quantity=[2, 1],
        notional=[21, 10],
        first_price=[10, 10],
    )
    assert buys.cuts == 1


def test_23_same_time_other_side(tmp_path: Path) -> None:
    orders = _single_time_file(tmp_path, [10, 10, 10], [False, True, False])
    assert list(orders.side) == [1, -1, 1]
    assert list(orders.first_id) == [1, 2, 3]
    assert list(orders.fills) == [1, 1, 1]
    assert orders.cuts == 0
    assert orders.broken == 0


def test_24_spot_file(tmp_path: Path) -> None:
    spot_rows = read_trades(_one_file(tmp_path, SPOT_TRADES, _spot_csv(ROWS_21), name="spot"))
    assert spot_rows.opened is True
    assert spot_rows.dataset == SPOT_TRADES
    spot_orders = taker_orders(spot_rows)
    futures_orders = taker_orders(read_trades(_one_file(tmp_path, FUTURES_TRADES, _futures_csv(ROWS_21), name="fut")))
    for name in ("first_id", "time", "side", "fills", "quantity", "notional", "first_price", "vwap"):
        np.testing.assert_array_equal(getattr(spot_orders, name), getattr(futures_orders, name))
    assert (spot_orders.cuts, spot_orders.broken) == (futures_orders.cuts, futures_orders.broken)
    _assert_orders_of_test_21(spot_orders)

    with_header = _one_file(tmp_path, SPOT_TRADES, FUTURES_HEADER + "\n" + _spot_csv(ROWS_21), name="header")
    with pytest.raises(SampleError, match="unexpected header"):
        read_trades(with_header)
    seven = _one_file(tmp_path, SPOT_TRADES, _sline(1, 100, 1, 10, False).rsplit(",", 1)[0] + "\n", name="seven")
    with pytest.raises(SampleError, match="is_best_match"):
        read_trades(seven)
    nine = _one_file(tmp_path, SPOT_TRADES, _sline(1, 100, 1, 10, False) + ",x\n", name="nine")
    with pytest.raises(SampleError):
        read_trades(nine)


def test_25_side_field(tmp_path: Path) -> None:
    prefix = f"1,100.0,1.0,1,1,{DAY_START + 10}"
    for name, tail in (("yes", ",yes"), ("empty", ","), ("six", ""), ("eight", ",true,x")):
        file = _one_file(tmp_path, FUTURES_TRADES, f"{FUTURES_HEADER}\n{prefix}{tail}\n", name=name)
        with pytest.raises(SampleError):
            read_trades(file)
    # A value other than true and false is named, and so is a missing one.
    yes = _one_file(tmp_path, FUTURES_TRADES, f"{FUTURES_HEADER}\n{prefix},yes\n", name="yes_again")
    with pytest.raises(SampleError, match="neither true nor false"):
        read_trades(yes)
    # Case and white space do not matter: " TRUE " is a taker sell, "false" a taker buy.
    prefix_2 = f"2,100.0,1.0,2,2,{DAY_START + 10}"
    text = f"{FUTURES_HEADER}\n{prefix}, TRUE \n{prefix_2},false\n"
    rows = read_trades(_one_file(tmp_path, FUTURES_TRADES, text, name="spaced"))
    assert list(rows.buy) == [False, True]
    assert rows.rows == 2


def test_26_order_of_ids(tmp_path: Path) -> None:
    by_id = {row[0]: row for row in ROWS_21}
    shuffled = [by_id[agg_id] for agg_id in (3, 1, 2, 4, 5, 6, 7, 8)]
    rows = read_trades(_one_file(tmp_path, FUTURES_TRADES, _futures_csv(shuffled), name="shuffled"))
    # Only the row with id 1 sits below the row before it (id 3). The row with id 2 is above id 1.
    assert rows.unordered_rows == 1
    assert list(rows.agg_id) == [1, 2, 3, 4, 5, 6, 7, 8]
    _assert_orders_of_test_21(taker_orders(rows))
    twice = [(4 if row[0] == 5 else row[0], *row[1:]) for row in ROWS_21]
    with pytest.raises(SampleError, match="occurs twice"):
        read_trades(_one_file(tmp_path, FUTURES_TRADES, _futures_csv(twice), name="twice"))


def test_27_dropped_rows_break_runs(tmp_path: Path) -> None:
    rows_27 = [(2, 101, 0, 10, False) if row[0] == 2 else row for row in ROWS_21]
    rows = read_trades(_one_file(tmp_path, FUTURES_TRADES, _futures_csv(rows_27), name="zero"))
    assert rows.bad_rows == 1
    assert rows.out_of_day_rows == 0
    assert list(rows.kept) == [True, False, True, True, True, True, True, True]
    orders = taker_orders(rows)
    # Row 2 is dropped. Row 1 stands alone. Row 3 starts after the dropped row, so it is no cut and counts as one
    # break. Row 4 at 103 is not above row 3 at 103 and cuts, as before. Then C, D and E as in test 21.
    _assert_orders(
        orders,
        first_id=[1, 3, 4, 5, 7, 8],
        offsets=[10, 10, 10, 10, 11, 20],
        side=[1, 1, 1, -1, -1, 1],
        fills=[1, 1, 1, 2, 1, 1],
        quantity=[1, 1, 5, 2, 1, 2],
        notional=[100, 103, 515, 203, 101, 100],
        first_price=[100, 103, 103, 102, 101, 50],
    )
    assert orders.cuts == 1
    assert orders.broken == 1

    # A row stamped in the next day belongs to no order and is counted as out of the day.
    with_next_day = [*ROWS_21, (9, 100, 1, 86_400_000, False)]
    rows = read_trades(_one_file(tmp_path, FUTURES_TRADES, _futures_csv(with_next_day), name="next_day"))
    assert rows.out_of_day_rows == 1
    assert rows.bad_rows == 0
    assert rows.rows == 9
    assert not rows.kept[-1]
    orders = taker_orders(rows)
    _assert_orders_of_test_21(orders)
    assert orders.broken == 0

    # A price that is not a number is a bad row too, and a bad row between two good rows of one run ends the run.
    with_nan = [(3, "nan", 1, 10, False) if row[0] == 3 else row for row in ROWS_21]
    rows = read_trades(_one_file(tmp_path, FUTURES_TRADES, _futures_csv(with_nan), name="nan_price"))
    assert rows.bad_rows == 1
    assert list(rows.kept) == [True, True, False, True, True, True, True, True]
    orders = taker_orders(rows)
    assert list(orders.first_id) == [1, 4, 5, 7, 8]
    assert list(orders.fills) == [2, 1, 2, 1, 1]
    assert orders.broken == 1
    assert orders.cuts == 0


def test_28_sealed_guard_and_manifest_gate(tmp_path: Path) -> None:
    before_the_end = {"lastTime": DAY_START + 100}
    for name, stamp, noted in (
        ("sealed", EXPLORE_END_MS, bars.sealed_rows),
        ("after", HISTORY_END_MS, bars.refused_rows),
    ):
        bars.reset_refused_rows()
        sealed_row = f"9,100.0,1.0,9,9,{stamp},false"
        text = (
            "\n".join([FUTURES_HEADER, _fline(1, 100, 1, 10, False), sealed_row, _fline(2, 101, 1, 10, False)]) + "\n"
        )
        file = _one_file(tmp_path, FUTURES_TRADES, text, name=name, line=before_the_end)
        with pytest.raises(SealedRowsError):
            read_trades(file, chunk_rows=2)
        assert noted() == {str(file.path.resolve()): 1}

    bars.reset_refused_rows()
    gated = _one_file(tmp_path, SPOT_TRADES, name="gated", data=b"not a zip", line={"lastTime": EXPLORE_END_MS})
    rows = read_trades(gated)
    assert rows.opened is False
    assert rows.rows == 0
    assert rows.agg_id.shape == (0,)
    assert rows.kept.shape == (0,)
    assert bars.sealed_files() == {str(gated.path.resolve()): 1}
    orders = taker_orders(rows)
    assert orders.first_id.shape == (0,)
    assert (orders.cuts, orders.broken) == (0, 0)


def _reference_orders(table: list[tuple[int, float, float, int, bool, bool]]) -> tuple[list[dict[str, Any]], int, int]:
    """Orders from the quoted rule, one row at a time. A table row is (id, price, quantity, time, buy, kept)."""
    orders: list[dict[str, Any]] = []
    cuts = 0
    broken = 0
    for index, (agg_id, price, quantity, time, buy, kept) in enumerate(table):
        if not kept:
            continue
        previous = table[index - 1] if index > 0 else None
        if previous is None or not previous[5]:
            if previous is not None:
                broken += 1
            starts = True
        elif time != previous[3] or buy != previous[4]:
            starts = True
        else:
            beyond = price > previous[1] if buy else price < previous[1]
            starts = not beyond
            if starts:
                cuts += 1
        if starts:
            orders.append(
                {
                    "first_id": agg_id,
                    "time": time,
                    "side": 1 if buy else -1,
                    "fills": 1,
                    "quantity": quantity,
                    "notional": price * quantity,
                    "first_price": price,
                }
            )
        else:
            orders[-1]["fills"] += 1
            orders[-1]["quantity"] += quantity
            orders[-1]["notional"] += price * quantity
    return orders, cuts, broken


@pytest.mark.parametrize("seed", (42011, 42012, 42013))
def test_29_sums_against_a_plain_loop(tmp_path: Path, seed: int) -> None:
    rng = np.random.default_rng(seed)
    n = 2000
    offsets = np.sort(rng.integers(0, 150, size=n)) * 10
    makers = rng.integers(0, 2, size=n) == 1
    prices = 100 + 0.5 * rng.integers(0, 6, size=n)
    quantities = np.where(rng.integers(0, 40, size=n) == 0, 0.0, 0.25 * rng.integers(1, 9, size=n))
    file_rows = [
        (index + 1, float(prices[index]), float(quantities[index]), int(offsets[index]), bool(makers[index]))
        for index in range(n)
    ]
    table = [
        (agg_id, price, quantity, DAY_START + offset, not maker, quantity > 0)
        for agg_id, price, quantity, offset, maker in file_rows
    ]
    kept_rows = sum(1 for row in table if row[5])
    rows = read_trades(_one_file(tmp_path, FUTURES_TRADES, _futures_csv(file_rows)))
    assert rows.rows == n
    assert rows.bad_rows == n - kept_rows
    assert rows.unordered_rows == 0
    orders = taker_orders(rows)
    expected, cuts, broken = _reference_orders(table)
    assert orders.first_id.shape[0] == len(expected)
    assert len(expected) > 100
    assert cuts > 0
    assert broken > 0
    assert (orders.cuts, orders.broken) == (cuts, broken)
    assert list(orders.first_id) == [order["first_id"] for order in expected]
    assert list(orders.time) == [order["time"] for order in expected]
    assert list(orders.fills) == [order["fills"] for order in expected]
    assert list(orders.side) == [order["side"] for order in expected]
    assert int(orders.fills.sum()) == kept_rows
    quantity = np.array([order["quantity"] for order in expected])
    notional = np.array([order["notional"] for order in expected])
    np.testing.assert_allclose(orders.quantity, quantity, rtol=1e-12)
    np.testing.assert_allclose(orders.notional, notional, rtol=1e-12)
    np.testing.assert_allclose(orders.vwap, notional / quantity, rtol=1e-12)
    np.testing.assert_allclose(orders.first_price, [order["first_price"] for order in expected], rtol=1e-12)


def test_30_empty_files(tmp_path: Path) -> None:
    for dataset, name, text in (
        (FUTURES_TRADES, "empty_futures", ""),
        (FUTURES_TRADES, "header_only", FUTURES_HEADER + "\n"),
        (SPOT_TRADES, "empty_spot", ""),
    ):
        rows = read_trades(_one_file(tmp_path, dataset, text, name=name))
        assert isinstance(rows, TradeRows)
        assert rows.opened is True
        assert rows.rows == 0
        assert rows.agg_id.shape == (0,)
        orders = taker_orders(rows)
        assert orders.first_id.shape == (0,)
        assert orders.vwap.shape == (0,)
        assert (orders.cuts, orders.broken) == (0, 0)


def test_31_wrong_dataset(tmp_path: Path) -> None:
    quote = _one_file(tmp_path, QUOTES, LAYOUTS[QUOTES].header + "\n")
    with pytest.raises(ValueError, match="needs a trade file") as info:
        read_trades(quote)
    assert not isinstance(info.value, SampleError)
    trade = _one_file(tmp_path, FUTURES_TRADES, _futures_csv(ROWS_21), name="trade")
    with pytest.raises(ValueError, match="chunk_rows") as info:
        read_trades(trade, chunk_rows=0)
    assert not isinstance(info.value, SampleError)


def test_37_hash_gate_runs_before_any_row(tmp_path: Path) -> None:
    sealed_row = f"9,100.0,1.0,9,9,{EXPLORE_END_MS},false"
    text = "\n".join([FUTURES_HEADER, _fline(1, 100, 1, 10, False), sealed_row]) + "\n"
    bars.reset_refused_rows()
    wrong = _one_file(
        tmp_path,
        FUTURES_TRADES,
        text,
        name="wrong",
        line={"lastTime": DAY_START + 100, "sha256": _sha(b"other bytes")},
    )
    with pytest.raises(SampleError, match="differ from the manifest") as caught:
        read_trades(wrong)
    # The hash gate refuses the file before a row is read, so the sealed row inside it is never met.
    assert type(caught.value) is SampleError
    assert bars.sealed_rows() == {}
    assert bars.refused_rows() == {}
    assert bars.sealed_files() == {}


def test_38_chunks_do_not_matter_for_trades(tmp_path: Path) -> None:
    by_id = {row[0]: row for row in ROWS_21}
    # Ids in the file's order: 1, 2, 4, 3, 5, 6, 7, 8. Only the row with id 3 sits below the row before it. With
    # chunks of three rows that pair lies across the first chunk boundary, with chunks of one row every pair does.
    shuffled = [by_id[agg_id] for agg_id in (1, 2, 4, 3, 5, 6, 7, 8)]
    file = _one_file(tmp_path, FUTURES_TRADES, _futures_csv(shuffled))
    whole = read_trades(file)
    assert whole.unordered_rows == 1
    assert list(whole.agg_id) == [1, 2, 3, 4, 5, 6, 7, 8]
    for chunk_rows in (1, 3):
        part = read_trades(file, chunk_rows=chunk_rows)
        assert part.unordered_rows == 1
        assert part.rows == whole.rows
        for name in ("agg_id", "price", "quantity", "time", "buy", "kept"):
            assert np.array_equal(getattr(part, name), getattr(whole, name)), name
    _assert_orders_of_test_21(taker_orders(read_trades(file, chunk_rows=3)))


def test_39_gaps_in_ids_are_counted_and_break_no_order(tmp_path: Path) -> None:
    # Ids 1, 2, 4, 5, 9: the steps from 2 to 4 and from 5 to 9 are gaps. All five rows are taker buys at one
    # instant with rising prices, so they stay one order of five fills: a gap is counted and breaks nothing.
    rows = [
        (1, 100, 1, 10, False),
        (2, 101, 1, 10, False),
        (4, 102, 1, 10, False),
        (5, 103, 1, 10, False),
        (9, 104, 1, 10, False),
    ]
    trades = read_trades(_one_file(tmp_path, FUTURES_TRADES, _futures_csv(rows)))
    assert trades.id_gaps == 2
    orders = taker_orders(trades)
    assert list(orders.fills) == [5]
    assert (orders.cuts, orders.broken) == (0, 0)
    plain = read_trades(_one_file(tmp_path, FUTURES_TRADES, _futures_csv(ROWS_21), name="plain"))
    assert plain.id_gaps == 0
