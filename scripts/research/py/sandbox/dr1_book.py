"""The book of study DR1: eight rules on arrays. SANDBOX, exploration, no claim.

The module reads no file, knows no symbol list and no date. It turns arrays of bar opens, bar closes, readings and
funding settlements into per-bar and per-day figures of one long-short book. The words of the study brief DR1 (draft 5,
"The book") and of build brief 41c govern, and nothing here tunes a formula.

Inputs: `T` bars on a regular grid, `N` coins. `opens` and `closes` are float64 of shape (T, N) with NaN where a coin
has no bar. `readings[t, i]` is the reading of the bar that opens at `open_ms[t]`, known at its close, NaN for no
reading. The book decides at the close of bar t - 1, which is the instant `open_ms[t]`, and fills at the open of bar t.
Capital is fixed at 1 and not compounded. Between trades a position is a fixed number of contracts.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache

import numpy as np

FEE_BPS = 5.0
BAND = 0.09
MIN_RANKED = 5
DAY_MS = 86_400_000

__all__ = [
    "BAND",
    "DAY_MS",
    "FEE_BPS",
    "MIN_RANKED",
    "BookResult",
    "DailySeries",
    "daily_series",
    "run_book",
    "targets",
]


@dataclass(frozen=True, eq=False)
class BookResult:
    """Per-bar figures of one run. `long` and `short` split `gross` by the sign of the weight at the bar's open."""

    gross: np.ndarray
    free: np.ndarray
    cost: np.ndarray
    traded: np.ndarray
    long: np.ndarray
    short: np.ndarray
    rebalanced: np.ndarray
    ranked: np.ndarray
    weights: np.ndarray
    funding: tuple[tuple[int, int, float], ...]
    m: np.ndarray


@dataclass(frozen=True, eq=False)
class DailySeries:
    """One daily series from the first day with a held book to the UTC day of the last bar."""

    days: np.ndarray
    gross: np.ndarray
    free: np.ndarray
    cost: np.ndarray
    funding: np.ndarray
    net: np.ndarray
    net_free: np.ndarray


# 1. Targets (rule 1)


@cache
def _denominator(n: int) -> float:
    return math.fsum(abs((n + 1) / 2 - r) for r in range(1, n + 1))


def _check_min_ranked(min_ranked: int) -> None:
    # With one ranked coin the numerator and the denominator of rule 1 are both zero.
    if min_ranked < 2:
        raise ValueError("min_ranked must be at least 2")


def _symbol_ranks(symbols: Sequence[str]) -> np.ndarray:
    """Position of each symbol in ascending symbol order, the tie-break of rule 1."""
    order = sorted(range(len(symbols)), key=lambda i: symbols[i])
    ranks = np.empty(len(symbols), dtype=np.int64)
    ranks[order] = np.arange(len(symbols), dtype=np.int64)
    return ranks


def _targets_row(row: np.ndarray, sym_rank: np.ndarray, min_ranked: int) -> tuple[np.ndarray | None, int]:
    """Targets of one decision and the number of ranked coins. The array is None below `min_ranked`."""
    idx = np.flatnonzero(np.isfinite(row))
    n = int(idx.size)
    if n < min_ranked:
        return None, n
    order = idx[np.lexsort((sym_rank[idx], row[idx]))]
    out = np.zeros(row.size, dtype=np.float64)
    out[order] = ((n + 1) / 2 - np.arange(1, n + 1)) / _denominator(n)
    return out, n


def targets(readings_row: np.ndarray, symbols: Sequence[str], min_ranked: int = MIN_RANKED) -> np.ndarray | None:
    """The target weights of rule 1 for one decision, or None when fewer than `min_ranked` coins have a reading.

    The coin of rank r (1 is the lowest reading) gets ((n + 1) / 2 - r) divided by the sum over all ranks of the
    absolute value of that numerator. A tie in the reading goes to the symbol in ascending order, which takes the lower
    rank. A coin without a finite reading is not ranked and has the target 0.
    """
    _check_min_ranked(min_ranked)
    row = np.asarray(readings_row, dtype=np.float64)
    if row.ndim != 1 or row.size != len(symbols):
        raise ValueError("readings_row must be one-dimensional with one value per symbol")
    result, _ = _targets_row(row, _symbol_ranks(symbols), min_ranked)
    return result


