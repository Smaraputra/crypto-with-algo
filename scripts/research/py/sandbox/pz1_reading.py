"""PZ1's reading of a 4h bar from a coin's 5-minute metrics rows, and the counts of those readings.

SANDBOX, exploration, no claim.

The reading of a bar (study brief PZ1, "The signal", step 1) is the last row of the account ratio column whose time lies
after the bar's open and at or before its close, if its value is finite and above zero. Otherwise the bar has no
reading. Build brief 58a governs the words below. The row is the last row of the coin's frame in that interval, whatever
its value: if that row's value is not finite and above zero the bar has no reading, and no earlier row of the bar and no
row of an earlier bar stands in for it.

This module computes no return, no price figure, no z, no score and no rank. It reads no file and holds no generator.
`reading_counts` writes counts only: no value of the ratio leaves it.

The reading is taken from `COLUMN` unless a caller names the other column of `COLUMNS` (build brief 59a).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

import sandbox
from sandbox import bars

MARKING = "SANDBOX, exploration, no claim"
COLUMN = "globalAccountRatio"
# The ratio columns a reading may be taken from, the first is PZ1's, the second is read by PM1's Stage 0 (brief 59a).
COLUMNS = ("globalAccountRatio", "topTraderPositionRatio")
ROW_STEP_MS = bars.INTERVAL_MS["5m"]
LENGTH_MS = bars.INTERVAL_MS["4h"]
FIRST_OPEN_MS = 1_638_316_800_000  # 2021-12-01 00:00 UTC, the first bar of the study brief
END_MS = sandbox.EXPLORE_END_MS - 86_400_000  # 2024-12-31 00:00 UTC, the close of the last bar

COUNT_KEYS = (
    "rowsInSpan",
    "rowsValid",
    "rowsNotFinite",
    "rowsNotPositive",
    "rowsOffGrid",
    "bars",
    "barsWithReading",
    "barsNoRow",
    "barsLastRowInvalid",
    "barsEarlierRowValid",
    "barsLastRowAtClose",
    "barsFullRows",
    "firstBarWithReading",
    "lastBarWithReading",
    "longestRunWithoutReading",
)

_INT64_MAX = int(np.iinfo(np.int64).max)


class ReadingError(ValueError):
    """The one error of this module: an input of the wrong type, shape or order, or a span that is not a grid."""


# ---------------------------------------------------------------------------------------------------------------------
# Input checks
# ---------------------------------------------------------------------------------------------------------------------


def _int_array(value: object, name: str) -> np.ndarray:
    """A 1-D numpy array of integer dtype as int64.

    # CHOICE: only a numpy array is accepted (a list or a Series is refused), so that the type of every input is one
    # thing. Unsigned dtypes are accepted when every value fits int64.
    """
    if not isinstance(value, np.ndarray) or value.ndim != 1 or value.dtype.kind not in "iu":
        raise ReadingError(f"{name} must be a 1-D numpy array of integer dtype")
    if value.dtype.kind == "u" and value.dtype.itemsize == 8 and value.size and int(value.max()) > _INT64_MAX:
        raise ReadingError(f"{name} holds a value above the int64 range")
    return value.astype(np.int64, copy=False)


def _time_array(time: object) -> np.ndarray:
    array = _int_array(time, "time")
    if array.size > 1 and not bool(np.all(array[1:] > array[:-1])):
        raise ReadingError("time must be strictly increasing")
    return array


def _value_array(values: object, size: int) -> np.ndarray:
    if not isinstance(values, np.ndarray) or values.ndim != 1 or values.dtype.kind != "f":
        raise ReadingError("values must be a 1-D numpy array of float dtype")
    if values.size != size:
        raise ReadingError("values must be as long as time")
    return values.astype(np.float64, copy=False)


def _whole(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int | np.integer):
        raise ReadingError(f"{name} must be a whole number (a bool or a float is refused)")
    return int(value)


def _positive(value: object, name: str) -> int:
    number = _whole(value, name)
    if number <= 0:
        raise ReadingError(f"{name} must be above zero")
    return number


def _is_valid(values: np.ndarray) -> np.ndarray:
    """True where a value is finite and above zero (an empty field arrives as NaN)."""
    with np.errstate(invalid="ignore"):
        return np.isfinite(values) & (values > 0)


def _frame_columns(frame: object, column: str = COLUMN) -> tuple[np.ndarray, np.ndarray]:
    """The columns `time` and `column` (default `COLUMN`) of a metrics frame as arrays. No other column is read."""
    if column not in COLUMNS:
        raise ReadingError(f"the ratio column must be one of {COLUMNS}, not {column!r}")
    if not isinstance(frame, pd.DataFrame) or "time" not in frame.columns or column not in frame.columns:
        raise ReadingError("the frame must be a metrics frame with the time column and the ratio column")
    return frame["time"].to_numpy(), frame[column].to_numpy()


# ---------------------------------------------------------------------------------------------------------------------
# The grid
# ---------------------------------------------------------------------------------------------------------------------


def grid(first_open_ms: int | None = None, end_ms: int | None = None, length_ms: int | None = None) -> np.ndarray:
    """The open times of the bars from the first open in steps of the length up to `end_ms - length_ms`.

    A `None` is replaced by the module constant, read at call time. The span from the first open to `end_ms` must be a
    positive whole number of bars. With the constants it holds 6,756 opens, the last one 2024-12-30 20:00 UTC.
    """
    first = _whole(FIRST_OPEN_MS if first_open_ms is None else first_open_ms, "first_open_ms")
    end = _whole(END_MS if end_ms is None else end_ms, "end_ms")
    length = _positive(LENGTH_MS if length_ms is None else length_ms, "length_ms")
    span = end - first
    if span <= 0 or span % length != 0:
        raise ReadingError("the span must be a positive whole number of bars")
    return first + np.arange(span // length, dtype=np.int64) * length


# ---------------------------------------------------------------------------------------------------------------------
# The reading of a bar
# ---------------------------------------------------------------------------------------------------------------------


def _last_row_index(time: np.ndarray, opens: np.ndarray, length: int) -> np.ndarray:
    """The index in `time` of the last row with `open < time <= open + length`, or -1, for each open."""
    index = np.full(opens.size, -1, dtype=np.int64)
    if time.size == 0 or opens.size == 0:
        return index
    last = np.searchsorted(time, opens + length, side="right") - 1
    position = np.flatnonzero(last >= 0)
    inside = time[last[position]] > opens[position]
    index[position[inside]] = last[position[inside]]
    return index


def last_row_index(time: np.ndarray, open_ms: np.ndarray, length_ms: int) -> np.ndarray:
    """For each bar the index in `time` of its last row (`open < time <= open + length`), or -1 when it has none.

    One `numpy.searchsorted` of the closes and a comparison with the opens. A row at exactly a bar's open belongs to the
    bar before, a row at exactly its close belongs to the bar. `open_ms` may be in any order and may repeat.
    """
    times = _time_array(time)
    opens = _int_array(open_ms, "open_ms")
    length = _positive(length_ms, "length_ms")
    return _last_row_index(times, opens, length)


def _readings(time: np.ndarray, values: np.ndarray, opens: np.ndarray, length: int) -> np.ndarray:
    out = np.full(opens.size, np.nan, dtype=np.float64)
    index = _last_row_index(time, opens, length)
    position = np.flatnonzero(index >= 0)
    value = values[index[position]]
    good = _is_valid(value)
    out[position[good]] = value[good]
    return out


def bar_readings(time: np.ndarray, values: np.ndarray, open_ms: np.ndarray, length_ms: int) -> np.ndarray:
    """The reading of each bar as float64, NaN for no reading.

    The bar's last row decides: if its value is finite and above zero it is the reading, else the bar has no reading,
    and no earlier row stands in. A bar with no row has no reading. No row after a bar's close can change its reading.
    """
    times = _time_array(time)
    series = _value_array(values, times.size)
    opens = _int_array(open_ms, "open_ms")
    length = _positive(length_ms, "length_ms")
    return _readings(times, series, opens, length)


def frame_readings(frame: pd.DataFrame, open_ms: np.ndarray, length_ms: int, *, column: str = COLUMN) -> np.ndarray:
    """`bar_readings` on the columns `time` and `column` (default `COLUMN`) of a metrics frame. No other is read."""
    time, values = _frame_columns(frame, column)
    return bar_readings(time, values, open_ms, length_ms)


# ---------------------------------------------------------------------------------------------------------------------
# The counts
# ---------------------------------------------------------------------------------------------------------------------


def _longest_run(missing: np.ndarray) -> int:
    """The longest run of successive True values, 0 for none."""
    padded = np.concatenate(([False], missing, [False])).astype(np.int8)
    edges = np.diff(padded)
    starts = np.flatnonzero(edges == 1)
    ends = np.flatnonzero(edges == -1)
    return int((ends - starts).max()) if starts.size else 0


def reading_counts(
    time: np.ndarray, values: np.ndarray, open_ms: np.ndarray, length_ms: int, row_step_ms: int = ROW_STEP_MS
) -> dict[str, int]:
    """Counts of the rows and of the bars of a regular grid. Every value is a plain int, no value of the ratio leaves.

    The grid must have at least one bar and be strictly increasing in steps of exactly `length_ms`. The span is the
    interval from the first open, not included, to the last open plus the length, included. The three row classes sum
    to `rowsInSpan` and the three bar classes (`barsWithReading`, `barsNoRow`, `barsLastRowInvalid`) sum to `bars`.
    `barsEarlierRowValid` counts the bars of `barsLastRowInvalid` that hold another row with a valid value, the bars on
    which the reading of this module and the reading "last row with a valid value" differ.
    """
    times = _time_array(time)
    series = _value_array(values, times.size)
    opens = _int_array(open_ms, "open_ms")
    length = _positive(length_ms, "length_ms")
    step = _positive(row_step_ms, "row_step_ms")
    if opens.size < 1 or (opens.size > 1 and not bool(np.all(np.diff(opens) == length))):
        raise ReadingError("open_ms must be a regular grid of at least one bar in steps of exactly length_ms")
    n_bars = int(opens.size)

    in_span = (times > opens[0]) & (times <= opens[-1] + length)
    span_time = times[in_span]
    span_valid = _is_valid(series[in_span])
    span_finite = np.isfinite(series[in_span])

    first_row = np.searchsorted(times, opens, side="right")
    after_last_row = np.searchsorted(times, opens + length, side="right")
    rows_in_bar = after_last_row - first_row
    has_row = rows_in_bar > 0
    position = np.flatnonzero(has_row)
    last_of_bar = after_last_row[position] - 1

    valid_all = _is_valid(series)
    last_valid = np.zeros(n_bars, dtype=bool)
    last_valid[position] = valid_all[last_of_bar]
    at_close = np.zeros(n_bars, dtype=bool)
    at_close[position] = times[last_of_bar] == opens[position] + length
    valid_before = np.concatenate(([0], np.cumsum(valid_all, dtype=np.int64)))
    valid_in_bar = valid_before[after_last_row] - valid_before[first_row]
    last_invalid = has_row & ~last_valid
    earlier_valid = last_invalid & (valid_in_bar >= 1)

    with_reading = np.flatnonzero(last_valid)
    counts = {
        "rowsInSpan": int(span_time.size),
        "rowsValid": int(span_valid.sum()),
        "rowsNotFinite": int((~span_finite).sum()),
        "rowsNotPositive": int((span_finite & ~span_valid).sum()),
        "rowsOffGrid": int((span_time % step != 0).sum()),
        "bars": n_bars,
        "barsWithReading": int(last_valid.sum()),
        "barsNoRow": int((~has_row).sum()),
        "barsLastRowInvalid": int(last_invalid.sum()),
        "barsEarlierRowValid": int(earlier_valid.sum()),
        "barsLastRowAtClose": int(at_close.sum()),
        "barsFullRows": int((rows_in_bar == length // step).sum()),
        "firstBarWithReading": int(with_reading[0]) if with_reading.size else -1,
        "lastBarWithReading": int(with_reading[-1]) if with_reading.size else -1,
        "longestRunWithoutReading": _longest_run(~last_valid),
    }
    return {key: counts[key] for key in COUNT_KEYS}


def frame_counts(
    frame: pd.DataFrame, open_ms: np.ndarray, length_ms: int, row_step_ms: int = ROW_STEP_MS, *, column: str = COLUMN
) -> dict[str, int]:
    """`reading_counts` on the columns `time` and `column` (default `COLUMN`) of a metrics frame.

    A frame without them is refused.
    """
    time, values = _frame_columns(frame, column)
    return reading_counts(time, values, open_ms, length_ms, row_step_ms)
