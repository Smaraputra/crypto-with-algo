"""Five mechanical definitions of trends and momentum bursts. SANDBOX, exploration, no claim.

Rules and parameters are fixed by study brief M1 and its clarifications of 2026-12-01. Bars are numbered from
0 in time order and a gap in time is treated as consecutive bars. D2, D4 and D5, and the confirmation of D1,
use only bars up to the one at which they are known. The pivot and end of a D1 leg, every D3 run, and the end
of a D5 run are labels: they are known later.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

ATR_BARS = 20
D1_K = (2, 4, 8)
D2_N = (20, 55, 100)
D3_WINDOWS = tuple(range(10, 101, 10))
D3_MIN_T = 2.0
D3_MIN_RUN = 5
D4_N = (20, 50, 200)
D4_SLOPE_LAG = 5
D4_ON = 0.05
D5_W = (1, 3, 6)
D5_QUANTILE = 0.99
D5_MAX_HISTORY = 2000
D5_MIN_HISTORY = 250
NO_BAR = -1
EPISODE_COLUMNS = (
    "definition",
    "parameter",
    "sign",
    "startIdx",
    "knownIdx",
    "endIdx",
    "tStart",
    "tKnown",
    "tEnd",
    "bars",
    "complete",
    "sizeLog",
    "sizeAtr",
    "mfeAtr",
    "maeAtr",
    "year",
)

_REQUIRED_BAR_COLUMNS = ("openTime", "open", "high", "low", "close")
_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)


def _require_positive_int(value: object, name: str, *, minimum: int = 1) -> int:
    """Validate that a scalar parameter is a non-boolean integer >= minimum."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, np.integer)):
        raise ValueError(f"{name} must be an integer, got {type(value).__name__}")
    out = int(value)
    if out < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {out}")
    return out


def validate_bars(bars: pd.DataFrame) -> None:
    """Validate OHLCV bar columns, strictly increasing integer timestamps, and positive finite prices."""
    if not isinstance(bars, pd.DataFrame):
        raise ValueError(f"bars must be a DataFrame, got {type(bars).__name__}")
    missing = [col for col in _REQUIRED_BAR_COLUMNS if col not in bars.columns]
    if missing:
        raise ValueError(f"bars missing required columns: {missing}")
    if len(bars) == 0:
        return

    ot_col = bars["openTime"]
    if pd.api.types.is_bool_dtype(ot_col.dtype) or not pd.api.types.is_integer_dtype(ot_col.dtype):
        raise ValueError("openTime must have integer dtype")
    if ot_col.isna().any():
        raise ValueError("openTime must not contain missing values")
    ot = ot_col.to_numpy(dtype=np.int64)
    if len(ot) > 1 and not (ot[1:] > ot[:-1]).all():
        raise ValueError("openTime must be strictly increasing")

    for col in ("open", "high", "low", "close"):
        ser = bars[col]
        if pd.api.types.is_bool_dtype(ser.dtype) or not pd.api.types.is_numeric_dtype(ser.dtype):
            raise ValueError(f"{col} must have numeric dtype")

    o = bars["open"].to_numpy(dtype=np.float64, na_value=np.nan)
    h = bars["high"].to_numpy(dtype=np.float64, na_value=np.nan)
    lo = bars["low"].to_numpy(dtype=np.float64, na_value=np.nan)
    c = bars["close"].to_numpy(dtype=np.float64, na_value=np.nan)

    for name, arr in (("open", o), ("high", h), ("low", lo), ("close", c)):
        if not np.isfinite(arr).all() or not (arr > 0.0).all():
            raise ValueError(f"{name} must be finite and greater than 0")

    if not (lo <= np.minimum(o, c)).all():
        raise ValueError("low must be <= min(open, close)")
    if not (h >= np.maximum(o, c)).all():
        raise ValueError("high must be >= max(open, close)")


