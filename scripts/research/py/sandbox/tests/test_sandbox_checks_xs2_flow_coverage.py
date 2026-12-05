"""Tests for sandbox.checks.xs2_flow_coverage: the XS2 Stage 0 data check and input rule (build brief 32a, draft 3).

Every tree here is synthetic and lives under `tmp_path`. No real pull, export or data folder is read.

The figures 138 and 135 that older notes give for monthly minimum symbol counts are NOT test targets, and no test
asserts any count of the real data.
"""

from __future__ import annotations

import ast
import csv
import json
import re
import socket
import stat
import zipfile
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from sandbox import EXPLORE_END_MS, HISTORY_END
from sandbox.bars import read_kline_file
from sandbox.checks import xs2_flow_coverage as xs2
from sandbox.checks.xs2_flow_coverage import (
    COVERAGE_COLUMNS,
    EXPECTED_KLINE_HEADER,
    MONTHLY_BY_SYMBOL_COLUMNS,
    MONTHS,
    REASON_FIELD9,
    REASON_LATE,
    REASON_NO_MONTH,
    MonthCounts,
    MonthRow,
    apply_input_rule,
    field9_confirmed,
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
KLINE_HEADER = ",".join(EXPECTED_KLINE_HEADER)
MARKING = "SANDBOX, exploration, no claim"
BAD_TEXT = "NOTANUMBER"
PRICE = "987.654"
BTC = "BTCUSDT"
ETH = "ETHUSDT"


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
    b: str = "50",
    q: str = "1000",
    tq: str = "500",
    p: str = "10.5",
    trades: str = "7",
    close: str | None = None,
    width: int = 12,
) -> str:
    """One kline row of twelve fields, cut to `width` fields when `width` is smaller."""
    close_text = str(t + DAY - 1) if close is None else close
    fields = [str(t), p, p, p, p, v, close_text, q, trades, b, tq, "0"]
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

    def months(self, symbol: str) -> dict[str, tuple[int, int, int]]:
        return {
            r["month"]: (int(r["barDays"]), int(r["tbiUsableDays"]), int(r["clvUsableDays"]))
            for r in self.table("monthly_by_symbol.csv")
            if r["symbol"] == symbol
        }

    def outputs(self) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in sorted(self.out.iterdir())}

    def everything(self) -> str:
        """Stdout, stderr and every output file as one text."""
        files = "".join(data.decode("utf-8") for data in self.outputs().values()) if self.out.exists() else ""
        return self.stdout + self.stderr + files


def run_count(
    capsys: pytest.CaptureFixture[str], pulls: Path, out: Path, classes: Path, *, command: str = "count"
) -> Run:
    capsys.readouterr()
    code = xs2.main([command, "--pulls", str(pulls), "--out", str(out), "--classes", str(classes)])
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
    code = xs2.main(["rule", "--stage0", str(stage0), "--classes", str(classes), "--out", str(out)])
    captured = capsys.readouterr()
    return Run(code, captured.out, captured.err, out)


