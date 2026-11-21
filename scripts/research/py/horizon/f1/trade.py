"""The horizon-f1 trade rule, one coin and day at a time (rule 6)."""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass

import numpy as np

from horizon.f1 import data, fills, grid, lock, readings

__all__ = [
    "CoinState",
    "DayOrders",
    "HOUR_MS",
    "NEVER_MS",
    "Settings",
    "simulate_day",
]

NEVER_MS: int = -(2**62)
HOUR_MS: int = lock.HOUR_S * lock.SECOND_MS


@dataclass(frozen=True)
class Settings:
    horizon_s: int  # h
    fill_delay_ms: int = lock.FILL_DELAY_MS  # D (R6.11)
    threshold: float = 1.0  # m: a signal needs |f| > m x c_t (R8.2)

    @property
    def earliest_match_ms(self) -> int:
        """R6.11: an order sent at s can match no earlier than venue time s + this. For D = FILL_DELAY_MS it is
        readings.EARLIEST_MATCH_MS (429); for another D it is D - (lock.FILL_DELAY_MS - readings.EARLIEST_MATCH_MS).
        """
        return self.fill_delay_ms - (lock.FILL_DELAY_MS - readings.EARLIEST_MATCH_MS)


@dataclass
class CoinState:
    """One coin in one simulation, carried from day to day (R6.2)."""

    free_ms: int = NEVER_MS  # the coin has no open position at a decision second t >= free_ms
    prev_send_ms: int | None = None  # the sending instant (st) of the coin's previous entry order, lost ones included


@dataclass
class DayOrders:
    """One row per ENTRY ORDER of one coin and day, in time order. A lost order has NaN prices and returns."""

    k: np.ndarray  # int32: the decision second of the day
    side: np.ndarray  # int8: +1 long, -1 short
    forecast: np.ndarray  # float64: f_h(t) in bps
    cost: np.ndarray  # float64: c_t in bps
    entry_send_ms: np.ndarray  # int64: st of the Lighter row at t
    exit_send_ms: np.ndarray  # int64: E + 1,000 h, -1 for a lost order
    entry_kind: np.ndarray  # int8: index into fills.KINDS
    exit_kind: np.ndarray  # int8: index into fills.KINDS, -1 for a lost order
    entry_idx: np.ndarray  # int64: grid index where the entry was settled (E), -1 when lost
    exit_idx: np.ndarray  # int64: grid index where the exit was settled, -1 when lost
    entry_price: np.ndarray  # float64
    exit_price: np.ndarray  # float64
    entry_mid: np.ndarray  # float64
    exit_mid: np.ndarray  # float64
    entry_sized: np.ndarray  # bool
    exit_sized: np.ndarray  # bool
    net_bps: np.ndarray  # float64: 10,000 x ln(exit / entry) for a long, its negative for a short
    gross_bps: np.ndarray  # float64: the same with the fill rows' mids (R8.6)
    crossed: np.ndarray  # bool (R6.9), False for a lost order
    free_ms: np.ndarray  # int64: the time the coin was free again after this order (its own t for a lost order)
    signals: int  # seconds of the day with a signal, before the three tests of an entry order


