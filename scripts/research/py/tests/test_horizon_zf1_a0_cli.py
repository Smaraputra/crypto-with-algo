"""Tests of the command line of `types`, `clocknull` and `accounts`: the unit refusal, the price separation, the
success paths, and that no account id reaches an output or a message, on the success path or in an error of any class.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from horizon.zf1 import checks, data, run
from tests.test_horizon_zf1_a0_support import (
    CLOCK_COLUMN,
    SPAN_FIRST,
    field_argv,
    load_markets,
    pr,
    with_clock,
    write_sets,
)
from tests.test_horizon_zf1_checks import write_day

DAY = SPAN_FIRST
COMMANDS = ("types", "clocknull", "accounts")
BASE = 9_000_000_000_000  # an account id of the form the real ones take, far above any count in a record


def ids(*offsets: int) -> list[int]:
    return [BASE + n for n in offsets]


def rows() -> list[dict[str, Any]]:
    """Five prints of the day, ids BASE+1 .. BASE+10, one account on both sides in two rows, a fee value of a class."""
    maker, taker = ids(1, 2, 1, 3, 4), ids(5, 6, 7, 5, 8)
    fees = [20, 0, 20, 50, 0]
    return with_clock(DAY, [pr((m, f), (t, 0)) for m, t, f in zip(maker, taker, fees, strict=True)])


def build(tmp_path: Path) -> tuple[Path, Path, list[str]]:
    """The archive, an output folder apart from it, and the argv without the command and the output path."""
    archive = tmp_path / "archive"
    write_day(archive, DAY, rows())
    out_dir = tmp_path / "records"
    out_dir.mkdir()
    load_markets(tmp_path)
    argv = [
        "--archive-root",
        str(archive),
        "--markets",
        str(tmp_path / "markets.json"),
        "--days",
        f"{DAY.isoformat()}:{DAY.isoformat()}",
        *field_argv(tmp_path),
    ]
    return archive, out_dir, argv


def forms(value: int) -> list[str]:
    """The decimal and float spellings an id can take in a text."""
    f = float(value)
    return [str(value), repr(f), f"{f:.12e}", f"{f:.13g}", str(int(f))]


def assert_no_id(text: str) -> None:
    for offset in range(0, 12):
        for form in forms(BASE + offset):
            assert form not in text, form


def swap_flag(argv: list[str], flag: str, value: str) -> list[str]:
    out = list(argv)
    out[out.index(flag) + 1] = value
    return out


@pytest.mark.parametrize("command", COMMANDS)
def test_the_success_path_writes_one_record_with_the_arguments_and_no_id(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    _archive, out_dir, argv = build(tmp_path)
    out = out_dir / f"{command}.json"
    assert run.main([command, *argv, "--out", str(out)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert_no_id(captured.out)
    assert_no_id(captured.err)
    text = out.read_text()
    assert_no_id(text)
    doc = json.loads(text)
    expected_check = {"types": "C3", "clocknull": "C4", "accounts": "C7"}[command]
    assert doc["check"] == expected_check
    args = doc["arguments"]
    assert args["clock_column"] == CLOCK_COLUMN and args["clock_unit"] == "us"
    assert args["span_first"] == SPAN_FIRST.isoformat() and len(args["sets_sha256"]) == 64
    assert args["days"] == f"{DAY.isoformat()}:{DAY.isoformat()}"


@pytest.mark.parametrize("command", COMMANDS)
def test_a_clock_in_the_wrong_unit_stops_with_exit_2_writes_no_record_and_prints_no_value(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    _archive, out_dir, argv = build(tmp_path)
    out = out_dir / f"{command}.json"
    code = run.main([command, *swap_flag(argv, "--clock-unit", "ms"), "--out", str(out)])
    captured = capsys.readouterr()
    assert code == 2 and not out.exists() and not list(out_dir.iterdir())
    assert captured.out == "" and captured.err.startswith("horizon-zf1: ") and captured.err.count("\n") == 1
    assert_no_id(captured.err)
    assert "more than one day from the block time" in captured.err


@pytest.mark.parametrize("command", COMMANDS)
def test_an_unknown_clock_unit_is_refused_before_any_file_is_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    _archive, out_dir, argv = build(tmp_path)
    out = out_dir / f"{command}.json"
    code = run.main([command, *swap_flag(argv, "--clock-unit", "ns"), "--out", str(out)])
    captured = capsys.readouterr()
    assert code == 2 and not out.exists() and "clock unit is refused" in captured.err


@pytest.mark.parametrize("command", COMMANDS)
def test_no_price_column_is_ever_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    _archive, out_dir, argv = build(tmp_path)
    calls: list[Any] = []
    original = pq.ParquetFile.read_row_group

    def spy(self: pq.ParquetFile, i: int, columns: Any = None, *args: Any, **kwargs: Any) -> pa.Table:
        calls.append(columns)
        return original(self, i, columns, *args, **kwargs)

    monkeypatch.setattr(pq.ParquetFile, "read_row_group", spy)
    assert run.main([command, *argv, "--out", str(out_dir / "x.json")]) == 0
    assert calls
    for columns in calls:
        assert columns is not None and not set(columns) & set(data.PRICE_COLUMNS)


@pytest.mark.parametrize("command", COMMANDS)
def test_a_missing_sets_file_or_a_non_monday_span_first_stops_with_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    _archive, out_dir, argv = build(tmp_path)
    out = out_dir / "x.json"
    missing = tmp_path / "nowhere.json"
    assert run.main([command, *swap_flag(argv, "--sets", str(missing)), "--out", str(out)]) == 2
    assert not out.exists()
    capsys.readouterr()
    assert run.main([command, *swap_flag(argv, "--span-first", "2025-01-21"), "--out", str(out)]) == 2
    captured = capsys.readouterr()
    assert not out.exists() and "not a Monday" in captured.err


def test_a_sets_file_with_a_bad_role_is_refused_and_writes_no_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _archive, out_dir, argv = build(tmp_path)
    bad = write_sets(tmp_path, {"maker": {"P": ["20"]}}, name="bad.json")
    out = out_dir / "x.json"
    code = run.main(["accounts", *swap_flag(argv, "--sets", str(bad)), "--out", str(out)])
    assert code == 2 and not out.exists() and capsys.readouterr().err.startswith("horizon-zf1: ")


def boom_key(*_a: Any, **_k: Any) -> Any:
    raise KeyError(BASE + 3)


def force(monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    """Make code keyed by account of `command` raise a KeyError that holds an id."""
    if command == "types":
        monkeypatch.setattr(checks.TypeCheck, "_close_day", boom_key)
    elif command == "clocknull":
        monkeypatch.setattr(data, "filter_prints", boom_key)
    else:
        monkeypatch.setattr(checks, "merge_counts", boom_key)


@pytest.mark.parametrize("command", COMMANDS)
def test_an_error_of_another_class_that_holds_an_id_is_printed_by_its_class_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    _archive, out_dir, argv = build(tmp_path)
    out = out_dir / f"{command}.json"
    force(monkeypatch, command)
    code = run.main([command, *argv, "--out", str(out)])
    captured = capsys.readouterr()
    assert code == 2 and not out.exists() and not list(out_dir.iterdir())
    assert captured.out == "" and captured.err == "horizon-zf1: KeyError\n"
    assert_no_id(captured.err)


def test_the_last_net_of_main_reports_any_exception_by_class(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_argv: Any) -> int:
        raise KeyError(BASE + 1)

    monkeypatch.setattr(run, "run", boom)
    assert run.main([]) == 2
    assert capsys.readouterr().err == "horizon-zf1: KeyError\n"


def test_the_record_is_the_same_whatever_the_order_of_the_flags(tmp_path: Path) -> None:
    _archive, out_dir, argv = build(tmp_path)
    one, two = out_dir / "one.json", out_dir / "two.json"
    assert run.main(["accounts", *argv, "--out", str(one)]) == 0
    # the same arguments with the clock flags first give the same bytes
    clock = argv[-4:]
    assert run.main(["accounts", *clock, *argv[:-4], "--out", str(two)]) == 0
    assert one.read_bytes() == two.read_bytes()
    assert dt.date.fromisoformat(json.loads(one.read_text())["arguments"]["span_first"]) == SPAN_FIRST
