"""Tests for sandbox.ab1_synth, the synthetic intrabar profiles of the calibration of AB1. SANDBOX, exploration, no
claim.

Everything is synthetic and nothing reads a file. Every generator is `numpy.random.default_rng(seed)` with a test seed
from 37,400 to 37,499 (a seed is used once or, where a test compares two runs, on purpose twice). Each expected value
and each tolerance is derived in the comment next to it, from the law of the module and never found by running.
Where a test rests on a seeded draw, the comment states its chance of a false failure.
"""

from __future__ import annotations

import copy
import inspect
import math
import warnings

import numpy as np
import pandas as pd
import pytest

from sandbox import ab1_profile, ab1_synth, t1_synth
from sandbox.bars import BAR_COLUMNS

HOUR_MS = 3_600_000
FOUR_HOUR_MS = 14_400_000
DAY_MS = 86_400_000
K = 48


def _panel(seed: int, days: int, coins: int) -> dict[str, pd.DataFrame]:
    return t1_synth.make_panel(np.random.default_rng(seed), 0, 1, days=days, coins=coins)


def _symmetric_m0(c: float) -> float:
    """m_0(c) by a formula of its own. m_k is proportional to exp(c (|x_k| - 1/2)), so
    m_0 = exp(c / 2) / sum_k exp(c (|x_k| - 1/2)) = exp(c) / S with S = sum_k exp(c |x_k|), and the |x_k| are
    (2j + 1) / 47 for j = 0..23, each twice (k and 47 - k)."""
    total = 2.0 * math.fsum(math.exp(c * (2 * j + 1) / 47.0) for j in range(24))
    return math.exp(c) / total


def test_01_bucket_positions() -> None:
    x = ab1_synth.bucket_positions()
    assert x.shape == (K,)
    assert x.dtype == np.float64
    # x_0 = (0 - 47) / 47 = -1 and x_47 = (94 - 47) / 47 = 1, both exact.
    assert x[0] == -1.0
    assert x[47] == 1.0
    # x_k = (2k - 47) / 47 and x_{47-k} = (47 - 2k) / 47: the numerators are exact floats of opposite sign, so the
    # two values are equal and opposite exactly.
    assert np.array_equal(x, -x[::-1])
    assert (np.diff(x) > 0.0).all()
    # Worked by hand: x_1 = -45 / 47, x_23 = -1 / 47, x_24 = +1 / 47.
    assert x[1] == -45.0 / 47.0
    assert x[23] == -1.0 / 47.0
    assert x[24] == 1.0 / 47.0


def test_02_volume_means() -> None:
    for c in (-1.0, 0.0, 0.7, 5.0):
        m = ab1_synth.volume_means(c)
        assert m.shape == (K,)
        # Every term is positive and the row is divided by its own sum, so the sum is 1 up to 48 roundings of 1.1e-16.
        assert abs(float(m.sum()) - 1.0) <= 1e-15 * 48
        # |x_k| is symmetric exactly, so the exponents are equal floats and so are the means.
        assert np.array_equal(m, m[::-1])
    # c = 0: every exponent is 0, every term 1, every mean 1 / 48 (the same division, so exact).
    assert np.array_equal(ab1_synth.volume_means(0.0), np.full(K, 1.0 / 48.0))
    # c = -1: exponent -(|x_k| - 1/2) is largest where |x_k| is smallest (buckets 23 and 24, |x| = 1/47) and smallest
    # where |x| = 1 (buckets 0 and 47).
    m = ab1_synth.volume_means(-1.0)
    assert int(np.argmax(m)) in (23, 24)
    assert float(m[23]) == float(m[24]) == float(m.max())
    assert int(np.argmin(m)) in (0, 47)
    assert float(m[0]) == float(m[47]) == float(m.min())
    # Worked by hand: m_0 / m_23 = exp(-(1 - 1/2) + (1/47 - 1/2)) = exp(-46/47), to 1e-12 relative (a few roundings).
    assert m[0] / m[23] == pytest.approx(math.exp(-46.0 / 47.0), rel=1e-12)
    # m_0 by the closed form in `_symmetric_m0`, at c = -1 and c = 0.7.
    assert m[0] == pytest.approx(_symmetric_m0(-1.0), rel=1e-12)
    assert ab1_synth.volume_means(0.7)[0] == pytest.approx(_symmetric_m0(0.7), rel=1e-12)
    # Finite at c = +-800 (the largest exponent is subtracted first). At +800 the mass sits on buckets 0 and 47, half
    # each (the next terms are exp(-800 * 2 / 47) = 1.7e-15 of the largest, and the middle terms underflow to 0).
    # At -800 it sits on buckets 23 and 24.
    high = ab1_synth.volume_means(800.0)
    low = ab1_synth.volume_means(-800.0)
    assert np.isfinite(high).all()
    assert np.isfinite(low).all()
    assert abs(float(high.sum()) - 1.0) <= 1e-15 * 48
    assert abs(float(low.sum()) - 1.0) <= 1e-15 * 48
    assert high[0] == pytest.approx(0.5, abs=1e-12)
    assert high[47] == pytest.approx(0.5, abs=1e-12)
    assert low[23] == pytest.approx(0.5, abs=1e-12)
    assert low[24] == pytest.approx(0.5, abs=1e-12)
    # Shapes: c of shape (3, 2) gives (3, 2, 48), and each slice is the row of its own c.
    grid = np.linspace(-2.0, 2.0, 6).reshape(3, 2)
    stacked = ab1_synth.volume_means(grid)
    assert stacked.shape == (3, 2, K)
    for i in range(3):
        for j in range(2):
            assert np.allclose(stacked[i, j], ab1_synth.volume_means(float(grid[i, j])), rtol=0.0, atol=1e-15)
    with pytest.raises(ValueError):
        ab1_synth.volume_means(float("nan"))
    with pytest.raises(ValueError):
        ab1_synth.volume_means(float("inf"))


