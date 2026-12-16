"""Tests for sandbox.ab1_profile, AB1's intrabar profile. SANDBOX, exploration, no claim.

Every array is built here with `numpy.random.default_rng(seed)` (seeds 37,000 to 37,099 only) or by hand. No test reads
a pull, an export or any file. Expected numbers are worked by hand in the comment next to them.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass

import numpy as np
import pandas as pd
import pytest

from sandbox import ab1_profile, pulls
from sandbox.ab1_profile import (
    REASONS,
    K,
    Profiles,
    _bucket_index,
    beyond,
    beyond_many,
    build_profiles,
    load_minutes,
    mirror,
    profile_from_subranges,
)
from sandbox.bars import BAR_COLUMNS

MIN = 60_000
HOUR_MS = 3_600_000
FOUR_HOUR_MS = 14_400_000
DAY_MS = 86_400_000
T0 = 1_500_000_000_000
LOW1 = 1.0
HIGH1 = float(np.exp(4.8))  # ln H = 4.8, so w = 4.8 / 48 = 0.1 (up to one rounding), bucket k = [0.1 k, 0.1 (k + 1)]


def _frame(
    time: np.ndarray,
    open_: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    volume: np.ndarray,
    taker: np.ndarray,
) -> pd.DataFrame:
    volume = np.asarray(volume, dtype=np.float64)
    return pd.DataFrame(
        {
            "openTime": np.asarray(time, dtype=np.int64),
            "open": np.asarray(open_, dtype=np.float64),
            "high": np.asarray(high, dtype=np.float64),
            "low": np.asarray(low, dtype=np.float64),
            "close": np.asarray(close, dtype=np.float64),
            "volume": volume,
            "quoteVolume": volume * 100.0,
            "trades": np.ones(len(volume), dtype=np.float64),
            "takerBuyVolume": np.asarray(taker, dtype=np.float64),
        }
    )[list(BAR_COLUMNS)]


def _five() -> pd.DataFrame:
    """One five-minute bar: highs 101 102 103 102 101, lows 99 98 97 98 99, volumes 1 2 3 4 5 (sum 15), takers half of
    each volume. The bar is high 103, low 97, volume 15."""
    return _frame(
        T0 + np.arange(5) * MIN,
        np.full(5, 100.0),
        np.array([101.0, 102.0, 103.0, 102.0, 101.0]),
        np.array([99.0, 98.0, 97.0, 98.0, 99.0]),
        np.full(5, 100.0),
        np.array([1.0, 2.0, 3.0, 4.0, 5.0]),
        np.array([0.5, 1.0, 1.5, 2.0, 2.5]),
    )


def _run5(minutes: pd.DataFrame, high: float = 103.0, low: float = 97.0, volume: float = 15.0) -> Profiles:
    return build_profiles(np.array([T0]), np.array([high]), np.array([low]), np.array([volume]), 5 * MIN, minutes)


def _why(profiles: Profiles) -> str | None:
    """The reason of bar 0 by name, None if usable."""
    return None if bool(profiles.usable[0]) else REASONS[int(profiles.reason[0])]


@dataclass(frozen=True)
class _Coin:
    bar_time: np.ndarray
    bar_high: np.ndarray
    bar_low: np.ndarray
    bar_volume: np.ndarray
    minutes: pd.DataFrame
    high: np.ndarray
    low: np.ndarray
    volume: np.ndarray
    taker: np.ndarray
    per_bar: int


def _coin(seed: int, step_ms: int, n_bars: int) -> _Coin:
    """A coin of `n_bars` back-to-back bars of `step_ms`, every minute present and every bar flow-usable. The bar high
    is the exact max of its minute highs, the bar low the exact min of its minute lows, the bar volume the sum of its
    minute volumes (equal to the module's sum within 1e-9 relative, which is all the module asks)."""
    rng = np.random.default_rng(seed)
    per = step_ms // MIN
    count = n_bars * per
    base = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.0005, count)))
    high = base * np.exp(rng.uniform(1e-4, 2e-3, count))  # above the base by at least a factor exp(1e-4)
    low = base * np.exp(-rng.uniform(1e-4, 2e-3, count))
    volume = rng.uniform(1.0, 50.0, count)
    taker = volume * rng.random(count)  # in [0, volume)
    minutes = _frame(T0 + np.arange(count) * MIN, base, high, low, base, volume, taker)
    return _Coin(
        bar_time=T0 + np.arange(n_bars, dtype=np.int64) * step_ms,
        bar_high=high.reshape(n_bars, per).max(axis=1),
        bar_low=low.reshape(n_bars, per).min(axis=1),
        bar_volume=volume.reshape(n_bars, per).sum(axis=1),
        minutes=minutes,
        high=high,
        low=low,
        volume=volume,
        taker=taker,
        per_bar=per,
    )


def _random_bar(rng: np.random.Generator) -> tuple[float, float]:
    """A bar's low and high with high / low in [1.5, 3.0], so the log range is at least ln 1.5 = 0.405."""
    low = float(rng.uniform(5.0, 50.0))
    return low, float(low * rng.uniform(1.5, 3.0))


