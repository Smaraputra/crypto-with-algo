"""K13, the descriptive reading of T1's stored trades by exit kind.

SANDBOX, exploration, no claim. Build brief 40. The command scores no configuration, charges no trial, names no
candidate and prints no Sharpe figure and no p-value. The reading plan it follows is fixed by its sha256
(`READING_PLAN_SHA256`) before any of its figures exists.

    python -m sandbox.checks.k13_t1_exit_reading --out-root PATH --scan-json PATH --report PATH

`--scan-json` is the stored scan record of T1: the command reads only its keys `study` and `runId` (strings) and
refuses a study other than `t1_time_series`. `--out-root` is the sandbox output root that holds
`runs/<logged name>/<run id>`. `--report` is the JSON file to write: the command refuses a path inside `--out-root` and
an existing file, and writes the file with mode 600 (the helpers of `a3_implied_count`).

Two parts. `load_cells` verifies the run through `a3_implied_count.load_series` (the scan's own rebuild of each cell's
drift-free daily series) and adds, per cell, what the stored files hold beyond that series: the daily cost series, the
bars held per trade and the exit kind of each trade. `reading` is pure arithmetic on those cells. It pools the cells of
the entries that have a cell for every exit, and reports per exit the trade counts, the bars held, the exit reasons
and the mean daily figures before cost, the cost and after cost, in basis points per day, and per pair of exits the
mean difference with a stationary block bootstrap interval. Nothing in it judges a cell.

Value discipline. No figure goes to the terminal: the command prints the path of the report and the line
"reading written", nothing else. A refusal prints one line "reading refused: <reason>" to stderr and exits 2. Any other
error prints "reading failed: <type of the error>" with no message and no traceback, because the message of an error
can hold a figure of the run, and exits 2. A refusal line is the refusal of this command or of the study's reader, in
the reader's own words: it can name a record id or a count of lines of the run, and it holds no value of a series. The
report holds no entry id, no record id and no row of a single cell or a single entry.

What that means, and what it does not. The command refuses a run with fewer than `MIN_ENTRIES` complete entries in
all, and a run where a timeframe has some complete entries but fewer than that (the group `all` less the other
timeframes would show them alone). It also refuses a run where, in a timeframe, the trades of an exit, or one of its
three daily series, or one of the three difference series of a pair, come from some cells or entries but from fewer
than `MIN_ENTRIES`. So the trade count, the bars held, the held share and every mean and interval is the pool of at
least `MIN_ENTRIES` contributors, or of none, in each timeframe and so in `all`. A timeframe with no complete entry
gets its counts and no tables. This is a rule about the form of the report, not a guard against inference: the cells
of the run are open to every seat. A pooled count can be small (one trade of an exit kind is one trade of one cell),
and `entriesAboveZero` of zero or of all entries tells the sign of each entry, as the reading plan prescribes it.
"""

from __future__ import annotations

import argparse
import math
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq

from r4 import stats
from sandbox import scan, t1_declaration
from sandbox.checks import a3_implied_count as a3
from sandbox.studies import t1_time_series

MARK = "SANDBOX, exploration, no claim"
WHAT = "K13, descriptive reading of T1's stored trades by exit kind"
STUDY = "t1_time_series"
READING_PLAN_SHA256 = "1bd56054a4633b29fc4db5793280ab4d2578cffde79edbf2117408d10380570c"
# The seed of the report's bootstrap intervals, used by the command only (a test replaces it before it runs it).
BOOTSTRAP_SEED = 20270221
RESAMPLES = 2000
MEAN_BLOCK_DAYS = 20.0
ALPHA = 0.05
# A table is the pool of at least this many complete entries, so that it never shows one entry alone.
MIN_ENTRIES = 2
EXITS = ("t10", "t40", "sig", "tr2", "tr4", "s2sig", "s2tp4", "s2t40")
PAIRS = (("sig", "t40"), ("s2sig", "s2t40"))
REASONS = ("time", "signal", "stop", "target", "trail", "end")
GROUPS = ("all", "1h", "4h", "1d")
BPS = 10_000.0
KIND_END = "end"
# The quantities of Table 2: the key of the report and the key of the prepared cell.
QUANTITIES = (("gross", "g"), ("cost", "c"), ("net", "f"))
DESCRIPTIVE_NOTE = "descriptive, no candidate named, no configuration charged"
INTERVALS_NOTE = "{count} intervals at 95% each, not adjusted for their number"
HOLDS_NOTE = "bars held are counted in each trade's own timeframe: in the group all they are not elapsed time"

