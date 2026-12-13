"""LK1, the whole-set luck reading of the four closed modules (build brief 43, for LK1 draft 5).

SANDBOX, exploration, no claim. The command scores no configuration, charges no trial, names no cell, family or group
and reaches no item of the scan. It describes how far the t-statistics of all the cells of the four closed modules (X1,
XS2, T1, C1m) sit above what luck alone would give, on history before 2025-01-01.

    python -m sandbox.checks.lk1_luck_reading --out-root PATH --scan-json PATH --scan-json PATH --scan-json PATH
        --scan-json PATH --report PATH

`--scan-json` is given once per study (four times). Each is a stored scan record, read for its keys `study` and
`runId` only (`a3_implied_count.read_scan_record`), and its run id must be the one in `RUN_IDS`. `--out-root` is the
sandbox output root. `--report` is the JSON file to write: the command refuses a path inside `--out-root` and an
existing file, and writes the file with mode 600 (the helpers of `a3_implied_count`).

Parts. `load_panel` verifies each run through `a3_implied_count.load_series` and puts the daily series of the cells
that enter (at least `MIN_DAYS` days, finite, not constant) on one table of days. For the book cells it also reads the
stored `net` column of the run's daily file (Part 3, description only). `reading` is pure arithmetic on the panel:

- Part 1: each cell's luck panel is its series less its own mean. A stationary block bootstrap of the days gives the
  distribution of twelve summaries of the cells' t under luck, and the actual summaries are placed in it.
- Part 2: worlds in which a share of the cells (chosen by whole groups, single cells or whole families) carries a
  stated annual Sharpe ratio, and how often such a world gives a summary as low as the actual one.
- Part 3: Part 1 again on the books' own net return, with no world, no line and no verdict.

Value discipline. No figure goes to the terminal: the command prints the path of the report and the line
"reading written", nothing else. A refusal prints one line "reading refused: <reason>" to stderr and exits 2. A refusal
that comes from a reader or from a study's own check is that reader's line: it can name a record id, a run id, a
dataset or a path, and holds no figure of a series. Any other error prints "reading failed: <type of the error>" with
no message and no traceback, because the message of an error can hold a figure of the run, and exits 2. The report
holds no record id, no family name and no parameter.
"""

from __future__ import annotations

import argparse
import importlib
import math
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq

from r4 import stats
from sandbox import EXPLORE_END_MS, scan
from sandbox.checks import a3_implied_count as a3

MARK = "SANDBOX, exploration, no claim"
WHAT = "LK1, whole-set luck reading"
# The hash of the approved LK1 draft 5.
BRIEF_SHA256 = "eff608d65b497a4000c07dc1d446afdfa5ea4bb933593c62512237fe5f5d9ca3"
# The seeds of the command, used by `main` only (a test replaces all four before it runs the command).
DAY_SEED = 20270241
GROUP_SEED = 20270242
CELL_SEED = 20270243
FAMILY_SEED = 20270244

RUN_IDS = {
    "x1_cross_section": "20261204T001602Z-9321b8f9",
    "xs2_flow_activity": "20261207T201235Z-eb1e978f",
    "t1_time_series": "20261210T023303Z-1daa887a",
    "c1m_carry_positioning": "20261210T052017Z-04a16806",
}
# The studies whose cells are books, with the module that holds the stored daily file. T1 has no book cell.
BOOK_STUDIES = {
    "x1_cross_section": "sandbox.studies.x1_cross_section",
    "xs2_flow_activity": "sandbox.studies.xs2_flow_activity",
    "c1m_carry_positioning": "sandbox.studies.c1m_carry_positioning",
}
# A kept cell of these studies that has no row group in the stored daily file is a single-coin cell, not a book cell.
SINGLE_COIN_STUDIES = frozenset({"c1m_carry_positioning"})
X1_STUDY = "x1_cross_section"

MIN_DAYS = 250  # to enter (step 1)
MIN_VALUES = 30  # to stay in one resample (step 6)
MEAN_BLOCKS = (20.0, 60.0)
PART1_RESAMPLES = 2000
PART2_RESAMPLES = 1000  # the first 1,000 of each block length
SHARES = (0.01, 0.05, 0.20)
SHARPES = (0.5, 1.0, 1.5)
FAMILY_SHARES = (0.20,)  # the family draw runs at 20 percent only
PERCENTILES = (1, 5, 10, 25, 50, 75, 90, 95, 99)
SUMMARIES = ("p01", "p05", "p10", "p25", "p50", "p75", "p90", "p95", "p99", "max", "shareAbove2", "shareAbove3")
JUDGED = "p99"
LEVEL = 0.05
LINES = (("signedItem2", 5.38), ("moduleLineM200", 3.48))
MODULE_MIN_CELLS = 300
DAYS_PER_YEAR = 365.0
VERSIONS = ("restAtZero", "restAsSeen")
DRAWS = ("group", "cell", "family")

QUANTILE_POINTS = tuple(percent / 100.0 for percent in PERCENTILES)
FLOOR_FACTOR = 1e-12  # a cell is present when its sum of squares exceeds this share of the raw sum of squares
CHECK_SLACK = 1e-12
SET_ALL = "all"
SET_BOOKS = "books"
NOTES = (
    "descriptive and in sample, history before 2025-01-01",
    "one judged figure: the 99th percentile of t on the set of all cells",
    "every per-module figure: description, about one in twenty such shares falls under 5 percent by luck",
    "part 3 is description: no world, no line and no verdict is formed on the books' own net return",
    "no cell, family or group is named, no configuration is charged",
    "cleared lines: the mean is over the resamples that hold at least one present edge-carrying cell, the count of the "
    "others is beside it",
)
PART3_LABEL = "description, about one in twenty such shares falls under 5 percent by luck"
TABLE_LABEL = PART3_LABEL
PART3_MISSING_NOTE = "part 3 not computed: fewer than two book cells"
DAY_COUNT_POINTS = (0.05, 0.25, 0.5, 0.75, 0.95)

