"""Generic point-in-time series and event tables with integer millisecond UTC timestamps."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

MIN_MS = 1_262_304_000_000  # 2010-01-01, so that seconds are rejected
MAX_MS = 4_102_444_800_000  # 2100-01-01, so that microseconds are rejected
MISSING_TIME = -1

_HOUR_MS = 3_600_000.0


def _require_int(value: object, name: str, *, minimum: int) -> int:
    """Validate that a scalar parameter is a non-boolean integer >= minimum."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, np.integer)):
        raise ValueError(f"{name} must be an integer, got {type(value).__name__}")
    out = int(value)
    if out < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {out}")
    return out


def _validate_keys(column: pd.Series) -> list[str]:
    """Validate that every entry in a Series is a non-empty Python str."""
    keys = column.tolist()
    if not all(isinstance(k, str) and len(k) > 0 for k in keys):
        raise ValueError("key must be non-empty strings in every row")
    return keys


def _coerce_optional_ms(column: pd.Series, name: str, *, default: int) -> tuple[np.ndarray, np.ndarray]:
    """Convert an optional timestamp column, filling missing entries with default."""
    missing = column.isna().to_numpy(dtype=bool)
    if missing.all():
        return np.full(len(column), default, dtype=np.int64), missing

    present = column[~missing]
    if present.dtype == object:
        items = present.tolist()
        if any(
            isinstance(v, (bool, np.bool_)) or not isinstance(v, (int, np.integer, float, np.floating)) for v in items
        ):
            raise ValueError(f"{name} must have integer or float dtype, got object")
        has_float = any(isinstance(v, (float, np.floating)) for v in items)
        if not has_float and any(v < MIN_MS or v > MAX_MS for v in items):
            raise ValueError(f"{name} has values outside [{MIN_MS}, {MAX_MS}]")
        present_arr = np.asarray(items, dtype=np.float64 if has_float else np.int64)
        parsed = as_ms(present_arr, name)
    else:
        parsed = as_ms(present, name)

    out = np.full(len(column), default, dtype=np.int64)
    out[~missing] = parsed
    return out, missing


def as_ms(values: object, name: str) -> np.ndarray:
    """Validate and convert 1-D timestamps to an int64 epoch-millisecond array."""
    arr = np.asarray(values)
    if arr.ndim != 1:
        raise ValueError(f"{name} must be 1-D, got {arr.ndim}-D")

    if np.issubdtype(arr.dtype, np.bool_):
        raise ValueError(f"{name} must have integer or whole float dtype, got bool")

    if np.issubdtype(arr.dtype, np.integer):
        if arr.size == 0:
            return np.empty(0, dtype=np.int64)
        if (arr < MIN_MS).any() or (arr > MAX_MS).any():
            raise ValueError(f"{name} has values outside [{MIN_MS}, {MAX_MS}]")
        return np.array(arr, dtype=np.int64, copy=True)

    if np.issubdtype(arr.dtype, np.floating):
        if arr.size == 0:
            return np.empty(0, dtype=np.int64)
        if not np.isfinite(arr).all():
            raise ValueError(f"{name} contains non-finite values")
        if not np.array_equal(arr, np.floor(arr)):
            raise ValueError(f"{name} contains fractional timestamps")
        if (arr < MIN_MS).any() or (arr > MAX_MS).any():
            raise ValueError(f"{name} has values outside [{MIN_MS}, {MAX_MS}]")
        return arr.astype(np.int64)

    raise ValueError(f"{name} must have integer or float dtype, got {arr.dtype}")


@dataclass(frozen=True)
class Series:
    """Validated point-in-time series sorted by (key, time, available_at)."""

    name: str
    frame: pd.DataFrame