def wilder_atr(high: object, low: object, close: object, n: int = ATR_BARS) -> np.ndarray:
    """Compute Wilder's average true range with SMA initialization at bar n - 1."""
    period = _require_positive_int(n, "n")
    h = np.asarray(high, dtype=np.float64)
    lo = np.asarray(low, dtype=np.float64)
    c = np.asarray(close, dtype=np.float64)
    if h.ndim != 1 or lo.shape != h.shape or c.shape != h.shape:
        raise ValueError("high, low, and close must be 1-D arrays of the same length")

    m = len(h)
    out = np.full(m, np.nan, dtype=np.float64)
    if m < period:
        return out

    tr = np.empty(m, dtype=np.float64)
    tr[0] = h[0] - lo[0]
    if m > 1:
        prev_c = c[:-1]
        tr[1:] = np.maximum(h[1:] - lo[1:], np.maximum(np.abs(h[1:] - prev_c), np.abs(lo[1:] - prev_c)))

    tr_list = tr.tolist()
    val = sum(tr_list[:period]) / period
    out[period - 1] = val
    for t in range(period, m):
        val = (val * (period - 1) + tr_list[t]) / period
        out[t] = val
    return out


def atr_prev(bars: pd.DataFrame, n: int = ATR_BARS) -> np.ndarray:
    """Return Wilder ATR known before each bar (wilder_atr shifted forward by one)."""
    period = _require_positive_int(n, "n")
    m = len(bars)
    if m == 0:
        return np.empty(0, dtype=np.float64)
    atr = wilder_atr(bars["high"], bars["low"], bars["close"], n=period)
    out = np.full(m, np.nan, dtype=np.float64)
    if m > 1:
        out[1:] = atr[:-1]
    return out


def _empty_episodes_frame() -> pd.DataFrame:
    """Return an empty episode table with exact column order and dtypes."""
    return pd.DataFrame(
        {
            "definition": pd.Series([], dtype="str"),
            "parameter": np.empty(0, dtype=np.int64),
            "sign": np.empty(0, dtype=np.int64),
            "startIdx": np.empty(0, dtype=np.int64),
            "knownIdx": np.empty(0, dtype=np.int64),
            "endIdx": np.empty(0, dtype=np.int64),
            "tStart": np.empty(0, dtype=np.int64),
            "tKnown": np.empty(0, dtype=np.int64),
            "tEnd": np.empty(0, dtype=np.int64),
            "bars": np.empty(0, dtype=np.int64),
            "complete": np.empty(0, dtype=bool),
            "sizeLog": np.empty(0, dtype=np.float64),
            "sizeAtr": np.empty(0, dtype=np.float64),
            "mfeAtr": np.empty(0, dtype=np.float64),
            "maeAtr": np.empty(0, dtype=np.float64),
            "year": np.empty(0, dtype=np.int64),
        }
    )


