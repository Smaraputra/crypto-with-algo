"""Tests for horizon.zf1.data: date guards, the return-free reader, the print filter, markets and the fold reader."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import pytest

from horizon.zf1 import checks, data, run
from horizon.zf1.data import DataError, ReaderError
from tests.test_horizon_zf1_a0_support import field_argv, field_kwargs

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


def write_day(
    root: Path,
    day: dt.date,
    overrides: list[dict[str, Any]],
    group: int | None = None,
    schema: pa.Schema = SCHEMA,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"date={day.isoformat()}.trades.parquet"
    pq.write_table(pa.Table.from_pylist(make_rows(day, overrides), schema=schema), path, row_group_size=group)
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
        checks.check_accounts(tmp_path, [late], markets, **field_kwargs(tmp_path))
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
    base = str(data.archive_day_path(tmp_path, D1).resolve())
    assert all(base in p for p in opened)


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
    # pass 1 reads the block time column alone for the whole day, pass 2 reads the named columns plus the block time
    assert [c[0] for c in calls] == [0, 1, 2, 3, 0, 1, 2, 3]
    assert all(c[1] is not None and not set(c[1]) & set(data.PRICE_COLUMNS) for c in calls)
    assert [list(c[1]) for c in calls[:4]] == [["timestamp"]] * 4
    assert all(set(c[1]) == {"id", "timestamp"} for c in calls[4:])


def test_a_late_row_stops_the_read_and_names_file_and_count(tmp_path: Path) -> None:
    late_ts = data.NOTHING_FROM_MS + 123_456
    rows = [{} for _ in range(6)]
    rows[4]["timestamp"] = late_ts
    rows[5]["timestamp"] = late_ts + 1
    write_day(tmp_path, dt.date(2026, 6, 30), rows, group=2)
    with pytest.raises(DataError) as info:
        list(data.read_day(tmp_path, dt.date(2026, 6, 30), ["id"]))
    text = str(info.value)
    assert "date=2026-06-30.trades.parquet" in text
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
    assert "transaction_time" in text and "maker_fee" in text and "date=2025-01-20.trades.parquet" in text


def test_a_missing_day_file_is_an_error_for_the_reader(tmp_path: Path) -> None:
    with pytest.raises(DataError, match="missing"):
        list(data.read_day(tmp_path, D1, ["id"]))
    assert data.day_file_exists(tmp_path, D1) is False


def test_the_archive_day_path_and_name_are_flat_for_one_day(tmp_path: Path) -> None:
    assert data.archive_day_path(tmp_path, D1) == tmp_path / "date=2025-01-20.trades.parquet"
    assert data.archive_day_path(str(tmp_path), D1).parent == tmp_path
    assert data.archive_day_name(D1) == "date=2025-01-20.trades.parquet"


def test_resolve_day_file_finds_a_flat_file_and_never_looks_at_the_old_shape(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    written = write_day(root, D1, [{}])
    assert data.resolve_day_file(root, D1) == written.resolve()
    assert data.resolve_day_file(root, D2) is None
    old = root / f"date={D2.isoformat()}"
    old.mkdir()
    (old / "trades.parquet").write_bytes(written.read_bytes())
    assert data.resolve_day_file(root, D2) is None
    assert data.day_file_exists(root, D2) is False


def test_resolve_day_file_refuses_a_link_named_like_the_flat_file_that_points_to_another_file(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    write_day(root, D1, [{}])
    other = write_day(tmp_path / "other", D1, [{}])
    data.archive_day_path(root, D2).symlink_to(other)
    with pytest.raises(DataError, match="not a regular file at its own day name"):
        data.resolve_day_file(root, D2)


def test_resolve_metadata_file_refuses_a_day_name_and_its_dotted_siblings_and_accepts_the_other_files(
    tmp_path: Path,
) -> None:
    archive = tmp_path / "archive"
    archive.mkdir()
    refused = [
        archive / "date=2025-01-17.trades.parquet",
        archive / "date=2025-01-17.trades.parquet.bad",
        archive / "date=2025-01-17.trades.parquet.part",
    ]
    accepted = [archive / "markets.json", archive / "manifest.jsonl", archive / "c9_listing.tsv"]
    for p in (*refused, *accepted):
        p.write_bytes(b"x")
    for p in refused:
        with pytest.raises(DataError, match="is a day file or lies inside a day-file folder"):
            data.resolve_metadata_file(p, "x")
    link = tmp_path / "markets.json"
    link.symlink_to(refused[1])
    with pytest.raises(DataError, match="is a day file or lies inside a day-file folder"):
        data.resolve_metadata_file(link, "x")
    for p in accepted:
        assert data.resolve_metadata_file(p, "x") == p.resolve()


def test_check_copy_reads_a_flat_archive_and_names_its_manifest_in_the_flat_form(tmp_path: Path) -> None:
    days = [D1, D2, dt.date(2025, 1, 22)]
    lines = ["date\tbytes\tsha256"]
    for day in days:
        raw = write_day(tmp_path, day, [{}]).read_bytes()
        lines.append(f"{day.isoformat()}\t{len(raw)}\t{hashlib.sha256(raw).hexdigest()}")
    listing = tmp_path / "l.tsv"
    listing.write_text("\n".join(lines) + "\n")
    out = checks.check_copy(tmp_path, listing, days)
    assert out["ok"] is True and out["files"] == 3
    assert [m["name"] for m in out["manifest"]] == [f"date={day.isoformat()}.trades.parquet" for day in days]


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
        {"bid_account_id": None},  # dropped: a missing account id
        {"market_id": 3, "trade_type": "liquidation"},  # counted once, as market
    ]
    write_day(tmp_path, D1, rows)
    table = next(data.read_day(tmp_path, D1, list(data.PRINT_FILTER_COLUMNS)))
    types = data.market_types(markets)
    keep, counts = data.filter_prints(table, types, perp_only=True)
    assert keep.tolist() == [True, True, False, False, False, False, False, False, False, False]
    assert counts.as_dict() == {
        "rows_read": 10,
        "rows_by_market_type": {"null_market_id": 1, "perp": 6, "spot": 2, "unlisted": 1},
        "rows_dropped_market": 4,
        "rows_not_trade": 2,
        "rows_equal_accounts": 1,
        "rows_dropped_null_account": {"2025-01": 1},
        "rows_dropped_null_account_total": 1,
        "rows_dropped_zero_account": {},
        "rows_dropped_zero_account_total": 0,
        "rows_kept": 2,
    }
    keep_all, counts_all = data.filter_prints(table, types, perp_only=False)
    assert keep_all.sum() == 5
    assert counts_all.rows_dropped_market == 0
    keep_eq, counts_eq = data.filter_prints(table, types, perp_only=True, drop_equal_accounts=False)
    assert keep_eq.sum() == 4 and counts_eq.rows_equal_accounts == 0 and not counts_eq.rows_dropped_null_account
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


# ---------------------------------------------------------------- fee and clock column allow-lists (A1, B1)

NOT_FEE_COLUMNS = [
    "ask_account_id",
    "bid_account_id",
    "order_id",
    "ask_id",
    "bid_id",
    "id",
    "timestamp",
    "transaction_time",
    "created_at",
    "fee_paid_by_maker",
    "unknown_fee",
    "",
]


@pytest.mark.parametrize("name", NOT_FEE_COLUMNS)
def test_a_fee_column_outside_the_allow_list_is_refused_without_its_name(name: str) -> None:
    for role in ("maker", "taker"):
        with pytest.raises(DataError) as info:
            data.check_fee_column(name, role)
        assert name not in str(info.value) or name == ""
    with pytest.raises(DataError):
        checks.Columns(maker_fee=name)
    with pytest.raises(DataError):
        checks.Columns(taker_fee=name)


def test_the_allow_list_pairs_each_role_with_its_own_column() -> None:
    assert data.check_fee_column("maker_fee", "maker") == "maker_fee"
    assert data.check_fee_column("taker_fee", "taker") == "taker_fee"
    with pytest.raises(DataError):
        data.check_fee_column("taker_fee", "maker")
    with pytest.raises(DataError):
        data.check_fee_column("maker_fee", "taker")
    assert checks.Columns().maker_fee == "maker_fee"
    assert data.check_clock_column("transaction_time") == "transaction_time"
    assert data.check_clock_column("timestamp") == "timestamp"
    for bad in ("ask_account_id", "id", "exec_time"):
        with pytest.raises(DataError):
            data.check_clock_column(bad)


@pytest.mark.parametrize("command", ["fees", "clock", "accounts"])
@pytest.mark.parametrize("flag", ["--maker-fee-column", "--taker-fee-column", "--clock-column"])
@pytest.mark.parametrize("name", ["ask_account_id", "bid_account_id", "order_id", "transaction_time_ns", "unknown"])
def test_the_cli_refuses_a_column_outside_the_allow_list_and_writes_no_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str, flag: str, name: str
) -> None:
    archive = tmp_path / "archive"
    write_day(archive, D1, [{}])
    markets = write_markets(tmp_path / "m.json", MARKETS)
    out = tmp_path / "rec" / "x.json"
    # the arguments that `accounts` requires come BEFORE the pair under test, so the pair still wins (and is refused)
    required = field_argv(tmp_path) if command == "accounts" else []
    code = run.main(
        [command, "--archive-root", str(archive), "--markets", str(markets), "--days", "2025-01-20:2025-01-20"]
        + required
        + [flag, name, "--out", str(out)]
    )
    captured = capsys.readouterr()
    assert code == 2 and captured.out == "" and name not in captured.err and "refused" in captured.err
    assert not out.exists() and not out.parent.exists()


# ---------------------------------------------------------------- paths resolve before they are checked (A2)


def _spy_on_opens(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    opened: list[str] = []
    original = pq.ParquetFile.__init__

    def spy(self: pq.ParquetFile, source: Any, *args: Any, **kwargs: Any) -> None:
        opened.append(str(source))
        original(self, source, *args, **kwargs)

    def no_hash(*_a: Any, **_k: Any) -> str:
        raise AssertionError("a refused file was hashed")

    monkeypatch.setattr(pq.ParquetFile, "__init__", spy)
    monkeypatch.setattr(data, "_hash_stream", no_hash)
    return opened


def test_a_symlink_to_a_later_day_is_refused_before_it_is_opened_or_hashed(
    tmp_path: Path, markets: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "archive"
    target = write_day(tmp_path / "elsewhere", dt.date(2026, 7, 1), [{}])
    root.mkdir(parents=True)
    data.archive_day_path(root, D2).symlink_to(target)
    opened = _spy_on_opens(monkeypatch)
    for call in (
        lambda: checks.check_schema(root, [D2]),
        lambda: checks.check_fees(root, [D2], markets),
        lambda: list(data.read_day(root, D2, ["id"])),
        lambda: data.open_day_file(root, D2),
    ):
        with pytest.raises(DataError, match="not a regular file at its own day name"):
            call()
    listing = tmp_path / "l.tsv"
    listing.write_text("date\tbytes\n2025-01-21\t1\n")
    with pytest.raises(DataError, match="not a regular file at its own day name"):
        checks.check_copy(root, listing, [D2])
    assert opened == []


def test_a_symlink_named_like_an_early_day_but_pointing_elsewhere_is_refused(
    tmp_path: Path, markets: dict[str, Any]
) -> None:
    root = tmp_path / "archive"
    write_day(root, D1, [{}])
    elsewhere = write_day(tmp_path / "other", D1, [{}])
    # a link to another day inside the root, a link to a same-named file outside the root, a link to a folder
    data.archive_day_path(root, D2).symlink_to(data.archive_day_path(root, D1))
    with pytest.raises(DataError, match="own day name"):
        checks.check_fees(root, [D2], markets)
    d3 = dt.date(2025, 1, 22)
    data.archive_day_path(root, d3).symlink_to(elsewhere)
    with pytest.raises(DataError, match="own day name"):
        checks.check_fees(root, [d3], markets)
    d4 = dt.date(2025, 1, 23)
    (root / "somedir").mkdir()
    data.archive_day_path(root, d4).symlink_to(root / "somedir", target_is_directory=True)
    with pytest.raises(DataError, match="own day name"):
        checks.check_fees(root, [d4], markets)
    d5 = dt.date(2025, 1, 24)
    data.archive_day_path(root, d5).symlink_to(root / "nothing.parquet")
    with pytest.raises(DataError, match="cannot be resolved"):
        checks.check_fees(root, [d5], markets)


def test_a_root_that_is_itself_a_link_to_the_real_folder_still_reads(tmp_path: Path, markets: dict[str, Any]) -> None:
    write_day(tmp_path / "real", D1, [{}, {}])
    (tmp_path / "link").symlink_to(tmp_path / "real", target_is_directory=True)
    out = checks.check_fees(tmp_path / "link", [D1], markets)
    assert out["days_read"] == 1 and out["perp_prints"] == 2


def test_metadata_files_refuse_a_day_file_even_through_a_link(tmp_path: Path) -> None:
    day_file = write_day(tmp_path / "archive", D1, [{}])
    fold = _fold_file(tmp_path / "fold", D1)
    manifest = _manifest(tmp_path / "fold", [D1])
    for read in (
        data.read_markets,
        data.read_fold_manifest,
        checks.read_listing,
        data.sha256_file,
    ):
        for bad in (day_file, fold):
            with pytest.raises(DataError, match="day file or lies inside a day-file folder"):
                read(bad)
    link = tmp_path / "markets.json"
    link.symlink_to(day_file)
    with pytest.raises(DataError, match="day file or lies inside a day-file folder"):
        data.read_markets(link)
    hidden_folder = tmp_path / "archive" / f"date={D1.isoformat()}"
    hidden_folder.mkdir()
    hidden = hidden_folder / "markets.json"
    hidden.write_text(json.dumps({"order_books": []}))
    with pytest.raises(DataError, match="day file or lies inside a day-file folder"):
        data.read_markets(hidden)
    assert data.read_fold_manifest(manifest).entries
    assert data.sha256_file(manifest) == hashlib.sha256(manifest.read_bytes()).hexdigest()


def test_the_cli_refuses_a_day_file_as_manifest_markets_or_listing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    archive = tmp_path / "archive"
    day_file = write_day(archive, D1, [{}])
    markets = write_markets(tmp_path / "m.json", MARKETS)
    _fold_file(tmp_path / "fold", D1)
    manifest = _manifest(tmp_path / "fold", [D1])
    pinned = hashlib.sha256(manifest.read_bytes()).hexdigest()
    out = tmp_path / "rec" / "x.json"
    base = ["--days", "2025-01-20:2025-01-20", "--out", str(out)]
    cases = [
        ["copy", "--archive-root", str(archive), "--listing", str(day_file), *base],
        ["fees", "--archive-root", str(archive), "--markets", str(day_file), *base],
        [
            "spread", "--fold-root", str(tmp_path), "--manifest", str(day_file), "--manifest-sha256", "0" * 64,
            "--markets", str(markets), "--span-first", "2025-01-20", "--excluded-months", "NONE", *base,
        ],
        [
            "spread", "--fold-root", str(tmp_path / "fold"), "--manifest", str(manifest), "--manifest-sha256", pinned,
            "--markets", str(day_file), "--span-first", "2025-01-20", "--excluded-months", "NONE", *base,
        ],
    ]  # fmt: skip
    for argv in cases:
        code = run.main(argv)
        captured = capsys.readouterr()
        assert code == 2 and captured.out == "" and "day file or lies inside" in captured.err, argv
        assert not out.exists()


@pytest.mark.parametrize(
    ("span_first", "needle"), [("2026-07-06", "after the hard last day"), ("2025-01-13", "before")]
)
def test_span_first_goes_through_the_date_guard(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], span_first: str, needle: str
) -> None:
    out = tmp_path / "x.json"
    with pytest.raises(DataError, match=needle):
        data.parse_day(span_first)
    code = run.main(
        [
            "spread", "--fold-root", str(tmp_path), "--manifest", str(tmp_path / "m.jsonl"),
            "--manifest-sha256", "0" * 64, "--markets", str(tmp_path / "k.json"), "--span-first", span_first,
            "--days", "2025-01-20:2025-01-26", "--out", str(out), "--excluded-months", "NONE",
        ]
    )  # fmt: skip
    captured = capsys.readouterr()
    assert code == 2 and needle in captured.err and not out.exists()


# ---------------------------------------------------------------- a day is read whole before any of it is used (A3, P3)


def test_a_late_row_in_the_last_group_yields_nothing_at_all(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    day = dt.date(2026, 6, 30)
    rows: list[dict[str, Any]] = [{} for _ in range(6)]
    rows[5]["timestamp"] = data.NOTHING_FROM_MS + 1
    write_day(tmp_path, day, rows, group=2)
    reads: list[Any] = []
    original = pq.ParquetFile.read_row_group

    def spy(self: pq.ParquetFile, i: int, columns: Any = None, *args: Any, **kwargs: Any) -> pa.Table:
        reads.append(list(columns))
        return original(self, i, columns, *args, **kwargs)

    monkeypatch.setattr(pq.ParquetFile, "read_row_group", spy)
    reader = data.read_day(tmp_path, day, ["id"])
    with pytest.raises(DataError, match="1 row.s. with a block time at or after 2026-07-01"):
        next(reader)
    assert reads == [["timestamp"]] * 3


@pytest.mark.parametrize("scale", [1_000, 1_000_000])
def test_a_block_time_in_seconds_or_below_the_floor_is_refused(tmp_path: Path, scale: int) -> None:
    rows = [{"timestamp": data.day_bounds_ms(D1)[0] // scale + i} for i in range(3)]
    write_day(tmp_path, D1, rows)
    with pytest.raises(DataError, match="3 row.s. with a block time before 2025-01-17"):
        next(data.read_day(tmp_path, D1, ["id"]))


def test_a_row_outside_the_files_own_utc_day_is_refused_and_the_edges_are_read(tmp_path: Path) -> None:
    start, end = data.day_bounds_ms(D1)
    write_day(tmp_path, D1, [{"timestamp": start}, {"timestamp": end - 1}])
    assert sum(t.num_rows for t in data.read_day(tmp_path, D1, ["id"])) == 2
    # the first millisecond after D1 is a row of D2's day, so it is refused inside the file of D1
    write_day(tmp_path, D2, [{"timestamp": end - 1}])
    with pytest.raises(DataError, match="outside the file's own UTC day"):
        list(data.read_day(tmp_path, D2, ["id"]))
    day = dt.date(2025, 1, 31)
    month_end = data.day_bounds_ms(day)[1]
    write_day(tmp_path, day, [{}, {"timestamp": month_end}])  # 2025-02-01 00:00:00.000 inside the file of 01-31
    with pytest.raises(DataError, match="1 row.s. with a block time outside the file's own UTC day"):
        list(data.read_day(tmp_path, day, ["id"]))


def test_one_month_definition_in_every_check(tmp_path: Path, markets: dict[str, Any]) -> None:
    jan31, feb1 = dt.date(2025, 1, 31), dt.date(2025, 2, 1)
    write_day(tmp_path, jan31, [{"maker_fee": 0}, {"maker_fee": 2}, {"ask_account_id": 5}])
    write_day(tmp_path, feb1, [{"maker_fee": 0}, {"maker_fee": 2}])
    fees = checks.check_fees(tmp_path, [jan31, feb1], markets)
    assert set(fees["c2_fee_values"]["by_month"]) == {"2025-01", "2025-02"}
    assert set(fees["c3_stability"]["maker"]["by_month"]) == {"2025-01", "2025-02"}
    assert fees["c3_stability"]["maker"]["by_month"]["2025-02"]["fills"] == 2
    assert fees["c2_fee_values"]["by_month"]["2025-02"]["maker"]["rows"] == 2
    assert set(checks.check_clock(tmp_path, [jan31, feb1], markets)["by_month"]) == {"2025-01", "2025-02"}
    accounts = checks.check_accounts(tmp_path, [jan31, feb1], markets, **field_kwargs(tmp_path))
    assert set(accounts["by_month"]) == {"2025-01", "2025-02"}


# ---------------------------------------------------------------- missing account ids drop the row (A4)


def test_a_missing_account_id_drops_the_row_and_is_counted_per_month(tmp_path: Path, markets: dict[str, Any]) -> None:
    jan31, feb1 = dt.date(2025, 1, 31), dt.date(2025, 2, 1)
    write_day(
        tmp_path,
        jan31,
        [{"ask_account_id": None}, {"bid_account_id": None}, {"ask_account_id": None, "bid_account_id": None}, {}],
    )
    write_day(tmp_path, feb1, [{"ask_account_id": None}, {}, {}])
    types = data.market_types(markets)
    table = next(data.read_day(tmp_path, jan31, list(data.PRINT_FILTER_COLUMNS)))
    keep, counts = data.filter_prints(table, types)
    assert keep.tolist() == [False, False, False, True]
    assert counts.rows_dropped_null_account == {"2025-01": 3} and counts.rows_kept == 1
    assert counts.rows_equal_accounts == 0
    out = checks.check_fees(tmp_path, [jan31, feb1], markets)
    assert out["print_filter"]["rows_dropped_null_account"] == {"2025-01": 3, "2025-02": 1}
    assert out["print_filter"]["rows_dropped_null_account_total"] == 4
    assert out["print_filter"]["rows_kept"] == 3 and "rows_kept_with_null_account" not in out["print_filter"]
    assert out["perp_prints"] == 3
    clock = checks.check_clock(tmp_path, [jan31, feb1], markets)
    assert clock["by_month"]["2025-01"]["prints"] == 1 and clock["by_month"]["2025-02"]["prints"] == 2
    accounts = checks.check_accounts(tmp_path, [jan31, feb1], markets, **field_kwargs(tmp_path))
    assert accounts["by_month"]["2025-01"]["rows_dropped_null_account"] == 3
    assert accounts["by_month"]["2025-02"]["rows_dropped_null_account"] == 1
    assert accounts["by_month"]["2025-01"]["ask_account_id"]["null_share"] == pytest.approx(2 / 4)


# ---------------------------------------------------------------- no id-bearing Arrow error (P1)

SECRET = "123456789012"


def _fees_argv(tmp_path: Path) -> tuple[list[str], Path]:
    archive = tmp_path / "archive"
    write_day(archive, D1, [{}])
    markets = write_markets(tmp_path / "m.json", MARKETS)
    out = tmp_path / "rec" / "x.json"
    return [
        "fees",
        "--archive-root",
        str(archive),
        "--markets",
        str(markets),
        "--days",
        "2025-01-20:2025-01-20",
        "--out",
        str(out),
    ], out


def test_an_arrow_error_that_carries_a_value_never_reaches_the_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    argv, out = _fees_argv(tmp_path)

    def boom_read(self: pq.ParquetFile, i: int, columns: Any = None, *args: Any, **kwargs: Any) -> pa.Table:
        raise pa.ArrowInvalid(f"Integer value {SECRET} not in range: 0 to 9223372036854775807")

    monkeypatch.setattr(pq.ParquetFile, "read_row_group", boom_read)
    code = run.main(argv)
    captured = capsys.readouterr()
    assert code == 2 and SECRET not in captured.out + captured.err and not out.exists()
    assert "ArrowInvalid" in captured.err and "date=2025-01-20" in captured.err and "timestamp" in captured.err
    monkeypatch.undo()

    def boom_equal(*_a: Any, **_k: Any) -> Any:
        raise pa.ArrowInvalid(f"Integer value {SECRET} not in range: 0 to 9223372036854775807")

    monkeypatch.setattr(pc, "equal", boom_equal)
    for command in ("fees", "clock", "accounts"):
        argv[0] = command
        code = run.main([*argv, *field_argv(tmp_path)] if command == "accounts" else argv)
        captured = capsys.readouterr()
        assert code == 2 and SECRET not in captured.out + captured.err and not out.exists()
        assert "ArrowInvalid" in captured.err and "date=2025-01-20" in captured.err
    monkeypatch.undo()


def test_a_reader_error_hides_the_chained_message_and_main_prints_value_errors_by_class(
    tmp_path: Path, markets: dict[str, Any], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    write_day(tmp_path, D1, [{}])

    def boom_equal(*_a: Any, **_k: Any) -> Any:
        raise pa.ArrowInvalid(f"Integer value {SECRET} not in range")

    monkeypatch.setattr(pc, "equal", boom_equal)
    with pytest.raises(ReaderError) as info:
        checks.check_fees(tmp_path, [D1], markets)
    assert SECRET not in str(info.value) and info.value.__cause__ is None and info.value.__suppress_context__
    monkeypatch.undo()

    def boom_run(_argv: Any) -> int:
        raise ValueError(f"bad value {SECRET}")

    monkeypatch.setattr(run, "run", boom_run)
    assert run.main([]) == 2
    captured = capsys.readouterr()
    assert captured.err == "horizon-zf1: ValueError\n" and SECRET not in captured.err


def test_a_real_unsigned_64_bit_id_above_the_signed_range_gives_no_value_in_any_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    big = 2**63 + 98_765
    mixed = pa.schema([pa.field(f.name, pa.uint64()) if f.name == "ask_account_id" else f for f in SCHEMA])
    archive = tmp_path / "archive"
    write_day(archive, D1, [{"ask_account_id": big}], schema=mixed)
    markets = write_markets(tmp_path / "m.json", MARKETS)
    out = tmp_path / "x.json"
    for command in ("fees", "clock", "accounts"):
        required = field_argv(tmp_path) if command == "accounts" else []
        code = run.main(
            [command, "--archive-root", str(archive), "--markets", str(markets), "--days", "2025-01-20:2025-01-20"]
            + required
            + ["--out", str(out)]
        )
        captured = capsys.readouterr()
        assert code == 2 and str(big) not in captured.out + captured.err and not out.exists(), command
        assert "ArrowInvalid" in captured.err or "signed 64-bit" in captured.err
    both = pa.schema([pa.field(f.name, pa.uint64()) if f.name.endswith("account_id") else f for f in SCHEMA])
    write_day(archive, D2, [{"ask_account_id": big, "bid_account_id": big + 1}], schema=both)
    table = next(data.read_day(archive, D2, ["ask_account_id", "bid_account_id"]))
    with pytest.raises(DataError, match="signed 64-bit range") as info:
        data.int_column(table, "ask_account_id", "label")
    assert str(big) not in str(info.value)
