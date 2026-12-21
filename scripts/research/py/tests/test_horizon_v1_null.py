"""Tests for horizon-v1 run-length permutation null, circular shifts and p-values (rules 8 and 12)."""

from __future__ import annotations

import numpy as np
import pytest

from horizon.v1 import null as null_mod
from horizon.v1 import stream as stream_mod


def _count_transitions(seq: list[int]) -> int:
    return sum(1 for a, b in zip(seq[:-1], seq[1:], strict=True) if a != b)


# ---------------------------------------------------------------------------
# Rule 8: run_lengths and draw_states
# ---------------------------------------------------------------------------


def test_run_lengths_starts_normal_and_starts_high() -> None:
    h1, n1, sh1 = null_mod.run_lengths([0, 0, 1, 1, 1, 0])
    assert h1 == [3]
    assert n1 == [2, 1]
    assert sh1 is False

    h2, n2, sh2 = null_mod.run_lengths([1, 1, 0, 1])
    assert h2 == [2, 1]
    assert n2 == [1]
    assert sh2 is True

    # Dict keyed by contiguous UTC days matches sequence.
    assert null_mod.run_lengths({10: 1, 11: 1, 12: 0, 13: 1}) == ([2, 1], [1], True)
    assert null_mod.run_lengths([]) == ([], [], False)

    with pytest.raises(ValueError):
        null_mod.run_lengths({10: 0, 12: 1})
    with pytest.raises(ValueError):
        null_mod.run_lengths([0, 2, 1])


def test_draw_states_preserves_invariants_over_200_random_draws() -> None:
    rng = np.random.default_rng(null_mod.SEED)
    for real in (
        [0, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0, 1, 1, 0, 0, 0, 1, 1, 1, 1, 0],
        [1, 1, 0, 0, 0, 1, 0, 1, 1, 1, 0, 0, 1, 0, 0, 0, 0, 1],
    ):
        real_h, real_n, real_sh = null_mod.run_lengths(real)
        real_high_days = sum(real)
        real_transitions = _count_transitions(real)

        for _ in range(200):
            draw = null_mod.draw_states(real_h, real_n, real_sh, rng)
            assert len(draw) == len(real)
            assert draw[0] == real[0]
            assert sum(draw) == real_high_days
            assert _count_transitions(draw) == real_transitions
            d_h, d_n, d_sh = null_mod.run_lengths(draw)
            assert d_sh == real_sh
            assert sorted(d_h) == sorted(real_h)
            assert sorted(d_n) == sorted(real_n)


def test_draw_states_matches_exact_rule8_rng_order() -> None:
    high = [2, 5, 1]
    normal = [3, 4, 6, 2]
    rng_a = np.random.default_rng(null_mod.SEED)
    rng_b = np.random.default_rng(null_mod.SEED)

    got = null_mod.draw_states(high, normal, starts_high=False, rng=rng_a)

    # Exact rule 8 order: a = rng.permutation(K), then b = rng.permutation(M).
    a = rng_b.permutation(len(high))
    b = rng_b.permutation(len(normal))
    expected = (
        [0] * normal[int(b[0])]
        + [1] * high[int(a[0])]
        + [0] * normal[int(b[1])]
        + [1] * high[int(a[1])]
        + [0] * normal[int(b[2])]
        + [1] * high[int(a[2])]
        + [0] * normal[int(b[3])]
    )
    assert got == expected


# ---------------------------------------------------------------------------
# Rule 8: null_sharpes and p_value (including tie case)
# ---------------------------------------------------------------------------


def test_null_sharpes_single_permutation_and_reproducibility() -> None:
    assert null_mod.DRAWS == 10_000
    assert null_mod.SEED == 20261201

    # K = 1, M = 1 -> only 1 permutation exists, every S* equals observed S.
    b = [0.02, 0.01, -0.05, -0.04, 0.03]
    s = [0, 0, 1, 1, 0]
    # Wait: s has M=2 normal runs ([2, 1]) and K=1 high run ([2]).
    # Let's use M=1, K=1 so the permutation is unique:
    b_uniq = [0.02, 0.01, -0.05, -0.04]
    s_uniq = [0, 0, 1, 1]
    obs_s = stream_mod.sharpe(stream_mod.filtered_stream(b_uniq, s_uniq))

    rng1 = np.random.default_rng(null_mod.SEED)
    null1 = null_mod.null_sharpes(b_uniq, s_uniq, rng1, draws=25)
    assert len(null1) == 25
    assert np.allclose(null1, obs_s, rtol=0.0, atol=1e-15)
    assert null_mod.p_value(obs_s, null1) == 1.0

    # Non-trivial K, M reproduces identically under SEED.
    rng2 = np.random.default_rng(null_mod.SEED)
    rng3 = np.random.default_rng(null_mod.SEED)
    null2 = null_mod.null_sharpes(b, s, rng2, draws=50)
    null3 = null_mod.null_sharpes(b, s, rng3, draws=50)
    assert np.array_equal(null2, null3)


