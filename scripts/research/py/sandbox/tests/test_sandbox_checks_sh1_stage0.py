"""Tests for sandbox.checks.sh1_stage0: the SH1 Stage 0 count and rule commands (build brief 56, draft 3).

SANDBOX, exploration, no claim. Every tree here is synthetic and lives under `tmp_path`. No real pull, export or data
folder is read. Seeds: 45,000 to 45,005 only (`SEED_VOLUMES` plus the index of the coin), through
`numpy.random.default_rng`, for the volumes of the 5-minute bars, written as exact decimal text with three decimals.
Prices are not drawn, they follow a fixed pattern so that every count below is worked by hand.

The synthetic world. Hour h starts at START_MS + h hours, START_MS is 2024-12-01 00:00 UTC. A coin has twelve 5-minute
bars an hour (j = 0 to 11), each with open and close 100, high 100.5 (101 at j = 3), low 99.5 (99 at j = 7) and a
volume of the form 0.xyz. Its 1h bar has open and close 100, high 101, low 99 and the exact decimal sum of the twelve
volumes, so every hour reproduces its 1h bar unless a plan breaks that. Every pull also lists a December file and a
2025-01 file written as garbage that is not a zip file, for every coin. The export holds the 1h rows of the pull (as
floats), except where a plan changes a row so that it differs from the pull. The folders are named differently from
their datasets.

A plan (`HourPlan`) changes one hour: bars dropped (`drop`), written flat with zero volume (`flat`) or torn (`torn`:
high 99.9 under the open and the close, which `t1_bars.bad_range_mask` refuses), another 1h high, low or volume, no 1h
row, a flat 1h row, one row off the 5-minute grid (7 minutes into the hour), and what the export row looks like.
"""

from __future__ import annotations

import ast
import builtins
import contextlib
import gzip
import hashlib
import io
import json
import os
import re
import stat
import zipfile
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal, Inexact
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from r4 import data as r4_data
from sandbox import EXPLORE_END_MS, HISTORY_END, pulls
from sandbox.checks import sh1_stage0 as sh1
from sandbox.checks import xs2_flow_coverage as xs2

STEP_MS = 300_000
HOUR_MS = 3_600_000
DAY_MS = 86_400_000
START_MS = int(datetime(2024, 12, 1, tzinfo=UTC).timestamp()) * 1000
BTC = "BTCUSDT"
ETH = "ETHUSDT"
SOL = "SOLUSDT"
XRP = "XRPUSDT"
SEED_VOLUMES = 45_000
GARBAGE = b"this is not a zip file"
KLINE_HEADER = ",".join(xs2.EXPECTED_KLINE_HEADER)
FUNDING_HEADER = "calc_time,funding_interval_hours,last_funding_rate"
MARKING = "SANDBOX, exploration, no claim"
SEALED_NAME = re.compile(r"20(2[5-9]|[3-9]\d)-\d\d")
REAL_DEFECT_SHA256 = "2907a998149bd334a1c010dd1960db7120cd267c112bb2d570fe6a4f05426d1f"
DATASETS = ("um-5m", "um-1h", "um-funding")


def T(hour: int, j: int = 0) -> int:
    """The open time of 5-minute bar j of hour `hour`."""
    return START_MS + hour * HOUR_MS + j * STEP_MS


def fmt(value: Decimal) -> str:
    return format(value, "f")