# 2. Validation


def _as_grid(open_ms: np.ndarray, length_ms: int) -> np.ndarray:
    ms = np.asarray(open_ms)
    if ms.ndim != 1 or ms.dtype.kind not in "iu":
        raise ValueError("open_ms must be a one-dimensional integer array")
    if ms.size < 2:
        raise ValueError("open_ms needs at least 2 bars")
    if isinstance(length_ms, bool) or not isinstance(length_ms, int | np.integer) or length_ms <= 0:
        raise ValueError("length_ms must be a positive integer")
    ms = ms.astype(np.int64)
    if np.any(np.diff(ms) != length_ms):
        raise ValueError("open_ms is not a regular grid of length_ms")
    return ms


def _as_matrix(name: str, values: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    arr = np.asarray(values, dtype=np.float64)
    if arr.shape != shape:
        raise ValueError(f"{name} has shape {arr.shape}, expected {shape}")
    return arr


def _check_prices(opens: np.ndarray, closes: np.ndarray) -> np.ndarray:
    """Return the mask of bars that exist, after the checks on opens and closes."""
    has = ~np.isnan(opens)
    if np.any(has & ~(np.isfinite(opens) & (opens > 0.0))):
        raise ValueError("a bar open must be finite and above zero")
    if np.any(has & ~(np.isfinite(closes) & (closes > 0.0))):
        raise ValueError("a bar with an open needs a finite close above zero")
    if np.any(~has & ~np.isnan(closes)):
        raise ValueError("a close where the open is NaN")
    return has


def _as_slippage(values: Sequence[float], n: int) -> np.ndarray:
    slip = np.asarray(values, dtype=np.float64)
    if slip.shape != (n,):
        raise ValueError(f"slippage_bps has shape {slip.shape}, expected {(n,)}")
    if not np.all(np.isfinite(slip)) or np.any(slip < 0.0):
        raise ValueError("slippage_bps must be finite and zero or above")
    return slip


def _events(
    funding: Mapping[str, tuple[Sequence[int], Sequence[float]]], index: Mapping[str, int]
) -> tuple[list[int], list[int], list[float]]:
    """All settlements as parallel lists, sorted by instant and then coin index, ties kept in the order given."""
    instants: list[np.ndarray] = []
    coins: list[np.ndarray] = []
    rates: list[np.ndarray] = []
    for symbol, pair in funding.items():
        if symbol not in index:
            raise ValueError(f"funding symbol {symbol!r} is not in symbols")
        try:
            raw_s, raw_r = pair
        except (TypeError, ValueError):
            raise ValueError(f"funding of {symbol!r} must be a pair of arrays") from None
        s = np.asarray(raw_s)
        r = np.asarray(raw_r, dtype=np.float64)
        if s.ndim != 1 or r.ndim != 1 or s.size != r.size:
            raise ValueError(f"funding arrays of {symbol!r} differ in length")
        if s.size == 0:
            continue
        if s.dtype.kind not in "iu":
            raise ValueError(f"funding instants of {symbol!r} must be integers")
        s = s.astype(np.int64)
        if np.any(np.diff(s) < 0):
            raise ValueError(f"funding instants of {symbol!r} decrease")
        instants.append(s)
        coins.append(np.full(s.size, index[symbol], dtype=np.int64))
        rates.append(r)
    if not instants:
        return [], [], []
    all_s = np.concatenate(instants)
    all_i = np.concatenate(coins)
    all_r = np.concatenate(rates)
    order = np.lexsort((all_i, all_s))
    return all_s[order].tolist(), all_i[order].tolist(), all_r[order].tolist()


# 3. Bar returns (rule 6)


def _bar_returns(opens: np.ndarray, closes: np.ndarray, has: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return per bar, bars spanned, and the drift constant m per coin.

    A coin's bar return is its next available open over this open, minus one, spanning the bars up to that open. The
    coin's own last bar takes its own close in place of a next open and spans 1. Both are 0 where the coin has no bar.
    The drift constant m is the sum of the coin's bar returns over the bars they span (RULING 4b of build brief 41f), so
    a position without a bar counts in the divisor and the reduced returns of the coin, each less its span times m, sum
    to zero. For a coin with no missing bar every span is 1 and m is the mean of its bar returns.
    """
    n_bars, n_coins = opens.shape
    ret = np.zeros((n_bars, n_coins), dtype=np.float64)
    span = np.zeros((n_bars, n_coins), dtype=np.float64)
    m = np.zeros(n_coins, dtype=np.float64)
    for i in range(n_coins):
        idx = np.flatnonzero(has[:, i])
        if idx.size == 0:
            continue
        o = opens[idx, i]
        r = np.empty(idx.size, dtype=np.float64)
        k = np.ones(idx.size, dtype=np.float64)
        r[:-1] = o[1:] / o[:-1] - 1.0
        k[:-1] = np.diff(idx)
        r[-1] = closes[idx[-1], i] / o[-1] - 1.0
        ret[idx, i] = r
        span[idx, i] = k
        m[i] = math.fsum(r.tolist()) / math.fsum(k.tolist())
    return ret, span, m


# 4. The book


def run_book(
    open_ms: np.ndarray,
    opens: np.ndarray,
    closes: np.ndarray,
    readings: np.ndarray,
    symbols: Sequence[str],
    slippage_bps: Sequence[float],
    funding: Mapping[str, tuple[Sequence[int], Sequence[float]]],
    length_ms: int,
    fee_bps: float = FEE_BPS,
    band: float = BAND,
    min_ranked: int = MIN_RANKED,
) -> BookResult:
    """Run the book of DR1 over the grid and return its per-bar figures.

    At each bar index t, at the instant f = open_ms[t], in this order: the settlements up to f are charged on the
    contracts held before any fill at f, the decision of the bar t - 1 close is taken (only for t >= 1), the coins that
    owe a trade and have a bar at f trade to the target of the latest rebalance, and the bar's return is booked.
    """
    _check_min_ranked(min_ranked)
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
    rd = _as_matrix("readings", readings, shape)
    has = _check_prices(o, c)
    slip = _as_slippage(slippage_bps, n_coins)
    ev_s, ev_i, ev_rate = _events(funding, {name: i for i, name in enumerate(names)})
    n_ev = len(ev_s)

    sym_rank = _symbol_ranks(names)
    ret, span, m = _bar_returns(o, c, has)
    adjusted = ret - span * m

    q = np.zeros(n_coins, dtype=np.float64)
    latest = np.zeros(n_coins, dtype=np.float64)
    pending = np.zeros(n_coins, dtype=bool)
    last_close = np.full(n_coins, np.nan, dtype=np.float64)
    last_open = np.full(n_coins, np.nan, dtype=np.float64)

    gross = np.zeros(n_bars, dtype=np.float64)
    free = np.zeros(n_bars, dtype=np.float64)
    cost = np.zeros(n_bars, dtype=np.float64)
    traded = np.zeros(n_bars, dtype=np.float64)
    long_part = np.zeros(n_bars, dtype=np.float64)
    short_part = np.zeros(n_bars, dtype=np.float64)
    rebalanced = np.zeros(n_bars, dtype=bool)
    ranked = np.zeros(n_bars, dtype=np.int64)
    weights = np.zeros(shape, dtype=np.float64)
    charges: list[tuple[int, int, float]] = []

    first_ms = int(ms[0])
    ev = 0
    for t in range(n_bars):
        f = int(ms[t])
        bar = has[t]

        # a. Funding, on the contracts held before any fill at f.
        while ev < n_ev and ev_s[ev] <= f:
            s, i = ev_s[ev], ev_i[ev]
            if s >= first_ms and q[i] != 0.0:
                price = o[t, i] if (s == f and bar[i]) else last_open[i]
                charges.append((s, i, ev_rate[ev] * float(q[i]) * float(price)))
            ev += 1

        # b. Decision from the bar t - 1 that closes at f.
        if t >= 1:
            prev = has[t - 1]
            last_close[prev] = c[t - 1][prev]
            target, n_ranked = _targets_row(rd[t - 1], sym_rank, min_ranked)
            ranked[t] = n_ranked
            if target is not None:
                held = np.where(q != 0.0, q * last_close, 0.0)
                gap = float(np.max(np.abs(target - held)))
                unranked_held = bool(np.any((q != 0.0) & ~np.isfinite(rd[t - 1])))
                if gap > band or unranked_held:
                    rebalanced[t] = True
                    latest = target
                    pending[:] = True

        # c. Fills at f, only for coins with a bar at f.
        fill = pending & bar
        if fill.any():
            before = q[fill] * o[t][fill]
            moved = np.abs(latest[fill] - before)
            traded[t] = float(moved.sum())
            cost[t] = float((moved * (fee_bps + slip[fill]) / 1e4).sum())
            q[fill] = latest[fill] / o[t][fill]
            pending[fill] = False

        # d. The bar's return on the weights held at the open, after the fill.
        last_open[bar] = o[t][bar]
        w = np.where(bar, q * o[t], 0.0)
        weights[t] = w
        contribution = w * ret[t]
        gross[t] = float(contribution.sum())
        free[t] = float((w * adjusted[t]).sum())
        long_part[t] = float(contribution[w > 0.0].sum())
        short_part[t] = float(contribution[w < 0.0].sum())

    # Settlements strictly inside the last bar are charged on the contracts held over it.
    end_ms = int(ms[-1]) + int(length_ms)
    while ev < n_ev and ev_s[ev] < end_ms:
        s, i = ev_s[ev], ev_i[ev]
        if q[i] != 0.0:
            charges.append((s, i, ev_rate[ev] * float(q[i]) * float(last_open[i])))
        ev += 1

    return BookResult(
        gross=gross,
        free=free,
        cost=cost,
        traded=traded,
        long=long_part,
        short=short_part,
        rebalanced=rebalanced,
        ranked=ranked,
        weights=weights,
        funding=tuple(charges),
        m=m,
    )


# 5. The daily series


def _empty_daily() -> DailySeries:
    days = np.empty(0, dtype=np.int64)
    empty = np.empty(0, dtype=np.float64)
    return DailySeries(days=days, gross=empty, free=empty, cost=empty, funding=empty, net=empty, net_free=empty)


def daily_series(open_ms: np.ndarray, result: BookResult) -> DailySeries:
    """Fold the per-bar figures into one daily series.

    The first day is the UTC day of the first bar with any weight not 0, the last day is the UTC day of the last bar,
    and every day between is present. `gross`, `free` and `cost` of a bar are booked on the day of its open and a
    funding charge on the day of its settlement. A book that never holds anything gives empty arrays.
    """
    ms = np.asarray(open_ms)
    if ms.ndim != 1 or ms.dtype.kind not in "iu":
        raise ValueError("open_ms must be a one-dimensional integer array")
    ms = ms.astype(np.int64)
    n_bars = int(ms.size)
    for name in ("gross", "free", "cost"):
        if getattr(result, name).shape != (n_bars,):
            raise ValueError(f"result.{name} does not match open_ms")
    if result.weights.shape[0] != n_bars:
        raise ValueError("result.weights does not match open_ms")
    held = np.any(result.weights != 0.0, axis=1)
    if not held.any():
        return _empty_daily()

    first = int(ms[int(np.argmax(held))] // DAY_MS)
    last = int(ms[-1] // DAY_MS)
    n_days = last - first + 1
    day_of_bar = ms // DAY_MS - first
    keep = day_of_bar >= 0

    def fold(values: np.ndarray) -> np.ndarray:
        return np.bincount(day_of_bar[keep], weights=values[keep], minlength=n_days).astype(np.float64)

    gross = fold(result.gross)
    free = fold(result.free)
    cost = fold(result.cost)
    funding = np.zeros(n_days, dtype=np.float64)
    for settlement, _coin, charge in result.funding:
        day = settlement // DAY_MS - first
        if day < 0:
            continue
        if day >= n_days:
            # Cannot occur when the bar length divides a day. A silent drop would bias the funding, so it stops.
            raise ValueError("a funding charge lies on a day after the last bar's day")
        funding[day] += charge
    days = np.arange(first, last + 1, dtype=np.int64)
    return DailySeries(
        days=days,
        gross=gross,
        free=free,
        cost=cost,
        funding=funding,
        net=gross - cost - funding,
        net_free=free - cost - funding,
    )
