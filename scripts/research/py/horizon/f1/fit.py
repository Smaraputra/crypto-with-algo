"""Horizon-f1 ridge fit, penalty selection k rule and forecast (rule 4)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from horizon.f1 import lock

__all__ = [
    "CoinRows",
    "CoinScaling",
    "LIGHTER_COLUMNS",
    "Model",
    "P",
    "SetRows",
    "SetStats",
    "coin_scaling",
    "fit_model",
    "fit_models",
    "forecast_bps",
    "forecast_star",
    "set_stats",
    "solve",
    "star",
    "transform",
]

P = lock.FEATURES
LIGHTER_COLUMNS = tuple(range(lock.LIGHTER_FEATURES))

CoinRows = tuple[np.ndarray, np.ndarray]
SetRows = Mapping[str, CoinRows]


@dataclass(frozen=True)
class CoinScaling:
    n: int
    mean: np.ndarray
    sd: np.ndarray
    zeroed: np.ndarray
    s_coin: float


def coin_scaling(x: np.ndarray, y: np.ndarray) -> CoinScaling | None:
    """Rule 4 and R4.2. Returns None (the coin is left out of the fit) when n < lock.MIN_COIN_ROWS or when y is
    constant, tested exactly as y.max() == y.min(). mean = x.mean(axis=0), sd = x.std(axis=0) (ddof 0),
    s_coin = float(y.std()) (ddof 0). A feature j is zeroed when x[:, j].max() == x[:, j].min() (a constant
    column, the exact form of "standard deviation is zero") OR np.count_nonzero(x[:, j]) < lock.MIN_NONZERO_ROWS.
    Where zeroed, sd is stored as 1.0. ValueError when x is not (n, 25) float64 or y not (n,) or any value of x or
    y is not finite."""
    if not isinstance(x, np.ndarray) or not isinstance(y, np.ndarray):
        raise ValueError("x and y must be numpy arrays")
    if x.ndim != 2 or x.shape[1] != P or x.dtype != np.float64:
        raise ValueError(f"x must be a 2D float64 array of shape (n, {P})")
    if y.ndim != 1 or y.shape[0] != x.shape[0] or y.dtype != np.float64:
        raise ValueError("y must be a 1D float64 array of shape (n,)")
    if not np.all(np.isfinite(x)) or not np.all(np.isfinite(y)):
        raise ValueError("all values of x and y must be finite")

    n = x.shape[0]
    if n < lock.MIN_COIN_ROWS:
        return None
    if y.max() == y.min():
        return None

    mean = np.asarray(x.mean(axis=0), dtype=np.float64)
    sd = np.asarray(x.std(axis=0, ddof=0), dtype=np.float64)
    s_coin = float(y.std(ddof=0))

    col_constant = x.max(axis=0) == x.min(axis=0)
    col_sparse = np.count_nonzero(x, axis=0) < lock.MIN_NONZERO_ROWS
    zeroed = col_constant | col_sparse

    sd[zeroed] = 1.0

    return CoinScaling(
        n=n,
        mean=mean,
        sd=sd,
        zeroed=zeroed,
        s_coin=s_coin,
    )


def transform(x: np.ndarray, sc: CoinScaling) -> np.ndarray:
    """R4.9, THE FORECAST TRANSFORM: z = (x - sc.mean) / sc.sd, then z clipped to [-lock.SCALED_CLIP,
    lock.SCALED_CLIP], then the zeroed columns set to 0.0. Returns a new (n, 25) array. In that order."""
    x_arr = np.asarray(x, dtype=np.float64)
    if x_arr.ndim == 1:
        x_arr = x_arr.reshape(1, -1)
    z = (x_arr - sc.mean) / sc.sd
    z = np.clip(z, -lock.SCALED_CLIP, lock.SCALED_CLIP)
    z = np.array(z, copy=True, dtype=np.float64)
    z[:, sc.zeroed] = 0.0
    return z


@dataclass
class SetStats:
    """The normal equations of one set of rows."""

    a: np.ndarray
    r: np.ndarray
    n: int
    scaling: dict[str, CoinScaling]


def set_stats(rows: SetRows) -> SetStats:
    """For each coin of lock.COINS present in `rows`: sc = coin_scaling(x, y); skip the coin when None. z =
    transform(x, sc), y* = y / sc.s_coin. Accumulate a[0, 0] += n, a[0, 1:] += z.sum(axis=0) (and the mirrored
    column), a[1:, 1:] += z.T @ z, r[0] += y*.sum(), r[1:] += z.T @ y*. A set with no included coin has n == 0 and
    zero matrices."""
    a = np.zeros((P + 1, P + 1), dtype=np.float64)
    r = np.zeros(P + 1, dtype=np.float64)
    n_total = 0
    scaling: dict[str, CoinScaling] = {}

    for coin in lock.COINS:
        if coin not in rows:
            continue
        x, y = rows[coin]
        sc = coin_scaling(x, y)
        if sc is None:
            continue
        scaling[coin] = sc
        coin_n = sc.n
        n_total += coin_n

        z = transform(x, sc)
        y_star = np.asarray(y, dtype=np.float64) / sc.s_coin

        a[0, 0] += float(coin_n)
        z_sum = z.sum(axis=0, dtype=np.float64)
        a[0, 1:] += z_sum
        a[1:, 0] += z_sum
        a[1:, 1:] += z.T @ z

        r[0] += float(y_star.sum(dtype=np.float64))
        r[1:] += z.T @ y_star

    return SetStats(a=a, r=r, n=n_total, scaling=scaling)


def solve(stats: SetStats, k: float, columns: Sequence[int] | None = None) -> np.ndarray:
    """R4.5. Returns coef of shape (26,): coef[0] the intercept a, coef[1:] the 25 slopes. The system is
    stats.a with k * stats.n added to the diagonal entries of the FEATURES in the model (never to [0, 0]), right
    side stats.r, solved with numpy.linalg.solve. `columns` (feature indices 0..24) restricts the model to those
    features: the system is the sub-system of rows and columns [0] + [1 + j for j in columns], and the slopes of
    the other features are 0.0. columns=None means all 25. When stats.n == 0 the result is 26 zeros."""
    if stats.n == 0:
        return np.zeros(P + 1, dtype=np.float64)

    if columns is None:
        sub_indices = list(range(P + 1))
    else:
        sub_indices = [0] + [1 + j for j in columns]

    a_sub = stats.a[np.ix_(sub_indices, sub_indices)].copy()
    penalty = float(k) * float(stats.n)
    for i in range(1, len(sub_indices)):
        a_sub[i, i] += penalty

    r_sub = stats.r[sub_indices]
    coef_sub = np.linalg.solve(a_sub, r_sub)

    coef = np.zeros(P + 1, dtype=np.float64)
    coef[sub_indices] = coef_sub
    return coef


def star(coef: np.ndarray, z: np.ndarray) -> np.ndarray:
    """coef[0] + z @ coef[1:]"""
    return np.asarray(coef[0] + z @ coef[1:], dtype=np.float64)


@dataclass
class Model:
    k: float
    coef: np.ndarray
    scaling: dict[str, CoinScaling]
    n: int
    valid_sse: tuple[float, ...]
    valid_n: int
    columns: tuple[int, ...]


def fit_model(
    first: SetStats,
    valid: SetRows,
    final: SetStats,
    columns: Sequence[int] | None = None,
) -> Model:
    """The k rule (rule 4, R4.4, R4.9). `first` = stats of the kept training days without the last one, `valid` =
    the rows of the last kept training day, `final` = stats of all the kept training days. For each coin of
    lock.COINS that is in first.scaling AND in `valid` with at least one row: z = transform(x_valid,
    first.scaling[coin]), y* = y_valid / first.scaling[coin].s_coin. For each k of lock.PENALTY_GRID in order:
    coef_k = solve(first, k, columns); sse_k = the sum over those coins of float(np.sum((y* - star(coef_k, z))
    ** 2)), added in coin order. A coin missing from first.scaling contributes nothing. With no validation row
    every sse_k is 0.0. The chosen k is the FIRST k of the grid (the grid is ascending) whose sse equals the
    minimum, by exact float comparison ("the smaller k on a tie"). The final coef is solve(final, k, columns)."""
    val_data: list[tuple[np.ndarray, np.ndarray]] = []
    valid_n = 0

    for coin in lock.COINS:
        if coin in first.scaling and coin in valid:
            x_val, y_val = valid[coin]
            if len(x_val) > 0:
                sc = first.scaling[coin]
                z = transform(x_val, sc)
                y_star = np.asarray(y_val, dtype=np.float64) / sc.s_coin
                val_data.append((z, y_star))
                valid_n += len(x_val)

    valid_sse_list: list[float] = []
    for k in lock.PENALTY_GRID:
        if valid_n == 0:
            valid_sse_list.append(0.0)
        else:
            coef_k = solve(first, k, columns)
            sse_k = 0.0
            for z, y_star in val_data:
                coin_sse = float(np.sum((y_star - star(coef_k, z)) ** 2))
                sse_k += coin_sse
            valid_sse_list.append(sse_k)

    min_sse = min(valid_sse_list)
    chosen_k = lock.PENALTY_GRID[0]
    for k, sse in zip(lock.PENALTY_GRID, valid_sse_list, strict=True):
        if sse == min_sse:
            chosen_k = k
            break

    final_coef = solve(final, chosen_k, columns)
    cols_tuple = tuple(range(P)) if columns is None else tuple(columns)

    return Model(
        k=chosen_k,
        coef=final_coef,
        scaling=final.scaling,
        n=final.n,
        valid_sse=tuple(valid_sse_list),
        valid_n=valid_n,
        columns=cols_tuple,
    )


def _pool_days(days: Sequence[SetRows]) -> dict[str, CoinRows]:
    pool: dict[str, CoinRows] = {}
    for coin in lock.COINS:
        x_list: list[np.ndarray] = []
        y_list: list[np.ndarray] = []
        for day in days:
            if coin in day:
                x_coin, y_coin = day[coin]
                if len(x_coin) > 0:
                    x_list.append(x_coin)
                    y_list.append(y_coin)
        if x_list:
            x_pool = np.concatenate(x_list, axis=0)
            y_pool = np.concatenate(y_list, axis=0)
            pool[coin] = (x_pool, y_pool)
    return pool


def fit_models(train_days: Sequence[SetRows]) -> dict[str, Model]:
    """`train_days` = the kept training days of one judged day and horizon, in date order (at least 2, otherwise
    ValueError). Builds first = set_stats(pool of train_days[:-1]), valid = train_days[-1], final =
    set_stats(pool of all), where the pool of several days is, per coin, the rows of the days concatenated in date
    order (np.concatenate; a coin missing on a day contributes nothing). Returns {"full": fit_model(first, valid,
    final, None), "baseline": fit_model(first, valid, final, LIGHTER_COLUMNS)}. The two models share the same two
    SetStats: the baseline's equations are the Lighter block of the full ones (same rows, same scaling)."""
    if len(train_days) < 2:
        raise ValueError(f"train_days must contain at least 2 days, got {len(train_days)}")

    first = set_stats(_pool_days(train_days[:-1]))
    valid = train_days[-1]
    final = set_stats(_pool_days(train_days))

    return {
        "full": fit_model(first, valid, final, None),
        "baseline": fit_model(first, valid, final, LIGHTER_COLUMNS),
    }


def forecast_star(model: Model, coin: str, x: np.ndarray) -> np.ndarray | None:
    """The standardised forecast f* = a + z'b of rows x of one coin, z = transform(x, model.scaling[coin]). None
    when the coin is not in model.scaling (R4.6). The forecast in bps is f* x model.scaling[coin].s_coin; f itself
    is never clipped (R4.9)."""
    if coin not in model.scaling:
        return None
    sc = model.scaling[coin]
    z = transform(x, sc)
    return star(model.coef, z)


def forecast_bps(model: Model, coin: str, x: np.ndarray) -> np.ndarray | None:
    """The forecast in bps: f* x model.scaling[coin].s_coin. None when the coin is not in model.scaling (R4.6). f
    itself is never clipped (R4.9)."""
    f_star = forecast_star(model, coin, x)
    if f_star is None:
        return None
    return f_star * model.scaling[coin].s_coin
