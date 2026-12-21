"""Tests for horizon-v1 synthetic generator, dry run of rule 14, consequences and power table (synthetic data only)."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from horizon.v1 import stream as stream_mod
from horizon.v1 import synthetic as syn

TEST_SEED = 424242  # Never DRY_RUN_SEED or POWER_SEED
SMALL_DRAWS = 40
SMALL_CIRCULAR = 40


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def one_set() -> syn.CoinSet:
    return syn.draw_set(np.random.default_rng([TEST_SEED, 0]))


@pytest.fixture(scope="module")
def pair(one_set: syn.CoinSet) -> syn.StatePair:
    return syn.build_states(syn.rv_dicts(one_set))


def _small(
    scenario: syn.Scenario, r: int, *, trials: tuple[str, ...] = ("M", "F"), k: int = 5, j: int = 1
) -> syn.ReplicateResult:
    return syn.run_replicate(
        scenario, TEST_SEED, j, k, r, trials=trials, draws=SMALL_DRAWS, circular_draws=SMALL_CIRCULAR
    )


# ---------------------------------------------------------------------------
# The generator
# ---------------------------------------------------------------------------


def test_constants_of_the_text() -> None:
    assert syn.DRY_RUN_SEED == 20261204
    assert syn.POWER_SEED == 20261205
    assert syn.DRAWS == 1_000
    assert syn.CIRCULAR_DRAWS == 1_000
    assert syn.EXPECTED_N == 1521
    assert syn.N_DAYS == 2373
    assert syn.LEVEL_GATE_MAX == 125
    assert syn.PLANTED_GATE_MIN == 140
    assert syn.daily_mean_for_sharpe(1.0) == pytest.approx(1.0 / math.sqrt(365) * syn.basket_sd(0.85))
    assert syn.SMOKE_MAX_REPLICATES == 20


def _basket_variance_written_out(rho: float) -> float:
    """Var(B) from the closed form of the docstring, written out independently of the module's constants."""
    v = 0.40**2 + 0.28**2 + 0.42**2
    m = math.log(0.03**2)
    n = 10
    share = 0.7
    return (n * math.exp(m + v / 2) + n * (n - 1) * share * math.exp(m + v * (1 + rho) / 4)) / n**2


def test_basket_sd_closed_form() -> None:
    ratio = _basket_variance_written_out(0.85) / 0.0009
    assert ratio == pytest.approx(0.886, abs=1e-3)
    assert syn.basket_sd(0.85) == pytest.approx(0.03 * math.sqrt(ratio), rel=1e-4)
    assert syn.basket_sd(0.85) == pytest.approx(0.02824, abs=1e-5)
    for rho in (0.30, 0.60, 0.85):
        assert syn.basket_sd(rho) ** 2 == pytest.approx(_basket_variance_written_out(rho), rel=1e-12)
    # The old reading (0.03 as a standard deviation) understated it.
    assert syn.basket_sd(0.85) > 0.03 * math.sqrt(0.7 + 0.03)


@pytest.mark.parametrize("rho", [0.85, 0.30])
def test_basket_sd_matches_the_generator(rho: float) -> None:
    total = 0.0
    count = 0
    for seed in range(1, 61):
        cs = syn.draw_set(np.random.default_rng(seed), rho, n_days=3000, first_index=None)
        basket = cs.ret.mean(axis=0)
        total += float(np.sum(basket**2))
        count += basket.size
    assert total / count == pytest.approx(syn.basket_sd(rho) ** 2, rel=0.03)


def test_drift_of_sharpe_half_uses_the_unconditional_basket_sd() -> None:
    assert syn.daily_mean_for_sharpe(0.5) == pytest.approx(0.5 / math.sqrt(365) * syn.basket_sd(0.85), rel=1e-12)
    assert syn.daily_mean_for_sharpe(0.5, 0.30) == pytest.approx(0.5 / math.sqrt(365) * syn.basket_sd(0.30), rel=1e-12)
    assert syn.daily_mean_for_sharpe(0.5, 0.30) < syn.daily_mean_for_sharpe(0.5, 0.85)
    assert syn.daily_mean_for_sharpe(-0.5) == -syn.daily_mean_for_sharpe(0.5)


def test_same_seed_same_arrays_and_other_seed_differs() -> None:
    a = syn.draw_set(np.random.default_rng([TEST_SEED, 1]))
    b = syn.draw_set(np.random.default_rng([TEST_SEED, 1]))
    c = syn.draw_set(np.random.default_rng([TEST_SEED, 2]))
    for name in ("log_var", "rv", "ret"):
        assert np.array_equal(getattr(a, name), getattr(b, name), equal_nan=True)
        assert not np.array_equal(getattr(a, name), getattr(c, name), equal_nan=True)


def test_second_set_is_drawn_after_the_first_from_the_same_generator() -> None:
    rng = np.random.default_rng([TEST_SEED, 3])
    first = syn.draw_set(rng)
    second = syn.draw_set(rng)
    assert not np.array_equal(first.rv, second.rv, equal_nan=True)
    rng2 = np.random.default_rng([TEST_SEED, 3])
    assert np.array_equal(syn.draw_set(rng2).rv, first.rv, equal_nan=True)
    assert np.array_equal(syn.draw_set(rng2).rv, second.rv, equal_nan=True)


def test_listing_dates_are_respected(one_set: syn.CoinSet) -> None:
    dicts = syn.rv_dicts(one_set)
    for i, coin in enumerate(syn.SIGNAL_COINS):
        first = syn.LISTING_DAYS[coin]
        assert min(dicts[coin]) == first
        assert max(dicts[coin]) == syn.END_DAY
        assert np.all(np.isnan(one_set.rv[i, : first - syn.START_DAY]))
        assert np.all(np.isfinite(one_set.rv[i, first - syn.START_DAY :]))
        assert len(dicts[coin]) == syn.END_DAY - first + 1
    assert syn.LISTING_DAYS["AVAXUSDT"] == syn._day(2020, 9, 24)
    assert syn.LISTING_DAYS["XRPUSDT"] == syn._day(2020, 1, 7)


def test_judge_first_and_n_are_asserted(pair: syn.StatePair) -> None:
    assert pair.first == syn._day(2022, 5, 1)
    assert len(pair.states_m) == len(pair.states_f) == 1521
    assert set(np.unique(pair.states_m)) <= {0, 1}
    assert set(np.unique(pair.states_f)) <= {0, 1}


def test_build_states_raises_when_judge_first_differs() -> None:
    dicts = syn.rv_dicts(syn.draw_set(np.random.default_rng([TEST_SEED, 4])))
    shifted = dict(dicts)
    shifted["AVAXUSDT"] = {d: v for d, v in dicts["AVAXUSDT"].items() if d >= syn._day(2020, 11, 1)}
    with pytest.raises(RuntimeError, match="JUDGE_FIRST"):
        syn.build_states(shifted)


def test_cross_coin_correlation_of_log_variance_is_rho() -> None:
    cs = syn.draw_set(np.random.default_rng([TEST_SEED, 5]), 0.85, n_days=20_000, first_index=None)
    corr = np.corrcoef(cs.log_var)
    off_diagonal = corr[~np.eye(corr.shape[0], dtype=bool)]
    assert abs(float(off_diagonal.mean()) - 0.85) < 0.03


def test_persistence_of_top_fifth_days_on_one_long_series() -> None:
    cs = syn.draw_set(np.random.default_rng([TEST_SEED, 6]), n_coins=1, n_days=20_000, first_index=None)
    rv = cs.rv[0]
    windows = np.lib.stride_tricks.sliding_window_view(rv, 365)[:-1]
    rank = (windows < rv[365:, None]).mean(axis=1)
    top = rank >= 0.8
    follows_top = float(top[1:][top[:-1]].mean())
    follows_other = float(top[1:][~top[:-1]].mean())
    assert 0.36 <= follows_top <= 0.46
    assert 0.12 <= follows_other <= 0.20


