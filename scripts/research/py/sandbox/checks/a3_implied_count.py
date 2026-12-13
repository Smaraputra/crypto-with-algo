"""The implied independent count of the cells of a closed module (section A.3 of Bailey and Lopez de Prado, 2014).

SANDBOX, exploration, no claim. Build brief 39. The command scores nothing and charges no trial.

    python -m sandbox.checks.a3_implied_count --out-root PATH --scan-json PATH --report PATH [--min-days 250]

`--scan-json` is the stored scan record of the module: the command reads only its keys `study` and `runId` (strings).
`--out-root` is the sandbox output root that holds `runs/<logged name>/<run id>`. `--report` is the JSON file to write:
the command refuses a path inside `--out-root` and an existing file, and writes the file with mode 600 through a
temporary file in the same folder and a rename.

Two parts. `load_series` does what the first half of the scan's run evaluation does, call for call and in the same
order, with the same refusals, after the two checks the scan makes on the run it picks (the run planned the charged
records of the registry): it verifies the run, reloads what the run read and builds the daily series of every cell
that has one. It judges no cell. `implied_count` is pure arithmetic on those series: the average pairwise
correlation `r` of the drift-free daily series of the cells on the days both hold, and the count
`n_hat = r + (1 - r) * M` of Bailey and Lopez de Prado (2014), section A.3.

Value discipline. No figure goes to the terminal: the command prints the path of the report and the line
"count written", nothing else. A refusal prints one line "count refused: <reason>" to stderr and exits 2. Any other
error prints "count failed: <type of the error>" with no message and no traceback, because the message of an error can
hold a figure of the run, and exits 2. The report holds no record id and no value of a series. A refusal line is
the refusal of this command or of the study's reader, in the reader's own words: it can name a record id or a count
of lines of the run, and it holds no value of a series.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from sandbox import runner, scan

MARK = "SANDBOX, exploration, no claim"
WHAT = "implied independent count, Bailey and Lopez de Prado (2014) section A.3"
DEFAULT_MIN_DAYS = 250
SKIP_REASONS = ("not a trial", "no row", "timeframe not loaded", "no series")
DROP_REASONS = ("short", "not finite", "no variance")
UNRELIABLE_NOTE = "UNRELIABLE: M is close to the number of days"
QUANTILE_POINTS = (0.0, 0.25, 0.5, 0.75, 1.0)
QUANTILE_KEYS = ("correlationMin", "correlationQ25", "correlationMedian", "correlationQ75", "correlationMax")
REPORT_MODE = 0o600


def load_series(out_root: Path, study: str, run_id: str) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    """The daily series of the cells of one complete run, and the counts of the cells that were skipped by reason.

    Returns `(kept, skipped)`. `kept` maps a record id to `{"timeframe", "days", "drift_free"}`, in the order of the
    registry. `skipped` maps each of `SKIP_REASONS` to a count. The delay arm and the baseline series are not built.
    """
    spec = scan.STUDIES.get(study)
    if spec is None:
        raise scan.ScanError("the study is not registered in the scan")
    if not spec.reader:
        raise scan.ScanError("the study has no reader, and this command reads only the studies that have one")
    picked = [run for run in scan.complete_runs(out_root, spec.logged_name) if run.run_id == run_id]
    if len(picked) != 1:
        raise scan.ScanError("the run id is not the id of exactly one complete run of the study")
    run = picked[0]
    if run.planned_configurations != spec.planned_cells or run.planned_ids != spec.charged_ids:
        raise scan.ScanError("the run did not plan the charged records of the registry, so the scan would refuse it")

    run_dir = out_root / "runs" / spec.logged_name / run.run_id
    reader = importlib.import_module(spec.reader)
    reader.verify_artifacts(run_dir, run)

    config = spec.config_of(run_dir)
    try:
        hashed = runner.config_hash(config)
    except runner.RunnerError as exc:
        raise scan.ScanError(f"the config of run {run.run_id} is not a valid config ({type(exc).__name__})") from exc
    if hashed != run.config_hash:
        raise scan.ScanError(f"the config printed in the report of run {run.run_id} does not give its configHash")
    try:
        datasets = runner.fingerprint(config["datasets"])
    except runner.RunnerError as exc:
        raise scan.ScanError(f"dataset fingerprint of run {run.run_id} failed ({type(exc).__name__})") from exc
    recorded = [dict(entry) for entry in run.rows[0]["datasets"]]
    if datasets != recorded:
        changed = sorted({d["id"] for d in datasets} ^ {d["id"] for d in recorded}) or [
            d["id"] for d, r in zip(datasets, recorded, strict=True) if d != r
        ]
        raise scan.ScanError(f"the datasets {changed} do not have the fingerprints that run {run.run_id} recorded")

    market = spec.load(config, run.rows[0])
    rows = {str(row["recordId"]): row for row in run.rows}
    series_of = reader.series_reader(run_dir, market, rows)
    if any(cell.record_id not in rows for cell in spec.cells):
        raise scan.ScanError(f"run {run.run_id} has no row for a cell of the registry")
    judged = reader.judged_rows(rows)

    kept: dict[str, dict[str, Any]] = {}
    skipped = dict.fromkeys(SKIP_REASONS, 0)
    for cell in spec.cells:
        row = judged.get(cell.record_id)
        if row is None:
            skipped["no row"] += 1
        elif row.get("kind") != "trial":
            skipped["not a trial"] += 1
        elif cell.timeframe not in market.bars:
            skipped["timeframe not loaded"] += 1
        elif not any(fig.get("label") == "perp" for fig in row.get("figures", [])):
            # The run holds no perp segment for this cell, so the scan reads no series of it.
            skipped["no series"] += 1
        else:
            series = series_of(cell.record_id, cell.timeframe)
            if not series.has_series:
                skipped["no series"] += 1
                continue
            kept[cell.record_id] = {
                "timeframe": cell.timeframe,
                "days": np.array(series.days, dtype=np.int64),
                "drift_free": np.array(series.drift_free, dtype=np.float64),
            }
    return kept, skipped


def implied_count(series: Mapping[str, Mapping[str, Any]], min_days: int = DEFAULT_MIN_DAYS) -> dict[str, Any]:
    """The implied independent count of the cells of `series`: `{record id: {"days", "drift_free", ...}}`.

    `days` are the UTC day starts in ms (increasing, unique) and `drift_free` the daily values, of the same length.
    A cell is dropped when it has fewer than `min_days` days, a value that is not finite, or no variance. A pair of
    cells is dropped when it has fewer than `min_days` common days, or no variance on its common days. Raises
    `scan.ScanError` when fewer than two cells are left or no pair is left.
    """
    if isinstance(min_days, bool) or not isinstance(min_days, int) or min_days < 2:
        raise scan.ScanError("min-days must be a whole number of at least 2")
    dropped_cells = dict.fromkeys(DROP_REASONS, 0)
    kept_days: list[np.ndarray] = []
    kept_values: list[np.ndarray] = []
    for entry in series.values():
        days = np.asarray(entry["days"], dtype=np.int64)
        values = np.asarray(entry["drift_free"], dtype=np.float64)
        if days.ndim != 1 or values.shape != days.shape:
            raise scan.ScanError("a series has days and values of different shape")
        if len(days) > 1 and not bool(np.all(np.diff(days) > 0)):
            raise scan.ScanError("the days of a series are not increasing and unique")
        if len(days) < min_days:
            dropped_cells["short"] += 1
        elif not bool(np.all(np.isfinite(values))):
            dropped_cells["not finite"] += 1
        elif values.max() == values.min():
            dropped_cells["no variance"] += 1
        else:
            kept_days.append(days)
            kept_values.append(values)
    cells = len(kept_days)
    if cells < 2:
        raise scan.ScanError("fewer than 2 cells are left after the drops")

    union = np.unique(np.concatenate(kept_days))
    table = np.full((len(union), cells), np.nan)
    for column, (days, values) in enumerate(zip(kept_days, kept_values, strict=True)):
        table[np.searchsorted(union, days), column] = values
    held = (~np.isnan(table)).astype(np.float64)
    common = held.T @ held
    corr = pd.DataFrame(table).corr(min_periods=min_days).to_numpy()

    upper = np.triu_indices(cells, k=1)
    pair_corr = corr[upper]
    pair_days = common[upper]
    short = pair_days < min_days
    usable = ~short & np.isfinite(pair_corr)
    kept_corr = pair_corr[usable]
    if len(kept_corr) == 0:
        raise scan.ScanError("no pair of cells is left after the drops")

    r = float(np.mean(kept_corr))
    points = np.quantile(kept_corr, QUANTILE_POINTS)
    lengths = [len(days) for days in kept_days]
    result: dict[str, Any] = {
        "cells": cells,
        "droppedCells": dropped_cells,
        "pairs": int(len(kept_corr)),
        "pairsDroppedShort": int(np.count_nonzero(short)),
        "pairsDroppedNoVariance": int(np.count_nonzero(~short & ~np.isfinite(pair_corr))),
        "averageCorrelation": r,
        "impliedIndependentCount": r + (1 - r) * cells,
    }
    for key, point in zip(QUANTILE_KEYS, points, strict=True):
        result[key] = float(point)
    result["shortestDays"] = min(lengths)
    result["longestDays"] = max(lengths)
    return result


def build_report(
    study: str,
    run_id: str,
    kept: Mapping[str, Mapping[str, Any]],
    skipped: Mapping[str, int],
    min_days: int = DEFAULT_MIN_DAYS,
) -> dict[str, Any]:
    """The report of one run: the count over all kept cells and the count by timeframe."""
    overall = implied_count(kept, min_days)
    by_timeframe: dict[str, Any] = {}
    not_counted: dict[str, int] = {}
    for timeframe in sorted({entry["timeframe"] for entry in kept.values()}):
        subset = {key: entry for key, entry in kept.items() if entry["timeframe"] == timeframe}
        if len(subset) < 2:
            not_counted[timeframe] = len(subset)
            continue
        try:
            by_timeframe[timeframe] = implied_count(subset, min_days)
        except scan.ScanError:
            not_counted[timeframe] = len(subset)
    unreliable = overall["cells"] * 2 > overall["shortestDays"]
    report: dict[str, Any] = {
        "mark": MARK,
        "what": WHAT,
        "study": study,
        "runId": run_id,
        "minDays": min_days,
        "skippedCells": {reason: int(skipped[reason]) for reason in SKIP_REASONS},
        "all": overall,
        "byTimeframe": by_timeframe,
    }
    if not_counted:
        report["byTimeframeSkipped"] = not_counted
    report["unreliable"] = unreliable
    report["note"] = UNRELIABLE_NOTE if unreliable else ""
    return report


def read_scan_record(path: Path) -> tuple[str, str]:
    """The `study` and `runId` of a stored scan record. Refuses a file without them."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise scan.ScanError(f"the scan record cannot be read as JSON ({type(exc).__name__})") from exc
    if not isinstance(payload, dict):
        raise scan.ScanError("the scan record is not a JSON object")
    study, run_id = payload.get("study"), payload.get("runId")
    if not isinstance(study, str) or not study or not isinstance(run_id, str) or not run_id:
        raise scan.ScanError("the scan record holds no study name or no run id")
    return study, run_id


