"""Search data stream: reduced trades of one coin into UTC days with second-level arrays and daily figures.

WHAT IT DOES
Reads one coin's reduced Binance USDT-M aggregate trades Parquet files for one part (`LOOK` or `CHECK`) using
`coin_files` and `iter_rows` from `horizon.st1.fillorders`, and yields one `Day` per UTC day from the start of
the 31-day look-back. Each `Day` holds per-second summaries for the day and a 15,000-second prefix, the trades
themselves for exact intra-second ordering, the daily figures `U(w)`, `V(w)`, `D`, and price step from the seven
full days before, the 720 hourly box widths for idea 6, and the three fading flows of idea 4 at each second.

GUARDS
- `part_files` for `LOOK` never returns, opens, or hashes any file of 2024-04 or later.
- `part_files` and `days` refuse `CHECK` (or any part ending after `LOOK.end_ms`) with `PartClosedError` unless
  the caller passes `allow_check=True`.
- `round_down` and `round_up` compute exact integer quotients on `Decimal` levels and steps. No order, target, or
  stop level is ever computed in float.
- At most one day plus the 15,000-second prefix of trades is retained in memory across days.
"""

import math
from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

import numpy as np

from horizon.st1.aggtrades import DESIGN_END_MS, parse_source_name
from horizon.st1.fillorders import ChunkArrays, coin_files, iter_rows

DAY_S = 86_400
DAY_MS = 86_400_000
HOUR_S = 3_600
PREFIX_S = 15_000
TOTAL_S = PREFIX_S + DAY_S
WARM_DAYS = 31
WARM_MS = WARM_DAYS * DAY_MS

U_WINDOWS = (120, 300, 600, 900, 3600)
V_WINDOWS = (60, 120, 600)
FLOW_TAUS = (30, 300, 3600)
BOX_HOURS = 720
BOX_LEN_S = 14_400
BOX_LAG_S = 60
HOURS_PER_DAY = 24
DAILY_WINDOW_DAYS = 7
DECIMAL_PREC = 50
E8_SCALE = 100_000_000
STEP_UNIT = Decimal("0.00000001")

LOOK_FIRST_MS = 1_675_209_600_000  # 2023-02-01T00:00:00Z
LOOK_END_MS = 1_711_929_600_000  # 2024-04-01T00:00:00Z, exclusive (425 days)
CHECK_FIRST_MS = 1_711_929_600_000  # 2024-04-01T00:00:00Z
CHECK_END_MS = DESIGN_END_MS  # 2025-01-01T00:00:00Z, exclusive (275 days)


class PartClosedError(Exception):
    """Raised when `CHECK` (or any period past `LOOK.end_ms`) is requested without `allow_check=True`."""


@dataclass(frozen=True, slots=True)
class Part:
    """One named UTC span of the search and its look-back length in milliseconds."""

    name: str
    first_ms: int
    end_ms: int
    warm_ms: int


LOOK = Part(name="LOOK", first_ms=LOOK_FIRST_MS, end_ms=LOOK_END_MS, warm_ms=WARM_MS)
CHECK = Part(name="CHECK", first_ms=CHECK_FIRST_MS, end_ms=CHECK_END_MS, warm_ms=WARM_MS)


@dataclass(frozen=True, slots=True)
class DailyFigures:
    """Daily figures computed at 00:00 UTC from the seven full days before (and 720 hourly boxes)."""

    u: dict[int, float]
    v: dict[int, float]
    d_bp: float
    step_e8: int
    box_widths: np.ndarray