def _random_subranges(
    rng: np.random.Generator, n: int, low: float, high: float, point_share: float = 0.0
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """n sub-ranges inside [low, high], each a fraction 0.1 to 0.4 of the bar's log range wide (so at least 0.04), a
    share `point_share` of them collapsed to a point. Volumes in [0.1, 10), taker between 0 and the volume."""
    ln_low = np.log(low)
    span = np.log(high) - ln_low
    frac = rng.uniform(0.1, 0.4, n)
    start = rng.uniform(0.0, 1.0 - frac)
    first = ln_low + start * span
    last = first + frac * span
    sub_low = np.clip(np.exp(first), low, high)
    sub_high = np.clip(np.exp(last), low, high)
    if point_share > 0.0:
        sub_high = np.where(rng.random(n) < point_share, sub_low, sub_high)
    volume = rng.uniform(0.1, 10.0, n)
    taker = volume * rng.random(n)
    return sub_low, sub_high, volume, taker


def test_01_one_sub_range_over_the_whole_bar_gives_48_equal_buckets() -> None:
    # Bar [2, 8], sub-range [2, 8] with volume 48 and taker 12. Every bucket has log width ln(4) / 48 and the sub-range
    # has log width ln(4), so every share is 1 / 48: volume 48 / 48 = 1.0 and taker 12 / 48 = 0.25 in each bucket.
    volume, taker = profile_from_subranges([2.0], [8.0], [48.0], [12.0], 2.0, 8.0)
    assert volume.shape == (K,)
    assert taker.shape == (K,)
    np.testing.assert_allclose(volume, np.full(K, 1.0), rtol=1e-12, atol=0.0)
    np.testing.assert_allclose(taker, np.full(K, 0.25), rtol=1e-12, atol=0.0)
    assert abs(volume.sum() - 48.0) <= 1e-12 * 48.0
    assert abs(taker.sum() - 12.0) <= 1e-12 * 12.0


def test_02_two_overlapping_sub_ranges_every_bucket_by_formula() -> None:
    # Bar [1, e^4.8], buckets [0.1 k, 0.1 (k + 1)] in log price, 4.8 / 48 = 0.1.
    # A: log range [0.0, 2.4], volume 24, taker 12. Width 2.4 covers buckets 0 to 23 (24 buckets), share
    #    0.1 / 2.4 = 1/24 each: volume 24 / 24 = 1.0, taker 12 / 24 = 0.5 in each of buckets 0..23.
    # B: log range [1.2, 3.6], volume 48, taker 6. Width 2.4 covers buckets 12 to 35 (24 buckets), share 1/24 each:
    #    volume 48 / 24 = 2.0, taker 6 / 24 = 0.25 in each of buckets 12..35.
    # Sum: buckets 0..11 hold A only (1.0, 0.5), 12..23 hold A + B (1.0 + 2.0 = 3.0, 0.5 + 0.25 = 0.75), 24..35 hold B
    # only (2.0, 0.25), 36..47 hold nothing. Totals: 12 * 1 + 12 * 3 + 12 * 2 = 72 = 24 + 48, and
    # 12 * 0.5 + 12 * 0.75 + 12 * 0.25 = 18 = 12 + 6.
    sub_low = [float(np.exp(0.0)), float(np.exp(1.2))]
    sub_high = [float(np.exp(2.4)), float(np.exp(3.6))]
    volume, taker = profile_from_subranges(sub_low, sub_high, [24.0, 48.0], [12.0, 6.0], LOW1, HIGH1)

    expected_volume = np.concatenate([np.full(12, 1.0), np.full(12, 3.0), np.full(12, 2.0), np.zeros(12)])
    expected_taker = np.concatenate([np.full(12, 0.5), np.full(12, 0.75), np.full(12, 0.25), np.zeros(12)])
    np.testing.assert_allclose(volume, expected_volume, rtol=0.0, atol=1e-12)
    np.testing.assert_allclose(taker, expected_taker, rtol=0.0, atol=1e-12)

    def overlap(a: float, b: float, k: int) -> float:
        return max(0.0, min(b, 0.1 * (k + 1)) - max(a, 0.1 * k))

    for k in range(K):
        by_formula_volume = 24.0 * overlap(0.0, 2.4, k) / 2.4 + 48.0 * overlap(1.2, 3.6, k) / 2.4
        by_formula_taker = 12.0 * overlap(0.0, 2.4, k) / 2.4 + 6.0 * overlap(1.2, 3.6, k) / 2.4
        assert volume[k] == pytest.approx(by_formula_volume, abs=1e-12)
        assert taker[k] == pytest.approx(by_formula_taker, abs=1e-12)
    assert volume.sum() == pytest.approx(72.0, abs=1e-12)
    assert taker.sum() == pytest.approx(18.0, abs=1e-12)


def test_03_point_sub_ranges_go_to_one_bucket() -> None:
    # Bar [1, e^4.8], w = 0.1. A point with volume 6 and taker 2 puts 6 and 2 into one bucket and 0 elsewhere.
    # Inside a bucket: ln x = 2.45, (2.45 - 0) / 0.1 = 24.5, floor 24 (bucket 24 spans [2.4, 2.5]).
    price = float(np.exp(2.45))
    volume, taker = profile_from_subranges([price], [price], [6.0], [2.0], LOW1, HIGH1)
    assert volume[24] == 6.0
    assert taker[24] == 2.0
    assert np.count_nonzero(volume) == 1
    assert np.count_nonzero(taker) == 1
    # At ln H: (4.8 - 0) / 0.1 is 48 up to rounding, floor 47 or 48, min(47, .) = 47.
    volume, taker = profile_from_subranges([HIGH1], [HIGH1], [6.0], [2.0], LOW1, HIGH1)
    assert volume[47] == 6.0
    assert taker[47] == 2.0
    assert np.count_nonzero(volume) == 1
    # At ln L: ln 1 = 0, (0 - 0) / w = 0, bucket 0.
    volume, taker = profile_from_subranges([LOW1], [LOW1], [6.0], [2.0], LOW1, HIGH1)
    assert volume[0] == 6.0
    assert taker[0] == 2.0
    assert np.count_nonzero(volume) == 1


def test_03b_point_on_an_inner_edge_goes_to_the_upper_bucket() -> None:
    # A point exactly on an inner edge cannot be made from a price (a logarithm of a price is not exact), so the bucket
    # rule is tested on its own with exact binary numbers: ln L = 0.0 and w = 0.25.
    # 6.0 / 0.25 = 24.0 exactly: bucket 24 (the upper one of the edge between 23 and 24).
    # 12.0 / 0.25 = 48.0: min(47, 48) = 47. 5.999999 / 0.25 = 23.999996: bucket 23. 0.0 / 0.25 = 0: bucket 0.
    got = _bucket_index(np.array([6.0, 12.0, 5.999999, 0.0, 0.25, 0.2]), 0.0, 0.25)
    assert got.tolist() == [24, 47, 23, 0, 1, 0]  # 0.25 / 0.25 = 1.0 -> 1, 0.2 / 0.25 = 0.8 -> 0


def test_04_conservation_over_random_bars() -> None:
    rng = np.random.default_rng(37_004)
    for _ in range(200):
        low, high = _random_bar(rng)
        n = int(rng.integers(1, 80))
        sub_low, sub_high, sub_volume, sub_taker = _random_subranges(rng, n, low, high, point_share=0.1)
        volume, taker = profile_from_subranges(sub_low, sub_high, sub_volume, sub_taker, low, high)
        total_volume = float(sub_volume.sum())
        total_taker = float(sub_taker.sum())
        assert abs(float(volume.sum()) - total_volume) <= 1e-12 * total_volume
        assert abs(float(taker.sum()) - total_taker) <= 1e-12 * total_taker
        assert (volume >= 0.0).all()
        assert (taker >= 0.0).all()
        assert (taker <= volume + 1e-12 * total_volume).all()


def test_05_beyond_hand_cases_and_properties() -> None:
    # Hand case: bar [1, e^4.8], every bucket volume 2.0 and taker 0.5, level e^2.45 in the middle of bucket 24
    # ([2.4, 2.5]). Up: buckets 25..47 are 23 full buckets, bucket 24 is half: Vb = 23 * 2.0 + 0.5 * 2.0 = 47.0,
    # Bb = 23 * 0.5 + 0.5 * 0.5 = 11.75. Down: buckets 0..23 are 24 full buckets plus half of 24:
    # Vb = 24 * 2.0 + 1.0 = 49.0, Bb = 24 * 0.5 + 0.25 = 12.25. Up + down = 96 = 48 * 2.0 and 24 = 48 * 0.5.
    volume = np.full(K, 2.0)
    taker = np.full(K, 0.5)
    level = float(np.exp(2.45))
    up = beyond(volume, taker, LOW1, HIGH1, level, "up")
    down = beyond(volume, taker, LOW1, HIGH1, level, "down")
    assert up == pytest.approx((47.0, 11.75), rel=1e-12)
    assert down == pytest.approx((49.0, 12.25), rel=1e-12)

    rng = np.random.default_rng(37_005)
    low, high = _random_bar(rng)
    ln_low = np.log(low)
    span = np.log(high) - ln_low
    volume = rng.uniform(0.0, 5.0, K)
    taker = volume * rng.random(K)
    # Up plus down equals the total, and Vb does not rise (down: does not fall) as the level rises.
    levels = [float(np.exp(ln_low + span * u)) for u in np.linspace(0.02, 0.98, 31)]
    ups = np.array([beyond(volume, taker, low, high, x, "up") for x in levels])
    downs = np.array([beyond(volume, taker, low, high, x, "down") for x in levels])
    total_volume = float(volume.sum())
    total_taker = float(taker.sum())
    np.testing.assert_allclose(ups[:, 0] + downs[:, 0], total_volume, rtol=1e-12, atol=0.0)
    np.testing.assert_allclose(ups[:, 1] + downs[:, 1], total_taker, rtol=1e-12, atol=0.0)
    slack = 1e-12 * total_volume
    assert (np.diff(ups[:, 0]) <= slack).all()
    assert (np.diff(ups[:, 1]) <= slack).all()
    assert (np.diff(downs[:, 0]) >= -slack).all()
    assert (np.diff(downs[:, 1]) >= -slack).all()
    assert ups[0, 0] > ups[-1, 0]  # the property is not vacuous

    # A level outside (low, high), or on its edge, raises.
    for bad in (low, high, low * 0.5, high * 2.0, float("nan")):
        with pytest.raises(ValueError):
            beyond(volume, taker, low, high, bad, "up")
        with pytest.raises(ValueError):
            beyond(volume, taker, low, high, bad, "down")
    with pytest.raises(ValueError):
        beyond(volume, taker, low, high, levels[3], "sideways")


def test_05b_beyond_many_equals_beyond_row_by_row() -> None:
    rng = np.random.default_rng(37_051)
    m = 500
    lows = rng.uniform(5.0, 50.0, m)
    highs = lows * rng.uniform(1.5, 3.0, m)
    ln_lows = np.log(lows)
    spans = np.log(highs) - ln_lows
    levels = np.exp(ln_lows + spans * rng.uniform(0.02, 0.98, m))
    volume = rng.uniform(0.0, 5.0, (m, K))
    taker = volume * rng.random((m, K))
    for side in ("up", "down"):
        many_v, many_b = beyond_many(volume, taker, lows, highs, levels, side)
        assert many_v.shape == (m,)
        assert many_b.shape == (m,)
        rows = [beyond(volume[i], taker[i], lows[i], highs[i], levels[i], side) for i in range(m)]
        assert np.array_equal(many_v, np.array([r[0] for r in rows]))
        assert np.array_equal(many_b, np.array([r[1] for r in rows]))
    # Any row with its level outside (low, high) raises, whichever row it is.
    for index in (0, 250, 499):
        for bad in (lows[index], highs[index], highs[index] * 2.0):
            broken = levels.copy()
            broken[index] = bad
            with pytest.raises(ValueError):
                beyond_many(volume, taker, lows, highs, broken, "up")


def test_06_mirror_is_an_involution_and_matches_beyond_on_the_other_side() -> None:
    # Integer-valued arrays: volume - taker is exact, so mirroring twice returns the input bit for bit.
    volume = np.arange(1.0, 49.0)
    taker = np.arange(0.0, 48.0)
    once = mirror(volume, taker)
    assert np.array_equal(once[0], volume[::-1])  # reversed volume
    assert np.array_equal(once[1], (volume - taker)[::-1])  # volume - taker = 1 in every bucket
    twice = mirror(*once)
    assert np.array_equal(twice[0], volume)
    assert np.array_equal(twice[1], taker)
    # A stack of profiles, and the inputs untouched.
    stack_v = np.vstack([volume, volume * 2.0])
    stack_t = np.vstack([taker, taker * 2.0])
    keep_v = stack_v.copy()
    keep_t = stack_t.copy()
    stacked = mirror(stack_v, stack_t)
    assert np.array_equal(stacked[0][1], (volume * 2.0)[::-1])
    assert np.array_equal(stack_v, keep_v)
    assert np.array_equal(stack_t, keep_t)
    assert np.array_equal(volume, np.arange(1.0, 49.0))

    rng = np.random.default_rng(37_006)
    for _ in range(20):
        low, high = _random_bar(rng)
        ln_low = np.log(low)
        span = np.log(high) - ln_low
        volume = rng.uniform(0.0, 5.0, K)
        taker = volume * rng.random(K)
        mirrored_v, mirrored_t = mirror(volume, taker)
        np.testing.assert_allclose(mirror(mirrored_v, mirrored_t)[1], taker, rtol=0.0, atol=1e-12 * volume.sum())
        level = float(np.exp(ln_low + span * rng.uniform(0.05, 0.95)))
        mirrored_level = low * high / level  # ln X' = ln L + ln H - ln X
        total = float(volume.sum())
        for side, other in (("up", "down"), ("down", "up")):
            vb, bb = beyond(volume, taker, low, high, level, side)
            mvb, mbb = beyond(mirrored_v, mirrored_t, low, high, mirrored_level, other)
            assert mvb == pytest.approx(vb, abs=1e-10 * total)
            # The mirrored taker is volume minus taker, so its beyond is Vb - Bb.
            assert mbb == pytest.approx(vb - bb, abs=1e-10 * total)


def test_07_builder_mirror_matches_mirror_of_the_profile() -> None:
    rng = np.random.default_rng(37_007)
    for _ in range(100):
        low, high = _random_bar(rng)
        n = int(rng.integers(2, 60))
        sub_low, sub_high, sub_volume, sub_taker = _random_subranges(rng, n, low, high)
        assert (sub_high > sub_low).all()
        volume, taker = profile_from_subranges(sub_low, sub_high, sub_volume, sub_taker, low, high)
        # Reflect each sub-range about the middle of the bar in log price: ln low' = ln L + ln H - ln high, which is
        # the price low * high / sub_high. Prices are held inside [low, high] against a rounding of one unit in the
        # last place.
        flipped_low = np.clip(low * high / sub_high, low, high)
        flipped_high = np.clip(low * high / sub_low, low, high)
        flipped_v, flipped_t = profile_from_subranges(
            flipped_low, flipped_high, sub_volume, sub_volume - sub_taker, low, high
        )
        mirrored_v, mirrored_t = mirror(volume, taker)
        total = float(sub_volume.sum())
        np.testing.assert_allclose(flipped_v, mirrored_v, rtol=0.0, atol=1e-12 * total)
        np.testing.assert_allclose(flipped_t, mirrored_t, rtol=0.0, atol=1e-12 * total)


def test_08_each_reason_alone_and_the_first_reason_wins() -> None:
    base = _run5(_five())
    assert bool(base.usable[0])
    assert int(base.reason[0]) == -1
    assert _why(base) is None

    # missing_minutes: a minute dropped, and minutes off the minute grid by one millisecond.
    assert _why(_run5(_five().drop(index=2).reset_index(drop=True))) == "missing_minutes"
    shifted = _five()
    shifted["openTime"] = shifted["openTime"] + 1
    assert _why(_run5(shifted)) == "missing_minutes"

    # bad_minute, each by a minute built to fail only that: all other tests of the bar still pass.
    def broken(column: str, index: int, value: float) -> pd.DataFrame:
        frame = _five()
        frame.loc[index, column] = value
        return frame

    assert _why(_run5(broken("open", 0, np.nan))) == "bad_minute"
    assert _why(_run5(broken("open", 3, 0.0))) == "bad_minute"
    assert _why(_run5(broken("close", 1, -1.0))) == "bad_minute"
    assert _why(_run5(broken("takerBuyVolume", 2, np.nan))) == "bad_minute"
    assert _why(_run5(broken("takerBuyVolume", 0, -0.5))) == "bad_minute"  # volumes unchanged, so the sum still holds
    assert _why(_run5(broken("takerBuyVolume", 0, 1.5))) == "bad_minute"  # taker 1.5 above its volume 1.0
    high_below_low = _five()
    high_below_low.loc[1, "high"] = 97.5  # the low of minute 1 is 98: high below low, the largest high is still 103
    assert _why(_run5(high_below_low)) == "bad_minute"
    # A zero low, a negative volume and an infinite high also fail the bar, as bad_minute because it comes before the
    # range and volume tests.
    assert _why(_run5(broken("low", 4, 0.0))) == "bad_minute"
    assert _why(_run5(broken("volume", 4, -1.0))) == "bad_minute"
    assert _why(_run5(broken("high", 0, np.inf))) == "bad_minute"

    # range_unequal: the bar's high or low not equal to the minutes' extreme, and a minute extreme moved.
    assert _why(_run5(_five(), high=104.0)) == "range_unequal"
    assert _why(_run5(_five(), low=96.0)) == "range_unequal"
    assert _why(_run5(_five(), high=float("nan"))) == "range_unequal"
    lowered = _five()
    lowered.loc[2, "high"] = 102.5  # the largest minute high is now 102.5, not 103
    assert _why(_run5(lowered)) == "range_unequal"

    # volume_unequal: the bar says 16, the minutes sum to 1 + 2 + 3 + 4 + 5 = 15.
    assert _why(_run5(_five(), volume=16.0)) == "volume_unequal"
    assert _why(_run5(_five(), volume=float("nan"))) == "volume_unequal"

    # flat: every minute 100, bar high = low = 100, volume 5 (five minutes of 1.0), and everything else holds.
    flat = _frame(
        T0 + np.arange(5) * MIN,
        np.full(5, 100.0),
        np.full(5, 100.0),
        np.full(5, 100.0),
        np.full(5, 100.0),
        np.full(5, 1.0),
        np.full(5, 0.5),
    )
    assert _why(_run5(flat, high=100.0, low=100.0, volume=5.0)) == "flat"

    # The first reason wins when a bar fails two or more.
    both = _five().drop(index=2).reset_index(drop=True)
    both.loc[0, "open"] = np.nan
    assert _why(_run5(both, high=104.0)) == "missing_minutes"  # missing, bad and range
    assert _why(_run5(broken("open", 0, np.nan), high=104.0, volume=16.0)) == "bad_minute"  # bad, range and volume
    assert _why(_run5(_five(), high=104.0, volume=16.0)) == "range_unequal"  # range and volume
    assert _why(_run5(flat, high=100.0, low=100.0, volume=6.0)) == "volume_unequal"  # volume and flat (sum is 5)


def test_09_volume_tolerance_is_one_billionth_of_the_bar_volume() -> None:
    # Minute volumes 100 + 200 + 300 + 400 + 0 = 1000, bar volume 1000 * (1 + delta).
    # Inside: delta = 0.9e-9, |1000 - V| = 1000 * 0.9e-9 = 0.9e-6, below 1e-9 * V = 1.0000000009e-6.
    # Outside: delta = 1.1e-9, |1000 - V| = 1000 * 1.1e-9 = 1.1e-6, above 1e-9 * V = 1.0000000011e-6.
    # (With a minus sign the limit is 0.9999999991e-6 and 0.9999999989e-6, and the same two verdicts hold.)
    minutes = _five()
    minutes["volume"] = [100.0, 200.0, 300.0, 400.0, 0.0]
    minutes["takerBuyVolume"] = [50.0, 100.0, 150.0, 200.0, 0.0]
    assert _why(_run5(minutes, volume=1000.0 * (1.0 + 0.9e-9))) is None
    assert _why(_run5(minutes, volume=1000.0 * (1.0 - 0.9e-9))) is None
    assert _why(_run5(minutes, volume=1000.0 * (1.0 + 1.1e-9))) == "volume_unequal"
    assert _why(_run5(minutes, volume=1000.0 * (1.0 - 1.1e-9))) == "volume_unequal"

    # Bar volume 0: usable only for a minute sum of exactly 0 (the tolerance is 1e-9 * 0 = 0).
    zero = _five()
    zero["volume"] = 0.0
    zero["takerBuyVolume"] = 0.0
    result = _run5(zero, volume=0.0)
    assert _why(result) is None
    assert np.array_equal(result.volume[0], np.zeros(K))
    assert np.array_equal(result.taker[0], np.zeros(K))
    assert _why(_run5(_five(), volume=0.0)) == "volume_unequal"  # the minutes sum to 15, not 0


def test_10_minute_assignment_and_gaps() -> None:
    # Five-minute bars. Minutes g = -2 .. 19 (g in minutes from T0). Minutes g = -2, -1 (before the first bar that
    # has any) and g = 10 .. 14 (the window of a bar that is not in the list: a gap) are marked: high 1000, low 1,
    # volume 500. If any of them leaked into a bar, that bar would fail on its minute count.
    # Bar starts, in minutes from T0: -5 (only g = -2, -1 are present: 2 of 5), 0, 5, 15.
    # g % 3 gives the highs 101 + g % 3, g % 2 the lows 99 - g % 2, g % 4 the volumes 1 + g % 4:
    #   bar 0  (g 0..4):  highs 101 102 103 101 102 -> 103, lows 99 98 99 98 99 -> 98, volumes 1 2 3 4 1 -> 11
    #   bar 5  (g 5..9):  highs 103 101 102 103 101 -> 103, lows 98 99 98 99 98 -> 98, volumes 2 3 4 1 2 -> 12
    #   bar 15 (g 15..19): highs 101 102 103 101 102 -> 103, lows 98 99 98 99 98 -> 98, volumes 4 1 2 3 4 -> 14
    g = np.arange(-2, 20)
    foreign = (g < 0) | ((g >= 10) & (g < 15))
    high = np.where(foreign, 1000.0, 101.0 + (g % 3))
    low = np.where(foreign, 1.0, 99.0 - (g % 2))
    volume = np.where(foreign, 500.0, 1.0 + (g % 4))
    minutes = _frame(T0 + g * MIN, np.full(g.shape, 100.0), high, low, np.full(g.shape, 100.0), volume, volume / 2.0)
    starts = T0 + np.array([-5, 0, 5, 15], dtype=np.int64) * MIN
    result = build_profiles(
        starts,
        np.array([101.0, 103.0, 103.0, 103.0]),
        np.array([99.0, 98.0, 98.0, 98.0]),
        np.array([3.0, 11.0, 12.0, 14.0]),
        5 * MIN,
        minutes,
    )
    assert result.usable.tolist() == [False, True, True, True]
    assert result.reason.tolist() == [REASONS.index("missing_minutes"), -1, -1, -1]
    # The bar after the gap used its own minutes g = 15..19, not those of the gap.
    own = (g >= 15) & (g < 20)
    expected_volume, expected_taker = profile_from_subranges(
        low[own], high[own], volume[own], volume[own] / 2.0, 98.0, 103.0
    )
    assert np.array_equal(result.volume[3], expected_volume)
    assert np.array_equal(result.taker[3], expected_taker)
    # The minute at t_j + step (g = 5) is in bar 5 and not in bar 0: bar 0 would otherwise have six minutes and fail.
    assert bool(result.usable[1])
    assert result.volume[1].sum() == pytest.approx(11.0, rel=1e-12)  # 11 from the hand sum above
    assert result.volume[2].sum() == pytest.approx(12.0, rel=1e-12)
    assert result.volume[3].sum() == pytest.approx(14.0, rel=1e-12)


@pytest.mark.parametrize("step_ms", [HOUR_MS, FOUR_HOUR_MS, DAY_MS])
def test_11_build_profiles_equals_the_builder_bar_by_bar(step_ms: int) -> None:
    # Exact equality (`np.array_equal`): `build_profiles` runs the same private function on the same values for each
    # usable bar as `profile_from_subranges` does after its checks, so no summation order differs.
    n_bars = 300
    coin = _coin(37_011, step_ms, n_bars)
    keep = np.arange(n_bars) % 13 != 0  # gaps in the cell bars: every 13th bar is not a cell bar
    original = np.flatnonzero(keep)
    bar_time = coin.bar_time[keep]
    bar_high = coin.bar_high[keep].copy()
    bar_low = coin.bar_low[keep].copy()
    bar_volume = coin.bar_volume[keep].copy()
    bar_volume[::17] *= 1.5  # these positions become volume_unequal
    result = build_profiles(bar_time, bar_high, bar_low, bar_volume, step_ms, coin.minutes)
    assert result.volume.shape == (len(bar_time), K)
    assert result.taker.shape == (len(bar_time), K)
    assert result.usable.tolist() == [pos % 17 != 0 for pos in range(len(bar_time))]
    assert (result.reason[::17] == REASONS.index("volume_unequal")).all()
    for pos, j in enumerate(original):
        if not result.usable[pos]:
            continue
        s = int(j) * coin.per_bar
        e = s + coin.per_bar
        expected_volume, expected_taker = profile_from_subranges(
            coin.low[s:e], coin.high[s:e], coin.volume[s:e], coin.taker[s:e], bar_low[pos], bar_high[pos]
        )
        assert np.array_equal(result.volume[pos], expected_volume)
        assert np.array_equal(result.taker[pos], expected_taker)


def test_12_no_look_ahead() -> None:
    step = HOUR_MS
    coin = _coin(37_012, step, 40)
    base = build_profiles(coin.bar_time, coin.bar_high, coin.bar_low, coin.bar_volume, step, coin.minutes)
    assert base.usable.all()
    for j in (0, 7, 21, 38):
        changed = coin.minutes.copy()
        late = (changed["openTime"] >= coin.bar_time[j] + step).to_numpy()
        changed.loc[late, "high"] = changed.loc[late, "high"] * 1.5
        changed.loc[late, "low"] = changed.loc[late, "low"] * 0.5
        changed.loc[late, "volume"] = changed.loc[late, "volume"] * 3.0
        changed.loc[late, "takerBuyVolume"] = changed.loc[late, "takerBuyVolume"] * 3.0
        got = build_profiles(coin.bar_time, coin.bar_high, coin.bar_low, coin.bar_volume, step, changed)
        upto = j + 1
        assert np.array_equal(got.volume[:upto], base.volume[:upto], equal_nan=True)
        assert np.array_equal(got.taker[:upto], base.taker[:upto], equal_nan=True)
        assert np.array_equal(got.usable[:upto], base.usable[:upto])
        assert np.array_equal(got.reason[:upto], base.reason[:upto])
        # Not vacuous: every later bar now has minutes that no longer match its high, so none is usable.
        assert not got.usable[upto:].any()
    # And a change inside bar j (its last minute) does change bar j: the minute volumes no longer sum to the bar's.
    inside = coin.minutes.copy()
    inside.loc[10 * 60 + 59, "volume"] = inside.loc[10 * 60 + 59, "volume"] * 2.0
    got = build_profiles(coin.bar_time, coin.bar_high, coin.bar_low, coin.bar_volume, step, inside)
    assert not got.usable[10]
    assert int(got.reason[10]) == REASONS.index("volume_unequal")
    assert got.usable[:10].all()
    assert got.usable[11:].all()


def test_13_unusable_rows_are_nan_and_reason_marks_usable() -> None:
    step = HOUR_MS
    coin = _coin(37_013, step, 30)
    bar_volume = coin.bar_volume.copy()
    bar_high = coin.bar_high.copy()
    bar_volume[3] *= 2.0  # volume_unequal
    bar_high[8] += 1.0  # range_unequal
    minutes = coin.minutes.drop(index=12 * 60 + 5).reset_index(drop=True)  # bar 12 loses a minute: missing_minutes
    minutes.loc[minutes["openTime"] == coin.bar_time[20], "open"] = np.nan  # bar 20: bad_minute
    result = build_profiles(coin.bar_time, bar_high, coin.bar_low, bar_volume, step, minutes)
    assert result.volume.shape == (30, K)
    assert result.taker.shape == (30, K)
    assert result.usable.dtype == np.bool_
    assert result.reason.dtype == np.int8
    bad = {
        3: REASONS.index("volume_unequal"),
        8: REASONS.index("range_unequal"),
        12: REASONS.index("missing_minutes"),
        20: REASONS.index("bad_minute"),
    }
    assert np.flatnonzero(~result.usable).tolist() == sorted(bad)
    for index, code in bad.items():
        assert int(result.reason[index]) == code
        assert np.isnan(result.volume[index]).all()
        assert np.isnan(result.taker[index]).all()
    assert (result.reason[result.usable] == -1).all()
    assert (result.reason[~result.usable] >= 0).all()
    assert np.isfinite(result.volume[result.usable]).all()
    assert np.isfinite(result.taker[result.usable]).all()
    assert ((result.reason == -1) == result.usable).all()


def test_14_input_errors() -> None:
    step = 5 * MIN
    good = (np.array([T0]), np.array([103.0]), np.array([97.0]), np.array([15.0]))
    minutes = _five()

    def call(bars: tuple = good, step_ms: int = step, frame: pd.DataFrame = minutes) -> Profiles:
        return build_profiles(*bars, step_ms, frame)

    assert bool(call().usable[0])
    two = (np.array([T0, T0 + step]), np.array([103.0, 103.0]), np.array([97.0, 97.0]), np.array([15.0, 15.0]))
    assert call(two).usable.tolist() == [True, False]  # the second bar has no minutes
    # Unsorted and duplicate bar open times.
    with pytest.raises(ValueError):
        call((np.array([T0 + step, T0]), *two[1:]))
    with pytest.raises(ValueError):
        call((np.array([T0, T0]), *two[1:]))
    # Float open times, wrong shapes.
    with pytest.raises(ValueError):
        call((np.array([float(T0)]), *good[1:]))
    with pytest.raises(ValueError):
        call((good[0], np.array([103.0, 104.0]), good[2], good[3]))
    with pytest.raises(ValueError):
        call((good[0], good[1].reshape(1, 1), good[2], good[3]))
    # A missing column, minutes unsorted, minutes with a duplicate open time, a frame that is not a frame.
    with pytest.raises(ValueError):
        call(frame=minutes.drop(columns=["takerBuyVolume"]))
    with pytest.raises(ValueError):
        call(frame=minutes.iloc[::-1].reset_index(drop=True))
    duplicated = pd.concat([minutes, minutes.iloc[[4]]], ignore_index=True)
    with pytest.raises(ValueError):
        call(frame=duplicated)
    with pytest.raises(ValueError):
        call(frame=minutes.to_dict("list"))  # type: ignore[arg-type]
    # A step that is not a positive multiple of a minute.
    for bad_step in (0, -step, 90_000, 5.0 * MIN):
        with pytest.raises(ValueError):
            call(step_ms=bad_step)  # type: ignore[arg-type]

    # profile_from_subranges: one fault at a time against a good call.
    def build(**override: object) -> tuple[np.ndarray, np.ndarray]:
        args: dict[str, object] = {
            "sub_low": [100.0, 101.0],
            "sub_high": [102.0, 101.0],
            "sub_volume": [3.0, 2.0],
            "sub_taker": [1.0, 2.0],
            "low": 99.0,
            "high": 105.0,
        }
        args.update(override)
        return profile_from_subranges(**args)  # type: ignore[arg-type]

    volume, taker = build()
    assert volume.sum() == pytest.approx(5.0, rel=1e-12)  # 3 + 2
    assert taker.sum() == pytest.approx(3.0, rel=1e-12)  # 1 + 2
    faults: list[dict[str, object]] = [
        {"sub_high": [102.0]},  # lengths differ
        {"sub_low": [[100.0, 101.0]]},  # not 1-D
        {"sub_low": [100.0, float("nan")]},
        {"sub_volume": [3.0, float("inf")]},
        {"sub_low": [0.0, 101.0]},  # not above 0
        {"sub_low": [103.0, 101.0]},  # low above high
        {"sub_volume": [-3.0, 2.0]},
        {"sub_taker": [-0.1, 2.0]},
        {"sub_taker": [3.5, 2.0]},  # above its volume
        {"low": 105.0},  # not below the high
        {"low": 0.0},
        {"high": float("nan")},
        {"low": [99.0, 98.0]},  # not a single number
        {"sub_high": [106.0, 101.0]},  # above the bar's high
        {"sub_low": [98.0, 101.0]},  # below the bar's low
        {"sub_low": ["a", "b"]},  # not numbers
    ]
    for fault in faults:
        with pytest.raises(ValueError):
            build(**fault)
    # The message quotes no value.
    with pytest.raises(ValueError) as caught:
        build(sub_volume=[-123.456, 2.0])
    assert "123.456" not in str(caught.value)
    # Empty sub-ranges are allowed and give zeros.
    empty_volume, empty_taker = profile_from_subranges([], [], [], [], 99.0, 105.0)
    assert np.array_equal(empty_volume, np.zeros(K))
    assert np.array_equal(empty_taker, np.zeros(K))

    # beyond, beyond_many and mirror shape faults.
    ones = np.ones(K)
    with pytest.raises(ValueError):
        beyond(ones[:47], ones, 1.0, 2.0, 1.5, "up")
    with pytest.raises(ValueError):
        beyond(ones, ones, 1.0, 2.0, 1.5, "left")
    with pytest.raises(ValueError):
        beyond_many(ones, ones, [1.0], [2.0], [1.5], "up")  # not (m, 48)
    with pytest.raises(ValueError):
        beyond_many(np.ones((2, K)), np.ones((2, K)), [1.0], [2.0, 2.0], [1.5, 1.5], "up")  # low has the wrong length
    with pytest.raises(ValueError):
        mirror(ones[:10], ones[:10])
    with pytest.raises(ValueError):
        mirror(ones, np.ones((1, K)))
    with pytest.raises(ValueError):
        mirror(np.ones((2, 2, K)), np.ones((2, 2, K)))


def test_15_load_minutes_goes_through_pulls_load_bars_only(monkeypatch: pytest.MonkeyPatch) -> None:
    sentinel = pd.DataFrame({"openTime": [1]})
    calls: list[tuple[object, object]] = []

    def fake_load_bars(pull: object, symbol: object) -> pd.DataFrame:
        calls.append((pull, symbol))
        return sentinel

    monkeypatch.setattr(pulls, "load_bars", fake_load_bars)
    fake_pull = object()
    got = load_minutes(fake_pull, "BTCUSDT")  # type: ignore[arg-type]
    assert got is sentinel
    assert calls == [(fake_pull, "BTCUSDT")]
    source = inspect.getsource(ab1_profile)
    for forbidden in ("zipfile", "csv", "open("):
        assert forbidden not in source
