"""Statistics helpers of the horizon-f1 lock (rules 5 and 7)."""

from __future__ import annotations

import math

import numpy as np
import scipy.stats

from horizon.f1 import lock

__all__ = [
    "bootstrap_bound",
    "describe",
    "lower_bound",
    "null_p",
    "r2",
    "r2_from_sums",
    "t_bound",
]


def r2_from_sums(sse: float, sst: float) -> float:
    """Rule 5: 1 - sse / sst, the benchmark being a forecast of zero. NaN when sst is not above zero or either is
    NaN."""
    s_sse = float(sse)
    s_sst = float(sst)
    if math.isnan(s_sse) or math.isnan(s_sst) or s_sst <= 0.0:
        return float("nan")
    return float(1.0 - s_sse / s_sst)


def r2(y_star: np.ndarray, f_star: np.ndarray) -> float:
    """Rule 5 on arrays: sse = sum((y* - f*)^2), sst = sum(y*^2), both float64 sums, then r2_from_sums. Shapes must
    be equal one-dimensional arrays, otherwise ValueError. Empty arrays give NaN."""
    y = np.asarray(y_star, dtype=np.float64)
    f = np.asarray(f_star, dtype=np.float64)
    if y.ndim != 1 or f.ndim != 1 or y.shape != f.shape:
        raise ValueError("y_star and f_star must be equal one-dimensional arrays")
    if len(y) == 0:
        return float("nan")
    diff = y - f
    sse = float(np.sum(diff * diff, dtype=np.float64))
    sst = float(np.sum(y * y, dtype=np.float64))
    return r2_from_sums(sse, sst)


def null_p(real: float, draws: np.ndarray) -> float:
    """Rule 5 and R5.4: (1 + the number of draws at or above the real value) / (len(draws) + 1). A draw that is NaN
    counts as at or above (it cannot make the gate easier). A real value that is NaN gives NaN."""
    r = float(real)
    if math.isnan(r):
        return float("nan")
    arr = np.asarray(draws, dtype=np.float64)
    n = len(arr)
    isnan = np.isnan(arr)
    nan_count = int(np.count_nonzero(isnan))
    ge_count = int(np.count_nonzero(arr[~isnan] >= r))
    count = nan_count + ge_count
    return float((1 + count) / (n + 1))


def t_bound(values: np.ndarray, alpha: float = lock.TRIAL_ALPHA) -> float:
    """Rule 7 clause (b): mean - t.ppf(1 - alpha, n - 1) x s / sqrt(n) with ddof 1. NaN when n < 2."""
    arr = np.asarray(values, dtype=np.float64)
    n = len(arr)
    if n < 2:
        return float("nan")
    mean_val = float(np.mean(arr))
    s = float(np.std(arr, ddof=1))
    if s == 0.0:
        return mean_val
    crit = float(scipy.stats.t.ppf(1.0 - alpha, n - 1))
    bound = mean_val - crit * s / math.sqrt(n)
    return float(bound)


def bootstrap_bound(
    values: np.ndarray,
    rng: np.random.Generator,
    resamples: int = lock.BOOT_RESAMPLES,
    alpha: float = lock.TRIAL_ALPHA,
) -> float:
    """Rule 7 clause (b): idx = rng.integers(0, max(n, 1), size=(resamples, max(n, 1))) is ALWAYS drawn, also when
    n < 2 (the generator must advance the same way for every trial). n < 2 returns NaN after the draw. Otherwise
    numpy.quantile(values[idx].mean(axis=1), alpha, method="linear")."""
    arr = np.asarray(values, dtype=np.float64)
    n = len(arr)
    draw_n = max(n, 1)
    idx = rng.integers(0, draw_n, size=(resamples, draw_n))
    if n < 2:
        return float("nan")
    boot_means = arr[idx].mean(axis=1)
    return float(np.quantile(boot_means, alpha, method="linear"))


def lower_bound(values: np.ndarray, rng: np.random.Generator) -> dict:
    """Clause (b): returns {"n": n, "mean": mean or NaN when n == 0, "bootstrap": ..., "t": ..., "bound": ...} with
    bound = the smaller of the bootstrap bound and the t bound, NaN when either is NaN. The bootstrap is called
    exactly once (one draw from rng), before the t bound."""
    arr = np.asarray(values, dtype=np.float64)
    n = len(arr)
    mean_val = float(np.mean(arr)) if n > 0 else float("nan")
    boot = bootstrap_bound(arr, rng)
    tb = t_bound(arr)
    if math.isnan(boot) or math.isnan(tb):
        bound = float("nan")
    else:
        bound = float(min(boot, tb))
    return {
        "n": n,
        "mean": mean_val,
        "bootstrap": boot,
        "t": tb,
        "bound": bound,
    }


def describe(values: np.ndarray) -> dict:
    """{"n", "mean", "median", "sd" (ddof 1, NaN when n < 2), "share_positive"}; every number NaN when n == 0
    except n."""
    arr = np.asarray(values, dtype=np.float64)
    n = len(arr)
    if n == 0:
        return {
            "n": 0,
            "mean": float("nan"),
            "median": float("nan"),
            "sd": float("nan"),
            "share_positive": float("nan"),
        }
    mean_val = float(np.mean(arr))
    med_val = float(np.median(arr))
    sd_val = float(np.std(arr, ddof=1)) if n >= 2 else float("nan")
    share_pos = float(np.count_nonzero(arr > 0.0) / n)
    return {
        "n": n,
        "mean": mean_val,
        "median": med_val,
        "sd": sd_val,
        "share_positive": share_pos,
    }
