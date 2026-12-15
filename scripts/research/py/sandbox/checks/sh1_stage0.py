"""SH1 Stage 0: the return-free count of the 5-minute pull for the ten signal coins, and the one rule that follows.

SANDBOX, exploration, no claim.

`count` reads the 5-minute bars of the ten signal coins from the `um-5m` pull and counts where they start and end, which
bars are bad, whether field 9 (taker-buy volume) can be trusted on 5-minute files, whether funding settlements meet a
bar open, and which hours of 5-minute bars do not add up to the `um-1h` bar of the same pull (a list of hours known to
be defective is read from `sh1_defect_hours.csv` and tied to the real files). `rule` applies the one rule of the study
brief ("The grid") to the field 9 counts. Neither command computes a return, a score or a price figure, charges a ledger
line or is a trial. Build brief 56 (draft 3) and the study brief (draft 8, "Data", "The grid", "Stage 0") govern.

    python -m sandbox.checks.sh1_stage0 count --um-5m DIR --um-1h DIR --um-funding DIR --export DIR --out DIR
    python -m sandbox.checks.sh1_stage0 rule --stage0 DIR --out FILE

Value discipline. Nothing printed or written holds a price, a volume, a return or a ratio of data values. Only counts,
open times, coin names, UTC dates and hashes are written, and no number in any JSON output is a float. The values of
high, low and volume are read as decimal text for one equality test per hour and are never stored in an output. A
failure line names the step and the coin (and, for a raw read, the file label) and shows no value. The success message
of both commands names the files and their hashes and prints no count.

The seal. A file of a pull whose period is 2025-01 or later is never passed to anything that opens it. Every list of
files here comes from `pull.files[symbol]` with every pair whose period satisfies `pulls._is_sealed_period` dropped
before any open (`ab1_stage0.unsealed_entries`), and the 5-minute bars and the funding rows are read through
`sandbox.pulls`, which leaves sealed files unopened itself. The module lists no folder and holds no folder name of a
pull or of the export: a pull is identified by the dataset of its plan.
"""

from __future__ import annotations

import argparse
import decimal
import hashlib
import json
import os
import resource
import sys
import traceback
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from sandbox import EXPLORE_END_MS, HISTORY_END_MS, pulls, runner, t1_bars
from sandbox.bars import (
    BAR_COLUMNS,
    DAY_MS,
    INTERVAL_MS,
    funding_settlement_hour,
    load_export_bars,
    parse_archive_time,
)
from sandbox.checks import ab1_stage0, xs2_flow_coverage
from sandbox.checks.c1m_coverage import unique_on_grid
from sandbox.studies.t1_time_series import SIGNAL_COINS

SCHEMA = "sh1-stage0-1"
MISSING_SCHEMA = "sh1-stage0-missing-1"
VERDICT_SCHEMA = "sh1-stage0-verdict-1"
MARKING = "SANDBOX, exploration, no claim"
OUTPUT_NAMES = ("treated-missing.json", "stage0.json", "stage0.md", "stage0.log")
NOT_AVAILABLE = "n/a"
ABSENT = "absent"

DATASET_5M = "um-5m"
DATASET_1H = "um-1h"
DATASET_FUNDING = "um-funding"
STEP_5M = INTERVAL_MS["5m"]
STEP_1H = INTERVAL_MS["1h"]
BARS_PER_HOUR = STEP_1H // STEP_5M

# The list of known defective hours (ruling R1 of the build brief): the file and the sha256 it must have. The command
# reads the list from this file only and refuses any other bytes.
DEFECT_HOURS_PATH = Path(__file__).with_name("sh1_defect_hours.csv")
DEFECT_HOURS_SHA256 = "2907a998149bd334a1c010dd1960db7120cd267c112bb2d570fe6a4f05426d1f"
DEFECT_HEADER = "symbol,hourOpenUtc"
DEFECT_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

# Field positions in an archive kline row, taken from XS2's expected name line so that they cannot drift from it.
ROW_FIELDS = xs2_flow_coverage.ROW_WIDTH
F_HIGH = xs2_flow_coverage.EXPECTED_KLINE_HEADER.index("high")
F_LOW = xs2_flow_coverage.EXPECTED_KLINE_HEADER.index("low")
F_VOLUME = xs2_flow_coverage.EXPECTED_KLINE_HEADER.index("volume")

# The relative tolerance with which `t1_bars.overlaid` judges a difference, and the one used for ruling R2.
DIFFER_RTOL = 1e-9

HOUR_CLASSES = ("knownDefect", "incomplete", "noHourBar", "reproduces", "differs")
CAUSES = ("high", "low", "volume")
REASONS = ("flatZeroVolume", "badRange", "knownDefectHour", "hourDiffers")
BAR_KEYS = (
    "rows",
    "missingSteps",
    "missingDays",
    "offGridRows",
    "flatZeroVolume",
    "rangeRefused",
    "sealedFiles",
    "sealedRows",
    "afterEndRows",
    "droppedRows",
    "duplicateRows",
    "conflicts",
)
PULL_FILE_KEYS = ("entries", "distinctKeys", "distinctPeriods", "droppedSealed")
DEFECT_KEYS = ("listedHours", "differingHours", "barsInListedHours", "defectHoursFlatInPull")
FUNDING_KEYS = (
    "settlements",
    "rawOffFiveMinuteGrid",
    "rawFarFromSettle",
    "outsideSegment",
    "insideSegment",
    "insideNoUsableBar",
)
RAW_KEYS = ("files", "rowsRead", "rowsCut", "rowsNotTwelve", "duplicates", "offGrid", "bars")

# The counts that `pulls` sets on a frame, as `(attribute, key)`.
_FRAME_COUNTS = (
    ("sealed_files", "sealedFiles"),
    ("sealed_rows", "sealedRows"),
    ("after_end_rows", "afterEndRows"),
    ("dropped_rows", "droppedRows"),
    ("duplicate_rows", "duplicateRows"),
    ("conflicts", "conflicts"),
)

# The rule of the study brief ("The grid"), fixed there before any count, not a choice of the implementer: 13 entries of
# which 4 are flow entries, 11 exits, 2 trial lines a cell (delays 0 and 1) and 1 baseline.
ENTRIES = 13
FLOW_ENTRIES = 4
EXITS = 11
LINES_PER_CELL = 2
BASELINES = 1
HELD_KEY = "sh1_short_holds_unrun"

TOP_KEYS = frozenset(
    {
        "arguments",
        "coins",
        "defectHoursFile",
        "field9",
        "fingerprints",
        "marking",
        "module",
        "perCoin",
        "pooled",
        "schema",
        "treatedMissingSha256",
    }
)
FIELD9_KEYS = frozenset({"barRows", "classes", "field10NotConfirming", "field9Confirmed", "files", "headers"})
MODULE_KEYS = frozenset({"days", "firstDate", "lastDate"})


class RefusedInput(Exception):
    """A usage or input error found before any file is read. Its message quotes no value and no path."""


class CheckFailed(Exception):
    """A check of the data that failed. Its message is never shown: a failure line names the step and the coin."""


class RawReadError(Exception):
    """A raw read of one kline file that failed. Carries the file label (the manifest key), the class name of the cause
    and the code locations where it was raised, never a message, an argument or a value."""

    def __init__(self, label: str, kind: str, where: str) -> None:
        super().__init__(f"{label} {kind} {where}")
        self.label = label
        self.kind = kind
        self.where = where


class StepFailed(Exception):
    """A step of `count` that failed. Carries the step, the coin, the class name of the cause, the code locations where
    it was raised (file base names and line numbers) and, for a raw read, the file label. Never a message or a value.

    # CHOICE: this class is mine and not `ab1_stage0.StepFailed`, because the failure line of a raw read must name the
    # file label (build brief, test 16 and the unverified items) and the AB1 class has no field for it.
    """

    def __init__(self, step: str, coin: str, kind: str, where: str, label: str = "") -> None:
        super().__init__(f"{step} {coin} {kind} {where} {label}")
        self.step = step
        self.coin = coin
        self.kind = kind
        self.where = where
        self.label = label