def test_draw_set_rejects_bad_arguments() -> None:
    with pytest.raises(ValueError):
        syn.draw_set(np.random.default_rng(1), 1.5)
    with pytest.raises(ValueError):
        syn.draw_set(np.random.default_rng(1), n_coins=3)


# ---------------------------------------------------------------------------
# Scenarios, drift and the planted effect
# ---------------------------------------------------------------------------


def test_scenario_validation() -> None:
    with pytest.raises(ValueError):
        syn.Scenario("elsewhere")
    with pytest.raises(ValueError):
        syn.Scenario(syn.STATE_OWN, drift="sideways")
    with pytest.raises(ValueError):
        syn.Scenario(syn.STATE_OWN, planted_on="X")
    with pytest.raises(ValueError):
        syn.Scenario(syn.STATE_INDEPENDENT, planted_on="M", planted_effect=0.004)


def test_constant_and_regime_drift(one_set: syn.CoinSet, pair: syn.StatePair) -> None:
    rng = np.random.default_rng(1)
    n = len(pair.states_m)
    constant = syn.drift_series(syn.Scenario(syn.STATE_OWN, sharpe=0.5), one_set, pair.first, n, rng)
    assert np.allclose(constant, syn.daily_mean_for_sharpe(0.5))
    regimes = syn.drift_series(
        syn.Scenario(syn.STATE_INDEPENDENT, drift=syn.DRIFT_REGIMES, sharpe=1.0), one_set, pair.first, n, rng
    )
    assert set(np.unique(np.abs(regimes))) == {syn.daily_mean_for_sharpe(1.0)}
    assert set(np.sign(regimes)) == {-1.0, 1.0}


def test_regime_lengths_average_about_120_days() -> None:
    cs = syn.draw_set(np.random.default_rng(2), n_coins=10, n_days=60, first_index=None)
    lengths: list[int] = []
    for seed in range(200):
        scn = syn.Scenario(syn.STATE_INDEPENDENT, drift=syn.DRIFT_REGIMES, sharpe=1.0)
        d = syn.drift_series(scn, cs, syn.START_DAY, 6_000, np.random.default_rng(seed))
        change = np.flatnonzero(np.diff(np.sign(d)) != 0)
        lengths.extend(np.diff(np.concatenate(([-1], change))).tolist()[1:])
    assert 105 <= float(np.mean(lengths)) <= 135


def _regime_series_over_200_seeds() -> list[np.ndarray]:
    cs = syn.draw_set(np.random.default_rng(2), n_coins=10, n_days=60, first_index=None)
    scn = syn.Scenario(syn.STATE_INDEPENDENT, drift=syn.DRIFT_REGIMES, sharpe=1.0)
    return [syn.drift_series(scn, cs, syn.START_DAY, 6_000, np.random.default_rng(seed)) for seed in range(200)]


def test_regime_lengths_are_geometric_not_fixed() -> None:
    lengths: list[int] = []
    for d in _regime_series_over_200_seeds():
        change = np.flatnonzero(np.diff(np.sign(d)) != 0)
        lengths.extend(np.diff(np.concatenate(([-1], change))).tolist()[1:])
    # A geometric law with flip chance 1/120 has a standard deviation of 119.5, a fixed length has 0.
    assert 95.0 <= float(np.std(lengths, ddof=1)) <= 140.0


def test_regime_first_sign_is_drawn() -> None:
    first_positive = [float(d[0]) > 0.0 for d in _regime_series_over_200_seeds()]
    share = sum(first_positive) / len(first_positive)
    assert 0.38 <= share <= 0.62


def test_proportional_drifts_have_the_average_of_sharpe_half(one_set: syn.CoinSet, pair: syn.StatePair) -> None:
    rng = np.random.default_rng(1)
    n = len(pair.states_m)
    for rho in (0.85, 0.60, 0.30):
        for kind in (syn.DRIFT_VOLATILITY, syn.DRIFT_VARIANCE):
            scn = syn.Scenario(syn.STATE_OWN, drift=kind, sharpe=0.5, rho=rho)
            d = syn.drift_series(scn, one_set, pair.first, n, rng)
            assert float(d.mean()) == pytest.approx(syn.daily_mean_for_sharpe(0.5, rho), rel=1e-12)
            assert float(d.std()) > 0.0
        constant = syn.drift_series(syn.Scenario(syn.STATE_OWN, sharpe=0.5, rho=rho), one_set, pair.first, n, rng)
        assert np.allclose(constant, syn.daily_mean_for_sharpe(0.5, rho))
        regimes = syn.drift_series(
            syn.Scenario(syn.STATE_INDEPENDENT, drift=syn.DRIFT_REGIMES, sharpe=1.0, rho=rho),
            one_set,
            pair.first,
            n,
            rng,
        )
        assert set(np.unique(np.abs(regimes))) == {syn.daily_mean_for_sharpe(1.0, rho)}
    i0 = pair.first - syn.START_DAY
    vol = np.exp(one_set.log_var[:, i0 : i0 + n] / 2).mean(axis=0)
    d = syn.drift_series(
        syn.Scenario(syn.STATE_OWN, drift=syn.DRIFT_VOLATILITY, sharpe=0.5), one_set, pair.first, n, rng
    )
    assert float(np.corrcoef(vol, d)[0, 1]) == pytest.approx(1.0)


def test_planted_effect_touches_only_the_named_trials_high_days(pair: syn.StatePair) -> None:
    rng = np.random.default_rng(3)
    basket = rng.normal(0.0, 0.02, len(pair.states_m))
    m_high = pair.states_m == 1
    f_high = pair.states_f == 1
    assert m_high.any() and f_high.any() and (f_high & ~m_high).any() and (m_high & ~f_high).any()

    planted_m = syn.plant(basket, pair.states_m, 0.004)
    assert planted_m[m_high].mean() == pytest.approx(basket[m_high].mean() - 0.004)
    assert np.array_equal(planted_m[~m_high], basket[~m_high])
    assert np.array_equal(planted_m[f_high & ~m_high], basket[f_high & ~m_high])

    planted_f = syn.plant(basket, pair.states_f, 0.004)
    assert planted_f[f_high].mean() == pytest.approx(basket[f_high].mean() - 0.004)
    assert np.array_equal(planted_f[~f_high], basket[~f_high])
    assert np.array_equal(planted_f[m_high & ~f_high], basket[m_high & ~f_high])


# ---------------------------------------------------------------------------
# One replicate
# ---------------------------------------------------------------------------


def test_replicate_fields_and_no_cost_statistic() -> None:
    scn = syn.Scenario(syn.STATE_OWN, sharpe=0.5)
    res = _small(scn, 0)
    assert res.m is not None and res.f is not None and res.both_high_days is not None
    for read in (res.m, res.f):
        assert 0.0 < read.p <= 1.0 and 0.0 < read.circular_p <= 1.0
        assert read.k >= 1 and 0 < read.high_days < syn.EXPECTED_N
        assert read.changes >= 2 * read.k - 2
        if read.passes_circular:
            assert read.passes
    assert 0 <= res.both_high_days <= min(res.m.high_days, res.f.high_days)
    # Same replicate again: identical.
    assert _small(scn, 0) == res
    # Both trials in a replicate with a different part index or run differ.
    assert _small(scn, 0, k=6) != res
    assert _small(scn, 0, j=2) != res


