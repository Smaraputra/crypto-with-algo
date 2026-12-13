"""Tests for sandbox.cm1_stats: the statistics of the CM1 measurement, each worked by hand. SANDBOX, no claim.

No file is read. Every expected figure follows from the rule in build brief 42e, with the arithmetic written beside it.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from sandbox.cm1_stats import (
    DAY_MS,
    HOUR_MS,
    LEVELS,
    WINDOW_HOURS,
    PairCheck,
    bucket_of,
    check_coin,
    count_values,
    effective_cost_bps,
    half_spread_bps,
    median_notional_usd,
    median_of_medians,
    merge_counts,
    pair_estimates,
    part_a_hours,
    part_b_hours,
    pooled_quantiles,
    quantile_linear,
    quantile_of_counts,
    room,
    size_group,
    stressed_hours,
    thousandths,
    too_few,
    walk_bps,
    widest_days,
)
from sandbox.quotes import SECONDS, day_start_ms, second_times

DAY = "2023-06-15"


def _ints(*values: int) -> np.ndarray:
    return np.array(values, dtype=np.int64)


def _pair(values: tuple[int, ...], counts: tuple[int, ...]) -> tuple[np.ndarray, np.ndarray]:
    return _ints(*values), _ints(*counts)


def _single(x_bp: float) -> tuple[np.ndarray, np.ndarray]:
    """The value counts of one value given in basis points."""
    return count_values(thousandths(np.array([x_bp])))


# 1. thousandths


def test_thousandths_values() -> None:
    # 1.0004 x 1000 = 1000.4 gives 1000, 1.0006 x 1000 = 1000.6 gives 1001, -0.0016 x 1000 = -1.6 gives -2,
    # 0.0024 x 1000 = 2.4 gives 2, and 0.0 gives 0.
    result = thousandths(np.array([1.0004, 1.0006, -0.0016, 0.0024, 0.0]))
    assert result.dtype == np.int64
    assert result.tolist() == [1000, 1001, -2, 2, 0]


def test_thousandths_rule_is_numpy_rint_ties_to_even() -> None:
    # The rule is numpy.rint, whose ties go to the even number: 0.5 gives 0, 1.5 gives 2 and 2.5 gives 2. A decimal
    # tie such as 0.0025 is not exact in binary, so only these exact binary halves pin the rule.
    assert np.rint(np.array([0.5, 1.5, 2.5])).tolist() == [0.0, 2.0, 2.0]


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_thousandths_rejects_values_that_are_not_finite(bad: float) -> None:
    with pytest.raises(ValueError):
        thousandths(np.array([1.0, bad]))


# 2. count_values and merge_counts


def test_count_values() -> None:
    values, counts = count_values(_ints(3, 1, 3, 2, 3))
    assert values.tolist() == [1, 2, 3]
    assert counts.tolist() == [1, 1, 3]
    assert values.dtype == np.int64
    assert counts.dtype == np.int64


def test_merge_counts() -> None:
    # Values 1, 2, 3 with counts 1, 1, 3 plus values 2, 5 with counts 4, 1:
    # 1 -> 1, 2 -> 1 + 4 = 5, 3 -> 3, 5 -> 1.
    merged = merge_counts([_pair((1, 2, 3), (1, 1, 3)), _pair((2, 5), (4, 1))])
    assert merged[0].tolist() == [1, 2, 3, 5]
    assert merged[1].tolist() == [1, 5, 3, 1]
    assert merged[0].dtype == np.int64
    assert merged[1].dtype == np.int64


def test_empty_counts() -> None:
    values, counts = count_values(np.zeros(0, dtype=np.int64))
    assert values.size == 0
    assert counts.size == 0
    assert values.dtype == np.int64
    assert counts.dtype == np.int64
    for merged in (merge_counts([]), merge_counts([(values, counts), (values, counts)])):
        assert merged[0].size == 0
        assert merged[1].size == 0
        assert merged[0].dtype == np.int64
        assert merged[1].dtype == np.int64


def test_merge_counts_rejects_unordered_values() -> None:
    with pytest.raises(ValueError):
        merge_counts([_pair((2, 1), (1, 1))])


# 3. quantile_of_counts


def test_quantile_of_counts_four_values() -> None:
    # n = 4, ranks (4 x 50 + 99) // 100 = 2, (4 x 75 + 99) // 100 = 3, (4 x 90 + 99) // 100 = 459 // 100 = 4,
    # (4 x 99 + 99) // 100 = 495 // 100 = 4. The values at those ranks are 2000, 3000, 4000, 4000 thousandths.
    values, counts = _pair((1000, 2000, 3000, 4000), (1, 1, 1, 1))
    assert [quantile_of_counts(values, counts, level) for level in LEVELS] == [2.0, 3.0, 4.0, 4.0]


@pytest.mark.parametrize("level", LEVELS)
def test_quantile_of_counts_one_value(level: int) -> None:
    values, counts = _pair((7,), (1,))
    assert quantile_of_counts(values, counts, level) == 0.007


def test_quantile_of_counts_weighted() -> None:
    # Values 10 and 20 with counts 3 and 1, n = 4. The median has rank (4 x 50 + 99) // 100 = 2, cumulative counts
    # are 3 and 4, so it is the first value, 0.010. The p99 has rank (4 x 99 + 99) // 100 = 4, the second value, 0.020.
    values, counts = _pair((10, 20), (3, 1))
    assert quantile_of_counts(values, counts, 50) == 0.010
    assert quantile_of_counts(values, counts, 99) == 0.020


def test_quantile_of_counts_rank_297_of_300() -> None:
    # n = 300 with the values 1 to 300 once each. The p99 rank is (300 x 99 + 99) // 100 = 29,799 // 100 = 297,
    # the value 297, so 0.297.
    values = np.arange(1, 301, dtype=np.int64)
    assert quantile_of_counts(values, np.ones(300, dtype=np.int64), 99) == 0.297


def test_quantile_of_counts_without_a_value_is_nan() -> None:
    empty = np.zeros(0, dtype=np.int64)
    for level in LEVELS:
        assert math.isnan(quantile_of_counts(empty, empty, level))


@pytest.mark.parametrize("level", [60, 0, 100, 50.5, True])
def test_quantile_of_counts_rejects_other_levels(level: object) -> None:
    values, counts = _pair((1000,), (1,))
    with pytest.raises(ValueError):
        quantile_of_counts(values, counts, level)  # type: ignore[arg-type]


# 4. agreement with numpy


@pytest.mark.parametrize("seed", [42101, 42102, 42103])
def test_quantile_of_counts_agrees_with_numpy_inverted_cdf(seed: int) -> None:
    # n = 5,000, so n x level / 100 is a whole number at every level and the rank is exact.
    sample = np.random.default_rng(seed).integers(-500, 501, size=5000)
    values, counts = count_values(sample)
    for level in LEVELS:
        expected = np.quantile(sample, level / 100, method="inverted_cdf") / 1000
        assert quantile_of_counts(values, counts, level) == expected


# 5. quantile_linear


def test_quantile_linear() -> None:
    # Position 0.5 x 3 = 1.5 gives (2 + 3) / 2 = 2.5. Position 0.75 x 3 = 2.25 gives 3 + 0.25 x (4 - 3) = 3.25.
    sample = np.array([1.0, 2.0, 3.0, 4.0])
    assert quantile_linear(sample, 50) == pytest.approx(2.5, abs=1e-12)
    assert quantile_linear(sample, 75) == pytest.approx(3.25, abs=1e-12)


def test_quantile_linear_empty_is_nan() -> None:
    assert math.isnan(quantile_linear(np.zeros(0), 50))


def test_quantile_linear_rejects_a_nan() -> None:
    with pytest.raises(ValueError):
        quantile_linear(np.array([1.0, math.nan, 3.0]), 50)


# 6. bucket_of


@pytest.mark.parametrize(
    ("rank", "bucket"),
    [(1, 0), (10, 0), (11, 1), (25, 1), (26, 2), (50, 2), (51, 3), (100, 3), (101, 4), (200, 4), (201, 5), (900, 5)],
)
def test_bucket_of(rank: float, bucket: int) -> None:
    assert bucket_of(rank) == bucket
    assert bucket_of(float(rank)) == bucket


def test_bucket_of_nan_is_none() -> None:
    assert bucket_of(math.nan) is None


@pytest.mark.parametrize("rank", [0, 2.5, -1])
def test_bucket_of_rejects_a_bad_rank(rank: float) -> None:
    with pytest.raises(ValueError):
        bucket_of(rank)


# 7. stressed_hours

FIRST_HOUR = day_start_ms("2023-05-16")
END_HOUR = FIRST_HOUR + WINDOW_HOURS * HOUR_MS


def _hour_bars() -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """7,680 hourly bars with open 1, low 1 and high 1 + i, so the range of bar i is i."""
    i = np.arange(WINDOW_HOURS, dtype=np.int64)
    return FIRST_HOUR + i * HOUR_MS, np.ones(WINDOW_HOURS), 1.0 + i, np.ones(WINDOW_HOURS)


def test_stressed_hours_threshold_and_flags() -> None:
    # The ranges are 0 to 7,679, so the 95th percentile sits at position 7,679 x 0.95 = 7,295.05, which is
    # 7,295 + 0.05 x (7,296 - 7,295) = 7,295.05. Bars 7,296 to 7,679 are strictly above: 7,679 - 7,296 + 1 = 384.
    open_ms, open_, high, low = _hour_bars()
    threshold, ranges, flags = stressed_hours(open_ms, open_, high, low, FIRST_HOUR, END_HOUR)
    assert threshold == pytest.approx(7295.05, abs=1e-6)
    assert ranges.dtype == np.float64
    assert np.array_equal(ranges, np.arange(WINDOW_HOURS, dtype=np.float64))
    assert flags.dtype == np.bool_
    assert int(flags.sum()) == 384
    assert not flags[:7296].any()
    assert flags[7296:].all()


def test_stressed_hours_shuffled_input_gives_the_same_result_in_time_order() -> None:
    open_ms, open_, high, low = _hour_bars()
    order = np.random.default_rng(42110).permutation(WINDOW_HOURS)
    base = stressed_hours(open_ms, open_, high, low, FIRST_HOUR, END_HOUR)
    shuffled = stressed_hours(open_ms[order], open_[order], high[order], low[order], FIRST_HOUR, END_HOUR)
    assert shuffled[0] == base[0]
    assert np.array_equal(shuffled[1], base[1])
    assert np.array_equal(shuffled[2], base[2])


def test_stressed_hours_ignores_bars_outside_the_span() -> None:
    open_ms, open_, high, low = _hour_bars()
    base = stressed_hours(open_ms, open_, high, low, FIRST_HOUR, END_HOUR)
    extra_ms = np.append(open_ms, [FIRST_HOUR - HOUR_MS, END_HOUR])
    extra = stressed_hours(
        extra_ms,
        np.append(open_, [1.0, 1.0]),
        np.append(high, [9e9, 9e9]),
        np.append(low, [1.0, 1.0]),
        FIRST_HOUR,
        END_HOUR,
    )
    assert extra[0] == base[0]
    assert np.array_equal(extra[1], base[1])


def test_stressed_hours_one_bar_missing_raises() -> None:
    open_ms, open_, high, low = _hour_bars()
    with pytest.raises(ValueError):
        stressed_hours(
            np.delete(open_ms, 100),
            np.delete(open_, 100),
            np.delete(high, 100),
            np.delete(low, 100),
            FIRST_HOUR,
            END_HOUR,
        )


def test_stressed_hours_one_bar_twice_raises() -> None:
    open_ms, open_, high, low = _hour_bars()
    # A 7,681st bar: the count is wrong.
    with pytest.raises(ValueError):
        stressed_hours(
            np.append(open_ms, open_ms[5]),
            np.append(open_, open_[5]),
            np.append(high, high[5]),
            np.append(low, low[5]),
            FIRST_HOUR,
            END_HOUR,
        )
    # Bar 5 takes the time of bar 4: the count is right, but one hour is missing and one repeats.
    repeated = open_ms.copy()
    repeated[5] = repeated[4]
    with pytest.raises(ValueError):
        stressed_hours(repeated, open_, high, low, FIRST_HOUR, END_HOUR)


def test_stressed_hours_open_of_zero_raises() -> None:
    open_ms, open_, high, low = _hour_bars()
    open_[10] = 0.0
    with pytest.raises(ValueError):
        stressed_hours(open_ms, open_, high, low, FIRST_HOUR, END_HOUR)


# 8. widest_days

FIRST_DAY = day_start_ms("2023-10-01")


def _day_bars(ranges: list[float]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Daily bars with open 100, low 100 and high 100 x (1 + range)."""
    r = np.array(ranges)
    return (
        FIRST_DAY + np.arange(r.size, dtype=np.int64) * DAY_MS,
        np.full(r.size, 100.0),
        100.0 * (1.0 + r),
        np.full(r.size, 100.0),
    )


