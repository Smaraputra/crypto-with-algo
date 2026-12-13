"""Surrogate bar series that keep the co-movement of several coins. SANDBOX, exploration, no claim.

Study brief M1, clarifications 4, 23 and 25. Each bar is one row: its close to close log return, its open, high
and low as ratios to its own close, its volume and its taker buy volume. Two surrogates, each one draw for every
coin. The joint block shuffle takes ONE block order over the calendar the coins share and applies it to every
coin. The joint sign surrogate takes ONE random sign per calendar position and gives it to every coin that has a
bar there.

Both draws take `from_idx`, a calendar position (position 0 is the earliest open time of any coin, one position per
bar interval). The default 1 is the draw as it has always been. A larger value keeps every bar of a coin at a
calendar position below `from_idx` exactly as given, and shuffles or signs only the returns at positions
`from_idx` and later, chained from the coin's last real close before `from_idx`. A later study uses this to
null-test a span of the history only (brief T1, "Built so that a sealed read can reuse it").

Both draws also take the keyword-only argument `with_source` (brief AB1, "The profile travels with its bar"). The
default False is the draw as it was before the argument existed: the same return value, byte for byte, and the same
draws from the generator. With True each draw also returns a `BarSource` by symbol: for every bar of that symbol's
surrogate, the row of the input frame it was rebuilt from and whether the sign surrogate mirrored it. The frames, the
block usage and the draws from the generator are the same with True as with False.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal, overload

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


@dataclass(frozen=True)
class BarSource:
    """Where each bar of one symbol's surrogate came from."""

    index: np.ndarray  # (n_out,) int64: row of the input frame the surrogate bar was rebuilt from
    flipped: np.ndarray  # (n_out,) bool: True where the sign surrogate mirrored the bar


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


def _extra_columns(frame: pd.DataFrame) -> dict[str, np.ndarray]:
    """The two columns no surrogate rebuilds, as floats, for the bars a surrogate with `from_idx` > 1 keeps."""
    return {column: frame[column].to_numpy(dtype=np.float64, na_value=np.nan) for column in ("quoteVolume", "trades")}


def _span_arguments(own: np.ndarray, frame: pd.DataFrame, from_idx: int) -> tuple[int, dict[str, np.ndarray] | None]:
    """How many leading bars a coin keeps unchanged, and the values of its two unrebuilt columns for them.

    The leading bars are those at a calendar position below `from_idx`, and at least the first bar: a coin with no
    bar there (a late listing) keeps its first bar, as a coin does at its own position 0 in the default draw. At
    `from_idx` 1 the unrebuilt columns are NaN, as they have always been (None); a larger value keeps them as given.
    """
    # CHOICE: from_idx == 1 keeps the present NaN in quoteVolume and trades of bar 0 (the default must be
    # byte-identical to the present code), a larger from_idx keeps them as given so the prefix is the input.
    # CHOICE: a coin with no bar below from_idx keeps its first bar, the present rule at its own position 0.
    prefix = max(int(np.searchsorted(own, from_idx, side="left")), 1)
    return prefix, (None if from_idx == 1 else _extra_columns(frame))


def _unrebuilt(n: int, prefix: int, kept: dict[str, np.ndarray] | None, column: str) -> np.ndarray:
    """A column no surrogate rebuilds: NaN, but the first `prefix` bars as given when `kept` is set."""
    out = np.full(n, np.nan, dtype=np.float64)
    if kept is not None:
        out[:prefix] = kept[column][:prefix]
    return out


def _rebuild(
    open_time: np.ndarray,
    values: dict[str, np.ndarray],
    picked: np.ndarray,
    prefix: int = 1,
    kept: dict[str, np.ndarray] | None = None,
) -> pd.DataFrame:
    """The first `prefix` bars unchanged, then one bar per picked row (a bar index >= prefix) chained from the last
    unchanged close, as `measures.surrogate_bars` does for `prefix` 1."""
    closes = values["close"]
    n = prefix + len(picked)
    log_returns = np.log(closes[1:] / closes[:-1])[picked - 1].tolist()

    out_close = np.empty(n, dtype=np.float64)
    out_close[:prefix] = closes[:prefix]
    previous = float(closes[prefix - 1])
    for t, log_return in enumerate(log_returns, start=prefix):
        previous = previous * math.exp(log_return)
        out_close[t] = previous

    columns: dict[str, np.ndarray] = {"openTime": open_time[:n].copy(), "close": out_close}
    for column in ("open", "high", "low"):
        rebuilt = np.empty(n, dtype=np.float64)
        rebuilt[:prefix] = values[column][:prefix]
        rebuilt[prefix:] = out_close[prefix:] * (values[column][picked] / closes[picked])
        columns[column] = rebuilt
    for column in ("volume", "takerBuyVolume"):
        columns[column] = np.concatenate((values[column][:prefix], values[column][picked]))
    for column in ("quoteVolume", "trades"):
        columns[column] = _unrebuilt(n, prefix, kept, column)
    return pd.DataFrame({column: columns[column] for column in BAR_COLUMNS})


