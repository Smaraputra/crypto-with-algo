"""Tests of the `types` command (check C3): the share of account-days that carry more than one account type.

The fixture is three day files, built by hand so that every figure below can be counted on paper. SPAN_FIRST is Monday
2025-01-20 (D1), the file of the day before it (D0, a Sunday) is read as well, and D2 follows. Accounts are small
numbers.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from horizon.zf1 import checks, data, run
from tests.test_horizon_zf1_a0_support import (
    SPAN_FIRST,
    day_ms,
    field_argv,
    load_markets,
    pr,
    with_clock,
    write_sets,
)
from tests.test_horizon_zf1_checks import write_day

D0 = dt.date(2025, 1, 19)  # the day before SPAN_FIRST
D1 = dt.date(2025, 1, 20)  # SPAN_FIRST
D2 = dt.date(2025, 1, 21)
FEES = {
    "maker": {"P": ["20", "999"], "PLUS": ["50"], "ADV": ["7"]},
    "taker": {"P": ["20"], "PLUS": ["50"], "ADV": ["7"]},
}


def write_fixture(root: Path, scale: int = 1_000) -> None:
    """D0: two prints (one with its clock after midnight), eight rows that are not prints. D1: six prints. D2: three."""
    d0 = [
        pr((100, 20), (200, 0), x_abs_ms=day_ms(D1) + 500),  # p1: the clock is on D1, the file is D0
        pr((101, None), (201, 0)),  # p2: before SPAN_FIRST, a null fee there is NULL_BEFORE_SPAN
        {"market_id": 3},  # a spot market
        {"trade_type": "liquidation"},
        {"ask_account_id": None},
        {"ask_account_id": 0},
        {"ask_account_id": 55, "bid_account_id": 55},
        {"is_maker_ask": None},
        {"transaction_time": None},
        {"transaction_time": 0},
    ]
    d1 = [
        pr((100, 0), (202, 7)),  # p3
        pr((100, 50), (203, 0), market=2),  # p4
        pr((104, 99), (200, 0)),  # p5
        pr((104, 99), (205, None)),  # p6: a null fee on SPAN_FIRST is Z
        pr((106, None), (206, 20)),  # p7
        pr((106, 7), (206, 50)),  # p8
    ]
    d2 = [
        pr((100, 20), (202, 0)),  # p9
        pr((107, 20), (207, 0)),  # p10
        pr((107, 0), (207, 0)),  # p11
    ]
    for day, rows in ((D0, d0), (D1, d1), (D2, d2)):
        write_day(root, day, with_clock(day, rows, scale))


def run_types(root: Path, markets: dict[str, Any], fees: Any = FEES, unit: str = "us") -> dict[str, Any]:
    return checks.check_types(
        root,
        [D0, D1, D2],
        markets,
        sets_path=write_sets(root.parent, fees),
        span_first=SPAN_FIRST,
        clock_unit=unit,
    )


def test_the_share_of_account_days_with_more_than_one_type_is_counted_by_the_day_of_the_clock(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    write_fixture(root)
    out = run_types(root, load_markets(tmp_path))
    assert out["days_read"] == 3 and out["rows_read"] == 19
    maker, taker = out["c3_trigger"]["maker"], out["c3_trigger"]["taker"]
    # maker: D1 has (100, m1) with P from file D0 and a standard print from file D1, so it carries two types
    assert maker["fills"] == 10 and maker["account_days"] == 6
    assert maker["account_days_with_more_than_one_type"] == 2 and maker["fills_in_such_days"] == 4
    assert maker["share_of_fills_in_such_days"] == 0.4
    assert maker["by_month"] == {
        "2025-01": {"fills": 10, "account_days": 6, "multi_account_days": 2, "multi_fills": 4, "share": 0.4}
    }
    # taker: only (206, m1) on D1 carries two types (P and PLUS)
    assert taker["fills"] == 10 and taker["account_days"] == 7
    assert taker["account_days_with_more_than_one_type"] == 1 and taker["fills_in_such_days"] == 2
    assert taker["share_of_fills_in_such_days"] == 0.2
    assert taker["by_month"]["2025-01"]["share"] == 0.2


def test_a_missing_day_file_ends_the_carry_so_prints_either_side_of_it_are_separate_account_days(
    tmp_path: Path,
) -> None:
    root = tmp_path / "archive"
    # file D0: a maker print of account 300 (class P) whose clock is on D1. File D1 is missing.
    write_day(root, D0, with_clock(D0, [pr((300, 20), (400, 0), x_abs_ms=day_ms(D1) + 500)]))
    # file D2: the same maker, standard class, with a clock two hours before its block time, so also on D1
    block = day_ms(D2) + 1000
    write_day(root, D2, with_clock(D2, [pr((300, 0), (401, 0), x_abs_ms=block - 2 * 3_600_000)]))
    out = checks.check_types(
        root,
        [D0, D1, D2],
        load_markets(tmp_path),
        sets_path=write_sets(tmp_path, FEES),
        span_first=SPAN_FIRST,
        clock_unit="us",
    )
    assert out["days_read"] == 2 and out["days_missing"] == [D1.isoformat()]
    maker = out["c3_trigger"]["maker"]
    # two account-days on D1, one per file, and none of them with more than one type
    assert maker["fills"] == 2 and maker["account_days"] == 2
    assert maker["account_days_with_more_than_one_type"] == 0 and maker["fills_in_such_days"] == 0


def test_prints_before_span_first_are_counted_and_left_out_of_the_share(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    write_fixture(root)
    out = run_types(root, load_markets(tmp_path))
    assert out["prints_by_month"] == {"2025-01": 11}
    assert out["prints_before_span_first_by_month"] == {"2025-01": 1}  # p2, whose clock is on D0
    for role in ("maker", "taker"):
        assert out["c3_trigger"][role]["account_days_before_span_first"] == 1
    # the share leaves p2 out: the fills of D0 are not in the fills of the range
    assert out["c3_trigger"]["maker"]["fills"] + out["prints_before_span_first_by_month"]["2025-01"] == 11


def test_a_row_that_is_not_a_print_is_counted_once_by_reason_and_month(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    write_fixture(root)
    reasons = run_types(root, load_markets(tmp_path))["rows_not_prints_by_reason_and_month"]
    assert set(reasons) == set(checks.NOT_PRINT_REASONS)
    for reason in checks.NOT_PRINT_REASONS[:-1]:
        assert reasons[reason] == {"2025-01": 1}, reason
    assert reasons["clock_from_2026_07_01"] == {}


def test_a_clock_on_or_after_2026_07_01_is_not_a_print(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    last = dt.date(2026, 6, 30)
    # the second row is executed 0.5 s into 2026-07-01 although its block time is on 2026-06-30
    rows = [pr((100, 0), (200, 0)), pr((101, 0), (201, 0), x_abs_ms=day_ms(last) + 86_400_000 + 500)]
    write_day(root, last, with_clock(last, rows, 1_000))
    out = checks.check_types(
        root,
        [last],
        load_markets(tmp_path),
        sets_path=write_sets(tmp_path),
        span_first=SPAN_FIRST,
        clock_unit="us",
    )
    assert out["rows_not_prints_by_reason_and_month"]["clock_from_2026_07_01"] == {"2026-06": 1}
    assert out["prints_by_month"] == {"2026-06": 1} and out["c3_trigger"]["maker"]["fills"] == 1


def test_type_changes_per_account_follow_x_and_id_order_across_days(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    write_fixture(root)
    out = run_types(root, load_markets(tmp_path))["c3_trigger"]
    # maker 100: P, standard, PLUS (D1) then P (D2) is three changes. 107: P then standard on D2 is one. 104, 106: none
    assert out["maker"]["accounts"] == 4 and out["maker"]["total_type_changes"] == 4
    assert out["maker"]["accounts_by_type_changes"] == {
        "0": 2, "1": 1, "2": 0, "3-5": 1, "6-10": 0, "11-100": 0, "101+": 0,
    }  # fmt: skip
    # taker 206: P then PLUS is the only change. The null fee of 205 is Z from SPAN_FIRST on, so it is standard
    assert out["taker"]["accounts"] == 6 and out["taker"]["total_type_changes"] == 1
    assert out["taker"]["accounts_by_type_changes"]["0"] == 5 and out["taker"]["accounts_by_type_changes"]["1"] == 1


def test_each_set_key_reports_its_matched_rows_and_a_key_that_matched_nothing_is_listed(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    write_fixture(root)
    out = run_types(root, load_markets(tmp_path))
    assert out["set_keys_matched_rows"]["maker"] == {"P": {"20": 3, "999": 0}, "PLUS": {"50": 1}, "ADV": {"7": 1}}
    assert out["set_keys_matched_rows"]["taker"] == {"P": {"20": 1}, "PLUS": {"50": 1}, "ADV": {"7": 1}}
    assert out["set_keys_without_a_match"] == {
        "maker": {"P": ["999"], "PLUS": [], "ADV": []},
        "taker": {"P": [], "PLUS": [], "ADV": []},
    }


def test_the_record_says_where_each_trigger_is_read_and_binds_the_sets_file(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    write_fixture(root)
    sets = write_sets(tmp_path, FEES)
    out = run_types(root, load_markets(tmp_path))
    assert out["sets_sha256"] == hashlib.sha256(sets.read_bytes()).hexdigest()
    note = out["reading_note"]
    assert "`types` record" in note and "`clocknull` record" in note and "descriptive only" in note
    assert "`clock` record" in note and "unit" in note and "(x, id) order" in note
    assert out["types"] == ["standard", "P", "PLUS", "OTHER", "NULL_BEFORE_SPAN"]


def test_the_same_rows_with_the_clock_in_ms_and_in_us_give_equal_records(tmp_path: Path) -> None:
    markets = load_markets(tmp_path)
    write_fixture(tmp_path / "us" / "archive", scale=1_000)
    write_fixture(tmp_path / "ms" / "archive", scale=1)
    (tmp_path / "us" / "sets").mkdir()
    (tmp_path / "ms" / "sets").mkdir()
    in_us = checks.check_types(
        tmp_path / "us" / "archive",
        [D0, D1, D2],
        markets,
        sets_path=write_sets(tmp_path / "us" / "sets", FEES),
        span_first=SPAN_FIRST,
        clock_unit="us",
    )
    in_ms = checks.check_types(
        tmp_path / "ms" / "archive",
        [D0, D1, D2],
        markets,
        sets_path=write_sets(tmp_path / "ms" / "sets", FEES),
        span_first=SPAN_FIRST,
        clock_unit="ms",
    )
    assert in_us["clock_unit"] == "us" and in_ms["clock_unit"] == "ms"
    in_us.pop("clock_unit")
    in_ms.pop("clock_unit")
    assert in_us == in_ms
    assert in_us["c3_trigger"]["maker"]["share_of_fills_in_such_days"] == 0.4


def test_the_command_defaults_to_the_day_before_span_first_through_the_last_day(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "archive"
    write_fixture(root)
    load_markets(tmp_path)
    out = tmp_path / "rec" / "types.json"
    argv = ["types", "--archive-root", str(root), "--markets", str(tmp_path / "markets.json"), "--out", str(out)]
    assert run.main([*argv, *field_argv(tmp_path)]) == 0
    capsys.readouterr()
    record = json.loads(out.read_text())
    assert record["stage"] == "A" and record["check"] == "C3"
    assert record["arguments"]["days"] == "2025-01-19:2026-06-30"
    assert record["result"]["days_requested"] == 528 and record["result"]["days_read"] == 3
    arguments = record["arguments"]
    assert arguments["span_first"] == "2025-01-20" and arguments["clock_unit"] == "us"
    assert arguments["clock_column"] == "transaction_time"
    assert arguments["sets_sha256"] == hashlib.sha256((tmp_path / "sets.json").read_bytes()).hexdigest()
    assert arguments["markets_sha256"] == hashlib.sha256((tmp_path / "markets.json").read_bytes()).hexdigest()


def test_a_day_before_the_day_before_span_first_is_refused_and_so_is_a_day_that_is_not_a_monday(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "archive"
    write_fixture(root)
    load_markets(tmp_path)
    out = tmp_path / "rec" / "types.json"
    base = ["types", "--archive-root", str(root), "--markets", str(tmp_path / "markets.json"), "--out", str(out)]
    required = field_argv(tmp_path)
    assert run.main([*base, "--days", "2025-01-18:2025-01-21", *required]) == 2
    captured = capsys.readouterr()
    assert "before the day before --span-first" in captured.err and captured.out == "" and not out.exists()
    assert run.main([*base, "--days", "2025-01-19:2025-01-21", *required]) == 0
    capsys.readouterr()
    out.unlink()
    tuesday = ["--sets", str(tmp_path / "sets.json"), "--span-first", "2025-01-21", "--clock-column", "timestamp"]
    assert run.main([*base, *tuesday, "--clock-unit", "ms"]) == 2
    captured = capsys.readouterr()
    assert "not a Monday" in captured.err and captured.out == "" and not out.exists()


def test_the_check_refuses_a_span_first_that_is_not_a_monday_and_an_unknown_unit(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    write_fixture(root)
    markets = load_markets(tmp_path)
    sets = write_sets(tmp_path, FEES)
    with pytest.raises(data.DataError, match="not a Monday"):
        checks.check_types(root, [D1], markets, sets_path=sets, span_first=D2, clock_unit="us")
    with pytest.raises(data.DataError, match="clock unit is refused"):
        checks.check_types(root, [D1], markets, sets_path=sets, span_first=SPAN_FIRST, clock_unit="ns")
