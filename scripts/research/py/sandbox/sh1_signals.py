"""The entry signals of study SH1 as pure functions of one coin's 5-minute bars. SANDBOX, exploration, no claim.

The three price families (`tsm`, `don`, `zs`) come from `t1_signals` unchanged, the z-score through a chunked form that
returns the same bits. The four taker-buy flow entries (`tb<k>c`, `tb<k>f`), which T1 does not have, are built here from
the taker-buy share b and its quantiles over the 2,016 bars before the bar. The specification is the study brief
`briefs/SH1-short-holds-draft8.md`, sections "Common quantities" and "The grid", and brief 57a, rulings S1 to S6.

Every value at index t uses bars 0 to t only (the quantiles of b use b(t - window) to b(t - 1)). Nothing here draws a
number, reads a file or scores a cell. A function takes the arrays of one coin in bar order after the study's loader has
dropped every bad bar. The unit mask (`t1_signals.with_unit`) and the fresh triggers (`t1_signals.fresh`) are applied by
the study, as T1 does, and not here. No function returns a volatility state or regime.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from sandbox import sh1_declaration, t1_signals

# CHOICE: the default number of rows `flow_quantiles` handles at a time. The bound of the temporaries, for a frame of
# 600,000 rows and the declared window of 2,016: one chunk holds at most 2,048 windows of 2,016 float64 values, which is
# 2,048 * 2,016 * 8 B = 33,030,144 B (about 33 MB) per array. Two such arrays are alive at once (the copy made by the
# fancy index that picks the NaN-free rows, and `numpy.quantile`'s own working copy; the sliding view allocates nothing
# and its result has `len(levels)` values a row), so about 66 MB. Three such arrays, 99 MB, are kept as a safe upper
# bound, and it is below the bound of 128 MB. What does grow with the frame is the output (600,000 * 3 * 8 B = 14.4 MB)
# and the running count of NaN (600,001 * 8 B = 4.8 MB), which are not temporaries of a chunk.
QUANTILE_CHUNK_ROWS = 2_048
# Ruling S5: 16,384 windows of 288 float64 values are two temporaries of 16,384 * 288 * 8 B = 37,748,736 B (38 MB).
ZSCORE_CHUNK_ROWS = 16_384

__all__ = [
    "QUANTILE_CHUNK_ROWS",
    "ZSCORE_CHUNK_ROWS",
    "entry_state",
    "flow_quantiles",
    "flow_quantiles_reference",
    "flow_share",
    "flow_state",
    "zscore_chunked",
]


# 1. Small helpers


def _positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)) or value < 1:
        raise ValueError(f"{name} must be an integer of at least 1")
    return int(value)


def _series(values: object, name: str) -> np.ndarray:
    arr = np.asarray(values, dtype=np.float64)
    if arr.ndim != 1:
        raise ValueError(f"{name} must be a 1-D array")
    return arr


def _make_state(
    defined: np.ndarray, long: np.ndarray, short: np.ndarray, exit_long: np.ndarray, exit_short: np.ndarray
) -> t1_signals.EntryState:
    """`t1_signals._state`'s two rules, built directly: each condition ANDed with `defined`, first_defined or None."""
    first = int(np.argmax(defined)) if defined.any() else None
    return t1_signals.EntryState(
        defined, long & defined, short & defined, exit_long & defined, exit_short & defined, first
    )


# 2. The taker-buy share b


