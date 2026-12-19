"""AS1 Stage 0: a return-free data check of the `um-1d` pull and the committed input rule.

SANDBOX, exploration, no claim.

`count` prints plain counts of the quote volume (field 7 of an archive kline row), of the trade count (field 8, named
`count` in the header) and of the bars of the included symbols before 2025-01-01. `rule` applies the input rule of the
XS2 study brief (draft 3, "The input rule"), restricted to the three signals of the AS1 study brief (draft 3, "Stage
0"), to those counts. Neither command computes a return, a score or a ranking of results, and neither charges a ledger
line. Build brief 62a (draft 2) with its fixes of 62b (draft 1), build brief 32a and the study briefs govern.

    python -m sandbox.checks.as1_activity_coverage count --pulls DIR --out DIR --classes FILE
    python -m sandbox.checks.as1_activity_coverage rule --stage0 DIR --classes FILE --out FILE

Value discipline. Exactly three fields of a kline row are converted to a number, by the one function `parse_number`:
field 5 (volume), field 7 (quote volume) and field 8 (trades), only to compare each with zero and, for field 8, with
its own whole part. The prices (fields 1 to 4), the close time (field 6) and fields 9, 10 and 11 are never converted,
compared or printed, and nothing printed or written holds a price, a volume, a trade count, a ratio or a share. A row
at or after the end of exploration is cut and counted before any field of it is converted.
"""

from __future__ import annotations

import argparse
import calendar
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
import time
import zipfile
import zlib
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from sandbox import EXPLORE_END_MS
from sandbox.bars import parse_archive_time
from sandbox.checks.c1m_coverage import (
    DAY_MS,
    BadInput,
    PullPlan,
    is_cut_row,
    is_name_line,
    month_day_counts,
    period_start_ms,
    plan_pull,
    unique_on_grid,
)
from sandbox.pulls import open_pull
from sandbox.x1_universe import UniverseError, included_symbols, load_classes

SCHEMA = "as1-input-rule-1"
MARKING = "SANDBOX, exploration, no claim"
PULL_ID = "um-1d"

# gate recollection, UNVERIFIED, fixed before any count (study brief, "Header check")
EXPECTED_KLINE_HEADER = (
    "open_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "close_time",
    "quote_volume",
    "count",
    "taker_buy_volume",
    "taker_buy_quote_volume",
    "ignore",
)

# Rule constants of the study brief's input rule, fixed there before any count, not choices of the implementer.
BAR_DAYS_MIN = 20
MAX_UNUSABLE_DAYS = 1
MIN_SYMBOLS = 50
SHARE_PERCENT = 95
LATEST_FIRST_MONTH = "2021-10"
SIGNALS = ("avol", "ats", "vret")
MONTHS = tuple(f"{year}-{month:02d}" for year in range(2020, 2025) for month in range(1, 13))
# The number of UTC days of each month of `MONTHS`, the most days a symbol can have a bar on in that month.
DAYS_IN_MONTH = {
    f"{year}-{month:02d}": calendar.monthrange(year, month)[1] for year in range(2020, 2025) for month in range(1, 13)
}

# Field positions of an archive kline row and the shortest row that is read.
F_VOLUME = 5
F_QUOTE_VOLUME = 7
F_TRADES = 8
MIN_FIELDS = 6
ROW_WIDTH = len(EXPECTED_KLINE_HEADER)

REASON_NO_MONTH = "no first usable month"
REASON_LATE = f"first usable month later than {LATEST_FIRST_MONTH}"

OUTPUT_NAMES = ("coverage.csv", "monthly_by_symbol.csv", "monthly.csv", "stage0.log")
COVERAGE_COLUMNS = (
    "symbol",
    "rows",
    "offGrid",
    "duplicates",
    "volumeZero",
    "volumeOther",
    "barRows",
    "quoteVolumeMissing",
    "quoteVolumeNegative",
    "quoteVolumeZero",
    "quoteVolumeUsable",
    "tradesMissing",
    "tradesNegative",
    "tradesZero",
    "tradesPositive",
    "tradesNotWhole",
    "atsUsable",
)
MONTHLY_BY_SYMBOL_COLUMNS = ("symbol", "month", "barDays", "avolUsableDays", "atsUsableDays", "vretUsableDays")
MONTHLY_COLUMNS = ("month", "symbolsWithBars", "avolInput", "atsInput", "vretInput")
MAX_NAME_LINES_SHOWN = 10
_WHOLE_NUMBER = re.compile(r"[0-9]+")


