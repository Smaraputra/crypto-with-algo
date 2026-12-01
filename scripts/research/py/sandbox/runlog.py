"""The sandbox run log and what is counted from it. SANDBOX, exploration, no claim.

`runs.jsonl` holds one line per logged record: a descriptive output, a trial or a control. `intents.jsonl`
holds one line per study execution, written before anything is scored, so a run that is killed half way is
still charged.

The ledger charge (rule of 2026-12-01) counts distinct keys, not lines. The key of a trial or control
record is (study, recordId, configHash, commit, dataset ids and hashes, include_holdout_a,
include_lockbox), so:

- an identical re-execution (same key), after a crash or as a repeat, counts once;
- a re-execution at another code commit counts again, a bug fix included, because its numbers can differ
  and someone looked at both;
- an unfinished intent counts, and a record with the same key that finishes later adds nothing to it.

A key is charged in the month in which it first appears. The funnel counts the same keys, one figure
segment at a time, from the latest finished line of each key.

Monthly charge and weekly funnel, run from `scripts/research/py`:

    python -m sandbox.runlog charge --out OUT --month 2026-12
    python -m sandbox.runlog funnel --out OUT --since 2026-12-01
"""

from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MARK = "SANDBOX, exploration, no claim"
RUNS_FILE = "runs.jsonl"
INTENTS_FILE = "intents.jsonl"
KINDS = ("descriptive", "trial", "control")
CHARGED_KINDS = ("trial", "control")
STATUSES = ("ok", "failed")
NULL_ALPHA = 0.05
CONTEXT_FIELDS = ("study", "configHash", "commit", "datasets", "include_holdout_a", "include_lockbox")

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:T|$)")

__all__ = [
    "CHARGED_KINDS",
    "CONTEXT_FIELDS",
    "INTENTS_FILE",
    "KINDS",
    "MARK",
    "NULL_ALPHA",
    "RUNS_FILE",
    "STATUSES",
    "Funnel",
    "LedgerCount",
    "append_jsonl",
    "format_charge",
    "format_funnel",
    "funnel",
    "ledger_count",
    "main",
    "read_jsonl",
]


@dataclass(frozen=True)
class LedgerCount:
    """Monthly charged configurations and log integrity counts."""

    month: str
    configurations: int
    trial_configurations: int
    control_configurations: int
    unfinished_run_ids: tuple[str, ...]
    bad_lines: int


@dataclass(frozen=True)
class Funnel:
    """Distinct trial and control keys first seen since a date, and how their figures met their nulls."""

    since: str
    charged_configurations: int
    records: int
    trial_configurations: int
    failed_records: int
    tests: int
    below_alpha: int
    expected_by_chance: float
    control_records: int
    control_tests: int
    control_below_alpha: int
    unfinished_run_ids: tuple[str, ...]
    bad_lines: int


@dataclass(frozen=True)
class _Entry:
    """One run line, or one planned record of an intent (`status` None)."""

    run_id: str
    record_id: str
    key: tuple[Any, ...]
    time: str
    kind: str
    configurations: int
    status: str | None
    figures: object


def append_jsonl(path: str | os.PathLike[str], rows: list[dict[str, Any]]) -> None:
    """Serialise rows and append them atomically under an exclusive file lock."""
    if not rows:
        return

    encoded_lines: list[bytes] = []
    for row in rows:
        if not isinstance(row, dict):
            raise TypeError(f"Expected dict row, got {type(row).__name__}")
        serialised = json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False)
        encoded_lines.append((serialised + "\n").encode("utf-8"))
    payload = b"".join(encoded_lines)

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "a+b") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            handle.seek(0, os.SEEK_END)
            if handle.tell() > 0:
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b"\n":
                    # Recover from a torn line so the new record starts on its own line.
                    handle.write(b"\n")
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def read_jsonl(path: str | os.PathLike[str]) -> tuple[list[dict[str, Any]], int]:
    """Read JSON object lines from a JSONL file, counting malformed or non-object lines."""
    target = Path(path)
    try:
        raw_file = open(target, "rb")
    except FileNotFoundError:
        return ([], 0)

    rows: list[dict[str, Any]] = []
    bad_lines = 0
    with raw_file:
        for raw_line in raw_file:
            if not raw_line.strip():
                continue
            try:
                text = raw_line.decode("utf-8")
                parsed = json.loads(text)
            except (UnicodeDecodeError, json.JSONDecodeError):
                bad_lines += 1
                continue
            if not isinstance(parsed, dict):
                bad_lines += 1
                continue
            rows.append(parsed)
    return (rows, bad_lines)