def test_03_ar1_equals_a_plain_loop_and_has_unit_variance() -> None:
    inn = np.random.default_rng(37401).standard_normal(1000)
    phi = 0.5 ** (1 / 480)
    scale = math.sqrt(1 - phi * phi)
    expected = [float(inn[0])]
    for t in range(1, 1000):
        expected.append(phi * expected[-1] + scale * float(inn[t]))
    got = ab1_synth.ar1(inn, 480)
    # The module and this loop do the same two products and one sum in the same order: equal bit for bit.
    assert got.shape == (1000,)
    assert np.array_equal(got, np.array(expected))
    assert got[0] == inn[0]
    # A (n, coins) input is each column on its own, exactly.
    two_d = np.random.default_rng(37402).standard_normal((300, 3))
    got_2d = ab1_synth.ar1(two_d, 480)
    assert got_2d.shape == (300, 3)
    assert np.array_equal(got_2d[0], two_d[0])
    for j in range(3):
        assert np.array_equal(got_2d[:, j], ab1_synth.ar1(two_d[:, j], 480))
    # An impulse [1, 0, 0, ...] gives x_t = phi ** t, so x_480 = phi ** 480 = 0.5 (the half-life). Rounding of 480
    # products is about 480 * 1.1e-16 = 5.3e-14 relative, far below 1e-12.
    impulse = np.zeros(600)
    impulse[0] = 1.0
    assert ab1_synth.ar1(impulse, 480)[480] == pytest.approx(0.5, abs=1e-12)
    # Variance. x_t has unit variance from its first value, and for a Gaussian series the variance of mean(x^2) over n
    # values is (2 / n) * sum over all lags of rho^(2 |k|) = (2 / n) (1 + phi^2) / (1 - phi^2), rho = phi. So the
    # effective sample size is n_eff = n (1 - phi^2) / (1 + phi^2) and the standard error of mean(x^2) is
    # sqrt(2 / n_eff). With phi = 0.5^(1/480): phi^2 = 0.99712, (1 - phi^2) / (1 + phi^2) = 0.001444, so for
    # n = 2,000,000 n_eff = 2,888 and the standard error is 0.0263. The band is 6 standard errors (0.158). The chance
    # of a false failure is below 1e-6 (6 standard errors, a mild skew of the estimator included).
    n = 2_000_000
    series = ab1_synth.ar1(np.random.default_rng(37403).standard_normal(n), 480)
    n_eff = n * (1.0 - phi**2) / (1.0 + phi**2)
    standard_error = math.sqrt(2.0 / n_eff)
    assert abs(float(np.mean(series**2)) - 1.0) < 6.0 * standard_error
    with pytest.raises(ValueError):
        ab1_synth.ar1(inn, 0)
    with pytest.raises(ValueError):
        ab1_synth.ar1(inn, True)
    with pytest.raises(ValueError):
        ab1_synth.ar1(np.zeros((2, 2, 2)), 480)


def test_04_range_state_hand_cases_and_causality() -> None:
    n = 400
    low = np.full(n, 100.0)
    base = 100.0 * math.exp(0.01)
    high = np.full(n, base)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        flat = ab1_synth.range_state(high, low)
    assert flat.shape == (n,)
    # The first 240 bars have no window: exactly 0.
    assert (flat[:240] == 0.0).all()
    # A constant range: lr[t] equals the mean of the window up to the rounding of 240 additions (240 * 1.1e-16 relative,
    # 2.7e-14), so ln(lr / mean) is 0 within 1e-12.
    assert np.allclose(flat[240:], 0.0, rtol=0.0, atol=1e-12)

    # Bar 300 has e times the usual log range, bar 320 has 2e times, bar 340 has 0.1 times, bar 360 has no range.
    shocked = high.copy()
    shocked[300] = 100.0 * math.exp(0.01 * math.e)
    shocked[320] = 100.0 * math.exp(0.01 * 2.0 * math.e)
    shocked[340] = 100.0 * math.exp(0.01 * 0.1)
    shocked[360] = 100.0
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        v = ab1_synth.range_state(shocked, low)
    # Bar 300: the window holds 240 bars of log range 0.01 (rounding 1e-14), so v = ln(e) = 1 within 1e-9. A window
    # that also held bar 300 would give 1 - ln(1 + (e - 1) / 239) = 0.9928, so this value also shows that bar t is not
    # in its own window.
    assert v[300] == pytest.approx(1.0, abs=1e-9)
    # Bar 320: ln(2e) = 1.69 minus the small effect of bar 300 in the window (0.007) is still above 1: clipped to 1.
    assert v[320] == 1.0
    # Bar 340: ln(0.1) = -2.30, still below -1 with bars 300 and 320 in the window: clipped to -1.
    assert v[340] == -1.0
    # Bar 360: no range, a window mean above 0: the pin of the brief, -1.
    assert v[360] == -1.0

    # A window whose mean is 0 gives 0 (and a bar with no range inside it as well, 0 / 0). The first range after a flat
    # stretch has a window mean 0 and gives 0, the next flat bar has a window mean above 0 and gives -1.
    flat_high = np.full(n, 100.0)
    flat_high[300] = 101.0
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        pinned = ab1_synth.range_state(flat_high, low)
    assert (pinned[:301] == 0.0).all()
    assert pinned[301] == -1.0

    # Causality: with the same bars up to t, changing any bar after t leaves v[: t + 1] unchanged (the window mean is a
    # sum in time order, so each value is a function of its own window only, bit for bit).
    rng = np.random.default_rng(37404)
    m = 500
    t = 350
    low_a = 100.0 * np.exp(0.1 * rng.standard_normal(m))
    high_a = low_a * np.exp(0.005 + 0.01 * rng.random(m))
    high_b = high_a.copy()
    low_b = low_a.copy()
    low_b[t + 1 :] = low_a[t + 1 :] * np.exp(-0.05 * rng.random(m - t - 1))
    high_b[t + 1 :] = high_a[t + 1 :] * np.exp(0.05 * rng.random(m - t - 1))
    v_a = ab1_synth.range_state(high_a, low_a)
    v_b = ab1_synth.range_state(high_b, low_b)
    assert np.array_equal(v_a[: t + 1], v_b[: t + 1])
    assert not np.array_equal(v_a[t + 1 :], v_b[t + 1 :])
    with pytest.raises(ValueError):
        ab1_synth.range_state(low * 0.5, low)
    with pytest.raises(ValueError):
        ab1_synth.range_state(np.ones((3, 3)), np.ones((3, 3)))