class _Recorder(zipfile.ZipFile):
    opened: list[str] = []

    def __init__(self, file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> None:
        if mode == "r":
            _Recorder.opened.append(str(file))
        super().__init__(file, mode, *args, **kwargs)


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


def test_1_header_with_fields_four_and_five_swapped_differs_and_is_printed(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    names = list(EXPECTED_KLINE_HEADER)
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
    eleven = ",".join(EXPECTED_KLINE_HEADER[:-1])
    thirteen = ",".join((*EXPECTED_KLINE_HEADER, "extra"))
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
    assert run.months(BTC)["2024-01"] == (1, 1, 1)
    assert "volume zero 1, volume other 4, bars 1" in run.stdout


# ---- 3. the six classes of takerBuyVolume ----


def test_3_taker_buy_volume_classes_one_row_each(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    kinds = [
        krow(0, width=9),  # field 9 absent
        krow(0, b=""),  # blank
        krow(0, b="abc"),  # text
        krow(0, b="-1"),  # negative
        krow(0, b="0"),  # zero
        krow(0, b="100"),  # equal to volume
        krow(0, b="150"),  # above volume
        krow(0, b="50"),  # usable
    ]
    rows = {}
    for i, text in enumerate(kinds):
        t = nth_day(2024, 1, 1, i)
        rows[t] = str(t) + text[1:]
    run = go(capsys, tmp_path, monthly_files(BTC, rows))
    assert run.code == 0, run.stderr
    cov = run.coverage(BTC)
    assert cov["barRows"] == 8
    assert (cov["tbiMissing"], cov["tbiNegative"], cov["tbiZero"]) == (3, 1, 1)
    assert (cov["tbiEqualVolume"], cov["tbiAboveVolume"], cov["tbiUsable"]) == (1, 1, 1)
    six = ("tbiMissing", "tbiNegative", "tbiZero", "tbiEqualVolume", "tbiAboveVolume", "tbiUsable")
    assert sum(cov[name] for name in six) == cov["barRows"]
    assert run.months(BTC)["2024-01"] == (8, 1, 8)
    assert "missing 3, negative 1, zero 1, equal to volume 1, above volume 1, usable for tbi 1" in run.stdout


# ---- 4. field 10 reasons ----


def _stamp(rows: list[str]) -> dict[int, str]:
    """Give each row text its own day of 2024-01 as time (the rows are built with time 0)."""
    out = {}
    for i, text in enumerate(rows):
        t = nth_day(2024, 1, 1, i)
        out[t] = str(t) + text[1:]
    return out


def test_4_field_10_reasons_each_alone_and_in_order(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    rows = [
        krow(0, width=10),  # field 10 absent
        krow(0, tq=""),  # blank
        krow(0, tq="nan"),  # not finite
        krow(0, tq="0"),
        krow(0, tq="-3"),
        krow(0, q=""),  # quote volume blank
        krow(0, q="0"),
        krow(0, q="nan"),
        krow(0, q="-5"),
        krow(0, q="0", width=10),  # field 10 absent and quote volume zero: counted once, under the first
        krow(0, q="0", tq="0"),  # field 10 zero and quote volume zero: under field 10
        krow(0, width=8),  # field 9 and field 10 both absent: missing taker-buy volume, no field 10 count
        krow(0, b="100", tq="nan"),  # B equal to V: not usable for tbi, in none of the field 10 counts
        krow(0, b="0", width=10),
        krow(0, b="150", q="0"),
    ]
    run = go(capsys, tmp_path, monthly_files(BTC, _stamp(rows)))
    assert run.code == 0, run.stderr
    cov = run.coverage(BTC)
    assert cov["field10Absent"] == 3  # width 10, blank, and the row with quote volume zero
    assert cov["field10NotPositive"] == 4  # nan, zero, negative, and the row with both zero
    assert cov["quoteVolumeUnusable"] == 4  # blank, zero, nan, negative
    assert cov["field10RatioOutside"] == 0
    assert cov["field10NotConfirming"] == 11
    assert cov["tbiUsable"] == 11
    assert cov["tbiMissing"] == 1
    assert "field 10 absent 3, field 10 not finite or not above zero 4, quote volume unusable 4" in run.stdout
    assert "not confirming in all 11, rows with a bar 15" in run.stdout


# ---- 5. the band edges and the formula ----


def test_5_band_edges_are_inside_and_just_beyond_is_outside(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    rows = [
        krow(0, v="100", b="50", q="1000", tq="400"),  # 1.25
        krow(0, v="100", b="50", q="1000", tq="625"),  # 0.8
        krow(0, v="100", b="50", q="1000", tq="399"),  # outside
        krow(0, v="100", b="50", q="1000", tq="626"),  # outside
        krow(0, v="100", b="50", q="1000", tq="500"),  # 1.0
    ]
    run = go(capsys, tmp_path, monthly_files(BTC, _stamp(rows)))
    assert run.code == 0, run.stderr
    cov = run.coverage(BTC)
    assert cov["field10RatioOutside"] == 2
    assert cov["field10NotConfirming"] == 2
    assert "ratio outside the band 2," in run.stdout


def test_5_the_formula_multiplies_before_it_divides(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    # The other order of operations falls outside the band in float arithmetic, the pinned one is exact.
    assert (5 / 6) / (6 / 9) != 1.25
    assert (4 / 7) / (5 / 7) != 0.8
    assert (5 * 9) / (6 * 6) == 1.25
    assert (4 * 7) / (7 * 5) == 0.8
    rows = [krow(0, v="6", b="5", q="9", tq="6"), krow(0, v="7", b="4", q="7", tq="5")]
    run = go(capsys, tmp_path, monthly_files(BTC, _stamp(rows)))
    assert run.code == 0, run.stderr
    cov = run.coverage(BTC)
    assert cov["tbiUsable"] == 2
    assert cov["field10RatioOutside"] == 0


# ---- 6. the 0.1% threshold ----


def test_6_field9_confirmed_threshold() -> None:
    assert field9_confirmed(1, 1000)
    assert not field9_confirmed(2, 1000)
    assert not field9_confirmed(1, 999)
    assert field9_confirmed(0, 0)


def _threshold_tree(not_confirming: int) -> list[F]:
    """2,000 bar rows (500 with B equal to V) plus 1,000 rows with volume zero, `not_confirming` rows of them bad."""
    kinds = ["zero"] * 1000 + ["equal"] * 500 + ["bad"] * not_confirming + ["good"] * (1500 - not_confirming)
    make = {
        "zero": lambda t: krow(t, v="0", b="0", q="0", tq="0"),
        "equal": lambda t: krow(t, v="100", b="100"),
        "bad": lambda t: krow(t, tq="100"),  # ratio 5
        "good": lambda t: krow(t),
    }
    files: list[F] = []
    for j, symbol in enumerate((BTC, ETH)):
        rows = {nth_day(2020, 1, 1, i): make[kinds[1500 * j + i]](nth_day(2020, 1, 1, i)) for i in range(1500)}
        files += monthly_files(symbol, rows)
    return files


@pytest.mark.parametrize(("not_confirming", "confirmed"), [(2, True), (3, False)])
def test_6_threshold_through_count_and_rule(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, not_confirming: int, confirmed: bool
) -> None:
    base = tmp_path / f"t{not_confirming}"
    base.mkdir()
    classes = write_classes(base / "c.json")
    counted = run_count(capsys, build_tree(base, _threshold_tree(not_confirming)), base / "out", classes)
    assert counted.code == 0, counted.stderr
    rule = run_rule(capsys, base / "out", classes, base / "verdict.json")
    assert rule.code == 0, rule.stderr
    field9 = json.loads((base / "verdict.json").read_text(encoding="utf-8"))["field9"]
    assert field9 == {"notConfirming": not_confirming, "barRows": 2000, "confirmed": confirmed}
    assert ("tbi: leaves Stage 1 (field 9 not confirmed)" in rule.stdout) is (not confirmed)


# ---- 7. the strict version ----


def test_7_rows_that_cannot_be_checked_remove_tbi(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    rows = [krow(0, width=10), krow(0, q="0")] + [krow(0)] * 8
    base = tmp_path / "strict"
    base.mkdir()
    classes = write_classes(base / "c.json")
    counted = run_count(capsys, build_tree(base, monthly_files(BTC, _stamp(rows))), base / "out", classes)
    assert counted.code == 0, counted.stderr
    cov = counted.coverage(BTC)
    assert (cov["field10Absent"], cov["quoteVolumeUnusable"], cov["field10RatioOutside"]) == (1, 1, 0)
    assert cov["field10NotConfirming"] == 2
    rule = run_rule(capsys, base / "out", classes, base / "verdict.json")
    assert rule.code == 0, rule.stderr
    field9 = json.loads((base / "verdict.json").read_text(encoding="utf-8"))["field9"]
    assert field9 == {"notConfirming": 2, "barRows": 10, "confirmed": False}
    assert f"tbi: leaves Stage 1 ({REASON_FIELD9})" in rule.stdout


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
    real = xs2.parse_number

    def record(text: str) -> float:
        received.append(text)
        return real(text)

    _Recorder.opened = []
    monkeypatch.setattr(zipfile, "ZipFile", _Recorder)
    monkeypatch.setattr(xs2, "parse_number", record)
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    assert len(_Recorder.opened) == 1
    assert _Recorder.opened[0].endswith("BTCUSDT-2024-12.zip")
    assert BAD_TEXT not in received
    assert len(received) == 8  # two kept rows, four converted fields each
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
    for text in (marker, PRICE, "entry.csv", "\xff", "\ufffd", "0xff", "codec"):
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


# ---- 10. value discipline ----


def _discipline_files() -> tuple[list[F], list[str]]:
    """Two files. The first has text in the price, close time and trades fields, the second has real prices."""
    t1, t2, t3 = (ms(2024, 1, d) for d in (1, 2, 3))
    cut = EXPLORE_END_MS
    row = "{t},{p},{p},{p},{p},{v},{c},{q},{n},{b},{tq},0"
    jan = kline_text(
        [
            row.format(t=t1, p=BAD_TEXT, v="111", c=BAD_TEXT, q="2222", n=BAD_TEXT, b="33", tq="444"),
            row.format(t=t2, p=BAD_TEXT, v="112", c=BAD_TEXT, q="", n=BAD_TEXT, b="34", tq="445"),
            ",".join([str(t3), BAD_TEXT, BAD_TEXT, BAD_TEXT, BAD_TEXT, "113", BAD_TEXT, "2224", BAD_TEXT]),
        ]
    )
    feb_t = ms(2024, 2, 1)
    feb = kline_text(
        [
            row.format(t=feb_t, p=PRICE, v="121", c=feb_t + DAY - 1, q="3331", n="TRADESX", b="35", tq=""),
            row.format(t=cut, p=PRICE, v="999", c=cut + DAY - 1, q="998", n="TRADESX", b="997", tq="996"),
        ]
    )
    expected = ["111", "2222", "33", "444", "112", "", "34", "445", "113", "2224", "", "", "121", "3331", "35", ""]
    return [F(BTC, "2024-01", jan), F(BTC, "2024-02", feb)], expected


def test_10_only_four_fields_of_each_kept_row_are_converted(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files, expected = _discipline_files()
    received: list[str] = []
    real = xs2.parse_number

    def record(text: str) -> float:
        received.append(text)
        return real(text)

    monkeypatch.setattr(xs2, "parse_number", record)
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    assert Counter(received) == Counter(expected)
    for text in (BAD_TEXT, PRICE, "TRADESX", str(ms(2024, 2, 1) + DAY - 1), "997", "998", "999", "996"):
        assert text not in received
    everything = run.everything()
    for text in (BAD_TEXT, PRICE, "TRADESX"):
        assert text not in everything
    assert run.coverage(BTC)["rows"] == 4


def test_10_the_source_has_one_conversion_and_no_other_route() -> None:
    source = Path(xs2.__file__).read_text(encoding="utf-8")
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
    source = Path(xs2.__file__).read_text(encoding="utf-8")
    assert conversion_violations(source) == []


def test_10_the_conversion_scan_catches_a_second_route_and_allows_the_known_ones() -> None:
    allowed = (
        "def parse_number(text):\n    return float(text)\n"
        "def classify_rows(a):\n    n = int(a.sum())\n    return np.array(a, dtype=bool), np.zeros(n, dtype=np.int64)\n"
        "def _whole(text):\n    return int(text)\n"
    )
    assert conversion_violations(allowed) == []
    second_routes = [
        "def read_kline_file_counts(fields):\n    return int(fields[8])\n",
        "def read_kline_file_counts(fields):\n    return float(fields[8])\n",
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
    for text in ("", "  ", "abc", "nan", "inf", "-inf", "1e999"):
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
    assert (cov["duplicates"], cov["offGrid"], cov["rows"], cov["barRows"], cov["tbiUsable"]) == (0, 1, 2, 2, 2)
    assert run.months(BTC)["2024-01"] == (2, 2, 2)
    assert "duplicates 0, off grid 1," in run.stdout


def test_11_a_repeated_day_counts_once_and_the_first_row_in_manifest_order_wins(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    day5 = ms(2024, 1, 5)
    files = [
        F(BTC, "2024-01", kline_text([krow(ms(2024, 1, 4)), krow(day5)])),
        F(BTC, "2024-01-05", kline_text([krow(day5, b="100")])),
    ]
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    cov = run.coverage(BTC)
    assert (cov["duplicates"], cov["rows"], cov["tbiUsable"], cov["tbiEqualVolume"]) == (1, 2, 2, 0)
    assert run.months(BTC)["2024-01"] == (2, 2, 2)


def test_11_a_2019_row_is_in_the_row_counts_and_in_no_month(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    files = [
        F(BTC, "2019-12", kline_text([krow(ms(2019, 12, 31))])),
        F(BTC, "2020-01", kline_text([krow(ms(2020, 1, 1))])),
    ]
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    cov = run.coverage(BTC)
    assert (cov["rows"], cov["barRows"], cov["tbiUsable"]) == (2, 2, 2)
    months = run.months(BTC)
    assert len(months) == 60
    assert sum(v[0] for v in months.values()) == 1
    assert months["2020-01"] == (1, 1, 1)


def test_11_blank_lines_a_bom_crlf_and_rows_wider_than_twelve_fields_read_by_position(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    lines = [
        "\ufeff" + KLINE_HEADER,
        "",
        krow(ms(2024, 1, 1)),  # twelve fields, usable
        "   ",
        krow(ms(2024, 1, 2), v="200", b="80", q="2000", tq="800") + ",extra",  # usable, ratio 1
        krow(ms(2024, 1, 3), v="300", b="300") + ",x",  # B equal to V
        krow(ms(2024, 1, 4), v="0") + ",x",  # no bar
        krow(ms(2024, 1, 5), tq="100") + ",x",  # field 10 outside the band
        krow(ms(2024, 1, 6), q="0") + ",x",  # quote volume unusable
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
    assert (cov["tbiEqualVolume"], cov["tbiUsable"]) == (1, 4)
    assert (cov["field10Absent"], cov["field10NotPositive"]) == (0, 0)
    assert (cov["quoteVolumeUnusable"], cov["field10RatioOutside"], cov["field10NotConfirming"]) == (1, 1, 2)
    assert run.months(BTC)["2024-01"] == (5, 4, 5)


# ---- 12. month figures on a hand-built panel ----


def test_12_month_figures_on_a_hand_built_panel(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    a_rows: dict[int, str] = {}
    for d in range(11, 32):  # Jan: 21 bar days, the last six with B equal to V
        t = ms(2024, 1, d)
        a_rows[t] = krow(t, b="100" if d >= 26 else "50")
    for d in range(1, 30):  # Feb: 29 days, one with no volume
        t = ms(2024, 2, d)
        a_rows[t] = krow(t, v="0", b="0", q="0", tq="0") if d == 10 else krow(t)
    b_rows = {ms(2024, 1, d): krow(ms(2024, 1, d)) for d in range(1, 20)}
    b_rows.update({ms(2024, 2, d): krow(ms(2024, 2, d)) for d in range(1, 21)})
    files = monthly_files(BTC, a_rows) + monthly_files(ETH, b_rows)
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    assert run.months(BTC)["2024-01"] == (21, 15, 21)
    assert run.months(BTC)["2024-02"] == (28, 28, 28)
    assert run.months(ETH)["2024-01"] == (19, 19, 19)
    assert run.months(ETH)["2024-02"] == (20, 20, 20)
    assert run.months(BTC)["2024-03"] == (0, 0, 0)
    monthly = {
        r["month"]: (int(r["symbolsWithBars"]), int(r["tbiInput"]), int(r["clvInput"]))
        for r in run.table("monthly.csv")
    }
    assert len(monthly) == 60
    assert monthly["2024-01"] == (1, 0, 1)  # BTC has 6 unusable days for tbi, ETH has 19 bar days
    assert monthly["2024-02"] == (2, 2, 2)
    assert all(v == (0, 0, 0) for m, v in monthly.items() if m not in ("2024-01", "2024-02"))


# ---- 13. tie to the sandbox reader ----


def test_13_bar_and_usable_days_equal_those_of_the_sandbox_reader(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    rows_a = {
        ms(2024, 1, d): krow(ms(2024, 1, d), v="0" if d == 3 else "100", b="40" if d % 2 else "100")
        for d in range(1, 29)
    }
    rows_a[ms(2024, 1, 29)] = krow(ms(2024, 1, 29), width=9)  # no field 9: nan
    rows_a[ms(2024, 1, 30)] = krow(ms(2024, 1, 30), b="0")
    daily = {ms(2024, 2, 1): krow(ms(2024, 2, 1), b="10"), ms(2024, 2, 2): krow(ms(2024, 2, 2), v="5", b="9")}
    monthly = monthly_files(BTC, rows_a)
    files = [
        *monthly,
        F(BTC, "2024-02-01", kline_text([daily[ms(2024, 2, 1)]])),
        F(BTC, "2024-02-02", kline_text([daily[ms(2024, 2, 2)]])),
    ]
    base = tmp_path / "tie"
    base.mkdir()
    pulls = build_tree(base, files)
    run = run_count(capsys, pulls, base / "out", write_classes(base / "c.json"))
    assert run.code == 0, run.stderr
    bars: dict[str, set[int]] = {}
    usable: dict[str, set[int]] = {}
    for f in files:
        frame = read_kline_file(pulls.joinpath("um-1d", "zips", *file_key(f).split("/")))
        for t, v, b in zip(frame["openTime"], frame["volume"], frame["takerBuyVolume"], strict=True):
            month = month_of(int(t))
            if v > 0:
                bars.setdefault(month, set()).add(int(t))
                if 0 < b < v:
                    usable.setdefault(month, set()).add(int(t))
    for month, (bar_days, tbi_days, clv_days) in run.months(BTC).items():
        assert bar_days == len(bars.get(month, set()))
        assert tbi_days == len(usable.get(month, set()))
        assert clv_days == bar_days
    assert run.months(BTC)["2024-01"][0] == 29  # 30 rows less the zero-volume day


# ---- 14. refusals ----


@pytest.mark.parametrize("name", xs2.OUTPUT_NAMES)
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
        xs2.main(["count", "--pulls", str(wrong), "--out", str(base / "out4")])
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
    assert sorted(run.outputs()) == sorted(xs2.OUTPUT_NAMES)


# ---- 15. determinism, stdout shape, marking ----

NAME_FIELD = r"[A-Za-z_][A-Za-z0-9_ ]*"
TABLE_LINE = r"\| (?:month|:---|\d{4}-\d{2}) \|(?: (?:symbolsWithBars|tbiInput|clvInput|---:|\d+) \|){3}"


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
        r"taker-buy volume on bars: missing \d+, negative \d+, zero \d+, equal to volume \d+, above volume \d+, "
        r"usable for tbi \d+",
        r"field 10 check: ratio outside the band \d+, field 10 absent \d+, field 10 not finite or not above zero \d+, "
        r"quote volume unusable \d+, not confirming in all \d+, rows with a bar \d+",
        r"included symbols \d+, with a period before 2025 \d+, without \d+",
        TABLE_LINE,
        re.escape(f"classes: {classes}"),
        *(re.escape(str(out / name)) + r" sha256 [0-9a-f]{64}" for name in xs2.OUTPUT_NAMES),
        r"elapsed \d+\.\d",
    ]


def _determinism_files() -> list[F]:
    rows = {nth_day(2024, 1, 1, i): krow(nth_day(2024, 1, 1, i), b=str(10 + i)) for i in range(25)}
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
        "| month | symbolsWithBars | tbiInput | clvInput |",
        "| :--- | ---: | ---: | ---: |",
        "| 2020-01 | 0 | 12 | 3 |",
        f"name line, files 2: {KLINE_HEADER}",
        "name line, files 1: not printed",
        f"classes: {classes}",
        f"{out / 'coverage.csv'} sha256 {HEX_A}",
    ]
    leaked = [
        "| 2020-01 | 0 | 12.5 | 3 |",
        "| 987.654 | 0 | 12 | 3 |",
        "| 2020-01 | 0 | 12 | 3 | 4 |",
        "| 2020-01 | 0 | 12 |",
        "| month | symbolsWithBars | tbiInput | 987.654 |",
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
    heads = {name: (run.out / name).read_text(encoding="utf-8").splitlines()[1] for name in xs2.OUTPUT_NAMES[:3]}
    assert heads["coverage.csv"] == (
        "symbol,rows,offGrid,duplicates,volumeZero,volumeOther,barRows,tbiMissing,tbiNegative,tbiZero,tbiEqualVolume,"
        "tbiAboveVolume,tbiUsable,field10Absent,field10NotPositive,quoteVolumeUnusable,field10RatioOutside,"
        "field10NotConfirming"
    )
    assert heads["monthly_by_symbol.csv"] == "symbol,month,barDays,tbiUsableDays,clvUsableDays"
    assert heads["monthly.csv"] == "month,symbolsWithBars,tbiInput,clvInput"
    assert len(run.table("monthly_by_symbol.csv")) == 60 * 2
    assert len(run.table("monthly.csv")) == 60
    assert tuple(heads["coverage.csv"].split(",")) == COVERAGE_COLUMNS
    assert tuple(heads["monthly_by_symbol.csv"].split(",")) == MONTHLY_BY_SYMBOL_COLUMNS


# ---- 16. the input rule, pure functions ----


def _row(symbol: str, bar: int, usable: int, month: str = "2020-01", clv: int | None = None) -> MonthRow:
    return MonthRow(symbol, month, bar, usable, bar if clv is None else clv)


def test_16a_day_level_input() -> None:
    def tbi_input(bar: int, usable: int) -> tuple[int, int]:
        (c,) = [c for c in monthly_counts([_row("A", bar, usable)], {"A"}) if c.month == "2020-01"]
        return c.symbols_with_bars, c.symbols_with_input["tbi"]

    assert tbi_input(20, 19) == (1, 1)
    assert tbi_input(20, 18) == (1, 0)
    assert tbi_input(19, 19) == (0, 0)  # no bars at all
    assert tbi_input(25, 24) == (1, 1)
    assert tbi_input(25, 25) == (1, 1)
    with pytest.raises(ValueError, match="more usable days"):
        monthly_counts([_row("A", 20, 21)], {"A"})


def test_16b_share_and_floor_edges() -> None:
    assert meets_rule(95, 100)
    assert not meets_rule(94, 100)
    assert meets_rule(50, 50)
    assert not meets_rule(49, 49)
    assert meets_share(49, 49)  # the floor fails alone
    assert meets_share(0, 0)
    assert not meets_share(94, 100)


def _counts(
    overrides: dict[str, tuple[int, int, int]], default: tuple[int, int, int] = (60, 60, 60)
) -> list[MonthCounts]:
    out = []
    for month in MONTHS:
        bars, tbi, clv = overrides.get(month, default)
        out.append(MonthCounts(month, bars, {"tbi": tbi, "clv": clv}))
    return out


def _flags(counts: Sequence[MonthCounts], signal: str = "tbi") -> tuple[list[bool], list[bool]]:
    rule = [meets_rule(c.symbols_with_input[signal], c.symbols_with_bars) for c in counts]
    share = [meets_share(c.symbols_with_input[signal], c.symbols_with_bars) for c in counts]
    return rule, share


def test_16c_masked_months_share_fails_only() -> None:
    # 2020-01 and 2020-02: 40 symbols, all with input (the floor fails alone, kept). 2020-03: share fails (masked).
    first_panel = {"2020-01": (40, 40, 40), "2020-02": (40, 40, 40), "2020-03": (60, 50, 50)}
    rule, share = _flags(_counts(first_panel))
    first = first_usable_month(rule)
    assert first == "2020-04"
    assert masked_months(share, first) == ["2020-03"]
    # No symbol with bars in 2020-01 is not masked, 60 with bars and 50 with input in 2020-02 is.
    second_panel = {"2020-01": (0, 0, 0), "2020-02": (60, 50, 50)}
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
    enters = apply_input_rule(_counts({"2021-09": (60, 0, 0)}), 0, 1000)
    assert enters["tbi"].enters
    assert (enters["tbi"].first_month, enters["tbi"].reason) == ("2021-10", None)
    assert enters["clv"].enters
    leaves = apply_input_rule(_counts({"2021-10": (60, 0, 0)}), 0, 1000)
    assert not leaves["tbi"].enters
    assert (leaves["tbi"].first_month, leaves["tbi"].reason) == ("2021-11", REASON_LATE)
    assert not leaves["clv"].enters


def test_16e_a_failing_month_late_in_the_span() -> None:
    last = apply_input_rule(_counts({"2024-12": (60, 0, 0)}), 0, 1000)
    assert (last["tbi"].enters, last["tbi"].first_month, last["tbi"].reason) == (False, None, REASON_NO_MONTH)
    assert last["tbi"].masked == []
    mid = apply_input_rule(_counts({"2023-06": (60, 0, 0)}), 0, 1000)
    assert (mid["clv"].enters, mid["clv"].first_month, mid["clv"].reason) == (False, "2023-07", REASON_LATE)
    assert mid["clv"].masked == ["2023-06"]


def test_16f_field_9_not_confirmed_removes_tbi_only_and_the_reason_comes_first() -> None:
    verdict = apply_input_rule(_counts({}), 2, 1000)
    assert not verdict["tbi"].enters
    assert verdict["tbi"].reason == REASON_FIELD9
    assert verdict["tbi"].first_month == "2020-01"
    assert verdict["clv"].enters
    none_first = apply_input_rule(_counts({"2024-12": (60, 0, 60)}), 2, 1000)
    assert none_first["tbi"].first_month is None
    assert none_first["tbi"].reason == REASON_FIELD9
    assert none_first["clv"].enters
    both = apply_input_rule(_counts({"2024-12": (60, 0, 0)}), 2, 1000)
    lines = verdict_lines(both)
    assert lines == [
        f"tbi: leaves Stage 1 ({REASON_FIELD9}), F_s none",
        f"clv: leaves Stage 1 ({REASON_NO_MONTH}), F_s none",
        "signals entering: none",
        "XS2 closed unrun",
    ]


def test_16f_verdict_lines_when_one_or_both_enter() -> None:
    panel = _counts({"2020-01": (40, 40, 40), "2020-02": (40, 40, 40), "2020-03": (60, 50, 50)})
    assert verdict_lines(apply_input_rule(panel, 0, 1000)) == [
        "tbi: enters Stage 1, F_s 2020-04, months made unusable 1: 2020-03",
        "clv: enters Stage 1, F_s 2020-04, months made unusable 1: 2020-03",
        "signals entering: tbi, clv",
    ]
    assert verdict_lines(apply_input_rule(_counts({}), 0, 1000))[0] == (
        "tbi: enters Stage 1, F_s 2020-01, months made unusable 0: none"
    )
    assert verdict_lines(apply_input_rule(_counts({}), 5, 1000)) == [
        f"tbi: leaves Stage 1 ({REASON_FIELD9}), F_s 2020-01",
        "clv: enters Stage 1, F_s 2020-01, months made unusable 0: none",
        "signals entering: clv",
    ]


def test_16g_symbols_outside_the_included_set_are_ignored() -> None:
    rows = [_row("A", 25, 25), _row("OUT", 25, 0), _row("OUT2", 5, 9)]
    (jan,) = [c for c in monthly_counts(rows, {"A"}) if c.month == "2020-01"]
    assert (jan.symbols_with_bars, jan.symbols_with_input) == (1, {"tbi": 1, "clv": 1})
    assert all(c.symbols_with_bars == 0 for c in monthly_counts(rows, {"A"}) if c.month != "2020-01")
    with pytest.raises(ValueError, match="more usable days"):
        monthly_counts(rows, {"A", "OUT2"})
    assert len(monthly_counts([], set())) == 60


# ---- 17. the command rule ----


def _write_stage0(
    folder: Path, symbols: Sequence[str], *, bar: int = 25, usable: int = 25, not_confirming: int = 0
) -> None:
    folder.mkdir(parents=True)
    with (folder / "monthly_by_symbol.csv").open("w", encoding="utf-8", newline="") as handle:
        handle.write(f"# {MARKING}\n")
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(MONTHLY_BY_SYMBOL_COLUMNS)
        for symbol in symbols:
            for month in MONTHS:
                writer.writerow([symbol, month, bar, usable, bar])
    with (folder / "coverage.csv").open("w", encoding="utf-8", newline="") as handle:
        handle.write(f"# {MARKING}\n")
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(COVERAGE_COLUMNS)
        for symbol in symbols:
            row = dict.fromkeys(COVERAGE_COLUMNS[1:], 0)
            row["rows"] = row["barRows"] = 1500
            row["tbiUsable"] = 1500
            row["field10NotConfirming"] = not_confirming
            writer.writerow([symbol, *(row[name] for name in COVERAGE_COLUMNS[1:])])


def _sixty_symbols() -> list[str]:
    return [*REQUIRED_COINS, *(f"X{i:02d}USDT" for i in range(50))]


def test_17_rule_through_the_cli(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    symbols = _sixty_symbols()
    stage0 = tmp_path / "stage0"
    _write_stage0(stage0, symbols)
    classes = write_classes(tmp_path / "c.json", extra_kept=symbols[len(REQUIRED_COINS) :])
    first = run_rule(capsys, stage0, classes, tmp_path / "v1.json")
    assert first.code == 0, first.stderr
    lines = first.stdout.splitlines()
    assert lines[:3] == [
        "tbi: enters Stage 1, F_s 2020-01, months made unusable 0: none",
        "clv: enters Stage 1, F_s 2020-01, months made unusable 0: none",
        "signals entering: tbi, clv",
    ]
    assert len(lines) == 7
    assert all(re.fullmatch(r".* sha256 [0-9a-f]{64}", line) for line in lines[3:])
    assert lines[3].startswith(str(tmp_path / "v1.json"))
    assert lines[4].startswith(str(stage0 / "monthly_by_symbol.csv"))
    assert lines[5].startswith(str(stage0 / "coverage.csv"))
    assert lines[6].startswith(str(classes))
    second = run_rule(capsys, stage0, classes, tmp_path / "v2.json")
    assert second.code == 0
    assert (tmp_path / "v1.json").read_bytes() == (tmp_path / "v2.json").read_bytes()
    assert stat.S_IMODE((tmp_path / "v1.json").stat().st_mode) == 0o444
    document = json.loads((tmp_path / "v1.json").read_text(encoding="utf-8"))
    assert sorted(document) == ["field9", "inputs", "marking", "monthly", "schema", "signals"]
    assert document["marking"] == MARKING
    assert document["schema"] == "xs2-input-rule-1"
    assert len(document["monthly"]) == 60
    assert document["monthly"][0] == {"month": "2020-01", "symbolsWithBars": 60, "tbiInput": 60, "clvInput": 60}
    assert document["field9"] == {"notConfirming": 0, "barRows": 90000, "confirmed": True}
    assert document["signals"]["tbi"] == {"enters": True, "reason": None, "firstMonth": "2020-01", "masked": []}
    refused = run_rule(capsys, stage0, classes, tmp_path / "v1.json")
    assert (refused.code, refused.stdout) == (2, "")
    assert refused.stderr.startswith("bad input:")


def test_17_rule_ignores_symbols_outside_the_classes_file(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    stage0 = tmp_path / "stage0"
    _write_stage0(stage0, _sixty_symbols())
    classes = write_classes(tmp_path / "c.json")  # only the ten coins are included: below the floor of 50
    run = run_rule(capsys, stage0, classes, tmp_path / "v.json")
    assert run.code == 0, run.stderr
    assert run.stdout.splitlines()[:4] == [
        f"tbi: leaves Stage 1 ({REASON_NO_MONTH}), F_s none",
        f"clv: leaves Stage 1 ({REASON_NO_MONTH}), F_s none",
        "signals entering: none",
        "XS2 closed unrun",
    ]


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _break_header(folder: Path) -> None:
    path = folder / "coverage.csv"
    path.write_text(_text(path).replace("symbol,rows,", "symbol,rows2,", 1), encoding="utf-8")


def _break_monthly_header(folder: Path) -> None:
    path = folder / "monthly_by_symbol.csv"
    path.write_text(_text(path).replace("barDays", "bars", 1), encoding="utf-8")


def _repeat_a_row(folder: Path) -> None:
    path = folder / "monthly_by_symbol.csv"
    lines = _text(path).splitlines()
    lines[3] = lines[2]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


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
    path.write_text(_text(path) + "ZZZUSDT,2020-01,1,1,1\n", encoding="utf-8")


def _fraction(folder: Path) -> None:
    path = folder / "monthly_by_symbol.csv"
    path.write_text(_text(path).replace(",25,25,25", ",25.5,25,25", 1), encoding="utf-8")


def _negative(folder: Path) -> None:
    path = folder / "coverage.csv"
    path.write_text(_text(path).replace(",1500,", ",-1,", 1), encoding="utf-8")


def _blank(folder: Path) -> None:
    path = folder / "monthly_by_symbol.csv"
    path.write_text(_text(path).replace(",25,25,25", ",25,,25", 1), encoding="utf-8")


def _usable_above_bar(folder: Path) -> None:
    path = folder / "monthly_by_symbol.csv"
    path.write_text(_text(path).replace(",25,25,25", ",25,26,25", 1), encoding="utf-8")


@pytest.mark.parametrize(
    "damage",
    [
        _break_header,
        _break_monthly_header,
        _repeat_a_row,
        _drop_a_month,
        _month_outside,
        _unknown_symbol,
        _fraction,
        _negative,
        _blank,
        _usable_above_bar,
    ],
)
def test_17_rule_refuses_damaged_input(capsys: pytest.CaptureFixture[str], tmp_path: Path, damage: Any) -> None:
    stage0 = tmp_path / "stage0"
    _write_stage0(stage0, list(REQUIRED_COINS))
    damage(stage0)
    run = run_rule(capsys, stage0, write_classes(tmp_path / "c.json"), tmp_path / "v.json")
    assert (run.code, run.stdout) == (2, "")
    assert run.stderr.startswith("bad input:")
    assert not (tmp_path / "v.json").exists()


def test_17_end_to_end_on_a_tiny_tree_both_signals_leave_on_the_floor(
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
    assert run.stdout.splitlines()[:4] == [
        f"tbi: leaves Stage 1 ({REASON_NO_MONTH}), F_s none",
        f"clv: leaves Stage 1 ({REASON_NO_MONTH}), F_s none",
        "signals entering: none",
        "XS2 closed unrun",
    ]
    document = json.loads((base / "verdict.json").read_text(encoding="utf-8"))
    assert document["monthly"][0] == {"month": "2020-01", "symbolsWithBars": 1, "tbiInput": 1, "clvInput": 1}
    assert document["field9"]["confirmed"] is True
