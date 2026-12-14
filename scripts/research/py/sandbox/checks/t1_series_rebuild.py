"""An independent rebuild of T1's daily series, beside the scan's own (build brief 46).

SANDBOX, exploration, no claim. The command rebuilds, by a second and separately written route
(`sandbox.checks.t1_series_core`), the two daily series that the scan reads for every line of the closed T1 run (the
net series and the drift-free series) and prints how far the second build lies from the scan's own. It scores no
configuration, names no candidate, states no count of trials and counts nothing toward N. The report holds
differences and counts only: no mean, no Sharpe figure and no return of any line, of either build. It is a check of a
closed run, so nothing in it can revive, re-score or nominate a line, and no later code may read its report.

    python -m sandbox.checks.t1_series_rebuild --out-root PATH --scan-json PATH --report PATH

`--scan-json` is the stored scan record of T1. The command reads its keys `study` and `runId` (strings) and refuses a
study other than `t1_time_series`, and it reads the stored figures of the lines that the record holds. `--out-root` is
the sandbox output root that holds `runs/<logged name>/<run id>`. `--report` is the JSON file to write: the command
refuses a path inside `--out-root` and an existing file, and writes the file with mode 600 (the helpers of
`a3_implied_count`).

Five parts. `load_reference` verifies the run as `a3_implied_count.load_series` does and keeps the scan's own series of
every line with a figure. `rebuild` is the second build of one line from the stored trades, the bars, the funding and
the costs. `compare` sets the two builds side by side. `stored_figures` reads the figures of the stored scan record,
and `build_report` and `summarise` write the differences down.

Value discipline. No figure goes to the terminal: the command prints the path of the report and the line
"rebuild written", nothing else. A refusal prints one line "rebuild refused: <reason>" to stderr and exits 2. Any other
error prints "rebuild failed: <type of the error>" with no message and no traceback, and exits 2. The exit is 0 on
success, whatever the differences are: a difference is a finding in the report, not an error.
"""

from __future__ import annotations

import argparse
import importlib
import json
import math
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq

from r4 import stats
from sandbox import runner, scan, t1_declaration
from sandbox.bars import INTERVAL_MS
from sandbox.checks import a3_implied_count as a3
from sandbox.checks import t1_series_core
from sandbox.studies import t1_time_series

MARK = "SANDBOX, exploration, no claim"
WHAT = "T1 daily series, a second build beside the scan's own: differences and counts only"
STUDY = "t1_time_series"
SKIP_REASONS = ("no figure", "timeframe not loaded")
LINE_KINDS = ("baseline", "delayArm", "cell")
GROUPS = ("all", "cell", "delayArm", "baseline")
SIZES = {"meanADay": 0.0009, "annualSharpe": 0.2251}
TRADE_COLUMNS = ("symbol", "sign", "entryTime", "exitTime", "entryPrice", "exitPrice", "intrabar", "exitKind")
COMPARE_KEYS = (
    "days",
    "daysRebuilt",
    "daysEqual",
    "maxAbsDiffValues",
    "maxAbsDiffFree",
    "meanDiffValues",
    "meanDiffFree",
    "sharpeDiffAnnual",
    "heldCoinDaysDiff",
    "trades",
    "emptyTrades",
    "overlapBars",
    "entryPriceMismatch",
    "exitPriceMismatch",
)
ROW_KEYS = ("line", "timeframe", "kind", *COMPARE_KEYS, "storedMeanDiff", "storedSharpeDiffAnnual")
SUMMARY_KEYS = (
    "lines",
    "daysUnequal",
    "heldCoinDaysUnequal",
    "maxAbsDiffValues",
    "maxAbsDiffFree",
    "valuesAbove1e12",
    "valuesAbove1e9",
    "freeAbove1e12",
    "freeAbove1e9",
    "maxAbsMeanDiffValues",
    "maxAbsMeanDiffFree",
    "maxAbsSharpeDiffAnnual",
    "trades",
    "emptyTrades",
    "overlapBars",
    "entryPriceMismatch",
    "exitPriceMismatch",
    "storedCompared",
    "maxAbsStoredMeanDiff",
    "maxAbsStoredSharpeDiffAnnual",
)
BOUND_TIGHT = 1e-12
BOUND_LOOSE = 1e-9
NOTE_WHAT = (
    "differences are the second build less the scan's own build of the same line, and counts are those of the "
    "second build"
)
NOTE_INDEPENDENT = (
    "the second build was written from its brief alone: positions from a difference array over times, returns from "
    "the bars alone, no stored index and no stored entry price"
)
NOTE_SAME = (
    "not independent: the stored trades (entries and exits are not recomputed), the loaders of the bars, the funding "
    "and the costs, and the brief's author, who has read the scan's builder"
)
NOTE_STORED = (
    "storedMeanDiff and storedSharpeDiffAnnual tie the scan's build of today to the figures of the stored scan record"
)
NOTE_LIMIT = "a check of a closed run: it cannot revive, re-score or nominate a cell"