def test_05_persistent_parameters() -> None:
    z = np.array([0.0, 1.0, -2.0])
    y = np.array([0.0, 2.0, 10.0])
    v = np.array([0.0, 1.0, 0.5])
    c, tau = ab1_synth.persistent_parameters(z, y, v)
    # c = -1 + 0.75 z + 0.75 v: (0, 0) -> -1, (1, 1) -> -1 + 1.5 = 0.5, (-2, 0.5) -> -1 - 1.5 + 0.375 = -2.125.
    assert np.allclose(c, [-1.0, 0.5, -2.125], rtol=0.0, atol=1e-15)
    # tau = min(0.20, 0.05 exp(0.5 y)): y = 0 -> 0.05 exactly, y = 2 -> 0.05 e = 0.1359140914, y = 10 -> capped.
    assert tau[0] == 0.05
    assert tau[1] == pytest.approx(0.05 * math.e, rel=1e-15)
    assert tau[2] == 0.20
    # The cap is reached at y = 2 ln 4 (0.05 * exp(ln 4) = 0.2) and no larger y gives more.
    _, at_cap = ab1_synth.persistent_parameters(0.0, 2.0 * math.log(4.0), 0.0)
    assert float(at_cap) == pytest.approx(0.20, rel=1e-12)
    _, very_high = ab1_synth.persistent_parameters(0.0, 5000.0, 0.0)
    assert float(very_high) == 0.20
    y_grid = np.linspace(-6.0, 6.0, 241)
    _, grid_tau = ab1_synth.persistent_parameters(np.zeros(241), y_grid, np.zeros(241))
    assert (grid_tau <= 0.20).all()
    assert (grid_tau > 0.0).all()
    assert (np.diff(grid_tau) >= 0.0).all()


def test_06_assemble() -> None:
    rng = np.random.default_rng(37405)
    volume = rng.uniform(1.0, 50.0, 7)
    gammas = rng.gamma(2.0, 1.0, (7, K))
    noise = rng.standard_normal((7, K))
    tau = rng.uniform(0.05, 0.2, 7)
    volume_buckets, taker_buckets = ab1_synth.assemble(volume, gammas, noise, tau)
    assert volume_buckets.shape == (7, K)
    assert taker_buckets.shape == (7, K)
    # Each bar's buckets are volume * g_k / sum(g): they add up to the volume within 48 roundings of 1.1e-16, far below
    # the 1e-12 allowed.
    assert np.allclose(volume_buckets.sum(axis=1), volume, rtol=1e-12, atol=0.0)
    # The share is clipped into [0, 1] and the taker bucket is the share times the volume bucket.
    assert (taker_buckets >= 0.0).all()
    assert (taker_buckets <= volume_buckets).all()

    # Hand case: all gammas equal 1 and no noise. Each volume bucket is V * 1 / 48, and the share is 0.5 + tau x_k,
    # which lies inside (0, 1) for tau = 0.1 (the extremes are 0.4 and 0.6), so there is no clipping.
    x = ab1_synth.bucket_positions()
    one_volume = np.array([96.0])
    flat_vb, flat_tb = ab1_synth.assemble(one_volume, np.ones((1, K)), np.zeros((1, K)), 0.1)
    assert np.allclose(flat_vb, 96.0 / 48.0, rtol=1e-15, atol=0.0)
    assert np.allclose(flat_tb, (0.5 + 0.1 * x) * (96.0 / 48.0), rtol=1e-14, atol=0.0)
    assert np.allclose(flat_tb / flat_vb, 0.5 + 0.1 * x, rtol=0.0, atol=1e-14)

    # Clipping. A noise of +100 gives 0.5 + tau x + 10 > 1: the share is exactly 1 and the taker bucket equals the
    # volume bucket exactly (1.0 * v). A noise of -100 gives a share of exactly 0 and a taker bucket of exactly 0.
    top_vb, top_tb = ab1_synth.assemble(one_volume, np.ones((1, K)), np.full((1, K), 100.0), 0.1)
    bottom_vb, bottom_tb = ab1_synth.assemble(one_volume, np.ones((1, K)), np.full((1, K), -100.0), 0.1)
    assert np.array_equal(top_tb, top_vb)
    assert (bottom_tb == 0.0).all()
    assert np.array_equal(bottom_vb, top_vb)

    # A leading shape of (2, 3) works and tau may be a scalar or of the bar shape.
    lead_volume = np.arange(1.0, 7.0).reshape(2, 3)
    lead_gammas = rng.gamma(2.0, 1.0, (2, 3, K))
    lead_noise = rng.standard_normal((2, 3, K))
    lead_vb, lead_tb = ab1_synth.assemble(lead_volume, lead_gammas, lead_noise, 0.05)
    assert lead_vb.shape == (2, 3, K)
    assert lead_tb.shape == (2, 3, K)
    per_bar_vb, per_bar_tb = ab1_synth.assemble(lead_volume, lead_gammas, lead_noise, np.full((2, 3), 0.05))
    assert np.array_equal(lead_vb, per_bar_vb)
    assert np.array_equal(lead_tb, per_bar_tb)

    # A row whose gammas sum to 0, or are not finite, raises.
    zero_row = np.ones((3, K))
    zero_row[1] = 0.0
    with pytest.raises(ValueError):
        ab1_synth.assemble(np.ones(3), zero_row, np.zeros((3, K)), 0.05)
    nan_row = np.ones((3, K))
    nan_row[2, 5] = np.nan
    with pytest.raises(ValueError):
        ab1_synth.assemble(np.ones(3), nan_row, np.zeros((3, K)), 0.05)
    inf_row = np.ones((3, K))
    inf_row[0, 0] = np.inf
    with pytest.raises(ValueError):
        ab1_synth.assemble(np.ones(3), inf_row, np.zeros((3, K)), 0.05)
    with pytest.raises(ValueError):
        ab1_synth.assemble(np.ones(3), np.ones((3, K - 1)), np.zeros((3, K)), 0.05)


