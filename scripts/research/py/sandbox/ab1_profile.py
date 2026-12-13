"""AB1's intrabar profile: where inside a bar the volume and the aggressive buying traded. SANDBOX, exploration, no
claim.

The study brief says what the profile is ("The intrabar profile (the new quantity)", `briefs/AB1-absorption-and-retest-
draft4.md`): for one cell bar (1h, 4h or 1d) with high H above low L, K = 48 buckets of equal width in log price between
ln L and ln H, and two arrays of 48, the volume and the taker-buy volume per bucket. Every sub-range (a minute, or
anything else the calibration feeds in) spreads its volume and taker-buy volume uniformly in log price over its own
range. The functions here build that profile, measure the volume beyond a level inside the bar, and mirror a profile the
way the sign null mirrors a bar.

Nothing here reads a return, a forward price or anything after the bar it describes, and nothing here scores a rule.
The only function that reaches a file is `load_minutes`, and it does so through `sandbox.pulls.load_bars`, which leaves
sealed files unopened and cuts the rows at the end of exploration.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from sandbox import pulls
from sandbox.bars import BAR_COLUMNS

if TYPE_CHECKING:
    from sandbox.pulls import Pull

K = 48
MINUTE_MS = 60_000
REASONS = ("missing_minutes", "bad_minute", "range_unequal", "volume_unequal", "flat")
VOLUME_REL_TOL = 1e-9

__all__ = [
    "K",
    "MINUTE_MS",
    "REASONS",
    "VOLUME_REL_TOL",
    "Profiles",
    "beyond",
    "beyond_many",
    "build_profiles",
    "load_minutes",
    "mirror",
    "profile_from_subranges",
]

_SIDES = ("up", "down")
_REASON_INDEX = {name: index for index, name in enumerate(REASONS)}


@dataclass(frozen=True)
class Profiles:
    """The profiles of the cell bars of one coin and one timeframe, in bar order.

    `volume` and `taker` are `(n, 48)` float64 arrays that hold NaN in the row of a bar that is not flow-usable.
    `usable` is `(n,)` bool. `reason` is `(n,)` int8: -1 where the bar is usable, else the index into `REASONS` of the
    first test the bar failed.
    """

    volume: np.ndarray
    taker: np.ndarray
    usable: np.ndarray
    reason: np.ndarray


def _numbers(values: object, name: str) -> np.ndarray:
    """`values` as a float64 array, or a ValueError that quotes no value."""
    try:
        return np.asarray(values, dtype=np.float64)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must hold numbers") from None


def _step(ln_low: np.ndarray | float, ln_high: np.ndarray | float) -> np.ndarray:
    """The bucket width in log price, one per bar."""
    return np.asarray((np.asarray(ln_high, dtype=np.float64) - np.asarray(ln_low, dtype=np.float64)) / K)


def _edges(ln_low: np.ndarray | float, ln_high: np.ndarray | float) -> np.ndarray:
    """The 49 bucket edges in log price, on the last axis: `ln L + k w` for k below 48 and `ln H` for k = 48.

    # CHOICE: the last edge is `ln H` itself and not `ln L + 48 w`, so that the edge of the top bucket is the bar's own
    # high and a sub-range that reaches the bar's high loses no volume to rounding of the edge.
    """
    low = np.asarray(ln_low, dtype=np.float64)
    high = np.asarray(ln_high, dtype=np.float64)
    step = _step(low, high)
    edges = low[..., None] + np.arange(K + 1, dtype=np.float64) * step[..., None]
    edges[..., K] = high
    return edges


def _bucket_index(ln_x: np.ndarray, ln_low: float, step: float) -> np.ndarray:
    """The bucket of a point in log price: `min(47, floor((ln x - ln L) / w))`, so a point exactly on an inner edge goes
    to the upper bucket and a point at `ln H` to bucket 47.

    # CHOICE: the index is also held at 0 from below. A point below the bar cannot reach here (the builder validates
    # that every sub-range lies inside the bar), so this only guards against a rounding of the logarithm.
    """
    index = np.floor((np.asarray(ln_x, dtype=np.float64) - ln_low) / step)
    return np.clip(index, 0, K - 1).astype(np.intp)


def _spread(
    sub_low: np.ndarray,
    sub_high: np.ndarray,
    sub_volume: np.ndarray,
    sub_taker: np.ndarray,
    low: float,
    high: float,
) -> tuple[np.ndarray, np.ndarray]:
    """The core of the builder for one bar, on arrays that were already validated. One code path for the public
    builder and for `build_profiles`, so that the two agree bit for bit.

    # CHOICE: a sub-range is a point when its range in log price is not above 0, not only when `high == low`, so that a
    # pair of prices one step apart whose logarithms are equal cannot divide by zero. It then goes to the bucket of its
    # `ln low`, as a point does.
    # CHOICE: the sum over sub-ranges is `numpy.sum` over axis 0 of the share-weighted rows, in sub-range order, and
    # not a matrix product, so that the order of the additions does not depend on a BLAS build.
    """
    ln_low = np.log(low)
    ln_high = np.log(high)
    step = _step(ln_low, ln_high)
    if not step > 0.0:
        raise ValueError("the range of the bar in log price is too narrow for 48 buckets")
    edges = _edges(ln_low, ln_high)
    start = np.log(sub_low)
    stop = np.log(sub_high)
    extent = stop - start
    is_point = ~(extent > 0.0)
    shares = np.minimum(stop[:, None], edges[None, 1:]) - np.maximum(start[:, None], edges[None, :-1])
    np.maximum(shares, 0.0, out=shares)
    shares /= np.where(is_point, 1.0, extent)[:, None]
    if is_point.any():
        rows = np.flatnonzero(is_point)
        shares[rows] = 0.0
        shares[rows, _bucket_index(start[rows], float(ln_low), float(step))] = 1.0
    return (sub_volume[:, None] * shares).sum(axis=0), (sub_taker[:, None] * shares).sum(axis=0)


def profile_from_subranges(
    sub_low: object,
    sub_high: object,
    sub_volume: object,
    sub_taker: object,
    low: float,
    high: float,
) -> tuple[np.ndarray, np.ndarray]:
    """The profile of one bar from sub-ranges `(low, high, volume, taker)`: two float64 arrays of 48, the volume and the
    taker-buy volume per bucket. Pure. SANDBOX, exploration, no claim.

    The sub-ranges are 1-D arrays of one length (it need not be 60, and they need not be minutes), every value finite,
    `0 < sub_low <= sub_high`, `sub_volume >= 0`, `0 <= sub_taker <= sub_volume`, and every sub-range inside
    `[low, high]` with `0 < low < high`. Anything else raises a ValueError whose message quotes no value. Nothing is
    renormalised: a sub-range's shares are its overlaps with the buckets divided by its own range, and a point puts all
    its volume into one bucket (see `_bucket_index`). An empty list of sub-ranges gives two arrays of zeros.

    # CHOICE: an empty list of sub-ranges is allowed and gives zeros, since no rule of the brief refuses it and a
    # calibration may feed a bar with no sub-range inside.
    """
    arrays = [
        _numbers(sub_low, "sub_low"),
        _numbers(sub_high, "sub_high"),
        _numbers(sub_volume, "sub_volume"),
        _numbers(sub_taker, "sub_taker"),
    ]
    if any(a.ndim != 1 for a in arrays):
        raise ValueError("the sub-range arrays must be 1-D")
    if len({a.shape for a in arrays}) != 1:
        raise ValueError("the four sub-range arrays must have one length")
    if np.ndim(low) != 0 or np.ndim(high) != 0:
        raise ValueError("low and high of the bar must be single numbers")
    lo, hi, vol, tak = arrays
    bar_low = float(_numbers(low, "low"))
    bar_high = float(_numbers(high, "high"))
    if not all(bool(np.isfinite(a).all()) for a in arrays) or not (np.isfinite(bar_low) and np.isfinite(bar_high)):
        raise ValueError("the sub-ranges and the bar's low and high must be finite")
    if not 0.0 < bar_low < bar_high:
        raise ValueError("the bar's low and high must satisfy 0 < low < high")
    if not ((lo > 0.0).all() and (lo <= hi).all()):
        raise ValueError("every sub-range must satisfy 0 < low <= high")
    if not (vol >= 0.0).all():
        raise ValueError("every sub-range volume must be at least 0")
    if not ((tak >= 0.0).all() and (tak <= vol).all()):
        raise ValueError("every sub-range taker-buy volume must lie between 0 and its volume")
    if not ((lo >= bar_low).all() and (hi <= bar_high).all()):
        raise ValueError("every sub-range must lie inside the bar's low and high")
    return _spread(lo, hi, vol, tak, bar_low, bar_high)


def _vector(values: object, name: str, *, integer: bool, length: int | None = None) -> np.ndarray:
    """A 1-D array of one kind: int64 for open times (an integer array only), float64 otherwise."""
    array = np.asarray(values)
    if array.ndim != 1:
        raise ValueError(f"{name} must be 1-D")
    if length is not None and array.shape[0] != length:
        raise ValueError(f"{name} must have the length of bar_open_time")
    if integer:
        if array.dtype.kind not in "iu":
            raise ValueError(f"{name} must hold integers")
        return array.astype(np.int64, copy=False)
    return _numbers(array, name)


def build_profiles(
    bar_open_time: object,
    bar_high: object,
    bar_low: object,
    bar_volume: object,
    step_ms: int,
    minutes: pd.DataFrame,
) -> Profiles:
    """The profiles of the cell bars of one coin and one timeframe. SANDBOX, exploration, no claim.

    The bars are arrays in bar order with strictly increasing open times (gaps allowed). `minutes` is the coin's 1m
    frame with every column of `sandbox.bars.BAR_COLUMNS` and strictly increasing `openTime`. The minutes of a bar with
    open time `t_j` are the 1m bars with `t_j <= open time < t_j + step_ms`. A bar is flow-usable when its minutes are
    exactly `step_ms / 60000` bars at `t_j + i * 60000`, every minute is sound, the largest minute high and the smallest
    minute low equal the bar's high and low exactly, the minute volumes sum to the bar's volume within `1e-9` relative
    (`numpy.sum`, in time order), and the bar has a range. The reason of a bar that is not is the first of `REASONS`
    that fails, in the order of `REASONS`. The profile of every usable bar is `profile_from_subranges` on its
    minutes, the same code path, so the two agree exactly.

    # CHOICE: `step_ms` may be any positive multiple of one minute (the study uses 3,600,000, 14,400,000 and
    # 86,400,000), so that small bars can be built by hand in tests.
    # CHOICE: a minute with a high below its low is a `bad_minute`, since `profile_from_subranges` would refuse it, and
    # the brief does not name it.
    # CHOICE: the minute's open and close must be finite and above 0 (the brief's wording), but are not required to
    # lie inside [low, high] and enter no figure here.
    # CHOICE: the work runs bar by bar over views of the minute arrays, so no array is larger than the minute columns
    # themselves (a coin has up to 2.7 million minutes, so about 22 MB per column).
    # CHOICE: a bar whose own high, low or volume is not a number fails by the same tests as any bar (a comparison with
    # NaN is a failure), and so reports `range_unequal` or `volume_unequal`.
    """
    if isinstance(step_ms, bool) or not isinstance(step_ms, int | np.integer):
        raise ValueError("step_ms must be an integer")
    step = int(step_ms)
    if step <= 0 or step % MINUTE_MS != 0:
        raise ValueError("step_ms must be a positive multiple of one minute")
    times = _vector(bar_open_time, "bar_open_time", integer=True)
    n = times.shape[0]
    high = _vector(bar_high, "bar_high", integer=False, length=n)
    low = _vector(bar_low, "bar_low", integer=False, length=n)
    volume_bar = _vector(bar_volume, "bar_volume", integer=False, length=n)
    if n > 1 and not (np.diff(times) > 0).all():
        raise ValueError("bar_open_time must be strictly increasing")
    if not isinstance(minutes, pd.DataFrame):
        raise ValueError("minutes must be a DataFrame")
    absent = [name for name in BAR_COLUMNS if name not in minutes.columns]
    if absent:
        raise ValueError(f"minutes is missing the columns {absent}")
    minute_time = _vector(minutes["openTime"].to_numpy(), "minutes openTime", integer=True)
    if minute_time.shape[0] > 1 and not (np.diff(minute_time) > 0).all():
        raise ValueError("minutes openTime must be strictly increasing")
    m_open, m_high, m_low, m_close, m_vol, m_tak = (
        _numbers(minutes[name].to_numpy(), f"minutes {name}")
        for name in ("open", "high", "low", "close", "volume", "takerBuyVolume")
    )

    with np.errstate(invalid="ignore"):
        prices_ok = np.isfinite(m_open) & np.isfinite(m_high) & np.isfinite(m_low) & np.isfinite(m_close)
        prices_ok &= (m_open > 0.0) & (m_high > 0.0) & (m_low > 0.0) & (m_close > 0.0) & (m_high >= m_low)
        flow_ok = np.isfinite(m_vol) & (m_vol >= 0.0) & np.isfinite(m_tak) & (m_tak >= 0.0) & (m_tak <= m_vol)
    minute_bad = ~(prices_ok & flow_ok)

    per_bar = step // MINUTE_MS
    grid = np.arange(per_bar, dtype=np.int64) * MINUTE_MS
    starts = np.searchsorted(minute_time, times, side="left")
    ends = np.searchsorted(minute_time, times + step, side="left")

    volume_out = np.full((n, K), np.nan, dtype=np.float64)
    taker_out = np.full((n, K), np.nan, dtype=np.float64)
    usable = np.zeros(n, dtype=bool)
    reason = np.full(n, -1, dtype=np.int8)

    for j in range(n):
        s = int(starts[j])
        e = int(ends[j])
        failed = None
        if e - s != per_bar or not np.array_equal(minute_time[s:e], times[j] + grid):
            failed = "missing_minutes"
        elif minute_bad[s:e].any():
            failed = "bad_minute"
        elif not (m_high[s:e].max() == high[j] and m_low[s:e].min() == low[j]):
            failed = "range_unequal"
        elif not abs(float(np.sum(m_vol[s:e])) - volume_bar[j]) <= VOLUME_REL_TOL * volume_bar[j]:
            failed = "volume_unequal"
        elif high[j] == low[j]:
            failed = "flat"
        if failed is not None:
            reason[j] = _REASON_INDEX[failed]
            continue
        usable[j] = True
        volume_out[j], taker_out[j] = _spread(m_low[s:e], m_high[s:e], m_vol[s:e], m_tak[s:e], low[j], high[j])
    return Profiles(volume=volume_out, taker=taker_out, usable=usable, reason=reason)


def beyond_many(
    volume: object,
    taker: object,
    low: object,
    high: object,
    level: object,
    side: str,
) -> tuple[np.ndarray, np.ndarray]:
    """`beyond` for m bars at once: `volume` and `taker` of shape `(m, 48)`, `low`, `high` and `level` of shape `(m,)`,
    one `side` for all. Returns `(Vb, Bb)`, two arrays of m. SANDBOX, exploration, no claim.

    Raises a ValueError (no value quoted) on a wrong shape, a side other than "up" or "down", or when any row does not
    satisfy `0 < low < level < high` with a finite high. It does not loop over rows in Python.

    # CHOICE: the sum over the 48 buckets is taken bucket by bucket in a fixed order (k = 0 first), not with
    # `numpy.sum` over an axis, so that a row's result is the same whatever the number of rows, and `beyond_many` equals
    # `beyond` row by row exactly. That costs 48 vector operations of length m.
    """
    if side not in _SIDES:
        raise ValueError('side must be "up" or "down"')
    vol = _numbers(volume, "volume")
    tak = _numbers(taker, "taker")
    if vol.ndim != 2 or vol.shape[1] != K or tak.shape != vol.shape:
        raise ValueError("volume and taker must both have shape (m, 48)")
    m = vol.shape[0]
    bar_low = _numbers(low, "low")
    bar_high = _numbers(high, "high")
    x = _numbers(level, "level")
    if bar_low.shape != (m,) or bar_high.shape != (m,) or x.shape != (m,):
        raise ValueError("low, high and level must have shape (m,)")
    with np.errstate(invalid="ignore"):
        inside = (bar_low > 0.0) & (bar_low < x) & (x < bar_high) & np.isfinite(bar_high)
    if not inside.all():
        raise ValueError("every level must lie strictly between its bar's low and high, with low above 0")
    ln_low = np.log(bar_low)
    ln_high = np.log(bar_high)
    edges = _edges(ln_low, ln_high)
    lower = edges[:, :-1]
    upper = edges[:, 1:]
    width = upper - lower
    if not (width > 0.0).all():
        raise ValueError("the range of a bar in log price is too narrow for 48 buckets")
    ln_x = np.log(x)[:, None]
    part = upper - np.maximum(lower, ln_x) if side == "up" else np.minimum(upper, ln_x) - lower
    share = np.maximum(part, 0.0) / width
    total_volume = np.zeros(m, dtype=np.float64)
    total_taker = np.zeros(m, dtype=np.float64)
    for k in range(K):
        total_volume += vol[:, k] * share[:, k]
        total_taker += tak[:, k] * share[:, k]
    return total_volume, total_taker


def beyond(
    volume: object,
    taker: object,
    low: float,
    high: float,
    level: float,
    side: str,
) -> tuple[float, float]:
    """The volume `Vb` and the taker-buy volume `Bb` beyond `level` in one profile, `side` "up" (above the level) or
    "down" (below it): the sum over buckets of the bucket's value times the share of its width on that side of `ln X`.
    SANDBOX, exploration, no claim.

    Raises a ValueError unless `low < level < high` (and `0 < low`, `high` finite). It is `beyond_many` on one row.
    """
    vol = _numbers(volume, "volume")
    tak = _numbers(taker, "taker")
    if vol.shape != (K,) or tak.shape != (K,):
        raise ValueError("volume and taker must both have shape (48,)")
    vb, bb = beyond_many(
        vol[None, :],
        tak[None, :],
        np.asarray([low], dtype=np.float64),
        np.asarray([high], dtype=np.float64),
        np.asarray([level], dtype=np.float64),
        side,
    )
    return float(vb[0]), float(bb[0])


def mirror(volume: object, taker: object) -> tuple[np.ndarray, np.ndarray]:
    """The profile of a bar flipped by the sign null: the volume array reversed, and the taker array replaced by volume
    minus taker, reversed. Takes one profile `(48,)` or a stack `(n, 48)`, returns new arrays, changes no input.
    SANDBOX, exploration, no claim.

    The flip of a taker array is taken in floating point, so mirroring twice returns the taker array to within one
    rounding of the volume, not bit for bit.
    """
    vol = _numbers(volume, "volume")
    tak = _numbers(taker, "taker")
    if vol.ndim not in (1, 2) or vol.shape[-1] != K or tak.shape != vol.shape:
        raise ValueError("volume and taker must both have shape (48,) or (n, 48)")
    return vol[..., ::-1].copy(), (vol - tak)[..., ::-1].copy()


def load_minutes(pull: Pull, symbol: str) -> pd.DataFrame:
    """The coin's 1m frame from an opened `um-1m` pull, through `sandbox.pulls.load_bars` only, unchanged. That reader
    leaves sealed files unopened and cuts the rows at the end of exploration. SANDBOX, exploration, no
    claim.
    """
    return pulls.load_bars(pull, symbol)
