"""Shared helpers of the Part A1b tests of horizon.zf1.accumulate (fills, price books, a scenario that writes the
day files once and runs both passes, row readers and the independent value formulas). No test lives here.

THE FORMULAS are written here with `math.log`, never by calling `accumulate`, `fields.bps` or `estimate.cell_values`:
`m_value` is rule 5 (`m_j = -s_j x bps(mid, p_j)`) and `g_value` is rule 6 (`g_e = s_e x bps(p_e, mid)`).

THE BLOCKS keep the references of a hand test simple. An M block at `t0` holds its units at `t0` to `t0 + 40 ms`
and two reference prints of class OTHER at `t0 + 0.8 s` (side +1, price `a`) and `t0 + 0.9 s` (side -1, price `b`):
the reference of every unit at `x + 1 s` is those two prints, so `mid = (a + b) / 2`, and at `x - 300 ms` nothing is
there. A T block at `t0` holds two reference prints at `t0` (side +1, price `a`) and `t0 + 0.1 s` (side -1, price
`b`) and its events at `t0 + 0.5 s` to `t0 + 0.6 s`: the reference of every event at `x - 300 ms` and at
`x - 140 ms` is those two prints, so `mid = (a + b) / 2` for both holds, and the events' own prints are never a
reference. Blocks of one market are at least a minute apart.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from horizon.zf1 import accumulate
from tests.test_horizon_zf1_a1_skeleton_support import TYPES, day_number, make_config, micros, pr, write_files

D0 = dt.date(2025, 1, 19)  # a Sunday: the day before SPAN_FIRST, a reference-only file
D1 = dt.date(2025, 1, 20)  # a Monday, SPAN_FIRST
D2 = dt.date(2025, 1, 21)
D3 = dt.date(2025, 1, 22)
B = micros(D1, 12)
S = 1_000_000  # one second in microseconds
W1 = day_number(D1)  # the week of D1, D2 and D3
# the classes of `fields.CLASS_LABELS`, by their maker or taker fee value in the sets file of the tests
FEE_Z, FEE_P, FEE_PLUS, FEE_ADV, FEE_OTHER = 0, 20, 50, 7, 99


@dataclass
class Fill:
    """One print: the file (day) it is written to, its id, its event clock in microseconds, its price and the other
    arguments of `pr` (market, side, maker_fee, taker_fee, order, maker, taker)."""

    day: dt.date
    id: int
    x: int
    price: float | None
    kw: dict[str, Any] = field(default_factory=dict)


def fill(day: dt.date, id_: int, x: int, price: float | None, **kw: Any) -> Fill:
    return Fill(day, id_, x, price, kw)


def split(
    fills: Iterable[Fill],
) -> tuple[dict[dt.date, list[dict[str, Any]]], dict[dt.date, dict[tuple[int, int], Any]]]:
    """The rows of each day file and the prices of each day by `(market, id)`. A fill that names no fee value is of
    class OTHER on both sides, so it enters no cell of either leg."""
    rows: dict[dt.date, list[dict[str, Any]]] = {}
    prices: dict[dt.date, dict[tuple[int, int], Any]] = {}
    for f in fills:
        kw = {"maker_fee": FEE_OTHER, "taker_fee": FEE_OTHER, **f.kw}
        rows.setdefault(f.day, []).append(pr(f.day, f.id, f.x, **kw))
        prices.setdefault(f.day, {})[(kw.get("market", 1), f.id)] = f.price
    return rows, prices


def file_prices(rows: list[tuple[int, int, float | None]]) -> accumulate.FilePrices:
    """A `FilePrices` from `(market, id, value)` rows (a value of None is a null)."""
    count = len(rows)
    return accumulate.FilePrices(
        market=np.array([r[0] for r in rows], dtype=np.int64),
        id=np.array([r[1] for r in rows], dtype=np.int64),
        value=np.array([math.nan if r[2] is None else r[2] for r in rows], dtype=np.float64),
        value_null=np.array([r[2] is None for r in rows], dtype=bool),
        amount=np.zeros(count, dtype=np.float64),
        amount_null=np.zeros(count, dtype=bool),
    )


class Book:
    """A price source: the values of each day by `(market, id)`. It records the days it was asked for."""

    def __init__(self, prices: Mapping[dt.date, Mapping[tuple[int, int], Any]]) -> None:
        self.prices = prices
        self.calls: list[dt.date] = []

    def __call__(self, day: dt.date) -> accumulate.FilePrices:
        self.calls.append(day)
        return file_prices([(m, i, v) for (m, i), v in sorted(self.prices.get(day, {}).items())])


class Scenario:
    """Day files written once under `tmp_path`, a config, and both kinds of pass over them."""

    def __init__(
        self,
        tmp_path: Path,
        fills: Iterable[Fill],
        *,
        types: Mapping[int, str] = TYPES,
        days: list[dt.date] | None = None,
        **override: Any,
    ) -> None:
        rows, self.prices = split(fills)
        self.root = tmp_path / "archive"
        write_files(self.root, rows)
        self.config = make_config(tmp_path, **override)
        self.types = types
        self.days = sorted(rows) if days is None else list(days)

    def free(self) -> accumulate.PassResult:
        return accumulate.run_pass(self.root, self.types, self.days, self.config)

    def priced(
        self,
        eligible: Mapping[tuple[int, int], float],
        source: Callable[[dt.date], accumulate.FilePrices] | None = None,
    ) -> accumulate.PassResult:
        book = Book(self.prices) if source is None else source
        return accumulate.run_pass(self.root, self.types, self.days, self.config, eligible=eligible, source=book)


# ---------------------------------------------------------------- blocks


def block(
    day: dt.date,
    t0: int,
    *,
    ref_id: int,
    a: float,
    b: float,
    units: Iterable[tuple[int, int, int, int, float]],
    market: int = 1,
) -> list[Fill]:
    """An M block. `units` are `(id, milliseconds after t0 (at most 40), side, maker fee value, price)`."""
    out = [fill(day, i, t0 + ms * 1000, p, market=market, side=s, maker_fee=fee) for i, ms, s, fee, p in units]
    out.append(fill(day, ref_id, t0 + 800_000, a, market=market, side=1))
    out.append(fill(day, ref_id + 1, t0 + 900_000, b, market=market, side=-1))
    return out


def t_block(
    day: dt.date,
    t0: int,
    *,
    ref_id: int,
    a: float,
    b: float,
    events: Iterable[tuple[int, int, int, int, float]],
    market: int = 1,
) -> list[Fill]:
    """A T block. `events` are `(id, milliseconds after t0 (500 to 600), side, taker fee value, price)`."""
    out = [fill(day, i, t0 + ms * 1000, p, market=market, side=s, taker_fee=fee) for i, ms, s, fee, p in events]
    out.append(fill(day, ref_id, t0, a, market=market, side=1))
    out.append(fill(day, ref_id + 1, t0 + 100_000, b, market=market, side=-1))
    return out


# ---------------------------------------------------------------- the independent formulas


def m_value(side: int, mid: float, price: float) -> float:
    """Rule 5: `m_j = -s_j x 10,000 x ln(mid / p_j)`."""
    return -side * 10_000.0 * math.log(mid / price)


def g_value(side: int, price: float, mid: float) -> float:
    """Rule 6: `g_e = s_e x 10,000 x ln(p_e / mid)`."""
    return side * 10_000.0 * math.log(price / mid)


def clip(value: float, limit: float = 50.0) -> float:
    return max(-limit, min(limit, value))


# ---------------------------------------------------------------- readers


def tally_row(tally: accumulate.Tally, leg: str, week: int, market: int) -> dict[str, Any]:
    """The row of a tally for a `(week, market)` as a dict, for one leg."""
    keys = list(zip(tally.week.tolist(), tally.market.tolist(), strict=True))
    i = keys.index((week, market))
    legs = tally.legs[leg]
    return {
        "judged_prints": int(tally.judged_prints[i]),
        "covered": int(tally.covered[i]),
        "n_def_a": int(legs.n_def_a[i]),
        "n_def_b": int(legs.n_def_b[i]),
        "n_undef_a": int(legs.n_undef_a[i]),
        "n_undef_b": int(legs.n_undef_b[i]),
        "cells": int(legs.cells[i]),
        "units_by_class": legs.units_by_class[i].tolist(),
        "w_sum": float(legs.w_sum[i]),
    }


def sums_row(sums: Any, week: int, market: int) -> dict[str, Any]:
    """The row of an `estimate.Sums` for a `(week, market)` as a dict."""
    keys = list(zip(sums.week.tolist(), sums.market.tolist(), strict=True))
    i = keys.index((week, market))
    names = (
        "sum_wd",
        "sum_w",
        "cells",
        "s_star",
        "n_def_a",
        "n_def_b",
        "n_undef_a",
        "n_undef_b",
        "sum_clip_a",
        "sum_clip_b",
    )
    return {name: getattr(sums, name)[i].item() for name in names}


def same_array(a: np.ndarray, b: np.ndarray) -> bool:
    """Byte equality of two arrays (dtype, shape and bytes)."""
    return a.dtype == b.dtype and a.shape == b.shape and a.tobytes() == b.tobytes()


def tally_arrays(tally: accumulate.Tally) -> list[np.ndarray]:
    out = [tally.week, tally.market, tally.judged_prints, tally.covered]
    for leg in sorted(tally.legs):
        legs = tally.legs[leg]
        out += [
            legs.n_def_a,
            legs.n_def_b,
            legs.n_undef_a,
            legs.n_undef_b,
            legs.cells,
            legs.units_by_class,
            legs.w_sum,
        ]
    return out


def sums_arrays(sums: Any) -> list[np.ndarray]:
    return [
        sums.week,
        sums.market,
        sums.sum_wd,
        sums.sum_w,
        sums.cells,
        sums.s_star,
        sums.n_def_a,
        sums.n_def_b,
        sums.n_undef_a,
        sums.n_undef_b,
        sums.sum_clip_a,
        sums.sum_clip_b,
    ]


def assert_same_arrays(left: list[np.ndarray], right: list[np.ndarray]) -> None:
    assert len(left) == len(right)
    for i, (a, b) in enumerate(zip(left, right, strict=True)):
        assert same_array(a, b), i
