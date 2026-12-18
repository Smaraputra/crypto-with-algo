"""Horizon-f1 fit gate, training day selection, and the two shift nulls (rules 2, 4 and 5)."""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from horizon.f1 import data, fit, lock, readings, stats

__all__ = [
    "CoinDay",
    "DayResult",
    "HorizonFit",
    "MODES",
    "Provider",
    "day_rows",
    "judged_days",
    "kept_training_days",
    "null_offsets",
    "null_run",
    "rotate",
    "run_fit",
    "training_days",
]

MODES = ("usable", "full_null", "binance_null")


@dataclass
class CoinDay:
    """What the fit stage needs of one coin and day (from features.DayFeatures)."""

    x: np.ndarray  # float64 (DAY_S, 25), NaN where a feature is undefined
    y: np.ndarray  # float64 (DAY_S, 6), columns in readings.NULL_HORIZONS_S order, NaN where undefined
    usable: np.ndarray  # bool (DAY_S,)
    lighter_ok: np.ndarray  # bool (DAY_S,)
    binance_ok: np.ndarray  # bool (DAY_S,)


Provider = Callable[[dt.date, str], CoinDay]  # (day, coin) -> its block; called again whenever a block is needed


def kept_training_days(provider: Provider, days: Sequence[dt.date] | None = None) -> dict[dt.date, bool]:
    """R2.6 for every day of data.span_dates(): True when for EACH coin of lock.COINS
    5 * int(usable.sum()) >= 4 * lock.DAY_S. Always from the real usable flags (the nulls do not change it).
    `days` (default: the whole span) are the days the provider is asked for: a span day outside them is not kept."""
    kept: dict[dt.date, bool] = {d: False for d in data.span_dates()}
    for day in data.span_dates() if days is None else days:
        all_ok = True
        for coin in lock.COINS:
            block = provider(day, coin)
            if 5 * int(block.usable.sum()) < 4 * lock.DAY_S:
                all_ok = False
        kept[day] = all_ok
    return kept


def training_days(kept: Mapping[dt.date, bool], day: dt.date) -> list[dt.date] | None:
    """Rule 2: the kept training days among day - 7 .. day - 1 (in date order; a date not in `kept` counts as not
    kept). None when there are fewer than lock.TRAIN_MIN_DAYS of them: the day has no model."""
    res: list[dt.date] = []
    for k in range(7, 0, -1):
        d = day - dt.timedelta(days=k)
        if kept.get(d, False):
            res.append(d)
    if len(res) < lock.TRAIN_MIN_DAYS:
        return None
    return res


def judged_days() -> tuple[dt.date, ...]:
    """lock.JUDGE_FIRST_DATE .. lock.JUDGE_LAST_DATE inclusive."""
    n_days = (lock.JUDGE_LAST_DATE - lock.JUDGE_FIRST_DATE).days + 1
    return tuple(lock.JUDGE_FIRST_DATE + dt.timedelta(days=i) for i in range(n_days))


def null_offsets(draw: int) -> np.ndarray:
    """Rule 5, R5.2: np.random.default_rng(lock.NULL_SEED + draw).integers(lock.SHIFT_MIN_S, lock.SHIFT_MAX_S + 1,
    size=readings.SPAN_DAYS), int64. Element i belongs to data.span_dates()[i]. draw runs from 1 to
    lock.FIT_NULL_DRAWS; ValueError outside that range."""
    if isinstance(draw, bool) or not isinstance(draw, int) or not (1 <= draw <= lock.FIT_NULL_DRAWS):
        raise ValueError(f"draw {draw} outside range 1..{lock.FIT_NULL_DRAWS}")
    rng = np.random.default_rng(lock.NULL_SEED + draw)
    return rng.integers(lock.SHIFT_MIN_S, lock.SHIFT_MAX_S + 1, size=readings.SPAN_DAYS, dtype=np.int64)


def rotate(a: np.ndarray, offset: int) -> np.ndarray:
    """The value at second t becomes the value of second (t - offset) mod DAY_S of the same day: np.roll(a, offset,
    axis=0). offset 0 returns `a` itself."""
    if offset == 0:
        return a
    return np.roll(a, offset, axis=0)