if len(SUMMARIES) != len(PERCENTILES) + 3 or JUDGED not in SUMMARIES:
    raise RuntimeError("the summaries of the reading do not match its percentiles")
if not 1 <= PART2_RESAMPLES <= PART1_RESAMPLES:
    raise RuntimeError("the resamples of Part 2 must be the first of the resamples of Part 1")


def threshold_index(resamples: int) -> int:
    """The 0-based place, in the descending order of the resampled values of the judged summary, of the value that the
    actual one must exceed for a luck share under `LEVEL`: with `1 + c` of `1 + resamples` under the level, `c` is
    at most `ceil(LEVEL * (resamples + 1)) - 2`, so the actual value must exceed the one at that place."""
    index = math.ceil(LEVEL * (resamples + 1)) - 2
    if index < 0:
        raise scan.ScanError("too few resamples for the level of the judged summary")
    return index


if threshold_index(PART1_RESAMPLES) != 99:
    raise RuntimeError("at 2,000 resamples the threshold must be the 100th largest value")


@dataclass(frozen=True)
class Books:
    """The books' own net return on the table of days of the panel (Part 3). No record id is kept."""

    values: np.ndarray  # book cells by days, 0.0 where a cell holds no day
    held: np.ndarray  # bool, book cells by days
    study: np.ndarray  # index of the cell's study in `Panel.studies`
    dropped: dict[str, dict[str, int]]  # per study, the counts by `a3_implied_count.DROP_REASONS`
    outside_table: dict[str, int]  # per study, the book cells left out for a day outside the table


@dataclass(frozen=True)
class Panel:
    """The cells that entered, on one table of days. No record id, family name or parameter is kept.

    `family` is a dense code of the pair (study, family) and `group` a dense code of the triple (study, family,
    parameter), both given in the order of first appearance along the entered cells in registry order.
    """

    days: np.ndarray
    values: np.ndarray
    held: np.ndarray
    study: np.ndarray
    family: np.ndarray
    group: np.ndarray
    studies: tuple[str, ...]
    skipped: dict[str, dict[str, int]]
    dropped: dict[str, dict[str, int]]
    books: Books | None = None


@dataclass(frozen=True)
class CellStats:
    """`n`, mean `mean`, sample standard deviation `sd` and t of each cell on its held days, and the luck series."""

    n: np.ndarray
    mean: np.ndarray
    sd: np.ndarray
    t: np.ndarray
    centred: np.ndarray


@dataclass(frozen=True)
class LuckArrays:
    """The three matrices that one resample multiplies by its day weights."""

    held: np.ndarray
    luck: np.ndarray
    luck_sq: np.ndarray


@dataclass(frozen=True)
class Moments:
    """One resample: the held days drawn per cell, and the luck mean and standard error of the cells that are present.

    `mean` and `se` are NaN for a cell that is absent from the resample.
    """

    count: np.ndarray
    mean: np.ndarray
    se: np.ndarray
    present: np.ndarray


@dataclass(frozen=True)
class KeptMoments:
    """The moments of the first resamples of one block length, for Part 2 (resamples by cells)."""

    mean: np.ndarray
    se: np.ndarray
    present: np.ndarray


# 1. Part 1, the panel


def drop_reason(days: np.ndarray, values: np.ndarray) -> str | None:
    """Why a series does not enter, in the order of the tests: short, not finite, no variance. None when it enters."""
    if len(days) < MIN_DAYS:
        return "short"
    if not bool(np.all(np.isfinite(values))):
        return "not finite"
    if values.max() == values.min():
        return "no variance"
    return None


def _check_series(kept: Mapping[str, Mapping[str, Any]]) -> None:
    """Step 2: refuse days that do not increase, a series of another length and any day at or after the end of
    exploration."""
    for series in kept.values():
        days = np.asarray(series["days"], dtype=np.int64)
        values = np.asarray(series["drift_free"], dtype=np.float64)
        if days.ndim != 1 or values.shape != days.shape:
            raise scan.ScanError("a series has days and values of different shape")
        if len(days) > 1 and not bool(np.all(np.diff(days) > 0)):
            raise scan.ScanError("the days of a series are not increasing and unique")
        if len(days) and int(days.max()) >= EXPLORE_END_MS:
            raise scan.ScanError("a day at or after the end of exploration")


def read_stored_net(
    out_root: Path, study: str, run_id: str, record_ids: Sequence[str]
) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """The stored `day` and `net` columns of the cells of a book study that have a row group in the run's daily file.

    The file is read one row group at a time, keyed by the column `cell` through the study module's own
    `_unique_groups`. A record id with no row group is left out of the answer.
    """
    spec = scan.STUDIES.get(study)
    if spec is None or study not in BOOK_STUDIES:
        raise scan.ScanError("the study has no stored daily file of books")
    module = importlib.import_module(BOOK_STUDIES[study])
    path = out_root / "runs" / spec.logged_name / run_id / module.DAILY_FILE
    out: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    try:
        file = pq.ParquetFile(path)
        groups = module._unique_groups(file, ("cell",), module.DAILY_FILE)
        for record_id in record_ids:
            group = groups.get((record_id,))
            if group is None:
                continue
            table = file.read_row_group(group, columns=["day", "net"])
            out[record_id] = (
                np.asarray(table.column("day").to_numpy(), dtype=np.int64),
                np.asarray(table.column("net").to_numpy(), dtype=np.float64),
            )
    except module.ArtifactError as exc:
        raise scan.ScanError(f"the stored daily file is refused by the study: {exc}".splitlines()[0]) from exc
    except OSError as exc:
        raise scan.ScanError(f"the stored daily file cannot be read ({type(exc).__name__})") from exc
    return out