# CHOICE: a refusal of a file content is its own class, so `main` prints its message (a file key and a line number, no
# value) and prints only the class name for every other failure, an OSError message naming a path.
class DataError(ValueError):
    """A refusal of a file's content. Its message names a file key and a line number and quotes nothing."""


def parse_number(text: str) -> float:
    """The one conversion of a field to a number: blank, unparsable and non-finite text give `nan`.

    The quoted empty text (two quote characters) is not blank, it does not parse, so it gives `nan` as well.
    """
    stripped = text.strip()
    if not stripped:
        return math.nan
    try:
        value = float(stripped)
    except ValueError:
        return math.nan
    return value if math.isfinite(value) else math.nan


# ---------------------------------------------------------------------------------------------------------------------
# Reading one file
# ---------------------------------------------------------------------------------------------------------------------


@dataclass
class KlineFile:
    """What one `um-1d` file gives: its name line, its data row count, its cut rows and the kept rows."""

    header: tuple[str, ...] | None
    n_rows: int
    cut: int
    field_count_not_12: int
    times: list[int]
    volume: list[float]
    quote_volume: list[float]
    trades: list[float]


def _zip_lines(path: Path, label: str) -> list[str]:
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        if len(names) != 1:
            raise DataError(f"{label}: zip archive must contain exactly one entry, got {len(names)}")
        with zf.open(names[0]) as raw:
            data = raw.read()
    try:
        return data.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        raise DataError(f"{label}: not valid UTF-8") from None


def _field_text(fields: Sequence[str], index: int) -> str:
    return fields[index] if index < len(fields) else ""


def read_kline_file_counts(path: Path, label: str) -> KlineFile:
    """Read one file. A row at or after the end of exploration is counted and dropped before its shape is looked at.

    Only the first non-blank line may be a name line (its first field is not a time). A later line whose first field
    is not a time is a `DataError` that names the file and the line number and quotes nothing.
    """
    header: tuple[str, ...] | None = None
    n_rows = 0
    cut = 0
    not_12 = 0
    times: list[int] = []
    volume: list[float] = []
    quote: list[float] = []
    trades: list[float] = []
    first_line = True
    for line_no, raw in enumerate(_zip_lines(path, label), start=1):
        stripped = raw.strip()
        if not stripped:
            continue
        fields = [part.strip() for part in stripped.split(",")]
        try:
            t_ms: int | None = parse_archive_time(fields[0])
        except ValueError:
            t_ms = None
        if t_ms is None:
            if not first_line:
                raise DataError(f"{label} line {line_no}: the first field is not a time")
            header = tuple(fields)
            first_line = False
            continue
        first_line = False
        n_rows += 1
        if is_cut_row("klines", t_ms):
            cut += 1
            continue
        if len(fields) < MIN_FIELDS:
            raise DataError(f"{label} line {line_no}: expected at least {MIN_FIELDS} fields, got {len(fields)}")
        if len(fields) != ROW_WIDTH:
            not_12 += 1
        times.append(t_ms)
        volume.append(parse_number(fields[F_VOLUME]))
        quote.append(parse_number(_field_text(fields, F_QUOTE_VOLUME)))
        trades.append(parse_number(_field_text(fields, F_TRADES)))
    return KlineFile(header, n_rows, cut, not_12, times, volume, quote, trades)


# ---------------------------------------------------------------------------------------------------------------------
# One symbol
# ---------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class MonthRow:
    """One symbol and month: the days with a bar and the days usable for each signal."""

    symbol: str
    month: str
    bar_days: int
    avol_usable_days: int
    ats_usable_days: int
    vret_usable_days: int


@dataclass(frozen=True)
class Classification:
    """The exclusive classes of one symbol's kept rows, and the masks of its bar, Q-usable and ats-usable rows."""

    counts: dict[str, int]
    bar: np.ndarray
    quote_usable: np.ndarray
    ats_usable: np.ndarray