def test_widest_days() -> None:
    # Ranges 0.01, 0.05, 0.03, 0.05, 0.02, 0.04, 0.00. The widest three are 0.05 (day 1), 0.05 (day 3, the tie goes
    # to the earlier day, so day 1 comes first) and 0.04 (day 5).
    day_ms, open_, high, low = _day_bars([0.01, 0.05, 0.03, 0.05, 0.02, 0.04, 0.00])
    result = widest_days(day_ms, open_, high, low, FIRST_DAY, FIRST_DAY + 7 * DAY_MS, 3)
    assert [item[0] for item in result] == [FIRST_DAY + DAY_MS, FIRST_DAY + 3 * DAY_MS, FIRST_DAY + 5 * DAY_MS]
    assert [item[1] for item in result] == pytest.approx([0.05, 0.05, 0.04], abs=1e-12)


def test_widest_days_missing_day_raises() -> None:
    day_ms, open_, high, low = _day_bars([0.01, 0.05, 0.03, 0.05, 0.02, 0.04, 0.00])
    with pytest.raises(ValueError):
        widest_days(
            np.delete(day_ms, 3),
            np.delete(open_, 3),
            np.delete(high, 3),
            np.delete(low, 3),
            FIRST_DAY,
            FIRST_DAY + 7 * DAY_MS,
            3,
        )


