"""The return-free skeleton of horizon-zf1 (lock draft 25, rules 2 to 7 and 9, Part A1a): day files in, prints, units of
both legs and reference queries out, with no price, no size and no amount anywhere.

This is the ONE shared driver for density (Part A2), the dry run (Part C) and the run (Part D2). It reads each day file
once through `data.read_day` (called through the module, so a test can replace it) with the return-free columns only,
and calls `visit(window)` once per day of the list, where the WINDOW of day D holds the prints of the files D-1, D and
D+1 that are in the list, the units of the centre file D, and the reference queries of those units. A later part joins
prices and amounts to a window by the `(market, id)` of its prints (Part A1b) and never changes a line here.

IMPORTS: the standard library, numpy, `pyarrow` and `pyarrow.compute` (no Parquet reader, no dataset, no pandas), and of
the package `data`, `fields`, `checks`, `spread` and `lock`.

POPULATION OF A PASS (the scope). `SkeletonConfig.market_scope` is `"perp"` (every perp market) or `"other"` (the listed
markets that are not perps and the ids the markets file does not list, never a row with a null `market_id` and never a
perp row, for check C5). A pass never mixes the scopes. In the scope `"other"` the row group is cut to its rows with a
present market id that is not a perp, steps 2 to 8 run on that cut only, and `data.filter_prints` is called with
`perp_only=False`, so its counts, `rows_equal_accounts_by_month` and every stop are those of the scope alone. Step 1
counts the whole row group in both scopes.

PER ROW GROUP, in this order. Each later count and drop takes a row under the first step of 2 to 7 that applies to it
(# CHOICE: the order of the counts is the order of the steps below).
1. Every row is counted by market id in `rows_by_market` (`"null"` for a null id), every `trade` row by market id in
   `trade_rows_by_market` (only for files dated on or after `span_first`, the span of check C5's 1% test).
2. Rows of the scope whose `trade_type` is not `trade` are counted per month of the file's date and per type (a null
   type is `(null)`, a real type that reads `(null)` or `(other)` is written in JSON quotes as
   `checks.ValueCodes.output_label` writes it).
3. THE REQUIRED-FIELD STOP (rule 9 item 3) on every trade row of the scope, before the account, clock and July drops: a
   null `id` or `is_maker_ask`, or under the rule `"order"` a null taker order id, stops the pass with a DataError that
   names the file label, the field and the count of the row group in which it was found (# CHOICE: the count is that of
   the row group that stopped the read, which is the whole file for a file of one row group).
4. The event clock by `checks.read_event_clock` with the declared unit on every trade row of the scope (a stop on a
   wrong unit). A broken clock on a row that is not a trade row of the scope stops nothing.
5. The account drop: `data.filter_prints(...)` (rows of the scope, `trade`, both account ids present, not 0 and
   different). Its `PrintCounts` are added to `print_filter`, and the rows it drops for equal ids are counted per month
   of the file's date in `rows_equal_accounts_by_month`.
6. Among the rows that step 5 keeps, a row whose clock is null or zero is dropped and counted per month, market, maker
   class and taker class (`clock_missing_by_*`), and then a row whose clock is at or after 2026-07-01 00:00:00 UTC is
   dropped and counted per month and market (`x_after_hard_last`). The population of `clock_missing_by_*` is the prints
   after the account drop, which is not the population of check C4's `clocknull` (before the drop).
7. THE WINDOW GUARD: a remaining print whose clock is more than `lock.CLOCK_SLACK_US` (six hours) from its block time
   stops the pass. A unit of file D then has `x` within six hours of day D, a reference it asks for lies within
   `|offset| + lock.STALE_US` of that `x`, and the print that serves it lies within six hours of its own file's day, so
   with the bound of `SkeletonConfig` and a complete day list every such print is in file D-1, D or D+1.
8. Per remaining print the arrays of `Prints`: market int32 (a market id outside the int32 range stops the pass before
   any cast, # CHOICE: only the remaining prints are judged), id int64, x int64 microseconds, side int8, maker and taker
   class int8, maker and taker account int64, maker and taker code int32, taker order id int64 (0 where null under the
   rule `"side"`), file day int32, block time int64 milliseconds and the taker fee position int8 (rule 6 of lock draft
   25: the position of the print's taker fee key in `SkeletonConfig.d_p_by_fee`, -1 for a key that has no hold). A print
   of class `P` must have a position and no other print may (else a DataError with a count).
A keyed count of zero is not written: a month or a key that nothing hit is absent from `SkeletonCounts` and from
`as_dict`. Two exceptions: `as_dict` writes all three kinds of `events_mixed` (`both`, `class`, `side`), zeros included,
for every month that has a mixed event, and it writes the scalars `files_read` and the `print_filter` counts
(`rows_read`, `rows_dropped_market`, `rows_not_trade`, `rows_equal_accounts`) whatever their value. Rule 6 adds two
counts of the owned judged events of a centre file, by month: `events_p_by_fee` (the events of class `P` by the fee key
of their first-match print) and `events_p_fee_mixed` (the events whose prints carry two or more distinct taker fee keys
of class `P`, taking the hold of the first match).

WINDOWS. `walk` reads the files of the day list in date order. At the window of day D it holds the prints of D-1, D and
D+1 (the files of the list only, so the first and last windows hold two, and no day outside the list is opened). A file
is read once, when the window of the day before it first needs it, and kept until the window of the day after it has
been built (# CHOICE: the cache is a dictionary from list position to the file's `Prints`, trimmed before each read, so
at most three files are held). A file that cannot be read stops the pass at the window that needs it, after the visits
of the earlier windows. In the window the prints are in `(market, x, id)` order. A `(market, id)` pair that occurs
twice stops the pass.

MEMORY (bytes, `P` the prints of the three files of the window, `n` the prints of the centre file, `E` its taker events,
`M` the prints of those events, `K_m` and `K_t` the numbers of distinct query offsets of leg M and leg T):
- a print of a file holds 68 bytes: market 4, id 8, x 8, side 1, two classes 2, two accounts 16, two codes 8, taker
  order 8, file day 4, block time 8, taker fee position 1 (draft 25: it was 67). The cache holds 68 x P at most.
- the window holds a sorted copy of the prints, 68 x P, built field by field (one transient field of 8 x P), plus the
  sort order and the duplicate-check order (16 x P while building). The side lookup of the queries holds the full
  lexsort order (8 x P) and the gathered x copies (8 x P), and while it is built its local market and side copies
  (5 x P) are alive too, so its peak is 21 x P, and it keeps 16 x P until the window is built.
- a unit of leg M holds 44 bytes (print index 8, market 4, x 8, side 1, class 1, code 4, file day 4, minute 8, week 4,
  judged 1, counter class 1) and 17 bytes per query offset (defined 1, `a` index 8, `b` index 8). A taker event holds 48
  bytes (the 43 of a leg M unit without the counter class, the fee position `fee_p` 1 and the hold `hold_p` 4: it was
  43), 8 bytes of offset into `members`, 8 bytes per member and 17 bytes per query offset, and `member_offsets` holds
  one more entry than there are events (a constant 8).
- rule 6 of draft 25 asks leg T for one query per distinct premium hold (eight, since the flat fee 200 and the tier 210
  share 150 ms) beside `-D_Z`: the query count `K_t` of the density pass and the dry run grows from 2 plus the extras
  to 9 plus the extras. In the passes of the run the extras of leg T grow from `{-600 ms, -280 ms, -1 us}` to
  `{-600, -400, -390, -380, -360, -340, -320, -280 ms, -1 us}` (the `-2 x hold` that `T.before_hold` needs, of which
  `-300 ms` is `-D_Z`), so `K_t` goes from 5 to 18 and the window holds `13 x 17 = 221` bytes more per event. Together
  with the 5 bytes per event of `fee_p` and `hold_p` and the 1 byte per print of the fee position, in the cache and in
  the window, that is the whole of the change (the transient of the resolution of a query at an own hold is in
  `accumulate.py`).
- the peak is the larger of two phases, and it holds when `visit` keeps no reference to the window (`walk` itself does
  not bind it, so the previous window is freed before the next file is read). It is an estimate traced from the code,
  not a measurement: the workspace of numpy's sorts and the transient of `_query_offset` (about 42 to 50 bytes per unit
  of the largest market segment of a leg) are not in it.
  READ PHASE: the cache of the other files plus the transient of one file read, which is the sink parts plus the
  `np.concatenate` of `Prints`, 2 x 68 x n_file, plus two Arrow row groups (the one `_read_file` holds while
  `data.read_day` reads the next) and the per-row-group arrays of `_read_group`, which the READ GROUP paragraph counts.
  BUILD PHASE: the cache 68 x P, the sorted copy 68 x P, the sort and duplicate-check orders 16 x P, one field transient
  8 x P (these two groups are alive one after the other), then the lookup at its peak of 21 x P, the units, their
  queries and members, the window index that `_build_window` keeps while the units are built (8 x n) and the copy of
  the event representatives during the leg T queries (8 x E): `136 x P + 21 x P + n x (52 + 17 x K_m) + E x (64 + 17 x
  K_t) + 8 x M` (it was 134 x P and 59 x E), plus the transient of the taker-event grouping, `49 x P + 31 x E_w + 66 x E
  + 24 x M`, `E_w` being the taker events of the three files of the window (at most P, so at most `80 x P + 66 x E + 24
  x M`). The 49 x P is that of the rule `"side"` (41 x P under `"order"`) and counts the fee-position array of the
  window and its masked copy (2 x P, new), the 31 x E_w counts the two `reduceat` results and the boolean temporaries
  of the fee-mixed flag (6 x E_w, new), and up to 3 x P of boolean temporaries come on top of it. The expression of
  `hold_p` in `_build_window` (the clamped position, the gathered holds, the mask and the `where` result) is a
  transient of about 10 x E, freed before the leg T queries are built, and below the stated peak.
- the part the window keeps for `visit` is `68 x P + n x (44 + 17 x K_m) + E x (56 + 17 x K_t) + 8 x M + 8` (the
  function `window_bytes` states it and a test equals it to the bytes of the arrays), while the cache holds a further
  68 x P. The lead checks the estimate against the largest per-file row count of check C1 and `MEMORY_CAP` before Part
  A2's first server pass, and compares it with the peak that pass measures.
- READ GROUP, the arrays that `_read_group` holds for one row group (traced from the code, not a measurement). `N` is
  the rows of the row group, `K` its rows of the scope (`N` in the scope `"perp"`), `T` its trade rows of the scope, `n`
  the prints it keeps and `R` the bytes of one row of the 12 columns of the table (8 for an int64 column, 4 plus the
  string length for `trade_type`, a fee column at its own width). The numpy arrays stay alive until the function
  returns, so its fixed bytes are, with `T` and `n` at most `K`:
  `14 x N + 112 x T + 77 x n` in the scope `"perp"` (the `14 x N` is market 8 and the null, trade, perp, other,
  trade-row and keep masks; the `112 x T` is the arrays of the trade rows: the market, block time, id, the two account
  ids, the two order ids and the taker order 8 each and their null masks, the flag and the kept mask, the event clock
  11, the two class arrays 16, the last fee index 8, the taker fee position 1 (new, it was 111) and four masks; the
  `77 x n` is the kept market 8, the maker and taker accounts 16, the `outside` mask 1 and the 52 new bytes per print of
  the arrays handed to `sink` (51 and the fee position), of which 68 x n stay there), and
  `12 x N + 13 x K + 112 x T + 77 x n` in the scope `"other"` (the cut mask, then the scope's own copies of the market,
  trade, in-scope, other, trade-row and keep arrays). With `T` and `n` equal to `N` this is about 203 x N bytes.
  The transients of single statements are below that end value: `data.filter_prints`, called twice one after the other,
  needs about 60 x K inside `np.unique` and the object label arrays, `fields.fee_class_encoded` about 40 x T and
  `_fee_positions` about 16 x T, and the class agreement check of rule 6 gathers `classes["taker"][remaining]` (int64)
  and `taker_fee_p[remaining]` with their two comparison masks, about 12 x n while it runs (gate 275 note 7).
  The variable-width Arrow terms, per scope, that come on top:
  - in the scope `"other"` only, the whole-table filter copy `table.filter` of the rows of the scope, `R x K` bytes
    (`trade_type` strings included, 4 bytes of offset and the string per row), alive until the function returns;
  - in both scopes, the trade-row filter copy `t`, `R x T` bytes, of which the variable-width columns are `trade_type`
    (4 bytes of offset plus the 5 bytes of `trade` per row) and the two fee columns of the type that check C1 settles
    (the width of that type per row), plus the transient copy of the `trade_type` strings of the rows that are not
    trades, `(4 + L) x (K - T)` with `L` their mean length;
  - per fee column, one at a time: the dictionary encoding `4 x T` bytes of indices and `D x w` bytes of dictionary, and
    the Python key list of the fee keys, `D x (8 + 49 + L)` bytes (`D` the distinct fee values of the row group, `w`
    their width, `L` the length of a key), from which the class of each distinct key is found once;
  - a `combine_chunks` copy of a column only when the read left it in more than one chunk, at most that column's bytes.

SETTLED BOUNDS, one definition for every later part. `units_settled_us` is the start of day D+1 in microseconds minus
`CLOCK_SLACK_US`: no unit of a later window has a smaller `x`. `prints_settled_us` is the start of day D+2 minus
`CLOCK_SLACK_US`: every print that a later window adds has `x` at or above it. Both are the largest int64 for the last
window of the list. Part C prices, from a window, only the prints below `units_settled_us - PLANT_T_LEAD_US`: every unit
of a later window has `x` at or above `units_settled_us`, so a later taker event moves the latent value from
`units_settled_us - PLANT_T_LEAD_US` at the earliest and a later maker unit from `units_settled_us + PLANT_M_DELAY_US`,
and every print below that bound is already held, since a print that a later window adds has `x` at or above
`prints_settled_us`.

ACCOUNT IDS stay in memory. No message of an error raised here holds an account id, a clock value or another value of
the data: it names the file label, the stage, the field and a count. `SkeletonCounts` holds no account id, no code, no
clock value and no price.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from horizon.zf1 import checks, data, fields, lock, spread
from horizon.zf1.data import DataError, DayListError

SCOPES = ("perp", "other")
INT32_MIN = int(np.iinfo(np.int32).min)
INT32_MAX = int(np.iinfo(np.int32).max)
ACCOUNT_INDEX_LIMIT = INT32_MAX + 1
SLACK_MS = lock.CLOCK_SLACK_US // fields.MS_TO_US
FIELD_COLUMNS = (
    "id",
    "market_id",
    "trade_type",
    "is_maker_ask",
    "ask_account_id",
    "bid_account_id",
    "ask_id",
    "bid_id",
)
MIXED_KINDS = ("both", "class", "side")

PRINT_DTYPES = {
    "market": np.dtype(np.int32),
    "id": np.dtype(np.int64),
    "x": np.dtype(np.int64),
    "side": np.dtype(np.int8),
    "maker_class": np.dtype(np.int8),
    "taker_class": np.dtype(np.int8),
    "maker_account": np.dtype(np.int64),
    "taker_account": np.dtype(np.int64),
    "maker_code": np.dtype(np.int32),
    "taker_code": np.dtype(np.int32),
    "taker_order": np.dtype(np.int64),
    "file_day": np.dtype(np.int32),
    "block_ms": np.dtype(np.int64),
    # rule 6 of lock draft 25: the position of the print's taker fee key in `SkeletonConfig.d_p_by_fee` (its stored
    # order), -1 when the key is null or not a key of that map (so for PLUS, ADV, OTHER and zero keys)
    "taker_fee_p": np.dtype(np.int8),
}
UNIT_DTYPES = {
    "print_index": np.dtype(np.int64),
    "market": np.dtype(np.int32),
    "x": np.dtype(np.int64),
    "side": np.dtype(np.int8),
    "cls": np.dtype(np.int8),
    "counter_cls": np.dtype(np.int8),
    "code": np.dtype(np.int32),
    "file_day": np.dtype(np.int32),
    "minute": np.dtype(np.int64),
    "week": np.dtype(np.int32),
    "judged": np.dtype(np.bool_),
}
# The two arrays that leg T's units hold beyond leg M's: the fee position of the first-match print and its hold.
T_FEE_P_DTYPE = np.dtype(np.int8)
T_HOLD_P_DTYPE = np.dtype(np.int32)
QUERY_DTYPES = {"defined": np.dtype(np.bool_), "a_index": np.dtype(np.int64), "b_index": np.dtype(np.int64)}
BYTES_PER_PRINT = sum(d.itemsize for d in PRINT_DTYPES.values())
BYTES_PER_M_UNIT = sum(d.itemsize for d in UNIT_DTYPES.values())
# A taker event holds the unit arrays of leg M but the counter class, plus `fee_p` (int8) and `hold_p` (int32).
BYTES_PER_T_UNIT = (
    BYTES_PER_M_UNIT - UNIT_DTYPES["counter_cls"].itemsize + T_FEE_P_DTYPE.itemsize + T_HOLD_P_DTYPE.itemsize
)
BYTES_PER_QUERY = sum(d.itemsize for d in QUERY_DTYPES.values())
BYTES_PER_MEMBER = np.dtype(np.int64).itemsize
BYTES_PER_OFFSET = np.dtype(np.int64).itemsize


# ---------------------------------------------------------------- the configuration


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True, eq=False)
class SkeletonConfig:
    """The arguments of a pass, every one required. `__post_init__` refuses with a ValueError that names the field.

    `d_p_by_fee` is rule 6 of lock draft 25: the premium taker hold in microseconds of each taker fee key of class `P`,
    as pairs `(key, hold)` sorted by key (`d_p_pairs` builds them from a mapping), and its keys are exactly the taker
    `P` keys of `setup.sets`."""

    columns: checks.Columns
    setup: checks.FieldSetup
    excluded_months: tuple[str, ...]
    event_rule: str
    d_z_us: int
    d_p_by_fee: tuple[tuple[str, int], ...]
    extra_m_offsets_us: tuple[int, ...]
    extra_t_offsets_us: tuple[int, ...]
    account_index: np.ndarray | None
    market_scope: str

    def __post_init__(self) -> None:
        if self.event_rule not in lock.EVENT_RULES:
            raise ValueError(f"event_rule must be one of {', '.join(lock.EVENT_RULES)}")
        if not _is_int(self.d_z_us) or self.d_z_us <= 0:
            raise ValueError("d_z_us must be a positive int")
        pairs = self.d_p_by_fee
        if not (
            isinstance(pairs, tuple)
            and all(isinstance(p, tuple) and len(p) == 2 and isinstance(p[0], str) and _is_int(p[1]) for p in pairs)
        ):
            raise ValueError("d_p_by_fee must be a tuple of (str, int) pairs")
        if len(pairs) == 0:
            raise ValueError("d_p_by_fee must not be empty")
        # The position is an int8: the values 0 to the maximum name a pair and -1 names none, so the maximum plus one
        # pairs fit (Codex 8).
        if len(pairs) > np.iinfo(PRINT_DTYPES["taker_fee_p"]).max + 1:
            raise ValueError("d_p_by_fee holds more pairs than the positions 0 to 127 of an int8 can name")
        keys = [key for key, _hold in pairs]
        if any(later <= earlier for earlier, later in zip(keys, keys[1:], strict=False)):
            raise ValueError("d_p_by_fee must hold distinct keys sorted by key")
        if any(hold <= 0 for _key, hold in pairs):
            raise ValueError("d_p_by_fee must hold positive int values")
        # CHOICE: the keys are those of the taker class `P` of the sets the config holds (rule 6: "every value of the
        # taker set of class P has a hold, and no other value has one"), read from `FeeSets.members` as the class code
        # of a print is read from `FeeSets.lookup`.
        if set(keys) != set(self.setup.sets.members["taker"].get("P", ())):
            raise ValueError("d_p_by_fee must hold exactly the taker P keys of the sets")
        for name in ("extra_m_offsets_us", "extra_t_offsets_us"):
            offsets = getattr(self, name)
            if not isinstance(offsets, tuple) or not all(_is_int(o) for o in offsets):
                raise ValueError(f"{name} must be a tuple of ints")
        # the largest query reach: 2 x slack + |offset| + STALE must fit one day, else the three-file window could miss
        # the print that serves a reference
        room = fields.US_PER_DAY - 2 * lock.CLOCK_SLACK_US - lock.STALE_US
        for name, size in (
            ("d_z_us", self.d_z_us),
            *(("d_p_by_fee", hold) for _key, hold in pairs),
            *(("extra_m_offsets_us", abs(o)) for o in self.extra_m_offsets_us),
            *(("extra_t_offsets_us", abs(o)) for o in self.extra_t_offsets_us),
        ):
            if size > room:
                raise ValueError(f"{name} holds an offset too large for the three-file window")
        # CHOICE: `TUnits.hold_p` is int32, so a hold above the int32 range is refused here although the window room
        # (about 43 x 10^9 microseconds) would allow it. The documented holds are at most 200,000.
        if any(hold > INT32_MAX for _key, hold in pairs):
            raise ValueError("d_p_by_fee holds a value above the int32 range")
        # CHOICE: the months are a tuple (a frozen config cannot normalise a list), each checked as `spread._excluded`
        # checks it, which is a DataError.
        if not isinstance(self.excluded_months, tuple):
            raise ValueError("excluded_months must be a tuple of YYYY-MM months")
        spread._excluded(self.excluded_months)
        index = self.account_index
        if index is not None:
            if not isinstance(index, np.ndarray) or index.dtype != np.int64:
                raise ValueError("account_index must be an int64 numpy array")
            if index.ndim != 1:
                raise ValueError("account_index must be one-dimensional")
            if len(index) >= ACCOUNT_INDEX_LIMIT:
                raise ValueError("account_index holds 2**31 ids or more")
            if len(index) > 1 and not (index[1:] > index[:-1]).all():
                raise ValueError("account_index must be sorted and distinct")
        if self.market_scope not in SCOPES:
            raise ValueError(f"market_scope must be one of {', '.join(SCOPES)}")
        if index is not None and self.market_scope == "other":
            raise ValueError("account_index must be None in the market_scope other")


def study_days(span_first: dt.date) -> list[dt.date]:
    """The days of the study: the day before `span_first` through `lock.HARD_LAST` (rule 2 item 2)."""
    first = fields.check_span_first(span_first) - dt.timedelta(days=1)
    return data.day_range(first, lock.HARD_LAST)


def read_columns(columns: checks.Columns) -> list[str]:
    """The columns a pass reads (`data.read_day` adds the block time). No price, size or amount."""
    return [*FIELD_COLUMNS, columns.clock, columns.maker_fee, columns.taker_fee]


def d_p_pairs(mapping: Mapping[str, int]) -> tuple[tuple[str, int], ...]:
    """A mapping from taker fee key to premium hold in microseconds, as the sorted pairs that
    `SkeletonConfig.d_p_by_fee` holds."""
    return tuple(sorted((key, hold) for key, hold in mapping.items()))


def p_holds_us(config: SkeletonConfig) -> np.ndarray:
    """The holds of `config.d_p_by_fee`, in pair order, as int32: the entry at position `taker_fee_p` of a print is the
    hold of its taker fee key."""
    return np.array([hold for _key, hold in config.d_p_by_fee], dtype=T_HOLD_P_DTYPE)


# ---------------------------------------------------------------- the arrays


@dataclass(frozen=True, eq=False)
class Prints:
    """Parallel arrays, one entry per print. In a `Window` they are in `(market, x, id)` order."""

    market: np.ndarray
    id: np.ndarray
    x: np.ndarray
    side: np.ndarray
    maker_class: np.ndarray
    taker_class: np.ndarray
    maker_account: np.ndarray
    taker_account: np.ndarray
    maker_code: np.ndarray
    taker_code: np.ndarray
    taker_order: np.ndarray
    file_day: np.ndarray
    block_ms: np.ndarray
    taker_fee_p: np.ndarray

    def __len__(self) -> int:
        return len(self.id)


@dataclass(frozen=True, eq=False)
class Query:
    """The reference at one offset for each unit: `a_index` and `b_index` are window indices of the last print with
    side +1 and the last with side -1 at or before the query clock (-1 when there is none or it is stale), `defined`
    is true where both exist."""

    defined: np.ndarray
    a_index: np.ndarray
    b_index: np.ndarray


@dataclass(frozen=True, eq=False)
class MUnits:
    """Leg M: every print of the centre file is one unit (a maker fill). `cls` is the maker class, `counter_cls` the
    taker class and `code` the maker's account code."""

    print_index: np.ndarray
    market: np.ndarray
    x: np.ndarray
    side: np.ndarray
    cls: np.ndarray
    counter_cls: np.ndarray
    code: np.ndarray
    file_day: np.ndarray
    minute: np.ndarray
    week: np.ndarray
    judged: np.ndarray
    queries: Mapping[int, Query]

    def __len__(self) -> int:
        return len(self.x)