def _net_on_days(days: np.ndarray, stored_days: np.ndarray, stored_net: np.ndarray) -> np.ndarray:
    """The stored `net` on the judged days, in the judged order. Every judged day must be a stored day with a finite
    value, otherwise the run is refused."""
    if stored_days.ndim != 1 or stored_net.shape != stored_days.shape:
        raise scan.ScanError("a stored row group has days and net of different shape")
    if len(stored_days) and int(stored_days.max()) >= EXPLORE_END_MS:
        raise scan.ScanError("a day at or after the end of exploration")
    if len(stored_days) > 1 and not bool(np.all(np.diff(stored_days) > 0)):
        raise scan.ScanError("the stored days of a cell are not increasing and unique")
    if len(days) == 0:
        return np.empty(0, dtype=np.float64)
    at = np.searchsorted(stored_days, days)
    if (
        len(stored_days) == 0
        or bool((at >= len(stored_days)).any())
        or bool((stored_days[np.minimum(at, len(stored_days) - 1)] != days).any())
    ):
        raise scan.ScanError("a judged day has no stored net")
    net = np.asarray(stored_net[at], dtype=np.float64)
    if not bool(np.all(np.isfinite(net))):
        raise scan.ScanError("a judged day has no stored net")
    return net


def build_books(
    candidates: Sequence[tuple[int, np.ndarray, np.ndarray]], table: np.ndarray, studies: Sequence[str]
) -> Books:
    """The book cells of Part 3 from `(study index, judged days, net on those days)` per candidate.

    Step 1's floors are applied to the net series (counted per study in `dropped`), and a cell that entered and holds a
    day that is not in `table` is left out and counted in `outside_table`.
    """
    dropped = {study: dict.fromkeys(a3.DROP_REASONS, 0) for study in studies}
    outside = dict.fromkeys(studies, 0)
    rows: list[tuple[int, np.ndarray, np.ndarray]] = []
    for index, days, net in candidates:
        reason = drop_reason(days, net)
        if reason is not None:
            dropped[studies[index]][reason] += 1
            continue
        at = np.searchsorted(table, days)
        if bool((at >= len(table)).any()) or bool((table[np.minimum(at, len(table) - 1)] != days).any()):
            outside[studies[index]] += 1
            continue
        rows.append((index, at, net))
    values = np.zeros((len(rows), len(table)), dtype=np.float64)
    held = np.zeros((len(rows), len(table)), dtype=bool)
    for row, (_, at, net) in enumerate(rows):
        values[row, at] = net
        held[row, at] = True
    study = np.array([index for index, _, _ in rows], dtype=np.int64)
    return Books(values=values, held=held, study=study, dropped=dropped, outside_table=outside)


def load_panel(out_root: Path, run_ids: Mapping[str, str]) -> Panel:
    """The panel of the cells that enter, in the order of `run_ids` and, inside a study, of `scan.STUDIES[study].cells`.

    Each study is read with `a3_implied_count.load_series`, which verifies the run. The stored `net` of the book cells
    is read after that, for Part 3. Refusals: a day at or after the end of exploration (before anything is
    computed), days that are not strictly increasing, a record that is not in the registry, fewer than two cells, a
    judged day with no stored net.
    """
    studies = tuple(run_ids)
    loaded = {study: a3.load_series(out_root, study, run_id) for study, run_id in run_ids.items()}
    for kept, _ in loaded.values():
        _check_series(kept)

    entered: list[tuple[int, str, int, np.ndarray, np.ndarray]] = []
    dropped: dict[str, dict[str, int]] = {}
    ordered: dict[str, list[str]] = {}
    for index, study in enumerate(studies):
        kept = loaded[study][0]
        spec = scan.STUDIES.get(study)
        if spec is None:
            raise scan.ScanError("the study is not registered in the scan")
        registered = {cell.record_id for cell in spec.cells}
        if any(record_id not in registered for record_id in kept):
            raise scan.ScanError("a kept record is not in the registry of its study")
        dropped[study] = dict.fromkeys(a3.DROP_REASONS, 0)
        ordered[study] = []
        for cell in spec.cells:
            series = kept.get(cell.record_id)
            if series is None:
                continue
            ordered[study].append(cell.record_id)
            days = np.asarray(series["days"], dtype=np.int64)
            values = np.asarray(series["drift_free"], dtype=np.float64)
            reason = drop_reason(days, values)
            if reason is not None:
                dropped[study][reason] += 1
                continue
            entered.append((index, cell.family, cell.parameter, days, values))
    if len(entered) < 2:
        raise scan.ScanError("fewer than two cells entered")

    table = np.unique(np.concatenate([item[3] for item in entered]))
    values_out = np.zeros((len(entered), len(table)), dtype=np.float64)
    held_out = np.zeros((len(entered), len(table)), dtype=bool)
    family_codes: dict[tuple[int, str], int] = {}
    group_codes: dict[tuple[int, str, int], int] = {}
    study_of = np.empty(len(entered), dtype=np.int64)
    family_of = np.empty(len(entered), dtype=np.int64)
    group_of = np.empty(len(entered), dtype=np.int64)
    for row, (index, family, parameter, days, values) in enumerate(entered):
        at = np.searchsorted(table, days)
        values_out[row, at] = values
        held_out[row, at] = True
        study_of[row] = index
        family_of[row] = family_codes.setdefault((index, family), len(family_codes))
        group_of[row] = group_codes.setdefault((index, family, parameter), len(group_codes))

    candidates: list[tuple[int, np.ndarray, np.ndarray]] = []
    for index, study in enumerate(studies):
        if study not in BOOK_STUDIES:
            continue
        kept = loaded[study][0]
        stored = read_stored_net(out_root, study, run_ids[study], ordered[study])
        for record_id in ordered[study]:
            if record_id not in stored:
                if study in SINGLE_COIN_STUDIES:
                    continue
                raise scan.ScanError("a kept cell has no row group in the stored daily file")
            days = np.asarray(kept[record_id]["days"], dtype=np.int64)
            candidates.append((index, days, _net_on_days(days, *stored[record_id])))
    books = build_books(candidates, table, studies)
    return Panel(
        days=table,
        values=values_out,
        held=held_out,
        study=study_of,
        family=family_of,
        group=group_of,
        studies=studies,
        skipped={study: dict(loaded[study][1]) for study in studies},
        dropped=dropped,
        books=books,
    )


