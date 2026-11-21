"""horizon-f1 fit: the module against a slow reference written straight from rule 4 of the lock.

The reference builds the scaled design matrix row by row as the text says and solves the penalised least squares
problem with numpy.linalg.lstsq on an augmented system, which shares no code and no numerical route with the normal
equations of horizon/f1/fit.py.
"""

from __future__ import annotations

import ast
import math
from pathlib import Path

import numpy as np
import pytest

from horizon.f1 import fit, lock

COINS = lock.COINS
P = lock.FEATURES
GRID = lock.PENALTY_GRID


def make_rows(rng: np.random.Generator, n: int, beta: np.ndarray, noise: float, scale: float = 1.0):
    """n rows of one coin and day: mixed feature distributions (some heavy tailed, to reach the clip) and a target."""
    x = rng.normal(0.0, 1.0, (n, P))
    x[:, 3] = rng.standard_t(2, n) * 3.0  # heavy tails: some scaled values exceed 5
    x[:, 7] = rng.uniform(0.0, 50.0, n)
    x[:, 12] = np.where(rng.random(n) < 0.3, rng.normal(0.0, 1.0, n), 0.0)  # often exactly zero
    x[:, 20] = 0.4 * x[:, 0] + rng.normal(0.0, 1.0, n)  # correlated columns
    y = scale * (x @ beta + rng.normal(0.0, noise, n))
    return x, y


def make_days(seed: int, days: int, n: int, beta=None, noise: float = 5.0):
    rng = np.random.default_rng(seed)
    if beta is None:
        beta = np.zeros(P)
        beta[[0, 5, 16]] = [0.3, -0.2, 0.25]
    scales = {"BTC": 1.0, "ETH": 2.5, "SOL": 6.0}
    return [{c: make_rows(rng, n, beta, noise, scales[c]) for c in COINS} for _ in range(days)]


def pool(days):
    out = {}
    for c in COINS:
        xs = [d[c][0] for d in days if c in d and len(d[c][1])]
        ys = [d[c][1] for d in days if c in d and len(d[c][1])]
        if xs:
            out[c] = (np.concatenate(xs), np.concatenate(ys))
    return out


# ---------------------------------------------------------------- the reference, straight from rule 4


def ref_scaling(x: np.ndarray, y: np.ndarray):
    n = len(y)
    if n < lock.MIN_COIN_ROWS or float(np.max(y)) == float(np.min(y)):
        return None
    mean, sd, zeroed = [], [], []
    for j in range(P):
        col = x[:, j]
        m = float(np.sum(col)) / n
        s = math.sqrt(float(np.sum((col - m) ** 2)) / n)
        z = bool(np.max(col) == np.min(col)) or int(np.sum(col != 0.0)) < lock.MIN_NONZERO_ROWS
        mean.append(m)
        sd.append(s)
        zeroed.append(z)
    y_mean = float(np.sum(y)) / n
    s_coin = math.sqrt(float(np.sum((y - y_mean) ** 2)) / n)
    return {"mean": mean, "sd": sd, "zeroed": zeroed, "s_coin": s_coin, "n": n}


def ref_transform(x: np.ndarray, sc: dict) -> np.ndarray:
    z = np.zeros_like(x)
    for j in range(P):
        if sc["zeroed"][j]:
            continue
        col = (x[:, j] - sc["mean"][j]) / sc["sd"][j]
        z[:, j] = np.minimum(np.maximum(col, -lock.SCALED_CLIP), lock.SCALED_CLIP)
    return z


def ref_set(rows: dict):
    scal, zs, ys = {}, [], []
    for c in COINS:
        if c not in rows or len(rows[c][1]) == 0:
            continue
        sc = ref_scaling(*rows[c])
        if sc is None:
            continue
        scal[c] = sc
        zs.append(ref_transform(rows[c][0], sc))
        ys.append(rows[c][1] / sc["s_coin"])
    if not zs:
        return scal, np.zeros((0, P)), np.zeros(0)
    return scal, np.vstack(zs), np.concatenate(ys)


