"""AB1 Stage 0: the return-free count of the 1m pull for the ten signal coins, and the three rules that follow from it.

SANDBOX, exploration, no claim.

`count` reads the minutes of the ten signal coins from the `um-1m` pull, repeats XS2's field 9 check on them, counts the
flow-usable cell bars at 1h, 4h and 1d, and counts the failed-push events and the triggers of each entry as the study
would see them. `rule` applies the three pruning rules of the study brief (draft 4, "Stage 0") to those counts. Neither
command computes a return, a score or a price figure, charges a ledger line or is a trial. Build brief 37c and the study
brief govern.

    python -m sandbox.checks.ab1_stage0 count --um-1h DIR --um-1d DIR --um-1m DIR --export DIR --out DIR
    python -m sandbox.checks.ab1_stage0 rule --stage0 DIR --out FILE

Value discipline. Nothing printed or written holds a price, a volume, a return or a ratio of data values. Only counts,
open times, coin names and hashes are written, and no number in `stage0.json` is a float. The success message of both
commands names the files and their hashes and prints no count (the output is closed to every seat but the research
lead, ruling 3). A failure line also names code locations (file base names and line numbers), which are not data.

The seal. A file of a pull whose period is 2025-01 or later is never passed to anything that opens it. Every list of
files here comes from `pull.files[symbol]` with every pair whose period satisfies `pulls._is_sealed_period` dropped
before any open (`unsealed_entries`), and the minutes, the 1h bars and the 1d bars are read through `sandbox.pulls`,
which leaves sealed files unopened itself. The module lists no folder and holds no folder name of a pull or of the
export: a pull is identified by the dataset of its plan.

The signal rules are not written here. Events, flow measures, reference counts and triggers come from `ab1_signals`
only (`events`, `flow_flags` and `entry_states`).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import resource
import sys
import traceback
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from sandbox import HISTORY_END_MS, ab1_profile, ab1_signals, pulls, runner, t1_bars, t1_signals
from sandbox.bars import BAR_COLUMNS, DAY_MS, INTERVAL_MS
from sandbox.checks import xs2_flow_coverage
from sandbox.checks.c1m_coverage import unique_on_grid
from sandbox.studies.t1_time_series import SIGNAL_COINS

SCHEMA = "ab1-stage0-1"
VERDICT_SCHEMA = "ab1-stage0-verdict-1"
MARKING = "SANDBOX, exploration, no claim"
OUTPUT_NAMES = ("stage0.json", "stage0.md", "stage0.log")
NOT_AVAILABLE = "n/a"
ABSENT = "absent"
MINUTE_MS = ab1_profile.MINUTE_MS

PULL_DATASETS = {"um-1h": "um-1h", "um-1d": "um-1d", "um-1m": "um-1m"}
ENTRY_KINDS = ("fp", "abs", "exh", "rt")
FLOW_KINDS = ("abs", "exh")

# The three rules of the study brief, fixed there before any count (draft 4, "Stage 0"), not choices of the implementer.
FLOOR_STOP_PERCENT = 50
FLOOR_FLAG_PERCENT = 90
MIN_TRIGGERS = 100
EXITS_PER_ENTRY = 4
LINES_PER_CELL = 2
REASON_FIELD9 = "field 9 not confirmed"
REASON_FLOOR = "under 50% of events flow-usable"
REASON_SPARSE = "under 100 triggers"

# The relative tolerance of the `rangeUnequalNear` count. No rule reads that count.
NEAR_REL_TOL = 1e-9

TOP_KEYS = frozenset(
    {
        "arguments",
        "barsPooled",
        "coins",
        "events",
        "field9",
        "fingerprints",
        "lookbacks",
        "marking",
        "perCoin",
        "referenceMin",
        "schema",
        "timeframes",
    }
)
FIELD9_KEYS = frozenset({"barRows", "classes", "field9Confirmed", "files", "headers", "notConfirming"})
EVENT_KEYS = frozenset({"abs", "down", "events", "exh", "flowUsable", "triggers", "up"})
MEASURE_KEYS = frozenset({"defined", "underM"})

_FRAME_COUNTS = (
    ("sealed_files", "sealedFiles"),
    ("sealed_rows", "sealedRows"),
    ("after_end_rows", "afterEndRows"),
    ("duplicate_rows", "duplicateRows"),
    ("conflicts", "conflicts"),
)


class RefusedInput(Exception):
    """A usage or input error found before any file is read. Its message quotes no value and no path."""


class StepFailed(Exception):
    """A step of `count` that failed. Carries the step, the coin, the class name of the cause and the code locations
    where it was raised (file base names and line numbers), never a message, an argument or a value."""

    def __init__(self, step: str, coin: str, kind: str, where: str) -> None:
        super().__init__(f"{step} {coin} {kind} {where}")
        self.step = step
        self.coin = coin
        self.kind = kind
        self.where = where


# ---------------------------------------------------------------------------------------------------------------------
# Log and steps
# ---------------------------------------------------------------------------------------------------------------------


def _peak_mb() -> int:
    """The peak resident memory of this process so far, in whole MB (Linux reports kilobytes, macOS bytes)."""
    scale = 1.0 / (1024.0 * 1024.0) if sys.platform == "darwin" else 1.0 / 1024.0
    return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale)


class _Log:
    """The lines of `stage0.log`: one line per step with a UTC time and the peak memory so far."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def add(self, step: str, coin: str = "") -> None:
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        where = f" coin {coin}" if coin else ""
        self.lines.append(f"{stamp} peak {_peak_mb()} MB step {step}{where}")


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
    except Exception as exc:
        raise StepFailed(step, coin, type(exc).__name__, _code_locations(exc)) from None
    log.add(step, coin)


