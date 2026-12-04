"""The five entry families of study T1 as pure functions of one coin's bars. SANDBOX, exploration, no claim.

Every lookback is in bars of the cell's own timeframe. A function takes 1-D float64 arrays of one coin and one
timeframe in bar order (no NaN: the caller drops bad bars) and returns arrays of the same length. Every value at
index t uses bars 0 to t only: the Donchian levels use bars 0 to t - 1 and the close of bar t, and nothing reads
beyond t. Nothing here reads a file or scores a cell. The specification is `briefs/T1-time-series-exits-draft4.md`,
sections "Common quantities" and "The grid".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from types import MappingProxyType

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from sandbox import episodes

TREND = "trend"
MEAN_REVERSION = "mean_reversion"

# The 14 entry ids of the grid, in the order of the grid table, with their family.
ENTRY_FAMILIES = MappingProxyType(
    {
        "ma10-50": TREND,
        "ma20-100": TREND,
        "ma50-200": TREND,
        "don20": TREND,
        "don55": TREND,
        "don100": TREND,
        "tsm30": TREND,
        "tsm90": TREND,
        "zs20-2": MEAN_REVERSION,
        "zs20-3": MEAN_REVERSION,
        "zs50-2": MEAN_REVERSION,
        "zs50-3": MEAN_REVERSION,
        "rsi14-20": MEAN_REVERSION,
        "rsi14-30": MEAN_REVERSION,
    }
)

# The RSI is 50 at the neutral exit level of the specification ("RSI(t) >= 50").
RSI_NEUTRAL = 50.0
RSI_SCALE = 100.0

_MA_RE = re.compile(r"^ma([1-9][0-9]*)-([1-9][0-9]*)$")
_DON_RE = re.compile(r"^don([1-9][0-9]*)$")
_TSM_RE = re.compile(r"^tsm([1-9][0-9]*)$")
_ZS_RE = re.compile(r"^zs([1-9][0-9]*)-([1-9][0-9]*)$")
_RSI_RE = re.compile(r"^rsi([1-9][0-9]*)-([1-9][0-9]*)$")

__all__ = [
    "ENTRY_FAMILIES",
    "MEAN_REVERSION",
    "TREND",
    "EntrySpec",
    "EntryState",
    "ema",
    "entry_ids_by_family",
    "entry_state",
    "fresh",
    "parse_entry",
    "rsi",
    "unit",
    "with_unit",
    "zscore",
]


@dataclass(frozen=True)
class EntrySpec:
    """A parsed entry id: the family, the kind (`ma`, `don`, `tsm`, `zs` or `rsi`) and its numeric parameters."""

    entry_id: str
    family: str
    kind: str
    params: tuple[int, ...]


@dataclass(frozen=True, eq=False)
class EntryState:
    """The conditions of one entry rule at the close of every bar.

    `long` and `short` are the entry conditions, `exit_long` and `exit_short` the signal exit of a long and of a
    short. All four are False where `defined` is False. `first_defined` is the first index at which `defined` is True,
    the end of the warm-up (it depends on no price), or None if the rule is never defined.
    """

    defined: np.ndarray
    long: np.ndarray
    short: np.ndarray
    exit_long: np.ndarray
    exit_short: np.ndarray
    first_defined: int | None


def entry_ids_by_family() -> dict[str, str]:
    """The family (`trend` or `mean_reversion`) of each of the 14 declared entry ids, in grid order."""
    return dict(ENTRY_FAMILIES)


def parse_entry(entry_id: str) -> EntrySpec:
    """Parse an entry id of the grammar and check its parameters. Anything else is refused with a ValueError.

    # CHOICE: any well-formed id is accepted, not only the 14 declared ones (`ENTRY_FAMILIES`), so that the unit tests
    # can run the same code with windows short enough to check by hand. The declaration lists the 14 and nothing else.
    """
    if not isinstance(entry_id, str):
        raise ValueError("entry id must be a string")
    if match := _MA_RE.fullmatch(entry_id):
        fast, slow = int(match.group(1)), int(match.group(2))
        if not 1 < fast < slow:
            raise ValueError("an ma id needs 1 < fast < slow")
        return EntrySpec(entry_id, TREND, "ma", (fast, slow))
    if match := _DON_RE.fullmatch(entry_id):
        return EntrySpec(entry_id, TREND, "don", (int(match.group(1)),))
    if match := _TSM_RE.fullmatch(entry_id):
        return EntrySpec(entry_id, TREND, "tsm", (int(match.group(1)),))
    if match := _ZS_RE.fullmatch(entry_id):
        window, k = int(match.group(1)), int(match.group(2))
        if window < 2:
            raise ValueError("a zs id needs a window of at least 2")
        return EntrySpec(entry_id, MEAN_REVERSION, "zs", (window, k))
    if match := _RSI_RE.fullmatch(entry_id):
        period, lo = int(match.group(1)), int(match.group(2))
        if period < 2 or not 0 < lo < RSI_NEUTRAL:
            raise ValueError("an rsi id needs a period of at least 2 and a level between 0 and 50")
        return EntrySpec(entry_id, MEAN_REVERSION, "rsi", (period, lo))
    raise ValueError(f"unknown entry id {entry_id!r}")


def _as_series(values: object, name: str) -> np.ndarray:
    arr = np.asarray(values, dtype=np.float64)
    if arr.ndim != 1:
        raise ValueError(f"{name} must be a 1-D array")
    if not np.all(np.isfinite(arr)):
        raise ValueError(f"{name} must hold finite values only")
    return arr


def _bars(high: object, low: object, close: object) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    h = _as_series(high, "high")
    lo = _as_series(low, "low")
    c = _as_series(close, "close")
    if lo.shape != h.shape or c.shape != h.shape:
        raise ValueError("high, low and close must have the same length")
    return h, lo, c


def unit(high: object, low: object, close: object) -> np.ndarray:
    """`u(s)`: Wilder's ATR over `episodes.ATR_BARS` bars (SMA seed at bar 19), NaN before bar 19. Point in time."""
    h, lo, c = _bars(high, low, close)
    return episodes.wilder_atr(h, lo, c, episodes.ATR_BARS)