@dataclass(frozen=True, eq=False)
class TUnits:
    """Leg T: one unit per taker event of the centre file (an event belongs to the window of the file of its smallest-id
    print). `print_index` is that print, `cls` the taker class and `code` the taker's account code. `members` holds the
    window indices of the prints of every event, one flat array in event order and, within an event, in id order, and
    `member_offsets` (one more entry than there are events) cuts it: event k owns `members[member_offsets[k]:
    member_offsets[k + 1]]`. # CHOICE: one flat array with offsets, so no per-event array is allocated.

    `fee_p` is the position, in `SkeletonConfig.d_p_by_fee`, of the taker fee key of the event's first-match print (the
    print of `print_index`), -1 when that print is not of class `P`. `hold_p` is the hold in microseconds of that key
    (`p_holds_us`), 0 where `fee_p` is -1, so an event whose first-match print is of class `Z` has `hold_p == 0`
    whatever its later prints carry (rule 6 of lock draft 25)."""

    print_index: np.ndarray
    market: np.ndarray
    x: np.ndarray
    side: np.ndarray
    cls: np.ndarray
    code: np.ndarray
    file_day: np.ndarray
    minute: np.ndarray
    week: np.ndarray
    judged: np.ndarray
    fee_p: np.ndarray
    hold_p: np.ndarray
    members: np.ndarray
    member_offsets: np.ndarray
    queries: Mapping[int, Query]

    def __len__(self) -> int:
        return len(self.x)