def check_report_path(out_root: Path, report: Path) -> None:
    """Refuses a report inside the output root, an existing report and a report whose folder does not exist."""
    target = report.resolve()
    root = out_root.resolve()
    if target == root or root in target.parents:
        raise scan.ScanError("the report must not be written inside the output root")
    if report.exists() or report.is_symlink():
        raise scan.ScanError("the report file exists already")
    if not report.parent.is_dir():
        raise scan.ScanError("the folder of the report does not exist")


def write_report(report: Path, payload: Mapping[str, Any]) -> None:
    """Writes the report with mode 600 through a temporary file in its folder and a rename."""
    text = json.dumps(payload, indent=2, allow_nan=False) + "\n"
    if report.exists() or report.is_symlink():
        raise scan.ScanError("the report file exists already")
    handle, name = tempfile.mkstemp(dir=report.parent, prefix=".a3_implied_count_", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.chmod(name, REPORT_MODE)
        os.replace(name, report)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.checks.a3_implied_count")
    parser.add_argument("--out-root", required=True, metavar="PATH")
    parser.add_argument("--scan-json", required=True, metavar="PATH")
    parser.add_argument("--report", required=True, metavar="PATH")
    parser.add_argument("--min-days", type=int, default=DEFAULT_MIN_DAYS, metavar="N")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    out_root, report = Path(args.out_root), Path(args.report)
    try:
        if args.min_days < 2:
            raise scan.ScanError("min-days must be a whole number of at least 2")
        study, run_id = read_scan_record(Path(args.scan_json))
        check_report_path(out_root, report)
        kept, skipped = load_series(out_root, study, run_id)
        payload = build_report(study, run_id, kept, skipped, args.min_days)
        write_report(report, payload)
    except scan.ScanError as exc:
        print(f"count refused: {' '.join(str(exc).split())}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"count failed: {type(exc).__name__}", file=sys.stderr)
        return 2
    print(args.report)
    print("count written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