def _check_from_idx(from_idx: object, size: int) -> int:
    """`from_idx` as an int, refused unless it is an integer from 1 to size - 1 (no value of the data is named)."""
    # CHOICE: a bool or a float is a TypeError (as a bad rng is), an integer outside 1 .. size - 1 a ValueError.
    if isinstance(from_idx, bool) or not isinstance(from_idx, (int, np.integer)):
        raise TypeError(f"from_idx must be an integer, got {type(from_idx).__name__}")
    if not 1 <= int(from_idx) <= size - 1:
        raise ValueError("from_idx must be at least 1 and at most the last position of the common calendar")
    return int(from_idx)


@overload
def joint_surrogates(
    frames: dict[str, pd.DataFrame],
    interval_ms: int,
    block_len: int,
    rng: np.random.Generator,
    from_idx: int = 1,
    *,
    with_source: Literal[False] = False,
) -> tuple[dict[str, pd.DataFrame], dict[str, BlockUsage]]: ...


@overload
def joint_surrogates(
    frames: dict[str, pd.DataFrame],
    interval_ms: int,
    block_len: int,
    rng: np.random.Generator,
    from_idx: int = 1,
    *,
    with_source: Literal[True],
) -> tuple[dict[str, pd.DataFrame], dict[str, BlockUsage], dict[str, BarSource]]: ...


