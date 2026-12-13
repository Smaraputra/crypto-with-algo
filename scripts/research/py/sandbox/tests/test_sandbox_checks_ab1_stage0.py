"""Tests for sandbox.checks.ab1_stage0: the AB1 Stage 0 count and rule commands (build brief 37c, draft 1).

SANDBOX, exploration, no claim. Every tree here is synthetic and lives under `tmp_path`. No real pull, export or data
folder is read. Seeds: 37,200 and 37,201 only, through `numpy.random.default_rng`, for the volume and taker-buy jitter
of the minutes. Prices are not random, they follow a fixed pattern so that every count below is worked by hand.

The synthetic world. Two coins, 22 days of minutes from 2024-12-01 (528 hours, 132 four-hour bars, 22 days, 31,680
minutes). Every hour has open 100, high 101 (reached at minute 10), low 99 (reached at minute 20) and close 100, times
a coin scale (1.0 for BTCUSDT, 0.5 for ETHUSDT). A "spike" lifts the high to 103 (up) or drops the low to 97 (down) at
one hour, which is a failed push of that hour's bar: its close is back inside the previous bars' range. Spikes:

    BTCUSDT: hour 30 up, hour 100 up, hour 130 down, hour 500 up
    ETHUSDT: hour 45 down, hour 101 up, hour 500 down

The unit of T1 (Wilder ATR over 20 bars) is defined from bar 19, and the lookbacks of the study are replaced here by
(3, 5) and M by 3 so that the counts are small. Each bar kind then has these events (a bar index below 19 has no unit,
so no event):

    1h: BTC 30, 100, 130, 500 and ETH 45, 101, 500 (hours 30 and 45 are above 19): 7 events, 4 up, 3 down.
    4h: bar = hour // 4. BTC 100 -> 25, 130 -> 32, 500 -> 125 (hour 30 is bar 7, below 19). ETH 101 -> 25, 500 -> 125
        (hour 45 is bar 11, below 19). 5 events, 3 up (BTC 25, BTC 125, ETH 25), 2 down (BTC 32, ETH 125).
    1d: day = hour // 24. Only hour 500 (day 20) has a day bar at or above 19: BTC up, ETH down. 2 events.

A break of T1's Donchian rule needs a close above the highest high of the earlier bars (101) or below the lowest low
(99). Every close is 100, so there is no break and no retest trigger.

What is damaged (the 1m pull only, unless stated):
    BTC drops the minutes 425, 3010, 3011, 3012 and 14500 (index from the start): hours 7, 50, 241, 4h bars 1, 12, 60,
    days 0, 2, 10. Its export has hour 190 with a high of 100.75 where the minutes say 101.
    ETH drops the minute 6090 (hour 101, 4h bar 25, day 4), and its um-1m manifest lists the December file twice.
Every pull also lists a December file and a 2025-01 file written as garbage that is not a zip file, for every coin.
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
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from r4 import data as r4_data
from sandbox import HISTORY_END, ab1_profile, ab1_signals, pulls, t1_bars, t1_signals
from sandbox.bars import BAR_COLUMNS, INTERVAL_MS, resample
from sandbox.checks import ab1_stage0 as stage0
from sandbox.checks import xs2_flow_coverage as xs2

MINUTE_MS = 60_000
HOUR_MS = 3_600_000
DAY_MS = 86_400_000
START_MS = int(datetime(2024, 12, 1, tzinfo=UTC).timestamp()) * 1000
DAYS = 22
HOURS = DAYS * 24  # 528
MINUTES = HOURS * 60  # 31,680
BTC = "BTCUSDT"
ETH = "ETHUSDT"
TEST_LOOKBACKS = (3, 5)
TEST_M = 3
GARBAGE = b"this is not a zip file"
KLINE_HEADER = ",".join(xs2.EXPECTED_KLINE_HEADER)
MARKING = "SANDBOX, exploration, no claim"
TIMEFRAMES = ("1h", "4h", "1d")
SEALED_NAME = re.compile(r"20(2[5-9]|[3-9]\d)-\d\d")


# ---- builders of the synthetic world ----


def minute_frame(scale: float, spikes: dict[int, str], seed: int) -> pd.DataFrame:
    """The minutes of one coin: a fixed price pattern, seeded volume and taker-buy volume."""
    idx = np.arange(MINUTES)
    in_hour = idx % 60
    open_ = np.full(MINUTES, 100.0 * scale)
    close = open_.copy()
    high = np.full(MINUTES, 100.5 * scale)
    low = np.full(MINUTES, 99.5 * scale)
    high[in_hour == 10] = 101.0 * scale
    low[in_hour == 20] = 99.0 * scale
    for hour, side in spikes.items():
        if side == "up":
            high[hour * 60 + 10] = 103.0 * scale
        else:
            low[hour * 60 + 20] = 97.0 * scale
    rng = np.random.default_rng(seed)
    volume = rng.uniform(0.5, 1.5, size=MINUTES)
    taker = volume * rng.uniform(0.2, 0.8, size=MINUTES)
    return pd.DataFrame(
        {
            "openTime": START_MS + idx.astype(np.int64) * MINUTE_MS,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "quoteVolume": volume * close,
            "trades": np.full(MINUTES, 100.0),
            "takerBuyVolume": taker,
        }
    )


def aggregate(minutes: pd.DataFrame, step_ms: int) -> pd.DataFrame:
    """Bars of `step_ms` from minutes: first open, largest high, smallest low, last close, summed volumes."""
    group = (minutes["openTime"] - START_MS) // step_ms
    g = minutes.groupby(group, sort=True)
    out = pd.DataFrame(
        {
            "openTime": g["openTime"].first(),
            "open": g["open"].first(),
            "high": g["high"].max(),
            "low": g["low"].min(),
            "close": g["close"].last(),
            "volume": g["volume"].sum(),
            "quoteVolume": g["quoteVolume"].sum(),
            "trades": g["trades"].sum(),
            "takerBuyVolume": g["takerBuyVolume"].sum(),
        }
    )
    return out.reset_index(drop=True)


def kline_text(frame: pd.DataFrame, step_ms: int, header: str | None = KLINE_HEADER) -> str:
    """Archive kline rows of twelve fields. Field 10 is the taker-buy volume times the close, so XS2's ratio is 1."""
    columns = [frame[name].tolist() for name in BAR_COLUMNS]
    lines = [] if header is None else [header]
    for t, o, h, lo, c, v, q, n, b in zip(*columns, strict=True):
        lines.append(f"{t},{o!r},{h!r},{lo!r},{c!r},{v!r},{t + step_ms - 1},{q!r},{n!r},{b!r},{b * c!r},0")
    return "\n".join(lines) + "\n"


@dataclass
class PullFile:
    """One file of a synthetic pull: text is zipped, bytes are written as they are (the garbage of the seal test)."""

    symbol: str
    period: str
    text: str | bytes


