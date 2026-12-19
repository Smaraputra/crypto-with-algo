"""Tests of the `clocknull` command (the population part of check C4), on day files built by hand.

SPAN_FIRST is Monday 2025-01-20. File A is the day before it, file B is SPAN_FIRST and file F is 2025-02-01.
The rows are listed in the fixture, and every cell below is counted on paper from that list.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest

from horizon.zf1 import checks, data, run
from tests.test_horizon_zf1_a0_support import (
    SPAN_FIRST,
    day_ms,
    field_argv,
    field_kwargs,
    load_markets,
    pr,
    with_clock,
    write_sets,
)
from tests.test_horizon_zf1_checks import SCHEMA, write_day

A = dt.date(2025, 1, 19)
B = dt.date(2025, 1, 20)
F = dt.date(2025, 2, 1)


def cell(rows: int, null: int, zero: int) -> dict[str, Any]:
    return {
        "rows": rows,
        "clock_null": null,
        "clock_zero": zero,
        "null_share": null / rows if rows else None,
        "zero_share": zero / rows if rows else None,
        "null_or_zero_share": (null + zero) / rows if rows else None,
    }


def table(overall: dict[str, Any], maker: Any, taker: Any, market: Any) -> dict[str, Any]:
    return {"overall": overall, "by_maker_class": maker, "by_taker_class": taker, "by_market": market}


def write_fixture(root: Path) -> None:
    a = [
        pr((100, 0), (200, 5)),  # a0: a clock
        pr((101, None), (201, 5), transaction_time=None),  # a1: a null clock
        pr((102, 0), (202, 5), transaction_time=0),  # a2: a zero clock
        pr((103, 7), (203, 0), market=2),  # a3
        {"market_id": 3},  # a4: a spot market, not in the population
        {"trade_type": "liquidation"},  # a5: not in the population
        pr((55, 0), (55, 0), transaction_time=None),  # a6: equal ids, before the drop of rule 2 item 5 it is in
        pr((None, 0), (207, 0)),  # a7: a null ask id, in
        pr((0, 0), (208, 0), transaction_time=0),  # a8: a zero ask id, in
    ]
    b = [
        pr((110, 0), (210, 0)),  # b0
        pr((111, None), (211, None), transaction_time=None),  # b1: placed by the file's date, SPAN_FIRST
        pr((112, 50), (212, 99), transaction_time=0),  # b2
        pr((113, 20), (213, 20), market=2),  # b3
        pr((114, None), (214, 0), x_abs_ms=day_ms(B) - 500),  # b4: its clock is on the day before SPAN_FIRST
    ]
    f = [pr((120, 0), (220, 0)), pr((121, 0), (221, 0), transaction_time=None)]
    for day, rows in ((A, a), (B, b), (F, f)):
        write_day(root, day, with_clock(day, rows))


def run_clocknull(tmp_path: Path) -> dict[str, Any]:
    root = tmp_path / "archive"
    write_fixture(root)
    return checks.check_clocknull(root, [A, B, F], load_markets(tmp_path), **field_kwargs(tmp_path))


def test_the_population_is_every_perp_trade_row_before_the_drop_and_the_month_is_that_of_the_file(
    tmp_path: Path,
) -> None:
    out = run_clocknull(tmp_path)
    assert out["days_read"] == 3
    months = out["by_month"]
    assert set(months) == {"2025-01", "2025-02"}
    january = months["2025-01"]
    # A holds 7 rows of the population (a4 and a5 are not), B holds 5. The C4 trigger is the combined share
    assert {k: january[k] for k in cell(12, 3, 3)} == cell(12, 3, 3)
    assert january["null_or_zero_share"] == 0.5
    assert months["2025-02"]["rows"] == 2 and months["2025-02"]["null_or_zero_share"] == 0.5


def test_rows_are_placed_by_the_day_of_the_clock_and_by_the_files_date_when_it_is_missing(tmp_path: Path) -> None:
    january = run_clocknull(tmp_path)["by_month"]["2025-01"]
    before, after = january["before_span_first"], january["from_span_first"]
    # before: the seven rows of A (null and zero clocks by the file's date) and b4, whose clock is on the day before
    assert before["overall"] == cell(8, 2, 2)
    # after: b0 to b3, with b1 (null clock) placed by the file's date, SPAN_FIRST
    assert after["overall"] == cell(4, 1, 1)


def test_the_rows_from_span_first_on_are_tabled_by_fee_class_and_by_market(tmp_path: Path) -> None:
    after = run_clocknull(tmp_path)["by_month"]["2025-01"]["from_span_first"]
    assert after == table(
        cell(4, 1, 1),
        {"Z": cell(2, 1, 0), "PLUS": cell(1, 0, 1), "P": cell(1, 0, 0)},
        {"Z": cell(2, 1, 0), "OTHER": cell(1, 0, 1), "P": cell(1, 0, 0)},
        {"1": cell(3, 1, 1), "2": cell(1, 0, 0)},
    )


def test_the_rows_before_span_first_are_tabled_by_raw_fee_value_and_by_market(tmp_path: Path) -> None:
    before = run_clocknull(tmp_path)["by_month"]["2025-01"]["before_span_first"]
    assert before == table(
        cell(8, 2, 2),
        {"0": cell(5, 1, 2), "(null)": cell(2, 1, 0), "7": cell(1, 0, 0)},
        {"5": cell(3, 1, 1), "0": cell(5, 1, 1)},
        {"1": cell(7, 2, 2), "2": cell(1, 0, 0)},
    )


def test_a_month_with_rows_on_one_side_of_span_first_has_an_empty_other_table(tmp_path: Path) -> None:
    february = run_clocknull(tmp_path)["by_month"]["2025-02"]
    assert february["before_span_first"] == table(cell(0, 0, 0), {}, {}, {})
    assert february["from_span_first"] == table(
        cell(2, 1, 0), {"Z": cell(2, 1, 0)}, {"Z": cell(2, 1, 0)}, {"1": cell(2, 1, 0)}
    )


def test_raw_values_beyond_the_cap_of_distinct_values_read_other(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    write_fixture(root)
    setup = checks.field_setup(write_sets(tmp_path), SPAN_FIRST, "us")
    acc = checks.ClockNullCheck(data.market_types(load_markets(tmp_path)), None, setup)
    acc.registries = {"maker": checks.ValueCodes(cap=1), "taker": checks.ValueCodes(cap=1)}
    checks.run_pass(root, [A, B, F], [acc])
    maker = acc.result()["by_month"]["2025-01"]["before_span_first"]["by_maker_class"]
    # the first distinct value seen takes the one code that fits, the next value is (other), a null is its own label
    assert maker == {"0": cell(5, 1, 2), "(null)": cell(2, 1, 0), "(other)": cell(1, 0, 0)}


@pytest.mark.parametrize("bad_id", [2**32 + 5, -1])
def test_a_market_id_outside_the_packed_range_stops_the_read_and_the_text_holds_no_value(
    tmp_path: Path, bad_id: int
) -> None:
    root = tmp_path / "archive"
    wide = pa.schema([pa.field(f.name, pa.int64()) if f.name == "market_id" else f for f in SCHEMA])
    write_day(root, B, with_clock(B, [pr((100, 0), (200, 0), market=bad_id)]), schema=wide)
    (tmp_path / "markets.json").write_text(
        json.dumps({"order_books": [{"market_id": bad_id, "symbol": "X", "market_type": "perp"}]})
    )
    markets = data.read_markets(tmp_path / "markets.json")[0]
    with pytest.raises(data.DataError, match="1 row\\(s\\) with a market id outside") as caught:
        checks.check_clocknull(root, [B], markets, **field_kwargs(tmp_path))
    assert str(bad_id) not in str(caught.value)


def test_the_record_says_where_each_trigger_is_read_and_binds_the_sets_file(tmp_path: Path) -> None:
    out = run_clocknull(tmp_path)
    assert out["sets_sha256"] == hashlib.sha256((tmp_path / "sets.json").read_bytes()).hexdigest()
    assert out["span_first"] == "2025-01-20" and out["clock_unit"] == "us" and out["clock_column"] == "transaction_time"
    note = out["reading_note"]
    assert "`clocknull` record" in note and "`types` record" in note and "descriptive only" in note
    assert "`clock` record" in note and "(x, id) order" in note


def test_the_command_reads_every_archive_day_by_default(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "archive"
    write_fixture(root)
    load_markets(tmp_path)
    out = tmp_path / "rec" / "clocknull.json"
    argv = ["clocknull", "--archive-root", str(root), "--markets", str(tmp_path / "markets.json"), "--out", str(out)]
    assert run.main([*argv, *field_argv(tmp_path)]) == 0
    capsys.readouterr()
    record = json.loads(out.read_text())
    assert record["stage"] == "A" and record["check"] == "C4"
    assert record["arguments"]["days"] == "2025-01-17:2026-06-30"
    assert record["result"]["days_requested"] == 530 and record["result"]["days_read"] == 3
    assert record["arguments"]["span_first"] == "2025-01-20" and record["arguments"]["clock_unit"] == "us"
    assert record["arguments"]["sets_sha256"] == record["result"]["sets_sha256"]