def _build_episodes_frame(
    episodes: list[tuple[int, int, int, int, bool]],
    *,
    definition: str,
    parameter: int,
    open_time: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    prev_atr: np.ndarray,
    interval_ms: int,
) -> pd.DataFrame:
    """Construct the episode DataFrame from raw (sign, startIdx, knownIdx, endIdx, complete) tuples."""
    if not episodes:
        return _empty_episodes_frame()

    count = len(episodes)
    is_d5 = definition == "D5"

    signs = np.empty(count, dtype=np.int64)
    start_idxs = np.empty(count, dtype=np.int64)
    known_idxs = np.empty(count, dtype=np.int64)
    end_idxs = np.empty(count, dtype=np.int64)
    t_starts = np.empty(count, dtype=np.int64)
    t_knowns = np.empty(count, dtype=np.int64)
    t_ends = np.empty(count, dtype=np.int64)
    bar_counts = np.empty(count, dtype=np.int64)
    completes = np.empty(count, dtype=bool)
    size_logs = np.empty(count, dtype=np.float64)
    size_atrs = np.empty(count, dtype=np.float64)
    mfe_atrs = np.empty(count, dtype=np.float64)
    mae_atrs = np.empty(count, dtype=np.float64)
    years = np.empty(count, dtype=np.int64)

    for i, (sign, start_idx, known_idx, end_idx, complete) in enumerate(episodes):
        t_start = int(open_time[start_idx])
        t_end = int(open_time[end_idx])
        t_known = NO_BAR if known_idx == NO_BAR else int(open_time[known_idx]) + interval_ms

        base_idx = start_idx - 1 if is_d5 else start_idx
        c_base = float(close[base_idx])
        c_end = float(close[end_idx])
        size_log = math.log(c_end / c_base)

        a = float(prev_atr[start_idx])
        a_valid = math.isfinite(a) and a > 0.0
        size_atr = (c_end - c_base) / a if a_valid else math.nan

        if known_idx == NO_BAR or end_idx <= known_idx or not a_valid:
            mfe_atr = math.nan
            mae_atr = math.nan
        else:
            hi_max = float(np.max(high[known_idx + 1 : end_idx + 1]))
            lo_min = float(np.min(low[known_idx + 1 : end_idx + 1]))
            c_known = float(close[known_idx])
            if sign > 0:
                mfe_atr = (hi_max - c_known) / a
                mae_atr = (c_known - lo_min) / a
            else:
                mfe_atr = (c_known - lo_min) / a
                mae_atr = (hi_max - c_known) / a

        signs[i] = sign
        start_idxs[i] = start_idx
        known_idxs[i] = known_idx
        end_idxs[i] = end_idx
        t_starts[i] = t_start
        t_knowns[i] = t_known
        t_ends[i] = t_end
        bar_counts[i] = end_idx - start_idx + 1
        completes[i] = complete
        size_logs[i] = size_log
        size_atrs[i] = size_atr
        mfe_atrs[i] = mfe_atr
        mae_atrs[i] = mae_atr
        years[i] = (_EPOCH_UTC + timedelta(milliseconds=t_start)).year

    return pd.DataFrame(
        {
            "definition": pd.Series([definition] * count, dtype="str"),
            "parameter": np.full(count, parameter, dtype=np.int64),
            "sign": signs,
            "startIdx": start_idxs,
            "knownIdx": known_idxs,
            "endIdx": end_idxs,
            "tStart": t_starts,
            "tKnown": t_knowns,
            "tEnd": t_ends,
            "bars": bar_counts,
            "complete": completes,
            "sizeLog": size_logs,
            "sizeAtr": size_atrs,
            "mfeAtr": mfe_atrs,
            "maeAtr": mae_atrs,
            "year": years,
        }
    )


def _first_extreme_idx(close_list: list[float], start: int, end: int, sign: int) -> int:
    """Return the first bar index in [start, end] with the highest (sign > 0) or lowest close."""
    best_idx = start
    best_val = close_list[start]
    if sign > 0:
        for j in range(start + 1, end + 1):
            val = close_list[j]
            if val > best_val:
                best_val = val
                best_idx = j
    else:
        for j in range(start + 1, end + 1):
            val = close_list[j]
            if val < best_val:
                best_val = val
                best_idx = j
    return best_idx


def _d1_core(
    close: np.ndarray,
    prev_atr: np.ndarray,
    k: int,
) -> tuple[list[tuple[int, int, int, int, bool]], np.ndarray]:
    """Run D1 directional-change state machine, returning episode tuples and confirmation states."""
    m = len(close)
    states = np.zeros(m, dtype=np.int8)
    episodes: list[tuple[int, int, int, int, bool]] = []
    if m <= ATR_BARS:
        return episodes, states

    close_list = close.tolist()
    atr_list = prev_atr.tolist()

    f = ATR_BARS
    hi = f
    lo = f
    leg_sign = 0
    leg_start = -1
    leg_known = -1
    leg_extreme = -1

    for t in range(f, m):
        c = close_list[t]
        atr_val = atr_list[t]
        has_thresh = math.isfinite(atr_val) and atr_val > 0.0 and c > 0.0
        thresh = (k * atr_val / c) if has_thresh else 0.0

        if leg_sign == 0:
            if c > close_list[hi]:
                hi = t
            if c < close_list[lo]:
                lo = t
            if has_thresh:
                c_lo = close_list[lo]
                c_hi = close_list[hi]
                up_ok = c_lo > 0.0 and (c / c_lo - 1.0) >= thresh
                down_ok = c_hi > 0.0 and (1.0 - c / c_hi) >= thresh
                if up_ok and down_ok:
                    chosen = 1 if lo > hi else -1
                elif up_ok:
                    chosen = 1
                elif down_ok:
                    chosen = -1
                else:
                    chosen = 0

                if chosen != 0:
                    leg_sign = chosen
                    leg_start = lo if chosen > 0 else hi
                    leg_known = t
                    leg_extreme = _first_extreme_idx(close_list, leg_start, t, chosen)
                    states[t] = chosen
        elif leg_sign > 0:
            if c > close_list[leg_extreme]:
                leg_extreme = t
            c_ext = close_list[leg_extreme]
            if has_thresh and c_ext > 0.0 and (1.0 - c / c_ext) >= thresh:
                episodes.append((1, leg_start, leg_known, leg_extreme, True))
                leg_sign = -1
                leg_start = leg_extreme
                leg_known = t
                leg_extreme = _first_extreme_idx(close_list, leg_start, t, -1)
                states[t] = -1
        else:
            if c < close_list[leg_extreme]:
                leg_extreme = t
            c_ext = close_list[leg_extreme]
            if has_thresh and c_ext > 0.0 and (c / c_ext - 1.0) >= thresh:
                episodes.append((-1, leg_start, leg_known, leg_extreme, True))
                leg_sign = 1
                leg_start = leg_extreme
                leg_known = t
                leg_extreme = _first_extreme_idx(close_list, leg_start, t, 1)
                states[t] = 1

    if leg_sign != 0:
        episodes.append((leg_sign, leg_start, leg_known, leg_extreme, False))

    return episodes, states