if set(EXITS) != set(t1_declaration.EXITS):
    raise RuntimeError("the exits of the reading are not the exits of the T1 declaration")
if GROUPS[1:] != tuple(t1_declaration.TIMEFRAMES):
    raise RuntimeError("the timeframe groups of the reading are not the timeframes of the T1 declaration")


def _fail(reason: str) -> scan.ScanError:
    return scan.ScanError(reason)


def load_cells(out_root: Path, study: str, run_id: str) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """The cells of one complete T1 run with what the reading needs, and the counts of the cells that were skipped.

    Returns `(cells, skipped)`, the cells in the order of the registry. Each cell is a dict with `entry`, `exit`,
    `timeframe`, `days` (int64), `f` (the drift-free daily series of the scan, float64), `c` (the daily cost series,
    float64, on the same days), `coin_bars` (int), `holds` (int64, the bars each trade holds) and `reasons` (the exit
    kind of each trade). `skipped` is the dict of `a3_implied_count.load_series`, unchanged. No record id is kept.
    """
    kept, skipped = a3.load_series(out_root, study, run_id)
    spec = scan.STUDIES[study]
    run_dir = out_root / "runs" / spec.logged_name / run_id
    daily_path = run_dir / t1_time_series.DAILY_FILE
    trades_path = run_dir / t1_time_series.TRADES_FILE
    cells: list[dict[str, Any]] = []
    for record_id, series in kept.items():
        try:
            parsed = t1_declaration.parse_cell_id(record_id)
        except t1_declaration.DeclarationError as exc:
            raise _fail("a kept record is not a cell of the T1 grid") from exc
        if parsed.delay != 0:
            raise _fail("a kept record is a cell of the delay arm")
        if parsed.timeframe != series["timeframe"]:
            raise _fail("a kept record has a timeframe other than the one in its id")
        days = np.asarray(series["days"], dtype=np.int64)

        daily = pq.read_table(
            daily_path, columns=["symbol", "day", "bars", "cost"], filters=[("recordId", "=", record_id)]
        ).to_pandas()
        coins = int(daily["symbol"].nunique())
        if coins == 0:
            raise _fail("a kept cell has no daily row")
        rows_day = daily["day"].to_numpy(dtype=np.int64)
        rows_cost = daily["cost"].to_numpy(dtype=np.float64)
        if len(days) == 0:
            raise _fail("a kept cell has daily rows but no day in its series")
        at = np.searchsorted(days, rows_day)
        if bool((at >= len(days)).any()) or bool((days[np.minimum(at, len(days) - 1)] != rows_day).any()):
            raise _fail("a daily row lies on a day that is not a day of the series")
        cost = np.bincount(at, weights=rows_cost, minlength=len(days)).astype(np.float64) / coins
        coin_bars = int(daily["bars"].to_numpy(dtype=np.int64).sum())

        trades = pq.read_table(
            trades_path,
            columns=["entryIdx", "exitIdx", "intrabar", "exitKind"],
            filters=[("recordId", "=", record_id)],
        ).to_pandas()
        entry_idx = trades["entryIdx"].to_numpy(dtype=np.int64)
        exit_idx = trades["exitIdx"].to_numpy(dtype=np.int64)
        inside = trades["intrabar"].to_numpy(dtype=bool)
        reasons = [str(kind) for kind in trades["exitKind"].tolist()]
        if any(kind not in REASONS for kind in reasons):
            raise _fail("a trade has an exit kind that is not one of the six kinds")
        ended = np.array([kind == KIND_END for kind in reasons], dtype=bool)
        last = np.where(inside | ended, exit_idx, exit_idx - 1)
        holds = (last - entry_idx + 1).astype(np.int64)
        if bool((holds < 0).any()):
            raise _fail("a trade holds a negative number of bars")

        cells.append(
            {
                "entry": parsed.entry,
                "exit": parsed.exit,
                "timeframe": parsed.timeframe,
                "days": days,
                "f": np.asarray(series["drift_free"], dtype=np.float64),
                "c": cost,
                "coin_bars": coin_bars,
                "holds": holds,
                "reasons": reasons,
            }
        )
    return cells, skipped


def _number(value: float) -> float:
    """A Python float that is finite."""
    out = float(value)
    if not math.isfinite(out):
        raise _fail("a figure of the reading is not finite")
    return out


