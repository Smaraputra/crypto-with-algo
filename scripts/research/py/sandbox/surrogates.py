"""Surrogate bar series that keep the co-movement of several coins. SANDBOX, exploration, no claim.

Study brief M1, clarifications 4, 23 and 25. Each bar is one row: its close to close log return, its open, high
and low as ratios to its own close, its volume and its taker buy volume. Two surrogates, each one draw for every
coin. The joint block shuffle takes ONE block order over the calendar the coins share and applies it to every
coin. The joint sign surrogate takes ONE random sign per calendar position and gives it to every coin that has a
bar there.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from sandbox.bars import BAR_COLUMNS

BLOCK_BARS = {"1h": 24, "4h": 6, "1d": 5, "1w": 4}

_PRICE_COLUMNS = ("open", "high", "low", "close")
_VALUE_COLUMNS = (*_PRICE_COLUMNS, "volume", "takerBuyVolume")


@dataclass(frozen=True)
class BlockUsage:
    """The blocks of one draw, and how many of them one symbol covered and so used."""

    blocks_total: int
    blocks_used: int


def block_order(n: int, block_len: int, rng: np.random.Generator) -> list[np.ndarray]:
    """Blocks of the positions 0 .. n - 1 in the order `r4.stats.circular_block_shuffle` concatenates them."""
    if block_len <= 0:
        raise ValueError(f"block_len must be positive, got {block_len}")
    if n < 0:
        raise ValueError(f"n must be >= 0, got {n}")
    positions = np.arange(n, dtype=np.int64)
    if n <= 1:
        return [positions]
    # The same draws in the same order as circular_block_shuffle: the offset, then the order of the blocks.
    offset = int(rng.integers(0, n))
    rotated = np.roll(positions, offset)
    blocks = [rotated[i : i + block_len] for i in range(0, n, block_len)]
    return [blocks[p] for p in rng.permutation(len(blocks))]


def calendar_positions(open_time: np.ndarray, start_ms: int, interval_ms: int) -> np.ndarray:
    """Positions of bar open times on the grid that starts at start_ms with step interval_ms."""
    if interval_ms <= 0:
        raise ValueError(f"interval_ms must be positive, got {interval_ms}")
    times = np.asarray(open_time)
    if times.ndim != 1 or not np.issubdtype(times.dtype, np.integer):
        raise ValueError("open_time must be a 1-D integer array")
    offsets = times.astype(np.int64) - np.int64(start_ms)
    if (offsets < 0).any():
        raise ValueError("open_time has a value before start_ms")
    if (offsets % interval_ms != 0).any():
        raise ValueError("open_time has a value off the interval grid")
    positions = offsets // interval_ms
    if (np.diff(positions) <= 0).any():
        raise ValueError("open_time must be strictly increasing")
    return positions


def _bar_arrays(symbol: str, frame: pd.DataFrame) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """Validate one symbol's bars and return its open times and the columns a surrogate rebuilds."""
    missing = [column for column in BAR_COLUMNS if column not in frame.columns]
    if missing:
        raise ValueError(f"{symbol}: bars missing required columns: {missing}")
    if len(frame) < 2:
        raise ValueError(f"{symbol}: bars must have at least 2 rows")
    times = frame["openTime"]
    if not pd.api.types.is_integer_dtype(times.dtype) or times.isna().any():
        raise ValueError(f"{symbol}: openTime must be integers without missing values")

    values: dict[str, np.ndarray] = {}
    for column in _VALUE_COLUMNS:
        series = frame[column]
        if pd.api.types.is_bool_dtype(series.dtype) or not pd.api.types.is_numeric_dtype(series.dtype):
            raise ValueError(f"{symbol}: {column} must have numeric dtype")
        values[column] = series.to_numpy(dtype=np.float64, na_value=np.nan)
    for column in _PRICE_COLUMNS:
        if not np.isfinite(values[column]).all() or not (values[column] > 0.0).all():
            raise ValueError(f"{symbol}: {column} must be finite and greater than 0")
    return times.to_numpy(dtype=np.int64), values


def _rebuild(open_time: np.ndarray, values: dict[str, np.ndarray], picked: np.ndarray) -> pd.DataFrame:
    """Bar 0 unchanged, then one bar per picked row (a bar index >= 1), as `measures.surrogate_bars` does."""
    closes = values["close"]
    n = 1 + len(picked)
    log_returns = np.log(closes[1:] / closes[:-1])[picked - 1].tolist()

    out_close = np.empty(n, dtype=np.float64)
    out_close[0] = closes[0]
    previous = float(closes[0])
    for t, log_return in enumerate(log_returns, start=1):
        previous = previous * math.exp(log_return)
        out_close[t] = previous

    columns: dict[str, np.ndarray] = {"openTime": open_time[:n].copy(), "close": out_close}
    for column in ("open", "high", "low"):
        rebuilt = np.empty(n, dtype=np.float64)
        rebuilt[0] = values[column][0]
        rebuilt[1:] = out_close[1:] * (values[column][picked] / closes[picked])
        columns[column] = rebuilt
    for column in ("volume", "takerBuyVolume"):
        columns[column] = np.concatenate((values[column][:1], values[column][picked]))
    for column in ("quoteVolume", "trades"):
        columns[column] = np.full(n, np.nan, dtype=np.float64)
    return pd.DataFrame({column: columns[column] for column in BAR_COLUMNS})


