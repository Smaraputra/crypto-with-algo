"""`report.largest_codes` and `report.top_shares` and the leak tests of Part D2a (brief sections 3 and 4): no account
code is in the record, in the `repr` or `str` of any object `report` returns, or in an error text. The sentinel codes
987,651 and 987,652 are positions of arrays of length 987,700, so they are real account codes of such an index.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

import numpy as np
import pytest

from horizon.zf1 import accumulate, fields, report
from tests.test_horizon_zf1_d2a_support import SPAN_FIRST, make_counts, make_setup

SENTINEL_Z = 987_651
SENTINEL_P = 987_652
LENGTH = 987_700
# a code as a whole number in a text: not inside a longer run of digits and not the fraction of a float
CODE_IN_TEXT = re.compile(r"(?<![0-9.])(987651|987652)(?![0-9])")


def sentinel_counts() -> accumulate.AccountCounts:
    """Counts of length 987,700 in which class Z of each leg is largest at 987,651 and class P at 987,652."""
    counts: dict[str, dict[str, np.ndarray]] = {}
    for leg in ("M", "T"):
        per_class = {label: np.zeros(LENGTH, dtype=np.int64) for label in report.COUNTED_LABELS}
        per_class["Z"][[5, SENTINEL_Z]] = (3, 50)
        per_class["P"][[9, SENTINEL_P]] = (2, 40)
        per_class["PLUS"][SENTINEL_Z] = 7
        counts[leg] = per_class
    return accumulate.AccountCounts(counts=counts)


def leaks(text: str) -> bool:
    return CODE_IN_TEXT.search(text) is not None


# ---------------------------------------------------------------- largest_codes


def test_the_largest_account_of_a_class_is_its_largest_count_and_ties_go_to_the_smaller_position() -> None:
    counts = make_counts()
    mapping = report.largest_codes(counts, "M")
    # class Z holds 9 at positions 3 and 5, class P holds 6 at position 2
    assert mapping[fields.Z] == frozenset({3})
    assert mapping[fields.P] == frozenset({2})
    assert set(mapping) == {fields.Z, fields.P}
    assert len(mapping) == 2


def test_a_class_with_no_unit_has_an_empty_set_and_an_empty_array_too() -> None:
    counts = make_counts()
    counts.counts["T"]["Z"][:] = 0
    counts.counts["T"]["P"] = np.zeros(0, dtype=np.int64)
    mapping = report.largest_codes(counts, "T")
    assert mapping[fields.Z] == frozenset() and mapping[fields.P] == frozenset()


def test_the_mapping_is_read_only_and_a_mapping() -> None:
    mapping = report.largest_codes(make_counts(), "M")
    assert isinstance(mapping, Mapping)
    with pytest.raises(TypeError):
        mapping[fields.Z] = frozenset({1})  # type: ignore[index]
    with pytest.raises(TypeError):
        del mapping[fields.Z]  # type: ignore[attr-defined]
    with pytest.raises(KeyError):
        mapping[fields.PLUS]


def test_the_largest_codes_name_no_code_in_their_repr_or_str() -> None:
    mapping = report.largest_codes(sentinel_counts(), "M")
    assert mapping[fields.Z] == frozenset({SENTINEL_Z}) and mapping[fields.P] == frozenset({SENTINEL_P})
    for text in (repr(mapping), str(mapping), f"{mapping}", repr([mapping]), repr({"M": mapping})):
        assert "987651" not in text and "987652" not in text
        assert not leaks(text)
    assert repr(mapping) == str(mapping) == "<codes withheld>"


def test_the_specs_built_from_sentinel_codes_hold_none_in_a_repr() -> None:
    counts = sentinel_counts()
    held = {leg: report.largest_codes(counts, leg) for leg in ("M", "T")}
    specs = report.build_specs(
        registered_legs=("M", "T"),
        d_z_us=300_000,
        d_p_by_fee=(("200", 140_000),),
        span_first=SPAN_FIRST,
        excluded_codes=held,
    )
    largest = [spec for spec in specs if spec.name.endswith(".without_largest")]
    assert len(largest) == 2
    for spec in largest:
        assert spec.mask.excluded_codes is held[spec.leg]
        assert spec.mask.excluded_codes[fields.Z] == frozenset({SENTINEL_Z})
    for spec in specs:
        assert not leaks(repr(spec)) and not leaks(str(spec)) and not leaks(repr(spec.mask))
    assert not leaks(repr(specs))


def test_a_bad_count_is_refused_with_a_text_that_holds_no_code() -> None:
    counts = sentinel_counts()
    wrong_type = accumulate.AccountCounts(
        counts={"M": {**counts.counts["M"], "Z": counts.counts["M"]["Z"].astype(float)}}
    )
    no_class = accumulate.AccountCounts(counts={"M": {"Z": counts.counts["M"]["Z"]}})
    two_dimensional = accumulate.AccountCounts(
        counts={"M": {"Z": np.zeros((2, 2), dtype=np.int64), "P": np.zeros(1, np.int64)}}
    )
    for held, leg in ((wrong_type, "M"), (no_class, "M"), (counts, "X"), (two_dimensional, "M")):
        with pytest.raises(ValueError) as caught:
            report.largest_codes(held, leg)
        assert not leaks(str(caught.value))
    with pytest.raises(ValueError):
        report.top_shares(no_class, "M")


# ---------------------------------------------------------------- top_shares


def test_the_share_of_the_ten_largest_accounts_is_their_units_over_all_units() -> None:
    counts = make_counts(length=14)
    counts.counts["M"]["Z"][:] = 0
    counts.counts["M"]["Z"][:12] = (10, 9, 8, 7, 6, 5, 4, 3, 2, 1, 1, 1)
    shares = report.top_shares(counts, "M")
    assert list(shares) == ["Z", "P", "PLUS", "ADV", "OTHER"]
    # the ten largest hold 10 + 9 + ... + 1 = 55 of 57 units
    assert shares["Z"] == pytest.approx(55 / 57)
    assert shares["P"] == 1.0 and shares["PLUS"] == 1.0
    assert shares["ADV"] == "n/a" and shares["OTHER"] == "n/a"


def test_all_counts_zero_gives_na_for_every_class() -> None:
    zero = accumulate.AccountCounts(
        counts={leg: {label: np.zeros(5, dtype=np.int64) for label in report.COUNTED_LABELS} for leg in ("M", "T")}
    )
    assert report.top_shares(zero, "M") == dict.fromkeys(report.COUNTED_LABELS, "n/a")
    assert report.top_shares(zero, "T") == dict.fromkeys(report.COUNTED_LABELS, "n/a")


def test_top_shares_returns_shares_only_and_no_null_class() -> None:
    shares = report.top_shares(sentinel_counts(), "T")
    assert "NULL_BEFORE_SPAN" not in shares
    assert shares["Z"] == 1.0 and shares["P"] == 1.0 and shares["PLUS"] == 1.0
    assert all(isinstance(value, float | str) for value in shares.values())
    assert not leaks(json.dumps(shares))


# ---------------------------------------------------------------- the record


def test_the_record_and_every_refusal_of_build_views_hold_no_sentinel_code() -> None:
    counts = sentinel_counts()
    setup = make_setup(counts=counts)
    record = setup.views()
    text = json.dumps(record, sort_keys=True)
    assert not leaks(text)
    shares = record["legs"]["M"]["share of units held by the ten largest accounts"]
    assert shares["Z"] == 1.0 and shares["P"] == 1.0
    # the counts of the two legs are read by their own leg
    broken = accumulate.AccountCounts(counts={"M": counts.counts["M"]})
    with pytest.raises(ValueError) as caught:
        setup.views(account_counts=broken)
    assert not leaks(str(caught.value)) and not leaks(repr(caught.value))
    short = {name: found for name, found in setup.view_sums.items() if name != "T.without_largest"}
    with pytest.raises(ValueError) as caught_again:
        setup.views(view_sums=short)
    assert not leaks(str(caught_again.value))
    for spec in setup.specs:
        assert not leaks(repr(spec))


def test_the_codes_travel_only_into_the_mask_of_the_without_largest_specs() -> None:
    setup = make_setup(counts=sentinel_counts())
    holders: list[Any] = [spec.name for spec in setup.specs if spec.mask.excluded_codes is not None]
    assert holders == ["M.without_largest", "T.without_largest"]
