"""Tests for sandbox.checks.pz1_readings: the PZ1 readings count (build brief 58a, tests 12 to 18).

SANDBOX, exploration, no claim. Every tree here is synthetic and lives under `tmp_path`. No real pull is read. No test
draws a random number, so no seed is used in this file.

The synthetic world. Two coins and a span of three days in 2024-06: the bars run from 2024-06-01 00:00 UTC to
2024-06-04 00:00 UTC, 18 bars of 4 hours, 72 hours, 9 funding settlements of 8 hours and one on the closing instant.

BTCUSDT (the first coin) carries the damage, ETHUSDT (the second coin) is full and clean.

The metrics rows of BTCUSDT, every value 1.2345 unless said. The grid rows run every 5 minutes from 2024-06-01 00:05 to
2024-06-04 00:00, 864 rows (3 days of 288), and then:
    bar 3 (2024-06-01 12:00 to 16:00) loses its 48 rows: no row.
    bar 5 (2024-06-01 20:00 to 24:00) has an empty value at its last row (06-02 00:00), 47 earlier rows valid.
    bar 8 (2024-06-02 08:00 to 12:00) has the text 0 at its last row (06-02 12:00), 47 earlier rows valid.
    bar 9 (2024-06-02 12:00 to 16:00) holds an extra row at 14:02:30 off the 5-minute grid: 49 rows.
    The row of 06-02 02:00 (bar 6) is held by the daily file and by a monthly file, with equal fields: one duplicate.
    Rows before the span: 2024-05-31 23:55 and 2024-06-01 00:00 (value 2.7183, the second one at the open of bar 0).
    Rows after the span: 2024-06-04 00:05 and 00:10.
The metrics rows of ETHUSDT, value 0.8761: the 864 grid rows.
The hourly bars of BTCUSDT: the 72 hours of the span, less 06-02 05:00 (absent) and 06-03 07:00 (its open field is
empty, so the reader drops the row), plus an off-grid open at 06-01 10:30, the hour 05-31 23:00 before the span and the
hours 06-04 00:00 and 01:00 after it. ETHUSDT: the 72 hours.
The funding of BTCUSDT: settlements on 8-hour hours with a few ms of jitter, from 05-31 16:00 to 06-04 08:00, the one of
06-02 08:00 has an empty rate (dropped by the reader), the one at 05-31 23:59:59.996 settles at 06-01 00:00. ETHUSDT:
the ten settlements of the span.
Every pull also lists a 2025 file of BTCUSDT written as garbage that is not a zip file.
"""

from __future__ import annotations

import ast
import builtins
import contextlib
import hashlib
import io
import json
import os
import re
import stat
import zipfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

import sandbox
from sandbox import pz1_reading
from sandbox.checks import pz1_readings as check
from sandbox.studies import c1m_carry_positioning

MARKING = "SANDBOX, exploration, no claim"
BTC = "BTCUSDT"
ETH = "ETHUSDT"
GARBAGE = b"this is not a zip file"
M5 = 300_000
H1 = 3_600_000
H4 = 14_400_000
H8 = 8 * H1
DAY = 86_400_000
T0 = int(datetime(2024, 6, 1, tzinfo=UTC).timestamp()) * 1000
VALUE_BTC = "1.2345"
VALUE_ETH = "0.8761"
VALUE_EARLY = "2.7183"
VALUE_CONFLICT = "0.5555"
RATIO_TEXTS = (VALUE_BTC, VALUE_ETH, VALUE_EARLY, VALUE_CONFLICT)
OTHER_DEFAULT = "2.5"  # the value of the other ratio column in every row of the default world
OUTPUT_NAMES = ("pz1-readings.json", "pz1-readings.md", "pz1-readings.log")
LOG_LINE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z seconds \d+ peak \d+ MB step [\w-]+( coin [A-Z]+)?$")
FAILED_LINE = re.compile(r"^failed: step (\S+) coin (\S+) \((\w+) at (.+)\)$")
WHERE_PATTERN = re.compile(r"^[A-Za-z0-9_]+\.py:[0-9]+( < [A-Za-z0-9_]+\.py:[0-9]+){0,3}$")
SEALED_NAME = re.compile(r"2025-01")
DATASETS = ("um-metrics", "um-1h", "um-funding")
METRICS_HEADER = (
    "create_time,symbol,sum_open_interest,sum_open_interest_value,count_toptrader_long_short_ratio,"
    "sum_toptrader_long_short_ratio,count_long_short_ratio,sum_taker_long_short_vol_ratio"
)


# ---- builders of the synthetic world ----