def _d2_core(
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    n: int,
) -> tuple[list[tuple[int, int, int, int, bool]], np.ndarray]:
    """Run D2 channel-breakout state machine, returning episode tuples and bar-close states."""
    m = len(close)
    states = np.zeros(m, dtype=np.int8)
    episodes: list[tuple[int, int, int, int, bool]] = []
    if m <= n:
        return episodes, states

    half = n // 2
    entry_high = np.max(sliding_window_view(high[:-1], n), axis=1).tolist()
    entry_low = np.min(sliding_window_view(low[:-1], n), axis=1).tolist()
    exit_high = np.max(sliding_window_view(high[n - half : m - 1], half), axis=1).tolist()
    exit_low = np.min(sliding_window_view(low[n - half : m - 1], half), axis=1).tolist()
    close_list = close.tolist()

    state = 0
    entry_bar = -1
    for offset, t in enumerate(range(n, m)):
        c = close_list[t]
        up_entry = c > entry_high[offset]
        down_entry = c < entry_low[offset]

        if state == 1:
            if c < exit_low[offset] or down_entry:
                episodes.append((1, entry_bar, entry_bar, t, True))
                state = 0
        elif state == -1:
            if c > exit_high[offset] or up_entry:
                episodes.append((-1, entry_bar, entry_bar, t, True))
                state = 0

        if state == 0:
            if up_entry:
                state = 1
                entry_bar = t
            elif down_entry:
                state = -1
                entry_bar = t

        states[t] = state

    if state != 0:
        episodes.append((state, entry_bar, entry_bar, m - 1, False))

    return episodes, states


def _d3_core(close: np.ndarray) -> list[tuple[int, int, int, int, bool]]:
    """Run D3 trend-scanning regressions and extract consecutive significant runs."""
    m = len(close)
    min_window = D3_WINDOWS[0]
    if m < min_window:
        return []

    y = np.log(close)
    n_labelled = m - min_window + 1
    best_t = np.zeros(n_labelled, dtype=np.float64)

    for length in D3_WINDOWS:
        if length > m:
            break
        x = np.arange(length, dtype=np.float64)
        x_c = x - x.mean()
        sxx = float(np.dot(x_c, x_c))

        windows = sliding_window_view(y, length)
        is_flat = windows.max(axis=1) == windows.min(axis=1)

        y_c = windows - windows.mean(axis=1, keepdims=True)
        syy = np.sum(y_c * y_c, axis=1)
        slope = (y_c @ x_c) / sxx
        resid = y_c - slope[:, None] * x_c[None, :]
        sse = np.sum(resid * resid, axis=1)

        # Decide flat and near-exact linear windows before dividing so no zero division can occur.
        perfect = (~is_flat) & (sse <= 1e-20 * syy)
        normal = (~is_flat) & (~perfect)
        safe_sse = np.where(normal, sse, 1.0)
        se = np.sqrt(safe_sse / ((length - 2) * sxx))
        normal_t = np.where(normal, slope, 0.0) / se
        t_vals = np.where(is_flat, 0.0, np.where(perfect, np.where(slope >= 0.0, np.inf, -np.inf), normal_t))

        k_len = len(t_vals)
        if length == min_window:
            best_t[:] = t_vals
        else:
            better = np.abs(t_vals) > np.abs(best_t[:k_len])
            best_t[:k_len] = np.where(better, t_vals, best_t[:k_len])

    episodes: list[tuple[int, int, int, int, bool]] = []
    run_sign = 0
    run_start = -1
    best_list = best_t.tolist()
    last_labelled = n_labelled - 1

    for i, t_val in enumerate(best_list):
        if abs(t_val) >= D3_MIN_T:
            sgn = 1 if t_val > 0.0 else -1
        else:
            sgn = 0

        if sgn != run_sign:
            if run_sign != 0 and (i - run_start) >= D3_MIN_RUN:
                episodes.append((run_sign, run_start, NO_BAR, i - 1, True))
            run_sign = sgn
            run_start = i if sgn != 0 else -1

    if run_sign != 0 and (n_labelled - run_start) >= D3_MIN_RUN:
        episodes.append((run_sign, run_start, NO_BAR, last_labelled, False))

    return episodes