def iso(ms: int) -> str:
    return datetime.fromtimestamp(ms // 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- builders of the synthetic world ----


@dataclass(frozen=True)
class Bar:
    t: int
    o: str = "100"
    h: str = "100.5"
    lo: str = "99.5"
    c: str = "100"
    v: str = "1"


def kline_line(bar: Bar, step_ms: int, fields: int = 12) -> str:
    """An archive kline row. Field 9 is half the volume and field 10 is field 9 times 100 (the quote volume is the
    volume times 100), so XS2's ratio is 1. `fields` below 12 leaves the last fields off."""
    volume = Decimal(bar.v)
    taker = volume / 2
    values = [
        str(bar.t),
        bar.o,
        bar.h,
        bar.lo,
        bar.c,
        bar.v,
        str(bar.t + step_ms - 1),
        fmt(volume * 100),
        "10",
        fmt(taker),
        fmt(taker * 100),
        "0",
    ]
    return ",".join(values[:fields])


def cut_line(step_ms: int) -> str:
    """A row that opens at the end of exploration, with a valid close time and non-numeric text in the other fields."""
    return f"{EXPLORE_END_MS},x,x,x,x,x,{EXPLORE_END_MS + step_ms - 1},x,x,x,x,x"


@dataclass(frozen=True)
class HourPlan:
    drop: tuple[int, ...] = ()
    flat: tuple[int, ...] = ()
    torn: tuple[int, ...] = ()
    volumes: tuple[str, ...] | None = None
    no_hour_bar: bool = False
    hour_high: str | None = None
    hour_low: str | None = None
    volume_nudge: str | None = None
    hour_flat: bool = False
    off_grid_row: bool = False
    export_volume_scale: int | None = None
    export_edit: tuple[tuple[str, str], ...] = ()
    export_from_designed: bool = False


@dataclass
class CoinPlan:
    symbol: str
    index: int = 0
    first_hour: int = 0
    hours: int = 48
    plans: dict[int, HourPlan] = field(default_factory=dict)
    daily_dup: tuple[int, int, str] | None = None
    funding: tuple[int, ...] | None = None
    extra_5m: tuple[str, ...] = ()
    extra_1h: tuple[str, ...] = ()
    second_header_1h: bool = False


@dataclass
class HourRows:
    written: list[Bar]
    off_grid: list[Bar]
    pull_row: Bar | None
    export_row: Bar | None


def build_hour(hour: int, plan: HourPlan, volumes: Sequence[str]) -> HourRows:
    base = START_MS + hour * HOUR_MS
    chosen = plan.volumes or tuple(volumes)
    designed_bars: list[Bar] = []
    for j in range(12):
        t = base + j * STEP_MS
        high = "101" if j == 3 else "100.5"
        low = "99" if j == 7 else "99.5"
        if j in plan.flat:
            designed_bars.append(Bar(t, "100", "100", "100", "100", "0"))
        elif j in plan.torn:
            designed_bars.append(Bar(t, "100", "99.9", low, "100", chosen[j]))
        else:
            designed_bars.append(Bar(t, "100", high, low, "100", chosen[j]))
    written = [bar for j, bar in enumerate(designed_bars) if j not in plan.drop]
    total = sum((Decimal(bar.v) for bar in designed_bars), Decimal(0))
    designed = Bar(
        base,
        "100",
        fmt(max(Decimal(bar.h) for bar in designed_bars)),
        fmt(min(Decimal(bar.lo) for bar in designed_bars)),
        "100",
        fmt(total),
    )
    pull_row: Bar | None
    if plan.no_hour_bar:
        pull_row = None
    elif plan.hour_flat:
        pull_row = Bar(base, "100", "100", "100", "100", "0")
    else:
        volume = designed.v if plan.volume_nudge is None else fmt(total + Decimal(plan.volume_nudge))
        pull_row = Bar(base, "100", plan.hour_high or designed.h, plan.hour_low or designed.lo, "100", volume)
    export_row: Bar | None = None
    if pull_row is not None:
        export_row = designed if plan.export_from_designed else pull_row
        edits = dict(plan.export_edit)
        if plan.export_volume_scale is not None:
            edits["v"] = fmt(Decimal(export_row.v) * plan.export_volume_scale)
        if edits:
            export_row = replace(export_row, **edits)
    off_grid = [Bar(base + 420_000)] if plan.off_grid_row else []
    return HourRows(written, off_grid, pull_row, export_row)


@dataclass
class Made:
    text_5m: str
    text_1h: str
    text_funding: str
    daily_text: str | None
    export_rows: list[Bar]


def render_coin(coin: CoinPlan) -> Made:
    rng = np.random.default_rng(SEED_VOLUMES + coin.index)
    lines_5m: list[str] = []
    lines_1h: list[str] = []
    export_rows: list[Bar] = []
    for hour in range(coin.first_hour, coin.first_hour + coin.hours):
        volumes = [fmt(Decimal(int(n)).scaleb(-3)) for n in rng.integers(1, 500, size=12)]
        rows = build_hour(hour, coin.plans.get(hour, HourPlan()), volumes)
        lines_5m += [kline_line(bar, STEP_MS) for bar in rows.written + rows.off_grid]
        if rows.pull_row is not None:
            lines_1h.append(kline_line(rows.pull_row, HOUR_MS))
        if rows.export_row is not None:
            export_rows.append(rows.export_row)
    lines_5m += coin.extra_5m
    lines_1h += coin.extra_1h
    if coin.second_header_1h:
        lines_1h.append(KLINE_HEADER)
    times = coin.funding if coin.funding is not None else (START_MS + (coin.first_hour + 2) * HOUR_MS,)
    funding = "\n".join([FUNDING_HEADER, *(f"{t},8,0.0001" for t in times)]) + "\n"
    daily = None
    if coin.daily_dup is not None:
        hour, j, high = coin.daily_dup
        daily = kline_line(Bar(T(hour, j), h=high, v="1"), STEP_MS) + "\n"
    return Made(
        "\n".join([KLINE_HEADER, *lines_5m]) + "\n",
        "\n".join([KLINE_HEADER, *lines_1h]) + "\n",
        funding,
        daily,
        export_rows,
    )


@dataclass
class PullFile:
    """One file of a synthetic pull: text is zipped, bytes are written as they are (the garbage of the seal test)."""

    symbol: str
    period: str
    text: str | bytes


def write_pull(directory: Path, dataset: str, files: Sequence[PullFile]) -> Path:
    """A pull folder: plan, manifest, sums and zips."""
    interval = dataset.split("-")[1]
    directory.mkdir(parents=True, exist_ok=True)
    symbols = sorted({f.symbol for f in files})
    plan = {"dataset": dataset, "historyEnd": HISTORY_END, "symbols": [{"symbol": s, "flags": []} for s in symbols]}
    manifest: list[dict[str, str]] = []
    sums: list[str] = []
    for f in files:
        kind = "daily" if len(f.period) == 10 else "monthly"
        key = f"data/futures/um/{kind}/klines/{f.symbol}/{interval}/{f.symbol}-{interval}-{f.period}.zip"
        path = directory.joinpath("zips", *key.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(f.text, bytes):
            path.write_bytes(f.text)
        else:
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(f"{f.symbol}-{interval}-{f.period}.csv", f.text)
        manifest.append({"key": key, "symbol": f.symbol, "period": f.period})
        sums.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  zips/{key}\n")
    (directory / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (directory / "manifest.jsonl").write_text("".join(json.dumps(m) + "\n" for m in manifest), encoding="utf-8")
    (directory / "SHA256SUMS").write_text("".join(sums), encoding="utf-8")
    return directory


def write_export(directory: Path, rows_by_symbol: dict[str, list[Bar]]) -> Path:
    """An export folder with `perp/<symbol>/1h.jsonl.gz` for each coin and a manifest that lists them."""
    directory.mkdir(parents=True, exist_ok=True)
    files: list[dict[str, str]] = []
    for symbol, rows in rows_by_symbol.items():
        relative = f"perp/{symbol}/1h.jsonl.gz"
        path = directory / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(path, "wt", encoding="utf-8") as handle:
            for bar in rows:
                record = {
                    "t": bar.t,
                    "o": float(bar.o),
                    "h": float(bar.h),
                    "l": float(bar.lo),
                    "c": float(bar.c),
                    "v": float(bar.v),
                    "qv": 0.0,
                    "n": 0,
                    "tbv": 0.0,
                }
                handle.write(json.dumps(record) + "\n")
        files.append({"path": relative, "sha256": r4_data.sha256_file(path)})
    manifest = {"datasetHash": r4_data.dataset_hash_of(files), "files": files}
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return directory


def build_world(
    root: Path,
    coins: Sequence[CoinPlan],
    *,
    extra: dict[str, list[PullFile]] | None = None,
    omit: dict[str, tuple[str, ...]] | None = None,
) -> dict[str, Path]:
    """The three pulls and the export. `omit` leaves a coin out of a dataset (or of the export), `extra` adds files."""
    extra = extra or {}
    omit = omit or {}
    files: dict[str, list[PullFile]] = {dataset: [] for dataset in DATASETS}
    export_rows: dict[str, list[Bar]] = {}
    for coin in coins:
        made = render_coin(coin)
        monthly = {"um-5m": made.text_5m, "um-1h": made.text_1h, "um-funding": made.text_funding}
        for dataset, text in monthly.items():
            if coin.symbol in omit.get(dataset, ()):
                continue
            files[dataset] += [PullFile(coin.symbol, "2024-12", text), PullFile(coin.symbol, "2025-01", GARBAGE)]
        if made.daily_text is not None and coin.symbol not in omit.get("um-5m", ()):
            files["um-5m"].append(PullFile(coin.symbol, "2024-12-01", made.daily_text))
        if coin.symbol not in omit.get("export", ()):
            export_rows[coin.symbol] = made.export_rows
    for dataset, items in extra.items():
        files[dataset] += items
    return {
        "um-5m": write_pull(root / "five-minute-pull", "um-5m", files["um-5m"]),
        "um-1h": write_pull(root / "hourly-pull", "um-1h", files["um-1h"]),
        "um-funding": write_pull(root / "rates-pull", "um-funding", files["um-funding"]),
        "export": write_export(root / "export-copy", export_rows),
    }


def write_defects(path: Path, rows: Sequence[tuple[str, int]]) -> str:
    data = ("symbol,hourOpenUtc\n" + "".join(f"{symbol},{iso(ms)}\n" for symbol, ms in rows)).encode("utf-8")
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def apply_patches(
    mp: pytest.MonkeyPatch, folder: Path, coins: Sequence[str], defects: Sequence[tuple[str, int]] = ()
) -> str:
    """The coin tuple, and the defect-hours file with its sha256 (both go through module constants)."""
    mp.setattr(sh1, "SIGNAL_COINS", tuple(coins))
    path = folder / "defects.csv"
    sha = write_defects(path, defects)
    mp.setattr(sh1, "DEFECT_HOURS_PATH", path)
    mp.setattr(sh1, "DEFECT_HOURS_SHA256", sha)
    return sha


# ---- running the command ----


@dataclass
class Run:
    code: int
    stdout: str
    stderr: str


def run_main(argv: Sequence[str]) -> Run:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = sh1.main(list(argv))
    return Run(code, out.getvalue(), err.getvalue())


def count_argv(paths: dict[str, Path], out: Path) -> list[str]:
    return [
        "count",
        "--um-5m",
        str(paths["um-5m"]),
        "--um-1h",
        str(paths["um-1h"]),
        "--um-funding",
        str(paths["um-funding"]),
        "--export",
        str(paths["export"]),
        "--out",
        str(out),
    ]


@dataclass
class Counted:
    paths: dict[str, Path]
    folder: Path
    out: Path
    run: Run
    defect_sha: str
    doc: dict[str, Any]
    missing: dict[str, Any]


def count_world(
    folder: Path,
    mp: pytest.MonkeyPatch,
    coins: Sequence[CoinPlan],
    defects: Sequence[tuple[str, int]] = (),
    *,
    coin_tuple: Sequence[str] | None = None,
    **world: Any,
) -> Counted:
    """Build a world under `folder`, patch the coins and the defect-hours file, run `count`, read what it wrote."""
    paths = build_world(folder / "world", coins, **world)
    sha = apply_patches(mp, folder, coin_tuple or [coin.symbol for coin in coins], defects)
    out = folder / "out"
    run = run_main(count_argv(paths, out))
    doc: dict[str, Any] = {}
    missing: dict[str, Any] = {}
    if run.code == 0:
        doc = json.loads((out / "stage0.json").read_text(encoding="utf-8"))
        missing = json.loads((out / "treated-missing.json").read_text(encoding="utf-8"))
    return Counted(paths, folder, out, run, sha, doc, missing)


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def small_coins() -> list[CoinPlan]:
    return [CoinPlan(BTC, 0, hours=3), CoinPlan(ETH, 1, hours=3)]


def leaves(value: Any, path: str = "") -> Iterator[tuple[str, Any]]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield from leaves(item, f"{path}/{key}")
    elif isinstance(value, list):
        for i, item in enumerate(value):
            yield from leaves(item, f"{path}/{i}")
    else:
        yield path, value


# ---- world A: two coins, two days, one thing wrong in each of several hours ----
# BTC (index 0): hour 3 has a daily file that repeats the bar j = 5 with another high (a duplicate and a conflict),
# hour 5 loses the bars j = 3 and 4, hour 12 has a flat zero-volume bar at j = 2, hour 15 has one row 7 minutes in (off
# the 5-minute grid), hour 20 has a torn bar at j = 6, hour 30 loses the bar j = 7, hour 40 has no 1h row. The export
# differs from the pull in volume at hours 8 and 9 (listed), and in close only at hour 10 (not a differing hour).
# ETH (index 1): nothing wrong, the export differs in high at hour 8 (listed).
BTC_PLANS = {
    5: HourPlan(drop=(3, 4)),
    8: HourPlan(export_volume_scale=2),
    9: HourPlan(export_volume_scale=2),
    10: HourPlan(export_edit=(("c", "100.4"),)),
    12: HourPlan(flat=(2,)),
    15: HourPlan(off_grid_row=True),
    20: HourPlan(torn=(6,)),
    30: HourPlan(drop=(7,)),
    40: HourPlan(no_hour_bar=True),
}
ETH_PLANS = {8: HourPlan(export_edit=(("h", "105"),))}
DEFECTS_A = [(BTC, T(8)), (BTC, T(9)), (ETH, T(8))]


def world_a() -> list[CoinPlan]:
    return [
        CoinPlan(BTC, 0, plans=dict(BTC_PLANS), daily_dup=(3, 5, "100.7")),
        CoinPlan(ETH, 1, plans=dict(ETH_PLANS)),
    ]


@pytest.fixture(scope="module")
def counted_a(tmp_path_factory: pytest.TempPathFactory) -> Counted:
    folder = tmp_path_factory.mktemp("sh1-stage0-world-a")
    with pytest.MonkeyPatch.context() as mp:
        counted = count_world(folder, mp, world_a(), DEFECTS_A)
    assert counted.run.code == 0, counted.run.stderr
    return counted


# ---- 1. the bar counts of item 1, the files of each pull, the fingerprints ----


def test_1_bar_counts_of_item_1_equal_hand_counts(counted_a: Counted) -> None:
    doc = counted_a.doc
    assert doc["schema"] == "sh1-stage0-1"
    assert doc["marking"] == MARKING
    assert doc["coins"] == [BTC, ETH]
    last = T(47, 11)
    # BTC: 48 * 12 = 576 bars, less the three dropped (hour 5: j 3 and 4, hour 30: j 7) = 573 on the grid, plus the one
    # row off the grid (hour 15) = 574 rows. The repeat of hour 3 j 5 in the daily file is a duplicate row (1) and a
    # conflict (1, the high differs), the monthly row wins, so it adds no row. Three steps are missing, on the days of
    # hours 5 and 30: days 0 and 1 = 2 days. One flat bar (hour 12), one bar refused by range (hour 20). One 2025-01
    # garbage file is dropped as sealed.
    assert doc["perCoin"][BTC]["bars"] == {
        "rows": 574,
        "missingSteps": 3,
        "missingDays": 2,
        "offGridRows": 1,
        "flatZeroVolume": 1,
        "rangeRefused": 1,
        "sealedFiles": 1,
        "sealedRows": 0,
        "afterEndRows": 0,
        "droppedRows": 0,
        "duplicateRows": 1,
        "conflicts": 1,
    }
    assert doc["perCoin"][ETH]["bars"] == {
        "rows": 576,
        "missingSteps": 0,
        "missingDays": 0,
        "offGridRows": 0,
        "flatZeroVolume": 0,
        "rangeRefused": 0,
        "sealedFiles": 1,
        "sealedRows": 0,
        "afterEndRows": 0,
        "droppedRows": 0,
        "duplicateRows": 0,
        "conflicts": 0,
    }
    # No bar of either coin is in the first or the last hour's R5 set, so the segment is the whole span (R7).
    for symbol in (BTC, ETH):
        assert doc["perCoin"][symbol]["segment"] == {
            "inPull": True,
            "firstOpen": START_MS,
            "lastOpen": last,
            "segmentFirstOpen": START_MS,
            "segmentLastOpen": last,
        }
    pooled = doc["pooled"]
    assert pooled["coinsInPull"] == 2
    assert pooled["bars"]["rows"] == 1150
    assert pooled["bars"]["missingSteps"] == 3
    assert pooled["bars"]["flatZeroVolume"] == 1
    assert pooled["bars"]["sealedFiles"] == 2


def test_1_files_of_each_pull_come_from_the_manifest(counted_a: Counted) -> None:
    plain = {"entries": 2, "distinctKeys": 2, "distinctPeriods": 2, "droppedSealed": 1}
    # BTC's um-5m manifest lists the December file, the 2025-01 file and the daily file: three entries, one dropped.
    three = {"entries": 3, "distinctKeys": 3, "distinctPeriods": 3, "droppedSealed": 1}
    assert counted_a.doc["perCoin"][BTC]["pullFiles"] == {"um-5m": three, "um-1h": plain, "um-funding": plain}
    assert counted_a.doc["perCoin"][ETH]["pullFiles"] == {"um-5m": plain, "um-1h": plain, "um-funding": plain}


def test_1_the_folders_are_not_named_like_their_datasets_and_the_fingerprints_are_hashes(counted_a: Counted) -> None:
    paths = counted_a.paths
    assert paths["um-5m"].name == "five-minute-pull"
    assert all(paths[dataset].name != dataset for dataset in DATASETS)
    doc = counted_a.doc
    assert set(doc["fingerprints"]) == {"um-5m", "um-1h", "um-funding", "export"}
    for dataset in DATASETS:
        assert doc["fingerprints"][dataset] == {
            "manifestSha256": sha256_of(paths[dataset] / "manifest.jsonl"),
            "sumsSha256": sha256_of(paths[dataset] / "SHA256SUMS"),
        }
    export_manifest = paths["export"] / "manifest.json"
    assert doc["fingerprints"]["export"] == {
        "manifestSha256": sha256_of(export_manifest),
        "datasetHash": json.loads(export_manifest.read_text(encoding="utf-8"))["datasetHash"],
    }
    assert doc["arguments"] == {
        "export": str(paths["export"]),
        "um1h": str(paths["um-1h"]),
        "um5m": str(paths["um-5m"]),
        "umFunding": str(paths["um-funding"]),
    }
    assert doc["defectHoursFile"] == {"name": "defects.csv", "sha256": counted_a.defect_sha}


# ---- 2. field 9 on rows written by hand, and a bar held by two files ----


def hand_row(k: int, volume: str, quote: str, taker: str, taker_quote: str, high: str = "101") -> str:
    t = START_MS + k * STEP_MS
    return f"{t},100,{high},99,100,{volume},{t + STEP_MS - 1},{quote},10,{taker},{taker_quote},0"


def test_2_field9_classes_on_hand_written_rows_and_a_bar_held_by_two_files(tmp_path: Path) -> None:
    rows = [
        hand_row(0, "10", "1000", "5", "500"),  # confirming: ratio 5 * 1000 / (10 * 500) = 1
        hand_row(1, "0", "0", "0", "0"),  # volumeZero
        hand_row(2, "-1", "1000", "5", "500"),  # volumeOther
        hand_row(3, "10", "1000", "", "500"),  # tbiMissing
        hand_row(4, "10", "1000", "-1", "500"),  # tbiNegative
        hand_row(5, "10", "1000", "0", "500"),  # tbiZero
        hand_row(6, "10", "1000", "10", "500"),  # tbiEqualVolume
        hand_row(7, "10", "1000", "11", "500"),  # tbiAboveVolume
        hand_row(8, "10", "1000", "5", ""),  # field10Absent
        hand_row(9, "10", "1000", "5", "0"),  # field10NotPositive
        hand_row(10, "10", "0", "5", "500"),  # quoteVolumeUnusable
        hand_row(11, "10", "1000", "5", "100"),  # field10RatioOutside: 5 * 1000 / (10 * 100) = 5
    ]
    # The daily file holds the bar of row 0 again, with another high and a zero volume. The first file wins.
    repeat = hand_row(0, "0", "0", "0", "0", high="102")
    directory = write_pull(
        tmp_path / "hand-pull",
        "um-5m",
        [
            PullFile(BTC, "2024-12", "\n".join([KLINE_HEADER, *rows]) + "\n"),
            PullFile(BTC, "2024-12-01", repeat + "\n"),
        ],
    )
    pull = pulls.open_pull(directory)
    result = sh1.read_field9(pull, BTC, STEP_MS)
    # rows 12 (the repeat is kept out). barRows (volume above 0): row 0 and rows 3 to 11 = 10. tbiUsable (0 < taker <
    # volume): rows 0, 8, 9, 10 and 11 = 5. Not confirming: absent 1 + not positive 1 + unusable quote 1 + outside 1
    # = 4.
    assert result.classes == {
        "rows": 12,
        "volumeZero": 1,
        "volumeOther": 1,
        "barRows": 10,
        "tbiMissing": 1,
        "tbiNegative": 1,
        "tbiZero": 1,
        "tbiEqualVolume": 1,
        "tbiAboveVolume": 1,
        "tbiUsable": 5,
        "field10Absent": 1,
        "field10NotPositive": 1,
        "quoteVolumeUnusable": 1,
        "field10RatioOutside": 1,
        "field10NotConfirming": 4,
    }
    assert result.duplicates == 1
    assert result.off_grid == 0
    # two files read: one with the expected name line and one with none. Data rows read: 12 + 1 = 13.
    assert (result.files_read, result.header_expected, result.header_other, result.header_none) == (2, 1, 0, 1)
    assert (result.rows_read, result.rows_cut, result.field_count_not_12) == (13, 0, 0)
    assert xs2.field9_confirmed(result.classes["field10NotConfirming"], result.classes["barRows"]) is False
    # The raw reader keeps the bar of row 0 from the first file as well, with its own high and volume.
    raw = sh1.read_raw_bars(pull, BTC, STEP_MS)
    assert raw.times.tolist() == [START_MS + k * STEP_MS for k in range(12)]
    assert raw.high[0] == Decimal("101")
    assert raw.volume[0] == Decimal("10")
    assert raw.counts == {
        "files": 2,
        "rowsRead": 13,
        "rowsCut": 0,
        "rowsNotTwelve": 0,
        "duplicates": 1,
        "offGrid": 0,
        "bars": 12,
    }


def test_2_field9_of_world_a(counted_a: Counted) -> None:
    btc = counted_a.doc["perCoin"][BTC]["field9"]
    # BTC: the December file holds 573 rows on the grid and one off it (574 data rows), the daily file one: 575 rows
    # read, 1 repeated time, 1 time off the grid, so 573 rows are classified. The flat bar has volume 0 (volumeZero 1),
    # the other 572 are bar rows and all are usable and confirming (field 9 is half the volume, the ratio is 1).
    assert btc["classes"] == {
        "rows": 573,
        "volumeZero": 1,
        "volumeOther": 0,
        "barRows": 572,
        "tbiMissing": 0,
        "tbiNegative": 0,
        "tbiZero": 0,
        "tbiEqualVolume": 0,
        "tbiAboveVolume": 0,
        "tbiUsable": 572,
        "field10Absent": 0,
        "field10NotPositive": 0,
        "quoteVolumeUnusable": 0,
        "field10RatioOutside": 0,
        "field10NotConfirming": 0,
    }
    assert (btc["filesRead"], btc["rowsRead"], btc["rowsCut"], btc["fieldCountNot12"]) == (2, 575, 0, 0)
    assert (btc["duplicates"], btc["offGrid"]) == (1, 1)
    assert (btc["headerExpected"], btc["headerOther"], btc["headerNone"]) == (1, 0, 1)
    field9 = counted_a.doc["field9"]
    assert field9["barRows"] == 572 + 576
    assert field9["field10NotConfirming"] == 0
    assert field9["field9Confirmed"] is True
    assert field9["classes"]["rows"] == 573 + 576
    assert field9["classes"]["duplicates"] == 1
    assert field9["classes"]["offGrid"] == 1
    assert field9["headers"] == {"expected": 2, "other": 0, "none": 1}
    assert field9["files"] == {"read": 3, "rowsRead": 575 + 576, "rowsCut": 0, "fieldCountNot12": 0}


def test_2_the_raw_reads_of_world_a(counted_a: Counted) -> None:
    # BTC um-5m: 575 rows read (574 + the repeat), one repeated time, one off the grid, 573 bars. um-1h: hour 40 has
    # no row.
    btc = counted_a.doc["perCoin"][BTC]["rawReads"]
    assert btc["um-5m"] == {
        "files": 2,
        "rowsRead": 575,
        "rowsCut": 0,
        "rowsNotTwelve": 0,
        "duplicates": 1,
        "offGrid": 1,
        "bars": 573,
    }
    assert btc["um-1h"] == {
        "files": 1,
        "rowsRead": 47,
        "rowsCut": 0,
        "rowsNotTwelve": 0,
        "duplicates": 0,
        "offGrid": 0,
        "bars": 47,
    }
    eth = counted_a.doc["perCoin"][ETH]["rawReads"]
    assert eth["um-5m"]["bars"] == 576
    assert eth["um-1h"]["bars"] == 48


# ---- 3. THE SEAL ----


class SpyZip(zipfile.ZipFile):
    recorded: list[str] = []

    def __init__(self, file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> None:
        if mode == "r" and isinstance(file, str | os.PathLike):
            SpyZip.recorded.append(os.fsdecode(file))
        super().__init__(file, mode, *args, **kwargs)


def test_3_the_seal_no_path_of_a_sealed_period_reaches_a_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = build_world(tmp_path / "world", small_coins())
    for dataset in DATASETS:
        garbage = sorted((paths[dataset] / "zips").rglob("*2025-01.zip"))
        assert len(garbage) == 2  # one per coin, written as bytes that are not a zip file
        assert all(path.read_bytes() == GARBAGE for path in garbage)
    apply_patches(monkeypatch, tmp_path, [BTC, ETH])
    recorded: list[str] = []
    counts_seen: list[str] = []
    lines_seen: list[str] = []
    SpyZip.recorded = recorded
    real_open = builtins.open
    real_counts = xs2.read_kline_file_counts
    real_lines = xs2._zip_lines

    def spy_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(file, str | bytes | os.PathLike):
            recorded.append(os.fsdecode(file))
        return real_open(file, *args, **kwargs)

    def spy_counts(path: Path, label: str) -> Any:
        counts_seen.append(os.fsdecode(path))
        return real_counts(path, label)

    def spy_lines(path: Path, label: str) -> Any:
        lines_seen.append(os.fsdecode(path))
        return real_lines(path, label)

    monkeypatch.setattr(xs2, "read_kline_file_counts", spy_counts)
    monkeypatch.setattr(xs2, "_zip_lines", spy_lines)
    monkeypatch.setattr(zipfile, "ZipFile", SpyZip)
    monkeypatch.setattr(builtins, "open", spy_open)
    monkeypatch.setattr(io, "open", spy_open)
    out = tmp_path / "out"
    out.mkdir()  # an empty folder is accepted
    run = run_main(count_argv(paths, out))
    monkeypatch.undo()
    assert run.code == 0, run.stderr
    # the spies saw the reads of the unsealed files, so a missing sealed path is not a missing spy
    for spied in (recorded, counts_seen, lines_seen):
        assert any(Path(p).name == f"{BTC}-5m-2024-12.zip" for p in spied)
    for spied in (recorded, lines_seen):
        assert any(Path(p).name == f"{ETH}-1h-2024-12.zip" for p in spied)
    assert any(Path(p).name == f"{BTC}-funding-2024-12.zip" for p in recorded)
    everything = [*recorded, *counts_seen, *lines_seen]
    assert [p for p in everything if SEALED_NAME.search(Path(p).name)] == []


def test_3_the_module_source_holds_no_listing_call() -> None:
    source = Path(sh1.__file__).read_text(encoding="utf-8")
    for word in ("glob", "listdir", "walk(", "iterdir"):
        assert word not in source


# ---- 4. a manifest period at or after the end of the sandbox's history ----


@pytest.mark.parametrize(
    ("dataset", "option"), [("um-5m", "--um-5m"), ("um-1h", "--um-1h"), ("um-funding", "--um-funding")]
)
def test_4_a_late_period_is_refused_before_anything_is_created(
    dataset: str, option: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = build_world(tmp_path / "world", small_coins(), extra={dataset: [PullFile(BTC, "2026-11", GARBAGE)]})
    apply_patches(monkeypatch, tmp_path, [BTC, ETH])
    out = tmp_path / "out"
    run = run_main(count_argv(paths, out))
    assert run.code == 2
    assert option in run.stderr
    assert "end of the sandbox's history" in run.stderr
    assert not out.exists()


# ---- 5. the file of defective hours ----


def test_5_the_defect_hours_file_of_the_package() -> None:
    path = Path(sh1.__file__).with_name("sh1_defect_hours.csv")
    assert sh1.DEFECT_HOURS_PATH == path
    assert sh1.DEFECT_HOURS_SHA256 == REAL_DEFECT_SHA256
    data = path.read_bytes()
    assert hashlib.sha256(data).hexdigest() == REAL_DEFECT_SHA256
    lines = data.decode("utf-8").split("\n")
    assert len(lines) == 24 and lines[-1] == ""  # a name line and 22 rows, each ended by one line feed
    assert lines[0] == "symbol,hourOpenUtc"
    rows = [line.split(",") for line in lines[1:-1]]
    assert len(rows) == 22
    per_coin = Counter(symbol for symbol, _ in rows)
    # XRPUSDT and DOTUSDT: 2023-11-14 11:00 and 2024-10-28 20:00 and 21:00 = 3 each. The other eight coins: 2 each.
    expected = {symbol: 2 for symbol in sh1.SIGNAL_COINS}
    expected[XRP] = 3
    expected["DOTUSDT"] = 3
    assert per_coin == expected
    loaded = sh1.load_defect_hours()
    assert {symbol: len(hours) for symbol, hours in loaded.items()} == expected
    assert loaded[XRP][0] == int(datetime(2023, 11, 14, 11, tzinfo=UTC).timestamp()) * 1000


def test_5_count_refuses_a_file_with_one_byte_changed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = build_world(tmp_path / "world", small_coins())
    data = bytearray(sh1.DEFECT_HOURS_PATH.read_bytes())
    data[30] = ord("9") if data[30] != ord("9") else ord("8")
    changed = tmp_path / "changed.csv"
    changed.write_bytes(bytes(data))
    monkeypatch.setattr(sh1, "DEFECT_HOURS_PATH", changed)  # the sha256 constant stays the real one
    out = tmp_path / "out"
    run = run_main(count_argv(paths, out))
    assert run.code == 2
    assert "defect-hours file" in run.stderr
    assert not out.exists()


# ---- 6. R2: the differing hours are exactly the listed hours ----

# BTC (index 0): hour 0's export differs in open and close only (not a differing hour), hour 1's in volume, hour 2's
# pull row is flat with zero volume and the export holds the real row (differs). ETH: hour 3's export differs in high.
DEFECTS_B = [(BTC, T(1)), (BTC, T(2)), (ETH, T(3))]


def world_b(variant: str) -> list[CoinPlan]:
    btc = {
        0: HourPlan(export_edit=(("o", "100.2"), ("c", "100.4"))),
        1: HourPlan(export_volume_scale=2),
        2: HourPlan(hour_flat=True, export_from_designed=True),
    }
    eth = {3: HourPlan(export_edit=(("h", "106"),))}
    if variant == "more":
        btc[4] = HourPlan(export_edit=(("v", "7"),))  # 7 is above the sum of any twelve volumes (each is under 0.5)
    elif variant == "fewer":
        btc[2] = HourPlan(hour_flat=True)  # the export row is the pull's row, so hour 2 no longer differs
    elif variant == "moved":
        btc[2] = HourPlan(hour_flat=True)
        btc[3] = HourPlan(export_edit=(("v", "7"),))
    return [CoinPlan(BTC, 0, hours=6, plans=btc), CoinPlan(ETH, 1, hours=6, plans=eth)]


def test_6_the_differing_hours_equal_the_listed_hours(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    counted = count_world(tmp_path, monkeypatch, world_b("exact"), DEFECTS_B)
    assert counted.run.code == 0, counted.run.stderr
    # BTC lists hours 1 and 2: both differ (volume, and the flat row against the real one), so 2 hours of 12 bars each =
    # 24 bars. Hour 2's pull row is flat (volume 0, high = low): defectHoursFlatInPull 1. Hour 0 differs in open and
    # close only and is not a differing hour. ETH lists hour 3: 1 hour, 12 bars, no flat row.
    assert counted.doc["perCoin"][BTC]["defectHours"] == {
        "listedHours": 2,
        "differingHours": 2,
        "barsInListedHours": 24,
        "defectHoursFlatInPull": 1,
    }
    assert counted.doc["perCoin"][ETH]["defectHours"] == {
        "listedHours": 1,
        "differingHours": 1,
        "barsInListedHours": 12,
        "defectHoursFlatInPull": 0,
    }
    assert counted.doc["pooled"]["defectHours"]["defectHoursFlatInPull"] == 1


@pytest.mark.parametrize(
    ("variant", "not_differing", "not_listed"),
    [("more", [], [4]), ("fewer", [2], []), ("moved", [2], [3])],
)
def test_6_one_more_one_fewer_or_one_moved_hour_fails_the_step(
    variant: str, not_differing: list[int], not_listed: list[int], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    counted = count_world(tmp_path, monkeypatch, world_b(variant), DEFECTS_B)
    assert counted.run.code == 2
    assert counted.run.stderr.startswith(f"failed: step defect-hours coin {BTC} ")
    assert sorted(path.name for path in counted.out.iterdir()) == ["stage0.log"]
    log = (counted.out / "stage0.log").read_text(encoding="utf-8")
    first = " ".join(iso(T(h)) for h in not_differing) or "none"
    second = " ".join(iso(T(h)) for h in not_listed) or "none"
    assert f"step defect-hours coin {BTC} listed-not-differing {first}" in log
    assert f"step defect-hours coin {BTC} differing-not-listed {second}" in log
    assert log.splitlines()[-1] == counted.run.stderr.strip()


# ---- 7 and 8. R4 and R5: one hour per class, and the bars treated as missing ----
# BTC (index 0), twelve hours, listed hours 0 and 9:
#   hour 0: listed (the export has twice the volume), hour 1: bar j 4 missing (incomplete), hour 2: flat bar j 6
#   (incomplete), hour 3: no 1h row (noHourBar), hour 4: nothing wrong (reproduces), hour 5: 1h high 101.5 against 101
#   (differs, high), hour 6: 1h low 98.5 against 99 (differs, low), hour 7: 1h volume 0.001 above the sum (differs,
#   volume), hour 8: volumes 0.1, 0.2 and ten zeros against a 1h volume of 0.3 (reproduces in decimal arithmetic only),
#   hour 9: listed, bar j 0 missing, flat bar j 5, flat 1h bar (the export has the real row), hour 10: torn bar j 2
#   (incomplete), hour 11: flat 1h bar of zero volume over twelve real bars (differs, all three causes, flat 1h bar).
# ETH (index 1): twelve plain hours.
DEFECTS_C = [(BTC, T(0)), (BTC, T(9))]


def world_c() -> list[CoinPlan]:
    btc = {
        0: HourPlan(export_volume_scale=2),
        1: HourPlan(drop=(4,)),
        2: HourPlan(flat=(6,)),
        3: HourPlan(no_hour_bar=True),
        5: HourPlan(hour_high="101.5"),
        6: HourPlan(hour_low="98.5"),
        7: HourPlan(volume_nudge="0.001"),
        8: HourPlan(volumes=("0.1", "0.2", *("0",) * 10)),
        9: HourPlan(drop=(0,), flat=(5,), hour_flat=True, export_from_designed=True),
        10: HourPlan(torn=(2,)),
        11: HourPlan(hour_flat=True),
    }
    return [CoinPlan(BTC, 0, hours=12, plans=btc), CoinPlan(ETH, 1, hours=12)]


@pytest.fixture(scope="module")
def counted_c(tmp_path_factory: pytest.TempPathFactory) -> Counted:
    folder = tmp_path_factory.mktemp("sh1-stage0-world-c")
    with pytest.MonkeyPatch.context() as mp:
        counted = count_world(folder, mp, world_c(), DEFECTS_C)
    assert counted.run.code == 0, counted.run.stderr
    return counted


def test_7_item_1_counts_of_world_c(counted_c: Counted) -> None:
    # 12 hours * 12 = 144 bars less two missing (hour 1 j 4, hour 9 j 0) = 142 rows. Two flat bars (hour 2 j 6, hour 9
    # j 5), one torn bar (hour 10 j 2). The two missing steps are on day 0.
    bars = counted_c.doc["perCoin"][BTC]["bars"]
    assert (bars["rows"], bars["missingSteps"], bars["missingDays"]) == (142, 2, 1)
    assert (bars["flatZeroVolume"], bars["rangeRefused"]) == (2, 1)


def test_7_one_hour_per_class_in_the_order_of_r4(counted_c: Counted) -> None:
    hours = counted_c.doc["perCoin"][BTC]["hours"]
    # knownDefect: hours 0 and 9 (hour 9 is also incomplete, the order of R4 puts the list first). incomplete: hours 1
    # (missing bar), 2 (flat bar), 10 (range-refused bar). noHourBar: hour 3. reproduces: hours 4 and 8. differs:
    # hours 5 (high), 6 (low), 7 (volume) and 11 (all three, flat 1h bar). 2 + 3 + 1 + 2 + 4 = 12 = the grid hours.
    assert hours == {
        "gridHours": 12,
        "knownDefect": 2,
        "incomplete": 3,
        "noHourBar": 1,
        "reproduces": 2,
        "differs": 4,
        "differsByCause": {"high": 2, "low": 2, "volume": 2},
        "differsFlatHourBar": 1,
        "frameNotRaw": 0,
        "rawNotFrame": 0,
    }
    assert sum(hours[name] for name in sh1.HOUR_CLASSES) == hours["gridHours"]
    eth = counted_c.doc["perCoin"][ETH]["hours"]
    assert (eth["gridHours"], eth["reproduces"]) == (12, 12)
    assert counted_c.doc["pooled"]["hours"]["gridHours"] == 24
    assert counted_c.doc["pooled"]["hours"]["differsByCause"] == {"high": 2, "low": 2, "volume": 2}


def test_7_the_hour_that_reproduces_only_in_decimal_arithmetic() -> None:
    volumes = ["0.1", "0.2", *["0"] * 10]
    # the test itself: the float sum of the twelve volumes is not the float of the 1h volume
    assert sum(float(v) for v in volumes) != float("0.3")
    assert sum((Decimal(v) for v in volumes), Decimal(0)) == Decimal("0.3")


def test_7_the_decimal_sum_that_would_be_rounded_fails_the_step() -> None:
    # a volume with 40 digits cannot be summed exactly in 28 digits: the Inexact trap turns the sum into a failure
    raw_5m = sh1.RawBars(
        np.array([T(0, j) for j in range(12)], dtype=np.int64),
        [Decimal("101")] * 12,
        [Decimal("99")] * 12,
        [Decimal("1." + "1" * 39)] * 12,
        dict.fromkeys(sh1.RAW_KEYS, 0),
    )
    raw_1h = sh1.RawBars(
        np.array([T(0)], dtype=np.int64),
        [Decimal("101")],
        [Decimal("99")],
        [Decimal("14")],
        dict.fromkeys(sh1.RAW_KEYS, 0),
    )
    times = raw_5m.times
    with pytest.raises(Inexact):
        sh1.classify_hours(times, times, raw_5m, raw_1h, [])


def test_8_the_lists_of_treated_missing_equal_hand_lists(counted_c: Counted) -> None:
    btc = counted_c.missing["perCoin"][BTC]
    known = [T(0, j) for j in range(12)] + [T(9, j) for j in range(1, 12)]
    differs = [T(h, j) for h in (5, 6, 7, 11) for j in range(12)]
    assert btc == {
        "flatZeroVolume": [T(2, 6), T(9, 5)],
        "badRange": [T(10, 2)],
        "knownDefectHour": known,
        "hourDiffers": differs,
    }
    assert counted_c.missing["perCoin"][ETH] == {reason: [] for reason in sh1.REASONS}
    # The flat bar T(9, 5) has two reasons: it is in the flat list and in the list of the known hour, and counted once:
    # 2 + 1 + 23 + 48 = 74 entries, 73 bars.
    counts = counted_c.doc["perCoin"][BTC]["treatedMissing"]
    assert counts == {"flatZeroVolume": 2, "badRange": 1, "knownDefectHour": 23, "hourDiffers": 48, "total": 73}
    union = {t for times in btc.values() for t in times}
    assert len(union) == 73
    assert sum(len(times) for times in btc.values()) == 74
    # The other bars of the incomplete hours (1, 2, 10) and of the noHourBar hour (3) are in no list but the flat and
    # range lists, which hold only the flat and the torn bar themselves.
    for hour in (1, 2, 3, 10):
        others = {T(hour, j) for j in range(12)} & union
        assert others <= {T(2, 6), T(10, 2)}
    assert counted_c.doc["perCoin"][ETH]["treatedMissing"]["total"] == 0
    assert counted_c.doc["pooled"]["treatedMissing"]["total"] == 73


def test_8_the_segment_starts_after_the_bars_treated_as_missing(counted_c: Counted) -> None:
    # Hour 0 is a listed hour: all its bars are treated as missing, so the segment starts at the first bar of hour 1,
    # while the first open of the pull is the first bar of hour 0. Hour 11 differs: the segment ends at the last bar
    # of hour 10.
    assert counted_c.doc["perCoin"][BTC]["segment"] == {
        "inPull": True,
        "firstOpen": T(0),
        "lastOpen": T(11, 11),
        "segmentFirstOpen": T(1),
        "segmentLastOpen": T(10, 11),
    }


def test_8_the_hash_of_the_list_file_is_the_one_in_stage0_json(counted_c: Counted, counted_a: Counted) -> None:
    for counted in (counted_c, counted_a):
        assert counted.doc["treatedMissingSha256"] == sha256_of(counted.out / "treated-missing.json")
        assert counted.missing["schema"] == "sh1-stage0-missing-1"
        assert counted.missing["marking"] == MARKING


# ---- 9. R6: funding ----


def test_9_funding_settlements_against_the_segment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # BTC has six hours, and its bar j 0 of hour 3 is flat (treated as missing). The segment runs from T(0) to the
    # close of T(5, 11), which is T(6). Seven settlements:
    #   T(1) on the grid, T(2) + 3 ms (off the 5-minute grid, not far from its settle), T(4) + 6 minutes (off the grid,
    #   300,000 ms or more from its settle time T(4)), T(-1) (before the segment), T(3) (the bar was removed), T(7)
    #   (after the last close) and T(6) (at the last close: inside, and no bar opens there).
    times = (T(1), T(2) + 3, T(4) + 360_000, T(-1), T(3), T(7), T(6))
    coins = [CoinPlan(BTC, 0, hours=6, plans={3: HourPlan(flat=(0,))}, funding=times), CoinPlan(ETH, 1, hours=6)]
    counted = count_world(tmp_path, monkeypatch, coins)
    assert counted.run.code == 0, counted.run.stderr
    assert counted.doc["perCoin"][BTC]["funding"] == {
        "settlements": 7,
        "rawOffFiveMinuteGrid": 2,
        "rawFarFromSettle": 1,
        "outsideSegment": 2,
        "insideSegment": 5,
        "insideNoUsableBar": 2,
    }
    # ETH has the default settlement two hours in, on a bar that is there.
    assert counted.doc["perCoin"][ETH]["funding"] == {
        "settlements": 1,
        "rawOffFiveMinuteGrid": 0,
        "rawFarFromSettle": 0,
        "outsideSegment": 0,
        "insideSegment": 1,
        "insideNoUsableBar": 0,
    }
    assert counted.doc["pooled"]["funding"]["settlements"] == 8


# ---- 10. R7: first date, last date and the number of dates ----


def test_10_first_date_last_date_and_days_over_coins_that_start_on_different_days(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    coins = [
        CoinPlan(BTC, 0, first_hour=0, hours=48),  # hours 0 to 47: 2024-12-01 00:00 to 2024-12-02 23:55
        CoinPlan(ETH, 1, first_hour=30, hours=48),  # hours 30 to 77: 2024-12-02 06:00 to 2024-12-04 05:55
        CoinPlan(SOL, 2, first_hour=12, hours=24),  # hours 12 to 35: 2024-12-01 12:00 to 2024-12-02 11:55
    ]
    counted = count_world(tmp_path, monkeypatch, coins)
    assert counted.run.code == 0, counted.run.stderr
    segments = {symbol: counted.doc["perCoin"][symbol]["segment"] for symbol in (BTC, ETH, SOL)}
    assert (segments[BTC]["segmentFirstOpen"], segments[BTC]["segmentLastOpen"]) == (T(0), T(47, 11))
    assert (segments[ETH]["segmentFirstOpen"], segments[ETH]["segmentLastOpen"]) == (T(30), T(77, 11))
    assert (segments[SOL]["segmentFirstOpen"], segments[SOL]["segmentLastOpen"]) == (T(12), T(35, 11))
    # first date 2024-12-01 (BTC), last date 2024-12-04 (ETH, hour 77 is day 3), so 4 UTC dates, both included
    assert counted.doc["module"] == {"firstDate": "2024-12-01", "lastDate": "2024-12-04", "days": 4}


# ---- 11. value discipline ----


def test_11_every_leaf_is_an_int_a_bool_or_a_known_string(counted_a: Counted, counted_c: Counted) -> None:
    for counted in (counted_a, counted_c):
        known = {
            MARKING,
            "sh1-stage0-1",
            "sh1-stage0-missing-1",
            "absent",
            "n/a",
            "defects.csv",
            counted.defect_sha,
            *counted.doc["coins"],
            *(str(path) for path in counted.paths.values()),
        }
        patterns = [r"\d{4}-\d{2}-\d{2}", r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", r"[0-9a-f]{64}"]
        for document in (counted.doc, counted.missing):
            for path, value in leaves(document):
                assert not isinstance(value, float), path
                assert isinstance(value, bool | int | str), path
                if isinstance(value, str):
                    assert value in known or any(re.fullmatch(p, value) for p in patterns), path
        markdown = (counted.out / "stage0.md").read_text(encoding="utf-8")
        assert markdown.splitlines()[0] == MARKING
        assert not re.search(r"\b\d{13}\b", markdown)  # no open time in milliseconds, so no list of open times


# ---- 12. the rule ----


def write_stage0(folder: Path, document: dict[str, Any]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "stage0.json").write_text(json.dumps(document), encoding="utf-8")
    return folder


def rule_argv(stage0: Path, out: Path) -> list[str]:
    return ["rule", "--stage0", str(stage0), "--out", str(out)]


def with_field9(base: dict[str, Any], not_confirming: int, bar_rows: int, confirmed: bool) -> dict[str, Any]:
    document = json.loads(json.dumps(base))
    document["field9"].update(
        {"field10NotConfirming": not_confirming, "barRows": bar_rows, "field9Confirmed": confirmed}
    )
    return document


def test_12_rule_confirmed_gives_287_run_and_nothing_held(counted_a: Counted, tmp_path: Path) -> None:
    folder = write_stage0(tmp_path / "s", with_field9(counted_a.doc, 1, 1000, True))  # 1 * 1000 <= 1000 * 1
    out = tmp_path / "verdict.json"
    run = run_main(rule_argv(folder, out))
    assert run.code == 0, run.stderr
    verdict = json.loads(out.read_text(encoding="utf-8"))
    assert verdict["schema"] == "sh1-stage0-verdict-1"
    assert verdict["marking"] == MARKING
    assert verdict["stage0Sha256"] == sha256_of(folder / "stage0.json")
    assert verdict["flowEntriesRun"] is True
    assert (verdict["field10NotConfirming"], verdict["barRows"]) == (1, 1000)
    # 13 entries * 11 exits = 143 cells, 286 lines, 1 baseline: 287 run, 0 held
    assert verdict["totals"] == {
        "baselines": 1,
        "cells": 143,
        "charged": 287,
        "entries": 13,
        "held": 0,
        "run": 287,
        "trialLines": 286,
    }
    assert verdict["heldKey"] == "n/a"
    assert run.stdout.splitlines()[0] == MARKING
    assert f"{out} sha256 {sha256_of(out)}" in run.stdout


def test_12_rule_not_confirmed_gives_199_run_and_88_held(counted_a: Counted, tmp_path: Path) -> None:
    folder = write_stage0(tmp_path / "s", with_field9(counted_a.doc, 2, 1000, False))  # 2 * 1000 > 1000 * 1
    out = tmp_path / "verdict.json"
    run = run_main(rule_argv(folder, out))
    assert run.code == 0, run.stderr
    verdict = json.loads(out.read_text(encoding="utf-8"))
    assert verdict["flowEntriesRun"] is False
    # 9 entries * 11 exits = 99 cells, 198 lines, 1 baseline: 199 run, 88 held, 287 charged all the same
    assert verdict["totals"] == {
        "baselines": 1,
        "cells": 99,
        "charged": 287,
        "entries": 9,
        "held": 88,
        "run": 199,
        "trialLines": 198,
    }
    assert verdict["heldKey"] == "sh1_short_holds_unrun"


def test_12_the_totals_follow_from_the_named_constants() -> None:
    assert (sh1.ENTRIES, sh1.FLOW_ENTRIES, sh1.EXITS, sh1.LINES_PER_CELL, sh1.BASELINES) == (13, 4, 11, 2, 1)


def refusal_cases(base: dict[str, Any]) -> dict[str, dict[str, Any]]:
    cases: dict[str, dict[str, Any]] = {}
    wrong = json.loads(json.dumps(base))
    wrong["schema"] = "sh1-stage0-2"
    cases["wrong schema"] = wrong
    missing = json.loads(json.dumps(base))
    del missing["module"]
    cases["missing top key"] = missing
    extra = json.loads(json.dumps(base))
    extra["extra"] = 1
    cases["extra top key"] = extra
    inner = json.loads(json.dumps(base))
    del inner["field9"]["classes"]
    cases["missing field9 key"] = inner
    more_inner = json.loads(json.dumps(base))
    more_inner["field9"]["extra"] = 1
    cases["extra field9 key"] = more_inner
    cases["stored true but the counts say false"] = with_field9(base, 2, 1000, True)
    cases["stored false but the counts say true"] = with_field9(base, 1, 1000, False)
    cases["no bar rows"] = with_field9(base, 0, 0, True)
    return cases


def test_12_a_stage0_json_that_count_did_not_write_is_refused_and_nothing_is_written(
    counted_a: Counted, tmp_path: Path
) -> None:
    for number, (name, document) in enumerate(refusal_cases(counted_a.doc).items()):
        folder = write_stage0(tmp_path / f"s{number}", document)
        out = tmp_path / f"verdict{number}.json"
        run = run_main(rule_argv(folder, out))
        assert run.code == 2, name
        assert run.stderr.startswith("bad input: "), name
        assert not out.exists(), name


def test_12_rule_refuses_an_out_that_exists(counted_a: Counted, tmp_path: Path) -> None:
    folder = write_stage0(tmp_path / "s", with_field9(counted_a.doc, 0, 1000, True))
    out = tmp_path / "verdict.json"
    out.write_text("keep", encoding="utf-8")
    run = run_main(rule_argv(folder, out))
    assert run.code == 2
    assert out.read_text(encoding="utf-8") == "keep"


# ---- 13. refusals of count, the mode of --out, the success message ----


def test_13_an_out_that_exists_and_is_not_empty_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = build_world(tmp_path / "world", small_coins())
    apply_patches(monkeypatch, tmp_path, [BTC, ETH])
    out = tmp_path / "out"
    out.mkdir()
    (out / "keep.txt").write_text("keep", encoding="utf-8")
    run = run_main(count_argv(paths, out))
    assert run.code == 2
    assert "--out" in run.stderr
    assert sorted(path.name for path in out.iterdir()) == ["keep.txt"]


@pytest.mark.parametrize(
    ("option", "given", "dataset"),
    [("--um-5m", "um-1h", "um-5m"), ("--um-1h", "um-funding", "um-1h"), ("--um-funding", "um-5m", "um-funding")],
)
def test_13_a_pull_of_the_wrong_dataset_is_refused(
    option: str, given: str, dataset: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = build_world(tmp_path / "world", small_coins())
    apply_patches(monkeypatch, tmp_path, [BTC, ETH])
    swapped = {**paths, dataset: paths[given]}
    out = tmp_path / "out"
    run = run_main(count_argv(swapped, out))
    assert run.code == 2
    assert option in run.stderr
    assert "another dataset" in run.stderr
    assert not out.exists()


def test_13_a_fresh_out_is_created_with_mode_700_and_the_message_holds_names_and_hashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    counted = count_world(tmp_path, monkeypatch, small_coins())
    assert counted.run.code == 0, counted.run.stderr
    assert stat.S_IMODE(counted.out.stat().st_mode) == 0o700
    assert sorted(path.name for path in counted.out.iterdir()) == sorted(sh1.OUTPUT_NAMES)
    lines = counted.run.stdout.splitlines()
    assert lines[0] == MARKING
    assert len(lines) == 5
    for line, name in zip(lines[1:], sh1.OUTPUT_NAMES, strict=True):
        assert line == f"{counted.out / name} sha256 {sha256_of(counted.out / name)}"
    # the success message prints no count: after the marking every line is a path and a hash
    assert counted.run.stderr == ""


# ---- 14. determinism ----


def test_14_two_runs_on_the_same_tree_write_the_same_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = build_world(tmp_path / "world", small_coins())
    apply_patches(monkeypatch, tmp_path, [BTC, ETH])
    first, second = tmp_path / "first", tmp_path / "second"
    assert run_main(count_argv(paths, first)).code == 0
    assert run_main(count_argv(paths, second)).code == 0
    for name in ("stage0.json", "treated-missing.json"):
        assert (first / name).read_bytes() == (second / name).read_bytes()


# ---- 15. nothing is drawn, and the seeds of this file ----


def test_15_no_call_draws_and_the_seeds_of_the_tests_lie_in_their_range() -> None:
    source = Path(sh1.__file__).read_text(encoding="utf-8")
    for word in ("default_rng", "random.", "np.random", "import random"):
        assert word not in source
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    seeds = 0
    draws = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id.startswith("SEED"):
                    value = ast.literal_eval(node.value)
                    assert isinstance(value, int) and 45_000 <= value <= 45_099
                    seeds += 1
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "default_rng":
            draws += 1
            for arg in node.args:
                if isinstance(arg, ast.Constant):
                    assert isinstance(arg.value, int) and 45_000 <= arg.value <= 45_099
                else:
                    # a name or a sum of the named seed and the index of a coin (at most 5 here)
                    assert isinstance(arg, ast.Name | ast.BinOp)
    assert seeds == 1
    assert draws == 1
    assert 0 <= max(coin.index for coin in (CoinPlan(BTC, 0), CoinPlan(ETH, 1), CoinPlan(SOL, 2))) <= 99


# ---- 16. the cut of the raw reader, a row with 11 fields, a second name line ----


def world_e() -> list[CoinPlan]:
    # BTC: hours 0 and 1. Hour 1 has no bar j 0 in the 12-field rows: it is a row of 11 fields in the extra lines. Both
    # files (um-5m and um-1h) also hold a row that opens at the end of exploration with text in the fields and a valid
    # close time. The um-1h file also holds a row of 11 fields at hour 2.
    extra_5m = (cut_line(STEP_MS), kline_line(Bar(T(1)), STEP_MS, fields=11))
    extra_1h = (cut_line(HOUR_MS), kline_line(Bar(T(2)), HOUR_MS, fields=11))
    btc = CoinPlan(
        BTC, 0, hours=2, plans={1: HourPlan(drop=(0,))}, funding=(T(1),), extra_5m=extra_5m, extra_1h=extra_1h
    )
    return [btc, CoinPlan(ETH, 1, hours=2, funding=(T(1),))]


def test_16_a_row_at_the_end_of_exploration_and_a_row_of_eleven_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    counted = count_world(tmp_path, monkeypatch, world_e())
    assert counted.run.code == 0, counted.run.stderr
    btc = counted.doc["perCoin"][BTC]
    # um-5m: 24 rows in the frame (hour 1 j 0 is the 11-field row, which `pulls` keeps), the cut row counted as a sealed
    # row (1) and in no other count. XS2's reader: 25 data rows read, 1 cut, 1 with other than 12 fields, 24 classified.
    assert btc["bars"]["rows"] == 24
    assert (btc["bars"]["sealedRows"], btc["bars"]["afterEndRows"]) == (1, 0)
    assert btc["field9"]["rowsRead"] == 25
    assert (btc["field9"]["rowsCut"], btc["field9"]["fieldCountNot12"], btc["field9"]["classes"]["rows"]) == (1, 1, 24)
    # the raw readers: um-5m 25 rows read, 1 cut, 1 dropped for its fields, 23 bars. um-1h: the two hour rows, the cut
    # row and the 11-field row are 4 rows read, 1 cut, 1 dropped, 2 bars.
    assert btc["rawReads"]["um-5m"] == {
        "files": 1,
        "rowsRead": 25,
        "rowsCut": 1,
        "rowsNotTwelve": 1,
        "duplicates": 0,
        "offGrid": 0,
        "bars": 23,
    }
    assert btc["rawReads"]["um-1h"] == {
        "files": 1,
        "rowsRead": 4,
        "rowsCut": 1,
        "rowsNotTwelve": 1,
        "duplicates": 0,
        "offGrid": 0,
        "bars": 2,
    }
    # hours: hour 0 reproduces, hour 1 holds 11 raw bars (the frame holds 12): incomplete. One open time is in the frame
    # and not in the raw reader (the 11-field row), none the other way. No bar is treated as missing.
    assert btc["hours"] == {
        "gridHours": 2,
        "knownDefect": 0,
        "incomplete": 1,
        "noHourBar": 0,
        "reproduces": 1,
        "differs": 0,
        "differsByCause": {"high": 0, "low": 0, "volume": 0},
        "differsFlatHourBar": 0,
        "frameNotRaw": 1,
        "rawNotFrame": 0,
    }
    assert btc["treatedMissing"]["total"] == 0
    assert counted.missing["perCoin"][BTC] == {reason: [] for reason in sh1.REASONS}
    # the cut rows hold no number that any output shows: their text is not a value
    assert btc["funding"]["insideNoUsableBar"] == 0


def test_16_a_second_name_line_in_the_um_1h_file_fails_the_raw_reads_and_names_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    coins = [CoinPlan(BTC, 0, hours=2, second_header_1h=True), CoinPlan(ETH, 1, hours=2)]
    counted = count_world(tmp_path, monkeypatch, coins)
    assert counted.run.code == 2
    assert counted.run.stderr.startswith(f"failed: step raw-reads coin {BTC} file ")
    assert f"{BTC}-1h-2024-12.zip" in counted.run.stderr
    assert sorted(path.name for path in counted.out.iterdir()) == ["stage0.log"]


def test_16_a_second_name_line_in_the_um_5m_file_fails_item_1_and_names_the_step_and_the_coin_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    coins = [CoinPlan(BTC, 0, hours=2, extra_5m=(KLINE_HEADER,)), CoinPlan(ETH, 1, hours=2)]
    counted = count_world(tmp_path, monkeypatch, coins)
    assert counted.run.code == 2
    assert counted.run.stderr.startswith(f"failed: step bars coin {BTC} (")
    assert "file" not in counted.run.stderr.split("(")[0]


# ---- 17. a coin the pull does not list, and a coin that another pull does not list ----


def test_17_a_coin_that_um_5m_does_not_list_is_absent_and_every_count_reads_0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # XRP is in the test's tuple and in no pull and no export.
    counted = count_world(tmp_path, monkeypatch, small_coins(), coin_tuple=(BTC, ETH, XRP))
    assert counted.run.code == 0, counted.run.stderr
    assert counted.doc["coins"] == [BTC, ETH, XRP]
    xrp = counted.doc["perCoin"][XRP]
    assert xrp["segment"] == {
        "inPull": False,
        "firstOpen": "n/a",
        "lastOpen": "n/a",
        "segmentFirstOpen": "n/a",
        "segmentLastOpen": "n/a",
    }
    for path, value in leaves({key: item for key, item in xrp.items() if key != "segment"}):
        assert value == 0, path
    assert counted.missing["perCoin"][XRP] == {reason: [] for reason in sh1.REASONS}
    assert counted.doc["pooled"]["coinsInPull"] == 2
    # The shape of an absent coin is the shape of a present one.
    assert {key: set(item) if isinstance(item, dict) else None for key, item in xrp.items()} == {
        key: set(item) if isinstance(item, dict) else None for key, item in counted.doc["perCoin"][BTC].items()
    }


@pytest.mark.parametrize("dataset", ["um-1h", "um-funding"])
def test_17_a_coin_that_um_5m_lists_and_another_pull_does_not_fails_the_step(
    dataset: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    counted = count_world(tmp_path, monkeypatch, small_coins(), omit={dataset: (ETH,)})
    assert counted.run.code == 2
    assert counted.run.stderr.startswith(f"failed: step membership-{dataset} coin {ETH} (")
    assert sorted(path.name for path in counted.out.iterdir()) == ["stage0.log"]
