"""PM1 gap-cause check: where and why the top-trader position ratio is empty (build brief 60a).

SANDBOX, exploration, no claim.

    python -m sandbox.checks.pm1_gaps --um-metrics DIR --out DIR

PM1's Stage 0 found that about 28 percent of the 4h bars of the study span have no reading of `topTraderPositionRatio`
on every one of the ten signal coins. The metrics reader is positional and never compares a header, so two causes are
open: the archive's field 5 is empty for some dates (a data fact), or the files of some dates have another column order
or header (a reader defect). This command tells them apart and gives the dates. For each coin it counts, on the span
rows of the coin's frame, where the ratio is not usable (by month and in stretches), what the other five metrics columns
hold in the same rows, and the shape of the span's raw files (the header text, the field counts and the kind of fields
5 and 6, grouped by shape). It reads no price and computes no return, no score and no rank, charges no ledger line and
is not a trial.

Value discipline. Nothing printed or written holds a value of a metrics column, a price, a ratio of data values or the
text of a data field. Only counts, times, period names, coin names, kind names, header text and hashes are written, and
no number in `pm1-gaps.json` is a float. The header text is the only text of a file that is written, and it holds column
names. The counts go to files: the success message names the files and their hashes and prints no count. A failure line
names the step, the coin, the class of the exception and code locations (file base names and line numbers), never a
value, a message or a path of a data file.

The seal. Every frame is read through `studies.c1m_carry_positioning.read_metrics_frames`, which leaves the locked files
and the files of a sealed period unopened and cuts every row at or after the end of exploration. The raw files of part C
are the files of the same cleaned file list whose period starts inside the span and is not sealed, so the locked files
are never opened. A row of such a file timed at or after the end of exploration is counted and nothing else is read from
it. A period of one of the coins that starts at or after the end of the sandbox's history refuses the run before any
data file is opened. The module lists no folder and holds no folder name of a pull: a pull is identified by the dataset
of its plan.
"""

from __future__ import annotations

import argparse
import math
import os
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from sandbox import EXPLORE_END_MS, bars, pulls, pz1_reading
from sandbox.checks import pz1_readings
from sandbox.studies import c1m_carry_positioning

SCHEMA = "pm1-gaps-1"
MARKING = pz1_readings.MARKING
OUTPUT_NAMES = ("pm1-gaps.json", "pm1-gaps.md", "pm1-gaps.log")
NONE_TEXT = "none"
DATASET = "um-metrics"
LONG_STRETCH_ROWS = 288
MAX_LONG_STRETCHES = 200
MAX_RUNS = 200
DAY_MS = 86_400_000
KINDS = ("empty", "quotedEmpty", "number", "other")
COLUMNS = bars._ARCHIVE_METRICS_FLOAT_COLUMNS
TTP = pz1_reading.COLUMNS[1]
FIELD_TTP = 5
FIELD_GLOBAL = 6
QUOTED_EMPTY = '""'


# ---------------------------------------------------------------------------------------------------------------------
# Part A and B: the span rows of one coin's frame
# ---------------------------------------------------------------------------------------------------------------------


def _month_index(times_ms: np.ndarray) -> np.ndarray:
    """The whole months since 1970-01 of an int64 array of times in ms."""
    return times_ms.astype("datetime64[ms]").astype("datetime64[M]").astype(np.int64)


def _month_text(index: int) -> str:
    return f"{1970 + index // 12:04d}-{index % 12 + 1:02d}"


def span_months() -> tuple[int, list[str]]:
    """The month index of the first month of the span and the names of every month of the span, read at call time."""
    first = int(_month_index(np.array([pz1_reading.FIRST_OPEN_MS], dtype=np.int64))[0])
    last = int(_month_index(np.array([EXPLORE_END_MS - 1], dtype=np.int64))[0])
    return first, [_month_text(index) for index in range(first, last + 1)]


