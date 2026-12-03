"""Pure volatility forecast, coin rank, median reading, regime state and flag for horizon-v1 (rules 3 to 5)."""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass

import numpy as np

from horizon.v1.data import SIGNAL_COINS, Bars

SECONDS_PER_DAY: int = 86_400  # Rule 3: seconds in 24 h
MS_PER_DAY: int = 86_400_000  # Rule 3: milliseconds in 24 h
BAR_INTERVAL_MS: int = 300_000  # Rule 3 / 4a: 5-minute bar spacing in ms
MARK_OFFSET_MS: int = 300_000  # Rule 3: MARK(D) = T(D) + 300,000 ms
BARS_PER_DAY: int = 288  # Rule 4a: exact number of 5m bars in a UTC day

PREV_LAG_DAYS: int = 1  # Rule 4b: PREV = RV(D - 1)
WEEK_WINDOW_DAYS: int = 7  # Rule 4b: D - 7 to D - 1
WEEK_MIN_DAYS: int = 6  # Rule 4b: at least 6 valid RV days in week window
MONTH_WINDOW_DAYS: int = 30  # Rule 4b: D - 30 to D - 1
MONTH_MIN_DAYS: int = 26  # Rule 4b: at least 26 valid RV days in month window
LOG_FLOOR: float = 1e-12  # Rule 4b: ln(v) = ln(max(v, 1e-12))

LOOKBACK_MONTHS: int = 24  # Rule 4c: R minus 24 calendar months
MIN_TRAIN_DAYS: int = 180  # Rule 4c: minimum training days per monthly refit
N_REGRESSORS: int = 4  # Rule 4c: [1, ln PREV, ln WEEK, ln MONTH], residual df = n - 4

RANK_LOOKBACK_DAYS: int = 365  # Rule 5a: D - 365 to D - 1
RANK_MIN_DAYS: int = 330  # Rule 5a: at least 330 of the 365 days have a forecast

MIN_COINS_FOR_READING: int = 8  # Rule 5b: reading exists when k >= 8
N_SIGNAL_COINS: int = 10  # Rule 1 / 5c: all ten coin ranks exist

STATE_NORMAL: int = 0  # Rule 5d: NORMAL state
STATE_HIGH: int = 1  # Rule 5d: HIGH state (1 = HIGH)
HIGH_ENTER_THRESHOLD: float = 0.80  # Rule 5d: NORMAL -> HIGH when m(D) >= 0.80
HIGH_EXIT_THRESHOLD: float = 0.60  # Rule 5d: HIGH -> NORMAL when m(D) < 0.60
MIN_DWELL_DAYS: int = 5  # Rule 5d: state changes only if current state began at least 5 days earlier

FLAG_THRESHOLD: float = 0.80  # Rule 5f: the flag is HIGH when w(D) >= 0.80, NORMAL when w(D) < 0.80
OUTLIER_FORECAST_MULTIPLE: float = 100.0  # Rule 4d: forecasts above 100 times the coin's median forecast are counted

_EPOCH_DT = dt.datetime(1970, 1, 1, 0, 0, 0, tzinfo=dt.UTC)
_EPOCH_DATE = dt.date(1970, 1, 1)


def _month_start_day(year: int, month: int) -> int:
    refit_dt = dt.datetime(year, month, 1, 0, 0, 0, tzinfo=dt.UTC)
    return int((refit_dt - _EPOCH_DT).total_seconds()) // SECONDS_PER_DAY


def _day_to_date(day: int) -> dt.date:
    return _EPOCH_DATE + dt.timedelta(days=day)


JUDGE_LAST_DAY: int = (
    int(  # Rule 5c: 2026-06-29 as UTC day number
        (dt.datetime(2026, 6, 29, 0, 0, 0, tzinfo=dt.UTC) - _EPOCH_DT).total_seconds()
    )
    // SECONDS_PER_DAY
)