# 2. Part 2 of the brief, the reading: statistics of the cells


def cell_statistics(values: np.ndarray, held: np.ndarray) -> CellStats:
    """`n_i`, `m_i`, `s_i` (one degree of freedom removed) and `t_i = m_i / (s_i / sqrt(n_i))` of each cell on its held
    days, and the luck series (the values less `m_i` on the held days, 0.0 elsewhere)."""
    if values.shape != held.shape or values.ndim != 2:
        raise scan.ScanError("the values and the held days of a panel have different shape")
    n = held.sum(axis=1).astype(np.float64)
    if bool((n < 2.0).any()):
        raise scan.ScanError("a cell holds fewer than two days")
    mean = np.where(held, values, 0.0).sum(axis=1) / n
    centred = np.where(held, values - mean[:, None], 0.0)
    sd = np.sqrt((centred * centred).sum(axis=1) / (n - 1.0))
    with np.errstate(divide="ignore", invalid="ignore"):
        t = mean / (sd / np.sqrt(n))
    if not bool(np.all(np.isfinite(t))):
        raise scan.ScanError("a cell has no variance")
    return CellStats(n=n, mean=mean, sd=sd, t=t, centred=centred)


def luck_arrays(held: np.ndarray, statistics: CellStats) -> LuckArrays:
    return LuckArrays(
        held=held.astype(np.float64), luck=statistics.centred, luck_sq=statistics.centred * statistics.centred
    )


def summarise(t: np.ndarray) -> np.ndarray:
    """The twelve summaries of `SUMMARIES` of the t of the cells that are present."""
    if len(t) == 0:
        raise scan.ScanError("a set has no present cell in a resample")
    points = np.quantile(t, QUANTILE_POINTS, method="linear")
    return np.concatenate([points, [float(t.max()), float(np.mean(t > 2.0)), float(np.mean(t > 3.0))]])


def day_indices(days: int, block: float, resamples: int, day_seed: int) -> Iterator[np.ndarray]:
    """The day positions of the resamples of one block length: ONE Generator from `day_seed` passed to all calls."""
    generator = np.random.default_rng(day_seed)
    for _ in range(resamples):
        yield stats.stationary_bootstrap_indices(days, block, generator)


def resample_moments(arrays: LuckArrays, indices: np.ndarray) -> Moments:
    """Count, luck mean and standard error per cell for one resample of the days (`indices`).

    A cell is present when it holds at least `MIN_VALUES` values and `ss = squares - total * total / count` is above
    `1e-12 * squares` (a variance above zero in floating arithmetic).
    """
    weights = np.bincount(indices, minlength=arrays.held.shape[1]).astype(np.float64)
    count = arrays.held @ weights
    total = arrays.luck @ weights
    squares = arrays.luck_sq @ weights
    enough = count >= MIN_VALUES
    safe = np.where(enough, count, 1.0)
    ss = squares - total * total / safe
    present = enough & (ss > FLOOR_FACTOR * squares)
    mean = np.full(len(count), np.nan)
    se = np.full(len(count), np.nan)
    mean[present] = total[present] / count[present]
    se[present] = np.sqrt(ss[present] / (count[present] - 1.0) / count[present])
    return Moments(count=count, mean=mean, se=se, present=present)


def block_key(block: float) -> str:
    return str(int(block)) if float(block).is_integer() else repr(float(block))


def number_key(value: float) -> str:
    return str(float(value))


def set_masks(study: np.ndarray, studies: Sequence[str], first: str) -> dict[str, np.ndarray]:
    """The set of every cell under `first`, then each study with at least `MODULE_MIN_CELLS` cells, in panel order."""
    masks = {first: np.ones(len(study), dtype=bool)}
    for index, name in enumerate(studies):
        mask = study == index
        if int(np.count_nonzero(mask)) >= MODULE_MIN_CELLS:
            masks[name] = mask
    return masks


def luck_pass(
    arrays: LuckArrays, masks: Mapping[str, np.ndarray], *, block: float, day_seed: int, resamples: int, keep: int
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray], KeptMoments]:
    """All the resamples of one block length: the summaries per set and resample, the present cells per set and
    resample, and the moments of the first `keep` resamples."""
    n_cells, n_days = arrays.held.shape
    sims = {name: np.empty((resamples, len(SUMMARIES))) for name in masks}
    counts = {name: np.empty(resamples, dtype=np.int64) for name in masks}
    kept_mean = np.full((keep, n_cells), np.nan)
    kept_se = np.full((keep, n_cells), np.nan)
    kept_present = np.zeros((keep, n_cells), dtype=bool)
    for r, indices in enumerate(day_indices(n_days, block, resamples, day_seed)):
        moments = resample_moments(arrays, indices)
        t = moments.mean / moments.se
        for name, mask in masks.items():
            chosen = moments.present & mask
            sims[name][r] = summarise(t[chosen])
            counts[name][r] = int(np.count_nonzero(chosen))
        if r < keep:
            kept_mean[r] = moments.mean
            kept_se[r] = moments.se
            kept_present[r] = moments.present
    return sims, counts, KeptMoments(mean=kept_mean, se=kept_se, present=kept_present)