# 9. half_spread_bps


def test_half_spread_bps() -> None:
    # (100.01 - 99.99) / (2 x 100) x 10,000 = 0.02 / 200 x 10,000 = 1.0.
    # (100.5 - 100) / (2 x 100.25) x 10,000 = 0.5 / 200.5 x 10,000 = 24.937655..., which is 24,938 thousandths.
    result = half_spread_bps(np.array([99.99, 100.0]), np.array([100.01, 100.5]))
    assert result[0] == pytest.approx(1.0, abs=1e-9)
    assert result[1] == pytest.approx(0.5 / 200.5 * 10_000, abs=1e-9)
    assert thousandths(result[1:]).tolist() == [24938]


# 10. room


def test_room() -> None:
    # Bid 100 x 1.5 = 150 USD and ask 101 x 0.9 = 90.9 USD: the ask side is below 100, so there is no room at 100.
    assert not room(np.array([100.0]), np.array([1.5]), np.array([101.0]), np.array([0.9]), 100.0)[0]
    # Bid 100 x 10 = 1,000 USD and ask 101 x 10 = 1,010 USD: room at 100, room at 1,000 (the bound is inside),
    # none at 10,000.
    fits = [
        room(np.array([100.0]), np.array([10.0]), np.array([101.0]), np.array([10.0]), size)[0]
        for size in (100.0, 1000.0, 10000.0)
    ]
    assert fits == [True, True, False]


