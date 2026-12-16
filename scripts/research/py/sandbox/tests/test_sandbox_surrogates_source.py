"""Tests for the `with_source` option of the two joint surrogates in sandbox.surrogates. SANDBOX, exploration, no claim.

Build brief 37d. With the option off, both joint surrogates must equal the code of commit `ddac4928`, which six closed
modules ran on: frames in bytes, block usage and the draws made from the generator. With the option on, the frames,
the usage and the draws are the same, and each draw also says which input row every surrogate bar was rebuilt from
and, for the sign surrogate, whether the bar was mirrored. Synthetic data only, seeds 37,300 to 37,399.
"""

from __future__ import annotations

import dataclasses
import math
from typing import Any

import numpy as np
import pandas as pd
import pytest

from sandbox.bars import BAR_COLUMNS
from sandbox.surrogates import (
    BarSource,
    BlockUsage,
    _bar_arrays,
    _check_from_idx,
    _span_arguments,
    _unrebuilt,
    block_order,
    calendar_positions,
    joint_sign_surrogates,
    joint_surrogates,
)

HOUR_MS = 3_600_000
T0 = 1_704_067_200_000  # 2024-01-01 00:00 UTC
SEEDS = tuple(range(37_300, 37_308))  # panel seeds
DRAW_OFFSET = 50  # the draw of a panel uses seed + 50, so 37,350 to 37,357
BLOCK_LENS = (1, 5, 24)
WHERES = ("first", "middle", "last")


# The four reference functions below are the code of sandbox/surrogates.py at commit ddac4928 (`git show
# ddac4928:scripts/research/py/sandbox/surrogates.py`), pasted unchanged except for the `_reference_` prefix on their
# names and on their calls of each other. They are the proof that the default call did not move.


def _reference_rebuild(
    open_time: np.ndarray,
    values: dict[str, np.ndarray],
    picked: np.ndarray,
    prefix: int = 1,
    kept: dict[str, np.ndarray] | None = None,
) -> pd.DataFrame:
    """The first `prefix` bars unchanged, then one bar per picked row (a bar index >= prefix) chained from the last
    unchanged close, as `measures.surrogate_bars` does for `prefix` 1."""
    closes = values["close"]
    n = prefix + len(picked)
    log_returns = np.log(closes[1:] / closes[:-1])[picked - 1].tolist()

    out_close = np.empty(n, dtype=np.float64)
    out_close[:prefix] = closes[:prefix]
    previous = float(closes[prefix - 1])
    for t, log_return in enumerate(log_returns, start=prefix):
        previous = previous * math.exp(log_return)
        out_close[t] = previous

    columns: dict[str, np.ndarray] = {"openTime": open_time[:n].copy(), "close": out_close}
    for column in ("open", "high", "low"):
        rebuilt = np.empty(n, dtype=np.float64)
        rebuilt[:prefix] = values[column][:prefix]
        rebuilt[prefix:] = out_close[prefix:] * (values[column][picked] / closes[picked])
        columns[column] = rebuilt
    for column in ("volume", "takerBuyVolume"):
        columns[column] = np.concatenate((values[column][:prefix], values[column][picked]))
    for column in ("quoteVolume", "trades"):
        columns[column] = _unrebuilt(n, prefix, kept, column)
    return pd.DataFrame({column: columns[column] for column in BAR_COLUMNS})


def _reference_signed(
    open_time: np.ndarray,
    values: dict[str, np.ndarray],
    signs: np.ndarray,
    prefix: int = 1,
    kept: dict[str, np.ndarray] | None = None,
) -> pd.DataFrame:
    """The first `prefix` bars unchanged, then each bar with its return times its sign, a flipped bar mirrored about
    the last close and the first of them chained from the last unchanged close."""
    closes = values["close"]
    n = len(closes)
    flipped = signs[prefix:] < 0.0
    log_returns = (np.log(closes[prefix:] / closes[prefix - 1 : -1]) * signs[prefix:]).tolist()

    out_close = np.empty(n, dtype=np.float64)
    out_close[:prefix] = closes[:prefix]
    previous = float(closes[prefix - 1])
    for t, log_return in enumerate(log_returns, start=prefix):
        previous = previous * math.exp(log_return)
        out_close[t] = previous

    columns: dict[str, np.ndarray] = {"openTime": open_time.copy(), "close": out_close}
    # A mirrored bar swaps the roles of its low and its high: the new high ratio is close / low.
    for column, mirror in (("open", "open"), ("high", "low"), ("low", "high")):
        rebuilt = np.empty(n, dtype=np.float64)
        rebuilt[:prefix] = values[column][:prefix]
        ratio = np.where(flipped, closes[prefix:] / values[mirror][prefix:], values[column][prefix:] / closes[prefix:])
        rebuilt[prefix:] = out_close[prefix:] * ratio
        columns[column] = rebuilt
    taker = values["takerBuyVolume"].copy()
    taker[prefix:] = np.where(flipped, values["volume"][prefix:] - taker[prefix:], taker[prefix:])
    columns["volume"] = values["volume"].copy()
    columns["takerBuyVolume"] = taker
    for column in ("quoteVolume", "trades"):
        columns[column] = _unrebuilt(n, prefix, kept, column)
    return pd.DataFrame({column: columns[column] for column in BAR_COLUMNS})


