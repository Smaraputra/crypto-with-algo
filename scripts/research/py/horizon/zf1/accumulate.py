"""The judged accumulator of horizon-zf1 (lock draft 12, rules 2 item 6, 4 to 7 and 9, Part A1b): one pass over the
skeleton's windows that gives, with no price, the per (market, week) tally of the density record (Part A2) and, when a
price source is given, the judged `estimate.Sums` of the two legs (Part B), the clipped counts and the jump count.

This module reads no file and opens no path. Every print, unit and reference query reaches it through `skeleton.walk`,
every price through the `PriceSource` argument, which is Part D1's `prices.py` in a run and Part C's generator in the
dry run. It computes no view of rule 10, no histogram, no USD weight, no estimate and no verdict (Part A1c and later).

IMPORTS: the standard library, numpy and, of the package, `fields`, `lock`, `skeleton` and `estimate`. No pyarrow, no
pandas, no scipy and none of `data`, `checks`, `spread` and `prices`. The error class is `skeleton.DataError`, which is
the class of `data.DataError`. No number of the text is defined here: `H_US`, `CLIP`, `MINUTE_US` and `JUMP_FACTOR` come
from `lock`, the holds from the `SkeletonConfig`, the classes from `fields`. Only 0, 1, 2 and 0.5 appear as literals (a
test reads this file's syntax tree). The string literals of the price columns appear nowhere: the price field of a
`FilePrices` is named `value`.

THE TWO PASSES. `run_pass(archive_root, types, days, config, *, eligible=None, source=None)` calls `skeleton.walk` once
and does all its work inside `visit` and after the walk.
- `source=None`: the RETURN-FREE pass. The tally only. `sums`, `clipped`, `outside_eligible` and `jumps` of the result
  are None, no price is asked for, and `eligible` must be None. Its `config.market_scope` may be `"other"` (check C5's
  clause (a) in Part A2, the tally of the other markets with the same coverage definition).
- `source` given: the PRICED pass, the tally and the judged sums, jumps and clipped counts. `eligible` must be given and
  the scope must be `"perp"`.

JUDGED UNITS AND THEIR OFFSET. Only a unit with `judged` true enters a count. Its judged offset: leg M `+lock.H_US`
(rule 5), leg T `-config.d_z_us` for class `Z` and `-config.d_p_us` for class `P` (rule 6). The reference is defined
when `queries[offset].defined` is true. A unit of a class other than `Z` and `P` enters the coverage counts and
`units_by_class` only.

THE TALLY (per leg and per (market, week), return-free): coverage (leg M, every class: `judged_prints`, and `covered`
when the reference is defined at both `+H` and `-d_z_us`), the defined and undefined units of class `Z` (slot a) and `P`
(slot b), the judged units of every class of `fields.CLASS_LABELS`, the usable cells and `W`, the sum of their weights.

THE CELLS (rule 7 item 1): one market and one minute, the units of class `Z` or `P` with a defined reference. A cell is
usable with at least one unit of each class. Its weight is `estimate.cell_values(...)[1]` on the counts, and the return-
free pass gives `sum_z` and `sum_p` of 0.0, so `w` depends on the counts alone and both passes give the same bits.

FLUSH. A cell can hold units of two windows (a file D+1 holds clocks up to `lock.CLOCK_SLACK_US` before its midnight).
The cell of minute `m` is FINAL after the window whose `units_settled_us` is at least `(m + 1) x lock.MINUTE_US`: no
later window holds a unit of it. After each `visit` the final cells are flushed in `(week, market, minute)` order and
the rest stay pending, after the walk all that remain are flushed. Within a cell each class's sum is taken over its
units in ascending `(x, id)` of the unit's print (for leg T the event's smallest-id print), whatever window they came
from.

THE PRICE JOIN (priced pass). `source(day)` is asked once per day of the day list, at the first window that holds that
file (the window of the day before, and the first day's own window), and its `FilePrices` is kept while a window still
holds its prints (at most three days). On each `FilePrices`, before any join, the pass stops on a repeated `(market,
id)` pair, a null value, and a value that is not finite or is at or below zero. Then every print of the window is
matched with the row of its own file by `(market, id)`, and a print with no row stops the pass. The text of a stop
names the stage, the field and a count, never a value. The values of a unit, `mid = (value[a] + value[b]) / 2` in
float64 with `a` and `b` the window indices of the unit's query: leg M `m_j = -s_j x bps(mid, value_j)`, leg T
`g_e = s_e x bps(value_e, mid)`, both clipped to `[-CLIP, CLIP]` by `clip_values`, a value above `CLIP` in absolute
value being counted as clipped.

# CHOICE: the null and value stops apply rule 9 item 3 to the rows the source returns. For Part D1's source those are
the prints of rule 2 item 5's definition (the population of A1a's required-field stop), dropped ones included, and for
Part C's source the prints after the drops. The duplicate `(market, id)` check on a `FilePrices` is a stop the text does
not name. It covers every row returned, so it is wider than A1a's window duplicate stop, which sees the prints after the
drops. Carried to the next lock errata draft by the lead.

THE SUMS (Part B's input), one per leg, one row per (week, market) in `eligible` that has any judged unit of class `Z`
or `P` of the leg, defined or not, rows in `(week, market)` order. `cells` and `sum_w` are the tally's values of the
row, `sum_wd` the sum of `w x d` over its usable cells, `s_star` the eligible value, `sum_clip_a` and `sum_clip_b` the
sums of the clipped values of the defined units of the class. A row with no usable cell holds exactly 0.0 in `sum_wd`
and `sum_w`. Judged `Z` or `P` units of a market-week that is not in `eligible` enter no `Sums` row and no clipped
count, and are counted per leg in `outside_eligible`. The tally keeps them: it knows no eligibility.

THE JUMPS (rule 9 item 2), over EVERY print of the pass: two consecutive prints of a market, in `(x, id)` order, whose
values differ by more than `lock.JUMP_FACTOR` (larger over smaller) are a jump. A print is settled at the first window
whose `prints_settled_us` is above its `x`, so at each window the prints with `x` in `[previous prints_settled_us, this
prints_settled_us)` are taken in the window's `(market, x, id)` order, and each market's first one is compared with that
market's last settled print of the earlier windows. The units a jump touches stay in, clipped. The result is the count
and the sorted list of `(market, day, count)`, in memory only, never a price.

# CHOICE: the sums of a row are added as partial sums. At each flush, the cells of the flush are summed per row from
zero with `numpy.bincount` in `(week, market, minute)` order, and that partial sum is added to the row's running total
in flush order. A pass is a function of its day list and its inputs, so two passes give byte-equal arrays (the brief
asks for the running total to be added cell by cell in the flush order, which this does not do to the last bit). So
`w_sum` and `sum_wd` bits depend on where the windows and flushes fall: Part A2's density W and the run's W are equal
only when both passes use the same day list (the complete list does).

MEMORY (bytes, an estimate traced from the code, not a measurement, ON TOP of the skeleton's peak, which it adds to
while `visit` runs). Let `Q` be the pending units of both legs at the start of a window, `U` the judged units of class
`Z` or `P` with a defined reference in the centre file, `n` the judged units, `P` the prints of the window, `R` the rows
of the cached files.
- a pending unit holds 49 bytes (week 8, market 8, minute 8, slot 1, x 8, id 8, value 8), so the standing cost is
  `49 x Q` (`Q` is the units of the last six hours of a day and a little more, roughly a quarter of a file).
- per leg, at a visit: the counting arrays of the judged units, about `70 x n` (index, class, market, week, row index,
  the lexsort of the row index and the masks), and the pending arrays of the window, `49 x U`. The flush holds the
  concatenated pending (`49 x (Q + U)`), its split into final and kept (another `49 x (Q + U)`), the lexsort order and
  the sorted copies (`8 x F + 33 x F`, `F` the final units) and the group arrays, so at most `139 x (Q + U)`. The two
  legs run one after the other, so the larger leg counts.
- the priced pass adds the joined values (`8 x P`), the cached `FilePrices` of at most three days (`24 x R`: market, id
  and value of the rows sorted by `(market, id)`; the source's own arrays are alive while a file is prepared, 34 bytes
  a row and a further 42 for the sort), the per-unit arrays of the values (`mid`, own value, side, raw, clipped,
  indices, about `90 x U`) and the jump step (about `60 x P`).
- the rows are small (at most markets x weeks, each a few hundred bytes).
The lead compares this with the peak that Part A2's first server pass measures.
"""