# 11. part_a_hours


def _part_a_arrays() -> tuple[np.ndarray, ...]:
    times = second_times(DAY)
    sec_time = np.full(SECONDS, -1, dtype=np.int64)
    sec_bid = np.full(SECONDS, np.nan)
    sec_bid_qty = np.full(SECONDS, np.nan)
    sec_ask = np.full(SECONDS, np.nan)
    sec_ask_qty = np.full(SECONDS, np.nan)
    # Seconds 0 to 9: a quote stamped at the second itself, bid 99.99 and ask 100.01, sizes 20 and 20
    # (99.99 x 20 = 1,999.8 USD and 100.01 x 20 = 2,000.2 USD).
    for k in range(10):
        sec_time[k] = times[k]
        sec_bid[k], sec_ask[k] = 99.99, 100.01
        sec_bid_qty[k], sec_ask_qty[k] = 20.0, 20.0
    # Second 10: bid 100 and ask 100, a crossed quote (bid at or above ask), stamped at that second.
    sec_time[10] = times[10]
    sec_bid[10], sec_ask[10] = 100.0, 100.0
    sec_bid_qty[10], sec_ask_qty[10] = 1.0, 1.0
    # Second 3,611 (hour 1): a quote stamped 300,001 ms before it, older than 300 seconds. Hour 1 is used so that
    # the stamp stays inside the day and is not read as "no quote" (a negative stamp). Its sizes are 20 and 20, so
    # 99.9 x 20 = 1,998 USD and 100.1 x 20 = 2,002 USD would fit the 100 and the 1,000 USD sizes if a stale second
    # counted as in force.
    sec_time[3611] = times[3611] - 300_001
    sec_bid[3611], sec_ask[3611] = 99.9, 100.1
    sec_bid_qty[3611], sec_ask_qty[3611] = 20.0, 20.0
    # Second 7,200 (hour 2): bid 100 and ask 100.5, sizes 0.4 and 0.4 (40 USD and 40.2 USD).
    sec_time[7200] = times[7200]
    sec_bid[7200], sec_ask[7200] = 100.0, 100.5
    sec_bid_qty[7200], sec_ask_qty[7200] = 0.4, 0.4
    return sec_time, sec_bid, sec_bid_qty, sec_ask, sec_ask_qty, times


