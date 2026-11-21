"""Tests for horizon-f1 verdict.py (rule 7)."""

from __future__ import annotations

import ast
import math
from pathlib import Path

import numpy as np
import pytest

from horizon.f1 import lock, stats, verdict


def trial(trial_id: str, **kw: object) -> verdict.TrialInput:
    """A trial that passes every clause unless told otherwise."""
    rng = np.random.default_rng(11)
    base = dict(
        trial_id=trial_id,
        day_values=rng.normal(60.0, 30.0, 28),
        net_bps=np.full(700, 0.25),
        late_net_bps=np.full(650, 0.12),
        entry_orders=720,
        lost_orders=20,
        usable_seconds=lock.MIN_USABLE_SECONDS,
        r2=0.004,
        p_fit=0.02,
    )
    base.update(kw)
    return verdict.TrialInput(**base)


def three(**by_id: dict[str, object]) -> list[verdict.TrialInput]:
    """three(**{"F-10": {...}}) changes one trial."""
    return [trial(t, **by_id.get(t, {})) for t in lock.TRIAL_IDS]


def test_all_clauses_hold_is_a_pass() -> None:
    v = verdict.judge(three())
    assert len(v) == 3
    for res in v:
        assert res.verdict == verdict.PASS
        assert res.clauses == {"x": True, "y": True, "a": True, "b": True, "c": True, "d": True, "e": True}
        assert res.trades == 700
        assert res.mean_net_bps == pytest.approx(0.25)
        assert res.late_mean_net_bps == pytest.approx(0.12)
        assert res.lost_share == pytest.approx(20 / 720)
        assert res.counts_as_fail is False
    assert verdict.route_closed(v) is False


def test_each_result_clause_alone_fails_the_trial() -> None:
    changes = [
        ({"net_bps": np.full(700, 0.19)}, "a"),
        ({"day_values": np.full(28, -1.0)}, "b"),
        ({"net_bps": np.full(639, 0.25)}, "c"),
        ({"p_fit": 0.06}, "d"),
        ({"r2": 0.0}, "d"),
        ({"r2": -0.001}, "d"),
        ({"late_net_bps": np.full(650, 0.09)}, "e"),
    ]
    all_clauses = ("x", "y", "a", "b", "c", "d", "e")
    for kw, failed_clause in changes:
        v = verdict.judge(three(**{"F-10": kw}))
        f5, f10, f30 = v[0], v[1], v[2]
        assert f5.trial_id == "F-5"
        assert f5.verdict == verdict.PASS
        assert f30.trial_id == "F-30"
        assert f30.verdict == verdict.PASS

        assert f10.trial_id == "F-10"
        assert f10.verdict == verdict.FAIL
        assert f10.counts_as_fail is True
        for c in all_clauses:
            if c == failed_clause:
                assert f10.clauses[c] is False
            else:
                assert f10.clauses[c] is True


def test_clause_bars_are_inclusive_where_the_text_says_at_least() -> None:
    # R7.5: the bars are compared in float64 with no tolerance. One trade of exactly 0.2 meets the bar of clause
    # (a); 700 trades of 0.2 have the float mean 0.19999999999999998, which is below it and fails the clause.
    v = verdict.judge(three(**{"F-10": {"net_bps": np.array([0.2])}}))
    assert v[1].clauses["a"] is True and v[1].mean_net_bps == lock.PASS_MIN_MEAN_BPS
    v = verdict.judge(three(**{"F-10": {"net_bps": np.full(700, 0.2)}}))
    assert v[1].mean_net_bps < lock.PASS_MIN_MEAN_BPS and v[1].clauses["a"] is False
    v = verdict.judge(three(**{"F-10": {"net_bps": np.full(700, 0.2000001)}}))
    assert v[1].clauses["a"] is True

    v = verdict.judge(three(**{"F-10": {"net_bps": np.full(640, 0.25)}}))
    assert v[1].clauses["c"] is True

    v = verdict.judge(three(**{"F-10": {"late_net_bps": np.array([0.1])}}))
    assert v[1].clauses["e"] is True and v[1].late_mean_net_bps == lock.LATE_MIN_MEAN_BPS

    v = verdict.judge(three(**{"F-10": {"p_fit": 0.05}}))
    assert v[1].clauses["d"] is True

    v = verdict.judge(three(**{"F-10": {"usable_seconds": lock.MIN_USABLE_SECONDS - 1}}))
    assert v[1].clauses["x"] is False

    v = verdict.judge(three(**{"F-10": {"entry_orders": 700, "lost_orders": 70}}))
    assert v[1].clauses["y"] is True

    v = verdict.judge(three(**{"F-10": {"entry_orders": 700, "lost_orders": 71}}))
    assert v[1].clauses["y"] is False


def test_a_data_clause_makes_the_trial_inconclusive_never_a_pass() -> None:
    v = verdict.judge(three(**{"F-5": {"usable_seconds": 1}}))
    assert v[0].verdict == verdict.INCONCLUSIVE
    assert v[0].counts_as_fail is False

    v = verdict.judge(three(**{"F-5": {"usable_seconds": 1, "net_bps": np.full(700, -0.1)}}))
    assert v[0].verdict == verdict.INCONCLUSIVE
    assert v[0].counts_as_fail is True
    assert v[0].clauses["a"] is False
    assert v[0].clauses["c"] is True

    v = verdict.judge(three(**{"F-5": {"usable_seconds": 1, "net_bps": np.zeros(700)}}))
    assert v[0].verdict == verdict.INCONCLUSIVE
    assert v[0].counts_as_fail is True

    v = verdict.judge(three(**{"F-5": {"entry_orders": 100, "lost_orders": 11}}))
    assert v[0].verdict == verdict.INCONCLUSIVE
    assert v[0].clauses["y"] is False


