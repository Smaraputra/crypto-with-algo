"""Pins of the `fees` and `clock` records of horizon.zf1 stage A, taken before Part A0 changes any code (brief zf1-03).

A synthetic archive (built under `tmp_path`, no real data) covers every branch of the two records. The
`result` object of each record is serialised by the rule of `data.write_json_atomic` (sorted keys, indent 1, no NaN, one
trailing newline) and its sha256 is compared with a constant of this file. The constants are the string
FILL_FROM_SERVER_RED_RUN until the first run on the research server has printed the real digests, so that first run is
red by design.

Later steps of Part A0 add two keys to the `print_filter` object of the record (`rows_dropped_zero_account` and
`rows_dropped_zero_account_total`). The helper `drop_new_print_filter_keys` removes exactly those two keys before the
serialisation, so the same constants keep holding after that change. The fixture holds no account id equal to 0, so the
new counts would be empty anyway.

The two order id columns (`ask_id` and `bid_id`, not account ids) do carry one 0 each, to reach the zero share branch of
the clock record.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import itertools
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from horizon.zf1 import run

FEES_RESULT_SHA256 = "1bd97a55c7659b2c428478e7a1e38ea312c481d7e5ad75e3386dc8ea68e24b07"
CLOCK_RESULT_SHA256 = "f6e1a58fbc6623a402609b16494aefde41a72f154cd459fa0a25541b22b0b902"

NEW_PRINT_FILTER_KEYS = ("rows_dropped_zero_account", "rows_dropped_zero_account_total")

J30 = dt.date(2025, 1, 30)
J31 = dt.date(2025, 1, 31)
F01 = dt.date(2025, 2, 1)
# 2025-02-02 has no file on purpose: the records list it under days_missing.
REQUEST_DAYS = "2025-01-30:2025-02-02"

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
UNLISTED_MARKET = 99
EQUAL_ACCOUNT_JAN = 3001
EQUAL_ACCOUNT_FEB = 3002
# Two accounts that appear in several rows, so that fee values change within and across days.
SHARED_A = 9001
SHARED_B = 9002
# The one taker order that fills on both sides of midnight (2025-01-31 into 2025-02-01).
CROSSING_ORDER = 7777

Clock = Callable[[int], int | None]
Spec = tuple[float, dict[str, Any]]


# ---------------------------------------------------------------- the fixture


def day_ms(day: dt.date) -> int:
    return int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC).timestamp() * 1000)


def at(day: dt.date, second: float) -> int:
    return day_ms(day) + round(second * 1000)


def clock_scaled(factor: int, lag: int) -> Clock:
    """A clock that is the block time (ms) times `factor`, plus `lag` in the clock's own unit."""

    def clock(ts: int) -> int | None:
        return ts * factor + lag

    return clock


def null_clock(ts: int) -> int | None:
    return None


def zero_clock(ts: int) -> int | None:
    return 0


def odd_clock(ts: int) -> int | None:
    """A unit that is none of s, ms, us, ns: the block time divided by a million (ratio exponent -6)."""
    return ts // 1_000_000


DEFAULT_CLOCK = clock_scaled(1_000, 22_000)


def make_row(day: dt.date, second: float, row_id: int, over: dict[str, Any]) -> dict[str, Any]:
    """One archive row. Defaults: a perp trade of market 1, distinct non-zero accounts per row, fees 0, the clock in
    microseconds 22 ms after the block time. `over` replaces any column, and its `clock` entry (a function of the block
    time) replaces the clock column."""
    fields = dict(over)
    clock = fields.pop("clock", DEFAULT_CLOCK)
    ts = at(day, second)
    row: dict[str, Any] = {
        "id": row_id,
        "timestamp": ts,
        "market_id": 1,
        "trade_type": "trade",
        "is_maker_ask": True,
        "ask_account_id": 1000 + row_id,
        "bid_account_id": 5000 + row_id,
        "ask_id": 20_000 + row_id,
        "bid_id": 30_000 + row_id,
        "maker_fee": 0,
        "taker_fee": 0,
        "transaction_time": clock(ts),
        "price": 111,
        "size": 1,
        "usdc_amount": 111,
    }
    row.update(fields)
    return row


