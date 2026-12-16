"""Tests for sandbox.pz1_reading: PZ1's reading of a 4h bar from 5-minute metrics rows and its counts (brief 58a).

SANDBOX, exploration, no claim. Every input is built in memory. No file is read and no pull is opened. Seeds: 46,001 to
46,005 only, through `numpy.random.default_rng`, for the drawn rows and opens of tests 5, 6 and 10. Every hand case
states its arithmetic in a comment.

Time is written in ms. A "minute" below is 60,000 ms. A row of a metrics frame is stamped on a 5-minute grid, a 4h bar
holds 48 of them, and a bar covers the interval from its open (not included) to its close (included).
"""

from __future__ import annotations

import ast
import math
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import sandbox
from sandbox import pulls, pz1_reading
from sandbox.studies import dr1_depth_rank

MARKING = "SANDBOX, exploration, no claim"
MINUTE = 60_000
STEP = 300_000
BAR = 14_400_000


def ints(*values: int) -> np.ndarray:
    return np.array(values, dtype=np.int64)


def floats(*values: float) -> np.ndarray:
    return np.array(values, dtype=np.float64)


def ms_of(year: int, month: int, day: int, hour: int = 0) -> int:
    return int(datetime(year, month, day, hour, tzinfo=UTC).timestamp()) * 1000


def drawn_rows(rng: np.random.Generator, n: int = 400) -> tuple[np.ndarray, np.ndarray]:
    """About `n` rows on the 5-minute grid from the first step after zero: about one row in ten is missing, one in
    ten is moved off the grid by less than a step (so the order is kept), and one value in ten is NaN."""
    base = (np.arange(n, dtype=np.int64) + 1) * STEP
    keep = rng.random(n) > 0.1
    jitter = np.where(rng.random(n) < 0.1, rng.integers(1, STEP, size=n), 0)
    time = (base + jitter)[keep]
    values = rng.uniform(0.5, 2.0, size=n)[keep]
    values[rng.random(values.size) < 0.1] = np.nan
    return time.astype(np.int64), values


def same_bits(left: np.ndarray, right: np.ndarray) -> bool:
    return left.shape == right.shape and left.tobytes() == right.tobytes()


# ---- 1. constants and the grid ----


def test_1_constants_are_the_typed_ones() -> None:
    # 2021-12-01 00:00 UTC by datetime. The last bar closes 2024-12-31 00:00 UTC, one day before the end of exploration.
    assert pz1_reading.FIRST_OPEN_MS == ms_of(2021, 12, 1)
    assert pz1_reading.END_MS == sandbox.EXPLORE_END_MS - 86_400_000 == dr1_depth_rank.END_MS
    assert pz1_reading.END_MS == ms_of(2024, 12, 31)
    assert pz1_reading.LENGTH_MS == 14_400_000
    assert pz1_reading.ROW_STEP_MS == 300_000
    assert pz1_reading.COLUMN == "globalAccountRatio"
    assert pz1_reading.COLUMN in pulls._METRICS_COLUMNS
    assert pz1_reading.MARKING == MARKING
    assert issubclass(pz1_reading.ReadingError, ValueError)


def test_1_the_grid_of_the_study_holds_6756_opens() -> None:
    opens = pz1_reading.grid()
    # 2021-12-01 to 2024-12-31 is 365 + 365 + 366 + 30 = 1,126 days (the year to 2024-12-01 holds 29 February 2024),
    # six 4h bars a day: 6,756 bars. The last one opens at 2024-12-30 20:00 UTC.
    assert opens.dtype == np.int64
    assert opens.size == 1126 * 6 == 6756
    assert int(opens[0]) == pz1_reading.FIRST_OPEN_MS
    assert int(opens[-1]) == ms_of(2024, 12, 30, 20)
    assert bool(np.all(np.diff(opens) == pz1_reading.LENGTH_MS))


