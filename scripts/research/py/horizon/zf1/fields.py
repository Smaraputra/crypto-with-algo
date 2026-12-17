"""Field rules of horizon-zf1 (lock draft 12, rule 3 items 1 and 5, rule 2 items 2 and 3): the event clock and the fee
class.

This module holds the one definition of both. Later parts reuse it and never define a second clock or class rule.

IMPORTS: the standard library, numpy and `horizon.zf1.data`, nothing else. A constant that this module needs from a
later part is passed in as an argument.

THE EVENT CLOCK `x`
- `event_clock_us` turns the clock column into integer microseconds. Null and 0 stay marked as missing (a mask) and are
  never converted, so a missing clock is never read as a time.
- `assert_clock_unit` asserts the unit (text rule 3 item 1: "asserted on every file"). The test is that every present
  clock lies within one day of its block time. A factor of 1,000 puts a 2025 time decades away, so the window tells the
  units apart. It does not judge how late an execution is: that is check C4's figure, read from the `clock` command.

THE FEE CLASS (text rule 3 item 5)
- A zero value is `Z` at any date. A null is `Z` from SPAN_FIRST on and `NULL_BEFORE_SPAN` before it. Any other value is
  `P`, `PLUS` or `ADV` by the sets file, else `OTHER`. "From SPAN_FIRST on" is judged by the UTC day of `x`, and by the
  file's date when `x` is null or zero.
- The sets file lists fee values by their canonical key (`data.value_key`). It is read by `read_sets`, and its sha256
  goes into every record that uses it.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from horizon.zf1 import data
from horizon.zf1.data import DataError

# Fee class codes, small integers. `ADV` is a standard account's advanced order.
Z = 0
P = 1
PLUS = 2
ADV = 3
OTHER = 4
NULL_BEFORE_SPAN = 5
CLASS_LABELS = ("Z", "P", "PLUS", "ADV", "OTHER", "NULL_BEFORE_SPAN")

ROLES = ("maker", "taker")
# The classes a sets file may list. `Z`, `OTHER` and `NULL_BEFORE_SPAN` are never listed: they follow from the value.
SET_CLASSES = {"P": P, "PLUS": PLUS, "ADV": ADV}
CLOCK_UNITS = ("us", "ms")

US_PER_DAY = 86_400_000_000
MS_TO_US = 1_000
MS_LIMIT = data.INT64_MAX // MS_TO_US
# The first microsecond at or after 2026-07-01 00:00:00 UTC (text rule 2 item 3).
NOTHING_FROM_US = data.NOTHING_FROM_MS * MS_TO_US
EPOCH = dt.date(1970, 1, 1)


def day_number(day: dt.date) -> int:
    """Days since 1970-01-01 of a UTC date."""
    return (day - EPOCH).days


def check_span_first(day: dt.date) -> dt.date:
    """SPAN_FIRST is a Monday inside the archive's dates (as the `spread` command requires)."""
    data.check_date(day)
    if day.weekday() != 0:
        raise DataError("--span-first is not a Monday, refused")
    return day


def parse_span_first(text: str) -> dt.date:
    return check_span_first(data.parse_day(text))


def check_clock_unit(unit: str) -> str:
    """The unit names `us` and `ms` only. The text of a refusal holds no value of the data."""
    if unit not in CLOCK_UNITS:
        raise DataError(f"the clock unit is refused, only {' and '.join(CLOCK_UNITS)} are accepted")
    return unit


# ---------------------------------------------------------------- the event clock


def event_clock_us(
    values: np.ndarray, unit: str, null: np.ndarray | None = None, label: str = ""
) -> tuple[np.ndarray, np.ndarray]:
    """The event clock as (int64 microseconds, missing mask).

    `values` is the clock column as int64 with nulls as 0 (as `checks.clock_array` returns it), `null` the optional
    null mask. A row is MISSING when its value is null or 0, and its microsecond value is 0 (never converted). `us` is
    unchanged. `ms` is multiplied by 1,000 after every present value above `INT64_MAX // 1,000` (or below its negative)
    has been refused, so nothing wraps silently. Any other unit is a ValueError.
    """
    # CHOICE: a null or 0 clock is kept as missing (value 0 with a mask) and never converted, and a millisecond value
    # too large to multiply by 1,000 stops the read instead of wrapping.
    if unit not in CLOCK_UNITS:
        raise ValueError("the clock unit must be us or ms")
    vals = np.asarray(values, dtype=np.int64)
    missing = vals == 0
    if null is not None:
        missing = missing | np.asarray(null, dtype=bool)
    present = np.where(missing, 0, vals)
    if unit == "us":
        return present, missing
    too_big = (present > MS_LIMIT) | (present < -MS_LIMIT)
    if too_big.any():
        raise DataError(
            f"{label or 'table'}: {int(too_big.sum())} row(s) with an event clock too large to convert from "
            "milliseconds to microseconds, the read stops"
        )
    return present * MS_TO_US, missing


