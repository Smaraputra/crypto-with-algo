"""Tests for sandbox.checks.pm1_gaps: the PM1 gap-cause check (build brief 60a).

SANDBOX, exploration, no claim. Every tree here is synthetic and lives under `tmp_path`. No real pull is read. No test
draws a random number, so no seed is used in this file.

The synthetic world. Two coins, `pz1_readings.COINS` patched to them and `pz1_reading.FIRST_OPEN_MS` used as it is
(2021-12-01 00:00 UTC). A day file holds 288 rows, one every 5 minutes from 00:00 to 23:55. The standard header names
the eight columns in the archive's order, so the seventh field (index 5) is the top-trader position ratio and the
eighth (index 6) is the all-accounts ratio. Every value is one of six distinct strings per coin unless said.

BTCUSDT (the first coin):
    2021-11-30  two rows (23:50 and 23:55) with field 5 written as two double quotes, before the span.
    2021-12-01  all valid.
    2021-12-02  field 5 written as `""` in every row.
    2021-12-03  field 5 `""` and field 6 empty in every row (with the day before, a block of two days, 576 rows).
    2021-12-04  field 6 empty in every row, field 5 valid.
    2021-12-05  field 5 empty in every row (two commas in a row), exactly 288 rows.
    2021-12-06  no header line, valid, the first 10 rows hold 0 in field 2.
    2021-12-07  field 5 empty in the row 100 only (a short stretch of 1).
    2021-12-08  field 5 empty in the first 287 rows, the last row valid (a short stretch of 287).
    2022-01-15  all valid.
    2025-01-01  bytes that are not a zip file (a sealed period).
ETHUSDT (the second coin):
    2021-12-01 and 2021-12-02  a header that names the two ratio columns in the other order, all rows valid.
    2021-12-03  the standard header, all valid.
    2024-12-31  the standard header and three rows, 23:50 and 23:55, and one timed 2025-01-01 00:00 (cut).
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import io
import json
import re
import stat
import zipfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import sandbox
from sandbox import pz1_reading
from sandbox.checks import pm1_gaps as check
from sandbox.checks import pz1_readings
from sandbox.studies import c1m_carry_positioning

MARKING = "SANDBOX, exploration, no claim"
BTC = "BTCUSDT"
ETH = "ETHUSDT"
AERGO = "AERGOUSDT"
GARBAGE = b"this is not a zip file"
M5 = 300_000
DAY = 86_400_000
OUTPUT_NAMES = ("pm1-gaps.json", "pm1-gaps.md", "pm1-gaps.log")
LOG_LINE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z seconds \d+ peak \d+ MB step [\w-]+( coin [A-Z]+)?$")
FAILED_LINE = re.compile(r"^failed: step (\S+) coin (\S+) \((\w+) at (.+)\)$")
WHERE_PATTERN = re.compile(r"^[A-Za-z0-9_]+\.py:[0-9]+( < [A-Za-z0-9_]+\.py:[0-9]+){0,3}$")
HEADER = (
    "create_time,symbol,sum_open_interest,sum_open_interest_value,count_toptrader_long_short_ratio,"
    "sum_toptrader_long_short_ratio,count_long_short_ratio,sum_taker_long_short_vol_ratio"
)
HEADER_OTHER = (
    "create_time,symbol,sum_open_interest,sum_open_interest_value,sum_toptrader_long_short_ratio,"
    "count_toptrader_long_short_ratio,count_long_short_ratio,sum_taker_long_short_vol_ratio"
)
VALUES_1 = ("7001.25", "7002.25", "7003.25", "7004.25", "7005.25", "7006.25")
VALUES_2 = ("8001.25", "8002.25", "8003.25", "8004.25", "8005.25", "8006.25")
VALUE_STRINGS = (*VALUES_1, *VALUES_2)
ALL_MONTHS = [
    f"{y}-{m:02d}" for y in range(2021, 2025) for m in range(1, 13) if "2021-12" <= f"{y}-{m:02d}" <= "2024-12"
]
COLUMNS = (
    "openInterest",
    "openInterestValue",
    "topTraderAccountRatio",
    "topTraderPositionRatio",
    "globalAccountRatio",
    "takerLongShortRatio",
)
KIND_NAMES = ("empty", "quotedEmpty", "number", "other")

Override = Callable[[int], Mapping[int, str]]


# ---- builders of the synthetic world ----


def day_ms(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=UTC).timestamp()) * 1000


def stamp(t_ms: int) -> str:
    return datetime.fromtimestamp(t_ms // 1000, UTC).strftime("%Y-%m-%d %H:%M:%S")


def row_line(t_ms: int, values: Sequence[str], override: Mapping[int, str] | None = None) -> str:
    """A metrics row of eight fields. `values` holds the six data fields (indices 2 to 7), `override` replaces some."""
    fields = list(values)
    for index, text in (override or {}).items():
        fields[index - 2] = text
    return ",".join([stamp(t_ms), "SYM", *fields])


def file_text(lines: Sequence[str], header: str | None) -> str:
    return "\n".join([*([header] if header else []), *lines]) + "\n"


def day_entry(
    symbol: str, day: str, values: Sequence[str], *, header: str | None = HEADER, override: Override | None = None
) -> tuple[str, str, str | bytes]:
    t0 = day_ms(day)
    lines = [row_line(t0 + k * M5, values, override(k) if override else None) for k in range(288)]
    return symbol, day, file_text(lines, header)


def btc_entries() -> list[tuple[str, str, str | bytes]]:
    pre_span = [row_line(day_ms("2021-11-30") + k * M5, VALUES_1, {5: '""'}) for k in (286, 287)]
    return [
        (BTC, "2021-11-30", file_text(pre_span, HEADER)),
        day_entry(BTC, "2021-12-01", VALUES_1),
        day_entry(BTC, "2021-12-02", VALUES_1, override=lambda k: {5: '""'}),
        day_entry(BTC, "2021-12-03", VALUES_1, override=lambda k: {5: '""', 6: ""}),
        day_entry(BTC, "2021-12-04", VALUES_1, override=lambda k: {6: ""}),
        day_entry(BTC, "2021-12-05", VALUES_1, override=lambda k: {5: ""}),
        day_entry(BTC, "2021-12-06", VALUES_1, header=None, override=lambda k: {2: "0"} if k < 10 else {}),
        day_entry(BTC, "2021-12-07", VALUES_1, override=lambda k: {5: ""} if k == 100 else {}),
        day_entry(BTC, "2021-12-08", VALUES_1, override=lambda k: {5: ""} if k < 287 else {}),
        day_entry(BTC, "2022-01-15", VALUES_1),
        (BTC, "2025-01-01", GARBAGE),
    ]


def eth_entries() -> list[tuple[str, str, str | bytes]]:
    last_day = day_ms("2024-12-31")
    last = [row_line(last_day + k * M5, VALUES_2) for k in (286, 287)] + [row_line(last_day + DAY, VALUES_2)]
    return [
        day_entry(ETH, "2021-12-01", VALUES_2, header=HEADER_OTHER),
        day_entry(ETH, "2021-12-02", VALUES_2, header=HEADER_OTHER),
        day_entry(ETH, "2021-12-03", VALUES_2),
        (ETH, "2024-12-31", file_text(last, HEADER)),
    ]


def write_pull(root: Path, dataset: str, entries: Sequence[tuple[str, str, str | bytes]]) -> Path:
    """A pull folder: plan, manifest, sums and zips. Bytes are written as they are (a file that is not a zip file).
    Every manifest entry has a file on disk, because `open_pull` refuses a listed zip that is missing."""
    root.mkdir(parents=True, exist_ok=True)
    symbols = sorted({symbol for symbol, _period, _content in entries})
    plan = {
        "dataset": dataset,
        "historyEnd": sandbox.HISTORY_END,
        "symbols": [{"symbol": s, "flags": []} for s in symbols],
    }
    manifest: list[dict[str, str]] = []
    sums: list[str] = []
    for symbol, period, content in entries:
        key = f"data/{dataset}/{symbol}/{symbol}-{period}.zip"
        path = root.joinpath("zips", *key.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(f"{symbol}-{period}.csv", content)
        manifest.append({"key": key, "symbol": symbol, "period": period})
        sums.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  zips/{key}\n")
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (root / "manifest.jsonl").write_text("".join(json.dumps(m) + "\n" for m in manifest), encoding="utf-8")
    (root / "SHA256SUMS").write_text("".join(sums), encoding="utf-8")
    return root


def build_world(root: Path, extra: Sequence[tuple[str, str, str | bytes]] = ()) -> Path:
    """The main pull. The folder name differs from the dataset."""
    return write_pull(root / "metrics-pull", "um-metrics", [*btc_entries(), *eth_entries(), *extra])


# ---- running the command ----


@dataclass
class Run:
    code: int
    stdout: str
    stderr: str


def run_main(argv: Sequence[str]) -> Run:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = check.main(list(argv))
    return Run(code, out.getvalue(), err.getvalue())


def argv_of(pull: Path, out: Path) -> list[str]:
    return ["--um-metrics", str(pull), "--out", str(out)]


def apply_patches(mp: pytest.MonkeyPatch, coins: tuple[str, ...] = (BTC, ETH)) -> None:
    """The two coins, read by the command at call time from the one name of `pz1_readings`."""
    mp.setattr(pz1_readings, "COINS", coins)


class SpyZip(zipfile.ZipFile):
    recorded: list[str] = []

    def __init__(self, file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> None:
        if mode == "r" and isinstance(file, str | Path):
            SpyZip.recorded.append(str(file))
        super().__init__(file, mode, *args, **kwargs)


def run_spied(argv: Sequence[str], monkeypatch: pytest.MonkeyPatch) -> tuple[Run, list[str]]:
    """A run with every path given to `zipfile.ZipFile` for reading recorded. The spy is removed after the run."""
    recorded: list[str] = []
    SpyZip.recorded = recorded
    with monkeypatch.context() as mp:
        mp.setattr(zipfile, "ZipFile", SpyZip)
        run = run_main(argv)
    return run, recorded


def opened_names(recorded: Sequence[str]) -> list[str]:
    return [Path(p).name for p in recorded]


@dataclass
class Counted:
    pull: Path
    out: Path
    run: Run
    doc: dict[str, Any]
    json_text: str
    markdown: str
    log: str


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_world(tmp_path_factory.mktemp("pm1-world"))


@pytest.fixture(scope="module")
def counted(world: Path, tmp_path_factory: pytest.TempPathFactory) -> Counted:
    out = tmp_path_factory.mktemp("pm1-out") / "gaps"
    with pytest.MonkeyPatch.context() as mp:
        apply_patches(mp)
        run = run_main(argv_of(world, out))
    assert run.code == 0, run.stderr
    json_text = (out / OUTPUT_NAMES[0]).read_text(encoding="utf-8")
    return Counted(
        world,
        out,
        run,
        json.loads(json_text),
        json_text,
        (out / OUTPUT_NAMES[1]).read_text(encoding="utf-8"),
        (out / OUTPUT_NAMES[2]).read_text(encoding="utf-8"),
    )


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---- expected values, by hand ----


def months_of(rows: Mapping[str, int], invalid: Mapping[str, int]) -> list[dict[str, Any]]:
    return [{"month": m, "rows": rows.get(m, 0), "ttpInvalid": invalid.get(m, 0)} for m in ALL_MONTHS]


def kinds(**counts: int) -> dict[str, int]:
    return {kind: counts.get(kind, 0) for kind in KIND_NAMES}


def group(
    header: str,
    files: int,
    first: str,
    last: str,
    rows: int,
    f5: dict[str, int],
    f6: dict[str, int],
    cut: int = 0,
    runs: Sequence[tuple[str, str, int]] | None = None,
) -> dict[str, Any]:
    """A part C group. `runs` defaults to one run of consecutive days from `first` to `last` holding every file."""
    listed = [(first, last, files)] if runs is None else list(runs)
    return {
        "header": header,
        "fieldCounts": [8],
        "field5Kinds": sorted(k for k, n in f5.items() if n),
        "field6Kinds": sorted(k for k, n in f6.items() if n),
        "files": files,
        "firstPeriod": first,
        "lastPeriod": last,
        "rows": rows,
        "field5": f5,
        "field6": f6,
        "cutRows": cut,
        "runs": [{"first": a, "last": b, "files": n} for a, b, n in listed],
        "runsCut": False,
    }


# BTCUSDT part A. The span holds the days 2021-12-01 to 2021-12-08 and 2022-01-15, nine days of 288 rows = 2592 (the
# row at 2021-12-01 00:00 is inside, the two rows of 2021-11-30 are outside). Rows with an unusable ratio: 2021-12-02
# 288, 2021-12-03 288, 2021-12-05 288, 2021-12-07 1, 2021-12-08 287 = 1152. By month: 2021-12 holds eight days = 2304
# rows and all 1152, 2022-01 holds 288 rows and none. Stretches: the two whole days 12-02 and 12-03 side by side (576
# rows), 12-05 (288, exactly the limit, so long), 12-07 (1) and 12-08 (287, one below the limit) = 4 stretches, 2 short.
BTC_A = {
    "rowsInSpan": 2592,
    "rowsTtpInvalid": 1152,
    "months": months_of({"2021-12": 2304, "2022-01": 288}, {"2021-12": 1152}),
    "stretches": 4,
    "shortStretches": 2,
    "longStretches": [
        {"first": "2021-12-02T00:00:00Z", "last": "2021-12-03T23:55:00Z", "rows": 576},
        {"first": "2021-12-05T00:00:00Z", "last": "2021-12-05T23:55:00Z", "rows": 288},
    ],
    "stretchesCut": False,
}
# BTCUSDT part B. Where the ratio is invalid (1152 rows) every other column is valid except field 6 of 2021-12-03
# (288 rows): global 864. Where it is valid (1440 rows) field 6 is empty on 2021-12-04 (288 rows): global 1152, and
# field 2 is 0 in the first 10 rows of 2021-12-06: open interest 1430. The ratio column itself is 0 and 1440.
BTC_B = {
    "openInterest": {"whereTtpInvalid": 1152, "whereTtpValid": 1430},
    "openInterestValue": {"whereTtpInvalid": 1152, "whereTtpValid": 1440},
    "topTraderAccountRatio": {"whereTtpInvalid": 1152, "whereTtpValid": 1440},
    "topTraderPositionRatio": {"whereTtpInvalid": 0, "whereTtpValid": 1440},
    "globalAccountRatio": {"whereTtpInvalid": 864, "whereTtpValid": 1152},
    "takerLongShortRatio": {"whereTtpInvalid": 1152, "whereTtpValid": 1440},
}
# BTCUSDT part C. Nine files in the span (the 2021-11-30 file starts before it, the 2025 file is sealed). The shapes in
# the order of the first period: 12-01 and 01-15 (one shape, 576 rows), then 12-02, 12-03, 12-04, 12-05, the file with
# no header (12-06), and 12-07 with 12-08 (one shape, field 5 empty 1 + 287 = 288 and a number 287 + 1 = 288).
BTC_C = {
    "filesRead": 9,
    "cutRows": 0,
    "groups": [
        group(
            HEADER,
            2,
            "2021-12-01",
            "2022-01-15",
            576,
            kinds(number=576),
            kinds(number=576),
            runs=[("2021-12-01", "2021-12-01", 1), ("2022-01-15", "2022-01-15", 1)],
        ),
        group(HEADER, 1, "2021-12-02", "2021-12-02", 288, kinds(quotedEmpty=288), kinds(number=288)),
        group(HEADER, 1, "2021-12-03", "2021-12-03", 288, kinds(quotedEmpty=288), kinds(empty=288)),
        group(HEADER, 1, "2021-12-04", "2021-12-04", 288, kinds(number=288), kinds(empty=288)),
        group(HEADER, 1, "2021-12-05", "2021-12-05", 288, kinds(empty=288), kinds(number=288)),
        group("none", 1, "2021-12-06", "2021-12-06", 288, kinds(number=288), kinds(number=288)),
        group(HEADER, 2, "2021-12-07", "2021-12-08", 576, kinds(empty=288, number=288), kinds(number=576)),
    ],
}
# ETHUSDT part A. Span rows: three days of 288 = 864 in 2021-12 and the two rows of 2024-12-31 (23:50 and 23:55) = 866.
# The row timed 2025-01-01 00:00 is cut by the frame reader. No row has an unusable ratio, so there is no stretch.
ETH_A = {
    "rowsInSpan": 866,
    "rowsTtpInvalid": 0,
    "months": months_of({"2021-12": 864, "2024-12": 2}, {}),
    "stretches": 0,
    "shortStretches": 0,
    "longStretches": [],
    "stretchesCut": False,
}
ETH_B = {name: {"whereTtpInvalid": 0, "whereTtpValid": 866} for name in COLUMNS}
# ETHUSDT part C. The first two files carry the other header and are their own shape (576 rows). The other two files
# (2021-12-03 and 2024-12-31) share the standard shape, 288 + 2 = 290 rows, and the 2024-12-31 file has one cut row.
ETH_C = {
    "filesRead": 4,
    "cutRows": 1,
    "groups": [
        group(HEADER_OTHER, 2, "2021-12-01", "2021-12-02", 576, kinds(number=576), kinds(number=576)),
        group(
            HEADER,
            2,
            "2021-12-03",
            "2024-12-31",
            290,
            kinds(number=290),
            kinds(number=290),
            cut=1,
            runs=[("2021-12-03", "2021-12-03", 1), ("2024-12-31", "2024-12-31", 1)],
        ),
    ],
}


def test_1_the_counts_of_the_first_coin_equal_their_hand_values(counted: Counted) -> None:
    entry = counted.doc["perCoin"][BTC]
    assert set(entry) == {"A", "B", "C"}
    for key in ("rowsInSpan", "rowsTtpInvalid", "stretches", "shortStretches", "stretchesCut"):
        assert entry["A"][key] == BTC_A[key], key
    assert entry["A"] == BTC_A
    assert entry["B"] == BTC_B
    assert entry["C"] == BTC_C


def test_1_the_months_of_the_first_coin_hold_the_rows_of_the_days_used(counted: Counted) -> None:
    months = {m["month"]: m for m in counted.doc["perCoin"][BTC]["A"]["months"]}
    assert months["2021-12"] == {"month": "2021-12", "rows": 2304, "ttpInvalid": 1152}
    assert months["2022-01"] == {"month": "2022-01", "rows": 288, "ttpInvalid": 0}
    assert sum(m["rows"] for m in months.values()) == 2592


def test_1_a_stretch_of_exactly_288_rows_is_long_and_one_of_287_is_short(counted: Counted) -> None:
    long_rows = [s["rows"] for s in counted.doc["perCoin"][BTC]["A"]["longStretches"]]
    assert long_rows == [576, 288]
    assert counted.doc["perCoin"][BTC]["A"]["shortStretches"] == 2


def test_1_the_rows_outside_the_span_are_in_no_count(counted: Counted) -> None:
    # the two rows of 2021-11-30 are in the frame with an unusable ratio but are not span rows
    assert counted.doc["perCoin"][BTC]["A"]["rowsTtpInvalid"] == 1152
    assert counted.doc["perCoin"][BTC]["C"]["filesRead"] == 9
    assert sum(g["files"] for g in counted.doc["perCoin"][BTC]["C"]["groups"]) == 9


def test_2_a_header_in_another_column_order_is_its_own_group_and_its_rows_count_as_valid(counted: Counted) -> None:
    entry = counted.doc["perCoin"][ETH]
    assert entry["C"] == ETH_C
    assert entry["C"]["groups"][0]["header"] == HEADER_OTHER
    # the reader is positional and the check reports what is there: the rows of the other header are valid rows
    assert entry["A"] == ETH_A
    assert entry["B"] == ETH_B


def test_3_a_period_of_2025_is_never_opened_and_a_period_before_the_span_is_read_by_the_frame_reader_only(
    world: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (BTC, "2025-01-01") in [(e[0], e[1]) for e in btc_entries()]
    assert "2025-01-01" in (world / "manifest.jsonl").read_text(encoding="utf-8")
    apply_patches(monkeypatch)
    run, recorded = run_spied(argv_of(world, tmp_path / "out"), monkeypatch)
    # the 2025 file is not a zip file, so a read of it would fail a step and the run
    assert run.code == 0, run.stderr
    names = opened_names(recorded)
    assert names.count(f"{BTC}-2025-01-01.zip") == 0
    # the frame reader opens a span day once and part C once more, the day before the span only the frame reader
    assert names.count(f"{BTC}-2021-12-02.zip") == 2
    assert names.count(f"{BTC}-2021-11-30.zip") == 1
    assert names.count(f"{ETH}-2024-12-31.zip") == 2
    doc = json.loads((tmp_path / "out" / OUTPUT_NAMES[0]).read_text(encoding="utf-8"))
    assert doc["lockedEntriesRemoved"] == 0


def test_3_a_locked_entry_is_never_opened_and_is_counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The entry is a manifest entry with a file on disk, because `open_pull` refuses a listed zip that is missing. The
    # file is bytes that are not a zip file, so any read of it fails the step. `without_locked_files` binds
    # `LOCKED_METRICS_FILES` as a default argument, so the pair is one of that list and nothing is patched.
    assert (AERGO, "2024-12-31") in c1m_carry_positioning.LOCKED_METRICS_FILES
    entries = [
        day_entry(AERGO, "2021-12-01", VALUES_1),
        (AERGO, "2024-12-31", GARBAGE),
        day_entry(ETH, "2021-12-01", VALUES_2),
    ]
    pull = write_pull(tmp_path / "locked-pull", "um-metrics", entries)
    assert "2024-12-31" in (pull / "manifest.jsonl").read_text(encoding="utf-8")
    apply_patches(monkeypatch, coins=(AERGO, ETH))
    out = tmp_path / "out"
    run, recorded = run_spied(argv_of(pull, out), monkeypatch)
    assert run.code == 0, run.stderr
    names = opened_names(recorded)
    assert names.count(f"{AERGO}-2024-12-31.zip") == 0
    assert names.count(f"{AERGO}-2021-12-01.zip") == 2
    doc = json.loads((out / OUTPUT_NAMES[0]).read_text(encoding="utf-8"))
    assert doc["lockedEntriesRemoved"] == 1
    assert doc["coins"] == [AERGO, ETH]
    assert doc["perCoin"][AERGO]["A"]["rowsInSpan"] == 288
    assert doc["perCoin"][AERGO]["C"]["filesRead"] == 1
    markdown = (out / OUTPUT_NAMES[1]).read_text(encoding="utf-8")
    assert "Locked metrics entries removed from the file list: 1." in markdown.splitlines()


def test_4_a_row_of_the_sealed_day_is_counted_as_cut_in_part_c_and_is_in_no_count_of_parts_a_and_b(
    counted: Counted,
) -> None:
    entry = counted.doc["perCoin"][ETH]
    assert entry["C"]["cutRows"] == 1
    assert entry["C"]["groups"][1]["cutRows"] == 1
    # 2024-12-31 holds 2 rows in span, the one timed 2025-01-01 00:00 is not a span row and not a data row of part C
    assert entry["A"]["rowsInSpan"] == 866
    assert entry["C"]["groups"][1]["rows"] == 290
    assert entry["B"]["globalAccountRatio"]["whereTtpValid"] == 866
    months = {m["month"]: m for m in entry["A"]["months"]}
    assert months["2024-12"]["rows"] == 2
    assert counted.doc["perCoin"][BTC]["C"]["cutRows"] == 0


def leaves(value: Any) -> Iterator[Any]:
    if isinstance(value, dict):
        for key, item in value.items():
            assert isinstance(key, str)
            yield from leaves(item)
    elif isinstance(value, list):
        for item in value:
            yield from leaves(item)
    else:
        yield value


def test_5_the_json_holds_no_float_and_no_value_of_a_file_is_written_anywhere(counted: Counted) -> None:
    kinds_seen = {type(leaf) for leaf in leaves(counted.doc)}
    assert float not in kinds_seen
    assert kinds_seen <= {str, int, bool}
    text = counted.json_text + counted.markdown + counted.log + counted.run.stdout + counted.run.stderr
    for value in VALUE_STRINGS:
        assert value not in text, value
    # the files do hold those values, so the absence above is not an absent input
    held = ""
    for path in sorted((counted.pull / "zips").rglob("*.zip")):
        if path.name.endswith("2025-01-01.zip") and path.read_bytes() == GARBAGE:
            continue
        with zipfile.ZipFile(path) as archive:
            held += archive.read(archive.namelist()[0]).decode("utf-8")
    assert all(value in held for value in VALUE_STRINGS)
    assert re.search(r"\d+\.\d+", counted.markdown) is None
    assert re.search(r"\d+\.\d+", counted.log) is None
    assert "NaN" not in counted.json_text and "Infinity" not in counted.json_text


def assert_no_output(out: Path) -> None:
    for name in OUTPUT_NAMES:
        assert not (out / name).exists(), name


def test_6_an_out_folder_that_is_not_empty_is_refused_and_left_as_it_was(
    world: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    apply_patches(monkeypatch)
    out = tmp_path / "taken"
    out.mkdir()
    (out / "note.txt").write_text("x", encoding="utf-8")
    run = run_main(argv_of(world, out))
    assert run.code == 2
    assert run.stderr.startswith("bad input:") and "--out" in run.stderr
    assert sorted(p.name for p in out.iterdir()) == ["note.txt"]
    assert_no_output(out)
    taken_file = tmp_path / "a-file"
    taken_file.write_text("x", encoding="utf-8")
    assert run_main(argv_of(world, taken_file)).code == 2
    assert taken_file.read_text(encoding="utf-8") == "x"


def test_6_an_empty_out_folder_is_accepted(world: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    apply_patches(monkeypatch)
    out = tmp_path / "empty"
    out.mkdir()
    assert run_main(argv_of(world, out)).code == 0
    assert sorted(p.name for p in out.iterdir()) == sorted(OUTPUT_NAMES)
    assert stat.S_IMODE(out.stat().st_mode) == 0o700


def test_6_a_pull_of_another_dataset_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    apply_patches(monkeypatch)
    other = write_pull(tmp_path / "other", "um-1h", [(BTC, "2021-12", GARBAGE)])
    out = tmp_path / "out"
    run = run_main(argv_of(other, out))
    assert run.code == 2
    assert run.stderr.startswith("bad input:")
    assert "--um-metrics" in run.stderr and "another dataset" in run.stderr
    assert str(tmp_path) not in run.stderr
    assert not out.exists()


def test_6_a_manifest_period_at_or_after_the_end_of_history_is_refused_before_any_file_is_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    apply_patches(monkeypatch)
    # 2026-11 starts exactly at the end of the sandbox's history, so it is not dropped by name as sealed
    pull = build_world(tmp_path / "world", extra=[(BTC, "2026-11", GARBAGE)])
    out = tmp_path / "out"
    run, recorded = run_spied(argv_of(pull, out), monkeypatch)
    assert run.code == 2
    assert run.stderr.startswith("bad input:")
    assert "--um-metrics" in run.stderr and "end of the sandbox's history" in run.stderr
    assert "2026-11" not in run.stderr and str(tmp_path) not in run.stderr
    assert recorded == []
    assert not out.exists()


def test_6_a_missing_folder_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    apply_patches(monkeypatch)
    run = run_main(argv_of(tmp_path / "nowhere", tmp_path / "out"))
    assert run.code == 2
    assert run.stderr.startswith("bad input:") and str(tmp_path) not in run.stderr
    assert not (tmp_path / "out").exists()


def test_6_a_second_run_into_the_same_folder_is_refused(counted: Counted, monkeypatch: pytest.MonkeyPatch) -> None:
    apply_patches(monkeypatch)
    before = {name: sha256_of(counted.out / name) for name in OUTPUT_NAMES}
    run = run_main(argv_of(counted.pull, counted.out))
    assert run.code == 2
    assert {name: sha256_of(counted.out / name) for name in OUTPUT_NAMES} == before


def test_6_a_coin_missing_from_the_pull_fails_its_step_and_writes_the_log_alone(
    world: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    apply_patches(monkeypatch, coins=(BTC, "XYZUSDT"))
    out = tmp_path / "out"
    run = run_main(argv_of(world, out))
    assert run.code == 1
    assert sorted(p.name for p in out.iterdir()) == [OUTPUT_NAMES[2]]
    log = (out / OUTPUT_NAMES[2]).read_text(encoding="utf-8")
    lines = log.splitlines()
    assert run.stderr.strip() == lines[-1]
    match = FAILED_LINE.fullmatch(lines[-1])
    assert match is not None, lines[-1]
    assert (match.group(1), match.group(2), match.group(3)) == ("coin-A", "XYZUSDT", "KeyError")
    assert WHERE_PATTERN.fullmatch(match.group(4)) is not None
    assert all(LOG_LINE.fullmatch(line) for line in lines[:-1])
    # open-metrics, frames, then the first coin ran coin-A and coin-C, and the failure line follows
    assert len(lines) == 5
    assert str(tmp_path) not in log + run.stderr
    for value in VALUE_STRINGS:
        assert value not in log + run.stderr


def test_7_the_three_files_are_read_only_and_the_success_message_holds_the_marking_and_the_hashes(
    counted: Counted,
) -> None:
    lines = counted.run.stdout.splitlines()
    assert len(lines) == 4
    assert lines[0] == MARKING
    assert counted.run.stderr == ""
    for name, line in zip(OUTPUT_NAMES, lines[1:], strict=True):
        path = counted.out / name
        match = re.fullmatch(r"(\S+) sha256 ([0-9a-f]{64})", line)
        assert match is not None, line
        assert match.group(1) == str(path)
        assert match.group(2) == sha256_of(path)
        assert not re.search(r"\d", line.replace(str(path), "").replace(match.group(2), "").replace("sha256", ""))
        assert stat.S_IMODE(path.stat().st_mode) == 0o444
    assert stat.S_IMODE(counted.out.stat().st_mode) == 0o700
    assert sorted(p.name for p in counted.out.iterdir()) == sorted(OUTPUT_NAMES)


def test_8_every_month_of_the_span_is_listed_for_each_coin_with_zeros(counted: Counted) -> None:
    assert len(ALL_MONTHS) == 37
    assert ALL_MONTHS[0] == "2021-12" and ALL_MONTHS[-1] == "2024-12"
    for coin in (BTC, ETH):
        months = counted.doc["perCoin"][coin]["A"]["months"]
        assert [m["month"] for m in months] == ALL_MONTHS
        assert months[1]["month"] == "2022-01" and months[1]["ttpInvalid"] == 0
    second = counted.doc["perCoin"][ETH]["A"]["months"]
    assert [m["rows"] for m in second if m["month"] not in ("2021-12", "2024-12")] == [0] * 35
    assert check.span_months()[1] == ALL_MONTHS


def test_the_document_names_the_span_the_coins_the_marking_the_fingerprint_and_the_source(counted: Counted) -> None:
    doc = counted.doc
    assert set(doc) == {"coins", "lockedEntriesRemoved", "marking", "perCoin", "pulls", "schema", "sources", "span"}
    assert doc["schema"] == "pm1-gaps-1"
    assert doc["marking"] == MARKING
    assert doc["coins"] == [BTC, ETH]
    assert doc["lockedEntriesRemoved"] == 0
    assert doc["span"] == {"first": "2021-12-01T00:00:00Z", "end": "2025-01-01T00:00:00Z"}
    assert doc["pulls"] == {
        "um-metrics": {
            "manifestSha256": sha256_of(counted.pull / "manifest.jsonl"),
            "sumsSha256": sha256_of(counted.pull / "SHA256SUMS"),
        }
    }
    assert doc["sources"] == {"checks/pm1_gaps.py": sha256_of(Path(check.__file__))}
    assert set(doc["perCoin"]) == {BTC, ETH}
    assert counted.pull.name == "metrics-pull"


def cells_of(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def test_the_markdown_holds_the_marking_the_tables_and_the_pooled_months(counted: Counted) -> None:
    lines = counted.markdown.splitlines()
    assert lines[0] == MARKING
    assert "## BTCUSDT" in lines and "## ETHUSDT" in lines
    assert "rowsInSpan 2592, rowsTtpInvalid 1152, stretches 4, shortStretches 2." in lines
    assert "rowsInSpan 866, rowsTtpInvalid 0, stretches 0, shortStretches 0." in lines
    assert "| 2021-12-02T00:00:00Z | 2021-12-03T23:55:00Z | 576 |" in lines
    assert "| 2021-12-05T00:00:00Z | 2021-12-05T23:55:00Z | 288 |" in lines
    assert "| openInterest | 1152 | 1430 |" in lines
    assert "| globalAccountRatio | 864 | 1152 |" in lines
    assert "| none | 8 | number | number | 1 | 2021-12-06 | 2021-12-06 | 288 |" in lines
    assert f"| {HEADER} | 8 | empty, number | number | 2 | 2021-12-07 | 2021-12-08 | 576 |" in lines
    assert f"| {HEADER_OTHER} | 8 | number | number | 2 | 2021-12-01 | 2021-12-02 | 576 |" in lines
    assert "Files read 4, rows cut at the end of exploration 1." in lines
    header = lines.index("| month | rows in span | ttp invalid rows |")
    pooled = [cells_of(line) for line in lines[header + 2 :]]
    assert len(pooled) == 37
    assert pooled[0] == ["2021-12", "3168", "1152"]
    assert pooled[1] == ["2022-01", "288", "0"]
    assert pooled[2] == ["2022-02", "0", "0"]
    assert pooled[-1] == ["2024-12", "2", "0"]
    assert sum(int(row[1]) for row in pooled) == 2592 + 866
    assert sum(int(row[2]) for row in pooled) == 1152


def test_the_log_has_one_line_per_step(counted: Counted) -> None:
    lines = counted.log.splitlines()
    assert all(LOG_LINE.fullmatch(line) for line in lines)
    assert [line.split(" step ")[1] for line in lines] == [
        "open-metrics",
        "frames",
        f"coin-A coin {BTC}",
        f"coin-C coin {BTC}",
        f"coin-A coin {ETH}",
        f"coin-C coin {ETH}",
        "write",
        "done",
    ]


# ---- the pure helpers ----


def test_field_kind_names_the_four_kinds_and_a_missing_field_is_other() -> None:
    fields = ["", '""', "1.5", "-2", "0", "nan", "inf", "abc", "1,5"]
    assert [check.field_kind(fields, i) for i in range(len(fields))] == [
        "empty",
        "quotedEmpty",
        "number",
        "number",
        "number",
        "other",
        "other",
        "other",
        "other",
    ]
    assert check.field_kind(fields, len(fields)) == "other"
    assert check.field_kind([], 0) == "other"


def test_scan_lines_skips_blank_lines_before_the_header_and_cuts_rows_at_the_end_of_exploration() -> None:
    lines = [
        "",
        "  hdr_a,hdr_b  ",
        "2021-12-01 00:00:00,x,1,2,3",
        "   ",
        "2025-01-01 00:00:00,x,y",
        "2024-12-31 23:55:00,x,1,2,3,,5,6",
    ]
    scan = check.scan_lines(lines)
    assert scan.header == "hdr_a,hdr_b"
    assert scan.field_counts == {5, 8}
    assert (scan.rows, scan.cut_rows) == (2, 1)
    assert dict(scan.kinds5) == {"other": 1, "empty": 1}
    assert dict(scan.kinds6) == {"other": 1, "number": 1}


def test_scan_lines_treats_a_first_line_that_is_a_time_as_a_row_and_reports_no_header() -> None:
    scan = check.scan_lines(["2021-12-01 00:00:00,x,1,2,3,4,5,6"])
    assert scan.header == "none"
    assert scan.rows == 1
    assert scan.shape() == ("none", (8,), ("number",), ("number",))
    empty = check.scan_lines([])
    assert empty.shape() == ("none", (), (), ())


def test_the_list_of_long_stretches_is_cut_at_200_entries() -> None:
    # 201 runs of two invalid rows, each followed by a valid row
    invalid = np.tile(np.array([True, True, False]), 201)
    times = np.arange(invalid.size, dtype=np.int64) * M5 + pz1_reading.FIRST_OPEN_MS
    cut = check.stretches_of(times, invalid, long_rows=2)
    assert cut["stretches"] == 201 and cut["shortStretches"] == 0
    assert len(cut["longStretches"]) == 200 and cut["stretchesCut"] is True
    assert cut["longStretches"][0] == {"first": "2021-12-01T00:00:00Z", "last": "2021-12-01T00:05:00Z", "rows": 2}
    assert cut["longStretches"][1]["first"] == "2021-12-01T00:15:00Z"
    whole = check.stretches_of(times, invalid, long_rows=2, max_long=201)
    assert len(whole["longStretches"]) == 201 and whole["stretchesCut"] is False
    default = check.stretches_of(times, invalid)
    assert default["shortStretches"] == 201 and default["longStretches"] == [] and default["stretchesCut"] is False
    none = check.stretches_of(times[:0], invalid[:0])
    assert none == {"stretches": 0, "shortStretches": 0, "longStretches": [], "stretchesCut": False}


def test_a_stretch_that_touches_the_first_and_the_last_row_is_found() -> None:
    invalid = np.array([True, True, False, True])
    times = np.array([10, 20, 30, 40], dtype=np.int64)
    found = check.stretches_of(times, invalid, long_rows=1)
    assert [(s["rows"]) for s in found["longStretches"]] == [2, 1]
    assert found["stretches"] == 2


# ---- the source ----

SOURCE = Path(check.__file__)


def name_of(node: ast.expr) -> str:
    return node.id if isinstance(node, ast.Name) else getattr(node, "attr", "")


def test_the_source_reads_rows_through_the_one_reader_and_lists_no_folder() -> None:
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    calls = {name_of(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    names |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert {"read_metrics_frames", "without_locked_files", "_read_archive_text_lines"} <= calls
    assert not names & {"load_metrics", "read_metrics_file", "default_rng", "random", "RandomState"}
    assert not calls & {"listdir", "iterdir", "glob", "rglob", "walk", "scandir"}
    strings = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    for forbidden in ("t30-", "/root", "/opt", "/home"):
        assert not [s for s in strings if forbidden in s], forbidden
    assert MARKING in (ast.get_docstring(tree) or "")


def test_the_source_and_this_file_are_ascii_and_hold_no_dash_and_no_long_line() -> None:
    for path in (SOURCE, Path(__file__)):
        text = path.read_text(encoding="utf-8")
        assert text.isascii(), path.name
        assert all(len(line) <= 120 for line in text.splitlines()), path.name


def test_gate_125_1_a_shape_group_lists_its_runs_of_consecutive_days(counted: Counted) -> None:
    btc = counted.doc["perCoin"][BTC]["C"]["groups"]
    assert btc[0]["runs"] == [
        {"first": "2021-12-01", "last": "2021-12-01", "files": 1},
        {"first": "2022-01-15", "last": "2022-01-15", "files": 1},
    ]
    assert btc[-1]["runs"] == [{"first": "2021-12-07", "last": "2021-12-08", "files": 2}]
    assert all(g["runsCut"] is False for g in btc)
    lines = counted.markdown.splitlines()
    assert "| 1 | 2021-12-01 | 2021-12-01 | 1 |" in lines
    assert "| 1 | 2022-01-15 | 2022-01-15 | 1 |" in lines
    assert "| 7 | 2021-12-07 | 2021-12-08 | 2 |" in lines


def test_gate_125_1_days_are_adjacent_across_a_month_end_and_a_month_period_never_is() -> None:
    assert check._is_next_day("2021-12-31", "2022-01-01")
    assert check._is_next_day("2024-02-28", "2024-02-29")
    assert not check._is_next_day("2021-12-01", "2021-12-03")
    assert not check._is_next_day("2021-12", "2022-01")
    assert not check._is_next_day("2021-11-30", "2021-12")


def test_gate_125_1_the_runs_of_a_group_are_cut_at_the_limit(
    world: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    apply_patches(monkeypatch)
    monkeypatch.setattr(check, "MAX_RUNS", 1)
    out = tmp_path / "out"
    run = run_main(argv_of(world, out))
    assert run.code == 0, run.stderr
    doc = json.loads((out / OUTPUT_NAMES[0]).read_text(encoding="utf-8"))
    first = doc["perCoin"][BTC]["C"]["groups"][0]
    assert first["runs"] == [{"first": "2021-12-01", "last": "2021-12-01", "files": 1}]
    assert first["runsCut"] is True
    assert first["files"] == 2
    assert [g["runsCut"] for g in doc["perCoin"][BTC]["C"]["groups"][1:]] == [False] * 6
    assert [g["runsCut"] for g in doc["perCoin"][ETH]["C"]["groups"]] == [False, True]
    markdown = (out / OUTPUT_NAMES[1]).read_text(encoding="utf-8").splitlines()
    assert markdown.count("The runs are cut at 1 in groups 1.") == 1
    assert markdown.count("The runs are cut at 1 in groups 2.") == 1


def test_gate_125_2_an_out_folder_that_cannot_be_listed_is_refused_in_the_refusal_form(
    world: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    apply_patches(monkeypatch)
    out = tmp_path / "out"
    out.mkdir()

    def refuse(_path: Path) -> bool:
        raise PermissionError(13, "denied", str(out))

    monkeypatch.setattr(pz1_readings, "_is_empty_folder", refuse)
    run = run_main(argv_of(world, out))
    assert run.code == 2
    assert run.stderr.startswith("bad input:") and "--out cannot be read (PermissionError)" in run.stderr
    assert str(tmp_path) not in run.stderr
    assert sorted(p.name for p in out.iterdir()) == []