def write_pull(
    directory: Path, dataset: str, files: Sequence[PullFile], repeat: Sequence[tuple[str, str]] = ()
) -> Path:
    """A pull folder: plan, manifest, sums and zips. `repeat` lists a (symbol, period) manifest line a second time."""
    interval = dataset.split("-")[1]
    directory.mkdir(parents=True, exist_ok=True)
    symbols = sorted({f.symbol for f in files})
    plan = {"dataset": dataset, "historyEnd": HISTORY_END, "symbols": [{"symbol": s, "flags": []} for s in symbols]}
    manifest: list[dict[str, str]] = []
    sums: list[str] = []
    keys: dict[tuple[str, str], str] = {}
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
        keys[(f.symbol, f.period)] = key
        manifest.append({"key": key, "symbol": f.symbol, "period": f.period})
        sums.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  zips/{key}\n")
    for symbol, period in repeat:
        manifest.append({"key": keys[(symbol, period)], "symbol": symbol, "period": period})
    (directory / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (directory / "manifest.jsonl").write_text("".join(json.dumps(m) + "\n" for m in manifest), encoding="utf-8")
    (directory / "SHA256SUMS").write_text("".join(sums), encoding="utf-8")
    return directory


EXPORT_NAMES = {
    "openTime": "t",
    "open": "o",
    "high": "h",
    "low": "l",
    "close": "c",
    "volume": "v",
    "quoteVolume": "qv",
    "trades": "n",
    "takerBuyVolume": "tbv",
}


def write_export(directory: Path, perp: dict[str, pd.DataFrame]) -> Path:
    """An export folder with `perp/<symbol>/1h.jsonl.gz` and `1d.jsonl.gz` (the 1d file is the aggregate of the 1h)."""
    files: list[dict[str, str]] = []
    for symbol, hourly_frame in perp.items():
        for timeframe in ("1h", "1d"):
            frame = hourly_frame if timeframe == "1h" else resample(hourly_frame, "1h", "1d")[0]
            relative = f"perp/{symbol}/{timeframe}.jsonl.gz"
            path = directory / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(path, "wt", encoding="utf-8") as handle:
                for row in frame.rename(columns=EXPORT_NAMES).to_dict("records"):
                    handle.write(json.dumps(row) + "\n")
            files.append({"path": relative, "sha256": r4_data.sha256_file(path)})
    manifest = {"datasetHash": r4_data.dataset_hash_of(files), "files": files}
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return directory


@dataclass(frozen=True)
class CoinSpec:
    symbol: str
    scale: float
    spikes: dict[int, str]
    seed: int
    drops: tuple[int, ...] = ()
    export_high: dict[int, float] = field(default_factory=dict)
    repeat_minute_entry: bool = False


SPECS = (
    CoinSpec(
        BTC,
        1.0,
        {30: "up", 100: "up", 130: "down", 500: "up"},
        37_200,
        drops=(425, 3010, 3011, 3012, 14_500),
        export_high={190: 100.75},
    ),
    CoinSpec(ETH, 0.5, {45: "down", 101: "up", 500: "down"}, 37_201, drops=(6090,), repeat_minute_entry=True),
)


def build_world(root: Path, specs: Sequence[CoinSpec] = SPECS) -> dict[str, Path]:
    """The three pulls and the export. The folders are named differently from their datasets."""
    minute_files: list[PullFile] = []
    hour_files: list[PullFile] = []
    day_files: list[PullFile] = []
    export_frames: dict[str, pd.DataFrame] = {}
    repeats: list[tuple[str, str]] = []
    for spec in specs:
        full = minute_frame(spec.scale, spec.spikes, spec.seed)
        hourly = aggregate(full, HOUR_MS)
        daily = resample(hourly, "1h", "1d")[0]
        kept = full.drop(index=list(spec.drops)).reset_index(drop=True)
        minute_files += [
            PullFile(spec.symbol, "2024-12", kline_text(kept, MINUTE_MS)),
            PullFile(spec.symbol, "2025-01", GARBAGE),
        ]
        hour_files += [
            PullFile(spec.symbol, "2024-12", kline_text(hourly, HOUR_MS)),
            PullFile(spec.symbol, "2025-01", GARBAGE),
        ]
        day_files += [
            PullFile(spec.symbol, "2024-12", kline_text(daily, DAY_MS)),
            PullFile(spec.symbol, "2025-01", GARBAGE),
        ]
        exported = hourly.copy()
        for hour, value in spec.export_high.items():
            exported.loc[hour, "high"] = value
        export_frames[spec.symbol] = exported
        if spec.repeat_minute_entry:
            repeats.append((spec.symbol, "2024-12"))
    return {
        "um-1h": write_pull(root / "hourly-pull", "um-1h", hour_files),
        "um-1d": write_pull(root / "daily-pull", "um-1d", day_files),
        "um-1m": write_pull(root / "t30-um-1m", "um-1m", minute_files, repeats),
        "export": write_export(root / "export-copy", export_frames),
    }


# ---- running the command ----


@dataclass
class Run:
    code: int
    stdout: str
    stderr: str


def run_main(argv: Sequence[str]) -> Run:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = stage0.main(list(argv))
    return Run(code, out.getvalue(), err.getvalue())


def count_argv(paths: dict[str, Path], out: Path) -> list[str]:
    return [
        "count",
        "--um-1h",
        str(paths["um-1h"]),
        "--um-1d",
        str(paths["um-1d"]),
        "--um-1m",
        str(paths["um-1m"]),
        "--export",
        str(paths["export"]),
        "--out",
        str(out),
    ]


def apply_study_patches(mp: pytest.MonkeyPatch) -> None:
    """The two coins, the lookbacks (3, 5) and M = 3, so that the hand counts above hold."""
    mp.setattr(stage0, "SIGNAL_COINS", (BTC, ETH))
    mp.setattr(ab1_signals, "LOOKBACKS", TEST_LOOKBACKS)
    mp.setattr(ab1_signals, "M_REFERENCE", TEST_M)


@dataclass
class Counted:
    paths: dict[str, Path]
    out: Path
    run: Run
    doc: dict[str, Any]
    json_bytes: bytes
    markdown: str


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    return build_world(tmp_path_factory.mktemp("ab1-stage0-world"))


@pytest.fixture(scope="module")
def counted(world: dict[str, Path], tmp_path_factory: pytest.TempPathFactory) -> Counted:
    out = tmp_path_factory.mktemp("ab1-stage0-out") / "count"
    with pytest.MonkeyPatch.context() as mp:
        apply_study_patches(mp)
        run = run_main(count_argv(world, out))
    assert run.code == 0, run.stderr
    json_bytes = (out / "stage0.json").read_bytes()
    return Counted(world, out, run, json.loads(json_bytes), json_bytes, (out / "stage0.md").read_text(encoding="utf-8"))


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---- 1. the minute counts, the files of each pull, the fingerprints ----


def test_1_minute_counts_equal_hand_counts(counted: Counted) -> None:
    doc = counted.doc
    assert doc["schema"] == "ab1-stage0-1"
    assert doc["marking"] == MARKING
    assert doc["coins"] == [BTC, ETH]
    assert doc["lookbacks"] == [3, 5]
    assert doc["referenceMin"] == TEST_M
    last_open = START_MS + (MINUTES - 1) * MINUTE_MS
    # BTC: 31,680 minutes less the five dropped (425, 3010, 3011, 3012, 14500) = 31,675 rows. Five minutes are missing
    # between the first and the last. Minute 425 is on day 0, minutes 3010 to 3012 are on day 2 (2880 to 4319), minute
    # 14500 is on day 10 (14400 to 15839): three days. One garbage file for 2025-01 is dropped as sealed.
    assert doc["perCoin"][BTC]["minutes"] == {
        "inPull": True,
        "rows": 31_675,
        "firstOpen": START_MS,
        "lastOpen": last_open,
        "missingMinutes": 5,
        "missingDays": 3,
        "offGridRows": 0,
        "sealedFiles": 1,
        "sealedRows": 0,
        "afterEndRows": 0,
        "duplicateRows": 0,
        "conflicts": 0,
    }
    # ETH: one minute dropped (6090, day 4) = 31,679 rows. Its December file is listed twice in the manifest, so the
    # reader sees it twice: 31,679 repeated rows, all equal to the kept ones, so no conflict.
    assert doc["perCoin"][ETH]["minutes"] == {
        "inPull": True,
        "rows": 31_679,
        "firstOpen": START_MS,
        "lastOpen": last_open,
        "missingMinutes": 1,
        "missingDays": 1,
        "offGridRows": 0,
        "sealedFiles": 1,
        "sealedRows": 0,
        "afterEndRows": 0,
        "duplicateRows": 31_679,
        "conflicts": 0,
    }


def test_1_files_of_each_pull_come_from_the_manifest(counted: Counted) -> None:
    plain = {"entries": 2, "distinctKeys": 2, "distinctPeriods": 2, "droppedSealed": 1}
    # Every pull lists the December file and the 2025-01 file of each coin. ETH's um-1m manifest lists December twice:
    # three entries, two distinct keys and two distinct periods, one entry dropped as sealed.
    twice = {"entries": 3, "distinctKeys": 2, "distinctPeriods": 2, "droppedSealed": 1}
    assert counted.doc["perCoin"][BTC]["pullFiles"] == {"um-1h": plain, "um-1d": plain, "um-1m": plain}
    assert counted.doc["perCoin"][ETH]["pullFiles"] == {"um-1h": plain, "um-1d": plain, "um-1m": twice}


def test_1_the_folders_are_not_named_like_their_datasets_and_the_fingerprints_are_hashes(counted: Counted) -> None:
    assert counted.paths["um-1m"].name == "t30-um-1m"
    assert counted.paths["um-1h"].name != "um-1h"
    doc = counted.doc
    assert set(doc["fingerprints"]) == {"um-1h", "um-1d", "um-1m", "export"}
    for dataset in ("um-1h", "um-1d", "um-1m"):
        folder = counted.paths[dataset]
        assert doc["fingerprints"][dataset] == {
            "manifestSha256": sha256_of(folder / "manifest.jsonl"),
            "sumsSha256": sha256_of(folder / "SHA256SUMS"),
        }
    export_manifest = counted.paths["export"] / "manifest.json"
    assert doc["fingerprints"]["export"] == {
        "manifestSha256": sha256_of(export_manifest),
        "datasetHash": json.loads(export_manifest.read_text(encoding="utf-8"))["datasetHash"],
    }
    assert doc["arguments"] == {
        "export": str(counted.paths["export"]),
        "um1d": str(counted.paths["um-1d"]),
        "um1h": str(counted.paths["um-1h"]),
        "um1m": str(counted.paths["um-1m"]),
    }
    assert stat.S_IMODE(counted.out.stat().st_mode) == 0o700


def test_1_the_log_has_one_line_per_step_with_a_time_and_the_peak_memory(counted: Counted) -> None:
    lines = (counted.out / "stage0.log").read_text(encoding="utf-8").splitlines()
    pattern = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z peak \d+ MB step [\w-]+( coin [A-Z]+)?$")
    assert all(pattern.fullmatch(line) for line in lines)
    # setup, fingerprints, 2 coins x (minutes, pull-files, field9, 3 x (bars, profiles)) = 18, 3 timeframes x 2
    # lookbacks = 6 events steps, pooling, write, done: 1 + 1 + 18 + 6 + 1 + 1 + 1 = 29
    assert len(lines) == 29
    assert lines[0].endswith("step setup")
    assert lines[-1].endswith("step done")


# ---- 2. field 9 classes, by hand, and the duplicate minute ----


def minute_row(k: int, v: str, b: str, q: str, tq: str, *, day: int = 0) -> str:
    """A row of twelve fields at minute k of day `day`: volume v, taker-buy b, quote volume q, field 10 tq."""
    t = START_MS + day * DAY_MS + k * MINUTE_MS
    return ",".join([str(t), "10", "10", "10", "10", v, str(t + 59_999), q, "5", b, tq, "0"])


GOOD = ("10", "4", "100", "40")  # volume, taker-buy, quote volume, field 10: ratio (4 * 100) / (10 * 40) = 1


def test_2_field9_classes_and_a_minute_held_by_two_files_counted_once_from_the_first(tmp_path: Path) -> None:
    monthly_rows = [
        minute_row(0, "0", "0", "0", "0"),  # volumeZero
        minute_row(1, "-5", "0", "100", "40"),  # volumeOther (a negative volume is neither 0 nor above 0)
        minute_row(2, "10", "", "100", "40"),  # tbiMissing (blank field 9)
        minute_row(3, "10", "-1", "100", "40"),  # tbiNegative
        minute_row(4, "10", "0", "100", "40"),  # tbiZero
        minute_row(5, "10", "10", "100", "40"),  # tbiEqualVolume
        minute_row(6, "10", "11", "100", "40"),  # tbiAboveVolume
        minute_row(7, "10", "4", "100", ""),  # field10Absent (blank field 10)
        minute_row(8, "10", "4", "100", "0"),  # field10NotPositive
        minute_row(9, "10", "4", "0", "40"),  # quoteVolumeUnusable (quote volume 0, field 10 positive)
        minute_row(10, "10", "4", "100", "100"),  # field10RatioOutside: (4 * 100) / (10 * 100) = 0.4
        minute_row(11, "10", "4", *GOOD[2:]),  # confirming: ratio 1
    ]
    # The daily file of day 1 holds minute 0 again (a confirming row, which must NOT replace the volumeZero row of the
    # monthly file, the first file in manifest order) and a new minute 12. The file of day 2 has another name line and
    # one new minute (day 1, minute 0 of the next day).
    daily_one = [minute_row(0, *GOOD), minute_row(12, *GOOD)]
    daily_two = [minute_row(0, *GOOD, day=1)]
    files = [
        PullFile(BTC, "2024-12", "\n".join([KLINE_HEADER, *monthly_rows]) + "\n"),
        PullFile(BTC, "2024-12-01", "\n".join(daily_one) + "\n"),
        PullFile(BTC, "2024-12-02", "\n".join(["open_time,price", *daily_two]) + "\n"),
        PullFile(BTC, "2025-01", GARBAGE),
    ]
    pull = pulls.open_pull(write_pull(tmp_path / "minutes", "um-1m", files))
    result = stage0.read_field9(pull, BTC)
    # rows kept: 12 monthly + minute 12 + the next day's minute = 14, with one repeated minute (the copy of minute 0).
    # barRows (volume above 0): rows 2 to 11 of the monthly file (10) + 2 new rows = 12. volumeZero 1, volumeOther 1.
    # tbiUsable: rows 7 to 11 (5) + 2 new rows = 7. Not confirming: absent 1 + not positive 1 + unusable quote 1 + ratio
    # outside 1 = 4.
    assert result.classes == {
        "rows": 14,
        "volumeZero": 1,
        "volumeOther": 1,
        "barRows": 12,
        "tbiMissing": 1,
        "tbiNegative": 1,
        "tbiZero": 1,
        "tbiEqualVolume": 1,
        "tbiAboveVolume": 1,
        "tbiUsable": 7,
        "field10Absent": 1,
        "field10NotPositive": 1,
        "quoteVolumeUnusable": 1,
        "field10RatioOutside": 1,
        "field10NotConfirming": 4,
    }
    assert result.duplicates == 1
    assert result.off_grid == 0
    # three unsealed files read (the garbage 2025-01 file is not): one with the expected name line, one with another
    # name line, one with none. Data rows read: 12 + 2 + 1 = 15.
    assert (result.files_read, result.header_expected, result.header_other, result.header_none) == (3, 1, 1, 1)
    assert (result.rows_read, result.rows_cut, result.field_count_not_12) == (15, 0, 0)
    assert xs2.field9_confirmed(result.classes["field10NotConfirming"], result.classes["barRows"]) is False


def test_2_field9_pooled_over_the_world_is_confirmed(counted: Counted) -> None:
    field9 = counted.doc["field9"]
    # Every minute row has 0 < taker-buy < volume and field 10 = taker-buy * close, so the ratio is 1: nothing is not
    # confirming. Unique minutes: BTC 31,675 + ETH 31,679 = 63,354. ETH's December file is read twice, 31,679 repeats.
    assert field9["field9Confirmed"] is True
    assert field9["barRows"] == 63_354
    assert field9["notConfirming"] == 0
    assert field9["classes"] == {
        "rows": 63_354,
        "volumeZero": 0,
        "volumeOther": 0,
        "barRows": 63_354,
        "tbiMissing": 0,
        "tbiNegative": 0,
        "tbiZero": 0,
        "tbiEqualVolume": 0,
        "tbiAboveVolume": 0,
        "tbiUsable": 63_354,
        "field10Absent": 0,
        "field10NotPositive": 0,
        "quoteVolumeUnusable": 0,
        "field10RatioOutside": 0,
        "field10NotConfirming": 0,
        "duplicates": 31_679,
        "offGrid": 0,
    }
    # files read: BTC 1, ETH 2 (the same key twice). Rows read: 31,675 + 2 * 31,679 = 95,033. All have a name line.
    assert field9["files"] == {"read": 3, "rowsRead": 95_033, "rowsCut": 0, "fieldCountNot12": 0}
    assert field9["headers"] == {"expected": 3, "other": 0, "none": 0}


# ---- 3. THE SEAL ----


class SpyZip(zipfile.ZipFile):
    recorded: list[str] = []

    def __init__(self, file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> None:
        if mode == "r" and isinstance(file, str | os.PathLike):
            SpyZip.recorded.append(os.fsdecode(file))
        super().__init__(file, mode, *args, **kwargs)


def test_3_the_seal_no_path_of_a_sealed_period_reaches_a_reader(
    world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for dataset in ("um-1h", "um-1d", "um-1m"):
        garbage = sorted((world[dataset] / "zips").rglob("*2025-01.zip"))
        assert len(garbage) == 2  # one per coin, written as bytes that are not a zip file
        assert all(path.read_bytes() == GARBAGE for path in garbage)
    apply_study_patches(monkeypatch)
    recorded: list[str] = []
    SpyZip.recorded = recorded
    real_open = builtins.open
    real_counts = xs2.read_kline_file_counts

    def spy_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(file, str | bytes | os.PathLike):
            recorded.append(os.fsdecode(file))
        return real_open(file, *args, **kwargs)

    def spy_counts(path: Path, label: str) -> Any:
        recorded.append(os.fsdecode(path))
        return real_counts(path, label)

    monkeypatch.setattr(xs2, "read_kline_file_counts", spy_counts)
    monkeypatch.setattr(zipfile, "ZipFile", SpyZip)
    monkeypatch.setattr(builtins, "open", spy_open)
    monkeypatch.setattr(io, "open", spy_open)
    out = tmp_path / "out"
    out.mkdir()  # an empty folder is accepted
    run = run_main(count_argv(world, out))
    monkeypatch.undo()
    assert run.code == 0, run.stderr
    # the spies saw the reads of the unsealed files, so a missing sealed path is not a missing spy
    assert any(Path(p).name == f"{BTC}-1m-2024-12.zip" for p in recorded)
    assert any(Path(p).name == f"{ETH}-1h-2024-12.zip" for p in recorded)
    assert any(Path(p).name == f"{BTC}-1d-2024-12.zip" for p in recorded)
    sealed = [p for p in recorded if SEALED_NAME.search(Path(p).name)]
    assert sealed == []
    assert stat.S_IMODE(out.stat().st_mode) == 0o700


def test_3_the_module_source_holds_no_listing_call() -> None:
    source = Path(stage0.__file__).read_text(encoding="utf-8")
    for word in ("glob", "listdir", "walk(", "iterdir"):
        assert word not in source


# ---- 4. flow-usable counts and their reasons ----


def bars_of(counted: Counted, symbol: str, timeframe: str) -> dict[str, Any]:
    return counted.doc["perCoin"][symbol]["bars"][timeframe]


NO_REASON = {"missing_minutes": 0, "bad_minute": 0, "range_unequal": 0, "volume_unequal": 0, "flat": 0}
# The open time of the last cell bar of each timeframe: the first bar opens at START_MS, there are 528 hourly bars (last
# index 527), 132 bars of 4 hours (last index 131) and 22 daily bars (last index 21).
LAST_BAR_OPEN = {"1h": START_MS + 527 * HOUR_MS, "4h": START_MS + 131 * 4 * HOUR_MS, "1d": START_MS + 21 * DAY_MS}


def window_counts(timeframe: str, *, near: int = 0) -> dict[str, Any]:
    """The five window keys of a coin in the world. Both coins have a minute row at START_MS (minute 0 is dropped by
    neither) and at the last minute (index 31,679), so no bar lies before the first or after the last minute row: 0 and
    0. The one changed high (BTC, 1h, hour 190) is 0.25 under 101, far outside 1e-9 relative: `near` stays 0."""
    return {
        "firstOpen": str(START_MS),
        "lastOpen": str(LAST_BAR_OPEN[timeframe]),
        "beforeFirstMinute": 0,
        "afterLastMinute": 0,
        "rangeUnequalNear": near,
    }


def test_4_btc_bars_a_missing_minute_a_changed_high_and_clean_bars(counted: Counted) -> None:
    # 1h: 528 bars. Hours 7, 50 and 241 lose a minute (missing_minutes 3). Hour 190's export high is 100.75 where the
    # minutes reach 101 (range_unequal 1). Usable: 528 - 4 = 524. The export replaces every pulled bar, one differs.
    assert bars_of(counted, BTC, "1h") == {
        **window_counts("1h"),
        "bars": 528,
        "usable": 524,
        "reasons": {**NO_REASON, "missing_minutes": 3, "range_unequal": 1},
        "overlayPulled": 528,
        "overlayReplaced": 528,
        "overlayDiffer": 1,
        "droppedFlat": 0,
        "missingSteps": 0,
        "missingDays": 0,
        "badBars": 0,
    }
    # 4h: built from the overlaid hours, 132 bars. The three missing minutes fall in bars 1, 12 and 60. The 100.75 high
    # sits in bar 47 beside three hours that reach 101, so the 4h high is 101 and the bar is clean. Usable 129. The
    # overlay counts are those of the hourly series.
    assert bars_of(counted, BTC, "4h") == {
        **window_counts("4h"),
        "bars": 132,
        "usable": 129,
        "reasons": {**NO_REASON, "missing_minutes": 3},
        "overlayPulled": 528,
        "overlayReplaced": 528,
        "overlayDiffer": 1,
        "droppedFlat": 0,
        "missingSteps": 0,
        "missingDays": 0,
        "badBars": 0,
    }
    # 1d: 22 bars. The missing minutes fall on days 0, 2 and 10. The export's daily bar of day 7 still has the high 101
    # (the day's other hours reach it), so nothing differs. Usable 19.
    assert bars_of(counted, BTC, "1d") == {
        **window_counts("1d"),
        "bars": 22,
        "usable": 19,
        "reasons": {**NO_REASON, "missing_minutes": 3},
        "overlayPulled": 22,
        "overlayReplaced": 22,
        "overlayDiffer": 0,
        "droppedFlat": 0,
        "missingSteps": 0,
        "missingDays": 0,
        "badBars": 0,
    }


def test_4_eth_bars_one_missing_minute_in_a_spike_hour(counted: Counted) -> None:
    # ETH loses minute 6090: hour 101, 4h bar 25, day 4. One unusable bar at each timeframe, no overlay difference.
    for timeframe, bars, usable, replaced in (("1h", 528, 527, 528), ("4h", 132, 131, 528), ("1d", 22, 21, 22)):
        assert bars_of(counted, ETH, timeframe) == {
            **window_counts(timeframe),
            "bars": bars,
            "usable": usable,
            "reasons": {**NO_REASON, "missing_minutes": 1},
            "overlayPulled": replaced,
            "overlayReplaced": replaced,
            "overlayDiffer": 0,
            "droppedFlat": 0,
            "missingSteps": 0,
            "missingDays": 0,
            "badBars": 0,
        }


def test_4_pooled_bars(counted: Counted) -> None:
    # bars: 2 x 528, 2 x 132, 2 x 22. Usable: 524 + 527, 129 + 131, 19 + 21. Missing minutes: 3 + 1 at each
    # timeframe, and the one range_unequal bar of BTC at 1h. The three window counts are the sums of two coins that each
    # have 0, 0 and 0 (no bar before the first or after the last minute row, the changed high is not near): 0, 0, 0. The
    # two open-time strings are not pooled.
    window = {"beforeFirstMinute": 0, "afterLastMinute": 0, "rangeUnequalNear": 0}
    assert counted.doc["barsPooled"] == {
        "1h": {
            "bars": 1056,
            "usable": 1051,
            "reasons": {**NO_REASON, "missing_minutes": 4, "range_unequal": 1},
            **window,
        },
        "4h": {"bars": 264, "usable": 260, "reasons": {**NO_REASON, "missing_minutes": 4}, **window},
        "1d": {"bars": 44, "usable": 40, "reasons": {**NO_REASON, "missing_minutes": 4}, **window},
    }


# Hand-built frames for the window counts. A bar here is three minutes long, which `ab1_profile.build_profiles` allows
# (any positive multiple of one minute). Every minute has open and close 100, volume 1 and taker-buy volume 0.5. The
# highs of the minutes of one bar are 100.5, 101, 100.5 and the lows 99.5, 99, 99.5, so the largest high is 101 and the
# smallest low is 99 in every complete bar.
SMALL_STEP = 3 * MINUTE_MS
MINUTE_HIGHS = (100.5, 101.0, 100.5)
MINUTE_LOWS = (99.5, 99.0, 99.5)
SMALL_MAX, SMALL_MIN = 101.0, 99.0
RANGE_UNEQUAL = ab1_profile.REASONS.index("range_unequal")
MISSING = ab1_profile.REASONS.index("missing_minutes")


def small_minutes(first_open: int, rows: int) -> pd.DataFrame:
    """`rows` consecutive minutes from `first_open` with the repeating high and low pattern above."""
    return pd.DataFrame(
        {
            "openTime": first_open + np.arange(rows, dtype=np.int64) * MINUTE_MS,
            "open": np.full(rows, 100.0),
            "high": np.resize(np.array(MINUTE_HIGHS), rows),
            "low": np.resize(np.array(MINUTE_LOWS), rows),
            "close": np.full(rows, 100.0),
            "volume": np.full(rows, 1.0),
            "quoteVolume": np.full(rows, 100.0),
            "trades": np.full(rows, 1.0),
            "takerBuyVolume": np.full(rows, 0.5),
        }
    )


def small_bars(first_open: int, highs: Sequence[float], lows: Sequence[float]) -> pd.DataFrame:
    """Bars of three minutes from `first_open` with the given highs and lows and the volume 3 (the sum of three)."""
    return pd.DataFrame(
        {
            "openTime": first_open + np.arange(len(highs), dtype=np.int64) * SMALL_STEP,
            "high": np.array(highs, dtype=np.float64),
            "low": np.array(lows, dtype=np.float64),
            "volume": np.full(len(highs), 3.0),
        }
    )


def small_profiles(bars: pd.DataFrame, minutes: pd.DataFrame) -> ab1_profile.Profiles:
    return ab1_profile.build_profiles(
        bars["openTime"].to_numpy(),
        bars["high"].to_numpy(),
        bars["low"].to_numpy(),
        bars["volume"].to_numpy(),
        SMALL_STEP,
        minutes,
    )


def test_4_a_high_one_ulp_off_is_range_unequal_and_near() -> None:
    # Nine minutes (three bars of three), all complete and good. Bar 0: high one ulp above the largest minute high,
    # low equal. Bar 1: low one ulp below the smallest minute low, high equal. Bar 2: high 1% above the largest minute
    # high (102.01), low equal. None of the three equals the minutes' range exactly, so each is `range_unequal`. One ulp
    # is about 1.4e-14 relative, under 1e-9: bars 0 and 1 are near. 1% is 1e-2, over 1e-9: bar 2 is not. Count 2.
    minutes = small_minutes(START_MS, 9)
    bars = small_bars(
        START_MS,
        [float(np.nextafter(SMALL_MAX, np.inf)), SMALL_MAX, SMALL_MAX * 1.01],
        [SMALL_MIN, float(np.nextafter(SMALL_MIN, -np.inf)), SMALL_MIN],
    )
    profiles = small_profiles(bars, minutes)
    assert profiles.reason.tolist() == [RANGE_UNEQUAL] * 3
    assert not profiles.usable.any()
    counts = stage0.minute_window_counts(bars, profiles, minutes, SMALL_STEP)
    assert counts == {
        "firstOpen": str(START_MS),
        "lastOpen": str(START_MS + 2 * SMALL_STEP),
        "beforeFirstMinute": 0,
        "afterLastMinute": 0,
        "rangeUnequalNear": 2,
    }
    assert stage0.NEAR_REL_TOL == 1e-9


def test_4_bars_before_and_after_the_minutes() -> None:
    # Five bars of three minutes open at START_MS + k * 3 minutes, k = 0..4 (minutes 0, 3, 6, 9, 12). The minutes start
    # at minute 6 (the open of bar 2) and run six rows to minute 11 (bar 3 is complete, bar 4 opens at minute 12, after
    # the last minute row). Before the first minute row (open below minute 6): bars 0 and 1, so 2. After the last minute
    # row (open above minute 11): bar 4, so 1. A bar that opens exactly at the first minute row is not before it, bar 3
    # opens at minute 9, below the last row. Bars 2 and 3 equal the minutes' range and volume (101, 99, 3): usable.
    # The reasons are missing_minutes for bars 0, 1 and 4. No bar is range_unequal: near 0.
    minutes = small_minutes(START_MS + 6 * MINUTE_MS, 6)
    bars = small_bars(START_MS, [SMALL_MAX] * 5, [SMALL_MIN] * 5)
    profiles = small_profiles(bars, minutes)
    assert profiles.reason.tolist() == [MISSING, MISSING, -1, -1, MISSING]
    assert profiles.usable.tolist() == [False, False, True, True, False]
    counts = stage0.minute_window_counts(bars, profiles, minutes, SMALL_STEP)
    assert counts == {
        "firstOpen": str(START_MS),
        "lastOpen": str(START_MS + 4 * SMALL_STEP),
        "beforeFirstMinute": 2,
        "afterLastMinute": 1,
        "rangeUnequalNear": 0,
    }
    # No minute row at all: every bar is before the first minute, none is after the last, and no bar is range_unequal.
    no_minutes = pd.DataFrame(
        {name: np.empty(0, dtype=np.int64 if name == "openTime" else np.float64) for name in BAR_COLUMNS}
    )
    profiles = small_profiles(bars, no_minutes)
    assert profiles.reason.tolist() == [MISSING] * 5
    assert stage0.minute_window_counts(bars, profiles, no_minutes, SMALL_STEP) == {
        "firstOpen": str(START_MS),
        "lastOpen": str(START_MS + 4 * SMALL_STEP),
        "beforeFirstMinute": 5,
        "afterLastMinute": 0,
        "rangeUnequalNear": 0,
    }
    # No bar at all: both open times are "n/a" and every count is 0.
    none = small_bars(START_MS, [], [])
    profiles = small_profiles(none, minutes)
    assert stage0.minute_window_counts(none, profiles, minutes, SMALL_STEP) == {
        "firstOpen": "n/a",
        "lastOpen": "n/a",
        "beforeFirstMinute": 0,
        "afterLastMinute": 0,
        "rangeUnequalNear": 0,
    }


# ---- 5. events and triggers, against ab1_signals called directly ----

# (events, up, down, flowUsable, abs, exh) by timeframe, worked in the module text above. The flow-usable events are the
# events on bars that kept all their minutes: 1h 6 (ETH hour 101 lost a minute), 4h 4 (ETH bar 25), 1d 2.
HAND = {
    "1h": (7, 4, 3, 6),
    "4h": (5, 3, 2, 4),
    "1d": (2, 1, 1, 2),
}
# Reference values at M = 3. 1h usable events in time order with their counts of earlier usable events (an event of
# the same hour does not count): BTC 30 (0), ETH 45 (1), BTC 100 (2), BTC 130 (3), BTC 500 (4), ETH 500 (4): defined 6,
# fewer than 3 reference values: 3. 4h: BTC 25 (0), BTC 32 (1), BTC 125 (2), ETH 125 (2): defined 4, under 3: 4. 1d:
# both events are at day 20 (0 and 0): defined 2, under 3: 2.
HAND_MEASURES = {"1h": (6, 3), "4h": (4, 4), "1d": (2, 2)}


def reference_counts(paths: dict[str, Path], timeframe: str, n: int) -> dict[str, Any]:
    """The same counts from the libraries called directly: bars, profiles, unit, events, flags and entry states."""
    pull_1h, pull_1d, pull_1m = (pulls.open_pull(paths[name]) for name in ("um-1h", "um-1d", "um-1m"))
    coins: dict[str, ab1_signals.SignalBars] = {}
    for symbol in (BTC, ETH):
        minutes = ab1_profile.load_minutes(pull_1m, symbol)
        frame = t1_bars.load_coin_bars(
            pull_1d if timeframe == "1d" else pull_1h, paths["export"], symbol, timeframe
        ).frame
        profiles = ab1_profile.build_profiles(
            frame["openTime"].to_numpy(),
            frame["high"].to_numpy(),
            frame["low"].to_numpy(),
            frame["volume"].to_numpy(),
            INTERVAL_MS[timeframe],
            minutes,
        )
        high, low, close = (frame[name].to_numpy(dtype=np.float64) for name in ("high", "low", "close"))
        coins[symbol] = ab1_signals.SignalBars(
            open_time=frame["openTime"].to_numpy(dtype=np.int64),
            high=high,
            low=low,
            close=close,
            unit=t1_signals.unit(high, low, close),
            volume=profiles.volume,
            taker=profiles.taker,
            usable=profiles.usable,
        )
    step = INTERVAL_MS[timeframe]
    found = {symbol: ab1_signals.events(bars, n) for symbol, bars in coins.items()}
    times = {symbol: bars.open_time for symbol, bars in coins.items()}
    counts: dict[str, Any] = {
        "up": sum(int(ev.up.sum()) for ev in found.values()),
        "down": sum(int(ev.down.sum()) for ev in found.values()),
        "flowUsable": sum(int(((found[s].up | found[s].down) & coins[s].usable).sum()) for s in coins),
    }
    counts["events"] = counts["up"] + counts["down"]
    for measure in ("abs", "exh"):
        flags = ab1_signals.flow_flags(found, times, step, measure)
        n_ref = np.concatenate([flags[s].n_ref for s in coins])
        counts[measure] = {
            "defined": int((n_ref >= 0).sum()),
            "underM": int(((n_ref >= 0) & (n_ref < ab1_signals.M_REFERENCE)).sum()),
        }
    counts["triggers"] = {}
    for kind in ("fp", "abs", "exh", "rt"):
        states = ab1_signals.entry_states(f"{kind}{n}", coins, step)
        counts["triggers"][kind] = sum(int(s.long.sum() + s.short.sum()) for s in states.values())
    return counts


@pytest.mark.parametrize("timeframe", TIMEFRAMES)
@pytest.mark.parametrize("n", TEST_LOOKBACKS)
def test_5_events_and_triggers_equal_ab1_signals_on_the_same_bars(
    counted: Counted, monkeypatch: pytest.MonkeyPatch, timeframe: str, n: int
) -> None:
    apply_study_patches(monkeypatch)
    cell = counted.doc["events"][timeframe][str(n)]
    assert cell == reference_counts(counted.paths, timeframe, n)
    events, up, down, usable = HAND[timeframe]
    assert (cell["events"], cell["up"], cell["down"], cell["flowUsable"]) == (events, up, down, usable)
    defined, under = HAND_MEASURES[timeframe]
    assert cell["abs"] == {"defined": defined, "underM": under}
    assert cell["exh"] == {"defined": defined, "underM": under}
    # Every event is a trigger of fp (no bar is both an up and a down event). Every close is 100: no break, no retest.
    assert cell["triggers"]["fp"] == events
    assert cell["triggers"]["rt"] == 0
    if timeframe == "1h":
        # only the three events with 3 or more reference values (BTC 130, BTC 500, ETH 500) can pass the rank rule
        assert 0 <= cell["triggers"]["abs"] <= 3
        assert 0 <= cell["triggers"]["exh"] <= 3
    else:
        assert cell["triggers"]["abs"] == 0
        assert cell["triggers"]["exh"] == 0


def test_5_the_module_has_no_copy_of_a_signal_rule_and_calls_ab1_signals() -> None:
    source = Path(stage0.__file__).read_text(encoding="utf-8")
    names = [node.name for node in ast.walk(ast.parse(source)) if isinstance(node, ast.FunctionDef | ast.ClassDef)]
    for name in names:
        assert not re.search(r"push|retest|break|rank|donchian", name, re.IGNORECASE)
    for call in ("ab1_signals.events(", "ab1_signals.flow_flags(", "ab1_signals.entry_states("):
        assert call in source
    for word in ("sliding_window_view", "RETEST_WINDOW", "insort", "bisect"):
        assert word not in source


# ---- 5b. the pooled counts on bars built without a tree, every trigger kind above 0 ----
#
# The bars below are built so that every count is known before any code runs. Price bars (high, low, close), all with
# a lookback of 5 (the window of a bar is the 5 bars before it):
#
#     flat F       (101, 99, 100)      so a window of flat bars has HH = 101 and LL = 99
#     up push      (103, 99.5, 100)    high above HH, close under HH, low above LL: a failed push up, no break
#     down push    (100.5, 97, 100)    low under LL, close over LL, high under HH: a failed push down, no break
#     break up     (103, 100, 102.5)   close over HH: a fresh Donchian break up (and no failed push, the close is over)
#     retest up    (103, 100.5, 102)   the window holds the break bar (HH = 103), so no event; low 100.5 touches the
#                                      level 101 and the close 102 is back above it: the retest trigger, long side
#     break down   (99.5, 96, 97.5)    close under LL: a fresh break down
#     retest down  (99.5, 97, 98)      high 99.5 touches the level 99, close 98 is under it: the retest trigger, short
#
# Every block is 6 flat bars and then its body (one bar for a push, two for a break and its retest), so the window of
# every body bar starts with flat bars only and a flat bar is never an event (its window has HH at least 101 and LL at
# most 99, because a window of 5 bars holds at least 3 flat bars). The blocks, in order, are
# (up push, down push, break and retest up, up push, down push, break and retest down), four times: per coin 8 up
# pushes, 8 down pushes, 4 retests long and 4 retests short. Each of the three coins starts with 24 flat bars plus its
# own number (0, 1, 2) of extra flat bars, so that no two events of two coins share a bar and the order of all events
# in time is fixed. The unit (Wilder ATR over 20 bars, from bar 19) is finite from bar 19 and the first body bar is
# bar 30.
#
# The profile of an event bar has volume in the lowest and the highest bucket only. Bucket 47 lies wholly above and
# bucket 0 wholly below the level (the level is 40 to 60 percent up the log range of the bar, far from both ends).
# With volume `P` in the bucket beyond the level and 1 in the other, taker-buy share `a` in bucket 47 and 0.5 in bucket
# 0, both measures follow from the code of `ab1_profile.beyond_many` and `ab1_signals._measures`:
#
#     r = a - 0.5 on both sides (up: 47 is beyond, a - 0.5. down: 0 is beyond, (1 - 0.5) - (1 - a) = a - 0.5)
#     s = P / (P + 1) on both sides
#
# The k-th event that is flow-usable, in time order over the three coins (k = 0, 1, ...), gets a = 0.1 + 0.8 k / U and
# P = U - k + 1 (U the number of flow-usable events), so r rises and s falls strictly from event to event. Every earlier
# value is then below the own r (top third of the reference set) and above the own s (bottom third), so the flow
# condition holds for every flow-usable event that has M or more earlier flow-usable events: k >= M. The events in time
# order are numbered g = 0, 1, ...; the events with g % 6 == 5 sit on bars that are not flow-usable (a NaN profile).
#
#     events: 3 coins x 16 = 48, up 24, down 24. Flow-usable: 48 - 8 (g = 5, 11, ..., 47) = 40 = U.
#     defined (each measure) = U = 40. n_ref of the k-th is k, so under M = 3 are k = 0, 1, 2: 3.
#     triggers: fp 48 (every event), abs = exh = U - M = 37, rt = 3 coins x (4 + 4) = 24.

LOOKBACK = 5
ENTRY_KINDS = ("fp", "abs", "exh", "rt")
SHAPED_COINS = ("AAAUSDT", "BBBUSDT", "CCCUSDT")
BAR_FLAT = (101.0, 99.0, 100.0)
BLOCK_BARS = {
    "up": ((103.0, 99.5, 100.0),),
    "down": ((100.5, 97.0, 100.0),),
    "break_up": ((103.0, 100.0, 102.5), (103.0, 100.5, 102.0)),
    "break_down": ((99.5, 96.0, 97.5), (99.5, 97.0, 98.0)),
}
BLOCK_ORDER = ("up", "down", "break_up", "up", "down", "break_down") * 4
FLAT_BEFORE = 6
WARMUP = 24
BUCKETS = ab1_profile.K


def shaped_prices(extra: int) -> tuple[np.ndarray, list[tuple[int, str]]]:
    """The (high, low, close) rows of one coin as an array of shape (m, 3), and its events as (bar index, side)."""
    rows = [BAR_FLAT] * (WARMUP + extra)
    events: list[tuple[int, str]] = []
    for block in BLOCK_ORDER:
        rows += [BAR_FLAT] * FLAT_BEFORE
        if block in ("up", "down"):
            events.append((len(rows), block))
        rows += list(BLOCK_BARS[block])
    rows += [BAR_FLAT] * FLAT_BEFORE
    return np.array(rows, dtype=np.float64), events


def shaped_coins() -> tuple[dict[str, ab1_signals.SignalBars], int]:
    """The three coins with their profiles as derived above, and U, the number of flow-usable events."""
    prices = {symbol: shaped_prices(extra) for extra, symbol in enumerate(SHAPED_COINS)}
    order = sorted((bar, symbol, side) for symbol, (_rows, events) in prices.items() for bar, side in events)
    usable_events = len(order) - len(order) // 6  # g % 6 == 5 is not flow-usable
    rank_of: dict[tuple[str, int], tuple[int, str]] = {}
    rank = 0
    for g, (bar, symbol, side) in enumerate(order):
        if g % 6 != 5:
            rank_of[(symbol, bar)] = (rank, side)
            rank += 1
    assert rank == usable_events
    coins: dict[str, ab1_signals.SignalBars] = {}
    for index, (symbol, (rows, events)) in enumerate(prices.items()):
        m = rows.shape[0]
        # The profile of a bar that carries no event is never read by a measure. It is seeded noise, to show that.
        rng = np.random.default_rng(37_220 + index)
        volume = rng.uniform(0.5, 1.5, size=(m, BUCKETS))
        taker = volume * 0.5
        usable = np.ones(m, dtype=bool)
        for bar, _side in events:
            if (symbol, bar) not in rank_of:
                usable[bar] = False
                volume[bar] = np.nan
                taker[bar] = np.nan
        for (name, bar), (k, side) in rank_of.items():
            if name != symbol:
                continue
            share = 0.1 + 0.8 * k / usable_events
            beyond = float(usable_events - k + 1)
            high_bucket, low_bucket = (beyond, 1.0) if side == "up" else (1.0, beyond)
            volume[bar] = 0.0
            taker[bar] = 0.0
            volume[bar, BUCKETS - 1], volume[bar, 0] = high_bucket, low_bucket
            taker[bar, BUCKETS - 1], taker[bar, 0] = share * high_bucket, 0.5 * low_bucket
        high, low, close = rows[:, 0], rows[:, 1], rows[:, 2]
        coins[symbol] = ab1_signals.SignalBars(
            open_time=START_MS + np.arange(m, dtype=np.int64) * HOUR_MS,
            high=high,
            low=low,
            close=close,
            unit=t1_signals.unit(high, low, close),
            volume=volume,
            taker=taker,
            usable=usable,
        )
    return coins, usable_events


def direct_counts(coins: dict[str, ab1_signals.SignalBars], step_ms: int, n: int) -> dict[str, Any]:
    """The pooled counts from `ab1_signals` called directly. Triggers are taken per coin and per side, then added."""
    found = {symbol: ab1_signals.events(bars, n) for symbol, bars in coins.items()}
    times = {symbol: bars.open_time for symbol, bars in coins.items()}
    counts: dict[str, Any] = {
        "up": sum(int(ev.up.sum()) for ev in found.values()),
        "down": sum(int(ev.down.sum()) for ev in found.values()),
        "flowUsable": sum(int(((found[s].up | found[s].down) & coins[s].usable).sum()) for s in coins),
    }
    counts["events"] = counts["up"] + counts["down"]
    for measure in ("abs", "exh"):
        flags = ab1_signals.flow_flags(found, times, step_ms, measure)
        n_ref = np.concatenate([flags[s].n_ref for s in coins])
        counts[measure] = {
            "defined": int((n_ref >= 0).sum()),
            "underM": int(((n_ref >= 0) & (n_ref < ab1_signals.M_REFERENCE)).sum()),
        }
    counts["triggers"] = {}
    for kind in ENTRY_KINDS:
        states = ab1_signals.entry_states(f"{kind}{n}", coins, step_ms)
        counts["triggers"][kind] = sum(int(s.long.sum()) + int(s.short.sum()) for s in states.values())
    return counts


def test_5_pooled_counts_with_every_trigger_kind_above_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ab1_signals, "M_REFERENCE", TEST_M)
    coins, usable_events = shaped_coins()
    assert usable_events == 40
    counts = stage0.pooled_event_counts(coins, HOUR_MS, LOOKBACK)
    # every kind of trigger is above 0, and both measures are defined on more events than have fewer than M references
    assert all(counts["triggers"][kind] > 0 for kind in ENTRY_KINDS)
    assert counts["abs"]["defined"] > counts["abs"]["underM"]
    assert counts["exh"]["defined"] > counts["exh"]["underM"]
    # equal to the libraries called directly, with the triggers taken per coin and per side and added
    assert counts == direct_counts(coins, HOUR_MS, LOOKBACK)
    # and to the counts worked out above
    assert (counts["events"], counts["up"], counts["down"], counts["flowUsable"]) == (48, 24, 24, 40)
    assert counts["abs"] == {"defined": 40, "underM": 3}
    assert counts["exh"] == {"defined": 40, "underM": 3}
    assert counts["triggers"] == {"fp": 48, "abs": 37, "exh": 37, "rt": 24}
    # the same dictionary whatever the order of the coins
    reversed_coins = dict(reversed(list(coins.items())))
    assert list(reversed_coins) != list(coins)
    assert stage0.pooled_event_counts(reversed_coins, HOUR_MS, LOOKBACK) == counts


def random_walk_coin(seed: int, bars: int = 400) -> ab1_signals.SignalBars:
    """Seeded random-walk bars with a random profile on about nine bars in ten (a NaN row on the others)."""
    rng = np.random.default_rng(seed)
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.01, size=bars)))
    previous = np.concatenate(([100.0], close[:-1]))
    high = np.maximum(previous, close) * np.exp(np.abs(rng.normal(0.0, 0.006, size=bars)))
    low = np.minimum(previous, close) * np.exp(-np.abs(rng.normal(0.0, 0.006, size=bars)))
    volume = rng.uniform(0.5, 1.5, size=(bars, BUCKETS))
    taker = volume * rng.uniform(0.2, 0.8, size=(bars, BUCKETS))
    usable = rng.uniform(size=bars) < 0.9
    volume[~usable] = np.nan
    taker[~usable] = np.nan
    return ab1_signals.SignalBars(
        open_time=START_MS + np.arange(bars, dtype=np.int64) * HOUR_MS,
        high=high,
        low=low,
        close=close,
        unit=t1_signals.unit(high, low, close),
        volume=volume,
        taker=taker,
        usable=usable,
    )


