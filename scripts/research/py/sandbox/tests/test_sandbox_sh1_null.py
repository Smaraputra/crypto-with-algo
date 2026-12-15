"""Tests for sandbox.sh1_null: the registered null `joint-sign-flip-keep-drift` of study SH1.

Small frames are written by hand or drawn with seeds 45,200 to 45,299 only, each written as an integer literal at its
call. Every hand case states its arithmetic in a comment (nothing here was run when it was written). No test reads a
file of a pull.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from sandbox import sh1_frames, sh1_null, surrogates, t1_bars
from sandbox.bars import BAR_COLUMNS
from sandbox.sh1_null import NULL_NAME, joint_keep_drift_surrogates, keep_drift_closes

STEP = 300_000
BASE = 1_577_836_800_000
VALUE_COLUMNS = ("openTime", "open", "high", "low", "close", "volume", "quoteVolume", "trades", "takerBuyVolume")


def coin_frame(rng: np.random.Generator, start: int, n: int, gap_rows: tuple[int, ...] = ()) -> pd.DataFrame:
    """n bars from calendar position `start`, each row in `gap_rows` following 3 missing positions. Prices are positive
    and every range is valid (the high is above the open and the close, the low below both). The log return of a bar
    is 0.01 times a normal draw plus a drift of 0.0005."""
    steps = np.ones(n, dtype=np.int64)
    steps[0] = 0
    for row in gap_rows:
        steps[row] += 3
    positions = start + np.cumsum(steps)
    close = 100.0 * np.exp(np.cumsum(0.01 * rng.standard_normal(n) + 0.0005))
    open_ = np.concatenate(([100.0], close[:-1]))
    high = np.maximum(open_, close) * (1.0 + 0.002 * np.abs(rng.standard_normal(n)))
    low = np.minimum(open_, close) * (1.0 - 0.002 * np.abs(rng.standard_normal(n)))
    volume = rng.uniform(1.0, 10.0, n)
    taker = volume * rng.uniform(0.05, 0.95, n)
    return pd.DataFrame(
        {
            "openTime": BASE + positions * STEP,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "quoteVolume": volume * close,
            "trades": rng.integers(10, 100, n).astype(np.float64),
            "takerBuyVolume": taker,
        }
    )


def make_frames(rng: np.random.Generator) -> dict[str, pd.DataFrame]:
    """Three coins on one grid of 400 calendar positions (0 to 399). AAA has 400 bars. BBB has 394 bars and two gaps of
    3 positions each, so it spans 393 + 6 = 399 positions after its start, so it ends at 399. CCC is listed 60
    positions late: 340 bars from position 60 to 60 + 339 = 399."""
    return {
        "AAA": coin_frame(rng, 0, 400),
        "BBB": coin_frame(rng, 0, 394, (100, 250)),
        "CCC": coin_frame(rng, 60, 340),
    }


def log_returns(close: np.ndarray) -> np.ndarray:
    return np.log(close[1:] / close[:-1])


def flipped_by_time(frame: pd.DataFrame, flipped: np.ndarray) -> dict[int, bool]:
    return dict(zip(frame["openTime"].tolist(), flipped.tolist(), strict=True))


# Test 1: the helper by hand


def test_1_keep_drift_closes_by_hand() -> None:
    closes = np.array([100.0, 110.0, 99.0, 108.9])
    signs = np.array([1.0, 1.0, -1.0, 1.0])
    # Prefix 1. Returns: r1 = ln(110 / 100) = ln 1.1, r2 = ln(99 / 110) = ln 0.9, r3 = ln(108.9 / 99) = ln 1.1.
    # m = (2 ln 1.1 + ln 0.9) / 3. Bars 1 and 3 keep their sign, bar 2 is flipped: m - (r2 - m) = 2m - ln 0.9.
    # New returns: [ln 1.1, 2m - ln 0.9, ln 1.1]. New closes: 100, 100 e^(ln 1.1), that times e^(2m - ln 0.9), then
    # that times e^(ln 1.1).
    r1, r2, r3 = math.log(110 / 100), math.log(99 / 110), math.log(108.9 / 99)
    m = (r1 + r2 + r3) / 3
    new_returns = [r1, 2 * m - r2, r3]
    expected = [100.0]
    for value in new_returns:
        expected.append(expected[-1] * math.exp(value))
    out, drift = keep_drift_closes(closes, signs, 1)
    np.testing.assert_allclose(out, expected, rtol=1e-12, atol=0.0)
    assert abs(drift - m) < 1e-15
    assert out[0] == 100.0

    # Prefix 2. The first two closes are as given. Returns from bar 2: r2 = ln 0.9 and r3 = ln 1.1, so
    # m = (ln 0.9 + ln 1.1) / 2 = ln(0.99) / 2. signs[2:] = [-1, +1]: new returns [2m - ln 0.9, ln 1.1].
    # New closes: 100, 110, 110 e^(2m - ln 0.9), that times e^(ln 1.1).
    m2 = (r2 + r3) / 2
    expected2 = [100.0, 110.0]
    for value in (2 * m2 - r2, r3):
        expected2.append(expected2[-1] * math.exp(value))
    out2, drift2 = keep_drift_closes(closes, signs, 2)
    assert out2[:2].tolist() == [100.0, 110.0]
    np.testing.assert_allclose(out2, expected2, rtol=1e-12, atol=0.0)
    assert abs(drift2 - m2) < 1e-15
    # The signs before the prefix are not read.
    out3, _ = keep_drift_closes(closes, np.array([0.0, math.nan, -1.0, 1.0]), 2)
    assert out3.tolist() == out2.tolist()

    # Prefix equal to the number of closes: a copy, and m is NaN.
    out4, drift4 = keep_drift_closes(closes, signs, 4)
    assert out4.tolist() == closes.tolist()
    assert out4 is not closes
    out4[0] = 1.0
    assert closes[0] == 100.0
    assert math.isnan(drift4)


@pytest.mark.parametrize(
    ("closes", "signs", "prefix", "error"),
    [
        (np.ones((2, 2)), np.ones(2), 1, ValueError),
        (np.array([100.0, math.nan, 100.0]), np.ones(3), 1, ValueError),
        (np.array([100.0, math.inf, 100.0]), np.ones(3), 1, ValueError),
        (np.array([100.0, 0.0, 100.0]), np.ones(3), 1, ValueError),
        (np.array([100.0, -1.0, 100.0]), np.ones(3), 1, ValueError),
        (np.array([100.0]), np.ones(1), 1, ValueError),
        (np.array([100.0, 101.0, 102.0]), np.ones(2), 1, ValueError),
        (np.array([100.0, 101.0, 102.0]), np.array([1.0, 0.5, 1.0]), 1, ValueError),
        (np.array([100.0, 101.0, 102.0]), np.array([1.0, 1.0, math.nan]), 1, ValueError),
        (np.array([100.0, 101.0, 102.0]), np.ones(3), 0, ValueError),
        (np.array([100.0, 101.0, 102.0]), np.ones(3), 4, ValueError),
        (np.array([100.0, 101.0, 102.0]), np.ones(3), True, TypeError),
        (np.array([100.0, 101.0, 102.0]), np.ones(3), 1.0, TypeError),
        (np.array([100.0, 101.0, 102.0]), np.ones(3), "1", TypeError),
    ],
)
def test_1_b_keep_drift_closes_refusals(closes: Any, signs: Any, prefix: Any, error: type[Exception]) -> None:
    with pytest.raises(error):
        keep_drift_closes(closes, signs, prefix)


# Test 2: properties on drawn frames


def test_2_properties_on_drawn_frames() -> None:
    frames = make_frames(np.random.default_rng(45201))
    out, sources = joint_keep_drift_surrogates(frames, STEP, np.random.default_rng(45202), with_source=True)
    assert list(out) == sorted(frames)
    for symbol, real in frames.items():
        got = out[symbol]
        flipped = sources[symbol].flipped
        assert list(got.columns) == list(BAR_COLUMNS)
        assert len(got) == len(real)
        np.testing.assert_array_equal(got["openTime"].to_numpy(), real["openTime"].to_numpy())
        np.testing.assert_array_equal(got["volume"].to_numpy(), real["volume"].to_numpy())
        # The coin's first bar is as given in the six value columns (its quoteVolume and trades are NaN here).
        for column in ("open", "high", "low", "close", "volume", "takerBuyVolume"):
            assert got[column].iloc[0] == real[column].iloc[0]
        assert np.isnan(got["quoteVolume"].to_numpy()).all()
        assert np.isnan(got["trades"].to_numpy()).all()
        assert not flipped[0]
        assert flipped.any()
        # From the second bar on: |new return - m| = |real return - m|, with m the mean of the real returns.
        real_returns = log_returns(real["close"].to_numpy())
        drift = float(np.mean(real_returns))
        new_returns = log_returns(got["close"].to_numpy())
        np.testing.assert_allclose(np.abs(new_returns - drift), np.abs(real_returns - drift), rtol=0.0, atol=1e-12)
        # The taker-buy volume of a flipped bar is the volume less the real value.
        real_taker = real["takerBuyVolume"].to_numpy()
        expected_taker = np.where(flipped, real["volume"].to_numpy() - real_taker, real_taker)
        np.testing.assert_allclose(got["takerBuyVolume"].to_numpy(), expected_taker, rtol=1e-12, atol=0.0)
        # Every surrogate bar is a valid bar.
        assert not t1_bars.bad_range_mask(got).any()


# Test 3: one sign per calendar position


def test_3_one_sign_per_calendar_position_for_all_coins() -> None:
    frames = make_frames(np.random.default_rng(45210))
    _out, sources = joint_keep_drift_surrogates(frames, STEP, np.random.default_rng(45211), with_source=True)
    flips = {symbol: flipped_by_time(frames[symbol], sources[symbol].flipped) for symbol in frames}
    firsts = {symbol: int(frames[symbol]["openTime"].iloc[0]) for symbol in frames}
    names = sorted(frames)
    for i, first_name in enumerate(names):
        for second_name in names[i + 1 :]:
            common = set(flips[first_name]) & set(flips[second_name])
            common -= {firsts[first_name], firsts[second_name]}
            assert len(common) > 100
            for open_time in common:
                assert flips[first_name][open_time] == flips[second_name][open_time]

    # The same generator state gives the same frames bit for bit, another seed gives other frames.
    one = joint_keep_drift_surrogates(frames, STEP, np.random.default_rng(45212))
    two = joint_keep_drift_surrogates(frames, STEP, np.random.default_rng(45212))
    other = joint_keep_drift_surrogates(frames, STEP, np.random.default_rng(45213))
    for symbol in frames:
        pd.testing.assert_frame_equal(one[symbol], two[symbol], check_exact=True)
        assert not one[symbol]["close"].equals(other[symbol]["close"])


# Test 4: the tie to the sign null


def test_4_ties_to_the_sign_null() -> None:
    frames = make_frames(np.random.default_rng(45220))
    keep, keep_sources = joint_keep_drift_surrogates(frames, STEP, np.random.default_rng(45221), with_source=True)
    sign, sign_sources = surrogates.joint_sign_surrogates(frames, STEP, np.random.default_rng(45221), with_source=True)
    for symbol in frames:
        for column in ("openTime", "volume", "takerBuyVolume"):
            np.testing.assert_array_equal(keep[symbol][column].to_numpy(), sign[symbol][column].to_numpy())
        np.testing.assert_array_equal(keep_sources[symbol].flipped, sign_sources[symbol].flipped)
        np.testing.assert_array_equal(keep_sources[symbol].index, sign_sources[symbol].index)
        for column in ("open", "high", "low"):
            keep_ratio = keep[symbol][column].to_numpy() / keep[symbol]["close"].to_numpy()
            sign_ratio = sign[symbol][column].to_numpy() / sign[symbol]["close"].to_numpy()
            np.testing.assert_allclose(keep_ratio, sign_ratio, rtol=1e-12, atol=0.0)

    # Closes that alternate between two values: 201 bars have 200 returns, +x and -x in turn, 100 of each, so the mean
    # return is zero up to rounding (x = ln 1.1, and ln(100 / 110) is -x up to one rounding). Then m' is about 0 and
    # the two nulls chain the same returns up to about 200 * 2m' of drift, far below the tolerance.
    zero_mean: dict[str, pd.DataFrame] = {}
    for name, (low_close, high_close) in (("AAA", (100.0, 110.0)), ("BBB", (50.0, 55.0))):
        close = np.where(np.arange(201) % 2 == 0, low_close, high_close)
        open_ = np.concatenate(([low_close], close[:-1]))
        volume = 1.0 + np.arange(201) % 3
        zero_mean[name] = pd.DataFrame(
            {
                "openTime": BASE + np.arange(201, dtype=np.int64) * STEP,
                "open": open_,
                "high": np.maximum(open_, close) * 1.01,
                "low": np.minimum(open_, close) * 0.99,
                "close": close,
                "volume": volume,
                "quoteVolume": volume * close,
                "trades": np.full(201, 7.0),
                "takerBuyVolume": 0.5 * volume,
            }
        )
    keep_zero = joint_keep_drift_surrogates(zero_mean, STEP, np.random.default_rng(45222))
    sign_zero = surrogates.joint_sign_surrogates(zero_mean, STEP, np.random.default_rng(45222))
    for name in zero_mean:
        np.testing.assert_allclose(keep_zero[name]["close"].to_numpy(), sign_zero[name]["close"].to_numpy(), rtol=1e-9)


# Test 5: from_idx


def test_5_from_idx() -> None:
    rng = np.random.default_rng(45230)
    frames = make_frames(rng)
    frames["DDD"] = coin_frame(rng, 200, 200)  # its first bar is at calendar position 200, 200 bars to position 399
    base = min(int(frame["openTime"].iloc[0]) for frame in frames.values())
    out, sources = joint_keep_drift_surrogates(frames, STEP, np.random.default_rng(45231), 150, with_source=True)
    default, default_sources = joint_keep_drift_surrogates(frames, STEP, np.random.default_rng(45231), with_source=True)
    for symbol, real in frames.items():
        got = out[symbol]
        position = (real["openTime"].to_numpy() - base) // STEP
        below = position < 150
        prefix = max(int(below.sum()), 1)
        # Every bar at a position below 150 is as given in all nine columns (NaN equals NaN here).
        for column in VALUE_COLUMNS:
            np.testing.assert_array_equal(got[column].to_numpy()[below], real[column].to_numpy()[below])
        # The first bar is as given in all nine columns whatever its position: a from_idx above 1 keeps quoteVolume.
        for column in VALUE_COLUMNS:
            assert got[column].iloc[0] == real[column].iloc[0]
        # m is the mean of the real returns from the prefix on only, and the property holds from the prefix on.
        real_returns = log_returns(real["close"].to_numpy())[prefix - 1 :]
        drift = float(np.mean(real_returns))
        new_returns = log_returns(got["close"].to_numpy())[prefix - 1 :]
        np.testing.assert_allclose(np.abs(new_returns - drift), np.abs(real_returns - drift), rtol=0.0, atol=1e-12)
        # The signs drawn do not depend on from_idx: from position 150 on the same bars are flipped as in the default.
        late = position >= 150
        np.testing.assert_array_equal(sources[symbol].flipped[late], default_sources[symbol].flipped[late])
        assert not sources[symbol].flipped[:prefix].any()
    assert int(((frames["DDD"]["openTime"].to_numpy() - base) // STEP)[0]) == 200

    # The default call equals the call with from_idx 1, bit for bit.
    explicit = joint_keep_drift_surrogates(frames, STEP, np.random.default_rng(45232), 1)
    implicit = joint_keep_drift_surrogates(frames, STEP, np.random.default_rng(45232))
    for symbol in frames:
        pd.testing.assert_frame_equal(explicit[symbol], implicit[symbol], check_exact=True)
        assert list(default[symbol].columns) == list(BAR_COLUMNS)


# Test 6: a coin with no bar from from_idx on


def test_6_a_coin_below_from_idx_is_returned_as_given() -> None:
    rng = np.random.default_rng(45240)
    frames = {"AAA": coin_frame(rng, 0, 400), "EEE": coin_frame(rng, 0, 50)}
    # EEE has bars at positions 0 to 49, all below from_idx 100, so its prefix is its 50 rows and it flips nothing.
    out, sources = joint_keep_drift_surrogates(frames, STEP, np.random.default_rng(45241), 100, with_source=True)
    for column in VALUE_COLUMNS:
        np.testing.assert_array_equal(out["EEE"][column].to_numpy(), frames["EEE"][column].to_numpy())
    assert not sources["EEE"].flipped.any()
    assert sources["AAA"].flipped[100:].any()
    assert not sources["AAA"].flipped[:100].any()


# Test 7: a return across a gap


def small_frame() -> pd.DataFrame:
    """One coin with bars at calendar positions 0, 1, 2 and 6 (a gap of the three positions 3, 4, 5)."""
    close = np.array([100.0, 110.0, 99.0, 108.9])
    return pd.DataFrame(
        {
            "openTime": BASE + np.array([0, 1, 2, 6], dtype=np.int64) * STEP,
            "open": close * 0.999,
            "high": close * 1.01,
            "low": close * 0.99,
            "close": close,
            "volume": np.array([1.0, 2.0, 3.0, 4.0]),
            "quoteVolume": np.ones(4),
            "trades": np.ones(4),
            "takerBuyVolume": np.array([0.5, 1.0, 1.5, 2.0]),
        }
    )


def test_7_the_bar_after_a_gap_is_rebuilt_from_the_close_before_the_gap() -> None:
    frame = small_frame()
    out, sources = joint_keep_drift_surrogates({"AAA": frame}, STEP, np.random.default_rng(45250), with_source=True)
    flipped = sources["AAA"].flipped
    assert not flipped[0]
    signs = np.where(flipped, -1.0, 1.0)
    # Real returns: bar 1 ln(110 / 100), bar 2 ln(99 / 110), bar 3 (after the gap) ln(108.9 / 99), from the close of
    # bar 2 and not from a close at the missing positions. m is their mean. Bar t has new return m + s_t * (r_t - m),
    # with s_t read back from the draw, and the closes chain from 100.
    r = np.array([math.log(110 / 100), math.log(99 / 110), math.log(108.9 / 99)])
    m = float(r.mean())
    expected = [100.0]
    for sign, value in zip(signs[1:], r, strict=True):
        expected.append(expected[-1] * math.exp(m + sign * (value - m)))
    np.testing.assert_allclose(out["AAA"]["close"].to_numpy(), expected, rtol=1e-12, atol=0.0)
    after_gap = math.log(out["AAA"]["close"].iloc[3] / out["AAA"]["close"].iloc[2])
    assert abs(abs(after_gap - m) - abs(r[2] - m)) < 1e-12


# Test 8: refusals as the sign null


def test_8_refusals() -> None:
    frame = small_frame()
    generator = np.random.default_rng(45260)
    before = generator.bit_generator.state
    with pytest.raises(TypeError):
        joint_keep_drift_surrogates({"AAA": frame}, STEP, 42)  # type: ignore[arg-type]
    for bad in (1, 0, None, "yes", np.True_):
        with pytest.raises(TypeError):
            joint_keep_drift_surrogates({"AAA": frame}, STEP, generator, with_source=bad)  # type: ignore[call-overload]
        assert generator.bit_generator.state == before
    with pytest.raises(ValueError):
        joint_keep_drift_surrogates({}, STEP, generator)
    # The calendar of small_frame holds 7 positions, so from_idx runs from 1 to 6.
    for bad_index in (True, 1.0, "1"):
        with pytest.raises(TypeError):
            joint_keep_drift_surrogates({"AAA": frame}, STEP, generator, bad_index)  # type: ignore[arg-type]
    for bad_index in (0, -1, 7, 100):
        with pytest.raises(ValueError):
            joint_keep_drift_surrogates({"AAA": frame}, STEP, generator, bad_index)
    with pytest.raises(ValueError):
        joint_keep_drift_surrogates({"AAA": frame.drop(columns=["close"])}, STEP, generator)
    with pytest.raises(ValueError):
        joint_keep_drift_surrogates({"AAA": frame.iloc[:1]}, STEP, generator)
    for column in ("close", "open"):
        for value in (0.0, -1.0):
            broken = frame.copy()
            broken.loc[2, column] = value
            with pytest.raises(ValueError):
                joint_keep_drift_surrogates({"AAA": broken}, STEP, generator)


# Test 9: source tests

HERE = Path(__file__).resolve().parent
NULL_SOURCE = Path(sh1_null.__file__)
TEST_FILES = (HERE / "test_sandbox_sh1_frames.py", HERE / "test_sandbox_sh1_null.py")
# The pattern is a character class, so that no reserved seed of the SH1 declaration and no searched text stands in this
# file as a literal.
RESERVED_SEEDS = re.compile(r"2027026[1-4]|51519[1]")
RNG_CALL = re.compile("default" + "_rng" + r"\(([^()]*)\)")


def test_9_a_no_reserved_seed_in_the_null_or_the_test_files() -> None:
    for path in (NULL_SOURCE, *TEST_FILES):
        assert RESERVED_SEEDS.search(path.read_text(encoding="utf-8")) is None, path.name


def test_9_b_every_generator_in_the_test_files_has_a_seed_from_45200_to_45299() -> None:
    calls = 0
    for path in TEST_FILES:
        source = path.read_text(encoding="utf-8")
        # Gate 87, note 4: a call whose argument holds a parenthesis would escape the pattern, so every opening of a
        # generator call must be one the pattern matched.
        assert source.count("default" + "_rng" + "(") == len(RNG_CALL.findall(source)), path.name
        for match in RNG_CALL.finditer(source):
            argument = match.group(1).strip()
            assert re.fullmatch(r"[0-9]+", argument), (path.name, argument)
            assert 45200 <= int(argument) <= 45299, (path.name, argument)
            calls += 1
    assert calls >= 20


def test_9_c_the_test_files_open_no_pull() -> None:
    for path in TEST_FILES:
        source = path.read_text(encoding="utf-8")
        assert "open" + "_pull" + "(" not in source
        assert "t30" + "-" not in source


def test_9_d_the_null_module_draws_nothing_and_reads_no_file() -> None:
    source = NULL_SOURCE.read_text(encoding="utf-8")
    for token in ("default" + "_rng", "open" + "(", "read" + "_", "Path" + "("):
        assert token not in source, token


def test_9_e_the_name_and_the_marking() -> None:
    assert NULL_NAME == "joint-sign-flip-keep-drift"
    for module in (sh1_null, sh1_frames):
        assert module.__doc__ is not None
        assert "SANDBOX, exploration, no claim" in module.__doc__