def _fail(reason: str) -> scan.ScanError:
    return scan.ScanError(reason)


def _finite(value: Any) -> float:
    """A Python float that is finite, else `ValueError`."""
    out = float(value)
    if not math.isfinite(out):
        raise ValueError("a figure of the rebuild is not finite")
    return out


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def load_reference(
    out_root: Path, study: str, run_id: str
) -> tuple[Any, Path, dict[str, dict[str, Any]], dict[str, int]]:
    """The run, verified as `a3_implied_count.load_series` verifies it, and the scan's own series of every line.

    Returns `(market, run_dir, lines, skipped)`. `lines` maps the record id of every line of the run with a figure
    (cells, delay arms and baselines, in the order of the run) to `{"timeframe", "kind", "control", "days", "values",
    "drift_free", "heldCoinDays"}`, and `skipped` counts the rows left out by reason, `no figure` and
    `timeframe not loaded`.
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

    lines: dict[str, dict[str, Any]] = {}
    skipped = dict.fromkeys(SKIP_REASONS, 0)
    for row in run.rows:
        record_id = str(row["recordId"])
        judged_row = judged.get(record_id)
        if judged_row is None or not judged_row.get("figures"):
            skipped["no figure"] += 1
            continue
        try:
            traits = t1_time_series.traits_of(record_id)
        except t1_declaration.DeclarationError as exc:
            raise _fail("a line of the run is not a line of the T1 grid") from exc
        if traits.timeframe not in market.bars:
            skipped["timeframe not loaded"] += 1
            continue
        series = series_of(record_id, traits.timeframe)
        kind = "baseline" if traits.control else "delayArm" if traits.delay == 1 else "cell"
        lines[record_id] = {
            "timeframe": traits.timeframe,
            "kind": kind,
            "control": traits.control,
            "days": np.array(series.days, dtype=np.int64),
            "values": np.array(series.values, dtype=np.float64),
            "drift_free": np.array(series.drift_free, dtype=np.float64),
            "heldCoinDays": int(series.held_coin_days),
        }
    return market, run_dir, lines, skipped


def rebuild(market: Any, run_dir: Path, record_id: str, timeframe: str, control: bool) -> t1_series_core.LineSeries:
    """The second build of one line from its stored trades, the bars of its timeframe, the funding and the costs.

    Reads from the trades file only the eight columns of `TRADE_COLUMNS` of this line. Raises `scan.ScanError` on a
    trade of a coin that has no bars, on a coin without funding rows and on a line that the core refuses.
    """
    table = pq.read_table(
        run_dir / t1_time_series.TRADES_FILE,
        columns=list(TRADE_COLUMNS),
        filters=[("recordId", "=", record_id)],
    ).to_pandas()
    frames = market.bars[timeframe]
    trade_symbol = np.array([str(symbol) for symbol in table["symbol"].tolist()], dtype=object)
    if any(symbol not in frames for symbol in set(trade_symbol.tolist())):
        raise _fail("a trade is on a coin that has no bars")
    sign = table["sign"].to_numpy(dtype=np.int64)
    entered = table["entryTime"].to_numpy(dtype=np.int64)
    exited = table["exitTime"].to_numpy(dtype=np.int64)
    entry_fill = table["entryPrice"].to_numpy(dtype=np.float64)
    exit_fill = table["exitPrice"].to_numpy(dtype=np.float64)
    inside = table["intrabar"].to_numpy(dtype=bool)
    kinds = np.array([str(kind) for kind in table["exitKind"].tolist()], dtype=object)
    step = INTERVAL_MS[timeframe]

    coins: dict[str, t1_series_core.CoinSeries] = {}
    for symbol in sorted(frames):
        frame = frames[symbol]
        pays = market.funding.get(symbol)
        if pays is None:
            raise _fail("a coin of the bars has no funding rows")
        mine = trade_symbol == symbol
        try:
            coins[symbol] = t1_series_core.rebuild_coin(
                open_time=frame["openTime"].to_numpy(dtype=np.int64),
                opens=frame["open"].to_numpy(dtype=np.float64),
                closes=frame["close"].to_numpy(dtype=np.float64),
                step_ms=step,
                sign=sign[mine],
                entry_time=entered[mine],
                exit_time=exited[mine],
                entry_price=entry_fill[mine],
                exit_price=exit_fill[mine],
                intrabar=inside[mine],
                kind=kinds[mine].tolist(),
                cost=float(market.costs[timeframe][symbol]),
                control=bool(control),
                funding_time=pays["time"].to_numpy(dtype=np.int64),
                funding_rate=pays["rate"].to_numpy(dtype=np.float64),
            )
        except ValueError as exc:
            raise _fail(f"the second build refuses a line ({exc})") from exc
    try:
        return t1_series_core.rebuild_line(coins)
    except ValueError as exc:
        raise _fail(f"the second build refuses a line ({exc})") from exc


def compare(reference: Mapping[str, Any], rebuilt: t1_series_core.LineSeries) -> dict[str, Any]:
    """How far the second build lies from the scan's own series of one line.

    `reference` is one value of the `lines` of `load_reference`. The differences are the second build less the
    reference. `maxAbsDiffValues` and `maxAbsDiffFree` are None when the two day arrays differ. Raises `ValueError`
    on a series with no day or a figure that is not finite.
    """
    ref_days = np.asarray(reference["days"], dtype=np.int64)
    ref_values = np.asarray(reference["values"], dtype=np.float64)
    ref_free = np.asarray(reference["drift_free"], dtype=np.float64)
    if len(ref_days) == 0 or len(rebuilt.days) == 0:
        raise ValueError("a series has no day")
    same_days = len(ref_days) == len(rebuilt.days) and bool(np.array_equal(ref_days, rebuilt.days))
    max_values: float | None = None
    max_free: float | None = None
    if same_days:
        max_values = _finite(np.max(np.abs(rebuilt.values - ref_values)))
        max_free = _finite(np.max(np.abs(rebuilt.drift_free - ref_free)))
    sharpe = (stats.per_period_sharpe(rebuilt.drift_free) - stats.per_period_sharpe(ref_free)) * math.sqrt(365)
    out: dict[str, Any] = {
        "days": int(len(ref_days)),
        "daysRebuilt": int(len(rebuilt.days)),
        "daysEqual": same_days,
        "maxAbsDiffValues": max_values,
        "maxAbsDiffFree": max_free,
        "meanDiffValues": _finite(np.mean(rebuilt.values) - np.mean(ref_values)),
        "meanDiffFree": _finite(np.mean(rebuilt.drift_free) - np.mean(ref_free)),
        "sharpeDiffAnnual": _finite(sharpe),
        "heldCoinDaysDiff": int(rebuilt.held_coin_days) - int(reference["heldCoinDays"]),
    }
    for key in t1_series_core.COUNT_KEYS:
        out[key] = int(rebuilt.counts[key])
    return out


def stored_figures(scan_json: Path) -> dict[str, dict[str, float]]:
    """The mean and the Sharpe figure of each line that the stored scan record holds, by record id.

    For each entry of its `cells` list that is a dict with a text `recordId`: the number at `series.mean` is the
    `mean` of the cell, and the number at `items.2.figure.observedSharpe` its `sharpe`. A text `delayArm` with a
    `delayArmSeries` that holds a numeric `mean` gives the mean of that arm, and `baseline` with `baselineSeries`
    the mean of that baseline. A key that is missing anywhere on the way makes that figure absent, and a boolean is
    not a number. Two entries that give different means for one line are refused.
    """
    a3.read_scan_record(scan_json)
    payload = json.loads(scan_json.read_text(encoding="utf-8"))
    cells = payload.get("cells")
    out: dict[str, dict[str, float]] = {}
    if not isinstance(cells, list):
        return out

    def put(record_id: str, key: str, value: float) -> None:
        held = out.setdefault(record_id, {})
        if key in held and held[key] != value:
            raise _fail("the scan record gives two different figures for one line")
        held[key] = float(value)

    for entry in cells:
        if not isinstance(entry, dict) or not isinstance(entry.get("recordId"), str):
            continue
        series = entry.get("series")
        if isinstance(series, dict) and _is_number(series.get("mean")):
            put(entry["recordId"], "mean", series["mean"])
        items = entry.get("items")
        item_two = items.get("2") if isinstance(items, dict) else None
        figure = item_two.get("figure") if isinstance(item_two, dict) else None
        if isinstance(figure, dict) and _is_number(figure.get("observedSharpe")):
            put(entry["recordId"], "sharpe", figure["observedSharpe"])
        for name_key, series_key in (("delayArm", "delayArmSeries"), ("baseline", "baselineSeries")):
            other = entry.get(name_key)
            other_series = entry.get(series_key)
            if isinstance(other, str) and isinstance(other_series, dict) and _is_number(other_series.get("mean")):
                put(other, "mean", other_series["mean"])
    return out


def _largest(values: Sequence[float | None]) -> float | None:
    present = [value for value in values if value is not None]
    return max(present) if present else None


def _group(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    values = [row["maxAbsDiffValues"] for row in rows if row["maxAbsDiffValues"] is not None]
    free = [row["maxAbsDiffFree"] for row in rows if row["maxAbsDiffFree"] is not None]
    stored_means = [abs(row["storedMeanDiff"]) for row in rows if row["storedMeanDiff"] is not None]
    stored_sharpes = [abs(row["storedSharpeDiffAnnual"]) for row in rows if row["storedSharpeDiffAnnual"] is not None]
    figures = (
        len(rows),
        sum(1 for row in rows if not row["daysEqual"]),
        sum(1 for row in rows if row["heldCoinDaysDiff"] != 0),
        _largest(values),
        _largest(free),
        sum(1 for value in values if value > BOUND_TIGHT),
        sum(1 for value in values if value > BOUND_LOOSE),
        sum(1 for value in free if value > BOUND_TIGHT),
        sum(1 for value in free if value > BOUND_LOOSE),
        _largest([abs(row["meanDiffValues"]) for row in rows]),
        _largest([abs(row["meanDiffFree"]) for row in rows]),
        _largest([abs(row["sharpeDiffAnnual"]) for row in rows]),
        sum(int(row["trades"]) for row in rows),
        sum(int(row["emptyTrades"]) for row in rows),
        sum(int(row["overlapBars"]) for row in rows),
        sum(int(row["entryPriceMismatch"]) for row in rows),
        sum(int(row["exitPriceMismatch"]) for row in rows),
        len(stored_means),
        _largest(stored_means),
        _largest(stored_sharpes),
    )
    return dict(zip(SUMMARY_KEYS, figures, strict=True))


def summarise(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The counts and the largest differences of the rows, for all of them and for each kind of line.

    Each row needs the keys of `ROW_KEYS`. A row with a kind other than `cell`, `delayArm` or `baseline` raises
    `ValueError`. A maximum over no row, or over rows that hold only None, is None.
    """
    for row in rows:
        if any(key not in row for key in ROW_KEYS):
            raise ValueError("a row lacks a key the summary reads")
        if row["kind"] not in LINE_KINDS:
            raise ValueError("a row has a kind that is not a cell, a delay arm or a baseline")
    return {group: _group([row for row in rows if group == "all" or row["kind"] == group]) for group in GROUPS}