@pytest.mark.parametrize("n", [3, 5])
def test_5_pooled_counts_equal_ab1_signals_on_seeded_random_walks(monkeypatch: pytest.MonkeyPatch, n: int) -> None:
    # Three coins of 400 bars from the seeds 37,210 to 37,212. The counts are whatever the series give: the claim is
    # that the pooled counts equal the libraries called directly and do not depend on the order of the coins.
    monkeypatch.setattr(ab1_signals, "M_REFERENCE", TEST_M)
    coins = {f"COIN{i}USDT": random_walk_coin(37_210 + i) for i in range(3)}
    counts = stage0.pooled_event_counts(coins, HOUR_MS, n)
    assert counts == direct_counts(coins, HOUR_MS, n)
    assert stage0.pooled_event_counts(dict(reversed(list(coins.items()))), HOUR_MS, n) == counts


# ---- 6. value discipline ----


def leaves(value: Any) -> Iterator[Any]:
    if isinstance(value, dict):
        for item in value.values():
            yield from leaves(item)
    elif isinstance(value, list):
        for item in value:
            yield from leaves(item)
    else:
        yield value


def test_6_json_leaves_are_ints_bools_and_strings_and_no_data_value_is_written(counted: Counted) -> None:
    kinds = {type(leaf) for leaf in leaves(counted.doc)}
    assert kinds <= {int, bool, str}
    assert float not in kinds
    text = counted.json_bytes.decode("utf-8") + counted.markdown
    text += (counted.out / "stage0.log").read_text(encoding="utf-8") + counted.run.stdout + counted.run.stderr
    # no number with a decimal point anywhere, and none of the prices of the world
    assert re.search(r"\d+\.\d+", counted.markdown) is None
    assert re.search(r"\d+\.\d+", (counted.out / "stage0.log").read_text(encoding="utf-8")) is None
    assert all(re.fullmatch(r"\S+ sha256 [0-9a-f]{64}", line) for line in counted.run.stdout.splitlines()[1:])
    for price in ("100.5", "99.5", "101.0", "103.0", "50.25", "100.75", "97.0"):
        assert price not in text
    assert counted.markdown.splitlines()[0] == MARKING
    assert counted.run.stdout.splitlines()[0] == MARKING
    assert len(counted.run.stdout.splitlines()) == 4  # the marking and one hash line per output file


