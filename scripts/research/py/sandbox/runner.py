"""The sandbox's only entry point. SANDBOX, exploration, no claim.

A study is a module under `sandbox.` with three functions: `plan(context)` returns the records it will
log, `causal_cases(context)` returns the feature builders to check for look-ahead, and
`run(context, planned)` computes them. The runner refuses code whose commit is not named, refuses a study
that scores anything without a look-ahead check, writes an intent line before the study runs, computes each
null p value, writes the report and appends one line per record to `runs.jsonl`. A study that fails is
logged as failed for every planned record and is still charged. The charge rule is in `sandbox.runlog`.

    python -m sandbox.runner --study sandbox.studies.NAME --config CONFIG.json --out OUT
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import importlib
import json
import math
import os
import re
import secrets
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

import r4
from r4 import data as r4_data
from r4 import stats as r4_stats
from sandbox import EXPLORE_END, EXPLORE_END_MS, HISTORY_END, bars, causality, runlog
from sandbox.series import as_ms

INPUTS = (
    "price-ohlcv",
    "volume-taker-flow",
    "funding-premium",
    "open-interest-positioning",
    "order-book-quotes",
    "trades-tape",
    "liquidations",
    "account-identity",
    "events-news",
    "volatility",
    "cross-venue-spread",
    "composite",
    "synthetic-control",
)
HORIZONS = ("lt-1m", "1m-15m", "1h", "4h-8h", "1d", "ge-1w", "mixed")
TARGETS = (
    "direction",
    "relative-rank",
    "volatility-state",
    "carry-spread",
    "event-return",
    "execution-cost",
    "control",
)
DATASET_KINDS = ("export", "sums", "file")
MIN_NULL_DRAWS = 100
OUTSIDE_DATASETS = "outside-datasets"
REVISION_FILE = Path(__file__).with_name("REVISION")

_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_RECORD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_MAX_ERROR_CHARS = 500


class RunnerError(Exception):
    """Raised when sandbox runner validation or execution fails."""


@dataclass(frozen=True)
class Planned:
    """One planned log record declared by a study."""

    record_id: str
    kind: str
    universe: str
    span: tuple[int, int]
    input: str
    horizon: str
    target: str
    configurations: int


@dataclass(frozen=True)
class Year:
    """Yearly breakdown for one segment of a trial or control record."""

    year: int
    n: int
    gross: float | None
    net: float | None


@dataclass(frozen=True)
class Segment:
    """Scored segment of a trial or control record.

    Null p-values are one-tailed where a larger statistic is better.
    """

    label: str
    years: tuple[Year, ...] = ()
    gross: float | None = None
    net: float | None = None
    observed: float | None = None
    null_draws: object = None
    null_name: str | None = None
    extra: dict[str, float | None] = field(default_factory=dict)


@dataclass(frozen=True)
class Result:
    """Computed output for one planned record."""

    record_id: str
    cost: str | None = None
    segments: tuple[Segment, ...] = ()
    notes: str = ""


@dataclass(frozen=True)
class StudyOutput:
    """Complete output returned by a study's `run` function."""

    results: list[Result]
    sections: list[str] = field(default_factory=list)
    artifacts: list[str] = field(default_factory=list)
    # Printed at the top of the report, before any record: what a reader must know to read the tables.
    header: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Context:
    """Execution context passed to a study's plan, causal_cases, and run functions."""

    config: dict[str, Any]
    study: str
    commit: str
    config_hash: str
    datasets: tuple[dict[str, str], ...]
    paths: dict[str, Path]
    include_holdout_a: bool
    include_lockbox: bool
    seed: int
    run_dir: Path


@dataclass(frozen=True)
class RunRecord:
    """Outcome of a single sandbox runner execution."""

    run_id: str
    run_dir: Path
    rows: list[dict[str, Any]]


def _is_int(value: object) -> bool:
    return isinstance(value, (int, np.integer)) and not isinstance(value, (bool, np.bool_))


def _is_plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_number(value: object) -> bool:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, float, np.integer, np.floating)):
        return False
    return math.isfinite(float(value))


def _format_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _ms_to_iso(ms: int) -> str:
    dt = _EPOCH_UTC + timedelta(milliseconds=int(ms))
    rem = int(ms) % 1000
    if rem == 0:
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{rem:03d}Z"


def _fmt_number(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.6g}"


def _fmt_optional(value: object) -> str:
    if value is None:
        return "n/a"
    return str(value)


