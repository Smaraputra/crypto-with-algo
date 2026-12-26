"""Replay one order from posting to fill and exit under the exact rules of the search.

WHAT IT DOES
Defines `TapeShortError`, `Tape`, `Order`, `Rest`, `Exit`, `rest`, `hold`, `result_bp`, `funding_bp`, and `month_mu`.
Follows draft 12 (035d6e39) of the exact rules of the search: section 1 items 1, 6, 8, and 9, section 2 rules 6 to
21 and the ordering paragraph after them, section 3 items 1 and 2, and section 5 items 1 and 2.

SINGLE CODE PATH
Every order and position rule is written once for a long on `q = +price` with `taker_buy = buyer_crossed`. A short
runs through the exact same code on `q = -price` with `taker_buy = ~buyer_crossed` and negated levels. Optional
drift removal (`mu`) passes through one `_PriceView` using `numpy.exp` on slices so every trade has one price
wherever it is read.
"""

import math
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from horizon.st1.searchsignals import FundingHistory

DEFAULT_DELAY_MS = 1_000
CROSS_WINDOW_MS = 1_000
ONE_HOUR_MS = 3_600_000
REST_EXIT_MS = 60_000
THREE_DAYS_MS = 259_200_000
ENTRY_FEE_BP = 2.0
REST_FEE_BP = 2.0
CROSS_FEE_BP = 5.0
MIN_MONTH_HOURS = 672
MAX_MONTH_HOURS = 744
SLICE_START = 4_096


class TapeShortError(Exception):
    """Raised when a tape query could depend on trades not yet loaded or finds no prior trade."""


def _require_int(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        raise ValueError(f"{name} must be an int, got {value!r}")
    return int(value)


def _require_pos_float(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.floating, np.integer)):
        raise ValueError(f"{name} must be a finite positive number, got {value!r}")
    out = float(value)
    if not math.isfinite(out) or out <= 0.0:
        raise ValueError(f"{name} must be finite and positive, got {value!r}")
    return out