# ---- 7. rule, by hand-written stage0.json files ----


def stage0_doc(
    *,
    field9: bool = True,
    cells: dict[tuple[str, int], dict[str, Any]] | None = None,
    lookbacks: Sequence[int] = (20, 55),
) -> dict[str, Any]:
    """A document with the keys that `count` writes. Every (timeframe, n) holds 1,000 events, all flow-usable, and 500
    triggers of every entry, unless `cells` overrides some of it."""
    cells = cells or {}
    events: dict[str, Any] = {}
    for timeframe in TIMEFRAMES:
        events[timeframe] = {}
        for n in lookbacks:
            cell = cells.get((timeframe, n), {})
            total = cell.get("events", 1000)
            usable = cell.get("flowUsable", 1000)
            events[timeframe][str(n)] = {
                "events": total,
                "up": total,
                "down": 0,
                "flowUsable": usable,
                "abs": {"defined": usable, "underM": 0},
                "exh": {"defined": usable, "underM": 0},
                "triggers": {"fp": 500, "abs": 500, "exh": 500, "rt": 500, **cell.get("triggers", {})},
            }
    return {
        "arguments": {},
        "barsPooled": {},
        "coins": [],
        "events": events,
        "field9": {
            "barRows": 1000,
            "classes": {},
            "field9Confirmed": field9,
            "files": {},
            "headers": {},
            "notConfirming": 0,
        },
        "fingerprints": {},
        "lookbacks": list(lookbacks),
        "marking": MARKING,
        "perCoin": {},
        "referenceMin": 30,
        "schema": "ab1-stage0-1",
        "timeframes": list(TIMEFRAMES),
    }