def build_report(
    study: str, run_id: str, rows: Sequence[Mapping[str, Any]], skipped: Mapping[str, int]
) -> dict[str, Any]:
    """The report of one run: one row per line in the order of `rows`, and the summary by kind of line."""
    listed = [dict(row) for row in rows]
    return {
        "mark": MARK,
        "what": WHAT,
        "study": study,
        "runId": run_id,
        "skippedLines": {reason: int(count) for reason, count in skipped.items()},
        "lines": len(listed),
        "sizes": dict(SIZES),
        "notes": [NOTE_WHAT, NOTE_INDEPENDENT, NOTE_SAME, NOTE_STORED, NOTE_LIMIT],
        "summary": summarise(listed),
        "rows": listed,
    }


def build_rows(
    market: Any, run_dir: Path, lines: Mapping[str, Mapping[str, Any]], stored: Mapping[str, Mapping[str, float]]
) -> list[dict[str, Any]]:
    """One row per line of `lines`: its identity, the comparison of the two builds and the tie to the stored record."""
    rows: list[dict[str, Any]] = []
    for record_id, reference in lines.items():
        rebuilt = rebuild(market, run_dir, record_id, reference["timeframe"], reference["control"])
        row: dict[str, Any] = {"line": record_id, "timeframe": reference["timeframe"], "kind": reference["kind"]}
        row.update(compare(reference, rebuilt))
        figures = stored.get(record_id, {})
        mean = figures.get("mean")
        sharpe = figures.get("sharpe")
        row["storedMeanDiff"] = None if mean is None else _finite(np.mean(reference["values"]) - mean)
        row["storedSharpeDiffAnnual"] = (
            None
            if sharpe is None
            else _finite((stats.per_period_sharpe(reference["drift_free"]) - sharpe) * math.sqrt(365))
        )
        rows.append(row)
    return rows


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.checks.t1_series_rebuild")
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
        market, run_dir, lines, skipped = load_reference(out_root, study, run_id)
        stored = stored_figures(Path(args.scan_json))
        rows = build_rows(market, run_dir, lines, stored)
        payload = build_report(study, run_id, rows, skipped)
        a3.write_report(report, payload)
    except scan.ScanError as exc:
        print(f"rebuild refused: {' '.join(str(exc).split())}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"rebuild failed: {type(exc).__name__}", file=sys.stderr)
        return 2
    print(args.report)
    print("rebuild written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
