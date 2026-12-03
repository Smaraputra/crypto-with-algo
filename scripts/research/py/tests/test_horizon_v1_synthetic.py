"""Tests for horizon-v1 synthetic generator, dry run of rule 14, consequences and power table (synthetic data only)."""

from __future__ import annotations

import dataclasses
import json
import math
from pathlib import Path

import numpy as np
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
    assert syn.daily_mean_for_sharpe(1.0) == pytest.approx(1.0 / math.sqrt(365) * 0.03 * math.sqrt(0.7 + 0.03))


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


def test_proportional_drifts_have_the_average_of_sharpe_half(one_set: syn.CoinSet, pair: syn.StatePair) -> None:
    rng = np.random.default_rng(1)
    n = len(pair.states_m)
    for kind in (syn.DRIFT_VOLATILITY, syn.DRIFT_VARIANCE):
        d = syn.drift_series(syn.Scenario(syn.STATE_OWN, drift=kind, sharpe=0.5), one_set, pair.first, n, rng)
        assert float(d.mean()) == pytest.approx(syn.daily_mean_for_sharpe(0.5), rel=1e-12)
        assert float(d.std()) > 0.0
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


def test_independent_state_is_a_second_set_and_own_state_is_the_stream_set() -> None:
    own = syn.Scenario(syn.STATE_OWN)
    indep = syn.Scenario(syn.STATE_INDEPENDENT)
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


def _stub_factory(out: Path, seen: list[bool], *, circular: bool = False):
    def stub(scenario: syn.Scenario, seed_base: int, j: int, k: int, r: int, **kwargs: object) -> syn.ReplicateResult:
        seen.append((out / syn.ATTEMPTS_FILE).exists())
        trials = kwargs.get("trials", ("M", "F"))
        read = _read(False, circular)
        return syn.ReplicateResult(
            read if "M" in trials else None,  # type: ignore[operator]
            read if "F" in trials else None,  # type: ignore[operator]
            5 if len(trials) == 2 else None,  # type: ignore[arg-type]
        )

    return stub


@pytest.fixture
def tiny_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(syn, "PARTS", tuple(dataclasses.replace(p, replicates=2) for p in syn.PARTS))
    monkeypatch.setenv("HORIZON_GIT_HEAD", "0123456789abcdef0123456789abcdef01234567")


def test_dry_run_writes_the_attempt_before_the_first_replicate(
    tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bool] = []
    monkeypatch.setattr(syn, "run_replicate", _stub_factory(tmp_path, seen))
    payload = syn.dry_run(tmp_path, 1)
    assert seen and all(seen)
    assert len(seen) == 14
    lines = (tmp_path / syn.ATTEMPTS_FILE).read_text().splitlines()
    assert len(lines) == 1
    attempt = json.loads(lines[0])
    assert attempt["commit"] == "0123456789abcdef0123456789abcdef01234567"
    assert attempt["synthetic_sha256"] == syn._sha256(Path(syn.__file__))
    result = json.loads((tmp_path / syn.RESULT_FILE).read_text())
    assert set(result["parts"]) == {p.key for p in syn.PARTS}
    assert set(result["package_sha256"]) >= {"state.py", "null.py", "stream.py", "judge.py", "data.py", "synthetic.py"}
    assert result["numpy"] == np.__version__
    assert result["seed"] == syn.DRY_RUN_SEED and result["run"] == 1
    assert result["consequences"]["lock"] == "not registered"
    assert payload["parts"]["a"]["M"]["passes"] == 0


def test_dry_run_refuses_when_the_result_exists(
    tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / syn.RESULT_FILE).write_text("{}")
    called: list[bool] = []
    monkeypatch.setattr(syn, "run_replicate", _stub_factory(tmp_path, called))
    with pytest.raises(SystemExit):
        syn.dry_run(tmp_path, 1)
    assert not called
    assert not (tmp_path / syn.ATTEMPTS_FILE).exists()