def _prepare(cells: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Checks every cell and adds `g`, the series before fee and slippage (`f + c`)."""
    seen: set[tuple[str, str, str]] = set()
    prepared: list[dict[str, Any]] = []
    for cell in cells:
        entry, timeframe, exit_id = str(cell["entry"]), str(cell["timeframe"]), str(cell["exit"])
        if exit_id not in EXITS:
            raise _fail("a cell has an exit that is not one of the declared exits")
        if timeframe not in GROUPS[1:]:
            raise _fail("a cell has a timeframe that is not 1h, 4h or 1d")
        if (entry, timeframe, exit_id) in seen:
            raise _fail("two cells share an entry, a timeframe and an exit")
        seen.add((entry, timeframe, exit_id))
        days = np.asarray(cell["days"], dtype=np.int64)
        f = np.asarray(cell["f"], dtype=np.float64)
        c = np.asarray(cell["c"], dtype=np.float64)
        if days.ndim != 1 or f.shape != days.shape or c.shape != days.shape:
            raise _fail("a cell has days and series of different shape")
        if len(days) > 1 and not bool(np.all(np.diff(days) > 0)):
            raise _fail("the days of a cell are not increasing and unique")
        if not bool(np.all(np.isfinite(f))) or not bool(np.all(np.isfinite(c))):
            raise _fail("a series of a cell holds a value that is not finite")
        holds = np.asarray(cell["holds"], dtype=np.int64)
        reasons = [str(kind) for kind in cell["reasons"]]
        if holds.ndim != 1 or len(reasons) != len(holds):
            raise _fail("a cell has a different number of holds and exit reasons")
        if bool((holds < 0).any()) or any(kind not in REASONS for kind in reasons):
            raise _fail("a cell has a negative hold or an exit reason that is not one of the six")
        coin_bars = int(cell["coin_bars"])
        if coin_bars < 0:
            raise _fail("a cell has a negative number of coin bars")
        prepared.append(
            {
                "entry": entry,
                "timeframe": timeframe,
                "exit": exit_id,
                "days": days,
                "f": f,
                "c": c,
                "g": f + c,
                "coin_bars": coin_bars,
                "holds": holds,
                "reasons": reasons,
            }
        )
    return prepared


def _pool(parts: Sequence[tuple[np.ndarray, np.ndarray]]) -> tuple[np.ndarray, np.ndarray]:
    """The pooled series of `(days, values)` parts: on the union of the days, the sum of the values of that day
    divided by the number of parts, a part with no value that day counting zero."""
    union = np.unique(np.concatenate([days for days, _ in parts]))
    total = np.zeros(len(union), dtype=np.float64)
    for days, values in parts:
        total[np.searchsorted(union, days)] += values
    return union, total / len(parts)


def _difference(first: Mapping[str, Any], second: Mapping[str, Any], key: str) -> tuple[np.ndarray, np.ndarray]:
    """`key` of the first cell minus `key` of the second on the union of their days, a missing day counting zero."""
    union = np.unique(np.concatenate([first["days"], second["days"]]))
    out = np.zeros(len(union), dtype=np.float64)
    out[np.searchsorted(union, first["days"])] += first[key]
    out[np.searchsorted(union, second["days"])] -= second[key]
    return union, out


def _mean_of(values: np.ndarray) -> float | None:
    return None if len(values) == 0 else _number(np.mean(values))


def _mean_statistic(values: np.ndarray) -> float:
    return float(np.mean(values))


def _bps(value: float | None) -> float | None:
    return None if value is None else _number(value * BPS)


def _alone(entries: Sequence[Mapping[str, Mapping[str, Any]]], least: int) -> str | None:
    """What the tables of these entries would take from fewer than `least` contributors, or None.

    Counted per figure: the cells of an exit that have a trade, the cells of an exit whose daily series of one
    quantity holds a value that is not zero, and the entries whose difference series of a pair does. A count of zero
    is a row of no contributor and is allowed.
    """
    for exit_id in EXITS:
        cells = [entry[exit_id] for entry in entries]
        counts = [sum(1 for cell in cells if len(cell["holds"]) > 0)]
        counts += [sum(1 for cell in cells if bool(np.any(cell[key]))) for _, key in QUANTITIES]
        if any(0 < count < least for count in counts):
            return "an exit of a timeframe has figures of too few cells to show no cell alone"
    for first, second in PAIRS:
        for _, key in QUANTITIES:
            count = sum(1 for entry in entries if bool(np.any(_difference(entry[first], entry[second], key)[1])))
            if 0 < count < least:
                return "a pair of a timeframe has differences of too few entries to show no entry alone"
    return None


def _exit_row(cells: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Table 1, one row: the cells of one exit over the complete entries of a group."""
    holds = np.concatenate([cell["holds"] for cell in cells])
    trades = int(len(holds))
    coin_bars = sum(int(cell["coin_bars"]) for cell in cells)
    counts = Counter(kind for cell in cells for kind in cell["reasons"])
    row: dict[str, Any] = {
        "entries": len(cells),
        "trades": trades,
        "meanBarsHeld": _number(np.mean(holds)) if trades else None,
        "medianBarsHeld": _number(np.median(holds)) if trades else None,
        "heldShare": _number(int(holds.sum()) / coin_bars) if coin_bars > 0 else None,
        "exitReasons": {kind: (_number(counts[kind] / trades) if trades else None) for kind in REASONS},
    }
    for name, key in QUANTITIES:
        _, pooled = _pool([(cell["days"], cell[key]) for cell in cells])
        row[f"{name}BpsPerDay"] = _bps(_mean_of(pooled))
    return row


def _pair_table(
    entries: Sequence[Mapping[str, Mapping[str, Any]]],
    first: str,
    second: str,
    *,
    seed: int,
    resamples: int,
    mean_block: float,
    alpha: float,
) -> dict[str, Any]:
    """Table 2, one pair: the pooled difference of the first exit minus the second, for each quantity."""
    out: dict[str, Any] = {}
    for name, key in QUANTITIES:
        parts = [_difference(entry[first], entry[second], key) for entry in entries]
        days, pooled = _pool(parts)
        row: dict[str, Any]
        if len(pooled) == 0:
            row = {"meanBpsPerDay": None, "lowBpsPerDay": None, "highBpsPerDay": None, "days": 0}
        else:
            point, low, high = stats.bootstrap_ci(pooled, _mean_statistic, resamples, mean_block, seed, alpha)
            mean = float(np.mean(pooled))
            if not math.isclose(point, mean, rel_tol=1e-12, abs_tol=1e-18):
                raise _fail("the bootstrap does not return the mean of the series as its point")
            row = {
                "meanBpsPerDay": _bps(mean),
                "lowBpsPerDay": _bps(low),
                "highBpsPerDay": _bps(high),
                "days": int(len(days)),
            }
        if name != "cost":
            row["entriesAboveZero"] = sum(1 for _, series in parts if len(series) and float(np.mean(series)) > 0.0)
            row["entries"] = len(entries)
        out[name] = row
    return out


def reading(
    cells: Sequence[Mapping[str, Any]],
    *,
    seed: int,
    resamples: int = RESAMPLES,
    mean_block: float = MEAN_BLOCK_DAYS,
    alpha: float = ALPHA,
    min_entries: int = 1,
) -> dict[str, Any]:
    """The reading of the cells of a T1 run by exit kind: Table 1 and Table 2 for `all` and for each timeframe.

    Pure: no file is read. Raises `scan.ScanError` on a cell that is not as `load_cells` returns it, on two cells with
    the same entry, timeframe and exit, when no entry has a cell for every exit, and when fewer than `min_entries`
    entries do. It also raises when a timeframe has complete entries but fewer than `min_entries`, and when a figure
    of a timeframe would come from some contributors but from fewer than `min_entries` (`_alone`): the trades of an
    exit, one of its daily series, or a difference series of a pair. Each such figure is then the pool of at least
    `min_entries` contributors or of none, in every timeframe and so in `all`, and no group less the others shows
    fewer. A timeframe with no complete entry gets its counts and no tables. The command reads with `MIN_ENTRIES`. The
    default of 1 is for the arithmetic tests of one entry.
    """
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise _fail("the seed must be a whole number")
    if isinstance(resamples, bool) or not isinstance(resamples, int) or resamples < 1:
        raise _fail("the number of resamples must be a whole number of at least 1")
    if not mean_block >= 1.0 or not 0.0 < alpha < 1.0:
        raise _fail("the mean block must be at least 1 and alpha between 0 and 1")
    if isinstance(min_entries, bool) or not isinstance(min_entries, int) or min_entries < 1:
        raise _fail("the least number of entries of a table must be a whole number of at least 1")
    prepared = _prepare(cells)
    by_entry: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    for cell in prepared:
        by_entry.setdefault((cell["entry"], cell["timeframe"]), {})[cell["exit"]] = cell
    complete = {key: exits for key, exits in by_entry.items() if all(exit_id in exits for exit_id in EXITS)}
    if not complete:
        raise _fail("no complete entry")
    if len(complete) < min_entries:
        raise _fail("too few complete entries for a reading that shows no entry alone")
    for timeframe in GROUPS[1:]:
        of_timeframe = [exits for key, exits in complete.items() if key[1] == timeframe]
        if 0 < len(of_timeframe) < min_entries:
            raise _fail("a timeframe has too few complete entries for a reading that shows no entry alone")
        alone = _alone(of_timeframe, min_entries)
        if alone is not None:
            raise _fail(alone)

    groups: dict[str, Any] = {}
    for group in GROUPS:
        wanted = [key for key in by_entry if group == "all" or key[1] == group]
        entries = [complete[key] for key in wanted if key in complete]
        incomplete = len(wanted) - len(entries)
        if len(entries) < min_entries:
            groups[group] = {"entries": len(entries), "incompleteEntries": incomplete, "byExit": {}, "pairs": {}}
            continue
        groups[group] = {
            "entries": len(entries),
            "incompleteEntries": incomplete,
            "byExit": {exit_id: _exit_row([entry[exit_id] for entry in entries]) for exit_id in EXITS},
            "pairs": {
                f"{first}-{second}": _pair_table(
                    entries, first, second, seed=seed, resamples=resamples, mean_block=mean_block, alpha=alpha
                )
                for first, second in PAIRS
            },
        }
    return {"groups": groups}


def build_report(
    study: str,
    run_id: str,
    cells: Sequence[Mapping[str, Any]],
    skipped: Mapping[str, int],
    *,
    seed: int,
) -> dict[str, Any]:
    """The report of one run: the reading of its cells and the settings of the bootstrap.

    `declaredEntries` is the number of entries the T1 declaration holds per group, so that an entry with no kept cell
    at all, which `incompleteEntries` cannot see, shows as the difference.
    """
    result = reading(
        cells, seed=seed, resamples=RESAMPLES, mean_block=MEAN_BLOCK_DAYS, alpha=ALPHA, min_entries=MIN_ENTRIES
    )
    per_timeframe = len(t1_declaration.ENTRIES)
    declared = {group: per_timeframe * (len(GROUPS) - 1 if group == "all" else 1) for group in GROUPS}
    intervals = sum(
        1
        for group in result["groups"].values()
        for pair in group["pairs"].values()
        for row in pair.values()
        if row["lowBpsPerDay"] is not None
    )
    return {
        "mark": MARK,
        "what": WHAT,
        "study": study,
        "runId": run_id,
        "readingPlanSha256": READING_PLAN_SHA256,
        "skippedCells": {reason: int(count) for reason, count in skipped.items()},
        "keptCells": len(cells),
        "declaredEntries": declared,
        "minEntriesPerTable": MIN_ENTRIES,
        "bootstrap": {
            "resamples": RESAMPLES,
            "meanBlockDays": MEAN_BLOCK_DAYS,
            "alpha": ALPHA,
            "seed": seed,
            "statistic": "mean",
        },
        "gross": "drift-free series before fee and slippage, funding left inside (f + c)",
        "notes": [DESCRIPTIVE_NOTE, INTERVALS_NOTE.format(count=intervals), HOLDS_NOTE],
        "groups": result["groups"],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.checks.k13_t1_exit_reading")
    parser.add_argument("--out-root", required=True, metavar="PATH")
    parser.add_argument("--scan-json", required=True, metavar="PATH")
    parser.add_argument("--report", required=True, metavar="PATH")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    out_root, report = Path(args.out_root), Path(args.report)
    try:
        study, run_id = a3.read_scan_record(Path(args.scan_json))
        if study != STUDY:
            raise _fail(f"the scan record is not the record of the study {STUDY}")
        a3.check_report_path(out_root, report)
        cells, skipped = load_cells(out_root, study, run_id)
        payload = build_report(study, run_id, cells, skipped, seed=BOOTSTRAP_SEED)
        a3.write_report(report, payload)
    except scan.ScanError as exc:
        print(f"reading refused: {' '.join(str(exc).split())}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"reading failed: {type(exc).__name__}", file=sys.stderr)
        return 2
    print(args.report)
    print("reading written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
