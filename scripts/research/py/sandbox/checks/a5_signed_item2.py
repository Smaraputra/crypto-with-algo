"""Amendment 5 check: the signed item 2 of the changed scan reproduces the stored `scan.json` of a closed module.

SANDBOX, exploration, no claim. Build brief 38, section 7 (A5.6 of the amendment text).

    python -m sandbox.checks.a5_signed_item2 --scan-json PATH [PATH ...]

For every cell of a stored scan record whose item 2 figure holds the seven inputs (`observedSharpe`, `days`,
`skewness`, `kurtosis`, `lam`, `numTrials`, `programCount`), the command calls `sandbox.scan.item_2_from_moments` with
those inputs, and compares `probability`, `benchmark`, `sharpeMinusBenchmark`,
`probabilityAtProgramCount`, `benchmarkAtProgramCount` and the outcome with the stored ones. Floats are compared with
`math.isclose(rel_tol=1e-12, abs_tol=0.0)`. A stored null is the record's form of a number that is not finite, so it
equals a recomputed NaN or infinity and differs from a recomputed finite number.

It opens only the files it is given. It reads no parquet file and no bar, and it imports nothing that reads data. Per
file it prints the study, the number of cells compared, the number equal, the number of cells it skipped (no item 2,
and item 2 without the seven inputs), the largest relative difference between a stored and a recomputed figure, and
the record ids of at most 20 cells that differ with the keys that differ. It prints no figure. Exit 0 when every cell
of every file is equal, 1 when a cell differs or when no cell of a file was compared, 2 when a file cannot be read or
has another shape than the scan record.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sandbox import scan

INPUT_KEYS = ("observedSharpe", "days", "skewness", "kurtosis", "lam", "numTrials", "programCount")
FIGURE_KEYS = (
    "probability",
    "benchmark",
    "sharpeMinusBenchmark",
    "probabilityAtProgramCount",
    "benchmarkAtProgramCount",
)
MAX_LISTED = 20
REL_TOL = 1e-12
ITEM_KEY = "2"


class ShapeError(Exception):
    """A file that cannot be read or is not a scan record: the message is one line and holds no figure."""


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _number(value: Any) -> float:
    """A stored input as a float. A null is the record's form of a number that is not finite, so it reads as NaN."""
    if value is None:
        return math.nan
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ShapeError("an item 2 input is not a number")
    return float(value)