def stretches_of(
    times: np.ndarray, invalid: np.ndarray, *, long_rows: int = LONG_STRETCH_ROWS, max_long: int = MAX_LONG_STRETCHES
) -> dict[str, Any]:
    """The maximal runs of consecutive true values of `invalid`, for rows at `times` (sorted, one entry per row).

    `stretches` is the count of all runs, `shortStretches` the count of those with fewer than `long_rows` rows, and
    `longStretches` lists the others in time order, cut at `max_long` entries with `stretchesCut` true.
    """
    padded = np.concatenate(([False], invalid, [False]))
    edges = np.flatnonzero(padded[1:] != padded[:-1])
    starts = edges[0::2]
    ends = edges[1::2]
    lengths = ends - starts
    long_index = np.flatnonzero(lengths >= long_rows)
    listed = [
        {
            "first": pz1_readings._utc(int(times[starts[i]])),
            "last": pz1_readings._utc(int(times[ends[i] - 1])),
            "rows": int(lengths[i]),
        }
        for i in long_index[:max_long]
    ]
    return {
        "stretches": int(lengths.size),
        "shortStretches": int(lengths.size - long_index.size),
        "longStretches": listed,
        "stretchesCut": bool(long_index.size > max_long),
    }


def where_empty(times: np.ndarray, ttp_valid: np.ndarray) -> dict[str, Any]:
    """Part A: the span rows, the rows with an unusable ratio, the same by month and the stretches of such rows."""
    invalid = ~ttp_valid
    first_month, names = span_months()
    month_of = _month_index(times) - first_month
    rows_by_month = np.bincount(month_of, minlength=len(names))
    invalid_by_month = np.bincount(month_of[invalid], minlength=len(names))
    block: dict[str, Any] = {
        "rowsInSpan": int(times.size),
        "rowsTtpInvalid": int(invalid.sum()),
        "months": [
            {"month": name, "rows": int(rows_by_month[i]), "ttpInvalid": int(invalid_by_month[i])}
            for i, name in enumerate(names)
        ],
    }
    block.update(stretches_of(times, invalid))
    return block


def other_columns(valid: Mapping[str, np.ndarray], ttp_valid: np.ndarray) -> dict[str, dict[str, int]]:
    """Part B: for each metrics column, the rows with a usable value among the span rows where the ratio is unusable
    and among those where it is usable."""
    return {
        name: {
            "whereTtpInvalid": int(valid[name][~ttp_valid].sum()),
            "whereTtpValid": int(valid[name][ttp_valid].sum()),
        }
        for name in COLUMNS
    }


def gap_blocks(frame: pd.DataFrame) -> tuple[dict[str, Any], dict[str, dict[str, int]]]:
    """Parts A and B of one coin from its metrics frame. A value is usable when it is finite and above zero."""
    times_all = frame["time"].to_numpy(dtype=np.int64)
    in_span = (times_all >= pz1_reading.FIRST_OPEN_MS) & (times_all < EXPLORE_END_MS)
    valid = {name: pz1_reading._is_valid(frame[name].to_numpy(dtype=np.float64)[in_span]) for name in COLUMNS}
    times = times_all[in_span]
    return where_empty(times, valid[TTP]), other_columns(valid, valid[TTP])


# ---------------------------------------------------------------------------------------------------------------------
# Part C: the shape of the raw files
# ---------------------------------------------------------------------------------------------------------------------


def field_kind(fields: Sequence[str], index: int) -> str:
    """The kind of one stripped field: "empty", "quotedEmpty" (two double quotes), "number" (a finite float) or "other"
    (anything else, a missing field included). The text of the field is never kept."""
    if index >= len(fields):
        return "other"
    text = fields[index]
    if text == "":
        return "empty"
    if text == QUOTED_EMPTY:
        return "quotedEmpty"
    try:
        number = float(text)
    except ValueError:
        return "other"
    return "number" if math.isfinite(number) else "other"


@dataclass
class FileScan:
    """What one raw file shows: its header text or "none", its field counts, the kinds of fields 5 and 6, the rows."""

    header: str = NONE_TEXT
    field_counts: set[int] = field(default_factory=set)
    kinds5: Counter[str] = field(default_factory=Counter)
    kinds6: Counter[str] = field(default_factory=Counter)
    rows: int = 0
    cut_rows: int = 0

    def shape(self) -> tuple[str, tuple[int, ...], tuple[str, ...], tuple[str, ...]]:
        return self.header, tuple(sorted(self.field_counts)), tuple(sorted(self.kinds5)), tuple(sorted(self.kinds6))