def test_trial_read_passes_no_cost_to_all_three_statistics(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: dict[str, list[object]] = {"filtered_stream": [], "null_sharpes": [], "circular_shift_p": []}

    def spy(name: str) -> Callable[..., object]:
        real = getattr(syn, name)

        def wrapper(*args: object, **kwargs: object) -> object:
            recorded[name].append(kwargs["cost"])
            return real(*args, **kwargs)

        return wrapper

    for name in recorded:
        monkeypatch.setattr(syn, name, spy(name))

    _small(syn.Scenario(syn.STATE_OWN, sharpe=0.5), 0)
    assert len(recorded["filtered_stream"]) == 2
    assert len(recorded["null_sharpes"]) == 2
    assert len(recorded["circular_shift_p"]) == 2
    for name, costs in recorded.items():
        for cost in costs:
            assert cost == 0.0, name
            assert cost is syn.NO_COST, name


def test_pass_needs_p_k_and_share() -> None:
    read = syn._read_trial(
        "M", np.zeros(1521) + 1e-3 * np.sin(np.arange(1521)), np.zeros(1521, dtype=np.int64), 1, 1, 1, 0, 20, 20
    )
    assert read.k == 0 and not read.passes and not read.passes_circular


def test_replicate_is_identical_with_one_and_two_workers_and_in_reverse_order() -> None:
    part = dataclasses.replace(syn.PARTS[4], replicates=3)
    inline = syn.run_part(part, TEST_SEED, 1, 1, draws=SMALL_DRAWS, circular_draws=SMALL_CIRCULAR)
    pooled = syn.run_part(part, TEST_SEED, 1, 2, draws=SMALL_DRAWS, circular_draws=SMALL_CIRCULAR)
    assert inline == pooled
    reverse = {
        r: syn.run_replicate(part.scenario, TEST_SEED, 1, part.k, r, draws=SMALL_DRAWS, circular_draws=SMALL_CIRCULAR)
        for r in reversed(range(3))
    }
    assert [reverse[r] for r in range(3)] == inline


def test_trial_m_does_not_depend_on_trial_f(monkeypatch: pytest.MonkeyPatch) -> None:
    scn = syn.Scenario(syn.STATE_OWN, sharpe=0.5)
    full = _small(scn, 1)
    only_m = _small(scn, 1, trials=("M",))
    assert only_m.m == full.m and only_m.f is None and only_m.both_high_days is None

    real = syn._read_trial

    def stub(trial: str, *args: object) -> syn.TrialRead:
        if trial == "F":
            return syn.TrialRead(1.0, 1.0, 0, 0, 0, False, False)
        return real(trial, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(syn, "_read_trial", stub)
    stubbed = _small(scn, 1)
    assert stubbed.m == full.m
    assert stubbed.f != full.f


def test_independent_state_is_a_second_set_and_own_state_is_the_stream_set(monkeypatch: pytest.MonkeyPatch) -> None:
    real_draw_set = syn.draw_set
    real_build_states = syn.build_states
    drawn: list[syn.CoinSet] = []
    received: list[dict[str, dict[int, float]]] = []

    def draw_spy(*args: object, **kwargs: object) -> syn.CoinSet:
        out = real_draw_set(*args, **kwargs)  # type: ignore[arg-type]
        drawn.append(out)
        return out

    def build_spy(rv_by_coin: dict[str, dict[int, float]]) -> syn.StatePair:
        received.append(rv_by_coin)
        return real_build_states(rv_by_coin)

    monkeypatch.setattr(syn, "draw_set", draw_spy)
    monkeypatch.setattr(syn, "build_states", build_spy)

    own = syn.Scenario(syn.STATE_OWN)
    _small(own, 2)
    assert len(drawn) == 1
    assert len(received) == 1
    assert received[0] == syn.rv_dicts(drawn[0])

    drawn.clear()
    received.clear()
    indep = syn.Scenario(syn.STATE_INDEPENDENT)
    _small(indep, 2)
    assert len(drawn) == 2
    assert len(received) == 1
    assert received[0] == syn.rv_dicts(drawn[1])
    assert received[0] != syn.rv_dicts(drawn[0])

    assert _small(own, 2) != _small(indep, 2)


def test_planted_part_raises_the_planted_trials_pass_rate() -> None:
    planted = syn.Scenario(syn.STATE_OWN, planted_on="M", planted_effect=0.004)
    plain = syn.Scenario(syn.STATE_OWN)
    n_pass = sum(_small(planted, r).m.passes for r in range(4))  # type: ignore[union-attr]
    n_plain = sum(_small(plain, r).m.passes for r in range(4))  # type: ignore[union-attr]
    assert n_pass > n_plain


def test_cost_keyword_defaults_unchanged() -> None:
    b = np.array([0.01, -0.02, 0.03, 0.01])
    s = np.array([0, 1, 1, 0])
    assert np.allclose(
        stream_mod.filtered_stream(b, s), np.array([0.01, 0.0 - stream_mod.COST, 0.0, 0.01 - stream_mod.COST])
    )
    assert np.allclose(stream_mod.filtered_stream(b, s, cost=0.0), np.array([0.01, 0.0, 0.0, 0.01]))


# ---------------------------------------------------------------------------
# Parts, summaries and seeds
# ---------------------------------------------------------------------------


def test_parts_table_matches_rule_14() -> None:
    table = {p.key: (p.k, p.replicates) for p in syn.PARTS}
    assert table == {
        "a": (1, 1000),
        "b": (2, 1000),
        "c_m": (3, 200),
        "c_f": (4, 200),
        "d0": (5, 1000),
        "d05": (6, 1000),
        "d10": (7, 1000),
    }
    by = {p.key: p.scenario for p in syn.PARTS}
    assert by["a"].state_source == syn.STATE_INDEPENDENT and by["a"].sharpe == 0.5 and by["a"].planted_on is None
    assert by["b"].drift == syn.DRIFT_REGIMES and by["b"].state_source == syn.STATE_INDEPENDENT
    assert by["c_m"].planted_on == "M" and by["c_m"].planted_effect == 0.004 and by["c_m"].sharpe == 0.0
    assert by["c_f"].planted_on == "F" and by["c_f"].planted_effect == 0.004
    assert [by[k].sharpe for k in ("d0", "d05", "d10")] == [0.0, 0.5, 1.0]
    assert all(by[k].state_source == syn.STATE_OWN for k in ("d0", "d05", "d10"))


def test_power_rows_cover_the_power_block() -> None:
    parts = syn.power_parts()
    assert len(parts) == 14 * 3
    assert len({p.k for p, _ in parts}) == len(parts)
    assert {p.scenario.rho for p, _ in parts} == {0.85, 0.60, 0.30}
    assert all(p.replicates == 1000 for p, _ in parts)


def _read(passes: bool, circ: bool, k: int = 30) -> syn.TrialRead:
    return syn.TrialRead(0.05, 0.05, k, 300, 60, passes, circ)


def test_summarise_counts() -> None:
    results = [
        syn.ReplicateResult(_read(True, True), _read(False, False), 10),
        syn.ReplicateResult(_read(True, False), _read(True, True), 20),
        syn.ReplicateResult(_read(False, False), _read(False, False), 30),
    ]
    s = syn.summarise(results)
    assert s["replicates"] == 3
    assert s["M"]["passes"] == 2 and s["M"]["passes_circular"] == 1
    assert s["F"]["passes"] == 1 and s["F"]["passes_circular"] == 1
    assert s["joint"] == 2 and s["both"] == 1
    assert s["joint_circular"] == 2 and s["both_circular"] == 0
    assert s["both_high_days"]["p50"] == 20.0
    assert s["M"]["k"]["p50"] == 30.0
    assert s["M"]["high_share"]["p50"] == pytest.approx(300 / 1521)
    only_m = syn.summarise([syn.ReplicateResult(_read(True, True), None, None)])
    assert "F" not in only_m and "joint" not in only_m


def test_summarise_under_final_rules_mixes_the_flags_per_trial() -> None:
    results = [
        syn.ReplicateResult(_read(False, True), _read(True, False), 10),
        syn.ReplicateResult(_read(True, False), _read(False, False), 20),
        syn.ReplicateResult(_read(True, False), _read(False, True), 30),
    ]
    mix = syn.summarise(
        results,
        {"M": syn.FinalRule(True, syn.STATE_REGISTERED_CIRCULAR), "F": syn.FinalRule(False, syn.STATE_REGISTERED)},
    )
    assert mix["M"]["passes"] == 1 and mix["M"]["passes_plain"] == 2 and mix["M"]["passes_circular"] == 1
    assert mix["F"]["passes"] == 1 and mix["F"]["passes_plain"] == 1 and mix["F"]["passes_circular"] == 1
    assert (mix["joint"], mix["both"]) == (1, 1)
    plain = syn.summarise(results)
    assert (plain["joint"], plain["both"]) == (3, 0)
    assert (mix["joint_plain"], mix["both_plain"]) == (3, 0)
    assert (mix["joint_circular"], mix["both_circular"]) == (2, 0)
    struck = syn.summarise(
        results,
        {"M": syn.FinalRule(True, syn.STATE_REGISTERED_CIRCULAR), "F": syn.FinalRule(False, syn.STATE_STRUCK)},
    )
    assert struck["F"] is None and struck["M"]["passes"] == 1
    assert struck["joint"] == 1 and struck["both"] is None and "struck" in struck["joint_note"]


def test_first_run_part_counts_takes_each_trials_own_c_part() -> None:
    def part(m: int, f: int) -> dict[str, dict[str, int]]:
        return {"M": {"passes": m}, "F": {"passes": f}}

    summaries = {
        "a": part(10, 11),
        "b": part(20, 21),
        "c_m": part(30, 99),  # trial F's count in part c_m must not be read
        "c_f": part(98, 41),  # trial M's count in part c_f must not be read
    }
    counts = syn.first_run_part_counts(summaries)
    assert counts["M"] == syn.PartCounts(10, 20, 30)
    assert counts["F"] == syn.PartCounts(11, 21, 41)


def _states(n: int, spells_count: int, high_days: int) -> np.ndarray:
    """0/1 states of length n with `spells_count` HIGH spells (one NORMAL day apart) and `high_days` HIGH days."""
    states = np.zeros(n, dtype=np.int64)
    base, extra = divmod(high_days, spells_count)
    pos = 0
    for i in range(spells_count):
        length = base + (extra if i == 0 else 0)
        states[pos : pos + length] = 1
        pos += length + 1
    assert int(states.sum()) == high_days
    return states


@pytest.fixture
def read_with(monkeypatch: pytest.MonkeyPatch):
    """`_read_trial` with the null functions stubbed to chosen p and circular p values."""
    monkeypatch.setattr(syn, "filtered_stream", lambda basket, states, cost: np.zeros(len(basket)))
    monkeypatch.setattr(syn, "sharpe", lambda stream: 0.0)
    monkeypatch.setattr(syn, "null_sharpes", lambda basket, states, rng, draws, cost: np.zeros(1))

    def run(states: np.ndarray, p: float, circular_p: float = 0.01) -> syn.TrialRead:
        monkeypatch.setattr(syn, "p_value", lambda obs, null: p)
        monkeypatch.setattr(syn, "circular_shift_p", lambda basket, states, rng, draws, cost: circular_p)
        return syn._read_trial("M", np.zeros(len(states)), states, 1, 1, 1, 0, 1, 1)

    return run


def test_read_trial_p_boundary(read_with) -> None:
    states = _states(1500, 20, 300)
    assert read_with(states, 0.10).passes is True
    assert read_with(states, 0.1000001).passes is False
    assert read_with(states, 0.0999999).passes is True


def test_read_trial_circular_boundary(read_with) -> None:
    states = _states(1500, 20, 300)
    ok = read_with(states, 0.05, 0.10)
    assert ok.passes and ok.passes_circular
    no = read_with(states, 0.05, 0.1000001)
    assert no.passes and not no.passes_circular
    assert not read_with(states, 0.11, 0.01).passes_circular


def test_read_trial_spell_count_boundary(read_with) -> None:
    assert read_with(_states(1500, 14, 300), 0.01).passes is False
    fifteen = read_with(_states(1500, 15, 300), 0.01)
    assert fifteen.k == 15 and fifteen.passes and fifteen.passes_circular
    assert read_with(_states(1500, 14, 300), 0.01).k == 14


def test_read_trial_high_share_boundary(read_with) -> None:
    assert read_with(_states(1500, 20, 149), 0.01).passes is False
    assert read_with(_states(1500, 20, 150), 0.01).passes is True  # exactly 10%
    assert read_with(_states(1500, 20, 900), 0.01).passes is True  # exactly 60%
    assert read_with(_states(1500, 20, 901), 0.01).passes is False
    assert read_with(_states(1500, 20, 150), 0.01).high_days == 150


# ---------------------------------------------------------------------------
# consequences
# ---------------------------------------------------------------------------

OK = syn.PartCounts(100, 100, 190)


def _c(a: int = 100, b: int = 100, c: int = 190) -> syn.PartCounts:
    return syn.PartCounts(a, b, c)


def test_registered_when_every_gate_is_met() -> None:
    out = syn.consequences({"M": OK, "F": OK})
    assert (out.lock, out.trial_m, out.trial_f) == ("registered", "registered", "registered")


def test_m_level_gate_boundary() -> None:
    assert syn.consequences({"M": _c(a=125), "F": OK}).lock == "registered"
    out = syn.consequences({"M": _c(a=126), "F": OK})
    assert out.lock == "not registered"
    assert out.trial_m == "not registered" and out.trial_f == "not registered"


def test_m_planted_gate_boundary() -> None:
    assert syn.consequences({"M": _c(c=140), "F": OK}).lock == "registered"
    assert syn.consequences({"M": _c(c=139), "F": OK}).lock == "not registered"


def test_f_misses_a_or_c_is_struck_while_m_registers() -> None:
    for f in (_c(a=126), _c(c=139)):
        out = syn.consequences({"M": OK, "F": f})
        assert (out.lock, out.trial_m, out.trial_f) == ("registered", "registered", "struck")


def test_m_failing_while_f_passes_leaves_the_lock_unregistered() -> None:
    out = syn.consequences({"M": _c(a=200), "F": OK})
    assert out.lock == "not registered" and out.trial_f == "not registered"


def test_a_level_count_far_below_the_gate_misses_nothing() -> None:
    low = syn.PartCounts(75, 75, 200)
    assert syn.consequences({"M": low, "F": low}).lock == "registered"
    assert syn.consequences({"M": syn.PartCounts(0, 0, 140), "F": syn.PartCounts(0, 0, 140)}).trial_f == "registered"


def test_b_above_125_needs_a_second_run_for_that_trial_only() -> None:
    one = syn.consequences({"M": _c(b=126), "F": OK})
    assert (one.lock, one.trial_m, one.trial_f) == ("second run needed", "second run needed", "registered")
    f_only = syn.consequences({"M": OK, "F": _c(b=126)})
    assert (f_only.lock, f_only.trial_m, f_only.trial_f) == ("second run needed", "registered", "second run needed")
    both = syn.consequences({"M": _c(b=126), "F": _c(b=300)})
    assert (both.lock, both.trial_m, both.trial_f) == ("second run needed",) * 3
    assert syn.consequences({"M": _c(b=125), "F": OK}).trial_m == "registered"


def test_second_run_outcomes() -> None:
    first = {"M": _c(b=126), "F": OK}
    met = syn.consequences(first, {"M": _c(125, 125, 140)})
    assert (met.lock, met.trial_m, met.trial_f) == (
        "registered",
        "registered with the circular-shift condition",
        "registered",
    )
    for miss in (_c(a=126), _c(b=126), _c(c=139)):
        out = syn.consequences(first, {"M": miss})
        assert (out.lock, out.trial_m, out.trial_f) == ("not registered",) * 3
    first_f = {"M": OK, "F": _c(b=126)}
    assert syn.consequences(first_f, {"F": _c()}).trial_f == "registered with the circular-shift condition"
    for miss in (_c(a=126), _c(b=126), _c(c=139)):
        out = syn.consequences(first_f, {"F": miss})
        assert (out.lock, out.trial_m, out.trial_f) == ("registered", "registered", "struck")


def test_second_run_for_both_trials_and_pending_one() -> None:
    first = {"M": _c(b=126), "F": _c(b=126)}
    pending = syn.consequences(first, {"M": _c()})
    assert (pending.lock, pending.trial_m, pending.trial_f) == (
        "second run needed",
        "registered with the circular-shift condition",
        "second run needed",
    )
    done = syn.consequences(first, {"M": _c(), "F": _c()})
    assert (done.lock, done.trial_m, done.trial_f) == (
        "registered",
        "registered with the circular-shift condition",
        "registered with the circular-shift condition",
    )
    failed_f = syn.consequences(first, {"M": _c(), "F": _c(b=200)})
    assert (failed_f.lock, failed_f.trial_f) == ("registered", "struck")


def test_a_miss_in_the_first_run_leaves_no_second_run() -> None:
    with pytest.raises(ValueError):
        syn.consequences({"M": _c(a=126, b=200), "F": OK}, {"M": _c()})
    with pytest.raises(ValueError):
        syn.consequences({"M": OK, "F": OK}, {"M": _c()})
    with pytest.raises(ValueError):
        syn.consequences({"M": OK}, None)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        syn.consequences({"M": OK, "F": OK}, {"X": _c()})  # type: ignore[dict-item]


def test_a_first_run_miss_in_a_or_c_comes_before_b() -> None:
    out = syn.consequences({"M": OK, "F": _c(a=126, b=200)})
    assert out.trial_f == "struck" and out.lock == "registered"


# ---------------------------------------------------------------------------
# Commands, run in tmp_path with stubbed replicates and two replicates per part
# ---------------------------------------------------------------------------

HEAD = "0123456789abcdef0123456789abcdef01234567"


def _flags_stub(
    out: Path | None = None,
    calls: list[tuple[int, int, int, int, tuple[str, ...]]] | None = None,
    *,
    m: tuple[bool, bool] = (False, False),
    f: tuple[bool, bool] = (False, False),
    seen: list[bool] | None = None,
):
    """A `run_replicate` stub whose reads carry chosen (passes, passes_circular) flags per trial."""

    def stub(scenario: syn.Scenario, seed_base: int, j: int, k: int, r: int, **kwargs: object) -> syn.ReplicateResult:
        trials = tuple(kwargs.get("trials", ("M", "F")))  # type: ignore[arg-type]
        if calls is not None:
            calls.append((seed_base, j, k, r, trials))
        if seen is not None and out is not None:
            seen.append((out / syn.ATTEMPTS_FILE).exists())
        return syn.ReplicateResult(
            _read(*m) if "M" in trials else None,
            _read(*f) if "F" in trials else None,
            5 if len(trials) == 2 else None,
        )

    return stub


@pytest.fixture
def attested(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HORIZON_GIT_HEAD", HEAD)
    monkeypatch.setenv("HORIZON_TREE_CLEAN", "1")


@pytest.fixture
def tiny_parts(monkeypatch: pytest.MonkeyPatch, attested: None) -> None:
    monkeypatch.setattr(syn, "PARTS", tuple(dataclasses.replace(p, replicates=2) for p in syn.PARTS))


def _attempts(out: Path) -> list[dict[str, object]]:
    path = out / syn.ATTEMPTS_FILE
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _write_first_run(out: Path, m: syn.PartCounts, f: syn.PartCounts, *, hashes: dict[str, str] | None = None) -> None:
    outcome = syn.consequences({"M": m, "F": f})
    payload = {
        "first_run_counts": {"M": dataclasses.asdict(m), "F": dataclasses.asdict(f)},
        "consequences": dataclasses.asdict(outcome),
        "package_sha256": syn.package_hashes() if hashes is None else hashes,
        "numpy": np.__version__,
        "pandas": pd.__version__,
    }
    (out / syn.RESULT_FILE).write_text(json.dumps(payload))


def _write_second_run(out: Path, trial: str, counts: syn.PartCounts) -> None:
    (out / f"second_run_{trial}.json").write_text(json.dumps({"counts": dataclasses.asdict(counts)}))


def test_dry_run_writes_the_attempt_before_the_first_replicate(
    tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool] = []
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(tmp_path, seen=seen))
    payload = syn.dry_run(tmp_path, 1)
    assert seen and all(seen)
    assert len(seen) == 14
    attempts = _attempts(tmp_path)
    assert len(attempts) == 1
    attempt = attempts[0]
    assert attempt["command"] == "dry-run" and attempt["commit"] == HEAD
    assert attempt["tree"] == "attested by environment"
    assert attempt["package_sha256"] == syn.package_hashes()
    assert set(attempt["package_sha256"]) >= {  # type: ignore[arg-type]
        "state.py",
        "null.py",
        "stream.py",
        "judge.py",
        "data.py",
        "synthetic.py",
    }
    assert "time" in attempt
    result = json.loads((tmp_path / syn.RESULT_FILE).read_text())
    assert set(result["parts"]) == {p.key for p in syn.PARTS}
    assert result["package_sha256"] == syn.package_hashes() and result["tree"] == "attested by environment"
    assert result["numpy"] == np.__version__
    assert result["seed"] == syn.DRY_RUN_SEED and result["run"] == 1
    assert result["consequences"]["lock"] == "not registered"
    assert payload["parts"]["a"]["M"]["passes"] == 0


def test_dry_run_writes_one_line_per_replicate(
    tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(m=(True, False), f=(False, True)))
    syn.dry_run(tmp_path, 1)
    lines = (tmp_path / syn.DRY_RUN_REPLICATES_FILE).read_text().splitlines()
    assert len(lines) == 14
    records = [json.loads(line) for line in lines]
    assert [(x["part"], x["r"]) for x in records[:3]] == [("a", 0), ("a", 1), ("b", 0)]
    assert {x["part"] for x in records} == {p.key for p in syn.PARTS}
    first = records[0]
    assert set(first) == {"part", "r", "m", "f", "both_high_days"}
    assert set(first["m"]) == {"p", "circular_p", "k", "high_days", "changes", "passes", "passes_circular"}
    assert first["m"]["passes"] is True and first["m"]["passes_circular"] is False
    assert first["f"]["passes"] is False and first["f"]["passes_circular"] is True
    result = json.loads((tmp_path / syn.RESULT_FILE).read_text())
    text = (tmp_path / syn.DRY_RUN_REPLICATES_FILE).read_bytes()
    assert result["replicates_sha256"] == hashlib.sha256(text).hexdigest()
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


@pytest.mark.parametrize("existing", [syn.RESULT_FILE, syn.DRY_RUN_REPLICATES_FILE])
def test_dry_run_refuses_when_either_file_exists(
    tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch, existing: str
) -> None:
    (tmp_path / existing).write_text("{}")
    called: list[tuple[int, int, int, int, tuple[str, ...]]] = []
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(calls=called))
    with pytest.raises(SystemExit):
        syn.dry_run(tmp_path, 1)
    assert not called
    assert not (tmp_path / syn.ATTEMPTS_FILE).exists()
    assert (tmp_path / existing).read_text() == "{}"


def test_dry_run_calls_run_replicate_with_the_registered_seed_and_part_indexes(
    tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[int, int, int, int, tuple[str, ...]]] = []
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(calls=calls))
    syn.dry_run(tmp_path, 1)
    assert {c[0] for c in calls} == {syn.DRY_RUN_SEED}
    assert {c[1] for c in calls} == {1}
    assert [(c[2], c[3]) for c in calls] == [(k, r) for k in range(1, 8) for r in range(2)]
    assert {c[4] for c in calls} == {("M", "F")}


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"HORIZON_GIT_HEAD": HEAD},
        {"HORIZON_TREE_CLEAN": "1"},
        {"HORIZON_GIT_HEAD": HEAD, "HORIZON_TREE_CLEAN": "0"},
        {"HORIZON_GIT_HEAD": "deadbeef", "HORIZON_TREE_CLEAN": "1"},
        {"HORIZON_GIT_HEAD": HEAD.upper(), "HORIZON_TREE_CLEAN": "1"},
    ],
)
def test_registered_commands_refuse_without_the_attestation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    monkeypatch.delenv("HORIZON_GIT_HEAD", raising=False)
    monkeypatch.delenv("HORIZON_TREE_CLEAN", raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(syn, "POWER_REPLICATES", 1)
    called: list[tuple[int, int, int, int, tuple[str, ...]]] = []
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(calls=called))
    # Trial F's second run is pending here, trial M and F are final in the power folder: each command is refused for
    # the attestation alone, and `power` would otherwise run to the end.
    pending = tmp_path / "pending"
    final = tmp_path / "final"
    pending.mkdir()
    final.mkdir()
    _write_first_run(pending, OK, _c(b=126))
    _write_first_run(final, OK, OK)
    before = {d: sorted(p.name for p in d.iterdir()) for d in (pending, final)}
    for command in (
        lambda: syn.dry_run(tmp_path / "new", 1),
        lambda: syn.second_run(pending, "F", 1),
        lambda: syn.power(final, 1),
    ):
        with pytest.raises(SystemExit, match="HORIZON_"):
            command()
    assert not called
    assert {d: sorted(p.name for p in d.iterdir()) for d in (pending, final)} == before
    assert not (tmp_path / "new").exists()