def test_part_a_hours() -> None:
    result = part_a_hours(*_part_a_arrays())
    expected_states = np.tile(np.array([0, 3600, 0, 0], dtype=np.int64), (24, 1))
    # Hour 0: seconds 0 to 9 in force (10), second 10 crossed (1), the other 3,600 - 11 = 3,589 without a quote.
    expected_states[0] = [10, 3589, 1, 0]
    # Hour 1: one stale quote, the other 3,599 seconds without a quote.
    expected_states[1] = [0, 3599, 0, 1]
    # Hour 2: one in-force second, the other 3,599 without a quote.
    expected_states[2] = [1, 3599, 0, 0]
    assert result.state_counts.dtype == np.int64
    assert result.state_counts.shape == (24, 4)
    assert np.array_equal(result.state_counts, expected_states)

    expected_room = np.zeros((24, 3), dtype=np.int64)
    expected_room[0] = [10, 10, 0]  # 1,999.8 and 2,000.2 USD fit 100 and 1,000, not 10,000. Hour 2 holds 40 USD.
    assert result.room_counts.dtype == np.int64
    assert np.array_equal(result.room_counts, expected_room)
    # Hour 1 holds only the stale second, which has room for 100 and 1,000 USD but is not in force, so it is not
    # counted at any size.
    assert result.room_counts[1].tolist() == [0, 0, 0]

    assert len(result.spread_counts) == 24
    # Hour 0: (100.01 - 99.99) / 200 x 10,000 = 1.0 basis point, 1,000 thousandths, ten times.
    assert result.spread_counts[0][0].tolist() == [1000]
    assert result.spread_counts[0][1].tolist() == [10]
    assert result.spread_median[0] == pytest.approx(1.0, abs=1e-12)
    # Hour 1: no in-force second.
    assert result.spread_counts[1][0].size == 0
    assert math.isnan(result.spread_median[1])
    # Hour 2: 0.5 / 200.5 x 10,000 = 24.9376... basis points, 24,938 thousandths.
    assert result.spread_counts[2][0].tolist() == [24938]
    assert result.spread_median[2] == pytest.approx(24.938, abs=1e-12)
    assert result.spread_median.dtype == np.float64
    assert result.spread_median.shape == (24,)
    for hour in range(3, 24):
        assert result.spread_counts[hour][0].size == 0
        assert math.isnan(result.spread_median[hour])


@pytest.mark.parametrize("position", range(6))
def test_part_a_hours_wrong_length_raises(position: int) -> None:
    arrays = list(_part_a_arrays())
    arrays[position] = arrays[position][:10]
    with pytest.raises(ValueError):
        part_a_hours(*arrays)


# 12. size_group


def test_size_group() -> None:
    # Bounds 50 to 200, 500 to 2,000 and 5,000 to 20,000, both ends inside.
    result = size_group(np.array([49.99, 50.0, 200.0, 200.01, 500.0, 2000.0, 5000.0, 20000.0, 20000.01]))
    assert result.dtype == np.int8
    assert result.tolist() == [-1, 0, 0, -1, 1, 1, 2, 2, -1]


# 13. walk_bps


def test_walk_bps() -> None:
    # |101.25 - 100| / 100 x 10,000 = 1.25 / 100 x 10,000 = 125.0 for an order of 3 fills.
    assert walk_bps(np.array([100.0]), np.array([101.25]), np.array([3]))[0] == pytest.approx(125.0, abs=1e-9)
    # One fill: exactly zero, whatever the last digit of its volume-weighted price says.
    single = walk_bps(np.array([100.0]), np.array([100.00000001]), np.array([1]))
    assert single[0] == 0.0
    assert math.copysign(1.0, single[0]) > 0


# 14. effective_cost_bps


def test_effective_cost_bps() -> None:
    bid = np.array([99.9, 99.9, 99.9])
    ask = np.array([100.1, 100.1, 100.1])
    # Mid 100. A buy at 100.1: +1 x (100.1 - 100) / 100 x 10,000 = +10.0. A sell at 99.9: -1 x (99.9 - 100) / 100
    # x 10,000 = +10.0. A buy at 99.95: (99.95 - 100) / 100 x 10,000 = -5.0, kept.
    result = effective_cost_bps(np.array([1, -1, 1]), np.array([100.1, 99.9, 99.95]), bid, ask)
    assert result.tolist() == pytest.approx([10.0, 10.0, -5.0], abs=1e-9)


# 15. part_b_hours

ORDER_OFFSETS = [10, 20, 30, 3_600_000, 3_600_010, 3_600_020]


def _part_b_arrays() -> dict[str, object]:
    start = day_start_ms(DAY)
    time = start + np.array(ORDER_OFFSETS, dtype=np.int64)
    # (a) buy, 1 fill, 100 USD. (b) sell, 2 fills, 150 USD, first 100, volume-weighted 99.5. (c) buy, 300 USD, in no
    # group. (d) buy, 3 fills, 1,000 USD, first 100, volume-weighted 100.5. (e) buy, 60 USD, no quote before it.
    # (f) sell, 70 USD, a quote 300,001 ms before it. The quotes of (a) to (d) are stamped 5 ms before them.
    q_time = time - 5
    q_time[4] = -1
    q_time[5] = time[5] - 300_001
    q_bid = np.array([99.9, 99.9, 99.9, 99.9, math.nan, 99.9])
    q_ask = np.array([100.1, 100.1, 100.1, 100.1, math.nan, 100.1])
    return {
        "time": time,
        "side": np.array([1, -1, 1, 1, 1, -1], dtype=np.int64),
        "fills": np.array([1, 2, 1, 3, 1, 1], dtype=np.int64),
        "notional": np.array([100.0, 150.0, 300.0, 1000.0, 60.0, 70.0]),
        "first_price": np.full(6, 100.0),
        "vwap": np.array([100.0, 99.5, 100.0, 100.5, 100.0, 100.0]),
        "q_time": q_time,
        "q_bid": q_bid,
        "q_ask": q_ask,
        "day_start_ms": start,
    }