def make_series(name: str, frame: pd.DataFrame, *, lag_ms: int | None = None) -> Series:
    """Build a validated point-in-time Series from a DataFrame."""
    required = {"time", "key", "value"}
    missing_cols = required - set(frame.columns)
    if missing_cols:
        raise ValueError(f"missing required columns: {sorted(missing_cols)}")

    has_available_at = "available_at" in frame.columns
    has_lag = lag_ms is not None
    if has_available_at == has_lag:
        raise ValueError("provide exactly one of lag_ms or an available_at column")

    lag_val = _require_int(lag_ms, "lag_ms", minimum=0) if has_lag else 0

    if len(frame) == 0:
        empty = pd.DataFrame(
            {
                "time": np.empty(0, dtype=np.int64),
                "key": pd.Series([], dtype="str"),
                "value": np.empty(0, dtype=np.float64),
                "available_at": np.empty(0, dtype=np.int64),
            }
        )
        return Series(name=name, frame=empty)

    time_arr = as_ms(frame["time"], "time")
    if has_lag:
        if lag_val > MAX_MS:
            raise ValueError(f"available_at has values outside [{MIN_MS}, {MAX_MS}]")
        avail_arr = as_ms(time_arr + np.int64(lag_val), "available_at")
    else:
        avail_arr = as_ms(frame["available_at"], "available_at")

    keys = _validate_keys(frame["key"])

    val_arr = np.asarray(frame["value"])
    if np.issubdtype(val_arr.dtype, np.bool_) or not (
        np.issubdtype(val_arr.dtype, np.integer) or np.issubdtype(val_arr.dtype, np.floating)
    ):
        raise ValueError("value must be numeric")
    values_arr = val_arr.astype(np.float64)
    if not np.isfinite(values_arr).all():
        raise ValueError("value must be finite in every row")

    clean = pd.DataFrame(
        {
            "time": time_arr,
            "key": pd.Series(keys, dtype="str"),
            "value": values_arr,
            "available_at": avail_arr,
        }
    )
    if clean.duplicated(subset=["key", "time", "available_at"]).any():
        raise ValueError("duplicate (key, time, available_at) rows are not allowed")

    clean = clean.sort_values(["key", "time", "available_at"], kind="mergesort").reset_index(drop=True)
    return Series(name=name, frame=clean)


def asof(series: Series, decision_times: object, key: str, *, max_age_ms: int | None = None) -> pd.DataFrame:
    """Return the latest known observation for key at each decision time without look-ahead."""
    max_age_val = _require_int(max_age_ms, "max_age_ms", minimum=0) if max_age_ms is not None else None
    dt = as_ms(decision_times, "decision_times")
    n = len(dt)

    if n == 0:
        return pd.DataFrame(
            {
                "value": np.empty(0, dtype=np.float64),
                "time": np.empty(0, dtype=np.int64),
                "available_at": np.empty(0, dtype=np.int64),
            }
        )

    sub = series.frame[series.frame["key"] == key]
    m = len(sub)
    if m == 0:
        return pd.DataFrame(
            {
                "value": np.full(n, np.nan, dtype=np.float64),
                "time": np.full(n, MISSING_TIME, dtype=np.int64),
                "available_at": np.full(n, MISSING_TIME, dtype=np.int64),
            }
        )

    time_raw = sub["time"].to_numpy(dtype=np.int64)
    avail_raw = sub["available_at"].to_numpy(dtype=np.int64)
    val_raw = sub["value"].to_numpy(dtype=np.float64)

    # A row is visible at t iff available_at <= t and time <= t, i.e. max(available_at, time) <= t.
    effective = np.maximum(avail_raw, time_raw)
    order = np.lexsort((avail_raw, time_raw, effective))
    eff_s = effective[order]
    time_s = time_raw[order]
    avail_s = avail_raw[order]
    val_s = val_raw[order]

    time_list = time_s.tolist()
    avail_list = avail_s.tolist()
    best_idx = np.empty(m, dtype=np.int64)
    best = 0
    best_time = time_list[0]
    best_avail = avail_list[0]
    best_idx[0] = 0
    for i in range(1, m):
        ti = time_list[i]
        ai = avail_list[i]
        if ti > best_time or (ti == best_time and ai > best_avail):
            best = i
            best_time = ti
            best_avail = ai
        best_idx[i] = best

    pos = np.searchsorted(eff_s, dt, side="right") - 1
    has_cand = pos >= 0
    safe_pos = np.where(has_cand, pos, 0)
    winners = best_idx[safe_pos]

    out_val = np.where(has_cand, val_s[winners], np.nan)
    out_time = np.where(has_cand, time_s[winners], MISSING_TIME)
    out_avail = np.where(has_cand, avail_s[winners], MISSING_TIME)

    if max_age_val is not None and max_age_val <= MAX_MS:
        expired = has_cand & ((dt - out_time) > max_age_val)
        out_val = np.where(expired, np.nan, out_val)
        out_time = np.where(expired, MISSING_TIME, out_time)
        out_avail = np.where(expired, MISSING_TIME, out_avail)

    return pd.DataFrame(
        {
            "value": out_val.astype(np.float64, copy=False),
            "time": out_time.astype(np.int64, copy=False),
            "available_at": out_avail.astype(np.int64, copy=False),
        }
    )