def scan_lines(lines: Sequence[str]) -> FileScan:
    """The scan of the lines of one file, split and stripped as `bars._iter_data_rows` does. A row timed at or after the
    end of exploration is counted in `cut_rows` and nothing else is read from it."""
    scan = FileScan()
    seen_first = False
    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            continue
        fields = [part.strip() for part in stripped.split(",")]
        if not seen_first:
            seen_first = True
            if bars._is_header_first_field(fields[0]):
                scan.header = stripped
                continue
        if bars.parse_archive_time(fields[0]) >= EXPLORE_END_MS:
            scan.cut_rows += 1
            continue
        scan.rows += 1
        scan.field_counts.add(len(fields))
        scan.kinds5[field_kind(fields, FIELD_TTP)] += 1
        scan.kinds6[field_kind(fields, FIELD_GLOBAL)] += 1
    return scan


def _is_next_day(previous: str, period: str) -> bool:
    """True when both periods are days and `period` is the day after `previous`. A month period is never adjacent."""
    if pulls._period_rank(previous) != 1 or pulls._period_rank(period) != 1:
        return False
    return pulls._period_start_ms(period) - pulls._period_start_ms(previous) == DAY_MS


@dataclass
class ShapeGroup:
    """The files of one shape, with the runs of consecutive days they cover (gate 125 finding 1: the first and last
    period alone do not tie a shape to the dates of a stretch)."""

    first_period: str
    last_period: str
    files: int = 0
    rows: int = 0
    cut_rows: int = 0
    kinds5: Counter[str] = field(default_factory=Counter)
    kinds6: Counter[str] = field(default_factory=Counter)
    runs: list[dict[str, Any]] = field(default_factory=list)

    def add(self, period: str, scan: FileScan) -> None:
        if self.runs and _is_next_day(self.runs[-1]["last"], period):
            self.runs[-1]["last"] = period
            self.runs[-1]["files"] += 1
        else:
            self.runs.append({"first": period, "last": period, "files": 1})
        self.last_period = period
        self.files += 1
        self.rows += scan.rows
        self.cut_rows += scan.cut_rows
        self.kinds5.update(scan.kinds5)
        self.kinds6.update(scan.kinds6)


def span_files(cleaned: pulls.Pull, symbol: str) -> list[tuple[str, str]]:
    """The (period, key) entries of the coin whose period starts inside the span and is not sealed, in period order."""
    first = pz1_reading.FIRST_OPEN_MS
    kept = [
        (period, key)
        for period, key in cleaned.files[symbol]
        if first <= pulls._period_start_ms(period) < EXPLORE_END_MS and not pulls._is_sealed_period(period)
    ]
    return sorted(kept, key=lambda entry: (pulls._period_start_ms(entry[0]), entry[0], entry[1]))


def shapes_block(cleaned: pulls.Pull, symbol: str) -> dict[str, Any]:
    """Part C: the files of the span grouped by shape, in the order of each group's first period."""
    groups: dict[tuple[str, tuple[int, ...], tuple[str, ...], tuple[str, ...]], ShapeGroup] = {}
    files_read = 0
    cut_rows = 0
    for period, key in span_files(cleaned, symbol):
        scan = scan_lines(bars._read_archive_text_lines(pulls._zip_path(cleaned.directory, key)))
        group = groups.setdefault(scan.shape(), ShapeGroup(first_period=period, last_period=period))
        group.add(period, scan)
        files_read += 1
        cut_rows += scan.cut_rows
    listed = [
        {
            "header": header,
            "fieldCounts": list(counts),
            "field5Kinds": list(kinds5),
            "field6Kinds": list(kinds6),
            "files": group.files,
            "firstPeriod": group.first_period,
            "lastPeriod": group.last_period,
            "rows": group.rows,
            "field5": {kind: int(group.kinds5.get(kind, 0)) for kind in KINDS},
            "field6": {kind: int(group.kinds6.get(kind, 0)) for kind in KINDS},
            "cutRows": group.cut_rows,
            "runs": [dict(run) for run in group.runs[:MAX_RUNS]],
            "runsCut": len(group.runs) > MAX_RUNS,
        }
        for (header, counts, kinds5, kinds6), group in groups.items()
    ]
    return {"filesRead": files_read, "cutRows": cut_rows, "groups": listed}