def _require_finite_float(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.floating, np.integer)):
        raise ValueError(f"{name} must be a finite number, got {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return out


def _require_bool(value: bool, name: str) -> bool:
    if not isinstance(value, (bool, np.bool_)):
        raise ValueError(f"{name} must be a bool, got {value!r}")
    return bool(value)


def _validate_delay_ms(delay_ms: int) -> int:
    val = _require_int(delay_ms, "delay_ms")
    if val <= 0:
        raise ValueError(f"delay_ms must be positive, got {val}")
    return val


@dataclass(frozen=True, slots=True)
class Tape:
    """Trades of one coin over a span in id order, with load and part bounds.

    Every trade with `rt < loaded_end_ms` is present in the arrays. No trade with `rt >= part_end_ms` may be present.
    When `loaded_end_ms < part_end_ms`, queries whose answer could depend on trades at or after `loaded_end_ms`
    raise `TapeShortError`.
    """

    rt: np.ndarray
    price: np.ndarray
    buyer_crossed: np.ndarray
    gap: np.ndarray
    loaded_end_ms: int
    part_end_ms: int

    def __post_init__(self) -> None:
        rt_raw = np.asarray(self.rt)
        price_raw = np.asarray(self.price)
        bc_raw = np.asarray(self.buyer_crossed)
        gap_raw = np.asarray(self.gap)
        if rt_raw.ndim != 1 or price_raw.ndim != 1 or bc_raw.ndim != 1 or gap_raw.ndim != 1:
            raise ValueError("Tape arrays must be one-dimensional")
        if rt_raw.dtype.kind not in ("i", "u"):
            raise ValueError(f"Tape rt must have integer dtype, got {rt_raw.dtype}")
        if price_raw.dtype.kind not in ("f", "i", "u"):
            raise ValueError(f"Tape price must have numeric dtype, got {price_raw.dtype}")
        if bc_raw.dtype != np.bool_:
            raise ValueError(f"Tape buyer_crossed must have bool dtype, got {bc_raw.dtype}")
        if gap_raw.dtype != np.bool_:
            raise ValueError(f"Tape gap must have bool dtype, got {gap_raw.dtype}")
        n = rt_raw.shape[0]
        if price_raw.shape[0] != n or bc_raw.shape[0] != n or gap_raw.shape[0] != n:
            raise ValueError("Tape arrays must have the same length")
        loaded_end = _require_int(self.loaded_end_ms, "loaded_end_ms")
        part_end = _require_int(self.part_end_ms, "part_end_ms")
        if loaded_end > part_end:
            raise ValueError(f"loaded_end_ms ({loaded_end}) must not exceed part_end_ms ({part_end})")
        rt_arr = rt_raw.astype(np.int64, copy=False)
        price_arr = price_raw.astype(np.float64, copy=False)
        if n > 0 and not bool(np.all(np.isfinite(price_arr) & (price_arr > 0.0))):
            raise ValueError("Tape price must be finite and positive")
        if n > 1 and bool(np.any(rt_arr[1:] < rt_arr[:-1])):
            raise ValueError("Tape rt must not decrease")
        if n > 0 and int(rt_arr[-1]) >= part_end:
            raise ValueError(f"Tape contains trade at rt={int(rt_arr[-1])} >= part_end_ms={part_end}")
        object.__setattr__(self, "rt", rt_arr)
        object.__setattr__(self, "price", price_arr)
        object.__setattr__(self, "buyer_crossed", bc_raw)
        object.__setattr__(self, "gap", gap_raw)
        object.__setattr__(self, "loaded_end_ms", loaded_end)
        object.__setattr__(self, "part_end_ms", part_end)

    @property
    def is_short(self) -> bool:
        """True when the tape is not loaded all the way to `part_end_ms`."""
        return self.loaded_end_ms < self.part_end_ms

    def require_before(self, t_ms: int) -> None:
        """Ensure every trade with `rt < t_ms` is loaded."""
        if self.is_short and t_ms > self.loaded_end_ms:
            raise TapeShortError(f"Need trades with rt < {t_ms}, loaded_end_ms={self.loaded_end_ms}")

    def require_through(self, t_ms: int) -> None:
        """Ensure every trade with `rt <= t_ms` is loaded."""
        if self.is_short and t_ms >= self.loaded_end_ms:
            raise TapeShortError(f"Need trades with rt <= {t_ms}, loaded_end_ms={self.loaded_end_ms}")

    def require_end(self) -> None:
        """Ensure the tape is loaded through `part_end_ms`."""
        if self.is_short:
            raise TapeShortError(f"Need trades through part_end_ms={self.part_end_ms}, loaded={self.loaded_end_ms}")

    def left_bound(self, t_ms: int) -> int:
        """First index with `rt >= t_ms` (raw `searchsorted`, no load check)."""
        return int(np.searchsorted(self.rt, t_ms, side="left"))

    def right_bound(self, t_ms: int) -> int:
        """First index with `rt > t_ms` (raw `searchsorted`, no load check)."""
        return int(np.searchsorted(self.rt, t_ms, side="right"))

    def last_before(self, t_ms: int) -> int:
        """Index of the last trade with `rt < t_ms`; raises `TapeShortError` if short or none exists."""
        self.require_before(t_ms)
        idx = self.left_bound(t_ms) - 1
        if idx < 0:
            raise TapeShortError(f"No trade before {t_ms}")
        return idx

    def last_with_side_before(self, t_ms: int, buyer_crossed: bool) -> int:
        """Index of the last trade with `rt < t_ms` and matching `buyer_crossed`."""
        self.require_before(t_ms)
        pos = self.left_bound(t_ms)
        if pos <= 0:
            raise TapeShortError(f"No trade before {t_ms}")
        step = SLICE_START
        while pos > 0:
            lo = max(0, pos - step)
            hits = np.flatnonzero(self.buyer_crossed[lo:pos] == buyer_crossed)
            if len(hits) > 0:
                return lo + int(hits[-1])
            pos = lo
            step *= 2
        raise TapeShortError(f"No trade with buyer_crossed={buyer_crossed} before {t_ms}")

    def slice_bounds(self, start_ms: int, end_ms: int, *, inclusive: bool = True) -> tuple[int, int]:
        """Bounds `(i0, i1)` for `[start_ms, end_ms]` (or `[start_ms, end_ms)`), checked against `loaded_end_ms`."""
        if end_ms < start_ms or (not inclusive and end_ms == start_ms):
            return 0, 0
        if inclusive:
            self.require_through(end_ms)
            return self.left_bound(start_ms), self.right_bound(end_ms)
        self.require_before(end_ms)
        return self.left_bound(start_ms), self.left_bound(end_ms)

    def next_after(self, idx: int) -> int:
        """Index `idx + 1`, or `-1` if no later trade exists in the part; raises `TapeShortError` if short."""
        nxt = idx + 1
        if nxt >= self.rt.shape[0]:
            if self.is_short:
                raise TapeShortError(f"Need next trade after index {idx}, loaded_end_ms={self.loaded_end_ms}")
            return -1
        if self.is_short and int(self.rt[nxt]) >= self.loaded_end_ms:
            raise TapeShortError(f"Next trade at rt={int(self.rt[nxt])} >= loaded_end_ms={self.loaded_end_ms}")
        return nxt

    def first_at_or_after(self, t_ms: int) -> int:
        """First index with `rt >= t_ms`, or `-1` if none exists in the part; raises `TapeShortError` if short."""
        if self.is_short and t_ms >= self.loaded_end_ms:
            raise TapeShortError(f"Need trade with rt >= {t_ms}, loaded_end_ms={self.loaded_end_ms}")
        idx = self.left_bound(t_ms)
        if idx >= self.rt.shape[0]:
            if self.is_short:
                raise TapeShortError(f"Need trade with rt >= {t_ms}, loaded_end_ms={self.loaded_end_ms}")
            return -1
        if self.is_short and int(self.rt[idx]) >= self.loaded_end_ms:
            raise TapeShortError(f"First trade at rt={int(self.rt[idx])} >= loaded_end_ms={self.loaded_end_ms}")
        return idx


@dataclass(frozen=True, slots=True)
class Order:
    """One posted order from a signal (section 2 rules 6 to 9)."""

    is_buy: bool
    s: int
    price: float
    rest_s: int
    target: float
    stop: float
    take_back: float | None = None

    def __post_init__(self) -> None:
        is_buy = _require_bool(self.is_buy, "is_buy")
        s = _require_int(self.s, "s")
        price = _require_pos_float(self.price, "price")
        rest_s = _require_int(self.rest_s, "rest_s")
        if rest_s < 0:
            raise ValueError(f"rest_s must be non-negative, got {rest_s}")
        target = _require_pos_float(self.target, "target")
        stop = _require_pos_float(self.stop, "stop")
        if is_buy:
            if not (target > price and stop < price):
                raise ValueError(f"Long order levels must satisfy stop < price < target: {stop}, {price}, {target}")
        else:
            if not (target < price and stop > price):
                raise ValueError(f"Short order levels must satisfy target < price < stop: {target}, {price}, {stop}")
        take_back = None if self.take_back is None else _require_pos_float(self.take_back, "take_back")
        object.__setattr__(self, "is_buy", is_buy)
        object.__setattr__(self, "s", s)
        object.__setattr__(self, "price", price)
        object.__setattr__(self, "rest_s", rest_s)
        object.__setattr__(self, "target", target)
        object.__setattr__(self, "stop", stop)
        object.__setattr__(self, "take_back", take_back)


@dataclass(frozen=True, slots=True)
class Rest:
    """Outcome of resting one order (section 2 rules 6 to 9)."""

    kind: str
    end_ms: int
    index: int


@dataclass(frozen=True, slots=True)
class Exit:
    """Outcome of holding one filled position (section 2 rules 10 to 21 and section 3)."""

    kind: str
    price: float
    resting: bool
    end_ms: int
    funding_bp: float
    result_bp: float
    ahead: bool | None


@dataclass(frozen=True, slots=True)
class _PriceView:
    """Side-normalized and optional drift-adjusted view over `Tape.price`.

    For a long (`sign == +1.0`), `q = +price_adj`. For a short (`sign == -1.0`), `q = -price_adj`.
    When `mu` is set and nonzero, trades with `rt > fill_ms` are multiplied by `np.exp(-mu * (rt - fill_ms))`
    while trades up to `fill_ms` remain unchanged (section 5 item 2).
    """

    rt: np.ndarray
    price: np.ndarray
    sign: float
    fill_ms: int
    mu: float | None

    def to_q(self, raw_price: float) -> float:
        return float(raw_price if self.sign > 0.0 else -raw_price)

    def to_price(self, q: float) -> float:
        return float(q if self.sign > 0.0 else -q)

    def q_slice(self, start: int, stop: int) -> np.ndarray:
        prices = self.price[start:stop]
        if self.mu is not None and self.mu != 0.0:
            rt_s = self.rt[start:stop]
            dt = np.where(rt_s > self.fill_ms, rt_s - self.fill_ms, 0)
            prices = prices * np.exp(-self.mu * dt)
        return prices if self.sign > 0.0 else -prices

    def q_one(self, idx: int) -> float:
        return float(self.q_slice(idx, idx + 1)[0])

    def q_min(self, start: int, stop: int) -> float:
        return float(np.min(self.q_slice(start, stop)))

    def price_one(self, idx: int) -> float:
        return self.to_price(self.q_one(idx))


def _taker_buy_slice(tape: Tape, is_buy: bool, start: int, stop: int) -> np.ndarray:
    bc = tape.buyer_crossed[start:stop]
    return bc if is_buy else ~bc


def _taker_buy_one(tape: Tape, is_buy: bool, idx: int) -> bool:
    bc = bool(tape.buyer_crossed[idx])
    return bc if is_buy else not bc


def _find_first_in_window(
    tape: Tape,
    start_ms: int,
    end_ms: int,
    *,
    inclusive: bool,
    predicate: Callable[[int, int], np.ndarray],
) -> int:
    """Return the first index in `[start_ms, end_ms]` (or `[start_ms, end_ms)`) matching `predicate`, or -1."""
    if end_ms < start_ms or (not inclusive and end_ms == start_ms):
        return -1
    i0 = tape.left_bound(start_ms)
    i1 = tape.right_bound(end_ms) if inclusive else tape.left_bound(end_ms)
    pos = i0
    step = SLICE_START
    while pos < i1:
        hi = min(pos + step, i1)
        hits = np.flatnonzero(predicate(pos, hi))
        if len(hits) > 0:
            idx = pos + int(hits[0])
            if tape.is_short and int(tape.rt[idx]) >= tape.loaded_end_ms:
                raise TapeShortError(f"Hit at rt={int(tape.rt[idx])} is at or after loaded_end_ms={tape.loaded_end_ms}")
            return idx
        pos = hi
        step *= 2
    if inclusive:
        tape.require_through(end_ms)
    else:
        tape.require_before(end_ms)
    return -1


def _first_stop_in_ms(tape: Tape, view: _PriceView, hit_idx: int, hit_ms: int, q_stop: float) -> int:
    """Return the first trade index in ms `hit_ms` after `hit_idx` that hits the stop, or -1 (rule 14)."""
    tape.require_through(hit_ms)
    ms_end = tape.right_bound(hit_ms)
    pos = hit_idx + 1
    step = SLICE_START
    while pos < ms_end:
        hi = min(pos + step, ms_end)
        hits = np.flatnonzero(view.q_slice(pos, hi) <= q_stop)
        if len(hits) > 0:
            return pos + int(hits[0])
        pos = hi
        step *= 2
    return -1


def result_bp(
    is_buy: bool,
    entry: float,
    exit_price: float,
    resting: bool,
    funding_bp: float,
    *,
    cross_fee_bp: float = CROSS_FEE_BP,
) -> float:
    """Trade result in bp of entry value (section 3 item 1)."""
    buy = _require_bool(is_buy, "is_buy")
    e = _require_pos_float(entry, "entry")
    x = _require_pos_float(exit_price, "exit_price")
    rest_flag = _require_bool(resting, "resting")
    fund = _require_finite_float(funding_bp, "funding_bp")
    cross_fee = _require_finite_float(cross_fee_bp, "cross_fee_bp")
    f_bp = REST_FEE_BP if rest_flag else cross_fee
    if buy:
        return 10_000.0 * (x - e) / e - ENTRY_FEE_BP - f_bp * x / e - fund
    return 10_000.0 * (e - x) / e - ENTRY_FEE_BP - f_bp * x / e + fund


def funding_bp(tape: Tape, funding: FundingHistory, fill_ms: int, end_ms: int, entry: float) -> float:
    """Unsigned funding sum in bp over funding times `z` with `fill_ms < z < end_ms` (section 3 item 2)."""
    f_ms = _require_int(fill_ms, "fill_ms")
    e_ms = _require_int(end_ms, "end_ms")
    e = _require_pos_float(entry, "entry")
    if e_ms <= f_ms + 1 or funding.times_ms.shape[0] == 0:
        return 0.0
    lo = int(np.searchsorted(funding.times_ms, f_ms, side="right"))
    hi = int(np.searchsorted(funding.times_ms, e_ms, side="left"))
    total = 0.0
    for k in range(lo, hi):
        z = int(funding.times_ms[k])
        idx = tape.last_before(z)
        total += 10_000.0 * float(funding.rates[k]) * float(tape.price[idx]) / e
    return total


def month_mu(hourly: np.ndarray) -> float:
    """Average hourly move per ms for one month (section 5 item 2).

    Expects `n + 1` strictly positive finite prices (at each full hour and month end) with `672 <= n <= 744`.
    """
    arr = np.asarray(hourly)
    if arr.ndim != 1 or arr.dtype.kind not in ("f", "i", "u"):
        raise ValueError("hourly must be a one-dimensional numeric array")
    n_hours = arr.shape[0] - 1
    if n_hours < MIN_MONTH_HOURS or n_hours > MAX_MONTH_HOURS:
        raise ValueError(f"hourly must span {MIN_MONTH_HOURS} to {MAX_MONTH_HOURS} hours, got {n_hours}")
    vals = arr.astype(np.float64, copy=False)
    if not bool(np.all(np.isfinite(vals))) or not bool(np.all(vals > 0.0)):
        raise ValueError("hourly prices must all be finite and strictly positive")
    moves = vals[1:] / vals[:-1] - 1.0
    return float(np.mean(moves) / float(ONE_HOUR_MS))


def rest(tape: Tape, order: Order, *, delay_ms: int = DEFAULT_DELAY_MS) -> Rest:
    """Replay one order from posting at `1000 * s` to fill or end (section 2 rules 6 to 9)."""
    d_ms = _validate_delay_ms(delay_ms)
    post_ms = order.s * 1_000
    active_ms = post_ms + d_ms
    order_end_ms = active_ms + order.rest_s * 1_000
    view = _PriceView(
        rt=tape.rt,
        price=tape.price,
        sign=1.0 if order.is_buy else -1.0,
        fill_ms=0,
        mu=None,
    )
    q_order = view.to_q(order.price)

    # Rule 9: a gap row in [1000 * s, A) ends the order before the refusal check at A (rule 7).
    gap_before = _find_first_in_window(
        tape,
        post_ms,
        active_ms,
        inclusive=False,
        predicate=lambda lo, hi: tape.gap[lo:hi],
    )
    if gap_before >= 0:
        return Rest(kind="gap", end_ms=int(tape.rt[gap_before]), index=-1)

    # Rule 7: refused at A if the last trade with t < A is worse than order price, or at it with taker crossing.
    last_idx = tape.last_before(active_ms)
    last_q = view.q_one(last_idx)
    last_tb = _taker_buy_one(tape, order.is_buy, last_idx)
    if last_q < q_order or (last_q == q_order and last_tb):
        return Rest(kind="refused", end_ms=active_ms, index=-1)

    # Check any taking-back trigger in [1000 * s, min(A, 1000 * (s + T))) up front (already loaded).
    end_kind = "ran_out"
    end_ms = order_end_ms
    scan_inclusive = True
    tb_limit_ms = (order.s + order.rest_s) * 1_000
    q_tb = view.to_q(order.take_back) if order.take_back is not None else 0.0
    check_tb_live = False

    if order.take_back is not None and post_ms < tb_limit_ms:
        tb_early_end = min(active_ms, tb_limit_ms)
        tb_early_idx = _find_first_in_window(
            tape,
            post_ms,
            tb_early_end,
            inclusive=False,
            predicate=lambda lo, hi: view.q_slice(lo, hi) > q_tb,
        )
        if tb_early_idx >= 0:
            u = int(tape.rt[tb_early_idx]) // 1_000 + 1
            tb_end_ms = u * 1_000 + d_ms
            if tb_end_ms <= order_end_ms:
                end_kind = "taken_back"
                end_ms = tb_end_ms
                scan_inclusive = False
        elif active_ms < tb_limit_ms:
            check_tb_live = True

    # Rules 8 and 9: single forward scan in doubling slices from A to end_ms.
    i0 = tape.left_bound(active_ms)
    i1 = tape.right_bound(end_ms) if scan_inclusive else tape.left_bound(end_ms)
    pos = i0
    step = SLICE_START
    while pos < i1:
        hi = min(pos + step, i1)
        rt_s = tape.rt[pos:hi]
        q_s = view.q_slice(pos, hi)
        gap_s = tape.gap[pos:hi]
        tb_s = _taker_buy_slice(tape, order.is_buy, pos, hi)
        hits = np.flatnonzero(gap_s | ((~tb_s) & (q_s < q_order)))
        first_hit = int(hits[0]) if len(hits) > 0 else -1

        if check_tb_live:
            tb_hits = np.flatnonzero((rt_s < tb_limit_ms) & (q_s > q_tb))
            if len(tb_hits) > 0:
                tb_local = int(tb_hits[0])
                if first_hit < 0 or tb_local < first_hit:
                    tb_rt = int(rt_s[tb_local])
                    if tape.is_short and tb_rt >= tape.loaded_end_ms:
                        raise TapeShortError(
                            f"Take-back at rt={tb_rt} is at or after loaded_end_ms={tape.loaded_end_ms}"
                        )
                    u = tb_rt // 1_000 + 1
                    tb_end_ms = u * 1_000 + d_ms
                    if tb_end_ms <= end_ms:
                        end_kind = "taken_back"
                        end_ms = tb_end_ms
                        scan_inclusive = False
                        check_tb_live = False
                        i1 = tape.left_bound(end_ms)
                        if first_hit >= 0 and int(rt_s[first_hit]) >= end_ms:
                            first_hit = -1
                    else:
                        check_tb_live = False

        if first_hit >= 0:
            hit_idx = pos + first_hit
            hit_rt = int(tape.rt[hit_idx])
            if tape.is_short and hit_rt >= tape.loaded_end_ms:
                raise TapeShortError(f"Order event at rt={hit_rt} is at or after loaded_end_ms={tape.loaded_end_ms}")
            if bool(tape.gap[hit_idx]):
                return Rest(kind="gap", end_ms=hit_rt, index=-1)
            return Rest(kind="filled", end_ms=hit_rt, index=hit_idx)

        pos = hi
        step *= 2

    if scan_inclusive:
        tape.require_through(end_ms)
    else:
        tape.require_before(end_ms)
    return Rest(kind=end_kind, end_ms=end_ms, index=-1)


def _part_end_exit(
    tape: Tape,
    order: Order,
    fill_ms: int,
    funding: FundingHistory,
    view: _PriceView,
    ahead: bool | None,
) -> Exit:
    """Close an open position at the last trade of the part (section 2 rule 20)."""
    tape.require_end()
    last_idx = tape.rt.shape[0] - 1
    if last_idx < 0:
        raise TapeShortError("No trade in part for part_end exit")
    end_ms = int(tape.rt[last_idx])
    exit_price = view.price_one(last_idx)
    fund = funding_bp(tape, funding, fill_ms, end_ms, order.price)
    res = result_bp(order.is_buy, order.price, exit_price, False, fund)
    return Exit(
        kind="part_end",
        price=exit_price,
        resting=False,
        end_ms=end_ms,
        funding_bp=fund,
        result_bp=res,
        ahead=ahead,
    )


def _crossing_by_trade(
    tape: Tape,
    order: Order,
    fill_ms: int,
    funding: FundingHistory,
    view: _PriceView,
    kind: str,
    idx: int,
    ahead: bool | None,
) -> Exit:
    """Crossing exit triggered by the trade at `idx` (section 2 rule 18 and rule 20)."""
    t0 = int(tape.rt[idx])
    win_end = t0 + CROSS_WINDOW_MS
    if win_end >= tape.part_end_ms:
        return _part_end_exit(tape, order, fill_ms, funding, view, ahead)
    tape.require_through(win_end)
    q_min = view.q_one(idx)
    after_idx = idx + 1
    end_idx = tape.right_bound(win_end)
    if after_idx < end_idx:
        q_slice_min = view.q_min(after_idx, end_idx)
        if q_slice_min < q_min:
            q_min = q_slice_min
        end_ms = win_end
    else:
        nxt = tape.next_after(idx)
        if nxt < 0:
            return _part_end_exit(tape, order, fill_ms, funding, view, ahead)
        q_nxt = view.q_one(nxt)
        if q_nxt < q_min:
            q_min = q_nxt
        end_ms = int(tape.rt[nxt])
    exit_price = view.to_price(q_min)
    fund = funding_bp(tape, funding, fill_ms, end_ms, order.price)
    res = result_bp(order.is_buy, order.price, exit_price, False, fund)
    return Exit(
        kind=kind,
        price=exit_price,
        resting=False,
        end_ms=end_ms,
        funding_bp=fund,
        result_bp=res,
        ahead=ahead,
    )


def _crossing_by_clock(
    tape: Tape,
    order: Order,
    fill_ms: int,
    funding: FundingHistory,
    view: _PriceView,
    kind: str,
    clock_ms: int,
    ahead: bool | None,
) -> Exit:
    """Crossing exit triggered by the clock at `clock_ms` (section 2 rule 19 and rule 20)."""
    win_end = clock_ms + CROSS_WINDOW_MS
    if win_end >= tape.part_end_ms:
        return _part_end_exit(tape, order, fill_ms, funding, view, ahead)
    prev_idx = tape.last_before(clock_ms)
    i0, i1 = tape.slice_bounds(clock_ms, win_end, inclusive=True)
    q_min = view.q_one(prev_idx)
    if i0 < i1:
        q_slice_min = view.q_min(i0, i1)
        if q_slice_min < q_min:
            q_min = q_slice_min
        end_ms = win_end
    else:
        nxt = tape.first_at_or_after(win_end + 1)
        if nxt < 0:
            return _part_end_exit(tape, order, fill_ms, funding, view, ahead)
        q_nxt = view.q_one(nxt)
        if q_nxt < q_min:
            q_min = q_nxt
        end_ms = int(tape.rt[nxt])
    exit_price = view.to_price(q_min)
    fund = funding_bp(tape, funding, fill_ms, end_ms, order.price)
    res = result_bp(order.is_buy, order.price, exit_price, False, fund)
    return Exit(
        kind=kind,
        price=exit_price,
        resting=False,
        end_ms=end_ms,
        funding_bp=fund,
        result_bp=res,
        ahead=ahead,
    )


def _resting_fill_exit(
    order: Order,
    tape: Tape,
    fill_ms: int,
    funding: FundingHistory,
    kind: str,
    exit_price: float,
    end_ms: int,
    ahead: bool | None,
) -> Exit:
    """Build a resting exit (target or 60-minute resting exit, section 3 items 1 and 2)."""
    fund = funding_bp(tape, funding, fill_ms, end_ms, order.price)
    res = result_bp(order.is_buy, order.price, exit_price, True, fund)
    return Exit(
        kind=kind,
        price=exit_price,
        resting=True,
        end_ms=end_ms,
        funding_bp=fund,
        result_bp=res,
        ahead=ahead,
    )


def _scan_stop_and_resting(
    tape: Tape,
    order: Order,
    fill_ms: int,
    funding: FundingHistory,
    view: _PriceView,
    start_ms: int,
    end_ms: int,
    *,
    inclusive: bool,
    q_stop: float,
    q_rest: float,
    rest_kind: str,
    rest_price: float,
    ahead: bool | None,
) -> Exit | None:
    """Scan for stop or resting target/exit fill (rules 12, 13, 14, 16, and 21)."""
    hit_idx = _find_first_in_window(
        tape,
        start_ms,
        end_ms,
        inclusive=inclusive,
        predicate=lambda lo, hi: (
            (view.q_slice(lo, hi) <= q_stop)
            | (_taker_buy_slice(tape, order.is_buy, lo, hi) & (~tape.gap[lo:hi]) & (view.q_slice(lo, hi) > q_rest))
        ),
    )
    if hit_idx < 0:
        return None
    if view.q_one(hit_idx) <= q_stop:
        return _crossing_by_trade(tape, order, fill_ms, funding, view, "stop", hit_idx, ahead)
    hit_ms = int(tape.rt[hit_idx])
    stop_same_ms = _first_stop_in_ms(tape, view, hit_idx, hit_ms, q_stop)
    if stop_same_ms >= 0:
        return _crossing_by_trade(tape, order, fill_ms, funding, view, "stop", stop_same_ms, ahead)
    return _resting_fill_exit(order, tape, fill_ms, funding, rest_kind, rest_price, hit_ms, ahead)


def hold(
    tape: Tape,
    order: Order,
    rest: Rest,
    funding: FundingHistory,
    *,
    mu: float | None = None,
    delay_ms: int = DEFAULT_DELAY_MS,
) -> Exit:
    """Replay one filled position from `F` to exit (section 2 rules 10 to 21 and section 5 item 2)."""
    if rest.kind != "filled" or rest.index < 0:
        raise ValueError(f"hold requires a filled Rest, got {rest!r}")
    d_ms = _validate_delay_ms(delay_ms)
    mu_val = None if mu is None else _require_finite_float(mu, "mu")

    fill_ms = rest.end_ms
    g_ms = fill_ms + d_ms
    h_ms = fill_ms + ONE_HOUR_MS
    r_start_ms = h_ms + d_ms
    r_end_ms = r_start_ms + REST_EXIT_MS
    three_days_ms = fill_ms + THREE_DAYS_MS

    view = _PriceView(
        rt=tape.rt,
        price=tape.price,
        sign=1.0 if order.is_buy else -1.0,
        fill_ms=fill_ms,
        mu=mu_val,
    )
    q_stop = view.to_q(order.stop)
    q_target = view.to_q(order.target)

    # Rule 20: part ends before G.
    if g_ms >= tape.part_end_ms:
        return _part_end_exit(tape, order, fill_ms, funding, view, None)

    # Rule 11: stop already hit before G.
    last_g_idx = tape.last_before(g_ms)
    if view.q_one(last_g_idx) <= q_stop:
        return _crossing_by_clock(tape, order, fill_ms, funding, view, "stop_at_start", g_ms, None)

    # Rules 12 to 14 and 21: [G, min(H, part_end)).
    phase1_end = min(h_ms, tape.part_end_ms)
    ex = _scan_stop_and_resting(
        tape,
        order,
        fill_ms,
        funding,
        view,
        g_ms,
        phase1_end,
        inclusive=False,
        q_stop=q_stop,
        q_rest=q_target,
        rest_kind="target",
        rest_price=order.target,
        ahead=None,
    )
    if ex is not None:
        return ex
    if h_ms >= tape.part_end_ms:
        return _part_end_exit(tape, order, fill_ms, funding, view, None)

    # Rule 15: at H, check whether the position is ahead (strictly above 0 bp).
    last_h_idx = tape.last_before(h_ms)
    last_h_price = view.price_one(last_h_idx)
    fund_h = funding_bp(tape, funding, fill_ms, h_ms, order.price)
    res_h = result_bp(order.is_buy, order.price, last_h_price, False, fund_h)
    is_ahead = res_h > 0.0

    if is_ahead:
        # Ahead: target stays on until three days or part end (rule 17 and rule 20).
        phase2_end = min(three_days_ms, tape.part_end_ms)
        ex = _scan_stop_and_resting(
            tape,
            order,
            fill_ms,
            funding,
            view,
            h_ms,
            phase2_end,
            inclusive=False,
            q_stop=q_stop,
            q_rest=q_target,
            rest_kind="target",
            rest_price=order.target,
            ahead=True,
        )
        if ex is not None:
            return ex
        if three_days_ms >= tape.part_end_ms:
            return _part_end_exit(tape, order, fill_ms, funding, view, True)
        return _crossing_by_clock(tape, order, fill_ms, funding, view, "three_days", three_days_ms, True)

    # Rule 16: not ahead; target is taken away and a resting exit is placed at the last taker-buy price before H.
    rest_idx = tape.last_with_side_before(h_ms, order.is_buy)
    q_rest = view.q_one(rest_idx)
    rest_price = view.to_price(q_rest)

    # Stop stays active during [H, min(H + delay_ms, part_end)).
    wait_end = min(r_start_ms, tape.part_end_ms)
    stop_wait_idx = _find_first_in_window(
        tape,
        h_ms,
        wait_end,
        inclusive=False,
        predicate=lambda lo, hi: view.q_slice(lo, hi) <= q_stop,
    )
    if stop_wait_idx >= 0:
        return _crossing_by_trade(tape, order, fill_ms, funding, view, "stop", stop_wait_idx, False)
    if r_start_ms >= tape.part_end_ms:
        return _part_end_exit(tape, order, fill_ms, funding, view, False)

    # Refusal of the resting exit at H + delay_ms (rule 7 mirror).
    last_r_idx = tape.last_before(r_start_ms)
    last_r_q = view.q_one(last_r_idx)
    last_r_tb = _taker_buy_one(tape, order.is_buy, last_r_idx)
    if last_r_q > q_rest or (last_r_q == q_rest and not last_r_tb):
        return _crossing_by_clock(tape, order, fill_ms, funding, view, "refused_60", r_start_ms, False)

    # Resting exit active from H + delay_ms to H + delay_ms + 60_000 (inclusive when before part end).
    if r_end_ms >= tape.part_end_ms:
        ex = _scan_stop_and_resting(
            tape,
            order,
            fill_ms,
            funding,
            view,
            r_start_ms,
            tape.part_end_ms,
            inclusive=False,
            q_stop=q_stop,
            q_rest=q_rest,
            rest_kind="rest_60",
            rest_price=rest_price,
            ahead=False,
        )
        if ex is not None:
            return ex
        return _part_end_exit(tape, order, fill_ms, funding, view, False)

    ex = _scan_stop_and_resting(
        tape,
        order,
        fill_ms,
        funding,
        view,
        r_start_ms,
        r_end_ms,
        inclusive=True,
        q_stop=q_stop,
        q_rest=q_rest,
        rest_kind="rest_60",
        rest_price=rest_price,
        ahead=False,
    )
    if ex is not None:
        return ex
    return _crossing_by_clock(tape, order, fill_ms, funding, view, "ran_out_60", r_end_ms, False)
