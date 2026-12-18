"""Report building blocks of the horizon-f1 lock: from the orders of a simulation to the numbers of rules 7 and 8."""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from horizon.f1 import fills, lock, stats, trade, verdict

__all__ = [
    "LOST",
    "OrderRows",
    "Table",
    "build_table",
    "counts",
    "day_values",
    "max_orders_per_minute",
    "order_rows",
    "returns",
    "select_days",
    "split_by_median",
    "summary",
    "trial_input",
    "without_busiest_days",
]

LOST: int = fills.KINDS.index("lost")


@dataclass
class OrderRows:
    """Exactly the rows of a trade.DayOrders that build_table reads, with the same names and dtypes, so a DayOrders
    can be written to disk and read back without keeping the whole simulation in memory."""

    k: np.ndarray  # int32
    side: np.ndarray  # int8
    entry_kind: np.ndarray  # int8
    exit_kind: np.ndarray  # int8
    net_bps: np.ndarray  # float64
    gross_bps: np.ndarray  # float64
    crossed: np.ndarray  # bool
    entry_sized: np.ndarray  # bool
    exit_sized: np.ndarray  # bool
    entry_send_ms: np.ndarray  # int64
    exit_send_ms: np.ndarray  # int64
    signals: int


def order_rows(do: trade.DayOrders) -> OrderRows:
    """The fields build_table uses, copied (no view into the DayOrders, which may then be freed)."""
    return OrderRows(
        k=np.array(do.k, dtype=np.int32, copy=True),
        side=np.array(do.side, dtype=np.int8, copy=True),
        entry_kind=np.array(do.entry_kind, dtype=np.int8, copy=True),
        exit_kind=np.array(do.exit_kind, dtype=np.int8, copy=True),
        net_bps=np.array(do.net_bps, dtype=np.float64, copy=True),
        gross_bps=np.array(do.gross_bps, dtype=np.float64, copy=True),
        crossed=np.array(do.crossed, dtype=bool, copy=True),
        entry_sized=np.array(do.entry_sized, dtype=bool, copy=True),
        exit_sized=np.array(do.exit_sized, dtype=bool, copy=True),
        entry_send_ms=np.array(do.entry_send_ms, dtype=np.int64, copy=True),
        exit_send_ms=np.array(do.exit_send_ms, dtype=np.int64, copy=True),
        signals=int(do.signals),
    )


@dataclass
class Table:
    """Every entry order of one simulation over a list of days, in (day, coin in lock.COINS order, time) order."""

    n_days: int
    day: np.ndarray  # int32: index into the list of days
    coin: np.ndarray  # int8: index into lock.COINS
    k: np.ndarray  # int32: decision second of its day
    side: np.ndarray  # int8
    lost: np.ndarray  # bool
    entry_kind: np.ndarray  # int8
    exit_kind: np.ndarray  # int8 (-1 for a lost order)
    net: np.ndarray  # float64 (NaN for a lost order)
    gross: np.ndarray  # float64
    crossed: np.ndarray  # bool
    entry_sized: np.ndarray  # bool
    exit_sized: np.ndarray  # bool
    entry_send_ms: np.ndarray  # int64
    exit_send_ms: np.ndarray  # int64 (-1 for a lost order)
    signals: int  # the sum of DayOrders.signals


