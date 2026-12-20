"""Shared helpers of the Part A1c tests of horizon.zf1.accumulate (view specs, their sums, histograms and USD amounts,
and the account counts). No test lives here.

THE TAKER-EVENT BLOCK (`t_event`). An event at `x` is preceded by six reference prints of its market (class OTHER on
both sides) at `x - 700 ms` (+1, 10,000), `x - 650 ms` (-1, 10,004), `x - 450 ms` (+1, 10,010), `x - 400 ms` (-1,
10,012), `x - 200 ms` (+1, 10,020) and `x - 100 ms` (-1, 10,024). The reference of the event at each query offset is the
last print of each side at or before `x + offset` (fresh within five seconds), so the mids are:
- offset -1 microsecond: 10,020 and 10,024, mid 10,022 (`MID_NEAR`),
- offset -140 ms: 10,020 and 10,012 (the -1 print at `x - 100 ms` is later than the query), mid 10,016 (`MID_140`),
- offset -300 ms: 10,010 and 10,012, mid 10,011 (`MID_300`),
- offset -600 ms: 10,000 and 10,004, mid 10,002 (`MID_600`).
Events of one market are at least two seconds apart, so the references of one never serve another. The prices sit near
10,000, so one price unit is about one bp and a value stays inside the clip unless a test wants it clipped.

THE AMOUNTS. `AmountBook` is a price source with real amounts (the A1b helper sets every amount to 0.0): an amount by
`(market, id)`, a null flag with the amount stored under it, and a default.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Callable, Iterable, Mapping
from typing import Any

import numpy as np

from horizon.zf1 import accumulate, estimate, lock
from tests.test_horizon_zf1_a1b_support import (
    Fill,
    Scenario,
    assert_same_arrays,
    fill,
    sums_arrays,
    sums_row,
    tally_arrays,
)

APPROX = {"rel": 1e-12, "abs": 1e-9}
REF_PRICES = (10_000, 10_004, 10_010, 10_012, 10_020, 10_024)
REF_SIDES = (1, -1, 1, -1, 1, -1)
REF_BEFORE_US = (700_000, 650_000, 450_000, 400_000, 200_000, 100_000)
MID_NEAR = 10_022.0
MID_140 = 10_016.0
MID_300 = 10_011.0
MID_600 = 10_002.0
# the built offsets of a config with the extras the tests below ask for
T_OWN = (-300_000, -140_000)
M_OWN = (lock.H_US, lock.H_US)


class Ids:
    """Fresh print ids from one counter, so that no `(market, id)` pair repeats in a fixture."""

    def __init__(self) -> None:
        self.last = 0

    def take(self, count: int) -> int:
        """The first of `count` fresh consecutive ids."""
        first = self.last + 1
        self.last += count
        return first


def t_event(
    ids: Ids,
    day: dt.date,
    x: int,
    *,
    price: float,
    side: int,
    fee: int,
    prints: int = 1,
    market: int = 1,
    refs: bool = True,
) -> tuple[list[Fill], list[int]]:
    """A taker event at `x` of `prints` prints (one taker order, one clock, all of `side` and `price`, taker fee value
    `fee`) with the six reference prints before it. Returns the fills and the ids of the event's prints."""
    out: list[Fill] = []
    if refs:
        first = ids.take(len(REF_PRICES))
        for k, (ref_price, ref_side, before) in enumerate(zip(REF_PRICES, REF_SIDES, REF_BEFORE_US, strict=True)):
            out.append(fill(day, first + k, x - before, ref_price, market=market, side=ref_side))
    first = ids.take(prints)
    event_ids = list(range(first, first + prints))
    for id_ in event_ids:
        out.append(fill(day, id_, x, price, market=market, side=side, taker_fee=fee, order=8_000_000 + first))
    return out, event_ids


class AmountBook:
    """A price source whose files carry real amounts. `prices` is `Scenario.prices` (day to `{(market, id): price}`).
    The amount of a row is, in this order: `nulls[(market, id)]` with the null flag set (the number stored under the
    flag, which no code may read), `amounts[(market, id)]`, `amount_fn(market, id)` (None is a null with NaN under it),
    else `default`. It records the days it was asked for."""

    def __init__(
        self,
        prices: Mapping[dt.date, Mapping[tuple[int, int], Any]],
        *,
        amounts: Mapping[tuple[int, int], float] | None = None,
        nulls: Mapping[tuple[int, int], float] | None = None,
        amount_fn: Callable[[int, int], float | None] | None = None,
        default: float = 1_000.0,
    ) -> None:
        self.prices = prices
        self.amounts = dict(amounts or {})
        self.nulls = dict(nulls or {})
        self.amount_fn = amount_fn
        self.default = default
        self.calls: list[dt.date] = []

    def stored(self, key: tuple[int, int]) -> tuple[float, bool]:
        if key in self.nulls:
            return self.nulls[key], True
        if key in self.amounts:
            return self.amounts[key], False
        if self.amount_fn is not None:
            value = self.amount_fn(*key)
            return (math.nan, True) if value is None else (value, False)
        return self.default, False

    def __call__(self, day: dt.date) -> accumulate.FilePrices:
        self.calls.append(day)
        rows = sorted(self.prices.get(day, {}).items())
        stored = [self.stored(key) for key, _ in rows]
        return accumulate.FilePrices(
            market=np.array([key[0] for key, _ in rows], dtype=np.int64),
            id=np.array([key[1] for key, _ in rows], dtype=np.int64),
            value=np.array([math.nan if value is None else value for _, value in rows], dtype=np.float64),
            value_null=np.array([value is None for _, value in rows], dtype=bool),
            amount=np.array([amount for amount, _ in stored], dtype=np.float64),
            amount_null=np.array([null for _, null in stored], dtype=bool),
        )


