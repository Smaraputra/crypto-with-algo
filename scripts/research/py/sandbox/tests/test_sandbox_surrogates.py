"""Tests for sandbox.surrogates (block order, calendar positions, joint surrogates, block usage, sign surrogates)."""

from __future__ import annotations

import itertools

import numpy as np
import pandas as pd
import pytest

from r4.stats import circular_block_shuffle
from sandbox.bars import BAR_COLUMNS
from sandbox.measures import HOUR_MS, surrogate_bars
from sandbox.surrogates import BlockUsage, block_order, calendar_positions, joint_sign_surrogates, joint_surrogates

T0 = 1_704_067_200_000  # 2024-01-01 00:00 UTC
N_BARS = 25  # calendar positions 0 .. 24, so 24 return positions
ALL_RETURNS = set(range(1, N_BARS))


def _bars(step: float, positions: np.ndarray | None = None) -> pd.DataFrame:
    """Hourly bars at calendar positions: the return into position p is step * p, and the volume is p."""
    at = np.arange(N_BARS, dtype=np.int64) if positions is None else positions.astype(np.int64)
    close = (100.0 * np.exp(np.cumsum(step * np.arange(N_BARS, dtype=np.float64))))[at]
    return pd.DataFrame(
        {
            "openTime": T0 + at * HOUR_MS,
            "open": close * 0.999,
            "high": close * 1.002,
            "low": close * 0.998,
            "close": close,
            "volume": at.astype(np.float64),
            "quoteVolume": at * 10.0,
            "trades": at * 1.0,
            "takerBuyVolume": at / 2.0,
        }
    )


def _returns(bars: pd.DataFrame) -> np.ndarray:
    close = bars["close"].to_numpy()
    return np.log(close[1:] / close[:-1])


def _drawn_positions(bars: pd.DataFrame) -> list[int]:
    """The calendar positions behind a surrogate's rows, read from the volume."""
    return bars["volume"].to_numpy()[1:].astype(np.int64).tolist()


def _expected_positions(block_len: int, seed: int, present: set[int]) -> tuple[list[int], int]:
    """The return positions a coin keeps, in the drawn order, and the number of blocks that hold them."""
    blocks = [(block + 1).tolist() for block in block_order(N_BARS - 1, block_len, np.random.default_rng(seed))]
    kept = [block for block in blocks if set(block) <= present]
    return [position for block in kept for position in block], len(kept)


@pytest.mark.parametrize("n", [0, 1, 2, 7, 24, 25, 100])
@pytest.mark.parametrize("block_len", [1, 3, 6, 24, 200])
def test_1_block_order_matches_circular_block_shuffle(n: int, block_len: int) -> None:
    for seed in (0, 1, 2, 17, 12345):
        own_rng = np.random.default_rng(seed)
        reference_rng = np.random.default_rng(seed)
        blocks = block_order(n, block_len, own_rng)
        expected = circular_block_shuffle(np.arange(n), block_len, reference_rng)
        np.testing.assert_array_equal(np.concatenate(blocks), expected)
        # The same numbers were drawn, so both generators are left in the same state.
        assert own_rng.integers(0, 2**31) == reference_rng.integers(0, 2**31)


def test_1_block_sizes_with_a_short_block() -> None:
    blocks = block_order(7, 3, np.random.default_rng(4))
    assert sorted(len(block) for block in blocks) == [1, 3, 3]
    assert sorted(np.concatenate(blocks).tolist()) == list(range(7))


def test_2_identical_coins_get_identical_surrogates() -> None:
    bars = _bars(1e-4)
    frames, usage = joint_surrogates({"BBB": bars.copy(), "AAA": bars.copy()}, HOUR_MS, 4, np.random.default_rng(5))

    assert list(frames) == ["AAA", "BBB"]
    assert tuple(frames["AAA"].columns) == BAR_COLUMNS
    assert len(frames["AAA"]) == N_BARS
    pd.testing.assert_frame_equal(frames["AAA"], frames["BBB"], check_exact=True)
    assert usage == {"AAA": BlockUsage(6, 6), "BBB": BlockUsage(6, 6)}
    assert frames["AAA"]["quoteVolume"].isna().all()
    assert frames["AAA"]["trades"].isna().all()

    # For coins without gaps the draw is the single coin surrogate of measures.
    single = surrogate_bars(bars, 4, np.random.default_rng(5))
    pd.testing.assert_frame_equal(frames["AAA"], single, check_exact=True)