# ---------------------------------------------------------------------------------------------------------------------
# Log and steps
# ---------------------------------------------------------------------------------------------------------------------
# CHOICE: `_peak_mb`, `_Log`, `_code_locations`, `_step`, `_open_expected`, `_is_empty_folder`, `_sha256_of`,
# `_sums_fingerprint`, `_write_new`, `_json_text`, `_md_table` and `_utc` are copies of the private helpers of
# `ab1_stage0` (the build brief names `_refuse_late_periods`, `_sums_fingerprint` and `fingerprints` for a copy and says
# nothing of the others), with the changes noted where they are made. The public names (`unsealed_entries`,
# `pull_counts`, `CoinField9`) are imported.


def _peak_mb() -> int:
    """The peak resident memory of this process so far, in whole MB (Linux reports kilobytes, macOS bytes)."""
    scale = 1.0 / (1024.0 * 1024.0) if sys.platform == "darwin" else 1.0 / 1024.0
    return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale)


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Log:
    """The lines of `stage0.log`: one line per step with a UTC time and the peak memory so far."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def add(self, step: str, coin: str = "") -> None:
        where = f" coin {coin}" if coin else ""
        self.lines.append(f"{_stamp()} peak {_peak_mb()} MB step {step}{where}")

    def note(self, text: str) -> None:
        """A line that holds open times only (never a value)."""
        self.lines.append(f"{_stamp()} {text}")


def _code_locations(exc: BaseException) -> str:
    """The last up to 4 frames of the traceback, innermost first, each as `<file base name>:<line number>`, joined by
    " < ". No message, argument, local variable or folder is used, only code locations."""
    frames = traceback.extract_tb(exc.__traceback__)[-4:]
    return " < ".join(f"{os.path.basename(frame.filename)}:{frame.lineno}" for frame in reversed(frames))


@contextmanager
def _step(log: _Log, step: str, coin: str = "") -> Iterator[None]:
    """Run one step. A failure becomes a `StepFailed` that names the step, the coin, the class of the cause and the code
    locations of the traceback, nothing that could hold a value."""
    try:
        yield
    except RawReadError as exc:
        raise StepFailed(step, coin, exc.kind, exc.where, exc.label) from None
    except Exception as exc:
        raise StepFailed(step, coin, type(exc).__name__, _code_locations(exc)) from None
    log.add(step, coin)


def _iso(open_time: int) -> str:
    return (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=int(open_time))).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc(value: Any) -> str:
    """A time in ms as an ISO string, or "n/a" for anything that is not an integer time."""
    if isinstance(value, bool) or not isinstance(value, int):
        return NOT_AVAILABLE
    return _iso(value)


def _utc_date(open_time: int) -> str:
    return _iso(open_time)[:10]


# ---------------------------------------------------------------------------------------------------------------------
# The list of known defective hours (R1)
# ---------------------------------------------------------------------------------------------------------------------


def load_defect_hours() -> dict[str, tuple[int, ...]]:
    """The listed hours by coin, as hour open times in ms in increasing order, from `DEFECT_HOURS_PATH`.

    The file is refused unless its bytes have the sha256 `DEFECT_HOURS_SHA256`, it ends with a line feed, its first line
    is `symbol,hourOpenUtc`, every other line is a coin of `SIGNAL_COINS` and a UTC time on the hour, and no coin and
    hour is listed twice.

    # CHOICE: a coin outside `SIGNAL_COINS`, an hour that is not on the hour and a repeated row are refused, where the
    # brief says only that the sha256 is checked. The refusals only matter for a file other than the one in the package,
    # which the tests patch in.
    """
    try:
        data = DEFECT_HOURS_PATH.read_bytes()
    except OSError as exc:
        raise RefusedInput(f"the defect-hours file cannot be read ({type(exc).__name__})") from None
    if hashlib.sha256(data).hexdigest() != DEFECT_HOURS_SHA256:
        raise RefusedInput("the defect-hours file does not have the sha256 that the brief fixes")
    try:
        lines = data.decode("utf-8").split("\n")
    except UnicodeDecodeError:
        raise RefusedInput("the defect-hours file is not UTF-8") from None
    if lines[-1] != "":
        raise RefusedInput("the defect-hours file does not end with a line feed")
    lines = lines[:-1]
    if not lines or lines[0] != DEFECT_HEADER:
        raise RefusedInput("the first line of the defect-hours file is not the name line")
    rows: dict[str, list[int]] = {}
    for line in lines[1:]:
        parts = line.split(",")
        if len(parts) != 2 or parts[0] not in SIGNAL_COINS:
            raise RefusedInput("a row of the defect-hours file is not a coin of the ten and a time")
        try:
            moment = datetime.strptime(parts[1], DEFECT_TIME_FORMAT).replace(tzinfo=UTC)
        except ValueError:
            raise RefusedInput("a time of the defect-hours file is not a UTC time") from None
        hour = int(moment.timestamp()) * 1000
        if hour % STEP_1H != 0 or hour in rows.get(parts[0], ()):
            raise RefusedInput("a time of the defect-hours file is not on the hour or is listed twice")
        rows.setdefault(parts[0], []).append(hour)
    return {symbol: tuple(sorted(hours)) for symbol, hours in rows.items()}


# ---------------------------------------------------------------------------------------------------------------------
# Item 1: the 5-minute bars, through `sandbox.pulls`
# ---------------------------------------------------------------------------------------------------------------------


def _empty_frame() -> pd.DataFrame:
    """A bar frame with no row, for a coin that the pull does not hold."""
    data: dict[str, np.ndarray] = {"openTime": np.empty(0, dtype=np.int64)}
    for name in BAR_COLUMNS[1:]:
        data[name] = np.empty(0, dtype=np.float64)
    return pd.DataFrame(data)


def load_frame(pull: pulls.Pull, symbol: str) -> pd.DataFrame:
    """The coin's 5-minute frame through `pulls.load_bars`, the reader the study will use.

    # CHOICE: a coin that the pull does not list gets a frame with no row, so that Stage 0 counts the absence (the study
    # brief says the presence of the ten coins is UNVERIFIED and that Stage 0 counts it) instead of failing.
    """
    if symbol not in pull.files:
        return _empty_frame()
    return pulls.load_bars(pull, symbol)


@dataclass(frozen=True)
class FrameFacts:
    """The counts of item 1 for one coin and the open times that the later items need. All times are int64 arrays in
    increasing order. `good_times` are the rows that are neither flat with zero volume nor refused by range."""

    counts: dict[str, int]
    times: np.ndarray
    flat_times: np.ndarray
    bad_times: np.ndarray
    good_times: np.ndarray


def frame_facts(frame: pd.DataFrame) -> FrameFacts:
    """Rows, the steps missing between the first and the last open on the 300,000 ms grid and the UTC days that hold
    one, the rows off that grid, the flat zero-volume bars, the bars refused by range (counted on the frame after the
    flat bars are left out, `t1_bars.bad_range_mask`), and the counts that `sandbox.pulls` sets on the frame.

    # CHOICE: the grid is the absolute one (a time that is a whole multiple of 300,000 ms), the one `unique_on_grid`
    # uses, and the missing steps are found on the rows that are on it, so that one stray row off the grid cannot make
    # every step of the coin count as missing. AB1's Stage 0 measured the grid from the coin's first row.
    """
    times = frame["openTime"].to_numpy(dtype=np.int64)
    flat = t1_bars.flat_zero_volume_mask(frame)
    live = frame[~flat]
    live_times = live["openTime"].to_numpy(dtype=np.int64)
    bad = t1_bars.bad_range_mask(live)
    on_grid = times % STEP_5M == 0
    missing = t1_bars.missing_step_times(frame[on_grid], STEP_5M)
    counts = {
        "rows": int(times.size),
        "missingSteps": int(missing.size),
        "missingDays": int(np.unique(missing // DAY_MS).size),
        "offGridRows": int((~on_grid).sum()),
        "flatZeroVolume": int(flat.sum()),
        "rangeRefused": int(bad.sum()),
    }
    for attribute, key in _FRAME_COUNTS:
        counts[key] = int(frame.attrs.get(attribute, 0))
    return FrameFacts(counts, times, times[flat], live_times[bad], live_times[~bad])


# ---------------------------------------------------------------------------------------------------------------------
# Item 2: field 9, with XS2's own functions
# ---------------------------------------------------------------------------------------------------------------------


def read_field9(pull: pulls.Pull, symbol: str, step_ms: int) -> ab1_stage0.CoinField9:
    """Field 9 counts of one coin, as `ab1_stage0.read_field9` but with the grid step as an argument (AB1's fixes the
    minute grid). The files are `unsealed_entries` in manifest order, read one by one by
    `xs2_flow_coverage.read_kline_file_counts` (which cuts a row at or after the end of exploration before any field is
    converted). A bar is kept once, from the first file that holds it (`unique_on_grid` keeps the first occurrence), and
    the kept rows go to `xs2_flow_coverage.classify_rows`.
    """
    parts: list[tuple[np.ndarray, ...]] = []
    rows_read = rows_cut = not_12 = 0
    expected = other = none = 0
    for _period, key in ab1_stage0.unsealed_entries(pull, symbol):
        result = xs2_flow_coverage.read_kline_file_counts(pulls._zip_path(pull.directory, key), key)
        if result.header is None:
            none += 1
        elif result.header == xs2_flow_coverage.EXPECTED_KLINE_HEADER:
            expected += 1
        else:
            other += 1
        rows_read += result.n_rows
        rows_cut += result.cut
        not_12 += result.field_count_not_12
        parts.append(
            (
                np.asarray(result.times, dtype=np.int64),
                np.asarray(result.volume, dtype=np.float64),
                np.asarray(result.quote_volume, dtype=np.float64),
                np.asarray(result.taker_buy, dtype=np.float64),
                np.asarray(result.taker_buy_quote, dtype=np.float64),
                np.asarray(result.taker_quote_absent, dtype=bool),
            )
        )
    empties = (np.empty(0, dtype=np.int64),) + (np.empty(0, dtype=np.float64),) * 4 + (np.empty(0, dtype=bool),)
    columns = [np.concatenate([part[i] for part in parts]) if parts else empties[i] for i in range(6)]
    _kept_times, kept_index, duplicates, off_grid = unique_on_grid(columns[0], step_ms, np.arange(columns[0].size))
    if kept_index is None:
        raise RuntimeError("unique_on_grid returned no extras")
    classification = xs2_flow_coverage.classify_rows(
        columns[1][kept_index],
        columns[2][kept_index],
        columns[3][kept_index],
        columns[4][kept_index],
        columns[5][kept_index],
    )
    return ab1_stage0.CoinField9(
        classes=dict(classification.counts),
        files_read=len(parts),
        rows_read=rows_read,
        rows_cut=rows_cut,
        field_count_not_12=not_12,
        duplicates=int(duplicates),
        off_grid=int(off_grid),
        header_expected=expected,
        header_other=other,
        header_none=none,
    )


# ---------------------------------------------------------------------------------------------------------------------
# The raw reader (R3): high, low and volume of a kline file as decimal text
# ---------------------------------------------------------------------------------------------------------------------


@dataclass
class _RawFile:
    n_rows: int
    cut: int
    not_twelve: int
    times: list[int]
    high: list[Decimal]
    low: list[Decimal]
    volume: list[Decimal]


def _decimal(text: str) -> Decimal:
    """A field as an exact decimal. Text that is not a finite decimal number is refused (`InvalidOperation` or
    `ValueError`), and the failure line shows no value."""
    value = Decimal(text)
    if not value.is_finite():
        raise ValueError("not a finite number")
    return value


def _parse_raw_lines(lines: Sequence[str]) -> _RawFile:
    """The rule of the build brief (R3). Only the first non-blank line may be a name line (a later line whose first
    field is not a time is a `ValueError`). A row whose open time is at or after `EXPLORE_END_MS` is counted and dropped
    before any other field is looked at, and a row without 12 fields is counted and dropped (XS2's reader keeps such a
    row, this one does not). Of every other row the open time and the decimals of the fields 2, 3 and 5 are kept."""
    n_rows = cut = not_twelve = 0
    times: list[int] = []
    high: list[Decimal] = []
    low: list[Decimal] = []
    volume: list[Decimal] = []
    first_line = True
    for raw in lines:
        stripped = raw.strip()
        if not stripped:
            continue
        fields = [part.strip() for part in stripped.split(",")]
        try:
            t_ms: int | None = parse_archive_time(fields[0])
        except ValueError:
            t_ms = None
        if t_ms is None:
            if not first_line:
                raise ValueError("the first field of a later line is not a time")
            first_line = False
            continue
        first_line = False
        n_rows += 1
        if t_ms >= EXPLORE_END_MS:
            cut += 1
            continue
        if len(fields) != ROW_FIELDS:
            not_twelve += 1
            continue
        times.append(t_ms)
        high.append(_decimal(fields[F_HIGH]))
        low.append(_decimal(fields[F_LOW]))
        volume.append(_decimal(fields[F_VOLUME]))
    return _RawFile(n_rows, cut, not_twelve, times, high, low, volume)


def read_raw_file(path: Path, label: str) -> _RawFile:
    """One kline zip read line by line through `xs2_flow_coverage._zip_lines` and `sandbox.bars.parse_archive_time`.

    # CHOICE: `_zip_lines` is private in `xs2_flow_coverage`. It is imported as that module's attribute and called as
    # `xs2_flow_coverage._zip_lines(path, label)`, so that a test can wrap it (build brief, R3). Any failure of the read
    # becomes a `RawReadError` that names the file label, the class of the cause and the code locations.
    """
    try:
        return _parse_raw_lines(xs2_flow_coverage._zip_lines(path, label))
    except Exception as exc:
        raise RawReadError(label, type(exc).__name__, _code_locations(exc)) from None


@dataclass(frozen=True)
class RawBars:
    """The bars of one coin from the raw text of one pull, a bar that two files hold kept once from the first file and a
    time that is not on the pull's grid left out. `times` is int64 in increasing order, the three lists follow it."""

    times: np.ndarray
    high: list[Decimal]
    low: list[Decimal]
    volume: list[Decimal]
    counts: dict[str, int]

    def find(self, open_time: int) -> int | None:
        """The position of a bar by its open time, or None."""
        position = int(np.searchsorted(self.times, open_time))
        if position < self.times.size and int(self.times[position]) == open_time:
            return position
        return None


