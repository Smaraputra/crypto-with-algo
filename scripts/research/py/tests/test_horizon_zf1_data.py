"""Tests for horizon.zf1.data: date guards, the return-free reader, the print filter, markets and the fold reader."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from horizon.zf1 import checks, data
from horizon.zf1.data import DataError

D1 = dt.date(2025, 1, 20)
D2 = dt.date(2025, 1, 21)

SCHEMA = pa.schema(
    [
        ("id", pa.int64()),
        ("timestamp", pa.int64()),
        ("market_id", pa.int16()),
        ("trade_type", pa.string()),
        ("is_maker_ask", pa.bool_()),
        ("ask_account_id", pa.int64()),
        ("bid_account_id", pa.int64()),
        ("ask_id", pa.int64()),
        ("bid_id", pa.int64()),
        ("maker_fee", pa.int64()),
        ("taker_fee", pa.int64()),
        ("transaction_time", pa.int64()),
        ("price", pa.int64()),
        ("size", pa.int64()),
        ("usdc_amount", pa.int64()),
    ]
)


def day_ms(day: dt.date) -> int:
    return int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC).timestamp() * 1000)


def make_rows(day: dt.date, overrides: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for i, over in enumerate(overrides):
        ts = day_ms(day) + 1000 * (i + 1)
        base = {
            "id": i + 1,
            "timestamp": ts,
            "market_id": 1,
            "trade_type": "trade",
            "is_maker_ask": True,
            "ask_account_id": 1001 + i,
            "bid_account_id": 2001 + i,
            "ask_id": 5000 + i,
            "bid_id": 6000 + i,
            "maker_fee": 0,
            "taker_fee": 0,
            "transaction_time": ts * 1000 + 22_000,
            "price": 111,
            "size": 1,
            "usdc_amount": 111,
        }
        base.update(over)
        rows.append(base)
    return rows


def write_day(root: Path, day: dt.date, overrides: list[dict[str, Any]], group: int | None = None) -> Path:
    folder = root / f"date={day.isoformat()}"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "trades.parquet"
    pq.write_table(pa.Table.from_pylist(make_rows(day, overrides), schema=SCHEMA), path, row_group_size=group)
    return path


def write_markets(path: Path, entries: dict[int, tuple[str, str]]) -> Path:
    doc = {
        "markets_file_version": 3,
        "order_books": [{"market_id": i, "symbol": s, "market_type": t} for i, (s, t) in entries.items()],
        "unknown_market_ids": [],
    }
    path.write_text(json.dumps(doc))
    return path


MARKETS = {1: ("BTC", "perp"), 2: ("ETH", "perp"), 3: ("BTC/USDC", "spot")}


@pytest.fixture
def markets(tmp_path: Path) -> dict[str, Any]:
    return data.read_markets(write_markets(tmp_path / "markets.json", MARKETS))[0]


def test_date_guards_refuse_outside_the_span() -> None:
    with pytest.raises(DataError, match="after the hard last day"):
        data.check_date(dt.date(2026, 7, 1))
    with pytest.raises(DataError, match="before the first archive day"):
        data.check_date(dt.date(2025, 1, 16))
    assert data.check_date(data.HARD_LAST) == data.HARD_LAST
    assert data.check_date(data.FIRST_DAY) == data.FIRST_DAY
    with pytest.raises(DataError):
        data.parse_day("2026-07-01")
    with pytest.raises(DataError):
        data.parse_days("2025-01-20:2026-07-01")
    with pytest.raises(DataError):
        data.parse_days("2025-01-20")
    with pytest.raises(DataError):
        data.day_range(D2, D1)
    assert len(data.parse_days(None)) == (data.HARD_LAST - data.FIRST_DAY).days + 1


def test_every_entry_point_refuses_a_day_after_the_hard_last(tmp_path: Path, markets: dict[str, Any]) -> None:
    late = dt.date(2026, 7, 1)
    write_day(tmp_path, D1, [{}])
    with pytest.raises(DataError):
        data.archive_day_path(tmp_path, late)
    with pytest.raises(DataError):
        data.archive_day_name(late)
    with pytest.raises(DataError):
        data.fold_day_path(tmp_path, late)
    with pytest.raises(DataError):
        data.day_file_exists(tmp_path, late)
    with pytest.raises(DataError):
        data.open_day_file(tmp_path, late)
    with pytest.raises(DataError):
        list(data.read_day(tmp_path, late, ["id"]))
    with pytest.raises(DataError):
        checks.check_schema(tmp_path, [late])
    with pytest.raises(DataError):
        checks.check_fees(tmp_path, [late], markets)
    with pytest.raises(DataError):
        checks.check_clock(tmp_path, [late], markets)
    with pytest.raises(DataError):
        checks.check_accounts(tmp_path, [late], markets)
    listing = tmp_path / "listing.tsv"
    listing.write_text("date\tbytes\n")
    with pytest.raises(DataError):
        checks.check_copy(tmp_path, listing, [late])


def test_a_later_folder_is_never_opened_or_listed(
    tmp_path: Path, markets: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    write_day(tmp_path, D1, [{}, {}])
    write_day(tmp_path, dt.date(2026, 7, 1), [{}])
    write_day(tmp_path, dt.date(2026, 7, 2), [{}])
    opened: list[str] = []
    original = pq.ParquetFile.__init__

    def spy(self: pq.ParquetFile, source: Any, *args: Any, **kwargs: Any) -> None:
        opened.append(str(source))
        original(self, source, *args, **kwargs)

    def no_listing(*_a: Any, **_k: Any) -> None:
        raise AssertionError("a folder was listed")

    monkeypatch.setattr(pq.ParquetFile, "__init__", spy)
    monkeypatch.setattr(os, "scandir", no_listing)
    monkeypatch.setattr(os, "listdir", no_listing)
    days = data.day_range(D1, D2)
    checks.check_schema(tmp_path, days)
    checks.check_fees(tmp_path, days, markets)
    assert opened
    assert all("2026-07" not in p for p in opened)
    assert all(str(tmp_path / "date=2025-01-20") in p for p in opened)


def test_return_free_reader_refuses_each_price_column(tmp_path: Path) -> None:
    write_day(tmp_path, D1, [{}])
    for column in data.PRICE_COLUMNS:
        with pytest.raises(DataError, match="refuses"):
            list(data.read_day(tmp_path, D1, ["id", column]))
    with pytest.raises(DataError, match="empty column list"):
        list(data.read_day(tmp_path, D1, []))
    tables = list(data.read_day(tmp_path, D1, ["id", "market_id"]))
    assert set(tables[0].column_names) == {"id", "market_id", "timestamp"}


def test_reader_projects_columns_row_group_by_row_group(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_day(tmp_path, D1, [{} for _ in range(10)], group=3)
    calls: list[Any] = []
    original = pq.ParquetFile.read_row_group

    def spy(self: pq.ParquetFile, i: int, columns: Any = None, *args: Any, **kwargs: Any) -> pa.Table:
        calls.append((i, columns))
        return original(self, i, columns, *args, **kwargs)

    monkeypatch.setattr(pq.ParquetFile, "read_row_group", spy)
    tables = list(data.read_day(tmp_path, D1, ["id"]))
    assert [t.num_rows for t in tables] == [3, 3, 3, 1]
    assert [c[0] for c in calls] == [0, 1, 2, 3]
    assert all(c[1] is not None and not set(c[1]) & set(data.PRICE_COLUMNS) for c in calls)
    assert all(set(c[1]) == {"id", "timestamp"} for c in calls)


def test_a_late_row_stops_the_read_and_names_file_and_count(tmp_path: Path) -> None:
    late_ts = data.NOTHING_FROM_MS + 123_456
    rows = [{} for _ in range(6)]
    rows[4]["timestamp"] = late_ts
    rows[5]["timestamp"] = late_ts + 1
    write_day(tmp_path, dt.date(2026, 6, 30), rows, group=2)
    with pytest.raises(DataError) as info:
        list(data.read_day(tmp_path, dt.date(2026, 6, 30), ["id"]))
    text = str(info.value)
    assert "date=2026-06-30/trades.parquet" in text
    assert "2 row(s)" in text
    assert str(late_ts) not in text and str(late_ts + 1) not in text


def test_a_null_block_time_stops_the_read(tmp_path: Path) -> None:
    rows = [{}, {"timestamp": None}]
    write_day(tmp_path, D1, rows)
    with pytest.raises(DataError, match="null block time"):
        list(data.read_day(tmp_path, D1, ["id"]))


def test_a_missing_column_names_the_real_columns(tmp_path: Path) -> None:
    write_day(tmp_path, D1, [{}])
    with pytest.raises(DataError) as info:
        list(data.read_day(tmp_path, D1, ["id", "taker_fee_amount"]))
    text = str(info.value)
    assert "taker_fee_amount" in text
    assert "transaction_time" in text and "maker_fee" in text and "date=2025-01-20/trades.parquet" in text


def test_a_missing_day_file_is_an_error_for_the_reader(tmp_path: Path) -> None:
    with pytest.raises(DataError, match="missing"):
        list(data.read_day(tmp_path, D1, ["id"]))
    assert data.day_file_exists(tmp_path, D1) is False


def test_markets_file_is_hashed_and_perp_ids_are_exact(tmp_path: Path) -> None:
    entries = {1: ("BTC", "perp"), 2: ("X", "perpetual"), 3: ("BTC/USDC", "spot"), 4: ("AAPL", "perp")}
    path = write_markets(tmp_path / "m.json", entries)
    content, sha = data.read_markets(path)
    assert sha == hashlib.sha256(path.read_bytes()).hexdigest()
    assert data.perp_market_ids(content) == frozenset({1, 4})
    assert data.market_types(content)[2] == "perpetual"
    assert data.market_symbols(content)[1] == "BTC"
    dup = tmp_path / "dup.json"
    dup.write_text(json.dumps({"order_books": [{"market_id": 1}, {"market_id": 1}]}))
    with pytest.raises(DataError, match="twice"):
        data.market_types(data.read_markets(dup)[0])
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    with pytest.raises(DataError):
        data.read_markets(bad)


def test_print_filter_drops_by_reason_and_counts_market_types(tmp_path: Path, markets: dict[str, Any]) -> None:
    rows = [
        {},  # kept
        {"market_id": 2},  # kept
        {"market_id": 3},  # spot
        {"market_id": 99},  # unlisted
        {"market_id": None},  # null market
        {"trade_type": "liquidation"},
        {"trade_type": None},
        {"ask_account_id": 7, "bid_account_id": 7},  # equal
        {"bid_account_id": None},  # kept with a null account
        {"market_id": 3, "trade_type": "liquidation"},  # counted once, as market
    ]
    write_day(tmp_path, D1, rows)
    table = next(data.read_day(tmp_path, D1, list(data.PRINT_FILTER_COLUMNS)))
    types = data.market_types(markets)
    keep, counts = data.filter_prints(table, types, perp_only=True)
    assert keep.tolist() == [True, True, False, False, False, False, False, False, True, False]
    assert counts.as_dict() == {
        "rows_read": 10,
        "rows_by_market_type": {"null_market_id": 1, "perp": 6, "spot": 2, "unlisted": 1},
        "rows_dropped_market": 4,
        "rows_not_trade": 2,
        "rows_equal_accounts": 1,
        "rows_kept": 3,
        "rows_kept_with_null_account": 1,
    }
    keep_all, counts_all = data.filter_prints(table, types, perp_only=False)
    assert keep_all.sum() == 6
    assert counts_all.rows_dropped_market == 0
    keep_eq, counts_eq = data.filter_prints(table, types, perp_only=True, drop_equal_accounts=False)
    assert keep_eq.sum() == 4 and counts_eq.rows_equal_accounts == 0
    none_keep, none_counts = data.filter_prints(table.slice(0, 0), types)
    assert len(none_keep) == 0 and none_counts.rows_read == 0


def test_int_column_refuses_a_non_integer_column(tmp_path: Path) -> None:
    write_day(tmp_path, D1, [{}])
    table = next(data.read_day(tmp_path, D1, ["trade_type", "is_maker_ask"]))
    with pytest.raises(DataError, match="integer is needed"):
        data.int_column(table, "trade_type")
    with pytest.raises(DataError, match="boolean is needed"):
        data.bool_column(table, "timestamp")


def test_write_json_atomic_sorts_keys_and_returns_the_hash(tmp_path: Path) -> None:
    out = tmp_path / "sub" / "r.json"
    sha = data.write_json_atomic(out, {"b": 1, "a": {"d": 2, "c": 3}})
    assert out.read_text().index('"a"') < out.read_text().index('"b"')
    assert sha == hashlib.sha256(out.read_bytes()).hexdigest()
    assert [p.name for p in out.parent.iterdir()] == ["r.json"]
    with pytest.raises(ValueError):
        data.write_json_atomic(tmp_path / "nan.json", {"x": float("nan")})
    assert not (tmp_path / "nan.json").exists()
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".")] == []


def _fold_file(root: Path, day: dt.date, extra: bool = True) -> Path:
    path = root / "v1" / f"date={day.isoformat()}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    cols: dict[str, Any] = {
        "market_id": pa.array([1, 1], pa.int16()),
        "minute": pa.array([day_ms(day), day_ms(day) + 60_000], pa.int64()),
        "last_buy_px": pa.array([101, None], pa.int64()),
        "last_sell_px": pa.array([100, None], pa.int64()),
        "last_buy_ts": pa.array([day_ms(day) + 5, None], pa.int64()),
        "last_sell_ts": pa.array([day_ms(day) + 9, None], pa.int64()),
    }
    if extra:
        cols["ask_account_id"] = pa.array([5, 6], pa.int64())
        cols["taker_fee"] = pa.array([1, 2], pa.int64())
        cols["buy_usd"] = pa.array([1.0, 2.0])
    pq.write_table(pa.table(cols), path)
    return path


def _manifest(root: Path, days: list[dt.date], extra_lines: list[dict[str, Any]] | None = None) -> Path:
    lines = [
        {
            "date": d.isoformat(),
            "output_sha256": hashlib.sha256((root / "v1" / f"date={d}.parquet").read_bytes()).hexdigest(),
        }
        for d in days
    ]
    path = root / "manifest.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in [*lines, *(extra_lines or [])]) + "\n")
    return path


def test_fold_reader_checks_the_hash_and_reads_only_six_columns(tmp_path: Path) -> None:
    _fold_file(tmp_path, D1)
    manifest = data.read_fold_manifest(_manifest(tmp_path, [D1]))
    table = data.read_fold_day(tmp_path, manifest, D1)
    assert tuple(table.column_names) == data.FOLD_COLUMNS
    assert data.FOLD_COLUMNS == ("market_id", "minute", "last_buy_px", "last_sell_px", "last_buy_ts", "last_sell_ts")
    path = tmp_path / "v1" / f"date={D1.isoformat()}.parquet"
    path.write_bytes(path.read_bytes() + b"x")
    with pytest.raises(DataError, match="differs from its manifest line"):
        data.read_fold_day(tmp_path, manifest, D1)


def test_fold_reader_stops_on_missing_lines_files_and_columns(tmp_path: Path) -> None:
    _fold_file(tmp_path, D1)
    manifest = data.read_fold_manifest(_manifest(tmp_path, [D1]))
    with pytest.raises(DataError, match="no manifest line"):
        data.read_fold_day(tmp_path, manifest, D2)
    (tmp_path / "v1" / f"date={D1.isoformat()}.parquet").unlink()
    with pytest.raises(DataError, match="missing"):
        data.read_fold_day(tmp_path, manifest, D1)
    short = tmp_path / "v1" / f"date={D2.isoformat()}.parquet"
    pq.write_table(pa.table({"market_id": pa.array([1], pa.int16())}), short)
    manifest2 = data.read_fold_manifest(_manifest(tmp_path, [D2]))
    with pytest.raises(DataError, match="absent"):
        data.read_fold_day(tmp_path, manifest2, D2)
    with pytest.raises(DataError):
        data.read_fold_day(tmp_path, manifest2, dt.date(2026, 7, 1))


def test_fold_manifest_hashes_the_whole_file_and_drops_later_days(tmp_path: Path) -> None:
    _fold_file(tmp_path, D1)
    later = [{"date": "2026-07-01", "output_sha256": "00"}, {"date": "2026-10-31", "output_sha256": "11"}]
    path = _manifest(tmp_path, [D1], extra_lines=later)
    manifest = data.read_fold_manifest(path)
    assert manifest.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert set(manifest.entries) == {D1}
    path.write_text("not json\n")
    with pytest.raises(DataError, match="line 1"):
        data.read_fold_manifest(path)


def test_the_fold_reader_stops_on_a_time_after_the_cut_off(tmp_path: Path) -> None:
    path = tmp_path / "v1" / "date=2026-06-30.parquet"
    path.parent.mkdir(parents=True)
    pq.write_table(
        pa.table(
            {
                "market_id": pa.array([1], pa.int16()),
                "minute": pa.array([data.NOTHING_FROM_MS], pa.int64()),
                "last_buy_px": pa.array([1], pa.int64()),
                "last_sell_px": pa.array([1], pa.int64()),
                "last_buy_ts": pa.array([1], pa.int64()),
                "last_sell_ts": pa.array([1], pa.int64()),
            }
        ),
        path,
    )
    manifest = data.read_fold_manifest(_manifest(tmp_path, [dt.date(2026, 6, 30)]))
    with pytest.raises(DataError, match="at or after 2026-07-01"):
        data.read_fold_day(tmp_path, manifest, dt.date(2026, 6, 30))