def assert_clock_unit(x_us: np.ndarray, block_time_ms: np.ndarray, label: str) -> None:
    """For every row with a present clock (`x_us` not 0), `x_us // 1,000` lies within one day (86,400,000 ms) of its
    block time, else a DataError that names the file label and the count of such rows. It holds no value."""
    x = np.asarray(x_us, dtype=np.int64)
    block = np.asarray(block_time_ms, dtype=np.int64)
    far = (x != 0) & (np.abs(x // MS_TO_US - block) > data.DAY_MS)
    count = int(far.sum())
    if count:
        raise DataError(
            f"{label}: {count} row(s) with an event clock more than one day from the block time, "
            "the declared clock unit is wrong or the clock is broken, the read stops"
        )


# ---------------------------------------------------------------- the sets file and the fee class


@dataclass(frozen=True)
class FeeSets:
    """The fee values of each class, by role. `lookup[role][key]` is the class code of a listed key, `members[role]
    [label]` the sorted keys of a class."""

    lookup: Mapping[str, Mapping[str, int]]
    members: Mapping[str, Mapping[str, tuple[str, ...]]]


def parse_sets(content: Any) -> FeeSets:
    """Check a decoded sets file: exactly the roles `maker` and `taker`, each a map from class name (`P`, `PLUS`,
    `ADV`, any may be absent) to a list of canonical value keys. Refused: an unknown role or class, a key that is not a
    string, the null key, a key for which `data.key_is_zero` is true, and a key in two classes of one role."""
    # CHOICE: the sets file is a JSON object of the roles maker and taker, each a map from class name to a list of
    # canonical key strings. The null key, zero keys and a key in two classes of one role are refused.
    if not isinstance(content, dict) or set(content) != set(ROLES):
        raise DataError("the sets file must be an object with exactly the roles maker and taker")
    lookup: dict[str, dict[str, int]] = {}
    members: dict[str, dict[str, tuple[str, ...]]] = {}
    for role in ROLES:
        classes = content[role]
        if not isinstance(classes, dict) or not set(classes) <= set(SET_CLASSES):
            raise DataError(f"the sets file role {role} must be an object of the classes P, PLUS and ADV only")
        role_lookup: dict[str, int] = {}
        role_members: dict[str, tuple[str, ...]] = {}
        for label, code in SET_CLASSES.items():
            keys = classes.get(label, [])
            if not isinstance(keys, list):
                raise DataError(f"the sets file class {label} of role {role} must be a list")
            for key in keys:
                if key is None:
                    raise DataError("the sets file lists the null key, refused")
                if not isinstance(key, str) or not key:
                    raise DataError("the sets file lists a key that is not a non-empty string, refused")
                if data.key_is_zero(key):
                    raise DataError("the sets file lists a zero fee value, refused: zero is class Z by its value")
                if role_lookup.get(key, code) != code:
                    raise DataError(f"the sets file lists one key in two classes of role {role}, refused")
                role_lookup[key] = code
            role_members[label] = tuple(sorted(set(keys)))
        lookup[role] = role_lookup
        members[role] = role_members
    return FeeSets(lookup=lookup, members=members)


def read_sets(path: Path | str) -> tuple[FeeSets, str]:
    """Read the sets file through `data.resolve_metadata_file`. Returns the sets and the sha256 of the bytes read."""
    resolved = data.resolve_metadata_file(path, "sets file")
    raw = resolved.read_bytes()
    try:
        content = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise DataError(f"sets file is not valid JSON: {resolved.name}") from None
    return parse_sets(content), data.sha256_bytes(raw)


def _base_class(key: str, lookup: Mapping[str, int]) -> int:
    if data.key_is_zero(key):
        return Z
    return lookup.get(key, OTHER)


def fee_class_encoded(
    keys: Sequence[str | None],
    index: np.ndarray,
    role: str,
    sets: FeeSets,
    x_us: np.ndarray,
    x_missing: np.ndarray,
    file_date: dt.date,
    span_first: dt.date,
) -> np.ndarray:
    """`fee_class` for rows given as the distinct value keys and, per row, the index of its key (-1 for a null).

    The class of each distinct key is found once, so a day of millions of rows costs one pass of numpy. Returns an int64
    array of class codes.
    """
    if role not in ROLES:
        raise ValueError("the role must be maker or taker")
    idx = np.asarray(index, dtype=np.int64)
    x = np.asarray(x_us, dtype=np.int64)
    gone = np.asarray(x_missing, dtype=bool)
    if not (len(idx) == len(x) == len(gone)):
        raise ValueError("keys, clock values and the missing mask must have the same length")
    lookup = sets.lookup[role]
    base = np.array([_base_class(k, lookup) if k is not None else OTHER for k in keys] + [OTHER], dtype=np.int64)
    day = np.where(gone, day_number(file_date), np.floor_divide(x, US_PER_DAY))
    null_class = np.where(day >= day_number(span_first), Z, NULL_BEFORE_SPAN)
    is_null = idx < 0
    safe = np.where(is_null, len(base) - 1, idx)
    return np.where(is_null, null_class, base[safe]).astype(np.int64)


def fee_class(
    keys: Sequence[str | None],
    role: str,
    sets: FeeSets,
    x_us: np.ndarray,
    x_missing: np.ndarray,
    file_date: dt.date,
    span_first: dt.date,
) -> np.ndarray:
    """The fee class code of each row of one side of a print (text rule 3 item 5).

    `keys` holds the canonical value key of each row (`data.value_key`, None for a null). `x_us` and `x_missing` are the
    event clock of `event_clock_us`. A zero value is `Z` at any date. A null is `Z` when its day is on or after
    `span_first` and `NULL_BEFORE_SPAN` before it, the day being the UTC day of `x`, or `file_date` when `x` is missing.
    Any other value is `P`, `PLUS` or `ADV` by the sets of `role`, else `OTHER`.
    """
    positions: dict[str, int] = {}
    distinct: list[str] = []
    index = np.empty(len(keys), dtype=np.int64)
    for i, key in enumerate(keys):
        if key is None:
            index[i] = -1
            continue
        known = positions.get(key)
        if known is None:
            known = len(distinct)
            positions[key] = known
            distinct.append(key)
        index[i] = known
    return fee_class_encoded(distinct, index, role, sets, x_us, x_missing, file_date, span_first)
