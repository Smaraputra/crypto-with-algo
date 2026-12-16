"""PZ1 readings count: the return-free count of the account ratio readings and of the bar and funding pulls.

SANDBOX, exploration, no claim.

    python -m sandbox.checks.pz1_readings --um-metrics DIR --um-1h DIR --um-funding DIR --out DIR

For each of the ten signal coins the command loads the 5-minute metrics rows through
`studies.c1m_carry_positioning.read_metrics_frames` and counts, on the 4h grid of `sandbox.pz1_reading`, the rows, the
rows with a usable value and the bars with and without a reading. It also counts the hourly perp bars and the funding
settlements of the study's span from the time column alone, so that the lead can read whether the bar and funding pulls
reach back to the first bar. It computes no return, no price figure, no z, no score and no rank, charges no ledger line
and is not a trial. Build brief 58a and the study brief PZ1 govern.

Value discipline. Nothing printed or written holds a value of the ratio, a price, a rate or a ratio of data values. Only
counts, times, coin names and hashes are written, and no number in `pz1-readings.json` is a float. The counts go to
files: the success message names the files and their hashes and prints no count. A failure line names the step, the
coin, the class of the exception and code locations (file base names and line numbers), never a value, a message or a
path of a data file.

The seal. A file of a pull whose period is 2025-01 or later is never passed to anything that opens it: the three
readers of `sandbox.pulls` leave such a file unopened and cut rows row by row, and every metrics row is read through the
reader named above, which also leaves the locked files unopened. A period of one of the ten coins that starts at or
after the end of the sandbox's history refuses the run before any file is opened. The module lists no folder and holds
no folder name of a pull: a pull is identified by the dataset of its plan.
"""

from __future__ import annotations

import argparse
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
from pathlib import Path
from time import monotonic
from typing import Any

import numpy as np
import pandas as pd

from sandbox import EXPLORE_END_MS, HISTORY_END_MS, bars, pulls, pz1_reading, runner
from sandbox.studies import c1m_carry_positioning, dr1_depth_rank

SCHEMA = "pz1-readings-1"
MARKING = "SANDBOX, exploration, no claim"
OUTPUT_NAMES = ("pz1-readings.json", "pz1-readings.md", "pz1-readings.log")
NONE_TEXT = "none"
ABSENT = "absent"

# The ten coins of the study, in the order of DR1 and DR2. A test patches this name to two coins.
COINS = dr1_depth_rank.COINS

HOUR_MS = bars.INTERVAL_MS["1h"]
FIRST_MONTH_MS = 31 * bars.DAY_MS
MAX_KEYS = frozenset({"longestRunWithoutReading", "maxStepMsInSpan"})
BAR_TIME_KEYS = ("firstBarWithReading", "lastBarWithReading")
BLOCKS = (
    ("metrics", "Metrics rows and readings on the 4h grid"),
    ("hours", "Hourly perp bars of the pull"),
    ("funding", "Funding settlements of the pull"),
)

_METRICS_ATTRS = (
    ("sealed_rows", "sealedRows"),
    ("sealed_files", "sealedFiles"),
    ("after_end_rows", "afterEndRows"),
    ("duplicate_rows", "duplicateRows"),
)
_HOURS_ATTRS = (
    ("sealed_files", "sealedFiles"),
    ("sealed_rows", "sealedRows"),
    ("after_end_rows", "afterEndRows"),
    ("duplicate_rows", "duplicateRows"),
    ("conflicts", "conflicts"),
    ("dropped_rows", "droppedRows"),
)
_FUNDING_ATTRS = (
    ("sealed_files", "sealedFiles"),
    ("sealed_rows", "sealedRows"),
    ("after_end_rows", "afterEndRows"),
    ("duplicate_rows", "duplicateRows"),
    ("dropped_rows", "droppedRows"),
)


class SealedRowFound(Exception):
    """A frame holds a row at or after the end of exploration. Raised with no message, so that it can leak no value."""


# ---------------------------------------------------------------------------------------------------------------------
# Helpers copied from `sandbox.checks.ab1_stage0`
# ---------------------------------------------------------------------------------------------------------------------