def test_07_the_law_is_unchanged_by_the_mirror() -> None:
    # Reversing the buckets of the gammas and reflecting the noise (reversed and negated) must give the mirror of the
    # profile (`ab1_profile.mirror`: volume reversed, taker replaced by volume minus taker, reversed). By algebra:
    # volume' _k = V g_{47-k} / S = volume_{47-k} (S the same sum, reversed order, within 48 roundings); share' _k =
    # clip(0.5 + tau x_k - 0.1 e_{47-k}) = clip(1 - (0.5 + tau x_{47-k} + 0.1 e_{47-k})) = 1 - share_{47-k} because
    # x_k = -x_{47-k} and clipping into [0, 1] commutes with u -> 1 - u; so taker' _k = volume_{47-k} - taker_{47-k}.
    # Rounding is a few 1e-16 of the bucket, and the band is 1e-12 of the bar volume in every bucket. A noise scale of 3
    # makes the shares clip often (sd 0.3), so the clipped branches are exercised too.
    rng = np.random.default_rng(37406)
    volume = rng.uniform(1.0, 50.0, 12)
    gammas = rng.gamma(2.0, 1.0, (12, K))
    noise = 3.0 * rng.standard_normal((12, K))
    tau = rng.uniform(0.05, 0.2, 12)
    direct_vb, direct_tb = ab1_synth.assemble(volume, gammas, noise, tau)
    mirrored_vb, mirrored_tb = ab1_synth.assemble(volume, gammas[..., ::-1], -noise[..., ::-1], tau)
    expected_vb, expected_tb = ab1_profile.mirror(direct_vb, direct_tb)
    band = 1e-12 * volume[:, None]
    assert (np.abs(mirrored_vb - expected_vb) <= band).all()
    assert (np.abs(mirrored_tb - expected_tb) <= band).all()
    assert (direct_tb == 0.0).any()
    assert (direct_tb == direct_vb).any()


@pytest.mark.parametrize("law", ab1_synth.LAWS)
def test_08_draw_profiles_1h_changes_only_taker_buy_volume(law: str) -> None:
    panel = _panel(37407, days=15, coins=3)
    before = copy.deepcopy(panel)
    frames, buckets = ab1_synth.draw_profiles_1h(np.random.default_rng(37408), panel, law)
    assert list(frames) == list(panel)
    assert list(buckets) == list(panel)
    for symbol, frame in panel.items():
        pd.testing.assert_frame_equal(frame, before[symbol])
        out = frames[symbol]
        assert list(out.columns) == list(BAR_COLUMNS)
        assert out is not frame
        for column in BAR_COLUMNS:
            if column == "takerBuyVolume":
                continue
            assert out[column].to_numpy().tobytes() == frame[column].to_numpy().tobytes()
            assert out[column].dtype == frame[column].dtype
        volume_buckets, taker_buckets = buckets[symbol]
        assert volume_buckets.shape == (len(frame), K)
        assert taker_buckets.shape == (len(frame), K)
        assert volume_buckets.dtype == np.float64
        assert taker_buckets.dtype == np.float64
        # The new column is exactly the numpy sum of the 48 taker buckets, and it is the only column that changed.
        assert out["takerBuyVolume"].dtype == np.float64
        assert np.array_equal(out["takerBuyVolume"].to_numpy(), taker_buckets.sum(axis=1))
        assert not np.array_equal(out["takerBuyVolume"].to_numpy(), frame["takerBuyVolume"].to_numpy())
        # The volume buckets sum to the bar's volume (48 roundings, far below 1e-12 relative).
        assert np.allclose(volume_buckets.sum(axis=1), frame["volume"].to_numpy(), rtol=1e-12, atol=0.0)
        assert (taker_buckets >= 0.0).all()
        assert (taker_buckets <= volume_buckets).all()
    # The same seed gives the same output, another seed another.
    again_frames, again_buckets = ab1_synth.draw_profiles_1h(np.random.default_rng(37408), panel, law)
    other_frames, other_buckets = ab1_synth.draw_profiles_1h(np.random.default_rng(37409), panel, law)
    for symbol in panel:
        assert np.array_equal(again_buckets[symbol][0], buckets[symbol][0])
        assert np.array_equal(again_buckets[symbol][1], buckets[symbol][1])
        pd.testing.assert_frame_equal(again_frames[symbol], frames[symbol])
        assert not np.array_equal(other_buckets[symbol][0], buckets[symbol][0])
        assert not np.array_equal(other_frames[symbol]["takerBuyVolume"], frames[symbol]["takerBuyVolume"])
    with pytest.raises(ValueError):
        ab1_synth.draw_profiles_1h(np.random.default_rng(37410), panel, "other")
    with pytest.raises(TypeError):
        ab1_synth.draw_profiles_1h(37410, panel, law)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        ab1_synth.draw_profiles_1h(np.random.default_rng(37410), {}, law)


