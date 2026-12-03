"""Look-ahead check for sandbox features. SANDBOX, exploration, no claim.

A feature builder is given a frame ordered in time and returns one row per input row. A row may depend only
on input rows at or before it. The check rebuilds the features with the later rows removed, and again with
the later rows altered, and requires every earlier row to come out exactly as before. Labels, which use the
future by design, are not features and are not checked here.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

import numpy as np
import pandas as pd

_TIME_EXACT = frozenset({"time", "available_at"})
_TIME_SUFFIXES = ("Time", "_time", "_available_at")


class CausalityError(AssertionError):
    """Raised when a feature builder fails a look-ahead or output check."""


@dataclass(frozen=True)
class CausalCase:
    """Single feature builder test case paired with its input frame."""

    name: str
    build: Callable[[pd.DataFrame], pd.DataFrame]
    frame: pd.DataFrame


def _is_time_column(name: object) -> bool:
    """Return True if the column name denotes a timestamp that must not be altered."""
    return isinstance(name, str) and (name in _TIME_EXACT or name.endswith(_TIME_SUFFIXES))


def _validate_base(case_name: str, base: object, expected_index: pd.Index, n: int) -> pd.DataFrame:
    """Validate the baseline output frame shape, type, and index."""
    if not isinstance(base, pd.DataFrame):
        raise CausalityError(f"Case {case_name!r}: build must return a DataFrame, got {type(base).__name__}")
    if base.shape[1] < 1:
        raise CausalityError(f"Case {case_name!r}: build returned a DataFrame with no columns")
    if len(base) != n:
        raise CausalityError(f"Case {case_name!r}: expected {n} rows, got {len(base)}")
    if not base.index.equals(expected_index):
        raise CausalityError(f"Case {case_name!r}: output index does not match input index")
    return base


def _assert_equal_prefix(
    left: pd.DataFrame,
    right: object,
    *,
    case_name: str,
    k: int,
    mode: str,
) -> None:
    """Assert exact equality of the prefix frame and turn AssertionError into CausalityError."""
    try:
        pd.testing.assert_frame_equal(left, right, check_exact=True)
    except AssertionError as exc:
        raise CausalityError(f"Case {case_name!r} failed look-ahead check at k={k} (later rows {mode}): {exc}") from exc


def _alter_tail(frame: pd.DataFrame, k: int, rng: np.random.Generator) -> pd.DataFrame:
    """Return a copy of frame with non-time columns at positions >= k randomly perturbed."""
    altered = frame.copy()
    n_tail = len(altered) - k
    for col_pos, col_name in enumerate(altered.columns):
        if _is_time_column(col_name):
            continue
        series = altered.iloc[:, col_pos]
        dtype = series.dtype
        if pd.api.types.is_bool_dtype(dtype):
            if isinstance(dtype, np.dtype):
                altered.iloc[k:, col_pos] = ~series.iloc[k:].to_numpy(copy=True)
            else:
                altered.iloc[k:, col_pos] = (~series.iloc[k:]).array
        elif pd.api.types.is_float_dtype(dtype):
            factors = rng.uniform(0.5, 2.0, size=n_tail)
            offsets = rng.uniform(-1.0, 1.0, size=n_tail)
            if isinstance(dtype, np.dtype):
                tail = series.iloc[k:].to_numpy(copy=True)
                altered.iloc[k:, col_pos] = (tail * factors + offsets).astype(dtype, copy=False)
            else:
                altered.iloc[k:, col_pos] = (series.iloc[k:] * factors + offsets).astype(dtype).array
        elif pd.api.types.is_integer_dtype(dtype):
            deltas = rng.integers(1, 1000, size=n_tail)
            if isinstance(dtype, np.dtype):
                tail = series.iloc[k:].to_numpy(copy=True)
                altered.iloc[k:, col_pos] = (tail + deltas).astype(dtype, copy=False)
            else:
                altered.iloc[k:, col_pos] = (series.iloc[k:] + deltas).astype(dtype).array
    return altered


def check_causal(case: CausalCase, *, cuts: tuple[float, ...] = (0.5, 0.75, 0.9), seed: int = 0) -> None:
    """Verify that a feature builder does not depend on future rows beyond each cut."""
    if not cuts or any(not (0.0 < q < 1.0) for q in cuts):
        raise ValueError(f"cuts must be non-empty with values in (0, 1), got {cuts!r}")

    n = len(case.frame)
    if n < 4:
        raise CausalityError(f"Case {case.name!r}: frame must have at least 4 rows, got {n}")

    base = _validate_base(case.name, case.build(case.frame.copy()), case.frame.index, n)
    cut_positions = sorted({max(1, min(n - 1, int(n * q))) for q in cuts})
    rng = np.random.default_rng(seed)

    for k in cut_positions:
        expected_prefix = base.iloc[:k]

        trunc_out = case.build(case.frame.iloc[:k].copy())
        _assert_equal_prefix(expected_prefix, trunc_out, case_name=case.name, k=k, mode="removed")

        altered = _alter_tail(case.frame, k, rng)
        alt_out = case.build(altered)
        if not isinstance(alt_out, pd.DataFrame) or len(alt_out) != n:
            got = f"{len(alt_out)} rows" if isinstance(alt_out, pd.DataFrame) else type(alt_out).__name__
            raise CausalityError(
                f"Case {case.name!r} failed look-ahead check at k={k} (later rows altered): "
                f"expected {n} rows, got {got}"
            )
        _assert_equal_prefix(expected_prefix, alt_out.iloc[:k], case_name=case.name, k=k, mode="altered")


def check_all(cases: Iterable[CausalCase], *, seed: int = 0) -> int:
    """Check a sequence of CausalCase entries after validating unique names; return count run."""
    case_list = list(cases)
    seen: set[str] = set()
    for case in case_list:
        if case.name in seen:
            raise ValueError(f"Duplicate CausalCase name: {case.name!r}")
        seen.add(case.name)

    for case in case_list:
        check_causal(case, seed=seed)
    return len(case_list)