def ref_solve(z: np.ndarray, ystar: np.ndarray, k: float, cols) -> np.ndarray:
    """min sum (y* - a - z'b)^2 + k N |b|^2, the intercept not penalised, by an augmented least squares problem."""
    n = len(ystar)
    coef = np.zeros(P + 1)
    if n == 0:
        return coef
    cols = list(range(P)) if cols is None else list(cols)
    top = np.hstack([np.ones((n, 1)), z[:, cols]])
    ridge = np.hstack([np.zeros((len(cols), 1)), math.sqrt(k * n) * np.eye(len(cols))])
    sol, *_ = np.linalg.lstsq(np.vstack([top, ridge]), np.concatenate([ystar, np.zeros(len(cols))]), rcond=None)
    coef[0] = sol[0]
    coef[[1 + j for j in cols]] = sol[1:]
    return coef


def ref_fit(train_days, cols):
    first_scal, first_z, first_y = ref_set(pool(train_days[:-1]))
    valid = train_days[-1]
    sse = []
    n_valid = 0
    for idx, k in enumerate(GRID):
        coef = ref_solve(first_z, first_y, k, cols)
        total = 0.0
        for c in COINS:
            if c in first_scal and c in valid and len(valid[c][1]):
                z = ref_transform(valid[c][0], first_scal[c])
                ystar = valid[c][1] / first_scal[c]["s_coin"]
                total += float(np.sum((ystar - coef[0] - z @ coef[1:]) ** 2))
                if idx == 0:
                    n_valid += len(ystar)
        sse.append(total)
    best = min(sse)
    k = next(kk for kk, s in zip(GRID, sse, strict=True) if s == best)
    final_scal, final_z, final_y = ref_set(pool(train_days))
    return {"k": k, "coef": ref_solve(final_z, final_y, k, cols), "scal": final_scal, "sse": sse, "n_valid": n_valid}


def close(a, b, rel=1e-7, abs_=1e-9):
    return np.allclose(np.asarray(a, dtype=float), np.asarray(b, dtype=float), rtol=rel, atol=abs_)


# ---------------------------------------------------------------- scaling and transform


def test_constants():
    assert fit.P == 25 and fit.LIGHTER_COLUMNS == tuple(range(14))
    assert GRID == (0.0001, 0.001, 0.01, 0.1, 1.0) and list(GRID) == sorted(GRID)


def test_coin_scaling_matches_the_reference():
    x, y = make_rows(np.random.default_rng(1), 12_000, np.zeros(P), 2.0)
    sc, ref = fit.coin_scaling(x, y), ref_scaling(x, y)
    assert sc.n == 12_000
    assert close(sc.mean, ref["mean"], 1e-11, 1e-12) and close(sc.sd, ref["sd"], 1e-11, 1e-12)
    assert sc.s_coin == pytest.approx(ref["s_coin"], rel=1e-12)
    assert not sc.zeroed.any() and sc.zeroed.dtype == bool


def test_coin_left_out_below_the_row_floor_or_with_a_constant_target():
    x, y = make_rows(np.random.default_rng(2), lock.MIN_COIN_ROWS, np.zeros(P), 2.0)
    assert fit.coin_scaling(x, y) is not None
    assert fit.coin_scaling(x[:-1], y[:-1]) is None
    assert fit.coin_scaling(x, np.full(len(y), 1.25)) is None


