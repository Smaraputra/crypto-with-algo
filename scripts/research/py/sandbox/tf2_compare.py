"""The comparison of study TF2 with its rebuild. It says equal or not equal and never shows a figure.

SANDBOX, exploration, no claim.

    python -m sandbox.tf2_compare --study DIR --rebuild DIR

The words of the study brief (`tf2/TF2-taker-flow-spot-2018-2019-draft4.md`, "Order of work", step 6), of build brief 65
(part C, "The comparison") and of `tf2/artifact-format.md` govern. Both folders stay closed until this command says
equal on every line, so nothing it prints may tell a reader what is in them: it prints fixed words, dates and the names
of books and pairs. It does not name the outcome, because the p of the study run decides it, and it does not say which
limit it used for a p.

Exit 0 when every line says equal, 1 when one says not equal, 2 on bad input.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

LOOKBACKS = (1, 3, 7, 14, 30)  # study brief, "The rule, unchanged"
STALE = 3  # study brief, "Line 3": fifteen stale books, three to a lookback
# `tf2/artifact-format.md`: the order of the books.
BOOKS = tuple(name for L in LOOKBACKS for name in (f"L{L}", *(f"L{L}-s{n}" for n in range(1, STALE + 1))))

JSON_FILE = "tf2.json"
DAILY_FILE = "tf2-daily.csv"
WEIGHTS_FILE = "tf2-weights.csv"
DAILY_HEADER = ["day", "line1", "line2", "line3"]
WEIGHTS_HEADER = ["day", "book", "symbol", "weight"]

# Study brief, "Order of work", step 6.
TOL_DAY = 1e-9
TOL_AVERAGE = 1e-8
TOL_T = 1e-6
P_LOW = 0.10
TOL_P_LOW = 0.01
TOL_P_HIGH = 0.03
TOL_WEIGHT = 1e-9  # build brief 65, "The comparison"

EQUAL, NOT_EQUAL = "equal", "not equal"
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_PAIR = re.compile(r"[A-Z0-9]+BTC")


class BadInput(ValueError):
    """A folder that cannot be compared. The message names the folder and the file and holds no value."""


@dataclass(frozen=True)
class Outputs:
    """The three files of one folder. `daily` maps a day to lines 1 and 3, `weights` a day to book and pair."""

    first_day: str
    last_day: str
    averages: tuple[float, float]
    ts: tuple[float, float]
    ps: tuple[float, float]
    daily: Mapping[str, tuple[float, float]]
    weights: Mapping[str, Mapping[tuple[str, str], float]]


# 1. Reading


def _number(text: object, where: str) -> float:
    """A finite number given as a JSON number or as text."""
    if isinstance(text, bool) or not isinstance(text, (int, float, str)):
        raise BadInput(f"{where}: a field that is no number")
    try:
        value = float(text)
    except ValueError:
        raise BadInput(f"{where}: a field that is no number") from None
    if not math.isfinite(value):
        raise BadInput(f"{where}: a number that is not finite")
    return value


def _day(text: object, where: str) -> str:
    if not isinstance(text, str) or not _DAY.fullmatch(text):
        raise BadInput(f"{where}: a field that is no day")
    try:
        date.fromisoformat(text)
    except ValueError:
        raise BadInput(f"{where}: a field that is no day") from None
    return text


def _rows(path: Path, header: list[str], where: str) -> list[list[str]]:
    try:
        with path.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.reader(handle))
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise BadInput(f"{where}: cannot be read ({type(exc).__name__})") from None
    if not rows or rows[0] != header:
        raise BadInput(f"{where}: another header")
    if any(len(row) != len(header) for row in rows):
        raise BadInput(f"{where}: a row with another number of fields")
    return rows[1:]


def _summary(path: Path, where: str) -> dict[str, Any]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BadInput(f"{where}: cannot be read ({type(exc).__name__})") from None
    if not isinstance(document, dict):
        raise BadInput(f"{where}: no JSON object")
    return document


def _figure(document: Mapping[str, Any], line: str, name: str, where: str) -> float:
    block = document.get(line)
    if not isinstance(block, dict) or name not in block:
        raise BadInput(f"{where}: {line} has no {name}")
    return _number(block[name], where)


def _read_daily(path: Path, where: str) -> dict[str, tuple[float, float]]:
    daily: dict[str, tuple[float, float]] = {}
    before = ""
    for day, line1, line2, line3 in _rows(path, DAILY_HEADER, where):
        if _day(day, where) <= before:
            raise BadInput(f"{where}: the days do not rise")
        before = day
        _number(line2, where)
        daily[day] = (_number(line1, where), _number(line3, where))
    return daily


def _read_weights(path: Path, where: str) -> dict[str, dict[tuple[str, str], float]]:
    weights: dict[str, dict[tuple[str, str], float]] = {}
    for day, name, pair, weight in _rows(path, WEIGHTS_HEADER, where):
        if name not in BOOKS:
            raise BadInput(f"{where}: a book that TF2 does not have")
        if not _PAIR.fullmatch(pair):
            raise BadInput(f"{where}: a field that is no pair")
        of_day = weights.setdefault(_day(day, where), {})
        if (name, pair) in of_day:
            raise BadInput(f"{where}: two rows for one day, book and pair")
        of_day[(name, pair)] = _number(weight, where)
    return weights


def read_outputs(folder: Path, label: str) -> Outputs:
    """The three files of a folder, refused when they do not fit together."""
    where = f"{JSON_FILE} of the {label}"
    document = _summary(folder / JSON_FILE, where)
    # CHOICE: the study adds the key `outcome`, the rebuild writes no further key (`tf2/artifact-format.md`). So the
    # study compared with itself or a copy, and two swapped folders, are refused, also when a container mounts one
    # folder at two paths. Only the presence of the key is tested, its value is not read.
    if ("outcome" in document) != (label == "study"):
        raise BadInput(f"{where}: not the file of the {label}")
    first_day, last_day = _day(document.get("firstDay"), where), _day(document.get("lastDay"), where)
    averages, ts, ps = (
        (_figure(document, "line1", name, where), _figure(document, "line3", name, where))
        for name in ("yearlyAverage", "t", "p")
    )
    # CHOICE: a p of exactly zero is compared like any other. Refusing it would tell the reader that it is zero.
    if not all(0.0 <= p <= 1.0 for p in ps):
        raise BadInput(f"{where}: a p outside 0 and 1")
    where = f"{DAILY_FILE} of the {label}"
    daily = _read_daily(folder / DAILY_FILE, where)
    days = (date.fromisoformat(last_day) - date.fromisoformat(first_day)).days + 1
    # CHOICE: a folder whose daily file does not hold every day from its own first to its own last day is no result.
    if (
        not daily
        or min(daily) != first_day
        or max(daily) != last_day
        or len(daily) != days
        or document.get("days") != days
    ):
        raise BadInput(f"{where}: not the days of {JSON_FILE}")
    where = f"{WEIGHTS_FILE} of the {label}"
    weights = _read_weights(folder / WEIGHTS_FILE, where)
    if not weights or not set(weights) <= set(daily):
        raise BadInput(f"{where}: not the days of {JSON_FILE}")
    return Outputs(first_day, last_day, averages, ts, ps, daily, weights)


# 2. Comparing


def _word(same: bool) -> str:
    return EQUAL if same else NOT_EQUAL


def first_difference(study: Outputs, rebuild: Outputs, column: int) -> str | None:
    """The first day on which a line differs, or that one of the two does not hold."""
    for day in sorted({*study.daily, *rebuild.daily}):
        if day not in study.daily or day not in rebuild.daily:
            return day
        if not abs(study.daily[day][column] - rebuild.daily[day][column]) <= TOL_DAY:
            return day
    return None


def first_weight(study: Outputs, rebuild: Outputs, day: str) -> str:
    """The first book and pair whose weight differs on a day. A weight without a row is zero."""
    ours, theirs = study.weights.get(day, {}), rebuild.weights.get(day, {})
    for name, pair in sorted({*ours, *theirs}, key=lambda key: (BOOKS.index(key[0]), key[1])):
        if not abs(ours.get((name, pair), 0.0) - theirs.get((name, pair), 0.0)) <= TOL_WEIGHT:
            return f"book {name} pair {pair}"
    return "weights equal"


def _p_equal(study_p: float, rebuild_p: float) -> bool:
    return abs(study_p - rebuild_p) <= (TOL_P_LOW if study_p <= P_LOW else TOL_P_HIGH)


def compare(study: Outputs, rebuild: Outputs) -> tuple[bool, list[str]]:
    """Whether every line is equal, and the lines to print."""
    answers = [
        ("first day", study.first_day == rebuild.first_day),
        ("last day", study.last_day == rebuild.last_day),
    ]
    differences: dict[str, str] = {}
    for column, name in enumerate(("line 1 by day", "line 3 by day")):
        day = first_difference(study, rebuild, column)
        answers.append((name, day is None))
        if day is not None:
            differences[name] = f"first difference {day} {first_weight(study, rebuild, day)}"
    for what, ours, theirs, limit in (
        ("average", study.averages, rebuild.averages, TOL_AVERAGE),
        ("t", study.ts, rebuild.ts, TOL_T),
    ):
        for column, line in enumerate((1, 3)):
            answers.append((f"{what} of line {line}", abs(ours[column] - theirs[column]) <= limit))
    for column, line in enumerate((1, 3)):
        answers.append((f"p of line {line}", _p_equal(study.ps[column], rebuild.ps[column])))
    printed: list[str] = []
    for name, same in answers:
        printed.append(f"{name} {_word(same)}")
        if name in differences:
            printed.append(differences[name])
    return all(same for _, same in answers), printed


# 3. The command


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.tf2_compare")
    parser.add_argument("--study", required=True, help="the folder of the study run")
    parser.add_argument("--rebuild", required=True, help="the folder of the rebuild")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    study, rebuild = Path(args.study), Path(args.rebuild)
    try:
        # CHOICE: one folder given twice would say equal on every line, so it is refused.
        if study.resolve() == rebuild.resolve():
            raise BadInput("the two folders are the same")
        same, printed = compare(read_outputs(study, "study"), read_outputs(rebuild, "rebuild"))
    except BadInput as exc:
        print(f"bad input: {exc}", file=sys.stderr)
        return 2
    print("\n".join(printed))
    return 0 if same else 1


if __name__ == "__main__":
    raise SystemExit(main())