def read_commit(revision_file: str | os.PathLike[str] = REVISION_FILE) -> str:
    """Read and validate the 40-character lowercase hex commit SHA from REVISION."""
    path = Path(revision_file)
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise RunnerError("the tree this code was synced from is not named") from exc

    commit = content.strip()
    if not _COMMIT_RE.fullmatch(commit):
        raise RunnerError("the tree this code was synced from is not named")
    return commit


def validate_config(config: object) -> None:
    """Validate study configuration structure, types, dataset entries, and JSON serialisability."""
    if not isinstance(config, dict):
        raise RunnerError(f"config must be a dict, got {type(config).__name__}")

    for flag in ("include_holdout_a", "include_lockbox"):
        if flag not in config or type(config[flag]) is not bool:
            raise RunnerError(f"config[{flag!r}] must be a bool")

    if "seed" not in config or not _is_plain_int(config["seed"]) or config["seed"] < 0:
        raise RunnerError("config['seed'] must be a non-negative int")

    datasets = config.get("datasets")
    if not isinstance(datasets, list) or not datasets:
        raise RunnerError("config['datasets'] must be a non-empty list")

    seen_ids: set[str] = set()
    for idx, entry in enumerate(datasets):
        if not isinstance(entry, dict):
            raise RunnerError(f"config['datasets'][{idx}] must be a dict")
        if set(entry.keys()) != {"id", "path", "kind"}:
            raise RunnerError(f"config['datasets'][{idx}] must have exactly keys 'id', 'path', 'kind'")
        for key in ("id", "path", "kind"):
            if not isinstance(entry[key], str) or not entry[key]:
                raise RunnerError(f"config['datasets'][{idx}][{key!r}] must be a non-empty str")
        if entry["kind"] not in DATASET_KINDS:
            raise RunnerError(f"config['datasets'][{idx}]['kind'] unknown: {entry['kind']!r}")
        if entry["id"] in seen_ids:
            raise RunnerError(f"Duplicate dataset id: {entry['id']!r}")
        seen_ids.add(entry["id"])

    try:
        json.dumps(config, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise RunnerError(f"config must be JSON-serialisable without NaN or Inf: {exc}") from exc


def config_hash(config: dict[str, Any]) -> str:
    """Compute canonical sha256 hex digest of config with datasets reduced to sorted (id, kind)."""
    validate_config(config)
    reduced = dict(config)
    reduced["datasets"] = sorted(
        ({"id": entry["id"], "kind": entry["kind"]} for entry in config["datasets"]),
        key=lambda item: item["id"],
    )
    payload = json.dumps(reduced, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest().lower()


def fingerprint(datasets: Sequence[dict[str, Any]]) -> list[dict[str, str]]:
    """Verify and hash each configured dataset, returning [{'id', 'sha256'}] sorted by id."""
    if not isinstance(datasets, Sequence) or isinstance(datasets, (str, bytes)):
        raise RunnerError("datasets must be a sequence of dataset dicts")

    results: list[dict[str, str]] = []
    for entry in sorted(datasets, key=lambda d: str(d.get("id", ""))):
        if not isinstance(entry, dict):
            raise RunnerError("Each dataset entry must be a dict")
        ds_id = entry.get("id")
        ds_path = entry.get("path")
        ds_kind = entry.get("kind")
        if not isinstance(ds_id, str) or not ds_id:
            raise RunnerError("Dataset entry missing valid 'id'")
        if not isinstance(ds_path, str) or not ds_path:
            raise RunnerError(f"Dataset {ds_id!r} missing valid 'path'")
        if ds_kind not in DATASET_KINDS:
            raise RunnerError(f"Dataset {ds_id!r} has unknown kind {ds_kind!r}")

        path = Path(ds_path)
        if not path.exists():
            raise RunnerError(f"Dataset {ds_id!r} path does not exist: {path}")

        if ds_kind == "export":
            if not path.is_dir():
                raise RunnerError(f"Export dataset {ds_id!r} path is not a directory: {path}")
            try:
                ok, mismatches = r4_data.verify_manifest(path)
                manifest = r4_data.load_manifest(path)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise RunnerError(f"Export dataset {ds_id!r} manifest unreadable: {exc}") from exc
            if not ok:
                sample = ", ".join(mismatches[:5])
                extra = f" (+{len(mismatches) - 5} more)" if len(mismatches) > 5 else ""
                raise RunnerError(f"Export dataset {ds_id!r} failed manifest check: {sample}{extra}")
            sha = manifest.get("datasetHash")
            if not isinstance(sha, str) or not sha:
                raise RunnerError(f"Export dataset {ds_id!r} manifest missing 'datasetHash'")
        elif ds_kind == "sums":
            sums_file = path / "SHA256SUMS" if path.is_dir() else path
            if not sums_file.is_file():
                raise RunnerError(f"Sums dataset {ds_id!r} missing SHA256SUMS file: {sums_file}")
            sha = r4_data.sha256_file(sums_file)
        else:
            if not path.is_file():
                raise RunnerError(f"File dataset {ds_id!r} is not a file: {path}")
            sha = r4_data.sha256_file(path)

        results.append({"id": ds_id, "sha256": sha})
    return results


def r4_digest() -> str:
    """Compute sha256 over all *.py files under the imported r4 package in sorted POSIX path order."""
    r4_file = getattr(r4, "__file__", None)
    r4_dir = Path(r4_file).resolve().parent if r4_file is not None else Path(next(iter(r4.__path__))).resolve()

    hasher = hashlib.sha256()
    py_files = sorted(r4_dir.rglob("*.py"), key=lambda p: p.relative_to(r4_dir).as_posix())
    for py_path in py_files:
        if not py_path.is_file():
            continue
        rel_posix = py_path.relative_to(r4_dir).as_posix().encode("utf-8")
        hasher.update(rel_posix)
        hasher.update(b"\x00")
        hasher.update(py_path.read_bytes())
        hasher.update(b"\x00")
    return hasher.hexdigest().lower()


def validate_plan(planned: Sequence[Planned]) -> None:
    """Validate a study's planned record list."""
    if not isinstance(planned, list) or not planned:
        raise RunnerError("plan(context) must return a non-empty list of Planned")

    seen_ids: set[str] = set()
    for idx, item in enumerate(planned):
        if not isinstance(item, Planned):
            raise RunnerError(f"planned[{idx}] must be a Planned instance")
        if not isinstance(item.record_id, str) or not _RECORD_ID_RE.fullmatch(item.record_id):
            raise RunnerError(f"Invalid record_id {item.record_id!r}")
        if item.record_id in seen_ids:
            raise RunnerError(f"Duplicate record_id {item.record_id!r}")
        seen_ids.add(item.record_id)

        if not isinstance(item.kind, str) or item.kind not in runlog.KINDS:
            raise RunnerError(f"Record {item.record_id!r}: unknown kind {item.kind!r}")
        if not isinstance(item.universe, str) or not item.universe:
            raise RunnerError(f"Record {item.record_id!r}: universe must be a non-empty str")

        if not isinstance(item.span, (tuple, list)) or len(item.span) != 2:
            raise RunnerError(f"Record {item.record_id!r}: span must be a 2-tuple of ints in ms")
        if not all(_is_int(v) for v in item.span):
            raise RunnerError(f"Record {item.record_id!r}: span entries must be ints in ms")
        try:
            span_ms = as_ms([int(item.span[0]), int(item.span[1])], "span")
        except ValueError as exc:
            raise RunnerError(f"Record {item.record_id!r}: invalid span: {exc}") from exc
        if int(span_ms[0]) >= int(span_ms[1]):
            raise RunnerError(f"Record {item.record_id!r}: span start must be < end")
        if int(span_ms[1]) > EXPLORE_END_MS:
            raise RunnerError(
                f"Record {item.record_id!r}: span ends after EXPLORE_END ({EXPLORE_END}), the span after it is sealed"
            )

        if not isinstance(item.input, str) or item.input not in INPUTS:
            raise RunnerError(f"Record {item.record_id!r}: unknown input {item.input!r}")
        if not isinstance(item.horizon, str) or item.horizon not in HORIZONS:
            raise RunnerError(f"Record {item.record_id!r}: unknown horizon {item.horizon!r}")
        if not isinstance(item.target, str) or item.target not in TARGETS:
            raise RunnerError(f"Record {item.record_id!r}: unknown target {item.target!r}")
        if (item.kind == "control") != (item.target == "control"):
            raise RunnerError(f"Record {item.record_id!r}: kind 'control' requires target 'control' and vice versa")

        if not _is_plain_int(item.configurations):
            raise RunnerError(f"Record {item.record_id!r}: configurations must be an int")
        if item.kind == "descriptive":
            if item.configurations != 0:
                raise RunnerError(f"Record {item.record_id!r}: descriptive configurations must be 0")
        elif item.configurations < 1:
            raise RunnerError(f"Record {item.record_id!r}: {item.kind} configurations must be >= 1")


def _validate_null_draws(null_draws: object, where: str) -> np.ndarray:
    """Validate null_draws as a 1-D finite numeric array with at least MIN_NULL_DRAWS elements."""
    if null_draws is None or isinstance(null_draws, (str, bytes, bytearray, dict, set)):
        raise RunnerError(f"{where}: null_draws must be a 1-D array of finite numbers")

    if isinstance(null_draws, Sequence):
        if len(null_draws) < MIN_NULL_DRAWS:
            raise RunnerError(f"{where}: null_draws must have at least {MIN_NULL_DRAWS} draws, got {len(null_draws)}")
        values: list[float] = []
        for elem in null_draws:
            if not _is_finite_number(elem):
                raise RunnerError(f"{where}: null_draws contains non-numeric or non-finite value")
            values.append(float(elem))
        return np.asarray(values, dtype=np.float64)

    arr = np.asarray(null_draws)
    if arr.ndim != 1 or arr.size < MIN_NULL_DRAWS:
        raise RunnerError(f"{where}: null_draws must be 1-D with at least {MIN_NULL_DRAWS} draws")
    if np.issubdtype(arr.dtype, np.bool_):
        raise RunnerError(f"{where}: null_draws must not be boolean")
    if np.issubdtype(arr.dtype, np.integer):
        return arr.astype(np.float64)
    if np.issubdtype(arr.dtype, np.floating):
        if not np.isfinite(arr).all():
            raise RunnerError(f"{where}: null_draws contains non-finite values")
        return arr.astype(np.float64, copy=False)
    raise RunnerError(f"{where}: null_draws must contain numeric values, got {arr.dtype}")


def _validate_segment(seg: Segment, *, kind: str, record_id: str) -> None:
    where = f"Record {record_id!r}, segment {getattr(seg, 'label', '<invalid>')!r}"
    if not isinstance(seg, Segment):
        raise RunnerError(f"Record {record_id!r}: segment must be a Segment instance")
    if not isinstance(seg.label, str) or not seg.label:
        raise RunnerError(f"Record {record_id!r}: segment label must be a non-empty str")
    if not isinstance(seg.years, (tuple, list)):
        raise RunnerError(f"{where}: years must be a tuple or list")
    if not isinstance(seg.extra, dict):
        raise RunnerError(f"{where}: extra must be a dict")

    for ek, ev in seg.extra.items():
        if not isinstance(ek, str) or not ek:
            raise RunnerError(f"{where}: extra keys must be non-empty strings")
        if ev is not None and not _is_finite_number(ev):
            raise RunnerError(f"{where}: extra[{ek!r}] must be a finite number or None")

    seen_years: set[int] = set()
    total_n = 0
    for yr in seg.years:
        if not isinstance(yr, Year):
            raise RunnerError(f"{where}: year entry must be a Year instance")
        if not _is_int(yr.year):
            raise RunnerError(f"{where}: year must be an int")
        yr_int = int(yr.year)
        if yr_int in seen_years:
            raise RunnerError(f"{where}: duplicate year {yr_int}")
        seen_years.add(yr_int)
        if not _is_int(yr.n) or int(yr.n) < 0:
            raise RunnerError(f"{where}: year {yr_int} n must be an int >= 0")
        total_n += int(yr.n)
        if yr.gross is not None and not _is_finite_number(yr.gross):
            raise RunnerError(f"{where}: year {yr_int} gross must be finite or None")
        if yr.net is not None and not _is_finite_number(yr.net):
            raise RunnerError(f"{where}: year {yr_int} net must be finite or None")

    if total_n == 0:
        if (
            seg.gross is not None
            or seg.net is not None
            or seg.observed is not None
            or seg.null_draws is not None
            or seg.null_name is not None
        ):
            raise RunnerError(
                f"{where}: gross, net, observed, null_draws, and null_name must all be None when sum(n) == 0"
            )
        return

    if not seg.years:
        raise RunnerError(f"{where}: years must be non-empty when scored")
    if not _is_finite_number(seg.gross) or not _is_finite_number(seg.net):
        raise RunnerError(f"{where}: gross and net must be finite numbers when sum(n) > 0")

    if kind == "control":
        has_any = seg.observed is not None or seg.null_draws is not None or seg.null_name is not None
        if not has_any:
            return
        if seg.observed is None or seg.null_draws is None or seg.null_name is None:
            raise RunnerError(f"{where}: control must provide all or none of observed, null_draws, null_name")

    if not _is_finite_number(seg.observed):
        raise RunnerError(f"{where}: observed must be a finite number")
    if not isinstance(seg.null_name, str) or not seg.null_name:
        raise RunnerError(f"{where}: null_name must be a non-empty str")
    _validate_null_draws(seg.null_draws, where)


def validate_results(planned: Sequence[Planned], results: Sequence[Result]) -> None:
    """Validate study results against the planned records."""
    if not isinstance(results, (list, tuple)):
        raise RunnerError("StudyOutput.results must be a list or tuple of Result")

    by_id: dict[str, Result] = {}
    for res in results:
        if not isinstance(res, Result):
            raise RunnerError(f"Expected Result instance, got {type(res).__name__}")
        if res.record_id in by_id:
            raise RunnerError(f"Duplicate result for record_id {res.record_id!r}")
        if not isinstance(res.notes, str):
            raise RunnerError(f"Record {res.record_id!r}: notes must be a str")
        by_id[res.record_id] = res

    planned_ids = {item.record_id for item in planned}
    missing = [item.record_id for item in planned if item.record_id not in by_id]
    extra = [rid for rid in by_id if rid not in planned_ids]
    if missing or extra:
        raise RunnerError(f"Results do not match plan: missing={missing}, extra={extra}")

    for item in planned:
        res = by_id[item.record_id]
        if item.kind == "descriptive":
            if res.cost is not None:
                raise RunnerError(f"Descriptive record {item.record_id!r} must have cost None")
            if not isinstance(res.segments, (tuple, list)) or len(res.segments) != 0:
                raise RunnerError(f"Descriptive record {item.record_id!r} must have no segments")
            continue

        if not isinstance(res.cost, str) or not res.cost:
            raise RunnerError(f"Record {item.record_id!r}: cost must be a non-empty str")
        if not isinstance(res.segments, (tuple, list)) or not res.segments:
            raise RunnerError(f"Record {item.record_id!r}: must have at least one segment")

        seen_labels: set[str] = set()
        for seg in res.segments:
            _validate_segment(seg, kind=item.kind, record_id=item.record_id)
            if seg.label in seen_labels:
                raise RunnerError(f"Record {item.record_id!r}: duplicate segment label {seg.label!r}")
            seen_labels.add(seg.label)


def _segment_to_figure(seg: Segment) -> dict[str, Any]:
    """Convert a validated Segment into a JSON-safe figure dict and compute its one-tailed p-value."""
    if seg.observed is not None:
        null_arr = _validate_null_draws(seg.null_draws, f"Segment {seg.label!r}")
        obs_val = float(seg.observed)
        p_val: float | None = float(r4_stats.p_value(obs_val, null_arr))
        null_count: int | None = int(len(null_arr))
    else:
        obs_val = None
        p_val = None
        null_count = None

    return {
        "label": seg.label,
        "gross": float(seg.gross) if seg.gross is not None else None,
        "net": float(seg.net) if seg.net is not None else None,
        "observed": obs_val,
        "p": p_val,
        "nullName": seg.null_name,
        "nullDraws": null_count,
        "extra": {str(k): (float(v) if v is not None else None) for k, v in seg.extra.items()},
        "years": [
            {
                "year": int(yr.year),
                "n": int(yr.n),
                "gross": float(yr.gross) if yr.gross is not None else None,
                "net": float(yr.net) if yr.net is not None else None,
            }
            for yr in seg.years
        ],
    }


def _resolve_artifacts(run_dir: Path, artifacts: Sequence[str]) -> list[dict[str, Any]]:
    """Verify artifact paths remain inside run_dir and exist, returning metadata dicts."""
    if not isinstance(artifacts, (list, tuple)) or not all(isinstance(a, str) and a for a in artifacts):
        raise RunnerError("StudyOutput.artifacts must be a sequence of non-empty relative path strings")

    run_dir_resolved = run_dir.resolve()
    resolved_entries: list[dict[str, Any]] = []
    for rel in artifacts:
        rel_path = Path(rel)
        if rel_path.is_absolute():
            raise RunnerError(f"Artifact path must be relative to run_dir: {rel!r}")
        target = (run_dir / rel_path).resolve()
        try:
            rel_resolved = target.relative_to(run_dir_resolved)
        except ValueError as exc:
            raise RunnerError(f"Artifact path escapes the run folder: {rel!r}") from exc
        if target == run_dir_resolved or not target.is_file():
            raise RunnerError(f"Artifact does not exist or is not a file: {rel!r}")
        resolved_entries.append(
            {
                "path": rel_resolved.as_posix(),
                "sha256": r4_data.sha256_file(target),
                "bytes": int(target.stat().st_size),
            }
        )
    return resolved_entries


def _refused_by_dataset(refused: dict[str, int], paths: dict[str, Path]) -> dict[str, int]:
    """Counts by file path summed per configured dataset, every dataset named even at zero.

    Used for the rows refused at the history end, and for the rows and files of the sealed span.
    """
    roots = {ds_id: path.resolve() for ds_id, path in paths.items()}
    counts = {ds_id: 0 for ds_id in sorted(roots)}
    for file_path, count in refused.items():
        file = Path(file_path)
        owners = [ds_id for ds_id, root in roots.items() if file == root or root in file.parents]
        # The most specific folder wins. A file under no dataset is reported under its own name.
        owner = max(owners, key=lambda ds_id: len(roots[ds_id].parts)) if owners else OUTSIDE_DATASETS
        counts[owner] = counts.get(owner, 0) + count
    return counts


def _history_end_lines(after_end: dict[str, int], kinds: dict[str, str]) -> list[str]:
    """A pulled folder must hold no row past the history end, so any such row there is a defect."""
    return [
        f"PULL DEFECT: dataset {ds_id} holds {count} rows at or after {HISTORY_END}."
        for ds_id, count in after_end.items()
        if count and kinds.get(ds_id) == "sums"
    ]


def _sealed_lines(sealed_files: dict[str, int], sealed_rows: dict[str, int]) -> list[str]:
    """One line per dataset that holds sealed files or rows. Only the counts are printed, never their content."""
    return [
        f"SEALED: dataset {ds_id} holds {sealed_files.get(ds_id, 0)} files and {sealed_rows.get(ds_id, 0)} rows "
        f"from {EXPLORE_END} onward, not read (owner, 2026-12-02)."
        for ds_id in sorted(set(sealed_files) | set(sealed_rows))
        if sealed_files.get(ds_id, 0) or sealed_rows.get(ds_id, 0)
    ]


def _build_row(
    *,
    run_id: str,
    study_name: str,
    item: Planned,
    status: str,
    start_str: str,
    finished_str: str,
    commit: str,
    r4_sha: str,
    cfg_hash: str,
    datasets: list[dict[str, str]],
    include_holdout_a: bool,
    include_lockbox: bool,
    after_end: dict[str, int],
    cost: str | None,
    figures: list[dict[str, Any]],
    notes: str,
    error: str | None,
) -> dict[str, Any]:
    return {
        "mark": runlog.MARK,
        "runId": run_id,
        "recordId": item.record_id,
        "study": study_name,
        "kind": item.kind,
        "status": status,
        "time": start_str,
        "finished": finished_str,
        "commit": commit,
        "r4Digest": r4_sha,
        "configHash": cfg_hash,
        "datasets": [dict(d) for d in datasets],
        "include_holdout_a": include_holdout_a,
        "include_lockbox": include_lockbox,
        "exploreEnd": EXPLORE_END,
        "historyEnd": HISTORY_END,
        "afterEndRows": dict(after_end),
        "universe": item.universe,
        "span": [int(item.span[0]), int(item.span[1])],
        "input": item.input,
        "horizon": item.horizon,
        "target": item.target,
        "configurations": int(item.configurations),
        "cost": cost,
        "figures": figures,
        "notes": notes,
        "error": error,
    }


def _render_report(
    *,
    run_id: str,
    study_name: str,
    commit: str,
    r4_sha: str,
    cfg_hash: str,
    datasets: list[dict[str, str]],
    include_holdout_a: bool,
    include_lockbox: bool,
    after_end: dict[str, int],
    sealed_files: dict[str, int],
    sealed_rows: dict[str, int],
    kinds: dict[str, str],
    seed: int,
    planned: Sequence[Planned],
    rows: Sequence[dict[str, Any]],
    sections: Sequence[str],
    artifacts: Sequence[dict[str, Any]],
    header: Sequence[str] = (),
) -> str:
    lines: list[str] = [
        f"# Sandbox run {run_id}",
        "",
        runlog.MARK,
        "",
        "| Field | Value |",
        "| --- | --- |",
        f"| study | {study_name} |",
        f"| commit | {commit} |",
        f"| r4 digest | {r4_sha} |",
        f"| config hash | {cfg_hash} |",
    ]
    for ds in datasets:
        lines.append(f"| dataset:{ds['id']} | {ds['sha256']} |")
    lines.extend(
        [
            f"| include_holdout_a | {include_holdout_a} |",
            f"| include_lockbox | {include_lockbox} |",
            f"| explore end (exclusive) | {EXPLORE_END} |",
            f"| history end (exclusive) | {HISTORY_END} |",
            *(f"| rows refused at the history end: {ds_id} | {count} |" for ds_id, count in after_end.items()),
            f"| seed | {seed} |",
        ]
    )
    for note in [*_history_end_lines(after_end, kinds), *_sealed_lines(sealed_files, sealed_rows), *header]:
        lines.extend(["", note])

    for item, row in zip(planned, rows, strict=True):
        start_iso = _ms_to_iso(item.span[0])
        end_iso = _ms_to_iso(item.span[1])
        cost_str = _fmt_optional(row["cost"])
        lines.extend(
            [
                "",
                f"## {item.record_id}",
                "",
                f"kind={item.kind}, universe={item.universe}, span={start_iso}..{end_iso}, "
                f"input={item.input}, horizon={item.horizon}, target={item.target}, "
                f"configurations={item.configurations}, cost={cost_str}",
            ]
        )
        if row["notes"]:
            lines.extend(["", f"notes: {row['notes']}"])

        for fig in row["figures"]:
            lines.extend(
                [
                    "",
                    "| segment | gross | net | p | null | draws |",
                    "| --- | --- | --- | --- | --- | --- |",
                    f"| {fig['label']} | {_fmt_number(fig['gross'])} | {_fmt_number(fig['net'])} | "
                    f"{_fmt_number(fig['p'])} | {_fmt_optional(fig['nullName'])} | "
                    f"{_fmt_optional(fig['nullDraws'])} |",
                ]
            )
            if fig["extra"]:
                lines.extend(["", "| extra | value |", "| --- | --- |"])
                for ek, ev in fig["extra"].items():
                    lines.append(f"| {ek} | {_fmt_number(ev)} |")

            lines.extend(["", "| year | n | gross | net |", "| --- | --- | --- | --- |"])
            for yr in fig["years"]:
                lines.append(f"| {yr['year']} | {yr['n']} | {_fmt_number(yr['gross'])} | {_fmt_number(yr['net'])} |")

    for section in sections:
        lines.extend(["", section])

    lines.extend(["", "| path | sha256 | bytes |", "| --- | --- | --- |"])
    for art in artifacts:
        lines.append(f"| {art['path']} | {art['sha256']} | {art['bytes']} |")

    return "\n".join(lines) + "\n"


def _format_error(exc: BaseException) -> str:
    msg = str(exc)
    text = f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__
    return text[:_MAX_ERROR_CHARS]


def run_study(
    study: Any,
    study_name: str,
    config: dict[str, Any],
    out_root: str | os.PathLike[str],
    *,
    revision_file: str | os.PathLike[str] = REVISION_FILE,
    now: Callable[[], datetime] | None = None,
) -> RunRecord:
    """Validate inputs, check causality, charge the intent, execute the study, and log results."""
    commit = read_commit(revision_file)
    validate_config(config)
    datasets = fingerprint(config["datasets"])
    cfg_hash = config_hash(config)
    r4_sha = r4_digest()

    clock = now if now is not None else (lambda: datetime.now(UTC))
    start_utc = _format_utc(clock())
    start_str = start_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    run_id = f"{start_utc.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}"

    out_path = Path(out_root)
    run_dir = out_path / "runs" / study_name / run_id
    include_holdout_a = bool(config["include_holdout_a"])
    include_lockbox = bool(config["include_lockbox"])
    seed = int(config["seed"])

    context = Context(
        config=copy.deepcopy(config),
        study=study_name,
        commit=commit,
        config_hash=cfg_hash,
        datasets=tuple(dict(d) for d in datasets),
        paths={entry["id"]: Path(entry["path"]) for entry in config["datasets"]},
        include_holdout_a=include_holdout_a,
        include_lockbox=include_lockbox,
        seed=seed,
        run_dir=run_dir,
    )

    kinds = {entry["id"]: entry["kind"] for entry in config["datasets"]}
    bars.reset_refused_rows()  # plan and causal_cases may read data too
    planned = study.plan(context)
    validate_plan(planned)

    raw_cases = study.causal_cases(context)
    if raw_cases is None:
        raise RunnerError("causal_cases(context) must return an iterable of CausalCase")
    cases = list(raw_cases)
    if any(item.kind in runlog.CHARGED_KINDS for item in planned) and not cases:
        raise RunnerError("A study with trial or control records must provide at least one CausalCase")
    causality.check_all(cases, seed=context.seed)

    intent_row = {
        "mark": runlog.MARK,
        "runId": run_id,
        "time": start_str,
        "study": study_name,
        "configHash": cfg_hash,
        "commit": commit,
        "datasets": [dict(d) for d in datasets],
        "include_holdout_a": include_holdout_a,
        "include_lockbox": include_lockbox,
        "exploreEnd": EXPLORE_END,
        "historyEnd": HISTORY_END,
        "planned": [
            {"recordId": item.record_id, "kind": item.kind, "configurations": item.configurations} for item in planned
        ],
    }
    runlog.append_jsonl(out_path / runlog.INTENTS_FILE, [intent_row])

    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        study_output = study.run(context, planned)
        if not isinstance(study_output, StudyOutput):
            raise RunnerError(f"run(context, planned) must return StudyOutput, got {type(study_output).__name__}")
        validate_results(planned, study_output.results)

        for name in ("sections", "header"):
            texts = getattr(study_output, name)
            if not isinstance(texts, (list, tuple)) or not all(isinstance(s, str) for s in texts):
                raise RunnerError(f"StudyOutput.{name} must be a sequence of strings")

        artifact_entries = _resolve_artifacts(run_dir, study_output.artifacts)
        results_by_id = {res.record_id: res for res in study_output.results}
        finished_str = _format_utc(clock()).strftime("%Y-%m-%dT%H:%M:%SZ")
        after_end = _refused_by_dataset(bars.refused_rows(), context.paths)
        sealed_files = _refused_by_dataset(bars.sealed_files(), context.paths)
        sealed_rows = _refused_by_dataset(bars.sealed_rows(), context.paths)

        rows = [
            _build_row(
                run_id=run_id,
                study_name=study_name,
                item=item,
                status="ok",
                start_str=start_str,
                finished_str=finished_str,
                commit=commit,
                r4_sha=r4_sha,
                cfg_hash=cfg_hash,
                datasets=datasets,
                include_holdout_a=include_holdout_a,
                include_lockbox=include_lockbox,
                after_end=after_end,
                cost=results_by_id[item.record_id].cost,
                figures=[_segment_to_figure(seg) for seg in results_by_id[item.record_id].segments],
                notes=results_by_id[item.record_id].notes,
                error=None,
            )
            for item in planned
        ]

        report_text = _render_report(
            run_id=run_id,
            study_name=study_name,
            commit=commit,
            r4_sha=r4_sha,
            cfg_hash=cfg_hash,
            datasets=datasets,
            include_holdout_a=include_holdout_a,
            include_lockbox=include_lockbox,
            after_end=after_end,
            sealed_files=sealed_files,
            sealed_rows=sealed_rows,
            kinds=kinds,
            seed=seed,
            planned=planned,
            rows=rows,
            sections=study_output.sections,
            artifacts=artifact_entries,
            header=study_output.header,
        )
        (run_dir / "report.md").write_text(report_text, encoding="utf-8")

        result_payload = {
            "mark": runlog.MARK,
            "runId": run_id,
            "rows": rows,
            "artifacts": artifact_entries,
        }
        (run_dir / "result.json").write_text(
            json.dumps(result_payload, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )

        runlog.append_jsonl(out_path / runlog.RUNS_FILE, rows)
    except BaseException as exc:
        finished_str = _format_utc(clock()).strftime("%Y-%m-%dT%H:%M:%SZ")
        error_text = _format_error(exc)
        refused_so_far = _refused_by_dataset(bars.refused_rows(), context.paths)
        failed_rows = [
            _build_row(
                run_id=run_id,
                study_name=study_name,
                item=item,
                status="failed",
                start_str=start_str,
                finished_str=finished_str,
                commit=commit,
                r4_sha=r4_sha,
                cfg_hash=cfg_hash,
                datasets=datasets,
                include_holdout_a=include_holdout_a,
                include_lockbox=include_lockbox,
                after_end=refused_so_far,
                cost=None,
                figures=[],
                notes="",
                error=error_text,
            )
            for item in planned
        ]
        runlog.append_jsonl(out_path / runlog.RUNS_FILE, failed_rows)
        raise

    return RunRecord(run_id=run_id, run_dir=run_dir, rows=rows)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for running a sandbox study."""
    parser = argparse.ArgumentParser(prog="python -m sandbox.runner")
    parser.add_argument("--study", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    if not args.study.startswith("sandbox."):
        print(f"Study name must start with 'sandbox.', got {args.study!r}", file=sys.stderr)
        return 2

    study = importlib.import_module(args.study)
    for attr in ("plan", "causal_cases", "run"):
        if not callable(getattr(study, attr, None)):
            print(f"Study {args.study!r} must define callable {attr!r}", file=sys.stderr)
            return 2

    with open(args.config, encoding="utf-8") as handle:
        config = json.load(handle)

    try:
        record = run_study(study, args.study, config, Path(args.out))
    except (RunnerError, causality.CausalityError) as exc:
        print(str(exc), file=sys.stderr)
        return 2

    print(f"{record.run_id} {record.run_dir}")
    return 0


if __name__ == "__main__":
    # `-m` runs this file as `__main__`, while a study imports `sandbox.runner`. Calling the imported module
    # keeps one set of result classes, otherwise the runner refuses a study's own records.
    from sandbox import runner

    raise SystemExit(runner.main())