def day_rv(bars: Bars) -> dict[int, float]:
    """Compute daily realized variance per UTC day number t // 86_400_000 (rule 4a)."""
    if len(bars) == 0:
        return {}

    t = np.asarray(bars.t, dtype=np.int64)
    o = np.asarray(bars.o, dtype=np.float64)
    h = np.asarray(bars.h, dtype=np.float64)
    low = np.asarray(bars.l, dtype=np.float64)
    c = np.asarray(bars.c, dtype=np.float64)
    v = np.asarray(bars.v, dtype=np.float64)

    if len(t) > 1 and np.any(np.diff(t) <= 0):
        order = np.argsort(t, kind="stable")
        ts_sorted = t[order]
        keep = np.empty(len(ts_sorted), dtype=bool)
        keep[0] = True
        keep[1:] = ts_sorted[1:] != ts_sorted[:-1]
        idx = order[keep]
        t, o, h, low, c, v = t[idx], o[idx], h[idx], low[idx], c[idx], v[idx]

    days = t // MS_PER_DAY
    changes = np.flatnonzero(days[1:] != days[:-1]) + 1
    starts = np.concatenate(([0], changes))
    ends = np.concatenate((changes, [len(t)]))

    result: dict[int, float] = {}
    for s, e in zip(starts, ends, strict=True):
        if int(e - s) != BARS_PER_DAY:
            continue
        day = int(days[s])
        t_day = t[s:e]
        if int(t_day[0]) != day * MS_PER_DAY or not np.all(np.diff(t_day) == BAR_INTERVAL_MS):
            continue

        o_d = o[s:e]
        h_d = h[s:e]
        l_d = low[s:e]
        c_d = c[s:e]
        v_d = v[s:e]

        if not (
            np.all(np.isfinite(o_d) & (o_d > 0.0))
            and np.all(np.isfinite(h_d) & (h_d > 0.0))
            and np.all(np.isfinite(l_d) & (l_d > 0.0))
            and np.all(np.isfinite(c_d) & (c_d > 0.0))
            and np.all(np.isfinite(v_d) & (v_d > 0.0))
        ):
            continue

        r1 = math.log(float(c_d[0]) / float(o_d[0]))
        r_rest = np.log(c_d[1:] / c_d[:-1])
        result[day] = float(r1 * r1 + np.sum(r_rest * r_rest))

    return result


def _build_components(rv: dict[int, float]) -> dict[int, tuple[float, float, float, float]]:
    x_by_day: dict[int, tuple[float, float, float, float]] = {}
    candidate_days = sorted({d + PREV_LAG_DAYS for d in rv})
    for d in candidate_days:
        prev_val = rv[d - PREV_LAG_DAYS]
        week_vals = [rv[j] for j in range(d - WEEK_WINDOW_DAYS, d) if j in rv]
        if len(week_vals) < WEEK_MIN_DAYS:
            continue
        month_vals = [rv[j] for j in range(d - MONTH_WINDOW_DAYS, d) if j in rv]
        if len(month_vals) < MONTH_MIN_DAYS:
            continue
        week_mean = sum(week_vals) / len(week_vals)
        month_mean = sum(month_vals) / len(month_vals)
        x_by_day[d] = (
            1.0,
            math.log(max(prev_val, LOG_FLOOR)),
            math.log(max(week_mean, LOG_FLOOR)),
            math.log(max(month_mean, LOG_FLOOR)),
        )
    return x_by_day


@dataclass(frozen=True)
class RefitDiagnostics:
    """Fit record of one monthly refit of one coin (rule 4d)."""

    refit_day: int
    n_train_days: int
    condition_number: float
    beta: tuple[float, float, float, float]
    s2: float
    min_forecast: float | None
    max_forecast: float | None
    n_absent_forecasts: int


@dataclass(frozen=True)
class CoinDiagnostics:
    """Fit records of every refit of one coin and its count of outsized forecasts (rule 4d)."""

    refits: tuple[RefitDiagnostics, ...]
    n_forecasts_above_100x_median: int


def _forecast_value(x_row: tuple[float, float, float, float], beta: np.ndarray, s2: float) -> float | None:
    """Return exp(x . beta + s2 / 2), or None when it is not finite or not above zero (rule 4d)."""
    exponent = float(np.dot(x_row, beta)) + s2 / 2.0
    try:
        value = math.exp(exponent)
    except OverflowError:
        return None
    if not math.isfinite(value) or not value > 0.0:
        return None
    return value