def test_power_runs_once_the_attestation_is_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HORIZON_GIT_HEAD", raising=False)
    monkeypatch.delenv("HORIZON_TREE_CLEAN", raising=False)
    monkeypatch.setattr(syn, "POWER_REPLICATES", 1)
    called: list[tuple[int, int, int, int, tuple[str, ...]]] = []
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(calls=called))
    _write_first_run(tmp_path, OK, OK)  # both trials have a final rule: nothing else can stop `power`
    with pytest.raises(SystemExit, match="HORIZON_GIT_HEAD"):
        syn.power(tmp_path, 1)
    assert not called and not (tmp_path / syn.POWER_FILE).exists()
    monkeypatch.setenv("HORIZON_GIT_HEAD", HEAD)
    with pytest.raises(SystemExit, match="HORIZON_TREE_CLEAN"):
        syn.power(tmp_path, 1)
    monkeypatch.setenv("HORIZON_TREE_CLEAN", "1")
    syn.power(tmp_path, 1)
    assert len(called) == 42 and (tmp_path / syn.POWER_FILE).exists()


def test_second_run_refuses_without_second_run_needed(
    tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(syn, "run_replicate", _flags_stub())
    with pytest.raises(SystemExit):  # no first run at all
        syn.second_run(tmp_path, "M", 1)
    _write_first_run(tmp_path, OK, OK)
    with pytest.raises(SystemExit):
        syn.second_run(tmp_path, "M", 1)
    with pytest.raises(SystemExit):
        syn.second_run(tmp_path, "F", 1)
    with pytest.raises(SystemExit):
        syn.second_run(tmp_path, "X", 1)
    assert not _attempts(tmp_path)


def test_second_run_counts_the_circular_flag_with_j_two_and_the_trial_alone(
    tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(syn, "PLANTED_GATE_MIN", 2)  # 2 replicates per part in this test
    _write_first_run(tmp_path, _c(b=126), OK)
    calls: list[tuple[int, int, int, int, tuple[str, ...]]] = []
    # The plain flag is False and the circular flag True: only the circular count meets the gate.
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(tmp_path, calls, m=(False, True), f=(True, False)))
    payload = syn.second_run(tmp_path, "M", 1)
    assert [(c[2], c[3]) for c in calls] == [(1, 0), (1, 1), (2, 0), (2, 1), (3, 0), (3, 1)]
    assert {c[0] for c in calls} == {syn.DRY_RUN_SEED} and {c[1] for c in calls} == {2}
    assert {c[4] for c in calls} == {("M",)}
    assert payload["run"] == 2 and payload["counts"] == {"a": 2, "b": 2, "c": 2}
    assert payload["consequences"]["trial_m"] == "registered with the circular-shift condition"
    assert payload["consequences"]["lock"] == "registered"
    assert (tmp_path / "second_run_M.json").exists()
    attempts = _attempts(tmp_path)
    assert [a["command"] for a in attempts] == ["second-run M"]
    assert attempts[0]["package_sha256"] == syn.package_hashes()
    with pytest.raises(SystemExit):  # there is no third run
        syn.second_run(tmp_path, "M", 1)


def test_second_run_for_trial_f_uses_part_c_f(
    tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_first_run(tmp_path, OK, _c(b=126))
    calls: list[tuple[int, int, int, int, tuple[str, ...]]] = []
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(calls=calls))
    payload = syn.second_run(tmp_path, "F", 1)
    assert sorted({c[2] for c in calls}) == [1, 2, 4]
    assert {c[4] for c in calls} == {("F",)}
    assert payload["trial"] == "F" and (tmp_path / "second_run_F.json").exists()


def test_second_run_merges_the_other_trials_file(
    tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(syn, "PLANTED_GATE_MIN", 2)
    _write_first_run(tmp_path, _c(b=126), _c(b=126))
    _write_second_run(tmp_path, "F", _c())
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(m=(False, True)))
    payload = syn.second_run(tmp_path, "M", 1)
    out = payload["consequences"]
    assert (out["lock"], out["trial_m"], out["trial_f"]) == (
        "registered",
        "registered with the circular-shift condition",
        "registered with the circular-shift condition",
    )


def test_second_run_while_trial_f_is_struck(tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(syn, "PLANTED_GATE_MIN", 2)
    _write_first_run(tmp_path, _c(b=126), _c(a=126))  # F misses (a): struck, M needs its second run
    first = json.loads((tmp_path / syn.RESULT_FILE).read_text())["consequences"]
    assert (first["lock"], first["trial_m"], first["trial_f"]) == ("second run needed", "second run needed", "struck")
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(m=(False, True)))
    out = syn.second_run(tmp_path, "M", 1)["consequences"]
    assert (out["lock"], out["trial_m"], out["trial_f"]) == (
        "registered",
        "registered with the circular-shift condition",
        "struck",
    )
    with pytest.raises(SystemExit):  # F is struck: it has no second run
        syn.second_run(tmp_path, "F", 1)


def test_second_run_stores_and_prints_the_circular_count_as_passes(
    tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(syn, "PLANTED_GATE_MIN", 2)
    _write_first_run(tmp_path, _c(b=126), OK)
    # Plain flag True for 2 of 2 replicates would read 2, the circular flag True for none reads 0: they differ.
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(m=(True, False)))
    payload = syn.second_run(tmp_path, "M", 1)
    for key in ("a", "b", "c_m"):
        stored = payload["parts"][key]["M"]
        assert stored["passes"] == stored["passes_circular"] == 0
        assert stored["passes_plain"] == 2
    assert payload["counts"] == {"a": 0, "b": 0, "c": 0}
    printed = capsys.readouterr().out
    assert "circular-shift condition counted" in printed
    row = next(line for line in printed.splitlines() if line.startswith("a     M"))
    assert row.split()[2:4] == ["0", "0"]  # the printed passes column is the circular count, not the plain 2
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(f=(False, True)))
    other = tmp_path / "f"
    other.mkdir()
    _write_first_run(other, OK, _c(b=126))
    stored_f = syn.second_run(other, "F", 1)["parts"]["c_f"]["F"]
    assert stored_f["passes"] == stored_f["passes_circular"] == 2 and stored_f["passes_plain"] == 0