@dataclass(frozen=True, slots=True)
class Day:
    """One UTC day with a 15,000-second prefix of arrays, trades, daily figures, box widths, and fading flows.

    Every per-second array has length `TOTAL_S` covering UTC seconds `base_s + i` (`base_s = start_s - PREFIX_S`).
    - Arrays holding second `base_s + i` itself (`[1000 * (base_s + i), 1000 * (base_s + i + 1))`):
      `high`, `low`, `buy_val`, `sell_val`, `trade_count`.
    - Arrays holding state carried through the end of second `base_s + i` (`rt < 1000 * (base_s + i + 1)`):
      `last_price`, `last_buy_price`, `last_buy_rt`, `last_sell_price`, `last_sell_rt`, `last_gap_rt`.
      For a decision at second `s` (index `i = s - base_s`), read index `i - 1`.
    - Arrays holding fading flows up to and without second `base_s + i` (`rt < 1000 * (base_s + i)`):
      `flow_fast` (tau=30), `flow_mid` (tau=300), `flow_slow` (tau=3600).
      For a decision at second `s` (index `i = s - base_s`), read index `i`.
    """

    symbol: str
    start_s: int
    base_s: int
    last_price: np.ndarray
    high: np.ndarray
    low: np.ndarray
    buy_val: np.ndarray
    sell_val: np.ndarray
    trade_count: np.ndarray
    last_buy_price: np.ndarray
    last_buy_rt: np.ndarray
    last_sell_price: np.ndarray
    last_sell_rt: np.ndarray
    last_gap_rt: np.ndarray
    trade_rt: np.ndarray
    trade_price: np.ndarray
    trade_value: np.ndarray
    trade_buyer_crossed: np.ndarray
    u: dict[int, float]
    v: dict[int, float]
    d_bp: float
    step_e8: int
    box_widths: np.ndarray
    flow_fast: np.ndarray
    flow_mid: np.ndarray
    flow_slow: np.ndarray
    prev_daily: DailyFigures | None = None


def _to_scaled_int(value: Decimal, scale: int) -> int:
    sign, digits, exp = value.as_tuple()
    if not isinstance(exp, int):
        raise ValueError(f"Expected finite Decimal, got {value!r}")
    num = int("".join(map(str, digits)) or "0") * (10 ** (exp + scale))
    return -num if sign else num


def round_down(level: Decimal, step: Decimal) -> Decimal:
    """Exact `floor(level / step) * step` on finite `Decimal` values with positive `step`."""
    if not isinstance(level, Decimal) or not isinstance(step, Decimal):
        raise TypeError("round_down requires Decimal level and step")
    if step <= 0:
        raise ValueError(f"Price step must be positive, got {step!r}")
    _, _, exp_l = level.as_tuple()
    _, _, exp_s = step.as_tuple()
    if not isinstance(exp_l, int) or not isinstance(exp_s, int):
        raise ValueError(f"round_down requires finite Decimal values, got {level!r}, {step!r}")
    scale = max(-exp_l, -exp_s, 0)
    num_l = _to_scaled_int(level, scale)
    num_s = _to_scaled_int(step, scale)
    q = num_l // num_s
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        return Decimal(q) * step