@dataclass(frozen=True, eq=False)
class Window:
    """What `visit` receives for the centre day `centre`. See the module docstring for the settled bounds."""

    centre: dt.date
    units_settled_us: int
    prints_settled_us: int
    prints: Prints
    m_units: MUnits
    t_units: TUnits


# ---------------------------------------------------------------- the counts


def _bump(target: Counter[str], key: str, n: int) -> None:
    if n:
        target[key] += int(n)


def _nested(target: dict[str, Counter[str]], outer: str) -> Counter[str]:
    return target.setdefault(outer, Counter())


def _sorted_flat(counter: Mapping[str, int]) -> dict[str, int]:
    return {key: int(counter[key]) for key in sorted(counter)}


def _sorted_nested(nested: Mapping[str, Mapping[str, int]]) -> dict[str, dict[str, int]]:
    return {outer: _sorted_flat(nested[outer]) for outer in sorted(nested)}


@dataclass
class SkeletonCounts:
    """What a pass saw and dropped, by reason. Counts only: no account id, code, clock value or price. A count of zero
    is absent. Market ids are decimal strings (`null` for a null id), months are `YYYY-MM` of the file's date and class
    labels are those of `fields.CLASS_LABELS`."""

    market_scope: str
    complete: bool = False
    files_read: int = 0
    rows_by_market: Counter[str] = field(default_factory=Counter)
    trade_rows_by_market: Counter[str] = field(default_factory=Counter)
    rows_equal_accounts_by_month: Counter[str] = field(default_factory=Counter)
    print_filter: data.PrintCounts = field(default_factory=data.PrintCounts)
    rows_other_type: dict[str, Counter[str]] = field(default_factory=dict)
    clock_missing_by_market: dict[str, Counter[str]] = field(default_factory=dict)
    clock_missing_by_maker_class: dict[str, Counter[str]] = field(default_factory=dict)
    clock_missing_by_taker_class: dict[str, Counter[str]] = field(default_factory=dict)
    x_after_hard_last: dict[str, Counter[str]] = field(default_factory=dict)
    prints_kept: Counter[str] = field(default_factory=Counter)
    events_mixed: dict[str, Counter[str]] = field(default_factory=dict)
    # Rule 6 of lock draft 25. CHOICE: both counts are over the OWNED events whose unit is JUDGED (rule 2 item 2),
    # keyed by the month of the centre file, while rule 6 says "events": a count of every owned event would put
    # reference-only files and excluded months in a record whose other figures are judged. The lead reads
    # `events_p_by_fee[month]["200"] > 0` for a judged month as row C10's "a flat value on a judged day". A key or a
    # month that nothing hit is absent (a zero count is never written), so the keys of `events_p_by_fee` are the fee
    # keys that were seen, not every key of the hold map. An absent "200" shows no flat value on a judged day only when
    # that month's `events_p_fee_mixed` is 0: each event's prints then carry one class P key, so the first-match key is
    # every key of the event. With mixed events in the month, a "200" on a later print of such an event is not counted
    # here, the question stays open for those events and is reported to the owner (gate 275, Codex 1).
    # month, then fee key of the first-match print, then the owned judged events whose first-match print is of class P
    events_p_by_fee: dict[str, Counter[str]] = field(default_factory=dict)
    # month, then the owned judged events whose prints carry two or more distinct taker fee keys of class P
    events_p_fee_mixed: Counter[str] = field(default_factory=Counter)

    def as_dict(self) -> dict[str, Any]:
        """JSON-ready: every key a string, every count a Python int, keys sorted."""
        return {
            "market_scope": self.market_scope,
            "complete": bool(self.complete),
            "files_read": int(self.files_read),
            "rows_by_market": _sorted_flat(self.rows_by_market),
            "trade_rows_by_market": _sorted_flat(self.trade_rows_by_market),
            "rows_equal_accounts_by_month": _sorted_flat(self.rows_equal_accounts_by_month),
            "print_filter": self.print_filter.as_dict(),
            "rows_other_type": _sorted_nested(self.rows_other_type),
            "clock_missing_by_market": _sorted_nested(self.clock_missing_by_market),
            "clock_missing_by_maker_class": _sorted_nested(self.clock_missing_by_maker_class),
            "clock_missing_by_taker_class": _sorted_nested(self.clock_missing_by_taker_class),
            "x_after_hard_last": _sorted_nested(self.x_after_hard_last),
            "prints_kept": _sorted_flat(self.prints_kept),
            "events_mixed": {
                month: {kind: int(self.events_mixed[month][kind]) for kind in MIXED_KINDS}
                for month in sorted(self.events_mixed)
            },
            "events_p_by_fee": _sorted_nested(self.events_p_by_fee),
            "events_p_fee_mixed": _sorted_flat(self.events_p_fee_mixed),
        }


