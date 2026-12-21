"""The return-free checks of horizon-zf1 (stage A on lock draft 4, section 3; Part A0 on lock draft 12): C1, C1 (fold
manifest and markets.json), C2, C3, C4, C6, C7 and C9.

C1 (fold manifest and markets.json), command `foldmarkets` (lock draft 21, section 3, row C1): the
`rows_size_price_mismatch` of every day of the fold manifest and `supported_price_decimals + supported_size_decimals`
of every perp market of `markets.json`. It reads no day file. It has its own manifest reader,
`read_manifest_as_fold_does`, because the C1 text asks for what the fold's own reader does
(`lighter/fold_trades.read_manifest`): the last line per date wins, and a blank or malformed line is skipped and
counted. `data.read_fold_manifest` stops on a malformed line, which is right for C11 and the run and is not what C1
says. This reader also differs from both of those readers in two ways: it is strict about the form of `date` (an ISO
date as `dt.date.isoformat()` writes it), and it reads no field of a line outside FIRST_DAY to HARD_LAST.

Part A0 (lock draft 12) adds three checks that read the event clock and the fee class of `fields.py`: `types` (the
trigger of C3), `clocknull` (the population part of C4) and the rewritten `accounts` (C7). They need the sets file,
SPAN_FIRST and the declared clock unit, and each asserts the unit on every row group before any class is assigned.

Every function returns a JSON-ready dict of counts, shares and quantiles. None of them reads a price, a size or an
amount (the reader of `horizon/zf1/data.py` refuses those columns), joins a fee class to a price, or outputs an account
id: accounts are grouped for counts, shares and ranks only.

POPULATIONS
- C2 counts the prints (rule 2 item 5) of every market the file lists or not, so that the by-market-type view can show
  whether fees differ for spot. Its first-positive-day figure is given for all prints and for perp prints. C3's
  descriptive figures (`fees`), C4's descriptive figures and C6 (`clock`) use the prints of perp markets only (the
  judged population). A row of which either account id is missing is dropped by the print filter (rule 2 item 5): a
  null id is counted per month in `rows_dropped_null_account` and an id of 0 (with no null) in
  `rows_dropped_zero_account`. Stage A dropped null ids only and read 0 as an ordinary value, Part A0 treats 0 as
  missing as well (lock draft 12). Part A0 also added: the `types` check (the C3 trigger) counts the rows that
  are not prints by reason (`NOT_PRINT_REASONS`) and judges the prints, `clocknull` (the population part of C4) reads
  the perp `trade` rows before the item 5 drop, and C7 (`accounts`) reads those rows before the equal-account and
  missing-account drops, counts null and 0 ids apart by file month, and takes its fee-value shares from the prints that
  have both ids.
- A day file that is absent from the requested range is listed under `days_missing` and skipped (C9 is the check that
  fails on it). A range with no file at all is an error.

PASSES AND MEMORY
- `run_pass` reads each day file once, one row group at a time (after the reader's first pass over the block time
  column alone), and feeds every accumulator, so C2 to C7 cost one read of the archive. Per-file state is bounded by the
  day: C3 keeps about 40 bytes per print and role of the day, C4 and C6 about 30 bytes per print, all released at the
  end of the day, except what crosses midnight (below).
- Across midnight, when both day files are present and the days are consecutive: C4 carries the last print of each
  market of a day (id and clock) to the next day, so the pair of prints around midnight is compared. C6 holds the
  per-order summary (market, order id, number of prints, lowest and highest clock) of the last day until the next day
  has been read, so a taker order that fills on both sides of midnight is one order with its clocks from both days. It
  is counted once, in the month of the earlier day. An order that spans three days is counted as two. A missing day
  file ends the carry.
- State that crosses days is compact: C3 keeps, per role, two dicts of integers keyed by account (the last value code
  and the count of value changes), so its memory is O(distinct accounts). C7 keeps, per month and fee value, a dict
  of account to fill count, so O(distinct accounts x months x fee values). C2 keeps a counter keyed by market, month and
  value code, capped at MAX_DISTINCT_VALUES distinct values per role (further values count as `other`).
- Changes across a day without a file are counted as if the days were adjacent.

MONTH: ONE definition everywhere, the UTC month of the block time `timestamp`. The reader refuses a day file with a row
outside the file's own UTC day, so that month is always the month of the file name too (# CHOICE: the lock text does not
say which, and the clock `x` can cross midnight, so the block time is used and never the clock).

FEE VALUE KEYS: a fee value is read as a number or string and written as a plain key (an integer-valued float reads
`2`, a decimal is written exactly, never rounded to 28 digits). Null and zero are kept apart: null is its own code,
never a string key, so a fee string `(null)` is a value of its own. In an output table keyed by value a real value that
reads `(null)` or `(other)` is written in JSON quotes.
"""

from __future__ import annotations

import datetime as dt
import heapq
import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from horizon.zf1 import data, fields
from horizon.zf1.data import DataError, key_is_positive, key_is_zero, value_key

MAX_DISTINCT_VALUES = 10_000
VALUE_CODE_SPAN = 16_384
NULL_CODE = 0
OTHER_CODE = 1
MONTH_SPAN = 4_096

CHANGE_BUCKETS = (("0", 0, 0), ("1", 1, 1), ("2", 2, 2), ("3-5", 3, 5), ("6-10", 6, 10), ("11-100", 11, 100))
CHANGE_TOP_LABEL = "101+"
UNIT_BY_EXPONENT = {-3: "s", 0: "ms", 3: "us", 6: "ns"}
DIFF_QUANTILES = (0.001, 0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99, 0.999)
DIFF_EDGES_MS = np.concatenate(
    [[-86_400_000.0, -60_000.0, -10_000.0], np.arange(-1_000.0, 5_001.0), [10_000.0, 60_000.0, 86_400_000.0]]
)
TOP_N = 10


@dataclass(frozen=True)
class Columns:
    """Names of the two fee columns and of the event clock (not known until C1 and C4 find them)."""

    maker_fee: str = data.DEFAULT_MAKER_FEE
    taker_fee: str = data.DEFAULT_TAKER_FEE
    clock: str = data.DEFAULT_CLOCK

    def __post_init__(self) -> None:
        # The one shared allow-list of C2, C3, C4, C6 and C7: a column that holds an account id, an order id or a time
        # is never read as a fee value, whatever the command line says.
        data.check_fee_column(self.maker_fee, "maker")
        data.check_fee_column(self.taker_fee, "taker")
        data.check_clock_column(self.clock)


# ---------------------------------------------------------------- small helpers


def month_codes(ts_ms: np.ndarray) -> np.ndarray:
    """Months since 1970-01 of epoch-millisecond times."""
    return np.asarray(ts_ms, dtype=np.int64).astype("datetime64[ms]").astype("datetime64[M]").astype(np.int64)


def month_label(code: int) -> str:
    return str(np.datetime64(int(code), "M"))