def luck_table(
    actual: np.ndarray, sims: np.ndarray, counts: np.ndarray, *, threshold: bool, label: str | None = None
) -> dict[str, Any]:
    """Per summary: the actual value, the mean and the 5th and 95th percentile over the resamples, and the luck share
    `(1 + the count of resamples at or above actual) / (1 + resamples)`. With `threshold`, the judged summary also
    holds the value that the actual one must exceed for a luck share under `LEVEL`. With a `label`, the table holds it
    as its first key."""
    resamples = len(sims)
    summaries: dict[str, Any] = {}
    for k, name in enumerate(SUMMARIES):
        column = sims[:, k]
        at_or_above = int(np.count_nonzero(column >= actual[k]))
        entry: dict[str, Any] = {
            "actual": float(actual[k]),
            "mean": float(column.mean()),
            "p05": float(np.quantile(column, 0.05, method="linear")),
            "p95": float(np.quantile(column, 0.95, method="linear")),
            "luckShare": (1 + at_or_above) / (1 + resamples),
        }
        if threshold and name == JUDGED:
            entry["threshold"] = float(np.sort(column)[::-1][threshold_index(resamples)])
        summaries[name] = entry
    table: dict[str, Any] = {} if label is None else {"label": label}
    table["presentCells"] = {"min": int(counts.min()), "median": float(np.median(counts)), "max": int(counts.max())}
    table["summaries"] = summaries
    return table


# 3. Part 2 of the reading: the edge sets and the worlds


def stop_rule(sizes: Sequence[int] | np.ndarray, target: float) -> int:
    """The number of units taken from the front of an order of units of the given sizes, for a target of cells.

    While fewer cells than `target` are taken: a unit that fits is taken, and a unit that overshoots is taken only
    when it ends nearer the target than the cells taken so far (a tie is taken), and the walk stops either way. It
    also stops when the units run out. A unit is never split.
    """
    taken = 0
    reached = 0
    for size in np.asarray(sizes).tolist():
        if not reached < target:
            break
        if reached + size <= target:
            reached += size
            taken += 1
            continue
        if abs(reached + size - target) <= abs(reached - target):
            taken += 1
        break
    return taken


def draw_permutations(units: int, generator: np.random.Generator, resamples: int) -> list[np.ndarray]:
    """One permutation of the unit numbers per resample, in order, from one Generator."""
    return [generator.permutation(units) for _ in range(resamples)]


def edge_masks(
    unit_of_cell: np.ndarray, permutations: Sequence[np.ndarray], shares: Sequence[float]
) -> dict[float, np.ndarray]:
    """Per share, the cells that carry the edge in each resample (resamples by cells, bool).

    One order of units serves every share, so the set at a smaller share is a subset of the set at a larger share.
    `target = share * cells` is a float and is never rounded. Every cell of a taken unit carries the edge.
    """
    cells = len(unit_of_cell)
    units = int(unit_of_cell.max()) + 1
    sizes = np.bincount(unit_of_cell, minlength=units)
    out = {share: np.zeros((len(permutations), cells), dtype=bool) for share in shares}
    for r, permutation in enumerate(permutations):
        if len(permutation) != units:
            raise scan.ScanError("a permutation does not have the number of units of the draw")
        rank = np.empty(units, dtype=np.int64)
        rank[permutation] = np.arange(units)
        unit_rank = rank[unit_of_cell]
        order = sizes[permutation]
        for share in shares:
            out[share][r] = unit_rank < stop_rule(order, share * cells)
    return out


def reached_figures(mask: np.ndarray) -> dict[str, float]:
    """The smallest, median and largest share of cells that carry the edge over the resamples."""
    share = mask.sum(axis=1) / mask.shape[1]
    return {"min": float(share.min()), "median": float(np.median(share)), "max": float(share.max())}


def edge_shifts(sd: np.ndarray, sharpe: float) -> np.ndarray:
    """The daily shift of an edge-carrying cell for an annual Sharpe ratio: `S * s_i / sqrt(365)`."""
    return sharpe * sd / math.sqrt(DAYS_PER_YEAR)


def other_shifts(mean: np.ndarray, version: str) -> np.ndarray:
    """The shift of a cell with no edge: zero under "restAtZero", `min(m_i, 0)` under "restAsSeen"."""
    if version == "restAtZero":
        return np.zeros(len(mean))
    if version == "restAsSeen":
        return np.minimum(mean, 0.0)
    raise scan.ScanError("the version of a world is not one of the two stated")


def shifted_t(
    mean: np.ndarray, se: np.ndarray, edge: np.ndarray, edge_shift: np.ndarray, other_shift: np.ndarray
) -> np.ndarray:
    """The t of the cells in a world: `(mean + shift) / se`, the edge shift where a cell carries the edge."""
    shift = np.where(edge, edge_shift[None, :], other_shift[None, :])
    return (mean + shift) / se


def world_sims(t: np.ndarray, present: np.ndarray, masks: Mapping[str, np.ndarray]) -> dict[str, np.ndarray]:
    """The twelve summaries of each set in each resample of a world (resamples by summaries)."""
    out = {name: np.empty((len(t), len(SUMMARIES))) for name in masks}
    for r in range(len(t)):
        for name, mask in masks.items():
            out[name][r] = summarise(t[r][present[r] & mask])
    return out


