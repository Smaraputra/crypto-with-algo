"""The accumulator of horizon-zf1 (lock draft 25, rules 2 item 6, 4 to 7, 9 and 10, Parts A1b and A1c): one pass over
the skeleton's windows that gives, with no price, the per (market, week) tally of the density record (Part A2) and,
when a price source is given, the judged `estimate.Sums` of the two legs (Part B), the clipped counts and the jump
count. Part A1c adds, beside the judged path and without touching it, the sums and histograms of the VIEW SPECS of rule
10 (the priced pass) and the per-account unit counts of rule 10 (h) (both passes). It computes no estimate and no
verdict.

This module reads no file and opens no path. Every print, unit and reference query reaches it through `skeleton.walk`,
every price and USD amount through the `PriceSource` argument, which is Part D1b's `prices.py` in a run and Part C's
generator in the dry run. It computes no estimate, no ranking of accounts and no verdict (Part D2 and later).

IMPORTS: the standard library, numpy and, of the package, `fields`, `lock`, `skeleton` and `estimate`. No pyarrow, no
pandas, no scipy and none of `data`, `checks`, `spread` and `prices`. The error class is `skeleton.DataError`, which is
the class of `data.DataError`. No number of the text is defined here: `H_US`, `CLIP`, `MINUTE_US` and `JUMP_FACTOR` come
from `lock`, the holds from the `SkeletonConfig`, the classes from `fields`, and the offsets, classes, masks and bands
of a view from the caller's specs. Only 0, 1, 2 and 0.5 appear as literals (a test reads this file's syntax tree). The
string literals of the price columns appear nowhere: the price field of a `FilePrices` is named `value`, its USD amount
`amount`.

THE TWO PASSES. `run_pass(archive_root, types, days, config, *, eligible=None, source=None, specs=None,
accounts=None)` calls `skeleton.walk` once and does all its work inside `visit` and after the walk.
- `source=None`: the RETURN-FREE pass. The tally only. `sums`, `clipped`, `outside_eligible` and `jumps` of the result
  are None, no price is asked for, and `eligible` must be None. Its `config.market_scope` may be `"other"` (check C5's
  clause (a) in Part A2, the tally of the other markets with the same coverage definition).
- `source` given: the PRICED pass, the tally and the judged sums, jumps and clipped counts. `eligible` must be given and
  the scope must be `"perp"`.

JUDGED UNITS AND THEIR OFFSET. Only a unit with `judged` true enters a count. Its judged offset: leg M `+lock.H_US`
(rule 5), leg T `-config.d_z_us` for class `Z` and, for class `P`, `-hold_p` of the unit (`OWN_P_HOLD`, a `HoldOffset`:
the hold of the unit's own first-match taker fee value, rule 6 of lock draft 25). The reference is defined when
`queries[offset].defined` is true, where the offset of a `HoldOffset` is resolved per unit by `_resolve`, which
gathers the query at `-times x hold_p` of each unit from the queries that the skeleton built once for the window (a
unit whose `hold_p` is 0 is undefined). A unit of a class other than `Z` and `P` enters the coverage counts and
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

# CHOICE: the null and value stops apply rule 9 item 3 to the rows the source returns. For Part D1b's source those are
the prints of rule 2 item 5's definition (the population of A1a's required-field stop), dropped ones included, and for
Part C's source the prints after the drops. The duplicate `(market, id)` check on a `FilePrices` is the stop of rule 9
item 3 of lock draft 13 and later on a pair that appears twice among the rows of one day file whose price is read. It
covers every row returned, so it is wider than A1a's window duplicate stop, which sees the prints after the drops.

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

THE VIEWS (Part A1c, rule 10; a priced pass, `specs` needs `source`). A `ViewSpec` names one view: a leg, a kind
(`estimate.KIND_DIFFERENCE` or `estimate.KIND_LEVEL`; an equal-weight view is a difference spec that Part D2 reads with
`estimate.view(..., kind=KIND_EQUAL_WEIGHT)`, so `KIND_EQUAL_WEIGHT` is refused here), its classes, a value form, a
query offset (or a near and a far one) per class slot, a weight and a `UnitMask`. This module defines none of the
holds, classes, masks or bands of rule 10: they come from the caller's specs, and an offset that the skeleton does not
build for the leg (`built_offsets`) is refused before the walk, with every other malformed spec. An offset may be a
`HoldOffset` (`OWN_P_HOLD`, `OWN_P_HOLD_TWICE`): in leg T, in a class `P` slot only, with `times` 1 or 2, else the spec
is refused. Each concrete offset it can reach (`reachable_offsets`, `-times x hold` of every distinct hold of the
config) must be built (`built_offsets`), and the near end of a pair must be later than the far end for every hold, as
it is for two integers. A spec's slot is the position of its class in `classes` (slot 0 is `Sums`' `a`, slot 1 its
`b`). The judged path of Part A1b is not edited:
the views are a separate state beside it, fed from the same windows, and a pass with specs returns every field of the
judged path byte for byte as a pass without.
- The units. Only JUDGED units of the spec's leg and of a class of `classes`, in a market-week of `eligible`, that pass
  the mask, enter a spec. A unit with an undefined value enters `n_undef` of its slot and nothing else.
- The values. `VALUE_OWN`, leg M: `-s x bps(mid(offset), p)`, leg T: `s x bps(p, mid(offset))`, the expressions of the
  judged path at the slot's own offset, defined when `queries[offset].defined`. `VALUE_TWO_REF`, leg T only: `s x
  bps(mid(near), mid(far))`, rule 10's spread-free drift (the near reference is the later clock: `-1` against `-D`,
  `-D` against `-2D`), defined when both queries are. Every value is clipped by `clip_values`.
- The USD amount of a unit (rule 10 (a)): leg M the `amount` of its print, leg T the sum of the `amount` of the prints
  of its event (the `members` cut by `member_offsets`), joined by `(market, id)` from the same cached `FilePrices` as
  the values. It is NOT DEFINED when any of those prints has `amount_null` true (the `amount` of such a print is never
  read or summed) or when the amount (the print's, or the event's sum) is not finite. A unit whose amount is not
  defined or not above zero weighs 0 in a USD spec, falls in no size band and is counted in `no_usd`, whatever the
  spec's weight, and in `usd_not_finite` too when none of its prints is null and the amount is not finite. No amount
  ever stops the pass (rule 9 item 3 names no stop on it, and rule 10 cannot rescue or sink a leg). This is rule 10 (a)
  of lock draft 13 and later: an amount that is not finite weighs 0 and is counted (its `# CHOICE:` is at
  `_Pass._usd`).
- The cells and the sums. A spec keeps its own pending units and its own rows, flushed at the same moments and in the
  same `(week, market, minute, slot, x, id)` order as the judged leg, so a spec's sums are a function of its inputs
  alone: any list of specs may be split over several passes of one day list and each spec's `SpecSums` stays byte for
  byte the same. `WEIGHT_FILL`, difference: the judged arithmetic, through `_Leg._flush_cells` itself. `WEIGHT_USD`,
  difference: per cell and slot `u`, the sum of the positive USD weights of its defined units, and `t`, the sum of
  weight times value, usable when `u_a > 0` and `u_b > 0`, with `d` and `w` from `usd_cell_values` (`w = u_a / (u_a +
  u_b) x u_b`), a cell whose figures are not finite being unusable. `KIND_LEVEL`: slot a only, `n_def_a`, `n_undef_a`
  and `sum_clip_a` as for a judged leg, `cells`, `sum_w` and `sum_wd` exactly 0.0, slot b all zero. `n_def`, `n_undef`
  and `sum_clip` count every defined unit of the slot, those of zero USD weight too.
- The rows. One per `(week, market)` of `eligible` that holds any unit of the spec, defined or not, in `(week, market)`
  order, `s_star` the eligible value.
- The histograms (`hist` true). Per slot, an `estimate.Hist` over the weeks that hold a defined unit of the slot, weeks
  ascending, counts by `estimate.bin_index` of the clipped value, pooled over the spec's markets.
- The USD counts. `no_usd` is the number of units of the spec's leg and classes, in eligible market-weeks, that pass
  every mask field other than `usd_band`, defined or not, whose USD amount is not defined or not above zero. A banded
  spec and the same spec without the band report one `no_usd`, so Part D2 may read it from any spec with the leg, the
  classes and the other mask fields it wants. `usd_not_finite` is the part of it described above.

THE ACCOUNT COUNTS (Part A1c, rule 10 (h); both passes, `accounts` needs `config.account_index`). `accounts` maps each
leg of `lock.LEGS` to the set of `(market, week)` keys of the eligible market-weeks of that leg's kept weeks (a week can
be kept in one leg and not the other), built by Part D2 from the density record. The pass returns, per leg and per
class label of `fields.CLASS_LABELS` (`NULL_BEFORE_SPAN` left out), an int64 array of length `len(account_index)`: the
number of judged units of that class in a market-week of that leg's set, by the unit's account code, which is the
account's rank in the sorted index (leg M the maker, leg T the taker). A tie in the count is broken by the smaller
position, which is the smaller account id, and that is Part D2's. The arrays are HELD IN MEMORY ONLY: no account code
or id is written, printed, logged or put in an error text, and `AccountCounts` keeps its arrays out of its `repr`. The
counts read no price, so they do not change a byte of the tally.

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
- the resolution of a query at an own hold (`_resolve` of a `HoldOffset`, rule 6 of lock draft 25) holds 17 bytes per
  resolved unit (defined 1, `a` index 8, `b` index 8) plus its masks while the hold of the unit (4 bytes), one equality
  mask (1 byte) and one position array (8 bytes per unit of the hold being filled) are alive, and, for one statement at
  a time, the gather `index[at]` (8 bytes per unit of the hold being filled) and its gathered result (8 bytes, 1 for
  `defined`). In `_count` it is `17 x n_j` for each of the two slots (the class `Z` slot gathers its `int` offset the
  same way, it replaces the gather of `defined` alone), kept until the values of the slots are built, and in each spec
  feed it is `17 x U_s` for each slot (twice that for a two-reference pair), whether its offsets are `int` or
  `HoldOffset`.
- THE SPECS (Part A1c), on top of the judged figures above, which do not change. A pass with specs keeps the amounts of
  each cached file beside its values (`33 x R`: market, id, value, amount and its null flag; a further 51 for the sort
  while a file is prepared, `42 + 9`) and the joined amounts of the window (`9 x P`). Let `Q_s` be the pending units of
  spec `s` at the start of a window (its share of `Q`: a month cut is pending only in its month, a band or a market
  subset only for its share of the units), `U_s` the units it adds at a visit, `n_j` the judged units of a leg of the
  window, `M` the member prints and `E` the events of the window's leg T.
  STANDING: `49 x Q_s` for each spec (`57 x Q_s` for a USD spec, which carries its 8-byte weight), plus `8 x
  bin_count()` bytes (80,000 at the lock's 10,000 bins) per week and slot of each spec with `hist`. For all the specs of
  a pass the standing cost is the sum over the specs. Part D2's list holds about 70 specs, of which about 30 are full
  at once, so at a `Q` of about one million units the standing cost is roughly 30 x 49 to 57 MB, about 1.5 to 1.7 GB.
  AT A VISIT, per leg: the leg-window arrays shared by the specs of the leg, about `60 x n_j` (judged index, class,
  week, market, `x`, account code, eligibility, USD weight and two flags), for leg T a transient of about `33 x M + 40
  x E` (the member amounts, their null flags, the event sums), then ONE spec at a time: its mask and selection arrays,
  about `10 x n_j` (about `9 x n_j` more with `counter_classes`, and about 57 bytes per picked unit for its row
  index), the value arrays, about `90 x U_s`, and its pending arrays of the window, `49 x U_s` (`57 x U_s` for a USD
  spec). Each spec is flushed right after it is fed, before the next spec is fed, so the final units of the window
  pass through one spec at a time. The units not yet final stay pending in each spec and are its `Q_s` at the next
  window, counted in STANDING. The flush of one spec holds, as the judged leg's, at most `139 x (Q_s + U_s)`, and a
  USD spec's flush `187 x (Q_s + U_s)` (the weight column held three times, `u`, `t` and the group sums, 48 bytes a
  unit more). Specs flush one at a time, so only the largest transient counts.
  Part D2 may split its specs over several passes: a spec's sums are a function of its inputs alone (a test shows it),
  so the split changes no figure. D2 sizes its passes from check C1's largest file (`P`, `R`, `n_j`) and the memory
  cap of rule 12, with the standing and transient costs above.
- the account counts (both passes): `8 x len(account_index)` bytes per leg and class, 80 x `len(account_index)` in all
  (two legs, five classes).
The lead compares this with the peak that Part A2's first server pass measures.
"""