def test_09_nothing_from_later_and_no_return_is_read() -> None:
    # Same seed, same bars up to t, the persistent law. The draws are z, y, the noise, then the gammas, all with the
    # bars on the first axis. z and y read no price. A bar's v reads its own high and low and the bars before it. The
    # gammas come last in C order (bar, coin, bucket), and the raw draws one gamma variate consumes depend only on its
    # own shape, which depends on bars up to its own. So every draw for a bar up to t is the same, and the profiles of
    # bars 0 to t are equal exactly.
    days = 40
    t = 600
    panel = _panel(37411, days=days, coins=2)
    n = days * 24
    rng = np.random.default_rng(37412)
    later = {}
    for symbol, frame in panel.items():
        changed = frame.copy()
        top = np.maximum(frame["open"], frame["close"]).to_numpy()[t + 1 :]
        bottom = np.minimum(frame["open"], frame["close"]).to_numpy()[t + 1 :]
        count = n - t - 1
        changed.iloc[t + 1 :, changed.columns.get_loc("high")] = top * (1.0 + 0.2 * rng.random(count))
        changed.iloc[t + 1 :, changed.columns.get_loc("low")] = bottom * (1.0 - 0.2 * rng.random(count))
        later[symbol] = changed
    base_frames, base = ab1_synth.draw_profiles_1h(np.random.default_rng(37413), panel, "persistent")
    new_frames, new = ab1_synth.draw_profiles_1h(np.random.default_rng(37413), later, "persistent")
    for symbol in panel:
        assert np.array_equal(base[symbol][0][: t + 1], new[symbol][0][: t + 1])
        assert np.array_equal(base[symbol][1][: t + 1], new[symbol][1][: t + 1])
        assert np.array_equal(
            base_frames[symbol]["takerBuyVolume"].to_numpy()[: t + 1],
            new_frames[symbol]["takerBuyVolume"].to_numpy()[: t + 1],
        )
        # The change did reach the later bars (their v differs, so their gamma shapes and draws differ), so the
        # equality above is not a vacuous one.
        assert not np.array_equal(base[symbol][0][t + 1 :], new[symbol][0][t + 1 :])

    # The law reads no return: open and close of every bar changed, high, low and volume kept. Both stay inside
    # [low, high], so the bars stay valid.
    moved = {}
    for symbol, frame in panel.items():
        changed = frame.copy()
        span = frame["high"].to_numpy() - frame["low"].to_numpy()
        changed["open"] = frame["low"].to_numpy() + rng.random(n) * span
        changed["close"] = frame["low"].to_numpy() + rng.random(n) * span
        moved[symbol] = changed
    for law in ab1_synth.LAWS:
        _, kept = ab1_synth.draw_profiles_1h(np.random.default_rng(37414), panel, law)
        _, shifted = ab1_synth.draw_profiles_1h(np.random.default_rng(37414), moved, law)
        for symbol in panel:
            assert np.array_equal(kept[symbol][0], shifted[symbol][0])
            assert np.array_equal(kept[symbol][1], shifted[symbol][1])


def test_10_plain_law_moments() -> None:
    days = 200
    coins = 3
    panel = _panel(37415, days=days, coins=coins)
    frames, buckets = ab1_synth.draw_profiles_1h(np.random.default_rng(37416), panel, "plain")
    shares = np.concatenate([buckets[s][0] / frames[s]["volume"].to_numpy()[:, None] for s in frames])
    count = days * 24 * coins
    assert shares.shape == (count, K)
    # Volume. The share of bucket k of one bar is g_k / sum(g) with g_k ~ Gamma(96 m_k), a Dirichlet(96 m) component:
    # mean m_k and variance m_k (1 - m_k) / (96 + 1) = m_k (1 - m_k) / 97. The bars are independent under the plain
    # law, so the mean over N = 14,400 bars has standard error sqrt(m (1 - m) / 97 / N) (at most 1.5e-4, for m about
    # 0.032). The band is 6 standard errors per bucket. Chance of a false failure: 48 buckets times 2e-9, below 1e-7.
    m = ab1_synth.volume_means(-1.0)
    standard_error = np.sqrt(m * (1.0 - m) / 97.0 / count)
    assert (np.abs(shares.mean(axis=0) - m) <= 6.0 * standard_error).all()

    # Taker share, bucket by bucket, over the bars where the volume bucket is above 0. The share is
    # clip(0.5 + 0.05 x_k + 0.10 e_k, 0, 1) with e_k standard normal and independent of the gammas: mean
    # 0.5 + 0.05 x_k and standard deviation 0.10 before the clip. The clip is at least 4.5 standard deviations away
    # (0.45 / 0.10 at x = +-1), which moves the mean by less than 1e-7, and the band adds 1e-6 for it. The standard
    # error is 0.10 / sqrt(N_k), N_k the bars with volume in the bucket, and the band is 6 standard errors. Chance of a
    # false failure: below 1e-7.
    x = ab1_synth.bucket_positions()
    taker_share_mean = np.empty(K)
    taker_count = np.empty(K)
    volume_all = np.concatenate([buckets[s][0] for s in frames])
    taker_all = np.concatenate([buckets[s][1] for s in frames])
    for k in range(K):
        has_volume = volume_all[:, k] > 0.0
        taker_count[k] = float(has_volume.sum())
        taker_share_mean[k] = float(np.mean(taker_all[has_volume, k] / volume_all[has_volume, k]))
    assert (taker_count > 0.99 * count).all()
    band = 6.0 * 0.10 / np.sqrt(taker_count) + 1e-6
    assert (np.abs(taker_share_mean - (0.5 + 0.05 * x)) <= band).all()