def test_1_a_patched_span_gives_the_short_grid_and_a_broken_span_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pz1_reading, "FIRST_OPEN_MS", ms_of(2024, 6, 1))
    monkeypatch.setattr(pz1_reading, "END_MS", ms_of(2024, 6, 4))
    opens = pz1_reading.grid()
    # three days of six bars
    assert opens.size == 18
    assert int(opens[0]) == ms_of(2024, 6, 1)
    assert int(opens[-1]) == ms_of(2024, 6, 3, 20)
    # explicit arguments win over the constants: 0, 10, 20, 30 for a span of 40 in steps of 10
    assert pz1_reading.grid(0, 40, 10).tolist() == [0, 10, 20, 30]
    with pytest.raises(pz1_reading.ReadingError):
        pz1_reading.grid(0, 45, 10)
    with pytest.raises(pz1_reading.ReadingError):
        pz1_reading.grid(40, 40, 10)
    with pytest.raises(pz1_reading.ReadingError):
        pz1_reading.grid(40, 0, 10)
    with pytest.raises(pz1_reading.ReadingError):
        pz1_reading.grid(0, 40, 0)
    with pytest.raises(pz1_reading.ReadingError):
        pz1_reading.grid(0, 40, True)  # type: ignore[arg-type]
    with pytest.raises(pz1_reading.ReadingError):
        pz1_reading.grid(0.0, 40, 10)  # type: ignore[arg-type]
    monkeypatch.setattr(pz1_reading, "END_MS", ms_of(2024, 6, 4) + 1)
    with pytest.raises(pz1_reading.ReadingError):
        pz1_reading.grid()


# ---- 2. the edges of a bar, by hand ----


def test_2_a_row_at_the_open_belongs_to_the_bar_before_and_a_row_at_the_close_to_the_bar() -> None:
    # Four bars of 1,000 ms opening at 1,000, 2,000, 3,000 and 4,000. Bar 0 covers (1,000 to 2,000], bar 1 (2,000 to
    # 3,000], bar 2 (3,000 to 4,000], bar 3 (4,000 to 5,000].
    #   row 1,000 value 7.0: at the open of bar 0, so it belongs to the bar before, which is not in the grid
    #   row 2,000 value 2.0: at the close of bar 0 and the open of bar 1, so bar 0 reads it and bar 1 does not
    #   row 2,001 value 3.0: 1 ms after the open of bar 1, so bar 1 reads it
    #   row 4,000 value 5.0: at the close of bar 2 and the open of bar 3, so bar 2 reads it
    #   bar 3 holds no row, so it has no reading
    time = ints(1_000, 2_000, 2_001, 4_000)
    values = floats(7.0, 2.0, 3.0, 5.0)
    opens = ints(1_000, 2_000, 3_000, 4_000)
    assert pz1_reading.last_row_index(time, opens, 1_000).tolist() == [1, 2, 3, -1]
    result = pz1_reading.bar_readings(time, values, opens, 1_000)
    assert result.dtype == np.float64
    np.testing.assert_array_equal(result, floats(2.0, 3.0, 5.0, math.nan))


def test_2_a_row_at_the_open_alone_is_read_by_no_bar_of_that_open() -> None:
    result = pz1_reading.bar_readings(ints(2_000), floats(2.0), ints(2_000), 1_000)
    assert np.isnan(result[0])
    assert pz1_reading.last_row_index(ints(2_000), ints(2_000), 1_000).tolist() == [-1]
    # the same row is read by the bar that closes there
    assert pz1_reading.bar_readings(ints(2_000), floats(2.0), ints(1_000), 1_000).tolist() == [2.0]


# ---- 3. the last row decides ----


@pytest.mark.parametrize(
    "last", [math.nan, 0.0, -1.5, math.inf, -math.inf], ids=["nan", "zero", "negative", "inf", "-inf"]
)
def test_3_a_last_row_that_is_not_finite_and_above_zero_leaves_the_bar_without_reading(last: float) -> None:
    # One bar of 1,000 ms from open 0. Its earlier row (100) holds the valid 2.0, its last row (900) holds `last`.
    result = pz1_reading.bar_readings(ints(100, 900), floats(2.0, last), ints(0), 1_000)
    assert result.shape == (1,)
    assert np.isnan(result[0])