def _reference_joint_surrogates(
    frames: dict[str, pd.DataFrame],
    interval_ms: int,
    block_len: int,
    rng: np.random.Generator,
    from_idx: int = 1,
) -> tuple[dict[str, pd.DataFrame], dict[str, BlockUsage]]:
    """One surrogate draw for every symbol from one block order over their common calendar.

    A symbol uses a block only when it has a return (this bar and the one before it) at every position of the
    block, so a coin listed later, or one with a gap, comes out shorter than its real series. Returns the
    surrogate bars and the block usage, both by symbol, so that a study can report the share of blocks skipped.

    `from_idx` is a calendar position from 1 to the last position of the common calendar. Only the returns at the
    positions `from_idx` .. size - 1 are shuffled: the blocks lie over those positions only and `BlockUsage` counts
    them. A bar at a position below `from_idx` is returned unchanged (a coin with none keeps its first bar, as a coin
    does at its own position 0 today), and the rebuilt bars chain from the coin's last real close before it. The
    default 1 is the draw as it was before the argument existed: the same bars, the same usage, the same two draws
    (the offset, then the order of the blocks), the position 0 having no return.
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

    from_idx = _check_from_idx(from_idx, size)

    # Calendar position 0 has no bar before it, so the blocks cover the return positions from_idx .. size - 1
    # (1 .. size - 1 by default). A block holding position 0 would be skipped by every coin. For one coin without
    # gaps and from_idx 1 this is the draw of measures.surrogate_bars.
    blocks = block_order(size - from_idx, block_len, rng)
    order = np.concatenate(blocks) + from_idx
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
        prefix, kept = _span_arguments(own, frames[symbol], from_idx)
        out[symbol] = _reference_rebuild(times, values, drawn[np.repeat(covered, lengths)], prefix, kept)
        usage[symbol] = BlockUsage(blocks_total=len(blocks), blocks_used=int(covered.sum()))
    return out, usage


def _reference_joint_sign_surrogates(
    frames: dict[str, pd.DataFrame],
    interval_ms: int,
    rng: np.random.Generator,
    from_idx: int = 1,
) -> dict[str, pd.DataFrame]:
    """One surrogate draw for every symbol from one random sign per calendar position.

    Every coin with a bar at a position gets that position's sign. A bar keeps its open time and the size of its
    close to close return (from the coin's previous bar, also across a gap), and the sign multiplies the return.
    No block is skipped and no bar is dropped, so each surrogate coin has the bars of its real series. The signs
    are drawn for the whole calendar in one call, so a draw does not depend on which coins are given.

    `from_idx` is a calendar position from 1 to the last position of the common calendar. The signs are still drawn
    for the whole calendar in that one call (so the draw does not depend on `from_idx`), and the positions below
    `from_idx` get the sign +1: a bar there is returned exactly as given (a coin with none keeps its first bar, as a
    coin does at its own position 0 today). From `from_idx` on a bar is signed as above, the first of them chained
    from the coin's last real close before it. The default 1 is the draw as it was before the argument existed.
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

    from_idx = _check_from_idx(from_idx, size)

    # The sign at position 0 is drawn and never used: no coin has a return there. The size of the draw does not
    # depend on from_idx, so the stream of the default draw is unchanged.
    signs = np.where(rng.integers(0, 2, size=size) == 1, 1.0, -1.0)
    # CHOICE: the sign +1 below from_idx is set here as the brief says, though the kept prefix of each coin already
    # makes it unused (a bar below from_idx is copied, not chained), so it is a second guard and not the mechanism.
    signs[:from_idx] = 1.0
    out: dict[str, pd.DataFrame] = {}
    for symbol in symbols:
        prefix, kept = _span_arguments(positions[symbol], frames[symbol], from_idx)
        out[symbol] = _reference_signed(arrays[symbol][0], arrays[symbol][1], signs[positions[symbol]], prefix, kept)
    return out


# Synthetic panels.


def _panel(seed: int, n_coins: int = 4, n_bars: int = 120) -> dict[str, pd.DataFrame]:
    """Coins on one hourly calendar: C0 whole, the others with gaps, the last one listed late. Random valid bars.

    The volume of a bar is 10 * (its calendar position + 1) plus a noise in [0, 1), so within one coin the volumes
    are strictly increasing and no two bars share one. The taker-buy volume is a share of the volume drawn from
    [0.1, 0.4), never one half and never zero, and `volume - takerBuyVolume` stays positive.
    """
    gen = np.random.default_rng(seed)
    frames: dict[str, pd.DataFrame] = {}
    for index in range(n_coins):
        start = int(gen.integers(2, n_bars // 3)) if index == n_coins - 1 else 0
        present = np.arange(start, n_bars)
        if index != 0:
            holes = gen.choice(np.arange(start + 2, n_bars - 1), size=int(gen.integers(1, 4)), replace=False)
            present = np.setdiff1d(present, holes)
        close = 100.0 * np.exp(np.cumsum(gen.normal(0.0, 0.01, size=len(present))))
        open_ = close * np.exp(gen.normal(0.0, 0.003, size=len(present)))
        high = np.maximum(open_, close) * (1.0 + gen.uniform(0.0, 0.01, size=len(present)))
        low = np.minimum(open_, close) * (1.0 - gen.uniform(0.0, 0.01, size=len(present)))
        volume = 10.0 * (present + 1) + gen.uniform(0.0, 1.0, size=len(present))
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
                "takerBuyVolume": volume * gen.uniform(0.1, 0.4, size=len(present)),
            }
        )
    return frames


def _panel_for(seed: int) -> dict[str, pd.DataFrame]:
    """The panel of one test seed: 3 to 5 coins and 60 to 200 bars."""
    return _panel(seed, n_coins=3 + seed % 3, n_bars=60 + 20 * (seed % 8))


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


def _draw_seed(seed: int) -> int:
    return seed + DRAW_OFFSET


def _size(frames: dict[str, pd.DataFrame]) -> int:
    return 1 + max(int((frame["openTime"].max() - T0) // HOUR_MS) for frame in frames.values())


def _pos(frame: pd.DataFrame) -> np.ndarray:
    return ((frame["openTime"].to_numpy() - T0) // HOUR_MS).astype(np.int64)


def _prefix(frame: pd.DataFrame, from_idx: int) -> int:
    """The bars a coin keeps unchanged: those at a calendar position below from_idx, and at least the first bar."""
    return max(int((_pos(frame) < from_idx).sum()), 1)


def _from_idx(frames: dict[str, pd.DataFrame], where: str) -> int:
    size = _size(frames)
    return {"first": 1, "middle": size // 2, "last": size - 1}[where]


def _same_state(a: np.random.Generator, b: np.random.Generator) -> bool:
    return a.bit_generator.state == b.bit_generator.state


def _assert_bytes_equal(a: pd.DataFrame, b: pd.DataFrame) -> None:
    """Same columns in the same order, same dtypes, and every column equal in bytes (a NaN included)."""
    assert list(a.columns) == list(b.columns)
    assert list(a.dtypes) == list(b.dtypes)
    for column in a.columns:
        assert a[column].to_numpy().tobytes() == b[column].to_numpy().tobytes(), column


def _assert_all_bytes_equal(a: dict[str, pd.DataFrame], b: dict[str, pd.DataFrame]) -> None:
    assert list(a) == list(b)
    for symbol in a:
        _assert_bytes_equal(a[symbol], b[symbol])


def test_0_the_panel_has_distinct_volumes_and_a_taker_share_that_is_not_half() -> None:
    for seed in SEEDS:
        for frame in _panel_for(seed).values():
            volume = frame["volume"].to_numpy()
            # 10 * (position + 1) rises by at least 10 per position and the noise is below 1, so strictly increasing.
            assert (np.diff(volume) > 0.0).all()
            assert len(np.unique(volume)) == len(volume)
            share = frame["takerBuyVolume"].to_numpy() / volume
            assert ((share >= 0.1) & (share < 0.4)).all()
            assert (frame["volume"] - frame["takerBuyVolume"] > 0.0).all()


# 1. The reference copies are the module's own functions at the default.


def test_1_the_reference_copies_use_the_helpers_as_they_are() -> None:
    frames = _panel_for(SEEDS[0])
    arrays = {symbol: _bar_arrays(symbol, frame) for symbol, frame in frames.items()}
    start = min(int(times.min()) for times, _ in arrays.values())
    for symbol, (times, _) in arrays.items():
        np.testing.assert_array_equal(calendar_positions(times, start, HOUR_MS), _pos(frames[symbol]))


# 2 and 3. With the option left out, the draw is the reference's.


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("block_len", BLOCK_LENS)
@pytest.mark.parametrize("where", WHERES)
def test_2_default_shuffle_equals_the_reference(seed: int, block_len: int, where: str) -> None:
    frames = _panel_for(seed)
    from_idx = _from_idx(frames, where)
    reference_rng = np.random.default_rng(_draw_seed(seed))
    own_rng = np.random.default_rng(_draw_seed(seed))
    expected, expected_usage = _reference_joint_surrogates(frames, HOUR_MS, block_len, reference_rng, from_idx)
    got, usage = joint_surrogates(frames, HOUR_MS, block_len, own_rng, from_idx=from_idx)

    _assert_all_bytes_equal(got, expected)
    assert usage == expected_usage
    assert _same_state(own_rng, reference_rng)


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("where", WHERES)
def test_3_default_sign_surrogate_equals_the_reference(seed: int, where: str) -> None:
    frames = _panel_for(seed)
    from_idx = _from_idx(frames, where)
    reference_rng = np.random.default_rng(_draw_seed(seed))
    own_rng = np.random.default_rng(_draw_seed(seed))
    expected = _reference_joint_sign_surrogates(frames, HOUR_MS, reference_rng, from_idx)
    got = joint_sign_surrogates(frames, HOUR_MS, own_rng, from_idx=from_idx)

    _assert_all_bytes_equal(got, expected)
    assert _same_state(own_rng, reference_rng)


# 4. The option on changes nothing else.


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("block_len", BLOCK_LENS)
@pytest.mark.parametrize("where", WHERES)
def test_4_with_source_leaves_the_shuffle_frames_usage_and_stream_as_they_are(
    seed: int, block_len: int, where: str
) -> None:
    frames = _panel_for(seed)
    from_idx = _from_idx(frames, where)
    plain_rng = np.random.default_rng(_draw_seed(seed))
    source_rng = np.random.default_rng(_draw_seed(seed))
    plain, plain_usage = joint_surrogates(frames, HOUR_MS, block_len, plain_rng, from_idx=from_idx)
    got, usage, sources = joint_surrogates(frames, HOUR_MS, block_len, source_rng, from_idx=from_idx, with_source=True)

    _assert_all_bytes_equal(got, plain)
    assert usage == plain_usage
    assert _same_state(source_rng, plain_rng)
    assert list(sources) == list(plain) == sorted(frames)


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("where", WHERES)
def test_4_with_source_leaves_the_sign_frames_and_stream_as_they_are(seed: int, where: str) -> None:
    frames = _panel_for(seed)
    from_idx = _from_idx(frames, where)
    plain_rng = np.random.default_rng(_draw_seed(seed))
    source_rng = np.random.default_rng(_draw_seed(seed))
    plain = joint_sign_surrogates(frames, HOUR_MS, plain_rng, from_idx=from_idx)
    got, sources = joint_sign_surrogates(frames, HOUR_MS, source_rng, from_idx=from_idx, with_source=True)

    _assert_all_bytes_equal(got, plain)
    assert _same_state(source_rng, plain_rng)
    assert list(sources) == list(plain) == sorted(frames)


# 5. The option given as False is the default.


@pytest.mark.parametrize("seed", SEEDS)
def test_5_with_source_false_has_the_shape_and_the_content_of_the_default(seed: int) -> None:
    frames = _panel_for(seed)
    plain_rng = np.random.default_rng(_draw_seed(seed))
    explicit_rng = np.random.default_rng(_draw_seed(seed))

    plain = joint_surrogates(frames, HOUR_MS, 5, plain_rng)
    explicit = joint_surrogates(frames, HOUR_MS, 5, explicit_rng, with_source=False)
    assert isinstance(explicit, tuple)
    assert len(explicit) == 2
    _assert_all_bytes_equal(explicit[0], plain[0])
    assert explicit[1] == plain[1]
    assert _same_state(explicit_rng, plain_rng)

    plain_signed_rng = np.random.default_rng(_draw_seed(seed))
    explicit_signed_rng = np.random.default_rng(_draw_seed(seed))
    plain_signed = joint_sign_surrogates(frames, HOUR_MS, plain_signed_rng)
    explicit_signed = joint_sign_surrogates(frames, HOUR_MS, explicit_signed_rng, with_source=False)
    assert isinstance(explicit_signed, dict)
    _assert_all_bytes_equal(explicit_signed, plain_signed)


# 6. Block shuffle source.


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("block_len", BLOCK_LENS)
@pytest.mark.parametrize("where", WHERES)
def test_6_shuffle_source_names_the_input_row_of_every_bar(seed: int, block_len: int, where: str) -> None:
    frames = _panel_for(seed)
    from_idx = _from_idx(frames, where)
    out, _, sources = joint_surrogates(
        frames, HOUR_MS, block_len, np.random.default_rng(_draw_seed(seed)), from_idx=from_idx, with_source=True
    )
    for symbol, frame in frames.items():
        got = out[symbol]
        source = sources[symbol]
        prefix = _prefix(frame, from_idx)
        index = source.index

        assert isinstance(source, BarSource)
        assert index.dtype == np.int64
        assert source.flipped.dtype == np.bool_
        assert len(index) == len(got) == len(source.flipped)
        assert len(index) >= prefix
        assert np.array_equal(index[:prefix], np.arange(prefix))
        # A picked row is a bar that follows its predecessor at a position of the span: a row of at least `prefix`.
        assert (index[prefix:] >= prefix).all()
        assert not source.flipped.any()

        # The volume and the taker-buy volume are those of the named row, exactly (the panel's volumes are distinct).
        for column in ("volume", "takerBuyVolume"):
            assert np.array_equal(got[column].to_numpy(), frame[column].to_numpy()[index])

        # Open, high and low are the rebuilt close times the ratio of the named row to its own close, exactly.
        close = got["close"].to_numpy()
        in_close = frame["close"].to_numpy()
        rows = index[prefix:]
        for column in ("open", "high", "low"):
            in_column = frame[column].to_numpy()
            expected = close[prefix:] * (in_column[rows] / in_close[rows])
            assert np.array_equal(got[column].to_numpy()[prefix:], expected)
            assert np.array_equal(got[column].to_numpy()[:prefix], in_column[:prefix])
        assert np.array_equal(close[:prefix], in_close[:prefix])

        # The return into each rebuilt bar is the real return into the named row (the chain rounds at 1e-16).
        got_returns = np.log(close[prefix:] / close[prefix - 1 : -1])
        real_returns = np.log(in_close[rows] / in_close[rows - 1])
        np.testing.assert_allclose(got_returns, real_returns, rtol=0.0, atol=1e-12)


# 7. A symbol that covers no block.


@pytest.mark.parametrize("from_idx", [1, 5])
def test_7_a_symbol_that_covers_no_block_is_its_prefix_only(from_idx: int) -> None:
    # ALT has a bar at every second position (0, 2, ..., 18): no bar follows its predecessor at the next position, so
    # `bar_at` is -1 everywhere, no block is covered and the surrogate is the prefix. WHOLE has bars at 0 .. 19, so
    # the calendar has 20 positions and every block is covered by WHOLE.
    alt = _hand_bars([0.01] * 19).iloc[::2].reset_index(drop=True)
    whole = _hand_bars([0.02] * 19)
    frames = {"ALT": alt, "WHOLE": whole}
    assert _size(frames) == 20
    # Bars of ALT below from_idx: positions 0 (from_idx 1) or 0, 2, 4 (from_idx 5).
    expected_prefix = {1: 1, 5: 3}[from_idx]
    assert _prefix(alt, from_idx) == expected_prefix

    out, usage, sources = joint_surrogates(
        frames, HOUR_MS, 3, np.random.default_rng(_draw_seed(SEEDS[0])), from_idx=from_idx, with_source=True
    )
    assert len(out["ALT"]) == expected_prefix
    assert np.array_equal(sources["ALT"].index, np.arange(expected_prefix))
    assert sources["ALT"].index.dtype == np.int64
    assert not sources["ALT"].flipped.any()
    assert len(sources["ALT"].flipped) == expected_prefix
    # Blocks lie over the 20 - from_idx positions from from_idx on, in runs of 3.
    blocks_total = math.ceil((20 - from_idx) / 3)
    assert usage["ALT"] == BlockUsage(blocks_total=blocks_total, blocks_used=0)
    assert usage["WHOLE"] == BlockUsage(blocks_total=blocks_total, blocks_used=blocks_total)
    # WHOLE picks one row per position of the span, and a prefix of `from_idx` bars (its own positions).
    assert len(sources["WHOLE"].index) == 20
    assert np.array_equal(sources["WHOLE"].index[:from_idx], np.arange(from_idx))

    reference, reference_usage = _reference_joint_surrogates(
        frames, HOUR_MS, 3, np.random.default_rng(_draw_seed(SEEDS[0])), from_idx
    )
    _assert_all_bytes_equal(out, reference)
    assert usage == reference_usage


# 8. Sign source.


def _redrawn_flipped(frames: dict[str, pd.DataFrame], seed: int, from_idx: int) -> dict[str, np.ndarray]:
    """The mirrored flags, from the signs redrawn out of a generator with the draw's seed."""
    size = _size(frames)
    signs = np.where(np.random.default_rng(_draw_seed(seed)).integers(0, 2, size=size) == 1, 1.0, -1.0)
    flags: dict[str, np.ndarray] = {}
    for symbol, frame in frames.items():
        prefix = _prefix(frame, from_idx)
        # A bar after the prefix is at a position of at least from_idx, where the module's own sign reset to +1 below
        # from_idx does not reach, so the raw sign below 0 is the flag.
        flag = np.zeros(len(frame), dtype=np.bool_)
        flag[prefix:] = signs[_pos(frame)][prefix:] < 0.0
        flags[symbol] = flag
    return flags


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("where", WHERES)
def test_8_sign_source_is_the_redrawn_flag_and_the_bars_are_mirrored_where_it_is_set(seed: int, where: str) -> None:
    frames = _panel_for(seed)
    from_idx = _from_idx(frames, where)
    out, sources = joint_sign_surrogates(
        frames, HOUR_MS, np.random.default_rng(_draw_seed(seed)), from_idx=from_idx, with_source=True
    )
    expected_flags = _redrawn_flipped(frames, seed, from_idx)
    any_flipped = False
    any_kept = False
    for symbol, frame in frames.items():
        got = out[symbol]
        source = sources[symbol]
        prefix = _prefix(frame, from_idx)

        assert isinstance(source, BarSource)
        assert source.index.dtype == np.int64
        assert np.array_equal(source.index, np.arange(len(frame)))
        assert source.flipped.dtype == np.bool_
        assert len(source.flipped) == len(got) == len(frame)
        assert np.array_equal(source.flipped, expected_flags[symbol])
        assert not source.flipped[:prefix].any()

        flag = source.flipped[prefix:]
        any_flipped = any_flipped or bool(flag.any())
        any_kept = any_kept or bool((~flag).any())
        close = got["close"].to_numpy()[prefix:]
        in_close = frame["close"].to_numpy()[prefix:]
        # A mirrored bar has high ratio close / low, low ratio close / high and open ratio close / open; a bar that
        # is not mirrored keeps its own ratio to its close. All compared exactly, as the module forms them.
        for column, mirror in (("open", "open"), ("high", "low"), ("low", "high")):
            got_column = got[column].to_numpy()[prefix:]
            mirrored = close * (in_close / frame[mirror].to_numpy()[prefix:])
            kept = close * (frame[column].to_numpy()[prefix:] / in_close)
            assert np.array_equal(got_column[flag], mirrored[flag])
            assert np.array_equal(got_column[~flag], kept[~flag])
            assert np.array_equal(got[column].to_numpy()[:prefix], frame[column].to_numpy()[:prefix])

        volume = frame["volume"].to_numpy()
        taker = frame["takerBuyVolume"].to_numpy()
        got_taker = got["takerBuyVolume"].to_numpy()
        assert np.array_equal(got["volume"].to_numpy(), volume)
        assert np.array_equal(got_taker[prefix:][flag], (volume - taker)[prefix:][flag])
        assert np.array_equal(got_taker[prefix:][~flag], taker[prefix:][~flag])
        assert np.array_equal(got_taker[:prefix], taker[:prefix])
    if where != "last":
        # Not vacuous: at least 30 fair signs are in play, so all alike has a chance of about 2e-9 per case.
        assert any_flipped
        assert any_kept


# 9. A larger from_idx: the prefix of the source.


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("from_idx", [2, 17, 40])
def test_9_the_prefix_of_every_source_is_the_bars_own_row_and_not_flipped(seed: int, from_idx: int) -> None:
    frames = _panel_for(seed)
    _, _, shuffle_sources = joint_surrogates(
        frames, HOUR_MS, 6, np.random.default_rng(_draw_seed(seed)), from_idx=from_idx, with_source=True
    )
    _, sign_sources = joint_sign_surrogates(
        frames, HOUR_MS, np.random.default_rng(_draw_seed(seed)), from_idx=from_idx, with_source=True
    )
    for symbol, frame in frames.items():
        prefix = _prefix(frame, from_idx)
        for source in (shuffle_sources[symbol], sign_sources[symbol]):
            assert np.array_equal(source.index[:prefix], np.arange(prefix))
            assert not source.flipped[:prefix].any()


@pytest.mark.parametrize(("from_idx", "late_prefix"), [(6, 1), (12, 2)])
def test_9_a_coin_listed_after_the_start_of_the_span_keeps_its_first_bar(from_idx: int, late_prefix: int) -> None:
    whole = _hand_bars([0.01 * (p + 1) for p in range(15)])  # positions 0 .. 15
    late = _hand_bars([0.02 * (p + 1) for p in range(5)])
    late = late.assign(openTime=late["openTime"] + 10 * HOUR_MS)  # positions 10 .. 15
    frames = {"WHOLE": whole, "LATE": late}
    # Bars of LATE below from_idx: none below 6 (the first bar is kept anyway, prefix 1), and 10 and 11 below 12.
    assert _prefix(late, from_idx) == late_prefix

    _, _, shuffle_sources = joint_surrogates(
        frames, HOUR_MS, 2, np.random.default_rng(_draw_seed(SEEDS[1])), from_idx=from_idx, with_source=True
    )
    _, sign_sources = joint_sign_surrogates(
        frames, HOUR_MS, np.random.default_rng(_draw_seed(SEEDS[1])), from_idx=from_idx, with_source=True
    )
    for source in (shuffle_sources["LATE"], sign_sources["LATE"]):
        assert np.array_equal(source.index[:late_prefix], np.arange(late_prefix))
        assert not source.flipped[:late_prefix].any()
    # The sign surrogate keeps every bar: LATE has 6 bars, each with its own row.
    assert np.array_equal(sign_sources["LATE"].index, np.arange(6))
    # Rows picked by the shuffle for LATE are rows 1 .. 5 (a bar that follows its predecessor), after the prefix.
    assert (shuffle_sources["LATE"].index[late_prefix:] >= late_prefix).all()
    assert (shuffle_sources["LATE"].index[late_prefix:] <= 5).all()


# 10. Refusals.

# CHOICE: np.bool_ is refused with the other non-bool values, as the module's check is `isinstance(x, bool)` and
# np.True_ is not an instance of bool (the brief says yes).
BAD_FLAGS: tuple[Any, ...] = (1, 0, None, "yes", np.True_, np.False_)


@pytest.mark.parametrize("flag", BAD_FLAGS)
def test_10_with_source_must_be_a_bool_and_a_refusal_draws_nothing(flag: Any) -> None:
    frames = _panel_for(SEEDS[0])
    seed = _draw_seed(SEEDS[0])
    for call in (
        lambda rng: joint_surrogates(frames, HOUR_MS, 5, rng, with_source=flag),
        lambda rng: joint_sign_surrogates(frames, HOUR_MS, rng, with_source=flag),
    ):
        rng = np.random.default_rng(seed)
        with pytest.raises(TypeError, match="with_source"):
            call(rng)
        assert _same_state(rng, np.random.default_rng(seed))


def test_10_a_bad_with_source_is_refused_before_the_frames_are_looked_at() -> None:
    rng = np.random.default_rng(_draw_seed(SEEDS[2]))
    bad: Any = 1
    with pytest.raises(TypeError, match="with_source"):
        joint_surrogates({}, HOUR_MS, 5, rng, with_source=bad)
    with pytest.raises(TypeError, match="with_source"):
        joint_sign_surrogates({}, HOUR_MS, rng, with_source=bad)
    assert _same_state(rng, np.random.default_rng(_draw_seed(SEEDS[2])))


def test_10_the_other_refusals_still_hold_with_the_option_given() -> None:
    frames = _panel_for(SEEDS[0])
    seed = _draw_seed(SEEDS[0])
    with pytest.raises(ValueError):
        joint_surrogates({}, HOUR_MS, 5, np.random.default_rng(seed), with_source=True)
    with pytest.raises(ValueError):
        joint_sign_surrogates({}, HOUR_MS, np.random.default_rng(seed), with_source=True)
    bad_rng: Any = 7
    with pytest.raises(TypeError, match="rng"):
        joint_surrogates(frames, HOUR_MS, 5, bad_rng, with_source=True)
    with pytest.raises(TypeError, match="rng"):
        joint_sign_surrogates(frames, HOUR_MS, bad_rng, with_source=True)
    with pytest.raises(ValueError, match="from_idx"):
        joint_surrogates(frames, HOUR_MS, 5, np.random.default_rng(seed), from_idx=0, with_source=True)
    with pytest.raises(ValueError, match="from_idx"):
        joint_sign_surrogates(frames, HOUR_MS, np.random.default_rng(seed), from_idx=0, with_source=True)


# 11. Inputs and independence.


def test_11_inputs_are_left_untouched_and_the_source_arrays_share_nothing() -> None:
    frames = _panel_for(SEEDS[0])
    copies = {symbol: frame.copy(deep=True) for symbol, frame in frames.items()}
    out, _, shuffle_sources = joint_surrogates(
        frames, HOUR_MS, 6, np.random.default_rng(_draw_seed(SEEDS[0])), from_idx=12, with_source=True
    )
    signed, sign_sources = joint_sign_surrogates(
        frames, HOUR_MS, np.random.default_rng(_draw_seed(SEEDS[1])), from_idx=12, with_source=True
    )
    for symbol, frame in frames.items():
        pd.testing.assert_frame_equal(frame, copies[symbol], check_exact=True)

    for sources in (shuffle_sources, sign_sources):
        arrays = [array for source in sources.values() for array in (source.index, source.flipped)]
        for i, first in enumerate(arrays):
            for second in arrays[i + 1 :]:
                assert not np.may_share_memory(first, second)

    # Writing into the source arrays of one symbol changes no frame and no other symbol's source.
    for sources, frames_out in ((shuffle_sources, out), (sign_sources, signed)):
        first_symbol, *others = sorted(sources)
        frames_before = {symbol: frame.copy(deep=True) for symbol, frame in frames_out.items()}
        others_before = {symbol: (sources[symbol].index.copy(), sources[symbol].flipped.copy()) for symbol in others}
        sources[first_symbol].index[:] = -7
        sources[first_symbol].flipped[:] = True
        for symbol, frame in frames_out.items():
            pd.testing.assert_frame_equal(frame, frames_before[symbol], check_exact=True)
        for symbol, frame in frames.items():
            pd.testing.assert_frame_equal(frame, copies[symbol], check_exact=True)
        for symbol in others:
            assert np.array_equal(sources[symbol].index, others_before[symbol][0])
            assert np.array_equal(sources[symbol].flipped, others_before[symbol][1])


def test_11_a_bar_source_is_frozen() -> None:
    source = BarSource(index=np.arange(3, dtype=np.int64), flipped=np.zeros(3, dtype=np.bool_))
    handle: Any = source
    with pytest.raises(dataclasses.FrozenInstanceError):
        handle.index = np.arange(2, dtype=np.int64)


# 12. The existing callers.


def test_12_positional_calls_as_the_existing_callers_make_them_still_work() -> None:
    frames = _panel_for(SEEDS[3])
    seed = _draw_seed(SEEDS[3])

    bars, usage = joint_surrogates(frames, HOUR_MS, 5, np.random.default_rng(seed))
    assert sorted(bars) == sorted(frames)
    assert set(usage) == set(frames)
    signed = joint_sign_surrogates(frames, HOUR_MS, np.random.default_rng(seed))
    assert isinstance(signed, dict)
    assert sorted(signed) == sorted(frames)

    # from_idx is still accepted by position.
    positional, _ = joint_surrogates(frames, HOUR_MS, 5, np.random.default_rng(seed), 3)
    keyword, _ = joint_surrogates(frames, HOUR_MS, 5, np.random.default_rng(seed), from_idx=3)
    _assert_all_bytes_equal(positional, keyword)


def test_12_with_source_cannot_be_passed_by_position() -> None:
    frames = _panel_for(SEEDS[3])
    seed = _draw_seed(SEEDS[3])
    shuffle: Any = joint_surrogates
    sign: Any = joint_sign_surrogates

    rng = np.random.default_rng(seed)
    with pytest.raises(TypeError):
        shuffle(frames, HOUR_MS, 5, rng, 1, True)
    assert _same_state(rng, np.random.default_rng(seed))
    rng = np.random.default_rng(seed)
    with pytest.raises(TypeError):
        sign(frames, HOUR_MS, rng, 1, True)
    assert _same_state(rng, np.random.default_rng(seed))
