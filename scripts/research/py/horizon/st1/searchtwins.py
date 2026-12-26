"""Twins and fill diagnostics for one filled trade under the exact rules of the search.

WHAT IT DOES
Defines `hour_widths`, `thirds`, `cell`, `draws`, `Parent`, `posting_on_tape`, `twin_order`, `Twin`, `TwinSet`,
`find_twins`, `excess`, `FillFigures`, and `fill_figures`. Follows draft 15 (42d43b7d) of the exact rules of the
search: section 1 items 3, 5, 6, 8, and 9, section 2 rules 3, 6 to 9, 13, 16, and 21, section 5 items 3 to 6, and
section 7 step E.

PURE MODULE
Opens no file, knows no part by name, prints nothing, and uses no default random seed. Uses exact fractions over
whole numbers of 0.00000001 for twin levels and exact Decimal multiplication when a summed USDT value lies within
0.001 of 1,000.
"""

import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal, localcontext
from fractions import Fraction

import numpy as np

from horizon.st1.searchdata import (
    DAY_S,
    DECIMAL_PREC,
    E8_SCALE,
    HOUR_S,
    PREFIX_S,
    TOTAL_S,
    Day,
    price_to_e8,
    rolling_max,
    rolling_min,
)
from horizon.st1.searchreplay import (
    DEFAULT_DELAY_MS,
    ONE_HOUR_MS,
    Exit,
    Order,
    Rest,
    Tape,
    _require_bool,
    _require_finite_float,
    _require_int,
    _require_pos_float,
    _taker_buy_slice,
    _validate_delay_ms,
    hold,
    rest,
    result_bp,
)
from horizon.st1.searchsignals import KIND_LAID, KIND_TOUCH, POSTING_MAX_AGE_MS, FundingHistory

SIX_HOURS_S = 21_600
MAX_TWINS = 20
N_DRAWS = 400
CROSS_FEE_SIX_BP = 6.0
ORDER_VALUE_USDT = 1_000.0
ORDER_VALUE_DEC = Decimal(1_000)
THIN_TOL = 0.001
DEEP_REL_SLACK = 1e-12


@dataclass(frozen=True, slots=True)
class Parent:
    """Order fields of a trade carried over to its twins (D15 5.4, 5.5)."""

    coin_idx: int
    is_buy: bool
    s: int
    kind: str
    rest_s: int
    price: float
    target: float
    stop: float
    take_back: float | None
    p_s: float

    def __post_init__(self) -> None:
        coin_idx = _require_int(self.coin_idx, "coin_idx")
        if coin_idx < 0:
            raise ValueError(f"coin_idx must be non-negative, got {coin_idx}")
        is_buy = _require_bool(self.is_buy, "is_buy")
        s = _require_int(self.s, "s")
        if self.kind not in (KIND_TOUCH, KIND_LAID):
            raise ValueError(f"kind must be {KIND_TOUCH!r} or {KIND_LAID!r}, got {self.kind!r}")
        rest_s = _require_int(self.rest_s, "rest_s")
        if rest_s < 0:
            raise ValueError(f"rest_s must be non-negative, got {rest_s}")
        price = _require_pos_float(self.price, "price")
        target = _require_pos_float(self.target, "target")
        stop = _require_pos_float(self.stop, "stop")
        if is_buy:
            if not (target > price and stop < price):
                raise ValueError(f"Long parent levels must satisfy stop < price < target: {stop}, {price}, {target}")
        else:
            if not (target < price and stop > price):
                raise ValueError(f"Short parent levels must satisfy target < price < stop: {target}, {price}, {stop}")
        take_back = None if self.take_back is None else _require_pos_float(self.take_back, "take_back")
        p_s = _require_pos_float(self.p_s, "p_s")
        object.__setattr__(self, "coin_idx", coin_idx)
        object.__setattr__(self, "is_buy", is_buy)
        object.__setattr__(self, "s", s)
        object.__setattr__(self, "rest_s", rest_s)
        object.__setattr__(self, "price", price)
        object.__setattr__(self, "target", target)
        object.__setattr__(self, "stop", stop)
        object.__setattr__(self, "take_back", take_back)
        object.__setattr__(self, "p_s", p_s)