def _is_non_neg_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_valid_str(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def _require_fields(row: dict[str, Any], fields: Sequence[str], where: str) -> None:
    for field in fields:
        if field not in row:
            raise ValueError(f"{where}: missing {field!r}")


def _context_key(row: dict[str, Any], where: str) -> tuple[Any, ...]:
    """The part of the charge key that every record of one execution shares."""
    _require_fields(row, CONTEXT_FIELDS, where)
    for field in ("study", "configHash", "commit"):
        if not _is_valid_str(row[field]):
            raise ValueError(f"{where}: invalid {field!r}")
    datasets = row["datasets"]
    if not isinstance(datasets, list) or not all(
        isinstance(d, dict) and _is_valid_str(d.get("id")) and _is_valid_str(d.get("sha256")) for d in datasets
    ):
        raise ValueError(f"{where}: 'datasets' must be a list of objects with 'id' and 'sha256'")
    for field in ("include_holdout_a", "include_lockbox"):
        if type(row[field]) is not bool:
            raise ValueError(f"{where}: {field!r} must be true or false")
    return (
        row["study"],
        row["configHash"],
        row["commit"],
        tuple(sorted((d["id"], d["sha256"]) for d in datasets)),
        row["include_holdout_a"],
        row["include_lockbox"],
    )


def _record_fields(item: dict[str, Any], where: str) -> tuple[str, str, int]:
    _require_fields(item, ("recordId", "kind", "configurations"), where)
    record_id, kind, configurations = item["recordId"], item["kind"], item["configurations"]
    if not _is_valid_str(record_id):
        raise ValueError(f"{where}: invalid 'recordId'")
    if not isinstance(kind, str) or kind not in KINDS:
        raise ValueError(f"{where}: invalid 'kind' {kind!r}")
    if not _is_non_neg_int(configurations):
        raise ValueError(f"{where}: invalid 'configurations' {configurations!r}")
    return (record_id, kind, configurations)


def _where(file: str, row: dict[str, Any]) -> str:
    run_id = row.get("runId")
    return f"{file}, runId={run_id!r}" if isinstance(run_id, str) else f"{file}, runId=<missing>"


def _header(row: dict[str, Any], where: str) -> tuple[str, str]:
    _require_fields(row, ("runId", "time"), where)
    if not _is_valid_str(row["runId"]):
        raise ValueError(f"{where}: invalid 'runId'")
    if not isinstance(row["time"], str) or not _TIME_PREFIX_RE.match(row["time"]):
        raise ValueError(f"{where}: invalid 'time'")
    return (row["runId"], row["time"])


def _run_entry(row: dict[str, Any]) -> _Entry:
    where = _where(RUNS_FILE, row)
    run_id, time = _header(row, where)
    record_id, kind, configurations = _record_fields(row, where)
    status = row.get("status")
    if not isinstance(status, str) or status not in STATUSES:
        raise ValueError(f"{where}: invalid 'status' {status!r}")
    key = (record_id, *_context_key(row, where))
    return _Entry(run_id, record_id, key, time, kind, configurations, status, row.get("figures"))


def _planned_entries(row: dict[str, Any]) -> list[_Entry]:
    where = _where(INTENTS_FILE, row)
    run_id, time = _header(row, where)
    context = _context_key(row, where)
    planned = row.get("planned")
    if not isinstance(planned, list) or not all(isinstance(item, dict) for item in planned):
        raise ValueError(f"{where}: 'planned' must be a list of objects")
    entries = []
    for item in planned:
        record_id, kind, configurations = _record_fields(item, where)
        entries.append(_Entry(run_id, record_id, (record_id, *context), time, kind, configurations, None, None))
    return entries


def _load_logs(out_root: str | os.PathLike[str]) -> tuple[list[_Entry], list[_Entry], int]:
    """Validated run lines and planned records. A damaged record stops a count, it never shrinks it."""
    root = Path(out_root)
    run_rows, runs_bad = read_jsonl(root / RUNS_FILE)
    intent_rows, intents_bad = read_jsonl(root / INTENTS_FILE)

    runs = [_run_entry(row) for row in run_rows]
    seen: set[tuple[str, str]] = set()
    for entry in runs:
        pair = (entry.run_id, entry.record_id)
        if pair in seen:
            raise ValueError(f"{RUNS_FILE}: duplicate (runId, recordId) {pair!r}")
        seen.add(pair)
    planned = [entry for row in intent_rows for entry in _planned_entries(row)]

    shape: dict[tuple[Any, ...], tuple[str, int]] = {}
    for entry in (*runs, *planned):
        expected = shape.setdefault(entry.key, (entry.kind, entry.configurations))
        if expected != (entry.kind, entry.configurations):
            raise ValueError(
                f"record {entry.record_id!r} of run {entry.run_id!r} shares its key with another record "
                f"but differs in kind or configurations: {expected} against {(entry.kind, entry.configurations)}"
            )
    return (runs, planned, runs_bad + intents_bad)


def _first_seen(entries: Sequence[_Entry]) -> dict[tuple[Any, ...], _Entry]:
    first: dict[tuple[Any, ...], _Entry] = {}
    for entry in entries:
        held = first.get(entry.key)
        if held is None or entry.time < held.time:
            first[entry.key] = entry
    return first


def _unfinished(runs: Sequence[_Entry], planned: Sequence[_Entry]) -> list[_Entry]:
    finished = {entry.key for entry in runs}
    return [entry for entry in planned if entry.key not in finished and entry.kind in CHARGED_KINDS]


def ledger_count(out_root: str | os.PathLike[str], month: str) -> LedgerCount:
    """Configurations of the trial and control keys that first appear in a YYYY-MM month."""
    if not isinstance(month, str) or not _MONTH_RE.fullmatch(month):
        raise ValueError(f"month must match YYYY-MM, got {month!r}")

    runs, planned, bad_lines = _load_logs(out_root)
    new = [e for e in _first_seen((*runs, *planned)).values() if e.time.startswith(month)]
    trial = sum(e.configurations for e in new if e.kind == "trial")
    control = sum(e.configurations for e in new if e.kind == "control")
    unfinished = {e.run_id for e in _unfinished(runs, planned) if e.time.startswith(month)}

    return LedgerCount(
        month=month,
        configurations=trial + control,
        trial_configurations=trial,
        control_configurations=control,
        unfinished_run_ids=tuple(sorted(unfinished)),
        bad_lines=bad_lines,
    )


def _segment_p_values(entry: _Entry) -> list[float]:
    if entry.figures is None:
        return []
    if not isinstance(entry.figures, list):
        raise ValueError(f"{RUNS_FILE}: 'figures' must be a list for runId={entry.run_id!r}")
    values = []
    for figure in entry.figures:
        if not isinstance(figure, dict) or "p" not in figure:
            raise ValueError(f"{RUNS_FILE}: each figure must be an object with 'p' for runId={entry.run_id!r}")
        p = figure["p"]
        if p is None:
            continue
        if isinstance(p, bool) or not isinstance(p, (int, float)) or not math.isfinite(p):
            raise ValueError(f"{RUNS_FILE}: invalid figure 'p' {p!r} for runId={entry.run_id!r}")
        values.append(float(p))
    return values


def funnel(out_root: str | os.PathLike[str], since: str) -> Funnel:
    """Count the trial and control keys first seen on or after a YYYY-MM-DD date."""
    if not isinstance(since, str) or not _DATE_RE.fullmatch(since):
        raise ValueError(f"since must match YYYY-MM-DD, got {since!r}")

    runs, planned, bad_lines = _load_logs(out_root)
    new = [e for e in _first_seen((*runs, *planned)).values() if e.time[:10] >= since and e.kind in CHARGED_KINDS]

    latest_ok: dict[tuple[Any, ...], _Entry] = {}
    failed: set[tuple[Any, ...]] = set()
    for entry in runs:
        if entry.status == "failed":
            failed.add(entry.key)
        elif entry.key not in latest_ok or entry.time >= latest_ok[entry.key].time:
            latest_ok[entry.key] = entry

    totals = {kind: {"records": 0, "tests": 0, "below": 0} for kind in CHARGED_KINDS}
    failed_records = 0
    for entry in new:
        bucket = totals[entry.kind]
        bucket["records"] += 1
        result = latest_ok.get(entry.key)
        if result is None:
            failed_records += int(entry.kind == "trial" and entry.key in failed)
            continue
        values = _segment_p_values(result)
        bucket["tests"] += len(values)
        bucket["below"] += sum(1 for p in values if p <= NULL_ALPHA)

    trial, control = totals["trial"], totals["control"]
    unfinished = {e.run_id for e in _unfinished(runs, planned) if e.time[:10] >= since}
    return Funnel(
        since=since,
        charged_configurations=sum(e.configurations for e in new),
        records=trial["records"],
        trial_configurations=sum(e.configurations for e in new if e.kind == "trial"),
        failed_records=failed_records,
        tests=trial["tests"],
        below_alpha=trial["below"],
        expected_by_chance=NULL_ALPHA * trial["tests"],
        control_records=control["records"],
        control_tests=control["tests"],
        control_below_alpha=control["below"],
        unfinished_run_ids=tuple(sorted(unfinished)),
        bad_lines=bad_lines,
    )


def _check_line(unfinished: Sequence[str], bad_lines: int) -> list[str]:
    if not unfinished and not bad_lines:
        return []
    return ["", f"Check before charging: {len(unfinished)} unfinished run(s), {bad_lines} bad line(s)."]


def format_charge(result: LedgerCount) -> str:
    """Render a monthly ledger charge."""
    lines = [
        f"# Sandbox ledger charge {result.month}",
        "",
        MARK,
        "",
        f"ledger charge: {result.configurations} configurations "
        f"({result.trial_configurations} trial, {result.control_configurations} control)",
        f"unfinished runs: {', '.join(result.unfinished_run_ids) or 'none'}",
        f"bad lines: {result.bad_lines}",
        *_check_line(result.unfinished_run_ids, result.bad_lines),
    ]
    return "\n".join(lines)


def format_funnel(result: Funnel) -> str:
    """Render a funnel report. The ledger charge and the funnel are named apart: they count different things."""
    control_expected = NULL_ALPHA * result.control_tests
    lines = [
        f"# Sandbox funnel since {result.since}",
        "",
        MARK,
        "",
        f"ledger charge: {result.charged_configurations} configurations",
        f"funnel: {result.below_alpha} of {result.tests} segments at p <= {NULL_ALPHA}, "
        f"{result.expected_by_chance:.2f} expected by chance",
        f"controls: {result.control_below_alpha} of {result.control_tests} segments at p <= {NULL_ALPHA}, "
        f"{control_expected:.2f} expected by chance",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| trial records | {result.records} |",
        f"| trial configurations | {result.trial_configurations} |",
        f"| failed trial records | {result.failed_records} |",
        f"| control records | {result.control_records} |",
        f"| unfinished runs | {', '.join(result.unfinished_run_ids) or 'none'} |",
        f"| bad lines | {result.bad_lines} |",
        *_check_line(result.unfinished_run_ids, result.bad_lines),
    ]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """Print the monthly charge or the funnel. Exit 1 when a log holds an unreadable line."""
    parser = argparse.ArgumentParser(prog="python -m sandbox.runlog")
    commands = parser.add_subparsers(dest="command", required=True)
    charge = commands.add_parser("charge")
    charge.add_argument("--out", required=True)
    charge.add_argument("--month", required=True)
    report = commands.add_parser("funnel")
    report.add_argument("--out", required=True)
    report.add_argument("--since", required=True)
    args = parser.parse_args(argv)

    if args.command == "charge":
        result: LedgerCount | Funnel = ledger_count(args.out, args.month)
        print(format_charge(result))
    else:
        result = funnel(args.out, args.since)
        print(format_funnel(result))
    return 1 if result.bad_lines else 0


if __name__ == "__main__":
    raise SystemExit(main())