@pytest.mark.parametrize("seed", range(8))
def test_2_a_late_coin_uses_only_the_blocks_it_covers(seed: int) -> None:
    early = _bars(1e-4)
    late = _bars(-2e-4, np.arange(10, N_BARS))  # 15 bars, returns at positions 11 .. 24

    frames, usage = joint_surrogates({"EARLY": early, "LATE": late}, HOUR_MS, 4, np.random.default_rng(seed))
    expected, used = _expected_positions(4, seed, set(range(11, N_BARS)))
    surrogate = frames["LATE"]

    # The 14 returns hold two or three whole blocks out of the six, whatever the offset.
    assert used in (2, 3)
    assert usage == {"EARLY": BlockUsage(6, 6), "LATE": BlockUsage(6, used)}
    assert len(frames["EARLY"]) == N_BARS
    assert len(surrogate) == 1 + 4 * used
    assert _drawn_positions(surrogate) == expected
    np.testing.assert_allclose(_returns(surrogate), -2e-4 * np.array(expected), rtol=0.0, atol=1e-12)
    own = _returns(late)
    assert all(np.min(np.abs(own - value)) < 1e-12 for value in _returns(surrogate))
    np.testing.assert_array_equal(surrogate["openTime"].to_numpy(), late["openTime"].to_numpy()[: len(surrogate)])
    for column in ("open", "high", "low", "close", "volume", "takerBuyVolume"):
        assert surrogate.loc[0, column] == late.loc[0, column]
    np.testing.assert_allclose(surrogate["high"] / surrogate["close"], 1.002, rtol=1e-12)
    np.testing.assert_allclose(surrogate["low"] / surrogate["close"], 0.998, rtol=1e-12)
    np.testing.assert_allclose(surrogate["takerBuyVolume"], surrogate["volume"] / 2.0, rtol=0.0, atol=1e-12)


def test_3_coins_draw_the_same_calendar_positions_in_the_same_order() -> None:
    frames, usage = joint_surrogates({"UP": _bars(1e-4), "DOWN": _bars(-2e-4)}, HOUR_MS, 5, np.random.default_rng(11))
    up = np.rint(_returns(frames["UP"]) / 1e-4).astype(np.int64)
    down = np.rint(_returns(frames["DOWN"]) / -2e-4).astype(np.int64)

    np.testing.assert_array_equal(up, down)
    assert sorted(up.tolist()) == sorted(ALL_RETURNS)
    np.testing.assert_allclose(_returns(frames["UP"]), 1e-4 * up, rtol=0.0, atol=1e-12)
    np.testing.assert_allclose(_returns(frames["DOWN"]), -2e-4 * up, rtol=0.0, atol=1e-12)
    expected, used = _expected_positions(5, 11, ALL_RETURNS)
    assert up.tolist() == expected
    # 24 returns in blocks of 5 are four whole blocks and one of 4.
    assert used == 5
    assert usage == {"UP": BlockUsage(5, 5), "DOWN": BlockUsage(5, 5)}


def test_4_a_gap_drops_blocks_of_one_bar_for_that_coin_only() -> None:
    full = _bars(1e-4)
    # No bar at position 12, so no return at position 12 or 13.
    holed = _bars(-2e-4, np.delete(np.arange(N_BARS), 12))

    frames, usage = joint_surrogates({"FULL": full, "HOLED": holed}, HOUR_MS, 1, np.random.default_rng(3))

    assert usage == {"FULL": BlockUsage(24, 24), "HOLED": BlockUsage(24, 22)}
    assert len(frames["FULL"]) == N_BARS
    assert len(frames["HOLED"]) == 23
    assert sorted(_drawn_positions(frames["HOLED"])) == sorted(ALL_RETURNS - {12, 13})


@pytest.mark.parametrize("seed", range(8))
def test_4_a_gap_drops_the_blocks_that_touch_it(seed: int) -> None:
    full = _bars(1e-4)
    holed = _bars(-2e-4, np.delete(np.arange(N_BARS), 12))

    frames, usage = joint_surrogates({"FULL": full, "HOLED": holed}, HOUR_MS, 4, np.random.default_rng(seed))
    expected, used = _expected_positions(4, seed, ALL_RETURNS - {12, 13})

    # Positions 12 and 13 sit in one block of 4 or in two neighbouring ones.
    assert used in (4, 5)
    assert usage == {"FULL": BlockUsage(6, 6), "HOLED": BlockUsage(6, used)}
    assert sorted(_drawn_positions(frames["FULL"])) == sorted(ALL_RETURNS)
    surrogate = frames["HOLED"]
    assert len(surrogate) == 1 + 4 * used
    assert _drawn_positions(surrogate) == expected
    np.testing.assert_allclose(_returns(surrogate), -2e-4 * np.array(expected), rtol=0.0, atol=1e-12)
    np.testing.assert_array_equal(surrogate["openTime"].to_numpy(), holed["openTime"].to_numpy()[: len(surrogate)])