from __future__ import annotations

import datetime as dt
import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import numpy as np

from horizon.zf1 import estimate, fields, lock, skeleton

DataError = skeleton.DataError

# the two class slots of `estimate.Sums`: a = class Z, b = class P
SLOT_Z = 0
SLOT_P = 1
SLOT_CLASSES = (fields.Z, fields.P)
FILE_PRICE_DTYPES = {
    "market": np.dtype(np.int64),
    "id": np.dtype(np.int64),
    "value": np.dtype(np.float64),
    "value_null": np.dtype(np.bool_),
    "amount": np.dtype(np.float64),
    "amount_null": np.dtype(np.bool_),
}
PENDING_DTYPES = {
    "week": np.dtype(np.int64),
    "market": np.dtype(np.int64),
    "minute": np.dtype(np.int64),
    "slot": np.dtype(np.int8),
    "x": np.dtype(np.int64),
    "id": np.dtype(np.int64),
    "value": np.dtype(np.float64),
}
BYTES_PER_PENDING = sum(d.itemsize for d in PENDING_DTYPES.values())
N_CLASSES = len(fields.CLASS_LABELS)


# ---------------------------------------------------------------- the inputs


@dataclass(frozen=True, eq=False)
class FilePrices:
    """The prices of ONE day file as parallel one-dimensional arrays. `value` is the raw integer price of rule 3 item 4
    as a float, `amount` the `usdc_amount`, carried for Part A1c and not used here. The constructor checks the shape and
    the dtype of every array and not a value (the join does, so that the stop is in one place)."""

    market: np.ndarray
    id: np.ndarray
    value: np.ndarray
    value_null: np.ndarray
    amount: np.ndarray
    amount_null: np.ndarray

    def __post_init__(self) -> None:
        for name, dtype in FILE_PRICE_DTYPES.items():
            array = getattr(self, name)
            if not isinstance(array, np.ndarray) or array.dtype != dtype or array.ndim != 1:
                raise ValueError(f"FilePrices.{name} must be a one-dimensional array of its declared type")
        for name in FILE_PRICE_DTYPES:
            if getattr(self, name).shape != self.market.shape:
                raise ValueError(f"FilePrices.{name} differs in length from FilePrices.market")

    def __len__(self) -> int:
        return len(self.market)