def test_p_value_tie_case_and_opposite_tail() -> None:
    null = np.array([0.1, 0.5, 0.5, 0.8], dtype=np.float64)
    # Exact tie at 0.5: 3 draws >= 0.5 (0.5, 0.5, 0.8) -> (1 + 3) / (1 + 4) = 0.8
    assert null_mod.p_value(0.5, null) == pytest.approx(0.8, abs=1e-15)
    # Strictly above 0.5: 1 draw >= 0.5 + 1e-12 (0.8) -> (1 + 1) / 5 = 0.4
    assert null_mod.p_value(0.5 + 1e-12, null) == pytest.approx(0.4, abs=1e-15)
    # Above all draws: (1 + 0) / 5 = 0.2
    assert null_mod.p_value(0.9, null) == pytest.approx(0.2, abs=1e-15)
    # Opposite tail (<=) at 0.5: 3 draws <= 0.5 (0.1, 0.5, 0.5) -> (1 + 3) / 5 = 0.8
    assert null_mod.p_value(0.5, null, opposite_tail=True) == pytest.approx(0.8, abs=1e-15)
    # NaN observed S yields p = 1.0.
    assert null_mod.p_value(float("nan"), null) == 1.0


# ---------------------------------------------------------------------------
# Rule 12: circular_shift_p
# ---------------------------------------------------------------------------


def test_circular_shift_p_uses_caller_rng_sequentially() -> None:
    assert null_mod.CIRCULAR_SHIFT_DRAWS == 2_000

    b = np.array([0.02, 0.01, -0.05, -0.06, 0.03, 0.02, -0.04, 0.01], dtype=np.float64)
    s = np.array([0, 0, 1, 1, 0, 0, 1, 0], dtype=np.int64)

    rng_a = np.random.default_rng(null_mod.SEED)
    _ = null_mod.null_sharpes(b, s, rng_a, draws=10)
    got_p = null_mod.circular_shift_p(b, s, rng_a, draws=15)

    # Reproduce exact same RNG sequence manually.
    rng_b = np.random.default_rng(null_mod.SEED)
    _ = null_mod.null_sharpes(b, s, rng_b, draws=10)
    obs_s = stream_mod.sharpe(stream_mod.filtered_stream(b, s))
    manual_null = []
    for _ in range(15):
        shift = int(rng_b.integers(0, len(s)))
        manual_null.append(stream_mod.sharpe(stream_mod.filtered_stream(b, np.roll(s, shift))))
    expected_p = null_mod.p_value(obs_s, manual_null)
    assert got_p == pytest.approx(expected_p, abs=1e-15)


# ---------------------------------------------------------------------------
# Rule 8: trial F's own generator and a flag-like state
# ---------------------------------------------------------------------------


def test_seed_f_is_its_own_constant() -> None:
    assert null_mod.SEED_F == 20261202
    assert null_mod.SEED_F != null_mod.SEED
    a = np.random.default_rng(null_mod.SEED).permutation(10)
    b = np.random.default_rng(null_mod.SEED_F).permutation(10)
    assert list(a) != list(b)


def test_flag_like_state_keeps_counts_run_lengths_and_changes_in_every_draw() -> None:
    gen = np.random.default_rng(5)
    # Many runs of length 1 and 2, as a threshold flag gives.
    real: list[int] = []
    state = 0
    while len(real) < 300:
        real.extend([state] * int(gen.integers(1, 3)))
        state = 1 - state
    real = real[:300]
    real_h, real_n, real_sh = null_mod.run_lengths(real)
    assert max(real_h) <= 2 and max(real_n) <= 2
    assert len(real_h) > 50

    rng = np.random.default_rng(null_mod.SEED_F)
    for _ in range(300):
        draw = null_mod.draw_states(real_h, real_n, real_sh, rng)
        assert len(draw) == len(real)
        assert draw[0] == real[0]
        assert sum(draw) == sum(real)
        assert _count_transitions(draw) == _count_transitions(real)
        d_h, d_n, _ = null_mod.run_lengths(draw)
        assert sorted(d_h) == sorted(real_h)
        assert sorted(d_n) == sorted(real_n)
