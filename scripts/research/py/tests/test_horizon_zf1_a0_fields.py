"""Tests of horizon.zf1.fields (the event clock, the fee class and the sets file) and of the moved value keys."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from horizon.zf1 import checks, data, fields
from horizon.zf1.data import DataError

SPAN = dt.date(2025, 1, 20)  # a Monday
BEFORE = dt.date(2025, 1, 19)

SETS = fields.parse_sets(
    {
        "maker": {"P": ["20"], "PLUS": ["50"], "ADV": ["7"]},
        "taker": {"P": ["21"], "PLUS": ["51"], "ADV": ["8"]},
    }
)


def day_us(day: dt.date) -> int:
    """The first microsecond of a UTC day."""
    return int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC).timestamp()) * 1_000_000


def classes(
    keys: list[str | None],
    x_us: list[int],
    role: str = "maker",
    file_date: dt.date = SPAN,
    span_first: dt.date = SPAN,
) -> list[int]:
    x = np.array(x_us, dtype=np.int64)
    return fields.fee_class(keys, role, SETS, x, x == 0, file_date, span_first).tolist()


# ---------------------------------------------------------------- the value keys moved to data.py


def test_the_value_keys_have_one_definition_in_data() -> None:
    for name in ("value_key", "key_is_positive", "key_is_zero"):
        assert getattr(checks, name) is getattr(data, name)
        assert getattr(data, name).__module__ == "horizon.zf1.data"
    assert data.value_key(None) is None
    assert data.value_key(2.0) == "2" and data.value_key(Decimal("0.0200")) == "0.02"
    assert data.value_key(Decimal("12345678901234567890123456789012345")) == "12345678901234567890123456789012345"
    assert data.key_is_positive("0.5") and not data.key_is_positive("0") and not data.key_is_positive("abc")
    assert all(data.key_is_zero(k) for k in ("0", "0.0000", "-0", data.value_key(Decimal("-0"))))
    assert not data.key_is_zero("abc") and not data.key_is_zero("0.1")


# ---------------------------------------------------------------- the event clock


def test_event_clock_us_leaves_microseconds_unchanged_and_marks_null_and_zero_as_missing() -> None:
    values = np.array([1_700_000_000_000_000, 0, 5, 9], dtype=np.int64)
    null = np.array([False, False, True, False])
    x, missing = fields.event_clock_us(values, "us", null)
    assert x.tolist() == [1_700_000_000_000_000, 0, 0, 9]
    assert missing.tolist() == [False, True, True, False]
    x_no_mask, missing_no_mask = fields.event_clock_us(values, "us")
    assert x_no_mask.tolist() == [1_700_000_000_000_000, 0, 5, 9] and missing_no_mask.tolist() == [
        False,
        True,
        False,
        False,
    ]


def test_event_clock_us_multiplies_milliseconds_by_one_thousand_and_never_converts_a_missing_value() -> None:
    values = np.array([1_700_000_000_123, 0, 77], dtype=np.int64)
    x, missing = fields.event_clock_us(values, "ms", np.array([False, False, True]))
    assert x.tolist() == [1_700_000_000_123_000, 0, 0]
    assert missing.tolist() == [False, True, True]


def test_event_clock_us_refuses_a_millisecond_value_that_would_wrap_and_names_no_value() -> None:
    limit = data.INT64_MAX // 1_000
    x, missing = fields.event_clock_us(np.array([limit, -limit], dtype=np.int64), "ms")
    assert x.tolist() == [limit * 1_000, -limit * 1_000] and not missing.any()
    for bad in (limit + 1, -limit - 1):
        with pytest.raises(DataError) as info:
            fields.event_clock_us(np.array([5, bad], dtype=np.int64), "ms", label="date=2025-01-20/trades.parquet")
        text = str(info.value)
        assert "date=2025-01-20/trades.parquet" in text and "1 row(s)" in text and str(abs(bad)) not in text
    # the same value in microseconds is not converted and so passes
    x_us, _ = fields.event_clock_us(np.array([limit + 1], dtype=np.int64), "us")
    assert x_us.tolist() == [limit + 1]


def test_event_clock_us_refuses_any_other_unit() -> None:
    for unit in ("ns", "s", "US", ""):
        with pytest.raises(ValueError):
            fields.event_clock_us(np.array([1], dtype=np.int64), unit)
        with pytest.raises(DataError):
            fields.check_clock_unit(unit)
    assert fields.check_clock_unit("us") == "us" and fields.check_clock_unit("ms") == "ms"


# ---------------------------------------------------------------- the unit assertion


def test_the_clock_unit_assertion_passes_a_clock_two_hours_after_its_block_time() -> None:
    block = np.array([1_737_331_200_000, 1_737_331_201_000], dtype=np.int64)  # 2025-01-20 00:00:00 and :01
    two_hours = (block + 2 * 3_600_000) * 1_000
    fields.assert_clock_unit(two_hours, block, "date=2025-01-20/trades.parquet")
    fields.assert_clock_unit(block * 1_000 + 22_000, block, "label")


def test_the_clock_unit_assertion_window_is_exactly_one_day_and_skips_a_missing_clock() -> None:
    block = np.full(4, 1_737_331_200_000, dtype=np.int64)
    day = data.DAY_MS
    inside = np.array([(block[0] + day) * 1_000, (block[0] - day) * 1_000, 0, 0], dtype=np.int64)
    fields.assert_clock_unit(inside, block, "label")
    for far in ((block[0] + day + 1) * 1_000, (block[0] - day - 1) * 1_000):
        with pytest.raises(DataError, match="1 row"):
            fields.assert_clock_unit(np.array([far, 0, 0, 0], dtype=np.int64), block, "label")


def test_rows_in_the_wrong_declared_unit_stop_and_the_message_holds_the_label_and_a_count_only() -> None:
    block = np.array([1_737_331_200_000 + 1_000 * i for i in range(3)], dtype=np.int64)
    clock_us = block * 1_000 + 5_000  # the clock really is in microseconds
    label = "date=2025-01-20/trades.parquet"
    declared_us, _ = fields.event_clock_us(clock_us, "us")
    fields.assert_clock_unit(declared_us, block, label)
    wrongly_ms, _ = fields.event_clock_us(clock_us, "ms")  # microseconds declared as milliseconds
    with pytest.raises(DataError) as info:
        fields.assert_clock_unit(wrongly_ms, block, label)
    assert label in str(info.value) and "3 row(s)" in str(info.value)
    assert not any(str(v) in str(info.value) for v in clock_us.tolist())
    clock_ms = block + 5  # the clock really is in milliseconds
    wrongly_us, _ = fields.event_clock_us(clock_ms, "us")  # milliseconds declared as microseconds
    with pytest.raises(DataError, match="3 row"):
        fields.assert_clock_unit(wrongly_us, block, label)
    right_ms, _ = fields.event_clock_us(clock_ms, "ms")
    fields.assert_clock_unit(right_ms, block, label)


# ---------------------------------------------------------------- the fee class


def test_each_class_is_returned_by_its_value_for_the_role_that_lists_it() -> None:
    on_span = day_us(SPAN) + 1_000_000
    expected = [fields.P, fields.PLUS, fields.ADV, fields.OTHER, fields.OTHER]
    assert classes(["20", "50", "7", "99", "(null)"], [on_span] * 5, "maker") == expected
    # the taker sets list other values: the maker's P value is OTHER for a taker
    assert classes(["21", "51", "8", "20"], [on_span] * 4, "taker") == [fields.P, fields.PLUS, fields.ADV, fields.OTHER]
    assert classes(["20"], [on_span], "taker") == [fields.OTHER]
    assert [fields.CLASS_LABELS[c] for c in range(6)] == ["Z", "P", "PLUS", "ADV", "OTHER", "NULL_BEFORE_SPAN"]


def test_a_zero_value_is_class_z_at_any_date_in_every_spelling() -> None:
    zero_keys = ["0", "0.0000", data.value_key(Decimal("-0")), data.value_key(0.0), data.value_key(Decimal("0.000"))]
    before, on_span = day_us(BEFORE) + 5, day_us(SPAN) + 5
    for x in (before, on_span, 0):
        assert classes(zero_keys, [x] * len(zero_keys)) == [fields.Z] * len(zero_keys)
    assert classes(zero_keys, [0] * len(zero_keys), file_date=BEFORE) == [fields.Z] * len(zero_keys)


def test_a_null_is_z_from_span_first_on_and_null_before_span_before_it() -> None:
    last_before = day_us(SPAN) - 1  # 2025-01-19 23:59:59.999999
    first_on = day_us(SPAN)  # 2025-01-20 00:00:00.000000
    later = day_us(SPAN + dt.timedelta(days=40)) + 7
    got = classes([None, None, None], [last_before, first_on, later])
    assert got == [fields.NULL_BEFORE_SPAN, fields.Z, fields.Z]


def test_a_value_keeps_its_class_before_span_first() -> None:
    before = day_us(BEFORE) + 1
    assert classes(["20", "50", "7", "99"], [before] * 4) == [fields.P, fields.PLUS, fields.ADV, fields.OTHER]


def test_a_row_with_a_missing_clock_is_placed_by_the_date_of_its_file() -> None:
    assert classes([None, None], [0, 0], file_date=BEFORE) == [fields.NULL_BEFORE_SPAN] * 2
    assert classes([None, None], [0, 0], file_date=SPAN) == [fields.Z] * 2
    # a present clock wins over the file's date
    assert classes([None], [day_us(BEFORE) + 3], file_date=SPAN) == [fields.NULL_BEFORE_SPAN]
    assert classes([None], [day_us(SPAN) + 3], file_date=BEFORE) == [fields.Z]


def test_the_encoded_form_gives_the_same_classes_as_the_per_row_form() -> None:
    keys: list[str | None] = ["20", None, "0", "99", "50", None, "20", "7"]
    x = np.array(
        [day_us(SPAN) + 1, day_us(BEFORE) + 1, 0, day_us(SPAN), day_us(SPAN), 0, day_us(BEFORE), 5], dtype=np.int64
    )
    missing = x == 0
    per_row = fields.fee_class(keys, "maker", SETS, x, missing, SPAN, SPAN)
    distinct = ["20", "0", "99", "50", "7"]
    index = np.array([0, -1, 1, 2, 3, -1, 0, 4], dtype=np.int64)
    encoded = fields.fee_class_encoded(distinct, index, "maker", SETS, x, missing, SPAN, SPAN)
    assert encoded.tolist() == per_row.tolist()
    assert per_row.tolist() == [
        fields.P, fields.NULL_BEFORE_SPAN, fields.Z, fields.OTHER, fields.PLUS, fields.Z, fields.P, fields.ADV,
    ]  # fmt: skip
    empty = fields.fee_class_encoded(
        [], np.array([-1, -1], dtype=np.int64), "maker", SETS, x[:2], missing[:2], SPAN, SPAN
    )
    assert empty.tolist() == [fields.Z, fields.NULL_BEFORE_SPAN]  # the days of x[0] and x[1]: on and before SPAN_FIRST


def test_the_fee_class_refuses_an_unknown_role_and_misaligned_arrays() -> None:
    x = np.array([day_us(SPAN)], dtype=np.int64)
    with pytest.raises(ValueError):
        fields.fee_class(["20"], "both", SETS, x, x == 0, SPAN, SPAN)
    with pytest.raises(ValueError):
        fields.fee_class(["20", "50"], "maker", SETS, x, x == 0, SPAN, SPAN)


# ---------------------------------------------------------------- the sets file


def write(tmp_path: Path, content: Any, name: str = "sets.json") -> Path:
    path = tmp_path / name
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    return path


def test_the_sets_file_is_read_through_the_metadata_resolver_and_hashed(tmp_path: Path) -> None:
    content = {"maker": {"P": ["20", "25"], "PLUS": ["50"]}, "taker": {"ADV": ["8"]}}
    path = write(tmp_path, content)
    sets, sha = fields.read_sets(path)
    assert sha == hashlib.sha256(path.read_bytes()).hexdigest()
    assert sets.lookup["maker"] == {"20": fields.P, "25": fields.P, "50": fields.PLUS}
    assert sets.lookup["taker"] == {"8": fields.ADV}
    assert sets.members["maker"] == {"P": ("20", "25"), "PLUS": ("50",), "ADV": ()}
    # the same key may sit in different classes of different roles
    shared = fields.parse_sets({"maker": {"P": ["20"]}, "taker": {"PLUS": ["20"]}})
    assert shared.lookup["maker"]["20"] == fields.P and shared.lookup["taker"]["20"] == fields.PLUS
    assert fields.parse_sets({"maker": {}, "taker": {}}).lookup == {"maker": {}, "taker": {}}


def test_the_sets_file_refuses_a_day_file_a_missing_file_and_bad_json(tmp_path: Path) -> None:
    with pytest.raises(DataError, match="sets file missing"):
        fields.read_sets(tmp_path / "nothing.json")
    day_folder = tmp_path / "date=2025-01-20"
    day_folder.mkdir()
    inside = write(day_folder, {"maker": {}, "taker": {}})
    with pytest.raises(DataError, match="day file or lies inside"):
        fields.read_sets(inside)
    with pytest.raises(DataError, match="not valid JSON"):
        fields.read_sets(write(tmp_path, "{not json", "bad.json"))


@pytest.mark.parametrize(
    "content",
    [
        {"maker": {}},  # a role is missing
        {"maker": {}, "taker": {}, "both": {}},  # an unknown role
        {"maker": {"Z": ["1"]}, "taker": {}},  # a class a sets file may not list
        {"maker": {"OTHER": ["1"]}, "taker": {}},
        {"maker": {"P": ["20"], "PLUS": ["20"]}, "taker": {}},  # overlap within a role
        {"maker": {"P": ["20"]}, "taker": {"ADV": ["8"], "PLUS": ["8"]}},
        {"maker": {"P": ["0"]}, "taker": {}},  # a zero value
        {"maker": {"P": ["0.0000"]}, "taker": {}},
        {"maker": {}, "taker": {"ADV": ["-0"]}},
        {"maker": {"P": [None]}, "taker": {}},  # the null key
        {"maker": {"P": [5]}, "taker": {}},  # not a string
        {"maker": {"P": [""]}, "taker": {}},
        {"maker": {"P": "20"}, "taker": {}},  # not a list
        {"maker": ["P"], "taker": {}},
        ["maker", "taker"],
    ],
)
def test_the_sets_file_refuses_what_the_brief_names(content: Any) -> None:
    with pytest.raises(DataError):
        fields.parse_sets(content)


def test_a_refusal_of_the_sets_file_names_no_fee_value() -> None:
    with pytest.raises(DataError) as info:
        fields.parse_sets({"maker": {"P": ["123456"], "PLUS": ["123456"]}, "taker": {}})
    assert "123456" not in str(info.value)


# ---------------------------------------------------------------- SPAN_FIRST


def test_span_first_must_be_a_monday_inside_the_archive_dates() -> None:
    assert fields.parse_span_first("2025-01-20") == SPAN
    for text in ("2025-01-21", "2025-01-19", "2025-02-02"):
        with pytest.raises(DataError, match="not a Monday"):
            fields.parse_span_first(text)
    with pytest.raises(DataError, match="before the first archive day"):
        fields.parse_span_first("2025-01-13")
    with pytest.raises(DataError, match="after the hard last day"):
        fields.parse_span_first("2026-07-06")
    assert fields.day_number(dt.date(1970, 1, 2)) == 1 and fields.day_number(SPAN) == 20_108