from __future__ import annotations

import datetime as dt
import math
from collections import Counter
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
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
# a pending unit of a USD-weighted spec carries its USD weight beside the judged leg's fields
USD_PENDING_DTYPES = {**PENDING_DTYPES, "amount": np.dtype(np.float64)}
BYTES_PER_USD_PENDING = sum(d.itemsize for d in USD_PENDING_DTYPES.values())
N_CLASSES = len(fields.CLASS_LABELS)

# the value forms, the weights and the kinds a view spec may take (the kinds are those of `estimate`)
VALUE_OWN = "own"
VALUE_TWO_REF = "two_ref"
WEIGHT_FILL = "fill"
WEIGHT_USD = "usd"
VALUE_FORMS = (VALUE_OWN, VALUE_TWO_REF)
WEIGHTS = (WEIGHT_FILL, WEIGHT_USD)
SPEC_KINDS = (estimate.KIND_DIFFERENCE, estimate.KIND_LEVEL)
# the classes a spec, a mask or an account count names: every class of `fields.CLASS_LABELS` but the last
COUNTED_CLASSES = range(fields.NULL_BEFORE_SPAN)


# ---------------------------------------------------------------- the inputs


@dataclass(frozen=True, eq=False)
class FilePrices:
    """The prices of ONE day file as parallel one-dimensional arrays. `value` is the raw integer price of rule 3 item 4
    as a float, `amount` the `usdc_amount` in USD, read only by the view specs of Part A1c (a pass without specs never
    reads it) and never when `amount_null` is true. The constructor checks the shape and the dtype of every array and
    not a value (the join does, so that the stop is in one place)."""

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
    """What the priced pass asks for the prices of a day file. Part D1b's source (`prices.ArchivePrices`) returns
    EXACTLY the rows of the file with `trade_type == "trade"` and a market id that is perp by the `types` mapping the
    pass is given (the prints of rule 2 item 5's definition), and stops on a null `id` among them (the skeleton stops
    first in a pass). Part C's returns exactly the rows `walk` keeps (the prints after the drops)."""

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


@dataclass(frozen=True)
class HoldOffset:
    """A query offset of leg T that is `-times x hold_p` of each unit, the hold being that of the unit's own first-match
    taker fee value (rule 6 of lock draft 25: the premium hold depends on the fee value). It may stand where an `int`
    offset stood in a `ViewSpec`, in a class `P` slot of a leg T spec, with `times` 1 (the hold) or 2 (twice the hold,
    for the window before the hold). A unit whose `hold_p` is 0 has no such offset: its query is undefined."""

    times: int


# `-hold_p` and `-2 x hold_p`: the offset of the premium class at its own hold, and the far end of the window before it
OWN_P_HOLD = HoldOffset(1)
OWN_P_HOLD_TWICE = HoldOffset(2)
HOLD_TIMES = (1, 2)