def classify_rows(volume: np.ndarray, quote_volume: np.ndarray, trades: np.ndarray) -> Classification:
    """Classify rows by V (volume), Q (quote volume) and N (trades). A `nan` compares false in every test."""
    with np.errstate(invalid="ignore", over="ignore", divide="ignore"):
        volume_zero = volume == 0
        bar = volume > 0
        volume_other = ~(volume_zero | bar)
        quote_missing = bar & np.isnan(quote_volume)
        quote_negative = bar & (quote_volume < 0)
        quote_zero = bar & (quote_volume == 0)
        quote_usable = bar & (quote_volume > 0)
        trades_missing = bar & np.isnan(trades)
        trades_negative = bar & (trades < 0)
        trades_zero = bar & (trades == 0)
        trades_positive = bar & (trades > 0)
        trades_not_whole = trades_positive & (trades != np.floor(trades))
        ats_usable = quote_usable & trades_positive
    counts = {
        "rows": int(volume.size),
        "volumeZero": int(volume_zero.sum()),
        "volumeOther": int(volume_other.sum()),
        "barRows": int(bar.sum()),
        "quoteVolumeMissing": int(quote_missing.sum()),
        "quoteVolumeNegative": int(quote_negative.sum()),
        "quoteVolumeZero": int(quote_zero.sum()),
        "quoteVolumeUsable": int(quote_usable.sum()),
        "tradesMissing": int(trades_missing.sum()),
        "tradesNegative": int(trades_negative.sum()),
        "tradesZero": int(trades_zero.sum()),
        "tradesPositive": int(trades_positive.sum()),
        "tradesNotWhole": int(trades_not_whole.sum()),
        "atsUsable": int(ats_usable.sum()),
    }
    return Classification(counts, bar, quote_usable, ats_usable)


@dataclass
class SymbolResult:
    """Everything one symbol gives."""

    symbol: str
    counts: dict[str, int]
    off_grid: int
    duplicates: int
    months: list[MonthRow]
    headers: list[tuple[str, ...] | None]
    cut: int
    manifest_differ: int
    field_count_not_12: int


def read_symbol(directory: Path, symbol: str, entries: Sequence[tuple[str, int | None]]) -> SymbolResult:
    """Read the files of one symbol, `entries` holding `(key, manifest rows)` in manifest order."""
    times: list[int] = []
    volume: list[float] = []
    quote: list[float] = []
    trades: list[float] = []
    headers: list[tuple[str, ...] | None] = []
    cut = 0
    differ = 0
    not_12 = 0
    for key, manifest_rows in entries:
        result = read_kline_file_counts(directory.joinpath("zips", *key.split("/")), key)
        headers.append(result.header)
        cut += result.cut
        not_12 += result.field_count_not_12
        if manifest_rows is None or manifest_rows != result.n_rows:
            differ += 1
        times.extend(result.times)
        volume.extend(result.volume)
        quote.extend(result.quote_volume)
        trades.extend(result.trades)
    raw_times = np.array(times, dtype=np.int64)
    kept_times, kept_index, duplicates, off_grid = unique_on_grid(raw_times, DAY_MS, np.arange(raw_times.size))
    if kept_index is None:
        raise RuntimeError("unique_on_grid returned no extras")
    # The arrays are built from the values `parse_number` returned, and nothing else converts a field.
    classification = classify_rows(
        np.array(volume)[kept_index],
        np.array(quote)[kept_index],
        np.array(trades)[kept_index],
    )
    bar_months = month_day_counts(kept_times[classification.bar])
    quote_months = month_day_counts(kept_times[classification.quote_usable])
    ats_months = month_day_counts(kept_times[classification.ats_usable])
    months = [
        MonthRow(
            symbol,
            month,
            bar_months.get(month, 0),
            quote_months.get(month, 0),
            ats_months.get(month, 0),
            quote_months.get(month, 0),
        )
        for month in MONTHS
    ]
    return SymbolResult(symbol, classification.counts, off_grid, duplicates, months, headers, cut, differ, not_12)


# ---------------------------------------------------------------------------------------------------------------------
# The input rule, pure functions
# ---------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class MonthCounts:
    """The included symbols with bars in a month and, per signal, those that have the input."""

    month: str
    symbols_with_bars: int
    symbols_with_input: dict[str, int]


