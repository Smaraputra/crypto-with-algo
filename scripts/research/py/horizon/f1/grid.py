"""The 100 ms tick grid of one venue, coin and UTC day, and the state of rule 1, for the horizon-f1 lock."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import numpy as np

from horizon.f1 import data, lock

__all__ = [
    "CARRY_TICKS",
    "N_TICKS",
    "VenueGrid",
    "build_grid",
    "concat",
    "empty_grid",
    "head",
    "last_present",
    "state_index",
    "tail",
]

N_TICKS = lock.DAY_MS // lock.TICK_MS
CARRY_TICKS = lock.CARRY_MS // lock.TICK_MS


@dataclass
class VenueGrid:
    """One venue, coin and stretch of ticks. `start_ms` is the time of index 0; index i is start_ms + 100 i."""

    start_ms: int
    claimed: np.ndarray
    present: np.ndarray
    st: np.ndarray
    exch: np.ndarray
    recv: np.ndarray
    bid: np.ndarray
    ask: np.ndarray
    bid_sz: np.ndarray
    ask_sz: np.ndarray
    rt100: np.ndarray
    duplicates: int

    def __len__(self) -> int:
        return len(self.claimed)


def empty_grid(start_ms: int, n: int) -> VenueGrid:
    """n ticks from start_ms with nothing claimed: claimed and present False, times MISSING_TIME, floats NaN,
    duplicates 0. ValueError when start_ms is not divisible by lock.TICK_MS or n < 0."""
    if start_ms % lock.TICK_MS != 0:
        raise ValueError(f"start_ms ({start_ms}) is not divisible by TICK_MS ({lock.TICK_MS})")
    if n < 0:
        raise ValueError(f"n ({n}) must be non-negative")
    return VenueGrid(
        start_ms=start_ms,
        claimed=np.zeros(n, dtype=bool),
        present=np.zeros(n, dtype=bool),
        st=np.full(n, data.MISSING_TIME, dtype=np.int64),
        exch=np.full(n, data.MISSING_TIME, dtype=np.int64),
        recv=np.full(n, data.MISSING_TIME, dtype=np.int64),
        bid=np.full(n, np.nan, dtype=np.float64),
        ask=np.full(n, np.nan, dtype=np.float64),
        bid_sz=np.full(n, np.nan, dtype=np.float64),
        ask_sz=np.full(n, np.nan, dtype=np.float64),
        rt100=np.full(n, np.nan, dtype=np.float64),
        duplicates=0,
    )


def build_grid(rows: data.QuoteRows, day: dt.date) -> VenueGrid:
    """R1.5. The grid of one UTC day (N_TICKS ticks, start_ms = data.day_start_ms(day)). Index of a row:
    (t - start_ms) // TICK_MS. A row with an index outside [0, N_TICKS) or a t not divisible by TICK_MS is a
    ValueError (data.py has already dropped such rows). THE FIRST ROW IN ARRAY ORDER claims its tick, also when it
    is not present and a later row of the same tick is: use np.unique(index, return_index=True), which returns the
    first occurrence. duplicates = len(rows.t) - number of claimed ticks. For a claimed tick: st, exch, recv and
    present come from the claiming row; bid, ask, bid_sz, ask_sz and rt100 come from the claiming row when it is
    present and are NaN otherwise (the row arrays are already NaN there, copy them as they are)."""
    start_ms = data.day_start_ms(day)
    n_rows = len(rows.t)
    if n_rows > 0:
        if np.any(rows.t % lock.TICK_MS != 0):
            raise ValueError("row t not divisible by TICK_MS")
        idx = (rows.t - start_ms) // lock.TICK_MS
        if np.any((idx < 0) | (idx >= N_TICKS)):
            raise ValueError("row index outside [0, N_TICKS)")
        unique_idx, first_idx = np.unique(idx, return_index=True)
        duplicates = int(n_rows - len(unique_idx))
    else:
        unique_idx = np.empty(0, dtype=np.int64)
        first_idx = np.empty(0, dtype=np.int64)
        duplicates = 0

    grid = empty_grid(start_ms, N_TICKS)
    grid.claimed[unique_idx] = True
    grid.present[unique_idx] = rows.present[first_idx]
    grid.st[unique_idx] = rows.st[first_idx]
    grid.exch[unique_idx] = rows.exch[first_idx]
    grid.recv[unique_idx] = rows.recv[first_idx]
    grid.bid[unique_idx] = rows.bid[first_idx]
    grid.ask[unique_idx] = rows.ask[first_idx]
    grid.bid_sz[unique_idx] = rows.bid_sz[first_idx]
    grid.ask_sz[unique_idx] = rows.ask_sz[first_idx]
    grid.rt100[unique_idx] = rows.rt100[first_idx]
    grid.duplicates = duplicates
    return grid


def concat(parts: list[VenueGrid]) -> VenueGrid:
    """Joins grids that follow one another in time (each part's start_ms must equal the previous part's start_ms +
    100 x its length, otherwise ValueError; an empty list is a ValueError). duplicates is the sum."""
    if not parts:
        raise ValueError("parts list cannot be empty")
    for i in range(1, len(parts)):
        prev = parts[i - 1]
        expected_start = prev.start_ms + lock.TICK_MS * len(prev)
        if parts[i].start_ms != expected_start:
            raise ValueError(f"part {i} start_ms {parts[i].start_ms} does not equal expected start_ms {expected_start}")
    return VenueGrid(
        start_ms=parts[0].start_ms,
        claimed=np.concatenate([p.claimed for p in parts]),
        present=np.concatenate([p.present for p in parts]),
        st=np.concatenate([p.st for p in parts]),
        exch=np.concatenate([p.exch for p in parts]),
        recv=np.concatenate([p.recv for p in parts]),
        bid=np.concatenate([p.bid for p in parts]),
        ask=np.concatenate([p.ask for p in parts]),
        bid_sz=np.concatenate([p.bid_sz for p in parts]),
        ask_sz=np.concatenate([p.ask_sz for p in parts]),
        rt100=np.concatenate([p.rt100 for p in parts]),
        duplicates=sum(p.duplicates for p in parts),
    )


def tail(g: VenueGrid, n: int) -> VenueGrid:
    """The last n ticks (n <= len(g), n >= 0), duplicates 0."""
    total = len(g)
    if n < 0 or n > total:
        raise ValueError(f"n ({n}) must be in [0, {total}]")
    start_idx = total - n
    start_ms = g.start_ms + start_idx * lock.TICK_MS
    return VenueGrid(
        start_ms=start_ms,
        claimed=g.claimed[start_idx:],
        present=g.present[start_idx:],
        st=g.st[start_idx:],
        exch=g.exch[start_idx:],
        recv=g.recv[start_idx:],
        bid=g.bid[start_idx:],
        ask=g.ask[start_idx:],
        bid_sz=g.bid_sz[start_idx:],
        ask_sz=g.ask_sz[start_idx:],
        rt100=g.rt100[start_idx:],
        duplicates=0,
    )


def head(g: VenueGrid, n: int) -> VenueGrid:
    """The first n ticks, duplicates 0."""
    total = len(g)
    if n < 0 or n > total:
        raise ValueError(f"n ({n}) must be in [0, {total}]")
    return VenueGrid(
        start_ms=g.start_ms,
        claimed=g.claimed[:n],
        present=g.present[:n],
        st=g.st[:n],
        exch=g.exch[:n],
        recv=g.recv[:n],
        bid=g.bid[:n],
        ask=g.ask[:n],
        bid_sz=g.bid_sz[:n],
        ask_sz=g.ask_sz[:n],
        rt100=g.rt100[:n],
        duplicates=0,
    )


def last_present(present: np.ndarray) -> np.ndarray:
    """int64 array: for each index i the largest j <= i with present[j], and -1 when there is none.
    np.maximum.accumulate(np.where(present, np.arange(len(present)), -1))."""
    n = len(present)
    if n == 0:
        return np.empty(0, dtype=np.int64)
    idx = np.where(present, np.arange(n, dtype=np.int64), np.int64(-1))
    return np.maximum.accumulate(idx)


def state_index(present: np.ndarray) -> np.ndarray:
    """R1.6. int64 array: for each index i the index of the state at tick i, which is last_present(present)[i] when
    i - that index <= CARRY_TICKS, and -1 otherwise (also -1 when there is none). Both ends of [u - CARRY_MS, u]
    are inclusive, so the candidates are i, i - 1 and i - 2. Nothing before index 0 exists."""
    n = len(present)
    if n == 0:
        return np.empty(0, dtype=np.int64)
    lp = last_present(present)
    idx = np.arange(n, dtype=np.int64)
    valid = (lp >= 0) & (idx - lp <= CARRY_TICKS)
    return np.where(valid, lp, np.int64(-1))
