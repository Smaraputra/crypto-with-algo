"""Search signals for one coin and one day under the exact rules of the search.

WHAT IT DOES
Defines `IDEAS` (1 through 8, all active), `IDEA8_STAND_IN`, `CrossCoin`, `cross_coin`, `Signal`, `Features`,
`features`, `signals`, `posting_valid`, and `fill_chance`. Computes all setting-independent arrays once per day in
`features(day)` (covering the day and the 60 seconds before 00:00 UTC), and computes the ten-coin cross-sectional
arrays once per day in `cross_coin(items)`. Uses exact int64 arithmetic on units of 0.00000001 for ideas 1, 5,
and 6, whole-array checks with exact cumulative-sum slack fallback for ideas 1, 2, 3, and 6, per-funding-time rank
counting for idea 7, and 50-digit `Decimal` only to fill in `Signal` objects for seconds that actually fire after
cooldown (and for idea 2 levels whose `OWN` is a float).

LOOK-AHEAD RULE
Every value used for decision second `s` (array index `i = s - day.base_s`) depends only on trades with
`rt < 1000 * s` (across all ten coins for ideas 1, 2, and 8 source 1) and on daily figures computed at 00:00 UTC
of that second's own day. The 60 seconds before 00:00 UTC of `day` are evaluated with `day.prev_daily` for the
60-second suppression rule.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Any

import numpy as np

from horizon.st1.searchdata import (
    DAY_S,
    DECIMAL_PREC,
    E8_SCALE,
    PREFIX_S,
    STEP_UNIT,
    TOTAL_S,
    DailyFigures,
    Day,
    _to_scaled_int,
    rolling_max,
    rolling_min,
    round_down,
    round_up,
)

COOLDOWN_S = 60
FEAT_START = PREFIX_S - COOLDOWN_S
FEAT_LEN = COOLDOWN_S + DAY_S
POSTING_MAX_AGE_MS = 10_000
TOUCH_REST_S = 60
TOUCH_FILL_CHANCE = 0.73
IDEA1_WIN_S = 300
IDEA1_PIECE_S = 20
IDEA1_N_PIECES = 15
IDEA1_SIDE_SHARE = 0.60
IDEA1_MIN_OTHERS = 6
IDEA2_MAX_OTHERS = 2
CROSS_COIN_COUNT = 10
# Stand-in source for idea 8 (section 6 item 6): used only if source 1 drops out in step A.
IDEA8_STAND_IN = 4
IDEA5_REST_S = 900
IDEA6_REST_S = 1_800
IDEA5_WIN_S = 3_600
IDEA5_MIN_AGE_S = 60
IDEA6_BOX_LEN_S = 14_400
IDEA6_BOX_LAG_S = 60
IDEA6_MIN_BOXES = 360
IDEA6_MIN_WIDTH_BP = 40.0
IDEA6_MIN_WIDTH_P10_SLACK = 1e-9
IDEA6_MIN_WIDTH_MUL = 250
IDEA7_PRIOR_RATES = 90
IDEA7_WIN_S = 900
IDEA8_MIN_WIDTH_BP = 100.0
IDEA8_MIN_WIDTH_MUL = 100
MIN_STOP_BP = Decimal(20)
BP_SCALE = Decimal(10_000)
ONE = Decimal(1)
TWO = Decimal(2)
POINT_SIX_SEVEN = Decimal("0.67")
SQRT_2 = math.sqrt(2.0)

# Sentinels for int64 price arrays (all valid archive prices are strictly positive).
NO_HI_E8 = -1
NO_LO_E8 = np.iinfo(np.int64).max
# Precomputed floor(log2(n)) for n in 1..3599 (index 0 unused).
_LOG2_FLOOR_WIN5 = np.array([0] + [n.bit_length() - 1 for n in range(1, IDEA5_WIN_S)], dtype=np.int64)
_WIN5_TOP_LOG = IDEA5_WIN_S.bit_length() - 1  # 11 (2^11 = 2048)
_WIN5_REM = IDEA5_WIN_S - (1 << _WIN5_TOP_LOG)  # 1552

# Note on exact int64 price conversion:
# IEEE 754 float64 has 53 bits of significand precision, representing every integer up to 2^53 (~9.0e15) exactly.
# All Binance USDT-M archive prices are far below 1e6 USDT (so price * 1e8 < 1e14). The combined float error of
# price and the exact factor 1e8 is below 1.0 * 2^-52 * 1e14 (~0.022) << 0.5, so np.rint(price * 1e8) recovers
# the exact integer count of 0.00000001 units for every price in the archive.
#
# Note on int64 overflow in level and 20 bp checks (section C4 and E):
# With price <= 1e6 USDT (H, L <= 1e14 in 1e-8 units; BTC in 2023-2024 is ~1e13):
# - 100 * H <= 1e16 and 100 * step <= 1e16 (over 900x below int64 max ~9.22e18).
# - 100 * H + E * (H - L) <= 1.25e16 (E in {0, 25}) and 100 * L + 67 * (H - L) <= 6.7e15.
# - In idea 6, 10 * P <= 1e15 and 2 * H + 3 * (H - L) <= 5e14.
# - The 20 bp check 10_000 * (order - stop) >= 20 * order reduces exactly (dividing both sides by 20) to
#   500 * (order - stop) >= order, which is <= 5e16 (over 180x below 9.22e18). Even unreduced,
#   10_000 * (order - stop) <= 1e18 < 9.22e18.
# All C4/E integer arithmetic runs only on masked valid indices (never on NO_HI_E8 or NO_LO_E8 sentinels).
#
# Note on fixed/D bp stops (section D1):
# Whenever a stop is placed at x bp with x >= 20 and rounded away from a positive entry price `order_d`,
#   buy:  stop_d = floor(order_d * (1 - x / 10_000) / step_d) * step_d <= order_d * (1 - 20 / 10_000) < order_d,
#         so (order_d - stop_d) * 10_000 >= 20 * order_d always holds (whether or not order_d lies on step_d).
#         For any target_bp > 0, target_d = ceil(order_d * (1 + target_bp / 10_000) / step_d) * step_d > order_d.
#   sell: exact mirror (stop_d > order_d, (stop_d - order_d) * 10_000 >= 20 * order_d, target_d < order_d).
# Therefore ideas 3, 4, 7, and 8 (both source 4 and source 5) decide truth from whole arrays alone once
# `order > 0` holds, and compute Decimal levels only for signals that actually fire after cooldown.

SIDE_BUY = "buy"
SIDE_SELL = "sell"
KIND_TOUCH = "touch"
KIND_LAID = "laid"


class OnHoldError(Exception):
    """Raised when an idea (or idea 8 source) that is on hold is requested."""


@dataclass(frozen=True, slots=True)
class Idea:
    """Metadata and settings grid for one idea of section 4."""

    number: int
    name: str
    thresholds: tuple[float, ...]
    choices: tuple[tuple[str, tuple[int | float | str, ...]], ...]
    on_hold: bool


IDEAS: dict[int, Idea] = {
    1: Idea(
        number=1,
        name="flush",
        thresholds=(3.0, 4.0, 5.0, 6.0, 8.0),
        choices=(("a", (1.0 / 3.0, 0.5)), ("c", (0.10, 0.25))),
        on_hold=False,
    ),
    2: Idea(
        number=2,
        name="alone",
        thresholds=(3.0, 4.0, 5.0, 6.0, 8.0),
        choices=(("a", (1.0 / 3.0, 0.5)), ("c", (0.10, 0.25))),
        on_hold=False,
    ),
    3: Idea(
        number=3,
        name="absorbed",
        thresholds=(1.0, 1.5, 2.0, 3.0, 4.0),
        choices=(("w", (120, 600)), ("m", (1.0, 1.5))),
        on_hold=False,
    ),
    4: Idea(
        number=4,
        name="three_clocks",
        thresholds=(0.10, 0.15, 0.20, 0.30, 0.40),
        choices=(("target", (30, 50)), ("stop", (30, "D"))),
        on_hold=False,
    ),
    5: Idea(
        number=5,
        name="pullback",
        thresholds=(1.0, 1.5, 2.0, 2.5, 3.0),
        choices=(("q", (0.25, 0.40)), ("e", (0.0, 0.25))),
        on_hold=False,
    ),
    6: Idea(
        number=6,
        name="quiet_box",
        thresholds=(1.0, 2.0, 3.0, 5.0, 8.0),
        choices=(("y", (1.0, 1.5)), ("stop", ("middle", "lower"))),
        on_hold=False,
    ),
    7: Idea(
        number=7,
        name="crowded_side",
        thresholds=(1.0, 1.5, 2.0, 3.0, 4.0),
        choices=(("p", (0.10, 0.20)), ("m", (1.0, 1.5))),
        on_hold=False,
    ),
    8: Idea(
        number=8,
        name="quick_close",
        thresholds=(),
        choices=(("source", (5, 1)), ("target", (100, 150, 200, 300)), ("stop", (30, 50))),
        on_hold=False,
    ),
}


@dataclass(frozen=True, slots=True)
class FundingHistory:
    """Sorted UTC millisecond settlement times and funding rates for idea 7."""

    times_ms: np.ndarray
    rates: np.ndarray


@dataclass(frozen=True, slots=True)
class CrossCoin:
    """Cross-sectional R(300) and U(300) arrays for one day across all ten coins.

    Every per-coin array has shape `(10, FEAT_LEN)`. For coin row `i` and decision offset `f`:
    - `u_300[i, f]` holds `prev_daily.u[300]` for `f < COOLDOWN_S` (0.0 if `prev_daily` is None) and `day.u[300]`
      for `f >= COOLDOWN_S`.
    - `other_down[i, f]`, `other_up[i, f]`: counts of the other nine coins with finite `R(300)` and `U(300) > 0`
      whose move is at least their `U(300)` down (`-R >= U`) or up (`R >= U`).
    - `other_moved[i, f]`: count of the other nine coins with `abs(R(300)) >= U(300)`, counting a coin whose
      `U(300)` is 0 or that has no valid `R(300)` as moved.
    - `other_median_r300[i, f]`: median `R(300)` of the other nine coins, with any coin whose `U(300)` is 0 or
      that has no valid `R(300)` standing as 0.0.
    """

    start_s: int
    base_s: int
    symbols: tuple[str, ...]
    symbol_index: dict[str, int]
    r_300: np.ndarray
    u_300: np.ndarray
    other_down: np.ndarray
    other_up: np.ndarray
    other_moved: np.ndarray
    other_median_r300: np.ndarray


@dataclass(frozen=True, slots=True)
class Signal:
    """One signal after the 60-second suppression rule (section 2 rule 2) and before rules 3 to 5."""

    coin: str
    side: str
    s: int
    kind: str
    price: float
    rest_s: int
    target: float
    stop: float
    strength: float
    x_bp: float


@dataclass(frozen=True, slots=True)
class Features:
    """Setting-independent arrays for one day and the 60 seconds before 00:00 UTC.

    Every per-decision array has length `FEAT_LEN` (86,460). Offset `f` corresponds to decision second
    `s = start_s - COOLDOWN_S + f` (index `i = FEAT_START + f` in `day` arrays):
    - `f` in `[0, 60)`: the 60 seconds before 00:00 UTC (evaluated with `day.prev_daily`).
    - `f` in `[60, 86460)`: the 86,400 seconds of `day` (evaluated with `day`'s daily figures).
    Every value at offset `f` uses only trades with `rt < 1000 * s`.
    """

    start_s: int
    base_s: int
    s_arr: np.ndarray
    t_arr_ms: np.ndarray
    p_s: np.ndarray
    p_s_e8: np.ndarray
    p_s_valid: np.ndarray
    b_s: np.ndarray
    a_s: np.ndarray
    b_s_e8: np.ndarray
    a_s_e8: np.ndarray
    has_ba: np.ndarray
    has_trade_prev: np.ndarray
    buy_csum: np.ndarray
    sell_csum: np.ndarray
    tot_val: np.ndarray
    val_csum: np.ndarray
    net_sell_120: np.ndarray
    net_sell_600: np.ndarray
    val_60: np.ndarray
    buy_300: np.ndarray
    sell_300: np.ndarray
    val_300: np.ndarray
    buy_last20: np.ndarray
    sell_last20: np.ndarray
    buy_max20: np.ndarray
    sell_max20: np.ndarray
    p_prev300: np.ndarray
    p_prev300_e8: np.ndarray
    p_prev300_valid: np.ndarray
    win300_hi: np.ndarray
    win300_lo: np.ndarray
    win300_hi_e8: np.ndarray
    win300_lo_e8: np.ndarray
    win300_has: np.ndarray
    r_120: np.ndarray
    r_300: np.ndarray
    r_600: np.ndarray
    r_900: np.ndarray
    box_hi: np.ndarray
    box_lo: np.ndarray
    box_hi_e8: np.ndarray
    box_lo_e8: np.ndarray
    box_width_bp: np.ndarray
    box_has: np.ndarray
    win3600_hi: np.ndarray
    win3600_lo: np.ndarray
    win3600_hi_e8: np.ndarray
    win3600_lo_e8: np.ndarray
    win3600_width_bp: np.ndarray
    win3600_has: np.ndarray
    i4_long_prod: np.ndarray
    i4_short_prod: np.ndarray
    i5_long_hi_e8: np.ndarray
    i5_long_lo_e8: np.ndarray
    i5_long_move: np.ndarray
    i5_long_ok: np.ndarray
    i5_short_lo_e8: np.ndarray
    i5_short_hi_e8: np.ndarray
    i5_short_move: np.ndarray
    i5_short_ok: np.ndarray


def _dec(x: int | float) -> Decimal:
    return Decimal(x) if isinstance(x, int) and not isinstance(x, bool) else Decimal(repr(float(x)))


def _round_frac_down(num: Decimal, den: int, step_d: Decimal) -> Decimal:
    """Exact `floor(num / (den * step_d)) * step_d` on finite `Decimal` values."""
    if den <= 0:
        raise ValueError(f"Denominator must be positive, got {den!r}")
    if step_d <= 0:
        raise ValueError(f"Price step must be positive, got {step_d!r}")
    _, _, exp_n = num.as_tuple()
    _, _, exp_s = step_d.as_tuple()
    if not isinstance(exp_n, int) or not isinstance(exp_s, int):
        raise ValueError(f"Expected finite Decimal values, got {num!r}, {step_d!r}")
    scale = max(-exp_n, -exp_s, 0)
    int_n = _to_scaled_int(num, scale)
    int_d = den * _to_scaled_int(step_d, scale)
    q = int_n // int_d
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        return Decimal(q) * step_d


def _round_frac_up(num: Decimal, den: int, step_d: Decimal) -> Decimal:
    """Exact `ceil(num / (den * step_d)) * step_d` on finite `Decimal` values."""
    if den <= 0:
        raise ValueError(f"Denominator must be positive, got {den!r}")
    if step_d <= 0:
        raise ValueError(f"Price step must be positive, got {step_d!r}")
    _, _, exp_n = num.as_tuple()
    _, _, exp_s = step_d.as_tuple()
    if not isinstance(exp_n, int) or not isinstance(exp_s, int):
        raise ValueError(f"Expected finite Decimal values, got {num!r}, {step_d!r}")
    scale = max(-exp_n, -exp_s, 0)
    int_n = _to_scaled_int(num, scale)
    int_d = den * _to_scaled_int(step_d, scale)
    q = -((-int_n) // int_d)
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        return Decimal(q) * step_d


def _a_den(a: float) -> int:
    if a == 1.0 / 3.0:
        return 3
    if a == 0.5:
        return 2
    raise ValueError(f"Unsupported idea 1/2 parameter a={a!r}")


def _c_den(c: float) -> int:
    if c == 0.10:
        return 10
    if c == 0.25:
        return 4
    raise ValueError(f"Unsupported idea 1/2 parameter c={c!r}")


def _step_decimal(step_e8: int) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        return Decimal(step_e8) * STEP_UNIT


def _stop_and_target_ok(is_buy: bool, order_d: Decimal, target_d: Decimal, stop_d: Decimal) -> bool:
    """Section 2 rule 1: target and stop lie strictly on their sides, rounded stop >= 20 bp from order."""
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        if is_buy:
            return target_d > order_d and stop_d < order_d and (order_d - stop_d) * BP_SCALE >= order_d * MIN_STOP_BP
        return target_d < order_d and stop_d > order_d and (stop_d - order_d) * BP_SCALE >= order_d * MIN_STOP_BP


def _bp_levels(
    is_buy: bool, order_d: Decimal, target_bp: Decimal, stop_bp: Decimal, step_d: Decimal
) -> tuple[Decimal, Decimal]:
    """Compute rounded linear target and stop prices at given bp offsets from `order_d`."""
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        if is_buy:
            target_d = round_up(order_d * (ONE + target_bp / BP_SCALE), step_d)
            stop_d = round_down(order_d * (ONE - stop_bp / BP_SCALE), step_d)
        else:
            target_d = round_down(order_d * (ONE - target_bp / BP_SCALE), step_d)
            stop_d = round_up(order_d * (ONE + stop_bp / BP_SCALE), step_d)
    return target_d, stop_d


def _laid_x_bp(is_buy: bool, p_s_d: Decimal, order_d: Decimal) -> float:
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        diff = (p_s_d - order_d) if is_buy else (order_d - p_s_d)
        return float(diff * BP_SCALE / p_s_d)


def _day_daily(day: Day) -> DailyFigures:
    return DailyFigures(u=day.u, v=day.v, d_bp=day.d_bp, step_e8=day.step_e8, box_widths=day.box_widths)


def _log_return_arr(last_price: np.ndarray, p_s: np.ndarray, p_s_valid: np.ndarray, w: int) -> np.ndarray:
    # p_prev[f]: last price with rt < 1000 * (s - w).
    p_prev = last_price[FEAT_START - w - 1 : TOTAL_S - w - 1]
    valid = p_s_valid & np.isfinite(p_prev) & (p_prev > 0.0)
    out = np.full(FEAT_LEN, np.nan, dtype=np.float64)
    if np.any(valid):
        out[valid] = 10_000.0 * np.log(p_s[valid] / p_prev[valid])
    return out


def _build_idea5_features(
    day: Day,
    has_ba: np.ndarray,
    p_s_valid: np.ndarray,
    s_arr: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Build exact int64 idea 5 arrays (section C) for all `FEAT_LEN` decision seconds."""
    base_off = FEAT_START - IDEA5_WIN_S  # 11_340: earliest second read by any [s - 3600, s) window.
    end_off = TOTAL_S - 1  # 101_399: exclusive end of seconds read by any [s - 3600, s) window.
    arr_len = end_off - base_off  # 90_059

    t_min_ms = (day.base_s + base_off) * 1000
    t_max_ms = (day.base_s + end_off) * 1000
    i0 = int(np.searchsorted(day.trade_rt, t_min_ms, side="left"))
    i1 = int(np.searchsorted(day.trade_rt, t_max_ms, side="left"))

    if i1 <= i0:
        z_i64 = np.zeros(FEAT_LEN, dtype=np.int64)
        z_f64 = np.zeros(FEAT_LEN, dtype=np.float64)
        z_bool = np.zeros(FEAT_LEN, dtype=np.bool_)
        return (z_i64, z_i64, z_f64, z_bool, z_i64, z_i64, z_f64, z_bool)

    rt = day.trade_rt[i0:i1]
    px_e8 = np.rint(day.trade_price[i0:i1] * E8_SCALE).astype(np.int64)
    sec = (rt // 1000) - (day.base_s + base_off)
    m = len(rt)

    # Group contiguous trades by second u in [0, arr_len).
    is_sec_start = np.empty(m, dtype=np.bool_)
    is_sec_start[0] = True
    if m > 1:
        is_sec_start[1:] = sec[1:] != sec[:-1]
    sec_starts = np.flatnonzero(is_sec_start)
    uniq_sec = sec[sec_starts]
    sec_ends = np.empty(len(sec_starts), dtype=np.int64)
    sec_ends[:-1] = sec_starts[1:]
    sec_ends[-1] = m
    counts = sec_ends - sec_starts

    # C1 (long): highest price in u, rt of the LAST trade with that price, lowest price strictly before it in u.
    hi_of_u = np.maximum.reduceat(px_e8, sec_starts)
    hi_s = np.full(arr_len, NO_HI_E8, dtype=np.int64)
    hi_rt_s = np.full(arr_len, -1, dtype=np.int64)
    lo_before_hi_s = np.full(arr_len, NO_LO_E8, dtype=np.int64)
    hi_s[uniq_sec] = hi_of_u

    is_hi = px_e8 == np.repeat(hi_of_u, counts)
    hi_idx = np.flatnonzero(is_hi)
    hi_sec = sec[hi_idx]
    is_last_hi = np.empty(len(hi_idx), dtype=np.bool_)
    is_last_hi[:-1] = hi_sec[:-1] != hi_sec[1:]
    is_last_hi[-1] = True
    last_hi_pos = hi_idx[is_last_hi]
    hi_rt_s[uniq_sec] = rt[last_hi_pos]

    has_bh = last_hi_pos > sec_starts
    if np.any(has_bh):
        bh_s = sec_starts[has_bh]
        bh_e = last_hi_pos[has_bh]
        bh_pairs = np.empty(2 * len(bh_s), dtype=np.int64)
        bh_pairs[0::2] = bh_s
        bh_pairs[1::2] = bh_e
        lo_before_hi_s[uniq_sec[has_bh]] = np.minimum.reduceat(px_e8, bh_pairs)[0::2]

    # C1 (short mirror): lowest price in u, rt of the LAST trade with that price, highest price strictly before it.
    lo_of_u = np.minimum.reduceat(px_e8, sec_starts)
    lo_s = np.full(arr_len, NO_LO_E8, dtype=np.int64)
    lo_rt_s = np.full(arr_len, -1, dtype=np.int64)
    hi_before_lo_s = np.full(arr_len, NO_HI_E8, dtype=np.int64)
    lo_s[uniq_sec] = lo_of_u

    is_lo = px_e8 == np.repeat(lo_of_u, counts)
    lo_idx = np.flatnonzero(is_lo)
    lo_sec = sec[lo_idx]
    is_last_lo = np.empty(len(lo_idx), dtype=np.bool_)
    is_last_lo[:-1] = lo_sec[:-1] != lo_sec[1:]
    is_last_lo[-1] = True
    last_lo_pos = lo_idx[is_last_lo]
    lo_rt_s[uniq_sec] = rt[last_lo_pos]

    has_bl = last_lo_pos > sec_starts
    if np.any(has_bl):
        bl_s = sec_starts[has_bl]
        bl_e = last_lo_pos[has_bl]
        bl_pairs = np.empty(2 * len(bl_s), dtype=np.int64)
        bl_pairs[0::2] = bl_s
        bl_pairs[1::2] = bl_e
        hi_before_lo_s[uniq_sec[has_bl]] = np.maximum.reduceat(px_e8, bl_pairs)[0::2]

    # C2 (long): argmax sparse table over [s - 3600, s), preferring the later second on ties.
    # Also save max_tbl[k] for C3 short range-max queries.
    max_val_cur = hi_s
    max_pos_cur = np.arange(arr_len, dtype=np.int64)
    max_tbl: list[np.ndarray] = [hi_s]
    for j in range(1, _WIN5_TOP_LOG + 1):
        shift = 1 << (j - 1)
        lv = max_val_cur[:-shift]
        rv = max_val_cur[shift:]
        take_r = rv >= lv
        max_val_cur = np.where(take_r, rv, lv)
        max_pos_cur = np.where(take_r, max_pos_cur[shift:], max_pos_cur[:-shift])
        max_tbl.append(max_val_cur)
    lv_m = max_val_cur[:-_WIN5_REM]
    rv_m = max_val_cur[_WIN5_REM:]
    take_rm = rv_m >= lv_m
    w_hi_e8 = np.where(take_rm, rv_m, lv_m)
    u_hi_pos = np.where(take_rm, max_pos_cur[_WIN5_REM:], max_pos_cur[:-_WIN5_REM])

    # C2 (short mirror): argmin sparse table over [s - 3600, s), preferring the later second on ties.
    # Also save min_tbl[k] for C3 long range-min queries.
    min_val_cur = lo_s
    min_pos_cur = np.arange(arr_len, dtype=np.int64)
    min_tbl: list[np.ndarray] = [lo_s]
    for j in range(1, _WIN5_TOP_LOG + 1):
        shift = 1 << (j - 1)
        lv = min_val_cur[:-shift]
        rv = min_val_cur[shift:]
        take_r = rv <= lv
        min_val_cur = np.where(take_r, rv, lv)
        min_pos_cur = np.where(take_r, min_pos_cur[shift:], min_pos_cur[:-shift])
        min_tbl.append(min_val_cur)
    lv_n = min_val_cur[:-_WIN5_REM]
    rv_n = min_val_cur[_WIN5_REM:]
    take_rn = rv_n <= lv_n
    w_lo_e8 = np.where(take_rn, rv_n, lv_n)
    u_lo_pos = np.where(take_rn, min_pos_cur[_WIN5_REM:], min_pos_cur[:-_WIN5_REM])

    f_idx = np.arange(FEAT_LEN, dtype=np.int64)
    u_hi_span = u_hi_pos - f_idx
    u_lo_span = u_lo_pos - f_idx
    age_cutoff_ms = (s_arr - IDEA5_MIN_AGE_S) * 1000

    # C3 (long): min over [s - 3600, u*) grouped by floor(log2(span)) (at most 12 groups),
    # combined with the intra-second low before the last highest trade in u*.
    u_hi_rt = hi_rt_s[u_hi_pos]
    valid_hi = (w_hi_e8 > 0) & has_ba & p_s_valid & (u_hi_rt >= 0) & (u_hi_rt <= age_cutoff_ms)
    k_hi = _LOG2_FLOOR_WIN5[u_hi_span]
    lo_before_u = np.full(FEAT_LEN, NO_LO_E8, dtype=np.int64)
    has_prior_hi = valid_hi & (u_hi_span > 0)
    if np.any(has_prior_hi):
        for k_lvl in range(_WIN5_TOP_LOG + 1):
            idx = np.flatnonzero(has_prior_hi & (k_hi == k_lvl))
            if len(idx) == 0:
                continue
            step = 1 << k_lvl
            tbl = min_tbl[k_lvl]
            lo_before_u[idx] = np.minimum(tbl[idx], tbl[idx + u_hi_span[idx] - step])
    long_lo_e8 = np.minimum(lo_before_u, lo_before_hi_s[u_hi_pos])
    long_ok = valid_hi & (long_lo_e8 > 0) & (long_lo_e8 < w_hi_e8)
    long_move = np.zeros(FEAT_LEN, dtype=np.float64)
    if np.any(long_ok):
        long_move[long_ok] = 10_000.0 * np.log(w_hi_e8[long_ok] / long_lo_e8[long_ok])

    # C3 (short mirror): max over [s - 3600, u*) grouped by floor(log2(span)),
    # combined with the intra-second high before the last lowest trade in u*.
    u_lo_rt = lo_rt_s[u_lo_pos]
    valid_lo = (w_lo_e8 > 0) & (w_lo_e8 < NO_LO_E8) & has_ba & p_s_valid & (u_lo_rt >= 0) & (u_lo_rt <= age_cutoff_ms)
    k_lo = _LOG2_FLOOR_WIN5[u_lo_span]
    hi_before_u = np.full(FEAT_LEN, NO_HI_E8, dtype=np.int64)
    has_prior_lo = valid_lo & (u_lo_span > 0)
    if np.any(has_prior_lo):
        for k_lvl in range(_WIN5_TOP_LOG + 1):
            idx = np.flatnonzero(has_prior_lo & (k_lo == k_lvl))
            if len(idx) == 0:
                continue
            step = 1 << k_lvl
            tbl = max_tbl[k_lvl]
            hi_before_u[idx] = np.maximum(tbl[idx], tbl[idx + u_lo_span[idx] - step])
    short_hi_e8 = np.maximum(hi_before_u, hi_before_lo_s[u_lo_pos])
    short_ok = valid_lo & (short_hi_e8 > w_lo_e8)
    short_move = np.zeros(FEAT_LEN, dtype=np.float64)
    if np.any(short_ok):
        short_move[short_ok] = 10_000.0 * np.log(short_hi_e8[short_ok] / w_lo_e8[short_ok])

    return (w_hi_e8, long_lo_e8, long_move, long_ok, w_lo_e8, short_hi_e8, short_move, short_ok)


def features(day: Day) -> Features:
    """Compute all setting-independent arrays for `day` and the 60 seconds before 00:00 UTC."""
    s_arr = (day.start_s - COOLDOWN_S) + np.arange(FEAT_LEN, dtype=np.int64)
    t_arr_ms = s_arr * 1000

    # State strictly before second s (read from day index i - 1).
    sl_prev = slice(FEAT_START - 1, TOTAL_S - 1)
    p_s = day.last_price[sl_prev]
    p_s_valid = np.isfinite(p_s) & (p_s > 0.0)
    p_s_e8 = np.zeros(FEAT_LEN, dtype=np.int64)
    if np.any(p_s_valid):
        p_s_e8[p_s_valid] = np.rint(p_s[p_s_valid] * E8_SCALE).astype(np.int64)
    b_s = day.last_sell_price[sl_prev]
    a_s = day.last_buy_price[sl_prev]
    b_s_ok = np.isfinite(b_s) & (b_s > 0.0)
    a_s_ok = np.isfinite(a_s) & (a_s > 0.0)
    b_s_e8 = np.zeros(FEAT_LEN, dtype=np.int64)
    a_s_e8 = np.zeros(FEAT_LEN, dtype=np.int64)
    if np.any(b_s_ok):
        b_s_e8[b_s_ok] = np.rint(b_s[b_s_ok] * E8_SCALE).astype(np.int64)
    if np.any(a_s_ok):
        a_s_e8[a_s_ok] = np.rint(a_s[a_s_ok] * E8_SCALE).astype(np.int64)
    has_ba = (day.last_sell_rt[sl_prev] >= 0) & (day.last_buy_rt[sl_prev] >= 0)
    has_trade_prev = day.trade_count[sl_prev] >= 1

    # Cumulative trade values: csum[t] holds the sum over day seconds 0 .. t - 1.
    buy_csum = np.empty(TOTAL_S + 1, dtype=np.float64)
    sell_csum = np.empty(TOTAL_S + 1, dtype=np.float64)
    val_csum = np.empty(TOTAL_S + 1, dtype=np.float64)
    buy_csum[0] = 0.0
    sell_csum[0] = 0.0
    val_csum[0] = 0.0
    tot_val = day.buy_val + day.sell_val
    np.cumsum(day.buy_val, out=buy_csum[1:])
    np.cumsum(day.sell_val, out=sell_csum[1:])
    np.cumsum(tot_val, out=val_csum[1:])

    net_sell_120 = (sell_csum[FEAT_START:TOTAL_S] - sell_csum[FEAT_START - 120 : TOTAL_S - 120]) - (
        buy_csum[FEAT_START:TOTAL_S] - buy_csum[FEAT_START - 120 : TOTAL_S - 120]
    )
    net_sell_600 = (sell_csum[FEAT_START:TOTAL_S] - sell_csum[FEAT_START - 600 : TOTAL_S - 600]) - (
        buy_csum[FEAT_START:TOTAL_S] - buy_csum[FEAT_START - 600 : TOTAL_S - 600]
    )
    val_60 = val_csum[FEAT_START:TOTAL_S] - val_csum[FEAT_START - 60 : TOTAL_S - 60]

    # Idea 1 and 2 window [s - 300, s) values by side and 15 pieces of 20 s counted back from s.
    buy_300 = buy_csum[FEAT_START:TOTAL_S] - buy_csum[FEAT_START - IDEA1_WIN_S : TOTAL_S - IDEA1_WIN_S]
    sell_300 = sell_csum[FEAT_START:TOTAL_S] - sell_csum[FEAT_START - IDEA1_WIN_S : TOTAL_S - IDEA1_WIN_S]
    val_300 = val_csum[FEAT_START:TOTAL_S] - val_csum[FEAT_START - IDEA1_WIN_S : TOTAL_S - IDEA1_WIN_S]
    buy_last20 = buy_csum[FEAT_START:TOTAL_S] - buy_csum[FEAT_START - IDEA1_PIECE_S : TOTAL_S - IDEA1_PIECE_S]
    sell_last20 = sell_csum[FEAT_START:TOTAL_S] - sell_csum[FEAT_START - IDEA1_PIECE_S : TOTAL_S - IDEA1_PIECE_S]
    buy_max20 = buy_last20.copy()
    sell_max20 = sell_last20.copy()
    for m in range(1, IDEA1_N_PIECES):
        hi_off = m * IDEA1_PIECE_S
        lo_off = hi_off + IDEA1_PIECE_S
        bp = buy_csum[FEAT_START - hi_off : TOTAL_S - hi_off] - buy_csum[FEAT_START - lo_off : TOTAL_S - lo_off]
        sp = sell_csum[FEAT_START - hi_off : TOTAL_S - hi_off] - sell_csum[FEAT_START - lo_off : TOTAL_S - lo_off]
        np.maximum(buy_max20, bp, out=buy_max20)
        np.maximum(sell_max20, sp, out=sell_max20)

    # P(s - 300) and [s - 300, s) highs and lows for ideas 1 and 2.
    p_prev300 = day.last_price[FEAT_START - IDEA1_WIN_S - 1 : TOTAL_S - IDEA1_WIN_S - 1]
    p_prev300_valid = np.isfinite(p_prev300) & (p_prev300 > 0.0)
    p_prev300_e8 = np.zeros(FEAT_LEN, dtype=np.int64)
    if np.any(p_prev300_valid):
        p_prev300_e8[p_prev300_valid] = np.rint(p_prev300[p_prev300_valid] * E8_SCALE).astype(np.int64)

    w300_lo_idx = FEAT_START - IDEA1_WIN_S
    w300_hi_idx = TOTAL_S - 1
    win300_hi = rolling_max(day.high[w300_lo_idx:w300_hi_idx], IDEA1_WIN_S)
    win300_lo = rolling_min(day.low[w300_lo_idx:w300_hi_idx], IDEA1_WIN_S)
    win300_has = np.isfinite(win300_hi) & np.isfinite(win300_lo) & (win300_lo > 0.0) & (win300_hi >= win300_lo)
    win300_hi_e8 = np.zeros(FEAT_LEN, dtype=np.int64)
    win300_lo_e8 = np.zeros(FEAT_LEN, dtype=np.int64)
    if np.any(win300_has):
        win300_hi_e8[win300_has] = np.rint(win300_hi[win300_has] * E8_SCALE).astype(np.int64)
        win300_lo_e8[win300_has] = np.rint(win300_lo[win300_has] * E8_SCALE).astype(np.int64)

    r_120 = _log_return_arr(day.last_price, p_s, p_s_valid, 120)
    r_300 = _log_return_arr(day.last_price, p_s, p_s_valid, IDEA1_WIN_S)
    r_600 = _log_return_arr(day.last_price, p_s, p_s_valid, 600)
    r_900 = _log_return_arr(day.last_price, p_s, p_s_valid, IDEA7_WIN_S)

    # Box highs and lows over [s - 14460, s - 60) for idea 6.
    b_lo_idx = FEAT_START - IDEA6_BOX_LEN_S - IDEA6_BOX_LAG_S
    b_hi_idx = TOTAL_S - IDEA6_BOX_LAG_S - 1
    box_hi = rolling_max(day.high[b_lo_idx:b_hi_idx], IDEA6_BOX_LEN_S)
    box_lo = rolling_min(day.low[b_lo_idx:b_hi_idx], IDEA6_BOX_LEN_S)
    box_has = np.isfinite(box_hi) & np.isfinite(box_lo) & (box_lo > 0.0) & (box_hi >= box_lo)
    box_hi_e8 = np.zeros(FEAT_LEN, dtype=np.int64)
    box_lo_e8 = np.zeros(FEAT_LEN, dtype=np.int64)
    box_width_bp = np.zeros(FEAT_LEN, dtype=np.float64)
    if np.any(box_has):
        box_hi_e8[box_has] = np.rint(box_hi[box_has] * E8_SCALE).astype(np.int64)
        box_lo_e8[box_has] = np.rint(box_lo[box_has] * E8_SCALE).astype(np.int64)
        box_width_bp[box_has] = 10_000.0 * (box_hi[box_has] - box_lo[box_has]) / box_lo[box_has]

    # Window highs, lows (exact int64 in 1e-8 units), and width bp over [s - 3600, s) (idea 8 width filter).
    w_lo_idx = FEAT_START - IDEA5_WIN_S
    w_hi_idx = TOTAL_S - 1
    win3600_hi = rolling_max(day.high[w_lo_idx:w_hi_idx], IDEA5_WIN_S)
    win3600_lo = rolling_min(day.low[w_lo_idx:w_hi_idx], IDEA5_WIN_S)
    win3600_has = np.isfinite(win3600_hi) & np.isfinite(win3600_lo) & (win3600_lo > 0.0) & (win3600_hi >= win3600_lo)
    win3600_hi_e8 = np.zeros(FEAT_LEN, dtype=np.int64)
    win3600_lo_e8 = np.zeros(FEAT_LEN, dtype=np.int64)
    win3600_width_bp = np.zeros(FEAT_LEN, dtype=np.float64)
    if np.any(win3600_has):
        w_hi_v = win3600_hi[win3600_has]
        w_lo_v = win3600_lo[win3600_has]
        win3600_hi_e8[win3600_has] = np.rint(w_hi_v * E8_SCALE).astype(np.int64)
        win3600_lo_e8[win3600_has] = np.rint(w_lo_v * E8_SCALE).astype(np.int64)
        win3600_width_bp[win3600_has] = 10_000.0 * (w_hi_v - w_lo_v) / w_lo_v

    # Idea 4 setting-independent flow products (day.flow_* already hold values up to and without second s).
    fast_now = day.flow_fast[FEAT_START:TOTAL_S]
    fast_prev = day.flow_fast[FEAT_START - 1 : TOTAL_S - 1]
    mid_now = day.flow_mid[FEAT_START:TOTAL_S]
    slow_now = day.flow_slow[FEAT_START:TOTAL_S]
    i4_base = (
        has_ba
        & has_trade_prev
        & np.isfinite(fast_now)
        & np.isfinite(fast_prev)
        & np.isfinite(mid_now)
        & np.isfinite(slow_now)
    )
    i4_long_mask = i4_base & (slow_now > 0.0) & (mid_now < 0.0) & (fast_prev < 0.0) & (fast_now >= 0.0)
    i4_short_mask = i4_base & (slow_now < 0.0) & (mid_now > 0.0) & (fast_prev > 0.0) & (fast_now <= 0.0)
    i4_long_prod = np.full(FEAT_LEN, -1.0, dtype=np.float64)
    if np.any(i4_long_mask):
        i4_long_prod[i4_long_mask] = slow_now[i4_long_mask] * (-mid_now[i4_long_mask])
    i4_short_prod = np.full(FEAT_LEN, -1.0, dtype=np.float64)
    if np.any(i4_short_mask):
        i4_short_prod[i4_short_mask] = (-slow_now[i4_short_mask]) * mid_now[i4_short_mask]

    (
        i5_long_hi_e8,
        i5_long_lo_e8,
        i5_long_move,
        i5_long_ok,
        i5_short_lo_e8,
        i5_short_hi_e8,
        i5_short_move,
        i5_short_ok,
    ) = _build_idea5_features(day, has_ba, p_s_valid, s_arr)

    return Features(
        start_s=day.start_s,
        base_s=day.base_s,
        s_arr=s_arr,
        t_arr_ms=t_arr_ms,
        p_s=p_s,
        p_s_e8=p_s_e8,
        p_s_valid=p_s_valid,
        b_s=b_s,
        a_s=a_s,
        b_s_e8=b_s_e8,
        a_s_e8=a_s_e8,
        has_ba=has_ba,
        has_trade_prev=has_trade_prev,
        buy_csum=buy_csum,
        sell_csum=sell_csum,
        tot_val=tot_val,
        val_csum=val_csum,
        net_sell_120=net_sell_120,
        net_sell_600=net_sell_600,
        val_60=val_60,
        buy_300=buy_300,
        sell_300=sell_300,
        val_300=val_300,
        buy_last20=buy_last20,
        sell_last20=sell_last20,
        buy_max20=buy_max20,
        sell_max20=sell_max20,
        p_prev300=p_prev300,
        p_prev300_e8=p_prev300_e8,
        p_prev300_valid=p_prev300_valid,
        win300_hi=win300_hi,
        win300_lo=win300_lo,
        win300_hi_e8=win300_hi_e8,
        win300_lo_e8=win300_lo_e8,
        win300_has=win300_has,
        r_120=r_120,
        r_300=r_300,
        r_600=r_600,
        r_900=r_900,
        box_hi=box_hi,
        box_lo=box_lo,
        box_hi_e8=box_hi_e8,
        box_lo_e8=box_lo_e8,
        box_width_bp=box_width_bp,
        box_has=box_has,
        win3600_hi=win3600_hi,
        win3600_lo=win3600_lo,
        win3600_hi_e8=win3600_hi_e8,
        win3600_lo_e8=win3600_lo_e8,
        win3600_width_bp=win3600_width_bp,
        win3600_has=win3600_has,
        i4_long_prod=i4_long_prod,
        i4_short_prod=i4_short_prod,
        i5_long_hi_e8=i5_long_hi_e8,
        i5_long_lo_e8=i5_long_lo_e8,
        i5_long_move=i5_long_move,
        i5_long_ok=i5_long_ok,
        i5_short_lo_e8=i5_short_lo_e8,
        i5_short_hi_e8=i5_short_hi_e8,
        i5_short_move=i5_short_move,
        i5_short_ok=i5_short_ok,
    )


def cross_coin(items: Sequence[tuple[Day, Features]]) -> CrossCoin:
    """Build cross-sectional arrays for one day across all ten coins from `(Day, Features)` pairs."""
    n = len(items)
    if n != CROSS_COIN_COUNT:
        raise ValueError(f"cross_coin requires exactly {CROSS_COIN_COUNT} coins, got {n}")

    first_day, first_feats = items[0]
    start_s = first_day.start_s
    base_s = first_day.base_s
    symbols: list[str] = []
    symbol_index: dict[str, int] = {}
    r_300 = np.empty((n, FEAT_LEN), dtype=np.float64)
    u_300 = np.empty((n, FEAT_LEN), dtype=np.float64)

    for idx, (day, feats) in enumerate(items):
        if day.start_s != start_s or day.base_s != base_s:
            raise ValueError(
                f"Mismatched day bounds in cross_coin for {day.symbol}: "
                f"expected ({base_s}, {start_s}), got ({day.base_s}, {day.start_s})"
            )
        if feats.start_s != start_s or feats.base_s != base_s:
            raise ValueError(f"Features day bounds ({feats.base_s}, {feats.start_s}) do not match Day for {day.symbol}")
        if day.symbol in symbol_index:
            raise ValueError(f"Duplicate symbol {day.symbol!r} in cross_coin")
        symbols.append(day.symbol)
        symbol_index[day.symbol] = idx
        r_300[idx] = feats.r_300
        u_prev = float(day.prev_daily.u[IDEA1_WIN_S]) if day.prev_daily is not None else 0.0
        u_300[idx, :COOLDOWN_S] = u_prev
        u_300[idx, COOLDOWN_S:] = float(day.u[IDEA1_WIN_S])

    # A coin with U(300) <= 0 or no valid R(300) does not count for idea 1,
    # counts as moved for idea 2, and stands as 0.0 in the median.
    valid_ru = np.isfinite(r_300) & (u_300 > 0.0)
    down_move = (valid_ru & (-r_300 >= u_300)).astype(np.int8)
    up_move = (valid_ru & (r_300 >= u_300)).astype(np.int8)
    moved_any = ((~valid_ru) | (np.abs(r_300) >= u_300)).astype(np.int8)

    other_down = np.sum(down_move, axis=0, dtype=np.int8)[None, :] - down_move
    other_up = np.sum(up_move, axis=0, dtype=np.int8)[None, :] - up_move
    other_moved = np.sum(moved_any, axis=0, dtype=np.int8)[None, :] - moved_any

    # Median of the other 9 coins per second: sort all 10 once, then drop each coin's own rank.
    # For sorted length-10 values, removing index <= 4 leaves sorted[5] as the median of 9;
    # removing index >= 5 leaves sorted[4] as the median of 9.
    r_for_med = np.where(valid_ru, r_300, 0.0)
    order = np.argsort(r_for_med, axis=0)
    cols = np.arange(FEAT_LEN, dtype=np.int64)[None, :]
    sorted_r = r_for_med[order, cols]
    rank = np.empty_like(order)
    rank[order, cols] = np.arange(n, dtype=order.dtype)[:, None]
    other_median_r300 = np.where(rank <= 4, sorted_r[5][None, :], sorted_r[4][None, :])

    return CrossCoin(
        start_s=start_s,
        base_s=base_s,
        symbols=tuple(symbols),
        symbol_index=symbol_index,
        r_300=r_300,
        u_300=u_300,
        other_down=other_down,
        other_up=other_up,
        other_moved=other_moved,
        other_median_r300=other_median_r300,
    )


def _apply_cooldown(true_prev: np.ndarray, true_today: np.ndarray) -> np.ndarray:
    """Section 2 rule 2: True at offset `j` iff true at `j` and false at all 60 seconds before."""
    ext = np.concatenate((true_prev, true_today))
    csum = np.empty(len(ext) + 1, dtype=np.int64)
    csum[0] = 0
    np.cumsum(ext, out=csum[1:])
    prior_60 = csum[COOLDOWN_S : COOLDOWN_S + DAY_S] - csum[:DAY_S]
    return true_today & (prior_60 == 0)


def _validate_choice(idea: int, k: float, choice: tuple[Any, ...]) -> None:
    if idea not in IDEAS:
        raise ValueError(f"Unknown idea number: {idea!r}")
    spec = IDEAS[idea]
    if spec.on_hold:
        raise OnHoldError(f"Idea {idea} ({spec.name}) is on hold")
    if isinstance(k, bool) or not isinstance(k, (int, float)) or not math.isfinite(k) or k <= 0.0:
        raise ValueError(f"k must be a positive finite number, got {k!r}")
    if not isinstance(choice, tuple) or len(choice) != len(spec.choices):
        raise ValueError(f"Idea {idea} expects a {len(spec.choices)}-tuple choice, got {choice!r}")
    for (cname, allowed), val in zip(spec.choices, choice, strict=True):
        opts = (*allowed, IDEA8_STAND_IN) if (idea == 8 and cname == "source") else allowed
        if isinstance(val, bool) or not any(
            (type(val) is type(opt) or (isinstance(val, (int, float)) and isinstance(opt, (int, float))))
            and not isinstance(opt, bool)
            and val == opt
            for opt in opts
        ):
            raise ValueError(f"Invalid {cname!r} choice {val!r} for idea {idea}; allowed {opts!r}")


def _idea12_side_value_ok(
    day: Day,
    feats: Features,
    f0: int,
    f1: int,
    is_buy: bool,
    cand: np.ndarray,
) -> np.ndarray:
    """Check 60% aggressive share and last 20 s piece <= 0.5 * largest of 15 pieces with exact fallback."""
    if len(cand) == 0:
        return np.zeros(0, dtype=np.bool_)

    csum_idx = FEAT_START + f0 + cand
    mag = feats.sell_csum[csum_idx] + feats.buy_csum[csum_idx]
    slack = np.maximum(1e-12, 1e-11 * mag)

    f_idx = f0 + cand
    side_300 = feats.sell_300[f_idx] if is_buy else feats.buy_300[f_idx]
    val_300 = feats.val_300[f_idx]
    last20 = feats.sell_last20[f_idx] if is_buy else feats.buy_last20[f_idx]
    max20 = feats.sell_max20[f_idx] if is_buy else feats.buy_max20[f_idx]

    share_diff = side_300 - IDEA1_SIDE_SHARE * val_300
    piece_diff = 0.5 * max20 - last20

    clear_pass = (val_300 > slack) & (share_diff > slack) & (piece_diff > slack)
    clear_fail = (val_300 < -slack) | (share_diff < -slack) | (piece_diff < -slack)
    ok = clear_pass.copy()
    ambig = np.flatnonzero(~clear_pass & ~clear_fail)
    if len(ambig) > 0:
        side_arr = day.sell_val if is_buy else day.buy_val
        opp_arr = day.buy_val if is_buy else day.sell_val
        for pos_v in ambig:
            pos = int(pos_v)
            i = FEAT_START + int(f_idx[pos])
            s_win = side_arr[i - IDEA1_WIN_S : i]
            s_tot = float(np.sum(s_win))
            v_tot = s_tot + float(np.sum(opp_arr[i - IDEA1_WIN_S : i]))
            if v_tot <= 0.0 or s_tot < IDEA1_SIDE_SHARE * v_tot:
                continue
            pieces = s_win.reshape(IDEA1_N_PIECES, IDEA1_PIECE_S)
            piece_sums = np.sum(pieces, axis=1)
            if float(piece_sums[-1]) <= 0.5 * float(np.max(piece_sums)):
                ok[pos] = True
    return ok


def _win3600_width_ok(feats: Features, f0: int, f1: int, min_width_bp: float) -> np.ndarray:
    """Exact int64 minimum-width check on [s - 3600, s) for 40 bp (mul 250) and 100 bp (mul 100)."""
    has = feats.win3600_has[f0:f1]
    hi = feats.win3600_hi_e8[f0:f1]
    lo = feats.win3600_lo_e8[f0:f1]
    if min_width_bp == IDEA8_MIN_WIDTH_BP:
        return has & (IDEA8_MIN_WIDTH_MUL * (hi - lo) >= lo)
    if min_width_bp == IDEA6_MIN_WIDTH_BP:
        return has & (IDEA6_MIN_WIDTH_MUL * (hi - lo) >= lo)
    return has & (feats.win3600_width_bp[f0:f1] >= min_width_bp)


def _idea12_truth(
    day: Day,
    feats: Features,
    daily: DailyFigures,
    others: CrossCoin,
    coin_row: int,
    f0: int,
    f1: int,
    idea: int,
    k: float,
    a: float,
    c: float,
    *,
    override_bp: tuple[int, int] | None = None,
    min_width_bp: float | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    n = f1 - f0
    tl = np.zeros(n, dtype=np.bool_)
    ts = np.zeros(n, dtype=np.bool_)
    u300 = daily.u[IDEA1_WIN_S]
    step = daily.step_e8
    if u300 <= 0.0 or step <= 0:
        return tl, ts

    thresh = k * u300
    r300 = feats.r_300[f0:f1]
    base = (
        feats.has_ba[f0:f1]
        & feats.p_s_valid[f0:f1]
        & feats.p_prev300_valid[f0:f1]
        & feats.win300_has[f0:f1]
        & np.isfinite(r300)
    )
    if min_width_bp is not None:
        base = base & _win3600_width_ok(feats, f0, f1, min_width_bp)
    if not np.any(base):
        return tl, ts

    a_den = _a_den(a)
    c_den = _c_den(c)
    step_a = a_den * step
    step_c = c_den * step
    step_d = _step_decimal(step) if idea == 2 and override_bp is None else None

    for is_buy in (True, False):
        touch_arr = feats.b_s[f0:f1] if is_buy else feats.a_s[f0:f1]
        touch_e8_arr = feats.b_s_e8[f0:f1] if is_buy else feats.a_s_e8[f0:f1]
        move_ok = (-r300 >= thresh) if is_buy else (r300 >= thresh)
        if idea == 1:
            other_cnt = others.other_down[coin_row, f0:f1] if is_buy else others.other_up[coin_row, f0:f1]
            cross_ok = other_cnt >= IDEA1_MIN_OTHERS
        else:
            cross_ok = others.other_moved[coin_row, f0:f1] <= IDEA2_MAX_OTHERS

        cand = np.flatnonzero(base & (touch_arr > 0.0) & move_ok & cross_ok)
        if len(cand) == 0:
            continue
        val_ok = _idea12_side_value_ok(day, feats, f0, f1, is_buy, cand)
        passed = cand[val_ok]
        if len(passed) == 0:
            continue

        out = tl if is_buy else ts
        if override_bp is not None:
            # Idea 8 source 1 uses fixed bp target and stop >= 30 bp rounded away from the positive touch price.
            out[passed] = True
            continue

        f_idx = f0 + passed
        p_prev_e8 = feats.p_prev300_e8[f_idx]
        touch_e8 = touch_e8_arr[passed]
        if is_buy:
            ext_e8 = feats.win300_lo_e8[f_idx]
            move_e8 = p_prev_e8 - ext_e8
        else:
            ext_e8 = feats.win300_hi_e8[f_idx]
            move_e8 = ext_e8 - p_prev_e8
        pos_move = move_e8 > 0
        if not np.any(pos_move):
            continue
        passed = passed[pos_move]
        f_idx = f_idx[pos_move]
        ext_e8 = ext_e8[pos_move]
        move_e8 = move_e8[pos_move]
        touch_e8 = touch_e8[pos_move]

        if idea == 1:
            if is_buy:
                target_e8 = -((-(a_den * ext_e8 + move_e8)) // step_a) * step
                stop_e8 = ((c_den * ext_e8 - move_e8) // step_c) * step
                lvl_ok = (target_e8 > touch_e8) & (stop_e8 < touch_e8) & (500 * (touch_e8 - stop_e8) >= touch_e8)
            else:
                target_e8 = ((a_den * ext_e8 - move_e8) // step_a) * step
                stop_e8 = -((-(c_den * ext_e8 + move_e8)) // step_c) * step
                lvl_ok = (target_e8 < touch_e8) & (stop_e8 > touch_e8) & (500 * (stop_e8 - touch_e8) >= touch_e8)
            out[passed[lvl_ok]] = True
        else:
            # Idea 2: levels involve float OWN, evaluated in Decimal only for candidates passing everything else.
            assert step_d is not None
            med_arr = others.other_median_r300[coin_row, f_idx]
            own_r_arr = feats.r_300[f_idx]
            touch_p_arr = touch_arr[passed]
            for pos in range(len(passed)):
                raw_own = 1.0 - float(med_arr[pos]) / float(own_r_arr[pos])
                own_f = 0.0 if raw_own < 0.0 else (1.0 if raw_own > 1.0 else raw_own)
                own_d = _dec(own_f)
                order_d = _dec(float(touch_p_arr[pos]))
                with localcontext() as ctx:
                    ctx.prec = DECIMAL_PREC
                    ext_d = Decimal(int(ext_e8[pos])) * STEP_UNIT
                    scaled_move_d = (Decimal(int(move_e8[pos])) * STEP_UNIT) * own_d
                    if is_buy:
                        target_d = _round_frac_up(Decimal(a_den) * ext_d + scaled_move_d, a_den, step_d)
                        stop_d = _round_frac_down(Decimal(c_den) * ext_d - scaled_move_d, c_den, step_d)
                    else:
                        target_d = _round_frac_down(Decimal(a_den) * ext_d - scaled_move_d, a_den, step_d)
                        stop_d = _round_frac_up(Decimal(c_den) * ext_d + scaled_move_d, c_den, step_d)
                if _stop_and_target_ok(is_buy, order_d, target_d, stop_d):
                    out[passed[pos]] = True
    return tl, ts


def _build_idea1_signal(
    day: Day,
    feats: Features,
    daily: DailyFigures,
    j: int,
    is_buy: bool,
    k: float,
    a: float,
    c: float,
    step_d: Decimal,
) -> Signal:
    f = COOLDOWN_S + j
    s = int(feats.s_arr[f])
    a_den = _a_den(a)
    c_den = _c_den(c)
    step = daily.step_e8
    step_a = a_den * step
    step_c = c_den * step
    touch_p = float(feats.b_s[f] if is_buy else feats.a_s[f])
    order_d = _dec(touch_p)
    p_prev_i = int(feats.p_prev300_e8[f])
    if is_buy:
        ext_i = int(feats.win300_lo_e8[f])
        move_i = p_prev_i - ext_i
        target_e8 = -((-(a_den * ext_i + move_i)) // step_a) * step
        stop_e8 = ((c_den * ext_i - move_i) // step_c) * step
    else:
        ext_i = int(feats.win300_hi_e8[f])
        move_i = ext_i - p_prev_i
        target_e8 = ((a_den * ext_i - move_i) // step_a) * step
        stop_e8 = -((-(c_den * ext_i + move_i)) // step_c) * step

    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        ext_d = Decimal(ext_i) * STEP_UNIT
        move_d = Decimal(move_i) * STEP_UNIT
        if is_buy:
            target_d = _round_frac_up(Decimal(a_den) * ext_d + move_d, a_den, step_d)
            stop_d = _round_frac_down(Decimal(c_den) * ext_d - move_d, c_den, step_d)
        else:
            target_d = _round_frac_down(Decimal(a_den) * ext_d - move_d, a_den, step_d)
            stop_d = _round_frac_up(Decimal(c_den) * ext_d + move_d, c_den, step_d)
        exp_target_d = Decimal(target_e8) * STEP_UNIT
        exp_stop_d = Decimal(stop_e8) * STEP_UNIT
        if target_d != exp_target_d or stop_d != exp_stop_d:
            raise AssertionError(
                f"Idea 1 level mismatch at {day.symbol} s={s}: "
                f"int64=({exp_target_d}, {exp_stop_d}) dec=({target_d}, {stop_d})"
            )

    if not _stop_and_target_ok(is_buy, order_d, target_d, stop_d):
        raise AssertionError(f"Idea 1 stop/target invariant violated for {day.symbol} s={s}")
    r300_val = float(feats.r_300[f])
    signed_r = -r300_val if is_buy else r300_val
    return Signal(
        coin=day.symbol,
        side=SIDE_BUY if is_buy else SIDE_SELL,
        s=s,
        kind=KIND_TOUCH,
        price=float(order_d),
        rest_s=TOUCH_REST_S,
        target=float(target_d),
        stop=float(stop_d),
        strength=(signed_r / daily.u[IDEA1_WIN_S]) / k,
        x_bp=0.0,
    )


def _build_idea2_signal(
    day: Day,
    feats: Features,
    daily: DailyFigures,
    others: CrossCoin,
    coin_row: int,
    j: int,
    is_buy: bool,
    k: float,
    a: float,
    c: float,
    step_d: Decimal,
) -> Signal:
    f = COOLDOWN_S + j
    s = int(feats.s_arr[f])
    a_den = _a_den(a)
    c_den = _c_den(c)
    touch_p = float(feats.b_s[f] if is_buy else feats.a_s[f])
    order_d = _dec(touch_p)
    p_prev_i = int(feats.p_prev300_e8[f])
    r300_val = float(feats.r_300[f])
    med_val = float(others.other_median_r300[coin_row, f])
    raw_own = 1.0 - med_val / r300_val
    own_f = 0.0 if raw_own < 0.0 else (1.0 if raw_own > 1.0 else raw_own)
    own_d = _dec(own_f)
    if is_buy:
        ext_i = int(feats.win300_lo_e8[f])
        move_i = p_prev_i - ext_i
    else:
        ext_i = int(feats.win300_hi_e8[f])
        move_i = ext_i - p_prev_i
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        ext_d = Decimal(ext_i) * STEP_UNIT
        scaled_move_d = (Decimal(move_i) * STEP_UNIT) * own_d
        if is_buy:
            target_d = _round_frac_up(Decimal(a_den) * ext_d + scaled_move_d, a_den, step_d)
            stop_d = _round_frac_down(Decimal(c_den) * ext_d - scaled_move_d, c_den, step_d)
        else:
            target_d = _round_frac_down(Decimal(a_den) * ext_d - scaled_move_d, a_den, step_d)
            stop_d = _round_frac_up(Decimal(c_den) * ext_d + scaled_move_d, c_den, step_d)

    if not _stop_and_target_ok(is_buy, order_d, target_d, stop_d):
        raise AssertionError(f"Idea 2 stop/target invariant violated for {day.symbol} s={s}")
    signed_r = -r300_val if is_buy else r300_val
    return Signal(
        coin=day.symbol,
        side=SIDE_BUY if is_buy else SIDE_SELL,
        s=s,
        kind=KIND_TOUCH,
        price=float(order_d),
        rest_s=TOUCH_REST_S,
        target=float(target_d),
        stop=float(stop_d),
        strength=(signed_r / daily.u[IDEA1_WIN_S]) / k,
        x_bp=0.0,
    )


def _build_idea8_src1_signal(
    day: Day,
    feats: Features,
    daily: DailyFigures,
    j: int,
    is_buy: bool,
    k: float,
    step_d: Decimal,
    target_bp_d: Decimal,
    stop_bp_d: Decimal,
) -> Signal:
    f = COOLDOWN_S + j
    touch_p = float(feats.b_s[f] if is_buy else feats.a_s[f])
    # A price at the touch is kept as printed (not rounded to step).
    order_d = _dec(touch_p)
    target_d, stop_d = _bp_levels(is_buy, order_d, target_bp_d, stop_bp_d, step_d)
    if not _stop_and_target_ok(is_buy, order_d, target_d, stop_d):
        raise AssertionError(f"Idea 8-1 stop/target invariant violated for {day.symbol} s={int(feats.s_arr[f])}")
    r300_val = float(feats.r_300[f])
    signed_r = -r300_val if is_buy else r300_val
    return Signal(
        coin=day.symbol,
        side=SIDE_BUY if is_buy else SIDE_SELL,
        s=int(feats.s_arr[f]),
        kind=KIND_TOUCH,
        price=float(order_d),
        rest_s=TOUCH_REST_S,
        target=float(target_d),
        stop=float(stop_d),
        strength=(signed_r / daily.u[IDEA1_WIN_S]) / k,
        x_bp=0.0,
    )


def _idea3_truth(
    day: Day,
    feats: Features,
    daily: DailyFigures,
    f0: int,
    f1: int,
    k: float,
    w: int,
) -> tuple[np.ndarray, np.ndarray]:
    n = f1 - f0
    tl = np.zeros(n, dtype=np.bool_)
    ts = np.zeros(n, dtype=np.bool_)
    u_w = daily.u[w]
    v_w = daily.v[w]
    if u_w <= 0.0 or v_w <= 0.0 or daily.step_e8 <= 0:
        return tl, ts

    thresh = k * v_w
    r_limit = 0.5 * u_w
    r_w = feats.r_120[f0:f1] if w == 120 else feats.r_600[f0:f1]
    net_sell = feats.net_sell_120[f0:f1] if w == 120 else feats.net_sell_600[f0:f1]
    has_ba = feats.has_ba[f0:f1]
    b_s = feats.b_s[f0:f1]
    a_s = feats.a_s[f0:f1]
    r_ok = has_ba & np.isfinite(r_w) & (np.abs(r_w) <= r_limit)

    csum_hi = FEAT_START + f1
    csum_lo = FEAT_START + f0
    mag = feats.sell_csum[csum_lo:csum_hi] + feats.buy_csum[csum_lo:csum_hi]
    base_slack = 1e-6 * max(1.0, abs(thresh))
    slack = np.maximum(base_slack, 1e-11 * mag)

    for is_buy in (True, False):
        side_ok = r_ok & ((b_s > 0.0) if is_buy else (a_s > 0.0))
        diff_pre = net_sell if is_buy else -net_sell
        out = tl if is_buy else ts
        # Clearly above threshold + slack: true directly from whole arrays (D1 covers sides and 20 bp).
        out[side_ok & (diff_pre > thresh + slack)] = True
        # Within slack of threshold: resolve with the exact window sum.
        ambig = np.flatnonzero(side_ok & (diff_pre >= thresh - slack) & (diff_pre <= thresh + slack))
        for cj in ambig:
            j = int(cj)
            i = FEAT_START + f0 + j
            sv = float(np.sum(day.sell_val[i - w : i]))
            bv = float(np.sum(day.buy_val[i - w : i]))
            if ((sv - bv) if is_buy else (bv - sv)) >= thresh:
                out[j] = True
    return tl, ts


def _build_idea3_signal(
    day: Day,
    feats: Features,
    daily: DailyFigures,
    j: int,
    is_buy: bool,
    k: float,
    w: int,
    m: float,
    step_d: Decimal,
    target_bp: Decimal,
    stop_bp: Decimal,
) -> Signal:
    f = COOLDOWN_S + j
    i = FEAT_START + f
    sv = float(np.sum(day.sell_val[i - w : i]))
    bv = float(np.sum(day.buy_val[i - w : i]))
    diff = (sv - bv) if is_buy else (bv - sv)
    touch_p = float(feats.b_s[f] if is_buy else feats.a_s[f])
    # A1: a price at the touch is kept as printed (not rounded to step).
    order_d = _dec(touch_p)
    target_d, stop_d = _bp_levels(is_buy, order_d, target_bp, stop_bp, step_d)
    if not _stop_and_target_ok(is_buy, order_d, target_d, stop_d):
        raise AssertionError(f"Idea 3 stop/target invariant violated for {day.symbol} s={int(feats.s_arr[f])}")
    return Signal(
        coin=day.symbol,
        side=SIDE_BUY if is_buy else SIDE_SELL,
        s=int(feats.s_arr[f]),
        kind=KIND_TOUCH,
        price=float(order_d),
        rest_s=TOUCH_REST_S,
        target=float(target_d),
        stop=float(stop_d),
        strength=(diff / daily.v[w]) / k,
        x_bp=0.0,
    )


def _idea4_truth(
    feats: Features,
    daily: DailyFigures,
    f0: int,
    f1: int,
    k: float,
    *,
    min_width_bp: float | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    n = f1 - f0
    if daily.step_e8 <= 0:
        return np.zeros(n, dtype=np.bool_), np.zeros(n, dtype=np.bool_)
    k_sq = k * k
    # D1: fixed stop >= 20 bp (or D >= 20 bp) rounded away from positive entry always holds.
    tl = (feats.i4_long_prod[f0:f1] >= k_sq) & (feats.b_s[f0:f1] > 0.0)
    ts = (feats.i4_short_prod[f0:f1] >= k_sq) & (feats.a_s[f0:f1] > 0.0)
    if min_width_bp is not None:
        w_ok = _win3600_width_ok(feats, f0, f1, min_width_bp)
        tl = tl & w_ok
        ts = ts & w_ok
    return tl, ts


def _build_idea4_signal(
    day: Day,
    feats: Features,
    j: int,
    is_buy: bool,
    k: float,
    step_d: Decimal,
    target_bp_d: Decimal,
    stop_bp_d: Decimal,
) -> Signal:
    f = COOLDOWN_S + j
    touch_p = float(feats.b_s[f] if is_buy else feats.a_s[f])
    # A1: a price at the touch is kept as printed (not rounded to step).
    order_d = _dec(touch_p)
    target_d, stop_d = _bp_levels(is_buy, order_d, target_bp_d, stop_bp_d, step_d)
    if not _stop_and_target_ok(is_buy, order_d, target_d, stop_d):
        raise AssertionError(f"Idea 4 stop/target invariant violated for {day.symbol} s={int(feats.s_arr[f])}")
    prod = float(feats.i4_long_prod[f] if is_buy else feats.i4_short_prod[f])
    return Signal(
        coin=day.symbol,
        side=SIDE_BUY if is_buy else SIDE_SELL,
        s=int(feats.s_arr[f]),
        kind=KIND_TOUCH,
        price=float(order_d),
        rest_s=TOUCH_REST_S,
        target=float(target_d),
        stop=float(stop_d),
        strength=math.sqrt(prod) / k,
        x_bp=0.0,
    )


def _idea5_truth(
    feats: Features,
    daily: DailyFigures,
    f0: int,
    f1: int,
    k: float,
    q: float,
    e: float,
    *,
    override_bp: tuple[int, int] | None = None,
    min_width_bp: float | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    n = f1 - f0
    tl = np.zeros(n, dtype=np.bool_)
    ts = np.zeros(n, dtype=np.bool_)
    u3600 = daily.u[3600]
    step = daily.step_e8
    if u3600 <= 0.0 or step <= 0:
        return tl, ts

    thresh = k * u3600
    q_int = round(q * 100.0)
    e_int = round(e * 100.0)
    step100 = 100 * step
    p_s_e8 = feats.p_s_e8[f0:f1]
    width_ok = None
    if min_width_bp is not None:
        width_ok = _win3600_width_ok(feats, f0, f1, min_width_bp)

    # Long side (C4 exact int64 arithmetic on masked valid indices only).
    base_l = feats.i5_long_ok[f0:f1] & (feats.i5_long_move[f0:f1] >= thresh)
    if width_ok is not None:
        base_l = base_l & width_ok
    cand_l = np.flatnonzero(base_l)
    if len(cand_l) > 0:
        hi = feats.i5_long_hi_e8[f0:f1][cand_l]
        lo = feats.i5_long_lo_e8[f0:f1][cand_l]
        span = hi - lo
        order_e8 = ((100 * hi - q_int * span) // step100) * step
        ok_l = (order_e8 > 0) & (p_s_e8[cand_l] > order_e8)
        if override_bp is None:
            t_num = 100 * hi + e_int * span
            target_e8 = -((-t_num) // step100) * step
            stop_e8 = ((100 * hi - 67 * span) // step100) * step
            ok_l = ok_l & (target_e8 > order_e8) & (stop_e8 < order_e8) & (500 * (order_e8 - stop_e8) >= order_e8)
        tl[cand_l[ok_l]] = True

    # Short mirror (C4 exact int64 arithmetic on masked valid indices only).
    base_s = feats.i5_short_ok[f0:f1] & (feats.i5_short_move[f0:f1] >= thresh)
    if width_ok is not None:
        base_s = base_s & width_ok
    cand_s = np.flatnonzero(base_s)
    if len(cand_s) > 0:
        lo = feats.i5_short_lo_e8[f0:f1][cand_s]
        hi = feats.i5_short_hi_e8[f0:f1][cand_s]
        span = hi - lo
        o_num = 100 * lo + q_int * span
        order_e8 = -((-o_num) // step100) * step
        ok_s = (order_e8 > 0) & (p_s_e8[cand_s] < order_e8)
        if override_bp is None:
            target_e8 = ((100 * lo - e_int * span) // step100) * step
            s_num = 100 * lo + 67 * span
            stop_e8 = -((-s_num) // step100) * step
            ok_s = ok_s & (target_e8 < order_e8) & (stop_e8 > order_e8) & (500 * (stop_e8 - order_e8) >= order_e8)
        ts[cand_s[ok_s]] = True

    return tl, ts


def _build_idea5_signal(
    day: Day,
    feats: Features,
    daily: DailyFigures,
    j: int,
    is_buy: bool,
    k: float,
    q: float,
    e: float,
    step_d: Decimal,
    override_bp: tuple[int, int] | None,
) -> Signal:
    f = COOLDOWN_S + j
    s = int(feats.s_arr[f])
    step = daily.step_e8
    step100 = 100 * step
    q_int = round(q * 100.0)
    e_int = round(e * 100.0)
    q_d = _dec(q)
    e_d = _dec(e)

    target_e8 = 0
    stop_e8 = 0
    if is_buy:
        hi_i = int(feats.i5_long_hi_e8[f])
        lo_i = int(feats.i5_long_lo_e8[f])
        move = float(feats.i5_long_move[f])
        span_i = hi_i - lo_i
        order_e8 = ((100 * hi_i - q_int * span_i) // step100) * step
        if override_bp is None:
            target_e8 = -((-(100 * hi_i + e_int * span_i)) // step100) * step
            stop_e8 = ((100 * hi_i - 67 * span_i) // step100) * step
    else:
        lo_i = int(feats.i5_short_lo_e8[f])
        hi_i = int(feats.i5_short_hi_e8[f])
        move = float(feats.i5_short_move[f])
        span_i = hi_i - lo_i
        order_e8 = -((-(100 * lo_i + q_int * span_i)) // step100) * step
        if override_bp is None:
            target_e8 = ((100 * lo_i - e_int * span_i) // step100) * step
            stop_e8 = -((-(100 * lo_i + 67 * span_i)) // step100) * step

    p_s_i = int(feats.p_s_e8[f])
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        hi_d = Decimal(hi_i) * STEP_UNIT
        lo_d = Decimal(lo_i) * STEP_UNIT
        p_s_d = Decimal(p_s_i) * STEP_UNIT
        span_d = hi_d - lo_d
        if is_buy:
            order_d = round_down(hi_d - q_d * span_d, step_d)
            if override_bp is None:
                target_d = round_up(hi_d + e_d * span_d, step_d)
                stop_d = round_down(hi_d - POINT_SIX_SEVEN * span_d, step_d)
            else:
                target_d, stop_d = _bp_levels(True, order_d, Decimal(override_bp[0]), Decimal(override_bp[1]), step_d)
        else:
            order_d = round_up(lo_d + q_d * span_d, step_d)
            if override_bp is None:
                target_d = round_down(lo_d - e_d * span_d, step_d)
                stop_d = round_up(lo_d + POINT_SIX_SEVEN * span_d, step_d)
            else:
                target_d, stop_d = _bp_levels(False, order_d, Decimal(override_bp[0]), Decimal(override_bp[1]), step_d)

        # C5: Decimal must agree exactly with the int64 levels.
        exp_order_d = Decimal(order_e8) * STEP_UNIT
        if order_d != exp_order_d:
            raise AssertionError(f"Idea 5 order mismatch at {day.symbol} s={s}: int64={exp_order_d} dec={order_d}")
        if override_bp is None:
            exp_target_d = Decimal(target_e8) * STEP_UNIT
            exp_stop_d = Decimal(stop_e8) * STEP_UNIT
            if target_d != exp_target_d or stop_d != exp_stop_d:
                raise AssertionError(
                    f"Idea 5 level mismatch at {day.symbol} s={s}: "
                    f"int64=({exp_target_d}, {exp_stop_d}) dec=({target_d}, {stop_d})"
                )

    if not _stop_and_target_ok(is_buy, order_d, target_d, stop_d):
        raise AssertionError(f"Idea 5 stop/target invariant violated for {day.symbol} s={s}")

    return Signal(
        coin=day.symbol,
        side=SIDE_BUY if is_buy else SIDE_SELL,
        s=s,
        kind=KIND_LAID,
        price=float(order_d),
        rest_s=IDEA5_REST_S,
        target=float(target_d),
        stop=float(stop_d),
        strength=(move / daily.u[3600]) / k,
        x_bp=_laid_x_bp(is_buy, p_s_d, order_d),
    )


def _idea6_truth(
    day: Day,
    feats: Features,
    daily: DailyFigures,
    f0: int,
    f1: int,
    k: float,
    y: float,
    stop_choice: str,
) -> tuple[np.ndarray, np.ndarray]:
    n = f1 - f0
    tl = np.zeros(n, dtype=np.bool_)
    ts = np.zeros(n, dtype=np.bool_)
    v60 = daily.v[60]
    step = daily.step_e8
    if v60 <= 0.0 or step <= 0:
        return tl, ts

    valid_boxes = daily.box_widths[np.isfinite(daily.box_widths)]
    if len(valid_boxes) < IDEA6_MIN_BOXES:
        return tl, ts
    p10 = float(np.percentile(valid_boxes, 10, method="linear"))
    if p10 < IDEA6_MIN_WIDTH_BP - IDEA6_MIN_WIDTH_P10_SLACK:
        return tl, ts

    thresh = k * v60
    y2 = round(y * 2.0)  # 2 for y=1.0, 3 for y=1.5
    step2 = 2 * step
    use_mid = stop_choice == "middle"

    box_has = feats.box_has[f0:f1]
    width_bp = feats.box_width_bp[f0:f1]
    hi_all = feats.box_hi_e8[f0:f1]
    lo_all = feats.box_lo_e8[f0:f1]
    base_ok = (
        feats.has_ba[f0:f1]
        & feats.p_s_valid[f0:f1]
        & box_has
        & (IDEA6_MIN_WIDTH_MUL * (hi_all - lo_all) >= lo_all)
        & (width_bp <= p10)
    )
    if not np.any(base_ok):
        return tl, ts

    csum_hi = FEAT_START + f1
    csum_lo = FEAT_START + f0
    val_60_pre = feats.val_60[f0:f1]
    base_slack = 1e-6 * max(1.0, abs(thresh))
    slack = np.maximum(base_slack, 1e-11 * feats.val_csum[csum_lo:csum_hi])

    p_s_e8 = feats.p_s_e8[f0:f1]

    for is_buy in (True, False):
        cand_v = np.flatnonzero(base_ok & (val_60_pre >= thresh - slack))
        if len(cand_v) == 0:
            continue
        hi = hi_all[cand_v]
        lo = lo_all[cand_v]
        p = p_s_e8[cand_v]
        span = hi - lo

        if is_buy:
            # Breakout: P >= H + 0.1 * (H - L) <=> 10 * P >= 10 * H + span.
            break_ok = 10 * p >= 10 * hi + span
            order_e8 = (hi // step) * step
            target_e8 = -((-(2 * hi + y2 * span)) // step2) * step
            stop_e8 = (((hi + lo) // step2) * step) if use_mid else ((lo // step) * step)
            lvl_ok = (
                break_ok
                & (order_e8 > 0)
                & (target_e8 > order_e8)
                & (stop_e8 < order_e8)
                & (500 * (order_e8 - stop_e8) >= order_e8)
            )
        else:
            # Breakout mirror: P <= L - 0.1 * (H - L) <=> 10 * P <= 10 * L - span.
            break_ok = 10 * p <= 10 * lo - span
            order_e8 = -((-lo) // step) * step
            target_e8 = ((2 * lo - y2 * span) // step2) * step
            stop_e8 = (-((-(hi + lo)) // step2) * step) if use_mid else (-((-hi) // step) * step)
            lvl_ok = (
                break_ok
                & (order_e8 > 0)
                & (target_e8 < order_e8)
                & (stop_e8 > order_e8)
                & (500 * (stop_e8 - order_e8) >= order_e8)
            )

        passed = cand_v[lvl_ok]
        if len(passed) == 0:
            continue
        out = tl if is_buy else ts
        clear = val_60_pre[passed] > thresh + slack[passed]
        out[passed[clear]] = True
        for cj in passed[~clear]:
            j = int(cj)
            i = FEAT_START + f0 + j
            val_60 = float(np.sum(feats.tot_val[i - 60 : i]))
            if val_60 >= thresh:
                out[j] = True
    return tl, ts


def _build_idea6_signal(
    day: Day,
    feats: Features,
    daily: DailyFigures,
    j: int,
    is_buy: bool,
    k: float,
    y: float,
    stop_choice: str,
    step_d: Decimal,
) -> Signal:
    f = COOLDOWN_S + j
    i = FEAT_START + f
    s = int(feats.s_arr[f])
    val_60 = float(np.sum(feats.tot_val[i - 60 : i]))
    hi_i = int(feats.box_hi_e8[f])
    lo_i = int(feats.box_lo_e8[f])
    p_s_i = int(feats.p_s_e8[f])
    span_i = hi_i - lo_i
    step = daily.step_e8
    step2 = 2 * step
    y2 = round(y * 2.0)
    use_mid = stop_choice == "middle"

    if is_buy:
        order_e8 = (hi_i // step) * step
        target_e8 = -((-(2 * hi_i + y2 * span_i)) // step2) * step
        stop_e8 = (((hi_i + lo_i) // step2) * step) if use_mid else ((lo_i // step) * step)
    else:
        order_e8 = -((-lo_i) // step) * step
        target_e8 = ((2 * lo_i - y2 * span_i) // step2) * step
        stop_e8 = (-((-(hi_i + lo_i)) // step2) * step) if use_mid else (-((-hi_i) // step) * step)

    y_d = _dec(y)
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        hi_d = Decimal(hi_i) * STEP_UNIT
        lo_d = Decimal(lo_i) * STEP_UNIT
        p_s_d = Decimal(p_s_i) * STEP_UNIT
        span_d = hi_d - lo_d
        if is_buy:
            order_d = round_down(hi_d, step_d)
            target_d = round_up(hi_d + y_d * span_d, step_d)
            stop_raw = (hi_d + lo_d) / TWO if use_mid else lo_d
            stop_d = round_down(stop_raw, step_d)
        else:
            order_d = round_up(lo_d, step_d)
            target_d = round_down(lo_d - y_d * span_d, step_d)
            stop_raw = (hi_d + lo_d) / TWO if use_mid else hi_d
            stop_d = round_up(stop_raw, step_d)

        exp_order_d = Decimal(order_e8) * STEP_UNIT
        exp_target_d = Decimal(target_e8) * STEP_UNIT
        exp_stop_d = Decimal(stop_e8) * STEP_UNIT
        if order_d != exp_order_d or target_d != exp_target_d or stop_d != exp_stop_d:
            raise AssertionError(
                f"Idea 6 level mismatch at {day.symbol} s={s}: "
                f"int64=({exp_order_d}, {exp_target_d}, {exp_stop_d}) dec=({order_d}, {target_d}, {stop_d})"
            )

    if not _stop_and_target_ok(is_buy, order_d, target_d, stop_d):
        raise AssertionError(f"Idea 6 stop/target invariant violated for {day.symbol} s={s}")

    return Signal(
        coin=day.symbol,
        side=SIDE_BUY if is_buy else SIDE_SELL,
        s=s,
        kind=KIND_LAID,
        price=float(order_d),
        rest_s=IDEA6_REST_S,
        target=float(target_d),
        stop=float(stop_d),
        strength=(val_60 / daily.v[60]) / k,
        x_bp=_laid_x_bp(is_buy, p_s_d, order_d),
    )


def _funding_rank_arrays(
    feats: Features, funding: FundingHistory
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Count the 90 prior rates once for each distinct funding time active during the day (D3)."""
    n = FEAT_LEN
    rate_now = np.zeros(n, dtype=np.float64)
    above_cnt = np.zeros(n, dtype=np.int64)
    below_cnt = np.zeros(n, dtype=np.int64)
    has_funding = np.zeros(n, dtype=np.bool_)
    if len(funding.times_ms) <= IDEA7_PRIOR_RATES:
        return has_funding, rate_now, above_cnt, below_cnt

    # f_idx[f]: index of the last funding rate paid strictly before 1000 * s.
    f_idx = np.searchsorted(funding.times_ms, feats.t_arr_ms, side="left") - 1
    valid_fi = f_idx >= IDEA7_PRIOR_RATES
    if not np.any(valid_fi):
        return has_funding, rate_now, above_cnt, below_cnt

    rates = funding.rates
    uniq_fi = np.unique(f_idx[valid_fi])
    u_rates = rates[uniq_fi]
    u_above = np.zeros(len(uniq_fi), dtype=np.int64)
    u_below = np.zeros(len(uniq_fi), dtype=np.int64)
    for idx_u, fi_v in enumerate(uniq_fi):
        fi = int(fi_v)
        r_val = float(rates[fi])
        prior = rates[fi - IDEA7_PRIOR_RATES : fi]
        if r_val < 0.0:
            u_above[idx_u] = int(np.count_nonzero(prior > r_val))
        elif r_val > 0.0:
            u_below[idx_u] = int(np.count_nonzero(prior < r_val))

    pos = np.searchsorted(uniq_fi, f_idx[valid_fi])
    has_funding[valid_fi] = True
    rate_now[valid_fi] = u_rates[pos]
    above_cnt[valid_fi] = u_above[pos]
    below_cnt[valid_fi] = u_below[pos]
    return has_funding, rate_now, above_cnt, below_cnt


def _idea7_truth(
    feats: Features,
    daily: DailyFigures,
    f0: int,
    f1: int,
    k: float,
    p: float,
    f_data: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray],
) -> tuple[np.ndarray, np.ndarray]:
    n = f1 - f0
    u900 = daily.u[900]
    if u900 <= 0.0 or daily.step_e8 <= 0:
        return np.zeros(n, dtype=np.bool_), np.zeros(n, dtype=np.bool_)

    has_funding, rate_now, above_cnt, below_cnt = f_data
    need_count = round(IDEA7_PRIOR_RATES * (1.0 - p))
    thresh = k * u900
    r900 = feats.r_900[f0:f1]
    base = feats.has_ba[f0:f1] & has_funding[f0:f1] & np.isfinite(r900)
    # D1: stop D >= 20 bp rounded away from positive entry always holds.
    tl = base & (rate_now[f0:f1] < 0.0) & (above_cnt[f0:f1] >= need_count) & (r900 >= thresh) & (feats.b_s[f0:f1] > 0.0)
    ts = (
        base & (rate_now[f0:f1] > 0.0) & (below_cnt[f0:f1] >= need_count) & (-r900 >= thresh) & (feats.a_s[f0:f1] > 0.0)
    )
    return tl, ts


def _build_idea7_signal(
    day: Day,
    feats: Features,
    daily: DailyFigures,
    j: int,
    is_buy: bool,
    k: float,
    step_d: Decimal,
    target_bp: Decimal,
    stop_bp: Decimal,
) -> Signal:
    f = COOLDOWN_S + j
    touch_p = float(feats.b_s[f] if is_buy else feats.a_s[f])
    # A1: a price at the touch is kept as printed (not rounded to step).
    order_d = _dec(touch_p)
    target_d, stop_d = _bp_levels(is_buy, order_d, target_bp, stop_bp, step_d)
    if not _stop_and_target_ok(is_buy, order_d, target_d, stop_d):
        raise AssertionError(f"Idea 7 stop/target invariant violated for {day.symbol} s={int(feats.s_arr[f])}")
    r900_val = float(feats.r_900[f])
    signed_r = r900_val if is_buy else -r900_val
    return Signal(
        coin=day.symbol,
        side=SIDE_BUY if is_buy else SIDE_SELL,
        s=int(feats.s_arr[f]),
        kind=KIND_TOUCH,
        price=float(order_d),
        rest_s=TOUCH_REST_S,
        target=float(target_d),
        stop=float(stop_d),
        strength=(signed_r / daily.u[900]) / k,
        x_bp=0.0,
    )


def _eval_truth(
    day: Day,
    feats: Features,
    daily: DailyFigures,
    f0: int,
    f1: int,
    idea: int,
    k: float,
    choice: tuple[Any, ...],
    f_data: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None,
    cross: CrossCoin | None,
    coin_row: int,
) -> tuple[np.ndarray, np.ndarray]:
    if idea in (1, 2):
        a, c = choice
        assert cross is not None
        return _idea12_truth(day, feats, daily, cross, coin_row, f0, f1, idea, k, float(a), float(c))
    if idea == 3:
        w, _m = choice
        return _idea3_truth(day, feats, daily, f0, f1, k, int(w))
    if idea == 4:
        return _idea4_truth(feats, daily, f0, f1, k)
    if idea == 5:
        q, e = choice
        return _idea5_truth(feats, daily, f0, f1, k, float(q), float(e))
    if idea == 6:
        y, stop_choice = choice
        return _idea6_truth(day, feats, daily, f0, f1, k, float(y), str(stop_choice))
    if idea == 7:
        p, _m = choice
        assert f_data is not None
        return _idea7_truth(feats, daily, f0, f1, k, float(p), f_data)
    source, _target_bp, _stop_bp = choice
    if source == 5:
        return _idea5_truth(
            feats,
            daily,
            f0,
            f1,
            k,
            0.25,
            0.0,
            override_bp=(int(_target_bp), int(_stop_bp)),
            min_width_bp=IDEA8_MIN_WIDTH_BP,
        )
    if source == 1:
        assert cross is not None
        return _idea12_truth(
            day,
            feats,
            daily,
            cross,
            coin_row,
            f0,
            f1,
            1,
            k,
            0.5,
            0.25,
            override_bp=(int(_target_bp), int(_stop_bp)),
            min_width_bp=IDEA8_MIN_WIDTH_BP,
        )
    if source == IDEA8_STAND_IN:
        return _idea4_truth(feats, daily, f0, f1, k, min_width_bp=IDEA8_MIN_WIDTH_BP)
    raise ValueError(f"Unsupported idea 8 source {source!r}")


def _build_one_signal(
    day: Day,
    feats: Features,
    daily: DailyFigures,
    j: int,
    is_buy: bool,
    idea: int,
    k: float,
    choice: tuple[Any, ...],
    step_d: Decimal,
    params: dict[str, Any],
    cross: CrossCoin | None,
    coin_row: int,
) -> Signal:
    if idea == 1:
        a, c = choice
        return _build_idea1_signal(day, feats, daily, j, is_buy, k, float(a), float(c), step_d)
    if idea == 2:
        a, c = choice
        assert cross is not None
        return _build_idea2_signal(day, feats, daily, cross, coin_row, j, is_buy, k, float(a), float(c), step_d)
    if idea == 3:
        w, m = choice
        return _build_idea3_signal(
            day, feats, daily, j, is_buy, k, int(w), float(m), step_d, params["target_bp"], params["stop_bp"]
        )
    if idea == 4:
        return _build_idea4_signal(day, feats, j, is_buy, k, step_d, params["target_bp"], params["stop_bp"])
    if idea == 5:
        q, e = choice
        return _build_idea5_signal(day, feats, daily, j, is_buy, k, float(q), float(e), step_d, None)
    if idea == 6:
        y, stop_choice = choice
        return _build_idea6_signal(day, feats, daily, j, is_buy, k, float(y), str(stop_choice), step_d)
    if idea == 7:
        return _build_idea7_signal(day, feats, daily, j, is_buy, k, step_d, params["target_bp"], params["stop_bp"])
    source, target_bp, stop_bp = choice
    if source == 5:
        return _build_idea5_signal(day, feats, daily, j, is_buy, k, 0.25, 0.0, step_d, (int(target_bp), int(stop_bp)))
    if source == 1:
        return _build_idea8_src1_signal(day, feats, daily, j, is_buy, k, step_d, params["target_bp"], params["stop_bp"])
    if source == IDEA8_STAND_IN:
        return _build_idea4_signal(day, feats, j, is_buy, k, step_d, params["target_bp"], params["stop_bp"])
    raise ValueError(f"Unsupported idea 8 source {source!r}")


def _decimal_params(daily: DailyFigures, idea: int, choice: tuple[Any, ...]) -> dict[str, Any]:
    if idea in (3, 7):
        _first, m = choice
        d_d = _dec(daily.d_bp)
        with localcontext() as ctx:
            ctx.prec = DECIMAL_PREC
            target_bp = _dec(float(m)) * d_d
        return {"target_bp": target_bp, "stop_bp": d_d}
    if idea == 4:
        target_bp_val, stop_choice = choice
        stop_bp_d = _dec(daily.d_bp) if stop_choice == "D" else Decimal(int(stop_choice))
        return {"target_bp": Decimal(int(target_bp_val)), "stop_bp": stop_bp_d}
    if idea == 8:
        source, target_bp_val, stop_bp_val = choice
        if source in (1, IDEA8_STAND_IN):
            return {"target_bp": Decimal(int(target_bp_val)), "stop_bp": Decimal(int(stop_bp_val))}
    return {}


def signals(
    day: Day,
    idea: int,
    k: float,
    choice: tuple[Any, ...],
    others: Any = None,
    feats: Features | None = None,
) -> list[Signal]:
    """Return both sides' signals for `day` after the 60-second rule, sorted by `s` (buy before sell on ties)."""
    _validate_choice(idea, k, choice)
    f_data: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = None
    cross: CrossCoin | None = None
    coin_row = -1
    if idea == 7:
        if not isinstance(others, FundingHistory):
            raise ValueError("Idea 7 requires a FundingHistory passed via `others`")
        if len(others.times_ms) != len(others.rates):
            raise ValueError("FundingHistory times_ms and rates must have equal length")
    elif idea in (1, 2) or (idea == 8 and choice[0] == 1):
        if not isinstance(others, CrossCoin):
            raise ValueError(f"Idea {idea} requires a CrossCoin passed via `others`")
        if others.start_s != day.start_s or others.base_s != day.base_s:
            raise ValueError(
                f"CrossCoin day bounds ({others.base_s}, {others.start_s}) do not match Day "
                f"({day.base_s}, {day.start_s})"
            )
        if day.symbol not in others.symbol_index:
            raise ValueError(f"Symbol {day.symbol!r} not found in CrossCoin")
        cross = others
        coin_row = others.symbol_index[day.symbol]

    if feats is None:
        feats = features(day)
    elif feats.start_s != day.start_s or feats.base_s != day.base_s:
        raise ValueError(f"Features day bounds ({feats.base_s}, {feats.start_s}) do not match Day")

    if idea == 7:
        assert isinstance(others, FundingHistory)
        f_data = _funding_rank_arrays(feats, others)

    if day.prev_daily is not None:
        prev_long, prev_short = _eval_truth(
            day, feats, day.prev_daily, 0, COOLDOWN_S, idea, k, choice, f_data, cross, coin_row
        )
    else:
        prev_long = np.zeros(COOLDOWN_S, dtype=np.bool_)
        prev_short = np.zeros(COOLDOWN_S, dtype=np.bool_)

    today_daily = _day_daily(day)
    today_long, today_short = _eval_truth(
        day, feats, today_daily, COOLDOWN_S, FEAT_LEN, idea, k, choice, f_data, cross, coin_row
    )

    long_js = np.flatnonzero(_apply_cooldown(prev_long, today_long))
    short_js = np.flatnonzero(_apply_cooldown(prev_short, today_short))
    nl = len(long_js)
    ns = len(short_js)
    if nl == 0 and ns == 0:
        return []

    step_d = _step_decimal(today_daily.step_e8)
    params = _decimal_params(today_daily, idea, choice)
    result: list[Signal] = []
    # Merge in ascending second order, buy before sell on ties. Decimal levels run only for fired signals.
    li = 0
    si = 0
    while li < nl or si < ns:
        if si >= ns or (li < nl and int(long_js[li]) <= int(short_js[si])):
            result.append(
                _build_one_signal(
                    day, feats, today_daily, int(long_js[li]), True, idea, k, choice, step_d, params, cross, coin_row
                )
            )
            li += 1
        else:
            result.append(
                _build_one_signal(
                    day, feats, today_daily, int(short_js[si]), False, idea, k, choice, step_d, params, cross, coin_row
                )
            )
            si += 1
    return result


def posting_valid(day: Day, s: int) -> bool:
    """Section 2 rule 3: valid posting at `1000 * s` (both sides <= 10s old, b < a, no gap row in 10s)."""
    j = s - day.base_s - 1
    if j < 0 or j >= len(day.last_sell_rt):
        return False
    t_post = s * 1000
    cutoff = t_post - POSTING_MAX_AGE_MS
    b_rt = int(day.last_sell_rt[j])
    a_rt = int(day.last_buy_rt[j])
    if b_rt < cutoff or a_rt < cutoff:
        return False
    if int(day.last_gap_rt[j]) >= cutoff:
        return False
    return float(day.last_sell_price[j]) < float(day.last_buy_price[j])


def fill_chance(signal: Signal, day: Day) -> float:
    """Section 6 item 2: expected fill probability for step A using `math.erf`."""
    if signal.kind == KIND_TOUCH:
        return TOUCH_FILL_CHANCE
    if signal.kind != KIND_LAID:
        raise ValueError(f"Unknown signal kind: {signal.kind!r}")
    u3600 = day.u[3600]
    if u3600 <= 0.0 or signal.rest_s <= 0:
        return 0.0
    z = u3600 * math.sqrt(signal.rest_s / 3600.0)
    cdf = 0.5 * (1.0 + math.erf((signal.x_bp / z) / SQRT_2))
    return min(TOUCH_FILL_CHANCE, 2.0 * (1.0 - cdf))