def day_rows(
    block: CoinDay,
    column: int,
    mode: str,
    offset: int,
    need_target: bool,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The rows of one coin and day for horizon column `column` (index into readings.NULL_HORIZONS_S).
    Returns (seconds, x, y): seconds = int64 indices of the seconds that count, x = float64 (n, 25) their features,
    y = float64 (n,) their targets (NaN where undefined; never NaN when need_target).
    mode "usable" (offset must be 0): the features are block.x, a second counts when block.usable.
    mode "full_null" (R5.3): features = rotate(block.x, offset), a second counts when rotate(block.usable, offset).
    mode "binance_null" (R5.5): features = the 14 Lighter columns of block.x unrotated beside the 11 Binance columns
        of rotate(block.x, offset); a second counts when block.lighter_ok AND rotate(block.binance_ok, offset).
        (With offset 0 this is the real value that null is compared with.)
    In every mode the target is the REAL block.y[:, column] (never rotated), and with need_target a second counts
    only when that target is finite. ValueError for an unknown mode, for mode "usable" with offset != 0, or when a
    counting second has a NaN feature (it cannot: the flags say every feature is defined)."""
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode}")
    if mode == "usable" and offset != 0:
        raise ValueError("mode usable requires offset 0")
    if not (0 <= column < len(readings.NULL_HORIZONS_S)):
        raise ValueError(f"column {column} outside range 0..{len(readings.NULL_HORIZONS_S) - 1}")

    if mode == "usable":
        features = block.x
        count_mask = block.usable
    elif mode == "full_null":
        features = rotate(block.x, offset)
        count_mask = rotate(block.usable, offset)
    elif mode == "binance_null":
        if offset == 0:
            features = block.x
        else:
            features = np.concatenate(
                [block.x[:, : lock.LIGHTER_FEATURES], rotate(block.x[:, lock.LIGHTER_FEATURES :], offset)],
                axis=1,
            )
        count_mask = block.lighter_ok & rotate(block.binance_ok, offset)

    real_y = block.y[:, column]
    if need_target:
        count_mask = count_mask & np.isfinite(real_y)

    seconds = np.flatnonzero(count_mask).astype(np.int64)
    x_rows = np.asarray(features[seconds], dtype=np.float64)
    y_rows = np.asarray(real_y[seconds], dtype=np.float64)

    if np.isnan(x_rows).any():
        raise ValueError("a counting second has a NaN feature")

    return seconds, x_rows, y_rows


@dataclass
class DayResult:
    """One judged day with a model, one horizon."""

    day: dt.date
    train_days: tuple[dt.date, ...]
    models: dict[str, fit.Model]  # {"full": ..., "baseline": ...}
    forecasts: dict[str, dict[str, np.ndarray]]  # coin -> {"seconds": int64 (n,), "full": f* (n,), "baseline": f* (n,)}
    s_coin: dict[str, float]  # coin -> s_coin of the final fit (coins with a forecast)
    sse_full: float
    sse_base: float
    sst: float
    rows: int  # seconds in the R2 sums
    rows_without_forecast: int  # counting seconds with a target of a coin left out of the final fit (R4.6)


@dataclass
class HorizonFit:
    horizon_s: int
    mode: str
    r2_full: float
    r2_base: float
    increment: float  # r2_full - r2_base
    sse_full: float
    sse_base: float
    sst: float
    rows: int
    rows_without_forecast: int
    days: list[DayResult]  # in date order; empty when keep_days is False


def run_fit(
    provider: Provider,
    horizon_s: int,
    mode: str = "usable",
    offsets: np.ndarray | None = None,
    *,
    kept: Mapping[dt.date, bool] | None = None,
    days: Sequence[dt.date] | None = None,
    keep_days: bool = True,
) -> HorizonFit:
    """Orchestrates model fitting and evaluation across judged days for one horizon."""
    if horizon_s not in readings.NULL_HORIZONS_S:
        raise ValueError(f"horizon_s {horizon_s} is not in readings.NULL_HORIZONS_S")
    column = readings.NULL_HORIZONS_S.index(horizon_s)

    if mode not in MODES:
        raise ValueError(f"unknown mode {mode}")

    span = data.span_dates()
    span_index = {d: i for i, d in enumerate(span)}

    if mode == "usable":
        if offsets is not None:
            raise ValueError("offsets must be None for mode usable")
    else:
        if offsets is None:
            raise ValueError(f"offsets must be provided for mode {mode}")
        if not isinstance(offsets, np.ndarray) or offsets.dtype != np.int64 or offsets.shape != (readings.SPAN_DAYS,):
            raise ValueError(f"offsets must be an int64 array of shape ({readings.SPAN_DAYS},)")
        if np.any(offsets < 0) or np.any(offsets >= lock.DAY_S):
            raise ValueError(f"offsets must have all values in [0, {lock.DAY_S})")

    def offset_of(day: dt.date) -> int:
        if offsets is None:
            return 0
        return int(offsets[span_index[day]])

    if kept is None:
        kept = kept_training_days(provider)

    valid_judged = set(judged_days())
    if days is None:
        eval_days = list(judged_days())
    else:
        for d in days:
            if d not in valid_judged:
                raise ValueError(f"day {d} is not a judged day")
        eval_days = sorted(days)

    blocks: dict[tuple[dt.date, str], CoinDay] = {}

    def get_block(day: dt.date, coin: str) -> CoinDay:
        key = (day, coin)
        if key not in blocks:
            blocks[key] = provider(day, coin)
        return blocks[key]

    day_results: list[DayResult] = []
    tot_sse_full = 0.0
    tot_sse_base = 0.0
    tot_sst = 0.0
    tot_rows = 0
    tot_rows_without_forecast = 0

    for d in eval_days:
        cutoff = d - dt.timedelta(days=7)
        for k in list(blocks.keys()):
            if k[0] < cutoff:
                del blocks[k]

        train = training_days(kept, d)
        if train is None:
            continue

        train_days_rows: list[dict[str, tuple[np.ndarray, np.ndarray]]] = []
        for td in train:
            td_rows: dict[str, tuple[np.ndarray, np.ndarray]] = {}
            td_offset = offset_of(td)
            for coin in lock.COINS:
                block = get_block(td, coin)
                sec, x_tr, y_tr = day_rows(block, column, mode, td_offset, need_target=True)
                if len(sec) > 0:
                    td_rows[coin] = (x_tr, y_tr)
            train_days_rows.append(td_rows)

        models = fit.fit_models(train_days_rows)

        d_offset = offset_of(d)
        day_forecasts: dict[str, dict[str, np.ndarray]] = {}
        day_s_coin: dict[str, float] = {}
        day_sse_full = 0.0
        day_sse_base = 0.0
        day_sst = 0.0
        day_rows_count = 0
        day_rows_without_forecast = 0

        for coin in lock.COINS:
            block = get_block(d, coin)
            seconds, x_d, y_d = day_rows(block, column, mode, d_offset, need_target=False)

            if coin not in models["full"].scaling:
                day_rows_without_forecast += int(np.count_nonzero(np.isfinite(y_d)))
            else:
                f_full = fit.forecast_star(models["full"], coin, x_d)
                f_base = fit.forecast_star(models["baseline"], coin, x_d)
                s = float(models["full"].scaling[coin].s_coin)

                day_forecasts[coin] = {
                    "seconds": seconds,
                    "full": f_full,
                    "baseline": f_base,
                }
                day_s_coin[coin] = s

                fin_mask = np.isfinite(y_d)
                if np.any(fin_mask):
                    y_fin = y_d[fin_mask]
                    f_full_fin = f_full[fin_mask]
                    f_base_fin = f_base[fin_mask]
                    ystar = y_fin / s
                    day_sse_full += float(np.sum((ystar - f_full_fin) ** 2))
                    day_sse_base += float(np.sum((ystar - f_base_fin) ** 2))
                    day_sst += float(np.sum(ystar**2))
                    day_rows_count += int(np.count_nonzero(fin_mask))

        if keep_days:
            day_result = DayResult(
                day=d,
                train_days=tuple(train),
                models=models,
                forecasts=day_forecasts,
                s_coin=day_s_coin,
                sse_full=day_sse_full,
                sse_base=day_sse_base,
                sst=day_sst,
                rows=day_rows_count,
                rows_without_forecast=day_rows_without_forecast,
            )
            day_results.append(day_result)

        tot_sse_full += day_sse_full
        tot_sse_base += day_sse_base
        tot_sst += day_sst
        tot_rows += day_rows_count
        tot_rows_without_forecast += day_rows_without_forecast

    r2_full = stats.r2_from_sums(tot_sse_full, tot_sst)
    r2_base = stats.r2_from_sums(tot_sse_base, tot_sst)
    if math.isnan(r2_full) or math.isnan(r2_base):
        increment = float("nan")
    else:
        increment = float(r2_full - r2_base)

    days_list = day_results if keep_days else []

    return HorizonFit(
        horizon_s=horizon_s,
        mode=mode,
        r2_full=r2_full,
        r2_base=r2_base,
        increment=increment,
        sse_full=tot_sse_full,
        sse_base=tot_sse_base,
        sst=tot_sst,
        rows=tot_rows,
        rows_without_forecast=tot_rows_without_forecast,
        days=days_list,
    )


def null_run(
    provider: Provider,
    horizon_s: int,
    mode: str,
    draw: int,
    *,
    kept: Mapping[dt.date, bool] | None = None,
    days: Sequence[dt.date] | None = None,
) -> HorizonFit:
    """One draw of a null: run_fit(provider, horizon_s, mode, null_offsets(draw), kept=kept, days=days,
    keep_days=False). mode must be "full_null" or "binance_null"."""
    if mode not in ("full_null", "binance_null"):
        raise ValueError(f"mode must be 'full_null' or 'binance_null', got {mode}")
    return run_fit(
        provider,
        horizon_s,
        mode=mode,
        offsets=null_offsets(draw),
        kept=kept,
        days=days,
        keep_days=False,
    )