def build_table(
    orders: Mapping[tuple[dt.date, str], trade.DayOrders | OrderRows],
    days: Sequence[dt.date],
) -> Table:
    """`days` = the judged days with a model, in date order. The values of `orders` are trade.DayOrders or
    OrderRows; only the fields OrderRows keeps are read. For each day (in that order) and each coin of lock.COINS
    (in that order) that has an entry in `orders`, its rows are appended in their own order. A key of `orders`
    whose day is not in `days` is a ValueError. A missing (day, coin) contributes nothing.
    """
    day_map = {d: i for i, d in enumerate(days)}
    for d, _ in orders.keys():
        if d not in day_map:
            raise ValueError(f"Day {d} in orders is not in days")

    n_days = len(days)
    signals = 0

    day_list: list[np.ndarray] = []
    coin_list: list[np.ndarray] = []
    k_list: list[np.ndarray] = []
    side_list: list[np.ndarray] = []
    lost_list: list[np.ndarray] = []
    entry_kind_list: list[np.ndarray] = []
    exit_kind_list: list[np.ndarray] = []
    net_list: list[np.ndarray] = []
    gross_list: list[np.ndarray] = []
    crossed_list: list[np.ndarray] = []
    entry_sized_list: list[np.ndarray] = []
    exit_sized_list: list[np.ndarray] = []
    entry_send_ms_list: list[np.ndarray] = []
    exit_send_ms_list: list[np.ndarray] = []

    for day_idx, d in enumerate(days):
        for coin_idx, coin in enumerate(lock.COINS):
            key = (d, coin)
            if key in orders:
                do = orders[key]
                signals += int(do.signals)
                n = len(do.k)
                if n > 0:
                    day_list.append(np.full(n, day_idx, dtype=np.int32))
                    coin_list.append(np.full(n, coin_idx, dtype=np.int8))
                    k_list.append(np.asarray(do.k, dtype=np.int32))
                    side_list.append(np.asarray(do.side, dtype=np.int8))
                    lost_list.append(np.asarray(do.entry_kind == LOST, dtype=bool))
                    entry_kind_list.append(np.asarray(do.entry_kind, dtype=np.int8))
                    exit_kind_list.append(np.asarray(do.exit_kind, dtype=np.int8))
                    net_list.append(np.asarray(do.net_bps, dtype=np.float64))
                    gross_list.append(np.asarray(do.gross_bps, dtype=np.float64))
                    crossed_list.append(np.asarray(do.crossed, dtype=bool))
                    entry_sized_list.append(np.asarray(do.entry_sized, dtype=bool))
                    exit_sized_list.append(np.asarray(do.exit_sized, dtype=bool))
                    entry_send_ms_list.append(np.asarray(do.entry_send_ms, dtype=np.int64))
                    exit_send_ms_list.append(np.asarray(do.exit_send_ms, dtype=np.int64))

    if day_list:
        day_arr = np.concatenate(day_list)
        coin_arr = np.concatenate(coin_list)
        k_arr = np.concatenate(k_list)
        side_arr = np.concatenate(side_list)
        lost_arr = np.concatenate(lost_list)
        entry_kind_arr = np.concatenate(entry_kind_list)
        exit_kind_arr = np.concatenate(exit_kind_list)
        net_arr = np.concatenate(net_list)
        gross_arr = np.concatenate(gross_list)
        crossed_arr = np.concatenate(crossed_list)
        entry_sized_arr = np.concatenate(entry_sized_list)
        exit_sized_arr = np.concatenate(exit_sized_list)
        entry_send_ms_arr = np.concatenate(entry_send_ms_list)
        exit_send_ms_arr = np.concatenate(exit_send_ms_list)
    else:
        day_arr = np.empty(0, dtype=np.int32)
        coin_arr = np.empty(0, dtype=np.int8)
        k_arr = np.empty(0, dtype=np.int32)
        side_arr = np.empty(0, dtype=np.int8)
        lost_arr = np.empty(0, dtype=bool)
        entry_kind_arr = np.empty(0, dtype=np.int8)
        exit_kind_arr = np.empty(0, dtype=np.int8)
        net_arr = np.empty(0, dtype=np.float64)
        gross_arr = np.empty(0, dtype=np.float64)
        crossed_arr = np.empty(0, dtype=bool)
        entry_sized_arr = np.empty(0, dtype=bool)
        exit_sized_arr = np.empty(0, dtype=bool)
        entry_send_ms_arr = np.empty(0, dtype=np.int64)
        exit_send_ms_arr = np.empty(0, dtype=np.int64)

    return Table(
        n_days=n_days,
        day=day_arr,
        coin=coin_arr,
        k=k_arr,
        side=side_arr,
        lost=lost_arr,
        entry_kind=entry_kind_arr,
        exit_kind=exit_kind_arr,
        net=net_arr,
        gross=gross_arr,
        crossed=crossed_arr,
        entry_sized=entry_sized_arr,
        exit_sized=exit_sized_arr,
        entry_send_ms=entry_send_ms_arr,
        exit_send_ms=exit_send_ms_arr,
        signals=signals,
    )


def select_days(table: Table, keep: np.ndarray) -> Table:
    """The rows whose day index i has keep[i] True (keep: bool array of table.n_days). n_days and the day indices
    are unchanged (a dropped day simply has no row). signals is set to -1 (unknown for a subset).
    """
    keep_arr = np.asarray(keep, dtype=bool)
    if len(keep_arr) != table.n_days:
        raise ValueError(f"len(keep) ({len(keep_arr)}) does not match table.n_days ({table.n_days})")

    if len(table.day) == 0:
        mask = np.zeros(0, dtype=bool)
    else:
        mask = keep_arr[table.day]

    return Table(
        n_days=table.n_days,
        day=table.day[mask],
        coin=table.coin[mask],
        k=table.k[mask],
        side=table.side[mask],
        lost=table.lost[mask],
        entry_kind=table.entry_kind[mask],
        exit_kind=table.exit_kind[mask],
        net=table.net[mask],
        gross=table.gross[mask],
        crossed=table.crossed[mask],
        entry_sized=table.entry_sized[mask],
        exit_sized=table.exit_sized[mask],
        entry_send_ms=table.entry_send_ms[mask],
        exit_send_ms=table.exit_send_ms[mask],
        signals=-1,
    )