def write_day(root: Path, day: dt.date, groups: list[list[Spec]], ids: Any) -> None:
    """One day file, one Parquet row group per entry of `groups`."""
    folder = root / f"date={day.isoformat()}"
    folder.mkdir(parents=True, exist_ok=True)
    with pq.ParquetWriter(folder / "trades.parquet", SCHEMA) as writer:
        for group in groups:
            rows = [make_row(day, second, next(ids), over) for second, over in group]
            writer.write_table(pa.Table.from_pylist(rows, schema=SCHEMA))


def day_specs() -> dict[dt.date, list[list[Spec]]]:
    """The rows of the three day files. Each comment names the branch the row is there for."""
    j30: list[Spec] = [
        (100, {"market_id": 3, "maker_fee": 5, "taker_fee": 5}),  # a spot market, a positive fee before any perp one
        (200, {"market_id": 3, "maker_fee": 0, "taker_fee": 0}),  # a spot zero fee before any perp one
        (300, {"maker_fee": None, "taker_fee": None}),  # a perp row with null fees
        (400, {"market_id": UNLISTED_MARKET, "maker_fee": 7, "taker_fee": 7}),  # a market id the file does not list
        (500, {"market_id": None}),  # a null market id
        (600, {"trade_type": "liquidation", "maker_fee": 9, "taker_fee": 9}),  # a non-trade row
        (700, {"trade_type": None}),  # a null trade type
        (800, {"ask_account_id": None}),  # a null account id, January
    ]
    j31: list[Spec] = [
        # SHARED_A is the maker of market 1 three times with the fee values 0, null, 0: two values in one day
        (100, {"ask_account_id": SHARED_A, "maker_fee": 0}),
        (200, {"ask_account_id": SHARED_A, "maker_fee": None}),
        (300, {"ask_account_id": SHARED_A, "maker_fee": 0}),
        (400, {"market_id": 2, "ask_account_id": SHARED_A, "maker_fee": 0}),
        # the bid side is the maker here, and the taker fee is null
        (500, {"market_id": 2, "is_maker_ask": False, "bid_account_id": SHARED_B, "taker_fee": None}),
        (600, {"ask_account_id": EQUAL_ACCOUNT_JAN, "bid_account_id": EQUAL_ACCOUNT_JAN}),  # equal ids, January
        (700, {"ask_account_id": None, "bid_account_id": None}),  # both ids null
        (800, {"market_id": 2, "bid_account_id": None}),  # one id null, the other present
        (900, {"is_maker_ask": None}),  # a null side
        (1000, {"clock": null_clock}),  # a null clock, January
        (1100, {"clock": zero_clock}),  # a zero clock, January
        (1200, {"id": None}),  # a null print id
        (1300, {"clock": clock_scaled(1_000, -5_000)}),  # the clock 5 ms before the block time
        (1350, {"clock": clock_scaled(1_000, -60_000_000)}),  # the clock 60 s before the block time, id order breaks
        (1400, {"clock": clock_scaled(1_000, 30_000_000)}),  # the clock 30 s after the block time
        (1450, {"bid_id": None}),  # a null taker order id
        (1500, {"ask_id": None}),  # a null ask order id
        (1550, {"ask_id": 0, "bid_id": 0}),  # order ids of 0 (order ids, not account ids)
        (86399.0, {"bid_id": CROSSING_ORDER}),  # the taker order that crosses midnight, two prints before it
        (86399.6, {"bid_id": CROSSING_ORDER, "clock": clock_scaled(1_000, 700_000)}),  # a second clock value
    ]
    f01_us: list[Spec] = [
        (1, {"bid_id": CROSSING_ORDER, "maker_fee": 20, "taker_fee": 50}),  # the crossing order, after midnight
        (2, {"bid_id": CROSSING_ORDER, "maker_fee": 20, "taker_fee": 50}),
        (100, {"ask_account_id": SHARED_A, "maker_fee": 250}),  # SHARED_A changes value across days
        (200, {"ask_account_id": SHARED_A, "maker_fee": 20}),  # and again within the day
        (300, {"market_id": 3, "maker_fee": 5, "taker_fee": 5}),  # a spot row, February
        (400, {"ask_account_id": EQUAL_ACCOUNT_FEB, "bid_account_id": EQUAL_ACCOUNT_FEB}),  # equal ids, February
        (500, {"bid_account_id": None, "maker_fee": 20}),  # a null account id, February
        (600, {"clock": null_clock}),  # a null clock, February
        (700, {"clock": zero_clock}),  # a zero clock, February
        (800, {"maker_fee": None, "taker_fee": 50}),
    ]
    # three more row groups of February, one clock unit each, so that the unit guess is made per group
    f01_ns: list[Spec] = [
        (1000, {"clock": clock_scaled(1_000_000, 22_000_000), "maker_fee": 20}),
        (1100, {"clock": clock_scaled(1_000_000, 22_000_000)}),
    ]
    f01_ms: list[Spec] = [(1200, {"clock": clock_scaled(1, 22)})]
    f01_odd: list[Spec] = [(1300, {"clock": odd_clock})]
    return {J30: [j30], J31: [j31], F01: [f01_us, f01_ns, f01_ms, f01_odd]}