def stamp(t_ms: int) -> str:
    return datetime.fromtimestamp(t_ms // 1000, UTC).strftime("%Y-%m-%d %H:%M:%S")


def day_of(t_ms: int) -> str:
    return datetime.fromtimestamp(t_ms // 1000, UTC).strftime("%Y-%m-%d")


def metrics_line(t_ms: int, value: str, other: str = OTHER_DEFAULT) -> str:
    """A metrics row of eight fields: the ratio read by PZ1 is the seventh (count_long_short_ratio) and the other ratio
    column of build brief 59a is the sixth (sum_toptrader_long_short_ratio), 2.5 unless `other` is given."""
    return f"{stamp(t_ms)},SYM,1000.5,5000000.5,1.5,{other},{value},0.9"


def metrics_text(lines: Sequence[str]) -> str:
    return "\n".join([METRICS_HEADER, *lines]) + "\n"


def first_coin_rows() -> dict[int, str]:
    """The rows of the first coin by time, as described at the head of the file."""
    rows = {t: VALUE_BTC for t in range(T0 + M5, T0 + 3 * DAY + 1, M5)}
    for t in range(T0 + 3 * H4 + M5, T0 + 4 * H4 + 1, M5):
        del rows[t]
    rows[T0 + 6 * H4] = ""
    rows[T0 + 9 * H4] = "0"
    rows[T0 + DAY + 14 * H1 + 150_000] = VALUE_BTC
    rows[T0 - M5] = VALUE_EARLY
    rows[T0] = VALUE_EARLY
    rows[T0 + 3 * DAY + M5] = VALUE_BTC
    rows[T0 + 3 * DAY + 2 * M5] = VALUE_BTC
    return rows


def first_coin_metrics(
    symbol: str, *, conflict: bool, other_of: Callable[[int], str] | None = None
) -> list[tuple[str, str, str | bytes]]:
    """`other_of` gives the value of the other ratio column at a time, 2.5 in every row when it is not given."""
    rows = first_coin_rows()

    def other(t_ms: int) -> str:
        return OTHER_DEFAULT if other_of is None else other_of(t_ms)

    by_day: dict[str, list[int]] = {}
    for t in sorted(rows):
        by_day.setdefault(day_of(t), []).append(t)
    entries: list[tuple[str, str, str | bytes]] = [
        (symbol, period, metrics_text([metrics_line(t, rows[t], other(t)) for t in times]))
        for period, times in sorted(by_day.items())
    ]
    held_twice = T0 + DAY + 2 * H1
    held_value = VALUE_CONFLICT if conflict else rows[held_twice]
    entries.append((symbol, "2024-06", metrics_text([metrics_line(held_twice, held_value, other(held_twice))])))
    entries.append((symbol, "2025-01-01", GARBAGE))
    return entries


def second_coin_metrics(symbol: str) -> list[tuple[str, str, str | bytes]]:
    lines = [metrics_line(t, VALUE_ETH) for t in range(T0 + M5, T0 + 3 * DAY + 1, M5)]
    return [(symbol, "2024-06", metrics_text(lines))]


def kline_text(opens: Sequence[int], empty_open: Sequence[int] = ()) -> str:
    """Archive kline rows of twelve fields. A row listed in `empty_open` has an empty open field."""
    lines = []
    for t in opens:
        open_text = "" if t in empty_open else "10.5"
        lines.append(f"{t},{open_text},12.5,9.5,11.5,50.5,{t + H1 - 1},550.5,12,5.5,500.5,0")
    return "\n".join(lines) + "\n"


def first_coin_hours(symbol: str) -> list[tuple[str, str, str | bytes]]:
    absent = T0 + DAY + 5 * H1
    dropped = T0 + 2 * DAY + 7 * H1
    opens = [T0 + k * H1 for k in range(72) if T0 + k * H1 != absent]
    opens += [T0 + 10 * H1 + H1 // 2, T0 + 3 * DAY, T0 + 3 * DAY + H1]
    return [
        (symbol, "2024-05-31", kline_text([T0 - H1])),
        (symbol, "2024-06", kline_text(sorted(opens), empty_open=[dropped])),
        (symbol, "2025-01", GARBAGE),
    ]


def second_coin_hours(symbol: str) -> list[tuple[str, str, str | bytes]]:
    return [(symbol, "2024-06", kline_text([T0 + k * H1 for k in range(72)]))]


def funding_text(rows: Sequence[tuple[int, str]]) -> str:
    lines = ["calc_time,funding_interval_hours,last_funding_rate"]
    lines += [f"{t},8,{rate}" for t, rate in rows]
    return "\n".join(lines) + "\n"


def first_coin_funding(symbol: str) -> list[tuple[str, str, str | bytes]]:
    rate = "0.0001"
    rows = [
        (T0 - H8 + 4, rate),  # 05-31 16:00, before the span
        (T0 - 4, rate),  # 05-31 23:59:59.996, settles at 06-01 00:00
        (T0 + 1 * H8 + 5, rate),  # 06-01 08:00
        (T0 + 2 * H8 + 5, rate),  # 06-01 16:00
        (T0 + 3 * H8 + 5, rate),  # 06-02 00:00
        (T0 + 4 * H8 + 5, ""),  # 06-02 08:00, empty rate: dropped by the reader
        (T0 + 5 * H8 + 5, rate),  # 06-02 16:00
        (T0 + 6 * H8 + 5, rate),  # 06-03 00:00
        (T0 + 7 * H8 + 5, rate),  # 06-03 08:00
        (T0 + 8 * H8 + 5, rate),  # 06-03 16:00
        (T0 + 9 * H8 + 5, rate),  # 06-04 00:00, the closing instant
        (T0 + 10 * H8 + 5, rate),  # 06-04 08:00, after the span
    ]
    return [(symbol, "2024-06", funding_text(rows)), (symbol, "2025-01", GARBAGE)]


def second_coin_funding(symbol: str) -> list[tuple[str, str, str | bytes]]:
    return [(symbol, "2024-06", funding_text([(T0 + k * H8 + 5, "0.0001") for k in range(10)]))]


def write_pull(root: Path, dataset: str, entries: Sequence[tuple[str, str, str | bytes]]) -> Path:
    """A pull folder: plan, manifest, sums and zips. Bytes are written as they are (a file that is not a zip file)."""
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


def build_world(
    root: Path,
    *,
    first: str = BTC,
    conflict: bool = False,
    extra: Mapping[str, Sequence[tuple[str, str, str | bytes]]] | None = None,
    without: frozenset[tuple[str, str]] = frozenset(),
    other_of: Callable[[int], str] | None = None,
) -> dict[str, Path]:
    """The three pulls. The folders are named differently from their datasets. `extra` adds manifest entries to a pull,
    `without` leaves a (dataset, symbol) pair out of it and `other_of` sets the other ratio column of the first coin."""
    entries = {
        "um-metrics": [*first_coin_metrics(first, conflict=conflict, other_of=other_of), *second_coin_metrics(ETH)],
        "um-1h": [*first_coin_hours(first), *second_coin_hours(ETH)],
        "um-funding": [*first_coin_funding(first), *second_coin_funding(ETH)],
    }
    folders = {"um-metrics": "metrics-pull", "um-1h": "hourly-pull", "um-funding": "funding-pull"}
    paths: dict[str, Path] = {}
    for dataset in DATASETS:
        kept = [e for e in (*entries[dataset], *(extra or {}).get(dataset, ())) if (dataset, e[0]) not in without]
        paths[dataset] = write_pull(root / folders[dataset], dataset, kept)
    return paths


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


def argv_of(paths: Mapping[str, Path], out: Path) -> list[str]:
    return [
        "--um-metrics",
        str(paths["um-metrics"]),
        "--um-1h",
        str(paths["um-1h"]),
        "--um-funding",
        str(paths["um-funding"]),
        "--out",
        str(out),
    ]


def apply_patches(mp: pytest.MonkeyPatch, coins: tuple[str, ...] = (BTC, ETH)) -> None:
    """Two coins and the span of three days in 2024-06 (18 bars), read by the command at call time."""
    mp.setattr(check, "COINS", coins)
    mp.setattr(pz1_reading, "FIRST_OPEN_MS", T0)
    mp.setattr(pz1_reading, "END_MS", T0 + 3 * DAY)


@dataclass
class Counted:
    paths: dict[str, Path]
    out: Path
    run: Run
    doc: dict[str, Any]
    json_text: str
    markdown: str
    log: str


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    return build_world(tmp_path_factory.mktemp("pz1-world"))


@pytest.fixture(scope="module")
def counted(world: dict[str, Path], tmp_path_factory: pytest.TempPathFactory) -> Counted:
    out = tmp_path_factory.mktemp("pz1-out") / "count"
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


# ---- 12. the world, every written count by hand ----

# BTCUSDT, metrics. Rows in the frame: 2 before the span + 816 grid rows (864 less the 48 of bar 3) + 1 off-grid row +
# 2 after the span = 821 (the row held by two files is kept once, duplicateRows 1). Rows in the span (after 06-01
# 00:00, up to 06-04 00:00 included): 816 + 1 = 817. Not finite: the empty value of bar 5 = 1. Not positive: the 0 of
# bar 8 = 1. Valid: 817 - 2 = 815. Off the 5-minute grid: the row at 14:02:30 = 1. Bars 18: no row 1 (bar 3), last
# row not valid 2 (bars 5 and 8), with a reading 18 - 3 = 15. Both invalid last rows have 47 valid rows before them:
# earlier valid 2. Last row at the close: every bar with a row, as each close has a grid row = 17. Exactly 48 rows:
# 17 bars with a row less bar 9 (49 rows) = 16. First bar with a reading 0 (06-01 00:00), last 17 (opens 06-03
# 20:00). Bars without a reading: 3, 5, 8, none next to another: longest run 1. The 2025-01-01 garbage file is a
# sealed file (1).
BTC_METRICS = {
    "rows": 821,
    "firstTime": "2024-05-31T23:55:00Z",
    "lastTime": "2024-06-04T00:10:00Z",
    "sealedRows": 0,
    "sealedFiles": 1,
    "afterEndRows": 0,
    "duplicateRows": 1,
    "rowsInSpan": 817,
    "rowsValid": 815,
    "rowsNotFinite": 1,
    "rowsNotPositive": 1,
    "rowsOffGrid": 1,
    "bars": 18,
    "barsWithReading": 15,
    "barsNoRow": 1,
    "barsLastRowInvalid": 2,
    "barsEarlierRowValid": 2,
    "barsLastRowAtClose": 17,
    "barsFullRows": 16,
    "firstBarWithReading": "2024-06-01T00:00:00Z",
    "lastBarWithReading": "2024-06-03T20:00:00Z",
    "longestRunWithoutReading": 1,
}
# ETHUSDT, metrics: the 864 grid rows, all valid, every bar full with its last row at the close.
ETH_METRICS = {
    "rows": 864,
    "firstTime": "2024-06-01T00:05:00Z",
    "lastTime": "2024-06-04T00:00:00Z",
    "sealedRows": 0,
    "sealedFiles": 0,
    "afterEndRows": 0,
    "duplicateRows": 0,
    "rowsInSpan": 864,
    "rowsValid": 864,
    "rowsNotFinite": 0,
    "rowsNotPositive": 0,
    "rowsOffGrid": 0,
    "bars": 18,
    "barsWithReading": 18,
    "barsNoRow": 0,
    "barsLastRowInvalid": 0,
    "barsEarlierRowValid": 0,
    "barsLastRowAtClose": 18,
    "barsFullRows": 18,
    "firstBarWithReading": "2024-06-01T00:00:00Z",
    "lastBarWithReading": "2024-06-03T20:00:00Z",
    "longestRunWithoutReading": 0,
}
# BTCUSDT, hours. Rows: 1 before the span + 70 hours of the span (72 less the absent 06-02 05:00 and the dropped 06-03
# 07:00) + 1 off-grid open (06-01 10:30) + 2 after = 74. In the span (open from 06-01 00:00 and open + 1 hour at or
# before 06-04 00:00): 70 + 1 = 71, of which on the hour grid 70 and off it 1. Missing: 72 hours less 70 = 2. First
# month (open from 06-01 00:00 up to 31 days later, not cut at the end): 70 + 1 + 2 = 73. One sealed file (the 2025-01
# garbage) and one dropped row (the empty open).
BTC_HOURS = {
    "rows": 74,
    "firstOpen": "2024-05-31T23:00:00Z",
    "lastOpen": "2024-06-04T01:00:00Z",
    "inSpan": 71,
    "missingInSpan": 2,
    "offGridInSpan": 1,
    "firstMonth": 73,
    "sealedFiles": 1,
    "sealedRows": 0,
    "afterEndRows": 0,
    "duplicateRows": 0,
    "conflicts": 0,
    "droppedRows": 1,
}
ETH_HOURS = {
    "rows": 72,
    "firstOpen": "2024-06-01T00:00:00Z",
    "lastOpen": "2024-06-03T23:00:00Z",
    "inSpan": 72,
    "missingInSpan": 0,
    "offGridInSpan": 0,
    "firstMonth": 72,
    "sealedFiles": 0,
    "sealedRows": 0,
    "afterEndRows": 0,
    "duplicateRows": 0,
    "conflicts": 0,
    "droppedRows": 0,
}
# BTCUSDT, funding. Rows: 11 (12 lines less the dropped one). Settlement hours: 05-31 16:00, 06-01 00:00, 08:00,
# 16:00, 06-02 00:00, 16:00, 06-03 00:00, 08:00, 16:00, 06-04 00:00, 08:00. In the span (from 06-01 00:00 to 06-04
# 00:00 both included): 9. First month (from 06-01 00:00 up to 31 days later): 10. Largest step in the span: 06-02
# 00:00 to 06-02 16:00 (the 08:00 settlement was dropped) = 16 hours = 57,600,000 ms, the others are 8 hours.
BTC_FUNDING = {
    "rows": 11,
    "firstTime": "2024-05-31T16:00:00Z",
    "lastTime": "2024-06-04T08:00:00Z",
    "inSpan": 9,
    "firstMonth": 10,
    "maxStepMsInSpan": 57_600_000,
    "sealedFiles": 1,
    "sealedRows": 0,
    "afterEndRows": 0,
    "duplicateRows": 0,
    "droppedRows": 1,
}
# ETHUSDT, funding: the ten settlements 06-01 00:00 to 06-04 00:00 in steps of 8 hours (28,800,000 ms).
ETH_FUNDING = {
    "rows": 10,
    "firstTime": "2024-06-01T00:00:00Z",
    "lastTime": "2024-06-04T00:00:00Z",
    "inSpan": 10,
    "firstMonth": 10,
    "maxStepMsInSpan": 28_800_000,
    "sealedFiles": 0,
    "sealedRows": 0,
    "afterEndRows": 0,
    "duplicateRows": 0,
    "droppedRows": 0,
}


def test_12_every_count_of_the_first_coin_equals_its_hand_value(counted: Counted) -> None:
    entry = counted.doc["perCoin"][BTC]
    assert set(entry) == {"metrics", "hours", "funding"}
    assert entry["metrics"] == BTC_METRICS
    assert entry["hours"] == BTC_HOURS
    assert entry["funding"] == BTC_FUNDING


def test_12_the_second_coin_is_full_and_clean(counted: Counted) -> None:
    entry = counted.doc["perCoin"][ETH]
    assert entry["metrics"] == ETH_METRICS
    assert entry["hours"] == ETH_HOURS
    assert entry["funding"] == ETH_FUNDING


def test_12_the_document_names_the_span_the_coins_and_the_marking(counted: Counted) -> None:
    doc = counted.doc
    assert set(doc) == {"coins", "lockedEntriesRemoved", "marking", "perCoin", "pulls", "schema", "sources", "span"}
    assert doc["schema"] == "pz1-readings-1"
    assert doc["marking"] == MARKING
    assert doc["coins"] == [BTC, ETH]
    assert doc["lockedEntriesRemoved"] == 0
    assert doc["span"] == {
        "firstOpen": "2024-06-01T00:00:00Z",
        "lastClose": "2024-06-04T00:00:00Z",
        "lengthMs": 14_400_000,
        "bars": 18,
    }


def test_12_the_fingerprints_and_the_hashes_of_the_two_sources_are_those_of_the_files(counted: Counted) -> None:
    assert set(counted.doc["pulls"]) == set(DATASETS)
    for dataset in DATASETS:
        folder = counted.paths[dataset]
        assert counted.doc["pulls"][dataset] == {
            "manifestSha256": sha256_of(folder / "manifest.jsonl"),
            "sumsSha256": sha256_of(folder / "SHA256SUMS"),
        }
    assert counted.paths["um-metrics"].name == "metrics-pull"
    assert counted.doc["sources"] == {
        "pz1_reading.py": sha256_of(Path(pz1_reading.__file__)),
        "checks/pz1_readings.py": sha256_of(Path(check.__file__)),
    }


def cells_of(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def pooled_cells(blocks: Sequence[Mapping[str, Any]]) -> list[str]:
    """The pooled row by the rule of build brief 58a: sums, the largest value for the two maxima, empty time columns."""
    cells = ["pooled"]
    for key in blocks[0]:
        values = [block[key] for block in blocks]
        if isinstance(values[0], str):
            cells.append("")
        elif key in ("longestRunWithoutReading", "maxStepMsInSpan"):
            cells.append(str(max(values)))
        else:
            cells.append(str(sum(values)))
    return cells


BLOCK_ORDER = ("metrics", "hours", "funding")
FIRST_COIN = (BTC_METRICS, BTC_HOURS, BTC_FUNDING)
SECOND_COIN = (ETH_METRICS, ETH_HOURS, ETH_FUNDING)


def test_12_the_markdown_has_a_table_per_block_with_a_row_per_coin_and_the_pooled_row(counted: Counted) -> None:
    lines = counted.markdown.splitlines()
    assert lines[0] == MARKING
    headers = [cells_of(line) for line in lines if line.startswith("| coin |")]
    pooled = [cells_of(line) for line in lines if line.startswith("| pooled |")]
    firsts = [cells_of(line) for line in lines if line.startswith(f"| {BTC} |")]
    seconds = [cells_of(line) for line in lines if line.startswith(f"| {ETH} |")]
    assert len(headers) == len(pooled) == len(firsts) == len(seconds) == 3
    for index, (block, first, second) in enumerate(zip(BLOCK_ORDER, FIRST_COIN, SECOND_COIN, strict=True)):
        assert headers[index] == ["coin", *first], block
        assert pooled[index] == pooled_cells((first, second)), block
        assert firsts[index] == [BTC, *(str(value) for value in first.values())], block
        assert seconds[index] == [ETH, *(str(value) for value in second.values())], block
    metrics, hours, funding = (dict(zip(headers[i], pooled[i], strict=True)) for i in range(3))
    # pooled cells by hand. Metrics: rows 821 + 864, rows in the span 817 + 864, bars 18 + 18, with a reading 15 + 18,
    # last row at the close 17 + 18, the longest run is the larger of 1 and 0. Hours: rows 74 + 72, missing 2 + 0,
    # first month 73 + 72, dropped 1 + 0. Funding: rows 11 + 10, in the span 9 + 10, the largest step is the larger of
    # 16 h and 8 h in ms. The time columns are empty.
    assert (metrics["rows"], metrics["rowsInSpan"], metrics["bars"], metrics["barsWithReading"]) == (
        "1685",
        "1681",
        "36",
        "33",
    )
    assert (metrics["barsLastRowAtClose"], metrics["longestRunWithoutReading"]) == ("35", "1")
    assert (hours["rows"], hours["missingInSpan"], hours["firstMonth"], hours["droppedRows"]) == (
        "146",
        "2",
        "145",
        "1",
    )
    assert (funding["rows"], funding["inSpan"], funding["maxStepMsInSpan"]) == ("21", "19", "57600000")
    for column in ("firstTime", "lastTime", "firstBarWithReading", "lastBarWithReading"):
        assert metrics[column] == ""
    assert hours["firstOpen"] == hours["lastOpen"] == funding["firstTime"] == funding["lastTime"] == ""


def test_12_the_log_has_one_line_per_step_with_a_time_the_seconds_and_the_peak_memory(counted: Counted) -> None:
    lines = counted.log.splitlines()
    assert all(LOG_LINE.fullmatch(line) for line in lines)
    # open-metrics, setup, fingerprints, grid, metrics-frames, 2 coins x (metrics, hours, funding) = 6, pooling, write,
    # done: 1 + 1 + 1 + 1 + 1 + 6 + 1 + 1 + 1 = 14
    assert len(lines) == 14
    assert lines[0].endswith("step open-metrics")
    assert lines[1].endswith("step setup")
    assert lines[-1].endswith("step done")
    steps = [line.split(" step ")[1] for line in lines]
    assert steps[5:11] == [
        f"metrics coin {BTC}",
        f"hours coin {BTC}",
        f"funding coin {BTC}",
        f"metrics coin {ETH}",
        f"hours coin {ETH}",
        f"funding coin {ETH}",
    ]


# ---- 13. no float and no value of the ratio ----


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


def test_13_the_json_holds_only_strings_and_whole_numbers_and_no_value_of_the_ratio_is_written(
    counted: Counted,
) -> None:
    kinds = {type(leaf) for leaf in leaves(counted.doc)}
    assert kinds <= {str, int}
    assert float not in kinds and bool not in kinds
    text = counted.json_text + counted.markdown + counted.log + counted.run.stdout + counted.run.stderr
    for ratio in RATIO_TEXTS:
        assert ratio not in text, ratio
    # the metrics files do hold those values, so the absence above is not an absent input
    metrics_pull = counted.paths["um-metrics"]
    held = ""
    for path in sorted((metrics_pull / "zips").rglob("*.zip")):
        if path.name.endswith("2025-01-01.zip"):
            continue
        with zipfile.ZipFile(path) as archive:
            held += archive.read(archive.namelist()[0]).decode("utf-8")
    assert all(ratio in held for ratio in (VALUE_BTC, VALUE_ETH, VALUE_EARLY))
    assert VALUE_CONFLICT not in held
    # no number with a decimal point in the markdown or the log
    assert re.search(r"\d+\.\d+", counted.markdown) is None
    assert re.search(r"\d+\.\d+", counted.log) is None


# ---- 14. the seal ----


class SpyZip(zipfile.ZipFile):
    recorded: list[str] = []

    def __init__(self, file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> None:
        if mode == "r" and isinstance(file, str | os.PathLike):
            SpyZip.recorded.append(os.fsdecode(file))
        super().__init__(file, mode, *args, **kwargs)


def run_spied(argv: Sequence[str], monkeypatch: pytest.MonkeyPatch) -> tuple[Run, list[str]]:
    """A run with every path given to `open` and to `zipfile.ZipFile` recorded. The spies are removed after the run."""
    recorded: list[str] = []
    SpyZip.recorded = recorded
    real_open = builtins.open

    def spy_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(file, str | bytes | os.PathLike):
            recorded.append(os.fsdecode(file))
        return real_open(file, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(zipfile, "ZipFile", SpyZip)
        mp.setattr(builtins, "open", spy_open)
        mp.setattr(io, "open", spy_open)
        run = run_main(argv)
    return run, recorded


def test_14_no_path_of_a_sealed_period_reaches_a_reader(
    world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for dataset, name in (
        ("um-metrics", "BTCUSDT-2025-01-01.zip"),
        ("um-1h", "BTCUSDT-2025-01.zip"),
        ("um-funding", "BTCUSDT-2025-01.zip"),
    ):
        garbage = sorted((world[dataset] / "zips").rglob(name))
        assert len(garbage) == 1 and garbage[0].read_bytes() == GARBAGE
        assert "2025-01" in (world[dataset] / "manifest.jsonl").read_text(encoding="utf-8")
    apply_patches(monkeypatch)
    out = tmp_path / "out"
    out.mkdir()  # an empty folder is accepted
    run, recorded = run_spied(argv_of(world, out), monkeypatch)
    assert run.code == 0, run.stderr
    # the spies saw the reads of the unsealed files, so a missing sealed path is not a missing spy
    names = {Path(p).name for p in recorded}
    assert {f"{BTC}-2024-06.zip", f"{ETH}-2024-06.zip", f"{BTC}-2024-06-02.zip"} <= names
    assert [p for p in recorded if SEALED_NAME.search(Path(p).name)] == []
    doc = json.loads((out / OUTPUT_NAMES[0]).read_text(encoding="utf-8"))
    # the metrics file of 2025-01-01 and the 2025-01 files of the kline and funding pulls are counted, never opened
    assert doc["perCoin"][BTC]["metrics"]["sealedFiles"] == 1
    assert doc["perCoin"][BTC]["hours"]["sealedFiles"] == 1
    assert doc["perCoin"][BTC]["funding"]["sealedFiles"] == 1
    assert doc["perCoin"][ETH]["metrics"]["sealedFiles"] == 0
    assert doc["perCoin"][ETH]["hours"]["sealedFiles"] == 0
    assert doc["perCoin"][ETH]["funding"]["sealedFiles"] == 0
    assert stat.S_IMODE(out.stat().st_mode) == 0o700


# ---- 15. the locked entries ----


def test_15_a_locked_metrics_entry_is_never_opened_and_is_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locked = "AERGOUSDT"
    assert (locked, "2024-12-31") in c1m_carry_positioning.LOCKED_METRICS_FILES
    paths = build_world(tmp_path / "world", first=locked, extra={"um-metrics": [(locked, "2024-12-31", GARBAGE)]})
    assert "2024-12-31" in (paths["um-metrics"] / "manifest.jsonl").read_text(encoding="utf-8")
    apply_patches(monkeypatch, coins=(locked, ETH))
    out = tmp_path / "out"
    run, recorded = run_spied(argv_of(paths, out), monkeypatch)
    # the file is not a zip file, so a read of it would fail the step and the run
    assert run.code == 0, run.stderr
    assert [p for p in recorded if Path(p).name == f"{locked}-2024-12-31.zip"] == []
    assert any(Path(p).name == f"{locked}-2024-06-02.zip" for p in recorded)
    doc = json.loads((out / OUTPUT_NAMES[0]).read_text(encoding="utf-8"))
    assert doc["lockedEntriesRemoved"] == 1
    assert doc["coins"] == [locked, ETH]
    assert doc["perCoin"][locked]["metrics"]["rows"] == BTC_METRICS["rows"]


# ---- 16. refusals and failures ----


def assert_no_output(out: Path) -> None:
    for name in OUTPUT_NAMES:
        assert not (out / name).exists(), name


@pytest.mark.parametrize("option", DATASETS)
def test_16_a_pull_of_another_dataset_is_refused(
    world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, option: str
) -> None:
    apply_patches(monkeypatch)
    paths = dict(world)
    paths[option] = world["um-1h"] if option != "um-1h" else world["um-funding"]
    out = tmp_path / "out"
    run = run_main(argv_of(paths, out))
    assert run.code == 2
    assert run.stderr.startswith("bad input:")
    assert f"--{option}" in run.stderr and "another dataset" in run.stderr
    assert str(tmp_path) not in run.stderr
    assert not out.exists()


def test_16_an_out_folder_that_is_not_empty_is_refused_and_left_as_it_was(
    world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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


@pytest.mark.parametrize("dataset", DATASETS)
def test_16_a_manifest_period_at_or_after_the_end_of_history_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dataset: str
) -> None:
    apply_patches(monkeypatch)
    # 2026-11 starts exactly at the end of the sandbox's history, so it is not dropped by name as sealed
    paths = build_world(tmp_path / "world", extra={dataset: [(BTC, "2026-11", GARBAGE)]})
    out = tmp_path / "out"
    run, recorded = run_spied(argv_of(paths, out), monkeypatch)
    assert run.code == 2
    assert run.stderr.startswith("bad input:")
    assert f"--{dataset}" in run.stderr and "end of the sandbox's history" in run.stderr
    assert "2026-11" not in run.stderr and str(tmp_path) not in run.stderr
    assert [p for p in recorded if p.endswith(".zip")] == []
    assert not out.exists()


def failed_run(
    paths: Mapping[str, Path], out: Path, monkeypatch: pytest.MonkeyPatch, coins: tuple[str, ...] = (BTC, ETH)
) -> tuple[Run, str, re.Match[str]]:
    apply_patches(monkeypatch, coins=coins)
    run = run_main(argv_of(paths, out))
    assert run.code == 2
    # only the log is written, and it ends with the failure line, which is also what is printed on stderr
    assert sorted(p.name for p in out.iterdir()) == [OUTPUT_NAMES[2]]
    log = (out / OUTPUT_NAMES[2]).read_text(encoding="utf-8")
    last = log.splitlines()[-1]
    assert run.stderr.strip() == last
    match = FAILED_LINE.fullmatch(last)
    assert match is not None, last
    assert WHERE_PATTERN.fullmatch(match.group(4)) is not None
    assert all(LOG_LINE.fullmatch(line) for line in log.splitlines()[:-1])
    assert not (out / OUTPUT_NAMES[0]).exists() and not (out / OUTPUT_NAMES[1]).exists()
    return run, log, match


def test_16_a_coin_missing_from_one_pull_fails_its_step_and_writes_the_log_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = build_world(tmp_path / "world", without=frozenset({("um-1h", ETH)}))
    out = tmp_path / "out"
    run, log, match = failed_run(paths, out, monkeypatch)
    assert (match.group(1), match.group(2), match.group(3)) == ("hours", ETH, "KeyError")
    # open-metrics, setup, fingerprints, grid, metrics-frames, then the first coin ran its three steps and the second
    # coin its metrics step, and the failure line follows: 5 + 4 + 1 = 10 lines
    lines = log.splitlines()
    assert len(lines) == 10
    assert [line.split(" step ")[1] for line in lines[5:9]] == [
        f"metrics coin {BTC}",
        f"hours coin {BTC}",
        f"funding coin {BTC}",
        f"metrics coin {ETH}",
    ]
    assert lines[9].startswith(f"failed: step hours coin {ETH} (KeyError at ")
    assert str(tmp_path) not in log + run.stderr


def test_16_a_conflicting_metrics_row_fails_the_run_with_no_value_and_no_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = build_world(tmp_path / "world", conflict=True)
    out = tmp_path / "out"
    run, log, match = failed_run(paths, out, monkeypatch)
    # the reader raises on the duplicate row that holds two different values, as ReaderError
    assert (match.group(1), match.group(2), match.group(3)) == ("metrics", BTC, "ReaderError")
    for text in (log, run.stderr, run.stdout):
        for ratio in RATIO_TEXTS:
            assert ratio not in text
        assert str(tmp_path) not in text
        assert ".zip" not in text and "conflicting" not in text


def test_16_a_row_at_the_end_of_exploration_fails_the_step_as_a_second_guard(
    world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    frame = pd.DataFrame(
        {
            "time": np.array([sandbox.EXPLORE_END_MS], dtype=np.int64),
            pz1_reading.COLUMN: np.array([1.5], dtype=np.float64),
        }
    )

    def yields_a_late_row(_pull: Any) -> tuple[Mapping[str, pd.DataFrame], int]:
        return {BTC: frame, ETH: frame}, 0

    monkeypatch.setattr(c1m_carry_positioning, "read_metrics_frames", yields_a_late_row)
    out = tmp_path / "out"
    run, log, match = failed_run(world, out, monkeypatch)
    assert (match.group(1), match.group(2), match.group(3)) == ("metrics", BTC, "SealedRowFound")
    assert "1.5" not in log + run.stderr


# ---- 17. the success message and the three files ----


def test_17_the_success_message_names_the_files_and_their_hashes_and_prints_no_count(counted: Counted) -> None:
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
        # nothing else on the line: no count
        assert not re.search(r"\d", line.replace(str(path), "").replace(match.group(2), "").replace("sha256", ""))
        assert stat.S_IMODE(path.stat().st_mode) == 0o444
    assert stat.S_IMODE(counted.out.stat().st_mode) == 0o700
    assert sorted(p.name for p in counted.out.iterdir()) == sorted(OUTPUT_NAMES)


def test_17_a_second_run_into_the_same_folder_is_refused(counted: Counted, monkeypatch: pytest.MonkeyPatch) -> None:
    apply_patches(monkeypatch)
    before = {name: sha256_of(counted.out / name) for name in OUTPUT_NAMES}
    run = run_main(argv_of(counted.paths, counted.out))
    assert run.code == 2
    assert run.stderr.startswith("bad input:")
    assert {name: sha256_of(counted.out / name) for name in OUTPUT_NAMES} == before


class CountingFrames(Mapping[str, pd.DataFrame]):
    """A mapping that records each symbol asked for, around the one that `read_metrics_frames` returns."""

    def __init__(self, inner: Mapping[str, pd.DataFrame]) -> None:
        self.inner = inner
        self.taken: list[str] = []

    def __getitem__(self, symbol: str) -> pd.DataFrame:
        self.taken.append(symbol)
        return self.inner[symbol]

    def __iter__(self) -> Iterator[str]:
        return iter(self.inner)

    def __len__(self) -> int:
        return len(self.inner)


def test_17_the_frame_of_a_coin_is_taken_once_per_coin_and_the_reader_is_called_once(
    world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = c1m_carry_positioning.read_metrics_frames
    wrappers: list[CountingFrames] = []

    def wrapped(pull: Any) -> tuple[Mapping[str, pd.DataFrame], int]:
        frames, removed = real(pull)
        wrappers.append(CountingFrames(frames))
        return wrappers[-1], removed

    monkeypatch.setattr(c1m_carry_positioning, "read_metrics_frames", wrapped)
    apply_patches(monkeypatch)
    run = run_main(argv_of(world, tmp_path / "out"))
    assert run.code == 0, run.stderr
    assert len(wrappers) == 1
    assert wrappers[0].taken == [BTC, ETH]


# ---- 18. the source of the module, and the seeds of the four files ----

CHECK_SOURCE = Path(check.__file__)
READING_SOURCE = Path(pz1_reading.__file__)
TEST_FILES = (Path(__file__), Path(__file__).with_name("test_sandbox_pz1_reading.py"))


def name_of(node: ast.expr) -> str:
    return node.id if isinstance(node, ast.Name) else getattr(node, "attr", "")


def test_18_the_check_source_reads_through_the_one_reader_and_lists_no_folder() -> None:
    tree = ast.parse(CHECK_SOURCE.read_text(encoding="utf-8"))
    calls = [name_of(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)]
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    names |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert "read_metrics_frames" in calls
    assert not names & {"load_metrics", "read_metrics_file", "COLUMN", "default_rng", "random"}
    assert not set(calls) & {"listdir", "iterdir", "glob", "rglob", "walk"}
    scandir_calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call) and name_of(node.func) == "scandir"]
    assert len(scandir_calls) == 1
    function = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_is_empty_folder")
    assert scandir_calls[0] in list(ast.walk(function))


def test_18_the_check_source_holds_no_folder_name_no_column_name_and_no_forbidden_import() -> None:
    tree = ast.parse(CHECK_SOURCE.read_text(encoding="utf-8"))
    strings = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    assert strings
    assert not [s for s in strings if "globalAccountRatio" in s]
    for forbidden in ("t30-", "/root", "/opt", "/home"):
        assert not [s for s in strings if forbidden in s], forbidden
    imported: list[tuple[str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [(alias.name, "") for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported += [(node.module or "", alias.name) for alias in node.names]
    assert not [i for i in imported if "ab1_stage0" in i[0] or i[1] == "ab1_stage0"]
    assert not [i for i in imported if i[0] == "sandbox.pz1_reading"]
    assert not [i for i in imported if i[1] in ("FIRST_OPEN_MS", "END_MS", "grid")]
    assert ("sandbox", "pz1_reading") in imported
    assert MARKING in (ast.get_docstring(tree) or "")


def test_18_neither_source_module_holds_a_generator() -> None:
    for source in (CHECK_SOURCE, READING_SOURCE):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {
            n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
        }
        assert not names & {"default_rng", "random", "RandomState", "Generator", "SeedSequence"}, source.name


def test_18_every_seed_of_the_two_test_files_is_in_range_and_no_reserved_seed_stands_in_the_four_files() -> None:
    # the character class writes none of the six reserved seeds of PZ1, DR2 and DR1 as a number
    reserved = re.compile(r"202702[357][12]")
    for path in (*TEST_FILES, CHECK_SOURCE, READING_SOURCE):
        assert reserved.search(path.read_text(encoding="utf-8")) is None, path.name
    seen = 0
    for path in TEST_FILES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and name_of(node.func) == "default_rng":
                seen += 1
                assert len(node.args) == 1 and not node.keywords, path.name
                (seed,) = node.args
                assert isinstance(seed, ast.Constant) and type(seed.value) is int, path.name
                assert 46_000 <= seed.value <= 46_099, (path.name, seed.value)
    # the reading tests draw with 46,001 to 46,005, the command tests draw nothing
    assert seen == 5


# ---- gate 92 (rule A hunt): the edge of `firstMonth` ----


def test_12_first_month_counts_up_to_31_days_after_the_first_open_and_not_at_it() -> None:
    first = pz1_reading.FIRST_OPEN_MS
    month = 31 * 86_400_000
    hour = 3_600_000
    times = np.array([first - hour, first, first + month - hour, first + month], dtype=np.int64)
    hours = check.hours_block(pd.DataFrame({"openTime": times}))
    assert hours["firstMonth"] == 2
    funding = check.funding_block(pd.DataFrame({"time": times}))
    assert funding["firstMonth"] == 2
    assert funding["inSpan"] == 3


# ---- 59a. the column parameter (build brief 59a) ----

OTHER_COLUMN = "topTraderPositionRatio"
# The two literals below were computed by the research lead at HEAD 5985e26a, before the column parameter was added, on
# the unchanged `counted` run. They pin the default output. `sources` (the hashes of the two edited source files) and
# `pulls` (the hashes of the synthetic zips, which carry write times) cannot be pinned, so the JSON is hashed without
# those two keys and the markdown without the lines that hold a hash of the pulls.
DEFAULT_JSON_SHA256 = "8259eb2f44c004f047c9d73564d9f26ce233c270cdf6145fbe66b869dff1ca66"
DEFAULT_MARKDOWN_SHA256 = "f6bd06a389fde4aa892b3c81c9a1ada2c7a3da3fc12cfb160c9c5e4965f85ed5"
# The other ratio column of the first coin differs from the default column in these rows (a time: the text written).
# Bar k lasts from T0 + k * H4 (not included) to T0 + (k + 1) * H4 (included).
OTHER_OVERRIDES = {
    T0 + H4: "",  # last row of bar 0: not finite
    T0 + 3 * H4: "",  # last row of bar 2: not finite, bar 3 has no row, so bars 2 and 3 are a run of two
    T0 + H4 + 3 * M5: "",  # a row of bar 1 that is not its last: not finite, the bar keeps its reading
    T0 + 11 * H4: "-1",  # last row of bar 10: finite, not above zero
    T0 + 14 * H4: "0",  # last row of bar 13: finite, not above zero
}


def other_of(t_ms: int) -> str:
    return OTHER_OVERRIDES.get(t_ms, OTHER_DEFAULT)


def test_6_the_default_output_is_the_present_output(counted: Counted) -> None:
    doc = json.loads(counted.json_text)
    pull_hashes = [value for block in doc["pulls"].values() for value in block.values()]
    assert len(pull_hashes) == 6
    doc.pop("sources")
    doc.pop("pulls")
    assert hashlib.sha256(check._json_text(doc).encode("utf-8")).hexdigest() == DEFAULT_JSON_SHA256
    kept = [line for line in counted.markdown.split("\n") if not any(h in line for h in pull_hashes)]
    assert hashlib.sha256("\n".join(kept).encode("utf-8")).hexdigest() == DEFAULT_MARKDOWN_SHA256
    # the default adds no key and no line
    assert "column" not in counted.doc
    assert "Ratio column" not in counted.markdown


def test_7_the_default_column_given_explicitly_writes_the_same_json_and_markdown(
    counted: Counted, world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The module's `world` is used again, so that the fingerprints and the hashes of the sources equal those of the
    # `counted` run and the whole files can be compared.
    apply_patches(monkeypatch)
    out = tmp_path / "explicit"
    run = run_main([*argv_of(world, out), "--column", "globalAccountRatio"])
    assert run.code == 0, run.stderr
    assert (out / OUTPUT_NAMES[0]).read_bytes() == counted.json_text.encode("utf-8")
    assert (out / OUTPUT_NAMES[1]).read_bytes() == counted.markdown.encode("utf-8")


def test_8_the_other_column_is_counted_and_named_and_nothing_else_moves(
    counted: Counted, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = build_world(tmp_path / "world", other_of=other_of)
    apply_patches(monkeypatch)
    out = tmp_path / "other"
    run = run_main([*argv_of(paths, out), "--column", OTHER_COLUMN])
    assert run.code == 0, run.stderr
    doc = json.loads((out / OUTPUT_NAMES[0]).read_text(encoding="utf-8"))
    markdown = (out / OUTPUT_NAMES[1]).read_text(encoding="utf-8")
    assert doc["column"] == OTHER_COLUMN
    assert set(doc) == {*counted.doc, "column"}
    lines = markdown.split("\n")
    marked = next(i for i, line in enumerate(lines) if line.startswith("Locked metrics entries removed"))
    assert lines[marked + 1] == f"Ratio column: {OTHER_COLUMN}."
    assert sum(line.startswith("Ratio column") for line in lines) == 1
    # By hand, the first coin, other column. Rows in the span 817 as before. Not finite: the three empty values (the
    # last rows of bars 0 and 2 and the middle row of bar 1) = 3. Not above zero: the -1 of bar 10 and the 0 of bar 13
    # = 2. Valid 817 - 5 = 812. The empty value of bar 5 and the 0 of bar 8 of the default column are 2.5 here. Bars:
    # no row 1 (bar 3), last row not valid 4 (bars 0, 2, 10, 13), with a reading 18 - 1 - 4 = 13, each of the four has
    # valid rows before it: earlier valid 4. Bar 0 has no reading, so the first reading is bar 1 (06-01 04:00). The
    # last is bar 17.
    # Bars 2 and 3 are a run of two. Rows, bars with a row, at the close and full bars do not depend on a value.
    expected = {
        **BTC_METRICS,
        "rowsValid": 812,
        "rowsNotFinite": 3,
        "rowsNotPositive": 2,
        "barsWithReading": 13,
        "barsLastRowInvalid": 4,
        "barsEarlierRowValid": 4,
        "firstBarWithReading": "2024-06-01T04:00:00Z",
        "longestRunWithoutReading": 2,
    }
    assert doc["perCoin"][BTC]["metrics"] == expected
    assert doc["perCoin"][BTC]["metrics"] != counted.doc["perCoin"][BTC]["metrics"]
    # the second coin holds 2.5 in every row of the other column, so its counts are those of a full clean coin
    assert doc["perCoin"][ETH]["metrics"] == ETH_METRICS
    for coin in (BTC, ETH):
        assert doc["perCoin"][coin]["hours"] == counted.doc["perCoin"][coin]["hours"]
        assert doc["perCoin"][coin]["funding"] == counted.doc["perCoin"][coin]["funding"]
    # test 13 holds: no value of either ratio is written
    text = json.dumps(doc) + markdown + (out / OUTPUT_NAMES[2]).read_text(encoding="utf-8")
    for ratio in (*RATIO_TEXTS, OTHER_DEFAULT):
        assert ratio not in text, ratio
    assert re.search(r"\d+\.\d+", markdown) is None


def test_9_a_column_outside_the_two_exits_2_at_parsing_and_writes_nothing(
    world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    apply_patches(monkeypatch)
    out = tmp_path / "refused"
    with pytest.raises(SystemExit) as info:
        run_main([*argv_of(world, out), "--column", "openInterest"])
    assert info.value.code == 2
    assert not out.exists()