def test_second_run_is_refused_once_the_lock_cannot_register(
    tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Two replicates per part never reach the planted gate of 140: M's second run misses its gate.
    _write_first_run(tmp_path, _c(b=126), _c(b=126))
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(m=(False, True)))
    missed = syn.second_run(tmp_path, "M", 1)["consequences"]
    assert missed["lock"] == "not registered"
    called: list[tuple[int, int, int, int, tuple[str, ...]]] = []
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(calls=called, f=(False, True)))
    attempts_before = _attempts(tmp_path)
    with pytest.raises(SystemExit, match="not registered"):
        syn.second_run(tmp_path, "F", 1)
    assert not called and _attempts(tmp_path) == attempts_before
    assert not (tmp_path / "second_run_F.json").exists()


def test_second_run_of_m_is_allowed_after_f_missed_its_gate(
    tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_first_run(tmp_path, _c(b=126), _c(b=126))
    _write_second_run(tmp_path, "F", _c(c=0))  # F's second run missed the planted gate (the gate is 2 below)
    monkeypatch.setattr(syn, "PLANTED_GATE_MIN", 2)
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(m=(False, True)))
    out = syn.second_run(tmp_path, "M", 1)["consequences"]
    assert (out["lock"], out["trial_m"], out["trial_f"]) == (
        "registered",
        "registered with the circular-shift condition",
        "struck",
    )


