"""The z and the position rule of study DR2. SANDBOX, exploration, no claim.

The module reads no file, knows no symbol list and no date. It turns arrays of bar opens, bar closes, readings and
funding settlements into a z per coin-bar and into per-bar and per-day figures of one book of sleeves. The words of the
study brief DR2 (draft 4, "The signal" and "The position rule") and of build brief 49a govern, and nothing here tunes a
formula. The returns, the drift constant, the funding and the two daily series are those of `sandbox.dr1_book`, which
is imported and not copied.

Inputs: `T` bars on a regular grid, `N` coins. `opens` and `closes` are float64 of shape (T, N) with NaN where a coin
has no bar. Bar t opens at `open_ms[t]` and closes at `open_ms[t + 1]`. `z[t, i]` is the z of the coin's bar t, known
at that bar's close. The decision at the close of bar t - 1 (the instant `open_ms[t]`) uses the z of the coin's bar
t - 2, which closed one bar earlier, and is filled at the open of the coin's next bar from index t on. Capital is fixed
at 1 and not compounded. Between trades a position is a fixed number of contracts.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from sandbox.dr1_book import (
    DAY_MS,
    FEE_BPS,
    DailySeries,
    _as_grid,
    _as_matrix,
    _as_slippage,
    _bar_returns,
    _check_prices,
    _events,
    daily_series,
)

Z_WINDOW = 540
Z_MIN_SAMPLES = 30
Z_VARIANCE_FLOOR = 1e-12
SCALE = 3.0
SLEEVE = 0.1
BANDS = (0.25, 0.5)

# CHOICE: the z windows are evaluated in blocks of this many bars to bound the memory of the window matrix.
_Z_BLOCK = 256

__all__ = [
    "BANDS",
    "DAY_MS",
    "FEE_BPS",
    "SCALE",
    "SLEEVE",
    "Z_MIN_SAMPLES",
    "Z_VARIANCE_FLOOR",
    "Z_WINDOW",
    "BookResult",
    "DailySeries",
    "daily_series",
    "run_book",
    "trailing_z",
]


@dataclass(frozen=True, eq=False)
class BookResult:
    """Per-bar figures of one run. `long` and `short` split `gross` by the sign of the weight at the bar's open.

    `weights` is the weight of each coin at its bar's open after any fill, `targets` the target exposure of the
    decision taken at the bar's open (NaN where no usable decision was taken) and `no_z` is True where the coin has a
    bar and the decision at that bar's close has no z to use.
    """

    gross: np.ndarray
    free: np.ndarray
    cost: np.ndarray
    traded: np.ndarray
    long: np.ndarray
    short: np.ndarray
    weights: np.ndarray
    fills: np.ndarray
    targets: np.ndarray
    no_z: np.ndarray
    funding: tuple[tuple[int, int, float], ...]
    m: np.ndarray


# 1. The z (signal step 2)


def _check_count(name: str, value: int, minimum: int) -> int:
    # CHOICE: a bool is refused as a count, although it is an int in Python.
    if isinstance(value, bool) or not isinstance(value, int | np.integer):
        raise ValueError(f"{name} must be an integer")
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return int(value)


def _coin_z(values: np.ndarray, window: int, min_samples: int) -> np.ndarray:
    """The z of every own bar of one coin. `values` holds the readings of the coin's own bars in order.

    Every window is built from its own values, with a mean and a two-pass variance per window, so no rounding is
    carried from one bar to the next.
    """
    n = int(values.size)
    out = np.full(n, np.nan, dtype=np.float64)
    # The front is padded with NaN so that the first windows are clipped at the coin's first own bar.
    padded = np.concatenate((np.full(window - 1, np.nan, dtype=np.float64), values))
    # CHOICE: numpy's sliding window view is reached through `np.lib.stride_tricks`, so the import list stays as ruled.
    view = np.lib.stride_tricks.sliding_window_view(padded, window)
    for start in range(0, n, _Z_BLOCK):
        stop = min(start + _Z_BLOCK, n)
        block = view[start:stop]
        finite = np.isfinite(block)
        count = finite.sum(axis=1)
        safe = np.maximum(count, 1)
        filled = np.where(finite, block, 0.0)
        mean = filled.sum(axis=1) / safe
        dev = np.where(finite, block - mean[:, None], 0.0)
        variance = (dev * dev).sum(axis=1) / np.maximum(count - 1, 1)
        mean_square = (filled * filled).sum(axis=1) / safe
        floor = Z_VARIANCE_FLOOR * np.maximum(mean_square, mean * mean)
        own = values[start:stop]
        ok = np.isfinite(own) & (count >= min_samples) & (variance > floor)
        denominator = np.sqrt(np.where(ok, variance, 1.0))
        out[start:stop] = np.where(ok, (own - mean) / denominator, np.nan)
    return out


def trailing_z(
    readings: np.ndarray,
    has: np.ndarray,
    window: int = Z_WINDOW,
    min_samples: int = Z_MIN_SAMPLES,
) -> np.ndarray:
    """The z of each coin-bar, shape (T, N), NaN for no z.

    For the coin's j-th own bar the window is its own bars j - window + 1 to j, clipped at its first own bar, and the
    sample is the finite readings of those bars. There is no z when the bar's own reading is not finite, when the
    sample has fewer than `min_samples` values, or when its sample variance (divisor n - 1) is not above
    `Z_VARIANCE_FLOOR` times the larger of its mean square and its squared mean. Otherwise z is the bar's reading less
    the sample mean, over the sample standard deviation. A grid index without a bar has no z, is no slot of any window
    and its reading is never used. A bar without a reading is a slot and adds nothing to the sample. The z of a bar
    uses readings up to that bar only.
    """
    values = np.asarray(readings, dtype=np.float64)
    mask = np.asarray(has)
    if values.ndim != 2:
        raise ValueError("readings must be two-dimensional")
    if mask.shape != values.shape:
        raise ValueError(f"has has shape {mask.shape}, expected {values.shape}")
    if mask.dtype != np.bool_:
        raise ValueError("has must be a bool array")
    win = _check_count("window", window, 2)
    need = _check_count("min_samples", min_samples, 2)
    if need > win:
        raise ValueError("min_samples must not exceed window")
    out = np.full(values.shape, np.nan, dtype=np.float64)
    for i in range(values.shape[1]):
        own = np.flatnonzero(mask[:, i])
        if own.size:
            out[own, i] = _coin_z(values[own, i], win, need)
    return out


# 2. Validation of the scalars


def _check_number(name: str, value: float, *, minimum: float, strict: bool) -> float:
    # CHOICE: a bool is refused as a number, and a value that float() cannot read is a ValueError.
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number") from None
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    if (number <= minimum) if strict else (number < minimum):
        raise ValueError(f"{name} must be {'above' if strict else 'at least'} {minimum}")
    return number


# 3. The book


def run_book(
    open_ms: np.ndarray,
    opens: np.ndarray,
    closes: np.ndarray,
    z: np.ndarray,
    symbols: Sequence[str],
    slippage_bps: Sequence[float],
    funding: Mapping[str, tuple[Sequence[int], Sequence[float]]],
    length_ms: int,
    band: float,
    fee_bps: float = FEE_BPS,
    scale: float = SCALE,
    sleeve: float = SLEEVE,
) -> BookResult:
    """Run the book of DR2 over the grid and return its per-bar figures.

    At each bar index t, at the instant f = open_ms[t], in this order: (a) the settlements up to f are charged on the
    contracts held before any fill at f, (b) each coin whose bars t - 1 and t - 2 exist and whose z at t - 2 is finite
    decides, with target exposure -tanh(z / scale) and the held exposure valued at the close of bar t - 1, and sets a
    pending target weight when the two differ by more than `band`, (c) a coin with a pending target and a bar at t
    trades to it at the open, (d) the bar's return is booked on the weights held at the open, after the fill.
    """
    band_x = _check_number("band", band, minimum=0.0, strict=False)
    fee_x = _check_number("fee_bps", fee_bps, minimum=0.0, strict=False)
    scale_x = _check_number("scale", scale, minimum=0.0, strict=True)
    sleeve_x = _check_number("sleeve", sleeve, minimum=0.0, strict=True)
    ms = _as_grid(open_ms, length_ms)
    n_bars = int(ms.size)
    names = list(symbols)
    n_coins = len(names)
    if n_coins == 0:
        raise ValueError("symbols is empty")
    if len(set(names)) != n_coins:
        raise ValueError("symbols are not distinct")
    shape = (n_bars, n_coins)
    o = _as_matrix("opens", opens, shape)
    c = _as_matrix("closes", closes, shape)
    zz = _as_matrix("z", z, shape)
    has = _check_prices(o, c)
    slip = _as_slippage(slippage_bps, n_coins).tolist()
    ev_s, ev_i, ev_rate = _events(funding, {name: i for i, name in enumerate(names)})
    n_ev = len(ev_s)

    ret, span, m = _bar_returns(o, c, has)
    adjusted = ret - span * m

    # CHOICE: the loop runs on plain Python floats (arrays turned into lists once), so each figure is the same float
    # operation as in a one-coin-at-a-time reading of the rules.
    o_rows = o.tolist()
    c_rows = c.tolist()
    z_rows = zz.tolist()
    has_rows = has.tolist()
    ret_rows = ret.tolist()
    adj_rows = adjusted.tolist()
    ms_list = ms.tolist()

    q = [0.0] * n_coins
    pending: list[float | None] = [None] * n_coins
    last_open = [math.nan] * n_coins

    gross = [0.0] * n_bars
    free = [0.0] * n_bars
    cost = [0.0] * n_bars
    traded = [0.0] * n_bars
    long_part = [0.0] * n_bars
    short_part = [0.0] * n_bars
    weights = [[0.0] * n_coins for _ in range(n_bars)]
    fills = [[False] * n_coins for _ in range(n_bars)]
    targets = [[math.nan] * n_coins for _ in range(n_bars)]
    no_z = [[False] * n_coins for _ in range(n_bars)]
    charges: list[tuple[int, int, float]] = []

    first_ms = int(ms[0])
    ev = 0
    for t in range(n_bars):
        f = ms_list[t]

        # a. Funding, on the contracts held before any fill at f.
        while ev < n_ev and ev_s[ev] <= f:
            s, i = ev_s[ev], ev_i[ev]
            if s >= first_ms and q[i] != 0.0:
                price = o_rows[t][i] if (s == f and has_rows[t][i]) else last_open[i]
                charges.append((s, i, ev_rate[ev] * q[i] * price))
            ev += 1

        for i in range(n_coins):
            # b. Decision at the close of the coin's bar t - 1, with the z of its bar t - 2.
            if t >= 2 and has_rows[t - 1][i] and has_rows[t - 2][i]:
                zv = z_rows[t - 2][i]
                if math.isfinite(zv):
                    target = -math.tanh(zv / scale_x)
                    targets[t][i] = target
                    held = q[i] * c_rows[t - 1][i] / sleeve_x
                    if abs(target - held) > band_x:
                        pending[i] = target * sleeve_x

            if not has_rows[t][i]:
                continue
            no_z[t][i] = not (t >= 1 and has_rows[t - 1][i] and math.isfinite(z_rows[t - 1][i]))
            price = o_rows[t][i]

            # c. Fill at the open of the coin's bar t.
            goal = pending[i]
            if goal is not None:
                moved = abs(goal - q[i] * price)
                traded[t] += moved
                cost[t] += moved * (fee_x + slip[i]) / 1e4
                q[i] = goal / price
                pending[i] = None
                fills[t][i] = True

            # d. The bar's return on the weight held at the open, after the fill.
            last_open[i] = price
            w = q[i] * price
            weights[t][i] = w
            contribution = w * ret_rows[t][i]
            gross[t] += contribution
            free[t] += w * adj_rows[t][i]
            if w > 0.0:
                long_part[t] += contribution
            elif w < 0.0:
                short_part[t] += contribution

    # Settlements strictly inside the last bar are charged on the contracts held over it.
    end_ms = int(ms[-1]) + int(length_ms)
    while ev < n_ev and ev_s[ev] < end_ms:
        s, i = ev_s[ev], ev_i[ev]
        if q[i] != 0.0:
            charges.append((s, i, ev_rate[ev] * q[i] * last_open[i]))
        ev += 1

    return BookResult(
        gross=np.array(gross, dtype=np.float64),
        free=np.array(free, dtype=np.float64),
        cost=np.array(cost, dtype=np.float64),
        traded=np.array(traded, dtype=np.float64),
        long=np.array(long_part, dtype=np.float64),
        short=np.array(short_part, dtype=np.float64),
        weights=np.array(weights, dtype=np.float64).reshape(shape),
        fills=np.array(fills, dtype=np.bool_).reshape(shape),
        targets=np.array(targets, dtype=np.float64).reshape(shape),
        no_z=np.array(no_z, dtype=np.bool_).reshape(shape),
        funding=tuple(charges),
        m=m,
    )