def test_part_b_hours() -> None:
    result = part_b_hours(**_part_b_arrays())  # type: ignore[arg-type]
    assert result.orders.dtype == np.int64
    assert result.orders.shape == (24, 3)
    assert result.orders[0].tolist() == [2, 0, 0]
    assert result.orders[1].tolist() == [2, 1, 0]
    assert int(result.orders[2:].sum()) == 0
    assert result.other_orders.shape == (24,)
    assert result.other_orders[0] == 1
    assert int(result.other_orders[1:].sum()) == 0
    # Orders with two or more fills: (b) in hour 0 group 0, (d) in hour 1 group 1.
    assert result.walked[0].tolist() == [1, 0, 0]
    assert result.walked[1].tolist() == [0, 1, 0]

    # Hour 0 group 0 holds (a) and (b). Notionals 100 and 150 USD are 10,000 and 15,000 cents.
    assert result.notional_counts[0][0][0].tolist() == [10000, 15000]
    assert result.notional_counts[0][0][1].tolist() == [1, 1]
    # Walks: (a) 0 and (b) |99.5 - 100| / 100 x 10,000 = 50.0 basis points, 50,000 thousandths.
    # The median has rank (2 x 50 + 99) // 100 = 1, so it is the smaller walk, 0.0.
    assert result.walk_counts[0][0][0].tolist() == [0, 50000]
    assert result.walk_counts[0][0][1].tolist() == [1, 1]
    assert result.walk_median[0, 0] == 0.0
    # Costs against mid 100: (a) +1 x (100 - 100) / 100 x 10,000 = 0.0, (b) -1 x (99.5 - 100) / 100 x 10,000 = +50.0.
    assert result.cost_counts[0][0][0].tolist() == [0, 50000]
    assert result.cost_counts[0][0][1].tolist() == [1, 1]
    assert result.quote_state_counts.shape == (24, 3, 4)
    assert result.quote_state_counts[0, 0].tolist() == [2, 0, 0, 0]

    # Hour 1 group 0 holds (e) with no quote (code 1) and (f) with a stale quote (code 3): no cost value.
    assert result.quote_state_counts[1, 0].tolist() == [0, 1, 0, 1]
    assert result.cost_counts[1][0][0].size == 0
    # Hour 1 group 1 holds (d): walk |100.5 - 100| / 100 x 10,000 = 50.0 and
    # cost +1 x (100.5 - 100) / 100 x 10,000 = +50.0.
    assert result.walk_counts[1][1][0].tolist() == [50000]
    assert result.walk_median[1, 1] == pytest.approx(50.0, abs=1e-9)
    assert result.cost_counts[1][1][0].tolist() == [50000]
    assert result.cost_counts[1][1][1].tolist() == [1]
    assert result.quote_state_counts[1, 1].tolist() == [1, 0, 0, 0]
    # A cell without an order has an empty value count and a NaN median.
    assert result.walk_counts[2][0][0].size == 0
    assert math.isnan(result.walk_median[2, 0])
    assert result.quote_state_counts[2:].sum() == 0


