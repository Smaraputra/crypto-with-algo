"""The second build of T1's daily series, pure arithmetic on arrays (build brief 46).

SANDBOX, exploration, no claim. This module rebuilds, from the bars of one coin and the stored trades of one line, the
two daily series that the scan reads for every line of the closed T1 run: the net series and the drift-free series.
It takes a different route from the scan's own builder. Positions come from a difference array over times, returns
come from the bars alone, and no stored bar index and no stored entry price enters. It scores no configuration, names
no candidate and states no count of trials. Nothing in it can revive, re-score or nominate a cell of the closed run.

The only imports are numpy and the standard library, so that nothing of the scan's arithmetic is shared.

Definitions, for the bars of one coin indexed 0 to n - 1 in the order given, with `day(t) = t // DAY_MS * DAY_MS`:

1. The own return of a bar is `opens[j + 1] / opens[j] - 1`, and for the last bar `closes[n - 1] / opens[n - 1] - 1`.
   `m` is the plain mean of these over all bars. A missing bar is not filled.
2. A trade enters at the bar whose open time is its entry time. It holds the bars from there to its last held bar:
   the last bar for the kind `end`, its exit bar for an intrabar exit and the bar before its exit bar otherwise.
3. A trade that holds no bar is empty. It still pays its costs.
4. The position of a bar is the sum of the signs of the trades that hold it. Trades are additive on a bar.
5. A bar earns position times own return, with one correction per intrabar exit: on its exit bar that trade earns
   `sign * (exit_price / open - 1)` in place of `sign * own return`.
6. The drift-free term takes `m * position` off each bar.
7. Every trade pays one cost on its entry bar. A trade of a kind other than `end` pays one on its exit bar. A trade of
   the kind `end` pays a second one on the last bar only on a baseline line.
8. A funding row, rounded to the hour with half hours up, is paid by every trade whose entry lies before it and whose
   exit lies at or after it. A row that no trade covers books nothing and adds no day.
9. A day holds the sum of the terms less the costs of the bars that open on it, less the funding booked on it.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

DAY_MS = 86_400_000
HOUR_MS = 3_600_000
KINDS = ("time", "signal", "stop", "target", "trail", "end")
KIND_END = "end"
PRICE_REL_TOL = 1e-12
COUNT_KEYS = ("trades", "emptyTrades", "overlapBars", "entryPriceMismatch", "exitPriceMismatch")


@dataclass(frozen=True)
class CoinSeries:
    """The daily series of one coin on one line.

    `days` are the UTC day starts in ms (ascending), `net` and `net_free` the daily values on those days, `held_days`
    the days with at least one bar held, and `counts` the five counts of `COUNT_KEYS`.
    """

    days: np.ndarray
    net: np.ndarray
    net_free: np.ndarray
    held_days: np.ndarray
    counts: dict[str, int]


@dataclass(frozen=True)
class LineSeries:
    """The daily series of one line: the mean over its coins of the net and of the drift-free series."""

    days: np.ndarray
    values: np.ndarray
    drift_free: np.ndarray
    held_coin_days: int
    counts: dict[str, int]


def _vector(name: str, values: Any) -> np.ndarray:
    array = np.asarray(values)
    if array.ndim != 1:
        raise ValueError(f"{name} must be one-dimensional")
    return array


def _ints(name: str, values: Any) -> np.ndarray:
    """A one-dimensional int64 array of whole numbers (an empty array of any type is empty), else `ValueError`."""
    array = _vector(name, values)
    if array.size == 0:
        return np.empty(0, dtype=np.int64)
    if array.dtype.kind not in "iu":
        raise ValueError(f"{name} must hold whole numbers")
    return array.astype(np.int64)


def _floats(name: str, values: Any) -> np.ndarray:
    """A one-dimensional float64 array of numbers, else `ValueError`. Non-finite entries are left for the caller."""
    array = _vector(name, values)
    if array.size == 0:
        return np.empty(0, dtype=np.float64)
    if array.dtype.kind not in "iuf":
        raise ValueError(f"{name} must hold numbers")
    return array.astype(np.float64)


def _flags(name: str, values: Any) -> np.ndarray:
    array = _vector(name, values)
    if array.size == 0:
        return np.empty(0, dtype=bool)
    if array.dtype.kind != "b":
        raise ValueError(f"{name} must hold booleans")
    return array.astype(bool)


def _kinds(values: Sequence[str]) -> np.ndarray:
    items = list(values)
    if not all(isinstance(item, str) for item in items):
        raise ValueError("a kind is not text")
    return np.array(items, dtype=str)


def _positive(name: str, array: np.ndarray) -> None:
    if not bool(np.all(np.isfinite(array))) or not bool(np.all(array > 0.0)):
        raise ValueError(f"{name} must be finite and above zero")


def rebuild_coin(
    open_time: Any,
    opens: Any,
    closes: Any,
    step_ms: int,
    sign: Any,
    entry_time: Any,
    exit_time: Any,
    entry_price: Any,
    exit_price: Any,
    intrabar: Any,
    kind: Sequence[str],
    cost: float,
    control: bool,
    funding_time: Any,
    funding_rate: Any,
) -> CoinSeries:
    """The daily net and drift-free series of one coin on one line, from its bars and its trades.

    `open_time`, `opens` and `closes` are the bars of the coin (n of them, n at least 1, strictly increasing open
    times, finite prices above zero), `step_ms` the bar length. `sign`, `entry_time`, `exit_time`, `entry_price`,
    `exit_price`, `intrabar` and `kind` are the trades of the line on this coin, one entry per trade, `cost` the cost of
    one side as a fraction, `control` true for a baseline line, and `funding_time` and `funding_rate` the funding rows
    of the coin. Raises `ValueError` on any input the brief refuses, with a message that shows no value.
    """
    times = _ints("open_time", open_time)
    bar_open = _floats("opens", opens)
    bar_close = _floats("closes", closes)
    bar_count = len(times)
    if bar_count == 0:
        raise ValueError("the coin has no bars")
    if len(bar_open) != bar_count or len(bar_close) != bar_count:
        raise ValueError("the bar arrays have different lengths")
    if isinstance(step_ms, bool) or not isinstance(step_ms, int | np.integer) or step_ms <= 0:
        raise ValueError("the bar length must be a whole number above zero")
    step = int(step_ms)
    if bar_count > 1 and not bool(np.all(np.diff(times) > 0)):
        raise ValueError("the open times are not strictly increasing")
    _positive("opens", bar_open)
    _positive("closes", bar_close)
    cost_side = float(cost)
    if not math.isfinite(cost_side) or cost_side < 0.0:
        raise ValueError("the cost must be finite and not below zero")
    on_baseline = bool(control)

    sides = _ints("sign", sign)
    entered = _ints("entry_time", entry_time)
    exited = _ints("exit_time", exit_time)
    entry_fill = _floats("entry_price", entry_price)
    exit_fill = _floats("exit_price", exit_price)
    inside = _flags("intrabar", intrabar)
    kinds = _kinds(kind)
    trade_count = len(sides)
    if any(len(array) != trade_count for array in (entered, exited, entry_fill, exit_fill, inside, kinds)):
        raise ValueError("the trade arrays have different lengths")
    if bool(np.any(np.abs(sides) != 1)):
        raise ValueError("a sign is not plus or minus one")
    if not bool(np.all(np.isin(kinds, KINDS))):
        raise ValueError("a kind is not one of the six kinds")
    is_end = kinds == KIND_END
    if bool(np.any(inside & is_end)):
        raise ValueError("a trade of the kind end is marked intrabar")
    _positive("entry_price", entry_fill)
    _positive("exit_price", exit_fill)

    pay_time = _ints("funding_time", funding_time)
    pay_rate = _floats("funding_rate", funding_rate)
    if len(pay_time) != len(pay_rate):
        raise ValueError("the funding arrays have different lengths")

    # Where each trade sits, by exact match on the open times.
    top = bar_count - 1
    entry_at = np.searchsorted(times, entered)
    entry_safe = np.minimum(entry_at, top)
    if not bool(np.all((entry_at < bar_count) & (times[entry_safe] == entered))):
        raise ValueError("an entry time is the open of no bar")
    exit_at = np.searchsorted(times, exited)
    exit_safe = np.minimum(exit_at, top)
    exit_found = (exit_at < bar_count) & (times[exit_safe] == exited)
    exit_end = exited == times[top] + step
    if not bool(np.all(np.where(is_end, exit_end, exit_found))):
        raise ValueError("an exit time is the open of no bar")
    last_held = np.where(is_end, top, np.where(inside, exit_safe, exit_safe - 1))
    if bool(np.any(last_held < entry_at - 1)):
        raise ValueError("a trade holds a negative number of bars")
    empty = last_held == entry_at - 1
    holds = ~empty

    # Position and count of trades on each bar, from a difference array over the bars.
    held_entry = entry_at[holds]
    held_last = last_held[holds]
    held_sign = sides[holds]
    opened = np.bincount(held_entry, weights=held_sign, minlength=bar_count + 1)
    closed = np.bincount(held_last + 1, weights=held_sign, minlength=bar_count + 1)
    position = np.cumsum(opened - closed)[:bar_count]
    stacked = np.cumsum(
        np.bincount(held_entry, minlength=bar_count + 1) - np.bincount(held_last + 1, minlength=bar_count + 1)
    )[:bar_count]

    # The own return of each bar and the mean over all bars.
    ratio = np.empty(bar_count, dtype=np.float64)
    ratio[:top] = bar_open[1:] / bar_open[:top]
    ratio[top] = bar_close[top] / bar_open[top]
    simple = ratio - 1.0
    mean_simple = float(np.mean(simple))

    term = position * simple
    corrected = inside & holds
    if bool(np.any(corrected)):
        where = exit_safe[corrected]
        swap = sides[corrected] * (exit_fill[corrected] / bar_open[where] - 1.0 - simple[where])
        term = term + np.bincount(where, weights=swap, minlength=bar_count)
    term_free = term - mean_simple * position

    # The cost of the sides that fall on each bar.
    sides_on_bar = np.bincount(entry_at, minlength=bar_count)
    sides_on_bar = sides_on_bar + np.bincount(exit_safe[~is_end], minlength=bar_count)
    if on_baseline:
        sides_on_bar[top] += int(np.count_nonzero(is_end))
    side_cost = cost_side * sides_on_bar

    # Funding: each row rounded to the hour, half hours up, is paid by the trades that straddle it.
    rounded = (pay_time + HOUR_MS // 2) // HOUR_MS * HOUR_MS
    by_entry = np.argsort(entered, kind="stable")
    by_exit = np.argsort(exited, kind="stable")
    entry_sorted = entered[by_entry]
    exit_sorted = exited[by_exit]
    entry_sum = np.concatenate((np.zeros(1, dtype=np.int64), np.cumsum(sides[by_entry])))
    exit_sum = np.concatenate((np.zeros(1, dtype=np.int64), np.cumsum(sides[by_exit])))
    entries_before = np.searchsorted(entry_sorted, rounded, side="left")
    exits_before = np.searchsorted(exit_sorted, rounded, side="left")
    covering = entries_before - exits_before
    exposure = entry_sum[entries_before] - exit_sum[exits_before]
    covered = covering > 0
    if not bool(np.all(np.isfinite(pay_rate[covered]))):
        raise ValueError("a funding rate on a covered row is not finite")
    charge_day = rounded[covered] // DAY_MS * DAY_MS
    charge = exposure[covered] * pay_rate[covered]

    # The days: those with a bar, united with those of the funding rows that a trade covers.
    bar_day = times // DAY_MS * DAY_MS
    days = np.union1d(bar_day, charge_day).astype(np.int64)
    bar_slot = np.searchsorted(days, bar_day)
    charge_slot = np.searchsorted(days, charge_day)
    booked = np.bincount(charge_slot, weights=charge, minlength=len(days))
    net = np.bincount(bar_slot, weights=term - side_cost, minlength=len(days)) - booked
    net_free = np.bincount(bar_slot, weights=term_free - side_cost, minlength=len(days)) - booked
    held_days = np.unique(bar_day[stacked > 0]).astype(np.int64)

    # The price counts. They change nothing in the series.
    entry_bar_open = bar_open[entry_safe]
    entry_off = np.abs(entry_fill - entry_bar_open) > PRICE_REL_TOL * entry_bar_open
    reference = np.where(is_end, bar_close[top], bar_open[exit_safe])
    exit_off = ~inside & (np.abs(exit_fill - reference) > PRICE_REL_TOL * reference)
    counts = dict(
        zip(
            COUNT_KEYS,
            (
                int(trade_count),
                int(np.count_nonzero(empty)),
                int(np.count_nonzero(stacked > 1)),
                int(np.count_nonzero(entry_off)),
                int(np.count_nonzero(exit_off)),
            ),
            strict=True,
        )
    )
    return CoinSeries(days=days, net=net, net_free=net_free, held_days=held_days, counts=counts)


def rebuild_line(coins: Mapping[str, CoinSeries]) -> LineSeries:
    """The line's series from its coins: on each day the sum over the coins of `net / N` and of `net_free / N`.

    N is the number of coins in the mapping. A coin without a day adds zero on it. Raises `ValueError` on an empty
    mapping.
    """
    if len(coins) == 0:
        raise ValueError("a line needs at least one coin")
    series = list(coins.values())
    count = len(series)
    days = np.unique(np.concatenate([coin.days for coin in series])).astype(np.int64)
    values = np.zeros(len(days), dtype=np.float64)
    free = np.zeros(len(days), dtype=np.float64)
    held = 0
    totals = dict.fromkeys(COUNT_KEYS, 0)
    for coin in series:
        slot = np.searchsorted(days, coin.days)
        values[slot] += coin.net / count
        free[slot] += coin.net_free / count
        held += len(coin.held_days)
        for key in COUNT_KEYS:
            totals[key] += int(coin.counts[key])
    return LineSeries(days=days, values=values, drift_free=free, held_coin_days=int(held), counts=totals)