def test_4_a_coin_without_a_usable_block_keeps_its_first_bar() -> None:
    sparse = _bars(-2e-4, np.array([0, 2, 4]))  # no two bars are neighbours

    frames, usage = joint_surrogates({"FULL": _bars(1e-4), "SPARSE": sparse}, HOUR_MS, 4, np.random.default_rng(0))

    assert usage["SPARSE"] == BlockUsage(6, 0)
    assert tuple(frames["SPARSE"].columns) == BAR_COLUMNS
    assert len(frames["SPARSE"]) == 1
    assert frames["SPARSE"].loc[0, "close"] == sparse.loc[0, "close"]
    assert frames["SPARSE"].loc[0, "openTime"] == T0


def test_5_seeds_and_untouched_inputs() -> None:
    inputs = {"A": _bars(1e-4), "B": _bars(-2e-4, np.arange(3, N_BARS))}
    before = {symbol: bars.copy(deep=True) for symbol, bars in inputs.items()}

    first, first_usage = joint_surrogates(inputs, HOUR_MS, 4, np.random.default_rng(1))
    again, again_usage = joint_surrogates(dict(reversed(inputs.items())), HOUR_MS, 4, np.random.default_rng(1))
    other, _ = joint_surrogates(inputs, HOUR_MS, 4, np.random.default_rng(2))

    assert first_usage == again_usage
    for symbol in inputs:
        pd.testing.assert_frame_equal(first[symbol], again[symbol], check_exact=True)
        pd.testing.assert_frame_equal(inputs[symbol], before[symbol], check_exact=True)
    assert not np.array_equal(first["A"]["close"].to_numpy(), other["A"]["close"].to_numpy())