def test_3_a_valid_last_row_is_read_bit_for_bit_although_an_earlier_row_is_nan() -> None:
    value = 1.0 / 3.0
    result = pz1_reading.bar_readings(ints(100, 900), floats(math.nan, value), ints(0), 1_000)
    assert same_bits(result, floats(value))
    # an earlier row that is zero, negative or infinite does not matter either
    result = pz1_reading.bar_readings(ints(100, 200, 300, 900), floats(0.0, -2.0, math.inf, value), ints(0), 1_000)
    assert same_bits(result, floats(value))


# ---- 4. no stale reading ----


def test_4_a_bar_without_a_row_between_two_bars_with_rows_has_no_reading() -> None:
    # bars (0 to 1,000], (1,000 to 2,000], (2,000 to 3,000]. Rows at 500 and 2,500 only, so the middle bar holds none.
    result = pz1_reading.bar_readings(ints(500, 2_500), floats(1.5, 2.5), ints(0, 1_000, 2_000), 1_000)
    np.testing.assert_array_equal(result, floats(1.5, math.nan, 2.5))


# ---- 5. nothing after the close matters ----


def test_5_no_row_after_a_bars_close_can_change_its_reading() -> None:
    rng = np.random.default_rng(46_001)
    time, values = drawn_rows(rng)
    opens = np.arange(9, dtype=np.int64) * BAR
    assert 0 < int(np.isnan(values).sum()) < values.size
    readings_seen = 0
    for k in (1, 3, 5):
        close = int(opens[k]) + BAR
        head = opens[: k + 1]
        base = pz1_reading.bar_readings(time, values, head, BAR)
        readings_seen += int(np.isfinite(base).sum())
        late = time > close
        assert bool(late.any())
        removed = pz1_reading.bar_readings(time[~late], values[~late], head, BAR)
        changed = values.copy()
        changed[late] = 99.0
        flipped = values.copy()
        flipped[late] = np.nan
        multiplied = values.copy()
        multiplied[late] = multiplied[late] * 7.5
        assert same_bits(base, removed), k
        assert same_bits(base, pz1_reading.bar_readings(time, changed, head, BAR)), k
        assert same_bits(base, pz1_reading.bar_readings(time, flipped, head, BAR)), k
        assert same_bits(base, pz1_reading.bar_readings(time, multiplied, head, BAR)), k
    # the comparison is not between arrays that are all NaN: the three heads hold 2 + 4 + 6 bars
    assert readings_seen > 0


# ---- 6. agreement with a plain loop ----


def reference(time: np.ndarray, values: np.ndarray, opens: np.ndarray, length: int) -> tuple[list[int], list[float]]:
    """The reading by the words of the rule: a loop over bars and rows."""
    index: list[int] = []
    reading: list[float] = []
    for open_ms in opens.tolist():
        last = -1
        for i, stamp in enumerate(time.tolist()):
            if open_ms < stamp <= open_ms + length:
                last = i
        index.append(last)
        value = float(values[last]) if last >= 0 else math.nan
        reading.append(value if (last >= 0 and math.isfinite(value) and value > 0) else math.nan)
    return index, reading


def test_6_the_vector_code_equals_a_loop_on_drawn_rows_and_unordered_repeated_opens() -> None:
    rng = np.random.default_rng(46_002)
    time, values = drawn_rows(rng)
    values[rng.random(values.size) < 0.05] = 0.0
    values[rng.random(values.size) < 0.05] = -0.5
    values[rng.random(values.size) < 0.03] = np.inf
    pool = rng.integers(0, 9 * BAR, size=60)
    # 499 opens drawn from a pool of 60 (so some repeat, in no order), and one open after the last row of the data: the
    # rows run to about 2,000 minutes and the bar of this open covers minutes 2,160 to 2,400
    opens = np.concatenate([pool[rng.integers(0, 60, size=499)], ints(9 * BAR)]).astype(np.int64)
    assert opens.size == 500 and np.unique(opens).size < 500
    assert not bool(np.all(np.diff(opens) >= 0))
    index, reading = reference(time, values, opens, BAR)
    assert pz1_reading.last_row_index(time, opens, BAR).tolist() == index
    np.testing.assert_array_equal(pz1_reading.bar_readings(time, values, opens, BAR), np.array(reading))
    assert -1 in index and any(i >= 0 for i in index)
    assert any(math.isnan(r) for r, i in zip(reading, index, strict=True) if i >= 0)