def round_up(level: Decimal, step: Decimal) -> Decimal:
    """Exact `ceil(level / step) * step` on finite `Decimal` values with positive `step`."""
    if not isinstance(level, Decimal) or not isinstance(step, Decimal):
        raise TypeError("round_up requires Decimal level and step")
    if step <= 0:
        raise ValueError(f"Price step must be positive, got {step!r}")
    _, _, exp_l = level.as_tuple()
    _, _, exp_s = step.as_tuple()
    if not isinstance(exp_l, int) or not isinstance(exp_s, int):
        raise ValueError(f"round_up requires finite Decimal values, got {level!r}, {step!r}")
    scale = max(-exp_l, -exp_s, 0)
    num_l = _to_scaled_int(level, scale)
    num_s = _to_scaled_int(step, scale)
    q = -((-num_l) // num_s)
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PREC
        return Decimal(q) * step


def price_to_e8(price: float) -> int:
    """Exact count of 0.00000001 units in a finite non-negative trade price."""
    value = Decimal(repr(float(price)))
    sign, digits, exp = value.as_tuple()
    if sign or not isinstance(exp, int) or exp < -8:
        raise ValueError(f"Price is not a non-negative decimal with at most 8 decimals: {price!r}")
    return int("".join(map(str, digits)) or "0") * (10 ** (exp + 8))


def rolling_max(arr: np.ndarray, width: int) -> np.ndarray:
    """Window maximum of length `width` via sparse-table doubling (no Python loop over indices).

    `out[i]` holds the maximum over `arr[i : i + width]`. Entries that are NaN are treated as missing (`-inf`).
    """
    n = len(arr)
    if width <= 0 or width > n:
        raise ValueError(f"Invalid rolling_max width {width} for array length {n}")
    clean = np.where(np.isfinite(arr), arr, -np.inf)
    p = width.bit_length() - 1
    cur = clean
    for j in range(1, p + 1):
        shift = 1 << (j - 1)
        cur = np.maximum(cur[:-shift], cur[shift:])
    span = 1 << p
    rem = width - span
    if rem == 0:
        return cur
    return np.maximum(cur[:-rem], cur[rem:])


def rolling_min(arr: np.ndarray, width: int) -> np.ndarray:
    """Window minimum of length `width` via sparse-table doubling (no Python loop over indices).

    `out[i]` holds the minimum over `arr[i : i + width]`. Entries that are NaN are treated as missing (`+inf`).
    """
    n = len(arr)
    if width <= 0 or width > n:
        raise ValueError(f"Invalid rolling_min width {width} for array length {n}")
    clean = np.where(np.isfinite(arr), arr, np.inf)
    p = width.bit_length() - 1
    cur = clean
    for j in range(1, p + 1):
        shift = 1 << (j - 1)
        cur = np.minimum(cur[:-shift], cur[shift:])
    span = 1 << p
    rem = width - span
    if rem == 0:
        return cur
    return np.minimum(cur[:-rem], cur[rem:])


def _check_part_open(part: Part, allow_check: bool) -> None:
    if (part.name == "CHECK" or part.end_ms > LOOK.end_ms) and not allow_check:
        raise PartClosedError(f"Part {part.name!r} is closed; pass allow_check=True to read it")
    if part.warm_ms < 0 or part.end_ms <= part.first_ms:
        raise ValueError(f"Invalid Part bounds: {part!r}")
    if part.first_ms % DAY_MS != 0 or part.end_ms % DAY_MS != 0 or part.warm_ms % DAY_MS != 0:
        raise ValueError(f"Part bounds must align to whole UTC days: {part!r}")


def part_files(folder: Path, symbol: str, part: Part, *, allow_check: bool = False) -> list[Path]:
    """Return `coin_files` overlapping the span `part` may read (look-back included).

    For `LOOK`, no file of 2024-04 or later is returned, opened, or hashed. `CHECK` raises `PartClosedError`
    unless `allow_check=True`.
    """
    _check_part_open(part, allow_check)
    warm_start_ms = part.first_ms - part.warm_ms
    selected: list[Path] = []
    for path in coin_files(folder, symbol):
        src = parse_source_name(path.with_suffix(".zip").name)
        if src.end_ms > warm_start_ms and src.end_ms <= part.end_ms:
            selected.append(path)
    return selected


def _last_per_sec(sec_arr: np.ndarray, values: np.ndarray, length: int, init_val: Any) -> tuple[np.ndarray, np.ndarray]:
    """Pick the last value for each unique second in a non-decreasing `sec_arr`."""
    out = np.full(length, init_val, dtype=values.dtype)
    has = np.zeros(length, dtype=np.bool_)
    if len(sec_arr) > 0:
        is_last = np.empty(len(sec_arr), dtype=np.bool_)
        is_last[:-1] = sec_arr[:-1] != sec_arr[1:]
        is_last[-1] = True
        u_sec = sec_arr[is_last]
        out[u_sec] = values[is_last]
        has[u_sec] = True
    return out, has


def _ffill(arr: np.ndarray, has: np.ndarray, carry: Any) -> np.ndarray:
    """Forward-fill `arr` where `has` is True, filling leading gaps with `carry`."""
    idx = np.where(has, np.arange(len(arr), dtype=np.int64), -1)
    np.maximum.accumulate(idx, out=idx)
    out = np.empty_like(arr)
    valid = idx >= 0
    out[valid] = arr[idx[valid]]
    out[~valid] = carry
    return out


def _piecewise_decay(sec_values: np.ndarray, tau: int, carry: float) -> tuple[np.ndarray, float]:
    """Compute decaying sum through the end of each second using pieces of at most `20 * tau` seconds.

    `sec_values[k]` holds `sum(term * exp(-(end_of_sec_k - rt) / tau_ms))` for trades inside second `k`.
    Returned `out[k]` holds the decaying sum evaluated at the end of second `k`.
    """
    n = len(sec_values)
    out = np.empty(n, dtype=np.float64)
    if n == 0:
        return out, carry
    piece_len = 20 * tau
    tau_f = float(tau)
    decay_step = math.exp(-1.0 / tau_f)
    ks_full = np.arange(piece_len, dtype=np.float64)
    scale_full = np.exp(ks_full / tau_f)
    inv_full = np.exp(-ks_full / tau_f)
    prev_end = carry
    for p0 in range(0, n, piece_len):
        p1 = min(p0 + piece_len, n)
        m = p1 - p0
        seg = sec_values[p0:p1]
        if m == piece_len:
            scale = scale_full
            inv = inv_full
        else:
            scale = scale_full[:m]
            inv = inv_full[:m]
        if prev_end == 0.0 and not np.any(seg):
            out[p0:p1] = 0.0
        elif not np.any(seg):
            out[p0:p1] = (prev_end * decay_step) * inv
        else:
            cs = np.cumsum(seg * scale)
            out[p0:p1] = (prev_end * decay_step + cs) * inv
        prev_end = float(out[p1 - 1])
    return out, prev_end


_EMPTY_I64 = np.empty(0, dtype=np.int64)
_EMPTY_F64 = np.empty(0, dtype=np.float64)
_EMPTY_BOOL = np.empty(0, dtype=np.bool_)


class _DayTradeReader:
    """Pulls validated chunks from `iter_rows` and splits them cleanly at UTC day boundaries."""

    def __init__(self, chunks: Iterable[ChunkArrays]) -> None:
        self._iter = iter(chunks)
        self._eof = False
        self._prev_id: int | None = None
        self._prev_rt: int | None = None
        self._pending: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = None

    def _next_processed(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
        if self._pending is not None:
            chunk = self._pending
            self._pending = None
            return chunk
        while not self._eof:
            raw = next(self._iter, None)
            if raw is None:
                self._eof = True
                return None
            ids, t_ms, price, qty, buyer_maker = raw
            n = len(ids)
            if n == 0:
                continue
            rt = np.maximum.accumulate(t_ms)
            if self._prev_rt is not None:
                rt = np.maximum(self._prev_rt, rt)
            gap = np.empty(n, dtype=np.bool_)
            if self._prev_id is None:
                gap[0] = False
            else:
                gap[0] = int(ids[0]) != self._prev_id + 1
            if n > 1:
                gap[1:] = ids[1:] != (ids[:-1] + 1)
            self._prev_id = int(ids[-1])
            self._prev_rt = int(rt[-1])
            return (rt, price, qty, buyer_maker, gap)
        return None

    def read_before(self, end_ms: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Return all remaining trades with `rt < end_ms` in rising id order."""
        rts: list[np.ndarray] = []
        prices: list[np.ndarray] = []
        qtys: list[np.ndarray] = []
        makers: list[np.ndarray] = []
        gaps: list[np.ndarray] = []

        while True:
            chunk = self._next_processed()
            if chunk is None:
                break
            c_rt, c_price, c_qty, c_maker, c_gap = chunk
            cut = int(np.searchsorted(c_rt, end_ms, side="left"))
            if cut > 0:
                rts.append(c_rt[:cut])
                prices.append(c_price[:cut])
                qtys.append(c_qty[:cut])
                makers.append(c_maker[:cut])
                gaps.append(c_gap[:cut])
            if cut < len(c_rt):
                self._pending = (c_rt[cut:], c_price[cut:], c_qty[cut:], c_maker[cut:], c_gap[cut:])
                break

        if not rts:
            return (_EMPTY_I64, _EMPTY_F64, _EMPTY_F64, _EMPTY_BOOL, _EMPTY_BOOL)
        if len(rts) == 1:
            return (rts[0], prices[0], qtys[0], makers[0], gaps[0])
        return (
            np.concatenate(rts),
            np.concatenate(prices),
            np.concatenate(qtys),
            np.concatenate(makers),
            np.concatenate(gaps),
        )


def _concat_nonempty(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    if len(a) == 0:
        return b
    if len(b) == 0:
        return a
    return np.concatenate((a, b))


def _advance_day_flows(
    num_sec_by_tau: dict[int, np.ndarray],
    den_sec_by_tau: dict[int, np.ndarray],
    flow_carry_num: dict[int, float],
    flow_carry_den: dict[int, float],
) -> dict[int, np.ndarray]:
    """Advance piecewise fading flows for one day and return arrays indexed up to and without each second."""
    d_flow: dict[int, np.ndarray] = {}
    for tau in FLOW_TAUS:
        num_end, new_num = _piecewise_decay(num_sec_by_tau[tau], tau, flow_carry_num[tau])
        den_end, new_den = _piecewise_decay(den_sec_by_tau[tau], tau, flow_carry_den[tau])
        # Index j holds the decaying sum up to and without second (day_start_s + j).
        num_before = np.empty(DAY_S, dtype=np.float64)
        den_before = np.empty(DAY_S, dtype=np.float64)
        num_before[0] = flow_carry_num[tau]
        num_before[1:] = num_end[:-1]
        den_before[0] = flow_carry_den[tau]
        den_before[1:] = den_end[:-1]
        flow_arr = np.full(DAY_S, np.nan, dtype=np.float64)
        pos = den_before > 0.0
        np.divide(num_before, den_before, out=flow_arr, where=pos)
        d_flow[tau] = flow_arr
        flow_carry_num[tau] = new_num
        flow_carry_den[tau] = new_den
    return d_flow


def _compute_daily_figures(
    sum_r2_hist: dict[int, deque[float]],
    val_hist: deque[float],
    gcd_hist: deque[int],
    box_hist: deque[float],
) -> DailyFigures:
    if len(val_hist) == DAILY_WINDOW_DAYS:
        u = {w: math.sqrt(sum(sum_r2_hist[w]) / (DAILY_WINDOW_DAYS * (DAY_S // w))) for w in U_WINDOWS}
        total_val = sum(val_hist)
        v = {w: total_val / (DAILY_WINDOW_DAYS * (DAY_S // w)) for w in V_WINDOWS}
        step_e8 = math.gcd(*gcd_hist)
    else:
        u = {w: 0.0 for w in U_WINDOWS}
        v = {w: 0.0 for w in V_WINDOWS}
        step_e8 = 0
    d_bp = min(60.0, max(20.0, u[600]))
    box_widths = np.full(BOX_HOURS, np.nan, dtype=np.float64)
    if box_hist:
        n_b = len(box_hist)
        box_widths[BOX_HOURS - n_b :] = np.fromiter(box_hist, dtype=np.float64, count=n_b)
    return DailyFigures(u=u, v=v, d_bp=d_bp, step_e8=step_e8, box_widths=box_widths)


def _day_box_widths(full_high: np.ndarray, full_low: np.ndarray, base_s: int, day_end_s: int) -> np.ndarray:
    """Compute the 24 hourly box widths ending at `day_end_s - 23*3600 .. day_end_s`.

    Each box is `[h - 14460, h - 60)` (length 14,400 s). All 24 boxes lie inside `[base_s, day_end_s)`.
    """
    rmax = rolling_max(full_high, BOX_LEN_S)
    rmin = rolling_min(full_low, BOX_LEN_S)
    widths = np.full(HOURS_PER_DAY, np.nan, dtype=np.float64)
    for j in range(HOURS_PER_DAY):
        h = day_end_s - (HOURS_PER_DAY - 1 - j) * HOUR_S
        a = (h - BOX_LEN_S - BOX_LAG_S) - base_s
        hi = float(rmax[a])
        lo = float(rmin[a])
        if math.isfinite(hi) and math.isfinite(lo) and lo > 0.0:
            widths[j] = 10_000.0 * (hi - lo) / lo
    return widths


def days_from_chunks(
    chunks: Iterable[ChunkArrays],
    *,
    symbol: str,
    warm_start_ms: int,
    end_ms: int,
) -> Iterator[Day]:
    """Build `Day` objects over `[warm_start_ms, end_ms)` from validated `ChunkArrays`."""
    if warm_start_ms % DAY_MS != 0 or end_ms % DAY_MS != 0 or end_ms <= warm_start_ms:
        raise ValueError(f"Invalid day span [{warm_start_ms}, {end_ms}) for {symbol}")
    warm_start_s = warm_start_ms // 1000
    n_days = (end_ms - warm_start_ms) // DAY_MS
    reader = _DayTradeReader(chunks)

    # Seed carried state from any stray rows timed before `warm_start_ms`.
    last_price = math.nan
    last_buy_price = math.nan
    last_buy_rt = -1
    last_sell_price = math.nan
    last_sell_rt = -1
    last_gap_rt = -1

    pre_rt, pre_price, _pre_qty, pre_maker, pre_gap = reader.read_before(warm_start_ms)
    if len(pre_rt) > 0:
        last_price = float(pre_price[-1])
        buy_idx = np.flatnonzero(~pre_maker)
        if len(buy_idx) > 0:
            bi = int(buy_idx[-1])
            last_buy_price = float(pre_price[bi])
            last_buy_rt = int(pre_rt[bi])
        sell_idx = np.flatnonzero(pre_maker)
        if len(sell_idx) > 0:
            si = int(sell_idx[-1])
            last_sell_price = float(pre_price[si])
            last_sell_rt = int(pre_rt[si])
        gap_idx = np.flatnonzero(pre_gap)
        if len(gap_idx) > 0:
            last_gap_rt = int(pre_rt[int(gap_idx[-1])])

    # Prefix arrays hold the trailing PREFIX_S seconds of the previous day.
    p_last_price = np.full(PREFIX_S, last_price, dtype=np.float64)
    p_high = np.full(PREFIX_S, np.nan, dtype=np.float64)
    p_low = np.full(PREFIX_S, np.nan, dtype=np.float64)
    p_buy_val = np.zeros(PREFIX_S, dtype=np.float64)
    p_sell_val = np.zeros(PREFIX_S, dtype=np.float64)
    p_trade_count = np.zeros(PREFIX_S, dtype=np.int64)
    p_last_buy_price = np.full(PREFIX_S, last_buy_price, dtype=np.float64)
    p_last_buy_rt = np.full(PREFIX_S, last_buy_rt, dtype=np.int64)
    p_last_sell_price = np.full(PREFIX_S, last_sell_price, dtype=np.float64)
    p_last_sell_rt = np.full(PREFIX_S, last_sell_rt, dtype=np.int64)
    p_last_gap_rt = np.full(PREFIX_S, last_gap_rt, dtype=np.int64)
    p_flow: dict[int, np.ndarray] = {tau: np.full(PREFIX_S, np.nan, dtype=np.float64) for tau in FLOW_TAUS}

    p_trade_rt = _EMPTY_I64
    p_trade_price = _EMPTY_F64
    p_trade_value = _EMPTY_F64
    p_trade_bc = _EMPTY_BOOL

    flow_carry_num: dict[int, float] = {tau: 0.0 for tau in FLOW_TAUS}
    flow_carry_den: dict[int, float] = {tau: 0.0 for tau in FLOW_TAUS}

    sum_r2_hist: dict[int, deque[float]] = {w: deque(maxlen=DAILY_WINDOW_DAYS) for w in U_WINDOWS}
    val_hist: deque[float] = deque(maxlen=DAILY_WINDOW_DAYS)
    gcd_hist: deque[int] = deque(maxlen=DAILY_WINDOW_DAYS)
    box_hist: deque[float] = deque(maxlen=BOX_HOURS)
    prev_daily: DailyFigures | None = None

    for d_idx in range(n_days):
        day_start_s = warm_start_s + d_idx * DAY_S
        day_end_s = day_start_s + DAY_S
        base_s = day_start_s - PREFIX_S
        day_end_ms = day_end_s * 1000

        rt, price, qty, buyer_maker, gap = reader.read_before(day_end_ms)
        if len(rt) > 0:
            sec = (rt // 1000) - day_start_s
            val = price * qty
            buyer_crossed = ~buyer_maker

            d_trade_count = np.bincount(sec, minlength=DAY_S).astype(np.int64, copy=False)
            d_buy_val = np.bincount(sec, weights=np.where(buyer_crossed, val, 0.0), minlength=DAY_S)
            d_sell_val = np.bincount(sec, weights=np.where(buyer_maker, val, 0.0), minlength=DAY_S)

            d_high = np.full(DAY_S, -np.inf, dtype=np.float64)
            np.maximum.at(d_high, sec, price)
            d_high[d_high == -np.inf] = np.nan

            d_low = np.full(DAY_S, np.inf, dtype=np.float64)
            np.minimum.at(d_low, sec, price)
            d_low[d_low == np.inf] = np.nan

            lp_raw, lp_has = _last_per_sec(sec, price, DAY_S, math.nan)
            d_last_price = _ffill(lp_raw, lp_has, last_price)

            b_sec = sec[buyer_crossed]
            bp_raw, bp_has = _last_per_sec(b_sec, price[buyer_crossed], DAY_S, math.nan)
            br_raw, br_has = _last_per_sec(b_sec, rt[buyer_crossed], DAY_S, -1)
            d_last_buy_price = _ffill(bp_raw, bp_has, last_buy_price)
            d_last_buy_rt = _ffill(br_raw, br_has, last_buy_rt)

            s_sec = sec[buyer_maker]
            sp_raw, sp_has = _last_per_sec(s_sec, price[buyer_maker], DAY_S, math.nan)
            sr_raw, sr_has = _last_per_sec(s_sec, rt[buyer_maker], DAY_S, -1)
            d_last_sell_price = _ffill(sp_raw, sp_has, last_sell_price)
            d_last_sell_rt = _ffill(sr_raw, sr_has, last_sell_rt)

            gr_raw, gr_has = _last_per_sec(sec[gap], rt[gap], DAY_S, -1)
            d_last_gap_rt = _ffill(gr_raw, gr_has, last_gap_rt)

            g_sign = np.where(buyer_crossed, 1.0, -1.0)
            sec_end_ms = (day_start_s + sec + 1) * 1000
            num_sec_by_tau: dict[int, np.ndarray] = {}
            den_sec_by_tau: dict[int, np.ndarray] = {}
            for tau in FLOW_TAUS:
                decay_in_sec = np.exp(-(sec_end_ms - rt) / (1000.0 * tau))
                num_sec_by_tau[tau] = np.bincount(sec, weights=g_sign * val * decay_in_sec, minlength=DAY_S)
                den_sec_by_tau[tau] = np.bincount(sec, weights=val * decay_in_sec, minlength=DAY_S)
            d_flow = _advance_day_flows(num_sec_by_tau, den_sec_by_tau, flow_carry_num, flow_carry_den)

            day_val = float(np.sum(val))
            uniq_prices = np.unique(price)
            day_gcd = math.gcd(*(price_to_e8(float(px)) for px in uniq_prices))
        else:
            val = _EMPTY_F64
            buyer_crossed = _EMPTY_BOOL
            d_trade_count = np.zeros(DAY_S, dtype=np.int64)
            d_buy_val = np.zeros(DAY_S, dtype=np.float64)
            d_sell_val = np.zeros(DAY_S, dtype=np.float64)
            d_high = np.full(DAY_S, np.nan, dtype=np.float64)
            d_low = np.full(DAY_S, np.nan, dtype=np.float64)
            d_last_price = np.full(DAY_S, last_price, dtype=np.float64)
            d_last_buy_price = np.full(DAY_S, last_buy_price, dtype=np.float64)
            d_last_buy_rt = np.full(DAY_S, last_buy_rt, dtype=np.int64)
            d_last_sell_price = np.full(DAY_S, last_sell_price, dtype=np.float64)
            d_last_sell_rt = np.full(DAY_S, last_sell_rt, dtype=np.int64)
            d_last_gap_rt = np.full(DAY_S, last_gap_rt, dtype=np.int64)

            zeros_d = np.zeros(DAY_S, dtype=np.float64)
            zeros_by_tau = {tau: zeros_d for tau in FLOW_TAUS}
            d_flow = _advance_day_flows(zeros_by_tau, zeros_by_tau, flow_carry_num, flow_carry_den)

            day_val = 0.0
            day_gcd = 0

        full_last_price = np.concatenate((p_last_price, d_last_price))
        full_high = np.concatenate((p_high, d_high))
        full_low = np.concatenate((p_low, d_low))
        full_buy_val = np.concatenate((p_buy_val, d_buy_val))
        full_sell_val = np.concatenate((p_sell_val, d_sell_val))
        full_trade_count = np.concatenate((p_trade_count, d_trade_count))
        full_last_buy_price = np.concatenate((p_last_buy_price, d_last_buy_price))
        full_last_buy_rt = np.concatenate((p_last_buy_rt, d_last_buy_rt))
        full_last_sell_price = np.concatenate((p_last_sell_price, d_last_sell_price))
        full_last_sell_rt = np.concatenate((p_last_sell_rt, d_last_sell_rt))
        full_last_gap_rt = np.concatenate((p_last_gap_rt, d_last_gap_rt))
        full_flow_fast = np.concatenate((p_flow[30], d_flow[30]))
        full_flow_mid = np.concatenate((p_flow[300], d_flow[300]))
        full_flow_slow = np.concatenate((p_flow[3600], d_flow[3600]))

        full_trade_rt = _concat_nonempty(p_trade_rt, rt)
        full_trade_price = _concat_nonempty(p_trade_price, price)
        full_trade_value = _concat_nonempty(p_trade_value, val)
        full_trade_bc = _concat_nonempty(p_trade_bc, buyer_crossed)

        daily = _compute_daily_figures(sum_r2_hist, val_hist, gcd_hist, box_hist)
        yield Day(
            symbol=symbol,
            start_s=day_start_s,
            base_s=base_s,
            last_price=full_last_price,
            high=full_high,
            low=full_low,
            buy_val=full_buy_val,
            sell_val=full_sell_val,
            trade_count=full_trade_count,
            last_buy_price=full_last_buy_price,
            last_buy_rt=full_last_buy_rt,
            last_sell_price=full_last_sell_price,
            last_sell_rt=full_last_sell_rt,
            last_gap_rt=full_last_gap_rt,
            trade_rt=full_trade_rt,
            trade_price=full_trade_price,
            trade_value=full_trade_value,
            trade_buyer_crossed=full_trade_bc,
            u=daily.u,
            v=daily.v,
            d_bp=daily.d_bp,
            step_e8=daily.step_e8,
            box_widths=daily.box_widths,
            flow_fast=full_flow_fast,
            flow_mid=full_flow_mid,
            flow_slow=full_flow_slow,
            prev_daily=prev_daily,
        )

        # Advance rolling daily histories using the day just finished.
        for w in U_WINDOWS:
            n_win = DAY_S // w
            win_counts = d_trade_count.reshape(n_win, w).sum(axis=1)
            idx_start = PREFIX_S + np.arange(n_win, dtype=np.int64) * w - 1
            idx_end = PREFIX_S + (np.arange(n_win, dtype=np.int64) + 1) * w - 1
            p_s = full_last_price[idx_start]
            p_e = full_last_price[idx_end]
            valid = (win_counts > 0) & np.isfinite(p_s) & np.isfinite(p_e) & (p_s > 0.0) & (p_e > 0.0)
            r = np.zeros(n_win, dtype=np.float64)
            if np.any(valid):
                r[valid] = 10_000.0 * np.log(p_e[valid] / p_s[valid])
            sum_r2_hist[w].append(float(np.sum(r * r)))
        val_hist.append(day_val)
        gcd_hist.append(day_gcd)
        for bw in _day_box_widths(full_high, full_low, base_s, day_end_s):
            box_hist.append(float(bw))
        prev_daily = daily

        # Advance carried scalars and PREFIX_S tails (copied so yielded arrays never alias future days).
        last_price = float(full_last_price[-1])
        last_buy_price = float(full_last_buy_price[-1])
        last_buy_rt = int(full_last_buy_rt[-1])
        last_sell_price = float(full_last_sell_price[-1])
        last_sell_rt = int(full_last_sell_rt[-1])
        last_gap_rt = int(full_last_gap_rt[-1])

        p_last_price = full_last_price[-PREFIX_S:].copy()
        p_high = full_high[-PREFIX_S:].copy()
        p_low = full_low[-PREFIX_S:].copy()
        p_buy_val = full_buy_val[-PREFIX_S:].copy()
        p_sell_val = full_sell_val[-PREFIX_S:].copy()
        p_trade_count = full_trade_count[-PREFIX_S:].copy()
        p_last_buy_price = full_last_buy_price[-PREFIX_S:].copy()
        p_last_buy_rt = full_last_buy_rt[-PREFIX_S:].copy()
        p_last_sell_price = full_last_sell_price[-PREFIX_S:].copy()
        p_last_sell_rt = full_last_sell_rt[-PREFIX_S:].copy()
        p_last_gap_rt = full_last_gap_rt[-PREFIX_S:].copy()
        p_flow = {
            30: full_flow_fast[-PREFIX_S:].copy(),
            300: full_flow_mid[-PREFIX_S:].copy(),
            3600: full_flow_slow[-PREFIX_S:].copy(),
        }

        keep_ms = (day_end_s - PREFIX_S) * 1000
        cut_t = int(np.searchsorted(full_trade_rt, keep_ms, side="left"))
        if cut_t < len(full_trade_rt):
            p_trade_rt = full_trade_rt[cut_t:].copy()
            p_trade_price = full_trade_price[cut_t:].copy()
            p_trade_value = full_trade_value[cut_t:].copy()
            p_trade_bc = full_trade_bc[cut_t:].copy()
        else:
            p_trade_rt = _EMPTY_I64
            p_trade_price = _EMPTY_F64
            p_trade_value = _EMPTY_F64
            p_trade_bc = _EMPTY_BOOL


def days(folder: Path, symbol: str, part: Part, *, allow_check: bool = False) -> Iterator[Day]:
    """Stream one `Day` per UTC day of `part` (look-back included) from reduced Parquet files in `folder`."""
    paths = part_files(folder, symbol, part, allow_check=allow_check)
    warm_start_ms = part.first_ms - part.warm_ms
    yield from days_from_chunks(
        iter_rows(paths, symbol=symbol),
        symbol=symbol,
        warm_start_ms=warm_start_ms,
        end_ms=part.end_ms,
    )