def flow_share(open_time: object, volume: object, taker_buy: object, k: int, step_ms: int) -> np.ndarray:
    """b(t), the taker-buy volume of the k frame rows t-k+1 to t over their volume, NaN where it is not defined.

    The frame is the one after every drop (flat zero-volume bars, bars refused by range, bars treated as missing): the
    study's loader does that, not this function. b(t) is not defined when t < k - 1, when the k rows are not
    consecutive on the grid (`open_time[t] - open_time[t - k + 1]` is not `(k - 1) * step_ms`, a dropped bar leaves a
    gap), when the sum of their volumes is not above 0, or when any of the k rows has a volume or a taker-buy volume
    that is not finite, a taker-buy volume below 0 or a taker-buy volume above its volume.

    An `open_time` that is not strictly increasing, or holds a time that is not a whole multiple of `step_ms`, is
    refused with a ValueError. The sums are direct sums over each window, never a difference of running sums, so one NaN
    spoils only the windows that hold it and no rounding of a long running sum moves a tie.
    """
    width = _positive_int(k, "k")
    step = _positive_int(step_ms, "step_ms")
    times = np.asarray(open_time)
    # CHOICE: `open_time` must be an integer array (milliseconds). A float array is refused, so that a time is never
    # rounded onto the grid by accident.
    if times.ndim != 1 or times.dtype.kind not in "iu":
        raise ValueError("open_time must be a 1-D array of integers (milliseconds)")
    times = times.astype(np.int64, copy=False)
    vol = _series(volume, "volume")
    buy = _series(taker_buy, "taker_buy")
    n = len(times)
    if len(vol) != n or len(buy) != n:
        raise ValueError("open_time, volume and taker_buy must have the same length")
    if n > 1 and not (np.diff(times) > 0).all():
        raise ValueError("open_time must be strictly increasing")
    if (times % step != 0).any():
        raise ValueError("every open_time must be a whole multiple of step_ms")
    out = np.full(n, np.nan, dtype=np.float64)
    if n < width:
        return out
    rows = n - width + 1
    with np.errstate(invalid="ignore", over="ignore"):
        bad_row = ~np.isfinite(vol) | ~np.isfinite(buy) | (buy < 0.0) | (buy > vol)
        bad = sliding_window_view(bad_row, width).any(axis=1)
        vol_sum = sliding_window_view(vol, width).sum(axis=1)
        buy_sum = sliding_window_view(buy, width).sum(axis=1)
        consecutive = (times[width - 1 :] - times[:rows]) == (width - 1) * step
        ok = consecutive & ~bad & (vol_sum > 0.0)
        tail = out[width - 1 :]
        tail[ok] = buy_sum[ok] / vol_sum[ok]
    return out


# 3. The quantiles of b over the bars before the bar


def _quantile_args(
    b: object, window: object, min_defined: object, levels: Sequence[float]
) -> tuple[np.ndarray, int, int, tuple[float, ...]]:
    arr = _series(b, "b")
    # CHOICE: b holds finite values or NaN only (`flow_share` gives nothing else). An infinity is refused, so "defined"
    # means "not NaN" in the reference and in the fast function alike.
    if np.isinf(arr).any():
        raise ValueError("b must hold finite values or NaN only")
    w = _positive_int(window, "window")
    m = _positive_int(min_defined, "min_defined")
    if m > w:
        raise ValueError("min_defined must not exceed window")
    try:
        lv = tuple(float(x) for x in levels)
    except TypeError as exc:
        raise ValueError("levels must be a sequence of numbers") from exc
    if not lv or not all(0.0 <= x <= 1.0 for x in lv):
        raise ValueError("levels must be a non-empty sequence of numbers from 0 to 1")
    if any(lv[i] >= lv[i + 1] for i in range(len(lv) - 1)):
        raise ValueError("levels must be strictly increasing")
    return arr, w, m, lv


def flow_quantiles_reference(b: object, window: int, min_defined: int, levels: Sequence[float]) -> np.ndarray:
    """The quantiles of b(t-window) to b(t-1) by a plain loop, one column per level, NaN where not defined.

    Row t is NaN when t < window (the window must be rows of the frame) or when fewer than `min_defined` of the window's
    values are defined (not NaN). Otherwise it is exactly `numpy.quantile(defined_values, levels)` with the tuple of
    levels and numpy's default (linear) method. b(t) is not in its own window. This is the specification of
    `flow_quantiles` in code, written for clarity.
    """
    arr, w, m, lv = _quantile_args(b, window, min_defined, levels)
    n = len(arr)
    out = np.full((n, len(lv)), np.nan, dtype=np.float64)
    for t in range(w, n):
        values = arr[t - w : t]
        defined = values[~np.isnan(values)]
        if len(defined) >= m:
            out[t] = np.quantile(defined, lv)
    return out