def build_archive(tmp_path: Path) -> tuple[Path, Path]:
    """Write the three day files and markets.json. Returns the archive root and the markets file."""
    archive = tmp_path / "archive"
    ids = itertools.count(1)
    for day, groups in day_specs().items():
        write_day(archive, day, groups, ids)
    markets = tmp_path / "markets.json"
    markets.write_text(
        json.dumps(
            {
                "markets_file_version": 3,
                "order_books": [{"market_id": i, "symbol": s, "market_type": t} for i, (s, t) in MARKETS.items()],
                "unknown_market_ids": [],
            }
        )
    )
    return archive, markets


# ---------------------------------------------------------------- running a command and pinning its result


def run_command(
    capsys: pytest.CaptureFixture[str], command: str, archive: Path, markets: Path, out: Path
) -> dict[str, Any]:
    """Run one stage A command of the code as it stands and load the record it wrote."""
    code = run.main(
        [
            command,
            "--archive-root", str(archive),
            "--markets", str(markets),
            "--days", REQUEST_DAYS,
            "--out", str(out),
        ]
    )  # fmt: skip
    captured = capsys.readouterr()
    assert code == 0 and captured.err == "", captured.err
    record: dict[str, Any] = json.loads(out.read_text(encoding="utf-8"))
    return record


def drop_new_print_filter_keys(record: dict[str, Any]) -> dict[str, Any]:
    """Delete exactly `rows_dropped_zero_account` and `rows_dropped_zero_account_total` from `result.print_filter`
    when present, and nothing else. They do not exist yet, so this changes nothing today. Part A0 step 3 adds them."""
    print_filter = record["result"].get("print_filter")
    if isinstance(print_filter, dict):
        for key in NEW_PRINT_FILTER_KEYS:
            print_filter.pop(key, None)
    return record


def result_digest(record: dict[str, Any]) -> str:
    """The sha256 of the `result` object serialised by the rule of `data.write_json_atomic`: sorted keys, indent 1,
    `allow_nan=False`, one trailing newline, UTF-8."""
    text = json.dumps(drop_new_print_filter_keys(record)["result"], sort_keys=True, indent=1, allow_nan=False) + "\n"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- the pins