def empty_raw_bars() -> RawBars:
    return RawBars(np.empty(0, dtype=np.int64), [], [], [], dict.fromkeys(RAW_KEYS, 0))


def read_raw_bars(pull: pulls.Pull, symbol: str, step_ms: int) -> RawBars:
    """The raw bars of a coin. The files are `ab1_stage0.unsealed_entries` in manifest order. A bar that two files hold
    is kept once, from the first file (`unique_on_grid` with the pull's step, as `ab1_stage0.read_field9` does), and the
    counts are per coin and pull."""
    times: list[int] = []
    highs: list[Decimal] = []
    lows: list[Decimal] = []
    volumes: list[Decimal] = []
    files = rows_read = rows_cut = not_twelve = 0
    for _period, key in ab1_stage0.unsealed_entries(pull, symbol):
        item = read_raw_file(pulls._zip_path(pull.directory, key), key)
        files += 1
        rows_read += item.n_rows
        rows_cut += item.cut
        not_twelve += item.not_twelve
        times.extend(item.times)
        highs.extend(item.high)
        lows.extend(item.low)
        volumes.extend(item.volume)
    raw_times = np.asarray(times, dtype=np.int64)
    kept_times, kept_index, duplicates, off_grid = unique_on_grid(raw_times, step_ms, np.arange(raw_times.size))
    if kept_index is None:
        raise RuntimeError("unique_on_grid returned no extras")
    keep = kept_index.tolist()
    counts = {
        "files": files,
        "rowsRead": rows_read,
        "rowsCut": rows_cut,
        "rowsNotTwelve": not_twelve,
        "duplicates": int(duplicates),
        "offGrid": int(off_grid),
        "bars": int(kept_times.size),
    }
    return RawBars(kept_times, [highs[i] for i in keep], [lows[i] for i in keep], [volumes[i] for i in keep], counts)