def test_5_refusals() -> None:
    bars = _bars(1e-4)
    rng = np.random.default_rng(0)

    for n, block_len in ((5, 0), (5, -1), (-1, 3)):
        with pytest.raises(ValueError):
            block_order(n, block_len, rng)

    np.testing.assert_array_equal(calendar_positions(np.array([T0, T0 + 2 * HOUR_MS]), T0, HOUR_MS), [0, 2])
    for open_time in (
        np.array([T0 - HOUR_MS, T0]),
        np.array([T0, T0 + HOUR_MS // 2]),
        np.array([T0, T0]),
        np.array([T0 + HOUR_MS, T0]),
    ):
        with pytest.raises(ValueError):
            calendar_positions(open_time, T0, HOUR_MS)

    zero_low = bars.copy()
    zero_low.loc[3, "low"] = 0.0
    missing_close = bars.copy()
    missing_close.loc[3, "close"] = np.nan
    infinite_open = bars.copy()
    infinite_open.loc[3, "open"] = np.inf
    off_grid = bars.assign(openTime=bars["openTime"] + HOUR_MS // 2)
    bad_inputs: list[dict[str, pd.DataFrame]] = [
        {},
        {"A": bars.iloc[:1]},
        {"A": zero_low},
        {"A": missing_close},
        {"A": infinite_open},
        {"A": bars.drop(columns=["volume"])},
        {"A": bars, "B": off_grid},
    ]
    for bad in bad_inputs:
        with pytest.raises(ValueError):
            joint_surrogates(bad, HOUR_MS, 4, rng)

    with pytest.raises(ValueError):
        joint_surrogates({"A": bars}, HOUR_MS, 0, rng)
    bad_rng: object = 7
    with pytest.raises(TypeError):
        joint_surrogates({"A": bars}, HOUR_MS, 4, bad_rng)


# 6. The joint sign surrogate.


def _sign_inputs() -> dict[str, pd.DataFrame]:
    """Four coins on one calendar: whole, listed later, with a gap at position 12, and falling."""
    return {
        "UP": _bars(1e-4),
        "LATE": _bars(-2e-4, np.arange(10, N_BARS)),
        "HOLED": _bars(3e-4, np.delete(np.arange(N_BARS), 12)),
        "DOWN": _bars(-1e-4),
    }


def _reference_signs(seed: int) -> np.ndarray:
    """The signs of one draw: one per calendar position, taken in one call."""
    return np.where(np.random.default_rng(seed).integers(0, 2, size=N_BARS) == 1, 1.0, -1.0)


def _sign_by_time(real: pd.DataFrame, surrogate: pd.DataFrame) -> dict[int, int]:
    """The sign each bar after the first got, by open time: the surrogate return over the real return."""
    ratio = _returns(surrogate) / _returns(real)
    np.testing.assert_allclose(np.abs(ratio), 1.0, rtol=0.0, atol=1e-9)
    times = real["openTime"].to_numpy()[1:].tolist()
    return dict(zip(times, np.sign(ratio).astype(np.int64).tolist(), strict=True))


@pytest.mark.parametrize("seed", range(4))
def test_6_sign_surrogates_keep_the_absolute_returns_and_the_calendar(seed: int) -> None:
    inputs = _sign_inputs()

    frames = joint_sign_surrogates(inputs, HOUR_MS, np.random.default_rng(seed))

    assert list(frames) == sorted(inputs)
    for symbol, real in inputs.items():
        surrogate = frames[symbol]
        assert tuple(surrogate.columns) == BAR_COLUMNS
        assert len(surrogate) == len(real)
        np.testing.assert_array_equal(surrogate["openTime"].to_numpy(), real["openTime"].to_numpy())
        np.testing.assert_allclose(np.abs(_returns(surrogate)), np.abs(_returns(real)), rtol=0.0, atol=1e-12)
        np.testing.assert_array_equal(surrogate["volume"].to_numpy(), real["volume"].to_numpy())
        assert surrogate["quoteVolume"].isna().all()
        assert surrogate["trades"].isna().all()


@pytest.mark.parametrize("seed", range(4))
def test_6_sign_surrogates_leave_bar_zero_unchanged(seed: int) -> None:
    inputs = _sign_inputs()

    frames = joint_sign_surrogates(inputs, HOUR_MS, np.random.default_rng(seed))

    for symbol, real in inputs.items():
        for column in ("openTime", "open", "high", "low", "close", "volume", "takerBuyVolume"):
            assert frames[symbol].loc[0, column] == real.loc[0, column]


@pytest.mark.parametrize("seed", range(6))
def test_6_every_coin_gets_the_sign_of_the_calendar_position(seed: int) -> None:
    inputs = _sign_inputs()
    reference = _reference_signs(seed)

    frames = joint_sign_surrogates(inputs, HOUR_MS, np.random.default_rng(seed))

    by_symbol = {symbol: _sign_by_time(real, frames[symbol]) for symbol, real in inputs.items()}
    seen: set[int] = set()
    for signs in by_symbol.values():
        for open_time, sign in signs.items():
            assert sign == reference[(open_time - T0) // HOUR_MS]
            seen.add(sign)
    assert seen == {-1, 1}
    for first, second in itertools.combinations(by_symbol, 2):
        shared = by_symbol[first].keys() & by_symbol[second].keys()
        assert shared
        assert all(by_symbol[first][open_time] == by_symbol[second][open_time] for open_time in shared)

    # The bar after the gap has the real return across the gap, times the sign of its own position.
    holed = frames["HOLED"]
    row = int(np.flatnonzero(holed["openTime"].to_numpy() == T0 + 13 * HOUR_MS)[0])
    assert _returns(holed)[row - 1] == pytest.approx(reference[13] * 3e-4 * (12 + 13), abs=1e-12)


def test_6_the_draw_is_one_integer_call_over_the_whole_calendar() -> None:
    rng = np.random.default_rng(3)
    reference = np.random.default_rng(3)

    frames = joint_sign_surrogates(_sign_inputs(), HOUR_MS, rng)

    reference.integers(0, 2, size=N_BARS)
    # Nothing else was drawn, so both generators are left in the same state.
    assert rng.integers(0, 2**31) == reference.integers(0, 2**31)
    signs = _reference_signs(3)
    expected = {T0 + position * HOUR_MS: int(signs[position]) for position in range(1, N_BARS)}
    assert _sign_by_time(_bars(1e-4), frames["UP"]) == expected


def test_6_a_flipped_bar_is_mirrored_about_the_previous_close() -> None:
    plain = _bars(1e-4)
    real = plain.assign(open=plain["close"] * 0.9995, takerBuyVolume=plain["volume"] * 0.3)
    reference = _reference_signs(0)
    assert (reference[1:] < 0.0).any()
    assert (reference[1:] > 0.0).any()

    surrogate = joint_sign_surrogates({"A": real}, HOUR_MS, np.random.default_rng(0))["A"]

    for i in range(1, N_BARS):
        close = real.loc[i, "close"]
        if reference[i] < 0.0:
            expected = (close / real.loc[i, "open"], close / real.loc[i, "low"], close / real.loc[i, "high"])
            taker = real.loc[i, "volume"] - real.loc[i, "takerBuyVolume"]
        else:
            expected = (real.loc[i, "open"] / close, real.loc[i, "high"] / close, real.loc[i, "low"] / close)
            taker = real.loc[i, "takerBuyVolume"]
        new_close = surrogate.loc[i, "close"]
        got = (
            surrogate.loc[i, "open"] / new_close,
            surrogate.loc[i, "high"] / new_close,
            surrogate.loc[i, "low"] / new_close,
        )
        np.testing.assert_allclose(got, expected, rtol=1e-12)
        assert surrogate.loc[i, "takerBuyVolume"] == pytest.approx(taker, rel=1e-12)
        assert surrogate.loc[i, "volume"] == real.loc[i, "volume"]


@pytest.mark.parametrize("seed", range(6))
def test_6_surrogate_bars_keep_their_low_below_and_high_above(seed: int) -> None:
    frames = joint_sign_surrogates(_sign_inputs(), HOUR_MS, np.random.default_rng(seed))

    for surrogate in frames.values():
        body_low = np.minimum(surrogate["open"], surrogate["close"])
        body_high = np.maximum(surrogate["open"], surrogate["close"])
        assert (surrogate["low"] <= body_low).all()
        assert (surrogate["high"] >= body_high).all()
        assert (surrogate["low"] <= surrogate["high"]).all()


def test_6_drift_is_removed() -> None:
    rising = _bars(1e-3)
    assert (_returns(rising) > 0.0).all()

    means = [
        _returns(joint_sign_surrogates({"A": rising}, HOUR_MS, np.random.default_rng(seed))["A"]).mean()
        for seed in range(200)
    ]

    # The real mean return is 0.0125. The mean over 200 draws has a standard deviation near 0.0002.
    assert abs(float(np.mean(means))) < 3e-3
    one = joint_sign_surrogates({"A": rising}, HOUR_MS, np.random.default_rng(0))["A"]
    steps = np.diff(one["close"].to_numpy())
    assert (steps > 0.0).any()
    assert (steps < 0.0).any()


def test_6_sign_surrogates_are_deterministic_and_do_not_depend_on_the_coins_given() -> None:
    inputs = _sign_inputs()

    first = joint_sign_surrogates(inputs, HOUR_MS, np.random.default_rng(1))
    again = joint_sign_surrogates(dict(reversed(inputs.items())), HOUR_MS, np.random.default_rng(1))
    other = joint_sign_surrogates(inputs, HOUR_MS, np.random.default_rng(2))
    alone = joint_sign_surrogates({"UP": inputs["UP"]}, HOUR_MS, np.random.default_rng(1))

    for symbol in inputs:
        pd.testing.assert_frame_equal(first[symbol], again[symbol], check_exact=True)
    pd.testing.assert_frame_equal(first["UP"], alone["UP"], check_exact=True)
    assert not np.array_equal(first["UP"]["close"].to_numpy(), other["UP"]["close"].to_numpy())


def test_6_sign_surrogates_leave_their_inputs_untouched() -> None:
    inputs = _sign_inputs()
    before = {symbol: bars.copy(deep=True) for symbol, bars in inputs.items()}

    joint_sign_surrogates(inputs, HOUR_MS, np.random.default_rng(1))

    for symbol, bars in inputs.items():
        pd.testing.assert_frame_equal(bars, before[symbol], check_exact=True)


def test_6_sign_surrogate_refusals() -> None:
    bars = _bars(1e-4)
    rng = np.random.default_rng(0)

    zero_low = bars.copy()
    zero_low.loc[3, "low"] = 0.0
    missing_close = bars.copy()
    missing_close.loc[3, "close"] = np.nan
    infinite_open = bars.copy()
    infinite_open.loc[3, "open"] = np.inf
    off_grid = bars.assign(openTime=bars["openTime"] + HOUR_MS // 2)
    bad_inputs: list[dict[str, pd.DataFrame]] = [
        {},
        {"A": bars.iloc[:1]},
        {"A": zero_low},
        {"A": missing_close},
        {"A": infinite_open},
        {"A": bars.drop(columns=["volume"])},
        {"A": bars, "B": off_grid},
        {"A": bars.iloc[::-1].reset_index(drop=True)},
    ]
    for bad in bad_inputs:
        with pytest.raises(ValueError):
            joint_sign_surrogates(bad, HOUR_MS, rng)

    with pytest.raises(ValueError):
        joint_sign_surrogates({"A": bars}, 0, rng)
    bad_rng: object = 7
    with pytest.raises(TypeError):
        joint_sign_surrogates({"A": bars}, HOUR_MS, bad_rng)