def _regime_statistics(panel: dict[str, pd.DataFrame], seed: int, law: str) -> tuple[float, float]:
    """Two variances across bars, pooled over the coins: the volume share of buckets 0 and 47 (averaged over the two),
    and the tilt estimator (mean taker share of buckets 24 to 47 minus that of buckets 0 to 23)."""
    frames, buckets = ab1_synth.draw_profiles_1h(np.random.default_rng(seed), panel, law)
    outer = []
    tilts = []
    for symbol, (volume_buckets, taker_buckets) in buckets.items():
        outer.append(volume_buckets[:, [0, K - 1]] / frames[symbol]["volume"].to_numpy()[:, None])
        with np.errstate(divide="ignore", invalid="ignore"):
            share = np.where(volume_buckets > 0.0, taker_buckets / volume_buckets, np.nan)
        tilts.append(np.nanmean(share[:, K // 2 :], axis=1) - np.nanmean(share[:, : K // 2], axis=1))
    outer_variance = float(np.mean(np.var(np.concatenate(outer), axis=0)))
    tilt_variance = float(np.nanvar(np.concatenate(tilts)))
    return outer_variance, tilt_variance


def test_11_persistent_law_moves_the_volume_place_and_the_tilt() -> None:
    # One panel of the default size (1,500 days, ten coins, 36,000 bars each), drawn under both laws with one seed.
    #
    # Volume share of the outer buckets. By the law of total variance, the variance across bars of the share of
    # bucket 0 is E[m_0(c) (1 - m_0(c))] / 97 + Var[m_0(c)]. Plain: c = -1 is constant, m_0 = 0.01223, so the variance
    # is 1.246e-4 (sd 0.0112). Persistent: c = -1 + 0.75 (z + v) with z standard normal and v in [-1, 1] with a mean of
    # about -0.2 (the log of a range over its trailing mean has a negative mean), so c has a mean of about -1.15 and
    # a standard deviation of about 0.85. With m_0 from its closed form (0.0066 at c = -2, 0.0122 at -1, 0.0208 at 0,
    # 0.0326 at +1), Var[m_0(c)] is about 3.6e-5 and the first term about 1.2e-4, so the persistent variance is about
    # 1.59e-4, a ratio of about 1.27 to the plain one. The sampling error of the persistent figure is that of a
    # variance of a regime process: ten coins of 36,000 bars with a half-life of 480 bars give about 520 independent
    # values, so a relative error of about 0.15 on the 3.6e-5 part, about 0.05 on the ratio. The requirement is only
    # that the persistent variance is LARGER than the plain one (a ratio above 1, more than 5 standard errors from
    # 1.27). It needs the mean of v to stay above about -0.5, and the figure -0.2 is a hand estimate, not a
    # measurement.
    #
    # Tilt. The estimator is tau times the difference of the mean positions of the two halves (24/47 minus -24/47 =
    # 1.0213) plus noise of variance 2 * 0.01 / 24 = 8.33e-4. Plain: tau is constant, so the variance is 8.33e-4 up to
    # the sampling error 0.24% (360,000 independent bars), and the test allows 3%. Persistent: tau has a variance of
    # about 8.8e-4 (0.05 times a log-normal with sigma 0.5, the cap at y = 2.77 lowers it by 4%), so the variance is
    # about 8.33e-4 + 1.043 * 8.8e-4 = 1.75e-3, a ratio of about 2.1. The relative error of the regime part (kurtosis of
    # the log-normal about 9, about 520 independent values) is about 0.13, so about 0.13 on the ratio. The requirement
    # is a ratio above 1.15, more than 7 standard errors from 2.1. That tau reaches its cap on some bar is NOT
    # asserted (the chance that y passes 2.77 on a bar is 0.0028, and whether some bar of the series does is likely but
    # not certain), the cap is tested in test 5.
    panel = _panel(37417, days=1500, coins=10)
    plain_volume, plain_tilt = _regime_statistics(panel, 37418, "plain")
    persistent_volume, persistent_tilt = _regime_statistics(panel, 37418, "persistent")
    assert persistent_volume > plain_volume
    assert plain_tilt == pytest.approx(0.02 / 24.0, rel=0.03)
    assert persistent_tilt > 1.15 * plain_tilt


def _manual_subranges(lows: np.ndarray, highs: np.ndarray) -> tuple[list[float], list[float]]:
    sub_low: list[float] = []
    sub_high: list[float] = []
    for low, high in zip(lows.tolist(), highs.tolist(), strict=True):
        ln_low = math.log(low)
        width = (math.log(high) - ln_low) / 48
        edges = [low]
        for k in range(1, 48):
            edges.append(min(max(math.exp(ln_low + k * width), low), high))
        edges.append(high)
        sub_low.extend(edges[:-1])
        sub_high.extend(edges[1:])
    return sub_low, sub_high


def test_12_coarse_profiles_4h_and_1d() -> None:
    panel = _panel(37419, days=50, coins=2)
    frames, buckets = ab1_synth.draw_profiles_1h(np.random.default_rng(37420), panel, "plain")
    panels = t1_synth.panels_for(frames)
    for interval, step in (("4h", FOUR_HOUR_MS), ("1d", DAY_MS)):
        per = step // HOUR_MS
        for symbol in frames:
            volume_1h, taker_1h = buckets[symbol]
            coarse = panels[interval][symbol]
            volume_c, taker_c = ab1_synth.coarse_profiles(frames[symbol], volume_1h, taker_1h, coarse, step)
            assert volume_c.shape == (len(coarse), K)
            assert taker_c.shape == (len(coarse), K)
            # Each 1h bucket is one sub-range inside the coarse range, and the builder shares a sub-range over the
            # coarse buckets with weights that sum to 1 (to 1e-15), so the coarse profile sums to the sum of the 1h
            # buckets of its bars within 1e-9 relative, with a wide margin.
            want_volume = volume_1h.reshape(len(coarse), per * K).sum(axis=1)
            want_taker = taker_1h.reshape(len(coarse), per * K).sum(axis=1)
            assert np.allclose(volume_c.sum(axis=1), want_volume, rtol=1e-9, atol=0.0)
            assert np.allclose(taker_c.sum(axis=1), want_taker, rtol=1e-9, atol=0.0)
            assert (taker_c <= volume_c * (1.0 + 1e-9)).all()
    # Directly: one 4h bar against `profile_from_subranges` on sub-ranges built here with the standard math functions.
    # The two builds can differ by one rounding of an exponential (1.1e-16 relative, so 2.2e-16 in log price per edge,
    # for two builds), which moves at most 2.2e-16 / w of a sub-range's volume into the next bucket, with w the log
    # width of a bucket. A 1h bar of this panel has a log range of at least 1e-4 or so, so w >= 2e-6 and the leak is
    # below 1e-10 of a sub-range volume, which is below 1e-10 of the coarse volume. The band is 1e-10 of the coarse
    # volume.
    volume_1h, taker_1h = buckets["BTCUSDT"]
    frame = frames["BTCUSDT"]
    coarse = panels["4h"]["BTCUSDT"]
    index = 3
    rows = slice(4 * index, 4 * index + 4)
    sub_low, sub_high = _manual_subranges(frame["low"].to_numpy()[rows], frame["high"].to_numpy()[rows])
    direct_volume, direct_taker = ab1_profile.profile_from_subranges(
        sub_low,
        sub_high,
        volume_1h[rows].reshape(-1),
        taker_1h[rows].reshape(-1),
        float(coarse["low"].iloc[index]),
        float(coarse["high"].iloc[index]),
    )
    volume_c, taker_c = ab1_synth.coarse_profiles(frame, volume_1h, taker_1h, coarse, FOUR_HOUR_MS)
    total = float(direct_volume.sum())
    assert (np.abs(volume_c[index] - direct_volume) <= 1e-10 * total).all()
    assert (np.abs(taker_c[index] - direct_taker) <= 1e-10 * total).all()


def test_12b_four_equal_ranges_give_the_sum_of_their_profiles() -> None:
    # Four 1h bars with the same low 1.0 and high exp(0.48): ln L = 0, w = 0.48 / 48 = 0.01. Sub-range k of each hour
    # is [exp(0.01 k), exp(0.01 (k + 1))], and bucket k of the coarse bar (the same range) is the same interval up to
    # the rounding of one exponential and one logarithm (about 3e-16 in log price per edge). So at most 6e-16 / 0.01 =
    # 6e-14 of a sub-range volume leaks into a neighbour bucket. A 1h bucket holds at most 1.5, so a coarse bucket
    # differs from the sum of the four 1h buckets by at most 4 * 2 * 6e-14 * 1.5 = 7.2e-13, while the band is 1e-12 of
    # the coarse volume (sum of 192 values above 0.5, so above 96): 9.6e-11, more than a hundred times larger.
    rng = np.random.default_rng(37421)
    start = 100 * FOUR_HOUR_MS
    low = 1.0
    high = math.exp(0.48)
    hours = start + HOUR_MS * np.arange(4, dtype=np.int64)
    frame_1h = pd.DataFrame({"openTime": hours, "high": np.full(4, high), "low": np.full(4, low)})
    coarse = pd.DataFrame({"openTime": np.array([start], dtype=np.int64), "high": [high], "low": [low]})
    volume = rng.random((4, K)) + 0.5
    taker = volume * rng.random((4, K))
    volume_c, taker_c = ab1_synth.coarse_profiles(frame_1h, volume, taker, coarse, FOUR_HOUR_MS)
    band = 1e-12 * float(volume.sum())
    assert (np.abs(volume_c[0] - volume.sum(axis=0)) <= band).all()
    assert (np.abs(taker_c[0] - taker.sum(axis=0)) <= band).all()

    # A missing 1h bar (three instead of four), a step that is not a whole number of hours, a bar without a range, and a
    # coarse bar that is not made of these 1h bars all raise.
    with pytest.raises(ValueError):
        ab1_synth.coarse_profiles(frame_1h.iloc[[0, 1, 3]], volume[[0, 1, 3]], taker[[0, 1, 3]], coarse, FOUR_HOUR_MS)
    with pytest.raises(ValueError):
        ab1_synth.coarse_profiles(frame_1h, volume, taker, coarse, FOUR_HOUR_MS + 1)
    with pytest.raises(ValueError):
        ab1_synth.coarse_profiles(frame_1h, volume, taker, coarse, True)
    flat = frame_1h.copy()
    flat.loc[2, "high"] = low
    with pytest.raises(ValueError):
        ab1_synth.coarse_profiles(flat, volume, taker, coarse, FOUR_HOUR_MS)
    wide = coarse.copy()
    wide["high"] = high * 1.1
    with pytest.raises(ValueError):
        ab1_synth.coarse_profiles(frame_1h, volume, taker, wide, FOUR_HOUR_MS)
    with pytest.raises(ValueError):
        ab1_synth.coarse_profiles(frame_1h, volume[:3], taker[:3], coarse, FOUR_HOUR_MS)


def test_13_draw_flags() -> None:
    flags = ab1_synth.draw_flags(np.random.default_rng(37422), 30, 4)
    assert flags.shape == (30, 4)
    assert flags.dtype == np.bool_
    # Exactly one `random((n_bars, coins))` call: the generator is in the same state as a twin that made that call.
    rng = np.random.default_rng(37423)
    twin = np.random.default_rng(37423)
    drawn = ab1_synth.draw_flags(rng, 40, 5)
    expected = twin.random((40, 5))
    assert np.array_equal(drawn, expected < ab1_synth.UNUSABLE_SHARE)
    assert rng.bit_generator.state == twin.bit_generator.state
    # The share of True over 400,000 draws is Binomial(400,000, 0.05) / 400,000: standard error
    # sqrt(0.05 * 0.95 / 400,000) = 3.45e-4. The band is 6 standard errors (2.1e-3), a false failure below 1e-8.
    big = ab1_synth.draw_flags(np.random.default_rng(37424), 40_000, 10)
    assert big.shape == (40_000, 10)
    standard_error = math.sqrt(0.05 * 0.95 / 400_000)
    assert abs(float(big.mean()) - 0.05) <= 6.0 * standard_error
    with pytest.raises(ValueError):
        ab1_synth.draw_flags(np.random.default_rng(37425), 0, 3)
    with pytest.raises(ValueError):
        ab1_synth.draw_flags(np.random.default_rng(37425), 3, True)


def test_14_as_profiles() -> None:
    rng = np.random.default_rng(37426)
    volume = rng.random((50, K)) + 0.1
    taker = volume * rng.random((50, K))
    flagged = np.zeros(50, dtype=bool)
    flagged[[0, 3, 17, 18, 49]] = True
    volume_before = volume.copy()
    taker_before = taker.copy()
    flagged_before = flagged.copy()
    out = ab1_synth.as_profiles(volume, taker, flagged)
    assert isinstance(out, ab1_profile.Profiles)
    # NaN rows exactly where flagged, the other rows equal to the input.
    assert (np.isnan(out.volume).all(axis=1) == flagged).all()
    assert (np.isnan(out.volume).any(axis=1) == flagged).all()
    assert (np.isnan(out.taker).all(axis=1) == flagged).all()
    assert (np.isnan(out.taker).any(axis=1) == flagged).all()
    assert np.array_equal(out.volume[~flagged], volume[~flagged])
    assert np.array_equal(out.taker[~flagged], taker[~flagged])
    assert out.usable.dtype == np.bool_
    assert np.array_equal(out.usable, ~flagged)
    assert out.reason.dtype == np.int8
    assert (out.reason[~flagged] == -1).all()
    assert (out.reason[flagged] == ab1_synth.FLAGGED_REASON).all()
    assert ab1_synth.FLAGGED_REASON < len(ab1_profile.REASONS)
    # New arrays, inputs untouched.
    assert np.array_equal(volume, volume_before)
    assert np.array_equal(taker, taker_before)
    assert np.array_equal(flagged, flagged_before)
    assert not np.shares_memory(out.volume, volume)
    assert not np.shares_memory(out.taker, taker)
    with pytest.raises(ValueError):
        ab1_synth.as_profiles(volume, taker, flagged.astype(np.int64))
    with pytest.raises(ValueError):
        ab1_synth.as_profiles(volume, taker, flagged[:-1])
    with pytest.raises(ValueError):
        ab1_synth.as_profiles(volume[:, :-1], taker[:, :-1], flagged)


def test_15_streams() -> None:
    seed = 37430
    kind_code = 2
    panel = 7
    first = {
        "bars": ab1_synth.bars_rng(seed, kind_code, panel).random(),
        "profiles": ab1_synth.profile_rng(seed, kind_code, panel).random(),
        "flags0": ab1_synth.flag_rng(seed, kind_code, panel, 0).random(),
        "flags1": ab1_synth.flag_rng(seed, kind_code, panel, 1).random(),
        "flags2": ab1_synth.flag_rng(seed, kind_code, panel, 2).random(),
    }
    # Five streams, five different first draws (a collision of two 53-bit uniforms has probability about 1e-15).
    assert len(set(first.values())) == 5
    assert first["bars"] == np.random.default_rng([seed, kind_code, panel, 0]).random()
    assert first["profiles"] == np.random.default_rng([seed, kind_code, panel, 1]).random()
    for code in (0, 1, 2):
        assert first[f"flags{code}"] == np.random.default_rng([seed, kind_code, panel, 2, code]).random()
    assert ab1_synth.bars_rng(np.int64(seed), np.int64(kind_code), np.int64(panel)).random() == first["bars"]
    for bad in (True, False, -1, 1.5, "3", None, np.bool_(True)):
        with pytest.raises(ValueError):
            ab1_synth.bars_rng(bad, kind_code, panel)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            ab1_synth.profile_rng(seed, bad, panel)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            ab1_synth.flag_rng(seed, kind_code, panel, bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        ab1_synth.flag_rng(seed, kind_code, -1, 0)


def test_16_source_reads_no_file_and_holds_no_registered_seed() -> None:
    source = inspect.getsource(ab1_synth)
    for token in ("open(", "zipfile", "pulls", "pathlib", "import os", "import csv", "requests", "urllib"):
        assert token not in source
    # The registered seeds are built from parts here so that this file holds none of them either.
    registered = [str(20_270_200 + d) for d in (11, 12, 13, 14)] + [str(515_180 + d) for d in (1, 2, 3)]
    for literal in registered:
        assert literal not in source
    assert ab1_synth.__doc__ is not None
    assert ab1_synth.__doc__.startswith("SANDBOX, exploration, no claim")
    assert ab1_synth.K == 48
    assert ab1_synth.LAWS == ("plain", "persistent")