def test_second_run_and_power_refuse_after_a_library_version_changed(
    tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[tuple[int, int, int, int, tuple[str, ...]]] = []
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(calls=called))
    for library, current in (("numpy", np.__version__), ("pandas", pd.__version__)):
        _write_first_run(tmp_path, OK, _c(b=126))
        stored = json.loads((tmp_path / syn.RESULT_FILE).read_text())
        stored[library] = current + ".changed"
        (tmp_path / syn.RESULT_FILE).write_text(json.dumps(stored))
        with pytest.raises(SystemExit, match=library) as err:
            syn.second_run(tmp_path, "F", 1)
        assert current not in str(err.value)
        _write_second_run(tmp_path, "F", _c())
        with pytest.raises(SystemExit, match=library) as err_power:
            syn.power(tmp_path, 1)
        assert current not in str(err_power.value)
        (tmp_path / "second_run_F.json").unlink()
    assert not called and not _attempts(tmp_path)
    assert not (tmp_path / syn.POWER_FILE).exists() and not (tmp_path / "second_run_F.json").exists()


def test_second_run_and_power_refuse_after_a_package_file_changed(
    tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    changed = dict(syn.package_hashes())
    changed["state.py"] = "0" * 64
    _write_first_run(tmp_path, _c(b=126), OK, hashes=changed)
    called: list[tuple[int, int, int, int, tuple[str, ...]]] = []
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(calls=called))
    with pytest.raises(SystemExit, match=r"state\.py") as err:
        syn.second_run(tmp_path, "M", 1)
    assert "0" * 64 not in str(err.value)
    assert not called and not _attempts(tmp_path) and not (tmp_path / "second_run_M.json").exists()
    _write_second_run(tmp_path, "M", _c())
    with pytest.raises(SystemExit, match=r"state\.py"):
        syn.power(tmp_path, 1)
    assert not called and not _attempts(tmp_path)
    assert not (tmp_path / syn.POWER_FILE).exists()
    removed = {k: v for k, v in syn.package_hashes().items() if k != "null.py"}
    (tmp_path / syn.RESULT_FILE).unlink()
    (tmp_path / "second_run_M.json").unlink()
    _write_first_run(tmp_path, OK, OK, hashes=removed)
    with pytest.raises(SystemExit, match=r"null\.py"):
        syn.power(tmp_path, 1)


