"""Run-length permutation null, circular-shift check and p-values for horizon-v1 (rules 8 and 12)."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from horizon.v1.state import STATE_HIGH, STATE_NORMAL
from horizon.v1.stream import (
    COST,
    align_basket_and_states,
    calmar,
    filtered_stream,
    max_drawdown,
    mean_log_wealth,
    sharpe,
)

DRAWS: int = 10_000  # Rule 8: number of run-length permutation draws
SEED: int = 20261201  # Rule 8: fixed seed for numpy.random.default_rng (trial M)
SEED_F: int = 20261202  # Rule 8: trial F's own generator, 10,000 draws and then 2,000 circular shifts
CIRCULAR_SHIFT_DRAWS: int = 2_000  # Rule 12: number of circular-shift draws after the 10,000


def _extract_state_sequence(states: Sequence[int] | np.ndarray | Mapping[int, int]) -> list[int]:
    if isinstance(states, Mapping):
        days = sorted(states.keys())
        if days and days != list(range(days[0], days[-1] + 1)):
            raise ValueError("state mapping days must be contiguous")
        raw = [states[d] for d in days]
    elif isinstance(states, np.ndarray):
        if states.ndim != 1:
            raise ValueError("states array must be 1D")
        if states.dtype == np.bool_:
            raise ValueError("states must contain integers 0 or 1, not booleans")
        raw = states.tolist()
    else:
        raw = list(states)

    out: list[int] = []
    for val in raw:
        if isinstance(val, bool) or val not in (STATE_NORMAL, STATE_HIGH):
            raise ValueError(f"invalid state value {val!r}; expected 0 or 1")
        out.append(int(val))
    return out


def run_lengths(states: Sequence[int] | np.ndarray | Mapping[int, int]) -> tuple[list[int], list[int], bool]:
    """Decompose states into (high_lengths, normal_lengths, starts_high) in time order (rule 8)."""
    seq = _extract_state_sequence(states)
    if not seq:
        return ([], [], False)

    starts_high = seq[0] == STATE_HIGH
    high_lengths: list[int] = []
    normal_lengths: list[int] = []

    cur_state = seq[0]
    cur_len = 1
    for s in seq[1:]:
        if s == cur_state:
            cur_len += 1
        else:
            if cur_state == STATE_HIGH:
                high_lengths.append(cur_len)
            else:
                normal_lengths.append(cur_len)
            cur_state = s
            cur_len = 1

    if cur_state == STATE_HIGH:
        high_lengths.append(cur_len)
    else:
        normal_lengths.append(cur_len)

    return (high_lengths, normal_lengths, starts_high)


def draw_states(
    high: Sequence[int] | np.ndarray,
    normal: Sequence[int] | np.ndarray,
    starts_high: bool,
    rng: np.random.Generator,
) -> list[int]:
    """Draw one permuted state sequence: a = rng.permutation(K), then b = rng.permutation(M) (rule 8)."""
    high_list = [int(x) for x in high]
    normal_list = [int(x) for x in normal]
    k = len(high_list)
    m = len(normal_list)

    if any(x <= 0 for x in high_list) or any(x <= 0 for x in normal_list):
        raise ValueError("all run lengths must be positive")
    if (k > 0 or m > 0) and ((starts_high and k not in (m, m + 1)) or (not starts_high and m not in (k, k + 1))):
        raise ValueError(f"incompatible run counts k={k}, m={m} for starts_high={starts_high}")

    a = rng.permutation(k)
    b = rng.permutation(m)

    out: list[int] = []
    i_h = 0
    i_n = 0
    cur_high = starts_high
    while i_h < k or i_n < m:
        if cur_high:
            out.extend([STATE_HIGH] * high_list[int(a[i_h])])
            i_h += 1
        else:
            out.extend([STATE_NORMAL] * normal_list[int(b[i_n])])
            i_n += 1
        cur_high = not cur_high
    return out


def null_sharpes(
    basket: Sequence[float] | np.ndarray | Mapping[int, float],
    states: Sequence[int] | np.ndarray | Mapping[int, int],
    rng: np.random.Generator,
    draws: int = DRAWS,
    *,
    cost: float = COST,
) -> np.ndarray:
    """Compute S* across `draws` run-length permutations of states with fixed basket B(D) (rule 8)."""
    if draws < 0:
        raise ValueError("draws must be non-negative")
    b_arr, s_arr = align_basket_and_states(basket, states)
    high_lengths, normal_lengths, starts_high = run_lengths(s_arr)

    out = np.empty(draws, dtype=np.float64)
    for i in range(draws):
        draw_s = draw_states(high_lengths, normal_lengths, starts_high, rng)
        out[i] = sharpe(filtered_stream(b_arr, draw_s, cost=cost))
    return out


@dataclass(frozen=True)
class NullMetrics:
    """Null distributions over the same run-length permutation draws (rules 8 and 12)."""

    sharpes: np.ndarray
    mean_log_wealths: np.ndarray
    max_drawdowns: np.ndarray
    calmars: np.ndarray
    sharpes_by_year: dict[int, np.ndarray]


def null_metrics(
    basket: Sequence[float] | np.ndarray | Mapping[int, float],
    states: Sequence[int] | np.ndarray | Mapping[int, int],
    rng: np.random.Generator,
    draws: int = DRAWS,
    *,
    year_slices: Mapping[int, np.ndarray] | None = None,
) -> NullMetrics:
    """Compute S*, mean ln(1+X*), max_drawdown*, Calmar* and yearly S* over the same draws (rules 8 and 12)."""
    if draws < 0:
        raise ValueError("draws must be non-negative")
    b_arr, s_arr = align_basket_and_states(basket, states)
    high_lengths, normal_lengths, starts_high = run_lengths(s_arr)

    sharpes = np.empty(draws, dtype=np.float64)
    mean_logs = np.empty(draws, dtype=np.float64)
    max_dds = np.empty(draws, dtype=np.float64)
    calmars = np.empty(draws, dtype=np.float64)
    year_map = {} if year_slices is None else dict(year_slices)
    year_nulls = {yr: np.empty(draws, dtype=np.float64) for yr in year_map}

    for i in range(draws):
        draw_s = draw_states(high_lengths, normal_lengths, starts_high, rng)
        x_star = filtered_stream(b_arr, draw_s)
        sharpes[i] = sharpe(x_star)
        mean_logs[i] = mean_log_wealth(x_star)
        max_dds[i] = max_drawdown(x_star)
        calmars[i] = calmar(x_star)
        for yr, idx_arr in year_map.items():
            year_nulls[yr][i] = sharpe(x_star[idx_arr])

    return NullMetrics(
        sharpes=sharpes,
        mean_log_wealths=mean_logs,
        max_drawdowns=max_dds,
        calmars=calmars,
        sharpes_by_year=year_nulls,
    )


def p_value(s: float, null: Sequence[float] | np.ndarray, *, opposite_tail: bool = False) -> float:
    """Compute one-sided Monte Carlo p-value (1 + count) / (1 + len(null)) using >= (or <= for opposite tail)."""
    if math.isnan(s):
        # CHOICE: NaN observed statistic yields p = 1.0 (least favourable to a pass).
        return 1.0
    arr = np.asarray(null, dtype=np.float64)
    if arr.ndim != 1:
        raise ValueError("null must be 1D")
    if len(arr) == 0:
        return 1.0
    if opposite_tail:
        count = int(np.count_nonzero((arr <= s) | np.isnan(arr)))
    else:
        count = int(np.count_nonzero((arr >= s) | np.isnan(arr)))
    return float((1 + count) / (1 + len(arr)))


def circular_shift_p(
    basket: Sequence[float] | np.ndarray | Mapping[int, float],
    states: Sequence[int] | np.ndarray | Mapping[int, int],
    rng: np.random.Generator,
    draws: int = CIRCULAR_SHIFT_DRAWS,
    *,
    cost: float = COST,
) -> float:
    """Compute p-value under `draws` random circular shifts of the state timeline (rule 12)."""
    if draws < 0:
        raise ValueError("draws must be non-negative")
    b_arr, s_arr = align_basket_and_states(basket, states)
    obs_s = sharpe(filtered_stream(b_arr, s_arr, cost=cost))
    n = len(s_arr)
    null_s = np.empty(draws, dtype=np.float64)
    for i in range(draws):
        # CHOICE: circular_shift_p draws shift uniformly from [0, N) via rng.integers(0, N)
        # and rolls states with np.roll, including 0-shift (least favourable to a pass).
        shift = int(rng.integers(0, n)) if n > 0 else 0
        shifted = np.roll(s_arr, shift)
        null_s[i] = sharpe(filtered_stream(b_arr, shifted, cost=cost))
    return p_value(obs_s, null_s)