# ---------------------------------------------------------------- reading one day file


@dataclass(frozen=True, eq=False)
class _Context:
    """What the reading of one file needs and never changes."""

    config: SkeletonConfig
    types: Mapping[int, str]
    perp: np.ndarray
    day: dt.date
    label: str
    month: str


def _count_markets(target: Counter[str], market: np.ndarray, null: np.ndarray) -> None:
    present = market[~null]
    if len(present):
        values, counts = np.unique(present, return_counts=True)
        for value, count in zip(values.tolist(), counts.tolist(), strict=True):
            target[str(value)] += count
    _bump(target, "null", int(null.sum()))


def _count_values(target: Counter[str], values: np.ndarray, name: Callable[[int], str]) -> None:
    if len(values):
        uniq, counts = np.unique(values, return_counts=True)
        for value, count in zip(uniq.tolist(), counts.tolist(), strict=True):
            target[name(int(value))] += count


def _trade_mask(table: pa.Table, label: str) -> np.ndarray:
    with data.arrow_guard(label, "reading column trade_type"):
        equal = pc.equal(table.column("trade_type").combine_chunks(), data.TRADE_TYPE)
        return np.asarray(pc.fill_null(equal, False).to_numpy(zero_copy_only=False), dtype=bool)


def _type_label(value: Any) -> str:
    """A trade type as a key of a table: null `(null)`, a real value that reads like a reserved label in JSON quotes."""
    if value is None:
        return "(null)"
    text = str(value)
    return json.dumps(text) if text in checks.RESERVED_LABELS else text


