"""Basket return stream, filtered stream and Sharpe statistic for horizon-v1 (rules 6 and 7)."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence

import numpy as np

from horizon.v1.data import SIGNAL_COINS, Bars, Settlements
from horizon.v1.state import MARK_OFFSET_MS, MS_PER_DAY, STATE_HIGH, STATE_NORMAL

N_BASKET_COINS: int = 10  # Rule 6c: ten signal coins in the basket
MIN_VALID_COINS: int = 8  # Rule 6c: at least 8 valid coin returns for a non-void basket day
VOID_BASKET_VALUE: float = 0.0  # Rule 6c: B(D) = 0 on void days

POS_HIGH: float = 0.0  # Rule 6d: g(D) = 0 when state is HIGH
POS_NORMAL: float = 1.0  # Rule 6d: g(D) = 1 when state is NORMAL
COST: float = 0.00074  # Rule 6e: taker fee 5 bps + mean taker slippage 2.4 bps per position change

SHARPE_DDOF: int = 1  # Rule 7: sample standard deviation with N - 1
ANNUAL_DAYS: int = 365  # Rule 12: annualization day count for Calmar and annualized Sharpe


def mark_ms(day: int) -> int:
    """Return the 5m mark open time MARK(D) = T(D) + 300,000 ms for UTC day number D (rule 3)."""
    return day * MS_PER_DAY + MARK_OFFSET_MS


def marks(bars: Bars, day: int) -> float | None:
    """Return P(i, D), the open of the 5m bar at MARK(D) if finite positive open and v > 0 (rule 6a)."""
    t = bars.t
    if len(t) == 0:
        return None
    target_t = mark_ms(day)
    idx = int(np.searchsorted(t, target_t, side="left"))
    if idx >= len(t) or int(t[idx]) != target_t:
        return None
    open_px = float(bars.o[idx])
    vol = float(bars.v[idx])
    if not (math.isfinite(open_px) and open_px > 0.0 and math.isfinite(vol) and vol > 0.0):
        return None
    return open_px


def _settlement_sum(settlements: Settlements, start_ms: int, end_ms: int) -> float:
    """Sum settlement rates with t in (start_ms, end_ms] (rule 6b)."""
    if len(settlements) == 0:
        return 0.0
    lo = int(np.searchsorted(settlements.t, start_ms, side="right"))
    hi = int(np.searchsorted(settlements.t, end_ms, side="right"))
    if lo >= hi:
        return 0.0
    rates = settlements.rate[lo:hi]
    if not np.all(np.isfinite(rates)):
        return float("nan")
    return float(np.sum(rates))


def coin_day_returns(
    bars_by_coin: Mapping[str, Bars],
    settlements_by_coin: Mapping[str, Settlements],
    day: int,
) -> dict[str, float | None]:
    """Compute R(i, D) = P(i, D+1)/P(i, D) - 1 - F(i, D) per coin for UTC day D (rule 6b)."""
    start_ms = mark_ms(day)
    end_ms = mark_ms(day + 1)
    returns: dict[str, float | None] = {}
    for coin, bars in bars_by_coin.items():
        p0 = marks(bars, day)
        p1 = marks(bars, day + 1)
        if p0 is None or p1 is None:
            returns[coin] = None
            continue
        sett = settlements_by_coin.get(coin)
        funding = 0.0 if sett is None else _settlement_sum(sett, start_ms, end_ms)
        if not math.isfinite(funding):
            returns[coin] = None
            continue
        returns[coin] = p1 / p0 - 1.0 - funding
    return returns


def require_signal_coins(names: Iterable[str]) -> None:
    """Raise ValueError unless `names` are exactly the ten signal coins of rule 1."""
    given = tuple(names)
    if len(given) != len(SIGNAL_COINS) or set(given) != set(SIGNAL_COINS):
        missing = sorted(set(SIGNAL_COINS) - set(given))
        extra = sorted(set(given) - set(SIGNAL_COINS))
        raise ValueError(
            f"expected exactly the {len(SIGNAL_COINS)} signal coins of rule 1, "
            f"got {len(given)} (missing {missing}, unexpected {extra})"
        )


def basket(coin_returns: Mapping[str, float | None], *, exact_signal_coins: bool = False) -> tuple[float, bool]:
    """Compute equal-weight basket return B(D) and void flag (rule 6c).

    With `exact_signal_coins` the mapping must hold exactly the ten signal coins of rule 1 (rule 6c: at least
    8 valid of the ten). The default keeps the rule's own "at most ten given" check for partial inputs.
    """
    if exact_signal_coins:
        require_signal_coins(coin_returns.keys())
    if len(coin_returns) > N_BASKET_COINS:
        raise ValueError(f"expected at most {N_BASKET_COINS} coins, got {len(coin_returns)}")
    valid = [float(val) for val in coin_returns.values() if val is not None and math.isfinite(val)]
    if len(valid) < MIN_VALID_COINS:
        return (VOID_BASKET_VALUE, True)
    return (float(sum(valid) / len(valid)), False)


def align_basket_and_states(
    basket_returns: Sequence[float] | np.ndarray | Mapping[int, float],
    states: Sequence[int] | np.ndarray | Mapping[int, int],
) -> tuple[np.ndarray, np.ndarray]:
    """Align basket returns and binary states into validated 1D numpy arrays."""
    b_is_map = isinstance(basket_returns, Mapping)
    s_is_map = isinstance(states, Mapping)
    if b_is_map != s_is_map:
        raise TypeError("basket_returns and states must both be mappings or both be sequences")

    if isinstance(basket_returns, Mapping) and isinstance(states, Mapping):
        days = sorted(states.keys())
        if days and days != list(range(days[0], days[-1] + 1)):
            raise ValueError("state mapping days must be contiguous")
        missing = [d for d in days if d not in basket_returns]
        if missing:
            raise KeyError(f"basket_returns missing state days: {missing[:5]}")
        b_arr = np.array([basket_returns[d] for d in days], dtype=np.float64)
        s_raw = [states[d] for d in days]
        if not all(not isinstance(v, bool) and v in (STATE_NORMAL, STATE_HIGH) for v in s_raw):
            raise ValueError("states must contain only 0 (NORMAL) and 1 (HIGH)")
        s_arr = np.array(s_raw, dtype=np.int64)
    else:
        assert not isinstance(basket_returns, Mapping)
        assert not isinstance(states, Mapping)
        b_arr = np.asarray(basket_returns, dtype=np.float64)
        if isinstance(states, np.ndarray):
            if states.dtype == np.bool_ or not np.all((states == STATE_NORMAL) | (states == STATE_HIGH)):
                raise ValueError("states must contain only 0 (NORMAL) and 1 (HIGH)")
            s_arr = states.astype(np.int64, copy=False)
        else:
            s_list = list(states)
            if not all(not isinstance(v, bool) and v in (STATE_NORMAL, STATE_HIGH) for v in s_list):
                raise ValueError("states must contain only 0 (NORMAL) and 1 (HIGH)")
            s_arr = np.array(s_list, dtype=np.int64)

    if b_arr.ndim != 1 or s_arr.ndim != 1:
        raise ValueError("basket_returns and states must be 1D")
    if len(b_arr) != len(s_arr):
        raise ValueError(f"length mismatch: basket={len(b_arr)}, states={len(s_arr)}")
    if len(b_arr) > 0 and not np.all(np.isfinite(b_arr)):
        raise ValueError("basket_returns must be finite")
    return (b_arr, s_arr)


def filtered_stream(
    basket_returns: Sequence[float] | np.ndarray | Mapping[int, float],
    states: Sequence[int] | np.ndarray | Mapping[int, int],
    *,
    cost: float = COST,
) -> np.ndarray:
    """Compute filtered daily stream X(D) = g(D)*B(D) - cost*k(D) (rules 6d to 6f); `cost` defaults to COST.

    Only the dry run of rule 14 passes another value (0.0: "no cost and no funding").
    """
    b_arr, s_arr = align_basket_and_states(basket_returns, states)
    if len(b_arr) == 0:
        return np.array([], dtype=np.float64)
    g = np.where(s_arr == STATE_HIGH, POS_HIGH, POS_NORMAL)
    k = np.zeros(len(g), dtype=np.float64)
    if len(g) > 1:
        k[1:] = (g[1:] != g[:-1]).astype(np.float64)
    return g * b_arr - cost * k


def sharpe(x: Sequence[float] | np.ndarray) -> float:
    """Compute daily Sharpe S = mean(X) / sd(X) over N judged days with ddof=1 (rule 7)."""
    arr = np.asarray(x, dtype=np.float64)
    if arr.ndim != 1 or len(arr) < 2 or not np.all(np.isfinite(arr)):
        # CHOICE: sharpe returns NaN when N < 2, non-finite inputs, or sd(X) == 0 (undefined sample sd / 0-division).
        return float("nan")
    sd = float(np.std(arr, ddof=SHARPE_DDOF))
    if sd == 0.0 or not math.isfinite(sd):
        return float("nan")
    return float(np.mean(arr)) / sd


def mean_log_wealth(x: Sequence[float] | np.ndarray) -> float:
    """Compute mean ln(1 + X) over judged days (rule 12)."""
    arr = np.asarray(x, dtype=np.float64)
    if arr.ndim != 1 or len(arr) == 0 or not np.all(np.isfinite(arr)) or np.any(arr <= -1.0):
        return float("nan")
    return float(np.mean(np.log1p(arr)))


def max_drawdown(x: Sequence[float] | np.ndarray) -> float:
    """Compute peak-to-trough maximum fractional drawdown of compounded equity starting at 1.0 (rule 12)."""
    arr = np.asarray(x, dtype=np.float64)
    if arr.ndim != 1 or len(arr) == 0 or not np.all(np.isfinite(arr)):
        return float("nan")
    # CHOICE: max_drawdown is non-negative peak-to-trough loss max(1 - equity / peak) on compounded equity from 1.0.
    curve = np.concatenate(([1.0], np.cumprod(1.0 + arr)))
    peak = np.maximum.accumulate(curve)
    return float(np.max(1.0 - curve / peak))


def calmar(x: Sequence[float] | np.ndarray, annual_days: int = ANNUAL_DAYS) -> float:
    """Compute Calmar ratio = (exp(365 * mean ln(1 + X)) - 1) / max_drawdown (rule 12)."""
    mlw = mean_log_wealth(x)
    mdd = max_drawdown(x)
    if math.isnan(mlw) or math.isnan(mdd) or mdd <= 0.0:
        # CHOICE: Calmar ratio uses compounded CAGR (exp(365 * mean ln(1 + X)) - 1) / max_drawdown,
        # returning NaN when max_drawdown <= 0 or 1 + X <= 0.
        return float("nan")
    return math.expm1(annual_days * mlw) / mdd
