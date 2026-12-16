"""Tests for sandbox.calibrate_a6, the registered synthetic check of Amendment 6 (build brief 55b, draft 5).

Everything is synthetic and small: panels of 60 to 2,000 days, 1 to 20 panels, 30 to 200 resamples (a patch of
`scan.RESAMPLES`). The brief names 60 to 400 days and 50 to 200 resamples. The tests of the mean position and of the
holds use 1,500 and 2,000 days, so that their bounds stand many standard errors off, and the `small` and
`verdict_env` fixtures use 40 resamples and the first case of test 11 uses 30. The research lead accepted these sizes
in writing after the code review named them (handover 64, 2026-12-15): no assertion is weaker for them.

Every seed of this file is a literal from 47,100 to 47,199. The three reserved seeds appear in
test 1 only, to be compared with the module's constants. No test passes a reserved seed to anything or runs a function
on a default seed. The one run on the module's own `PROBE_SEED` is the second case of test 11, whose recorders refuse
every other seed before they call the real function.

Seeds of this file:

    47,101 and 47,102  the seeds of the panels
    47,111 to 47,114   the stand-ins for the level, Sharpe, bootstrap and probe seeds
    47,120             a bootstrap seed of test 8
    47,199             a changed seed in a header of test 10
"""

from __future__ import annotations

import hashlib
import inspect
import json
import math
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from r4 import stats as r4_stats
from sandbox import calibrate_a6 as mod
from sandbox import scan

SEED = 47101
SEED_B = 47102
LEVEL_T = 47111
SHARPE_T = 47112
BOOT_T = 47113
PROBE_T = 47114
BOOT_8 = 47120
SEED_CHANGED = 47199

SIGMA = [0.004 + 0.0004 * i for i in range(10)]
KIND_NAMES = ["plain", "calm2", "calm5", "vol5", "long90", "signs80", "holds", "exits", "reversal"]
LEVEL_RECORD_KEYS = {"kind", "panel", "identity", "z", "zOld", "plain"}


# The reference of the generator and of the positions, written here from the brief's words.


def _reference_draws(seed: int, kind: int, panel: int, days: int) -> dict[str, Any]:
    rng = np.random.default_rng([seed, kind, panel])
    scale = math.sqrt((8 - 2) / 8)
    out: dict[str, Any] = {}
    out["h0"] = rng.standard_normal()
    out["eta"] = rng.standard_normal(days)
    out["u_state"] = rng.random(days)
    out["g"] = np.clip(rng.standard_t(8, days) * scale, -6.0, 6.0)
    out["e"] = np.clip(rng.standard_t(8, (days, 10)) * scale, -6.0, 6.0)
    out["g2"] = np.clip(rng.standard_t(8, days) * scale, -6.0, 6.0)
    out["e2"] = np.clip(rng.standard_t(8, (days, 10)) * scale, -6.0, 6.0)
    out["u_pos"] = rng.random((days, 10))
    out["u_exit"] = rng.random((days, 10))
    return out


def _reference_volatility(h0: float, eta: np.ndarray) -> np.ndarray:
    h = [0.95 * h0 * 0.10 / math.sqrt(1 - 0.95**2) + 0.10 * eta[0]]
    for t in range(1, len(eta)):
        h.append(0.95 * h[-1] + 0.10 * eta[t])
    return np.minimum(np.exp(np.array(h)), 3.0)


def _reference_state(u_state: np.ndarray) -> np.ndarray:
    a = [bool(u_state[0] < 0.5)]
    for t in range(1, len(u_state)):
        a.append(a[-1] != bool(u_state[t] < 0.1))
    return np.array(a)


def _ref_plain(u: np.ndarray) -> np.ndarray:
    days, coins = u.shape
    w = np.zeros((days, coins))
    for i in range(coins):
        sign = 1.0 if u[0, i] < 0.5 else -1.0
        w[0, i] = sign
        for t in range(1, days):
            if u[t, i] < 0.1:
                sign = -sign
            w[t, i] = sign
    return w


def _ref_held(u: np.ndarray) -> np.ndarray:
    days, coins = u.shape
    held = np.zeros((days, coins), dtype=bool)
    for i in range(coins):
        held[0, i] = u[0, i] < 0.9
        for t in range(1, days):
            if held[t - 1, i]:
                held[t, i] = u[t, i] >= 0.02
            else:
                held[t, i] = u[t, i] < 0.18
    return held


def _ref_holds(u: np.ndarray) -> np.ndarray:
    days, coins = u.shape
    w = np.zeros((days, coins))
    for i in range(coins):
        t, row, holding = 0, 0, False
        while t < days:
            x = u[row, i]
            row += 1
            length = 30 + int(71 * x) if holding else 10 + int(31 * x)
            if holding:
                for k in range(t, min(t + length, days)):
                    w[k, i] = 1.0
            t += length
            holding = not holding
    return w