def decision_times(open_times: object, interval_ms: int) -> np.ndarray:
    """Return bar close times.

    A value public exactly at the close may be used, so a series made of bars of
    the same interval takes ``lag_ms`` equal to that interval.
    """
    step = _require_int(interval_ms, "interval_ms", minimum=1)
    times = as_ms(open_times, "open_times")
    if step > MAX_MS:
        raise ValueError(f"interval_ms exceeds MAX_MS ({MAX_MS})")
    out = times + np.int64(step)
    if out.size > 0 and (out > MAX_MS).any():
        raise ValueError(f"decision_times has values outside [{MIN_MS}, {MAX_MS}]")
    return out


def assert_point_in_time(decision: object, available_at: object) -> None:
    """Raise AssertionError with offending row count if any known available_at exceeds its decision time."""
    dec_arr = as_ms(decision, "decision")
    avail_raw = np.asarray(available_at)
    if avail_raw.ndim != 1:
        raise ValueError(f"available_at must be 1-D, got {avail_raw.ndim}-D")
    if avail_raw.shape != dec_arr.shape:
        raise ValueError(
            f"decision and available_at must have the same length, got {len(dec_arr)} and {len(avail_raw)}"
        )
    if dec_arr.size == 0:
        return

    if np.issubdtype(avail_raw.dtype, np.bool_):
        raise ValueError("available_at must have integer or whole float dtype, got bool")
    if np.issubdtype(avail_raw.dtype, np.integer):
        avail_arr = avail_raw.astype(np.int64, copy=False)
    elif np.issubdtype(avail_raw.dtype, np.floating):
        if not np.isfinite(avail_raw).all() or not np.array_equal(avail_raw, np.floor(avail_raw)):
            raise ValueError("available_at contains non-finite or fractional values")
        avail_arr = avail_raw.astype(np.int64)
    else:
        raise ValueError(f"available_at must have integer or float dtype, got {avail_raw.dtype}")

    known = avail_arr != MISSING_TIME
    if known.any():
        as_ms(avail_arr[known], "available_at")
    offending = int((known & (avail_arr > dec_arr)).sum())
    if offending > 0:
        raise AssertionError(f"point-in-time violation in {offending} row(s)")


def join_series(
    bars: pd.DataFrame,
    interval_ms: int,
    series: Series,
    *,
    key: str,
    column: str,
    max_age_ms: int | None = None,
) -> pd.DataFrame:
    """Join a point-in-time Series onto bar close times and assert no look-ahead."""
    if "openTime" not in bars.columns:
        raise ValueError("bars must have an 'openTime' column")
    if not isinstance(column, str) or len(column) == 0:
        raise ValueError("column must be a non-empty string")

    col_val = column
    col_time = f"{column}_time"
    col_avail = f"{column}_available_at"
    existing = [name for name in (col_val, col_time, col_avail) if name in bars.columns]
    if existing:
        raise ValueError(f"column(s) already exist in bars: {existing}")

    dec = decision_times(bars["openTime"], interval_ms)
    joined = asof(series, dec, key, max_age_ms=max_age_ms)

    out = bars.copy()
    out[col_val] = joined["value"].to_numpy()
    out[col_time] = joined["time"].to_numpy()
    out[col_avail] = joined["available_at"].to_numpy()

    assert_point_in_time(dec, out[col_avail])
    return out


def make_events(frame: pd.DataFrame) -> pd.DataFrame:
    """Validate and normalize an event table with optional retraction timestamps."""
    required = {"time", "key", "available_at"}
    missing_cols = required - set(frame.columns)
    if missing_cols:
        raise ValueError(f"missing required columns: {sorted(missing_cols)}")

    if len(frame) == 0:
        return pd.DataFrame(
            {
                "time": np.empty(0, dtype=np.int64),
                "key": pd.Series([], dtype="str"),
                "available_at": np.empty(0, dtype=np.int64),
                "retracted_at": np.empty(0, dtype=np.int64),
            }
        )

    time_arr = as_ms(frame["time"], "time")
    avail_arr = as_ms(frame["available_at"], "available_at")
    keys = _validate_keys(frame["key"])

    if "retracted_at" in frame.columns:
        retract_arr, missing_ret = _coerce_optional_ms(frame["retracted_at"], "retracted_at", default=MAX_MS)
        present_mask = ~missing_ret
        if present_mask.any() and (retract_arr[present_mask] <= avail_arr[present_mask]).any():
            raise ValueError("retracted_at must be > available_at")
    else:
        retract_arr = np.full(len(frame), MAX_MS, dtype=np.int64)

    clean = pd.DataFrame(
        {
            "time": time_arr,
            "key": pd.Series(keys, dtype="str"),
            "available_at": avail_arr,
            "retracted_at": retract_arr,
        }
    )
    if clean.duplicated(subset=["key", "time", "available_at"]).any():
        raise ValueError("duplicate (key, time, available_at) rows are not allowed")

    return clean.sort_values(["time", "key", "available_at"], kind="mergesort").reset_index(drop=True)