def run_rule(tmp_path: Path, document: dict[str, Any], name: str = "case") -> tuple[Run, Path]:
    folder = tmp_path / f"{name}-in"
    folder.mkdir()
    (folder / "stage0.json").write_text(json.dumps(document), encoding="utf-8")
    out = tmp_path / f"{name}-verdict.json"
    return run_main(["rule", "--stage0", str(folder), "--out", str(out)]), out


def verdict_of(tmp_path: Path, document: dict[str, Any], name: str = "case") -> dict[str, Any]:
    run, out = run_rule(tmp_path, document, name)
    assert run.code == 0, run.stderr
    verdict = json.loads(out.read_text(encoding="utf-8"))
    assert verdict["schema"] == "ab1-stage0-verdict-1"
    assert verdict["marking"] == MARKING
    assert verdict["stage0Sha256"] == sha256_of(tmp_path / f"{name}-in" / "stage0.json")
    return verdict


def totals(pairs: int, baselines: int) -> dict[str, int]:
    return {
        "pairsIn": pairs,
        "cells": pairs * 4,
        "trialLines": pairs * 8,
        "baselines": baselines,
        "charged": pairs * 8 + baselines,
    }


def test_7_nothing_removed_is_195_charged(tmp_path: Path) -> None:
    verdict = verdict_of(tmp_path, stage0_doc())
    # 8 entries x 3 timeframes = 24 pairs, x 4 exits = 96 cells, x 2 = 192 trial lines, 3 baselines: 195
    assert verdict["totals"] == {"pairsIn": 24, "cells": 96, "trialLines": 192, "baselines": 3, "charged": 195}
    assert all(item["status"] == "in" for by_id in verdict["entries"].values() for item in by_id.values())
    assert set(verdict["entries"]["1h"]) == {"fp20", "fp55", "abs20", "abs55", "exh20", "exh55", "rt20", "rt55"}
    assert verdict["entries"]["1h"]["abs20"] == {
        "counts": {"events": 1000, "flowUsable": 1000, "triggers": 500},
        "flag": False,
        "reason": "",
        "status": "in",
    }