def _count_types(target: Counter[str], column: pa.ChunkedArray, label: str) -> None:
    with data.arrow_guard(label, "counting trade types"):
        _bump(target, _type_label(None), int(column.null_count))
        for item in pc.value_counts(pc.drop_null(column)).to_pylist():
            _bump(target, _type_label(item["values"]), int(item["counts"]))


def _required_stop(ctx: _Context, id_null: np.ndarray, flag_null: np.ndarray, order_null: np.ndarray) -> None:
    """Rule 9 item 3: a null required field on a trade row of the scope stops the pass. The text holds the file label,
    the stage, the field and a count only."""
    wanted = [("id", id_null), ("is_maker_ask", flag_null)]
    if ctx.config.event_rule == "order":
        wanted.append(("taker order id", order_null))
    for name, mask in wanted:
        count = int(mask.sum())
        if count:
            raise DataError(
                f"{ctx.label}: required-field stop of the {ctx.config.market_scope} scope, {count} trade row(s) with a "
                f"null {name}, the read stops"
            )


def _codes(ids: np.ndarray, index: np.ndarray | None, label: str) -> np.ndarray:
    """The account codes (positions in the sorted index, int32), or -1 everywhere with no index. An id that is not in
    the index stops the pass with a count and no id."""
    if index is None:
        return np.full(len(ids), -1, dtype=np.int32)
    if len(index) == 0:
        found = np.zeros(len(ids), dtype=bool)
        position = np.zeros(len(ids), dtype=np.int64)
    else:
        position = np.searchsorted(index, ids)
        safe = np.minimum(position, len(index) - 1)
        found = (position < len(index)) & (index[safe] == ids)
    missing = int((~found).sum())
    if missing:
        raise DataError(
            f"{label}: {missing} print(s) hold an account id that is not in the account index, the pass stops"
        )
    return position.astype(np.int32)


def _fee_positions(keys: Sequence[str | None], index: np.ndarray, pairs: tuple[tuple[str, int], ...]) -> np.ndarray:
    """`taker_fee_p` of each row of a fee column given as its distinct value keys and, per row, the index of its key (-1
    for a null): the position of the row's key in `pairs` (the stored order of `SkeletonConfig.d_p_by_fee`), -1 when
    the key is null or not a key of the map. The position of each distinct key is found once."""
    position = {key: i for i, (key, _hold) in enumerate(pairs)}
    lookup = np.array([position.get(k, -1) if k is not None else -1 for k in keys] + [-1], dtype=np.int64)
    safe = np.where(index < 0, len(lookup) - 1, index)
    return lookup[safe].astype(PRINT_DTYPES["taker_fee_p"])