@dataclass(frozen=True, eq=False)
class UnitMask:
    """Which units of a spec's leg and classes a view keeps. Every field is optional and an empty mask keeps every unit.
    Every field is a plain filter of the unit, applied after the judged, class and eligible tests.

    - `markets`: the unit's market must be in the set.
    - `x_ranges`: the unit's event clock `x` (microseconds) must lie in at least one half-open range `[lo, hi)`. A
      month cut is one range, from the first microsecond of the month to the first of the next.
    - `x_excluded`: a unit with `x` in any of these half-open ranges is left out ("without 2025-10-10").
    - `counter_classes`: leg M only, the taker class of the print (`MUnits.counter_cls`) must be in the set (rule 10
      (b)).
    - `usd_band`: the unit's USD amount must be defined, above zero and in `[lo, hi)`, `hi` possibly `math.inf`. A unit
      whose amount is not defined or not above zero falls in no band, so the band `[0, 1000)` holds no unit of amount 0.
    - `excluded_codes`: per class code, the account codes whose units of that class are left out. The unit's account is
      its `code` (leg M the maker, leg T the taker, the role of rule 10 (h)). The field is left out of `repr` (so out
      of the `repr` of a `ViewSpec` too): no account code is written, printed, logged or put in an error text."""

    markets: frozenset[int] | None = None
    x_ranges: tuple[tuple[int, int], ...] | None = None
    x_excluded: tuple[tuple[int, int], ...] = ()
    counter_classes: frozenset[int] | None = None
    usd_band: tuple[float, float] | None = None
    excluded_codes: Mapping[int, frozenset[int]] | None = field(default=None, repr=False)


@dataclass(frozen=True, eq=False)
class ViewSpec:
    """One view of rule 10. `kind` is `estimate.KIND_DIFFERENCE` or `estimate.KIND_LEVEL`. `classes` holds two distinct
    codes `(a, b)` for a difference (slot `a` is the class whose harm is shown, so `PLUS` against `Z` is `(PLUS, Z)`)
    and one code for a level. `value` is `VALUE_OWN` (one query offset per slot in `offsets`, in microseconds:
    `+lock.H_US` for judged leg M, `-d` for leg T at hold `d`) or `VALUE_TWO_REF` (leg T only, one pair `(near, far)`
    per slot, the spread-free drift `s x bps(mid(near), mid(far))`). An offset, or either end of a pair, may be a
    `HoldOffset` in a class `P` slot of leg T: the premium class at the hold of each unit's own fee value. `weight` is
    `WEIGHT_FILL` or `WEIGHT_USD` (a difference only). `hist` keeps a histogram of each slot's clipped values."""

    name: str
    leg: str
    kind: str
    classes: tuple[int, ...]
    value: str
    offsets: tuple[int | HoldOffset, ...] | tuple[tuple[int | HoldOffset, int | HoldOffset], ...]
    weight: str
    mask: UnitMask = field(default_factory=UnitMask)
    hist: bool = False


@dataclass(frozen=True, eq=False)
class SpecSums:
    """What one spec gives: `sums` (one row per eligible (week, market) that holds any unit of the spec, in `(week,
    market)` order), `hist` (one `estimate.Hist` per slot, None where the spec's `hist` is false), `no_usd` (the units
    of the spec before its USD band whose USD amount is not defined or not above zero) and `usd_not_finite` (those of
    them with no null print whose amount, the print's or the event's sum, is not finite)."""

    name: str
    sums: estimate.Sums
    hist: tuple[estimate.Hist | None, ...]
    no_usd: int
    usd_not_finite: int


@dataclass(frozen=True, eq=False)
class AccountCounts:
    """The judged units of each class by account (rule 10 (h)): `counts[leg][class label]` is an int64 array of length
    `len(config.account_index)` whose position `k` is the number of judged units of that class, in a market-week of that
    leg's set, of the account whose rank in the sorted account index is `k`. HELD IN MEMORY ONLY: it is never written,
    printed or logged, and the arrays are declared with `repr=False`, so no traceback and no log of a result prints a
    per-account count."""

    counts: Mapping[str, Mapping[str, np.ndarray]] = field(repr=False)


@dataclass(frozen=True, eq=False)
class PassResult:
    """What a pass gives. `sums` is None in the return-free pass, else `{"M": Sums, "T": Sums}`. `clipped` holds the
    four pairs `(leg, class label)`, zeros included. `outside_eligible` is `{leg: count}`. `views` is None unless specs
    were given, else `{spec name: SpecSums}` in the order of the list. `accounts` is None unless account sets were
    given."""

    tally: Tally
    sums: Mapping[str, estimate.Sums] | None
    clipped: Mapping[tuple[str, str], int] | None
    outside_eligible: Mapping[str, int] | None
    jumps: JumpRecord | None
    skeleton_counts: skeleton.SkeletonCounts
    complete: bool
    views: Mapping[str, SpecSums] | None = None
    accounts: AccountCounts | None = None


# ---------------------------------------------------------------- pure helpers


def clip_values(raw: np.ndarray) -> tuple[np.ndarray, int]:
    """Rules 5 and 6: the values clipped to `[-CLIP, CLIP]` and the number that were above `CLIP` in absolute value. A
    value of exactly `CLIP` is not clipped and not counted."""
    values = np.asarray(raw, dtype=np.float64)
    return np.clip(values, -lock.CLIP, lock.CLIP), int((np.abs(values) > lock.CLIP).sum())


