"""The return-free checks of horizon-zf1 (lock draft 4, section 3): C1, C2, C3, C4, C6, C7 and C9.

Every function returns a JSON-ready dict of counts, shares and quantiles. None of them reads a price, a size or an
amount (the reader of `horizon/zf1/data.py` refuses those columns), joins a fee class to a price, or outputs an account
id: accounts are grouped for counts, shares and ranks only.

POPULATIONS
- C2 counts the prints (rule 2 item 5) of every market the file lists or not, so that the by-market-type view can show
  whether fees differ for spot. Its first-positive-day figure is given for all prints and for perp prints. C3, C4, C6
  and C7 use the prints of perp markets only (the judged population). A row of which either account id is missing is
  dropped by the print filter (rule 2 item 5) and counted per month in `rows_dropped_null_account`. C7 reads the perp
  `trade` rows before the equal-account and missing-account drops, to count the rows with equal or missing ids (it
  reports the missing ones per month as `rows_dropped_null_account` too), and takes its fee-value shares from the
  prints that have both ids.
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
import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Context, Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from horizon.zf1 import data
from horizon.zf1.data import DataError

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


def value_key(value: Any) -> str | None:
    """A plain string key for a fee or id value. None stays None."""
    if value is None:
        return None
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            return str(int(value))
        return repr(value)
    if isinstance(value, Decimal):
        # exact: the default context rounds to 28 digits, a decimal128 holds 38
        return format(value.normalize(Context(prec=max(len(value.as_tuple().digits), 1) + 2)), "f")
    return str(value)


def key_is_positive(key: str) -> bool:
    try:
        return float(key) > 0
    except ValueError:
        return False


def key_is_zero(key: str) -> bool:
    try:
        return float(key) == 0
    except ValueError:
        return False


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


# ---------------------------------------------------------------- C7 accounts


class AccountCheck:
    """C7: account id coverage and concentration, by month. Output holds counts and shares only, never an id."""

    def __init__(self, types: Mapping[int, str], cols: Columns | None = None) -> None:
        self.types = dict(types)
        self.cols = cols or Columns()
        self.columns = (*data.PRINT_FILTER_COLUMNS, "is_maker_ask", self.cols.maker_fee, self.cols.taker_fee)
        self.counts = data.PrintCounts()
        self.registries = {"maker": ValueCodes(), "taker": ValueCodes()}
        self.months: dict[int, dict[str, Any]] = {}
        self.holders: dict[tuple[str, int, int], dict[int, int]] = {}
        self.rows_side_null = 0

    def _month(self, code: int) -> dict[str, Any]:
        if code not in self.months:
            self.months[code] = {
                "rows": 0,
                "equal_ids": 0,
                "null_account": 0,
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
        ask, ask_null = data.int_column(t, "ask_account_id", label)
        bid, bid_null = data.int_column(t, "bid_account_id", label)
        side, side_null = data.bool_column(t, "is_maker_ask", label)
        months = month_codes(ts)
        equal = ~ask_null & ~bid_null & (ask == bid)
        for m in np.unique(months).tolist():
            sel = months == m
            st = self._month(m)
            st["rows"] += int(sel.sum())
            st["equal_ids"] += int((sel & equal).sum())
            # the rows that rule 2 item 5 drops for a missing id, counted here because this check keeps them in view
            st["null_account"] += int((sel & (ask_null | bid_null)).sum())
            for name, vals, null in (("ask", ask, ask_null), ("bid", bid, bid_null)):
                part = st[name]
                part["null"] += int((sel & null).sum())
                part["zero"] += int((sel & ~null & (vals == 0)).sum())
                merge_counts(part["counter"], vals[sel & ~null])
        usable = ~equal & ~side_null & ~ask_null & ~bid_null
        self.rows_side_null += int((~equal & side_null).sum())
        accounts = {"maker": np.where(side, ask, bid), "taker": np.where(side, bid, ask)}
        for role, name in (("maker", self.cols.maker_fee), ("taker", self.cols.taker_fee)):
            codes = self.registries[role].classify(t.column(name))[0]
            for m in np.unique(months[usable]).tolist():
                sel = usable & (months == m)
                for code in np.unique(codes[sel]).tolist():
                    holder = self.holders.setdefault((role, m, code), {})
                    merge_counts(holder, accounts[role][sel & (codes == code)])

    def end_day(self, day: dt.date) -> None:
        return None

    def finish(self) -> None:
        return None

    def result(self) -> dict[str, Any]:
        months: dict[str, Any] = {}
        for code in sorted(self.months):
            st = self.months[code]
            rows = st["rows"]
            entry: dict[str, Any] = {
                "perp_trade_rows": rows,
                "rows_with_equal_account_ids": st["equal_ids"],
                "rows_dropped_null_account": st["null_account"],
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
            for role in ("maker", "taker"):
                reg = self.registries[role]
                for (r, m, c), holder in self.holders.items():
                    if r != role or m != code:
                        continue
                    fills = sum(holder.values())
                    top_values = heapq.nlargest(TOP_N, holder.values())
                    shares.setdefault(role, {})[reg.output_label(c)] = {
                        "fills": fills,
                        "accounts": len(holder),
                        "largest_account_share": _share(top_values[0], fills),
                        "top_ten_accounts_share": _share(sum(top_values), fills),
                    }
            entry["fee_value_concentration"] = shares
            months[month_label(code)] = entry
        return {
            "print_filter": self.counts.as_dict(),
            "prints_without_side": self.rows_side_null,
            "by_month": months,
        }


def check_accounts(
    archive_root: Path | str,
    days: Sequence[dt.date],
    markets: Mapping[str, Any],
    cols: Columns | None = None,
) -> dict[str, Any]:
    acc = AccountCheck(data.market_types(markets), cols)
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