# ---------------------------------------------------------------------------------------------------------------------
# Item 3: the known defective hours, tied to the real files (R1, R2)
# ---------------------------------------------------------------------------------------------------------------------


def differing_hours(raw_1h: RawBars, export_frame: pd.DataFrame) -> np.ndarray:
    """The 1h open times, among those both sources hold, at which the pull's `um-1h` bar (the raw rows, each `Decimal`
    turned into a float) and the export's perp 1h bar differ in high, low or volume, judged as `t1_bars.overlaid` judges
    a difference (`numpy.isclose`, `rtol=1e-9`, `atol=0.0`, `equal_nan=True`). Open and close are not compared."""
    export_times = export_frame["openTime"].to_numpy(dtype=np.int64)
    common, in_pull, in_export = np.intersect1d(raw_1h.times, export_times, return_indices=True)
    differ = np.zeros(common.size, dtype=bool)
    for name, source in (("high", raw_1h.high), ("low", raw_1h.low), ("volume", raw_1h.volume)):
        mine = np.array([float(source[i]) for i in in_pull.tolist()], dtype=np.float64)
        theirs = export_frame[name].to_numpy(dtype=np.float64)[in_export]
        differ |= ~np.isclose(mine, theirs, rtol=DIFFER_RTOL, atol=0.0, equal_nan=True)
    return common[differ]


def defect_counts(
    log: _Log,
    symbol: str,
    listed: Sequence[int],
    raw_1h: RawBars,
    export: Path,
    held_times: np.ndarray,
) -> dict[str, int]:
    """Item 3 of one coin. Fails the step (a `CheckFailed`) unless the set of differing hours is exactly the hours the
    list holds for the coin, and then writes the open times listed but not differing and differing but not listed to
    the log (open times only). The perp 1h bars of the export are read as `t1_bars` reads them, but a coin with no
    export file is a failure of the step and not a coin that the pull alone describes."""
    export_frame = load_export_bars(
        export, symbol, "1h", market="perp", include_holdout_a=True, include_lockbox=True
    ).frame
    differing = set(differing_hours(raw_1h, export_frame).tolist())
    listed_set = set(listed)
    if differing != listed_set:
        for name, times in (
            ("listed-not-differing", sorted(listed_set - differing)),
            ("differing-not-listed", sorted(differing - listed_set)),
        ):
            log.note(f"step defect-hours coin {symbol} {name} {' '.join(_iso(t) for t in times) or 'none'}")
        raise CheckFailed("the differing hours are not the listed hours")
    flat = 0
    for hour in listed:
        at = raw_1h.find(hour)
        if at is not None and raw_1h.volume[at] == 0 and raw_1h.high[at] == raw_1h.low[at]:
            flat += 1
    hour_of = held_times // STEP_1H * STEP_1H
    return {
        "listedHours": len(listed),
        "differingHours": len(differing),
        "barsInListedHours": int(np.isin(hour_of, np.asarray(listed, dtype=np.int64)).sum()),
        "defectHoursFlatInPull": flat,
    }


# ---------------------------------------------------------------------------------------------------------------------
# Item 5: the hours against the 1h pull (R4) and the bars treated as missing (R5)
# ---------------------------------------------------------------------------------------------------------------------


def _zero_hours() -> dict[str, Any]:
    counts: dict[str, Any] = {"gridHours": 0}
    counts.update(dict.fromkeys(HOUR_CLASSES, 0))
    counts["differsByCause"] = dict.fromkeys(CAUSES, 0)
    counts["differsFlatHourBar"] = 0
    counts["frameNotRaw"] = 0
    counts["rawNotFrame"] = 0
    return counts


@dataclass(frozen=True)
class HourResult:
    counts: dict[str, Any]
    known_hours: np.ndarray
    differ_hours: np.ndarray


def classify_hours(
    frame_times: np.ndarray,
    good_times: np.ndarray,
    raw_5m: RawBars,
    raw_1h: RawBars,
    listed: Sequence[int],
) -> HourResult:
    """One class for every hour H on the 1h grid from the hour that holds the coin's first 5-minute open to the hour
    that holds its last, both read from the frame of item 1, the first class that applies in this order:

    1. `knownDefect`: the list holds (coin, H).
    2. `incomplete`: fewer than twelve 5-minute bars of H are usable (held by the raw reader and by the frame, and not
       flat with zero volume and not refused by range).
    3. `noHourBar`: the raw `um-1h` rows hold no row at H.
    4. `reproduces`: the highest high and the lowest low of the twelve bars equal the 1h high and low, and the sum of
       the twelve volumes equals the 1h volume, all as exact `Decimal` equality. The volumes are summed with the
       `Inexact` trap set, so a sum that would be rounded fails the step and is never a comparison.
    5. `differs`: otherwise, counted by cause (not exclusive) and, when the `um-1h` bar has volume 0 and high equal to
       low, in `differsFlatHourBar`.

    The classes must add up to the grid hours, else the step fails.

    # CHOICE: the sums run in the default decimal context (28 digits) with only the `Inexact` trap added.
    # CHOICE: the first and the last hour are read from all rows of the frame, rows off the 5-minute grid and bad rows
    # included, as the brief says "from the frame of item 1".
    """
    counts = _zero_hours()
    counts["frameNotRaw"] = int(np.setdiff1d(frame_times, raw_5m.times).size)
    counts["rawNotFrame"] = int(np.setdiff1d(raw_5m.times, frame_times).size)
    known: list[int] = []
    differing: list[int] = []
    if frame_times.size:
        first_hour = int(frame_times.min()) // STEP_1H * STEP_1H
        last_hour = int(frame_times.max()) // STEP_1H * STEP_1H
        edges = np.arange(first_hour, last_hour + 2 * STEP_1H, STEP_1H, dtype=np.int64)
        starts = np.searchsorted(raw_5m.times, edges)
        usable = np.isin(raw_5m.times, good_times)
        listed_set = set(listed)
        counts["gridHours"] = int(edges.size - 1)
        for k in range(int(edges.size) - 1):
            hour = int(edges[k])
            if hour in listed_set:
                counts["knownDefect"] += 1
                known.append(hour)
                continue
            low_end, high_end = int(starts[k]), int(starts[k + 1])
            held = (low_end + np.flatnonzero(usable[low_end:high_end])).tolist()
            if len(held) < BARS_PER_HOUR:
                counts["incomplete"] += 1
                continue
            at = raw_1h.find(hour)
            if at is None:
                counts["noHourBar"] += 1
                continue
            top = max(raw_5m.high[i] for i in held)
            bottom = min(raw_5m.low[i] for i in held)
            with decimal.localcontext() as context:
                context.traps[decimal.Inexact] = True
                total = sum((raw_5m.volume[i] for i in held), Decimal(0))
            causes = {
                "high": top != raw_1h.high[at],
                "low": bottom != raw_1h.low[at],
                "volume": total != raw_1h.volume[at],
            }
            if not any(causes.values()):
                counts["reproduces"] += 1
                continue
            counts["differs"] += 1
            differing.append(hour)
            for name, flag in causes.items():
                counts["differsByCause"][name] += int(flag)
            if raw_1h.volume[at] == 0 and raw_1h.high[at] == raw_1h.low[at]:
                counts["differsFlatHourBar"] += 1
    if sum(counts[name] for name in HOUR_CLASSES) != counts["gridHours"]:
        raise CheckFailed("the classes do not add up to the grid hours")
    return HourResult(counts, np.asarray(known, dtype=np.int64), np.asarray(differing, dtype=np.int64))