def ema(close: object, n: int) -> np.ndarray:
    """The EMA of the close, seeded with the simple mean of its first n closes at index n - 1 (alpha 2 / (n + 1)).

    NaN before index n - 1. The recursion is the form of `episodes.py` (D4).
    """
    c = _as_series(close, "close")
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise ValueError("n must be a positive integer")
    out = np.full(len(c), np.nan, dtype=np.float64)
    if len(c) < n:
        return out
    values = c.tolist()
    alpha = 2.0 / (n + 1)
    one_minus_alpha = 1.0 - alpha
    val = sum(values[:n]) / n
    out[n - 1] = val
    for t in range(n, len(values)):
        val = alpha * values[t] + one_minus_alpha * val
        out[t] = val
    return out


def rsi(close: object, period: int) -> np.ndarray:
    """Wilder's RSI of the close, seeded with the simple mean of the first `period` gains and losses.

    The first value is at index `period`, NaN before. RSI = 100 * avg gain / (avg gain + avg loss), which is 100 when
    the average loss is 0 and the average gain is positive.

    # CHOICE: when both averages are 0 (a flat stretch) the RSI is 50, the neutral value, so that no division by zero
    # makes a state.
    """
    c = _as_series(close, "close")
    if isinstance(period, bool) or not isinstance(period, int) or period < 1:
        raise ValueError("period must be a positive integer")
    out = np.full(len(c), np.nan, dtype=np.float64)
    if len(c) <= period:
        return out
    values = c.tolist()
    gains = [max(values[i] - values[i - 1], 0.0) for i in range(1, len(values))]
    losses = [max(values[i - 1] - values[i], 0.0) for i in range(1, len(values))]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    out[period] = _rsi_value(avg_gain, avg_loss)
    for t in range(period + 1, len(values)):
        avg_gain = (avg_gain * (period - 1) + gains[t - 1]) / period
        avg_loss = (avg_loss * (period - 1) + losses[t - 1]) / period
        out[t] = _rsi_value(avg_gain, avg_loss)
    return out


def _rsi_value(avg_gain: float, avg_loss: float) -> float:
    total = avg_gain + avg_loss
    if total == 0.0:
        return RSI_NEUTRAL
    return RSI_SCALE * avg_gain / total


def zscore(close: object, window: int) -> np.ndarray:
    """z = (close - SMA(window)) / population std (ddof 0) over the last `window` closes including bar t.

    NaN before index window - 1 and wherever the window is exactly constant (the std is 0, so z is undefined).

    # CHOICE: a window is constant when its maximum equals its minimum exactly. A rounded mean of a constant window
    # can differ from its value in the last bit, which would give a std of 1e-17 and a z that is not meaningful.
    """
    c = _as_series(close, "close")
    if isinstance(window, bool) or not isinstance(window, int) or window < 2:
        raise ValueError("window must be an integer of at least 2")
    out = np.full(len(c), np.nan, dtype=np.float64)
    if len(c) < window:
        return out
    windows = sliding_window_view(c, window)
    mean = windows.mean(axis=1)
    std = np.sqrt(np.square(windows - mean[:, None]).mean(axis=1))
    constant = windows.max(axis=1) == windows.min(axis=1)
    z = np.full(len(windows), np.nan, dtype=np.float64)
    ok = ~constant
    z[ok] = (c[window - 1 :][ok] - mean[ok]) / std[ok]
    out[window - 1 :] = z
    return out