def test_the_fees_result_is_pinned(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    archive, markets = build_archive(tmp_path)
    record = run_command(capsys, "fees", archive, markets, tmp_path / "fees.json")
    digest = result_digest(record)
    assert digest == FEES_RESULT_SHA256, f"fees result sha256 computed on this run: {digest}"


def test_the_clock_result_is_pinned(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    archive, markets = build_archive(tmp_path)
    record = run_command(capsys, "clock", archive, markets, tmp_path / "clock.json")
    digest = result_digest(record)
    assert digest == CLOCK_RESULT_SHA256, f"clock result sha256 computed on this run: {digest}"


# ---------------------------------------------------------------- the fixture reaches what it claims to reach


def test_the_helper_removes_exactly_the_two_new_keys() -> None:
    record = {
        "result": {
            "print_filter": {
                "rows_read": 3,
                "rows_dropped_zero_account": {"2025-01": 1},
                "rows_dropped_zero_account_total": 1,
            },
            "other": {"rows_dropped_zero_account": 5},
        }
    }
    cleaned = drop_new_print_filter_keys(json.loads(json.dumps(record)))
    assert cleaned["result"]["print_filter"] == {"rows_read": 3}
    assert cleaned["result"]["other"] == {"rows_dropped_zero_account": 5}
    untouched = {"result": {"print_filter": {"rows_read": 3}}}
    assert drop_new_print_filter_keys(json.loads(json.dumps(untouched))) == untouched


def test_the_pin_fixture_holds_no_zero_account_id_and_reaches_its_branches(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    archive, markets = build_archive(tmp_path)
    for day in (J30, J31, F01):
        table = pq.read_table(
            archive / f"date={day.isoformat()}" / "trades.parquet", columns=["ask_account_id", "bid_account_id"]
        )
        for name in ("ask_account_id", "bid_account_id"):
            assert 0 not in table.column(name).to_pylist(), name

    fees = run_command(capsys, "fees", archive, markets, tmp_path / "fees.json")["result"]
    assert fees["days_missing"] == ["2025-02-02"] and fees["days_read"] == 3
    filtered = fees["print_filter"]
    assert {"perp", "spot", "unlisted", "null_market_id"} <= set(filtered["rows_by_market_type"])
    assert filtered["rows_not_trade"] > 0 and filtered["rows_equal_accounts"] > 0
    assert set(filtered["rows_dropped_null_account"]) == {"2025-01", "2025-02"}
    assert fees["c2_first_positive_day"]["all_prints"]["maker"] == "2025-01-30"
    assert fees["c2_first_positive_day"]["perp_prints"]["maker"] == "2025-02-01"
    assert fees["c2_first_zero_day"]["all_prints"]["maker"] == "2025-01-30"
    assert fees["c2_first_zero_day"]["perp_prints"]["maker"] == "2025-01-31"
    assert set(fees["c2_fee_values"]["by_month"]) == {"2025-01", "2025-02"}
    assert fees["c3_perp_prints_without_side_or_account"] > 0
    maker = fees["c3_stability"]["maker"]
    assert maker["account_market_days_with_more_than_one_value"] > 0
    assert maker["total_value_changes"] > 0
    assert set(maker["by_month"]) == {"2025-01", "2025-02"}

    clock = run_command(capsys, "clock", archive, markets, tmp_path / "clock.json")["result"]
    assert set(clock["by_month"]) == {"2025-01", "2025-02"}
    for month in ("2025-01", "2025-02"):
        cell = clock["by_month"][month]
        assert cell["clock"]["null"] > 0 and cell["clock"]["zero"] > 0, month
    january = clock["by_month"]["2025-01"]
    assert january["unit"]["guess"] == "us"
    assert january["clock_minus_timestamp_ms"]["share_below_zero"] > 0
    assert january["order"]["clock_decreases_with_id"] > 0
    assert january["id_null_rows"] > 0
    assert january["orders"]["side_null_rows"] > 0 and january["orders"]["taker_order_id_null_rows"] > 0
    assert january["orders"]["ask_id_null_share"] > 0 and january["orders"]["ask_id_zero_share"] > 0
    # the crossing order is one order of four prints, counted once, in the month of the earlier day
    assert january["orders"]["prints_in_such_orders"] == 4
    assert set(clock["by_month"]["2025-02"]["unit"]["rows_by_batch_guess"]) == {"us", "ns", "ms", "unknown"}