def test_zeroed_features():
    x, y = make_rows(np.random.default_rng(3), 12_000, np.zeros(P), 2.0)
    x[:, 4] = 3.0  # constant, not zero
    x[:, 9] = 0.1 + 0.2  # constant whose floating-point deviation need not be exactly zero
    x[:, 12] = 0.0
    x[: lock.MIN_NONZERO_ROWS - 1, 12] = 1.5  # nonzero on 999 rows
    x[:, 13] = 0.0
    x[: lock.MIN_NONZERO_ROWS, 13] = 1.5  # nonzero on exactly 1,000 rows: kept
    sc = fit.coin_scaling(x, y)
    assert sc.zeroed.tolist() == [j in (4, 9, 12) for j in range(P)]
    assert sc.sd[4] == 1.0 and sc.sd[9] == 1.0 and sc.sd[12] == 1.0 and sc.sd[13] > 0.0
    z = fit.transform(x, sc)
    assert not z[:, [4, 9, 12]].any() and z[:, 13].any()


def test_scaling_refuses_bad_input():
    x, y = make_rows(np.random.default_rng(4), 12_000, np.zeros(P), 2.0)
    with pytest.raises(ValueError):
        fit.coin_scaling(x[:, :24], y)
    with pytest.raises(ValueError):
        fit.coin_scaling(x, y[:-1])
    bad = x.copy()
    bad[5, 5] = np.nan
    with pytest.raises(ValueError):
        fit.coin_scaling(bad, y)
    bad_y = y.copy()
    bad_y[7] = np.inf
    with pytest.raises(ValueError):
        fit.coin_scaling(x, bad_y)


def test_transform_centres_divides_clips_then_zeroes():
    x, y = make_rows(np.random.default_rng(5), 12_000, np.zeros(P), 2.0)
    x[:, 4] = 3.0
    x[0, 3], x[1, 3] = 1e5, -1e5  # two outliers far beyond five deviations, one on each side
    sc = fit.coin_scaling(x, y)
    z = fit.transform(x, sc)
    assert close(z, ref_transform(x, ref_scaling(x, y)), 1e-11, 1e-12)
    assert z[0, 3] == lock.SCALED_CLIP and z[1, 3] == -lock.SCALED_CLIP
    assert z.max() == lock.SCALED_CLIP and z.min() == -lock.SCALED_CLIP
    assert (np.abs((x[:, 3] - sc.mean[3]) / sc.sd[3]) > lock.SCALED_CLIP).sum() >= 2
    # rows of another day are scaled with these numbers, not their own
    other = np.full((2, P), 1_000.0)
    out = fit.transform(other, sc)
    assert out[:, 0].tolist() == [5.0, 5.0] and out[:, 4].tolist() == [0.0, 0.0]
    assert z is not x and x[0, 4] == 3.0


# ---------------------------------------------------------------- the equations


def test_set_stats_are_the_normal_equations():
    rows = pool(make_days(6, 2, 7_000))
    st = fit.set_stats(rows)
    scal, z, ystar = ref_set(rows)
    design = np.hstack([np.ones((len(ystar), 1)), z])
    assert st.n == len(ystar) == 42_000 and list(st.scaling) == list(COINS)
    assert st.a.shape == (26, 26) and st.r.shape == (26,)
    assert close(st.a, design.T @ design, 1e-10, 1e-8) and close(st.r, design.T @ ystar, 1e-10, 1e-8)
    assert np.array_equal(st.a, st.a.T) or close(st.a, st.a.T, 1e-14, 1e-10)
    assert st.a[0, 0] == 42_000


def test_solve_matches_least_squares_for_every_k():
    rows = pool(make_days(7, 2, 7_000))
    st = fit.set_stats(rows)
    _, z, ystar = ref_set(rows)
    for k in GRID:
        assert close(fit.solve(st, k), ref_solve(z, ystar, k, None), 1e-6, 1e-9), k
    # the penalty matters and it shrinks the slopes, never the intercept's equation
    small, large = fit.solve(st, GRID[0]), fit.solve(st, 50.0)
    assert np.sum(large[1:] ** 2) < 0.01 * np.sum(small[1:] ** 2)
    assert close(fit.solve(st, 50.0), ref_solve(z, ystar, 50.0, None), 1e-6, 1e-9)


