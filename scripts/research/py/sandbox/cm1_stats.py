"""The statistics of the CM1 measurement as pure functions. SANDBOX, exploration, no claim.

Every function takes plain numpy arrays or value counts and returns numbers. The module opens no file, reads no pull
and computes no return of any rule. It states no count of trials and counts nothing toward N.

Basis points are stored as whole numbers of thousandths of a basis point (`thousandths`, ties to the even number).
Quantiles over value counts use the smallest value whose cumulative count reaches the rank
`(n * level + 99) // 100`, taken in whole numbers (numpy's "inverted_cdf"). Quantiles over symbol-hours and across
symbols use `numpy.quantile` with method "linear". `sandbox.quotes.quote_state` raises `ValueError` for a quote
stamped after the instant it is asked for, and nothing here catches that error.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass

import numpy as np

from sandbox.quotes import SECOND_MS, SECONDS, quote_state

LEVELS = (50, 75, 90, 99)
SIZES_USD = (100.0, 1_000.0, 10_000.0)  # Part A, room at the best level
GROUP_BOUNDS = ((50.0, 200.0), (500.0, 2_000.0), (5_000.0, 20_000.0))  # Part B, both ends inside
GROUP_NAMES = ("100", "1,000", "10,000")
BUCKET_TOPS = (10, 25, 50, 100, 200)  # ranks 1-10, 11-25, 26-50, 51-100, 101-200, 201 and beyond
BUCKET_NAMES = ("1-10", "11-25", "26-50", "51-100", "101-200", "201+")
HOURS = 24
HOUR_MS = 3_600_000
DAY_MS = 86_400_000
PAIR_MS = 100
CHECK_ABS_THOUSANDTHS = 250  # 0.25 basis points
TOO_FEW_SYMBOLS = 5
TOO_FEW_ORDERS = 200
WINDOW_FIRST_DAY = "2023-05-16"
WINDOW_LAST_DAY = "2024-03-30"
WINDOW_HOURS = 7_680
STRESS_LEVEL = 95
STRESSED_DAY_COUNT = 5

SECONDS_PER_HOUR = HOUR_MS // SECOND_MS
STATE_CODES = 4  # the codes of quotes.quote_state: 0 in force, 1 no quote, 2 bid at or above ask, 3 older than 300 s
GROUPS = len(GROUP_BOUNDS)
_CELLS = HOURS * GROUPS
_INT_LIMIT = 2.0**62

ValueCounts = tuple[np.ndarray, np.ndarray]

__all__ = [
    "BUCKET_NAMES",
    "BUCKET_TOPS",
    "CHECK_ABS_THOUSANDTHS",
    "DAY_MS",
    "GROUPS",
    "GROUP_BOUNDS",
    "GROUP_NAMES",
    "HOURS",
    "HOUR_MS",
    "LEVELS",
    "PAIR_MS",
    "SECONDS_PER_HOUR",
    "SIZES_USD",
    "STATE_CODES",
    "STRESSED_DAY_COUNT",
    "STRESS_LEVEL",
    "TOO_FEW_ORDERS",
    "TOO_FEW_SYMBOLS",
    "WINDOW_FIRST_DAY",
    "WINDOW_HOURS",
    "WINDOW_LAST_DAY",
    "PairCheck",
    "PartAHours",
    "PartBHours",
    "ValueCounts",
    "bucket_of",
    "check_coin",
    "count_values",
    "effective_cost_bps",
    "half_spread_bps",
    "median_notional_usd",
    "median_of_medians",
    "merge_counts",
    "pair_estimates",
    "part_a_hours",
    "part_b_hours",
    "pooled_quantiles",
    "quantile_linear",
    "quantile_of_counts",
    "room",
    "size_group",
    "stressed_hours",
    "thousandths",
    "too_few",
    "walk_bps",
    "widest_days",
]


def _is_int(value: object) -> bool:
    return isinstance(value, (int, np.integer)) and not isinstance(value, bool)


def _int64_array(name: str, values: object) -> np.ndarray:
    """A one-dimensional `int64` view of a whole-number array. An empty array of any type is accepted."""
    array = np.asarray(values)
    if array.ndim != 1:
        raise ValueError(f"{name} must be a one-dimensional array")
    if array.size and array.dtype.kind not in "iu":
        raise ValueError(f"{name} must hold whole numbers, got dtype {array.dtype}")
    return array.astype(np.int64, copy=False)


def _float_array(name: str, values: object) -> np.ndarray:
    array = np.asarray(values, dtype=np.float64)
    if array.ndim != 1:
        raise ValueError(f"{name} must be a one-dimensional array")
    return array


def _same_length(**arrays: np.ndarray) -> int:
    lengths = {name: array.shape[0] for name, array in arrays.items()}
    if len(set(lengths.values())) != 1:
        raise ValueError(f"the arrays must have one length, got {lengths}")
    return next(iter(lengths.values()))


def _check_side(side: np.ndarray) -> None:
    if not ((side == 1) | (side == -1)).all():
        raise ValueError("side must be +1 for a buy or -1 for a sell")


def _check_level(level: object) -> int:
    if not _is_int(level) or level not in LEVELS:
        raise ValueError(f"level must be one of {LEVELS}, got {level!r}")
    return int(level)  # type: ignore[call-overload]


def _scaled(values: object, scale: float) -> np.ndarray:
    """`numpy.rint(values * scale)` as `int64`. A value that is not finite raises `ValueError`."""
    array = np.asarray(values, dtype=np.float64)
    if not np.isfinite(array).all():
        raise ValueError("a value is not finite")
    scaled = array * scale
    if (np.abs(scaled) >= _INT_LIMIT).any():
        raise ValueError("a value is too large to be stored as a whole number")
    return np.rint(scaled).astype(np.int64)


def thousandths(x: object) -> np.ndarray:
    """A value in basis points as whole thousandths of a basis point, ties to the even number."""
    return _scaled(x, 1000.0)


def _empty_counts() -> ValueCounts:
    return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64)


def _check_counts(values: object, counts: object) -> ValueCounts:
    """Value counts as the module defines them: `int64`, values ascending and unique, counts above zero."""
    v = np.asarray(values)
    c = np.asarray(counts)
    if v.ndim != 1 or c.ndim != 1 or v.shape != c.shape:
        raise ValueError("values and counts must be one-dimensional arrays of one length")
    if v.size == 0:
        return _empty_counts()
    if v.dtype != np.int64 or c.dtype != np.int64:
        raise ValueError("values and counts must be int64 arrays")
    if (c <= 0).any():
        raise ValueError("every count must be above zero")
    if (np.diff(v) <= 0).any():
        raise ValueError("values must be ascending and unique")
    return v, c


def count_values(t: object) -> ValueCounts:
    """The value counts `(values, counts)` of an array of whole thousandths."""
    array = _int64_array("t", t)
    if array.size == 0:
        return _empty_counts()
    values, counts = np.unique(array, return_counts=True)
    return values.astype(np.int64), counts.astype(np.int64)


def merge_counts(parts: Iterable[ValueCounts]) -> ValueCounts:
    """The sum of any number of value-count pairs."""
    value_list: list[np.ndarray] = []
    count_list: list[np.ndarray] = []
    for part in parts:
        values, counts = _check_counts(*part)
        value_list.append(values)
        count_list.append(counts)
    if not value_list:
        return _empty_counts()
    all_values = np.concatenate(value_list)
    all_counts = np.concatenate(count_list)
    if all_values.size == 0:
        return _empty_counts()
    order = np.argsort(all_values, kind="stable")
    sorted_values = all_values[order]
    sorted_counts = all_counts[order]
    starts = np.flatnonzero(np.append(True, sorted_values[1:] != sorted_values[:-1]))
    return sorted_values[starts], np.add.reduceat(sorted_counts, starts).astype(np.int64)


def _value_at_rank(values: np.ndarray, counts: np.ndarray, level: int) -> int | None:
    """The smallest value whose cumulative count reaches the rank `(n * level + 99) // 100`, in whole numbers."""
    n = int(counts.sum())
    if n == 0:
        return None
    rank = (n * level + 99) // 100
    index = int(np.searchsorted(np.cumsum(counts), rank, side="left"))
    return int(values[index])


def quantile_of_counts(values: object, counts: object, level: int) -> float:
    """The quantile of value counts in whole thousandths, divided by 1000. NaN for no value."""
    chosen = _check_level(level)
    v, c = _check_counts(values, counts)
    found = _value_at_rank(v, c, chosen)
    return math.nan if found is None else found / 1000


def median_notional_usd(values: object, counts: object) -> float:
    """The median of value counts in whole CENTS, in USD. NaN for no value. Never use `quantile_of_counts` for cents."""
    v, c = _check_counts(values, counts)
    found = _value_at_rank(v, c, 50)
    return math.nan if found is None else found / 100


def quantile_linear(x: object, level: float) -> float:
    """`numpy.quantile(x, level / 100, method="linear")` on a float array, NaN for an empty one."""
    if isinstance(level, bool) or not isinstance(level, (int, float, np.integer, np.floating)):
        raise ValueError(f"level must be a number from 0 to 100, got {level!r}")
    if not 0 <= level <= 100:
        raise ValueError(f"level must be a number from 0 to 100, got {level!r}")
    array = _float_array("x", x)
    if np.isnan(array).any():
        raise ValueError("x holds a NaN")
    if array.size == 0:
        return math.nan
    return float(np.quantile(array, float(level) / 100, method="linear"))


def bucket_of(rank: float) -> int | None:
    """The index into `BUCKET_NAMES` of a volume rank, or `None` for a symbol without a rank that day."""
    if isinstance(rank, bool) or not isinstance(rank, (int, float, np.integer, np.floating)):
        raise ValueError(f"rank must be a number, got {rank!r}")
    value = float(rank)
    if math.isnan(value):
        return None
    if not math.isfinite(value) or value < 1 or not value.is_integer():
        raise ValueError(f"rank must be a whole number of at least 1, got {rank!r}")
    for index, top in enumerate(BUCKET_TOPS):
        if value <= top:
            return index
    return len(BUCKET_TOPS)


def _complete_ranges(
    open_ms: object,
    open_: object,
    high: object,
    low: object,
    first_ms: int,
    end_ms: int,
    step: int,
    label: str,
) -> tuple[np.ndarray, np.ndarray]:
    """The bar times and the ranges `(high - low) / open` of the bars inside the span, in time order.

    The bars must be exactly one per step from `first_ms` with no gap and no repeat, with finite values and an open
    above zero. Any other input raises `ValueError`.
    """
    times = _int64_array("open_ms", open_ms)
    opens = _float_array("open_", open_)
    highs = _float_array("high", high)
    lows = _float_array("low", low)
    _same_length(open_ms=times, open_=opens, high=highs, low=lows)
    if not _is_int(first_ms) or not _is_int(end_ms):
        raise ValueError("first_ms and end_ms must be whole numbers of milliseconds")
    first, end = int(first_ms), int(end_ms)
    expected = (end - first) // step
    if expected < 1:
        raise ValueError(f"the {label} span holds no bar")
    chosen = (times >= first) & (times < end)
    found = int(np.count_nonzero(chosen))
    if found != expected:
        raise ValueError(f"expected {expected} {label} bars from {first} to {end}, found {found}")
    order = np.argsort(times[chosen], kind="stable")
    ordered = times[chosen][order]
    if not np.array_equal(ordered, first + np.arange(expected, dtype=np.int64) * step):
        raise ValueError(f"the {label} bars are not one per step: a gap or a repeat")
    opens, highs, lows = (column[chosen][order] for column in (opens, highs, lows))
    if not (np.isfinite(opens) & np.isfinite(highs) & np.isfinite(lows)).all():
        raise ValueError(f"a {label} bar holds a value that is not finite")
    if not (opens > 0).all():
        raise ValueError(f"a {label} bar has an open that is not above zero")
    return ordered, (highs - lows) / opens


def stressed_hours(
    open_ms: object, open_: object, high: object, low: object, first_ms: int, end_ms: int
) -> tuple[float, np.ndarray, np.ndarray]:
    """The 95th percentile of the hourly ranges of the window, the ranges, and the flags of the stressed hours.

    An hour is stressed when its range is strictly above the threshold (`numpy.quantile`, method "linear").
    """
    _, ranges = _complete_ranges(open_ms, open_, high, low, first_ms, end_ms, HOUR_MS, "hourly")
    threshold = float(np.quantile(ranges, STRESS_LEVEL / 100, method="linear"))
    return threshold, ranges, ranges > threshold


def widest_days(
    day_ms: object, open_: object, high: object, low: object, first_ms: int, end_ms: int, count: int
) -> list[tuple[int, float]]:
    """The `count` widest days as `(day start in ms, range)`, widest first, a tie going to the earlier day."""
    times, ranges = _complete_ranges(day_ms, open_, high, low, first_ms, end_ms, DAY_MS, "daily")
    if not _is_int(count) or not 1 <= count <= times.shape[0]:
        raise ValueError(f"count must be a whole number from 1 to {times.shape[0]}, got {count!r}")
    order = np.lexsort((times, -ranges))[: int(count)]
    return [(int(times[i]), float(ranges[i])) for i in order]


def _positive_finite(name: str, values: np.ndarray) -> None:
    if not (np.isfinite(values) & (values > 0)).all():
        raise ValueError(f"{name} must be finite and above zero")


def half_spread_bps(bid: object, ask: object) -> np.ndarray:
    """`(ask - bid) / (2 * mid) * 10_000` with `mid = (bid + ask) / 2`, in basis points of the mid."""
    b = _float_array("bid", bid)
    a = _float_array("ask", ask)
    _same_length(bid=b, ask=a)
    _positive_finite("bid", b)
    _positive_finite("ask", a)
    mid = (b + a) / 2
    return (a - b) / (2 * mid) * 10_000


def room(bid: object, bid_qty: object, ask: object, ask_qty: object, size_usd: float) -> np.ndarray:
    """Whether `size_usd` fits inside the best level on both sides."""
    b = _float_array("bid", bid)
    bq = _float_array("bid_qty", bid_qty)
    a = _float_array("ask", ask)
    aq = _float_array("ask_qty", ask_qty)
    _same_length(bid=b, bid_qty=bq, ask=a, ask_qty=aq)
    return (b * bq >= size_usd) & (a * aq >= size_usd)


@dataclass(frozen=True, eq=False)
class PartAHours:
    """Part A per hour of one symbol-day. Seconds are counted by state, only in-force seconds are measured."""

    state_counts: np.ndarray  # int64 (24, 4)
    room_counts: np.ndarray  # int64 (24, 3)
    spread_counts: tuple[ValueCounts, ...]  # 24 pairs, thousandths of the half-spread
    spread_median: np.ndarray  # float64 (24,)


def part_a_hours(
    sec_time: object,
    sec_bid: object,
    sec_bid_qty: object,
    sec_ask: object,
    sec_ask_qty: object,
    second_times: object,
) -> PartAHours:
    """Part A of one symbol-day from the per-second arrays of a `QuoteDay` and its `second_times`."""
    times = _int64_array("sec_time", sec_time)
    bid = _float_array("sec_bid", sec_bid)
    bid_qty = _float_array("sec_bid_qty", sec_bid_qty)
    ask = _float_array("sec_ask", sec_ask)
    ask_qty = _float_array("sec_ask_qty", sec_ask_qty)
    instants = _int64_array("second_times", second_times)
    for name, array in (
        ("sec_time", times),
        ("sec_bid", bid),
        ("sec_bid_qty", bid_qty),
        ("sec_ask", ask),
        ("sec_ask_qty", ask_qty),
        ("second_times", instants),
    ):
        if array.shape != (SECONDS,):
            raise ValueError(f"{name} must hold {SECONDS} seconds, got shape {array.shape}")
    state = quote_state(times, bid, ask, instants)
    grid = state.reshape(HOURS, SECONDS_PER_HOUR)
    state_counts = np.stack([(grid == code).sum(axis=1) for code in range(STATE_CODES)], axis=1).astype(np.int64)
    in_force = state == 0
    room_counts = np.zeros((HOURS, len(SIZES_USD)), dtype=np.int64)
    for j, size in enumerate(SIZES_USD):
        fits = room(bid, bid_qty, ask, ask_qty, size) & in_force
        room_counts[:, j] = fits.reshape(HOURS, SECONDS_PER_HOUR).sum(axis=1)
    bid_grid = bid.reshape(HOURS, SECONDS_PER_HOUR)
    ask_grid = ask.reshape(HOURS, SECONDS_PER_HOUR)
    spread_counts: list[ValueCounts] = []
    spread_median = np.full(HOURS, np.nan)
    for hour in range(HOURS):
        chosen = grid[hour] == 0
        counts = count_values(thousandths(half_spread_bps(bid_grid[hour][chosen], ask_grid[hour][chosen])))
        spread_counts.append(counts)
        spread_median[hour] = quantile_of_counts(counts[0], counts[1], 50)
    return PartAHours(
        state_counts=state_counts,
        room_counts=room_counts,
        spread_counts=tuple(spread_counts),
        spread_median=spread_median,
    )


def size_group(notional: object) -> np.ndarray:
    """0, 1 or 2 for a notional inside a group of `GROUP_BOUNDS` (both ends inside), -1 for any other."""
    values = _float_array("notional", notional)
    groups = np.full(values.shape, -1, dtype=np.int8)
    for index, (low, high) in enumerate(GROUP_BOUNDS):
        groups[(values >= low) & (values <= high)] = index
    return groups


def walk_bps(first_price: object, vwap: object, fills: object) -> np.ndarray:
    """The walk of an order in basis points of its first price. An order of one fill has exactly 0.0."""
    first = _float_array("first_price", first_price)
    average = _float_array("vwap", vwap)
    count = _int64_array("fills", fills)
    _same_length(first_price=first, vwap=average, fills=count)
    _positive_finite("first_price", first)
    if (count < 1).any():
        raise ValueError("an order has at least one fill")
    walk = np.abs(average - first) / first * 10_000
    return np.where(count >= 2, walk, 0.0)


def effective_cost_bps(side: object, vwap: object, bid: object, ask: object) -> np.ndarray:
    """`side * (vwap - mid) / mid * 10_000`, side +1 for a buy and -1 for a sell. Negative values are kept."""
    sides = _int64_array("side", side)
    average = _float_array("vwap", vwap)
    b = _float_array("bid", bid)
    a = _float_array("ask", ask)
    _same_length(side=sides, vwap=average, bid=b, ask=a)
    _check_side(sides)
    mid = (b + a) / 2
    _positive_finite("mid", mid)
    return sides * (average - mid) / mid * 10_000


@dataclass(frozen=True, eq=False)
class PartBHours:
    """Parts B and B2 per hour and size group of one symbol-day. Every array is indexed (hour, group)."""

    orders: np.ndarray  # int64 (24, 3)
    other_orders: np.ndarray  # int64 (24,)
    walked: np.ndarray  # int64 (24, 3), orders with two or more fills
    notional_counts: tuple[tuple[ValueCounts, ...], ...]  # whole cents
    walk_counts: tuple[tuple[ValueCounts, ...], ...]  # thousandths of a basis point
    walk_median: np.ndarray  # float64 (24, 3)
    quote_state_counts: np.ndarray  # int64 (24, 3, 4)
    cost_counts: tuple[tuple[ValueCounts, ...], ...]  # thousandths of a basis point, orders with code 0 only


def part_b_hours(
    time: object,
    side: object,
    fills: object,
    notional: object,
    first_price: object,
    vwap: object,
    q_time: object,
    q_bid: object,
    q_ask: object,
    day_start_ms: int,
) -> PartBHours:
    """Parts B and B2 of one symbol-day from the arrays of an `Orders` and the quote before each order.

    The quote of an order must be stamped strictly before it, and one stamped at or after it raises `ValueError`.
    """
    t = _int64_array("time", time)
    sides = _int64_array("side", side)
    fill_counts = _int64_array("fills", fills)
    amounts = _float_array("notional", notional)
    first = _float_array("first_price", first_price)
    average = _float_array("vwap", vwap)
    quote_times = _int64_array("q_time", q_time)
    bids = _float_array("q_bid", q_bid)
    asks = _float_array("q_ask", q_ask)
    _same_length(
        time=t,
        side=sides,
        fills=fill_counts,
        notional=amounts,
        first_price=first,
        vwap=average,
        q_time=quote_times,
        q_bid=bids,
        q_ask=asks,
    )
    if not _is_int(day_start_ms):
        raise ValueError("day_start_ms must be a whole number of milliseconds")
    _check_side(sides)
    hour = (t - int(day_start_ms)) // HOUR_MS
    if ((hour < 0) | (hour >= HOURS)).any():
        raise ValueError("an order is stamped outside the day")
    if (quote_times >= t).any():
        raise ValueError("a quote is stamped at or after its order")
    state_all = quote_state(quote_times, bids, asks, t)
    group_all = size_group(amounts)
    in_group = group_all >= 0

    other_orders = np.bincount(hour[~in_group], minlength=HOURS).astype(np.int64)
    hour_g = hour[in_group]
    key = hour_g * GROUPS + group_all[in_group].astype(np.int64)
    state = state_all[in_group]
    walk = walk_bps(first[in_group], average[in_group], fill_counts[in_group])
    walk_t = thousandths(walk)
    cents = _scaled(amounts[in_group], 100.0)
    two_or_more = fill_counts[in_group] >= 2
    fresh = state == 0
    cost_t = np.zeros(key.shape, dtype=np.int64)
    cost_t[fresh] = thousandths(
        effective_cost_bps(
            sides[in_group][fresh], average[in_group][fresh], bids[in_group][fresh], asks[in_group][fresh]
        )
    )

    order = np.argsort(key, kind="stable")
    bounds = np.searchsorted(key[order], np.arange(_CELLS + 1), side="left")
    orders = np.diff(bounds).reshape(HOURS, GROUPS).astype(np.int64)
    walked = np.bincount(key[two_or_more], minlength=_CELLS).reshape(HOURS, GROUPS).astype(np.int64)
    state_counts = np.zeros((HOURS, GROUPS, STATE_CODES), dtype=np.int64)
    walk_median = np.full((HOURS, GROUPS), np.nan)
    notional_rows: list[list[ValueCounts]] = [[] for _ in range(HOURS)]
    walk_rows: list[list[ValueCounts]] = [[] for _ in range(HOURS)]
    cost_rows: list[list[ValueCounts]] = [[] for _ in range(HOURS)]
    for cell in range(_CELLS):
        h, g = divmod(cell, GROUPS)
        members = order[bounds[cell] : bounds[cell + 1]]
        state_counts[h, g] = np.bincount(state[members], minlength=STATE_CODES)
        notional_rows[h].append(count_values(cents[members]))
        walk_counts = count_values(walk_t[members])
        walk_rows[h].append(walk_counts)
        walk_median[h, g] = quantile_of_counts(walk_counts[0], walk_counts[1], 50)
        cost_rows[h].append(count_values(cost_t[members[fresh[members]]]))
    return PartBHours(
        orders=orders,
        other_orders=other_orders,
        walked=walked,
        notional_counts=tuple(tuple(row) for row in notional_rows),
        walk_counts=tuple(tuple(row) for row in walk_rows),
        walk_median=walk_median,
        quote_state_counts=state_counts,
        cost_counts=tuple(tuple(row) for row in cost_rows),
    )


def pair_estimates(time: object, side: object, first_price: object) -> tuple[np.ndarray, np.ndarray]:
    """The trade-pair estimates of Part D: indices i and the half-spread estimate in basis points.

    Orders i and i + 1 form a pair when their sides are opposite and their times differ by at most `PAIR_MS`.
    The estimate is `(buy - sell) / ((buy + sell) / 2) * 10_000 / 2` on the first-row prices, negative values kept.
    """
    t = _int64_array("time", time)
    sides = _int64_array("side", side)
    prices = _float_array("first_price", first_price)
    _same_length(time=t, side=sides, first_price=prices)
    _check_side(sides)
    _positive_finite("first_price", prices)
    opposite = sides[:-1] != sides[1:]
    near = np.abs(t[1:] - t[:-1]) <= PAIR_MS
    index = np.flatnonzero(opposite & near).astype(np.int64)
    first_is_buy = sides[index] == 1
    buy = np.where(first_is_buy, prices[index], prices[index + 1])
    sell = np.where(first_is_buy, prices[index + 1], prices[index])
    estimates = (buy - sell) / ((buy + sell) / 2) * 10_000 / 2
    return index, estimates.astype(np.float64)


@dataclass(frozen=True)
class PairCheck:
    """The check of the trade-pair estimate against the true half-spread of the same orders, in basis points."""

    pairs: int
    estimate_median: float
    true_median: float
    tolerance: float
    usable: bool


def check_coin(estimate_counts: ValueCounts, true_counts: ValueCounts) -> PairCheck:
    """The estimate is usable unless its median differs from the true median by more than the tolerance.

    The tolerance is the larger of 0.25 basis points and 25 percent of the true median, compared in whole numbers.
    """
    estimate_values, estimate_weights = _check_counts(*estimate_counts)
    truth_values, truth_weights = _check_counts(*true_counts)
    pairs = int(estimate_weights.sum())
    if pairs != int(truth_weights.sum()):
        raise ValueError("the estimate and the true half-spread must hold the same number of values")
    if pairs == 0:
        return PairCheck(pairs=0, estimate_median=math.nan, true_median=math.nan, tolerance=math.nan, usable=False)
    estimate = _value_at_rank(estimate_values, estimate_weights, 50)
    truth = _value_at_rank(truth_values, truth_weights, 50)
    if estimate is None or truth is None:
        raise ValueError("a median is missing although the pairs are not zero")
    usable = 4 * abs(estimate - truth) <= max(4 * CHECK_ABS_THOUSANDTHS, abs(truth))
    true_median = truth / 1000
    return PairCheck(
        pairs=pairs,
        estimate_median=estimate / 1000,
        true_median=true_median,
        tolerance=max(0.25, 0.25 * abs(true_median)),
        usable=usable,
    )


def pooled_quantiles(parts: Iterable[ValueCounts]) -> dict[int, float]:
    """The four `LEVELS` of the merged value counts of `parts`, NaN each when there is no value."""
    values, counts = merge_counts(parts)
    return {level: quantile_of_counts(values, counts, level) for level in LEVELS}


def too_few(symbols: int, orders: int) -> bool:
    """True when a pooled figure rests on fewer than `TOO_FEW_SYMBOLS` symbols or `TOO_FEW_ORDERS` orders."""
    return symbols < TOO_FEW_SYMBOLS or orders < TOO_FEW_ORDERS


def median_of_medians(medians: object) -> float:
    """The linear median of the finite entries of an array of per-symbol medians, NaN when none is finite."""
    array = _float_array("medians", medians)
    return quantile_linear(array[np.isfinite(array)], 50)
