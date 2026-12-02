"""The book library of study X1: daily panels, signals, tranche books, the stale-score twin and the nulls.

SANDBOX, exploration, no claim. Everything here works on arrays and frames that the caller passes in: it reads no
file and no market data. All arrays are float64 of shape (T, N) unless stated: T consecutive UTC days, N coins in
ascending symbol order, `NaN` for "no value". Day d is the daily bar that opens at 00:00 UTC of day d, and its close
is known at the decision instant `days[d] + DAY_MS`.

The words of the study brief (`briefs/X1-cross-section.md`, draft 5) and of build briefs 21 and 23 govern. Nothing
here tunes a formula: where the brief gives a sentence, the code follows it.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

from r4.costs import COIN_SLIPPAGE_BPS, coin_slippage_bps
from r4.stats import long_run_variance_factor, p_value, stationary_bootstrap_indices
from sandbox import costs
from sandbox.measures import HOUR_MS
from sandbox.series import as_ms

DAY_MS = 86_400_000
BETA_DAYS = 60
MIN_CANDIDATES = 10
LAM_LAGS = 10
MIN_STAT_DAYS = 30
SIGN_BLOCK_DAYS = 5
SIGNALS = ("ret", "res", "high", "placebo")
DIRECTIONS = ("mom", "rev")
WEIGHTS = ("q5", "rk", "ew")

__all__ = [
    "BETA_DAYS",
    "DAY_MS",
    "MIN_CANDIDATES",
    "Book",
    "Cell",
    "Panel",
    "Series",
    "bootstrap_indices",
    "bootstrap_indices_fast",
    "bootstrap_p",
    "build_series",
    "cell_id",
    "cell_rng",
    "cost_of_side",
    "daily_returns",
    "decision_ranks",
    "funding_arrays",
    "has_bar",
    "lagged",
    "mirror",
    "panel_from_frames",
    "residual_returns",
    "restrict",
    "run_book",
    "sign_blocks",
    "sign_flip_p",
    "signal",
    "stale_lags",
    "t_stat",
    "t_stat_rows",
    "target_weights",
    "twin_books",
    "zero_cost",
    "zero_funding",
]


# 1. Panel


@dataclass(frozen=True, eq=False)
class Panel:
    """Daily bars of N coins over T consecutive days. A day without a bar holds NaN in all six fields."""

    days: np.ndarray
    symbols: tuple[str, ...]
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    quote_volume: np.ndarray

    def __post_init__(self) -> None:
        days = self.days
        if not isinstance(days, np.ndarray) or days.ndim != 1 or days.dtype != np.int64 or len(days) == 0:
            raise ValueError("days must be a non-empty 1-D int64 array")
        if (days % DAY_MS != 0).any() or (np.diff(days) != DAY_MS).any():
            raise ValueError("days must be consecutive whole days")
        if not isinstance(self.symbols, tuple) or not all(isinstance(s, str) and s for s in self.symbols):
            raise ValueError("symbols must be a tuple of non-empty strings")
        if len(self.symbols) == 0 or any(a >= b for a, b in zip(self.symbols, self.symbols[1:], strict=False)):
            raise ValueError("symbols must be non-empty, ascending and unique")
        shape = (len(days), len(self.symbols))
        for name in ("open", "high", "low", "close", "volume", "quote_volume"):
            arr = getattr(self, name)
            if not isinstance(arr, np.ndarray) or arr.dtype != np.float64 or arr.shape != shape:
                raise ValueError(f"{name} must be a float64 array of shape {shape}")


def panel_from_frames(bars: Mapping[str, pd.DataFrame]) -> Panel:
    """Build a panel from one daily frame per symbol.

    Columns: `openTime`, `open`, `high`, `low`, `close`, `volume`, `quoteVolume`.

    The day grid runs from the earliest to the latest `openTime` over all symbols. A bar with zero volume and
    open = high = low = close is missing: all six fields NaN.
    """
    if len(bars) == 0:
        raise ValueError("bars is empty")
    symbols = tuple(sorted(bars))
    needed = ("openTime", "open", "high", "low", "close", "volume", "quoteVolume")
    parsed: list[tuple[np.ndarray, np.ndarray]] = []
    for symbol in symbols:
        frame = bars[symbol]
        absent = [c for c in needed if c not in frame.columns]
        if absent:
            raise ValueError(f"{symbol}: missing columns {absent}")
        times = as_ms(frame["openTime"], f"{symbol} openTime")
        if (times % DAY_MS != 0).any():
            raise ValueError(f"{symbol}: openTime must be whole days")
        if len(np.unique(times)) != len(times):
            raise ValueError(f"{symbol}: duplicate day")
        fields = (
            np.column_stack([np.asarray(frame[c], dtype=np.float64) for c in needed[1:]])
            if len(times)
            else (np.empty((0, 6), dtype=np.float64))
        )
        o, h, lo, c, v = fields[:, 0], fields[:, 1], fields[:, 2], fields[:, 3], fields[:, 4]
        flat_empty = (v == 0.0) & (o == h) & (h == lo) & (lo == c)
        kept = ~flat_empty
        prices = fields[kept][:, :4]
        if not np.isfinite(prices).all() or (prices <= 0.0).any():
            raise ValueError(f"{symbol}: a kept bar has a non-positive or non-finite price")
        volumes = fields[kept][:, 4:]
        if not np.isfinite(volumes).all() or (volumes < 0.0).any():
            raise ValueError(f"{symbol}: a kept bar has a negative or non-finite volume")
        fields = fields.copy()
        fields[flat_empty] = np.nan
        parsed.append((times, fields))
    all_times = np.concatenate([t for t, _ in parsed])
    if len(all_times) == 0:
        raise ValueError("bars holds no rows")
    first, last = int(all_times.min()), int(all_times.max())
    n_days = (last - first) // DAY_MS + 1
    grid = np.full((6, n_days, len(symbols)), np.nan, dtype=np.float64)
    for j, (times, fields) in enumerate(parsed):
        idx = (times - first) // DAY_MS
        for q in range(6):
            grid[q, idx, j] = fields[:, q]
    return Panel(
        days=first + np.arange(n_days, dtype=np.int64) * DAY_MS,
        symbols=symbols,
        open=grid[0],
        high=grid[1],
        low=grid[2],
        close=grid[3],
        volume=grid[4],
        quote_volume=grid[5],
    )


def has_bar(panel: Panel) -> np.ndarray:
    """True where the coin has a bar on the day."""
    return np.isfinite(panel.open)


# 2. Daily returns


def daily_returns(panel: Panel) -> tuple[np.ndarray, np.ndarray]:
    """Return (R, last_bar).

    R(d) is open to open, O(d + 1) / O(d) - 1, where the coin has a bar on d and on d + 1. Where it has a bar on d
    and none on d + 1 (the last day of the panel included) R(d) = C(d) / O(d) - 1 and `last_bar` is true. NaN
    where there is no bar on d.
    """
    bar = has_bar(panel)
    nxt = np.zeros_like(bar)
    nxt[:-1] = bar[1:]
    o = panel.open
    over = np.full(o.shape, np.nan)
    over[:-1] = o[1:]
    with np.errstate(invalid="ignore", divide="ignore"):
        open_to_open = over / o - 1.0
        close_to_open = panel.close / o - 1.0
    r = np.where(bar & nxt, open_to_open, np.where(bar, close_to_open, np.nan))
    return r, bar & ~nxt


# 3. Ranks, universe and cost of a side


def decision_ranks(panel: Panel) -> np.ndarray:
    """`rank[t, i]`: the coin's volume rank read at the decision of day t, the instant `days[t] + DAY_MS`."""
    t_idx, c_idx = np.nonzero(has_bar(panel))
    names = np.array(panel.symbols, dtype=object)
    frame = pd.DataFrame(
        {
            "symbol": names[c_idx].tolist(),
            "openTime": panel.days[t_idx],
            "volume": panel.volume[t_idx, c_idx],
            "quoteVolume": panel.quote_volume[t_idx, c_idx],
        }
    )
    ranks = costs.monthly_volume_ranks(frame)
    out = np.full(panel.open.shape, np.nan, dtype=np.float64)
    decisions = panel.days + DAY_MS
    for j, symbol in enumerate(panel.symbols):
        out[:, j] = costs.rank_at(ranks, symbol, decisions)
    return out