class PriceSource(Protocol):
    """What the priced pass asks for the prices of a day file. Part D1's source returns EXACTLY the rows of the file
    with `trade_type == "trade"` and a market id that is perp by the `types` mapping the pass is given (the prints of
    rule 2 item 5's definition), and stops on a null `id` among them (the skeleton stops first in a pass). Part C's
    returns exactly the rows `walk` keeps (the prints after the drops)."""

    def __call__(self, day: dt.date) -> FilePrices: ...


# ---------------------------------------------------------------- the results


@dataclass(frozen=True, eq=False)
class LegTally:
    """The return-free counts of one leg, aligned to the rows of the `Tally`. `units_by_class` has one column per label
    of `fields.CLASS_LABELS`, in that order."""

    n_def_a: np.ndarray
    n_def_b: np.ndarray
    n_undef_a: np.ndarray
    n_undef_b: np.ndarray
    cells: np.ndarray
    units_by_class: np.ndarray
    w_sum: np.ndarray


@dataclass(frozen=True, eq=False)
class Tally:
    """One row per (market, week) with any judged unit of either leg, in `(week, market)` order. `judged_prints` and
    `covered` are leg M's coverage counts (rule 2 item 6 (a)). A row in which a leg has no unit holds zeros for it."""

    week: np.ndarray
    market: np.ndarray
    judged_prints: np.ndarray
    covered: np.ndarray
    market_scope: str
    legs: Mapping[str, LegTally]


@dataclass(frozen=True)
class JumpRecord:
    """The jumps of rule 9 item 2: their count and `(market id, ISO date of the later print, count)`, sorted."""

    count: int
    by_market_day: tuple[tuple[int, str, int], ...]


@dataclass(frozen=True, eq=False)
class PassResult:
    """What a pass gives. `sums` is None in the return-free pass, else `{"M": Sums, "T": Sums}`. `clipped` holds the
    four pairs `(leg, class label)`, zeros included. `outside_eligible` is `{leg: count}`."""

    tally: Tally
    sums: Mapping[str, estimate.Sums] | None
    clipped: Mapping[tuple[str, str], int] | None
    outside_eligible: Mapping[str, int] | None
    jumps: JumpRecord | None
    skeleton_counts: skeleton.SkeletonCounts
    complete: bool


# ---------------------------------------------------------------- pure helpers


def clip_values(raw: np.ndarray) -> tuple[np.ndarray, int]:
    """Rules 5 and 6: the values clipped to `[-CLIP, CLIP]` and the number that were above `CLIP` in absolute value. A
    value of exactly `CLIP` is not clipped and not counted."""
    values = np.asarray(raw, dtype=np.float64)
    return np.clip(values, -lock.CLIP, lock.CLIP), int((np.abs(values) > lock.CLIP).sum())


