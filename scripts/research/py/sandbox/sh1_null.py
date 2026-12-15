"""The registered null of study SH1, `joint-sign-flip-keep-drift`. SANDBOX, exploration, no claim.

It is T1's joint sign surrogate (`surrogates.joint_sign_surrogates`) with one change: the sign of a bar turns the bar's
log return around the coin's own mean log return m' and not around zero. Every coin's log return r of a bar becomes
m' + s * (r - m'), with one random sign s per bar position of the common calendar for all coins, and m' the coin's mean
log return of a bar over the bars from its first bar that is not kept unchanged (every such bar, whatever sign it
drew, so m' does not depend on the draw). Open, high and low are rebuilt as `joint_sign_surrogates` rebuilds them, the
taker-buy volume of a flipped bar becomes the bar's volume less itself, and the first index `from_idx` works as it does
there: bars before it are returned unchanged, the closes after it chain from the coin's last real close before it, and
m' is taken over the bars from it on only (study brief SH1, sections "Figures and nulls" and "Built so that a sealed
read can reuse it", brief 57b).

The signs are drawn exactly as the sign null draws them (one call for the whole calendar), so for one generator state
the two nulls flip the same bars. This module draws no seed of its own and reads no file: the study passes its
generator in.
"""

from __future__ import annotations

import math
from typing import Literal, overload

import numpy as np
import pandas as pd

from sandbox import surrogates
from sandbox.bars import BAR_COLUMNS
from sandbox.surrogates import BarSource, calendar_positions

NULL_NAME = "joint-sign-flip-keep-drift"

__all__ = ["NULL_NAME", "joint_keep_drift_surrogates", "keep_drift_closes"]


def keep_drift_closes(closes: object, signs: object, prefix: object) -> tuple[np.ndarray, float]:
    """The new closes of a coin and its m', the one place where the keep-drift change lives.

    The first `prefix` closes are returned as given. For the bars from `prefix` on, r is the log return of a bar from
    the coin's own previous bar (also across a gap), m' is the mean of those r, and the new log returns are
    `m' + signs * (r - m')`, chained from the last unchanged close in bar order with `previous * math.exp(log_return)`
    as `surrogates._signed` chains them. `signs` has one value per bar, each +1.0 or -1.0 from `prefix` on (its first
    `prefix` values are not read). With `prefix` equal to the number of closes a copy of the closes and `nan` come
    back.

    Refusals: a `prefix` that is a bool or not an integer is a `TypeError`. Closes that are not 1-D, not finite or not
    above 0, fewer than 2 closes, a `prefix` outside 1 to the number of closes, signs of another length and a sign
    that is not +1.0 or -1.0 from `prefix` on are each a `ValueError`.

    # CHOICE: the refusals are checked in this order: the type of `prefix`, the closes, the range of `prefix`, the
    # length of the signs, their values.
    """
    if isinstance(prefix, bool) or not isinstance(prefix, (int, np.integer)):
        raise TypeError(f"prefix must be an integer, got {type(prefix).__name__}")
    values = np.asarray(closes, dtype=np.float64)
    if values.ndim != 1:
        raise ValueError("closes must be a 1-D array")
    if values.size < 2:
        raise ValueError("closes must hold at least 2 values")
    if not np.isfinite(values).all() or not (values > 0.0).all():
        raise ValueError("closes must be finite and greater than 0")
    n = int(values.size)
    first = int(prefix)
    if not 1 <= first <= n:
        raise ValueError("prefix must be at least 1 and at most the number of closes")
    marks = np.asarray(signs, dtype=np.float64)
    if marks.shape != (n,):
        raise ValueError("signs must have one value per close")
    tail = marks[first:]
    if not ((tail == 1.0) | (tail == -1.0)).all():
        raise ValueError("every sign from prefix on must be +1.0 or -1.0")

    out = np.empty(n, dtype=np.float64)
    out[:first] = values[:first]
    if first == n:
        return out, math.nan
    returns = np.log(values[first:] / values[first - 1 : -1])
    drift = float(np.mean(returns))
    new_returns = (drift + marks[first:] * (returns - drift)).tolist()
    previous = float(values[first - 1])
    for t, log_return in enumerate(new_returns, start=first):
        previous = previous * math.exp(log_return)
        out[t] = previous
    return out, drift


