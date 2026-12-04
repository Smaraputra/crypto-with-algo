"""Tests for sandbox.t1_synth, the synthetic 1h panels of the calibration of study T1.

Everything is synthetic. The statistics run on long panels drawn here from fixed test seeds (not the seed of the
registered calibration, which this module does not hold), so a run is deterministic. Each tolerance is stated where it
is used. The innovations are Student t(4), whose fourth moment is infinite, so the sample moments of squared returns
converge slowly and the checks of those use the tolerances written below, found by running other seeds.
"""

from __future__ import annotations

import functools
import math

import numpy as np
import pandas as pd
import pytest
from scipy import stats

from sandbox import surrogates, synth, t1_synth
from sandbox.bars import BAR_COLUMNS, DAY_MS, resample
from sandbox.costs import COIN_SLIPPAGE_BPS
from sandbox.studies import t1_time_series

TEST_SEED = 4_242_001
LONG_DAYS = 5_000
HOUR_MS = 3_600_000


@functools.cache
def _long_panel(kind: int, setting: int = 1) -> dict[str, pd.DataFrame]:
    return t1_synth.make_panel(t1_synth.panel_rng(TEST_SEED, kind, 0), kind, setting, days=LONG_DAYS)


@functools.cache
def _short_panel(kind: int = 0, setting: int = 1, panel: int = 0) -> dict[str, pd.DataFrame]:
    return t1_synth.make_panel(t1_synth.panel_rng(TEST_SEED, kind, panel), kind, setting, days=60)


def _log_returns(panel: dict[str, pd.DataFrame]) -> np.ndarray:
    """Hourly log returns, bars by coins, the first against the first open."""
    out = []
    for frame in panel.values():
        close = frame["close"].to_numpy()
        out.append(np.diff(np.log(close), prepend=np.log(frame["open"].to_numpy()[0])))
    return np.stack(out, axis=1)