def test_part_b_hours_crossed_quote_gives_no_cost() -> None:
    start = day_start_ms(DAY)
    time = start + np.array([10, 20, 30], dtype=np.int64)
    # Three buy orders in hour 0, all in group 0 (50 to 200 USD), each with its quote stamped 5 ms before it.
    # (a) 1 fill, 100.0 USD, quote 99.9 and 100.1, in force. (g) 2 fills, 100.2 USD, vwap 100.2, quote 100.0 and 100.0,
    # bid equal to ask. (h) 2 fills, 100.2 USD, vwap 100.2, quote 100.1 and 99.9, bid above ask.
    result = part_b_hours(
        time=time,
        side=np.array([1, 1, 1], dtype=np.int64),
        fills=np.array([1, 2, 2], dtype=np.int64),
        notional=np.array([100.0, 100.2, 100.2]),
        first_price=np.full(3, 100.0),
        vwap=np.array([100.0, 100.2, 100.2]),
        q_time=time - 5,
        q_bid=np.array([99.9, 100.0, 100.1]),
        q_ask=np.array([100.1, 100.0, 99.9]),
        day_start_ms=start,
    )
    # Three orders in hour 0 group 0, two of them with two or more fills.
    assert result.orders[0].tolist() == [3, 0, 0]
    assert result.walked[0].tolist() == [2, 0, 0]
    # (a) is code 0, (g) and (h) are code 2: one in force, none without a quote, two crossed, none stale.
    assert result.quote_state_counts[0, 0].tolist() == [1, 0, 2, 0]
    # Walks: (a) has one fill, so 0. (g) and (h) are |100.2 - 100| / 100 x 10,000 = 0.2 / 100 x 10,000 = 20.0 basis
    # points, 20,000 thousandths each: the value 0 once and the value 20,000 twice.
    assert result.walk_counts[0][0][0].tolist() == [0, 20000]
    assert result.walk_counts[0][0][1].tolist() == [1, 2]
    # Costs: only (a) has one, mid (99.9 + 100.1) / 2 = 100, so +1 x (100 - 100) / 100 x 10,000 = 0. A cost mask that
    # kept the crossed quotes would add 20,000 twice (mid 100 for both (g) and (h), +1 x (100.2 - 100) / 100 x 10,000).
    assert result.cost_counts[0][0][0].tolist() == [0]
    assert result.cost_counts[0][0][1].tolist() == [1]


def test_part_a_hours_refuses_a_quote_stamped_after_its_second() -> None:
    arrays = list(_part_a_arrays())
    sec_time = arrays[0].copy()
    times = arrays[5]
    # Second 5 carries a quote stamped 1 ms after that second.
    sec_time[5] = times[5] + 1
    arrays[0] = sec_time
    with pytest.raises(ValueError):
        part_a_hours(*arrays)


def test_part_b_hours_refuses_a_quote_stamped_after_its_order() -> None:
    arrays = _part_b_arrays()
    q_time = arrays["q_time"].copy()  # type: ignore[attr-defined]
    q_time[0] = arrays["time"][0] + 1  # type: ignore[index]
    arrays["q_time"] = q_time
    with pytest.raises(ValueError):
        part_b_hours(**arrays)  # type: ignore[arg-type]


def test_part_b_hours_refuses_a_quote_stamped_at_its_order() -> None:
    arrays = _part_b_arrays()
    q_time = arrays["q_time"].copy()  # type: ignore[attr-defined]
    q_time[0] = arrays["time"][0]  # type: ignore[index]
    arrays["q_time"] = q_time
    with pytest.raises(ValueError):
        part_b_hours(**arrays)  # type: ignore[arg-type]
    # One millisecond before the order is strictly before it: order (a) is in force, as is (b), so hour 0 group 0
    # holds two orders with code 0.
    q_time = q_time.copy()
    q_time[0] = arrays["time"][0] - 1  # type: ignore[index]
    arrays["q_time"] = q_time
    result = part_b_hours(**arrays)  # type: ignore[arg-type]
    assert result.quote_state_counts[0, 0].tolist() == [2, 0, 0, 0]


def test_part_b_hours_order_at_the_end_of_the_day_raises() -> None:
    arrays = _part_b_arrays()
    time = arrays["time"].copy()  # type: ignore[attr-defined]
    time[5] = arrays["day_start_ms"] + 86_400_000  # type: ignore[operator]
    arrays["time"] = time
    arrays["q_time"] = time - 5
    with pytest.raises(ValueError):
        part_b_hours(**arrays)  # type: ignore[arg-type]


def test_part_b_hours_unequal_lengths_raise() -> None:
    arrays = _part_b_arrays()
    arrays["side"] = arrays["side"][:5]  # type: ignore[index]
    with pytest.raises(ValueError):
        part_b_hours(**arrays)  # type: ignore[arg-type]


# 16. pair_estimates


def test_pair_estimates() -> None:
    time = _ints(0, 50, 200, 250, 351)
    side = _ints(1, -1, -1, 1, -1)
    price = np.array([100.5, 99.5, 100.5, 99.5, 99.5])
    # (0, 1): (100.5 - 99.5) / 100 x 10,000 / 2 = +50.0. (1, 2) has one side twice. (2, 3): the buy is order 3, so
    # (99.5 - 100.5) / 100 x 10,000 / 2 = -50.0, kept. (3, 4) is 101 ms apart.
    index, estimates = pair_estimates(time, side, price)
    assert index.dtype == np.int64
    assert estimates.dtype == np.float64
    assert index.tolist() == [0, 2]
    assert estimates.tolist() == pytest.approx([50.0, -50.0], abs=1e-9)