def q_values(sims: np.ndarray, actual: np.ndarray) -> np.ndarray:
    """Per summary, `(1 + the count of resamples at or below the actual value) / (1 + resamples)`."""
    return (1.0 + np.count_nonzero(sims <= actual[None, :], axis=0)) / (1.0 + len(sims))


def q_entry(name: str, q: np.ndarray) -> dict[str, Any]:
    """The twelve q-values of a set by summary, with the label of the per-module tables first for every set but
    "all"."""
    summaries = dict(zip(SUMMARIES, q.tolist(), strict=True))
    return summaries if name == SET_ALL else {"label": TABLE_LABEL, **summaries}


def power_share(values: np.ndarray, thresholds: Sequence[float]) -> float:
    """The share of the resamples whose judged summary is above every threshold."""
    above = np.ones(len(values), dtype=bool)
    for threshold in thresholds:
        above &= values > threshold
    return float(np.mean(above))


def cleared_mean(t: np.ndarray, edge: np.ndarray, present: np.ndarray, line: float) -> tuple[float | None, int]:
    """Per resample the share of the edge-carrying cells present in it whose t is at or above `line`, then the mean
    over the resamples that have at least one such cell, and the count of resamples that have none."""
    shares: list[float] = []
    without = 0
    for r in range(len(t)):
        chosen = edge[r] & present[r]
        if not bool(chosen.any()):
            without += 1
            continue
        shares.append(float(np.mean(t[r][chosen] >= line)))
    return (float(np.mean(shares)) if shares else None), without


def cleared_range(by_block: Sequence[float | None]) -> list[float] | None:
    """The pair (the smaller, the larger) over the block lengths, None when no block length has a figure."""
    figures = [figure for figure in by_block if figure is not None]
    if not figures:
        return None
    return [min(figures), max(figures)]


def rule_out(group_q: Sequence[float], family_q: Sequence[float] | None) -> bool:
    """A world is ruled out when the group draw's q is under `LEVEL` at every block length and, for a share that the
    family draw runs at, the family draw's q is too."""
    if not all(q < LEVEL for q in group_q):
        return False
    return family_q is None or all(q < LEVEL for q in family_q)


# 4. Part 3, the books' own net return


def day_counts(held: np.ndarray) -> dict[str, Any]:
    """The smallest and largest count of held days per cell, and its 5th, 25th, 50th, 75th and 95th percentile."""
    counts = held.sum(axis=1)
    points = np.quantile(counts, DAY_COUNT_POINTS, method="linear")
    return {
        "min": int(counts.min()),
        "p05": float(points[0]),
        "p25": float(points[1]),
        "p50": float(points[2]),
        "p75": float(points[3]),
        "p95": float(points[4]),
        "max": int(counts.max()),
    }


def part3_reading(
    panel: Panel, *, day_seed: int, part1_resamples: int, blocks: Sequence[float]
) -> tuple[dict[str, Any] | None, list[str]]:
    """Part 1's routine again on the books: the luck shares of the summaries per set, no threshold and no world."""
    books = panel.books
    if books is None or len(books.values) < 2:
        return None, [PART3_MISSING_NOTE]
    statistics = cell_statistics(books.values, books.held)
    arrays = luck_arrays(books.held, statistics)
    masks = set_masks(books.study, panel.studies, SET_BOOKS)
    actual = {name: summarise(statistics.t[mask]) for name, mask in masks.items()}
    tables: dict[str, Any] = {}
    for block in blocks:
        sims, counts, _ = luck_pass(arrays, masks, block=block, day_seed=day_seed, resamples=part1_resamples, keep=0)
        tables[block_key(block)] = {
            name: luck_table(actual[name], sims[name], counts[name], threshold=False, label=TABLE_LABEL)
            for name in masks
        }
    total = len(books.values)
    per_study = {study: int(np.count_nonzero(books.study == index)) for index, study in enumerate(panel.studies)}
    share_of_x1 = per_study[X1_STUDY] / total if X1_STUDY in per_study else None
    part3 = {
        "label": PART3_LABEL,
        "cells": {**per_study, "all": total},
        "shareOfX1": share_of_x1,
        "dayCounts": day_counts(books.held),
        "dropped": {study: dict(counts) for study, counts in books.dropped.items()},
        "outsideTable": dict(books.outside_table),
        "blocks": tables,
    }
    return part3, []


# 5. The reading


def _plain(value: Any) -> Any:
    """Python ints, floats, strings, booleans and None only, finite, with lists and dicts of those."""
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, np.generic):
        value = value.item()
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise scan.ScanError("a figure of the reading is not finite")
        return value
    raise scan.ScanError("a figure of the reading has a type that the report cannot hold")


def _check_arguments(
    panel: Panel,
    seeds: Sequence[Any],
    part1_resamples: int,
    part2_resamples: int,
    blocks: Sequence[float],
) -> None:
    if any(isinstance(seed, bool) or not isinstance(seed, int) for seed in seeds):
        raise scan.ScanError("a seed must be a whole number")
    if isinstance(part1_resamples, bool) or not isinstance(part1_resamples, int):
        raise scan.ScanError("the number of resamples must be a whole number")
    if isinstance(part2_resamples, bool) or not isinstance(part2_resamples, int):
        raise scan.ScanError("the number of resamples must be a whole number")
    threshold_index(part1_resamples)
    if not 1 <= part2_resamples <= part1_resamples:
        raise scan.ScanError("the resamples of Part 2 must be between 1 and the resamples of Part 1")
    if len(blocks) == 0 or any(not block >= 1.0 for block in blocks):
        raise scan.ScanError("the mean blocks must be at least 1")
    if len({block_key(block) for block in blocks}) != len(blocks):
        raise scan.ScanError("two mean blocks have the same label")
    cells = len(panel.values)
    if cells < 2:
        raise scan.ScanError("fewer than two cells")
    if panel.values.shape != panel.held.shape or panel.values.shape[1] != len(panel.days):
        raise scan.ScanError("the values, the held days and the days of a panel have different shape")
    if any(array.shape != (cells,) for array in (panel.study, panel.family, panel.group)):
        raise scan.ScanError("the study, family and group codes of a panel have the wrong length")