def cost_of_side(panel: Panel, rank: np.ndarray, *, fee: float = 0.0005, tail_bps: float = 50.0) -> np.ndarray:
    """`cost[t, i]` = fee + slippage / 10,000 at the rank read at the decision of day t.

    The slippage is the tier of the rank (an unranked coin pays the tail). For a coin of `COIN_SLIPPAGE_BPS` it is
    the larger of that tier and `coin_slippage_bps`.
    """
    if rank.shape != panel.open.shape:
        raise ValueError("rank must have the shape of the panel")
    if not math.isfinite(fee) or fee < 0.0:
        raise ValueError("fee must be finite and non-negative")
    uniq, inverse = np.unique(rank, return_inverse=True)
    slip_u = np.array([costs.tier_slippage_bps(float(u), tail_bps=tail_bps) for u in uniq], dtype=np.float64)
    slip = slip_u[inverse.reshape(rank.shape)]
    for j, symbol in enumerate(panel.symbols):
        if symbol in COIN_SLIPPAGE_BPS:
            slip[:, j] = np.maximum(slip[:, j], coin_slippage_bps(symbol))
    return fee + slip / 10_000.0


def zero_cost(panel: Panel) -> np.ndarray:
    """A cost array of zeros (the calibration charges nothing)."""
    return np.zeros(panel.open.shape, dtype=np.float64)


# 4. Signals


def _window_counts(flag: np.ndarray) -> np.ndarray:
    """Cumulative counts with a leading zero row: counts[t + 1] - counts[a] = flag rows a..t summed."""
    out = np.zeros((flag.shape[0] + 1, *flag.shape[1:]), dtype=np.int64)
    np.cumsum(flag, axis=0, out=out[1:])
    return out