# ---- 7. refusals, empty inputs, a numpy length ----

BASE = {"time": ints(1, 2, 3), "values": floats(1.0, 2.0, 3.0), "open_ms": ints(0), "length_ms": 10}
REFUSED = {
    "float time": {"time": ints(1, 2, 3).astype(np.float64)},
    "2-D time": {"time": ints(1, 2, 3).reshape(1, 3)},
    "repeated time": {"time": ints(1, 1, 3)},
    "decreasing pair": {"time": ints(1, 3, 2)},
    "integer values": {"values": ints(1, 2, 3)},
    "values of another length": {"values": floats(1.0, 2.0)},
    "2-D values": {"values": floats(1.0, 2.0, 3.0).reshape(3, 1)},
    "float open_ms": {"open_ms": np.array([0.0])},
    "bool length": {"length_ms": True},
    "float length": {"length_ms": 10.0},
    "zero length": {"length_ms": 0},
    "negative length": {"length_ms": -10},
}


@pytest.mark.parametrize("name", list(REFUSED))
def test_7_each_refusal_is_a_reading_error(name: str) -> None:
    kwargs = {**BASE, **REFUSED[name]}
    with pytest.raises(pz1_reading.ReadingError):
        pz1_reading.bar_readings(**kwargs)
    if "values" not in REFUSED[name]:
        without_values = {key: value for key, value in kwargs.items() if key != "values"}
        with pytest.raises(pz1_reading.ReadingError):
            pz1_reading.last_row_index(**without_values)
    # the one error of the module is also a ValueError
    with pytest.raises(ValueError):
        pz1_reading.bar_readings(**kwargs)


def test_7_a_valid_call_of_the_base_inputs_is_not_refused() -> None:
    # rows 1, 2, 3 lie in (0 to 10], the last one is 3.0
    assert pz1_reading.bar_readings(**BASE).tolist() == [3.0]


def test_7_empty_time_and_empty_opens() -> None:
    result = pz1_reading.bar_readings(ints(), floats(), ints(0, 10), 10)
    assert result.shape == (2,) and bool(np.isnan(result).all())
    assert pz1_reading.last_row_index(ints(), ints(0, 10), 10).tolist() == [-1, -1]
    result = pz1_reading.bar_readings(ints(1, 2), floats(1.0, 2.0), ints(), 10)
    assert result.shape == (0,) and result.dtype == np.float64
    assert pz1_reading.last_row_index(ints(1, 2), ints(), 10).shape == (0,)


def test_7_a_numpy_integer_length_gives_the_same_readings_as_a_python_int() -> None:
    time = ints(1_000, 2_000, 2_001, 4_000)
    values = floats(7.0, 2.0, 3.0, 5.0)
    opens = ints(1_000, 2_000, 3_000, 4_000)
    plain = pz1_reading.bar_readings(time, values, opens, 1_000)
    assert same_bits(plain, pz1_reading.bar_readings(time, values, opens, np.int64(1_000)))
    assert same_bits(plain, pz1_reading.bar_readings(time, values, opens, np.int32(1_000)))
    assert pz1_reading.last_row_index(time, opens, np.int64(1_000)).tolist() == [1, 2, 3, -1]


# ---- 8. the frame functions ----


def frame_of(time: np.ndarray, values: np.ndarray, *, all_columns: bool) -> pd.DataFrame:
    data: dict[str, np.ndarray] = {"time": time}
    if all_columns:
        for name in pulls._METRICS_COLUMNS[1:]:
            data[name] = np.full(time.size, np.nan)
    data[pz1_reading.COLUMN] = values
    return pd.DataFrame(data)


