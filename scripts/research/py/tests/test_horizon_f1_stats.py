"""Tests for horizon-f1 stats.py (rules 5 and 7)."""

from __future__ import annotations

import math

import numpy as np
import pytest
import scipy.stats

from horizon.f1 import lock, stats


def test_r2_from_sums() -> None:
    assert stats.r2_from_sums(75.0, 100.0) == 0.25
    assert stats.r2_from_sums(120.0, 100.0) == pytest.approx(-0.2)
    assert math.isnan(stats.r2_from_sums(10.0, 0.0))
    assert math.isnan(stats.r2_from_sums(10.0, -5.0))
    assert math.isnan(stats.r2_from_sums(float("nan"), 100.0))


def test_r2_arrays() -> None:
    y = np.array([1.0, -2.0, 3.0])
    f = np.array([0.5, -1.0, 1.0])
    assert stats.r2(y, f) == pytest.approx(1.0 - 5.25 / 14.0)

    # A zero forecast gives exactly 0.0
    f_zero = np.zeros_like(y)
    assert stats.r2(y, f_zero) == 0.0

    # f = y gives exactly 1.0
    assert stats.r2(y, y) == 1.0

    # Empty arrays give NaN
    assert math.isnan(stats.r2(np.array([]), np.array([])))

    # Arrays of different length raise ValueError
    with pytest.raises(ValueError):
        stats.r2(np.array([1.0, 2.0]), np.array([1.0]))

    # A 2-d array raises ValueError
    with pytest.raises(ValueError):
        stats.r2(np.array([[1.0, 2.0]]), np.array([[1.0, 2.0]]))


def test_null_p() -> None:
    assert stats.null_p(0.5, np.array([0.1, 0.5, 0.9, 0.2])) == 3 / 5
    draws_below = np.zeros(200, dtype=np.float64)
    assert stats.null_p(1.0, draws_below) == 1 / 201
    assert stats.null_p(0.5, np.array([np.nan, 0.1])) == 2 / 3
    assert math.isnan(stats.null_p(float("nan"), np.array([0.1])))
    assert stats.null_p(0.5, np.array([])) == 1.0


def test_t_bound() -> None:
    v = np.array([1.0, 2.0, 3.0, 4.0])
    expected = 2.5 - scipy.stats.t.ppf(1.0 - lock.TRIAL_ALPHA, 3) * np.std(v, ddof=1) / 2.0
    assert stats.t_bound(v) == pytest.approx(expected, rel=1e-12)

    # NaN for one value and for none
    assert math.isnan(stats.t_bound(np.array([1.0])))
    assert math.isnan(stats.t_bound(np.array([])))

    # Constant values [2.0, 2.0, 2.0] give exactly 2.0
    assert stats.t_bound(np.array([2.0, 2.0, 2.0])) == 2.0

    # The default alpha equals 0.05 / 3
    assert lock.TRIAL_ALPHA == 0.05 / 3


def test_bootstrap_bound_matches_the_text() -> None:
    v = np.arange(28, dtype=np.float64)
    rng = np.random.default_rng(lock.BOOT_SEED)
    idx = rng.integers(0, 28, size=(10_000, 28))
    expected = np.quantile(v[idx].mean(axis=1), lock.TRIAL_ALPHA, method="linear")
    assert stats.bootstrap_bound(v, np.random.default_rng(lock.BOOT_SEED)) == expected


def test_bootstrap_draws_even_when_n_is_small() -> None:
    for n in (0, 1):
        v = np.ones(n, dtype=np.float64)
        rng = np.random.default_rng(lock.BOOT_SEED)
        res = stats.bootstrap_bound(v, rng)
        assert math.isnan(res)

        rng2 = np.random.default_rng(lock.BOOT_SEED)
        rng2.integers(0, 1, size=(lock.BOOT_RESAMPLES, 1))
        assert rng.integers(0, 1_000_000) == rng2.integers(0, 1_000_000)


def test_one_generator_for_three_trials() -> None:
    data_rng = np.random.default_rng(12345)
    arr1 = data_rng.normal(size=28)
    arr2 = data_rng.normal(size=1)
    arr3 = data_rng.normal(size=20)

    rng1 = np.random.default_rng(lock.BOOT_SEED)
    out1 = stats.lower_bound(arr1, rng1)
    out2 = stats.lower_bound(arr2, rng1)
    out3 = stats.lower_bound(arr3, rng1)

    rng2 = np.random.default_rng(lock.BOOT_SEED)
    idx1 = rng2.integers(0, 28, size=(10_000, 28))
    expected_boot1 = float(np.quantile(arr1[idx1].mean(axis=1), lock.TRIAL_ALPHA, method="linear"))
    rng2.integers(0, 1, size=(10_000, 1))
    idx3 = rng2.integers(0, 20, size=(10_000, 20))
    expected_boot3 = float(np.quantile(arr3[idx3].mean(axis=1), lock.TRIAL_ALPHA, method="linear"))

    assert out1["bootstrap"] == expected_boot1
    assert math.isnan(out2["bootstrap"])
    assert math.isnan(out2["bound"])
    assert out3["bootstrap"] == expected_boot3


def test_lower_bound_is_the_smaller() -> None:
    v = np.linspace(-1.0, 3.0, 28)
    rng = np.random.default_rng(lock.BOOT_SEED)
    out = stats.lower_bound(v, rng)
    assert out["bound"] == min(out["bootstrap"], out["t"])
    assert out["n"] == 28
    assert out["mean"] == pytest.approx(1.0)


def test_describe() -> None:
    res = stats.describe(np.array([1.0, -1.0, 3.0]))
    assert res["n"] == 3
    assert res["mean"] == 1.0
    assert res["median"] == 1.0
    assert res["sd"] == 2.0
    assert res["share_positive"] == 2 / 3

    empty_res = stats.describe(np.array([]))
    assert empty_res["n"] == 0
    assert math.isnan(empty_res["mean"])
    assert math.isnan(empty_res["median"])
    assert math.isnan(empty_res["sd"])
    assert math.isnan(empty_res["share_positive"])

    one_res = stats.describe(np.array([5.0]))
    assert one_res["n"] == 1
    assert math.isnan(one_res["sd"])


def test_imports_stay_inside_the_package() -> None:
    allowed = {
        "from __future__ import annotations",
        "import math",
        "import numpy as np",
        "import scipy.stats",
        "from horizon.f1 import lock",
    }
    with open(stats.__file__, encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if stripped.startswith("import ") or stripped.startswith("from "):
                assert stripped in allowed, f"Unexpected import: {stripped}"