def read_cells(path: Path) -> tuple[str, list[Mapping[str, Any]]]:
    """The study name and the cell records of a stored `scan.json`. Refuses a file of another shape."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ShapeError(f"cannot be read as JSON ({type(exc).__name__})") from exc
    if not isinstance(payload, dict):
        raise ShapeError("not a scan record: the top level is not an object")
    study, cells = payload.get("study"), payload.get("cells")
    if not isinstance(study, str) or not isinstance(cells, list):
        raise ShapeError("not a scan record: it holds no study name or no list of cells")
    for cell in cells:
        if not isinstance(cell, dict) or not isinstance(cell.get("recordId"), str):
            raise ShapeError("not a scan record: a cell holds no record id")
        if not isinstance(cell.get("items"), dict):
            raise ShapeError("not a scan record: a cell holds no items")
        item = cell["items"].get(ITEM_KEY)
        if item is not None and (
            not isinstance(item, dict) or not isinstance(item.get("figure"), dict) or "outcome" not in item
        ):
            raise ShapeError("not a scan record: item 2 of a cell holds no figure or no outcome")
    return study, cells


def same_number(stored: Any, recomputed: float) -> bool:
    """A stored figure against the recomputed one: equal within `REL_TOL`, and null or not finite equals not finite."""
    if stored is None or (isinstance(stored, float) and not math.isfinite(stored)):
        return not math.isfinite(recomputed)
    if isinstance(stored, bool) or not isinstance(stored, (int, float)):
        return False
    if not math.isfinite(recomputed):
        return False
    return math.isclose(stored, recomputed, rel_tol=REL_TOL, abs_tol=0.0)


def relative_difference(stored: Any, recomputed: float) -> float:
    """The relative difference of two finite numbers, 0.0 when either is not a finite number or both are zero."""
    if isinstance(stored, bool) or not isinstance(stored, (int, float)):
        return 0.0
    if not math.isfinite(stored) or not math.isfinite(recomputed):
        return 0.0
    scale = max(abs(stored), abs(recomputed))
    return 0.0 if scale == 0.0 else abs(stored - recomputed) / scale


def differing_keys(stored: Mapping[str, Any]) -> tuple[list[str], float] | None:
    """The keys of one stored item 2 that the signed call does not reproduce, and the largest relative difference of
    its compared figures. None when the item holds no inputs."""
    figure = stored["figure"]
    if any(key not in figure for key in INPUT_KEYS):
        return None
    days, trials, program_count = figure["days"], figure["numTrials"], figure["programCount"]
    if not (_whole(days) and _whole(trials) and _whole(program_count)):
        raise ShapeError("an item 2 count is not a whole number")
    try:
        item, _ = scan.item_2_from_moments(
            _number(figure["observedSharpe"]),
            days,
            _number(figure["skewness"]),
            _number(figure["kurtosis"]),
            _number(figure["lam"]),
            trials,
            program_count,
        )
    except (ValueError, ZeroDivisionError, scan.ScanError):
        return ["recompute"], 0.0
    keys = [key for key in FIGURE_KEYS if key not in figure or not same_number(figure[key], item.figure[key])]
    largest = max(relative_difference(figure.get(key), item.figure[key]) for key in FIGURE_KEYS)
    if stored["outcome"] != item.outcome:
        keys.append("outcome")
    return keys, largest


@dataclass
class FileResult:
    """What the check found in one file: the cells compared, the cells that differ (record id and keys), the cells
    it skipped, split into those with no item 2 and those whose item 2 lacks the seven inputs, and the largest
    relative difference between a stored and a recomputed figure."""

    study: str
    compared: int = 0
    different: list[tuple[str, list[str]]] = field(default_factory=list)
    no_item: int = 0
    no_inputs: int = 0
    largest: float = 0.0


def check_file(path: Path) -> FileResult:
    """Compare every cell of one stored scan record that holds the seven inputs of item 2."""
    study, cells = read_cells(path)
    result = FileResult(study)
    for cell in cells:
        stored = cell["items"].get(ITEM_KEY)
        if stored is None:
            result.no_item += 1
            continue
        found = differing_keys(stored)
        if found is None:
            result.no_inputs += 1
            continue
        keys, largest = found
        result.compared += 1
        result.largest = max(result.largest, largest)
        if keys:
            result.different.append((cell["recordId"], keys))
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.checks.a5_signed_item2")
    parser.add_argument("--scan-json", nargs="+", required=True, metavar="PATH")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    refused = False
    differs = False
    for name in args.scan_json:
        try:
            result = check_file(Path(name))
        except ShapeError as exc:
            print(f"refused: {name}: {exc}", file=sys.stderr)
            refused = True
            continue
        different = result.different
        print(
            f"{name}: study {result.study}, cells compared {result.compared}, equal {result.compared - len(different)}"
        )
        print(f"  cells skipped: no item 2 {result.no_item}, item 2 without the seven inputs {result.no_inputs}")
        print(f"  largest relative difference of a compared figure: {result.largest:.3e}")
        for record_id, keys in different[:MAX_LISTED]:
            print(f"  differs: {record_id}: {', '.join(keys)}")
        if len(different) > MAX_LISTED:
            print(f"  and {len(different) - MAX_LISTED} more")
        if result.compared == 0:
            print("  no cell was compared, so nothing is checked")
        differs = differs or bool(different) or result.compared == 0
    if refused:
        return 2
    return 1 if differs else 0


if __name__ == "__main__":
    raise SystemExit(main())