# ---------------------------------------------------------------------------------------------------------------------
# The document
# ---------------------------------------------------------------------------------------------------------------------


def _setup(args: argparse.Namespace, log: pz1_readings._Log) -> pulls.Pull:
    """Every refusal, before anything is created and before any data file is opened."""
    out = Path(args.out)
    try:
        taken = out.exists() and not (out.is_dir() and pz1_readings._is_empty_folder(out))
    except OSError as exc:
        # Gate 125 finding 2: a folder that can be seen but not listed is refused in the refusal form, with no path.
        raise pz1_readings.RefusedInput(f"--out cannot be read ({type(exc).__name__})") from None
    if taken:
        raise pz1_readings.RefusedInput("--out exists and is not an empty folder")
    pull = pz1_readings._open_expected(args.um_metrics, DATASET, "--um-metrics")
    log.add("open-metrics")
    pz1_readings._refuse_late_periods(pull, "--um-metrics")
    return pull


def gaps_all(pull: pulls.Pull, log: pz1_readings._Log) -> dict[str, Any]:
    """The document of `pm1-gaps.json`. Raises `StepFailed`. One coin's frame is in memory at a time."""
    step = pz1_readings._step
    with step(log, "frames"):
        frames, removed = c1m_carry_positioning.read_metrics_frames(pull)
        cleaned, _removed = c1m_carry_positioning.without_locked_files(pull)
        prints = {
            DATASET: {
                "manifestSha256": pz1_readings._sha256_of(pull.directory / "manifest.jsonl"),
                "sumsSha256": pz1_readings._sums_fingerprint(DATASET, pull),
            }
        }
    coins = tuple(pz1_readings.COINS)
    per_coin: dict[str, dict[str, Any]] = {}
    for symbol in coins:
        entry: dict[str, Any] = {}
        with step(log, "coin-A", symbol):
            entry["A"], entry["B"] = gap_blocks(frames[symbol])
        with step(log, "coin-C", symbol):
            entry["C"] = shapes_block(cleaned, symbol)
        per_coin[symbol] = entry
    return {
        "coins": list(coins),
        "lockedEntriesRemoved": int(removed),
        "marking": MARKING,
        "perCoin": per_coin,
        "pulls": prints,
        "schema": SCHEMA,
        "sources": {"checks/pm1_gaps.py": pz1_readings._sha256_of(Path(__file__))},
        "span": {"first": pz1_readings._utc(pz1_reading.FIRST_OPEN_MS), "end": pz1_readings._utc(EXPLORE_END_MS)},
    }


# ---------------------------------------------------------------------------------------------------------------------
# Output text
# ---------------------------------------------------------------------------------------------------------------------


def _kinds_text(kinds: Sequence[str]) -> str:
    return ", ".join(kinds) if kinds else NONE_TEXT