def _d4_core(
    close: np.ndarray,
    prev_atr: np.ndarray,
    n: int,
) -> tuple[list[tuple[int, int, int, int, bool]], np.ndarray]:
    """Run D4 EMA-slope state machine, returning episode tuples and bar-close states."""
    m = len(close)
    states = np.zeros(m, dtype=np.int8)
    episodes: list[tuple[int, int, int, int, bool]] = []
    first_slope = n + D4_SLOPE_LAG - 1
    if m <= first_slope:
        return episodes, states

    close_list = close.tolist()
    alpha = 2.0 / (n + 1)
    one_minus_alpha = 1.0 - alpha

    ema_list = [math.nan] * m
    ema_val = sum(close_list[:n]) / n
    ema_list[n - 1] = ema_val
    for t in range(n, m):
        ema_val = alpha * close_list[t] + one_minus_alpha * ema_val
        ema_list[t] = ema_val

    atr_list = prev_atr.tolist()
    state = 0
    entry_bar = -1

    for t in range(first_slope, m):
        atr_val = atr_list[t]
        if math.isfinite(atr_val) and atr_val > 0.0:
            slope = (ema_list[t] - ema_list[t - D4_SLOPE_LAG]) / (D4_SLOPE_LAG * atr_val)
            if state == 1:
                if slope <= 0.0:
                    episodes.append((1, entry_bar, entry_bar, t, True))
                    state = 0
            elif state == -1:
                if slope >= 0.0:
                    episodes.append((-1, entry_bar, entry_bar, t, True))
                    state = 0

            if state == 0:
                if slope >= D4_ON:
                    state = 1
                    entry_bar = t
                elif slope <= -D4_ON:
                    state = -1
                    entry_bar = t

        states[t] = state

    if state != 0:
        episodes.append((state, entry_bar, entry_bar, m - 1, False))

    return episodes, states


def _d5_core(
    close: np.ndarray,
    w: int,
) -> tuple[list[tuple[int, int, int, int, bool]], np.ndarray, int]:
    """Run D5 momentum-burst detection, returning episode tuples, trigger states, and missing-threshold count."""
    m = len(close)
    states = np.zeros(m, dtype=np.int8)
    if m <= w:
        return [], states, m

    r = np.full(m, np.nan, dtype=np.float64)
    num = close[w:]
    den = close[:-w]
    valid_div = (num > 0.0) & (den > 0.0)
    safe_den = np.where(valid_div, den, 1.0)
    ratio = np.where(valid_div, num / safe_den, np.nan)
    valid_log = np.isfinite(ratio) & (ratio > 0.0)
    safe_ratio = np.where(valid_log, ratio, 1.0)
    r[w:] = np.where(valid_log, np.log(safe_ratio), np.nan)

    abs_r = np.abs(r)
    thresh = (
        pd.Series(abs_r)
        .shift(1)
        .rolling(D5_MAX_HISTORY, min_periods=D5_MIN_HISTORY)
        .quantile(D5_QUANTILE, interpolation="linear")
        .to_numpy(dtype=np.float64)
    )
    no_thresh_count = int(np.isnan(thresh).sum())

    trig = np.isfinite(thresh) & np.isfinite(abs_r) & (abs_r > thresh)
    pos_triggers = np.flatnonzero(trig & (r > 0.0)).tolist()
    neg_triggers = np.flatnonzero(trig & (r < 0.0)).tolist()

    for idx in pos_triggers:
        states[idx] = 1
    for idx in neg_triggers:
        states[idx] = -1

    episodes: list[tuple[int, int, int, int, bool]] = []
    for sign, triggers in ((1, pos_triggers), (-1, neg_triggers)):
        if not triggers:
            continue
        first = triggers[0]
        last = triggers[0]
        for idx in triggers[1:]:
            if idx - last <= w:
                last = idx
            else:
                episodes.append((sign, first - w + 1, first, last, (m - 1 - last) >= w))
                first = idx
                last = idx
        episodes.append((sign, first - w + 1, first, last, (m - 1 - last) >= w))

    episodes.sort(key=lambda ep: (ep[1], ep[0]))
    return episodes, states, no_thresh_count