@dataclass(frozen=True, slots=True)
class Twin:
    """One filled twin trade and its exit figures, plain and with 6 bp crossing fee (D15 5.4, 5.5, 7 step E)."""

    u: int
    fill_ms: int
    end_kind: str
    price: float
    resting: bool
    end_ms: int
    funding_bp: float
    result_bp: float
    result_6_bp: float


@dataclass(frozen=True, slots=True)
class TwinSet:
    """Filled twins collected for one parent trade and how many candidate seconds were tried (D15 5.4)."""

    twins: tuple[Twin, ...]
    tried: int


@dataclass(frozen=True, slots=True)
class FillFigures:
    """Fill-depth and deep-move figures for one filled trade (D15 7 step E)."""

    beyond_value: float
    thin_beyond: bool
    fill_value: float
    thin_fill: bool
    exit_fill_value: float
    thin_exit_fill: bool
    deep_later_ms: bool
    deep_same_ms: bool


def _e8_to_float(e8: int) -> float:
    """Convert an exact count of 0.00000001 units to the nearest float64."""
    return float(Fraction(e8, E8_SCALE))


def _round_frac_to_step_e8(value: Fraction, step_e8: int, *, up: bool) -> int:
    """Floor or ceil an exact `Fraction` (in USDT) onto multiples of `step_e8` units of 0.00000001 (D15 1.8)."""
    scaled = value * E8_SCALE
    den = scaled.denominator * step_e8
    q = -((-scaled.numerator) // den) if up else (scaled.numerator // den)
    return q * step_e8


def _round_frac_to_e8_int(value: Fraction, *, up: bool) -> int:
    """Floor or ceil an exact `Fraction` (in USDT) to a whole number of 0.00000001 units."""
    scaled = value * E8_SCALE
    if up:
        return -((-scaled.numerator) // scaled.denominator)
    return scaled.numerator // scaled.denominator


def hour_widths(day: Day) -> np.ndarray:
    """Width in bp of `[u - 3600, u)` for each second `u` of `day` as float64 (D15 1.6, 1.9, 5.3)."""
    if len(day.high) != TOTAL_S or len(day.low) != TOTAL_S:
        raise ValueError(f"Expected day high/low length {TOTAL_S}, got {len(day.high)} and {len(day.low)}")
    lo_idx = PREFIX_S - HOUR_S
    hi_idx = TOTAL_S - 1
    win_hi = rolling_max(day.high[lo_idx:hi_idx], HOUR_S)
    win_lo = rolling_min(day.low[lo_idx:hi_idx], HOUR_S)
    valid = np.isfinite(win_hi) & np.isfinite(win_lo) & (win_lo > 0.0) & (win_hi >= win_lo)
    out = np.zeros(DAY_S, dtype=np.float64)
    if np.any(valid):
        hi_v = win_hi[valid]
        lo_v = win_lo[valid]
        out[valid] = 10_000.0 * (hi_v - lo_v) / lo_v
    return out


def thirds(widths: np.ndarray) -> np.ndarray:
    """Assign each second of a month to third 0, 1, or 2 by `(width, u)`, earlier parts larger by one (D15 5.3)."""
    raw = np.asarray(widths)
    if raw.ndim != 1 or raw.dtype.kind not in ("f", "i", "u"):
        raise ValueError("widths must be a one-dimensional numeric array")
    arr = raw.astype(np.float64, copy=False)
    n = arr.shape[0]
    if n > 0 and not bool(np.all(np.isfinite(arr))):
        raise ValueError("widths must contain only finite numbers")
    out = np.empty(n, dtype=np.int8)
    if n == 0:
        return out
    order = np.argsort(arr, kind="stable")
    q, r = divmod(n, 3)
    cut1 = q + (1 if r > 0 else 0)
    cut2 = cut1 + q + (1 if r > 1 else 0)
    out[order[:cut1]] = 0
    out[order[cut1:cut2]] = 1
    out[order[cut2:]] = 2
    return out


def cell(month_first_s: int, third_of: np.ndarray, s: int) -> np.ndarray:
    """All seconds of the month sharing the 6-hour UTC block and third of `s`, rising, including `s` (D15 5.3, 5.4)."""
    first_s = _require_int(month_first_s, "month_first_s")
    s_val = _require_int(s, "s")
    arr = np.asarray(third_of)
    if arr.ndim != 1 or arr.dtype.kind not in ("i", "u"):
        raise ValueError("third_of must be a one-dimensional integer array")
    n = arr.shape[0]
    end_s = first_s + n
    if s_val < first_s or s_val >= end_s:
        raise ValueError(f"s={s_val} is outside month [{first_s}, {end_s})")
    target_third = int(arr[s_val - first_s])
    target_block = (s_val % DAY_S) // SIX_HOURS_S

    day_start = first_s - (first_s % DAY_S)
    b0 = day_start + target_block * SIX_HOURS_S
    if b0 + SIX_HOURS_S <= first_s:
        b0 += DAY_S

    parts: list[np.ndarray] = []
    while b0 < end_s:
        lo = max(b0, first_s) - first_s
        hi = min(b0 + SIX_HOURS_S, end_s) - first_s
        if lo < hi:
            hits = np.flatnonzero(arr[lo:hi] == target_third)
            if len(hits) > 0:
                parts.append(first_s + lo + hits.astype(np.int64, copy=False))
        b0 += DAY_S
    return np.concatenate(parts) if len(parts) > 1 else parts[0]


def draws(seed: int, coin_idx: int, s: int, n: int) -> np.ndarray:
    """Draw 400 candidate indices with `default_rng([seed, coin_idx, s]).integers(0, n, size=400)` (D15 5.4)."""
    seed_val = _require_int(seed, "seed")
    coin_val = _require_int(coin_idx, "coin_idx")
    s_val = _require_int(s, "s")
    n_val = _require_int(n, "n")
    if seed_val < 0 or coin_val < 0 or s_val < 0:
        raise ValueError(f"seed, coin_idx, and s must be non-negative, got ({seed_val}, {coin_val}, {s_val})")
    if n_val <= 0:
        raise ValueError(f"n must be positive, got {n_val}")
    return np.random.default_rng([seed_val, coin_val, s_val]).integers(0, n_val, size=N_DRAWS, dtype=np.int64)


def posting_on_tape(tape: Tape, u: int) -> tuple[float, float] | None:
    """Return `(b, a)` if a valid posting exists at `1000 * u`, else `None` (D15 2.3).

    Matches `searchsignals.posting_valid` including borders: both sides' last trades must lie in
    `[1000 * u - 10_000, 1000 * u)`, no gap row may lie in that window, and `b < a`.
    """
    u_val = _require_int(u, "u")
    t_post = u_val * 1_000
    cutoff = t_post - POSTING_MAX_AGE_MS
    i0, i1 = tape.slice_bounds(cutoff, t_post, inclusive=False)
    if i0 >= i1:
        return None
    if bool(np.any(tape.gap[i0:i1])):
        return None
    bc = tape.buyer_crossed[i0:i1]
    buy_hits = np.flatnonzero(bc)
    if len(buy_hits) == 0:
        return None
    sell_hits = np.flatnonzero(~bc)
    if len(sell_hits) == 0:
        return None
    b = float(tape.price[i0 + int(sell_hits[-1])])
    a = float(tape.price[i0 + int(buy_hits[-1])])
    if b < a:
        return (b, a)
    return None


def _build_twin_order(parent: Parent, tape: Tape, u_val: int, b: float, a: float, step_e8: int) -> Order:
    """Build a twin `Order` from a validated posting `(b, a)` using exact fractions (D15 1.8, 2.6, 5.5)."""
    step_val = _require_int(step_e8, "step_e8")
    if step_val <= 0:
        raise ValueError(f"step_e8 must be positive, got {step_val}")
    e_e8 = price_to_e8(parent.price)
    t_e8 = price_to_e8(parent.target)
    st_e8 = price_to_e8(parent.stop)
    p_s_e8 = price_to_e8(parent.p_s)
    p_u = float(tape.price[tape.last_before(u_val * 1_000)])
    p_u_e8 = price_to_e8(p_u)

    if parent.kind == KIND_TOUCH:
        own_price = b if parent.is_buy else a
        own_e8 = price_to_e8(own_price)
    else:
        own_frac = Fraction(p_u_e8 * e_e8, p_s_e8 * E8_SCALE)
        own_e8 = _round_frac_to_step_e8(own_frac, step_val, up=not parent.is_buy)
        own_price = _e8_to_float(own_e8)

    target_frac = Fraction(own_e8 * t_e8, e_e8 * E8_SCALE)
    stop_frac = Fraction(own_e8 * st_e8, e_e8 * E8_SCALE)
    target_price = _e8_to_float(_round_frac_to_step_e8(target_frac, step_val, up=parent.is_buy))
    stop_price = _e8_to_float(_round_frac_to_step_e8(stop_frac, step_val, up=not parent.is_buy))

    tb_price: float | None = None
    if parent.take_back is not None:
        tb_e8 = price_to_e8(parent.take_back)
        tb_frac = Fraction(p_u_e8 * tb_e8, p_s_e8 * E8_SCALE)
        # Floor for a buy and ceil for a sell to whole numbers of 0.00000001.
        # Every printed price is such a whole number, so "above the floor" equals "above the fraction"
        # for a buy, and "below the ceiling" equals "below the fraction" for a sell.
        tb_rounded_e8 = _round_frac_to_e8_int(tb_frac, up=not parent.is_buy)
        tb_price = _e8_to_float(tb_rounded_e8)

    return Order(
        is_buy=parent.is_buy,
        s=u_val,
        price=own_price,
        rest_s=parent.rest_s,
        target=target_price,
        stop=stop_price,
        take_back=tb_price,
    )


def twin_order(parent: Parent, tape: Tape, u: int, step_e8: int) -> Order | None:
    """Build the twin `Order` at second `u`, or `None` if there is no valid posting (D15 1.8, 2.6, 5.4, 5.5).

    For `take_back`, `Order.take_back` is a float holding the floor of `P(u) * HIGH / P(s)` to whole numbers of
    0.00000001 for a buy, and the ceiling of `P(u) * LOW / P(s)` for a sell. Every printed price is such a whole
    number, so "above the floor" and "above the fraction" are the same question (and symmetrically for a sell).
    """
    u_val = _require_int(u, "u")
    step_val = _require_int(step_e8, "step_e8")
    if step_val <= 0:
        raise ValueError(f"step_e8 must be positive, got {step_val}")
    ba = posting_on_tape(tape, u_val)
    if ba is None:
        return None
    return _build_twin_order(parent, tape, u_val, ba[0], ba[1], step_val)


def find_twins(
    parent: Parent,
    tape: Tape,
    funding: FundingHistory,
    cell_s: np.ndarray,
    picks: np.ndarray,
    step_of: Callable[[int], int],
    part_end_ms: int,
    *,
    delay_ms: int = DEFAULT_DELAY_MS,
) -> TwinSet:
    """Try `cell_s[picks]` in drawn order and return up to 20 filled twins and tried count (D15 1.3, 5.4 to 5.6)."""
    d_ms = _validate_delay_ms(delay_ms)
    end_ms = _require_int(part_end_ms, "part_end_ms")
    cell_arr = np.asarray(cell_s)
    picks_arr = np.asarray(picks)
    if cell_arr.ndim != 1 or cell_arr.dtype.kind not in ("i", "u"):
        raise ValueError("cell_s must be a one-dimensional integer array")
    if picks_arr.ndim != 1 or picks_arr.dtype.kind not in ("i", "u"):
        raise ValueError("picks must be a one-dimensional integer array")

    cutoff_ms = end_ms - ONE_HOUR_MS
    n_cell = cell_arr.shape[0]
    seen: set[int] = set()
    twins: list[Twin] = []
    tried = 0

    for pick_raw in picks_arr:
        pick = int(pick_raw)
        if pick < 0 or pick >= n_cell:
            raise IndexError(f"pick index {pick} out of bounds for cell_s of length {n_cell}")
        u = int(cell_arr[pick])
        if u in seen:
            continue
        seen.add(u)
        if abs(u - parent.s) <= HOUR_S:
            continue
        if u * 1_000 >= cutoff_ms:
            continue
        ba = posting_on_tape(tape, u)
        if ba is None:
            continue
        step_e8 = step_of(u)
        order = _build_twin_order(parent, tape, u, ba[0], ba[1], step_e8)
        tried += 1
        r = rest(tape, order, delay_ms=d_ms)
        if r.kind != "filled":
            continue
        ex = hold(tape, order, r, funding, mu=None, delay_ms=d_ms)
        res_6 = result_bp(
            order.is_buy,
            order.price,
            ex.price,
            ex.resting,
            ex.funding_bp,
            cross_fee_bp=CROSS_FEE_SIX_BP,
        )
        twins.append(
            Twin(
                u=u,
                fill_ms=r.end_ms,
                end_kind=ex.kind,
                price=ex.price,
                resting=ex.resting,
                end_ms=ex.end_ms,
                funding_bp=ex.funding_bp,
                result_bp=ex.result_bp,
                result_6_bp=res_6,
            )
        )
        if len(twins) == MAX_TWINS:
            break

    return TwinSet(twins=tuple(twins), tried=tried)


def excess(plain: float, twins: Sequence[Twin] | Iterable[Twin]) -> float:
    """Plain result less the `math.fsum` mean of the 20 twins' plain results; NaN if fewer than 20 (D15 5.6)."""
    plain_val = _require_finite_float(plain, "plain")
    twin_tuple = tuple(twins)
    if len(twin_tuple) < MAX_TWINS:
        return math.nan
    if len(twin_tuple) > MAX_TWINS:
        raise ValueError(f"Expected at most {MAX_TWINS} twins, got {len(twin_tuple)}")
    mean_twins = math.fsum(t.result_bp for t in twin_tuple) / float(MAX_TWINS)
    return plain_val - mean_twins


def _single_below_1000(price: float, qty: float) -> bool:
    """Exact check of `price * qty < 1000`, using Decimal when the float lies within 0.001 of 1,000."""
    val = price * qty
    if abs(val - ORDER_VALUE_USDT) <= THIN_TOL:
        with localcontext() as ctx:
            ctx.prec = DECIMAL_PREC
            return Decimal(repr(price)) * Decimal(repr(qty)) < ORDER_VALUE_DEC
    return val < ORDER_VALUE_USDT


def _sum_below_1000(prices: np.ndarray, qtys: np.ndarray) -> tuple[float, bool]:
    """Return `(float_sum, exact_below_1000)` using Decimal when the float sum is within 0.001 of 1,000."""
    total = float(np.sum(prices * qtys))
    if abs(total - ORDER_VALUE_USDT) <= THIN_TOL:
        with localcontext() as ctx:
            ctx.prec = DECIMAL_PREC
            exact = Decimal(0)
            for p, q in zip(prices, qtys, strict=True):
                exact += Decimal(repr(float(p))) * Decimal(repr(float(q)))
            return total, exact < ORDER_VALUE_DEC
    return total, total < ORDER_VALUE_USDT


def _has_deep_trade(prices: np.ndarray, is_buy: bool, e_e8: int) -> bool:
    """Exact check for any trade at `<= 0.92 * E` (long) or `>= 1.08 * E` (short) on units of 0.00000001."""
    if prices.shape[0] == 0:
        return False
    if is_buy:
        bound_num = 92 * e_e8
        thresh_e8 = bound_num // 100
        if thresh_e8 <= 0:
            return False
        hi_f = _e8_to_float(thresh_e8) * (1.0 + DEEP_REL_SLACK)
        hits = np.flatnonzero(prices <= hi_f)
        for idx in hits:
            if 100 * price_to_e8(float(prices[int(idx)])) <= bound_num:
                return True
        return False
    bound_num = 108 * e_e8
    thresh_e8 = -((-bound_num) // 100)
    lo_f = _e8_to_float(thresh_e8) * (1.0 - DEEP_REL_SLACK)
    hits = np.flatnonzero(prices >= lo_f)
    for idx in hits:
        if 100 * price_to_e8(float(prices[int(idx)])) >= bound_num:
            return True
    return False


def fill_figures(
    tape: Tape,
    qty: np.ndarray,
    order: Order,
    rest: Rest,
    plain_exit: Exit,
    *,
    delay_ms: int = DEFAULT_DELAY_MS,
) -> FillFigures:
    """Compute fill-depth and deep-move figures for one filled trade (D15 1.5, 2.13, 2.16, 2.21, 7 step E).

    Sets `thin_exit_fill` via `_single_below_1000` for a resting exit, and `False` for a crossing exit.
    """
    d_ms = _validate_delay_ms(delay_ms)
    qty_raw = np.asarray(qty)
    if qty_raw.ndim != 1 or qty_raw.dtype.kind not in ("f", "i", "u"):
        raise ValueError("qty must be a one-dimensional numeric array")
    if qty_raw.shape[0] != tape.rt.shape[0]:
        raise ValueError(f"qty length ({qty_raw.shape[0]}) does not match tape length ({tape.rt.shape[0]})")
    qty_arr = qty_raw.astype(np.float64, copy=False)
    if rest.kind != "filled" or rest.index < 0 or rest.index >= tape.rt.shape[0]:
        raise ValueError(f"fill_figures requires a filled Rest with valid index, got {rest!r}")
    if int(tape.rt[rest.index]) != rest.end_ms:
        raise ValueError(
            f"Rest end_ms ({rest.end_ms}) does not match tape.rt[{rest.index}] ({int(tape.rt[rest.index])})"
        )

    # Beyond-price value over [A, A + 1000 * T] for crossing trades strictly beyond order price.
    active_ms = order.s * 1_000 + d_ms
    win_end_ms = active_ms + order.rest_s * 1_000
    i0, i1 = tape.slice_bounds(active_ms, win_end_ms, inclusive=True)
    p_win = tape.price[i0:i1]
    q_win = qty_arr[i0:i1]
    tb_win = _taker_buy_slice(tape, order.is_buy, i0, i1)
    beyond_mask = (~tb_win) & ((p_win < order.price) if order.is_buy else (p_win > order.price))
    beyond_value, thin_beyond = _sum_below_1000(p_win[beyond_mask], q_win[beyond_mask])

    # Value of the single entry-filling trade.
    fill_price = float(tape.price[rest.index])
    fill_qty = float(qty_arr[rest.index])
    fill_value = fill_price * fill_qty
    thin_fill = _single_below_1000(fill_price, fill_qty)

    # Value of the single resting-exit filling trade, or NaN (thin_exit_fill=False) for a crossing exit.
    if plain_exit.resting:
        e0, e1 = tape.slice_bounds(plain_exit.end_ms, plain_exit.end_ms, inclusive=True)
        p_ex = tape.price[e0:e1]
        tb_ex = _taker_buy_slice(tape, order.is_buy, e0, e1)
        ex_cond = (
            tb_ex & (~tape.gap[e0:e1]) & ((p_ex > plain_exit.price) if order.is_buy else (p_ex < plain_exit.price))
        )
        ex_hits = np.flatnonzero(ex_cond)
        if len(ex_hits) == 0:
            raise ValueError(f"No filling trade found for resting exit at end_ms={plain_exit.end_ms}")
        ex_idx = e0 + int(ex_hits[0])
        ex_price = float(tape.price[ex_idx])
        ex_qty = float(qty_arr[ex_idx])
        exit_fill_value = ex_price * ex_qty
        thin_exit_fill = _single_below_1000(ex_price, ex_qty)
    else:
        exit_fill_value = math.nan
        thin_exit_fill = False

    # Deep move check: 0.92 * E (long) or 1.08 * E (short), exact on whole numbers of 0.00000001.
    e_e8 = price_to_e8(order.price)
    fill_ms = rest.end_ms
    end_ms = plain_exit.end_ms
    if end_ms <= fill_ms:
        deep_later_ms = False
    else:
        tape.require_through(end_ms)
        l0 = tape.right_bound(fill_ms)
        l1 = tape.right_bound(end_ms)
        deep_later_ms = _has_deep_trade(tape.price[l0:l1], order.is_buy, e_e8)

    tape.require_through(fill_ms)
    s0 = rest.index + 1
    s1 = tape.right_bound(fill_ms)
    deep_same_ms = _has_deep_trade(tape.price[s0:s1], order.is_buy, e_e8)

    return FillFigures(
        beyond_value=beyond_value,
        thin_beyond=thin_beyond,
        fill_value=fill_value,
        thin_fill=thin_fill,
        exit_fill_value=exit_fill_value,
        thin_exit_fill=thin_exit_fill,
        deep_later_ms=deep_later_ms,
        deep_same_ms=deep_same_ms,
    )