def reading(
    panel: Panel,
    *,
    day_seed: int,
    group_seed: int,
    cell_seed: int,
    family_seed: int,
    part1_resamples: int = PART1_RESAMPLES,
    part2_resamples: int = PART2_RESAMPLES,
    mean_blocks: Sequence[float] = MEAN_BLOCKS,
) -> dict[str, Any]:
    """The reading of a panel: Part 1, the worlds of Part 2 with their power, cleared lines and verdicts, and Part 3.

    Pure: no file is read. Refuses a panel or an argument that is not as the command makes it, a set with no present
    cell in a resample, and a world in which the judged summary under "restAsSeen" exceeds the one under "restAtZero".
    """
    blocks = [float(block) for block in mean_blocks]
    _check_arguments(panel, (day_seed, group_seed, cell_seed, family_seed), part1_resamples, part2_resamples, blocks)
    keys = [block_key(block) for block in blocks]
    n_cells = len(panel.values)
    cell = cell_statistics(panel.values, panel.held)
    arrays = luck_arrays(panel.held, cell)
    masks = set_masks(panel.study, panel.studies, SET_ALL)
    actual = {name: summarise(cell.t[mask]) for name, mask in masks.items()}
    judged_index = SUMMARIES.index(JUDGED)

    part1: dict[str, Any] = {}
    moments: dict[str, KeptMoments] = {}
    for block, key in zip(blocks, keys, strict=True):
        sims, counts, moments[key] = luck_pass(
            arrays, masks, block=block, day_seed=day_seed, resamples=part1_resamples, keep=part2_resamples
        )
        part1[key] = {
            name: luck_table(
                actual[name],
                sims[name],
                counts[name],
                threshold=True,
                label=None if name == SET_ALL else TABLE_LABEL,
            )
            for name in masks
        }
    thresholds = [part1[key][SET_ALL]["summaries"][JUDGED]["threshold"] for key in keys]

    units = {"group": panel.group, "cell": np.arange(n_cells), "family": panel.family}
    generators = {
        "group": np.random.default_rng(group_seed),
        "cell": np.random.default_rng(cell_seed),
        "family": np.random.default_rng(family_seed),
    }
    shares_of = {"group": SHARES, "cell": SHARES, "family": FAMILY_SHARES}
    edges: dict[str, dict[float, np.ndarray]] = {}
    reached: dict[str, Any] = {}
    for draw in DRAWS:
        unit_codes = np.asarray(units[draw], dtype=np.int64)
        permutations = draw_permutations(int(unit_codes.max()) + 1, generators[draw], part2_resamples)
        edges[draw] = edge_masks(unit_codes, permutations, shares_of[draw])
        reached[draw] = {number_key(share): reached_figures(edges[draw][share]) for share in shares_of[draw]}

    q_table: dict[str, Any] = {}
    power: dict[str, Any] = {}
    cleared: dict[str, Any] = {}
    for draw in DRAWS:
        for share in shares_of[draw]:
            edge = edges[draw][share]
            for sharpe in SHARPES:
                edge_shift = edge_shifts(cell.sd, sharpe)
                by_version: dict[str, dict[str, Any]] = {version: {} for version in VERSIONS}
                judged_values: dict[str, dict[str, np.ndarray]] = {version: {} for version in VERSIONS}
                cleared_blocks: dict[str, Any] = {}
                for key in keys:
                    kept = moments[key]
                    sims: dict[str, dict[str, np.ndarray]] = {}
                    for version in VERSIONS:
                        t = shifted_t(kept.mean, kept.se, edge, edge_shift, other_shifts(cell.mean, version))
                        sims[version] = world_sims(t, kept.present, masks)
                        if draw == "group" and version == VERSIONS[0]:
                            cleared_blocks[key] = {
                                name: cleared_mean(t, edge, kept.present, line) for name, line in LINES
                            }
                    for name in masks:
                        seen = sims["restAsSeen"][name][:, judged_index]
                        zero = sims["restAtZero"][name][:, judged_index]
                        if bool(np.any(seen > zero + CHECK_SLACK)):
                            raise scan.ScanError("the judged summary under restAsSeen exceeds the one under restAtZero")
                    for version in VERSIONS:
                        by_version[version][key] = {
                            name: q_entry(name, q_values(sims[version][name], actual[name])) for name in masks
                        }
                        judged_values[version][key] = sims[version][SET_ALL][:, judged_index]
                share_key, sharpe_key = number_key(share), number_key(sharpe)
                for version in VERSIONS:
                    q_table.setdefault(draw, {}).setdefault(share_key, {}).setdefault(sharpe_key, {})[version] = (
                        by_version[version]
                    )
                if draw == "group":
                    by_block = {
                        version: {key: power_share(judged_values[version][key], thresholds) for key in keys}
                        for version in VERSIONS
                    }
                    power.setdefault(share_key, {})[sharpe_key] = {
                        version: {**by_block[version], "powerStated": min(by_block[version].values())}
                        for version in VERSIONS
                    }
                    world_cleared: dict[str, Any] = {
                        key: {
                            name: {
                                "share": cleared_blocks[key][name][0],
                                "resamplesWithoutEdgeCell": cleared_blocks[key][name][1],
                            }
                            for name, _ in LINES
                        }
                        for key in keys
                    }
                    world_cleared["clearedRange"] = {
                        name: cleared_range([cleared_blocks[key][name][0] for key in keys]) for name, _ in LINES
                    }
                    cleared.setdefault(share_key, {})[sharpe_key] = world_cleared

    above_luck = all(part1[key][SET_ALL]["summaries"][JUDGED]["luckShare"] < LEVEL for key in keys)
    ruled_out: dict[str, Any] = {}
    for share in SHARES:
        share_key = number_key(share)
        for sharpe in SHARPES:
            sharpe_key = number_key(sharpe)
            group_q = [q_table["group"][share_key][sharpe_key]["restAsSeen"][key][SET_ALL][JUDGED] for key in keys]
            family_q = None
            if share in FAMILY_SHARES:
                family_q = [
                    q_table["family"][share_key][sharpe_key]["restAsSeen"][key][SET_ALL][JUDGED] for key in keys
                ]
            ruled_out.setdefault(share_key, {})[sharpe_key] = rule_out(group_q, family_q)

    part3, notes = part3_reading(panel, day_seed=day_seed, part1_resamples=part1_resamples, blocks=blocks)
    result = {
        "used": {"part1Resamples": part1_resamples, "part2Resamples": part2_resamples, "meanBlocks": blocks},
        "part1": part1,
        "part2": {"reached": reached, "q": q_table},
        "power": power,
        "cleared": cleared,
        "verdicts": {"aboveLuck": above_luck, "ruledOut": ruled_out},
        "part3": part3,
        "notes": notes,
    }
    return _plain(result)