def test_no_trade() -> None:
    kw = dict(
        net_bps=np.zeros(0),
        late_net_bps=np.zeros(0),
        entry_orders=0,
        lost_orders=0,
        day_values=np.zeros(28),
    )
    v = verdict.judge(three(**{"F-30": kw}))
    f30 = v[2]
    assert f30.clauses["y"] is True
    assert f30.clauses["a"] is False
    assert f30.clauses["b"] is False
    assert f30.clauses["c"] is False
    assert f30.clauses["e"] is False
    assert math.isnan(f30.mean_net_bps)
    assert math.isnan(f30.lost_share)
    assert f30.verdict == verdict.FAIL
    assert f30.counts_as_fail is True

    v2 = verdict.judge(three(**{"F-30": dict(kw, usable_seconds=1)}))
    f30_2 = v2[2]
    assert f30_2.verdict == verdict.INCONCLUSIVE
    assert f30_2.counts_as_fail is True


def test_nan_fails_its_clause() -> None:
    v = verdict.judge(three(**{"F-10": {"r2": float("nan")}}))
    assert v[1].clauses["d"] is False

    v = verdict.judge(three(**{"F-10": {"p_fit": float("nan")}}))
    assert v[1].clauses["d"] is False

    v = verdict.judge(three(**{"F-10": {"day_values": np.array([5.0])}}))
    assert v[1].clauses["b"] is False

    assert verdict.gate_holds(0.001, 0.05) is True
    assert verdict.gate_holds(0.0, 0.01) is False
    assert verdict.gate_holds(0.001, 0.0500001) is False


def test_one_generator_in_trial_order() -> None:
    rng = np.random.default_rng(123)
    d0 = rng.normal(60.0, 30.0, 28)
    d1 = np.array([5.0])
    d2 = rng.normal(40.0, 20.0, 20)

    trials = [
        trial("F-5", day_values=d0),
        trial("F-10", day_values=d1),
        trial("F-30", day_values=d2),
    ]
    v = verdict.judge(trials)

    ref_rng = np.random.default_rng(lock.BOOT_SEED)
    ref_bounds = [
        stats.lower_bound(d0, ref_rng),
        stats.lower_bound(d1, ref_rng),
        stats.lower_bound(d2, ref_rng),
    ]

    for res, ref in zip(v, ref_bounds, strict=True):
        assert res.bound.keys() == ref.keys()
        for k in ref:
            v_val = res.bound[k]
            ref_val = ref[k]
            if isinstance(ref_val, float) and math.isnan(ref_val):
                assert isinstance(v_val, float) and math.isnan(v_val)
            else:
                assert v_val == ref_val

    fresh_rng = np.random.default_rng(lock.BOOT_SEED)
    fresh_b2 = stats.lower_bound(d2, fresh_rng)
    assert v[2].bound["bootstrap"] != fresh_b2["bootstrap"]


def test_judge_needs_the_three_trials_in_order() -> None:
    with pytest.raises(ValueError):
        verdict.judge([trial("F-5"), trial("F-10")])

    with pytest.raises(ValueError):
        verdict.judge([trial("F-10"), trial("F-5"), trial("F-30")])

    with pytest.raises(ValueError):
        verdict.judge([trial("F-5"), trial("F-5"), trial("F-30")])


def test_route_closed() -> None:
    v = verdict.judge(
        three(
            **{
                "F-5": {"p_fit": 0.06},
                "F-10": {"p_fit": 0.06},
                "F-30": {"p_fit": 0.06},
            }
        )
    )
    assert verdict.route_closed(v) is True

    v = verdict.judge(
        three(
            **{
                "F-5": {"p_fit": 0.06},
                "F-10": {"p_fit": 0.06},
            }
        )
    )
    assert verdict.route_closed(v) is False

    v = verdict.judge(
        three(
            **{
                "F-5": {"p_fit": 0.06},
                "F-10": {"p_fit": 0.06},
                "F-30": {"usable_seconds": 1},
            }
        )
    )
    assert verdict.route_closed(v) is False

    v = verdict.judge(
        three(
            **{
                "F-5": {"p_fit": 0.06},
                "F-10": {"p_fit": 0.06},
                "F-30": {"usable_seconds": 1, "net_bps": np.full(700, -0.1)},
            }
        )
    )
    assert verdict.route_closed(v) is True

    with pytest.raises(ValueError):
        verdict.route_closed(v[:2])


def test_imports_stay_inside_the_package() -> None:
    tree = ast.parse(Path(verdict.__file__).read_text(encoding="utf-8"))
    allowed_modules = {"__future__", "collections.abc", "dataclasses", "math", "numpy", "typing"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name in allowed_modules, alias.name
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            if node.module == "horizon.f1":
                for alias in node.names:
                    assert alias.name in {"lock", "stats"}, alias.name
            else:
                assert node.module in allowed_modules, node.module