def day_month(day: dt.date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


RESERVED_LABELS = ("(null)", "(other)")


class ValueCodes:
    """Small integer codes for the distinct values of one fee column. 0 is null, 1 is `other`, values start at 2."""

    def __init__(self, cap: int = MAX_DISTINCT_VALUES) -> None:
        self.cap = cap
        self._by_key: dict[str, int] = {}
        self.labels: list[str] = ["null", "other"]
        self.positive: set[int] = set()

    def code(self, key: str | None) -> int:
        if key is None:
            return NULL_CODE
        known = self._by_key.get(key)
        if known is not None:
            return known
        if len(self._by_key) >= self.cap:
            return OTHER_CODE
        code = len(self.labels)
        self._by_key[key] = code
        self.labels.append(key)
        if key_is_positive(key):
            self.positive.add(code)
        return code

    def classify(self, column: pa.ChunkedArray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Per row: its code, whether its value is positive and whether it is zero (null is neither).

        The positive and zero flags come from the value itself, never from the capped table, so a first positive fee
        that arrives after the cap still sets the first-positive day.
        """
        arr = column.combine_chunks()
        if len(arr) == 0:
            return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=bool), np.zeros(0, dtype=bool)
        enc = pc.dictionary_encode(arr)
        if isinstance(enc, pa.ChunkedArray):
            enc = enc.combine_chunks()
        keys = [value_key(v) for v in enc.dictionary.to_pylist()]
        lookup = np.array([self.code(k) for k in keys] or [NULL_CODE], dtype=np.int64)
        is_pos = np.array([k is not None and key_is_positive(k) for k in keys] or [False], dtype=bool)
        is_zero = np.array([k is not None and key_is_zero(k) for k in keys] or [False], dtype=bool)
        idx = np.asarray(pc.fill_null(enc.indices, -1).to_numpy(zero_copy_only=False), dtype=np.int64)
        present = idx >= 0
        safe = np.maximum(idx, 0)
        return np.where(present, lookup[safe], NULL_CODE), present & is_pos[safe], present & is_zero[safe]

    def codes_for(self, column: pa.ChunkedArray) -> np.ndarray:
        return self.classify(column)[0]

    def label(self, code: int) -> str:
        return self.labels[code]

    def output_label(self, code: int) -> str:
        """The label of a code in a table keyed by value: null `(null)`, other `(other)`, a real value as it reads,
        except that a real value equal to a reserved label is written in JSON quotes so that it cannot collide."""
        if code == NULL_CODE:
            return "(null)"
        if code == OTHER_CODE:
            return "(other)"
        text = self.labels[code]
        return json.dumps(text) if text in RESERVED_LABELS else text


def merge_counts(target: dict[int, int], values: np.ndarray) -> None:
    if len(values) == 0:
        return
    uniq, cnt = np.unique(values, return_counts=True)
    for k, v in zip(uniq.tolist(), cnt.tolist(), strict=True):
        target[k] = target.get(k, 0) + v


def clock_array(table: pa.Table, name: str, label: str = "") -> tuple[np.ndarray, np.ndarray]:
    """The event clock as (int64 values with nulls as 0, null mask). Integer and timestamp columns are accepted."""
    col = table.column(name)
    arr = col.combine_chunks()
    if pa.types.is_timestamp(col.type):
        arr = arr.cast(pa.int64())
    elif not pa.types.is_integer(col.type):
        raise DataError(f"{label or 'table'}: clock column {name} is {col.type}, an integer or timestamp is needed")
    null = np.asarray(arr.is_null().to_numpy(zero_copy_only=False), dtype=bool)
    vals = np.asarray(pc.fill_null(arr, 0).to_numpy(zero_copy_only=False), dtype=np.int64)
    return vals, null


def quantile_from_hist(counts: np.ndarray, edges: np.ndarray, q: float) -> float | None:
    total = int(counts.sum())
    if total == 0:
        return None
    target = q * total
    cum = np.cumsum(counts)
    i = int(np.searchsorted(cum, target, side="left"))
    i = min(i, len(counts) - 1)
    if i == 0:
        return float(edges[0])
    if i >= len(edges):
        return float(edges[-1])
    before = float(cum[i - 1])
    frac = (target - before) / float(counts[i]) if counts[i] else 0.0
    return float(edges[i - 1] + min(max(frac, 0.0), 1.0) * (edges[i] - edges[i - 1]))


def _share(num: int, den: int) -> float | None:
    return None if den == 0 else num / den


# ---------------------------------------------------------------- the arguments of C3, C4's population part and C7


@dataclass(frozen=True)
class FieldSetup:
    """What `types`, `clocknull` and `accounts` share: the sets file (read once, with its sha256), SPAN_FIRST and the
    declared unit of the event clock. The clock column's name is in `Columns`."""

    sets: fields.FeeSets
    sets_sha256: str
    span_first: dt.date
    clock_unit: str


def field_setup(sets_path: Path | str, span_first: dt.date, clock_unit: str) -> FieldSetup:
    fields.check_span_first(span_first)
    fields.check_clock_unit(clock_unit)
    sets, sha = fields.read_sets(sets_path)
    return FieldSetup(sets=sets, sets_sha256=sha, span_first=span_first, clock_unit=clock_unit)


def fee_keys(column: pa.ChunkedArray) -> tuple[list[str | None], np.ndarray]:
    """The distinct value keys of a fee column and, per row, the index of its key (-1 for a null)."""
    arr = column.combine_chunks()
    if len(arr) == 0:
        return [], np.zeros(0, dtype=np.int64)
    enc = pc.dictionary_encode(arr)
    if isinstance(enc, pa.ChunkedArray):
        enc = enc.combine_chunks()
    keys = [value_key(v) for v in enc.dictionary.to_pylist()]
    index = np.asarray(pc.fill_null(enc.indices, -1).to_numpy(zero_copy_only=False), dtype=np.int64)
    return keys, index


@dataclass(frozen=True)
class EventClock:
    """The event clock of the rows of one table: microseconds (0 where missing), the missing mask and, apart, the null
    and the zero rows."""

    x_us: np.ndarray
    missing: np.ndarray
    null: np.ndarray
    zero: np.ndarray


def read_event_clock(table: pa.Table, name: str, unit: str, block_time_ms: np.ndarray, label: str) -> EventClock:
    """Read the clock column, convert it to microseconds and assert the unit against the block time. Every class of
    every row is assigned after this call, so a wrong unit stops the read before any class exists."""
    # CHOICE: the unit is asserted on every present clock of the rows passed in (perp trade rows, before the print
    # rules), not on prints only, so a wrong unit can stop a command on a row that is not a print.
    raw, null = clock_array(table, name, label)
    x_us, missing = fields.event_clock_us(raw, unit, null, label)
    fields.assert_clock_unit(x_us, block_time_ms, label)
    return EventClock(x_us=x_us, missing=missing, null=null, zero=missing & ~null)


def clock_day_numbers(clock: EventClock, file_day: dt.date) -> np.ndarray:
    """The UTC day (days since 1970-01-01) of each row: that of `x`, or the file's day when `x` is null or zero."""
    return np.where(clock.missing, fields.day_number(file_day), np.floor_divide(clock.x_us, fields.US_PER_DAY))


def month_of_day_number(day: int) -> str:
    return str(np.datetime64(int(day), "D").astype("datetime64[M]"))


# ---------------------------------------------------------------- the pass over the day files


def run_pass(archive_root: Path | str, days: Sequence[dt.date], accumulators: Sequence[Any]) -> dict[str, Any]:
    """Read each present day file once and feed every accumulator. Returns what was read and what was absent."""
    columns: list[str] = []
    for acc in accumulators:
        columns.extend(acc.columns)
    columns = list(dict.fromkeys(columns))
    read: list[dt.date] = []
    missing: list[str] = []
    for day in days:
        if not data.day_file_exists(archive_root, day):
            missing.append(day.isoformat())
            continue
        label = data.archive_day_name(day)
        for table in data.read_day(archive_root, day, columns):
            for acc in accumulators:
                with data.arrow_guard(label, f"updating {type(acc).__name__}"):
                    acc.update(day, table)
        for acc in accumulators:
            with data.arrow_guard(label, f"ending the day in {type(acc).__name__}"):
                acc.end_day(day)
        read.append(day)
    if not read:
        raise DataError("no day file of the requested range exists")
    for acc in accumulators:
        acc.finish()
    return {
        "days_requested": len(days),
        "days_read": len(read),
        "first_day_read": read[0].isoformat(),
        "last_day_read": read[-1].isoformat(),
        "days_missing": missing,
    }


# ---------------------------------------------------------------- C1 schema


def check_schema(archive_root: Path | str, days: Sequence[dt.date]) -> dict[str, Any]:
    """C1: per day file, from the Parquet footer only: column names and types, row counts, summed null counts.

    The footer's min and max statistics are never read or written. A null count the writer did not store is null.
    """
    schemas: list[list[dict[str, str]]] = []
    index: dict[tuple[tuple[str, str], ...], int] = {}
    out_days: list[dict[str, Any]] = []
    first_day_by_column: dict[str, str] = {}
    change_days: list[str] = []
    missing: list[str] = []
    previous: int | None = None
    for day in days:
        if not data.day_file_exists(archive_root, day):
            missing.append(day.isoformat())
            continue
        pf, label = data.open_day_file(archive_root, day)
        nulls: dict[str, int | None] = {}
        with data.arrow_guard(label, "reading the footer"):
            signature = tuple((f.name, str(f.type)) for f in pf.schema_arrow)
            meta = pf.metadata
            leaves = [meta.schema.column(j).path for j in range(meta.num_columns)]
            for j, name in enumerate(leaves):
                total: int | None = 0
                for i in range(meta.num_row_groups):
                    stats = meta.row_group(i).column(j).statistics
                    if stats is None or not stats.has_null_count or total is None:
                        total = None
                    else:
                        total += int(stats.null_count)
                nulls[name] = total
        if signature not in index:
            index[signature] = len(schemas)
            schemas.append([{"name": n, "type": t} for n, t in signature])
        sid = index[signature]
        out_days.append(
            {
                "date": day.isoformat(),
                "rows": int(meta.num_rows),
                "row_groups": int(meta.num_row_groups),
                "schema_id": sid,
                "null_counts": nulls,
            }
        )
        for name, _type in signature:
            first_day_by_column.setdefault(name, day.isoformat())
        if previous is not None and previous != sid:
            change_days.append(day.isoformat())
        previous = sid
    if not out_days:
        raise DataError("no day file of the requested range exists")
    return {
        "schemas": schemas,
        "days": out_days,
        "first_day_by_column": first_day_by_column,
        "schema_change_days": change_days,
        "days_missing": missing,
    }


# ---------------------------------------------------------------- C2 and C3


def _bucket_changes(per_account: Mapping[int, int]) -> dict[str, int]:
    out = {label: 0 for label, _lo, _hi in CHANGE_BUCKETS}
    out[CHANGE_TOP_LABEL] = 0
    for value in per_account.values():
        for label, lo, hi in CHANGE_BUCKETS:
            if lo <= value <= hi:
                out[label] += 1
                break
        else:
            out[CHANGE_TOP_LABEL] += 1
    return out


class FeeCheck:
    """C2 (fee values) and C3 (class stability) in one accumulator."""

    def __init__(self, types: Mapping[int, str], cols: Columns | None = None) -> None:
        self.types = dict(types)
        self.cols = cols or Columns()
        self.columns = (*data.PRINT_FILTER_COLUMNS, "is_maker_ask", "id", self.cols.maker_fee, self.cols.taker_fee)
        self.perp = np.array(sorted(i for i, k in self.types.items() if k == data.PERP), dtype=np.int64)
        self.registries = {"maker": ValueCodes(), "taker": ValueCodes()}
        self.counts = data.PrintCounts()
        # C2. The first positive and the first zero day are scalars per role and scope, set from the value of each
        # row and not from the capped table of distinct values.
        self.core: dict[str, Counter] = {"maker": Counter(), "taker": Counter()}
        self.first_positive: dict[str, dict[str, str]] = {"all_prints": {}, "perp_prints": {}}
        self.first_zero: dict[str, dict[str, str]] = {"all_prints": {}, "perp_prints": {}}
        # C3, one day at a time
        self._day_rows: dict[str, list[tuple[np.ndarray, ...]]] = {"maker": [], "taker": []}
        self.rows_excluded_c3 = 0
        self.rows_perp_prints = 0
        self.stab: dict[str, dict[str, Any]] = {
            role: {
                "fills": 0,
                "pairs": 0,
                "multi_pairs": 0,
                "multi_fills": 0,
                "by_month": {},
            }
            for role in ("maker", "taker")
        }
        self._last_code: dict[str, dict[int, int]] = {"maker": {}, "taker": {}}
        self._changes: dict[str, dict[int, int]] = {"maker": {}, "taker": {}}

    def update(self, day: dt.date, table: pa.Table) -> None:
        label = data.archive_day_name(day)
        keep, counts = data.filter_prints(table, self.types, perp_only=False, label=label)
        self.counts.add(counts)
        if not keep.any():
            return
        t = table.filter(pa.array(keep))
        mid, mid_null = data.int_column(t, "market_id", label)
        mid = np.where(mid_null, -1, mid)
        ts, _ = data.int_column(t, data.BLOCK_TIME, label)
        months = month_codes(ts)
        is_perp = np.isin(mid, self.perp)
        side, side_null = data.bool_column(t, "is_maker_ask", label)
        ask, ask_null = data.int_column(t, "ask_account_id", label)
        bid, bid_null = data.int_column(t, "bid_account_id", label)
        ids, _ = data.int_column(t, "id", label)
        usable = is_perp & ~side_null & ~ask_null & ~bid_null
        self.rows_perp_prints += int(is_perp.sum())
        self.rows_excluded_c3 += int((is_perp & ~usable).sum())
        accounts = {"maker": np.where(side, ask, bid), "taker": np.where(side, bid, ask)}
        for role, name in (("maker", self.cols.maker_fee), ("taker", self.cols.taker_fee)):
            reg = self.registries[role]
            codes, positive, zero = reg.classify(t.column(name))
            key = ((mid + 1) * MONTH_SPAN + months) * VALUE_CODE_SPAN + codes
            uniq, cnt = np.unique(key, return_counts=True)
            for k, v in zip(uniq.tolist(), cnt.tolist(), strict=True):
                rest, code = divmod(k, VALUE_CODE_SPAN)
                market_plus, month = divmod(rest, MONTH_SPAN)
                self.core[role][(market_plus - 1, month, code)] += v
            for table_of_days, flag in ((self.first_positive, positive), (self.first_zero, zero)):
                for scope, sel in (("all_prints", flag), ("perp_prints", flag & is_perp)):
                    if sel.any():
                        previous = table_of_days[scope].get(role)
                        table_of_days[scope][role] = min(previous, day.isoformat()) if previous else day.isoformat()
            self._day_rows[role].append((accounts[role][usable], mid[usable], codes[usable], ts[usable], ids[usable]))

    def finish(self) -> None:
        return None

    def end_day(self, day: dt.date) -> None:
        month = day_month(day)
        for role in ("maker", "taker"):
            parts = self._day_rows[role]
            self._day_rows[role] = []
            if not parts:
                continue
            acct, mid, code, ts, ids = (np.concatenate([p[i] for p in parts]) for i in range(5))
            n = len(acct)
            if n == 0:
                continue
            stab = self.stab[role]
            # stability: distinct fee values per account, market and day
            order = np.lexsort((code, mid, acct))
            a, m, c = acct[order], mid[order], code[order]
            pair_start = np.ones(n, dtype=bool)
            pair_start[1:] = (a[1:] != a[:-1]) | (m[1:] != m[:-1])
            new_value = pair_start.copy()
            new_value[1:] |= c[1:] != c[:-1]
            starts = np.flatnonzero(pair_start)
            distinct = np.add.reduceat(new_value.astype(np.int64), starts)
            fills = np.diff(np.append(starts, n))
            multi = distinct > 1
            stab["fills"] += n
            stab["pairs"] += len(starts)
            stab["multi_pairs"] += int(multi.sum())
            stab["multi_fills"] += int(fills[multi].sum())
            cell = stab["by_month"].setdefault(month, {"fills": 0, "multi_fills": 0})
            cell["fills"] += n
            cell["multi_fills"] += int(fills[multi].sum())
            # value changes per account, in (block time, id) order
            order = np.lexsort((ids, ts, acct))
            a, c = acct[order], code[order]
            first = np.ones(n, dtype=bool)
            first[1:] = a[1:] != a[:-1]
            flags = np.zeros(n, dtype=np.int64)
            flags[1:] = (~first[1:]) & (c[1:] != c[:-1])
            starts = np.flatnonzero(first)
            internal = np.add.reduceat(flags, starts)
            ends = np.append(starts[1:] - 1, n - 1)
            last = self._last_code[role]
            changes = self._changes[role]
            for acct_id, fc, lc, k in zip(
                a[starts].tolist(), c[starts].tolist(), c[ends].tolist(), internal.tolist(), strict=True
            ):
                prev = last.get(acct_id)
                add = k + (1 if prev is not None and prev != fc else 0)
                if add:
                    changes[acct_id] = changes.get(acct_id, 0) + add
                last[acct_id] = lc

    @staticmethod
    def _cell(registry: ValueCodes, entries: Counter) -> dict[str, Any]:
        cell: dict[str, Any] = {"rows": 0, "null": 0, "other_distinct_values": 0, "values": {}}
        for code, n in entries.items():
            cell["rows"] += n
            if code == NULL_CODE:
                cell["null"] += n
            elif code == OTHER_CODE:
                cell["other_distinct_values"] += n
            else:
                cell["values"][registry.label(code)] = cell["values"].get(registry.label(code), 0) + n
        return cell

    def result(self) -> dict[str, Any]:
        types = self.types
        fees: dict[str, Any] = {"by_month": {}, "by_month_perp": {}, "by_market_type": {}, "by_market_id": {}}
        for role in ("maker", "taker"):
            reg = self.registries[role]
            by_month: dict[Any, Counter] = {}
            by_month_perp: dict[Any, Counter] = {}
            by_type: dict[str, Counter] = {}
            by_id: dict[int, Counter] = {}
            for (mid, month, code), n in self.core[role].items():
                kind = "null_market_id" if mid < 0 else types.get(mid, "unlisted")
                by_month.setdefault(month, Counter())[code] += n
                if kind == data.PERP:
                    by_month_perp.setdefault(month, Counter())[code] += n
                by_type.setdefault(kind, Counter())[code] += n
                by_id.setdefault(mid, Counter())[code] += n
            for month, entries in by_month.items():
                fees["by_month"].setdefault(month_label(month), {})[role] = self._cell(reg, entries)
            for month, entries in by_month_perp.items():
                fees["by_month_perp"].setdefault(month_label(month), {})[role] = self._cell(reg, entries)
            for kind, entries in by_type.items():
                fees["by_market_type"].setdefault(kind, {})[role] = self._cell(reg, entries)
            for mid, entries in by_id.items():
                row = fees["by_market_id"].setdefault(
                    "null" if mid < 0 else str(mid),
                    {"market_type": "null_market_id" if mid < 0 else types.get(mid, "unlisted")},
                )
                row[role] = self._cell(reg, entries)
        stability: dict[str, Any] = {}
        for role in ("maker", "taker"):
            stab = self.stab[role]
            changes = self._changes[role]
            per_account = {a: changes.get(a, 0) for a in self._last_code[role]}
            stability[role] = {
                "fills": stab["fills"],
                "account_market_days": stab["pairs"],
                "account_market_days_with_more_than_one_value": stab["multi_pairs"],
                "fills_in_such_days": stab["multi_fills"],
                "share_of_fills_in_such_days": _share(stab["multi_fills"], stab["fills"]),
                "by_month": {
                    m: {**v, "share": _share(v["multi_fills"], v["fills"])} for m, v in sorted(stab["by_month"].items())
                },
                "accounts": len(per_account),
                "total_value_changes": int(sum(per_account.values())),
                "accounts_by_value_changes": _bucket_changes(per_account),
            }
        return {
            "print_filter": self.counts.as_dict(),
            "perp_prints": self.rows_perp_prints,
            "c3_perp_prints_without_side_or_account": self.rows_excluded_c3,
            "c2_fee_values": fees,
            "c2_first_positive_day": self.first_positive,
            "c2_first_zero_day": self.first_zero,
            "c2_fee_columns": {"maker": self.cols.maker_fee, "taker": self.cols.taker_fee},
            "c3_stability": stability,
        }


def check_fees(
    archive_root: Path | str,
    days: Sequence[dt.date],
    markets: Mapping[str, Any],
    cols: Columns | None = None,
) -> dict[str, Any]:
    acc = FeeCheck(data.market_types(markets), cols)
    header = run_pass(archive_root, days, [acc])
    return {**header, **acc.result()}


# ---------------------------------------------------------------- the launch counts (row C5 of lock draft 25)

FLAT_FEE_KEYS = {"maker": "20", "taker": "200"}
LAUNCH_DAYS = (dt.date(2026, 2, 1), dt.date(2026, 2, 15))
NULL_KEY = "null"


def launch_days() -> tuple[dt.date, ...]:
    """Every day from the first to the last of `LAUNCH_DAYS`, both included (15 days)."""
    first, last = LAUNCH_DAYS
    return tuple(first + dt.timedelta(days=step) for step in range((last - first).days + 1))


class FeeDayCheck:
    """The launch counts of row C5 (lock draft 25, gate 273 note 6): per file day, per role and per fee key, the trade
    rows of perp markets, with exactly the row selection of `FeeCheck` (the print filter of rule 2 item 5 with equal and
    missing accounts dropped, perp markets only), restricted to the keys of the `P` set of the role in `sets` and the
    null key. A row of any other key is not counted. The result also holds, per day and role, `flat` (the rows of the
    flat key of `FLAT_FEE_KEYS`, the fee of before the tiers) and `tier` (the rows of every other `P` key, summed).

    CHOICE: every `P` key of a role and the null key are written for every day read, with a zero where no row has the
    key, so a reader never has to tell a key with no row from a key that was not asked for. A day without a file is not
    listed (`run_pass` names it in `days_missing`).

    MEMORY: the counts of one day, about (keys of `P` and 1) x 2 integers, and the one fee column of a row group.
    """

    def __init__(self, types: Mapping[int, str], sets: fields.FeeSets, cols: Columns | None = None) -> None:
        self.types = dict(types)
        self.cols = cols or Columns()
        self.keys: dict[str, tuple[str, ...]] = {role: tuple(sets.members[role].get("P", ())) for role in FLAT_FEE_KEYS}
        for role, flat in FLAT_FEE_KEYS.items():
            if flat not in self.keys[role]:
                raise DataError(f"the flat fee key {flat} of the role {role} is not in the P set of that role")
        self.columns = (*data.PRINT_FILTER_COLUMNS, self.cols.maker_fee, self.cols.taker_fee)
        self.perp = np.array(sorted(i for i, k in self.types.items() if k == data.PERP), dtype=np.int64)
        self._day: dict[str, Counter] = {role: Counter() for role in FLAT_FEE_KEYS}
        self.days: dict[str, dict[str, Any]] = {}
        self.counts = data.PrintCounts()

    def update(self, day: dt.date, table: pa.Table) -> None:
        label = data.archive_day_name(day)
        keep, counts = data.filter_prints(table, self.types, perp_only=False, label=label)
        self.counts.add(counts)
        if not keep.any():
            return
        t = table.filter(pa.array(keep))
        mid, mid_null = data.int_column(t, "market_id", label)
        # A null market id is never a perp, whatever the market list holds (a list with the id -1 would otherwise take
        # the null rows through the stand-in -1 of the `where`; Codex 5).
        is_perp = ~mid_null & np.isin(np.where(mid_null, -1, mid), self.perp)
        if not is_perp.any():
            return
        for role, name in (("maker", self.cols.maker_fee), ("taker", self.cols.taker_fee)):
            keys, index = fee_keys(t.column(name))
            index = index[is_perp]
            self._day[role][NULL_KEY] += int((index < 0).sum())
            counted = np.bincount(index[index >= 0], minlength=len(keys))
            for position, key in enumerate(keys):
                if key is None:
                    self._day[role][NULL_KEY] += int(counted[position])
                elif key in self.keys[role]:
                    self._day[role][key] += int(counted[position])

    def end_day(self, day: dt.date) -> None:
        entry: dict[str, Any] = {}
        flat: dict[str, int] = {}
        tier: dict[str, int] = {}
        for role in FLAT_FEE_KEYS:
            counted = self._day[role]
            entry[role] = {key: int(counted.get(key, 0)) for key in (*self.keys[role], NULL_KEY)}
            flat[role] = int(counted.get(FLAT_FEE_KEYS[role], 0))
            tier[role] = int(sum(counted.get(key, 0) for key in self.keys[role] if key != FLAT_FEE_KEYS[role]))
        entry["flat"] = flat
        entry["tier"] = tier
        self.days[day.isoformat()] = entry
        self._day = {role: Counter() for role in FLAT_FEE_KEYS}

    def finish(self) -> None:
        return None

    def result(self) -> dict[str, Any]:
        return {"flat_fee_keys": dict(FLAT_FEE_KEYS), "days": self.days}


def check_fee_days(
    archive_root: Path | str,
    days: Sequence[dt.date],
    markets: Mapping[str, Any],
    sets: fields.FeeSets,
    cols: Columns | None = None,
) -> dict[str, Any]:
    """The launch counts of `FeeDayCheck` over `days`, with the header of `run_pass` (`days_read`, `days_missing`).

    CHOICE: unlike `run_pass`, a range of which no day file exists is not an error here. The launch days are a count of
    the record and not an input of the walk, so the result then holds `days_read` 0, every day under `days_missing` and
    no day entry, and the lead reads that. (A fixture archive that ends before the launch days is such a range.)"""
    acc = FeeDayCheck(data.market_types(markets), sets, cols)
    if not any(data.day_file_exists(archive_root, day) for day in days):
        header = {
            "days_requested": len(days),
            "days_read": 0,
            "first_day_read": None,
            "last_day_read": None,
            "days_missing": [day.isoformat() for day in days],
        }
        return {**header, **acc.result()}
    header = run_pass(archive_root, days, [acc])
    return {**header, **acc.result()}


# ---------------------------------------------------------------- C4 and C6


def _new_clock_month() -> dict[str, Any]:
    return {
        "prints": 0,
        "clock_null": 0,
        "clock_zero": 0,
        "ratio_exponents": Counter(),
        "unit_rows": Counter(),
        "diff_hist": np.zeros(len(DIFF_EDGES_MS) + 1, dtype=np.int64),
        "diff_below_zero": 0,
        "order_pairs": 0,
        "order_disagreements": 0,
        "ask_id_null": 0,
        "bid_id_null": 0,
        "ask_id_zero": 0,
        "bid_id_zero": 0,
        "taker_order_null": 0,
        "side_null": 0,
        "id_null": 0,
        "orders": 0,
        "orders_multi_clock": 0,
        "prints_in_multi_clock_orders": 0,
        "orders_by_market": {},
    }


class ClockCheck:
    """C4 (the clock) and C6 (taker orders) in one accumulator, on the prints of perp markets."""

    def __init__(self, types: Mapping[int, str], cols: Columns | None = None) -> None:
        self.types = dict(types)
        self.cols = cols or Columns()
        self.columns = (
            *data.PRINT_FILTER_COLUMNS,
            "is_maker_ask",
            "id",
            "ask_id",
            "bid_id",
            self.cols.clock,
        )
        self.counts = data.PrintCounts()
        self.months: dict[int, dict[str, Any]] = {}
        self._order_rows: list[tuple[np.ndarray, ...]] = []
        self._order_event_rows: list[tuple[np.ndarray, ...]] = []
        # C4: per market the last print (id, clock) of the previous day, and the day it belongs to
        self._carry_order: tuple[dt.date, dict[int, tuple[int, int]]] | None = None
        # C6: the per-order summary of the last day, not counted until the next day has been read
        self._pending_orders: tuple[dt.date, tuple[np.ndarray, ...]] | None = None

    def _month(self, code: int) -> dict[str, Any]:
        return self.months.setdefault(int(code), _new_clock_month())

    def update(self, day: dt.date, table: pa.Table) -> None:
        label = data.archive_day_name(day)
        keep, counts = data.filter_prints(table, self.types, perp_only=True, label=label)
        self.counts.add(counts)
        if not keep.any():
            return
        t = table.filter(pa.array(keep))
        ts, _ = data.int_column(t, data.BLOCK_TIME, label)
        clock, clock_null = clock_array(t, self.cols.clock, label)
        mid, _ = data.int_column(t, "market_id", label)
        ids, id_null = data.int_column(t, "id", label)
        side, side_null = data.bool_column(t, "is_maker_ask", label)
        ask_id, ask_null = data.int_column(t, "ask_id", label)
        bid_id, bid_null = data.int_column(t, "bid_id", label)
        months = month_codes(ts)
        taker_order = np.where(side, bid_id, ask_id)
        taker_null = np.where(side, bid_null, ask_null) | side_null
        positive = ~clock_null & (clock > 0)
        for m in np.unique(months).tolist():
            sel = months == m
            st = self._month(m)
            st["prints"] += int(sel.sum())
            st["clock_null"] += int((sel & clock_null).sum())
            st["clock_zero"] += int((sel & ~clock_null & (clock == 0)).sum())
            st["ask_id_null"] += int((sel & ask_null).sum())
            st["bid_id_null"] += int((sel & bid_null).sum())
            st["ask_id_zero"] += int((sel & ~ask_null & (ask_id == 0)).sum())
            st["bid_id_zero"] += int((sel & ~bid_null & (bid_id == 0)).sum())
            st["taker_order_null"] += int((sel & taker_null).sum())
            st["side_null"] += int((sel & side_null).sum())
            st["id_null"] += int((sel & id_null).sum())
            use = sel & positive & (ts > 0)
            if use.any():
                ratio = clock[use].astype(np.float64) / ts[use].astype(np.float64)
                exps = np.rint(np.log10(ratio)).astype(np.int64)
                uniq, cnt = np.unique(exps, return_counts=True)
                for e, c in zip(uniq.tolist(), cnt.tolist(), strict=True):
                    st["ratio_exponents"][str(e)] += c
                modal = int(uniq[int(np.argmax(cnt))])
                unit = UNIT_BY_EXPONENT.get(modal)
                st["unit_rows"][unit or "unknown"] += int(use.sum())
                if unit is not None:
                    diff = clock[use].astype(np.float64) / (10.0**modal) - ts[use].astype(np.float64)
                    st["diff_hist"] += np.bincount(
                        np.searchsorted(DIFF_EDGES_MS, diff, side="right"), minlength=len(DIFF_EDGES_MS) + 1
                    )
                    st["diff_below_zero"] += int((diff < 0).sum())
        order_ok = positive & ~id_null
        self._order_rows.append((mid[order_ok], ids[order_ok], clock[order_ok], months[order_ok]))
        event_ok = positive & ~taker_null
        self._order_event_rows.append((mid[event_ok], taker_order[event_ok], clock[event_ok]))

    def end_day(self, day: dt.date) -> None:
        self._end_day_order(day)
        self._end_day_orders(day)

    def finish(self) -> None:
        """Count the orders of the last day, which wait for a next day that does not come."""
        if self._pending_orders is not None:
            pending_day, arrays = self._pending_orders
            self._pending_orders = None
            self._count_orders(pending_day, arrays)

    def _end_day_order(self, day: dt.date) -> None:
        """C4's id-order check: sorted per market by id, adjacent prints compared, and the last print of each market
        carried to the next consecutive day."""
        parts = self._order_rows
        self._order_rows = []
        carry = self._carry_order
        self._carry_order = None
        previous = carry[1] if carry is not None and carry[0] == day - dt.timedelta(days=1) else {}
        if not parts:
            return
        mid, ids, clock, months = (np.concatenate([p[i] for p in parts]) for i in range(4))
        if len(mid) == 0:
            return
        order = np.lexsort((ids, mid))
        m, i, c, mo = mid[order], ids[order], clock[order], months[order]
        if len(m) > 1:
            same = m[1:] == m[:-1]
            bad = same & (c[1:] < c[:-1])
            for code in np.unique(mo[1:]).tolist():
                sel = mo[1:] == code
                st = self._month(code)
                st["order_pairs"] += int((same & sel).sum())
                st["order_disagreements"] += int((bad & sel).sum())
        first = np.ones(len(m), dtype=bool)
        first[1:] = m[1:] != m[:-1]
        if previous:
            for k in np.flatnonzero(first).tolist():
                before = previous.get(int(m[k]))
                if before is not None and int(i[k]) > before[0]:
                    st = self._month(int(mo[k]))
                    st["order_pairs"] += 1
                    st["order_disagreements"] += int(int(c[k]) < before[1])
        last = np.ones(len(m), dtype=bool)
        last[:-1] = m[1:] != m[:-1]
        self._carry_order = (
            day,
            {int(m[k]): (int(i[k]), int(c[k])) for k in np.flatnonzero(last).tolist()},
        )

    def _end_day_orders(self, day: dt.date) -> None:
        """C6: one summary per (market, taker order id) of the day, merged with the previous day's summary when the
        previous day is the day before, then counted."""
        parts = self._order_event_rows
        self._order_event_rows = []
        today: tuple[np.ndarray, ...] | None = None
        if parts:
            mid, order_id, clock = (np.concatenate([p[i] for p in parts]) for i in range(3))
            n = len(mid)
            if n:
                order = np.lexsort((order_id, mid))
                m, o, c = mid[order], order_id[order], clock[order]
                start = np.ones(n, dtype=bool)
                start[1:] = (m[1:] != m[:-1]) | (o[1:] != o[:-1])
                starts = np.flatnonzero(start)
                today = (
                    m[starts],
                    o[starts],
                    np.diff(np.append(starts, n)).astype(np.int64),
                    np.minimum.reduceat(c, starts),
                    np.maximum.reduceat(c, starts),
                )
        pending = self._pending_orders
        self._pending_orders = None
        if pending is not None and pending[0] != day - dt.timedelta(days=1):
            self._count_orders(pending[0], pending[1])
            pending = None
        if pending is None:
            if today is not None:
                self._pending_orders = (day, today)
            return
        if today is None:
            self._count_orders(pending[0], pending[1])
            return
        pm, po, pn, plo, phi = pending[1]
        tm, to, tn, tlo, thi = today
        m = np.concatenate([pm, tm])
        o = np.concatenate([po, to])
        n = np.concatenate([pn, tn])
        lo = np.concatenate([plo, tlo])
        hi = np.concatenate([phi, thi])
        src = np.concatenate([np.zeros(len(pm), dtype=np.int64), np.ones(len(tm), dtype=np.int64)])
        order = np.lexsort((src, o, m))
        m, o, n, lo, hi, src = (x[order] for x in (m, o, n, lo, hi, src))
        start = np.ones(len(m), dtype=bool)
        start[1:] = (m[1:] != m[:-1]) | (o[1:] != o[:-1])
        starts = np.flatnonzero(start)
        gm, go = m[starts], o[starts]
        gn = np.add.reduceat(n, starts)
        glo = np.minimum.reduceat(lo, starts)
        ghi = np.maximum.reduceat(hi, starts)
        has_prev = np.add.reduceat((src == 0).astype(np.int64), starts) > 0
        self._count_orders(pending[0], (gm[has_prev], go[has_prev], gn[has_prev], glo[has_prev], ghi[has_prev]))
        only_today = ~has_prev
        if only_today.any():
            self._pending_orders = (
                day,
                (gm[only_today], go[only_today], gn[only_today], glo[only_today], ghi[only_today]),
            )

    def _count_orders(self, day: dt.date, arrays: tuple[np.ndarray, ...]) -> None:
        m, _o, n, lo, hi = arrays
        if len(m) == 0:
            return
        multi = lo != hi
        st = self._month(int(np.datetime64(day.isoformat(), "M").astype(np.int64)))
        st["orders"] += len(m)
        st["orders_multi_clock"] += int(multi.sum())
        st["prints_in_multi_clock_orders"] += int(n[multi].sum())
        for market in np.unique(m).tolist():
            sel = m == market
            cell = st["orders_by_market"].setdefault(int(market), {"orders": 0, "multi": 0, "prints_multi": 0})
            cell["orders"] += int(sel.sum())
            cell["multi"] += int((sel & multi).sum())
            cell["prints_multi"] += int(n[sel & multi].sum())

    def result(self) -> dict[str, Any]:
        months: dict[str, Any] = {}
        for code in sorted(self.months):
            st = self.months[code]
            hist = st["diff_hist"]
            diff_n = int(hist.sum())
            exps = st["ratio_exponents"]
            exp_total = sum(exps.values())
            modal_exp = max(exps, key=exps.get) if exps else None
            months[month_label(code)] = {
                "prints": st["prints"],
                "clock": {
                    "null": st["clock_null"],
                    "zero": st["clock_zero"],
                    "null_share": _share(st["clock_null"], st["prints"]),
                    "zero_share": _share(st["clock_zero"], st["prints"]),
                },
                "unit": {
                    "guess": UNIT_BY_EXPONENT.get(int(modal_exp), "unknown") if modal_exp is not None else None,
                    "modal_share_of_ratio_exponent": _share(exps[modal_exp], exp_total)
                    if modal_exp is not None
                    else None,
                    "ratio_to_timestamp_log10_rounded_counts": dict(sorted(exps.items(), key=lambda kv: int(kv[0]))),
                    "rows_by_batch_guess": dict(sorted(st["unit_rows"].items())),
                },
                "clock_minus_timestamp_ms": {
                    "n": diff_n,
                    "share_below_zero": _share(st["diff_below_zero"], diff_n),
                    "quantiles": {f"{q:g}": quantile_from_hist(hist, DIFF_EDGES_MS, q) for q in DIFF_QUANTILES},
                    "quantile_method": "fixed histogram, 1 ms bins from -1,000 to 5,000 ms, linear inside a bin",
                },
                "order": {
                    "adjacent_pairs": st["order_pairs"],
                    "clock_decreases_with_id": st["order_disagreements"],
                    "share": _share(st["order_disagreements"], st["order_pairs"]),
                },
                "orders": {
                    "taker_order_ids_per_market": st["orders"],
                    "with_more_than_one_clock_value": st["orders_multi_clock"],
                    "share_with_more_than_one_clock_value": _share(st["orders_multi_clock"], st["orders"]),
                    "prints_in_such_orders": st["prints_in_multi_clock_orders"],
                    "by_market": {
                        str(market): {
                            "taker_order_ids": cell["orders"],
                            "with_more_than_one_clock_value": cell["multi"],
                            "share_with_more_than_one_clock_value": _share(cell["multi"], cell["orders"]),
                            "prints_in_such_orders": cell["prints_multi"],
                        }
                        for market, cell in sorted(st["orders_by_market"].items())
                    },
                    "taker_order_id_null_rows": st["taker_order_null"],
                    "side_null_rows": st["side_null"],
                    "ask_id_null_share": _share(st["ask_id_null"], st["prints"]),
                    "bid_id_null_share": _share(st["bid_id_null"], st["prints"]),
                    "ask_id_zero_share": _share(st["ask_id_zero"], st["prints"]),
                    "bid_id_zero_share": _share(st["bid_id_zero"], st["prints"]),
                },
                "id_null_rows": st["id_null"],
            }
        return {"print_filter": self.counts.as_dict(), "clock_column": self.cols.clock, "by_month": months}


def check_clock(
    archive_root: Path | str,
    days: Sequence[dt.date],
    markets: Mapping[str, Any],
    cols: Columns | None = None,
) -> dict[str, Any]:
    acc = ClockCheck(data.market_types(markets), cols)
    header = run_pass(archive_root, days, [acc])
    return {**header, **acc.result()}


# ---------------------------------------------------------------- C3 types (the trigger of check C3)

READING_NOTE = (
    "C3's trigger is read from the `types` record and C4's null and zero trigger from the `clocknull` record. "
    "The value stability of the `fees` record and the print-population null shares of the `clock` record are "
    "descriptive only. C4's unit, the clock minus block time and the (x, id) order are still read from the "
    "`clock` record, on prints."
)

# CHOICE: a row that is not a print is counted once, under the first reason of this order that applies to it.
NOT_PRINT_REASONS = (
    "market_not_perp",
    "not_trade",
    "account_null",
    "account_zero",
    "accounts_equal",
    "side_null",
    "clock_null",
    "clock_zero",
    "clock_from_2026_07_01",
)

TYPE_STANDARD, TYPE_P, TYPE_PLUS, TYPE_OTHER, TYPE_NULL_BEFORE_SPAN = range(5)
TYPE_LABELS = ("standard", "P", "PLUS", "OTHER", "NULL_BEFORE_SPAN")
# The TYPE of an account (text C3): `Z` and `ADV` are a standard account, each other class is a type of its own.
_TYPE_OF_CLASS = np.zeros(len(fields.CLASS_LABELS), dtype=np.int64)
_TYPE_OF_CLASS[fields.Z] = TYPE_STANDARD
_TYPE_OF_CLASS[fields.ADV] = TYPE_STANDARD
_TYPE_OF_CLASS[fields.P] = TYPE_P
_TYPE_OF_CLASS[fields.PLUS] = TYPE_PLUS
_TYPE_OF_CLASS[fields.OTHER] = TYPE_OTHER
_TYPE_OF_CLASS[fields.NULL_BEFORE_SPAN] = TYPE_NULL_BEFORE_SPAN


def _new_type_role() -> dict[str, Any]:
    return {
        "fills": 0,
        "account_days": 0,
        "multi_account_days": 0,
        "multi_fills": 0,
        "account_days_before_span_first": 0,
        "by_month": {},
    }


class TypeCheck:
    """C3: the share of account-days that carry more than one account TYPE, per role, weighted by fills.

    POPULATION: the PRINTS of perp markets (a perp `trade` row with both account ids present and different, a side, and
    an event clock that is present and before 2026-07-01). Every other row is counted by reason and month of its file
    (`NOT_PRINT_REASONS`, each row once, in that order).

    THE DAY of a print is the UTC day of its event clock `x`, and a print of file D can sit on day D+1 (or D-1).
    Prints wait in `_pending` by day. The account-days of day D close at the end of file D+1 (a missing file ends the
    carry), so a print of file D+1 whose clock is on D still joins day D. With the unit asserted, a clock lies within
    one day of its block time, so a print can never arrive for a day that has already closed.

    An account-day is one account, one market and one day. Its TYPES are those of its prints, and it carries more than
    one when it holds two of them. A print before SPAN_FIRST is counted and left out of the share, and so is an
    account-day whose day lies before it. TYPE changes are counted per account in (x, id) order over the prints from
    SPAN_FIRST on (before it a null is `NULL_BEFORE_SPAN`, so the step to `Z` would be a change that no account made).
    """

    def __init__(self, types: Mapping[int, str], cols: Columns | None, setup: FieldSetup) -> None:
        self.types = dict(types)
        self.cols = cols or Columns()
        self.setup = setup
        self.columns = (
            *data.PRINT_FILTER_COLUMNS,
            "is_maker_ask",
            "id",
            self.cols.maker_fee,
            self.cols.taker_fee,
            self.cols.clock,
        )
        self.perp = np.array(sorted(i for i, k in self.types.items() if k == data.PERP), dtype=np.int64)
        self.span_days = fields.day_number(setup.span_first)
        self.rows_read = 0
        self.not_prints: Counter = Counter()
        self.prints: Counter = Counter()
        self.prints_before_span_first: Counter = Counter()
        self.set_hits: dict[str, Counter] = {role: Counter() for role in fields.ROLES}
        self._pending: dict[int, list[tuple[np.ndarray, ...]]] = {}
        self._current: dt.date | None = None
        self.stab: dict[str, dict[str, Any]] = {role: _new_type_role() for role in fields.ROLES}
        self._last_type: dict[str, dict[int, int]] = {role: {} for role in fields.ROLES}
        self._changes: dict[str, dict[int, int]] = {role: {} for role in fields.ROLES}

    def _count(self, reason: str, mask: np.ndarray, months: np.ndarray) -> None:
        if mask.any():
            for code, n in Counter(months[mask].tolist()).items():
                self.not_prints[(reason, code)] += n

    def _enter(self, day: dt.date) -> None:
        """A day file after a gap of more than one day (a missing file) ends the carry, as C6 does: the pending
        account-days are closed before the new file's prints are added."""
        if day == self._current:
            return
        if self._current is not None and (day - self._current).days > 1:
            self._close_through(None)
        self._current = day

    def update(self, day: dt.date, table: pa.Table) -> None:
        self._enter(day)
        label = data.archive_day_name(day)
        n = table.num_rows
        self.rows_read += n
        if n == 0:
            return
        keep, _counts = data.filter_prints(table, self.types, perp_only=True, drop_equal_accounts=False, label=label)
        mid_all, mid_null = data.int_column(table, "market_id", label)
        ts_all, _ = data.int_column(table, data.BLOCK_TIME, label)
        months_all = month_codes(ts_all)
        perp_row = np.isin(mid_all, self.perp) & ~mid_null
        self._count("market_not_perp", ~perp_row, months_all)
        self._count("not_trade", perp_row & ~keep, months_all)
        if not keep.any():
            return
        t = table.filter(pa.array(keep))
        ts, mid, months = ts_all[keep], mid_all[keep], months_all[keep]
        # the unit is asserted here, before any fee class is assigned
        clock = read_event_clock(t, self.cols.clock, self.setup.clock_unit, ts, label)
        ask, ask_null = data.int_column(t, "ask_account_id", label)
        bid, bid_null = data.int_column(t, "bid_account_id", label)
        side, side_null = data.bool_column(t, "is_maker_ask", label)
        ids, _ = data.int_column(t, "id", label)
        null_account = ask_null | bid_null
        zero_account = ~null_account & ((ask == 0) | (bid == 0))
        equal = ~null_account & ~zero_account & (ask == bid)
        after_cut_off = ~clock.missing & (clock.x_us >= fields.NOTHING_FROM_US)
        remaining = np.ones(len(ts), dtype=bool)
        for reason, mask in (
            ("account_null", null_account),
            ("account_zero", zero_account),
            ("accounts_equal", equal),
            ("side_null", side_null),
            ("clock_null", clock.null),
            ("clock_zero", clock.zero),
            ("clock_from_2026_07_01", after_cut_off),
        ):
            hit = remaining & mask
            self._count(reason, hit, months)
            remaining &= ~hit
        if not remaining.any():
            return
        x_day = np.floor_divide(clock.x_us, fields.US_PER_DAY)
        self.prints.update(Counter(months[remaining].tolist()))
        self.prints_before_span_first.update(Counter(months[remaining & (x_day < self.span_days)].tolist()))
        accounts = {"maker": np.where(side, ask, bid), "taker": np.where(side, bid, ask)}
        codes: dict[str, np.ndarray] = {}
        for role, name in (("maker", self.cols.maker_fee), ("taker", self.cols.taker_fee)):
            keys, index = fee_keys(t.column(name))
            klass = fields.fee_class_encoded(
                keys, index, role, self.setup.sets, clock.x_us, clock.missing, day, self.setup.span_first
            )
            codes[role] = _TYPE_OF_CLASS[klass]
            seen = index[remaining]
            counts = np.bincount(seen[seen >= 0], minlength=len(keys))
            for j, key in enumerate(keys):
                if key in self.setup.sets.lookup[role]:
                    self.set_hits[role][key] += int(counts[j])
        for d in np.unique(x_day[remaining]).tolist():
            sel = remaining & (x_day == d)
            self._pending.setdefault(int(d), []).append(
                (
                    accounts["maker"][sel],
                    accounts["taker"][sel],
                    mid[sel],
                    codes["maker"][sel],
                    codes["taker"][sel],
                    clock.x_us[sel],
                    ids[sel],
                )
            )

    def end_day(self, day: dt.date) -> None:
        self._enter(day)
        self._close_through(fields.day_number(day) - 1)

    def finish(self) -> None:
        self._close_through(None)

    def _close_through(self, last_day: int | None) -> None:
        for d in sorted(k for k in self._pending if last_day is None or k <= last_day):
            self._close_day(d, self._pending.pop(d))

    def _close_day(self, day: int, parts: list[tuple[np.ndarray, ...]]) -> None:
        maker, taker, mid, maker_type, taker_type, x, ids = (np.concatenate([p[i] for p in parts]) for i in range(7))
        for role, acct, type_code in (("maker", maker, maker_type), ("taker", taker, taker_type)):
            self._close_role(role, day, acct, mid, type_code, x, ids)

    def _close_role(
        self, role: str, day: int, acct: np.ndarray, mid: np.ndarray, kind: np.ndarray, x: np.ndarray, ids: np.ndarray
    ) -> None:
        n = len(acct)
        if n == 0:
            return
        stab = self.stab[role]
        order = np.lexsort((mid, acct))
        a, m, c = acct[order], mid[order], kind[order]
        pair_start = np.ones(n, dtype=bool)
        pair_start[1:] = (a[1:] != a[:-1]) | (m[1:] != m[:-1])
        starts = np.flatnonzero(pair_start)
        if day < self.span_days:
            stab["account_days_before_span_first"] += len(starts)
            return
        bits = np.left_shift(np.ones(n, dtype=np.int64), c)
        masks = np.bitwise_or.reduceat(bits, starts)
        multi = (masks & (masks - 1)) != 0
        fills = np.diff(np.append(starts, n))
        cell = stab["by_month"].setdefault(
            month_of_day_number(day), {"fills": 0, "account_days": 0, "multi_account_days": 0, "multi_fills": 0}
        )
        for target in (stab, cell):
            target["fills"] += n
            target["account_days"] += len(starts)
            target["multi_account_days"] += int(multi.sum())
            target["multi_fills"] += int(fills[multi].sum())
        # CHOICE: TYPE changes are counted only from SPAN_FIRST on (the early return above), because before it a null is
        # NULL_BEFORE_SPAN and the step to Z would be a change no account made. A null id is ordered as 0.
        # TYPE changes per account, in (x, id) order, across days
        order = np.lexsort((ids, x, acct))
        a, c = acct[order], kind[order]
        first = np.ones(n, dtype=bool)
        first[1:] = a[1:] != a[:-1]
        flags = np.zeros(n, dtype=np.int64)
        flags[1:] = (~first[1:]) & (c[1:] != c[:-1])
        starts = np.flatnonzero(first)
        internal = np.add.reduceat(flags, starts)
        ends = np.append(starts[1:] - 1, n - 1)
        last = self._last_type[role]
        changes = self._changes[role]
        for acct_id, first_type, last_type, k in zip(
            a[starts].tolist(), c[starts].tolist(), c[ends].tolist(), internal.tolist(), strict=True
        ):
            previous = last.get(acct_id)
            add = k + (1 if previous is not None and previous != first_type else 0)
            if add:
                changes[acct_id] = changes.get(acct_id, 0) + add
            last[acct_id] = last_type

    def result(self) -> dict[str, Any]:
        reasons: dict[str, dict[str, int]] = {r: {} for r in NOT_PRINT_REASONS}
        for (reason, code), n in sorted(self.not_prints.items(), key=lambda kv: (kv[0][0], kv[0][1])):
            reasons[reason][month_label(code)] = n
        stability: dict[str, Any] = {}
        set_keys: dict[str, Any] = {}
        unmatched: dict[str, Any] = {}
        for role in fields.ROLES:
            stab = self.stab[role]
            changes = self._changes[role]
            per_account = {a: changes.get(a, 0) for a in self._last_type[role]}
            stability[role] = {
                "fills": stab["fills"],
                "account_days": stab["account_days"],
                "account_days_with_more_than_one_type": stab["multi_account_days"],
                "fills_in_such_days": stab["multi_fills"],
                "share_of_fills_in_such_days": _share(stab["multi_fills"], stab["fills"]),
                "by_month": {
                    m: {**v, "share": _share(v["multi_fills"], v["fills"])} for m, v in sorted(stab["by_month"].items())
                },
                "account_days_before_span_first": stab["account_days_before_span_first"],
                "accounts": len(per_account),
                "total_type_changes": int(sum(per_account.values())),
                "accounts_by_type_changes": _bucket_changes(per_account),
            }
            set_keys[role] = {}
            unmatched[role] = {}
            for label, keys in self.setup.sets.members[role].items():
                set_keys[role][label] = {k: self.set_hits[role][k] for k in keys}
                unmatched[role][label] = [k for k in keys if self.set_hits[role][k] == 0]
        return {
            "reading_note": READING_NOTE,
            "span_first": self.setup.span_first.isoformat(),
            "clock_unit": self.setup.clock_unit,
            "clock_column": self.cols.clock,
            "sets_sha256": self.setup.sets_sha256,
            "types": list(TYPE_LABELS),
            "rows_read": self.rows_read,
            "prints_by_month": {month_label(c): n for c, n in sorted(self.prints.items())},
            "prints_before_span_first_by_month": {
                month_label(c): n for c, n in sorted(self.prints_before_span_first.items())
            },
            "rows_not_prints_by_reason_and_month": reasons,
            "c3_trigger": stability,
            "set_keys_matched_rows": set_keys,
            "set_keys_without_a_match": unmatched,
        }


def check_types(
    archive_root: Path | str,
    days: Sequence[dt.date],
    markets: Mapping[str, Any],
    cols: Columns | None = None,
    *,
    sets_path: Path | str,
    span_first: dt.date,
    clock_unit: str,
) -> dict[str, Any]:
    setup = field_setup(sets_path, span_first, clock_unit)
    acc = TypeCheck(data.market_types(markets), cols, setup)
    header = run_pass(archive_root, days, [acc])
    return {**header, **acc.result()}


# ---------------------------------------------------------------- C4 clocknull (the population part of check C4)

LABEL_SPAN = 1 << 32


def _clock_cell(rows: int, null: int, zero: int) -> dict[str, Any]:
    return {
        "rows": rows,
        "clock_null": null,
        "clock_zero": zero,
        "null_share": _share(null, rows),
        "zero_share": _share(zero, rows),
        "null_or_zero_share": _share(null + zero, rows),
    }


def _new_clock_table() -> dict[str, Any]:
    return {"overall": _clock_cell(0, 0, 0), "by_maker_class": {}, "by_taker_class": {}, "by_market": {}}


class ClockNullCheck:
    """The population part of C4: the null and zero share of the event clock per month of the FILE'S DATE, over the
    trade rows of perp markets BEFORE the drop of rule 2 item 5 (rows with a missing or equal account id stay in).

    Rows are placed before or after SPAN_FIRST by the UTC day of `x`, and by the file's date when `x` is null or zero.
    Two tables per month: the rows from SPAN_FIRST on, by fee class (`fields.fee_class`), and the rows before it, by raw
    fee value (`ValueCodes`, the first 10,000 distinct values seen among those rows and `(other)` beyond). Each table
    gives the figure overall, by maker class, by taker class and by market. The month's own figure is the sum of its two
    tables and is C4's trigger (more than 1% excludes the month).
    """

    def __init__(self, types: Mapping[int, str], cols: Columns | None, setup: FieldSetup) -> None:
        self.types = dict(types)
        self.cols = cols or Columns()
        self.setup = setup
        self.columns = (*data.PRINT_FILTER_COLUMNS, self.cols.maker_fee, self.cols.taker_fee, self.cols.clock)
        self.span_days = fields.day_number(setup.span_first)
        self.registries = {"maker": ValueCodes(), "taker": ValueCodes()}
        self.cells: dict[str, dict[int, list[int]]] = {d: {} for d in ("all", "maker", "taker", "market")}

    def _tally(self, dim: str, months: np.ndarray, after: np.ndarray, labels: np.ndarray, clock: EventClock) -> None:
        key = (months.astype(np.int64) * 2 + after.astype(np.int64)) * LABEL_SPAN + labels.astype(np.int64)
        uniq, inverse = np.unique(key, return_inverse=True)
        rows = np.bincount(inverse, minlength=len(uniq))
        nulls = np.bincount(inverse, weights=clock.null.astype(np.float64), minlength=len(uniq))
        zeros = np.bincount(inverse, weights=clock.zero.astype(np.float64), minlength=len(uniq))
        store = self.cells[dim]
        for k, r, nn, zz in zip(uniq.tolist(), rows.tolist(), nulls.tolist(), zeros.tolist(), strict=True):
            cell = store.setdefault(int(k), [0, 0, 0])
            cell[0] += int(r)
            cell[1] += int(nn)
            cell[2] += int(zz)

    def update(self, day: dt.date, table: pa.Table) -> None:
        label = data.archive_day_name(day)
        keep, _counts = data.filter_prints(table, self.types, perp_only=True, drop_equal_accounts=False, label=label)
        if not keep.any():
            return
        t = table.filter(pa.array(keep))
        ts, _ = data.int_column(t, data.BLOCK_TIME, label)
        months = month_codes(ts)
        mid, _ = data.int_column(t, "market_id", label)
        outside = (mid < 0) | (mid >= LABEL_SPAN)
        if outside.any():
            # the tally packs the market id below LABEL_SPAN, so a larger or negative id would collide with another key
            raise DataError(
                f"{label}: {int(outside.sum())} row(s) with a market id outside 0 to {LABEL_SPAN - 1}, the read stops"
            )
        # the unit is asserted here, before any fee class is assigned
        clock = read_event_clock(t, self.cols.clock, self.setup.clock_unit, ts, label)
        after = clock_day_numbers(clock, day) >= self.span_days
        before = ~after
        self._tally("all", months, after, np.zeros(len(ts), dtype=np.int64), clock)
        self._tally("market", months, after, mid, clock)
        for role, name in (("maker", self.cols.maker_fee), ("taker", self.cols.taker_fee)):
            keys, index = fee_keys(t.column(name))
            labels = fields.fee_class_encoded(
                keys, index, role, self.setup.sets, clock.x_us, clock.missing, day, self.setup.span_first
            )
            if before.any():
                labels[before] = self.registries[role].classify(t.column(name).filter(pa.array(before)))[0]
            self._tally(role, months, after, labels, clock)

    def end_day(self, day: dt.date) -> None:
        return None

    def finish(self) -> None:
        return None

    def result(self) -> dict[str, Any]:
        span = 2 * LABEL_SPAN
        months: dict[int, dict[str, Any]] = {}

        def table_of(code: int, after: int) -> dict[str, Any]:
            entry = months.setdefault(code, {"totals": [0, 0, 0], "from_span_first": None, "before_span_first": None})
            name = "from_span_first" if after else "before_span_first"
            if entry[name] is None:
                entry[name] = _new_clock_table()
            return entry[name]

        for key, (rows, null, zero) in self.cells["all"].items():
            code, after = key // span, (key % span) // LABEL_SPAN
            table_of(code, after)["overall"] = _clock_cell(rows, null, zero)
            totals = months[code]["totals"]
            totals[0] += rows
            totals[1] += null
            totals[2] += zero
        for dim, field_name in (("maker", "by_maker_class"), ("taker", "by_taker_class"), ("market", "by_market")):
            for key, (rows, null, zero) in self.cells[dim].items():
                code, after, value = key // span, (key % span) // LABEL_SPAN, key % LABEL_SPAN
                if dim == "market":
                    name = str(value)
                elif after:
                    name = fields.CLASS_LABELS[value]
                else:
                    name = self.registries[dim].output_label(value)
                table_of(code, after)[field_name][name] = _clock_cell(rows, null, zero)
        out: dict[str, Any] = {}
        for code in sorted(months):
            entry = months[code]
            out[month_label(code)] = {
                **_clock_cell(*entry["totals"]),
                "from_span_first": entry["from_span_first"] or _new_clock_table(),
                "before_span_first": entry["before_span_first"] or _new_clock_table(),
            }
        return {
            "reading_note": READING_NOTE,
            "span_first": self.setup.span_first.isoformat(),
            "clock_unit": self.setup.clock_unit,
            "clock_column": self.cols.clock,
            "sets_sha256": self.setup.sets_sha256,
            "by_month": out,
        }


def check_clocknull(
    archive_root: Path | str,
    days: Sequence[dt.date],
    markets: Mapping[str, Any],
    cols: Columns | None = None,
    *,
    sets_path: Path | str,
    span_first: dt.date,
    clock_unit: str,
) -> dict[str, Any]:
    setup = field_setup(sets_path, span_first, clock_unit)
    acc = ClockNullCheck(data.market_types(markets), cols, setup)
    header = run_pass(archive_root, days, [acc])
    return {**header, **acc.result()}


# ---------------------------------------------------------------- C7 accounts

SENTINEL_PERCENT = 1


def _holder_summary(holder: Mapping[int, int]) -> dict[str, Any]:
    fills = sum(holder.values())
    top_values = heapq.nlargest(TOP_N, holder.values())
    return {
        "fills": fills,
        "accounts": len(holder),
        "largest_account_share": _share(top_values[0], fills),
        "top_ten_accounts_share": _share(sum(top_values), fills),
    }


class AccountCheck:
    """C7: account id coverage and concentration, by month. Output holds counts and shares only, never an id.

    A MISSING id is null or 0 (text rule 2 item 5). A SENTINEL is an id that is neither null nor 0 and whose count in
    `ask_account_id`, or in `bid_account_id`, is at least 1% of the month's trade rows of perp markets. Sentinels are
    written by rank and share only. COVERAGE is the share of those rows whose two ids are present and differ (a sentinel
    counts as present). The per-class concentration is over PRINTS (a row with both ids present and different, a side
    and a present event clock before 2026-07-01), with the classes of `fields.fee_class`. Stage A's per-value
    concentration (`fee_value_concentration`) keeps its rows: ids present and different, and a side.

    In the record, `print_filter.rows_dropped_zero_account` is always empty here, because this check reads the rows
    before the account rules (it counts missing and equal ids itself). The counts of null and 0 ids are in `by_month`.
    """

    def __init__(self, types: Mapping[int, str], cols: Columns | None, setup: FieldSetup) -> None:
        self.types = dict(types)
        self.cols = cols or Columns()
        self.setup = setup
        self.columns = (
            *data.PRINT_FILTER_COLUMNS,
            "is_maker_ask",
            self.cols.maker_fee,
            self.cols.taker_fee,
            self.cols.clock,
        )
        self.counts = data.PrintCounts()
        self.registries = {"maker": ValueCodes(), "taker": ValueCodes()}
        self.months: dict[int, dict[str, Any]] = {}
        self.holders: dict[tuple[str, int, int], dict[int, int]] = {}
        self.class_holders: dict[tuple[str, int, int], dict[int, int]] = {}
        self.rows_side_null = 0

    def _month(self, code: int) -> dict[str, Any]:
        if code not in self.months:
            self.months[code] = {
                "rows": 0,
                "equal_ids": 0,
                "null_account": 0,
                "zero_account": 0,
                "coverage_rows": 0,
                "ask": {"null": 0, "zero": 0, "counter": {}},
                "bid": {"null": 0, "zero": 0, "counter": {}},
            }
        return self.months[code]

    def update(self, day: dt.date, table: pa.Table) -> None:
        label = data.archive_day_name(day)
        keep, counts = data.filter_prints(table, self.types, perp_only=True, drop_equal_accounts=False, label=label)
        self.counts.add(counts)
        if not keep.any():
            return
        t = table.filter(pa.array(keep))
        ts, _ = data.int_column(t, data.BLOCK_TIME, label)
        # the unit is asserted here, before any fee class is assigned
        clock = read_event_clock(t, self.cols.clock, self.setup.clock_unit, ts, label)
        ask, ask_null = data.int_column(t, "ask_account_id", label)
        bid, bid_null = data.int_column(t, "bid_account_id", label)
        side, side_null = data.bool_column(t, "is_maker_ask", label)
        months = month_codes(ts)
        ask_zero = ~ask_null & (ask == 0)
        bid_zero = ~bid_null & (bid == 0)
        any_null = ask_null | bid_null
        # stage A's meaning of equal ids (both present and equal, 0 included): `prints_without_side` keeps using it
        equal = ~ask_null & ~bid_null & (ask == bid)
        equal_counted = equal & ~ask_zero
        any_zero = ~any_null & (ask_zero | bid_zero)
        present = ~any_null & ~ask_zero & ~bid_zero & ~equal
        for m in np.unique(months).tolist():
            sel = months == m
            st = self._month(m)
            st["rows"] += int(sel.sum())
            st["equal_ids"] += int((sel & equal_counted).sum())
            # the rows that rule 2 item 5 drops for a missing id, counted here because this check keeps them in view
            st["null_account"] += int((sel & any_null).sum())
            st["zero_account"] += int((sel & any_zero).sum())
            st["coverage_rows"] += int((sel & present).sum())
            for name, vals, null in (("ask", ask, ask_null), ("bid", bid, bid_null)):
                part = st[name]
                part["null"] += int((sel & null).sum())
                part["zero"] += int((sel & ~null & (vals == 0)).sum())
                merge_counts(part["counter"], vals[sel & ~null])
        usable = present & ~side_null
        is_print = usable & ~clock.missing & (clock.x_us < fields.NOTHING_FROM_US)
        self.rows_side_null += int((~equal & side_null).sum())
        accounts = {"maker": np.where(side, ask, bid), "taker": np.where(side, bid, ask)}
        for role, name in (("maker", self.cols.maker_fee), ("taker", self.cols.taker_fee)):
            codes = self.registries[role].classify(t.column(name))[0]
            for m in np.unique(months[usable]).tolist():
                sel = usable & (months == m)
                for code in np.unique(codes[sel]).tolist():
                    holder = self.holders.setdefault((role, m, code), {})
                    merge_counts(holder, accounts[role][sel & (codes == code)])
            keys, index = fee_keys(t.column(name))
            classes = fields.fee_class_encoded(
                keys, index, role, self.setup.sets, clock.x_us, clock.missing, day, self.setup.span_first
            )
            for m in np.unique(months[is_print]).tolist():
                sel = is_print & (months == m)
                for klass in np.unique(classes[sel]).tolist():
                    holder = self.class_holders.setdefault((role, m, klass), {})
                    merge_counts(holder, accounts[role][sel & (classes == klass)])

    def end_day(self, day: dt.date) -> None:
        return None

    def finish(self) -> None:
        return None

    def _sentinels(self, st: dict[str, Any]) -> dict[str, Any]:
        rows = st["rows"]
        found = {
            i
            for part in (st["ask"], st["bid"])
            for i, n in part["counter"].items()
            if i != 0 and 100 * n >= SENTINEL_PERCENT * rows
        }
        out: dict[str, Any] = {}
        for name in ("ask", "bid"):
            counter = st[name]["counter"]
            counts = sorted((counter.get(i, 0) for i in found), reverse=True)
            out[f"{name}_account_id"] = {
                "list": [{"rank": rank, "share": _share(n, rows)} for rank, n in enumerate(counts, start=1)],
                "repeated_sentinel_share": _share(sum(counts), rows),
            }
        return out

    def result(self) -> dict[str, Any]:
        months: dict[str, Any] = {}
        for code in sorted(self.months):
            st = self.months[code]
            rows = st["rows"]
            entry: dict[str, Any] = {
                "perp_trade_rows": rows,
                "rows_with_equal_account_ids": st["equal_ids"],
                "rows_dropped_null_account": st["null_account"],
                "rows_dropped_zero_account": st["zero_account"],
                "coverage": _share(st["coverage_rows"], rows),
                "coverage_rows": st["coverage_rows"],
                "sentinels": self._sentinels(st),
            }
            for name in ("ask", "bid"):
                part = st[name]
                top = max(part["counter"].values()) if part["counter"] else 0
                entry[f"{name}_account_id"] = {
                    "null_share": _share(part["null"], rows),
                    "zero_share": _share(part["zero"], rows),
                    "most_repeated_value_share": _share(top, rows),
                }
            shares: dict[str, Any] = {}
            by_class: dict[str, Any] = {}
            for role in fields.ROLES:
                reg = self.registries[role]
                for (r, m, c), holder in self.holders.items():
                    if r == role and m == code:
                        shares.setdefault(role, {})[reg.output_label(c)] = _holder_summary(holder)
                for (r, m, klass), holder in sorted(self.class_holders.items()):
                    if r == role and m == code:
                        by_class.setdefault(role, {})[fields.CLASS_LABELS[klass]] = _holder_summary(holder)
            entry["fee_value_concentration"] = shares
            entry["class_concentration"] = by_class
            months[month_label(code)] = entry
        return {
            "print_filter": self.counts.as_dict(),
            "prints_without_side": self.rows_side_null,
            "span_first": self.setup.span_first.isoformat(),
            "clock_unit": self.setup.clock_unit,
            "clock_column": self.cols.clock,
            "sets_sha256": self.setup.sets_sha256,
            "by_month": months,
        }


def check_accounts(
    archive_root: Path | str,
    days: Sequence[dt.date],
    markets: Mapping[str, Any],
    cols: Columns | None = None,
    *,
    sets_path: Path | str,
    span_first: dt.date,
    clock_unit: str,
) -> dict[str, Any]:
    setup = field_setup(sets_path, span_first, clock_unit)
    acc = AccountCheck(data.market_types(markets), cols, setup)
    header = run_pass(archive_root, days, [acc])
    return {**header, **acc.result()}


# ---------------------------------------------------------------- C9 copy

_DATE_IN_NAME = re.compile(r"date=(\d{4}-\d{2}-\d{2})")
_NAME_HEADERS = ("name", "file", "key", "path", "filename")
_BYTES_HEADERS = ("bytes", "size", "length", "content_length", "size_bytes")
_SHA_HEADERS = ("sha256", "sha-256", "sha_256", "checksum_sha256")


def _find_header(header: Sequence[str], options: Sequence[str]) -> int | None:
    lowered = [h.strip().lower() for h in header]
    for option in options:
        if option in lowered:
            return lowered.index(option)
    return None


@dataclass(frozen=True)
class Listing:
    """What the production listing holds. `rows` keeps the LAST row of a date, `duplicates` names every date that has
    more than one row, `sha_column` says whether the file has a digest column and `blank_digest_days` names the dates
    whose digest cell is blank."""

    rows: dict[dt.date, dict[str, Any]]
    duplicates: list[dt.date]
    sha_column: bool
    blank_digest_days: list[dt.date]


def read_listing(path: Path | str) -> Listing:
    """Read the tab-separated production listing: a date or name column, a bytes column, a sha256 column if present."""
    p = data.resolve_metadata_file(path, "listing file")
    try:
        text = p.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise DataError(f"listing file {p.name} is not UTF-8 text") from None
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise DataError(f"listing file {p.name} is empty")
    header = lines[0].split("\t")
    date_col = _find_header(header, ("date",))
    name_col = _find_header(header, _NAME_HEADERS)
    bytes_col = _find_header(header, _BYTES_HEADERS)
    sha_col = _find_header(header, _SHA_HEADERS)
    if (date_col is None and name_col is None) or bytes_col is None:
        raise DataError(f"listing header {header} needs a date or name column and a bytes column")
    out: dict[dt.date, dict[str, Any]] = {}
    duplicates: list[dt.date] = []
    blank: list[dt.date] = []
    for number, line in enumerate(lines[1:], start=2):
        cells = line.split("\t")
        try:
            if date_col is not None:
                day = dt.date.fromisoformat(cells[date_col].strip())
            else:
                found = _DATE_IN_NAME.search(cells[name_col])  # type: ignore[index]
                if not found:
                    raise ValueError("no date in name")
                day = dt.date.fromisoformat(found.group(1))
            size = int(cells[bytes_col].strip())
            sha = cells[sha_col].strip().lower() if sha_col is not None and cells[sha_col].strip() else None
        except (IndexError, ValueError):
            raise DataError(f"listing line {number} cannot be read") from None
        if day in out and day not in duplicates:
            duplicates.append(day)
        if sha_col is not None and sha is None:
            blank.append(day)
        out[day] = {"bytes": size, "sha256": sha}
    return Listing(rows=out, duplicates=sorted(duplicates), sha_column=sha_col is not None, blank_digest_days=blank)


def check_copy(
    archive_root: Path | str,
    listing_path: Path | str,
    days: Sequence[dt.date],
) -> dict[str, Any]:
    """C9: file count, bytes and sha256 of every day file of the range against the production listing.

    The returned `ok` is false when a requested day is absent from the listing (whether or not the copy has it, so an
    empty listing with an empty copy fails), a day is missing from the copy, an extra day is in the copy, bytes or a
    hash differ, a requested day has two listing rows, or the listing has a digest column and a requested day's digest
    cell is blank. `covers_full_span` says whether the requested range is the whole span FIRST_DAY to HARD_LAST: a
    partial range can be `ok` and is not a registrable record. `manifest` is the file manifest (name, bytes, sha256) of
    the day files found.
    """
    listing = read_listing(listing_path)
    for day in days:
        data.check_date(day)
    wanted = set(days)
    in_span = {d: v for d, v in listing.rows.items() if d in wanted}
    outside_span = sum(1 for d in listing.rows if d < data.FIRST_DAY or d > data.HARD_LAST)
    manifest: list[dict[str, Any]] = []
    missing: list[str] = []
    absent_from_both: list[str] = []
    extra: list[str] = []
    bytes_diff: list[dict[str, Any]] = []
    sha_diff: list[str] = []
    total = 0
    for day in days:
        path = data.resolve_day_file(archive_root, day)
        if path is None:
            if day in in_span:
                missing.append(day.isoformat())
            else:
                absent_from_both.append(day.isoformat())
            continue
        size = path.stat().st_size
        digest = data.sha256_day_file(path)
        total += size
        manifest.append({"name": data.archive_day_name(day), "bytes": size, "sha256": digest})
        expected = in_span.get(day)
        if expected is None:
            extra.append(day.isoformat())
            continue
        if expected["bytes"] != size:
            bytes_diff.append({"date": day.isoformat(), "listing_bytes": expected["bytes"], "copy_bytes": size})
        if expected["sha256"] is not None and expected["sha256"] != digest:
            sha_diff.append(day.isoformat())
    duplicate_days = [d.isoformat() for d in listing.duplicates if d in wanted]
    blank_days = [d.isoformat() for d in listing.blank_digest_days if d in wanted]
    ok = not (missing or absent_from_both or extra or bytes_diff or sha_diff or duplicate_days or blank_days)
    return {
        "ok": ok,
        "covers_full_span": wanted == set(data.day_range(data.FIRST_DAY, data.HARD_LAST)),
        "files": len(manifest),
        "total_bytes": total,
        "listing_rows_in_range": len(in_span),
        "listing_rows_outside_span": outside_span,
        "listing_has_sha256": listing.sha_column and bool(listing.rows) and not listing.blank_digest_days,
        "missing_in_copy": missing,
        "absent_from_listing_and_copy": absent_from_both,
        "extra_in_copy": extra,
        "listing_duplicate_days": duplicate_days,
        "listing_blank_digest_days": blank_days,
        "bytes_differ": bytes_diff,
        "sha256_differ": sha_diff,
        "manifest": manifest,
    }


# ---------------------------------------------------------------- C1, the fold manifest and markets.json

DECIMAL_SUM_EXPECTED = 6


@dataclass(frozen=True)
class ManifestRead:
    """What `read_manifest_as_fold_does` found: the counts of the lines it skipped or dropped, the number of lines that
    replaced an earlier line of the same date, and the kept line of every date from FIRST_DAY to HARD_LAST."""

    blank_lines: int
    malformed_lines: int
    lines_before_first_day: int
    lines_after_hard_last: int
    repeated_dates: int
    entries: dict[dt.date, Mapping[str, Any]]


def _manifest_line(line: str) -> tuple[Mapping[str, Any], dt.date] | None:
    """The parsed line and its date, or None for a line that is not a JSON object with a `date` written as an ISO date
    (`dt.date.isoformat()` form). No field other than `date` is read."""
    try:
        record = json.loads(line)
    except (ValueError, RecursionError):
        # CHOICE: any ValueError (a JSON error and the integer-digit limit alike) and a RecursionError (a deeply nested
        # line) make a line malformed, as the brief says: nothing that a line holds stops the check.
        return None
    if not isinstance(record, dict):
        return None
    text = record.get("date")
    if not isinstance(text, str):
        return None
    try:
        day = dt.date.fromisoformat(text)
    except ValueError:
        return None
    if day.isoformat() != text:
        # `fromisoformat` takes `20250117` and week dates: only the plain `YYYY-MM-DD` form is a date here
        return None
    return record, day


def read_manifest_as_fold_does(raw: bytes, name: str) -> ManifestRead:
    """Read the bytes of the fold manifest as the fold's own reader (`lighter/fold_trades.read_manifest`) does: a blank
    line or a line that is not JSON, not an object or has no usable `date` is skipped, and the last line of a date wins.
    Differences from that reader, both stated by the research lead beside the record (runbook step S14): a `date` must
    be a string in the exact `YYYY-MM-DD` form (the fold's reader takes any date it can parse), and a line before
    FIRST_DAY or after HARD_LAST is counted and dropped with none of its other fields read.

    `data.read_fold_manifest` is not used because it refuses a malformed line, which is right for C11 and the run (a
    stop) and is not what check C1 says. A UTF-8 decode error is a DataError that names the file `name` and nothing of
    its bytes."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise DataError(f"fold manifest {name} is not UTF-8 text") from None
    blank = malformed = before = after = repeated = 0
    entries: dict[dt.date, Mapping[str, Any]] = {}
    for line in text.splitlines():
        if not line.strip():
            blank += 1
            continue
        parsed = _manifest_line(line)
        if parsed is None:
            malformed += 1
            continue
        record, day = parsed
        if day < data.FIRST_DAY:
            before += 1
            continue
        if day > data.HARD_LAST:
            after += 1
            continue
        if day in entries:
            repeated += 1
        entries[day] = record
    return ManifestRead(
        blank_lines=blank,
        malformed_lines=malformed,
        lines_before_first_day=before,
        lines_after_hard_last=after,
        repeated_dates=repeated,
        entries=entries,
    )


def _plain_count(value: object) -> int | None:
    """The value when it is an int that is not a bool and is at least 0, else None. `3.0` and `"3"` are not counts."""
    # CHOICE: `type(value) is int` is the test for "an int and not a bool" (as `run._plain_int`), so a float such as
    # `3.0`, a string, a bool and any int subclass are bad, and a huge int is good.
    return value if type(value) is int and value >= 0 else None


def check_fold_manifest_and_markets(
    manifest_path: Path | str, manifest_sha256: str, markets_path: Path | str, markets_sha256: str
) -> dict[str, Any]:
    """Check C1, the fold manifest and markets.json (lock draft 21, section 3, row C1). Reads no day file.

    From the fold manifest (hashed whole against `manifest_sha256`): per day of FIRST_DAY to HARD_LAST, the kept line
    (the last line of the date) and its `rows_size_price_mismatch`, which must be an int that is not a bool and is at
    least 0. A day with no line goes in `days_without_line`, a day with a bad value in `days_bad_value` (the value is
    never written), and a day with a value above 0 in `days_mismatch_above_zero` as `{"date", "rows"}`. From
    `markets.json` (hashed against `markets_sha256`, read twice): per perp market in market id order, the sum of
    `supported_price_decimals` and `supported_size_decimals`, counted in `decimal_sums` when both are good ints. A perp
    market with a field that is missing or bad, or with a sum other than DECIMAL_SUM_EXPECTED, goes in
    `perp_markets_off` (a bad field is written as null, never its value).

    `fold_and_markets_clean` is true exactly when `days_without_line`, `days_bad_value`, `days_mismatch_above_zero` and
    `perp_markets_off` are all empty and `malformed_lines` is 0. It does not judge the type of `usdc_amount` or the
    footer null counts of `size`, `price` and `usdc_amount` (the record of `schema`): the research lead reads those
    beside it and states the three triggers together in the lock draft of runbook step S14.

    A DataError text holds file names and fixed words only."""
    manifest_given = manifest_sha256.strip().lower()
    markets_given = markets_sha256.strip().lower()
    manifest_file = data.resolve_metadata_file(manifest_path, "fold manifest")
    manifest_raw = manifest_file.read_bytes()
    if data.sha256_bytes(manifest_raw) != manifest_given:
        raise DataError("the fold manifest differs from the given sha256")
    markets_file = data.resolve_metadata_file(markets_path, "markets file")
    if data.sha256_bytes(markets_file.read_bytes()) != markets_given:
        raise DataError("markets.json differs from the given sha256")
    # CHOICE: both files are hashed against their given sha256 before either is parsed (the brief orders each hash
    # before its own parse and leaves the order between the two files open), the manifest first.
    manifest = read_manifest_as_fold_does(manifest_raw, manifest_file.name)
    del manifest_raw
    markets, markets_read_sha = data.read_markets(markets_path)
    if markets_read_sha != markets_given:
        raise DataError("markets.json changed between reads")

    days = data.day_range(data.FIRST_DAY, data.HARD_LAST)
    days_without_line: list[str] = []
    days_bad_value: list[str] = []
    days_mismatch_above_zero: list[dict[str, Any]] = []
    mismatch_total = 0
    for day in days:
        record = manifest.entries.get(day)
        if record is None:
            days_without_line.append(day.isoformat())
            continue
        value = _plain_count(record.get("rows_size_price_mismatch"))
        if value is None:
            days_bad_value.append(day.isoformat())
            continue
        mismatch_total += value
        if value > 0:
            days_mismatch_above_zero.append({"date": day.isoformat(), "rows": value})

    # `perp_market_ids` first: it refuses an entry without a market id, a non-integer id and a repeated id, so the entry
    # map below is built from entries that are known to be sound
    perp_ids = sorted(data.perp_market_ids(markets))
    by_id = {int(entry["market_id"]): entry for entry in markets["order_books"]}
    sums: Counter[int] = Counter()
    perp_markets_off: list[dict[str, Any]] = []
    for market_id in perp_ids:
        entry = by_id[market_id]
        price_decimals = _plain_count(entry.get("supported_price_decimals"))
        size_decimals = _plain_count(entry.get("supported_size_decimals"))
        decimal_sum = None if price_decimals is None or size_decimals is None else price_decimals + size_decimals
        if decimal_sum is not None:
            sums[decimal_sum] += 1
        if decimal_sum != DECIMAL_SUM_EXPECTED:
            symbol = entry.get("symbol")
            perp_markets_off.append(
                {
                    "market_id": market_id,
                    "symbol": symbol if isinstance(symbol, str) else None,
                    "price_decimals": price_decimals,
                    "size_decimals": size_decimals,
                }
            )

    # CHOICE: a day with no line and a malformed line make the flag false although the lock's failure column names
    # neither: a missing or unreadable line cannot show that rule 10 (a) holds.
    clean = not (days_without_line or days_bad_value or days_mismatch_above_zero or perp_markets_off) and (
        manifest.malformed_lines == 0
    )
    return {
        "manifest_sha256": manifest_given,
        "blank_lines": manifest.blank_lines,
        "malformed_lines": manifest.malformed_lines,
        "lines_before_first_day": manifest.lines_before_first_day,
        "lines_after_hard_last": manifest.lines_after_hard_last,
        "repeated_dates": manifest.repeated_dates,
        "days_in_range": len(days),
        "days_without_line": days_without_line,
        "days_bad_value": days_bad_value,
        "mismatch_total": mismatch_total,
        "days_mismatch_above_zero": days_mismatch_above_zero,
        "markets_sha256": markets_given,
        "perp_markets": len(perp_ids),
        "decimal_sums": {str(total): sums[total] for total in sorted(sums)},
        "perp_markets_off": perp_markets_off,
        "fold_and_markets_clean": clean,
    }