def _excursions(frame: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """`(up, down)` of every bar: log(high / max(open, close)) and -log(low / min(open, close))."""
    o, h, lo, c = (frame[name].to_numpy() for name in ("open", "high", "low", "close"))
    return np.log(h / np.maximum(o, c)), -np.log(lo / np.minimum(o, c))


def test_signal_coins_are_the_studys_and_the_costed_ones() -> None:
    assert t1_synth.SIGNAL_COINS == t1_time_series.SIGNAL_COINS
    assert set(t1_synth.SIGNAL_COINS) == set(COIN_SLIPPAGE_BPS)


def test_the_panel_has_the_study_frame_format() -> None:
    panel = _short_panel()
    assert tuple(panel) == t1_synth.SIGNAL_COINS
    for frame in panel.values():
        assert list(frame.columns) == list(BAR_COLUMNS)
        assert len(frame) == 60 * 24
        assert frame["openTime"].dtype == np.int64
        for name in BAR_COLUMNS[1:]:
            assert frame[name].dtype == np.float64
            assert np.isfinite(frame[name].to_numpy()).all()
        for name in ("open", "high", "low", "close", "volume", "quoteVolume", "trades", "takerBuyVolume"):
            assert (frame[name] > 0).all()


def test_no_gaps_and_the_first_bar_is_at_the_epoch() -> None:
    for frame in _short_panel().values():
        times = frame["openTime"].to_numpy()
        assert times[0] == t1_synth.PANEL_START_MS
        assert t1_synth.PANEL_START_MS == 18_262 * DAY_MS
        assert (np.diff(times) == HOUR_MS).all()


def test_the_first_open_is_100_and_each_open_is_the_previous_close() -> None:
    for frame in _short_panel().values():
        assert frame["open"].iloc[0] == 100.0
        assert (frame["open"].to_numpy()[1:] == frame["close"].to_numpy()[:-1]).all()


def test_high_and_low_contain_open_and_close_on_every_bar() -> None:
    for kind in (0, 1, 2):
        for frame in _short_panel(kind).values():
            o, h, lo, c = (frame[name].to_numpy() for name in ("open", "high", "low", "close"))
            assert (h >= np.maximum(o, c)).all()
            assert (lo <= np.minimum(o, c)).all()
            assert (lo > 0).all()


def test_reproducible_from_the_stream_and_not_from_another() -> None:
    a = t1_synth.make_panel(t1_synth.panel_rng(TEST_SEED, 0, 3), 0, 1, days=10)
    b = t1_synth.make_panel(t1_synth.panel_rng(TEST_SEED, 0, 3), 0, 1, days=10)
    other_panel = t1_synth.make_panel(t1_synth.panel_rng(TEST_SEED, 0, 4), 0, 1, days=10)
    other_kind = t1_synth.make_panel(t1_synth.panel_rng(TEST_SEED, 1, 3), 1, 1, days=10)
    for symbol in a:
        pd.testing.assert_frame_equal(a[symbol], b[symbol], check_exact=True)
        assert not np.array_equal(a[symbol]["close"], other_panel[symbol]["close"])
        assert not np.array_equal(a[symbol]["close"], other_kind[symbol]["close"])


def test_the_stream_is_seed_kind_panel_and_the_setting_is_not_in_it() -> None:
    expected = np.random.default_rng([11, 2, 5]).random(4)
    assert np.array_equal(t1_synth.panel_rng(11, 2, 5).random(4), expected)
    # The same stream with another setting draws the same innovations: only the constants differ.
    one = t1_synth.make_panel(t1_synth.panel_rng(11, 0, 0), 0, 1, days=5, coins=2)
    two = t1_synth.make_panel(t1_synth.panel_rng(11, 0, 0), 0, 2, days=5, coins=2)
    assert not np.array_equal(one["BTCUSDT"]["close"], two["BTCUSDT"]["close"])
    # Kind 0 and kind 1 on the same generator differ by exactly the drift in the log return.
    zero = t1_synth.make_panel(t1_synth.panel_rng(11, 0, 0), 0, 1, days=5, coins=2)
    drift = t1_synth.make_panel(t1_synth.panel_rng(11, 0, 0), 1, 1, days=5, coins=2)
    gap = np.log(drift["BTCUSDT"]["close"].to_numpy() / zero["BTCUSDT"]["close"].to_numpy())
    assert np.allclose(gap, t1_synth.DAILY_DRIFT / 24 * np.arange(1, 5 * 24 + 1), rtol=1e-9)


def test_arguments_are_checked() -> None:
    rng = t1_synth.panel_rng(1, 0, 0)
    with pytest.raises(ValueError):
        t1_synth.make_panel(rng, 3, 1, days=2)
    with pytest.raises(ValueError):
        t1_synth.make_panel(rng, 0, 3, days=2)
    with pytest.raises(ValueError):
        t1_synth.make_panel(rng, 0, 1, days=0)
    with pytest.raises(ValueError):
        t1_synth.make_panel(rng, 0, 1, days=2, coins=11)
    with pytest.raises(TypeError):
        t1_synth.make_panel(1, 0, 1, days=2)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        t1_synth.panel_rng(1, 7, 0)
    with pytest.raises(ValueError):
        t1_synth.persistence(0)
    with pytest.raises(ValueError):
        t1_synth.panels_for({})


def test_default_shape_is_1500_days_of_ten_coins() -> None:
    panel = t1_synth.make_panel(t1_synth.panel_rng(TEST_SEED, 0, 9), 0, 1)
    assert len(panel) == 10
    assert all(len(frame) == 1_500 * 24 for frame in panel.values())


def test_the_4h_and_1d_panels_are_the_resample_of_the_1h_panel() -> None:
    panel = _short_panel(1)
    built = t1_synth.panels_for(panel)
    assert tuple(built) == ("1h", "4h", "1d")
    for symbol, frame in panel.items():
        assert built["1h"][symbol] is panel[symbol]
        for interval, ratio in (("4h", 4), ("1d", 24)):
            expect, dropped = resample(frame, "1h", interval)
            assert dropped == 0
            pd.testing.assert_frame_equal(built[interval][symbol], expect, check_exact=True)
            n = len(frame) // ratio
            assert len(built[interval][symbol]) == n
            # The OHLC identities, computed apart from `resample`.
            grid = {name: frame[name].to_numpy().reshape(n, ratio) for name in BAR_COLUMNS}
            out = built[interval][symbol]
            assert (out["open"].to_numpy() == grid["open"][:, 0]).all()
            assert (out["close"].to_numpy() == grid["close"][:, -1]).all()
            assert (out["high"].to_numpy() == grid["high"].max(axis=1)).all()
            assert (out["low"].to_numpy() == grid["low"].min(axis=1)).all()
            assert np.allclose(out["volume"].to_numpy(), grid["volume"].sum(axis=1))
            assert out["openTime"].iloc[0] == t1_synth.PANEL_START_MS
            assert (np.diff(out["openTime"].to_numpy()) == ratio * HOUR_MS).all()
            o, h, lo, c = (out[name].to_numpy() for name in ("open", "high", "low", "close"))
            assert (h >= np.maximum(o, c)).all() and (lo <= np.minimum(o, c)).all()


def test_panels_for_refuses_an_incomplete_bucket() -> None:
    panel = {symbol: frame.iloc[1:].reset_index(drop=True) for symbol, frame in _short_panel().items()}
    with pytest.raises(ValueError, match="incomplete"):
        t1_synth.panels_for(panel)


def test_the_hour_pattern_has_mean_square_one_and_peaks_at_14() -> None:
    pattern = t1_synth.hour_pattern()
    assert pattern.shape == (24,)
    assert math.isclose(float(np.mean(pattern**2)), 1.0, rel_tol=0, abs_tol=1e-12)
    assert int(np.argmax(pattern)) == t1_synth.PATTERN_PEAK_HOUR
    assert int(np.argmin(pattern)) == (t1_synth.PATTERN_PEAK_HOUR + 12) % 24
    expect = 1.0 + t1_synth.PATTERN_AMPLITUDE * np.cos(2 * math.pi * (np.arange(24) - 14) / 24)
    assert np.allclose(pattern**2, expect)


def test_the_unit_t4_innovations_have_variance_one() -> None:
    e = t1_synth.unit_t4(np.random.default_rng(TEST_SEED), 2_000_000)
    # The fourth moment is infinite, so the sample variance has a heavy-tailed error: 5% tolerance, found on 5 seeds.
    assert abs(float(e.var()) - 1.0) < 0.05
    assert abs(float(e.mean())) < 0.01


def test_the_squared_innovation_and_the_squared_return_have_mean_about_one() -> None:
    e = t1_synth.unit_t4(t1_synth.panel_rng(TEST_SEED, 0, 0), (t1_synth.BURN_IN + LONG_DAYS * 24, 10))
    assert abs(float(np.mean(e[t1_synth.BURN_IN :] ** 2)) - 1.0) < 0.05
    # The hourly log return over its model variance sigma_h^2 (1 + beta^2) (the jumps add 3%). The variance recursion
    # has a heavy-tailed stationary law, so its sample mean over 5,000 days runs from 0.75 to 1.5 of the model value
    # across seeds. The band is 0.5 to 2.0, wide on purpose and documented here: the exact mean of the squared
    # innovation is the sharp check above.
    for kind in (0, 1, 2):
        r = _log_returns(_long_panel(kind))
        ratio = float(np.mean(r**2)) / (t1_synth.SIGMA_H**2 * (1 + t1_synth.BETA**2))
        assert 0.5 < ratio < 2.0, (kind, ratio)


def test_the_variance_has_mean_one_by_its_conditional_mean() -> None:
    # E[h_t | h_{t-1}] = (1 - P) + P h_{t-1}, from E[a e^2 + b] = P. Checked in bins of h_{t-1}, with the sample mean of
    # the bin (the law of h is heavy tailed, so the mean of all of it is not tested): 3% of the expected value.
    rng = t1_synth.panel_rng(TEST_SEED, 0, 1)
    e = t1_synth.unit_t4(rng, (t1_synth.BURN_IN + LONG_DAYS * 24, 10))
    for kind in (0, 2):
        for setting in (1, 2):
            h = t1_synth.variance_path(e, kind, setting)[t1_synth.BURN_IN :]
            p = t1_synth.persistence(setting)
            x, y = h[:-1].ravel(), h[1:].ravel()
            for lo, hi in ((0.5, 0.8), (0.8, 1.2), (1.2, 2.0), (2.0, 4.0)):
                inside = (x >= lo) & (x < hi)
                assert inside.sum() > 10_000
                expected = (1 - p) + p * float(x[inside].mean())
                assert abs(float(y[inside].mean()) - expected) < 0.03 * expected, (kind, setting, lo)


def test_the_coefficients_hold_the_stated_persistence() -> None:
    for setting, half_life in ((1, 240), (2, 120)):
        p = t1_synth.persistence(setting)
        assert math.isclose(p**half_life, 0.5, rel_tol=1e-12)
        for kind in (0, 1):
            a, g, b = t1_synth.variance_coefficients(kind, setting)
            assert (a, g) == (t1_synth.GARCH_A, 0.0)
            assert math.isclose(a + b, p, rel_tol=1e-12)
        a, g, b = t1_synth.variance_coefficients(2, setting)
        assert (a, g) == (t1_synth.GJR_A, t1_synth.GJR_G)
        assert math.isclose(a + g / 2 + b, p, rel_tol=1e-12)
        assert b > 0


def _rank_acf(x: np.ndarray, lag: int) -> float:
    ranks = np.apply_along_axis(stats.rankdata, 0, x)
    ranks = ranks - ranks.mean(axis=0)
    return float((ranks[lag:] * ranks[:-lag]).sum() / (ranks * ranks).sum())


def test_the_memory_of_the_squared_returns_follows_the_half_life() -> None:
    # The sample autocorrelation of squared returns is not a usable estimator here: the innovations are t(4), so the
    # fourth moment is infinite and it reads about 0 at every lag. The rank autocorrelation is used instead (same
    # innovations for both settings, so the comparison is paired). Tolerances, found on other seeds: the rank ACF of
    # the variance at 240 bars is 0.16 to 0.18 for setting 1 and 0.09 to 0.10 for setting 2, and it is 0.82 and 0.77 at
    # 24 bars. The rank ACF of the squared return is about 0.13 at 24 bars and 0.03 against 0.015 at 240 bars.
    e = t1_synth.unit_t4(t1_synth.panel_rng(TEST_SEED, 0, 2), (t1_synth.BURN_IN + LONG_DAYS * 24, 10))
    r2 = {}
    h = {}
    for setting in (1, 2):
        h[setting] = t1_synth.variance_path(e, 0, setting)[t1_synth.BURN_IN :]
        r2[setting] = e[t1_synth.BURN_IN :] ** 2 * h[setting]
    assert _rank_acf(h[1], 24) > 0.75 and _rank_acf(h[2], 24) > 0.70
    assert _rank_acf(h[1], 240) > _rank_acf(h[2], 240) + 0.04
    assert 0.10 < _rank_acf(h[1], 240) < 0.25
    assert 0.03 < _rank_acf(h[2], 240) < 0.15
    assert _rank_acf(h[1], 24) > _rank_acf(h[1], 240) > _rank_acf(h[1], 480) > -0.01
    assert _rank_acf(r2[1], 24) > 0.08
    assert _rank_acf(r2[1], 240) > _rank_acf(r2[2], 240) + 0.005
    # The memory is longer than ten days at setting 1: the squared return still correlates at 240 bars.
    assert _rank_acf(r2[1], 240) > 0.015


def test_the_mean_log_return_is_zero_in_kind_0_and_a_tenth_of_a_percent_a_day_in_kind_1() -> None:
    # Per coin the daily mean log return has standard error about 0.0005 over 5,000 days, and 0.00028 for the mean of
    # the ten coins (the common factor is shared). Held to 4 standard errors, the standard error taken from the series
    # of daily means itself.
    for kind, target in ((0, 0.0), (1, t1_synth.DAILY_DRIFT), (2, 0.0)):
        r = _log_returns(_long_panel(kind))
        daily = r.reshape(LONG_DAYS, 24, 10).sum(axis=1)
        combined = daily.mean(axis=1)
        se = float(combined.std(ddof=1) / math.sqrt(LONG_DAYS))
        assert abs(float(combined.mean()) - target) < 4 * se, (kind, float(combined.mean()), se)
        for j in range(10):
            coin_se = float(daily[:, j].std(ddof=1) / math.sqrt(LONG_DAYS))
            assert abs(float(daily[:, j].mean()) - target) < 4 * coin_se, (kind, j)


def test_the_asymmetric_kind_has_a_negative_response_and_the_symmetric_kinds_none() -> None:
    # The rank correlation of e_{t-1} with the one-step variance ratio h_t / h_{t-1}: 0 within 0.005 for the GARCH
    # kinds (the response is in e^2), and below -0.1 for GJR (-0.20 on the first seeds).
    e = t1_synth.unit_t4(t1_synth.panel_rng(TEST_SEED, 0, 3), (t1_synth.BURN_IN + 120_000, 10))
    for kind, check in (
        (0, lambda rho: abs(rho) < 0.005),
        (1, lambda rho: abs(rho) < 0.005),
        (2, lambda rho: rho < -0.1),
    ):
        h = t1_synth.variance_path(e, kind, 1)[t1_synth.BURN_IN :]
        shock = e[t1_synth.BURN_IN :]
        rho = float(stats.spearmanr(shock[:-1].ravel(), (h[1:] / h[:-1]).ravel())[0])
        assert check(rho), (kind, rho)


def test_the_common_factor_sets_the_cross_coin_correlation() -> None:
    # beta^2 sigma_f^2 / (beta^2 sigma_f^2 + sigma_h^2) = 0.2647, a little lower with the jumps (3% of the
    # idiosyncratic variance). The sample value moves with the volatility episodes of the panel (0.26 to 0.35 on 9
    # other seeds), so the tolerance is 0.12, wide and documented.
    expected = t1_synth.BETA**2 * t1_synth.SIGMA_F**2 / (t1_synth.BETA**2 * t1_synth.SIGMA_F**2 + t1_synth.SIGMA_H**2)
    for kind in (0, 1, 2):
        corr = np.corrcoef(_log_returns(_long_panel(kind)).T)
        mean_corr = float(corr[~np.eye(10, dtype=bool)].mean())
        assert abs(mean_corr - expected) < 0.12, (kind, mean_corr)


def test_the_hour_of_day_pattern_shows_in_the_returns() -> None:
    # The mean absolute return by hour (the squared return is too heavy tailed to rank hours): the idiosyncratic part
    # follows the pattern and the factor part is flat, so the busiest hour is one of the hours around 14 UTC and the
    # busiest hour is clearly above the quietest one, without exceeding the pattern's own ratio sqrt(1.4 / 0.6) = 1.53
    # by more than the noise (bound 1.6 x that).
    r = _log_returns(_long_panel(0))
    hourly = np.abs(r).reshape(LONG_DAYS, 24, 10).mean(axis=(0, 2))
    assert int(np.argmax(hourly)) in {12, 13, 14, 15, 16}
    ratio = float(hourly.max() / hourly.min())
    assert 1.1 < ratio < 1.6 * math.sqrt((1 + t1_synth.PATTERN_AMPLITUDE) / (1 - t1_synth.PATTERN_AMPLITUDE))
    # The quietest hour is on the far side of the day, 12 hours from the peak, give or take two.
    assert int(np.argmin(hourly)) in {0, 1, 2, 3, 4}


def test_the_jumps_are_rare_and_sign_symmetric() -> None:
    r = _log_returns(_long_panel(0))
    scale = t1_synth.SIGMA_H
    big = np.abs(r) > 8 * scale
    # About one jump a month per coin: 0.0005 x 120,000 bars = 60 jumps of 5 s (1 to 2) per coin, of which most exceed
    # 8 sigma_h only in busy variance states, so the test only needs both signs present and balanced overall.
    pos = int((r > 8 * scale).sum())
    neg = int((r < -8 * scale).sum())
    assert big.sum() > 50
    assert abs(pos - neg) < 6 * math.sqrt(pos + neg)


def test_the_excursion_law_is_symmetric_in_up_and_down() -> None:
    # The two excursions are independent and identically distributed by construction: the means match and a two-sample
    # Kolmogorov-Smirnov test does not reject at 0.001.
    up_all, down_all = [], []
    for frame in _long_panel(0).values():
        up, down = _excursions(frame)
        up_all.append(up)
        down_all.append(down)
    up, down = np.concatenate(up_all), np.concatenate(down_all)
    assert (up >= 0).all() and (down >= 0).all()
    assert abs(float(up.mean()) - float(down.mean())) < 0.02 * float(up.mean())
    assert stats.ks_2samp(up, down).pvalue > 0.001


def test_the_excursion_size_follows_the_bar_volatility() -> None:
    # |normal| with sd EXCURSION_RATIO s_it, mean sd sqrt(2/pi): the mean excursion over the mean s_it of a busy hour
    # against a quiet one, and in the panel as a whole 0.1818 x 0.0061 x sqrt(2/pi) = 0.00088 at the mean volatility.
    up, down = [], []
    for frame in _long_panel(0).values():
        u, d = _excursions(frame)
        up.append(u)
        down.append(d)
    mean_excursion = float(np.concatenate(up + down).mean())
    expected = t1_synth.EXCURSION_RATIO * t1_synth.SIGMA_H * math.sqrt(2 / math.pi)
    # The mean of sqrt(h) is below 1 (h has a heavy tail with a median of 0.35 on this seed), so a one-sided range.
    assert 0.4 * expected < mean_excursion < 1.2 * expected
    assert math.isclose(t1_synth.EXCURSION_RATIO, synth.EXCURSION_SD / 0.055, rel_tol=1e-12)


def test_the_sign_mirror_swaps_the_two_excursions_so_the_law_is_unchanged() -> None:
    panel = _short_panel(0)
    mirrored = surrogates.joint_sign_surrogates(panel, HOUR_MS, np.random.default_rng(TEST_SEED))
    flipped_total = 0
    kept_total = 0
    for symbol, frame in panel.items():
        up, down = _excursions(frame)
        up_m, down_m = _excursions(mirrored[symbol])
        # Per bar, either the pair is unchanged or the two are swapped.
        same = np.isclose(up_m, up, atol=1e-9) & np.isclose(down_m, down, atol=1e-9)
        swapped = np.isclose(up_m, down, atol=1e-9) & np.isclose(down_m, up, atol=1e-9)
        assert (same | swapped).all()
        flipped_total += int((swapped & ~same).sum())
        kept_total += int((same & ~swapped).sum())
    # Both happen on a 60-day panel (a random sign per hour of the calendar), so the identity is exercised both ways.
    assert flipped_total > 1_000 and kept_total > 1_000


def test_the_sign_mirror_keeps_the_pooled_excursion_distribution() -> None:
    panel = _short_panel(1, 2)
    mirrored = surrogates.joint_sign_surrogates(panel, HOUR_MS, np.random.default_rng(TEST_SEED + 1))
    for column in (0, 1):
        before = np.concatenate([_excursions(frame)[column] for frame in panel.values()])
        pooled_before = np.concatenate([_excursions(frame)[0] for frame in panel.values()] + [before])
        after = np.concatenate([_excursions(frame)[column] for frame in mirrored.values()])
        assert stats.ks_2samp(after, pooled_before).pvalue > 0.001


def test_the_synth_draw_form_is_not_mirror_invariant_but_the_log_form_is() -> None:
    # The reason for the log-space excursions: with high = max (1 + u) and low = min (1 - d), the mirror turns the
    # downward excursion d into the upward one 1 / (1 - d) - 1, which is not |normal| in law.
    rng = np.random.default_rng(TEST_SEED)
    u = np.abs(rng.normal(0.0, 0.01, 400_000))
    d = np.abs(rng.normal(0.0, 0.01, 400_000))
    mirrored_up = 1.0 / (1.0 - d) - 1.0
    assert stats.ks_2samp(mirrored_up, u).pvalue < 1e-3
    assert stats.ks_2samp(np.exp(d) - 1.0, np.exp(u) - 1.0).pvalue > 1e-3


def test_four_hour_and_daily_volatility_clusters_across_timeframes() -> None:
    # One volatility process serves all three timeframes: the daily absolute return follows the same episodes as the
    # hourly squared return, a positive rank correlation between the day's sum of squared hourly returns and the
    # square of the day's return.
    built = t1_synth.panels_for(_short_panel(0))
    hourly = _log_returns(_short_panel(0)).reshape(60, 24, 10)
    daily_rv = (hourly**2).sum(axis=1)
    daily_close = np.stack([np.log(built["1d"][s]["close"].to_numpy()) for s in built["1d"]], axis=1)
    daily_ret = np.diff(daily_close, prepend=np.log(100.0), axis=0)
    rho = float(stats.spearmanr(daily_rv.ravel(), (daily_ret**2).ravel())[0])
    # 600 pairs; 0.26 to 0.4 on other seeds, so the bound is 0.1.
    assert rho > 0.1