def flow_quantiles(
    b: object, window: int, min_defined: int, levels: Sequence[float], *, chunk_rows: int = QUANTILE_CHUNK_ROWS
) -> np.ndarray:
    """`flow_quantiles_reference` bit for bit, in chunks of `chunk_rows` rows (see `QUANTILE_CHUNK_ROWS` for the bound).

    The windows are a sliding view of b, which allocates nothing. In a chunk the rows whose window holds no NaN go
    through one `numpy.quantile(..., axis=1)` call, the rows whose window holds some NaN but at least `min_defined`
    defined values go through the reference's own per-row call, and the rest stay NaN. No interpolation formula is
    written here: every value comes from `numpy.quantile` itself.
    """
    arr, w, m, lv = _quantile_args(b, window, min_defined, levels)
    step = _positive_int(chunk_rows, "chunk_rows")
    n = len(arr)
    out = np.full((n, len(lv)), np.nan, dtype=np.float64)
    if n <= w:
        return out
    n_rows = n - w
    # Row j of the view is b[j : j + w], the window of the bar t = j + w, so b(t) is not in it.
    view = sliding_window_view(arr[: n - 1], w)
    running = np.concatenate(([0], np.cumsum(np.isnan(arr), dtype=np.int64)))
    nan_in_row = running[w:n] - running[:n_rows]
    for start in range(0, n_rows, step):
        stop = min(start + step, n_rows)
        count = nan_in_row[start:stop]
        clean = count == 0
        if clean.all():
            out[w + start : w + stop] = np.quantile(view[start:stop], lv, axis=1).T
        elif clean.any():
            picked = np.flatnonzero(clean)
            out[w + start + picked] = np.quantile(view[start:stop][picked], lv, axis=1).T
        for local in np.flatnonzero((count > 0) & (w - count >= m)):
            row = view[start + local]
            out[w + start + local] = np.quantile(row[~np.isnan(row)], lv)
    return out


# 4. The flow state


def flow_state(entry_id: str, b: object, quantiles: object) -> t1_signals.EntryState:
    """The `EntryState` of a `tb<k>c` or `tb<k>f` id from b and its quantiles (columns for the levels 0.1, 0.5, 0.9).

    `defined` is true where b and the three quantiles are all finite. With q10, q50 and q90 the quantiles at t:
    continuation (`c`): long b > q90, short b < q10, exit_long b <= q50, exit_short b >= q50. Fade (`f`): long b < q10,
    short b > q90, exit_long b >= q50, exit_short b <= q50, so the exit follows the trigger and not the side held.
    The entry comparisons are strict, the exit comparisons are not, and all four arrays are False where `defined` is
    False.

    # CHOICE: the three columns are read by position, as the levels of `sh1_declaration.FLOW_LEVELS`; a quantile array
    # of another width is refused.
    """
    parts = sh1_declaration.parse_entry(entry_id)
    if parts.family != "tb":
        raise ValueError(f"flow_state needs a tb entry id, not {entry_id!r}")
    share = _series(b, "b")
    q = np.asarray(quantiles, dtype=np.float64)
    if q.shape != (len(share), len(sh1_declaration.FLOW_LEVELS)):
        raise ValueError("quantiles must have one row per value of b and one column per declared level")
    q10, q50, q90 = q[:, 0], q[:, 1], q[:, 2]
    defined = np.isfinite(share) & np.isfinite(q10) & np.isfinite(q50) & np.isfinite(q90)
    with np.errstate(invalid="ignore"):
        above, below = share > q90, share < q10
        at_or_below_median, at_or_above_median = share <= q50, share >= q50
    if parts.variant == "c":
        return _make_state(defined, above, below, at_or_below_median, at_or_above_median)
    return _make_state(defined, below, above, at_or_above_median, at_or_below_median)


# 5. The z-score in chunks