def coin_forecasts_with_diagnostics(rv: dict[int, float]) -> tuple[dict[int, float], CoinDiagnostics]:
    """Compute monthly-refit HAR-RV forecasts f(D) and the fit diagnostics of rule 4d for a single coin."""
    if not rv:
        return {}, CoinDiagnostics(refits=(), n_forecasts_above_100x_median=0)

    x_by_day = _build_components(rv)
    if not x_by_day:
        return {}, CoinDiagnostics(refits=(), n_forecasts_above_100x_median=0)

    first_date = _day_to_date(min(x_by_day))
    last_date = _day_to_date(max(x_by_day))

    start_ym = first_date.year * 12 + (first_date.month - 1)
    end_ym = last_date.year * 12 + (last_date.month - 1)
    sorted_x_days = sorted(x_by_day)

    forecasts: dict[int, float] = {}
    refits: list[RefitDiagnostics] = []
    for ym in range(start_ym, end_ym + 1):
        year, month0 = divmod(ym, 12)
        month = month0 + 1
        refit_day = _month_start_day(year, month)

        next_ym = ym + 1
        next_year, next_month0 = divmod(next_ym, 12)
        next_refit_day = _month_start_day(next_year, next_month0 + 1)

        lb_ym = ym - LOOKBACK_MONTHS
        lb_year, lb_month0 = divmod(lb_ym, 12)
        lookback_day = _month_start_day(lb_year, lb_month0 + 1)

        refit_ms = refit_day * MS_PER_DAY
        lookback_ms = lookback_day * MS_PER_DAY
        # CHOICE: Literal reading of rule 4c ("T(D) + 24 h strictly before R") gives
        # D * MS_PER_DAY + MS_PER_DAY < refit_day * MS_PER_DAY, excluding D = refit_day - 1.
        train_days = [
            d
            for d in sorted_x_days
            if d in rv and (d * MS_PER_DAY) >= lookback_ms and (d * MS_PER_DAY + MS_PER_DAY) < refit_ms
        ]
        if len(train_days) < MIN_TRAIN_DAYS:
            continue

        x_mat = np.array([x_by_day[d] for d in train_days], dtype=np.float64)
        # CHOICE: Apply the rule 4b LOG_FLOOR (1e-12) to ln RV in rule 4c as well, so a valid flat
        # day with RV == 0 does not yield -inf and break lstsq with NaN.
        y_vec = np.array([math.log(max(rv[d], LOG_FLOOR)) for d in train_days], dtype=np.float64)
        beta, _, _, _ = np.linalg.lstsq(x_mat, y_vec, rcond=None)
        resid = y_vec - x_mat @ beta
        s2 = float(np.dot(resid, resid)) / (len(train_days) - N_REGRESSORS)

        month_values: list[float] = []
        n_absent = 0
        for d in range(refit_day, next_refit_day):
            if d in x_by_day:
                value = _forecast_value(x_by_day[d], beta, s2)
                if value is None:
                    n_absent += 1
                else:
                    forecasts[d] = value
                    month_values.append(value)

        refits.append(
            RefitDiagnostics(
                refit_day=refit_day,
                n_train_days=len(train_days),
                condition_number=float(np.linalg.cond(x_mat)),
                beta=(float(beta[0]), float(beta[1]), float(beta[2]), float(beta[3])),
                s2=s2,
                min_forecast=min(month_values) if month_values else None,
                max_forecast=max(month_values) if month_values else None,
                n_absent_forecasts=n_absent,
            )
        )

    if forecasts:
        # CHOICE: "above 100 times the coin's median forecast" is strict (>) and the median is taken over the
        # coin's present forecasts only (absent forecasts are not in it), by numpy.median.
        median_value = float(np.median(list(forecasts.values())))
        n_outsized = sum(1 for v in forecasts.values() if v > OUTLIER_FORECAST_MULTIPLE * median_value)
    else:
        n_outsized = 0

    return forecasts, CoinDiagnostics(refits=tuple(refits), n_forecasts_above_100x_median=n_outsized)


def coin_forecasts(rv: dict[int, float]) -> dict[int, float]:
    """Compute monthly-refit HAR-RV volatility forecasts f(D) for a single coin (rules 4b to 4d)."""
    forecasts, _ = coin_forecasts_with_diagnostics(rv)
    return forecasts


def coin_ranks(forecasts: dict[int, float]) -> dict[int, float]:
    """Compute rolling 365-day empirical rank q_i(D) using strict f_i(j) < f_i(D) (rule 5a)."""
    if not forecasts:
        return {}

    first_forecast_day = min(forecasts)
    ranks: dict[int, float] = {}
    for d in sorted(forecasts):
        if d - RANK_LOOKBACK_DAYS < first_forecast_day:
            continue
        window = [forecasts[j] for j in range(d - RANK_LOOKBACK_DAYS, d) if j in forecasts]
        denom = len(window)
        if denom < RANK_MIN_DAYS:
            continue
        f_d = forecasts[d]
        numer = sum(1 for val in window if val < f_d)
        ranks[d] = numer / denom

    return ranks