def test_smoke_refuses_the_registered_seeds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    ran: list[int] = []
    monkeypatch.setattr(syn, "run_replicate", lambda *a, **k: ran.append(1))
    for seed in (syn.DRY_RUN_SEED, syn.POWER_SEED):
        with pytest.raises(SystemExit):
            syn.smoke(1, 1, seed)
    with pytest.raises(SystemExit):
        syn.main(["smoke", "--replicates", "1", "--base-seed", str(syn.POWER_SEED)])
    with pytest.raises(SystemExit):
        syn.smoke(9, 1, TEST_SEED)
    with pytest.raises(SystemExit):
        syn.smoke(1, 0, TEST_SEED)
    assert not ran and not list(tmp_path.iterdir())


def test_smoke_refuses_more_than_twenty_replicates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    ran: list[int] = []
    monkeypatch.setattr(syn, "run_replicate", lambda *a, **k: ran.append(1))
    with pytest.raises(SystemExit, match="at most 20"):
        syn.smoke(1, 21, TEST_SEED)
    with pytest.raises(SystemExit):
        syn.main(["smoke", "--replicates", "1000", "--base-seed", str(TEST_SEED)])
    assert not ran


def test_smoke_runs_a_real_replicate_and_reports_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HORIZON_GIT_HEAD", raising=False)  # smoke needs no attestation
    monkeypatch.delenv("HORIZON_TREE_CLEAN", raising=False)
    real = syn.run_replicate
    monkeypatch.setattr(
        syn, "run_replicate", lambda *a, **k: real(*a, **{**k, "draws": SMALL_DRAWS, "circular_draws": SMALL_CIRCULAR})
    )
    out = syn.smoke(5, 1, TEST_SEED)
    assert out["seconds_per_replicate"] > 0
    assert "seconds per replicate" in capsys.readouterr().out
    assert not list(tmp_path.iterdir())


# ---------------------------------------------------------------------------
# final_rules and the power table
# ---------------------------------------------------------------------------

PLAIN = syn.FinalRule(False, "registered")
CIRC = syn.FinalRule(True, "registered with the circular-shift condition")
STRUCK = syn.FinalRule(False, "struck")


@pytest.mark.parametrize(
    ("first_m", "first_f", "second", "expected"),
    [
        (OK, OK, {}, {"M": PLAIN, "F": PLAIN}),
        (_c(b=126), OK, {"M": _c()}, {"M": CIRC, "F": PLAIN}),
        (OK, _c(b=126), {"F": _c()}, {"M": PLAIN, "F": CIRC}),
        (_c(b=126), _c(b=300), {"M": _c(), "F": _c()}, {"M": CIRC, "F": CIRC}),
        (OK, _c(a=126), {}, {"M": PLAIN, "F": STRUCK}),
        (_c(b=126), _c(c=100), {"M": _c()}, {"M": CIRC, "F": STRUCK}),
        (OK, _c(b=126), {"F": _c(b=200)}, {"M": PLAIN, "F": STRUCK}),
    ],
)
def test_final_rules_table(
    tmp_path: Path,
    first_m: syn.PartCounts,
    first_f: syn.PartCounts,
    second: dict[str, syn.PartCounts],
    expected: dict[str, syn.FinalRule],
) -> None:
    _write_first_run(tmp_path, first_m, first_f)
    for trial, counts in second.items():
        _write_second_run(tmp_path, trial, counts)
    assert syn.final_rules(tmp_path) == expected


@pytest.mark.parametrize(
    ("first_m", "first_f", "second"),
    [
        (_c(a=126), OK, {}),  # M's gate missed: not registered
        (_c(c=100), _c(c=100), {}),
        (_c(b=126), OK, {}),  # M's second run is still needed
        (OK, _c(b=126), {}),  # F's second run is still needed
        (_c(b=126), _c(b=126), {"M": _c()}),
    ],
)
def test_final_rules_refuses(
    tmp_path: Path, first_m: syn.PartCounts, first_f: syn.PartCounts, second: dict[str, syn.PartCounts]
) -> None:
    _write_first_run(tmp_path, first_m, first_f)
    for trial, counts in second.items():
        _write_second_run(tmp_path, trial, counts)
    with pytest.raises(SystemExit):
        syn.final_rules(tmp_path)


def test_final_rules_refuses_without_the_first_run(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="absent"):
        syn.final_rules(tmp_path)


def test_power_refuses_to_overwrite(tmp_path: Path, attested: None) -> None:
    for name in (syn.POWER_FILE, syn.POWER_REPLICATES_FILE):
        for other in (syn.POWER_FILE, syn.POWER_REPLICATES_FILE):
            (tmp_path / other).unlink(missing_ok=True)
        (tmp_path / name).write_text("{}")
        with pytest.raises(SystemExit, match="exists"):
            syn.power(tmp_path, 1)
        assert (tmp_path / name).read_text() == "{}"


def test_power_refuses_before_the_dry_run_result_exists(
    tmp_path: Path, attested: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[tuple[int, int, int, int, tuple[str, ...]]] = []
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(calls=called))
    with pytest.raises(SystemExit, match="absent"):
        syn.power(tmp_path, 1)
    assert not called and not list(tmp_path.iterdir())


def test_power_refuses_when_the_lock_is_not_registered_or_a_second_run_is_pending(
    tmp_path: Path, attested: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[tuple[int, int, int, int, tuple[str, ...]]] = []
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(calls=called))
    _write_first_run(tmp_path, _c(a=126), OK)
    with pytest.raises(SystemExit, match="not registered"):
        syn.power(tmp_path, 1)
    (tmp_path / syn.RESULT_FILE).unlink()
    _write_first_run(tmp_path, _c(b=126), OK)
    with pytest.raises(SystemExit, match="second run"):
        syn.power(tmp_path, 1)
    assert not called and not _attempts(tmp_path)


