"""C1m Stage 0: a return-free coverage check of the pulls. SANDBOX, exploration, no claim.

For every coin and every input this prints plain counts: first date, last date before 2025-01-01, days with data,
gaps, and the overlap of a perp with its spot. It computes no return, no score and no ranking of results. It opens no
file whose manifest period starts at or after the end of exploration (`sandbox.EXPLORE_END_MS`), and it charges no
ledger line. Build brief 29 (draft 4) and the C1m study brief (draft 4, Stage 0) govern.

    python -m sandbox.checks.c1m_coverage --pulls DIR --out DIR --classes FILE [--workers N]

Value discipline. The program reads the time column of every file (field 0), the stated interval of a funding row
(field 1) and, for a metrics row, only whether each of its six value fields is non-empty. It never converts any other
field to a number, never compares one and never prints one. A kline row is cut at its first comma. Funding counts are
an upper bound, because the rate field is never read: a settlement whose rate is empty or not finite still counts.
"""

from __future__ import annotations

import argparse
import csv
import functools
import hashlib
import io
import json
import math
import os
import re
import sys
import time
import zipfile
import zlib
from collections import Counter
from collections.abc import Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from sandbox import EXPLORE_END_MS
from sandbox.bars import funding_settlement_hour, parse_archive_time
from sandbox.pulls import open_pull
from sandbox.scan import funding_flags, funding_gaps
from sandbox.x1_universe import included_symbols, load_classes

SCHEMA = "c1m-coverage-1"
HOUR_MS = 3_600_000
DAY_MS = 86_400_000
STEP_5M_MS = 300_000

# A symbol has an input in a month when the input has rows on at least this many UTC days of the month. A rule
# constant of the study brief's input rule, fixed there, not a choice of the implementer.
MONTH_PRESENT_DAYS = 20

# The six metrics value fields are fields 2 to 7 of a row, named as `sandbox/bars.py` names them.
METRIC_COLUMNS = (
    "openInterest",
    "openInterestValue",
    "topTraderAccountRatio",
    "topTraderPositionRatio",
    "globalAccountRatio",
    "takerLongShortRatio",
)
METRICS_MIN_FIELDS = 8
MAX_STATED_HOURS = 24
FUNDING_MIN_FIELDS = 2

# gate recollection, UNVERIFIED, fixed before any count
EXPECTED_METRICS_HEADER = (
    "create_time",
    "symbol",
    "sum_open_interest",
    "sum_open_interest_value",
    "count_toptrader_long_short_ratio",
    "sum_toptrader_long_short_ratio",
    "count_long_short_ratio",
    "sum_taker_long_short_vol_ratio",
)

# The metrics files that the root-only guard locks (handover 64, entry 2026-12-02 22:29 UTC, and the guard record):
# each holds one row of 2025-01-01, so the file is named 2024-12-31 and cannot be read by the research user. They are
# matched by symbol and period in the manifest, never by catching an error.
LOCKED_METRICS_FILES = (
    ("AERGOUSDT", "2024-12-31"),
    ("LITUSDT", "2024-12-31"),
    ("SXPUSDT", "2024-12-31"),
)
METRICS_PULL_ID = "um-metrics"

_NAME_LINE_FIELD = re.compile(r"^[A-Za-z_][A-Za-z0-9_ ]*$")
_MONTHS = tuple(f"{year}-{month:02d}" for year in range(2020, 2025) for month in range(1, 13))
_YEARS = tuple(range(2017, 2025))
_LAST_FULL_DATE = "2024-12-31"
_OUTPUT_NAMES = ("coverage.json", "coverage.csv", "monthly.csv", "monthly_by_symbol.csv", "pairs.csv")
_PRESENT_COLUMNS = ("perp1d", "perp1h", "funding", "spot1d", "spot1h", "metrics")
_SPOT_KEYS = ("spot1h", "spot1d")
# CHOICE: a stripped name has mapKind "stripped" whatever prefix was stripped, the multiplier says which.
_PREFIX_RULES = (("1000000", 1_000_000), ("1000", 1_000), ("1M", 1_000_000))


@dataclass(frozen=True)
class InputSpec:
    """One input of the check: its key, the pull folder id, the file kind and the step in ms (None for funding)."""

    key: str
    pull_id: str
    kind: str
    step_ms: int | None


INPUTS = (
    InputSpec("funding", "um-funding", "funding", None),
    InputSpec("perp1h", "um-1h", "klines", HOUR_MS),
    InputSpec("perp1d", "um-1d", "klines", DAY_MS),
    InputSpec("spot1h", "spot-1h", "klines", HOUR_MS),
    InputSpec("spot1d", "spot-1d", "klines", DAY_MS),
    InputSpec("metrics", METRICS_PULL_ID, "metrics", STEP_5M_MS),
)
_INPUT_BY_KEY = {spec.key: spec for spec in INPUTS}


class BadInput(Exception):
    """A usage or input error found before any file is read, reported as `bad input:` with exit 2."""


# ---------------------------------------------------------------------------------------------------------------------
# Small pure functions
# ---------------------------------------------------------------------------------------------------------------------