def render_markdown(doc: Mapping[str, Any]) -> str:
    """The counts of the document as tables, per coin and then pooled by month. The first line is the marking."""
    coins = doc["coins"]
    per_coin = doc["perCoin"]
    span = doc["span"]
    lines = [MARKING, "", f"# PM1 top-trader ratio gaps (schema {SCHEMA})", ""]
    lines += ["Counts, times, period names, coin names, kind names, header text and hashes only.", ""]
    lines += ["No value of any metrics column, no price and no text of a data field.", ""]
    lines += [
        f"Span: rows from {span['first']} up to but not including {span['end']}.",
        f"Locked metrics entries removed from the file list: {doc['lockedEntriesRemoved']}.",
    ]
    for symbol in coins:
        part_a = per_coin[symbol]["A"]
        part_b = per_coin[symbol]["B"]
        part_c = per_coin[symbol]["C"]
        lines += ["", f"## {symbol}", ""]
        lines.append(
            f"rowsInSpan {part_a['rowsInSpan']}, rowsTtpInvalid {part_a['rowsTtpInvalid']}, "
            f"stretches {part_a['stretches']}, shortStretches {part_a['shortStretches']}."
        )
        lines += ["", f"Stretches of at least {LONG_STRETCH_ROWS} rows with no usable ratio", ""]
        lines += pz1_readings._md_table(
            ["first", "last", "rows"], [[s["first"], s["last"], s["rows"]] for s in part_a["longStretches"]]
        )
        if part_a["stretchesCut"]:
            lines += ["", f"The list is cut at {MAX_LONG_STRETCHES} stretches."]
        lines += ["", "Other columns in the same rows (rows with a usable value)", ""]
        lines += pz1_readings._md_table(
            ["column", "where ratio invalid", "where ratio valid"],
            [[name, item["whereTtpInvalid"], item["whereTtpValid"]] for name, item in part_b.items()],
        )
        lines += ["", f"Files read {part_c['filesRead']}, rows cut at the end of exploration {part_c['cutRows']}.", ""]
        lines += pz1_readings._md_table(
            [
                "header",
                "field counts",
                "field 5 kinds",
                "field 6 kinds",
                "files",
                "first period",
                "last period",
                "rows",
            ],
            [
                [
                    g["header"],
                    ", ".join(str(n) for n in g["fieldCounts"]) or NONE_TEXT,
                    _kinds_text(g["field5Kinds"]),
                    _kinds_text(g["field6Kinds"]),
                    g["files"],
                    g["firstPeriod"],
                    g["lastPeriod"],
                    g["rows"],
                ]
                for g in part_c["groups"]
            ],
        )
        lines += ["", "Runs of consecutive days of each shape group, groups numbered in the order above", ""]
        lines += pz1_readings._md_table(
            ["group", "first", "last", "files"],
            [
                [number, run["first"], run["last"], run["files"]]
                for number, g in enumerate(part_c["groups"], start=1)
                for run in g["runs"]
            ],
        )
        cut = [str(number) for number, g in enumerate(part_c["groups"], start=1) if g["runsCut"]]
        if cut:
            lines += ["", f"The runs are cut at {MAX_RUNS} in groups {', '.join(cut)}."]
    lines += ["", "## Pooled by month", ""]
    pooled: list[list[Any]] = []
    if coins:
        for index, item in enumerate(per_coin[coins[0]]["A"]["months"]):
            pooled.append(
                [
                    item["month"],
                    sum(per_coin[s]["A"]["months"][index]["rows"] for s in coins),
                    sum(per_coin[s]["A"]["months"][index]["ttpInvalid"] for s in coins),
                ]
            )
    lines += pz1_readings._md_table(["month", "rows in span", "ttp invalid rows"], pooled)
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------------------------------------------------


def run_check(args: argparse.Namespace) -> int:
    log = pz1_readings._Log()
    try:
        pull = _setup(args, log)
    except pz1_readings.RefusedInput as exc:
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
    json_name, markdown_name, log_name = OUTPUT_NAMES
    try:
        document = gaps_all(pull, log)
        with pz1_readings._step(log, "write"):
            json_data = pz1_readings._json_text(document).encode("utf-8")
            markdown_data = render_markdown(document).encode("utf-8")
    except pz1_readings.StepFailed as failure:
        line = f"failed: step {failure.step} coin {failure.coin or 'none'} ({failure.kind} at {failure.where})"
        log.lines.append(line)
        print(line, file=sys.stderr)
        try:
            pz1_readings._write_new(out / log_name, ("\n".join(log.lines) + "\n").encode("utf-8"), 0o444)
        except OSError:
            pass
        return 1
    try:
        json_hash = pz1_readings._write_new(out / json_name, json_data, 0o444)
        markdown_hash = pz1_readings._write_new(out / markdown_name, markdown_data, 0o444)
        log.add("done")
        log_hash = pz1_readings._write_new(out / log_name, ("\n".join(log.lines) + "\n").encode("utf-8"), 0o444)
        hashes = [
            f"{out / json_name} sha256 {json_hash}",
            f"{out / markdown_name} sha256 {markdown_hash}",
            f"{out / log_name} sha256 {log_hash}",
        ]
    except OSError as exc:
        print(f"error: the outputs could not be written ({type(exc).__name__})", file=sys.stderr)
        return 1
    print("\n".join([MARKING, *hashes]))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.checks.pm1_gaps")
    parser.add_argument("--um-metrics", required=True, help="a folder that holds the um-metrics pull")
    parser.add_argument("--out", required=True, help="a folder that does not exist or is empty")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    return run_check(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