def test_8_frame_functions_equal_the_array_functions_and_read_no_other_column() -> None:
    time = ints(*[m * MINUTE for m in (-10, 0, 5, 10, 15, 20, 45, 50, 55, 75, 85, 97, 105, 125)])
    values = floats(5.0, 5.0, 1.1, 1.2, 1.3, 1.4, 2.5, 2.6, math.nan, 0.0, math.inf, 3.3, 4.1, 6.0)
    opens = ints(*[m * MINUTE for m in (0, 20, 40, 60, 80, 100)])
    length = 20 * MINUTE
    expected_readings = pz1_reading.bar_readings(time, values, opens, length)
    expected_counts = pz1_reading.reading_counts(time, values, opens, length, STEP)
    for all_columns in (False, True):
        frame = frame_of(time, values, all_columns=all_columns)
        assert list(frame.columns)[0] == "time"
        assert len(frame.columns) == (7 if all_columns else 2)
        assert same_bits(pz1_reading.frame_readings(frame, opens, length), expected_readings)
        assert pz1_reading.frame_counts(frame, opens, length, STEP) == expected_counts
    # the default step is the 5-minute step of the module
    assert pz1_reading.frame_counts(frame_of(time, values, all_columns=False), opens, length) == expected_counts


def test_8_a_frame_without_the_time_or_the_ratio_column_is_refused() -> None:
    opens = ints(0)
    full = frame_of(ints(5 * MINUTE), floats(1.0), all_columns=True)
    for broken in (full.drop(columns=["time"]), full.drop(columns=[pz1_reading.COLUMN])):
        with pytest.raises(pz1_reading.ReadingError):
            pz1_reading.frame_readings(broken, opens, 20 * MINUTE)
        with pytest.raises(pz1_reading.ReadingError):
            pz1_reading.frame_counts(broken, opens, 20 * MINUTE)
    with pytest.raises(pz1_reading.ReadingError):
        pz1_reading.frame_readings({"time": ints(1)}, opens, 20 * MINUTE)  # type: ignore[arg-type]
    with pytest.raises(pz1_reading.ReadingError):
        pz1_reading.frame_counts({"time": ints(1)}, opens, 20 * MINUTE)  # type: ignore[arg-type]


# ---- 8b. the column parameter (build brief 59a) ----

OTHER = "topTraderPositionRatio"


def two_column_frame() -> tuple[pd.DataFrame, np.ndarray, np.ndarray, np.ndarray]:
    """Eight 5-minute rows over two bars of 20 minutes (opens 0 and 20 minutes), the two ratio columns differ.

    Rows at minutes 5, 10, 15, 20 fill bar 0 and 25, 30, 35, 40 fill bar 1. The default column ends bar 0 on 1.4 (a
    reading) and bar 1 on NaN (no reading). The other column ends bar 0 on 0.0 (no reading) and bar 1 on 2.4 (a
    reading).
    """
    time = ints(*[m * MINUTE for m in (5, 10, 15, 20, 25, 30, 35, 40)])
    default = floats(1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, math.nan)
    other = floats(2.1, math.nan, 2.2, 0.0, 2.3, math.inf, -1.0, 2.4)
    frame = pd.DataFrame({"time": time, pz1_reading.COLUMN: default, OTHER: other})
    return frame, time, default, other


def test_8b_the_columns_are_the_two_ratio_columns_of_the_metrics_rows() -> None:
    assert pz1_reading.COLUMNS == ("globalAccountRatio", "topTraderPositionRatio")
    assert pz1_reading.COLUMNS[0] == pz1_reading.COLUMN
    for name in pz1_reading.COLUMNS:
        assert name in pulls._METRICS_COLUMNS


def test_8b_the_other_column_is_counted_and_read_like_the_arrays_of_that_column() -> None:
    frame, time, default, other = two_column_frame()
    opens = ints(0, 20 * MINUTE)
    length = 20 * MINUTE
    counts = pz1_reading.frame_counts(frame, opens, length, STEP, column=OTHER)
    assert counts == pz1_reading.reading_counts(time, other, opens, length, STEP)
    assert counts != pz1_reading.frame_counts(frame, opens, length, STEP)
    assert counts == pz1_reading.frame_counts(frame, opens, length, column=OTHER)
    readings = pz1_reading.frame_readings(frame, opens, length, column=OTHER)
    assert same_bits(readings, pz1_reading.bar_readings(time, other, opens, length))
    assert not same_bits(readings, pz1_reading.frame_readings(frame, opens, length))
    # by hand: the other column's last rows are 0.0 (bar 0, not above zero) and 2.4 (bar 1)
    assert math.isnan(readings[0]) and readings[1] == 2.4
    assert pz1_reading.frame_readings(frame, opens, length)[0] == 1.4