def _prepare_event_query(
    events: pd.DataFrame, decision_times_input: object, key: str | None
) -> tuple[pd.DataFrame, np.ndarray]:
    """Validate event query inputs and apply optional key filtering."""
    ev = make_events(events)
    dt = as_ms(decision_times_input, "decision_times")
    if key is not None:
        ev = ev[ev["key"] == key]
    return ev, dt


def next_known_event(events: pd.DataFrame, decision_times: object, *, key: str | None = None) -> pd.DataFrame:
    """Return the earliest future event known and unretracted at each decision time."""
    ev, dt = _prepare_event_query(events, decision_times, key)
    n = len(dt)
    if n == 0:
        return pd.DataFrame({"time": np.empty(0, dtype=np.int64), "hours": np.empty(0, dtype=np.float64)})
    if len(ev) == 0:
        return pd.DataFrame(
            {"time": np.full(n, MISSING_TIME, dtype=np.int64), "hours": np.full(n, np.nan, dtype=np.float64)}
        )

    order = np.argsort(dt, kind="mergesort")
    dt_sorted = dt[order]
    res_sorted = np.full(n, MISSING_TIME, dtype=np.int64)

    ev_times = ev["time"].to_numpy(dtype=np.int64).tolist()
    ev_avails = ev["available_at"].to_numpy(dtype=np.int64).tolist()
    ev_retracts = ev["retracted_at"].to_numpy(dtype=np.int64).tolist()

    # Traverse latest-to-earliest so earlier events overwrite later ones on active intervals.
    for i in range(len(ev_times) - 1, -1, -1):
        ev_t = ev_times[i]
        lo = ev_avails[i]
        hi = ev_t if ev_t < ev_retracts[i] else ev_retracts[i]
        if lo >= hi:
            continue
        start = int(np.searchsorted(dt_sorted, lo, side="left"))
        stop = int(np.searchsorted(dt_sorted, hi, side="left"))
        if start < stop:
            res_sorted[start:stop] = ev_t

    out_time = np.empty(n, dtype=np.int64)
    out_time[order] = res_sorted
    out_hours = np.where(out_time != MISSING_TIME, (out_time - dt) / _HOUR_MS, np.nan)
    return pd.DataFrame({"time": out_time, "hours": out_hours.astype(np.float64, copy=False)})


def last_known_event(events: pd.DataFrame, decision_times: object, *, key: str | None = None) -> pd.DataFrame:
    """Return the latest past event known at each decision time that was not retracted before occurring."""
    ev, dt = _prepare_event_query(events, decision_times, key)
    n = len(dt)
    if n == 0:
        return pd.DataFrame({"time": np.empty(0, dtype=np.int64), "hours": np.empty(0, dtype=np.float64)})
    if len(ev) == 0:
        return pd.DataFrame(
            {"time": np.full(n, MISSING_TIME, dtype=np.int64), "hours": np.full(n, np.nan, dtype=np.float64)}
        )

    order = np.argsort(dt, kind="mergesort")
    dt_sorted = dt[order]
    res_sorted = np.full(n, MISSING_TIME, dtype=np.int64)

    ev_times = ev["time"].to_numpy(dtype=np.int64).tolist()
    ev_avails = ev["available_at"].to_numpy(dtype=np.int64).tolist()
    ev_retracts = ev["retracted_at"].to_numpy(dtype=np.int64).tolist()

    # Traverse earliest-to-latest so later qualifying events overwrite earlier ones.
    for ev_t, ev_a, ev_r in zip(ev_times, ev_avails, ev_retracts, strict=True):
        if ev_r <= ev_t:
            continue
        lo = ev_t if ev_t >= ev_a else ev_a
        start = int(np.searchsorted(dt_sorted, lo, side="left"))
        if start < n:
            res_sorted[start:] = ev_t

    out_time = np.empty(n, dtype=np.int64)
    out_time[order] = res_sorted
    out_hours = np.where(out_time != MISSING_TIME, (dt - out_time) / _HOUR_MS, np.nan)
    return pd.DataFrame({"time": out_time, "hours": out_hours.astype(np.float64, copy=False)})