def joint_surrogates(
    frames: dict[str, pd.DataFrame],
    interval_ms: int,
    block_len: int,
    rng: np.random.Generator,
) -> tuple[dict[str, pd.DataFrame], dict[str, BlockUsage]]:
    """One surrogate draw for every symbol from one block order over their common calendar.

    A symbol uses a block only when it has a return (this bar and the one before it) at every position of the
    block, so a coin listed later, or one with a gap, comes out shorter than its real series. Returns the
    surrogate bars and the block usage, both by symbol, so that a study can report the share of blocks skipped.
    """
    if not isinstance(rng, np.random.Generator):
        raise TypeError(f"rng must be a numpy.random.Generator, got {type(rng).__name__}")
    if not frames:
        raise ValueError("frames must not be empty")

    symbols = sorted(frames)
    arrays = {symbol: _bar_arrays(symbol, frames[symbol]) for symbol in symbols}
    start_ms = min(int(times.min()) for times, _ in arrays.values())
    positions = {symbol: calendar_positions(arrays[symbol][0], start_ms, interval_ms) for symbol in symbols}
    size = 1 + max(int(own[-1]) for own in positions.values())

    # Calendar position 0 has no bar before it, so the blocks cover the return positions 1 .. size - 1. A block
    # holding position 0 would be skipped by every coin. For one coin without gaps this is the draw of
    # measures.surrogate_bars.
    blocks = block_order(size - 1, block_len, rng)
    order = np.concatenate(blocks) + 1
    lengths = np.array([len(block) for block in blocks], dtype=np.int64)
    starts = np.concatenate((np.zeros(1, dtype=np.int64), np.cumsum(lengths)[:-1]))

    out: dict[str, pd.DataFrame] = {}
    usage: dict[str, BlockUsage] = {}
    for symbol in symbols:
        times, values = arrays[symbol]
        own = positions[symbol]
        bar_at = np.full(size, -1, dtype=np.int64)
        follows = np.flatnonzero(np.diff(own) == 1) + 1
        bar_at[own[follows]] = follows
        drawn = bar_at[order]
        covered = np.minimum.reduceat(drawn, starts) >= 0
        out[symbol] = _rebuild(times, values, drawn[np.repeat(covered, lengths)])
        usage[symbol] = BlockUsage(blocks_total=len(blocks), blocks_used=int(covered.sum()))
    return out, usage


def _signed(open_time: np.ndarray, values: dict[str, np.ndarray], signs: np.ndarray) -> pd.DataFrame:
    """Bar 0 unchanged, then each bar with its return times its sign, a flipped bar mirrored about the last close."""
    closes = values["close"]
    n = len(closes)
    flipped = signs[1:] < 0.0
    log_returns = (np.log(closes[1:] / closes[:-1]) * signs[1:]).tolist()

    out_close = np.empty(n, dtype=np.float64)
    out_close[0] = closes[0]
    previous = float(closes[0])
    for t, log_return in enumerate(log_returns, start=1):
        previous = previous * math.exp(log_return)
        out_close[t] = previous

    columns: dict[str, np.ndarray] = {"openTime": open_time.copy(), "close": out_close}
    # A mirrored bar swaps the roles of its low and its high: the new high ratio is close / low.
    for column, mirror in (("open", "open"), ("high", "low"), ("low", "high")):
        rebuilt = np.empty(n, dtype=np.float64)
        rebuilt[0] = values[column][0]
        ratio = np.where(flipped, closes[1:] / values[mirror][1:], values[column][1:] / closes[1:])
        rebuilt[1:] = out_close[1:] * ratio
        columns[column] = rebuilt
    taker = values["takerBuyVolume"].copy()
    taker[1:] = np.where(flipped, values["volume"][1:] - taker[1:], taker[1:])
    columns["volume"] = values["volume"].copy()
    columns["takerBuyVolume"] = taker
    for column in ("quoteVolume", "trades"):
        columns[column] = np.full(n, np.nan, dtype=np.float64)
    return pd.DataFrame({column: columns[column] for column in BAR_COLUMNS})


def joint_sign_surrogates(
    frames: dict[str, pd.DataFrame],
    interval_ms: int,
    rng: np.random.Generator,
) -> dict[str, pd.DataFrame]:
    """One surrogate draw for every symbol from one random sign per calendar position.

    Every coin with a bar at a position gets that position's sign. A bar keeps its open time and the size of its
    close to close return (from the coin's previous bar, also across a gap), and the sign multiplies the return.
    No block is skipped and no bar is dropped, so each surrogate coin has the bars of its real series. The signs
    are drawn for the whole calendar in one call, so a draw does not depend on which coins are given.
    """
    if not isinstance(rng, np.random.Generator):
        raise TypeError(f"rng must be a numpy.random.Generator, got {type(rng).__name__}")
    if not frames:
        raise ValueError("frames must not be empty")

    symbols = sorted(frames)
    arrays = {symbol: _bar_arrays(symbol, frames[symbol]) for symbol in symbols}
    start_ms = min(int(times.min()) for times, _ in arrays.values())
    positions = {symbol: calendar_positions(arrays[symbol][0], start_ms, interval_ms) for symbol in symbols}
    size = 1 + max(int(own[-1]) for own in positions.values())

    # The sign at position 0 is drawn and never used: no coin has a return there.
    signs = np.where(rng.integers(0, 2, size=size) == 1, 1.0, -1.0)
    return {symbol: _signed(arrays[symbol][0], arrays[symbol][1], signs[positions[symbol]]) for symbol in symbols}