def test_8b_a_frame_without_the_default_column_is_counted_for_the_other_and_refused_by_default() -> None:
    frame, _, _, _ = two_column_frame()
    narrow = frame.drop(columns=[pz1_reading.COLUMN])
    opens = ints(0, 20 * MINUTE)
    assert pz1_reading.frame_counts(narrow, opens, 20 * MINUTE, column=OTHER)["bars"] == 2
    assert pz1_reading.frame_readings(narrow, opens, 20 * MINUTE, column=OTHER).size == 2
    with pytest.raises(pz1_reading.ReadingError):
        pz1_reading.frame_counts(narrow, opens, 20 * MINUTE)
    with pytest.raises(pz1_reading.ReadingError):
        pz1_reading.frame_readings(narrow, opens, 20 * MINUTE)


def test_8b_a_column_outside_the_two_is_refused() -> None:
    frame, _, _, _ = two_column_frame()
    frame["openInterest"] = 1.0
    opens = ints(0, 20 * MINUTE)
    with pytest.raises(pz1_reading.ReadingError):
        pz1_reading.frame_counts(frame, opens, 20 * MINUTE, column="openInterest")
    with pytest.raises(pz1_reading.ReadingError):
        pz1_reading.frame_readings(frame, opens, 20 * MINUTE, column="openInterest")


def test_8b_the_default_call_equals_the_call_with_the_column_given() -> None:
    frame, _, _, _ = two_column_frame()
    opens = ints(0, 20 * MINUTE)
    given = pz1_reading.COLUMN
    assert pz1_reading.frame_counts(frame, opens, 20 * MINUTE) == pz1_reading.frame_counts(
        frame, opens, 20 * MINUTE, column=given
    )
    assert same_bits(
        pz1_reading.frame_readings(frame, opens, 20 * MINUTE),
        pz1_reading.frame_readings(frame, opens, 20 * MINUTE, column=given),
    )


# ---- 9. the counts by hand ----

# Six bars of 20 minutes from minute 0, so bar k covers minutes (20k to 20k + 20], four 5-minute rows fill a bar. Rows
# (minute: value), by bar:
#   before the span: -10: 5.0 and 0: 5.0 (the row at minute 0 is at the open of bar 0, so it is not in the span)
#   bar 0 (0 to 20]:   5: 1.1, 10: 1.2, 15: 1.3, 20: 1.4          four rows, the last at the close, all valid
#   bar 1 (20 to 40]:  no row
#   bar 2 (40 to 60]:  45: 2.5, 50: 2.6, 55: NaN                   three rows, the last NaN, two earlier rows valid
#   bar 3 (60 to 80]:  65: -1.0, 75: 0.0                           two rows, the last zero, no valid row
#   bar 4 (80 to 100]: 85: inf, 97: 3.3                            two rows, the last valid and off the grid (97 is
#                                                                  not a multiple of 5), the earlier one infinite
#   bar 5 (100 to 120]: 105: 4.1, 110: 4.2, 120: 4.3               three rows, the last at the close, all valid
#   after the span:    125: 6.0, 130: NaN
WORLD_TIME = [-10, 0, 5, 10, 15, 20, 45, 50, 55, 65, 75, 85, 97, 105, 110, 120, 125, 130]
WORLD_VALUES = [
    5.0,
    5.0,
    1.1,
    1.2,
    1.3,
    1.4,
    2.5,
    2.6,
    math.nan,
    -1.0,
    0.0,
    math.inf,
    3.3,
    4.1,
    4.2,
    4.3,
    6.0,
    math.nan,
]


def world() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    return (
        ints(*[m * MINUTE for m in WORLD_TIME]),
        floats(*WORLD_VALUES),
        ints(*[m * MINUTE for m in (0, 20, 40, 60, 80, 100)]),
    )