def run_with(
    scenario: Scenario,
    eligible: Mapping[tuple[int, int], float],
    source: Callable[[dt.date], accumulate.FilePrices],
    **kwargs: Any,
) -> accumulate.PassResult:
    """The priced pass of a scenario with any of the new keyword arguments of `run_pass`."""
    return accumulate.run_pass(
        scenario.root, scenario.types, scenario.days, scenario.config, eligible=eligible, source=source, **kwargs
    )


def run_free(scenario: Scenario, **kwargs: Any) -> accumulate.PassResult:
    """The return-free pass of a scenario with any of the new keyword arguments of `run_pass`."""
    return accumulate.run_pass(scenario.root, scenario.types, scenario.days, scenario.config, **kwargs)


def spec(
    name: str,
    leg: str = "T",
    *,
    kind: str = estimate.KIND_DIFFERENCE,
    classes: tuple[int, ...],
    offsets: tuple[Any, ...] | None = None,
    value: str = accumulate.VALUE_OWN,
    weight: str = accumulate.WEIGHT_FILL,
    mask: accumulate.UnitMask | None = None,
    hist: bool = False,
) -> accumulate.ViewSpec:
    """A `ViewSpec` with the judged offsets of the leg as the default `offsets` (leg M `(H, H)`, leg T `-d_z` and the
    hold of `T_OWN`, the one hold of this fixture's default config, for a difference), and the offset of the first slot
    alone for a level. The offsets of leg T in a run are `-d_z` and each distinct hold of `d_p_by_fee`."""
    chosen = offsets
    if chosen is None:
        chosen = M_OWN if leg == "M" else T_OWN
        if kind == estimate.KIND_LEVEL:
            chosen = chosen[:1]
    return accumulate.ViewSpec(
        name=name,
        leg=leg,
        kind=kind,
        classes=classes,
        value=value,
        offsets=chosen,
        weight=weight,
        mask=mask if mask is not None else accumulate.UnitMask(),
        hist=hist,
    )


# ---------------------------------------------------------------- readers and equalities


def view_row(result: accumulate.PassResult, name: str, week: int, market: int) -> dict[str, Any]:
    """The row of a spec's `Sums` for a `(week, market)` as a dict."""
    assert result.views is not None
    return sums_row(result.views[name].sums, week, market)


def kept_units(result: accumulate.PassResult, name: str) -> int:
    """The units a spec holds: the defined and undefined units of both slots over its rows."""
    assert result.views is not None
    sums = result.views[name].sums
    return int(sums.n_def_a.sum() + sums.n_def_b.sum() + sums.n_undef_a.sum() + sums.n_undef_b.sum())


def slot_units(result: accumulate.PassResult, name: str) -> tuple[int, int]:
    """The units of slot a and of slot b of a spec, defined or not."""
    assert result.views is not None
    sums = result.views[name].sums
    return int(sums.n_def_a.sum() + sums.n_undef_a.sum()), int(sums.n_def_b.sum() + sums.n_undef_b.sum())


def hist_arrays(hists: Iterable[estimate.Hist | None]) -> list[np.ndarray]:
    out: list[np.ndarray] = []
    for hist in hists:
        if hist is not None:
            out += [hist.week, hist.counts]
    return out


def assert_same_spec_sums(left: accumulate.SpecSums, right: accumulate.SpecSums) -> None:
    """Byte equality of two `SpecSums`: the name, the sums, the histograms (None where None) and the two counts."""
    assert left.name == right.name
    assert_same_arrays(sums_arrays(left.sums), sums_arrays(right.sums))
    assert len(left.hist) == len(right.hist)
    assert [h is None for h in left.hist] == [h is None for h in right.hist]
    assert_same_arrays(hist_arrays(left.hist), hist_arrays(right.hist))
    assert (left.no_usd, left.usd_not_finite) == (right.no_usd, right.usd_not_finite)


def assert_same_pass(left: accumulate.PassResult, right: accumulate.PassResult) -> None:
    """Everything the A1b pass returns, byte for byte: the tally, the judged sums of both legs, `clipped`,
    `outside_eligible`, the jump record, `skeleton_counts` and `complete`."""
    assert_same_arrays(tally_arrays(left.tally), tally_arrays(right.tally))
    assert left.tally.market_scope == right.tally.market_scope
    assert (left.sums is None) == (right.sums is None)
    if left.sums is not None and right.sums is not None:
        for leg in lock.LEGS:
            assert_same_arrays(sums_arrays(left.sums[leg]), sums_arrays(right.sums[leg]))
    assert left.clipped == right.clipped
    assert left.outside_eligible == right.outside_eligible
    assert left.jumps == right.jumps
    assert left.skeleton_counts.as_dict() == right.skeleton_counts.as_dict()
    assert left.complete == right.complete
