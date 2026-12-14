"""Pure arithmetic of a second build of the book studies' daily series. SANDBOX, exploration, no claim.

This file rebuilds, from the stored book weight of each day alone, the terms of the daily series that a book
study reads for a line (gross, funding, cost) and measures the weight a book held on the days of a missing-bar
sale. It knows no tranche, no signal and no target. It scores no configuration, names no candidate and prints
nothing. It is numpy only and holds no loop over days or coins except a vectorised reverse scan.

Conventions. T days in order and N coins in order. Every matrix is float64 of shape (T, N) unless stated.
Day d is the daily bar that opens at day0 + d * DAY_MS. A coin has a bar on day d when its open is finite.
A weight W[d, i] is the signed notional the book holds in coin i after the trade at the open of day d, on
capital 1. Refusals of the core are ValueError with a short message that shows no value.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

DAY_MS = 86_400_000
HOUR_MS = 3_600_000
TOLERANCE = 1e-9

COUNT_KEYS = ("tradedMismatch", "weightWithoutBar", "exitBelowHeld", "exitAboveHeld")


@dataclass(frozen=True)
class PanelTerms:
    """Bar flags, the return of each coin-day, the missing-bar sale flags and the day a coin returns."""

    has_bar: np.ndarray
    ret: np.ndarray
    sale: np.ndarray
    later: np.ndarray


@dataclass(frozen=True)
class BookTerms:
    """The terms one stored book gives, every output taken over the days from start on."""

    gross: np.ndarray
    funding: np.ndarray
    cost: np.ndarray
    coin_funding: np.ndarray
    end_notional: np.ndarray
    exit_notional: np.ndarray
    counts: dict[str, int]


@dataclass(frozen=True)
class LineSeries:
    """The daily series of one line from start to the last day, tested columns None without a twin."""

    gross: np.ndarray
    cost: np.ndarray
    funding: np.ndarray
    net: np.ndarray
    tested_gross: np.ndarray | None
    tested_net: np.ndarray | None


@dataclass(frozen=True)
class SaleTerms:
    """The size of the missing-bar sale for one line."""

    held_final: int
    held_inside: int
    final_abs_cell: float
    final_abs_tested: float
    inside_abs_tested: float
    carry_cell: np.ndarray
    carry_tested: np.ndarray


def panel_terms(open_: np.ndarray, close: np.ndarray) -> PanelTerms:
    """Bar flags, returns, missing-bar sale flags and the first later bar day of each coin-day."""
    open_ = np.asarray(open_, dtype=np.float64)
    close = np.asarray(close, dtype=np.float64)
    if open_.ndim != 2 or open_.shape != close.shape:
        raise ValueError("open and close must be matrices of one shape")
    days, coins = open_.shape
    has_bar = np.isfinite(open_)
    bar_open = open_[has_bar]
    bar_close = close[has_bar]
    if not np.all(np.isfinite(bar_close)) or np.any(bar_open <= 0.0) or np.any(bar_close <= 0.0):
        raise ValueError("a bar holds an open or a close that is not finite and above zero")

    next_has = np.zeros((days, coins), dtype=bool)
    next_has[:-1] = has_bar[1:]
    safe_open = np.where(has_bar, open_, 1.0)
    safe_close = np.where(has_bar, close, 1.0)
    next_open = np.ones((days, coins), dtype=np.float64)
    next_open[:-1] = safe_open[1:]
    through = has_bar & next_has
    ret = np.where(
        through,
        next_open / safe_open - 1.0,
        np.where(has_bar, safe_close / safe_open - 1.0, 0.0),
    )

    sale = has_bar & ~next_has
    if days > 0:
        sale[-1, :] = False

    # The first day at or after d with a bar, by a reversed minimum accumulate, then shifted by one day.
    day_index = np.arange(days, dtype=np.int64)[:, None]
    bar_day = np.where(has_bar, day_index, days)
    at_or_after = np.minimum.accumulate(bar_day[::-1], axis=0)[::-1]
    after = np.full((days, coins), days, dtype=np.int64)
    after[:-1] = at_or_after[1:]
    later = np.where(sale & (after < days), after, -1).astype(np.int64)
    return PanelTerms(has_bar=has_bar, ret=ret.astype(np.float64), sale=sale, later=later)


def funding_rates(day0: int, days: int, times: np.ndarray, rates: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Funding of one coin split into the settlements at the open of a day and those inside it."""
    times_arr = np.asarray(times)
    rates_arr = np.asarray(rates, dtype=np.float64)
    if times_arr.ndim != 1 or rates_arr.ndim != 1 or times_arr.shape != rates_arr.shape:
        raise ValueError("times and rates must be vectors of one length")
    # CHOICE: a non-empty times vector that is not of an integer dtype is refused, so a float time is never
    # truncated silently. The brief names int64 and says nothing about other dtypes.
    if times_arr.size and times_arr.dtype.kind not in "iu":
        raise ValueError("times must be whole milliseconds")
    # CHOICE: a negative number of days is refused, the brief does not say.
    if days < 0:
        raise ValueError("days must not be negative")
    at_open = np.zeros(days, dtype=np.float64)
    intraday = np.zeros(days, dtype=np.float64)
    rounded = (times_arr.astype(np.int64) + HOUR_MS // 2) // HOUR_MS * HOUR_MS
    kept = (rounded >= day0) & (rounded < day0 + days * DAY_MS)
    kept_rates = rates_arr[kept]
    if not np.all(np.isfinite(kept_rates)):
        raise ValueError("a funding rate that is kept is not finite")
    offset = rounded[kept] - day0
    day = offset // DAY_MS
    on_open = offset % DAY_MS == 0
    np.add.at(at_open, day[on_open], kept_rates[on_open])
    np.add.at(intraday, day[~on_open], kept_rates[~on_open])
    return at_open, intraday


def _checked_cost(values: np.ndarray) -> None:
    if not np.all(np.isfinite(values)) or np.any(values < 0.0):
        raise ValueError("a cost of a side that is read is not finite or is negative")


def book_terms(
    weight: np.ndarray,
    traded: np.ndarray,
    panel: PanelTerms,
    cost_of_side: np.ndarray,
    rate_open: np.ndarray,
    rate_intraday: np.ndarray,
    delay: int,
    start: int,
) -> BookTerms:
    """Gross, funding and cost of one stored book from its weight of each day, over the days from start on."""
    weight = np.asarray(weight, dtype=np.float64)
    traded = np.asarray(traded, dtype=np.float64)
    cost_of_side = np.asarray(cost_of_side, dtype=np.float64)
    rate_open = np.asarray(rate_open, dtype=np.float64)
    rate_intraday = np.asarray(rate_intraday, dtype=np.float64)
    shape = panel.ret.shape
    for matrix in (weight, traded, cost_of_side, rate_open, rate_intraday, panel.has_bar, panel.sale, panel.later):
        if matrix.shape != shape:
            raise ValueError("matrices of unequal shape")
    days = shape[0]
    if delay not in (0, 1):
        raise ValueError("delay must be 0 or 1")
    if start < 1 + delay or start >= days:
        raise ValueError("start is out of range")
    if not np.all(np.isfinite(weight)) or not np.all(np.isfinite(traded)):
        raise ValueError("a weight or a traded notional is not finite")
    if np.any(traded < 0.0):
        raise ValueError("a traded notional is negative")
    # CHOICE: the funding rates of the days from start on must be finite. The brief names no refusal for them,
    # a non-finite rate would only spread into the funding unseen. Rows before start are never read.
    if not np.all(np.isfinite(rate_open[start:])) or not np.all(np.isfinite(rate_intraday[start:])):
        raise ValueError("a funding rate is not finite")

    ret = panel.ret
    sale = panel.sale
    # CHOICE: end_notional is the plain product for every row, row start - 1 and the rows before it included,
    # because the brief lists it among the outputs that are not zeroed before start and row start - 1 feeds day start.
    end_notional = weight * (1.0 + ret)
    previous_end = np.zeros(shape, dtype=np.float64)
    previous_end[1:] = end_notional[:-1]
    previous_sale = np.zeros(shape, dtype=bool)
    previous_sale[1:] = sale[:-1]

    gross = np.zeros(days, dtype=np.float64)
    gross[start:] = (weight[start:] * ret[start:]).sum(axis=1)

    coin_funding = np.zeros(shape, dtype=np.float64)
    coin_funding[start:] = rate_open[start:] * previous_end[start:] + rate_intraday[start:] * weight[start:]
    funding = coin_funding.sum(axis=1)

    arriving = np.where(previous_sale, 0.0, previous_end)
    rebuild = np.zeros(shape, dtype=np.float64)
    rebuild[start:] = np.abs(weight[start:] - arriving[start:])

    # CHOICE: exit_notional is traded less rebuild with no clipping, so a stored traded that is below the rebuild
    # trade on a sale day gives a negative exit that is charged as it stands. The brief states no clip.
    exit_notional = np.zeros(shape, dtype=np.float64)
    exit_notional[start:] = np.where(sale[start:], traded[start:] - rebuild[start:], 0.0)

    cost = np.zeros(days, dtype=np.float64)
    rebuild_live = rebuild[start:]
    open_cost = cost_of_side[start - 1 - delay : days - 1 - delay]
    open_read = rebuild_live != 0.0
    _checked_cost(open_cost[open_read])
    cost[start:] += (rebuild_live * np.where(open_read, open_cost, 0.0)).sum(axis=1)
    exit_live = exit_notional[start:]
    exit_cost = cost_of_side[start - 1 : days - 1]
    exit_read = exit_live != 0.0
    _checked_cost(exit_cost[exit_read])
    cost[start:] += (exit_live * np.where(exit_read, exit_cost, 0.0)).sum(axis=1)

    live = np.zeros(shape, dtype=bool)
    live[start:] = True
    held = np.abs(end_notional)
    sale_pair = live & sale
    counts = {
        "tradedMismatch": int(np.count_nonzero(live & ~sale & (np.abs(traded - rebuild) > TOLERANCE))),
        "weightWithoutBar": int(np.count_nonzero(live & (weight != 0.0) & ~panel.has_bar)),
        "exitBelowHeld": int(np.count_nonzero(sale_pair & (exit_notional < held - TOLERANCE))),
        "exitAboveHeld": int(np.count_nonzero(sale_pair & (exit_notional > held + TOLERANCE))),
    }
    return BookTerms(
        gross=gross,
        funding=funding,
        cost=cost,
        coin_funding=coin_funding,
        end_notional=end_notional,
        exit_notional=exit_notional,
        counts=counts,
    )


def _same_book_shape(first: BookTerms, second: BookTerms) -> bool:
    return (
        first.gross.shape == second.gross.shape
        and first.funding.shape == second.funding.shape
        and first.cost.shape == second.cost.shape
        and first.end_notional.shape == second.end_notional.shape
    )


def line_series(cell: BookTerms, twins: Sequence[BookTerms], start: int) -> LineSeries:
    """The daily series of a line from start to the last day, with the tested columns when twins exist."""
    days = cell.gross.shape[0]
    # CHOICE: the core of a line does not know the delay, so it refuses only a start below 1 or at or beyond T.
    if start < 1 or start >= days:
        raise ValueError("start is out of range")
    for twin in twins:
        if not _same_book_shape(cell, twin):
            raise ValueError("books of unequal shape")
    gross = cell.gross[start:].copy()
    cost = cell.cost[start:].copy()
    funding = cell.funding[start:].copy()
    net = gross - cost - funding
    if not twins:
        return LineSeries(gross=gross, cost=cost, funding=funding, net=net, tested_gross=None, tested_net=None)
    twin_gross = np.mean(np.stack([twin.gross[start:] for twin in twins]), axis=0)
    twin_funding = np.mean(np.stack([twin.funding[start:] for twin in twins]), axis=0)
    tested_gross = gross - twin_gross
    tested_net = tested_gross - (funding - twin_funding) - cost
    return LineSeries(
        gross=gross,
        cost=cost,
        funding=funding,
        net=net,
        tested_gross=tested_gross,
        tested_net=tested_net,
    )


def sale_terms(
    cell: BookTerms,
    twins: Sequence[BookTerms],
    panel: PanelTerms,
    open_: np.ndarray,
    close: np.ndarray,
    start: int,
) -> SaleTerms:
    """The size of the missing-bar sale for one line, over the sale pairs on days from start on."""
    open_ = np.asarray(open_, dtype=np.float64)
    close = np.asarray(close, dtype=np.float64)
    shape = panel.ret.shape
    if open_.shape != shape or close.shape != shape or cell.end_notional.shape != shape:
        raise ValueError("matrices of unequal shape")
    for twin in twins:
        if twin.end_notional.shape != shape:
            raise ValueError("matrices of unequal shape")
    days = shape[0]
    if start < 1 or start >= days:
        raise ValueError("start is out of range")

    pair = panel.sale.copy()
    pair[:start] = False
    n_cell = cell.end_notional
    if twins:
        n_tested = n_cell - np.mean(np.stack([twin.end_notional for twin in twins]), axis=0)
    else:
        n_tested = n_cell
    final = pair & (panel.later < 0)
    inside = pair & (panel.later >= 0)

    sale_day, sale_coin = np.nonzero(inside)
    sale_later = panel.later[sale_day, sale_coin]
    with np.errstate(divide="ignore", invalid="ignore"):
        gap = open_[sale_later, sale_coin] / close[sale_day, sale_coin] - 1.0
    if not np.all(np.isfinite(gap)):
        raise ValueError("a gap return is not finite")
    carry_cell = np.zeros(days - start, dtype=np.float64)
    carry_tested = np.zeros(days - start, dtype=np.float64)
    np.add.at(carry_cell, sale_later - start, n_cell[sale_day, sale_coin] * gap)
    np.add.at(carry_tested, sale_later - start, n_tested[sale_day, sale_coin] * gap)

    return SaleTerms(
        held_final=int(np.count_nonzero(final & (n_cell != 0.0))),
        held_inside=int(np.count_nonzero(inside & (n_cell != 0.0))),
        final_abs_cell=float(np.abs(n_cell[final]).sum()),
        final_abs_tested=float(np.abs(n_tested[final]).sum()),
        inside_abs_tested=float(np.abs(n_tested[inside]).sum()),
        carry_cell=carry_cell,
        carry_tested=carry_tested,
    )