def median_reading(ranks_by_coin: dict[str, dict[int, float]]) -> dict[int, float]:
    """Compute cross-coin median rank m(D) on days where at least 8 coin ranks exist (rule 5b)."""
    all_days = sorted({d for ranks in ranks_by_coin.values() for d in ranks})
    readings: dict[int, float] = {}
    for d in all_days:
        vals = sorted(ranks[d] for ranks in ranks_by_coin.values() if d in ranks)
        k = len(vals)
        if k < MIN_COINS_FOR_READING:
            continue
        if k % 2 == 1:
            readings[d] = vals[k // 2]
        else:
            readings[d] = (vals[k // 2 - 1] + vals[k // 2]) / 2.0

    return readings


def judge_first(ranks_by_coin: dict[str, dict[int, float]], *, exact_signal_coins: bool = False) -> int:
    """Return the first day on which all ten coin ranks exist, or raise ValueError (rule 5c).

    With `exact_signal_coins` the keys must be exactly the ten `SIGNAL_COINS` of rule 1 (the default only counts them).
    """
    if exact_signal_coins and set(ranks_by_coin) != set(SIGNAL_COINS):
        raise ValueError(f"the coins must be exactly the ten signal coins, got {sorted(ranks_by_coin)}")
    if len(ranks_by_coin) != N_SIGNAL_COINS:
        raise ValueError(f"expected {N_SIGNAL_COINS} coins, got {len(ranks_by_coin)}")
    common_days = set.intersection(*(set(ranks.keys()) for ranks in ranks_by_coin.values()))
    if not common_days:
        raise ValueError("no day has all ten coin ranks")
    return min(common_days)


def state_series(readings: dict[int, float], first: int, last: int) -> dict[int, int]:
    """Compute daily state series (0 = NORMAL, 1 = HIGH) over [first, last] inclusive (rule 5d)."""
    if first > last:
        raise ValueError(f"first day {first} is after last day {last}")

    # CHOICE: If readings lacks `first` (possible only in standalone calls), start NORMAL
    # (least favourable to entering HIGH).
    m_first = readings.get(first)
    state = STATE_HIGH if (m_first is not None and m_first >= HIGH_ENTER_THRESHOLD) else STATE_NORMAL
    run_start = first
    states: dict[int, int] = {first: state}

    for d in range(first + 1, last + 1):
        m = readings.get(d)
        if m is not None and (d - run_start) >= MIN_DWELL_DAYS:
            if state == STATE_NORMAL and m >= HIGH_ENTER_THRESHOLD:
                state = STATE_HIGH
                run_start = d
            elif state == STATE_HIGH and m < HIGH_EXIT_THRESHOLD:
                state = STATE_NORMAL
                run_start = d
        states[d] = state

    return states


def flag_ranks(rv: dict[int, float]) -> dict[int, float]:
    """Compute the flag's coin rank u(D) from yesterday's RV, strict RV(j - 1) < RV(D - 1) (rule 5f)."""
    ranks: dict[int, float] = {}
    for d in sorted({day + PREV_LAG_DAYS for day in rv}):
        ref = rv[d - PREV_LAG_DAYS]
        denom = 0
        numer = 0
        for j in range(d - RANK_LOOKBACK_DAYS, d):
            val = rv.get(j - PREV_LAG_DAYS)
            if val is None:
                continue
            denom += 1
            if val < ref:
                numer += 1
        if denom < RANK_MIN_DAYS:
            continue
        ranks[d] = numer / denom
    return ranks


def flag_series(readings: dict[int, float], first: int, last: int) -> dict[int, int]:
    """Compute the flag state (0 = NORMAL, 1 = HIGH) over [first, last] inclusive (rule 5f)."""
    if first > last:
        raise ValueError(f"first day {first} is after last day {last}")
    w_first = readings.get(first)
    if w_first is None:
        raise ValueError(f"no flag reading on the first judged day {first}: trial F is not registered")

    state = STATE_HIGH if w_first >= FLAG_THRESHOLD else STATE_NORMAL
    states: dict[int, int] = {first: state}
    for d in range(first + 1, last + 1):
        w = readings.get(d)
        if w is not None:
            state = STATE_HIGH if w >= FLAG_THRESHOLD else STATE_NORMAL
        states[d] = state
    return states


def spells(states: dict[int, int]) -> list[tuple[int, int]]:
    """Return (start_day, length) for each maximal consecutive HIGH run in states (rule 5e)."""
    if not states:
        return []

    out: list[tuple[int, int]] = []
    run_start: int | None = None
    run_len = 0
    prev_day: int | None = None

    for d in sorted(states):
        if states[d] == STATE_HIGH:
            if run_start is not None and prev_day is not None and d == prev_day + 1:
                run_len += 1
            else:
                if run_start is not None:
                    out.append((run_start, run_len))
                run_start = d
                run_len = 1
            prev_day = d
        else:
            if run_start is not None:
                out.append((run_start, run_len))
                run_start = None
                run_len = 0
                prev_day = None

    if run_start is not None:
        out.append((run_start, run_len))

    return out