def _ref_exits(u: np.ndarray, u_exit: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    days, coins = u.shape
    w = np.zeros((days, coins))
    exit_day = np.zeros((days, coins), dtype=bool)
    for i in range(coins):
        held = bool(u[0, i] < 0.5)
        w[0, i] = 1.0 if held else 0.0
        for t in range(1, days):
            x = u[t, i]
            if held:
                if x < 0.2:
                    w[t, i] = u_exit[t, i]
                    exit_day[t, i] = True
                    held = False
                else:
                    w[t, i] = 1.0
            elif x < 0.2:
                w[t, i] = 1.0
                held = True
    return w, exit_day


def _ref_reversal(r: np.ndarray) -> np.ndarray:
    days, coins = r.shape
    w = np.zeros((days, coins))
    for i in range(coins):
        for t in range(100, days):
            total = float(np.sum(r[t - 100 : t, i]))
            w[t, i] = 1.0 if total < 0 else (-1.0 if total > 0 else 0.0)
    return w


def _runs(column: np.ndarray) -> list[tuple[float, int]]:
    runs: list[tuple[float, int]] = []
    start = 0
    for t in range(1, len(column) + 1):
        if t == len(column) or column[t] != column[start]:
            runs.append((float(column[start]), t - start))
            start = t
    return runs


def _leaves(value: Any) -> list[Any]:
    if isinstance(value, dict):
        return [leaf for item in value.values() for leaf in _leaves(item)]
    return [value]


# 1. The constants.


def test_01_constants_seeds_kinds_and_where_the_seeds_stand() -> None:
    assert (mod.DAYS, mod.COINS, mod.N_LEVEL, mod.N_SHARPE) == (1767, 10, 2000, 1000)
    assert mod.RESAMPLES == 10_000
    assert mod.RESAMPLES == scan.RESAMPLES
    assert (mod.T_DF, mod.CLIP, mod.BETA, mod.SV_PHI, mod.SV_SD, mod.V_MAX) == (8, 6.0, 0.6, 0.95, 0.10, 3.0)
    assert mod.STATE_SWITCH == 0.1
    assert mod.SIGMA == tuple(SIGMA)
    assert mod.Z_LINE == 1.645
    assert mod.LEVEL_BAND == (60, 130)
    assert mod.SPREAD_BAND == (0.95, 1.05)
    assert mod.SHARPE_BAND == (20, 71)
    assert mod.IDENTITY_TOLERANCE == 1e-12
    assert mod.LEVEL_SEED == 20270281
    assert mod.SHARPE_SEED == 20270282
    assert mod.BOOT_SEED == 20270283
    assert isinstance(mod.PROBE_SEED, int)
    assert mod.PROBE_SEED not in {mod.LEVEL_SEED, mod.SHARPE_SEED, mod.BOOT_SEED}
    assert list(mod.KIND_NAMES) == KIND_NAMES
    assert mod.KIND_K == (1.0, 2.0, 5.0, 0.2, 1.0, 1.0, 1.0, 1.0, 1.0)
    assert mod.PART_NAMES == ("level", "sharpe-plain", "sharpe-long90", "sharpe-signs80")
    assert mod.SHARPE_PARTS == {"sharpe-plain": 0, "sharpe-long90": 4, "sharpe-signs80": 5}


def test_01_each_seed_stands_once_in_the_module_and_no_default_holds_one() -> None:
    source = Path(mod.__file__).read_text(encoding="utf-8")
    seeds = (mod.LEVEL_SEED, mod.SHARPE_SEED, mod.BOOT_SEED, mod.PROBE_SEED)
    for seed in seeds:
        assert source.count(str(seed)) == 1
    for name, function in vars(mod).items():
        if inspect.isfunction(function) and function.__module__ == mod.__name__:
            for parameter in inspect.signature(function).parameters.values():
                assert parameter.default not in seeds, name


# 2. make_panel and its draws.


@pytest.mark.parametrize("kind", [0, 2, 6, 7])
def test_02_make_panel_matches_the_draw_order_and_the_formulas(kind: int) -> None:
    days = 150
    panel = mod.make_panel(SEED, kind, 3, days=days)
    ref = _reference_draws(SEED, kind, 3, days)
    assert panel.kind == kind
    assert panel.panel == 3
    for name in ("eta", "u_state", "g", "e", "g2", "e2", "u_pos", "u_exit"):
        np.testing.assert_array_equal(getattr(panel.draws, name), ref[name])
    assert panel.draws.h0 == ref["h0"]
    v = _reference_volatility(ref["h0"], ref["eta"])
    a = _reference_state(ref["u_state"])
    z = math.sqrt(0.6) * ref["g"][:, None] + math.sqrt(1 - 0.6) * ref["e"]
    c = np.where(a, 1.0, mod.KIND_K[kind])
    s = np.array(SIGMA)[None, :] * c[:, None] * v[:, None]
    m = np.array([SIGMA[i] / 40 for i in range(8)] + [-SIGMA[8] / 40, 0.0])
    assert panel.v.shape == (days,)
    assert panel.a.shape == (days,)
    assert panel.z.shape == (days, 10)
    assert panel.R.shape == (days, 10)
    np.testing.assert_array_equal(panel.v, v)
    np.testing.assert_array_equal(panel.a, a)
    np.testing.assert_array_equal(panel.z, z)
    np.testing.assert_array_equal(panel.c, c)
    np.testing.assert_array_equal(panel.s, s)
    np.testing.assert_array_equal(panel.m, m)
    if kind != 7:
        np.testing.assert_array_equal(panel.R, m[None, :] + s * z)
    if kind == 0:
        np.testing.assert_array_equal(panel.w, _ref_plain(ref["u_pos"]))
    if kind == 6:
        np.testing.assert_array_equal(panel.w, _ref_holds(ref["u_pos"]))
    if kind == 7:
        w, exit_day = _ref_exits(ref["u_pos"], ref["u_exit"])
        np.testing.assert_array_equal(panel.w, w)
        np.testing.assert_array_equal(panel.exit_day, exit_day)


def test_02_equal_calls_equal_panels_and_another_panel_number_another_panel() -> None:
    first = mod.make_panel(SEED, 2, 0, days=100)
    again = mod.make_panel(SEED, 2, 0, days=100)
    other = mod.make_panel(SEED, 2, 1, days=100)
    other_seed = mod.make_panel(SEED_B, 2, 0, days=100)
    for name in ("v", "a", "z", "w", "R"):
        np.testing.assert_array_equal(getattr(first, name), getattr(again, name))
    assert not np.array_equal(first.v, other.v)
    assert not np.array_equal(first.z, other.z)
    assert not np.array_equal(first.v, other_seed.v)


def test_02_the_draws_do_not_depend_on_the_kind() -> None:
    # CHOICE: the brief's test 2 says kinds 0 and 2 at one seed and panel "share v, a and z", but its rule 4 seeds
    # the generator with `[seed, kind_index, panel]`, so `make_panel` on two kinds draws different numbers and the
    # sentence cannot hold for `make_panel`. What holds, and what is tested, is that the draws and their order do not
    # depend on the kind: from the same draws, kinds 0 and 2 share v, a and z, and differ in the scale c only. The
    # draws of two kinds under `make_panel` differ, as rule 4 requires. The research lead ruled after the code review
    # (handover 64, 2026-12-15): rule 4 governs, the parenthetical of the brief's test 2 is a drafting error, and this
    # test stands.
    draws = mod.draw_panel(SEED, 0, 0, 120)
    plain = mod.panel_from_draws(draws, 0, 0)
    calm = mod.panel_from_draws(draws, 2, 0)
    np.testing.assert_array_equal(plain.v, calm.v)
    np.testing.assert_array_equal(plain.a, calm.a)
    np.testing.assert_array_equal(plain.z, calm.z)
    assert not np.array_equal(plain.c, calm.c)
    first = mod.make_panel(SEED, 0, 0, days=120)
    third = mod.make_panel(SEED, 2, 0, days=120)
    assert first.z.shape == third.z.shape
    assert not np.array_equal(first.z, third.z)


# 3. The scale.


@pytest.mark.parametrize("kind", [1, 2, 3])
def test_03_the_scale_factor_follows_the_planted_state(kind: int) -> None:
    panel = mod.make_panel(SEED, kind, 0, days=300)
    expected = np.where(panel.a, 1.0, mod.KIND_K[kind])
    np.testing.assert_array_equal(panel.c, expected)
    assert set(np.unique(panel.c)) <= {1.0, mod.KIND_K[kind]}
    assert panel.a.any()
    assert not panel.a.all()


def test_03_clip_volatility_cap_and_returns_above_minus_one() -> None:
    for kind in range(9):
        for number in range(20):
            panel = mod.make_panel(SEED, kind, number, days=200)
            assert np.all(np.abs(panel.g) <= mod.CLIP)
            assert np.all(np.abs(panel.draws.e) <= mod.CLIP)
            assert np.all(panel.v <= mod.V_MAX)
            assert np.all(panel.v > 0)
            assert np.all(panel.R > -1)


# 4. The positions.


def test_04_plain_long90_and_signs80_follow_their_chains() -> None:
    days = 200
    plain = mod.make_panel(SEED, 0, 1, days=days)
    long90 = mod.make_panel(SEED, 4, 1, days=days)
    signs = mod.make_panel(SEED, 5, 1, days=days)
    np.testing.assert_array_equal(plain.w, _ref_plain(plain.draws.u_pos))
    assert set(np.unique(plain.w)) == {-1.0, 1.0}
    held = _ref_held(long90.draws.u_pos)
    np.testing.assert_array_equal(long90.w, held.astype(float))
    np.testing.assert_array_equal(signs.w, np.where(_ref_held(signs.draws.u_pos), 1.0, -1.0))
    long_panel = mod.make_panel(SEED, 4, 2, days=2000)
    signs_panel = mod.make_panel(SEED, 5, 2, days=2000)
    assert 0.8 < float(np.mean(long_panel.w)) < 0.97
    assert 0.6 < float(np.mean(signs_panel.w)) < 0.95
    calm = mod.make_panel(SEED, 1, 1, days=days)
    np.testing.assert_array_equal(calm.w, np.repeat(calm.a.astype(float)[:, None], 10, axis=1))


def test_04_holds_have_the_stated_gaps_and_holds() -> None:
    panel = mod.make_panel(SEED, 6, 1, days=1500)
    np.testing.assert_array_equal(panel.w, _ref_holds(panel.draws.u_pos))
    assert set(np.unique(panel.w)) <= {0.0, 1.0}
    for i in range(10):
        runs = _runs(panel.w[:, i])
        assert runs[0][0] == 0.0
        assert len(runs) > 6
        for value, length in runs[:-1]:
            if value == 1.0:
                assert 30 <= length <= 100
            else:
                assert 10 <= length <= 40


def test_04_exits_leave_inside_a_day_and_are_flat_after() -> None:
    days = 400
    panel = mod.make_panel(SEED, 7, 1, days=days)
    w, exit_day = _ref_exits(panel.draws.u_pos, panel.draws.u_exit)
    np.testing.assert_array_equal(panel.w, w)
    np.testing.assert_array_equal(panel.exit_day, exit_day)
    assert exit_day.sum() > 50
    np.testing.assert_array_equal(panel.w[exit_day], panel.draws.u_exit[exit_day])
    np.testing.assert_array_equal(panel.q[exit_day], panel.draws.u_exit[exit_day])
    assert np.all(panel.q[~exit_day] == 1.0)
    for t, i in zip(*np.nonzero(exit_day[:-1]), strict=True):
        enters = panel.draws.u_pos[t + 1, i] < 0.2
        assert panel.w[t + 1, i] == (1.0 if enters else 0.0)
    assert 0.3 < float(np.mean(mod.make_panel(SEED, 7, 2, days=2000).w)) < 0.8


def test_04_reversal_is_held_against_the_trailing_100_day_sum() -> None:
    panel = mod.make_panel(SEED, 8, 1, days=260)
    np.testing.assert_array_equal(panel.w, _ref_reversal(panel.R))
    assert np.all(panel.w[:100] == 0.0)
    assert set(np.unique(panel.w[100:])) == {-1.0, 1.0}
    short = mod.make_panel(SEED, 8, 1, days=80)
    assert np.all(short.w == 0.0)


@pytest.mark.parametrize("kind", range(8))
def test_04_no_position_of_kinds_0_to_7_reads_the_sign_of_an_innovation(kind: int) -> None:
    draws = mod.draw_panel(SEED, kind, 2, 300)
    flipped = mod.flip_innovations(draws)
    np.testing.assert_array_equal(flipped.g, -draws.g)
    np.testing.assert_array_equal(flipped.e2, -draws.e2)
    np.testing.assert_array_equal(flipped.u_pos, draws.u_pos)
    one = mod.panel_from_draws(draws, kind, 2)
    two = mod.panel_from_draws(flipped, kind, 2)
    for name in ("w", "q", "exit_day", "v", "a", "c", "s"):
        np.testing.assert_array_equal(getattr(one, name), getattr(two, name))
    np.testing.assert_array_equal(two.z, -one.z)


# 5. The exit day.


def test_05_the_exit_day_is_planted_in_two_parts() -> None:
    days = 300
    draws = mod.draw_panel(SEED, 7, 0, days)
    panel = mod.panel_from_draws(draws, 7, 0)
    assert panel.exit_day.any()
    np.testing.assert_allclose(panel.R, panel.R1 + panel.R2, rtol=0, atol=1e-15)
    q = panel.q
    m = panel.m[None, :]
    np.testing.assert_allclose(panel.R1, q * m + panel.s * np.sqrt(q) * panel.z, rtol=0, atol=1e-15)
    np.testing.assert_allclose(panel.R2, (1 - q) * m + panel.s * np.sqrt(1 - q) * panel.z2, rtol=0, atol=1e-15)
    off = ~panel.exit_day
    assert np.all(panel.R2[off] == 0.0)
    np.testing.assert_array_equal(panel.R1[off], panel.R[off])
    series = mod.series_of(panel)
    term = np.where(panel.exit_day, panel.R1, panel.w * panel.R)
    np.testing.assert_allclose(series.values, term.sum(axis=1) / 10, rtol=0, atol=1e-14)
    np.testing.assert_array_equal(panel.w[panel.exit_day], panel.q[panel.exit_day])


def test_05_with_zero_innovations_the_parts_split_the_drift() -> None:
    days = 300
    draws = mod.draw_panel(SEED, 7, 0, days)
    zero = replace(draws, g=np.zeros(days), e=np.zeros((days, 10)), g2=np.zeros(days), e2=np.zeros((days, 10)))
    panel = mod.panel_from_draws(zero, 7, 0)
    assert panel.exit_day.any()
    m = panel.m[None, :]
    np.testing.assert_allclose(panel.R1, panel.q * m, rtol=0, atol=1e-15)
    np.testing.assert_allclose(panel.R2, (1 - panel.q) * m, rtol=0, atol=1e-15)


def test_05_with_no_drift_and_no_second_innovation_the_held_part_is_the_scaled_innovation() -> None:
    days = 300
    draws = mod.draw_panel(SEED, 7, 0, days)
    quiet = replace(draws, g2=np.zeros(days), e2=np.zeros((days, 10)))
    panel = mod.panel_from_draws(quiet, 7, 0, level=False)
    assert np.all(panel.m == 0.0)
    assert panel.exit_day.any()
    np.testing.assert_allclose(panel.R1, panel.s * np.sqrt(panel.q) * panel.z, rtol=0, atol=1e-15)
    np.testing.assert_allclose(panel.R2, 0.0, rtol=0, atol=1e-15)


# 6. The series.


def _reference_series(panel: mod.Panel) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    days = len(panel.v)
    values = np.zeros(days)
    drift_free = np.zeros(days)
    centered = np.zeros(days)
    for i in range(10):
        simple = [float(panel.R[t, i]) for t in range(days)]
        mean_simple = sum(simple) / days
        pbar = sum(float(panel.w[t, i]) for t in range(days)) / days
        for t in range(days):
            weight = float(panel.w[t, i])
            term = float(panel.R1[t, i]) if panel.exit_day[t, i] else weight * simple[t]
            values[t] += term / 10
            drift_free[t] += (term - weight * mean_simple) / 10
            centered[t] += (term - pbar * simple[t]) / 10
    return values, drift_free, centered


@pytest.mark.parametrize("kind", range(9))
def test_06_the_series_equal_a_plain_loop_and_the_identity_holds(kind: int) -> None:
    for number in range(5):
        panel = mod.make_panel(SEED, kind, number, days=130)
        series = mod.series_of(panel)
        values, drift_free, centered = _reference_series(panel)
        np.testing.assert_allclose(series.values, values, rtol=0, atol=1e-12)
        np.testing.assert_allclose(series.drift_free, drift_free, rtol=0, atol=1e-12)
        assert series.centered is not None
        np.testing.assert_allclose(series.centered, centered, rtol=0, atol=1e-12)
        assert abs(float(np.mean(series.centered)) - float(np.mean(series.drift_free))) <= 1e-12
        assert mod.read_level(panel)["identity"] is True


def test_06_the_series_build_is_the_scans_own() -> None:
    panel = mod.make_panel(SEED, 4, 0, days=130)
    series = mod.series_of(panel)
    assert isinstance(series, scan.SeriesBuild)
    assert series.coins == tuple(f"C{i}" for i in range(10))
    np.testing.assert_array_equal(series.days, np.arange(130, dtype=np.int64) * 86_400_000)
    assert series.held_coin_days == int(np.count_nonzero(panel.w))
    assert series.uncovered_coin_days == 0
    assert series.has_series
    assert len(series.values) == len(series.drift_free) == len(series.centered) == 130


# 7. read_level.


@pytest.mark.parametrize("kind", [0, 2, 5])
def test_07_read_level_takes_z_from_the_scans_own_call_path(kind: int) -> None:
    panel = mod.make_panel(SEED, kind, 0, days=400)
    record = mod.read_level(panel)
    series = mod.series_of(panel)
    assert set(record) == LEVEL_RECORD_KEYS
    assert record["kind"] == kind
    assert record["panel"] == 0
    assert record["identity"] is True
    c, d = series.centered, series.drift_free
    assert c is not None

    def z_of(x: np.ndarray) -> float:
        return scan.module_z(
            r4_stats.per_period_sharpe(x),
            len(x),
            r4_stats.sample_skewness(x),
            r4_stats.sample_kurtosis(x),
            r4_stats.long_run_variance_factor(x),
        )

    assert record["z"] == pytest.approx(z_of(c), rel=1e-12)
    assert record["zOld"] == pytest.approx(z_of(d), rel=1e-12)
    assert record["plain"] == pytest.approx(float(np.mean(c) / np.std(c, ddof=1) * math.sqrt(len(c))), rel=1e-12)
    json.dumps(record, allow_nan=False)


def test_07_the_corrected_z_differs_from_the_old_one_for_a_calm_period_cell() -> None:
    record = mod.read_level(mod.make_panel(SEED, 2, 0, days=400))
    assert record["z"] != record["zOld"]


def test_07_a_figure_that_is_not_a_finite_number_is_null() -> None:
    assert mod.finite_or_none(float("nan")) is None
    assert mod.finite_or_none(math.inf) is None
    assert mod.finite_or_none(None) is None
    assert mod.finite_or_none(True) is None
    assert mod.finite_or_none(1.5) == 1.5
    assert mod.finite_or_none(np.float64(2.0)) == 2.0
    assert mod.finite_or_none(3) == 3.0


# 8. read_sharpe.


def test_08_read_sharpe_is_the_scans_difference_p_on_the_given_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scan, "RESAMPLES", 60)
    panel = mod.make_panel(SEED, 0, 0, days=150, level=False)
    assert np.all(panel.m == 0.0)
    values = (panel.w * panel.R).sum(axis=1) / 10
    baseline = panel.R.mean(axis=1)
    expected = scan.sharpe_difference_p(values, baseline, seed=BOOT_8)[0]
    record = mod.read_sharpe(panel, BOOT_8)
    assert record == {"kind": 0, "panel": 0, "p": expected}
    # The count of resamples is the scan's at call time: p has the granularity 1 / 61.
    assert abs(record["p"] * 61 - round(record["p"] * 61)) < 1e-9
    assert 0.0 < record["p"] <= 1.0


