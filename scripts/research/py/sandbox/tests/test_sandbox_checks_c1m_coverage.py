"""Tests for sandbox.checks.c1m_coverage: the return-free data-coverage check of the pulls (build brief 29).

Every tree here is synthetic and lives under `tmp_path`. No real pull, export or data folder is read.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import zipfile
import zlib
from collections.abc import Sequence
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from sandbox import EXPLORE_END_MS, HISTORY_END
from sandbox.bars import funding_settlement_hour
from sandbox.checks import c1m_coverage as cov
from sandbox.checks.c1m_coverage import (
    EXPECTED_METRICS_HEADER,
    INPUTS,
    LOCKED_METRICS_FILES,
    METRIC_COLUMNS,
    grid_figures,
    is_cut_row,
    map_spot_symbol,
    month_day_counts,
    months_present,
    unique_on_grid,
)
from sandbox.x1_universe import REQUIRED_COINS

HOUR = 3_600_000
DAY = 86_400_000
STEP_5M = 300_000
PULL_IDS = tuple(spec.pull_id for spec in INPUTS)
NUMBER_TEXT = "NOTANUMBER"
PRICE_TEXT = "987.654"
HEX_A = "a" * 64
HEX_B = "b" * 64
PERP_REASON = "exchange:perpetual-coin-usdt"
METRICS_HEADER = ",".join(EXPECTED_METRICS_HEADER)
KLINE_HEADER = "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,ignore"


def ms(year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, second, tzinfo=UTC).timestamp()) * 1000


def hours(start: int, n: int) -> list[int]:
    return [start + i * HOUR for i in range(n)]


def day_range(first: date, last: date) -> list[int]:
    """Daily open times from `first` to `last`, both included."""
    start = ms(first.year, first.month, first.day)
    return [start + i * DAY for i in range((last - first).days + 1)]


def dt_text(t_ms: int) -> str:
    return datetime.fromtimestamp(t_ms // 1000, UTC).strftime("%Y-%m-%d %H:%M:%S")


# ---- text builders ----


def kline_text(times: Sequence[int], value: str = NUMBER_TEXT, header: bool = False) -> str:
    lines = [KLINE_HEADER] if header else []
    lines += [f"{t},{value},{value},{value},{value},{value},{t + 1},{value},{value},{value},{value},0" for t in times]
    return "\n".join(lines) + "\n"


def funding_text(rows: Sequence[tuple[int, str]], header: bool = True, rate: str = NUMBER_TEXT) -> str:
    lines = ["calc_time,funding_interval_hours,last_funding_rate"] if header else []
    lines += [f"{t},{interval},{rate}" for t, interval in rows]
    return "\n".join(lines) + "\n"


def metrics_text(
    times: Sequence[int],
    header: str | None = METRICS_HEADER,
    values: Sequence[str] = (NUMBER_TEXT,) * 6,
    values_by_time: dict[int, Sequence[str]] | None = None,
) -> str:
    lines = [header] if header is not None else []
    for t in times:
        row_values = (values_by_time or {}).get(t, values)
        lines.append(f"{dt_text(t)},SYM,{','.join(row_values)}")
    return "\n".join(lines) + "\n"


# ---- tree builders ----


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


def file_key(pull_id: str, f: F) -> str:
    return f"data/{pull_id}/{f.symbol}/{f.symbol}-{f.period}.zip"


def write_pull(root: Path, pull_id: str, files: Sequence[F], dataset: str | None = None) -> None:
    root.mkdir(parents=True)
    symbols = sorted({f.symbol for f in files})
    plan = {"dataset": dataset or pull_id, "historyEnd": HISTORY_END, "symbols": [{"symbol": s} for s in symbols]}
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    manifest = []
    for f in files:
        key = file_key(pull_id, f)
        manifest.append({"key": key, "symbol": f.symbol, "period": f.period, "rows": f.manifest_rows()})
        path = root.joinpath("zips", *key.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(f.text, bytes):
            path.write_bytes(f.text)
        else:
            with zipfile.ZipFile(path, "w") as zf:
                zf.writestr(f"{f.symbol}-{f.period}.csv", f.text)
    (root / "manifest.jsonl").write_text("".join(json.dumps(m) + "\n" for m in manifest), encoding="utf-8")


def build_tree(base: Path, files: dict[str, Sequence[F]], datasets: dict[str, str] | None = None) -> Path:
    """The folder that holds the six pull folders. A pull that `files` leaves out is written empty."""
    pulls = base / "pulls"
    for pull_id in PULL_IDS:
        write_pull(pulls / pull_id, pull_id, files.get(pull_id, ()), (datasets or {}).get(pull_id))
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


@dataclass
class Run:
    code: int
    stdout: str
    stderr: str
    out: Path

    def doc(self) -> dict[str, Any]:
        return json.loads((self.out / "coverage.json").read_text(encoding="utf-8"))

    def rows(self, name: str) -> list[dict[str, str]]:
        with (self.out / name).open(encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    def outputs(self) -> dict[str, str]:
        return {p.name: p.read_text(encoding="utf-8") for p in sorted(self.out.iterdir())}


def run_cli(
    capsys: pytest.CaptureFixture[str],
    pulls: Path,
    out: Path,
    classes: Path,
    workers: int = 1,
) -> Run:
    capsys.readouterr()
    code = cov.main(["--pulls", str(pulls), "--out", str(out), "--classes", str(classes), "--workers", str(workers)])
    captured = capsys.readouterr()
    return Run(code, captured.out, captured.err, out)


def go(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    files: dict[str, Sequence[F]],
    *,
    excluded: Sequence[str] = (),
    extra_kept: Sequence[str] = (),
    workers: int = 1,
    name: str = "run",
) -> Run:
    base = tmp_path / name
    base.mkdir()
    pulls = build_tree(base, files)
    classes = write_classes(base / "classes.json", excluded, extra_kept)
    return run_cli(capsys, pulls, base / "out", classes, workers)


def monthly_files(symbol: str, times: Sequence[int], make: Any) -> list[F]:
    """One monthly file per month of `times`, its text made by `make(times_of_the_month)`."""
    by_month: dict[str, list[int]] = {}
    for t in times:
        by_month.setdefault(datetime.fromtimestamp(t // 1000, UTC).strftime("%Y-%m"), []).append(t)
    return [F(symbol, period, make(chunk)) for period, chunk in sorted(by_month.items())]


# ---- 1. grid gaps ----


def test_1_grid_gaps_exact_figures(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    start = ms(2024, 1, 1)
    bars = [t for t in hours(start, 96) if t != start + 5 * HOUR and not (start + 2 * DAY <= t < start + 3 * DAY)]
    files = {
        "um-1h": [
            F("BTCUSDT", "2024-01", kline_text(bars)),
            F("AAAUSDT", "2024-01", kline_text([start + 7 * HOUR])),
            F("BBBUSDT", "2024-01", kline_text([], header=True)),
        ]
    }
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    symbols = run.doc()["symbols"]
    assert symbols["BTCUSDT"]["inputs"]["perp1h"] == {
        "rows": 71,
        "offGrid": 0,
        "duplicates": 0,
        "firstUtc": "2024-01-01T00:00:00Z",
        "lastUtc": "2024-01-04T23:00:00Z",
        "firstDate": "2024-01-01",
        "lastDate": "2024-01-04",
        "days": 3,
        "fullDays": 2,
        "missingSteps": 25,
        "gapStretches": 2,
        "longestGapSteps": 24,
    }
    single = symbols["AAAUSDT"]["inputs"]["perp1h"]
    assert (single["rows"], single["days"], single["fullDays"]) == (1, 1, 0)
    assert (single["missingSteps"], single["gapStretches"], single["longestGapSteps"]) == (0, 0, 0)
    assert single["firstUtc"] == single["lastUtc"] == "2024-01-01T07:00:00Z"
    empty = symbols["BBBUSDT"]["inputs"]["perp1h"]
    assert empty["rows"] == 0
    assert empty["offGrid"] is None
    assert empty["duplicates"] is None
    assert all(empty[k] is None for k in ("firstDate", "lastDate", "days", "fullDays", "missingSteps"))


def test_1_grid_figures_function_on_days_and_5m() -> None:
    times = np.array([ms(2024, 1, 1) + i * DAY for i in (0, 1, 4)], dtype=np.int64)
    fig = grid_figures(times, DAY)
    assert (fig["rows"], fig["days"], fig["fullDays"]) == (3, 3, 3)
    assert (fig["missingSteps"], fig["gapStretches"], fig["longestGapSteps"]) == (2, 1, 2)
    five = np.array([ms(2024, 1, 1) + i * STEP_5M for i in range(288)], dtype=np.int64)
    assert grid_figures(five, STEP_5M)["fullDays"] == 1
    assert grid_figures(five[:-1], STEP_5M)["fullDays"] == 0
    assert grid_figures(np.empty(0, dtype=np.int64), HOUR)["rows"] == 0


# ---- 2. duplicates and off-grid ----


def test_2_monthly_and_daily_duplicates_and_off_grid(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    start = ms(2024, 1, 1)
    monthly = [*hours(start, 48), start + 30 * 60_000]
    daily_jan2 = hours(start + DAY, 24)
    files = {
        "um-1h": [F("BTCUSDT", "2024-01", kline_text(monthly)), F("BTCUSDT", "2024-01-02", kline_text(daily_jan2))]
    }
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    fig = run.doc()["symbols"]["BTCUSDT"]["inputs"]["perp1h"]
    assert fig["rows"] == 48
    assert fig["duplicates"] == 24
    assert fig["offGrid"] == 1
    assert fig["days"] == 2
    assert fig["missingSteps"] == 0
    assert fig["lastUtc"] == "2024-01-02T23:00:00Z"


def test_2_unique_on_grid_function() -> None:
    times = np.array([0, HOUR, HOUR, 1_000, 2 * HOUR], dtype=np.int64)
    grid, extras, duplicates, off_grid = unique_on_grid(times, HOUR, np.array([1, 2, 3, 4, 5]))
    assert grid.tolist() == [0, HOUR, 2 * HOUR]
    assert extras is not None
    assert extras.tolist() == [1, 2, 5]
    assert (duplicates, off_grid) == (1, 1)


# ---- 3. value discipline ----


def _discipline_files(value: str) -> dict[str, Sequence[F]]:
    start = ms(2024, 1, 1)
    settle = [(start + i * 8 * HOUR, "8") for i in range(9)]
    return {
        "um-funding": [F("BTCUSDT", "2024-01", funding_text(settle, rate=value))],
        "um-1h": [F("BTCUSDT", "2024-01", kline_text(hours(start, 72), value))],
        "um-1d": [F("BTCUSDT", "2024-01", kline_text([start, start + DAY, start + 2 * DAY], value))],
        "spot-1h": [F("BTCUSDT", "2024-01", kline_text(hours(start, 72), value))],
        "spot-1d": [F("BTCUSDT", "2024-01", kline_text([start, start + DAY], value))],
        "um-metrics": [
            F("BTCUSDT", "2024-01-01", metrics_text([start + i * STEP_5M for i in range(1, 289)], None, (value,) * 6))
        ],
    }


def test_3_value_fields_are_never_read(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    bad = go(capsys, tmp_path, _discipline_files(NUMBER_TEXT), name="bad")
    good = go(capsys, tmp_path, _discipline_files(PRICE_TEXT), name="good")
    assert bad.code == 0, bad.stderr
    assert good.code == 0, good.stderr
    assert bad.outputs() == good.outputs()
    for run in (bad, good):
        everything = run.stdout + "".join(run.outputs().values())
        assert NUMBER_TEXT not in everything
        assert PRICE_TEXT not in everything


def test_3_funding_interval_field_and_metrics_empty_field(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    start = ms(2024, 1, 1)
    settle = [(start + i * 8 * HOUR, "8") for i in range(6)] + [
        (start + 6 * 8 * HOUR, NUMBER_TEXT),
        (start + 7 * 8 * HOUR, ""),
    ]
    first_day = [start + i * STEP_5M for i in range(0, 288)]
    second_day = [start + DAY + i * STEP_5M for i in range(0, 288)]
    empty_field = {t: ("1", "1", "", "1", "1", "0") for t in first_day}
    files = {
        "um-funding": [F("BTCUSDT", "2024-01", funding_text(settle))],
        "um-metrics": [
            F("BTCUSDT", "2024-01", metrics_text(first_day + second_day, values_by_time=empty_field)),
        ],
    }
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    sym = run.doc()["symbols"]["BTCUSDT"]["inputs"]
    funding = sym["funding"]
    assert funding["intervalHoursSeen"] == {"8": 6, "null": 2}
    assert funding["flags"] == {"noInterval": 2, "tooClose": 0}
    cols = sym["metrics"]["columns"]
    third = cols["topTraderAccountRatio"]
    assert third["rowsWithValue"] == 288
    assert third["firstDateWithValue"] == "2024-01-02"
    for name in METRIC_COLUMNS:
        if name != "topTraderAccountRatio":
            assert cols[name]["rowsWithValue"] == 576
            assert cols[name]["firstDateWithValue"] == "2024-01-01"
    csv_row = next(r for r in run.rows("coverage.csv") if r["symbol"] == "BTCUSDT" and r["input"] == "funding")
    assert (csv_row["noInterval"], csv_row["tooClose"]) == ("2", "0")


# ---- 4. the seal ----


class _Recorder(zipfile.ZipFile):
    opened: list[str] = []

    def __init__(self, file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> None:
        if mode == "r":
            _Recorder.opened.append(str(file))
        super().__init__(file, mode, *args, **kwargs)


def test_4_sealed_files_are_never_opened_and_rows_are_cut(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dec = ms(2024, 12, 1)
    december = [*hours(dec, 31 * 24), ms(2025, 1, 1)]
    files = {
        "um-1h": [
            F("BTCUSDT", "2024-12", kline_text(december)),
            F("BTCUSDT", "2025-01", b"not a zip"),
            F("BTCUSDT", "2025-01-01", b"not a zip"),
        ],
        "um-funding": [
            F(
                "BTCUSDT",
                "2024-12",
                funding_text(
                    [(ms(2024, 12, 31, 16), "8"), (ms(2024, 12, 31, 23, 59, 59) + 999, "8"), (ms(2025, 1, 1, 8), "8")]
                ),
            )
        ],
    }
    _Recorder.opened = []
    monkeypatch.setattr(zipfile, "ZipFile", _Recorder)
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    assert _Recorder.opened, "the recorder saw no open"
    assert not any(re.search(r"-2025-\d\d(-\d\d)?\.zip$", name) for name in _Recorder.opened)
    doc = run.doc()
    assert doc["pulls"]["um-1h"]["filesNotOpened"] == 2
    assert doc["pulls"]["um-1h"]["cutRows"] == 1
    assert doc["pulls"]["um-1h"]["filesOpened"] == 1
    perp = doc["symbols"]["BTCUSDT"]["inputs"]["perp1h"]
    assert perp["rows"] == 31 * 24
    assert perp["lastUtc"] == "2024-12-31T23:00:00Z"
    funding = doc["symbols"]["BTCUSDT"]["inputs"]["funding"]
    assert funding["rows"] == 1
    assert funding["lastUtc"] == "2024-12-31T16:00:00Z"
    assert doc["pulls"]["um-funding"]["cutRows"] == 2
    assert "2025" not in "".join(run.outputs().values())


def test_4_cut_rules_function() -> None:
    assert is_cut_row("klines", EXPLORE_END_MS)
    assert not is_cut_row("klines", EXPLORE_END_MS - 1)
    assert is_cut_row("metrics", EXPLORE_END_MS)
    assert funding_settlement_hour(ms(2024, 12, 31, 23, 59, 59) + 999) == EXPLORE_END_MS
    assert is_cut_row("funding", ms(2024, 12, 31, 23, 59, 59) + 999)
    assert not is_cut_row("funding", ms(2024, 12, 31, 16))


# ---- 5. the locked list ----


def _locked_files(extra: Sequence[F] = ()) -> dict[str, Sequence[F]]:
    day = ms(2024, 3, 1)
    locked = [F(symbol, period, b"not a zip", rows=288) for symbol, period in LOCKED_METRICS_FILES]
    good = F("BTCUSDT", "2024-03-01", metrics_text([day + i * STEP_5M for i in range(1, 289)]))
    return {"um-metrics": [good, *locked, *extra]}


def test_5_locked_files_are_listed_and_not_opened(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    run = go(capsys, tmp_path, _locked_files())
    assert run.code == 0, run.stderr
    pull = run.doc()["pulls"]["um-metrics"]
    assert pull["lockedNotRead"] == [
        "AERGOUSDT-metrics-2024-12-31.zip",
        "LITUSDT-metrics-2024-12-31.zip",
        "SXPUSDT-metrics-2024-12-31.zip",
    ]
    assert (pull["files"], pull["filesOpened"], pull["filesNotOpened"]) == (4, 1, 0)
    assert run.doc()["symbols"]["AERGOUSDT"]["inputs"]["metrics"]["rows"] == 0
    assert "locked names: AERGOUSDT-metrics-2024-12-31.zip, LITUSDT-metrics-2024-12-31.zip" in run.stdout
    assert "locked not read 3" in run.stdout


def test_5_another_bad_file_stops_the_run(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    run = go(capsys, tmp_path, _locked_files([F("ETHUSDT", "2024-03-01", b"not a zip", rows=1)]))
    assert run.code == 2
    assert run.stderr.startswith("error:")
    assert run.stdout == ""


def test_5_unreadable_file_is_a_hard_error(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    if os.geteuid() == 0:
        return  # root reads a mode 000 file, so there is nothing to test
    base = tmp_path / "mode"
    base.mkdir()
    day = ms(2024, 3, 1)
    victim = F("ETHUSDT", "2024-03-01", metrics_text([day + STEP_5M]))
    pulls = build_tree(base, {"um-metrics": [victim]})
    path = pulls.joinpath("um-metrics", "zips", *file_key("um-metrics", victim).split("/"))
    path.chmod(0)
    try:
        run = run_cli(capsys, pulls, base / "out", write_classes(base / "c.json"))
    finally:
        path.chmod(0o600)
    assert run.code == 2
    assert run.stderr.startswith("error: PermissionError")


def test_5_permission_error_without_file_modes(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "perm"
    base.mkdir()
    day = ms(2024, 3, 1)
    pulls = build_tree(base, {"um-metrics": [F("ETHUSDT", "2024-03-01", metrics_text([day + STEP_5M]))]})
    classes = write_classes(base / "c.json")

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise PermissionError(13, "Permission denied", str(args[0]))

    monkeypatch.setattr(zipfile, "ZipFile", refuse)
    run = run_cli(capsys, pulls, base / "out", classes)
    assert run.code == 2
    assert run.stderr.startswith("error: PermissionError")
    assert run.stdout == ""


# ---- 6. funding gaps against two spans ----


def _funding_gap_files() -> dict[str, Sequence[F]]:
    settle = [(t, "8") for t in range(ms(2024, 1, 3, 8), ms(2024, 1, 9, 16) + 1, 8 * HOUR) if t != ms(2024, 1, 6)]
    bars_1d = day_range(date(2024, 1, 2), date(2024, 1, 10))
    bars_1h = hours(ms(2024, 1, 3), 7 * 24)
    return {
        "um-funding": [F(sym, "2024-01", funding_text(settle)) for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT")],
        "um-1d": [F("BTCUSDT", "2024-01", kline_text(bars_1d)), F("SOLUSDT", "2024-01", kline_text(bars_1d))],
        "um-1h": [F("BTCUSDT", "2024-01", kline_text(bars_1h)), F("ETHUSDT", "2024-01", kline_text(bars_1h))],
    }


def test_6_funding_gaps_use_each_span_in_its_own_field(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    run = go(capsys, tmp_path, _funding_gap_files())
    assert run.code == 0, run.stderr
    symbols = run.doc()["symbols"]
    btc = symbols["BTCUSDT"]["inputs"]["funding"]
    # perp 1d span: first open Jan 2, last close Jan 11. First settlement Jan 3 08:00 is 32 h late (b), the last one
    # Jan 9 16:00 is 32 h early (c) and Jan 6 00:00 is missing (a).
    assert btc["gaps"] == {"a": 1, "b": 1, "c": 1}
    # perp 1h span: first open Jan 3 00:00 (the first settlement is exactly one interval later, no b),
    # last close Jan 10.
    assert btc["gaps1h"] == {"a": 1, "b": 0, "c": 1}
    assert btc["gapsReason"] is None
    assert btc["gaps1hReason"] is None
    assert btc["intervalHoursSeen"] == {"8": 19}
    assert btc["flags"] == {"noInterval": 0, "tooClose": 0}
    csv_row = next(r for r in run.rows("coverage.csv") if r["symbol"] == "BTCUSDT" and r["input"] == "funding")
    assert [csv_row[c] for c in ("gapA1d", "gapB1d", "gapC1d", "gapA1h", "gapB1h", "gapC1h")] == [
        "1",
        "1",
        "1",
        "1",
        "0",
        "1",
    ]


def test_6_a_missing_reference_span_leaves_its_field_null(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    run = go(capsys, tmp_path, _funding_gap_files())
    symbols = run.doc()["symbols"]
    eth = symbols["ETHUSDT"]["inputs"]["funding"]
    assert eth["gaps"] is None
    assert eth["gapsReason"] == "no perp 1d"
    assert eth["gaps1h"] == {"a": 1, "b": 0, "c": 1}
    sol = symbols["SOLUSDT"]["inputs"]["funding"]
    assert sol["gaps"] == {"a": 1, "b": 1, "c": 1}
    assert sol["gaps1h"] is None
    assert sol["gaps1hReason"] == "no perp 1h"


def test_6_the_last_close_is_capped_at_the_end_of_exploration() -> None:
    frame = pd.DataFrame({"time": [ms(2024, 12, 31, 16)], "intervalHours": [8.0]})
    # A last settlement exactly one interval before the end of exploration leaves no gap c: the instant is excluded.
    assert cov.funding_gap_counts(frame, ms(2024, 12, 31, 16), EXPLORE_END_MS) == {"a": 0, "b": 0, "c": 0}
    early = pd.DataFrame({"time": [ms(2024, 12, 30, 16)], "intervalHours": [8.0]})
    assert cov.funding_gap_counts(early, ms(2024, 12, 30, 16), EXPLORE_END_MS)["c"] == 1


# ---- 7. name mapping and overlap ----


def test_7_name_mapping_function() -> None:
    spot = {"BTCUSDT", "SHIBUSDT", "1MBABYDOGEUSDT", "MOGUSDT"}
    assert map_spot_symbol("BTCUSDT", spot) == ("BTCUSDT", "same", 1)
    assert map_spot_symbol("1000SHIBUSDT", spot) == ("SHIBUSDT", "stripped", 1000)
    assert map_spot_symbol("1MBABYDOGEUSDT", spot) == ("1MBABYDOGEUSDT", "same", 1)
    assert map_spot_symbol("1MBABYDOGEUSDT", {"BABYDOGEUSDT"}) == ("BABYDOGEUSDT", "stripped", 1_000_000)
    assert map_spot_symbol("1000000MOGUSDT", spot) == ("MOGUSDT", "stripped", 1_000_000)
    assert map_spot_symbol("XYZUSDT", spot) == (None, "none", None)
    assert map_spot_symbol("1000", {""}) == (None, "none", None)
    assert map_spot_symbol("1000", {"1000"}) == ("1000", "same", 1)


def test_7_pairs_and_overlap_counts(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    jan1 = ms(2024, 1, 1)
    files = {
        "um-1h": [
            F("BTCUSDT", "2024-01", kline_text(hours(jan1, 72))),
            F("1000SHIBUSDT", "2024-01", kline_text(hours(jan1, 24))),
        ],
        "um-1d": [
            F("BTCUSDT", "2024-01", kline_text(day_range(date(2024, 1, 1), date(2024, 1, 3)))),
            F("NOSPOTUSDT", "2024-01", kline_text(day_range(date(2024, 1, 1), date(2024, 1, 3)))),
        ],
        "spot-1h": [
            F("BTCUSDT", "2024-01", kline_text(hours(jan1 + DAY, 72))),
            F("SHIBUSDT", "2024-01", kline_text(hours(jan1, 48))),
        ],
        "spot-1d": [
            F("BTCUSDT", "2024-01", kline_text(day_range(date(2024, 1, 2), date(2024, 1, 4)))),
            F("SHIBUSDT", "2024-01", kline_text(day_range(date(2024, 1, 1), date(2024, 1, 2)))),
        ],
    }
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    pairs = {r["perp"]: r for r in run.rows("pairs.csv")}
    assert sorted(pairs) == ["1000SHIBUSDT", "BTCUSDT", "NOSPOTUSDT"]
    btc = pairs["BTCUSDT"]
    assert (btc["spotSymbol"], btc["mapKind"], btc["multiplier"]) == ("BTCUSDT", "same", "1")
    assert (btc["spot1hRows"], btc["spot1dRows"]) == ("72", "3")
    assert (btc["overlap1hBars"], btc["overlap1dBars"]) == ("48", "2")
    assert (btc["overlapFirstDate"], btc["overlapLastDate"]) == ("2024-01-02", "2024-01-03")
    shib = pairs["1000SHIBUSDT"]
    assert (shib["spotSymbol"], shib["mapKind"], shib["multiplier"]) == ("SHIBUSDT", "stripped", "1000")
    assert (shib["spot1hRows"], shib["overlap1hBars"], shib["overlap1dBars"]) == ("48", "24", "0")
    none = pairs["NOSPOTUSDT"]
    assert (none["spotSymbol"], none["mapKind"], none["multiplier"], none["spot1hRows"]) == ("", "none", "", "0")
    doc_pairs = run.doc()["symbols"]["BTCUSDT"]["pairs"]
    assert doc_pairs["overlap1h"] == {"bars": 48, "days": 2, "firstDate": "2024-01-02", "lastDate": "2024-01-03"}
    joint = run.doc()["symbols"]["BTCUSDT"]["joint"]
    assert joint["perp1hSpot1h"] == 2
    assert joint["perp1hFunding"] == 0
    assert run.doc()["spotSummary"] == {"byMapKind": {"same": 1}, "byMultiplier": {"1": 1}}


# ---- 8. monthly and start tables ----


def _panel_files() -> dict[str, Sequence[F]]:
    spans = {
        "BTCUSDT": (date(2021, 12, 1), date(2024, 12, 31)),
        "AAAUSDT": (date(2022, 3, 1), date(2023, 6, 30)),
        "BBBUSDT": (date(2022, 7, 1), date(2024, 12, 31)),
    }
    files: dict[str, list[F]] = {"um-1d": [], "um-funding": [], "um-metrics": []}
    for symbol, (first, last) in spans.items():
        times = day_range(first, last)
        files["um-1d"] += monthly_files(symbol, times, kline_text)
        files["um-funding"] += monthly_files(symbol, times, lambda chunk: funding_text([(t, "24") for t in chunk]))
    metrics_day = ms(2022, 5, 1)
    files["um-metrics"].append(
        F("BTCUSDT", "2022-05-01", metrics_text([metrics_day + i * STEP_5M for i in range(288)], None))
    )
    return files


def test_8_monthly_and_start_tables_and_classes_filter(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    both = go(capsys, tmp_path, _panel_files(), extra_kept=("AAAUSDT", "BBBUSDT"), name="both")
    fewer = go(capsys, tmp_path, _panel_files(), extra_kept=("AAAUSDT",), excluded=("BBBUSDT",), name="fewer")
    assert both.code == 0, both.stderr
    assert fewer.code == 0, fewer.stderr
    months = {r["month"]: r for r in both.rows("monthly.csv")}
    assert len(months) == 60
    # 2021-12 is before the table. 2022-02: BTC only. 2022-03: BTC and AAA. 2022-07: all three. 2023-07: BTC and BBB.
    assert {m: int(months[m]["perp1d"]) for m in ("2022-02", "2022-03", "2022-07", "2023-06", "2023-07")} == {
        "2022-02": 1,
        "2022-03": 2,
        "2022-07": 3,
        "2023-06": 3,
        "2023-07": 2,
    }
    assert months["2022-05"]["metrics"] == "0"  # one day of metrics is below the threshold of 20 days
    assert months["2022-03"]["rule_funding"] == "2"
    assert months["2022-03"]["all6"] == "0"
    other = {r["month"]: r for r in fewer.rows("monthly.csv")}
    assert (other["2022-07"]["perp1d"], other["2023-07"]["perp1d"]) == ("2", "1")
    start = both.doc()["startTable"]
    assert start["firstYear"]["perp1d"]["2021"] == 1
    assert start["firstYear"]["perp1d"]["2022"] == 2
    assert start["endsBefore"]["perp1d"] == 1
    assert start["firstYear"]["metrics"]["2022"] == 1
    assert start["core3"]["latestFirstYear"]["2022"] == 1
    assert start["core3"]["missing"] == 2  # AAA and BBB. The required coins without a file are not listed.
    fewer_start = fewer.doc()["startTable"]
    assert fewer_start["firstYear"]["perp1d"]["2022"] == 1
    assert fewer_start["core3"]["missing"] == 1
    # The per-symbol files do not depend on the classes file. The per-symbol JSON differs only in `included`.
    for name in ("coverage.csv", "monthly_by_symbol.csv", "pairs.csv"):
        assert both.outputs()[name] == fewer.outputs()[name]
    a, b = both.doc()["symbols"], fewer.doc()["symbols"]
    assert a["BBBUSDT"]["included"] is True and b["BBBUSDT"]["included"] is False
    for symbol in a:
        assert {k: v for k, v in a[symbol].items() if k != "included"} == {
            k: v for k, v in b[symbol].items() if k != "included"
        }


def test_8_without_classes_is_a_usage_error(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as info:
        cov.main(["--pulls", str(tmp_path), "--out", str(tmp_path / "o")])
    assert info.value.code == 2


def test_8_month_counts_functions() -> None:
    times = day_range(date(2022, 2, 1), date(2022, 3, 20)) + [ms(2019, 12, 31), ms(2025, 1, 1)]
    counts = month_day_counts(times)
    assert counts == {"2022-02": 28, "2022-03": 20}
    assert months_present(counts) == frozenset({"2022-02", "2022-03"})
    assert months_present({"2022-02": 19, "2022-03": 20}) == frozenset({"2022-03"})
    assert month_day_counts([]) == {}
    assert month_day_counts([ms(2022, 3, 1), ms(2022, 3, 1, 5)]) == {"2022-03": 1}


# ---- 9. manifest rows ----


def test_9_manifest_rows_differ(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    times = day_range(date(2024, 1, 1), date(2024, 1, 9))
    files = {
        "um-1d": [F("BTCUSDT", "2024-01", kline_text(times), rows=10), F("ETHUSDT", "2024-01", kline_text(times))],
    }
    run = go(capsys, tmp_path, files)
    pull = run.doc()["pulls"]["um-1d"]
    assert pull["manifestRowsDiffer"] == 1
    assert pull["manifestRowsDifferFirst10"] == [file_key("um-1d", files["um-1d"][0])]
    assert "manifest rows differ 1" in run.stdout


# ---- 10. determinism ----


def test_10_workers_and_second_run_give_equal_files(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    one = go(capsys, tmp_path, _panel_files(), extra_kept=("AAAUSDT", "BBBUSDT"), workers=1, name="one")
    two = go(capsys, tmp_path, _panel_files(), extra_kept=("AAAUSDT", "BBBUSDT"), workers=2, name="two")
    again = go(capsys, tmp_path, _panel_files(), extra_kept=("AAAUSDT", "BBBUSDT"), workers=1, name="again")
    assert one.code == two.code == again.code == 0
    assert set(one.outputs()) == {"coverage.json", "coverage.csv", "monthly.csv", "monthly_by_symbol.csv", "pairs.csv"}
    assert one.outputs() == two.outputs() == again.outputs()


def test_10_out_that_holds_a_file_is_refused(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    run = go(capsys, tmp_path, _panel_files(), name="first")
    assert run.code == 0
    base = tmp_path / "first"
    second = run_cli(capsys, base / "pulls", base / "out", base / "classes.json")
    assert second.code == 2
    assert second.stderr.startswith("bad input:")
    assert second.stdout == ""
    assert (base / "out").stat().st_mode & 0o777 == 0o700


# ---- 11. stdout ----


_NAME = r"[A-Za-z_][A-Za-z0-9_ ]*"
_PULL = r"(um-funding|um-1h|um-1d|spot-1h|spot-1d|um-metrics)"
_INTERVAL_SET = r"\{(\d{1,2}|other|null)(, (\d{1,2}|other|null))*\}=\d+"
_KIND_COUNT = r"(same|stripped|none)=\d+"
_MULT_COUNT = r"(\d+|none)=\d+"
_ALLOWED_LINES = [
    r"metrics header check: (match|MISMATCH|NO HEADER), files with another header \d+",
    rf"{_PULL}: files \d+, opened \d+, not opened \(named 2025-01 or later\) "
    r"\d+, locked not read \d+, rows cut at the seal \d+, manifest rows differ \d+",
    rf"header {_PULL}: (none|not printed|{_NAME}(,{_NAME})*), opened files with a header \d+, without \d+",
    r"locked names: AERGOUSDT-metrics-2024-12-31\.zip, LITUSDT-metrics-2024-12-31\.zip, "
    r"SXPUSDT-metrics-2024-12-31\.zip",
    r"",
    r"inputs, counted over the included symbols \(a spot input is that of the name-rule spot symbol\)",
    rf"funding interval sets: ({_INTERVAL_SET}(, {_INTERVAL_SET})*)?",
    r"funding gaps \(perp 1[dh] span\): a \d+, b \d+, c \d+",
    r"funding no interval \d+, too close \d+",
    rf"spot mapping by kind: ({_KIND_COUNT}(, {_KIND_COUNT})*)?",
    rf"spot mapping by multiplier: ({_MULT_COUNT}(, {_MULT_COUNT})*)?",
    r"monthly table, included symbols with at least 20 days in the month",
    r"start table, first year of each input and the latest first year of perp1d, funding and metrics",
    r"core3 missing one of the three inputs: \d+",
    r"classes: \S+",
    r"symbols counted \d+",
    r"\S+/(coverage\.json|coverage\.csv|monthly\.csv|monthly_by_symbol\.csv|pairs\.csv) sha256 [0-9a-f]{64}",
    r"elapsed \d+\.\d",
    r"(\| ([A-Za-z0-9_ -]+|n/a) )+\|",
]


def test_11_stdout_holds_only_the_listed_lines(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    start = ms(2024, 1, 1)
    files = _discipline_files(PRICE_TEXT)
    files["um-1h"] = [*files["um-1h"], F("1000SHIBUSDT", "2024-01", kline_text(hours(start, 24), PRICE_TEXT))]
    odd = [(start, "0.00012345"), (start + 8 * HOUR, "7.5"), (start + 16 * HOUR, "8")]
    files["um-funding"] = [*files["um-funding"], F("ETHUSDT", "2024-01", funding_text(odd, rate=PRICE_TEXT))]
    run = go(capsys, tmp_path, files, extra_kept=("1000SHIBUSDT",))
    assert run.code == 0, run.stderr
    for line in run.stdout.splitlines():
        assert any(re.fullmatch(pattern, line) for pattern in _ALLOWED_LINES), line
    names = ("BTCUSDT", "SHIBUSDT", *REQUIRED_COINS)
    for line in run.stdout.splitlines():
        if not line.startswith("locked names:"):
            assert not any(name in line for name in names), line
    assert run.stdout.splitlines()[0] == "metrics header check: NO HEADER, files with another header 0"
    everything = run.stdout + "".join(run.outputs().values())
    assert PRICE_TEXT not in everything
    assert NUMBER_TEXT not in everything
    assert "0.00012345" not in everything
    assert "7.5" not in everything
    assert "funding interval sets: {8, other}=1, {8}=1" in run.stdout
    assert len([ln for ln in run.stdout.splitlines() if ln.startswith("| 20")]) == 60


# ---- 12. exit codes ----


def test_12_missing_folder_and_wrong_dataset(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    base = tmp_path / "missing"
    base.mkdir()
    pulls = build_tree(base, {})
    classes = write_classes(base / "c.json")
    (pulls / "um-1d" / "plan.json").rename(pulls / "um-1d" / "plan.json.moved")
    run = run_cli(capsys, pulls, base / "out", classes)
    assert run.code == 2
    assert run.stderr.startswith("bad input:")
    base2 = tmp_path / "wrong"
    base2.mkdir()
    pulls2 = build_tree(base2, {}, datasets={"um-1d": "um-1h"})
    run2 = run_cli(capsys, pulls2, base2 / "out", write_classes(base2 / "c.json"))
    assert run2.code == 2
    assert run2.stderr.startswith("bad input: um-1d")
    base3 = tmp_path / "nofolder"
    base3.mkdir()
    pulls3 = build_tree(base3, {})
    shutil.rmtree(pulls3 / "spot-1h")
    run3 = run_cli(capsys, pulls3, base3 / "out", write_classes(base3 / "c.json"))
    assert run3.code == 2
    assert run3.stderr.startswith("bad input:")


# ---- 13. the metrics file named 2024-12-31 ----


def test_13_metrics_file_of_the_last_day_keeps_287_rows(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    last = ms(2024, 12, 31)
    times = [last + i * STEP_5M for i in range(1, 289)]
    assert dt_text(times[-1]) == "2025-01-01 00:00:00"
    files = {"um-metrics": [F("BTCUSDT", "2024-12-31", metrics_text(times))]}
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    fig = run.doc()["symbols"]["BTCUSDT"]["inputs"]["metrics"]
    assert fig["rows"] == 287
    assert fig["lastUtc"] == "2024-12-31T23:55:00Z"
    assert fig["fullDays"] == 0
    pull = run.doc()["pulls"]["um-metrics"]
    assert pull["cutRows"] == 1
    assert pull["manifestRowsDiffer"] == 0
    assert "2025" not in "".join(run.outputs().values())


# ---- 14. a spot symbol that only the sealed span lists ----


def test_14_a_spot_symbol_with_only_a_2025_file_is_not_a_pair(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    jan1 = ms(2024, 1, 1)
    files = {
        "um-1d": [
            F("NEWUSDT", "2024-01", kline_text([jan1])),
            F("1000PEPEUSDT", "2024-01", kline_text([jan1])),
        ],
        "spot-1d": [
            F("NEWUSDT", "2025-01", b"not a zip"),
            F("PEPEUSDT", "2025-01-01", b"not a zip"),
            F("SEALSPOTUSDT", "2025-03", b"not a zip"),
        ],
        "spot-1h": [F("NEWUSDT", "2025-02", b"not a zip")],
        "um-1h": [F("SEALPERPUSDT", "2025-06", b"not a zip")],
        "um-funding": [F("SEALFUNDUSDT", "2025-03", b"not a zip")],
        "um-metrics": [F("SEALMETUSDT", "2025-01-01", b"not a zip")],
    }
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    pairs = {r["perp"]: r for r in run.rows("pairs.csv")}
    assert (pairs["NEWUSDT"]["mapKind"], pairs["NEWUSDT"]["spotSymbol"]) == ("none", "")
    assert (pairs["1000PEPEUSDT"]["mapKind"], pairs["1000PEPEUSDT"]["spotSymbol"]) == ("none", "")
    assert run.doc()["pulls"]["spot-1d"]["filesNotOpened"] == 3
    # A name that only the sealed span lists is counted per pull and written nowhere: not a record, not a row.
    everything = run.stdout + run.stderr + "".join(run.outputs().values())
    assert "SEAL" not in everything
    assert re.search(r"(?<![0-9A-Z])PEPEUSDT", everything) is None
    assert set(run.doc()["symbols"]) == {"NEWUSDT", "1000PEPEUSDT"}
    assert run.doc()["includedSealedOnly"] == len(REQUIRED_COINS)
    counts = {pull: run.doc()["pulls"][pull]["symbolsSealedOnly"] for pull in PULL_IDS}
    assert counts == {
        "um-funding": 1,
        "um-1h": 1,
        "um-1d": 0,
        "spot-1h": 1,
        "spot-1d": 3,
        "um-metrics": 1,
    }


def test_14_an_included_symbol_with_only_sealed_files_is_counted_and_never_named(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    jan1 = ms(2024, 1, 1)
    files = {
        "um-1d": [
            *(F(symbol, "2024-01", kline_text([jan1])) for symbol in REQUIRED_COINS),
            F("NEWLISTUSDT", "2025-03", b"not a zip"),
        ],
        "um-1h": [F("NEWLISTUSDT", "2025-03", b"not a zip")],
        "um-funding": [F("NEWLISTUSDT", "2025-03", b"not a zip")],
    }
    run = go(capsys, tmp_path, files, extra_kept=("NEWLISTUSDT",))
    assert run.code == 0, run.stderr
    everything = run.stdout + run.stderr + "".join(run.outputs().values())
    assert "NEWLIST" not in everything
    assert set(run.doc()["symbols"]) == set(REQUIRED_COINS)
    assert all(run.doc()["symbols"][s]["inputs"]["perp1d"]["rows"] == 1 for s in REQUIRED_COINS)
    assert run.doc()["includedSealedOnly"] == 1
    assert run.doc()["pulls"]["um-1d"]["symbolsSealedOnly"] == 1
    assert run.doc()["startTable"]["core3"]["missing"] == len(REQUIRED_COINS)


# ---- 15. the threshold of 20 days ----


def _threshold_files() -> dict[str, Sequence[F]]:
    mar1 = date(2022, 3, 1)

    def days(symbol: str, n: int, make: Any) -> F:
        return F(symbol, "2022-03", make(day_range(mar1, mar1 + timedelta(days=n - 1))))

    def funding(times: Sequence[int]) -> str:
        return funding_text([(t, "24") for t in times])

    def metrics(times: Sequence[int]) -> str:
        return metrics_text([t + STEP_5M for t in times])

    perp: list[F] = []
    fund: list[F] = []
    spot: list[F] = []
    met: list[F] = []
    # (perp1d days, funding days, spot1d days, metrics days) of each coin
    plan = {
        "ETHUSDT": (20, 20, 20, 20),
        "BNBUSDT": (31, 31, 0, 19),
        "XRPUSDT": (31, 19, 0, 0),
        "SOLUSDT": (19, 31, 0, 31),
        "ADAUSDT": (31, 31, 19, 0),
        "DOGEUSDT": (31, 31, 20, 0),
        "AVAXUSDT": (31, 31, 0, 0),
    }
    for symbol, (p, f, s, m) in plan.items():
        perp.append(days(symbol, p, kline_text))
        fund.append(days(symbol, f, funding))
        if s:
            spot.append(days(symbol, s, kline_text))
        if m:
            met.append(days(symbol, m, metrics))
    return {"um-1d": perp, "um-funding": fund, "spot-1d": spot, "um-metrics": met}


def test_15_threshold_of_20_days(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    run = go(capsys, tmp_path, _threshold_files())
    assert run.code == 0, run.stderr
    row = {r["month"]: r for r in run.rows("monthly.csv")}["2022-03"]
    # Counted for rule_funding: ETH (20/20), BNB, ADA, DOGE and AVAX.
    # XRP has 19 days of funding, SOL 19 days of perp 1d.
    assert row["rule_funding"] == "5"
    assert row["rule_spot1d"] == "2"  # ETH (20) and DOGE (20). ADA has 19, AVAX has no spot, BNB has none.
    assert row["rule_openInterest"] == "1"  # ETH has 20 days, BNB 19
    for name in METRIC_COLUMNS:
        assert row["rule_" + name] == "1"
    assert (row["perp1d"], row["funding"], row["spot1d"], row["metrics"]) == ("6", "6", "2", "2")
    by_symbol = {(r["symbol"], r["month"]): r for r in run.rows("monthly_by_symbol.csv")}
    eth = by_symbol[("ETHUSDT", "2022-03")]
    assert (eth["perp1d"], eth["funding"], eth["spot1d"], eth["openInterest"]) == ("20", "20", "20", "20")
    assert by_symbol[("BNBUSDT", "2022-03")]["takerLongShortRatio"] == "19"
    assert by_symbol[("SOLUSDT", "2022-03")]["perp1d"] == "19"
    assert by_symbol[("AVAXUSDT", "2022-03")]["spot1d"] == ""
    assert by_symbol[("ADAUSDT", "2022-03")]["spot1d"] == "19"
    assert by_symbol[("ETHUSDT", "2022-04")]["perp1d"] == "0"
    assert len([k for k in by_symbol if k[0] == "ETHUSDT"]) == 60


# ---- 16. the stored header ----


def test_16_stored_header_is_the_first_one_in_sorted_order(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    day = ms(2024, 2, 1)
    times = [day + i * STEP_5M for i in range(1, 4)]
    other = METRICS_HEADER.replace("sum_open_interest,", "oi,", 1)
    files = {
        "um-metrics": [
            F("AAAUSDT", "2024-01-01", metrics_text(times, None)),
            F("AAAUSDT", "2024-02-01", metrics_text(times, METRICS_HEADER)),
            F("BTCUSDT", "2024-02-01", metrics_text(times, other)),
        ],
        "um-1d": [
            F("BTCUSDT", "2024-01", kline_text([ms(2024, 1, 1)], header=True)),
            F("BTCUSDT", "2024-02", kline_text([ms(2024, 2, 1)])),
        ],
    }
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    pull = run.doc()["pulls"]["um-metrics"]
    assert pull["header"] == METRICS_HEADER
    assert (pull["filesWithHeader"], pull["filesWithoutHeader"]) == (2, 1)
    assert pull["filesHeaderDiffers"] == 1
    assert pull["filesHeaderDiffersFirst10"] == ["data/um-metrics/BTCUSDT/BTCUSDT-2024-02-01.zip"]
    assert f"header um-metrics: {METRICS_HEADER}, opened files with a header 2, without 1" in run.stdout
    klines = run.doc()["pulls"]["um-1d"]
    assert klines["header"] == KLINE_HEADER
    assert (klines["filesWithHeader"], klines["filesWithoutHeader"]) == (1, 1)
    assert f"header um-1d: {KLINE_HEADER}, opened files with a header 1, without 1" in run.stdout
    assert run.doc()["pulls"]["spot-1d"]["header"] is None
    assert "header spot-1d: none, opened files with a header 0, without 0" in run.stdout


# ---- 17. the metrics header check ----


def _header_run(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    name: str,
    headers: Sequence[str | None],
    data_row: str | None = None,
) -> Run:
    day = ms(2024, 2, 1)
    times = [day + i * STEP_5M for i in range(1, 4)]
    files = [F("BTCUSDT", f"2024-02-{i + 1:02d}", metrics_text(times, header)) for i, header in enumerate(headers)]
    if data_row is not None:
        files = [F("BTCUSDT", "2024-02-01", f"{data_row}\n" + metrics_text(times, None))]
    return go(capsys, tmp_path, {"um-metrics": files}, name=name)


def test_17_header_check_match_mismatch_and_differs(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    match = _header_run(capsys, tmp_path, "match", [METRICS_HEADER])
    assert match.code == 0, match.stderr
    assert match.doc()["pulls"]["um-metrics"]["headerCheck"] == "match"
    assert match.doc()["pulls"]["um-metrics"]["filesHeaderDiffers"] == 0
    assert match.stdout.splitlines()[0] == "metrics header check: match, files with another header 0"

    names = list(EXPECTED_METRICS_HEADER)
    names[4], names[5] = names[5], names[4]
    swapped = _header_run(capsys, tmp_path, "swapped", [",".join(names)])
    assert swapped.code == 0
    assert swapped.doc()["pulls"]["um-metrics"]["headerCheck"] == "mismatch"
    assert swapped.stdout.splitlines()[0] == "metrics header check: MISMATCH, files with another header 0"

    second = _header_run(capsys, tmp_path, "second", [METRICS_HEADER, ",".join(names)])
    assert second.code == 0
    pull = second.doc()["pulls"]["um-metrics"]
    assert pull["headerCheck"] == "match"
    assert pull["filesHeaderDiffers"] == 1
    assert second.stdout.splitlines()[0] == "metrics header check: match, files with another header 1"

    none = _header_run(capsys, tmp_path, "none", [None])
    assert none.code == 0
    assert none.doc()["pulls"]["um-metrics"]["headerCheck"] == "no header"
    assert none.stdout.splitlines()[0] == "metrics header check: NO HEADER, files with another header 0"


def test_17_a_first_line_that_is_not_a_name_line_is_not_printed(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    run = _header_run(capsys, tmp_path, "damaged", [], data_row="abc,417.31,519.62")
    assert run.code == 0, run.stderr
    pull = run.doc()["pulls"]["um-metrics"]
    assert pull["headerNotNameLine"] == 1
    assert pull["header"] == "not printed"
    assert pull["headerCheck"] == "mismatch"
    assert "header um-metrics: not printed, opened files with a header 1, without 0" in run.stdout
    everything = run.stdout + "".join(run.outputs().values())
    assert "417.31" not in everything
    assert "519.62" not in everything
    assert run.doc()["symbols"]["BTCUSDT"]["inputs"]["metrics"]["rows"] == 3


def test_17_a_later_line_that_is_not_a_time_is_a_hard_error(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    day = ms(2024, 2, 1)
    text = metrics_text([day + STEP_5M], METRICS_HEADER) + "oops,417.31,519.62\n"
    run = go(capsys, tmp_path, {"um-metrics": [F("BTCUSDT", "2024-02-01", text)]})
    assert run.code == 2
    assert run.stderr.startswith("error: ValueError")
    assert "line 3" in run.stderr
    assert "417.31" not in run.stderr


# ---- 18. review fixes: the interval field, the cut before the shape, read failures ----


def test_18_the_interval_field_is_never_echoed(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    start = ms(2024, 1, 1)
    fields = {
        "BTCUSDT": "0.00012345",
        "ETHUSDT": "7.5",
        "BNBUSDT": "0",
        "SOLUSDT": "-3",
        "XRPUSDT": "25",
        "ADAUSDT": "123456789012",
        "DOGEUSDT": "24",
        "AVAXUSDT": "1",
        "LINKUSDT": "",
    }
    files = {
        "um-funding": [
            F(symbol, "2024-01", funding_text([(start + i * 8 * HOUR, field) for i in range(3)]))
            for symbol, field in fields.items()
        ]
    }
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    everything = run.stdout + run.stderr + "".join(run.outputs().values())
    for text in ("0.00012345", "7.5", "123456789012"):
        assert text not in everything
    seen = {s: run.doc()["symbols"][s]["inputs"]["funding"]["intervalHoursSeen"] for s in fields}
    assert seen["BTCUSDT"] == seen["ETHUSDT"] == seen["BNBUSDT"] == seen["SOLUSDT"] == {"other": 3}
    assert seen["XRPUSDT"] == seen["ADAUSDT"] == {"other": 3}
    assert seen["DOGEUSDT"] == {"24": 3}
    assert seen["AVAXUSDT"] == {"1": 3}
    assert seen["LINKUSDT"] == {"null": 3}
    assert "funding interval sets: {1}=1, {24}=1, {null}=1, {other}=6" in run.stdout


def test_18_a_sealed_row_with_too_few_fields_cannot_stop_the_run(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    last = ms(2024, 12, 31)
    times = [last + i * STEP_5M for i in range(1, 288)]
    metrics = metrics_text(times) + "2025-01-01 00:00:00,SYM,1\n"
    funding = funding_text([(ms(2024, 12, 31, 16), "8")]) + f"{ms(2024, 12, 31, 23, 59, 59) + 999}\n"
    files = {
        "um-metrics": [F("BTCUSDT", "2024-12-31", metrics)],
        "um-funding": [F("BTCUSDT", "2024-12", funding)],
    }
    run = go(capsys, tmp_path, files)
    assert run.code == 0, run.stderr
    assert run.doc()["pulls"]["um-metrics"]["cutRows"] == 1
    assert run.doc()["pulls"]["um-funding"]["cutRows"] == 1
    assert run.doc()["pulls"]["um-metrics"]["manifestRowsDiffer"] == 0
    assert run.doc()["pulls"]["um-funding"]["manifestRowsDiffer"] == 0
    assert run.doc()["symbols"]["BTCUSDT"]["inputs"]["metrics"]["rows"] == 287
    assert run.doc()["symbols"]["BTCUSDT"]["inputs"]["funding"]["rows"] == 1


def test_18_a_short_row_before_the_seal_is_still_a_hard_error(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    text = metrics_text([ms(2024, 2, 1) + STEP_5M]) + "2024-02-01 00:10:00,SYM,1\n"
    run = go(capsys, tmp_path, {"um-metrics": [F("BTCUSDT", "2024-02-01", text)]})
    assert run.code == 2
    assert run.stderr.startswith("error: ValueError")
    assert "line 3" in run.stderr


def _corrupt_deflate_zip() -> bytes:
    text = "\n".join(f"{ms(2024, 1, 1) + i * HOUR},{i * 7919 % 1000},{i * 104729 % 997}" for i in range(2000))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("a.csv", text)
    data = bytearray(buffer.getvalue())
    for i in range(45, 53):
        data[i] ^= 0xFF
    return bytes(data)


def test_18_a_corrupt_stream_exits_2_with_the_class_only(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    blob = _corrupt_deflate_zip()
    with pytest.raises(zlib.error), zipfile.ZipFile(io.BytesIO(blob)) as zf:
        zf.read("a.csv")
    run = go(capsys, tmp_path, {"um-1d": [F("BTCUSDT", "2024-01", blob)]})
    assert run.code == 2
    assert run.stderr == "error: zlib.error\n"
    assert run.stdout == ""


def test_18_an_interval_field_that_overflows_exits_2(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    start = ms(2024, 1, 1)
    files = {"um-funding": [F("BTCUSDT", "2024-01", funding_text([(start, "1e308"), (start + 8 * HOUR, "8")]))]}
    run = go(capsys, tmp_path, files)
    assert run.code == 2
    assert run.stderr == "error: OverflowError\n"
    assert "1e308" not in run.stderr


@pytest.mark.parametrize(
    ("make", "name"),
    [
        (lambda: EOFError("secret417.31"), "EOFError"),
        (lambda: NotImplementedError("secret417.31"), "NotImplementedError"),
        (lambda: RuntimeError("secret417.31"), "RuntimeError"),
        (lambda: zlib.error("secret417.31"), "zlib.error"),
        (lambda: ZeroDivisionError("secret417.31"), "ZeroDivisionError"),
        (lambda: BrokenProcessPool("secret417.31"), "BrokenProcessPool"),
    ],
)
def test_18_other_read_failures_print_only_their_class(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    make: Any,
    name: str,
) -> None:
    base = tmp_path / "fail"
    base.mkdir()
    pulls = build_tree(base, {"um-1d": [F("BTCUSDT", "2024-01", kline_text([ms(2024, 1, 1)]))]})
    classes = write_classes(base / "c.json")

    def fail(*args: Any, **kwargs: Any) -> None:
        raise make()

    monkeypatch.setattr(cov, "read_archive_file", fail)
    run = run_cli(capsys, pulls, base / "out", classes)
    assert run.code == 2
    assert run.stderr == f"error: {name}\n"