def _read_group(table: pa.Table, ctx: _Context, counts: SkeletonCounts, sink: dict[str, list[np.ndarray]]) -> None:
    """Steps 1 to 8 on one row group."""
    config, label, month = ctx.config, ctx.label, ctx.month
    if table.num_rows == 0:
        return
    market, market_null = data.int_column(table, "market_id", label)
    is_trade = _trade_mask(table, label)
    _count_markets(counts.rows_by_market, market, market_null)
    if ctx.day >= config.setup.span_first:
        _count_markets(counts.trade_rows_by_market, market[is_trade], market_null[is_trade])
    perp_row = ~market_null & np.isin(market, ctx.perp)
    if config.market_scope == "perp":
        scope, scope_market, scope_trade, in_scope, perp_only = table, market, is_trade, perp_row, True
    else:
        cut = ~market_null & ~perp_row
        with data.arrow_guard(label, "cutting the row group to the scope"):
            scope = table.filter(pa.array(cut))
        scope_market, scope_trade = market[cut], is_trade[cut]
        in_scope, perp_only = np.ones(scope.num_rows, dtype=bool), False
    if scope.num_rows == 0:
        return
    other = in_scope & ~scope_trade
    if other.any():
        with data.arrow_guard(label, "selecting the rows that are not trades"):
            other_types = scope.column("trade_type").filter(pa.array(other))
        _count_types(_nested(counts.rows_other_type, month), other_types, label)
    trade_rows, _ = data.filter_prints(scope, ctx.types, perp_only=perp_only, drop_equal_accounts=False, label=label)
    keep, found = data.filter_prints(scope, ctx.types, perp_only=perp_only, label=label)
    counts.print_filter.add(found)
    _bump(counts.rows_equal_accounts_by_month, month, found.rows_equal_accounts)
    if not trade_rows.any():
        return
    with data.arrow_guard(label, "selecting the trade rows"):
        t = scope.filter(pa.array(trade_rows))
    kept = keep[trade_rows]
    t_market = scope_market[trade_rows]
    block_ms, _ = data.int_column(t, data.BLOCK_TIME, label)
    ids, id_null = data.int_column(t, "id", label)
    is_ask, flag_null = data.bool_column(t, "is_maker_ask", label)
    ask_order, ask_order_null = data.int_column(t, "ask_id", label)
    bid_order, bid_order_null = data.int_column(t, "bid_id", label)
    taker_order, order_null = fields.taker_order(is_ask, ask_order, bid_order, ask_order_null, bid_order_null)
    _required_stop(ctx, id_null, flag_null, order_null)
    clock = checks.read_event_clock(t, config.columns.clock, config.setup.clock_unit, block_ms, label)
    classes: dict[str, np.ndarray] = {}
    taker_fee_p = np.zeros(0, dtype=PRINT_DTYPES["taker_fee_p"])
    for role, column in (("maker", config.columns.maker_fee), ("taker", config.columns.taker_fee)):
        with data.arrow_guard(label, f"reading the {role} fee column"):
            keys, index = checks.fee_keys(t.column(column))
        classes[role] = fields.fee_class_encoded(
            keys, index, role, config.setup.sets, clock.x_us, clock.missing, ctx.day, config.setup.span_first
        )
        if role == "taker":
            taker_fee_p = _fee_positions(keys, index, config.d_p_by_fee)
    missing = kept & clock.missing
    late = kept & ~clock.missing & (clock.x_us >= fields.NOTHING_FROM_US)
    remaining = kept & ~clock.missing & ~late
    if missing.any():
        _count_values(_nested(counts.clock_missing_by_market, month), t_market[missing], str)
        for role, target in (
            ("maker", counts.clock_missing_by_maker_class),
            ("taker", counts.clock_missing_by_taker_class),
        ):
            _count_values(_nested(target, month), classes[role][missing], lambda c: fields.CLASS_LABELS[c])
    if late.any():
        _count_values(_nested(counts.x_after_hard_last, month), t_market[late], str)
    far = remaining & (np.abs(np.floor_divide(clock.x_us, fields.MS_TO_US) - block_ms) > SLACK_MS)
    if far.any():
        raise DataError(
            f"{label}: window guard, {int(far.sum())} print(s) with an event clock more than six hours from the block "
            "time, the read stops"
        )
    _bump(counts.prints_kept, month, int(remaining.sum()))
    if not remaining.any():
        return
    market_kept = t_market[remaining]
    outside = (market_kept < INT32_MIN) | (market_kept > INT32_MAX)
    if outside.any():
        raise DataError(
            f"{label}: {int(outside.sum())} print(s) with a market id outside the int32 range, the read stops"
        )
    # Rule 6 of lock draft 25: a print is of class P exactly when its taker fee key has a hold. Both come from the same
    # sets, so this is a guard against a config and a sets file that disagree. MEMORY: the gather of
    # `classes["taker"][remaining]` (int64) and the two masks are a transient of about 12 x n (the MEMORY section).
    disagree = (classes["taker"][remaining] == fields.P) != (taker_fee_p[remaining] >= 0)
    if disagree.any():
        raise DataError(
            f"{label}: {int(disagree.sum())} print(s) whose taker fee class and taker fee hold disagree, the read stops"
        )
    ask_account, _ = data.int_column(t, "ask_account_id", label)
    bid_account, _ = data.int_column(t, "bid_account_id", label)
    maker_account, taker_account = fields.maker_taker(is_ask[remaining], ask_account[remaining], bid_account[remaining])
    n = int(remaining.sum())
    arrays = {
        "market": market_kept.astype(np.int32),
        "id": ids[remaining],
        "x": clock.x_us[remaining],
        "side": fields.side_sign(is_ask[remaining]),
        "maker_class": classes["maker"][remaining].astype(np.int8),
        "taker_class": classes["taker"][remaining].astype(np.int8),
        "maker_account": maker_account,
        "taker_account": taker_account,
        "maker_code": _codes(maker_account, config.account_index, label),
        "taker_code": _codes(taker_account, config.account_index, label),
        "taker_order": np.where(order_null, 0, taker_order)[remaining],
        "file_day": np.full(n, fields.day_number(ctx.day), dtype=np.int32),
        "block_ms": block_ms[remaining],
        "taker_fee_p": taker_fee_p[remaining],
    }
    for name, values in arrays.items():
        sink[name].append(values.astype(PRINT_DTYPES[name], copy=False))


def _read_file(
    archive_root: Path | str,
    types: Mapping[int, str],
    perp: np.ndarray,
    day: dt.date,
    config: SkeletonConfig,
    counts: SkeletonCounts,
) -> Prints:
    """One day file, once: every row group through steps 1 to 8, the prints of the file in the order read."""
    ctx = _Context(
        config=config,
        types=types,
        perp=perp,
        day=day,
        label=data.archive_day_name(day),
        month=checks.day_month(day),
    )
    sink: dict[str, list[np.ndarray]] = {name: [] for name in PRINT_DTYPES}
    for table in data.read_day(archive_root, day, read_columns(config.columns)):
        _read_group(table, ctx, counts, sink)
    counts.files_read += 1
    return Prints(
        **{
            name: np.concatenate(parts) if parts else np.zeros(0, dtype=PRINT_DTYPES[name])
            for name, parts in sink.items()
        }
    )


# ---------------------------------------------------------------- the window


def _week_monday(x_us: np.ndarray) -> np.ndarray:
    """The day number of the Monday of the UTC day of each clock (1970-01-01 was a Thursday)."""
    day = np.floor_divide(x_us, fields.US_PER_DAY)
    return day - np.mod(day + 3, 7)


def _judged(x_us: np.ndarray, day: dt.date, config: SkeletonConfig) -> np.ndarray:
    """Rule 2 item 2: the week of `x` is a judged week and the file of `day` is neither reference-only nor of an
    excluded month."""
    out = np.zeros(len(x_us), dtype=bool)
    span_first = config.setup.span_first
    last_sunday = spread.last_judged_sunday(lock.HARD_LAST)
    if day < span_first or day > last_sunday or checks.day_month(day) in config.excluded_months:
        return out
    weeks = _week_monday(x_us)
    for week in np.unique(weeks).tolist():
        monday = fields.EPOCH + dt.timedelta(days=int(week))
        if (
            monday >= span_first
            and monday + dt.timedelta(days=6) <= last_sunday
            and not spread.week_has_excluded_month(monday, config.excluded_months)
        ):
            out[weeks == week] = True
    return out


def _segments(market: np.ndarray) -> list[tuple[int, int, int]]:
    """The runs of equal market in an array that is sorted by market: (first, end, market)."""
    if len(market) == 0:
        return []
    starts = np.concatenate([[0], np.flatnonzero(market[1:] != market[:-1]) + 1])
    ends = np.append(starts[1:], len(market))
    return [(int(s), int(e), int(market[s])) for s, e in zip(starts.tolist(), ends.tolist(), strict=True)]