# Patched module for the parts.


@pytest.fixture
def small(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setattr(mod, "DAYS", 130)
    monkeypatch.setattr(mod, "N_LEVEL", 3)
    monkeypatch.setattr(mod, "N_SHARPE", 3)
    monkeypatch.setattr(mod, "LEVEL_SEED", LEVEL_T)
    monkeypatch.setattr(mod, "SHARPE_SEED", SHARPE_T)
    monkeypatch.setattr(mod, "BOOT_SEED", BOOT_T)
    monkeypatch.setattr(scan, "RESAMPLES", 40)
    return monkeypatch


def _run(part: str, out: Path) -> int:
    return mod.main(["--part", part, "--out", str(out)])


# 9. The parts.


def test_09_level_part_header_lines_resume_and_refusals(small: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "a6-level.jsonl"
    assert _run("level", tmp_path) == 0
    raw = path.read_bytes()
    assert raw.endswith(b"\n")
    lines = raw.split(b"\n")[:-1]
    assert len(lines) == 1 + 27
    header = json.loads(lines[0])
    assert header["part"] == "level"
    assert header["seeds"] == {"level": LEVEL_T, "sharpe": SHARPE_T, "boot": BOOT_T}
    assert header["days"] == 130
    assert header["resamples"] == 40
    assert header["numpy"] == np.__version__
    assert header["calibrateSha256"] == hashlib.sha256(Path(mod.__file__).read_bytes()).hexdigest()
    assert header["scanSha256"] == hashlib.sha256(Path(scan.__file__).read_bytes()).hexdigest()
    assert header["statsSha256"] == hashlib.sha256(Path(r4_stats.__file__).read_bytes()).hexdigest()
    assert header == mod.header_for("level")
    for index, line in enumerate(lines[1:]):
        record = json.loads(line)
        assert set(record) == LEVEL_RECORD_KEYS
        assert (record["kind"], record["panel"]) == (index // 3, index % 3)
    # A second start adds nothing.
    assert _run("level", tmp_path) == 0
    assert path.read_bytes() == raw
    # A start after the file was cut to its first lines completes it to the same bytes.
    path.write_bytes(b"\n".join(lines[:6]) + b"\n")
    assert _run("level", tmp_path) == 0
    assert path.read_bytes() == raw
    # A file cut inside its last line is completed to the same bytes.
    path.write_bytes(raw[:-15])
    assert _run("level", tmp_path) == 0
    assert path.read_bytes() == raw
    # A file cut inside its header line is written again whole.
    path.write_bytes(raw[:20])
    assert _run("level", tmp_path) == 0
    assert path.read_bytes() == raw


def test_09_a_refused_folder_exits_2_and_is_left_as_it_was(small: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "a6-level.jsonl"
    assert _run("level", tmp_path) == 0
    raw = path.read_bytes()
    lines = raw.split(b"\n")[:-1]
    swapped = list(lines)
    swapped[2], swapped[3] = swapped[3], swapped[2]
    broken = list(lines)
    broken[5] = b"{not a line"
    other = dict(json.loads(lines[0]), calibrateSha256="0" * 64)
    cases = {
        "a line out of order": b"\n".join(swapped) + b"\n",
        "a line that does not parse": b"\n".join(broken) + b"\n",
        "more lines than the part holds": raw + lines[-1] + b"\n",
        "another hash in the header": json.dumps(other).encode() + b"\n" + b"\n".join(lines[1:]) + b"\n",
        "a header that does not parse": b"{no header\n" + b"\n".join(lines[1:]) + b"\n",
    }
    for name, content in cases.items():
        path.write_bytes(content)
        assert _run("level", tmp_path) == 2, name
        assert path.read_bytes() == content, name


def test_09_the_sharpe_parts_write_their_own_kind(small: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for part, kind in mod.SHARPE_PARTS.items():
        assert _run(part, tmp_path) == 0
        path = tmp_path / f"a6-{part}.jsonl"
        raw = path.read_bytes()
        lines = raw.split(b"\n")[:-1]
        assert len(lines) == 1 + 3
        header = json.loads(lines[0])
        assert header["part"] == part
        assert header["seeds"] == {"level": LEVEL_T, "sharpe": SHARPE_T, "boot": BOOT_T}
        for index, line in enumerate(lines[1:]):
            record = json.loads(line)
            assert set(record) == {"kind", "panel", "p"}
            assert (record["kind"], record["panel"]) == (kind, index)
            assert 0.0 < record["p"] <= 1.0
        path.write_bytes(b"\n".join(lines[:2]) + b"\n")
        assert _run(part, tmp_path) == 0
        assert path.read_bytes() == raw


def test_09_bad_arguments_and_a_file_in_place_of_the_folder_exit_2(small: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # `small` stands in for the reserved seeds as a defence: no draw is reachable from these calls.
    with pytest.raises(SystemExit) as excinfo:
        mod.main(["--part", "nonsense", "--out", str(tmp_path)])
    assert excinfo.value.code == 2
    with pytest.raises(SystemExit) as excinfo:
        mod.main(["--out", str(tmp_path)])
    assert excinfo.value.code == 2
    with pytest.raises(SystemExit) as excinfo:
        mod.main(["--part", "level", "--verdict", "--out", str(tmp_path)])
    assert excinfo.value.code == 2
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    assert mod.main(["--part", "level", "--out", str(blocker)]) == 2


# 10. --verdict on files written in the test.


GOOD_Z = (2.0, 2.0, 1.0, 0.0)
GOOD_PLAIN = (1.0, -1.0, 0.5, -0.5)
GOOD_P = (0.01, 0.02, 0.5, 0.9)


@pytest.fixture
def verdict_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setattr(mod, "DAYS", 130)
    monkeypatch.setattr(mod, "N_LEVEL", 4)
    monkeypatch.setattr(mod, "N_SHARPE", 4)
    monkeypatch.setattr(mod, "LEVEL_SEED", LEVEL_T)
    monkeypatch.setattr(mod, "SHARPE_SEED", SHARPE_T)
    monkeypatch.setattr(mod, "BOOT_SEED", BOOT_T)
    monkeypatch.setattr(scan, "RESAMPLES", 40)
    monkeypatch.setattr(mod, "LEVEL_BAND", (1, 2))
    monkeypatch.setattr(mod, "SPREAD_BAND", (0.5, 1.5))
    monkeypatch.setattr(mod, "SHARPE_BAND", (1, 2))
    return monkeypatch


def _files() -> dict[str, list[dict[str, Any]]]:
    files: dict[str, list[dict[str, Any]]] = {}
    level: list[dict[str, Any]] = [mod.header_for("level")]
    for kind in range(9):
        for panel in range(4):
            level.append(
                {
                    "kind": kind,
                    "panel": panel,
                    "identity": True,
                    "z": GOOD_Z[panel],
                    "zOld": 0.5,
                    "plain": GOOD_PLAIN[panel],
                }
            )
    files["level"] = level
    for part, kind in mod.SHARPE_PARTS.items():
        rows: list[dict[str, Any]] = [mod.header_for(part)]
        rows.extend({"kind": kind, "panel": i, "p": GOOD_P[i]} for i in range(4))
        files[part] = rows
    return files


def _row(files: dict[str, list[dict[str, Any]]], kind: int, panel: int) -> dict[str, Any]:
    return files["level"][1 + kind * 4 + panel]


def _write(out: Path, files: dict[str, list[dict[str, Any]]]) -> None:
    for part, rows in files.items():
        (out / f"a6-{part}.jsonl").write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in rows))


def _verdict(out: Path) -> int:
    return mod.main(["--verdict", "--out", str(out)])


def test_10_pass_when_every_band_holds(
    verdict_env: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = _files()
    _write(tmp_path, files)
    assert _verdict(tmp_path) == 0
    captured = capsys.readouterr()
    for text in (captured.out, captured.err):
        # The folder's own name is not the program's output.
        assert "PASS" not in text.replace(str(tmp_path), "")
        assert "FAIL" not in text.replace(str(tmp_path), "")
    raw = (tmp_path / "a6-check.json").read_text(encoding="utf-8")
    assert raw.endswith("}\n")
    assert raw.startswith('{\n  "mark"')
    result = json.loads(raw)
    assert result["verdict"] == "PASS"
    assert result["mark"] == "SANDBOX, exploration, no claim"
    assert list(result["level"]) == KIND_NAMES[:8]
    plain = result["level"]["plain"]
    assert plain["identityMisses"] == 0
    assert plain["count"] == 2
    assert plain["countOld"] == 0
    assert plain["share"] == 0.5
    assert plain["shareOld"] == 0.0
    assert plain["spread"] == pytest.approx(float(np.std(GOOD_PLAIN, ddof=1)))
    assert plain["levelPass"] is True
    assert plain["spreadPass"] is True
    assert list(result["printed"]) == ["reversal"]
    assert "levelPass" not in result["printed"]["reversal"]
    assert "spreadPass" not in result["printed"]["reversal"]
    assert result["printed"]["reversal"]["identityMisses"] == 0
    assert result["sharpe"] == {
        "plain": {"count": 2, "sharpePass": True},
        "long90": {"count": 2, "sharpePass": True},
        "signs80": {"count": 2, "sharpePass": True},
    }
    assert result["seeds"] == {"level": LEVEL_T, "sharpe": SHARPE_T, "boot": BOOT_T}
    assert result["headers"] == {part: rows[0] for part, rows in files.items()}
    assert result["constants"]["levelBand"] == [1, 2]
    assert result["constants"]["resamples"] == 40


def _count_above(files: dict[str, list[dict[str, Any]]]) -> None:
    for panel in range(4):
        _row(files, 3, panel)["z"] = 2.0


def _count_below(files: dict[str, list[dict[str, Any]]]) -> None:
    for panel in range(4):
        _row(files, 2, panel)["z"] = 0.0


def _null_z(files: dict[str, list[dict[str, Any]]]) -> None:
    for panel in range(4):
        _row(files, 0, panel)["z"] = None


def _spread_outside(files: dict[str, list[dict[str, Any]]]) -> None:
    for panel, value in enumerate((3.0, -3.0, 2.0, -2.0)):
        _row(files, 5, panel)["plain"] = value


def _null_plain(files: dict[str, list[dict[str, Any]]]) -> None:
    _row(files, 4, 1)["plain"] = None


def _identity_miss(files: dict[str, list[dict[str, Any]]]) -> None:
    _row(files, 1, 2)["identity"] = False


def _sharpe_count(files: dict[str, list[dict[str, Any]]]) -> None:
    for row in files["sharpe-long90"][1:]:
        row["p"] = 0.5


@pytest.mark.parametrize(
    "mutate",
    [_count_above, _count_below, _null_z, _spread_outside, _null_plain, _identity_miss, _sharpe_count],
)
def test_10_fail_for_one_figure_outside_its_band(
    verdict_env: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], mutate: Any
) -> None:
    files = _files()
    mutate(files)
    _write(tmp_path, files)
    assert _verdict(tmp_path) == 0
    captured = capsys.readouterr()
    for text in (captured.out, captured.err):
        # A failing verdict is not printed either. The folder's own name is not the program's output.
        assert "PASS" not in text.replace(str(tmp_path), "")
        assert "FAIL" not in text.replace(str(tmp_path), "")
    result = json.loads((tmp_path / "a6-check.json").read_text(encoding="utf-8"))
    assert result["verdict"] == "FAIL"


def test_10_a_null_plain_gives_a_null_spread_and_a_failed_spread_band(
    verdict_env: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    files = _files()
    _null_plain(files)
    _write(tmp_path, files)
    assert _verdict(tmp_path) == 0
    result = json.loads((tmp_path / "a6-check.json").read_text(encoding="utf-8"))
    assert result["level"]["long90"]["spread"] is None
    assert result["level"]["long90"]["spreadPass"] is False


def test_10_the_reversal_kind_decides_nothing_and_shows_under_printed(
    verdict_env: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    files = _files()
    _row(files, 8, 1)["identity"] = False
    for panel in range(4):
        _row(files, 8, panel)["z"] = 2.0
        _row(files, 8, panel)["plain"] = 9.0 * (panel + 1)
    _write(tmp_path, files)
    assert _verdict(tmp_path) == 0
    result = json.loads((tmp_path / "a6-check.json").read_text(encoding="utf-8"))
    assert result["verdict"] == "PASS"
    assert result["printed"]["reversal"]["identityMisses"] == 1
    assert result["printed"]["reversal"]["count"] == 4


def _short(files: dict[str, list[dict[str, Any]]]) -> None:
    files["level"].pop()


def _one_more(files: dict[str, list[dict[str, Any]]]) -> None:
    files["sharpe-plain"].append({"kind": 0, "panel": 4, "p": 0.1})


def _out_of_order(files: dict[str, list[dict[str, Any]]]) -> None:
    # CHOICE: the case of note 1 of the last review of the brief, a line out of order under `--verdict`, is one case
    # of the exit 3 test, here in the file of the third Sharpe part.
    files["sharpe-signs80"][2], files["sharpe-signs80"][3] = files["sharpe-signs80"][3], files["sharpe-signs80"][2]


def _wrong_kind(files: dict[str, list[dict[str, Any]]]) -> None:
    _row(files, 3, 0)["kind"] = 4


def _no_figure(files: dict[str, list[dict[str, Any]]]) -> None:
    del files["sharpe-long90"][2]["p"]


@pytest.mark.parametrize("mutate", [_short, _one_more, _out_of_order, _wrong_kind, _no_figure])
def test_10_exit_3_and_no_file_for_a_part_that_is_not_whole(
    verdict_env: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    mutate: Any,
) -> None:
    files = _files()
    mutate(files)
    _write(tmp_path, files)
    assert _verdict(tmp_path) == 3
    assert not (tmp_path / "a6-check.json").exists()
    captured = capsys.readouterr()
    assert "PASS" not in captured.out + captured.err
    assert "FAIL" not in captured.out + captured.err


def test_10_exit_3_for_a_missing_file_a_missing_newline_and_a_middle_line_that_does_not_parse(
    verdict_env: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # CHOICE: note 3 of the last review of the brief. A middle line that does not parse under `--verdict` is exit 3,
    # the same as a part that is not whole, and so are a missing file and a file with no final newline.
    files = _files()
    _write(tmp_path, files)
    original = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    (tmp_path / "a6-sharpe-long90.jsonl").unlink()
    assert _verdict(tmp_path) == 3
    for name, content in original.items():
        (tmp_path / name).write_bytes(content)
    path = tmp_path / "a6-level.jsonl"
    path.write_bytes(original["a6-level.jsonl"][:-1])
    assert _verdict(tmp_path) == 3
    path.write_bytes(original["a6-level.jsonl"])
    lines = original["a6-sharpe-signs80.jsonl"].split(b"\n")[:-1]
    lines[2] = b"{not json"
    (tmp_path / "a6-sharpe-signs80.jsonl").write_bytes(b"\n".join(lines) + b"\n")
    assert _verdict(tmp_path) == 3
    assert not (tmp_path / "a6-check.json").exists()
    (tmp_path / "a6-sharpe-signs80.jsonl").write_bytes(original["a6-sharpe-signs80.jsonl"])
    assert _verdict(tmp_path) == 0


def test_10_exit_2_and_no_new_file_when_the_check_file_exists(verdict_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _write(tmp_path, _files())
    target = tmp_path / "a6-check.json"
    target.write_text("old\n", encoding="utf-8")
    assert _verdict(tmp_path) == 2
    assert target.read_text(encoding="utf-8") == "old\n"


HEADER_CHANGES = [
    ("calibrateSha256", "0" * 64),
    ("scanSha256", "1" * 64),
    ("statsSha256", "2" * 64),
    ("numpy", "0.0.0"),
    ("seeds", {"level": LEVEL_T, "sharpe": SHARPE_T, "boot": SEED_CHANGED}),
    ("days", 131),
    ("resamples", 41),
    ("part", "level"),
]


@pytest.mark.parametrize(("key", "value"), HEADER_CHANGES)
def test_10_exit_2_and_no_file_when_a_header_differs(
    verdict_env: pytest.MonkeyPatch, tmp_path: Path, key: str, value: Any
) -> None:
    files = _files()
    files["sharpe-long90"][0][key] = value
    _write(tmp_path, files)
    assert _verdict(tmp_path) == 2
    assert not (tmp_path / "a6-check.json").exists()


def test_10_a_header_line_that_does_not_parse_is_exit_2(verdict_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _write(tmp_path, _files())
    path = tmp_path / "a6-level.jsonl"
    lines = path.read_bytes().split(b"\n")
    lines[0] = b"{not a header"
    path.write_bytes(b"\n".join(lines))
    assert _verdict(tmp_path) == 2
    assert not (tmp_path / "a6-check.json").exists()


def test_10_the_checks_of_exit_2_run_before_those_of_exit_3(verdict_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # CHOICE: when an exit 2 condition and an exit 3 condition hold together, the verdict exits 2 (the suggestion of the
    # last review of the brief, note 2). Both leave no file.
    files = _files()
    files["level"].pop()
    files["sharpe-plain"][0]["numpy"] = "0.0.0"
    _write(tmp_path, files)
    assert _verdict(tmp_path) == 2
    files = _files()
    files["level"].pop()
    _write(tmp_path, files)
    target = tmp_path / "a6-check.json"
    target.write_text("old\n", encoding="utf-8")
    assert _verdict(tmp_path) == 2
    assert target.read_text(encoding="utf-8") == "old\n"
    target.unlink()
    assert _verdict(tmp_path) == 3
    assert not target.exists()


# 11. --probe.


def _probe_recorders(monkeypatch: pytest.MonkeyPatch, allowed: int) -> dict[str, list[int]]:
    seen: dict[str, list[int]] = {"make_panel": [], "sharpe_difference_p": []}
    real_make = mod.make_panel
    real_sharpe = scan.sharpe_difference_p
    make_signature = inspect.signature(real_make)
    sharpe_signature = inspect.signature(real_sharpe)

    def make(*args: Any, **kwargs: Any) -> Any:
        seed = make_signature.bind(*args, **kwargs).arguments["seed"]
        seen["make_panel"].append(seed)
        if seed != allowed:
            raise AssertionError(f"make_panel was called on the seed {seed}")
        return real_make(*args, **kwargs)

    def sharpe(*args: Any, **kwargs: Any) -> Any:
        bound = sharpe_signature.bind(*args, **kwargs)
        bound.apply_defaults()
        seed = bound.arguments["seed"]
        seen["sharpe_difference_p"].append(seed)
        if seed != allowed:
            raise AssertionError(f"sharpe_difference_p was called on the seed {seed}")
        return real_sharpe(*args, **kwargs)

    monkeypatch.setattr(mod, "make_panel", make)
    monkeypatch.setattr(scan, "sharpe_difference_p", sharpe)
    return seen


def _check_probe_file(out: Path) -> None:
    result = json.loads((out / "a6-probe.json").read_text(encoding="utf-8"))
    assert set(result) == {"mark", "seconds"}
    seconds = result["seconds"]
    assert set(seconds["makePanel"]) == set(KIND_NAMES)
    assert set(seconds["readLevel"]) == set(KIND_NAMES)
    leaves = _leaves(seconds)
    assert len(leaves) == 9 + 9 + 2 + 4
    assert all(isinstance(leaf, float) and leaf >= 0.0 for leaf in leaves)


def test_11_probe_on_test_literals_draws_nothing_on_another_seed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # CHOICE: note 5 of the last review of the brief. All four seeds of the module are replaced by distinct test
    # literals, both recorders refuse every seed but the literal of `PROBE_SEED` before they call the real function,
    # and the test asserts that each recorder was called at least once.
    monkeypatch.setattr(mod, "PROBE_SEED", PROBE_T)
    monkeypatch.setattr(mod, "LEVEL_SEED", LEVEL_T)
    monkeypatch.setattr(mod, "SHARPE_SEED", SHARPE_T)
    monkeypatch.setattr(mod, "BOOT_SEED", BOOT_T)
    monkeypatch.setattr(mod, "DAYS", 60)
    monkeypatch.setattr(scan, "RESAMPLES", 30)
    assert len({PROBE_T, LEVEL_T, SHARPE_T, BOOT_T}) == 4
    seen = _probe_recorders(monkeypatch, PROBE_T)
    assert mod.main(["--probe", "--out", str(tmp_path)]) == 0
    assert len(seen["make_panel"]) >= 1
    assert len(seen["sharpe_difference_p"]) >= 1
    assert set(seen["make_panel"]) == {PROBE_T}
    assert set(seen["sharpe_difference_p"]) == {PROBE_T}
    _check_probe_file(tmp_path)


def test_11_probe_on_the_modules_own_seeds_uses_the_probe_seed_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The one test that runs the module's own `PROBE_SEED`. The recorders refuse any other seed before they call the
    # real function.
    monkeypatch.setattr(mod, "DAYS", 60)
    monkeypatch.setattr(scan, "RESAMPLES", 50)
    seen = _probe_recorders(monkeypatch, mod.PROBE_SEED)
    assert mod.main(["--probe", "--out", str(tmp_path)]) == 0
    assert len(seen["make_panel"]) >= 1
    assert len(seen["sharpe_difference_p"]) >= 1
    assert set(seen["make_panel"]) == {mod.PROBE_SEED}
    assert set(seen["sharpe_difference_p"]) == {mod.PROBE_SEED}
    _check_probe_file(tmp_path)


# 12. The drift of the panels the parts build.


def test_12_the_parts_build_their_panels_with_the_stated_drift_and_seeds(
    small: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    built: list[tuple[int, int, int, bool, mod.Panel]] = []
    boot_seeds: list[int] = []
    real_make = mod.make_panel
    real_sharpe = scan.sharpe_difference_p

    def spy_make(seed: int, kind_index: int, panel: int, days: int, *, level: bool = True) -> mod.Panel:
        assert days == 130
        result = real_make(seed, kind_index, panel, days=days, level=level)
        built.append((seed, kind_index, panel, level, result))
        return result

    def spy_sharpe(*args: Any, **kwargs: Any) -> Any:
        boot_seeds.append(kwargs["seed"])
        return real_sharpe(*args, **kwargs)

    small.setattr(mod, "make_panel", spy_make)
    small.setattr(scan, "sharpe_difference_p", spy_sharpe)
    small.setattr(mod, "N_LEVEL", 1)
    small.setattr(mod, "N_SHARPE", 2)
    expected = [SIGMA[i] / 40 for i in range(8)] + [-SIGMA[8] / 40, 0.0]
    assert _run("level", tmp_path) == 0
    assert len(built) == 9
    for seed, kind, panel, level, result in built:
        assert seed == LEVEL_T
        assert panel == 0
        assert level is True
        assert result.kind == kind
        assert result.m.tolist() == expected
    built.clear()
    for part, kind in mod.SHARPE_PARTS.items():
        assert _run(part, tmp_path) == 0
        assert [(seed, k, number, level) for seed, k, number, level, _ in built] == [
            (SHARPE_T, kind, 0, False),
            (SHARPE_T, kind, 1, False),
        ]
        for *_, result in built:
            assert np.all(result.m == 0.0)
        built.clear()
    assert boot_seeds == [BOOT_T] * 6