def _keep_drift_bars(
    open_time: np.ndarray,
    values: dict[str, np.ndarray],
    signs: np.ndarray,
    prefix: int,
    kept: dict[str, np.ndarray] | None,
) -> pd.DataFrame:
    """The bars of one coin as `surrogates._signed` builds them, with the closes of `keep_drift_closes`."""
    closes = values["close"]
    n = len(closes)
    out_close, _drift = keep_drift_closes(closes, signs, prefix)
    flipped = signs[prefix:] < 0.0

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
        columns[column] = surrogates._unrebuilt(n, prefix, kept, column)
    return pd.DataFrame({column: columns[column] for column in BAR_COLUMNS})


@overload
def joint_keep_drift_surrogates(
    frames: dict[str, pd.DataFrame],
    interval_ms: int,
    rng: np.random.Generator,
    from_idx: int = 1,
    *,
    with_source: Literal[False] = False,
) -> dict[str, pd.DataFrame]: ...


@overload
def joint_keep_drift_surrogates(
    frames: dict[str, pd.DataFrame],
    interval_ms: int,
    rng: np.random.Generator,
    from_idx: int = 1,
    *,
    with_source: Literal[True],
) -> tuple[dict[str, pd.DataFrame], dict[str, BarSource]]: ...


def joint_keep_drift_surrogates(
    frames: dict[str, pd.DataFrame],
    interval_ms: int,
    rng: np.random.Generator,
    from_idx: int = 1,
    *,
    with_source: bool = False,
) -> dict[str, pd.DataFrame] | tuple[dict[str, pd.DataFrame], dict[str, BarSource]]:
    """One draw of the registered null for every symbol, with the arguments, refusals and return forms of
    `surrogates.joint_sign_surrogates`.

    The signs are drawn as the sign null draws them: one call `rng.integers(0, 2, size=size)` for the whole common
    calendar, +1 where the draw is 1 and -1 elsewhere, then +1 at every position below `from_idx`. A bar keeps its open
    time, volume and the size of its deviation from the coin's mean log return m', and the sign multiplies that
    deviation (see `keep_drift_closes`). A flipped bar is one whose sign is negative. A coin with no bar from `from_idx`
    on is returned as given in every rebuilt column with no bar flipped, and its m' is not computed.

    # CHOICE: the private helpers `_bar_arrays`, `_span_arguments`, `_check_from_idx` and `_unrebuilt` of
    # `surrogates` are called and not copied (brief 57b, N6), so the two nulls agree on the calendar, the prefix and the
    # unrebuilt columns by construction. `_signed` itself is not called, because its return formula is what changes.
    """
    if not isinstance(rng, np.random.Generator):
        raise TypeError(f"rng must be a numpy.random.Generator, got {type(rng).__name__}")
    if not isinstance(with_source, bool):
        raise TypeError(f"with_source must be a Python bool, got {type(with_source).__name__}")
    if not frames:
        raise ValueError("frames must not be empty")

    symbols = sorted(frames)
    arrays = {symbol: surrogates._bar_arrays(symbol, frames[symbol]) for symbol in symbols}
    start_ms = min(int(times.min()) for times, _ in arrays.values())
    positions = {symbol: calendar_positions(arrays[symbol][0], start_ms, interval_ms) for symbol in symbols}
    size = 1 + max(int(own[-1]) for own in positions.values())

    from_idx = surrogates._check_from_idx(from_idx, size)

    signs = np.where(rng.integers(0, 2, size=size) == 1, 1.0, -1.0)
    signs[:from_idx] = 1.0
    out: dict[str, pd.DataFrame] = {}
    sources: dict[str, BarSource] = {}
    for symbol in symbols:
        prefix, kept = surrogates._span_arguments(positions[symbol], frames[symbol], from_idx)
        own_signs = signs[positions[symbol]]
        out[symbol] = _keep_drift_bars(arrays[symbol][0], arrays[symbol][1], own_signs, prefix, kept)
        if with_source:
            n_bars = len(arrays[symbol][0])
            flipped = np.zeros(n_bars, dtype=np.bool_)
            flipped[prefix:] = own_signs[prefix:] < 0.0
            sources[symbol] = BarSource(index=np.arange(n_bars, dtype=np.int64), flipped=flipped)
    if with_source:
        return out, sources
    return out