# CHOICE: the private helpers below are copies of those of `sandbox/checks/ab1_stage0.py` (`RefusedInput`, `StepFailed`,
# `_peak_mb`, `_Log`, `_code_locations`, `_step`, `_open_expected`, `_is_empty_folder`, `_refuse_late_periods`,
# `_sha256_of`, `_sums_fingerprint`, `_utc`, `_md_table`, `_write_new`, `_json_text`), as build brief 58a asks, and that
# module is not imported. Two changes, both from the brief: `_utc` returns the text "none" for a missing time and is
# given a Python int, and every log line holds the UTC stamp, the seconds since the start of the run and the peak MB.
# The log line reads `<stamp> seconds <whole seconds> peak <MB> MB step <step>[ coin <symbol>]`. `_refuse_late_periods`
# looks at the check's coin tuple `COINS`, read at call time, and not at `SIGNAL_COINS`.


class RefusedInput(Exception):
    """A usage or input error found before any file is read. Its message quotes no value and no path."""


class StepFailed(Exception):
    """A step that failed. Carries the step, the coin, the class name of the cause and the code locations where it was
    raised (file base names and line numbers), never a message, an argument or a value."""

    def __init__(self, step: str, coin: str, kind: str, where: str) -> None:
        super().__init__(f"{step} {coin} {kind} {where}")
        self.step = step
        self.coin = coin
        self.kind = kind
        self.where = where


def _peak_mb() -> int:
    """The peak resident memory of this process so far, in whole MB (Linux reports kilobytes, macOS bytes)."""
    scale = 1.0 / (1024.0 * 1024.0) if sys.platform == "darwin" else 1.0 / 1024.0
    return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale)


class _Log:
    """The lines of `pz1-readings.log`: one line per step with a UTC time, the seconds since the start and the peak."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self._start = monotonic()

    def add(self, step: str, coin: str = "") -> None:
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        seconds = int(monotonic() - self._start)
        where = f" coin {coin}" if coin else ""
        self.lines.append(f"{stamp} seconds {seconds} peak {_peak_mb()} MB step {step}{where}")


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
    """Refuse a pull whose manifest lists, for a coin of `COINS`, a period that starts at or after the end of the
    sandbox's history. A period that lies wholly from the end of exploration to that end is dropped by name by the
    readers, so a later period would not be dropped and a reader would open its file. The message holds no path and no
    period. A symbol outside `COINS` is not looked at, because this command reads no file of it."""
    for symbol in COINS:
        for period, _key in pull.files.get(symbol, ()):
            if pulls._period_start_ms(period) >= HISTORY_END_MS:
                raise RefusedInput(
                    f"{option}: the manifest lists a period at or after the end of the sandbox's history"
                )


def _sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sums_fingerprint(dataset: str, pull: pulls.Pull) -> str:
    """The sha256 of the pull's `SHA256SUMS` as `runner.fingerprint` takes it for a "sums" dataset, or "absent"."""
    if not (pull.directory / "SHA256SUMS").is_file():
        return ABSENT
    return runner.fingerprint([{"id": dataset, "path": str(pull.directory), "kind": "sums"}])[0]["sha256"]


def _utc(open_time: int | None) -> str:
    """UTC text of a time in ms given as a Python int, or "none" for anything else (a missing time)."""
    if not isinstance(open_time, int):
        return NONE_TEXT
    return (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=open_time)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _md_table(header: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "| :--- | " + " | ".join(["---:"] * (len(header) - 1)) + " |"]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return lines


def _write_new(path: Path, data: bytes, mode: int) -> str:
    with path.open("xb") as handle:
        handle.write(data)
    os.chmod(path, mode)
    return hashlib.sha256(data).hexdigest()


def _json_text(document: Mapping[str, Any]) -> str:
    return json.dumps(document, sort_keys=True, indent=1, allow_nan=False) + "\n"


# ---------------------------------------------------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Inputs:
    """The three opened pulls."""

    metrics: pulls.Pull
    hours: pulls.Pull
    funding: pulls.Pull

    def named(self) -> tuple[tuple[str, pulls.Pull], ...]:
        return (("um-metrics", self.metrics), ("um-1h", self.hours), ("um-funding", self.funding))