def zscore_chunked(close: object, window: int, chunk_rows: int = ZSCORE_CHUNK_ROWS) -> np.ndarray:
    """`t1_signals.zscore(close, window)` bit for bit, never materialising more than `chunk_rows` windows at a time.

    T1's function allocates two arrays of rows by window (about 1.2 GB each at 525,000 rows and a window of 288). This
    one calls it on overlapping slices of the close, each starting `window - 1` rows before the first row it fills, and
    writes the tail of each result. Chunks are counted from row 0, so the last one may fill a single row.
    """
    c = _series(close, "close")
    # CHOICE: the same refusals as `t1_signals.zscore` (a non-finite close, a window below 2), checked here as well so
    # that a series shorter than the window is refused or accepted exactly as T1's function would. One difference: this
    # function also accepts a `numpy.integer` window, which T1's function refuses (it takes a Python int only).
    if not np.isfinite(c).all():
        raise ValueError("close must hold finite values only")
    if isinstance(window, bool) or not isinstance(window, (int, np.integer)) or window < 2:
        raise ValueError("window must be an integer of at least 2")
    w = int(window)
    step = _positive_int(chunk_rows, "chunk_rows")
    n = len(c)
    out = np.full(n, np.nan, dtype=np.float64)
    for start in range(0, n, step):
        stop = min(start + step, n)
        first = max(start, w - 1)
        if first >= stop:
            continue
        piece = t1_signals.zscore(c[first - (w - 1) : stop], w)
        out[first:stop] = piece[w - 1 :]
    return out


# 6. One entry point


def entry_state(
    entry_id: str,
    open_time: object,
    high: object,
    low: object,
    close: object,
    volume: object,
    taker_buy: object,
    step_ms: int,
    *,
    window: int = sh1_declaration.FLOW_WINDOW,
    min_defined: int = sh1_declaration.FLOW_MIN_DEFINED,
    levels: Sequence[float] = sh1_declaration.FLOW_LEVELS,
    quantile_chunk_rows: int = QUANTILE_CHUNK_ROWS,
    zscore_chunk_rows: int = ZSCORE_CHUNK_ROWS,
) -> t1_signals.EntryState:
    """The `EntryState` of any entry id of the grammars `tsm<k>`, `don<n>`, `zs<m>-<k>`, `tb<k>c` and `tb<k>f`.

    `tsm` and `don` come from `t1_signals.entry_state` unchanged. `zs` has T1's conditions (long z <= -k, short
    z >= k, exit_long z >= 0, exit_short z <= 0, defined where z is not NaN) with z from `zscore_chunked`. `tb` is
    `flow_state` of `flow_quantiles` of `flow_share`, with the k read from the id. `window`, `min_defined` and `levels`
    are the quantile settings of the flow entries (the declaration's values by default, short ones in tests).

    The unit mask is NOT applied: the study applies `t1_signals.with_unit` and `t1_signals.fresh`, as T1 does.

    # CHOICE: all six arrays must have one length, whatever the family reads, so that a frame that is cut differently
    # for one input is refused and not silently misaligned.
    """
    parts = sh1_declaration.parse_entry(entry_id)
    lengths = {len(np.asarray(a)) for a in (open_time, high, low, close, volume, taker_buy)}
    if len(lengths) != 1:
        raise ValueError("open_time, high, low, close, volume and taker_buy must have the same length")
    if parts.family in ("tsm", "don"):
        return t1_signals.entry_state(entry_id, high, low, close)
    if parts.family == "zs":
        span, level = parts.params
        z = zscore_chunked(close, span, zscore_chunk_rows)
        defined = ~np.isnan(z)
        with np.errstate(invalid="ignore"):
            return _make_state(defined, z <= -level, z >= level, z >= 0.0, z <= 0.0)
    (k,) = parts.params
    share = flow_share(open_time, volume, taker_buy, k, step_ms)
    return flow_state(
        entry_id, share, flow_quantiles(share, window, min_defined, levels, chunk_rows=quantile_chunk_rows)
    )