def treated_missing(facts: FrameFacts, raw_5m: RawBars, hours: HourResult) -> dict[str, np.ndarray]:
    """The set of 5-minute open times in each of the four reasons of R5, in increasing order. `knownDefectHour` and
    `hourDiffers` hold every open time inside such an hour that the frame or the raw reader holds, off-grid rows of the
    frame included. The bars of `incomplete` and `noHourBar` hours are not treated as missing by this item."""
    held = np.union1d(facts.times, raw_5m.times)
    hour_of = held // STEP_1H * STEP_1H
    return {
        "flatZeroVolume": np.unique(facts.flat_times),
        "badRange": np.unique(facts.bad_times),
        "knownDefectHour": held[np.isin(hour_of, hours.known_hours)],
        "hourDiffers": held[np.isin(hour_of, hours.differ_hours)],
    }


# ---------------------------------------------------------------------------------------------------------------------
# Item 4: funding (R6)
# ---------------------------------------------------------------------------------------------------------------------


def _zero_funding() -> dict[str, int]:
    return dict.fromkeys(FUNDING_KEYS, 0)


def funding_counts(pull: pulls.Pull, symbol: str, kept: np.ndarray) -> dict[str, int]:
    """The settlements of a coin against its bars. `kept` holds the coin's 5-minute open times that are on the grid and
    not in R5's set (R7's reference). Counts: the settlements (`t1_bars.settlements`), those whose raw `time` is not a
    multiple of 300,000 ms, those whose raw time lies 300,000 ms or more from the rounded settle time
    (`bars.funding_settlement_hour`), those whose rounded settle time lies outside the coin's segment (before its first
    open or after its last close, the last open plus 300,000 ms), and, of those inside it, those with no kept bar that
    opens at the rounded settle time.

    # CHOICE: a settlement exactly at the last close is inside the segment (the brief says "after its last close"), and
    # then it has no bar that opens at it. With no kept bar at all, every settlement is outside.
    """
    rows = t1_bars.load_funding_rows(pull, symbol)
    raw_time = rows["time"].to_numpy(dtype=np.int64)
    rounded = np.array([funding_settlement_hour(int(t)) for t in raw_time], dtype=np.int64)
    settle = t1_bars.settlements(rows)["settleTime"].to_numpy(dtype=np.int64)
    if kept.size:
        outside = (settle < int(kept[0])) | (settle > int(kept[-1]) + STEP_5M)
    else:
        outside = np.ones(settle.size, dtype=bool)
    inside = settle[~outside]
    return {
        "settlements": int(settle.size),
        "rawOffFiveMinuteGrid": int((raw_time % STEP_5M != 0).sum()),
        "rawFarFromSettle": int((np.abs(raw_time - rounded) >= STEP_5M).sum()),
        "outsideSegment": int(outside.sum()),
        "insideSegment": int(inside.size),
        "insideNoUsableBar": int(inside.size - np.isin(inside, kept).sum()),
    }


# ---------------------------------------------------------------------------------------------------------------------
# Inputs, fingerprints and the setup
# ---------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Inputs:
    """The three opened pulls and the export folder."""

    pull_5m: pulls.Pull
    pull_1h: pulls.Pull
    pull_funding: pulls.Pull
    export: Path

    def named(self) -> tuple[tuple[str, pulls.Pull], ...]:
        return ((DATASET_5M, self.pull_5m), (DATASET_1H, self.pull_1h), (DATASET_FUNDING, self.pull_funding))


def _open_expected(directory: str, dataset: str, option: str) -> pulls.Pull:
    """Open a pull and refuse it unless the dataset of its plan is `dataset`. The folder name plays no part."""
    try:
        pull = pulls.open_pull(directory)
    except (OSError, ValueError, KeyError) as exc:
        raise RefusedInput(f"{option}: the folder is not a readable pull ({type(exc).__name__})") from None
    if pull.dataset != dataset:
        raise RefusedInput(f"{option}: the folder holds a pull of another dataset")
    return pull


def _is_empty_folder(path: Path) -> bool:
    with os.scandir(path) as entries:
        return next(entries, None) is None


def _refuse_late_periods(pull: pulls.Pull, option: str) -> None:
    """Refuse a pull whose manifest lists, for a coin of `SIGNAL_COINS`, a period that starts at or after the end of the
    sandbox's history. `pulls._is_sealed_period` drops only the span from the end of the exploration to that end, so a
    later period would not be dropped by name and a reader would open its file. The message holds no path and no period.
    A symbol outside `SIGNAL_COINS` is not looked at, because Stage 0 reads no file of it.

    # CHOICE: a copy of `ab1_stage0._refuse_late_periods` (private), run for each of the three pulls.
    """
    for symbol in SIGNAL_COINS:
        for period, _key in pull.files.get(symbol, ()):
            if pulls._period_start_ms(period) >= HISTORY_END_MS:
                raise RefusedInput(
                    f"{option}: the manifest lists a period at or after the end of the sandbox's history"
                )


def _setup(args: argparse.Namespace) -> tuple[Inputs, dict[str, tuple[int, ...]]]:
    """Every refusal of `count`, before anything is created."""
    out = Path(args.out)
    if out.exists() and not (out.is_dir() and _is_empty_folder(out)):
        raise RefusedInput("--out exists and is not an empty folder")
    inputs = Inputs(
        pull_5m=_open_expected(args.um_5m, DATASET_5M, "--um-5m"),
        pull_1h=_open_expected(args.um_1h, DATASET_1H, "--um-1h"),
        pull_funding=_open_expected(args.um_funding, DATASET_FUNDING, "--um-funding"),
        export=Path(args.export),
    )
    # Before anything is created and before any data file is opened: `open_pull` stats the keys and opens none.
    for option, pull in (
        ("--um-5m", inputs.pull_5m),
        ("--um-1h", inputs.pull_1h),
        ("--um-funding", inputs.pull_funding),
    ):
        _refuse_late_periods(pull, option)
    if not (inputs.export / "manifest.json").is_file():
        raise RefusedInput("--export: the folder holds no manifest")
    return inputs, load_defect_hours()


def _sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sums_fingerprint(dataset: str, pull: pulls.Pull) -> str:
    """The sha256 of the pull's `SHA256SUMS` as `runner.fingerprint` takes it for a "sums" dataset, or "absent"."""
    if not (pull.directory / "SHA256SUMS").is_file():
        return ABSENT
    return runner.fingerprint([{"id": dataset, "path": str(pull.directory), "kind": "sums"}])[0]["sha256"]