def _window_sums(values: np.ndarray) -> np.ndarray:
    out = np.zeros((values.shape[0] + 1, *values.shape[1:]), dtype=np.float64)
    np.cumsum(values, axis=0, out=out[1:])
    return out


def _rolling_max(a: np.ndarray, length: int) -> np.ndarray:
    """out[s] = max(a[s : s + length]) for s in 0 .. T - length, by doubling windows."""
    t_len = a.shape[0]
    cur = a
    size = 1
    while size * 2 <= length:
        cur = np.maximum(cur[:-size], cur[size:])
        size *= 2
    if size == length:
        return cur
    count = t_len - length + 1
    return np.maximum(cur[:count], cur[length - size : length - size + count])


def residual_returns(panel: Panel, *, btc: str = "BTCUSDT") -> np.ndarray:
    """e(j, i) = r_i(j) - beta_i(j) times r_btc(j), with beta_i(j) the least-squares slope (with intercept) of the
    coin's daily log return on BTC's over the 60 days j - 60 to j - 1.

    NaN where a bar is missing on j - 60 .. j for the coin or for BTC, where BTC's r is constant over the beta
    window (zero variance, no beta), for days before the 60th, and for BTC's own column.
    """
    if btc not in panel.symbols:
        raise ValueError(f"the panel has no {btc} column")
    b = panel.symbols.index(btc)
    with np.errstate(invalid="ignore", divide="ignore"):
        lr = np.log(panel.close / panel.open)
    t_len, n = lr.shape
    e = np.full((t_len, n), np.nan, dtype=np.float64)
    if t_len > BETA_DAYS:
        x = np.ascontiguousarray(lr[:, b])
        xw = sliding_window_view(x, BETA_DAYS)[: t_len - BETA_DAYS]
        xc = xw - xw.mean(axis=1, keepdims=True)
        sxx = np.einsum("wk,wk->w", xc, xc)
        flat = xw.max(axis=1) == xw.min(axis=1)
        yw = sliding_window_view(lr, BETA_DAYS, axis=0)[: t_len - BETA_DAYS]
        sxy = np.einsum("wk,wnk->wn", xc, yw)
        with np.errstate(invalid="ignore", divide="ignore"):
            beta = sxy / np.where(flat, np.nan, sxx)[:, None]
            e[BETA_DAYS:] = lr[BETA_DAYS:] - beta * x[BETA_DAYS:, None]
    e[:, b] = np.nan
    return e


def signal(
    panel: Panel,
    kind: str,
    L: int,
    S: int,
    *,
    btc: str = "BTCUSDT",
    residuals: np.ndarray | None = None,
) -> np.ndarray:
    """`score[t, i]` known at the close of day t, NaN where the coin has no signal.

    The window of day t is the L days t - S - L + 1 to t - S, and r(j) = ln(C(j) / O(j)).
    `ret` is the sum of r over the window. `res` is the sum of r_i(j) - beta_i(j) r_btc(j). `high` is
    ln(C(t - S) / the highest high of the window). The coin needs a bar on each of the L + S days up to t (for
    `res` L + S + 60 days, BTC too). `residuals` may hold a prior `residual_returns(panel, btc=btc)` result, which
    a caller computing many `res` signals on one panel can reuse.
    """
    if kind not in ("ret", "res", "high"):
        raise ValueError(f"kind must be ret, res or high, got {kind!r}")
    if not isinstance(L, (int, np.integer)) or isinstance(L, bool) or L < 1:
        raise ValueError("L must be an integer >= 1")
    if not isinstance(S, (int, np.integer)) or isinstance(S, bool) or S < 0:
        raise ValueError("S must be an integer >= 0")
    L, S = int(L), int(S)
    t_len, n = panel.open.shape
    bar = has_bar(panel)
    score = np.full((t_len, n), np.nan, dtype=np.float64)
    need = L + S + (BETA_DAYS if kind == "res" else 0)
    if t_len < need:
        if kind == "res" and btc not in panel.symbols:
            raise ValueError(f"the panel has no {btc} column")
        return score
    t0 = need - 1
    rows = np.arange(t0, t_len)
    counts = _window_counts(bar)
    covered = (counts[rows + 1] - counts[rows + 1 - need]) == need
    w_lo = rows - S - L + 1
    w_hi = rows - S
    if kind == "ret":
        with np.errstate(invalid="ignore", divide="ignore"):
            lr = np.log(panel.close / panel.open)
        sums = _window_sums(np.where(bar, lr, 0.0))
        value = sums[w_hi + 1] - sums[w_lo]
        ok = covered
    elif kind == "high":
        top = _rolling_max(np.where(bar, panel.high, -np.inf), L)
        with np.errstate(invalid="ignore", divide="ignore"):
            value = np.log(panel.close[w_hi] / top[w_lo])
        ok = covered
    else:
        if btc not in panel.symbols:
            raise ValueError(f"the panel has no {btc} column")
        b = panel.symbols.index(btc)
        e = residual_returns(panel, btc=btc) if residuals is None else residuals
        if e.shape != panel.open.shape:
            raise ValueError("residuals must have the shape of the panel")
        finite = np.isfinite(e)
        e_counts = _window_counts(finite)
        e_sums = _window_sums(np.where(finite, e, 0.0))
        value = e_sums[w_hi + 1] - e_sums[w_lo]
        full_e = (e_counts[w_hi + 1] - e_counts[w_lo]) == L
        ok = covered & full_e & covered[:, [b]]
        ok[:, b] = False
    score[t0:] = np.where(ok, value, np.nan)
    return score