def _side_lookup(prints: Prints) -> dict[tuple[int, int], tuple[np.ndarray, np.ndarray]]:
    """For each (market, side) the x of its prints in `(x, id)` order and their window indices. The window is in
    `(market, x, id)` order and `lexsort` is stable, so a sort by (market, side) keeps `(x, id)` inside each group."""
    if len(prints) == 0:
        return {}
    order = np.lexsort((prints.side, prints.market))
    market, side = prints.market[order], prints.side[order]
    cuts = np.flatnonzero((market[1:] != market[:-1]) | (side[1:] != side[:-1])) + 1
    starts = np.concatenate([[0], cuts])
    ends = np.append(starts[1:], len(order))
    lookup: dict[tuple[int, int], tuple[np.ndarray, np.ndarray]] = {}
    for start, end in zip(starts.tolist(), ends.tolist(), strict=True):
        index = order[start:end]
        lookup[int(market[start]), int(side[start])] = (prints.x[index], index)
    return lookup


def _query_offset(
    lookup: Mapping[tuple[int, int], tuple[np.ndarray, np.ndarray]],
    segments: Sequence[tuple[int, int, int]],
    unit_x: np.ndarray,
    offset: int,
) -> Query:
    """Rule 4 item 1 at the clock `x + offset` of every unit: the last print by `(x, id)` with `x <= u` on each side,
    usable only with `x > u - STALE`."""
    count = len(unit_x)
    a_index = np.full(count, -1, dtype=np.int64)
    b_index = np.full(count, -1, dtype=np.int64)
    for first, end, market in segments:
        clock = unit_x[first:end] + offset
        for sign, target in ((1, a_index), (-1, b_index)):
            entry = lookup.get((market, sign))
            if entry is None:
                continue
            xs, index = entry
            position = np.searchsorted(xs, clock, side="right")
            has = position > 0
            last = np.where(has, position - 1, 0)
            fresh = has & (xs[last] > clock - lock.STALE_US)
            target[first:end] = np.where(fresh, index[last], -1)
    return Query(defined=(a_index >= 0) & (b_index >= 0), a_index=a_index, b_index=b_index)


def _queries(
    lookup: Mapping[tuple[int, int], tuple[np.ndarray, np.ndarray]],
    unit_market: np.ndarray,
    unit_x: np.ndarray,
    offsets: Sequence[int],
) -> dict[int, Query]:
    segments = _segments(unit_market)
    return {offset: _query_offset(lookup, segments, unit_x, offset) for offset in sorted(set(offsets))}


def _unit_arrays(prints: Prints, index: np.ndarray, day: dt.date, config: SkeletonConfig) -> dict[str, np.ndarray]:
    x = prints.x[index]
    return {
        "print_index": index.astype(np.int64),
        "market": prints.market[index],
        "x": x,
        "side": prints.side[index],
        "file_day": prints.file_day[index],
        "minute": np.floor_divide(x, lock.MINUTE_US),
        "week": _week_monday(x).astype(np.int32),
        "judged": _judged(x, day, config),
    }