def test_power_writes_a_table_from_the_power_seed(
    tmp_path: Path, attested: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(syn, "POWER_REPLICATES", 1)
    calls: list[tuple[int, int, int, int, tuple[str, ...]]] = []
    _write_first_run(tmp_path, OK, OK)
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(calls=calls, m=(True, False), f=(False, False)))
    payload = syn.power(tmp_path, 1)
    assert len(payload["rows"]) == 42
    assert {c[0] for c in calls} == {syn.POWER_SEED} and {c[1] for c in calls} == {1}
    assert sorted(c[2] for c in calls) == list(range(1, 43))
    assert (tmp_path / syn.POWER_FILE).exists()
    assert payload["rows"]["p1"]["joint"] == 1
    assert payload["final_rules"] == {"M": dataclasses.asdict(PLAIN), "F": dataclasses.asdict(PLAIN)}
    assert set(payload["row_definitions"]) >= {"passes", "joint", "both"}
    lines = (tmp_path / syn.POWER_REPLICATES_FILE).read_text().splitlines()
    assert len(lines) == 42 and json.loads(lines[0])["part"] == "p1"
    attempts = _attempts(tmp_path)
    assert [a["command"] for a in attempts] == ["power"]
    assert attempts[0]["package_sha256"] == syn.package_hashes()


def test_power_computes_joint_and_both_under_each_trials_final_rule(
    tmp_path: Path, attested: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(syn, "POWER_REPLICATES", 3)
    _write_first_run(tmp_path, _c(b=126), OK)
    _write_second_run(tmp_path, "M", _c())  # M circular, F plain
    flags = {0: ((False, True), (True, False)), 1: ((True, False), (False, False)), 2: ((True, False), (False, True))}

    def stub(scenario: syn.Scenario, seed_base: int, j: int, k: int, r: int, **kwargs: object) -> syn.ReplicateResult:
        m, f = flags[r]
        return syn.ReplicateResult(_read(*m), _read(*f), 5)

    monkeypatch.setattr(syn, "run_replicate", stub)
    payload = syn.power(tmp_path, 1)
    row = payload["rows"]["p1"]
    assert (row["joint"], row["both"]) == (1, 1)  # under M circular and F plain
    assert (row["joint_plain"], row["both_plain"]) == (3, 0)  # all plain would read 3 and 0
    assert (row["joint_circular"], row["both_circular"]) == (2, 0)  # all circular would read 2 and 0
    assert row["M"]["passes"] == 1 and row["M"]["passes_plain"] == 2
    assert row["F"]["passes"] == 1
    assert payload["final_rules"]["M"]["circular_required"] is True
    assert payload["final_rules"]["F"]["circular_required"] is False


def test_power_leaves_a_struck_trial_f_out(tmp_path: Path, attested: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(syn, "POWER_REPLICATES", 2)
    _write_first_run(tmp_path, OK, _c(c=100))
    calls: list[tuple[int, int, int, int, tuple[str, ...]]] = []
    monkeypatch.setattr(syn, "run_replicate", _flags_stub(calls=calls, m=(True, False), f=(True, True)))
    payload = syn.power(tmp_path, 1)
    assert {c[4] for c in calls} == {("M",)}
    row = payload["rows"]["p1"]
    assert row["F"] is None and row["M"]["passes"] == 2
    assert row["joint"] == 2 and row["both"] is None and "struck" in row["joint_note"]
    assert payload["final_rules"]["F"]["status"] == "struck"
    assert "struck" in syn.format_table(payload["rows"], payload["titles"])


# ---------------------------------------------------------------------------
# Atomic exclusive files
# ---------------------------------------------------------------------------


def test_write_new_publishes_exactly_one_file(tmp_path: Path) -> None:
    syn._write_new(tmp_path / "x.json", {"a": 1})
    assert json.loads((tmp_path / "x.json").read_text()) == {"a": 1}
    assert [p.name for p in tmp_path.iterdir()] == ["x.json"]


def test_write_new_with_an_unserialisable_payload_leaves_nothing(tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        syn._write_new(tmp_path / "x.json", {"a": object()})
    assert not list(tmp_path.iterdir())


def test_write_new_over_an_existing_file_fails_and_leaves_it_unchanged(tmp_path: Path) -> None:
    (tmp_path / "x.json").write_text("original")
    with pytest.raises(FileExistsError):
        syn._write_new(tmp_path / "x.json", {"a": 1})
    assert (tmp_path / "x.json").read_text() == "original"
    assert [p.name for p in tmp_path.iterdir()] == ["x.json"]


def test_publish_ignores_a_stale_temporary_file_of_the_old_name(tmp_path: Path) -> None:
    stale = tmp_path / ".x.json.1.tmp"
    stale.write_text("left by a crash")
    syn._write_new(tmp_path / "x.json", {"a": 1})
    assert json.loads((tmp_path / "x.json").read_text()) == {"a": 1}
    assert stale.read_text() == "left by a crash"
    assert sorted(p.name for p in tmp_path.iterdir()) == [".x.json.1.tmp", "x.json"]


def test_publish_removes_its_temporary_file_when_the_target_exists(tmp_path: Path) -> None:
    (tmp_path / "x.json").write_text("original")
    with pytest.raises(FileExistsError):
        syn._publish(tmp_path / "x.json", "new")
    assert [p.name for p in tmp_path.iterdir()] == ["x.json"]


def _unserialisable(monkeypatch: pytest.MonkeyPatch) -> None:
    real = syn._provenance
    monkeypatch.setattr(syn, "_provenance", lambda head: {**real(head), "bad": object()})


def test_dry_run_with_an_unserialisable_payload_leaves_neither_file(
    tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(syn, "run_replicate", _flags_stub())
    _unserialisable(monkeypatch)
    with pytest.raises(TypeError):
        syn.dry_run(tmp_path, 1)
    assert not (tmp_path / syn.RESULT_FILE).exists()
    assert not (tmp_path / syn.DRY_RUN_REPLICATES_FILE).exists()
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


def test_power_with_an_unserialisable_payload_leaves_neither_file(
    tmp_path: Path, attested: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(syn, "POWER_REPLICATES", 1)
    _write_first_run(tmp_path, OK, OK)
    monkeypatch.setattr(syn, "run_replicate", _flags_stub())
    _unserialisable(monkeypatch)
    with pytest.raises(TypeError):
        syn.power(tmp_path, 1)
    assert not (tmp_path / syn.POWER_FILE).exists()
    assert not (tmp_path / syn.POWER_REPLICATES_FILE).exists()
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


def test_dry_run_publishes_with_a_stale_temporary_file_in_the_folder(
    tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / f".{syn.RESULT_FILE}.1.tmp").write_text("stale")
    (tmp_path / f".{syn.DRY_RUN_REPLICATES_FILE}.1.tmp").write_text("stale")
    monkeypatch.setattr(syn, "run_replicate", _flags_stub())
    syn.dry_run(tmp_path, 1)
    assert (tmp_path / syn.RESULT_FILE).exists() and (tmp_path / syn.DRY_RUN_REPLICATES_FILE).exists()


def test_main_dispatches_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(syn, "dry_run", lambda out, workers: calls.append(("dry", (out, workers))) or {})
    monkeypatch.setattr(syn, "second_run", lambda out, trial, workers: calls.append(("second", (trial, workers))) or {})
    monkeypatch.setattr(syn, "power", lambda out, workers: calls.append(("power", workers)) or {})
    assert syn.main(["dry-run", "--out", str(tmp_path), "--workers", "3"]) == 0
    assert syn.main(["second-run", "--out", str(tmp_path), "--trial", "F"]) == 0
    assert syn.main(["power", "--out", str(tmp_path), "--workers", "2"]) == 0
    assert calls == [("dry", (tmp_path, 3)), ("second", ("F", 1)), ("power", 2)]