def fingerprints(inputs: Inputs) -> dict[str, dict[str, str]]:
    """The sha256 of each pull's manifest file and of `SHA256SUMS`, and the export's manifest file and dataset hash.

    # CHOICE: a copy of `ab1_stage0.fingerprints` adapted to the three pulls of this command (that function takes AB1's
    # own `Inputs`). The pulls are fingerprinted as T1's study does (`runner.fingerprint`, kind "sums") and also by the
    # hash of `manifest.jsonl`. The export is fingerprinted by `runner.fingerprint`, kind "export" (every file checked
    # against its manifest, then the `datasetHash`), and also by the hash of `manifest.json`. A pull without a
    # `SHA256SUMS` file reads "absent".
    """
    result: dict[str, dict[str, str]] = {}
    for dataset, pull in inputs.named():
        result[dataset] = {
            "manifestSha256": _sha256_of(pull.directory / "manifest.jsonl"),
            "sumsSha256": _sums_fingerprint(dataset, pull),
        }
    export_hash = runner.fingerprint([{"id": "export", "path": str(inputs.export), "kind": "export"}])[0]["sha256"]
    result["export"] = {"manifestSha256": _sha256_of(inputs.export / "manifest.json"), "datasetHash": export_hash}
    return result


# ---------------------------------------------------------------------------------------------------------------------
# The count of one coin and of the module
# ---------------------------------------------------------------------------------------------------------------------


def count_coin(
    inputs: Inputs, defects: Mapping[str, tuple[int, ...]], symbol: str, log: _Log
) -> tuple[dict[str, Any], dict[str, list[int]]]:
    """Items 1 to 5 and R5 to R7 for one coin, in the order of the build brief: item 1, item 2, the raw reads, item 3,
    item 5, the coin's set of R5, then item 4 on that set. Returns the counts of the coin and its lists of open times.

    # CHOICE: a coin that `um-5m` does not list is counted as absent: the readers run on no file (so the counts of item
    # 1, item 2 and the raw reads read 0), and the counts that read another pull (the files of the other two pulls, the
    # raw reads of `um-1h`, the listed hours, the funding) are set to 0 without a read, so that every count of the coin
    # reads 0, as the brief says. A coin that `um-5m` lists and `um-1h` or `um-funding` does not fails the step
    # `membership-<dataset>`.
    """
    present = symbol in inputs.pull_5m.files
    if present:
        for dataset, pull in ((DATASET_1H, inputs.pull_1h), (DATASET_FUNDING, inputs.pull_funding)):
            with _step(log, f"membership-{dataset}", symbol):
                if symbol not in pull.files:
                    raise CheckFailed("the coin is not listed")
    entry: dict[str, Any] = {}
    with _step(log, "bars", symbol):
        facts = frame_facts(load_frame(inputs.pull_5m, symbol))
        entry["bars"] = facts.counts
    with _step(log, "pull-files", symbol):
        entry["pullFiles"] = {
            dataset: ab1_stage0.pull_counts(pull, symbol) if present else dict.fromkeys(PULL_FILE_KEYS, 0)
            for dataset, pull in inputs.named()
        }
    with _step(log, "field9", symbol):
        entry["field9"] = read_field9(inputs.pull_5m, symbol, STEP_5M).as_dict()
    with _step(log, "raw-reads", symbol):
        raw_5m = read_raw_bars(inputs.pull_5m, symbol, STEP_5M)
        raw_1h = read_raw_bars(inputs.pull_1h, symbol, STEP_1H) if present else empty_raw_bars()
        entry["rawReads"] = {DATASET_5M: raw_5m.counts, DATASET_1H: raw_1h.counts}
    listed = defects.get(symbol, ()) if present else ()
    with _step(log, "defect-hours", symbol):
        held_times = np.union1d(facts.times, raw_5m.times)
        if present:
            entry["defectHours"] = defect_counts(log, symbol, listed, raw_1h, inputs.export, held_times)
        else:
            entry["defectHours"] = dict.fromkeys(DEFECT_KEYS, 0)
    with _step(log, "hours", symbol):
        hours = classify_hours(facts.times, facts.good_times, raw_5m, raw_1h, listed)
        entry["hours"] = hours.counts
    with _step(log, "treated-missing", symbol):
        sets = treated_missing(facts, raw_5m, hours)
        removed = np.unique(np.concatenate([sets[reason] for reason in REASONS]))
        on_grid = facts.times[facts.times % STEP_5M == 0]
        kept = on_grid[~np.isin(on_grid, removed)]
        entry["treatedMissing"] = {**{reason: int(sets[reason].size) for reason in REASONS}, "total": int(removed.size)}
        entry["segment"] = {
            "inPull": present,
            "firstOpen": int(facts.times[0]) if facts.times.size else NOT_AVAILABLE,
            "lastOpen": int(facts.times[-1]) if facts.times.size else NOT_AVAILABLE,
            "segmentFirstOpen": int(kept[0]) if kept.size else NOT_AVAILABLE,
            "segmentLastOpen": int(kept[-1]) if kept.size else NOT_AVAILABLE,
        }
    with _step(log, "funding", symbol):
        entry["funding"] = funding_counts(inputs.pull_funding, symbol, kept) if present else _zero_funding()
    return entry, {reason: sets[reason].tolist() for reason in REASONS}


