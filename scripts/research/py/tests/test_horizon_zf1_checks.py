"""Tests for horizon.zf1.checks on small synthetic Parquet day files (no real data)."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from horizon.zf1 import checks, data
from horizon.zf1.data import DataError

D1 = dt.date(2025, 1, 20)
D2 = dt.date(2025, 1, 21)
D3 = dt.date(2025, 1, 22)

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
MARKETS = {1: ("BTC", "perp"), 2: ("ETH", "perp"), 3: ("BTC/USDC", "spot")}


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
    folder = root / f"date={day.isoformat()}"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "trades.parquet"
    rows = make_rows(day, overrides)
    for row in rows:
        for name in list(row):
            if name not in schema.names:
                del row[name]
        for name in schema.names:
            row.setdefault(name, None)
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), path, row_group_size=group)
    return path


@pytest.fixture
def markets(tmp_path: Path) -> dict[str, Any]:
    path = tmp_path / "markets.json"
    path.write_text(
        json.dumps({"order_books": [{"market_id": i, "symbol": s, "market_type": t} for i, (s, t) in MARKETS.items()]})
    )
    return data.read_markets(path)[0]


def walk_keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in walk_keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in walk_keys(v)}
    return set()


# ---------------------------------------------------------------- helpers


def test_value_keys_and_codes() -> None:
    assert checks.value_key(None) is None
    assert checks.value_key(2) == "2"
    assert checks.value_key(2.0) == "2"
    assert checks.value_key(0.0002) == "0.0002"
    assert checks.value_key(Decimal("0.0200")) == "0.02"
    assert checks.value_key(Decimal("100")) == "100"
    assert checks.value_key("abc") == "abc"
    reg = checks.ValueCodes(cap=2)
    col = pa.chunked_array([pa.array([None, 0, 3, 5, 0, 7], pa.int64())])
    codes = reg.codes_for(col).tolist()
    assert codes[0] == checks.NULL_CODE
    assert codes[1] == codes[4] and reg.label(codes[1]) == "0"
    assert codes[3] == checks.OTHER_CODE and codes[5] == checks.OTHER_CODE
    assert reg.positive == {codes[2]}
    assert checks.month_label(int(checks.month_codes(np.array([day_ms(D1)]))[0])) == "2025-01"


# ---------------------------------------------------------------- C1


def test_schema_check_reports_names_types_rows_and_null_counts_only(tmp_path: Path) -> None:
    write_day(
        tmp_path,
        D1,
        [{"maker_fee": 987654321}, {"maker_fee": 123456789, "taker_fee": None}, {"taker_fee": None}],
        group=2,
    )
    wider = pa.schema([*SCHEMA, ("liq_flag", pa.bool_())])
    write_day(tmp_path, D2, [{}, {}], schema=wider)
    write_day(tmp_path, D3, [{}, {}], schema=wider)
    out = checks.check_schema(tmp_path, [D1, D2, D3, dt.date(2025, 1, 23)])
    assert out["days_missing"] == ["2025-01-23"]
    assert [d["date"] for d in out["days"]] == ["2025-01-20", "2025-01-21", "2025-01-22"]
    first = out["days"][0]
    assert first["rows"] == 3 and first["row_groups"] == 2
    assert first["null_counts"]["taker_fee"] == 2
    assert first["null_counts"]["maker_fee"] == 0
    assert out["days"][1]["null_counts"]["liq_flag"] == 2
    assert out["first_day_by_column"]["maker_fee"] == "2025-01-20"
    assert out["first_day_by_column"]["liq_flag"] == "2025-01-21"
    assert out["schema_change_days"] == ["2025-01-21"]
    assert len(out["schemas"]) == 2
    assert {"name": "maker_fee", "type": "int64"} in out["schemas"][0]
    text = json.dumps(out)
    for value in ("987654321", "123456789"):
        assert value not in text
    names = {f.name for f in wider}
    allowed = {
        "schemas", "days", "first_day_by_column", "schema_change_days", "days_missing",
        "name", "type", "date", "rows", "row_groups", "schema_id", "null_counts",
    } | names  # fmt: skip
    assert walk_keys(out) <= allowed
    for banned in ("min", "max", "min_value", "max_value", "statistics", "stats"):
        assert banned not in walk_keys(out)


def test_schema_check_with_no_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(DataError, match="no day file"):
        checks.check_schema(tmp_path, [D1])


# ---------------------------------------------------------------- C2 and C3


def test_fee_values_keep_null_and_zero_apart_and_find_the_first_positive_day(
    tmp_path: Path, markets: dict[str, Any]
) -> None:
    write_day(
        tmp_path,
        D1,
        [
            {"maker_fee": None, "taker_fee": None},
            {"maker_fee": 0, "taker_fee": 0},
            {"maker_fee": 0, "taker_fee": None},
            {"market_id": 3, "maker_fee": 5, "taker_fee": 5},
            {"trade_type": "liquidation", "maker_fee": 9, "taker_fee": 9},
        ],
    )
    write_day(
        tmp_path,
        D2,
        [
            {"maker_fee": 3, "taker_fee": 2},
            {"market_id": 2, "maker_fee": 0, "taker_fee": 2},
            {"ask_account_id": 7, "bid_account_id": 7, "maker_fee": 7, "taker_fee": 7},
        ],
    )
    out = checks.check_fees(tmp_path, [D1, D2], markets)
    fees = out["c2_fee_values"]
    month = fees["by_month"]["2025-01"]
    assert month["maker"] == {"rows": 6, "null": 1, "other_distinct_values": 0, "values": {"0": 3, "3": 1, "5": 1}}
    assert month["taker"]["null"] == 2 and month["taker"]["values"] == {"0": 1, "2": 2, "5": 1}
    perp = fees["by_month_perp"]["2025-01"]["maker"]
    assert perp["rows"] == 5 and perp["values"] == {"0": 3, "3": 1} and perp["null"] == 1
    assert fees["by_market_type"]["spot"]["maker"]["values"] == {"5": 1}
    assert fees["by_market_type"]["perp"]["maker"]["rows"] == 5
    assert fees["by_market_id"]["1"]["market_type"] == "perp"
    assert fees["by_market_id"]["3"]["taker"]["values"] == {"5": 1}
    assert out["c2_first_positive_day"]["all_prints"] == {"maker": "2025-01-20", "taker": "2025-01-20"}
    assert out["c2_first_positive_day"]["perp_prints"] == {"maker": "2025-01-21", "taker": "2025-01-21"}
    assert out["print_filter"]["rows_not_trade"] == 1
    assert out["print_filter"]["rows_equal_accounts"] == 1
    assert out["c2_fee_columns"] == {"maker": "maker_fee", "taker": "taker_fee"}


def test_class_stability_counts_accounts_that_switch_value(tmp_path: Path, markets: dict[str, Any]) -> None:
    def maker(acct: int, fee: int) -> dict[str, Any]:
        return {"ask_account_id": acct, "maker_fee": fee}

    write_day(tmp_path, D1, [maker(5001, 0), maker(5001, 0), maker(5001, 2), maker(5002, 0), maker(5002, 0)])
    write_day(tmp_path, D2, [maker(5001, 2), maker(5001, 0), maker(5002, 3)], group=2)
    out = checks.check_fees(tmp_path, [D1, D2], markets)
    maker_stab = out["c3_stability"]["maker"]
    assert maker_stab["fills"] == 8
    assert maker_stab["account_market_days"] == 4
    assert maker_stab["account_market_days_with_more_than_one_value"] == 2
    assert maker_stab["fills_in_such_days"] == 5
    assert maker_stab["share_of_fills_in_such_days"] == pytest.approx(5 / 8)
    assert maker_stab["by_month"]["2025-01"]["fills"] == 8
    assert maker_stab["accounts"] == 2
    assert maker_stab["total_value_changes"] == 3
    buckets = maker_stab["accounts_by_value_changes"]
    assert buckets["1"] == 1 and buckets["2"] == 1 and buckets["0"] == 0
    taker_stab = out["c3_stability"]["taker"]
    assert taker_stab["account_market_days_with_more_than_one_value"] == 0
    assert taker_stab["accounts_by_value_changes"]["0"] == taker_stab["accounts"] == 5
    assert "5001" not in json.dumps(out) and "5002" not in json.dumps(out)


def test_fee_check_fails_with_the_real_column_names_when_a_fee_column_is_absent(
    tmp_path: Path, markets: dict[str, Any]
) -> None:
    write_day(tmp_path, D1, [{}])
    with pytest.raises(DataError) as info:
        checks.check_fees(tmp_path, [D1], markets, checks.Columns(maker_fee="fee_paid_by_maker"))
    assert "fee_paid_by_maker" in str(info.value) and "transaction_time" in str(info.value)
    with pytest.raises(DataError, match="absent"):
        checks.check_clock(tmp_path, [D1], markets, checks.Columns(clock="exec_time"))


# ---------------------------------------------------------------- C4 and C6


def test_clock_check_guesses_the_unit_and_finds_the_order_disagreement(tmp_path: Path, markets: dict[str, Any]) -> None:
    base = [day_ms(D1) + 1000 * (i + 1) for i in range(8)]
    tt = [base[0] * 1000 + 10_000, base[1] * 1000 + 20_000, base[2] * 1000 + 30_000]
    tt.append(tt[2] - 1)  # row 4: its clock is below row 3's, against id order
    tt.append(base[4] * 1000 + 50_000)
    tt.append(base[5] * 1000 - 5_000)  # before the block time
    rows: list[dict[str, Any]] = [{"transaction_time": v} for v in tt]
    rows.append({"market_id": 2, "transaction_time": None})
    rows.append({"market_id": 2, "transaction_time": 0})
    write_day(tmp_path, D1, rows, group=3)
    out = checks.check_clock(tmp_path, [D1], markets)
    month = out["by_month"]["2025-01"]
    assert month["prints"] == 8
    assert month["clock"]["null"] == 1 and month["clock"]["zero"] == 1
    assert month["clock"]["null_share"] == 0.125 and month["clock"]["zero_share"] == 0.125
    assert month["unit"]["guess"] == "us"
    assert month["unit"]["ratio_to_timestamp_log10_rounded_counts"] == {"3": 6}
    assert month["unit"]["modal_share_of_ratio_exponent"] == 1.0
    diff = month["clock_minus_timestamp_ms"]
    assert diff["n"] == 6 and diff["share_below_zero"] == pytest.approx(2 / 6)
    assert -971 <= diff["quantiles"]["0.001"] <= -970
    assert 10 <= diff["quantiles"]["0.5"] <= 21
    assert month["order"] == {"adjacent_pairs": 5, "clock_decreases_with_id": 1, "share": 0.2}


@pytest.mark.parametrize(("factor", "unit"), [(1, "ms"), (1_000, "us"), (1_000_000, "ns")])
def test_clock_unit_guess_for_each_unit(tmp_path: Path, markets: dict[str, Any], factor: int, unit: str) -> None:
    rows = [{"transaction_time": (day_ms(D1) + 1000 * (i + 1) + 7) * factor} for i in range(4)]
    write_day(tmp_path, D1, rows)
    month = checks.check_clock(tmp_path, [D1], markets)["by_month"]["2025-01"]
    assert month["unit"]["guess"] == unit
    assert month["clock_minus_timestamp_ms"]["n"] == 4
    assert month["clock_minus_timestamp_ms"]["share_below_zero"] == 0.0
    assert month["order"]["clock_decreases_with_id"] == 0


def test_taker_order_split_over_two_clock_values(tmp_path: Path, markets: dict[str, Any]) -> None:
    t = day_ms(D1) * 1000
    rows = [
        {"bid_id": 900, "transaction_time": t + 1_000},
        {"bid_id": 900, "transaction_time": t + 1_000},
        {"bid_id": 901, "transaction_time": t + 2_000},
        {"bid_id": 901, "transaction_time": t + 2_009},
        {"bid_id": 902, "transaction_time": t + 3_000},
        {"market_id": 2, "bid_id": 900, "transaction_time": t + 4_000},
        {"is_maker_ask": False, "ask_id": 903, "bid_id": None, "transaction_time": t + 5_000},
        {"bid_id": None, "transaction_time": t + 6_000},
    ]
    write_day(tmp_path, D1, rows)
    orders = checks.check_clock(tmp_path, [D1], markets)["by_month"]["2025-01"]["orders"]
    assert orders["taker_order_ids_per_market"] == 5
    assert orders["with_more_than_one_clock_value"] == 1
    assert orders["share_with_more_than_one_clock_value"] == pytest.approx(0.2)
    assert orders["prints_in_such_orders"] == 2
    assert orders["taker_order_id_null_rows"] == 1
    assert orders["bid_id_null_share"] == 0.25
    assert orders["ask_id_null_share"] == 0.0 and orders["ask_id_zero_share"] == 0.0


def test_clock_check_accepts_a_timestamp_typed_clock(tmp_path: Path, markets: dict[str, Any]) -> None:
    schema = pa.schema(
        [f if f.name != "transaction_time" else pa.field("transaction_time", pa.timestamp("us")) for f in SCHEMA]
    )
    rows = [{"transaction_time": (day_ms(D1) + 1000 * (i + 1) + 5) * 1000} for i in range(3)]
    write_day(tmp_path, D1, rows, schema=schema)
    month = checks.check_clock(tmp_path, [D1], markets)["by_month"]["2025-01"]
    assert month["unit"]["guess"] == "us" and month["clock_minus_timestamp_ms"]["n"] == 3


# ---------------------------------------------------------------- C7


def test_account_shares_and_no_account_id_in_the_output(tmp_path: Path, markets: dict[str, Any]) -> None:
    ask = 8_880_000_000
    bid = 9_990_000_000
    rows: list[dict[str, Any]] = []
    for i in range(6):
        rows.append({"ask_account_id": ask + 1, "bid_account_id": bid + 1 + i})
    for i in range(2):
        rows.append({"ask_account_id": ask + 2, "bid_account_id": bid + 7 + i})
    rows.append({"ask_account_id": ask + 3, "bid_account_id": bid + 9, "maker_fee": 2})
    rows.append({"ask_account_id": None, "bid_account_id": bid + 10})
    rows.append({"ask_account_id": ask + 4, "bid_account_id": 0})
    rows.append({"ask_account_id": 5, "bid_account_id": 5})
    write_day(tmp_path, D1, rows)
    out = checks.check_accounts(tmp_path, [D1], markets)
    month = out["by_month"]["2025-01"]
    assert month["perp_trade_rows"] == 12
    assert month["rows_with_equal_account_ids"] == 1
    assert month["ask_account_id"]["null_share"] == pytest.approx(1 / 12)
    assert month["ask_account_id"]["zero_share"] == 0.0
    assert month["bid_account_id"]["zero_share"] == pytest.approx(1 / 12)
    assert month["ask_account_id"]["most_repeated_value_share"] == 0.5
    assert month["bid_account_id"]["most_repeated_value_share"] == pytest.approx(1 / 12)
    maker = month["fee_value_concentration"]["maker"]
    assert maker["0"] == {
        "fills": 9,
        "accounts": 3,
        "largest_account_share": pytest.approx(6 / 9),
        "top_ten_accounts_share": 1.0,
    }
    assert maker["2"]["fills"] == 1 and maker["2"]["largest_account_share"] == 1.0
    taker = month["fee_value_concentration"]["taker"]["0"]
    assert taker["fills"] == 10 and taker["accounts"] == 10
    assert taker["largest_account_share"] == pytest.approx(0.1) and taker["top_ten_accounts_share"] == pytest.approx(
        1.0
    )
    text = json.dumps(out)
    for fixture_id in [*(ask + k for k in range(1, 5)), *(bid + k for k in range(1, 11))]:
        assert str(fixture_id) not in text
    assert out["print_filter"]["rows_equal_accounts"] == 0


def test_account_shares_keep_null_fee_apart(tmp_path: Path, markets: dict[str, Any]) -> None:
    write_day(tmp_path, D1, [{"maker_fee": None}, {"maker_fee": None}, {"maker_fee": 0}])
    maker = checks.check_accounts(tmp_path, [D1], markets)["by_month"]["2025-01"]["fee_value_concentration"]["maker"]
    assert maker["(null)"]["fills"] == 2 and maker["0"]["fills"] == 1


# ---------------------------------------------------------------- one pass, no price columns


def test_the_checks_never_ask_for_a_price_column(
    tmp_path: Path, markets: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    write_day(tmp_path, D1, [{}, {}, {}], group=2)
    write_day(tmp_path, D2, [{}])
    calls: list[Any] = []
    original = pq.ParquetFile.read_row_group

    def spy(self: pq.ParquetFile, i: int, columns: Any = None, *args: Any, **kwargs: Any) -> pa.Table:
        calls.append(columns)
        return original(self, i, columns, *args, **kwargs)

    monkeypatch.setattr(pq.ParquetFile, "read_row_group", spy)
    days = [D1, D2]
    checks.check_fees(tmp_path, days, markets)
    checks.check_clock(tmp_path, days, markets)
    checks.check_accounts(tmp_path, days, markets)
    assert calls
    assert all(c is not None and not set(c) & set(data.PRICE_COLUMNS) for c in calls)


def test_the_pass_lists_missing_days_and_rejects_an_empty_range(tmp_path: Path, markets: dict[str, Any]) -> None:
    write_day(tmp_path, D2, [{}])
    out = checks.check_fees(tmp_path, [D1, D2, D3], markets)
    assert out["days_missing"] == ["2025-01-20", "2025-01-22"]
    assert out["days_read"] == 1 and out["first_day_read"] == out["last_day_read"] == "2025-01-21"
    with pytest.raises(DataError, match="no day file"):
        checks.check_accounts(tmp_path, [D1], markets)


# ---------------------------------------------------------------- C9


def _listing(path: Path, rows: list[tuple[str, int, str | None]], header: str = "date\tbytes\tsha256") -> Path:
    lines = [header]
    for name, size, sha in rows:
        lines.append(f"{name}\t{size}\t{sha}" if sha is not None else f"{name}\t{size}")
    path.write_text("\n".join(lines) + "\n")
    return path


def _row(root: Path, day: dt.date) -> tuple[str, int, str]:
    p = root / f"date={day.isoformat()}" / "trades.parquet"
    return day.isoformat(), p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest()


def test_copy_matches_the_listing_and_writes_the_manifest(tmp_path: Path) -> None:
    write_day(tmp_path, D1, [{}])
    write_day(tmp_path, D2, [{}, {}])
    listing = _listing(tmp_path / "l.tsv", [_row(tmp_path, D1), _row(tmp_path, D2), ("2026-08-01", 5, "ab")])
    out = checks.check_copy(tmp_path, listing, [D1, D2])
    assert out["ok"] is True and out["files"] == 2
    assert out["listing_rows_outside_span"] == 1 and out["listing_rows_in_range"] == 2
    names = [m["name"] for m in out["manifest"]]
    assert names == ["date=2025-01-20/trades.parquet", "date=2025-01-21/trades.parquet"]
    assert out["manifest"][0]["sha256"] == _row(tmp_path, D1)[2]
    assert out["total_bytes"] == sum(m["bytes"] for m in out["manifest"])


def test_copy_lists_a_missing_day_an_extra_day_and_a_changed_byte(tmp_path: Path) -> None:
    write_day(tmp_path, D1, [{}])
    write_day(tmp_path, D2, [{}])
    write_day(tmp_path, D3, [{}])
    rows = [_row(tmp_path, D1), _row(tmp_path, D2), ("2025-01-23", 100, "cd")]
    listing = _listing(tmp_path / "l.tsv", rows)
    # a changed byte with the same size, and an extra day
    victim = tmp_path / f"date={D1.isoformat()}" / "trades.parquet"
    raw = bytearray(victim.read_bytes())
    raw[len(raw) // 2] ^= 0xFF
    victim.write_bytes(bytes(raw))
    out = checks.check_copy(tmp_path, listing, [D1, D2, D3, dt.date(2025, 1, 23)])
    assert out["ok"] is False
    assert out["sha256_differ"] == ["2025-01-20"] and out["bytes_differ"] == []
    assert out["extra_in_copy"] == ["2025-01-22"]
    assert out["missing_in_copy"] == ["2025-01-23"]
    # a different size
    victim.write_bytes(victim.read_bytes() + b"x")
    out = checks.check_copy(tmp_path, listing, [D1, D2])
    assert [b["date"] for b in out["bytes_differ"]] == ["2025-01-20"]
    assert out["bytes_differ"][0]["copy_bytes"] == out["bytes_differ"][0]["listing_bytes"] + 1


def test_copy_reads_a_name_and_size_listing_without_a_hash_column(tmp_path: Path) -> None:
    write_day(tmp_path, D1, [{}])
    day, size, _sha = _row(tmp_path, D1)
    listing = tmp_path / "l.tsv"
    listing.write_text(f"name\tsize\nv1.1/lighter/core/mainnet/trades/date={day}/trades.parquet\t{size}\n")
    out = checks.check_copy(tmp_path, listing, [D1])
    assert out["ok"] is True and out["listing_has_sha256"] is False


def test_copy_needs_a_usable_listing_header(tmp_path: Path) -> None:
    write_day(tmp_path, D1, [{}])
    bad = tmp_path / "bad.tsv"
    bad.write_text("colour\tweight\nred\t1\n")
    with pytest.raises(DataError, match="needs a date or name column"):
        checks.check_copy(tmp_path, bad, [D1])
    with pytest.raises(DataError, match="missing"):
        checks.check_copy(tmp_path, tmp_path / "none.tsv", [D1])