def test_9_every_count_equals_its_hand_value() -> None:
    time, values, opens = world()
    counts = pz1_reading.reading_counts(time, values, opens, 20 * MINUTE, STEP)
    # Rows in the span (0 to 120]: 4 + 0 + 3 + 2 + 2 + 3 = 14. Valid: 4 (bar 0) + 2 (bar 2) + 1 (bar 4) + 3 (bar 5) =
    # 10. Not finite: the NaN of bar 2 and the infinity of bar 4 = 2. Not positive (finite, at or below zero): -1.0
    # and 0.0 of bar 3 = 2. 10 + 2 + 2 = 14. Off the 5-minute grid: only minute 97 = 1.
    # Bars 6. With a reading (last row valid): bars 0, 4, 5 = 3. No row: bar 1 = 1. Last row not valid: bars 2 and 3
    # = 2. 3 + 1 + 2 = 6. An earlier valid row beside an invalid last row: bar 2 yes (2.5, 2.6), bar 3 no = 1. Last
    # row at the close: bar 0 (minute 20) and bar 5 (minute 120) = 2, bar 2 ends at 55, bar 3 at 75, bar 4 at 97.
    # Exactly four rows: bar 0 only = 1. First bar with a reading 0, last 5. Bars without a reading: 1, 2, 3 in a row
    # = run of 3.
    assert counts == {
        "rowsInSpan": 14,
        "rowsValid": 10,
        "rowsNotFinite": 2,
        "rowsNotPositive": 2,
        "rowsOffGrid": 1,
        "bars": 6,
        "barsWithReading": 3,
        "barsNoRow": 1,
        "barsLastRowInvalid": 2,
        "barsEarlierRowValid": 1,
        "barsLastRowAtClose": 2,
        "barsFullRows": 1,
        "firstBarWithReading": 0,
        "lastBarWithReading": 5,
        "longestRunWithoutReading": 3,
    }
    assert tuple(counts) == pz1_reading.COUNT_KEYS
    readings = pz1_reading.bar_readings(time, values, opens, 20 * MINUTE)
    np.testing.assert_array_equal(readings, floats(1.4, math.nan, math.nan, math.nan, 3.3, 4.3))


def test_9_a_world_without_a_reading_and_a_world_with_one_bar() -> None:
    opens = ints(0, 1_200_000, 2_400_000)
    empty = pz1_reading.reading_counts(ints(), floats(), opens, 1_200_000, STEP)
    assert empty["bars"] == 3 and empty["barsNoRow"] == 3 and empty["barsWithReading"] == 0
    assert empty["rowsInSpan"] == 0
    assert (empty["firstBarWithReading"], empty["lastBarWithReading"], empty["longestRunWithoutReading"]) == (-1, -1, 3)
    # one bar of 20 minutes with the four rows 5, 10, 15, 20 all valid
    one = pz1_reading.reading_counts(
        ints(300_000, 600_000, 900_000, 1_200_000), floats(1.0, 2.0, 3.0, 4.0), ints(0), 1_200_000, STEP
    )
    assert one["barsWithReading"] == 1 and one["barsFullRows"] == 1 and one["barsLastRowAtClose"] == 1
    assert (one["firstBarWithReading"], one["lastBarWithReading"], one["longestRunWithoutReading"]) == (0, 0, 0)


# ---- 10. identities on drawn rows, and the refusals of the counts ----


def test_10_the_identities_hold_on_drawn_rows() -> None:
    opens = np.arange(9, dtype=np.int64) * BAR
    for rng in (np.random.default_rng(46_003), np.random.default_rng(46_004), np.random.default_rng(46_005)):
        time, values = drawn_rows(rng)
        values[rng.random(values.size) < 0.05] = 0.0
        values[rng.random(values.size) < 0.05] = -3.0
        values[rng.random(values.size) < 0.03] = np.inf
        # the last row of bar 2 is made NaN and that of bar 5 zero, so that two bars have an invalid last row
        last = pz1_reading.last_row_index(time, opens, BAR)
        assert int(last[2]) >= 0 and int(last[5]) >= 0
        values[last[2]] = np.nan
        values[last[5]] = 0.0
        counts = pz1_reading.reading_counts(time, values, opens, BAR)
        assert counts["rowsValid"] + counts["rowsNotFinite"] + counts["rowsNotPositive"] == counts["rowsInSpan"]
        assert counts["barsWithReading"] + counts["barsNoRow"] + counts["barsLastRowInvalid"] == counts["bars"]
        assert counts["barsEarlierRowValid"] <= counts["barsLastRowInvalid"]
        readings = pz1_reading.bar_readings(time, values, opens, BAR)
        assert counts["barsWithReading"] == int(np.isfinite(readings).sum())
        assert counts["bars"] == 9
        assert counts["rowsNotFinite"] > 0 and counts["rowsNotPositive"] > 0 and counts["barsLastRowInvalid"] >= 2
        assert all(type(value) is int for value in counts.values())
        assert tuple(counts) == pz1_reading.COUNT_KEYS