def _sum_leaves(items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The sum of the whole numbers at the same place of several nested counts of the same shape."""
    total: dict[str, Any] = {}
    if not items:
        return total
    for key in items[0]:
        values = [item[key] for item in items]
        total[key] = _sum_leaves(values) if isinstance(values[0], Mapping) else sum(values)
    return total


def _pooled_field9(per_coin: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Every class summed over the coins, and `field9Confirmed` from the two pooled counts XS2's rule reads."""
    rows = [entry["field9"] for entry in per_coin.values()]
    classes = _sum_leaves([row["classes"] for row in rows])
    classes["duplicates"] = sum(row["duplicates"] for row in rows)
    classes["offGrid"] = sum(row["offGrid"] for row in rows)
    bar_rows = classes["barRows"]
    not_confirming = classes["field10NotConfirming"]
    return {
        "barRows": bar_rows,
        "classes": classes,
        "field10NotConfirming": not_confirming,
        "field9Confirmed": bool(xs2_flow_coverage.field9_confirmed(not_confirming, bar_rows)),
        "files": {
            "fieldCountNot12": sum(row["fieldCountNot12"] for row in rows),
            "read": sum(row["filesRead"] for row in rows),
            "rowsCut": sum(row["rowsCut"] for row in rows),
            "rowsRead": sum(row["rowsRead"] for row in rows),
        },
        "headers": {
            "expected": sum(row["headerExpected"] for row in rows),
            "none": sum(row["headerNone"] for row in rows),
            "other": sum(row["headerOther"] for row in rows),
        },
    }


def module_days(per_coin: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """R7 for the module: the first UTC date over the ten coins (of the coins' segment starts), the last UTC date (of
    the segment ends) and the number of UTC dates from one to the other, both included. The command decides nothing
    from it."""
    firsts = [
        e["segment"]["segmentFirstOpen"] for e in per_coin.values() if isinstance(e["segment"]["segmentFirstOpen"], int)
    ]
    lasts = [
        e["segment"]["segmentLastOpen"] for e in per_coin.values() if isinstance(e["segment"]["segmentLastOpen"], int)
    ]
    if not firsts or not lasts:
        return {"firstDate": NOT_AVAILABLE, "lastDate": NOT_AVAILABLE, "days": 0}
    first, last = min(firsts), max(lasts)
    return {"firstDate": _utc_date(first), "lastDate": _utc_date(last), "days": last // DAY_MS - first // DAY_MS + 1}


def count_all(
    args: argparse.Namespace, inputs: Inputs, defects: Mapping[str, tuple[int, ...]], log: _Log
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run the count of every coin and return the document of `stage0.json` (its `treatedMissingSha256` still empty) and
    the document of `treated-missing.json`. Raises `StepFailed`."""
    with _step(log, "fingerprints"):
        prints = fingerprints(inputs)
    coins = tuple(SIGNAL_COINS)
    per_coin: dict[str, dict[str, Any]] = {}
    lists: dict[str, dict[str, list[int]]] = {}
    for symbol in coins:
        # The rows of this coin are released before the next coin is read: nothing but its counts and its lists stays.
        per_coin[symbol], lists[symbol] = count_coin(inputs, defects, symbol, log)
    with _step(log, "pooling"):
        pooled: dict[str, Any] = {"coinsInPull": sum(int(e["segment"]["inPull"]) for e in per_coin.values())}
        for section in ("bars", "pullFiles", "rawReads", "defectHours", "hours", "treatedMissing", "funding"):
            pooled[section] = _sum_leaves([e[section] for e in per_coin.values()])
        document = {
            "arguments": {
                "export": str(args.export),
                "um1h": str(args.um_1h),
                "um5m": str(args.um_5m),
                "umFunding": str(args.um_funding),
            },
            "coins": list(coins),
            "defectHoursFile": {"name": DEFECT_HOURS_PATH.name, "sha256": DEFECT_HOURS_SHA256},
            "field9": _pooled_field9(per_coin),
            "fingerprints": prints,
            "marking": MARKING,
            "module": module_days(per_coin),
            "perCoin": per_coin,
            "pooled": pooled,
            "schema": SCHEMA,
            "treatedMissingSha256": "",
        }
        missing = {"coins": list(coins), "marking": MARKING, "perCoin": lists, "schema": MISSING_SCHEMA}
    return document, missing


# ---------------------------------------------------------------------------------------------------------------------
# Output text
# ---------------------------------------------------------------------------------------------------------------------


def _md_table(header: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "| :--- | " + " | ".join(["---:"] * (len(header) - 1)) + " |"]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return lines


def render_markdown(doc: Mapping[str, Any]) -> str:
    """The counts of the document as tables. The first line is the marking. No list of open times: a first and a last
    open time of a coin are printed as UTC times."""
    coins = doc["coins"]
    per_coin = doc["perCoin"]
    lines = [MARKING, "", f"# SH1 Stage 0 counts (schema {SCHEMA})", ""]
    lines += ["Counts, open times, coin names and hashes only. No price, volume, return or ratio of data values.", ""]
    lines += ["## Fingerprints and the list of defective hours", ""]
    prints = doc["fingerprints"]
    rows = [
        [name, prints[name]["manifestSha256"], prints[name].get("sumsSha256", prints[name].get("datasetHash"))]
        for name in prints
    ]
    lines += _md_table(["input", "manifest sha256", "second hash"], rows)
    lines += [""]
    defect_file = doc["defectHoursFile"]
    lines += _md_table(["defective hours file", "sha256"], [[defect_file["name"], defect_file["sha256"]]])
    lines += ["", f"sha256 of treated-missing.json: {doc['treatedMissingSha256']}", ""]
    lines += ["## Bars of the um-5m pull (item 1)", ""]
    header = ["coin", "in pull", "first open (UTC)", "last open (UTC)", *BAR_KEYS]
    rows = []
    for symbol in coins:
        segment = per_coin[symbol]["segment"]
        bars = per_coin[symbol]["bars"]
        rows.append(
            [
                symbol,
                segment["inPull"],
                _utc(segment["firstOpen"]),
                _utc(segment["lastOpen"]),
                *(bars[k] for k in BAR_KEYS),
            ]
        )
    lines += _md_table(header, rows)
    lines += ["", "## Files of each pull, from the manifest", ""]
    rows = []
    for symbol in coins:
        for name, counts in per_coin[symbol]["pullFiles"].items():
            rows.append([symbol, name, *(counts[k] for k in PULL_FILE_KEYS)])
    lines += _md_table(["coin", "pull", *PULL_FILE_KEYS], rows)
    field9 = doc["field9"]
    lines += ["", "## Field 9 on the 5-minute bars (item 2)", ""]
    lines += [f"Field 9 confirmed: {'yes' if field9['field9Confirmed'] else 'no'}", ""]
    lines += _md_table(
        ["class", "rows, ten coins pooled"], [[name, value] for name, value in sorted(field9["classes"].items())]
    )
    lines += [""]
    lines += _md_table(["name line", "files"], [[name, value] for name, value in sorted(field9["headers"].items())])
    lines += [""]
    lines += _md_table(["files and rows", "count"], [[name, value] for name, value in sorted(field9["files"].items())])
    lines += ["", "## Raw reads of the text (R3)", ""]
    rows = []
    for symbol in coins:
        for name, counts in per_coin[symbol]["rawReads"].items():
            rows.append([symbol, name, *(counts[k] for k in RAW_KEYS)])
    lines += _md_table(["coin", "pull", *RAW_KEYS], rows)
    lines += ["", "## Known defective hours (item 3)", ""]
    rows = [[symbol, *(per_coin[symbol]["defectHours"][k] for k in DEFECT_KEYS)] for symbol in coins]
    lines += _md_table(["coin", *DEFECT_KEYS], rows)
    lines += ["", "## Hours against the um-1h pull (item 5)", ""]
    header = ["coin", "grid hours", *HOUR_CLASSES, *(f"differs: {c}" for c in CAUSES)]
    header += ["differs, flat 1h bar", "frame not raw", "raw not frame"]
    rows = []
    for symbol in coins:
        h = per_coin[symbol]["hours"]
        rows.append(
            [
                symbol,
                h["gridHours"],
                *(h[k] for k in HOUR_CLASSES),
                *(h["differsByCause"][c] for c in CAUSES),
                h["differsFlatHourBar"],
                h["frameNotRaw"],
                h["rawNotFrame"],
            ]
        )
    lines += _md_table(header, rows)
    lines += ["", "## Bars treated as missing (R5)", ""]
    rows = [[symbol, *(per_coin[symbol]["treatedMissing"][k] for k in (*REASONS, "total"))] for symbol in coins]
    lines += _md_table(["coin", *REASONS, "total"], rows)
    lines += ["", "## Funding settlements (item 4)", ""]
    rows = [[symbol, *(per_coin[symbol]["funding"][k] for k in FUNDING_KEYS)] for symbol in coins]
    lines += _md_table(["coin", *FUNDING_KEYS], rows)
    lines += ["", "## Segments (R7)", ""]
    rows = []
    for symbol in coins:
        segment = per_coin[symbol]["segment"]
        rows.append([symbol, _utc(segment["segmentFirstOpen"]), _utc(segment["segmentLastOpen"])])
    lines += _md_table(["coin", "segment start (UTC)", "last open in segment (UTC)"], rows)
    module = doc["module"]
    lines += [""]
    lines += _md_table(
        ["first UTC date", "last UTC date", "UTC dates, both included"],
        [[module["firstDate"], module["lastDate"], module["days"]]],
    )
    return "\n".join(lines) + "\n"


def _write_new(path: Path, data: bytes, mode: int) -> str:
    with path.open("xb") as handle:
        handle.write(data)
    os.chmod(path, mode)
    return hashlib.sha256(data).hexdigest()


def _json_text(document: Mapping[str, Any]) -> str:
    return json.dumps(document, sort_keys=True, indent=1, allow_nan=False) + "\n"


def _compact_json_text(document: Mapping[str, Any]) -> str:
    """# CHOICE: `treated-missing.json` is written compact (one line), because it holds a list of open times per coin
    and reason that would take one line per time with an indent."""
    return json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"


# ---------------------------------------------------------------------------------------------------------------------
# The command `count`
# ---------------------------------------------------------------------------------------------------------------------


def run_count(args: argparse.Namespace) -> int:
    try:
        inputs, defects = _setup(args)
    except RefusedInput as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2
    out = Path(args.out)
    log = _Log()
    try:
        if not out.exists():
            out.mkdir(parents=True, mode=0o700)
        os.chmod(out, 0o700)
    except OSError as exc:
        print(f"bad input: --out cannot be created ({type(exc).__name__})", file=sys.stderr)
        return 2
    log.add("setup")
    try:
        document, missing = count_all(args, inputs, defects, log)
        with _step(log, "write"):
            missing_data = _compact_json_text(missing).encode("utf-8")
            document["treatedMissingSha256"] = hashlib.sha256(missing_data).hexdigest()
            json_data = _json_text(document).encode("utf-8")
            markdown_data = render_markdown(document).encode("utf-8")
    except StepFailed as failure:
        label = f" file {failure.label}" if failure.label else ""
        line = f"failed: step {failure.step} coin {failure.coin or 'none'}{label} ({failure.kind} at {failure.where})"
        log.lines.append(line)
        print(line, file=sys.stderr)
        try:
            _write_new(out / "stage0.log", ("\n".join(log.lines) + "\n").encode("utf-8"), 0o444)
        except OSError:
            pass
        return 2
    try:
        # The list file first: its sha256 is written into stage0.json.
        missing_hash = _write_new(out / "treated-missing.json", missing_data, 0o444)
        json_hash = _write_new(out / "stage0.json", json_data, 0o444)
        markdown_hash = _write_new(out / "stage0.md", markdown_data, 0o444)
        log.add("done")
        log_hash = _write_new(out / "stage0.log", ("\n".join(log.lines) + "\n").encode("utf-8"), 0o444)
        hashes = [
            f"{out / 'treated-missing.json'} sha256 {missing_hash}",
            f"{out / 'stage0.json'} sha256 {json_hash}",
            f"{out / 'stage0.md'} sha256 {markdown_hash}",
            f"{out / 'stage0.log'} sha256 {log_hash}",
        ]
    except OSError as exc:
        print(f"error: the outputs could not be written ({type(exc).__name__})", file=sys.stderr)
        return 2
    print("\n".join([MARKING, *hashes]))
    return 0


# ---------------------------------------------------------------------------------------------------------------------
# The command `rule`
# ---------------------------------------------------------------------------------------------------------------------


def _count(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RefusedInput(f"stage0.json: {where} is not a whole number at or above 0")
    return value


def _keys(value: Any, expected: frozenset[str], where: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != expected:
        raise RefusedInput(f"stage0.json: the keys of {where} are not those that count writes")
    return value


def validate_stage0(document: Any) -> None:
    """Refuse a document that is not as `count` writes it: the schema name, the marking, the key set of the top level,
    of `field9` and of `module`, and the two counts that the rule reads whole numbers. The parts that `rule` does not
    read (`perCoin`, `pooled`, `fingerprints`, `arguments`, `defectHoursFile`, `coins`) need only be of their kind.

    # CHOICE: only the parts that `rule` reads are checked key by key. A document written by `count` always passes.
    """
    top = _keys(document, TOP_KEYS, "the file")
    if top["schema"] != SCHEMA:
        raise RefusedInput(f"stage0.json: the schema name is not {SCHEMA}")
    if top["marking"] != MARKING:
        raise RefusedInput("stage0.json: the marking is not the sandbox marking")
    for name in ("arguments", "defectHoursFile", "fingerprints", "perCoin", "pooled"):
        if not isinstance(top[name], dict):
            raise RefusedInput(f"stage0.json: {name} is not an object")
    if not isinstance(top["coins"], list):
        raise RefusedInput("stage0.json: coins is not a list")
    if not isinstance(top["treatedMissingSha256"], str):
        raise RefusedInput("stage0.json: treatedMissingSha256 is not text")
    _keys(top["module"], MODULE_KEYS, "module")
    field9 = _keys(top["field9"], FIELD9_KEYS, "field9")
    if not isinstance(field9["field9Confirmed"], bool):
        raise RefusedInput("stage0.json: field9Confirmed is not true or false")
    _count(field9["barRows"], "field9 barRows")
    _count(field9["field10NotConfirming"], "field9 field10NotConfirming")


def decide(document: Mapping[str, Any]) -> dict[str, Any]:
    """The one rule of the study brief ("The grid"), in integers, on a validated document: if `field9Confirmed` is true
    the four flow entries run (13 entries, 143 cells, 286 lines, 1 baseline, 287 run, 0 held), else they do not (9
    entries, 99 cells, 198 lines, 1 baseline, 199 run, 88 held under `sh1_short_holds_unrun`). The totals come from the
    named constants and not from typed results."""
    field9 = document["field9"]
    confirmed = bool(field9["field9Confirmed"])
    entries = ENTRIES if confirmed else ENTRIES - FLOW_ENTRIES
    lines = entries * EXITS * LINES_PER_CELL
    run = lines + BASELINES
    charged = ENTRIES * EXITS * LINES_PER_CELL + BASELINES
    return {
        "barRows": int(field9["barRows"]),
        "field10NotConfirming": int(field9["field10NotConfirming"]),
        "field9Confirmed": confirmed,
        "flowEntriesRun": confirmed,
        "heldKey": HELD_KEY if charged > run else NOT_AVAILABLE,
        "marking": MARKING,
        "schema": VERDICT_SCHEMA,
        "totals": {
            "baselines": BASELINES,
            "cells": entries * EXITS,
            "charged": charged,
            "entries": entries,
            "held": charged - run,
            "run": run,
            "trialLines": lines,
        },
    }


def run_rule(args: argparse.Namespace) -> int:
    try:
        out = Path(args.out)
        if out.exists():
            raise RefusedInput("--out already exists")
        path = Path(args.stage0) / "stage0.json"
        try:
            data = path.read_bytes()
            document = json.loads(data.decode("utf-8"))
        except (OSError, ValueError) as exc:
            raise RefusedInput(f"--stage0: stage0.json cannot be read ({type(exc).__name__})") from None
        validate_stage0(document)
        field9 = document["field9"]
        if field9["barRows"] == 0:
            raise RefusedInput("stage0.json: barRows is 0, so field 9 cannot be judged")
        if field9["field9Confirmed"] != xs2_flow_coverage.field9_confirmed(
            field9["field10NotConfirming"], field9["barRows"]
        ):
            raise RefusedInput("stage0.json: field9Confirmed is not what its two counts give")
        verdict = decide(document)
        verdict["stage0Sha256"] = hashlib.sha256(data).hexdigest()
        try:
            digest = _write_new(out, _json_text(verdict).encode("utf-8"), 0o444)
        except OSError as exc:
            raise RefusedInput(f"--out cannot be written ({type(exc).__name__})") from None
    except RefusedInput as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2
    print("\n".join([MARKING, f"{out} sha256 {digest}", f"{path} sha256 {verdict['stage0Sha256']}"]))
    return 0


# ---------------------------------------------------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.checks.sh1_stage0")
    commands = parser.add_subparsers(dest="command", required=True)
    count = commands.add_parser("count", help="count the 5-minute pull against the 1h pull, funding and field 9")
    count.add_argument("--um-5m", required=True, help="a folder that holds the um-5m pull")
    count.add_argument("--um-1h", required=True, help="a folder that holds the um-1h pull")
    count.add_argument("--um-funding", required=True, help="a folder that holds the um-funding pull")
    count.add_argument("--export", required=True, help="the export folder (pre-2025 copy of research-p3c)")
    count.add_argument("--out", required=True, help="a folder that does not exist or is empty")
    rule = commands.add_parser("rule", help="apply the rule of the study brief to the output of count")
    rule.add_argument("--stage0", required=True, help="the --out folder of count")
    rule.add_argument("--out", required=True, help="the verdict file to write, refused if it exists")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return run_count(args) if args.command == "count" else run_rule(args)


if __name__ == "__main__":
    raise SystemExit(main())