@dataclass(frozen=True)
class SignalRule:
    """The verdict of the input rule for one signal."""

    enters: bool
    reason: str | None
    first_month: str | None
    masked: list[str]


def _usable_days(row: MonthRow, signal: str) -> int:
    """The days of the row usable for a signal, each signal reading its own column."""
    if signal == "avol":
        return row.avol_usable_days
    if signal == "ats":
        return row.ats_usable_days
    return row.vret_usable_days


# CHOICE: a row with more usable days than bar days is refused only for an included symbol (symbols outside the included
# set are ignored in every count, as the brief says).
def monthly_counts(rows: Sequence[MonthRow], included: Sequence[str] | frozenset[str] | set[str]) -> list[MonthCounts]:
    """For each month of `MONTHS`, over the included symbols only, the symbols with bars and with the input."""
    included_set = frozenset(included)
    month_index = {month: i for i, month in enumerate(MONTHS)}
    with_bars = [0] * len(MONTHS)
    with_input = {signal: [0] * len(MONTHS) for signal in SIGNALS}
    for row in rows:
        if row.symbol not in included_set or row.month not in month_index:
            continue
        for signal in SIGNALS:
            if _usable_days(row, signal) > row.bar_days:
                raise ValueError("a month row has more usable days than days with a bar")
        i = month_index[row.month]
        if row.bar_days < BAR_DAYS_MIN:
            continue
        with_bars[i] += 1
        for signal in SIGNALS:
            if row.bar_days - _usable_days(row, signal) <= MAX_UNUSABLE_DAYS:
                with_input[signal][i] += 1
    return [
        MonthCounts(month, with_bars[i], {signal: with_input[signal][i] for signal in SIGNALS})
        for i, month in enumerate(MONTHS)
    ]


def meets_share(symbols_with_input: int, symbols_with_bars: int) -> bool:
    """The share part of the rule: at least 95% of the symbols with bars have the input."""
    return symbols_with_input * 100 >= symbols_with_bars * SHARE_PERCENT


def meets_rule(symbols_with_input: int, symbols_with_bars: int) -> bool:
    """A month meets the rule: the floor of 50 symbols and the share part."""
    return symbols_with_input >= MIN_SYMBOLS and meets_share(symbols_with_input, symbols_with_bars)


def first_usable_month(flags: Sequence[bool]) -> str | None:
    """The earliest month such that it and every later month of `MONTHS` meets the rule, else `None`."""
    if len(flags) != len(MONTHS):
        raise ValueError("one flag per month of MONTHS is required")
    start = len(MONTHS)
    while start > 0 and flags[start - 1]:
        start -= 1
    return None if start == len(MONTHS) else MONTHS[start]


def masked_months(share_flags: Sequence[bool], first_month: str | None) -> list[str]:
    """The months before `first_month` in which the share part fails (empty when there is no first month)."""
    if len(share_flags) != len(MONTHS):
        raise ValueError("one flag per month of MONTHS is required")
    if first_month is None:
        return []
    return [month for month, flag in zip(MONTHS, share_flags, strict=True) if month < first_month and not flag]


def apply_input_rule(counts: Sequence[MonthCounts]) -> dict[str, SignalRule]:
    """The verdict for each signal. The reasons are tested in the order of the study brief."""
    verdicts: dict[str, SignalRule] = {}
    for signal in SIGNALS:
        flags = [meets_rule(c.symbols_with_input[signal], c.symbols_with_bars) for c in counts]
        shares = [meets_share(c.symbols_with_input[signal], c.symbols_with_bars) for c in counts]
        first = first_usable_month(flags)
        masked = masked_months(shares, first)
        reason: str | None = None
        if first is None:
            reason = REASON_NO_MONTH
        elif first > LATEST_FIRST_MONTH:
            reason = REASON_LATE
        verdicts[signal] = SignalRule(reason is None, reason, first, masked)
    return verdicts


# ---------------------------------------------------------------------------------------------------------------------
# Output text
# ---------------------------------------------------------------------------------------------------------------------


