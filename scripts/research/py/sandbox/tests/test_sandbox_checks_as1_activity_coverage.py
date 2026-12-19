"""Tests for sandbox.checks.as1_activity_coverage: the AS1 Stage 0 data check and input rule (build brief 62a, draft 2,
and its review fixes of build brief 62b, draft 1).

Every tree here is synthetic and lives under `tmp_path`. No real pull, export or data folder is read.

No test asserts any count of the real data.
"""

from __future__ import annotations

import ast
import csv
import hashlib
import json
import re
import socket
import stat
import zipfile
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from sandbox import EXPLORE_END_MS, HISTORY_END
from sandbox.bars import read_kline_file
from sandbox.checks import as1_activity_coverage as as1
from sandbox.checks.as1_activity_coverage import (
    COVERAGE_COLUMNS,
    EXPECTED_KLINE_HEADER,
    MONTHLY_BY_SYMBOL_COLUMNS,
    MONTHS,
    REASON_LATE,
    REASON_NO_MONTH,
    MonthCounts,
    MonthRow,
    apply_input_rule,
    first_usable_month,
    masked_months,
    meets_rule,
    meets_share,
    monthly_counts,
    parse_number,
    verdict_lines,
)
from sandbox.x1_universe import REQUIRED_COINS

DAY = 86_400_000
HEX_A = "a" * 64
HEX_B = "b" * 64
PERP_REASON = "exchange:perpetual-coin-usdt"
# The twelve names of brief 32a, written out here and not taken from the module, so that a change of the module's
# constant is seen by `test_1_the_expected_header_is_the_twelve_names_of_brief_32a` and by every fixture below.
KLINE_HEADER_NAMES = (
    "open_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "close_time",
    "quote_volume",
    "count",
    "taker_buy_volume",
    "taker_buy_quote_volume",
    "ignore",
)
KLINE_HEADER = ",".join(KLINE_HEADER_NAMES)
MARKING = "SANDBOX, exploration, no claim"
BAD_TEXT = "NOTANUMBER"
PRICE = "987.654"
BTC = "BTCUSDT"
ETH = "ETHUSDT"
CLOSED = "AS1 closed unrun"
REPLACEMENT_CHAR = chr(0xFFFD)
BYTE_ORDER_MARK = chr(0xFEFF)


def ms(year: int, month: int, day: int) -> int:
    return int(datetime(year, month, day, tzinfo=UTC).timestamp()) * 1000


def nth_day(year: int, month: int, day: int, offset: int) -> int:
    return ms(year, month, day) + offset * DAY