def day_values(table: Table) -> np.ndarray:
    """Rule 7: V of each day, float64 of length n_days: the SUM of the net returns of the trades (not lost) decided
    that day, the three coins together, 0.0 for a day without a trade. Sum each day's trades in table order
    (np.bincount with weights).
    """
    if table.n_days == 0:
        return np.zeros(0, dtype=np.float64)

    trade_mask = ~table.lost
    trade_days = table.day[trade_mask]
    if len(trade_days) == 0:
        return np.zeros(table.n_days, dtype=np.float64)

    trade_net = table.net[trade_mask]
    counts_arr = np.bincount(trade_days, weights=trade_net, minlength=table.n_days)
    return np.asarray(counts_arr[: table.n_days], dtype=np.float64)


def trial_input(
    trial_id: str,
    table: Table,
    late: Table,
    usable_seconds: int,
    r2: float,
    p_fit: float,
) -> verdict.TrialInput:
    """day_values = day_values(table); net_bps = the net of the trades of `table` in table order; late_net_bps =
    the net of the trades of `late` (the run with lock.LATE_FILL_MS); entry_orders = len(table.day); lost_orders =
    int(table.lost.sum()); usable_seconds, r2, p_fit as given. ValueError when table.n_days != late.n_days.
    """
    if table.n_days != late.n_days:
        raise ValueError(f"table.n_days ({table.n_days}) does not match late.n_days ({late.n_days})")

    return verdict.TrialInput(
        trial_id=str(trial_id),
        day_values=day_values(table),
        net_bps=np.asarray(table.net[~table.lost], dtype=np.float64),
        late_net_bps=np.asarray(late.net[~late.lost], dtype=np.float64),
        entry_orders=int(len(table.day)),
        lost_orders=int(table.lost.sum()),
        usable_seconds=int(usable_seconds),
        r2=float(r2),
        p_fit=float(p_fit),
    )


def counts(table: Table) -> dict[str, int | dict[str, int]]:
    """R8.1: {"signals", "entry_orders", "lost", "trades", "crossed", "entry": {kind: n for the four kinds "fill",
    "moved", "fallback", "lost"}, "exit": {kind: n for "fill", "moved", "fallback", "alone"}, "sized_entries",
    "sized_exits"} (ints). "crossed" and the sized counts are over trades.
    """
    trade_mask = ~table.lost

    entry_kinds = ("fill", "moved", "fallback", "lost")
    exit_kinds = ("fill", "moved", "fallback", "alone")

    entry_counts: dict[str, int] = {
        kind: int(np.count_nonzero(table.entry_kind == fills.KINDS.index(kind))) for kind in entry_kinds
    }
    exit_counts: dict[str, int] = {
        kind: int(np.count_nonzero(table.exit_kind[trade_mask] == fills.KINDS.index(kind))) for kind in exit_kinds
    }

    return {
        "signals": int(table.signals),
        "entry_orders": int(len(table.day)),
        "lost": int(np.count_nonzero(table.lost)),
        "trades": int(np.count_nonzero(trade_mask)),
        "crossed": int(np.count_nonzero(table.crossed[trade_mask])),
        "entry": entry_counts,
        "exit": exit_counts,
        "sized_entries": int(np.count_nonzero(table.entry_sized[trade_mask])),
        "sized_exits": int(np.count_nonzero(table.exit_sized[trade_mask])),
    }


def returns(values: np.ndarray) -> dict[str, int | float]:
    """stats.describe(values): n, mean, median, sd, share_positive."""
    return stats.describe(values)


def max_orders_per_minute(table: Table) -> int:
    """R8.8: the largest number of orders sent in one calendar minute: every entry order by entry_send_ms and every
    exit (of a trade) by exit_send_ms, minute = ms // 60_000. 0 for an empty table.
    """
    if len(table.day) == 0:
        return 0

    entry_minutes = table.entry_send_ms // 60_000
    exit_minutes = table.exit_send_ms[~table.lost] // 60_000

    if len(exit_minutes) == 0:
        all_minutes = entry_minutes
    else:
        all_minutes = np.concatenate([entry_minutes, exit_minutes])

    if len(all_minutes) == 0:
        return 0

    _, minute_counts = np.unique(all_minutes, return_counts=True)
    return int(np.max(minute_counts))