def test_7_field9_false_removes_the_four_flow_entries_at_every_timeframe(tmp_path: Path) -> None:
    # abs 10 triggers at one cell: rule 1 comes first, so the reason stays field 9 and not "under 100 triggers"
    document = stage0_doc(field9=False, cells={("1h", 20): {"triggers": {"abs": 10}}})
    verdict = verdict_of(tmp_path, document)
    # 12 pairs, 48 cells, 96 trial lines, 3 baselines: 99
    assert verdict["totals"] == {"pairsIn": 12, "cells": 48, "trialLines": 96, "baselines": 3, "charged": 99}
    for timeframe in TIMEFRAMES:
        for entry in ("abs20", "abs55", "exh20", "exh55"):
            item = verdict["entries"][timeframe][entry]
            assert (item["status"], item["reason"]) == ("out", "field 9 not confirmed")
        for entry in ("fp20", "fp55", "rt20", "rt55"):
            assert verdict["entries"][timeframe][entry]["status"] == "in"


def test_7_a_pair_under_half_flow_usable_loses_its_two_flow_entries_at_that_timeframe_only(tmp_path: Path) -> None:
    # 499 of 1,000 events: 2 * 499 = 998 < 1,000
    verdict = verdict_of(tmp_path, stage0_doc(cells={("4h", 20): {"flowUsable": 499}}))
    for entry in ("abs20", "exh20"):
        item = verdict["entries"]["4h"][entry]
        assert (item["status"], item["reason"]) == ("out", "under 50% of events flow-usable")
        assert item["counts"] == {"events": 1000, "flowUsable": 499, "triggers": 500}
        assert verdict["entries"]["1h"][entry]["status"] == "in"
        assert verdict["entries"]["1d"][entry]["status"] == "in"
    assert verdict["entries"]["4h"]["abs55"]["status"] == "in"
    assert verdict["entries"]["4h"]["fp20"]["status"] == "in"
    assert verdict["totals"] == totals(22, 3)  # 22 pairs, 88 cells, 176 trial lines, 3 baselines: 179