def _taker_events(
    prints: Prints, centre: int, rule: str, counts: SkeletonCounts, month: str
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """The taker events of the centre file: (window index of the smallest-id print of each, in `(market, x, id)` order
    of that print, the flat members, the offsets into it, and per event whether its prints carry two or more distinct
    taker fee keys of class `P`). Events whose smallest-id print lies in another file belong to that file's window and
    are left out. The mixed events of the file are added to `counts`."""
    empty = np.zeros(0, dtype=np.int64)
    no_flags = np.zeros(0, dtype=bool)
    n = len(prints)
    if n == 0:
        return empty, empty, np.zeros(1, dtype=np.int64), no_flags
    third = prints.taker_order if rule == "order" else prints.side.astype(np.int64)
    order = np.lexsort((prints.id, third, prints.taker_account, prints.x, prints.market))
    market, x, taker, key = prints.market[order], prints.x[order], prints.taker_account[order], third[order]
    new = np.ones(n, dtype=bool)
    new[1:] = (market[1:] != market[:-1]) | (x[1:] != x[:-1]) | (taker[1:] != taker[:-1]) | (key[1:] != key[:-1])
    starts = np.flatnonzero(new)
    ends = np.append(starts[1:], n)
    first = order[starts]
    owned = prints.file_day[first] == centre
    side, klass = prints.side[order], prints.taker_class[order]
    side_mixed = (np.minimum.reduceat(side, starts) != np.maximum.reduceat(side, starts))[owned]
    class_mixed = (np.minimum.reduceat(klass, starts) != np.maximum.reduceat(klass, starts))[owned]
    for kind, hit in (
        ("both", side_mixed & class_mixed),
        ("side", side_mixed & ~class_mixed),
        ("class", class_mixed & ~side_mixed),
    ):
        if hit.any():
            _bump(_nested(counts.events_mixed, month), kind, int(hit.sum()))
    if not owned.any():
        return empty, empty, np.zeros(1, dtype=np.int64), no_flags
    # Rule 6 of lock draft 25: two or more distinct non-negative `taker_fee_p` values among the prints of an event. The
    # smallest of the non-negative values is taken with the absent ones lifted to the largest int8.
    fee = prints.taker_fee_p[order]
    fee_high = np.maximum.reduceat(fee, starts)
    fee_low = np.minimum.reduceat(np.where(fee >= 0, fee, np.int8(np.iinfo(np.int8).max)), starts)
    fee_mixed = ((fee_high >= 0) & (fee_low != fee_high))[owned]
    first_owned, starts_owned, ends_owned = first[owned], starts[owned], ends[owned]
    by_first = np.argsort(first_owned, kind="stable")
    rep = first_owned[by_first]
    lengths = (ends_owned - starts_owned)[by_first]
    offsets = np.concatenate([[0], np.cumsum(lengths)]).astype(np.int64)
    source = np.repeat(starts_owned[by_first] - offsets[:-1], lengths) + np.arange(int(offsets[-1]))
    return rep.astype(np.int64), order[source].astype(np.int64), offsets, fee_mixed[by_first]


def _count_p_events(
    counts: SkeletonCounts,
    month: str,
    config: SkeletonConfig,
    taker_class: np.ndarray,
    fee_p: np.ndarray,
    judged: np.ndarray,
    fee_mixed: np.ndarray,
) -> None:
    """Rule 6 of lock draft 25: the owned judged events of class `P` by the fee key of their first-match print, and the
    owned judged events whose prints carry two or more distinct taker fee keys of class `P`. Both go to `counts` under
    the month of the centre file (the population is the CHOICE on `SkeletonCounts.events_p_by_fee`)."""
    is_p = judged & (taker_class == fields.P)
    if is_p.any():
        positions, per_position = np.unique(fee_p[is_p], return_counts=True)
        target = _nested(counts.events_p_by_fee, month)
        for position, count in zip(positions.tolist(), per_position.tolist(), strict=True):
            target[config.d_p_by_fee[position][0]] += count
    _bump(counts.events_p_fee_mixed, month, int((judged & fee_mixed).sum()))


def _build_window(
    day: dt.date, last: bool, files: Sequence[Prints], config: SkeletonConfig, counts: SkeletonCounts
) -> Window:
    label = data.archive_day_name(day)
    month = checks.day_month(day)
    centre = fields.day_number(day)
    market = np.concatenate([f.market for f in files])
    ids = np.concatenate([f.id for f in files])
    x = np.concatenate([f.x for f in files])
    by_id = np.lexsort((ids, market))
    repeated = int(((market[by_id][1:] == market[by_id][:-1]) & (ids[by_id][1:] == ids[by_id][:-1])).sum())
    del by_id
    if repeated:
        raise DataError(
            f"{label}: duplicate stop, {repeated} print(s) share a market id and an id with another print of the "
            "window, the read stops"
        )
    order = np.lexsort((ids, x, market))
    del market, ids, x
    # CHOICE: `prints` is a sorted full copy of the files of the window (68 x P bytes) and not a set of index arrays
    # into the cache. The brief asked for index arrays "where you can", but every array would have to be gathered
    # through an index at each use (the lookups, the units and the members all address one array in `(market, x, id)`
    # order), the order of the window differs from the read order of every file, and a later part joins prices to a
    # window by position in one array and by `(market, id)`. The cost is the 68 x P bytes of the copy, which the
    # MEMORY section counts.
    prints = Prints(
        **{
            name: np.concatenate([getattr(f, name) for f in files])[order].astype(dtype, copy=False)
            for name, dtype in PRINT_DTYPES.items()
        }
    )
    del order
    lookup = _side_lookup(prints)
    # leg M: every print of the centre file
    index = np.flatnonzero(prints.file_day == centre)
    base = _unit_arrays(prints, index, day, config)
    m_offsets = (lock.H_US, -config.d_z_us, *config.extra_m_offsets_us)
    m_units = MUnits(
        **base,
        cls=prints.maker_class[index],
        counter_cls=prints.taker_class[index],
        code=prints.maker_code[index],
        queries=_queries(lookup, base["market"], base["x"], m_offsets),
    )
    # leg T: the taker events of the centre file
    rep, members, member_offsets, fee_mixed = _taker_events(prints, centre, config.event_rule, counts, month)
    t_base = _unit_arrays(prints, rep, day, config)
    # rule 6 of lock draft 25: leg T asks for the reference at `-d_z`, at the minus of every distinct premium hold, and
    # at the extras (the query of an event at its own hold is one of these offsets)
    t_offsets = (-config.d_z_us, *sorted({-hold for _key, hold in config.d_p_by_fee}), *config.extra_t_offsets_us)
    fee_p = prints.taker_fee_p[rep]
    # MEMORY: this expression is a transient of about 10 x E, below the stated peak (the MEMORY section).
    hold_p = np.where(fee_p >= 0, p_holds_us(config)[np.maximum(fee_p, 0)], 0).astype(T_HOLD_P_DTYPE)
    _count_p_events(counts, month, config, prints.taker_class[rep], fee_p, t_base["judged"], fee_mixed)
    t_units = TUnits(
        **t_base,
        cls=prints.taker_class[rep],
        code=prints.taker_code[rep],
        fee_p=fee_p,
        hold_p=hold_p,
        members=members,
        member_offsets=member_offsets,
        queries=_queries(lookup, t_base["market"], t_base["x"], t_offsets),
    )
    if last:
        units_settled = prints_settled = data.INT64_MAX
    else:
        units_settled = (centre + 1) * fields.US_PER_DAY - lock.CLOCK_SLACK_US
        prints_settled = (centre + 2) * fields.US_PER_DAY - lock.CLOCK_SLACK_US
    return Window(
        centre=day,
        units_settled_us=units_settled,
        prints_settled_us=prints_settled,
        prints=prints,
        m_units=m_units,
        t_units=t_units,
    )


def _check_days(days: Sequence[dt.date], span_first: dt.date) -> list[dt.date]:
    """Distinct consecutive dates in order, the first on or after the day before `span_first`, the last on or before
    `lock.HARD_LAST`, else a DayListError (no date in its text)."""
    listed = list(days)
    if not listed:
        raise DayListError("the day list is empty")
    # a `dt.datetime` is a subclass of `dt.date` and would carry a time of day, so only a plain date is accepted
    if any(type(day) is not dt.date for day in listed):
        raise DayListError("the day list holds a value that is not a date")
    for earlier, later in zip(listed, listed[1:], strict=False):
        if later != earlier + dt.timedelta(days=1):
            raise DayListError("the days are not distinct consecutive dates in date order")
    if listed[0] < span_first - dt.timedelta(days=1):
        raise DayListError("the day list starts before the day before span_first")
    if listed[-1] > lock.HARD_LAST:
        raise DayListError("the day list ends after the last day of the study")
    return listed


def walk(
    archive_root: Path | str,
    types: Mapping[int, str],
    days: Sequence[dt.date],
    config: SkeletonConfig,
    visit: Callable[[Window], None],
) -> SkeletonCounts:
    """Run one pass: read every file of `days` once, in date order, and call `visit(window)` once per day, in order.
    Returns the pass's counts, `complete` being true when `days` is exactly `study_days(span_first)`."""
    span_first = config.setup.span_first
    listed = _check_days(days, span_first)
    counts = SkeletonCounts(market_scope=config.market_scope)
    counts.complete = listed == study_days(span_first)
    perp = np.array(sorted(i for i, kind in types.items() if kind == data.PERP), dtype=np.int64)
    cache: dict[int, Prints] = {}
    for position, day in enumerate(listed):
        needed = [j for j in (position - 1, position, position + 1) if 0 <= j < len(listed)]
        for stale in [j for j in cache if j not in needed]:
            del cache[stale]
        for j in needed:
            if j not in cache:
                cache[j] = _read_file(archive_root, types, perp, listed[j], config, counts)
        # the window is not bound to a name: once `visit` returns, nothing here keeps it, so the next read and build
        # do not hold the previous window
        visit(_build_window(day, position == len(listed) - 1, [cache[j] for j in needed], config, counts))
    return counts


def collect_accounts(
    archive_root: Path | str, types: Mapping[int, str], days: Sequence[dt.date], config: SkeletonConfig
) -> np.ndarray:
    """The sorted distinct maker and taker account ids of every print of the scope `"perp"`, as an int64 array held in
    memory only. A config of another scope is refused, and an `account_index` on the config is ignored."""
    if config.market_scope != "perp":
        raise ValueError("market_scope must be perp to collect the accounts")
    plain = dataclasses.replace(config, account_index=None)
    found = np.zeros(0, dtype=np.int64)

    def visit(window: Window) -> None:
        nonlocal found
        mine = window.prints.file_day == fields.day_number(window.centre)
        ids = np.concatenate([window.prints.maker_account[mine], window.prints.taker_account[mine]])
        found = np.union1d(found, ids)

    walk(archive_root, types, days, plain, visit)
    return found.astype(np.int64)


# ---------------------------------------------------------------- the memory formula


def window_bytes(window: Window) -> int:
    """The bytes of the arrays that a window holds, by the formula of the module docstring (not by a sum of `nbytes`):
    `68 x P + n x (44 + 17 x K_m) + E x (56 + 17 x K_t) + 8 x M + 8`, the last 8 being the final entry of
    `member_offsets`."""
    prints = len(window.prints)
    n, events = len(window.m_units), len(window.t_units)
    members = len(window.t_units.members)
    return (
        BYTES_PER_PRINT * prints
        + n * (BYTES_PER_M_UNIT + BYTES_PER_QUERY * len(window.m_units.queries))
        + events * (BYTES_PER_T_UNIT + BYTES_PER_OFFSET + BYTES_PER_QUERY * len(window.t_units.queries))
        + BYTES_PER_OFFSET
        + BYTES_PER_MEMBER * members
    )