def usd_cell_values(
    u_a: np.ndarray, t_a: np.ndarray, u_b: np.ndarray, t_b: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Rule 10 (a), weighted by USD: per cell `d = t_a / u_a - t_b / u_b` and `w = u_a / (u_a + u_b) x u_b`, with `u` a
    class's USD sum in the cell and `t` the sum of amount times value over its units (so `t / u` is the class's mean
    weighted by USD). The text writes `w = u_Z x u_P / (u_Z + u_P)`, which is the same number, and the division comes
    first here so that two finite amounts do not overflow the product. A cell enters the USD view only when `u_a > 0`
    and `u_b > 0`: that selection is the caller's, and a result that is not finite is returned as it is (numpy's
    warnings are off), for the caller to refuse."""
    ua = np.asarray(u_a, dtype=np.float64)
    ub = np.asarray(u_b, dtype=np.float64)
    with np.errstate(all="ignore"):
        d = np.asarray(t_a, dtype=np.float64) / ua - np.asarray(t_b, dtype=np.float64) / ub
        w = ua / (ua + ub) * ub
    return d, w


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


# ---------------------------------------------------------------- the specs and the account sets, checked first


def built_offsets(config: skeleton.SkeletonConfig, leg: str) -> tuple[int, ...]:
    """The query offsets that the skeleton builds for a leg, in microseconds: the expressions of
    `skeleton._build_window`, copied (a test equals them to the keys of a real window's `queries`). Leg M: the judged
    `+H`, the coverage hold `-d_z` and the extras. Leg T: `-d_z`, the minus of every distinct premium hold of
    `config.d_p_by_fee` (rule 6 of lock draft 25), and the extras."""
    if leg == "M":
        return (lock.H_US, -config.d_z_us, *config.extra_m_offsets_us)
    return (-config.d_z_us, *sorted({-hold for _key, hold in config.d_p_by_fee}), *config.extra_t_offsets_us)


def reachable_offsets(offset: int | HoldOffset, d_p_by_fee: Sequence[tuple[str, int]]) -> tuple[int, ...]:
    """The concrete query offsets a spec offset can reach: an `int` is itself, a `HoldOffset` is `-times x hold` for
    every distinct hold of `d_p_by_fee` (the pairs of `SkeletonConfig.d_p_by_fee`), in ascending order."""
    if isinstance(offset, HoldOffset):
        return tuple(sorted({-offset.times * hold for _key, hold in d_p_by_fee}))
    return (offset,)


def _resolve(units: skeleton.MUnits | skeleton.TUnits, offset: int | HoldOffset, index: np.ndarray) -> skeleton.Query:
    """The reference query at `offset` of the units `index` (positions in the leg's unit arrays), as a `Query` aligned
    to `index`. An `int` offset takes the skeleton's query at that offset. A `HoldOffset` takes, for each unit, the
    skeleton's query at `-times x hold_p` of that unit (the query of the unit's own premium hold, or twice it), and a
    unit whose `hold_p` is 0 is undefined. The skeleton built every query once for the window, none is built here.

    MEMORY: a resolved `HoldOffset` holds 17 bytes a unit (defined 1, `a` index 8, `b` index 8) beside the skeleton's
    queries, and while it is built the hold of each unit (4 bytes) and one equality mask (1 byte) and one position array
    (8 bytes per unit of the hold being filled) are alive, and so are, for the statement being run, the gather
    `index[at]` (8 bytes per unit of the hold being filled) and its gathered result (8 bytes per unit of the hold, 1 for
    `defined`); these two are transients of one statement and are freed before the next. An `int` offset gathers the
    same 17 bytes a unit."""
    if not isinstance(offset, HoldOffset):
        query = units.queries[offset]
        return skeleton.Query(defined=query.defined[index], a_index=query.a_index[index], b_index=query.b_index[index])
    assert isinstance(units, skeleton.TUnits)
    hold = units.hold_p[index]
    defined = np.zeros(len(index), dtype=bool)
    a_index = np.full(len(index), -1, dtype=np.int64)
    b_index = np.full(len(index), -1, dtype=np.int64)
    for value in np.unique(hold).tolist():
        if value == 0:
            continue
        at = np.flatnonzero(hold == value)
        query = units.queries[-offset.times * value]
        defined[at] = query.defined[index[at]]
        a_index[at] = query.a_index[index[at]]
        b_index[at] = query.b_index[index[at]]
    return skeleton.Query(defined=defined, a_index=a_index, b_index=b_index)


def _is_class_code(code: object) -> bool:
    """A class code that a spec, a mask or an account count may name: not `NULL_BEFORE_SPAN`."""
    return _is_int(code) and code in COUNTED_CLASSES


def _is_number(value: object) -> bool:
    return isinstance(value, int | float | np.integer | np.floating) and not isinstance(value, bool)


def _check_ranges(ranges: object, label: str, name: str) -> None:
    """A tuple of half-open `(lo, hi)` ranges of integer microseconds. The texts of the refusals name the spec and the
    field only."""
    if not isinstance(ranges, tuple):
        raise ValueError(f"spec {label}: mask.{name} must be a tuple of (lo, hi) pairs")
    for pair in ranges:
        if not (isinstance(pair, tuple) and len(pair) == 2 and all(_is_int(bound) for bound in pair)):
            raise ValueError(f"spec {label}: mask.{name} holds a range that is not a pair of integers")
        if not pair[0] < pair[1]:
            raise ValueError(f"spec {label}: mask.{name} holds a range whose lo is not below its hi")


def _check_band(band: object, label: str) -> None:
    if not (isinstance(band, tuple) and len(band) == 2 and all(_is_number(bound) for bound in band)):
        raise ValueError(f"spec {label}: mask.usd_band must be a pair of numbers")
    low, high = band
    if math.isnan(low) or math.isnan(high):
        raise ValueError(f"spec {label}: mask.usd_band holds a NaN")
    if low < 0:
        raise ValueError(f"spec {label}: mask.usd_band holds a negative lo")
    if not low < high:
        raise ValueError(f"spec {label}: mask.usd_band holds a band whose lo is not below its hi")


def _check_mask(mask: object, label: str, leg: str, config: skeleton.SkeletonConfig) -> None:
    if not isinstance(mask, UnitMask):
        raise ValueError(f"spec {label}: mask must be a UnitMask")
    if mask.markets is not None and not (
        isinstance(mask.markets, AbstractSet) and all(_is_int(market) for market in mask.markets)
    ):
        raise ValueError(f"spec {label}: mask.markets must be a set of integer market ids")
    if mask.x_ranges is not None:
        _check_ranges(mask.x_ranges, label, "x_ranges")
    _check_ranges(mask.x_excluded, label, "x_excluded")
    if mask.counter_classes is not None:
        if leg != "M":
            raise ValueError(f"spec {label}: mask.counter_classes applies to leg M only")
        if not (isinstance(mask.counter_classes, AbstractSet) and all(map(_is_class_code, mask.counter_classes))):
            raise ValueError(f"spec {label}: mask.counter_classes must be a set of class codes")
    if mask.usd_band is not None:
        _check_band(mask.usd_band, label)
    if mask.excluded_codes is not None:
        if config.account_index is None:
            raise ValueError(f"spec {label}: mask.excluded_codes needs an account_index on the config")
        if not isinstance(mask.excluded_codes, Mapping):
            raise ValueError(f"spec {label}: mask.excluded_codes must map class codes to sets of account codes")
        for code_class, codes in mask.excluded_codes.items():
            if not _is_class_code(code_class):
                raise ValueError(f"spec {label}: mask.excluded_codes names a class code that is not a counted class")
            if not (isinstance(codes, AbstractSet) and all(_is_int(code) for code in codes)):
                raise ValueError(f"spec {label}: mask.excluded_codes must hold sets of integer account codes")


def _check_offsets(spec: ViewSpec, label: str, config: skeleton.SkeletonConfig) -> None:
    built = set(built_offsets(config, spec.leg))
    if not isinstance(spec.offsets, tuple) or len(spec.offsets) != len(spec.classes):
        raise ValueError(f"spec {label}: offsets must be a tuple with one entry per class")
    for entry, code in zip(spec.offsets, spec.classes, strict=True):
        if spec.value == VALUE_OWN:
            if not (_is_int(entry) or isinstance(entry, HoldOffset)):
                raise ValueError(f"spec {label}: a VALUE_OWN offset must be an integer or a HoldOffset")
            named = [entry]
        else:
            if not (
                isinstance(entry, tuple)
                and len(entry) == 2
                and all(_is_int(offset) or isinstance(offset, HoldOffset) for offset in entry)
            ):
                raise ValueError(
                    f"spec {label}: a VALUE_TWO_REF offset must be a (near, far) pair of integers or HoldOffsets"
                )
            named = list(entry)
        for offset in named:
            if isinstance(offset, HoldOffset):
                if spec.leg != "T":
                    raise ValueError(f"spec {label}: a HoldOffset applies to leg T only")
                if code != fields.P:
                    raise ValueError(f"spec {label}: a HoldOffset applies to a class P slot only")
                # a plain Python int only: `_is_int` would let a numpy integer through, whose arithmetic with the int32
                # holds can wrap or change the dtype of the offset (Codex 7)
                if not (type(offset.times) is int and offset.times in HOLD_TIMES):
                    raise ValueError(f"spec {label}: a HoldOffset must take the hold once or twice")
        if spec.value == VALUE_TWO_REF:
            # the near reference is the later clock: checked for every hold a HoldOffset can take (per unit, after
            # expansion), and for two integers as before
            near, far = entry
            for near_us, far_us in _expanded_pairs(near, far, config):
                if not near_us > far_us:
                    raise ValueError(f"spec {label}: the near reference must be the later clock (near above far)")
        if any(reached not in built for offset in named for reached in reachable_offsets(offset, config.d_p_by_fee)):
            raise ValueError(f"spec {label}: an offset that the skeleton does not build for the leg")


def _expanded_pairs(
    near: int | HoldOffset, far: int | HoldOffset, config: skeleton.SkeletonConfig
) -> list[tuple[int, int]]:
    """The `(near, far)` offsets of a pair as one unit of each hold sees them: for a pair with no `HoldOffset` the one
    pair, else one pair per distinct hold of `config.d_p_by_fee`."""
    if not (isinstance(near, HoldOffset) or isinstance(far, HoldOffset)):
        return [(near, far)]
    pairs = []
    for _key, hold in config.d_p_by_fee:
        near_us = -near.times * hold if isinstance(near, HoldOffset) else near
        far_us = -far.times * hold if isinstance(far, HoldOffset) else far
        pairs.append((near_us, far_us))
    return pairs


def _check_spec(spec: object, config: skeleton.SkeletonConfig, seen: set[str]) -> None:
    if not isinstance(spec, ViewSpec):
        raise ValueError("specs must hold ViewSpec objects only")
    if not isinstance(spec.name, str) or not spec.name:
        raise ValueError("a spec name must be a non-empty string")
    label = spec.name
    if label in seen:
        raise ValueError(f"spec {label}: the name is used twice")
    seen.add(label)
    if spec.leg not in lock.LEGS:
        raise ValueError(f"spec {label}: the leg is not one of the legs of the lock")
    if spec.kind == estimate.KIND_EQUAL_WEIGHT:
        raise ValueError(f"spec {label}: an equal-weight view is a difference spec read with estimate.view")
    if spec.kind not in SPEC_KINDS:
        raise ValueError(f"spec {label}: the kind is not a difference or a level")
    if spec.value not in VALUE_FORMS:
        raise ValueError(f"spec {label}: the value form is not known")
    if spec.weight not in WEIGHTS:
        raise ValueError(f"spec {label}: the weight is not known")
    if not isinstance(spec.classes, tuple) or len(spec.classes) != (2 if spec.kind == estimate.KIND_DIFFERENCE else 1):
        raise ValueError(f"spec {label}: the number of classes does not fit the kind")
    if not all(map(_is_class_code, spec.classes)):
        raise ValueError(f"spec {label}: a class is not a counted class code")
    if len(set(spec.classes)) != len(spec.classes):
        raise ValueError(f"spec {label}: the two classes are equal")
    if spec.value == VALUE_TWO_REF and spec.leg == "M":
        raise ValueError(f"spec {label}: VALUE_TWO_REF applies to leg T only")
    if spec.weight == WEIGHT_USD and spec.kind == estimate.KIND_LEVEL:
        raise ValueError(f"spec {label}: WEIGHT_USD applies to a difference only")
    if not isinstance(spec.hist, bool):
        raise ValueError(f"spec {label}: hist must be a bool")
    _check_offsets(spec, label, config)
    _check_mask(spec.mask, label, spec.leg, config)


def _check_specs(specs: Sequence[ViewSpec], config: skeleton.SkeletonConfig) -> tuple[ViewSpec, ...]:
    """The spec list of a pass, refused before the walk with a text that holds no value of the data."""
    if isinstance(specs, str) or not isinstance(specs, Sequence):
        raise ValueError("specs must be a list of ViewSpec objects")
    seen: set[str] = set()
    for spec in specs:
        _check_spec(spec, config, seen)
    return tuple(specs)


def _check_accounts(
    accounts: Mapping[str, AbstractSet[tuple[int, int]]], config: skeleton.SkeletonConfig
) -> dict[str, frozenset[tuple[int, int]]]:
    """The account sets of a pass: exactly the keys of `lock.LEGS`, each a set of `(market, week)` pairs of integers
    with every week the day number of a Monday, and an account index on the config."""
    if config.account_index is None:
        raise ValueError("accounts needs an account_index on the config")
    if not isinstance(accounts, Mapping) or set(accounts) != set(lock.LEGS):
        raise ValueError("accounts must hold exactly the legs of the lock")
    checked: dict[str, frozenset[tuple[int, int]]] = {}
    for leg, keys in accounts.items():
        if not isinstance(keys, AbstractSet):
            raise ValueError("an account set must be a set of (market, week) pairs")
        for key in keys:
            if not (isinstance(key, tuple) and len(key) == 2 and all(_is_int(part) for part in key)):
                raise ValueError("an account set must hold (market, week) pairs of integers")
            try:
                monday = fields.EPOCH + dt.timedelta(days=int(key[1]))
            except OverflowError:
                raise ValueError("an account set holds a week that is not the day number of a Monday") from None
            if monday.weekday() != 0:
                raise ValueError("an account set holds a week that is not the day number of a Monday")
        checked[leg] = frozenset((int(key[0]), int(key[1])) for key in keys)
    return checked


# ---------------------------------------------------------------- the price join


@dataclass(frozen=True, eq=False)
class _SortedPrices:
    """The rows of one `FilePrices` sorted by `(market, id)`. The amounts are kept (sorted with the values) only for a
    pass with specs, else they are dropped, as in Part A1b."""

    market: np.ndarray
    id: np.ndarray
    value: np.ndarray
    amount: np.ndarray | None = None
    amount_null: np.ndarray | None = None


def _prepare(day: dt.date, prices: FilePrices, keep_amounts: bool = False) -> _SortedPrices:
    """The stops on one file's rows (rule 9 item 3), before any join: the text names the stage, field and a count. No
    stop reads an amount."""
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
    # CHOICE: the amounts are sorted and kept only when the pass has specs (`keep_amounts`), 9 bytes a row more in the
    # cache and 9 more while a file is prepared. A pass without specs keeps the cache of Part A1b, byte for byte.
    if not keep_amounts:
        return _SortedPrices(market=market, id=ids, value=value)
    return _SortedPrices(
        market=market, id=ids, value=value, amount=prices.amount[order], amount_null=prices.amount_null[order]
    )


def _runs(market: np.ndarray) -> list[tuple[int, int]]:
    """The runs of equal market of an array sorted by market, as (first, end)."""
    if len(market) == 0:
        return []
    starts = np.flatnonzero(np.concatenate([[True], market[1:] != market[:-1]]))
    ends = np.append(starts[1:], len(market))
    return list(zip(starts.tolist(), ends.tolist(), strict=True))


def _join(
    prints: skeleton.Prints, files: Mapping[int, _SortedPrices], amounts: bool = False
) -> tuple[np.ndarray, np.ndarray | None, np.ndarray | None]:
    """The value of every print of a window, aligned to `prints`: each print is matched with the row of its own file
    (`file_day`) by `(market, id)`. A print with no row stops the pass. With `amounts`, the `amount` and `amount_null`
    of the same row come back aligned the same way (the files must have been prepared with their amounts), else None."""
    joined = np.zeros(len(prints), dtype=np.float64)
    amount = np.zeros(len(prints), dtype=np.float64) if amounts else None
    amount_null = np.zeros(len(prints), dtype=bool) if amounts else None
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
            if amount is not None and amount_null is not None:
                assert rows.amount is not None and rows.amount_null is not None
                amount[own[first:end][found]] = rows.amount[low:high][position[found]]
                amount_null[own[first:end][found]] = rows.amount_null[low:high][position[found]]
    if missing:
        raise DataError(
            f"price join stop, {missing} print(s) with no row in the price source of their file, the pass stops"
        )
    return joined, amount, amount_null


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


class _UsdLeg(_Leg):
    """The leg state of a USD-weighted difference spec (rule 10 (a)). Each pending unit carries its USD weight in
    `amount` (0 where its USD amount is not defined or not above zero). A flush sums, per cell and slot, `u` (the
    weights), `t` (weight times value) and the plain sum of the values (for `sum_clip`, which counts every defined unit,
    those of weight 0 included), and forms `d` and `w` of the usable cells by `usd_cell_values`."""

    def __init__(self) -> None:
        super().__init__()
        self.pending = {name: np.zeros(0, dtype=dtype) for name, dtype in USD_PENDING_DTYPES.items()}

    def add_pending(self, parts: Sequence[Mapping[str, np.ndarray]]) -> None:
        for name in USD_PENDING_DTYPES:
            self.pending[name] = np.concatenate([self.pending[name], *(part[name] for part in parts)])

    def _flush_cells(self, batch: Mapping[str, np.ndarray]) -> None:
        # CHOICE: the sort and the grouping are those of `_Leg._flush_cells`, copied and not shared, so that the judged
        # path stays exactly as Part A1b left it. The USD weight is one more sorted column.
        order = np.lexsort((batch["id"], batch["x"], batch["slot"], batch["minute"], batch["market"], batch["week"]))
        week, market, minute = batch["week"][order], batch["market"][order], batch["minute"][order]
        slot, value, weight = batch["slot"][order], batch["value"][order], batch["amount"][order]
        count = len(order)
        new_group = np.ones(count, dtype=bool)
        new_group[1:] = (
            (week[1:] != week[:-1])
            | (market[1:] != market[:-1])
            | (minute[1:] != minute[:-1])
            | (slot[1:] != slot[:-1])
        )
        starts = np.flatnonzero(new_group)
        total = np.add.reduceat(value, starts)
        with np.errstate(all="ignore"):
            usd = np.add.reduceat(weight, starts)
            mass = np.add.reduceat(weight * value, starts)
        g_week, g_market, g_minute, g_slot = week[starts], market[starts], minute[starts], slot[starts]
        new_cell = np.ones(len(starts), dtype=bool)
        new_cell[1:] = (g_week[1:] != g_week[:-1]) | (g_market[1:] != g_market[:-1]) | (g_minute[1:] != g_minute[:-1])
        cell_of = np.cumsum(new_cell) - 1
        n_cells = int(cell_of[-1]) + 1
        cell_starts = np.flatnonzero(new_cell)
        c_week, c_market = g_week[cell_starts], g_market[cell_starts]
        is_a, is_b = g_slot == SLOT_Z, g_slot == SLOT_P
        sum_a, sum_b = np.zeros(n_cells, dtype=np.float64), np.zeros(n_cells, dtype=np.float64)
        u_a, u_b = np.zeros(n_cells, dtype=np.float64), np.zeros(n_cells, dtype=np.float64)
        t_a, t_b = np.zeros(n_cells, dtype=np.float64), np.zeros(n_cells, dtype=np.float64)
        sum_a[cell_of[is_a]], u_a[cell_of[is_a]], t_a[cell_of[is_a]] = total[is_a], usd[is_a], mass[is_a]
        sum_b[cell_of[is_b]], u_b[cell_of[is_b]], t_b[cell_of[is_b]] = total[is_b], usd[is_b], mass[is_b]
        # CHOICE: a USD cell whose `u`, `t`, `d` or `w` is not finite is not usable in the USD spec, and neither is one
        # whose `w` is not above zero (two finite amounts whose sum overflows give a `w` of 0) or whose `w x d` is not
        # finite, so that the `Sums` contract (`sum_w` above zero where cells are usable) holds and a USD spec never
        # raises on an amount. A row whose partial sums are not finite (or whose running totals would not be) takes none
        # of that flush's cells. Section 19 of the lock draft file (draft 14 and later) states this as a rule of the
        # code, not of the text.
        finite = np.isfinite(u_a) & np.isfinite(t_a) & np.isfinite(u_b) & np.isfinite(t_b)
        entered = finite & (u_a > 0) & (u_b > 0)
        d, w = usd_cell_values(u_a[entered], t_a[entered], u_b[entered], t_b[entered])
        with np.errstate(all="ignore"):
            wd = w * d
        good = np.isfinite(d) & np.isfinite(w) & (w > 0) & np.isfinite(wd)
        usable = np.flatnonzero(entered)[good]
        w, wd = w[good], wd[good]
        new_row = np.ones(n_cells, dtype=bool)
        new_row[1:] = (c_week[1:] != c_week[:-1]) | (c_market[1:] != c_market[:-1])
        row_of = np.cumsum(new_row) - 1
        n_rows = int(row_of[-1]) + 1
        used = row_of[usable]
        cells = np.bincount(used, minlength=n_rows)
        with np.errstate(all="ignore"):
            w_sum = np.bincount(used, weights=w, minlength=n_rows)
            wd_sum = np.bincount(used, weights=wd, minlength=n_rows)
        clip_a = np.bincount(row_of, weights=sum_a, minlength=n_rows)
        clip_b = np.bincount(row_of, weights=sum_b, minlength=n_rows)
        for i, start in enumerate(np.flatnonzero(new_row).tolist()):
            row = self.rows[(int(c_week[start]), int(c_market[start]))]
            row.sum_clip_a += float(clip_a[i])
            row.sum_clip_b += float(clip_b[i])
            new_w = row.w_sum + float(w_sum[i])
            new_wd = row.sum_wd + float(wd_sum[i])
            if math.isfinite(new_w) and math.isfinite(new_wd):
                row.cells += int(cells[i])
                row.w_sum = new_w
                row.sum_wd = new_wd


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


def _sums_of(rows: Mapping[tuple[int, int], _Row], eligible: Mapping[tuple[int, int], float]) -> estimate.Sums:
    """The `estimate.Sums` of the rows of one leg state (keys `(week, market)`): the rows of `eligible` that hold any
    unit of a class slot, defined or not, in `(week, market)` order."""
    keys = sorted(
        key
        for key, row in rows.items()
        if (key[1], key[0]) in eligible and row.n_def_a + row.n_def_b + row.n_undef_a + row.n_undef_b > 0
    )
    chosen = [rows[key] for key in keys]

    def ints(values: list[int]) -> np.ndarray:
        return np.array(values, dtype=np.int64)

    def floats(values: list[float]) -> np.ndarray:
        return np.array(values, dtype=np.float64)

    return estimate.Sums(
        week=ints([k[0] for k in keys]),
        market=ints([k[1] for k in keys]),
        sum_wd=floats([r.sum_wd for r in chosen]),
        sum_w=floats([r.w_sum for r in chosen]),
        cells=ints([r.cells for r in chosen]),
        s_star=floats([eligible[(k[1], k[0])] for k in keys]),
        n_def_a=ints([r.n_def_a for r in chosen]),
        n_def_b=ints([r.n_def_b for r in chosen]),
        n_undef_a=ints([r.n_undef_a for r in chosen]),
        n_undef_b=ints([r.n_undef_b for r in chosen]),
        sum_clip_a=floats([r.sum_clip_a for r in chosen]),
        sum_clip_b=floats([r.sum_clip_b for r in chosen]),
    )


class _SpecState:
    """The running state of one spec, beside the judged state: its own leg state (pending units and rows, `_Leg` for a
    fill-weighted or level spec, `_UsdLeg` for a USD-weighted one), its histograms (week to bin counts, one dict per
    slot) and its two USD counters."""

    def __init__(self, spec: ViewSpec) -> None:
        self.spec = spec
        self.slots = len(spec.classes)
        # CHOICE: a fill-weighted difference spec and a level spec flush through `_Leg._flush_cells` itself, the judged
        # code path (a level spec has no unit in slot b, so its cells are never usable and `cells`, `sum_w` and `sum_wd`
        # stay exactly 0.0, which is the `Sums` contract of a level view).
        self.leg: _Leg = _UsdLeg() if spec.weight == WEIGHT_USD else _Leg()
        self.hist: list[dict[int, np.ndarray]] = [{} for _ in range(self.slots)]
        self.no_usd = 0
        self.usd_not_finite = 0


@dataclass(frozen=True, eq=False)
class _LegWindow:
    """What every spec of one leg reads in one window: the judged units (`judged` indexes the leg's unit arrays, the
    others are aligned to it), whether their market-week is in `eligible`, and their USD weight (the amount where it is
    defined and above zero, else 0), whether they have no USD weight and whether that is because the amount is not
    finite."""

    window: skeleton.Window
    units: skeleton.MUnits | skeleton.TUnits
    values: np.ndarray
    judged: np.ndarray
    cls: np.ndarray
    week: np.ndarray
    market: np.ndarray
    x: np.ndarray
    code: np.ndarray
    listed: np.ndarray
    weight: np.ndarray
    no_usd: np.ndarray
    not_finite: np.ndarray


class _Pass:
    """The state of one pass and its `visit`. It keeps no reference to a `Window` after `visit` returns."""

    def __init__(
        self,
        config: skeleton.SkeletonConfig,
        days: Sequence[dt.date],
        eligible: dict[tuple[int, int], float] | None,
        source: PriceSource | None,
        specs: Sequence[ViewSpec] = (),
        accounts: Mapping[str, frozenset[tuple[int, int]]] | None = None,
    ) -> None:
        self.config = config
        self.days = list(days)
        self.position = {day: i for i, day in enumerate(self.days)}
        self.eligible = eligible
        self.source = source
        self.legs = {leg: _Leg() for leg in lock.LEGS}
        self.cache: dict[int, _SortedPrices] = {}
        self.jumps = _Jumps() if source is not None else None
        self.states = [_SpecState(spec) for spec in specs]
        self.account_sets = accounts
        self.account_counts: dict[str, dict[str, np.ndarray]] | None = None
        if accounts is not None:
            assert config.account_index is not None
            self.account_counts = {
                leg: {
                    fields.CLASS_LABELS[code]: np.zeros(len(config.account_index), dtype=np.int64)
                    for code in COUNTED_CLASSES
                }
                for leg in lock.LEGS
            }

    # ---------------------------------------------------------------- one window

    def visit(self, window: skeleton.Window) -> None:
        values, amount, amount_null = self._prices(window) if self.source is not None else (None, None, None)
        self._count("M", window, window.m_units, values)
        self._count("T", window, window.t_units, values)
        if values is not None and self.jumps is not None:
            self.jumps.add(window, values)
        final_below = window.units_settled_us // lock.MINUTE_US
        if values is not None and amount is not None and amount_null is not None and self.states:
            self._feed_specs("M", window, window.m_units, values, amount, amount_null, final_below)
            self._feed_specs("T", window, window.t_units, values, amount, amount_null, final_below)
        if self.account_sets is not None:
            self._count_accounts("M", window.m_units)
            self._count_accounts("T", window.t_units)
        for leg in self.legs.values():
            leg.flush(final_below)
        for state in self.states:
            state.leg.flush(final_below)

    def finish(self) -> None:
        """After the walk: flush every unit that is still pending (none is, the last window settles everything)."""
        for leg in self.legs.values():
            leg.flush(int(np.iinfo(np.int64).max))
        for state in self.states:
            state.leg.flush(int(np.iinfo(np.int64).max))

    def _prices(self, window: skeleton.Window) -> tuple[np.ndarray, np.ndarray | None, np.ndarray | None]:
        """The values of the window's prints and, in a pass with specs, their amounts and null flags."""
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
                self.cache[j] = _prepare(self.days[j], asked, bool(self.states))
        files = {fields.day_number(self.days[j]): self.cache[j] for j in needed}
        return _join(window.prints, files, bool(self.states))

    def _offsets(self, name: str) -> tuple[int | HoldOffset, int | HoldOffset]:
        """The judged offsets of the class slots a and b of a leg. Leg T's class `P` is at the hold of each unit's own
        first-match taker fee value (rule 6 of lock draft 25), a `HoldOffset`."""
        if name == "M":
            return lock.H_US, lock.H_US
        return -self.config.d_z_us, OWN_P_HOLD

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
        resolved = []
        for slot, code in enumerate(SLOT_CLASSES):
            of_class = cls == code
            query = _resolve(units, offsets[slot], judged)
            ref = query.defined
            resolved.append(query)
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
                # `resolved[slot]` is aligned to `judged`, so the mask of the slot picks the units of `index`
                query = resolved[slot]
                mid = (values[query.a_index[ok[slot]]] + values[query.b_index[ok[slot]]]) / 2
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
        return _sums_of(self.legs[name].rows, self.eligible)

    # ---------------------------------------------------------------- the views (Part A1c)

    @staticmethod
    def _usd(
        name: str,
        units: skeleton.MUnits | skeleton.TUnits,
        judged: np.ndarray,
        amount: np.ndarray,
        amount_null: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """The USD weight of each judged unit, whether it has none, and whether that is because its amount is not
        finite. Leg M: the `amount` of the print. Leg T: the sum of the `amount` of the prints of its event (`members`
        cut by `member_offsets`), in member (id) order. The amount of a print with `amount_null` true is never read: it
        is replaced by 0 before any sum, so a NaN under a null flag reaches nothing."""
        # CHOICE: rule 10 (a) of lock draft 13 and later (an amount that is not finite weighs 0 and is counted). An
        # amount that is not finite is NOT DEFINED, +inf included. A unit whose amount is not defined or not above zero
        # weighs 0, falls in no size band and is counted in `no_usd`, and, when none of its prints is null, in
        # `usd_not_finite` too if the amount is not finite. No amount ever stops the pass (rule 9 item 3 names no stop
        # on this field), and because a non-finite amount is never summed, no cell of a USD spec takes one.
        with np.errstate(all="ignore"):
            if name == "M":
                index = units.print_index[judged]
                has_null = amount_null[index]
                total = np.where(has_null, 0.0, amount[index])
            else:
                assert isinstance(units, skeleton.TUnits)
                member_null = amount_null[units.members]
                member_amount = np.where(member_null, 0.0, amount[units.members])
                starts = units.member_offsets[:-1]
                total = np.add.reduceat(member_amount, starts)[judged]
                has_null = (np.add.reduceat(member_null.astype(np.int64), starts) > 0)[judged]
            finite = np.isfinite(total)
            positive = ~has_null & finite & (total > 0)
        weight = np.where(positive, total, 0.0)
        return weight, ~positive, ~has_null & ~finite

    def _feed_specs(
        self,
        name: str,
        window: skeleton.Window,
        units: skeleton.MUnits | skeleton.TUnits,
        values: np.ndarray,
        amount: np.ndarray,
        amount_null: np.ndarray,
        final_below: int,
    ) -> None:
        """The units of one leg of one window, into every spec of that leg. Each spec is flushed at once after it is
        fed (the same `final_below` as the judged legs), so the final units of the window pass through one spec at a
        time, and the units not yet final stay pending in each spec until the next window. A spec skipped by the early
        return is flushed by the loop at the end of `visit`."""
        mine = [state for state in self.states if state.spec.leg == name]
        judged = np.flatnonzero(units.judged)
        if not mine or len(judged) == 0:
            return
        assert self.eligible is not None
        week_of_unit = units.week[judged].astype(np.int64)
        market_of_unit = units.market[judged].astype(np.int64)
        u_week, u_market, inverse = _row_index(week_of_unit, market_of_unit)
        row_listed = np.array(
            [(int(u_market[i]), int(u_week[i])) in self.eligible for i in range(len(u_week))], dtype=bool
        )
        weight, no_usd, not_finite = self._usd(name, units, judged, amount, amount_null)
        seen = _LegWindow(
            window=window,
            units=units,
            values=values,
            judged=judged,
            cls=units.cls[judged].astype(np.int64),
            week=week_of_unit,
            market=market_of_unit,
            x=units.x[judged].astype(np.int64),
            code=units.code[judged].astype(np.int64),
            listed=row_listed[inverse],
            weight=weight,
            no_usd=no_usd,
            not_finite=not_finite,
        )
        for state in mine:
            self._feed_one(state, seen)
            state.leg.flush(final_below)

    @staticmethod
    def _passes_mask(mask: UnitMask, seen: _LegWindow) -> np.ndarray:
        """The units of `seen` that pass every field of `mask` but the USD band."""
        keep = np.ones(len(seen.judged), dtype=bool)
        if mask.markets is not None:
            keep &= np.isin(seen.market, np.fromiter(mask.markets, dtype=np.int64, count=len(mask.markets)))
        if mask.x_ranges is not None:
            inside = np.zeros(len(seen.judged), dtype=bool)
            for low, high in mask.x_ranges:
                inside |= (seen.x >= low) & (seen.x < high)
            keep &= inside
        for low, high in mask.x_excluded:
            keep &= ~((seen.x >= low) & (seen.x < high))
        if mask.counter_classes is not None:
            assert isinstance(seen.units, skeleton.MUnits)
            counter = seen.units.counter_cls[seen.judged].astype(np.int64)
            keep &= np.isin(counter, np.fromiter(mask.counter_classes, dtype=np.int64, count=len(mask.counter_classes)))
        if mask.excluded_codes is not None:
            for code_class, codes in mask.excluded_codes.items():
                left_out = np.isin(seen.code, np.fromiter(codes, dtype=np.int64, count=len(codes)))
                keep &= ~((seen.cls == code_class) & left_out)
        return keep

    @staticmethod
    def _slot_values(spec: ViewSpec, slot: int, seen: _LegWindow, index: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """For the units `index` of one class slot of a spec: which have a defined value and the raw (unclipped) values
        of those. The expressions are those of the judged path (`_count`), with the offsets of the spec."""
        units, values = seen.units, seen.values
        if spec.value == VALUE_OWN:
            query = _resolve(units, spec.offsets[slot], index)
            defined = query.defined
            use = index[defined]
            mid = (values[query.a_index[defined]] + values[query.b_index[defined]]) / 2
            own = values[units.print_index[use]]
            side = units.side[use].astype(np.float64)
            raw = -side * fields.bps(mid, own) if spec.leg == "M" else side * fields.bps(own, mid)
            return defined, raw
        near, far = spec.offsets[slot]
        near_query, far_query = _resolve(units, near, index), _resolve(units, far, index)
        defined = near_query.defined & far_query.defined
        use = index[defined]
        mid_near = (values[near_query.a_index[defined]] + values[near_query.b_index[defined]]) / 2
        mid_far = (values[far_query.a_index[defined]] + values[far_query.b_index[defined]]) / 2
        return defined, units.side[use].astype(np.float64) * fields.bps(mid_near, mid_far)

    def _feed_one(self, state: _SpecState, seen: _LegWindow) -> None:
        """One spec, one window: the units that enter it, their counts, histograms and pending values."""
        spec, mask = state.spec, state.spec.mask
        keep = seen.listed & np.isin(seen.cls, list(spec.classes))
        keep &= self._passes_mask(mask, seen)
        # `no_usd` and `usd_not_finite` count the units before the USD band, so a banded spec and the same spec without
        # the band report one count
        state.no_usd += int((keep & seen.no_usd).sum())
        state.usd_not_finite += int((keep & seen.not_finite).sum())
        if mask.usd_band is not None:
            low, high = mask.usd_band
            keep &= (seen.weight > 0) & (seen.weight >= low) & (seen.weight < high)
        picked = np.flatnonzero(keep)
        if len(picked) == 0:
            return
        r_week, r_market, r_inverse = _row_index(seen.week[picked], seen.market[picked])
        n_rows = len(r_week)
        n_def = [np.zeros(n_rows, dtype=np.int64) for _ in SLOT_CLASSES]
        n_undef = [np.zeros(n_rows, dtype=np.int64) for _ in SLOT_CLASSES]
        parts = []
        for slot, code in enumerate(spec.classes):
            of_class = seen.cls[picked] == code
            at = picked[of_class]
            if len(at) == 0:
                continue
            defined, raw = self._slot_values(spec, slot, seen, seen.judged[at])
            in_row = r_inverse[of_class]
            n_def[slot] = np.bincount(in_row[defined], minlength=n_rows)
            n_undef[slot] = np.bincount(in_row[~defined], minlength=n_rows)
            ok = at[defined]
            if len(ok) == 0:
                continue
            value, _ = clip_values(raw)
            if spec.hist:
                self._add_hist(state, slot, seen.week[ok], value)
            index = seen.judged[ok]
            part = {
                "week": seen.week[ok],
                "market": seen.market[ok],
                "minute": seen.units.minute[index].astype(np.int64),
                "slot": np.full(len(ok), slot, dtype=np.int8),
                "x": seen.x[ok],
                "id": seen.window.prints.id[seen.units.print_index[index]].astype(np.int64),
                "value": value,
            }
            if spec.weight == WEIGHT_USD:
                part["amount"] = seen.weight[ok]
            parts.append(part)
        for i in range(n_rows):
            row = state.leg.row(int(r_week[i]), int(r_market[i]))
            row.n_def_a += int(n_def[SLOT_Z][i])
            row.n_def_b += int(n_def[SLOT_P][i])
            row.n_undef_a += int(n_undef[SLOT_Z][i])
            row.n_undef_b += int(n_undef[SLOT_P][i])
        state.leg.add_pending(parts)

    @staticmethod
    def _add_hist(state: _SpecState, slot: int, weeks: np.ndarray, clipped: np.ndarray) -> None:
        """Add the clipped values of the defined units of a slot to its histogram, week by week."""
        bins = estimate.bin_index(clipped)
        for week in np.unique(weeks).tolist():
            found = np.bincount(bins[weeks == week], minlength=estimate.bin_count()).astype(np.int64)
            have = state.hist[slot].get(int(week))
            state.hist[slot][int(week)] = found if have is None else have + found

    def _count_accounts(self, name: str, units: skeleton.MUnits | skeleton.TUnits) -> None:
        """Rule 10 (h): the judged units of each counted class, in a market-week of the leg's set, by account code."""
        assert (
            self.account_sets is not None and self.account_counts is not None and self.config.account_index is not None
        )
        judged = np.flatnonzero(units.judged)
        if len(judged) == 0:
            return
        week_of_unit = units.week[judged].astype(np.int64)
        market_of_unit = units.market[judged].astype(np.int64)
        u_week, u_market, inverse = _row_index(week_of_unit, market_of_unit)
        wanted = self.account_sets[name]
        row_listed = np.array([(int(u_market[i]), int(u_week[i])) in wanted for i in range(len(u_week))], dtype=bool)
        listed = row_listed[inverse]
        cls, code = units.cls[judged].astype(np.int64), units.code[judged].astype(np.int64)
        size = len(self.config.account_index)
        for class_code in COUNTED_CLASSES:
            chosen = listed & (cls == class_code)
            if chosen.any():
                self.account_counts[name][fields.CLASS_LABELS[class_code]] += np.bincount(code[chosen], minlength=size)

    def spec_sums(self, state: _SpecState) -> SpecSums:
        """The sums, histograms and counts of one spec after the walk."""
        assert self.eligible is not None
        hists: list[estimate.Hist | None] = []
        for slot in range(state.slots):
            if not state.spec.hist:
                hists.append(None)
                continue
            weeks = sorted(state.hist[slot])
            counts = (
                np.stack([state.hist[slot][week] for week in weeks])
                if weeks
                else np.zeros((0, estimate.bin_count()), dtype=np.int64)
            )
            hists.append(estimate.Hist(week=np.array(weeks, dtype=np.int64), counts=counts))
        return SpecSums(
            name=state.spec.name,
            sums=_sums_of(state.leg.rows, self.eligible),
            hist=tuple(hists),
            no_usd=state.no_usd,
            usd_not_finite=state.usd_not_finite,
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
    specs: Sequence[ViewSpec] | None = None,
    accounts: Mapping[str, AbstractSet[tuple[int, int]]] | None = None,
) -> PassResult:
    """One pass over the day list through `skeleton.walk`: the return-free pass (`source=None`, `eligible=None`) or the
    priced pass (both given, `config.market_scope` perp). `eligible` maps `(market id, week)` to `S*_kv`, the week
    being the day number of its Monday. Keyword-only after `config`, so a later part adds arguments without changing a
    call.

    `specs` (Part A1c, a priced pass only, so `source` is required) is the list of views of rule 10: `views` of the
    result holds one `SpecSums` per spec. `accounts` maps each leg of `lock.LEGS` to the set of `(market, week)` keys of
    its eligible market-weeks of kept weeks, and needs `config.account_index`: `accounts` of the result holds the
    per-account unit counts of rule 10 (h), in both passes. Every refusal comes before the walk and its text holds no
    value of the data. Neither argument changes a byte of what the pass gives without them."""
    checked = _check_arguments(config, eligible, source)
    if specs is not None and source is None:
        raise ValueError("specs need a price source: the return-free pass takes none")
    listed = _check_specs(specs, config) if specs is not None else ()
    account_sets = _check_accounts(accounts, config) if accounts is not None else None
    day_list = list(days)
    state = _Pass(config, day_list, checked, source, listed, account_sets)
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
        views={s.spec.name: state.spec_sums(s) for s in state.states} if specs is not None else None,
        accounts=AccountCounts(counts=state.account_counts) if state.account_counts is not None else None,
    )