def _csv_text(header: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    buffer = io.StringIO()
    buffer.write(f"# {MARKING}\n")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow(["" if value is None else value for value in row])
    return buffer.getvalue()


def _md_table(header: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "| :--- | " + " | ".join(["---:"] * (len(header) - 1)) + " |"]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return lines


def _name_line_lines(counter: Counter[tuple[str, ...]]) -> list[str]:
    ordered = sorted(counter.items(), key=lambda item: (-item[1], ",".join(item[0])))
    lines = [f"name lines: {len(ordered)} distinct"]
    for fields, files in ordered[:MAX_NAME_LINES_SHOWN]:
        shown = ",".join(fields) if is_name_line(fields) else "not printed"
        lines.append(f"name line, files {files}: {shown}")
    if len(ordered) > MAX_NAME_LINES_SHOWN:
        lines.append(f"and {len(ordered) - MAX_NAME_LINES_SHOWN} more distinct name lines not shown")
    return lines


def _header_word(with_name: int, differs: int) -> str:
    if differs > 0:
        return "differs"
    return "match" if with_name > 0 else "no name line"


# ---------------------------------------------------------------------------------------------------------------------
# The command `count`
# ---------------------------------------------------------------------------------------------------------------------


def _setup(args: argparse.Namespace) -> tuple[PullPlan, tuple[str, ...]]:
    out = Path(args.out)
    taken = [name for name in OUTPUT_NAMES if (out / name).exists()]
    if taken:
        raise BadInput(f"--out already holds {', '.join(taken)}")
    included = included_symbols(load_classes(args.classes))
    plan = plan_pull(Path(args.pulls), PULL_ID)
    _refuse_repeated_keys(plan)
    # The text names no symbol. `rule` drops every line of a table that starts with `#`, so such a symbol would vanish
    # from its input while `count` had written it, and the two commands would disagree.
    if any(symbol.startswith("#") and symbol in plan.entries for symbol in included):
        raise BadInput("an included symbol in scope starts with the comment character")
    return plan, included


def _refuse_repeated_keys(plan: PullPlan) -> None:
    """Refuse a manifest that lists one key more than once, before any archive is opened.

    `plan_pull` judges each `(period, key)` on its own, so a key listed under 2024-12 and again under 2025-01 would be
    counted as not opened for the second listing and still be opened for the first. Every such key is a key that
    appears twice in the whole manifest, so one count over the manifest covers a key of an opened entry that is also
    listed under a sealed period, and a key listed under two symbols.

    This check reads the manifest a second time, so a manifest changed between `plan_pull` and here could list a key
    once under a sealed period while the plan, built from the first read, still opens it. Each `(symbol, key)` the plan
    opens must therefore be listed in this read under the same symbol and under a period that starts before the end of
    exploration, and under no period at or after it. The texts name no key, symbol or period.
    """
    pull = open_pull(plan.directory)
    listed = Counter(key for pairs in pull.files.values() for _period, key in pairs)
    if any(times > 1 for times in listed.values()):
        raise BadInput("the manifest lists a key more than once")
    planned = {(symbol, key) for symbol, pairs in plan.entries.items() for key, _rows in pairs}
    early: set[tuple[str, str]] = set()
    sealed: set[str] = set()
    for symbol, pairs in pull.files.items():
        for period, key in pairs:
            if period_start_ms(period) >= EXPLORE_END_MS:
                sealed.add(key)
            else:
                early.add((symbol, key))
    if any(key in sealed for _symbol, key in planned):
        raise BadInput("a key the plan opens is listed under a sealed period")
    if not planned <= early:
        raise BadInput("a key the plan opens is not listed under an earlier period of its symbol")


def _report_setup_error(exc: Exception) -> None:
    if isinstance(exc, BadInput):
        print(f"bad input: {exc}", file=sys.stderr)
    elif isinstance(exc, UniverseError):
        print(f"bad input: UniverseError: {exc}", file=sys.stderr)
    else:
        # The message of an OSError names a path and that of a decoder may quote data, so only the class is printed.
        print(f"bad input: {type(exc).__name__}", file=sys.stderr)


def _report_run_error(exc: Exception) -> None:
    if isinstance(exc, DataError):
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
    elif isinstance(exc, zlib.error):
        print("error: zlib.error", file=sys.stderr)
    else:
        print(f"error: {type(exc).__name__}", file=sys.stderr)


def _write_new(path: Path, data: bytes, mode: int | None = None) -> None:
    with path.open("xb") as handle:
        handle.write(data)
    if mode is not None:
        os.chmod(path, mode)


def run_count(args: argparse.Namespace) -> int:
    started = time.monotonic()
    try:
        plan, included = _setup(args)
    except (BadInput, ValueError, OSError, KeyError) as exc:
        _report_setup_error(exc)
        return 2
    in_scope = [symbol for symbol in included if symbol in plan.entries]
    try:
        results = [read_symbol(plan.directory, symbol, plan.entries[symbol]) for symbol in in_scope]
        month_rows = [row for result in results for row in result.months]
        monthly = monthly_counts(month_rows, frozenset(in_scope))
        total = Counter[str]()
        for result in results:
            total.update(result.counts)
            total["offGrid"] += result.off_grid
            total["duplicates"] += result.duplicates
        header_counter: Counter[tuple[str, ...]] = Counter()
        opened = with_name = differs = 0
        for result in results:
            for header in result.headers:
                opened += 1
                if header is not None:
                    with_name += 1
                    header_counter[header] += 1
                    if header != EXPECTED_KLINE_HEADER:
                        differs += 1
        cut = sum(result.cut for result in results)
        manifest_differ = sum(result.manifest_differ for result in results)
        not_12 = sum(result.field_count_not_12 for result in results)
        coverage_rows = [
            [result.symbol, result.counts["rows"], result.off_grid, result.duplicates]
            + [result.counts[name] for name in COVERAGE_COLUMNS[4:]]
            for result in results
        ]
        by_symbol_rows = [
            [row.symbol, row.month, row.bar_days, row.avol_usable_days, row.ats_usable_days, row.vret_usable_days]
            for row in month_rows
        ]
        monthly_rows = [
            [c.month, c.symbols_with_bars, *(c.symbols_with_input[signal] for signal in SIGNALS)] for c in monthly
        ]
        lines = [
            f"kline header check: {_header_word(with_name, differs)}, files with another header {differs}, "
            f"files with no name line {opened - with_name}",
            MARKING,
            f"{PULL_ID}: files {plan.files}, in scope opened {opened}, not opened (named 2025-01 or later) "
            f"{plan.not_opened}, rows cut at the seal {cut}, manifest rows differ {manifest_differ}, "
            f"rows with a field count other than 12 {not_12}",
            *_name_line_lines(header_counter),
            f"rows over the included symbols: unique rows {total['rows']}, duplicates {total['duplicates']}, "
            f"off grid {total['offGrid']}, volume zero {total['volumeZero']}, volume other {total['volumeOther']}, "
            f"bars {total['barRows']}",
            f"quote volume on bars: missing {total['quoteVolumeMissing']}, negative {total['quoteVolumeNegative']}, "
            f"zero {total['quoteVolumeZero']}, usable {total['quoteVolumeUsable']}",
            f"trades on bars: missing {total['tradesMissing']}, negative {total['tradesNegative']}, "
            f"zero {total['tradesZero']}, above zero {total['tradesPositive']}, "
            f"not a whole number {total['tradesNotWhole']}, usable for ats {total['atsUsable']}",
            f"included symbols {len(included)}, with a period before 2025 {len(in_scope)}, "
            f"without {len(included) - len(in_scope)}",
            *_md_table(list(MONTHLY_COLUMNS), monthly_rows),
            f"classes: {args.classes}",
        ]
        log_text = "\n".join(lines) + "\n"
        texts = {
            "coverage.csv": _csv_text(COVERAGE_COLUMNS, coverage_rows),
            "monthly_by_symbol.csv": _csv_text(MONTHLY_BY_SYMBOL_COLUMNS, by_symbol_rows),
            "monthly.csv": _csv_text(MONTHLY_COLUMNS, monthly_rows),
            "stage0.log": log_text,
        }
        out = Path(args.out)
        if not out.exists():
            out.mkdir(parents=True, mode=0o700)
            os.chmod(out, 0o700)
        hashes: list[str] = []
        for name in OUTPUT_NAMES:
            data = texts[name].encode("utf-8")
            _write_new(out / name, data)
            hashes.append(f"{out / name} sha256 {hashlib.sha256(data).hexdigest()}")
    except (ValueError, OSError, zipfile.BadZipFile, zlib.error, EOFError, ArithmeticError, RuntimeError) as exc:
        _report_run_error(exc)
        return 2
    print("\n".join([*lines, *hashes, f"elapsed {time.monotonic() - started:.1f}"]))
    return 0


# ---------------------------------------------------------------------------------------------------------------------
# The command `rule`
# ---------------------------------------------------------------------------------------------------------------------


def _read_once(path: Path) -> tuple[str, str]:
    """The text of a file and the sha256 of the very bytes that were decoded, from one read of the file."""
    data = path.read_bytes()
    return data.decode("utf-8"), hashlib.sha256(data).hexdigest()


def _read_table(name: str, text: str, header: Sequence[str]) -> list[list[str]]:
    """The rows of a CSV of `count` (lines starting with `#` skipped), refused when its header differs."""
    lines = [line for line in text.splitlines() if not line.startswith("#")]
    rows = [row for row in csv.reader(lines) if row]
    if not rows or rows[0] != list(header):
        raise BadInput(f"{name}: the header differs from the one count writes")
    body = rows[1:]
    if any(len(row) != len(header) for row in body):
        raise BadInput(f"{name}: a row has the wrong number of fields")
    return body


def _whole(text: str, where: str) -> int:
    if _WHOLE_NUMBER.fullmatch(text) is None:
        raise BadInput(f"{where}: a count is not a whole number at or above 0")
    return int(text)


@dataclass(frozen=True)
class Stage0:
    """The validated output of `count` and the sha256 of the bytes of each table that was parsed."""

    month_rows: list[MonthRow]
    coverage: dict[str, dict[str, int]]
    monthly_sha256: str
    coverage_sha256: str


def load_stage0(stage0: Path) -> Stage0:
    """The month rows of `monthly_by_symbol.csv` and the counts of `coverage.csv` by symbol, both validated.

    No count of `coverage.csv` enters the rule. The file is read for its header, its symbol set and its counts being
    whole numbers. Each file is read once, and its sha256 is the one of the bytes that were parsed, so that the verdict
    is tied to the run.

    A row of `monthly_by_symbol.csv` is refused when it has more days with a bar than the month has days, when its
    `avolUsableDays` and `vretUsableDays` differ (both are the days with a usable quote volume), or when its
    `atsUsableDays` is above its `avolUsableDays` (every day usable for `ats` is usable for `avol`).
    """
    coverage_text, coverage_sha256 = _read_once(stage0 / "coverage.csv")
    coverage: dict[str, dict[str, int]] = {}
    for row in _read_table("coverage.csv", coverage_text, COVERAGE_COLUMNS):
        # CHOICE: a repeated symbol in coverage.csv is refused too (the brief lists it for coverage.csv in part 2).
        if row[0] in coverage:
            raise BadInput("coverage.csv: a symbol is repeated")
        coverage[row[0]] = {
            name: _whole(text, "coverage.csv") for name, text in zip(COVERAGE_COLUMNS[1:], row[1:], strict=True)
        }
    monthly_text, monthly_sha256 = _read_once(stage0 / "monthly_by_symbol.csv")
    month_rows: list[MonthRow] = []
    seen: set[tuple[str, str]] = set()
    for row in _read_table("monthly_by_symbol.csv", monthly_text, MONTHLY_BY_SYMBOL_COLUMNS):
        symbol, month = row[0], row[1]
        if month not in MONTHS:
            raise BadInput("monthly_by_symbol.csv: a month is outside 2020-01 to 2024-12")
        if symbol not in coverage:
            raise BadInput("monthly_by_symbol.csv: a symbol is absent from coverage.csv")
        if (symbol, month) in seen:
            raise BadInput("monthly_by_symbol.csv: a symbol and month are repeated")
        seen.add((symbol, month))
        bar_days, avol_days, ats_days, vret_days = (_whole(text, "monthly_by_symbol.csv") for text in row[2:])
        if bar_days > DAYS_IN_MONTH[month]:
            raise BadInput("monthly_by_symbol.csv: a month row has more days with a bar than the month has days")
        if avol_days != vret_days:
            raise BadInput("monthly_by_symbol.csv: a month row has avolUsableDays and vretUsableDays that differ")
        if ats_days > avol_days:
            raise BadInput("monthly_by_symbol.csv: a month row has atsUsableDays above avolUsableDays")
        month_rows.append(MonthRow(symbol, month, bar_days, avol_days, ats_days, vret_days))
    for symbol in coverage:
        if any((symbol, month) not in seen for month in MONTHS):
            raise BadInput("monthly_by_symbol.csv: a symbol lacks one of the 60 months")
    return Stage0(month_rows, coverage, monthly_sha256, coverage_sha256)


def verdict_lines(verdicts: Mapping[str, SignalRule]) -> list[str]:
    """The printed lines of the verdict, one per signal, then the signals entering."""
    lines: list[str] = []
    for signal in SIGNALS:
        rule = verdicts[signal]
        first = rule.first_month if rule.first_month is not None else "none"
        if rule.enters:
            listing = ", ".join(rule.masked) if rule.masked else "none"
            lines.append(f"{signal}: enters Stage 1, F_s {first}, months made unusable {len(rule.masked)}: {listing}")
        else:
            lines.append(f"{signal}: leaves Stage 1 ({rule.reason}), F_s {first}")
    entering = [signal for signal in SIGNALS if verdicts[signal].enters]
    lines.append("signals entering: " + (", ".join(entering) if entering else "none"))
    if not entering:
        lines.append("AS1 closed unrun")
    return lines


def run_rule(args: argparse.Namespace) -> int:
    try:
        out = Path(args.out)
        if out.exists():
            raise BadInput("--out already exists")
        stage0 = Path(args.stage0)
        classes = load_classes(args.classes)
        included = frozenset(included_symbols(classes))
        loaded = load_stage0(stage0)
        try:
            counts = monthly_counts(loaded.month_rows, included)
        except ValueError:
            raise BadInput("monthly_by_symbol.csv: a month row has more usable days than days with a bar") from None
        verdicts = apply_input_rule(counts)
        document = {
            "marking": MARKING,
            "schema": SCHEMA,
            # CHOICE: the three key names of `inputs` (the brief fixes the keys of the file, not the names inside).
            "inputs": {
                "monthlyBySymbolSha256": loaded.monthly_sha256,
                "coverageSha256": loaded.coverage_sha256,
                "classesSha256": classes.file_sha256,
            },
            "monthly": [
                {
                    "month": c.month,
                    "symbolsWithBars": c.symbols_with_bars,
                    **{f"{signal}Input": c.symbols_with_input[signal] for signal in SIGNALS},
                }
                for c in counts
            ],
            "signals": {
                signal: {
                    "enters": verdicts[signal].enters,
                    "reason": verdicts[signal].reason,
                    "firstMonth": verdicts[signal].first_month,
                    "masked": verdicts[signal].masked,
                }
                for signal in SIGNALS
            },
        }
        data = (json.dumps(document, sort_keys=True, indent=1, allow_nan=False) + "\n").encode("utf-8")
        _write_new(out, data, 0o444)
        lines = [
            *verdict_lines(verdicts),
            f"{out} sha256 {hashlib.sha256(data).hexdigest()}",
            f"{stage0 / 'monthly_by_symbol.csv'} sha256 {loaded.monthly_sha256}",
            f"{stage0 / 'coverage.csv'} sha256 {loaded.coverage_sha256}",
            f"{args.classes} sha256 {classes.file_sha256}",
        ]
    except (BadInput, ValueError, OSError, KeyError) as exc:
        _report_setup_error(exc)
        return 2
    print("\n".join(lines))
    return 0


# ---------------------------------------------------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sandbox.checks.as1_activity_coverage")
    commands = parser.add_subparsers(dest="command", required=True)
    count = commands.add_parser("count", help="count the um-1d pull")
    count.add_argument("--pulls", required=True, help="a folder that holds the um-1d pull folder")
    count.add_argument("--out", required=True)
    count.add_argument("--classes", required=True, help="the X1 classes file")
    rule = commands.add_parser("rule", help="apply the input rule to the output of count")
    rule.add_argument("--stage0", required=True, help="the --out folder of count")
    rule.add_argument("--classes", required=True)
    rule.add_argument("--out", required=True, help="the verdict file to write, refused if it exists")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return run_count(args) if args.command == "count" else run_rule(args)


if __name__ == "__main__":
    raise SystemExit(main())