# 6. The report and the command


def build_report(panel: Panel, result: Mapping[str, Any], *, seeds: Mapping[str, int]) -> dict[str, Any]:
    """The report: the settings, the cells and days of the panel, and the result of `reading`. No record id is held."""
    total = len(panel.values)
    per_study = {study: int(np.count_nonzero(panel.study == index)) for index, study in enumerate(panel.studies)}
    used = result["used"]
    report: dict[str, Any] = {
        "mark": MARK,
        "what": WHAT,
        "briefSha256": BRIEF_SHA256,
        "runs": {study: RUN_IDS.get(study) for study in panel.studies},
        "skippedCells": {study: dict(panel.skipped[study]) for study in panel.studies},
        "droppedCells": {study: dict(panel.dropped[study]) for study in panel.studies},
        "cells": {**per_study, "all": total},
        "shareOfLargestStudy": max(per_study.values()) / total,
        "shareOfX1": per_study[X1_STUDY] / total if X1_STUDY in per_study else None,
        "days": len(panel.days),
        "dayCounts": day_counts(panel.held),
        "parameters": {
            "minDays": MIN_DAYS,
            "minValues": MIN_VALUES,
            "meanBlocks": list(used["meanBlocks"]),
            "part1Resamples": used["part1Resamples"],
            "part2Resamples": used["part2Resamples"],
            "shares": list(SHARES),
            "sharpes": list(SHARPES),
            "familyShares": list(FAMILY_SHARES),
            "percentiles": list(PERCENTILES),
            "summaries": list(SUMMARIES),
            "judged": JUDGED,
            "level": LEVEL,
            "lines": dict(LINES),
            "moduleMinCells": MODULE_MIN_CELLS,
            "daysPerYear": DAYS_PER_YEAR,
            "versions": list(VERSIONS),
            "draws": list(DRAWS),
            "daySeed": seeds["day"],
            "groupSeed": seeds["group"],
            "cellSeed": seeds["cell"],
            "familySeed": seeds["family"],
        },
        "part1": result["part1"],
        "part2": result["part2"],
        "power": result["power"],
        "cleared": result["cleared"],
        "verdicts": result["verdicts"],
        "part3": result["part3"],
        "notes": [*NOTES, *result["notes"]],
    }
    return _plain(report)


def read_run_ids(paths: Sequence[Path]) -> dict[str, str]:
    """The run id of each study from its stored scan record. The studies must be exactly the keys of `RUN_IDS`, each
    once, and each run id the constant."""
    if len(paths) != len(RUN_IDS):
        raise scan.ScanError(f"exactly {len(RUN_IDS)} scan records are needed, one per study")
    found: dict[str, str] = {}
    for path in paths:
        study, run_id = a3.read_scan_record(path)
        if study not in RUN_IDS:
            raise scan.ScanError("a scan record is the record of a study that this reading does not take")
        if study in found:
            raise scan.ScanError("two scan records are the record of the same study")
        if run_id != RUN_IDS[study]:
            raise scan.ScanError("a scan record names a run other than the one this reading is fixed to")
        found[study] = run_id
    return {study: found[study] for study in RUN_IDS}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.checks.lk1_luck_reading")
    parser.add_argument("--out-root", required=True, metavar="PATH")
    parser.add_argument("--scan-json", required=True, action="append", metavar="PATH")
    parser.add_argument("--report", required=True, metavar="PATH")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    out_root, report = Path(args.out_root), Path(args.report)
    try:
        run_ids = read_run_ids([Path(path) for path in args.scan_json])
        a3.check_report_path(out_root, report)
        panel = load_panel(out_root, run_ids)
        seeds = {"day": DAY_SEED, "group": GROUP_SEED, "cell": CELL_SEED, "family": FAMILY_SEED}
        result = reading(
            panel,
            day_seed=seeds["day"],
            group_seed=seeds["group"],
            cell_seed=seeds["cell"],
            family_seed=seeds["family"],
            part1_resamples=PART1_RESAMPLES,
            part2_resamples=PART2_RESAMPLES,
            mean_blocks=MEAN_BLOCKS,
        )
        payload = build_report(panel, result, seeds=seeds)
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
