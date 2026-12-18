"""Tests of the `--excluded-months` option of the `spread` command (Part A1a) and of its parsing."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from horizon.zf1 import run, spread
from horizon.zf1.data import DataError
from tests.test_horizon_zf1_spread import (
    W_A,
    btc_minutes,
    eth_minutes,
    foo_minutes,
    run_cli,
    sol_minutes,
    spread_argv,
    three_weeks,
    week_of,
    y_of,
)


def without_months(argv: list[str]) -> list[str]:
    """`argv` with the `--excluded-months` option and its value removed."""
    at = argv.index("--excluded-months")
    return [*argv[:at], *argv[at + 2 :]]


def one_week(tmp_path: Path) -> tuple[list[str], Path, Path]:
    """The argument list of one judged week (without the option), its output file and the days for a direct call."""
    _days, manifest, sha, markets = week_of(
        tmp_path, {1: btc_minutes(), 2: eth_minutes(), 3: sol_minutes(), 4: foo_minutes()}
    )
    out = tmp_path / "rec" / "spread.json"
    return without_months(spread_argv(tmp_path, manifest, sha, markets, out)), out, manifest


def three_week_argv(tmp_path: Path, text: str) -> tuple[list[str], Path]:
    _days, manifest, sha, markets = three_weeks(tmp_path)
    out = tmp_path / "rec" / "three.json"
    argv = [
        "spread", "--fold-root", str(tmp_path), "--manifest", str(manifest), "--manifest-sha256", sha,
        "--markets", str(markets), "--span-first", "2025-01-20", "--days", "2025-01-20:2025-02-09",
        "--out", str(out), "--excluded-months", text,
    ]  # fmt: skip
    return argv, out


def test_the_parsing_of_the_option() -> None:
    assert run.parse_excluded_months("NONE") == ()
    assert run.parse_excluded_months("2025-02") == ("2025-02",)
    assert run.parse_excluded_months("2025-03,2025-02") == ("2025-03", "2025-02")


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("", "empty item"),
        ("2025-02,", "empty item"),
        (",2025-02", "empty item"),
        ("2025-02,,2025-03", "empty item"),
        ("2025-02,2025-02", "more than once"),
        ("2025-02,2025-03,2025-02", "more than once"),
        ("NONE,2025-02", "cannot be mixed"),
        ("2025-02,NONE", "cannot be mixed"),
        ("NONE,NONE", "cannot be mixed"),
        ("2025-13", "not a YYYY-MM month"),
        ("2025-1", "not a YYYY-MM month"),
        ("2025-02-01", "not a YYYY-MM month"),
        ("January", "not a YYYY-MM month"),
        ("none", "not a YYYY-MM month"),
        (" 2025-02", "not a YYYY-MM month"),
    ],
)
def test_the_parsing_refuses_each_bad_text(text: str, needle: str) -> None:
    with pytest.raises(DataError, match=needle):
        run.parse_excluded_months(text)


@pytest.mark.parametrize(
    ("text", "needle"),
    [("2025-1", "YYYY-MM"), ("2025-02,2025-02", "more than once"), ("", "empty item"), ("NONE,2025-02", "mixed")],
)
def test_the_command_refuses_a_bad_option_with_exit_code_2_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str, needle: str
) -> None:
    argv, out, _manifest = one_week(tmp_path)
    code, stdout, stderr = run_cli(capsys, [*argv, "--excluded-months", text])
    assert code == 2 and stdout == "" and stderr.startswith("horizon-zf1: ") and needle in stderr
    assert not out.exists()


def test_a_missing_option_is_the_usage_error_of_argparse(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv, out, _manifest = one_week(tmp_path)
    with pytest.raises(SystemExit) as info:
        run.main(argv)
    assert info.value.code == 2
    assert "--excluded-months" in capsys.readouterr().err
    assert not out.exists()


def test_the_record_with_none_is_byte_equal_to_a_direct_call_with_no_months(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv, out, manifest = one_week(tmp_path)
    code, stdout, stderr = run_cli(capsys, [*argv, "--excluded-months", "NONE"])
    assert code == 0 and stderr == ""
    direct = tmp_path / "direct" / "spread.json"
    days = [W_A + dt.timedelta(days=i) for i in range(7)]
    sha = argv[argv.index("--manifest-sha256") + 1]
    _path, digest = spread.run_spread(
        tmp_path,
        manifest,
        tmp_path / "markets.json",
        direct,
        manifest_sha256=sha,
        span_first=W_A,
        days=days,
        excluded_months=(),
    )
    assert out.read_bytes() == direct.read_bytes()
    assert stdout == f"{out}\t{digest}\n"
    assert json.loads(out.read_text())["arguments"]["excluded_months"] == []


def test_a_list_of_two_months_reaches_the_record_in_the_order_given(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv, out = three_week_argv(tmp_path, "2025-03,2025-02")
    code, _stdout, stderr = run_cli(capsys, argv)
    assert code == 0 and stderr == ""
    record = json.loads(out.read_text())
    assert record["arguments"]["excluded_months"] == ["2025-03", "2025-02"]
    # the weeks that touch February are not judged, so S_ref is that of the January week alone
    assert record["S_ref"] == pytest.approx(y_of(100)) and record["S_ref_market_weeks"] == 1


def test_one_month_through_the_command_equals_a_direct_call(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv, out = three_week_argv(tmp_path, "2025-02")
    code, _stdout, _stderr = run_cli(capsys, argv)
    assert code == 0
    days = [W_A + dt.timedelta(days=i) for i in range(21)]
    direct = tmp_path / "direct.json"
    spread.run_spread(
        tmp_path,
        tmp_path / "manifest.jsonl",
        tmp_path / "markets.json",
        direct,
        manifest_sha256=argv[argv.index("--manifest-sha256") + 1],
        span_first=W_A,
        days=days,
        excluded_months=("2025-02",),
    )
    assert out.read_bytes() == direct.read_bytes()


def test_the_command_stops_when_the_excluded_months_leave_no_judged_week(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv, out = three_week_argv(tmp_path, "2025-01,2025-02")
    code, stdout, stderr = run_cli(capsys, argv)
    assert code == 2 and stdout == "" and "S_ref is undefined" in stderr and not out.exists()
