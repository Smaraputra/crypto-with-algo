"""Rule trades, funding, the naive baseline, surrogate bars and the volatility tercile. SANDBOX, exploration, no claim.

A rule seen at the close of bar k fills at the OPEN of bar k + 1, on entry and on exit, so no price of the
bar that produced a signal is traded. The delayed arm fills one bar later on both sides.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd

from r4.stats import circular_block_shuffle
from sandbox.bars import BAR_COLUMNS
from sandbox.series import as_ms

HOUR_MS = 3_600_000
DAY_MS = 86_400_000
DEFAULT_FUNDING_HOURS = 8
RV_DAYS = 30
RV_MIN_SHARE = 0.9
TERCILE_DAYS = 365

TRADE_COLUMNS = (
    "sign",
    "signalIdx",
    "exitSignalIdx",
    "entryIdx",
    "exitIdx",
    "entryTime",
    "exitTime",
    "entryPrice",
    "exitPrice",
    "gross",
    "markedOpen",
    "year",
)

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)
_HALF_HOUR_MS = HOUR_MS // 2
_HOURLY_MIN_RV_COUNT = round(RV_MIN_SHARE * RV_DAYS * 24)
_DAILY_MIN_RV_COUNT = round(RV_MIN_SHARE * RV_DAYS)
_HOURLY_MAX_AGE_MS = 24 * HOUR_MS
_DAILY_MAX_AGE_MS = 3 * DAY_MS


def _require_bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{name} must be a bool, got {type(value).__name__}")
    return value


def _require_int(value: object, name: str, *, minimum: int) -> int:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, np.integer)):
        raise ValueError(f"{name} must be an integer, got {type(value).__name__}")
    out = int(value)
    if out < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {out}")
    return out


def _require_columns(frame: object, required: tuple[str, ...] | frozenset[str], frame_name: str) -> pd.DataFrame:
    if not isinstance(frame, pd.DataFrame):
        raise ValueError(f"{frame_name} must be a DataFrame, got {type(frame).__name__}")
    missing = [col for col in required if col not in frame.columns]
    if missing:
        raise ValueError(f"{frame_name} missing required columns: {missing}")
    return frame


def _int64_column(frame: pd.DataFrame, col: str, frame_name: str) -> np.ndarray:
    ser = frame[col]
    if pd.api.types.is_bool_dtype(ser.dtype) or not pd.api.types.is_integer_dtype(ser.dtype):
        raise ValueError(f"{frame_name}.{col} must have integer dtype")
    if ser.isna().any():
        raise ValueError(f"{frame_name}.{col} must not contain missing values")
    return ser.to_numpy(dtype=np.int64)


def _float64_column(
    frame: pd.DataFrame,
    col: str,
    frame_name: str,
    *,
    require_finite: bool = False,
    require_positive: bool = False,
) -> np.ndarray:
    ser = frame[col]
    if pd.api.types.is_bool_dtype(ser.dtype) or not pd.api.types.is_numeric_dtype(ser.dtype):
        raise ValueError(f"{frame_name}.{col} must have numeric dtype")
    arr = ser.to_numpy(dtype=np.float64, na_value=np.nan)
    if require_finite and not np.isfinite(arr).all():
        raise ValueError(f"{frame_name}.{col} must be finite")
    if require_positive and not (arr > 0.0).all():
        raise ValueError(f"{frame_name}.{col} must be greater than 0")
    return arr


def _sign_column(frame: pd.DataFrame, frame_name: str) -> np.ndarray:
    arr = _float64_column(frame, "sign", frame_name, require_finite=True)
    if not np.isin(arr, (-1.0, 1.0)).all():
        raise ValueError(f"{frame_name}.sign must be +1 or -1")
    return arr.astype(np.int64)


def _bool_column(frame: pd.DataFrame, col: str, frame_name: str) -> np.ndarray:
    ser = frame[col]
    if not pd.api.types.is_bool_dtype(ser.dtype):
        raise ValueError(f"{frame_name}.{col} must have bool dtype")
    if ser.isna().any():
        raise ValueError(f"{frame_name}.{col} must not contain missing values")
    return ser.to_numpy(dtype=bool)


def _strictly_increasing_open_times(bars: pd.DataFrame, frame_name: str = "bars") -> np.ndarray:
    ot = _int64_column(bars, "openTime", frame_name)
    if len(ot) > 1 and not (ot[1:] > ot[:-1]).all():
        raise ValueError(f"{frame_name}.openTime must be strictly increasing")
    return ot


def _empty_trades_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "sign": np.empty(0, dtype=np.int64),
            "signalIdx": np.empty(0, dtype=np.int64),
            "exitSignalIdx": np.empty(0, dtype=np.int64),
            "entryIdx": np.empty(0, dtype=np.int64),
            "exitIdx": np.empty(0, dtype=np.int64),
            "entryTime": np.empty(0, dtype=np.int64),
            "exitTime": np.empty(0, dtype=np.int64),
            "entryPrice": np.empty(0, dtype=np.float64),
            "exitPrice": np.empty(0, dtype=np.float64),
            "gross": np.empty(0, dtype=np.float64),
            "markedOpen": np.empty(0, dtype=bool),
            "year": np.empty(0, dtype=np.int64),
        }
    )


def _utc_year(ms: int) -> int:
    return (_EPOCH_UTC + timedelta(milliseconds=ms)).year


def rule_trades(
    episodes: pd.DataFrame,
    bars: pd.DataFrame,
    interval_ms: int,
    *,
    delay: int = 0,
    mark_open_at_end: bool,
) -> tuple[pd.DataFrame, int]:
    """Turn episode definitions into executed trades filling at next-bar open."""
    _require_columns(episodes, ("sign", "knownIdx", "endIdx", "complete"), "episodes")
    _require_columns(bars, ("openTime", "open", "close"), "bars")
    step_ms = _require_int(interval_ms, "interval_ms", minimum=1)
    delay_bars = _require_int(delay, "delay", minimum=0)
    mark_end = _require_bool(mark_open_at_end, "mark_open_at_end")

    n_bars = len(bars)
    if n_bars > 0:
        open_times = _strictly_increasing_open_times(bars)
        opens = _float64_column(bars, "open", "bars", require_finite=True, require_positive=True)
        closes = _float64_column(bars, "close", "bars", require_finite=True, require_positive=True)
    else:
        open_times = np.empty(0, dtype=np.int64)
        opens = np.empty(0, dtype=np.float64)
        closes = np.empty(0, dtype=np.float64)

    if len(episodes) == 0:
        return _empty_trades_frame(), 0

    ep_signs = _sign_column(episodes, "episodes")
    ep_known = _int64_column(episodes, "knownIdx", "episodes")
    ep_end = _int64_column(episodes, "endIdx", "episodes")
    ep_complete = _bool_column(episodes, "complete", "episodes")

    if (ep_known < 0).any() or (ep_known >= n_bars).any():
        raise ValueError(f"episodes.knownIdx must be in 0 .. {n_bars - 1}")
    if (ep_end < 0).any() or (ep_end >= n_bars).any():
        raise ValueError(f"episodes.endIdx must be in 0 .. {n_bars - 1}")

    signs_out: list[int] = []
    signal_idxs: list[int] = []
    exit_signal_idxs: list[int] = []
    entry_idxs: list[int] = []
    exit_idxs: list[int] = []
    entry_times: list[int] = []
    exit_times: list[int] = []
    entry_prices: list[float] = []
    exit_prices: list[float] = []
    gross_out: list[float] = []
    marked_out: list[bool] = []
    years_out: list[int] = []

    dropped = 0
    ot_list = open_times.tolist()
    open_list = opens.tolist()
    last_idx = n_bars - 1
    last_close = float(closes[last_idx])
    last_close_time = int(ot_list[last_idx]) + step_ms

    for sign, known_idx, end_idx, complete in zip(
        ep_signs.tolist(),
        ep_known.tolist(),
        ep_end.tolist(),
        ep_complete.tolist(),
        strict=True,
    ):
        entry_idx = known_idx + 1 + delay_bars
        if entry_idx >= n_bars:
            dropped += 1
            continue

        raw_exit_idx = end_idx + 1 + delay_bars
        if complete and raw_exit_idx < n_bars:
            exit_idx = raw_exit_idx
            exit_time = int(ot_list[exit_idx])
            exit_price = float(open_list[exit_idx])
            marked_open = False
        else:
            if not mark_end:
                dropped += 1
                continue
            exit_idx = last_idx
            exit_time = last_close_time
            exit_price = last_close
            marked_open = True

        if exit_idx < entry_idx:
            raise ValueError(f"exit bar ({exit_idx}) is before entry bar ({entry_idx})")

        entry_time = int(ot_list[entry_idx])
        entry_price = float(open_list[entry_idx])
        gross = float(sign) * math.log(exit_price / entry_price)

        signs_out.append(sign)
        signal_idxs.append(known_idx)
        exit_signal_idxs.append(end_idx)
        entry_idxs.append(entry_idx)
        exit_idxs.append(exit_idx)
        entry_times.append(entry_time)
        exit_times.append(exit_time)
        entry_prices.append(entry_price)
        exit_prices.append(exit_price)
        gross_out.append(gross)
        marked_out.append(marked_open)
        years_out.append(_utc_year(entry_time))

    if not signs_out:
        return _empty_trades_frame(), dropped

    frame = pd.DataFrame(
        {
            "sign": np.array(signs_out, dtype=np.int64),
            "signalIdx": np.array(signal_idxs, dtype=np.int64),
            "exitSignalIdx": np.array(exit_signal_idxs, dtype=np.int64),
            "entryIdx": np.array(entry_idxs, dtype=np.int64),
            "exitIdx": np.array(exit_idxs, dtype=np.int64),
            "entryTime": np.array(entry_times, dtype=np.int64),
            "exitTime": np.array(exit_times, dtype=np.int64),
            "entryPrice": np.array(entry_prices, dtype=np.float64),
            "exitPrice": np.array(exit_prices, dtype=np.float64),
            "gross": np.array(gross_out, dtype=np.float64),
            "markedOpen": np.array(marked_out, dtype=bool),
            "year": np.array(years_out, dtype=np.int64),
        }
    )
    return frame, dropped


def net_of_cost(trades: pd.DataFrame, cost_per_side: object) -> np.ndarray:
    """Compute gross - 2 * cost_per_side for a scalar or per-trade non-negative finite cost."""
    _require_columns(trades, ("gross",), "trades")
    gross = _float64_column(trades, "gross", "trades")

    if isinstance(cost_per_side, (bool, np.bool_)):
        raise ValueError("cost_per_side must be numeric, got bool")

    cost_arr = np.asarray(cost_per_side)
    if np.issubdtype(cost_arr.dtype, np.bool_) or not np.issubdtype(cost_arr.dtype, np.number):
        raise ValueError(f"cost_per_side must have numeric dtype, got {cost_arr.dtype}")

    if cost_arr.ndim == 0:
        c_val = float(cost_arr.item())
        if not math.isfinite(c_val) or c_val < 0.0:
            raise ValueError(f"cost_per_side must be finite and >= 0, got {c_val}")
        return (gross - 2.0 * c_val).astype(np.float64, copy=False)

    if cost_arr.ndim == 1:
        if len(cost_arr) != len(trades):
            raise ValueError(f"cost_per_side length ({len(cost_arr)}) must match trades ({len(trades)})")
        c_vec = cost_arr.astype(np.float64, copy=False)
        if not np.isfinite(c_vec).all() or (c_vec < 0.0).any():
            raise ValueError("cost_per_side must be finite and >= 0 in every row")
        return (gross - 2.0 * c_vec).astype(np.float64, copy=False)

    raise ValueError(f"cost_per_side must be scalar or 1-D, got {cost_arr.ndim}-D")


def trade_funding(trades: pd.DataFrame, funding: pd.DataFrame | None) -> pd.DataFrame:
    """Compute funding paid and coverage per trade over rounded whole-hour settlements.

    `atIntervalChange` is True when the settlements bracketing a trade state more than one funding
    interval. A study reports how many uncovered trades sit there, because the coverage rule can read a
    change to a shorter interval as a gap.
    """
    _require_columns(trades, ("sign", "entryTime", "exitTime"), "trades")
    n_trades = len(trades)
    if n_trades > 0:
        signs = _sign_column(trades, "trades")
        entry_times = _int64_column(trades, "entryTime", "trades")
        exit_times = _int64_column(trades, "exitTime", "trades")
        if (exit_times < entry_times).any():
            raise ValueError("trades.exitTime must be >= trades.entryTime")
    else:
        signs = np.empty(0, dtype=np.int64)
        entry_times = np.empty(0, dtype=np.int64)
        exit_times = np.empty(0, dtype=np.int64)

    unknown = {
        "fundingPaid": np.full(n_trades, np.nan, dtype=np.float64),
        "covered": np.zeros(n_trades, dtype=bool),
        "atIntervalChange": np.zeros(n_trades, dtype=bool),
    }
    if funding is None:
        return pd.DataFrame(unknown)

    _require_columns(funding, ("time", "rate", "intervalHours"), "funding")
    if len(funding) == 0:
        return pd.DataFrame(unknown)

    raw_times = _int64_column(funding, "time", "funding")
    raw_rates = _float64_column(funding, "rate", "funding", require_finite=True)
    raw_intervals = _float64_column(funding, "intervalHours", "funding")

    missing_ih = np.isnan(raw_intervals)
    present_ih = raw_intervals[~missing_ih]
    if present_ih.size > 0 and (not np.isfinite(present_ih).all() or (present_ih <= 0.0).any()):
        raise ValueError("funding.intervalHours must be positive and finite when present")
    intervals_h = np.where(missing_ih, float(DEFAULT_FUNDING_HOURS), raw_intervals)

    rounded_times = ((raw_times + _HALF_HOUR_MS) // HOUR_MS) * HOUR_MS
    order = np.argsort(rounded_times, kind="mergesort")
    s_times = rounded_times[order]
    s_rates = raw_rates[order]
    s_intervals_ms = intervals_h[order] * float(HOUR_MS)

    if len(s_times) > 1 and (s_times[1:] == s_times[:-1]).any():
        raise ValueError("duplicate funding rows in the same rounded hour")

    if n_trades == 0:
        return pd.DataFrame(unknown)

    m = len(s_times)
    bad_gaps = np.zeros(m, dtype=np.int64)
    if m > 1:
        gap_ms = (s_times[1:] - s_times[:-1]).astype(np.float64)
        bad_gaps[1:] = (gap_ms > s_intervals_ms[1:]).astype(np.int64)
    bad_prefix = np.cumsum(bad_gaps)
    changes = np.zeros(m, dtype=np.int64)
    if m > 1:
        changes[1:] = (s_intervals_ms[1:] != s_intervals_ms[:-1]).astype(np.int64)
    change_prefix = np.cumsum(changes)

    i0_arr = np.searchsorted(s_times, entry_times, side="right") - 1
    cand_i1 = np.searchsorted(s_times, exit_times, side="left")
    stop_arr = np.searchsorted(s_times, exit_times, side="right")

    last_time = int(s_times[-1])
    last_interval_ms = float(s_intervals_ms[-1])
    rates_list = s_rates.tolist()

    paid_out = np.full(n_trades, np.nan, dtype=np.float64)
    covered_out = np.zeros(n_trades, dtype=bool)
    # The settlements bracketing each trade, clipped to the ones that exist.
    first_rows = np.maximum(i0_arr, 0)
    last_rows = np.minimum(cand_i1, m - 1)
    at_change_out = change_prefix[last_rows] - change_prefix[first_rows] > 0

    for idx, (sign, exit_t, i0, ci1, stop) in enumerate(
        zip(signs.tolist(), exit_times.tolist(), i0_arr.tolist(), cand_i1.tolist(), stop_arr.tolist(), strict=True)
    ):
        if i0 < 0:
            continue
        if ci1 < m:
            i1 = ci1
        else:
            if float(exit_t - last_time) >= last_interval_ms:
                continue
            i1 = m - 1

        if bad_prefix[i1] - bad_prefix[i0] != 0:
            continue

        total_rate = math.fsum(rates_list[i0 + 1 : stop])
        paid = 0.0 if total_rate == 0.0 else float(sign) * total_rate
        paid_out[idx] = paid
        covered_out[idx] = True

    return pd.DataFrame({"fundingPaid": paid_out, "covered": covered_out, "atIntervalChange": at_change_out})


def baseline_episodes(bars: pd.DataFrame) -> pd.DataFrame:
    """Return runs of the naive baseline holding the sign of the mean log return so far."""
    _require_columns(bars, ("close",), "bars")
    n = len(bars)
    if n > 0:
        closes = _float64_column(bars, "close", "bars", require_finite=True, require_positive=True)
    else:
        closes = np.empty(0, dtype=np.float64)

    if n < 2:
        return pd.DataFrame(
            {
                "sign": np.empty(0, dtype=np.int64),
                "knownIdx": np.empty(0, dtype=np.int64),
                "endIdx": np.empty(0, dtype=np.int64),
                "complete": np.empty(0, dtype=bool),
            }
        )

    log_ret = np.log(closes[1:] / closes[:-1])
    mean_so_far = np.cumsum(log_ret) / np.arange(1, n, dtype=np.float64)
    sides = np.where(mean_so_far > 0.0, 1, -1).astype(np.int64).tolist()

    signs: list[int] = []
    known_idxs: list[int] = []
    end_idxs: list[int] = []
    completes: list[bool] = []

    run_sign = sides[0]
    run_start = 1
    for pos in range(1, len(sides)):
        bar_idx = pos + 1
        side = sides[pos]
        if side != run_sign:
            signs.append(run_sign)
            known_idxs.append(run_start)
            end_idxs.append(bar_idx)
            completes.append(True)
            run_sign = side
            run_start = bar_idx

    signs.append(run_sign)
    known_idxs.append(run_start)
    end_idxs.append(n - 1)
    completes.append(False)

    return pd.DataFrame(
        {
            "sign": np.array(signs, dtype=np.int64),
            "knownIdx": np.array(known_idxs, dtype=np.int64),
            "endIdx": np.array(end_idxs, dtype=np.int64),
            "complete": np.array(completes, dtype=bool),
        }
    )


def surrogate_bars(bars: pd.DataFrame, block_len: int, rng: np.random.Generator) -> pd.DataFrame:
    """Build block-shuffled surrogate bars keeping bar 0 and openTime fixed."""
    _require_columns(bars, BAR_COLUMNS, "bars")
    block = _require_int(block_len, "block_len", minimum=1)
    if not isinstance(rng, np.random.Generator):
        raise TypeError(f"rng must be a numpy.random.Generator, got {type(rng).__name__}")
    if len(bars) < 2:
        raise ValueError("bars must have at least 2 rows")

    open_times = _strictly_increasing_open_times(bars)
    opens = _float64_column(bars, "open", "bars", require_finite=True, require_positive=True)
    highs = _float64_column(bars, "high", "bars", require_finite=True, require_positive=True)
    lows = _float64_column(bars, "low", "bars", require_finite=True, require_positive=True)
    closes = _float64_column(bars, "close", "bars", require_finite=True, require_positive=True)
    volumes = _float64_column(bars, "volume", "bars")
    tbv = _float64_column(bars, "takerBuyVolume", "bars")

    rows = np.column_stack(
        (
            np.log(closes[1:] / closes[:-1]),
            opens[1:] / closes[1:],
            highs[1:] / closes[1:],
            lows[1:] / closes[1:],
            volumes[1:],
            tbv[1:],
        )
    )
    shuffled = circular_block_shuffle(rows, block, rng)

    n = len(bars)
    out_close = np.empty(n, dtype=np.float64)
    out_close[0] = closes[0]
    prev_c = float(closes[0])
    shuf_rets = shuffled[:, 0].tolist()
    for t in range(1, n):
        prev_c = prev_c * math.exp(shuf_rets[t - 1])
        out_close[t] = prev_c

    out_open = np.empty(n, dtype=np.float64)
    out_open[0] = opens[0]
    out_open[1:] = out_close[1:] * shuffled[:, 1]

    out_high = np.empty(n, dtype=np.float64)
    out_high[0] = highs[0]
    out_high[1:] = out_close[1:] * shuffled[:, 2]

    out_low = np.empty(n, dtype=np.float64)
    out_low[0] = lows[0]
    out_low[1:] = out_close[1:] * shuffled[:, 3]

    out_volume = np.empty(n, dtype=np.float64)
    out_volume[0] = volumes[0]
    out_volume[1:] = shuffled[:, 4]

    out_tbv = np.empty(n, dtype=np.float64)
    out_tbv[0] = tbv[0]
    out_tbv[1:] = shuffled[:, 5]

    nan_col = np.full(n, np.nan, dtype=np.float64)
    return pd.DataFrame(
        {
            "openTime": open_times.copy(),
            "open": out_open,
            "high": out_high,
            "low": out_low,
            "close": out_close,
            "volume": out_volume,
            "quoteVolume": nan_col,
            "trades": nan_col.copy(),
            "takerBuyVolume": out_tbv,
        }
    )


def _source_terciles(
    bars: pd.DataFrame | None,
    iv_ms: int,
    min_rv_count: int,
    name: str,
) -> tuple[np.ndarray, np.ndarray]:
    if bars is None:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float64)

    _require_columns(bars, ("openTime", "close"), name)
    m = len(bars)
    if m == 0:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float64)

    open_times = _strictly_increasing_open_times(bars, name)
    closes = _float64_column(bars, "close", name, require_finite=True, require_positive=True)
    close_times = open_times + np.int64(iv_ms)

    if m < 2:
        return close_times, np.full(m, np.nan, dtype=np.float64)

    ret = np.full(m, np.nan, dtype=np.float64)
    contiguous = (open_times[1:] - open_times[:-1]) == iv_ms
    raw_ret = np.log(closes[1:] / closes[:-1])
    ret[1:] = np.where(contiguous, raw_ret, np.nan)

    # Nanosecond resolution, so the time based windows below do not depend on how pandas treats coarser units.
    idx = pd.to_datetime(close_times, unit="ms", utc=True).as_unit("ns")
    ret_series = pd.Series(ret, index=idx, dtype="float64")
    rv = ret_series.rolling(f"{RV_DAYS}D", min_periods=min_rv_count).std()
    share = rv.rolling(f"{TERCILE_DAYS}D", min_periods=1).rank(method="max", pct=True)
    share_arr = share.to_numpy(dtype=np.float64, na_value=np.nan)

    min_age_ms = np.int64(TERCILE_DAYS) * np.int64(DAY_MS)
    valid = np.isfinite(share_arr) & ((close_times - open_times[0]) >= min_age_ms)
    terciles = np.full(m, np.nan, dtype=np.float64)
    if valid.any():
        s_valid = share_arr[valid]
        terciles[valid] = np.where(
            s_valid <= (1.0 / 3.0),
            1.0,
            np.where(s_valid <= (2.0 / 3.0), 2.0, 3.0),
        )
    return close_times, terciles


def _lookup_terciles(
    close_times: np.ndarray,
    terciles: np.ndarray,
    query_times: np.ndarray,
    max_age_ms: int,
) -> np.ndarray:
    if len(close_times) == 0:
        return np.full(len(query_times), np.nan, dtype=np.float64)
    idx = np.searchsorted(close_times, query_times, side="right") - 1
    has_bar = idx >= 0
    safe_idx = np.where(has_bar, idx, 0)
    age = query_times - close_times[safe_idx]
    vals = terciles[safe_idx]
    usable = has_bar & (age <= max_age_ms) & np.isfinite(vals)
    return np.where(usable, vals, np.nan)


def vol_tercile(hourly: pd.DataFrame | None, daily: pd.DataFrame | None, at_times: object) -> pd.DataFrame:
    """Return trailing-365d realised-volatility tercile (1h preferred over 1d) at each query timestamp."""
    q_times = as_ms(at_times, "at_times")
    h_close, h_terc = _source_terciles(hourly, HOUR_MS, _HOURLY_MIN_RV_COUNT, "hourly")
    d_close, d_terc = _source_terciles(daily, DAY_MS, _DAILY_MIN_RV_COUNT, "daily")

    if len(q_times) == 0:
        return pd.DataFrame(
            {
                "volTercile": np.empty(0, dtype=np.float64),
                "volSource": pd.Series([], dtype="str"),
            }
        )

    h_vals = _lookup_terciles(h_close, h_terc, q_times, _HOURLY_MAX_AGE_MS)
    d_vals = _lookup_terciles(d_close, d_terc, q_times, _DAILY_MAX_AGE_MS)

    use_h = np.isfinite(h_vals)
    use_d = (~use_h) & np.isfinite(d_vals)
    out_val = np.where(use_h, h_vals, np.where(use_d, d_vals, np.nan)).astype(np.float64, copy=False)
    sources = ["1h" if h else ("1d" if d else "") for h, d in zip(use_h.tolist(), use_d.tolist(), strict=True)]

    return pd.DataFrame(
        {
            "volTercile": out_val,
            "volSource": pd.Series(sources, dtype="str"),
        }
    )
