"""Tests for the span-only entry points of sandbox.surrogates (`from_idx`). SANDBOX, exploration, no claim.

Build brief 30d. At the default `from_idx` both joint surrogates must equal the code of commit `2b858aea`, which M1
run A and X1 depend on: frames, block usage and the draws made from the generator. A larger `from_idx` keeps the bars
before it as given and nulls only the span. Synthetic data only.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from sandbox.bars import BAR_COLUMNS
from sandbox.surrogates import (
    BlockUsage,
    _bar_arrays,
    block_order,
    calendar_positions,
    joint_sign_surrogates,
    joint_surrogates,
)

HOUR_MS = 3_600_000
T0 = 1_704_067_200_000  # 2024-01-01 00:00 UTC
SEEDS = (0, 1, 2, 3, 7, 11, 23, 101)


# The two reference functions below are the code of sandbox/surrogates.py at commit 2b858aea (the file was last
# changed in 519ad68f), pasted unchanged except for the names. They are the proof that the default call did not move.


def _reference_rebuild(open_time: np.ndarray, values: dict[str, np.ndarray], picked: np.ndarray) -> pd.DataFrame:
    """Bar 0 unchanged, then one bar per picked row (a bar index >= 1), as `measures.surrogate_bars` does."""
    closes = values["close"]
    n = 1 + len(picked)
    log_returns = np.log(closes[1:] / closes[:-1])[picked - 1].tolist()

    out_close = np.empty(n, dtype=np.float64)
    out_close[0] = closes[0]
    previous = float(closes[0])
    for t, log_return in enumerate(log_returns, start=1):
        previous = previous * math.exp(log_return)
        out_close[t] = previous

    columns: dict[str, np.ndarray] = {"openTime": open_time[:n].copy(), "close": out_close}
    for column in ("open", "high", "low"):
        rebuilt = np.empty(n, dtype=np.float64)
        rebuilt[0] = values[column][0]
        rebuilt[1:] = out_close[1:] * (values[column][picked] / closes[picked])
        columns[column] = rebuilt
    for column in ("volume", "takerBuyVolume"):
        columns[column] = np.concatenate((values[column][:1], values[column][picked]))
    for column in ("quoteVolume", "trades"):
        columns[column] = np.full(n, np.nan, dtype=np.float64)
    return pd.DataFrame({column: columns[column] for column in BAR_COLUMNS})


def _reference_joint_surrogates(
    frames: dict[str, pd.DataFrame],
    interval_ms: int,
    block_len: int,
    rng: np.random.Generator,
) -> tuple[dict[str, pd.DataFrame], dict[str, BlockUsage]]:
    """One surrogate draw for every symbol from one block order over their common calendar.

    A symbol uses a block only when it has a return (this bar and the one before it) at every position of the
    block, so a coin listed later, or one with a gap, comes out shorter than its real series. Returns the
    surrogate bars and the block usage, both by symbol, so that a study can report the share of blocks skipped.
    """
    if not isinstance(rng, np.random.Generator):
        raise TypeError(f"rng must be a numpy.random.Generator, got {type(rng).__name__}")
    if not frames:
        raise ValueError("frames must not be empty")

    symbols = sorted(frames)
    arrays = {symbol: _bar_arrays(symbol, frames[symbol]) for symbol in symbols}
    start_ms = min(int(times.min()) for times, _ in arrays.values())
    positions = {symbol: calendar_positions(arrays[symbol][0], start_ms, interval_ms) for symbol in symbols}
    size = 1 + max(int(own[-1]) for own in positions.values())

    # Calendar position 0 has no bar before it, so the blocks cover the return positions 1 .. size - 1. A block
    # holding position 0 would be skipped by every coin. For one coin without gaps this is the draw of
    # measures.surrogate_bars.
    blocks = block_order(size - 1, block_len, rng)
    order = np.concatenate(blocks) + 1
    lengths = np.array([len(block) for block in blocks], dtype=np.int64)
    starts = np.concatenate((np.zeros(1, dtype=np.int64), np.cumsum(lengths)[:-1]))

    out: dict[str, pd.DataFrame] = {}
    usage: dict[str, BlockUsage] = {}
    for symbol in symbols:
        times, values = arrays[symbol]
        own = positions[symbol]
        bar_at = np.full(size, -1, dtype=np.int64)
        follows = np.flatnonzero(np.diff(own) == 1) + 1
        bar_at[own[follows]] = follows
        drawn = bar_at[order]
        covered = np.minimum.reduceat(drawn, starts) >= 0
        out[symbol] = _reference_rebuild(times, values, drawn[np.repeat(covered, lengths)])
        usage[symbol] = BlockUsage(blocks_total=len(blocks), blocks_used=int(covered.sum()))
    return out, usage


def _reference_signed(open_time: np.ndarray, values: dict[str, np.ndarray], signs: np.ndarray) -> pd.DataFrame:
    """Bar 0 unchanged, then each bar with its return times its sign, a flipped bar mirrored about the last close."""
    closes = values["close"]
    n = len(closes)
    flipped = signs[1:] < 0.0
    log_returns = (np.log(closes[1:] / closes[:-1]) * signs[1:]).tolist()

    out_close = np.empty(n, dtype=np.float64)
    out_close[0] = closes[0]
    previous = float(closes[0])
    for t, log_return in enumerate(log_returns, start=1):
        previous = previous * math.exp(log_return)
        out_close[t] = previous

    columns: dict[str, np.ndarray] = {"openTime": open_time.copy(), "close": out_close}
    # A mirrored bar swaps the roles of its low and its high: the new high ratio is close / low.
    for column, mirror in (("open", "open"), ("high", "low"), ("low", "high")):
        rebuilt = np.empty(n, dtype=np.float64)
        rebuilt[0] = values[column][0]
        ratio = np.where(flipped, closes[1:] / values[mirror][1:], values[column][1:] / closes[1:])
        rebuilt[1:] = out_close[1:] * ratio
        columns[column] = rebuilt
    taker = values["takerBuyVolume"].copy()
    taker[1:] = np.where(flipped, values["volume"][1:] - taker[1:], taker[1:])
    columns["volume"] = values["volume"].copy()
    columns["takerBuyVolume"] = taker
    for column in ("quoteVolume", "trades"):
        columns[column] = np.full(n, np.nan, dtype=np.float64)
    return pd.DataFrame({column: columns[column] for column in BAR_COLUMNS})


def _reference_joint_sign_surrogates(
    frames: dict[str, pd.DataFrame],
    interval_ms: int,
    rng: np.random.Generator,
) -> dict[str, pd.DataFrame]:
    """One surrogate draw for every symbol from one random sign per calendar position.

    Every coin with a bar at a position gets that position's sign. A bar keeps its open time and the size of its
    close to close return (from the coin's previous bar, also across a gap), and the sign multiplies the return.
    No block is skipped and no bar is dropped, so each surrogate coin has the bars of its real series. The signs
    are drawn for the whole calendar in one call, so a draw does not depend on which coins are given.
    """
    if not isinstance(rng, np.random.Generator):
        raise TypeError(f"rng must be a numpy.random.Generator, got {type(rng).__name__}")
    if not frames:
        raise ValueError("frames must not be empty")

    symbols = sorted(frames)
    arrays = {symbol: _bar_arrays(symbol, frames[symbol]) for symbol in symbols}
    start_ms = min(int(times.min()) for times, _ in arrays.values())
    positions = {symbol: calendar_positions(arrays[symbol][0], start_ms, interval_ms) for symbol in symbols}
    size = 1 + max(int(own[-1]) for own in positions.values())

    # The sign at position 0 is drawn and never used: no coin has a return there.
    signs = np.where(rng.integers(0, 2, size=size) == 1, 1.0, -1.0)
    return {
        symbol: _reference_signed(arrays[symbol][0], arrays[symbol][1], signs[positions[symbol]]) for symbol in symbols
    }


# Synthetic panels.


def _panel(seed: int, n_coins: int = 4, n_bars: int = 120) -> dict[str, pd.DataFrame]:
    """Coins on one hourly calendar: the first whole, the others with gaps, one listed late, random valid bars."""
    gen = np.random.default_rng(10_000 + seed)
    frames: dict[str, pd.DataFrame] = {}
    for index in range(n_coins):
        start = 0 if index == 0 else (int(gen.integers(2, n_bars // 3)) if index == n_coins - 1 else 0)
        present = np.arange(start, n_bars)
        if index not in (0,):
            holes = gen.choice(np.arange(start + 2, n_bars - 1), size=int(gen.integers(1, 4)), replace=False)
            present = np.setdiff1d(present, holes)
        close = 100.0 * np.exp(np.cumsum(gen.normal(0.0, 0.01, size=len(present))))
        open_ = close * np.exp(gen.normal(0.0, 0.003, size=len(present)))
        high = np.maximum(open_, close) * (1.0 + gen.uniform(0.0, 0.01, size=len(present)))
        low = np.minimum(open_, close) * (1.0 - gen.uniform(0.0, 0.01, size=len(present)))
        volume = gen.uniform(1.0, 100.0, size=len(present))
        frames[f"C{index}"] = pd.DataFrame(
            {
                "openTime": T0 + present.astype(np.int64) * HOUR_MS,
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
                "volume": volume,
                "quoteVolume": volume * close,
                "trades": gen.uniform(10.0, 500.0, size=len(present)).round(),
                "takerBuyVolume": volume * gen.uniform(0.0, 1.0, size=len(present)),
            }
        )
    return frames


def _size(frames: dict[str, pd.DataFrame]) -> int:
    return 1 + max(int((frame["openTime"].max() - T0) // HOUR_MS) for frame in frames.values())


def _pos(frame: pd.DataFrame) -> np.ndarray:
    return ((frame["openTime"].to_numpy() - T0) // HOUR_MS).astype(np.int64)


def _log_returns(close: np.ndarray) -> np.ndarray:
    return np.log(close[1:] / close[:-1])


def _same_state(a: np.random.Generator, b: np.random.Generator) -> bool:
    return a.bit_generator.state == b.bit_generator.state


def _hand_bars(returns: list[float]) -> pd.DataFrame:
    """Hourly bars from position 0 whose return into position p is returns[p - 1], all columns distinct."""
    close = 100.0 * np.exp(np.concatenate(([0.0], np.cumsum(returns))))
    n = len(close)
    at = np.arange(n, dtype=np.int64)
    return pd.DataFrame(
        {
            "openTime": T0 + at * HOUR_MS,
            "open": close * 0.999,
            "high": close * 1.004,
            "low": close * 0.997,
            "close": close,
            "volume": 10.0 + at,
            "quoteVolume": 1000.0 + at,
            "trades": 50.0 + at,
            "takerBuyVolume": 3.0 + at / 3.0,
        }
    )


def _used_returns(frame: pd.DataFrame, from_idx: int) -> set[int]:
    """The calendar positions at or after from_idx at which the coin has a return (a bar and its predecessor)."""
    own = _pos(frame)
    return {int(p) for p, q in zip(own[1:], own[:-1], strict=True) if p - q == 1 and p >= from_idx}


# 1. Equivalence at the default.


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("block_len", [1, 5, 24])
def test_1_default_shuffle_equals_the_reference(seed: int, block_len: int) -> None:
    frames = _panel(seed, n_coins=3 + seed % 3, n_bars=60 + 20 * (seed % 8))
    reference_rng = np.random.default_rng(seed)
    own_rng = np.random.default_rng(seed)
    expected, expected_usage = _reference_joint_surrogates(frames, HOUR_MS, block_len, reference_rng)
    got, usage = joint_surrogates(frames, HOUR_MS, block_len, own_rng)
    explicit, explicit_usage = joint_surrogates(frames, HOUR_MS, block_len, np.random.default_rng(seed), from_idx=1)

    assert list(got) == list(expected) == list(explicit)
    for symbol in expected:
        pd.testing.assert_frame_equal(got[symbol], expected[symbol], check_exact=True)
        pd.testing.assert_frame_equal(explicit[symbol], expected[symbol], check_exact=True)
    assert usage == expected_usage == explicit_usage
    assert _same_state(own_rng, reference_rng)


@pytest.mark.parametrize("seed", SEEDS)
def test_1_default_sign_surrogate_equals_the_reference(seed: int) -> None:
    frames = _panel(seed, n_coins=3 + seed % 3, n_bars=60 + 20 * (seed % 8))
    reference_rng = np.random.default_rng(seed)
    own_rng = np.random.default_rng(seed)
    expected = _reference_joint_sign_surrogates(frames, HOUR_MS, reference_rng)
    got = joint_sign_surrogates(frames, HOUR_MS, own_rng)
    explicit = joint_sign_surrogates(frames, HOUR_MS, np.random.default_rng(seed), from_idx=1)

    assert list(got) == list(expected) == list(explicit)
    for symbol in expected:
        pd.testing.assert_frame_equal(got[symbol], expected[symbol], check_exact=True)
        pd.testing.assert_frame_equal(explicit[symbol], expected[symbol], check_exact=True)
    assert _same_state(own_rng, reference_rng)


def test_1_at_the_default_bar_zero_keeps_nan_in_the_two_unrebuilt_columns() -> None:
    frames = _panel(3)
    shuffled, _ = joint_surrogates(frames, HOUR_MS, 6, np.random.default_rng(3))
    signed = joint_sign_surrogates(frames, HOUR_MS, np.random.default_rng(3))
    for out in (shuffled, signed):
        for frame in out.values():
            assert frame["quoteVolume"].isna().all()
            assert frame["trades"].isna().all()
    # A larger from_idx hands the bars before it back as given, these two columns included.
    shuffled_k, _ = joint_surrogates(frames, HOUR_MS, 6, np.random.default_rng(3), from_idx=10)
    assert not shuffled_k["C0"]["quoteVolume"].iloc[:10].isna().any()
    assert shuffled_k["C0"]["quoteVolume"].iloc[10:].isna().all()


# 2. The prefix is unchanged.


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("from_idx", [2, 5, 17, 40])
def test_2_bars_before_from_idx_are_the_input_in_every_column(seed: int, from_idx: int) -> None:
    frames = _panel(seed, n_coins=4, n_bars=80)
    shuffled, _ = joint_surrogates(frames, HOUR_MS, 6, np.random.default_rng(seed), from_idx=from_idx)
    signed = joint_sign_surrogates(frames, HOUR_MS, np.random.default_rng(seed), from_idx=from_idx)
    for out in (shuffled, signed):
        for symbol, frame in frames.items():
            before = int((_pos(frame) < from_idx).sum())
            # A coin with no bar before from_idx keeps its first bar, as a late listing does today.
            kept = max(before, 1)
            pd.testing.assert_frame_equal(
                out[symbol].iloc[:kept].reset_index(drop=True),
                frame.iloc[:kept].reset_index(drop=True),
                check_exact=True,
            )


def test_2_a_gap_before_from_idx_is_kept_and_the_chain_starts_at_the_last_real_close() -> None:
    returns = [0.01 * (1 + p) for p in range(11)]
    bars = _hand_bars(returns)
    holed = bars.drop(index=3).reset_index(drop=True)  # no bar at calendar position 3
    other = _hand_bars([0.001 * (1 + p) for p in range(11)])
    frames = {"HOLED": holed, "WHOLE": other}
    for out in (
        joint_surrogates(frames, HOUR_MS, 3, np.random.default_rng(4), from_idx=7)[0],
        joint_sign_surrogates(frames, HOUR_MS, np.random.default_rng(4), from_idx=7),
    ):
        pd.testing.assert_frame_equal(out["HOLED"].iloc[:6], holed.iloc[:6], check_exact=True)  # positions 0..6
        assert out["HOLED"]["openTime"].iloc[5] == T0 + 6 * HOUR_MS


# 3. OHLC validity.


@pytest.mark.parametrize("seed", range(12))
def test_3_rebuilt_bars_keep_a_valid_ohlc(seed: int) -> None:
    frames = _panel(seed, n_coins=4, n_bars=90)
    for from_idx in (1, 2, 9, 30):
        shuffled, _ = joint_surrogates(frames, HOUR_MS, 5, np.random.default_rng(seed), from_idx=from_idx)
        signed = joint_sign_surrogates(frames, HOUR_MS, np.random.default_rng(seed), from_idx=from_idx)
        for out in (shuffled, signed):
            for frame in out.values():
                assert (frame[["open", "high", "low", "close"]] > 0.0).all().all()
                assert (frame["high"] >= frame[["open", "close"]].max(axis=1)).all()
                assert (frame["low"] <= frame[["open", "close"]].min(axis=1)).all()


# 4. Multisets of the span's returns.


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("from_idx", [2, 13, 50])
def test_4_shuffle_keeps_the_multiset_of_the_spans_returns_for_a_whole_coin(seed: int, from_idx: int) -> None:
    frames = _panel(seed, n_coins=3, n_bars=80)
    whole = frames["C0"]  # no gap, listed at position 0: every block is used
    shuffled, usage = joint_surrogates(frames, HOUR_MS, 7, np.random.default_rng(seed), from_idx=from_idx)

    assert usage["C0"].blocks_used == usage["C0"].blocks_total
    assert usage["C0"].blocks_total == math.ceil((80 - from_idx) / 7)
    out = shuffled["C0"]
    assert len(out) == len(whole)
    got = np.sort(_log_returns(out["close"].to_numpy()[from_idx - 1 :]))
    real = np.sort(_log_returns(whole["close"].to_numpy()[from_idx - 1 :]))
    assert len(got) == len(real) == 80 - from_idx
    np.testing.assert_allclose(got, real, rtol=0.0, atol=1e-12)


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("from_idx", [2, 13, 30])
def test_4_shuffle_with_skipped_blocks_uses_a_subset_and_the_count_of_used_returns(seed: int, from_idx: int) -> None:
    frames = _panel(seed, n_coins=4, n_bars=80)
    size = _size(frames)
    blocks = [b + from_idx for b in block_order(size - from_idx, 7, np.random.default_rng(seed))]
    shuffled, usage = joint_surrogates(frames, HOUR_MS, 7, np.random.default_rng(seed), from_idx=from_idx)
    for symbol, frame in frames.items():
        present = _used_returns(frame, from_idx)
        covered = [b for b in blocks if {int(p) for p in b} <= present]
        before = max(int((_pos(frame) < from_idx).sum()), 1)
        out = shuffled[symbol]
        assert usage[symbol] == BlockUsage(blocks_total=len(blocks), blocks_used=len(covered))
        assert len(out) - before == sum(len(b) for b in covered)

        # Every rebuilt return is a real span return of the coin, each used at most once.
        real_close = frame["close"].to_numpy()
        own = _pos(frame)
        real_returns = {
            int(p): float(r) for p, r in zip(own[1:], _log_returns(real_close), strict=True) if p in present
        }
        expected = [real_returns[int(p)] for b in covered for p in b]
        got = _log_returns(out["close"].to_numpy()[before - 1 :])
        np.testing.assert_allclose(got, expected, rtol=0.0, atol=1e-12)


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("from_idx", [2, 13, 50])
def test_4_sign_surrogate_keeps_each_absolute_return_of_the_span(seed: int, from_idx: int) -> None:
    frames = _panel(seed, n_coins=4, n_bars=80)
    signed = joint_sign_surrogates(frames, HOUR_MS, np.random.default_rng(seed), from_idx=from_idx)
    for symbol, frame in frames.items():
        out = signed[symbol]
        assert len(out) == len(frame)
        pd.testing.assert_series_equal(out["openTime"], frame["openTime"])
        pd.testing.assert_series_equal(out["volume"], frame["volume"])
        before = max(int((_pos(frame) < from_idx).sum()), 1)
        got = np.abs(_log_returns(out["close"].to_numpy()[before - 1 :]))
        real = np.abs(_log_returns(frame["close"].to_numpy()[before - 1 :]))
        np.testing.assert_allclose(got, real, rtol=0.0, atol=1e-12)
        np.testing.assert_allclose(np.sort(got), np.sort(real), rtol=0.0, atol=1e-12)


# 5. Chaining from the last real close before from_idx.


def test_5_shuffle_chains_the_first_rebuilt_close_from_the_last_real_close() -> None:
    returns = [0.01 * (p + 1) for p in range(11)]  # distinct, the return into position p is 0.01 * p
    bars = _hand_bars(returns)
    from_idx = 6
    seed = 9
    frames = {"A": bars}
    out, _ = joint_surrogates(frames, HOUR_MS, 3, np.random.default_rng(seed), from_idx=from_idx)

    first = int(np.concatenate(block_order(len(bars) - from_idx, 3, np.random.default_rng(seed)))[0]) + from_idx
    expected = bars["close"].iloc[from_idx - 1] * math.exp(0.01 * first)
    assert out["A"]["close"].iloc[from_idx] == pytest.approx(expected, rel=1e-12)
    assert out["A"]["close"].iloc[from_idx - 1] == bars["close"].iloc[from_idx - 1]
    # The first rebuilt close is the last real close before from_idx times exp of a real span return.
    ratio = out["A"]["close"].iloc[from_idx] / bars["close"].iloc[from_idx - 1]
    assert any(ratio == pytest.approx(math.exp(0.01 * p), rel=1e-12) for p in range(from_idx, 11))
    # The bar's own open, high and low keep their ratios to its close.
    row = out["A"].iloc[from_idx]
    source = bars.iloc[first]
    assert row["open"] / row["close"] == pytest.approx(source["open"] / source["close"], rel=1e-12)
    assert row["high"] / row["close"] == pytest.approx(source["high"] / source["close"], rel=1e-12)
    assert row["low"] / row["close"] == pytest.approx(source["low"] / source["close"], rel=1e-12)


def test_5_sign_surrogate_chains_the_first_signed_close_from_the_last_real_close() -> None:
    returns = [0.01 * (p + 1) for p in range(11)]
    bars = _hand_bars(returns)
    from_idx = 6
    for seed in range(8):
        out = joint_sign_surrogates({"A": bars}, HOUR_MS, np.random.default_rng(seed), from_idx=from_idx)["A"]
        sign = 1.0 if np.random.default_rng(seed).integers(0, 2, size=len(bars))[from_idx] == 1 else -1.0
        expected = bars["close"].iloc[from_idx - 1] * math.exp(sign * 0.01 * from_idx)
        assert out["close"].iloc[from_idx] == pytest.approx(expected, rel=1e-12)
        assert out["close"].iloc[from_idx - 1] == bars["close"].iloc[from_idx - 1]


def test_5_a_coin_listed_at_or_after_from_idx_keeps_its_first_bar_and_chains_from_it() -> None:
    whole = _hand_bars([0.01 * (p + 1) for p in range(15)])
    late = _hand_bars([0.02 * (p + 1) for p in range(5)])
    late = late.assign(openTime=late["openTime"] + 10 * HOUR_MS)  # first bar at position 10
    frames = {"WHOLE": whole, "LATE": late}
    from_idx = 6
    shuffled, usage = joint_surrogates(frames, HOUR_MS, 2, np.random.default_rng(5), from_idx=from_idx)
    signed = joint_sign_surrogates(frames, HOUR_MS, np.random.default_rng(5), from_idx=from_idx)

    pd.testing.assert_frame_equal(shuffled["LATE"].iloc[:1], late.iloc[:1], check_exact=True)
    pd.testing.assert_frame_equal(signed["LATE"].iloc[:1], late.iloc[:1], check_exact=True)
    assert usage["LATE"].blocks_total == usage["WHOLE"].blocks_total
    # What it rebuilds is chained from its own first close and uses real returns of the late coin only.
    real = {round(float(r), 12) for r in _log_returns(late["close"].to_numpy())}
    for r in _log_returns(shuffled["LATE"]["close"].to_numpy()):
        assert round(float(r), 12) in real
    np.testing.assert_allclose(
        np.abs(_log_returns(signed["LATE"]["close"].to_numpy())),
        np.abs(_log_returns(late["close"].to_numpy())),
        rtol=0.0,
        atol=1e-12,
    )


# 6. Streams.


def _implied_signs(real: pd.DataFrame, out: pd.DataFrame) -> dict[int, int]:
    ratio = _log_returns(out["close"].to_numpy()) / _log_returns(real["close"].to_numpy())
    np.testing.assert_allclose(np.abs(ratio), 1.0, rtol=0.0, atol=1e-9)
    return {int(p): int(np.sign(r)) for p, r in zip(_pos(real)[1:], ratio, strict=True)}


@pytest.mark.parametrize("seed", SEEDS)
def test_6_the_sign_draw_does_not_depend_on_from_idx(seed: int) -> None:
    frame = _hand_bars([0.01 * (p + 1) * (1 if p % 2 else -1) for p in range(60)])
    size = len(frame)
    drawn = np.where(np.random.default_rng(seed).integers(0, 2, size=size) == 1, 1, -1)
    states = []
    for from_idx in (1, 4, 20, size - 1):
        rng = np.random.default_rng(seed)
        out = joint_sign_surrogates({"A": frame}, HOUR_MS, rng, from_idx=from_idx)["A"]
        signs = _implied_signs(frame, out)
        for position in range(1, size):
            assert signs[position] == (drawn[position] if position >= from_idx else 1)
        states.append(rng.bit_generator.state)
    assert all(state == states[0] for state in states)


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("from_idx", [1, 2, 9, 30])
def test_6_the_shuffle_draws_the_offset_and_the_permutation_and_nothing_else(seed: int, from_idx: int) -> None:
    frames = _panel(seed, n_coins=3, n_bars=80)
    size = _size(frames)
    block_len = 7
    n = size - from_idx
    own_rng = np.random.default_rng(seed)
    joint_surrogates(frames, HOUR_MS, block_len, own_rng, from_idx=from_idx)

    manual = np.random.default_rng(seed)
    manual.integers(0, n)
    manual.permutation(math.ceil(n / block_len))
    assert _same_state(own_rng, manual)


def test_6_a_span_of_one_return_draws_nothing_as_block_order_does_today() -> None:
    frames = {"A": _hand_bars([0.01, 0.02, 0.03, 0.04])}
    rng = np.random.default_rng(0)
    out, usage = joint_surrogates(frames, HOUR_MS, 3, rng, from_idx=4)  # the span is the single position 4
    assert _same_state(rng, np.random.default_rng(0))
    pd.testing.assert_frame_equal(out["A"].iloc[:4], frames["A"].iloc[:4], check_exact=True)
    assert usage["A"] == BlockUsage(blocks_total=1, blocks_used=1)
    assert out["A"]["close"].iloc[4] == pytest.approx(frames["A"]["close"].iloc[4], rel=1e-12)


# 7. Refusals.


def test_7_from_idx_refusals() -> None:
    frames = _panel(2, n_coins=3, n_bars=50)
    size = _size(frames)
    for bad in (0, -1, -50, size, size + 7):
        for call in (
            lambda b=bad: joint_surrogates(frames, HOUR_MS, 5, np.random.default_rng(0), from_idx=b),
            lambda b=bad: joint_sign_surrogates(frames, HOUR_MS, np.random.default_rng(0), from_idx=b),
        ):
            with pytest.raises(ValueError, match="from_idx") as caught:
                call()
            assert str(bad) not in str(caught.value).replace("from_idx", "")
    for bad_type in (True, False, 2.0, 3.5, "2", None, np.float64(2.0)):
        with pytest.raises(TypeError, match="from_idx"):
            joint_surrogates(frames, HOUR_MS, 5, np.random.default_rng(0), from_idx=bad_type)  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="from_idx"):
            joint_sign_surrogates(frames, HOUR_MS, np.random.default_rng(0), from_idx=bad_type)  # type: ignore[arg-type]
    # The first and the last allowed positions, and a numpy integer, work.
    for ok in (1, size - 1, np.int64(3)):
        joint_surrogates(frames, HOUR_MS, 5, np.random.default_rng(0), from_idx=ok)
        joint_sign_surrogates(frames, HOUR_MS, np.random.default_rng(0), from_idx=ok)


def test_7_a_refused_from_idx_draws_nothing() -> None:
    frames = _panel(2, n_coins=3, n_bars=50)
    for call in (
        lambda rng: joint_surrogates(frames, HOUR_MS, 5, rng, from_idx=0),
        lambda rng: joint_sign_surrogates(frames, HOUR_MS, rng, from_idx=0),
    ):
        rng = np.random.default_rng(6)
        with pytest.raises(ValueError):
            call(rng)
        assert _same_state(rng, np.random.default_rng(6))


def test_7_the_existing_refusals_hold_with_from_idx_given() -> None:
    bars = _hand_bars([0.01] * 20)
    zero_low = bars.copy()
    zero_low.loc[3, "low"] = 0.0
    off_grid = bars.assign(openTime=bars["openTime"] + HOUR_MS // 2)
    bad_inputs: list[dict[str, pd.DataFrame]] = [
        {},
        {"A": bars.iloc[:1]},
        {"A": zero_low},
        {"A": bars.drop(columns=["volume"])},
        {"A": bars, "B": off_grid},
    ]
    for bad in bad_inputs:
        with pytest.raises(ValueError):
            joint_surrogates(bad, HOUR_MS, 4, np.random.default_rng(0), from_idx=2)
        with pytest.raises(ValueError):
            joint_sign_surrogates(bad, HOUR_MS, np.random.default_rng(0), from_idx=2)
    with pytest.raises(ValueError):
        joint_surrogates({"A": bars}, HOUR_MS, 0, np.random.default_rng(0), from_idx=2)
    with pytest.raises(ValueError):
        joint_sign_surrogates({"A": bars}, 0, np.random.default_rng(0), from_idx=2)
    bad_rng: object = 7
    with pytest.raises(TypeError):
        joint_surrogates({"A": bars}, HOUR_MS, 4, bad_rng, from_idx=2)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        joint_sign_surrogates({"A": bars}, HOUR_MS, bad_rng, from_idx=2)  # type: ignore[arg-type]


def test_7_inputs_are_left_untouched() -> None:
    frames = _panel(5)
    copies = {symbol: frame.copy() for symbol, frame in frames.items()}
    joint_surrogates(frames, HOUR_MS, 6, np.random.default_rng(1), from_idx=12)
    joint_sign_surrogates(frames, HOUR_MS, np.random.default_rng(1), from_idx=12)
    for symbol, frame in frames.items():
        pd.testing.assert_frame_equal(frame, copies[symbol], check_exact=True)


# 8. Property: a real prefix followed by a span.


@pytest.mark.parametrize("seed", SEEDS)
def test_8_the_prefix_is_never_changed_and_the_span_is_changed_somewhere(seed: int) -> None:
    n_prefix, n_span = 40, 60
    frames = _panel(seed, n_coins=3, n_bars=n_prefix + n_span)
    from_idx = n_prefix
    shuffled, _ = joint_surrogates(frames, HOUR_MS, 8, np.random.default_rng(seed), from_idx=from_idx)
    signed = joint_sign_surrogates(frames, HOUR_MS, np.random.default_rng(seed), from_idx=from_idx)
    for out in (shuffled, signed):
        changed = False
        for symbol, frame in frames.items():
            before = max(int((_pos(frame) < from_idx).sum()), 1)
            got = out[symbol]
            pd.testing.assert_frame_equal(got.iloc[:before], frame.iloc[:before], check_exact=True)
            assert list(got.columns) == list(BAR_COLUMNS)
            shared = min(len(got), len(frame))
            changed = changed or not np.array_equal(
                got["close"].to_numpy()[before:shared], frame["close"].to_numpy()[before:shared]
            )
        assert changed


def test_8_the_surrogates_import_the_unchanged_helpers() -> None:
    # The reference copies above use these helpers as they are: a change to one would show in test 1 first.
    frames = _panel(1)
    arrays = {symbol: _bar_arrays(symbol, frame) for symbol, frame in frames.items()}
    start = min(int(times.min()) for times, _ in arrays.values())
    for symbol, (times, _) in arrays.items():
        np.testing.assert_array_equal(calendar_positions(times, start, HOUR_MS), _pos(frames[symbol]))
