"""Tests of horizon.zf1.accumulate, Part A1c, part 6: the refusals of `run_pass` for specs and account sets, and the
query offsets that `built_offsets` names.

Every refusal comes before the walk: the archive root of these tests does not exist and the price source fails the test
if it is asked, so a refusal that came late would end in another error. The text of a refusal names the spec and the
field and holds no digit (so no value of the data and no account id). The checks are written out in `accumulate`
(`_check_specs`, `_check_accounts`), one case each below. No test could be run where this file was written: the lead
runs them.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from horizon.zf1 import accumulate, estimate, fields, lock
from tests.test_horizon_zf1_a1_skeleton_support import ACCOUNT, assert_no_account_id, run_walk
from tests.test_horizon_zf1_a1b_support import D1, D2, FEE_Z, W1, B, S, Scenario, fill
from tests.test_horizon_zf1_a1c_support import spec

Z, P = fields.Z, fields.P
NULL = fields.NULL_BEFORE_SPAN
LEVEL = estimate.KIND_LEVEL
TWO_REF = accumulate.VALUE_TWO_REF
ACCOUNTS = np.array([ACCOUNT + 1, ACCOUNT + 2], dtype=np.int64)
ELIGIBLE = {(1, W1): 1.0}
EXTRA_T = (-1, -600_000)
EXTRA_M = (5 * S,)
GOOD_T = spec("good", "T", classes=(Z, P))
GOOD_M = spec("good", "M", classes=(Z, P))
EMPTY_SETS = {"M": frozenset(), "T": frozenset()}


def alter(base: accumulate.ViewSpec, **changes: Any) -> accumulate.ViewSpec:
    return dataclasses.replace(base, **changes)


def with_mask(base: accumulate.ViewSpec, **given: Any) -> accumulate.ViewSpec:
    return alter(base, mask=accumulate.UnitMask(**given))


def level_t(**changes: Any) -> accumulate.ViewSpec:
    return alter(GOOD_T, kind=LEVEL, classes=(Z,), offsets=(-300_000,), **changes)


# (case id, the `specs` argument): refused on a config WITH an account index and the extra offsets above
SPEC_CASES: list[tuple[str, Any]] = [
    ("not_a_spec", ["text"]),
    ("a_string", "text"),
    ("not_a_sequence", 42),
    ("name_twice", [GOOD_T, GOOD_T]),
    ("empty_name", [alter(GOOD_T, name="")]),
    ("name_not_text", [alter(GOOD_T, name=5)]),
    ("unknown_leg", [alter(GOOD_T, leg="X")]),
    ("equal_weight_kind", [alter(GOOD_T, kind=estimate.KIND_EQUAL_WEIGHT)]),
    ("unknown_kind", [alter(GOOD_T, kind="other")]),
    ("unknown_value_form", [alter(GOOD_T, value="other")]),
    ("unknown_weight", [alter(GOOD_T, weight="other")]),
    ("difference_with_one_class", [alter(GOOD_T, classes=(Z,))]),
    ("level_with_two_classes", [alter(GOOD_T, kind=LEVEL, offsets=(-300_000,))]),
    ("null_class", [alter(GOOD_T, classes=(Z, NULL))]),
    ("bool_class", [alter(GOOD_T, classes=(Z, True))]),
    ("class_code_seven", [alter(GOOD_T, classes=(Z, 7))]),
    ("class_code_minus_one", [alter(GOOD_T, classes=(-1, Z))]),
    ("equal_classes", [alter(GOOD_T, classes=(Z, Z))]),
    ("classes_not_a_tuple", [alter(GOOD_T, classes=[Z, P])]),
    ("two_reference_on_leg_m", [alter(GOOD_M, value=TWO_REF, offsets=((1, 0), (1, 0)))]),
    ("usd_level", [level_t(weight=accumulate.WEIGHT_USD)]),
    ("hist_not_a_bool", [alter(GOOD_T, hist=1)]),
    ("too_few_offsets", [alter(GOOD_T, offsets=(-300_000,))]),
    ("offsets_not_a_tuple", [alter(GOOD_T, offsets=[-300_000, -140_000])]),
    ("offset_not_an_int", [alter(GOOD_T, offsets=(-300_000.0, -140_000))]),
    ("offset_not_built", [alter(GOOD_T, offsets=(-123_456_789, -140_000))]),
    ("near_not_later_than_far", [alter(GOOD_T, value=TWO_REF, offsets=((-300_000, -1),) * 2)]),
    ("two_reference_not_a_pair", [alter(GOOD_T, value=TWO_REF, offsets=(-300_000, -1))]),
    ("two_reference_offset_not_built", [alter(GOOD_T, value=TWO_REF, offsets=((-1, -777_777),) * 2)]),
    ("mask_not_a_mask", [alter(GOOD_T, mask="text")]),
    ("markets_not_a_set", [with_mask(GOOD_T, markets=[1])]),
    ("markets_not_ints", [with_mask(GOOD_T, markets=frozenset({"a"}))]),
    ("x_ranges_not_a_tuple", [with_mask(GOOD_T, x_ranges=[(1, 2)])]),
    ("x_range_not_a_pair", [with_mask(GOOD_T, x_ranges=((1,),))]),
    ("x_range_not_ints", [with_mask(GOOD_T, x_ranges=((1.5, 2),))]),
    ("x_range_lo_not_below_hi", [with_mask(GOOD_T, x_ranges=((123_456_789, 5),))]),
    ("x_excluded_empty_range", [with_mask(GOOD_T, x_excluded=((5, 5),))]),
    ("counter_classes_on_leg_t", [with_mask(GOOD_T, counter_classes=frozenset({P}))]),
    ("counter_class_null", [with_mask(GOOD_M, counter_classes=frozenset({NULL}))]),
    ("counter_class_minus_one", [with_mask(GOOD_M, counter_classes=frozenset({-1}))]),
    ("counter_class_seven", [with_mask(GOOD_M, counter_classes=frozenset({7}))]),
    ("counter_classes_not_a_set", [with_mask(GOOD_M, counter_classes=[P])]),
    ("band_not_a_pair", [with_mask(GOOD_T, usd_band=(1.0,))]),
    ("band_nan", [with_mask(GOOD_T, usd_band=(math.nan, 5.0))]),
    ("band_negative", [with_mask(GOOD_T, usd_band=(-1.0, 5.0))]),
    ("band_lo_not_below_hi", [with_mask(GOOD_T, usd_band=(5.0, 5.0))]),
    ("band_not_numbers", [with_mask(GOOD_T, usd_band=("a", "b"))]),
    ("excluded_codes_not_a_mapping", [with_mask(GOOD_T, excluded_codes=[Z])]),
    ("excluded_codes_null_class", [with_mask(GOOD_T, excluded_codes={NULL: frozenset({1})})]),
    ("excluded_codes_not_a_set", [with_mask(GOOD_T, excluded_codes={Z: [1]})]),
    ("excluded_codes_not_ints", [with_mask(GOOD_T, excluded_codes={Z: frozenset({"a"})})]),
]
# (case id, the `accounts` argument), on a config with an account index
ACCOUNT_CASES: list[tuple[str, Any]] = [
    ("a_leg_missing", {"M": frozenset()}),
    ("a_leg_too_many", {**EMPTY_SETS, "X": frozenset()}),
    ("not_a_mapping", [("M", frozenset()), ("T", frozenset())]),
    ("a_set_that_is_a_list", {"M": [(1, 2)], "T": frozenset()}),
    ("a_key_that_is_not_a_pair", {"M": frozenset({(1,)}), "T": frozenset()}),
    ("a_key_with_a_bool", {"M": frozenset({(True, 2)}), "T": frozenset()}),
    ("a_key_with_a_string", {"M": frozenset({("a", 2)}), "T": frozenset()}),
    ("a_week_that_is_not_a_monday_in_m", {"M": frozenset({(1, W1 + 1)}), "T": frozenset()}),
    ("a_week_that_is_not_a_monday_in_t", {"M": frozenset(), "T": frozenset({(1, W1 - 1)})}),
    ("a_week_out_of_range", {"M": frozenset({(1, 10**12)}), "T": frozenset()}),
]


def make(tmp_path: Path, **override: Any) -> Scenario:
    fills = [fill(D1, 1, B, 10_000, side=1, maker_fee=FEE_Z), fill(D2, 2, B + 86_400 * S, 10_000, side=1)]
    return Scenario(tmp_path, fills, extra_t_offsets_us=EXTRA_T, extra_m_offsets_us=EXTRA_M, **override)


def never_asked(day: dt.date) -> accumulate.FilePrices:
    raise AssertionError("the price source was asked before a refusal")


def refuse(scenario: Scenario, **kwargs: Any) -> str:
    """Run a pass that must be refused before the walk and return the text of the refusal, after the checks every text
    must pass: a plain ValueError, no digit, no account id."""
    missing = scenario.root / "missing"
    with pytest.raises(ValueError) as caught:
        accumulate.run_pass(
            missing, scenario.types, scenario.days, scenario.config, eligible=ELIGIBLE, source=never_asked, **kwargs
        )
    assert type(caught.value) is ValueError
    text = str(caught.value)
    assert text and not any(ch.isdigit() for ch in text), text
    assert_no_account_id(text)
    return text


@pytest.mark.parametrize(("case", "specs"), SPEC_CASES, ids=[case for case, _ in SPEC_CASES])
def test_a_bad_spec_list_is_refused_before_the_walk_with_no_value_in_the_text(
    tmp_path: Path, case: str, specs: Any
) -> None:
    refuse(make(tmp_path, account_index=ACCOUNTS), specs=specs)


def test_the_text_of_a_refusal_names_the_spec_and_the_field(tmp_path: Path) -> None:
    scenario = make(tmp_path, account_index=ACCOUNTS)
    text = refuse(scenario, specs=[alter(GOOD_T, name="flagged", offsets=(-123_456_789, -140_000))])
    assert "flagged" in text and "offset" in text
    text = refuse(scenario, specs=[with_mask(GOOD_T, x_ranges=((123_456_789, 5),))])
    assert "good" in text and "x_ranges" in text
    assert "123456789" not in text


def test_excluded_codes_need_an_account_index_on_the_config(tmp_path: Path) -> None:
    text = refuse(make(tmp_path), specs=[with_mask(GOOD_T, excluded_codes={Z: frozenset({1})})])
    assert "excluded_codes" in text and "account_index" in text


@pytest.mark.parametrize(("case", "accounts"), ACCOUNT_CASES, ids=[case for case, _ in ACCOUNT_CASES])
def test_a_bad_account_set_is_refused_before_the_walk_with_no_value_in_the_text(
    tmp_path: Path, case: str, accounts: Any
) -> None:
    refuse(make(tmp_path, account_index=ACCOUNTS), accounts=accounts)


def test_a_week_that_is_not_a_monday_is_refused_with_its_own_text(tmp_path: Path) -> None:
    text = refuse(make(tmp_path, account_index=ACCOUNTS), accounts={"M": frozenset({(1, W1 + 3)}), "T": frozenset()})
    assert "Monday" in text


def test_the_repr_of_a_mask_and_a_spec_holds_no_excluded_account_code() -> None:
    masked = with_mask(GOOD_T, excluded_codes={Z: frozenset({123456})})
    assert "123456" not in repr(masked.mask)
    assert "123456" not in repr(masked)
    assert "excluded_codes" not in repr(masked.mask)


def test_account_sets_need_an_account_index_on_the_config(tmp_path: Path) -> None:
    text = refuse(make(tmp_path), accounts=EMPTY_SETS)
    assert "account_index" in text


def test_specs_need_a_price_source(tmp_path: Path) -> None:
    scenario = make(tmp_path, account_index=ACCOUNTS)
    with pytest.raises(ValueError, match="price source"):
        accumulate.run_pass(
            scenario.root / "missing",
            scenario.types,
            scenario.days,
            scenario.config,
            specs=[GOOD_T],
            accounts=EMPTY_SETS,
        )


def test_an_empty_spec_list_and_a_good_spec_pass_the_checks(tmp_path: Path) -> None:
    scenario = make(tmp_path, account_index=ACCOUNTS)
    listed = [GOOD_T, alter(GOOD_M, name="maker"), alter(level_t(), name="level")]
    assert accumulate._check_specs(listed, scenario.config) == tuple(listed)
    assert accumulate._check_specs([], scenario.config) == ()
    assert accumulate._check_accounts(EMPTY_SETS, scenario.config) == {"M": frozenset(), "T": frozenset()}


@pytest.mark.parametrize(
    ("extra_m", "extra_t"), [((), ()), ((5 * S,), (-1, -600_000)), ((5 * S, 30 * S), (-1, 100_000, 5 * S))]
)
def test_built_offsets_are_the_query_offsets_the_skeleton_builds(
    tmp_path: Path, extra_m: tuple[int, ...], extra_t: tuple[int, ...]
) -> None:
    scenario = Scenario(
        tmp_path,
        [fill(D1, 1, B, 10_000, side=1, maker_fee=FEE_Z), fill(D2, 2, B + 86_400 * S, 10_000, side=1)],
        extra_m_offsets_us=extra_m,
        extra_t_offsets_us=extra_t,
    )
    windows, _ = run_walk(scenario.root, scenario.days, scenario.config)
    assert windows
    for window in windows:
        assert set(accumulate.built_offsets(scenario.config, "M")) == set(window.m_units.queries)
        assert set(accumulate.built_offsets(scenario.config, "T")) == set(window.t_units.queries)
    assert accumulate.built_offsets(scenario.config, "M")[:2] == (lock.H_US, -scenario.config.d_z_us)
    hold = scenario.config.d_p_by_fee[0][1]  # one premium hold in this config: -D_Z, then the minus of each hold
    assert accumulate.built_offsets(scenario.config, "T")[:2] == (-scenario.config.d_z_us, -hold)