def month_of(t_ms: int) -> str:
    return datetime.fromtimestamp(t_ms // 1000, UTC).strftime("%Y-%m")


# ---- text and tree builders ----


def krow(
    t: int,
    *,
    v: str = "100",
    q: str = "1000",
    n: str = "7",
    p: str = "10.5",
    close: str | None = None,
    width: int = 12,
) -> str:
    """One kline row of twelve fields (field 8 is the trade count), cut to `width` fields when `width` is smaller."""
    close_text = str(t + DAY - 1) if close is None else close
    fields = [str(t), p, p, p, p, v, close_text, q, n, "50", "500", "0"]
    return ",".join(fields[:width])


def kline_text(rows: Sequence[str], header: str | None = KLINE_HEADER) -> str:
    lines = ([header] if header is not None else []) + list(rows)
    return "\n".join(lines) + "\n"


@dataclass
class F:
    """One file of a synthetic pull. `rows` is what the manifest says, by default the number of data lines."""

    symbol: str
    period: str
    text: str | bytes
    rows: int | None = None

    def manifest_rows(self) -> int:
        if self.rows is not None:
            return self.rows
        if isinstance(self.text, bytes):
            return 0
        return sum(1 for line in self.text.splitlines() if line[:1].isdigit())


def file_key(f: F, pull_id: str = "um-1d") -> str:
    return f"data/{pull_id}/{f.symbol}/{f.symbol}-{f.period}.zip"


def write_pull(root: Path, files: Sequence[F], pull_id: str = "um-1d", dataset: str | None = None) -> None:
    root.mkdir(parents=True)
    symbols = sorted({f.symbol for f in files})
    plan = {"dataset": dataset or pull_id, "historyEnd": HISTORY_END, "symbols": [{"symbol": s} for s in symbols]}
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    manifest = []
    for f in files:
        key = file_key(f, pull_id)
        manifest.append({"key": key, "symbol": f.symbol, "period": f.period, "rows": f.manifest_rows()})
        path = root.joinpath("zips", *key.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(f.text, bytes):
            path.write_bytes(f.text)
        else:
            with zipfile.ZipFile(path, "w") as zf:
                zf.writestr(f"{f.symbol}-{f.period}.csv", f.text)
    (root / "manifest.jsonl").write_text("".join(json.dumps(m) + "\n" for m in manifest), encoding="utf-8")


def build_tree(base: Path, files: Sequence[F], dataset: str | None = None) -> Path:
    """The folder that holds the `um-1d` pull folder and nothing else."""
    pulls = base / "pulls"
    write_pull(pulls / "um-1d", files, dataset=dataset)
    return pulls


def write_classes(path: Path, excluded: Sequence[str] = (), extra_kept: Sequence[str] = ()) -> Path:
    folders: dict[str, Any] = {s: {"include": True, "reason": PERP_REASON, "excluded": False} for s in REQUIRED_COINS}
    for symbol in extra_kept:
        folders[symbol] = {"include": True, "reason": "x", "excluded": False}
    for symbol in excluded:
        folders[symbol] = {"include": False, "reason": "x", "excluded": True}
    body = {
        "exchangeInfoSha256": HEX_A,
        "constantsSource": "scripts/research/universe-source.ts",
        "constantsSourceSha256": HEX_B,
        "folders": folders,
    }
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def monthly_files(symbol: str, rows: dict[int, str], header: str | None = KLINE_HEADER) -> list[F]:
    """One monthly file per month of the keys of `rows` (time to row text)."""
    by_month: dict[str, list[str]] = {}
    for t in sorted(rows):
        by_month.setdefault(month_of(t), []).append(rows[t])
    return [F(symbol, period, kline_text(chunk, header)) for period, chunk in sorted(by_month.items())]


@dataclass
class Run:
    code: int
    stdout: str
    stderr: str
    out: Path

    def table(self, name: str) -> list[dict[str, str]]:
        lines = [
            line for line in (self.out / name).read_text(encoding="utf-8").splitlines() if not line.startswith("#")
        ]
        return list(csv.DictReader(lines))

    def coverage(self, symbol: str) -> dict[str, int]:
        (row,) = [r for r in self.table("coverage.csv") if r["symbol"] == symbol]
        return {k: int(v) for k, v in row.items() if k != "symbol"}

    def months(self, symbol: str) -> dict[str, tuple[int, int, int, int]]:
        return {
            r["month"]: (
                int(r["barDays"]),
                int(r["avolUsableDays"]),
                int(r["atsUsableDays"]),
                int(r["vretUsableDays"]),
            )
            for r in self.table("monthly_by_symbol.csv")
            if r["symbol"] == symbol
        }

    def outputs(self) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in sorted(self.out.iterdir())}

    def everything(self) -> str:
        """Stdout, stderr and every output file as one text."""
        files = "".join(data.decode("utf-8") for data in self.outputs().values()) if self.out.exists() else ""
        return self.stdout + self.stderr + files

    def visible(self) -> str:
        """`everything` with the 64 hexadecimal characters of each sha256 line of `count` taken out of stdout.

        A digest is hex and may hold any digits, so it is the one thing removed. Only a stdout line in the exact form
        the program prints (`<out folder>/<output name> sha256 <64 hex>`) is touched, and the rest of that line stays.
        Stderr and every output file are kept whole, and so is any other stdout line, whatever it holds.
        """
        prefixes = "|".join(re.escape(f"{self.out / name} sha256 ") for name in as1.OUTPUT_NAMES)
        digest_line = re.compile(f"(?:{prefixes})[0-9a-f]{{64}}")
        shown = [line[:-64] if digest_line.fullmatch(line) else line for line in self.stdout.splitlines()]
        files = "".join(data.decode("utf-8") for data in self.outputs().values()) if self.out.exists() else ""
        return "\n".join(shown) + "\n" + self.stderr + files


def run_count(
    capsys: pytest.CaptureFixture[str], pulls: Path, out: Path, classes: Path, *, command: str = "count"
) -> Run:
    capsys.readouterr()
    code = as1.main([command, "--pulls", str(pulls), "--out", str(out), "--classes", str(classes)])
    captured = capsys.readouterr()
    return Run(code, captured.out, captured.err, out)


def go(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    files: Sequence[F],
    *,
    excluded: Sequence[str] = (),
    extra_kept: Sequence[str] = (),
    name: str = "run",
) -> Run:
    base = tmp_path / name
    base.mkdir()
    pulls = build_tree(base, files)
    classes = write_classes(base / "classes.json", excluded, extra_kept)
    return run_count(capsys, pulls, base / "out", classes)


def run_rule(capsys: pytest.CaptureFixture[str], stage0: Path, classes: Path, out: Path) -> Run:
    capsys.readouterr()
    code = as1.main(["rule", "--stage0", str(stage0), "--classes", str(classes), "--out", str(out)])
    captured = capsys.readouterr()
    return Run(code, captured.out, captured.err, out)


class _Recorder(zipfile.ZipFile):
    opened: list[str] = []

    def __init__(self, file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> None:
        if mode == "r":
            _Recorder.opened.append(str(file))
        super().__init__(file, mode, *args, **kwargs)


def _stamp(rows: list[str]) -> dict[int, str]:
    """Give each row text its own day of 2024-01 as time (the rows are built with time 0)."""
    out = {}
    for i, text in enumerate(rows):
        t = nth_day(2024, 1, 1, i)
        out[t] = str(t) + text[1:]
    return out


def _one_row_each(rows: list[str]) -> list[F]:
    return monthly_files(BTC, _stamp(rows))


# ---- 1. header ----


def _btc_three(headers: Sequence[str | None]) -> list[F]:
    files = []
    for i, header in enumerate(headers):
        t = nth_day(2024, i + 1, 1, 0)
        files.append(F(BTC, f"2024-{i + 1:02d}", kline_text([krow(t)], header)))
    return files


def test_1_header_match_with_some_files_without_a_name_line(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    run = go(capsys, tmp_path, _btc_three([KLINE_HEADER, None, KLINE_HEADER]))
    assert run.code == 0, run.stderr
    assert (
        run.stdout.splitlines()[0]
        == "kline header check: match, files with another header 0, files with no name line 1"
    )
    assert run.stdout.splitlines()[1] == MARKING
    assert "name lines: 1 distinct" in run.stdout
    assert f"name line, files 2: {KLINE_HEADER}" in run.stdout


def test_1_the_expected_header_is_the_twelve_names_of_brief_32a() -> None:
    assert len(KLINE_HEADER_NAMES) == 12
    assert tuple(EXPECTED_KLINE_HEADER) == KLINE_HEADER_NAMES
    assert as1.ROW_WIDTH == 12


def test_1_header_with_fields_four_and_five_swapped_differs_and_is_printed(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    names = list(KLINE_HEADER_NAMES)
    names[4], names[5] = names[5], names[4]
    swapped = ",".join(names)
    run = go(capsys, tmp_path, _btc_three([KLINE_HEADER, swapped, None]))
    assert run.code == 0, run.stderr
    assert (
        run.stdout.splitlines()[0]
        == "kline header check: differs, files with another header 1, files with no name line 1"
    )
    assert f"name line, files 1: {swapped}" in run.stdout
    assert "name lines: 2 distinct" in run.stdout


def test_1_a_first_line_with_numbers_is_counted_not_printed_and_not_leaked(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    run = go(capsys, tmp_path, _btc_three(["abc,987.654,876.543", KLINE_HEADER, None]))
    assert run.code == 0, run.stderr
    assert run.stdout.splitlines()[0].startswith("kline header check: differs, files with another header 1,")
    assert "name line, files 1: not printed" in run.stdout
    everything = run.everything()
    assert "987.654" not in everything
    assert "876.543" not in everything


def test_1_no_file_with_a_name_line_gives_the_third_word(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    run = go(capsys, tmp_path, _btc_three([None, None, None]))
    assert run.code == 0, run.stderr
    assert run.stdout.splitlines()[0] == (
        "kline header check: no name line, files with another header 0, files with no name line 3"
    )
    assert "name lines: 0 distinct" in run.stdout


def test_1_names_of_eleven_and_of_thirteen_differ(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    eleven = ",".join(KLINE_HEADER_NAMES[:-1])
    thirteen = ",".join((*KLINE_HEADER_NAMES, "extra"))
    for name, header in (("eleven", eleven), ("thirteen", thirteen)):
        run = go(capsys, tmp_path, _btc_three([KLINE_HEADER, header, None]), name=name)
        assert run.code == 0, run.stderr
        assert run.stdout.splitlines()[0].startswith("kline header check: differs, files with another header 1,")
        assert f"name line, files 1: {header}" in run.stdout


def test_1_a_later_line_that_is_not_a_time_is_a_hard_error(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    t = nth_day(2024, 1, 1, 0)
    text = kline_text([krow(t), "BADTIME77,1,2,3,4,5,6,7,8,9,10,0", krow(t + DAY)])
    run = go(capsys, tmp_path, [F(BTC, "2024-01", text)])
    assert run.code == 2
    assert run.stdout == ""
    assert run.stderr.startswith("error: DataError")
    assert "BADTIME77" not in run.stderr


def test_1_many_distinct_name_lines_are_limited_to_ten(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    headers = [f"alpha{i},beta" for i in range(12)]
    files = [
        F(BTC, f"2024-{i + 1:02d}", kline_text([krow(nth_day(2024, i + 1, 1, 0))], h)) for i, h in enumerate(headers)
    ]
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    assert "name lines: 12 distinct" in run.stdout
    assert sum(1 for line in run.stdout.splitlines() if line.startswith("name line, files")) == 10
    assert "and 2 more distinct name lines not shown" in run.stdout


def test_1_the_width_total_counts_every_kept_row_that_is_not_twelve_fields(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    january = kline_text(
        [
            krow(ms(2024, 1, 1), width=10),  # narrower than 12
            krow(ms(2024, 1, 2)) + ",extra",  # wider than 12
            krow(ms(2024, 1, 3)) + ",",  # a trailing comma makes a 13th, empty field
            krow(ms(2024, 1, 4)),  # twelve fields, not counted
        ]
    )
    december = kline_text([krow(ms(2024, 12, 31)), f"{EXPLORE_END_MS},1,2"])  # the cut row is not counted
    run = go(capsys, tmp_path, [F(BTC, "2024-01", january), F(BTC, "2024-12", december)])
    assert run.code == 0, run.stderr
    (line,) = [x for x in run.stdout.splitlines() if x.startswith("um-1d: files")]
    assert line.endswith("rows cut at the seal 1, manifest rows differ 0, rows with a field count other than 12 3")
    assert run.coverage(BTC)["rows"] == 5


# ---- 2. no bar, volume other ----


def test_2_zero_volume_is_no_bar_and_damaged_volume_is_other(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    volumes = ["0", "nan", "", "-5", "inf", "100"]
    rows = {nth_day(2024, 1, 1, i): krow(nth_day(2024, 1, 1, i), v=v) for i, v in enumerate(volumes)}
    run = go(capsys, tmp_path, monthly_files(BTC, rows))
    assert run.code == 0, run.stderr
    cov = run.coverage(BTC)
    assert (cov["rows"], cov["volumeZero"], cov["volumeOther"], cov["barRows"]) == (6, 1, 4, 1)
    assert cov["rows"] == cov["volumeZero"] + cov["volumeOther"] + cov["barRows"]
    assert (cov["quoteVolumeUsable"], cov["tradesPositive"], cov["atsUsable"]) == (1, 1, 1)
    assert run.months(BTC)["2024-01"] == (1, 1, 1, 1)
    assert "volume zero 1, volume other 4, bars 1" in run.stdout


# ---- 3. the classes of quoteVolume (3a), of trades (3b) and the ats rule (3c) ----

QUOTE_CLASSES = ("quoteVolumeMissing", "quoteVolumeNegative", "quoteVolumeZero", "quoteVolumeUsable")
TRADES_CLASSES = ("tradesMissing", "tradesNegative", "tradesZero", "tradesPositive")


def test_3a_quote_volume_classes_one_row_each(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    rows = [
        krow(0, width=7),  # field 7 absent
        krow(0, q=""),  # blank
        krow(0, q="abc"),  # text
        krow(0, q="inf"),  # not finite
        krow(0, q='""'),  # the quoted empty text
        krow(0, q="-1"),  # negative
        krow(0, q="0"),  # zero
        krow(0, q="1000"),  # usable
    ]
    run = go(capsys, tmp_path, _one_row_each(rows))
    assert run.code == 0, run.stderr
    cov = run.coverage(BTC)
    assert cov["barRows"] == 8
    assert [cov[name] for name in QUOTE_CLASSES] == [5, 1, 1, 1]
    assert sum(cov[name] for name in QUOTE_CLASSES) == cov["barRows"]
    # Every row has a positive whole trade count, except the row with field 7 absent: field 8 follows field 7 in the
    # row, so a row that ends before field 7 has no trade count either.
    assert [cov[name] for name in TRADES_CLASSES] == [1, 0, 0, 7]
    assert sum(cov[name] for name in TRADES_CLASSES) == cov["barRows"]
    assert cov["tradesNotWhole"] == 0
    assert cov["atsUsable"] == 1
    assert run.months(BTC)["2024-01"] == (8, 1, 1, 1)  # only the usable row counts, for avol and for vret alike
    assert "quote volume on bars: missing 5, negative 1, zero 1, usable 1" in run.stdout
    assert (
        "trades on bars: missing 1, negative 0, zero 0, above zero 7, not a whole number 0, usable for ats 1"
        in run.stdout
    )


def test_3b_trades_classes_one_row_each(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    rows = [
        krow(0, width=8),  # field 8 absent
        krow(0, n=""),  # blank
        krow(0, n="abc"),  # text
        krow(0, n="inf"),  # not finite
        krow(0, n='""'),  # the quoted empty text
        krow(0, n="-1"),  # negative: one row
        krow(0, n="0"),  # zero: two rows, so the counts of `tradesZero` and `tradesNegative` are not equal
        krow(0, n="0.0"),  # zero
        krow(0, n="7"),  # positive whole
        krow(0, n="2.5"),  # positive, not whole
    ]
    run = go(capsys, tmp_path, _one_row_each(rows))
    assert run.code == 0, run.stderr
    cov = run.coverage(BTC)
    assert cov["barRows"] == 10
    assert [cov[name] for name in TRADES_CLASSES] == [5, 1, 2, 2]
    assert cov["tradesNegative"] != cov["tradesZero"]
    assert sum(cov[name] for name in TRADES_CLASSES) == cov["barRows"]
    assert cov["tradesNotWhole"] == 1
    # Every row has quote volume above zero.
    assert [cov[name] for name in QUOTE_CLASSES] == [0, 0, 0, 10]
    assert sum(cov[name] for name in QUOTE_CLASSES) == cov["barRows"]
    # The row with a trade count of 2.5 still counts for ats: the whole-number count is in no rule.
    assert cov["atsUsable"] == 2
    assert run.months(BTC)["2024-01"] == (10, 10, 2, 10)
    assert "quote volume on bars: missing 0, negative 0, zero 0, usable 10" in run.stdout
    assert (
        "trades on bars: missing 5, negative 1, zero 2, above zero 2, not a whole number 1, usable for ats 2"
        in run.stdout
    )


def test_3c_ats_needs_both_fields_and_a_swap_of_fields_7_and_8_changes_the_counts(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    rows = [
        krow(0, q="1000", n="0"),  # Q usable, N zero
        krow(0, q="0", n="500"),  # Q zero, N positive
        krow(0, q="1000", n="500"),  # both usable
        krow(0, q="1000", width=8),  # Q usable, N missing
    ]
    run = go(capsys, tmp_path, _one_row_each(rows))
    assert run.code == 0, run.stderr
    cov = run.coverage(BTC)
    assert (cov["quoteVolumeUsable"], cov["tradesPositive"], cov["atsUsable"]) == (3, 2, 1)
    assert run.months(BTC)["2024-01"] == (4, 3, 1, 3)  # avol 3, ats 1, vret 3


# ---- 8. the seal ----


def test_8_sealed_files_are_never_opened_and_a_sealed_row_is_cut_unread(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sealed_row = f"{EXPLORE_END_MS},p,p,p,p,{BAD_TEXT},c,{BAD_TEXT},{BAD_TEXT},{BAD_TEXT},{BAD_TEXT},0"
    december = kline_text([krow(ms(2024, 12, 30)), krow(ms(2024, 12, 31)), sealed_row])
    files = [
        F(BTC, "2024-12", december),
        F(BTC, "2025-01", b"not a zip"),
        F(BTC, "2025-01-01", b"\xff\xfe invalid bytes"),
    ]
    received: list[str] = []
    real = as1.parse_number

    def record(text: str) -> float:
        received.append(text)
        return real(text)

    _Recorder.opened = []
    monkeypatch.setattr(zipfile, "ZipFile", _Recorder)
    monkeypatch.setattr(as1, "parse_number", record)
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    assert len(_Recorder.opened) == 1
    assert _Recorder.opened[0].endswith("BTCUSDT-2024-12.zip")
    assert BAD_TEXT not in received
    assert len(received) == 6  # two kept rows, three converted fields each
    assert "not opened (named 2025-01 or later) 2, rows cut at the seal 1, manifest rows differ 0" in run.stdout
    assert "in scope opened 1" in run.stdout
    cov = run.coverage(BTC)
    assert (cov["rows"], cov["barRows"]) == (2, 2)
    everything = run.everything()
    for word in ("2025-01-01", str(EXPLORE_END_MS), BAD_TEXT):
        assert word not in everything


def test_8_a_sealed_row_with_too_few_fields_cannot_stop_the_run(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    text = kline_text([krow(ms(2024, 12, 31)), f"{EXPLORE_END_MS},1,2", f"{EXPLORE_END_MS + DAY}"])
    run = go(capsys, tmp_path, [F(BTC, "2024-12", text)])
    assert run.code == 0, run.stderr
    assert "rows cut at the seal 2" in run.stdout
    assert run.coverage(BTC)["rows"] == 1


def test_8_a_short_row_before_the_seal_is_a_hard_error(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    text = kline_text([krow(ms(2024, 12, 30)), f"{ms(2024, 12, 31)},1,2,3,4"])
    run = go(capsys, tmp_path, [F(BTC, "2024-12", text)])
    assert run.code == 2
    assert run.stdout == ""
    assert run.stderr.startswith("error: DataError")


def test_8_a_permission_error_is_a_hard_error_that_names_no_path(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise PermissionError(13, "Permission denied", str(args[0]))

    base = tmp_path / "perm"
    base.mkdir()
    pulls = build_tree(base, [F(BTC, "2024-01", kline_text([krow(ms(2024, 1, 1))]))])
    classes = write_classes(base / "c.json")
    monkeypatch.setattr(zipfile, "ZipFile", refuse)
    run = run_count(capsys, pulls, base / "out", classes)
    assert run.code == 2
    assert run.stdout == ""
    assert run.stderr.strip() == "error: PermissionError"


def test_8_a_corrupt_file_exits_2_with_the_class_only(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    run = go(capsys, tmp_path, [F(BTC, "2024-01", b"not a zip", rows=1)])
    assert run.code == 2
    assert run.stdout == ""
    assert run.stderr.strip() == "error: BadZipFile"


def _set_manifest_rows(pulls: Path, key: str, value: Any) -> None:
    path = pulls / "um-1d" / "manifest.jsonl"
    items = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert any(item["key"] == key for item in items)
    for item in items:
        if item["key"] == key:
            item["rows"] = value
    path.write_text("".join(json.dumps(item) + "\n" for item in items), encoding="utf-8")


def test_8_manifest_rows_differ_counts_a_changed_count_and_a_line_without_an_integer(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    base = tmp_path / "differ"
    base.mkdir()
    changed = F(BTC, "2024-01", kline_text([krow(ms(2024, 1, 1)), krow(ms(2024, 1, 2))]), rows=3)
    # The manifest counts the data lines of the file, the cut row included, so this file does not differ.
    with_cut = F(BTC, "2024-12", kline_text([krow(ms(2024, 12, 31)), f"{EXPLORE_END_MS},1,2"]), rows=2)
    equal = F(BTC, "2024-02", kline_text([krow(ms(2024, 2, 1))]), rows=1)
    no_integer = F(ETH, "2024-01", kline_text([krow(ms(2024, 1, 1))]))
    pulls = build_tree(base, [changed, with_cut, equal, no_integer])
    _set_manifest_rows(pulls, file_key(no_integer), "many")
    run = run_count(capsys, pulls, base / "out", write_classes(base / "c.json"))
    assert run.code == 0, run.stderr
    (line,) = [x for x in run.stdout.splitlines() if x.startswith("um-1d: files")]
    assert "rows cut at the seal 1, manifest rows differ 2, rows with" in line


@pytest.mark.parametrize("kind", ["two_entries", "invalid_utf8"])
def test_8_a_two_entry_zip_and_an_opened_file_that_is_not_utf8_stop_the_run_and_quote_nothing(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, kind: str
) -> None:
    base = tmp_path / kind
    base.mkdir()
    f = F(BTC, "2024-01", kline_text([krow(ms(2024, 1, 1))]))
    pulls = build_tree(base, [f])
    path = pulls.joinpath("um-1d", "zips", *file_key(f).split("/"))
    marker = "MARKERTEXT"
    good = kline_text([krow(ms(2024, 1, 1), p=PRICE)])
    with zipfile.ZipFile(path, "w") as zf:
        if kind == "two_entries":
            zf.writestr("first_entry.csv", good)
            zf.writestr("second_entry.csv", good)
        else:
            zf.writestr("only_entry.csv", good.encode("utf-8") + b"\xff\xfe" + marker.encode("ascii") + b"\n")
    run = run_count(capsys, pulls, base / "out", write_classes(base / "c.json"))
    assert run.code == 2
    assert run.stdout == ""
    assert run.stderr.startswith("error: DataError:")
    assert not run.out.exists()
    for text in (marker, PRICE, "entry.csv", "\xff", REPLACEMENT_CHAR, "0xff", "codec"):
        assert text not in run.stderr


# ---- 9. scope ----


def test_9_excluded_unlisted_and_sealed_only_symbols(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = kline_text([krow(ms(2024, 1, 1))])
    files = [
        F(BTC, "2024-01", good),
        F("ZZZUSDT", "2024-01", b"not a zip", rows=1),  # excluded: never opened
        F(ETH, "2025-01", b"not a zip", rows=1),  # included, only a sealed file
    ]
    _Recorder.opened = []
    monkeypatch.setattr(zipfile, "ZipFile", _Recorder)
    run = go(capsys, tmp_path, files, excluded=["ZZZUSDT"])
    assert run.code == 0, run.stderr
    assert len(_Recorder.opened) == 1
    assert (
        f"included symbols {len(REQUIRED_COINS)}, with a period before 2025 1, without {len(REQUIRED_COINS) - 1}"
        in run.stdout
    )
    assert "not opened (named 2025-01 or later) 1" in run.stdout
    assert [r["symbol"] for r in run.table("coverage.csv")] == [BTC]
    everything = run.everything()
    assert "ZZZUSDT" not in everything
    assert ETH not in everything
    assert "files 3," in run.stdout


def _append_manifest_line(pulls: Path, key: str, symbol: str, period: str) -> None:
    path = pulls / "um-1d" / "manifest.jsonl"
    line = json.dumps({"key": key, "symbol": symbol, "period": period, "rows": 1})
    path.write_text(path.read_text(encoding="utf-8") + line + "\n", encoding="utf-8")


@pytest.mark.parametrize("kind", ["same_symbol_under_a_sealed_period", "one_key_under_two_symbols"])
def test_9_a_key_listed_twice_in_the_manifest_is_refused_before_any_archive_is_opened(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    base = tmp_path / kind
    base.mkdir()
    december = F(BTC, "2024-12", kline_text([krow(ms(2024, 12, 31))]))
    january = F(BTC, "2024-01", kline_text([krow(ms(2024, 1, 1))]))
    pulls = build_tree(base, [december, january])
    if kind == "same_symbol_under_a_sealed_period":
        # One key listed under 2024-12 and again under 2025-01 for the same symbol: the planner would open the file for
        # its first listing and only count the second as not opened.
        _append_manifest_line(pulls, file_key(december), BTC, "2025-01")
    else:
        _append_manifest_line(pulls, file_key(january), ETH, "2024-01")
    _Recorder.opened = []
    monkeypatch.setattr(zipfile, "ZipFile", _Recorder)
    run = run_count(capsys, pulls, base / "out", write_classes(base / "c.json"))
    assert (run.code, run.stdout) == (2, "")
    assert run.stderr.strip() == "bad input: the manifest lists a key more than once"
    assert _Recorder.opened == []
    assert not run.out.exists()
    for text in (BTC, ETH, "2024", "2025", "data/"):  # no key, symbol or period is named
        assert text not in run.stderr


@pytest.mark.parametrize(
    ("kind", "refusal"),
    [
        ("moved_to_a_sealed_period", "a key the plan opens is listed under a sealed period"),
        ("moved_to_another_symbol", "a key the plan opens is not listed under an earlier period of its symbol"),
        ("dropped", "a key the plan opens is not listed under an earlier period of its symbol"),
    ],
)
def test_9_a_manifest_changed_after_the_plan_is_refused_before_any_archive_is_opened(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, refusal: str
) -> None:
    """The check of repeated keys reads the manifest a second time, and a key the plan opens must be listed there too.

    The second read is replaced by one where the key of the 2024-12 file is listed once only: under 2025-01, under
    another symbol, or not at all. No key is listed twice, so only the comparison with the plan can refuse it.
    """
    base = tmp_path / kind
    base.mkdir()
    december = F(BTC, "2024-12", kline_text([krow(ms(2024, 12, 31))]))
    january = F(BTC, "2024-01", kline_text([krow(ms(2024, 1, 1))]))
    pulls = build_tree(base, [december, january])
    moved = file_key(december)
    first_read = as1.open_pull

    def second_read(directory: str | Path) -> Any:
        pull = first_read(directory)
        files = {symbol: tuple(p for p in pairs if p[1] != moved) for symbol, pairs in pull.files.items()}
        if kind == "moved_to_a_sealed_period":
            files[BTC] += (("2025-01", moved),)
        elif kind == "moved_to_another_symbol":
            files[ETH] = (("2024-12", moved),)
        return replace(pull, files=files)

    monkeypatch.setattr(as1, "open_pull", second_read)
    _Recorder.opened = []
    monkeypatch.setattr(zipfile, "ZipFile", _Recorder)
    run = run_count(capsys, pulls, base / "out", write_classes(base / "c.json"))
    assert (run.code, run.stdout) == (2, "")
    assert run.stderr.strip() == f"bad input: {refusal}"
    assert _Recorder.opened == []
    assert not run.out.exists()
    for text in (BTC, ETH, "2024", "2025", "data/"):  # no key, symbol or period is named
        assert text not in run.stderr


def test_9_an_included_symbol_in_scope_that_starts_with_a_hash_is_refused_before_any_file_is_opened(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hash_symbol = "#ABCUSDT"
    good = kline_text([krow(ms(2024, 1, 1))])
    _Recorder.opened = []
    monkeypatch.setattr(zipfile, "ZipFile", _Recorder)
    run = go(capsys, tmp_path, [F(BTC, "2024-01", good), F(hash_symbol, "2024-01", good)], extra_kept=[hash_symbol])
    assert (run.code, run.stdout) == (2, "")
    assert run.stderr.strip() == "bad input: an included symbol in scope starts with the comment character"
    assert _Recorder.opened == []
    assert not run.out.exists()
    assert hash_symbol not in run.stderr
    # The same symbol with only a sealed file is not in scope (it is only counted as without a period before 2025).
    sealed = go(
        capsys,
        tmp_path,
        [F(BTC, "2024-01", good), F(hash_symbol, "2025-01", b"not a zip", rows=1)],
        extra_kept=[hash_symbol],
        name="sealed_only",
    )
    assert sealed.code == 0, sealed.stderr
    assert [r["symbol"] for r in sealed.table("coverage.csv")] == [BTC]


# ---- 10. value discipline ----

# Distinctive values of fields 5, 7 and 8 of the kept rows: none of them may reach stdout, stderr or an output file.
KEPT_VALUES = (
    "456789.25",
    "7654321.5",
    "987123",
    "456790.25",
    "987124",
    "456791.25",
    "7654323.5",
    "456792.25",
    "456793.25",
    "7654325.5",
    "987125",
)
CUT_VALUES = ("997001", "997002", "997003", "997004", "997005")


def _dirty_row(
    t: int, v: str, q: str | None = None, n: str | None = None, *, p: str = BAD_TEXT, close: str = BAD_TEXT
) -> str:
    """A row whose fields 1 to 4, 6, 9, 10 and 11 hold text. `q` None ends it at field 6, `n` None at field 7."""
    fields = [str(t), p, p, p, p, v, close]
    if q is not None:
        fields.append(q)
        if n is not None:
            fields += [n, BAD_TEXT, BAD_TEXT, BAD_TEXT]
    return ",".join(fields)


def _discipline_files() -> tuple[list[F], list[str]]:
    """Two files. The first has text in every field that is not read, the second has real prices."""
    t1, t2, t3, t4 = (ms(2024, 1, d) for d in (1, 2, 3, 4))
    jan = kline_text(
        [
            _dirty_row(t1, "456789.25", "7654321.5", "987123"),
            _dirty_row(t2, "456790.25", "", "987124"),  # quote volume blank
            _dirty_row(t3, "456791.25", "7654323.5"),  # trades absent
            _dirty_row(t4, "456792.25"),  # quote volume and trades absent
        ]
    )
    feb_t = ms(2024, 2, 1)
    cut_row = ",".join([str(EXPLORE_END_MS), PRICE, PRICE, PRICE, PRICE, *CUT_VALUES, "0"])
    feb = kline_text(
        [
            _dirty_row(feb_t, "456793.25", "7654325.5", "987125", p=PRICE, close=str(feb_t + DAY - 1)),
            cut_row,
        ]
    )
    expected = [
        "456789.25",
        "7654321.5",
        "987123",
        "456790.25",
        "",
        "987124",
        "456791.25",
        "7654323.5",
        "",
        "456792.25",
        "",
        "",
        "456793.25",
        "7654325.5",
        "987125",
    ]
    return [F(BTC, "2024-01", jan), F(BTC, "2024-02", feb)], expected


def test_10_only_three_fields_of_each_kept_row_are_converted(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files, expected = _discipline_files()
    received: list[str] = []
    real = as1.parse_number

    def record(text: str) -> float:
        received.append(text)
        return real(text)

    monkeypatch.setattr(as1, "parse_number", record)
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    assert Counter(received) == Counter(expected)
    for text in (BAD_TEXT, PRICE, str(ms(2024, 2, 1) + DAY - 1), *CUT_VALUES):
        assert text not in received
    visible = run.visible()
    for text in (BAD_TEXT, PRICE, *KEPT_VALUES, *CUT_VALUES):
        assert text not in visible
    cov = run.coverage(BTC)
    assert cov["rows"] == 5
    assert (cov["barRows"], cov["quoteVolumeMissing"], cov["quoteVolumeUsable"]) == (5, 2, 3)
    assert (cov["tradesMissing"], cov["tradesPositive"], cov["atsUsable"]) == (2, 3, 2)


def test_10_the_leak_view_removes_only_the_digest_of_a_sha256_line_and_scans_the_rest_whole(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "coverage.csv").write_text("987124 in an output file with sha256 on its line\n", encoding="utf-8")
    digest = "0123456789" * 6 + "abcd"
    stdout = "\n".join(
        [
            f"{out / 'coverage.csv'} sha256 {digest}",  # the exact form the program prints: only the digest goes
            f"{out / 'coverage.csv'} sha256 {digest} 987125",  # the same form with a trailing value: kept whole
            f"{out / 'other.csv'} sha256 {digest}",  # another path: kept whole
            "diagnostic sha256 987123",  # the marker with a value: kept whole
        ]
    )
    visible = Run(0, stdout, "stderr sha256 987126", out).visible()
    lines = visible.splitlines()
    assert lines[0] == f"{out / 'coverage.csv'} sha256 "
    assert lines[1] == f"{out / 'coverage.csv'} sha256 {digest} 987125"
    assert lines[2] == f"{out / 'other.csv'} sha256 {digest}"
    assert lines[3] == "diagnostic sha256 987123"
    assert "stderr sha256 987126" in visible
    assert "987124 in an output file with sha256 on its line" in visible


def test_10_the_source_has_one_conversion_and_no_other_route() -> None:
    source = Path(as1.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    spans = [
        (n.lineno, n.end_lineno) for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "parse_number"
    ]
    assert len(spans) == 1
    calls = [
        n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "float"
    ]
    assert len(calls) == 1
    assert spans[0][0] <= calls[0].lineno <= (spans[0][1] or 0)
    for word in ("float64", "astype", "to_numeric", "fromstring", "genfromtxt", "loadtxt"):
        assert word not in source


# `int(` may only cast counts (numpy sums and sizes in `classify_rows`, the digits of a CSV count in `_whole`).
INT_CALL_FUNCTIONS = frozenset({"classify_rows", "_whole"})
FORBIDDEN_CALL_NAMES = frozenset(
    {"complex", "Decimal", "Fraction", "double", "float32", "float16", "float64", "longdouble", "loads"}
)
FLOAT_DTYPE = re.compile(r"float|double|complex|^[<>=|]?[fdeg]\d*$", re.IGNORECASE)


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return ""


def _dtype_name(value: ast.expr) -> str:
    if isinstance(value, ast.Name):
        return value.id
    if isinstance(value, ast.Attribute):
        return value.attr
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return value.value
    return ""


class _ConversionScan(ast.NodeVisitor):
    """Collects every call that converts text or a count to a number outside the places that are allowed."""

    def __init__(self) -> None:
        self.stack: list[str] = []
        self.violations: list[str] = []

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    def visit_Call(self, node: ast.Call) -> None:
        name = _call_name(node)
        where = self.stack[-1] if self.stack else "<module>"
        if name == "float" and where != "parse_number":
            self.violations.append(f"float( in {where}")
        elif name == "int" and where not in INT_CALL_FUNCTIONS:
            self.violations.append(f"int( in {where}")
        elif name in FORBIDDEN_CALL_NAMES:
            self.violations.append(f"{name}( in {where}")
        for keyword in node.keywords:
            if keyword.arg == "dtype" and FLOAT_DTYPE.search(_dtype_name(keyword.value)):
                self.violations.append(f"dtype={_dtype_name(keyword.value)} in {where}")
        self.generic_visit(node)


def conversion_violations(source: str) -> list[str]:
    scan = _ConversionScan()
    scan.visit(ast.parse(source))
    return scan.violations


def test_10_no_second_conversion_route_in_the_module() -> None:
    source = Path(as1.__file__).read_text(encoding="utf-8")
    assert conversion_violations(source) == []


def test_10_the_conversion_scan_catches_a_second_route_and_allows_the_known_ones() -> None:
    allowed = (
        "def parse_number(text):\n    return float(text)\n"
        "def classify_rows(a):\n    n = int(a.sum())\n    return np.array(a, dtype=bool), np.zeros(n, dtype=np.int64)\n"
        "def _whole(text):\n    return int(text)\n"
    )
    assert conversion_violations(allowed) == []
    second_routes = [
        "def read_kline_file_counts(fields):\n    return int(fields[9])\n",
        "def read_kline_file_counts(fields):\n    return float(fields[10])\n",
        "def parse_number(text):\n    return float(text)\nTOTAL = float('1')\n",
        "def f(x):\n    return np.double(x)\n",
        "def f(x):\n    return np.float32(x)\n",
        "def f(x):\n    return np.float16(x)\n",
        "def f(x):\n    return np.float64(x)\n",
        "def f(x):\n    return np.longdouble(x)\n",
        "def f(x):\n    return complex(x)\n",
        "def f(x):\n    return Decimal(x)\n",
        "def f(x):\n    return decimal.Decimal(x)\n",
        "def f(x):\n    return Fraction(x)\n",
        "def f(x):\n    return json.loads(x)\n",
        "def f(x):\n    return np.array(x, dtype=float)\n",
        "def f(x):\n    return np.array(x, dtype='f8')\n",
        "def f(x):\n    return np.array(x, dtype='float64')\n",
        "def f(x):\n    return np.array(x, dtype=np.float32)\n",
        "def f(x):\n    return np.array(x, dtype=np.double)\n",
        "def f(x):\n    return np.zeros(3, dtype='<f4')\n",
        "def classify_rows(x):\n    return float(x)\n",
        "def _whole(x):\n    return float(x)\n",
        "def classify_rows(x):\n    def inner(y):\n        return int(y)\n    return inner\n",
    ]
    for text in second_routes:
        assert conversion_violations(text), text


def test_10_parse_number_text_rules() -> None:
    assert parse_number(" 12.5 ") == 12.5
    for text in ("", "  ", "abc", "nan", "inf", "-inf", "1e999", '""'):
        assert parse_number(text) != parse_number(text)  # nan


# ---- 11. duplicates, grid, 2019 ----


def test_11_an_off_grid_time_counts_in_off_grid_and_in_nothing_else(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    day5 = ms(2024, 1, 5)
    text = kline_text([krow(ms(2024, 1, 4)), krow(day5), krow(day5 + 3_600_000)])
    run = go(capsys, tmp_path, [F(BTC, "2024-01", text)])
    assert run.code == 0, run.stderr
    cov = run.coverage(BTC)
    assert (cov["duplicates"], cov["offGrid"], cov["rows"], cov["barRows"], cov["atsUsable"]) == (0, 1, 2, 2, 2)
    assert run.months(BTC)["2024-01"] == (2, 2, 2, 2)
    assert "duplicates 0, off grid 1," in run.stdout


def test_11_a_repeated_day_counts_once_and_the_first_row_in_manifest_order_wins(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    day5 = ms(2024, 1, 5)
    files = [
        F(BTC, "2024-01", kline_text([krow(ms(2024, 1, 4)), krow(day5)])),
        F(BTC, "2024-01-05", kline_text([krow(day5, q="0")])),
    ]
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    cov = run.coverage(BTC)
    assert (cov["duplicates"], cov["rows"], cov["quoteVolumeUsable"], cov["quoteVolumeZero"]) == (1, 2, 2, 0)
    assert run.months(BTC)["2024-01"] == (2, 2, 2, 2)


def test_11_a_2019_row_is_in_the_row_counts_and_in_no_month(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    files = [
        F(BTC, "2019-12", kline_text([krow(ms(2019, 12, 31))])),
        F(BTC, "2020-01", kline_text([krow(ms(2020, 1, 1))])),
    ]
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    cov = run.coverage(BTC)
    assert (cov["rows"], cov["barRows"], cov["quoteVolumeUsable"], cov["atsUsable"]) == (2, 2, 2, 2)
    months = run.months(BTC)
    assert len(months) == 60
    assert sum(v[0] for v in months.values()) == 1
    assert months["2020-01"] == (1, 1, 1, 1)


def test_11_blank_lines_a_bom_crlf_and_rows_wider_than_twelve_fields_read_by_position(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    lines = [
        BYTE_ORDER_MARK + KLINE_HEADER,
        "",
        krow(ms(2024, 1, 1)),  # twelve fields, usable for all three
        "   ",
        krow(ms(2024, 1, 2), v="200", q="2000", n="80") + ",extra",  # usable for all three
        krow(ms(2024, 1, 3), q="0") + ",x",  # quote volume zero
        krow(ms(2024, 1, 4), v="0") + ",x",  # no bar
        krow(ms(2024, 1, 5), n="0") + ",x",  # trades zero
        krow(ms(2024, 1, 6), n="-4") + ",x",  # trades negative
    ]
    text = "\r\n".join(lines) + "\r\n"
    run = go(capsys, tmp_path, [F(BTC, "2024-01", text)])
    assert run.code == 0, run.stderr
    assert run.stdout.splitlines()[0] == (
        "kline header check: match, files with another header 0, files with no name line 0"
    )
    (line,) = [x for x in run.stdout.splitlines() if x.startswith("um-1d: files")]
    assert line.endswith("manifest rows differ 0, rows with a field count other than 12 5")
    cov = run.coverage(BTC)
    assert (cov["rows"], cov["volumeZero"], cov["volumeOther"], cov["barRows"]) == (6, 1, 0, 5)
    assert [cov[name] for name in QUOTE_CLASSES] == [0, 0, 1, 4]
    assert [cov[name] for name in TRADES_CLASSES] == [0, 1, 1, 3]
    assert cov["atsUsable"] == 2
    assert run.months(BTC)["2024-01"] == (5, 4, 2, 4)


# ---- 12. month figures on a hand-built panel ----


def test_12_month_figures_on_a_hand_built_panel(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    a_rows: dict[int, str] = {}
    for d in range(11, 32):  # Jan: 21 bar days, the last six with a trade count of zero (unusable for ats only)
        t = ms(2024, 1, d)
        a_rows[t] = krow(t, n="0" if d >= 26 else "7")
    for d in range(1, 30):  # Feb: 29 days, one with no volume and one with a quote volume of zero
        t = ms(2024, 2, d)
        if d == 10:
            a_rows[t] = krow(t, v="0", q="0", n="0")
        elif d == 20:
            a_rows[t] = krow(t, q="0")
        else:
            a_rows[t] = krow(t)
    b_rows = {ms(2024, 1, d): krow(ms(2024, 1, d)) for d in range(1, 20)}
    b_rows.update({ms(2024, 2, d): krow(ms(2024, 2, d)) for d in range(1, 21)})
    for d in range(1, 26):  # Mar: 25 days, two with a trade count of zero
        t = ms(2024, 3, d)
        b_rows[t] = krow(t, n="0" if d in (3, 4) else "7")
    files = monthly_files(BTC, a_rows) + monthly_files(ETH, b_rows)
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    assert run.months(BTC)["2024-01"] == (21, 21, 15, 21)
    assert run.months(BTC)["2024-02"] == (28, 27, 27, 27)
    assert run.months(ETH)["2024-01"] == (19, 19, 19, 19)
    assert run.months(ETH)["2024-02"] == (20, 20, 20, 20)
    assert run.months(ETH)["2024-03"] == (25, 25, 23, 25)
    assert run.months(BTC)["2024-03"] == (0, 0, 0, 0)
    monthly = {
        r["month"]: (int(r["symbolsWithBars"]), int(r["avolInput"]), int(r["atsInput"]), int(r["vretInput"]))
        for r in run.table("monthly.csv")
    }
    assert len(monthly) == 60
    assert monthly["2024-01"] == (1, 1, 0, 1)  # BTC has 6 days unusable for ats, ETH has 19 bar days
    assert monthly["2024-02"] == (2, 2, 2, 2)  # BTC has one unusable day for each, which the rule allows
    assert monthly["2024-03"] == (1, 1, 0, 1)  # ETH has two days unusable for ats
    assert all(v == (0, 0, 0, 0) for m, v in monthly.items() if m not in ("2024-01", "2024-02", "2024-03"))
    for month in ("2024-01", "2024-03"):
        assert monthly[month][2] != monthly[month][1]  # atsInput differs from avolInput
    assert run.coverage(BTC)["atsUsable"] == 15 + 27


# ---- 13. tie to the sandbox reader ----


def test_13_bar_and_usable_days_equal_those_of_the_sandbox_reader(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    overrides: dict[int, dict[str, Any]] = {
        3: {"v": "0"},
        5: {"n": "0"},
        7: {"q": ""},
        9: {"q": "0"},
        11: {"width": 8},  # trades absent
        13: {"n": "2.5"},
        15: {"n": "-4"},
        17: {"q": "-1"},
        19: {"width": 7},  # quote volume and trades absent
    }
    rows_a = {ms(2024, 1, d): krow(ms(2024, 1, d), **overrides.get(d, {})) for d in range(1, 31)}
    monthly = monthly_files(BTC, rows_a)
    files = [
        *monthly,
        F(BTC, "2024-02-01", kline_text([krow(ms(2024, 2, 1))])),
        F(BTC, "2024-02-02", kline_text([krow(ms(2024, 2, 2), v="5", q="0")])),
    ]
    base = tmp_path / "tie"
    base.mkdir()
    pulls = build_tree(base, files)
    # The module hands the dates of each mask to `month_day_counts`, in the order bar days, then the days usable for
    # avol (which vret shares, so there is no call of its own), then the days usable for ats.
    received: list[set[int]] = []
    real_month_day_counts = as1.month_day_counts

    def record_dates(times: Any) -> Any:
        received.append({int(t) for t in times})
        return real_month_day_counts(times)

    monkeypatch.setattr(as1, "month_day_counts", record_dates)
    run = run_count(capsys, pulls, base / "out", write_classes(base / "c.json"))
    assert run.code == 0, run.stderr
    bars: dict[str, set[int]] = {}
    avol: dict[str, set[int]] = {}
    ats: dict[str, set[int]] = {}
    for f in files:
        frame = read_kline_file(pulls.joinpath("um-1d", "zips", *file_key(f).split("/")))
        for t, v, q, n in zip(frame["openTime"], frame["volume"], frame["quoteVolume"], frame["trades"], strict=True):
            month = month_of(int(t))
            if v > 0:
                bars.setdefault(month, set()).add(int(t))
                if q > 0:
                    avol.setdefault(month, set()).add(int(t))
                    if n > 0:
                        ats.setdefault(month, set()).add(int(t))
    bar_dates = set().union(*bars.values())
    avol_dates = set().union(*avol.values())
    ats_dates = set().union(*ats.values())
    # The three sets differ, so a mask given to the wrong dates inside a month cannot pass by keeping the counts.
    assert ats_dates < avol_dates < bar_dates
    assert received == [bar_dates, avol_dates, ats_dates]
    for month, (bar_days, avol_days, ats_days, vret_days) in run.months(BTC).items():
        assert bar_days == len(bars.get(month, set()))
        assert avol_days == len(avol.get(month, set()))
        assert ats_days == len(ats.get(month, set()))
        assert vret_days == avol_days
    assert run.months(BTC)["2024-01"] == (29, 25, 22, 25)  # 30 rows less the zero-volume day, then the Q and N rules
    assert run.months(BTC)["2024-02"] == (2, 1, 1, 1)


# ---- 14. refusals ----


@pytest.mark.parametrize("name", as1.OUTPUT_NAMES)
def test_14_an_out_folder_with_one_of_the_names_is_refused(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, name: str
) -> None:
    base = tmp_path / "taken"
    base.mkdir()
    pulls = build_tree(base, [F(BTC, "2024-01", kline_text([krow(ms(2024, 1, 1))]))])
    out = base / "out"
    out.mkdir()
    (out / name).write_text("x", encoding="utf-8")
    run = run_count(capsys, pulls, out, write_classes(base / "c.json"))
    assert run.code == 2
    assert run.stdout == ""
    assert run.stderr.startswith("bad input:")
    assert (out / name).read_text(encoding="utf-8") == "x"


def test_14_missing_folder_wrong_dataset_and_no_classes(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    base = tmp_path / "bad"
    base.mkdir()
    classes = write_classes(base / "c.json")
    (base / "empty").mkdir()
    missing = run_count(capsys, base / "empty", base / "out1", classes)
    assert (missing.code, missing.stdout) == (2, "")
    assert missing.stderr.startswith("bad input:")
    wrong = base / "wrong"
    wrong.mkdir()
    write_pull(wrong / "um-1d", [F(BTC, "2024-01", kline_text([krow(ms(2024, 1, 1))]))], dataset="um-1h")
    other = run_count(capsys, wrong, base / "out2", classes)
    assert (other.code, other.stdout) == (2, "")
    assert other.stderr.startswith("bad input:")
    gone = run_count(capsys, wrong, base / "out3", base / "nofile.json")
    assert (gone.code, gone.stdout) == (2, "")
    assert gone.stderr.strip() == "bad input: FileNotFoundError"
    with pytest.raises(SystemExit) as info:
        as1.main(["count", "--pulls", str(wrong), "--out", str(base / "out4")])
    assert info.value.code == 2
    capsys.readouterr()


def test_14_no_network_and_a_new_out_folder_is_mode_700(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a socket was opened")

    monkeypatch.setattr(socket, "socket", refuse)
    run = go(capsys, tmp_path, [F(BTC, "2024-01", kline_text([krow(ms(2024, 1, 1))]))])
    assert run.code == 0, run.stderr
    assert stat.S_IMODE(run.out.stat().st_mode) == 0o700
    assert sorted(p.name for p in (tmp_path / "run" / "pulls").iterdir()) == ["um-1d"]
    assert sorted(run.outputs()) == sorted(as1.OUTPUT_NAMES)


# ---- 15. determinism, stdout shape, marking ----

NAME_FIELD = r"[A-Za-z_][A-Za-z0-9_ ]*"
TABLE_LINE = r"\| (?:month|:---|\d{4}-\d{2}) \|(?: (?:symbolsWithBars|avolInput|atsInput|vretInput|---:|\d+) \|){4}"


def allowed_lines(classes: Path, out: Path) -> list[str]:
    """Every shape a stdout line of `count` may have. The path lines name the exact paths of this run."""
    return [
        r"kline header check: (match|differs|no name line), files with another header \d+, files with no name line \d+",
        re.escape(MARKING),
        r"um-1d: files \d+, in scope opened \d+, not opened \(named 2025-01 or later\) \d+, rows cut at the seal \d+, "
        r"manifest rows differ \d+, rows with a field count other than 12 \d+",
        r"name lines: \d+ distinct",
        rf"name line, files \d+: (?:not printed|{NAME_FIELD}(?:,{NAME_FIELD})*)",
        r"and \d+ more distinct name lines not shown",
        r"rows over the included symbols: unique rows \d+, duplicates \d+, off grid \d+, volume zero \d+, "
        r"volume other \d+, bars \d+",
        r"quote volume on bars: missing \d+, negative \d+, zero \d+, usable \d+",
        r"trades on bars: missing \d+, negative \d+, zero \d+, above zero \d+, not a whole number \d+, "
        r"usable for ats \d+",
        r"included symbols \d+, with a period before 2025 \d+, without \d+",
        TABLE_LINE,
        re.escape(f"classes: {classes}"),
        *(re.escape(str(out / name)) + r" sha256 [0-9a-f]{64}" for name in as1.OUTPUT_NAMES),
        r"elapsed \d+\.\d",
    ]


def _determinism_files() -> list[F]:
    rows = {nth_day(2024, 1, 1, i): krow(nth_day(2024, 1, 1, i), n=str(10 + i)) for i in range(25)}
    return monthly_files(BTC, rows) + monthly_files(ETH, rows, header=None)


def test_15_second_run_gives_equal_files_and_every_stdout_line_is_listed(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    base = tmp_path / "det"
    base.mkdir()
    pulls = build_tree(base, _determinism_files())
    classes = write_classes(base / "c.json")
    first = run_count(capsys, pulls, base / "out1", classes)
    second = run_count(capsys, pulls, base / "out2", classes)
    assert first.code == second.code == 0
    assert first.outputs() == second.outputs()
    allowed = allowed_lines(classes, base / "out1")
    for line in first.stdout.splitlines():
        assert any(re.fullmatch(pattern, line) for pattern in allowed), line
    for symbol in (BTC, ETH):
        assert symbol not in first.stdout
    assert first.stdout.splitlines()[1] == MARKING
    for name in ("coverage.csv", "monthly_by_symbol.csv", "monthly.csv"):
        assert (base / "out1" / name).read_text(encoding="utf-8").splitlines()[0] == f"# {MARKING}"
    log = (base / "out1" / "stage0.log").read_text(encoding="utf-8")
    kept = [line for line in first.stdout.splitlines() if " sha256 " not in line and not line.startswith("elapsed ")]
    assert log == "\n".join(kept) + "\n"
    assert first.stdout.count(" sha256 ") == 4


def test_15_the_allowed_shapes_refuse_a_line_that_carries_a_value(tmp_path: Path) -> None:
    classes = tmp_path / "c.json"
    out = tmp_path / "out"
    allowed = allowed_lines(classes, out)
    good = [
        "| month | symbolsWithBars | avolInput | atsInput | vretInput |",
        "| :--- | ---: | ---: | ---: | ---: |",
        "| 2020-01 | 0 | 12 | 3 | 4 |",
        f"name line, files 2: {KLINE_HEADER}",
        "name line, files 1: not printed",
        f"classes: {classes}",
        f"{out / 'coverage.csv'} sha256 {HEX_A}",
    ]
    leaked = [
        "| 2020-01 | 0 | 12.5 | 3 | 4 |",
        "| 987.654 | 0 | 12 | 3 | 4 |",
        "| 2020-01 | 0 | 12 | 3 | 4 | 5 |",
        "| 2020-01 | 0 | 12 | 3 |",
        "| month | symbolsWithBars | avolInput | atsInput | 987.654 |",
        "name line, files 1: abc,987.654,876.543",
        "name line, files 1: 1abc,def",
        "name line, files 1: abc,",
        f"classes: {classes} 987.654",
        "classes: 987.654",
        f"{tmp_path / 'other.csv'} sha256 {HEX_A}",
        f"{out / 'coverage.csv'} sha256 {HEX_A} 987.654",
        f"987.654 {out / 'coverage.csv'} sha256 {HEX_A}",
    ]
    for line in good:
        assert any(re.fullmatch(pattern, line) for pattern in allowed), line
    for line in leaked:
        assert not any(re.fullmatch(pattern, line) for pattern in allowed), line


def test_15_the_output_headers_are_the_documented_ones(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    run = go(capsys, tmp_path, _determinism_files())
    assert run.code == 0, run.stderr
    heads = {name: (run.out / name).read_text(encoding="utf-8").splitlines()[1] for name in as1.OUTPUT_NAMES[:3]}
    assert heads["coverage.csv"] == (
        "symbol,rows,offGrid,duplicates,volumeZero,volumeOther,barRows,quoteVolumeMissing,quoteVolumeNegative,"
        "quoteVolumeZero,quoteVolumeUsable,tradesMissing,tradesNegative,tradesZero,tradesPositive,tradesNotWhole,"
        "atsUsable"
    )
    assert heads["monthly_by_symbol.csv"] == "symbol,month,barDays,avolUsableDays,atsUsableDays,vretUsableDays"
    assert heads["monthly.csv"] == "month,symbolsWithBars,avolInput,atsInput,vretInput"
    assert len(run.table("monthly_by_symbol.csv")) == 60 * 2
    assert len(run.table("monthly.csv")) == 60
    assert tuple(heads["coverage.csv"].split(",")) == COVERAGE_COLUMNS
    assert tuple(heads["monthly_by_symbol.csv"].split(",")) == MONTHLY_BY_SYMBOL_COLUMNS
    assert as1.SIGNALS == ("avol", "ats", "vret")
    assert as1.SCHEMA == "as1-input-rule-1"


# ---- 16. the input rule, pure functions ----


def _row(symbol: str, bar: int, usable: int, month: str = "2020-01") -> MonthRow:
    return MonthRow(symbol, month, bar, usable, usable, usable)


def test_16a_day_level_input() -> None:
    def avol_input(bar: int, usable: int) -> tuple[int, int]:
        (c,) = [c for c in monthly_counts([_row("A", bar, usable)], {"A"}) if c.month == "2020-01"]
        return c.symbols_with_bars, c.symbols_with_input["avol"]

    assert avol_input(20, 19) == (1, 1)
    assert avol_input(20, 18) == (1, 0)
    assert avol_input(19, 19) == (0, 0)  # no bars at all
    assert avol_input(25, 24) == (1, 1)
    assert avol_input(25, 25) == (1, 1)
    with pytest.raises(ValueError, match="more usable days"):
        monthly_counts([_row("A", 20, 21)], {"A"})


def test_16a_each_signal_reads_its_own_column() -> None:
    rows = [MonthRow("A", "2020-01", 25, 20, 25, 25), MonthRow("B", "2020-01", 25, 25, 20, 25)]
    (jan,) = [c for c in monthly_counts(rows, {"A", "B"}) if c.month == "2020-01"]
    assert jan.symbols_with_bars == 2
    assert jan.symbols_with_input == {"avol": 1, "ats": 1, "vret": 2}
    # More usable days than bar days is refused in any of the three columns.
    for bad in (MonthRow("A", "2020-01", 25, 26, 25, 25), MonthRow("A", "2020-01", 25, 25, 26, 25)):
        with pytest.raises(ValueError, match="more usable days"):
            monthly_counts([bad], {"A"})
    with pytest.raises(ValueError, match="more usable days"):
        monthly_counts([MonthRow("A", "2020-01", 25, 25, 25, 26)], {"A"})


def test_16b_share_and_floor_edges() -> None:
    assert meets_rule(95, 100)
    assert not meets_rule(94, 100)
    assert meets_rule(50, 50)
    assert not meets_rule(49, 49)
    assert meets_share(49, 49)  # the floor fails alone
    assert meets_share(0, 0)
    assert not meets_share(94, 100)
    # The floor counts the symbols with the input, not the symbols with bars: 49 of 50 pass the share part (98%) and
    # still fail the month, which a floor applied to the symbols with bars (50) would not see.
    assert meets_share(49, 50)
    assert not meets_rule(49, 50)


def test_16b_a_final_month_with_49_symbols_with_input_out_of_50_with_bars_gives_no_first_usable_month() -> None:
    verdict = apply_input_rule(_counts({"2024-12": (50, 49, 49, 49)}))
    for signal in as1.SIGNALS:
        got = verdict[signal]
        assert (got.enters, got.first_month, got.reason) == (False, None, REASON_NO_MONTH)
        assert got.masked == []
    rule, share = _flags(_counts({"2024-12": (50, 49, 49, 49)}))
    assert share[-1]
    assert not rule[-1]
    assert first_usable_month(rule) is None
    # With 50 of 50 in the same month every signal has a first usable month: the month is the whole difference.
    passing = apply_input_rule(_counts({"2024-12": (50, 50, 50, 50)}))
    for signal in as1.SIGNALS:
        assert passing[signal].first_month == "2020-01"


def _counts(
    overrides: dict[str, tuple[int, int, int, int]], default: tuple[int, int, int, int] = (60, 60, 60, 60)
) -> list[MonthCounts]:
    out = []
    for month in MONTHS:
        bars, avol, ats, vret = overrides.get(month, default)
        out.append(MonthCounts(month, bars, {"avol": avol, "ats": ats, "vret": vret}))
    return out


def _flags(counts: Sequence[MonthCounts], signal: str = "avol") -> tuple[list[bool], list[bool]]:
    rule = [meets_rule(c.symbols_with_input[signal], c.symbols_with_bars) for c in counts]
    share = [meets_share(c.symbols_with_input[signal], c.symbols_with_bars) for c in counts]
    return rule, share


def test_16c_masked_months_share_fails_only() -> None:
    # 2020-01 and 2020-02: 40 symbols, all with input (the floor fails alone, kept). 2020-03: share fails (masked).
    first_panel = {"2020-01": (40, 40, 40, 40), "2020-02": (40, 40, 40, 40), "2020-03": (60, 50, 50, 50)}
    rule, share = _flags(_counts(first_panel))
    first = first_usable_month(rule)
    assert first == "2020-04"
    assert masked_months(share, first) == ["2020-03"]
    # No symbol with bars in 2020-01 is not masked, 60 with bars and 50 with input in 2020-02 is.
    second_panel = {"2020-01": (0, 0, 0, 0), "2020-02": (60, 50, 50, 50)}
    rule, share = _flags(_counts(second_panel))
    first = first_usable_month(rule)
    assert first == "2020-03"
    assert masked_months(share, first) == ["2020-02"]
    assert masked_months(share, None) == []
    with pytest.raises(ValueError, match="one flag per month"):
        first_usable_month([True])
    with pytest.raises(ValueError, match="one flag per month"):
        masked_months([True], "2020-02")


def test_16d_a_failing_month_around_the_latest_first_month() -> None:
    enters = apply_input_rule(_counts({"2021-09": (60, 0, 0, 0)}))
    for signal in as1.SIGNALS:
        assert enters[signal].enters
        assert (enters[signal].first_month, enters[signal].reason) == ("2021-10", None)
        assert enters[signal].masked == ["2021-09"]
    leaves = apply_input_rule(_counts({"2021-10": (60, 0, 0, 0)}))
    for signal in as1.SIGNALS:
        assert not leaves[signal].enters
        assert (leaves[signal].first_month, leaves[signal].reason) == ("2021-11", REASON_LATE)


def test_16e_a_failing_month_late_in_the_span() -> None:
    last = apply_input_rule(_counts({"2024-12": (60, 0, 0, 0)}))
    for signal in as1.SIGNALS:
        assert (last[signal].enters, last[signal].first_month, last[signal].reason) == (False, None, REASON_NO_MONTH)
        assert last[signal].masked == []
    mid = apply_input_rule(_counts({"2023-06": (60, 0, 0, 0)}))
    for signal in as1.SIGNALS:
        assert (mid[signal].enters, mid[signal].first_month, mid[signal].reason) == (False, "2023-07", REASON_LATE)
        assert mid[signal].masked == ["2023-06"]


def test_16f_one_signal_failing_the_share_part_leaves_and_the_others_enter() -> None:
    verdict = apply_input_rule(_counts({"2022-03": (60, 60, 50, 60)}))
    for signal in ("avol", "vret"):
        assert verdict[signal].enters
        assert (verdict[signal].first_month, verdict[signal].reason, verdict[signal].masked) == ("2020-01", None, [])
    assert not verdict["ats"].enters
    assert verdict["ats"].first_month == "2022-04"
    assert verdict["ats"].reason == REASON_LATE
    assert verdict["ats"].masked == ["2022-03"]
    assert verdict_lines(verdict) == [
        "avol: enters Stage 1, F_s 2020-01, months made unusable 0: none",
        f"ats: leaves Stage 1 ({REASON_LATE}), F_s 2022-04",
        "vret: enters Stage 1, F_s 2020-01, months made unusable 0: none",
        "signals entering: avol, vret",
    ]


def test_16f_all_three_failing_the_last_month_leave_and_the_study_is_closed_unrun() -> None:
    verdict = apply_input_rule(_counts({"2024-12": (60, 0, 0, 0)}))
    for signal in as1.SIGNALS:
        assert (verdict[signal].enters, verdict[signal].first_month) == (False, None)
        assert verdict[signal].reason == REASON_NO_MONTH
    assert verdict_lines(verdict) == [
        f"avol: leaves Stage 1 ({REASON_NO_MONTH}), F_s none",
        f"ats: leaves Stage 1 ({REASON_NO_MONTH}), F_s none",
        f"vret: leaves Stage 1 ({REASON_NO_MONTH}), F_s none",
        "signals entering: none",
        CLOSED,
    ]


def test_16f_verdict_lines_when_all_enter_with_masked_months() -> None:
    panel = _counts(
        {"2020-01": (40, 40, 40, 40), "2020-02": (40, 40, 40, 40), "2020-03": (60, 50, 50, 50)},
    )
    lines = verdict_lines(apply_input_rule(panel))
    assert lines == [
        "avol: enters Stage 1, F_s 2020-04, months made unusable 1: 2020-03",
        "ats: enters Stage 1, F_s 2020-04, months made unusable 1: 2020-03",
        "vret: enters Stage 1, F_s 2020-04, months made unusable 1: 2020-03",
        "signals entering: avol, ats, vret",
    ]
    assert CLOSED not in lines


def test_16g_symbols_outside_the_included_set_are_ignored() -> None:
    rows = [_row("A", 25, 25), _row("OUT", 25, 0), _row("OUT2", 5, 9)]
    (jan,) = [c for c in monthly_counts(rows, {"A"}) if c.month == "2020-01"]
    assert (jan.symbols_with_bars, jan.symbols_with_input) == (1, {"avol": 1, "ats": 1, "vret": 1})
    assert all(c.symbols_with_bars == 0 for c in monthly_counts(rows, {"A"}) if c.month != "2020-01")
    with pytest.raises(ValueError, match="more usable days"):
        monthly_counts(rows, {"A", "OUT2"})
    assert len(monthly_counts([], set())) == 60


# ---- 17. the command rule ----


def _write_stage0(
    folder: Path, symbols: Sequence[str], *, bar: int = 25, usable: int = 25, other_count: int = 0
) -> None:
    folder.mkdir(parents=True)
    with (folder / "monthly_by_symbol.csv").open("w", encoding="utf-8", newline="") as handle:
        handle.write(f"# {MARKING}\n")
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(MONTHLY_BY_SYMBOL_COLUMNS)
        for symbol in symbols:
            for month in MONTHS:
                writer.writerow([symbol, month, bar, usable, usable, usable])
    with (folder / "coverage.csv").open("w", encoding="utf-8", newline="") as handle:
        handle.write(f"# {MARKING}\n")
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(COVERAGE_COLUMNS)
        for symbol in symbols:
            row = dict.fromkeys(COVERAGE_COLUMNS[1:], 0)
            row["rows"] = row["barRows"] = 1500
            row["quoteVolumeUsable"] = row["tradesPositive"] = row["atsUsable"] = 1500
            row["tradesNotWhole"] = other_count
            writer.writerow([symbol, *(row[name] for name in COVERAGE_COLUMNS[1:])])


def _sixty_symbols() -> list[str]:
    return [*REQUIRED_COINS, *(f"X{i:02d}USDT" for i in range(50))]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_17_rule_through_the_cli(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    symbols = _sixty_symbols()
    stage0 = tmp_path / "stage0"
    _write_stage0(stage0, symbols)
    classes = write_classes(tmp_path / "c.json", extra_kept=symbols[len(REQUIRED_COINS) :])
    first = run_rule(capsys, stage0, classes, tmp_path / "v1.json")
    assert first.code == 0, first.stderr
    lines = first.stdout.splitlines()
    assert lines[:4] == [
        "avol: enters Stage 1, F_s 2020-01, months made unusable 0: none",
        "ats: enters Stage 1, F_s 2020-01, months made unusable 0: none",
        "vret: enters Stage 1, F_s 2020-01, months made unusable 0: none",
        "signals entering: avol, ats, vret",
    ]
    assert len(lines) == 8
    # Each digest is computed here from the bytes of the file, never taken from the program, and each is checked in
    # the verdict file and on its own stdout line.
    verdict_file = tmp_path / "v1.json"
    digests = {
        "verdict": _sha256(verdict_file),
        "monthly": _sha256(stage0 / "monthly_by_symbol.csv"),
        "coverage": _sha256(stage0 / "coverage.csv"),
        "classes": _sha256(classes),
    }
    assert len(set(digests.values())) == 4
    assert lines[4:] == [
        f"{verdict_file} sha256 {digests['verdict']}",
        f"{stage0 / 'monthly_by_symbol.csv'} sha256 {digests['monthly']}",
        f"{stage0 / 'coverage.csv'} sha256 {digests['coverage']}",
        f"{classes} sha256 {digests['classes']}",
    ]
    second = run_rule(capsys, stage0, classes, tmp_path / "v2.json")
    assert second.code == 0
    assert (tmp_path / "v1.json").read_bytes() == (tmp_path / "v2.json").read_bytes()
    assert stat.S_IMODE((tmp_path / "v1.json").stat().st_mode) == 0o444
    document = json.loads((tmp_path / "v1.json").read_text(encoding="utf-8"))
    assert sorted(document) == ["inputs", "marking", "monthly", "schema", "signals"]
    assert document["marking"] == MARKING
    assert document["schema"] == "as1-input-rule-1"
    assert sorted(document["inputs"]) == ["classesSha256", "coverageSha256", "monthlyBySymbolSha256"]
    assert document["inputs"] == {
        "classesSha256": digests["classes"],
        "coverageSha256": digests["coverage"],
        "monthlyBySymbolSha256": digests["monthly"],
    }
    assert len(document["monthly"]) == 60
    assert document["monthly"][0] == {
        "month": "2020-01",
        "symbolsWithBars": 60,
        "avolInput": 60,
        "atsInput": 60,
        "vretInput": 60,
    }
    assert sorted(document["signals"]) == ["ats", "avol", "vret"]
    for signal in as1.SIGNALS:
        assert document["signals"][signal] == {"enters": True, "reason": None, "firstMonth": "2020-01", "masked": []}
    refused = run_rule(capsys, stage0, classes, tmp_path / "v1.json")
    assert (refused.code, refused.stdout) == (2, "")
    assert refused.stderr.startswith("bad input:")


def test_17_each_input_is_read_once_and_hashed_from_the_bytes_that_were_parsed(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    symbols = _sixty_symbols()
    stage0 = tmp_path / "stage0"
    _write_stage0(stage0, symbols)
    classes = write_classes(tmp_path / "c.json", extra_kept=symbols[len(REQUIRED_COINS) :])
    byte_reads: Counter[str] = Counter()
    text_reads: Counter[str] = Counter()
    real_read_bytes = Path.read_bytes
    real_read_text = Path.read_text

    def counting_read_bytes(self: Path) -> bytes:
        byte_reads[str(self)] += 1
        return real_read_bytes(self)

    def counting_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        text_reads[str(self)] += 1
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", counting_read_bytes)
    monkeypatch.setattr(Path, "read_text", counting_read_text)
    run = run_rule(capsys, stage0, classes, tmp_path / "v.json")
    assert run.code == 0, run.stderr
    assert byte_reads == Counter(
        {str(stage0 / "monthly_by_symbol.csv"): 1, str(stage0 / "coverage.csv"): 1, str(classes): 1}
    )
    assert not text_reads


def test_17_two_zero_trade_days_cost_one_symbol_its_ats_input_through_count_and_rule(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """A swap of the ats column with the avol or the vret column in the loader would change every verdict below.

    Every symbol has 25 bar days in each month from 2021-10 to 2024-12, so avol and vret meet the rule from the latest
    first month allowed and enter Stage 1. The two zero-trade days of BTCUSDT in 2024-12 take one symbol from the ats
    input of the last month only, and that alone leaves ats with no first usable month.
    """
    extras = [f"X{i:02d}USDT" for i in range(40)]
    symbols = [*REQUIRED_COINS, *extras]
    assert len(symbols) == 50
    months = [f"{year}-{number:02d}" for year in range(2021, 2025) for number in range(1, 13)]
    months = [month for month in months if month >= "2021-10"]
    assert (months[0], months[-1], len(months)) == ("2021-10", "2024-12", 39)
    files: list[F] = []
    for symbol in symbols:
        rows = {}
        for month in months:
            for day in range(1, 26):
                t = ms(int(month[:4]), int(month[5:]), day)
                two_zero_trade_days = symbol == BTC and month == "2024-12" and day in (3, 4)
                rows[t] = krow(t, n="0" if two_zero_trade_days else "7")
        files += monthly_files(symbol, rows)
    counted = go(capsys, tmp_path, files, extra_kept=extras, name="ats_input")
    assert counted.code == 0, counted.stderr
    btc = counted.months(BTC)
    assert btc["2024-12"] == (25, 25, 23, 25)  # bar, avol, ats, vret days
    assert all(btc[month] == (25, 25, 25, 25) for month in months[:-1])
    assert counted.months(ETH)["2024-12"] == (25, 25, 25, 25)
    monthly = {
        r["month"]: (int(r["symbolsWithBars"]), int(r["avolInput"]), int(r["atsInput"]), int(r["vretInput"]))
        for r in counted.table("monthly.csv")
    }
    assert monthly["2024-12"] == (50, 50, 49, 50)  # 23 usable days of 25 leave two unusable, the rule allows one
    assert all(monthly[month] == (50, 50, 50, 50) for month in months[:-1])
    assert all(v == (0, 0, 0, 0) for m, v in monthly.items() if m not in months)
    assert any(m < "2021-10" for m in monthly)  # the months before the first file are in the table, empty
    verdict_file = tmp_path / "ats_input_verdict.json"
    run = run_rule(capsys, counted.out, tmp_path / "ats_input" / "classes.json", verdict_file)
    assert run.code == 0, run.stderr
    document = json.loads(verdict_file.read_text(encoding="utf-8"))
    assert document["monthly"][-1] == {
        "month": "2024-12",
        "symbolsWithBars": 50,
        "avolInput": 50,
        "atsInput": 49,
        "vretInput": 50,
    }
    # avol and vret meet the rule in every month from 2021-10 (a month with no symbol has no input, so the floor fails
    # before it) and enter with no month made unusable. ats misses the floor of 50 by one symbol in the last month, so
    # it has no first usable month at all and leaves alone.
    for signal in ("avol", "vret"):
        assert document["signals"][signal] == {"enters": True, "reason": None, "firstMonth": "2021-10", "masked": []}
    ats = document["signals"]["ats"]
    assert ats == {"enters": False, "reason": REASON_NO_MONTH, "firstMonth": None, "masked": []}
    assert run.stdout.splitlines()[:4] == [
        "avol: enters Stage 1, F_s 2021-10, months made unusable 0: none",
        f"ats: leaves Stage 1 ({REASON_NO_MONTH}), F_s none",
        "vret: enters Stage 1, F_s 2021-10, months made unusable 0: none",
        "signals entering: avol, vret",
    ]
    assert CLOSED not in run.stdout


def test_17_rule_ignores_symbols_outside_the_classes_file(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    stage0 = tmp_path / "stage0"
    _write_stage0(stage0, _sixty_symbols())
    classes = write_classes(tmp_path / "c.json")  # only the ten coins are included: below the floor of 50
    run = run_rule(capsys, stage0, classes, tmp_path / "v.json")
    assert run.code == 0, run.stderr
    assert run.stdout.splitlines()[:5] == [
        f"avol: leaves Stage 1 ({REASON_NO_MONTH}), F_s none",
        f"ats: leaves Stage 1 ({REASON_NO_MONTH}), F_s none",
        f"vret: leaves Stage 1 ({REASON_NO_MONTH}), F_s none",
        "signals entering: none",
        CLOSED,
    ]


def test_17_no_count_of_coverage_enters_the_rule_but_its_hash_is_tied_to_the_verdict(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    symbols = _sixty_symbols()
    classes = write_classes(tmp_path / "c.json", extra_kept=symbols[len(REQUIRED_COINS) :])
    documents = []
    verdict_lines_seen = []
    for name, other in (("low", 0), ("high", 10**6)):
        stage0 = tmp_path / name
        _write_stage0(stage0, symbols, other_count=other)
        run = run_rule(capsys, stage0, classes, tmp_path / f"{name}.json")
        assert run.code == 0, run.stderr
        verdict_lines_seen.append(run.stdout.splitlines()[:4])
        documents.append(json.loads((tmp_path / f"{name}.json").read_text(encoding="utf-8")))
    assert verdict_lines_seen[0] == verdict_lines_seen[1]
    assert documents[0]["signals"] == documents[1]["signals"]
    assert documents[0]["monthly"] == documents[1]["monthly"]
    assert documents[0]["inputs"]["coverageSha256"] != documents[1]["inputs"]["coverageSha256"]
    assert documents[0]["inputs"]["monthlyBySymbolSha256"] == documents[1]["inputs"]["monthlyBySymbolSha256"]


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _break_header(folder: Path) -> None:
    path = folder / "coverage.csv"
    path.write_text(_text(path).replace("symbol,rows,", "symbol,rows2,", 1), encoding="utf-8")


def _break_monthly_header(folder: Path) -> None:
    path = folder / "monthly_by_symbol.csv"
    path.write_text(_text(path).replace("barDays", "bars", 1), encoding="utf-8")


def _repeat_a_row(folder: Path) -> None:
    """Append a copy of one row to the complete table, so that nothing else is missing."""
    path = folder / "monthly_by_symbol.csv"
    lines = _text(path).splitlines()
    path.write_text("\n".join([*lines, lines[2]]) + "\n", encoding="utf-8")


def _repeat_a_coverage_symbol(folder: Path) -> None:
    """Append a copy of one row to the complete table, so that every symbol of the monthly table is still there."""
    path = folder / "coverage.csv"
    lines = _text(path).splitlines()
    path.write_text("\n".join([*lines, lines[2]]) + "\n", encoding="utf-8")


def _drop_a_month(folder: Path) -> None:
    path = folder / "monthly_by_symbol.csv"
    lines = _text(path).splitlines()
    del lines[5]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _month_outside(folder: Path) -> None:
    path = folder / "monthly_by_symbol.csv"
    path.write_text(_text(path).replace("2020-02", "2025-01", 1), encoding="utf-8")


def _unknown_symbol(folder: Path) -> None:
    path = folder / "monthly_by_symbol.csv"
    path.write_text(_text(path) + "ZZZUSDT,2020-01,1,1,1,1\n", encoding="utf-8")


def _fraction(folder: Path) -> None:
    path = folder / "monthly_by_symbol.csv"
    path.write_text(_text(path).replace(",25,25,25,25", ",25.5,25,25,25", 1), encoding="utf-8")


def _coverage_fraction(folder: Path) -> None:
    path = folder / "coverage.csv"
    path.write_text(_text(path).replace(",1500,", ",1500.5,", 1), encoding="utf-8")


def _negative(folder: Path) -> None:
    path = folder / "coverage.csv"
    path.write_text(_text(path).replace(",1500,", ",-1,", 1), encoding="utf-8")


def _blank(folder: Path) -> None:
    path = folder / "monthly_by_symbol.csv"
    path.write_text(_text(path).replace(",25,25,25,25", ",25,,25,25", 1), encoding="utf-8")


def _usable_above_bar(folder: Path) -> None:
    """Avol and vret agree at 26 and ats is below them, so only the days with a bar are exceeded."""
    path = folder / "monthly_by_symbol.csv"
    path.write_text(_text(path).replace(",25,25,25,25", ",25,26,25,26", 1), encoding="utf-8")


def _february_with_29_bar_days_in_a_year_without_one(folder: Path) -> None:
    path = folder / "monthly_by_symbol.csv"
    path.write_text(_text(path).replace(",2021-02,25,25,25,25", ",2021-02,29,29,29,29", 1), encoding="utf-8")


def _avol_and_vret_differ(folder: Path) -> None:
    path = folder / "monthly_by_symbol.csv"
    path.write_text(_text(path).replace(",25,25,25,25", ",25,25,25,24", 1), encoding="utf-8")


def _ats_above_avol(folder: Path) -> None:
    path = folder / "monthly_by_symbol.csv"
    path.write_text(_text(path).replace(",25,25,25,25", ",25,25,26,25", 1), encoding="utf-8")


WHOLE_COUNT = "a count is not a whole number at or above 0"
HEADER_DIFFERS = "the header differs from the one count writes"


@pytest.mark.parametrize(
    ("damage", "refusal"),
    [
        (_break_header, f"coverage.csv: {HEADER_DIFFERS}"),
        (_break_monthly_header, f"monthly_by_symbol.csv: {HEADER_DIFFERS}"),
        (_repeat_a_row, "monthly_by_symbol.csv: a symbol and month are repeated"),
        (_repeat_a_coverage_symbol, "coverage.csv: a symbol is repeated"),
        (_drop_a_month, "monthly_by_symbol.csv: a symbol lacks one of the 60 months"),
        (_month_outside, "monthly_by_symbol.csv: a month is outside 2020-01 to 2024-12"),
        (_unknown_symbol, "monthly_by_symbol.csv: a symbol is absent from coverage.csv"),
        (_fraction, f"monthly_by_symbol.csv: {WHOLE_COUNT}"),
        (_coverage_fraction, f"coverage.csv: {WHOLE_COUNT}"),
        (_negative, f"coverage.csv: {WHOLE_COUNT}"),
        (_blank, f"monthly_by_symbol.csv: {WHOLE_COUNT}"),
        (_usable_above_bar, "monthly_by_symbol.csv: a month row has more usable days than days with a bar"),
        (
            _february_with_29_bar_days_in_a_year_without_one,
            "monthly_by_symbol.csv: a month row has more days with a bar than the month has days",
        ),
        (
            _avol_and_vret_differ,
            "monthly_by_symbol.csv: a month row has avolUsableDays and vretUsableDays that differ",
        ),
        (_ats_above_avol, "monthly_by_symbol.csv: a month row has atsUsableDays above avolUsableDays"),
    ],
)
def test_17_rule_refuses_damaged_input(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, damage: Any, refusal: str
) -> None:
    stage0 = tmp_path / "stage0"
    _write_stage0(stage0, list(REQUIRED_COINS))
    damage(stage0)
    run = run_rule(capsys, stage0, write_classes(tmp_path / "c.json"), tmp_path / "v.json")
    assert (run.code, run.stdout) == (2, "")
    assert run.stderr.strip() == f"bad input: {refusal}"
    assert not (tmp_path / "v.json").exists()


def test_17_a_february_with_29_bar_days_is_accepted_in_a_leap_year_and_30_is_not(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    leap = tmp_path / "leap"
    _write_stage0(leap, list(REQUIRED_COINS))
    path = leap / "monthly_by_symbol.csv"
    path.write_text(_text(path).replace(",2024-02,25,25,25,25", ",2024-02,29,29,29,29", 1), encoding="utf-8")
    classes = write_classes(tmp_path / "c.json")
    accepted = run_rule(capsys, leap, classes, tmp_path / "v1.json")
    assert accepted.code == 0, accepted.stderr
    path.write_text(_text(path).replace(",2024-02,29,29,29,29", ",2024-02,30,30,30,30", 1), encoding="utf-8")
    refused = run_rule(capsys, leap, classes, tmp_path / "v2.json")
    assert (refused.code, refused.stdout) == (2, "")
    assert refused.stderr.strip() == (
        "bad input: monthly_by_symbol.csv: a month row has more days with a bar than the month has days"
    )


def test_17_end_to_end_on_a_tiny_tree_all_three_signals_leave_on_the_floor(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    rows = {nth_day(2020, 1, 1, i): krow(nth_day(2020, 1, 1, i)) for i in range(25)}
    base = tmp_path / "tiny"
    base.mkdir()
    classes = write_classes(base / "c.json")
    counted = run_count(capsys, build_tree(base, monthly_files(BTC, rows)), base / "out", classes)
    assert counted.code == 0, counted.stderr
    run = run_rule(capsys, base / "out", classes, base / "verdict.json")
    assert run.code == 0, run.stderr
    assert run.stdout.splitlines()[:5] == [
        f"avol: leaves Stage 1 ({REASON_NO_MONTH}), F_s none",
        f"ats: leaves Stage 1 ({REASON_NO_MONTH}), F_s none",
        f"vret: leaves Stage 1 ({REASON_NO_MONTH}), F_s none",
        "signals entering: none",
        CLOSED,
    ]
    document = json.loads((base / "verdict.json").read_text(encoding="utf-8"))
    assert document["monthly"][0] == {
        "month": "2020-01",
        "symbolsWithBars": 1,
        "avolInput": 1,
        "atsInput": 1,
        "vretInput": 1,
    }