def _setup(args: argparse.Namespace, log: _Log) -> Inputs:
    """Every refusal, before anything is created. The log gets one line after the metrics pull is opened (its manifest
    lists about 595,000 files), so that its time and peak memory are on record."""
    out = Path(args.out)
    if out.exists() and not (out.is_dir() and _is_empty_folder(out)):
        raise RefusedInput("--out exists and is not an empty folder")
    metrics = _open_expected(args.um_metrics, "um-metrics", "--um-metrics")
    log.add("open-metrics")
    hours = _open_expected(args.um_1h, "um-1h", "--um-1h")
    funding = _open_expected(args.um_funding, "um-funding", "--um-funding")
    # Before anything is created and before any data file is opened: `open_pull` stats the keys and opens none.
    for option, pull in (("--um-metrics", metrics), ("--um-1h", hours), ("--um-funding", funding)):
        _refuse_late_periods(pull, option)
    return Inputs(metrics=metrics, hours=hours, funding=funding)


def fingerprints(inputs: Inputs) -> dict[str, dict[str, str]]:
    """The sha256 of each pull's manifest file and of its `SHA256SUMS` (which lists the files, none is opened)."""
    return {
        dataset: {
            "manifestSha256": _sha256_of(pull.directory / "manifest.jsonl"),
            "sumsSha256": _sums_fingerprint(dataset, pull),
        }
        for dataset, pull in inputs.named()
    }


# ---------------------------------------------------------------------------------------------------------------------
# The three blocks of one coin
# ---------------------------------------------------------------------------------------------------------------------


def _attr_counts(frame: pd.DataFrame, pairs: Sequence[tuple[str, str]]) -> dict[str, int]:
    """The counts that `sandbox.pulls` sets on a frame, under the names of the output."""
    return {key: int(frame.attrs.get(name, 0)) for name, key in pairs}


def _first_last(times: np.ndarray) -> tuple[str, str]:
    """UTC text of the first and the last time of a sorted array, "none" for both when it is empty."""
    if times.size == 0:
        return NONE_TEXT, NONE_TEXT
    return _utc(int(times[0])), _utc(int(times[-1]))


def metrics_block(frame: pd.DataFrame, opens: np.ndarray, column: str = pz1_reading.COLUMNS[0]) -> dict[str, Any]:
    """Rows, first and last time, the loader's counts and the keys of `pz1_reading.frame_counts` of one coin's metrics
    frame. The frame is read through `read_metrics_frames`, which cuts every row at or after the end of exploration, and
    a row at or after it fails the step all the same. `firstBarWithReading` and `lastBarWithReading` are written as the
    UTC open time of that bar, or "none". The ratio column counted is `column`, PZ1's by default (build brief 59a)."""
    times = frame["time"].to_numpy(dtype=np.int64)
    if times.size and int(times.max()) >= EXPLORE_END_MS:
        raise SealedRowFound
    first, last = _first_last(times)
    block: dict[str, Any] = {"rows": int(times.size), "firstTime": first, "lastTime": last}
    block.update(_attr_counts(frame, _METRICS_ATTRS))
    counts = pz1_reading.frame_counts(frame, opens, pz1_reading.LENGTH_MS, column=column)
    for key, value in counts.items():
        block[key] = _utc(int(opens[value]) if value >= 0 else None) if key in BAR_TIME_KEYS else value
    return block