# 5. The book


@dataclass(frozen=True)
class Cell:
    """One cell of the grid. `signal` is `ret`, `res`, `high` or `placebo`."""

    signal: str
    L: int
    S: int
    direction: str
    H: int
    U: int
    weights: str
    delay: int

    def __post_init__(self) -> None:
        if self.signal not in SIGNALS:
            raise ValueError(f"signal must be one of {SIGNALS}")
        if self.direction not in DIRECTIONS:
            raise ValueError(f"direction must be one of {DIRECTIONS}")
        if self.weights not in WEIGHTS:
            raise ValueError(f"weights must be one of {WEIGHTS}")
        if self.delay not in (0, 1):
            raise ValueError("delay must be 0 or 1")
        for name in ("L", "H", "U"):
            if not isinstance(getattr(self, name), int) or getattr(self, name) < 1:
                raise ValueError(f"{name} must be an integer >= 1")
        if not isinstance(self.S, int) or self.S < 0:
            raise ValueError("S must be an integer >= 0")


def cell_id(cell: Cell) -> str:
    """`x1-<signal>-L<L>-S<S>-<direction>-H<H>-U<U>-<weights>-d<delay>`."""
    return f"x1-{cell.signal}-L{cell.L}-S{cell.S}-{cell.direction}-H{cell.H}-U{cell.U}-{cell.weights}-d{cell.delay}"


@dataclass(frozen=True, eq=False)
class Book:
    """The daily figures of a book of H tranches, each with capital 1, as the mean over the tranches.

    `gross`, `cost`, `funding`, `exits` have shape (T,). `W` (the book weight) and `traded` have shape (T, N).
    `exits` counts missing-bar exits summed over the tranches. `first_invested` is the index of the first day on
    which any tranche holds a non-zero weight, or None.
    """

    gross: np.ndarray
    cost: np.ndarray
    funding: np.ndarray
    W: np.ndarray
    traded: np.ndarray
    exits: np.ndarray
    first_invested: int | None


def mirror(book: Book) -> Book:
    """The `rev` book of the same cell: gross, funding and W change sign, cost, traded and exits stay."""
    return Book(
        gross=-book.gross,
        cost=book.cost,
        funding=-book.funding,
        W=-book.W,
        traded=book.traded,
        exits=book.exits,
        first_invested=book.first_invested,
    )


def stale_lags(cell: Cell) -> tuple[int, ...]:
    """The stale lags of point 9 of the study brief, in days.

    k = L + S + H + delay + 1, plus 60 when the signal is `res`. The lags are `(k,)` when L is more than 30, and
    `(k, k + (L + S), k + 2 (L + S))` when L is at most 30.
    """
    k = cell.L + cell.S + cell.H + cell.delay + 1 + (BETA_DAYS if cell.signal == "res" else 0)
    if cell.L > 30:
        return (k,)
    step = cell.L + cell.S
    return (k, k + step, k + 2 * step)


def lagged(score: np.ndarray, lag: int) -> np.ndarray:
    """Row t holds row t - `lag` of `score`. The first `lag` rows are NaN."""
    if not isinstance(score, np.ndarray) or score.ndim != 2:
        raise ValueError("score must be a 2-D array")
    if isinstance(lag, bool) or not isinstance(lag, (int, np.integer)) or lag < 1:
        raise ValueError("lag must be an integer >= 1")
    lag = int(lag)
    out = np.full(score.shape, np.nan, dtype=np.float64)
    if lag < score.shape[0]:
        out[lag:] = score[:-lag]
    return out


def restrict(score: np.ndarray, lags: Sequence[int]) -> np.ndarray:
    """`score` with NaN wherever the fresh score or any lagged score is not finite (a coin is a candidate on day t
    only where this is finite)."""
    ok = np.isfinite(score)
    for lag in lags:
        ok &= np.isfinite(lagged(score, lag))
    return np.where(ok, score, np.nan)