def _state(
    defined: np.ndarray, long: np.ndarray, short: np.ndarray, exit_long: np.ndarray, exit_short: np.ndarray
) -> EntryState:
    arrays = [defined, long & defined, short & defined, exit_long & defined, exit_short & defined]
    first = int(np.argmax(defined)) if defined.any() else None
    return EntryState(arrays[0], arrays[1], arrays[2], arrays[3], arrays[4], first)


def entry_state(entry_id: str, high: object, low: object, close: object) -> EntryState:
    """The long, short and signal-exit conditions of one entry rule at the close of every bar.

    `defined` is the end of the warm-up of the rule's own formula:
    `ma<f>-<s>` from index s - 1, `don<n>` from n, `tsm<k>` from k, `zs<m>-<k>` from m - 1 and where the std is
    positive, `rsi<p>-<lo>` from p. The ATR unit `u` is a separate quantity (`unit`) and is not part of `defined`.
    """
    spec = parse_entry(entry_id)
    h, lo, c = _bars(high, low, close)
    m = len(c)
    if spec.kind == "ma":
        fast, slow = spec.params
        ef, es = ema(c, fast), ema(c, slow)
        defined = np.zeros(m, dtype=bool)
        defined[slow - 1 :] = True
        with np.errstate(invalid="ignore"):
            long = ef > es
            short = ef < es
        return _state(defined, long, short, short, long)
    if spec.kind == "don":
        (n,) = spec.params
        defined = np.zeros(m, dtype=bool)
        long = np.zeros(m, dtype=bool)
        short = np.zeros(m, dtype=bool)
        if m > n:
            defined[n:] = True
            highest = sliding_window_view(h, n).max(axis=1)[: m - n]
            lowest = sliding_window_view(lo, n).min(axis=1)[: m - n]
            long[n:] = c[n:] > highest
            short[n:] = c[n:] < lowest
        return _state(defined, long, short, short, long)
    if spec.kind == "tsm":
        (k,) = spec.params
        if np.any(c <= 0.0):
            raise ValueError("close must be positive for a tsm rule")
        defined = np.zeros(m, dtype=bool)
        long = np.zeros(m, dtype=bool)
        short = np.zeros(m, dtype=bool)
        if m > k:
            defined[k:] = True
            change = np.log(c[k:] / c[:-k])
            long[k:] = change > 0.0
            short[k:] = change < 0.0
        return _state(defined, long, short, short, long)
    if spec.kind == "zs":
        window, k = spec.params
        z = zscore(c, window)
        defined = ~np.isnan(z)
        with np.errstate(invalid="ignore"):
            return _state(defined, z <= -k, z >= k, z >= 0.0, z <= 0.0)
    window, level = spec.params
    r = rsi(c, window)
    defined = ~np.isnan(r)
    with np.errstate(invalid="ignore"):
        return _state(defined, r <= level, r >= RSI_SCALE - level, r >= RSI_NEUTRAL, r <= RSI_NEUTRAL)


def with_unit(state: EntryState, unit_values: object) -> EntryState:
    """A new state masked to False wherever the unit `u` is not finite (the study needs a valid `u` at the signal bar).

    `defined`, `long`, `short`, `exit_long` and `exit_short` are all masked and `first_defined` is recomputed from the
    masked `defined`. The input state is not changed. The engine applies `fresh` to the masked state, so a trigger
    needs both bars defined AFTER the mask.
    """
    u = np.asarray(unit_values, dtype=np.float64)
    if u.ndim != 1 or u.shape != state.defined.shape:
        raise ValueError("unit must be a 1-D array of the state's length")
    valid = np.isfinite(u)
    return _state(
        state.defined & valid,
        state.long & valid,
        state.short & valid,
        state.exit_long & valid,
        state.exit_short & valid,
    )


def fresh(state: EntryState) -> tuple[np.ndarray, np.ndarray]:
    """The fresh triggers: True at t when the condition holds at t and was False at t - 1, both bars defined.

    A condition that stays true gives no second trigger. Index 0 is never a trigger.
    """
    both = state.defined[1:] & state.defined[:-1]
    out: list[np.ndarray] = []
    for condition in (state.long, state.short):
        trigger = np.zeros(len(condition), dtype=bool)
        trigger[1:] = condition[1:] & ~condition[:-1] & both
        out.append(trigger)
    return out[0], out[1]