def iso_utc(ms: int) -> str:
    """A time in ms as an ISO string in UTC."""
    return datetime.fromtimestamp(ms // 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def date_utc(ms: int) -> str:
    """The UTC date of a time in ms."""
    return datetime.fromtimestamp(ms // 1000, UTC).strftime("%Y-%m-%d")


@functools.cache
def period_start_ms(period: str) -> int:
    """The first millisecond of a manifest period, `YYYY-MM` or `YYYY-MM-DD`, in UTC."""
    shape = "%Y-%m" if len(period) == 7 else "%Y-%m-%d"
    return int(datetime.strptime(period, shape).replace(tzinfo=UTC).timestamp()) * 1000


def is_cut_row(kind: str, t_ms: int) -> bool:
    """True when a row lies at or after the end of exploration. Funding is judged on its rounded settlement hour."""
    if kind == "funding":
        return funding_settlement_hour(t_ms) >= EXPLORE_END_MS
    return t_ms >= EXPLORE_END_MS


def is_name_line(fields: Sequence[str]) -> bool:
    """True when every field of a header line is a plain name, so the line may be stored and printed."""
    return len(fields) > 0 and all(_NAME_LINE_FIELD.fullmatch(field) is not None for field in fields)


def unique_on_grid(
    times: np.ndarray, step_ms: int, extras: np.ndarray | None = None
) -> tuple[np.ndarray, np.ndarray | None, int, int]:
    """Unique times in increasing order, the off-grid ones left out, with the extra column of the first occurrence.

    Returns the on-grid times, the extras of the same rows, the number of repeated times (`duplicates`, found before
    the grid test) and the number of unique times that are not a whole multiple of the step (`offGrid`).
    """
    if times.size == 0:
        return np.empty(0, dtype=np.int64), (None if extras is None else extras[:0]), 0, 0
    uniq, first_index = np.unique(times, return_index=True)
    duplicates = int(times.size - uniq.size)
    on_grid = uniq % step_ms == 0
    off_grid = int(uniq.size - int(on_grid.sum()))
    grid_extras = None if extras is None else extras[first_index][on_grid]
    return uniq[on_grid], grid_extras, duplicates, off_grid


# CHOICE: `longestGapSteps` is the number of missing steps in the longest stretch (diff / step minus 1), and
# `duplicates` are counted before the grid test, so an off-grid time that repeats is one off-grid time and one
# duplicate. An input with no on-grid row has `offGrid` and `duplicates` null, as the brief says (the review's
# "keep the counts" is not followed).
# An input whose every row is off-grid or repeated therefore reads like an absent input: only the pull-level counts
# (`filesOpened`, `manifestRowsDiffer`) show that files were read.
def grid_figures(times: np.ndarray, step_ms: int, duplicates: int = 0, off_grid: int = 0) -> dict[str, Any]:
    """The figures of one input of one symbol from its unique on-grid times in increasing order."""
    if times.size == 0:
        return {
            "rows": 0,
            "offGrid": None,
            "duplicates": None,
            "firstUtc": None,
            "lastUtc": None,
            "firstDate": None,
            "lastDate": None,
            "days": None,
            "fullDays": None,
            "missingSteps": None,
            "gapStretches": None,
            "longestGapSteps": None,
        }
    days, per_day = np.unique(times // DAY_MS, return_counts=True)
    steps = np.diff(times) // step_ms
    missing = steps[steps > 1] - 1
    first, last = int(times[0]), int(times[-1])
    return {
        "rows": int(times.size),
        "offGrid": off_grid,
        "duplicates": duplicates,
        "firstUtc": iso_utc(first),
        "lastUtc": iso_utc(last),
        "firstDate": date_utc(first),
        "lastDate": date_utc(last),
        "days": int(days.size),
        "fullDays": int((per_day == DAY_MS // step_ms).sum()),
        "missingSteps": int(missing.sum()),
        "gapStretches": int(missing.size),
        "longestGapSteps": int(missing.max()) if missing.size else 0,
    }


def month_day_counts(times_ms: Sequence[int] | np.ndarray) -> dict[str, int]:
    """For each month 2020-01 to 2024-12 with any row, the number of distinct UTC dates with at least one time."""
    arr = np.asarray(times_ms, dtype=np.int64)
    if arr.size == 0:
        return {}
    days = np.unique(arr // DAY_MS)
    months, counts = np.unique(days.astype("datetime64[D]").astype("datetime64[M]"), return_counts=True)
    return {str(m): int(c) for m, c in zip(months, counts, strict=True) if _MONTHS[0] <= str(m) <= _MONTHS[-1]}


def months_present(counts: Mapping[str, int], threshold: int = MONTH_PRESENT_DAYS) -> frozenset[str]:
    """The months in which an input has rows on at least `threshold` days."""
    return frozenset(month for month, n in counts.items() if n >= threshold)


def map_spot_symbol(
    perp: str, spot_names: Sequence[str] | frozenset[str] | set[str]
) -> tuple[str | None, str, int | None]:
    """The spot symbol of a perp by name only: `(spotSymbol, mapKind, multiplier)`.

    The same name wins. Otherwise a leading `1000000`, `1000` or `1M` is stripped, in that order, and only when
    something remains. `spot_names` must hold only spot symbols that have a file before the end of exploration.
    """
    if perp in spot_names:
        return perp, "same", 1
    for prefix, multiplier in _PREFIX_RULES:
        if perp.startswith(prefix) and len(perp) > len(prefix):
            candidate = perp[len(prefix) :]
            if candidate in spot_names:
                return candidate, "stripped", multiplier
    return None, "none", None


def funding_gap_counts(frame: pd.DataFrame, first_open_ms: int, last_close_ms: int) -> dict[str, int]:
    """The gaps of `scan.funding_gaps` counted by kind."""
    counts = {"a": 0, "b": 0, "c": 0}
    for gap in funding_gaps(frame, first_open_ms, last_close_ms):
        counts[gap.kind] += 1
    return counts


# CHOICE: the interval key is written only for a whole number of hours from 1 to 24 (the only intervals Binance
# states). Any other finite value, a damaged field included, is counted under "other" and never echoed.
def _hours_key(value: float) -> str:
    if math.isnan(value):
        return "null"
    if 1 <= value <= MAX_STATED_HOURS and value == int(value):
        return str(int(value))
    return "other"


def _interval_hours(text: str) -> float:
    """The stated interval of a funding row as the sandbox reader reads it: empty or not finite is NaN."""
    if not text:
        return math.nan
    try:
        value = float(text)
    except ValueError:
        return math.nan
    return value if math.isfinite(value) else math.nan


# ---------------------------------------------------------------------------------------------------------------------
# Reading one file
# ---------------------------------------------------------------------------------------------------------------------


@dataclass
class FileRead:
    """What one file gives: its header fields, its data row count, its cut rows and the kept times."""

    header: tuple[str, ...] | None
    n_rows: int
    cut: int
    times: list[int]
    intervals: list[float]
    masks: list[int]


def _zip_lines(path: Path, label: str) -> list[str]:
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        if len(names) != 1:
            raise ValueError(f"{label}: zip archive must contain exactly one entry, got {len(names)}")
        with zf.open(names[0]) as raw:
            data = raw.read()
    try:
        return data.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        raise ValueError(f"{label}: not valid UTF-8") from None


def read_archive_file(path: Path, label: str, kind: str) -> FileRead:
    """Read the time column of one archive file, plus the interval of a funding row or the filled mask of a metrics row.

    The first non-blank line is a header when its first field does not parse as a time. A later line whose first
    field does not parse is a `ValueError` that names the file and the line number and quotes nothing.
    """
    header: tuple[str, ...] | None = None
    n_rows = 0
    cut = 0
    times: list[int] = []
    intervals: list[float] = []
    masks: list[int] = []
    first_line = True
    for line_no, raw in enumerate(_zip_lines(path, label), start=1):
        stripped = raw.strip()
        if not stripped:
            continue
        if kind == "klines":
            fields: list[str] = []
            head = stripped.split(",", 1)[0].strip()
        else:
            fields = [part.strip() for part in stripped.split(",")]
            head = fields[0]
        try:
            t_ms: int | None = parse_archive_time(head)
        except ValueError:
            t_ms = None
        if t_ms is None:
            if not first_line:
                raise ValueError(f"{label} line {line_no}: the first field is not a time")
            header = tuple(part.strip() for part in stripped.split(","))
            first_line = False
            continue
        first_line = False
        # A sealed row is counted and dropped before its shape is looked at, so it cannot stop the run.
        if is_cut_row(kind, t_ms):
            n_rows += 1
            cut += 1
            continue
        if kind == "funding" and len(fields) < FUNDING_MIN_FIELDS:
            raise ValueError(
                f"{label} line {line_no}: expected at least {FUNDING_MIN_FIELDS} fields, got {len(fields)}"
            )
        if kind == "metrics" and len(fields) < METRICS_MIN_FIELDS:
            raise ValueError(
                f"{label} line {line_no}: expected at least {METRICS_MIN_FIELDS} fields, got {len(fields)}"
            )
        n_rows += 1
        times.append(t_ms)
        if kind == "funding":
            intervals.append(_interval_hours(fields[1]))
        elif kind == "metrics":
            masks.append(sum(1 << i for i in range(len(METRIC_COLUMNS)) if fields[2 + i] != ""))
    return FileRead(header, n_rows, cut, times, intervals, masks)


# ---------------------------------------------------------------------------------------------------------------------
# One symbol and one input
# ---------------------------------------------------------------------------------------------------------------------


def _new_stats() -> dict[str, Any]:
    return {
        "read": 0,
        "withHeader": 0,
        "headerNotNameLine": 0,
        "cutRows": 0,
        "rowsDiffer": 0,
        "rowsDifferFirst10": [],
        "headers": {},
    }


@dataclass
class InputRead:
    """The kept raw times of one symbol and input, in manifest order, with what the files said about themselves."""

    times: np.ndarray
    intervals: np.ndarray
    masks: np.ndarray
    stats: dict[str, Any]


def read_input(directory: Path, kind: str, entries: Sequence[tuple[str, int | None]]) -> InputRead:
    """Read the files of one symbol of one pull. `entries` holds `(key, manifest rows)` in manifest order."""
    times: list[int] = []
    intervals: list[float] = []
    masks: list[int] = []
    stats = _new_stats()
    for key, manifest_rows in entries:
        path = directory.joinpath("zips", *key.split("/"))
        result = read_archive_file(path, key, kind)
        stats["read"] += 1
        stats["cutRows"] += result.cut
        if manifest_rows is None or manifest_rows != result.n_rows:
            stats["rowsDiffer"] += 1
            stats["rowsDifferFirst10"] = sorted([*stats["rowsDifferFirst10"], key])[:10]
        if result.header is not None:
            stats["withHeader"] += 1
            if not is_name_line(result.header):
                stats["headerNotNameLine"] += 1
            group = stats["headers"].setdefault(",".join(result.header), {"count": 0, "first": []})
            group["count"] += 1
            group["first"] = sorted([*group["first"], key])[:10]
        times.extend(result.times)
        intervals.extend(result.intervals)
        masks.extend(result.masks)
    return InputRead(
        np.array(times, dtype=np.int64),
        np.array(intervals, dtype=np.float64),
        np.array(masks, dtype=np.int64),
        stats,
    )


@dataclass
class GridSeries:
    """Unique on-grid times of one input of one symbol, with the filled mask of a metrics row."""

    times: np.ndarray
    masks: np.ndarray | None
    figures: dict[str, Any]


def build_grid_series(read: InputRead, spec: InputSpec) -> GridSeries:
    """The unique on-grid series of a klines or metrics input and its figures."""
    assert spec.step_ms is not None
    extras = read.masks if spec.kind == "metrics" else None
    times, masks, duplicates, off_grid = unique_on_grid(read.times, spec.step_ms, extras)
    figures = grid_figures(times, spec.step_ms, duplicates, off_grid)
    if spec.kind == "metrics":
        assert masks is not None
        columns: dict[str, Any] = {}
        for i, name in enumerate(METRIC_COLUMNS):
            filled = times[((masks >> i) & 1) == 1]
            columns[name] = {
                "rowsWithValue": int(filled.size),
                "firstDateWithValue": date_utc(int(filled[0])) if filled.size else None,
            }
        figures["columns"] = columns
    return GridSeries(times, masks, figures)


def _day_numbers(times: np.ndarray) -> np.ndarray:
    return np.unique(times // DAY_MS)


def _settlement_times(raw: np.ndarray) -> np.ndarray:
    return np.array([funding_settlement_hour(int(t)) for t in raw], dtype=np.int64)


def _span_counts(
    frame: pd.DataFrame, bars: np.ndarray, bar_ms: int, reason: str
) -> tuple[dict[str, int] | None, str | None]:
    if bars.size == 0:
        return None, reason
    first_open = int(bars[0])
    last_close = min(int(bars[-1]) + bar_ms, EXPLORE_END_MS)
    return funding_gap_counts(frame, first_open, last_close), None


# CHOICE: funding rows are unique by raw time (the first in manifest order keeps its interval), `firstUtc`, `lastUtc`,
# `firstDate`, `lastDate` and `days` use the rounded settlement hour, and `offGrid` is null (a settlement has no grid).
def build_funding(read: InputRead, perp1d: np.ndarray, perp1h: np.ndarray) -> tuple[dict[str, Any], np.ndarray]:
    """The figures of the funding input and the settlement hours of its rows (the base of its days)."""
    raw, first_index = np.unique(read.times, return_index=True)
    if raw.size == 0:
        figures: dict[str, Any] = {
            "rows": 0,
            "offGrid": None,
            "duplicates": None,
            "firstUtc": None,
            "lastUtc": None,
            "firstDate": None,
            "lastDate": None,
            "days": None,
            "intervalHoursSeen": None,
            "flags": None,
            "gaps": None,
            "gapsReason": None,
            "gaps1h": None,
            "gaps1hReason": None,
        }
        return figures, np.empty(0, dtype=np.int64)
    hours = read.intervals[first_index]
    settle = _settlement_times(raw)
    frame = pd.DataFrame({"time": raw.astype(np.int64), "intervalHours": hours.astype(np.float64)})
    seen = Counter(_hours_key(float(h)) for h in hours)
    gaps, gaps_reason = _span_counts(frame, perp1d, DAY_MS, "no perp 1d")
    gaps_1h, gaps_1h_reason = _span_counts(frame, perp1h, HOUR_MS, "no perp 1h")
    first, last = int(settle.min()), int(settle.max())
    figures = {
        "rows": int(raw.size),
        "offGrid": None,
        "duplicates": int(read.times.size - raw.size),
        "firstUtc": iso_utc(first),
        "lastUtc": iso_utc(last),
        "firstDate": date_utc(first),
        "lastDate": date_utc(last),
        "days": int(_day_numbers(settle).size),
        "intervalHoursSeen": dict(sorted(seen.items())),
        "flags": funding_flags(frame),
        "gaps": gaps,
        "gapsReason": gaps_reason,
        "gaps1h": gaps_1h,
        "gaps1hReason": gaps_1h_reason,
    }
    return figures, settle


def _overlap(perp: np.ndarray, spot: np.ndarray) -> dict[str, Any]:
    both = np.intersect1d(perp, spot, assume_unique=True)
    if both.size == 0:
        return {"bars": 0, "days": 0, "firstDate": None, "lastDate": None}
    return {
        "bars": int(both.size),
        "days": int(_day_numbers(both).size),
        "firstDate": date_utc(int(both[0])),
        "lastDate": date_utc(int(both[-1])),
    }


def _joint(*day_sets: np.ndarray) -> int:
    common = day_sets[0]
    for other in day_sets[1:]:
        common = np.intersect1d(common, other, assume_unique=True)
    return int(common.size)


def run_symbol(task: Mapping[str, Any]) -> dict[str, Any]:
    """Everything one symbol gives. A symbol is independent of every other, so tasks may run in any process."""
    symbol = task["symbol"]
    reads: dict[str, InputRead] = {}
    for spec in INPUTS:
        directory, entries = task["own"][spec.key]
        reads[spec.key] = read_input(Path(directory), spec.kind, entries)

    series: dict[str, GridSeries] = {}
    inputs: dict[str, Any] = {}
    for spec in INPUTS:
        if spec.kind != "funding":
            series[spec.key] = build_grid_series(reads[spec.key], spec)
            inputs[spec.key] = series[spec.key].figures
    perp1h = series["perp1h"].times
    perp1d = series["perp1d"].times
    funding_figures, settle = build_funding(reads["funding"], perp1d, perp1h)
    inputs["funding"] = funding_figures

    month_days: dict[str, dict[str, int] | None] = {
        "perp1d": month_day_counts(perp1d),
        "perp1h": month_day_counts(perp1h),
        "funding": month_day_counts(settle),
        "metrics": month_day_counts(series["metrics"].times),
    }
    metrics = series["metrics"]
    column_days: dict[str, np.ndarray] = {}
    for i, name in enumerate(METRIC_COLUMNS):
        filled = metrics.times[((metrics.masks >> i) & 1) == 1] if metrics.masks is not None else metrics.times[:0]
        month_days[name] = month_day_counts(filled)
        column_days[name] = _day_numbers(filled)

    pairs: dict[str, Any] | None = None
    spot_series: dict[str, GridSeries] = {}
    has_perp = perp1h.size > 0 or perp1d.size > 0
    spot_task = task["spot"]
    if has_perp:
        if spot_task["mapKind"] == "same":
            spot_series = {key: series[key] for key in _SPOT_KEYS}
        elif spot_task["mapKind"] == "stripped":
            for key in _SPOT_KEYS:
                directory, entries = spot_task["entries"][key]
                spot_series[key] = build_grid_series(read_input(Path(directory), "klines", entries), _INPUT_BY_KEY[key])
        pairs = {
            "spotSymbol": spot_task["symbol"],
            "mapKind": spot_task["mapKind"],
            "multiplier": spot_task["multiplier"],
        }
        for key, perp_times in (("spot1h", perp1h), ("spot1d", perp1d)):
            mapped = spot_series.get(key)
            spot_times = mapped.times if mapped is not None else np.empty(0, dtype=np.int64)
            pairs[key] = (
                mapped.figures if mapped is not None else grid_figures(spot_times, _INPUT_BY_KEY[key].step_ms or 1)
            )
            pairs["overlap" + key[-2:]] = _overlap(perp_times, spot_times)
            month_days[key] = month_day_counts(spot_times) if mapped is not None else None
    else:
        month_days["spot1h"] = None
        month_days["spot1d"] = None
    spot_1h_days = _day_numbers(spot_series["spot1h"].times) if "spot1h" in spot_series else np.empty(0, np.int64)
    spot_1d_days = _day_numbers(spot_series["spot1d"].times) if "spot1d" in spot_series else np.empty(0, np.int64)

    perp1h_days, perp1d_days = _day_numbers(perp1h), _day_numbers(perp1d)
    funding_days, metrics_days = _day_numbers(settle), _day_numbers(metrics.times)
    joint = {
        "perp1hFunding": _joint(perp1h_days, funding_days),
        "perp1hMetrics": _joint(perp1h_days, metrics_days),
        "perp1hSpot1h": _joint(perp1h_days, spot_1h_days),
        "perp1dFundingMetrics": _joint(perp1d_days, funding_days, metrics_days),
        "all6": _joint(perp1h_days, perp1d_days, funding_days, spot_1h_days, spot_1d_days, metrics_days),
    }
    return {
        "symbol": symbol,
        "inputs": inputs,
        "pairs": pairs,
        "joint": joint,
        "monthDays": month_days,
        "stats": {spec.pull_id: reads[spec.key].stats for spec in INPUTS},
    }


# ---------------------------------------------------------------------------------------------------------------------
# The whole run
# ---------------------------------------------------------------------------------------------------------------------


def _read_manifest_rows(directory: Path) -> dict[str, int | None]:
    """The `rows` field of each manifest line, by key. Nothing else is taken from the file."""
    rows: dict[str, int | None] = {}
    for raw in (directory / "manifest.jsonl").read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        item = json.loads(line)
        value = item.get("rows")
        rows[item["key"]] = value if isinstance(value, int) and not isinstance(value, bool) else None
    return rows


@dataclass
class PullPlan:
    """One opened pull with its counts and the files that may be read, by symbol, in manifest order."""

    pull_id: str
    directory: Path
    files: int
    not_opened: int
    locked: list[str]
    entries: dict[str, list[tuple[str, int | None]]]
    symbols: frozenset[str]
    early_symbols: frozenset[str]


def plan_pull(pulls_dir: Path, pull_id: str) -> PullPlan:
    directory = pulls_dir / pull_id
    if not directory.is_dir():
        raise BadInput(f"missing pull folder {pull_id}")
    pull = open_pull(directory)
    if pull.dataset != pull_id:
        raise BadInput(f"{pull_id}: plan.json dataset is {pull.dataset!r}")
    manifest_rows = _read_manifest_rows(directory)
    locked_pairs = set(LOCKED_METRICS_FILES) if pull_id == METRICS_PULL_ID else set()
    files = 0
    not_opened = 0
    locked: list[str] = []
    entries: dict[str, list[tuple[str, int | None]]] = {}
    for symbol, listed in pull.files.items():
        for period, key in listed:
            files += 1
            if period_start_ms(period) >= EXPLORE_END_MS:
                not_opened += 1
            elif (symbol, period) in locked_pairs:
                locked.append(f"{symbol}-metrics-{period}.zip")
            else:
                entries.setdefault(symbol, []).append((key, manifest_rows.get(key)))
    early = frozenset(
        symbol for symbol, listed in pull.files.items() if any(period_start_ms(p) < EXPLORE_END_MS for p, _ in listed)
    )
    return PullPlan(pull_id, directory, files, not_opened, sorted(locked), entries, frozenset(pull.files), early)


def _build_tasks(plans: Mapping[str, PullPlan], symbols: Sequence[str]) -> list[dict[str, Any]]:
    # D9: a spot symbol counts for the name rule only when it has a file that starts before the end of exploration.
    spot_names = plans["spot-1h"].early_symbols | plans["spot-1d"].early_symbols
    tasks: list[dict[str, Any]] = []
    for symbol in symbols:
        own = {
            spec.key: (str(plans[spec.pull_id].directory), plans[spec.pull_id].entries.get(symbol, []))
            for spec in INPUTS
        }
        spot_symbol, map_kind, multiplier = map_spot_symbol(symbol, spot_names)
        spot: dict[str, Any] = {"symbol": spot_symbol, "mapKind": map_kind, "multiplier": multiplier, "entries": {}}
        if map_kind == "stripped":
            for key in _SPOT_KEYS:
                plan = plans[_INPUT_BY_KEY[key].pull_id]
                spot["entries"][key] = (str(plan.directory), plan.entries.get(spot_symbol or "", []))
        tasks.append({"symbol": symbol, "own": own, "spot": spot})
    return tasks


def _run_tasks(tasks: Sequence[dict[str, Any]], workers: int) -> list[dict[str, Any]]:
    if workers <= 1:
        return [run_symbol(task) for task in tasks]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(run_symbol, tasks, chunksize=1))


# CHOICE: a file without a header line is not counted in `filesHeaderDiffers` (it is in `filesWithoutHeader`), a header
# line is compared as its stripped fields joined by commas, and a manifest line without an integer `rows` counts as a
# row difference.
def _pull_summary(plan: PullPlan, results: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """The pull's counts, and its stored header line: that of the first opened file that has one, in sorted order."""
    stats = [(r["symbol"], r["stats"][plan.pull_id]) for r in results]
    with_header = sum(s["withHeader"] for _, s in stats)
    stored: str | None = None
    for _, s in stats:
        if s["headers"]:
            stored = min(s["headers"].items(), key=lambda item: item[1]["first"][0])[0]
            break
    differs = 0
    differs_first: list[str] = []
    for _, s in stats:
        keys: list[str] = []
        for line, group in s["headers"].items():
            if line != stored:
                differs += group["count"]
                keys.extend(group["first"])
        differs_first.extend(sorted(keys)[: 10 - len(differs_first)])
    differ_names: list[str] = []
    for _, s in stats:
        differ_names.extend(s["rowsDifferFirst10"])
    shown = stored if stored is not None and is_name_line(stored.split(",")) else "not printed"
    opened = sum(s["read"] for _, s in stats)
    summary: dict[str, Any] = {
        "files": plan.files,
        "filesOpened": opened,
        "filesNotOpened": plan.not_opened,
        "lockedNotRead": plan.locked,
        "cutRows": sum(s["cutRows"] for _, s in stats),
        "manifestRowsDiffer": sum(s["rowsDiffer"] for _, s in stats),
        "manifestRowsDifferFirst10": differ_names[:10],
        "header": None if stored is None else shown,
        "headerNotNameLine": sum(s["headerNotNameLine"] for _, s in stats),
        "filesWithHeader": with_header,
        "filesWithoutHeader": opened - with_header,
        "symbolsSealedOnly": len(plan.symbols - plan.early_symbols),
    }
    if plan.pull_id == METRICS_PULL_ID:
        if stored is None:
            check = "no header"
        else:
            check = "match" if tuple(stored.split(",")) == EXPECTED_METRICS_HEADER else "mismatch"
        summary["headerCheck"] = check
        summary["filesHeaderDiffers"] = differs
        summary["filesHeaderDiffersFirst10"] = differs_first
    return summary


# CHOICE: the tables (per input, monthly, start) count a spot input through the name-rule spot symbol (`pairs.spot1h`,
# `pairs.spot1d`, the month days of that symbol), while `inputs.spot1h` and `inputs.spot1d` of a symbol are its own
# name.
def _figures_for_table(record: Mapping[str, Any], key: str) -> dict[str, Any] | None:
    """The figures of an input as the tables count them: a spot input is that of the name-rule spot symbol."""
    if key in _SPOT_KEYS:
        pairs = record["pairs"]
        return None if pairs is None else pairs[key]
    return record["inputs"][key]


def _year_buckets(dates: Sequence[str]) -> dict[str, int]:
    buckets = {str(year): 0 for year in _YEARS}
    buckets["other"] = 0
    for value in dates:
        year = value[:4]
        buckets[year if year in buckets else "other"] += 1
    return buckets


def _input_tables(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    tables: dict[str, Any] = {}
    for spec in INPUTS:
        figs = [f for f in (_figures_for_table(r, spec.key) for r in records) if f is not None and f["rows"] > 0]
        is_funding = spec.kind == "funding"
        gap_symbols = [f for f in figs if not is_funding and f["gapStretches"]]
        tables[spec.key] = {
            "symbols": len(figs),
            "firstYear": _year_buckets([f["firstDate"] for f in figs]),
            "endsBefore": sum(f["lastDate"] < _LAST_FULL_DATE for f in figs),
            "rows": sum(f["rows"] for f in figs),
            "missingSteps": None if is_funding else sum(f["missingSteps"] for f in figs),
            "gapStretches": None if is_funding else sum(f["gapStretches"] for f in figs),
            "symbolsWithGap": None if is_funding else len(gap_symbols),
        }
    return tables


def _core3_table(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    latest: list[str] = []
    missing = 0
    for rec in records:
        firsts = [rec["inputs"][key]["firstDate"] for key in ("perp1d", "funding", "metrics")]
        if any(f is None for f in firsts):
            missing += 1
        else:
            latest.append(max(firsts))
    return {"latestFirstYear": _year_buckets(latest), "missing": missing}


def _interval_key_order(key: str) -> tuple[int, int]:
    """Whole hours in increasing order, then "other", then "null"."""
    if key == "null":
        return (2, 0)
    if key == "other":
        return (1, 0)
    return (0, int(key))


def _funding_summary(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    sets: Counter[str] = Counter()
    gaps = {"a": 0, "b": 0, "c": 0}
    gaps_1h = {"a": 0, "b": 0, "c": 0}
    no_interval = too_close = 0
    for rec in records:
        fig = rec["inputs"]["funding"]
        if fig["rows"] == 0:
            continue
        keys = sorted(fig["intervalHoursSeen"], key=_interval_key_order)
        sets["{" + ", ".join(keys) + "}"] += 1
        for target, source in ((gaps, fig["gaps"]), (gaps_1h, fig["gaps1h"])):
            if source is not None:
                for kind in target:
                    target[kind] += source[kind]
        no_interval += fig["flags"]["noInterval"]
        too_close += fig["flags"]["tooClose"]
    return {
        "intervalSets": dict(sorted(sets.items())),
        "gaps": gaps,
        "gaps1h": gaps_1h,
        "noInterval": no_interval,
        "tooClose": too_close,
    }


def _spot_summary(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    kinds: Counter[str] = Counter()
    multipliers: Counter[str] = Counter()
    for rec in records:
        pairs = rec["pairs"]
        if pairs is None:
            continue
        kinds[pairs["mapKind"]] += 1
        multipliers["none" if pairs["multiplier"] is None else str(pairs["multiplier"])] += 1
    return {"byMapKind": dict(sorted(kinds.items())), "byMultiplier": dict(sorted(multipliers.items()))}


def _monthly_table(included: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for month in _MONTHS:
        row: dict[str, Any] = {"month": month}
        for column in (*_PRESENT_COLUMNS, "core3", "all6", "rule_funding", "rule_spot1d"):
            row[column] = 0
        for name in METRIC_COLUMNS:
            row["rule_" + name] = 0
        for rec in included:
            days = rec["monthDays"]

            def has(column: str, days: Mapping[str, Any] = days, month: str = month) -> bool:
                counts = days.get(column)
                return counts is not None and counts.get(month, 0) >= MONTH_PRESENT_DAYS

            present = {column: has(column) for column in _PRESENT_COLUMNS}
            for column, flag in present.items():
                row[column] += flag
            row["core3"] += present["perp1d"] and present["funding"] and present["metrics"]
            row["all6"] += all(present.values())
            base = present["perp1d"] and present["funding"]
            row["rule_funding"] += base
            row["rule_spot1d"] += base and present["spot1d"]
            for name in METRIC_COLUMNS:
                row["rule_" + name] += base and has(name)
        rows.append(row)
    return rows


def _csv_text(header: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow(["" if value is None else value for value in row])
    return buffer.getvalue()


def _coverage_csv(records: Sequence[Mapping[str, Any]]) -> str:
    header = [
        "symbol",
        "input",
        "rows",
        "offGrid",
        "duplicates",
        "firstDate",
        "lastDate",
        "days",
        "fullDays",
        "missingSteps",
        "gapStretches",
        "longestGapSteps",
        "gapA1d",
        "gapB1d",
        "gapC1d",
        "gapA1h",
        "gapB1h",
        "gapC1h",
        "noInterval",
        "tooClose",
    ]
    rows: list[list[Any]] = []
    for rec in records:
        for spec in INPUTS:
            fig = rec["inputs"][spec.key]
            row: list[Any] = [rec["symbol"], spec.key]
            row += [fig.get(name) for name in header[2:12]]
            if spec.kind == "funding":
                for span in (fig["gaps"], fig["gaps1h"]):
                    row += [None if span is None else span[kind] for kind in "abc"]
                flags = fig["flags"]
                row += [None if flags is None else flags["noInterval"], None if flags is None else flags["tooClose"]]
            else:
                row += [None] * 8
            rows.append(row)
    return _csv_text(header, rows)


def _monthly_by_symbol_csv(records: Sequence[Mapping[str, Any]]) -> str:
    columns = (*_PRESENT_COLUMNS, *METRIC_COLUMNS)
    rows: list[list[Any]] = []
    for rec in records:
        for month in _MONTHS:
            row: list[Any] = [rec["symbol"], month]
            for column in columns:
                counts = rec["monthDays"].get(column)
                row.append(None if counts is None else counts.get(month, 0))
            rows.append(row)
    return _csv_text(["symbol", "month", *columns], rows)


def _pairs_csv(records: Sequence[Mapping[str, Any]]) -> str:
    header = [
        "perp",
        "spotSymbol",
        "mapKind",
        "multiplier",
        "spot1hRows",
        "spot1dRows",
        "overlap1hBars",
        "overlap1dBars",
        "overlapFirstDate",
        "overlapLastDate",
    ]
    rows: list[list[Any]] = []
    for rec in records:
        pairs = rec["pairs"]
        if pairs is None:
            continue
        # CHOICE: the first and the last overlap date of pairs.csv are those of the 1d overlap, the bars of the basis.
        rows.append(
            [
                rec["symbol"],
                pairs["spotSymbol"],
                pairs["mapKind"],
                pairs["multiplier"],
                pairs["spot1h"]["rows"],
                pairs["spot1d"]["rows"],
                pairs["overlap1h"]["bars"],
                pairs["overlap1d"]["bars"],
                pairs["overlap1d"]["firstDate"],
                pairs["overlap1d"]["lastDate"],
            ]
        )
    return _csv_text(header, rows)


def _json_text(document: Mapping[str, Any]) -> str:
    return json.dumps(document, sort_keys=True, allow_nan=False, separators=(",", ":")) + "\n"


def _md_table(header: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join(["---"] * len(header)) + " |"]
    lines += ["| " + " | ".join("n/a" if cell is None else str(cell) for cell in row) + " |" for row in rows]
    return lines


# CHOICE: stdout item 4 is one markdown table with a row per input, `included` is a field of the coverage.json symbol
# records only (the per-symbol CSVs do not change with the classes file), and `core3.missing` counts the included
# symbols that lack one of perp1d, funding and metrics.
def _stdout_lines(
    doc: Mapping[str, Any],
    monthly: Sequence[Mapping[str, Any]],
    classes_path: str,
    n_included: int,
    out_hashes: Sequence[tuple[str, str]],
    elapsed: float,
) -> list[str]:
    pulls = doc["pulls"]
    metrics = pulls[METRICS_PULL_ID]
    check = {"match": "match", "mismatch": "MISMATCH", "no header": "NO HEADER"}[metrics["headerCheck"]]
    lines = [f"metrics header check: {check}, files with another header {metrics['filesHeaderDiffers']}"]
    for spec in INPUTS:
        p = pulls[spec.pull_id]
        lines.append(
            f"{spec.pull_id}: files {p['files']}, opened {p['filesOpened']}, not opened (named 2025-01 or later) "
            f"{p['filesNotOpened']}, locked not read {len(p['lockedNotRead'])}, rows cut at the seal {p['cutRows']}, "
            f"manifest rows differ {p['manifestRowsDiffer']}"
        )
    for spec in INPUTS:
        p = pulls[spec.pull_id]
        lines.append(
            f"header {spec.pull_id}: {'none' if p['header'] is None else p['header']}, opened files with a header "
            f"{p['filesWithHeader']}, without {p['filesWithoutHeader']}"
        )
    lines.append("locked names: " + ", ".join(f"{s}-metrics-{p}.zip" for s, p in LOCKED_METRICS_FILES))
    lines.append("")
    lines.append("inputs, counted over the included symbols (a spot input is that of the name-rule spot symbol)")
    year_cols = [str(y) for y in _YEARS]
    header = ["input", "symbols with rows", *year_cols, "other", "ending before 2024-12-31", "rows"]
    header += ["missing steps", "gap stretches", "symbols with a gap"]
    table_rows = []
    for spec in INPUTS:
        t = doc["inputTables"][spec.key]
        table_rows.append(
            [spec.key, t["symbols"], *(t["firstYear"][y] for y in (*year_cols, "other")), t["endsBefore"], t["rows"]]
            + [t["missingSteps"], t["gapStretches"], t["symbolsWithGap"]]
        )
    lines += _md_table(header, table_rows)
    lines.append("")
    fs = doc["fundingSummary"]
    lines.append("funding interval sets: " + ", ".join(f"{k}={v}" for k, v in fs["intervalSets"].items()))
    for label, name in (("perp 1d span", "gaps"), ("perp 1h span", "gaps1h")):
        g = fs[name]
        lines.append(f"funding gaps ({label}): a {g['a']}, b {g['b']}, c {g['c']}")
    lines.append(f"funding no interval {fs['noInterval']}, too close {fs['tooClose']}")
    lines.append("")
    ss = doc["spotSummary"]
    lines.append("spot mapping by kind: " + ", ".join(f"{k}={v}" for k, v in ss["byMapKind"].items()))
    lines.append("spot mapping by multiplier: " + ", ".join(f"{k}={v}" for k, v in ss["byMultiplier"].items()))
    lines.append("")
    lines.append(f"monthly table, included symbols with at least {MONTH_PRESENT_DAYS} days in the month")
    columns = [c for c in monthly[0]]
    lines += _md_table(columns, [[row[c] for c in columns] for row in monthly])
    lines.append("")
    lines.append("start table, first year of each input and the latest first year of perp1d, funding and metrics")
    st = doc["startTable"]
    start_rows = [
        [spec.key, *(doc["inputTables"][spec.key]["firstYear"][y] for y in (*year_cols, "other"))] for spec in INPUTS
    ]
    start_rows.append(["core3 latest first year", *(st["core3"]["latestFirstYear"][y] for y in (*year_cols, "other"))])
    lines += _md_table(["input", *year_cols, "other"], start_rows)
    lines.append(f"core3 missing one of the three inputs: {st['core3']['missing']}")
    lines.append("")
    lines.append(f"classes: {classes_path}")
    lines.append(f"symbols counted {n_included}")
    lines += [f"{path} sha256 {digest}" for path, digest in out_hashes]
    lines.append(f"elapsed {elapsed:.1f}")
    return lines


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.checks.c1m_coverage")
    parser.add_argument("--pulls", required=True, help="a folder that holds the six pull folders by their ids")
    parser.add_argument("--out", required=True)
    parser.add_argument("--classes", required=True, help="the X1 classes file, required by the study's input rule")
    parser.add_argument("--workers", type=int, default=1)
    return parser


def _setup(args: argparse.Namespace) -> tuple[dict[str, PullPlan], list[str], tuple[str, ...]]:
    if args.workers < 1:
        raise BadInput("--workers must be at least 1")
    out = Path(args.out)
    taken = [name for name in _OUTPUT_NAMES if (out / name).exists()]
    if taken:
        raise BadInput(f"--out already holds {', '.join(taken)}")
    classes = load_classes(args.classes)
    included = included_symbols(classes)
    pulls_dir = Path(args.pulls)
    plans = {spec.pull_id: plan_pull(pulls_dir, spec.pull_id) for spec in INPUTS}
    # CHOICE: the symbols are those that have a file before the end of exploration in some pull, and no others. An
    # included symbol of the classes file whose files all start at or after it gets no record and is never named: it
    # is only counted, in `includedSealedOnly`. So the brief's "every included symbol has a row" does not hold for it
    # (research lead's ruling, 2026-12-04, because a listing in the sealed span is itself a sealed fact).
    symbols = sorted(set().union(*(p.early_symbols for p in plans.values())))
    return plans, symbols, included


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    started = time.monotonic()
    try:
        plans, symbols, included = _setup(args)
    except BadInput as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2
    except (ValueError, OSError, KeyError) as exc:
        print(f"bad input: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    included_set = frozenset(included)
    try:
        results = _run_tasks(_build_tasks(plans, symbols), args.workers)
        records: list[dict[str, Any]] = []
        for result in results:
            records.append({**result, "included": result["symbol"] in included_set})
        in_scope = [r for r in records if r["included"]]
        monthly = _monthly_table(in_scope)
        input_tables = _input_tables(in_scope)
        doc: dict[str, Any] = {
            "schema": SCHEMA,
            "explore_end_ms": EXPLORE_END_MS,
            "pulls": {spec.pull_id: _pull_summary(plans[spec.pull_id], results) for spec in INPUTS},
            "symbols": {
                r["symbol"]: {
                    "included": r["included"],
                    "inputs": r["inputs"],
                    "pairs": r["pairs"],
                    "joint": r["joint"],
                }
                for r in records
            },
            "includedSealedOnly": len(included_set - {r["symbol"] for r in records}),
            "monthly": monthly,
            "inputTables": input_tables,
            "fundingSummary": _funding_summary(in_scope),
            "spotSummary": _spot_summary(in_scope),
            "startTable": {
                "firstYear": {key: table["firstYear"] for key, table in input_tables.items()},
                "endsBefore": {key: table["endsBefore"] for key, table in input_tables.items()},
                "core3": _core3_table(in_scope),
            },
        }
        monthly_columns = list(monthly[0])
        texts = {
            "coverage.json": _json_text(doc),
            "coverage.csv": _coverage_csv(records),
            "monthly.csv": _csv_text(monthly_columns, [[row[c] for c in monthly_columns] for row in monthly]),
            "monthly_by_symbol.csv": _monthly_by_symbol_csv(records),
            "pairs.csv": _pairs_csv(records),
        }
        out = Path(args.out)
        if not out.exists():
            out.mkdir(parents=True, mode=0o700)
            os.chmod(out, 0o700)
        hashes: list[tuple[str, str]] = []
        for name in _OUTPUT_NAMES:
            data = texts[name].encode("utf-8")
            with (out / name).open("xb") as handle:
                handle.write(data)
            hashes.append((str(out / name), hashlib.sha256(data).hexdigest()))
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    except (zlib.error, EOFError, ArithmeticError, RuntimeError) as exc:
        # A corrupt or truncated stream, an unsupported compression, an encrypted entry (`NotImplementedError` and
        # `RuntimeError`), a field that overflows, a crashed worker (`BrokenProcessPool` is a `RuntimeError`). Only the
        # class is printed: the message of these may come from the data.
        name = "zlib.error" if isinstance(exc, zlib.error) else type(exc).__name__
        print(f"error: {name}", file=sys.stderr)
        return 2
    lines = _stdout_lines(doc, monthly, args.classes, len(included), hashes, time.monotonic() - started)
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