def target_weights(
    score: np.ndarray,
    rank: np.ndarray,
    has_bar_day: np.ndarray,
    *,
    U: int,
    weights: str,
    min_candidates: int = MIN_CANDIDATES,
) -> np.ndarray:
    """Target weights of a decision made at the close of each day (shape (T, N)), before the fill-day bar check.

    Candidates are the coins with `rank <= U` and a finite score (for `ew`: with a bar on the day, score ignored).
    Candidates are ordered by score descending, ties by column (symbol) ascending. `q5`: k = ceil(n / 5), the first
    k get + 0.5 / k and the last k get - 0.5 / k. `rk`: raw weight (n + 1) / 2 - position, scaled to an absolute
    sum of 1. `ew`: 1 / n each. A row with fewer than `min_candidates` candidates is empty (`ew` needs one).
    """
    if weights not in WEIGHTS:
        raise ValueError(f"weights must be one of {WEIGHTS}")
    if min_candidates < 2:
        raise ValueError("min_candidates must be >= 2")
    t_len, n_coins = score.shape
    in_universe = rank <= U
    if weights == "ew":
        cand = in_universe & has_bar_day
        n = cand.sum(axis=1)
        return cand / np.maximum(n, 1)[:, None]
    cand = in_universe & np.isfinite(score)
    n = cand.sum(axis=1)
    order = np.argsort(np.where(cand, -score, np.inf), axis=1, kind="stable")
    pos = np.empty_like(order)
    np.put_along_axis(pos, order, np.arange(n_coins)[None, :], axis=1)
    enough = (n >= min_candidates)[:, None]
    if weights == "q5":
        k = np.maximum((n + 4) // 5, 1)[:, None]
        long = cand & (pos < k)
        short = cand & (pos >= n[:, None] - k)
        return np.where(enough, (long.astype(np.float64) - short) * (0.5 / k), 0.0)
    raw = np.where(cand, (n[:, None] + 1) / 2.0 - (pos + 1), 0.0)
    total = np.abs(raw).sum(axis=1, keepdims=True)
    return np.where(enough, raw / np.where(total > 0.0, total, 1.0), 0.0)


def _check_matrix(name: str, arr: np.ndarray, shape: tuple[int, int], *, finite: bool = False) -> None:
    if not isinstance(arr, np.ndarray) or arr.shape != shape:
        raise ValueError(f"{name} must be an array of shape {shape}")
    if finite and not np.isfinite(arr).all():
        raise ValueError(f"{name} must be finite")


def run_book(
    panel: Panel,
    R: np.ndarray,
    last_bar: np.ndarray,
    score: np.ndarray,
    rank: np.ndarray,
    cost: np.ndarray,
    rate_open: np.ndarray,
    rate_intraday: np.ndarray,
    *,
    H: int,
    U: int,
    weights: str,
    delay: int,
) -> Book:
    """Run the `mom` book of H tranches, each rebuilt every H days on capital 1, and return the mean over tranches.

    Tranche k decides at the close of every day t whose day number mod H is k and fills at the open of day
    t + 1 + delay. Between rebuilds a coin keeps its units (w(d + 1) = w(d) (1 + R(d)), never renormalised). A coin
    with `last_bar` leaves at that close (exit cost on its notional, counted) and stays out until the tranche's
    next rebuild. Funding: `rate_open[d]` on the notional arriving at the open of d before the trade,
    `rate_intraday[d]` on the weight held after it.
    """
    shape = panel.open.shape
    t_len, n_coins = shape
    for name, arr in (("R", R), ("score", score), ("rank", rank)):
        _check_matrix(name, arr, shape)
    _check_matrix("last_bar", last_bar, shape)
    for name, arr in (("cost", cost), ("rate_open", rate_open), ("rate_intraday", rate_intraday)):
        _check_matrix(name, arr, shape, finite=True)
    if isinstance(H, bool) or not isinstance(H, (int, np.integer)) or H < 1:
        raise ValueError("H must be an integer >= 1")
    if isinstance(U, bool) or not isinstance(U, (int, np.integer)) or U < 1:
        raise ValueError("U must be an integer >= 1")
    if weights not in WEIGHTS:
        raise ValueError(f"weights must be one of {WEIGHTS}")
    if delay not in (0, 1):
        raise ValueError("delay must be 0 or 1")
    H, U, delay = int(H), int(U), int(delay)

    bar = has_bar(panel)
    target = target_weights(score, rank, bar, U=U, weights=weights)
    day_number = panel.days // DAY_MS
    r_fill = np.where(np.isfinite(R), R, 0.0)
    growth = 1.0 + r_fill

    gross = np.zeros(t_len)
    cost_day = np.zeros(t_len)
    funding = np.zeros(t_len)
    book_w = np.zeros(shape)
    traded = np.zeros(shape)
    exits = np.zeros(t_len, dtype=np.int64)
    first_invested: int | None = None
    # Per tranche: (notional arriving at the next fill after the missing-bar rule, notional before it).
    carried: dict[int, tuple[np.ndarray, np.ndarray]] = {}

    for t in range(t_len - 1 - delay):
        f = t + 1 + delay
        k = int(day_number[t] % H)
        e = min(f + H - 1, t_len - 1)
        m = e - f + 1
        arriving, before_exit = carried.pop(k, (None, None))
        goal = np.where(bar[f], target[t], 0.0)
        trade = np.abs(goal) if arriving is None else np.abs(goal - arriving)
        traded[f] += trade
        cost_day[f] += float(trade @ cost[t])
        if not goal.any():
            if before_exit is not None:
                funding[f] += float(rate_open[f] @ before_exit)
            continue
        if first_invested is None:
            first_invested = f
        steps = np.empty((m, n_coins))
        steps[0] = goal
        if m > 1:
            steps[1:] = growth[f:e]
        w = np.cumprod(steps, axis=0)
        left = last_bar[f : e + 1]
        if m > 1:
            w[1:][np.logical_or.accumulate(left[:-1], axis=0)] = 0.0
        gross[f : e + 1] += (w * r_fill[f : e + 1]).sum(axis=1)
        book_w[f : e + 1] += w
        end_notional = w * growth[f : e + 1]
        exiting = (w != 0.0) & left
        if e == t_len - 1:
            exiting[-1] = False
        if exiting.any():
            leaving = np.where(exiting, np.abs(end_notional), 0.0)
            cost_day[f : e + 1] += (leaving * cost[f - 1 : e]).sum(axis=1)
            traded[f : e + 1] += leaving
            exits[f : e + 1] += exiting.sum(axis=1)
        arrive_before_trade = np.empty((m, n_coins))
        arrive_before_trade[0] = 0.0 if before_exit is None else before_exit
        if m > 1:
            arrive_before_trade[1:] = end_notional[:-1]
        funding[f : e + 1] += (rate_open[f : e + 1] * arrive_before_trade).sum(axis=1) + (
            rate_intraday[f : e + 1] * w
        ).sum(axis=1)
        if e < t_len - 1:
            carried[k] = (np.where(left[-1], 0.0, end_notional[-1]), end_notional[-1])

    scale = 1.0 / H
    return Book(
        gross=gross * scale,
        cost=cost_day * scale,
        funding=funding * scale,
        W=book_w * scale,
        traded=traded * scale,
        exits=exits,
        first_invested=first_invested,
    )


def twin_books(
    panel: Panel,
    R: np.ndarray,
    last_bar: np.ndarray,
    score: np.ndarray,
    rank: np.ndarray,
    cost: np.ndarray,
    rate_open: np.ndarray,
    rate_intraday: np.ndarray,
    *,
    cell: Cell,
) -> tuple[Book, tuple[Book, ...]]:
    """The cell's book and its stale-score twin books (point 9 of the study brief).

    `score` is the `mom` direction score of the cell's signal. The cell book is `run_book` on `restrict(score,
    lags)`. Twin book j is `run_book` on the score of `lags[j]` days earlier, kept only where the cell's restricted
    score is finite (the same candidates), with the cell's H, U, weights and delay, a cost of zero and the same
    funding rates (charged on its own holdings). For a `rev` cell the cell book and every twin book are the mirrors
    of the `mom` ones.
    """
    if cell.weights == "ew":
        raise ValueError("an equal-weight control has no twin")
    lags = stale_lags(cell)
    fresh = restrict(score, lags)
    candidates = np.isfinite(fresh)
    common = {"H": cell.H, "U": cell.U, "weights": cell.weights, "delay": cell.delay}
    cell_book = run_book(panel, R, last_bar, fresh, rank, cost, rate_open, rate_intraday, **common)
    free = zero_cost(panel)
    twins = tuple(
        run_book(
            panel,
            R,
            last_bar,
            np.where(candidates, lagged(score, lag), np.nan),
            rank,
            free,
            rate_open,
            rate_intraday,
            **common,
        )
        for lag in lags
    )
    if cell.direction == "rev":
        return mirror(cell_book), tuple(mirror(b) for b in twins)
    return cell_book, twins


def zero_funding(panel: Panel) -> tuple[np.ndarray, np.ndarray]:
    """Two arrays of zeros for `rate_open` and `rate_intraday`."""
    return np.zeros(panel.open.shape), np.zeros(panel.open.shape)


def funding_arrays(panel: Panel, funding: Mapping[str, pd.DataFrame]) -> tuple[np.ndarray, np.ndarray]:
    """Return (rate_open, rate_intraday) from one frame per symbol with `time` (ms) and `rate`.

    Times are rounded to the hour as `measures.trade_funding` rounds them. A settlement at exactly 00:00 UTC of
    day d goes into `rate_open[d]`, any other settlement of day d into `rate_intraday[d]`, summed per coin. A
    settlement outside the panel's days is ignored, the one at 00:00 of the day after the last day included.
    A symbol without a frame (or not in the panel) adds nothing.
    """
    t_len, _ = panel.open.shape
    rate_open, rate_intraday = zero_funding(panel)
    for j, symbol in enumerate(panel.symbols):
        frame = funding.get(symbol)
        if frame is None or len(frame) == 0:
            continue
        times = as_ms(frame["time"], f"{symbol} time")
        rates = np.asarray(frame["rate"], dtype=np.float64)
        if not np.isfinite(rates).all():
            raise ValueError(f"{symbol}: funding rate must be finite")
        rounded = (times + HOUR_MS // 2) // HOUR_MS * HOUR_MS
        rel = rounded - int(panel.days[0])
        day = rel // DAY_MS
        inside = (day >= 0) & (day < t_len)
        at_open = rel % DAY_MS == 0
        pick = inside & at_open
        if pick.any():
            rate_open[:, j] += np.bincount(day[pick], weights=rates[pick], minlength=t_len)
        pick = inside & ~at_open
        if pick.any():
            rate_intraday[:, j] += np.bincount(day[pick], weights=rates[pick], minlength=t_len)
    return rate_open, rate_intraday


# 6. Series and the tested series


@dataclass(frozen=True, eq=False)
class Series:
    """A cell's daily series from day `start` to the last day of the panel, in simple returns on capital 1.

    `gross`, `cost`, `funding`, `net_ex_funding` and `net` are the cell's own (a long pays a positive funding rate,
    `net` is gross less cost less funding). The tested fields are the stale-score twin of point 9 of the study
    brief: `tested_gross` is the cell's gross less the mean over the twin books of their gross, `tested_funding` the
    cell's funding less the mean of their funding, `tested_net` is `tested_gross` less `tested_funding` less the
    cell's cost. With no twin book (the controls) the three tested fields are None. `held_per_day` counts the coins
    with a non-zero weight in the cell's book.
    """

    start: int
    gross: np.ndarray
    cost: np.ndarray
    funding: np.ndarray
    net_ex_funding: np.ndarray
    net: np.ndarray
    tested_gross: np.ndarray | None
    tested_funding: np.ndarray | None
    tested_net: np.ndarray | None
    held_per_day: np.ndarray

    @property
    def held_coin_days(self) -> int:
        return int(self.held_per_day.sum())


def build_series(
    cell_book: Book,
    twin_books: Sequence[Book],
    *,
    judge_from: int = 0,
    start: int | None = None,
) -> Series:
    """The series of a cell and its twin books.

    It starts on the latest `first_invested` of the cell and of every twin book, and not before `judge_from`, or on
    `start` when given. If the cell or any twin book never invests, the series is empty unless `start` is given.
    With an empty tuple of twin books the tested fields are None.
    """
    twins = tuple(twin_books)
    t_len = cell_book.gross.shape[0]
    for other in twins:
        if other.gross.shape != cell_book.gross.shape or other.W.shape != cell_book.W.shape:
            raise ValueError("a twin book must have the shape of the cell book")
    if judge_from < 0:
        raise ValueError("judge_from must be non-negative")
    if start is None:
        firsts = [cell_book.first_invested, *(other.first_invested for other in twins)]
        if any(f is None for f in firsts):
            begin = t_len
        else:
            begin = min(max(max(f for f in firsts if f is not None), judge_from), t_len)
    else:
        if not 0 <= start <= t_len:
            raise ValueError("start must lie between 0 and the number of days")
        begin = start
    gross = cell_book.gross[begin:]
    cost = cell_book.cost[begin:]
    funding = cell_book.funding[begin:]
    tested_gross: np.ndarray | None = None
    tested_funding: np.ndarray | None = None
    tested_net: np.ndarray | None = None
    if twins:
        tested_gross = np.mean([gross - other.gross[begin:] for other in twins], axis=0)
        tested_funding = np.mean([funding - other.funding[begin:] for other in twins], axis=0)
        tested_net = tested_gross - tested_funding - cost
    return Series(
        start=begin,
        gross=gross,
        cost=cost,
        funding=funding,
        net_ex_funding=gross - cost,
        net=gross - cost - funding,
        tested_gross=tested_gross,
        tested_funding=tested_funding,
        tested_net=tested_net,
        held_per_day=(cell_book.W[begin:] != 0.0).sum(axis=1).astype(np.int64),
    )


# 7. Statistic and nulls


def t_stat(x: np.ndarray) -> float:
    """mean(x) / sqrt(lam var(x, ddof 1) / T), lam from `long_run_variance_factor` at 10 lags.

    NaN when T < 30, when x is constant (zero variance) or when x holds a non-finite value.
    """
    arr = np.asarray(x, dtype=np.float64)
    t_len = len(arr)
    if t_len < MIN_STAT_DAYS or not np.isfinite(arr).all() or arr.max() == arr.min():
        return math.nan
    lam = long_run_variance_factor(arr, lags=LAM_LAGS)
    var = float(np.var(arr, ddof=1))
    return float(np.mean(arr) / math.sqrt(lam * var / t_len))


def t_stat_rows(X: np.ndarray) -> np.ndarray:
    """`t_stat` of every row of a (B, T) matrix, vectorised the same way `long_run_variance_factor` is defined."""
    arr = np.asarray(X, dtype=np.float64)
    if arr.ndim != 2:
        raise ValueError("X must be 2-D")
    rows, t_len = arr.shape
    out = np.full(rows, np.nan)
    if t_len < MIN_STAT_DAYS or rows == 0:
        return out
    usable = np.isfinite(arr).all(axis=1) & (arr.max(axis=1) != arr.min(axis=1))
    if not usable.any():
        return out
    sub = arr[usable]
    mean = sub.mean(axis=1)
    dev = sub - mean[:, None]
    c0 = np.einsum("bt,bt->b", dev, dev)
    total = np.zeros(len(sub))
    for lag in range(1, min(LAM_LAGS, t_len - 1) + 1):
        total += (1.0 - lag / (LAM_LAGS + 1)) * np.einsum("bt,bt->b", dev[:, lag:], dev[:, :-lag]) / c0
    lam = np.maximum(1.0, 1.0 + 2.0 * total)
    var = c0 / (t_len - 1)
    out[usable] = mean / np.sqrt(lam * var / t_len)
    return out


def bootstrap_indices(T: int, n_resamples: int, rng: np.random.Generator, *, mean_block: float = 5.0) -> np.ndarray:
    """(B, T) int64 resample indices, each row from `r4.stats.stationary_bootstrap_indices`, in order, one generator."""
    out = np.empty((n_resamples, T), dtype=np.int64)
    for b in range(n_resamples):
        out[b] = stationary_bootstrap_indices(T, mean_block, rng)
    return out


def bootstrap_indices_fast(
    T: int, n_resamples: int, rng: np.random.Generator, *, mean_block: float = 5.0
) -> np.ndarray:
    """A vectorised stationary bootstrap with the same law as `bootstrap_indices` and a different stream.

    For the calibration of brief 22 only. The study itself uses `bootstrap_indices`.
    """
    if mean_block <= 0.0:
        raise ValueError("mean_block must be positive")
    fresh = rng.random((n_resamples, T)) >= 1.0 - 1.0 / mean_block
    fresh[:, 0] = True
    starts = rng.integers(0, T, size=(n_resamples, T))
    pos = np.arange(T)[None, :]
    last = np.maximum.accumulate(np.where(fresh, pos, 0), axis=1)
    base = np.take_along_axis(starts, last, axis=1)
    return ((base + pos - last) % T).astype(np.int64)


def _p_with_nan_as_high(observed: float, null: np.ndarray) -> float:
    return p_value(observed, np.where(np.isnan(null), np.inf, null))


def bootstrap_p(x: np.ndarray, indices: np.ndarray) -> tuple[float, float]:
    """The null `studentized-block-bootstrap`: resample x minus its mean by each row of `indices`.

    Returns (p, t_obs). A resample whose statistic is NaN counts as at or above the observed statistic. If the
    observed statistic is NaN, p is NaN.
    """
    arr = np.asarray(x, dtype=np.float64)
    if indices.ndim != 2 or indices.shape[1] != len(arr):
        raise ValueError("indices must have shape (B, len(x))")
    t_obs = t_stat(arr)
    if math.isnan(t_obs):
        return math.nan, math.nan
    null = t_stat_rows((arr - arr.mean())[indices])
    return _p_with_nan_as_high(t_obs, null), t_obs


def sign_blocks(days: np.ndarray) -> np.ndarray:
    """Block index per day: the integer part of day number / 5 (calendar aligned, shared by every cell)."""
    return (np.asarray(days, dtype=np.int64) // DAY_MS) // SIGN_BLOCK_DAYS


def sign_flip_p(
    tested_gross: np.ndarray,
    cost: np.ndarray,
    tested_funding: np.ndarray,
    blocks: np.ndarray,
    signs: np.ndarray,
) -> tuple[float, float]:
    """The null `book-sign-flip`: the sign of the tested gross is drawn per block of 5 days.

    `signs` is (B, n_blocks_total) of +1 and -1, indexed by the block value of `blocks` (one entry per day of the
    series). Each draw's series is s times g - cost - funding, g being the tested gross and funding the tested
    funding. Returns (p, t_obs) against t_stat(g - cost - funding).
    """
    g = np.asarray(tested_gross, dtype=np.float64)
    if not (len(g) == len(cost) == len(tested_funding) == len(blocks)):
        raise ValueError("series and blocks must have the same length")
    if signs.ndim != 2:
        raise ValueError("signs must be 2-D")
    if len(g) and (blocks.min() < 0 or blocks.max() >= signs.shape[1]):
        raise ValueError("a block index lies outside the signs matrix")
    t_obs = t_stat(g - cost - tested_funding)
    if math.isnan(t_obs):
        return math.nan, math.nan
    drawn = signs[:, blocks] * g[None, :] - cost[None, :] - tested_funding[None, :]
    return _p_with_nan_as_high(t_obs, t_stat_rows(drawn)), t_obs


def cell_rng(module_seed: int, cell_id: str) -> np.random.Generator:
    """One generator per cell: `default_rng([module_seed, first 8 bytes of sha256(cell_id) as an integer])`."""
    digest = hashlib.sha256(cell_id.encode()).digest()[:8]
    return np.random.default_rng([module_seed, int.from_bytes(digest, "big")])