def test_pair_estimates_a_gap_of_exactly_100_ms_counts() -> None:
    # The last time 350 is exactly 100 ms after 250. Buy 99.5 and sell 99.5 give 0.0.
    time = _ints(0, 50, 200, 250, 350)
    side = _ints(1, -1, -1, 1, -1)
    price = np.array([100.5, 99.5, 100.5, 99.5, 99.5])
    index, estimates = pair_estimates(time, side, price)
    assert index.tolist() == [0, 2, 3]
    assert estimates.tolist() == pytest.approx([50.0, -50.0, 0.0], abs=1e-9)


@pytest.mark.parametrize("size", [0, 1])
def test_pair_estimates_fewer_than_two_orders(size: int) -> None:
    index, estimates = pair_estimates(_ints(*range(size)), _ints(*([1] * size)), np.full(size, 100.0))
    assert index.size == 0
    assert estimates.size == 0
    assert index.dtype == np.int64
    assert estimates.dtype == np.float64


# 17. check_coin


@pytest.mark.parametrize(
    ("estimate", "truth", "usable"),
    [
        # Thousandths e and t, usable when 4 x |e - t| <= max(1,000, |t|).
        (1.2, 1.0, True),  # 4 x 200 = 800 <= 1,000
        (1.3, 1.0, False),  # 4 x 300 = 1,200 > 1,000
        (1.25, 1.0, True),  # 4 x 250 = 1,000 <= 1,000, equal to the tolerance
        (2.4, 2.0, True),  # 4 x 400 = 1,600 <= max(1,000, 2,000) = 2,000
        (2.6, 2.0, False),  # 4 x 600 = 2,400 > 2,000
        (2.5, 2.0, True),  # 4 x 500 = 2,000 <= 2,000
    ],
)
def test_check_coin(estimate: float, truth: float, usable: bool) -> None:
    result = check_coin(_single(estimate), _single(truth))
    assert isinstance(result, PairCheck)
    assert result.pairs == 1
    assert result.usable is usable
    assert result.estimate_median == pytest.approx(estimate, abs=1e-12)
    assert result.true_median == pytest.approx(truth, abs=1e-12)
    assert result.tolerance == pytest.approx(max(0.25, 0.25 * truth), abs=1e-12)


def test_check_coin_without_a_pair_is_not_usable() -> None:
    empty = (np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64))
    result = check_coin(empty, empty)
    assert result.pairs == 0
    assert result.usable is False


def test_check_coin_unequal_numbers_of_values_raise() -> None:
    with pytest.raises(ValueError):
        check_coin(_pair((1000, 2000), (1, 1)), _pair((1000,), (1,)))


# 18. pooled_quantiles, too_few, median_of_medians


def test_pooled_quantiles() -> None:
    # The two parts merge to the values 1000, 2000, 3000, 4000 once each, as in the third test.
    result = pooled_quantiles([_pair((1000, 3000), (1, 1)), _pair((2000, 4000), (1, 1))])
    assert result == {50: 2.0, 75: 3.0, 90: 4.0, 99: 4.0}


def test_pooled_quantiles_without_a_value_are_nan() -> None:
    result = pooled_quantiles([])
    assert set(result) == set(LEVELS)
    assert all(math.isnan(value) for value in result.values())


def test_too_few() -> None:
    assert too_few(4, 1000)
    assert too_few(5, 199)
    assert not too_few(5, 200)


def test_median_of_medians() -> None:
    # The finite entries 1.0, 3.0 and 2.0 have the median 2.0.
    assert median_of_medians(np.array([1.0, math.nan, 3.0, 2.0])) == pytest.approx(2.0, abs=1e-12)
    assert math.isnan(median_of_medians(np.array([math.nan, math.nan])))
    # The finite entries 1, 2, 3 and 4 have the linear median (2 + 3) / 2 = 2.5. The lower-value rule of the pooled
    # quantiles would give 2.0.
    assert median_of_medians(np.array([1.0, math.nan, 2.0, 3.0, 4.0])) == pytest.approx(2.5, abs=1e-12)


# 19. median_notional_usd


def test_median_notional_usd() -> None:
    # Cents 10,000 and 15,000 once each: n = 2, rank (2 x 50 + 99) // 100 = 1, so 10,000 cents = 100.0 USD.
    assert median_notional_usd(_ints(10000, 15000), _ints(1, 1)) == 100.0
    # Counts 1 and 2: n = 3, rank (3 x 50 + 99) // 100 = 2, cumulative 1 and 3, so 15,000 cents = 150.0 USD.
    assert median_notional_usd(_ints(10000, 15000), _ints(1, 2)) == 150.0
    assert math.isnan(median_notional_usd(np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64)))
    # The wrong reading, not asserted: quantile_of_counts divides by 1000, so the same cent counts at level 50
    # would give 10.0 here, ten times too small.