# ---------------------------------------------------------------------------------------------------------------------
# What a pull holds, from its manifest alone
# ---------------------------------------------------------------------------------------------------------------------


def unsealed_entries(pull: pulls.Pull, symbol: str) -> list[tuple[str, str]]:
    """The `(period, key)` pairs of a coin in manifest order with every sealed period dropped, by its name, before any
    file is opened. This is the one list of files that this module hands to a reader."""
    return [(period, key) for period, key in pull.files.get(symbol, ()) if not pulls._is_sealed_period(period)]


def pull_counts(pull: pulls.Pull, symbol: str) -> dict[str, int]:
    """Entries, distinct keys, distinct periods and entries dropped as sealed, from `pull.files[symbol]` alone. A key
    listed twice shows as entries above distinct keys."""
    pairs = pull.files.get(symbol, ())
    return {
        "entries": len(pairs),
        "distinctKeys": len({key for _period, key in pairs}),
        "distinctPeriods": len({period for period, _key in pairs}),
        "droppedSealed": len(pairs) - len(unsealed_entries(pull, symbol)),
    }


# ---------------------------------------------------------------------------------------------------------------------
# Item 1: the minutes
# ---------------------------------------------------------------------------------------------------------------------


def _empty_minutes() -> pd.DataFrame:
    """A minutes frame with no row, for a coin that the pull does not hold."""
    data: dict[str, np.ndarray] = {"openTime": np.empty(0, dtype=np.int64)}
    for name in BAR_COLUMNS[1:]:
        data[name] = np.empty(0, dtype=np.float64)
    return pd.DataFrame(data)


def load_minutes(pull: pulls.Pull, symbol: str) -> pd.DataFrame:
    """The coin's 1m frame through `ab1_profile.load_minutes`.

    # CHOICE: a coin that the pull does not list gets a frame with no row, so that Stage 0 counts the absence (the study
    # brief says the presence of the ten coins is UNVERIFIED and that Stage 0 counts it) instead of failing.
    """
    if symbol not in pull.files:
        return _empty_minutes()
    return ab1_profile.load_minutes(pull, symbol)