def test_7_exactly_half_stays_and_is_flagged(tmp_path: Path) -> None:
    # 500 of 1,000: 2 * 500 = 1,000 is not under 1,000, and 10 * 500 = 5,000 is under 9 * 1,000 = 9,000: flagged
    verdict = verdict_of(tmp_path, stage0_doc(cells={("1h", 20): {"flowUsable": 500}}))
    for entry in ("abs20", "exh20"):
        item = verdict["entries"]["1h"][entry]
        assert (item["status"], item["flag"]) == ("in", True)
    assert verdict["entries"]["1h"]["fp20"]["flag"] is False
    assert verdict["entries"]["1h"]["abs55"]["flag"] is False
    assert verdict["totals"]["charged"] == 195


def test_7_exactly_ninety_percent_stays_unflagged_and_just_under_is_flagged(tmp_path: Path) -> None:
    # 900 of 1,000: 10 * 900 = 9,000 is not under 9 * 1,000 = 9,000, so no flag. 899: 8,990 < 9,000, flagged.
    document = stage0_doc(cells={("1h", 20): {"flowUsable": 900}, ("1h", 55): {"flowUsable": 899}})
    verdict = verdict_of(tmp_path, document)
    assert (verdict["entries"]["1h"]["abs20"]["status"], verdict["entries"]["1h"]["abs20"]["flag"]) == ("in", False)
    assert (verdict["entries"]["1h"]["exh55"]["status"], verdict["entries"]["1h"]["exh55"]["flag"]) == ("in", True)
    assert verdict["totals"]["charged"] == 195


def test_7_no_events_removes_the_flow_entries(tmp_path: Path) -> None:
    verdict = verdict_of(tmp_path, stage0_doc(cells={("1h", 55): {"events": 0, "flowUsable": 0}}))
    for entry in ("abs55", "exh55"):
        item = verdict["entries"]["1h"][entry]
        assert (item["status"], item["reason"]) == ("out", "under 50% of events flow-usable")
    assert verdict["entries"]["1h"]["fp55"]["status"] == "in"
    assert verdict["totals"] == totals(22, 3)  # 22 pairs, 88 cells, 176 trial lines, 3 baselines: 179


def test_7_ninety_nine_triggers_leave_and_a_hundred_stay(tmp_path: Path) -> None:
    document = stage0_doc(
        cells={
            ("1h", 20): {"triggers": {"fp": 99}},
            ("1h", 55): {"triggers": {"fp": 100}},
            ("4h", 55): {"triggers": {"abs": 99}},
        }
    )
    verdict = verdict_of(tmp_path, document)
    assert (verdict["entries"]["1h"]["fp20"]["status"], verdict["entries"]["1h"]["fp20"]["reason"]) == (
        "out",
        "under 100 triggers",
    )
    assert verdict["entries"]["1h"]["fp55"]["status"] == "in"
    assert (verdict["entries"]["4h"]["abs55"]["status"], verdict["entries"]["4h"]["abs55"]["reason"]) == (
        "out",
        "under 100 triggers",
    )
    # fp20 at 1h and abs55 at 4h left: 22 pairs
    assert verdict["totals"] == totals(22, 3)  # 22 pairs, 88 cells, 176 trial lines, 3 baselines: 179


def test_7_a_timeframe_with_every_pair_out_loses_its_baseline(tmp_path: Path) -> None:
    sparse = {"fp": 99, "abs": 99, "exh": 99, "rt": 99}
    verdict = verdict_of(
        tmp_path, stage0_doc(cells={("1d", 20): {"triggers": sparse}, ("1d", 55): {"triggers": sparse}})
    )
    assert all(item["status"] == "out" for item in verdict["entries"]["1d"].values())
    # 16 pairs, 64 cells, 128 trial lines, 2 baselines: 130
    assert verdict["totals"] == {"pairsIn": 16, "cells": 64, "trialLines": 128, "baselines": 2, "charged": 130}


def test_7_rule_reads_what_count_wrote(counted: Counted, tmp_path: Path) -> None:
    # The counts of the world are tiny: every entry has under 100 triggers, so every pair leaves and no baseline stays.
    # Field 9 is confirmed. 1h n = 3: 6 of 7 events flow-usable, 100 * 6 = 600 < 90 * 7 = 630, flagged. 4h: 4 of 5,
    # 400 < 450, flagged. 1d: 2 of 2, 200 is not under 180, no flag.
    verdict = verdict_of(tmp_path, counted.doc)
    assert verdict["totals"] == totals(0, 0)
    assert verdict["field9Confirmed"] is True
    assert verdict["entries"]["1h"]["abs3"]["reason"] == "under 100 triggers"
    assert verdict["entries"]["1h"]["abs3"]["flag"] is True
    assert verdict["entries"]["4h"]["exh3"]["flag"] is True
    assert verdict["entries"]["1d"]["abs3"]["flag"] is False


# ---- 8. rule refuses what count does not write ----


def mutate(document: dict[str, Any], kind: str) -> dict[str, Any]:
    if kind == "schema":
        document["schema"] = "ab1-stage0-2"
    elif kind == "missing top key":
        del document["lookbacks"]
    elif kind == "extra top key":
        document["extra"] = 1
    elif kind == "extra nested key":
        document["events"]["1h"]["20"]["extra"] = 1
    elif kind == "missing nested key":
        del document["field9"]["files"]
    elif kind == "missing trigger":
        del document["events"]["4h"]["55"]["triggers"]["rt"]
    elif kind == "float count":
        document["events"]["1h"]["20"]["events"] = 1.5
    elif kind == "bool count":
        document["events"]["1h"]["20"]["up"] = True
    elif kind == "usable above events":
        document["events"]["1h"]["20"]["flowUsable"] = 1001
    elif kind == "confirmed not a bool":
        document["field9"]["field9Confirmed"] = 1
    return document