def joint_surrogates(
    frames: dict[str, pd.DataFrame],
    interval_ms: int,
    block_len: int,
    rng: np.random.Generator,
    from_idx: int = 1,
    *,
    with_source: bool = False,
) -> (
    tuple[dict[str, pd.DataFrame], dict[str, BlockUsage]]
    | tuple[dict[str, pd.DataFrame], dict[str, BlockUsage], dict[str, BarSource]]
):
    """One surrogate draw for every symbol from one block order over their common calendar.

    A symbol uses a block only when it has a return (this bar and the one before it) at every position of the
    block, so a coin listed later, or one with a gap, comes out shorter than its real series. Returns the
    surrogate bars and the block usage, both by symbol, so that a study can report the share of blocks skipped.

    `from_idx` is a calendar position from 1 to the last position of the common calendar. Only the returns at the
    positions `from_idx` .. size - 1 are shuffled: the blocks lie over those positions only and `BlockUsage` counts
    them. A bar at a position below `from_idx` is returned unchanged (a coin with none keeps its first bar, as a coin
    does at its own position 0 today), and the rebuilt bars chain from the coin's last real close before it. The
    default 1 is the draw as it was before the argument existed: the same bars, the same usage, the same two draws
    (the offset, then the order of the blocks), the position 0 having no return.

    `with_source` True returns a third value, `sources`: by symbol a `BarSource` whose `index` is, for each bar of the
    symbol's surrogate, the row of its input frame the bar was rebuilt from (the bar's own row for the first
    `prefix` bars, the picked row after them), and whose `flipped` is all False. The frames and the usage are the
    same as with False.
    """
    if not isinstance(rng, np.random.Generator):
        raise TypeError(f"rng must be a numpy.random.Generator, got {type(rng).__name__}")
    # CHOICE: with_source must be a Python bool (np.True_, 1, 0, None and strings are a TypeError), refused here
    # before the generator is touched, as a bad rng is.
    if not isinstance(with_source, bool):
        raise TypeError(f"with_source must be a Python bool, got {type(with_source).__name__}")
    if not frames:
        raise ValueError("frames must not be empty")

    symbols = sorted(frames)
    arrays = {symbol: _bar_arrays(symbol, frames[symbol]) for symbol in symbols}
    start_ms = min(int(times.min()) for times, _ in arrays.values())
    positions = {symbol: calendar_positions(arrays[symbol][0], start_ms, interval_ms) for symbol in symbols}
    size = 1 + max(int(own[-1]) for own in positions.values())

    from_idx = _check_from_idx(from_idx, size)

    # Calendar position 0 has no bar before it, so the blocks cover the return positions from_idx .. size - 1
    # (1 .. size - 1 by default). A block holding position 0 would be skipped by every coin. For one coin without
    # gaps and from_idx 1 this is the draw of measures.surrogate_bars.
    blocks = block_order(size - from_idx, block_len, rng)
    order = np.concatenate(blocks) + from_idx
    lengths = np.array([len(block) for block in blocks], dtype=np.int64)
    starts = np.concatenate((np.zeros(1, dtype=np.int64), np.cumsum(lengths)[:-1]))

    out: dict[str, pd.DataFrame] = {}
    usage: dict[str, BlockUsage] = {}
    sources: dict[str, BarSource] = {}
    for symbol in symbols:
        times, values = arrays[symbol]
        own = positions[symbol]
        bar_at = np.full(size, -1, dtype=np.int64)
        follows = np.flatnonzero(np.diff(own) == 1) + 1
        bar_at[own[follows]] = follows
        drawn = bar_at[order]
        covered = np.minimum.reduceat(drawn, starts) >= 0
        prefix, kept = _span_arguments(own, frames[symbol], from_idx)
        out[symbol] = _rebuild(times, values, drawn[np.repeat(covered, lengths)], prefix, kept)
        usage[symbol] = BlockUsage(blocks_total=len(blocks), blocks_used=int(covered.sum()))
        if with_source:
            # The rows `_rebuild` was given as `picked`, again from the same arrays (no draw is made here).
            picked = drawn[np.repeat(covered, lengths)]
            index = np.concatenate((np.arange(prefix, dtype=np.int64), picked))
            sources[symbol] = BarSource(index=index, flipped=np.zeros(len(index), dtype=np.bool_))
    if with_source:
        return out, usage, sources
    return out, usage


def _signed(
    open_time: np.ndarray,
    values: dict[str, np.ndarray],
    signs: np.ndarray,
    prefix: int = 1,
    kept: dict[str, np.ndarray] | None = None,
) -> pd.DataFrame:
    """The first `prefix` bars unchanged, then each bar with its return times its sign, a flipped bar mirrored about
    the last close and the first of them chained from the last unchanged close."""
    closes = values["close"]
    n = len(closes)
    flipped = signs[prefix:] < 0.0
    log_returns = (np.log(closes[prefix:] / closes[prefix - 1 : -1]) * signs[prefix:]).tolist()

    out_close = np.empty(n, dtype=np.float64)
    out_close[:prefix] = closes[:prefix]
    previous = float(closes[prefix - 1])
    for t, log_return in enumerate(log_returns, start=prefix):
        previous = previous * math.exp(log_return)
        out_close[t] = previous

    columns: dict[str, np.ndarray] = {"openTime": open_time.copy(), "close": out_close}
    # A mirrored bar swaps the roles of its low and its high: the new high ratio is close / low.
    for column, mirror in (("open", "open"), ("high", "low"), ("low", "high")):
        rebuilt = np.empty(n, dtype=np.float64)
        rebuilt[:prefix] = values[column][:prefix]
        ratio = np.where(flipped, closes[prefix:] / values[mirror][prefix:], values[column][prefix:] / closes[prefix:])
        rebuilt[prefix:] = out_close[prefix:] * ratio
        columns[column] = rebuilt
    taker = values["takerBuyVolume"].copy()
    taker[prefix:] = np.where(flipped, values["volume"][prefix:] - taker[prefix:], taker[prefix:])
    columns["volume"] = values["volume"].copy()
    columns["takerBuyVolume"] = taker
    for column in ("quoteVolume", "trades"):
        columns[column] = _unrebuilt(n, prefix, kept, column)
    return pd.DataFrame({column: columns[column] for column in BAR_COLUMNS})