def minute_facts(minutes: pd.DataFrame, *, in_pull: bool) -> dict[str, Any]:
    """Rows, first and last open time, the minutes missing between them on the 60,000 ms grid, the UTC days that hold
    one, the rows off that grid, and the counts that `sandbox.pulls` sets on the frame.

    # CHOICE: a frame with no row has the string "n/a" for its first and last open time, so that no JSON null is used.
    """
    times = minutes["openTime"].to_numpy(dtype=np.int64)
    facts: dict[str, Any] = {"inPull": in_pull, "rows": int(times.size)}
    if times.size:
        first = int(times[0])
        missing = t1_bars.missing_step_times(minutes, MINUTE_MS)
        facts["firstOpen"] = first
        facts["lastOpen"] = int(times[-1])
        facts["missingMinutes"] = int(missing.size)
        facts["missingDays"] = int(np.unique(missing // DAY_MS).size)
        facts["offGridRows"] = int(((times - first) % MINUTE_MS != 0).sum())
    else:
        facts["firstOpen"] = NOT_AVAILABLE
        facts["lastOpen"] = NOT_AVAILABLE
        facts["missingMinutes"] = 0
        facts["missingDays"] = 0
        facts["offGridRows"] = 0
    for name, key in _FRAME_COUNTS:
        facts[key] = int(minutes.attrs.get(name, 0))
    return facts


# ---------------------------------------------------------------------------------------------------------------------
# Item 2: field 9 on the minutes, with XS2's own functions
# ---------------------------------------------------------------------------------------------------------------------


@dataclass
class CoinField9:
    """What XS2's reader and classifier give for the unsealed files of one coin, a minute held by two files kept once
    from the first of them in manifest order."""

    classes: dict[str, int]
    files_read: int
    rows_read: int
    rows_cut: int
    field_count_not_12: int
    duplicates: int
    off_grid: int
    header_expected: int
    header_other: int
    header_none: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "classes": dict(self.classes),
            "duplicates": self.duplicates,
            "fieldCountNot12": self.field_count_not_12,
            "filesRead": self.files_read,
            "headerExpected": self.header_expected,
            "headerNone": self.header_none,
            "headerOther": self.header_other,
            "offGrid": self.off_grid,
            "rowsCut": self.rows_cut,
            "rowsRead": self.rows_read,
        }


def read_field9(pull: pulls.Pull, symbol: str) -> CoinField9:
    """Field 9 counts of one coin. The files are `unsealed_entries` in manifest order, read one by one by
    `xs2_flow_coverage.read_kline_file_counts` (which cuts a row at or after the end of exploration before any field is
    converted). A minute is kept once, from the first file that holds it (`unique_on_grid` keeps the first occurrence),
    and the kept rows go to `xs2_flow_coverage.classify_rows`. `xs2_flow_coverage.read_symbol` is not used, its grid is
    one day.
    """
    parts: list[tuple[np.ndarray, ...]] = []
    rows_read = rows_cut = not_12 = 0
    expected = other = none = 0
    for _period, key in unsealed_entries(pull, symbol):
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
    kept_times, kept_index, duplicates, off_grid = unique_on_grid(columns[0], MINUTE_MS, np.arange(columns[0].size))
    if kept_index is None:
        raise RuntimeError("unique_on_grid returned no extras")
    del kept_times
    classification = xs2_flow_coverage.classify_rows(
        columns[1][kept_index],
        columns[2][kept_index],
        columns[3][kept_index],
        columns[4][kept_index],
        columns[5][kept_index],
    )
    return CoinField9(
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
# Item 3: flow-usable bars
# ---------------------------------------------------------------------------------------------------------------------


def profiles_of(frame: pd.DataFrame, timeframe: str, minutes: pd.DataFrame) -> ab1_profile.Profiles:
    """`ab1_profile.build_profiles` on a cell frame and the coin's minutes."""
    return ab1_profile.build_profiles(
        frame["openTime"].to_numpy(dtype=np.int64),
        frame["high"].to_numpy(dtype=np.float64),
        frame["low"].to_numpy(dtype=np.float64),
        frame["volume"].to_numpy(dtype=np.float64),
        INTERVAL_MS[timeframe],
        minutes,
    )


def minute_window_counts(
    frame: pd.DataFrame, profiles: ab1_profile.Profiles, minutes: pd.DataFrame, step_ms: int
) -> dict[str, Any]:
    """Where the cell bars lie against the coin's minutes, and how near the `range_unequal` bars are to equal.

    `firstOpen` and `lastOpen` are the open times of the first and last cell bar as decimal text of the integer
    (milliseconds), or "n/a" with no bar. `beforeFirstMinute` counts the bars that open before the first minute row
    (every bar when the minutes have no row), `afterLastMinute` those that open after the last minute row (0 with no
    row). `rangeUnequalNear` counts, among the bars whose reason is `range_unequal`, those whose largest minute high and
    smallest minute low are each within `NEAR_REL_TOL` of the bar's high and low, relative to that high and low. The
    minutes of a bar are found as `ab1_profile.build_profiles` finds them (`searchsorted` on `openTime`, from the
    bar's open time up to but not including its open time plus one step). A bar reaches `range_unequal` only with a
    complete window, so the window is never empty there.

    # CHOICE: the brief gives `firstOpen` and `lastOpen` as strings "in the same text form that `minute_facts` uses",
    # but `minute_facts` writes the open time as an integer or "n/a". The decimal text of the integer is used here, so
    # that it reads the same as that integer.
    """
    times = frame["openTime"].to_numpy(dtype=np.int64)
    minute_time = minutes["openTime"].to_numpy(dtype=np.int64)
    if minute_time.size:
        before = int((times < minute_time[0]).sum())
        after = int((times > minute_time[-1]).sum())
    else:
        before = int(times.size)
        after = 0
    near = 0
    candidates = np.flatnonzero(profiles.reason == ab1_profile.REASONS.index("range_unequal"))
    if candidates.size:
        bar_high = frame["high"].to_numpy(dtype=np.float64)
        bar_low = frame["low"].to_numpy(dtype=np.float64)
        minute_high = minutes["high"].to_numpy(dtype=np.float64)
        minute_low = minutes["low"].to_numpy(dtype=np.float64)
        starts = np.searchsorted(minute_time, times[candidates], side="left")
        ends = np.searchsorted(minute_time, times[candidates] + step_ms, side="left")
        for j, s, e in zip(candidates.tolist(), starts.tolist(), ends.tolist(), strict=True):
            high_near = abs(float(minute_high[s:e].max()) - bar_high[j]) <= NEAR_REL_TOL * bar_high[j]
            low_near = abs(float(minute_low[s:e].min()) - bar_low[j]) <= NEAR_REL_TOL * bar_low[j]
            near += int(high_near and low_near)
    return {
        "firstOpen": str(int(times[0])) if times.size else NOT_AVAILABLE,
        "lastOpen": str(int(times[-1])) if times.size else NOT_AVAILABLE,
        "beforeFirstMinute": before,
        "afterLastMinute": after,
        "rangeUnequalNear": near,
    }


def bar_counts(
    coin_bars: t1_bars.CoinBars, profiles: ab1_profile.Profiles, minutes: pd.DataFrame, timeframe: str
) -> dict[str, Any]:
    """Bars, flow-usable bars, bars per reason of `ab1_profile.REASONS`, the loader's own counts, and the five counts
    of `minute_window_counts`."""
    reasons = {name: int((profiles.reason == index).sum()) for index, name in enumerate(ab1_profile.REASONS)}
    return {
        **minute_window_counts(coin_bars.frame, profiles, minutes, INTERVAL_MS[timeframe]),
        "bars": int(profiles.usable.size),
        "usable": int(profiles.usable.sum()),
        "reasons": reasons,
        "overlayPulled": int(coin_bars.overlay.pulled),
        "overlayReplaced": int(coin_bars.overlay.replaced),
        "overlayDiffer": int(coin_bars.overlay.differ),
        "droppedFlat": int(coin_bars.dropped_flat),
        "missingSteps": int(coin_bars.missing_steps),
        "missingDays": int(coin_bars.missing_days),
        "badBars": int(coin_bars.bad_bars),
    }


def signal_bars_of(frame: pd.DataFrame, profiles: ab1_profile.Profiles) -> ab1_signals.SignalBars:
    """What item 4 needs of one coin and timeframe: the bars, the unit of `t1_signals.unit` and the profiles."""
    high = frame["high"].to_numpy(dtype=np.float64)
    low = frame["low"].to_numpy(dtype=np.float64)
    close = frame["close"].to_numpy(dtype=np.float64)
    return ab1_signals.SignalBars(
        open_time=frame["openTime"].to_numpy(dtype=np.int64),
        high=high,
        low=low,
        close=close,
        unit=t1_signals.unit(high, low, close),
        volume=profiles.volume,
        taker=profiles.taker,
        usable=profiles.usable,
    )


# ---------------------------------------------------------------------------------------------------------------------
# Item 4: events and triggers, pooled over the coins, from ab1_signals only
# ---------------------------------------------------------------------------------------------------------------------


def pooled_event_counts(coins: Mapping[str, ab1_signals.SignalBars], step_ms: int, n: int) -> dict[str, Any]:
    """The counts of one timeframe and lookback n, pooled over the coins given.

    `events` are the failed pushes after the unit mask (up plus down), `flowUsable` those on a flow-usable bar. For each
    measure (`abs` reads r, `exh` reads s) `defined` counts the events with the measure defined and `underM` those of
    them with fewer than `ab1_signals.M_REFERENCE` reference values. `triggers` counts, for `fp<n>`, `abs<n>`, `exh<n>`
    and `rt<n>`, the bars with a long or a short trigger in the states that `ab1_signals.entry_states` returns.
    """
    found = {symbol: ab1_signals.events(bars, n) for symbol, bars in coins.items()}
    times = {symbol: bars.open_time for symbol, bars in coins.items()}
    up = sum(int(ev.up.sum()) for ev in found.values())
    down = sum(int(ev.down.sum()) for ev in found.values())
    usable = 0
    for symbol, ev in found.items():
        flag = coins[symbol].usable
        if flag is not None:
            usable += int(((ev.up | ev.down) & flag).sum())
    counts: dict[str, Any] = {"events": up + down, "up": up, "down": down, "flowUsable": usable}
    for measure in FLOW_KINDS:
        flags = ab1_signals.flow_flags(found, times, step_ms, measure)
        n_ref = np.concatenate([flags[symbol].n_ref for symbol in found])
        defined = n_ref >= 0
        counts[measure] = {
            "defined": int(defined.sum()),
            "underM": int((defined & (n_ref < ab1_signals.M_REFERENCE)).sum()),
        }
    triggers: dict[str, int] = {}
    for kind in ENTRY_KINDS:
        states = ab1_signals.entry_states(f"{kind}{n}", coins, step_ms)
        triggers[kind] = sum(int((state.long | state.short).sum()) for state in states.values())
    counts["triggers"] = triggers
    return counts


# ---------------------------------------------------------------------------------------------------------------------
# Inputs, fingerprints and the document
# ---------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Inputs:
    """The three opened pulls and the export folder."""

    pull_1h: pulls.Pull
    pull_1d: pulls.Pull
    pull_1m: pulls.Pull
    export: Path

    def bars_pull(self, timeframe: str) -> pulls.Pull:
        return self.pull_1d if timeframe == "1d" else self.pull_1h

    def named(self) -> tuple[tuple[str, pulls.Pull], ...]:
        return (("um-1h", self.pull_1h), ("um-1d", self.pull_1d), ("um-1m", self.pull_1m))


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
    """Refuse a pull whose manifest lists, for a coin of `SIGNAL_COINS`, a period that starts at or after the end of
    the sandbox's history. `pulls._is_sealed_period` drops only the span from the end of the exploration to that end,
    so a later period would not be dropped by name and a reader would open its file. The message holds no path and no
    period. A symbol outside `SIGNAL_COINS` is not looked at, because Stage 0 reads no file of it."""
    for symbol in SIGNAL_COINS:
        for period, _key in pull.files.get(symbol, ()):
            if pulls._period_start_ms(period) >= HISTORY_END_MS:
                raise RefusedInput(
                    f"{option}: the manifest lists a period at or after the end of the sandbox's history"
                )


def _setup(args: argparse.Namespace) -> Inputs:
    """Every refusal of `count`, before anything is created."""
    out = Path(args.out)
    if out.exists() and not (out.is_dir() and _is_empty_folder(out)):
        raise RefusedInput("--out exists and is not an empty folder")
    inputs = Inputs(
        pull_1h=_open_expected(args.um_1h, PULL_DATASETS["um-1h"], "--um-1h"),
        pull_1d=_open_expected(args.um_1d, PULL_DATASETS["um-1d"], "--um-1d"),
        pull_1m=_open_expected(args.um_1m, PULL_DATASETS["um-1m"], "--um-1m"),
        export=Path(args.export),
    )
    # Before anything is created and before any data file is opened: `open_pull` stats the keys and opens none.
    for option, pull in (("--um-1h", inputs.pull_1h), ("--um-1d", inputs.pull_1d), ("--um-1m", inputs.pull_1m)):
        _refuse_late_periods(pull, option)
    if not (inputs.export / "manifest.json").is_file():
        raise RefusedInput("--export: the folder holds no manifest")
    return inputs


def _sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sums_fingerprint(dataset: str, pull: pulls.Pull) -> str:
    """The sha256 of the pull's `SHA256SUMS` as `runner.fingerprint` takes it for a "sums" dataset, or "absent"."""
    if not (pull.directory / "SHA256SUMS").is_file():
        return ABSENT
    return runner.fingerprint([{"id": dataset, "path": str(pull.directory), "kind": "sums"}])[0]["sha256"]


def fingerprints(inputs: Inputs) -> dict[str, dict[str, str]]:
    """The sha256 of each pull's manifest file and of `SHA256SUMS`, and the export's manifest file and dataset hash.

    # CHOICE: the pulls are fingerprinted as T1's study does (`runner.fingerprint`, kind "sums", the hash of
    # `SHA256SUMS`) and, because the brief names "the manifest file", also by the hash of `manifest.jsonl`. The export
    # is fingerprinted by `runner.fingerprint`, kind "export" (every file checked against its manifest, then the
    # `datasetHash`), and also by the hash of `manifest.json`. A pull without a `SHA256SUMS` file reads "absent".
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


def _sum_dicts(items: Sequence[Mapping[str, int]]) -> dict[str, int]:
    total: Counter[str] = Counter()
    for item in items:
        total.update(item)
    return dict(total)


def _pooled_bars(per_coin: Mapping[str, Mapping[str, Any]], timeframe: str) -> dict[str, Any]:
    rows = [entry["bars"][timeframe] for entry in per_coin.values()]
    return {
        "bars": sum(row["bars"] for row in rows),
        "usable": sum(row["usable"] for row in rows),
        "reasons": _sum_dicts([row["reasons"] for row in rows]),
        "beforeFirstMinute": sum(row["beforeFirstMinute"] for row in rows),
        "afterLastMinute": sum(row["afterLastMinute"] for row in rows),
        "rangeUnequalNear": sum(row["rangeUnequalNear"] for row in rows),
    }


def _pooled_field9(per_coin: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    rows = [entry["field9"] for entry in per_coin.values()]
    classes = _sum_dicts([row["classes"] for row in rows])
    classes["duplicates"] = sum(row["duplicates"] for row in rows)
    classes["offGrid"] = sum(row["offGrid"] for row in rows)
    bar_rows = classes["barRows"]
    not_confirming = classes["field10NotConfirming"]
    return {
        "barRows": bar_rows,
        "classes": classes,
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
        "notConfirming": not_confirming,
    }


def count_all(args: argparse.Namespace, inputs: Inputs, log: _Log) -> dict[str, Any]:
    """Run items 1 to 4 and return the document of `stage0.json`. Raises `StepFailed`."""
    with _step(log, "fingerprints"):
        prints = fingerprints(inputs)
    per_coin: dict[str, dict[str, Any]] = {}
    signal_bars: dict[str, dict[str, ab1_signals.SignalBars]] = {tf: {} for tf in t1_bars.TIMEFRAMES}
    coins = tuple(SIGNAL_COINS)
    for symbol in coins:
        entry: dict[str, Any] = {"bars": {}}
        with _step(log, "minutes", symbol):
            minutes = load_minutes(inputs.pull_1m, symbol)
            entry["minutes"] = minute_facts(minutes, in_pull=symbol in inputs.pull_1m.files)
        with _step(log, "pull-files", symbol):
            entry["pullFiles"] = {name: pull_counts(pull, symbol) for name, pull in inputs.named()}
        with _step(log, "field9", symbol):
            entry["field9"] = read_field9(inputs.pull_1m, symbol).as_dict()
        for timeframe in t1_bars.TIMEFRAMES:
            with _step(log, f"bars-{timeframe}", symbol):
                coin_bars = t1_bars.load_coin_bars(inputs.bars_pull(timeframe), inputs.export, symbol, timeframe)
            with _step(log, f"profiles-{timeframe}", symbol):
                profiles = profiles_of(coin_bars.frame, timeframe, minutes)
                entry["bars"][timeframe] = bar_counts(coin_bars, profiles, minutes, timeframe)
                signal_bars[timeframe][symbol] = signal_bars_of(coin_bars.frame, profiles)
        per_coin[symbol] = entry
        # The minutes of this coin are released before the next coin is read.
        del minutes
    events: dict[str, dict[str, Any]] = {}
    for timeframe in t1_bars.TIMEFRAMES:
        events[timeframe] = {}
        for n in ab1_signals.LOOKBACKS:
            with _step(log, f"events-{timeframe}-{n}"):
                events[timeframe][str(n)] = pooled_event_counts(signal_bars[timeframe], INTERVAL_MS[timeframe], n)
    with _step(log, "pooling"):
        document = {
            "arguments": {
                "export": str(args.export),
                "um1d": str(args.um_1d),
                "um1h": str(args.um_1h),
                "um1m": str(args.um_1m),
            },
            "barsPooled": {tf: _pooled_bars(per_coin, tf) for tf in t1_bars.TIMEFRAMES},
            "coins": list(coins),
            "events": events,
            "field9": _pooled_field9(per_coin),
            "fingerprints": prints,
            "lookbacks": [int(n) for n in ab1_signals.LOOKBACKS],
            "marking": MARKING,
            "perCoin": per_coin,
            "referenceMin": int(ab1_signals.M_REFERENCE),
            "schema": SCHEMA,
            "timeframes": list(t1_bars.TIMEFRAMES),
        }
    return document


# ---------------------------------------------------------------------------------------------------------------------
# Output text
# ---------------------------------------------------------------------------------------------------------------------


def _utc(open_time: Any) -> str:
    if not isinstance(open_time, int):
        return NOT_AVAILABLE
    return (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=open_time)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_text(open_time_text: str) -> str:
    """`_utc` of an open time kept as decimal text, or "n/a"."""
    return _utc(int(open_time_text)) if open_time_text != NOT_AVAILABLE else NOT_AVAILABLE


def _md_table(header: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "| :--- | " + " | ".join(["---:"] * (len(header) - 1)) + " |"]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return lines


def render_markdown(doc: Mapping[str, Any]) -> str:
    """The counts of the document as tables. The first line is the marking."""
    coins = doc["coins"]
    per_coin = doc["perCoin"]
    reasons = list(ab1_profile.REASONS)
    lines = [MARKING, "", f"# AB1 Stage 0 counts (schema {SCHEMA})", ""]
    lines += ["Counts, open times, coin names and hashes only. No price, volume, return or ratio of data values.", ""]
    lines += ["## Fingerprints", ""]
    prints = doc["fingerprints"]
    lines += _md_table(
        ["input", "manifest sha256", "second hash"],
        [
            [name, prints[name]["manifestSha256"], prints[name].get("sumsSha256", prints[name].get("datasetHash"))]
            for name in prints
        ],
    )
    lines += ["", "## Minutes of the um-1m pull", ""]
    header = [
        "coin",
        "in pull",
        "rows",
        "first open (UTC)",
        "last open (UTC)",
        "missing minutes",
        "days with a missing minute",
        "rows off the grid",
        "sealed files",
        "sealed rows",
        "after-end rows",
        "duplicate rows",
        "conflicts",
    ]
    rows = []
    for symbol in coins:
        m = per_coin[symbol]["minutes"]
        rows.append(
            [
                symbol,
                m["inPull"],
                m["rows"],
                _utc(m["firstOpen"]),
                _utc(m["lastOpen"]),
                m["missingMinutes"],
                m["missingDays"],
                m["offGridRows"],
                m["sealedFiles"],
                m["sealedRows"],
                m["afterEndRows"],
                m["duplicateRows"],
                m["conflicts"],
            ]
        )
    lines += _md_table(header, rows)
    lines += ["", "## Files of each pull, from the manifest", ""]
    rows = []
    for symbol in coins:
        for name, counts in per_coin[symbol]["pullFiles"].items():
            rows.append(
                [
                    symbol,
                    name,
                    counts["entries"],
                    counts["distinctKeys"],
                    counts["distinctPeriods"],
                    counts["droppedSealed"],
                ]
            )
    lines += _md_table(["coin", "pull", "entries", "distinct keys", "distinct periods", "dropped as sealed"], rows)
    field9 = doc["field9"]
    lines += ["", "## Field 9 on the minutes", ""]
    lines += [f"Field 9 confirmed: {'yes' if field9['field9Confirmed'] else 'no'}", ""]
    lines += _md_table(
        ["class", "rows, ten coins pooled"], [[name, value] for name, value in sorted(field9["classes"].items())]
    )
    lines += [""]
    lines += _md_table(["name line", "files"], [[name, value] for name, value in sorted(field9["headers"].items())])
    lines += [""]
    lines += _md_table(["files and rows", "count"], [[name, value] for name, value in sorted(field9["files"].items())])
    lines += ["", "## Flow-usable bars, ten coins pooled", ""]
    rows = []
    for timeframe in doc["timeframes"]:
        pooled = doc["barsPooled"][timeframe]
        rows.append(
            [
                timeframe,
                pooled["bars"],
                pooled["usable"],
                *(pooled["reasons"][name] for name in reasons),
                pooled["beforeFirstMinute"],
                pooled["afterLastMinute"],
                pooled["rangeUnequalNear"],
            ]
        )
    lines += _md_table(
        ["timeframe", "bars", "usable", *reasons, "before first minute", "after last minute", "range unequal near"],
        rows,
    )
    lines += ["", "## Flow-usable bars, per coin", ""]
    rows = []
    for symbol in coins:
        for timeframe in doc["timeframes"]:
            b = per_coin[symbol]["bars"][timeframe]
            rows.append(
                [
                    symbol,
                    timeframe,
                    b["bars"],
                    b["usable"],
                    *(b["reasons"][name] for name in reasons),
                    b["overlayReplaced"],
                    b["overlayDiffer"],
                    b["droppedFlat"],
                    b["missingSteps"],
                    b["missingDays"],
                    b["badBars"],
                    _utc_text(b["firstOpen"]),
                    _utc_text(b["lastOpen"]),
                    b["beforeFirstMinute"],
                    b["afterLastMinute"],
                    b["rangeUnequalNear"],
                ]
            )
    lines += _md_table(
        [
            "coin",
            "timeframe",
            "bars",
            "usable",
            *reasons,
            "overlay replaced",
            "overlay differ",
            "dropped flat",
            "missing steps",
            "missing days",
            "bad bars",
            "first bar open (UTC)",
            "last bar open (UTC)",
            "before first minute",
            "after last minute",
            "range unequal near",
        ],
        rows,
    )
    lines += ["", f"## Events and triggers, ten coins pooled (reference minimum M = {doc['referenceMin']})", ""]
    rows = []
    for timeframe in doc["timeframes"]:
        for n in doc["lookbacks"]:
            e = doc["events"][timeframe][str(n)]
            rows.append(
                [
                    timeframe,
                    n,
                    e["events"],
                    e["up"],
                    e["down"],
                    e["flowUsable"],
                    e["abs"]["defined"],
                    e["abs"]["underM"],
                    e["exh"]["defined"],
                    e["exh"]["underM"],
                    *(e["triggers"][kind] for kind in ENTRY_KINDS),
                ]
            )
    lines += _md_table(
        [
            "timeframe",
            "n",
            "events",
            "up",
            "down",
            "flow-usable",
            "abs defined",
            "abs under M",
            "exh defined",
            "exh under M",
            *(f"{kind} triggers" for kind in ENTRY_KINDS),
        ],
        rows,
    )
    return "\n".join(lines) + "\n"


def _write_new(path: Path, data: bytes, mode: int) -> str:
    with path.open("xb") as handle:
        handle.write(data)
    os.chmod(path, mode)
    return hashlib.sha256(data).hexdigest()


def _json_text(document: Mapping[str, Any]) -> str:
    return json.dumps(document, sort_keys=True, indent=1, allow_nan=False) + "\n"


# ---------------------------------------------------------------------------------------------------------------------
# The command `count`
# ---------------------------------------------------------------------------------------------------------------------


def run_count(args: argparse.Namespace) -> int:
    try:
        inputs = _setup(args)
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
        document = count_all(args, inputs, log)
        with _step(log, "write"):
            json_data = _json_text(document).encode("utf-8")
            markdown_data = render_markdown(document).encode("utf-8")
    except StepFailed as failure:
        line = f"failed: step {failure.step} coin {failure.coin or 'none'} ({failure.kind} at {failure.where})"
        log.lines.append(line)
        print(line, file=sys.stderr)
        try:
            _write_new(out / "stage0.log", ("\n".join(log.lines) + "\n").encode("utf-8"), 0o444)
        except OSError:
            pass
        return 2
    try:
        json_hash = _write_new(out / "stage0.json", json_data, 0o444)
        markdown_hash = _write_new(out / "stage0.md", markdown_data, 0o444)
        log.add("done")
        log_hash = _write_new(out / "stage0.log", ("\n".join(log.lines) + "\n").encode("utf-8"), 0o444)
        hashes = [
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
    """Refuse a document that is not as `count` writes it: the schema name, the key set of the top level, of `field9`
    and of every cell of `events`, and every count a whole number. The parts that `rule` does not read (`perCoin`,
    `fingerprints`, `arguments`, `barsPooled`, `coins`) need only be of their kind.

    # CHOICE: only the parts that `rule` reads are checked key by key. A document written by `count` always passes.
    """
    top = _keys(document, TOP_KEYS, "the file")
    if top["schema"] != SCHEMA:
        raise RefusedInput("stage0.json: the schema name is not ab1-stage0-1")
    if top["marking"] != MARKING:
        raise RefusedInput("stage0.json: the marking is not the sandbox marking")
    for name in ("arguments", "barsPooled", "fingerprints", "perCoin"):
        if not isinstance(top[name], dict):
            raise RefusedInput(f"stage0.json: {name} is not an object")
    if not isinstance(top["coins"], list):
        raise RefusedInput("stage0.json: coins is not a list")
    _count(top["referenceMin"], "referenceMin")
    timeframes, lookbacks = top["timeframes"], top["lookbacks"]
    if not isinstance(timeframes, list) or not timeframes or not all(isinstance(tf, str) for tf in timeframes):
        raise RefusedInput("stage0.json: timeframes is not a list of names")
    if not isinstance(lookbacks, list) or not lookbacks:
        raise RefusedInput("stage0.json: lookbacks is not a list of whole numbers")
    for n in lookbacks:
        if _count(n, "a lookback") < 1:
            raise RefusedInput("stage0.json: a lookback is below 1")
    field9 = _keys(top["field9"], FIELD9_KEYS, "field9")
    if not isinstance(field9["field9Confirmed"], bool):
        raise RefusedInput("stage0.json: field9Confirmed is not true or false")
    _count(field9["barRows"], "field9 barRows")
    _count(field9["notConfirming"], "field9 notConfirming")
    events = _keys(top["events"], frozenset(timeframes), "events")
    for timeframe in timeframes:
        by_n = _keys(events[timeframe], frozenset(str(n) for n in lookbacks), f"events of {timeframe}")
        for n in lookbacks:
            cell = _keys(by_n[str(n)], EVENT_KEYS, f"events of {timeframe} and {n}")
            for name in ("events", "up", "down", "flowUsable"):
                _count(cell[name], name)
            if cell["flowUsable"] > cell["events"]:
                raise RefusedInput("stage0.json: more flow-usable events than events")
            for measure in FLOW_KINDS:
                inner = _keys(cell[measure], MEASURE_KEYS, f"{measure} of {timeframe} and {n}")
                for name in MEASURE_KEYS:
                    _count(inner[name], f"{measure} {name}")
            triggers = _keys(cell["triggers"], frozenset(ENTRY_KINDS), f"triggers of {timeframe} and {n}")
            for kind in ENTRY_KINDS:
                _count(triggers[kind], f"{kind} triggers")


def decide(document: Mapping[str, Any]) -> dict[str, Any]:
    """The three rules of the study brief, in order, in integers, on a validated document.

    1. Field 9: not confirmed removes `abs` and `exh` at every timeframe.
    2. Flow-usable floor, per timeframe and n, E events and U flow-usable events: `2 * U < E` (and E = 0) removes
       `abs<n>` and `exh<n>` at that timeframe, else `10 * U < 9 * E` keeps them and flags the pair.
    3. Sparse entries, among those still in: fewer than 100 triggers removes the entry at that timeframe.

    # CHOICE: E = 0 removes the pair by the words of the brief ("and also when E is 0"), although `2 * U < E` is false
    # at E = 0. The flag of rule 2 is reported even for an entry that rule 3 removes afterwards.
    """
    confirmed = bool(document["field9"]["field9Confirmed"])
    entries: dict[str, dict[str, Any]] = {}
    pairs_in = 0
    baselines = 0
    for timeframe in document["timeframes"]:
        entries[timeframe] = {}
        any_in = False
        for kind in ENTRY_KINDS:
            for n in document["lookbacks"]:
                cell = document["events"][timeframe][str(n)]
                e, u, t = cell["events"], cell["flowUsable"], cell["triggers"][kind]
                status, reason, flag = "in", "", False
                if kind in FLOW_KINDS:
                    if not confirmed:
                        status, reason = "out", REASON_FIELD9
                    elif e == 0 or 100 * u < FLOOR_STOP_PERCENT * e:
                        status, reason = "out", REASON_FLOOR
                    elif 100 * u < FLOOR_FLAG_PERCENT * e:
                        flag = True
                if status == "in" and t < MIN_TRIGGERS:
                    status, reason = "out", REASON_SPARSE
                if status == "in":
                    pairs_in += 1
                    any_in = True
                entries[timeframe][f"{kind}{n}"] = {
                    "counts": {"events": e, "flowUsable": u, "triggers": t},
                    "flag": flag,
                    "reason": reason,
                    "status": status,
                }
        baselines += 1 if any_in else 0
    cells = pairs_in * EXITS_PER_ENTRY
    lines = cells * LINES_PER_CELL
    return {
        "entries": entries,
        "field9Confirmed": confirmed,
        "lookbacks": list(document["lookbacks"]),
        "marking": MARKING,
        "schema": VERDICT_SCHEMA,
        "timeframes": list(document["timeframes"]),
        "totals": {
            "baselines": baselines,
            "cells": cells,
            "charged": lines + baselines,
            "pairsIn": pairs_in,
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
    parser = argparse.ArgumentParser(prog="python -m sandbox.checks.ab1_stage0")
    commands = parser.add_subparsers(dest="command", required=True)
    count = commands.add_parser("count", help="count the 1m pull, the flow-usable bars and the triggers")
    count.add_argument("--um-1h", required=True, help="a folder that holds the um-1h pull")
    count.add_argument("--um-1d", required=True, help="a folder that holds the um-1d pull")
    count.add_argument("--um-1m", required=True, help="a folder that holds the um-1m pull")
    count.add_argument("--export", required=True, help="the export folder (pre-2025 copy of research-p3c)")
    count.add_argument("--out", required=True, help="a folder that does not exist or is empty")
    rule = commands.add_parser("rule", help="apply the three rules of the study brief to the output of count")
    rule.add_argument("--stage0", required=True, help="the --out folder of count")
    rule.add_argument("--out", required=True, help="the verdict file to write, refused if it exists")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return run_count(args) if args.command == "count" else run_rule(args)


if __name__ == "__main__":
    raise SystemExit(main())