def hours_block(frame: pd.DataFrame) -> dict[str, Any]:
    """Counts of the hourly bars of one coin from the open times alone (no price is read).

    `inSpan` counts the opens with `FIRST_OPEN_MS <= open` and `open + 1h <= END_MS`, `missingInSpan` the hours of the
    span less the opens of `inSpan` that lie on the hour grid, `offGridInSpan` the opens of `inSpan` that are not a
    whole multiple of one hour, and `firstMonth` the opens from the first open of the span up to 31 days later, not
    cut at the end of the span.
    """
    first_open = pz1_reading.FIRST_OPEN_MS
    end = pz1_reading.END_MS
    opens = frame["openTime"].to_numpy(dtype=np.int64)
    in_span = opens[(opens >= first_open) & (opens + HOUR_MS <= end)]
    on_grid = int((in_span % HOUR_MS == 0).sum())
    first, last = _first_last(opens)
    block: dict[str, Any] = {
        "rows": int(opens.size),
        "firstOpen": first,
        "lastOpen": last,
        "inSpan": int(in_span.size),
        "missingInSpan": int((end - first_open) // HOUR_MS - on_grid),
        "offGridInSpan": int(in_span.size - on_grid),
        "firstMonth": int(((opens >= first_open) & (opens < first_open + FIRST_MONTH_MS)).sum()),
    }
    block.update(_attr_counts(frame, _HOURS_ATTRS))
    return block


def funding_block(frame: pd.DataFrame) -> dict[str, Any]:
    """Counts of the funding settlements of one coin from the time column alone (no rate is read).

    A settlement lies in the span when its settlement hour (`sandbox.bars.funding_settlement_hour`, the time rounded to
    the hour, half hours up) is from the first open to the end of the span, both included. `firstMonth` counts the
    settlement hours from the first open up to 31 days later, not cut at the end. `maxStepMsInSpan` is the largest
    difference of two successive settlement hours in the span, 0 with fewer than two.
    """
    first_open = pz1_reading.FIRST_OPEN_MS
    end = pz1_reading.END_MS
    times = frame["time"].to_numpy(dtype=np.int64)
    hours = np.fromiter((bars.funding_settlement_hour(int(t)) for t in times), dtype=np.int64, count=times.size)
    in_span = hours[(hours >= first_open) & (hours <= end)]
    first, last = _first_last(times)
    block: dict[str, Any] = {
        "rows": int(times.size),
        "firstTime": first,
        "lastTime": last,
        "inSpan": int(in_span.size),
        "firstMonth": int(((hours >= first_open) & (hours < first_open + FIRST_MONTH_MS)).sum()),
        "maxStepMsInSpan": int(np.diff(in_span).max()) if in_span.size >= 2 else 0,
    }
    block.update(_attr_counts(frame, _FUNDING_ATTRS))
    return block


def _metrics_of(
    frames: Mapping[str, pd.DataFrame], symbol: str, opens: np.ndarray, column: str = pz1_reading.COLUMNS[0]
) -> dict[str, Any]:
    """One coin's metrics block. The frame is taken once and goes out of scope here, so one coin's rows are in memory at
    a time."""
    return metrics_block(frames[symbol], opens, column)


def _hours_of(pull: pulls.Pull, symbol: str) -> dict[str, Any]:
    return hours_block(pulls.load_bars(pull, symbol))


def _funding_of(pull: pulls.Pull, symbol: str) -> dict[str, Any]:
    return funding_block(pulls.load_funding(pull, symbol))


def count_all(inputs: Inputs, log: _Log, column: str = pz1_reading.COLUMNS[0]) -> dict[str, Any]:
    """The document of `pz1-readings.json`. Raises `StepFailed`.

    With the default column the document is what it was before build brief 59a. With the other column it holds one more
    top-level key, `column`.
    """
    with _step(log, "fingerprints"):
        prints = fingerprints(inputs)
    with _step(log, "grid"):
        opens = pz1_reading.grid()
        span = {
            "bars": int(opens.size),
            "firstOpen": _utc(int(opens[0])),
            "lastClose": _utc(int(opens[-1]) + pz1_reading.LENGTH_MS),
            "lengthMs": int(pz1_reading.LENGTH_MS),
        }
    with _step(log, "metrics-frames"):
        frames, removed = c1m_carry_positioning.read_metrics_frames(inputs.metrics)
    coins = tuple(COINS)
    per_coin: dict[str, dict[str, Any]] = {}
    for symbol in coins:
        entry: dict[str, Any] = {}
        with _step(log, "metrics", symbol):
            entry["metrics"] = _metrics_of(frames, symbol, opens, column)
        with _step(log, "hours", symbol):
            entry["hours"] = _hours_of(inputs.hours, symbol)
        with _step(log, "funding", symbol):
            entry["funding"] = _funding_of(inputs.funding, symbol)
        per_coin[symbol] = entry
    with _step(log, "pooling"):
        document: dict[str, Any] = {
            "coins": list(coins),
            "lockedEntriesRemoved": int(removed),
            "marking": MARKING,
            "perCoin": per_coin,
            "pulls": prints,
            "schema": SCHEMA,
            "sources": {
                "checks/pz1_readings.py": _sha256_of(Path(__file__)),
                "pz1_reading.py": _sha256_of(Path(pz1_reading.__file__)),
            },
            "span": span,
        }
        if column != pz1_reading.COLUMNS[0]:
            document["column"] = column
    return document


# ---------------------------------------------------------------------------------------------------------------------
# Output text
# ---------------------------------------------------------------------------------------------------------------------


def _pooled_row(rows: Sequence[Mapping[str, Any]]) -> list[Any]:
    """The pooled row of a block: the counts summed, the largest value for `MAX_KEYS`, the time columns empty."""
    pooled: list[Any] = ["pooled"]
    for key in rows[0]:
        values = [row[key] for row in rows]
        if isinstance(values[0], str):
            pooled.append("")
        elif key in MAX_KEYS:
            pooled.append(max(values))
        else:
            pooled.append(sum(values))
    return pooled


def render_markdown(doc: Mapping[str, Any]) -> str:
    """The counts of the document as tables, one per block with a row per coin and a pooled row. The first line is the
    marking."""
    coins = doc["coins"]
    per_coin = doc["perCoin"]
    span = doc["span"]
    lines = [MARKING, "", f"# PZ1 readings counts (schema {SCHEMA})", ""]
    lines += ["Counts, times, coin names and hashes only. No value of the ratio, no price and no rate.", ""]
    lines += [
        f"Span: from {span['firstOpen']} to {span['lastClose']}, {span['bars']} bars of {span['lengthMs']} ms.",
        f"Locked metrics entries removed from the file list: {doc['lockedEntriesRemoved']}.",
    ]
    if "column" in doc:
        lines.append(f"Ratio column: {doc['column']}.")
    lines += ["", "## Fingerprints", ""]
    prints = doc["pulls"]
    lines += _md_table(
        ["pull", "manifest sha256", "SHA256SUMS sha256"],
        [[name, prints[name]["manifestSha256"], prints[name]["sumsSha256"]] for name in prints],
    )
    for name, title in BLOCKS:
        blocks = [per_coin[symbol][name] for symbol in coins]
        lines += ["", f"## {title}", ""]
        rows = [[symbol, *per_coin[symbol][name].values()] for symbol in coins]
        rows.append(_pooled_row(blocks))
        lines += _md_table(["coin", *blocks[0]], rows)
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------------------------------------------------


def run_count(args: argparse.Namespace) -> int:
    log = _Log()
    try:
        inputs = _setup(args, log)
    except RefusedInput as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2
    out = Path(args.out)
    try:
        if not out.exists():
            out.mkdir(parents=True, mode=0o700)
        os.chmod(out, 0o700)
    except OSError as exc:
        print(f"bad input: --out cannot be created ({type(exc).__name__})", file=sys.stderr)
        return 2
    log.add("setup")
    json_name, markdown_name, log_name = OUTPUT_NAMES
    try:
        document = count_all(inputs, log, args.column)
        with _step(log, "write"):
            json_data = _json_text(document).encode("utf-8")
            markdown_data = render_markdown(document).encode("utf-8")
    except StepFailed as failure:
        line = f"failed: step {failure.step} coin {failure.coin or 'none'} ({failure.kind} at {failure.where})"
        log.lines.append(line)
        print(line, file=sys.stderr)
        try:
            _write_new(out / log_name, ("\n".join(log.lines) + "\n").encode("utf-8"), 0o444)
        except OSError:
            pass
        return 2
    try:
        json_hash = _write_new(out / json_name, json_data, 0o444)
        markdown_hash = _write_new(out / markdown_name, markdown_data, 0o444)
        log.add("done")
        log_hash = _write_new(out / log_name, ("\n".join(log.lines) + "\n").encode("utf-8"), 0o444)
        hashes = [
            f"{out / json_name} sha256 {json_hash}",
            f"{out / markdown_name} sha256 {markdown_hash}",
            f"{out / log_name} sha256 {log_hash}",
        ]
    except OSError as exc:
        print(f"error: the outputs could not be written ({type(exc).__name__})", file=sys.stderr)
        return 2
    print("\n".join([MARKING, *hashes]))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.checks.pz1_readings")
    parser.add_argument("--um-metrics", required=True, help="a folder that holds the um-metrics pull")
    parser.add_argument("--um-1h", required=True, help="a folder that holds the um-1h pull")
    parser.add_argument("--um-funding", required=True, help="a folder that holds the um-funding pull")
    parser.add_argument("--out", required=True, help="a folder that does not exist or is empty")
    parser.add_argument(
        "--column",
        choices=pz1_reading.COLUMNS,
        default=pz1_reading.COLUMNS[0],
        help="the ratio column of the metrics rows to count, PZ1's by default",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    return run_count(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