def _write_first_run(out: Path, trial_m: str, trial_f: str, m_b: int = 126) -> None:
    counts = {
        "M": {"a": 100, "b": m_b, "c": 190},
        "F": {"a": 100, "b": 100, "c": 190},
    }
    payload = {
        "first_run_counts": counts,
        "consequences": {"lock": "second run needed", "trial_m": trial_m, "trial_f": trial_f, "reasons": []},
    }
    (out / syn.RESULT_FILE).write_text(json.dumps(payload))


def test_second_run_refuses_without_second_run_needed(
    tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(syn, "run_replicate", _stub_factory(tmp_path, []))
    with pytest.raises(SystemExit):  # no first run at all
        syn.second_run(tmp_path, "M", 1)
    _write_first_run(tmp_path, "registered", "registered")
    with pytest.raises(SystemExit):
        syn.second_run(tmp_path, "M", 1)
    with pytest.raises(SystemExit):
        syn.second_run(tmp_path, "F", 1)


def test_second_run_writes_once_and_applies_the_circular_condition(
    tmp_path: Path, tiny_parts: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_first_run(tmp_path, "second run needed", "registered")
    seen: list[bool] = []
    monkeypatch.setattr(syn, "run_replicate", _stub_factory(tmp_path, seen, circular=False))
    payload = syn.second_run(tmp_path, "M", 1)
    assert len(seen) == 6  # parts a, b and c_m, two replicates each
    assert payload["run"] == 2 and payload["counts"] == {"a": 0, "b": 0, "c": 0}
    assert payload["consequences"]["lock"] == "not registered"
    assert (tmp_path / "second_run_M.json").exists()
    with pytest.raises(SystemExit):  # there is no third run
        syn.second_run(tmp_path, "M", 1)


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


def test_smoke_runs_a_real_replicate_and_reports_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    real = syn.run_replicate
    monkeypatch.setattr(
        syn, "run_replicate", lambda *a, **k: real(*a, **{**k, "draws": SMALL_DRAWS, "circular_draws": SMALL_CIRCULAR})
    )
    out = syn.smoke(5, 1, TEST_SEED)
    assert out["seconds_per_replicate"] > 0
    assert "seconds per replicate" in capsys.readouterr().out
    assert not list(tmp_path.iterdir())


def test_power_refuses_to_overwrite(tmp_path: Path) -> None:
    (tmp_path / syn.POWER_FILE).write_text("{}")
    with pytest.raises(SystemExit):
        syn.power(tmp_path, 1)
    assert (tmp_path / syn.POWER_FILE).read_text() == "{}"


def test_power_writes_a_table_from_the_power_seed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HORIZON_GIT_HEAD", "abc")
    monkeypatch.setattr(syn, "POWER_REPLICATES", 1)
    seeds: list[tuple[int, int, int]] = []

    def stub(scenario: syn.Scenario, seed_base: int, j: int, k: int, r: int, **kwargs: object) -> syn.ReplicateResult:
        seeds.append((seed_base, j, k))
        return syn.ReplicateResult(_read(True, False), _read(False, False), 4)

    monkeypatch.setattr(syn, "run_replicate", stub)
    payload = syn.power(tmp_path, 1)
    assert len(payload["rows"]) == 42
    assert {s for s, _, _ in seeds} == {syn.POWER_SEED}
    assert sorted(k for _, _, k in seeds) == list(range(1, 43))
    assert (tmp_path / syn.POWER_FILE).exists()
    assert payload["rows"]["p1"]["joint"] == 1


def test_git_head_prefers_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HORIZON_GIT_HEAD", "deadbeef")
    assert syn.git_head() == "deadbeef"


def test_main_dispatches_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(syn, "dry_run", lambda out, workers: calls.append(("dry", (out, workers))) or {})
    monkeypatch.setattr(syn, "second_run", lambda out, trial, workers: calls.append(("second", (trial, workers))) or {})
    monkeypatch.setattr(syn, "power", lambda out, workers: calls.append(("power", workers)) or {})
    assert syn.main(["dry-run", "--out", str(tmp_path), "--workers", "3"]) == 0
    assert syn.main(["second-run", "--out", str(tmp_path), "--trial", "F"]) == 0
    assert syn.main(["power", "--out", str(tmp_path), "--workers", "2"]) == 0
    assert calls == [("dry", (tmp_path, 3)), ("second", ("F", 1)), ("power", 2)]