def test_intercept_is_not_penalised():
    rows = pool(make_days(8, 2, 7_000))
    shifted = {c: (x, y + 40.0 * np.std(y)) for c, (x, y) in rows.items()}  # y* moves by exactly 40 for each coin
    a, b = fit.solve(fit.set_stats(rows), 1.0), fit.solve(fit.set_stats(shifted), 1.0)
    assert b[0] - a[0] == pytest.approx(40.0, rel=1e-9)
    assert close(a[1:], b[1:], 1e-7, 1e-10)


def test_columns_restrict_the_model():
    rows = pool(make_days(9, 2, 7_000))
    st = fit.set_stats(rows)
    _, z, ystar = ref_set(rows)
    coef = fit.solve(st, 0.01, fit.LIGHTER_COLUMNS)
    assert not coef[15:].any() and coef[1:15].any()
    assert close(coef, ref_solve(z, ystar, 0.01, fit.LIGHTER_COLUMNS), 1e-6, 1e-9)
    assert not close(coef[1:15], fit.solve(st, 0.01)[1:15], 1e-6, 1e-9)  # column 20 is correlated with column 0


def test_empty_set():
    st = fit.set_stats({})
    assert st.n == 0 and st.scaling == {} and not st.a.any() and not st.r.any()
    assert fit.solve(st, 0.01).tolist() == [0.0] * 26


# ---------------------------------------------------------------- the k rule and the models


def test_fit_models_match_the_reference():
    days = make_days(10, 4, 6_000)
    got = fit.fit_models(days)
    assert set(got) == {"full", "baseline"}
    for name, cols in (("full", None), ("baseline", fit.LIGHTER_COLUMNS)):
        ref, mod = ref_fit(days, cols), got[name]
        assert mod.k == ref["k"], name
        assert close(mod.valid_sse, ref["sse"], 1e-9, 1e-9) and mod.valid_n == ref["n_valid"] == 18_000
        assert close(mod.coef, ref["coef"], 1e-6, 1e-9), name
        assert mod.n == 72_000 and list(mod.scaling) == list(COINS)
        assert mod.columns == (tuple(range(P)) if cols is None else fit.LIGHTER_COLUMNS)
    assert not got["baseline"].coef[15:].any()


def test_k_rule_prefers_shrinkage_when_the_last_day_disagrees():
    beta = np.zeros(P)
    beta[0] = 0.5
    days = make_days(11, 3, 6_000, beta=beta, noise=1.0)
    flipped = make_days(12, 1, 6_000, beta=-beta, noise=1.0)[0]
    train = [*days, flipped]
    got, ref = fit.fit_models(train)["full"], ref_fit(train, None)
    assert got.k == ref["k"] == GRID[-1]
    assert list(got.valid_sse) == sorted(got.valid_sse, reverse=True)
    agree = fit.fit_models([*days, make_days(13, 1, 6_000, beta=beta, noise=1.0)[0]])["full"]
    assert agree.k == ref_fit([*days, make_days(13, 1, 6_000, beta=beta, noise=1.0)[0]], None)["k"] != GRID[-1]


def test_a_tie_takes_the_smallest_k():
    rng = np.random.default_rng(14)
    days = []
    for _ in range(3):
        day = {}
        for c in COINS:
            x = np.full((6_000, P), 2.0)  # every feature constant: all zeroed, every k gives the same fit
            day[c] = (x, rng.normal(0.0, 1.0, 6_000))
        days.append(day)
    mod = fit.fit_models(days)["full"]
    assert len(set(mod.valid_sse)) == 1 and mod.k == GRID[0]
    assert not mod.coef[1:].any() and mod.coef[0] == pytest.approx(ref_fit(days, None)["coef"][0], abs=1e-9)