@pytest.mark.parametrize(
    "kind",
    [
        "schema",
        "missing top key",
        "extra top key",
        "extra nested key",
        "missing nested key",
        "missing trigger",
        "float count",
        "bool count",
        "usable above events",
        "confirmed not a bool",
    ],
)
def test_8_rule_refuses_a_stage0_json_that_count_does_not_write(tmp_path: Path, kind: str) -> None:
    run, out = run_rule(tmp_path, mutate(stage0_doc(), kind))
    assert run.code == 2
    assert run.stderr.startswith("bad input:")
    assert not out.exists()


def test_8_rule_refuses_a_missing_file_and_an_existing_output(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    out = tmp_path / "verdict.json"
    run = run_main(["rule", "--stage0", str(empty), "--out", str(out)])
    assert run.code == 2
    assert not out.exists()
    run, out = run_rule(tmp_path, stage0_doc(), "first")
    assert run.code == 0
    before = out.read_bytes()
    again = run_main(["rule", "--stage0", str(tmp_path / "first-in"), "--out", str(out)])
    assert again.code == 2
    assert out.read_bytes() == before


# ---- 9. count refuses what it should ----


def test_9_count_refuses_an_out_that_exists_and_is_not_empty(world: dict[str, Path], tmp_path: Path) -> None:
    out = tmp_path / "taken"
    out.mkdir()
    (out / "note.txt").write_text("x", encoding="utf-8")
    run = run_main(count_argv(world, out))
    assert run.code == 2
    assert run.stderr.startswith("bad input:")
    assert sorted(p.name for p in out.glob("*")) == ["note.txt"]
    taken_file = tmp_path / "a-file"
    taken_file.write_text("x", encoding="utf-8")
    assert run_main(count_argv(world, taken_file)).code == 2


@pytest.mark.parametrize("wrong", ["um-1h", "um-1d", "um-1m"])
def test_9_count_refuses_a_pull_of_the_wrong_dataset_in_any_pull_argument(
    world: dict[str, Path], tmp_path: Path, wrong: str
) -> None:
    # The folders are named hourly-pull, daily-pull and t30-um-1m, so the dataset of the plan decides. Each argument in
    # turn is given the folder of another dataset.
    paths = dict(world)
    paths[wrong] = world["um-1d"] if wrong != "um-1d" else world["um-1h"]
    out = tmp_path / "out"
    run = run_main(count_argv(paths, out))
    assert run.code == 2
    assert "another dataset" in run.stderr
    assert not out.exists()


def test_9_count_refuses_an_unreadable_pull_and_an_export_without_a_manifest(
    world: dict[str, Path], tmp_path: Path
) -> None:
    out = tmp_path / "out"
    assert run_main(count_argv({**world, "um-1m": tmp_path / "nowhere"}, out)).code == 2
    assert run_main(count_argv({**world, "export": tmp_path}, out)).code == 2
    assert not out.exists()


def late_tree(world: dict[str, Path], tmp_path: Path, dataset: str, symbol: str, period: str) -> dict[str, Path]:
    """The world with the pull of `dataset` replaced by one whose manifest lists a file of `symbol` for `period` beside
    a December file of BTCUSDT. Both zip files exist and hold bytes that are not an archive, so any read fails."""
    files = [PullFile(BTC, "2024-12", GARBAGE), PullFile(symbol, period, GARBAGE)]
    return {**world, dataset: write_pull(tmp_path / f"late-{dataset}", dataset, files)}


@pytest.mark.parametrize("period", ["2026-11", "2026-12-05"])
@pytest.mark.parametrize("dataset", ["um-1h", "um-1d", "um-1m"])
def test_9_count_refuses_a_period_at_or_after_the_end_of_history(
    world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dataset: str, period: str
) -> None:
    # 2026-11 starts exactly at the end of the sandbox's history (2026-11-01 00:00 UTC), 2026-12-05 after it. Neither is
    # dropped by name as sealed, so the refusal is the only guard. A coin of the study lists it, in one pull at a time.
    apply_study_patches(monkeypatch)
    paths = late_tree(world, tmp_path, dataset, BTC, period)
    opened: list[str] = []
    called: list[str] = []
    SpyZip.recorded = opened
    real_open = builtins.open

    def spy_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(file, str | bytes | os.PathLike):
            opened.append(os.fsdecode(file))
        return real_open(file, *args, **kwargs)

    def spy_reader(name: str) -> Any:
        def reader(*args: Any, **kwargs: Any) -> Any:
            called.append(name)
            raise AssertionError(name)

        return reader

    monkeypatch.setattr(zipfile, "ZipFile", SpyZip)
    monkeypatch.setattr(builtins, "open", spy_open)
    monkeypatch.setattr(io, "open", spy_open)
    monkeypatch.setattr(ab1_profile, "load_minutes", spy_reader("load_minutes"))
    monkeypatch.setattr(t1_bars, "load_coin_bars", spy_reader("load_coin_bars"))
    monkeypatch.setattr(xs2, "read_kline_file_counts", spy_reader("read_kline_file_counts"))
    out = tmp_path / "out"
    run = run_main(count_argv(paths, out))
    monkeypatch.undo()
    assert run.code == 2
    assert run.stderr.startswith("bad input:")
    option = "--" + dataset
    assert option in run.stderr
    assert "end of the sandbox's history" in run.stderr
    assert period not in run.stderr and str(tmp_path) not in run.stderr
    assert not out.exists()
    assert called == []
    # `opened` holds the paths given to `open` and to `zipfile.ZipFile`: no zip file of the tree was opened.
    assert [p for p in opened if p.endswith(".zip")] == []


@pytest.mark.parametrize("dataset", ["um-1h", "um-1d", "um-1m"])
def test_9_a_late_period_of_a_coin_outside_the_ten_does_not_refuse(
    world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dataset: str
) -> None:
    # XRPUSDT is not one of the two coins of the test study, so Stage 0 reads no file of it and the late period is not
    # looked at. `_setup` opens nothing but the plan and the manifest and returns the inputs. The period just under the
    # end (2026-10) of a coin of the study is sealed by name, not refused here.
    apply_study_patches(monkeypatch)
    out = tmp_path / "out"
    paths = late_tree(world, tmp_path, dataset, "XRPUSDT", "2026-12-05")
    inputs = stage0._setup(stage0.build_parser().parse_args(count_argv(paths, out)))
    assert (inputs.pull_1h.dataset, inputs.pull_1d.dataset, inputs.pull_1m.dataset) == ("um-1h", "um-1d", "um-1m")
    assert not out.exists()
    inside = late_tree(world, tmp_path / "inside", dataset, BTC, "2026-10")
    stage0._setup(stage0.build_parser().parse_args(count_argv(inside, out)))


# ---- 10. determinism ----


def test_10_two_runs_on_the_same_tree_give_the_same_stage0_json(
    counted: Counted, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    apply_study_patches(monkeypatch)
    out = tmp_path / "again"
    run = run_main(count_argv(counted.paths, out))
    assert run.code == 0, run.stderr
    assert (out / "stage0.json").read_bytes() == counted.json_bytes
    assert (out / "stage0.md").read_text(encoding="utf-8") == counted.markdown


# ---- 11. a failed step names its code locations and nothing that could be a value ----

FAILED_LINE = re.compile(r"^failed: step (\S+) coin (\S+) \((\w+) at (.+)\)$")
WHERE_PATTERN = re.compile(r"^[A-Za-z0-9_]+\.py:[0-9]+( < [A-Za-z0-9_]+\.py:[0-9]+){0,3}$")


def failing_run(world: dict[str, Path], out: Path, monkeypatch: pytest.MonkeyPatch) -> Run:
    """A `count` run in which the step `profiles-1h` of the first coin raises a ValueError that quotes values."""
    apply_study_patches(monkeypatch)

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("secret 123.456")

    monkeypatch.setattr(stage0, "profiles_of", broken)
    return run_main(count_argv(world, out))


def test_11_a_failed_step_writes_only_the_log_and_leaks_no_message(
    world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "failed"
    run = failing_run(world, out, monkeypatch)
    assert run.code == 2
    assert not (out / "stage0.json").exists()
    assert not (out / "stage0.md").exists()
    log_text = (out / "stage0.log").read_text(encoding="utf-8")
    last = log_text.splitlines()[-1]
    assert last.startswith("failed: step ")
    assert "ValueError at " in last
    assert ".py:" in last
    assert run.stderr.strip() == last
    for text in (run.stderr, run.stdout, log_text):
        assert "secret" not in text
        assert "123.456" not in text
    match = FAILED_LINE.fullmatch(last)
    assert match is not None
    assert (match.group(1), match.group(2), match.group(3)) == ("profiles-1h", BTC, "ValueError")


def test_11_the_where_text_is_up_to_four_innermost_first_file_and_line_pairs(
    world: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = failing_run(world, tmp_path / "failed", monkeypatch)
    match = FAILED_LINE.fullmatch(run.stderr.strip())
    assert match is not None
    where = match.group(4)
    assert WHERE_PATTERN.fullmatch(where) is not None
    parts = where.split(" < ")
    # innermost first: the broken function of this test file, then the module's `count_all` and its `_step`
    assert parts[0].startswith("test_sandbox_checks_ab1_stage0.py:")
    assert all(part.startswith(("test_sandbox_checks_ab1_stage0.py:", "ab1_stage0.py:")) for part in parts)
    assert "/" not in where