@overload
def joint_sign_surrogates(
    frames: dict[str, pd.DataFrame],
    interval_ms: int,
    rng: np.random.Generator,
    from_idx: int = 1,
    *,
    with_source: Literal[False] = False,
) -> dict[str, pd.DataFrame]: ...


@overload
def joint_sign_surrogates(
    frames: dict[str, pd.DataFrame],
    interval_ms: int,
    rng: np.random.Generator,
    from_idx: int = 1,
    *,
    with_source: Literal[True],
) -> tuple[dict[str, pd.DataFrame], dict[str, BarSource]]: ...


def joint_sign_surrogates(
    frames: dict[str, pd.DataFrame],
    interval_ms: int,
    rng: np.random.Generator,
    from_idx: int = 1,
    *,
    with_source: bool = False,
) -> dict[str, pd.DataFrame] | tuple[dict[str, pd.DataFrame], dict[str, BarSource]]:
    """One surrogate draw for every symbol from one random sign per calendar position.

    Every coin with a bar at a position gets that position's sign. A bar keeps its open time and the size of its
    close to close return (from the coin's previous bar, also across a gap), and the sign multiplies the return.
    No block is skipped and no bar is dropped, so each surrogate coin has the bars of its real series. The signs
    are drawn for the whole calendar in one call, so a draw does not depend on which coins are given.

    `from_idx` is a calendar position from 1 to the last position of the common calendar. The signs are still drawn
    for the whole calendar in that one call (so the draw does not depend on `from_idx`), and the positions below
    `from_idx` get the sign +1: a bar there is returned exactly as given (a coin with none keeps its first bar, as a
    coin does at its own position 0 today). From `from_idx` on a bar is signed as above, the first of them chained
    from the coin's last real close before it. The default 1 is the draw as it was before the argument existed.

    `with_source` True returns the pair (bars, sources), `sources` being by symbol a `BarSource` whose `index` is
    `arange(n)` (each bar keeps its own row) and whose `flipped` is True for the bars from the symbol's `prefix` on
    that were mirrored (their sign is negative) and False before. The frames are the same as with False.
    """
    if not isinstance(rng, np.random.Generator):
        raise TypeError(f"rng must be a numpy.random.Generator, got {type(rng).__name__}")
    # CHOICE: with_source must be a Python bool (np.True_, 1, 0, None and strings are a TypeError), refused here
    # before the generator is touched, as a bad rng is.
    if not isinstance(with_source, bool):
        raise TypeError(f"with_source must be a Python bool, got {type(with_source).__name__}")
    if not frames:
        raise ValueError("frames must not be empty")

    symbols = sorted(frames)
    arrays = {symbol: _bar_arrays(symbol, frames[symbol]) for symbol in symbols}
    start_ms = min(int(times.min()) for times, _ in arrays.values())
    positions = {symbol: calendar_positions(arrays[symbol][0], start_ms, interval_ms) for symbol in symbols}
    size = 1 + max(int(own[-1]) for own in positions.values())

    from_idx = _check_from_idx(from_idx, size)

    # The sign at position 0 is drawn and never used: no coin has a return there. The size of the draw does not
    # depend on from_idx, so the stream of the default draw is unchanged.
    signs = np.where(rng.integers(0, 2, size=size) == 1, 1.0, -1.0)
    # CHOICE: the sign +1 below from_idx is set here as the brief says, though the kept prefix of each coin already
    # makes it unused (a bar below from_idx is copied, not chained), so it is a second guard and not the mechanism.
    signs[:from_idx] = 1.0
    out: dict[str, pd.DataFrame] = {}
    sources: dict[str, BarSource] = {}
    for symbol in symbols:
        prefix, kept = _span_arguments(positions[symbol], frames[symbol], from_idx)
        out[symbol] = _signed(arrays[symbol][0], arrays[symbol][1], signs[positions[symbol]], prefix, kept)
        if with_source:
            # The boolean `_signed` computes as `signs[prefix:] < 0.0`, from the same signs, for the bars after the
            # prefix.
            n_bars = len(arrays[symbol][0])
            flipped = np.zeros(n_bars, dtype=np.bool_)
            flipped[prefix:] = signs[positions[symbol]][prefix:] < 0.0
            sources[symbol] = BarSource(index=np.arange(n_bars, dtype=np.int64), flipped=flipped)
    if with_source:
        return out, sources
    return out