def test_no_validation_row_takes_the_smallest_k():
    days = make_days(15, 3, 6_000)
    empty = {c: (np.zeros((0, P)), np.zeros(0)) for c in COINS}
    mod = fit.fit_models([*days, empty])["full"]
    assert mod.valid_n == 0 and mod.valid_sse == (0.0,) * len(GRID) and mod.k == GRID[0]
    assert mod.n == 54_000


def test_a_coin_left_out_of_the_first_stage_is_not_validated():
    days = make_days(16, 3, 6_000)
    # SOL has rows only on the last two days: 6,000 in the first stage (left out), 12,000 in the final fit (kept)
    thin = [{c: v for c, v in days[0].items() if c != "SOL"}, days[1], days[2]]
    got, ref = fit.fit_models(thin)["full"], ref_fit(thin, None)
    assert got.valid_n == ref["n_valid"] == 12_000
    assert got.k == ref["k"] and close(got.valid_sse, ref["sse"], 1e-9, 1e-9)
    assert list(got.scaling) == list(COINS) and got.n == 48_000
    assert close(got.coef, ref["coef"], 1e-6, 1e-9)


def test_a_coin_left_out_of_the_final_fit_has_no_forecast():
    days = make_days(17, 3, 6_000)
    thin = [{c: v for c, v in d.items() if c != "ETH"} for d in days[:2]] + [
        {**days[2], "ETH": (days[2]["ETH"][0][:500], days[2]["ETH"][1][:500])}
    ]
    mod = fit.fit_models(thin)["full"]
    assert list(mod.scaling) == ["BTC", "SOL"]
    x = days[2]["ETH"][0][:10]
    assert fit.forecast_star(mod, "ETH", x) is None and fit.forecast_bps(mod, "ETH", x) is None
    assert fit.forecast_star(mod, "BTC", x).shape == (10,)


def test_forecast_uses_the_final_scaling_and_is_not_clipped():
    days = make_days(18, 3, 6_000)
    mod = fit.fit_models(days)["full"]
    x = make_rows(np.random.default_rng(19), 50, np.zeros(P), 1.0)[0]
    x[0, :] = 1e6  # far outside: every scaled feature is clipped to 5, the forecast is whatever that gives
    for c in COINS:
        sc = mod.scaling[c]
        z = fit.transform(x, sc)
        want = mod.coef[0] + z @ mod.coef[1:]
        assert np.array_equal(fit.forecast_star(mod, c, x), want)
        assert np.array_equal(fit.forecast_bps(mod, c, x), want * sc.s_coin)
        assert np.array_equal(fit.star(mod.coef, z), want)
    assert z[0].max() == lock.SCALED_CLIP
    s = {c: mod.scaling[c].s_coin for c in COINS}
    assert s["SOL"] > 2.0 * s["ETH"] > 4.0 * s["BTC"]  # the coins' targets differ in scale and each keeps its own


def test_fit_models_needs_two_days():
    days = make_days(20, 1, 12_000)
    with pytest.raises(ValueError):
        fit.fit_models(days)
    with pytest.raises(ValueError):
        fit.fit_models([])


def test_the_judged_day_is_not_an_input():
    """fit_models sees training days only. Rows appended after the last training day change the result (so the caller
    must not pass the judged day), and the same training days give the same bits."""
    days = make_days(21, 3, 6_000)
    a, b = fit.fit_models(days)["full"], fit.fit_models(days)["full"]
    assert np.array_equal(a.coef, b.coef) and a.k == b.k and a.valid_sse == b.valid_sse
    c = fit.fit_models([*days, make_days(22, 1, 6_000)[0]])["full"]
    assert not np.array_equal(a.coef, c.coef)


def test_imports_stay_inside_the_package():
    tree = ast.parse(Path(fit.__file__).read_text(encoding="utf-8"))
    seen = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            seen.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            if node.module == "horizon.f1":
                assert {alias.name for alias in node.names} <= {"lock", "readings"}
            else:
                seen.add(node.module)
    assert seen <= {"__future__", "collections.abc", "dataclasses", "numpy", "typing"}, seen