def simulate_day(
    g: grid.VenueGrid,
    day: dt.date,
    forecast: np.ndarray,
    cost: np.ndarray,
    st: np.ndarray,
    usable: np.ndarray,
    settings: Settings,
    state: CoinState,
) -> DayOrders:
    day_start = data.day_start_ms(day)
    if g.start_ms != day_start:
        raise ValueError(f"g.start_ms ({g.start_ms}) does not match day_start_ms ({day_start})")
    if len(g) != grid.N_TICKS and len(g) != 2 * grid.N_TICKS:
        raise ValueError(
            f"len(g) ({len(g)}) must be grid.N_TICKS ({grid.N_TICKS}) or 2 * grid.N_TICKS ({2 * grid.N_TICKS})"
        )
    if not isinstance(forecast, np.ndarray) or forecast.shape != (lock.DAY_S,) or forecast.dtype != np.float64:
        raise ValueError(f"forecast must be a float64 array of shape ({lock.DAY_S},)")
    if not isinstance(cost, np.ndarray) or cost.shape != (lock.DAY_S,) or cost.dtype != np.float64:
        raise ValueError(f"cost must be a float64 array of shape ({lock.DAY_S},)")
    if not isinstance(st, np.ndarray) or st.shape != (lock.DAY_S,) or st.dtype != np.int64:
        raise ValueError(f"st must be an int64 array of shape ({lock.DAY_S},)")
    if not isinstance(usable, np.ndarray) or usable.shape != (lock.DAY_S,) or usable.dtype != bool:
        raise ValueError(f"usable must be a bool array of shape ({lock.DAY_S},)")

    lp = grid.last_present(g.present)
    delay_ms = settings.fill_delay_ms
    h = settings.horizon_s
    m = settings.threshold
    match = settings.earliest_match_ms

    def tick(ms: int) -> int:
        return (ms - g.start_ms) // lock.TICK_MS

    def day_end_of(i: int) -> int:
        return (i // grid.N_TICKS + 1) * grid.N_TICKS

    finite_mask = usable & np.isfinite(forecast) & np.isfinite(cost)
    f = np.where(finite_mask, forecast, 0.0)
    c = np.where(finite_mask, cost, 0.0)
    long_mask = finite_mask & (f > m * c)
    short_mask = finite_mask & (f < -m * c)
    signal_mask = long_mask | short_mask
    signal_indices = np.flatnonzero(signal_mask)
    signals = int(len(signal_indices))

    orders_k: list[int] = []
    orders_side: list[int] = []
    orders_forecast: list[float] = []
    orders_cost: list[float] = []
    orders_entry_send_ms: list[int] = []
    orders_exit_send_ms: list[int] = []
    orders_entry_kind: list[int] = []
    orders_exit_kind: list[int] = []
    orders_entry_idx: list[int] = []
    orders_exit_idx: list[int] = []
    orders_entry_price: list[float] = []
    orders_exit_price: list[float] = []
    orders_entry_mid: list[float] = []
    orders_exit_mid: list[float] = []
    orders_entry_sized: list[bool] = []
    orders_exit_sized: list[bool] = []
    orders_net_bps: list[float] = []
    orders_gross_bps: list[float] = []
    orders_crossed: list[bool] = []
    orders_free_ms: list[int] = []

    for k in signal_indices:
        k_int = int(k)
        t = day_start + lock.SECOND_MS * k_int

        if t < state.free_ms:
            continue
        send = int(st[k_int])
        if state.prev_send_ms is not None and (send - state.prev_send_ms < lock.ENTRY_GAP_S * lock.SECOND_MS):
            continue
        if t % HOUR_MS > (lock.HOUR_S - lock.HOUR_BLOCK_S) * lock.SECOND_MS:
            continue

        side = 1 if long_mask[k_int] else -1
        fill_idx = tick(t + delay_ms)
        first_idx = tick(t)
        entry = fills.fill_order(
            g,
            lp,
            buy=(side > 0),
            need_exch_ms=send + match,
            fill_idx=fill_idx,
            first_idx=first_idx,
            day_end_idx=day_end_of(fill_idx),
            is_entry=True,
        )
        state.prev_send_ms = send

        if entry.kind == "lost":
            orders_k.append(k_int)
            orders_side.append(side)
            orders_forecast.append(float(forecast[k_int]))
            orders_cost.append(float(cost[k_int]))
            orders_entry_send_ms.append(send)
            orders_exit_send_ms.append(-1)
            orders_entry_kind.append(fills.KINDS.index(entry.kind))
            orders_exit_kind.append(-1)
            orders_entry_idx.append(-1)
            orders_exit_idx.append(-1)
            orders_entry_price.append(np.nan)
            orders_exit_price.append(np.nan)
            orders_entry_mid.append(np.nan)
            orders_exit_mid.append(np.nan)
            orders_entry_sized.append(False)
            orders_exit_sized.append(False)
            orders_net_bps.append(np.nan)
            orders_gross_bps.append(np.nan)
            orders_crossed.append(False)
            orders_free_ms.append(t)
            continue

        entry_idx = int(entry.idx)
        e_ms = g.start_ms + lock.TICK_MS * entry_idx
        exit_send = e_ms + lock.SECOND_MS * h
        x_idx = tick(exit_send + delay_ms)
        exit_fill = fills.fill_order(
            g,
            lp,
            buy=(side < 0),
            need_exch_ms=exit_send + match,
            fill_idx=x_idx,
            first_idx=entry_idx,
            day_end_idx=day_end_of(x_idx),
            is_entry=False,
        )

        free_time = g.start_ms + lock.TICK_MS * int(exit_fill.idx)
        state.free_ms = free_time
        crossed = bool(free_time > (t // HOUR_MS + 1) * HOUR_MS)

        net_bps = float(side * 10_000.0 * math.log(exit_fill.price / entry.price))
        gross_bps = float(side * 10_000.0 * math.log(exit_fill.mid / entry.mid))

        orders_k.append(k_int)
        orders_side.append(side)
        orders_forecast.append(float(forecast[k_int]))
        orders_cost.append(float(cost[k_int]))
        orders_entry_send_ms.append(send)
        orders_exit_send_ms.append(exit_send)
        orders_entry_kind.append(fills.KINDS.index(entry.kind))
        orders_exit_kind.append(fills.KINDS.index(exit_fill.kind))
        orders_entry_idx.append(entry_idx)
        orders_exit_idx.append(int(exit_fill.idx))
        orders_entry_price.append(float(entry.price))
        orders_exit_price.append(float(exit_fill.price))
        orders_entry_mid.append(float(entry.mid))
        orders_exit_mid.append(float(exit_fill.mid))
        orders_entry_sized.append(bool(entry.sized))
        orders_exit_sized.append(bool(exit_fill.sized))
        orders_net_bps.append(net_bps)
        orders_gross_bps.append(gross_bps)
        orders_crossed.append(crossed)
        orders_free_ms.append(free_time)

    return DayOrders(
        k=np.array(orders_k, dtype=np.int32),
        side=np.array(orders_side, dtype=np.int8),
        forecast=np.array(orders_forecast, dtype=np.float64),
        cost=np.array(orders_cost, dtype=np.float64),
        entry_send_ms=np.array(orders_entry_send_ms, dtype=np.int64),
        exit_send_ms=np.array(orders_exit_send_ms, dtype=np.int64),
        entry_kind=np.array(orders_entry_kind, dtype=np.int8),
        exit_kind=np.array(orders_exit_kind, dtype=np.int8),
        entry_idx=np.array(orders_entry_idx, dtype=np.int64),
        exit_idx=np.array(orders_exit_idx, dtype=np.int64),
        entry_price=np.array(orders_entry_price, dtype=np.float64),
        exit_price=np.array(orders_exit_price, dtype=np.float64),
        entry_mid=np.array(orders_entry_mid, dtype=np.float64),
        exit_mid=np.array(orders_exit_mid, dtype=np.float64),
        entry_sized=np.array(orders_entry_sized, dtype=bool),
        exit_sized=np.array(orders_exit_sized, dtype=bool),
        net_bps=np.array(orders_net_bps, dtype=np.float64),
        gross_bps=np.array(orders_gross_bps, dtype=np.float64),
        crossed=np.array(orders_crossed, dtype=bool),
        free_ms=np.array(orders_free_ms, dtype=np.int64),
        signals=signals,
    )