def test_10_the_counts_refuse_a_grid_that_is_not_regular() -> None:
    time, values = ints(1, 2), floats(1.0, 2.0)
    for opens in (ints(), ints(0, 20, 40), ints(40, 20, 0), ints(0, 10, 10), ints(0, 10, 30)):
        with pytest.raises(pz1_reading.ReadingError):
            pz1_reading.reading_counts(time, values, opens, 10)
    # a regular grid of one bar and of three bars is accepted
    assert pz1_reading.reading_counts(time, values, ints(0), 10)["bars"] == 1
    assert pz1_reading.reading_counts(time, values, ints(0, 10, 20), 10)["bars"] == 3
    with pytest.raises(pz1_reading.ReadingError):
        pz1_reading.reading_counts(time, values, ints(0), 10, 0)
    with pytest.raises(pz1_reading.ReadingError):
        pz1_reading.reading_counts(time, values, ints(0), 10, True)  # type: ignore[arg-type]
    with pytest.raises(pz1_reading.ReadingError):
        pz1_reading.reading_counts(floats(1.0, 2.0), values, ints(0), 10)  # type: ignore[arg-type]


# ---- 11. the source of the module ----


def test_11_the_source_imports_and_holds_what_the_brief_allows() -> None:
    source = Path(pz1_reading.__file__)
    tree = ast.parse(source.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module != "__future__":
            imported.update(f"{node.module}.{alias.name}" for alias in node.names)
    assert imported == {"numpy", "pandas", "sandbox", "sandbox.bars"}
    names: set[str] = set()
    calls: set[str] = set()
    strings: list[str] = []
    big: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.Call):
            function = node.func
            calls.add(function.id if isinstance(function, ast.Name) else getattr(function, "attr", ""))
        elif isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                strings.append(node.value)
            elif type(node.value) is int and len(str(abs(node.value))) > 8:
                big.append(node.value)
    assert not names & {"random", "default_rng"}
    assert not calls & {"open", "read_bytes", "read_text", "read_csv", "ZipFile"}
    assert not [text for text in strings if text.endswith("USDT")]
    # the one 13-digit literal is FIRST_OPEN_MS, no other literal has more than eight digits
    assert big == [1_638_316_800_000] and len(str(big[0])) == 13
    assert MARKING in (ast.get_docstring(tree) or "")


# ---- gate 92 (rule A hunt): the last row exactly on the close ----


def test_3_an_invalid_last_row_exactly_on_the_close_leaves_the_bar_without_reading() -> None:
    # Two bars of 1,000 ms from opens 0 and 1,000. The row at 1,000 lies on the close of the first bar and belongs to
    # it, not to the second bar.
    time, opens = ints(100, 1_000), ints(0, 1_000)
    result = pz1_reading.bar_readings(time, floats(2.0, math.nan), opens, 1_000)
    assert np.isnan(result).all()
    counts = pz1_reading.reading_counts(time, floats(2.0, math.nan), opens, 1_000, 100)
    assert counts["barsLastRowInvalid"] == 1
    assert counts["barsEarlierRowValid"] == 1
    assert counts["barsNoRow"] == 1
    assert counts["barsLastRowAtClose"] == 1
    result = pz1_reading.bar_readings(time, floats(math.nan, 2.0), opens, 1_000)
    assert same_bits(result, floats(2.0, math.nan))