def summary(table: Table, keep: np.ndarray | None = None) -> dict[str, object]:
    """{"counts": counts(table), "net": returns(net of trades), "gross": returns(gross of trades),
    "spread_paid_mean": mean of (gross - net) over trades (NaN without a trade), "v": day_values as a list,
    "v_mean": mean of day_values (NaN without a day), "days": the number of days in that mean,
    "trades_by_day": list of ints, "by_coin": {coin: returns(net of its trades)},
    "by_side": {"long": ..., "short": ...}, "by_hour": list of 24 returns dicts by k // 3600,
    "by_day": list of n_days returns dicts (net of the trades decided that day),
    "max_orders_per_minute": max_orders_per_minute(table)}.
    `keep` (bool array of n_days) is given for a table that select_days restricted with it: v_mean is then the mean
    of V over the kept days only (R8.1: a day outside the subset is not a day with V = 0) and "days" their number.
    """
    if keep is not None:
        keep_arr = np.asarray(keep, dtype=bool)
        if len(keep_arr) != table.n_days:
            raise ValueError(f"len(keep) ({len(keep_arr)}) does not match table.n_days ({table.n_days})")
    else:
        keep_arr = np.ones(table.n_days, dtype=bool)
    cnts = counts(table)
    trade_mask = ~table.lost
    trade_net = table.net[trade_mask]
    trade_gross = table.gross[trade_mask]

    n_trades = len(trade_net)
    if n_trades == 0:
        spread_paid_mean = float("nan")
    else:
        spread_paid_mean = float(np.mean(trade_gross - trade_net))

    v_arr = day_values(table)
    v_list = [float(x) for x in v_arr]

    n_kept = int(np.count_nonzero(keep_arr))
    v_mean = float(np.mean(v_arr[keep_arr])) if n_kept > 0 else float("nan")
    trade_days = table.day[trade_mask]
    by_day: list[dict[str, int | float]] = [returns(trade_net[trade_days == i]) for i in range(table.n_days)]

    if table.n_days == 0:
        trades_by_day: list[int] = []
    else:
        if len(trade_days) == 0:
            trades_by_day = [0] * table.n_days
        else:
            day_counts = np.bincount(trade_days, minlength=table.n_days)
            trades_by_day = [int(day_counts[i]) for i in range(table.n_days)]

    by_coin: dict[str, dict[str, int | float]] = {}
    for coin_idx, coin in enumerate(lock.COINS):
        coin_mask = trade_mask & (table.coin == coin_idx)
        by_coin[coin] = returns(table.net[coin_mask])

    long_mask = trade_mask & (table.side == 1)
    short_mask = trade_mask & (table.side == -1)
    by_side = {
        "long": returns(table.net[long_mask]),
        "short": returns(table.net[short_mask]),
    }

    by_hour: list[dict[str, int | float]] = []
    trade_k = table.k[trade_mask]
    trade_k_hours = trade_k // 3600
    for h in range(24):
        hour_mask = trade_k_hours == h
        by_hour.append(returns(trade_net[hour_mask]))

    return {
        "counts": cnts,
        "net": returns(trade_net),
        "gross": returns(trade_gross),
        "spread_paid_mean": spread_paid_mean,
        "v": v_list,
        "v_mean": v_mean,
        "days": n_kept,
        "trades_by_day": trades_by_day,
        "by_coin": by_coin,
        "by_side": by_side,
        "by_hour": by_hour,
        "by_day": by_day,
        "max_orders_per_minute": max_orders_per_minute(table),
    }


def without_busiest_days(table: Table, drop: int = 3) -> np.ndarray:
    """R8.3: a bool keep array of n_days with the `drop` days of most trades set False: days ordered by trades
    (most first), then by day index (earliest first). When n_days <= drop every day is False.
    """
    n = table.n_days
    if n <= drop:
        return np.zeros(n, dtype=bool)
    if drop <= 0:
        return np.ones(n, dtype=bool)

    trade_days = table.day[~table.lost]
    if len(trade_days) == 0:
        counts_arr = np.zeros(n, dtype=np.int64)
    else:
        counts_arr = np.bincount(trade_days, minlength=n)[:n]

    order = sorted(range(n), key=lambda d: (-int(counts_arr[d]), d))
    keep = np.ones(n, dtype=bool)
    for d in order[:drop]:
        keep[d] = False
    return keep


def split_by_median(values: Sequence[float | None]) -> tuple[np.ndarray, np.ndarray, float]:
    """R8.4: (above, below, median) for one value per day (None = no value, in neither group): median over the
    values that are not None; above = strictly above it; below = the other days WITH a value. NaN median and two
    all-False arrays when no day has a value.
    """
    n = len(values)
    valid = [float(v) for v in values if v is not None and not math.isnan(float(v))]
    if not valid:
        return np.zeros(n, dtype=bool), np.zeros(n, dtype=bool), float("nan")

    med = float(np.median(valid))
    if math.isnan(med):
        return np.zeros(n, dtype=bool), np.zeros(n, dtype=bool), float("nan")

    above = np.zeros(n, dtype=bool)
    below = np.zeros(n, dtype=bool)

    for i, v in enumerate(values):
        if v is not None:
            val = float(v)
            if not math.isnan(val):
                if val > med:
                    above[i] = True
                else:
                    below[i] = True

    return above, below, med