def _extract_bar_arrays(bars: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Extract openTime, high, low, and close as contiguous float64/int64 numpy arrays."""
    open_time = bars["openTime"].to_numpy(dtype=np.int64)
    high = bars["high"].to_numpy(dtype=np.float64)
    low = bars["low"].to_numpy(dtype=np.float64)
    close = bars["close"].to_numpy(dtype=np.float64)
    return open_time, high, low, close


def directional_change(bars: pd.DataFrame, interval_ms: int, k: int) -> pd.DataFrame:
    """Detect D1 directional-change legs confirmed by k * ATR thresholds."""
    validate_bars(bars)
    step = _require_positive_int(interval_ms, "interval_ms")
    k_val = _require_positive_int(k, "k")
    if len(bars) == 0:
        return _empty_episodes_frame()

    open_time, high, low, close = _extract_bar_arrays(bars)
    prev_atr = atr_prev(bars)
    episodes, _ = _d1_core(close, prev_atr, k_val)
    return _build_episodes_frame(
        episodes,
        definition="D1",
        parameter=k_val,
        open_time=open_time,
        high=high,
        low=low,
        close=close,
        prev_atr=prev_atr,
        interval_ms=step,
    )


def channel_breakout(bars: pd.DataFrame, interval_ms: int, n: int) -> pd.DataFrame:
    """Detect D2 Donchian channel-breakout states with n-bar entry and (n // 2)-bar exit."""
    validate_bars(bars)
    step = _require_positive_int(interval_ms, "interval_ms")
    n_val = _require_positive_int(n, "n", minimum=2)
    if len(bars) == 0:
        return _empty_episodes_frame()

    open_time, high, low, close = _extract_bar_arrays(bars)
    prev_atr = atr_prev(bars)
    episodes, _ = _d2_core(high, low, close, n_val)
    return _build_episodes_frame(
        episodes,
        definition="D2",
        parameter=n_val,
        open_time=open_time,
        high=high,
        low=low,
        close=close,
        prev_atr=prev_atr,
        interval_ms=step,
    )


def trend_scan(bars: pd.DataFrame, interval_ms: int) -> pd.DataFrame:
    """Detect D3 trend-scanning label episodes over D3_WINDOWS."""
    validate_bars(bars)
    step = _require_positive_int(interval_ms, "interval_ms")
    if len(bars) == 0:
        return _empty_episodes_frame()

    open_time, high, low, close = _extract_bar_arrays(bars)
    prev_atr = atr_prev(bars)
    episodes = _d3_core(close)
    return _build_episodes_frame(
        episodes,
        definition="D3",
        parameter=0,
        open_time=open_time,
        high=high,
        low=low,
        close=close,
        prev_atr=prev_atr,
        interval_ms=step,
    )


def slope_state(bars: pd.DataFrame, interval_ms: int, n: int) -> pd.DataFrame:
    """Detect D4 normalized EMA-slope trend states."""
    validate_bars(bars)
    step = _require_positive_int(interval_ms, "interval_ms")
    n_val = _require_positive_int(n, "n")
    if len(bars) == 0:
        return _empty_episodes_frame()

    open_time, high, low, close = _extract_bar_arrays(bars)
    prev_atr = atr_prev(bars)
    episodes, _ = _d4_core(close, prev_atr, n_val)
    return _build_episodes_frame(
        episodes,
        definition="D4",
        parameter=n_val,
        open_time=open_time,
        high=high,
        low=low,
        close=close,
        prev_atr=prev_atr,
        interval_ms=step,
    )


def momentum_burst(bars: pd.DataFrame, interval_ms: int, w: int) -> tuple[pd.DataFrame, int]:
    """Detect D5 trailing quantile momentum bursts and return (episodes, bars_without_threshold)."""
    validate_bars(bars)
    step = _require_positive_int(interval_ms, "interval_ms")
    w_val = _require_positive_int(w, "w")
    if len(bars) == 0:
        return _empty_episodes_frame(), 0

    open_time, high, low, close = _extract_bar_arrays(bars)
    prev_atr = atr_prev(bars)
    episodes, _, no_thresh_count = _d5_core(close, w_val)
    frame = _build_episodes_frame(
        episodes,
        definition="D5",
        parameter=w_val,
        open_time=open_time,
        high=high,
        low=low,
        close=close,
        prev_atr=prev_atr,
        interval_ms=step,
    )
    return frame, no_thresh_count


def all_episodes(bars: pd.DataFrame, interval_ms: int) -> tuple[pd.DataFrame, dict[int, int]]:
    """Validate bars and run all five episode definitions across all fixed parameters."""
    validate_bars(bars)
    step = _require_positive_int(interval_ms, "interval_ms")

    if len(bars) == 0:
        return _empty_episodes_frame(), {w: 0 for w in D5_W}

    open_time, high, low, close = _extract_bar_arrays(bars)
    prev_atr = atr_prev(bars)

    def _to_frame(definition: str, parameter: int, ep: list[tuple[int, int, int, int, bool]]) -> pd.DataFrame:
        return _build_episodes_frame(
            ep,
            definition=definition,
            parameter=parameter,
            open_time=open_time,
            high=high,
            low=low,
            close=close,
            prev_atr=prev_atr,
            interval_ms=step,
        )

    frames: list[pd.DataFrame] = []
    for k in D1_K:
        ep, _ = _d1_core(close, prev_atr, k)
        frames.append(_to_frame("D1", k, ep))
    for n in D2_N:
        ep, _ = _d2_core(high, low, close, n)
        frames.append(_to_frame("D2", n, ep))
    frames.append(_to_frame("D3", 0, _d3_core(close)))
    for n in D4_N:
        ep, _ = _d4_core(close, prev_atr, n)
        frames.append(_to_frame("D4", n, ep))

    missing_counts: dict[int, int] = {}
    for w in D5_W:
        ep, _, no_thresh = _d5_core(close, w)
        missing_counts[w] = no_thresh
        frames.append(_to_frame("D5", w, ep))

    non_empty = [frame for frame in frames if not frame.empty]
    if not non_empty:
        return _empty_episodes_frame(), missing_counts
    return pd.concat(non_empty, ignore_index=True), missing_counts


def known_states(bars: pd.DataFrame, interval_ms: int) -> pd.DataFrame:
    """Return causal int8 state/signal columns known at each bar close (D1, D2, D4, D5)."""
    _require_positive_int(interval_ms, "interval_ms")
    missing = [col for col in ("high", "low", "close") if col not in bars.columns]
    if missing:
        raise ValueError(f"bars missing required columns: {missing}")

    high = bars["high"].to_numpy(dtype=np.float64)
    low = bars["low"].to_numpy(dtype=np.float64)
    close = bars["close"].to_numpy(dtype=np.float64)
    prev_atr = atr_prev(bars)

    cols: dict[str, np.ndarray] = {}
    for k in D1_K:
        _, states = _d1_core(close, prev_atr, k)
        cols[f"D1_{k}"] = states
    for n in D2_N:
        _, states = _d2_core(high, low, close, n)
        cols[f"D2_{n}"] = states
    for n in D4_N:
        _, states = _d4_core(close, prev_atr, n)
        cols[f"D4_{n}"] = states
    for w in D5_W:
        _, states, _ = _d5_core(close, w)
        cols[f"D5_{w}"] = states

    return pd.DataFrame(cols, index=bars.index)
