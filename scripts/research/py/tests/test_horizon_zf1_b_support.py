"""Shared helpers of the Part B tests of horizon.zf1 (hand-made `Sums` and independent loops). No test lives here.

Every expected value in the Part B tests comes from the plain Python loops of this file or from `fractions.Fraction`,
never from the function under test.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

import numpy as np

from horizon.zf1.estimate import Sums

W0 = 20_090  # a day number, the first week of the hand-made data (only the order of the weeks matters)

INT_DEFAULTS = ("week", "market", "cells", "n_def_a", "n_def_b", "n_undef_a", "n_undef_b")
FLOAT_DEFAULTS = {"sum_wd": 0.0, "sum_w": 0.0, "s_star": 1.0, "sum_clip_a": 0.0, "sum_clip_b": 0.0}


def week(k: int) -> int:
    """The day number of the k-th week of the hand-made data."""
    return W0 + 7 * k


def row(
    week_: int, market: int, sum_wd: float = 0.0, sum_w: float = 0.0, cells: int = 0, s_star: float = 1.0, **extra: Any
) -> dict[str, Any]:
    """One row of a `Sums` as a dict. `extra` sets any other column (counts of defined and undefined units, clips)."""
    out: dict[str, Any] = {
        "week": week_,
        "market": market,
        "sum_wd": sum_wd,
        "sum_w": sum_w,
        "cells": cells,
        "s_star": s_star,
    }
    out.update(extra)
    return out


def make_sums(rows: Sequence[Mapping[str, Any]]) -> Sums:
    """A `Sums` from row dicts, in the order given. A column a row does not set is 0 (`s_star` is 1.0)."""
    columns: dict[str, np.ndarray] = {}
    for name in INT_DEFAULTS:
        columns[name] = np.array([r.get(name, 0) for r in rows], dtype=np.int64)
    for name, default in FLOAT_DEFAULTS.items():
        columns[name] = np.array([r.get(name, default) for r in rows], dtype=np.float64)
    return Sums(**columns)


def uniform_weeks(values: Sequence[float], cells: int = 5000, market: int = 1, first: int = 0) -> list[dict[str, Any]]:
    """One row per week for a market, with `cells` usable cells, weight `cells` and week value `v` (`s_star` 1.0, so
    with `s_ref` 1.0 the week value of each row is `v`). Both classes hold `cells` defined units, none undefined."""
    return [
        row(
            week(first + k),
            market,
            sum_wd=cells * v,
            sum_w=float(cells),
            cells=cells,
            n_def_a=cells,
            n_def_b=cells,
        )
        for k, v in enumerate(values)
    ]


def loop_week_values(
    rows: Iterable[Mapping[str, Any]],
    s_ref: float,
    markets: Iterable[int] | None = None,
    plain: bool = False,
    equal_weight: bool = False,
) -> list[float]:
    """The week values of rule 7 item 3 (or the equal-weight and plain-bps variants of rule 10) by loops over rows, in
    date order, for the weeks in which some row has a usable cell."""
    allowed = None if markets is None else set(markets)
    num: dict[int, float] = {}
    den: dict[int, float] = {}
    for r in rows:
        if allowed is not None and r["market"] not in allowed:
            continue
        if r["cells"] == 0:
            continue
        scaled = r["sum_wd"] if plain else r["sum_wd"] * s_ref / r["s_star"]
        if equal_weight:
            num[r["week"]] = num.get(r["week"], 0.0) + scaled / r["sum_w"]
            den[r["week"]] = den.get(r["week"], 0.0) + 1.0
        else:
            num[r["week"]] = num.get(r["week"], 0.0) + scaled
            den[r["week"]] = den.get(r["week"], 0.0) + r["sum_w"]
    return [num[w] / den[w] for w in sorted(num)]


def loop_estimate(u: Sequence[float]) -> dict[str, float]:
    """theta, sd (ddof 1), r (about theta, as the text writes it), r_plus and SE by plain loops."""
    n = len(u)
    theta = sum(u) / n
    sd = math.sqrt(sum((x - theta) ** 2 for x in u) / (n - 1))
    num = sum((u[i] - theta) * (u[i - 1] - theta) for i in range(1, n))
    den = sum((x - theta) ** 2 for x in u)
    r = num / den
    r_plus = min(max(r, 0.0), 0.8)
    se = sd / math.sqrt(n) * math.sqrt((1 + r_plus) / (1 - r_plus))
    return {"theta": theta, "sd": sd, "r": r, "r_plus": r_plus, "se": se}


# Three weeks, three markets with different spreads. The row of market 3 in week 1 has no usable cell.
S_REF_A = 1.5
KEPT_A = [week(0), week(1), week(2)]
ROWS_A = [
    row(week(0), 1, sum_wd=10.0, sum_w=5.0, cells=5, s_star=1.0),
    row(week(0), 2, sum_wd=6.0, sum_w=2.0, cells=2, s_star=2.0),
    row(week(0), 3, sum_wd=9.0, sum_w=3.0, cells=3, s_star=3.0),
    row(week(1), 1, sum_wd=9.0, sum_w=4.0, cells=4, s_star=1.0),
    row(week(1), 2, sum_wd=9.0, sum_w=3.0, cells=3, s_star=2.0),
    row(week(1), 3, sum_wd=0.0, sum_w=0.0, cells=0, s_star=3.0),
    row(week(2), 1, sum_wd=14.0, sum_w=7.0, cells=7, s_star=1.0),
    row(week(2), 2, sum_wd=4.0, sum_w=2.0, cells=2, s_star=2.0),
    row(week(2), 3, sum_wd=14.0, sum_w=4.0, cells=4, s_star=3.0),
]