def _row_index(week: np.ndarray, market: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The distinct (week, market) pairs in `(week, market)` order and, per input entry, the index of its pair."""
    order = np.lexsort((market, week))
    sorted_week, sorted_market = week[order], market[order]
    new = np.ones(len(order), dtype=bool)
    new[1:] = (sorted_week[1:] != sorted_week[:-1]) | (sorted_market[1:] != sorted_market[:-1])
    inverse = np.empty(len(order), dtype=np.int64)
    inverse[order] = np.cumsum(new) - 1
    return sorted_week[new], sorted_market[new], inverse


def _is_int(value: object) -> bool:
    return isinstance(value, int | np.integer) and not isinstance(value, bool)


def _check_eligible(eligible: Mapping[tuple[int, int], float]) -> dict[tuple[int, int], float]:
    """The list of eligible market-weeks of rule 2 item 6 as `{(market, week): S*_kv}`. Every value is finite and above
    zero and every week is the day number of a Monday, else a ValueError whose text holds no value."""
    checked: dict[tuple[int, int], float] = {}
    for key, value in eligible.items():
        if not (isinstance(key, tuple) and len(key) == 2 and all(_is_int(k) for k in key)):
            raise ValueError("eligible must map (market id, week) pairs of integers to values")
        market, week = int(key[0]), int(key[1])
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError("eligible holds a value that is not a number") from None
        if not math.isfinite(number) or not number > 0:
            raise ValueError("eligible holds a value that is not finite and above zero")
        try:
            monday = fields.EPOCH + dt.timedelta(days=week)
        except OverflowError:
            raise ValueError("eligible holds a week that is not the day number of a Monday") from None
        if monday.weekday() != 0:
            raise ValueError("eligible holds a week that is not the day number of a Monday")
        checked[(market, week)] = number
    return checked


def _check_arguments(
    config: skeleton.SkeletonConfig,
    eligible: Mapping[tuple[int, int], float] | None,
    source: PriceSource | None,
) -> dict[tuple[int, int], float] | None:
    if source is None:
        if eligible is not None:
            raise ValueError("eligible needs a price source: the return-free pass takes none")
        return None
    if eligible is None:
        raise ValueError("a priced pass needs the list of eligible market-weeks")
    if config.market_scope != "perp":
        raise ValueError("a priced pass needs market_scope perp")
    return _check_eligible(eligible)


# ---------------------------------------------------------------- the price join


@dataclass(frozen=True, eq=False)
class _SortedPrices:
    """The rows of one `FilePrices` sorted by `(market, id)`, with the amounts dropped (Part A1c brings them back)."""

    market: np.ndarray
    id: np.ndarray
    value: np.ndarray


def _prepare(day: dt.date, prices: FilePrices) -> _SortedPrices:
    """The stops on one file's rows (rule 9 item 3), before any join: the text names the stage, field and a count."""
    label = f"price source of {day.isoformat()}"
    order = np.lexsort((prices.id, prices.market))
    market, ids, value = prices.market[order], prices.id[order], prices.value[order]
    repeated = int(((market[1:] == market[:-1]) & (ids[1:] == ids[:-1])).sum())
    if repeated:
        raise DataError(
            f"{label}: price join stop, {repeated} row(s) repeat the market id and id of another row, the pass stops"
        )
    nulls = int(prices.value_null.sum())
    if nulls:
        raise DataError(f"{label}: price join stop, {nulls} row(s) with a null value, the pass stops")
    bad = int((~(np.isfinite(prices.value) & (prices.value > 0))).sum())
    if bad:
        raise DataError(
            f"{label}: price join stop, {bad} row(s) with a value that is not finite or is at or below zero, "
            "the pass stops"
        )
    return _SortedPrices(market=market, id=ids, value=value)


def _runs(market: np.ndarray) -> list[tuple[int, int]]:
    """The runs of equal market of an array sorted by market, as (first, end)."""
    if len(market) == 0:
        return []
    starts = np.flatnonzero(np.concatenate([[True], market[1:] != market[:-1]]))
    ends = np.append(starts[1:], len(market))
    return list(zip(starts.tolist(), ends.tolist(), strict=True))


def _join(prints: skeleton.Prints, files: Mapping[int, _SortedPrices]) -> np.ndarray:
    """The value of every print of a window, aligned to `prints`: each print is matched with the row of its own file
    (`file_day`) by `(market, id)`. A print with no row stops the pass."""
    joined = np.zeros(len(prints), dtype=np.float64)
    missing = 0
    for day_number, rows in files.items():
        own = np.flatnonzero(prints.file_day == day_number)
        if len(own) == 0:
            continue
        own_market, own_id = prints.market[own], prints.id[own]
        for first, end in _runs(own_market):
            low = int(np.searchsorted(rows.market, own_market[first], side="left"))
            high = int(np.searchsorted(rows.market, own_market[first], side="right"))
            ids = rows.id[low:high]
            wanted = own_id[first:end]
            if len(ids) == 0:
                missing += end - first
                continue
            position = np.searchsorted(ids, wanted)
            safe = np.minimum(position, len(ids) - 1)
            found = (position < len(ids)) & (ids[safe] == wanted)
            missing += int((~found).sum())
            joined[own[first:end][found]] = rows.value[low:high][position[found]]
    if missing:
        raise DataError(
            f"price join stop, {missing} print(s) with no row in the price source of their file, the pass stops"
        )
    return joined


# ---------------------------------------------------------------- the running state


@dataclass(eq=False)
class _Row:
    """The running counts and sums of one (week, market) of one leg."""

    judged: int = 0
    covered: int = 0
    n_def_a: int = 0
    n_def_b: int = 0
    n_undef_a: int = 0
    n_undef_b: int = 0
    by_class: np.ndarray = field(default_factory=lambda: np.zeros(N_CLASSES, dtype=np.int64))
    cells: int = 0
    w_sum: float = 0.0
    sum_wd: float = 0.0
    sum_clip_a: float = 0.0
    sum_clip_b: float = 0.0


class _Leg:
    """One leg's rows, its pending units (the units whose cell is not final yet) and its counters."""

    def __init__(self) -> None:
        self.rows: dict[tuple[int, int], _Row] = {}
        self.pending = {name: np.zeros(0, dtype=dtype) for name, dtype in PENDING_DTYPES.items()}
        self.outside = 0
        self.clipped = {SLOT_Z: 0, SLOT_P: 0}

    def row(self, week: int, market: int) -> _Row:
        key = (week, market)
        found = self.rows.get(key)
        if found is None:
            found = self.rows[key] = _Row()
        return found

    def add_pending(self, parts: Sequence[Mapping[str, np.ndarray]]) -> None:
        for name in PENDING_DTYPES:
            self.pending[name] = np.concatenate([self.pending[name], *(part[name] for part in parts)])

    def flush(self, final_below: int) -> None:
        """Flush the cells whose minute is below `final_below`, keep the other units pending."""
        pending = self.pending
        final = pending["minute"] < final_below
        if not final.any():
            return
        batch = {name: array[final] for name, array in pending.items()}
        self.pending = {name: array[~final] for name, array in pending.items()}
        self._flush_cells(batch)

    def _flush_cells(self, batch: Mapping[str, np.ndarray]) -> None:
        # CHOICE: the units are sorted by (week, market, minute, class slot, x, id) with one lexsort, so each class's
        # sum in a cell is taken by `numpy.add.reduceat` over its units in ascending (x, id) whatever window they came
        # from, and the cells come out in (week, market, minute) order.
        order = np.lexsort((batch["id"], batch["x"], batch["slot"], batch["minute"], batch["market"], batch["week"]))
        week, market, minute = batch["week"][order], batch["market"][order], batch["minute"][order]
        slot, value = batch["slot"][order], batch["value"][order]
        count = len(order)
        new_group = np.ones(count, dtype=bool)
        new_group[1:] = (
            (week[1:] != week[:-1])
            | (market[1:] != market[:-1])
            | (minute[1:] != minute[:-1])
            | (slot[1:] != slot[:-1])
        )
        starts = np.flatnonzero(new_group)
        size = np.diff(np.append(starts, count))
        total = np.add.reduceat(value, starts)
        g_week, g_market, g_minute, g_slot = week[starts], market[starts], minute[starts], slot[starts]
        new_cell = np.ones(len(starts), dtype=bool)
        new_cell[1:] = (g_week[1:] != g_week[:-1]) | (g_market[1:] != g_market[:-1]) | (g_minute[1:] != g_minute[:-1])
        cell_of = np.cumsum(new_cell) - 1
        n_cells = int(cell_of[-1]) + 1
        cell_starts = np.flatnonzero(new_cell)
        c_week, c_market = g_week[cell_starts], g_market[cell_starts]
        is_z, is_p = g_slot == SLOT_Z, g_slot == SLOT_P
        n_z = np.zeros(n_cells, dtype=np.int64)
        n_p = np.zeros(n_cells, dtype=np.int64)
        sum_z = np.zeros(n_cells, dtype=np.float64)
        sum_p = np.zeros(n_cells, dtype=np.float64)
        n_z[cell_of[is_z]], sum_z[cell_of[is_z]] = size[is_z], total[is_z]
        n_p[cell_of[is_p]], sum_p[cell_of[is_p]] = size[is_p], total[is_p]
        usable = (n_z >= 1) & (n_p >= 1)
        d, w = estimate.cell_values(n_z[usable], sum_z[usable], n_p[usable], sum_p[usable])
        new_row = np.ones(n_cells, dtype=bool)
        new_row[1:] = (c_week[1:] != c_week[:-1]) | (c_market[1:] != c_market[:-1])
        row_of = np.cumsum(new_row) - 1
        n_rows = int(row_of[-1]) + 1
        used = row_of[usable]
        cells = np.bincount(used, minlength=n_rows)
        w_sum = np.bincount(used, weights=w, minlength=n_rows)
        wd_sum = np.bincount(used, weights=w * d, minlength=n_rows)
        clip_a = np.bincount(row_of, weights=sum_z, minlength=n_rows)
        clip_b = np.bincount(row_of, weights=sum_p, minlength=n_rows)
        for i, start in enumerate(np.flatnonzero(new_row).tolist()):
            row = self.rows[(int(c_week[start]), int(c_market[start]))]
            row.cells += int(cells[i])
            row.w_sum += float(w_sum[i])
            row.sum_wd += float(wd_sum[i])
            row.sum_clip_a += float(clip_a[i])
            row.sum_clip_b += float(clip_b[i])


class _Jumps:
    """Rule 9 item 2: the prints settled at each window, compared with the market's last settled print."""

    def __init__(self) -> None:
        self.previous = int(np.iinfo(np.int64).min)
        self.last: dict[int, float] = {}
        self.count = 0
        self.by_market_day: Counter[tuple[int, str]] = Counter()

    def _record(self, market: int, x_us: int) -> None:
        day = fields.EPOCH + dt.timedelta(days=x_us // fields.US_PER_DAY)
        self.count += 1
        self.by_market_day[(market, day.isoformat())] += 1

    @staticmethod
    def _is_jump(earlier: float, later: float) -> bool:
        return max(earlier, later) / min(earlier, later) > lock.JUMP_FACTOR

    def add(self, window: skeleton.Window, values: np.ndarray) -> None:
        prints = window.prints
        picked = np.flatnonzero((prints.x >= self.previous) & (prints.x < window.prints_settled_us))
        self.previous = window.prints_settled_us
        if len(picked) == 0:
            return
        market, x_us, value = prints.market[picked], prints.x[picked], values[picked]
        same = market[1:] == market[:-1]
        larger, smaller = np.maximum(value[1:], value[:-1]), np.minimum(value[1:], value[:-1])
        for i in np.flatnonzero(same & (larger / smaller > lock.JUMP_FACTOR)).tolist():
            self._record(int(market[i + 1]), int(x_us[i + 1]))
        first = np.ones(len(picked), dtype=bool)
        first[1:] = ~same
        starts = np.flatnonzero(first)
        for s in starts.tolist():
            earlier = self.last.get(int(market[s]))
            if earlier is not None and self._is_jump(earlier, float(value[s])):
                self._record(int(market[s]), int(x_us[s]))
        for e in (np.append(starts[1:], len(picked)) - 1).tolist():
            self.last[int(market[e])] = float(value[e])

    def record(self) -> JumpRecord:
        listed = tuple((market, day, int(n)) for (market, day), n in sorted(self.by_market_day.items()))
        return JumpRecord(count=self.count, by_market_day=listed)


class _Pass:
    """The state of one pass and its `visit`. It keeps no reference to a `Window` after `visit` returns."""

    def __init__(
        self,
        config: skeleton.SkeletonConfig,
        days: Sequence[dt.date],
        eligible: dict[tuple[int, int], float] | None,
        source: PriceSource | None,
    ) -> None:
        self.config = config
        self.days = list(days)
        self.position = {day: i for i, day in enumerate(self.days)}
        self.eligible = eligible
        self.source = source
        self.legs = {leg: _Leg() for leg in lock.LEGS}
        self.cache: dict[int, _SortedPrices] = {}
        self.jumps = _Jumps() if source is not None else None

    # ---------------------------------------------------------------- one window

    def visit(self, window: skeleton.Window) -> None:
        values = self._prices(window) if self.source is not None else None
        self._count("M", window, window.m_units, values)
        self._count("T", window, window.t_units, values)
        if values is not None and self.jumps is not None:
            self.jumps.add(window, values)
        final_below = window.units_settled_us // lock.MINUTE_US
        for leg in self.legs.values():
            leg.flush(final_below)

    def finish(self) -> None:
        """After the walk: flush every unit that is still pending (none is, the last window settles everything)."""
        for leg in self.legs.values():
            leg.flush(int(np.iinfo(np.int64).max))

    def _prices(self, window: skeleton.Window) -> np.ndarray:
        assert self.source is not None
        centre = self.position[window.centre]
        needed = [j for j in (centre - 1, centre, centre + 1) if 0 <= j < len(self.days)]
        for stale in [j for j in self.cache if j not in needed]:
            del self.cache[stale]
        for j in needed:
            if j not in self.cache:
                asked = self.source(self.days[j])
                if not isinstance(asked, FilePrices):
                    raise ValueError("the price source must return a FilePrices")
                self.cache[j] = _prepare(self.days[j], asked)
        return _join(window.prints, {fields.day_number(self.days[j]): self.cache[j] for j in needed})

    def _offsets(self, name: str) -> tuple[int, int]:
        """The judged offsets of the class slots a and b of a leg."""
        if name == "M":
            return lock.H_US, lock.H_US
        return -self.config.d_z_us, -self.config.d_p_us

    def _count(
        self,
        name: str,
        window: skeleton.Window,
        units: skeleton.MUnits | skeleton.TUnits,
        values: np.ndarray | None,
    ) -> None:
        leg = self.legs[name]
        judged = np.flatnonzero(units.judged)
        if len(judged) == 0:
            return
        cls = units.cls[judged].astype(np.int64)
        week_of_unit = units.week[judged].astype(np.int64)
        market_of_unit = units.market[judged].astype(np.int64)
        u_week, u_market, inverse = _row_index(week_of_unit, market_of_unit)
        n_rows = len(u_week)

        def count(mask: np.ndarray) -> np.ndarray:
            return np.bincount(inverse[mask], minlength=n_rows)

        offsets = self._offsets(name)
        chosen, defined, ok = [], [], []
        for slot, code in enumerate(SLOT_CLASSES):
            of_class = cls == code
            ref = units.queries[offsets[slot]].defined[judged]
            chosen.append(of_class)
            defined.append(ref)
            ok.append(of_class & ref)
        by_class = np.bincount(inverse * N_CLASSES + cls, minlength=n_rows * N_CLASSES).reshape(n_rows, N_CLASSES)
        n_def = [count(ok[SLOT_Z]), count(ok[SLOT_P])]
        n_undef = [count(chosen[SLOT_Z] & ~defined[SLOT_Z]), count(chosen[SLOT_P] & ~defined[SLOT_P])]
        judged_prints = covered = None
        if name == "M":
            both = units.queries[lock.H_US].defined[judged] & units.queries[-self.config.d_z_us].defined[judged]
            judged_prints, covered = count(np.ones(len(judged), dtype=bool)), count(both)
        for i in range(n_rows):
            row = leg.row(int(u_week[i]), int(u_market[i]))
            row.n_def_a += int(n_def[SLOT_Z][i])
            row.n_def_b += int(n_def[SLOT_P][i])
            row.n_undef_a += int(n_undef[SLOT_Z][i])
            row.n_undef_b += int(n_undef[SLOT_P][i])
            row.by_class += by_class[i]
            if judged_prints is not None and covered is not None:
                row.judged += int(judged_prints[i])
                row.covered += int(covered[i])
        eligible_unit = None
        if self.eligible is not None:
            row_listed = np.array(
                [(int(u_market[i]), int(u_week[i])) in self.eligible for i in range(n_rows)], dtype=bool
            )
            eligible_unit = row_listed[inverse]
            leg.outside += int(((chosen[SLOT_Z] | chosen[SLOT_P]) & ~eligible_unit).sum())
        parts = []
        for slot in (SLOT_Z, SLOT_P):
            index = judged[ok[slot]]
            if len(index) == 0:
                continue
            value = np.zeros(len(index), dtype=np.float64)
            if values is not None and eligible_unit is not None:
                query = units.queries[offsets[slot]]
                mid = (values[query.a_index[index]] + values[query.b_index[index]]) / 2
                own = values[units.print_index[index]]
                side = units.side[index].astype(np.float64)
                raw = -side * fields.bps(mid, own) if name == "M" else side * fields.bps(own, mid)
                value, _ = clip_values(raw)
                leg.clipped[slot] += clip_values(raw[eligible_unit[ok[slot]]])[1]
            parts.append(
                {
                    "week": units.week[index].astype(np.int64),
                    "market": units.market[index].astype(np.int64),
                    "minute": units.minute[index].astype(np.int64),
                    "slot": np.full(len(index), slot, dtype=np.int8),
                    "x": units.x[index].astype(np.int64),
                    "id": window.prints.id[units.print_index[index]].astype(np.int64),
                    "value": value,
                }
            )
        leg.add_pending(parts)

    # ---------------------------------------------------------------- the results

    def tally(self, scope: str) -> Tally:
        keys = sorted(set(self.legs["M"].rows) | set(self.legs["T"].rows))
        size = len(keys)
        coverage = [self.legs["M"].rows.get(key) for key in keys]
        legs = {}
        for name, leg in self.legs.items():
            rows = [leg.rows.get(key) for key in keys]
            by_class = np.zeros((size, N_CLASSES), dtype=np.int64)
            for i, row in enumerate(rows):
                if row is not None:
                    by_class[i] = row.by_class
            legs[name] = LegTally(
                n_def_a=np.array([r.n_def_a if r else 0 for r in rows], dtype=np.int64),
                n_def_b=np.array([r.n_def_b if r else 0 for r in rows], dtype=np.int64),
                n_undef_a=np.array([r.n_undef_a if r else 0 for r in rows], dtype=np.int64),
                n_undef_b=np.array([r.n_undef_b if r else 0 for r in rows], dtype=np.int64),
                cells=np.array([r.cells if r else 0 for r in rows], dtype=np.int64),
                units_by_class=by_class,
                w_sum=np.array([r.w_sum if r else 0.0 for r in rows], dtype=np.float64),
            )
        return Tally(
            week=np.array([k[0] for k in keys], dtype=np.int64),
            market=np.array([k[1] for k in keys], dtype=np.int64),
            judged_prints=np.array([r.judged if r else 0 for r in coverage], dtype=np.int64),
            covered=np.array([r.covered if r else 0 for r in coverage], dtype=np.int64),
            market_scope=scope,
            legs=legs,
        )

    def sums(self, name: str) -> estimate.Sums:
        """The judged sums of one leg: the rows of `eligible` with any judged unit of class `Z` or `P` of the leg."""
        assert self.eligible is not None
        leg = self.legs[name]
        keys = sorted(
            key
            for key, row in leg.rows.items()
            if (key[1], key[0]) in self.eligible and row.n_def_a + row.n_def_b + row.n_undef_a + row.n_undef_b > 0
        )
        rows = [leg.rows[key] for key in keys]

        def ints(values: list[int]) -> np.ndarray:
            return np.array(values, dtype=np.int64)

        def floats(values: list[float]) -> np.ndarray:
            return np.array(values, dtype=np.float64)

        return estimate.Sums(
            week=ints([k[0] for k in keys]),
            market=ints([k[1] for k in keys]),
            sum_wd=floats([r.sum_wd for r in rows]),
            sum_w=floats([r.w_sum for r in rows]),
            cells=ints([r.cells for r in rows]),
            s_star=floats([self.eligible[(k[1], k[0])] for k in keys]),
            n_def_a=ints([r.n_def_a for r in rows]),
            n_def_b=ints([r.n_def_b for r in rows]),
            n_undef_a=ints([r.n_undef_a for r in rows]),
            n_undef_b=ints([r.n_undef_b for r in rows]),
            sum_clip_a=floats([r.sum_clip_a for r in rows]),
            sum_clip_b=floats([r.sum_clip_b for r in rows]),
        )


# ---------------------------------------------------------------- the pass


def run_pass(
    archive_root: Path | str,
    types: Mapping[int, str],
    days: Sequence[dt.date],
    config: skeleton.SkeletonConfig,
    *,
    eligible: Mapping[tuple[int, int], float] | None = None,
    source: PriceSource | None = None,
) -> PassResult:
    """One pass over the day list through `skeleton.walk`: the return-free pass (`source=None`, `eligible=None`) or the
    priced pass (both given, `config.market_scope` perp). `eligible` maps `(market id, week)` to `S*_kv`, the week
    being the day number of its Monday. Keyword-only after `config`, so a later part adds arguments without changing a
    call."""
    checked = _check_arguments(config, eligible, source)
    day_list = list(days)
    state = _Pass(config, day_list, checked, source)
    counts = skeleton.walk(archive_root, types, day_list, config, state.visit)
    state.finish()
    sums: dict[str, estimate.Sums] | None = None
    clipped: dict[tuple[str, str], int] | None = None
    outside: dict[str, int] | None = None
    if source is not None:
        sums = {name: state.sums(name) for name in lock.LEGS}
        clipped = {
            (name, fields.CLASS_LABELS[code]): state.legs[name].clipped[slot]
            for name in lock.LEGS
            for slot, code in enumerate(SLOT_CLASSES)
        }
        outside = {name: state.legs[name].outside for name in lock.LEGS}
    return PassResult(
        tally=state.tally(config.market_scope),
        sums=sums,
        clipped=clipped,
        outside_eligible=outside,
        jumps=state.jumps.record() if state.jumps is not None else None,
        skeleton_counts=counts,
        complete=counts.complete,
    )
