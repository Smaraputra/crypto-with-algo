"""Trust checks T1 to T10 and T6b of CHECKS A of the horizon-v1 lock, on an export in the exporter's format.

    python -m horizon.v1.trust <check> --export DIR [--h DIR] [--d DIR] [--p3c DIR] --out FILE
    python -m horizon.v1.trust t1 (--values EXPORTER_SHA FORMAT_SHA | --record FILE) --export DIR --out FILE
    python -m horizon.v1.trust all --export DIR --h DIR --d DIR --p3c DIR --t1-record FILE --out DIR

<check> is one of t2, t3, t4, t5, t6, t6b, t7, t8, t9, t10. `all` runs T1 to T10 in the text's order (T6b after T6) and
writes one JSON file per check into the --out folder, named T1.json, T2.json and so on. That folder is the folder of
the trust outputs that `python -m horizon.v1.run data-check --trust` reads. `all` needs --t1-record (T1 reads the
printed record, never typed values) and an --out folder that does not exist or is empty.

No check computes a return of the stream, a statistic or a p. Each output is a JSON object with the fields of
run.make_banner (the command, the lock digest, the git commit and how it was attested, whether the tree is clean, the
numpy and pandas versions: the text's "Every output records the digest, the git commit and the numpy and pandas
versions"), the check's name, the sha256 of the manifest.json of each export read (under `manifest_sha256`, E2Xr2
for the export under test, the shape run.py reads), `passed` (true, false, or "needs explanation" where the text lets
a listed item be explained), counts, the times (t, epoch ms) of structural problems and one-line problems. Every list
the text asks for is written in full. An output holds no price, no volume value and no rate, and no float at all:
counts, times, hashes and names only. T8 may name the field that disagrees.

Exit code: 0 passed, 1 failed, 2 refusal (a reason on stderr, nothing on stdout, no output file), 3 "needs
explanation". A refusal is a failed precondition and not a check result: a file whose sha256 is not its manifest's, a
reference export whose datasetHash or manifest is not the one on record, P3C_SHA256 unfilled.
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import io
import json
import math
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import numpy as np

from horizon.v1 import data, lock, run

__all__ = [
    "CHECK_ORDER",
    "EXIT_FAILED",
    "EXIT_NEEDS_EXPLANATION",
    "EXIT_PASSED",
    "EXIT_REFUSED",
    "NEEDS_EXPLANATION",
    "Export",
    "Inputs",
    "Table",
    "TrustRefusal",
    "aggregate_disagreements",
    "check_t1",
    "compare_tables",
    "grid_report",
    "load_export",
    "main",
    "parse_t1_record",
    "read_table",
    "run_check",
]

NEEDS_EXPLANATION = "needs explanation"
EXIT_PASSED = 0
EXIT_FAILED = 1
EXIT_REFUSED = 2
EXIT_NEEDS_EXPLANATION = 3

CHECK_ORDER = ("T1", "T2", "T3", "T4", "T5", "T6", "T6b", "T7", "T8", "T9", "T10")
# `all` goes on after T4 and T8 when they need an explanation (missing slots and disagreements are "listed and
# explained" later). Draft 17, CHECKS A: "For T6 and T6b a difference in a row (coin, file and t) that neither repair
# log names stops the work first ... Differences in the rows the repair logs name go into that list without a stop,
# and so do the 1h and 1d rows of repair 2 that no check compares with a reference." So `all` stops after T6 or T6b
# only when that check has a difference outside the repaired rows
# (`differences_outside_repaired_rows` above 0).
_STOP_ON_EXPLANATION = ("T6", "T6b")


def _ms(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> int:
    return int(dt.datetime(year, month, day, hour, minute, tzinfo=dt.UTC).timestamp() * 1000)


MS_5M = 300_000
MS_1H = 3_600_000
MS_1D = 86_400_000
STEP_MS = {"5m": MS_5M, "1h": MS_1H, "1d": MS_1D}

# T2: "every startMs at or after 2020-01-01 00:00, every kline endMs the last bar of 2026-06-30 (23:55, 23:00, 00:00),
# nothing at or after 2026-07-01". The constants are module-level so that a test can move them onto a small export.
START_MS = _ms(2020, 1, 1)
CUTOFF_MS = _ms(2026, 7, 1)
LAST_BAR_MS = {"5m": _ms(2026, 6, 30, 23, 55), "1h": _ms(2026, 6, 30, 23), "1d": _ms(2026, 6, 30)}

# T5: "the H manifest's count for the coin plus 472,896 (1,642 days of 288 bars)".
ROWS_5M_AFTER_H = 472_896

# T6: H holds 2020 to 2021 (t before this), D holds 2022-01-01 onward.
H_END_MS = _ms(2022, 1, 1)

# T7: "gaps over 8 h 1 min".
FUNDING_GAP_MS = 8 * MS_1H + 60_000

# T9: "SOLUSDT and XRPUSDT have full days on 2022-02-26 to 02-28 and on 2022-04-01 to 04-02 at all three intervals, and
# for all ten coins the 1h bars of 2024-10-28 20:00 and 21:00 UTC have volume above zero and pass T8."
T9_FULL_DAY_COINS = ("SOLUSDT", "XRPUSDT")
T9_FULL_DAYS = (
    dt.date(2022, 2, 26),
    dt.date(2022, 2, 27),
    dt.date(2022, 2, 28),
    dt.date(2022, 4, 1),
    dt.date(2022, 4, 2),
)
T9_HOUR_STARTS_MS = (_ms(2024, 10, 28, 20), _ms(2024, 10, 28, 21))

# T10 (draft 17 text): "the count equals the family C record (36 per coin, BTCUSDT 55, voiding 6 days per coin,
# BTCUSDT 7) less the 14 bars 20:00 to 21:05 of 2024-10-28 that the first repair fills and, for BTCUSDT, the 19 bars
# 15:10 to 16:40 of 2023-11-10 that repair 2 fills: 22 per coin, voiding 6 days per coin, BTCUSDT included." So
# BTCUSDT has 41 - 19 = 22 zero-volume bars and 7 - 1 = 6 void days.
ZERO_VOLUME_PER_COIN = 22
ZERO_VOLUME_BTC = 22
VOID_DAYS_PER_COIN = 6
VOID_DAYS_BTC = 6

# CHOICE: T8's tolerance. open, high, low and close must be exactly equal, the summed volume equal to a relative 1e-9.
VOLUME_REL_TOL = 1e-9

KLINE_FIELDS = ("o", "h", "l", "c", "v", "qv", "n", "tbv")
FUNDING_FIELDS = ("rate", "intervalHours")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_PERP_PATH = re.compile(r"perp/[A-Z0-9]+/(5m|1h|1d)\.jsonl\.gz")


class TrustRefusal(Exception):
    """A precondition of a check fails: exit 2 with this one-line reason on stderr, no output."""


# ---------------------------------------------------------------------------
# Exports, manifests and verified reading
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Export:
    """One export folder whose manifest.json was read and checked against its own file hashes."""

    name: str
    root: Path
    manifest_sha256: str
    dataset_hash: str
    entries: dict[str, dict[str, Any]]


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def load_export(
    root: Path,
    name: str,
    *,
    dataset_hash: str | None = None,
    manifest_sha256: str | None = None,
) -> Export:
    """Read `root`/manifest.json and check it.

    The sha256 of the manifest's file sha256 values, sorted and joined by newlines (the exporter's rule, as
    run.dataset_hash has it), must equal the manifest's own `datasetHash`. `dataset_hash` is the value on record for
    H, D and research-p3c (for E2Xr2 the manifest's own recomputed value, and DATA_SHA256 once it is filled).
    `manifest_sha256` is the value on record for the sha256 of the manifest.json file (H). Any difference is a
    TrustRefusal.
    """
    folder = Path(root)
    path = folder / "manifest.json"
    if not path.is_file():
        raise TrustRefusal(f"{name}: manifest.json is missing in {folder}")
    raw = path.read_bytes()
    manifest_sha = hashlib.sha256(raw).hexdigest()
    if manifest_sha256 is not None and manifest_sha != manifest_sha256:
        raise TrustRefusal(f"{name}: the sha256 of manifest.json is not the one on record")
    try:
        manifest = json.loads(raw)
    except ValueError as exc:
        raise TrustRefusal(f"{name}: manifest.json is not valid JSON") from exc
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
        raise TrustRefusal(f"{name}: manifest.json has no files list")
    entries: dict[str, dict[str, Any]] = {}
    for entry in manifest["files"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise TrustRefusal(f"{name}: manifest.json holds a file entry without a path")
        relative = entry["path"]
        sha = entry.get("sha256")
        if not (isinstance(sha, str) and _HEX64.fullmatch(sha)):
            raise TrustRefusal(f"{name}: manifest.json holds a malformed sha256 for {relative}")
        if not _is_int(entry.get("rowCount")):
            raise TrustRefusal(f"{name}: manifest.json holds a malformed rowCount for {relative}")
        for key in ("startMs", "endMs"):
            if entry.get(key) is not None and not _is_int(entry.get(key)):
                raise TrustRefusal(f"{name}: manifest.json holds a malformed {key} for {relative}")
        if relative in entries:
            raise TrustRefusal(f"{name}: manifest.json lists {relative} twice")
        entries[relative] = entry
    recomputed = run.dataset_hash([entry["sha256"] for entry in entries.values()])
    if manifest.get("datasetHash") != recomputed:
        raise TrustRefusal(f"{name}: the manifest's datasetHash is not the hash of its file sha256 values")
    if dataset_hash is not None and recomputed != dataset_hash:
        raise TrustRefusal(f"{name}: the datasetHash is not the one on record")
    return Export(name, folder, manifest_sha, recomputed, entries)


@dataclass
class Table:
    """The rows of one file as arrays, in file order. A null field is NaN."""

    t: np.ndarray
    cols: dict[str, np.ndarray]
    bad_fields: int = 0

    def __len__(self) -> int:
        return len(self.t)

    def select(self, mask: np.ndarray) -> Table:
        return Table(self.t[mask], {key: value[mask] for key, value in self.cols.items()}, 0)


def _reject_constant(token: str) -> Any:
    raise ValueError(f"non-standard JSON constant: {token}")


def read_table(export: Export, relative: str, fields: Sequence[str]) -> Table:
    """One file of the export as arrays, after its sha256 equals the manifest's and its rows agree with the manifest.

    The file is read once: hashed, then its gzip JSON lines are parsed. A key that is missing, or a field that is not
    a number or null, counts in `bad_fields` (the cell is NaN). A line that is not a JSON object with an integer t is a
    refusal. rowCount, startMs and endMs of the manifest must equal the file's row count and its first and last t.
    """
    entry = export.entries.get(relative)
    if entry is None:
        raise TrustRefusal(f"{export.name}: the manifest does not list {relative}")
    path = export.root / relative
    if not path.is_file():
        raise TrustRefusal(f"{export.name}: {relative} is missing")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
        raise TrustRefusal(f"{export.name}: {relative} does not have the sha256 its manifest gives it")
    times: list[int] = []
    columns: dict[str, list[float]] = {field: [] for field in fields}
    bad = 0
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as handle:
            for number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line, parse_constant=_reject_constant)
                except ValueError as exc:
                    raise TrustRefusal(f"{export.name}: {relative} line {number} is not valid JSON") from exc
                if not isinstance(row, dict) or not _is_int(row.get("t")):
                    raise TrustRefusal(f"{export.name}: {relative} line {number} has no integer t")
                times.append(row["t"])
                for field in fields:
                    value = row.get(field)
                    if field not in row:
                        # the exporter writes every key, a null as an explicit null: a missing key is a defect (K6)
                        columns[field].append(math.nan)
                        bad += 1
                    elif value is None:
                        columns[field].append(math.nan)
                    elif isinstance(value, (int, float)) and not isinstance(value, bool):
                        columns[field].append(float(value))
                    else:
                        columns[field].append(math.nan)
                        bad += 1
    except (OSError, EOFError) as exc:
        raise TrustRefusal(f"{export.name}: {relative} is not readable gzip") from exc
    del raw
    try:
        t = np.array(times, dtype=np.int64)
    except OverflowError as exc:
        raise TrustRefusal(f"{export.name}: {relative} holds a t outside the integer range") from exc
    # CHOICE: a manifest whose rowCount, startMs or endMs disagrees with the file it hashes is refused, as a defect of
    # the copy (the file hash already equals the manifest's, so the exporter wrote them apart).
    first = int(t[0]) if len(t) else None
    last = int(t[-1]) if len(t) else None
    if len(t) != entry["rowCount"] or first != entry.get("startMs") or last != entry.get("endMs"):
        raise TrustRefusal(f"{export.name}: {relative} has a rowCount, startMs or endMs unlike its manifest")
    return Table(t, {field: np.array(columns[field], dtype=np.float64) for field in fields}, bad)


def dedupe(table: Table) -> Table:
    """Rows sorted by t with a duplicate t keeping the first row of the file (rule 4a and rule 6b, as data.py does).

    The sort and the keep-first rule are the frozen `data._sort_and_dedup_indices` (stable argsort, the first of equal
    t kept). That function does not take an empty array, so an empty table is returned as it is. The duplicates are
    counted by the callers that report them (`grid_report`, T6 and T7), from the times before this call.
    """
    if len(table.t) == 0:
        return Table(table.t, dict(table.cols), table.bad_fields)
    chosen = data._sort_and_dedup_indices(table.t)
    return Table(table.t[chosen], {key: value[chosen] for key, value in table.cols.items()}, table.bad_fields)


def _times(values: np.ndarray) -> list[int]:
    """Every entry (K2, gate 150 B2: a list the text asks for is never cut)."""
    return [int(value) for value in values]


# ---------------------------------------------------------------------------
# Pure functions on arrays (the checks are built from these)
# ---------------------------------------------------------------------------


def grid_report(t: np.ndarray, step: int) -> dict[str, Any]:
    """T4 on one file's times: duplicates, non-increasing steps, off-grid times and the missing slots.

    The missing slots are those between the first and the last grid time (off-grid times leave the count out). They
    come as runs of consecutive missing slots, {from_t, to_t, slots}, with the total beside them.
    """
    n = len(t)
    unique = np.unique(t)
    ordered = np.sort(t)
    # a value that occurs more than once anywhere in the file, not only next to itself
    duplicate_values = np.unique(ordered[1:][ordered[1:] == ordered[:-1]])
    non_increasing = t[1:][np.diff(t) <= 0]
    off_grid = t[t % step != 0]
    aligned = np.unique(t[t % step == 0])
    runs: list[dict[str, int]] = []
    missing = 0
    missing_runs = 0
    if len(aligned) > 1:
        slots = np.diff(aligned) // step - 1
        missing = int(slots.sum())
        missing_runs = int(np.count_nonzero(slots > 0))
        for index in np.flatnonzero(slots > 0):
            runs.append(
                {
                    "from_t": int(aligned[index] + step),
                    "to_t": int(aligned[index + 1] - step),
                    "slots": int(slots[index]),
                }
            )
    return {
        "rows": int(n),
        "unique_times": int(len(unique)),
        "duplicates": int(n - len(unique)),
        "non_increasing": int(len(non_increasing)),
        "off_grid": int(len(off_grid)),
        "missing_slots": missing,
        "missing_runs": missing_runs,
        "first_t": int(t.min()) if n else None,
        "last_t": int(t.max()) if n else None,
        "duplicate_times": _times(duplicate_values),
        "non_increasing_times": _times(non_increasing),
        "off_grid_times": _times(off_grid),
        "missing_slot_runs": runs,
    }


def aggregate_disagreements(five: Table, bars: Table, step: int) -> dict[int, list[str]]:
    """T8: for each bar of `bars` (1h or 1d, `step` ms) the fields that disagree with its 5m bars.

    `five` and `bars` are sorted by t without duplicates (`dedupe`). A bar equals its constituents when it has all of
    step / 5 min bars and its open is the first one's, its high the highest high, its low the lowest low, its close the
    last one's (all exactly) and its volume the sum to a relative VOLUME_REL_TOL. A bar without all its constituents
    disagrees with the pseudo-field "constituents". The result maps the bar's t to the sorted field names, for the
    bars that disagree only.
    """
    expected = step // MS_5M
    start = np.searchsorted(five.t, bars.t, side="left")
    stop = np.searchsorted(five.t, bars.t + step, side="left")
    count = stop - start
    found: dict[int, list[str]] = {}
    complete = np.flatnonzero(count == expected)
    for index in np.flatnonzero(count != expected):
        found[int(bars.t[index])] = ["constituents"]
    if len(complete) == 0:
        return found
    first = start[complete]
    last = stop[complete]
    interleaved = np.empty(2 * len(complete), dtype=np.intp)
    interleaved[0::2] = first
    interleaved[1::2] = last

    def reduce(ufunc: np.ufunc, values: np.ndarray) -> np.ndarray:
        # reduceat needs every index below the length: one padding cell, and every second result is [first, last).
        return ufunc.reduceat(np.append(values, 0.0), interleaved)[0::2]

    high = reduce(np.maximum, five.cols["h"])
    low = reduce(np.minimum, five.cols["l"])
    volume = reduce(np.add, five.cols["v"])
    open_ok = bars.cols["o"][complete] == five.cols["o"][first]
    close_ok = bars.cols["c"][complete] == five.cols["c"][last - 1]
    high_ok = bars.cols["h"][complete] == high
    low_ok = bars.cols["l"][complete] == low
    bar_volume = bars.cols["v"][complete]
    volume_ok = np.abs(bar_volume - volume) <= VOLUME_REL_TOL * np.maximum(np.abs(bar_volume), np.abs(volume))
    for name, ok in (("close", close_ok), ("high", high_ok), ("low", low_ok), ("open", open_ok), ("volume", volume_ok)):
        for position in np.flatnonzero(~ok):
            found.setdefault(int(bars.t[complete[position]]), []).append(name)
    return {key: sorted(value) for key, value in found.items()}


def compare_tables(
    export: Table,
    reference: Table,
    *,
    window: tuple[int | None, int | None],
    fields: Sequence[str],
) -> dict[str, Any]:
    """T6 on one pair of files: rows compared on t over their overlap, every field.

    The overlap is the window ([lo, hi], either end open) cut to the span both files cover (the later first t to the
    earlier last t). Rows on one side only are the rows inside it that the other file lacks. A row differs when any of
    `fields` is not equal (a null equals a null). Duplicate t inside the overlap count on their own.
    """
    lo, hi = window
    if len(export) and len(reference):
        lows = [v for v in (lo, int(export.t.min()), int(reference.t.min())) if v is not None]
        highs = [v for v in (hi, int(export.t.max()), int(reference.t.max())) if v is not None]
        lo, hi = max(lows), min(highs)

    def inside(table: Table) -> Table:
        mask = np.ones(len(table), dtype=bool)
        if lo is not None:
            mask &= table.t >= lo
        if hi is not None:
            mask &= table.t <= hi
        return table.select(mask)

    left = inside(export)
    right = inside(reference)
    left_unique = dedupe(left)
    right_unique = dedupe(right)
    both, at_left, at_right = np.intersect1d(left_unique.t, right_unique.t, assume_unique=True, return_indices=True)
    differing = np.zeros(len(both), dtype=bool)
    for field in fields:
        a = left_unique.cols[field][at_left]
        b = right_unique.cols[field][at_right]
        differing |= ~((a == b) | (np.isnan(a) & np.isnan(b)))
    differing_t = both[differing]
    only_export = np.setdiff1d(left_unique.t, right_unique.t, assume_unique=True)
    only_reference = np.setdiff1d(right_unique.t, left_unique.t, assume_unique=True)
    return {
        "window_from_t": lo,
        "window_to_t": hi,
        "rows_compared": int(len(both)),
        "rows_only_export": int(len(only_export)),
        "rows_only_reference": int(len(only_reference)),
        "rows_differing": int(len(differing_t)),
        "first_differing_t": int(differing_t[0]) if len(differing_t) else None,
        "last_differing_t": int(differing_t[-1]) if len(differing_t) else None,
        "duplicate_t_export": int(len(left) - len(left_unique)),
        "duplicate_t_reference": int(len(right) - len(right_unique)),
        "differing_times": _times(differing_t),
        "only_export_times": _times(only_export),
        "only_reference_times": _times(only_reference),
    }


def _differences(report: Mapping[str, Any]) -> int:
    return int(
        report["rows_only_export"]
        + report["rows_only_reference"]
        + report["rows_differing"]
        + report["duplicate_t_export"]
        + report["duplicate_t_reference"]
    )


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Inputs:
    """The export under test and the reference copies a check may need."""

    export: Path | None
    h: Path | None = None
    d: Path | None = None
    p3c: Path | None = None


def _e2x(inputs: Inputs) -> Export:
    if inputs.export is None:
        raise TrustRefusal("--export is needed")
    return load_export(inputs.export, lock.TRUST_EXPORT_NAME, dataset_hash=lock.DATA_SHA256)


def _h(inputs: Inputs) -> Export:
    if inputs.h is None:
        raise TrustRefusal("--h is needed")
    return load_export(inputs.h, "H", dataset_hash=lock.H_DATASET_SHA256, manifest_sha256=lock.H_MANIFEST_SHA256)


def _d(inputs: Inputs) -> Export:
    if inputs.d is None:
        raise TrustRefusal("--d is needed")
    return load_export(inputs.d, "D", dataset_hash=lock.D_DATASET_SHA256)


def _p3c(inputs: Inputs) -> Export:
    if inputs.p3c is None:
        raise TrustRefusal("--p3c is needed")
    # Part A's own function (K8, gate 150 N8): with P3C_SHA256 unfilled `load_export` would skip the datasetHash
    # comparison, so a caller that does not go through `run_check` is refused here too.
    problems = lock.p3c_problems()
    if problems:
        raise TrustRefusal(problems[0])
    return load_export(inputs.p3c, "research-p3c", dataset_hash=lock.P3C_SHA256)


def _banner(name: str) -> dict[str, Any]:
    """run.make_banner for "trust <name>" with run.git_state (K1, gate 150 B1). Nothing is copied from run.py."""
    try:
        git = run.git_state()
    except run.Refusal as exc:
        raise TrustRefusal(str(exc)) from exc
    return run.make_banner(f"trust {name}", git)


def _record(
    check: str,
    passed: bool | str,
    exports: Sequence[Export],
    counts: Mapping[str, Any],
    times: Mapping[str, Any],
    problems: Sequence[str],
) -> dict[str, Any]:
    return {
        **_banner(check),
        "check": check,
        lock.TRUST_MANIFEST_KEY: {export.name: export.manifest_sha256 for export in exports},
        "dataset_hash": {export.name: export.dataset_hash for export in exports},
        "passed": passed,
        "counts": dict(counts),
        "times": dict(times),
        "problems": list(problems),
    }


def _verdict(problems: Sequence[str], explainable: Sequence[str] = ()) -> bool | str:
    """False on any problem, "needs explanation" when only explainable items are open, else True."""
    if problems:
        return False
    return NEEDS_EXPLANATION if explainable else True


def _kind(relative: str) -> str | None:
    match = _PERP_PATH.fullmatch(relative)
    return match.group(1) if match else None


# ---------------------------------------------------------------------------
# T1 to T10
# ---------------------------------------------------------------------------

_RECORD_LINE = re.compile(r"^([0-9a-f]{64})[ \t]+\*?(\S.*)$")


def parse_t1_record(text: str) -> tuple[str, str]:
    """The two sha256 that the production step printed, as (export-dataset.ts, dataset-format.ts).

    CHOICE (record format): the production step prints the output of `sha256sum` for the two files, one line each,
    `<64 hex>  <path>`, with the path's last component `export-dataset.ts` or `dataset-format.ts`. Other lines are
    ignored. A file named twice with two values, or a file not named, is a refusal.
    """
    found: dict[str, str] = {}
    for line in text.splitlines():
        match = _RECORD_LINE.match(line.strip())
        if match is None:
            continue
        name = PurePosixPath(match.group(2).strip()).name
        if name in ("export-dataset.ts", "dataset-format.ts"):
            if name in found and found[name] != match.group(1):
                raise TrustRefusal(f"the T1 record gives two different sha256 for {name}")
            found[name] = match.group(1)
    for name in ("export-dataset.ts", "dataset-format.ts"):
        if name not in found:
            raise TrustRefusal(f"the T1 record does not name {name}")
    return found["export-dataset.ts"], found["dataset-format.ts"]


def _recorded_text(value: object) -> str | None:
    """A repair-object value as T1 records it: the string itself, or None for anything that is not a string."""
    return value if isinstance(value, str) else None


def _t1_repair(export: Export) -> tuple[dict[str, Any], list[str]]:
    """T1's reading of the repair objects of the export's manifest.json: (the counts to record, the problems).

    The manifest.json at the export's root is read again and its sha256 must equal the one `load_export` recorded for
    that export, else it is a TrustRefusal (the bytes T1 reads are the bytes the other checks hash). The repair object
    (the first repair, E2X to E2Xr) must exist and be an object, its "of" must be lock.E2X_DATASET_HASH and its
    "script" lock.REPAIR_SCRIPT. The repair2 object (the second repair, E2Xr to E2Xr2, brief 08) must exist and be an
    object, its "of" must be lock.E2XR_DATASET_HASH and its "script" lock.REPAIR2_SCRIPT. The "commit" of each is
    recorded and not judged.
    """
    path = export.root / "manifest.json"
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise TrustRefusal(f"{export.name}: manifest.json cannot be read: {type(exc).__name__}") from exc
    if hashlib.sha256(raw).hexdigest() != export.manifest_sha256:
        raise TrustRefusal(f"{export.name}: manifest.json is not the file that was loaded (its sha256 differs)")
    try:
        manifest = json.loads(raw)
    except ValueError as exc:
        raise TrustRefusal(f"{export.name}: manifest.json is not valid JSON") from exc
    repair = manifest.get("repair") if isinstance(manifest, dict) else None
    repair2 = manifest.get("repair2") if isinstance(manifest, dict) else None
    problems: list[str] = []
    if not isinstance(repair, dict):
        problems.append(f"{export.name}: manifest.json holds no repair object")
        repair = {}
        present = False
    else:
        present = True
        if repair.get("of") != lock.E2X_DATASET_HASH:
            problems.append(f"{export.name}: the repair object's of is not E2X's datasetHash (rule 1)")
        if repair.get("script") != lock.REPAIR_SCRIPT:
            problems.append(f"{export.name}: the repair object's script is not {lock.REPAIR_SCRIPT}")
    if not isinstance(repair2, dict):
        problems.append(f"{export.name}: manifest.json holds no repair2 object")
        repair2 = {}
        present2 = False
    else:
        present2 = True
        if repair2.get("of") != lock.E2XR_DATASET_HASH:
            problems.append(f"{export.name}: the repair2 object's of is not E2Xr's datasetHash (brief 08)")
        if repair2.get("script") != lock.REPAIR2_SCRIPT:
            problems.append(f"{export.name}: the repair2 object's script is not {lock.REPAIR2_SCRIPT}")
    counts = {
        "repair_present": present,
        "repair_of": _recorded_text(repair.get("of")),
        "repair_of_expected": lock.E2X_DATASET_HASH,
        "repair_of_matches": present and repair.get("of") == lock.E2X_DATASET_HASH,
        "repair_script": _recorded_text(repair.get("script")),
        "repair_script_expected": lock.REPAIR_SCRIPT,
        "repair_script_matches": present and repair.get("script") == lock.REPAIR_SCRIPT,
        "repair_commit": _recorded_text(repair.get("commit")),
        "repair2_present": present2,
        "repair2_of": _recorded_text(repair2.get("of")),
        "repair2_of_expected": lock.E2XR_DATASET_HASH,
        "repair2_of_matches": present2 and repair2.get("of") == lock.E2XR_DATASET_HASH,
        "repair2_script": _recorded_text(repair2.get("script")),
        "repair2_script_expected": lock.REPAIR2_SCRIPT,
        "repair2_script_matches": present2 and repair2.get("script") == lock.REPAIR2_SCRIPT,
        "repair2_commit": _recorded_text(repair2.get("commit")),
    }
    return counts, problems


def check_t1(
    exporter_sha: str,
    format_sha: str,
    export: Export | None = None,
    record_sha256: str | None = None,
) -> dict[str, Any]:
    """T1: the sha256 of export-dataset.ts and of dataset-format.ts equal the two values of the text.

    Text (draft 17): "Exporter identity. The sha256 of export-dataset.ts and of dataset-format.ts are read inside the
    image that made E2X, on production, beside E2X. They equal the value of rule 1 and 744a4800...6e39. The comparison
    is part of the trust checks on the research server. E2Xr2's manifest.json holds a repair object whose "of" is E2X's
    datasetHash (rule 1) and whose "script" is horizon/v1/repair.py, and a repair2 object whose "of" is E2Xr's
    datasetHash bab0b576...901a and whose "script" is horizon/v1/repair2.py." The reading is a shell step on
    production. This function compares the two printed values with lock.EXPORTER_SHA256 and
    lock.DATASET_FORMAT_SHA256, and, when the export (E2Xr2) is given, reads its two repair objects, `repair` and
    `repair2` (`_t1_repair`: of, script, and the recorded commit of each).

    The output records where the two values came from (K5, gate 150 N3): `source` is "record" with `record_sha256`, the
    sha256 of the printed record file, or "values" (typed on the command line) with `record_sha256` null.

    Without an export the repair sentences of the text are not checked and `repair_object_read` is false. The trust
    runner (`run_check`, the command line, `all`) always passes one.
    """
    problems = []
    if exporter_sha != lock.EXPORTER_SHA256:
        problems.append("export-dataset.ts is not the exporter of rule 1")
    if format_sha != lock.DATASET_FORMAT_SHA256:
        problems.append("dataset-format.ts is not the format file of CHECKS A")
    counts = {
        "source": "record" if record_sha256 is not None else "values",
        "record_sha256": record_sha256,
        "exporter_sha256": exporter_sha,
        "exporter_expected": lock.EXPORTER_SHA256,
        "exporter_matches": exporter_sha == lock.EXPORTER_SHA256,
        "format_sha256": format_sha,
        "format_expected": lock.DATASET_FORMAT_SHA256,
        "format_matches": format_sha == lock.DATASET_FORMAT_SHA256,
        "repair_object_read": export is not None,
    }
    if export is not None:
        repair_counts, repair_problems = _t1_repair(export)
        counts.update(repair_counts)
        problems.extend(repair_problems)
    return _record("T1", _verdict(problems), [export] if export is not None else [], counts, {}, problems)


def check_t2(inputs: Inputs) -> dict[str, Any]:
    """T2 Manifest. Text: "40 files, none with 0 rows, every startMs at or after 2020-01-01 00:00, every kline endMs
    the last bar of 2026-06-30 (23:55, 23:00, 00:00), nothing at or after 2026-07-01."

    Coded: the manifest lists exactly the 40 paths of rule 1 and no other, no file has rowCount 0, no startMs is before
    START_MS, every kline endMs is LAST_BAR_MS of its interval, no startMs or endMs of any file (settlements included)
    is at or after CUTOFF_MS. The manifest is read, no data file is opened.
    """
    export = _e2x(inputs)
    wanted = set(lock.ALL_FILES)
    listed = set(export.entries)
    issues: list[dict[str, Any]] = []
    zero_rows = start_before = end_not_last = at_or_after = 0
    for relative in sorted(listed):
        entry = export.entries[relative]
        start, end = entry.get("startMs"), entry.get("endMs")
        if entry["rowCount"] == 0:
            zero_rows += 1
            issues.append({"path": relative, "issue": "zero rows", "t": None})
        if start is not None and start < START_MS:
            start_before += 1
            issues.append({"path": relative, "issue": "startMs before 2020-01-01", "t": start})
        interval = _kind(relative)
        if interval is not None and end != LAST_BAR_MS[interval]:
            end_not_last += 1
            issues.append({"path": relative, "issue": "endMs is not the last bar of 2026-06-30", "t": end})
        if any(value is not None and value >= CUTOFF_MS for value in (start, end)):
            at_or_after += 1
            issues.append({"path": relative, "issue": "a time at or after 2026-07-01", "t": end})
    missing = sorted(wanted - listed)
    unexpected = sorted(listed - wanted)
    problems = [f"{item['path']}: {item['issue']}" for item in issues]
    if len(listed) != len(wanted) or missing or unexpected:
        problems.append(f"the manifest lists {len(listed)} files, not the 40 of rule 1")
    counts = {
        "files_listed": len(listed),
        "files_expected": len(wanted),
        "files_missing": len(missing),
        "files_unexpected": len(unexpected),
        "files_with_zero_rows": zero_rows,
        "files_starting_before_2020": start_before,
        "klines_not_ending_at_the_last_bar": end_not_last,
        "files_with_a_time_at_or_after_2026_07_01": at_or_after,
    }
    times = {"files_missing": missing, "files_unexpected": unexpected, "issues": issues}
    return _record("T2", _verdict(problems), [export], counts, times, problems)


def check_t3(inputs: Inputs) -> dict[str, Any]:
    """T3 First bars. Text: "Each coin's first 5m bar equals the H manifest's. Its 1h and 1d files start within one bar
    of it."

    Coded: per coin, the E2Xr2 manifest's startMs of the 5m file equals the H manifest's startMs of its 5m file, and the
    startMs of the E2Xr2 1h file differs from it by at most one hour, of the 1d file by at most one day (before or
    after).
    Manifest values only (the files are opened by T4 and later, which refuse a manifest unlike its file).
    """
    export, h = _e2x(inputs), _h(inputs)
    counts: dict[str, Any] = {}
    times: dict[str, Any] = {}
    problems: list[str] = []
    for coin in lock.SIGNAL_COINS:
        entries = [export.entries.get(lock.perp_path(coin, i)) for i in ("5m", "1h", "1d")]
        h_entry = h.entries.get(lock.perp_path(coin, "5m"))
        if h_entry is None or any(entry is None for entry in entries):
            raise TrustRefusal(f"{coin}: a manifest does not list the 5m, 1h and 1d files T3 reads")
        first_5m, first_1h, first_1d = (entry.get("startMs") for entry in entries if entry is not None)
        h_first = h_entry.get("startMs")
        equal = first_5m == h_first
        near_1h = first_1h is not None and first_5m is not None and abs(first_1h - first_5m) <= MS_1H
        near_1d = first_1d is not None and first_5m is not None and abs(first_1d - first_5m) <= MS_1D
        counts[coin] = {
            "first_5m_equals_h": equal,
            "first_1h_within_one_bar": near_1h,
            "first_1d_within_one_bar": near_1d,
        }
        times[coin] = {"first_5m": first_5m, "first_5m_h": h_first, "first_1h": first_1h, "first_1d": first_1d}
        if not equal:
            problems.append(f"{coin}: the first 5m bar is not the H manifest's")
        if not near_1h:
            problems.append(f"{coin}: the 1h file does not start within one bar of the first 5m bar")
        if not near_1d:
            problems.append(f"{coin}: the 1d file does not start within one bar of the first 5m bar")
    return _record("T3", _verdict(problems), [export, h], counts, times, problems)


def check_t4(inputs: Inputs) -> dict[str, Any]:
    """T4 Grid. Text: "Times strictly increasing, no duplicate, every time on the interval's grid, every missing slot
    between the first and the last bar listed. Passes with 0 duplicates and 0 times off the grid. Missing slots are
    listed and explained."

    Coded on the 30 kline files (the settlements have no interval grid, T7 reads them): false with any duplicate,
    non-increasing step, off-grid time or unreadable field (a key missing, a value that is not a number or null).
    "needs explanation" when only missing slots are open, listed as runs {from_t, to_t, slots}.
    """
    export = _e2x(inputs)
    counts: dict[str, Any] = {}
    times: dict[str, Any] = {}
    problems: list[str] = []
    explainable: list[str] = []
    for coin in lock.SIGNAL_COINS:
        for interval, step in STEP_MS.items():
            relative = lock.perp_path(coin, interval)
            table = read_table(export, relative, KLINE_FIELDS)
            report = grid_report(table.t, step)
            report["unreadable_fields"] = table.bad_fields
            del table
            counts[relative] = {key: value for key, value in report.items() if not isinstance(value, list)}
            times[relative] = {key: value for key, value in report.items() if isinstance(value, list)}
            for key, text in (
                ("duplicates", "duplicate times"),
                ("non_increasing", "non-increasing steps"),
                ("off_grid", "times off the grid"),
                ("unreadable_fields", "unreadable fields"),
            ):
                if report[key]:
                    problems.append(f"{relative}: {report[key]} {text}")
            if report["missing_slots"]:
                explainable.append(f"{relative}: {report['missing_slots']} missing slots")
    return _record("T4", _verdict(problems, explainable), [export], counts, times, problems + explainable)


def _missing_slots_from(runs: Sequence[Mapping[str, int]], step: int, start_ms: int) -> int:
    """The missing slots of `grid_report`'s runs ({from_t, to_t, slots}) whose time is at or after `start_ms`."""
    total = 0
    for gap in runs:
        before = max(0, -((gap["from_t"] - start_ms) // step))  # slots of the run earlier than start_ms
        total += max(0, gap["slots"] - before)
    return total


def _slots_to_last_bar(first: int | None, step: int, interval: str) -> int:
    """The slots from a file's own first bar to the last bar of 2026-06-30 (LAST_BAR_MS), inclusive."""
    if first is None:
        return 0
    return max(0, (LAST_BAR_MS[interval] - first) // step + 1)


def _first_full_bar(first_5m: int, step: int) -> int:
    """The open of the first 1h or 1d bar that starts at or after the first 5m bar (a ceiling to the bar's grid)."""
    return -(-first_5m // step) * step


def check_t5(inputs: Inputs) -> dict[str, Any]:
    """T5 Row counts. Text: "5m: the H manifest's count for the coin plus 472,896 (1,642 days of 288 bars), less the
    missing slots of T4. 1h: one twelfth of that from the first full hour. 1d: one per day."

    Coded: 5m rows of the file equal the H manifest's rowCount of the coin's 5m file plus ROWS_5M_AFTER_H less the
    missing slots of T4 that lie at or after H_END_MS (K4: the H span is already in the H manifest's count, so its
    gaps are not taken off twice). 1h rows equal the number of hourly slots from the 1h file's own first bar to
    LAST_BAR_MS["1h"], inclusive, less that file's own missing slots (grid_report of the file, T4's). 1d rows equal the
    number of days from the 1d file's own first bar to LAST_BAR_MS["1d"] (2026-06-30), inclusive, less that file's own
    missing slots. A difference of 0 passes, and so does a difference that equals the file's missing slots (it is
    already taken off). Any other difference fails. Where a file starts: the 1h file's first bar must open at or
    before the first full hour of the first 5m bar, the 1d file's at or before its first full day (B1 of gate 151),
    and T3 bounds the early side.

    R-T5 (the lead's ruling on the text's T5 line "1h: one twelfth of that from the first full hour. 1d: one per day.",
    read together with T3, "Its 1h and 1d files start within one bar of it", and the pass column of section 8.1,
    "Equal, or the difference equals the missing slots of T4"): the 1h and 1d counts run from each file's own first
    bar, and the text's "first full hour" and a "first full day" are not applied, because a coin listed mid-day has a
    1d bar that opens at 00:00 of its listing day and a 1h bar of the partial first hour, both within one bar of its
    first 5m bar (T3). The output holds every figure of both sides.

    R-T5 as amended after gate 151 B1: the text's "from the first full hour" is kept as a bound on the start. A 1h
    file that starts later than the first full hour at or after the first 5m bar, or a 1d file that starts later than
    the first full day, fails, because counting from such a file's own first bar would pass a file that lacks its
    first full bar (a coin whose first 5m bar opens on a whole hour or day passes T3 with a 1h or 1d file that starts
    one bar late). The partial first hour and the listing-day bar stay accepted.
    """
    export, h = _e2x(inputs), _h(inputs)
    counts: dict[str, Any] = {}
    times: dict[str, Any] = {}
    problems: list[str] = []
    for coin in lock.SIGNAL_COINS:
        h_entry = h.entries.get(lock.perp_path(coin, "5m"))
        if h_entry is None:
            raise TrustRefusal(f"{coin}: the H manifest does not list its 5m file")
        t5 = read_table(export, lock.perp_path(coin, "5m"), ()).t
        t1h = read_table(export, lock.perp_path(coin, "1h"), ()).t
        t1d = read_table(export, lock.perp_path(coin, "1d"), ()).t
        report_5m = grid_report(t5, MS_5M)
        report_1h = grid_report(t1h, MS_1H)
        report_1d = grid_report(t1d, MS_1D)
        missing_5m = report_5m["missing_slots"]
        missing_5m_from_h_end = _missing_slots_from(report_5m["missing_slot_runs"], MS_5M, H_END_MS)
        expected_5m = h_entry["rowCount"] + ROWS_5M_AFTER_H - missing_5m_from_h_end
        slots_1h = _slots_to_last_bar(report_1h["first_t"], MS_1H, "1h")
        slots_1d = _slots_to_last_bar(report_1d["first_t"], MS_1D, "1d")
        expected_1h = slots_1h - report_1h["missing_slots"]
        expected_1d = slots_1d - report_1d["missing_slots"]
        first_5m = report_5m["first_t"]
        full_hour = None if first_5m is None else _first_full_bar(first_5m, MS_1H)
        full_day = None if first_5m is None else _first_full_bar(first_5m, MS_1D)
        starts_1h = full_hour is not None and report_1h["first_t"] is not None and report_1h["first_t"] <= full_hour
        starts_1d = full_day is not None and report_1d["first_t"] is not None and report_1d["first_t"] <= full_day
        counts[coin] = {
            "rows_5m": len(t5),
            "rows_5m_h_manifest": h_entry["rowCount"],
            "rows_5m_after_h": ROWS_5M_AFTER_H,
            "missing_slots_5m": missing_5m,
            "missing_slots_5m_from_2022": missing_5m_from_h_end,
            "expected_5m": expected_5m,
            "rows_1h": len(t1h),
            "slots_1h_first_to_last_bar": slots_1h,
            "missing_slots_1h": report_1h["missing_slots"],
            "expected_1h": expected_1h,
            "rows_1d": len(t1d),
            "slots_1d_first_to_last_day": slots_1d,
            "missing_slots_1d": report_1d["missing_slots"],
            "expected_1d": expected_1d,
            "first_1h_by_first_full_hour": starts_1h,
            "first_1d_by_first_full_day": starts_1d,
        }
        times[coin] = {
            "first_5m": first_5m,
            "first_1h": report_1h["first_t"],
            "first_1d": report_1d["first_t"],
            "first_full_hour": full_hour,
            "first_full_day": full_day,
        }
        for label, rows in (("5m", t5), ("1h", t1h), ("1d", t1d)):
            if len(rows) == 0:
                problems.append(f"{coin}: the {label} file has no rows")
        if len(t5) != expected_5m:
            problems.append(f"{coin}: 5m rows {len(t5)}, expected {expected_5m}")
        if len(t1h) != expected_1h:
            problems.append(f"{coin}: 1h rows {len(t1h)}, expected {expected_1h}")
        if len(t1d) != expected_1d:
            problems.append(f"{coin}: 1d rows {len(t1d)}, expected {expected_1d}")
        if len(t5) and len(t1h) and not starts_1h:
            problems.append(f"{coin}: the 1h file starts after the first full hour of the first 5m bar")
        if len(t5) and len(t1d) and not starts_1d:
            problems.append(f"{coin}: the 1d file starts after the first full day of the first 5m bar")
        del t5, t1h, t1d
    return _record("T5", _verdict(problems), [export, h], counts, times, problems)


def _repaired_ms(kind: str, coin: str) -> frozenset[int]:
    """The open times of the repaired rows of one file kind of one coin, read from lock at call time.

    The first repair (draft 17, rule 1) repairs the same times for every coin (lock.REPAIR_5M_MS, REPAIR_1H_MS,
    REPAIR_1D_MS). The second repair (brief 08) repairs the times that lock.REPAIR2_MS names for its coins only (BTCUSDT
    and XRPUSDT). Funding has no repaired row. trust.py never imports horizon.v1.repair or horizon.v1.repair2 (they
    import trust): the times are the lock constants, and tests hold that they equal the scripts'.
    """
    if kind == "5m":
        first = lock.REPAIR_5M_MS
    elif kind == "1h":
        first = lock.REPAIR_1H_MS
    elif kind == "1d":
        first = lock.REPAIR_1D_MS
    else:
        return frozenset()
    return frozenset(first) | frozenset(lock.REPAIR2_MS.get(coin, {}).get(kind, ()))


def _repair_split(kind: str, coin: str, report: Mapping[str, Any]) -> dict[str, Any]:
    """Split one file's `compare_tables` report by the repaired rows (a row is (coin, file, t), the file fixes kind
    and the coin).

    `in_repaired` are the differing times that are repaired rows, `outside` the other differing times, `one_sided` the
    rows on one side only as {"t", "side"} ("only_export" or "only_reference"), and `unchanged` the repaired times
    inside the report's window that do not differ. A row on one side only counts outside and is listed in `one_sided`
    with its side, whether or not its t is a repaired time. A repaired time whose row is on one side only is not listed
    as without difference. A duplicate t counts outside without a time (`compare_tables` records no times for
    duplicates).
    """
    repaired = _repaired_ms(kind, coin)
    differing: list[int] = report["differing_times"]
    in_repaired = [t for t in differing if t in repaired]
    outside = [t for t in differing if t not in repaired]
    only_export: list[int] = report["only_export_times"]
    only_reference: list[int] = report["only_reference_times"]
    one_sided = sorted(
        [{"t": t, "side": "only_export"} for t in only_export]
        + [{"t": t, "side": "only_reference"} for t in only_reference],
        key=lambda row: (row["t"], row["side"] != "only_export"),
    )
    low, high = report["window_from_t"], report["window_to_t"]
    skipped = set(in_repaired) | set(only_export) | set(only_reference)
    unchanged = sorted(
        t for t in repaired if (low is None or t >= low) and (high is None or t <= high) and t not in skipped
    )
    return {"in_repaired": in_repaired, "outside": outside, "one_sided": one_sided, "unchanged": unchanged}


def _compare_all(
    check: str,
    export: Export,
    references: Mapping[str, tuple[Export, Sequence[tuple[str, str, tuple[int | None, int | None]]]]],
) -> dict[str, Any]:
    """Shared body of T6 and T6b: per coin, per file kind, the export's rows against each reference's.

    `references` maps a label to (the reference export, [(file kind, label of the pair, window), ...]). One coin's
    export file is read once and compared with every reference, then freed.

    Draft 17: the repaired rows (lock.REPAIR_5M_MS, REPAIR_1H_MS, REPAIR_1D_MS, for every coin of lock.SIGNAL_COINS)
    differ from D and research-p3c by construction and are listed as expected differences. Brief 08 adds the rows of
    the second repair (lock.REPAIR2_MS, BTCUSDT and XRPUSDT only: the coin of the row decides). Per key and in total the
    output holds `differences_in_repaired_rows`, `differences_outside_repaired_rows` (every other difference: a
    differing row, a row on one side only, a duplicate t) and `repaired_rows_without_difference` (the count, and the
    rows as {coin, file, t} in `times`), with the times of each group. A row on one side only counts outside and is
    listed in the outside rows with its side ("both" for a differing row, "only_export" or "only_reference"), and per
    key in `one_sided_times_outside_repaired_rows`. A repaired time whose row is on one side only is not listed as
    without difference, and a duplicate t counts outside without a time (`compare_tables` records no times for
    duplicates). The verdict is as before: True at 0 differences in all, "needs explanation" otherwise. `all` reads
    `differences_outside_repaired_rows` (see `_run_all`).
    """
    counts: dict[str, Any] = {}
    times: dict[str, Any] = {}
    problems: list[str] = []
    total = 0
    in_repaired_total = 0
    outside_total = 0
    in_repaired_rows: list[dict[str, Any]] = []
    outside_rows: list[dict[str, Any]] = []
    unchanged_rows: list[dict[str, Any]] = []
    kinds = list(dict.fromkeys(kind for _reference, pairs in references.values() for kind, _pair, _window in pairs))
    for coin in lock.SIGNAL_COINS:
        for kind in kinds:
            fields = FUNDING_FIELDS if kind == "funding" else KLINE_FIELDS
            relative = lock.funding_path(coin) if kind == "funding" else lock.perp_path(coin, kind)
            mine = read_table(export, relative, fields)
            for label, (reference, pairs) in references.items():
                for pair_kind, pair, window in pairs:
                    if pair_kind != kind:
                        continue
                    theirs = read_table(reference, relative, fields)
                    report = compare_tables(mine, theirs, window=window, fields=fields)
                    # K6 (gate 150 N5): the fields each side could not read (a key missing, a value that is not a
                    # number or null), counted over the whole file, so a schema fault shows as its cause.
                    report["bad_fields_export"] = mine.bad_fields
                    report["bad_fields_reference"] = theirs.bad_fields
                    del theirs
                    key = f"{coin}/{pair} vs {label}"
                    split = _repair_split(kind, coin, report)
                    differences = _differences(report)
                    outside = differences - len(split["in_repaired"])
                    counts[key] = {k: v for k, v in report.items() if not isinstance(v, list)}
                    counts[key]["differences_in_repaired_rows"] = len(split["in_repaired"])
                    counts[key]["differences_outside_repaired_rows"] = outside
                    counts[key]["repaired_rows_without_difference"] = len(split["unchanged"])
                    times[key] = {k: v for k, v in report.items() if isinstance(v, list)}
                    times[key]["differing_times_in_repaired_rows"] = split["in_repaired"]
                    times[key]["differing_times_outside_repaired_rows"] = split["outside"]
                    times[key]["one_sided_times_outside_repaired_rows"] = split["one_sided"]
                    times[key]["repaired_times_without_difference"] = split["unchanged"]
                    total += differences
                    in_repaired_total += len(split["in_repaired"])
                    outside_total += outside
                    in_repaired_rows.extend({"coin": coin, "file": relative, "t": t} for t in split["in_repaired"])
                    outside_rows.extend(
                        {"coin": coin, "file": relative, "t": t, "side": "both"} for t in split["outside"]
                    )
                    outside_rows.extend({"coin": coin, "file": relative, **row} for row in split["one_sided"])
                    unchanged_rows.extend({"coin": coin, "file": relative, "t": t} for t in split["unchanged"])
                    if differences:
                        problems.append(f"{key}: {differences} differences")
            del mine
    counts["total_differences"] = total
    counts["differences_in_repaired_rows"] = in_repaired_total
    counts["differences_outside_repaired_rows"] = outside_total
    counts["repaired_rows_without_difference"] = len(unchanged_rows)
    times["differing_rows_in_repaired_rows"] = in_repaired_rows
    times["differing_rows_outside_repaired_rows"] = outside_rows
    times["repaired_rows_without_difference"] = unchanged_rows
    exports = [export, *(reference for reference, _pairs in references.values())]
    verdict: bool | str = NEEDS_EXPLANATION if problems else True
    return _record(check, verdict, exports, counts, times, problems)


def check_t6(inputs: Inputs) -> dict[str, Any]:
    """T6 Equality with the Round 4 exports. Text (draft 17): "row by row on t: 5m klines and funding against H for
    2020 to 2021, and 5m, 1h and 1d klines and funding against D on their overlap from 2022-01-01. Per file: rows
    compared, rows on one side only, rows with a differing field, the first and the last differing t. Passes with 0
    differences. Any difference in a row (coin, file and t) that neither repair log names stops the work and goes to
    the owner with its list. The 200 rows of the first repair (rule 1) and the 20 BTCUSDT 5m rows of repair 2 differ
    from D by construction, and the 3 XRPUSDT 5m rows of repair 2 from H. Each is listed as an expected difference with
    its row in its repair log. A 1h or 1d row of repair 2 that its log marks as unchanged in its bytes is explained by
    that log line and is not a defect. A difference in any other row, or any other listed row that does not differ, is
    not explained by the repairs."

    Coded with compare_tables: H over t before 2022-01-01, D from 2022-01-01, each cut to the span both files cover.
    Every field is compared (o, h, l, c, v, qv, n, tbv for a kline, rate and intervalHours for a settlement). A
    duplicate t inside the overlap counts as a difference. "passed" at 0 differences, "needs explanation" otherwise.
    The differences are split into those in a repaired row and the rest (`_compare_all`), and `all` stops only when
    the rest is above 0.
    """
    export, h, d = _e2x(inputs), _h(inputs), _d(inputs)
    references = {
        "H": (h, [("5m", "5m", (None, H_END_MS - 1)), ("funding", "funding", (None, H_END_MS - 1))]),
        "D": (
            d,
            [
                ("5m", "5m", (H_END_MS, None)),
                ("1h", "1h", (H_END_MS, None)),
                ("1d", "1d", (H_END_MS, None)),
                ("funding", "funding", (H_END_MS, None)),
            ],
        ),
    }
    return _compare_all("T6", export, references)


def check_t6b(inputs: Inputs) -> dict[str, Any]:
    """T6b Against research-p3c. Text (draft 17): "E2Xr2's 1h and 1d klines against research-p3c (P3C_SHA256) on their
    overlap. Passes with 0 differences. The 40 1h and 1d rows of the first repair (rule 1) differ by construction,
    because research-p3c holds the same short bars as E2X there, and are listed as expected differences. The BTCUSDT
    1h and 1d rows of repair 2 are explained as in T6. Its XRPUSDT 1h and 1d rows of 2020 lie before the overlap, which
    starts 2022-01-01, and no check compares them with a reference. A difference in any other row, or any other listed
    row that does not differ, is not explained by the repairs."

    Coded as T6 with the window left open (the overlap is the span both files cover), and split as T6 is. The 1h and 1d
    rows of the second repair are repaired rows of their coin too, and a repair-2 row whose bytes did not change is
    listed under `repaired_rows_without_difference` and does not stop `all` (the repair 2 log says so).
    """
    export, p3c = _e2x(inputs), _p3c(inputs)
    references = {"research-p3c": (p3c, [("1h", "1h", (None, None)), ("1d", "1d", (None, None))])}
    return _compare_all("T6b", export, references)


def _label(value: float) -> str:
    if math.isnan(value):
        return "null"
    return str(int(value)) if value == int(value) else repr(float(value))


def check_t7(inputs: Inputs) -> dict[str, Any]:
    """T7 Funding. Text: "Settlements per coin, gaps over 8 h 1 min, the intervalHours values, stamps off the hour,
    duplicated t. For 2020 to 2021 the counts equal the H manifest's. Gaps and changes of interval after 2021 are
    listed."

    Coded: per coin the counts of settlements (before 2022-01-01 and after), gaps over FUNDING_GAP_MS, the number of
    rows per intervalHours value (null as "null"), changes of that value, stamps not on a whole hour and duplicated t,
    with their times (gaps and changes after 2021 are listed, all gaps are). The pass condition is the one the text
    gives: the 2020 to 2021 count of each coin equals the rowCount of the H manifest's settlements file. The ten
    counts of section 8.1 are also held (lock.H_FUNDING_COUNTS) and a difference between them and the H manifest is a
    problem. Gaps, stamps off the hour, duplicates and interval changes are listed and do not by themselves fail T7.
    """
    export, h = _e2x(inputs), _h(inputs)
    counts: dict[str, Any] = {}
    times: dict[str, Any] = {}
    problems: list[str] = []
    for coin in lock.SIGNAL_COINS:
        h_entry = h.entries.get(lock.funding_path(coin))
        if h_entry is None:
            raise TrustRefusal(f"{coin}: the H manifest does not list its settlements file")
        table = read_table(export, lock.funding_path(coin), ("intervalHours",))
        ordered = dedupe(table)
        rows_before = int(np.count_nonzero(table.t < H_END_MS))
        gaps = np.flatnonzero(np.diff(ordered.t) > FUNDING_GAP_MS) if len(ordered) > 1 else np.array([], dtype=np.intp)
        gap_list = [{"from_t": int(ordered.t[i]), "to_t": int(ordered.t[i + 1])} for i in gaps]
        interval = ordered.cols["intervalHours"]
        changed = (
            np.flatnonzero(~((interval[1:] == interval[:-1]) | (np.isnan(interval[1:]) & np.isnan(interval[:-1]))))
            if len(interval) > 1
            else np.array([], dtype=np.intp)
        )
        after = [int(i) for i in changed if ordered.t[i + 1] >= H_END_MS]
        change_list = [
            {"t": int(ordered.t[i + 1]), "from": _label(interval[i]), "to": _label(interval[i + 1])} for i in after
        ]
        values, per_value = np.unique(interval, return_counts=True)
        off_hour = table.t[table.t % MS_1H != 0]
        unique_t = np.unique(table.t)
        sorted_t = np.sort(table.t)
        duplicated = np.unique(sorted_t[1:][sorted_t[1:] == sorted_t[:-1]]) if len(sorted_t) > 1 else sorted_t[:0]
        counts[coin] = {
            "settlements": len(table),
            "settlements_2020_2021": rows_before,
            "settlements_after_2021": len(table) - rows_before,
            "h_manifest_settlements": h_entry["rowCount"],
            "h_constant_settlements": lock.H_FUNDING_COUNTS[coin],
            "gaps_over_8h_1min": len(gaps),
            "gaps_after_2021": int(np.count_nonzero(ordered.t[gaps] >= H_END_MS)),
            "interval_hours_rows": {_label(v): int(n) for v, n in zip(values, per_value, strict=True)},
            "interval_changes": len(changed),
            "interval_changes_after_2021": len(after),
            "stamps_off_the_hour": len(off_hour),
            "duplicated_t": len(table) - len(unique_t),
        }
        times[coin] = {
            "gaps": gap_list,
            "interval_changes_after_2021": change_list,
            "stamps_off_the_hour": _times(off_hour),
            "duplicated_t": _times(duplicated),
        }
        if rows_before != h_entry["rowCount"]:
            problems.append(
                f"{coin}: {rows_before} settlements in 2020 to 2021, the H manifest has {h_entry['rowCount']}"
            )
        if h_entry["rowCount"] != lock.H_FUNDING_COUNTS[coin]:
            problems.append(
                f"{coin}: the H manifest counts {h_entry['rowCount']} settlements, section 8.1 holds "
                f"{lock.H_FUNDING_COUNTS[coin]}"
            )
        del table, ordered
    return _record("T7", _verdict(problems), [export, h], counts, times, problems)


def check_t8(inputs: Inputs) -> dict[str, Any]:
    """T8 Aggregation. Text: "Every 1h bar equals its twelve 5m bars and every 1d bar its 288 (open of the first,
    highest high, lowest low, close of the last, summed volume). Passes with 0 disagreements, or with each one
    explained."

    Coded with aggregate_disagreements per coin: open, high, low, close exactly, volume to a relative VOLUME_REL_TOL.
    A bar without all of its constituents disagrees ("constituents"). Output: per coin and interval the bars checked,
    the disagreements and, per disagreeing bar, its t and the NAMES of the fields. "passed" at 0 disagreements and
    "needs explanation" otherwise.
    """
    export = _e2x(inputs)
    counts: dict[str, Any] = {}
    times: dict[str, Any] = {}
    problems: list[str] = []
    for coin in lock.SIGNAL_COINS:
        five = dedupe(read_table(export, lock.perp_path(coin, "5m"), KLINE_FIELDS))
        for interval in ("1h", "1d"):
            bars = dedupe(read_table(export, lock.perp_path(coin, interval), KLINE_FIELDS))
            found = aggregate_disagreements(five, bars, STEP_MS[interval])
            key = f"{coin}/{interval}"
            counts[key] = {"bars_checked": len(bars), "bars_disagreeing": len(found)}
            times[key] = [{"t": t, "fields": found[t]} for t in sorted(found)]
            if found:
                problems.append(f"{key}: {len(found)} bars disagree with their 5m bars")
            del bars
        del five
    verdict: bool | str = NEEDS_EXPLANATION if problems else True
    return _record("T8", verdict, [export], counts, times, problems)


def check_t9(inputs: Inputs) -> dict[str, Any]:
    """T9 Recorded defects of research-p3b. Text: "SOLUSDT and XRPUSDT have full days on 2022-02-26 to 02-28 and on
    2022-04-01 to 04-02 at all three intervals, and for all ten coins the 1h bars of 2024-10-28 20:00 and 21:00 UTC have
    volume above zero and pass T8."

    Coded: for each coin of T9_FULL_DAY_COINS and day of T9_FULL_DAYS, the file holds 288 5m bars, 24 1h bars and one
    1d bar on that UTC day, on the grid and without duplicates. For every coin and hour of T9_HOUR_STARTS_MS the 1h file
    holds a bar with volume above zero that has no disagreement of T8. The output holds counts of bars found and True or
    False, no volume value.
    """
    export = _e2x(inputs)
    counts: dict[str, Any] = {}
    times: dict[str, Any] = {}
    problems: list[str] = []
    per_day = {"5m": MS_1D // MS_5M, "1h": MS_1D // MS_1H, "1d": 1}
    for coin in lock.SIGNAL_COINS:
        tables = {
            interval: dedupe(read_table(export, lock.perp_path(coin, interval), KLINE_FIELDS))
            for interval in STEP_MS
            if coin in T9_FULL_DAY_COINS or interval in ("5m", "1h")
        }
        if coin in T9_FULL_DAY_COINS:
            for day in T9_FULL_DAYS:
                start = (day - dt.date(1970, 1, 1)).days * MS_1D
                for interval, expected in per_day.items():
                    t = tables[interval].t
                    inside = t[(t >= start) & (t < start + MS_1D) & ((t - start) % STEP_MS[interval] == 0)]
                    key = f"{coin}/{day.isoformat()}/{interval}"
                    counts[key] = {"bars": int(len(inside)), "expected": expected, "full": len(inside) == expected}
                    if len(inside) != expected:
                        times[key] = [start]
                        problems.append(f"{key}: {len(inside)} bars, expected {expected}")
        hours = tables["1h"]
        for hour in T9_HOUR_STARTS_MS:
            key = f"{coin}/{hour}/1h"
            position = np.searchsorted(hours.t, hour)
            present = position < len(hours) and int(hours.t[position]) == hour
            volume_ok = present and bool(hours.cols["v"][position] > 0)
            only = hours.select(hours.t == hour)
            agrees = present and not aggregate_disagreements(tables["5m"], only, MS_1H)
            counts[key] = {"present": present, "volume_above_zero": volume_ok, "passes_t8": agrees}
            if not (present and volume_ok and agrees):
                times[key] = [hour]
                problems.append(f"{key}: the 1h bar is missing, has no volume or fails T8")
        del tables
    return _record("T9", _verdict(problems), [export], counts, times, problems)


def check_t10(inputs: Inputs) -> dict[str, Any]:
    """T10 Zero-volume 5m bars. Text (draft 17): "Zero-volume 5m bars per coin. On 2022-01-01 to 2026-06-30 the count
    equals the family C record (36 per coin, BTCUSDT 55, voiding 6 days per coin, BTCUSDT 7) less the 14 bars 20:00 to
    21:05 of 2024-10-28 that the first repair fills and, for BTCUSDT, the 19 bars 15:10 to 16:40 of 2023-11-10 that
    repair 2 fills: 22 per coin, voiding 6 days per coin, BTCUSDT included. The counts of 2020 to 2021 are listed."

    So the coded counts for BTCUSDT are 22 zero-volume bars and 6 voided days (41 and 7 after the first repair alone).
    The other coins are unchanged.

    Coded: per coin, in the file after duplicates are dropped (the first row of a t kept), the 5m bars with t from
    2022-01-01 and before CUTOFF_MS whose volume is exactly zero, and the number of distinct UTC days that hold one
    (the days rule 4a voids). They equal ZERO_VOLUME_PER_COIN and VOID_DAYS_PER_COIN (BTCUSDT: ZERO_VOLUME_BTC and
    VOID_DAYS_BTC). The same two counts before 2022-01-01 are listed and not judged. The family C count record is not
    read, the numbers are the text's.
    """
    export = _e2x(inputs)
    counts: dict[str, Any] = {}
    times: dict[str, Any] = {}
    problems: list[str] = []
    for coin in lock.SIGNAL_COINS:
        table = dedupe(read_table(export, lock.perp_path(coin, "5m"), ("v",)))
        zero = table.t[table.cols["v"] == 0]
        later = zero[(zero >= H_END_MS) & (zero < CUTOFF_MS)]
        earlier = zero[zero < H_END_MS]
        want_zero = ZERO_VOLUME_BTC if coin == "BTCUSDT" else ZERO_VOLUME_PER_COIN
        want_days = VOID_DAYS_BTC if coin == "BTCUSDT" else VOID_DAYS_PER_COIN
        void_days = int(len(np.unique(later // MS_1D)))
        counts[coin] = {
            "zero_volume_2022_to_2026": int(len(later)),
            "expected_zero_volume": want_zero,
            "void_days_2022_to_2026": void_days,
            "expected_void_days": want_days,
            "zero_volume_2020_2021": int(len(earlier)),
            "void_days_2020_2021": int(len(np.unique(earlier // MS_1D))),
        }
        times[coin] = {"zero_volume_2022_to_2026": _times(later), "zero_volume_2020_2021": _times(earlier)}
        if len(later) != want_zero:
            problems.append(f"{coin}: {len(later)} zero-volume bars, expected {want_zero}")
        if void_days != want_days:
            problems.append(f"{coin}: {void_days} voided days, expected {want_days}")
        del table
    return _record("T10", _verdict(problems), [export], counts, times, problems)


CHECKS: dict[str, Callable[[Inputs], dict[str, Any]]] = {
    "T2": check_t2,
    "T3": check_t3,
    "T4": check_t4,
    "T5": check_t5,
    "T6": check_t6,
    "T6b": check_t6b,
    "T7": check_t7,
    "T8": check_t8,
    "T9": check_t9,
    "T10": check_t10,
}
_NEEDS = {"T3": ("h",), "T5": ("h",), "T6": ("h", "d"), "T6b": ("p3c",), "T7": ("h",)}


def _t1(inputs: Inputs, values: tuple[str, str], record_sha256: str | None) -> dict[str, Any]:
    export = _e2x(inputs)
    return check_t1(values[0], values[1], export, record_sha256)


def run_check(
    name: str,
    inputs: Inputs,
    t1_values: tuple[str, str] | None = None,
    t1_record_sha256: str | None = None,
) -> dict[str, Any]:
    """One check by its name (T1, T2, ..., T6b, ..., T10). Raises TrustRefusal when a precondition fails.

    `t1_record_sha256` is the sha256 of the printed record file that `t1_values` were read from, or None for values
    typed on the command line (T1 records which).

    CHOICE: every check refuses to run while P3C_SHA256 is unfilled or does not begin with the prefix on record, not
    only T6b (the text names the repaired copy in the block that governs all of CHECKS A).
    """
    problems = lock.p3c_problems()
    if problems:
        raise TrustRefusal(problems[0])
    for needed in _NEEDS.get(name, ()):
        if getattr(inputs, needed) is None:
            raise TrustRefusal(f"{name} needs --{needed}")
    if name == "T1":
        if t1_values is None:
            raise TrustRefusal("T1 needs the two printed sha256 values (--values or --record)")
        return _t1(inputs, t1_values, t1_record_sha256)
    if name not in CHECKS:
        raise TrustRefusal(f"unknown check {name}")
    return CHECKS[name](inputs)


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def _exit_code(passed: object) -> int:
    if passed is True:
        return EXIT_PASSED
    if passed == NEEDS_EXPLANATION:
        return EXIT_NEEDS_EXPLANATION
    return EXIT_FAILED


def _t1_input(args: argparse.Namespace, option: str) -> tuple[tuple[str, str], str | None] | None:
    """The two printed values and, when they were read from a record file, that file's sha256 (else None)."""
    values = getattr(args, option)
    record = getattr(args, "t1_record" if option == "t1_values" else "record")
    if values is not None and record is not None:
        # gate 151 N6: one source only, so the record never says "values" while a record file was also given.
        raise TrustRefusal("T1 takes typed values or a printed record, not both")
    if values is not None:
        return (values[0], values[1]), None
    if record is not None:
        try:
            raw = Path(record).read_bytes()
        except OSError as exc:
            raise TrustRefusal(f"the T1 record cannot be read: {type(exc).__name__}") from exc
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise TrustRefusal("the T1 record is not UTF-8 text") from exc
        return parse_t1_record(text), hashlib.sha256(raw).hexdigest()
    return None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m horizon.v1.trust", description="Trust checks of CHECKS A.")
    commands = parser.add_subparsers(dest="cmd")
    one = commands.add_parser("t1", help="T1: compare the two printed sha256 values with the expected ones")
    one.add_argument("--values", nargs=2, metavar=("EXPORTER_SHA", "FORMAT_SHA"))
    one.add_argument("--record", type=Path, help="the printed record (sha256sum lines of the two files)")
    one.add_argument("--export", type=Path, required=True, help="E2Xr2: its manifest sha256 and its repair objects")
    one.add_argument("--out", type=Path, required=True)
    for name in CHECKS:
        sub = commands.add_parser(name.lower(), help=f"{name} of CHECKS A")
        sub.add_argument("--export", type=Path, required=True)
        sub.add_argument("--h", type=Path)
        sub.add_argument("--d", type=Path)
        sub.add_argument("--p3c", type=Path)
        sub.add_argument("--out", type=Path, required=True)
    every = commands.add_parser("all", help="T1 to T10 in order, one output file per check in the --out folder")
    every.add_argument("--export", type=Path, required=True)
    every.add_argument("--h", type=Path, required=True)
    every.add_argument("--d", type=Path, required=True)
    every.add_argument("--p3c", type=Path, required=True)
    # K5: --t1-values is declared only so that `all` can refuse it with its reason (T1 reads the printed record).
    every.add_argument("--t1-values", nargs=2, metavar=("EXPORTER_SHA", "FORMAT_SHA"), help="refused by `all`")
    every.add_argument("--t1-record", type=Path, help="the printed record (sha256sum lines of the two files)")
    every.add_argument("--out", type=Path, required=True, help="folder for T1.json to T10.json, new or empty")
    return parser


def _run_all(args: argparse.Namespace) -> int:
    # K7 (gate 150 N6): refuse before any check runs. A stale T*.json from an earlier run would be read by
    # run.trust_manifest_sha and hashed into the anchor beside the new ones.
    out = Path(args.out)
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise TrustRefusal(f"all needs an --out folder that does not exist or is empty: {out}")
    # K5 (gate 150 N3): T1 must read the printed record, so `all` refuses typed values.
    if args.t1_values is not None:
        raise TrustRefusal("all refuses --t1-values: T1 reads the printed record, give --t1-record")
    if args.t1_record is None:
        raise TrustRefusal("all needs --t1-record")
    inputs = Inputs(args.export, args.h, args.d, args.p3c)
    t1_input = _t1_input(args, "t1_values")
    if t1_input is None:
        raise TrustRefusal("all needs --t1-record")
    t1_values, record_sha256 = t1_input
    lines = run.banner_lines(_banner("all"))
    final = EXIT_PASSED
    for name in CHECK_ORDER:
        record = run_check(name, inputs, t1_values, record_sha256)
        run.write_json_atomic(Path(args.out) / f"{name}.json", record)
        lines.append(f"{name}: {record['passed']}")
        if record["passed"] is True:
            continue
        final = _exit_code(record["passed"])
        # A "False" verdict stops. After T6 or T6b only a difference outside the repaired rows stops (draft 17), a
        # record without the count is taken as such a difference.
        outside = record["counts"].get("differences_outside_repaired_rows", 1)
        if record["passed"] is False or (name in _STOP_ON_EXPLANATION and outside > 0):
            lines.append(f"stopped at {name}")
            break
    print("\n".join(lines))
    return final


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else EXIT_REFUSED
    if args.cmd is None:
        sys.stderr.write("refused: no command given\n")
        return EXIT_REFUSED
    try:
        if args.cmd == "all":
            return _run_all(args)
        name = "T1" if args.cmd == "t1" else next(key for key in CHECKS if key.lower() == args.cmd)
        inputs = Inputs(args.export, getattr(args, "h", None), getattr(args, "d", None), getattr(args, "p3c", None))
        t1_input = _t1_input(args, "values") if name == "T1" else None
        record = run_check(name, inputs, *(t1_input or (None, None)))
        run.write_json_atomic(args.out, record)
        print("\n".join(run.banner_lines(record)))  # the record carries run.make_banner's fields (K1)
        print(run.dumps(record))
        return _exit_code(record["passed"])
    except TrustRefusal as exc:
        sys.stderr.write(f"refused: {exc}\n")
        return EXIT_REFUSED
    except Exception as exc:
        # Only the class: a message can carry a number.
        sys.stderr.write(f"error: {type(exc).__name__}\n")
        return EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
